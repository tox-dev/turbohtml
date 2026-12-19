/* Strict XML 1.0 parsing mode: a hand-written recursive-descent well-formedness
   parser that builds the same arena-backed th_node tree the HTML tree builder
   produces, so every downstream consumer (navigation, serialization, XPath)
   works unchanged. It shares the tree's arena, node allocator and interned atoms
   through dom/tree_internal.h and creates no PyObjects.

   Unlike the WHATWG path it applies XML productions rather than HTML quirks:
   names are case-sensitive, `<x/>` self-closes any element, CDATA sections and
   processing instructions become their own nodes, only the five predefined plus
   numeric references resolve, and a namespace prefix must be declared. The first
   well-formedness violation is recorded on the tree's error sink and the parse
   stops; the caller raises. There is no silent recovery. */

#include "dom/tree.h"
#include "dom/tree_internal.h" /* arena, node_new, node_append */

#include "core/vec.h"
#include "core/work_steps.h"
#include "tokenizer/xml_names.h"

#include <string.h>

static int xml_is_space(Py_UCS4 ch) {
    return ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r';
}

/* The Char production [2]: TAB/LF/CR or a scalar value outside the surrogate range
   and the U+FFFE/U+FFFF noncharacters. Every literal text, attribute, comment, CDATA
   and PI code point is held to it, as is a resolved numeric character reference. */
static int is_xml_char(long ch) {
    return ch == 0x9 || ch == 0xA || ch == 0xD || (ch >= 0x20 && ch <= 0xD7FF) || (ch >= 0xE000 && ch <= 0xFFFD) ||
           (ch >= 0x10000 && ch <= 0x10FFFF);
}

/* One distinct prefix in the prefix table, named by the input span of the binding that first entered
   it. `binding` is the innermost in-scope xml_nsdecl of it, or -1 once every declaring element has
   closed, so a lookup costs one hash probe however many bindings are in scope. */
typedef struct {
    Py_ssize_t start, len;
    Py_ssize_t binding;
} xml_nsprefix;

/* One in-scope namespace binding declared by an ancestor's xmlns:prefix attribute, popped when its
   declaring element closes. `prefix` and `shadowed` are set only once the prefix table exists. */
typedef struct {
    Py_ssize_t start, len; /* the prefix's span in the input */
    Py_ssize_t prefix;     /* index into the parser's prefixes */
    Py_ssize_t shadowed;   /* the binding of the same prefix this one hides until it closes, or -1 */
    Py_UCS4 *uri;          /* the namespace name the prefix binds, for expanded-name comparison */
    Py_ssize_t uri_len;
    uint64_t uri_hash; /* the salted FNV state past the URI, valid once uri_hashed is set */
    int uri_hashed;
    Py_ssize_t depth;
} xml_nsdecl;

typedef struct {
    Py_ssize_t start, end, colon, declaration;
} xml_attr_span;

/* One open-addressing slot of the per-element duplicate-attribute table or the prefix table. `gen`
   is the generation it was last written in: a slot counts as live only while it equals the table's
   current generation, so a new element (or the switch from the raw-name to the expanded-name
   keying) resets the duplicate table by bumping the generation rather than clearing it, which keeps
   a tiny element after a huge one O(1). The prefix table never resets and stays at PREFIX_SLOT_LIVE.
   `hash` lets a grow re-slot entries without re-reading their key and the expanded-name probe
   step over a slot without reading its namespace URI; `index` points back into the array the
   table keys (element attributes, attribute spans, or prefixes). */
typedef struct {
    uint64_t gen;
    uint64_t hash;
    Py_ssize_t index;
} xml_hashslot;

#define PREFIX_SLOT_LIVE 1

/* Below this many in-scope bindings a lookup scans them, which costs less than hashing the prefix for
   the handful most documents declare; the bindings move into the prefix table when the scope reaches
   it, the cutoff .NET's XmlNamespaceManager uses (MinDeclsCountForHashtable). */
#define PREFIX_TABLE_MIN_BINDINGS 16

typedef struct {
    th_tree *tree;
    int kind;
    const void *data;
    Py_ssize_t length;
    Py_ssize_t pos;
    th_node *document;
    th_node **stack; /* open elements */
    Py_ssize_t stack_len, stack_cap;
    xml_nsdecl *ns; /* in-scope prefix declarations */
    Py_ssize_t ns_len, ns_cap;
    xml_nsprefix *prefixes; /* every distinct declared prefix */
    Py_ssize_t prefixes_len, prefixes_cap;
    xml_hashslot *prefix_slots; /* prefix name hash to its index in prefixes */
    Py_ssize_t prefix_slots_cap;
    xml_attr_span *attr_spans;
    Py_ssize_t attr_spans_len, attr_spans_cap;
    Py_UCS4 *scratch; /* reusable buffer for entity-expanded text/attribute runs */
    Py_ssize_t scratch_len, scratch_cap;
    Py_UCS4 *names; /* reusable buffer widening a tag name to code points */
    Py_ssize_t names_cap;
    char *u8; /* reusable buffer holding an attribute name as UTF-8 */
    Py_ssize_t u8_cap;
    th_node *root;     /* the single root element once opened */
    int root_closed;   /* the root element has been closed */
    int have_doctype;  /* a doctype has been consumed */
    int error;         /* a well-formedness error has been recorded */
    xml_hashslot *dup; /* per-element duplicate-attribute hash table (open addressing) */
    Py_ssize_t dup_cap, dup_count;
    uint64_t dup_gen;   /* bumped per element and per keying to reset `dup` in O(1) */
    uint64_t hash_seed; /* per-parse salt so chosen attribute or prefix names cannot flood one bucket */
} xml_parser;

static Py_UCS4 cp(const xml_parser *parser, Py_ssize_t index) {
    if (parser->kind == PyUnicode_1BYTE_KIND) {
        return ((const uint8_t *)parser->data)[index];
    }
    if (parser->kind == PyUnicode_2BYTE_KIND) {
        return ((const uint16_t *)parser->data)[index];
    }
    return ((const Py_UCS4 *)parser->data)[index];
}

/* Record the first well-formedness error: resolve its 1-based line / 0-based
   column by scanning to `at`, push it, and latch so the parse unwinds. */
static void record(xml_parser *parser, const char *code, Py_ssize_t at) {
    Py_ssize_t line = 1;
    Py_ssize_t column = 0;
    for (Py_ssize_t index = 0; index < at; index++) {
        if (cp(parser, index) == '\n') {
            line++;
            column = 0;
        } else {
            column++;
        }
    }
    th_error_sink_append(&parser->tree->errors, code, line, column);
    parser->error = 1;
}

static int scratch_push(xml_parser *parser, Py_UCS4 ch) {
    if (parser->scratch_len == parser->scratch_cap) {
        Py_ssize_t cap = parser->scratch_cap ? parser->scratch_cap * 2 : TH_INITIAL_CAPACITY(64);
        Py_UCS4 *grown = PyMem_Realloc(parser->scratch, (size_t)cap * sizeof(Py_UCS4));
        if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            parser->tree->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        parser->scratch = grown;
        parser->scratch_cap = cap;
    }
    parser->scratch[parser->scratch_len++] = ch;
    return 0;
}

/* Widen the input range [start, start+len) into the reusable name buffer. */
static Py_UCS4 *widen(xml_parser *parser, Py_ssize_t start, Py_ssize_t len) {
    /* allocate the buffer even for a zero-length span so an empty comment, CDATA or PI
       before the first name does not read back as a NULL (allocation-failure) result */
    if (len > parser->names_cap || parser->names == NULL) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)len, (size_t)parser->names_cap, 64, sizeof(Py_UCS4), &cap, &bytes);
        if (!grew) {                  /* GCOVR_EXCL_BR_LINE: size overflow needs an input no allocation could hold */
            parser->tree->failed = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return NULL;              /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        Py_UCS4 *grown = PyMem_Realloc(parser->names, bytes);
        if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            parser->tree->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        parser->names = grown;
        parser->names_cap = (Py_ssize_t)cap;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        parser->names[index] = cp(parser, start + index);
    }
    return parser->names;
}

/* Widen a span into the reusable buffer, folding CR and CRLF to a single LF for XML
   line-ending normalization (2.11); *out_len receives the folded length. Comments,
   CDATA, and PI data copy through here so their line endings match parsed text. */
static Py_UCS4 *widen_lf(xml_parser *parser, Py_ssize_t start, Py_ssize_t len, Py_ssize_t *out_len) {
    Py_UCS4 *buf = widen(parser, start, len);
    if (buf == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t write = 0;
    for (Py_ssize_t read = 0; read < len; read++) {
        Py_UCS4 ch = buf[read];
        if (ch == '\r') {
            ch = '\n';
            if (read + 1 < len && buf[read + 1] == '\n') {
                read++;
            }
        }
        buf[write++] = ch;
    }
    *out_len = write;
    return buf;
}

/* Encode the input range [start, start+len) as UTF-8 into the reusable buffer;
 *out_len receives the byte count. NULL on allocation failure. */
static const char *encode_utf8(xml_parser *parser, Py_ssize_t start, Py_ssize_t len, Py_ssize_t *out_len) {
    if (len > parser->u8_cap) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)len, (size_t)parser->u8_cap, 64, 4, &cap, &bytes);
        if (!grew) {                  /* GCOVR_EXCL_BR_LINE: size overflow needs an input no allocation could hold */
            parser->tree->failed = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return NULL;              /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        char *grown = PyMem_Realloc(parser->u8, bytes);
        if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            parser->tree->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        parser->u8 = grown;
        parser->u8_cap = (Py_ssize_t)cap;
    }
    Py_ssize_t out = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 ch = cp(parser, start + index);
        if (ch < 0x80) {
            parser->u8[out++] = (char)ch;
        } else if (ch < 0x800) {
            parser->u8[out++] = (char)(0xC0 | (ch >> 6));
            parser->u8[out++] = (char)(0x80 | (ch & 0x3F));
        } else if (ch < 0x10000) {
            parser->u8[out++] = (char)(0xE0 | (ch >> 12));
            parser->u8[out++] = (char)(0x80 | ((ch >> 6) & 0x3F));
            parser->u8[out++] = (char)(0x80 | (ch & 0x3F));
        } else {
            parser->u8[out++] = (char)(0xF0 | (ch >> 18));
            parser->u8[out++] = (char)(0x80 | ((ch >> 12) & 0x3F));
            parser->u8[out++] = (char)(0x80 | ((ch >> 6) & 0x3F));
            parser->u8[out++] = (char)(0x80 | (ch & 0x3F));
        }
    }
    *out_len = out;
    return parser->u8;
}

/* Whether the input at `pos` begins with the ASCII literal `text`. */
static int starts_with(const xml_parser *parser, Py_ssize_t pos, const char *text) {
    for (Py_ssize_t index = 0; text[index] != '\0'; index++) {
        if (pos + index >= parser->length || cp(parser, pos + index) != (Py_UCS4)text[index]) {
            return 0;
        }
    }
    return 1;
}

static void skip_space(xml_parser *parser) {
    while (parser->pos < parser->length && xml_is_space(cp(parser, parser->pos))) {
        parser->pos++;
    }
}

/* Whether the name range [start, end) equals the ASCII literal `text`. */
static int name_equals(const xml_parser *parser, Py_ssize_t start, Py_ssize_t end, const char *text) {
    Py_ssize_t len = 0;
    while (text[len] != '\0') {
        len++;
    }
    if (end - start != len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (cp(parser, start + index) != (Py_UCS4)text[index]) {
            return 0;
        }
    }
    return 1;
}

/* The reserved namespace names Namespaces in XML 1.0 binds by definition to the xml and
   xmlns prefixes; neither may be re-bound and the xmlns name may not be bound at all. */
static const char XML_NS_URI[] = "http://www.w3.org/XML/1998/namespace";
static const char XMLNS_NS_URI[] = "http://www.w3.org/2000/xmlns/";

/* Whether a parsed, entity-normalized attribute value of value_len code points equals `text`. */
static int value_equals(const Py_UCS4 *value, Py_ssize_t value_len, const char *text, Py_ssize_t text_len) {
    if (value_len != text_len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < text_len; index++) {
        if (value[index] != (Py_UCS4)text[index]) {
            return 0;
        }
    }
    return 1;
}

/* Read a Name starting at `pos`, leaving `pos` just past it and returning its end
   offset; records xml-invalid-name and returns -1 on a bad start character. */
static Py_ssize_t read_name(xml_parser *parser) {
    Py_ssize_t start = parser->pos;
    if (start >= parser->length || !is_name_start(cp(parser, start))) {
        record(parser, "xml-invalid-name", start);
        return -1;
    }
    parser->pos++;
    while (parser->pos < parser->length && is_name_char(cp(parser, parser->pos))) {
        parser->pos++;
    }
    return parser->pos;
}

/* Resolve the reference at `pos` (on '&') to one code point, advancing past ';'.
   Returns the code point, or (Py_UCS4)-1 with an error recorded. */
static Py_UCS4 read_reference(xml_parser *parser) {
    Py_ssize_t amp = parser->pos;
    parser->pos++; /* past '&' */
    if (parser->pos < parser->length && cp(parser, parser->pos) == '#') {
        parser->pos++;
        int hex = parser->pos < parser->length && cp(parser, parser->pos) == 'x'; /* [66]: the marker is lowercase */
        if (hex) {
            parser->pos++;
        }
        long value = 0;
        Py_ssize_t digits = 0;
        while (parser->pos < parser->length && cp(parser, parser->pos) != ';') {
            Py_UCS4 ch = cp(parser, parser->pos);
            int digit;
            if (ch >= '0' && ch <= '9') {
                digit = (int)(ch - '0');
            } else if (hex && ch >= 'a' && ch <= 'f') {
                digit = (int)(ch - 'a') + 10;
            } else if (hex && ch >= 'A' && ch <= 'F') {
                digit = (int)(ch - 'A') + 10;
            } else {
                record(parser, "xml-invalid-char-ref", amp);
                return (Py_UCS4)-1;
            }
            value = value * (hex ? 16 : 10) + digit;
            if (value > 0x10FFFF) {
                value = 0x110000; /* clamp so a huge run cannot overflow before the range check */
            }
            digits++;
            parser->pos++;
        }
        if (parser->pos >= parser->length) {
            record(parser, "xml-unterminated-reference", amp);
            return (Py_UCS4)-1;
        }
        if (digits == 0 || !is_xml_char(value)) {
            record(parser, "xml-invalid-char-ref", amp);
            return (Py_UCS4)-1;
        }
        parser->pos++; /* past ';' */
        return (Py_UCS4)value;
    }
    Py_ssize_t start = parser->pos;
    while (parser->pos < parser->length && cp(parser, parser->pos) != ';') {
        parser->pos++;
    }
    if (parser->pos >= parser->length) {
        record(parser, "xml-unterminated-reference", amp);
        return (Py_UCS4)-1;
    }
    Py_ssize_t end = parser->pos;
    parser->pos++; /* past ';' */
    if (name_equals(parser, start, end, "amp")) {
        return '&';
    }
    if (name_equals(parser, start, end, "lt")) {
        return '<';
    }
    if (name_equals(parser, start, end, "gt")) {
        return '>';
    }
    if (name_equals(parser, start, end, "quot")) {
        return '"';
    }
    if (name_equals(parser, start, end, "apos")) {
        return '\'';
    }
    record(parser, "xml-undefined-entity", amp);
    return (Py_UCS4)-1;
}

static th_node *current(const xml_parser *parser) {
    return parser->stack_len > 0 ? parser->stack[parser->stack_len - 1] : parser->document;
}

static int push_open(xml_parser *parser, th_node *element) {
    if (parser->stack_len == parser->stack_cap) {
        Py_ssize_t cap = parser->stack_cap ? parser->stack_cap * 2 : TH_INITIAL_CAPACITY(16);
        th_node **grown = PyMem_Realloc(parser->stack, (size_t)cap * sizeof(th_node *));
        if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            parser->tree->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        parser->stack = grown;
        parser->stack_cap = cap;
        /* past TH_MAX_TREE_DEPTH open elements, an element can have TH_DEEP_NEST ancestors */
        if (cap > TH_MAX_TREE_DEPTH) {
            parser->tree->nest_bound = 0;
        }
    }
    parser->stack[parser->stack_len++] = element;
    return 0;
}

/* Copy a namespace URI or an attribute value into the arena. src is the NULL scratch buffer only when len is 0, as an
   empty value that never grew it. */
static Py_UCS4 *arena_copy(th_tree *tree, const Py_UCS4 *src, Py_ssize_t len) {
    Py_UCS4 *out = arena_alloc(tree, (len ? len : 1) * (Py_ssize_t)sizeof(Py_UCS4));
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (len > 0) {
        memcpy(out, src, (size_t)len * sizeof(Py_UCS4));
    }
    return out;
}

#define FNV_PRIME UINT64_C(1099511628211)
#define FNV_BASIS UINT64_C(14695981039346656037)

/* splitmix64 finalizer: a full-avalanche bijection so the low slot bits depend on every
   input bit. Without it, sequential interned atoms keep a near-permutation low-bit pattern
   that avoids slot collisions below a full table, which both hides the probe path and leaves
   the common case brittle against adversarial clustering. */
static uint64_t hash_mix(uint64_t hash) {
    hash = (hash ^ (hash >> 30)) * UINT64_C(0xBF58476D1CE4E5B9);
    hash = (hash ^ (hash >> 27)) * UINT64_C(0x94D049BB133111EB);
    return hash ^ (hash >> 31);
}

/* Double the table, re-slotting the entries live at `gen` by their stored hash. Callers grow once
   one more entry would reach a load factor of 1/2, which keeps probing amortized O(1), as expat
   sizes an open-addressing table per element (xmlparse.c storeAtts) and libxml2 does in
   xmlAttrHashInsert and xmlParserNsPush. */
static int slots_grow(xml_parser *parser, xml_hashslot **slots, Py_ssize_t *slots_cap, uint64_t gen) {
    Py_ssize_t cap = *slots_cap ? *slots_cap * 2 : 64;
    xml_hashslot *grown = PyMem_Calloc((size_t)cap, sizeof(xml_hashslot));
    if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        parser->tree->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;                /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = 0; index < *slots_cap; index++) {
        if ((*slots)[index].gen != gen) {
            continue;
        }
        Py_ssize_t slot = (Py_ssize_t)((*slots)[index].hash & (uint64_t)(cap - 1));
        while (grown[slot].gen == gen) {
            slot = (slot + 1) & (cap - 1);
        }
        grown[slot] = (*slots)[index];
    }
    PyMem_Free(*slots);
    *slots = grown;
    *slots_cap = cap;
    return 0;
}

/* Whether the input runs [a, a+len) and [b, b+len) are equal code point for code point. */
static int local_names_equal(const xml_parser *parser, Py_ssize_t a, Py_ssize_t b, Py_ssize_t len) {
    for (Py_ssize_t offset = 0; offset < len; offset++) {
        if (cp(parser, a + offset) != cp(parser, b + offset)) {
            return 0;
        }
    }
    return 1;
}

static uint64_t prefix_hash(const xml_parser *parser, Py_ssize_t start, Py_ssize_t len) {
    uint64_t hash = parser->hash_seed ^ FNV_BASIS;
    for (Py_ssize_t offset = 0; offset < len; offset++) {
        hash = (hash ^ cp(parser, start + offset)) * FNV_PRIME;
    }
    return hash_mix(hash);
}

/* The prefix-table slot holding prefix [start, start+len), or the empty slot it would take. */
static Py_ssize_t prefix_slot(const xml_parser *parser, uint64_t hash, Py_ssize_t start, Py_ssize_t len) {
    Py_ssize_t slot = (Py_ssize_t)(hash & (uint64_t)(parser->prefix_slots_cap - 1));
    while (parser->prefix_slots[slot].gen == PREFIX_SLOT_LIVE) {
        const xml_nsprefix *known = &parser->prefixes[parser->prefix_slots[slot].index];
        if (known->len == len && local_names_equal(parser, known->start, start, len)) {
            return slot;
        }
        slot = (slot + 1) & (parser->prefix_slots_cap - 1);
    }
    return slot;
}

/* Enter binding `index` under its prefix's record, creating the record on first sight, so the record
   names the innermost binding and the binding keeps the one it shadows. */
static int index_binding(xml_parser *parser, Py_ssize_t index) {
    xml_nsdecl *binding = &parser->ns[index];
    if ((parser->prefixes_len + 1) * 2 > parser->prefix_slots_cap) {
        int grown = slots_grow(parser, &parser->prefix_slots, &parser->prefix_slots_cap, PREFIX_SLOT_LIVE);
        if (grown < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    uint64_t hash = prefix_hash(parser, binding->start, binding->len);
    Py_ssize_t slot = prefix_slot(parser, hash, binding->start, binding->len);
    if (parser->prefix_slots[slot].gen != PREFIX_SLOT_LIVE) {
        if (parser->prefixes_len == parser->prefixes_cap) {
            Py_ssize_t cap = parser->prefixes_cap ? parser->prefixes_cap * 2 : TH_INITIAL_CAPACITY(8);
            xml_nsprefix *grown = PyMem_Realloc(parser->prefixes, (size_t)cap * sizeof(xml_nsprefix));
            if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                parser->tree->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
                return -1;                /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            parser->prefixes = grown;
            parser->prefixes_cap = cap;
        }
        parser->prefixes[parser->prefixes_len] = (xml_nsprefix){binding->start, binding->len, -1};
        parser->prefix_slots[slot] = (xml_hashslot){PREFIX_SLOT_LIVE, hash, parser->prefixes_len++};
    }
    binding->prefix = parser->prefix_slots[slot].index;
    binding->shadowed = parser->prefixes[binding->prefix].binding;
    parser->prefixes[binding->prefix].binding = index;
    return 0;
}

/* Bind the prefix [start, start+len) to `uri` (an arena-owned copy) in scope at `depth`, shadowing
   any outer binding of it until the declaring element closes. Kept out of line so the per-element
   start-tag path the parse loop inlines stays as small as it is without namespaces. */
static TH_NOINLINE int declare_prefix(xml_parser *parser, Py_ssize_t start, Py_ssize_t len, const Py_UCS4 *uri,
                                      Py_ssize_t uri_len, Py_ssize_t depth) {
    if (parser->ns_len == parser->ns_cap) {
        Py_ssize_t cap = parser->ns_cap ? parser->ns_cap * 2 : TH_INITIAL_CAPACITY(8);
        xml_nsdecl *grown = PyMem_Realloc(parser->ns, (size_t)cap * sizeof(xml_nsdecl));
        if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            parser->tree->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        parser->ns = grown;
        parser->ns_cap = cap;
    }
    Py_UCS4 *owned_uri = arena_copy(parser->tree, uri, uri_len);
    if (owned_uri == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;           /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    parser->ns[parser->ns_len++] = (xml_nsdecl){start, len, -1, -1, owned_uri, uri_len, 0, 0, depth};
    if (parser->prefix_slots_cap == 0 && parser->ns_len < PREFIX_TABLE_MIN_BINDINGS) {
        return 0;
    }
    /* the binding that reaches the cutoff enters every live one, outermost first, rebuilding each shadow chain */
    for (Py_ssize_t index = parser->prefix_slots_cap == 0 ? 0 : parser->ns_len - 1; index < parser->ns_len; index++) {
        if (index_binding(parser, index) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure only */
            return -1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    return 0;
}

/* Pop the bindings declared at `depth` or deeper, restoring what each shadowed. Out of line, behind
   pop_prefixes's inlined check, so every end tag of a document without bindings pays one comparison. */
static TH_NOINLINE void unwind_prefixes(xml_parser *parser, Py_ssize_t depth) {
    while (parser->ns_len > 0 && parser->ns[parser->ns_len - 1].depth >= depth) {
        const xml_nsdecl *closing = &parser->ns[--parser->ns_len];
        if (parser->prefix_slots_cap != 0) {
            parser->prefixes[closing->prefix].binding = closing->shadowed;
        }
    }
}

static void pop_prefixes(xml_parser *parser, Py_ssize_t depth) {
    if (parser->ns_len > 0 && parser->ns[parser->ns_len - 1].depth >= depth) {
        unwind_prefixes(parser, depth);
    }
}

/* The index of the innermost in-scope declaration of prefix [start, start+len), or -1. */
static Py_ssize_t find_prefix(const xml_parser *parser, Py_ssize_t start, Py_ssize_t len) {
    if (parser->prefix_slots_cap == 0) {
        for (Py_ssize_t index = parser->ns_len - 1; index >= 0; index--) {
            if (parser->ns[index].len == len && local_names_equal(parser, parser->ns[index].start, start, len)) {
                return index;
            }
        }
        return -1;
    }
    Py_ssize_t slot = prefix_slot(parser, prefix_hash(parser, start, len), start, len);
    if (parser->prefix_slots[slot].gen != PREFIX_SLOT_LIVE) {
        return -1;
    }
    return parser->prefixes[parser->prefix_slots[slot].index].binding;
}

/* Whether the prefix range [start, end) is the reserved "xml" or an in-scope
   declaration; the source position `at` locates an undeclared-prefix error. */
static int prefix_in_scope(xml_parser *parser, Py_ssize_t start, Py_ssize_t end, Py_ssize_t at) {
    if (name_equals(parser, start, end, "xml") || find_prefix(parser, start, end - start) >= 0) {
        return 1;
    }
    record(parser, "xml-undeclared-namespace", at);
    return 0;
}

/* A QName has at most one colon between two NCNames, and its prefix must be in scope. */
static int check_qname_prefix(xml_parser *parser, Py_ssize_t start, Py_ssize_t end) {
    for (Py_ssize_t index = start; index < end; index++) {
        if (cp(parser, index) == ':') {
            if (index == start || index == end - 1 || !is_name_start(cp(parser, index + 1))) {
                record(parser, "xml-invalid-name", start);
                return -1;
            }
            for (Py_ssize_t local = index + 1; local < end; local++) {
                if (cp(parser, local) == ':') {
                    record(parser, "xml-invalid-name", start);
                    return -1;
                }
            }
            if (!prefix_in_scope(parser, start, index, start)) {
                return -1;
            }
            return 0;
        }
    }
    return 0;
}

/* Consume a text run of character data into `current`. Records ']]>' in content
   and any reference error; a top-level run outside the root must be whitespace. */
static int consume_text(xml_parser *parser) {
    Py_ssize_t start = parser->pos;
    Py_ssize_t scan = start;
    int needs_build = 0;
    if (parser->kind == PyUnicode_1BYTE_KIND) {
        while (scan + 8 <= parser->length) {
            uint64_t word;
            memcpy(&word, (const uint8_t *)parser->data + scan, sizeof(word));
            const uint64_t ones = UINT64_C(0x0101010101010101);
            const uint64_t controls = word & UINT64_C(0xE0E0E0E0E0E0E0E0);
            const uint64_t markup = word ^ (ones * '<');
            const uint64_t reference = word ^ (ones * '&');
            const uint64_t bracket = word ^ (ones * ']');
            if ((((controls - ones) & ~controls) | ((markup - ones) & ~markup) | ((reference - ones) & ~reference) |
                 ((bracket - ones) & ~bracket)) &
                UINT64_C(0x8080808080808080)) {
                break;
            }
            scan += 8;
        }
    }
    while (scan < parser->length && cp(parser, scan) != '<') {
        Py_UCS4 ch = cp(parser, scan);
        if (!is_xml_char(ch)) {
            record(parser, "xml-invalid-char", scan);
            return -1;
        }
        if (ch == '&' || ch == '\r') {
            needs_build = 1;
        }
        if (ch == ']' && starts_with(parser, scan, "]]>")) {
            record(parser, "xml-cdata-close-in-content", scan);
            return -1;
        }
        scan++;
    }
    if (parser->stack_len == 0) {
        for (Py_ssize_t index = start; index < scan; index++) {
            if (!xml_is_space(cp(parser, index))) {
                record(parser, "xml-content-outside-root", index);
                return -1;
            }
        }
        parser->pos = scan;
        return 0; /* prolog/epilog whitespace is not part of the tree */
    }
    if (!needs_build) {
        th_node *text = node_new(parser->tree, TH_NODE_TEXT);
        if (text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        text_set_span(text, start);
        text->text_len = scan - start;
        node_append(current(parser), text);
        parser->pos = scan;
        return 0;
    }
    parser->scratch_len = 0;
    while (parser->pos < scan) {
        Py_UCS4 ch = cp(parser, parser->pos);
        if (ch == '&') {
            Py_UCS4 resolved = read_reference(parser);
            if (parser->error) {
                return -1;
            }
            if (scratch_push(parser, resolved) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure unreachable */
                return -1;                            /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            continue;
        }
        if (ch == '\r') { /* line-ending normalization: CR and CRLF fold to LF */
            if (parser->pos + 1 < parser->length && cp(parser, parser->pos + 1) == '\n') {
                parser->pos++;
            }
            ch = '\n';
        }
        if (scratch_push(parser, ch) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure unreachable */
            return -1;                      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        parser->pos++;
    }
    th_node *text = th_tree_make_data_node(parser->tree, TH_NODE_TEXT, parser->scratch, parser->scratch_len);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    node_append(current(parser), text);
    return 0;
}

static int consume_comment(xml_parser *parser) {
    Py_ssize_t open = parser->pos;
    parser->pos += 4; /* past "<!--" */
    Py_ssize_t start = parser->pos;
    while (parser->pos < parser->length) {
        if (starts_with(parser, parser->pos, "--")) {
            if (!starts_with(parser, parser->pos, "-->")) {
                record(parser, "xml-double-hyphen-in-comment", parser->pos);
                return -1;
            }
            Py_ssize_t data_len;
            Py_UCS4 *data = widen_lf(parser, start, parser->pos - start, &data_len);
            if (data == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            th_node *node = th_tree_make_data_node(parser->tree, TH_NODE_COMMENT, data, data_len);
            if (node == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            node_append(current(parser), node);
            parser->pos += 3; /* past "-->" */
            return 0;
        }
        if (!is_xml_char(cp(parser, parser->pos))) {
            record(parser, "xml-invalid-char", parser->pos);
            return -1;
        }
        parser->pos++;
    }
    record(parser, "xml-unterminated-comment", open);
    return -1;
}

static int consume_cdata(xml_parser *parser) {
    Py_ssize_t open = parser->pos;
    if (parser->stack_len == 0) {
        record(parser, "xml-cdata-outside-root", open);
        return -1;
    }
    parser->pos += 9; /* past "<![CDATA[" */
    Py_ssize_t start = parser->pos;
    while (parser->pos < parser->length) {
        if (starts_with(parser, parser->pos, "]]>")) {
            Py_ssize_t data_len;
            Py_UCS4 *data = widen_lf(parser, start, parser->pos - start, &data_len);
            if (data == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            th_node *node = th_tree_make_data_node(parser->tree, TH_NODE_CDATA, data, data_len);
            if (node == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            node_append(current(parser), node);
            parser->pos += 3; /* past "]]>" */
            return 0;
        }
        if (!is_xml_char(cp(parser, parser->pos))) {
            record(parser, "xml-invalid-char", parser->pos);
            return -1;
        }
        parser->pos++;
    }
    record(parser, "xml-unterminated-cdata", open);
    return -1;
}

/* Whether the name range [start, end) is "xml" in any case: the reserved PITarget
   ([17]) that only the leading XML declaration, spelled in lowercase, may take. */
static int name_is_xml_ci(const xml_parser *parser, Py_ssize_t start, Py_ssize_t end) {
    static const char lower[] = "xml";
    if (end - start != 3) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < 3; index++) { /* per char, accept either case */
        Py_UCS4 ch = cp(parser, start + index);
        if (ch != (Py_UCS4)lower[index] && ch != (Py_UCS4)(lower[index] - 'a' + 'A')) {
            return 0;
        }
    }
    return 1;
}

/* A VersionNum ([26]) is '1.' followed by one or more digits. */
static int is_version_num(const xml_parser *parser, Py_ssize_t start, Py_ssize_t end) {
    if (end - start < 3 || cp(parser, start) != '1' || cp(parser, start + 1) != '.') {
        return 0;
    }
    for (Py_ssize_t index = start + 2; index < end; index++) {
        Py_UCS4 ch = cp(parser, index);
        if (ch < '0' || ch > '9') {
            return 0;
        }
    }
    return 1;
}

/* An EncName ([81]) is a letter followed by letters, digits, '.', '_' or '-'. */
static int is_enc_name(const xml_parser *parser, Py_ssize_t start, Py_ssize_t end) {
    Py_UCS4 first = start < end ? cp(parser, start) : 0;
    if (!((first >= 'A' && first <= 'Z') || (first >= 'a' && first <= 'z'))) {
        return 0;
    }
    for (Py_ssize_t index = start + 1; index < end; index++) {
        Py_UCS4 ch = cp(parser, index);
        int allowed = (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') || ch == '.' ||
                      ch == '_' || ch == '-';
        if (!allowed) {
            return 0;
        }
    }
    return 1;
}

/* Read a pseudo-attribute value: Eq ([25], S? '=' S?) then a quoted run, leaving
   [*value_start, *value_end) on the literal and pos past the close quote. */
static int xml_decl_value(xml_parser *parser, Py_ssize_t *value_start, Py_ssize_t *value_end) {
    skip_space(parser);
    if (parser->pos >= parser->length || cp(parser, parser->pos) != '=') {
        record(parser, "xml-malformed-declaration", parser->pos);
        return -1;
    }
    parser->pos++; /* past '=' */
    skip_space(parser);
    if (parser->pos >= parser->length || (cp(parser, parser->pos) != '"' && cp(parser, parser->pos) != '\'')) {
        record(parser, "xml-malformed-declaration", parser->pos);
        return -1;
    }
    Py_UCS4 quote = cp(parser, parser->pos);
    parser->pos++; /* past the opening quote */
    *value_start = parser->pos;
    while (parser->pos < parser->length && cp(parser, parser->pos) != quote) {
        parser->pos++;
    }
    if (parser->pos >= parser->length) {
        record(parser, "xml-malformed-declaration", *value_start);
        return -1;
    }
    *value_end = parser->pos;
    parser->pos++; /* past the closing quote */
    return 0;
}

/* Validate the XML declaration ([23]) after its 'xml' target: VersionInfo, then an
   optional EncodingDecl and SDDecl in that order, then '?>'. It configures the
   parse and is not a tree node. Position is just past "xml"; returns 0 or -1. */
static int consume_xml_decl(xml_parser *parser) {
    Py_ssize_t before_version = parser->pos;
    skip_space(parser);
    if (parser->pos == before_version || !starts_with(parser, parser->pos, "version")) {
        record(parser, "xml-malformed-declaration", parser->pos);
        return -1;
    }
    parser->pos += 7; /* past "version" */
    Py_ssize_t version_start;
    Py_ssize_t version_end;
    if (xml_decl_value(parser, &version_start, &version_end) < 0) {
        return -1;
    }
    if (!is_version_num(parser, version_start, version_end)) {
        record(parser, "xml-malformed-declaration", version_start);
        return -1;
    }
    int seen_encoding = 0;
    int seen_standalone = 0;
    for (;;) {
        Py_ssize_t before_attr = parser->pos;
        skip_space(parser);
        if (starts_with(parser, parser->pos, "?>")) {
            parser->pos += 2; /* past "?>" */
            return 0;
        }
        if (parser->pos == before_attr) { /* pseudo-attributes are separated by S */
            record(parser, "xml-malformed-declaration", parser->pos);
            return -1;
        }
        Py_ssize_t value_start;
        Py_ssize_t value_end;
        if (!seen_encoding && !seen_standalone && starts_with(parser, parser->pos, "encoding")) {
            parser->pos += 8; /* past "encoding" */
            if (xml_decl_value(parser, &value_start, &value_end) < 0) {
                return -1;
            }
            if (!is_enc_name(parser, value_start, value_end)) {
                record(parser, "xml-malformed-declaration", value_start);
                return -1;
            }
            seen_encoding = 1;
        } else if (!seen_standalone && starts_with(parser, parser->pos, "standalone")) {
            parser->pos += 10; /* past "standalone" */
            if (xml_decl_value(parser, &value_start, &value_end) < 0) {
                return -1;
            }
            if (!name_equals(parser, value_start, value_end, "yes") &&
                !name_equals(parser, value_start, value_end, "no")) {
                record(parser, "xml-malformed-declaration", value_start);
                return -1;
            }
            seen_standalone = 1;
        } else {
            record(parser, "xml-malformed-declaration", parser->pos);
            return -1;
        }
    }
}

static int consume_pi(xml_parser *parser) {
    Py_ssize_t open = parser->pos;
    parser->pos += 2; /* past "<?" */
    Py_ssize_t target_start = parser->pos;
    Py_ssize_t target_end = read_name(parser);
    if (target_end < 0) {
        return -1;
    }
    if (name_is_xml_ci(parser, target_start, target_end)) {
        if (open == 0 && name_equals(parser, target_start, target_end, "xml")) {
            return consume_xml_decl(parser); /* the leading, lowercase declaration */
        }
        record(parser, "xml-reserved-pi-target", target_start);
        return -1;
    }
    for (Py_ssize_t index = target_start; index < target_end; index++) { /* a PI target is an NCName: no ':' */
        if (cp(parser, index) == ':') {
            record(parser, "xml-invalid-pi-target", target_start);
            return -1;
        }
    }
    if (parser->pos < parser->length && !starts_with(parser, parser->pos, "?>") &&
        !xml_is_space(cp(parser, parser->pos))) { /* [16]: target and data are S-separated */
        record(parser, "xml-malformed-pi", parser->pos);
        return -1;
    }
    Py_ssize_t data_start = parser->pos;
    while (parser->pos < parser->length && !starts_with(parser, parser->pos, "?>")) {
        if (!is_xml_char(cp(parser, parser->pos))) {
            record(parser, "xml-invalid-char", parser->pos);
            return -1;
        }
        parser->pos++;
    }
    if (parser->pos >= parser->length) {
        record(parser, "xml-unterminated-pi", open);
        return -1;
    }
    Py_ssize_t data_end = parser->pos;
    parser->pos += 2; /* past "?>" */
    while (data_start < data_end && xml_is_space(cp(parser, data_start))) {
        data_start++; /* the target/data separator is not part of the data */
    }
    Py_UCS4 *target = widen(parser, target_start, target_end - target_start);
    if (target == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t target_len = target_end - target_start;
    /* target and data must widen through separate buffers: copy the target out first */
    parser->scratch_len = 0;
    for (Py_ssize_t index = 0; index < target_len; index++) {
        if (scratch_push(parser, target[index]) < 0) { /* GCOVR_EXCL_BR_LINE: allocation unreachable */
            return -1;                                 /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    Py_ssize_t data_len;
    Py_UCS4 *data = widen_lf(parser, data_start, data_end - data_start, &data_len);
    if (data == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_node *node = th_tree_make_pi(parser->tree, parser->scratch, parser->scratch_len, data, data_len);
    if (node == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    node_append(current(parser), node);
    return 0;
}

/* A PubidLiteral code point (XML 1.0 [13]): space, CR, LF, ASCII letters and digits, and -'()+,./:=?;!*#@$_%. */
static int is_pubid_char(Py_UCS4 ch) {
    static const char pubid[] =
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 \r\n-'()+,./:=?;!*#@$_%";
    return ch < 0x80 && memchr(pubid, (int)ch, sizeof(pubid) - 1) != NULL;
}

/* A SystemLiteral takes XML characters except its quote, so '>' does not end the declaration; a PubidLiteral takes
   PubidChar. The output span excludes the quotes. */
static int skip_doctype_literal(xml_parser *parser, int pubid, Py_ssize_t *content_start, Py_ssize_t *content_end) {
    Py_ssize_t open = parser->pos;
    Py_UCS4 quote = open < parser->length ? cp(parser, open) : 0;
    if (quote != '"' && quote != '\'') {
        record(parser, "xml-malformed-declaration", open);
        return -1;
    }
    Py_ssize_t start = open + 1;
    for (parser->pos++; parser->pos < parser->length; parser->pos++) {
        Py_UCS4 ch = cp(parser, parser->pos);
        if (ch == quote) {
            *content_start = start;
            *content_end = parser->pos;
            parser->pos++;
            return 0;
        }
        if (pubid) {
            if (!is_pubid_char(ch)) {
                record(parser, is_xml_char(ch) ? "xml-malformed-declaration" : "xml-invalid-char", parser->pos);
                return -1;
            }
        } else if ((unsigned)(ch - 0x20) > 0xD7DF && !is_xml_char(ch)) {
            record(parser, "xml-invalid-char", parser->pos);
            return -1;
        }
    }
    record(parser, "xml-unterminated-doctype", open);
    return -1;
}

static int skip_doctype_quote(xml_parser *parser) {
    Py_ssize_t open = parser->pos;
    Py_UCS4 quote = cp(parser, open);
    for (Py_ssize_t index = open + 1; index < parser->length; index++) {
        Py_UCS4 ch = cp(parser, index);
        if (ch == quote) {
            parser->pos = index + 1;
            return 0;
        }
        if ((unsigned)(ch - 0x20) > 0xD7DF && !is_xml_char(ch)) {
            parser->pos = index;
            record(parser, "xml-invalid-char", index);
            return -1;
        }
    }
    parser->pos = parser->length;
    record(parser, "xml-unterminated-doctype", open);
    return -1;
}

/* Move past the next `close`, or record an unterminated doctype at open. */
static int skip_past(xml_parser *parser, const char *close, Py_ssize_t open) {
    size_t close_len = strlen(close);
    for (; parser->pos < parser->length; parser->pos++) {
        Py_UCS4 ch = cp(parser, parser->pos);
        if (ch == (Py_UCS4)close[0] && starts_with(parser, parser->pos, close)) {
            parser->pos += (Py_ssize_t)close_len;
            return 0;
        }
        if ((unsigned)(ch - 0x20) > 0xD7DF && !is_xml_char(ch)) {
            record(parser, "xml-invalid-char", parser->pos);
            return -1;
        }
    }
    record(parser, "xml-unterminated-doctype", open);
    return -1;
}

/* Build the Doctype node from the captured name and external-identifier spans, storing it
   in the same ``name "public" "system"`` layout the HTML tree builder uses (attr_count is
   the public id's length, the flags record which identifiers are present) so the XML
   serializer writes the identifiers back and the output re-reads unchanged (#1031). Kept out of line: it runs once
   per document, and inlined it grows the parse loop past the size at which the text and reference paths inline. */
static TH_NOINLINE th_node *build_doctype(xml_parser *parser, Py_ssize_t name_start, Py_ssize_t name_end,
                                          int has_public, Py_ssize_t pub_start, Py_ssize_t pub_end, int has_system,
                                          Py_ssize_t sys_start, Py_ssize_t sys_end) {
    Py_ssize_t name_len = name_end - name_start;
    Py_ssize_t pub_len = pub_end - pub_start;
    Py_ssize_t sys_len = sys_end - sys_start;
    int has_ids = has_public || has_system;
    Py_ssize_t total = name_len + (has_ids ? pub_len + sys_len + 6 : 0);
    Py_UCS4 *text = PyMem_Malloc((size_t)total * sizeof(Py_UCS4));
    if (text == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        parser->tree->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t at = 0;
    for (Py_ssize_t index = 0; index < name_len; index++) {
        text[at++] = cp(parser, name_start + index);
    }
    if (has_ids) {
        text[at++] = ' ';
        text[at++] = '"';
        for (Py_ssize_t index = 0; index < pub_len; index++) {
            text[at++] = cp(parser, pub_start + index);
        }
        text[at++] = '"';
        text[at++] = ' ';
        text[at++] = '"';
        for (Py_ssize_t index = 0; index < sys_len; index++) {
            text[at++] = cp(parser, sys_start + index);
        }
        text[at++] = '"';
    }
    th_node *node = th_tree_make_data_node(parser->tree, TH_NODE_DOCTYPE, text, total);
    PyMem_Free(text);
    if (node == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    node->attr_count = has_public ? pub_len : 0;
    node->tag_flags = (uint8_t)((has_public ? TH_DOCTYPE_HAS_PUBLIC : 0) | (has_system ? TH_DOCTYPE_HAS_SYSTEM : 0));
    return node;
}

/* Skip a <!DOCTYPE ...> declaration: the root name, an optional external ID (XML 1.0 [75]), and a bracketed internal
   subset, stepping over the quoted literals, comments and processing instructions in it so a '>' or ']' inside one
   does not end the declaration early. The root name becomes a Doctype node; DTD-declared entities are not honored. */
static int consume_doctype(xml_parser *parser) {
    Py_ssize_t open = parser->pos;
    if (parser->stack_len > 0 || parser->root != NULL || parser->have_doctype) {
        record(parser, "xml-doctype-outside-prolog", open);
        return -1;
    }
    parser->pos += 9; /* past "<!DOCTYPE" */
    skip_space(parser);
    Py_ssize_t name_start = parser->pos;
    Py_ssize_t name_end = read_name(parser);
    if (name_end < 0) {
        return -1;
    }
    skip_space(parser);
    int public_id = starts_with(parser, parser->pos, "PUBLIC");
    int has_public = 0;
    int has_system = 0;
    Py_ssize_t pub_start = 0;
    Py_ssize_t pub_end = 0;
    Py_ssize_t sys_start = 0;
    Py_ssize_t sys_end = 0;
    if (public_id || starts_with(parser, parser->pos, "SYSTEM")) {
        parser->pos += 6;
        if (parser->pos >= parser->length || !xml_is_space(cp(parser, parser->pos))) {
            record(parser, "xml-malformed-declaration", parser->pos);
            return -1;
        }
        skip_space(parser);
        if (public_id) {
            if (skip_doctype_literal(parser, 1, &pub_start, &pub_end) < 0) {
                return -1;
            }
            has_public = 1;
            Py_ssize_t space_start = parser->pos;
            skip_space(parser);
            if (parser->pos == space_start) {
                record(parser, "xml-malformed-declaration", parser->pos);
                return -1;
            }
        }
        if (skip_doctype_literal(parser, 0, &sys_start, &sys_end) < 0) {
            return -1;
        }
        has_system = 1;
    }
    int depth = 0;
    while (parser->pos < parser->length) {
        Py_UCS4 ch = cp(parser, parser->pos);
        if (depth > 0 && (ch == '"' || ch == '\'')) {
            if (skip_doctype_quote(parser) < 0) {
                return -1;
            }
            continue;
        }
        if (depth > 0 && (starts_with(parser, parser->pos, "<!--") || starts_with(parser, parser->pos, "<?"))) {
            if (skip_past(parser, cp(parser, parser->pos + 1) == '!' ? "-->" : "?>", open) < 0) {
                return -1;
            }
            continue;
        }
        if (ch == '[') {
            depth++;
        } else if (ch == ']') {
            depth--;
        } else if (ch == '>' && depth == 0) {
            th_node *node = build_doctype(parser, name_start, name_end, has_public, pub_start, pub_end, has_system,
                                          sys_start, sys_end);
            if (node == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            node_append(parser->document, node);
            parser->have_doctype = 1;
            parser->pos++; /* past '>' */
            return 0;
        }
        if (parser->kind == PyUnicode_1BYTE_KIND ? ch < 0x20 && !xml_is_space(ch) : !is_xml_char(ch)) {
            record(parser, "xml-invalid-char", parser->pos);
            return -1;
        }
        parser->pos++;
    }
    record(parser, "xml-unterminated-doctype", open);
    return -1;
}

static int consume_end_tag(xml_parser *parser) {
    Py_ssize_t open = parser->pos;
    parser->pos += 2; /* past "</" */
    Py_ssize_t name_start = parser->pos;
    Py_ssize_t name_end = read_name(parser);
    if (name_end < 0) {
        return -1;
    }
    skip_space(parser);
    if (parser->pos >= parser->length || cp(parser, parser->pos) != '>') {
        record(parser, "xml-unterminated-end-tag", open);
        return -1;
    }
    parser->pos++; /* past '>' */
    if (parser->stack_len == 0) {
        record(parser, "xml-unexpected-end-tag", name_start);
        return -1;
    }
    th_node *element = parser->stack[parser->stack_len - 1];
    Py_ssize_t name_len = name_end - name_start;
    int matches = element->text_len == name_len;
    for (Py_ssize_t index = 0; matches && index < name_len; index++) {
        if (element->text[index] != cp(parser, name_start + index)) {
            matches = 0;
        }
    }
    if (!matches) {
        record(parser, "xml-mismatched-tag", name_start);
        return -1;
    }
    element->tag_flags |= TH_ELEM_CLOSED_BY_END_TAG;
    pop_prefixes(parser, parser->stack_len - 1);
    parser->stack_len--;
    if (parser->stack_len == 0) {
        parser->root_closed = 1;
    }
    return 0;
}

/* Enforce Namespaces in XML 1.0 on an xmlns / xmlns:prefix attribute whose value is `value`,
   declaring a well-formed prefix binding. Returns 0 for an ordinary attribute
   or a valid declaration, -1 with an error recorded for a reserved-binding violation. */
static int consume_namespace_decl(xml_parser *parser, Py_ssize_t name_start, Py_ssize_t name_end, const Py_UCS4 *value,
                                  Py_ssize_t value_len, Py_ssize_t depth) {
    if (name_end - name_start < 5 || cp(parser, name_start) != 'x') {
        return 0;
    }
    int is_default = name_equals(parser, name_start, name_end, "xmlns");
    if (!is_default && !starts_with(parser, name_start, "xmlns:")) {
        return 0;
    }
    int binds_xml_uri = value_equals(value, value_len, XML_NS_URI, (Py_ssize_t)(sizeof(XML_NS_URI) - 1));
    int binds_xmlns_uri = value_equals(value, value_len, XMLNS_NS_URI, (Py_ssize_t)(sizeof(XMLNS_NS_URI) - 1));
    if (is_default) { /* a reserved name may not be bound as the default namespace */
        if (binds_xml_uri || binds_xmlns_uri) {
            record(parser, "xml-reserved-namespace", name_start);
            return -1;
        }
        parser->tree->has_xml_ns = 1;
        return 0;
    }
    Py_ssize_t prefix_start = name_start + 6;
    Py_ssize_t prefix_len = name_end - prefix_start;
    /* an empty prefix is not an NCName, and an empty URI would undeclare the prefix, which only Namespaces in XML 1.1
       allows (NSC: No Prefix Undeclaring) */
    if (prefix_len == 0 || !is_name_start(cp(parser, prefix_start)) || value_len == 0) {
        record(parser, "xml-invalid-namespace-decl", name_start);
        return -1;
    }
    for (Py_ssize_t index = prefix_start; index < name_end; index++) {
        if (cp(parser, index) == ':') {
            record(parser, "xml-invalid-namespace-decl", name_start);
            return -1;
        }
    }
    if (name_equals(parser, prefix_start, name_end, "xmlns")) { /* the xmlns prefix is never declarable */
        record(parser, "xml-reserved-prefix", prefix_start);
        return -1;
    }
    if (name_equals(parser, prefix_start, name_end, "xml")) { /* xml binds only to the xml namespace */
        if (!binds_xml_uri) {
            record(parser, "xml-reserved-prefix", prefix_start);
            return -1;
        }
    } else if (binds_xml_uri) { /* no other prefix may bind the xml namespace */
        record(parser, "xml-reserved-namespace", prefix_start);
        return -1;
    }
    if (binds_xmlns_uri) { /* the xmlns namespace may not be bound to any prefix */
        record(parser, "xml-reserved-namespace", prefix_start);
        return -1;
    }
    int declared = declare_prefix(parser, prefix_start, prefix_len, value, value_len, depth);
    if (declared < 0) { /* GCOVR_EXCL_BR_LINE: declare_prefix only fails on allocation */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    parser->tree->has_xml_ns = 1;
    return 0;
}

/* Slot hash for the raw-name keying: fold the attribute's interned atom into the salt. */
static uint64_t dup_hash_atom(uint64_t seed, uint32_t atom) {
    return hash_mix(seed ^ FNV_BASIS ^ atom);
}

/* Slot hash for the expanded-name keying: salt, then the namespace URI, a ':' separator
   so "ab"+"c" and "a"+"bc" differ, then the local name. `uri_hash` is the state decl_uri_hash
   kept after the salt and the URI, so no attribute reads the URI again. */
static uint64_t dup_hash_expanded(uint64_t uri_hash, const xml_parser *parser, Py_ssize_t local_start,
                                  Py_ssize_t local_len) {
    uint64_t hash = (uri_hash ^ ':') * FNV_PRIME;
    for (Py_ssize_t offset = 0; offset < local_len; offset++) {
        hash = (hash ^ cp(parser, local_start + offset)) * FNV_PRIME;
    }
    return hash_mix(hash);
}

/* Folded on the first prefixed attribute that reads the binding, so a declaration no attribute uses costs nothing. */
static uint64_t decl_uri_hash(xml_parser *parser, xml_nsdecl *decl) {
    if (!decl->uri_hashed) {
        uint64_t hash = parser->hash_seed ^ FNV_BASIS;
        for (Py_ssize_t offset = 0; offset < decl->uri_len; offset++) {
            TH_WORK_STEP();
            hash = (hash ^ decl->uri[offset]) * FNV_PRIME;
        }
        decl->uri_hash = hash;
        decl->uri_hashed = 1;
    }
    return decl->uri_hash;
}

/* The normalized value of an attribute once its opening quote is consumed, through its closing quote. A 1-byte run
   with no reference and no whitespace to normalize is widened straight into its arena buffer; anything else is built
   in the scratch buffer first. It takes which quote rather than the quote itself: derived here, the compiler knows the
   quote sorts below '<' and drops the quote test for every byte above it, which an opaque parameter costs per byte. */
static int read_attribute_value(xml_parser *parser, Py_ssize_t name_start, int apostrophe, Py_UCS4 **value,
                                Py_ssize_t *value_len) {
    const Py_UCS4 quote = apostrophe ? '\'' : '"';
    Py_ssize_t end = parser->pos;
    if (parser->kind == PyUnicode_1BYTE_KIND) {
        const uint8_t *bytes = parser->data;
        while (end < parser->length && bytes[end] >= 0x20 && bytes[end] != quote && bytes[end] != '<' &&
               bytes[end] != '&') {
            end++;
        }
        if (end < parser->length && bytes[end] == quote) {
            const Py_ssize_t length = end - parser->pos;
            Py_UCS4 *plain = arena_alloc(parser->tree, (length ? length : 1) * (Py_ssize_t)sizeof(Py_UCS4));
            if (plain == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            for (Py_ssize_t index = 0; index < length; index++) {
                plain[index] = bytes[parser->pos + index];
            }
            parser->pos = end + 1; /* past the closing quote */
            *value = plain;
            *value_len = length;
            return 0;
        }
    }
    parser->scratch_len = 0;
    if (parser->kind == PyUnicode_1BYTE_KIND) {
        const uint8_t *bytes = parser->data;
        const Py_ssize_t length = end - parser->pos;
        if (length > parser->scratch_cap) {
            size_t capacity, size;
            const int fits =
                th_grow_cap((size_t)length, (size_t)parser->scratch_cap, 64, sizeof(Py_UCS4), &capacity, &size);
            if (!fits) {                  /* GCOVR_EXCL_BR_LINE: allocation size overflow */
                parser->tree->failed = 1; /* GCOVR_EXCL_LINE */
                return -1;                /* GCOVR_EXCL_LINE */
            }
            Py_UCS4 *grown = PyMem_Realloc(parser->scratch, size);
            if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure */
                parser->tree->failed = 1; /* GCOVR_EXCL_LINE */
                return -1;                /* GCOVR_EXCL_LINE */
            }
            parser->scratch = grown;
            parser->scratch_cap = (Py_ssize_t)capacity;
        }
        for (Py_ssize_t index = 0; index < length; index++) {
            parser->scratch[index] = bytes[parser->pos + index];
        }
        parser->scratch_len = length;
        parser->pos = end;
    }
    while (parser->pos < parser->length && cp(parser, parser->pos) != quote) {
        Py_UCS4 ch = cp(parser, parser->pos);
        if (ch == '<') {
            record(parser, "xml-lt-in-attribute", parser->pos);
            return -1;
        }
        if (ch == '&') {
            Py_UCS4 resolved = read_reference(parser);
            if (parser->error) {
                return -1;
            }
            if (scratch_push(parser, resolved) < 0) { /* GCOVR_EXCL_BR_LINE: allocation unreachable */
                return -1;                            /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            continue;
        }
        if (!is_xml_char(ch)) {
            record(parser, "xml-invalid-char", parser->pos);
            return -1;
        }
        if (ch == '\r') {
            /* line-ending normalization (XML 2.11) folds CR and CRLF to a single LF before
               attribute-value normalization turns that LF into one space, not two */
            if (parser->pos + 1 < parser->length && cp(parser, parser->pos + 1) == '\n') {
                parser->pos++;
            }
            ch = ' ';
        } else if (ch == '\t' || ch == '\n') {
            ch = ' '; /* attribute-value normalization folds a literal tab or LF to space */
        }
        if (scratch_push(parser, ch) < 0) { /* GCOVR_EXCL_BR_LINE: allocation unreachable */
            return -1;                      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        parser->pos++;
    }
    if (parser->pos >= parser->length) {
        record(parser, "xml-unterminated-attribute", name_start);
        return -1;
    }
    parser->pos++; /* past the closing quote */
    *value = arena_copy(parser->tree, parser->scratch, parser->scratch_len);
    if (*value == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    *value_len = parser->scratch_len;
    return 0;
}

/* Parse one attribute onto `element`, tracking any xmlns declaration at `depth`.
   Advances past the attribute; returns 0, or -1 with an error recorded. */
static int consume_attribute(xml_parser *parser, th_node *element, Py_ssize_t depth) {
    Py_ssize_t name_start = parser->pos;
    Py_ssize_t name_end = read_name(parser);
    if (name_end < 0) {
        return -1;
    }
    skip_space(parser);
    if (parser->pos >= parser->length || cp(parser, parser->pos) != '=') {
        record(parser, "xml-expected-equals", parser->pos < parser->length ? parser->pos : name_start);
        return -1;
    }
    parser->pos++; /* past '=' */
    skip_space(parser);
    if (parser->pos >= parser->length || (cp(parser, parser->pos) != '"' && cp(parser, parser->pos) != '\'')) {
        record(parser, "xml-unquoted-attribute", parser->pos < parser->length ? parser->pos : name_start);
        return -1;
    }
    Py_UCS4 quote = cp(parser, parser->pos);
    parser->pos++; /* past the opening quote */
    Py_UCS4 *value;
    Py_ssize_t value_len;
    if (read_attribute_value(parser, name_start, quote == '\'', &value, &value_len) < 0) {
        return -1;
    }
    Py_ssize_t u8_len;
    const char *name = encode_utf8(parser, name_start, name_end - name_start, &u8_len);
    if (name == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int stored = th_node_attr_adopt(parser->tree, element, name, u8_len, value, value_len);
    if (stored < 0) { /* GCOVR_EXCL_BR_LINE: th_node_attr_adopt only fails on allocation */
        return -1;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* Reject a repeated raw name (XML 1.0 3.1 Unique Att Spec) by its interned atom; the
       adopt just assigned it. The discarded tree keeps the duplicate just stored. */
    if ((parser->dup_count + 1) * 2 > parser->dup_cap) {
        int grown = slots_grow(parser, &parser->dup, &parser->dup_cap, parser->dup_gen);
        if (grown < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    uint32_t atom = element->attrs[element->attr_count - 1].name_atom;
    uint64_t hash = dup_hash_atom(parser->hash_seed, atom);
    Py_ssize_t slot = (Py_ssize_t)(hash & (uint64_t)(parser->dup_cap - 1));
    while (parser->dup[slot].gen == parser->dup_gen) {
        if (element->attrs[parser->dup[slot].index].name_atom == atom) {
            record(parser, "xml-duplicate-attribute", name_start);
            return -1;
        }
        slot = (slot + 1) & (parser->dup_cap - 1);
    }
    parser->dup[slot] = (xml_hashslot){parser->dup_gen, hash, element->attr_count - 1};
    parser->dup_count++;
    if (parser->attr_spans_len == parser->attr_spans_cap) {
        Py_ssize_t cap = parser->attr_spans_cap ? parser->attr_spans_cap * 2 : TH_INITIAL_CAPACITY(16);
        xml_attr_span *grown = PyMem_Realloc(parser->attr_spans, (size_t)cap * sizeof(xml_attr_span));
        if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            parser->tree->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        parser->attr_spans = grown;
        parser->attr_spans_cap = cap;
    }
    parser->attr_spans[parser->attr_spans_len++] = (xml_attr_span){name_start, name_end, 0, -1};
    return consume_namespace_decl(parser, name_start, name_end, value, value_len, depth);
}

/* The in-scope declaration index for the prefix of attribute [start, end), with *colon set to
   the ':' offset; -1 when no namespace applies (unprefixed, the xml prefix, or an xmlns decl).
   A declared prefix is guaranteed in scope: check_qname_prefix has already validated it. */
static Py_ssize_t attr_ns_index(const xml_parser *parser, Py_ssize_t start, Py_ssize_t end, Py_ssize_t *colon) {
    for (Py_ssize_t index = start; index < end; index++) {
        if (cp(parser, index) == ':') {
            *colon = index;
            if (name_equals(parser, start, index, "xml") || name_equals(parser, start, index, "xmlns")) {
                return -1;
            }
            return find_prefix(parser, start, index - start);
        }
    }
    return -1;
}

static int consume_start_tag(xml_parser *parser) {
    Py_ssize_t lt = parser->pos;
    if (parser->root_closed) {
        record(parser, "xml-content-outside-root", lt);
        return -1;
    }
    if (parser->root != NULL && parser->stack_len == 0) {
        record(parser, "xml-multiple-roots", lt);
        return -1;
    }
    parser->pos++; /* past '<' */
    Py_ssize_t name_start = parser->pos;
    Py_ssize_t name_end = read_name(parser);
    if (name_end < 0) {
        return -1;
    }
    Py_UCS4 *tag = widen(parser, name_start, name_end - name_start);
    if (tag == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_node *element = th_tree_make_element(parser->tree, tag, name_end - name_start, TH_TAG_UNKNOWN, 0);
    if (element == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    element->tag_flags &= (uint8_t)~TH_ELEM_CLOSED_BY_END_TAG; /* consume_end_tag sets it for a written end tag */
    Py_ssize_t depth = parser->stack_len;
    parser->attr_spans_len = 0;
    parser->dup_gen++; /* a fresh generation empties the raw-name table for this element */
    parser->dup_count = 0;
    int self_closing = 0;
    for (;;) {
        int had_space = parser->pos < parser->length && xml_is_space(cp(parser, parser->pos));
        skip_space(parser);
        if (parser->pos >= parser->length) {
            record(parser, "xml-unclosed-start-tag", lt);
            return -1;
        }
        Py_UCS4 ch = cp(parser, parser->pos);
        if (ch == '>') {
            parser->pos++;
            break;
        }
        if (ch == '/') {
            if (!starts_with(parser, parser->pos, "/>")) {
                record(parser, "xml-unclosed-start-tag", parser->pos);
                return -1;
            }
            self_closing = 1;
            parser->pos += 2;
            break;
        }
        if (!had_space) { /* attributes must be separated by whitespace */
            record(parser, "xml-unclosed-start-tag", parser->pos);
            return -1;
        }
        if (consume_attribute(parser, element, depth) < 0) {
            return -1;
        }
    }
    /* declarations are now in scope: validate the element and its attribute prefixes */
    if (check_qname_prefix(parser, name_start, name_end) < 0) {
        return -1;
    }
    for (Py_ssize_t index = 0; index < parser->attr_spans_len; index++) {
        Py_ssize_t attr_start = parser->attr_spans[index].start;
        Py_ssize_t attr_end = parser->attr_spans[index].end;
        if (starts_with(parser, attr_start, "xmlns:") || name_equals(parser, attr_start, attr_end, "xmlns")) {
            continue; /* the declaration itself, not a prefix use */
        }
        if (check_qname_prefix(parser, attr_start, attr_end) < 0) {
            return -1;
        }
    }
    for (Py_ssize_t index = 0; index < parser->attr_spans_len; index++) {
        xml_attr_span *span = &parser->attr_spans[index];
        span->declaration = attr_ns_index(parser, span->start, span->end, &span->colon);
    }
    /* Reject attributes that share an expanded name (Namespaces in XML 6.3) through the same
       table, now keyed on (namespace URI, local name) under a fresh generation. Resolve after
       declarations and prefix validation to preserve error precedence. The raw-name pass sized the
       table for every attribute, so keying a subset of them never needs it to grow. */
    parser->dup_gen++;
    for (Py_ssize_t index = 0; index < parser->attr_spans_len; index++) {
        const xml_attr_span *span = &parser->attr_spans[index];
        if (span->declaration < 0) {
            continue;
        }
        const Py_ssize_t local_start = span->colon + 1;
        const Py_ssize_t local_len = span->end - local_start;
        xml_nsdecl *decl_ns = &parser->ns[span->declaration];
        uint64_t hash = dup_hash_expanded(decl_uri_hash(parser, decl_ns), parser, local_start, local_len);
        Py_ssize_t slot = (Py_ssize_t)(hash & (uint64_t)(parser->dup_cap - 1));
        while (parser->dup[slot].gen == parser->dup_gen) {
            /* Compare the stored hash first, so stepping over a neighbor in the probe run does not re-read its URI. */
            if (parser->dup[slot].hash == hash) {
                const xml_attr_span *previous = &parser->attr_spans[parser->dup[slot].index];
                const xml_nsdecl *other_ns = &parser->ns[previous->declaration];
                const Py_ssize_t other_local_len = previous->end - (previous->colon + 1);
                /* GCOVR_EXCL_BR_START: names that differ under one salted 64-bit hash cannot be forced from a test */
                if (decl_ns->uri_len == other_ns->uri_len &&
                    memcmp(decl_ns->uri, other_ns->uri, (size_t)decl_ns->uri_len * sizeof(Py_UCS4)) == 0 &&
                    local_len == other_local_len &&
                    local_names_equal(parser, local_start, previous->colon + 1, local_len)) {
                    /* GCOVR_EXCL_BR_STOP */
                    record(parser, "xml-duplicate-attribute", span->start);
                    return -1;
                    /* GCOVR_EXCL_START: names that differ under one salted 64-bit hash cannot be forced from a test */
                }
            }
            /* GCOVR_EXCL_STOP */
            slot = (slot + 1) & (parser->dup_cap - 1);
        }
        parser->dup[slot] = (xml_hashslot){parser->dup_gen, hash, index};
    }
    node_append(current(parser), element);
    if (parser->stack_len == 0) {
        parser->root = element;
    }
    if (self_closing) {
        pop_prefixes(parser, depth);
        return 0;
    }
    return push_open(parser, element);
}

/* Dispatch the construct at a '<'. */
static int consume_markup(xml_parser *parser) {
    if (starts_with(parser, parser->pos, "<!--")) {
        return consume_comment(parser);
    }
    if (starts_with(parser, parser->pos, "<![CDATA[")) {
        return consume_cdata(parser);
    }
    if (starts_with(parser, parser->pos, "<!DOCTYPE")) {
        return consume_doctype(parser);
    }
    if (parser->pos + 1 < parser->length && cp(parser, parser->pos + 1) == '!') {
        record(parser, "xml-unterminated-markup", parser->pos);
        return -1;
    }
    if (parser->pos + 1 < parser->length && cp(parser, parser->pos + 1) == '?') {
        return consume_pi(parser);
    }
    if (parser->pos + 1 < parser->length && cp(parser, parser->pos + 1) == '/') {
        return consume_end_tag(parser);
    }
    return consume_start_tag(parser);
}

th_tree *th_tree_parse_xml(int kind, const void *data, Py_ssize_t length) {
    th_tree *tree = th_tree_new();
    if (tree == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    tree->can_span = 1; /* text nodes may span into the borrowed input */
    tree->xml = 1;      /* case-sensitive tag and attribute names */
    tree->nest_bound = TH_NEST_CAPPED;
    tree->kind = kind;
    tree->data = data;
    tree->length = length;
    th_node *document = node_new(tree, TH_NODE_DOCUMENT);
    if (document == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        th_tree_free(tree); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    tree->document = document;

    xml_parser parser;
    memset(&parser, 0, sizeof(parser));
    parser.tree = tree;
    parser.kind = kind;
    parser.data = data;
    parser.length = length;
    parser.document = document;
    /* Salt the duplicate-attribute hash so chosen attribute names cannot be precomputed to
       collide into one bucket and restore the quadratic cost, the way expat salts its SipHash
       and libxml2 seeds its dict hash. Python's randomized bytes hash is the salt: it draws
       from the OS per process yet collapses to a fixed value under PYTHONHASHSEED, so the C
       coverage and CodSpeed gates stay reproducible while production stays unpredictable. */
    PyObject *salt = PyBytes_FromStringAndSize("turbohtml:xml-attr-dup", 22);
    if (salt == NULL) {     /* GCOVR_EXCL_BR_LINE: bytes allocation cannot be forced from a test */
        th_tree_free(tree); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    parser.hash_seed = (uint64_t)PyObject_Hash(salt);
    Py_DECREF(salt);

    while (parser.pos < length) { /* a well-formedness error returns -1 and breaks */
        int failed = cp(&parser, parser.pos) == '<' ? consume_markup(&parser) : consume_text(&parser);
        if (failed < 0) {
            break;
        }
    }
    if (!parser.error) { /* an allocation failure leaves parser.error 0; the failed tree is discarded below */
        if (parser.stack_len > 0) {
            record(&parser, "xml-premature-eof", length);
        } else if (parser.root == NULL) {
            record(&parser, "xml-no-root-element", length);
        }
    }
    PyMem_Free(parser.stack);
    PyMem_Free(parser.ns);
    PyMem_Free(parser.prefixes);
    PyMem_Free(parser.prefix_slots);
    PyMem_Free(parser.attr_spans);
    PyMem_Free(parser.scratch);
    PyMem_Free(parser.names);
    PyMem_Free(parser.u8);
    PyMem_Free(parser.dup);
    /* a well-formedness error the sink dropped fails the parse as any other allocation does */
    if (tree->failed || th_error_sink_failed(&tree->errors)) { /* GCOVR_EXCL_BR_LINE: an allocation failed */
        th_tree_free(tree);                                    /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                                           /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return tree;
}
