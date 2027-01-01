/* Native HTML sanitizer allowlist walk.

   The Python facade compiles policy and serializes the result. This entrypoint parses text input or snapshots an
   Element under its tree lock, releases the shared tree, then mutates the private tree. The mandatory safety rules run
   here so policy callbacks cannot bypass them. */

#include "core/ascii.h"
#include "core/common.h"
#include "core/hash.h"
#include "core/node_map.h"
#include "core/srcset.h"
#include "core/vec.h"
#include "core/work_steps.h"
#include "url/url.h"

#include "dom/nodes.h"
#include "serialize/xml_text.h"
#include "tokenizer/binding.h"
#include "tokenizer/charref.h"

#include <string.h>
#include <stdlib.h>

enum on_disallowed { ON_ESCAPE = 0, ON_STRIP = 1, ON_REMOVE = 2 };

typedef struct {
    const Py_UCS4 *value;
    uint32_t name_atom;
    th_src_span span;
} bleach_origin;

/* An xmlns or xmlns:P declaration on an element the walk is inside, and the declaration of the same name it shadows. */
typedef struct {
    uint32_t atom;
    uint8_t ns; /* TH_NS_SVG or TH_NS_MATHML for those namespaces, TH_NS_HTML for any other */
    Py_ssize_t shadowed;
} ns_decl;

typedef struct {
    const Py_UCS4 *value;
    uint32_t name_atom;
    uint32_t origin;
    uint8_t used;
} removed_attr;

typedef struct {
    th_node *node;
    uint32_t origin;
} safe_attr;

typedef struct {
    th_tree *tree;
    PyObject *tags;           /* frozenset[str]: allowed element names */
    PyObject *attributes;     /* Mapping[str, frozenset[str]]: per-tag allowed attribute names, "*" wildcards */
    PyObject *wildcard_attrs; /* attributes.get("*"), borrowed, or NULL */
    PyObject *url_schemes;    /* frozenset[str]: allowed URL schemes, lowercase */
    PyObject *star;           /* the interned "*" string, for the any-name wildcard */
    PyObject *add_link_rel;   /* str to set as an <a> rel, or None */
    PyObject *attribute_predicate;
    PyObject *attribute_filter; /* callable (tag, name, value) -> str | None, or None */
    PyObject *set_attributes;   /* dict[str, dict[str, str]]: per-tag attribute values to force-set on kept elements */
    PyObject *remove_with_content; /* frozenset[str]: disallowed tags whose whole subtree is dropped, not escaped */
    PyObject *css_properties;      /* frozenset[str]: CSS property names kept when scrubbing a `style` attribute */
    PyObject *attribute_prefixes;  /* frozenset[str]: allow any attribute whose name starts with one of these */
    PyObject *prefix_tuple;
    PyObject *attribute_values; /* dict[str, dict[str, frozenset[str]]]: per (tag, attr) literal value allowlist */
    PyObject *allowed_styles;   /* dict[str, dict[str, tuple[re.Pattern, ...]]]: per (tag or "*") allowed style
                                   properties, each mapped to the compiled patterns its value must match, or an empty
                                   dict when no per-property value allowlist is in force */
    PyObject *re_search; /* the interned "search" method name, for calling re.Pattern.search from the style scrubber */
    PyObject *media_hosts;    /* frozenset[str]: allowed hosts for an embedded-media (audio/video/source/track) src */
    PyObject *transform_tags; /* dict[str, tuple[str, dict[str, str]]]: source tag -> (target tag, added attributes),
                                 applied before the allowlist so the renamed element is re-checked, or an empty dict */
    PyObject
        *removed; /* list to append (tag, attr_or_None) records to as the walk drops things, or NULL to not report */
    int allow_relative;
    int allow_fragments;
    int on_disallowed;
    int strip_comments;
    int strip_templates;     /* SAFE_FOR_TEMPLATES: collapse {{ }}, ${ }, <% %> runs so kept text/attrs stay
                                template-safe */
    int isolate_named_props; /* SANITIZE_NAMED_PROPS: prefix kept id/name values with "user-content-" so they cannot
                                shadow a document/form named property (DOM clobbering) */
    PyObject *custom_element_check;   /* callable(tag) -> bool: keep an unlisted HTML custom element, or None (off) */
    PyObject *custom_attribute_check; /* callable(tag, name) -> bool: keep an unlisted attr on a kept custom element,
                                         or None (only allowlisted attrs survive) */
    int allow_customized_builtins;    /* allowCustomizedBuiltInElements: keep an `is` attribute whose value passes
                                         custom_element_check, so a customized built-in survives */
    int allow_html;   /* USE_PROFILES.html: keep HTML-namespace elements (off drops the whole HTML namespace) */
    int allow_svg;    /* USE_PROFILES.svg: keep SVG-namespace elements */
    int allow_mathml; /* USE_PROFILES.mathMl: keep MathML-namespace elements */
    int xml;        /* the output is serialized as XML, which round-trips through parse_xml, so the HTML parse-stability
                       balancer (an HTML-serialization concern) does not run */
    int from_parse; /* the input is fresh parser output (the str entrypoint): unless the parse flagged a reparse
                       hazard, it re-parses to itself, so only this walk's own edits can unsettle it and
                       settle_hoisted checks those inline. A node entrypoint may hand in a hand-built or
                       post-parse-mutated tree with no such guarantee, so it is always balanced. */
    int balance_edited;  /* settle_hoisted or balance_subtree changed the tree beyond the unwrap that called it */
    int omitted_wrapper; /* the balancer wrapped a run in an implied element the policy omits: unwrap_omitted_implied
                            removes it once balancing is done */
    int bleach_raw_values;
    int bleach_url_policy;
    int bleach_raw_urls;
    bleach_origin *bleach_origins;
    Py_ssize_t bleach_origin_count;
    th_node_map integration_points; /* annotation-xml parent -> 1 (not an integration point) or 2 (is one) */
    th_node *root;
    struct th_clone_seen *clone_seen;
    uint64_t clone_credit;
    int clone_output_funded;
    safe_attr *safe_attrs;
    size_t safe_attr_count;
    size_t safe_attr_capacity;
    int static_attributes;
    int replayable_attributes;
    removed_attr *removed_seen;
    size_t removed_seen_count;
    size_t removed_seen_capacity;
    /* An XML tree written as XML under a policy that turns a namespace off resolves each element's namespace from the
       declarations in scope: ns_decls holds those on the elements the walk is inside, outermost first, and
       ns_innermost maps an attribute atom to the innermost declaration of that name, or -1. */
    int ns_scope;
    ns_decl *ns_decls;
    Py_ssize_t ns_decl_count;
    Py_ssize_t ns_decl_capacity;
    Py_ssize_t *ns_innermost;
    Py_ssize_t ns_innermost_len;
    char *ns_name; /* scratch for the "xmlns:P" an element's prefix is declared by */
    Py_ssize_t ns_name_capacity;
} sanitizer;

static PyObject *bleach_predicate(PyObject *bound, PyObject *args);
static int bleach_url_allowed(sanitizer *s, th_node *element, th_node_attr *attr, const char *name,
                              Py_ssize_t name_len);
static int bleach_normalized_allowed(sanitizer *s, const Py_UCS4 *value, Py_ssize_t len);

/* Append one dropped item to the audit list when reporting is on: (tag, None) for a removed or escaped element, (tag,
   attribute_name) for a stripped attribute. A no-op when s->removed is NULL, the common non-reporting path. Returns 0,
   or -1 on error. */
static int record_removed(sanitizer *s, PyObject *tag, const char *attr, Py_ssize_t attr_len) {
    if (s->removed == NULL) {
        return 0;
    }
    PyObject *name = attr == NULL ? Py_NewRef(Py_None) : PyUnicode_FromStringAndSize(attr, attr_len);
    if (name == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *record = PyTuple_Pack(2, tag, name);
    Py_DECREF(name);
    if (record == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int status = PyList_Append(s->removed, record);
    Py_DECREF(record);
    return status;
}

static removed_attr removed_key(const th_node *element, const th_node_attr *attr) {
    return (removed_attr){.value = attr->value, .name_atom = attr->name_atom, .origin = th_node_values_seq(element)};
}

static size_t removed_slot(removed_attr key, size_t capacity) {
    return (size_t)th_key_mix((uint64_t)(uintptr_t)key.value ^ ((uint64_t)key.origin << 32) ^ key.name_atom) &
           (capacity - 1);
}

static int removed_seen_add(sanitizer *s, removed_attr key) {
    if (s->removed_seen_count * 2 >= s->removed_seen_capacity) {
        size_t capacity = s->removed_seen_capacity == 0 ? 32 : s->removed_seen_capacity * 2;
        removed_attr *entries = PyMem_Calloc(capacity, sizeof(*entries));
        if (entries == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();  /* GCOVR_EXCL_LINE */
            return -1;         /* GCOVR_EXCL_LINE */
        }
        for (size_t index = 0; index < s->removed_seen_capacity; index++) {
            removed_attr entry = s->removed_seen[index];
            if (!entry.used) {
                continue;
            }
            size_t slot = removed_slot(entry, capacity);
            while (entries[slot].used) {
                slot = (slot + 1) & (capacity - 1);
            }
            entries[slot] = entry;
        }
        PyMem_Free(s->removed_seen);
        s->removed_seen = entries;
        s->removed_seen_capacity = capacity;
    }
    size_t slot = removed_slot(key, s->removed_seen_capacity);
    while (s->removed_seen[slot].used) {
        removed_attr entry = s->removed_seen[slot];
        int same = entry.value == key.value;
        same &= entry.name_atom == key.name_atom;
        same &= entry.origin == key.origin;
        if (same) {
            return 0;
        }
        slot = (slot + 1) & (s->removed_seen_capacity - 1);
    }
    key.used = 1;
    s->removed_seen[slot] = key;
    s->removed_seen_count++;
    return 1;
}

static int record_removed_attr(sanitizer *s, PyObject *tag, removed_attr key, const char *name, Py_ssize_t name_len) {
    if (s->removed == NULL) {
        return 0;
    }
    int first = removed_seen_add(s, key);
    if (first < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;   /* GCOVR_EXCL_LINE */
    }
    return first ? record_removed(s, tag, name, name_len) : 0;
}

/* Elements removed regardless of the allowlist: scripting, plugin, and raw-text containers. (frame and frameset need
   no entry: the parser drops them outside a frameset document, so a fragment can never contain one to neutralize.) */
static int is_unsafe_tag(uint16_t atom) {
    switch (atom) {
    case TH_TAG_SCRIPT:
    case TH_TAG_STYLE:
    case TH_TAG_IFRAME:
    case TH_TAG_EMBED:
    case TH_TAG_OBJECT:
    case TH_TAG_NOSCRIPT:
    case TH_TAG_NOEMBED:
    case TH_TAG_NOFRAMES:
    case TH_TAG_BASE:
    case TH_TAG_BASEFONT:
    case TH_TAG_TITLE:
    case TH_TAG_PLAINTEXT:
    case TH_TAG_XMP:
    case TH_TAG_TEMPLATE:
        return 1;
    default:
        return 0;
    }
}

static int node_name_is(const th_node *node, const char *lower) {
    Py_ssize_t index = 0;
    for (; index < node->text_len && lower[index] != '\0'; index++) {
        if (lower_ascii(node->text[index]) != (Py_UCS4)(unsigned char)lower[index]) {
            return 0;
        }
    }
    return index == node->text_len && lower[index] == '\0';
}

/* A parse_xml name keeps its source case and has no atom, while the HTML parser reading the output lowercases it. */
static uint16_t reparsed_name_atom(const th_node *element) {
    char lower[16];
    if (element->text_len > (Py_ssize_t)sizeof(lower)) {
        return TH_TAG_UNKNOWN; /* every tag name the safety checks know is shorter than the buffer */
    }
    for (Py_ssize_t index = 0; index < element->text_len; index++) {
        if (element->text[index] >= 0x80) {
            return TH_TAG_UNKNOWN;
        }
        lower[index] = (char)lower_ascii(element->text[index]);
    }
    return th_tag_lookup(lower, element->text_len);
}

/* Split from reparsed_name_atom so the known-atom case, nearly every element, inlines into the per-element callers. */
static inline uint16_t reparsed_atom(const th_node *element) {
    return element->atom != TH_TAG_UNKNOWN ? element->atom : reparsed_name_atom(element);
}

/* sanitize_element and the steps the walks inline from it run once per element in both walks. Called from two walks,
   GCC keeps them out of line, which measured slower for each walk, so they are forced inline; a debug build keeps one
   copy, which the coverage gates need. */
#if defined(_MSC_VER)
#define TH_WALK_INLINE __forceinline
#elif defined(__OPTIMIZE__)
#define TH_WALK_INLINE inline __attribute__((always_inline))
#else
#define TH_WALK_INLINE
#endif

/* The 32-attribute path keeps its trail and buffer out of the frame every element's attribute walk runs in. */
#if defined(_MSC_VER)
#define TH_WALK_OUTLINE __declspec(noinline)
#else
#define TH_WALK_OUTLINE __attribute__((noinline))
#endif

/* The rarer balancing steps run out of line, so the walk's loop keeps its registers for the policy work every element
   pays for. */
#if defined(_MSC_VER)
#define TH_NOINLINE __declspec(noinline)
#elif defined(__GNUC__) || defined(__clang__)
#define TH_NOINLINE __attribute__((noinline))
#else
#define TH_NOINLINE
#endif

/* SVG animation elements can rewrite any attribute of their target, href included. A parse_xml name counts as the HTML
   reparse reads it, lowercased and in SVG under any `svg` ancestor. */
static TH_WALK_INLINE int is_unsafe_svg_animation(const th_node *element) {
    static const char *const names[] = {"animate", "animatecolor", "animatemotion", "animatetransform", "set"};
    int animation = 0;
    for (size_t index = 0; index < sizeof(names) / sizeof(names[0]) && !animation; index++) {
        animation = node_name_is(element, names[index]);
    }
    if (!animation || element->ns == TH_NS_SVG) {
        return animation;
    }
    for (const th_node *ancestor = element->parent; ancestor != NULL; ancestor = ancestor->parent) {
        if (ancestor->type == TH_NODE_ELEMENT && node_name_is(ancestor, "svg")) {
            return 1;
        }
    }
    return 0;
}

/* The HTML parser lowercases parse_xml names on reparse; the length check comes first since most names fail it. */
static inline int attr_name_is(const char *name, Py_ssize_t len, const char *lower) {
    if ((size_t)len != strlen(lower)) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (lower_ascii((unsigned char)name[index]) != (unsigned char)lower[index]) {
            return 0;
        }
    }
    return 1;
}

static Py_ssize_t find_attr(sanitizer *s, const th_node *element, const char *lower) {
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        Py_ssize_t len = 0;
        const char *name = th_attr_name(s->tree, element->attrs[index].name_atom, &len);
        if (attr_name_is(name, len, lower)) {
            return index;
        }
    }
    return -1;
}

/* The HTML parser keeps the first of two attribute names that fold together, so a parse_xml `REL="opener"` would win
   over a `rel` the sanitizer writes after it. */
static void drop_case_variants(sanitizer *s, th_node *element, const char *lower) {
    Py_ssize_t index;
    while ((index = find_attr(s, element, lower)) >= 0) {
        Py_ssize_t len = 0;
        const char *name = th_attr_name(s->tree, element->attrs[index].name_atom, &len);
        if (memcmp(name, lower, (size_t)len) == 0) {
            return;
        }
        th_node_attr_del(s->tree, element, name, len);
    }
}

/* A parse_xml name that misses a policy key retries ignoring ASCII case, since the HTML reparse folds names. */
static PyObject *policy_entry(sanitizer *s, PyObject *mapping, PyObject *name) {
    PyObject *entry = PyDict_GetItemWithError(mapping, name);
    if (entry != NULL || !th_tree_is_xml(s->tree)) {
        return entry;
    }
    Py_ssize_t name_len = PyUnicode_GET_LENGTH(name);
    PyObject *key;
    Py_ssize_t pos = 0;
    while (PyDict_Next(mapping, &pos, &key, &entry)) {
        if (PyUnicode_GET_LENGTH(key) != name_len) {
            continue;
        }
        Py_ssize_t index = 0;
        while (index < name_len &&
               lower_ascii(PyUnicode_READ_CHAR(key, index)) == lower_ascii(PyUnicode_READ_CHAR(name, index))) {
            index++;
        }
        if (index == name_len) {
            return entry;
        }
    }
    return NULL;
}

/* The XML serializer drops each code point XML 1.0 cannot hold, which joins its two neighbors into a string no check
   read. The tree serializes either way whatever the policy's mode, so a check that reads a value also judges this
   view of it, and a value survives only when its HTML and XML forms both pass. */
static int has_xml_invalid(const Py_UCS4 *value, Py_ssize_t len) {
    for (Py_ssize_t index = 0; index < len; index++) {
        if (xml_char_invalid(value[index])) {
            return 1;
        }
    }
    return 0;
}

/* A new buffer holding `value` as the XML serializer writes it, its length in *view_len, or NULL on error. */
static Py_UCS4 *xml_view(const Py_UCS4 *value, Py_ssize_t len, Py_ssize_t *view_len) {
    Py_UCS4 *view = PyMem_Malloc((size_t)(len + 1) * sizeof(Py_UCS4));
    if (view == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t kept = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (!xml_char_invalid(value[index])) {
            view[kept++] = value[index];
        }
    }
    *view_len = kept;
    return view;
}

/* `text` as the XML serializer writes it (a new reference to `text` when nothing drops), or NULL on error. */
static PyObject *xml_view_str(PyObject *text) {
    int kind = PyUnicode_KIND(text);
    const void *data = PyUnicode_DATA(text);
    Py_ssize_t len = PyUnicode_GET_LENGTH(text);
    Py_ssize_t first = 0;
    while (first < len && !xml_char_invalid(PyUnicode_READ(kind, data, first))) {
        first++;
    }
    if (first == len) {
        return Py_NewRef(text);
    }
    Py_UCS4 *view = PyMem_Malloc((size_t)len * sizeof(Py_UCS4));
    if (view == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t kept = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 character = PyUnicode_READ(kind, data, index);
        if (!xml_char_invalid(character)) {
            view[kept++] = character;
        }
    }
    PyObject *result = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, view, kept);
    PyMem_Free(view);
    return result;
}

static uint8_t namespace_of_uri(const Py_UCS4 *value, Py_ssize_t len) {
    static const char svg[] = "http://www.w3.org/2000/svg";
    static const char mathml[] = "http://www.w3.org/1998/Math/MathML";
    const char *uri = len == (Py_ssize_t)(sizeof(svg) - 1)      ? svg
                      : len == (Py_ssize_t)(sizeof(mathml) - 1) ? mathml
                                                                : NULL;
    if (uri == NULL) {
        return TH_NS_HTML;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (value[index] != (Py_UCS4)(unsigned char)uri[index]) {
            return TH_NS_HTML;
        }
    }
    return uri == svg ? TH_NS_SVG : TH_NS_MATHML;
}

/* Enter an element: its declarations shadow those of the same names until ns_scope_leave drops them. Any other name
   that starts with xmlns rides along, since only xmlns and xmlns:P are ever looked up. */
static int ns_scope_enter(sanitizer *s, const th_node *element) {
    for (Py_ssize_t index = 0; !element->html_attrs && index < element->attr_count; index++) {
        TH_WORK_STEP();
        const th_node_attr *attr = &element->attrs[index];
        Py_ssize_t len;
        const char *name = th_attr_name(s->tree, attr->name_atom, &len);
        if (len < 5 || memcmp(name, "xmlns", 5) != 0) {
            continue;
        }
        if ((Py_ssize_t)attr->name_atom >= s->ns_innermost_len) {
            Py_ssize_t grown = 2 * (Py_ssize_t)attr->name_atom + 16;
            Py_ssize_t *innermost = PyMem_Realloc(s->ns_innermost, (size_t)grown * sizeof(*innermost));
            if (innermost == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                PyErr_NoMemory();    /* GCOVR_EXCL_LINE: allocation-failure path */
                return -1;           /* GCOVR_EXCL_LINE */
            }
            for (Py_ssize_t slot = s->ns_innermost_len; slot < grown; slot++) {
                innermost[slot] = -1;
            }
            s->ns_innermost = innermost;
            s->ns_innermost_len = grown;
        }
        if (s->ns_decl_count == s->ns_decl_capacity) {
            Py_ssize_t grown = 2 * s->ns_decl_capacity + 16;
            ns_decl *decls = PyMem_Realloc(s->ns_decls, (size_t)grown * sizeof(*decls));
            if (decls == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
                return -1;        /* GCOVR_EXCL_LINE */
            }
            s->ns_decls = decls;
            s->ns_decl_capacity = grown;
        }
        s->ns_decls[s->ns_decl_count] = (ns_decl){attr->name_atom, namespace_of_uri(attr->value, attr->value_len),
                                                  s->ns_innermost[attr->name_atom]};
        s->ns_innermost[attr->name_atom] = s->ns_decl_count++;
    }
    return 0;
}

/* Leave the elements entered since the scope held `mark` declarations. */
static void ns_scope_leave(sanitizer *s, Py_ssize_t mark) {
    while (s->ns_decl_count > mark) {
        const ns_decl *decl = &s->ns_decls[--s->ns_decl_count];
        s->ns_innermost[decl->atom] = decl->shadowed;
    }
}

/* Enter the root and the ancestors above it, outermost first. */
static int ns_scope_enter_root(sanitizer *s, const th_node *root) {
    Py_ssize_t depth = 0;
    for (const th_node *node = root; node != NULL; node = node->parent) {
        depth++;
    }
    const th_node **chain = PyMem_Malloc((size_t)depth * sizeof(*chain));
    if (chain == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t index = depth;
    for (const th_node *node = root; node != NULL; node = node->parent) {
        chain[--index] = node;
    }
    for (; index < depth; index++) {
        if (chain[index]->type == TH_NODE_ELEMENT && ns_scope_enter(s, chain[index]) < 0) { /* GCOVR_EXCL_BR_LINE */
            PyMem_Free(chain); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;         /* GCOVR_EXCL_LINE */
        }
    }
    PyMem_Free(chain);
    return 0;
}

/* The namespace that binds the prefix of `name` (its first `prefix_len` bytes, or the default namespace when 0) on
   `element`, whose own declarations are read as they stand and its ancestors' as the walk left them. Writes TH_NS_SVG,
   TH_NS_MATHML, or TH_NS_HTML for any other or no namespace to *ns. Returns 0, or -1 on error. */
static int ns_scope_resolve(sanitizer *s, const th_node *element, const char *name, Py_ssize_t prefix_len,
                            uint8_t *ns) {
    Py_ssize_t len = prefix_len == 0 ? 5 : prefix_len + 6;
    if (len > s->ns_name_capacity) {
        char *grown = PyMem_Realloc(s->ns_name, (size_t)len);
        if (grown == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        s->ns_name = grown;
        s->ns_name_capacity = len;
    }
    memcpy(s->ns_name, "xmlns:", (size_t)(len - prefix_len));
    memcpy(s->ns_name + len - prefix_len, name, (size_t)prefix_len);
    for (Py_ssize_t index = 0; !element->html_attrs && index < element->attr_count; index++) {
        TH_WORK_STEP();
        const th_node_attr *attr = &element->attrs[index];
        Py_ssize_t attr_len;
        const char *attr_name = th_attr_name(s->tree, attr->name_atom, &attr_len);
        if (attr_len == len && memcmp(attr_name, s->ns_name, (size_t)len) == 0) {
            *ns = namespace_of_uri(attr->value, attr->value_len);
            return 0;
        }
    }
    uint32_t atom = th_attr_lookup(s->tree, s->ns_name, len);
    Py_ssize_t innermost = atom < (uint32_t)s->ns_innermost_len ? s->ns_innermost[atom] : -1;
    *ns = innermost < 0 ? TH_NS_HTML : s->ns_decls[innermost].ns;
    return 0;
}

static int is_url_attr(const char *name, Py_ssize_t len) {
    switch (len) {
    case 3:
        return attr_name_is(name, len, "src");
    case 4:
        return attr_name_is(name, len, "href") || attr_name_is(name, len, "cite") || attr_name_is(name, len, "data") ||
               attr_name_is(name, len, "ping");
    case 6:
        return attr_name_is(name, len, "action") || attr_name_is(name, len, "poster");
    case 8:
        return attr_name_is(name, len, "longdesc");
    case 10:
        return attr_name_is(name, len, "formaction") || attr_name_is(name, len, "background") ||
               attr_name_is(name, len, "xlink:href");
    default:
        return 0;
    }
}

/* An XML parser reads P:href as XLink's href whenever P is bound to the XLink namespace, and dropping a shadowing
   declaration, or the disallowed element that holds one, can bind P that way after this check. So every prefix gets
   the checks an href gets, as an unprefixed href gets them on any element. The xmlns prefix declares a namespace. */
static int is_prefixed_href(const char *name, Py_ssize_t len) {
    return len > 5 && attr_name_is(name + len - 5, 5, ":href") && !attr_name_is(name, len, "xlink:href") &&
           !attr_name_is(name, len, "xmlns:href");
}

/* Bytes to ignore when reading a URL scheme: the control characters and whitespace browsers strip, plus the
   zero-width and soft-hyphen format characters that obfuscate a scheme, so java&zwsp;script: is still caught. */
static int is_url_ignorable(Py_UCS4 c) {
    switch (c) {
    case 0x00AD: /* soft hyphen */
    case 0x200B: /* zero-width space */
    case 0x200C: /* zero-width non-joiner */
    case 0x200D: /* zero-width joiner */
    case 0x2060: /* word joiner */
    case 0xFEFF: /* zero-width no-break space / BOM */
        return 1;
    default:
        return c <= 0x20 || c == 0x7F;
    }
}

/* javascript: runs script in the page, so the safety baseline refuses it whatever the policy's url_schemes lists. */
static int is_script_scheme(const char *scheme, size_t len) {
    return len == 10 && memcmp(scheme, "javascript", 10) == 0;
}

static int authority_allowed(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t len) {
    for (int slash = 0; slash < 2; slash++) {
        while (start < len && is_url_ignorable(value[start])) {
            start++;
        }
        if (start == len || value[start] != '/') {
            return 1;
        }
        start++;
    }
    return th_url_authority_end(value, start, len) >= 0;
}

/* Whether the scheme the scheme characters in value[from,colon) spell is allowlisted, skipping every other code point.
   Returns 1, 0, or -1 on error. */
static int scheme_listed(sanitizer *s, const Py_UCS4 *value, Py_ssize_t from, Py_ssize_t colon) {
    Py_ssize_t size = 0;
    for (Py_ssize_t index = from; index < colon; index++) {
        size += th_scheme_char(value[index]);
    }
    PyObject *name = PyUnicode_New(size, 127);
    if (name == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_UCS1 *out = PyUnicode_1BYTE_DATA(name);
    for (Py_ssize_t index = from; index < colon; index++) {
        if (th_scheme_char(value[index])) {
            *out++ = (Py_UCS1)(value[index] | 0x20); /* lowercases a letter, identity on a digit or +-. */
        }
    }
    int allowed = is_script_scheme((const char *)PyUnicode_1BYTE_DATA(name), (size_t)size)
                      ? 0
                      : PySet_Contains(s->url_schemes, name);
    Py_DECREF(name);
    return allowed;
}

/* Defense in depth for a value the URL parser reads as relative: dropping the control, format, and non-ASCII code
   points must not spell a scheme the policy refuses (java&zwsp;script:), the normalization DOMPurify and bleach apply
   before their scheme match. Returns 1, 0, or -1 on error. */
static int hidden_scheme_allowed(sanitizer *s, const Py_UCS4 *value, Py_ssize_t len) {
    int started = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 codepoint = value[index];
        if (is_url_ignorable(codepoint) || codepoint >= 0x80) {
            continue;
        }
        if (codepoint == ':' && started) {
            return scheme_listed(s, value, 0, index); /* keep a relative value only if it de-obfuscates to one listed */
        }
        if (started ? !th_scheme_char(codepoint) : !th_scheme_start(codepoint)) {
            return 1;
        }
        started = 1;
    }
    return 1;
}

/* The scheme as the WHATWG URL parser reads it decides, so a value a browser resolves as relative is held to
   allow_relative even when dropping a code point from it would spell an allowed scheme (ftp&nbsp;://). */
static int scheme_allowed(sanitizer *s, const Py_UCS4 *value, Py_ssize_t len) {
    Py_ssize_t start = 0;
    while (start < len && value[start] <= 0x20) {
        start++;
    }
    Py_ssize_t colon = th_url_scheme_colon(value, start, len);
    if (colon >= 0) {
        int allowed = scheme_listed(s, value, start, colon);
        return allowed > 0 ? authority_allowed(value, colon + 1, len) : allowed;
    }
    if (start < len && value[start] == '#') {
        return s->allow_fragments || s->allow_relative;
    }
    return s->allow_relative && authority_allowed(value, start, len) ? hidden_scheme_allowed(s, value, len) : 0;
}

/* A browser may round a negative density to zero. Never let a descriptor exempt its URL from the policy. */
static int srcset_allowed(sanitizer *s, const Py_UCS4 *value, Py_ssize_t len) {
    Py_ssize_t pos = 0;
    while (pos < len) {
        while (pos < len && (value[pos] == ',' || is_space(value[pos]))) {
            pos++; /* skip separators before the candidate URL */
        }
        if (pos == len) {
            break;
        }
        Py_ssize_t start = pos;
        while (pos < len && !is_space(value[pos])) {
            pos++;
        }
        Py_ssize_t end = pos;
        while (value[end - 1] == ',') {
            end--;
        }
        if (end == pos) {
            (void)srcset_descriptors_valid(value, len, &pos);
        }
        int ok = scheme_allowed(s, value + start, end - start);
        if (ok < 0) {  /* GCOVR_EXCL_BR_LINE: scheme_allowed only fails on allocation failure */
            return -1; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (!ok) {
            return 0;
        }
    }
    return 1;
}

static int is_srcset_attr(const char *name, Py_ssize_t len) {
    return attr_name_is(name, len, "srcset") || attr_name_is(name, len, "imagesrcset");
}

static Py_ssize_t skip_space(const Py_UCS4 *value, Py_ssize_t pos, Py_ssize_t len) {
    while (pos < len && is_space(value[pos])) {
        pos++;
    }
    return pos;
}

/* A <meta http-equiv=refresh> navigates to the URL inside its content attribute, so that URL gets the same scheme
   check as an href. The span follows the HTML "shared declarative refresh steps"; returns 0 when content names no URL,
   which refreshes the current document. */
static int refresh_url(const Py_UCS4 *value, Py_ssize_t len, Py_ssize_t *start, Py_ssize_t *end) {
    Py_ssize_t pos = skip_space(value, 0, len);
    Py_ssize_t digits = pos;
    while (pos < len && is_ascii_digit(value[pos])) {
        pos++;
    }
    if (pos == digits && (pos == len || value[pos] != '.')) {
        return 0;
    }
    while (pos < len && (is_ascii_digit(value[pos]) || value[pos] == '.')) {
        pos++;
    }
    if (pos < len) {
        if (value[pos] != ';' && value[pos] != ',' && !is_space(value[pos])) {
            return 0;
        }
        pos = skip_space(value, pos, len);
        if (pos < len && (value[pos] == ';' || value[pos] == ',')) {
            pos++;
        }
        pos = skip_space(value, pos, len);
    }
    *start = pos;
    *end = len;
    if (pos < len && lower_ascii(value[pos]) == 'u') {
        /* anything short of "url" then "=" is itself the URL, read from the "u" */
        if (pos + 2 >= len || lower_ascii(value[pos + 1]) != 'r' || lower_ascii(value[pos + 2]) != 'l') {
            return 1;
        }
        pos = skip_space(value, pos + 3, len);
        if (pos == len || value[pos] != '=') {
            return 1;
        }
        pos = skip_space(value, pos + 1, len);
        *start = pos;
    }
    if (pos < len && (value[pos] == '"' || value[pos] == '\'')) {
        Py_UCS4 quote = value[pos];
        *start = ++pos;
        while (pos < len && value[pos] != quote) {
            pos++;
        }
        *end = pos;
    }
    return *start < *end;
}

static int attribute_name_kept(sanitizer *s, PyObject *tag, const th_node_attr *attr, const char *name,
                               Py_ssize_t name_len, int custom);

/* Whether the element is a refresh meta: its first http-equiv that the name rules keep is the one the reparse reads, so
   a case variant they drop does not decide. Returns 1, 0, or -1 on error. */
static int is_refresh_meta(sanitizer *s, th_node *element, PyObject *tag, int custom) {
    if (reparsed_atom(element) != TH_TAG_META) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        const th_node_attr *equiv = &element->attrs[index];
        Py_ssize_t name_len = 0;
        const char *name = th_attr_name(s->tree, equiv->name_atom, &name_len);
        if (!attr_name_is(name, name_len, "http-equiv")) {
            continue;
        }
        int kept = attribute_name_kept(s, tag, equiv, name, name_len, custom);
        if (kept < 0) {
            return -1;
        }
        if (!kept) {
            continue;
        }
        /* refresh in either the HTML or the XML form of the value (has_xml_invalid) */
        Py_ssize_t matched = 0;
        for (Py_ssize_t pos = 0; pos < equiv->value_len; pos++) {
            if (xml_char_invalid(equiv->value[pos])) {
                continue;
            }
            if (matched == 7 || lower_ascii(equiv->value[pos]) != (Py_UCS4) "refresh"[matched]) {
                return 0;
            }
            matched++;
        }
        return matched == 7;
    }
    return 0;
}

static int attribute_prefix_matches(PyObject *prefix, const char *name, Py_ssize_t len) {
    Py_ssize_t prefix_len = 0;
    const char *prefix_bytes = PyUnicode_AsUTF8AndSize(prefix, &prefix_len);
    if (prefix_bytes == NULL) {
        return -1;
    }
    return len >= prefix_len && memcmp(name, prefix_bytes, (size_t)prefix_len) == 0;
}

static int name_has_allowed_prefix(sanitizer *s, const char *name, Py_ssize_t len) {
    if (PyFrozenSet_CheckExact(s->attribute_prefixes)) {
        if (s->prefix_tuple == NULL) {
            s->prefix_tuple = PySequence_Tuple(s->attribute_prefixes);
            if (s->prefix_tuple == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;                 /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
        for (Py_ssize_t index = 0; index < PyTuple_GET_SIZE(s->prefix_tuple); index++) {
            int matched = attribute_prefix_matches(PyTuple_GET_ITEM(s->prefix_tuple, index), name, len);
            if (matched != 0) {
                return matched;
            }
        }
        return 0;
    }
    /* Callbacks can mutate sets; subclasses can override iteration. */
    PyObject *iterator = PyObject_GetIter(s->attribute_prefixes);
    if (iterator == NULL) { /* GCOVR_EXCL_BR_LINE: getting an iterator over a set cannot fail */
        return -1;          /* GCOVR_EXCL_LINE: error path */
    }
    int matched = 0;
    PyObject *prefix;
    while (!matched && (prefix = PyIter_Next(iterator)) != NULL) {
        matched = attribute_prefix_matches(prefix, name, len);
        Py_DECREF(prefix);
    }
    Py_DECREF(iterator);
    if (PyErr_Occurred()) {
        return -1;
    }
    return matched;
}

/* Is `name` allowed on element `tag` by the policy? A "*" inside an attribute set allows every attribute name, and an
   allowlisted name prefix allows a whole family. Returns 1 allow, 0 drop, -1 error. */
static int attr_allowed(sanitizer *s, PyObject *tag, uint32_t atom, const char *name, Py_ssize_t len) {
    PyObject *sets[2] = {PyDict_GetItem(s->attributes, tag), s->wildcard_attrs};
    if (sets[0] == NULL && sets[1] == NULL) {
        int ascii = 1;
        if (atom >= TH_ATTR__DYNAMIC_BASE) {
            for (Py_ssize_t index = 0; ascii && index < len; index++) {
                ascii = (unsigned char)name[index] < 0x80;
            }
        }
        if (ascii) {
            return PySet_GET_SIZE(s->attribute_prefixes) > 0 ? name_has_allowed_prefix(s, name, len) : 0;
        }
    }
    /* Non-ASCII names still need UTF-8 validation even without an exact-name rule. */
    PyObject *attr = PyUnicode_DecodeUTF8(name, len, "surrogatepass");
    if (attr == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int allowed = 0;
    for (int which = 0; which < 2 && allowed == 0; which++) {
        if (sets[which] != NULL) {
            /* a set member's own comparison can raise, and -1 must not read as allowed */
            allowed = PySet_Contains(sets[which], attr);
            if (allowed == 0) {
                allowed = PySet_Contains(sets[which], s->star);
            }
        }
    }
    Py_DECREF(attr);
    if (allowed == 0 && PySet_GET_SIZE(s->attribute_prefixes) > 0) {
        allowed = name_has_allowed_prefix(s, name, len);
    }
    return allowed;
}

/* Restrict a surviving (tag, attribute) to its literal value allowlist (nh3's tag_attribute_values), if the policy set
   one for it. An attribute with no per-(tag, attr) entry is unrestricted. Returns 1 keep, 0 drop, -1 error. Only
   reached when the value map is non-empty. */
static int value_allowed(sanitizer *s, PyObject *tag, const char *name, Py_ssize_t name_len, const Py_UCS4 *value,
                         Py_ssize_t value_len) {
    PyObject *per_tag = policy_entry(s, s->attribute_values, tag);
    if (per_tag == NULL) {
        if (PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: PyDict_GetItemWithError only errors on a non-hashable key */
            return -1;          /* GCOVR_EXCL_LINE: error path */
        }
        return 1; /* no value allowlist for this tag */
    }
    PyObject *attr = PyUnicode_DecodeUTF8(name, name_len, "surrogatepass");
    if (attr == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *allowed_values = policy_entry(s, per_tag, attr);
    Py_DECREF(attr);
    if (allowed_values == NULL) {
        if (PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: the key is a freshly built str, always hashable */
            return -1;          /* GCOVR_EXCL_LINE: error path */
        }
        return 1; /* this attribute is unrestricted */
    }
    PyObject *text = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, value, value_len);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *view = xml_view_str(text);
    int keep = view == NULL ? -1 : PySet_Contains(allowed_values, text); /* GCOVR_EXCL_BR_LINE: allocation failure */
    if (keep == 1 && view != text) {
        keep = PySet_Contains(allowed_values, view);
    }
    Py_XDECREF(view);
    Py_DECREF(text);
    return keep;
}

/* The embedded-media elements whose `src` a host allowlist governs. iframe/embed/object are absent because the safety
   baseline escapes them outright (is_unsafe_tag), so they never reach a kept element's attributes; these media elements
   a policy can allowlist and keep. */
static int is_media_host_tag(uint16_t atom) {
    switch (atom) {
    case TH_TAG_AUDIO:
    case TH_TAG_VIDEO:
    case TH_TAG_SOURCE:
    case TH_TAG_TRACK:
        return 1;
    default:
        return 0;
    }
}

/* A backslash reads as a slash only under a special scheme. A value without a scheme is relative to a special base, so
   it reads as one there too. */
static int backslash_slash(const Py_UCS4 *value, Py_ssize_t scheme, Py_ssize_t colon) {
    return colon < 0 || th_url_scheme_special(value, scheme, colon);
}

/* The bytes that end a URL authority (https://url.spec.whatwg.org/#authority-state). A real host never contains '\', so
   ending there narrows the host the allowlist sees and closes the `evil.example\@good.example` userinfo trick a browser
   resolves to evil.example. */
static int ends_authority(Py_UCS4 ch, const Py_UCS4 *value, Py_ssize_t scheme, Py_ssize_t colon) {
    switch (ch) {
    case '/':
    case '?':
    case '#':
        return 1;
    case '\\':
        return backslash_slash(value, scheme, colon);
    default:
        return 0;
    }
}

static int authority_slash(Py_UCS4 ch, const Py_UCS4 *value, Py_ssize_t scheme, Py_ssize_t colon);

/* Locate the authority host of a URL value. A browser opens an authority only right after the scheme (the one
   scheme_allowed judged), or at the start when there is none, past the leading C0 controls and spaces it strips. A
   "://" further on is path, query, or fragment and never supplies the host. Tabs and newlines stay in place, so one
   between the delimiters opens no authority and one inside the host never matches an allowlisted host. Sets
   *start,*end to the host span and *kind to its literal, returns 0, or returns -1 when there is no authority. */
static int url_host_span(const Py_UCS4 *value, Py_ssize_t len, Py_ssize_t *start, Py_ssize_t *end, int *kind) {
    Py_ssize_t authority = 0;
    while (authority < len && value[authority] <= 0x20) {
        authority++;
    }
    Py_ssize_t scheme = authority;
    Py_ssize_t colon = th_url_scheme_colon(value, scheme, len);
    if (colon >= 0) {
        authority = colon + 1;
    }
    if (authority + 1 >= len || !authority_slash(value[authority], value, scheme, colon) ||
        !authority_slash(value[authority + 1], value, scheme, colon)) {
        return -1;
    }
    authority += 2; /* scheme://host or protocol-relative //host/path */
    Py_ssize_t authority_end = authority;
    while (authority_end < len && !ends_authority(value[authority_end], value, scheme, colon)) {
        authority_end++; /* the authority runs to the path, query, or fragment */
    }
    th_authority parts;
    th_url_authority(value, authority, authority_end, &parts);
    *start = parts.host_start;
    *end = parts.host_end;
    *kind = parts.kind;
    return 0;
}

/* '\' opens an authority like '/' does, but only where backslash_slash says so. */
static int authority_slash(Py_UCS4 ch, const Py_UCS4 *value, Py_ssize_t scheme, Py_ssize_t colon) {
    return ch == '/' || (ch == '\\' && backslash_slash(value, scheme, colon));
}

/* Keep an embedded-media `src` only when its URL host is on the allowlist, compared case-insensitively against the
   lowercase entries. Returns 1 allow, 0 drop, -1 error. */
static int host_allowed(sanitizer *s, const Py_UCS4 *value, Py_ssize_t len) {
    Py_ssize_t host_start = 0;
    Py_ssize_t host_end = 0;
    int host_kind = TH_HOST_REGNAME;
    if (url_host_span(value, len, &host_start, &host_end, &host_kind) < 0) {
        return 0; /* a relative or opaque src has no host, so no allowlisted host can admit it */
    }
    if (host_kind == TH_HOST_IPV6) {
        return 0; /* an IPv6 literal is never a reg-name allowlist entry, so reject it rather than match its inner
                     address, keeping the pre-unification behavior that a bracketed host admits no media src */
    }
    Py_UCS4 host[256];
    Py_ssize_t host_len = host_end - host_start;
    if (host_len >= (Py_ssize_t)(sizeof(host) / sizeof(host[0]))) {
        return 0; /* longer than any real DNS host (max 253), so it cannot be on the allowlist */
    }
    for (Py_ssize_t index = 0; index < host_len; index++) {
        Py_UCS4 c = value[host_start + index];
        host[index] = lower_ascii(c);
    }
    PyObject *key = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, host, host_len);
    if (key == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int allowed = PySet_Contains(s->media_hosts, key);
    Py_DECREF(key);
    return allowed;
}

/* Return an ASCII-lowercased copy of an HTML tag or attribute name. Non-ASCII UTF-8 bytes are left intact. */
static char *html_name_lower(const char *name, Py_ssize_t len) {
    char *lowered = PyMem_Malloc((size_t)len + 1);
    if (lowered == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory();  /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;       /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        unsigned char byte = (unsigned char)name[index];
        lowered[index] = (char)(byte >= 'A' && byte <= 'Z' ? byte | 0x20 : byte);
    }
    lowered[len] = '\0';
    return lowered;
}

/* Apply the optional attribute filter, replacing the attribute's value or deleting it. Returns 1 when it wrote a new
   value, 0 when it left no late-written value, or -1 on error. */
static int run_attribute_filter(sanitizer *s, th_node *element, PyObject *tag, const char *name, Py_ssize_t name_len,
                                const Py_UCS4 *value, Py_ssize_t value_len) {
    PyObject *attr = PyUnicode_DecodeUTF8(name, name_len, "surrogatepass");
    PyObject *text = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, value, value_len);
    if (attr == NULL || text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_XDECREF(attr);               /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_XDECREF(text);               /* GCOVR_EXCL_LINE */
        return -1;                      /* GCOVR_EXCL_LINE */
    }
    PyObject *result = PyObject_CallFunctionObjArgs(s->attribute_filter, tag, attr, text, NULL);
    int status = 0;
    if (result == NULL) {
        status = -1;
    } else if (result == Py_None) {
        th_node_attr_del(s->tree, element, name, name_len);
    } else if (!PyUnicode_Check(result)) {
        PyErr_SetString(PyExc_TypeError, "an attribute filter must return str or None");
        status = -1;
    } else if (PyUnicode_Compare(result, text) != 0) {
        Py_UCS4 *points = PyUnicode_AsUCS4Copy(result);
        if (points == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(result); /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(attr);   /* GCOVR_EXCL_LINE */
            Py_DECREF(text);   /* GCOVR_EXCL_LINE */
            return -1;         /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_START: attribute storage allocation failure cannot be forced */
        status =
            th_node_attr_set(s->tree, element, name, name_len, points, PyUnicode_GET_LENGTH(result), 1) < 0 ? -1 : 1;
        /* GCOVR_EXCL_BR_STOP */
        PyMem_Free(points);
    }
    Py_XDECREF(result);
    Py_DECREF(attr);
    Py_DECREF(text);
    return status;
}

/* The ASCII-lowercased spelling of a name as a new str, or NULL with an error set. */
static PyObject *lowercase_name_str(const char *name, Py_ssize_t len) {
    char *lowered = html_name_lower(name, len);
    if (lowered == NULL) { /* GCOVR_EXCL_BR_LINE: html_name_lower fails only to allocate */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *text = PyUnicode_FromStringAndSize(lowered, len);
    PyMem_Free(lowered);
    return text;
}

static int has_ascii_upper(const char *name, Py_ssize_t len) {
    for (Py_ssize_t index = 0; index < len; index++) {
        if (name[index] >= 'A' && name[index] <= 'Z') {
            return 1;
        }
    }
    return 0;
}

/* Whether an attribute name of element has an ASCII uppercase letter, the only way it can be a case variant. */
static int element_has_upper_attr(sanitizer *s, const th_node *element) {
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        TH_WORK_STEP();
        Py_ssize_t name_len;
        const char *name = th_attr_name(s->tree, element->attrs[index].name_atom, &name_len);
        if (has_ascii_upper(name, name_len)) {
            return 1;
        }
    }
    return 0;
}

/* The lowercase spellings of the names a policy forces onto one tag, each mapped to False until its exact spelling is
   seen in the walk. NULL with an error set on failure. */
static PyObject *forced_names(PyObject *per_tag) {
    PyObject *forced = PyDict_New();
    if (forced == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *key;
    Py_ssize_t pos = 0;
    while (PyDict_Next(per_tag, &pos, &key, NULL)) {
        Py_ssize_t key_len;
        const char *key_bytes = PyUnicode_AsUTF8AndSize(key, &key_len);
        if (key_bytes == NULL) { /* GCOVR_EXCL_BR_LINE: a lone-surrogate name cannot encode, hard to force */
            Py_DECREF(forced);   /* GCOVR_EXCL_LINE: surrogate path */
            return NULL;         /* GCOVR_EXCL_LINE: surrogate path */
        }
        PyObject *lowered = lowercase_name_str(key_bytes, key_len);
        int stored = lowered != NULL && PyDict_SetItem(forced, lowered, Py_False) == 0; /* GCOVR_EXCL_BR_LINE */
        Py_XDECREF(lowered);
        if (!stored) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(forced); /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    return forced;
}

/* Drop the case variants of the names apply_set_attributes is about to write, in one walk of the element. A variant is
   dropped when no exact spelling of its name comes before it, which is what a scan for each name drops; scanning the
   element once per name is quadratic in the number of names a policy forces onto one tag. Returns 0, or -1 on error. */
static int drop_forced_case_variants(sanitizer *s, th_node *element, PyObject *per_tag) {
    if (!element_has_upper_attr(s, element)) {
        return 0;
    }
    PyObject *forced = forced_names(per_tag);
    if (forced == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t kept = 0;
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        TH_WORK_STEP();
        th_node_attr attr = element->attrs[index];
        Py_ssize_t name_len;
        const char *name = th_attr_name(s->tree, attr.name_atom, &name_len);
        PyObject *lowered = lowercase_name_str(name, name_len);
        if (lowered == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(forced); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *seen = PyDict_GetItem(forced, lowered);
        int upper = has_ascii_upper(name, name_len);
        int drop = seen == Py_False && upper;
        int exact = seen != NULL && !upper;
        if (exact && PyDict_SetItem(forced, lowered, Py_True) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_DECREF(lowered);                                      /* GCOVR_EXCL_LINE */
            Py_DECREF(forced);                                       /* GCOVR_EXCL_LINE */
            return -1;                                               /* GCOVR_EXCL_LINE */
        }
        Py_DECREF(lowered);
        if (drop) {
            continue;
        }
        if (kept != index) {
            element->attrs[kept] = attr;
        }
        kept++;
    }
    Py_DECREF(forced);
    element->attr_count = kept;
    return 0;
}

/* Force-set the policy's per-tag attribute values on a kept element, adding the attribute if absent and overwriting it
   if present (what attribute_filter cannot do, since it only sees attributes already there). HTML attribute names are
   ASCII case-insensitive, so policy-created names are canonicalized before interning. Returns 1 when any value was
   written, 0 when this tag has no values to set, or -1 on error. */
static int apply_set_attributes(sanitizer *s, th_node *element, PyObject *tag) {
    PyObject *per_tag = policy_entry(s, s->set_attributes, tag);
    if (per_tag == NULL) {
        if (PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: PyDict_GetItemWithError only errors on a non-hashable key */
            return -1;          /* GCOVR_EXCL_LINE: error path */
        }
        return 0; /* no forced attributes for this tag */
    }
    if (element->ns == TH_NS_HTML && drop_forced_case_variants(s, element, per_tag) < 0) { /* GCOVR_EXCL_BR_LINE */
        return -1;                                                                         /* GCOVR_EXCL_LINE */
    }
    PyObject *name, *value;
    Py_ssize_t pos = 0;
    int mutated = 0;
    while (PyDict_Next(per_tag, &pos, &name, &value)) {
        Py_ssize_t name_len = 0;
        const char *name_bytes = PyUnicode_AsUTF8AndSize(name, &name_len);
        if (name_bytes == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;            /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        char *canonical_name = NULL;
        const char *write_name = name_bytes;
        if (element->ns == TH_NS_HTML) {
            canonical_name = html_name_lower(name_bytes, name_len);
            if (canonical_name == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;                /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            write_name = canonical_name;
        }
        Py_UCS4 *points = PyUnicode_AsUCS4Copy(value);
        if (points == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyMem_Free(canonical_name); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                  /* GCOVR_EXCL_LINE */
        }
        int status = th_node_attr_set(s->tree, element, write_name, name_len, points, PyUnicode_GET_LENGTH(value), 1);
        PyMem_Free(canonical_name);
        PyMem_Free(points);
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;    /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        mutated = 1;
    }
    return mutated;
}

static int css_decode_escape(const Py_UCS4 *value, Py_ssize_t *pos, Py_ssize_t end, Py_UCS4 *decoded);

/* A CSS property name is ASCII letters, digits, and '-', so an ASCII lowercase key is enough to look it up. Callers
   guarantee 0 < len < 64 (a real property name), so the fixed buffer never overflows. Returns a new str, or NULL on
   allocation failure. */
static PyObject *css_property_key(const Py_UCS4 *name, Py_ssize_t len) {
    char lowered[64];
    for (Py_ssize_t index = 0; index < len; index++) {
        lowered[index] = (char)(lower_ascii(name[index]));
    }
    return PyUnicode_FromStringAndSize(lowered, len);
}

/* Legacy engines execute these properties independently of their values. Decode escapes before comparing so an
   allowlist cannot admit an obfuscated spelling. */
static int css_property_blocked(const Py_UCS4 *name, Py_ssize_t len) {
    char decoded[64];
    Py_ssize_t decoded_len = 0;
    for (Py_ssize_t pos = 0; pos < len;) {
        Py_UCS4 codepoint = name[pos];
        if (codepoint == '\\') {
            if (!css_decode_escape(name, &pos, len, &codepoint)) {
                return 1;
            }
        } else {
            pos++;
        }
        if (codepoint > 0x7F) {
            return 1;
        }
        decoded[decoded_len++] = (char)lower_ascii(codepoint);
    }
    return (decoded_len == 8 && memcmp(decoded, "behavior", 8) == 0) ||
           (decoded_len == 12 && memcmp(decoded, "-moz-binding", 12) == 0);
}

/* Is the CSS property `name[0:len]` in the name allowlist? Returns 1 allow, 0 drop, -1 error. */
static int css_property_allowed(sanitizer *s, const Py_UCS4 *name, Py_ssize_t len) {
    if (len == 0 || len >= 64 || css_property_blocked(name, len)) {
        return 0; /* empty, or longer than any real property name */
    }
    PyObject *key = css_property_key(name, len);
    if (key == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int allowed = PySet_Contains(s->css_properties, key);
    Py_DECREF(key);
    return allowed;
}

/* The per-element resolution of Policy.allowed_styles: the allowlist keyed by the element's own tag and the one keyed
   by the "*" wildcard, either borrowed or NULL when absent. A NULL styles pointer means allowed_styles imposes nothing
   on this declaration list (the `<style>` body, and any element no rule applies to), keeping that path branch-free. */
typedef struct {
    PyObject *tag_rule;  /* allowed_styles[tag], borrowed, or NULL */
    PyObject *star_rule; /* allowed_styles["*"], borrowed, or NULL */
} style_allowlist;

/* Does `value_obj` match one of the patterns `rule` lists for `prop_key`? Following sanitize-html's allowedStyles, a
   declaration survives only when its property is listed and its value matches a pattern (an unanchored `re.search`,
   like JavaScript's `RegExp.test`). Returns 1 a pattern matched, 0 the property is absent or no pattern matched, -1
   error. A NULL rule (the wildcard or tag entry not present) contributes no match. */
static int css_style_patterns_match(sanitizer *s, PyObject *rule, PyObject *prop_key, PyObject *value_obj) {
    if (rule == NULL) {
        return 0;
    }
    PyObject *patterns = PyDict_GetItemWithError(rule, prop_key);
    if (patterns == NULL) {
        return PyErr_Occurred() ? -1 : 0; /* GCOVR_EXCL_BR_LINE: the str-key lookup cannot itself error */
    }
    Py_ssize_t count = PyTuple_GET_SIZE(patterns);
    for (Py_ssize_t index = 0; index < count; index++) {
        /* gcc pins the search call's untaken exception edge to this loop-body opening; a compiled re.Pattern.search
           over a str cannot raise, so that edge is uncoverable */
        PyObject *pattern = PyTuple_GET_ITEM(patterns, index); /* GCOVR_EXCL_BR_LINE */
        PyObject *result = PyObject_CallMethodOneArg(pattern, s->re_search, value_obj);
        if (result == NULL) { /* GCOVR_EXCL_BR_LINE: only a caller-supplied broken pattern could reach here */
            return -1;        /* GCOVR_EXCL_LINE: allocation/exception-failure path */
        }
        int matched = result != Py_None;
        Py_DECREF(result);
        if (matched) {
            return 1;
        }
    }
    return 0;
}

/* Narrow a name-allowlisted declaration through Policy.allowed_styles: the property `name[start:end]` must be listed
   for the element's own tag or the "*" wildcard (their pattern lists union, so either can admit it) and its value
   `value_obj` must match one of that property's patterns. Returns 1 keep, 0 drop, -1 error. */
static int css_style_declaration_allowed(sanitizer *s, const style_allowlist *styles, const Py_UCS4 *name,
                                         Py_ssize_t name_len, PyObject *value_obj) {
    PyObject *prop_key = css_property_key(name, name_len);
    if (prop_key == NULL) { /* GCOVR_EXCL_BR_LINE: the property already passed the name allowlist, so len < 64 */
        return -1;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int matched = css_style_patterns_match(s, styles->tag_rule, prop_key, value_obj);
    if (matched == 0) {
        matched = css_style_patterns_match(s, styles->star_rule, prop_key, value_obj);
    }
    Py_DECREF(prop_key);
    return matched;
}

/* Bytes that continue a CSS identifier, so `expression`/`url` is only recognized as a function name at a token boundary
   (`background:curl(x)` is not a `url()`). */
static int is_css_ident_char(Py_UCS4 c) {
    Py_UCS4 lower = c | 0x20;
    return (lower >= 'a' && lower <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_' || c >= 0x80;
}

static int is_css_hex(Py_UCS4 codepoint) {
    Py_UCS4 lower = codepoint | 0x20;
    return (codepoint >= '0' && codepoint <= '9') || (lower >= 'a' && lower <= 'f');
}

static int is_css_newline(Py_UCS4 codepoint) {
    switch (codepoint) {
    case '\n':
    case '\r':
    case '\f':
        return 1;
    default:
        return 0;
    }
}

/* Decode one CSS escape at `*pos`, which points at its backslash. CSS consumes one to six hexadecimal digits and one
   optional whitespace terminator, or one escaped code point. Returns 1 and advances `*pos`, or 0 for a trailing
   backslash or escaped newline. */
static int css_decode_escape(const Py_UCS4 *value, Py_ssize_t *pos, Py_ssize_t end, Py_UCS4 *decoded) {
    Py_ssize_t index = *pos + 1;
    if (index >= end || is_css_newline(value[index])) {
        return 0;
    }
    if (!is_css_hex(value[index])) {
        *decoded = value[index];
        *pos = index + 1;
        return 1;
    }
    Py_UCS4 point = 0;
    int digits = 0;
    while (index < end && digits < 6 && is_css_hex(value[index])) {
        Py_UCS4 digit = value[index++] | 0x20;
        point = (point << 4) + (digit <= '9' ? digit - '0' : digit - 'a' + 10);
        digits++;
    }
    if (index < end && is_space(value[index])) {
        if (value[index] == '\r') {
            index++;
            if (index < end && value[index] == '\n') {
                index++;
            }
        } else {
            index++;
        }
    }
    *decoded = point == 0 || point > 0x10FFFF || (point >= 0xD800 && point <= 0xDFFF) ? 0xFFFD : point;
    *pos = index;
    return 1;
}

/* Skip the whitespace and CSS comments a browser ignores between a function name and its opening paren, so a comment
   spliced in as `url` then comment then `(...)` is not read as a bare identifier. */
static Py_ssize_t css_skip_ws_comments(const Py_UCS4 *value, Py_ssize_t pos, Py_ssize_t end) {
    while (pos < end) {
        if (is_space(value[pos])) {
            pos++;
        } else if (value[pos] == '/' && pos + 1 < end && value[pos + 1] == '*') {
            pos += 2;
            while (pos < end && !(value[pos] == '*' && pos + 1 < end && value[pos + 1] == '/')) {
                pos++;
            }
            pos += pos < end ? 2 : 0; /* step over the closing star-slash when the comment was terminated */
        } else {
            break;
        }
    }
    return pos;
}

/* Decode the URL inside a `url(...)` starting at `pos` (just past the paren), escapes resolved and an optional
   surrounding quote stripped so `url("javascript:...")` cannot smuggle a scheme past the check, and give it the
   URL-attribute scheme check. Returns 1 allow, 0 drop, -1 error. */
static int css_url_scheme_allowed(sanitizer *s, const Py_UCS4 *value, Py_ssize_t pos, Py_ssize_t end,
                                  int image_string) {
    pos = css_skip_ws_comments(value, pos, end);
    Py_UCS4 quote = 0;
    if (pos < end && (value[pos] == '"' || value[pos] == '\'')) {
        quote = value[pos++];
    }
    Py_UCS4 *url = PyMem_Malloc((size_t)(end - pos + 1) * sizeof(Py_UCS4)); /* an escape never decodes longer */
    if (url == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t url_len = 0;
    int result = 0;
    while (pos < end && value[pos] != ')' && (quote ? value[pos] != quote : !is_space(value[pos]))) {
        Py_UCS4 codepoint = value[pos];
        if (codepoint == '\\') {
            if (!css_decode_escape(value, &pos, end, &codepoint)) {
                goto done;
            }
        } else {
            if (!quote &&
                (codepoint == '"' || codepoint == '\'' || codepoint == '(' || codepoint < 0x20 || codepoint == 0x7F)) {
                goto done;
            }
            pos++;
        }
        url[url_len++] = codepoint;
    }
    if (quote) {
        if (pos >= end) { /* GCOVR_EXCL_BR_LINE: the declaration splitter rejects an unterminated quoted URL */
            goto done;    /* GCOVR_EXCL_LINE: rejected-declaration path */
        }
        if (value[pos] != quote) {
            goto done;
        }
        pos++;
    }
    pos = css_skip_ws_comments(value, pos, end);
    if (image_string || (pos < end && value[pos] == ')')) {
        result = scheme_allowed(s, url, url_len);
    }
done:
    PyMem_Free(url);
    return result;
}

/* Consume one identifier token, decoding escapes and classifying the exact token as url, image-set, expression, or
   none. Matching the whole token avoids treating an escaped space inside `safe\\ url(...)` as a token boundary. */
static int css_identifier_kind(const Py_UCS4 *value, Py_ssize_t *pos, Py_ssize_t end) {
    char token[17];
    Py_ssize_t length = 0;
    int overflow = 0;
    while (*pos < end && (is_css_ident_char(value[*pos]) || value[*pos] == '\\')) {
        Py_UCS4 codepoint = value[*pos];
        if (codepoint == '\\') {
            if (!css_decode_escape(value, pos, end, &codepoint)) {
                return -1;
            }
        } else {
            (*pos)++;
        }
        if (length < (Py_ssize_t)sizeof(token)) {
            token[length++] = codepoint <= 0x7F ? (char)lower_ascii(codepoint) : '\0';
        } else {
            overflow = 1;
        }
    }
    if (overflow) {
        return 0;
    }
    if (length == 3 && memcmp(token, "url", 3) == 0) {
        return 1;
    }
    if ((length == 9 && memcmp(token, "image-set", 9) == 0) ||
        (length == 17 && memcmp(token, "-webkit-image-set", 17) == 0)) {
        return 3;
    }
    return length == 10 && memcmp(token, "expression", 10) == 0 ? 2 : 0;
}

enum css_token_flag {
    CSS_TOKEN_BAD = 1,       /* a <bad-string-token>, which invalidates its declaration */
    CSS_TOKEN_OPEN = 2,      /* a string, comment, or url token the input ended inside */
    CSS_TOKEN_DROP_RULE = 4, /* tokenizers disagree about where this rule starts */
};

/* CSS Syntax "consume a string token": an unescaped newline ends the string as a <bad-string-token> and stays
   unconsumed, so a browser acts on the separators after it. */
static Py_ssize_t css_skip_string(const Py_UCS4 *value, Py_ssize_t pos, Py_ssize_t end, int *flags) {
    Py_UCS4 quote = value[pos++];
    while (pos < end) {
        Py_UCS4 codepoint = value[pos];
        if (codepoint == quote) {
            return pos + 1;
        }
        if (is_css_newline(codepoint)) {
            *flags |= CSS_TOKEN_BAD;
            return pos;
        }
        if (codepoint != '\\') {
            pos++;
        } else if (!css_decode_escape(value, &pos, end, &codepoint)) {
            if (pos + 1 == end) {
                *flags |= CSS_TOKEN_BAD; /* like a trailing backslash outside a string, it drops the declaration */
                break;
            }
            pos += value[pos + 1] == '\r' && pos + 2 < end && value[pos + 2] == '\n' ? 3 : 2; /* a line continuation */
        }
    }
    *flags |= CSS_TOKEN_OPEN;
    return end;
}

/* A url token and the remnants of a bad one both end at the first unescaped `)` and hold no comments or strings;
   css_url_scheme_allowed drops the bad forms. */
static Py_ssize_t css_skip_url(const Py_UCS4 *value, Py_ssize_t pos, Py_ssize_t end, int *flags) {
    while (pos < end) {
        if (value[pos] == ')') {
            return pos + 1;
        }
        pos += value[pos] == '\\' ? 2 : 1;
    }
    *flags |= CSS_TOKEN_OPEN;
    return end;
}

/* CSS Syntax reads `<!--` as one CDO token, so the name after one starts past its dashes: read with them, the name in
   `<!--url(` is the custom name `--url`, never a url token. True when the literal `--` at `pos` follows a `<!` the
   scanner stepped over as delimiters, the only way both reach it, unless an odd run of backslashes escapes the `<`
   into the name before it. Callers check the dashes first, so ordinary names never get here. */
static TH_NOINLINE int css_ends_cdo(const Py_UCS4 *value, Py_ssize_t pos) {
    if (pos < 2 || value[pos - 1] != '!' || value[pos - 2] != '<') {
        return 0;
    }
    Py_ssize_t run = pos - 2;
    while (run > 0 && value[run - 1] == '\\') {
        run--;
    }
    return (pos - 2 - run) % 2 == 0;
}

static Py_ssize_t css_skip_ident(const Py_UCS4 *value, Py_ssize_t pos, Py_ssize_t end, int *flags);

/* The rest of css_skip_ident for a name `value[start:pos)` followed by `(` or `+`, the only names whose token depends
   on what precedes them, kept out of line so every other name pays one compare. A sign before the name is a delimiter
   the scanner stepped over (an escaped one would have joined the name), so a browser reads a hash or at-keyword token
   that takes the whole name: neither a url token nor a unicode-range starts in it. */
static TH_NOINLINE Py_ssize_t css_skip_ident_end(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t pos, Py_ssize_t end,
                                                 int is_url, int *flags) {
    if (pos - start >= 2 && value[start] == '-' && value[start + 1] == '-' && css_ends_cdo(value, start)) {
        return css_skip_ident(value, start + 2, end, flags);
    }
    if (start > 0 && (value[start - 1] == '#' || value[start - 1] == '@')) {
        return pos;
    }
    if (value[pos] == '+') {
        if (pos == start + 1 && (value[start] | 0x20) == 'u' && pos + 1 < end &&
            (is_css_hex(value[pos + 1]) || value[pos + 1] == '?')) {
            /* CSS Syntax dropped the legacy unicode-range token, but tokenizers that keep it disagree on where it
               ends. No reading is right for every browser, so the declaration or rule holding one is dropped */
            *flags |= CSS_TOKEN_BAD | CSS_TOKEN_DROP_RULE;
            return pos + 1;
        }
        return pos;
    }
    if (!is_url) {
        return pos;
    }
    Py_ssize_t body = pos + 1;
    while (body < end && is_space(value[body])) {
        body++;
    }
    if (body < end && (value[body] == '"' || value[body] == '\'')) {
        return pos;
    }
    return css_skip_url(value, body, end, flags);
}

/* CSS Syntax "consume an ident-like token": `url(` without a quote after it starts a url token. Any other function
   leaves its `(` to the caller's nesting count. */
static Py_ssize_t css_skip_ident(const Py_UCS4 *value, Py_ssize_t pos, Py_ssize_t end, int *flags) {
    Py_ssize_t start = pos;
    char name[4];
    Py_ssize_t name_len = 0;
    while (pos < end && (is_css_ident_char(value[pos]) || value[pos] == '\\')) {
        Py_UCS4 codepoint = value[pos];
        if (codepoint != '\\') {
            pos++;
        } else if (!css_decode_escape(value, &pos, end, &codepoint)) {
            return pos + 1; /* a backslash before a newline or the end is a lone delimiter */
        }
        if (name_len < (Py_ssize_t)sizeof(name)) {
            name[name_len] = codepoint <= 0x7F ? (char)lower_ascii(codepoint) : '\0';
        }
        name_len++;
    }
    if (pos >= end || (value[pos] != '(' && value[pos] != '+')) {
        return pos;
    }
    return css_skip_ident_end(value, start, pos, end, name_len == 3 && memcmp(name, "url", 3) == 0, flags);
}

/* Skip a comment, string, identifier, or url token, the tokens whose content can hold a separator a browser ignores.
   Returns pos when none starts there. */
static Py_ssize_t css_skip_token(const Py_UCS4 *value, Py_ssize_t pos, Py_ssize_t end, int *flags) {
    Py_UCS4 codepoint = value[pos];
    if (codepoint == '/' && pos + 1 < end && value[pos + 1] == '*') {
        for (pos += 2; pos + 1 < end; pos++) {
            if (value[pos] == '*' && value[pos + 1] == '/') {
                return pos + 2;
            }
        }
        *flags |= CSS_TOKEN_OPEN;
        return end;
    }
    if (codepoint == '"' || codepoint == '\'') {
        return css_skip_string(value, pos, end, flags);
    }
    return css_skip_ident(value, pos, end, flags);
}

/* A declaration whose property name is allowlisted can still carry a dangerous value: IE's `expression(...)` runs
   script, and `url(javascript:...)` a disallowed scheme. Scan CSS tokens so inert strings, comments, and longer
   identifiers do not trigger the executable-function checks. `url_forbidden` rejects any `url()` because a selector
   prelude holding one is a declaration misread as a prelude. Returns 1 allow, 0 drop, -1 error (never
   -1 under url_forbidden, which returns before the scheme check that can fail). */
static int css_value_allowed(sanitizer *s, const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t end, int url_forbidden) {
    Py_ssize_t pos = start;
    Py_ssize_t image_depth = 0;
    int string_flags = 0; /* the splitter drops a declaration holding a bad string before this check */
    while (pos < end) {
        if (value[pos] == '/' && pos + 1 < end && value[pos + 1] == '*') {
            pos = css_skip_ws_comments(value, pos, end);
            continue;
        }
        if (value[pos] == '\'' || value[pos] == '"') {
            if (image_depth == 1) {
                if (url_forbidden) {
                    return 0;
                }
                int allowed = css_url_scheme_allowed(s, value, pos, end, 1);
                if (allowed <= 0) {
                    return allowed;
                }
            }
            pos = css_skip_string(value, pos, end, &string_flags);
            continue;
        }
        if (!is_css_ident_char(value[pos]) && value[pos] != '\\') {
            if (image_depth) {
                image_depth += (value[pos] == '(') - (value[pos] == ')');
            }
            pos++;
            continue;
        }
        if (value[pos] == '-' && pos + 1 < end && value[pos + 1] == '-' && css_ends_cdo(value, pos)) {
            pos += 2;
        }
        Py_ssize_t name = pos;
        int identifier_kind = css_identifier_kind(value, &pos, end);
        if (identifier_kind < 0) {
            return 0;
        }
        Py_ssize_t paren = css_skip_ws_comments(value, pos, end);
        if (identifier_kind == 3 && paren < end && value[paren] == '(') {
            if (image_depth) {
                return 0;
            }
            image_depth = 1;
            pos = paren + 1;
            continue;
        }
        if (identifier_kind == 2 && paren < end && value[paren] == '(') {
            return 0;
        }
        if (identifier_kind == 1 && paren < end && value[paren] == '(') {
            if (url_forbidden) {
                return 0;
            }
            int url_allowed = css_url_scheme_allowed(s, value, paren + 1, end, 0);
            if (url_allowed <= 0) {
                return url_allowed;
            }
            /* a url token's body holds no comment or string, so a comment opener in it must not hide the next token */
            pos = css_skip_ident(value, name, end, &string_flags);
        }
    }
    return 1;
}

/* The end of `value[start:end)` without its trailing whitespace. A whitespace after an odd run of backslashes stays: it
   is escaped or ends a lone backslash, and without it that backslash would escape the separator written next. */
static Py_ssize_t css_trim_end(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t end) {
    while (end > start && is_space(value[end - 1])) {
        Py_ssize_t run = end - 1;
        while (run > start && value[run - 1] == '\\') {
            run--;
        }
        if ((end - 1 - run) % 2) {
            break;
        }
        end--;
    }
    return end;
}

/* Decide whether the declaration `value[start:end)`, split at `colon` into property and value, survives the policy:
   its property name must be allowlisted and its value free of expression()/url(disallowed-scheme). When `styles` is
   non-NULL, Policy.allowed_styles narrows further -- the property must be listed and its value match a pattern -- on
   top of that baseline, never weakening it. On a keep, the declaration span from the property start through the value
   with its trailing whitespace trimmed by css_trim_end is returned in *name_start and *decl_end. Returns 1 keep, 0
   drop, -1 error. Shared by the `style` attribute and `<style>` body scrubbers so the safety rules stay identical
   across both. */
static int css_declaration_kept(sanitizer *s, const style_allowlist *styles, const Py_UCS4 *value, Py_ssize_t start,
                                Py_ssize_t end, Py_ssize_t colon, Py_ssize_t *name_start_out,
                                Py_ssize_t *decl_end_out) {
    if (colon < start) {
        return 0; /* no property:value split in this declaration, so drop it */
    }
    Py_ssize_t name_start = start;
    Py_ssize_t name_end = colon;
    while (name_start < name_end && is_space(value[name_start])) {
        name_start++;
    }
    while (name_end > name_start && is_space(value[name_end - 1])) {
        name_end--;
    }
    int allowed = css_property_allowed(s, value + name_start, name_end - name_start);
    if (allowed < 0) { /* GCOVR_EXCL_BR_LINE: css_property_allowed only fails on allocation failure */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (!allowed) {
        return 0;
    }
    int value_ok = css_value_allowed(s, value, colon + 1, end, 0);
    if (value_ok < 0) { /* GCOVR_EXCL_BR_LINE: css_value_allowed only fails on allocation failure */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (!value_ok) {
        return 0; /* an allowlisted property carrying expression()/url(disallowed-scheme) is still dropped */
    }
    Py_ssize_t decl_end = css_trim_end(value, colon + 1, end);
    if (styles != NULL) {
        Py_ssize_t value_start = colon + 1;
        while (value_start < decl_end && is_space(value[value_start])) {
            value_start++;
        }
        PyObject *value_obj =
            PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, value + value_start, decl_end - value_start);
        if (value_obj == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;           /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int narrowed = css_style_declaration_allowed(s, styles, value + name_start, name_end - name_start, value_obj);
        Py_DECREF(value_obj);
        if (narrowed < 0) { /* GCOVR_EXCL_BR_LINE: css_style_declaration_allowed only fails on allocation failure */
            return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (!narrowed) {
            return 0; /* an unlisted property, or a value no pattern admits, is dropped */
        }
    }
    *name_start_out = name_start;
    *decl_end_out = decl_end;
    return 1;
}

/* Append the declaration `value[start:end)` to `out` if it survives the policy, trimming surrounding whitespace and
   joining kept declarations with "; " (the `style` attribute's declaration-list form). Returns 0, or -1 on error. */
static int css_flush_declaration(sanitizer *s, const style_allowlist *styles, const Py_UCS4 *value, Py_ssize_t start,
                                 Py_ssize_t end, Py_ssize_t colon, Py_UCS4 *out, Py_ssize_t *out_len) {
    Py_ssize_t name_start = 0;
    Py_ssize_t decl_end = 0;
    int kept = css_declaration_kept(s, styles, value, start, end, colon, &name_start, &decl_end);
    if (kept <= 0) { /* GCOVR_EXCL_BR_LINE: the -1 half is css_declaration_kept's allocation-failure path */
        return kept;
    }
    if (*out_len > 0) {
        out[(*out_len)++] = ';';
        out[(*out_len)++] = ' ';
    }
    for (Py_ssize_t index = name_start; index < decl_end; index++) {
        out[(*out_len)++] = value[index];
    }
    return 0;
}

/* Keep only the declarations of the declaration list `value` whose property name is allowlisted, and, when `styles`
   applies, whose value matches one of that property's patterns too. Split on top-level ';' and ':' while skipping
   strings, comments, and parenthesised groups so a separator inside url()/quotes/comments is not mistaken for one.
   Writes at most 2 * len + 2 code points to `out`. Returns 0, or -1 on error. */
static int scrub_declarations(sanitizer *s, const style_allowlist *styles, const Py_UCS4 *value, Py_ssize_t len,
                              Py_UCS4 *out, Py_ssize_t *out_len_out) {
    Py_ssize_t out_len = 0;
    Py_ssize_t decl_start = 0;
    Py_ssize_t colon = -1;
    int depth = 0;
    int flags = 0;
    Py_ssize_t index = 0;
    while (index <= len) { /* the end of the value flushes the final declaration */
        if (index < len) {
            Py_ssize_t next = css_skip_token(value, index, len, &flags);
            if (next > index) {
                index = next;
                continue;
            }
            Py_UCS4 c = value[index];
            if (c == '(') {
                depth++;
            } else if (c == ')') {
                depth -= depth > 0;
            } else if (depth == 0 && c == ':' && colon < 0) {
                colon = index;
            }
            if (depth > 0 || c != ';') {
                index++;
                continue;
            }
        }
        /* a browser drops a declaration holding a bad string, so the scrubber drops its text too */
        int flushed = flags & CSS_TOKEN_BAD
                          ? 0
                          : css_flush_declaration(s, styles, value, decl_start, index, colon, out, &out_len);
        if (flushed < 0) { /* GCOVR_EXCL_BR_LINE: css_flush_declaration only fails on allocation failure */
            return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        decl_start = index + 1;
        colon = -1;
        flags = 0;
        index++;
    }
    *out_len_out = out_len;
    return 0;
}

static int scrub_css(sanitizer *s, const style_allowlist *styles, int stylesheet, const Py_UCS4 *value, Py_ssize_t len,
                     Py_UCS4 **out, Py_ssize_t *out_len);

/* Scrub a kept `style` attribute with the policy's property allowlist and, when a Policy.allowed_styles rule applies to
   `tag` (its own entry or the "*" wildcard), that rule's value patterns. Rewrites the attribute, deleting it if
   nothing survives. Returns 0 on success, -1 on error. */
static int sanitize_style(sanitizer *s, th_node *element, th_node_attr *attr, const char *name, Py_ssize_t name_len,
                          PyObject *tag) {
    style_allowlist rules = {NULL, NULL};
    const style_allowlist *styles = NULL;
    if (PyDict_GET_SIZE(s->allowed_styles) > 0) {
        rules.tag_rule = policy_entry(s, s->allowed_styles, tag);
        if (rules.tag_rule == NULL && PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: the tag lookup cannot itself error */
            return -1;                                    /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        rules.star_rule = PyDict_GetItemWithError(s->allowed_styles, s->star);
        if (rules.star_rule == NULL && PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: the "*" lookup cannot itself error */
            return -1;                                     /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (rules.tag_rule != NULL || rules.star_rule != NULL) {
            styles = &rules; /* a rule applies to this element, so its declarations are narrowed */
        }
    }
    Py_UCS4 *out = NULL;
    Py_ssize_t out_len = 0;
    if (scrub_css(s, styles, 0, attr->value, attr->value_len, &out, &out_len) < 0) { /* GCOVR_EXCL_BR_LINE */
        return -1; /* GCOVR_EXCL_LINE: scrub_css only fails on allocation failure */
    }
    if (out_len == 0) {
        th_node_attr_del(s->tree, element, name, name_len);
        PyMem_Free(out);
        return 0;
    }
    int result = th_node_attr_set(s->tree, element, name, name_len, out, out_len, 1);
    PyMem_Free(out);
    return result;
}

/* Copy the rule prelude (a selector or at-rule head) `value[start:end)` to `out`, trimmed of surrounding whitespace.
   The prelude stays verbatim because CSS selectors cannot run script and scrub_stylesheet already dropped any
   declaration-shaped prelude a pre-nesting browser would apply. A prelude holding a `bad_string` keeps its trailing
   whitespace: the newline that ended the string may be in it, and without it the quote would open a string over the
   block. */
static void css_emit_prelude(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t end, int bad_string, Py_UCS4 *out,
                             Py_ssize_t *out_len) {
    while (start < end && is_space(value[start])) {
        start++;
    }
    if (!bad_string) {
        end = css_trim_end(value, start, end);
    }
    for (Py_ssize_t index = start; index < end; index++) {
        out[(*out_len)++] = value[index];
    }
}

/* Append the declaration `value[start:end)` to `out` if it survives the policy, terminated with ';' (the stylesheet's
   block form, so `p{color:red}` re-serializes to `p{color:red;}` and re-scrubbing is a fixpoint). Returns 0, or -1 on
   error. */
static int css_emit_block_declaration(sanitizer *s, const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t end,
                                      Py_ssize_t colon, Py_UCS4 *out, Py_ssize_t *out_len) {
    Py_ssize_t name_start = 0;
    Py_ssize_t decl_end = 0;
    int kept = css_declaration_kept(s, NULL, value, start, end, colon, &name_start, &decl_end);
    if (kept <= 0) { /* GCOVR_EXCL_BR_LINE: the -1 half is css_declaration_kept's allocation-failure path */
        return kept;
    }
    for (Py_ssize_t index = name_start; index < decl_end; index++) {
        out[(*out_len)++] = value[index];
    }
    out[(*out_len)++] = ';';
    return 0;
}

/* Use the unwritten output as a stack of closing delimiters. A run pushes at most one per input character
   and the scrubber emits it only once the stack is empty. */
static void css_track_delimiter(Py_UCS4 c, Py_UCS4 *stack, Py_ssize_t *depth) {
    if (c == '(' || c == '[') {
        stack[(*depth)++] = c == '(' ? ')' : ']';
    } else if (*depth > 0) {
        if (c == '{') {
            stack[(*depth)++] = '}';
        } else if (stack[*depth - 1] == c) {
            (*depth)--;
        }
    }
}

static Py_ssize_t css_skip_block(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t len, Py_UCS4 *stack);

/* Scrub a `<style>` body: a stylesheet is a sequence of rules, each a prelude (selector or at-rule head) and a `{...}`
   block. A block's declarations are vetted like a `style` attribute -- only allowlisted, expression()/url-safe
   declarations survive -- while preludes and block nesting are kept, so `p{color:red;position:fixed}` becomes
   `p{color:red;}`. Segmentation runs a single pass whose terminator classifies each run: a `{` makes the run a prelude
   (open a block), a `;`/`}` a declaration. A prelude holding a top-level `property:value` with a url()/expression() is
   a declaration a pre-nesting browser applies, not a selector, so its whole nested rule is dropped. An at-rule
   statement (`@import ...;`, `@charset ...`) has no property:value split, so css_declaration_kept drops it, and a
   `url()`/quoted/commented `;`, `:`, `{`, or `}` is skipped so it is never mistaken for a separator. brace_depth is an
   int counter, not recursion, so a pathologically nested body cannot overflow the C stack. Writes the scrubbed body
   length to *out_len_out. Returns 0, or -1 on error. */
static int scrub_stylesheet(sanitizer *s, const Py_UCS4 *value, Py_ssize_t len, Py_UCS4 *out, Py_ssize_t *out_len_out) {
    Py_ssize_t out_len = 0;
    Py_ssize_t seg_start = 0;
    Py_ssize_t colon = -1;
    Py_ssize_t depth = 0;
    int brace_depth = 0;
    int flags = 0;
    Py_ssize_t index = 0;
    while (index < len) {
        Py_ssize_t next = css_skip_token(value, index, len, &flags);
        if (next > index) {
            index = next;
            continue;
        }
        Py_UCS4 c = value[index++];
        css_track_delimiter(c, out + out_len, &depth);
        if (depth > 0) {
            if (c == '{') {
                flags |= CSS_TOKEN_BAD | CSS_TOKEN_DROP_RULE;
            }
            continue;
        }
        if (c == '{') {
            /* CSS Nesting drops `color:expression(...){...}` as an invalid selector, but a pre-nesting browser applies
               it as a declaration. A real selector (`a:hover`, `li:nth-child(2n)`) never carries url()/expression(). */
            if ((flags & CSS_TOKEN_DROP_RULE) ||
                (colon >= 0 && css_value_allowed(s, value, colon + 1, index - 1, 1) == 0)) {
                index = css_skip_block(value, index, len, out + out_len);
            } else {
                css_emit_prelude(value, seg_start, index - 1, flags & CSS_TOKEN_BAD, out, &out_len);
                out[out_len++] = '{';
                brace_depth++;
            }
            seg_start = index;
            colon = -1;
            flags = 0;
            continue;
        }
        if (c == '}' || c == ';') {
            /* outside any block the run is a stray '}' or an at-statement, dropped with its body */
            if (brace_depth > 0 && !(flags & CSS_TOKEN_BAD)) {
                int flushed = css_emit_block_declaration(s, value, seg_start, index - 1, colon, out, &out_len);
                if (flushed < 0) { /* GCOVR_EXCL_BR_LINE: css_emit_block_declaration only fails on allocation failure */
                    return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
                }
            }
            if (c == '}' && brace_depth > 0) {
                out[out_len++] = '}';
                brace_depth--;
            }
            seg_start = index;
            colon = -1;
            flags = 0;
            continue;
        }
        if (c == ':' && colon < 0) {
            colon = index - 1;
        }
    }
    if (brace_depth > 0) { /* an unclosed block: flush its trailing declaration and balance the missing braces */
        /* a token or parenthesis left open at the end would swallow the `;` and `}` appended after it, so dropping
           that declaration keeps the output a fixpoint */
        int flushed =
            flags || depth > 0 ? 0 : css_emit_block_declaration(s, value, seg_start, len, colon, out, &out_len);
        if (flushed < 0) { /* GCOVR_EXCL_BR_LINE: css_emit_block_declaration only fails on allocation failure */
            return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        while (brace_depth-- > 0) {
            out[out_len++] = '}';
        }
    }
    *out_len_out = out_len;
    return 0;
}

/* The index just past the `}` closing the block whose `{` precedes `start`, or `len` when it is unterminated. Braces
   inside a token, parentheses or brackets do not count, matching scrub_stylesheet's own scan. */
static Py_ssize_t css_skip_block(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t len, Py_UCS4 *stack) {
    int brace_depth = 1;
    Py_ssize_t depth = 0;
    int flags = 0;
    Py_ssize_t index = start;
    while (index < len) {
        Py_ssize_t next = css_skip_token(value, index, len, &flags);
        if (next > index) {
            index = next;
            continue;
        }
        Py_UCS4 codepoint = value[index++];
        if (depth > 0 || codepoint == '(' || codepoint == '[') {
            css_track_delimiter(codepoint, stack, &depth);
        } else if (codepoint == '{') {
            brace_depth++;
        } else if (codepoint == '}' && --brace_depth == 0) {
            return index;
        }
    }
    return len;
}

/* Does `text[at:]` start a `</style` end tag, matched ASCII case-insensitively as the tokenizer does? */
static int is_style_end_tag(const Py_UCS4 *text, Py_ssize_t at, Py_ssize_t len) {
    static const char end_tag[] = "</style";
    Py_ssize_t tag_len = (Py_ssize_t)(sizeof(end_tag) - 1);
    if (len - at < tag_len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < tag_len; index++) {
        if (lower_ascii(text[at + index]) != (Py_UCS4)end_tag[index]) {
            return 0;
        }
    }
    return 1;
}

/* Write the scrubbed stylesheet into `text`. The serializer emits a raw-text body verbatim, so a `</style` left in it
   would end the element early and turn the rest into live markup; its solidus is escaped as `<\/style`, which a CSS
   string reads as the same text and which no longer closes the element. Returns 0, or -1 on error. */
static int set_style_body(sanitizer *s, th_node *text, const Py_UCS4 *css, Py_ssize_t len) {
    Py_ssize_t end_tags = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        end_tags += is_style_end_tag(css, index, len);
    }
    if (end_tags == 0) {
        return th_node_set_data(s->tree, text, css, len);
    }
    Py_UCS4 *escaped = PyMem_Malloc((size_t)(len + end_tags) * sizeof(Py_UCS4));
    if (escaped == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t written = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        escaped[written++] = css[index];
        if (is_style_end_tag(css, index, len)) {
            escaped[written++] = '\\';
        }
    }
    int status = th_node_set_data(s->tree, text, escaped, written);
    PyMem_Free(escaped);
    return status;
}

/* Scrub the stylesheet or, with `stylesheet` false, the declaration list `value` into a new buffer. Returns 0, or -1
   on error. */
static int scrub_css_into(sanitizer *s, const style_allowlist *styles, int stylesheet, const Py_UCS4 *value,
                          Py_ssize_t len, Py_UCS4 **out, Py_ssize_t *out_len) {
    *out = PyMem_Malloc((size_t)(2 * len + 16) * sizeof(Py_UCS4));
    if (*out == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    int status = stylesheet ? scrub_stylesheet(s, value, len, *out, out_len)
                            : scrub_declarations(s, styles, value, len, *out, out_len);
    if (status < 0) {     /* GCOVR_EXCL_BR_LINE: both scrubbers only fail on allocation failure */
        PyMem_Free(*out); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    return 0;
}

/* Scrub CSS into a new buffer (scrub_css_into) that is safe in both serializations (has_xml_invalid): a scrubbed result
   holding a code point XML 1.0 cannot hold is scrubbed again as the XML serializer writes it, and the second result
   replaces the first unless that left it unchanged. Returns 0, or -1 on error. */
static int scrub_css(sanitizer *s, const style_allowlist *styles, int stylesheet, const Py_UCS4 *value, Py_ssize_t len,
                     Py_UCS4 **out, Py_ssize_t *out_len) {
    if (scrub_css_into(s, styles, stylesheet, value, len, out, out_len) < 0) { /* GCOVR_EXCL_BR_LINE */
        return -1; /* GCOVR_EXCL_LINE: scrub_css_into only fails on allocation failure */
    }
    if (!has_xml_invalid(*out, *out_len)) {
        return 0;
    }
    Py_ssize_t view_len = 0;
    Py_UCS4 *view = xml_view(*out, *out_len, &view_len);
    Py_UCS4 *rescrubbed = NULL;
    Py_ssize_t rescrubbed_len = 0;
    if (view == NULL || /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        scrub_css_into(s, styles, stylesheet, view, view_len, &rescrubbed, &rescrubbed_len) <
            0) {          /* GCOVR_EXCL_BR_LINE */
        PyMem_Free(view); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(*out); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    if (rescrubbed_len != view_len || memcmp(rescrubbed, view, (size_t)view_len * sizeof(Py_UCS4)) != 0) {
        PyMem_Free(*out);
        *out = rescrubbed;
        *out_len = rescrubbed_len;
        rescrubbed = NULL;
    }
    PyMem_Free(rescrubbed);
    PyMem_Free(view);
    return 0;
}

static Py_ssize_t template_start(const Py_UCS4 *data, Py_ssize_t len);
static Py_ssize_t strip_template_markers(const Py_UCS4 *in, Py_ssize_t len, Py_UCS4 *out, Py_ssize_t start);

/* Scrub the CSS a kept `<style>` element holds. A parsed raw-text element carries its stylesheet as one text child, but
   a built tree or a transformed element can hold several text runs, elements, or comments; the serializer would emit
   those elements as markup inside the raw text. Drop every non-text child, merge the text into the first child, and
   rewrite it with the policy-safe subset. Returns 0, or -1 on error. */
static int sanitize_style_body(sanitizer *s, th_node *element) {
    for (th_node *child = element->first_child, *next; child != NULL; child = next) {
        next = child->next_sibling;
        if (child->type != TH_NODE_TEXT) {
            th_node_remove(child);
        }
    }
    th_node *text = element->first_child;
    if (text == NULL) {
        return 0; /* an empty <style></style> has no body to scrub */
    }
    Py_ssize_t len = 0;
    Py_UCS4 *body = th_node_text(s->tree, element, &len);
    if (body == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    while (text->next_sibling != NULL) {
        th_node_remove(text->next_sibling);
    }
    Py_UCS4 *out = NULL;
    Py_ssize_t out_len = 0;
    if (s->strip_templates) {
        len = strip_template_markers(body, len, body, template_start(body, len));
    }
    int status = scrub_css(s, NULL, 1, body, len, &out, &out_len);
    PyMem_Free(body);
    if (status < 0) { /* GCOVR_EXCL_BR_LINE: scrub_css only fails on allocation failure */
        return -1;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    status = set_style_body(s, text, out, out_len);
    PyMem_Free(out);
    return status;
}

/* The first index at or after `index` whose code point the XML serializer keeps (has_xml_invalid), so the two
   characters of a marker or its close pair across any code point it drops. */
static Py_ssize_t xml_kept_from(const Py_UCS4 *data, Py_ssize_t index, Py_ssize_t len) {
    while (index < len && xml_char_invalid(data[index])) {
        index++;
    }
    return index;
}

/* The scan keys on a marker's second character, rarer in text than its first: the opener is the code point before it
   that the XML serializer keeps. Openers only move forward with the second character, so the first match is the first
   marker. */
static Py_ssize_t template_start(const Py_UCS4 *data, Py_ssize_t len) {
    for (Py_ssize_t index = 1; index < len; index++) {
        Py_UCS4 second = data[index];
        if (second != '{' && second != '%') {
            continue;
        }
        Py_ssize_t first = index - 1;
        while (first > 0 && xml_char_invalid(data[first])) {
            first--;
        }
        Py_UCS4 opener = data[first];
        if (second == '{' ? opener == '{' || opener == '$' : opener == '<') {
            return first;
        }
    }
    return len;
}

/* Template engines can evaluate markers after sanitization; collapse runs through their nearest close. */
static Py_ssize_t strip_template_markers(const Py_UCS4 *in, Py_ssize_t len, Py_UCS4 *out, Py_ssize_t start) {
    memmove(out, in, (size_t)start * sizeof(Py_UCS4));
    Py_ssize_t write = start;
    Py_ssize_t read = start;
    while (read < len) {
        Py_UCS4 opener = in[read];
        if (opener != '{' && opener != '$' && opener != '<') {
            out[write++] = opener;
            read++;
            continue;
        }
        Py_ssize_t second = xml_kept_from(in, read + 1, len);
        Py_UCS4 next = second < len ? in[second] : 0;
        Py_UCS4 close_lead = '}';
        Py_UCS4 close_tail = 0; /* ${ ... } closes on the single } */
        if (opener == '{' && next == '{') {
            close_tail = '}';
        } else if (opener == '<' && next == '%') {
            close_lead = '%';
            close_tail = '>';
        } else if (opener != '$' || next != '{') {
            out[write++] = opener;
            read++;
            continue;
        }
        Py_ssize_t scan = second + 1;
        while (scan < len) {
            if (in[scan++] != close_lead) {
                continue;
            }
            if (close_tail == 0) {
                break;
            }
            Py_ssize_t tail = xml_kept_from(in, scan, len);
            if (tail < len && in[tail] == close_tail) {
                scan = tail + 1; /* {{ ... }} and <% ... %> close on the two-char delimiter */
                break;
            }
        }
        out[write++] = ' ';
        read = scan;
    }
    return write;
}

static int strip_attr_templates(sanitizer *s, th_node *element, th_node_attr *attr) {
    Py_ssize_t start = template_start(attr->value, attr->value_len);
    if (start == attr->value_len) {
        return 0;
    }
    Py_UCS4 *out = PyMem_Malloc((size_t)attr->value_len * sizeof(Py_UCS4));
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t out_len = strip_template_markers(attr->value, attr->value_len, out, start);
    Py_ssize_t name_len = 0;
    const char *name = th_attr_name(s->tree, attr->name_atom, &name_len);
    int status = th_node_attr_set(s->tree, element, name, name_len, out, out_len, 1);
    PyMem_Free(out);
    return status;
}

/* DOMPurify's SANITIZE_NAMED_PROPS. An attacker-controlled id or name whose value matches a built-in document or form
   property name shadows that property through named access -- DOM clobbering, where `<input name="attributes">` makes
   `form.attributes` resolve to the input and `<img name="body">` hides `document.body`. Prefixing every kept id/name
   value with "user-content-" moves it out of the property namespace, so no value can collide with a real property
   name; the prefix is left in place when already present, so re-sanitizing is a fixpoint. A bare id/name carries no
   value to shadow with, but is prefixed all the same so the isolation is unconditional on the two attributes.
   Returns 0, or -1 on allocation failure. */
static int prefix_named_prop(sanitizer *s, th_node *element, const th_node_attr *attr) {
    Py_ssize_t name_len = 0;
    const char *name = th_attr_name(s->tree, attr->name_atom, &name_len);
    if (!attr_name_is(name, name_len, "id") && !attr_name_is(name, name_len, "name")) {
        return 0; /* only id and name expose named-property access, so no other attribute is isolated */
    }
    static const char prefix[] = "user-content-";
    Py_ssize_t prefix_len = (Py_ssize_t)(sizeof(prefix) - 1);
    const Py_UCS4 *value = attr->value;
    Py_ssize_t len = value == NULL ? 0 : attr->value_len;
    if (len >= prefix_len) {
        int already = 1;
        for (Py_ssize_t index = 0; already && index < prefix_len; index++) {
            already = value[index] == (Py_UCS4)prefix[index];
        }
        if (already) {
            return 0; /* already isolated, so re-prefixing would double the marker and corrupt the value */
        }
    }
    Py_UCS4 *out = PyMem_Malloc((size_t)(prefix_len + len) * sizeof(Py_UCS4));
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = 0; index < prefix_len; index++) {
        out[index] = (Py_UCS4)prefix[index];
    }
    if (len > 0) { /* a bare id/name has no value to copy; the prefix alone becomes its value */
        memcpy(out + prefix_len, value, (size_t)len * sizeof(Py_UCS4));
    }
    int status = th_node_attr_set(s->tree, element, name, name_len, out, prefix_len + len, 1);
    PyMem_Free(out);
    return status;
}

/* Call one boolean policy predicate on `arg`, returning 1 keep, 0 drop, -1 when the predicate raised. */
static int predicate_true(PyObject *callable, PyObject *arg) {
    PyObject *result = PyObject_CallOneArg(callable, arg);
    if (result == NULL) {
        return -1;
    }
    int truth = PyObject_IsTrue(result);
    Py_DECREF(result);
    return truth;
}

/* Call one boolean policy predicate on two arguments, returning 1 keep, 0 drop, -1 when the predicate raised. */
static int predicate_true2(PyObject *callable, PyObject *first, PyObject *second) {
    PyObject *result = PyObject_CallFunctionObjArgs(callable, first, second, NULL);
    if (result == NULL) {
        return -1;
    }
    int truth = PyObject_IsTrue(result);
    Py_DECREF(result);
    return truth;
}

/* Call a boolean policy predicate on `args`, whose last item is an attribute value, and again with that value as the
   XML serializer writes it when that differs (has_xml_invalid). Returns 1 when both keep, 0 drop, -1 when the
   predicate raised. */
static int value_predicate_true(PyObject *callable, PyObject **args, Py_ssize_t nargs) {
    PyObject *text = args[nargs - 1];
    PyObject *view = xml_view_str(text);
    if (view == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *result = PyObject_Vectorcall(callable, args, (size_t)nargs, NULL);
    int keep = result == NULL ? -1 : PyObject_IsTrue(result);
    Py_XDECREF(result);
    if (keep == 1 && view != text) {
        args[nargs - 1] = view;
        result = PyObject_Vectorcall(callable, args, (size_t)nargs, NULL);
        keep = result == NULL ? -1 : PyObject_IsTrue(result);
        Py_XDECREF(result);
        args[nargs - 1] = text;
    }
    Py_DECREF(view);
    return keep;
}

/* The hyphenated names the HTML spec reserves from valid-custom-element-name, so a permissive custom_element_check
   cannot treat a real SVG/MathML element (annotation-xml, font-face, ...) as a custom element. `name` is the NUL-
   terminated UTF-8 the tag interns to. */
static int is_reserved_custom_name(const char *name) {
    static const char *const reserved[] = {"annotation-xml", "color-profile", "font-face",     "font-face-format",
                                           "font-face-name", "font-face-src", "font-face-uri", "missing-glyph"};
    for (size_t index = 0; index < sizeof(reserved) / sizeof(reserved[0]); index++) {
        if (attr_name_is(name, (Py_ssize_t)strlen(name), reserved[index])) {
            return 1;
        }
    }
    return 0;
}

/* DOMPurify's _isBasicCustomElement: does `name` (a parsed element's lowercased tag) meet the basic custom-element
   grammar `^[a-z][.\w]*(-[.\w]+)+$` and stay clear of the reserved names? The tokenizer starts a tag name only on an
   ASCII letter, so the leading-letter clause already holds; what remains is at least one '-', each followed by a name
   character, over the [.\w-] set. Returns 1 a basic custom element, 0 not. */
static int is_custom_element_name(const char *name, Py_ssize_t len) {
    int has_dash = 0;
    for (Py_ssize_t index = 1; index < len; index++) {
        unsigned char c = (unsigned char)name[index];
        if (c == '-') {
            if (name[index - 1] == '-' || index + 1 == len) {
                return 0; /* a '-' must be followed by a name character: no trailing or doubled dash */
            }
            has_dash = 1;
        } else if (!is_ascii_alpha(c) && !is_ascii_digit(c) && c != '_' && c != '.') {
            return 0; /* only [.\w-] continue a custom-element name */
        }
    }
    return has_dash && !is_reserved_custom_name(name);
}

/* Is `tag` a basic HTML custom element the caller's custom_element_check admits? Only consulted when a check is set;
   the tag's UTF-8 is already interned, so the name test is a byte scan. Returns 1 keep as a custom element, 0 not, -1
   when the predicate raised. */
static int custom_element_kept(sanitizer *s, PyObject *tag) {
    Py_ssize_t name_len = 0;
    const char *name = PyUnicode_AsUTF8AndSize(tag, &name_len);
    if (name == NULL) { /* GCOVR_EXCL_BR_LINE: the tag is a freshly built str, so encoding it cannot fail */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (!is_custom_element_name(name, name_len)) {
        return 0;
    }
    return predicate_true(s->custom_element_check, tag);
}

static int is_event_attribute(const char *name, Py_ssize_t name_len) {
    return name_len >= 2 && lower_ascii((unsigned char)name[0]) == 'o' && lower_ascii((unsigned char)name[1]) == 'n';
}

/* Whether the value of attribute `name` is a URL or holds them: an href-like attribute, a srcset, or the content of a
   refresh meta. Returns 1, 0, or -1 on error. */
static int url_bearing(sanitizer *s, th_node *element, PyObject *tag, int custom, const char *name,
                       Py_ssize_t name_len) {
    if (is_url_attr(name, name_len) || is_srcset_attr(name, name_len)) {
        return 1;
    }
    return attr_name_is(name, name_len, "content") ? is_refresh_meta(s, element, tag, custom) : 0;
}

/* The URL checks of one form of a URL-bearing value: the scheme of each URL a ping lists; an href-like attribute's
   scheme, through bleach's check when `bleach_attr` is set, plus a media src's host; each srcset candidate's scheme; a
   refresh meta's target scheme.
   Returns 1 keep, 0 drop, -1 on error. */
static int url_form_allowed(sanitizer *s, th_node *element, th_node_attr *bleach_attr, const char *name,
                            Py_ssize_t name_len, const Py_UCS4 *value, Py_ssize_t len) {
    if (attr_name_is(name, name_len, "ping")) {
        Py_ssize_t pos = skip_space(value, 0, len);
        if (pos == len) {
            return scheme_allowed(s, value, len); /* no URL to split: judged whole, as an empty href is */
        }
        while (pos < len) {
            Py_ssize_t start = pos;
            while (pos < len && !is_space(value[pos])) {
                pos++;
            }
            int allowed = scheme_allowed(s, value + start, pos - start);
            if (allowed != 1) {
                return allowed;
            }
            pos = skip_space(value, pos, len);
        }
        return 1;
    }
    if (is_url_attr(name, name_len)) {
        int keep = bleach_attr != NULL ? bleach_url_allowed(s, element, bleach_attr, name, name_len)
                                       : scheme_allowed(s, value, len);
        if (keep == 1 && PySet_GET_SIZE(s->media_hosts) > 0 && is_media_host_tag(reparsed_atom(element)) &&
            attr_name_is(name, name_len, "src")) {
            keep = host_allowed(s, value, len);
        }
        return keep;
    }
    if (is_srcset_attr(name, name_len)) {
        return srcset_allowed(s, value, len);
    }
    Py_ssize_t start = 0;
    Py_ssize_t end = 0;
    return refresh_url(value, len, &start, &end) ? scheme_allowed(s, value + start, end - start) : 1;
}

/* The URL checks of a URL-bearing attribute, on its value and, when that holds code points the XML serializer drops,
   on the value it writes (has_xml_invalid). Bleach's check reads the source text, so the written form gets the
   baseline's. Returns 1 keep, 0 drop, -1 on error. */
static int url_value_allowed(sanitizer *s, th_node *element, th_node_attr *attr, const char *name, Py_ssize_t name_len,
                             int bleach) {
    int keep = url_form_allowed(s, element, bleach ? attr : NULL, name, name_len, attr->value, attr->value_len);
    if (keep != 1 || !has_xml_invalid(attr->value, attr->value_len)) {
        return keep;
    }
    Py_ssize_t view_len = 0;
    Py_UCS4 *view = xml_view(attr->value, attr->value_len, &view_len);
    if (view == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    keep = url_form_allowed(s, element, NULL, name, name_len, view, view_len);
    PyMem_Free(view);
    return keep;
}

enum attribute_safety_result {
    ATTRIBUTE_SAFETY_ERROR = -1,
    ATTRIBUTE_SAFETY_REMOVED,
    ATTRIBUTE_SAFETY_KEPT,
    ATTRIBUTE_SAFETY_RESCAN,
};

/* Apply the safety rules that no policy callback can bypass. `isolate` is false before attribute_filter, which must see
   the original id/name, and true after a late write. */
static enum attribute_safety_result apply_attribute_safety_at(sanitizer *s, th_node *element, PyObject *tag, int custom,
                                                              Py_ssize_t index, int isolate) {
    th_node_attr *attr = &element->attrs[index];
    Py_ssize_t name_len = 0;
    const char *name = th_attr_name(s->tree, attr->name_atom, &name_len);
    int drop = is_event_attribute(name, name_len);
    if (!drop && s->strip_templates && strip_attr_templates(s, element, attr) < 0) { /* GCOVR_EXCL_BR_LINE */
        return ATTRIBUTE_SAFETY_ERROR;                                               /* GCOVR_EXCL_LINE */
    }
    attr = &element->attrs[index];
    if (!drop && PyDict_GET_SIZE(s->attribute_values) > 0) {
        int keep = value_allowed(s, tag, name, name_len, attr->value, attr->value_len);
        if (keep < 0) {                    /* GCOVR_EXCL_BR_LINE: value_allowed only fails on allocation failure */
            return ATTRIBUTE_SAFETY_ERROR; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        drop = !keep;
    }
    int url_disallowed = 0;
    int prefixed_href = is_prefixed_href(name, name_len);
    const char *url_name = prefixed_href ? "href" : name;
    Py_ssize_t url_len = prefixed_href ? 4 : name_len;
    int bearing = drop ? 0 : url_bearing(s, element, tag, custom, url_name, url_len);
    if (bearing < 0) {
        return ATTRIBUTE_SAFETY_ERROR;
    }
    if (bearing) {
        int bleach = s->bleach_url_policy && !isolate; /* GCOVR_EXCL_BR_LINE: migration does not rewrite attributes */
        int keep = url_value_allowed(s, element, attr, url_name, url_len, bleach);
        if (keep < 0) {                    /* GCOVR_EXCL_BR_LINE: url_value_allowed only fails on allocation failure */
            return ATTRIBUTE_SAFETY_ERROR; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        url_disallowed = !keep;
    }
    if (drop || url_disallowed) {
        /* GCOVR_EXCL_BR_START: allocation failure */
        if (record_removed_attr(s, tag, removed_key(element, attr), name, name_len) < 0) {
            return ATTRIBUTE_SAFETY_ERROR; /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
        if (url_disallowed) {
            /* A browser keeps one duplicate URL attribute; removing every occurrence prevents a later unsafe value
               from becoming the serialized one. */
            while (th_node_attr_del(s->tree, element, name, name_len)) {
            }
            return ATTRIBUTE_SAFETY_RESCAN;
        }
        th_node_attr_del(s->tree, element, name, name_len);
        return ATTRIBUTE_SAFETY_REMOVED;
    }
    if (attr_name_is(name, name_len, "style")) {
        Py_ssize_t before = element->attr_count;
        int styled = sanitize_style(s, element, attr, name, name_len, tag);
        if (styled < 0) {                  /* GCOVR_EXCL_BR_LINE: only on allocation failure */
            return ATTRIBUTE_SAFETY_ERROR; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (element->attr_count < before) {
            return ATTRIBUTE_SAFETY_REMOVED;
        }
    }
    if (isolate && s->isolate_named_props && /* GCOVR_EXCL_BR_LINE: prefix_named_prop only fails on allocation */
        prefix_named_prop(s, element, &element->attrs[index]) < 0) { /* GCOVR_EXCL_BR_LINE: only allocation fails */
        return ATTRIBUTE_SAFETY_ERROR; /* GCOVR_EXCL_LINE: allocation failure cannot be forced from a test */
    }
    return ATTRIBUTE_SAFETY_KEPT;
}

/* Re-check the values that will reach the serializer after callbacks and forced attributes have written them. */
static int apply_late_attribute_safety(sanitizer *s, th_node *element, PyObject *tag, int custom) {
    Py_ssize_t index = 0;
    while (index < element->attr_count) {
        enum attribute_safety_result result = apply_attribute_safety_at(s, element, tag, custom, index, 1);
        if (result == ATTRIBUTE_SAFETY_ERROR) { /* GCOVR_EXCL_BR_LINE: only allocation failures reach this path */
            return -1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (result == ATTRIBUTE_SAFETY_RESCAN) {
            index = 0;
        } else if (result == ATTRIBUTE_SAFETY_KEPT) {
            index++;
        }
    }
    return 0;
}

/* Do the name rules keep this attribute? An event handler never survives. An unlisted name survives on a kept custom
   element only when custom_attribute_check admits it, and an `is` on any element only when allow_customized_builtins
   is on and its value names a custom element -- both an allowlist substitute, never a bypass: the URL and style
   baseline still runs on whatever they keep. Returns 1 keep, 0 drop, -1 on error. */
static TH_WALK_INLINE int attribute_name_kept(sanitizer *s, PyObject *tag, const th_node_attr *attr, const char *name,
                                              Py_ssize_t name_len, int custom) {
    if (is_event_attribute(name, name_len)) {
        return 0;
    }
    if (s->strip_templates) {
        for (Py_ssize_t index = 1; index < name_len; index++) {
            if ((name[index] == '{' && (name[index - 1] == '{' || name[index - 1] == '$')) ||
                (name[index] == '%' && name[index - 1] == '<')) {
                return 0;
            }
        }
    }
    int keep = attr_allowed(s, tag, attr->name_atom, name, name_len);
    if (keep == 0 && custom && s->custom_attribute_check != Py_None) {
        PyObject *attribute = PyUnicode_DecodeUTF8(name, name_len, "surrogatepass");
        if (attribute == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;           /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        keep = predicate_true2(s->custom_attribute_check, tag, attribute);
        Py_DECREF(attribute);
    }
    if (keep == 0 && s->allow_customized_builtins && s->custom_element_check != Py_None && name_len == 2 &&
        name[0] == 'i' && name[1] == 's' && attr->value != NULL) {
        PyObject *value = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, attr->value, attr->value_len);
        if (value == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        keep = value_predicate_true(s->custom_element_check, &value, 1);
        Py_DECREF(value);
    }
    return keep;
}

/* The removal records a compacted start tag still owes. The compaction drops every name-rejected attribute up front,
   but a report lists removals in the order the walk meets them, between the URL and value removals of the attributes
   around them, so each record waits here until the walk first reaches the kept attribute that followed it. */
typedef struct {
    removed_attr *attrs;  /* one per original attribute, in order: a dropped attribute, or zero for a kept one */
    Py_ssize_t count;     /* original attribute count */
    Py_ssize_t next;      /* first slot not yet reported */
    Py_ssize_t unvisited; /* kept attributes the walk has not reached yet. They are the tail of the array: a removal
                             takes the attribute under the walk and a rescan only revisits the ones before it. A rescan
                             that also deleted a later duplicate leaves this high, which reports a record early. */
} dropped_trail;

/* Record the drops in front of the next kept attribute and step past that attribute's slot. */
static int record_compacted_drops(sanitizer *s, PyObject *tag, dropped_trail *trail) {
    while (trail->next < trail->count) {
        removed_attr attr = trail->attrs[trail->next++];
        if (!attr.used) {
            break;
        }
        Py_ssize_t name_len = 0;
        const char *name = th_attr_name(s->tree, attr.name_atom, &name_len);
        if (record_removed_attr(s, tag, attr, name, name_len) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                               /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

/* Drop every attribute the name rules reject in one pass over the array: deleting them one at a time shifts the rest of
   the array down each time, which is quadratic in a start tag the input can make as long as it likes. `dropped`, when
   a report is wanted, receives the dropped_trail slots. */
static int compact_disallowed_attributes(sanitizer *s, th_node *element, PyObject *tag, int custom,
                                         removed_attr *dropped) {
    Py_ssize_t kept = 0;
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        TH_WORK_STEP();
        th_node_attr *attr = &element->attrs[index];
        Py_ssize_t name_len;
        const char *name = th_attr_name(s->tree, attr->name_atom, &name_len);
        int allowed = attribute_name_kept(s, tag, attr, name, name_len, custom);
        if (allowed < 0) {
            return -1;
        }
        if (dropped != NULL) {
            dropped[index] = allowed ? (removed_attr){0} : removed_key(element, attr);
            dropped[index].used = !allowed;
        }
        if (allowed) {
            if (kept != index) {
                element->attrs[kept] = *attr;
            }
            kept++;
        }
    }
    element->attr_count = kept;
    return 0;
}

static int apply_attribute_predicate(sanitizer *s, th_node *element, PyObject *tag);

/* Vet the attributes of a kept element. `compacted` says compact_disallowed_attributes already applied the name rules;
   `trail` then holds the records it owes, or is NULL when nothing is reported. */
static TH_WALK_INLINE int vet_attributes(sanitizer *s, th_node *element, PyObject *tag, int custom, int compacted,
                                         dropped_trail *trail) {
    Py_ssize_t index = 0;
    int late_written = 0;
    while (index < element->attr_count) {
        if (trail != NULL && element->attr_count - index == trail->unvisited) {
            trail->unvisited--;
            if (record_compacted_drops(s, tag, trail) < 0) { /* GCOVR_EXCL_BR_LINE: record only fails on allocation */
                return -1;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
        th_node_attr *attr = &element->attrs[index];
        Py_ssize_t name_len = 0;
        const char *name = compacted ? NULL : th_attr_name(s->tree, attr->name_atom, &name_len);
        if (!compacted) {
            int keep = attribute_name_kept(s, tag, attr, name, name_len, custom);
            if (keep < 0) {
                return -1;
            }
            if (!keep) {
                /* GCOVR_EXCL_BR_START: allocation failure */
                if (record_removed_attr(s, tag, removed_key(element, attr), name, name_len) < 0) {
                    return -1; /* GCOVR_EXCL_LINE */
                }
                /* GCOVR_EXCL_BR_STOP */
                th_node_attr_del(s->tree, element, name, name_len);
                late_written |= reparsed_atom(element) == TH_TAG_META;
                continue; /* the next attribute shifted into this slot */
            }
        }
        enum attribute_safety_result safety = apply_attribute_safety_at(s, element, tag, custom, index, 0);
        if (safety == ATTRIBUTE_SAFETY_ERROR) {
            return -1;
        }
        if (safety != ATTRIBUTE_SAFETY_KEPT) {
            late_written |= reparsed_atom(element) == TH_TAG_META;
        }
        if (safety == ATTRIBUTE_SAFETY_RESCAN) {
            index = 0;
            continue;
        }
        if (safety == ATTRIBUTE_SAFETY_REMOVED) {
            continue;
        }
        attr = &element->attrs[index];
        name = th_attr_name(s->tree, attr->name_atom, &name_len);
        if (s->attribute_filter != Py_None) {
            Py_ssize_t before = element->attr_count;
            int filtered = run_attribute_filter(s, element, tag, name, name_len, attr->value, attr->value_len);
            if (filtered < 0) {
                return -1;
            }
            late_written |= filtered;
            if (element->attr_count < before) {
                late_written |= reparsed_atom(element) == TH_TAG_META;
                continue; /* the filter deleted it */
            }
        }
        /* Isolate last, after the filter has had its say, so the value it returns is what gets namespaced and no
           attribute_filter can leave a clobbering value un-prefixed. Re-fetch the slot: a set above may have
           reallocated the attribute array. prefix_named_prop only fails on allocation, which no test can force. */
        th_node_attr *slot = &element->attrs[index];
        if (s->isolate_named_props && prefix_named_prop(s, element, slot) < 0) { /* GCOVR_EXCL_BR_LINE */
            return -1;                                                           /* GCOVR_EXCL_LINE */
        }
        index++;
    }
    while (trail != NULL && trail->next < trail->count) {
        if (record_compacted_drops(s, tag, trail) < 0) { /* GCOVR_EXCL_BR_LINE: record only fails on allocation */
            return -1;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    if (s->add_link_rel != Py_None && reparsed_atom(element) == TH_TAG_A && find_attr(s, element, "href") >= 0) {
        drop_case_variants(s, element, "rel");
        Py_UCS4 *points = PyUnicode_AsUCS4Copy(s->add_link_rel);
        if (points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int status = th_node_attr_set(s->tree, element, "rel", 3, points, PyUnicode_GET_LENGTH(s->add_link_rel), 1);
        PyMem_Free(points);
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;    /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    int forced = apply_set_attributes(s, element, tag);
    if (forced < 0) { /* GCOVR_EXCL_BR_LINE: only on allocation failure */
        return -1;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    late_written |= forced;
    if (!late_written) {
        return 0;
    }
    return apply_late_attribute_safety(s, element, tag, custom);
}

static TH_WALK_OUTLINE int sanitize_large_attributes(sanitizer *s, th_node *element, PyObject *tag, int custom) {
    dropped_trail trail = {.count = element->attr_count};
    if (s->removed != NULL) {
        trail.attrs = PyMem_Malloc((size_t)trail.count * sizeof(*trail.attrs));
        if (trail.attrs == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyErr_NoMemory();      /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;             /* GCOVR_EXCL_LINE */
        }
    }
    /* The private tree has no observers or cached lookups before sanitization returns. */
    int status = compact_disallowed_attributes(s, element, tag, custom, trail.attrs);
    if (status == 0) {
        trail.unvisited = element->attr_count;
        status = vet_attributes(s, element, tag, custom, 1, trail.attrs == NULL ? NULL : &trail);
    }
    PyMem_Free(trail.attrs);
    return status;
}

static size_t safe_attr_slot(uint32_t origin, size_t capacity) {
    return (size_t)th_key_mix(origin) & (capacity - 1);
}

static int safe_attr_matches(const sanitizer *s, const th_node *element) {
    if (s->safe_attr_capacity == 0) {
        return 0;
    }
    size_t slot = safe_attr_slot(th_node_values_seq(element), s->safe_attr_capacity);
    while (s->safe_attrs[slot].node != NULL) {
        const safe_attr *entry = &s->safe_attrs[slot];
        if (entry->origin == th_node_values_seq(element)) {
            const th_node *first = entry->node;
            if (element->atom != first->atom || element->attr_count != first->attr_count) {
                return 0;
            }
            for (Py_ssize_t index = 0; index < element->attr_count; index++) {
                const th_node_attr *left = &element->attrs[index], *right = &first->attrs[index];
                if (left->name_atom != right->name_atom || left->value != right->value) {
                    return 0;
                }
            }
            return 1;
        }
        slot = (slot + 1) & (s->safe_attr_capacity - 1);
    }
    return 0;
}

static int safe_attr_add(sanitizer *s, th_node *element) {
    if (s->safe_attr_count * 2 >= s->safe_attr_capacity) {
        size_t capacity = s->safe_attr_capacity == 0 ? 32 : s->safe_attr_capacity * 2;
        safe_attr *entries = PyMem_Calloc(capacity, sizeof(*entries));
        if (entries == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();  /* GCOVR_EXCL_LINE */
            return -1;         /* GCOVR_EXCL_LINE */
        }
        for (size_t index = 0; index < s->safe_attr_capacity; index++) {
            safe_attr entry = s->safe_attrs[index];
            if (entry.node == NULL) {
                continue;
            }
            size_t slot = safe_attr_slot(entry.origin, capacity);
            while (entries[slot].node != NULL) {
                slot = (slot + 1) & (capacity - 1);
            }
            entries[slot] = entry;
        }
        PyMem_Free(s->safe_attrs);
        s->safe_attrs = entries;
        s->safe_attr_capacity = capacity;
    }
    size_t slot = safe_attr_slot(th_node_values_seq(element), s->safe_attr_capacity);
    while (s->safe_attrs[slot].node != NULL) {
        slot = (slot + 1) & (s->safe_attr_capacity - 1);
    }
    s->safe_attrs[slot] = (safe_attr){.node = element, .origin = th_node_values_seq(element)};
    s->safe_attr_count++;
    return 0;
}

static uint64_t clone_output_bound(const sanitizer *s);

static int sanitize_attributes(sanitizer *s, th_node *element, PyObject *tag, int custom) {
    int first = element->attr_values_shared ? th_clone_seen_add(&s->clone_seen, th_node_values_seq(element)) : 1;
    if (first < 0) { /* GCOVR_EXCL_BR_LINE: clone-set allocation failure */
        return -1;   /* GCOVR_EXCL_LINE */
    }
    if (!first && s->static_attributes && safe_attr_matches(s, element)) {
        return 0;
    }
    uint64_t cost = 0;
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        Py_ssize_t name_len;
        th_attr_name(s->tree, element->attrs[index].name_atom, &name_len);
        cost += (uint64_t)name_len + (uint64_t)element->attrs[index].value_len;
    }
    if (first) {
        s->clone_credit += cost;
    } else if (cost > 256) {
        if (cost > s->clone_credit && !s->clone_output_funded) {
            s->clone_credit += clone_output_bound(s);
            s->clone_output_funded = 1;
        }
        if (cost > s->clone_credit) {
            if (s->replayable_attributes && safe_attr_matches(s, element)) {
                return 0;
            }
            th_node_attrs_clear(s->tree, element);
            return 0;
        }
        s->clone_credit -= cost;
    }
    uint64_t version = th_tree_attr_version(s->tree);
    if (s->attribute_predicate != Py_None && apply_attribute_predicate(s, element, tag) < 0) {
        return -1;
    }
    int status;
    if (element->attr_count < 32) {
        status = vet_attributes(s, element, tag, custom, 0, NULL);
    } else {
        status = sanitize_large_attributes(s, element, tag, custom);
    }
    if (status == 0 && first && element->attr_values_shared && s->replayable_attributes &&
        th_tree_attr_version(s->tree) == version) {
        return safe_attr_add(s, element);
    }
    return status;
}

static th_node *next_sanitizer_node(th_node *node, th_node *root) {
    if (node->first_child != NULL) {
        return node->first_child;
    }
    while (node != root && node->next_sibling == NULL) {
        node = node->parent;
    }
    return node == root ? NULL : node->next_sibling;
}

/* At least what the serializer writes for the tree being sanitized, the output that funds the clone attributes it
   writes (ser_clone_fits): each node's name or text at up to six code points a character (`&quot;`) plus its markup,
   and the attributes of every element the source wrote. Crediting it once lets the clones of a page with real content
   keep their attributes while the attribute work on clones stays linear in the tree. */
static uint64_t clone_output_bound(const sanitizer *s) {
    uint64_t bound = 0;
    for (th_node *node = s->root; node != NULL; node = next_sanitizer_node(node, s->root)) {
        TH_WORK_STEP();
        bound += 6 * (uint64_t)node->text_len + 8;
        if (node->type == TH_NODE_ELEMENT && !(node->tag_flags & TH_ELEM_IMPLIED)) {
            for (Py_ssize_t index = 0; index < node->attr_count; index++) {
                Py_ssize_t name_len;
                th_attr_name(s->tree, node->attrs[index].name_atom, &name_len);
                bound += 6 * (uint64_t)(name_len + node->attrs[index].value_len) + 4;
            }
        }
    }
    return bound;
}

static int compare_bleach_origins(const void *left, const void *right) {
    const bleach_origin *first = left, *second = right;
    uintptr_t first_value = (uintptr_t)first->value, second_value = (uintptr_t)second->value;
    if (first_value != second_value) {
        return first_value < second_value ? -1 : 1; /* GCOVR_EXCL_BR_LINE: qsort traversal is platform-dependent */
    }
    return (first->name_atom > second->name_atom) - (first->name_atom < second->name_atom);
}

/* The source span the tokenizer recorded for `attr`, a slot of `element`'s attribute array, or NULL when the start tag
   has none. Removing attributes compacts the array, so the span can sit past the slot. Only URL-valued names are looked
   up after a removal, and each occurs at most once per tag, so walking forward from the slot, wrapping at the end,
   keeps the total walk linear in the attribute count. */
static const th_src_attr *bleach_source_attr(const th_src_loc *location, const th_node *element,
                                             const th_node_attr *attr) {
    Py_ssize_t count = location->attr_count;
    Py_ssize_t slot = attr - element->attrs;
    for (Py_ssize_t seen = 0; seen < count; seen++, slot++) { /* GCOVR_EXCL_BR_LINE: tokenizer supplies the span */
        TH_WORK_STEP();
        const th_src_attr *source = &location->attrs[slot % count];
        if (source->name_atom == attr->name_atom) {
            return source;
        }
    }
    return NULL; /* GCOVR_EXCL_LINE: a parsed attribute has a source span */
}

static int collect_bleach_origins(sanitizer *s, th_node *root) {
    Py_ssize_t count = 0;
    int has_clone = 0;
    for (th_node *node = root; node != NULL; node = next_sanitizer_node(node, root)) {
        if (node->type != TH_NODE_ELEMENT || node->attr_count == 0) {
            continue;
        }
        has_clone |= th_node_source_location(s->tree, node) == NULL;
        count += node->attr_count;
    }
    if (!has_clone) {
        return 0;
    }
    s->bleach_origins = PyMem_Malloc((size_t)count * sizeof(bleach_origin));
    if (s->bleach_origins == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();            /* GCOVR_EXCL_LINE */
        return -1;                   /* GCOVR_EXCL_LINE */
    }
    for (th_node *node = root; node != NULL; node = next_sanitizer_node(node, root)) {
        const th_src_loc *location = th_node_source_location(s->tree, node);
        if (location == NULL) {
            continue;
        }
        for (Py_ssize_t index = 0; index < node->attr_count; index++) {
            th_node_attr *attr = &node->attrs[index];
            const th_src_attr *source = bleach_source_attr(location, node, attr);
            if (source != NULL) { /* GCOVR_EXCL_BR_LINE: a parsed attribute has a source span */
                s->bleach_origins[s->bleach_origin_count++] =
                    (bleach_origin){attr->value, attr->name_atom, source->span};
            }
        }
    }
    qsort(s->bleach_origins, (size_t)s->bleach_origin_count, sizeof(bleach_origin), compare_bleach_origins);
    return 0;
}

static PyObject *bleach_raw_value(sanitizer *s, th_node *element, th_node_attr *attr, Py_ssize_t name_length) {
    const th_src_loc *location = th_node_source_location(s->tree, element);
    th_src_span origin_span;
    if (location == NULL) {
        if (s->bleach_origins == NULL) {
            return PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, attr->value, attr->value_len);
        }
        bleach_origin key = {.value = attr->value, .name_atom = attr->name_atom};
        bleach_origin *found = bsearch(&key, s->bleach_origins, (size_t)s->bleach_origin_count, sizeof(bleach_origin),
                                       compare_bleach_origins);
        if (found == NULL) { /* GCOVR_EXCL_BR_LINE: parser clones share the source attribute buffer */
            return PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, attr->value, attr->value_len); /* GCOVR_EXCL_LINE */
        }
        origin_span = found->span;
    }
    int kind, has_nul;
    const void *data = th_tree_source_data(s->tree, &kind, &has_nul);
    const th_src_attr *source = location == NULL ? NULL : bleach_source_attr(location, element, attr);
    if (location == NULL || source != NULL) { /* GCOVR_EXCL_BR_LINE: a parsed attribute has a source span */
        th_src_span span = location == NULL ? origin_span : source->span;
        Py_ssize_t start = span.start_offset + name_length;
        Py_ssize_t end = span.end_offset;
        while (start < end && PyUnicode_READ(kind, data, start) != '=') {
            start++;
        }
        if (start < end) {
            start++;
            while (start < end && is_space(PyUnicode_READ(kind, data, start))) { /* GCOVR_EXCL_BR_LINE */
                start++;
            }
            if (start < end) { /* GCOVR_EXCL_BR_LINE: a tokenizer value follows '=' */
                Py_UCS4 quote = PyUnicode_READ(kind, data, start);
                if (quote == '\'' || quote == '"') {
                    start++;
                    if (end > start && PyUnicode_READ(kind, data, end - 1) == quote) { /* GCOVR_EXCL_BR_LINE */
                        end--;
                    }
                }
            }
        }
        PyObject *raw = th_str_from_kind(kind, (const char *)data + start * kind, end - start);
        if (raw == NULL || !has_nul) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return raw;
        }
        PyObject *nul = PyUnicode_FromStringAndSize("\0", 1);
        PyObject *replacement = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, (Py_UCS4[]){0xfffd}, 1);
        PyObject *normalized = nul != NULL && replacement != NULL /* GCOVR_EXCL_BR_LINE: allocation failure */
                                   ? PyUnicode_Replace(raw, nul, replacement, -1)
                                   : NULL; /* GCOVR_EXCL_BR_LINE: allocation failure */
        Py_DECREF(raw);
        Py_XDECREF(nul);
        Py_XDECREF(replacement);
        return normalized;
    }
    return PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, attr->value, attr->value_len); /* GCOVR_EXCL_LINE */
}

static Py_ssize_t bleach_uri_entity(const Py_UCS4 *value, Py_ssize_t len, Py_ssize_t index, Py_UCS4 *first) {
    if (index + 2 >= len) {
        return 0;
    }
    Py_ssize_t end = index + 1;
    if (value[end] == '#') {
        int base = 10;
        end++;
        if (end < len && (value[end] == 'x' || value[end] == 'X')) { /* GCOVR_EXCL_BR_LINE: short refs return above */
            base = 16;
            end++;
        }
        Py_ssize_t digits = end;
        Py_UCS4 number = 0;
        while (end < len) {
            int digit = charref_hex_value(value[end]);
            if (digit < 0 || digit >= base) {
                break;
            }
            if (number <= 0x10ffff) {
                number = number * (Py_UCS4)base + (Py_UCS4)digit;
            }
            end++;
        }
        if (end == digits || end == len || value[end] != ';' || number == 0 || number > 0x10ffff) {
            return 0;
        }
        *first = number;
        return end - index + 1;
    }
    char name[HTML5_MAX_NAME_LEN];
    Py_ssize_t count = 0;
    while (end < len && count < (Py_ssize_t)sizeof(name) &&
           ((value[end] >= 'a' && value[end] <= 'z') ||  /* GCOVR_EXCL_BR_LINE: GCC short-circuit edge */
            (value[end] >= 'A' && value[end] <= 'Z') ||  /* GCOVR_EXCL_BR_LINE: GCC splits the short-circuit edge */
            (value[end] >= '0' && value[end] <= '9'))) { /* GCOVR_EXCL_BR_LINE: LLVM splits the short-circuit edge */
        name[count++] = (char)value[end++];
    }
    if (count == 0 || end == len || value[end] != ';') {
        return 0;
    }
    const html5_entity *entity = charref_find_entity(name, count);
    if (entity == NULL) {
        return 0;
    }
    /* Only semicolonless aliases resolve here; none expands to two code points. */
    *first = entity->cp0;
    return end - index + 1;
}

static int bleach_script_url(const Py_UCS4 *value, Py_ssize_t len) {
    char scheme[10];
    Py_ssize_t size = 0;
    int started = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 codepoint = value[index];
        if (is_url_ignorable(codepoint) || codepoint >= 0x80) {
            continue;
        }
        if (codepoint == ':' && started) {
            return is_script_scheme(scheme, (size_t)size);
        }
        int letter = th_scheme_start(codepoint);
        if (started ? !th_scheme_char(codepoint) : !letter) {
            return 0;
        }
        if (size < (Py_ssize_t)sizeof(scheme)) {
            scheme[size++] = (char)(letter ? codepoint | 0x20 : codepoint);
        }
        started = 1;
    }
    return 0;
}

static int bleach_scheme_in(sanitizer *s, const char *name, Py_ssize_t len) {
    PyObject *scheme = PyUnicode_FromStringAndSize(name, len);
    if (scheme == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    int allowed = PySet_Contains(s->url_schemes, scheme);
    Py_DECREF(scheme);
    return allowed;
}

static int bleach_plain_url(const Py_UCS4 *value, Py_ssize_t len) {
    int scheme = len > 0 && th_scheme_start(value[0]);
    int colon = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 codepoint = value[index];
        if (codepoint <= 0x20 || codepoint >= 0x7f || codepoint == '`') {
            return 0;
        }
        if (!colon) {
            if (codepoint == ':') {
                colon = 1;
            } else if (!th_scheme_char(codepoint)) {
                scheme = 0;
            }
        }
    }
    return !colon || scheme;
}

static int bleach_url_has_raw_amp(sanitizer *s, th_node *element, th_node_attr *attr) {
    if (!s->bleach_raw_urls) {
        return 0;
    }
    const th_src_loc *location = th_node_source_location(s->tree, element);
    th_src_span span;
    if (location == NULL) {
        bleach_origin key = {.value = attr->value, .name_atom = attr->name_atom};
        bleach_origin *found = bsearch(&key, s->bleach_origins, (size_t)s->bleach_origin_count, sizeof(bleach_origin),
                                       compare_bleach_origins);
        if (found == NULL) { /* GCOVR_EXCL_BR_LINE: parser clones share the source attribute buffer */
            return 1;        /* GCOVR_EXCL_LINE: clone origins are collected first */
        }
        span = found->span;
    } else {
        const th_src_attr *source = bleach_source_attr(location, element, attr);
        if (source == NULL) { /* GCOVR_EXCL_BR_LINE: a parsed attribute has a source span */
            return 1;         /* GCOVR_EXCL_LINE: tokenizer supplies the matching span */
        }
        span = source->span;
    }
    int kind, has_nul;
    const void *data = th_tree_source_data(s->tree, &kind, &has_nul);
    for (Py_ssize_t index = span.start_offset; index < span.end_offset; index++) {
        if (PyUnicode_READ(kind, data, index) == '&') {
            return 1;
        }
    }
    return 0;
}

static int bleach_url_allowed(sanitizer *s, th_node *element, th_node_attr *attr, const char *name,
                              Py_ssize_t name_len) {
    int raw_url = bleach_url_has_raw_amp(s, element, attr);
    if (!raw_url && bleach_plain_url(attr->value, attr->value_len)) {
        return scheme_allowed(s, attr->value, attr->value_len);
    }
    if (bleach_script_url(attr->value, attr->value_len) || !authority_allowed(attr->value, 0, attr->value_len)) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < attr->value_len; index++) {
        if (attr->value[index] == ':') {
            if (!authority_allowed(attr->value, index + 1, attr->value_len)) {
                return 0;
            }
            break;
        }
    }
    const Py_UCS4 *value = attr->value;
    Py_ssize_t len = attr->value_len;
    PyObject *raw = NULL;
    Py_UCS4 *raw_points = NULL;
    if (raw_url) {
        Py_ssize_t points = 0;
        for (Py_ssize_t index = 0; index < name_len; index++) {
            points += ((unsigned char)name[index] & 0xc0) != 0x80;
        }
        raw = bleach_raw_value(s, element, attr, points);
        if (raw == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;     /* GCOVR_EXCL_LINE */
        }
        raw_points = PyUnicode_AsUCS4Copy(raw);
        if (raw_points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_DECREF(raw);       /* GCOVR_EXCL_LINE */
            return -1;            /* GCOVR_EXCL_LINE */
        }
        value = raw_points;
        len = PyUnicode_GET_LENGTH(raw);
    }
    int allowed = bleach_normalized_allowed(s, value, len);
    PyMem_Free(raw_points);
    Py_XDECREF(raw);
    /* the parser decodes references bleach keeps as text, such as a numeric one missing its semicolon, and the decoded
       value is what gets written out, so it has to pass the same check */
    return allowed == 1 && raw_url ? bleach_normalized_allowed(s, attr->value, attr->value_len) : allowed;
}

static int bleach_normalized_allowed(sanitizer *s, const Py_UCS4 *value, Py_ssize_t len) {
    char stack[128];
    char *normalized = len < (Py_ssize_t)sizeof(stack) ? stack : PyMem_Malloc((size_t)len + 1);
    if (normalized == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();     /* GCOVR_EXCL_LINE */
        return -1;            /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t size = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 codepoint = value[index];
        Py_ssize_t consumed = codepoint == '&' ? bleach_uri_entity(value, len, index, &codepoint) : 0;
        if (consumed > 0) {
            index += consumed - 1;
        }
        if (codepoint > 0x20 && codepoint < 0x7f && codepoint != '`') {
            normalized[size++] = (char)((codepoint >= 'A' && codepoint <= 'Z') ? codepoint | 0x20 : codepoint);
        }
    }
    Py_ssize_t colon = -1;
    int scheme = 1;
    for (Py_ssize_t index = 0; index < size; index++) {
        char character = normalized[index];
        if (character == ':') {
            colon = index;
            break;
        }
        if (character == '/' || character == '?' || character == '#') {
            scheme = 0;
        }
        if (!th_scheme_char((unsigned char)character)) {
            scheme = 0;
        }
    }
    Py_ssize_t authority = colon > 0 && scheme ? colon + 1 : 0;
    if (authority + 1 < size && normalized[authority] == '/' && normalized[authority + 1] == '/') {
        Py_UCS4 wide_stack[128];
        Py_UCS4 *wide = size < (Py_ssize_t)(sizeof(wide_stack) / sizeof(wide_stack[0]))
                            ? wide_stack
                            : PyMem_Malloc((size_t)size * sizeof(Py_UCS4));
        if (wide == NULL) {             /* GCOVR_EXCL_BR_LINE: allocation failure */
            if (normalized != stack) {  /* GCOVR_EXCL_LINE */
                PyMem_Free(normalized); /* GCOVR_EXCL_LINE */
            } /* GCOVR_EXCL_LINE: allocation failure */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        for (Py_ssize_t index = 0; index < size; index++) {
            wide[index] = (Py_UCS4)(unsigned char)normalized[index];
        }
        int valid = authority_allowed(wide, authority, size);
        if (wide != wide_stack) {
            PyMem_Free(wide);
        }
        if (!valid) {
            if (normalized != stack) {
                PyMem_Free(normalized);
            }
            return 0;
        }
    }
    int allowed;
    if (colon > 0 && scheme) {
        allowed = bleach_scheme_in(s, normalized, colon);
    } else if (size > 0 && normalized[0] == '#') {
        allowed = 1;
    } else if (colon > 0) {
        allowed = bleach_scheme_in(s, normalized, colon);
        if (allowed == 0) {
            allowed = s->allow_relative;
        }
    } else {
        allowed = s->allow_relative;
    }
    if (normalized != stack) {
        PyMem_Free(normalized);
    }
    return allowed;
}

static int apply_attribute_predicate(sanitizer *s, th_node *element, PyObject *tag) {
    Py_ssize_t kept = 0;
    /* Safety checks can restart the attribute walk. Check both spellings before any edits. */
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        th_node_attr *attr = &element->attrs[index];
        Py_ssize_t name_len;
        const char *name = th_attr_name(s->tree, attr->name_atom, &name_len);
        PyObject *key = PyUnicode_DecodeUTF8(name, name_len, "surrogatepass");
        PyObject *value = s->bleach_raw_values && key != NULL /* GCOVR_EXCL_BR_LINE: allocation failure */
                              ? bleach_raw_value(s, element, attr, PyUnicode_GET_LENGTH(key))
                              : PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, attr->value, attr->value_len);
        if (key == NULL || value == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_XDECREF(key);                /* GCOVR_EXCL_LINE */
            Py_XDECREF(value);              /* GCOVR_EXCL_LINE */
            return -1;                      /* GCOVR_EXCL_LINE */
        }
        PyObject *args[3] = {tag, key, value};
        int keep = value_predicate_true(s->attribute_predicate, args, 3);
        if (keep > 0 && s->bleach_raw_values) {
            PyObject *decoded = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, attr->value, attr->value_len);
            if (decoded == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                keep = -1;         /* GCOVR_EXCL_LINE: allocation failure */
            } else if (PyUnicode_Compare(value, decoded) != 0) {
                args[2] = decoded;
                keep = value_predicate_true(s->attribute_predicate, args, 3);
            }
            Py_XDECREF(decoded);
        }
        Py_DECREF(key);
        Py_DECREF(value);
        if (keep < 0) {
            return -1;
        }
        if (keep) {
            if (kept != index) {
                element->attrs[kept] = *attr;
            }
            kept++;
        } else {
            /* GCOVR_EXCL_BR_START: allocation failure */
            if (record_removed_attr(s, tag, removed_key(element, attr), name, name_len) < 0) {
                return -1; /* GCOVR_EXCL_LINE */
            }
            /* GCOVR_EXCL_BR_STOP */
        }
    }
    element->attr_count = kept;
    return 0;
}

/* Make a Text node owning a copy of `text` in the walked tree. */
static th_node *make_text(sanitizer *s, PyObject *text) {
    Py_UCS4 *points = PyUnicode_AsUCS4Copy(text);
    if (points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_node *node = th_tree_make_data_node(s->tree, TH_NODE_TEXT, points, PyUnicode_GET_LENGTH(text));
    PyMem_Free(points);
    return node;
}

/* Build a disallowed element's start tag as a raw string; the serializer escapes the <, >, and & when it emits it. */
static PyObject *open_tag(sanitizer *s, th_node *element) {
    PyObject *tag = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, element->text, element->text_len);
    if (tag == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *out = th_str_format("<%U", tag);
    Py_DECREF(tag);
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *pieces = PyList_New(element->attr_count + 1);
    if (pieces == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(out);   /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    PyList_SET_ITEM(pieces, 0, out);
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        th_node_attr *attr = &element->attrs[index];
        Py_ssize_t name_len = 0;
        const char *name = th_attr_name(s->tree, attr->name_atom, &name_len);
        PyObject *name_str = PyUnicode_DecodeUTF8(name, name_len, "surrogatepass");
        if (name_str == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(pieces);  /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *piece;
        if (attr->value == NULL) {
            piece = th_str_format(" %U", name_str);
        } else {
            PyObject *value = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, attr->value, attr->value_len);
            if (value == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                Py_DECREF(name_str); /* GCOVR_EXCL_LINE: allocation-failure path */
                Py_DECREF(pieces);   /* GCOVR_EXCL_LINE */
                return NULL;         /* GCOVR_EXCL_LINE */
            }
            piece = th_str_format(" %U=\"%U\"", name_str, value);
            Py_DECREF(value);
        }
        Py_DECREF(name_str);
        if (piece == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(pieces); /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;       /* GCOVR_EXCL_LINE */
        }
        PyList_SET_ITEM(pieces, index + 1, piece);
    }
    PyObject *separator = PyUnicode_FromString("");
    if (separator == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(pieces);   /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE */
    }
    out = PyUnicode_Join(separator, pieces);
    Py_DECREF(separator);
    Py_DECREF(pieces);
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_SETREF(out, th_str_format("%U>", out));
    return out; /* NULL on allocation failure; the caller checks */
}

/* Move an element's children up before it (used by both escape and strip). */
static void hoist_children(th_node *element) {
    th_node *parent = element->parent;
    th_node *child = element->first_child;
    while (child != NULL) {
        TH_WORK_STEP();
        th_node *next = child->next_sibling;
        th_node_remove(child);
        th_node_insert_before(parent, child, element);
        child = next;
    }
}

/* Replace a disallowed element with its escaped start tag, its already-sanitized children, and its escaped end tag. */
static int escape_element(sanitizer *s, th_node *element) {
    /* Only reproduce a start tag the source actually wrote: the tbody a bare
       `<table><tr>` implies has none, so escaping must not fabricate one. */
    if (!(element->tag_flags & TH_ELEM_IMPLIED)) {
        PyObject *opening = open_tag(s, element);
        if (opening == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        th_node *open_node = make_text(s, opening);
        Py_DECREF(opening);
        if (open_node == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;           /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        th_node_insert_before(element->parent, open_node, element);
    }
    hoist_children(element);
    /* Only reproduce an end tag the source actually wrote: a void element or an
       unclosed one (`<name of movie>`, `I love <sarcasm> this`) carries no close
       tag, so escaping must not fabricate one. */
    if (element->tag_flags & TH_ELEM_CLOSED_BY_END_TAG) {
        PyObject *tag = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, element->text, element->text_len);
        if (tag == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *closing = th_str_format("</%U>", tag);
        Py_DECREF(tag);
        if (closing == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        th_node *close_node = make_text(s, closing);
        Py_DECREF(closing);
        if (close_node == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;            /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        th_node_insert_before(element->parent, close_node, element);
    }
    th_node_remove(element);
    return 0;
}

/* A MathML text integration point (mi/mo/mn/ms/mtext), where the parser resumes HTML parsing so an HTML child there is
   no confusion. The caller has already established the node is in the MathML namespace. */
static int is_mathml_text_point(const th_node *node) {
    static const uint16_t atoms[] = {TH_TAG_MI, TH_TAG_MO, TH_TAG_MN, TH_TAG_MS, TH_TAG_MTEXT};
    for (size_t index = 0; index < sizeof(atoms) / sizeof(atoms[0]); index++) {
        if (node->atom == atoms[index]) {
            return 1;
        }
    }
    return 0;
}

/* ASCII case-insensitive match of an attribute value against a lowercase ASCII string. */
static int value_matches_ci(const Py_UCS4 *value, Py_ssize_t len, const char *target) {
    if (len != (Py_ssize_t)strlen(target)) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (lower_ascii(value[index]) != (Py_UCS4)target[index]) {
            return 0;
        }
    }
    return 1;
}

/* An HTML integration point: an SVG foreignObject/desc/title, or a MathML annotation-xml whose encoding is text/html
   or application/xhtml+xml. The encoding is read from the attributes the element will serialize with, which
   sanitize_attributes has already settled because a parent is sanitized before its children are walked: a policy that
   strips the encoding turns the annotation-xml back into plain MathML on reparse, so its HTML children are then
   unreachable. The caller has already established the node is foreign, so a non-SVG parent is MathML. */
static int is_html_integration_point(const th_node *node) {
    static const uint16_t svg_atoms[] = {TH_TAG_FOREIGNOBJECT, TH_TAG_DESC, TH_TAG_TITLE};
    if (node->ns == TH_NS_SVG) {
        for (size_t index = 0; index < sizeof(svg_atoms) / sizeof(svg_atoms[0]); index++) {
            if (node->atom == svg_atoms[index]) {
                return 1;
            }
        }
        return 0;
    }
    if (node->atom != TH_TAG_ANNOTATION_XML) {
        return 0;
    }
    /* a reparse keeps the first of duplicate attributes, so the first encoding decides */
    for (Py_ssize_t index = 0; index < node->attr_count; index++) {
        TH_WORK_STEP();
        const th_node_attr *attr = &node->attrs[index];
        if (attr->name_atom == TH_ATTR_ENCODING) {
            /* a bare attribute has a NULL value of length 0, which the length check rejects before any read */
            return value_matches_ci(attr->value, attr->value_len, "text/html") ||
                   value_matches_ci(attr->value, attr->value_len, "application/xhtml+xml");
        }
    }
    return 0;
}

/* An annotation-xml parent's answer is memoized for the walk: the parent's attributes settle in its own sanitize step,
   which runs before any child is checked against it, so the first answer holds for every later child. */
static int cached_integration_point(sanitizer *s, const th_node *parent) {
    if (parent->atom != TH_TAG_ANNOTATION_XML) {
        return is_html_integration_point(parent);
    }
    Py_ssize_t known = th_node_map_find(&s->integration_points, parent);
    if (known != 0) {
        return known == 2;
    }
    int answer = is_html_integration_point(parent);
    if (th_node_map_insert(&s->integration_points, parent, answer ? 2 : 1) < 0) { /* GCOVR_EXCL_BR_LINE */
        return answer;                                                            /* GCOVR_EXCL_LINE */
    }
    return answer;
}

/* Is the element's namespace reachable from its parent's? The (element, namespace, parent) triples the HTML parser can
   legitimately produce, per the WHATWG foreign-content and integration-point rules (DOMPurify's _checkValidNamespace
   equivalent): enter SVG only through <svg>, MathML only through <math>, and return to HTML only through an integration
   point. A tree the parser built always passes; only a namespace-confused node a later mutation could splice in -- an
   HTML element reparented under SVG/MathML, or a foreign element escaped into HTML content where its children would
   reparse as HTML -- fails, and is then dropped like any disallowed node (mXSS defense-in-depth). Returns 1 reachable,
   0 confused. The balancer passes the parent the element will have once its escaped ancestors are gone. */
static inline int namespace_reachable_under(sanitizer *s, const th_node *element, const th_node *parent) {
    /* a fragment or document root carries the HTML namespace, so reading parent->ns needs no element-type guard */
    uint8_t parent_ns = parent->ns;
    uint8_t ns = element->ns;
    if (ns == parent_ns) {
        if (parent_ns == TH_NS_HTML || s->xml) {
            return 1; /* within one namespace every element stays reachable (HTML<-HTML, SVG<-SVG, MathML<-MathML) */
        }
        if (parent_ns == TH_NS_SVG) { /* below foreignObject, desc or title only an <svg> stays foreign */
            return !cached_integration_point(s, parent) || element->atom == TH_TAG_SVG;
        }
        if (is_mathml_text_point(parent)) {
            return element->atom == TH_TAG_MATH || element->atom == TH_TAG_MGLYPH || element->atom == TH_TAG_MALIGNMARK;
        }
        /* below annotation-xml the parser reads an svg start tag as SVG, and below an annotation-xml integration
           point it keeps only <math> foreign, so a MathML child there is a mutation; elsewhere under MathML every
           element stays reachable */
        if (parent->atom == TH_TAG_ANNOTATION_XML && reparsed_atom(element) == TH_TAG_SVG) {
            return 0;
        }
        return !cached_integration_point(s, parent) || element->atom == TH_TAG_MATH;
    }
    if (ns == TH_NS_SVG) {
        /* from HTML only <svg> enters SVG; from MathML only an <svg> under annotation-xml or a text point */
        return element->atom == TH_TAG_SVG &&
               (parent_ns == TH_NS_HTML || parent->atom == TH_TAG_ANNOTATION_XML || is_mathml_text_point(parent));
    }
    if (ns == TH_NS_MATHML) {
        /* from HTML only <math> enters MathML; from SVG only a <math> under an HTML integration point */
        return element->atom == TH_TAG_MATH && (parent_ns == TH_NS_HTML || cached_integration_point(s, parent));
    }
    /* an HTML element under a foreign parent is reachable only at an integration point */
    if (parent_ns == TH_NS_SVG) {
        return cached_integration_point(s, parent);
    }
    if (is_mathml_text_point(parent)) {
        /* a text point parses an mglyph or malignmark start tag as MathML, so an HTML one there (foster-parented out
           of a table) turns MathML on reparse and takes its children with it */
        return element->atom != TH_TAG_MGLYPH && element->atom != TH_TAG_MALIGNMARK;
    }
    return cached_integration_point(s, parent);
}

/* The walk only reaches an element through its parent, so element->parent is never NULL here. */
static inline int namespace_reachable(sanitizer *s, const th_node *element) {
    return namespace_reachable_under(s, element, element->parent);
}

/* Rename an element to a transform's target tag and add its extra attributes when the policy maps the element's current
   name (sanitize-html's transformTags / simpleTransform). The rename happens before the allowlist and safety checks and
   re-points *tag at the target, so the renamed element is re-checked as if the author had written the target: the
   allowlist decides its disposition, is_unsafe_tag still neutralizes a target like `script`, and the added attributes
   join the element's own to be scrubbed with them, so a transform can smuggle neither a disallowed tag nor an
   unscrubbed attribute. Only HTML elements transform, matched by serialized name. Returns 1 when a transform applied, 0
   when none did, -1 on error. */
static int apply_transform(sanitizer *s, th_node *element, PyObject **tag) {
    PyObject *entry = PyDict_GetItemWithError(s->transform_tags, *tag);
    if (entry == NULL) {
        return PyErr_Occurred() ? -1 : 0; /* GCOVR_EXCL_BR_LINE: the str-key lookup cannot itself error */
    }
    PyObject *target = PyTuple_GET_ITEM(entry, 0);
    Py_ssize_t target_utf8_len = 0;
    const char *target_utf8 = PyUnicode_AsUTF8AndSize(target, &target_utf8_len);
    if (target_utf8 == NULL) { /* GCOVR_EXCL_BR_LINE: the target is a non-empty str validated at setup */
        return -1;             /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    char *canonical_target = html_name_lower(target_utf8, target_utf8_len);
    if (canonical_target == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;                  /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *target_name = PyUnicode_FromStringAndSize(canonical_target, target_utf8_len);
    if (target_name == NULL) {        /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(canonical_target); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;                    /* GCOVR_EXCL_LINE */
    }
    Py_UCS4 *points = PyUnicode_AsUCS4Copy(target_name);
    if (points == NULL) {             /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(target_name);       /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(canonical_target); /* GCOVR_EXCL_LINE */
        return -1;                    /* GCOVR_EXCL_LINE */
    }
    int renamed = th_node_set_data(s->tree, element, points, PyUnicode_GET_LENGTH(target_name));
    PyMem_Free(points);
    if (renamed < 0) {                /* GCOVR_EXCL_BR_LINE: th_node_set_data only fails on allocation failure */
        Py_DECREF(target_name);       /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(canonical_target); /* GCOVR_EXCL_LINE */
        return -1;                    /* GCOVR_EXCL_LINE */
    }
    element->atom = th_tag_lookup(canonical_target, target_utf8_len);
    PyMem_Free(canonical_target);
    element->tag_flags =
        (uint8_t)(th_tag_flags(element->atom) | (element->tag_flags & (TH_ELEM_CLOSED_BY_END_TAG | TH_ELEM_IMPLIED)));
    PyObject *added_name, *added_value;
    Py_ssize_t pos = 0;
    while (PyDict_Next(PyTuple_GET_ITEM(entry, 1), &pos, &added_name, &added_value)) {
        Py_ssize_t name_len = 0;
        const char *name_bytes = PyUnicode_AsUTF8AndSize(added_name, &name_len);
        if (name_bytes == NULL) {   /* GCOVR_EXCL_BR_LINE: attribute names are str validated at setup */
            Py_DECREF(target_name); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        char *canonical_name = html_name_lower(name_bytes, name_len);
        if (canonical_name == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(target_name);   /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                /* GCOVR_EXCL_LINE */
        }
        Py_UCS4 *value_points = PyUnicode_AsUCS4Copy(added_value);
        if (value_points == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyMem_Free(canonical_name); /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(target_name);     /* GCOVR_EXCL_LINE */
            return -1;                  /* GCOVR_EXCL_LINE */
        }
        int status = th_node_attr_set(s->tree, element, canonical_name, name_len, value_points,
                                      PyUnicode_GET_LENGTH(added_value), 1);
        PyMem_Free(canonical_name);
        PyMem_Free(value_points);
        if (status < 0) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(target_name); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    s->balance_edited |= PyUnicode_Compare(*tag, target_name) != 0;
    Py_SETREF(*tag, target_name);
    return 1;
}

/* A reparse reads a textarea's content as RCDATA up to the first `</textarea`, and an svg or math as foreign content,
   so a <style> body or a comment below one is markup there. A parser without customizable select support reads a
   select's content in its "in select" mode, which ignores a <style> start tag at any depth and tokenizes the body as
   markup. That mode also ignores an svg or math start tag, so a textarea counts in every namespace, and a select does
   too: a subtree serialized out of its foreign context reads a select below it as an HTML one. A bit also stays set
   below an element the balancer escapes, which over-approximates. */
enum {
    REPARSE_RCDATA = 1 << 0,
    REPARSE_FOREIGN = 1 << 1,
    REPARSE_SELECT = 1 << 2,
};

/* The REPARSE_* bit a kept element a reparse reads as `atom` sets for its descendants. */
static inline uint8_t reparse_below(uint16_t atom, int is_html) {
    switch (atom) {
    case TH_TAG_TEXTAREA:
        return REPARSE_RCDATA;
    case TH_TAG_SVG:
    case TH_TAG_MATH:
        return is_html ? REPARSE_FOREIGN : 0;
    case TH_TAG_SELECT:
        return REPARSE_SELECT;
    default:
        return 0;
    }
}

/* reparse_below for a walk's root, kept without being judged: an element, or the document of a parsed str. */
static uint8_t reparse_below_root(const th_node *root) {
    return root->type == TH_NODE_ELEMENT ? reparse_below(reparsed_atom(root), root->ns == TH_NS_HTML) : 0;
}

/* The REPARSE_* bits of a walk position, read off the frame stack only for a <style> or a kept comment, so the walk
   carries nothing for them; defined after the frame types. */
static TH_NOINLINE uint8_t reparse_context(const th_node *root, const void *stack, Py_ssize_t depth, int balanced,
                                           const th_node *kept);

/* Keep, escape, strip, or remove one element according to the policy. parent_kept is
   1 when the element's parent is itself being kept; an allowlisted foreign (SVG/MathML)
   element is kept only then, so it never outlives its namespace context (e.g. an svg
   <a> must not survive into HTML as a live anchor when its <svg> is escaped). root,
   stack and depth locate the element for reparse_context. */
enum sanitize_action { SANITIZE_DONE, SANITIZE_KEEP_CHILDREN, SANITIZE_STRIP_CHILDREN, SANITIZE_ESCAPE_CHILDREN };

/* The tbody, tr, and colgroup the tree builder implies around table content. The source did not write their tags, so a
   policy that omits one unwraps it, keeping the content the source did write, in every mode. */
static int implied_table_wrapper(const th_node *element) {
    return (element->tag_flags & TH_ELEM_IMPLIED) &&
           (element->atom == TH_TAG_TBODY || element->atom == TH_TAG_TR || element->atom == TH_TAG_COLGROUP);
}

/* Record a disallowed element and pick its disposition: drop the whole subtree for a content-removal tag (e.g.
   script/style, so its text never leaks), in REMOVE mode (except for an implied table wrapper), or for foreign content
   under STRIP (unwrapping it would invite namespace confusion); otherwise strip or escape it once its children are
   done. An implied table wrapper is unwrapped under REMOVE and STRIP, where it never escapes: its end tag is the
   source's, so escaping would print it. `table_wrapper` is judged on the source tag, before a transform renames the
   element.
   Returns 0, or -1 on error. */
static TH_WALK_INLINE int dispose_disallowed(sanitizer *s, th_node *element, PyObject *tag, int table_wrapper,
                                             enum sanitize_action *action) {
    if (record_removed(s, tag, NULL, 0) < 0) { /* GCOVR_EXCL_BR_LINE: record only fails on alloc */
        return -1;                             /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int remove_content = PySet_Contains(s->remove_with_content, tag);
    if (remove_content < 0) { /* GCOVR_EXCL_BR_LINE: PySet_Contains never fails on a str key */
        return -1;            /* GCOVR_EXCL_LINE */
    }
    *action = SANITIZE_DONE;
    if (remove_content || (s->on_disallowed == ON_REMOVE && !table_wrapper) ||
        (s->on_disallowed == ON_STRIP && element->ns != TH_NS_HTML)) {
        th_node_remove(
            element); /* the whole subtree goes, hoisting nothing, so no nesting the balancer must re-examine */
    } else if (s->on_disallowed == ON_ESCAPE) {
        *action = SANITIZE_ESCAPE_CHILDREN;
    } else {
        *action = SANITIZE_STRIP_CHILDREN;
    }
    return 0;
}

static TH_WALK_INLINE int sanitize_element(sanitizer *s, th_node *element, int parent_kept, const th_node *root,
                                           const void *stack, Py_ssize_t depth, int balanced,
                                           enum sanitize_action *action) {
    int is_html = element->ns == TH_NS_HTML;
    PyObject *tag = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, element->text, element->text_len);
    if (tag == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int table_wrapper = implied_table_wrapper(element);
    if (is_html && PyDict_GET_SIZE(s->transform_tags) > 0) {
        if (apply_transform(s, element, &tag) < 0) { /* GCOVR_EXCL_BR_LINE: apply_transform only fails on allocation */
            Py_DECREF(tag);                          /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                               /* GCOVR_EXCL_LINE */
        }
    }
    /* an allowlisted element matches by its serialized name (a foreign element by
       e.g. "svg"/"foreignObject"); the unsafe-tag set still escapes scripting and
       raw-text elements in any namespace, and a foreign element also needs kept
       context so it stays inside real foreign markup. An HTML <style> is exempt from
       the unsafe-tag block: a policy that allowlists it keeps it with its body scrubbed
       against css_properties (like a `style` attribute), rather than dropping its CSS.
       The exemption ends where a reparse would not read the body as raw text (inside a
       textarea, an HTML svg or math, or for a parser without customizable select a
       select), so the scrubbed CSS would be live markup. */
    uint16_t atom = reparsed_atom(element);
    int style_element = atom == TH_TAG_STYLE && is_html;
    int allowed = ((is_unsafe_tag(atom) && !style_element) || is_unsafe_svg_animation(element))
                      ? 0
                      : PySet_Contains(s->tags, tag);
    /* USE_PROFILES: a policy enables the HTML, SVG, and MathML namespaces independently, so a whole namespace can be
       dropped regardless of the tag allowlist (an SVG-only policy keeps <svg> and drops <math>, or the reverse) */
    uint8_t ns = element->ns;
    if (th_tree_is_xml(s->tree) && !(s->allow_html && s->allow_svg && s->allow_mathml)) {
        if (s->xml) {
            Py_ssize_t len;
            const char *name = PyUnicode_AsUTF8AndSize(tag, &len);
            if (name == NULL) { /* GCOVR_EXCL_BR_LINE: XML names are valid Unicode */
                Py_DECREF(tag); /* GCOVR_EXCL_LINE: allocation failure */
                return -1;      /* GCOVR_EXCL_LINE: allocation failure */
            }
            const char *colon = memchr(name, ':', (size_t)len);
            uint8_t bound = TH_NS_HTML;
            /* GCOVR_EXCL_BR_START: resolving only fails on allocation failure */
            if (ns_scope_resolve(s, element, name, colon == NULL ? 0 : colon - name, &bound) < 0) {
                Py_DECREF(tag); /* GCOVR_EXCL_LINE: allocation failure */
                return -1;      /* GCOVR_EXCL_LINE: allocation failure */
            }
            /* GCOVR_EXCL_BR_STOP */
            if (bound != TH_NS_HTML) {
                ns = bound;
            }
        } else if (atom == TH_TAG_SVG || atom == TH_TAG_MATH) {
            ns = atom == TH_TAG_SVG ? TH_NS_SVG : TH_NS_MATHML;
        }
    }
    int ns_allowed = ns == TH_NS_HTML ? s->allow_html : ns == TH_NS_SVG ? s->allow_svg : s->allow_mathml;
    if (allowed > 0 && !ns_allowed) {
        allowed = 0;
    }
    /* CUSTOM_ELEMENT_HANDLING: a basic HTML custom element the caller's matcher admits is kept even when unlisted, and
       marked so sanitize_attributes vets its unlisted attributes with custom_attribute_check; the safety baseline still
       escapes an unsafe tag and drops event-handler and URL attributes, so the matcher decides names, never safety */
    int custom = 0;
    if (is_html && ns_allowed && !is_unsafe_tag(atom) && s->custom_element_check != Py_None) {
        custom = custom_element_kept(s, tag);
        if (custom < 0) { /* the matcher raised */
            Py_DECREF(tag);
            return -1;
        }
    }
    if (allowed == 0 && custom) {
        allowed = 1;
    }
    if (allowed > 0 && !is_html && !parent_kept) {
        allowed = 0;
    }
    /* defense in depth: a node whose namespace is unreachable from its parent's is a namespace-confusion mutation, not
       anything the parser produced, so drop it like any disallowed node even when the allowlist would admit its name */
    if (allowed > 0 && !namespace_reachable(s, element)) {
        allowed = 0;
    }
    /* checked last, so only an allowlisted <style> pays for the frame scan */
    if (allowed > 0 && style_element && reparse_context(root, stack, depth, balanced, NULL)) {
        allowed = 0;
    }
    int status = 0;
    *action = SANITIZE_DONE;
    if (allowed < 0) { /* GCOVR_EXCL_BR_LINE: PySet_Contains never fails on a str key */
        status = -1;   /* GCOVR_EXCL_LINE */
    } else if (allowed && style_element) {
        /* a kept <style> holds raw CSS, not child elements, so scrub its stylesheet body; the walk then finds only the
           one text child, but still passes through so the balancer judges the element like any other kept one */
        status = sanitize_attributes(s, element, tag, custom) < 0 ? -1 : sanitize_style_body(s, element);
        *action = SANITIZE_KEEP_CHILDREN;
    } else if (allowed) {
        if (sanitize_attributes(s, element, tag, custom) < 0) {
            status = -1;
        } else if (!is_html && !s->xml && th_foreign_breakout(s->tree, element, atom)) {
            status = dispose_disallowed(s, element, tag, table_wrapper, action);
        } else {
            *action = SANITIZE_KEEP_CHILDREN;
        }
    } else {
        status = dispose_disallowed(s, element, tag, table_wrapper, action);
    }
    Py_DECREF(tag);
    return status;
}

static int strip_text_templates(sanitizer *s, th_node *node) {
    if (node->text_len < 2) {
        return 0;
    }
    const Py_UCS4 *data = th_node_realize_text(s->tree, node);
    if (data == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t start = template_start(data, node->text_len);
    if (start == node->text_len) {
        return 0;
    }
    Py_UCS4 *out = PyMem_Malloc((size_t)node->text_len * sizeof(Py_UCS4));
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t out_len = strip_template_markers(data, node->text_len, out, start);
    int status = th_node_set_data(s->tree, node, out, out_len);
    PyMem_Free(out);
    return status;
}

/* Merge the run of adjacent text siblings starting at `first` into it, then strip its template markers, so a marker
   split across the run (`{` then `{x}}`) is seen whole. Returns 0, or -1 on error. */
static int strip_text_run(sanitizer *s, th_node *first) {
    if (first->next_sibling == NULL || first->next_sibling->type != TH_NODE_TEXT) {
        return strip_text_templates(s, first);
    }
    Py_ssize_t total = 0;
    for (th_node *node = first; node != NULL && node->type == TH_NODE_TEXT; node = node->next_sibling) {
        total += node->text_len;
    }
    Py_UCS4 *joined = PyMem_Malloc((size_t)total * sizeof(Py_UCS4));
    if (joined == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t len = 0;
    for (th_node *node = first; node != NULL && node->type == TH_NODE_TEXT; node = node->next_sibling) {
        const Py_UCS4 *data = th_node_realize_text(s->tree, node);
        if (data == NULL && node->text_len > 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
            PyMem_Free(joined);                   /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                            /* GCOVR_EXCL_LINE */
        }
        for (Py_ssize_t index = 0; index < node->text_len; index++) {
            joined[len++] = data[index];
        }
    }
    int status = th_node_set_data(s->tree, first, joined, len);
    PyMem_Free(joined);
    while (first->next_sibling != NULL && first->next_sibling->type == TH_NODE_TEXT) {
        th_node_remove(first->next_sibling);
    }
    return status < 0 ? -1 : strip_text_templates(s, first); /* GCOVR_EXCL_BR_LINE: set only fails on allocation */
}

/* SAFE_FOR_TEMPLATES runs once the walk has settled the tree: removing a comment or element, or unwrapping one, joins
   text the walk saw apart (`{<!---->{x}}` becomes `{{x}}`), and escaping an element adds its tag as text. Visit every
   text run in document order, without recursion. Returns 0, or -1 on error. */
static int strip_tree_templates(sanitizer *s, th_node *root) {
    th_node *node = root->first_child;
    while (node != NULL) {
        if (node->type == TH_NODE_TEXT) {
            if (strip_text_run(s, node) < 0) { /* GCOVR_EXCL_BR_LINE: only allocation failures reach this path */
                return -1;                     /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        } else if (node->type == TH_NODE_COMMENT) {
            if (strip_text_templates(s, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                           /* GCOVR_EXCL_LINE: allocation failure */
            }
        } else if (node->first_child != NULL) {
            node = node->first_child;
            continue;
        }
        while (node != root && node->next_sibling == NULL) {
            node = node->parent;
        }
        node = node == root ? NULL : node->next_sibling;
    }
    return 0;
}

/* Strip or escape an element whose children are done, moving them up in its place. Returns 0, or -1 on error. */
static int unwrap_element(sanitizer *s, th_node *element, enum sanitize_action action) {
    if (action == SANITIZE_STRIP_CHILDREN) {
        hoist_children(element);
        th_node_remove(element);
        return 0;
    }
    /* Escape deferred wrappers from the outside in. Each hoist then moves only the immediate children, never the
       accumulated text of every descendant. The opening and closing text need no further visit. */
    th_node *child = element->first_child;
    while (child != NULL) {
        TH_WORK_STEP();
        th_node *next = child->next_sibling;
        if (child->deferred_escape) {
            if (child->first_child != NULL) {
                next = child->first_child;
            }
            if (escape_element(s, child) < 0) { /* GCOVR_EXCL_BR_LINE: escape only fails on allocation */
                return -1;                      /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
        child = next;
    }
    return escape_element(s, element);
}

/* What the balancer's ancestor scans would find above a child of `parent`, one bit per scan, so the walk judges each
   element with mask tests and derives a child's bits from its parent's instead of rescanning. `parent` is the element
   the child will sit under once every escaped or unwrapped ancestor between them is gone. */
enum balance_bit {
    CONTEXT_LIST_ITEM = 1u << 0,     /* balancer_autocloses_item reaches an li */
    CONTEXT_DEFINITION = 1u << 1,    /* ... reaches a dd or dt */
    CONTEXT_PARAGRAPH = 1u << 2,     /* balancer_block_closes_open_p reaches a p */
    CONTEXT_OPTION = 1u << 3,        /* balancer_option_autocloses reaches an option */
    CONTEXT_OPTION_GROUP = 1u << 4,  /* ... reaches an option or optgroup */
    CONTEXT_SELECT = 1u << 5,        /* balancer_in_scope finds a select */
    CONTEXT_BUTTON = 1u << 6,        /* ... a button */
    CONTEXT_RUBY = 1u << 7,          /* ... a ruby */
    CONTEXT_FORM = 1u << 8,          /* balancer_form_dropped finds a form */
    CONTEXT_LINK = 1u << 9,          /* balancer_formatting_reopens reaches an a */
    CONTEXT_NOBR = 1u << 10,         /* ... a nobr */
    CONTEXT_IN_ROW = 1u << 11,       /* balancer_table_part_orphaned finds a cell's row */
    CONTEXT_IN_ROW_GROUP = 1u << 12, /* ... a row's row group */
    CONTEXT_IN_TABLE = 1u << 13,     /* ... a section's table */
    CONTEXT_TABLE_PARENT = 1u << 14, /* the parent is a table context (balancer_is_table_context) */
    CONTEXT_FOSTERS = 1u << 15,      /* the parent fosters content out (balancer_fosters_from) */
    CONTEXT_DETACHED = 1u << 16,     /* a kept ancestor is escaped, so the tree still holds what the bits skip */
    CONTEXT_PENDING = 1u << 17,      /* not derived from the parent's yet, since only an element child reads them */
    CONTEXT_PARENT_GONE = 1u << 18,  /* the parent in the tree is escaped or unwrapped: the parent the balancer judges
                                        against is the nearest kept ancestor still standing */
    /* The walk's region, carried in the same word. Every ancestor kept (neither bit): a verdict holds, so an unstable
       element is escaped after its children. */
    CONTEXT_RECORD = 1u << 19, /* under a disallowed non-barrier element: its unwrap re-checks only the hoisted range
                                  itself, so record verdicts, judged as if it were gone, and apply them once the unwrap
                                  has settled */
    CONTEXT_QUIET = 1u << 20,  /* under a disallowed barrier, whose deep settle balances the whole range, or under a
                                  table part, whose foster parenting and implied wrappers need its final children:
                                  balanced afterward */
    /* Rule bits, past the context bits in the same word: the checks balancer_rule asks for beyond a context bit it
       must not meet. */
    RULE_HEADING = 1u << 21,         /* a heading under a heading parent */
    RULE_IMPLIED_SELECT = 1u << 22,  /* generates implied end tags with a select in scope */
    RULE_IMPLIED_RUBY = 1u << 23,    /* ... with a ruby in scope */
    RULE_SPARES_OPTGROUP = 1u << 24, /* ... except over an optgroup parent */
    RULE_SPARES_RTC = 1u << 25,      /* ... except over an rtc parent */
    RULE_CELL = 1u << 26,            /* a table part orphaned without a row */
    RULE_ROW = 1u << 27,             /* ... without a row group */
    RULE_SECTION = 1u << 28,         /* ... without a table */
    RULE_DEFERS = 1u << 29,          /* a table part, which balancer_defers leaves to its post-order */
    RULE_REPARSED = 1u << 30,        /* no atom: the rules read the name a reparse lowercases */
    RULE_SHAPES = 1u << 31,          /* an atom balancer_child_bits sets or clears bits for */
    RULE_IMPLIED_END = RULE_IMPLIED_SELECT | RULE_IMPLIED_RUBY,
    RULE_BEYOND_BITS = RULE_HEADING | RULE_IMPLIED_END | RULE_CELL | RULE_ROW | RULE_SECTION | RULE_REPARSED,
};

typedef struct {
    const th_node *parent;
    uint32_t bits;
} balance_context;

/* The parse-stability balancer's predicates, defined below; settle_hoisted applies them to each edited range inline. */
static int balancer_structurally_unstable(const th_node *element);
static int balancer_table_text_fostered(sanitizer *s, th_node *text);
static int balancer_normalize_table_children(sanitizer *s, th_node *container, th_node *before, th_node *stop);
static int balancer_fosters_from(const th_node *parent);
static const th_node *balancer_table_around(const th_node *parent);
static int balance_subtree(sanitizer *s, th_node *root, int foster);
static uint32_t balancer_child_bits(const th_node *element, uint32_t outer);
static uint32_t balancer_rule(uint16_t atom);
static int balancer_structurally_unstable_in(const th_node *element, balance_context context, uint32_t rule);
static int balancer_context_breaks(const th_node *element, balance_context context, uint32_t rule);
static int balancer_defers(const th_node *element, uint32_t rule);
static int balance_range(sanitizer *s, th_node *first, th_node *stop, balance_context context);

/* Every ancestor scan the balancer mirrors (list-item and open-p closing, option/select scope, the formatting markers,
   table structure, namespace) stops at a foreign or an HTML special element, so unwrapping any other element changes
   only its children's parent, never what a deeper descendant's scan reaches. */
static int balancer_barrier(const th_node *element) {
    return element->ns != TH_NS_HTML || (element->tag_flags & TH_TAG_SPECIAL) != 0;
}

/* settle_hoisted's re-check of the nodes between `before` and `stop` under `parent`. `deep` balances each kept
   element's subtree too, `foster` moves table text out of the range, and `subtree_foster` lets those subtrees foster
   theirs. Returns 0, or -1 on error. */
static TH_WALK_INLINE int settle_range(sanitizer *s, th_node *parent, th_node *before, th_node *stop, int balance,
                                       int deep, int foster, int subtree_foster) {
    th_node *cursor = before == NULL ? parent->first_child : before->next_sibling;
    while (cursor != stop) {
        if (cursor->type != TH_NODE_ELEMENT) {
            if (foster && cursor->type == TH_NODE_TEXT) {
                th_node *after = cursor->next_sibling; /* fostering moves cursor out of the range: capture its place */
                int fostered = balancer_table_text_fostered(s, cursor);
                if (fostered < 0) { /* GCOVR_EXCL_BR_LINE: foster only fails on allocation */
                    return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                cursor = fostered ? after : cursor->next_sibling;
                continue;
            }
            cursor = cursor->next_sibling;
            continue;
        }
        int reachable = namespace_reachable(s, cursor);
        if (reachable && !(balance && balancer_structurally_unstable(cursor))) {
            if (deep) {
                if (balance_subtree(s, cursor, subtree_foster) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
                    return -1;                                        /* GCOVR_EXCL_LINE: allocation-failure path */
                }
            }
            cursor = cursor->next_sibling;
            continue;
        }
        th_node *resume_before = cursor->prev_sibling;
        s->balance_edited = 1;
        if (!reachable) {
            /* a namespace-confused node is disposed per the policy (escape/strip/remove), not just escaped */
            PyObject *tag = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, cursor->text, cursor->text_len);
            if (tag == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            enum sanitize_action action;
            int status = dispose_disallowed(s, cursor, tag, implied_table_wrapper(cursor), &action);
            Py_DECREF(tag);
            if (status == 0 && action != SANITIZE_DONE) { /* GCOVR_EXCL_BR_LINE: dispose only fails on allocation */
                status = unwrap_element(s, cursor, action);
            }
            if (status < 0) { /* GCOVR_EXCL_BR_LINE: only allocation failures reach this path */
                return -1;    /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        } else if (escape_element(s, cursor) < 0) { /* GCOVR_EXCL_BR_LINE: escape only fails on allocation */
            return -1;                              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        /* the disposed/escaped node's hoisted children (and an escaped start tag) take its place, so re-scan from there
         */
        cursor = resume_before != NULL ? resume_before->next_sibling : parent->first_child;
    }
    return 0;
}

/* settle_range for a barrier hoisted straight into a table context, which the walk rarely meets, so it stays out of
   line. Returns 0, or -1 on error. */
static TH_NOINLINE int settle_table_range(sanitizer *s, th_node *parent, th_node *before, th_node *stop,
                                          int (*unwrap_pending)(const void *, Py_ssize_t, const th_node *),
                                          const void *frames, Py_ssize_t depth) {
    const th_node *table = balancer_table_around(parent);
    /* with no table to foster before, nothing moves, and the range's own nested tables still foster */
    int foster = table == NULL || !unwrap_pending(frames, depth, table);
    /* only the hoisted range: a run reaching past it would move `before` or `stop`, the walk's place in the tree */
    if (balancer_normalize_table_children(s, parent, before, stop) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
        return -1;                                                        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return settle_range(s, parent, before, stop, 1, 1, foster, foster);
}

/* The walk validated each child against the parent it was parsed under, but unwrapping that parent moved the children
   into the grandparent: an HTML <style> hoisted out of an escaped svg <desc> now sits directly under <svg>, where a
   reparse reads its body as markup. Re-check every node between `before` (NULL for the parent's start) and `stop`
   against its new parent: dispose a namespace-confused element per the policy and, for HTML output, escape a
   structurally unstable one to inert text. When the `unwrapped` element (detached, but its fields intact) was a
   barrier, the hoist can also expose deeper descendants, or leave orphan rows or table text under a table context (only
   a barrier sits directly in one; the parser fosters anything else out), so the range is balanced in depth. An element
   escaped here after a non-barrier unwrap broke a parent rule (a heading under a heading), and that parent stops the
   same scans the escaped element did, so the depth stays as the unwrapped element set it. An escaped or unwrapped
   node's own children land in the same range, so the scan resumes just before it and checks them in turn, without
   recursion. Table text waits to foster while `unwrap_pending` reports an element between `parent` and its table that
   the walk unwraps later: that element's escaped tags precede and follow this range in document order, and its own
   settle fosters the whole range after them. XML output round-trips through parse_xml and takes only the namespace
   check. Returns 0, or -1 on error. */
static TH_WALK_INLINE int settle_hoisted(sanitizer *s, th_node *parent, th_node *before, th_node *stop,
                                         const th_node *unwrapped,
                                         int (*unwrap_pending)(const void *, Py_ssize_t, const th_node *),
                                         const void *frames, Py_ssize_t depth) {
    int balance = !s->xml;
    int deep = balance && balancer_barrier(unwrapped);
    if (deep && balancer_fosters_from(parent)) {
        return settle_table_range(s, parent, before, stop, unwrap_pending, frames, depth);
    }
    return settle_range(s, parent, before, stop, balance, deep, 0, 1);
}

/* The balancing work an element's frame leaves for its post-order step. */
enum balance_role {
    ROLE_NONE,
    ROLE_RECORDED,      /* a kept element recorded in a CONTEXT_RECORD verdict, escaped once the region settles */
    ROLE_ESCAPE,        /* a kept element the output would not re-parse in place */
    ROLE_TABLE,         /* a table part whose subtree is balanced once it is walked */
    ROLE_BARRIER_RANGE, /* the outermost disallowed element, a barrier: its deep settle balances what it hoists */
    ROLE_RECORD_RANGE,  /* the outermost disallowed element, not a barrier: apply the verdicts recorded below it */
};

/* sanitize_frame for the balanced walk, which also keeps the context and the balancing work per level. */
typedef struct {
    th_node *element;
    th_node *next;
    uint32_t context_bits; /* the context bits, region included, the element and its siblings sit in */
    uint8_t action;        /* enum sanitize_action */
    uint8_t parent_kept;   /* whether the element's own parent is kept */
    uint8_t role;          /* enum balance_role */
} balanced_frame;

/* The balancing state a walk keeps apart from its context bits, read only off the common path. */
typedef struct {
    const th_node *root;
    th_node **verdicts; /* the escapes a CONTEXT_RECORD region recorded */
    Py_ssize_t verdict_count;
    Py_ssize_t verdict_capacity;
    int spoiled;  /* the CONTEXT_RECORD region holds a table part, so its verdicts cannot stand */
    int deferred; /* an unwrap skipped its settle, so the whole tree takes one balancing pass after the walk */
} balance_walk;

/* balance_enter's result on an allocation failure: no context word sets every bit. */
#define BALANCE_FAILED UINT32_MAX

static void *grow_one(void *items, Py_ssize_t *capacity, size_t size);
static inline int balancer_passes(const th_node *element, uint32_t bits, uint32_t rule);
static inline int balancer_shapes_context(const th_node *element, uint32_t rule);
static TH_NOINLINE uint32_t balance_enter(sanitizer *s, balance_walk *walk, balanced_frame *frames, Py_ssize_t depth,
                                          uint32_t rule);
static inline int balance_leave(sanitizer *s, balance_walk *walk, const balanced_frame *frames, Py_ssize_t depth,
                                th_node *parent, th_node *before);
static int balancer_unstable_in_walk(sanitizer *s, const th_node *element, uint32_t bits, uint32_t rule,
                                     const balanced_frame *frames, Py_ssize_t depth, const th_node *root);
static const th_node *balancer_view_parent(const balanced_frame *frames, Py_ssize_t depth, const th_node *root);
static TH_NOINLINE int balance_hoisted_range(sanitizer *s, const balance_walk *walk, const balanced_frame *frames,
                                             Py_ssize_t depth, th_node *parent, th_node *before);
static TH_NOINLINE int balance_walked_table(sanitizer *s, const balance_walk *walk, const balanced_frame *frames,
                                            Py_ssize_t depth);

typedef struct {
    th_node *element;
    th_node *next;
    enum sanitize_action action;
    int parent_kept;
    Py_ssize_t ns_mark; /* the namespace declarations in scope before the element's own */
} sanitize_frame;

/* The frames hold the walk's position's ancestors below its root, and `kept` is a kept element whose leaves are handled
   before it takes a frame. The bits stay set below an element the balancer escapes later, which over-approximates. */
static TH_NOINLINE uint8_t reparse_context(const th_node *root, const void *stack, Py_ssize_t depth, int balanced,
                                           const th_node *kept) {
    uint8_t bits = reparse_below_root(root);
    for (Py_ssize_t index = 0; index < depth; index++) {
        const th_node *element =
            balanced ? ((const balanced_frame *)stack)[index].element : ((const sanitize_frame *)stack)[index].element;
        int action = balanced ? ((const balanced_frame *)stack)[index].action
                              : (int)((const sanitize_frame *)stack)[index].action;
        if (action == SANITIZE_KEEP_CHILDREN) {
            bits |= reparse_below(reparsed_atom(element), element->ns == TH_NS_HTML);
        }
    }
    if (kept != NULL) {
        bits |= reparse_below(reparsed_atom(kept), kept->ns == TH_NS_HTML);
    }
    return bits;
}

/* Whether a frame from the top one, the parent of the range an unwrap just hoisted, down to the `table` that range's
   text fosters before still waits for its own unwrap. The table has a parent, so it is one of the frames: the walk's
   root is either the document or a detached node. */
static int plain_unwrap_pending(const void *stack, Py_ssize_t depth, const th_node *table) {
    const sanitize_frame *frames = stack;
    Py_ssize_t index = depth;
    do {
        if (frames[--index].action != SANITIZE_KEEP_CHILDREN) {
            return 1;
        }
    } while (frames[index].element != table);
    return 0;
}

static int balanced_unwrap_pending(const void *stack, Py_ssize_t depth, const th_node *table) {
    const balanced_frame *frames = stack;
    Py_ssize_t index = depth;
    do {
        if (frames[--index].action != SANITIZE_KEEP_CHILDREN) {
            return 1;
        }
    } while (frames[index].element != table);
    return 0;
}

/* Kept elements can need a fresh namespace check at each unwrap. Unlike the parser, parse_xml and hand-built
   trees have no depth cap. */
#define SANITIZE_MAX_UNWRAP_DEPTH ((Py_ssize_t)3 * TH_MAX_TREE_DEPTH)

/* Count one more open element awaiting its unwrap. Returns 0, or -1 with RecursionError set past the limit. */
static int unwrap_depth_enter(Py_ssize_t *unwrapping) {
    if (++*unwrapping <= SANITIZE_MAX_UNWRAP_DEPTH) {
        return 0;
    }
    PyErr_Format(PyExc_RecursionError, "sanitize does not support more than %zd nested disallowed elements",
                 SANITIZE_MAX_UNWRAP_DEPTH);
    return -1;
}

static int defer_escape(th_node *element, enum sanitize_action action, int parent_kept) {
    /* Only leaves can skip the intermediate parent checks. Table contexts can move even text out of the range. */
    if (action != SANITIZE_ESCAPE_CHILDREN || parent_kept || balancer_fosters_from(element->parent)) {
        return 0;
    }
    for (th_node *child = element->first_child; child != NULL; child = child->next_sibling) {
        TH_WORK_STEP();
        if (child->type == TH_NODE_ELEMENT && !child->deferred_escape) {
            return 0;
        }
    }
    element->deferred_escape = 1;
    return 1;
}

/* Walk descendants with an explicit stack. A frame keeps the post-order strip/escape action and the sibling that
   follows the element, so mutations cannot invalidate traversal state. */
static int sanitize_children(sanitizer *s, th_node *parent, int parent_kept) {
    sanitize_frame *frames = NULL;
    Py_ssize_t depth = 0;
    Py_ssize_t capacity = 0;
    Py_ssize_t unwrapping = 0;
    th_node *child = parent->first_child;
    for (;;) {
        if (child == NULL) {
            if (depth == 0) {
                PyMem_Free(frames);
                return 0;
            }
            sanitize_frame frame = frames[--depth];
            ns_scope_leave(s, frame.ns_mark);
            if (frame.action != SANITIZE_KEEP_CHILDREN) {
                th_node *grandparent = frame.element->parent;
                th_node *before = frame.element->prev_sibling;
                /* Bound repeated deep settles; the final pass balances their hoisted descendants once. */
                int defer_balance = depth >= 32 && !balancer_fosters_from(grandparent);
                s->balance_edited |= defer_balance;
                unwrapping--;
                if (!defer_escape(frame.element, frame.action, frame.parent_kept)) {
                    /* GCOVR_EXCL_BR_START: unwrapping and settling only fail on allocation */
                    if (unwrap_element(s, frame.element, frame.action) < 0 ||
                        (defer_balance ? settle_range(s, grandparent, before, frame.next, 0, 0, 0, 0)
                                       : settle_hoisted(s, grandparent, before, frame.next, frame.element,
                                                        plain_unwrap_pending, frames, depth)) < 0) {
                        PyMem_Free(frames); /* GCOVR_EXCL_LINE: allocation-failure cleanup */
                        return -1;          /* GCOVR_EXCL_LINE: allocation-failure path */
                    }
                    /* GCOVR_EXCL_BR_STOP */
                }
            }
            parent_kept = frame.parent_kept;
            child = frame.next;
            continue;
        }
        th_node *next = child->next_sibling;
        if (child->type == TH_NODE_ELEMENT) {
            enum sanitize_action action;
            if (sanitize_element(s, child, parent_kept, parent, frames, depth, 0, &action) < 0) {
                PyMem_Free(frames);
                return -1;
            }
            if (action != SANITIZE_DONE) {
                if (action != SANITIZE_KEEP_CHILDREN && unwrap_depth_enter(&unwrapping) < 0) {
                    PyMem_Free(frames);
                    return -1;
                }
                if (depth == capacity) {
                    size_t grown;
                    size_t bytes;
                    int fits =
                        th_grow_cap((size_t)depth + 1, (size_t)capacity, 16, sizeof(sanitize_frame), &grown, &bytes);
                    if (!fits) {            /* GCOVR_EXCL_BR_LINE: no representable tree can overflow size_t here */
                        PyMem_Free(frames); /* GCOVR_EXCL_LINE: size-overflow path */
                        PyErr_NoMemory();   /* GCOVR_EXCL_LINE: size-overflow path */
                        return -1;          /* GCOVR_EXCL_LINE: size-overflow path */
                    }
                    sanitize_frame *resized = PyMem_Realloc(frames, bytes);
                    if (resized == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                        PyMem_Free(frames); /* GCOVR_EXCL_LINE: allocation-failure path */
                        PyErr_NoMemory();   /* GCOVR_EXCL_LINE: allocation-failure path */
                        return -1;          /* GCOVR_EXCL_LINE: allocation-failure path */
                    }
                    frames = resized;
                    capacity = (Py_ssize_t)grown;
                }
                frames[depth++] = (sanitize_frame){child, next, action, parent_kept, s->ns_decl_count};
                /* GCOVR_EXCL_BR_START: entering only fails on allocation failure */
                if (s->ns_scope && ns_scope_enter(s, child) < 0) {
                    PyMem_Free(frames); /* GCOVR_EXCL_LINE: allocation-failure path */
                    return -1;          /* GCOVR_EXCL_LINE */
                }
                /* GCOVR_EXCL_BR_STOP */
                parent_kept = action == SANITIZE_KEEP_CHILDREN;
                child = child->first_child;
                continue;
            }
        } else if (child->type == TH_NODE_COMMENT) {
            if (s->strip_comments || (reparse_context(parent, frames, depth, 0, NULL) & REPARSE_RCDATA)) {
                th_node_remove(child); /* dropping a leaf joins no nesting, so the balancer need not revisit here */
            }
        } else if (child->type != TH_NODE_TEXT) {
            th_node_remove(child); /* doctype, processing instruction, CDATA: never valid in a sanitized fragment */
        }
        child = next;
    }
}

/* A non-element node has nothing below it to walk: drop a comment when the policy strips them or a reparse would read
   it as a textarea's text, and anything but text, which never belongs in a sanitized fragment. A dropped leaf joins no
   nesting, so the balancer need not revisit it. */
static inline void sanitize_leaf(const sanitizer *s, th_node *node, const th_node *root, const balanced_frame *frames,
                                 Py_ssize_t depth, const th_node *kept) {
    if (node->type != TH_NODE_TEXT && (node->type != TH_NODE_COMMENT || s->strip_comments ||
                                       (reparse_context(root, frames, depth, 1, kept) & REPARSE_RCDATA))) {
        th_node_remove(node); /* comment, doctype, processing instruction, CDATA */
    }
}

/* sanitize_children for HTML output that must also come out parse-stable. It judges each kept element as it reaches it,
   wherever the tree around it is already final (see CONTEXT_RECORD and CONTEXT_QUIET): the balancer reads the finished
   tree top-down, the order the walk reaches it in. A walk of its own, so the plain walk carries none of this; both
   inline sanitize_element. An unwrap too deep to settle in place leaves its range to one balance_subtree pass over the
   finished tree. Returns 0, or -1 on error. */
static int sanitize_balanced_children(sanitizer *s, th_node *root) {
    balanced_frame *frames = NULL;
    Py_ssize_t depth = 0;
    Py_ssize_t capacity = 0;
    balance_walk walk = {root, NULL, 0, 0, 0, 0};
    uint32_t bits = balancer_child_bits(root, 0);
    int parent_kept = 1; /* the root is kept context */
    Py_ssize_t unwrapping = 0;
    th_node *child = root->first_child;
    for (;;) {
        if (child == NULL) {
            if (depth == 0) {
                PyMem_Free(frames);
                PyMem_Free(walk.verdicts);
                return walk.deferred ? balance_subtree(s, root, 1) : 0;
            }
            /* nothing below pushes, so the frame stays in place while its post-order work runs */
            const balanced_frame *frame = &frames[--depth];
            int status = 0;
            th_node *grandparent = NULL;
            th_node *before = NULL;
            if (frame->action != SANITIZE_KEEP_CHILDREN) {
                grandparent = frame->element->parent;
                before = frame->element->prev_sibling;
                /* Bound repeated deep settles, as sanitize_children does; the final pass balances their hoisted
                   descendants once. */
                int defer_balance = depth >= 32 && !balancer_fosters_from(grandparent);
                s->balance_edited |= defer_balance;
                walk.deferred |= defer_balance;
                unwrapping--;
                if (!defer_escape(frame->element, frame->action, frame->parent_kept)) {
                    status = unwrap_element(s, frame->element, frame->action);
                    if (status == 0) { /* GCOVR_EXCL_BR_LINE: unwrapping and settling only fail on allocation */
                        status = defer_balance ? settle_range(s, grandparent, before, frame->next, 0, 0, 0, 0)
                                               : settle_hoisted(s, grandparent, before, frame->next, frame->element,
                                                                balanced_unwrap_pending, frames, depth);
                    }
                }
            }
            if (frame->role > ROLE_RECORDED) {
                if (status == 0) { /* GCOVR_EXCL_BR_LINE: unwrapping and settling only fail on allocation */
                    status = balance_leave(s, &walk, frames, depth, grandparent, before);
                }
            }
            if (status < 0) {              /* GCOVR_EXCL_BR_LINE: balancing only fails on allocation */
                PyMem_Free(frames);        /* GCOVR_EXCL_LINE: allocation-failure cleanup */
                PyMem_Free(walk.verdicts); /* GCOVR_EXCL_LINE */
                return -1;                 /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            bits = frame->context_bits;
            parent_kept = frame->parent_kept;
            child = frame->next;
            continue;
        }
        th_node *next = child->next_sibling;
        if (child->type != TH_NODE_ELEMENT) {
            sanitize_leaf(s, child, root, frames, depth, NULL);
            child = next;
            continue;
        }
        enum sanitize_action action;
        if (sanitize_element(s, child, parent_kept, root, frames, depth, 1, &action) < 0) {
            PyMem_Free(frames);
            PyMem_Free(walk.verdicts);
            return -1;
        }
        if (action == SANITIZE_DONE) {
            child = next;
            continue;
        }
        if (action != SANITIZE_KEEP_CHILDREN && unwrap_depth_enter(&unwrapping) < 0) {
            PyMem_Free(frames);
            PyMem_Free(walk.verdicts);
            return -1;
        }
        if (bits & CONTEXT_PENDING) {
            /* the parent deferred them: its frame, on top, holds the bits the parent sits in */
            bits = balancer_child_bits(frames[depth - 1].element, frames[depth - 1].context_bits);
        }
        uint32_t rule = 0;
        int settled = action == SANITIZE_KEEP_CHILDREN &&
                      ((bits & CONTEXT_QUIET) || balancer_passes(child, bits, rule = balancer_rule(child->atom)));
        th_node *first_element = child->first_child;
        if (settled) {
            /* a kept element the balancer passes has no post-order step, so its leading leaf children are handled here
               and it takes a frame only when an element child follows */
            while (first_element != NULL && first_element->type != TH_NODE_ELEMENT) {
                th_node *following = first_element->next_sibling;
                sanitize_leaf(s, first_element, root, frames, depth, child);
                first_element = following;
            }
            if (first_element == NULL) {
                child = next;
                continue;
            }
        }
        if (depth == capacity) {
            balanced_frame *grown = grow_one(frames, &capacity, sizeof *frames);
            if (grown == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
                PyMem_Free(frames);        /* GCOVR_EXCL_LINE: allocation-failure path */
                PyMem_Free(walk.verdicts); /* GCOVR_EXCL_LINE */
                return -1;                 /* GCOVR_EXCL_LINE */
            }
            frames = grown;
        }
        balanced_frame *frame = &frames[depth++];
        *frame = (balanced_frame){child, next, bits, (uint8_t)action, (uint8_t)parent_kept, ROLE_NONE};
        parent_kept = action == SANITIZE_KEEP_CHILDREN;
        if (settled) {
            if (!(bits & CONTEXT_QUIET) && balancer_shapes_context(child, rule)) {
                bits = (bits & CONTEXT_RECORD) | CONTEXT_PENDING;
            }
        } else if (action != SANITIZE_KEEP_CHILDREN) {
            if (!(bits & CONTEXT_QUIET)) {
                /* a disallowed element goes, so its children keep its bits, as if already hoisted */
                if (!(bits & CONTEXT_RECORD)) {
                    int barrier = balancer_barrier(child);
                    frame->role = barrier ? ROLE_BARRIER_RANGE : ROLE_RECORD_RANGE;
                    bits |= barrier ? CONTEXT_QUIET : CONTEXT_RECORD;
                    walk.spoiled = 0;
                    s->balance_edited = 0;
                }
                bits |= CONTEXT_PARENT_GONE;
            }
        } else {
            bits = balance_enter(s, &walk, frames, depth, rule);
            if (bits == BALANCE_FAILED) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
                PyMem_Free(frames);        /* GCOVR_EXCL_LINE: allocation-failure path */
                PyMem_Free(walk.verdicts); /* GCOVR_EXCL_LINE */
                return -1;                 /* GCOVR_EXCL_LINE */
            }
        }
        child = first_element;
    }
}

/* Grow the full buffer `items` of `*capacity` `size`-byte items to hold one more. Returns the buffer to use, or NULL
   with MemoryError set, leaving `items` to the caller to free. */
static void *grow_one(void *items, Py_ssize_t *capacity, size_t size) {
    size_t grown;
    size_t bytes;
    if (!th_grow_cap((size_t)*capacity + 1, (size_t)*capacity, 16, size, &grown, &bytes)) { /* GCOVR_EXCL_BR_LINE */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: no representable tree can overflow size_t here */
    }
    void *resized = PyMem_Realloc(items, bytes);
    if (resized == NULL) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    *capacity = (Py_ssize_t)grown;
    return resized;
}

/* Whether a kept element in `bits` passes the balancer on its atom's `rule` alone: an HTML element, outside a table
   context, under the parent it stands in, with no rule the context sets off and no table part to defer. Most elements
   settle here, inside the walk's loop. */
static inline int balancer_passes(const th_node *element, uint32_t bits, uint32_t rule) {
    return !(bits & (CONTEXT_FOSTERS | CONTEXT_PARENT_GONE)) && element->ns == TH_NS_HTML &&
           !(rule & (bits | RULE_BEYOND_BITS | RULE_DEFERS));
}

/* Whether balancer_child_bits gives a child of this HTML element different bits from its own: any element its switch
   names, a scoping one, and a special one other than address and div (p is in the switch). The rest pass their bits
   down untouched, so the walk need not derive them. */
static inline int balancer_shapes_context(const th_node *element, uint32_t rule) {
    return (rule & RULE_SHAPES) || (element->tag_flags & TH_TAG_SCOPING) ||
           ((element->tag_flags & TH_TAG_SPECIAL) && element->atom != TH_TAG_ADDRESS && element->atom != TH_TAG_DIV);
}

/* Judge the kept element just pushed on frames[depth - 1], which balancer_passes did not settle: record its role.
   Returns the bits its children sit in, or BALANCE_FAILED. */
static TH_NOINLINE uint32_t balance_enter(sanitizer *s, balance_walk *walk, balanced_frame *frames, Py_ssize_t depth,
                                          uint32_t rule) {
    balanced_frame *frame = &frames[depth - 1];
    th_node *element = frame->element;
    uint32_t bits = frame->context_bits;
    if (balancer_defers(element, rule)) {
        frame->role = bits & CONTEXT_RECORD ? ROLE_NONE : ROLE_TABLE;
        walk->spoiled |= (bits & CONTEXT_RECORD) != 0;
        return bits | CONTEXT_QUIET;
    }
    if (!balancer_unstable_in_walk(s, element, bits, rule, frames, depth - 1, walk->root)) {
        return (bits & CONTEXT_RECORD) | CONTEXT_PENDING;
    }
    if (!(bits & CONTEXT_RECORD)) {
        frame->role = ROLE_ESCAPE;
        return bits | CONTEXT_PARENT_GONE | CONTEXT_DETACHED; /* an escaped element's children keep its bits */
    }
    frame->role = ROLE_RECORDED;
    if (walk->verdict_count == walk->verdict_capacity) {
        th_node **grown = grow_one(walk->verdicts, &walk->verdict_capacity, sizeof *walk->verdicts);
        if (grown == NULL) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return BALANCE_FAILED; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        walk->verdicts = grown;
    }
    walk->verdicts[walk->verdict_count++] = element;
    return bits | CONTEXT_PARENT_GONE | CONTEXT_DETACHED;
}

/* Whether the walk must escape a kept `element` that sits in `bits`: balancer_context_breaks, plus the namespace check
   when the element's parent goes, so it lands under a different one. */
static int balancer_unstable_in_walk(sanitizer *s, const th_node *element, uint32_t bits, uint32_t rule,
                                     const balanced_frame *frames, Py_ssize_t depth, const th_node *root) {
    if (!(bits & CONTEXT_PARENT_GONE)) {
        return balancer_context_breaks(element, (balance_context){element->parent, bits}, rule);
    }
    const th_node *parent = balancer_view_parent(frames, depth, root);
    return !namespace_reachable_under(s, element, parent) ||
           balancer_context_breaks(element, (balance_context){parent, bits}, rule);
}

/* The parent the balancer judges a child of the element on frames[depth - 1] against: the nearest ancestor that stays
   in the output, skipping the disallowed ones the walk unwraps and the kept ones it escapes, else the walk's root. */
static const th_node *balancer_view_parent(const balanced_frame *frames, Py_ssize_t depth, const th_node *root) {
    while (depth > 0) {
        const balanced_frame *frame = &frames[--depth];
        if (frame->action == SANITIZE_KEEP_CHILDREN && frame->role != ROLE_ESCAPE && frame->role != ROLE_RECORDED) {
            return frame->element;
        }
    }
    return root;
}

/* Run the balancing work (its role) the frame just popped off frames[depth] left. A disallowed element's `parent` and
   `before` are where it stood before its unwrap. A barrier's deep settle already balanced its range against the tree's
   real ancestors, which are the balancer's own unless an escaped ancestor still stands in the tree. A non-barrier
   unwrap re-checked only the range's top level, and the walk recorded the verdicts below it, which hold unless a settle
   edited the region or a table part in it needs its own pass. Otherwise the range balances afresh. Returns 0, or -1 on
   error. */
static inline int balance_leave(sanitizer *s, balance_walk *walk, const balanced_frame *frames, Py_ssize_t depth,
                                th_node *parent, th_node *before) {
    const balanced_frame *frame = &frames[depth];
    switch (frame->role) {
    case ROLE_ESCAPE:
        return escape_element(s, frame->element);
    case ROLE_TABLE:
        return balance_walked_table(s, walk, frames, depth);
    case ROLE_BARRIER_RANGE:
        return frame->context_bits & CONTEXT_DETACHED ? balance_hoisted_range(s, walk, frames, depth, parent, before)
                                                      : 0;
    default: /* ROLE_RECORD_RANGE */
        break;
    }
    Py_ssize_t verdict_count = walk->verdict_count;
    walk->verdict_count = 0;
    if (walk->spoiled || s->balance_edited) {
        return balance_hoisted_range(s, walk, frames, depth, parent, before);
    }
    for (Py_ssize_t index = 0; index < verdict_count; index++) {
        if (escape_element(s, walk->verdicts[index]) < 0) { /* GCOVR_EXCL_BR_LINE: escape only fails on allocation */
            return -1;                                      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    return 0;
}

/* balance_range over what unwrapping the disallowed element popped off frames[depth] hoisted between `before` and its
   next sibling under `parent`. Returns 0, or -1 on error. */
static TH_NOINLINE int balance_hoisted_range(sanitizer *s, const balance_walk *walk, const balanced_frame *frames,
                                             Py_ssize_t depth, th_node *parent, th_node *before) {
    const balanced_frame *frame = &frames[depth];
    balance_context context = {balancer_view_parent(frames, depth, walk->root), frame->context_bits};
    return balance_range(s, before != NULL ? before->next_sibling : parent->first_child, frame->next, context);
}

/* balance_range over the table part popped off frames[depth], now that the walk has settled its subtree. Returns 0, or
   -1 on error. */
static TH_NOINLINE int balance_walked_table(sanitizer *s, const balance_walk *walk, const balanced_frame *frames,
                                            Py_ssize_t depth) {
    const balanced_frame *frame = &frames[depth];
    balance_context context = {balancer_view_parent(frames, depth, walk->root), frame->context_bits};
    return balance_range(s, frame->element, frame->element->next_sibling, context);
}

/* Parse-stability balancer.

   The allowlist walk judges safety on the parsed tree, but HTML has no end tags in its abstract syntax: the serializer
   emits only start tags and text, and a browser re-parsing that output runs the tree-construction rules again. Those
   rules rewrite some kept nestings -- an element the sanitizer escaped or stripped was the "special" barrier that kept
   a browser from auto-closing an ancestor, or the form-element pointer drops a nested form, or table content is
   foster-parented -- so the re-parsed tree differs from the one judged. The gap is the mXSS surface: a nesting that
   re-parses into live, un-scrubbed markup (WHATWG 13.2.6, tree construction).

   The balancer re-applies those rules to the kept tree and neutralizes every element the serialized output would not
   re-parse to its judged place: it escapes the element to inert text (so the output re-parses to exactly the text it
   emits) and foster-parents table text out of the table. It runs inside the walk (see sanitize_children), on the
   tree the walk leaves behind, as if it were a pass over the finished tree. It is modeled on OWASP
   java-html-sanitizer's TagBalancingHtmlStreamEventReceiver (an output-side balancer driven by containment tables), but
   the rules are read from the HTML Standard, and the predicates reuse the tree builder's own element categories
   (TH_TAG_SPECIAL / TH_TAG_SCOPING / TH_TAG_FORMATTING from dom/tree.c). It is not a re-parse: no second parser runs.
 */

static int balancer_is_heading(uint16_t atom) {
    return atom == TH_TAG_H1 || atom == TH_TAG_H2 || atom == TH_TAG_H3 || atom == TH_TAG_H4 || atom == TH_TAG_H5 ||
           atom == TH_TAG_H6;
}

/* Everything balancer_structurally_unstable checks for a kept HTML element with this atom: the context bits that make
   it unstable (an li under an open li, a dd or dt under an open dd or dt; a p-closing start tag under an open p, which
   is the block and heading group plus li/dd/dt, form, hr, and table, each running "close a p element" in its own
   handler, HTML 13.2.6.4.7; a nested option, optgroup, button, form, a, or nobr; a select-closing tag under a select),
   and the RULE_* checks that also read the parent or need a context bit absent. */
static const uint32_t BALANCER_RULES[TH_TAG_XMP + 1] = {
    [TH_TAG_ADDRESS] = CONTEXT_PARAGRAPH,
    [TH_TAG_ARTICLE] = CONTEXT_PARAGRAPH,
    [TH_TAG_ASIDE] = CONTEXT_PARAGRAPH,
    [TH_TAG_BLOCKQUOTE] = CONTEXT_PARAGRAPH,
    [TH_TAG_CENTER] = CONTEXT_PARAGRAPH,
    [TH_TAG_DETAILS] = CONTEXT_PARAGRAPH,
    [TH_TAG_DIALOG] = CONTEXT_PARAGRAPH,
    [TH_TAG_DIR] = CONTEXT_PARAGRAPH,
    [TH_TAG_DIV] = CONTEXT_PARAGRAPH,
    [TH_TAG_DL] = CONTEXT_PARAGRAPH,
    [TH_TAG_FIELDSET] = CONTEXT_PARAGRAPH,
    [TH_TAG_FIGCAPTION] = CONTEXT_PARAGRAPH,
    [TH_TAG_FIGURE] = CONTEXT_PARAGRAPH,
    [TH_TAG_FOOTER] = CONTEXT_PARAGRAPH,
    [TH_TAG_HEADER] = CONTEXT_PARAGRAPH,
    [TH_TAG_HGROUP] = CONTEXT_PARAGRAPH,
    [TH_TAG_MAIN] = CONTEXT_PARAGRAPH,
    [TH_TAG_MENU] = CONTEXT_PARAGRAPH,
    [TH_TAG_NAV] = CONTEXT_PARAGRAPH,
    [TH_TAG_OL] = CONTEXT_PARAGRAPH,
    [TH_TAG_SEARCH] = CONTEXT_PARAGRAPH,
    [TH_TAG_SECTION] = CONTEXT_PARAGRAPH,
    [TH_TAG_SUMMARY] = CONTEXT_PARAGRAPH,
    [TH_TAG_UL] = CONTEXT_PARAGRAPH,
    [TH_TAG_PRE] = CONTEXT_PARAGRAPH,
    [TH_TAG_LISTING] = CONTEXT_PARAGRAPH,
    [TH_TAG_PLAINTEXT] = CONTEXT_PARAGRAPH,
    [TH_TAG_P] = CONTEXT_PARAGRAPH | RULE_SHAPES,
    [TH_TAG_H1] = CONTEXT_PARAGRAPH | RULE_HEADING,
    [TH_TAG_H2] = CONTEXT_PARAGRAPH | RULE_HEADING,
    [TH_TAG_H3] = CONTEXT_PARAGRAPH | RULE_HEADING,
    [TH_TAG_H4] = CONTEXT_PARAGRAPH | RULE_HEADING,
    [TH_TAG_H5] = CONTEXT_PARAGRAPH | RULE_HEADING,
    [TH_TAG_H6] = CONTEXT_PARAGRAPH | RULE_HEADING,
    [TH_TAG_LI] = CONTEXT_PARAGRAPH | CONTEXT_LIST_ITEM | RULE_SHAPES,
    [TH_TAG_DD] = CONTEXT_PARAGRAPH | CONTEXT_DEFINITION | RULE_SHAPES,
    [TH_TAG_DT] = CONTEXT_PARAGRAPH | CONTEXT_DEFINITION | RULE_SHAPES,
    [TH_TAG_FORM] = CONTEXT_PARAGRAPH | CONTEXT_FORM | RULE_SHAPES,
    [TH_TAG_HR] = CONTEXT_PARAGRAPH | RULE_IMPLIED_SELECT,
    [TH_TAG_TABLE] = CONTEXT_PARAGRAPH | CONTEXT_SELECT | RULE_DEFERS | RULE_SHAPES,
    [TH_TAG_OPTION] = CONTEXT_OPTION | RULE_IMPLIED_SELECT | RULE_SPARES_OPTGROUP | RULE_SHAPES,
    [TH_TAG_OPTGROUP] = CONTEXT_OPTION_GROUP | RULE_IMPLIED_SELECT | RULE_SHAPES,
    [TH_TAG_SELECT] = CONTEXT_SELECT | RULE_SHAPES,
    [TH_TAG_INPUT] = CONTEXT_SELECT,
    [TH_TAG_CAPTION] = CONTEXT_SELECT | RULE_SECTION | RULE_SHAPES,
    [TH_TAG_TBODY] = CONTEXT_SELECT | RULE_SECTION | RULE_DEFERS | RULE_SHAPES,
    [TH_TAG_TFOOT] = CONTEXT_SELECT | RULE_SECTION | RULE_DEFERS | RULE_SHAPES,
    [TH_TAG_THEAD] = CONTEXT_SELECT | RULE_SECTION | RULE_DEFERS | RULE_SHAPES,
    [TH_TAG_TR] = CONTEXT_SELECT | RULE_ROW | RULE_DEFERS | RULE_SHAPES,
    [TH_TAG_TD] = CONTEXT_SELECT | RULE_CELL | RULE_SHAPES,
    [TH_TAG_TH] = CONTEXT_SELECT | RULE_CELL | RULE_SHAPES,
    [TH_TAG_COL] = RULE_SECTION,
    [TH_TAG_COLGROUP] = RULE_SECTION | RULE_DEFERS | RULE_SHAPES,
    [TH_TAG_BUTTON] = CONTEXT_BUTTON | RULE_SHAPES,
    [TH_TAG_A] = CONTEXT_LINK | RULE_SHAPES,
    [TH_TAG_NOBR] = CONTEXT_NOBR | RULE_SHAPES,
    [TH_TAG_RB] = RULE_IMPLIED_RUBY,
    [TH_TAG_RTC] = RULE_IMPLIED_RUBY,
    [TH_TAG_RP] = RULE_IMPLIED_RUBY | RULE_SPARES_RTC,
    [TH_TAG_RT] = RULE_IMPLIED_RUBY | RULE_SPARES_RTC,
    [TH_TAG_RUBY] = RULE_SHAPES,
    [TH_TAG_APPLET] = RULE_SHAPES,
    [TH_TAG_MARQUEE] = RULE_SHAPES,
    [TH_TAG_UNKNOWN] = RULE_REPARSED,
};

static uint32_t balancer_rule(uint16_t atom) {
    return BALANCER_RULES[atom];
}

/* The table-context elements a browser keeps on its stack and foster-parents content out of (HTML 13.2.6.4.9): a table
   and its row groups and rows, but not the cell/caption, inside which flow content nests normally. */
static int balancer_is_table_context(const th_node *node) {
    return node->ns == TH_NS_HTML &&
           (node->atom == TH_TAG_TABLE || node->atom == TH_TAG_TBODY || node->atom == TH_TAG_TFOOT ||
            node->atom == TH_TAG_THEAD || node->atom == TH_TAG_TR);
}

/* A position a browser foster-parents flow content out of: directly inside a table context; inside a colgroup, which
   anything but a col, a template, or whitespace pops before the table rules foster it (HTML 13.2.6.4.12); or inside a
   form that is a direct child of a table context. Such a form is inserted but never pushed onto the open stack, so
   content written after it -- even content the output nests inside it -- re-parses as foster-parented out. */
static int balancer_fosters_from(const th_node *parent) {
    if (balancer_is_table_context(parent)) {
        return 1;
    }
    if (parent->ns != TH_NS_HTML) {
        return 0;
    }
    if (parent->atom == TH_TAG_COLGROUP) {
        return 1;
    }
    return parent->atom == TH_TAG_FORM && parent->parent != NULL && balancer_is_table_context(parent->parent);
}

/* The nearest open table a browser foster-parents before, so moved content lands as the table's previous sibling, or
   NULL when the table is the balancer's root (a table passed straight to sanitize_node) and so has nowhere to foster
   before. */
static th_node *balancer_enclosing_table(const th_node *node) {
    th_node *ancestor = node->parent;
    while (ancestor != NULL && ancestor->atom != TH_TAG_TABLE) {
        ancestor = ancestor->parent;
    }
    return ancestor != NULL && ancestor->parent != NULL ? ancestor : NULL;
}

/* balancer_enclosing_table for content directly under `parent`, which may be the table itself. */
static const th_node *balancer_table_around(const th_node *parent) {
    if (parent->atom != TH_TAG_TABLE) {
        return balancer_enclosing_table(parent);
    }
    return parent->parent != NULL ? parent : NULL;
}

/* Walk the kept element's ancestors (its serialized-output context) for a matching HTML element, stopping at a barrier.
   The li/dd/dt start-tag rules (HTML 13.2.6.4.7) close an ancestor list item unless a special element other than
   address/div/p intervenes; a foreign ancestor bounds the HTML content, so the scan ends there. */
static int balancer_autocloses_item(const th_node *element, uint16_t match_a, uint16_t match_b) {
    for (const th_node *ancestor = element->parent; ancestor != NULL; ancestor = ancestor->parent) {
        if (ancestor->ns != TH_NS_HTML) {
            return 0;
        }
        uint16_t atom = ancestor->atom;
        if (atom == match_a || atom == match_b) {
            return 1;
        }
        if ((ancestor->tag_flags & TH_TAG_SPECIAL) && atom != TH_TAG_ADDRESS && atom != TH_TAG_DIV &&
            atom != TH_TAG_P) {
            return 0;
        }
    }
    return 0;
}

/* A kept p-closing block (or heading) with an open p reachable in button scope: a browser closes that p before the
   block, making them siblings, so the kept nesting re-parses apart (HTML 13.2.6.4.7, "close a p element"). */
static int balancer_block_closes_open_p(const th_node *element) {
    if (!(balancer_rule(element->atom) & CONTEXT_PARAGRAPH)) {
        return 0;
    }
    for (const th_node *ancestor = element->parent; ancestor != NULL; ancestor = ancestor->parent) {
        if (ancestor->ns != TH_NS_HTML) {
            return 0;
        }
        if (ancestor->atom == TH_TAG_P) {
            return 1;
        }
        if ((ancestor->tag_flags & TH_TAG_SCOPING) || ancestor->atom == TH_TAG_BUTTON) {
            return 0;
        }
    }
    return 0;
}

/* An option or optgroup start tag closes the current option or optgroup, but not one behind another open element. The
   parent is passed in because the walk judges a child before its escaped ancestor leaves the tree, so the tree parent
   can still be that ancestor. */
static int balancer_option_autocloses(const th_node *element, const th_node *parent) {
    if (element->atom != TH_TAG_OPTION && element->atom != TH_TAG_OPTGROUP) {
        return 0;
    }
    return parent->ns == TH_NS_HTML &&
           (parent->atom == TH_TAG_OPTION || (element->atom == TH_TAG_OPTGROUP && parent->atom == TH_TAG_OPTGROUP));
}

/* Whether an HTML `atom` element is an ancestor of `element` in the default scope: the scan stops at a scoping
   element, and at a foreign one, which only an integration point (itself scoping) can hold HTML content under. */
static int balancer_in_scope(const th_node *element, uint16_t atom) {
    for (const th_node *ancestor = element->parent; ancestor != NULL; ancestor = ancestor->parent) {
        if (ancestor->ns != TH_NS_HTML) {
            return 0;
        }
        if (ancestor->atom == atom) {
            return 1;
        }
        if (ancestor->tag_flags & TH_TAG_SCOPING) {
            return 0;
        }
    }
    return 0;
}

/* A kept button nested in another with no scoping element between does not nest on re-parse: the inner start tag
   closes the outer button first (HTML 13.2.6.4.7, "A start tag whose tag name is button"). */
static int balancer_button_nested(const th_node *element) {
    return element->atom == TH_TAG_BUTTON && balancer_in_scope(element, TH_TAG_BUTTON);
}

/* A select, input, or table-structure start tag closes an open select in scope before inserting itself (HTML
   13.2.6.4.7, "select" and "input"; the table-family tags close it when the select sits in a table, and a table
   inside a select elsewhere is escaped too, which only over-approximates), so a kept one inside a select re-parses
   as the select's sibling. */
static int balancer_closes_select(const th_node *element) {
    return (balancer_rule(element->atom) & CONTEXT_SELECT) && balancer_in_scope(element, TH_TAG_SELECT);
}

/* The elements "generate implied end tags" pops (HTML 13.2.6.3). */
static int balancer_implied_end(uint16_t atom) {
    switch (atom) {
    case TH_TAG_DD:
    case TH_TAG_DT:
    case TH_TAG_LI:
    case TH_TAG_OPTION:
    case TH_TAG_OPTGROUP:
    case TH_TAG_P:
    case TH_TAG_RB:
    case TH_TAG_RP:
    case TH_TAG_RT:
    case TH_TAG_RTC:
        return 1;
    default:
        return 0;
    }
}

/* An option, optgroup, or hr start tag with a select in scope, and an rb, rtc, rp, or rt start tag with a ruby in
   scope, first generates implied end tags (HTML 13.2.6.4.7), so a kept one directly inside an open dd, dt, li, option,
   optgroup, p, rb, rp, rt, or rtc closes that parent and re-parses as its sibling. An option spares an optgroup parent
   and an rp or rt spares an rtc one. Returns the context bit of the scope that triggers this when an `atom` start tag
   would close `parent`, else 0. */
static uint32_t balancer_implied_end_scope(uint16_t atom, const th_node *parent) {
    uint32_t rule = balancer_rule(atom);
    if (!(rule & RULE_IMPLIED_END)) {
        return 0;
    }
    uint16_t spared = rule & RULE_SPARES_OPTGROUP ? TH_TAG_OPTGROUP
                      : rule & RULE_SPARES_RTC    ? TH_TAG_RTC
                                                  : TH_TAG_UNKNOWN;
    if (parent->ns != TH_NS_HTML || parent->atom == spared || !balancer_implied_end(parent->atom)) {
        return 0;
    }
    return rule & RULE_IMPLIED_SELECT ? CONTEXT_SELECT : CONTEXT_RUBY;
}

static int balancer_implied_end_closes_parent(const th_node *element) {
    uint32_t scope = balancer_implied_end_scope(element->atom, element->parent);
    return scope != 0 && balancer_in_scope(element, scope == CONTEXT_SELECT ? TH_TAG_SELECT : TH_TAG_RUBY);
}

/* A kept form nested in another form is dropped by the form-element pointer on re-parse (HTML 13.2.6.4.7, "A start tag
   whose tag name is form"); the pointer is document-wide, so the scan crosses foreign ancestors. The spec's template
   exception needs no arm: the safety baseline escapes every template before the balancer runs, so a kept form never has
   a template ancestor. */
static int balancer_form_dropped(const th_node *element) {
    if (element->atom != TH_TAG_FORM) {
        return 0;
    }
    for (const th_node *ancestor = element->parent; ancestor != NULL; ancestor = ancestor->parent) {
        if (ancestor->ns == TH_NS_HTML && ancestor->atom == TH_TAG_FORM) {
            return 1;
        }
    }
    return 0;
}

/* A kept a or nobr with an open a/nobr of the same name reachable before a formatting-marker scope: the adoption agency
   / nobr rules restructure it on re-parse (HTML 13.2.6.4.7). The markers are applet, marquee, a cell and caption;
   object and template are also markers but the safety baseline escapes both, so neither is ever a kept ancestor here.
 */
static int balancer_formatting_reopens(const th_node *element) {
    if (element->atom != TH_TAG_A && element->atom != TH_TAG_NOBR) {
        return 0;
    }
    for (const th_node *ancestor = element->parent; ancestor != NULL; ancestor = ancestor->parent) {
        if (ancestor->ns != TH_NS_HTML) {
            continue;
        }
        uint16_t atom = ancestor->atom;
        if (atom == element->atom) {
            return 1;
        }
        if (atom == TH_TAG_APPLET || atom == TH_TAG_MARQUEE || atom == TH_TAG_TD || atom == TH_TAG_TH ||
            atom == TH_TAG_CAPTION) {
            return 0;
        }
    }
    return 0;
}

enum table_part { TABLE_PART_NONE, TABLE_PART_CELL, TABLE_PART_ROW, TABLE_PART_SECTION };

static enum table_part table_part_kind(uint16_t atom) {
    uint32_t rule = balancer_rule(atom);
    return rule & RULE_CELL      ? TABLE_PART_CELL
           : rule & RULE_ROW     ? TABLE_PART_ROW
           : rule & RULE_SECTION ? TABLE_PART_SECTION
                                 : TABLE_PART_NONE;
}

/* a cell lives in a row, a row in a row group (the implied-wrapper step has already moved one that sat directly in a
   table into a tbody), and a section/caption/column in a table */
static int table_part_fits(enum table_part part, uint16_t context) {
    switch (context) {
    case TH_TAG_TR:
        return part == TABLE_PART_CELL;
    case TH_TAG_TBODY:
    case TH_TAG_TFOOT:
    case TH_TAG_THEAD:
        return part == TABLE_PART_ROW;
    case TH_TAG_TABLE:
        return part == TABLE_PART_SECTION;
    default:
        return 0;
    }
}

/* A kept table-structure element outside the context its insertion mode requires: a cell or row with no row/table
   ancestor, or a table section/caption/column with no table ancestor, is an "in body" stray table tag that a browser
   ignores on re-parse (HTML 13.2.6.4.7), so the kept element would vanish. A foreign ancestor or the fragment root ends
   the search the same way. */
static int balancer_table_part_orphaned(const th_node *element) {
    enum table_part part = table_part_kind(element->atom);
    if (part == TABLE_PART_NONE) {
        return 0;
    }
    for (const th_node *ancestor = element->parent; ancestor != NULL; ancestor = ancestor->parent) {
        if (ancestor->ns != TH_NS_HTML || ancestor->atom == TH_TAG_TD || ancestor->atom == TH_TAG_TH ||
            ancestor->atom == TH_TAG_CAPTION) {
            return 1;
        }
        if (table_part_fits(part, ancestor->atom)) {
            return 0;
        }
    }
    return 1;
}

/* The one input a table keeps in place is a hidden one (HTML 13.2.6.4.9), judged on the type attribute the policy left:
   its value must still read "hidden", ASCII case-insensitively. */
static int balancer_hidden_input(const th_node *element) {
    for (Py_ssize_t index = 0; index < element->attr_count; index++) {
        const th_node_attr *attr = &element->attrs[index];
        if (attr->name_atom != TH_ATTR_TYPE) {
            continue;
        }
        if (attr->value_len != 6) {
            return 0;
        }
        for (Py_ssize_t pos = 0; pos < 6; pos++) {
            if (lower_ascii(attr->value[pos]) != (Py_UCS4) "hidden"[pos]) {
                return 0;
            }
        }
        return 1;
    }
    return 0;
}

/* A kept element sitting directly in a table context where it is not valid table structure is foster-parented out of
   the table on re-parse (HTML 13.2.6.4.9, "anything else"): a flow or foreign element under a table/row-group/row,
   outside the cell and caption that hold flow content, and anything but a col under a colgroup. A kept
   <style>/<form> or hidden <input> a browser leaves in the table is exempt,
   and the valid structural children (caption/colgroup/row groups under a table, rows under a row group, cells under a
   row) are left for the implied-wrapper step. The caller escapes the offender, whose text the table-text rule then
   foster-parents out, matching where a browser puts it. The caller has established that `parent` fosters, and whether
   it is a table context. */
static int balancer_misplaced_under(const th_node *element, const th_node *parent, int table_context) {
    if (element->ns != TH_NS_HTML) {
        return 1; /* a foreign element under a table is fostered out just like flow content */
    }
    uint16_t atom = element->atom;
    if (parent->atom == TH_TAG_COLGROUP) {
        return atom != TH_TAG_COL; /* a template, the one other element a colgroup keeps, is never kept */
    }
    if (!table_context) {
        return 1; /* inside a form that is a direct table child: the form is off the stack, so all its content fosters
                   */
    }
    if (atom == TH_TAG_STYLE || atom == TH_TAG_FORM) {
        return 0;
    }
    if (atom == TH_TAG_INPUT) {
        return !balancer_hidden_input(element);
    }
    switch (parent->atom) {
    case TH_TAG_TABLE:
        return atom != TH_TAG_CAPTION && atom != TH_TAG_COLGROUP && atom != TH_TAG_TBODY && atom != TH_TAG_THEAD &&
               atom != TH_TAG_TFOOT;
    case TH_TAG_TBODY:
    case TH_TAG_THEAD:
    case TH_TAG_TFOOT:
        return atom != TH_TAG_TR;
    default: /* a row */
        return atom != TH_TAG_TD && atom != TH_TAG_TH;
    }
}

static int balancer_table_misplaced(const th_node *element) {
    const th_node *parent = element->parent;
    return parent->type == TH_NODE_ELEMENT && balancer_fosters_from(parent) &&
           balancer_misplaced_under(element, parent, balancer_is_table_context(parent));
}

/* Would the serialized output re-parse this kept element to a different place than the tree judged it, by a rule other
   than namespace confusion? Each arm names a tree-construction rule the serializer's start-tag-only output cannot
   reproduce; the caller escapes a true result to inert text so the emitted markup re-parses to exactly what it writes.
   Namespace reachability is checked separately (balancer_element_unstable), because the settle path disposes a
   namespace-confused node per the policy rather than escaping it. */
static int balancer_structurally_unstable(const th_node *element) {
    if (balancer_table_misplaced(element)) {
        return 1; /* runs for both namespaces: a foreign element fosters out of a table like flow content */
    }
    if (element->ns != TH_NS_HTML) {
        return 0;
    }
    uint16_t atom = reparsed_atom(element);
    const th_node *parent = element->parent;
    if (atom == TH_TAG_LI && balancer_autocloses_item(element, TH_TAG_LI, TH_TAG_UNKNOWN)) {
        return 1;
    }
    if ((atom == TH_TAG_DD || atom == TH_TAG_DT) && balancer_autocloses_item(element, TH_TAG_DD, TH_TAG_DT)) {
        return 1;
    }
    if (balancer_is_heading(atom) && parent->ns == TH_NS_HTML && balancer_is_heading(parent->atom)) {
        return 1;
    }
    return balancer_block_closes_open_p(element) || balancer_option_autocloses(element, parent) ||
           balancer_closes_select(element) || balancer_button_nested(element) ||
           balancer_implied_end_closes_parent(element) || balancer_form_dropped(element) ||
           balancer_formatting_reopens(element) || balancer_table_part_orphaned(element);
}

static int balancer_element_unstable(sanitizer *s, const th_node *element) {
    return !namespace_reachable(s, element) || balancer_structurally_unstable(element);
}

/* balancer_structurally_unstable, reading each ancestor scan's answer from `context` rather than walking the ancestors,
   and the parent from context.parent rather than the tree. `rule` is balancer_rule of the element's atom. */
static int balancer_context_breaks(const th_node *element, balance_context context, uint32_t rule) {
    uint32_t bits = context.bits;
    const th_node *parent = context.parent;
    if ((bits & CONTEXT_FOSTERS) && balancer_misplaced_under(element, parent, (bits & CONTEXT_TABLE_PARENT) != 0)) {
        return 1;
    }
    if (element->ns != TH_NS_HTML) {
        return 0;
    }
    uint16_t atom = element->atom;
    if (atom == TH_TAG_UNKNOWN) {
        /* only the list-item and heading rules read the name a reparse lowercases into a known tag */
        rule = balancer_rule(reparsed_atom(element)) & (CONTEXT_LIST_ITEM | CONTEXT_DEFINITION | RULE_HEADING);
    }
    if (rule & bits & ~(uint32_t)(CONTEXT_OPTION | CONTEXT_OPTION_GROUP)) {
        return 1;
    }
    if ((rule & bits & (CONTEXT_OPTION | CONTEXT_OPTION_GROUP)) && balancer_option_autocloses(element, parent)) {
        return 1;
    }
    if (!(rule & RULE_BEYOND_BITS)) {
        return 0;
    }
    if ((rule & RULE_HEADING) && parent->ns == TH_NS_HTML && balancer_is_heading(parent->atom)) {
        return 1;
    }
    if ((rule & RULE_IMPLIED_END) && (balancer_implied_end_scope(atom, parent) & bits)) {
        return 1;
    }
    return ((rule & RULE_CELL) && !(bits & CONTEXT_IN_ROW)) || ((rule & RULE_ROW) && !(bits & CONTEXT_IN_ROW_GROUP)) ||
           ((rule & RULE_SECTION) && !(bits & CONTEXT_IN_TABLE));
}

/* balancer_context_breaks, after the test that settles nearly every element: an HTML element whose atom has no rule the
   context sets off, outside a table context. */
static inline int balancer_structurally_unstable_in(const th_node *element, balance_context context, uint32_t rule) {
    if (!(rule & (context.bits | RULE_BEYOND_BITS)) && !(context.bits & CONTEXT_FOSTERS) && element->ns == TH_NS_HTML) {
        return 0;
    }
    return balancer_context_breaks(element, context, rule);
}

/* The context bits a child of `element` sits in, given `outer`, the bits `element` itself sits in. Each bit follows its
   scan's own order: an ancestor the scan matches sets it before one that stops the scan clears it, and a foreign
   ancestor preserves the form pointer and active links. */
static uint32_t balancer_child_bits(const th_node *element, uint32_t outer) {
    if (element->ns != TH_NS_HTML) {
        return outer & (CONTEXT_FORM | CONTEXT_LINK | CONTEXT_DETACHED | CONTEXT_RECORD | CONTEXT_QUIET);
    }
    uint16_t atom = element->atom;
    uint8_t flags = element->tag_flags;
    uint32_t bits = outer & ~(CONTEXT_TABLE_PARENT | CONTEXT_FOSTERS | CONTEXT_PARENT_GONE);
    if ((flags & TH_TAG_SPECIAL) && atom != TH_TAG_ADDRESS && atom != TH_TAG_DIV && atom != TH_TAG_P) {
        bits &= ~(uint32_t)(CONTEXT_LIST_ITEM | CONTEXT_DEFINITION);
    }
    if (flags & TH_TAG_SCOPING) {
        bits &= ~(uint32_t)(CONTEXT_PARAGRAPH | CONTEXT_OPTION | CONTEXT_OPTION_GROUP | CONTEXT_SELECT |
                            CONTEXT_BUTTON | CONTEXT_RUBY);
    }
    switch (atom) {
    case TH_TAG_LI:
        bits |= CONTEXT_LIST_ITEM;
        break;
    case TH_TAG_DD:
    case TH_TAG_DT:
        bits |= CONTEXT_DEFINITION;
        break;
    case TH_TAG_P:
        bits |= CONTEXT_PARAGRAPH;
        break;
    case TH_TAG_OPTION:
        bits |= CONTEXT_OPTION | CONTEXT_OPTION_GROUP;
        break;
    case TH_TAG_OPTGROUP:
        bits |= CONTEXT_OPTION_GROUP;
        break;
    case TH_TAG_SELECT:
        bits = (bits & ~(uint32_t)(CONTEXT_OPTION | CONTEXT_OPTION_GROUP)) | CONTEXT_SELECT;
        break;
    case TH_TAG_BUTTON:
        bits = (bits & ~(uint32_t)CONTEXT_PARAGRAPH) | CONTEXT_BUTTON;
        break;
    case TH_TAG_RUBY:
        bits |= CONTEXT_RUBY;
        break;
    case TH_TAG_FORM:
        bits |= CONTEXT_FORM | (outer & CONTEXT_TABLE_PARENT ? CONTEXT_FOSTERS : 0);
        break;
    case TH_TAG_A:
        bits |= CONTEXT_LINK;
        break;
    case TH_TAG_NOBR:
        bits |= CONTEXT_NOBR;
        break;
    case TH_TAG_APPLET:
    case TH_TAG_MARQUEE:
        bits &= ~(uint32_t)(CONTEXT_LINK | CONTEXT_NOBR);
        break;
    case TH_TAG_TD:
    case TH_TAG_TH:
    case TH_TAG_CAPTION:
        bits &= ~(uint32_t)(CONTEXT_LINK | CONTEXT_NOBR | CONTEXT_IN_ROW | CONTEXT_IN_ROW_GROUP | CONTEXT_IN_TABLE);
        break;
    case TH_TAG_TR:
        bits |= CONTEXT_IN_ROW | CONTEXT_TABLE_PARENT | CONTEXT_FOSTERS;
        break;
    case TH_TAG_TBODY:
    case TH_TAG_TFOOT:
    case TH_TAG_THEAD:
        bits |= CONTEXT_IN_ROW_GROUP | CONTEXT_TABLE_PARENT | CONTEXT_FOSTERS;
        break;
    case TH_TAG_TABLE:
        bits |= CONTEXT_IN_TABLE | CONTEXT_TABLE_PARENT | CONTEXT_FOSTERS;
        break;
    case TH_TAG_COLGROUP:
        bits |= CONTEXT_FOSTERS;
        break;
    default:
        break;
    }
    return bits;
}

/* Non-whitespace text directly inside a table context is foster-parented out of the table on re-parse (HTML 13.2.6.4.10
   "in table text"): move the whole text node to just before the enclosing table, where a browser places it, so the
   output re-parses stably. A U+0000 the parser drops cannot occur in a sanitized text node. The caller has established
   that the text's parent fosters. Returns 1 when the text moved, 0 when it stays, -1 on error. */
static int balancer_foster_text(sanitizer *s, th_node *text) {
    const Py_UCS4 *data = th_node_realize_text(s->tree, text);
    if (data == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int visible = 0;
    for (Py_ssize_t index = 0; index < text->text_len && !visible; index++) {
        visible = !is_space(data[index]);
    }
    if (!visible) {
        return 0;
    }
    th_node *table = balancer_enclosing_table(text);
    if (table == NULL) { /* the table is the balancer root: there is no sibling slot before it to foster into */
        return 0;
    }
    th_node_remove(text);
    th_node_insert_before(table->parent, text, table);
    s->balance_edited = 1;
    return 1;
}

static int balancer_table_text_fostered(sanitizer *s, th_node *text) {
    return balancer_fosters_from(text->parent) ? balancer_foster_text(s, text) : 0;
}

/* A re-parse pops a form it inserts straight into a table context at once (HTML 13.2.6.4.9 "in table", a start tag
   "form"), so what stays in one after its text fostered and its elements escaped, whitespace and comments, lands after
   it in the table context. Move those children there, in order, once the balancer has settled the form's subtree. */
static void balancer_empty_table_form(sanitizer *s, th_node *form) {
    while (form->last_child != NULL) {
        th_node *child = form->last_child;
        th_node_remove(child);
        th_node_insert_before(form->parent, child, form->next_sibling);
        s->balance_edited = 1;
    }
}

static int balancer_child_matches(const th_node *child, uint16_t match_a, uint16_t match_b) {
    return child->type == TH_NODE_ELEMENT && child->ns == TH_NS_HTML &&
           (child->atom == match_a || (match_b != TH_TAG_UNKNOWN && child->atom == match_b));
}

/* The walk has already dropped every leaf but text and comments here. */
static int balancer_run_continues(const th_node *node, uint16_t match_a, uint16_t match_b, uint16_t wrapper_atom) {
    if (node->type == TH_NODE_ELEMENT) {
        return balancer_child_matches(node, match_a, match_b);
    }
    return node->type != TH_NODE_TEXT || wrapper_atom != TH_TAG_COLGROUP;
}

/* Whether the tag allowlist keeps the element by its name, as the walk's allowlist does for a parsed one: 1 or 0, or -1
   on allocation failure. The HTML profile needs no check: the balancer only wraps the children of kept HTML elements,
   and none are kept while allow_html is off. */
static int tag_allowed(sanitizer *s, const th_node *element) {
    PyObject *tag = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, element->text, element->text_len);
    if (tag == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int allowed = PySet_Contains(s->tags, tag);
    Py_DECREF(tag);
    if (allowed < 0) { /* GCOVR_EXCL_BR_LINE: PySet_Contains never fails on a str key */
        return -1;     /* GCOVR_EXCL_LINE */
    }
    return allowed;
}

/* Wrap each maximal run of matching HTML children of `parent` between `before` and `stop` (NULL for the first and last
   child) in a freshly implied wrapper element, so a table part the policy left without its required ancestor re-parses
   to where it sits instead of the parser implying the wrapper around it. The wrapper is marked implied and NOT
   closed-by-end-tag, exactly like the tbody/tr/colgroup the tree builder implies: a kept one still serializes with its
   end tag, but one a later strip orphans escapes to nothing rather than a stray `</tbody>`. A wrapper the policy omits
   judges its children in place, and unwrap_omitted_implied removes it after balancing so its tag is never written.
   Returns 0, or -1 on allocation failure. */
static int balancer_wrap_runs(sanitizer *s, th_node *parent, th_node *before, th_node *stop, uint16_t match_a,
                              uint16_t match_b, uint16_t wrapper_atom) {
    th_node *child = before != NULL ? before->next_sibling : parent->first_child;
    while (child != stop) {
        if (!balancer_child_matches(child, match_a, match_b)) {
            child = child->next_sibling;
            continue;
        }
        th_node *wrapper = th_tree_make_element(s->tree, NULL, 0, wrapper_atom, 0);
        if (wrapper == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        wrapper->tag_flags = (uint8_t)((wrapper->tag_flags | TH_ELEM_IMPLIED) & ~TH_ELEM_CLOSED_BY_END_TAG);
        int allowed = tag_allowed(s, wrapper);
        if (allowed < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (!allowed) {
            s->omitted_wrapper = 1;
        }
        th_node_insert_before(parent, wrapper, child);
        th_tree_note_deepened(s->tree);
        s->balance_edited = 1;
        /* a browser keeps the row or row group open across text it fosters out and a comment, so they stay inside the
           run; text pops a column group, so only a comment does there. The run still ends at its last match. */
        th_node *last = child;
        for (th_node *scan = child; scan != stop && balancer_run_continues(scan, match_a, match_b, wrapper_atom);
             scan = scan->next_sibling) {
            if (scan->type == TH_NODE_ELEMENT) {
                last = scan;
            }
        }
        th_node *end = last->next_sibling;
        while (child != end) {
            th_node *next = child->next_sibling;
            th_node_remove(child);
            th_node_append_child(wrapper, child);
            child = next;
        }
    }
    return 0;
}

/* Remove each implied HTML element the policy omits from under `root`, once balancing is done, hoisting its children
   into its place. The balancer judged those children inside the wrapper, which a browser re-creates on re-parse, so the
   wrapper's tag is never written. Returns 0, or -1 on error. */
static int unwrap_omitted_implied(sanitizer *s, th_node *root) {
    th_node *node = root->first_child;
    while (node != NULL) {
        th_node *next = node->first_child;
        if (next == NULL) {
            th_node *up = node;
            while (up != root && up->next_sibling == NULL) {
                up = up->parent;
            }
            next = up == root ? NULL : up->next_sibling;
        }
        if (node->type == TH_NODE_ELEMENT && implied_table_wrapper(node)) {
            int allowed = tag_allowed(s, node);
            if (allowed < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            if (!allowed && escape_element(s, node) < 0) { /* GCOVR_EXCL_BR_LINE: escape only fails on allocation */
                return -1;                                 /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
        node = next;
    }
    return 0;
}

/* Re-create the implied table-structure wrappers (HTML 13.2.6.4.9) a browser inserts on re-parse: a cell directly in a
   table implies tbody>tr, a cell in a row group implies tr, a row in a table implies tbody, and a col implies colgroup.
   Done top-down before descending, so the children are in their re-parse context when the walk reaches them. Only the
   children between `before` and `stop` (NULL for the first and last) are wrapped. Returns 0, or -1 on error. */
static int balancer_normalize_table_children(sanitizer *s, th_node *container, th_node *before, th_node *stop) {
    switch (container->atom) {
    case TH_TAG_TABLE:
        /* GCOVR_EXCL_BR_START: the < 0 arms are allocation failures that cannot be forced from a test */
        if (balancer_wrap_runs(s, container, before, stop, TH_TAG_TD, TH_TAG_TH, TH_TAG_TR) < 0 ||
            balancer_wrap_runs(s, container, before, stop, TH_TAG_TR, TH_TAG_UNKNOWN, TH_TAG_TBODY) < 0) {
            return -1; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        /* GCOVR_EXCL_BR_STOP */
        return balancer_wrap_runs(s, container, before, stop, TH_TAG_COL, TH_TAG_UNKNOWN, TH_TAG_COLGROUP);
    case TH_TAG_TBODY:
    case TH_TAG_THEAD:
    case TH_TAG_TFOOT:
        return balancer_wrap_runs(s, container, before, stop, TH_TAG_TD, TH_TAG_TH, TH_TAG_TR);
    default:
        return 0;
    }
}

/* Make `root`'s subtree parse-stable: escape each kept descendant the output would not re-parse to its place,
   foster-parent table text, and re-create implied table wrappers, so parse_fragment(serialize(root))'s subtree rebuilds
   exactly root's. Escaping hoists an element's children into its place; the traversal then revisits them against their
   new ancestors, so a cascade (a form that exposes a namespace-confused child) settles in one pass. settle_hoisted
   calls this on each element a barrier's unwrap hoists, and a walk that deferred a deep settle or whose root is a table
   part calls it once on the whole tree. Table text stays put unless `foster` is set. Returns 0, or -1 on error. */
static int balance_subtree_scanning(sanitizer *s, th_node *root, int foster) {
    if (balancer_normalize_table_children(s, root, NULL, NULL) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
        return -1;                                                    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_node *node = root->first_child;
    while (node != NULL) {
        th_node *parent = node->parent;
        if (node->type == TH_NODE_ELEMENT) {
            if (balancer_element_unstable(s, node)) {
                th_node *before = node->prev_sibling;
                s->balance_edited = 1;
                if (escape_element(s, node) < 0) { /* GCOVR_EXCL_BR_LINE: escape only fails on allocation */
                    return -1;                     /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                node = before != NULL ? before->next_sibling : parent->first_child;
                if (node != NULL) {
                    continue;
                }
                /* an implied element with no children escapes to nothing: the scan goes on past its parent */
                node = parent;
            } else if (balancer_normalize_table_children(s, node, NULL, NULL) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1; /* GCOVR_EXCL_LINE: allocation-failure path */
            } else if (node->first_child != NULL) {
                node = node->first_child;
                continue;
            }
        } else if (foster && node->type == TH_NODE_TEXT) {
            th_node *after = node->next_sibling;
            int fostered = balancer_table_text_fostered(s, node);
            if (fostered < 0) { /* GCOVR_EXCL_BR_LINE: foster only fails on allocation */
                return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            if (fostered) {
                if (after != NULL) {
                    node = after;
                    continue;
                }
                node = parent;
            }
        }
        /* every node the climb passes has its subtree settled */
        while (node != root) {
            if (node->atom == TH_TAG_FORM && balancer_fosters_from(node)) {
                balancer_empty_table_form(s, node);
            }
            if (node->next_sibling != NULL) {
                break;
            }
            node = node->parent;
        }
        node = node == root ? NULL : node->next_sibling;
    }
    return 0;
}

static int balancer_depth_exceeds(const th_node *root, int limit) {
    const th_node *node = root->first_child;
    int depth = 1;
    while (node != NULL) {
        if (depth > limit) {
            return 1;
        }
        if (node->first_child != NULL) {
            depth++;
            node = node->first_child;
            continue;
        }
        while (node != root && node->next_sibling == NULL) {
            node = node->parent;
            depth--;
        }
        node = node == root ? NULL : node->next_sibling;
    }
    return 0;
}

static int balance_subtree(sanitizer *s, th_node *root, int foster) {
    if (!balancer_depth_exceeds(root, 32)) {
        return balance_subtree_scanning(s, root, foster);
    }
    if (balancer_normalize_table_children(s, root, NULL, NULL) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
        return -1;                                                    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    const th_node **ancestors = NULL;
    Py_ssize_t depth = 0;
    Py_ssize_t capacity = 0;
    for (const th_node *ancestor = root->parent; ancestor != NULL; ancestor = ancestor->parent) {
        if (depth == capacity) {
            const th_node **grown = grow_one(ancestors, &capacity, sizeof *ancestors);
            if (grown == NULL) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                PyMem_Free(ancestors); /* GCOVR_EXCL_LINE: allocation-failure path */
                return -1;             /* GCOVR_EXCL_LINE */
            }
            ancestors = grown;
        }
        ancestors[depth++] = ancestor;
    }
    uint32_t bits = 0;
    while (depth > 0) {
        bits = balancer_child_bits(ancestors[--depth], bits);
    }
    PyMem_Free(ancestors);
    bits = balancer_child_bits(root, bits);
    if (!foster) {
        bits &= ~(uint32_t)CONTEXT_FOSTERS;
    }
    return balance_range(s, root->first_child, NULL, (balance_context){root, bits});
}

/* A kept HTML table part leaves its subtree to balance_range at its post-order: a browser fosters table text and
   implies table wrappers from the element's final children, which the walk has not settled yet when it reaches the
   element. A foreign element named like one has no such content: HTML reaches it only through an integration point,
   whose own table parts defer. `rule` is balancer_rule of its atom. */
static int balancer_defers(const th_node *element, uint32_t rule) {
    return (rule & RULE_DEFERS) && element->ns == TH_NS_HTML;
}

typedef struct {
    th_node *element;
    balance_context context;
} balance_frame;

/* balance_subtree over the siblings from `first` up to `stop`, judged in `context` rather than against the tree's
   ancestors, which may still hold elements the walk escapes later. Each element's context is carried down instead of
   rescanned. Returns 0, or -1 on error. */
static int balance_range(sanitizer *s, th_node *first, th_node *stop, balance_context context) {
    balance_frame *frames = NULL;
    Py_ssize_t depth = 0;
    Py_ssize_t capacity = 0;
    th_node *node = first;
    for (;;) {
        if (node == (depth == 0 ? stop : NULL)) {
            if (depth == 0) {
                PyMem_Free(frames);
                return 0;
            }
            balance_frame frame = frames[--depth];
            context = frame.context;
            /* a foreign element in a table context is escaped before it takes a frame, so this form is HTML */
            if (frame.element->atom == TH_TAG_FORM && (context.bits & CONTEXT_TABLE_PARENT)) {
                balancer_empty_table_form(s, frame.element);
            }
            node = frame.element->next_sibling;
            continue;
        }
        if (node->type == TH_NODE_ELEMENT) {
            if (!namespace_reachable_under(s, node, context.parent) ||
                balancer_structurally_unstable_in(node, context, balancer_rule(node->atom))) {
                th_node *parent = node->parent;
                th_node *before = node->prev_sibling;
                s->balance_edited = 1;
                if (escape_element(s, node) < 0) { /* GCOVR_EXCL_BR_LINE: escape only fails on allocation */
                    PyMem_Free(frames);            /* GCOVR_EXCL_LINE: allocation-failure path */
                    return -1;                     /* GCOVR_EXCL_LINE */
                }
                node = before != NULL ? before->next_sibling : parent->first_child;
                continue;
            }
            if (balancer_normalize_table_children(s, node, NULL, NULL) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                PyMem_Free(frames); /* GCOVR_EXCL_LINE: allocation-failure path */
                return -1;          /* GCOVR_EXCL_LINE */
            }
            if (node->first_child != NULL) {
                if (depth == capacity) {
                    balance_frame *grown = grow_one(frames, &capacity, sizeof *frames);
                    if (grown == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                        PyMem_Free(frames); /* GCOVR_EXCL_LINE: allocation-failure path */
                        return -1;          /* GCOVR_EXCL_LINE */
                    }
                    frames = grown;
                }
                frames[depth++] = (balance_frame){node, context};
                context = (balance_context){node, balancer_child_bits(node, context.bits)};
                node = node->first_child;
                continue;
            }
        } else if (node->type == TH_NODE_TEXT && (context.bits & CONTEXT_FOSTERS)) {
            th_node *after = node->next_sibling; /* fostering moves the text before the table: capture its place */
            int fostered = balancer_foster_text(s, node);
            if (fostered < 0) {     /* GCOVR_EXCL_BR_LINE: foster only fails on allocation */
                PyMem_Free(frames); /* GCOVR_EXCL_LINE: allocation-failure path */
                return -1;          /* GCOVR_EXCL_LINE */
            }
            if (fostered) {
                node = after;
                continue;
            }
        }
        node = node->next_sibling;
    }
}

/* The set-typed policy fields reach a PySet_Contains in the walk, which raises a bare SystemError on a non-set. Reject
   a wrong type up front with a message that names the offending Policy field, so a caller gets a clear TypeError. */
static int require_anyset(PyObject *value, const char *field) {
    if (!PyAnySet_Check(value)) {
        PyErr_Format(PyExc_TypeError, "Policy.%s must be a set or frozenset, got %.100s", field,
                     Py_TYPE(value)->tp_name);
        return -1;
    }
    return 0;
}

/* Every attribute-name prefix must be a non-empty str: a non-string cannot be a name prefix, and an empty prefix would
   match every name and quietly defeat the allowlist. Checked once at setup so the per-attribute test stays a compare.
 */
static int require_prefixes(PyObject *prefixes) {
    PyObject *iterator = PyObject_GetIter(prefixes);
    if (iterator == NULL) { /* GCOVR_EXCL_BR_LINE: getting an iterator over a set cannot fail */
        return -1;          /* GCOVR_EXCL_LINE: error path */
    }
    int status = 0;
    PyObject *prefix;
    while (status == 0 && (prefix = PyIter_Next(iterator)) != NULL) {
        if (!PyUnicode_Check(prefix)) {
            PyErr_Format(PyExc_TypeError, "Policy.attribute_prefixes must contain only str, got %.100s",
                         Py_TYPE(prefix)->tp_name);
            status = -1;
        } else if (PyUnicode_GET_LENGTH(prefix) == 0) {
            PyErr_SetString(PyExc_ValueError, "Policy.attribute_prefixes must not contain an empty prefix");
            status = -1;
        }
        Py_DECREF(prefix);
    }
    Py_DECREF(iterator);
    if (status == 0 && PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: set iteration raises no error of its own */
        return -1;                         /* GCOVR_EXCL_LINE: error path */
    }
    return status;
}

/* What a policy string is to the walk: text it only compares or writes as a value, or a name it writes into the tree.
 */
enum policy_text { POLICY_TEXT, POLICY_ATTRIBUTE_NAME, POLICY_TAG_NAME };

/* An exact str copy of a policy key or value, so the walk's lookups never run a str subclass's own hashing or
   comparison. A name the walk writes into the tree must pass the DOM's name rule, or the output would reparse it as
   other names (`x onclick` as two attributes, the second an event handler) or not at all (an empty name, which no
   attribute lookup finds, so the walk could not drop it and never finished). A tag must also start with an ASCII
   letter, or a reparse reads it as text. Encoding a name here caches the UTF-8 bytes the walk reads. */
static PyObject *policy_str(PyObject *value, const char *field, const char *what, enum policy_text kind) {
    if (!PyUnicode_Check(value)) {
        PyErr_Format(PyExc_TypeError, "Policy.%s %s must be str, got %.100s", field, what, Py_TYPE(value)->tp_name);
        return NULL;
    }
    PyObject *exact = PyUnicode_FromObject(value);
    if (exact == NULL) { /* GCOVR_EXCL_BR_LINE: copying a str only fails on allocation failure */
        return NULL;     /* GCOVR_EXCL_LINE */
    }
    if (kind == POLICY_TEXT) {
        return exact;
    }
    char owner[48];
    (void)snprintf(owner, sizeof owner, "Policy.%s", field);
    if (th_validate_owned_name(exact, kind == POLICY_ATTRIBUTE_NAME, owner) < 0) {
        Py_DECREF(exact);
        return NULL;
    }
    if (kind == POLICY_TAG_NAME && !is_ascii_alpha(PyUnicode_READ_CHAR(exact, 0))) {
        PyErr_Format(PyExc_ValueError, "%s tag %R must start with an ASCII letter", owner, exact);
        Py_DECREF(exact);
        return NULL;
    }
    if (PyUnicode_AsUTF8AndSize(exact, NULL) == NULL) {
        Py_DECREF(exact);
        return NULL;
    }
    return exact;
}

/* A mapping's items() as a new list of (key, value) pairs. A Mapping's items() is user code, and a pair the walk
   indexes must hold exactly two entries. The pairs are read one by one into a list of the walk's own: PyMapping_Items
   hands back a list items() returned as is, which the mapping may keep and edit while a later value is read, and
   preallocates for whatever length any other result reports, so a claim of sys.maxsize raised MemoryError. A
   mappingproxy or dict subclass hands back a dict_items view, which list() copies under the dict's lock: another
   thread's resize interrupts an item-by-item read with "dictionary changed size during iteration". */
static PyObject *policy_items(PyObject *mapping, const char *field, const char *what, module_state *state) {
    PyObject *items;
    if (PyDict_CheckExact(mapping)) {
        items = PyDict_Items(mapping);
    } else {
        PyObject *listed = PyObject_CallMethod(mapping, "items", NULL);
        if (listed == NULL) {
            items = NULL;
        } else if (Py_IS_TYPE(listed, (PyTypeObject *)state->dict_items_type)) {
            items = PySequence_List(listed);
        } else {
            items = th_list_of(listed);
        }
        Py_XDECREF(listed);
    }
    if (items == NULL) {
        if (PyErr_ExceptionMatches(PyExc_AttributeError)) {
            PyErr_Format(PyExc_TypeError, "Policy.%s %s a mapping, got %.100s", field, what, Py_TYPE(mapping)->tp_name);
        }
        return NULL;
    }
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(items); index++) {
        PyObject *pair = PyList_GET_ITEM(items, index);
        if (!PyTuple_Check(pair) || PyTuple_GET_SIZE(pair) != 2) {
            PyErr_Format(PyExc_TypeError, "Policy.%s items() must yield (key, value) pairs, got %.100s", field,
                         Py_TYPE(pair)->tp_name);
            Py_DECREF(items);
            return NULL;
        }
    }
    return items;
}

/* Policy.attributes copied into a dict keyed by exact str. Each value reaches a PySet_Contains in the walk, so a value
   that is not a set is rejected here. */
static PyObject *policy_attributes(PyObject *mapping) {
    PyObject *copied = PyObject_CallOneArg((PyObject *)&PyDict_Type, mapping);
    if (copied == NULL) {
        return NULL;
    }
    PyObject *out = PyDict_New();
    Py_ssize_t position = 0;
    PyObject *tag;
    PyObject *names;
    int failed = out == NULL; /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
    while (!failed && PyDict_Next(copied, &position, &tag, &names)) {
        if (!PyAnySet_Check(names)) {
            PyErr_Format(PyExc_TypeError, "Policy.attributes values must be a set or frozenset, got %.100s",
                         Py_TYPE(names)->tp_name);
            failed = 1;
            break;
        }
        PyObject *key = policy_str(tag, "attributes", "keys", POLICY_TEXT);
        failed = key == NULL || PyDict_SetItem(out, key, names) < 0; /* GCOVR_EXCL_BR_LINE: alloc */
        Py_XDECREF(key);
    }
    Py_DECREF(copied);
    if (failed) {
        Py_XDECREF(out);
        return NULL;
    }
    return out;
}

/* The rel value add_link_rel asks for: its tokens sorted and space-joined, or None when there are none. */
static PyObject *policy_link_rel(PyObject *tokens) {
    if (!PyAnySet_Check(tokens)) { /* a str would sort into one token per character */
        PyErr_Format(PyExc_TypeError, "Policy.add_link_rel must be a set or frozenset, got %.100s",
                     Py_TYPE(tokens)->tp_name);
        return NULL;
    }
    PyObject *sorted_tokens = th_list_of(tokens);
    if (sorted_tokens == NULL || PyList_Sort(sorted_tokens) < 0) {
        Py_XDECREF(sorted_tokens);
        return NULL;
    }
    if (PyList_GET_SIZE(sorted_tokens) == 0) {
        Py_DECREF(sorted_tokens);
        Py_RETURN_NONE;
    }
    PyObject *space = PyUnicode_FromString(" ");
    if (space == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(sorted_tokens); /* GCOVR_EXCL_LINE */
        return NULL;              /* GCOVR_EXCL_LINE */
    }
    PyObject *joined = PyUnicode_Join(space, sorted_tokens);
    Py_DECREF(space);
    Py_DECREF(sorted_tokens);
    return joined;
}

typedef PyObject *(*policy_leaf)(PyObject *value, module_state *state);

/* Rebuild a two-level mapping {tag: {name: value}} keyed by exact str, with `inner` applied to each leaf value. */
static PyObject *policy_nested(PyObject *mapping, const char *field, const char *names, enum policy_text kind,
                               policy_leaf inner, module_state *state) {
    PyObject *items = policy_items(mapping, field, "must be", state);
    if (items == NULL) {
        return NULL;
    }
    PyObject *out = PyDict_New();
    if (out == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(items); /* GCOVR_EXCL_LINE */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(items); index++) {
        PyObject *pair = PyList_GET_ITEM(items, index);
        PyObject *tag = policy_str(PyTuple_GET_ITEM(pair, 0), field, "keys", POLICY_TEXT);
        PyObject *leaves = tag == NULL ? NULL : policy_items(PyTuple_GET_ITEM(pair, 1), field, "values must be", state);
        PyObject *rebuilt = leaves == NULL ? NULL : PyDict_New();
        int failed = rebuilt == NULL;
        for (Py_ssize_t leaf = 0; !failed && leaf < PyList_GET_SIZE(leaves); leaf++) {
            PyObject *entry = PyList_GET_ITEM(leaves, leaf);
            PyObject *name = policy_str(PyTuple_GET_ITEM(entry, 0), field, names, kind);
            PyObject *value = name == NULL ? NULL : inner(PyTuple_GET_ITEM(entry, 1), state);
            failed = value == NULL || PyDict_SetItem(rebuilt, name, value) < 0; /* GCOVR_EXCL_BR_LINE: alloc */
            Py_XDECREF(name);
            Py_XDECREF(value);
        }
        if (!failed && PyDict_SetItem(out, tag, rebuilt) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            failed = 1;                                         /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE: llvm attributes the unexecuted fall-through to this brace */
        Py_XDECREF(tag);
        Py_XDECREF(leaves);
        Py_XDECREF(rebuilt);
        if (failed) {
            Py_DECREF(out);
            Py_DECREF(items);
            return NULL;
        }
    }
    Py_DECREF(items);
    return out;
}

static PyObject *policy_str_leaf(PyObject *value, module_state *Py_UNUSED(state)) {
    return policy_str(value, "set_attributes", "attribute values", POLICY_TEXT);
}

/* A str is iterable, so a bare str where a collection belongs would quietly allow each of its characters. */
static int policy_collection(PyObject *value, const char *field, const char *what) {
    if (PyUnicode_Check(value) || PyBytes_Check(value) || PyByteArray_Check(value)) {
        PyErr_Format(PyExc_TypeError, "Policy.%s %s must be a collection, not %.100s", field, what,
                     Py_TYPE(value)->tp_name);
        return -1;
    }
    return 0;
}

static PyObject *policy_frozenset_leaf(PyObject *value, module_state *Py_UNUSED(state)) {
    if (policy_collection(value, "attribute_values", "allowed values") < 0) {
        return NULL;
    }
    PyObject *iterator = PyObject_GetIter(value);
    PyObject *values = iterator == NULL ? NULL : PyFrozenSet_New(NULL);
    if (values == NULL) {
        Py_XDECREF(iterator);
        return NULL;
    }
    PyObject *item;
    while ((item = PyIter_Next(iterator)) != NULL) {
        PyObject *exact = policy_str(item, "attribute_values", "allowed values", POLICY_TEXT);
        Py_DECREF(item);
        if (exact == NULL || PySet_Add(values, exact) < 0) { /* GCOVR_EXCL_BR_LINE: a str add only fails on alloc */
            Py_XDECREF(exact);
            break;
        }
        Py_DECREF(exact);
    }
    Py_DECREF(iterator);
    if (PyErr_Occurred()) {
        Py_DECREF(values);
        return NULL;
    }
    return values;
}

/* A style pattern compiled for str values: a bytes pattern would raise on every value the walk searches. */
static PyObject *policy_pattern(PyObject *pattern, module_state *state) {
    if (PyUnicode_Check(pattern)) {
        return PyObject_CallOneArg(state->re_compile, pattern);
    }
    if (PyObject_TypeCheck(pattern, (PyTypeObject *)state->pattern_type)) {
        PyObject *source = PyObject_GetAttrString(pattern, "pattern");
        if (source == NULL) { /* GCOVR_EXCL_BR_LINE: a Pattern has a pattern */
            return NULL;      /* GCOVR_EXCL_LINE */
        }
        if (PyUnicode_Check(source)) {
            Py_DECREF(source);
            return Py_NewRef(pattern);
        }
        /* named by its source type: the Pattern type's own name differs between interpreters */
        PyErr_Format(PyExc_TypeError,
                     "Policy.allowed_styles patterns must be str or re.Pattern[str], got re.Pattern[%.100s]",
                     Py_TYPE(source)->tp_name);
        Py_DECREF(source);
        return NULL;
    }
    PyErr_Format(PyExc_TypeError, "Policy.allowed_styles patterns must be str or re.Pattern[str], got %.100s",
                 Py_TYPE(pattern)->tp_name);
    return NULL;
}

/* The compiled patterns an allowed_styles property lists. The tuple is built fresh rather than patched in place: a
   tuple handed back by the sequence conversion is not a fresh allocation on every interpreter, and only a fresh one
   takes PyTuple_SET_ITEM. */
static PyObject *policy_patterns_leaf(PyObject *value, module_state *state) {
    if (policy_collection(value, "allowed_styles", "pattern lists") < 0) {
        return NULL;
    }
    PyObject *listed = th_tuple_of(value);
    if (listed == NULL) {
        return NULL;
    }
    Py_ssize_t count = PyTuple_GET_SIZE(listed);
    PyObject *patterns = PyTuple_New(count);
    if (patterns == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(listed);  /* GCOVR_EXCL_LINE */
        return NULL;        /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < count; index++) {
        PyObject *compiled = policy_pattern(PyTuple_GET_ITEM(listed, index), state);
        if (compiled == NULL) {
            Py_DECREF(listed);
            Py_DECREF(patterns);
            return NULL;
        }
        PyTuple_SET_ITEM(patterns, index, compiled);
    }
    Py_DECREF(listed);
    return patterns;
}

/* allowed_styles with each property name lowercased, the spelling the walk looks a declaration up by. */
static PyObject *policy_styles(PyObject *mapping, module_state *state) {
    PyObject *nested =
        policy_nested(mapping, "allowed_styles", "property names", POLICY_TEXT, policy_patterns_leaf, state);
    if (nested == NULL) {
        return NULL;
    }
    PyObject *out = PyDict_New();
    if (out == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(nested); /* GCOVR_EXCL_LINE */
        return NULL;       /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t position = 0;
    PyObject *tag, *props;
    int failed = 0;
    while (!failed && PyDict_Next(nested, &position, &tag, &props)) { /* GCOVR_EXCL_BR_LINE: failed only on alloc */
        PyObject *lowered = PyDict_New();
        if (lowered == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            failed = 1;        /* GCOVR_EXCL_LINE */
            break;             /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t inner = 0;
        PyObject *prop, *patterns;
        while (!failed && PyDict_Next(props, &inner, &prop, &patterns)) { /* GCOVR_EXCL_BR_LINE: failed only on alloc */
            PyObject *name = PyObject_CallMethod(prop, "lower", NULL);
            failed = name == NULL || PyDict_SetItem(lowered, name, patterns) < 0; /* GCOVR_EXCL_BR_LINE: alloc */
            Py_XDECREF(name);
        }
        if (!failed && PyDict_SetItem(out, tag, lowered) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            failed = 1;                                         /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE: llvm attributes the unexecuted fall-through to this brace */
        Py_XDECREF(lowered);
    }
    Py_DECREF(nested);
    if (failed) {       /* GCOVR_EXCL_BR_LINE: only allocation failure fails here */
        Py_DECREF(out); /* GCOVR_EXCL_LINE */
        return NULL;    /* GCOVR_EXCL_LINE */
    }
    return out;
}

/* The attributes a Transform adds, as a dict of exact str names and values. */
static PyObject *policy_transform_attributes(PyObject *transform, module_state *state) {
    PyObject *added = PyObject_GetAttrString(transform, "attributes");
    PyObject *items = added == NULL ? NULL : policy_items(added, "transform_tags", "attributes must be", state);
    Py_XDECREF(added);
    PyObject *out = items == NULL ? NULL : PyDict_New();
    int failed = out == NULL;
    for (Py_ssize_t index = 0; !failed && index < PyList_GET_SIZE(items); index++) {
        PyObject *pair = PyList_GET_ITEM(items, index);
        PyObject *name =
            policy_str(PyTuple_GET_ITEM(pair, 0), "transform_tags", "attribute names", POLICY_ATTRIBUTE_NAME);
        PyObject *value =
            name == NULL ? NULL
                         : policy_str(PyTuple_GET_ITEM(pair, 1), "transform_tags", "attribute values", POLICY_TEXT);
        failed = value == NULL || PyDict_SetItem(out, name, value) < 0; /* GCOVR_EXCL_BR_LINE: alloc */
        Py_XDECREF(name);
        Py_XDECREF(value);
    }
    Py_XDECREF(items);
    if (failed) {
        Py_XDECREF(out);
        return NULL;
    }
    return out;
}

/* transform_tags normalized to {source: (target_tag, added_attributes)}: a bare str renames, a Transform renames and
   adds attributes, anything else is a TypeError and an empty target tag a ValueError. */
static PyObject *policy_transforms(PyObject *mapping, PyObject *transform_type, module_state *state) {
    PyObject *items = policy_items(mapping, "transform_tags", "must be", state);
    if (items == NULL) {
        return NULL;
    }
    PyObject *out = PyDict_New();
    if (out == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(items); /* GCOVR_EXCL_LINE */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(items); index++) {
        PyObject *source =
            policy_str(PyTuple_GET_ITEM(PyList_GET_ITEM(items, index), 0), "transform_tags", "keys", POLICY_TEXT);
        PyObject *target = PyTuple_GET_ITEM(PyList_GET_ITEM(items, index), 1);
        PyObject *name = NULL;
        PyObject *attributes = NULL;
        if (source != NULL && PyUnicode_Check(target)) {
            name = Py_NewRef(target);
            attributes = PyDict_New();
        } else if (source != NULL) {
            int transform = PyObject_IsInstance(target, transform_type);
            if (transform > 0) {
                name = PyObject_GetAttrString(target, "tag");
                attributes = name == NULL ? NULL : policy_transform_attributes(target, state);
            } else if (transform == 0) {
                PyErr_Format(PyExc_TypeError, "transform_tags[%R] must be a str or Transform, got %s", source,
                             Py_TYPE(target)->tp_name);
            }
        }
        int failed = name == NULL || attributes == NULL;
        if (!failed && (!PyUnicode_Check(name) || PyUnicode_GET_LENGTH(name) == 0)) {
            PyErr_Format(PyExc_ValueError, "transform_tags[%R] target tag must be a non-empty string", source);
            failed = 1;
        }
        PyObject *tag = failed ? NULL : policy_str(name, "transform_tags", "target tags", POLICY_TAG_NAME);
        PyObject *rule = tag == NULL ? NULL : PyTuple_Pack(2, tag, attributes);
        failed = rule == NULL || PyDict_SetItem(out, source, rule) < 0; /* GCOVR_EXCL_BR_LINE: allocation */
        Py_XDECREF(rule);
        Py_XDECREF(tag);
        Py_XDECREF(source);
        Py_XDECREF(name);
        Py_XDECREF(attributes);
        if (failed) {
            Py_DECREF(out);
            Py_DECREF(items);
            return NULL;
        }
    }
    Py_DECREF(items);
    return out;
}

/* _sanitize_policy(attributes, add_link_rel, set_attributes, attribute_values, allowed_styles, transform_tags,
   transform_type) -> (attributes, link_rel, set_attributes, attribute_values, allowed_styles, transform_tags): the
   forms of a Policy the walk indexes, compiled once per Sanitizer. Every key and str leaf comes out an exact str and
   every container an exact dict, frozenset or tuple, so the walk reads them without type checks. */
PyObject *turbohtml_sanitize_policy(PyObject *module, PyObject *args) {
    PyObject *attributes, *add_link_rel, *set_attributes, *attribute_values, *allowed_styles, *transform_tags,
        *transform_type;
    if (!PyArg_ParseTuple(args, "OOOOOOO:_sanitize_policy", &attributes, &add_link_rel, &set_attributes,
                          &attribute_values, &allowed_styles, &transform_tags, &transform_type)) {
        return NULL;
    }
    module_state *state = PyModule_GetState(module);
    PyObject *parts[6] = {policy_attributes(attributes), NULL, NULL, NULL, NULL, NULL};
    if (parts[0] != NULL) {
        parts[1] = policy_link_rel(add_link_rel);
    }
    if (parts[1] != NULL) {
        parts[2] = policy_nested(set_attributes, "set_attributes", "attribute names", POLICY_ATTRIBUTE_NAME,
                                 policy_str_leaf, state);
    }
    if (parts[2] != NULL) {
        parts[3] = policy_nested(attribute_values, "attribute_values", "attribute names", POLICY_TEXT,
                                 policy_frozenset_leaf, state);
    }
    if (parts[3] != NULL) {
        parts[4] = policy_styles(allowed_styles, state);
    }
    if (parts[4] != NULL) {
        parts[5] = policy_transforms(transform_tags, transform_type, state);
    }
    PyObject *compiled =
        parts[5] == NULL ? NULL : PyTuple_Pack(6, parts[0], parts[1], parts[2], parts[3], parts[4], parts[5]);
    for (size_t index = 0; index < 6; index++) {
        Py_XDECREF(parts[index]);
    }
    return compiled;
}

static int bleach_rule_keeps(PyObject *rule, PyObject *tag, PyObject *name, PyObject *value);

PyObject *turbohtml_bleach_allow_relative(PyObject *Py_UNUSED(module), PyObject *schemes) {
    PyObject *http = PyUnicode_FromString("http");
    if (http == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;    /* GCOVR_EXCL_LINE */
    }
    int allowed = PySet_Contains(schemes, http);
    Py_DECREF(http);
    if (allowed != 0) {
        return allowed < 0 ? NULL : Py_NewRef(Py_True); /* GCOVR_EXCL_BR_LINE: frozenset lookup of a str cannot fail */
    }
    PyObject *https = PyUnicode_FromString("https");
    if (https == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;     /* GCOVR_EXCL_LINE */
    }
    allowed = PySet_Contains(schemes, https);
    Py_DECREF(https);
    return allowed < 0 ? NULL                      /* GCOVR_EXCL_BR_LINE: frozenset lookup of a str cannot fail */
                       : PyBool_FromLong(allowed); /* GCOVR_EXCL_BR_LINE: frozenset lookup of a str cannot fail */
}

static PyObject *bleach_predicate(PyObject *bound, PyObject *args) {
    PyObject *tag, *name, *value;
    if (!PyArg_ParseTuple(args, "OOO:bleach_attribute_predicate", &tag, &name, &value)) {
        return NULL;
    }
    for (int index = 0; index < 2; index++) {
        PyObject *key = index == 0 ? tag : PyTuple_GET_ITEM(bound, 1);
        int present = PySequence_Contains(PyTuple_GET_ITEM(bound, 0), key);
        if (present < 0) {
            return NULL;
        }
        if (!present) {
            continue;
        }
        PyObject *rule = PyObject_GetItem(PyTuple_GET_ITEM(bound, 0), key);
        if (rule == NULL) {
            return NULL;
        }
        int terminal = PyCallable_Check(rule);
        int keep = terminal ? bleach_rule_keeps(rule, tag, name, value) : PySequence_Contains(rule, name);
        Py_DECREF(rule);
        if (keep != 0 || terminal) {
            return keep < 0 ? NULL : PyBool_FromLong(keep);
        }
    }
    Py_RETURN_FALSE;
}

static int bleach_rule_keeps(PyObject *rule, PyObject *tag, PyObject *name, PyObject *value) {
    PyObject *verdict = PyObject_CallFunctionObjArgs(rule, tag, name, value, NULL);
    if (verdict == NULL) {
        return -1;
    }
    int keep = PyObject_IsTrue(verdict);
    Py_DECREF(verdict);
    return keep;
}

static PyMethodDef BLEACH_PREDICATE_DEF = {"bleach_attribute_predicate", bleach_predicate, METH_VARARGS, NULL};

static int bleach_predicate_is_bound(PyObject *predicate) {
    if (!PyCFunction_Check(predicate)) {
        return 0;
    }
    PyCFunction function = PyCFunction_GetFunction(predicate);
    if (function == NULL) { /* GCOVR_EXCL_BR_LINE: PyPy native builtins */
        /* PyPy reports native builtins as PyCFunction but rejects them here. */
        if (PyErr_ExceptionMatches(PyExc_TypeError) ||   /* GCOVR_EXCL_LINE: PyPy native builtins */
            PyErr_ExceptionMatches(PyExc_SystemError)) { /* GCOVR_EXCL_LINE: PyPy native builtins */
            PyErr_Clear();                               /* GCOVR_EXCL_LINE */
            return 0;                                    /* GCOVR_EXCL_LINE */
        }
        return -1; /* GCOVR_EXCL_LINE: unexpected C API error */
    }
    return function == bleach_predicate;
}

static PyObject *bleach_wildcard(void) {
    PyObject *seed = Py_BuildValue("(s)", "*");
    if (seed == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE */
    }
    PyObject *every = PyFrozenSet_New(seed);
    Py_DECREF(seed);
    return every;
}

static int bleach_static_rule(PyObject *value) {
    return PyList_CheckExact(value) || PyTuple_CheckExact(value) || PySet_CheckExact(value) ||
           PyFrozenSet_CheckExact(value);
}

static int bleach_tag_entry(PyObject *names, PyObject *rules, PyObject *tag, PyObject *value, int *needs_predicate) {
    PyObject *listed;
    if (!bleach_static_rule(value)) {
        if (!PyCallable_Check(value) && Py_TYPE(value)->tp_iter == NULL && !PySequence_Check(value)) {
            PyErr_SetString(PyExc_TypeError, "attribute rules must be callable or iterable");
            return -1;
        }
        *needs_predicate = 1;
        listed = bleach_wildcard();
    } else {
        listed = PyFrozenSet_New(value);
        value = listed;
    }
    if (listed == NULL) {
        return -1;
    }
    if (!*needs_predicate) {
        PyObject *star = PyUnicode_FromString("*");
        if (star == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_DECREF(listed); /* GCOVR_EXCL_LINE */
            return -1;         /* GCOVR_EXCL_LINE */
        }
        /* Bleach treats an attribute named "*" literally; Policy uses it as a wildcard. */
        *needs_predicate = PySet_Contains(listed, star);
        Py_DECREF(star);
    }
    int stored = PyDict_SetItem(names, tag, listed);
    if (stored == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        stored = PyDict_SetItem(rules, tag, value);
    }
    Py_DECREF(listed);
    return stored; /* GCOVR_EXCL_BR_LINE: a dict insert only fails on allocation failure */
}

PyObject *turbohtml_bleach_attributes(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *attributes, *mapping_type;
    if (!PyArg_ParseTuple(args, "OO:_bleach_attributes", &attributes, &mapping_type)) {
        return NULL;
    }
    PyObject *names = PyDict_New();
    PyObject *rules = PyDict_New();
    PyObject *star = PyUnicode_FromString("*");
    PyObject *result = NULL;
    if (names == NULL || rules == NULL || star == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        goto done;                                        /* GCOVR_EXCL_LINE */
    }
    int failed;
    int needs_predicate = 0;
    PyObject *predicate_rules = rules;
    if (PyCallable_Check(attributes)) {
        failed = bleach_tag_entry(names, rules, star, attributes, &needs_predicate) < 0;
    } else {
        int is_mapping = PyObject_IsInstance(attributes, mapping_type);
        if (is_mapping < 0) {
            goto done;
        }
        if (is_mapping && !PyDict_CheckExact(attributes)) {
            predicate_rules = attributes;
            needs_predicate = 1;
            failed = 0;
        } else if (is_mapping) {
            PyObject *items = PyDict_Items(attributes);
            if (items == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                goto done;       /* GCOVR_EXCL_LINE */
            }
            failed = 0;
            for (Py_ssize_t index = 0; index < PyList_GET_SIZE(items); index++) {
                PyObject *rule = PyTuple_GET_ITEM(PyList_GET_ITEM(items, index), 1);
                if (!bleach_static_rule(rule)) {
                    predicate_rules = attributes;
                    needs_predicate = 1;
                    break;
                }
            }
            if (predicate_rules == rules) {
                for (Py_ssize_t index = 0; !failed && index < PyList_GET_SIZE(items); index++) {
                    PyObject *pair = PyList_GET_ITEM(items, index);
                    failed = bleach_tag_entry(names, rules, PyTuple_GET_ITEM(pair, 0), PyTuple_GET_ITEM(pair, 1),
                                              &needs_predicate) < 0;
                }
            }
            Py_DECREF(items);
        } else {
            failed = bleach_tag_entry(names, rules, star, attributes, &needs_predicate) < 0;
        }
    }
    if (failed) {
        goto done;
    }
    if (predicate_rules != rules) {
        PyDict_Clear(names);
        PyObject *wildcard = bleach_wildcard();
        if (wildcard == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            goto done;          /* GCOVR_EXCL_LINE */
        }
        int stored = PyDict_SetItem(names, star, wildcard);
        Py_DECREF(wildcard);
        if (stored < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            goto done;    /* GCOVR_EXCL_LINE */
        }
    }
    PyObject *bound = needs_predicate ? PyTuple_Pack(2, predicate_rules, star) : Py_NewRef(Py_None);
    if (bound == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        goto done;       /* GCOVR_EXCL_LINE */
    }
    PyObject *predicate = needs_predicate ? PyCFunction_New(&BLEACH_PREDICATE_DEF, bound) : Py_NewRef(Py_None);
    Py_DECREF(bound);
    if (predicate == NULL) { /* GCOVR_EXCL_BR_LINE: the bound function only fails on allocation failure */
        goto done;           /* GCOVR_EXCL_LINE */
    }
    result = PyTuple_Pack(2, names, predicate);
    Py_DECREF(predicate);
done:
    Py_XDECREF(names);
    Py_XDECREF(rules);
    Py_XDECREF(star);
    return result;
}

TH_NODE_API(, PyObject *, turbohtml_sanitize, (PyObject * module, PyObject *args), (module, args),
            (PyObject * module, PyObject *args), node_argument(PyModule_GetState(module), args, NULL, 0, NULL), NULL) {
    PyObject *source;
    PyObject *removed = NULL;
    int inner = 0;
    sanitizer s = {0};
    s.clone_credit = TH_CLONE_ALLOWANCE;
    if (!PyArg_ParseTuple(args, "OOOOppipOOOOOOOOpOOOpOOppppOppp:_sanitize", &source, &s.tags, &s.attributes,
                          &s.url_schemes, &s.allow_relative, &s.allow_fragments, &s.on_disallowed, &s.strip_comments,
                          &s.add_link_rel, &s.attribute_filter, &s.set_attributes, &s.remove_with_content,
                          &s.css_properties, &s.attribute_prefixes, &s.attribute_values, &s.media_hosts,
                          &s.strip_templates, &removed, &s.allowed_styles, &s.transform_tags, &s.isolate_named_props,
                          &s.custom_element_check, &s.custom_attribute_check, &s.allow_customized_builtins,
                          &s.allow_html, &s.allow_svg, &s.allow_mathml, &s.attribute_predicate, &s.bleach_url_policy,
                          &s.xml, &inner)) {
        return NULL;
    }
    s.removed = removed == Py_None ? NULL : removed;
    s.replayable_attributes = inner && s.custom_element_check == Py_None && s.custom_attribute_check == Py_None &&
                              !s.isolate_named_props && PyDict_GET_SIZE(s.set_attributes) == 0 &&
                              PyDict_GET_SIZE(s.transform_tags) == 0;
    s.static_attributes = s.replayable_attributes && s.attribute_predicate == Py_None && s.attribute_filter == Py_None;
    s.bleach_raw_values = bleach_predicate_is_bound(s.attribute_predicate);
    if (s.bleach_raw_values < 0) { /* GCOVR_EXCL_BR_LINE: unexpected C API error */
        return NULL;               /* GCOVR_EXCL_LINE */
    }
    if (require_anyset(s.tags, "tags") < 0 || require_anyset(s.url_schemes, "url_schemes") < 0 ||
        require_anyset(s.remove_with_content, "remove_with_content") < 0 ||
        require_anyset(s.css_properties, "css_properties") < 0 ||
        require_anyset(s.attribute_prefixes, "attribute_prefixes") < 0 ||
        require_anyset(s.media_hosts, "media_hosts") < 0 || require_prefixes(s.attribute_prefixes) < 0) {
        return NULL;
    }
    th_node *root;
    PyObject *retained_source = NULL;
    if (PyUnicode_Check(source)) {
        s.bleach_raw_urls =
            s.bleach_url_policy && PyUnicode_FindChar(source, '&', 0, PyUnicode_GET_LENGTH(source), 1) >= 0;
        s.tree = th_tree_parse_fragment(PyUnicode_KIND(source), PyUnicode_DATA(source), PyUnicode_GET_LENGTH(source),
                                        "div", 3, 0, s.bleach_raw_values || s.bleach_raw_urls, 0, 0);
        if (s.tree == NULL) {        /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        root = th_tree_document(s.tree);
        retained_source = source;
        s.from_parse = 1;
    } else {
        th_tree *source_tree;
        th_node *source_root;
#ifndef Py_GIL_DISABLED
        if (turbohtml_node_borrow(module, source, &source_tree, &source_root) < 0) { /* GCOVR_EXCL_BR_LINE: the typed
                                                                                     facade passes str or Element */
            return NULL; /* GCOVR_EXCL_LINE: private-call type error */
        }
#endif
        s.tree = th_tree_new();
        if (s.tree == NULL) {        /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        }
#ifdef Py_GIL_DISABLED
        node_guard source_guard;
        node_guard_begin(&source_guard, is_node(source, PyModule_GetState(module)) ? (NodeObject *)source : NULL, NULL);
        if (turbohtml_node_borrow(module, source, &source_tree, &source_root) < 0) { /* GCOVR_EXCL_BR_LINE: the typed
                                                                                     facade passes str or Element */
            node_guard_end(&source_guard);
            th_tree_free(s.tree);
            return NULL; /* GCOVR_EXCL_LINE: private-call type error */
        }
#endif
        th_tree_set_xml(s.tree, th_tree_is_xml(source_tree));
#ifdef Py_GIL_DISABLED
        root = th_tree_copy_node(s.tree, source_tree, source_root);
        node_guard_end(&source_guard);
#else
        Py_BEGIN_CRITICAL_SECTION(turbohtml_node_handle(source));
        root = th_tree_copy_node(s.tree, source_tree, source_root);
        Py_END_CRITICAL_SECTION();
#endif
    }
    if (root == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        th_tree_free(s.tree);    /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
    }
    /* The output omits the root, so its namespace and raw-text rules must not affect the children. */
    if (inner && !s.xml && !s.from_parse && root->type == TH_NODE_ELEMENT) {
        th_node *fragment = th_tree_make_fragment(s.tree);
        if (fragment == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            th_tree_free(s.tree);    /* GCOVR_EXCL_LINE: allocation-failure path */
            return PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        }
        for (th_node *child = root->first_child, *next; child != NULL; child = next) {
            next = child->next_sibling;
            th_node_remove(child);
            th_node_append_child(fragment, child);
        }
        root = fragment;
    }
    s.star = PyUnicode_InternFromString("*");
    if (s.star == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        th_tree_free(s.tree); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;          /* GCOVR_EXCL_LINE */
    }
    s.re_search = PyUnicode_InternFromString("search"); /* interned once; the style scrubber calls Pattern.search */
    if (s.re_search == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(s.star);     /* GCOVR_EXCL_LINE */
        th_tree_free(s.tree);  /* GCOVR_EXCL_LINE */
        return NULL;           /* GCOVR_EXCL_LINE */
    }
    s.wildcard_attrs = PyDict_GetItemWithError(s.attributes, s.star);
    if (s.wildcard_attrs == NULL && PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: the "*" lookup cannot itself error */
        Py_DECREF(s.star);                              /* GCOVR_EXCL_LINE */
        Py_DECREF(s.re_search);                         /* GCOVR_EXCL_LINE */
        th_tree_free(s.tree);                           /* GCOVR_EXCL_LINE */
        return NULL;                                    /* GCOVR_EXCL_LINE */
    }
    s.root = root;
    int failed = 0;
    if ((s.bleach_raw_values || s.bleach_raw_urls) &&
        retained_source != NULL) {                     /* GCOVR_EXCL_BR_LINE: raw checks require source text */
        failed = collect_bleach_origins(&s, root) < 0; /* GCOVR_EXCL_BR_LINE: origin-map allocation failure */
    }
    /* balance the HTML output before any template collapse joins escaped tags into neighboring text. Fresh parser
       output needs it only after a flagged reparse hazard (settle_hoisted handles the walk's own edits); a
       node-entrypoint tree, hand built or mutated after a parse, carries no stability guarantee, so it always gets it.
       A table-part root balances after the walk, since its own fostering and implied wrappers need its final children.
     */
    int balance = !s.xml && (!s.from_parse || th_tree_reparse_hazard(s.tree));
    int balance_in_walk = balance && !balancer_defers(root, balancer_rule(root->atom));
    s.ns_scope = th_tree_is_xml(s.tree) && s.xml && !(s.allow_html && s.allow_svg && s.allow_mathml);
    if (!failed && s.ns_scope) { /* GCOVR_EXCL_BR_LINE: only origin-map allocation failure sets failed here */
        failed = ns_scope_enter_root(&s, root) < 0; /* GCOVR_EXCL_BR_LINE: allocation failure */
    }
    if (!failed) { /* GCOVR_EXCL_BR_LINE: only allocation failure skips the walk */
        /* the fragment root is kept context */
        failed = (balance_in_walk ? sanitize_balanced_children(&s, root) : sanitize_children(&s, root, 1)) < 0;
    }
    if (!failed && !s.xml && !balance_in_walk && (balance || s.balance_edited)) {
        failed = balance_subtree(&s, root, 1) < 0;
    }
    if (!failed && s.omitted_wrapper) {
        failed = unwrap_omitted_implied(&s, root) < 0;
    }
    if (!failed && s.strip_templates) {
        failed = strip_tree_templates(&s, root) < 0;
    }
    Py_XDECREF(s.prefix_tuple);
    PyMem_Free(s.bleach_origins);
    PyMem_Free(s.integration_points.entries);
    th_clone_seen_free(s.clone_seen);
    PyMem_Free(s.safe_attrs);
    PyMem_Free(s.removed_seen);
    PyMem_Free(s.ns_decls);
    PyMem_Free(s.ns_innermost);
    PyMem_Free(s.ns_name);
    Py_DECREF(s.star);
    Py_DECREF(s.re_search);
    if (failed) {
        th_tree_free(s.tree);
        /* a callback or Python API call sets its own exception; a failed tree allocation sets none */
        return PyErr_Occurred() ? NULL : PyErr_NoMemory(); /* GCOVR_EXCL_BR_LINE: allocation failure */
    }
    if (retained_source == NULL) {
        return wrap_fresh_tree_node(PyModule_GetState(module), s.tree, root);
    }
    module_state *state = PyModule_GetState(module);
    PyObject *handle = handle_new(state, s.tree, retained_source, Py_None, 0);
    if (handle == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        th_tree_free(s.tree); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;          /* GCOVR_EXCL_LINE */
    }
    PyObject *wrapped = node_wrap(state, handle, root);
    Py_DECREF(handle);
    return wrapped;
}
