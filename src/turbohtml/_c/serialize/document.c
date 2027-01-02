/* Renders a parsed tree back to HTML -- the round-trippable document/fragment
   markup, the html5lib "#document" debug dump, and the indented pretty form,
   under the WHATWG, minimal, or named-entity escape policy the caller picks. */

#include "serialize/internal.h"

#include "core/vec.h"
#include "core/work_steps.h"
#include "dom/tree.h"
#include "dom/tree_internal.h"
#include "tokenizer/xml_names.h"

#include <string.h>

static int xml_wide_name_wellformed(const Py_UCS4 *name, Py_ssize_t len) {
    if (len == 0 || !is_name_start(name[0])) {
        return 0;
    }
    for (Py_ssize_t index = 1; index < len; index++) {
        if (!is_name_char(name[index])) {
            return 0;
        }
    }
    return 1;
}

static int xml_prefix_is(const Py_UCS4 *name, Py_ssize_t len, const char *prefix) {
    for (Py_ssize_t index = 0; index < len; index++) {
        if (prefix[index] == '\0' || name[index] != (Py_UCS4)(unsigned char)prefix[index]) {
            return 0;
        }
    }
    return prefix[len] == '\0';
}

static int xml_element_name_class(const Py_UCS4 *name, Py_ssize_t len) {
    if (!xml_wide_name_wellformed(name, len)) {
        return TH_XML_NAME_INVALID;
    }
    Py_ssize_t colon = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (name[index] == ':') {
            if (index == 0 || index == len - 1 || colon > 0 || !is_name_start(name[index + 1])) {
                return TH_XML_NAME_INVALID;
            }
            colon = index;
        }
    }
    if (colon == 0) {
        return TH_XML_NAME_BARE;
    }
    if (xml_prefix_is(name, colon, "xml") || xml_prefix_is(name, colon, "xlink")) {
        return TH_XML_NAME_RESERVED;
    }
    return xml_prefix_is(name, colon, "xmlns") ? TH_XML_NAME_INVALID : TH_XML_NAME_PREFIXED;
}

/* Write an attribute's displayed name (the form the #document line uses) into buf:
   namespaced foreign attributes show "prefix localname", everything else is the
   stored name (foreign attribute case adjustments are applied at construction). */
static void render_attr_name(th_tree *tree, const th_node *node, const th_node_attr *attr, char *buf, size_t bufsize) {
    Py_ssize_t name_len;
    const char *name = th_attr_name(tree, attr->name_atom, &name_len);
    int to_space = node->ns != TH_NS_HTML && foreign_attr_namespaced(name, name_len);
    size_t write_index = 0;
    if (to_space && memchr(name, ':', (size_t)name_len) == NULL) {
        /* the only namespaced attribute without a prefix to split on is plain xmlns,
           which belongs to the xmlns namespace and renders as "xmlns xmlns"; the
           6-byte prefix always fits the 128-byte buffer, so no bound check is needed */
        memcpy(buf, "xmlns ", 6);
        write_index = 6;
    }
    for (const char *character = name; *character != '\0' && write_index + 1 < bufsize; character++) {
        buf[write_index++] = (to_space && *character == ':') ? ' ' : *character;
    }
    buf[write_index] = '\0';
}

/* Emit one node's #document line (and, for an element, its sorted attribute
   lines). The children are walked by serialize_node, so this never recurses. */
static void serialize_node_line(sbuf *out, th_tree *tree, th_node *node, int depth) {
    if (node->type == TH_NODE_TEXT) {
        need_text(tree, node); /* realize a zero-copy span before output */
    }
    /* html5lib format: "| " then two spaces per depth level, then the node */
    sbuf_puts(out, "| ");
    for (int index = 0; index < depth; index++) {
        sbuf_puts(out, "  ");
    }
    switch ((enum th_node_type)node->type) { /* GCOVR_EXCL_BR_LINE: node types are exhaustive */
    case TH_NODE_DOCTYPE:
        sbuf_puts(out, "<!DOCTYPE ");
        sbuf_put_ucs4(out, node->text, node->text_len);
        sbuf_putc(out, '>');
        break;
    case TH_NODE_COMMENT:
        sbuf_puts(out, "<!-- ");
        sbuf_put_ucs4(out, node->text, node->text_len);
        sbuf_puts(out, " -->");
        break;
    case TH_NODE_TEXT:
        sbuf_putc(out, '"');
        sbuf_put_ucs4(out, node->text, node->text_len);
        sbuf_putc(out, '"');
        break;
    case TH_NODE_ELEMENT:
        sbuf_putc(out, '<');
        if (node->ns == TH_NS_SVG) {
            sbuf_puts(out, "svg ");
        } else if (node->ns == TH_NS_MATHML) {
            sbuf_puts(out, "math ");
        }
        sbuf_put_ucs4(out, node->text, node->text_len);
        sbuf_putc(out, '>');
        break;
    case TH_NODE_CONTENT:
        sbuf_puts(out, "content");
        break;
    case TH_NODE_PI:
        sbuf_puts(out, "<?");
        sbuf_put_ucs4(out, node->text, node->text_len);
        sbuf_puts(out, "?>");
        break;
    /* GCOVR_EXCL_START: the HTML parser folds a foreign CDATA section to text, so
       the #document dumper, which serves parsed trees, never reaches this type. */
    case TH_NODE_CDATA:
        sbuf_puts(out, "<![CDATA[");
        sbuf_put_ucs4(out, node->text, node->text_len);
        sbuf_puts(out, "]]>");
        break;
        /* GCOVR_EXCL_STOP */
    case TH_NODE_DOCUMENT: /* GCOVR_EXCL_LINE: the document node is the serialization root, never a line itself */
        break;             /* GCOVR_EXCL_LINE: same -- the document node is never reached as a child */
    }
    sbuf_putc(out, '\n');
    /* attributes: each on its own deeper line, output in lexicographic name
       order (the html5lib #document format sorts them). */
    Py_ssize_t order[MAX_SORTED_ATTRS];
    Py_ssize_t count =
        node->type == TH_NODE_ELEMENT ? (node->attr_count < MAX_SORTED_ATTRS ? node->attr_count : MAX_SORTED_ATTRS) : 0;
    for (Py_ssize_t index = 0; index < count; index++) {
        order[index] = index;
    }
    /* Sort on the displayed name so a namespaced attribute (shown as
       "prefix localname") orders by its space, which precedes a literal colon. */
    char ke_buf[MAX_ATTR_NAME];
    char cmp_buf[MAX_ATTR_NAME];
    for (Py_ssize_t index = 1; index < count; index++) { /* insertion sort; attribute counts are tiny */
        Py_ssize_t key = order[index];
        render_attr_name(tree, node, &node->attrs[key], ke_buf, sizeof(ke_buf));
        Py_ssize_t prev = index - 1;
        while (prev >= 0 && (render_attr_name(tree, node, &node->attrs[order[prev]], cmp_buf, sizeof(cmp_buf)),
                             strcmp(cmp_buf, ke_buf) > 0)) {
            order[prev + 1] = order[prev];
            prev--;
        }
        order[prev + 1] = key;
    }
    for (Py_ssize_t index = 0; index < count; index++) {
        th_node_attr *attr = &node->attrs[order[index]];
        sbuf_puts(out, "| ");
        for (int level = 0; level <= depth; level++) {
            sbuf_puts(out, "  ");
        }
        /* xlink:/xml:/xmlns: serialize with a space; the mixed-case spelling of an
           SVG/MathML attribute is already stored, applied at construction */
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, attr->name_atom, &name_len);
        if (node->ns != TH_NS_HTML && foreign_attr_namespaced(name, name_len)) {
            if (memchr(name, ':', (size_t)name_len) == NULL) {
                sbuf_puts(out, "xmlns "); /* plain xmlns (no prefix to split on) renders with its namespace prefix */
            }
            for (const char *character = name; *character; character++) {
                sbuf_putc(out, *character == ':' ? (Py_UCS4)' ' : (Py_UCS4)*character);
            }
        } else {
            sbuf_put_utf8(out, name, name_len);
        }
        sbuf_puts(out, "=\"");
        sbuf_put_ucs4(out, attr->value, attr->value_len);
        sbuf_putc(out, '"');
        sbuf_putc(out, '\n');
    }
}

/* Dump node and its subtree in the html5lib #document format. The walk is
   iterative (descend through first_child, ascend through parent) so an
   arbitrarily deep tree never overflows the C stack. */
static void serialize_node(sbuf *out, th_tree *tree, th_node *root, int depth0) {
    th_node *node = root;
    int depth = depth0;
    while (1) {
        serialize_node_line(out, tree, node, depth);
        if (node->first_child != NULL) {
            node = node->first_child;
            depth += 1;
            continue;
        }
        while (node != root && node->next_sibling == NULL) {
            node = node->parent;
            depth -= 1;
        }
        if (node == root) {
            break;
        }
        node = node->next_sibling;
    }
}

Py_UCS4 *th_tree_serialize(th_tree *tree, Py_ssize_t *out_len) {
    sbuf out = {0};
    /* a fragment serializes the context root's children; a document serializes
       the document node's children */
    th_node *top = tree->fragment_root != NULL ? tree->fragment_root : tree->document;
    for (th_node *child = top->first_child; child != NULL; child = child->next_sibling) {
        serialize_node(&out, tree, child, 0);
    }
    th_clone_seen_free(out.clone_seen);
    th_text_only_seen_free(out.text_only_seen);
    if (out.failed) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(out.data); /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
        return NULL;          /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    *out_len = out.len;
    if (out.data == NULL) {
        /* an empty tree (whitespace-only input) serializes to nothing; hand
           back a real zero-length allocation so NULL stays unambiguously the
           failure signal for the caller */
        out.data = PyMem_Malloc(1);
        if (out.data == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
        }
    }
    return out.data;
}

/* The raw-text helpers stay out of line: a page holds few raw-text elements, and keeping their loops out of
   serialize_compact_step leaves the common walk's code, and the instructions it runs per node, as they were. */
#if defined(_MSC_VER)
#define SER_NOINLINE __declspec(noinline)
#elif defined(__GNUC__) || defined(__clang__)
#define SER_NOINLINE __attribute__((noinline))
#else
#define SER_NOINLINE
#endif

int th_xml_element_name_class(const Py_UCS4 *name, Py_ssize_t len) {
    return xml_element_name_class(name, len);
}

SER_NOINLINE int th_xml_attr_name_wellformed_utf8(const char *name, Py_ssize_t name_len) {
    Py_ssize_t index = 0;
    Py_ssize_t part_start = 0;
    while (index < name_len) {
        int first = index == part_start;
        unsigned char lead = (unsigned char)name[index];
        Py_UCS4 character;
        if (lead < 0x80) {
            character = lead;
            index++;
        } else if (lead < 0xE0) {
            character = (Py_UCS4)(lead & 0x1F) << 6 | ((unsigned char)name[index + 1] & 0x3F);
            index += 2;
        } else if (lead < 0xF0) {
            character = (Py_UCS4)(lead & 0x0F) << 12 | ((unsigned char)(name[index + 1] & 0x3F)) << 6 |
                        ((unsigned char)name[index + 2] & 0x3F);
            index += 3;
        } else {
            character = (Py_UCS4)(lead & 0x07) << 18 | ((unsigned char)(name[index + 1] & 0x3F)) << 12 |
                        ((unsigned char)(name[index + 2] & 0x3F)) << 6 | ((unsigned char)name[index + 3] & 0x3F);
            index += 4;
        }
        if (!(first ? is_name_start(character) : is_name_char(character))) {
            return 0;
        }
        if (character == ':') {
            if (index == name_len || part_start != 0) {
                return 0;
            }
            part_start = index;
        }
    }
    return 1;
}

void th_xml_unwrap_free(th_xml_unwrap *unwrap) {
    PyMem_Free(unwrap->frames);
    PyMem_Free(unwrap->decls);
    PyMem_Free(unwrap->prefixes.decls);
    PyMem_Free(unwrap->prefixes.counts);
    PyMem_Free(unwrap->prefixes.name);
}

void ser_xml_prefixes_drop(th_xml_prefixes *walk, const th_node *element) {
    while (walk->len > 0 && walk->decls[walk->len - 1].owner == element) {
        TH_WORK_STEP();
        const th_xml_prefix_decl *decl = &walk->decls[--walk->len];
        th_xml_prefix_count *count = &walk->counts[decl->atom - TH_ATTR__DYNAMIC_BASE];
        count->declared--;
        count->bound -= (uint32_t)decl->valid;
    }
}

static void ser_xml_prefixes_push(sbuf *out, th_tree *tree, th_xml_prefixes *walk, const th_node *element,
                                  const th_node_attr *attr, const char *name, Py_ssize_t name_len) {
    Py_ssize_t slot = (Py_ssize_t)(attr->name_atom - TH_ATTR__DYNAMIC_BASE);
    if (slot >= walk->counts_len) {
        Py_ssize_t counts_len = (Py_ssize_t)tree->attr_rec_count;
        th_xml_prefix_count *counts = PyMem_Realloc(walk->counts, (size_t)counts_len * sizeof(*counts));
        if (counts == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            out->failed = 1;  /* GCOVR_EXCL_LINE: allocation-failure path */
            return;           /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        memset(counts + walk->counts_len, 0, (size_t)(counts_len - walk->counts_len) * sizeof(*counts));
        walk->counts = counts;
        walk->counts_len = counts_len;
    }
    th_xml_prefix_decl *decls = ser_reserve(walk->decls, walk->len, &walk->cap, sizeof(*decls));
    if (decls == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        out->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    walk->decls = decls;
    th_xml_prefix_count *count = &walk->counts[slot];
    if (count->value_len != attr->value_len ||
        (attr->value_len > 0 && memcmp(count->value, attr->value, (size_t)attr->value_len * sizeof(Py_UCS4)) != 0)) {
        count->valid = memchr(name + 6, ':', (size_t)(name_len - 6)) == NULL &&
                       ser_xml_ns_binding_valid(name, name_len, attr->value, attr->value_len);
        count->value = attr->value;
        count->value_len = attr->value_len;
    }
    int valid = count->valid;
    walk->decls[walk->len++] = (th_xml_prefix_decl){element, attr->name_atom, valid};
    walk->counts[slot].declared++;
    walk->counts[slot].bound += (uint32_t)valid;
}

/* Enter node: pop what the nodes closed since the one entered last declared, then push node's own xmlns:P
   declarations. Nodes are entered in document order, each before its children, so the nodes from the last one up to
   node's parent are those that closed in between, and each is passed once on the way. */
static void ser_xml_prefixes_enter(sbuf *out, th_tree *tree, th_xml_prefixes *walk, const th_node *node) {
    if (walk->last == node) {
        return;
    }
    for (const th_node *closed = walk->last; closed != NULL && closed != node->parent; closed = closed->parent) {
        TH_WORK_STEP();
        ser_xml_prefixes_drop(walk, closed);
    }
    walk->last = node;
    if (node->type != TH_NODE_ELEMENT || node->html_attrs) {
        return;
    }
    for (Py_ssize_t position = 0; position < node->attr_count; position++) {
        const th_node_attr *attr = &node->attrs[position];
        if (attr->name_atom < TH_ATTR__DYNAMIC_BASE) {
            continue;
        }
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, attr->name_atom, &name_len);
        if (name_len > 6 && memcmp(name, "xmlns:", 6) == 0) {
            ser_xml_prefixes_push(out, tree, walk, node, attr, name, name_len);
        }
    }
}

/* Enter node, a document, content or element node whose children the XML output writes, into the prefix walk of an XML
   tree that holds a prefix declaration. */
static void ser_xml_prefixes_pass(sbuf *out, th_tree *tree, const th_node *node, const th_serialize_opts *opts) {
    if (opts->xml_prefixes == TH_XML_PREFIXES_WALK) {
        ser_xml_prefixes_enter(out, tree, &opts->xml_unwrap->prefixes, node);
    }
}

/* Write the code points of a prefix as the UTF-8 attribute names are interned in; returns the bytes written. */
static Py_ssize_t ser_utf8_encode(char *bytes, const Py_UCS4 *text, Py_ssize_t len) {
    unsigned char *encoded = (unsigned char *)bytes;
    Py_ssize_t count = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 character = text[index];
        if (character < 0x80) {
            encoded[count++] = (unsigned char)character;
        } else if (character < 0x800) {
            encoded[count++] = (unsigned char)(0xC0 | (character >> 6));
            encoded[count++] = (unsigned char)(0x80 | (character & 0x3F));
        } else if (character < 0x10000) {
            encoded[count++] = (unsigned char)(0xE0 | (character >> 12));
            encoded[count++] = (unsigned char)(0x80 | ((character >> 6) & 0x3F));
            encoded[count++] = (unsigned char)(0x80 | (character & 0x3F));
        } else {
            encoded[count++] = (unsigned char)(0xF0 | (character >> 18));
            encoded[count++] = (unsigned char)(0x80 | ((character >> 12) & 0x3F));
            encoded[count++] = (unsigned char)(0x80 | ((character >> 6) & 0x3F));
            encoded[count++] = (unsigned char)(0x80 | (character & 0x3F));
        }
    }
    return count;
}

/* Whether nothing binds a prefix, given as the UTF-8 bytes of an attribute name or, when those are NULL, as the code
   points of an element name, where the XML output writes the node entered last. An HTML tree, and an XML tree without
   an xmlns:P name, binds no such prefix anywhere. Otherwise the declarations on the entered elements decide, the
   nearest valid one binding and one the writer drops hiding what an XML tree's ancestors above the output would bind;
   with neither, a subtree of an XML tree is bound by what its start tags copy from above, or by what
   th_node_inner_xml_local leaves uncopied. */
static int ser_xml_prefix_unbound(sbuf *out, th_tree *tree, const th_serialize_opts *opts, const char *utf8,
                                  const Py_UCS4 *ucs4, Py_ssize_t len) {
    if (opts->xml_prefixes != TH_XML_PREFIXES_WALK) {
        return opts->xml_prefixes == TH_XML_PREFIXES_NONE;
    }
    th_xml_prefixes *walk = &opts->xml_unwrap->prefixes;
    if (walk->len == 1) {
        const th_xml_prefix_decl *decl = walk->decls;
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, decl->atom, &name_len);
        if (utf8 != NULL ? name_len == 6 + len && memcmp(name + 6, utf8, (size_t)len) == 0
                         : ser_xml_prefix_cmp(name + 6, name_len - 6, ucs4, len) == 0) {
            return !decl->valid;
        }
    }
    Py_ssize_t cap = 6 + 4 * len;
    if (cap > walk->name_cap) {
        char *grown = PyMem_Realloc(walk->name, (size_t)cap);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            out->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        walk->name = grown;
        walk->name_cap = cap;
    }
    memcpy(walk->name, "xmlns:", 6);
    Py_ssize_t name_len = 6 + len;
    if (utf8 != NULL) {
        memcpy(walk->name + 6, utf8, (size_t)len);
    } else {
        name_len = 6 + ser_utf8_encode(walk->name + 6, ucs4, len);
    }
    uint32_t atom = th_attr_lookup(tree, walk->name, name_len);
    if (atom == UINT32_MAX) {
        return 1;
    }
    Py_ssize_t slot = (Py_ssize_t)(atom - TH_ATTR__DYNAMIC_BASE);
    if (slot < walk->counts_len && walk->counts[slot].declared > 0) {
        return walk->counts[slot].bound == 0;
    }
    th_xml_ns_scope *scope = opts->xml_scope != NULL ? opts->xml_scope : walk->above;
    if (scope->walked == 0) {
        ser_xml_ns_gather(out, tree, scope);
    }
    const ser_xml_ns_binding *binding = ser_xml_ns_find(scope, utf8, ucs4, len);
    if (binding == NULL) {
        return 1;
    }
    Py_ssize_t decl_len;
    const char *decl = th_attr_name(tree, binding->attr->name_atom, &decl_len);
    return !ser_xml_ns_binding_valid(decl, decl_len, binding->attr->value, binding->attr->value_len);
}

SER_NOINLINE int ser_xml_attr_unbound(sbuf *out, th_tree *tree, const th_node *element, const th_serialize_opts *opts,
                                      const char *name, Py_ssize_t name_len) {
    const char *colon = memchr(name, ':', (size_t)name_len);
    if (colon == NULL) {
        return 0;
    }
    Py_ssize_t prefix_len = colon - name;
    if (prefix_len == 3 && memcmp(name, "xml", 3) == 0) {
        return 0;
    }
    if (prefix_len == 5 && memcmp(name, "xlink", 5) == 0) {
        return 0;
    }
    /* an HTML-made element binds no prefix; the xml and xlink ones returned above */
    if (element->html_attrs && tree->xml) {
        return 1;
    }
    return ser_xml_prefix_unbound(out, tree, opts, name, NULL, prefix_len);
}

/* ser_xml_attr_reserved_unnamespaced past its first letter. Out of line: only attribute names starting with x, in a
   tree that interned an xml: or xlink: name, reach it. */
SER_NOINLINE int ser_xml_attr_prefix_reserved(const th_tree *tree, const th_node *element, const char *name,
                                              Py_ssize_t name_len) {
    /* the usual one first: an SVG element's xlink:href */
    if ((tree->xml && !element->html_attrs) || name_len < 5 ||
        (name_len == 10 && element->ns != TH_NS_HTML && memcmp(name, "xlink:href", 10) == 0)) {
        return 0;
    }
    if (name_len > 6 && memcmp(name, "xlink:", 6) == 0) {
        if (element->ns == TH_NS_HTML) {
            return 1;
        }
        const char *local = name + 6;
        switch (name_len - 6) {
        case 4: /* xlink:href returned above */
            return memcmp(local, "role", 4) != 0 && memcmp(local, "show", 4) != 0 && memcmp(local, "type", 4) != 0;
        case 5:
            return memcmp(local, "title", 5) != 0;
        case 7:
            return memcmp(local, "actuate", 7) != 0 && memcmp(local, "arcrole", 7) != 0;
        default:
            return 1;
        }
    }
    if (memcmp(name, "xml:", 4) != 0) {
        return 0;
    }
    return element->ns == TH_NS_HTML || !((name_len == 8 && memcmp(name + 4, "lang", 4) == 0) ||
                                          (name_len == 9 && memcmp(name + 4, "space", 5) == 0));
}

/* ser_xml_left_out for an element whose name is no HTML, SVG or MathML one. */
SER_NOINLINE static int ser_xml_name_left_out(sbuf *out, th_tree *tree, th_node *element,
                                              const th_serialize_opts *opts) {
    int name_class = xml_element_name_class(element->text, element->text_len);
    if (name_class == TH_XML_NAME_BARE || name_class == TH_XML_NAME_INVALID) {
        return name_class == TH_XML_NAME_INVALID;
    }
    /* a name with a colon: one an HTML parse made keeps it in its local name, which XML cannot spell */
    if (element->html_attrs && tree->xml) {
        return 1;
    }
    if (name_class == TH_XML_NAME_RESERVED) {
        return !tree->xml && opts->xml_prefixes != TH_XML_PREFIXES_KEEP;
    }
    return ser_xml_prefix_unbound(out, tree, opts, NULL, element->text, ser_xml_qname_prefix_len(element->text));
}

/* Whether the XML output leaves element out, writing its children in its place: XML has no spelling for its name, or
   nothing binds its prefix. The element is entered into the prefix walk first, so its own declarations count. */
static inline int ser_xml_left_out(sbuf *out, th_tree *tree, th_node *element, const th_serialize_opts *opts) {
    ser_xml_prefixes_pass(out, tree, element, opts);
    return element->atom == TH_TAG_UNKNOWN && ser_xml_name_left_out(out, tree, element, opts);
}

static Py_ssize_t th_clone_seen_slot(const uint64_t *slots, Py_ssize_t cap, uint64_t key) {
    Py_ssize_t index = (Py_ssize_t)(th_key_mix(key) & (uint64_t)(cap - 1));
    while (slots[index] != 0 && slots[index] != key) {
        index = (index + 1) & (cap - 1);
    }
    return index;
}

int th_clone_seen_add(struct th_clone_seen **seen_slot, uint32_t values_seq) {
    if (*seen_slot == NULL) {
        *seen_slot = PyMem_Calloc(1, sizeof(struct th_clone_seen));
        if (*seen_slot == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;            /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    struct th_clone_seen *seen = *seen_slot;
    if ((seen->len + 1) * 2 > seen->cap) {
        Py_ssize_t cap = seen->cap == 0 ? 8 : seen->cap * 2;
        uint64_t *slots = PyMem_Calloc((size_t)cap, sizeof(uint64_t));
        if (slots == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        for (Py_ssize_t index = 0; index < seen->cap; index++) {
            if (seen->slots[index] != 0) {
                slots[th_clone_seen_slot(slots, cap, seen->slots[index])] = seen->slots[index];
            }
        }
        PyMem_Free(seen->slots);
        seen->slots = slots;
        seen->cap = cap;
    }
    uint64_t key = (uint64_t)values_seq + 1;
    Py_ssize_t index = th_clone_seen_slot(seen->slots, seen->cap, key);
    if (seen->slots[index] == key) {
        return 0;
    }
    seen->slots[index] = key;
    seen->len++;
    return 1;
}

/* A parser rebuilds selectedcontent from its option. Leave an over-budget copy empty to avoid
   dropping attributes such as a script type after writing the start of the copy. */
int ser_option_refused(const sbuf *out, th_tree *tree, th_node *target) {
    const struct th_clone_seen *seen = out->clone_seen;
    if (seen == NULL || out->failed) { /* GCOVR_EXCL_BR_LINE: only an allocation failure sets failed */
        return 0;
    }
    Py_ssize_t remaining = ser_clone_budget(out);
    for (th_node *node = target->first_child; node != NULL; node = preorder_next(node, target)) {
        TH_WORK_STEP();
        if (node->type != TH_NODE_ELEMENT || !(node->tag_flags & TH_ELEM_IMPLIED) || !node->attr_count) {
            continue;
        }
        Py_ssize_t cost = ser_clone_attrs_cost(tree, node);
        uint64_t key = (uint64_t)th_node_values_seq(node) + 1;
        if (cost > remaining && seen->slots[th_clone_seen_slot(seen->slots, seen->cap, key)] == key) {
            return 1;
        }
        remaining -= cost + 4 * node->attr_count;
        /* Bound earlier attributes after escaping. Stop scanning as soon as no later repeat can fit. */
        for (Py_ssize_t index = 0; index < node->attr_count && remaining > 0; index++) {
            const th_node_attr *attr = &node->attrs[index];
            for (Py_ssize_t pos = 0; pos < attr->value_len && remaining > 0; pos++) {
                Py_UCS4 ch = attr->value[pos];
                if (sbuf_named_special(ch) || ch == '\n' || ch == '\t') {
                    remaining -= ch < 128 ? 5 : (Py_ssize_t)strlen(th_entity_name(ch)) + 1;
                }
            }
        }
    }
    return 0;
}

void th_clone_seen_free(struct th_clone_seen *seen) {
    if (seen != NULL) {
        PyMem_Free(seen->slots);
        PyMem_Free(seen);
    }
}

/* Whether element or one of its ancestors is a text-only element. Each element walked keeps its answer for the rest of
   the output, so the comments of a deep tree walk each ancestor once rather than once per comment. */
static struct th_text_only_seen *ser_walked(sbuf *out) {
    if (out->text_only_seen == NULL) {
        out->text_only_seen = PyMem_Calloc(1, sizeof(struct th_text_only_seen));
        if (out->text_only_seen == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            out->failed = 1;               /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    return out->text_only_seen;
}

static Py_ssize_t ser_parent_contexts(sbuf *out, th_tree *tree, const th_node *parent);

/* Whether a reparse may read element, a foreign element the output writes a script, raw-text or RCDATA tag for, as the
   HTML element of that name, whose end tag the tokenizer finds even in comment data: where a breakout before it pops
   the foreign content it stands in, or a foreign parent the walk cannot follow leaves its context open. A tree as the
   parser left it reparses each foreign element as foreign, so it skips the walk. */
int ser_foreign_text_only(sbuf *out, th_tree *tree, const th_node *element) {
    if (element->type != TH_NODE_ELEMENT || element->ns == TH_NS_HTML ||
        (ser_tree_as_parsed(tree) && !th_tree_reparse_hazard(tree))) {
        return 0;
    }
    uint16_t atom = ser_reparsed_atom(element);
    uint8_t flags = th_tag_flags(atom);
    if (!(flags & TH_TAG_RCDATA) && !is_rawtext_tag(atom, flags, tree->scripting)) {
        return 0;
    }
    if (ser_walked(out) == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return 0;                  /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return (ser_parent_contexts(out, tree, element) & (SER_CONTEXT(SER_IN_RAWTEXT) | SER_CONTEXT(SER_IN_RCDATA))) != 0;
}

/* The climb asks the walk about foreign elements only inside the output, up to the node it starts at, where the walk
   reaches. */
SER_NOINLINE int ser_in_text_only(sbuf *out, th_tree *tree, const th_node *element) {
    struct th_text_only_seen *walked = ser_walked(out);
    if (walked == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return 0;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_node_map *seen = &walked->map;
    Py_ssize_t verdict = TH_TEXT_ONLY_OUTSIDE;
    const th_node *walk = element;
    int written = 1;
    while (walk != NULL) {
        TH_WORK_STEP();
        Py_ssize_t known = th_node_map_find(seen, walk);
        if (known != 0) {
            verdict = known;
            break;
        }
        written &= walk != out->written_parent;
        if (ser_text_only_parent(walk) || (written && ser_foreign_text_only(out, tree, walk))) {
            verdict = TH_TEXT_ONLY_INSIDE;
            break;
        }
        written &= walk != out->context_root;
        walk = walk->parent;
    }
    for (const th_node *node = element; node != walk; node = node->parent) {
        if (th_node_map_insert(seen, node, verdict) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            out->failed = 1;                               /* GCOVR_EXCL_LINE: allocation-failure path */
            break;                                         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    return verdict == TH_TEXT_ONLY_INSIDE;
}

void th_text_only_seen_free(struct th_text_only_seen *seen) {
    if (seen != NULL) {
        PyMem_Free(seen->map.entries);
        PyMem_Free(seen->reparse.entries);
        PyMem_Free(seen->path);
        PyMem_Free(seen->frames);
        PyMem_Free(seen->starts.entries);
        PyMem_Free(seen);
    }
}

static int ser_attr_name_is(th_tree *tree, const th_node_attr *attr, const char *name) {
    Py_ssize_t len;
    const char *written = th_attr_name(tree, attr->name_atom, &len);
    if (len != (Py_ssize_t)strlen(name)) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (lower_ascii((unsigned char)written[index]) != (unsigned char)name[index]) {
            return 0;
        }
    }
    return 1;
}

/* Whether text[0..len) spells lower, a name of len characters, in any ASCII case. */
static int ser_spells(const Py_UCS4 *text, Py_ssize_t len, const char *lower) {
    for (Py_ssize_t index = 0; index < len; index++) {
        if (lower_ascii(text[index]) != (Py_UCS4)(unsigned char)lower[index]) {
            return 0;
        }
    }
    return 1;
}

static int ser_attr_value_is(const th_node_attr *attr, const char *value) {
    return attr->value_len == (Py_ssize_t)strlen(value) && ser_spells(attr->value, attr->value_len, value);
}

/* A reparse lowercases attribute names and keeps the first encoding, and a sorted output can put any of them first,
   so annotation-xml counts as an HTML integration point only when each of its encodings names HTML. */
static int ser_annotation_reparses_html(th_tree *tree, const th_node *element) {
    int html = 0;
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        TH_WORK_STEP();
        const th_node_attr *attr = &element->attrs[index];
        if (!ser_attr_name_is(tree, attr, "encoding")) {
            continue;
        }
        if (!ser_attr_value_is(attr, "text/html") && !ser_attr_value_is(attr, "application/xhtml+xml")) {
            return 0;
        }
        html = 1;
    }
    return html;
}

/* Whether a reparse can break out of foreign content at element's start tag: a breakout name, or a font with a color,
   face or size attribute. surely leaves out the tags a writer may not write, by drops (the sbuf field): the minifier
   drops the start tag of a body or head under the html element (mini_omit_start_tag), the lossless writer may drop
   the start tag of an element the parser implied, and the parser's copy of an unclosed font can go out without its
   attributes. */
static int ser_breaks_out(th_tree *tree, const th_node *element, uint16_t atom, int surely, int drops) {
    int implied = (element->tag_flags & TH_ELEM_IMPLIED) != 0;
    if (surely && ((implied && (drops == SER_DROPS_IMPLIED_TAGS || atom == TH_TAG_FONT)) ||
                   (drops == SER_DROPS_OPTIONAL_TAGS && (atom == TH_TAG_BODY || atom == TH_TAG_HEAD) &&
                    ser_under_html_element(element)))) {
        return 0;
    }
    if (atom != TH_TAG_FONT) {
        return is_foreign_breakout(atom);
    }
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        TH_WORK_STEP();
        const th_node_attr *attr = &element->attrs[index];
        if (ser_attr_name_is(tree, attr, "color") || ser_attr_name_is(tree, attr, "face") ||
            ser_attr_name_is(tree, attr, "size")) {
            return 1;
        }
    }
    return 0;
}

/* The start tags HTML content ignores, or the minifier leaves out, so their children read where the element's own
   start tag would. */
static int ser_start_tag_ignored(uint16_t atom) {
    switch (atom) {
    case TH_TAG_HTML:
    case TH_TAG_HEAD:
    case TH_TAG_BODY:
    case TH_TAG_FRAMESET:
    case TH_TAG_FRAME:
    case TH_TAG_CAPTION:
    case TH_TAG_COL:
    case TH_TAG_COLGROUP:
    case TH_TAG_TBODY:
    case TH_TAG_THEAD:
    case TH_TAG_TFOOT:
    case TH_TAG_TR:
    case TH_TAG_TD:
    case TH_TAG_TH:
        return 1;
    default:
        return 0;
    }
}

/* The start tags that close a table cell or caption whatever lies between, foreign content and integration points
   included: an HTML parser in a cell or caption closes it at one of these, unless a table or template opened in
   between holds it. */
static int ser_closes_cell(uint16_t atom) {
    return ser_start_tag_ignored(atom) && atom != TH_TAG_HTML && atom != TH_TAG_HEAD && atom != TH_TAG_BODY &&
           atom != TH_TAG_FRAMESET && atom != TH_TAG_FRAME;
}

/* Whether element, a table part read by HTML rules while a table is open, stands where the table insertion modes put
   it, under the element open above it: a section, caption or column group under a table, a column under a table or
   column group, a row under a table or section, a cell under a row, section or table. A reparse then opens it there,
   inside the section or row it implies, with its children in the same context; elsewhere its start tag may close the
   cell or table it stands in. An open select changes nothing: the parser reads its content by the rules of the mode
   around it. The walk passes an element below its root, whose parent is an element. */
static int ser_table_part_placed(const th_node *element, uint16_t atom, const th_node *open) {
    const th_node *parent = element->parent;
    if (open != parent || parent->ns != TH_NS_HTML) {
        return 0;
    }
    uint16_t above = ser_reparsed_atom(parent);
    if (atom == TH_TAG_COL) {
        return above == TH_TAG_TABLE || above == TH_TAG_COLGROUP;
    }
    int section = above == TH_TAG_TBODY || above == TH_TAG_THEAD || above == TH_TAG_TFOOT;
    if (atom == TH_TAG_TR) {
        return above == TH_TAG_TABLE || section;
    }
    if (atom == TH_TAG_TD || atom == TH_TAG_TH) {
        return above == TH_TAG_TR || above == TH_TAG_TABLE || section;
    }
    /* the caller passes a name that closes a cell, so a caption, column group or section is left */
    return above == TH_TAG_TABLE;
}

/* Whether a reparse that reads atom's start tag by HTML rules, under an element of value top, opens no element for it:
   "in body" ignores html, head, body, frame and the table parts, and only an open table, or a template whose content
   reads by a table mode (ser_template_mode), gives the table parts rules of their own. A frameset may instead replace
   the body while the frameset-ok flag allows it; the frameset modes then ignore every later tag but noframes, whose
   content is raw text, so nothing after it reads as markup. */
static int ser_start_tag_dropped(uint16_t atom, Py_ssize_t top) {
    return ser_start_tag_ignored(atom) && (!ser_closes_cell(atom) || !(top & SER_IN_TABLE));
}

/* The start tags "in template" reads by the rules for head content, which leave the template's insertion mode be. */
static int ser_template_keeps_mode(uint16_t atom) {
    switch (atom) {
    case TH_TAG_BASE:
    case TH_TAG_BASEFONT:
    case TH_TAG_BGSOUND:
    case TH_TAG_LINK:
    case TH_TAG_META:
    case TH_TAG_NOFRAMES:
    case TH_TAG_SCRIPT:
    case TH_TAG_STYLE:
    case TH_TAG_TEMPLATE:
    case TH_TAG_TITLE:
        return 1;
    default:
        return 0;
    }
}

enum { SER_TEMPLATE_BODY, SER_TEMPLATE_TABLE, SER_TEMPLATE_UNSURE };

/* How a reparse reads the content of template, an element whose start tag HTML rules read: the first start tag in it
   past those of ser_template_keeps_mode sets the template's insertion mode for the rest, a table mode for a table part
   and "in body" for any other. Content without one holds no element either reads differently. The lossless writer may
   leave out the start tag of an element the parser implied, so the walk cannot tell from one. */
static int ser_template_mode(const th_node *template, int drops) {
    const th_node *node = template->first_child;
    while (node != NULL) {
        TH_WORK_STEP();
        if (node->type == TH_NODE_CONTENT && node->first_child != NULL) {
            node = node->first_child;
            continue;
        }
        if (node->type == TH_NODE_ELEMENT && !ser_template_keeps_mode(ser_reparsed_atom(node))) {
            if ((node->tag_flags & TH_ELEM_IMPLIED) && drops == SER_DROPS_IMPLIED_TAGS) {
                return SER_TEMPLATE_UNSURE;
            }
            return ser_closes_cell(ser_reparsed_atom(node)) ? SER_TEMPLATE_TABLE : SER_TEMPLATE_BODY;
        }
        while (node->next_sibling == NULL && node->parent != template) {
            node = node->parent;
        }
        node = node->next_sibling;
    }
    return SER_TEMPLATE_TABLE;
}

/* The elements that put a marker in the list of active formatting elements, so that an a or nobr inside them leaves
   one outside alone. */
static int ser_formatting_marker(uint16_t atom) {
    return atom == TH_TAG_TD || atom == TH_TAG_TH || atom == TH_TAG_CAPTION || atom == TH_TAG_APPLET ||
           atom == TH_TAG_OBJECT || atom == TH_TAG_MARQUEE || atom == TH_TAG_TEMPLATE;
}

/* Where the children of element, a foreign element of the name atom in context (svg, MathML, or annotation-xml),
   read: as HTML at an integration point, at a MathML text integration point as such, else as foreign content. */
static int ser_foreign_child_context(th_tree *tree, const th_node *element, uint16_t atom, int context) {
    if (context == SER_IN_SVG) {
        return atom == TH_TAG_FOREIGNOBJECT || atom == TH_TAG_DESC || atom == TH_TAG_TITLE ? SER_IN_HTML : SER_IN_SVG;
    }
    if (context == SER_IN_ANNOTATION && atom == TH_TAG_SVG) {
        return SER_IN_SVG;
    }
    if (atom == TH_TAG_MI || atom == TH_TAG_MO || atom == TH_TAG_MN || atom == TH_TAG_MS || atom == TH_TAG_MTEXT) {
        return SER_IN_TEXT_INTEGRATION;
    }
    if (atom == TH_TAG_ANNOTATION_XML) {
        return ser_annotation_reparses_html(tree, element) ? SER_IN_HTML : SER_IN_ANNOTATION;
    }
    return SER_IN_MATHML;
}

/* Where a reparse reads the children of element once it reads its start tag in context, by the tag name the output
   writes whatever namespace the tree gives the element. A breakout start tag pops foreign content, and its children
   read as HTML. */
static int ser_child_context(th_tree *tree, const th_node *element, uint16_t atom, int context, int drops) {
    switch (context) {
    case SER_IN_RAWTEXT:
    case SER_IN_RCDATA:
        return context;
    case SER_IN_SVG:
    case SER_IN_ANNOTATION:
    case SER_IN_MATHML:
        return ser_breaks_out(tree, element, atom, 1, drops) ? SER_IN_HTML
                                                             : ser_foreign_child_context(tree, element, atom, context);
    case SER_IN_TEXT_INTEGRATION:
        if (atom == TH_TAG_MGLYPH || atom == TH_TAG_MALIGNMARK) {
            return SER_IN_MATHML;
        }
        if (ser_start_tag_ignored(atom)) {
            return SER_IN_TEXT_INTEGRATION;
        }
        TH_FALLTHROUGH;
    default:
        if (atom == TH_TAG_SVG) {
            return SER_IN_SVG;
        }
        if (atom == TH_TAG_MATH) {
            return SER_IN_MATHML;
        }
        if (th_tag_flags(atom) & TH_TAG_RCDATA) {
            return SER_IN_RCDATA;
        }
        /* where the walk cannot tell a template's insertion mode, its content reads as foreign content would, which
           escapes the raw text below it */
        if (atom == TH_TAG_TEMPLATE && ser_template_mode(element, drops) == SER_TEMPLATE_UNSURE) {
            return SER_IN_SVG;
        }
        if (!is_rawtext_tag(atom, th_tag_flags(atom), tree->scripting)) {
            return SER_IN_HTML;
        }
        /* an element written as raw text holds only text; one that is not, as a fragment root named style, writes its
           children as markup inside raw text, where an end tag of its name ends it, so they read as RCDATA does */
        return is_rawtext_element(element, tree->scripting) ? SER_IN_RAWTEXT : SER_IN_RCDATA;
    }
}

static int ser_context_foreign(int context) {
    return context >= SER_IN_SVG;
}

/* The contexts where a start tag takes HTML tree-construction rules, so it can close a cell or reopen a formatting
   element; raw text and RCDATA read every tag as text. */
static int ser_context_html(int context) {
    return context == SER_IN_HTML || context == SER_IN_TEXT_INTEGRATION;
}

/* Grow one of the walk's arrays to hold count + 1 entries; 0 on failure, which marks the output failed. */
static int ser_walk_reserve(sbuf *out, void **array, Py_ssize_t *cap, Py_ssize_t count, size_t size) {
    if (count < *cap) {
        return 1;
    }
    size_t grown_cap;
    size_t bytes;
    int grew = th_grow_cap((size_t)count + 1, (size_t)*cap, 16, size, &grown_cap, &bytes);
    if (!grew) {         /* GCOVR_EXCL_BR_LINE: size overflow needs a deeper tree than memory holds */
        out->failed = 1; /* GCOVR_EXCL_LINE: size-overflow path */
        return 0;        /* GCOVR_EXCL_LINE: size-overflow path */
    }
    void *grown = PyMem_Realloc(*array, bytes);
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        out->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return 0;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    *array = grown;
    *cap = (Py_ssize_t)grown_cap;
    return 1;
}

/* The elements whose open copy a later HTML start tag may close without an end tag: a p before a block, an item before
   the next, a heading before a heading, an option, a ruby annotation, a button. */
static int ser_closable(uint16_t atom) {
    switch (atom) {
    case TH_TAG_P:
    case TH_TAG_LI:
    case TH_TAG_DD:
    case TH_TAG_DT:
    case TH_TAG_H1:
    case TH_TAG_H2:
    case TH_TAG_H3:
    case TH_TAG_H4:
    case TH_TAG_H5:
    case TH_TAG_H6:
    case TH_TAG_OPTION:
    case TH_TAG_OPTGROUP:
    case TH_TAG_RUBY:
    case TH_TAG_RB:
    case TH_TAG_RP:
    case TH_TAG_RT:
    case TH_TAG_RTC:
    case TH_TAG_BUTTON:
        return 1;
    default:
        return 0;
    }
}

/* The tree-order state a reparse carries past element, read in context, to its children: the names of the open
   elements, and, while HTML rules read the tags, whether a table mode reads them, whether an a or nobr is open
   since the last marker, whether a select is open, whether the HTML elements open since the last foreign one sit on a
   MathML text integration point or on any integration point (ser_simulate marks the second), and whether one of them
   is an element a start tag may close. Closing it exposes that integration point, where mglyph and malignmark read as
   MathML, and where an end tag of its name closes it. */
static Py_ssize_t ser_carried(Py_ssize_t carried, const th_node *element, uint16_t atom, int context, int drops) {
    carried |= SER_NAME(atom);
    if (!ser_context_html(context)) {
        return carried & ~(SER_OVER_TEXT_INTEGRATION | SER_OVER_INTEGRATION | SER_CLOSABLE_OPEN);
    }
    if (context == SER_IN_TEXT_INTEGRATION) {
        carried |= SER_OVER_TEXT_INTEGRATION;
    }
    if (atom == TH_TAG_TABLE || ser_closes_cell(atom)) {
        carried |= SER_IN_TABLE;
    }
    /* a template reads its content by the mode its first start tag picks, whatever table is open around it */
    if (atom == TH_TAG_TEMPLATE) {
        carried =
            ser_template_mode(element, drops) == SER_TEMPLATE_BODY ? carried & ~SER_IN_TABLE : carried | SER_IN_TABLE;
    }
    if (ser_formatting_marker(atom)) {
        carried &= ~SER_FORMATTING_OPEN;
    }
    if (atom == TH_TAG_A || atom == TH_TAG_NOBR) {
        carried |= SER_FORMATTING_OPEN;
    }
    if (atom == TH_TAG_SELECT) {
        carried |= SER_IN_SELECT;
    }
    if (ser_closable(atom) && (carried & (SER_OVER_TEXT_INTEGRATION | SER_OVER_INTEGRATION))) {
        carried |= SER_CLOSABLE_OPEN;
    }
    return carried;
}

/* The contexts a reparse may read element's children in, given the value its parent holds: the set its start tag may
   read in and the carried bits. readings, when not NULL, receives the set the start tag reads in. Below foreign
   content, a parent may have been popped by a breakout or a tag whose effect the simulation did not follow, so its
   children may read where that pop lands too: in HTML, or below a MathML text integration point when foreign content
   or one such point is open above. A pop among HTML elements stops at an integration point, which is special. */
static Py_ssize_t ser_children_contexts(th_tree *tree, const th_node *element, Py_ssize_t parent, Py_ssize_t *readings,
                                        int drops) {
    Py_ssize_t start = parent & SER_ALL_CONTEXTS;
    if ((parent & SER_SIMULATED) && (start & (SER_FOREIGN_CONTEXTS | SER_CONTEXT(SER_IN_HTML)))) {
        start |= SER_CONTEXT(SER_IN_HTML);
        if ((start & SER_FOREIGN_CONTEXTS) || (parent & SER_OVER_TEXT_INTEGRATION)) {
            start |= SER_CONTEXT(SER_IN_TEXT_INTEGRATION);
        }
    }
    if (readings != NULL) {
        *readings = start;
    }
    uint16_t atom = ser_reparsed_atom(element);
    Py_ssize_t children = 0;
    for (int context = SER_IN_HTML; context <= SER_IN_ANNOTATION; context++) {
        if (start & SER_CONTEXT(context)) {
            children |= SER_CONTEXT(ser_child_context(tree, element, atom, context, drops)) |
                        ser_carried(parent & SER_CARRIED, element, atom, context, drops);
        }
    }
    /* Children read as raw text while the start tag may read where text does not stay text only below a raw-text
       element, which the writers then write escaped, its children as markup. Where a reparse does open raw text there,
       a nested raw-text element's literal text could spell its end tag, so those children read as in RCDATA, which a
       written end tag ends. */
    if ((children & SER_CONTEXT(SER_IN_RAWTEXT)) && (start & ~SER_RAW_TEXT_CONTEXTS)) {
        children = (children & ~SER_CONTEXT(SER_IN_RAWTEXT)) | SER_CONTEXT(SER_IN_RCDATA);
    }
    return children | (parent & SER_SIMULATED);
}

typedef struct ser_reparse_frame {
    const th_node *node;
    Py_ssize_t value;
    /* an HTML void element read as foreign content: it writes no end tag, so it stays open to its parent's */
    int open_void;
    /* the frame of the RCDATA element this one's end tag ends, as an element of the same name inside it, or 0 */
    Py_ssize_t closes;
} ser_reparse_frame;

static int ser_note(sbuf *out, th_node_map *map, const th_node *node, Py_ssize_t value) {
    if (th_node_map_insert(map, node, value) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        out->failed = 1;                            /* GCOVR_EXCL_LINE: allocation-failure path */
        return 0;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return 1;
}

/* A breakout popped node: its later children read where the pop landed, which a walk that stops following the reparse
   exactly takes from here. A void element left open in foreign content has no entry to change. */
static void ser_note_popped(struct th_text_only_seen *walked, const th_node *node, Py_ssize_t landing) {
    th_node_map_entry *entry = &walked->reparse.entries[th_node_map_slot(&walked->reparse, node)];
    if (entry->node == node) {
        entry->value = landing | SER_SIMULATED;
    }
}

/* frames an end tag no open element answers looks through before the walk gives up on following it */
#define SER_END_SCAN 32

#define SER_END_OWN_IN_BODY 1
#define SER_END_OWN_IN_TABLE 2

/* The end tags an insertion mode reads by rules of their own rather than those for any other end tag: "in body"
   has rules for these, select among them, and the formatting names, which run the adoption agency; the table modes
   add rules for their parts. No mode reads option or optgroup end tags by rules of their own. */
static const uint8_t ser_end_tag_rules[TH_TAG_XMP + 1] = {
    [TH_TAG_ADDRESS] = SER_END_OWN_IN_BODY,    [TH_TAG_APPLET] = SER_END_OWN_IN_BODY,
    [TH_TAG_ARTICLE] = SER_END_OWN_IN_BODY,    [TH_TAG_ASIDE] = SER_END_OWN_IN_BODY,
    [TH_TAG_BLOCKQUOTE] = SER_END_OWN_IN_BODY, [TH_TAG_BODY] = SER_END_OWN_IN_BODY,
    [TH_TAG_BR] = SER_END_OWN_IN_BODY,         [TH_TAG_BUTTON] = SER_END_OWN_IN_BODY,
    [TH_TAG_CENTER] = SER_END_OWN_IN_BODY,     [TH_TAG_DD] = SER_END_OWN_IN_BODY,
    [TH_TAG_DETAILS] = SER_END_OWN_IN_BODY,    [TH_TAG_DIALOG] = SER_END_OWN_IN_BODY,
    [TH_TAG_DIR] = SER_END_OWN_IN_BODY,        [TH_TAG_DIV] = SER_END_OWN_IN_BODY,
    [TH_TAG_DL] = SER_END_OWN_IN_BODY,         [TH_TAG_DT] = SER_END_OWN_IN_BODY,
    [TH_TAG_FIELDSET] = SER_END_OWN_IN_BODY,   [TH_TAG_FIGCAPTION] = SER_END_OWN_IN_BODY,
    [TH_TAG_FIGURE] = SER_END_OWN_IN_BODY,     [TH_TAG_FOOTER] = SER_END_OWN_IN_BODY,
    [TH_TAG_FORM] = SER_END_OWN_IN_BODY,       [TH_TAG_H1] = SER_END_OWN_IN_BODY,
    [TH_TAG_H2] = SER_END_OWN_IN_BODY,         [TH_TAG_H3] = SER_END_OWN_IN_BODY,
    [TH_TAG_H4] = SER_END_OWN_IN_BODY,         [TH_TAG_H5] = SER_END_OWN_IN_BODY,
    [TH_TAG_H6] = SER_END_OWN_IN_BODY,         [TH_TAG_HEADER] = SER_END_OWN_IN_BODY,
    [TH_TAG_HGROUP] = SER_END_OWN_IN_BODY,     [TH_TAG_HTML] = SER_END_OWN_IN_BODY,
    [TH_TAG_LI] = SER_END_OWN_IN_BODY,         [TH_TAG_LISTING] = SER_END_OWN_IN_BODY,
    [TH_TAG_MAIN] = SER_END_OWN_IN_BODY,       [TH_TAG_MARQUEE] = SER_END_OWN_IN_BODY,
    [TH_TAG_MENU] = SER_END_OWN_IN_BODY,       [TH_TAG_NAV] = SER_END_OWN_IN_BODY,
    [TH_TAG_OBJECT] = SER_END_OWN_IN_BODY,     [TH_TAG_OL] = SER_END_OWN_IN_BODY,
    [TH_TAG_P] = SER_END_OWN_IN_BODY,          [TH_TAG_PRE] = SER_END_OWN_IN_BODY,
    [TH_TAG_SEARCH] = SER_END_OWN_IN_BODY,     [TH_TAG_SECTION] = SER_END_OWN_IN_BODY,
    [TH_TAG_SELECT] = SER_END_OWN_IN_BODY,     [TH_TAG_SUMMARY] = SER_END_OWN_IN_BODY,
    [TH_TAG_TEMPLATE] = SER_END_OWN_IN_BODY,   [TH_TAG_UL] = SER_END_OWN_IN_BODY,
    [TH_TAG_CAPTION] = SER_END_OWN_IN_TABLE,   [TH_TAG_COL] = SER_END_OWN_IN_TABLE,
    [TH_TAG_COLGROUP] = SER_END_OWN_IN_TABLE,  [TH_TAG_TABLE] = SER_END_OWN_IN_TABLE,
    [TH_TAG_TBODY] = SER_END_OWN_IN_TABLE,     [TH_TAG_TD] = SER_END_OWN_IN_TABLE,
    [TH_TAG_TFOOT] = SER_END_OWN_IN_TABLE,     [TH_TAG_TH] = SER_END_OWN_IN_TABLE,
    [TH_TAG_THEAD] = SER_END_OWN_IN_TABLE,     [TH_TAG_TR] = SER_END_OWN_IN_TABLE,
};

/* Whether the insertion mode top's carried state allows reads an end tag of atom by the rules for any other end tag:
   "in body" with no table or template open, a table mode inside one. An open select keeps the mode around it. */
static int ser_end_tag_plain(uint16_t atom, Py_ssize_t top) {
    int own = ser_end_tag_rules[atom] | ((th_tag_flags(atom) & TH_TAG_FORMATTING) ? SER_END_OWN_IN_BODY : 0);
    if (top & SER_IN_TABLE) {
        return own == 0;
    }
    return !(own & SER_END_OWN_IN_BODY);
}

/* Whether the element of frame at is an HTML element in a reparse: one read where HTML rules create elements, other
   than an svg or math start tag, which opens foreign content, and an mglyph or malignmark at a MathML text
   integration point, which stays MathML. */
static int ser_frame_html(const ser_reparse_frame *frames, Py_ssize_t at) {
    uint16_t open = ser_reparsed_atom(frames[at].node);
    int read = ser_context_of(frames[at - 1].value);
    if (ser_context_foreign(read) || open == TH_TAG_SVG || open == TH_TAG_MATH) {
        return 0;
    }
    return read != SER_IN_TEXT_INTEGRATION || (open != TH_TAG_MGLYPH && open != TH_TAG_MALIGNMARK);
}

/* Whether the element of frame at is special: an HTML one by its name, a foreign one when it is an integration point,
   whose children read as HTML, or an annotation-xml. */
static int ser_frame_special(const ser_reparse_frame *frames, Py_ssize_t at, int html) {
    if (html) {
        return (th_tag_flags(ser_reparsed_atom(frames[at].node)) & TH_TAG_SPECIAL) != 0;
    }
    int children = ser_context_of(frames[at].value);
    return !ser_context_foreign(children) || children == SER_IN_ANNOTATION;
}

/* Whether open, an element on the walk's stack, has the tag name of element's end tag: by atom, or, for names
   without one, by the name each writes, compared as the tokenizer and tree builder do, in ASCII lowercase. */
static int ser_same_name(const th_node *open, const th_node *element, uint16_t atom) {
    if (ser_reparsed_atom(open) != atom) {
        return 0;
    }
    if (atom != TH_TAG_UNKNOWN) {
        return 1;
    }
    if (open->text_len != element->text_len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < open->text_len; index++) {
        if (lower_ascii(open->text[index]) != lower_ascii(element->text[index])) {
            return 0;
        }
    }
    return 1;
}

/* What an end tag of element, which no element on top of the walk's stack answers, does in a reparse: the frame of the
   element it closes, popping every frame from there up, 0 when the reparse ignores it, or -1 when the walk cannot tell.
   Foreign content tries each foreign element's name down to the first HTML element. The HTML rules for any other end
   tag then try each element from the top: an HTML element of the name closes, a special element (an integration point
   is one) ends the look. A name with rules of its own, a column group on top (which any other end tag pops), and a
   look past SER_END_SCAN frames give -1; so do br and p, which break out of foreign content, as their start tags do,
   so no foreign element on the stack has their name. With a table or template open their insertion modes may ignore
   the tag where "in body" would close an element, so a close gives -1 there. */
static Py_ssize_t ser_end_tag_target(const ser_reparse_frame *frames, Py_ssize_t depth, const th_node *element,
                                     uint16_t atom) {
    Py_ssize_t at = depth;
    for (; at > 0 && depth - at < SER_END_SCAN; at--) {
        if (ser_frame_html(frames, at)) {
            break;
        }
        if (ser_same_name(frames[at].node, element, atom)) {
            return at;
        }
    }
    Py_ssize_t top = frames[depth].value;
    /* An end tag whose start tag HTML rules would ignore closes no element once it reaches them: html and body move
       "in body" to the "after body" modes, which hand every later tag back to it as it was, the table and template
       modes ignore both, and no HTML element of the other names is open where no table or template is. The base frame
       holds an element only where HTML rules read its start tag, as an HTML element. */
    if (ser_start_tag_dropped(atom, top)) {
        return (at > 0 ? ser_frame_html(frames, at) : frames[0].node != NULL) ? 0 : -1;
    }
    if (!ser_end_tag_plain(atom, top)) {
        return -1;
    }
    for (at = depth; at > 0 && depth - at < SER_END_SCAN; at--) {
        int html = ser_frame_html(frames, at);
        if (html && at == depth && ser_reparsed_atom(frames[at].node) == TH_TAG_COLGROUP) {
            return -1;
        }
        if (html && ser_same_name(frames[at].node, element, atom)) {
            return (top & SER_IN_TABLE) ? -1 : at;
        }
        if (ser_frame_special(frames, at, html)) {
            return 0;
        }
    }
    /* a special element in the base frame ends the look (ser_simulate puts one there only where it stays open) */
    if (at != 0 || frames[0].node == NULL) {
        return -1;
    }
    uint16_t below = ser_reparsed_atom(frames[0].node);
    return below != atom && (th_tag_flags(below) & TH_TAG_SPECIAL) && !(below == TH_TAG_COLGROUP && depth == 0) ? 0
                                                                                                                : -1;
}

/* The frame of the select a select or input start tag read by HTML rules pops in a reparse: the nearest HTML select on
   the walk's stack with nothing that bounds the default scope above it, 0 when something does, or -1 when the walk
   cannot tell, as past SER_END_SCAN frames or at the base, below which it does not follow the stack. A select is
   itself a scoping element. Below a tag HTML rules read the stack holds HTML elements down to an integration point,
   which bounds the scope, as any foreign element the look meets is. */
static Py_ssize_t ser_select_in_scope(const ser_reparse_frame *frames, Py_ssize_t depth) {
    for (Py_ssize_t at = depth; at > 0 && depth - at < SER_END_SCAN; at--) {
        if (!ser_frame_html(frames, at)) {
            return 0;
        }
        uint16_t open = ser_reparsed_atom(frames[at].node);
        if (open == TH_TAG_SELECT) {
            return at;
        }
        if (th_tag_flags(open) & TH_TAG_SCOPING) {
            return 0;
        }
    }
    return -1;
}

/* The integration point below the HTML elements open at depth, or NULL when breakouts popped the foreign content. Once
   a start tag closes HTML elements the walk does not follow, an end tag of the integration point's name may find it
   the current node and close it, as when a breakout popped a foreign element of that name, and the tags after it read
   as foreign content. */
static const th_node *ser_integration_below(const ser_reparse_frame *frames, Py_ssize_t depth) {
    Py_ssize_t at = depth;
    while (at > 0 && ser_frame_html(frames, at)) {
        at--;
    }
    return at > 0 ? frames[at].node : NULL;
}

/* The frame of the table a table start tag read by HTML rules closes in a reparse where the walk carries a table mode,
   0 when the tag opens a table where it stands, or -1 when the walk cannot tell, past SER_END_SCAN frames or at the
   base. The innermost table part or table open on the walk's stack picks the mode, whatever foster parenting placed
   above it: a cell or caption reads the tag by the "in body" rules, which open a nested table; a section, row, column
   group or table closes the table below it. The look passes foreign elements, which change no mode. A template whose
   content reads by a table mode never lies below the tag: the table part that picks the mode stops the walk, and the
   elements that leave "in template" be hold no HTML element but a template, which picks a mode of its own. */
static Py_ssize_t ser_table_closed(const ser_reparse_frame *frames, Py_ssize_t depth) {
    int part = 0;
    for (Py_ssize_t at = depth; at > 0 && depth - at < SER_END_SCAN; at--) {
        if (!ser_frame_html(frames, at)) {
            continue;
        }
        uint16_t open = ser_reparsed_atom(frames[at].node);
        if (open == TH_TAG_TABLE) {
            return at;
        }
        if (!part && (open == TH_TAG_TD || open == TH_TAG_TH || open == TH_TAG_CAPTION)) {
            return 0;
        }
        part |= ser_closes_cell(open);
    }
    return -1;
}

/* The frame of the element that opened the RCDATA the top of the walk's stack reads its children in: the lowest frame
   whose parent reads outside RCDATA, or 0 when the look passes SER_END_SCAN frames. The base frame, where root's svg
   or math start tag reads, never reads RCDATA, so the look stops above it. */
static Py_ssize_t ser_rcdata_opener(const ser_reparse_frame *frames, Py_ssize_t depth) {
    for (Py_ssize_t at = depth; depth - at < SER_END_SCAN; at--) {
        if (ser_context_of(frames[at - 1].value) != SER_IN_RCDATA) {
            return at;
        }
    }
    return 0;
}

/* Where element's end tag leaves a reparse that follows the walk exactly. The end tag pops the void elements foreign
   content left open above it, then element itself. One a breakout popped earlier closes what ser_end_tag_target finds,
   or nothing when no open element shares its name; where the walk cannot tell, it returns 0. The top then never reads
   raw text or RCDATA, which would take the tag as text: an element opened in either holds only elements read the same
   way, which close at their end tags or with the element that opened the RCDATA, and a pop lands where HTML or
   foreign content reads. */
static int ser_simulate_end(struct th_text_only_seen *walked, const th_node *element, Py_ssize_t *depth) {
    ser_reparse_frame *frames = walked->frames;
    uint16_t atom = ser_reparsed_atom(element);
    if (*depth > 0 && frames[*depth].node == element) {
        if (frames[*depth].closes != 0) {
            *depth = frames[*depth].closes - 1;
        } else if (!frames[*depth].open_void) {
            --*depth;
        }
        return 1;
    }
    /* a void element opens a frame unless the reparse ignores its start tag, and the writers give it no end tag */
    if (element->ns == TH_NS_HTML && is_serialize_void_atom(element->atom)) {
        return 1;
    }
    while (*depth > 0 && frames[*depth].open_void) {
        if (ser_reparsed_atom(frames[*depth].node) == atom) {
            return 0;
        }
        --*depth;
    }
    if (*depth > 0 && frames[*depth].node == element) {
        --*depth;
        return 1;
    }
    if (!(frames[*depth].value & SER_NAME(atom))) {
        return 1;
    }
    Py_ssize_t target = ser_end_tag_target(frames, *depth, element, atom);
    if (target > 0) {
        *depth = target - 1;
    }
    return target >= 0;
}

/* Follow a reparse of the output through root's subtree, whose start tag opens foreign content where its parent's
   value says, and keep in walked->reparse the contexts each node's children read in and in walked->starts the one
   each raw-text element's start tag reads in. The walk keeps the HTML parser's stack of open elements: a breakout
   start tag in foreign content pops the foreign elements to the nearest HTML element or integration point, the tags
   after it read there, and a later svg or math start tag opens foreign content again. Where the reparse depends on
   what the walk does not follow (a cell-closing tag no table holds, an a or nobr reopened over an open one, a select or
   input that closes a select the walk cannot find, a breakout a writer may leave out, an end tag that may close another
   open element, an element in RCDATA that may share the name of the element that opened it), the rest of the subtree
   takes every context its parents' may pop to, through ser_children_contexts. */
static void ser_simulate(sbuf *out, th_tree *tree, const th_node *root, Py_ssize_t base, Py_ssize_t fragment) {
    struct th_text_only_seen *walked = out->text_only_seen;
    int drops = (int)out->drops_start_tags;
    int exact = 1;
    Py_ssize_t scrambled = 0;
    /* the integration point a start tag the walk stopped at may leave an end tag of its name to close */
    const th_node *exposed = NULL;
    Py_ssize_t depth = 0;
    /* room for the base and the context element of an inner serialization */
    int reserved = ser_walk_reserve(out, (void **)&walked->frames, &walked->frames_cap, 1, sizeof(ser_reparse_frame));
    if (!reserved) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* The base frame holds root's parent when the output writes it and its children read as HTML, so a look down the
       stack can read its name. The walk does not follow the tags before root, which may have closed it; a reparse
       then closes an element further down where the walk sees it ignore an end tag, which lands in HTML unless a
       MathML text integration point lies below, so the parent stands in only where none does. */
    const th_node *below = root->parent;
    int open = fragment == 0 && below != out->written_parent && below != out->context_root &&
               below->type == TH_NODE_ELEMENT && (base & SER_ALL_CONTEXTS) == SER_CONTEXT(SER_IN_HTML) &&
               !(base & SER_OVER_TEXT_INTEGRATION);
    walked->frames[0] = (ser_reparse_frame){open ? below : NULL, base, 0, 0};
    /* root is an svg, math, mglyph or malignmark start tag read in HTML or at a MathML text integration point, which
       no rule that stops the walk following the reparse names, so a walk that stops has a parent value for each node */
    const th_node *node = root;
    for (;;) {
        TH_WORK_STEP();
        Py_ssize_t value =
            exact ? walked->frames[depth].value | SER_SIMULATED : th_node_map_find(&walked->reparse, node->parent);
        int is_void = node->type == TH_NODE_ELEMENT && node->ns == TH_NS_HTML && is_serialize_void_atom(node->atom);
        if (node == root && fragment != 0) {
            /* the context element of an inner serialization: the parser does not read its start tag */
            value = fragment | SER_SIMULATED;
            walked->frames[++depth] = (ser_reparse_frame){node, value, 0, 0};
        } else if (node->type == TH_NODE_ELEMENT) {
            uint16_t atom = ser_reparsed_atom(node);
            Py_ssize_t top = walked->frames[depth].value;
            int context = ser_context_of(top);
            if (exact && ser_context_foreign(context) && ser_breaks_out(tree, node, atom, 0, drops)) {
                if (ser_breaks_out(tree, node, atom, 1, drops)) {
                    Py_ssize_t landing = depth;
                    while (landing > 0 && ser_context_foreign(ser_context_of(walked->frames[landing].value))) {
                        landing--;
                    }
                    for (; depth > landing; depth--) {
                        ser_note_popped(walked, walked->frames[depth].node, walked->frames[landing].value);
                    }
                    top = walked->frames[depth].value;
                    context = ser_context_of(top);
                } else {
                    exact = 0;
                }
            }
            Py_ssize_t closes = 0;
            if (exact && context == SER_IN_RCDATA) {
                /* its end tag ends the element of its name the walk reads it in, earlier than the tree does; the
                   context element of an inner serialization, which a fragment parse takes no end tag for, only comes
                   here when it opens foreign content, so it opens no RCDATA */
                Py_ssize_t opener = ser_rcdata_opener(walked->frames, depth);
                if (opener == 0 && (top & SER_NAME(atom))) {
                    exact = 0;
                    scrambled = SER_CONTEXT(SER_IN_SVG);
                } else if (opener != 0 && ser_reparsed_atom(walked->frames[opener].node) == atom) {
                    closes = opener;
                }
            }
            /* an element whose start tag the reparse ignores opens no frame: its children read where its parent's do,
               and its end tag finds the stack as its parent left it */
            int dropped = exact && ser_context_html(context) && ser_start_tag_dropped(atom, top);
            /* a select or input start tag pops a select in scope, and a select's own start tag is then ignored */
            if (exact && ser_context_html(context) && (atom == TH_TAG_SELECT || atom == TH_TAG_INPUT) &&
                (top & SER_IN_SELECT)) {
                Py_ssize_t select = ser_select_in_scope(walked->frames, depth);
                if (select < 0) {
                    exact = 0;
                    scrambled = SER_CONTEXT(SER_IN_SVG);
                } else if (select > 0) {
                    for (; depth >= select; depth--) {
                        ser_note_popped(walked, walked->frames[depth].node, walked->frames[select - 1].value);
                    }
                    top = walked->frames[depth].value;
                    context = ser_context_of(top);
                    dropped = atom == TH_TAG_SELECT;
                }
            }
            /* a table start tag a table mode reads closes the open table first, then reads by the mode that leaves */
            while (exact && ser_context_html(context) && atom == TH_TAG_TABLE && (top & SER_IN_TABLE)) {
                Py_ssize_t table = ser_table_closed(walked->frames, depth);
                if (table == 0) {
                    break;
                }
                if (table < 0) {
                    exact = 0;
                    scrambled = SER_CONTEXT(SER_IN_SVG);
                    break;
                }
                for (; depth >= table; depth--) {
                    ser_note_popped(walked, walked->frames[depth].node, walked->frames[table - 1].value);
                }
                top = walked->frames[depth].value;
                context = ser_context_of(top);
            }
            /* a table part the reparse does not drop reads by a table mode (ser_start_tag_dropped) */
            if (exact && !dropped && ser_context_html(context) &&
                ((ser_closes_cell(atom) && !ser_table_part_placed(node, atom, walked->frames[depth].node)) ||
                 ((atom == TH_TAG_A || atom == TH_TAG_NOBR) && (top & SER_FORMATTING_OPEN)) ||
                 ((top & SER_CLOSABLE_OPEN) && ((th_tag_flags(atom) & TH_TAG_SPECIAL) || ser_closable(atom))))) {
                exact = 0;
                exposed = ser_integration_below(walked->frames, depth);
            }
            /* past a template whose insertion mode the walk cannot tell, every node reads as foreign content may */
            if (exact && atom == TH_TAG_TEMPLATE && ser_template_mode(node, drops) == SER_TEMPLATE_UNSURE) {
                exact = 0;
                scrambled = SER_CONTEXT(SER_IN_SVG);
            }
            Py_ssize_t start;
            if (dropped) {
                start = SER_CONTEXT(context);
                value = top;
            } else if (exact) {
                int inner = ser_child_context(tree, node, atom, context, drops);
                start = SER_CONTEXT(context);
                value = SER_CONTEXT(inner) | ser_carried(top & SER_CARRIED, node, atom, context, drops);
                if (ser_context_foreign(context) && ser_context_html(inner)) {
                    value |= SER_OVER_INTEGRATION;
                }
            }
            if (!exact) {
                Py_ssize_t parent = th_node_map_find(&walked->reparse, node->parent);
                value = ser_children_contexts(tree, node, parent | SER_SIMULATED | scrambled, &start, drops);
            }
            value |= SER_SIMULATED;
            if (is_rawtext_element(node, tree->scripting)) {
                int noted = ser_note(out, &walked->starts, node, start);
                if (!noted) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return;   /* GCOVR_EXCL_LINE: allocation-failure path */
                }
            }
            if (exact && !dropped) {
                reserved = ser_walk_reserve(out, (void **)&walked->frames, &walked->frames_cap, ++depth,
                                            sizeof(ser_reparse_frame));
                if (!reserved) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return;      /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                walked->frames[depth] =
                    (ser_reparse_frame){node, value, is_void && ser_context_foreign(context), closes};
            }
        }
        /* the writers leave out a void element's children; no element below one text asks for its context */
        if (node->first_child != NULL && !is_void) {
            const th_node *child = node->first_child;
            if (child->type != TH_NODE_TEXT || child->next_sibling != NULL) {
                int noted = ser_note(out, &walked->reparse, node, value);
                if (!noted) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return;   /* GCOVR_EXCL_LINE: allocation-failure path */
                }
            }
            node = node->first_child;
            continue;
        }
        for (;;) {
            if (node->type == TH_NODE_ELEMENT && exact && !ser_simulate_end(walked, node, &depth)) {
                exact = 0;
                scrambled = SER_CONTEXT(SER_IN_SVG);
            }
            /* the end tag of another element of its name may close the exposed integration point */
            if (exposed != NULL && node != exposed && node->type == TH_NODE_ELEMENT &&
                ser_reparsed_atom(node) == ser_reparsed_atom(exposed)) {
                scrambled = SER_CONTEXT(SER_IN_SVG);
            }
            if (node == root) {
                return;
            }
            if (node->next_sibling != NULL) {
                node = node->next_sibling;
                break;
            }
            node = node->parent;
        }
    }
}

/* The context a fragment parse reads the children of context in, the element an inner serialization leaves out: by
   its namespace and name, as the fragment parsing algorithm takes the context element. The parse reads no start tag
   for it, so a foreign one never breaks out. */
static Py_ssize_t ser_fragment_contexts(th_tree *tree, const th_node *context) {
    uint16_t atom = ser_reparsed_atom(context);
    if (context->ns != TH_NS_HTML) {
        int foreign = context->ns == TH_NS_SVG ? SER_IN_SVG : SER_IN_MATHML;
        return SER_CONTEXT(ser_foreign_child_context(tree, context, atom, foreign));
    }
    uint8_t flags = th_tag_flags(atom);
    if (flags & TH_TAG_RCDATA) {
        return SER_CONTEXT(SER_IN_RCDATA);
    }
    return SER_CONTEXT(is_rawtext_tag(atom, flags, tree->scripting) ? SER_IN_RAWTEXT : SER_IN_HTML);
}

/* The contexts a reparse of the output may read parent's children in, from the root down. The walk climbs to the
   first node an earlier walk answered, or past the node the output starts at, then works the contexts out top down
   along the path it climbed and keeps each. Once a node opens foreign content, ser_simulate answers for its whole
   subtree, so the raw-text elements of a deep tree walk each ancestor once. */
static Py_ssize_t ser_parent_contexts(sbuf *out, th_tree *tree, const th_node *parent) {
    struct th_text_only_seen *walked = out->text_only_seen;
    Py_ssize_t climbed = 0;
    Py_ssize_t contexts = SER_CONTEXT(SER_IN_HTML);
    for (const th_node *walk = parent; walk != out->written_parent; walk = walk->parent) {
        TH_WORK_STEP();
        Py_ssize_t known = th_node_map_find(&walked->reparse, walk);
        if (known != 0) {
            contexts = known;
            break;
        }
        int reserved = ser_walk_reserve(out, (void **)&walked->path, &walked->path_cap, climbed, sizeof(*walked->path));
        if (!reserved) {           /* GCOVR_EXCL_BR_LINE: allocation failure */
            return SER_UNREADABLE; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        walked->path[climbed++] = walk;
        if (walk == out->context_root) {
            break;
        }
    }
    while (climbed > 0) {
        TH_WORK_STEP();
        const th_node *node = walked->path[--climbed];
        if (node == out->context_root && node->type == TH_NODE_ELEMENT) {
            Py_ssize_t fragment = ser_fragment_contexts(tree, node);
            if (fragment & SER_FOREIGN_CONTEXTS) {
                ser_simulate(out, tree, node, SER_CONTEXT(SER_IN_HTML), fragment);
                break;
            }
            contexts = fragment;
        } else if (node->type == TH_NODE_ELEMENT) {
            Py_ssize_t children = ser_children_contexts(tree, node, contexts, NULL, (int)out->drops_start_tags);
            if (children & SER_FOREIGN_CONTEXTS) {
                ser_simulate(out, tree, node, contexts, 0);
                break;
            }
            contexts = children;
        }
        if (!ser_note(out, &walked->reparse, node, contexts)) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return SER_UNREADABLE;                              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    if (out->failed) {         /* GCOVR_EXCL_BR_LINE: allocation failure */
        return SER_UNREADABLE; /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* the walk noted parent, which the caller never passes as the written parent, whether it climbed, simulated or
       found it answered */
    return th_node_map_find(&walked->reparse, parent);
}

/* climb steps allowed past the output length, so an element written near the start still climbs a short chain */
#define SER_CLIMB_SLACK 256

/* Whether a reparse may read the children of ancestor, an element above a raw-text element, anywhere but in HTML or
   raw text: by its namespace, or by the name it writes, which opens foreign content, RCDATA, or raw text the element
   does not write its children as (ser_child_context). The context element of an inner serialization writes no tag, so
   only its namespace counts (ser_fragment_contexts). */
static int ser_climb_stops(const sbuf *out, const th_tree *tree, const th_node *ancestor) {
    if (ancestor->type != TH_NODE_ELEMENT || ancestor->ns != TH_NS_HTML) {
        return ancestor->type == TH_NODE_ELEMENT;
    }
    if (ancestor == out->context_root) {
        return 0;
    }
    uint16_t atom = ser_reparsed_atom(ancestor);
    uint8_t flags = th_tag_flags(atom);
    return atom == TH_TAG_SVG || atom == TH_TAG_MATH || (flags & TH_TAG_RCDATA) ||
           (is_rawtext_tag(atom, flags, tree->scripting) && !is_rawtext_element(ancestor, tree->scripting));
}

/* Whether raw-text element's text goes out literally: where a reparse reads its start tag in HTML, below a MathML
   text integration point, or inside an element written as raw text. Elsewhere the literal text would read as markup,
   or end a textarea or title it stands in, so the caller escapes it. */
static int ser_rawtext_reparses(sbuf *out, th_tree *tree, const th_node *element) {
    th_node *parent = element->parent;
    if (parent == out->written_parent || element == out->context_root) {
        return 1;
    }
    /* a plain climb shows most chains free of any such ancestor without the memo's bookkeeping */
    for (const th_node *walk = parent; ++out->rawtext_climbed <= out->len + SER_CLIMB_SLACK; walk = walk->parent) {
        TH_WORK_STEP();
        if (walk == out->written_parent) {
            out->rawtext_html_parent = parent;
            return 1;
        }
        if (ser_climb_stops(out, tree, walk)) {
            break;
        }
        if (walk == out->context_root) {
            out->rawtext_html_parent = parent;
            return 1;
        }
    }
    if (ser_walked(out) == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return 0;                  /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t contexts = ser_parent_contexts(out, tree, parent);
    if (contexts & SER_SIMULATED) {
        contexts = th_node_map_find(&out->text_only_seen->starts, element);
    }
    return !(contexts & SER_ALL_CONTEXTS & ~SER_RAW_TEXT_CONTEXTS);
}

/* Whether element's content reads the same as text however a reparse reads its start tag: none, or one text with no "<"
   a tag, comment or end tag could start at, no "&" a character reference could start at (before an ASCII letter, digit
   or "#"), and no NUL. The serialization algorithm writes such content literally, and its escaped form reparses to the
   same text. One text keeps the scan to a single pass however often the writers ask about the element. A plaintext
   element is never inert: written as raw text it has no end tag, and a reparse in foreign content would read everything
   after it as its children. */
static int ser_rawtext_inert(th_tree *tree, const th_node *element) {
    if (element->atom == TH_TAG_PLAINTEXT) {
        return 0;
    }
    th_node *text = element->first_child;
    if (text == NULL) {
        return 1;
    }
    if (text->type != TH_NODE_TEXT || text->next_sibling != NULL) {
        return 0;
    }
    const Py_UCS4 *data = need_text(tree, text);
    if (data == NULL && text->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
        return 0;                             /* GCOVR_EXCL_LINE: the run that writes this node fails */
    }
    for (Py_ssize_t index = 0; index < text->text_len; index++) {
        Py_UCS4 ch = data[index];
        if (ch == 0) {
            return 0;
        }
        Py_UCS4 next = index + 1 < text->text_len ? data[index + 1] : 0;
        if (ch == '<' && (is_ascii_alpha(next) || next == '!' || next == '/' || next == '?')) {
            return 0;
        }
        if (ch == '&' && (is_ascii_alpha(next) || is_ascii_digit(next) || next == '#')) {
            return 0;
        }
    }
    return 1;
}

SER_NOINLINE int ser_rawtext_written(sbuf *out, th_tree *tree, const th_node *node) {
    if (node->parent != out->rawtext_html_parent && !ser_tree_as_parsed(tree) && !ser_rawtext_inert(tree, node) &&
        !ser_rawtext_reparses(out, tree, node)) {
        return 0;
    }
    if (!th_tree_reparse_hazard(tree)) {
        return 1;
    }
    if (out->rawtext_parent != node->parent) {
        out->rawtext_parent = node->parent;
        out->rawtext_blocked = !ser_rawtext_allowed(node->parent);
    }
    return !out->rawtext_blocked;
}

/* Enter element, whose tag the XML output leaves out, before its children are written in its place. Returns -1 on
   allocation failure. */
static int ser_xml_unwrap_push(th_tree *tree, const th_serialize_opts *opts, const th_node *element) {
    th_xml_unwrap *unwrap = opts->xml_unwrap;
    const th_xml_unwrap_frame *outer = ser_xml_unwrapped(unwrap, element->parent);
    th_xml_unwrap_frame frame = {element, outer != NULL ? outer->anchor : element->parent,
                                 outer != NULL ? outer->chain : unwrap->decls_len, unwrap->decls_len};
    th_xml_unwrap_frame *frames = ser_reserve(unwrap->frames, unwrap->len, &unwrap->cap, sizeof(*frames));
    if (frames == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    unwrap->frames = frames;
    for (Py_ssize_t position = 0; position < element->attr_count; position++) {
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, element->attrs[position].name_atom, &name_len);
        if (!ser_xml_ns_name(name, name_len) ||
            ((!th_tree_is_xml(tree) || element->html_attrs) &&
             (opts->xml_prefixes != TH_XML_PREFIXES_KEEP || ser_xml_tree_binding(name, name_len)))) {
            continue;
        }
        const th_node_attr **decls = ser_reserve(unwrap->decls, unwrap->decls_len, &unwrap->decls_cap, sizeof(*decls));
        if (decls == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        unwrap->decls = decls;
        unwrap->decls[unwrap->decls_len++] = &element->attrs[position];
    }
    unwrap->frames[unwrap->len++] = frame;
    return 0;
}

static void ser_xml_unwrap_pop(th_xml_unwrap *unwrap) {
    unwrap->decls_len = unwrap->frames[--unwrap->len].own;
}

/* Whether the walk is inside element, a left-out element whose children are done, so it leaves it in place of an end
   tag. Only XML output leaves elements out. */
static int ser_xml_unwrap_leave(const th_serialize_opts *opts, const th_node *element) {
    if (!opts->xml || ser_xml_unwrapped(opts->xml_unwrap, element) == NULL) {
        return 0;
    }
    ser_xml_unwrap_pop(opts->xml_unwrap);
    return 1;
}

typedef struct {
    const char *name;
    Py_ssize_t name_len;
    const th_node_attr *attr;
    Py_ssize_t position; /* in the left-out run, outermost first */
} ser_xml_run_decl;

/* By name, the innermost of a name first: it is the one in effect where the children stand. */
static int ser_xml_run_decl_cmp(const void *left, const void *right) {
    const ser_xml_run_decl *first = left;
    const ser_xml_run_decl *second = right;
    Py_ssize_t common = first->name_len < second->name_len ? first->name_len : second->name_len;
    int order = memcmp(first->name, second->name, (size_t)common);
    if (order == 0) {
        order = (first->name_len > second->name_len) - (first->name_len < second->name_len);
    }
    return order != 0 ? order : (first->position < second->position) - (first->position > second->position);
}

/* The first of decls[0..count) named name, or count when none is. */
static Py_ssize_t ser_xml_run_decl_find(const ser_xml_run_decl *decls, Py_ssize_t count, const char *name,
                                        Py_ssize_t name_len) {
    ser_xml_run_decl key = {name, name_len, NULL, PY_SSIZE_T_MAX};
    Py_ssize_t low = 0;
    Py_ssize_t high = count;
    while (low < high) {
        Py_ssize_t middle = low + (high - low) / 2;
        if (ser_xml_run_decl_cmp(&decls[middle], &key) < 0) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return low < count && decls[low].name_len == name_len && memcmp(decls[low].name, name, (size_t)name_len) == 0
               ? low
               : count;
}

#define SER_XML_RUN_DECLS 16

/* Write onto node, a child of a left-out run, the namespace declarations the run carries from unwrap->decls[chain]
   on: the innermost of each name, unless node declares that name itself or the start tag already binds it. The copies
   are charged to unwrap->spend, since one left-out element above many children would multiply them; past the
   allowance the serialization fails with ValueError rather than write names whose prefixes nothing binds. */
SER_NOINLINE void ser_xml_unwrapped_ns_decls(sbuf *out, th_tree *tree, const th_node *node, xml_ns_emitted emitted,
                                             th_xml_unwrap *unwrap, Py_ssize_t chain, th_xml_ns_spend *spend) {
    if (out->failed) {
        return;
    }
    Py_ssize_t count = unwrap->decls_len - chain;
    Py_ssize_t cost = 0;
    for (Py_ssize_t index = chain; index < unwrap->decls_len; index++) {
        Py_ssize_t name_len;
        th_attr_name(tree, unwrap->decls[index]->name_atom, &name_len);
        cost += name_len + unwrap->decls[index]->value_len + 4;
    }
    if (!xml_ns_copy_funded(spend->copied + out->clone_copied, spend->flushed + out->len, cost, spend->base)) {
        PyErr_Format(PyExc_ValueError,
                     "the namespace declarations on elements left out for their names exceed the allowance of %zd "
                     "characters plus %d per character of other output",
                     spend->base, TH_XML_NS_PER_CHAR);
        out->failed = 1;
        return;
    }
    Py_ssize_t start = out->len;
    ser_xml_run_decl stack_decls[SER_XML_RUN_DECLS];
    ser_xml_run_decl *decls =
        count <= SER_XML_RUN_DECLS ? stack_decls : PyMem_Malloc((size_t)count * sizeof(ser_xml_run_decl));
    if (decls == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        out->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t kept = 0;
    for (Py_ssize_t index = chain; index < unwrap->decls_len; index++) {
        const th_node_attr *attr = unwrap->decls[index];
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, attr->name_atom, &name_len);
        if ((name_len == 5 && emitted.default_ns) ||
            !ser_xml_ns_binding_valid(name, name_len, attr->value, attr->value_len)) {
            continue;
        }
        decls[kept++] = (ser_xml_run_decl){name, name_len, attr, index};
    }
    qsort(decls, (size_t)kept, sizeof(ser_xml_run_decl), ser_xml_run_decl_cmp);
    /* in another kind of tree the bit marks a built element, whose declarations stand as any other's */
    int html_made = tree->xml && node->html_attrs;
    for (Py_ssize_t position = 0; !html_made && position < node->attr_count; position++) {
        const th_node_attr *attr = &node->attrs[position];
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, attr->name_atom, &name_len);
        if (!ser_xml_ns_name(name, name_len) || !xml_attr_name_writable(name, name_len, emitted) ||
            !ser_xml_ns_binding_valid(name, name_len, attr->value, attr->value_len)) {
            continue;
        }
        Py_ssize_t found = ser_xml_run_decl_find(decls, kept, name, name_len);
        if (found < kept) {
            decls[found].attr = NULL; /* node's own declaration is written with its attributes */
        }
    }
    if (html_made && ser_xml_xlink_carrier(tree, node)) {
        Py_ssize_t found = ser_xml_run_decl_find(decls, kept, "xmlns:xlink", 11);
        if (found < kept) {
            decls[found].attr = NULL; /* ser_xml_ns_decls bound the prefix to XLink on this start tag */
        }
    }
    for (Py_ssize_t index = 0; index < kept; index++) {
        if (decls[index].attr == NULL ||
            (index > 0 && decls[index].name_len == decls[index - 1].name_len &&
             memcmp(decls[index].name, decls[index - 1].name, (size_t)decls[index].name_len) == 0)) {
            continue;
        }
        sbuf_putc(out, ' ');
        sbuf_put_utf8(out, decls[index].name, decls[index].name_len);
        sbuf_puts(out, "=\"");
        sbuf_put_xml_text(out, decls[index].attr->value, decls[index].attr->value_len, 1);
        sbuf_putc(out, '"');
    }
    if (decls != stack_decls) {
        PyMem_Free(decls);
    }
    cost = out->len - start;
    if (!xml_ns_copy_funded(spend->copied + out->clone_copied, spend->flushed + start, cost, spend->base)) {
        PyErr_Format(PyExc_ValueError,
                     "the namespace declarations on elements left out for their names exceed the allowance of %zd "
                     "characters plus %d per character of other output",
                     spend->base, TH_XML_NS_PER_CHAR);
        out->failed = 1;
        return;
    }
    spend->copied += cost;
    out->clone_credit -= 2 * cost;
    out->namespace_copied += cost;
}

/* A raw-text element's text children go out literally; the first markup child hands the rest to the markup walk. */
SER_NOINLINE static void ser_put_rawtext(sbuf *out, th_tree *tree, th_node *element, const th_serialize_opts *opts) {
    for (th_node *child = element->first_child; child != NULL; child = child->next_sibling) {
        if (child->type != TH_NODE_TEXT && child->type != TH_NODE_CDATA) {
            ser_put_rawtext_markup(out, tree, element, child, opts, 0);
            return;
        }
        sbuf_put_rawtext_node(out, tree, child);
    }
}

/* Whether text[at..len) spells "script", in any case, and then a character that ends a tag name. A CR is one: a
   re-parse reads the LF it normalizes to. */
static int ser_script_name_at(const Py_UCS4 *text, Py_ssize_t len, Py_ssize_t at) {
    if (len - at <= 6 || !starts_with_ascii_ci(text + at, 6, "script")) {
        return 0;
    }
    Py_UCS4 after = text[at + 6];
    return is_space(after) || after == '/' || after == '>';
}

/* Where a re-parse of out[content..] as script content leaves the script: ended early by its own end tag, still open in
   the script data double escaped state, or open where the next end tag closes it. */
enum { SER_SCRIPT_CLOSES, SER_SCRIPT_DOUBLE_ESCAPED, SER_SCRIPT_ENDS_EARLY };
static int ser_script_ending(const sbuf *out, Py_ssize_t content) {
    enum { SCRIPT_DATA, SCRIPT_ESCAPED, SCRIPT_DOUBLE_ESCAPED } state = SCRIPT_DATA;
    int dashes = 0; /* the "-" run just read, counted up to the two a ">" needs to end the escape */
    for (Py_ssize_t index = content; index < out->len; index++) {
        if (state == SCRIPT_DATA) {
            /* nearly all script text stays in this state: jump from one "<" to the next */
            index = sbuf_find_special(out->data, index, out->len, 0, 0);
            if (index == out->len) {
                break;
            }
            if (out->data[index] != '<') {
                continue;
            }
            if (index + 1 < out->len && out->data[index + 1] == '/' &&
                ser_script_name_at(out->data, out->len, index + 2)) {
                return SER_SCRIPT_ENDS_EARLY;
            }
            if (starts_with_ascii_ci(out->data + index, out->len - index, "<!--")) {
                state = SCRIPT_ESCAPED;
                dashes = 2; /* so "<!-->" and "<!--->" end the escape they start */
                index += 3;
            }
            continue;
        }
        Py_UCS4 character = out->data[index];
        if (character == '-') {
            dashes += dashes < 2;
        } else if (character == '>' && dashes == 2) {
            state = SCRIPT_DATA;
        } else {
            dashes = 0;
            if (character == '<') {
                int closing = index + 1 < out->len && out->data[index + 1] == '/';
                if (ser_script_name_at(out->data, out->len, index + 1 + closing)) {
                    if (closing && state == SCRIPT_ESCAPED) {
                        return SER_SCRIPT_ENDS_EARLY;
                    }
                    state = closing ? SCRIPT_ESCAPED : SCRIPT_DOUBLE_ESCAPED;
                    index += 6 + closing;
                }
            }
        }
    }
    return state == SCRIPT_DOUBLE_ESCAPED ? SER_SCRIPT_DOUBLE_ESCAPED : SER_SCRIPT_CLOSES;
}

/* Whether out[content..] spells an end tag of element's name: in RAWTEXT the tokenizer ends the element at the first
   "</" followed by its name and a character that ends a tag name. */
static int ser_rawtext_ends_early(const sbuf *out, const th_node *element, Py_ssize_t content) {
    const char *name = th_tag_table[element->atom - 1].name;
    Py_ssize_t name_len = th_tag_table[element->atom - 1].name_len;
    for (Py_ssize_t index = content;; index++) {
        index = sbuf_find_special(out->data, index, out->len, 0, 0);
        if (index + name_len + 2 >= out->len) {
            return 0;
        }
        Py_UCS4 after = out->data[index + 2 + name_len];
        if (out->data[index] == '<' && out->data[index + 1] == '/' &&
            ser_spells(out->data + index + 2, name_len, name) && (is_space(after) || after == '/' || after == '>')) {
            return 1;
        }
    }
}

/* Rewrite out[content..] as escaped text, so a re-parse reads all of it as the element's text. */
static void ser_escape_written(sbuf *out, Py_ssize_t content) {
    Py_ssize_t len = out->len - content;
    Py_UCS4 *copy = PyMem_Malloc((size_t)len * sizeof(Py_UCS4));
    if (copy == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        out->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    memcpy(copy, out->data + content, (size_t)len * sizeof(Py_UCS4));
    out->len = content;
    sbuf_put_text(out, copy, len, 0, TH_FMT_WHATWG);
    PyMem_Free(copy);
}

SER_NOINLINE void ser_rawtext_end_scan(sbuf *out, th_node *element, Py_ssize_t content, th_node *alone) {
    if (element->atom != TH_TAG_SCRIPT) {
        if (ser_rawtext_ends_early(out, element, content)) {
            ser_escape_written(out, content);
        }
        return;
    }
    int ending = ser_script_ending(out, content);
    if (ending == SER_SCRIPT_ENDS_EARLY) {
        ser_escape_written(out, content);
    } else if (ending == SER_SCRIPT_DOUBLE_ESCAPED) {
        ser_close_tag(out, element);
    } else if (alone != NULL) {
        /* a later serialization writes the same text: skip the scan until a write to the text clears this */
        alone->script_text_closes = 1;
    }
}

/* HTML doctypes can contain characters XML forbids, so discard them in XML output. */
static void ser_put_doctype_id(sbuf *out, const Py_UCS4 *id, Py_ssize_t len) {
    Py_UCS4 quote = '"';
    int has_invalid = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (id[index] == '"') {
            quote = '\'';
        }
        has_invalid |= xml_char_invalid(id[index]);
    }
    sbuf_putc(out, quote);
    if (has_invalid) {
        Py_ssize_t start = 0;
        for (Py_ssize_t index = 0; index < len; index++) {
            if (xml_char_invalid(id[index])) {
                sbuf_put_ucs4(out, id + start, index - start);
                start = index + 1;
            }
        }
        sbuf_put_ucs4(out, id + start, len - start);
    } else {
        sbuf_put_ucs4(out, id, len);
    }
    sbuf_putc(out, quote);
}

static int xml_pubid_valid(const Py_UCS4 *id, Py_ssize_t len) {
    static const char pubid[] =
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 \r\n-'()+,./:=?;!*#@$_%";
    for (Py_ssize_t index = 0; index < len; index++) {
        if (id[index] >= 128 || memchr(pubid, (int)id[index], sizeof(pubid) - 1) == NULL) {
            return 0;
        }
    }
    return 1;
}

/* XML serialization of a DocumentType node (DOM-Parsing), with its public and system
   identifiers. A name that is not a well-formed XML Name (empty, or carrying a character
   XML forbids) has no XML form, so the whole doctype is dropped rather than written as tag
   soup that parse_xml would reject (#1031). */
static void ser_put_xml_doctype(sbuf *out, th_node *node) {
    Py_ssize_t name_len = doctype_name_len(node);
    if (!xml_wide_name_wellformed(node->text, name_len)) {
        return;
    }
    sbuf_puts(out, "<!DOCTYPE ");
    sbuf_put_ucs4(out, node->text, name_len);
    const Py_UCS4 *public_id;
    const Py_UCS4 *system_id;
    Py_ssize_t public_len;
    Py_ssize_t system_len;
    if (th_node_doctype_ids(node, &public_id, &public_len, &system_id, &system_len)) {
        if (public_len > 0 && xml_pubid_valid(public_id, public_len)) {
            /* XML requires a system literal after a public one, so both are always written */
            sbuf_puts(out, " PUBLIC ");
            sbuf_putc(out, '"');
            sbuf_put_ucs4(out, public_id, public_len);
            sbuf_putc(out, '"');
            sbuf_putc(out, ' ');
            ser_put_doctype_id(out, system_id, system_len);
        } else if (public_len == 0 || (node->tag_flags & TH_DOCTYPE_HAS_SYSTEM)) {
            sbuf_puts(out, " SYSTEM ");
            ser_put_doctype_id(out, system_id, system_len);
        }
    }
    sbuf_putc(out, '>');
}

static int xml_scan_visible_child(sbuf *out, th_tree *tree, th_node *parent, const th_serialize_opts *opts) {
    th_node *node = parent->first_child;
    while (node != NULL) {
        /* an element of a known name is written, so the look ahead stops there without entering it */
        int transparent = node->type == TH_NODE_CONTENT;
        if (transparent) {
            ser_xml_prefixes_pass(out, tree, node, opts);
        } else if (node->type == TH_NODE_ELEMENT && node->atom == TH_TAG_UNKNOWN) {
            transparent = ser_xml_left_out(out, tree, node, opts);
        }
        int dropped = node->type == TH_NODE_PI && (node->tag_flags & TH_PI_XML_INVALID);
        if (node->type == TH_NODE_TEXT) {
            const Py_UCS4 *text = need_text(tree, node);
            if (text == NULL && node->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text allocation failure */
                return -1;                            /* GCOVR_EXCL_LINE: lazy text allocation failure */
            }
            dropped = 1;
            for (Py_ssize_t index = 0; index < node->text_len; index++) {
                if (!xml_char_invalid(text[index])) {
                    dropped = 0;
                    break;
                }
            }
        }
        if (!transparent && !dropped) {
            return 1;
        }
        if (transparent && node->first_child != NULL) {
            node = node->first_child;
            continue;
        }
        while (node->next_sibling == NULL) {
            node = node->parent;
            if (node == parent) {
                return 0;
            }
        }
        node = node->next_sibling;
    }
    return 0;
}

/* Whether the XML output writes anything inside parent, which then gets an end tag rather than self-closing. The
   common first child, an element of a known name, is written, so it answers without a look ahead. */
static inline int xml_has_visible_child(sbuf *out, th_tree *tree, th_node *parent, const th_serialize_opts *opts) {
    const th_node *first = parent->first_child;
    if (first != NULL && first->type == TH_NODE_ELEMENT && first->atom != TH_TAG_UNKNOWN) {
        return 1;
    }
    return xml_scan_visible_child(out, tree, parent, opts);
}

/* The runs open around a raw block go inside its tags, which keeps the tag that opens its HTML block at the line head,
   and where the content model takes no run: a list's own items, and a table's own cells, since a run between the
   table's tags would be foster-parented out of it */
static int markdown_html_needs_wrap(th_node *node, th_node *root) {
    if (root->atom == TH_TAG_UL || root->atom == TH_TAG_OL || root->atom == TH_TAG_MENU) {
        return node->ns == TH_NS_HTML && node->atom == TH_TAG_LI && node->parent == root;
    }
    if (root->atom != TH_TAG_TABLE) {
        return node == root;
    }
    if (node->ns != TH_NS_HTML || (node->atom != TH_TAG_TD && node->atom != TH_TAG_TH)) {
        return 0;
    }
    for (th_node *parent = node->parent; parent != root; parent = parent->parent) {
        if (parent->atom == TH_TAG_TABLE) {
            return 0;
        }
    }
    return 1;
}

/* Markdown's raw HTML is copied out of a table cell with each run of spaces and line feeds collapsed to one space,
   which is harmless for flowing text but rewrites the text of a pre, textarea or listing, where whitespace draws as
   written */
static int ser_markdown_keeps_whitespace(const th_serialize_opts *opts, th_node *node, th_node *root) {
    if (opts->markdown != TH_MARKDOWN_HTML_INLINE && opts->markdown != TH_MARKDOWN_HTML_CELL) {
        return 0;
    }
    for (th_node *parent = node->parent; parent != NULL; parent = parent == root ? NULL : parent->parent) {
        if (parent->ns == TH_NS_HTML &&
            (parent->atom == TH_TAG_PRE || parent->atom == TH_TAG_TEXTAREA || parent->atom == TH_TAG_LISTING)) {
            return 1;
        }
    }
    return 0;
}

/* Preformatted text with each line feed and each space in a run written as a reference, which the collapse leaves be */
static void ser_put_markdown_preformatted(sbuf *out, const Py_UCS4 *text, Py_ssize_t len, int formatter) {
    for (Py_ssize_t index = 0; index < len; index++) {
        int space_run = text[index] == ' ' &&
                        ((index > 0 && text[index - 1] == ' ') || (index + 1 < len && text[index + 1] == ' '));
        if (space_run || text[index] == '\n') {
            sbuf_puts(out, space_run ? "&#32;" : "&#10;");
        } else {
            sbuf_put_text(out, text + index, 1, 0, formatter);
        }
    }
}

static int ser_markdown_unwrap(const th_serialize_opts *opts, const th_node *node) {
    if (opts->markdown != TH_MARKDOWN_HTML_INLINE) {
        return 0;
    }
    if (!is_ascii_alpha(node->text[0])) {
        return 1;
    }
    for (Py_ssize_t index = 1; index < node->text_len; index++) {
        Py_UCS4 ch = node->text[index];
        if (!is_ascii_alpha(ch) && !is_ascii_digit(ch) && ch != '-') {
            return 1;
        }
    }
    return 0;
}

/* Emit one node under the compact (WHATWG fragment) layout and return the next node
   the walk rooted at root visits, or NULL once the subtree is fully written. Split
   out of serialize_compact so serialize_iter can resume the walk one node at a time
   between chunks: the one-shot wrapper below loops it to exhaustion and the streaming
   driver stops it at a chunk boundary, so both paths emit byte-identical markup. The
   walk is iterative -- descending through first_child, ascending through parent
   pointers -- so a tree of any depth serializes without one C stack frame per level. */
static TH_TREE_INLINE th_node *serialize_compact_step_impl(sbuf *out, th_tree *tree, th_node *node, th_node *root,
                                                           const th_serialize_opts *opts,
                                                           const th_cell_wrap *cell_wrap) {
    th_node *descend = NULL;
    if (opts->inner && node == root) {
        out->context_root = root;
        if (!opts->xml && node->type == TH_NODE_ELEMENT) {
            if (node->ns == TH_NS_HTML && is_serialize_void_atom(node->atom)) {
                return NULL;
            }
            ser_inject_head_meta(out, tree, node, opts);
            if (ser_writes_rawtext(out, tree, node)) {
                ser_put_rawtext(out, tree, node, opts);
                return NULL;
            }
        }
        return node->first_child;
    }
    switch ((enum th_node_type)node->type) { /* GCOVR_EXCL_BR_LINE: node types are exhaustive */
    case TH_NODE_ELEMENT:
        if (ser_markdown_unwrap(opts, node)) {
            descend = node->first_child;
            break;
        }
        if (ser_rawtext_drops_end(opts, node)) {
            ser_open_tag(out, tree, node, opts);
            sbuf_putc(out, '>');
            descend = node->first_child;
            break;
        }
        if (opts->xml && ser_xml_left_out(out, tree, node, opts)) {
            /* XML has no spelling for the name, so the children take the element's place */
            if (node->first_child == NULL) {
                break;
            }
            if (ser_xml_unwrap_push(tree, opts, node) < 0) { /* GCOVR_EXCL_BR_LINE: OOM */
                out->failed = 1;                             /* GCOVR_EXCL_LINE: allocation-failure path */
                return NULL;                                 /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            descend = node->first_child;
            break;
        }
        ser_open_tag(out, tree, node, opts);
        if (node->option_copy && ser_option_refused(out, tree, node)) {
            sbuf_putc(out, '>');
            ser_close_tag(out, node);
            break;
        }
        if (opts->xml) {
            /* XML syntax: every empty element self-closes, no void/raw-text special
               casing, so a childless element ends the tag and a parent descends. A
               template's content fragment is transparent, so an empty one self-closes and
               round-trips as <template/> the way parse_xml reads it back (#1031). */
            int visible = xml_has_visible_child(out, tree, node, opts);
            if (visible < 0) {   /* GCOVR_EXCL_BR_LINE: lazy text allocation failure */
                out->failed = 1; /* GCOVR_EXCL_LINE */
                return NULL;     /* GCOVR_EXCL_LINE */
            }
            if (!visible) {
                sbuf_puts(out, "/>");
            } else {
                sbuf_putc(out, '>');
                descend = node->first_child;
            }
            break;
        }
        if (node->xml_empty && node->first_child == NULL) {
            sbuf_puts(out, "/>");
            break;
        }
        sbuf_putc(out, '>');
        ser_inject_head_meta(out, tree, node, opts);
        int wrapped_cell = cell_wrap != NULL && markdown_html_needs_wrap(node, root);
        if (wrapped_cell) {
            sbuf_put_run(out, cell_wrap->open, cell_wrap->open_len);
        }
        if (node->ns == TH_NS_HTML && is_serialize_void_atom(node->atom)) {
            break; /* void elements have no children or end tag */
        }
        if (ser_needs_leading_newline(tree, node)) {
            if (ser_markdown_keeps_whitespace(opts, node->first_child, root)) {
                sbuf_puts(out, "&#10;");
            } else {
                sbuf_putc(out, '\n');
            }
        }
        if (ser_writes_rawtext(out, tree, node)) {
            if (opts->markdown != TH_MARKDOWN_HTML_INLINE) {
                Py_ssize_t content = out->len;
                ser_put_rawtext(out, tree, node, opts);
                /* nested in another raw-text element this end tag is text, and the outer element's end tag decides */
                if (!opts->in_rawtext) {
                    ser_end_rawtext(out, tree, node, content, 1);
                }
            }
            ser_close_tag(out, node);
            break;
        }
        if (node->first_child != NULL) {
            descend = node->first_child;
        } else {
            if (wrapped_cell) {
                sbuf_put_run(out, cell_wrap->close, cell_wrap->close_len);
            }
            ser_close_tag(out, node); /* an empty element still takes an end tag */
        }
        break;
    case TH_NODE_CDATA:
        if (opts->xml) {
            int closing_brackets = 0;
            sbuf_puts(out, "<![CDATA[");
            sbuf_put_xml_cdata_text(out, node->text, node->text_len, &closing_brackets);
            while (opts->cdata_runs && node->next_sibling != NULL && node->next_sibling->type == TH_NODE_CDATA) {
                node = node->next_sibling;
                sbuf_put_xml_cdata_text(out, node->text, node->text_len, &closing_brackets);
            }
            sbuf_puts(out, "]]>");
            break;
        }
        if (!ucs4_has_gt(node->text, node->text_len)) {
            sbuf_puts(out, "<![CDATA[");
            sbuf_put_ucs4(out, node->text, node->text_len);
            sbuf_puts(out, "]]>");
            break;
        }
        /* a CDATA section is a Text node, so its escaped text is the one HTML form that holds a ">" */
        TH_FALLTHROUGH;
    case TH_NODE_TEXT:
        if (need_text(tree, node) == NULL && node->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
            out->failed = 1;                                       /* GCOVR_EXCL_LINE: allocation failure */
            return NULL;                                           /* GCOVR_EXCL_LINE: allocation failure */
        }
        if (opts->clone_budget != NULL) {
            *opts->clone_budget += node->text_len; /* raw HTML text funds clone attributes as Markdown prose does */
        }
        if (opts->xml) {
            sbuf_put_xml_text(out, node->text, node->text_len, 0);
        } else if (ser_markdown_keeps_whitespace(opts, node, root)) {
            ser_put_markdown_preformatted(out, node->text, node->text_len, opts->formatter);
        } else {
            sbuf_put_text(out, node->text, node->text_len, 0, opts->formatter);
        }
        break;
    case TH_NODE_COMMENT:
        /* CommonMark's inline comment rule does not match data ending in "-", so the comment would show as text */
        if (opts->markdown == TH_MARKDOWN_HTML_INLINE || opts->markdown == TH_MARKDOWN_HTML_CELL) {
            break;
        }
        sbuf_puts(out, "<!--");
        if (opts->xml) {
            /* HTML parsers read XHTML output too, the sanitizer's inner_xml among them */
            sbuf_put_comment_start(out, node->text, node->text_len);
            sbuf_put_xml_comment(out, node->text, node->text_len);
        } else {
            sbuf_put_comment(out, tree, node);
        }
        sbuf_puts(out, "-->");
        break;
    case TH_NODE_DOCTYPE:
        if (opts->xml) {
            ser_put_xml_doctype(out, node);
            break;
        }
        sbuf_puts(out, "<!DOCTYPE ");
        sbuf_put_ucs4(out, node->text, doctype_name_len(node));
        sbuf_putc(out, '>');
        break;
    case TH_NODE_PI:
        if (opts->markdown == TH_MARKDOWN_HTML_INLINE) {
            break;
        }
        /* XML closes a PI with "?>"; the HTML serialization has no PI syntax and ends the bogus-comment form at ">". */
        if (opts->xml) {
            if (node->tag_flags & TH_PI_XML_INVALID) { /* GCOVR_EXCL_BR_LINE: invalid PIs are filtered above */
                break;                                 /* GCOVR_EXCL_LINE */
            }
            sbuf_puts(out, "<?");
            sbuf_put_ucs4(out, node->text, node->attr_count + 1);
            Py_ssize_t data_start = node->attr_count + 1;
            while (data_start < node->text_len) {
                Py_UCS4 ch = node->text[data_start];
                if (!xml_char_invalid(ch) && ch != ' ' && ch != '\t' && ch != '\n' && ch != '\r') {
                    break;
                }
                data_start++;
            }
            sbuf_put_xml_pi_data(out, node->text + data_start, node->text_len - data_start);
            sbuf_puts(out, "?>");
        } else {
            sbuf_put_html_pi(out, tree, node);
        }
        break;
    case TH_NODE_CONTENT:
    case TH_NODE_DOCUMENT:
        if (opts->xml) {
            ser_xml_prefixes_pass(out, tree, node, opts);
        }
        descend = node->first_child; /* a transparent container emits only its children */
        break;
    }
    if (descend != NULL) {
        return descend;
    }
    /* ascend toward the root, closing each element whose children are done */
    while (node != root) {
        if (node->next_sibling != NULL) {
            return node->next_sibling;
        }
        node = node->parent;
        if (node->type == TH_NODE_ELEMENT && !(opts->inner && node == root)) {
            if (ser_markdown_unwrap(opts, node) || ser_rawtext_drops_end(opts, node) ||
                ser_xml_unwrap_leave(opts, node)) {
                continue;
            }
            if (cell_wrap != NULL && markdown_html_needs_wrap(node, root)) {
                sbuf_put_run(out, cell_wrap->close, cell_wrap->close_len);
            }
            ser_close_tag(out, node);
        }
    }
    return NULL;
}

static th_node *serialize_compact_step(sbuf *out, th_tree *tree, th_node *node, th_node *root,
                                       const th_serialize_opts *opts, const th_cell_wrap *cell_wrap) {
    return serialize_compact_step_impl(out, tree, node, root, opts, cell_wrap);
}

static void serialize_compact(sbuf *out, th_tree *tree, th_node *root, const th_serialize_opts *opts) {
    th_node *node = root;
    while (node != NULL) {
        node = serialize_compact_step(out, tree, node, root, opts, NULL);
    }
}

/* The next node of a walk inside element after node is done, closing each element left behind but not element
   itself: the ascent serialize_compact_step makes under inner. A template's content fragment on the way has no tag. */
static th_node *ser_markup_next(sbuf *out, th_node *node, const th_node *element, const th_serialize_opts *opts) {
    while (node != element) {
        if (node->next_sibling != NULL) {
            return node->next_sibling;
        }
        node = node->parent;
        if (node != element && node->type == TH_NODE_ELEMENT && !ser_rawtext_drops_end(opts, node)) {
            ser_close_tag(out, node);
        }
    }
    return NULL;
}

/* Walks the content with the common step and takes over the nodes it would get wrong: a text child of a raw-text
   element, written literally, and a raw-text element holding markup, opened and descended into here so the step never
   calls back and the recursion stops at one level however deep they nest. */
SER_NOINLINE void ser_put_rawtext_markup(sbuf *out, th_tree *tree, th_node *element, th_node *from,
                                         const th_serialize_opts *opts, int strip_comments) {
    th_serialize_opts content = *opts;
    content.inner = 1;
    /* the loop below opens a raw-text element holding markup itself, so this never runs inside another */
    content.in_rawtext = element->atom;
    th_node *node = from;
    while (node != NULL) {
        if ((node->type == TH_NODE_TEXT || node->type == TH_NODE_CDATA) &&
            ser_writes_rawtext(out, tree, node->parent)) {
            sbuf_put_rawtext_node(out, tree, node);
            node = ser_markup_next(out, node, element, &content);
        } else if (node->type == TH_NODE_COMMENT && strip_comments) {
            node = ser_markup_next(out, node, element, &content);
        } else if (node->type == TH_NODE_ELEMENT && ser_writes_rawtext(out, tree, node) &&
                   rawtext_markup_child(node) != NULL) {
            ser_open_tag(out, tree, node, &content);
            sbuf_putc(out, '>');
            node = node->first_child;
        } else {
            node = serialize_compact_step(out, tree, node, element, &content, NULL);
        }
    }
}

/* Indentation context for the pretty form: the output options plus the per-level
   unit the layout's Indent supplies. */
typedef struct {
    const th_serialize_opts *out;
    const Py_UCS4 *unit;
    Py_ssize_t unit_len;
    const th_indent_opts *policy;
    th_pretty_runs *runs;
} ser_opts;

/* Lines past this depth keep its prefix: parse_xml nests without limit, and a prefix that grew with the depth would
   make the output quadratic in the input. */
#define TH_MAX_PRETTY_INDENT_LEVELS 64

static void ser_newline_indent(sbuf *out, const ser_opts *opts, int depth) {
    if (depth == 0 || opts->unit_len == 0) {
        sbuf_putc(out, '\n');
        return;
    }
    int levels = depth < TH_MAX_PRETTY_INDENT_LEVELS ? depth : TH_MAX_PRETTY_INDENT_LEVELS;
    const Py_ssize_t room = (PY_SSIZE_T_MAX - out->len - 1) / opts->unit_len;
    if (levels > room) { /* GCOVR_EXCL_BR_LINE: allocation size overflow */
        out->failed = 1; /* GCOVR_EXCL_LINE: allocation size overflow */
        return;          /* GCOVR_EXCL_LINE: allocation size overflow */
    }
    Py_ssize_t length = levels * opts->unit_len;
    TH_WORK_STEPS_ADD(length);
    sbuf_reserve(out, length + 1);
    if (out->failed) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return;        /* GCOVR_EXCL_LINE: allocation failure */
    }
    out->data[out->len++] = '\n';
    Py_UCS4 *indent = out->data + out->len;
    memcpy(indent, opts->unit, (size_t)opts->unit_len * sizeof(Py_UCS4));
    /* Doubling the copied prefix avoids one capacity check and small copy per level. */
    for (Py_ssize_t written = opts->unit_len; written < length;) {
        Py_ssize_t chunk = written < length - written ? written : length - written;
        memcpy(indent + written, indent, (size_t)chunk * sizeof(Py_UCS4));
        written += chunk;
    }
    out->len += length;
}

/* The HTML elements the default CSS lays out as blocks (display block, list-item,
   table parts, or none). Whitespace at a block's edges and between block siblings
   renders nothing, so the pretty layout may add or drop it there and nowhere else. */
static int pretty_is_block_atom(uint16_t atom) {
    switch (atom) {
    case TH_TAG_ADDRESS:
    case TH_TAG_ARTICLE:
    case TH_TAG_ASIDE:
    case TH_TAG_BLOCKQUOTE:
    case TH_TAG_BODY:
    case TH_TAG_CAPTION:
    case TH_TAG_CENTER:
    case TH_TAG_COL:
    case TH_TAG_COLGROUP:
    case TH_TAG_DD:
    case TH_TAG_DETAILS:
    case TH_TAG_DIALOG:
    case TH_TAG_DIR:
    case TH_TAG_DIV:
    case TH_TAG_DL:
    case TH_TAG_DT:
    case TH_TAG_FIELDSET:
    case TH_TAG_FIGCAPTION:
    case TH_TAG_FIGURE:
    case TH_TAG_FOOTER:
    case TH_TAG_FORM:
    case TH_TAG_FRAME:
    case TH_TAG_FRAMESET:
    case TH_TAG_H1:
    case TH_TAG_H2:
    case TH_TAG_H3:
    case TH_TAG_H4:
    case TH_TAG_H5:
    case TH_TAG_H6:
    case TH_TAG_HEAD:
    case TH_TAG_HEADER:
    case TH_TAG_HGROUP:
    case TH_TAG_HR:
    case TH_TAG_HTML:
    case TH_TAG_LEGEND:
    case TH_TAG_LI:
    case TH_TAG_LISTING:
    case TH_TAG_MAIN:
    case TH_TAG_MENU:
    case TH_TAG_NAV:
    case TH_TAG_OL:
    case TH_TAG_P:
    case TH_TAG_PLAINTEXT:
    case TH_TAG_PRE:
    case TH_TAG_SEARCH:
    case TH_TAG_SECTION:
    case TH_TAG_SUMMARY:
    case TH_TAG_TABLE:
    case TH_TAG_TBODY:
    case TH_TAG_TD:
    case TH_TAG_TFOOT:
    case TH_TAG_TH:
    case TH_TAG_THEAD:
    case TH_TAG_TR:
    case TH_TAG_UL:
    case TH_TAG_XMP:
        return 1;
    default:
        return 0;
    }
}

typedef enum {
    PRETTY_TAG_INLINE,
    PRETTY_TAG_BLOCK,
    PRETTY_TAG_INFERRED_BLOCK,
    PRETTY_TAG_FORCED_INLINE,
    PRETTY_TAG_NEUTRAL,
} pretty_tag_layout;

static uint16_t pretty_atom(th_tree *tree, const th_node *node) {
    /* HTML fragment roots carry the html atom for parsing, even when their context is another tag. */
    if (node->atom == TH_TAG_HTML && node == tree->fragment_root &&
        !ser_value_iequals(node->text, node->text_len, "html")) {
        return tree->ctx_atom;
    }
    return node->atom;
}

static pretty_tag_layout pretty_tag(sbuf *out, th_tree *tree, const th_node *node, const th_indent_opts *indent) {
    if (indent->has_overrides) {
        PyObject *name = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, node->text, node->text_len);
        if (name == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure */
            out->failed = 1;          /* GCOVR_EXCL_LINE: allocation failure */
            return PRETTY_TAG_INLINE; /* GCOVR_EXCL_LINE: allocation failure */
        }
        int block = PySet_Contains(indent->block_tags, name);
        int inline_tag = PySet_Contains(indent->inline_tags, name);
        Py_DECREF(name);
        if (block == 1) {
            return PRETTY_TAG_BLOCK;
        }
        if (inline_tag == 1) {
            return PRETTY_TAG_FORCED_INLINE;
        }
    }
    uint16_t atom = pretty_atom(tree, node);
    if (indent->default_block && atom == TH_TAG_UNKNOWN) {
        return PRETTY_TAG_INFERRED_BLOCK;
    }
    return pretty_is_block_atom(atom) ? PRETTY_TAG_BLOCK : PRETTY_TAG_INLINE;
}

/* How the pretty layout writes a node's children. */
enum {
    PRETTY_INLINE,   /* verbatim on the node's own line: its whitespace may render */
    PRETTY_RUNS,     /* a block container: block children on their own lines, the
                        inline content between them one line per run */
    PRETTY_ELEMENTS, /* element-only content with no rendering rules (XML, SVG,
                        MathML): one child per line */
};

static int pretty_is_blank(th_tree *tree, th_node *node) {
    if (node->type != TH_NODE_TEXT) {
        return 0;
    }
    const Py_UCS4 *text = need_text(tree, node);
    if (text == NULL && node->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
        return 0;                             /* GCOVR_EXCL_LINE: the run that writes this node fails */
    }
    for (Py_ssize_t index = 0; index < node->text_len; index++) {
        if (!is_space(text[index])) {
            return 0;
        }
    }
    return 1;
}

/* An inferred block may render inline, making its leading and trailing spaces significant. */
static int pretty_has_inline(sbuf *out, th_tree *tree, const th_node *parent, const th_indent_opts *indent) {
    for (th_node *child = parent->first_child; child != NULL; child = child->next_sibling) {
        if (child->type == TH_NODE_ELEMENT) {
            if (child->ns != TH_NS_HTML) {
                return 1;
            }
            pretty_tag_layout tag = pretty_tag(out, tree, child, indent);
            if (tag == PRETTY_TAG_INLINE || tag == PRETTY_TAG_FORCED_INLINE) {
                return 1;
            }
        } else if (child->type == TH_NODE_CDATA || (child->type == TH_NODE_TEXT && !pretty_is_blank(tree, child))) {
            return 1;
        }
    }
    return 0;
}

static SER_NOINLINE int pretty_configured_layout(sbuf *out, th_tree *tree, th_node *node,
                                                 const th_indent_opts *indent) {
    pretty_tag_layout tag = pretty_tag(out, tree, node, indent);
    uint16_t atom = pretty_atom(tree, node);
    if (tag == PRETTY_TAG_INLINE || tag == PRETTY_TAG_FORCED_INLINE || atom == TH_TAG_PRE || atom == TH_TAG_LISTING ||
        atom == TH_TAG_TEXTAREA || atom == TH_TAG_TITLE ||
        (atom != node->atom && is_rawtext_tag(atom, th_tag_atom_flags[atom], tree->scripting))) {
        return PRETTY_INLINE;
    }
    if (tag == PRETTY_TAG_INFERRED_BLOCK && pretty_has_inline(out, tree, node, indent)) {
        return PRETTY_INLINE;
    }
    return PRETTY_RUNS;
}

/* An XML tree carries no HTML rendering, and in foreign content only the absence
   of text says whitespace is free to add (the libxml2 rule): any text child keeps
   the element verbatim, so reindenting its own output reproduces it. SVG <text>
   renders the whitespace between its tspans, so it stays verbatim even without. */
static int pretty_layout(sbuf *out, th_tree *tree, th_node *node, const th_indent_opts *policy) {
    if (node->type != TH_NODE_ELEMENT) {
        return PRETTY_RUNS;
    }
    if (th_tree_is_xml(tree) || node->ns != TH_NS_HTML) {
        if (node->ns == TH_NS_SVG && ser_value_iequals(node->text, node->text_len, "text")) {
            return PRETTY_INLINE;
        }
        for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
            if (child->type == TH_NODE_TEXT || child->type == TH_NODE_CDATA) {
                return PRETTY_INLINE;
            }
        }
        return PRETTY_ELEMENTS;
    }
    if (policy != NULL) {
        return pretty_configured_layout(out, tree, node, policy);
    }
    return pretty_is_block_atom(node->atom) && node->atom != TH_TAG_PRE && node->atom != TH_TAG_LISTING ? PRETTY_RUNS
                                                                                                        : PRETTY_INLINE;
}

static pretty_tag_layout pretty_child_tag(sbuf *out, th_tree *tree, const th_node *child,
                                          const th_indent_opts *indent) {
    if (child->type == TH_NODE_TEXT || child->type == TH_NODE_CDATA) {
        return PRETTY_TAG_INLINE;
    }
    const th_node *parent = child->parent;
    if (parent->type == TH_NODE_DOCUMENT) {
        return PRETTY_TAG_BLOCK;
    }
    if (parent->type == TH_NODE_ELEMENT && (th_tree_is_xml(tree) || parent->ns != TH_NS_HTML)) {
        return PRETTY_TAG_BLOCK;
    }
    pretty_tag_layout tag = PRETTY_TAG_NEUTRAL;
    if (child->type == TH_NODE_ELEMENT) {
        tag = child->ns == TH_NS_HTML ? pretty_tag(out, tree, child, indent) : PRETTY_TAG_INLINE;
    }
    if (tag == PRETTY_TAG_FORCED_INLINE) {
        return PRETTY_TAG_INLINE;
    }
    uint16_t atom = pretty_atom(tree, parent);
    if (parent->type == TH_NODE_ELEMENT && (atom == TH_TAG_HTML || atom == TH_TAG_HEAD)) {
        return PRETTY_TAG_BLOCK;
    }
    return tag;
}

static th_pretty_run *pretty_level(sbuf *out, th_pretty_runs *runs, size_t depth) {
    if (depth >= runs->capacity) {
        size_t capacity, bytes;
        int fits = th_grow_cap(depth + 1, runs->capacity, 8, sizeof(th_pretty_run), &capacity, &bytes);
        if (!fits) {         /* GCOVR_EXCL_BR_LINE: allocation size overflow */
            out->failed = 1; /* GCOVR_EXCL_LINE: allocation size overflow */
            return NULL;     /* GCOVR_EXCL_LINE: allocation size overflow */
        }
        th_pretty_run *levels = PyMem_Realloc(runs->levels, bytes);
        if (levels == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            out->failed = 1;  /* GCOVR_EXCL_LINE: allocation failure */
            return NULL;      /* GCOVR_EXCL_LINE: allocation failure */
        }
        memset(levels + runs->capacity, 0, (capacity - runs->capacity) * sizeof(th_pretty_run));
        runs->levels = levels;
        runs->capacity = capacity;
    }
    return &runs->levels[depth];
}

/* Siblings between definite blocks are scanned once, even if inferred blocks in the run nest or span chunks. */
static SER_NOINLINE int pretty_configured_is_block(sbuf *out, th_tree *tree, th_node *child, const ser_opts *opts,
                                                   int depth) {
    pretty_tag_layout tag = pretty_child_tag(out, tree, child, opts->policy);
    if (tag == PRETTY_TAG_BLOCK) {
        return 1;
    }
    if (opts->runs == NULL) {
        return 0;
    }
    th_pretty_run *run = pretty_level(out, opts->runs, (size_t)depth);
    if (run == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return 0;      /* GCOVR_EXCL_LINE: allocation failure */
    }
    if (run->parent != child->parent) {
        *run = (th_pretty_run){.parent = child->parent};
        th_node *item = child;
        for (; item != NULL; item = item->next_sibling) {
            TH_WORK_STEPS_ADD(1);
            pretty_tag_layout next = pretty_child_tag(out, tree, item, opts->policy);
            if (next == PRETTY_TAG_BLOCK) {
                break;
            }
            if (next == PRETTY_TAG_INLINE && !pretty_is_blank(tree, item)) {
                run->has_inline = 1;
            }
        }
        run->end = item;
    }
    return tag == PRETTY_TAG_INFERRED_BLOCK && !run->has_inline;
}

static inline int pretty_is_block(sbuf *out, th_tree *tree, th_node *child, const ser_opts *opts, int depth) {
    if (opts->policy != NULL) {
        return pretty_configured_is_block(out, tree, child, opts, depth);
    }
    if (child->type == TH_NODE_TEXT || child->type == TH_NODE_CDATA) {
        return 0;
    }
    const th_node *parent = child->parent;
    if (parent->type == TH_NODE_DOCUMENT ||
        (parent->type == TH_NODE_ELEMENT && (th_tree_is_xml(tree) || parent->ns != TH_NS_HTML ||
                                             parent->atom == TH_TAG_HTML || parent->atom == TH_TAG_HEAD))) {
        return 1;
    }
    return child->type == TH_NODE_ELEMENT && child->ns == TH_NS_HTML && pretty_is_block_atom(child->atom);
}

static void pretty_advance_block(th_pretty_runs *runs, size_t depth, const th_node *child) {
    if (depth < runs->capacity && runs->levels[depth].end == child) {
        runs->levels[depth].parent = NULL;
    }
}

/* The first node from start on that begins a line inside parent: a block child, or
   the first visible node of an inline run. Whitespace-only text between blocks is
   skipped, since the layout writes its own. */
static th_node *pretty_first_item(th_tree *tree, th_node *start) {
    while (start != NULL && pretty_is_blank(tree, start)) {
        start = start->next_sibling;
    }
    return start;
}

static int pretty_has_block(sbuf *out, th_tree *tree, th_node *first, const ser_opts *opts, int depth) {
    for (th_node *child = first; child != NULL; child = child->next_sibling) {
        if (pretty_is_block(out, tree, child, opts, depth)) {
            return 1;
        }
    }
    return 0;
}

/* Write one inline run -- start and the siblings up to the next block child --
   verbatim on one line, trimming the whitespace at its two ends: they touch a
   block boundary, where whitespace renders nothing, and the layout's own newline
   replaces it. Returns the run's last sibling, so the walk resumes after it. */
static th_node *pretty_emit_run(sbuf *out, th_tree *tree, th_node *start, const th_serialize_opts *opts,
                                const ser_opts *pretty, int depth) {
    th_node *last = start;
    th_node *visible = start;
    for (th_node *node = start->next_sibling; node != NULL && !pretty_is_block(out, tree, node, pretty, depth);
         node = node->next_sibling) {
        last = node;
        if (!pretty_is_blank(tree, node)) {
            visible = node;
        }
    }
    for (th_node *node = start;; node = node->next_sibling) {
        if (node->type == TH_NODE_TEXT) {
            const Py_UCS4 *text = need_text(tree, node);
            if (text == NULL && node->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                out->failed = 1;                      /* GCOVR_EXCL_LINE: allocation failure */
                return last;                          /* GCOVR_EXCL_LINE: allocation failure */
            }
            Py_ssize_t begin = 0;
            Py_ssize_t end = node->text_len;
            while (begin < end && node == start && is_space(text[begin])) {
                begin++;
            }
            while (end > begin && node == visible && is_space(text[end - 1])) {
                end--;
            }
            if (opts->xml) {
                sbuf_put_xml_text(out, text + begin, end - begin, 0);
            } else {
                sbuf_put_text(out, text + begin, end - begin, 0, opts->formatter);
            }
        } else {
            serialize_compact(out, tree, node, opts);
        }
        if (node == visible) {
            return last;
        }
    }
}

/* Emit one node under the pretty layout and return the next node the walk rooted at
   root visits, or NULL once the subtree is done; *depth carries the current
   indentation level across the walk (and, so serialize_iter can suspend the walk,
   across chunks). A node is written at the current position with no leading
   whitespace; a parent emits the newline and indent before each child, so the root
   starts at column zero. The layout only adds whitespace where it renders nothing
   (pretty_layout), so the reparsed text reads the same and reindenting the output
   reproduces it. */
static th_node *serialize_pretty_step(sbuf *out, th_tree *tree, th_node *node, th_node *root, const ser_opts *opts,
                                      int *depth) {
    th_serialize_opts leaf_opts = *opts->out;
    leaf_opts.inner = 0;
    if (opts->runs != NULL) {
        pretty_advance_block(opts->runs, (size_t)*depth, node);
    }
    if (opts->out->inner && node == root) {
        out->context_root = root;
        if (!opts->out->xml && node->type == TH_NODE_ELEMENT && node->ns == TH_NS_HTML) {
            if (is_serialize_void_atom(node->atom)) {
                return NULL;
            }
            if (opts->out->inject_meta && node->atom == TH_TAG_HEAD && !ser_head_has_charset_meta(tree, node)) {
                ser_emit_meta_charset(out, opts->out);
                if (pretty_first_item(tree, node->first_child) != NULL) {
                    ser_newline_indent(out, opts, *depth);
                }
            }
        }
        if (pretty_layout(out, tree, node, opts->policy) == PRETTY_INLINE) {
            for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
                serialize_compact(out, tree, child, &leaf_opts);
            }
            return NULL;
        }
        return pretty_first_item(tree, node->first_child);
    }
    if (node != root && !pretty_is_block(out, tree, node, opts, *depth)) {
        node = pretty_emit_run(out, tree, node, &leaf_opts, opts, *depth);
    } else if (node->type == TH_NODE_DOCUMENT || node->type == TH_NODE_CONTENT) {
        if (opts->out->xml) {
            ser_xml_prefixes_pass(out, tree, node, opts->out);
        }
        return pretty_first_item(tree, node->first_child);
    } else if (node->type != TH_NODE_ELEMENT || (node->ns == TH_NS_HTML && is_serialize_void_atom(node->atom)) ||
               node->option_copy || ser_writes_rawtext(out, tree, node) ||
               pretty_layout(out, tree, node, opts->policy) == PRETTY_INLINE ||
               (opts->out->xml && ser_xml_left_out(out, tree, node, opts->out))) {
        /* a leaf, a raw-text or whitespace-significant element, inline content, or an element
           XML leaves out: written verbatim, and treated as a leaf by the walk */
        serialize_compact(out, tree, node, &leaf_opts);
    } else {
        /* meta_charset injects the declaration as head's first child, on its own
           indented line */
        int inject = !opts->out->xml && opts->out->inject_meta && node->ns == TH_NS_HTML && node->atom == TH_TAG_HEAD &&
                     !ser_head_has_charset_meta(tree, node);
        th_node *first = pretty_first_item(tree, node->first_child);
        ser_open_tag(out, tree, node, opts->out);
        if (first == NULL && !inject) {
            if (opts->out->xml) {
                sbuf_puts(out, "/>");
            } else {
                sbuf_putc(out, '>');
                ser_close_tag(out, node);
            }
        } else if (!inject && !pretty_has_block(out, tree, first, opts, *depth + 1)) {
            /* one inline run and no block child: the run stays on the tag's line */
            sbuf_putc(out, '>');
            pretty_emit_run(out, tree, first, &leaf_opts, opts, *depth + 1);
            ser_close_tag(out, node);
        } else {
            sbuf_putc(out, '>');
            if (inject) {
                ser_newline_indent(out, opts, *depth + 1);
                ser_emit_meta_charset(out, opts->out);
            }
            if (first != NULL) {
                ser_newline_indent(out, opts, *depth + 1);
                *depth += 1; /* an element indents its children one level deeper */
                return first;
            }
            ser_newline_indent(out, opts, *depth);
            ser_close_tag(out, node);
        }
    }
    /* ascend toward the root, closing each element once its children are done */
    while (node != root) {
        th_node *parent = node->parent;
        th_node *next = pretty_first_item(tree, node->next_sibling);
        if (next != NULL) {
            ser_newline_indent(out, opts, *depth);
            return next;
        }
        if (parent->type == TH_NODE_ELEMENT && !(opts->out->inner && parent == root)) {
            *depth -= 1;
            ser_newline_indent(out, opts, *depth);
            ser_close_tag(out, parent);
        }
        node = parent;
    }
    return NULL;
}

static void serialize_pretty(sbuf *out, th_tree *tree, th_node *root, const ser_opts *opts, int depth0) {
    th_node *node = root;
    int depth = depth0;
    while (node != NULL) {
        node = serialize_pretty_step(out, tree, node, root, opts, &depth);
    }
}

th_node *th_tree_document(th_tree *tree) {
    return tree->fragment_root != NULL ? tree->fragment_root : tree->document;
}

Py_UCS4 *th_node_data(th_tree *tree, th_node *node, Py_ssize_t *out_len) {
    Py_ssize_t len = node->type == TH_NODE_DOCTYPE ? doctype_name_len(node) : node->text_len;
    *out_len = len;
    Py_UCS4 *out = PyMem_Malloc((len ? len : 1) * sizeof(Py_UCS4));
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (len) {
        const Py_UCS4 *text = need_text(tree, node);
        if (text == NULL) {  /* GCOVR_EXCL_BR_LINE: lazy text OOM */
            PyMem_Free(out); /* GCOVR_EXCL_LINE: allocation failure */
            return NULL;     /* GCOVR_EXCL_LINE: allocation failure */
        }
        memcpy(out, text, (size_t)len * sizeof(Py_UCS4));
    }
    return out;
}

/* The doctype's public and system identifiers, sliced out of the stored
   "name \"public\" \"system\"" text. Returns 1 and sets all four out params when
   the doctype carries identifiers, 0 when it is just a name. Either identifier may
   be present but empty (a SYSTEM doctype has no public id, a PUBLIC doctype may
   omit the system id), and build_doctype_text always writes both quoted strings
   together, so the closing quotes are guaranteed and no bounds check is needed.
   node->attr_count records the public id's length so the split holds even when an
   identifier embeds a quote. */
int th_node_doctype_ids(th_node *node, const Py_UCS4 **public_id, Py_ssize_t *public_len, const Py_UCS4 **system_id,
                        Py_ssize_t *system_len) {
    Py_ssize_t name_len = doctype_name_len(node);
    if (name_len >= node->text_len) {
        return 0;
    }
    /* attr_count holds the public id's length, so the two identifiers split
       unambiguously even when either one embeds a quote (a scan for the closing
       `"` would stop early on `SYSTEM 'taco"quote'`). */
    Py_ssize_t pos = name_len + 2; /* skip the space and the opening quote */
    *public_id = &node->text[pos];
    *public_len = node->attr_count;
    pos += node->attr_count + 3; /* skip the closing quote, the separating space, and the next opening quote */
    *system_id = &node->text[pos];
    *system_len = node->text_len - pos - 1; /* drop the trailing closing quote */
    return 1;
}

static size_t collect_text(sbuf *out, th_tree *tree, th_node *root) {
    size_t walked = 0;
    if (tree->has_cdata) {
        for (th_node *node = root->first_child; node != NULL; node = preorder_next(node, root)) {
            TH_WORK_STEP();
            walked++;
            if (th_node_is_text(node)) {
                sbuf_put_ucs4(out, need_text(tree, node), node->text_len);
            }
        }
        return walked;
    }
    /* a tree that never held a CDATA section tests each node for the one type; XSLT's cdata-section-elements retypes
       result text without node_new, but only on the way to the serializer, which reads no text through here */
    for (th_node *node = root->first_child; node != NULL; node = preorder_next(node, root)) {
        TH_WORK_STEP();
        walked++;
        if (node->type == TH_NODE_TEXT) {
            sbuf_put_ucs4(out, need_text(tree, node), node->text_len);
        }
    }
    return walked;
}

Py_UCS4 *th_node_text_walked(th_tree *tree, th_node *node, Py_ssize_t *out_len, size_t *walked) {
    sbuf out = {0};
    *walked = 0;
    if (th_node_is_text(node)) {
        sbuf_put_ucs4(&out, need_text(tree, node), node->text_len);
    } else {
        *walked = collect_text(&out, tree, node);
    }
    return sbuf_finish(&out, out_len);
}

Py_UCS4 *th_node_text(th_tree *tree, th_node *node, Py_ssize_t *out_len) {
    size_t walked;
    return th_node_text_walked(tree, node, out_len, &walked);
}

Py_UCS4 *th_node_child_text(th_tree *tree, th_node *node, Py_ssize_t *out_len) {
    sbuf out = {0};
    for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
        if (th_node_is_text(child)) {
            sbuf_put_ucs4(&out, need_text(tree, child), child->text_len);
        }
    }
    return sbuf_finish(&out, out_len);
}

static PyObject *string_from_bits(const Py_UCS4 *data, Py_ssize_t length, Py_UCS4 bits) {
    Py_UCS4 maxchar = bits <= 0x7F ? 0x7F : bits <= 0xFF ? 0xFF : bits <= 0xFFFF ? 0xFFFF : 0x10FFFF;
    PyObject *result = PyUnicode_New(length, th_str_maxchar(maxchar));
    if (result == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return NULL;      /* GCOVR_EXCL_LINE: allocation failure */
    }
    int kind = PyUnicode_KIND(result);
    if (kind == PyUnicode_1BYTE_KIND) {
        Py_UCS1 *destination = PyUnicode_1BYTE_DATA(result);
        for (Py_ssize_t index = 0; index < length; index++) {
            destination[index] = (Py_UCS1)data[index];
        }
#ifndef PYPY_VERSION
    } else if (kind == PyUnicode_2BYTE_KIND) {
        Py_UCS2 *destination = PyUnicode_2BYTE_DATA(result);
        for (Py_ssize_t index = 0; index < length; index++) {
            destination[index] = (Py_UCS2)data[index];
        }
#endif
    } else {
        memcpy(PyUnicode_4BYTE_DATA(result), data, (size_t)length * sizeof(Py_UCS4));
    }
    return result;
}

PyObject *th_markup_string(const Py_UCS4 *data, Py_ssize_t length) {
    /* CPython reuses its cached Latin-1 characters through this constructor. */
    if (length <= 1) {
        return PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, data, length);
    }
    Py_UCS4 bits = 0;
    Py_ssize_t end = 0;
    /* Check the width in blocks so the inner loop vectorizes and wide output stops the scan early. */
    while (end < length && bits <= 0xFFFF) {
        Py_ssize_t index = end;
        end += Py_MIN(length - end, 256);
        for (; index < end; index++) {
            bits |= data[index];
        }
    }
    return string_from_bits(data, length, bits);
}

const void *th_node_chars(th_tree *tree, th_node *node, int *kind) {
    if (text_is_span(node)) {
        *kind = tree->kind;
        return (const char *)tree->data + text_span_offset(node) * tree->kind;
    }
    *kind = PyUnicode_4BYTE_KIND;
    return node->text;
}

Py_UCS4 th_chars_width_bits_long(const void *data, int kind, Py_ssize_t length) {
    Py_UCS4 limit = kind == PyUnicode_1BYTE_KIND ? 0x7F : kind == PyUnicode_2BYTE_KIND ? 0xFF : 0xFFFF;
    Py_UCS4 bits = 0;
    /* blocks keep the inner loops free of exits, so they vectorize, and a wide character ends the scan early */
    for (Py_ssize_t start = 0; start < length && bits <= limit; start += 512) {
        Py_ssize_t end = Py_MIN(length, start + 512);
        if (kind == PyUnicode_1BYTE_KIND) {
            const Py_UCS1 *chars = (const Py_UCS1 *)data;
            Py_UCS1 block = 0;
            for (Py_ssize_t index = start; index < end; index++) {
                block |= chars[index];
            }
            bits |= block;
        } else if (kind == PyUnicode_2BYTE_KIND) {
            const Py_UCS2 *chars = (const Py_UCS2 *)data;
            Py_UCS2 block = 0;
            for (Py_ssize_t index = start; index < end; index++) {
                block |= chars[index];
            }
            bits |= block;
        } else {
            const Py_UCS4 *chars = (const Py_UCS4 *)data;
            for (Py_ssize_t index = start; index < end; index++) {
                bits |= chars[index];
            }
        }
    }
    return bits;
}

/* The text of a subtree with several Text nodes, from `first` on: a UCS-4 snapshot whose OR picks the output width. */
static PyObject *snapshot_text_string(th_tree *tree, th_node *root, th_node *first) {
    sbuf snapshot = {0};
    Py_UCS4 bits = 0;
    for (th_node *node = first; node != NULL; node = preorder_next(node, root)) {
        if (!th_node_is_text(node) || node->text_len == 0) {
            continue;
        }
        const Py_UCS4 *text = need_text(tree, node);
        if (text == NULL ||                                   /* GCOVR_EXCL_BR_LINE: allocation failure or overflow */
            node->text_len > PY_SSIZE_T_MAX - snapshot.len) { /* GCOVR_EXCL_BR_LINE: allocation failure or overflow */
            PyMem_Free(snapshot.data);                        /* GCOVR_EXCL_LINE: allocation failure or overflow */
            return PyErr_NoMemory();                          /* GCOVR_EXCL_LINE: allocation failure or overflow */
        }
        sbuf_reserve(&snapshot, node->text_len);
        if (snapshot.failed) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
            PyMem_Free(snapshot.data); /* GCOVR_EXCL_LINE: allocation failure */
            return PyErr_NoMemory();   /* GCOVR_EXCL_LINE: allocation failure */
        }
        Py_UCS4 *destination = snapshot.data + snapshot.len;
        for (Py_ssize_t index = 0; index < node->text_len; index++) {
            Py_UCS4 character = text[index];
            destination[index] = character;
            bits |= character;
        }
        snapshot.len += node->text_len;
    }
    PyObject *result = string_from_bits(snapshot.data, snapshot.len, bits);
    PyMem_Free(snapshot.data);
    return result;
}

/* A subtree holding a single Text node with characters, the common case of a leaf element or a lone Text node, gets
   its str built straight from where those characters sit: no UCS-4 snapshot, no realized span, and a memcpy whenever
   the storage width is the output width. Several Text nodes take the snapshot walk. */
/* Each pairing of widths gets its own loop over typed pointers, so the compiler vectorizes every one. */
void th_chars_copy(void *destination, int destination_kind, const void *source, int source_kind, Py_ssize_t length) {
    if (destination_kind == source_kind) {
        memcpy(destination, source, (size_t)length * (size_t)source_kind);
    } else if (destination_kind == PyUnicode_1BYTE_KIND && source_kind == PyUnicode_2BYTE_KIND) {
        Py_UCS1 *out = destination;
        const Py_UCS2 *in = source;
        for (Py_ssize_t index = 0; index < length; index++) {
            out[index] = (Py_UCS1)in[index];
        }
    } else if (destination_kind == PyUnicode_1BYTE_KIND) {
        Py_UCS1 *out = destination;
        const Py_UCS4 *in = source;
        for (Py_ssize_t index = 0; index < length; index++) {
            out[index] = (Py_UCS1)in[index];
        }
    } else if (destination_kind == PyUnicode_2BYTE_KIND && source_kind == PyUnicode_1BYTE_KIND) {
        Py_UCS2 *out = destination;
        const Py_UCS1 *in = source;
        for (Py_ssize_t index = 0; index < length; index++) {
            out[index] = (Py_UCS2)in[index];
        }
    } else if (destination_kind == PyUnicode_2BYTE_KIND) {
        Py_UCS2 *out = destination;
        const Py_UCS4 *in = source;
        for (Py_ssize_t index = 0; index < length; index++) {
            out[index] = (Py_UCS2)in[index];
        }
    } else if (source_kind == PyUnicode_1BYTE_KIND) {
        Py_UCS4 *out = destination;
        const Py_UCS1 *in = source;
        for (Py_ssize_t index = 0; index < length; index++) {
            out[index] = (Py_UCS4)in[index];
        }
    } else {
        Py_UCS4 *out = destination;
        const Py_UCS2 *in = source;
        for (Py_ssize_t index = 0; index < length; index++) {
            out[index] = (Py_UCS4)in[index];
        }
    }
}

/* Latin-1 storage copied out as ASCII, checking the bytes in the same pass, so ASCII text costs one copy and no
   separate width scan; a byte past 0x7F swaps the copy for a Latin-1 one. */
static PyObject *ascii_text_string(const Py_UCS1 *characters, Py_ssize_t length) {
    PyObject *result = PyUnicode_New(length, 0x7F);
    if (result == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return NULL;      /* GCOVR_EXCL_LINE: allocation failure */
    }
    Py_UCS1 *destination = PyUnicode_1BYTE_DATA(result);
    for (Py_ssize_t start = 0; start < length; start += 512) {
        Py_ssize_t end = Py_MIN(length, start + 512);
        Py_UCS1 bits = 0;
        for (Py_ssize_t index = start; index < end; index++) {
            destination[index] = characters[index];
            bits |= characters[index];
        }
        if (bits > 0x7F) {
            Py_DECREF(result);
            result = PyUnicode_New(length, 0xFF);
            if (result != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
                memcpy(PyUnicode_1BYTE_DATA(result), characters, (size_t)length);
            }
            return result;
        }
    }
    return result;
}

int th_tree_input_ascii(th_tree *tree, Py_ssize_t reading) {
    if (tree->source_ascii == 0) {
        if (reading < tree->length / 4) {
            return 0;
        }
        tree->source_ascii = th_chars_width_bits(tree->data, PyUnicode_1BYTE_KIND, tree->length) <= 0x7F ? 1 : -1;
    }
    return tree->source_ascii > 0;
}

static PyObject *single_text_string(th_tree *tree, th_node *node) {
    int kind;
    const void *characters = th_node_chars(tree, node, &kind);
    if (kind == PyUnicode_1BYTE_KIND) {
        if (!th_tree_input_ascii(tree, node->text_len)) {
            return ascii_text_string(characters, node->text_len);
        }
        PyObject *result = PyUnicode_New(node->text_len, 0x7F);
        if (result != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
            memcpy(PyUnicode_1BYTE_DATA(result), characters, (size_t)node->text_len);
        }
        return result;
    }
    Py_UCS4 bits = th_chars_width_bits(characters, kind, node->text_len);
    Py_UCS4 maxchar = bits <= 0x7F ? 0x7F : bits <= 0xFF ? 0xFF : bits <= 0xFFFF ? 0xFFFF : 0x10FFFF;
    PyObject *result = PyUnicode_New(node->text_len, th_str_maxchar(maxchar));
    if (result == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return NULL;      /* GCOVR_EXCL_LINE: allocation failure */
    }
    th_chars_copy(PyUnicode_DATA(result), PyUnicode_KIND(result), characters, kind, node->text_len);
    return result;
}

PyObject *th_node_text_string(th_tree *tree, th_node *root) {
    th_node *first = th_node_is_text(root) ? root : root->first_child;
    th_node *only = NULL;
    for (th_node *node = first; node != NULL; node = preorder_next(node, root)) {
        if (th_node_is_text(node) && node->text_len > 0) {
            if (only != NULL) {
                return snapshot_text_string(tree, root, only);
            }
            only = node;
        }
    }
    return only == NULL ? PyUnicode_New(0, 0x7F) : single_text_string(tree, only);
}

/* Copy every descendant Text node's code points of node into buf at pos, realizing
   zero-copy spans on the way; the caller sizes buf to at least the subtree's text
   length. The find(text=) C scan reuses one buffer across candidates so no per-node
   str is built; a Text or Content child of a content fragment is descended like an
   element. Stores the count of code points copied in out_len and returns 0, or -1
   when realizing a span fails. */
static int collect_text_into(th_tree *tree, th_node *root, Py_UCS4 *buf, Py_ssize_t *out_len) {
    Py_ssize_t pos = 0;
    for (th_node *node = root->first_child; node != NULL; node = preorder_next(node, root)) {
        if (th_node_is_text(node)) {
            const Py_UCS4 *text = need_text(tree, node);
            if (text == NULL && node->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                return -1;                            /* GCOVR_EXCL_LINE: allocation failure */
            }
            memcpy(buf + pos, text, (size_t)node->text_len * sizeof(Py_UCS4));
            pos += node->text_len;
        }
    }
    *out_len = pos;
    return 0;
}

int th_node_collect_text(th_tree *tree, th_node *node, Py_UCS4 *buf, Py_ssize_t *out_len) {
    return collect_text_into(tree, node, buf, out_len);
}

/* The WHATWG-conformant defaults the html/inner_html accessors serialize under:
   minimal escaping, source attribute order, no charset injection. */
static const th_serialize_opts ser_default_opts = {TH_FMT_WHATWG, 0,    0,    NULL, 0, 0,    0, NULL, 0, NULL,
                                                   NULL,          NULL, NULL, NULL, 0, NULL, 0, 0,    0, 0};

/* The HTML accessors use fixed options, so their walk can compile away the per-node XML and Markdown checks. */
static void serialize_default_html(sbuf *out, th_tree *tree, th_node *root) {
    th_node *node = root;
    while (node != NULL) {
        node = serialize_compact_step_impl(out, tree, node, root, &ser_default_opts, NULL);
    }
}

Py_UCS4 *th_node_html(th_tree *tree, th_node *node, Py_ssize_t *out_len) {
    sbuf out = {.written_parent = node->parent};
    sbuf_presize_for_root(&out, tree, node);
    serialize_default_html(&out, tree, node);
    return sbuf_finish(&out, out_len);
}

/* The html accessor defaults with the CommonMark attribute-name filter, for the HTML Markdown embeds raw. */
Py_UCS4 *th_node_markdown_html(th_tree *tree, th_node *node, th_markdown_html context, Py_ssize_t *clone_budget,
                               Py_ssize_t *out_len) {
    sbuf out = {0};
    const th_serialize_opts opts = {TH_FMT_WHATWG, 0,    0, NULL, 0, 0, 0, NULL, (int)context, NULL, clone_budget, NULL,
                                    NULL,          NULL, 0, NULL, 0, 0, 0, 0};
    serialize_compact(&out, tree, node, &opts);
    return sbuf_finish(&out, out_len);
}

Py_UCS4 *th_node_markdown_open_tag(th_tree *tree, th_node *node, th_markdown_html context, Py_ssize_t *clone_budget,
                                   Py_ssize_t *out_len) {
    sbuf out = {0};
    const th_serialize_opts opts = {TH_FMT_WHATWG, 0,    0, NULL, 0, 0, 0, NULL, (int)context, NULL, clone_budget, NULL,
                                    NULL,          NULL, 0, NULL, 0, 0, 0, 0};
    ser_open_tag(&out, tree, node, &opts);
    sbuf_putc(&out, '>');
    return sbuf_finish(&out, out_len);
}

Py_UCS4 *th_node_markdown_wrapped_html(th_tree *tree, th_node *node, th_markdown_html context, const th_cell_wrap *wrap,
                                       Py_ssize_t *clone_budget, Py_ssize_t *out_len) {
    sbuf out = {0};
    const th_serialize_opts opts = {TH_FMT_WHATWG, 0,    0, NULL, 0, 0, 0, NULL, (int)context, NULL, clone_budget, NULL,
                                    NULL,          NULL, 0, NULL, 0, 0, 0, 0};
    th_node *current = node;
    while (current != NULL) {
        current = serialize_compact_step(&out, tree, current, node, &opts, wrap);
    }
    return sbuf_finish(&out, out_len);
}

Py_UCS4 *th_node_inner_html(th_tree *tree, th_node *node, Py_ssize_t *out_len) {
    sbuf out = {.context_root = node};
    if (node->type == TH_NODE_ELEMENT && node->ns == TH_NS_HTML && is_serialize_void_atom(node->atom)) {
        return sbuf_finish(&out, out_len);
    }
    /* a clonable shadow root sets the bit that marks a raw-text element */
    if (node->type == TH_NODE_ELEMENT && ser_writes_rawtext(&out, tree, node)) {
        ser_put_rawtext(&out, tree, node, &ser_default_opts);
    } else {
        for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
            serialize_default_html(&out, tree, child);
        }
    }
    return sbuf_finish(&out, out_len);
}

/* The inner_html defaults with XML/XHTML syntax on, the same rules Node.serialize(Html(xml=True)) emits under. */
static const th_serialize_opts ser_xml_opts = {TH_FMT_WHATWG, 0,    0,    NULL, 0, 1,    0, NULL, 0, NULL,
                                               NULL,          NULL, NULL, NULL, 0, NULL, 0, 0,    0, 0};

/* The children of node as XML. A non-NULL spend has each child of an XML tree carry the namespace declarations it
   inherits, charged to that account; NULL leaves them out. */
static Py_UCS4 *inner_xml(th_tree *tree, th_node *node, th_xml_ns_spend *spend, Py_ssize_t *out_len) {
    sbuf out = {.xml_unwritten = node};
    th_serialize_opts opts = ser_xml_opts;
    th_xml_xlink_walk xlink = {NULL, NULL};
    th_xml_ns_scope scope;
    ser_xml_ns_scope_init(&scope, node);
    opts.xml_scope = spend != NULL && th_tree_is_xml(tree) ? &scope : NULL;
    opts.xml_xlink = th_tree_is_xml(tree) ? &xlink : NULL;
    th_xml_unwrap unwrap = {.spend = {0, 0, TH_XML_NS_BASE}};
    opts.xml_ns_spend = spend != NULL ? spend : &unwrap.spend;
    unwrap.prefixes.above = spend == NULL ? &scope : NULL;
    opts.xml_unwrap = &unwrap;
    opts.xml_prefixes = ser_xml_prefixes_mode(tree);
    for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
        serialize_compact(&out, tree, child, &opts);
    }
    th_xml_unwrap_free(&unwrap);
    ser_xml_ns_scope_free(&scope);
    return sbuf_finish(&out, out_len);
}

Py_UCS4 *th_node_inner_xml(th_tree *tree, th_node *node, Py_ssize_t *out_len) {
    th_xml_ns_spend spend = {0, 0, TH_XML_NS_BASE};
    return inner_xml(tree, node, &spend, out_len);
}

Py_UCS4 *th_node_inner_xml_construct(th_tree *tree, th_node *node, Py_ssize_t *out_len) {
    th_xml_ns_spend spend = {0, 0, TH_XML_NS_FEED_BASE};
    return inner_xml(tree, node, &spend, out_len);
}

Py_UCS4 *th_node_inner_xml_local(th_tree *tree, th_node *node, Py_ssize_t *out_len) {
    return inner_xml(tree, node, NULL, out_len);
}

static int inner_preserves_text(sbuf *out, th_tree *tree, th_node *root, const th_serialize_opts *opts) {
    return opts->inner && !opts->xml && root->type == TH_NODE_ELEMENT && root->ns == TH_NS_HTML &&
           (ser_writes_rawtext(out, tree, root) || root->atom == TH_TAG_PRE || root->atom == TH_TAG_TEXTAREA ||
            root->atom == TH_TAG_LISTING);
}

static ser_opts pretty_options(const th_serialize_opts *opts, const th_indent_opts *indent, th_pretty_runs *runs) {
    return (ser_opts){
        opts,
        indent->unit,
        indent->unit_len,
        indent->has_overrides || indent->default_block ? indent : NULL,
        indent->default_block ? runs : NULL,
    };
}

static void serialize_layout(sbuf *out, th_tree *tree, th_node *node, const th_serialize_opts *opts,
                             const th_indent_opts *indent) {
    if (indent == NULL || inner_preserves_text(out, tree, node, opts)) {
        serialize_compact(out, tree, node, opts);
    } else {
        th_pretty_runs runs = {0};
        ser_opts pretty = pretty_options(opts, indent, &runs);
        serialize_pretty(out, tree, node, &pretty, 0);
        PyMem_Free(runs.levels);
    }
}

Py_UCS4 *th_node_serialize(th_tree *tree, th_node *node, const th_serialize_opts *opts, const th_indent_opts *indent,
                           Py_ssize_t *out_len) {
    sbuf out = {.context_root = opts->inner ? node : NULL,
                .written_parent = opts->inner ? NULL : node->parent,
                .xml_unwritten = opts->inner || node->type != TH_NODE_ELEMENT ? node : node->parent};
    sbuf_presize_for_markup(&out, tree, node, opts->formatter);
    if (opts->xml) {
        th_serialize_opts context = *opts;
        th_xml_xlink_walk xlink = {NULL, NULL};
        th_xml_ns_spend spend = {0, 0, TH_XML_NS_BASE};
        th_xml_unwrap unwrap = {.spend = {0, 0, TH_XML_NS_BASE}};
        th_xml_ns_scope scope;
        ser_xml_ns_scope_init(&scope, opts->inner ? node : node->parent);
        context.xml_scope = th_tree_is_xml(tree) ? &scope : NULL;
        context.xml_xlink = th_tree_is_xml(tree) ? &xlink : NULL;
        context.xml_ns_spend = opts->inner ? &spend : NULL;
        context.xml_unwrap = &unwrap;
        context.xml_prefixes = ser_xml_prefixes_mode(tree);
        serialize_layout(&out, tree, node, &context, indent);
        th_xml_unwrap_free(&unwrap);
        ser_xml_ns_scope_free(&scope);
    } else {
        serialize_layout(&out, tree, node, opts, indent);
    }
    return sbuf_finish(&out, out_len);
}

/* Emit whole nodes from cursor until the chunk holds at least this many code points;
   stopping only on a per-node boundary keeps each chunk near this size, bar the one
   case a single text node exceeds it (it still emits as one chunk). The output stays
   bounded to roughly one chunk, which is the point: no full-size string is built. */
#define TH_SERIALIZE_CHUNK 8192

/* The tree may be edited between chunks, so each chunk gathers the namespace scope it needs afresh rather than the
   cursor carrying one that points into the tree. A scope larger than a chunk would then cost more to gather than the
   chunk costs to write, every chunk, so a chunk that gathered one runs on until it holds as many code points as the
   gather walked ancestors and attributes. */
static int chunk_has_room(const sbuf *out, const th_xml_ns_scope *scope) {
    return out->len < TH_SERIALIZE_CHUNK || out->len < scope->walked;
}

Py_UCS4 *th_node_serialize_chunk(th_tree *tree, th_node *root, const th_serialize_opts *opts,
                                 const th_indent_opts *indent, th_ser_cursor *cursor, Py_ssize_t *out_len) {
    /* the earlier chunks still fund clone attributes, the value sets they wrote stay written, and the elements their
       comment checks walked keep their answers */
    sbuf out = {.clone_credit = cursor->clone_credit,
                .clone_seen = cursor->clone_seen,
                .clone_copied = cursor->clone_copied,
                .text_only_seen = cursor->text_only_seen,
                .context_root = opts->inner ? root : NULL,
                .written_parent = opts->inner ? NULL : root->parent,
                .xml_unwritten = opts->inner || root->type != TH_NODE_ELEMENT ? root : root->parent};
    th_serialize_opts context = *opts;
    th_xml_ns_scope scope;
    ser_xml_ns_scope_init(&scope, opts->inner ? root : root->parent);
    context.xml_scope = opts->xml && th_tree_is_xml(tree) ? &scope : NULL;
    context.xml_xlink = th_tree_is_xml(tree) ? &cursor->xlink : NULL; /* kept across chunks, like the resume node */
    context.xml_ns_spend = opts->inner ? &cursor->xml_ns : NULL;
    context.xml_unwrap = &cursor->unwrap;
    context.xml_prefixes = ser_xml_prefixes_mode(tree);
    opts = &context;
    /* one chunk grows to about TH_SERIALIZE_CHUNK before it is handed off, so size the
       buffer to that up front rather than let the doubling reserve walk 256 -> 8192 on
       every chunk (a node straddling the limit still forces at most one more grow) */
    sbuf_reserve(&out, TH_SERIALIZE_CHUNK);
    if (indent == NULL || inner_preserves_text(&out, tree, root, opts)) {
        while (cursor->node != NULL && chunk_has_room(&out, &scope)) {
            cursor->node = serialize_compact_step(&out, tree, cursor->node, root, opts, NULL);
        }
    } else {
        ser_opts pretty = pretty_options(opts, indent, &cursor->pretty_runs);
        while (cursor->node != NULL && chunk_has_room(&out, &scope)) {
            cursor->node = serialize_pretty_step(&out, tree, cursor->node, root, &pretty, &cursor->depth);
        }
    }
    cursor->xml_ns.flushed += out.len;
    cursor->unwrap.spend.flushed += out.len;
    cursor->clone_credit = out.clone_credit + out.len;
    cursor->clone_copied = out.clone_copied;
    cursor->clone_seen = out.clone_seen;
    out.clone_seen = NULL;
    cursor->text_only_seen = out.text_only_seen;
    out.text_only_seen = NULL;
    ser_xml_ns_scope_free(&scope);
    return sbuf_finish(&out, out_len);
}
