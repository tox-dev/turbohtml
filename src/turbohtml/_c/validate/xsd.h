/* XSD 1.0 structural validation over the parse_xml instance tree, interpreting the
   compiled schema's symbol table and the schema tree's particles directly. Content
   models (sequence / choice / all with minOccurs / maxOccurs, group and element refs)
   match with an NFA-style reachable-position set so repetition needs no backtracking;
   simple types resolve to a built-in datatype plus the constraining facets gathered
   from the restriction chain. Included once into validate/schema.c; every definition
   is static. */

#ifndef TURBOHTML_VALIDATE_XSD_H
#define TURBOHTML_VALIDATE_XSD_H

#ifndef TH_NOINLINE
#if defined(_MSC_VER)
#define TH_NOINLINE __declspec(noinline)
#elif defined(__GNUC__) || defined(__clang__)
#define TH_NOINLINE __attribute__((noinline))
#else
#define TH_NOINLINE
#endif
#endif

#if defined(_MSC_VER)
#define XSD_FORCEINLINE __forceinline
#else
#define XSD_FORCEINLINE inline __attribute__((always_inline))
#endif

/* An expected element name plus the declaration that supplies its type. */
typedef struct edecl {
    const Py_UCS4 *uri;
    Py_ssize_t uri_len;
    const Py_UCS4 *local;
    Py_ssize_t local_len;
    th_node *decl;
} edecl;

typedef struct {
    edecl *items;
    Py_ssize_t count, cap;
} edecl_vec;

/* Whether `node` is an XSD element whose local name is one of the listed particles. */
static int xsd_is_particle(const th_schema *schema, th_node *node, const char *const *locals, size_t count) {
    for (size_t index = 0; index < count; index++) {
        if (is_schema_el(schema, node, XSD_NS, locals[index])) {
            return 1;
        }
    }
    return 0;
}

static const char *const XSD_MODEL_GROUPS[] = {"sequence", "choice", "all"};
static const char *const XSD_PARTICLES[] = {"element", "sequence", "choice", "all", "group", "any"};

/* Validation reads every property of a declaration (ref, name, type, use, minOccurs, ...) from the attributes of a
   schema element, again for each instance element that meets the declaration. A schema element may carry any number
   of attributes: namespace declarations, annotations from other namespaces, names XSD gives no meaning. Scanning them
   made each read cost the length of the list, so xsd_compile sorts every list this long by name, once, and
   xsd_attr_find binary-searches it. A shorter list is scanned, in the order it was written. */
#define XSD_MIN_SORTED_ATTRS 16

typedef struct {
    const char *name;
    Py_ssize_t name_len;
    th_node_attr attr;
} xattr_key;

/* Names are compared bytewise and shorter-first on a tie, the order memcmp gives UTF-8 names; they need not be
   NUL-terminated. */
static int xsd_name_order(const char *left, Py_ssize_t left_len, const char *right, Py_ssize_t right_len) {
    const int order = memcmp(left, right, (size_t)(left_len < right_len ? left_len : right_len));
    return order != 0 ? order : (left_len > right_len) - (left_len < right_len);
}

static int xsd_attr_key_order(const void *left, const void *right) {
    const xattr_key *a = left, *b = right;
    return xsd_name_order(a->name, a->name_len, b->name, b->name_len);
}

/* qsort hands its comparator no tree to read a name atom with, so each list is sorted through the names copied into
   xattr_key. The schema tree is private to the schema and XML allows a name once per element, so the order of a list
   carries no meaning; this runs before anything keeps a pointer into one. */
static void xsd_sort_attrs(th_schema *schema) {
    for (th_node *node = schema->root; node != NULL; node = preorder_next(node, schema->root)) {
        if (node->type != TH_NODE_ELEMENT || node->attr_count < XSD_MIN_SORTED_ATTRS) {
            continue;
        }
        xattr_key *keys = arena_alloc(&schema->mem, (size_t)node->attr_count * sizeof(xattr_key));
        if (keys == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return;         /* GCOVR_EXCL_LINE */
        }
        for (Py_ssize_t index = 0; index < node->attr_count; index++) {
            keys[index].attr = node->attrs[index];
            keys[index].name = th_attr_name(schema->tree, node->attrs[index].name_atom, &keys[index].name_len);
        }
        qsort(keys, (size_t)node->attr_count, sizeof(xattr_key), xsd_attr_key_order);
        for (Py_ssize_t index = 0; index < node->attr_count; index++) {
            node->attrs[index] = keys[index].attr;
        }
    }
}

/* The attribute called `name` in a list xsd_sort_attrs has sorted, or NULL. */
static TH_NOINLINE const th_node_attr *xsd_attr_find(th_tree *tree, const th_node *node, const char *name,
                                                     Py_ssize_t name_len) {
    Py_ssize_t low = 0, high = node->attr_count;
    while (low < high) {
        const Py_ssize_t middle = low + (high - low) / 2;
        Py_ssize_t len = 0;
        const char *bytes = th_attr_name(tree, node->attrs[middle].name_atom, &len);
        const int order = xsd_name_order(bytes, len, name, name_len);
        if (order == 0) {
            return &node->attrs[middle];
        }
        if (order < 0) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return NULL;
}

/* inline, so that the scan of a short list stays specialized for the literal name of each call */
static inline const Py_UCS4 *xsd_attr(th_tree *tree, th_node *node, const char *name, Py_ssize_t *out_len) {
    const Py_ssize_t name_len = (Py_ssize_t)strlen(name);
    const th_node_attr *attr = node->attr_count < XSD_MIN_SORTED_ATTRS ? attr_exact(tree, node, name, name_len)
                                                                       : xsd_attr_find(tree, node, name, name_len);
    if (attr == NULL) {
        return NULL;
    }
    *out_len = attr->value_len;
    return attr->value;
}

/* Whether a resolved namespace URI is the XSD namespace. */
static int is_xsd_uri(const Py_UCS4 *uri, Py_ssize_t uri_len) {
    if (uri == NULL) {
        return 0;
    }
    return u_eq_ascii(uri, uri_len, XSD_NS);
}

/* -1 means unbounded. Larger counts than the matcher can represent saturate instead of wrapping. */
static int xsd_read_occurs(th_tree *tree, th_node *particle, int maximum, int *result) {
    const char *name = maximum ? "maxOccurs" : "minOccurs";
    const th_node_attr *attr = attr_exact(tree, particle, name, (Py_ssize_t)strlen(name));
    if (attr == NULL) {
        *result = 1;
        return 0;
    }
    const Py_UCS4 *value = attr->value;
    Py_ssize_t len = attr->value_len;
    TH_WORK_STEPS_ADD(len);
    dt_trim_bound(&value, &len);
    if (maximum && u_eq_ascii(value, len, "unbounded")) {
        *result = -1;
        return 0;
    }
    const Py_ssize_t count = facet_limit(value, len);
    if (count < 0 || !dt_check_lexical(DT_INTEGER, value, len)) {
        PyErr_Format(PyExc_ValueError, "invalid %s value", name);
        return -1;
    }
    *result = count > INT_MAX ? INT_MAX : (int)count;
    return 0;
}

/* The significant digits of an occurs count xsd_read_occurs saturated, past its sign and leading zeros, so two such
   counts compare by length, then digit by digit; `text` gets them to name the count, cut to its size with "...". */
static strspan xsd_occurs_digits(th_tree *tree, th_node *particle, const char *name, char *text, size_t size) {
    const th_node_attr *attr = attr_exact(tree, particle, name, (Py_ssize_t)strlen(name));
    const Py_UCS4 *digits = attr->value;
    Py_ssize_t len = attr->value_len;
    dt_trim_bound(&digits, &len);
    while (*digits == '+' || *digits == '0') {
        digits++;
        len--;
    }
    const int cut = (size_t)len >= size;
    const size_t shown = cut ? size - 4 : (size_t)len;
    for (size_t index = 0; index < shown; index++) {
        text[index] = (char)digits[index];
    }
    snprintf(text + shown, size - shown, "%s", cut ? "..." : "");
    return (strspan){.ptr = digits, .len = len};
}

/* Whether a form value, a formChoice, says qualified: 1 for qualified, 0 for unqualified and -1 for any other value,
   which xsd_require_form and xsd_form_default refuse. formChoice derives from NMTOKEN, so the value is
   whitespace-collapsed first. */
static int xsd_form_qualified(const Py_UCS4 *form, Py_ssize_t len) {
    while (len > 0 && is_xml_space(form[len - 1])) {
        len--;
    }
    while (len > 0 && is_xml_space(*form)) {
        form++;
        len--;
    }
    return u_eq_ascii(form, len, "qualified") ? 1 : u_eq_ascii(form, len, "unqualified") ? 0 : -1;
}

/* The (uri, local) an element particle expects, plus the declaration carrying its type
   (the referenced global element for a ref, else the particle itself). */
static void xsd_element_resolve(th_schema *schema, th_node *particle, edecl *out) {
    th_tree *tree = schema->tree;
    const qname *ref = &schema_node_refs(schema, particle)->ref;
    if (ref->local != NULL) {
        out->local = ref->local;
        out->local_len = ref->local_len;
        out->uri = schema->target_ns;
        out->uri_len = schema->target_ns_len;
        /* xsd_compile has already rejected an element ref that resolves to nothing */
        out->decl = named_find(&schema->elements, ref->local, ref->local_len);
        return;
    }
    Py_ssize_t name_len = 0;
    const Py_UCS4 *name = xsd_attr(tree, particle, "name", &name_len);
    out->local = name;
    out->local_len = name_len;
    out->decl = particle;
    /* an element particle always has a parent (its model group or the schema); a local one's form attribute, else the
       schema's elementFormDefault, says whether its name is in the target namespace (XSD 1.0 3.3.2) */
    int global = is_schema_el(schema, particle->parent, XSD_NS, "schema");
    Py_ssize_t form_len = 0;
    const Py_UCS4 *form = global ? NULL : xsd_attr(tree, particle, "form", &form_len);
    if (global || (form != NULL ? xsd_form_qualified(form, form_len) == 1 : schema->element_qualified)) {
        out->uri = schema->target_ns;
        out->uri_len = schema->target_ns_len;
    } else {
        out->uri = NULL;
        out->uri_len = 0;
    }
}

static int qname_eq(const qname *name, const edecl *want) {
    if (!u_eq_u(name->local, name->local_len, want->local, want->local_len)) {
        return 0;
    }
    return u_eq_u(name->uri, name->uri_len, want->uri, want->uri_len);
}

/* The children validation asks a schema element for by name. xsd_cache_facets enters each one under its parent, so a
   lookup no longer scans the parent's children, which cost every instance element that looked as many steps as the
   schema had children. */
enum {
    XSD_COMPLEX_TYPE,
    XSD_SIMPLE_TYPE,
    XSD_COMPLEX_CONTENT,
    XSD_SIMPLE_CONTENT,
    XSD_EXTENSION,
    XSD_RESTRICTION,
    XSD_SEQUENCE, /* the content models, in the order xsd_content_model prefers them */
    XSD_CHOICE,
    XSD_ALL,
    XSD_GROUP,
    XSD_ELEMENT,
    XSD_ANY,
    XSD_ATTRIBUTE,
    XSD_ATTRIBUTE_GROUP,
    XSD_ANY_ATTRIBUTE,
    XSD_CHILD_KINDS
};

static const char *const XSD_CHILD_NAMES[XSD_CHILD_KINDS] = {
    "complexType", "simpleType", "complexContent", "simpleContent", "extension", "restriction", "sequence",
    "choice",      "all",        "group",          "element",       "any",       "attribute",   "attributeGroup",
    "anyAttribute"};

#define XSD_NO_ENTRY SIZE_MAX

/* A child of a schema element that validation reads, with the kind it was classified under. */
typedef struct {
    th_node *node;
    int kind;
    const struct xnode *own; /* the child's xnodes record */
} xchild;

/* An xs:choice whose every branch is an element that occurs at most once, which the matcher looks a child up in by name
   instead of trying each branch on it; see xsd_index_choices. */
typedef struct xchoice {
    edecl *branches; /* each branch's expected name and declaration, sorted by name, then by declaration */
    Py_ssize_t count;
    int optional;               /* a branch has minOccurs="0", so the choice may match nothing */
    int search_steps;           /* the probes a search of the branches takes, one more than log2 of their count */
    const struct xnode **heads; /* the branches that declare a substitution group head with members */
    Py_ssize_t head_count;
} xchoice;

typedef struct xchild_entry {
    th_node *first[XSD_CHILD_KINDS]; /* the first child of each name */
    th_node *model_group;            /* the first sequence, choice or all child, whichever leads */
    xchild *particles;               /* the element, model group, group and any children, in document order */
    size_t particle_count, particle_cap;
    xchild *attrs; /* every child xsd_collect_attrs reads, in document order */
    size_t attr_count, attr_cap;
    const xchoice *choice; /* an xs:choice of elements, indexed by name */
} xchild_entry;

typedef struct {
    named_vec names;
    int local, target, other;
} xwild;

/* A schema element as xsd_cache_facets classified it on its visit, so its children read the kind instead of asking
   again. */
typedef struct xnode {
    size_t children;  /* its child entry, or XSD_NO_ENTRY */
    struct xnode *up; /* its parent's record, NULL for the root */
    /* An xs:element or xs:attribute as validation reads it on every instance node, resolved once xsd_compile has
       checked the schema (see xsd_resolve_decls): the expected name and the declaration a ref names (else the node
       itself), and for an attribute its own use. want.decl stays NULL until then. */
    edecl want;
    /* An attribute use: the node whose fixed value it keeps, its own or else its declaration's, or NULL. */
    th_node *fixed;
    uint64_t hash; /* named_hash of want.local, for an attribute */
    xwild *wild;
    th_node *reference;
    /* The declared types an xs:element or xs:attribute type= outside the XSD namespace names, resolved once so
       validation does not hash the name for each instance. */
    th_node *complex_type, *simple_type;
    int minimum, maximum;
    int use;
    /* A complexType or simpleType: its index in schema->types. An element declaration: the type it validates
       against, its own or the one its substitution group head has, read once xsd_build_types has run. */
    int type;
    /* An element declaration: the methods its block and final attributes name (XSD_DERIVE_*), and its abstract and
       nillable attributes. */
    unsigned char block, final, abstract, nillable;
    /* An xs:element or xs:attribute: the XSD_VALUE_* bits of the default and fixed attributes it writes, read once on
       the walk so the later passes over every declaration skip those without one. */
    unsigned char value_constraint;
    th_node *head; /* a global element: the head its substitutionGroup names, else NULL */
    /* A global element: the heads its substitutionGroup chain reaches, and its span in a preorder walk of the forest
       those chains make, which holds the span of every element whose chain reaches it. stand_ins is the first of its
       `heads` bits in schema->stand_ins, the k-th set when it may stand in for the head k steps up its chain, and
       member_count counts the elements that may stand in for it. */
    int heads, enter, leave;
    /* its XSD_CHILD_NAMES kind, or XSD_CHILD_KINDS; here, beside the other ints, so no padding grows the record */
    int kind;
    size_t stand_ins;
    Py_ssize_t member_count;
} xnode;

enum { XSD_USE_OPTIONAL, XSD_USE_REQUIRED, XSD_USE_PROHIBITED };
enum { XSD_VALUE_DEFAULT = 1, XSD_VALUE_FIXED = 2 };

/* The xnodes record of a schema element, whose qname schema_node_qname returned as `name`: that qname sits in the
   element's sqnames entry, and xnodes shares the sqnames index. */
static xnode *xsd_xnode(const th_schema *schema, const qname *name) {
    const sqname_entry *at = (const sqname_entry *)((const char *)name - offsetof(sqname_entry, name));
    return &schema->xnodes[at - schema->sqnames];
}

/* xsd_element_resolve's answer, read from the particle's record once xsd_resolve_decls has filled it. */
static void xsd_element_name(th_schema *schema, th_node *particle, edecl *out) {
    if (schema->decls_resolved) {
        *out = xsd_xnode(schema, schema_node_qname(schema, particle))->want;
        return;
    }
    xsd_element_resolve(schema, particle, out);
}

/* The entry of a schema element; a node with none of these children has no entry and reads as the empty one. Only
   validation may ask, because xsd_cache_facets fills the entries as it walks. */
static const xchild_entry *xsd_child_entry(const th_schema *schema, th_node *node) {
    static const xchild_entry childless = {0};
    const size_t children = xsd_xnode(schema, schema_node_qname(schema, node))->children;
    return children == XSD_NO_ENTRY ? &childless : &schema->child_entries[children];
}

/* The first XSD child of `node` of the kind XSD_CHILD_NAMES names, or NULL. */
static th_node *xsd_child(const th_schema *schema, th_node *node, int kind) {
    return xsd_child_entry(schema, node)->first[kind];
}

/* The named group a group ref particle resolves to, or NULL for a group without ref, which has no model group. */
static th_node *xsd_group_target(th_schema *schema, th_node *group_ref) {
    TH_WORK_STEP();
    return xsd_xnode(schema, schema_node_qname(schema, group_ref))->reference;
}

/* The model group child of a group definition, found by scanning its children: the compile walks ask before the
   child entries are sorted, so they cannot use xsd_group_model. */
static th_node *xsd_scan_model(th_schema *schema, th_node *group) {
    for (th_node *child = group->first_child; child != NULL; child = child->next_sibling) {
        if (xsd_is_particle(schema, child, XSD_MODEL_GROUPS, 3)) {
            return child;
        }
    } /* GCOVR_EXCL_LINE: llvm miscredits this loop-exit brace when the group has no model group */
    return NULL;
}

/* The model group of a group ref particle, or NULL for a group without ref. */
static th_node *xsd_scan_group_model(th_schema *schema, th_node *group_ref) {
    th_node *group = xsd_group_target(schema, group_ref);
    return group == NULL ? NULL : xsd_scan_model(schema, group);
}

/* Resolve a group ref particle to the group's model-group child (sequence/choice/all). */
static th_node *xsd_group_model(th_schema *schema, th_node *group_ref) {
    return xsd_child_entry(schema, xsd_group_target(schema, group_ref))->model_group;
}

/* The xs:all a group ref resolves to, or NULL when its model group is not an xs:all. */
static th_node *xsd_group_all(th_schema *schema, th_node *group_ref) {
    th_node *model = xsd_group_model(schema, group_ref);
    return is_schema_el(schema, model, XSD_NS, "all") ? model : NULL;
}

/* The one list of a validate() call that each element refills with its attribute and element declarations: a list per
   instance would stay in the arena, which frees nothing until validation ends. */
static edecl_vec edecl_list(const th_schema *schema) {
    return (edecl_vec){schema->edecl_items, 0, schema->edecl_cap};
}

/* Make room in vec for `need` items, at least doubling, so a caller that knows how many it adds grows it once. */
static int edecl_reserve(th_schema *schema, edecl_vec *vec, Py_ssize_t need) {
    if (need > vec->cap) {
        Py_ssize_t next = vec->cap ? vec->cap * 2 : TH_INITIAL_CAPACITY(8);
        if (next < need) {
            next = need;
        }
        edecl *grown = arena_alloc(&schema->mem, (size_t)next * sizeof(edecl));
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        if (vec->count > 0) {
            memcpy(grown, vec->items, (size_t)vec->count * sizeof(edecl));
        }
        vec->items = grown;
        vec->cap = next;
        schema->edecl_items = grown;
        schema->edecl_cap = next;
    }
    return 0;
}

static int edecl_push(th_schema *schema, edecl_vec *vec, const edecl *item) {
    if (edecl_reserve(schema, vec, vec->count + 1) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;                                        /* GCOVR_EXCL_LINE */
    }
    vec->items[vec->count++] = *item;
    return 0;
}

static int edecl_push_wild(th_schema *schema, edecl_vec *vec, const edecl *item) {
    if (vec->count == vec->cap) {
        Py_ssize_t next = vec->cap ? vec->cap * 2 : TH_INITIAL_CAPACITY(8);
        edecl *grown = arena_alloc(&schema->mem, (size_t)next * sizeof(edecl));
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        if (vec->count > 0) {
            memcpy(grown, vec->items, (size_t)vec->count * sizeof(edecl));
        }
        vec->items = grown;
        vec->cap = next;
        schema->wild_items = grown;
        schema->wild_cap = next;
    }
    vec->items[vec->count++] = *item;
    return 0;
}

/* Gather every element declaration reachable in a particle so a child can find its
   type by name (unique-particle-attribution makes the name→decl mapping unambiguous). */
static void xsd_collect_edecls(th_schema *schema, th_node *particle, edecl_vec *vec) {
    if (schema_stack_low(schema)) {
        return;
    }
    if (is_schema_el(schema, particle, XSD_NS, "element")) {
        edecl want;
        xsd_element_name(schema, particle, &want);
        edecl_push(schema, vec, &want);
        return;
    }
    if (is_schema_el(schema, particle, XSD_NS, "group")) {
        xsd_collect_edecls(schema, xsd_group_model(schema, particle), vec);
        return;
    }
    const xchild_entry *members = xsd_child_entry(schema, particle);
    for (size_t index = 0; index < members->particle_count; index++) {
        if (members->particles[index].kind != XSD_ANY) {
            xsd_collect_edecls(schema, members->particles[index].node, vec);
        }
    }
}

/* ---- content-model position-set matcher ---- */

/* The child positions a particle can stop at. items lists each position once and member flags it, so making, clearing
   and combining a set costs the positions it holds and not the element's child count. */
typedef struct {
    char *member;
    Py_ssize_t *items;
    Py_ssize_t count;
    Py_ssize_t size;            /* nchildren + 1 */
    struct posset_spare *block; /* the allocation holding items and member, handed back by posset_free */
} posset;

/* The bytes of a position set no matcher holds any more, kept for the next one to take. */
typedef struct posset_spare {
    size_t bucket;
    struct posset_spare *next;
    Py_ssize_t items[];
} posset_spare;

static int posset_empty(const posset *set) {
    return set->count == 0;
}

/* Returns whether the set gained the position. */
static int posset_add(posset *set, Py_ssize_t index) {
    if (set->member[index]) {
        return 0;
    }
    set->member[index] = 1;
    set->items[set->count++] = index;
    return 1;
}

static void posset_or(posset *into, const posset *from) {
    for (Py_ssize_t index = 0; index < from->count; index++) {
        posset_add(into, from->items[index]);
    }
}

static void posset_clear(posset *set) {
    for (Py_ssize_t index = 0; index < set->count; index++) {
        set->member[set->items[index]] = 0;
    }
    set->count = 0;
}

static void posset_copy(posset *into, const posset *from) {
    posset_clear(into);
    posset_or(into, from);
}

static int posset_subset(const posset *left, const posset *right) {
    for (Py_ssize_t index = 0; index < left->count; index++) {
        if (!right->member[left->items[index]]) {
            return 0;
        }
    }
    return 1;
}

/* The arena releases nothing until validation ends. Alternating child counts must leave both sizes reusable. */
static posset posset_alloc(th_schema *schema, Py_ssize_t size) {
    size_t bucket = 0;
    for (size_t remaining = (size_t)size - 1; remaining != 0; remaining >>= 1) {
        bucket++;
    }
    const size_t capacity = (size_t)1 << bucket;
    posset_spare *spare = schema->posset_spares[bucket];
    if (spare == NULL) {
        const size_t limit = (SIZE_MAX - sizeof(posset_spare)) / (sizeof(Py_ssize_t) + 1);
        if (capacity > limit) {        /* GCOVR_EXCL_BR_LINE: overflow */
            schema->mem.no_memory = 1; /* GCOVR_EXCL_LINE */
            return (posset){0};        /* GCOVR_EXCL_LINE */
        }
        spare = arena_alloc(&schema->mem, sizeof(posset_spare) + capacity * (sizeof(Py_ssize_t) + 1));
        if (spare == NULL) {    /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return (posset){0}; /* GCOVR_EXCL_LINE */
        }
        spare->bucket = bucket;
        memset(spare->items + capacity, 0, capacity);
    } else {
        schema->posset_spares[bucket] = spare->next;
    }
    return (posset){(char *)(spare->items + capacity), spare->items, 0, size, spare};
}

/* Clears the set, so the block the next matcher takes starts with no position flagged. */
static void posset_free(th_schema *schema, posset *set) {
    posset_clear(set);
    const size_t bucket = set->block->bucket;
    set->block->next = schema->posset_spares[bucket];
    schema->posset_spares[bucket] = set->block;
}

static void xsd_match_once(th_schema *schema, th_tree *inst, th_node *particle, th_node **children, const posset *in,
                           posset *out);
static th_node *xsd_member_find(const th_schema *schema, const xnode *head, const qname *name);
static int xsd_stands_in(const th_schema *schema, const xnode *own, int up);
static int xsd_member_of(const th_schema *schema, const xnode *own, const xnode *head);
static void xsd_match_choice(th_schema *schema, const xchild_entry *members, const posset *in, posset *out);

enum { WILD_STRICT, WILD_LAX, WILD_SKIP };

static int xsd_process_contents(th_schema *schema, th_node *wild) {
    Py_ssize_t len = 0;
    const Py_UCS4 *value = xsd_attr(schema->tree, wild, "processContents", &len);
    if (value != NULL && u_eq_ascii(value, len, "skip")) {
        return WILD_SKIP;
    }
    return value != NULL && u_eq_ascii(value, len, "lax") ? WILD_LAX : WILD_STRICT;
}

static int xsd_compile_wild(th_schema *schema, th_node *wild, xnode *own) {
    own->wild = NULL;
    Py_ssize_t spec_len = 0;
    const Py_UCS4 *spec = xsd_attr(schema->tree, wild, "namespace", &spec_len);
    if (spec == NULL) {
        return 0;
    }
    xwild *rule = arena_alloc(&schema->mem, sizeof(xwild));
    if (rule == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    *rule = (xwild){0};
    Py_ssize_t at = 0;
    for (;;) {
        while (at < spec_len && is_xml_space(spec[at])) {
            at++;
        }
        if (at == spec_len) {
            own->wild = rule;
            return named_index(schema, &rule->names);
        }
        const Py_UCS4 *token = spec + at;
        while (at < spec_len && !is_xml_space(spec[at])) {
            at++;
        }
        const Py_ssize_t len = spec + at - token;
        if (u_eq_ascii(token, len, "##any")) {
            return 0;
        }
        if (u_eq_ascii(token, len, "##other")) {
            rule->other = 1;
        } else if (u_eq_ascii(token, len, "##local")) {
            rule->local = 1;
        } else if (u_eq_ascii(token, len, "##targetNamespace")) {
            rule->target = 1;
        } else if (named_push(schema, &rule->names, token, len, wild) < 0) { /* GCOVR_EXCL_BR_LINE: OOM */
            return -1;                                                       /* GCOVR_EXCL_LINE */
        }
    }
}

static int xsd_wild_admits(const th_schema *schema, th_node *wild, const Py_UCS4 *uri, Py_ssize_t uri_len) {
    TH_WORK_STEP();
    const xwild *rule = xsd_xnode(schema, schema_node_qname(schema, wild))->wild;
    if (rule == NULL) {
        return 1;
    }
    if (uri_len == 0) {
        return rule->local || (rule->target && schema->target_ns_len == 0);
    }
    const int target = u_eq_u(uri, uri_len, schema->target_ns, schema->target_ns_len);
    return (target ? rule->target : rule->other) || named_find(&rule->names, uri, uri_len) != NULL;
}

/* A local name no element particle has, so the matcher passes a child carrying it to wildcards only. */
static const Py_UCS4 XSD_NO_PARTICLE_NAME[1] = {' '};

/* The claims of one complex element's children: the wildcard that consumed each child in the match, and in
   schema->element_claims the declaration an element particle took it with. */
static th_node **xsd_wild_claims(th_schema *schema, size_t count) {
    if (count > schema->wild_claim_cap) {
        size_t capacity, bytes;
        const int fits = th_grow_cap(count, schema->wild_claim_cap, 8, 2 * sizeof(th_node *), &capacity, &bytes);
        if (!fits) {     /* GCOVR_EXCL_BR_LINE: allocation size overflow */
            return NULL; /* GCOVR_EXCL_LINE */
        }
        th_node **grown = arena_alloc(&schema->mem, bytes);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return NULL;     /* GCOVR_EXCL_LINE */
        }
        schema->wild_claims = grown;
        schema->wild_claim_cap = capacity;
    }
    /* both kinds side by side, so one call clears them */
    schema->element_claims = schema->wild_claims + count;
    memset(schema->wild_claims, 0, 2 * count * sizeof(th_node *));
    return schema->wild_claims;
}

/* Positions also in the preceding round have already contributed their successors to the result. */
static void posset_remove_overlap(posset *current, const posset *previous) {
    Py_ssize_t kept = 0;
    for (Py_ssize_t i = 0; i < current->count; i++) {
        const Py_ssize_t pos = current->items[i];
        if (previous->member[pos]) {
            current->member[pos] = 0;
        } else {
            current->items[kept++] = pos;
        }
    }
    current->count = kept;
}

static void xsd_match_occurs(th_schema *schema, th_tree *inst, th_node *particle, th_node **children, const posset *in,
                             posset *out) {
    posset_clear(out);
    const xnode *own = xsd_xnode(schema, schema_node_qname(schema, particle));
    int min = own->minimum;
    const int max = own->maximum;
    posset cur = posset_alloc(schema, in->size);
    posset next = posset_alloc(schema, in->size);
    if (!cur.member || !next.member) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return;                        /* GCOVR_EXCL_LINE */
    }
    posset_copy(&cur, in);
    if (min == 0) {
        posset_copy(out, in);
    }
    for (int count = 0; count != max && !posset_empty(&cur); count++) {
        xsd_match_once(schema, inst, particle, children, &cur, &next);
        /* Only an empty match can preserve the earliest input position. Empty matches can fill any remaining
           minimum, so every position reached so far already qualifies. */
        if (count < min && posset_subset(&cur, &next)) {
            min = count;
            posset_copy(out, &cur);
        }
        if (count < min) {
            posset spare = cur;
            cur = next;
            next = spare;
            if (count + 1 == min) {
                posset_copy(out, &cur);
                if (min != max) {
                    posset_remove_overlap(&cur, &next);
                }
            }
        } else {
            posset_clear(&cur);
            for (Py_ssize_t index = 0; index < next.count; index++) {
                if (posset_add(out, next.items[index])) {
                    posset_add(&cur, next.items[index]);
                }
            }
        }
    }
    posset_free(schema, &next);
    posset_free(schema, &cur);
}

/* Records that an element particle took the child at `pos` with `decl`. With the Unique Particle Attribution check
   passed, every particle that takes a child after the children before it is the one particle that may (Structures
   3.8.6), so a later claim names the same declaration, which validates the child instead of the first declaration of
   its name. The matcher reads the model as that check does: an abstract declaration takes no child (3.3.6). */
static void xsd_claim_element(th_schema *schema, Py_ssize_t pos, th_node *decl) {
    schema->element_claims[pos] = decl;
}

static void xsd_match_once(th_schema *schema, th_tree *inst, th_node *particle, th_node **children, const posset *in,
                           posset *out) {
    posset_clear(out);
    /* From one position the walk is deterministic and visits each particle once per child it consumes, which no budget
       needs to bound. Only a set of positions, which an ambiguous model builds, draws on it. */
    if (in->count > 1) {
        if (schema->xsd_steps < in->count) {
            schema->xsd_steps = -1;
            return;
        }
        schema->xsd_steps -= in->count;
    }
    if (schema_stack_low(schema)) {
        return;
    }
    /* xsd_cache_facets classified the particle at compile time, so a visit reads its kind rather than comparing
       names */
    const int kind = xsd_xnode(schema, schema_node_qname(schema, particle))->kind;
    if (kind == XSD_ELEMENT) {
        edecl want;
        xsd_element_name(schema, particle, &want);
        const xnode *head = xsd_xnode(schema, schema_node_qname(schema, want.decl));
        for (Py_ssize_t index = 0; index < in->count; index++) {
            TH_WORK_STEP();
            Py_ssize_t pos = in->items[index];
            if (pos + 1 >= in->size) {
                continue;
            }
            const qname *name = &schema->child_names[pos];
            th_node *decl = qname_eq(name, &want) && !head->abstract ? want.decl
                            : head->member_count > 0                 ? xsd_member_find(schema, head, name)
                                                                     : NULL;
            if (decl != NULL) {
                xsd_claim_element(schema, pos, decl);
                posset_add(out, pos + 1);
            }
        }
        return;
    }
    if (kind == XSD_GROUP) {
        xsd_match_once(schema, inst, xsd_group_model(schema, particle), children, in, out);
        return;
    }
    if (kind == XSD_ANY) {
        for (Py_ssize_t index = 0; index < in->count; index++) {
            TH_WORK_STEP();
            Py_ssize_t pos = in->items[index];
            if (pos + 1 >= in->size) {
                continue;
            }
            const qname *name = &schema->child_names[pos];
            if (xsd_wild_admits(schema, particle, name->uri, name->uri_len)) {
                schema->wild_claims[pos] = particle;
                posset_add(out, pos + 1);
            }
        }
        return;
    }
    if (kind == XSD_CHOICE) {
        const xchild_entry *members = xsd_child_entry(schema, particle);
        if (members->choice != NULL) {
            xsd_match_choice(schema, members, in, out);
            return;
        }
        posset branch = posset_alloc(schema, in->size);
        if (branch.member == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return;                  /* GCOVR_EXCL_LINE */
        }
        for (size_t index = 0; index < members->particle_count; index++) {
            xsd_match_occurs(schema, inst, members->particles[index].node, children, in, &branch);
            posset_or(out, &branch);
        }
        posset_free(schema, &branch);
        return;
    }
    /* sequence: thread the position set through each child particle in order */
    posset cur = posset_alloc(schema, in->size);
    posset next = posset_alloc(schema, in->size);
    if (cur.member == NULL || next.member == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return;                                      /* GCOVR_EXCL_LINE */
    }
    posset_copy(&cur, in);
    const xchild_entry *members = xsd_child_entry(schema, particle);
    for (size_t index = 0; index < members->particle_count; index++) {
        xsd_match_occurs(schema, inst, members->particles[index].node, children, &cur, &next);
        posset spare = cur;
        cur = next;
        next = spare;
    }
    posset_copy(out, &cur);
    posset_free(schema, &next);
    posset_free(schema, &cur);
}

/* One element particle of an xs:all group. */
typedef struct {
    edecl want;
    int required; /* set on the first member of a name only: whether a valid instance has to contain that name */
} xall_member;

/* The element names of an xs:all group. Validation looks every child up by name, and a walk of the group per child cost
   particles x children; a sorted table, unlike a hashed one, cannot be flooded by a choice of names. */
typedef struct xall_entry {
    th_node *node;
    xall_member *members;   /* every element particle, in document order */
    xall_member **by_name;  /* the first member of each name, the one a child matches, sorted by name */
    xall_member **required; /* those of by_name a valid instance contains, in document order */
    Py_ssize_t name_count, required_count;
    xall_member **heads; /* those of by_name that declare a substitution group head with members */
    Py_ssize_t head_count;
    int search_steps; /* the probes a search of by_name takes, one more than log2 of name_count */
} xall_entry;

static int xsd_text_order(const Py_UCS4 *left, Py_ssize_t left_len, const Py_UCS4 *right, Py_ssize_t right_len) {
    if (left_len != right_len) {
        return left_len < right_len ? -1 : 1;
    }
    return left_len == 0 ? 0 : memcmp(left, right, (size_t)left_len * sizeof(Py_UCS4));
}

/* A total order whose ties are exactly the names qname_eq calls equal. */
static int edecl_order(const edecl *left, const edecl *right) {
    int order = xsd_text_order(left->local, left->local_len, right->local, right->local_len);
    return order != 0 ? order : xsd_text_order(left->uri, left->uri_len, right->uri, right->uri_len);
}

static int xsd_member_order(const void *left, const void *right) {
    const xall_member *left_member = *(const xall_member *const *)left;
    const xall_member *right_member = *(const xall_member *const *)right;
    return (left_member > right_member) - (left_member < right_member);
}

/* Members of one name sort in document order, so the first of them leads its run. */
static int xsd_member_name_order(const void *left, const void *right) {
    const xall_member *left_member = *(const xall_member *const *)left;
    const xall_member *right_member = *(const xall_member *const *)right;
    int order = edecl_order(&left_member->want, &right_member->want);
    return order != 0 ? order : xsd_member_order(left, right);
}

static TH_NOINLINE int xsd_record_all(th_schema *schema, th_node *all) {
    if (schema->all_count == schema->all_cap) {
        size_t capacity, bytes;
        const int fits = th_grow_cap(schema->all_count + 1, schema->all_cap, 8, sizeof(xall_entry), &capacity, &bytes);
        if (!fits) {   /* GCOVR_EXCL_BR_LINE: allocation size overflow */
            return -1; /* GCOVR_EXCL_LINE */
        }
        xall_entry *entries = arena_alloc(&schema->mem, bytes);
        if (entries == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;         /* GCOVR_EXCL_LINE */
        }
        if (schema->all_count > 0) {
            memcpy(entries, schema->all_entries, schema->all_count * sizeof(xall_entry));
        }
        schema->all_entries = entries;
        schema->all_cap = capacity;
    }
    xall_entry *group = &schema->all_entries[schema->all_count++];
    size_t count = 0;
    for (th_node *particle = all->first_child; particle != NULL; particle = particle->next_sibling) {
        count += (size_t)is_schema_el(schema, particle, XSD_NS, "element");
    }
    group->node = all;
    group->name_count = group->required_count = 0;
    group->members = arena_alloc(&schema->mem, (count + 1) * sizeof(xall_member));
    group->by_name = arena_alloc(&schema->mem, (count + 1) * sizeof(xall_member *));
    group->required = arena_alloc(&schema->mem, (count + 1) * sizeof(xall_member *));
    group->heads = arena_alloc(&schema->mem, (count + 1) * sizeof(xall_member *));
    group->head_count = 0;
    group->search_steps = 1;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (group->members == NULL || group->by_name == NULL || group->required == NULL || group->heads == NULL) {
        /* GCOVR_EXCL_BR_STOP */
        return -1; /* GCOVR_EXCL_LINE */
    }
    count = 0;
    for (th_node *particle = all->first_child; particle != NULL; particle = particle->next_sibling) {
        if (!is_schema_el(schema, particle, XSD_NS, "element") ||
            xsd_xnode(schema, schema_node_qname(schema, particle))->maximum == 0) {
            continue;
        }
        xall_member *member = &group->members[count];
        xsd_element_name(schema, particle, &member->want);
        member->required = xsd_xnode(schema, schema_node_qname(schema, particle))->minimum != 0;
        group->by_name[count++] = member;
    }
    qsort(group->by_name, count, sizeof(xall_member *), xsd_member_name_order);
    /* a child matches the first declaration of its name, so a later one only adds its minOccurs to the first */
    for (size_t index = 0; index < count; index++) {
        xall_member *member = group->by_name[index];
        xall_member *first = index > 0 ? group->by_name[group->name_count - 1] : NULL;
        if (first != NULL && edecl_order(&first->want, &member->want) == 0) {
            first->required |= member->required;
            member->required = 0;
        } else {
            group->by_name[group->name_count++] = member;
        }
    }
    for (size_t index = 0; index < count; index++) {
        if (group->members[index].required) {
            group->required[group->required_count++] = &group->members[index];
        }
    }
    for (Py_ssize_t probes = group->name_count; probes > 1; probes >>= 1) {
        group->search_steps++;
    }
    return 0;
}

/* Lists the members of each xs:all group that head a substitution group, once xsd_build_members counted them. */
static void xsd_index_all_heads(th_schema *schema) {
    for (size_t index = 0; index < schema->all_count; index++) {
        xall_entry *group = &schema->all_entries[index];
        for (Py_ssize_t at = 0; at < group->name_count; at++) {
            if (xsd_xnode(schema, schema_node_qname(schema, group->by_name[at]->want.decl))->member_count > 0) {
                group->heads[group->head_count++] = group->by_name[at];
            }
        }
    }
}

static int xsd_all_order(const void *left, const void *right) {
    const uintptr_t left_node = (uintptr_t)((const xall_entry *)left)->node;
    const uintptr_t right_node = (uintptr_t)((const xall_entry *)right)->node;
    return (left_node > right_node) - (left_node < right_node);
}

/* xsd_cache_facets records every xs:all element of the schema, so the search always hits. */
static const xall_entry *xsd_cached_all(const th_schema *schema, const th_node *all) {
    size_t low = 0, high = schema->all_count;
    while (low < high) {
        const size_t middle = low + (high - low) / 2;
        if ((uintptr_t)schema->all_entries[middle].node < (uintptr_t)all) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return &schema->all_entries[low];
}

/* The member of the group that expects `name`, or NULL. */
static const xall_member *xsd_all_find(const xall_entry *group, const qname *name) {
    const edecl want = {name->uri, name->uri_len, name->local, name->local_len, NULL};
    Py_ssize_t low = 0, high = group->name_count;
    while (low < high) {
        const Py_ssize_t middle = low + (high - low) / 2;
        if (edecl_order(&group->by_name[middle]->want, &want) < 0) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    if (low == group->name_count || !qname_eq(name, &group->by_name[low]->want)) {
        return NULL;
    }
    return group->by_name[low];
}

/* Orders a choice's branches by name, then by declaration, so a search finds a name or a name and declaration. */
static int xsd_branch_order(const edecl *left, const edecl *right, int by_decl) {
    const int order = edecl_order(left, right);
    if (order != 0 || !by_decl) {
        return order;
    }
    return ((uintptr_t)left->decl > (uintptr_t)right->decl) - ((uintptr_t)left->decl < (uintptr_t)right->decl);
}

static int xsd_branch_sort(const void *left, const void *right) {
    return xsd_branch_order(left, right, 1);
}

/* The branch of the choice that expects `key`'s name, and with by_decl set, declares it as key->decl, or NULL. */
static const edecl *xsd_choice_has(const xchoice *choice, const edecl *key, int by_decl) {
    Py_ssize_t low = 0, high = choice->count;
    while (low < high) {
        const Py_ssize_t middle = low + (high - low) / 2;
        if (xsd_branch_order(&choice->branches[middle], key, by_decl) < 0) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return low < choice->count && xsd_branch_order(&choice->branches[low], key, by_decl) == 0 ? &choice->branches[low]
                                                                                              : NULL;
}

/* The declaration a branch of the choice takes a child named `name` with, or NULL: the branch's own when it expects the
   name, else the global element of that name when a branch declares a head of its substitution group it may stand in
   for. */
static th_node *xsd_choice_takes(th_schema *schema, const xchoice *choice, const qname *name) {
    const edecl key = {name->uri, name->uri_len, name->local, name->local_len, NULL};
    /* the branches of one name sit together; an abstract one takes no child (3.3.6) */
    const edecl *branch = xsd_choice_has(choice, &key, 0);
    for (; branch != NULL && branch < choice->branches + choice->count && edecl_order(branch, &key) == 0; branch++) {
        if (!xsd_xnode(schema, schema_node_qname(schema, branch->decl))->abstract) {
            return branch->decl;
        }
    }
    if (choice->head_count == 0 || !u_eq_u(name->uri, name->uri_len, schema->target_ns, schema->target_ns_len)) {
        return NULL;
    }
    th_node *global = named_find(&schema->elements, name->local, name->local_len);
    if (global == NULL || xsd_xnode(schema, schema_node_qname(schema, global))->abstract) {
        return NULL;
    }
    const xnode *child = xsd_xnode(schema, schema_node_qname(schema, global));
    /* Walk the child's chain, a search of the branches per head, or test each head a branch declares: whichever costs
       less, so a long chain costs no more than trying each branch did. */
    if ((Py_ssize_t)child->heads * choice->search_steps >= choice->head_count) {
        for (Py_ssize_t index = 0; index < choice->head_count; index++) {
            TH_WORK_STEP();
            if (xsd_member_of(schema, child, choice->heads[index])) {
                return global;
            }
        }
        return NULL;
    }
    int up = 1;
    for (th_node *head = child->head; head != NULL; head = xsd_xnode(schema, schema_node_qname(schema, head))->head) {
        TH_WORK_STEP();
        if (xsd_stands_in(schema, child, up) &&
            xsd_choice_has(choice, &xsd_xnode(schema, schema_node_qname(schema, head))->want, 1) != NULL) {
            return global;
        }
        up++;
    }
    return NULL;
}

/* xsd_match_once on a choice xsd_index_choices indexed: the positions after a child some branch takes, and with an
   optional branch the positions it starts from. Trying each branch would charge the budget the set's size once per
   branch, so that is what this charges, in full before any child is looked at. */
static void xsd_match_choice(th_schema *schema, const xchild_entry *members, const posset *in, posset *out) {
    if (in->count > 1) {
        const int64_t cost = (int64_t)members->particle_count * in->count;
        if (schema->xsd_steps < cost) {
            schema->xsd_steps = -1;
            return;
        }
        schema->xsd_steps -= cost;
    }
    const xchoice *choice = members->choice;
    if (choice->optional) {
        posset_copy(out, in);
    }
    for (Py_ssize_t index = 0; index < in->count; index++) {
        TH_WORK_STEP();
        const Py_ssize_t pos = in->items[index];
        th_node *decl = pos + 1 < in->size ? xsd_choice_takes(schema, choice, &schema->child_names[pos]) : NULL;
        if (decl != NULL) {
            xsd_claim_element(schema, pos, decl);
            posset_add(out, pos + 1);
        }
    }
}

/* Index every xs:choice whose branches are all elements that occur at most once, so the matcher finds the branch that
   takes a child by its name; a choice of n branches tried on each of n children costs n * n otherwise. Which branch
   takes a child does not matter to the match, only whether one does, so the index stays exact without the Unique
   Particle Attribution rule. Runs once the declarations are resolved and the substitution groups built. */
static int xsd_index_choices(th_schema *schema) {
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        const xnode *own = &schema->xnodes[index];
        if (own->kind != XSD_CHOICE || own->children == XSD_NO_ENTRY) {
            continue;
        }
        xchild_entry *entry = &schema->child_entries[own->children];
        int optional = 0;
        size_t at = 0;
        for (; at < entry->particle_count; at++) {
            const xnode *branch = entry->particles[at].own;
            if (entry->particles[at].kind != XSD_ELEMENT || branch->maximum != 1) {
                break;
            }
            optional |= branch->minimum == 0;
        }
        if (at < entry->particle_count) {
            continue;
        }
        xchoice *choice = arena_alloc(&schema->mem, sizeof(xchoice));
        edecl *branches = arena_alloc(&schema->mem, entry->particle_count * sizeof(edecl));
        const xnode **heads = arena_alloc(&schema->mem, entry->particle_count * sizeof(xnode *));
        if (choice == NULL || branches == NULL || heads == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            PyErr_NoMemory();                                      /* GCOVR_EXCL_LINE */
            return -1;                                             /* GCOVR_EXCL_LINE */
        }
        *choice = (xchoice){branches, (Py_ssize_t)entry->particle_count, optional, 1, heads, 0};
        for (at = 0; at < entry->particle_count; at++) {
            branches[at] = entry->particles[at].own->want;
            const xnode *head = xsd_xnode(schema, schema_node_qname(schema, branches[at].decl));
            if (head->member_count > 0) {
                heads[choice->head_count++] = head;
            }
        }
        for (size_t probes = entry->particle_count; probes > 1; probes >>= 1) {
            choice->search_steps++;
        }
        qsort(branches, entry->particle_count, sizeof(edecl), xsd_branch_sort);
        entry->choice = choice;
    }
    return 0;
}

/* One child of the instance that names a member of an xs:all group, with the child's position among the children. */
typedef struct {
    const xall_member *member;
    Py_ssize_t child;
} xall_hit;

static int xsd_hit_order(const void *left, const void *right) {
    const xall_hit *left_hit = left;
    const xall_hit *right_hit = right;
    const int by_member = (left_hit->member > right_hit->member) - (left_hit->member < right_hit->member);
    return by_member != 0 ? by_member : (left_hit->child > right_hit->child) - (left_hit->child < right_hit->child);
}

static int xsd_hit_member_order(const void *left, const void *right) {
    const xall_member *left_member = ((const xall_hit *)left)->member;
    const xall_member *right_member = ((const xall_hit *)right)->member;
    return (left_member > right_member) - (left_member < right_member);
}

/* An element whose child elements are still to validate. xsd_validate_tree keeps these on an explicit stack
   (walk_stack_reserve) instead of recursing once per instance level. */
typedef struct {
    th_node **children;
    Py_ssize_t nchildren, next;
    th_node **decls;   /* the declaration typing each child, NULL for one the content model does not name; with an `all`
                          group, the declaration of each child `matched` names */
    th_node *all;      /* the `all` group when that is the content model: it types the children itself */
    th_node *instance; /* the element a missing member is reported on: schema nodes carry no source position */
    const xall_entry *group;     /* that group's members by name */
    const xall_member **matched; /* the member each child is validated against, NULL for one naming none or a repeat */
    xall_hit *hits;              /* the children naming a member, sorted by member then position */
    size_t hit_count;
    Py_ssize_t present; /* the required weight of the members some child names */
    Py_ssize_t mark;    /* path length to restore once the element is done */
    Py_ssize_t ns_mark; /* namespace bindings to unbind once the element is done */
} xsd_frame;

/* The member of an `all` group a child names through a substitution group, with the child's own declaration in *decl:
   the group names one of the heads the child's global declaration stands in for. The chain of heads is at most
   TH_XSD_MAX_REF_DEPTH long. */
static const xall_member *xsd_all_substitute(th_schema *schema, const xall_entry *group, const qname *name,
                                             th_node **decl) {
    if (!u_eq_u(name->uri, name->uri_len, schema->target_ns, schema->target_ns_len)) {
        return NULL;
    }
    th_node *global = named_find(&schema->elements, name->local, name->local_len);
    if (global == NULL || xsd_xnode(schema, schema_node_qname(schema, global))->abstract) {
        return NULL;
    }
    const xnode *child = xsd_xnode(schema, schema_node_qname(schema, global));
    /* test each head a member declares, or walk the child's chain with a search per head: whichever costs less, so a
       long chain costs no more than the heads the group declares */
    if ((Py_ssize_t)child->heads * group->search_steps >= group->head_count) {
        for (Py_ssize_t index = 0; index < group->head_count; index++) {
            TH_WORK_STEP();
            const xall_member *member = group->heads[index];
            if (xsd_member_of(schema, child, xsd_xnode(schema, schema_node_qname(schema, member->want.decl)))) {
                *decl = global;
                return member;
            }
        }
        return NULL;
    }
    int up = 1;
    for (th_node *head = child->head; head != NULL; head = xsd_xnode(schema, schema_node_qname(schema, head))->head) {
        TH_WORK_STEP();
        const xnode *own = xsd_xnode(schema, schema_node_qname(schema, head));
        const qname head_name = {own->want.local, own->want.local_len, own->want.uri, own->want.uri_len};
        const xall_member *member = xsd_all_find(group, &head_name);
        if (member != NULL && member->want.decl == head && xsd_stands_in(schema, child, up)) {
            *decl = global;
            return member;
        }
        up++;
    }
    return NULL;
}

/* Match each child of an `all` group to the member it names. Each member occurs at most once (XML Schema Part 1 limits
   an xs:all particle to maxOccurs 0 or 1), so a second child naming it matches nothing and is reported when its turn
   comes. */
static void xsd_all_match(valctx *ctx, xsd_frame *frame, th_node *all, th_node **children, Py_ssize_t nchildren) {
    th_schema *schema = ctx->schema;
    const xall_entry *group = xsd_cached_all(schema, all);
    const xall_member **matched = arena_alloc(&schema->mem, (size_t)(nchildren + 1) * sizeof(xall_member *));
    th_node **decls = arena_alloc(&schema->mem, (size_t)(nchildren + 1) * sizeof(th_node *));
    xall_hit *hits = arena_alloc(&schema->mem, (size_t)(nchildren + 1) * sizeof(xall_hit));
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (matched == NULL || decls == NULL || hits == NULL) {
        /* GCOVR_EXCL_BR_STOP */
        return; /* GCOVR_EXCL_LINE */
    }
    size_t hit_count = 0;
    for (Py_ssize_t index = 0; index < nchildren; index++) {
        TH_WORK_STEP();
        const qname *name = &schema->child_names[index];
        matched[index] = xsd_all_find(group, name);
        if (matched[index] != NULL &&
            xsd_xnode(schema, schema_node_qname(schema, matched[index]->want.decl))->abstract) {
            matched[index] = NULL; /* an abstract declaration takes no child (3.3.6) */
        }
        decls[index] = matched[index] != NULL ? matched[index]->want.decl : NULL;
        if (matched[index] == NULL) {
            matched[index] = xsd_all_substitute(schema, group, name, &decls[index]);
        }
        if (matched[index] != NULL) {
            hits[hit_count++] = (xall_hit){matched[index], index};
        }
    }
    qsort(hits, hit_count, sizeof(xall_hit), xsd_hit_order);
    Py_ssize_t present = 0;
    for (size_t index = 0; index < hit_count; index++) {
        if (index > 0 && hits[index].member == hits[index - 1].member) {
            matched[hits[index].child] = NULL;
        } else {
            present += hits[index].member->required;
        }
    }
    frame->children = children;
    frame->nchildren = nchildren;
    frame->decls = decls;
    frame->all = all;
    frame->group = group;
    frame->matched = matched;
    frame->hits = hits;
    frame->hit_count = hit_count;
    frame->present = present;
}

/* Report each required member of an `all` group that no child matched, once the group's children are done. */
static void xsd_all_missing(valctx *ctx, xsd_frame *frame) {
    const xall_entry *group = frame->group;
    if (frame->present == group->required_count) {
        return;
    }
    for (Py_ssize_t index = 0; index < group->required_count; index++) {
        TH_WORK_STEP();
        const xall_member *member = group->required[index];
        const xall_hit probe = {member, 0};
        if (bsearch(&probe, frame->hits, frame->hit_count, sizeof(xall_hit), xsd_hit_member_order) != NULL) {
            continue;
        }
        char buffer[256];
        report(ctx, frame->instance, "structure", "required element '%s' is missing",
               name_utf8(member->want.local, member->want.local_len, buffer, sizeof(buffer)));
    }
}

/* ---- simple types ---- */

/* How many named bases a simple type's facets are gathered through when its schema derives a type from itself, which
   xsd_number_types refuses once the types are built; past it the base reads as a plain string. Every other chain is
   folded to its end. */
#define XSD_MAX_BASE_DEPTH 40

static int xsd_builtin_id(const Py_UCS4 *local, Py_ssize_t local_len) {
    const int builtin = dt_lookup(local, local_len);
    return builtin == DT_UNKNOWN ? DT_STRING : builtin;
}

/* One simpleType or simpleContent. Each holds only what its own derivation states and links to the types it derives
   from, so a type with many facets is stored once however many types derive from it. */
enum { XSD_ATOMIC, XSD_LIST, XSD_UNION };

/* The item type of a list or one member type of a union: a simpleType of the schema, or else a built-in datatype. */
typedef struct {
    th_node *type;
    int builtin;
} xsd_member;

typedef struct xfacet_entry {
    th_node *node;
    int variety;         /* XSD_LIST or XSD_UNION when xs:list or xs:union defines this very simpleType */
    xsd_member *members; /* then its item type, or its member types in schema order */
    Py_ssize_t member_count, member_cap;
    const struct xfacet_entry *root; /* the list or union the chain of restrictions ends in; NULL for an atomic type */
    unsigned char root_state;        /* 0 unsettled, 1 on the walk that settles it, 2 settled */
    Py_ssize_t checks;               /* what checking a value against its enumerations and patterns costs; see
                                        xsd_check_varieties */
    facetset *own; /* the derivation's own facets; NULL for a list or union, which reads as its base */
    /* the named type the base attribute resolves to, and the inline simpleType a derivation without a base, or a
       simpleContent restriction beside its base, narrows; xsd_link_facets resolves both to entries */
    th_node *base_node, *inner_node;
    struct xfacet_entry *base, *inner;
    int base_id;         /* what a base attribute gives when no named type is followed; -1 without a base attribute */
    int keeps_ws;        /* an extension keeps the whiteSpace rule of its named base */
    facetset facets;     /* the built-in type, whiteSpace rule and scalar facets the chain folds to */
    facet_levels levels; /* the derivations of the chain that state enumerations and patterns */
} xfacet_entry;

static int xsd_member_push(th_schema *schema, xfacet_entry *entry, th_node *type, int builtin) {
    if (entry->member_count == entry->member_cap) {
        const Py_ssize_t next = entry->member_cap ? entry->member_cap * 2 : 4;
        xsd_member *grown = arena_alloc(&schema->mem, (size_t)next * sizeof(xsd_member));
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        if (entry->member_count > 0) {
            memcpy(grown, entry->members, (size_t)entry->member_count * sizeof(xsd_member));
        }
        entry->members = grown;
        entry->member_cap = next;
    }
    entry->members[entry->member_count].type = type;
    entry->members[entry->member_count++].builtin = builtin;
    return 0;
}

static TH_NOINLINE int xsd_is_builtin_type(const Py_UCS4 *local, Py_ssize_t local_len);

/* Whether a type QName that resolved names a built-in type. The built-in types are in the XML Schema namespace, and so
   are the schema's own when that is its target namespace; xsd_compile refuses one sharing a built-in's name. */
static int xsd_names_builtin(const th_schema *schema, const qname *name) {
    return is_xsd_uri(name->uri, name->uri_len) &&
           (!schema->xsd_target || xsd_is_builtin_type(name->local, name->local_len));
}

/* The built-in datatype a QName names in an xs:list or xs:union, or else DT_STRING with *named set to the simpleType
   it names; a name that resolves to neither is left for xsd_require_members to reject. */
static int xsd_member_name(th_schema *schema, const qname *name, th_node **named) {
    if (xsd_names_builtin(schema, name)) {
        *named = NULL;
        return xsd_builtin_id(name->local, name->local_len);
    }
    *named = named_find(&schema->simple_types, name->local, name->local_len);
    return DT_STRING;
}

static Py_ssize_t xsd_name_end(const Py_UCS4 *names, Py_ssize_t len, Py_ssize_t at) {
    while (at < len && !is_xml_space(names[at])) {
        at++;
    }
    return at;
}

/* The item type of an xs:list or the member types of an xs:union: the names its attribute gives, then its simpleType
   children. */
static int xsd_gather_members(th_schema *schema, xfacet_entry *entry, th_node *derivation) {
    const sqref_entry *refs = schema_node_refs(schema, derivation);
    for (Py_ssize_t index = 0; index < refs->member_count; index++) {
        th_node *named;
        const int builtin = xsd_member_name(schema, &refs->members[index].name, &named);
        if (xsd_member_push(schema, entry, named, builtin) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;                                            /* GCOVR_EXCL_LINE */
        }
    }
    for (th_node *child = derivation->first_child; child != NULL; child = child->next_sibling) {
        if (!is_schema_el(schema, child, XSD_NS, "simpleType")) {
            continue;
        }
        if (xsd_member_push(schema, entry, child, DT_STRING) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;                                              /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

/* The xs:list or xs:union child that makes a simpleType one, with its item or member types; a simpleType with neither
   is atomic. */
static int xsd_gather_variety(th_schema *schema, xfacet_entry *entry) {
    th_node *derivation = first_schema_child(schema, entry->node, XSD_NS, "list");
    entry->variety = XSD_LIST;
    if (derivation == NULL) {
        derivation = first_schema_child(schema, entry->node, XSD_NS, "union");
        entry->variety = derivation != NULL ? XSD_UNION : XSD_ATOMIC;
    }
    return derivation != NULL ? xsd_gather_members(schema, entry, derivation) : 0;
}

static unsigned char xsd_attr_true(th_tree *tree, th_node *node, const char *name);

static int xsd_gather_facets(th_schema *schema, xfacet_entry *entry, int content) {
    th_tree *tree = schema->tree;
    th_node *extension = content ? first_schema_child(schema, entry->node, XSD_NS, "extension") : NULL;
    th_node *derivation =
        extension != NULL ? extension : first_schema_child(schema, entry->node, XSD_NS, "restriction");
    if (derivation == NULL) {
        return content ? 0 : xsd_gather_variety(schema, entry);
    }
    entry->own = arena_alloc(&schema->mem, sizeof(facetset));
    if (entry->own == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;            /* GCOVR_EXCL_LINE */
    }
    facetset_init(entry->own, DT_STRING);
    entry->own->ws = -1; /* not stated */
    Py_ssize_t base_len = 0;
    const Py_UCS4 *base = xsd_attr(tree, derivation, "base", &base_len);
    if (base != NULL) {
        const qname written = schema_node_entry(schema, derivation)->base;
        const Py_UCS4 *local = written.local;
        Py_ssize_t local_len = written.local_len;
        if (xsd_names_builtin(schema, &written)) {
            entry->base_id = xsd_builtin_id(local, local_len);
        } else {
            entry->base_id = DT_STRING;
            entry->keeps_ws = extension != NULL;
            entry->base_node = named_find(&schema->simple_types, local, local_len);
            if (entry->base_node == NULL && content) {
                th_node *complex = named_find(&schema->complex_types, local, local_len);
                entry->base_node =
                    complex != NULL ? first_schema_child(schema, complex, XSD_NS, "simpleContent") : NULL;
            }
        }
    }
    if (base == NULL || content) {
        entry->inner_node = first_schema_child(schema, derivation, XSD_NS, "simpleType");
    }
    for (th_node *facet = derivation->first_child; facet != NULL; facet = facet->next_sibling) {
        TH_WORK_STEP();
        if (facet->type != TH_NODE_ELEMENT) {
            continue;
        }
        const qname name = schema_node_entry(schema, facet)->name;
        if (name.uri == NULL || !u_eq_ascii(name.uri, name.uri_len, XSD_NS)) {
            continue;
        }
        Py_ssize_t value_len = 0;
        const Py_UCS4 *value = xsd_attr(tree, facet, "value", &value_len);
        if (value != NULL) {
            const int status = facet_add(schema, entry->own, name.local, name.local_len, value, value_len);
            if (status < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM */
                return -1;    /* GCOVR_EXCL_LINE */
            }
            if (xsd_attr_true(tree, facet, "fixed")) {
                entry->own->fixed |= facet_fix_bit(name.local, name.local_len);
            }
        }
    }
    return 0;
}

static int xsd_check_names(th_schema *schema, th_node *node, const qname *name, int kind);
static int xsd_require_one_base(th_schema *schema, th_node *node);
static int xsd_require_extension_child(th_schema *schema, th_node *node, const qname *name, int kind, int simple);
static int xsd_check_all_slot(th_schema *schema, th_node *node);
static int xsd_record_facets(th_schema *schema, th_node *node, int content);
static int xsd_child_kind(const qname *name);
static int xsd_record_child(th_schema *schema, size_t *slot, th_node *child, const xnode *own);

/* XSD 1.0 All Group Limited: an xs:all particle, written or reached through a group ref, occurs once, because its
   members are matched once. */
static int xsd_check_all_occurs(th_schema *schema, th_node *particle) {
    th_node *model =
        is_schema_el(schema, particle, XSD_NS, "group") ? xsd_scan_group_model(schema, particle) : particle;
    if (model == NULL || !is_schema_el(schema, model, XSD_NS, "all") ||
        xsd_xnode(schema, schema_node_qname(schema, particle))->maximum == 1) {
        return 0;
    }
    PyErr_SetString(PyExc_ValueError, "an xs:all group may occur only once: its maxOccurs must be 1");
    return -1;
}

/* The model group of an xs:group is its whole content, so XSD 1.0 gives it no occurrence: minOccurs and maxOccurs
   belong on the xs:group reference that uses the definition. Runs after the children, so an xs:all that occurs more
   than once is reported first. */
static int xsd_check_group_model(th_schema *schema, th_node *group) {
    Py_ssize_t len = 0;
    for (th_node *child = group->first_child; child != NULL; child = child->next_sibling) {
        if (!xsd_is_particle(schema, child, XSD_MODEL_GROUPS, 3) ||
            (xsd_attr(schema->tree, child, "minOccurs", &len) == NULL &&
             xsd_attr(schema->tree, child, "maxOccurs", &len) == NULL)) {
            continue;
        }
        const qname *model = schema_node_qname(schema, child);
        char buffer[32];
        PyErr_Format(PyExc_ValueError,
                     "xs:%s in an xs:group cannot declare minOccurs or maxOccurs; set them on the xs:group reference",
                     name_utf8(model->local, model->local_len, buffer, sizeof(buffer)));
        return -1;
    }
    return 0;
}

static xnode *xsd_cache_facets_at(th_schema *schema, th_node *node, xnode *parent);

/* The reference checks ride the facet walk so each node's cached qname (kind 0 always builds it) is looked up once. A
   node's own checks run as the walk enters it and an xs:group's model check as the walk leaves it. The walk carries
   the record of the current node's parent, so no node looks its parent up. */
static int xsd_cache_facets(th_schema *schema, th_node *root) {
    schema->xnodes = arena_alloc(&schema->mem, (size_t)schema->sqname_count * sizeof(xnode));
    if (schema->xnodes == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;                /* GCOVR_EXCL_LINE */
    }
    th_node *node = root;
    xnode *parent = NULL;
    while (node != NULL) {
        if (node->type == TH_NODE_ELEMENT) {
            xnode *own = xsd_cache_facets_at(schema, node, parent);
            if (own == NULL) {
                return -1;
            }
            if (node->first_child != NULL) {
                node = node->first_child;
                parent = own;
                continue;
            }
        }
        while (node != root && node->next_sibling == NULL) {
            node = node->parent;
            const xnode *left = parent;
            parent = parent->up;
            if (left->kind == XSD_ALL && xsd_record_all(schema, node) < 0) { /* GCOVR_EXCL_BR_LINE: OOM */
                return -1;                                                   /* GCOVR_EXCL_LINE */
            }
            if (left->kind == XSD_GROUP && xsd_check_group_model(schema, node) < 0) {
                return -1;
            }
        }
        node = node == root ? NULL : node->next_sibling;
    }
    return 0;
}

/* Names a particle and the complexType or group definition it sits in for an error, from attributes alone: the
   records of the definitions are not built yet. */
static void xsd_name_particle(th_schema *schema, th_node *node, int kind, char *buffer, size_t size) {
    static const char *const groups[] = {"sequence", "choice", "all"};
    char name[200], outer[200], where[260] = "";
    Py_ssize_t len = 0;
    const Py_UCS4 *own = kind == XSD_ELEMENT ? xsd_attr(schema->tree, node, "name", &len) : NULL;
    if (own == NULL) {
        own = xsd_attr(schema->tree, node, "ref", &len);
    }
    for (th_node *up = node->parent; up != schema->root && where[0] == '\0'; up = up->parent) {
        const int up_kind = xsd_xnode(schema, schema_node_qname(schema, up))->kind;
        Py_ssize_t up_len = 0;
        const Py_UCS4 *up_name = xsd_attr(schema->tree, up, "name", &up_len);
        if (up_kind == XSD_COMPLEX_TYPE && up_name != NULL) {
            snprintf(where, sizeof(where), " in complex type '%s'", name_utf8(up_name, up_len, outer, sizeof(outer)));
        } else if (up_kind == XSD_COMPLEX_TYPE) {
            up_name = xsd_attr(schema->tree, up->parent, "name", &up_len);
            snprintf(where, sizeof(where), " in the complex type of element '%s'",
                     name_utf8(up_name, up_len, outer, sizeof(outer)));
        } else if (up_kind == XSD_GROUP) {
            snprintf(where, sizeof(where), " in group '%s'", name_utf8(up_name, up_len, outer, sizeof(outer)));
        }
    }
    if (kind == XSD_ELEMENT) {
        snprintf(buffer, size, "element '%s'%s", name_utf8(own, len, name, sizeof(name)), where);
    } else if (kind == XSD_GROUP) {
        snprintf(buffer, size, "group reference '%s'%s", name_utf8(own, len, name, sizeof(name)), where);
    } else if (kind == XSD_ANY) {
        snprintf(buffer, size, "wildcard%s", where);
    } else {
        snprintf(buffer, size, "%s%s", groups[kind - XSD_SEQUENCE], where);
    }
}

/* Classify node once and enter it under its parent, whose record the walk passes in: the walk reaches a parent before
   its children. Returns node's record, or NULL with an exception set. */
static xnode *xsd_cache_facets_at(th_schema *schema, th_node *node, xnode *parent) {
    const qname *name = schema_node_qname(schema, node);
    const int xsd = is_xsd_uri(name->uri, name->uri_len);
    const int kind = xsd ? xsd_child_kind(name) : XSD_CHILD_KINDS;
    xnode *own = xsd_xnode(schema, name);
    own->kind = kind;
    own->children = XSD_NO_ENTRY;
    own->up = parent;
    if (kind == XSD_ANY || kind == XSD_ANY_ATTRIBUTE) {
        if (xsd_compile_wild(schema, node, own) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM */
            return NULL;                               /* GCOVR_EXCL_LINE */
        }
    }
    if (kind >= XSD_SEQUENCE && kind <= XSD_ANY) {
        if (xsd_read_occurs(schema->tree, node, 0, &own->minimum) < 0 ||
            xsd_read_occurs(schema->tree, node, 1, &own->maximum) < 0) {
            return NULL;
        }
        /* p-props-correct 2.1 (XSD 1.0 section 3.9.6): only minOccurs="0" with maxOccurs="0" makes no particle; counts
           past INT_MAX saturate, so those compare and read as stated */
        char minimum[48], maximum[48];
        int past = own->maximum >= 0 && own->minimum > own->maximum;
        if (own->minimum == INT_MAX) {
            const strspan low = xsd_occurs_digits(schema->tree, node, "minOccurs", minimum, sizeof(minimum));
            if (own->maximum == INT_MAX) {
                const strspan high = xsd_occurs_digits(schema->tree, node, "maxOccurs", maximum, sizeof(maximum));
                int order = (low.len > high.len) - (low.len < high.len);
                for (Py_ssize_t index = 0; order == 0 && index < low.len; index++) {
                    order = (low.ptr[index] > high.ptr[index]) - (low.ptr[index] < high.ptr[index]);
                }
                past = order > 0;
            }
        }
        if (past) {
            /* a saturated count already holds its stated digits */
            if (own->minimum != INT_MAX) {
                snprintf(minimum, sizeof(minimum), "%d", own->minimum);
            }
            if (own->minimum != INT_MAX || own->maximum != INT_MAX) {
                snprintf(maximum, sizeof(maximum), "%d", own->maximum);
            }
            char particle[512];
            xsd_name_particle(schema, node, kind, particle, sizeof(particle));
            PyErr_Format(PyExc_ValueError, "minOccurs %s is greater than maxOccurs %s on %s", minimum, maximum,
                         particle);
            return NULL;
        }
    }
    if (xsd) {
        if (xsd_check_names(schema, node, name, kind) < 0 ||
            (kind == XSD_SIMPLE_TYPE && parent->kind == XSD_RESTRICTION && xsd_require_one_base(schema, node) < 0) ||
            (parent != NULL && parent->kind == XSD_EXTENSION &&
             xsd_require_extension_child(schema, node, name, kind, parent->up->kind == XSD_SIMPLE_CONTENT) < 0)) {
            return NULL;
        }
        if (kind == XSD_SIMPLE_CONTENT || kind == XSD_SIMPLE_TYPE) {
            if (xsd_record_facets(schema, node, kind == XSD_SIMPLE_CONTENT) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM */
                return NULL;                                                       /* GCOVR_EXCL_LINE */
            }
        } else if (kind == XSD_ALL) {
            if (xsd_check_all_slot(schema, node) < 0 || xsd_check_all_occurs(schema, node) < 0) {
                return NULL;
            }
            if (node->first_child == NULL && xsd_record_all(schema, node) < 0) { /* GCOVR_EXCL_BR_LINE: OOM */
                return NULL;                                                     /* GCOVR_EXCL_LINE */
            }
        }
    }
    /* only the root, an xs:schema whose kind is XSD_CHILD_KINDS, has no parent record */
    if (kind == XSD_CHILD_KINDS || parent->kind == XSD_CHILD_KINDS || parent->kind == XSD_SIMPLE_TYPE ||
        parent->kind == XSD_ANY) {
        return own;
    }
    if (xsd_record_child(schema, &parent->children, node, own) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM */
        return NULL;                                                  /* GCOVR_EXCL_LINE */
    }
    return own;
}

static int xsd_require_form(th_schema *schema, th_node *node, const char *kind);
static int xsd_require_value_constraint(th_schema *schema, th_node *node, xnode *own, int element);
static int xsd_require_ref(th_schema *schema, th_node *node, named_vec *table, const char *kind, int required);
static int xsd_require_type(th_schema *schema, th_node *node, int allow_complex);
static int xsd_require_head(th_schema *schema, th_node *node);
static int xsd_require_derivation(th_schema *schema, th_node *node, const qname *name);
static int xsd_require_attr_group_ref(th_schema *schema, th_node *node);
static int xsd_require_boolean(th_schema *schema, th_node *node, const char *attr);
static int xsd_require_whitespace(th_schema *schema, th_node *node);
static int xsd_in_annotation(th_schema *schema, th_node *node);
static int xsd_is_definition(th_schema *schema, th_node *node);
static int xsd_require_members(th_schema *schema, th_node *node, const char *attr, int list);
static int xsd_require_base(th_schema *schema, th_node *node, int kind);

/* The content model of a complexType, or of the complexContent extension or restriction that holds one. */
static int xsd_is_content_slot(th_schema *schema, th_node *node) {
    if (is_schema_el(schema, node, XSD_NS, "complexType")) {
        return 1;
    }
    return (is_schema_el(schema, node, XSD_NS, "extension") || is_schema_el(schema, node, XSD_NS, "restriction")) &&
           is_schema_el(schema, node->parent, XSD_NS, "complexContent");
}

/* An xs:all group is validated as an unordered set only as a content model, so XSD 1.0 allows it only there (All Group
   Limited): as a complexType's content, or as a group definition's own model. */
static int xsd_check_all_slot(th_schema *schema, th_node *node) {
    th_node *parent = node->parent;
    if (is_schema_el(schema, node, XSD_NS, "group")) {
        th_node *model = xsd_scan_group_model(schema, node);
        if (model == NULL || !is_schema_el(schema, model, XSD_NS, "all")) {
            return 0;
        }
        if (xsd_is_content_slot(schema, parent)) {
            schema->named_all = 1;
            return 0;
        }
    } else if (xsd_is_content_slot(schema, parent) || is_schema_el(schema, parent, XSD_NS, "group")) {
        return 0;
    }
    PyErr_SetString(PyExc_ValueError,
                    "an xs:all group may only be the content model of a complex type or a group definition");
    return -1;
}

/* Whether a facet carries the fixed attribute, which the schema for schemas types as xs:boolean; xs:pattern and
   xs:enumeration have none. */
static int xsd_fixable_facet(const Py_UCS4 *local, Py_ssize_t local_len) {
    static const char *const facets[] = {"length",       "minLength",     "maxLength",    "whiteSpace",
                                         "minInclusive", "maxInclusive",  "minExclusive", "maxExclusive",
                                         "totalDigits",  "fractionDigits"};
    for (size_t index = 0; index < sizeof(facets) / sizeof(facets[0]); index++) {
        if (u_eq_ascii(local, local_len, facets[index])) {
            return 1;
        }
    }
    return 0;
}

/* A dangling reference or an unenforced identity constraint would let validation accept documents the schema forbids,
   so both are compile errors, as in libxml2 (src-resolve), Xerces and xmlschema. */
static int xsd_check_names(th_schema *schema, th_node *node, const qname *name, int kind) {
    if (kind == XSD_CHILD_KINDS) {
        const Py_UCS4 *local = name->local;
        const Py_ssize_t local_len = name->local_len;
        if (u_eq_ascii(local, local_len, "unique") || u_eq_ascii(local, local_len, "key") ||
            u_eq_ascii(local, local_len, "keyref")) {
            char buffer[32];
            PyErr_Format(PyExc_ValueError,
                         "identity constraint xs:%s is not supported; remove it or enforce it outside the schema",
                         name_utf8(local, local_len, buffer, sizeof(buffer)));
            return -1;
        }
        if (xsd_fixable_facet(local, local_len) && xsd_require_boolean(schema, node, "fixed") < 0) {
            return -1;
        }
        Py_ssize_t fixed_len = 0;
        if ((u_eq_ascii(local, local_len, "pattern") || u_eq_ascii(local, local_len, "enumeration")) &&
            xsd_attr(schema->tree, node, "fixed", &fixed_len) != NULL) {
            char buffer[16];
            /* Datatypes 4.3.4 and 4.3.5: neither facet has a {fixed} property, so the schema for schemas prohibits it
             */
            PyErr_Format(PyExc_ValueError, "xs:%s takes no fixed attribute",
                         name_utf8(local, local_len, buffer, sizeof(buffer)));
            return -1;
        }
        if (u_eq_ascii(local, local_len, "whiteSpace")) {
            return xsd_require_whitespace(schema, node);
        }
        if (u_eq_ascii(local, local_len, "list")) {
            return xsd_require_members(schema, node, "itemType", 1);
        }
        if (u_eq_ascii(local, local_len, "union")) {
            return xsd_require_members(schema, node, "memberTypes", 0);
        }
    } else if (kind == XSD_ELEMENT) {
        if (xsd_require_form(schema, node, "element") < 0 ||
            xsd_require_value_constraint(schema, node, xsd_xnode(schema, name), 1) < 0 ||
            xsd_require_ref(schema, node, &schema->elements, "element", 0) < 0 ||
            xsd_require_type(schema, node, 1) < 0 || xsd_require_head(schema, node) < 0 ||
            xsd_require_boolean(schema, node, "abstract") < 0 || xsd_require_boolean(schema, node, "nillable") < 0) {
            return -1;
        }
    } else if (kind == XSD_COMPLEX_TYPE) {
        if (xsd_require_boolean(schema, node, "abstract") < 0 || xsd_require_boolean(schema, node, "mixed") < 0) {
            return -1;
        }
    } else if (kind == XSD_ATTRIBUTE) {
        if (xsd_require_form(schema, node, "attribute") < 0 ||
            xsd_require_value_constraint(schema, node, xsd_xnode(schema, name), 0) < 0 ||
            xsd_require_ref(schema, node, &schema->attributes, "attribute", 0) < 0 ||
            xsd_require_type(schema, node, 0) < 0) {
            return -1;
        }
    } else if (kind == XSD_GROUP) {
        /* a group defined at the top level or in xs:redefine, or written in annotation content, needs no ref */
        const int particle = !xsd_is_definition(schema, node) && !xsd_in_annotation(schema, node);
        if (xsd_require_ref(schema, node, &schema->groups, "group", particle) < 0) {
            return -1;
        }
        /* the schema for schemas gives a named group the content (annotation?, (all | choice | sequence)) */
        if (xsd_is_definition(schema, node) && xsd_scan_model(schema, node) == NULL) {
            PyErr_SetString(PyExc_ValueError, "a named xs:group must hold an xs:all, xs:choice or xs:sequence");
            return -1;
        }
        if (xsd_check_all_slot(schema, node) < 0) {
            return -1;
        }
        return xsd_check_all_occurs(schema, node);
    } else if (kind == XSD_ATTRIBUTE_GROUP) {
        if (xsd_require_attr_group_ref(schema, node) < 0) {
            return -1;
        }
        return xsd_require_ref(schema, node, &schema->attr_groups, "attribute group", 0);
    } else if (kind == XSD_COMPLEX_CONTENT || kind == XSD_SIMPLE_CONTENT) {
        if (kind == XSD_COMPLEX_CONTENT && xsd_require_boolean(schema, node, "mixed") < 0) {
            return -1;
        }
        return xsd_require_derivation(schema, node, name);
    } else if (kind == XSD_EXTENSION || kind == XSD_RESTRICTION) {
        if (kind == XSD_EXTENSION && is_schema_el(schema, node->parent, XSD_NS, "complexContent")) {
            schema->complex_extension = 1;
        }
        return xsd_require_base(schema, node, kind);
    }
    return 0;
}

/* A form other than qualified or unqualified would leave the declaration's namespace unknown. Only a local declaration
   takes one: the schema for schemas gives a global declaration none, and src-element.2.2 and src-attribute.3.2 forbid
   it beside ref. */
static int xsd_require_form(th_schema *schema, th_node *node, const char *kind) {
    Py_ssize_t form_len = 0, ref_len = 0;
    const Py_UCS4 *form = xsd_attr(schema->tree, node, "form", &form_len);
    if (form == NULL) {
        return 0;
    }
    if (is_schema_el(schema, node->parent, XSD_NS, "schema") || xsd_attr(schema->tree, node, "ref", &ref_len) != NULL) {
        PyErr_Format(PyExc_ValueError, "form is allowed only on a local %s declaration", kind);
        return -1;
    }
    if (xsd_form_qualified(form, form_len) >= 0) {
        return 0;
    }
    char buffer[256];
    PyErr_Format(PyExc_ValueError, "form must be qualified or unqualified, not '%s'",
                 name_utf8(form, form_len, buffer, sizeof(buffer)));
    return -1;
}

/* An element reference takes neither default nor fixed (XSD 1.0 §3.3.3 src-element.2.2), as the value belongs to the
   declaration it names. An attribute takes default or fixed, not both (§3.2.3 src-attribute.1), and a default only
   with an optional use (src-attribute.2): a required attribute never takes it, a prohibited one never appears. */
static int xsd_require_value_constraint(th_schema *schema, th_node *node, xnode *own, int element) {
    Py_ssize_t len = 0;
    const int preset = xsd_attr(schema->tree, node, "default", &len) != NULL;
    const int fixed = xsd_attr(schema->tree, node, "fixed", &len) != NULL;
    own->value_constraint = (unsigned char)((preset ? XSD_VALUE_DEFAULT : 0) | (fixed ? XSD_VALUE_FIXED : 0));
    if (!preset && !fixed) {
        return 0;
    }
    const char *problem = NULL;
    if (element) {
        if (xsd_attr(schema->tree, node, "ref", &len) != NULL) {
            problem = "an element reference cannot have a default or a fixed value";
        }
    } else if (preset && fixed) {
        problem = "an attribute cannot have both a default and a fixed value";
    } else if (preset) {
        const Py_UCS4 *use = xsd_attr(schema->tree, node, "use", &len);
        if (use != NULL) {
            dt_trim_bound(&use, &len);
            if (!u_eq_ascii(use, len, "optional")) {
                problem = "an attribute with a default value must have use optional";
            }
        }
    }
    if (problem == NULL || xsd_in_annotation(schema, node)) {
        return 0;
    }
    PyErr_SetString(PyExc_ValueError, problem);
    return -1;
}

/* Whether node sits in xs:appinfo or xs:documentation, whose content the schema for schemas leaves free. */
static int xsd_in_annotation(th_schema *schema, th_node *node) {
    for (th_node *above = node->parent; above != schema->root; above = above->parent) {
        if (is_schema_el(schema, above, XSD_NS, "appinfo") || is_schema_el(schema, above, XSD_NS, "documentation")) {
            return 1;
        }
    }
    return 0;
}

/* The schema for schemas types abstract, nillable, mixed and a facet's fixed as xs:boolean, whose lexical space is
   true, false, 1 and 0 after whitespace collapses; xsd_attr_true reads them so. Annotation content is free. */
static int xsd_require_boolean(th_schema *schema, th_node *node, const char *attr) {
    Py_ssize_t len = 0;
    const Py_UCS4 *value = xsd_attr(schema->tree, node, attr, &len);
    if (value == NULL) {
        return 0;
    }
    const Py_UCS4 *written = value;
    const Py_ssize_t written_len = len;
    dt_trim_bound(&value, &len);
    if (u_eq_ascii(value, len, "true") || u_eq_ascii(value, len, "false") || u_eq_ascii(value, len, "1") ||
        u_eq_ascii(value, len, "0") || xsd_in_annotation(schema, node)) {
        return 0;
    }
    char buffer[256];
    PyErr_Format(PyExc_ValueError, "%s must be true, false, 1 or 0, not '%s'", attr,
                 name_utf8(written, written_len, buffer, sizeof(buffer)));
    return -1;
}

/* The value of a whiteSpace facet, which it needs, is preserve, replace or collapse (XSD 1.0 Part 2 section 4.3.6.2),
   an NMTOKEN, so whitespace around it is no part of it. */
static int xsd_require_whitespace(th_schema *schema, th_node *node) {
    static const Py_UCS4 nothing[1] = {0};
    Py_ssize_t len = 0;
    const Py_UCS4 *value = xsd_attr(schema->tree, node, "value", &len);
    if (value == NULL) {
        value = nothing;
    }
    const Py_UCS4 *written = value;
    const Py_ssize_t written_len = len;
    dt_trim_bound(&value, &len);
    if (u_eq_ascii(value, len, "preserve") || u_eq_ascii(value, len, "replace") || u_eq_ascii(value, len, "collapse") ||
        xsd_in_annotation(schema, node)) {
        return 0;
    }
    char buffer[256];
    PyErr_Format(PyExc_ValueError, "whiteSpace must be preserve, replace or collapse, not '%s'",
                 name_utf8(written, written_len, buffer, sizeof(buffer)));
    return -1;
}

/* Whether a node is a definition: at the top level of xs:schema or xs:redefine. */
static int xsd_is_definition(th_schema *schema, th_node *node) {
    return node->parent == schema->root || is_schema_el(schema, node->parent, XSD_NS, "redefine");
}

/* The schema for schemas defines an attribute group only at the top level of xs:schema or xs:redefine; anywhere else
   an xs:attributeGroup is a reference (attributeGroupRef), whose ref is required. Only a refless one off the top level
   walks its ancestors. */
static int xsd_require_attr_group_ref(th_schema *schema, th_node *node) {
    Py_ssize_t ref_len = 0;
    if (xsd_is_definition(schema, node) || xsd_attr(schema->tree, node, "ref", &ref_len) != NULL ||
        xsd_in_annotation(schema, node)) {
        return 0;
    }
    PyErr_SetString(PyExc_ValueError,
                    "an xs:attributeGroup that is not a top-level definition must have a ref attribute");
    return -1;
}

/* The schema for schemas gives xs:complexContent and xs:simpleContent the content (annotation?, (restriction |
   extension)): without either they would state no base type. One inside xs:appinfo or xs:documentation is annotation
   content, which the schema for schemas leaves free; only a node that lacks a derivation looks for such an ancestor. */
static int xsd_require_derivation(th_schema *schema, th_node *node, const qname *name) {
    for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
        if (is_schema_el(schema, child, XSD_NS, "extension") || is_schema_el(schema, child, XSD_NS, "restriction")) {
            return 0;
        }
    }
    if (xsd_in_annotation(schema, node)) {
        return 0;
    }
    char buffer[32];
    PyErr_Format(PyExc_ValueError, "xs:%s requires an xs:extension or xs:restriction child",
                 name_utf8(name->local, name->local_len, buffer, sizeof(buffer)));
    return -1;
}

/* Whether a QName the schema cache resolved (§3.15.3) is in the target namespace, where every component this schema
   defines sits. The schema reads no other document, xs:import included, so no component elsewhere is known; a name
   with an undeclared prefix stays whole as its local part, which no component has. */
static int xsd_in_target(const th_schema *schema, const qname *name) {
    return u_eq_u(name->uri, name->uri_len, schema->target_ns, schema->target_ns_len);
}

static int xsd_require_ref(th_schema *schema, th_node *node, named_vec *table, const char *kind, int required) {
    xnode *own = xsd_xnode(schema, schema_node_qname(schema, node));
    own->reference = NULL;
    Py_ssize_t ref_len = 0;
    const Py_UCS4 *ref = xsd_attr(schema->tree, node, "ref", &ref_len);
    if (ref == NULL) {
        if (required) {
            PyErr_Format(PyExc_ValueError, "a %s in a content model must have a ref attribute", kind);
            return -1;
        }
        return 0;
    }
    const qname *name = &schema_node_refs(schema, node)->ref;
    own->reference = xsd_in_target(schema, name) ? named_find(table, name->local, name->local_len) : NULL;
    if (own->reference != NULL) {
        return 0;
    }
    char buffer[256];
    PyErr_Format(PyExc_ValueError, "%s reference '%s' does not resolve to a declared %s", kind,
                 name_utf8(ref, ref_len, buffer, sizeof(buffer)), kind);
    return -1;
}

/* The head a global element's substitutionGroup names. XSD 1.0 gives a local declaration no substitution group, and a
   head that resolves to nothing would leave the member's type and its place in content models unknown. The QName
   resolves in the member's namespace scope (§3.15.3), and every global element sits in the target namespace, so a
   prefix bound elsewhere or bound to nothing names no head. */
static int xsd_require_head(th_schema *schema, th_node *node) {
    xnode *own = xsd_xnode(schema, schema_node_qname(schema, node));
    own->head = NULL;
    own->heads = 0;
    own->member_count = 0;
    Py_ssize_t group_len = 0;
    const Py_UCS4 *group = xsd_attr(schema->tree, node, "substitutionGroup", &group_len);
    if (group == NULL) {
        return 0;
    }
    if (node->parent != schema->root) {
        PyErr_SetString(PyExc_ValueError, "substitutionGroup is allowed only on a global element declaration");
        return -1;
    }
    const qname *name = &schema_node_refs(schema, node)->head;
    own->head = xsd_in_target(schema, name) ? named_find(&schema->elements, name->local, name->local_len) : NULL;
    if (own->head != NULL) {
        return 0;
    }
    char buffer[256];
    PyErr_Format(PyExc_ValueError, "substitution group head '%s' does not resolve to a declared element",
                 name_utf8(group, group_len, buffer, sizeof(buffer)));
    return -1;
}

/* allow_complex matches where the element and attribute validators look a type up. A built-in type is named in the
   XML Schema namespace and a declared one in the target namespace. */
static int xsd_require_type(th_schema *schema, th_node *node, int allow_complex) {
    Py_ssize_t type_len = 0;
    const Py_UCS4 *type = xsd_attr(schema->tree, node, "type", &type_len);
    if (type == NULL) {
        return 0;
    }
    const qname written = schema_node_entry(schema, node)->type;
    if (xsd_names_builtin(schema, &written)) {
        if (xsd_is_builtin_type(written.local, written.local_len)) {
            return 0;
        }
    } else if (xsd_in_target(schema, &written)) {
        xnode *own = xsd_xnode(schema, schema_node_qname(schema, node));
        own->complex_type = allow_complex ? named_find(&schema->complex_types, written.local, written.local_len) : NULL;
        own->simple_type = named_find(&schema->simple_types, written.local, written.local_len);
        if (own->complex_type != NULL || own->simple_type != NULL) {
            return 0;
        }
    }
    char buffer[256];
    PyErr_Format(PyExc_ValueError, "type '%s' does not resolve to a declared type",
                 name_utf8(type, type_len, buffer, sizeof(buffer)));
    return -1;
}

/* One name of an xs:list's itemType or an xs:union's memberTypes. */
static int xsd_require_member(th_schema *schema, const sqmember *member) {
    const qname *name = &member->name;
    const int found =
        xsd_names_builtin(schema, name)
            ? xsd_is_builtin_type(name->local, name->local_len)
            : xsd_in_target(schema, name) && named_find(&schema->simple_types, name->local, name->local_len) != NULL;
    if (found) {
        return 0;
    }
    char buffer[256];
    PyErr_Format(PyExc_ValueError, "type '%s' does not resolve to a declared type",
                 name_utf8(member->text, member->text_len, buffer, sizeof(buffer)));
    return -1;
}

/* A list needs exactly one item type and a union at least one member type, each named by the attribute or given as a
   simpleType child. A value of either is checked against every name, so each must resolve. */
static int xsd_require_members(th_schema *schema, th_node *node, const char *attr, int list) {
    const sqref_entry *refs = schema_node_refs(schema, node);
    for (Py_ssize_t index = 0; index < refs->member_count; index++) {
        if (xsd_require_member(schema, &refs->members[index]) < 0) {
            return -1;
        }
    }
    Py_ssize_t count = refs->member_count;
    for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
        count += is_schema_el(schema, child, XSD_NS, "simpleType");
    }
    if (list ? count != 1 : count == 0) {
        PyErr_Format(PyExc_ValueError,
                     list ? "xs:list requires one item type: an %s attribute or a simpleType child"
                          : "xs:union requires a member type: a %s attribute or a simpleType child",
                     attr);
        return -1;
    }
    /* cos-st-restricts.2.1: a list's item type has a {variety} of atomic or union, and xs:anySimpleType has none
       (Structures 3.14.7) */
    const qname *item = list && refs->member_count == 1 ? &refs->members[0].name : NULL;
    if (item == NULL || !xsd_names_builtin(schema, item) ||
        !u_eq_ascii(item->local, item->local_len, "anySimpleType") || xsd_in_annotation(schema, node)) {
        return 0;
    }
    PyErr_SetString(PyExc_ValueError,
                    "xs:list cannot take xs:anySimpleType as its item type, which has no variety; name an atomic or "
                    "union type");
    return -1;
}

static TH_NOINLINE int xsd_is_builtin_type(const Py_UCS4 *local, Py_ssize_t local_len) {
    if (dt_lookup(local, local_len) != DT_UNKNOWN) {
        return 1;
    }
    /* These XSD 1.0 types retain the existing fallback without dedicated datatype handlers. */
    static const char *const names[] = {"anyType"};
    for (size_t index = 0; index < sizeof(names) / sizeof(names[0]); index++) {
        if (u_eq_ascii(local, local_len, names[index])) {
            return 1;
        }
    }
    return 0;
}

/* The schema for schemas gives a simpleContent extension the content (annotation?, ((attribute | attributeGroup)*,
   anyAttribute?)), whose content type is its base's, so it states no facet and no inline type, and a complexContent
   extension (annotation?, ((group | all | choice | sequence)?, ((attribute | attributeGroup)*, anyAttribute?)))
   (Structures 3.4.2). Read at an XSD child of an extension, `simple` when the extension is of simple content; the
   order and count of the children are left alone. */
static int xsd_require_extension_child(th_schema *schema, th_node *node, const qname *name, int kind, int simple) {
    const unsigned attributes = (1U << XSD_ATTRIBUTE) | (1U << XSD_ATTRIBUTE_GROUP) | (1U << XSD_ANY_ATTRIBUTE);
    const unsigned models = (1U << XSD_SEQUENCE) | (1U << XSD_CHOICE) | (1U << XSD_ALL) | (1U << XSD_GROUP);
    const unsigned allowed = simple ? attributes : attributes | models;
    if ((kind < XSD_CHILD_KINDS && ((allowed >> kind) & 1U) != 0) ||
        (kind == XSD_CHILD_KINDS && u_eq_ascii(name->local, name->local_len, "annotation")) ||
        xsd_in_annotation(schema, node)) {
        return 0;
    }
    const int narrows = kind == XSD_SIMPLE_TYPE || facet_fix_bit(name->local, name->local_len) != 0 ||
                        u_eq_ascii(name->local, name->local_len, "pattern") ||
                        u_eq_ascii(name->local, name->local_len, "enumeration");
    char buffer[32];
    PyErr_Format(PyExc_ValueError, "an xs:extension of %s content cannot hold xs:%s%s", simple ? "simple" : "complex",
                 name_utf8(name->local, name->local_len, buffer, sizeof(buffer)),
                 simple && narrows ? "; narrow the content in an xs:restriction" : "");
    return -1;
}

/* A restriction without a base attribute restricts nothing, unless it is a simple type's with an inline simpleType:
   src-simple-type.2 asks a simple type's restriction for a base attribute or an inline type, and the schema for schemas
   requires the base of a simpleContent or complexContent restriction (Structures 3.4.2). */
static int xsd_require_restricted(th_schema *schema, th_node *node) {
    const int simple_type = is_schema_el(schema, node->parent, XSD_NS, "simpleType");
    if ((simple_type && first_schema_child(schema, node, XSD_NS, "simpleType") != NULL) ||
        xsd_in_annotation(schema, node)) {
        return 0;
    }
    PyErr_SetString(PyExc_ValueError, simple_type
                                          ? "an xs:restriction of a simple type needs a base attribute or an inline "
                                            "xs:simpleType"
                                          : "an xs:restriction of simple or complex content needs a base attribute");
    return -1;
}

/* src-simple-type.2 again: a simple type's restriction takes a base attribute or an inline simpleType, "but not both".
   Read at the inline type, which is rarer than the facets a scan of the restriction would step over. */
static int xsd_require_one_base(th_schema *schema, th_node *node) {
    th_node *restriction = node->parent;
    Py_ssize_t base_len = 0;
    if (xsd_attr(schema->tree, restriction, "base", &base_len) == NULL ||
        !is_schema_el(schema, restriction->parent, XSD_NS, "simpleType") || xsd_in_annotation(schema, node)) {
        return 0;
    }
    PyErr_SetString(PyExc_ValueError,
                    "an xs:restriction of a simple type takes a base attribute or an inline xs:simpleType, not both");
    return -1;
}

/* src-ct.2.1: the base of a simpleContent restriction is a complex type, one with simple content or, holding the inline
   xs:simpleType clause 2.2 then asks for, one with mixed and emptiable content such as xs:anyType; only an extension
   takes a simple type (2.1.3). Read at a restriction whose base names a built-in or a simple type of the schema. */
static int xsd_require_complex_base(th_schema *schema, th_node *node, const qname *base) {
    const int any_type = xsd_names_builtin(schema, base) && u_eq_ascii(base->local, base->local_len, "anyType");
    if ((any_type && first_schema_child(schema, node, XSD_NS, "simpleType") != NULL) ||
        xsd_in_annotation(schema, node)) {
        return 0;
    }
    PyErr_SetString(PyExc_ValueError, any_type ? "an xs:restriction of simple content with base xs:anyType needs an "
                                                 "inline xs:simpleType"
                                               : "an xs:restriction of simple content needs a complex type as its "
                                                 "base; only an xs:extension of simple content takes a simple type");
    return -1;
}

static int xsd_require_base(th_schema *schema, th_node *node, int kind) {
    xnode *own = xsd_xnode(schema, schema_node_qname(schema, node));
    own->reference = NULL;
    th_tree *tree = schema->tree;
    Py_ssize_t base_len = 0;
    const Py_UCS4 *base = xsd_attr(tree, node, "base", &base_len);
    if (base == NULL) {
        if (kind == XSD_RESTRICTION) {
            return xsd_require_restricted(schema, node);
        }
        /* the schema for schemas gives xs:extensionType <xs:attribute name="base" type="xs:QName" use="required"/> */
        if (xsd_in_annotation(schema, node)) {
            return 0;
        }
        PyErr_SetString(PyExc_ValueError, "an xs:extension needs a base attribute naming the type it extends");
        return -1;
    }
    const qname written = schema_node_entry(schema, node)->base;
    const Py_UCS4 *local = written.local;
    Py_ssize_t local_len = written.local_len;
    th_node *parent = node->parent;
    int found;
    if (xsd_names_builtin(schema, &written)) {
        found = xsd_is_builtin_type(local, local_len);
        /* st-props-correct.2: following a simple type's {base type definition} reaches a built-in primitive or the
           simple ur-type, never the complex xs:anyType; src-ct.2.1: a simpleContent extension extends a simple type
           or a complex type with simple content, and xs:anyType's content is mixed */
        const int simple_type = is_schema_el(schema, parent, XSD_NS, "simpleType");
        if (found && u_eq_ascii(local, local_len, "anyType") &&
            (simple_type || (kind == XSD_EXTENSION && is_schema_el(schema, parent, XSD_NS, "simpleContent"))) &&
            !xsd_in_annotation(schema, node)) {
            PyErr_SetString(PyExc_ValueError, simple_type ? "a simple type cannot restrict xs:anyType, which is a "
                                                            "complex type; restrict a primitive type such as xs:string"
                                                          : "an xs:extension of simple content cannot extend "
                                                            "xs:anyType, whose content is not simple");
            return -1;
        }
    } else if (!xsd_in_target(schema, &written)) {
        found = 0;
    } else if (is_schema_el(schema, parent, XSD_NS, "simpleType")) {
        found = named_find(&schema->simple_types, local, local_len) != NULL;
    } else {
        own->reference = named_find(&schema->complex_types, local, local_len);
        found = own->reference != NULL || (is_schema_el(schema, parent, XSD_NS, "simpleContent") &&
                                           named_find(&schema->simple_types, local, local_len) != NULL);
    }
    if (found) {
        return kind == XSD_RESTRICTION && own->reference == NULL &&
                       is_schema_el(schema, parent, XSD_NS, "simpleContent")
                   ? xsd_require_complex_base(schema, node, &written)
                   : 0;
    }
    char buffer[256];
    PyErr_Format(PyExc_ValueError, "base type '%s' does not resolve to a declared type",
                 name_utf8(base, base_len, buffer, sizeof(buffer)));
    return -1;
}

static int xsd_record_facets(th_schema *schema, th_node *node, int content) {
    if (schema->facet_count == schema->facet_cap) {
        size_t capacity, bytes;
        const int fits =
            th_grow_cap(schema->facet_count + 1, schema->facet_cap, 8, sizeof(xfacet_entry), &capacity, &bytes);
        if (!fits) {   /* GCOVR_EXCL_BR_LINE: allocation size overflow */
            return -1; /* GCOVR_EXCL_LINE */
        }
        xfacet_entry *entries = arena_alloc(&schema->mem, bytes);
        if (entries == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;         /* GCOVR_EXCL_LINE */
        }
        if (schema->facet_count > 0) {
            memcpy(entries, schema->facet_entries, schema->facet_count * sizeof(xfacet_entry));
        }
        schema->facet_entries = entries;
        schema->facet_cap = capacity;
    }
    xfacet_entry *entry = &schema->facet_entries[schema->facet_count++];
    *entry = (xfacet_entry){.node = node, .base_id = -1};
    return xsd_gather_facets(schema, entry, content);
}

/* Room for one more element in an arena array that doubles; NULL when the arena or the size arithmetic fails. */
static void *xsd_grow(th_schema *schema, void *items, size_t count, size_t *cap, size_t elem_size) {
    if (count < *cap) {
        return items;
    }
    size_t capacity, bytes;
    if (!th_grow_cap(count + 1, *cap, 8, elem_size, &capacity, &bytes)) { /* GCOVR_EXCL_BR_LINE: size overflow */
        return NULL;                                                      /* GCOVR_EXCL_LINE */
    }
    void *grown = arena_alloc(&schema->mem, bytes);
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return NULL;     /* GCOVR_EXCL_LINE */
    }
    if (count > 0) {
        memcpy(grown, items, count * elem_size);
    }
    *cap = capacity;
    return grown;
}

/* The XSD_CHILD_NAMES kind of an XSD element's local name, or XSD_CHILD_KINDS for a name validation never looks up. */
static int xsd_child_kind(const qname *name) {
    /* the length, and where two names share one their first or second letter, leaves one candidate to compare */
    int kind;
    switch (name->local_len) {
    case 3:
        kind = name->local[1] == 'l' ? XSD_ALL : XSD_ANY;
        break;
    case 5:
        kind = XSD_GROUP;
        break;
    case 6:
        kind = XSD_CHOICE;
        break;
    case 7:
        kind = XSD_ELEMENT;
        break;
    case 8:
        kind = XSD_SEQUENCE;
        break;
    case 9:
        kind = name->local[0] == 'e' ? XSD_EXTENSION : XSD_ATTRIBUTE;
        break;
    case 10:
        kind = XSD_SIMPLE_TYPE;
        break;
    case 11:
        kind = name->local[0] == 'c' ? XSD_COMPLEX_TYPE : XSD_RESTRICTION;
        break;
    case 12:
        kind = XSD_ANY_ATTRIBUTE;
        break;
    case 13:
        kind = XSD_SIMPLE_CONTENT;
        break;
    case 14:
        kind = name->local[0] == 'c' ? XSD_COMPLEX_CONTENT : XSD_ATTRIBUTE_GROUP;
        break;
    default:
        return XSD_CHILD_KINDS;
    }
    return u_eq_ascii(name->local, name->local_len, XSD_CHILD_NAMES[kind]) ? kind : XSD_CHILD_KINDS;
}

static int xsd_push_child(th_schema *schema, xchild **items, size_t *count, size_t *cap, th_node *child,
                          const xnode *own) {
    xchild *grown = xsd_grow(schema, *items, *count, cap, sizeof(xchild));
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    *items = grown;
    grown[(*count)++] = (xchild){child, own->kind, own};
    return 0;
}

/* Enter `child`, an XSD element of this name, into its parent's entry when validation looks for that name. *slot is the
   index of that entry, XSD_NO_ENTRY until the parent's first such child opens it. */
static int xsd_record_child(th_schema *schema, size_t *slot, th_node *child, const xnode *own) {
    const int kind = own->kind;
    if (*slot == XSD_NO_ENTRY) {
        xchild_entry *entries =
            xsd_grow(schema, schema->child_entries, schema->child_count, &schema->child_cap, sizeof(xchild_entry));
        if (entries == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;         /* GCOVR_EXCL_LINE */
        }
        schema->child_entries = entries;
        *slot = schema->child_count++;
        memset(&entries[*slot], 0, sizeof(xchild_entry));
    }
    xchild_entry *entry = &schema->child_entries[*slot];
    if (entry->first[kind] == NULL) {
        entry->first[kind] = child;
    }
    if (entry->model_group == NULL && (kind == XSD_SEQUENCE || kind == XSD_CHOICE || kind == XSD_ALL)) {
        entry->model_group = child;
    }
    if (kind == XSD_ATTRIBUTE || kind == XSD_ATTRIBUTE_GROUP || kind == XSD_ANY_ATTRIBUTE ||
        kind == XSD_COMPLEX_CONTENT || kind == XSD_SIMPLE_CONTENT) {
        return xsd_push_child(schema, &entry->attrs, &entry->attr_count, &entry->attr_cap, child, own);
    }
    if (kind == XSD_ELEMENT || kind == XSD_ANY || kind == XSD_SEQUENCE || kind == XSD_CHOICE || kind == XSD_ALL ||
        kind == XSD_GROUP) {
        return xsd_push_child(schema, &entry->particles, &entry->particle_count, &entry->particle_cap, child, own);
    }
    return 0;
}

static int xsd_facet_order(const void *left, const void *right) {
    const uintptr_t left_node = (uintptr_t)((const xfacet_entry *)left)->node;
    const uintptr_t right_node = (uintptr_t)((const xfacet_entry *)right)->node;
    return (left_node > right_node) - (left_node < right_node);
}

/* xsd_cache_facets records every simpleType and simpleContent of the schema, so the search always hits. */
static xfacet_entry *xsd_facet_entry(const th_schema *schema, const th_node *node) {
    size_t low = 0, high = schema->facet_count;
    while (low < high) {
        const size_t middle = low + (high - low) / 2;
        if ((uintptr_t)schema->facet_entries[middle].node < (uintptr_t)node) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return &schema->facet_entries[low];
}

typedef struct {
    const facetset **items;
    size_t count, cap;
} xfacet_levels;

static int xsd_push_level(arena *mem, xfacet_levels *levels, const facetset *level) {
    if (levels->count == levels->cap) {
        size_t capacity, bytes;
        const int fits = th_grow_cap(levels->count + 1, levels->cap, 16, sizeof(*levels->items), &capacity, &bytes);
        if (!fits) {   /* GCOVR_EXCL_BR_LINE: allocation size overflow */
            return -1; /* GCOVR_EXCL_LINE */
        }
        const facetset **grown = arena_alloc(mem, bytes);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        if (levels->count > 0) {
            memcpy(grown, levels->items, levels->count * sizeof(*grown));
        }
        levels->items = grown;
        levels->cap = capacity;
    }
    levels->items[levels->count++] = level;
    return 0;
}

typedef struct {
    xfacet_levels enums, patterns;
} xfacet_fold;

/* A derivation xsd_fold_facets is inside. */
typedef struct {
    const xfacet_entry *entry;
    int depth;   /* hops from the type being linked */
    int base_id; /* the built-in type reached so far */
    int stage;   /* 0 before the named base, 1 before the inline type, 2 before the derivation's own facets */
    int took;    /* the last stage pushed the derivation it folds, whose result the next stage takes */
    int folded;  /* an atomic derivation of the schema was folded under this one; `facets` holds its whiteSpace */
} xfacet_frame;

/* Fold a derivation's own facets into `facets` once its base and inline type are folded; the built-in type reached.
   Over a built-in base the whiteSpace starts as the built-in's, over a derivation of the schema as that one's
   (Datatypes 4.1.5: a restriction's facets are its base's, with its own replacing them). */
static int xsd_fold_own(arena *mem, const xfacet_entry *entry, int base_id, int folded, facetset *facets,
                        xfacet_fold *fold) {
    const facetset *own = entry->own;
    if (base_id < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;     /* GCOVR_EXCL_LINE */
    }
    facets->base_id = base_id;
    if (!entry->keeps_ws && !folded) {
        facets->ws = dt_default_ws(base_id);
    }
    if (facet_inherit(mem, facets, own) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;                             /* GCOVR_EXCL_LINE */
    }
    if (own->enum_count > 0) {
        if (xsd_push_level(mem, &fold->enums, own) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;                                    /* GCOVR_EXCL_LINE */
        }
    }
    if (own->pattern_count > 0) {
        if (xsd_push_level(mem, &fold->patterns, own) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;                                       /* GCOVR_EXCL_LINE */
        }
    }
    return base_id;
}

/* `facets` as `folded` holds them, with copies of the parts facet_inherit writes in place. */
static int xsd_take_folded(arena *mem, facetset *facets, const facetset *folded) {
    *facets = *folded;
    if (folded->ranges != NULL) {
        facets->ranges = arena_alloc(mem, RANGE_COUNT * sizeof(facet_range));
        if (facets->ranges == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;                /* GCOVR_EXCL_LINE */
        }
        memcpy(facets->ranges, folded->ranges, RANGE_COUNT * sizeof(facet_range));
    }
    if (folded->limits != NULL) {
        facets->limits = arena_alloc(mem, sizeof(facet_limits));
        if (facets->limits == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;                /* GCOVR_EXCL_LINE */
        }
        *facets->limits = *folded->limits;
    }
    return 0;
}

/* Fold `root` into `facets`: each derivation's named base or inline type first, then its own facets. A simpleContent
   restriction that holds an inline type restricts that type, not its base's content type (Structures 3.4.2, {content
   type} clause 1.1), so its base is not folded. A later scalar facet replaces an earlier one, and every enumeration and
   pattern on the way applies, so only a pointer to each derivation that states some is kept. Inline types nest as deep
   as the schema, so the derivations under way sit on an explicit stack. With `shared`, the derivations are folded
   after the ones they derive from, and the one the type being linked derives from is taken whole as it was folded and
   set in *shared, whose enumerations and patterns the caller adds: a chain is folded once, not once for each type below
   it. Without `shared`, a chain may loop, and a hop counts toward XSD_MAX_BASE_DEPTH from the type being linked.
   Returns the built-in type reached, or -1 when out of memory. */
static int xsd_fold_facets(arena *mem, const xfacet_entry *root, facetset *facets, xfacet_fold *fold,
                           const xfacet_entry **shared) {
    xfacet_frame local[16];
    xfacet_frame *stack = local;
    Py_ssize_t depth = 1, cap = 16;
    stack[0] = (xfacet_frame){root, 0, 0, 0, 0, 0};
    int result = 0;
    int pristine = shared != NULL;
    while (depth > 0) {
        xfacet_frame *top = &stack[depth - 1];
        const xfacet_entry *entry = top->entry;
        const xfacet_entry *next = NULL;
        if (top->took) {
            top->base_id = result;
            top->took = 0;
        }
        if (top->stage == 0) {
            TH_WORK_STEP();
            if (entry->own == NULL) {
                result = facets->base_id;
                depth--;
                continue;
            }
            top->base_id = facets->base_id;
            if (entry->base_id >= 0) {
                if (entry->base != NULL && entry->inner == NULL &&
                    (shared != NULL || top->depth < XSD_MAX_BASE_DEPTH)) {
                    next = entry->base;
                } else {
                    top->base_id = entry->base_id;
                }
            }
        } else if (top->stage == 1) {
            next = entry->inner;
        } else {
            result = xsd_fold_own(mem, entry, top->base_id, top->folded, facets, fold);
            if (result < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                break;        /* GCOVR_EXCL_LINE */
            }
            pristine = 0;
            depth--;
            continue;
        }
        top->stage++;
        if (next != NULL) {
            /* a list or union states no whiteSpace of its own */
            top->folded |= next->own != NULL;
            if (pristine) {
                if (xsd_take_folded(mem, facets, &next->facets) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM */
                    result = -1;                                       /* GCOVR_EXCL_LINE */
                    break;                                             /* GCOVR_EXCL_LINE */
                }
                top->base_id = result = next->facets.base_id;
                *shared = next;
                pristine = 0;
                continue;
            }
            xfacet_frame *grown = walk_reserve(stack, local, depth, &cap, sizeof(xfacet_frame));
            if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                result = -1;     /* GCOVR_EXCL_LINE */
                break;           /* GCOVR_EXCL_LINE */
            }
            stack = grown;
            stack[depth - 1].took = 1;
            stack[depth] = (xfacet_frame){next, stack[depth - 1].depth + 1, 0, 0, 0, 0};
            depth++;
        }
    }
    walk_release(stack, local);
    return result;
}

/* The levels a walk folded, ahead of `tail`, the levels of the derivation it took whole. */
static int xsd_keep_levels(arena *mem, const xfacet_levels *levels, const facet_level *tail, Py_ssize_t tail_count,
                           const facet_level **kept, Py_ssize_t *count) {
    *kept = tail;
    *count = tail_count + (Py_ssize_t)levels->count;
    if (levels->count == 0) {
        return 0;
    }
    facet_level *nodes = arena_alloc(mem, levels->count * sizeof(*nodes));
    if (nodes == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    for (size_t index = 0; index < levels->count; index++) {
        nodes[index] = (facet_level){levels->items[index], *kept};
        *kept = &nodes[index];
    }
    return 0;
}

/* The list or union that the chain of restrictions from each entry ends in, so a value of a restriction of a list is
   checked item by item however long the chain is. Each entry leads to one next entry, so the walks share their tails
   and every entry is settled once; a chain that ends in an atomic type, or loops back on itself, has no root. */
static int xsd_settle_roots(th_schema *schema) {
    const size_t count = schema->facet_count;
    xfacet_entry **path = arena_alloc(&schema->mem, count * sizeof(*path));
    if (path == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    for (size_t index = 0; index < count; index++) {
        const xfacet_entry *root = NULL;
        size_t depth = 0;
        xfacet_entry *cur = &schema->facet_entries[index];
        for (;;) {
            if (cur->root_state == 2) {
                root = cur->root;
                break;
            }
            if (cur->root_state == 1) {
                break;
            }
            cur->root_state = 1;
            path[depth++] = cur;
            if (cur->variety != XSD_ATOMIC) {
                root = cur;
                break;
            }
            cur = cur->inner != NULL ? cur->inner : cur->base;
            if (cur == NULL) {
                break;
            }
        }
        while (depth > 0) {
            xfacet_entry *settled = path[--depth];
            settled->root = root;
            settled->root_state = 2;
        }
    }
    return 0;
}

/* The derivations in an order that puts each after every one its values are checked through: its named base, its
   inline type, and the item or member types of a list or union. A cycle among them, which the compile refuses once
   the types are built, sets *cyclic, and the walk takes it as ending where it closes. NULL when memory runs out. */
static xfacet_entry **xsd_entries_in_check_order(th_schema *schema, int *cyclic) {
    const size_t count = schema->facet_count;
    xfacet_entry **order = arena_alloc(&schema->mem, count * sizeof(*order));
    struct {
        xfacet_entry *entry;
        Py_ssize_t edge;
    } *stack = arena_alloc(&schema->mem, count * sizeof(*stack));
    unsigned char *state = arena_alloc(&schema->mem, count);
    if (order == NULL || stack == NULL || state == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory();                                  /* GCOVR_EXCL_LINE */
        return NULL;                                       /* GCOVR_EXCL_LINE */
    }
    memset(state, 0, count);
    size_t placed = 0;
    for (size_t start = 0; start < count; start++) {
        if (state[start] != 0) {
            continue;
        }
        size_t depth = 0;
        stack[depth++].entry = &schema->facet_entries[start];
        stack[0].edge = 0;
        state[start] = 1;
        while (depth > 0) {
            xfacet_entry *top = stack[depth - 1].entry;
            const Py_ssize_t edge = stack[depth - 1].edge++;
            const Py_ssize_t members = top->variety != XSD_ATOMIC ? top->member_count : 0;
            if (edge >= 2 + members) {
                order[placed++] = top;
                state[top - schema->facet_entries] = 2;
                depth--;
                continue;
            }
            xfacet_entry *next = edge == 0   ? top->base
                                 : edge == 1 ? top->inner
                                 : top->members[edge - 2].type != NULL
                                     ? xsd_facet_entry(schema, top->members[edge - 2].type)
                                     : NULL;
            *cyclic |= next != NULL && state[next - schema->facet_entries] == 1;
            if (next != NULL && state[next - schema->facet_entries] == 0) {
                state[next - schema->facet_entries] = 1;
                stack[depth].entry = next;
                stack[depth++].edge = 0;
            }
        }
    }
    return order;
}

/* Runs once the entries are sorted and stay put. Each type is folded after the ones it derives from, and takes the
   fold of the first of them whole, so a chain costs each type its own facets and one pointer however long it is. A
   schema that derives a type from itself is folded as far as XSD_MAX_BASE_DEPTH from each type instead, to be refused
   once its types are built. */
static int xsd_link_facets(th_schema *schema) {
    for (size_t index = 0; index < schema->facet_count; index++) {
        xfacet_entry *entry = &schema->facet_entries[index];
        if (entry->base_node != NULL) {
            entry->base = xsd_facet_entry(schema, entry->base_node);
        }
        if (entry->inner_node != NULL) {
            entry->inner = xsd_facet_entry(schema, entry->inner_node);
        }
    }
    if (xsd_settle_roots(schema) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;                      /* GCOVR_EXCL_LINE */
    }
    int cyclic = 0;
    xfacet_entry **order = xsd_entries_in_check_order(schema, &cyclic);
    if (order == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    xfacet_fold fold = {{NULL, 0, 0}, {NULL, 0, 0}};
    for (size_t index = 0; index < schema->facet_count; index++) {
        xfacet_entry *entry = order[index];
        facetset *facets = &entry->facets;
        facetset_init(facets, DT_STRING);
        fold.enums.count = fold.patterns.count = 0;
        const xfacet_entry *shared = NULL;
        const int folded = xsd_fold_facets(&schema->mem, entry, facets, &fold, cyclic ? NULL : &shared);
        if (folded < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;    /* GCOVR_EXCL_LINE */
        }
        facet_parse_ranges(facets);
        static const xfacet_entry none = {0};
        const xfacet_entry *taken = shared != NULL ? shared : &none;
        /* each level keys its enumerations once xsd_check_values has checked them, so the levels are kept by pointer */
        const int kept_enums = xsd_keep_levels(&schema->mem, &fold.enums, taken->levels.enums, taken->levels.enum_count,
                                               &entry->levels.enums, &entry->levels.enum_count);
        const int kept_patterns =
            xsd_keep_levels(&schema->mem, &fold.patterns, taken->levels.patterns, taken->levels.pattern_count,
                            &entry->levels.patterns, &entry->levels.pattern_count);
        if (kept_enums < 0 || kept_patterns < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;                             /* GCOVR_EXCL_LINE */
        }
        entry->checks = taken->checks;
        for (size_t level = 0; level < fold.enums.count; level++) {
            entry->checks += (fold.enums.items[level]->enum_count + 19) / 20;
        }
        for (size_t level = 0; level < fold.patterns.count; level++) {
            entry->checks += fold.patterns.items[level]->pattern_count;
        }
    }
    return 0;
}

static void xsd_record_identity(th_schema *schema, th_node *node, int type, const Py_UCS4 *value, Py_ssize_t len) {
    Py_UCS4 *copy = arena_alloc(&schema->mem, (size_t)len * sizeof(Py_UCS4));
    if (copy == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM */
        return;         /* GCOVR_EXCL_LINE */
    }
    memcpy(copy, value, (size_t)len * sizeof(Py_UCS4));
    for (Py_ssize_t at = 0; at < len;) {
        const Py_ssize_t end = xsd_name_end(copy, len, at);
        named_vec *names = &schema->identities;
        if (named_push(schema, names, copy + at, end - at, node) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM */
            return;                                                     /* GCOVR_EXCL_LINE */
        }
        names->items[names->len - 1].is_id = type == DT_ID;
        at = end + 1;
    }
}

/* The slot of name in the table of IDs, or the empty slot it would take. The document picks its IDs, and under the
   fixed FNV-1a of named_index it could pick ones that share one run of slots, so the table hashes under th_name_hash
   (core/hash.h). */
static size_t xsd_id_slot(const named_node **slots, size_t mask, const Py_UCS4 *name, Py_ssize_t len) {
    size_t slot = th_name_hash(name, len * (Py_ssize_t)sizeof(Py_UCS4)) & mask;
    while (slots[slot] != NULL && !u_eq_u(slots[slot]->name, slots[slot]->len, name, len)) {
        TH_WORK_STEP();
        slot = (slot + 1) & mask;
    }
    return slot;
}

static void xsd_check_identities(valctx *ctx, th_node *root) {
    const named_vec *names = &ctx->schema->identities;
    if (names->len == 0) {
        return;
    }
    size_t cap = 8;
    while (cap < (size_t)names->len * 2) {
        cap *= 2;
    }
    const named_node **slots = arena_alloc(&ctx->schema->mem, cap * sizeof(*slots));
    if (slots == NULL) {  /* GCOVR_EXCL_BR_LINE: arena OOM */
        ctx->failed = 1;  /* GCOVR_EXCL_LINE */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return;           /* GCOVR_EXCL_LINE */
    }
    memset(slots, 0, cap * sizeof(*slots));
    for (Py_ssize_t i = 0; i < names->len; i++) {
        const named_node *entry = names->items + i;
        if (entry->is_id) {
            const size_t slot = xsd_id_slot(slots, cap - 1, entry->name, entry->len);
            if (slots[slot] == NULL) {
                slots[slot] = entry;
            }
        }
    }
    for (Py_ssize_t i = 0; i < names->len; i++) {
        const named_node *entry = names->items + i;
        const named_node *first = slots[xsd_id_slot(slots, cap - 1, entry->name, entry->len)];
        if (entry->is_id ? first == entry : first != NULL) {
            continue;
        }
        th_node *path[TH_VALIDATE_MAX_DEPTH + 1];
        size_t depth = 0;
        for (th_node *node = entry->node; node != root->parent; node = node->parent) {
            path[depth++] = node;
        }
        ctx->path.len = 0;
        while (depth > 0) {
            const th_node *node = path[--depth];
            const Py_UCS4 *local, *prefix;
            Py_ssize_t len, prefix_len;
            split_prefix(node->text, node->text_len, &local, &len, &prefix, &prefix_len);
            if (path_push(&ctx->path, local, len) < 0) { /* GCOVR_EXCL_BR_LINE: OOM */
                ctx->failed = 1;                         /* GCOVR_EXCL_LINE */
                PyErr_NoMemory();                        /* GCOVR_EXCL_LINE */
                return;                                  /* GCOVR_EXCL_LINE */
            }
        }
        char buffer[128];
        report(ctx, entry->node, "structure", entry->is_id ? "duplicate ID '%s'" : "IDREF '%s' names no ID",
               name_utf8(entry->name, entry->len, buffer, sizeof(buffer)));
    }
}

static int xsd_check_simple(valctx *ctx, th_node *node, int builtin_id, th_node *simpletype, const Py_UCS4 *value,
                            Py_ssize_t len, int item);

/* Whether a value is written as one of the enumerations of every level, as the level keeps them: a list's collapsed,
   a union's as written. Such a value needs no key. */
static int xsd_texts_listed(const facet_levels *levels, const Py_UCS4 *value, Py_ssize_t len) {
    const strspan text = {value, len, NULL};
    for (const facet_level *level = levels->enums; level != NULL; level = level->next) {
        const facet_checked *checked = level->set->checked;
        if (checked == NULL || !dt_key_listed(checked->texts, level->set->enum_count, &text)) {
            return 0;
        }
    }
    return 1;
}

/* Whether each item of a list is valid against the item type, the items read from the value as written. */
static int xsd_check_items(valctx *ctx, th_node *node, const xsd_member *item, const Py_UCS4 *value, Py_ssize_t len) {
    int ok = 1;
    for (Py_ssize_t at = 0; at < len;) {
        if (is_xml_space(value[at])) {
            at++;
            continue;
        }
        const Py_ssize_t end = xsd_name_end(value, len, at);
        if (xsd_check_simple(ctx, node, item->builtin, item->type, value + at, end - at, 1) < 0) {
            ok = 0;
        }
        at = end;
    }
    return ok;
}

/* xsd_check_items, leaving the list's key in the key buffer: 'L', then each item's key after its length. */
static int xsd_check_item_keys(valctx *ctx, th_node *node, const xsd_member *item, const Py_UCS4 *value,
                               Py_ssize_t len) {
    th_schema *schema = ctx->schema;
    const int want_key = ctx->want_key;
    Py_UCS4 *opening = dt_key_room(schema, 1);
    if (opening == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return 0;          /* GCOVR_EXCL_LINE */
    }
    *opening = 'L';
    int ok = 1;
    ctx->want_key = 1;
    for (Py_ssize_t at = 0; at < len;) {
        if (is_xml_space(value[at])) {
            at++;
            continue;
        }
        const Py_ssize_t end = xsd_name_end(value, len, at);
        /* the length goes in once the item's key is written, which may move the buffer */
        const Py_ssize_t length_at = schema->key_len;
        if (dt_key_room(schema, 2) == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            ok = 0;                           /* GCOVR_EXCL_LINE */
            break;                            /* GCOVR_EXCL_LINE */
        }
        if (xsd_check_simple(ctx, node, item->builtin, item->type, value + at, end - at, 1) < 0) {
            ok = 0;
        } else {
            dt_key_item_length(schema->key_buffer + length_at, schema->key_len - length_at - 2);
        }
        at = end;
    }
    ctx->want_key = want_key;
    return ok;
}

/* A list is valid when each of its items is valid against the item type. Its items are read from the value as written:
   checking one may normalize into the buffer the collapsed copy is made in, so that copy is only made afterwards, for
   the facets of the list. The length facets count items. A list needs its key, its items' keys, only when it is not
   written as one of each enumeration's values: a value that already reads as its collapsed copy is looked up as it
   stands, and one with more whitespace is keyed. */
static int xsd_check_list(valctx *ctx, th_node *node, const xfacet_entry *list, const xfacet_entry *entry,
                          const Py_UCS4 *value, Py_ssize_t len) {
    th_schema *schema = ctx->schema;
    const Py_ssize_t key_start = schema->key_len;
    const int keyed = ctx->want_key || (entry->levels.enum_count > 0 && !xsd_texts_listed(&entry->levels, value, len));
    int ok = keyed ? xsd_check_item_keys(ctx, node, &list->members[0], value, len)
                   : xsd_check_items(ctx, node, &list->members[0], value, len);
    strspan key = {NULL, 0, NULL};
    if (keyed && ok) {
        key = (strspan){schema->key_buffer + key_start, schema->key_len - key_start, NULL};
    }
    /* written as one of each enumeration's values, the list has met them all */
    facet_levels levels = entry->levels;
    if (!keyed) {
        levels.enums = NULL;
        levels.enum_count = 0;
    }
    Py_ssize_t norm_len = 0;
    const Py_UCS4 *norm = dt_normalize_ws(schema, 2, value, len, &norm_len);
    if (!facet_check(ctx, node, &entry->facets, &levels, norm, norm_len, dt_list_count(norm, norm_len), &key, 0)) {
        ok = 0;
    }
    if (!ctx->want_key) {
        schema->key_len = key_start;
    }
    return ok ? 2 : -1;
}

/* A union is valid when one of its member types accepts the value, and the members before it rejecting the value is no
   violation. The accepting member's whitespace rule is the one the facets of a restriction of the union see. An item of
   a list has no whitespace to normalize, so it is passed as written. */
static int xsd_check_union(valctx *ctx, th_node *node, const xfacet_entry *choice, const xfacet_entry *entry,
                           const Py_UCS4 *value, Py_ssize_t len, int item) {
    th_schema *schema = ctx->schema;
    const Py_ssize_t error_count = ctx->error_count;
    const int collect_errors = ctx->collect_errors;
    const int want_key = ctx->want_key;
    /* the value's key is the one the accepting member gives it: the primitives' value spaces are disjoint; a value
       written as one of each enumeration's values is that value, as the same member accepts it */
    const int keyed = want_key || (entry->levels.enum_count > 0 && !xsd_texts_listed(&entry->levels, value, len));
    const Py_ssize_t key_start = schema->key_len;
    int ws = -1;
    ctx->collect_errors = 0;
    for (Py_ssize_t index = 0; index < choice->member_count && ws < 0; index++) {
        const Py_ssize_t mark = schema->identities.len;
        schema->key_len = key_start;
        ctx->want_key = keyed;
        ws = xsd_check_simple(ctx, node, choice->members[index].builtin, choice->members[index].type, value, len, item);
        if (ws < 0) {
            schema->identities.len = mark;
        }
    }
    ctx->want_key = want_key;
    ctx->collect_errors = collect_errors;
    ctx->error_count = error_count;
    if (ws < 0) {
        schema->key_len = key_start;
        char buffer[128];
        report(ctx, node, "datatype", "value '%s' is not valid for any member type of the union",
               name_utf8(value, len, buffer, sizeof(buffer)));
        return -1;
    }
    strspan key = {NULL, 0, NULL};
    if (keyed) {
        key = (strspan){schema->key_buffer + key_start, schema->key_len - key_start, NULL};
    }
    facet_levels levels = entry->levels;
    if (!keyed) {
        levels.enums = NULL;
        levels.enum_count = 0;
    }
    Py_ssize_t norm_len = len;
    const Py_UCS4 *norm = item ? value : dt_normalize_ws(schema, ws, value, len, &norm_len);
    const int passed = facet_check(ctx, node, &entry->facets, &levels, norm, norm_len, norm_len, &key, 0);
    if (!want_key) {
        schema->key_len = key_start;
    }
    return passed ? ws : -1;
}

/* A character past the last code point, so no text holds it, that parts a QName key's namespace from its local name. */
enum { XSD_QNAME_APART = 0x110000 };

/* The expanded name a QName or NOTATION value holds, its prefix resolved on the schema element ctx->qname_scope, else
   in the instance's scope. */
static qname xsd_value_qname(valctx *ctx, const Py_UCS4 *value, Py_ssize_t len) {
    th_schema *schema = ctx->schema;
    return ctx->qname_scope != NULL ? node_qname(schema->tree_ns, ctx->qname_scope, value, len)
                                    : node_qname_scoped(schema, value, len, 0);
}

/* Adds to the key buffer the key of a valid QName or NOTATION value: its expanded name (Datatypes 3.2.18 and 3.2.19),
   so q:a and p:a key alike when both prefixes name one namespace. Returns -1 when memory runs out. */
static int xsd_qname_key(valctx *ctx, int primitive, const Py_UCS4 *value, Py_ssize_t len) {
    th_schema *schema = ctx->schema;
    const qname name = xsd_value_qname(ctx, value, len);
    Py_UCS4 *at = dt_key_room(schema, 2 + name.uri_len + name.local_len);
    if (at == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;    /* GCOVR_EXCL_LINE */
    }
    *at++ = primitive == DT_QNAME ? 'Q' : 'N';
    at = dt_key_digits(at, name.uri, name.uri_len);
    *at++ = XSD_QNAME_APART;
    dt_key_digits(at, name.local, name.local_len);
    return 0;
}

/* Whether a QName or NOTATION value names something, reporting on `node` when it does not: a QName's prefix must be
   bound (Datatypes 3.2.18), and the value space of NOTATION is the notations the schema declares (3.2.19). Kept out of
   line so the check of every other type carries none of it. */
static TH_NOINLINE int xsd_qname_names(valctx *ctx, th_node *node, int primitive, const Py_UCS4 *value,
                                       Py_ssize_t len) {
    const qname name = xsd_value_qname(ctx, value, len);
    const char *problem = NULL;
    if (name.uri == NULL && name.local != value) {
        problem = "has a prefix bound to no namespace";
    } else if (primitive == DT_NOTATION && (!xsd_in_target(ctx->schema, &name) ||
                                            named_find(&ctx->schema->notations, name.local, name.local_len) == NULL)) {
        problem = "names no notation the schema declares";
    }
    if (problem == NULL) {
        return 1;
    }
    char buffer[128];
    report(ctx, node, "datatype", "value '%s' %s", name_utf8(value, len, buffer, sizeof(buffer)), problem);
    return 0;
}

/* Whether a key holds an expanded name, whose text does not tell it apart from another. */
static int xsd_key_expanded(const strspan *key) {
    for (Py_ssize_t index = 0; index < key->len; index++) {
        if (key->ptr[index] >= XSD_QNAME_APART) {
            return 1;
        }
    }
    return 0;
}

/* Check a value against a simple type (built-in id, or a named/inline simpleType node, or the simpleContent node of a
   complexType), reporting on `node`. `item` says the value is one item of a list, which holds no whitespace to
   normalize. Returns the whitespace rule the value was normalized with, or -1 when it is not valid. */
static int xsd_check_simple(valctx *ctx, th_node *node, int builtin_id, th_node *simpletype, const Py_UCS4 *value,
                            Py_ssize_t len, int item) {
    th_schema *schema = ctx->schema;
    if (SCHEMA_STACK_LOW(schema, SCHEMA_STACK_XSD_SIMPLE_TYPE)) {
        return -1;
    }
    facetset builtin;
    const facetset *facets;
    static const facet_levels no_levels = {NULL, NULL, 0, 0};
    const facet_levels *levels = &no_levels;
    if (simpletype != NULL) {
        const xfacet_entry *entry = xsd_facet_entry(schema, simpletype);
        if (entry->root != NULL) {
            return entry->root->variety == XSD_LIST ? xsd_check_list(ctx, node, entry->root, entry, value, len)
                                                    : xsd_check_union(ctx, node, entry->root, entry, value, len, item);
        }
        facets = &entry->facets;
        levels = &entry->levels;
    } else {
        facetset_init(&builtin, builtin_id);
        facets = &builtin;
    }
    Py_ssize_t norm_len = len;
    const Py_UCS4 *norm = item ? value : dt_normalize_ws(schema, facets->ws, value, len, &norm_len);
    if (!dt_check_lexical(facets->base_id, norm, norm_len)) {
        char buffer[128];
        report(ctx, node, "datatype", "value '%s' is not a valid %s", name_utf8(norm, norm_len, buffer, sizeof(buffer)),
               DT_NAMES[facets->base_id].name);
        return -1;
    }
    if (TH_UNLIKELY(facets->base_id == DT_QNAME || facets->base_id == DT_NOTATION) &&
        !xsd_qname_names(ctx, node, facets->base_id, norm, norm_len)) {
        return -1;
    }
    const Py_ssize_t units = dt_length_units(facets, norm, norm_len);
    int passed;
    if (ctx->want_key || levels->enum_count > 0) {
        /* the key is made only when asked for, or when an enumeration does not list the value as written; the text of
           a QName or NOTATION does not tell its expanded name, so an enumeration always compares its key */
        const int expanded = facets->base_id == DT_QNAME || facets->base_id == DT_NOTATION;
        const Py_ssize_t key_start = schema->key_len;
        strspan key = {NULL, 0, NULL};
        if (ctx->want_key || expanded) {
            const int made = expanded ? xsd_qname_key(ctx, facets->base_id, norm, norm_len)
                                      : dt_value_key(schema, facets->base_id, norm, norm_len);
            if (made < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM */
                return -1;  /* GCOVR_EXCL_LINE */
            }
            key = (strspan){schema->key_buffer + key_start, schema->key_len - key_start, NULL};
        }
        passed = facet_check(ctx, node, facets, levels, norm, norm_len, units, &key, !expanded);
        if (!ctx->want_key) {
            schema->key_len = key_start;
        }
    } else {
        passed = facet_check(ctx, node, facets, levels, norm, norm_len, units, NULL, 1);
    }
    if (!passed) {
        return -1;
    }
    if (facets->base_id == DT_ID || facets->base_id == DT_IDREF || facets->base_id == DT_IDREFS) {
        xsd_record_identity(schema, node, facets->base_id, norm, norm_len);
    }
    return facets->ws;
}

/* Whether a value of a list or union, valid against `simple`, has the key of the fixed value `decl` states: the keys of
   a list's items, or the one the member that accepts a union's value gives it. Keying checks each value again, which
   leaves no error, key or identity behind. */
static int xsd_fixed_key_matches(valctx *ctx, th_node *decl, th_node *simple, const Py_UCS4 *value, Py_ssize_t len,
                                 const Py_UCS4 *fixed, Py_ssize_t fixed_len) {
    th_schema *schema = ctx->schema;
    const int want_key = ctx->want_key, collect_errors = ctx->collect_errors;
    const Py_ssize_t error_count = ctx->error_count, start = schema->key_len, identities = schema->identities.len;
    ctx->want_key = 1;
    ctx->collect_errors = 0;
    xsd_check_simple(ctx, decl, 0, simple, value, len, 0);
    const Py_ssize_t middle = schema->key_len;
    ctx->qname_scope = decl;
    const int valid = xsd_check_simple(ctx, decl, 0, simple, fixed, fixed_len, 0) >= 0;
    ctx->qname_scope = NULL;
    const Py_UCS4 *keys = schema->key_buffer;
    const int equal = valid && schema->key_len - middle == middle - start &&
                      memcmp(keys + start, keys + middle, (size_t)(middle - start) * sizeof(*keys)) == 0;
    schema->key_len = start;
    schema->identities.len = identities;
    ctx->error_count = error_count;
    ctx->collect_errors = collect_errors;
    ctx->want_key = want_key;
    return equal;
}

/* Whether a value equals the fixed value the schema element `decl` states, in the value space of its type (Structures
   3.3.4 clause 5.2.2.2.2, 3.5.4). A QName or NOTATION compares its expanded name, the instance's prefix resolved in the
   instance's scope and the fixed value's on `decl`. */
static int xsd_matches_fixed(valctx *ctx, th_node *decl, int builtin, th_node *simple, int ws, const Py_UCS4 *value,
                             Py_ssize_t len, const Py_UCS4 *fixed, Py_ssize_t fixed_len) {
    if (value == fixed) {
        return 1;
    }
    th_schema *schema = ctx->schema;
    const xfacet_entry *entry = simple != NULL ? xsd_facet_entry(schema, simple) : NULL;
    if (entry != NULL && entry->root != NULL) {
        return xsd_fixed_key_matches(ctx, decl, simple, value, len, fixed, fixed_len);
    }
    value = dt_normalize_ws_arena(&schema->mem, ws, value, len, &len);
    fixed = dt_normalize_ws(schema, ws, fixed, fixed_len, &fixed_len);
    const int type = entry == NULL ? builtin : entry->facets.base_id;
    if (type == DT_QNAME || type == DT_NOTATION) {
        const qname got = node_qname_scoped(schema, value, len, 0);
        const qname want = node_qname(schema->tree_ns, decl, fixed, fixed_len);
        return u_eq_u(got.uri, got.uri_len, want.uri, want.uri_len) &&
               u_eq_u(got.local, got.local_len, want.local, want.local_len);
    }
    if (dt_is_decimal_family(type)) {
        const dt_decimal number = dt_decimal_of(value, len);
        dt_decimal expected;
        return dt_decimal_bound(fixed, fixed_len, &expected) && dt_decimal_compare(&number, &expected) == 0;
    }
    if (type == DT_BOOLEAN) {
        return dt_check_lexical(type, fixed, fixed_len) &&
               (value[0] == 't' || value[0] == '1') == (fixed[0] == 't' || fixed[0] == '1');
    }
    return u_eq_u(value, len, fixed, fixed_len);
}

/* ---- attributes ---- */

typedef struct {
    Py_ssize_t *slots;
    size_t capacity;
    /* Without slots, a bit per instance attribute local name (xsd_attr_bit), set once `checked` declarations have
       asked, so a long list of declarations passes over the ones whose name no attribute can have. */
    uint64_t names;
    int checked;
} xattr_index;

/* The bit of a 64-bit filter a name with this hash sets. */
static inline uint64_t xsd_attr_bit(uint64_t hash) {
    return UINT64_C(1) << (hash >> 58);
}

static uint64_t xsd_attr_hash_bytes(const char *bytes, Py_ssize_t len) {
    uint64_t hash = UINT64_C(1469598103934665603);
    for (Py_ssize_t byte = 0; byte < len; byte++) {
        hash ^= (unsigned char)bytes[byte];
        hash *= UINT64_C(1099511628211);
    }
    return hash;
}

/* An instance attribute name split at its prefix. A prefix with no declaration in scope leaves the whole name as the
   local name in no namespace, which is how an HTML-parsed tree keeps it. */
typedef struct {
    const char *local;
    Py_ssize_t local_len;
    const Py_UCS4 *uri;
    Py_ssize_t uri_len;
} xattr_name;

static xattr_name xsd_attr_name(th_schema *schema, const char *name, Py_ssize_t len) {
    xattr_name out = {name, len, NULL, 0};
    for (Py_ssize_t at = 0; at < len; at++) {
        if (name[at] != ':') {
            continue;
        }
        if (at == 3 && memcmp(name, "xml", 3) == 0) {
            out.local = name + at + 1;
            out.local_len = len - at - 1;
            out.uri = xml_namespace_uri();
            out.uri_len = sizeof("http://www.w3.org/XML/1998/namespace") - 1;
            return out;
        }
        const Py_ssize_t index = ns_find_bytes(&schema->ns, name, at);
        if (index >= 0 && schema->ns.bindings[index].bound) {
            out.local = name + at + 1;
            out.local_len = len - at - 1;
            out.uri = schema->ns.bindings[index].uri;
            out.uri_len = schema->ns.bindings[index].uri_len;
        }
        return out;
    }
    return out;
}

static int xsd_bytes_is(const char *bytes, Py_ssize_t len, const char *literal) {
    const size_t literal_len = strlen(literal);
    return (size_t)len == literal_len && memcmp(bytes, literal, literal_len) == 0;
}

/* xsi:type, xsi:nil, xsi:schemaLocation and xsi:noNamespaceSchemaLocation are not checked against attribute uses or
   wildcards (XSD 1.1 §3.4.4.2). Other attributes in the XSI namespace are. */
static int xsd_attr_exempt(const xattr_name *name) {
    if (name->uri == NULL || !u_eq_ascii(name->uri, name->uri_len, XSI_NS)) {
        return 0;
    }
    return xsd_bytes_is(name->local, name->local_len, "type") || xsd_bytes_is(name->local, name->local_len, "nil") ||
           xsd_bytes_is(name->local, name->local_len, "schemaLocation") ||
           xsd_bytes_is(name->local, name->local_len, "noNamespaceSchemaLocation");
}

/* The namespace a declared attribute's name is in: the target namespace for a global declaration or a qualified local
   one, and none for an unqualified local one. */
static const Py_UCS4 *xsd_attr_decl_uri(th_schema *schema, th_node *decl, Py_ssize_t *len) {
    Py_ssize_t form_len = 0;
    const Py_UCS4 *form = xsd_attr(schema->tree, decl, "form", &form_len);
    const int qualified = form != NULL ? xsd_form_qualified(form, form_len) == 1 : schema->attribute_qualified;
    if (is_schema_el(schema, decl->parent, XSD_NS, "schema") || qualified) {
        *len = schema->target_ns_len;
        return schema->target_ns;
    }
    *len = 0;
    return NULL;
}

/* Whether an instance attribute is the declared attribute (local, uri) it is matched against. */
static int xsd_attr_is_decl(th_schema *schema, th_tree *tree, const th_node_attr *attr, const Py_UCS4 *local,
                            Py_ssize_t local_len, const Py_UCS4 *uri, Py_ssize_t uri_len) {
    Py_ssize_t name_len = 0;
    const char *bytes = th_attr_name(tree, attr->name_atom, &name_len);
    const xattr_name name = xsd_attr_name(schema, bytes, name_len);
    return u_eq_utf8(local, local_len, name.local, name.local_len) && u_eq_u(name.uri, name.uri_len, uri, uri_len);
}

static int xsd_index_attrs(valctx *ctx, th_node *instance, xattr_index *index) {
    if (instance->attr_count < 32) {
        return 0;
    }
    size_t capacity, bytes;
    /* GCOVR_EXCL_BR_START: allocation size overflow */
    if (!th_grow_cap((size_t)instance->attr_count * 2, 0, 64, sizeof(*index->slots), &capacity, &bytes)) {
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation failure */
        return -1;        /* GCOVR_EXCL_LINE: allocation failure */
    }
    /* GCOVR_EXCL_BR_STOP */
    index->slots = arena_alloc(&ctx->schema->mem, bytes);
    if (index->slots == NULL) { /* GCOVR_EXCL_BR_LINE: arena allocation failure */
        PyErr_NoMemory();       /* GCOVR_EXCL_LINE: allocation failure */
        return -1;              /* GCOVR_EXCL_LINE: allocation failure */
    }
    index->capacity = capacity;
    memset(index->slots, 0, bytes);
    for (Py_ssize_t position = 0; position < instance->attr_count; position++) {
        Py_ssize_t length;
        const char *name = th_attr_name(ctx->tree, instance->attrs[position].name_atom, &length);
        const xattr_name qualified = xsd_attr_name(ctx->schema, name, length);
        size_t slot = (size_t)xsd_attr_hash_bytes(qualified.local, qualified.local_len) & (index->capacity - 1);
        while (index->slots[slot] != 0) {
            slot = (slot + 1) & (index->capacity - 1);
        }
        index->slots[slot] = position + 1;
    }
    return 0;
}

/* The simple type of an attribute declaration: the simpleType it names or holds, else the built-in in *base_id, which
   is xs:string for a declaration without a type, as xs:anySimpleType reads. */
static th_node *xsd_attr_type(th_schema *schema, th_node *decl, int *base_id) {
    Py_ssize_t type_len = 0;
    *base_id = DT_STRING;
    if (xsd_attr(schema->tree, decl, "type", &type_len) == NULL) {
        return xsd_child(schema, decl, XSD_SIMPLE_TYPE);
    }
    const qname written = schema_node_entry(schema, decl)->type;
    if (xsd_names_builtin(schema, &written)) {
        *base_id = xsd_builtin_id(written.local, written.local_len);
        return NULL;
    }
    return xsd_xnode(schema, schema_node_qname(schema, decl))->simple_type;
}

/* `effective` is the attribute's declaration, and `fixed_at` the node whose fixed value the value must equal, or NULL.
 */
static void xsd_validate_attr_value(valctx *ctx, th_node *instance, th_node *effective, th_node *fixed_at,
                                    const th_node_attr *present, const char *name_bytes) {
    th_schema *schema = ctx->schema;
    const Py_UCS4 *value = present->value;
    if (value == NULL) {    /* GCOVR_EXCL_BR_LINE: an XML attribute always has a value */
        value = EMPTY_UCS4; /* GCOVR_EXCL_LINE */
    } /* GCOVR_EXCL_LINE: llvm miscredits the closing brace of the unexecuted guard */
    Py_ssize_t value_len = present->value_len;
    int base_id = DT_STRING;
    th_node *named = xsd_attr_type(schema, effective, &base_id);
    const int ws = xsd_check_simple(ctx, instance, base_id, named, value, value_len, 0);
    if (fixed_at == NULL || ws < 0) {
        return;
    }
    Py_ssize_t fixed_len = 0;
    const Py_UCS4 *fixed = xsd_attr(schema->tree, fixed_at, "fixed", &fixed_len);
    if (!xsd_matches_fixed(ctx, fixed_at, base_id, named, ws, value, value_len, fixed, fixed_len)) {
        report(ctx, instance, "structure", "attribute '%s' must equal its fixed value", name_bytes);
    }
}

/* Validate one declared attribute against the instance, honoring use/fixed/default. */
static XSD_FORCEINLINE void xsd_validate_attr_decl(valctx *ctx, th_node *instance, const xnode *use,
                                                   xattr_index *attrs) {
    th_schema *schema = ctx->schema;
    th_tree *inst = ctx->tree;
    const Py_UCS4 *name = use->want.local;
    Py_ssize_t name_len = use->want.local_len;
    if (name == NULL) {
        return;
    }
    if (attrs->slots == NULL && ++attrs->checked >= 8) {
        if (attrs->checked == 8) {
            for (Py_ssize_t index = 0; index < instance->attr_count; index++) {
                Py_ssize_t length = 0;
                const char *bytes = th_attr_name(inst, instance->attrs[index].name_atom, &length);
                const xattr_name qualified = xsd_attr_name(schema, bytes, length);
                attrs->names |= xsd_attr_bit(xsd_attr_hash_bytes(qualified.local, qualified.local_len));
            }
        }
        if (!(attrs->names & xsd_attr_bit(use->hash)) && use->use != XSD_USE_REQUIRED) {
            return;
        }
    }
    const th_node_attr *present = NULL;
    if (attrs->slots != NULL) {
        size_t slot = (size_t)use->hash & (attrs->capacity - 1);
        while (attrs->slots[slot] != 0) {
            const th_node_attr *candidate = &instance->attrs[attrs->slots[slot] - 1];
            if (xsd_attr_is_decl(schema, inst, candidate, name, name_len, use->want.uri, use->want.uri_len)) {
                present = candidate;
                break;
            }
            slot = (slot + 1) & (attrs->capacity - 1);
        }
    }
    for (Py_ssize_t index = 0; attrs->slots == NULL && index < instance->attr_count; index++) {
        if (xsd_attr_is_decl(schema, inst, &instance->attrs[index], name, name_len, use->want.uri, use->want.uri_len)) {
            present = &instance->attrs[index];
            break;
        }
    }
    if (present == NULL && use->use != XSD_USE_REQUIRED) {
        return;
    }
    char namebuf[256];
    const char *name_bytes = name_utf8(name, name_len, namebuf, sizeof(namebuf));
    if (present == NULL) {
        report(ctx, instance, "structure", "required attribute '%s' is missing", name_bytes);
        return;
    }
    if (use->use == XSD_USE_PROHIBITED) {
        report(ctx, instance, "structure", "attribute '%s' is prohibited", name_bytes);
        return;
    }
    xsd_validate_attr_value(ctx, instance, use->want.decl, use->fixed, present, name_bytes);
}

/* Resolve every xs:element and xs:attribute once xsd_compile has checked their refs, for validation to read on each
   instance node instead of looking the ref, name, use and form attributes up again. */
static void xsd_resolve_decls(th_schema *schema) {
    th_tree *tree = schema->tree;
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        xnode *own = &schema->xnodes[index];
        th_node *decl = schema->sqnames[index].node;
        if (own->kind == XSD_ELEMENT) {
            xsd_element_resolve(schema, decl, &own->want);
            continue;
        }
        if (own->kind != XSD_ATTRIBUTE) {
            continue;
        }
        th_node *effective = decl;
        const qname *ref = &schema_node_refs(schema, decl)->ref;
        if (ref->local != NULL) {
            /* xsd_compile has already rejected an attribute ref that resolves to nothing */
            effective = named_find(&schema->attributes, ref->local, ref->local_len);
        }
        own->want = (edecl){.decl = effective};
        /* Structures 3.5.4 cvc-au: an item matches "the attribute use's {value constraint} value", which a reference
           writes itself or takes from its declaration (3.2.2) */
        own->fixed = (own->value_constraint & XSD_VALUE_FIXED) != 0 ? decl
                     : effective != decl && (xsd_xnode(schema, schema_node_qname(schema, effective))->value_constraint &
                                             XSD_VALUE_FIXED) != 0
                         ? effective
                         : NULL;
        own->want.local = xsd_attr(tree, effective, "name", &own->want.local_len);
        if (own->want.local != NULL) {
            own->want.uri = xsd_attr_decl_uri(schema, effective, &own->want.uri_len);
            own->hash = named_hash(own->want.local, own->want.local_len);
        }
        Py_ssize_t use_len = 0;
        const Py_UCS4 *written = xsd_attr(tree, decl, "use", &use_len);
        own->use = written == NULL                              ? XSD_USE_OPTIONAL
                   : u_eq_ascii(written, use_len, "required")   ? XSD_USE_REQUIRED
                   : u_eq_ascii(written, use_len, "prohibited") ? XSD_USE_PROHIBITED
                                                                : XSD_USE_OPTIONAL;
    }
    schema->decls_resolved = 1;
}

/* Collect and validate the declared attributes of a complexType (own, attributeGroup
   refs, and the extension base), then flag any undeclared instance attribute. */
static void xsd_validate_attrs(valctx *ctx, th_node *instance, th_node *scope, edecl_vec *declared, int any_attributes);

/* The content child a complexType derives through: XSD allows one, and with several every walk takes the same one, so
   the base chain xsd_check_chains bounds is the chain validation recurses along. */
static th_node *xsd_type_content(const th_schema *schema, th_node *ctype) {
    th_node *content = first_schema_child(schema, ctype, XSD_NS, "complexContent");
    return content != NULL ? content : first_schema_child(schema, ctype, XSD_NS, "simpleContent");
}

typedef struct {
    const xchild_entry *children;
    th_node *content;
    size_t next;
} xattr_frame;

static xattr_frame xsd_attr_frame(th_schema *schema, th_node *scope) {
    const xchild_entry *children = xsd_child_entry(schema, scope);
    th_node *content = NULL;
    if (is_schema_el(schema, scope, XSD_NS, "complexType")) {
        content = children->first[XSD_COMPLEX_CONTENT] != NULL ? children->first[XSD_COMPLEX_CONTENT]
                                                               : children->first[XSD_SIMPLE_CONTENT];
    }
    return (xattr_frame){children, content, 0};
}

static void xsd_collect_attrs(valctx *ctx, th_node *instance, th_node *scope, edecl_vec *declared, xattr_index *attrs,
                              edecl_vec *wilds) {
    th_schema *schema = ctx->schema;
    xattr_frame frames[8], *stack = frames;
    Py_ssize_t depth = 1, capacity = 8;
    stack[0] = xsd_attr_frame(schema, scope);
    while (depth > 0) {
        xattr_frame *frame = &stack[depth - 1];
        const xchild_entry *children = frame->children;
        size_t index = frame->next;
        /* A nested scope may have filled the list since this one last reserved, so each resume reserves again. */
        /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
        if (edecl_reserve(schema, declared, declared->count + (Py_ssize_t)(children->attr_count - index)) < 0) {
            break; /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
        th_node *nested[2];
        size_t count = 0;
        while (count == 0 && index < children->attr_count) {
            const xchild *entry = &children->attrs[index++];
            th_node *child = entry->node;
            const int kind = entry->kind;
            if (kind == XSD_ATTRIBUTE) {
                const xnode *use = entry->own;
                xsd_validate_attr_decl(ctx, instance, use, attrs);
                if (use->want.local != NULL) {
                    edecl_push(schema, declared, &use->want);
                }
            } else if (kind == XSD_ATTRIBUTE_GROUP) {
                /* xsd_require_attr_group_ref gave every attribute group a type or group holds a ref, which resolves */
                nested[count++] = entry->own->reference;
            } else if (kind == XSD_ANY_ATTRIBUTE) {
                edecl item = {NULL, 0, NULL, 0, child};
                edecl_push_wild(schema, wilds, &item);
            } else if (child == frame->content) {
                th_node *derivation = xsd_child(schema, child, XSD_EXTENSION);
                if (derivation == NULL) {
                    derivation = xsd_child(schema, child, XSD_RESTRICTION);
                }
                /* xsd_require_derivation gave the content of a type validation reaches a derivation. Push it first so
                   its base contributes attributes before it does. */
                nested[count++] = derivation;
                th_node *base_type = xsd_xnode(schema, schema_node_qname(schema, derivation))->reference;
                if (base_type != NULL) {
                    nested[count++] = base_type;
                }
            }
        }
        frame->next = index;
        if (count == 0) {
            depth--;
        }
        for (size_t next = 0; next < count; next++) {
            xattr_frame *grown = walk_reserve(stack, frames, depth, &capacity, sizeof(*stack));
            if (grown == NULL) {             /* GCOVR_EXCL_BR_LINE: allocation failure */
                walk_release(stack, frames); /* GCOVR_EXCL_LINE */
                ctx->failed = 1;             /* GCOVR_EXCL_LINE */
                return;                      /* GCOVR_EXCL_LINE */
            }
            stack = grown;
            stack[depth++] = xsd_attr_frame(schema, nested[next]);
        }
    }
    walk_release(stack, frames);
}

/* An attribute an xs:anyAttribute, processed as `mode`, admits without a declaration. A global attribute declaration is
   in the target namespace, so an attribute finds one only when its prefix binds that namespace (an unprefixed one,
   none). */
static void xsd_validate_wild_attr(valctx *ctx, th_node *instance, int mode, const th_node_attr *present,
                                   const char *name, const xattr_name *qualified) {
    th_schema *schema = ctx->schema;
    if (mode == WILD_SKIP) {
        return;
    }
    th_node *decl = NULL;
    if (u_eq_u(qualified->uri, qualified->uri_len, schema->target_ns, schema->target_ns_len)) {
        Py_UCS4 *scratch = arena_alloc(&schema->mem, (size_t)(qualified->local_len + 1) * sizeof(Py_UCS4));
        if (scratch == NULL) { /* GCOVR_EXCL_BR_LINE: arena allocation failure */
            ctx->failed = 1;   /* GCOVR_EXCL_LINE */
            PyErr_NoMemory();  /* GCOVR_EXCL_LINE */
            return;            /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t len = utf8_to_ucs4(qualified->local, qualified->local_len, scratch);
        decl = named_find(&schema->attributes, scratch, len);
    }
    if (decl != NULL) {
        xsd_validate_attr_value(ctx, instance, decl, xsd_xnode(schema, schema_node_qname(schema, decl))->fixed, present,
                                name);
    } else if (mode == WILD_STRICT) {
        report(ctx, instance, "structure", "attribute '%s' is not declared", name);
    }
}

/* The first wildcard whose namespace constraint admits an attribute in `uri`, in the order the walk collected them. */
static th_node *xsd_admitting_wild(const th_schema *schema, const edecl_vec *wilds, const Py_UCS4 *uri,
                                   Py_ssize_t uri_len) {
    for (Py_ssize_t index = 0; index < wilds->count; index++) {
        th_node *wild = wilds->items[index].decl;
        if (xsd_wild_admits(schema, wild, uri, uri_len)) {
            return wild;
        }
    }
    return NULL;
}

/* any_attributes admits an attribute nothing declares, validating it against a global declaration of its name when
   there is one, as xs:anyType's lax attribute wildcard does. */
static void xsd_validate_attrs(valctx *ctx, th_node *instance, th_node *scope, edecl_vec *declared,
                               int any_attributes) {
    th_tree *inst = ctx->tree;
    xattr_index attrs = {0};
    if (xsd_index_attrs(ctx, instance, &attrs) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        ctx->failed = 1;                              /* GCOVR_EXCL_LINE: allocation failure */
        return;                                       /* GCOVR_EXCL_LINE: allocation failure */
    }
    edecl_vec wilds = {ctx->schema->wild_items, 0, ctx->schema->wild_cap};
    xsd_collect_attrs(ctx, instance, scope, declared, &attrs, &wilds);
    named_vec names = {0};
    if (declared->count >= 32 && instance->attr_count >= 32) {
        names = ctx->schema->attr_names; /* the buffers of the element indexed before this one */
        names.len = 0;
        for (Py_ssize_t index = 0; index < declared->count; index++) {
            edecl *item = &declared->items[index];
            /* GCOVR_EXCL_BR_START: arena allocation failure */
            if (named_push(ctx->schema, &names, item->local, item->local_len, item->decl) < 0) {
                ctx->failed = 1;  /* GCOVR_EXCL_LINE: arena allocation failure */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE: arena allocation failure */
                return;           /* GCOVR_EXCL_LINE: arena allocation failure */
            }
            /* GCOVR_EXCL_BR_STOP */
            names.items[index].qualified = item->uri_len != 0;
        }
        if (named_index(ctx->schema, &names) < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure */
            ctx->failed = 1;                        /* GCOVR_EXCL_LINE */
            PyErr_NoMemory();                       /* GCOVR_EXCL_LINE */
            return;                                 /* GCOVR_EXCL_LINE */
        }
        ctx->schema->attr_names = names;
    }
    for (Py_ssize_t index = 0; index < instance->attr_count; index++) {
        Py_ssize_t alen = 0;
        const char *abytes = th_attr_name(inst, instance->attrs[index].name_atom, &alen);
        if (is_xmlns_decl(abytes, alen)) {
            continue;
        }
        const xattr_name qualified = xsd_attr_name(ctx->schema, abytes, alen);
        if (xsd_attr_exempt(&qualified)) {
            continue;
        }
        int known = 0;
        if (names.slots != NULL) {
            uint64_t hash = UINT64_C(1469598103934665603);
            for (Py_ssize_t byte = 0; byte < qualified.local_len; byte++) {
                hash ^= (unsigned char)qualified.local[byte];
                hash *= UINT64_C(1099511628211);
            }
            size_t slot = (size_t)hash & (names.slot_cap - 1);
            while (names.slots[slot] != NULL) {
                named_node *item = names.slots[slot];
                Py_ssize_t decl_uri_len = 0;
                const Py_UCS4 *decl_uri = xsd_attr_decl_uri(ctx->schema, item->node, &decl_uri_len);
                if (u_eq_utf8(item->name, item->len, qualified.local, qualified.local_len) &&
                    u_eq_u(qualified.uri, qualified.uri_len, decl_uri, decl_uri_len)) {
                    known = 1;
                    break;
                }
                slot = (slot + 1) & (names.slot_cap - 1);
            }
        }
        for (Py_ssize_t decl = 0; names.slots == NULL && decl < declared->count; decl++) {
            const edecl *item = &declared->items[decl];
            if (u_eq_utf8(item->local, item->local_len, qualified.local, qualified.local_len) &&
                u_eq_u(qualified.uri, qualified.uri_len, item->uri, item->uri_len)) {
                known = 1;
                break;
            }
        }
        if (!known) {
            th_node *wild = xsd_admitting_wild(ctx->schema, &wilds, qualified.uri, qualified.uri_len);
            if (wild != NULL) {
                xsd_validate_wild_attr(ctx, instance, xsd_process_contents(ctx->schema, wild), &instance->attrs[index],
                                       abytes, &qualified);
            } else if (any_attributes) {
                xsd_validate_wild_attr(ctx, instance, WILD_LAX, &instance->attrs[index], abytes, &qualified);
            } else {
                report(ctx, instance, "structure", "attribute '%s' is not declared", abytes);
            }
        }
    }
}

/* ---- type derivation and substitution groups ---- */

/* Validation follows these refs by C recursion (xsd_collect_edecls, xsd_match_once, xsd_effective_model,
   xsd_collect_attrs). Well above any real schema (xmlschema already fails below 200 hops) and far below the smallest
   supported thread stack. */
#define TH_XSD_MAX_REF_DEPTH TH_DEPTH_LIMIT(100)

/* The derivation methods block and final attributes name, as bits. */
enum {
    XSD_DERIVE_EXTENSION = 1,
    XSD_DERIVE_RESTRICTION = 2,
    XSD_DERIVE_SUBSTITUTION = 4,
    XSD_DERIVE_LIST = 8,
    XSD_DERIVE_UNION = 16
};

static const char *const XSD_DERIVATIONS[] = {"extension", "restriction", "substitution", "list", "union"};

/* schema->types holds each built-in datatype at its datatype id, xs:anyType after them, then every complexType and
   simpleType of the schema. */
#define XSD_ANY_TYPE DT_UNKNOWN

typedef struct xtype {
    th_node *node; /* the complexType or simpleType, NULL for a built-in type */
    int base;      /* the type it derives from, -1 for xs:anyType */
    /* its span in a preorder walk of the derivation tree, which holds the span of every type derived from it */
    int enter, leave;
    unsigned char method; /* how it derives from base: XSD_DERIVE_EXTENSION or XSD_DERIVE_RESTRICTION */
    unsigned char block, final, abstract, complex;
} xtype;

/* The base of each built-in datatype (XSD 1.0 part 2 §3). Each one derives by restriction. */
static const unsigned char XSD_BUILTIN_BASES[DT_UNKNOWN] = {
    [DT_STRING] = DT_ANY_SIMPLE_TYPE,
    [DT_NORMALIZED_STRING] = DT_STRING,
    [DT_TOKEN] = DT_NORMALIZED_STRING,
    [DT_BOOLEAN] = DT_ANY_SIMPLE_TYPE,
    [DT_DECIMAL] = DT_ANY_SIMPLE_TYPE,
    [DT_INTEGER] = DT_DECIMAL,
    [DT_LONG] = DT_INTEGER,
    [DT_INT] = DT_LONG,
    [DT_SHORT] = DT_INT,
    [DT_BYTE] = DT_SHORT,
    [DT_NON_NEGATIVE_INTEGER] = DT_INTEGER,
    [DT_POSITIVE_INTEGER] = DT_NON_NEGATIVE_INTEGER,
    [DT_NON_POSITIVE_INTEGER] = DT_INTEGER,
    [DT_NEGATIVE_INTEGER] = DT_NON_POSITIVE_INTEGER,
    [DT_UNSIGNED_LONG] = DT_NON_NEGATIVE_INTEGER,
    [DT_UNSIGNED_INT] = DT_UNSIGNED_LONG,
    [DT_UNSIGNED_SHORT] = DT_UNSIGNED_INT,
    [DT_UNSIGNED_BYTE] = DT_UNSIGNED_SHORT,
    [DT_FLOAT] = DT_ANY_SIMPLE_TYPE,
    [DT_DOUBLE] = DT_ANY_SIMPLE_TYPE,
    [DT_DATE] = DT_ANY_SIMPLE_TYPE,
    [DT_DATE_TIME] = DT_ANY_SIMPLE_TYPE,
    [DT_TIME] = DT_ANY_SIMPLE_TYPE,
    [DT_DURATION] = DT_ANY_SIMPLE_TYPE,
    [DT_ANY_URI] = DT_ANY_SIMPLE_TYPE,
    [DT_QNAME] = DT_ANY_SIMPLE_TYPE,
    [DT_NCNAME] = DT_NAME,
    [DT_NAME] = DT_TOKEN,
    [DT_NMTOKEN] = DT_TOKEN,
    [DT_LANGUAGE] = DT_TOKEN,
    [DT_HEX_BINARY] = DT_ANY_SIMPLE_TYPE,
    [DT_BASE64_BINARY] = DT_ANY_SIMPLE_TYPE,
    [DT_ANY_SIMPLE_TYPE] = XSD_ANY_TYPE,
    [DT_ID] = DT_NCNAME,
    [DT_IDREF] = DT_NCNAME,
    [DT_ENTITY] = DT_NCNAME,
    [DT_NOTATION] = DT_ANY_SIMPLE_TYPE,
    [DT_G_YEAR] = DT_ANY_SIMPLE_TYPE,
    [DT_G_YEAR_MONTH] = DT_ANY_SIMPLE_TYPE,
    [DT_G_MONTH] = DT_ANY_SIMPLE_TYPE,
    [DT_G_MONTH_DAY] = DT_ANY_SIMPLE_TYPE,
    [DT_G_DAY] = DT_ANY_SIMPLE_TYPE,
    [DT_NMTOKENS] = DT_ANY_SIMPLE_TYPE,
    [DT_IDREFS] = DT_ANY_SIMPLE_TYPE,
    [DT_ENTITIES] = DT_ANY_SIMPLE_TYPE,
};

/* The methods a block or final attribute names, or else the schema's default for it, limited to `allowed`. */
static unsigned char xsd_derivation_set(th_schema *schema, th_node *node, const char *name, const char *fallback,
                                        unsigned allowed) {
    th_tree *tree = schema->tree;
    Py_ssize_t len = 0;
    const Py_UCS4 *value = xsd_attr(tree, node, name, &len);
    if (value == NULL) {
        value = xsd_attr(tree, schema->root, fallback, &len);
    }
    unsigned set = 0;
    for (Py_ssize_t at = 0; value != NULL && at < len; at++) {
        if (is_xml_space(value[at])) {
            continue;
        }
        const Py_ssize_t end = xsd_name_end(value, len, at);
        if (u_eq_ascii(value + at, end - at, "#all")) {
            set |= allowed;
        }
        for (size_t index = 0; index < sizeof(XSD_DERIVATIONS) / sizeof(XSD_DERIVATIONS[0]); index++) {
            if (u_eq_ascii(value + at, end - at, XSD_DERIVATIONS[index])) {
                set |= 1U << index;
            }
        }
        at = end;
    }
    return (unsigned char)(set & allowed);
}

/* Whether a boolean attribute is present and true. */
static unsigned char xsd_attr_true(th_tree *tree, th_node *node, const char *name) {
    Py_ssize_t len = 0;
    const Py_UCS4 *value = xsd_attr(tree, node, name, &len);
    if (value == NULL) {
        return 0;
    }
    dt_trim_bound(&value, &len);
    return u_eq_ascii(value, len, "true") || u_eq_ascii(value, len, "1");
}

/* The type a resolved QName names among the built-in types and the complex and simple types of the schema; -1 for
   none. */
static int xsd_type_id(th_schema *schema, const qname *name) {
    if (xsd_names_builtin(schema, name)) {
        const int builtin = dt_lookup(name->local, name->local_len);
        if (builtin != DT_UNKNOWN) {
            return builtin;
        }
        return u_eq_ascii(name->local, name->local_len, "anyType") ? XSD_ANY_TYPE : -1;
    }
    th_node *node = named_find(&schema->complex_types, name->local, name->local_len);
    if (node == NULL) {
        node = named_find(&schema->simple_types, name->local, name->local_len);
    }
    return node != NULL ? xsd_xnode(schema, schema_node_qname(schema, node))->type : -1;
}

/* The type a complexType or simpleType derives from, and in *method how. A complexType with neither complexContent nor
   simpleContent restricts xs:anyType; a list or union, xs:anySimpleType. */
static int xsd_type_base(th_schema *schema, th_node *node, int complex, unsigned char *method) {
    *method = XSD_DERIVE_RESTRICTION;
    if (!complex) {
        const xfacet_entry *entry = xsd_facet_entry(schema, node);
        th_node *named = entry->base_node != NULL ? entry->base_node : entry->inner_node;
        if (named != NULL) {
            return xsd_xnode(schema, schema_node_qname(schema, named))->type;
        }
        return entry->base_id >= 0 ? entry->base_id : DT_ANY_SIMPLE_TYPE;
    }
    th_node *simple_content = xsd_child(schema, node, XSD_SIMPLE_CONTENT);
    th_node *content = xsd_child(schema, node, XSD_COMPLEX_CONTENT);
    if (content == NULL) {
        content = simple_content;
    }
    th_node *derivation = content != NULL ? xsd_child(schema, content, XSD_EXTENSION) : NULL;
    if (derivation != NULL) {
        *method = XSD_DERIVE_EXTENSION;
    } else if (content != NULL) {
        derivation = xsd_child(schema, content, XSD_RESTRICTION);
    }
    Py_ssize_t len = 0;
    if (derivation == NULL || xsd_attr(schema->tree, derivation, "base", &len) == NULL) {
        return XSD_ANY_TYPE;
    }
    /* xsd_require_base made sure the base resolves */
    return xsd_type_id(schema, &schema_node_entry(schema, derivation)->base);
}

/* Whether `base` is `type` or a type `type` derives from. */
static int xsd_type_within(const th_schema *schema, int type, int base) {
    const xtype *inner = &schema->types[type], *outer = &schema->types[base];
    return outer->enter <= inner->enter && inner->leave <= outer->leave;
}

static int xsd_derives(th_schema *schema, int derived, int base, unsigned blocked, int passing);

/* XSD 1.0 §3.14.6 clause 2.2.4: a simple type also derives from a union that has a member type it derives from. A
   restriction of a union is a union too (§3.14.2: its {variety} is its base's), with the same member types. */
static int xsd_derives_member(th_schema *schema, int derived, int base, unsigned blocked, int passing) {
    const xtype *target = &schema->types[base];
    if (target->node == NULL || target->complex || (blocked & XSD_DERIVE_RESTRICTION) != 0) {
        return 0;
    }
    const xfacet_entry *root = xsd_facet_entry(schema, target->node)->root;
    if (root == NULL || root->variety != XSD_UNION) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < root->member_count; index++) {
        const xsd_member *member = &root->members[index];
        const int type =
            member->type != NULL ? xsd_xnode(schema, schema_node_qname(schema, member->type))->type : member->builtin;
        if (xsd_derives(schema, derived, type, blocked, passing)) {
            return 1;
        }
    }
    return 0;
}

/* Whether type `derived` is validly derived from type `base` when the methods in `blocked` may not be used (XSD 1.0
   §3.4.6, §3.14.6). With `passing`, each type the derivation passes through also blocks the methods its own block
   attribute names, as substitution group membership requires (§3.3.6). A complex type's chain is walked, since each
   step may extend or restrict; xsd_check_chains holds it to TH_XSD_MAX_REF_DEPTH steps. Below a simple type every
   step restricts and blocks nothing, so the derivation spans answer without a walk, however long a chain of simple
   types is. */
static int xsd_derives(th_schema *schema, int derived, int base, unsigned blocked, int passing) {
    unsigned methods = 0, passed = 0;
    for (int at = derived; at != base;) {
        TH_WORK_STEP();
        const xtype *type = &schema->types[at];
        if (!type->complex) {
            if (!xsd_type_within(schema, at, base)) {
                /* a complex type with simple content reaches the union through its simple base (§3.4.6 clause 2.3.2.2)
                 */
                return (methods & (blocked | (passing ? passed : 0))) == 0 &&
                       xsd_derives_member(schema, at, base, blocked, passing);
            }
            methods |= XSD_DERIVE_RESTRICTION;
            break;
        }
        if (type->base < 0) {
            return 0;
        }
        methods |= type->method;
        if (type->base != base) {
            passed |= schema->types[type->base].block;
        }
        at = type->base;
    }
    return (methods & (blocked | (passing ? passed : 0))) == 0;
}

/* The name of a type for an error message. */
static const char *xsd_type_name(th_schema *schema, int type, char *buffer, size_t size) {
    Py_ssize_t len = 0;
    const Py_UCS4 *name = xsd_attr(schema->tree, schema->types[type].node, "name", &len);
    return name != NULL ? name_utf8(name, len, buffer, size) : "(anonymous)";
}

/* XSD 1.0 forbids deriving a type by a method its base's final attribute names (cos-ct-extends.1.1,
   derivation-ok-restriction.1, st-props-correct.3), and naming a type as a list's item type or a union's member when
   its final names list or union (cos-st-restricts). */
static int xsd_check_finals(th_schema *schema, int count) {
    char buffer[256];
    for (int index = XSD_ANY_TYPE + 1; index < count; index++) {
        const xtype *type = &schema->types[index];
        if ((schema->types[type->base].final & type->method) != 0) {
            PyErr_Format(PyExc_ValueError, "the final attribute of type '%s' forbids deriving a type from it by %s",
                         xsd_type_name(schema, type->base, buffer, sizeof(buffer)),
                         type->method == XSD_DERIVE_EXTENSION ? "extension" : "restriction");
            return -1;
        }
        const xfacet_entry *entry = type->complex ? NULL : xsd_facet_entry(schema, type->node);
        if (entry == NULL || entry->variety == XSD_ATOMIC) {
            continue;
        }
        const unsigned method = entry->variety == XSD_LIST ? XSD_DERIVE_LIST : XSD_DERIVE_UNION;
        for (Py_ssize_t at = 0; at < entry->member_count; at++) {
            th_node *member = entry->members[at].type;
            const int id = member != NULL ? xsd_xnode(schema, schema_node_qname(schema, member))->type : -1;
            if (id >= 0 && (schema->types[id].final & method) != 0) {
                PyErr_Format(PyExc_ValueError, "the final attribute of type '%s' forbids using it in an xs:%s",
                             xsd_type_name(schema, id, buffer, sizeof(buffer)),
                             method == XSD_DERIVE_LIST ? "list" : "union");
                return -1;
            }
        }
    }
    return 0;
}

/* Numbers each type by a preorder walk of the derivation tree, so a derivation between simple types is a comparison of
   spans. XSD 1.0 §3.14.6 st-props-correct.2 forbids a circular derivation; xsd_check_chains already refused one among
   complex types, and a simple type never derives from a complex one, so a cycle met here is among simple types. */
static int xsd_number_types(th_schema *schema, int count) {
    xtype *types = schema->types;
    int *links = arena_alloc(&schema->mem, (size_t)count * 3 * sizeof(int));
    unsigned char *seen = arena_alloc(&schema->mem, (size_t)count);
    if (links == NULL || seen == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory();                /* GCOVR_EXCL_LINE */
        return -1;                       /* GCOVR_EXCL_LINE */
    }
    memset(seen, 0, (size_t)count);
    for (int start = XSD_ANY_TYPE + 1; start < count; start++) {
        for (int at = start; seen[at] == 0;) {
            seen[at] = 1;
            const int base = types[at].base;
            if (base < 0) {
                break;
            }
            if (seen[base] == 1) {
                char buffer[256];
                PyErr_Format(PyExc_ValueError, "circular simple type derivation through '%s'",
                             xsd_type_name(schema, base, buffer, sizeof(buffer)));
                return -1;
            }
            at = base;
        }
        for (int at = start; at >= 0 && seen[at] == 1; at = types[at].base) {
            seen[at] = 2;
        }
    }
    int *first = links, *next = links + count, *stack = links + 2 * (size_t)count;
    for (int index = 0; index < count; index++) {
        first[index] = -1;
    }
    for (int index = count - 1; index >= 0; index--) {
        if (types[index].base >= 0) {
            next[index] = first[types[index].base];
            first[types[index].base] = index;
        }
    }
    int clock = 0, depth = 0;
    types[XSD_ANY_TYPE].enter = clock++;
    stack[depth++] = XSD_ANY_TYPE;
    while (depth > 0) {
        const int top = stack[depth - 1];
        const int child = first[top];
        if (child < 0) {
            types[top].leave = clock++;
            depth--;
            continue;
        }
        first[top] = next[child];
        types[child].enter = clock++;
        stack[depth++] = child;
    }
    return 0;
}

/* The type an element declaration names or holds, or -1 for one with neither. */
static int xsd_declared_type(th_schema *schema, th_node *decl) {
    Py_ssize_t len = 0;
    if (xsd_attr(schema->tree, decl, "type", &len) != NULL) {
        return xsd_type_id(schema, &schema_node_entry(schema, decl)->type);
    }
    const xchild_entry *children = xsd_child_entry(schema, decl);
    th_node *inline_type = children->first[XSD_COMPLEX_TYPE] != NULL ? children->first[XSD_COMPLEX_TYPE]
                                                                     : children->first[XSD_SIMPLE_TYPE];
    return inline_type != NULL ? xsd_xnode(schema, schema_node_qname(schema, inline_type))->type : -1;
}

/* XSD 1.0 §3.3.6: no element may be its own substitution group head, and a chain of heads is held to the cap the other
   reference chains have. Each element looks for itself along its chain first, so a cycle is reported as one wherever
   the walk starts. */
static int xsd_check_heads(th_schema *schema) {
    char buffer[256];
    for (int pass = 0; pass < 2; pass++) {
        for (Py_ssize_t index = 0; index < schema->elements.len; index++) {
            const named_node *start = &schema->elements.items[index];
            int hops = 0;
            for (th_node *at = xsd_xnode(schema, schema_node_qname(schema, start->node))->head; at != NULL;
                 at = xsd_xnode(schema, schema_node_qname(schema, at))->head) {
                if (pass == 0 && at == start->node) {
                    PyErr_Format(PyExc_ValueError, "circular substitution group reference to '%s'",
                                 name_utf8(start->name, start->len, buffer, sizeof(buffer)));
                    return -1;
                }
                if (++hops > TH_XSD_MAX_REF_DEPTH) {
                    if (pass == 0) {
                        break;
                    }
                    PyErr_Format(PyExc_ValueError,
                                 "substitution group chain exceeds %d hops; flatten the schema or shorten the chain",
                                 TH_XSD_MAX_REF_DEPTH);
                    return -1;
                }
            }
        }
    }
    return 0;
}

/* Whether `member` may stand in for `head` in a content model (XSD 1.0 §3.3.6, Substitution Group OK (Transitive)):
   the head blocks no substitution, and no method the member's type derives from the head's by is blocked by the head,
   by its type, or by a type in between. */
static int xsd_substitutes(th_schema *schema, const xnode *member, const xnode *head) {
    if ((head->block & XSD_DERIVE_SUBSTITUTION) != 0) {
        return 0;
    }
    const unsigned blocked = head->block | schema->types[head->type].block;
    return xsd_derives(schema, member->type, head->type, blocked & (XSD_DERIVE_EXTENSION | XSD_DERIVE_RESTRICTION), 1);
}

/* Numbers the forest the substitutionGroup chains make by a preorder walk, each element with how many heads its chain
   reaches, so whether a chain reaches a head is a comparison of spans. The heads' chains were checked for cycles. */
static int xsd_number_heads(th_schema *schema, xnode **owns) {
    const Py_ssize_t count = schema->elements.len;
    Py_ssize_t *links = arena_alloc(&schema->mem, (size_t)count * 3 * sizeof(Py_ssize_t));
    if (links == NULL) {  /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t *first = links, *next = links + count, *stack = links + 2 * count;
    for (Py_ssize_t index = 0; index < count; index++) {
        owns[index]->enter = (int)index; /* the element's slot, until the walk numbers it */
        first[index] = -1;
    }
    for (Py_ssize_t index = count - 1; index >= 0; index--) {
        if (owns[index]->head != NULL) {
            const Py_ssize_t head = xsd_xnode(schema, schema_node_qname(schema, owns[index]->head))->enter;
            next[index] = first[head];
            first[head] = index;
        }
    }
    int clock = 0;
    for (Py_ssize_t root = 0; root < count; root++) {
        if (owns[root]->head != NULL) {
            continue;
        }
        Py_ssize_t depth = 0;
        owns[root]->enter = clock++;
        stack[depth++] = root;
        while (depth > 0) {
            xnode *top = owns[stack[depth - 1]];
            const Py_ssize_t child = first[stack[depth - 1]];
            if (child < 0) {
                top->leave = clock++;
                depth--;
                continue;
            }
            first[stack[depth - 1]] = next[child];
            owns[child]->heads = top->heads + 1;
            owns[child]->enter = clock++;
            stack[depth++] = child;
        }
    }
    return 0;
}

/* Whether the element `own` records may stand in for the head `up` steps along its substitutionGroup chain. */
static int xsd_stands_in(const th_schema *schema, const xnode *own, int up) {
    const size_t bit = own->stand_ins + (size_t)up - 1;
    return (schema->stand_ins[bit / 8] >> (bit % 8)) & 1;
}

/* Record, for each global element and each head its chain reaches, whether it may stand in for that head, and count
   each head's members. One bit per pair, rather than a table of members per head, keeps an element that a chain of
   heads reaches from being stored once per head. A member's type has to derive from its head's within what the head's
   final allows (e-props-correct.4). */
static int xsd_build_members(th_schema *schema) {
    char buffer[256];
    const Py_ssize_t count = schema->elements.len;
    xnode **owns = arena_alloc(&schema->mem, (size_t)(count + 1) * sizeof(xnode *));
    if (owns == NULL) {   /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < count; index++) {
        const named_node *item = &schema->elements.items[index];
        owns[index] = xsd_xnode(schema, schema_node_qname(schema, item->node));
        if (owns[index]->head == NULL) {
            continue;
        }
        const xnode *head = xsd_xnode(schema, schema_node_qname(schema, owns[index]->head));
        if (!xsd_derives(schema, owns[index]->type, head->type, head->final, 0)) {
            PyErr_Format(PyExc_ValueError,
                         "element '%s' cannot join its substitution group: its type does not derive from the head's "
                         "type, or the head's final attribute forbids the derivation",
                         name_utf8(item->name, item->len, buffer, sizeof(buffer)));
            return -1;
        }
    }
    if (xsd_number_heads(schema, owns) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;                            /* GCOVR_EXCL_LINE */
    }
    size_t bits = 0;
    for (Py_ssize_t index = 0; index < count; index++) {
        owns[index]->stand_ins = bits;
        bits += (size_t)owns[index]->heads;
    }
    schema->stand_ins = arena_alloc(&schema->mem, bits / 8 + 1);
    if (schema->stand_ins == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory();            /* GCOVR_EXCL_LINE */
        return -1;                   /* GCOVR_EXCL_LINE */
    }
    memset(schema->stand_ins, 0, bits / 8 + 1);
    for (Py_ssize_t index = 0; index < count; index++) {
        xnode *member = owns[index];
        int up = 1;
        for (th_node *at = member->head; at != NULL; at = xsd_xnode(schema, schema_node_qname(schema, at))->head) {
            xnode *head = xsd_xnode(schema, schema_node_qname(schema, at));
            if (xsd_substitutes(schema, member, head)) {
                const size_t bit = member->stand_ins + (size_t)up - 1;
                schema->stand_ins[bit / 8] |= (unsigned char)(1U << (bit % 8));
                head->member_count++;
            }
            up++;
        }
    }
    return 0;
}

/* The global element named `name` that may stand in for `head`, or NULL. Every global element sits in the target
   namespace, and a head's span holds exactly the elements whose chain reaches it. */
static th_node *xsd_member_find(const th_schema *schema, const xnode *head, const qname *name) {
    if (!u_eq_u(name->uri, name->uri_len, schema->target_ns, schema->target_ns_len)) {
        return NULL;
    }
    th_node *global = named_find(&schema->elements, name->local, name->local_len);
    if (global == NULL) {
        return NULL;
    }
    const xnode *own = xsd_xnode(schema, schema_node_qname(schema, global));
    return !own->abstract && xsd_member_of(schema, own, head) ? global : NULL;
}

/* Whether the global element `own` records may stand in for `head`: head's span holds exactly the elements whose chain
   reaches it. */
static int xsd_member_of(const th_schema *schema, const xnode *own, const xnode *head) {
    if (own->enter <= head->enter || own->leave >= head->leave) {
        return 0;
    }
    return xsd_stands_in(schema, own, own->heads - head->heads);
}

/* Ties keep the order of the list, so the first declaration of a name leads its run. */
static int xsd_named_order(const void *left, const void *right) {
    const edecl *first = *(const edecl *const *)left, *second = *(const edecl *const *)right;
    const int order = edecl_order(first, second);
    return order != 0 ? order : (first > second) - (first < second);
}

/* A content model is scanned for each child's name unless both its declarations and the element's children number more
   than this: sorting the declarations of a large model costs more than the scans of a few children. */
#define XSD_SCAN_LIMIT 16

/* The first of a large content model's declarations that names `name`, or NULL. They are sorted by name into
   schema->named_decls the first time a child asks (*indexed then turns 1), so n children cost n log n rather than the
   n * n of a scan. The buffer is the validate() call's, reused like xsd_substitute_decl's. */
static th_node *xsd_named_decl(th_schema *schema, const qname *name, const edecl_vec *decls, int *indexed) {
    if (!*indexed) {
        if (decls->count > schema->named_cap) {
            const edecl **grown = arena_alloc(&schema->mem, (size_t)decls->count * sizeof(edecl *));
            if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return NULL;     /* GCOVR_EXCL_LINE */
            }
            schema->named_decls = grown;
            schema->named_cap = decls->count;
        }
        TH_WORK_STEPS_ADD(decls->count);
        for (Py_ssize_t index = 0; index < decls->count; index++) {
            schema->named_decls[index] = &decls->items[index];
        }
        qsort(schema->named_decls, (size_t)decls->count, sizeof(edecl *), xsd_named_order);
        *indexed = 1;
    }
    TH_WORK_STEP();
    const edecl want = {name->uri, name->uri_len, name->local, name->local_len, NULL};
    Py_ssize_t low = 0, high = decls->count;
    while (low < high) {
        const Py_ssize_t middle = low + (high - low) / 2;
        if (edecl_order(schema->named_decls[middle], &want) < 0) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return low < decls->count && qname_eq(name, schema->named_decls[low]) ? schema->named_decls[low]->decl : NULL;
}

static int xsd_node_order(const void *left, const void *right) {
    const uintptr_t first = (uintptr_t)*(th_node *const *)left, second = (uintptr_t)*(th_node *const *)right;
    return (first > second) - (first < second);
}

/* The declaration of a child no particle names that stands in for a particle's element through a substitution group
   (§3.3.6): its own global declaration, when one of the heads its chain reaches is declared in the content model and
   lets it substitute. The chain is at most TH_XSD_MAX_REF_DEPTH long; the model's declarations are sorted into
   schema->sorted_decls the first time a child of the element that has a head asks (*sorted then turns 1), so a child
   costs a name lookup and a search per head. That buffer is the one of the validate() call, as one per element would
   stay in the arena until validation ends. It grows only for a model larger than any before, so what it ever takes is
   bounded by the schema's content models together. */
static th_node *xsd_substitute_decl(th_schema *schema, const qname *name, const edecl_vec *decls, int *sorted) {
    if (decls->count == 0 || !u_eq_u(name->uri, name->uri_len, schema->target_ns, schema->target_ns_len)) {
        return NULL;
    }
    th_node *global = named_find(&schema->elements, name->local, name->local_len);
    const xnode *child = global != NULL ? xsd_xnode(schema, schema_node_qname(schema, global)) : NULL;
    th_node *head = child != NULL ? child->head : NULL;
    if (head == NULL) {
        return NULL;
    }
    if (!*sorted) {
        if (decls->count > schema->sorted_cap) {
            th_node **grown = arena_alloc(&schema->mem, (size_t)decls->count * sizeof(th_node *));
            if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return NULL;     /* GCOVR_EXCL_LINE */
            }
            schema->sorted_decls = grown;
            schema->sorted_cap = decls->count;
        }
        TH_WORK_STEPS_ADD(decls->count);
        for (Py_ssize_t index = 0; index < decls->count; index++) {
            schema->sorted_decls[index] = decls->items[index].decl;
        }
        qsort(schema->sorted_decls, (size_t)decls->count, sizeof(th_node *), xsd_node_order);
        *sorted = 1;
    }
    for (int up = 1; head != NULL; head = xsd_xnode(schema, schema_node_qname(schema, head))->head, up++) {
        TH_WORK_STEP();
        if (bsearch(&head, schema->sorted_decls, (size_t)decls->count, sizeof(th_node *), xsd_node_order) != NULL &&
            xsd_stands_in(schema, child, up)) {
            return global;
        }
    }
    return NULL;
}

/* Build the type table: each type's base, its block, final and abstract attributes, and its derivation span. Then
   resolve each element declaration's type, a substitution group member without one of its own taking its head's
   (§3.3.2), and each head's table of members. Runs once the facet entries are linked and the declarations resolved. */
static int xsd_build_types(th_schema *schema) {
    int count = XSD_ANY_TYPE + 1;
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        xnode *own = &schema->xnodes[index];
        if (own->kind == XSD_COMPLEX_TYPE || own->kind == XSD_SIMPLE_TYPE) {
            own->type = count++;
        }
    }
    xtype *types = arena_alloc(&schema->mem, (size_t)count * sizeof(xtype));
    if (types == NULL) {  /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    schema->types = types;
    for (int index = 0; index < XSD_ANY_TYPE; index++) {
        types[index] = (xtype){.base = XSD_BUILTIN_BASES[index], .method = XSD_DERIVE_RESTRICTION};
    }
    types[XSD_ANY_TYPE] = (xtype){.base = -1, .complex = 1};
    const unsigned complex_methods = XSD_DERIVE_EXTENSION | XSD_DERIVE_RESTRICTION;
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        const xnode *own = &schema->xnodes[index];
        if (own->kind != XSD_COMPLEX_TYPE && own->kind != XSD_SIMPLE_TYPE) {
            continue;
        }
        th_node *node = schema->sqnames[index].node;
        xtype *type = &types[own->type];
        *type = (xtype){.node = node, .complex = own->kind == XSD_COMPLEX_TYPE};
        type->base = xsd_type_base(schema, node, type->complex, &type->method);
        if (type->complex) {
            type->block = xsd_derivation_set(schema, node, "block", "blockDefault", complex_methods);
            type->final = xsd_derivation_set(schema, node, "final", "finalDefault", complex_methods);
            type->abstract = xsd_attr_true(schema->tree, node, "abstract");
        } else {
            /* §3.14.2 draws a simple type's {final} from all four methods: extension bars a complex type from
               extending it by simpleContent (cos-ct-extends.1.1) */
            type->final = xsd_derivation_set(schema, node, "final", "finalDefault",
                                             complex_methods | XSD_DERIVE_LIST | XSD_DERIVE_UNION);
        }
    }
    if (xsd_number_types(schema, count) < 0 || xsd_check_finals(schema, count) < 0 || xsd_check_heads(schema) < 0) {
        return -1;
    }
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        xnode *own = &schema->xnodes[index];
        if (own->kind != XSD_ELEMENT) {
            continue;
        }
        th_node *decl = schema->sqnames[index].node;
        own->block =
            xsd_derivation_set(schema, decl, "block", "blockDefault", complex_methods | XSD_DERIVE_SUBSTITUTION);
        own->final = xsd_derivation_set(schema, decl, "final", "finalDefault", complex_methods);
        own->abstract = xsd_attr_true(schema->tree, decl, "abstract");
        own->nillable = xsd_attr_true(schema->tree, decl, "nillable");
        own->type = xsd_declared_type(schema, decl);
        for (th_node *head = own->head; own->type < 0 && head != NULL;) {
            own->type = xsd_declared_type(schema, head);
            head = xsd_xnode(schema, schema_node_qname(schema, head))->head;
        }
        if (own->type < 0) {
            own->type = XSD_ANY_TYPE;
        }
    }
    return xsd_build_members(schema);
}

/* ---- complex-type content ---- */

static th_node *xsd_content_model(const th_schema *schema, th_node *scope) {
    const xchild_entry *children = xsd_child_entry(schema, scope);
    for (int kind = XSD_SEQUENCE; kind <= XSD_GROUP; kind++) {
        if (children->first[kind] != NULL) {
            return children->first[kind];
        }
    }
    return NULL;
}

/* The complexType a complexContent extension of ctype derives from, or NULL when it names none; xsd_require_base
   resolved it when the schema compiled. */
static th_node *xsd_extension_base(th_schema *schema, th_node *ctype) {
    th_node *complex_content = first_schema_child(schema, ctype, XSD_NS, "complexContent");
    th_node *extension =
        complex_content != NULL ? first_schema_child(schema, complex_content, XSD_NS, "extension") : NULL;
    return extension != NULL ? xsd_xnode(schema, schema_node_qname(schema, extension))->reference : NULL;
}

/* The content model a complexType declares, or else the one nearest to it along its extension chain. */
static th_node *xsd_nearest_model(th_schema *schema, th_node *ctype) {
    th_node *complex_content = first_schema_child(schema, ctype, XSD_NS, "complexContent");
    if (complex_content == NULL) {
        return xsd_content_model(schema, ctype);
    }
    th_node *extension = first_schema_child(schema, complex_content, XSD_NS, "extension");
    th_node *derivation =
        extension != NULL ? extension : first_schema_child(schema, complex_content, XSD_NS, "restriction");
    th_node *model = xsd_content_model(schema, derivation);
    if (model != NULL || extension == NULL) {
        return model;
    }
    th_node *base = xsd_extension_base(schema, ctype);
    return base != NULL ? xsd_nearest_model(schema, base) : NULL;
}

/* The content a complexType with no particles of its own inherits: the nearest model, with a group ref resolved to its
   model group. */
static TH_NOINLINE th_node *xsd_inherited_model(th_schema *schema, th_node *ctype) {
    th_node *model = xsd_nearest_model(schema, ctype);
    if (model != NULL && is_schema_el(schema, model, XSD_NS, "group")) {
        return xsd_group_model(schema, model);
    }
    return model;
}

/* The effective content of a complexType. Returns its own particle, NULL for empty/simple content. A complexContent
   extension appends that particle to its base type's content, which the base may itself have extended, so the particles
   inherited along the whole base chain are counted in *base_count and, when base_models is not NULL, stored there
   root-most type first. A restriction restates its content, which ends the climb. */
static th_node *xsd_effective_model(th_schema *schema, th_node *ctype, th_node **base_models, Py_ssize_t *base_count) {
    th_node *complex_content = xsd_child(schema, ctype, XSD_COMPLEX_CONTENT);
    if (complex_content != NULL) {
        th_node *extension = xsd_child(schema, complex_content, XSD_EXTENSION);
        th_node *derivation = extension != NULL ? extension : xsd_child(schema, complex_content, XSD_RESTRICTION);
        if (extension != NULL) {
            th_node *base_type = xsd_xnode(schema, schema_node_qname(schema, extension))->reference;
            if (base_type != NULL) {
                th_node *base_model = xsd_effective_model(schema, base_type, base_models, base_count);
                if (base_model != NULL) {
                    if (base_models != NULL) {
                        base_models[*base_count] = base_model;
                    }
                    (*base_count)++;
                }
            }
        }
        return xsd_content_model(schema, derivation);
    }
    return xsd_content_model(schema, ctype);
}

/* Whether a complexType's content is xs:anyType's: it extends xs:anyType, directly or through types that extend it in
   turn, and none of them adds a particle. Section 3.4.2 then gives it the base's mixed content and its attribute
   wildcard, which accept anything; the children are left unvalidated, as an untyped declaration leaves them. */
static int xsd_extends_any_type(th_schema *schema, th_node *ctype) {
    for (;;) {
        th_node *complex_content = xsd_child(schema, ctype, XSD_COMPLEX_CONTENT);
        th_node *extension = complex_content != NULL ? xsd_child(schema, complex_content, XSD_EXTENSION) : NULL;
        if (extension == NULL || xsd_content_model(schema, extension) != NULL) {
            return 0;
        }
        th_node *base = xsd_xnode(schema, schema_node_qname(schema, extension))->reference;
        if (base == NULL) { /* xsd_require_base let only a built-in base resolve to no declaration */
            const qname written = schema_node_entry(schema, extension)->base;
            return u_eq_ascii(written.local, written.local_len, "anyType");
        }
        ctype = base;
    }
}

/* Whether a particle a complexType or derivation states leaves the content empty (XSD 1.0 §3.4.2, complex content
   clause 2.1): there is none, it may not occur, or it is an xs:sequence or xs:all with no particles, or an optional
   xs:choice with none. A group reference never does, however empty the group it names. */
static int xsd_particle_empty(const th_schema *schema, th_node *particle) {
    if (particle == NULL) {
        return 1;
    }
    const xnode *own = xsd_xnode(schema, schema_node_qname(schema, particle));
    if (own->maximum == 0) {
        return 1;
    }
    if (own->kind == XSD_GROUP || xsd_child_entry(schema, particle)->particle_count > 0) {
        return 0;
    }
    return own->kind != XSD_CHOICE || own->minimum == 0;
}

/* Whether a complexType's content type is empty: the particle it states is, and when it extends a type, so is that
   type's content. The climb follows the extension chain xsd_check_chains bounds. */
static int xsd_content_empty(th_schema *schema, th_node *ctype) {
    for (;;) {
        th_node *complex_content = xsd_child(schema, ctype, XSD_COMPLEX_CONTENT);
        if (complex_content == NULL) {
            return xsd_particle_empty(schema, xsd_content_model(schema, ctype));
        }
        th_node *extension = xsd_child(schema, complex_content, XSD_EXTENSION);
        th_node *derivation = extension != NULL ? extension : xsd_child(schema, complex_content, XSD_RESTRICTION);
        if (!xsd_particle_empty(schema, xsd_content_model(schema, derivation))) {
            return 0;
        }
        th_node *base = extension != NULL ? xsd_xnode(schema, schema_node_qname(schema, extension))->reference : NULL;
        if (base == NULL) {
            return 1;
        }
        ctype = base;
    }
}

static int xsd_is_mixed(const th_schema *schema, th_node *ctype) {
    th_tree *tree = schema->tree;
    if (xsd_attr_true(tree, ctype, "mixed")) {
        return 1;
    }
    th_node *complex_content = xsd_child(schema, ctype, XSD_COMPLEX_CONTENT);
    if (complex_content != NULL) {
        return xsd_attr_true(tree, complex_content, "mixed");
    }
    return 0;
}

/* Whether a particle can match no children (XSD 1.0 §3.9.6, Particle Emptiable): it may occur zero times, or its term
   can be empty: a sequence or xs:all whose particles all can, a choice with one that can, a group ref whose model group
   can. An explicit stack walks the model, as nesting may be deep; group references form no cycle once xsd_check_chains
   passed, and `memo` (1 emptiable, 2 not, by xnode) keeps a group shared by many references to one walk. */
static int xsd_emptiable(th_schema *schema, unsigned char *memo, th_node **stack, size_t *at, th_node *particle) {
    if (particle == NULL) {
        return 1;
    }
    Py_ssize_t depth = 0;
    stack[depth] = particle;
    at[depth++] = 0;
    while (depth > 0) {
        th_node *node = stack[depth - 1];
        const xnode *own = xsd_xnode(schema, schema_node_qname(schema, node));
        unsigned char *verdict = &memo[own - schema->xnodes];
        if (*verdict != 0) {
            depth--;
            continue;
        }
        /* maxOccurs="0" comes only with minOccurs="0" (p-props-correct 2.1) */
        if (own->minimum == 0) {
            *verdict = 1;
            continue;
        }
        if (own->kind == XSD_ELEMENT || own->kind == XSD_ANY) {
            *verdict = 2;
            continue;
        }
        if (own->kind == XSD_GROUP) {
            th_node *model = xsd_group_model(schema, node);
            const unsigned char found = memo[xsd_xnode(schema, schema_node_qname(schema, model)) - schema->xnodes];
            if (found == 0) {
                stack[depth] = model;
                at[depth++] = 0;
            } else {
                *verdict = found;
            }
            continue;
        }
        const xchild_entry *members = xsd_child_entry(schema, node);
        size_t *index = &at[depth - 1];
        while (*index < members->particle_count &&
               memo[xsd_xnode(schema, schema_node_qname(schema, members->particles[*index].node)) - schema->xnodes] !=
                   0) {
            (*index)++;
        }
        if (*index < members->particle_count) {
            stack[depth] = members->particles[*index].node;
            at[depth++] = 0;
            continue;
        }
        int some = 0, every = 1;
        for (size_t child = 0; child < members->particle_count; child++) {
            const int empty =
                memo[xsd_xnode(schema, schema_node_qname(schema, members->particles[child].node)) - schema->xnodes] ==
                1;
            some |= empty;
            every &= empty;
        }
        *verdict = (own->kind == XSD_CHOICE ? some : every) ? 1 : 2;
    }
    return memo[xsd_xnode(schema, schema_node_qname(schema, particle)) - schema->xnodes] == 1;
}

/* Whether a complexType's content can be empty: the particle it states, and for an extension its base's content. */
static int xsd_type_emptiable(th_schema *schema, unsigned char *memo, th_node **stack, size_t *at, th_node *ctype) {
    for (;;) {
        th_node *complex_content = xsd_child(schema, ctype, XSD_COMPLEX_CONTENT);
        if (complex_content == NULL) {
            return xsd_emptiable(schema, memo, stack, at, xsd_content_model(schema, ctype));
        }
        th_node *extension = xsd_child(schema, complex_content, XSD_EXTENSION);
        th_node *derivation = extension != NULL ? extension : xsd_child(schema, complex_content, XSD_RESTRICTION);
        if (!xsd_emptiable(schema, memo, stack, at, xsd_content_model(schema, derivation))) {
            return 0;
        }
        th_node *base = extension != NULL ? xsd_xnode(schema, schema_node_qname(schema, extension))->reference : NULL;
        if (base == NULL) {
            return 1;
        }
        ctype = base;
    }
}

/* An element declaration has a default or a fixed value, not both (XSD 1.0 §3.3.3 src-element.1), and with one needs a
   type whose content can hold it (§3.3.6 e-props-correct.2, cos-valid-default.2): simple, simple content, or mixed
   content that can be empty. Whether the value is valid for that type is not checked here. */
static int xsd_check_value_constraints(th_schema *schema) {
    unsigned char *memo = NULL;
    th_node **stack = NULL;
    size_t *at = NULL;
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        const xnode *own = &schema->xnodes[index];
        th_node *decl = schema->sqnames[index].node;
        if (own->kind != XSD_ELEMENT) {
            continue;
        }
        const int preset = own->value_constraint & XSD_VALUE_DEFAULT;
        const int fixed = own->value_constraint & XSD_VALUE_FIXED;
        schema->xsd_any_fixed |= fixed;
        if (preset && fixed) {
            PyErr_SetString(PyExc_ValueError, "an element declaration cannot have both a default and a fixed value");
            return -1;
        }
        const xtype *def = &schema->types[own->type];
        if (!(preset || fixed) || !def->complex || def->node == NULL ||
            xsd_child(schema, def->node, XSD_SIMPLE_CONTENT) != NULL || xsd_extends_any_type(schema, def->node)) {
            continue;
        }
        const char *problem = NULL;
        if (!xsd_is_mixed(schema, def->node)) {
            problem = "its type's content is neither simple nor mixed";
        } else {
            if (memo == NULL) {
                const size_t count = (size_t)schema->sqname_count + 1;
                memo = arena_alloc(&schema->mem, count);
                stack = arena_alloc(&schema->mem, count * sizeof(th_node *));
                at = arena_alloc(&schema->mem, count * sizeof(size_t));
                /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
                if (memo == NULL || stack == NULL || at == NULL) {
                    /* GCOVR_EXCL_BR_STOP */
                    PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
                    return -1;        /* GCOVR_EXCL_LINE */
                }
                memset(memo, 0, count);
            }
            if (!xsd_type_emptiable(schema, memo, stack, at, def->node)) {
                problem = "its type's mixed content cannot be empty";
            }
        }
        if (problem != NULL) {
            char name[256];
            Py_ssize_t name_len = 0;
            const Py_UCS4 *local = xsd_attr(schema->tree, decl, "name", &name_len);
            PyErr_Format(PyExc_ValueError, "element '%s' has a default or fixed value, but %s",
                         name_utf8(local, name_len, name, sizeof(name)), problem);
            return -1;
        }
    }
    return 0;
}

/* Matches the children against every particle of the content in order, each starting where the one before it
   stopped; whether all of them match. */
static int xsd_match_models(th_schema *schema, th_tree *inst, th_node **models, Py_ssize_t nmodels, th_node **children,
                            posset *start, posset *end) {
    posset_clear(end);
    posset_add(end, 0);
    for (Py_ssize_t index = 0; index < nmodels; index++) {
        posset spare = *start;
        *start = *end;
        *end = spare;
        xsd_match_occurs(schema, inst, models[index], children, start, end);
    }
    return end->member[end->size - 1];
}

/* Validate an element against its complex type. Its child elements are checked against the content model here and
   queued on the frame; xsd_frame_next hands each one out with the declaration that types it. */
/* Stands in for the declaration of an element assessed laxly without one (XSD 1.0 §3.3.4): its attributes and children
   are assessed laxly in turn, so a declared attribute or descendant is still validated. Only its address is read. */
static th_node xsd_lax_element;

/* The global element declaration of a child's expanded name, or NULL. */
static th_node *xsd_global_decl(valctx *ctx, th_node *child) {
    th_schema *schema = ctx->schema;
    qname name = element_qname_scoped(schema, ctx->tree, child);
    th_node *decl = named_find(&schema->elements, name.local, name.local_len);
    if (decl != NULL) {
        edecl want;
        xsd_element_name(schema, decl, &want);
        if (!qname_eq(&name, &want)) {
            decl = NULL;
        }
    }
    return decl;
}

/* The xsi:type and xsi:nil attributes of an element, NULL where it has none. */
typedef struct {
    const th_node_attr *type, *nil;
} xsi_attrs;

enum { XSI_OTHER, XSI_TYPE, XSI_NIL };

/* Whether an attribute whose name holds a colon is xsi:type, xsi:nil or neither. */
static int xsd_xsi_kind(valctx *ctx, const char *abytes, Py_ssize_t alen) {
    const xattr_name name = xsd_attr_name(ctx->schema, abytes, alen);
    if (name.uri == NULL || !u_eq_ascii(name.uri, name.uri_len, XSI_NS)) {
        return XSI_OTHER;
    }
    if (xsd_bytes_is(name.local, name.local_len, "type")) {
        return XSI_TYPE;
    }
    return xsd_bytes_is(name.local, name.local_len, "nil") ? XSI_NIL : XSI_OTHER;
}

/* Validating each element calls this once, so it stays inlined there; xsd_wild_decl scans for xsi:type on its own. */
static xsi_attrs xsd_xsi_attrs(valctx *ctx, th_node *instance) {
    xsi_attrs found = {NULL, NULL};
    for (Py_ssize_t index = 0; index < instance->attr_count; index++) {
        Py_ssize_t alen = 0;
        const char *abytes = th_attr_name(ctx->tree, instance->attrs[index].name_atom, &alen);
        if (memchr(abytes, ':', (size_t)alen) == NULL) {
            continue;
        }
        const int kind = xsd_xsi_kind(ctx, abytes, alen);
        if (kind == XSI_TYPE) {
            found.type = &instance->attrs[index];
        } else if (kind == XSI_NIL) {
            found.nil = &instance->attrs[index];
        }
    }
    return found;
}

/* Whether a child names an xsi:type, read in the scope of its own namespace declarations. */
static int xsd_has_xsi_type(valctx *ctx, th_node *child) {
    const Py_ssize_t mark = ns_scope_enter(ctx->schema, ctx->tree, child);
    int typed = 0;
    for (Py_ssize_t index = 0; index < child->attr_count && !typed; index++) {
        Py_ssize_t alen = 0;
        const char *abytes = th_attr_name(ctx->tree, child->attrs[index].name_atom, &alen);
        typed = memchr(abytes, ':', (size_t)alen) != NULL && xsd_xsi_kind(ctx, abytes, alen) == XSI_TYPE;
    }
    ns_scope_leave(ctx->schema, mark);
    return typed;
}

/* The declaration a child claimed by a wildcard validates against: the global element of its name. Strict requires
   one or an xsi:type (§3.10.1), lax validates against it when present and assesses the child laxly otherwise, and
   skip validates nothing. A strict child with an xsi:type and no declaration is assessed as a lax one is, against the
   type its xsi:type names. */
static th_node *xsd_wild_decl(valctx *ctx, th_node *child, th_node *wild) {
    const int mode = xsd_process_contents(ctx->schema, wild);
    if (mode == WILD_SKIP) {
        return NULL;
    }
    th_node *decl = xsd_global_decl(ctx, child);
    if (decl != NULL) {
        return decl;
    }
    if (mode == WILD_LAX) {
        return &xsd_lax_element;
    }
    if (xsd_has_xsi_type(ctx, child)) {
        return &xsd_lax_element;
    }
    char buffer[256];
    report(ctx, child, "structure", "no global element declaration for '%s'",
           name_utf8(child->text, child->text_len, buffer, sizeof(buffer)));
    return NULL;
}

/* Queue an element's child elements for lax assessment, as xs:anyType's content and an undeclared element under lax
   processing call for: each one validates against the global declaration of its name, or is assessed laxly. */
static void xsd_queue_lax_children(valctx *ctx, th_node *instance, xsd_frame *frame) {
    th_schema *schema = ctx->schema;
    Py_ssize_t nchildren = 0;
    for (th_node *child = instance->first_child; child != NULL; child = child->next_sibling) {
        if (child->type == TH_NODE_ELEMENT) {
            nchildren++;
        }
    }
    if (nchildren == 0) {
        return;
    }
    th_node **children = arena_alloc(&schema->mem, (size_t)nchildren * sizeof(th_node *));
    th_node **decls = arena_alloc(&schema->mem, (size_t)nchildren * sizeof(th_node *));
    if (children == NULL || decls == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return;                              /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t at = 0;
    for (th_node *child = instance->first_child; child != NULL; child = child->next_sibling) {
        if (child->type == TH_NODE_ELEMENT) {
            th_node *decl = xsd_global_decl(ctx, child);
            children[at] = child;
            decls[at++] = decl != NULL ? decl : &xsd_lax_element;
        }
    }
    frame->children = children;
    frame->nchildren = nchildren;
    frame->decls = decls;
}

/* Assess each attribute of an element of xs:anyType laxly, against a global declaration of its name when there is
   one. */
static void xsd_validate_lax_attrs(valctx *ctx, th_node *instance) {
    for (Py_ssize_t index = 0; index < instance->attr_count; index++) {
        Py_ssize_t alen = 0;
        const char *abytes = th_attr_name(ctx->tree, instance->attrs[index].name_atom, &alen);
        if (is_xmlns_decl(abytes, alen)) {
            continue;
        }
        const xattr_name qualified = xsd_attr_name(ctx->schema, abytes, alen);
        if (!xsd_attr_exempt(&qualified)) {
            xsd_validate_wild_attr(ctx, instance, WILD_LAX, &instance->attrs[index], abytes, &qualified);
        }
    }
}

/* Assess an element of xs:anyType laxly: its attributes as xsd_validate_lax_attrs does, its child elements as
   xsd_queue_lax_children does. */
static void xsd_validate_lax(valctx *ctx, th_node *instance, xsd_frame *frame) {
    xsd_validate_lax_attrs(ctx, instance);
    xsd_queue_lax_children(ctx, instance, frame);
}

/* Validate an element's simple value. An element with no character children takes its declaration's fixed or default
   value instead (§3.3.4 Element Locally Valid (Element) clause 5.1), against the type it has, xsi:type included; a nil
   element never reaches here (clause 3.2). */
static void xsd_element_value(valctx *ctx, th_node *instance, th_node *decl, int builtin, th_node *simple) {
    Py_ssize_t fixed_len = 0;
    const Py_UCS4 *fixed = xsd_attr(ctx->schema->tree, decl, "fixed", &fixed_len);
    Py_ssize_t len = 0;
    const Py_UCS4 *value = element_text(ctx, instance, &len);
    if (len == 0 && fixed != NULL) {
        value = fixed;
        len = fixed_len;
        ctx->qname_scope = decl;
    } else if (len == 0) {
        Py_ssize_t default_len = 0;
        const Py_UCS4 *preset = xsd_attr(ctx->schema->tree, decl, "default", &default_len);
        if (preset != NULL) {
            value = preset;
            len = default_len;
            ctx->qname_scope = decl;
        }
    }
    /* a value the declaration gives is a QName of the schema, whose prefixes resolve where it is written */
    const int ws = xsd_check_simple(ctx, instance, builtin, simple, value, len, 0);
    ctx->qname_scope = NULL;
    if (fixed != NULL && ws >= 0 && !xsd_matches_fixed(ctx, decl, builtin, simple, ws, value, len, fixed, fixed_len)) {
        report(ctx, instance, "structure", "element must equal its fixed value");
    }
}

/* An element of mixed content whose declaration fixes its value has no element children, and its text, unless it has
   none and takes the fixed value, is that value as written (§3.3.4 clause 5.2.2). */
static void xsd_mixed_fixed(valctx *ctx, th_node *instance, th_node *decl) {
    if (!ctx->schema->xsd_any_fixed) {
        return;
    }
    Py_ssize_t fixed_len = 0;
    const Py_UCS4 *fixed = xsd_attr(ctx->schema->tree, decl, "fixed", &fixed_len);
    if (fixed == NULL) {
        return;
    }
    for (th_node *child = instance->first_child; child != NULL; child = child->next_sibling) {
        if (child->type == TH_NODE_ELEMENT) {
            report(ctx, instance, "structure", "an element with a fixed value must not contain child elements");
            return;
        }
    }
    Py_ssize_t len = 0;
    const Py_UCS4 *text = element_text(ctx, instance, &len);
    if (len > 0 && !u_eq_u(text, len, fixed, fixed_len)) {
        report(ctx, instance, "structure", "element must equal its fixed value");
    }
}

static void xsd_validate_complex(valctx *ctx, th_node *instance, th_node *decl, th_node *ctype, xsd_frame *frame) {
    th_schema *schema = ctx->schema;
    th_tree *inst = ctx->tree;
    edecl_vec declared = edecl_list(schema);
    const int any_type = xsd_extends_any_type(schema, ctype);
    xsd_validate_attrs(ctx, instance, ctype, &declared, any_type);
    if (any_type) {
        xsd_mixed_fixed(ctx, instance, decl);
        xsd_queue_lax_children(ctx, instance, frame);
        return;
    }

    th_node *simple_content = xsd_child(schema, ctype, XSD_SIMPLE_CONTENT);
    if (simple_content != NULL) {
        for (th_node *child = instance->first_child; child != NULL; child = child->next_sibling) {
            if (child->type == TH_NODE_ELEMENT) {
                report(ctx, child, "structure", "simple-content element must not contain child elements");
                break;
            }
        }
        xsd_element_value(ctx, instance, decl, DT_STRING, simple_content);
        return;
    }

    Py_ssize_t nbase = 0;
    th_node *model = xsd_effective_model(schema, ctype, NULL, &nbase);
    int mixed = xsd_is_mixed(schema, ctype);
    if (mixed) {
        xsd_mixed_fixed(ctx, instance, decl);
    } else {
        /* element-only content allows whitespace between the children, empty content allows none (cvc-complex-type
           clause 2.1); an empty CDATA section holds no character */
        int empty = -1;
        for (th_node *child = instance->first_child; child != NULL; child = child->next_sibling) {
            if (!is_chardata(child) || child->text_len == 0) {
                continue;
            }
            if (empty < 0) {
                empty = xsd_content_empty(schema, ctype);
            }
            int blank = th_node_text_is_blank(inst, child);
            if (blank < 0) {      /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                ctx->failed = 1;  /* GCOVR_EXCL_LINE: allocation failure */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation failure */
                return;           /* GCOVR_EXCL_LINE: allocation failure */
            }
            if (!blank || empty) {
                report(ctx, instance, "structure", "element must not contain character data");
                break;
            }
        }
    }

    Py_ssize_t nchildren = 0;
    for (th_node *child = instance->first_child; child != NULL; child = child->next_sibling) {
        if (child->type == TH_NODE_ELEMENT) {
            nchildren++;
        }
    }
    th_node **children = arena_alloc(&schema->mem, (size_t)(nchildren + 1) * sizeof(th_node *));
    if (children == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return;             /* GCOVR_EXCL_LINE */
    }
    /* the content model matcher compares each child's name at every position it tries, so each is resolved once */
    qname *names = arena_alloc(&schema->mem, (size_t)(nchildren + 1) * sizeof(qname));
    if (names == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return;          /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t at = 0;
    for (th_node *child = instance->first_child; child != NULL; child = child->next_sibling) {
        if (child->type == TH_NODE_ELEMENT) {
            names[at] = element_qname_scoped(schema, inst, child);
            children[at++] = child;
        }
    }
    schema->child_names = names;

    th_node *content = model == NULL && schema->all_inherited ? xsd_nearest_model(schema, ctype) : model;
    th_node *all = NULL;
    if (content != NULL && is_schema_el(schema, content, XSD_NS, "all")) {
        all = content;
    } else if (content != NULL && schema->named_all && is_schema_el(schema, content, XSD_NS, "group")) {
        all = xsd_group_all(schema, content);
    }
    if (all != NULL) {
        /* an optional xs:all, direct or through a group ref, is satisfied by empty content */
        if (nchildren > 0 || xsd_xnode(schema, schema_node_qname(schema, content))->minimum != 0) {
            frame->instance = instance;
            xsd_all_match(ctx, frame, all, children, nchildren);
        }
        return;
    }
    if (model == NULL && nbase == 0) {
        if (nchildren > 0) {
            report(ctx, instance, "structure", "element must be empty");
        }
        return;
    }

    schema->xsd_steps += (int64_t)nchildren * 512;
    th_node **claims = xsd_wild_claims(schema, (size_t)nchildren + 1);
    if (claims == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return;           /* GCOVR_EXCL_LINE */
    }
    /* every particle of the content in order: what the base chain supplies, then the type's own */
    th_node **models = arena_alloc(&schema->mem, (size_t)(nbase + 1) * sizeof(th_node *));
    posset start = posset_alloc(schema, nchildren + 1);
    posset end = posset_alloc(schema, nchildren + 1);
    if (models == NULL || start.member == NULL || end.member == NULL) { /* GCOVR_EXCL_BR_LINE: OOM is unforceable */
        return;                                                         /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t nmodels = 0;
    if (nbase > 0) {
        xsd_effective_model(schema, ctype, models, &nmodels);
    }
    if (model != NULL) {
        models[nmodels++] = model;
    }
    if (!xsd_match_models(schema, inst, models, nmodels, children, &start, &end)) {
        report(ctx, instance, "structure", "content of element does not match its content model");
    }

    if (nchildren == 0) {
        return;
    }
    /* Each child's declaration is found before any child is validated, since validating one refills the list. */
    th_node **child_decls = arena_alloc(&schema->mem, (size_t)nchildren * sizeof(th_node *));
    if (child_decls == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return;                /* GCOVR_EXCL_LINE */
    }
    edecl_vec decls = edecl_list(schema);
    for (Py_ssize_t index = 0; index < nmodels; index++) {
        xsd_collect_edecls(schema, models[index], &decls);
    }
    int sorted = 0, indexed = 0;
    const int by_name = decls.count > XSD_SCAN_LIMIT && nchildren > XSD_SCAN_LIMIT;
    Py_ssize_t contested = 0;
    for (Py_ssize_t index = 0; index < nchildren; index++) {
        /* the particle that took the child names its declaration; a child no particle took falls back to its name */
        child_decls[index] = schema->element_claims[index];
        if (child_decls[index] == NULL) {
            if (by_name) {
                child_decls[index] = xsd_named_decl(schema, &names[index], &decls, &indexed);
            } else {
                for (Py_ssize_t decl = 0; decl < decls.count; decl++) {
                    if (qname_eq(&names[index], &decls.items[decl])) {
                        child_decls[index] = decls.items[decl].decl;
                        break;
                    }
                }
            }
            if (child_decls[index] == NULL) {
                child_decls[index] = xsd_substitute_decl(schema, &names[index], &decls, &sorted);
            }
        }
        if (claims[index] != NULL && child_decls[index] == NULL) {
            child_decls[index] = xsd_wild_decl(ctx, children[index], claims[index]);
        } else if (claims[index] != NULL) {
            /* the model names this child too: renamed past every element particle, the match tells which took it */
            names[index].local = XSD_NO_PARTICLE_NAME;
            names[index].local_len = 1;
            contested++;
        }
    }
    if (contested > 0) {
        /* a child a wildcard can take while every element particle passes it validates against the global declaration
           of its name only (§3.4.4, cvc-assess-elt), not a local declaration of that name */
        schema->xsd_steps += (int64_t)nchildren * 512;
        const int wild = xsd_match_models(schema, inst, models, nmodels, children, &start, &end);
        for (Py_ssize_t index = 0; index < nchildren; index++) {
            if (names[index].local != XSD_NO_PARTICLE_NAME) {
                continue;
            }
            names[index] = element_qname_scoped(schema, inst, children[index]);
            if (wild) {
                child_decls[index] = xsd_wild_decl(ctx, children[index], claims[index]);
            }
        }
    }
    frame->children = children;
    frame->nchildren = nchildren;
    frame->decls = child_decls;
}

/* ---- element ---- */

/* The next queued child that a declaration types, with that declaration in *decl, or NULL once the element's
   children are done. A child the content model does not name has no type to validate against and is passed over. */
static th_node *xsd_frame_next(valctx *ctx, xsd_frame *frame, th_node **decl) {
    if (ctx->schema->xsd_steps < 0) {
        return NULL;
    }
    while (frame->next < frame->nchildren) {
        const Py_ssize_t position = frame->next++;
        th_node *child = frame->children[position];
        if (frame->all != NULL) {
            TH_WORK_STEP();
            if (frame->matched[position] == NULL) {
                char buffer[256];
                report(ctx, child, "structure", "element '%s' is not allowed here",
                       name_utf8(child->text, child->text_len, buffer, sizeof(buffer)));
                continue;
            }
            *decl = frame->decls[position];
            return child;
        }
        *decl = frame->decls[position];
        if (*decl != NULL) {
            return child;
        }
    }
    if (frame->all != NULL) {
        xsd_all_missing(ctx, frame);
    }
    return NULL;
}

/* XSD 1.0 §3.3.4 allows a simple-typed element no attribute except these four xsi ones. */
static int xsd_simple_attr_allowed(const qname *name) {
    if (name->uri == NULL || !u_eq_ascii(name->uri, name->uri_len, XSI_NS)) {
        return 0;
    }
    return u_eq_ascii(name->local, name->local_len, "type") || u_eq_ascii(name->local, name->local_len, "nil") ||
           u_eq_ascii(name->local, name->local_len, "schemaLocation") ||
           u_eq_ascii(name->local, name->local_len, "noNamespaceSchemaLocation");
}

static TH_NOINLINE void xsd_check_simple_attrs(valctx *ctx, th_node *instance) {
    th_schema *schema = ctx->schema;
    for (Py_ssize_t index = 0; index < instance->attr_count; index++) {
        Py_ssize_t alen = 0;
        const char *abytes = th_attr_name(ctx->tree, instance->attrs[index].name_atom, &alen);
        if (is_xmlns_decl(abytes, alen)) {
            continue;
        }
        Py_UCS4 *scratch = arena_alloc(&schema->mem, (size_t)(alen + 1) * sizeof(Py_UCS4));
        if (scratch == NULL) { /* GCOVR_EXCL_BR_LINE: arena allocation failure */
            ctx->failed = 1;   /* GCOVR_EXCL_LINE */
            PyErr_NoMemory();  /* GCOVR_EXCL_LINE */
            return;            /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t nlen = utf8_to_ucs4(abytes, alen, scratch);
        qname name = node_qname_scoped(schema, scratch, nlen, 1);
        if (!xsd_simple_attr_allowed(&name)) {
            report(ctx, instance, "structure", "simple-typed element must not have attributes");
            return;
        }
    }
}

/* The type an xsi:type attribute names (XSD 1.0 §3.3.4 clause 4), or -1 once that is reported: a QName resolved in the
   element's namespace scope, naming a built-in type or a type of the schema's target namespace. */
static int xsd_xsi_type(valctx *ctx, th_node *instance, const th_node_attr *attr) {
    th_schema *schema = ctx->schema;
    const Py_UCS4 *value = attr->value;
    Py_ssize_t len = attr->value_len;
    dt_trim_bound(&value, &len);
    int type = -1;
    if (dt_check_lexical(DT_QNAME, value, len)) {
        const qname name = node_qname_scoped(schema, value, len, 0);
        /* a prefix no declaration binds leaves the name in no namespace, where it names nothing */
        const int bound = name.uri != NULL || name.local == value;
        if (bound && (is_xsd_uri(name.uri, name.uri_len) ||
                      u_eq_u(name.uri, name.uri_len, schema->target_ns, schema->target_ns_len))) {
            type = xsd_type_id(schema, &name);
        }
    }
    if (type < 0) {
        char buffer[256];
        report(ctx, instance, "structure", "xsi:type '%s' does not name a type definition",
               name_utf8(value, len, buffer, sizeof(buffer)));
    }
    return type;
}

/* Whether xsi:nil makes an element nil (§3.3.4 clause 3). Only a nillable declaration admits the attribute, and its
   value is a boolean; either violation is reported and leaves the element not nil. */
static int xsd_xsi_nil(valctx *ctx, th_node *instance, const xnode *own, const th_node_attr *attr) {
    if (!own->nillable) {
        report(ctx, instance, "structure", "xsi:nil is not allowed on an element that is not nillable");
        return 0;
    }
    const Py_UCS4 *value = attr->value;
    Py_ssize_t len = attr->value_len;
    dt_trim_bound(&value, &len);
    if (!dt_check_lexical(DT_BOOLEAN, value, len)) {
        report(ctx, instance, "structure", "xsi:nil must be a boolean");
        return 0;
    }
    return value[0] == 't' || value[0] == '1';
}

/* A nil element has no character or element children and its declaration no fixed value (§3.3.4 clause 3.2); its
   attributes are still assessed against its type. */
static void xsd_validate_nil(valctx *ctx, th_node *instance, th_node *decl, int type) {
    th_schema *schema = ctx->schema;
    for (th_node *child = instance->first_child; child != NULL; child = child->next_sibling) {
        if (child->type == TH_NODE_ELEMENT || (is_chardata(child) && child->text_len > 0)) {
            report(ctx, instance, "structure", "an element with xsi:nil must be empty");
            break;
        }
    }
    Py_ssize_t len = 0;
    if (xsd_attr(schema->tree, decl, "fixed", &len) != NULL) {
        report(ctx, instance, "structure", "an element with a fixed value cannot be nil");
    }
    const xtype *def = &schema->types[type];
    if (def->node != NULL && def->complex) {
        edecl_vec declared = edecl_list(schema);
        xsd_validate_attrs(ctx, instance, def->node, &declared, xsd_extends_any_type(schema, def->node));
    } else if (def->complex) {
        xsd_validate_lax_attrs(ctx, instance);
    } else {
        xsd_check_simple_attrs(ctx, instance);
    }
}

/* Validate an element against the type its declaration and any xsi:type give it, queuing its child elements on the
   frame. */
static void xsd_validate_typed(valctx *ctx, th_node *instance, th_node *decl, int type, xsd_frame *frame) {
    const xtype *def = &ctx->schema->types[type];
    if (def->node != NULL && def->complex) {
        xsd_validate_complex(ctx, instance, decl, def->node, frame);
        return;
    }
    if (def->complex) {
        xsd_validate_lax(ctx, instance, frame);
        xsd_mixed_fixed(ctx, instance, decl);
        return;
    }
    if (instance->attr_count > 0) {
        xsd_check_simple_attrs(ctx, instance);
    }
    for (th_node *child = instance->first_child; child != NULL; child = child->next_sibling) {
        if (child->type == TH_NODE_ELEMENT) {
            report(ctx, child, "structure", "simple-typed element must not contain child elements");
            break;
        }
    }
    xsd_element_value(ctx, instance, decl, def->node != NULL ? DT_STRING : type, def->node);
}

/* Validate one element against its declaration, queuing its child elements on the frame. */
static void xsd_validate_element(valctx *ctx, th_node *instance, th_node *decl, xsd_frame *frame) {
    th_schema *schema = ctx->schema;
    frame->ns_mark = ns_scope_enter(schema, ctx->tree, instance);
    /* the error path spells local names, so the element's namespace is not resolved here */
    const Py_UCS4 *local, *prefix;
    Py_ssize_t local_len = 0, prefix_len = 0;
    split_prefix(instance->text, instance->text_len, &local, &local_len, &prefix, &prefix_len);
    frame->mark = ctx->path.len;
    frame->next = 0;
    frame->nchildren = 0;
    frame->all = NULL;
    if (path_push(&ctx->path, local, local_len) < 0) { /* GCOVR_EXCL_BR_LINE: path OOM is unforceable */
        ctx->failed = 1;                               /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();                              /* GCOVR_EXCL_LINE */
        return;                                        /* GCOVR_EXCL_LINE */
    }

    /* an element assessed laxly has no declaration, so xs:anyType stands for its type, which blocks nothing */
    const xsi_attrs xsi = xsd_xsi_attrs(ctx, instance);
    int type = XSD_ANY_TYPE, nil = 0;
    unsigned blocked = 0;
    if (decl != &xsd_lax_element) {
        const xnode *own = xsd_xnode(schema, schema_node_qname(schema, decl));
        if (own->abstract) {
            char buffer[256];
            report(ctx, instance, "structure", "element '%s' is abstract", name_utf8(local, local_len, buffer, 256));
            return;
        }
        type = own->type;
        blocked = (own->block | schema->types[type].block) & (XSD_DERIVE_EXTENSION | XSD_DERIVE_RESTRICTION);
        nil = xsi.nil != NULL && xsd_xsi_nil(ctx, instance, own, xsi.nil);
    }
    if (xsi.type != NULL) {
        const int named = xsd_xsi_type(ctx, instance, xsi.type);
        if (named < 0) {
            return;
        }
        if (!xsd_derives(schema, named, type, blocked, 0)) {
            char buffer[256];
            report(ctx, instance, "structure", "xsi:type '%s' does not derive from the declared type",
                   name_utf8(xsi.type->value, xsi.type->value_len, buffer, sizeof(buffer)));
            return;
        }
        type = named;
    }
    if (schema->types[type].abstract) {
        report(ctx, instance, "structure", "the type of the element is abstract; name a derived type with xsi:type");
        return;
    }
    if (nil) {
        xsd_validate_nil(ctx, instance, decl, type);
        return;
    }
    xsd_validate_typed(ctx, instance, decl, type, frame);
}

/* Validate the children an element queued below the shallow levels, each one's children in turn, on the explicit stack.
   An element is validated on the way in and left once its queued children are, so errors come out in document order. */
static void xsd_validate_walk(valctx *ctx, const xsd_frame *base) {
    xsd_frame *open = NULL;
    Py_ssize_t depth = 0, cap = 0;
    open = walk_stack_reserve(&ctx->schema->mem, open, depth, &cap, sizeof(xsd_frame));
    if (open == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return;         /* GCOVR_EXCL_LINE: the validate entry raises the MemoryError */
    }
    open[depth++] = *base;
    for (;;) {
        th_node *child;
        th_node *decl;
        child = xsd_frame_next(ctx, &open[depth - 1], &decl);
        if (child != NULL) {
            open = walk_stack_reserve(&ctx->schema->mem, open, depth, &cap, sizeof(xsd_frame));
            if (open == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return;         /* GCOVR_EXCL_LINE: the validate entry raises the MemoryError */
            }
            xsd_validate_element(ctx, child, decl, &open[depth++]);
            continue;
        }
        ctx->path.len = open[depth - 1].mark;
        ns_scope_leave(ctx->schema, open[depth - 1].ns_mark);
        if (--depth == 0) {
            return;
        }
    }
}

/* Validate an element and everything below it, in document order. The first TH_VALIDATE_SHALLOW_DEPTH levels recurse
   on the C stack, where a frame costs nothing extra; deeper levels queue on the explicit stack in xsd_validate_walk. */
static void xsd_validate_tree(valctx *ctx, th_node *instance, th_node *decl, Py_ssize_t depth) {
    xsd_frame frame;
    xsd_validate_element(ctx, instance, decl, &frame);
    if (depth >= TH_VALIDATE_SHALLOW_DEPTH) {
        xsd_validate_walk(ctx, &frame);
        return;
    }
    th_node *child;
    th_node *child_decl;
    while ((child = xsd_frame_next(ctx, &frame, &child_decl)) != NULL) {
        xsd_validate_tree(ctx, child, child_decl, depth + 1);
    }
    ctx->path.len = frame.mark;
    ns_scope_leave(ctx->schema, frame.ns_mark);
}

/* ---- Element Declarations Consistent ---- */

/* XSD 1.0 §3.8.6 Element Declarations Consistent: the element declarations a model group contains, directly, through
   the model groups it contains, or as members of the substitution group of one it contains, must agree on the type of
   each expanded name, and that type must be a top-level definition. An entry is one such declaration: a named type is
   kept by its index and an anonymous one by the declaration holding it, since two anonymous types are never the same
   top-level definition while one declaration reached twice still has its one type. Only names declared with more than
   one type anywhere in the schema can disagree, so only those get entries. */
typedef struct {
    const xnode *own; /* the particle or substitution group member, whose name an error shows */
    th_node *decl;    /* the declaration of an anonymous type, else NULL */
    int type;         /* the named type, else -1 */
    int name;         /* the expanded name's index among the names declared with more than one type */
} xedc_entry;

/* Entries that agree, one per name, sorted by name: a definition's own particles, or a global declaration with its
   substitution group. Each is built once and shared by reference, never copied. */
typedef struct {
    const xedc_entry *items;
    Py_ssize_t count;
    int visit; /* the gather that last took it, so a definition takes each table once */
    int id;    /* the order it was built in, which the memos hash */
} xedc_table;

/* Every entry a definition reaches, as the tables that hold them. */
typedef struct {
    xedc_table *const *tables;
    Py_ssize_t count;
} xedc_set;

/* A member of a head's substitution group whose name is declared with more than one type. */
typedef struct xedc_member {
    xedc_entry entry;
    struct xedc_member *next;
} xedc_member;

/* A schema element's state, by its xnodes index. */
typedef struct {
    const xedc_set *set;  /* a definition's, once checked */
    int taken;            /* the gather that last took the set */
    xedc_table *particle; /* a global declaration's entry and its substitution group's, once built */
    xedc_member *members; /* a head's substitution group */
    int referenced;       /* a group ref or an extension names the definition, so its set is kept */
} xedc_node;

/* A name's place in the gather under way: the gather that last placed it, so the marks need no clearing, and where. */
typedef struct {
    int visit;
    Py_ssize_t at;
} xedc_mark;

/* Two tables compared, so each pair is compared once however many definitions meet both. */
typedef struct {
    const xedc_table *low, *high;
} xedc_pair;

/* What one check may spend placing, comparing and taking entries and tables: tables shared by many definitions keep the
   common shapes linear, but each of many definitions can still meet many tables in a mix of its own, so the work is
   held to a multiple of the schema's size rather than growing with its square. A definition's own work is bounded by
   what the check spent before it, so the allowance is checked once per definition. */
#define TH_XSD_MAX_CONSISTENT_STEPS(nodes) (((int64_t)1 << 20) + (int64_t)(nodes) * 32)

/* The attribution check's allowance for one group definition or complexType, from the particles of its own model. A
   model past it compiles unchecked and the check goes on with the next, so it stays small: a model nested many levels
   deep needs a step and a copied first particle per level for each particle in it. */
#define TH_XSD_UPA_MODEL_STEPS(particles) (((int64_t)1 << 16) + (int64_t)(particles) * 16)
#define TH_XSD_UPA_MODEL_BYTES(particles) (((int64_t)1 << 20) + (int64_t)(particles) * 96)
/* What the whole check may spend, a backstop for schemas of many models that each spend their own allowance: past it
   the check stops for the rest of the schema. Its fixed part is a few models' worth, so one model past its own
   allowance leaves the rest of the schema checked, and each model it builds adds what a small model needs to it. */
#define TH_XSD_UPA_STEPS(nodes) (((int64_t)1 << 20) + (int64_t)(nodes) * 32)
#define TH_XSD_UPA_BYTES(nodes) (((int64_t)1 << 22) + (int64_t)(nodes) * 96)
#define XUPA_MODEL_SHARE 1024

typedef struct {
    arena mem;         /* everything the check builds, freed when it ends */
    xedc_entry *names; /* each expanded name with the first declaration found in own; name turns to its index once a
                          second type turns up */
    Py_ssize_t name_count;
    Py_ssize_t *slots; /* a name's index plus one, by the hash of its local name; 0 for an empty slot */
    size_t cap;
    int ambiguous; /* the names declared with more than one type */
    xedc_node *nodes;
    th_node **pending; /* complexTypes of local declarations, checked after the walk that met them */
    Py_ssize_t pending_count;
    xedc_mark *marks;    /* by name */
    xedc_entry *scratch; /* a gather's entries, at most one per name */
    xedc_table **gather; /* a definition's tables, at most one per schema element */
    int visit;
    xedc_pair *pairs; /* by the hash of the two tables; filled to half its capacity at most */
    size_t pair_cap, pair_count;
    const xedc_set **seen; /* the sets found to agree, by an order-free hash of their tables; one per definition at
                              most, so never more than half full */
    size_t seen_cap;
    int tables;    /* built so far */
    int64_t steps; /* left to spend */
    int64_t limit;
} xedc_state;

/* The kinds a walk of a definition's particles enters: its model groups. */
static const unsigned char XEDC_MODEL_GROUPS[XSD_CHILD_KINDS + 1] = {
    [XSD_SEQUENCE] = 1, [XSD_CHOICE] = 1, [XSD_ALL] = 1};

/* The set of a definition nothing names: checked, and never read again. */
static const xedc_set XEDC_CHECKED = {NULL, 0};

static void *xsd_edc_alloc(xedc_state *state, size_t size) {
    void *out = arena_alloc(&state->mem, size);
    if (out == NULL) {    /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
    }
    return out;
}

static xedc_node *xsd_edc_node(th_schema *schema, xedc_state *state, th_node *node) {
    return &state->nodes[xsd_xnode(schema, schema_node_qname(schema, node)) - schema->xnodes];
}

static xedc_entry xsd_edc_entry(const th_schema *schema, const xnode *own) {
    const int type = xsd_xnode(schema, schema_node_qname(schema, own->want.decl))->type;
    const th_node *definition = schema->types[type].node;
    if (definition == NULL || definition->parent == schema->root) {
        return (xedc_entry){own, NULL, type, -1};
    }
    return (xedc_entry){own, own->want.decl, -1, -1};
}

static int xsd_edc_same(const xedc_entry *left, const xedc_entry *right) {
    return left->type == right->type && left->decl == right->decl;
}

static int xsd_edc_order(const void *left, const void *right) {
    const int first = ((const xedc_entry *)left)->name, second = ((const xedc_entry *)right)->name;
    return (first > second) - (first < second);
}

static int xsd_edc_conflict(const xedc_entry *entry) {
    char buffer[256];
    PyErr_Format(PyExc_ValueError, "elements named '%s' in one content model must have the same named type",
                 name_utf8(entry->own->want.local, entry->own->want.local_len, buffer, sizeof(buffer)));
    return -1;
}

static void xsd_edc_spend(xedc_state *state, int64_t cost) {
    TH_WORK_STEPS_ADD(cost);
    state->steps -= cost;
}

/* The record of the expanded name `own` declares, entered with own as its first declaration when it is new; its type
   is read only once a second declaration of the name turns up, as most names have one. */
static xedc_entry *xsd_edc_name(xedc_state *state, const xnode *own) {
    const edecl *want = &own->want;
    const int qualified = want->uri != NULL;
    size_t slot = (size_t)(named_hash(want->local, want->local_len) ^ (uint64_t)qualified) & (state->cap - 1);
    while (state->slots[slot] != 0) {
        TH_WORK_STEP();
        xedc_entry *name = &state->names[state->slots[slot] - 1];
        const edecl *seen = &name->own->want;
        if ((seen->uri != NULL) == qualified && u_eq_u(seen->local, seen->local_len, want->local, want->local_len)) {
            return name;
        }
        slot = (slot + 1) & (state->cap - 1);
    }
    state->names[state->name_count] = (xedc_entry){own, NULL, -1, -1};
    state->slots[slot] = ++state->name_count;
    return &state->names[state->name_count - 1];
}

/* Enters every element declaration and particle under its expanded name, and numbers the names declared with more than
   one type: only those can break the constraint. 0 when there is none, -1 with an exception when out of memory. */
static int xsd_edc_names(th_schema *schema, xedc_state *state) {
    Py_ssize_t count = 0;
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        count += schema->xnodes[index].kind == XSD_ELEMENT;
    }
    if (count < 2) {
        return 0;
    }
    state->cap = 8;
    while (state->cap < (size_t)count * 2) {
        state->cap *= 2;
    }
    state->names = xsd_edc_alloc(state, (size_t)count * sizeof(xedc_entry));
    state->slots = xsd_edc_alloc(state, state->cap * sizeof(Py_ssize_t));
    if (state->names == NULL || state->slots == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;                                      /* GCOVR_EXCL_LINE */
    }
    memset(state->slots, 0, state->cap * sizeof(Py_ssize_t));
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        const xnode *own = &schema->xnodes[index];
        if (own->kind != XSD_ELEMENT) {
            continue;
        }
        xedc_entry *name = xsd_edc_name(state, own);
        if (name->name < 0 && name->own != own) {
            const xedc_entry first = xsd_edc_entry(schema, name->own), entry = xsd_edc_entry(schema, own);
            if (!xsd_edc_same(&first, &entry)) {
                name->name = state->ambiguous++;
            }
        }
    }
    return state->ambiguous;
}

/* Places an entry in the gather under way; -1 with an exception when one of its name disagrees. */
static int xsd_edc_add(xedc_state *state, Py_ssize_t *count, const xedc_entry *entry) {
    TH_WORK_STEP();
    xedc_mark *mark = &state->marks[entry->name];
    if (mark->visit != state->visit) {
        *mark = (xedc_mark){state->visit, *count};
        state->scratch[(*count)++] = *entry;
        return 0;
    }
    return xsd_edc_same(&state->scratch[mark->at], entry) ? 0 : xsd_edc_conflict(entry);
}

/* The gathered entries as a table of their own, sorted by name; NULL with an exception when out of memory. */
static xedc_table *xsd_edc_keep(xedc_state *state, Py_ssize_t count) {
    xedc_table *table = xsd_edc_alloc(state, sizeof(xedc_table));
    xedc_entry *items = xsd_edc_alloc(state, (size_t)count * sizeof(xedc_entry));
    if (table == NULL || items == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return NULL;                      /* GCOVR_EXCL_LINE */
    }
    memcpy(items, state->scratch, (size_t)count * sizeof(xedc_entry));
    qsort(items, (size_t)count, sizeof(xedc_entry), xsd_edc_order);
    *table = (xedc_table){items, count, 0, state->tables++};
    return table;
}

static const xedc_table XEDC_NO_ENTRIES = {NULL, 0, 0, -1};

/* The table of a global declaration a particle refers to: its own entry and those of its substitution group's members,
   for each whose name is declared with more than one type; built once per declaration. Each is a distinct global
   declaration, so no two share a name. NULL with an exception when out of memory. */
static const xedc_table *xsd_edc_particle(th_schema *schema, xedc_state *state, const xnode *own) {
    xedc_node *node = xsd_edc_node(schema, state, own->want.decl);
    if (node->particle != NULL) {
        return node->particle;
    }
    state->visit++;
    Py_ssize_t count = 0;
    const xedc_entry *name = xsd_edc_name(state, own);
    if (name->name >= 0) {
        xedc_entry entry = xsd_edc_entry(schema, own);
        entry.name = name->name;
        (void)xsd_edc_add(state, &count, &entry);
    }
    for (const xedc_member *member = node->members; member != NULL; member = member->next) {
        (void)xsd_edc_add(state, &count, &member->entry);
    }
    xsd_edc_spend(state, count);
    if (count == 0) {
        node->particle = (xedc_table *)&XEDC_NO_ENTRIES;
    } else if ((node->particle = xsd_edc_keep(state, count)) == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM */
        return NULL;                                                    /* GCOVR_EXCL_LINE */
    }
    return node->particle;
}

/* The memo slot of two tables: theirs once they are known to agree, else the empty slot that would take them. The memo
   is never more than half full, so a probe always ends. */
static xedc_pair *xsd_edc_slot(xedc_state *state, const xedc_table *left, const xedc_table *right) {
    const xedc_table *low = left->id < right->id ? left : right, *high = low == left ? right : left;
    size_t slot =
        (size_t)(((uint64_t)low->id * UINT64_C(0x9E3779B97F4A7C15)) ^ (uint64_t)high->id) & (state->pair_cap - 1);
    while (state->pairs[slot].low != NULL && (state->pairs[slot].low != low || state->pairs[slot].high != high)) {
        TH_WORK_STEP();
        slot = (slot + 1) & (state->pair_cap - 1);
    }
    return &state->pairs[slot];
}

/* Records that two tables agree, while the memo has room. */
static void xsd_edc_remember(xedc_state *state, const xedc_table *left, const xedc_table *right) {
    xedc_pair *pair = xsd_edc_slot(state, left, right);
    if (pair->low == NULL && (state->pair_count + 1) * 2 <= state->pair_cap) {
        state->pair_count++;
        *pair = (xedc_pair){left->id < right->id ? left : right, left->id < right->id ? right : left};
    }
}

/* Compares two tables once per pair, looking up each entry of the smaller in the larger. */
static int xsd_edc_compare(xedc_state *state, const xedc_table *left, const xedc_table *right) {
    if (xsd_edc_slot(state, left, right)->low != NULL) {
        return 0;
    }
    const xedc_table *small = left->count < right->count ? left : right, *large = small == left ? right : left;
    xsd_edc_spend(state, small->count);
    for (Py_ssize_t index = 0; index < small->count; index++) {
        const xedc_entry *found =
            bsearch(&small->items[index], large->items, (size_t)large->count, sizeof(xedc_entry), xsd_edc_order);
        if (found != NULL && !xsd_edc_same(found, &small->items[index])) {
            return xsd_edc_conflict(&small->items[index]);
        }
    }
    xsd_edc_remember(state, left, right);
    return 0;
}

/* Adds a table to the gather of a definition, once. */
static void xsd_edc_take(xedc_state *state, Py_ssize_t *count, xedc_table *table) {
    if (table->count > 0 && table->visit != state->visit) {
        table->visit = state->visit;
        state->gather[(*count)++] = table;
    }
}

/* Adds the tables of a definition's set to the gather, once per set. */
static void xsd_edc_take_set(xedc_state *state, Py_ssize_t *count, xedc_node *node) {
    if (node->taken == state->visit) {
        return;
    }
    node->taken = state->visit;
    xsd_edc_spend(state, node->set->count);
    for (Py_ssize_t index = 0; index < node->set->count; index++) {
        xsd_edc_take(state, count, node->set->tables[index]);
    }
}

/* The node after `node` in a walk of the particles `root` states itself: it enters model groups only, so neither the
   definition a group ref names nor the type of a local declaration is walked here. */
static th_node *xsd_edc_next(const th_node *root, th_node *node, int descend) {
    if (descend && node->first_child != NULL) {
        return node->first_child;
    }
    while (node->next_sibling == NULL) {
        node = node->parent;
        if (node == root) {
            return NULL;
        }
    }
    return node->next_sibling;
}

/* The kind of a node a walk meets, XSD_CHILD_KINDS for text, a foreign element and a particle that occurs at most zero
   times, which §3.3.2, §3.7.2 and §3.8.2 make no component at all. */
static int xsd_edc_kind(th_schema *schema, th_node *node) {
    if (node->type != TH_NODE_ELEMENT) {
        return XSD_CHILD_KINDS;
    }
    const xnode *own = xsd_xnode(schema, schema_node_qname(schema, node));
    return own->kind >= XSD_SEQUENCE && own->kind <= XSD_ELEMENT && own->maximum == 0 ? XSD_CHILD_KINDS : own->kind;
}

/* Where a definition states its particles: a group definition and a complexType without complexContent hold them, a
   complexContent derivation holds them for its type, and an extension adds those of its base type (§3.4.2). */
static th_node *xsd_edc_root(th_schema *schema, th_node *definition, th_node **base) {
    th_node *content = xsd_child(schema, definition, XSD_COMPLEX_CONTENT);
    if (content == NULL) {
        return definition;
    }
    th_node *extension = xsd_child(schema, content, XSD_EXTENSION);
    if (extension == NULL) {
        return xsd_child(schema, content, XSD_RESTRICTION);
    }
    *base = xsd_xnode(schema, schema_node_qname(schema, extension))->reference;
    return extension;
}

/* Whether comparing the gathered tables pair by pair costs less than placing all `entries` of them: a pair costs a
   probe of the memo, and the smaller table's entries unless an earlier definition compared the two. */
static int xsd_edc_by_pairs(xedc_state *state, Py_ssize_t count, int64_t entries) {
    int64_t cost = 0;
    for (Py_ssize_t index = 0; index < count && cost <= entries; index++) {
        for (Py_ssize_t other = index + 1; other < count && cost <= entries; other++) {
            const int seen = xsd_edc_slot(state, state->gather[index], state->gather[other])->low != NULL;
            cost += 1 + (seen ? 0 : Py_MIN(state->gather[index]->count, state->gather[other]->count));
        }
    }
    return cost <= entries;
}

/* Checks that the gathered tables agree, as each agrees within itself: each two of them must. Comparing a pair costs
   the smaller table, once per pair however many definitions meet both, which keeps many definitions meeting the same
   large tables linear; when that costs more, every entry is placed instead. */
static int xsd_edc_agree(xedc_state *state, Py_ssize_t count) {
    int64_t entries = 0;
    for (Py_ssize_t index = 0; index < count; index++) {
        entries += state->gather[index]->count;
    }
    const int64_t pairs = (int64_t)count * (count - 1) / 2;
    xsd_edc_spend(state, Py_MIN(pairs, entries));
    if (pairs < entries && xsd_edc_by_pairs(state, count, entries)) {
        for (Py_ssize_t index = 0; index < count; index++) {
            for (Py_ssize_t other = index + 1; other < count; other++) {
                if (xsd_edc_compare(state, state->gather[index], state->gather[other]) < 0) {
                    return -1;
                }
            }
        }
        return 0;
    }
    xsd_edc_spend(state, entries);
    state->visit++;
    Py_ssize_t placed = 0;
    for (Py_ssize_t index = 0; index < count; index++) {
        for (Py_ssize_t item = 0; item < state->gather[index]->count; item++) {
            if (xsd_edc_add(state, &placed, &state->gather[index]->items[item]) < 0) {
                return -1;
            }
        }
    }
    /* every two of these tables agree now, so a later definition meeting them probes the memo instead */
    for (Py_ssize_t index = 0; pairs < entries && index < count; index++) {
        for (Py_ssize_t other = index + 1; other < count; other++) {
            xsd_edc_remember(state, state->gather[index], state->gather[other]);
        }
    }
    return 0;
}

static const xedc_set *xsd_edc_set(th_schema *schema, xedc_state *state, th_node *definition);

/* Whether a set holds exactly the `count` gathered tables: the gather stamped each of them, and holds no table twice.
 */
static int xsd_edc_holds(const xedc_state *state, const xedc_set *set, Py_ssize_t count) {
    if (set->count != count) {
        return 0;
    }
    Py_ssize_t index = 0;
    while (index < count && set->tables[index]->visit == state->visit) {
        index++;
    }
    return index == count;
}

/* The memo slot of the gathered tables: the set of an earlier definition that met exactly these, else the empty slot
   that takes them. */
static const xedc_set **xsd_edc_seen(xedc_state *state, Py_ssize_t count) {
    uint64_t hash = (uint64_t)count;
    for (Py_ssize_t index = 0; index < count; index++) {
        hash += ((uint64_t)state->gather[index]->id + 1) * UINT64_C(0x9E3779B97F4A7C15);
    }
    for (size_t slot = (size_t)(hash ^ (hash >> 29)) & (state->seen_cap - 1);;
         slot = (slot + 1) & (state->seen_cap - 1)) {
        TH_WORK_STEP();
        const xedc_set **seen = &state->seen[slot];
        if (*seen == NULL || xsd_edc_holds(state, *seen, count)) {
            return seen;
        }
    }
}

/* Checks a definition whose particles the walk in xsd_edc_set has measured: its own entries become a table, and with
   the tables of the definitions and global declarations it refers to, each two must agree. A definition a group ref or
   an extension names keeps the list of its tables, entries shared rather than copied. */
static const xedc_set *xsd_edc_gather(th_schema *schema, xedc_state *state, th_node *root, th_node *base, int keep) {
    state->visit++;
    Py_ssize_t own = 0;
    int descend = 0;
    for (th_node *node = root->first_child; node != NULL; node = xsd_edc_next(root, node, descend)) {
        const int kind = xsd_edc_kind(schema, node);
        descend = XEDC_MODEL_GROUPS[kind];
        if (kind != XSD_ELEMENT) {
            continue;
        }
        const xnode *particle = xsd_xnode(schema, schema_node_qname(schema, node));
        const xedc_entry *name = xsd_edc_name(state, particle);
        if (particle->want.decl == node && name->name >= 0) {
            xedc_entry entry = xsd_edc_entry(schema, particle);
            entry.name = name->name;
            if (xsd_edc_add(state, &own, &entry) < 0) {
                return NULL;
            }
        }
    }
    xedc_table *mine = own > 0 ? xsd_edc_keep(state, own) : (xedc_table *)&XEDC_NO_ENTRIES;
    if (mine == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return NULL;    /* GCOVR_EXCL_LINE */
    }
    state->visit++;
    Py_ssize_t count = 0;
    xsd_edc_take(state, &count, mine);
    if (base != NULL) {
        xsd_edc_take_set(state, &count, xsd_edc_node(schema, state, base));
    }
    descend = 0;
    for (th_node *node = root->first_child; node != NULL; node = xsd_edc_next(root, node, descend)) {
        const int kind = xsd_edc_kind(schema, node);
        descend = XEDC_MODEL_GROUPS[kind];
        if (kind == XSD_GROUP) {
            xsd_edc_take_set(state, &count, xsd_edc_node(schema, state, xsd_group_target(schema, node)));
        } else if (kind == XSD_ELEMENT) {
            const xnode *particle = xsd_xnode(schema, schema_node_qname(schema, node));
            if (particle->want.decl != node) {
                xsd_edc_take(state, &count, xsd_edc_node(schema, state, particle->want.decl)->particle);
            }
        }
    }
    if (count < 2 && !keep) {
        return &XEDC_CHECKED;
    }
    const xedc_set **seen = xsd_edc_seen(state, count);
    if (*seen != NULL) {
        return keep ? *seen : &XEDC_CHECKED;
    }
    if (xsd_edc_agree(state, count) < 0) {
        return NULL;
    }
    xedc_set *set = xsd_edc_alloc(state, sizeof(xedc_set));
    xedc_table **tables = xsd_edc_alloc(state, (size_t)count * sizeof(xedc_table *));
    if (set == NULL || tables == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return NULL;                     /* GCOVR_EXCL_LINE */
    }
    memcpy(tables, state->gather, (size_t)count * sizeof(xedc_table *));
    *set = (xedc_set){tables, count};
    *seen = set;
    return keep ? set : &XEDC_CHECKED;
}

/* The entries a group definition or complexType reaches, each definition checked once: the definitions and global
   declarations it refers to are measured first. Group and base chains are bounded by xsd_check_chains, so the
   recursion is too. NULL with an exception set when two entries disagree, the check overspends or memory runs out. */
static const xedc_set *xsd_edc_set(th_schema *schema, xedc_state *state, th_node *definition) {
    xedc_node *node = xsd_edc_node(schema, state, definition);
    if (node->set != NULL) {
        return node->set;
    }
    th_node *base = NULL;
    th_node *root = xsd_edc_root(schema, definition, &base);
    if (base != NULL && xsd_edc_set(schema, state, base) == NULL) {
        return NULL;
    }
    int descend = 0;
    for (th_node *child = root->first_child; child != NULL; child = xsd_edc_next(root, child, descend)) {
        TH_WORK_STEP();
        const int kind = xsd_edc_kind(schema, child);
        descend = XEDC_MODEL_GROUPS[kind];
        if (kind == XSD_GROUP) {
            if (xsd_edc_set(schema, state, xsd_group_target(schema, child)) == NULL) {
                return NULL;
            }
        } else if (kind == XSD_ELEMENT) {
            const xnode *particle = xsd_xnode(schema, schema_node_qname(schema, child));
            th_node *anonymous = xsd_child(schema, child, XSD_COMPLEX_TYPE);
            if (anonymous != NULL) {
                state->pending[state->pending_count++] = anonymous;
            }
            const xedc_table *referred =
                particle->want.decl == child ? &XEDC_NO_ENTRIES : xsd_edc_particle(schema, state, particle);
            if (referred == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return NULL;        /* GCOVR_EXCL_LINE */
            }
        }
    }
    node->set = xsd_edc_gather(schema, state, root, base, node->referenced);
    if (node->set != NULL && state->steps < 0) {
        PyErr_Format(PyExc_ValueError,
                     "content models meet element declarations in more than %lld combinations to check that each name "
                     "has one type; reference fewer groups or substitution groups from each content model",
                     (long long)state->limit);
        return NULL;
    }
    return node->set;
}

/* Builds each head's substitution group: the elements whose chain reaches it and that may stand in for it, abstract
   ones excepted (§3.3.6), for each whose name is declared with more than one type. */
static int xsd_edc_members(th_schema *schema, xedc_state *state) {
    for (Py_ssize_t index = 0; index < schema->elements.len; index++) {
        const xnode *member = xsd_xnode(schema, schema_node_qname(schema, schema->elements.items[index].node));
        const xedc_entry *name = xsd_edc_name(state, member);
        if (member->abstract || name->name < 0) {
            continue;
        }
        int up = 1;
        for (th_node *head = member->head; head != NULL;
             head = xsd_xnode(schema, schema_node_qname(schema, head))->head) {
            TH_WORK_STEP();
            if (xsd_stands_in(schema, member, up++)) {
                xedc_member *link = xsd_edc_alloc(state, sizeof(xedc_member));
                if (link == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                    return -1;      /* GCOVR_EXCL_LINE */
                }
                xedc_node *at = xsd_edc_node(schema, state, head);
                link->entry = xsd_edc_entry(schema, member);
                link->entry.name = name->name;
                link->next = at->members;
                at->members = link;
            }
        }
    }
    return 0;
}

/* Checks every group definition and complexType content of the schema once all are known. */
static int xsd_edc_check(th_schema *schema, xedc_state *state) {
    const size_t nodes = (size_t)schema->sqname_count;
    state->limit = TH_XSD_MAX_CONSISTENT_STEPS(nodes);
    state->steps = state->limit;
    state->pair_cap = 8;
    while (state->pair_cap < nodes * 2) {
        state->pair_cap *= 2;
    }
    state->nodes = xsd_edc_alloc(state, nodes * sizeof(xedc_node));
    state->pending = xsd_edc_alloc(state, nodes * sizeof(th_node *));
    state->gather = xsd_edc_alloc(state, nodes * sizeof(xedc_table *));
    state->marks = xsd_edc_alloc(state, (size_t)state->ambiguous * sizeof(xedc_mark));
    state->scratch = xsd_edc_alloc(state, (size_t)state->ambiguous * sizeof(xedc_entry));
    state->pairs = xsd_edc_alloc(state, state->pair_cap * sizeof(xedc_pair));
    state->seen_cap = state->pair_cap;
    state->seen = xsd_edc_alloc(state, state->seen_cap * sizeof(const xedc_set *));
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (!state->nodes || !state->pending || !state->gather || !state->marks || !state->scratch || !state->pairs ||
        !state->seen) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    memset(state->nodes, 0, nodes * sizeof(xedc_node));
    memset(state->marks, 0, (size_t)state->ambiguous * sizeof(xedc_mark));
    memset(state->pairs, 0, state->pair_cap * sizeof(xedc_pair));
    memset(state->seen, 0, state->seen_cap * sizeof(const xedc_set *));
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        const xnode *own = &schema->xnodes[index];
        if ((own->kind == XSD_GROUP || own->kind == XSD_EXTENSION) && own->reference != NULL) {
            xsd_edc_node(schema, state, own->reference)->referenced = 1;
        }
    }
    if (xsd_edc_members(schema, state) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;                            /* GCOVR_EXCL_LINE */
    }
    for (th_node *child = schema->root->first_child; child != NULL; child = child->next_sibling) {
        const int kind = xsd_edc_kind(schema, child);
        th_node *definition = kind == XSD_ELEMENT ? xsd_child(schema, child, XSD_COMPLEX_TYPE)
                              : kind == XSD_GROUP || kind == XSD_COMPLEX_TYPE ? child
                                                                              : NULL;
        if (definition != NULL && xsd_edc_set(schema, state, definition) == NULL) {
            return -1;
        }
    }
    while (state->pending_count > 0) {
        if (xsd_edc_set(schema, state, state->pending[--state->pending_count]) == NULL) {
            return -1;
        }
    }
    return 0;
}

/* Checks Element Declarations Consistent on every group definition and complexType content of the schema: a
   definition's entries hold those of every model group within it, so no model group needs a check of its own. Only
   names declared with more than one type are kept, so a schema with none costs one pass over its declarations, and the
   check keeps nothing once it ends. Runs once the types and substitution groups are built. */
static int xsd_check_consistent(th_schema *schema) {
    xedc_state state = {0};
    int result = xsd_edc_names(schema, &state);
    if (result > 0) {
        result = xsd_edc_check(schema, &state);
    }
    arena_free(&state.mem);
    return result;
}

/* ---- Unique Particle Attribution ---- */

/* XSD 1.0 §3.8.6 Unique Particle Attribution (cos-nonambig): after any prefix of a sequence of children, the particle
   that takes the next child must follow from the child's name alone. The check follows Appendix H: a content model is
   read as a Glushkov automaton whose states are the particles that took the last child, and no state may lead by one
   name to two different particles. A counted particle is read as unrolled into copies, and copies of one particle are
   that particle, so `(a{2,3}, a?)` is ambiguous after the second `a` while `(a{2}, a?)` is not. An element particle
   takes its declaration's name and, for a global one, the names of the substitution group members that may stand in
   for it; a wildcard takes the names of its namespaces.

   Each state is checked as the walk builds it, right to left: what may follow a particle is the start of what follows
   it, and the names already there sit in one table with an undo log, so a sequence of optional particles costs one
   probe per particle rather than one per pair. A group definition and an extended type are walked once: a reference
   uses their start and their tail, the particles that may meet the end of the definition, kept as shared tables. */

enum { XUPA_ELEMENT = 1, XUPA_WILD, XUPA_TABLE, XUPA_END, XUPA_LIMIT, XUPA_LINK, XUPA_URI, XUPA_SHOWN };

/* What a clash names: the element two particles can take, or the two wildcards that can take one namespace. */
typedef struct {
    const edecl *name;
    th_node *wilds[2];
} xupa_clash;

/* Tables smaller than this are copied into the one a definition builds and join a state as their entries; larger ones
   are shared by reference. */
#define XUPA_SHARED_TABLE 32
/* Up to this many tables visible, an element name is looked up in each; past it, in the tables that hold the name. */
#define XUPA_SCANNED_TABLES 8

/* The chains that index a state's wildcards by what two wildcards may share: one for open wildcards, one per namespace
   an element name sits in, one for closed wildcards that list a namespace outside the target one. A namespace such a
   wildcard lists is linked into the hash slot chain of element names, as an XUPA_URI entry, and a table the state took,
   whole or as its entries, into a chain of its own, as the table's entry or an XUPA_SHOWN entry. */
enum {
    XUPA_OPEN_LINK,
    XUPA_SPACE_LINK,
    XUPA_LISTED_LINK = XUPA_SPACE_LINK + 2,
    XUPA_TABLE_SPACE_LINK, /* tables holding a wildcard that admits each namespace an element name sits in */
    XUPA_WILD_TABLE_LINK = XUPA_TABLE_SPACE_LINK + 2, /* tables holding a wildcard */
    XUPA_LINKS
};

/* A name a table holds and the particle that takes it; NULL in a substitution group's table, whose names belong to
   the element particle that refers to the head. */
typedef struct {
    uint64_t hash;
    const edecl *name;
    th_node *particle;
} xupa_entry;

/* A namespace that closed wildcards of a table list, and two of them: a wildcard asks whether another lists it. */
typedef struct {
    uint64_t hash;
    const named_node *uri;
    th_node *wilds[2];
} xupa_uri;

/* Names and wildcards that may meet in one state, sorted by hash and shared by reference. */
typedef struct {
    const xupa_entry *items;
    Py_ssize_t count;
    th_node *const *wilds;
    Py_ssize_t wild_count;
    const edecl *spaced[2]; /* a name it holds in no namespace and one in the target namespace, else NULL */
    int id;
    const xnode *head; /* the head of a substitution group's table */
    /* two of its open wildcards, two that admit each namespace an element name sits in, two closed ones that list a
       namespace outside the target one, and the namespaces those list: a wildcard meets the table if one that is not
       itself shares one with it */
    th_node *open[2], *spaced_wilds[2][2], *listed[2];
    const xupa_uri *uris;
    Py_ssize_t uri_count;
} xupa_table;

/* What a content model may take next: an element particle by its name, a wildcard, or a table of names, whose particle
   is `particle` when set and each entry's own otherwise. */
typedef struct {
    int kind;
    th_node *particle;
    const edecl *name;
    uint64_t hash;
    const xupa_table *table;
} xupa_item;

/* The particles a particle may start with, once computed. */
typedef struct {
    const xupa_item *items;
    Py_ssize_t count;
    int nullable; /* it may take nothing */
    int empty;    /* its term may take nothing, whatever its minOccurs */
    int done;
    int complete; /* its term takes some sequence of children: an empty xs:choice takes none, not even the empty one */
    int passable; /* the particle takes some sequence, so what follows it can be reached */
} xupa_first;

/* What a reference to a group definition, or an extension of a type, needs of it. */
typedef struct {
    const xupa_item *first, *tail;
    Py_ssize_t first_count, tail_count;
    int nullable, passable;
    int conflict; /* a state inside it is ambiguous: the kind of the clash, else 0 */
    xupa_clash clash;
    int built;
    int frozen;           /* first and tail are built: a type's are only once an extension names it as its base */
    int unchecked;        /* it, or a group or base it uses, ran out of its allowance, so it compiles unchecked */
    unsigned counted : 1; /* a particle it reaches, through its groups and base too, tells its rounds apart */
    unsigned refs : 2;    /* the group references it reaches, through its groups and base too, counted up to two */
} xupa_summary;

/* An entry of the state under construction, with the entry its chain had before it: the same hash slot for a name, the
   previous wildcard, table or name of the namespace. */
typedef struct {
    xupa_item item;
    Py_ssize_t prev, space_prev;
    size_t slot;
    const named_node *uri; /* the namespace a link of a listed namespace stands for */
    Py_ssize_t tables;     /* the tables taken whole up to and with this entry */
} xupa_log;

/* Two tables compared: whether they share a name, and whether they share one under different particles. */
typedef struct {
    const xupa_table *low, *high;
    const edecl *shared; /* a name both hold, else NULL */
    unsigned char seen, differ;
} xupa_pair;

/* A model group the walk is inside: the child it is at and how to undo what it added. */
typedef struct {
    th_node *node;
    Py_ssize_t index, mark, floor;
    Py_ssize_t start; /* the children past one that takes no sequence are never reached, so the walk starts before */
    Py_ssize_t inner; /* the floor the child being walked started from */
} xupa_frame;

/* The entries a counted particle's next round starts with, placed over what follows the particle without meeting it:
   the last round meets what follows and the others the next round, never both. */
typedef struct {
    Py_ssize_t start, end;
} xupa_rounds;

/* A table that holds a name and the entry it holds it in, chained by the name's hash slot: the tables an element name
   meets are found without visiting every table visible. */
typedef struct xupa_holder {
    const xupa_table *table;
    const xupa_entry *entry;
    struct xupa_holder *next;
} xupa_holder;

/* A particle of the model the search reads, with its group references and its base's content in place. */
typedef struct {
    const xupa_first *first;              /* what an element particle or a wildcard takes; NULL for a model group */
    th_node *particle;                    /* the element particle or wildcard */
    Py_ssize_t parent, child, last, next; /* -1 for none */
    int64_t minimum, maximum;             /* maximum -1 for unbounded */
    int64_t rounds; /* the rounds its configurations tell apart: past minOccurs, an unbounded count
                       has one more that repeats */
    int64_t chain;  /* the most rounds a particle tells apart from it up to the nearest repeat
                       that can start and end with it, -1 when none can */
    int counter;    /* where its round sits in a configuration, -1 when it has one round */
    int depth;      /* the rounds a configuration of a particle under it holds */
    int hard;       /* the children of a sequence that take some child */
    unsigned char sequence, empty, nullable;
} xupa_occ;

/* A configuration: a particle of the model and the round each counted particle around it is in. The hash comes first,
   as in xupa_set, so one index serves both. */
typedef struct {
    uint64_t hash;
    Py_ssize_t occ, values;
    int visited;
} xupa_config;

/* A state that several configurations of one particle reach: they are members[start .. start + count), sorted. */
typedef struct {
    uint64_t hash;
    Py_ssize_t start, count;
} xupa_set;

/* A particle whose starting configurations are being listed, in rounds round to last, and the child reached. */
typedef struct {
    Py_ssize_t occ, child;
    int64_t round, last;
} xupa_span;

/* A configuration reached, with its particle, so those of one particle sort together. */
typedef struct {
    size_t particle;
    Py_ssize_t config;
} xupa_pick;

/* An open-addressing index of configurations or states by hash. */
typedef struct {
    Py_ssize_t *slots;
    Py_ssize_t cap;
} xupa_index;

/* What the search of one model builds, in an arena of its own that the search frees when it ends. */
typedef struct {
    arena mem;
    xupa_occ *occs;
    Py_ssize_t occ_count, occ_cap;
    xupa_config *configs;
    Py_ssize_t config_count, config_cap;
    int64_t *values; /* the rounds of each configuration */
    Py_ssize_t value_count, value_cap;
    xupa_index config_index, set_index;
    xupa_set *sets;
    Py_ssize_t set_count, set_cap;
    Py_ssize_t *members;
    Py_ssize_t member_count, member_cap;
    Py_ssize_t *todo; /* states to visit: a configuration's index times two, or a set's times two plus one */
    Py_ssize_t todo_count, todo_cap;
    xupa_pick *picks;
    Py_ssize_t pick_count, pick_cap;
    xupa_span *spans;
    Py_ssize_t span_cap;
    int64_t *now; /* the rounds of the configuration being built */
    Py_ssize_t now_cap;
    th_node **stack;   /* the particles and definitions the model is built from */
    Py_ssize_t *below; /* the particle each entry of stack goes under */
    Py_ssize_t stack_cap, below_cap;
    int repeated; /* two group references put one particle in the model twice */
} xupa_search;

/* What the allowances charge for an item: its size on a 64-bit build. A 32-bit build, whose pointers, Py_ssize_t and
   size_t are half as wide, is charged the same and so checks, refuses and gives up on the same schemas; its items are
   no larger, so the charge still bounds the memory the check takes. */
#define XUPA_WORD_BYTES 8
#define XUPA_ENTRY_BYTES 24
#define XUPA_URI_BYTES 32
#define XUPA_TABLE_BYTES 144
#define XUPA_ITEM_BYTES 40
#define XUPA_LOG_BYTES 80
#define XUPA_PAIR_BYTES 32
#define XUPA_FRAME_BYTES 48
#define XUPA_ROUNDS_BYTES 16
#define XUPA_HOLDER_BYTES 24
#define XUPA_OCC_BYTES 96
#define XUPA_CONFIG_BYTES 32
#define XUPA_SET_BYTES 24
#define XUPA_SPAN_BYTES 32
#define XUPA_PICK_BYTES 16
#define XUPA_CHARGES(type, bytes) (sizeof(type) <= (bytes) && (sizeof(void *) != 8 || sizeof(type) == (bytes)))
_Static_assert(XUPA_CHARGES(Py_ssize_t, XUPA_WORD_BYTES) && XUPA_CHARGES(th_node *, XUPA_WORD_BYTES) &&
                   XUPA_CHARGES(int64_t, XUPA_WORD_BYTES) && XUPA_CHARGES(xupa_entry, XUPA_ENTRY_BYTES) &&
                   XUPA_CHARGES(xupa_uri, XUPA_URI_BYTES) && XUPA_CHARGES(xupa_table, XUPA_TABLE_BYTES) &&
                   XUPA_CHARGES(xupa_item, XUPA_ITEM_BYTES) && XUPA_CHARGES(xupa_log, XUPA_LOG_BYTES) &&
                   XUPA_CHARGES(xupa_pair, XUPA_PAIR_BYTES) && XUPA_CHARGES(xupa_frame, XUPA_FRAME_BYTES) &&
                   XUPA_CHARGES(xupa_rounds, XUPA_ROUNDS_BYTES) && XUPA_CHARGES(xupa_holder, XUPA_HOLDER_BYTES) &&
                   XUPA_CHARGES(xupa_occ, XUPA_OCC_BYTES) && XUPA_CHARGES(xupa_config, XUPA_CONFIG_BYTES) &&
                   XUPA_CHARGES(xupa_set, XUPA_SET_BYTES) && XUPA_CHARGES(xupa_span, XUPA_SPAN_BYTES) &&
                   XUPA_CHARGES(xupa_pick, XUPA_PICK_BYTES),
               "an allowance charge is an item's 64-bit size and no less than its size here");

typedef struct {
    arena mem;                 /* everything the check builds, freed when it ends */
    th_node *subject;          /* the complexType under check, which an error names */
    xupa_first *firsts;        /* by xnodes index */
    xupa_summary *summaries;   /* group definitions and complexTypes, by xnodes index */
    const xupa_table **groups; /* a head's substitution group, by xnodes index */
    xnode **forest;            /* the global elements by their place in the substitution group forest */
    xupa_log *log;
    Py_ssize_t top, cap, floor;
    Py_ssize_t *slots;
    size_t slot_cap;
    xupa_holder **holders; /* by hash slot, the tables a state may take whole */
    Py_ssize_t table_top, space_top[2];
    Py_ssize_t links[XUPA_LINKS]; /* the latest link of each chain of wildcards and of tables holding them */
    Py_ssize_t *shown;            /* the latest entry that took each table, whole or as its entries, by table id */
    Py_ssize_t shown_cap;
    unsigned char *marks; /* wildcards a table under construction holds already, by xnodes index */
    xupa_item *tail;
    Py_ssize_t tail_count, tail_cap;
    xupa_frame *frames; /* the walk's model groups */
    Py_ssize_t frame_cap;
    xupa_frame *trail; /* the particles whose first items are being computed */
    Py_ssize_t trail_cap;
    xupa_rounds *rounds; /* the next rounds visible, in log order */
    Py_ssize_t round_count, round_cap;
    Py_ssize_t ceiling; /* a query sees the entries below it only */
    Py_ssize_t unmet;   /* where the entries a query relied on start to meet nothing below them, else -1 */
    int recording;      /* the walk of a definition gathers its tail */
    xupa_pair *pairs;
    size_t pair_cap, pair_count;
    th_node **pending; /* complexTypes of local declarations, checked after the walk that met them */
    Py_ssize_t pending_count;
    int conflict;
    xupa_clash clash;
    int tables;
    int64_t steps, bytes;             /* left to the model being checked */
    int64_t total_steps, total_bytes; /* left to the whole check */
    int model_overspent;              /* the model being checked ran out of its allowance */
    int overspent;                    /* the whole check ran out of its allowance and stops */
    xupa_search search;
    int64_t search_steps; /* left to the searches of the whole check */
    th_node **referred; /* the group definitions the definition being walked refers to; then the reuse check's queue */
    Py_ssize_t referred_count, referred_cap;
    th_node ***lists; /* by xnodes index, the group definitions a definition's own particles refer to, then NULL; set
                         up at the first reference */
    int *visits;      /* by xnodes index, the last walk that met a group definition or a particle */
    int walk;
    unsigned counted; /* the definition being walked reaches a particle that tells its rounds apart */
    unsigned refs;    /* the group references the definition being walked reaches, counted up to two */
} xupa_state;

/* The allowance of a model whose particles are not counted yet. */
#define XUPA_UNCOUNTED (INT64_MAX / 4)

static const edecl XUPA_NO_NAME = {NULL, 0, NULL, 0, NULL};
/* The particle of a table entry whose name several particles take. */
static th_node XUPA_MANY;

/* Who pays for an allocation: the model being checked and the whole check, only the whole check for what the first
   model to need it builds for all, or no one for the growth of an array its entries paid for ahead. */
enum { XUPA_MODEL, XUPA_SHARED, XUPA_PREPAID };

/* Charges `size` bytes to `payer`. A charge past an allowance refuses nothing, so the walk stays sound, and the next
   allocation the allowance refuses marks it spent. */
static void xsd_upa_charge(xupa_state *state, int64_t size, int payer) {
    if (payer == XUPA_MODEL) {
        state->bytes -= size;
    }
    if (payer != XUPA_PREPAID) {
        state->total_bytes -= size;
    }
}

/* Takes `size` bytes from the arena for `payer`, charging it `charge`, their size on a 64-bit build; NULL when the
   model or the whole check has too little of its allowance left, which marks it spent. */
static void *xsd_upa_take(xupa_state *state, size_t size, int64_t charge, int payer) {
    if (payer == XUPA_MODEL && charge > state->bytes) {
        state->model_overspent = 1;
        return NULL;
    }
    if (payer != XUPA_PREPAID && charge > state->total_bytes) {
        state->overspent = 1;
        return NULL;
    }
    xsd_upa_charge(state, charge, payer);
    void *out = arena_alloc(&state->mem, size);
    if (out == NULL) {    /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
    }
    return out;
}

/* Takes `count` items of `size` bytes for the model being checked, each charged `charge`. */
static void *xsd_upa_alloc(xupa_state *state, Py_ssize_t count, size_t size, int64_t charge) {
    return xsd_upa_take(state, (size_t)count * size, count * charge, XUPA_MODEL);
}

/* Grows an array of the state's arena to hold `need` items of `size` bytes, each charged `charge`, at least
   doubling. */
static int xsd_upa_grow(xupa_state *state, void **items, Py_ssize_t *cap, Py_ssize_t need, size_t size, int64_t charge,
                        int payer) {
    if (need <= *cap) {
        return 0;
    }
    const Py_ssize_t next = Py_MAX(Py_MAX(*cap * 2, need), 64);
    void *grown = xsd_upa_take(state, (size_t)next * size, next * charge, payer);
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    if (*cap > 0) {
        memcpy(grown, *items, (size_t)*cap * size);
    }
    *items = grown;
    *cap = next;
    return 0;
}

static void xsd_upa_spend(xupa_state *state, int64_t cost) {
    TH_WORK_STEPS_ADD(cost);
    state->steps -= cost;
    state->total_steps -= cost;
}

static size_t xsd_upa_index(const th_schema *schema, th_node *node) {
    return (size_t)(xsd_xnode(schema, schema_node_qname(schema, node)) - schema->xnodes);
}

static uint64_t xsd_upa_hash(const edecl *name) {
    const uint64_t space = name->uri_len > 0 ? named_hash(name->uri, name->uri_len) : 0;
    return named_hash(name->local, name->local_len) ^ (space * UINT64_C(0x9E3779B97F4A7C15));
}

static int xsd_upa_same(const edecl *left, const edecl *right) {
    return u_eq_u(left->local, left->local_len, right->local, right->local_len) &
           u_eq_u(left->uri, left->uri_len, right->uri, right->uri_len);
}

/* An element's names sit in no namespace or in the target one, the only two a wildcard is asked about. */
static int xsd_upa_space(const edecl *name) {
    return name->uri_len > 0;
}

static int xsd_upa_admits(const th_schema *schema, th_node *wild, int space) {
    return space ? xsd_wild_admits(schema, wild, schema->target_ns, schema->target_ns_len)
                 : xsd_wild_admits(schema, wild, NULL, 0);
}

/* The namespaces a closed wildcard lists; NULL for an open one, which admits each of them but the target one. */
static const named_vec *xsd_upa_uris(const th_schema *schema, th_node *wild) {
    const xwild *rule = xsd_xnode(schema, schema_node_qname(schema, wild))->wild;
    return rule == NULL || rule->other ? NULL : &rule->names;
}

/* Whether a listed namespace is one that only the wildcards listing it and the open ones admit: the target one is
   asked about as the namespace of an element name. */
static int xsd_upa_foreign(const th_schema *schema, const named_node *uri) {
    return !u_eq_u(uri->name, uri->len, schema->target_ns, schema->target_ns_len);
}

/* The one of two wildcards a table keeps that is not `wild`, or NULL. */
static th_node *xsd_upa_other(th_node *const *pair, th_node *wild) {
    return pair[0] != wild ? pair[0] : pair[1];
}

static void xsd_upa_keep(th_node **pair, th_node *wild) {
    if (pair[0] == NULL) {
        pair[0] = wild;
    } else if (pair[0] != wild && pair[1] == NULL) {
        pair[1] = wild;
    }
}

/* The later of two links, -1 standing for none. */
static Py_ssize_t xsd_upa_later(Py_ssize_t left, Py_ssize_t right) {
    return left > right ? left : right;
}

/* The latest entry of a chain from `at` that lies below the ceiling. */
static Py_ssize_t xsd_upa_under(xupa_state *state, Py_ssize_t at) {
    while (at >= state->ceiling) {
        xsd_upa_spend(state, 1);
        at = state->log[at].prev;
    }
    return at;
}

/* The latest visible link of a chain, or -1. */
static Py_ssize_t xsd_upa_link(xupa_state *state, size_t chain) {
    const Py_ssize_t at = xsd_upa_under(state, state->links[chain]);
    return at >= state->floor ? at : -1;
}

/* Where the next round holding the entry at `at` starts, else -1. A floor never rises into a round, so a query that
   sees the entry sees what lies below the round too. */
static Py_ssize_t xsd_upa_unmet(const xupa_state *state, Py_ssize_t at) {
    Py_ssize_t low = 0, high = state->round_count;
    while (low < high) {
        const Py_ssize_t middle = low + (high - low) / 2;
        if (state->rounds[middle].start <= at) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    const xupa_rounds *rounds = low > 0 ? &state->rounds[low - 1] : NULL;
    return rounds != NULL && at < rounds->end ? rounds->start : -1;
}

/* Notes that a query found its item held by the entry at `at`: an entry of a next round leaves what lies below the
   round unchecked, so xsd_upa_query asks again below it. */
static void xsd_upa_rely(xupa_state *state, Py_ssize_t at) {
    if (state->round_count > 0) {
        const Py_ssize_t start = xsd_upa_unmet(state, at);
        if (start > state->unmet) {
            state->unmet = start;
        }
    }
}

/* The latest visible link of a wildcard listing `uri`, or -1: its hash slot chains the names and namespaces that share
   it. */
static Py_ssize_t xsd_upa_uri_link(xupa_state *state, const named_node *uri, uint64_t hash) {
    Py_ssize_t at = state->slots[hash & (state->slot_cap - 1)];
    while (at >= state->floor && (at >= state->ceiling || state->log[at].item.kind != XUPA_URI ||
                                  !u_eq_u(state->log[at].uri->name, state->log[at].uri->len, uri->name, uri->len))) {
        xsd_upa_spend(state, 1);
        at = state->log[at].prev;
    }
    return at >= state->floor ? at : -1;
}

/* Records the first clash the walk meets; the caller unwinds with -1. */
static int xsd_upa_clash(xupa_state *state, int kind, const edecl *name) {
    state->conflict = kind;
    state->clash = (xupa_clash){name, {NULL, NULL}};
    return -1;
}

static int xsd_upa_wilds_clash(xupa_state *state, th_node *wild, th_node *met) {
    state->conflict = XUPA_WILD;
    state->clash = (xupa_clash){&XUPA_NO_NAME, {wild, met}};
    return -1;
}

/* The entry of `name` in `table`, or NULL. */
static const xupa_entry *xsd_upa_find(xupa_state *state, const xupa_table *table, const edecl *name, uint64_t hash) {
    Py_ssize_t low = 0, high = table->count;
    while (low < high) {
        const Py_ssize_t middle = low + (high - low) / 2;
        if (table->items[middle].hash < hash) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    xsd_upa_spend(state, 1);
    /* GCOVR_EXCL_BR_START: two names whose 64-bit hashes agree cannot be forced */
    while (low < table->count && table->items[low].hash == hash && !xsd_upa_same(table->items[low].name, name)) {
        low++; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    return low < table->count && table->items[low].hash == hash ? &table->items[low] : NULL;
}

/* The entry of `uri` among the namespaces a table's wildcards list, or NULL. */
static const xupa_uri *xsd_upa_find_uri(xupa_state *state, const xupa_table *table, const named_node *uri,
                                        uint64_t hash) {
    Py_ssize_t low = 0, high = table->uri_count;
    while (low < high) {
        const Py_ssize_t middle = low + (high - low) / 2;
        if (table->uris[middle].hash < hash) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    xsd_upa_spend(state, 1);
    /* GCOVR_EXCL_BR_START: two namespaces whose 64-bit hashes agree cannot be forced */
    while (low < table->uri_count && table->uris[low].hash == hash &&
           !u_eq_u(table->uris[low].uri->name, table->uris[low].uri->len, uri->name, uri->len)) {
        low++; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    return low < table->uri_count && table->uris[low].hash == hash ? &table->uris[low] : NULL;
}

/* Whether a visible wildcard or table admits a name of `space`. */
static int xsd_upa_wilds_take(xupa_state *state, int space) {
    return xsd_upa_link(state, XUPA_SPACE_LINK + space) >= 0 || xsd_upa_link(state, XUPA_TABLE_SPACE_LINK + space) >= 0;
}

/* The particle that takes a table entry's name: the element particle that owns the table, else the entry's own. */
static th_node *xsd_upa_taker(const xupa_entry *entry, th_node *owner) {
    return owner != NULL ? owner : entry->particle;
}

/* The tables visible in the state, taken whole. */
static Py_ssize_t xsd_upa_visible_tables(const xupa_state *state) {
    if (state->top <= state->floor) {
        return 0;
    }
    return state->log[state->top - 1].tables - (state->floor > 0 ? state->log[state->floor - 1].tables : 0);
}

/* The entry of `name` in a visible table and the log entry of the table, or NULL: each visible table is probed while
   they are few, or when a query asks again below a round, where a table's latest showing may lie in the round; else the
   tables that hold the name are. */
static const xupa_entry *xsd_upa_held(xupa_state *state, const edecl *name, uint64_t hash, Py_ssize_t *taken) {
    if (state->ceiling < PY_SSIZE_T_MAX || xsd_upa_visible_tables(state) <= XUPA_SCANNED_TABLES) {
        for (Py_ssize_t at = xsd_upa_under(state, state->table_top); at >= state->floor; at = state->log[at].prev) {
            const xupa_entry *entry = xsd_upa_find(state, state->log[at].item.table, name, hash);
            if (entry != NULL) {
                *taken = at;
                return entry;
            }
        }
        return NULL;
    }
    for (const xupa_holder *holder = state->holders[hash & (state->slot_cap - 1)]; holder != NULL;
         holder = holder->next) {
        xsd_upa_spend(state, 1);
        const Py_ssize_t id = holder->table->id;
        const Py_ssize_t at = id < state->shown_cap ? state->shown[id] : -1;
        if (at >= state->floor && state->log[at].item.kind == XUPA_TABLE && xsd_upa_same(holder->entry->name, name)) {
            *taken = at;
            return holder->entry;
        }
    }
    return NULL;
}

/* The visible element item of `name`, or -1: its hash slot chains the names and namespaces that share it. */
static Py_ssize_t xsd_upa_named(xupa_state *state, const edecl *name, uint64_t hash) {
    Py_ssize_t at = state->slots[hash & (state->slot_cap - 1)];
    while (at >= state->floor && (at >= state->ceiling || state->log[at].item.kind != XUPA_ELEMENT ||
                                  !xsd_upa_same(state->log[at].item.name, name))) {
        xsd_upa_spend(state, 1);
        at = state->log[at].prev;
    }
    return at >= state->floor ? at : -1;
}

/* Checks that an element particle's name meets no other particle in the state: 1 when the state holds the particle
   already, 0 when it may join, -1 on a clash. A particle a visible table holds is held already: a group the state
   reaches twice. */
static int xsd_upa_query_element(xupa_state *state, const edecl *name, uint64_t hash, th_node *particle) {
    Py_ssize_t at = xsd_upa_named(state, name, hash);
    const xupa_entry *entry = NULL;
    if (at < 0) {
        entry = xsd_upa_held(state, name, hash, &at);
    }
    if (at >= 0) {
        th_node *holder =
            entry != NULL ? xsd_upa_taker(entry, state->log[at].item.particle) : state->log[at].item.particle;
        if (holder != particle) {
            return xsd_upa_clash(state, XUPA_ELEMENT, name);
        }
        xsd_upa_rely(state, at);
        return 1;
    }
    return xsd_upa_wilds_take(state, xsd_upa_space(name)) ? xsd_upa_clash(state, XUPA_WILD, name) : 0;
}

/* A visible name of `space`, or NULL. */
static const edecl *xsd_upa_space_name(xupa_state *state, int space) {
    if (state->space_top[space] >= state->floor) {
        return state->log[state->space_top[space]].item.name;
    }
    for (Py_ssize_t at = state->table_top; at >= state->floor; at = state->log[at].prev) {
        xsd_upa_spend(state, 1);
        if (state->log[at].item.table->spaced[space] != NULL) {
            return state->log[at].item.table->spaced[space];
        }
    }
    return NULL;
}

/* Checks that a wildcard meets no element particle and no other wildcard in the state, as an element is checked. Two
   wildcards meet when both are open, both admit the namespace of an element name, one is open and the other lists a
   namespace outside the target one, or both list such a namespace; the state chains its wildcards by each, so the
   check costs a probe per chain and per namespace the wildcard lists, not one per wildcard. */
static int xsd_upa_query_wild(xupa_state *state, const th_schema *schema, th_node *wild) {
    const named_vec *uris = xsd_upa_uris(schema, wild);
    int admits[2], lists = 0;
    /* the latest wildcard that is this one or meets it: the state holds this one when it comes last */
    Py_ssize_t latest =
        uris == NULL ? xsd_upa_later(xsd_upa_link(state, XUPA_OPEN_LINK), xsd_upa_link(state, XUPA_LISTED_LINK)) : -1;
    for (int space = 0; space < 2; space++) {
        admits[space] = xsd_upa_admits(schema, wild, space);
        if (admits[space]) {
            latest = xsd_upa_later(latest, xsd_upa_link(state, XUPA_SPACE_LINK + space));
        }
    }
    for (Py_ssize_t index = 0; uris != NULL && index < uris->len; index++) {
        const named_node *uri = &uris->items[index];
        xsd_upa_spend(state, 1);
        if (xsd_upa_foreign(schema, uri)) {
            lists = 1;
            latest = xsd_upa_later(latest, xsd_upa_uri_link(state, uri, named_hash(uri->name, uri->len)));
        }
    }
    if (lists) {
        latest = xsd_upa_later(latest, xsd_upa_link(state, XUPA_OPEN_LINK));
    }
    if (latest >= 0) {
        th_node *met = state->log[latest].item.particle;
        if (met != wild) {
            return xsd_upa_wilds_clash(state, wild, met);
        }
        xsd_upa_rely(state, latest);
        return 1;
    }
    for (int space = 0; space < 2; space++) {
        const edecl *name = admits[space] ? xsd_upa_space_name(state, space) : NULL;
        if (name != NULL) {
            return xsd_upa_clash(state, XUPA_WILD, name);
        }
    }
    for (Py_ssize_t at = xsd_upa_under(state, state->links[XUPA_WILD_TABLE_LINK]); at >= state->floor;
         at = state->log[at].prev) {
        const xupa_table *table = state->log[at].item.table;
        xsd_upa_spend(state, 1);
        /* a group's wildcard reached through two references is one particle */
        th_node *met = uris == NULL ? xsd_upa_other(table->open, wild) : NULL;
        if (met == NULL) {
            met = uris == NULL ? table->listed[0] : (lists ? table->open[0] : NULL);
        }
        for (int space = 0; met == NULL && space < 2; space++) {
            met = admits[space] ? xsd_upa_other(table->spaced_wilds[space], wild) : NULL;
        }
        for (Py_ssize_t index = 0; met == NULL && uris != NULL && index < uris->len; index++) {
            const named_node *uri = &uris->items[index];
            const xupa_uri *entry = xsd_upa_find_uri(state, table, uri, named_hash(uri->name, uri->len));
            met = entry != NULL ? xsd_upa_other(entry->wilds, wild) : NULL;
        }
        if (met != NULL) {
            return xsd_upa_wilds_clash(state, wild, met);
        }
    }
    return 0;
}

/* Where the memo holds two tables, low by id first, or the empty slot they take. */
static size_t xsd_upa_pair_at(xupa_state *state, const xupa_table *low, const xupa_table *high) {
    size_t slot =
        (size_t)(((uint64_t)low->id * UINT64_C(0x9E3779B97F4A7C15)) ^ (uint64_t)high->id) & (state->pair_cap - 1);
    while (state->pairs[slot].low != NULL && (state->pairs[slot].low != low || state->pairs[slot].high != high)) {
        xsd_upa_spend(state, 1);
        slot = (slot + 1) & (state->pair_cap - 1);
    }
    return slot;
}

/* The memo slot of two tables; the memo doubles once half full. NULL when out of memory. */
static xupa_pair *xsd_upa_slot(xupa_state *state, const xupa_table *left, const xupa_table *right) {
    if ((state->pair_count + 1) * 2 > state->pair_cap) {
        const xupa_pair *old = state->pairs;
        const size_t old_cap = state->pair_cap;
        xupa_pair *grown = xsd_upa_take(state, old_cap * 2 * sizeof(xupa_pair), 0, XUPA_PREPAID);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return NULL;     /* GCOVR_EXCL_LINE */
        }
        memset(grown, 0, old_cap * 2 * sizeof(xupa_pair));
        state->pairs = grown;
        state->pair_cap = old_cap * 2;
        for (size_t index = 0; index < old_cap; index++) {
            if (old[index].low != NULL) {
                state->pairs[xsd_upa_pair_at(state, old[index].low, old[index].high)] = old[index];
            }
        }
    }
    const xupa_table *low = left->id < right->id ? left : right, *high = low == left ? right : left;
    const size_t slot = xsd_upa_pair_at(state, low, high);
    if (state->pairs[slot].low == NULL) {
        /* the memo grows to fewer than four slots per pair, and the arena keeps each array it grew from */
        xsd_upa_charge(state, 8 * (int64_t)XUPA_PAIR_BYTES, XUPA_MODEL);
        state->pair_count++;
        state->pairs[slot] = (xupa_pair){low, high, NULL, 0, 0};
    }
    return &state->pairs[slot];
}

/* Compares the names of two tables once per pair: a name they share, else NULL, and in *differ whether one they share
   is taken by different particles, looking each entry of the smaller up in the larger. Entries of a substitution
   group's table compare as one particle, which the caller tells apart; the wildcards of a table are checked one by
   one. */
static const edecl *xsd_upa_compare(xupa_state *state, const xupa_table *left, const xupa_table *right, int *differ) {
    *differ = 0;
    if (left->head != NULL && right->head != NULL &&
        (left->head->leave <= right->head->enter || right->head->leave <= left->head->enter)) {
        /* a substitution group holds the global elements below its head in the forest: heads apart hold none alike */
        return NULL;
    }
    xupa_pair *pair = xsd_upa_slot(state, left, right);
    if (pair == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable; the check fails with it */
        return NULL;    /* GCOVR_EXCL_LINE */
    }
    if (pair->seen) {
        *differ = pair->differ;
        return pair->shared;
    }
    const xupa_table *small = left->count < right->count ? left : right, *large = small == left ? right : left;
    const edecl *shared = NULL;
    for (Py_ssize_t index = 0; index < small->count; index++) {
        const xupa_entry *entry = &small->items[index];
        const xupa_entry *found = xsd_upa_find(state, large, entry->name, entry->hash);
        if (found != NULL) {
            shared = entry->name;
            *differ |= found->particle != entry->particle;
        }
    }
    *pair = (xupa_pair){pair->low, pair->high, shared, 1, (unsigned char)*differ};
    return shared;
}

/* Checks that the names and wildcards of a table, taken by `owner` when set, meet no other particle in the state, as
   an element is checked. */
static int xsd_upa_query_table(xupa_state *state, const th_schema *schema, const xupa_table *table, th_node *owner) {
    for (Py_ssize_t at = xsd_upa_under(state, state->table_top); at >= state->floor; at = state->log[at].prev) {
        const xupa_item *seen = &state->log[at].item;
        if (seen->table == table) {
            if (seen->particle != owner) {
                return xsd_upa_clash(state, XUPA_ELEMENT, &table->head->want);
            }
            xsd_upa_rely(state, at);
            return 1;
        }
        int differ = 0;
        const edecl *shared = xsd_upa_compare(state, table, seen->table, &differ);
        if (shared != NULL && (owner != NULL || seen->particle != NULL || differ)) {
            return xsd_upa_clash(state, XUPA_ELEMENT, shared);
        }
    }
    /* the names visible against the table, or the table's against the visible names, whichever are fewer */
    if (state->top - state->floor <= table->count) {
        for (Py_ssize_t at = state->floor; at < state->top; at++) {
            const xupa_item *seen = &state->log[at].item;
            const xupa_entry *entry =
                seen->kind == XUPA_ELEMENT ? xsd_upa_find(state, table, seen->name, seen->hash) : NULL;
            if (entry != NULL && xsd_upa_taker(entry, owner) != seen->particle) {
                return xsd_upa_clash(state, XUPA_ELEMENT, seen->name);
            }
        }
    } else {
        for (Py_ssize_t index = 0; index < table->count; index++) {
            const xupa_entry *entry = &table->items[index];
            const Py_ssize_t at = xsd_upa_named(state, entry->name, entry->hash);
            if (at >= 0 && state->log[at].item.particle != xsd_upa_taker(entry, owner)) {
                return xsd_upa_clash(state, XUPA_ELEMENT, entry->name);
            }
            if (at >= 0) {
                xsd_upa_rely(state, at);
            }
        }
    }
    for (int space = 0; space < 2; space++) {
        if (table->spaced[space] != NULL && xsd_upa_wilds_take(state, space)) {
            return xsd_upa_clash(state, XUPA_WILD, table->spaced[space]);
        }
    }
    for (Py_ssize_t index = 0; index < table->wild_count; index++) {
        if (xsd_upa_query_wild(state, schema, table->wilds[index]) < 0) {
            return -1;
        }
    }
    return 0;
}

static int xsd_upa_ask(xupa_state *state, const th_schema *schema, const xupa_item *item) {
    if (item->kind == XUPA_ELEMENT) {
        return xsd_upa_query_element(state, item->name, item->hash, item->particle);
    }
    if (item->kind == XUPA_WILD) {
        return xsd_upa_query_wild(state, schema, item->particle);
    }
    return xsd_upa_query_table(state, schema, item->table, item->particle);
}

/* Asks again below the next round an entry the item was found held by lies in, until no such entry holds it: the item
   joins the state to stand for both what the round meets and what lies below it. */
static int xsd_upa_ask_below(xupa_state *state, const th_schema *schema, const xupa_item *item, int found) {
    while (found >= 0 && state->unmet >= 0) {
        xsd_upa_spend(state, 1);
        state->ceiling = state->unmet;
        state->unmet = -1;
        found = Py_MIN(xsd_upa_ask(state, schema, item), 0);
    }
    state->ceiling = PY_SSIZE_T_MAX;
    state->unmet = -1;
    return found;
}

/* Checks an item against the state: 1 when the state holds it already, 0 when it may join, -1 on a clash. An entry of
   a counted particle's next round met nothing below the round's start, as the round and what follows the particle never
   meet, though the item may meet both, so an item such an entry holds is asked about again below the round. */
static inline int xsd_upa_query(xupa_state *state, const th_schema *schema, const xupa_item *item) {
    const int found = xsd_upa_ask(state, schema, item);
    return state->unmet < 0 ? found : xsd_upa_ask_below(state, schema, item, found);
}

/* Adds items the end of the definition is visible beside to its tail; out of memory, the arena tells the check. */
static void xsd_upa_record(xupa_state *state, const xupa_item *items, Py_ssize_t count) {
    if (!state->recording || state->floor > 0 || count == 0) {
        return;
    }
    const Py_ssize_t need = state->tail_count + count;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_grow(state, (void **)&state->tail, &state->tail_cap, need, sizeof(xupa_item), XUPA_ITEM_BYTES,
                     XUPA_MODEL) < 0) {
        return; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    memcpy(state->tail + state->tail_count, items, (size_t)count * sizeof(xupa_item));
    state->tail_count = need;
}

/* The latest entry of the chain a link of `kind` joins at `slot`. */
static Py_ssize_t *xsd_upa_head(xupa_state *state, int kind, size_t slot) {
    return kind == XUPA_URI ? &state->slots[slot] : kind == XUPA_SHOWN ? &state->shown[slot] : &state->links[slot];
}

/* Links a particle the state took into a chain; the log has room. */
static void xsd_upa_chain(xupa_state *state, int kind, size_t slot, th_node *particle, const named_node *uri) {
    xsd_upa_spend(state, 1);
    Py_ssize_t *head = xsd_upa_head(state, kind, slot);
    state->log[state->top] =
        (xupa_log){{kind, particle, NULL, 0, NULL}, *head, -1, slot, uri, state->log[state->top - 1].tables};
    *head = state->top++;
}

/* Makes room for table `id` among the tables the state took; -1 when out of memory. */
static int xsd_upa_show(xupa_state *state, Py_ssize_t id) {
    const Py_ssize_t cap = state->shown_cap;
    if (id < cap) {
        return 0;
    }
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_grow(state, (void **)&state->shown, &state->shown_cap, id + 1, sizeof(Py_ssize_t), 0, XUPA_PREPAID) <
        0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    for (Py_ssize_t index = cap; index < state->shown_cap; index++) {
        state->shown[index] = -1;
    }
    return 0;
}

/* Links a table the state took whole into the chains of tables holding wildcards. */
static void xsd_upa_chain_table(xupa_state *state, size_t chain, const xupa_table *table) {
    xsd_upa_chain(state, XUPA_LINK, chain, NULL, NULL);
    state->log[state->top - 1].item.table = table;
}

/* Adds an item to the state, unchecked; an item the end of the definition is visible beside joins its tail. A
   wildcard is linked into each chain a wildcard that meets it shares, and a table into the chains of its wildcards. */
static int xsd_upa_place(xupa_state *state, const th_schema *schema, const xupa_item *item) {
    const named_vec *uris = item->kind == XUPA_WILD ? xsd_upa_uris(schema, item->particle) : NULL;
    const Py_ssize_t links = item->kind == XUPA_WILD ? XUPA_LINKS + (uris != NULL ? uris->len : 0) : XUPA_LINKS;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_grow(state, (void **)&state->log, &state->cap, state->top + 1 + links, sizeof(xupa_log), XUPA_LOG_BYTES,
                     XUPA_MODEL) < 0 ||
        (item->kind == XUPA_TABLE && xsd_upa_show(state, item->table->id) < 0)) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    xsd_upa_spend(state, 1);
    xupa_log *entry = &state->log[state->top];
    *entry = (xupa_log){*item, -1, -1, 0, NULL, (state->top > 0 ? entry[-1].tables : 0) + (item->kind == XUPA_TABLE)};
    if (item->kind == XUPA_ELEMENT) {
        entry->slot = item->hash & (state->slot_cap - 1);
        entry->prev = state->slots[entry->slot];
        state->slots[entry->slot] = state->top;
        const int space = xsd_upa_space(item->name);
        entry->space_prev = state->space_top[space];
        state->space_top[space] = state->top;
    } else if (item->kind == XUPA_TABLE) {
        entry->prev = state->table_top;
        state->table_top = state->top;
        entry->space_prev = state->shown[item->table->id];
        state->shown[item->table->id] = state->top;
    }
    state->top++;
    xsd_upa_record(state, item, item->kind != XUPA_END);
    if (item->kind == XUPA_TABLE) {
        for (int space = 0; space < 2; space++) {
            if (item->table->spaced_wilds[space][0] != NULL) {
                xsd_upa_chain_table(state, XUPA_TABLE_SPACE_LINK + (size_t)space, item->table);
            }
        }
        if (item->table->wild_count > 0) {
            xsd_upa_chain_table(state, XUPA_WILD_TABLE_LINK, item->table);
        }
    }
    if (item->kind != XUPA_WILD) {
        return 0;
    }
    if (uris == NULL) {
        xsd_upa_chain(state, XUPA_LINK, XUPA_OPEN_LINK, item->particle, NULL);
    }
    for (int space = 0; space < 2; space++) {
        if (xsd_upa_admits(schema, item->particle, space)) {
            xsd_upa_chain(state, XUPA_LINK, XUPA_SPACE_LINK + (size_t)space, item->particle, NULL);
        }
    }
    int lists = 0;
    for (Py_ssize_t index = 0; uris != NULL && index < uris->len; index++) {
        const named_node *uri = &uris->items[index];
        if (xsd_upa_foreign(schema, uri)) {
            lists = 1;
            const size_t slot = named_hash(uri->name, uri->len) & (state->slot_cap - 1);
            xsd_upa_chain(state, XUPA_URI, slot, item->particle, uri);
        }
    }
    if (lists) {
        xsd_upa_chain(state, XUPA_LINK, XUPA_LISTED_LINK, item->particle, NULL);
    }
    return 0;
}

/* Whether a table joins the state as its entries: a small table of a definition always, as its entries cost no more
   to check than the table, and any table no larger than the number of tables visible, which it would be compared with
   one by one. A table that stays whole is larger than each table visible before it, so the tables a query meets are
   few next to the names they hold. */
static int xsd_upa_spreads(const xupa_state *state, const xupa_table *table) {
    const Py_ssize_t size = table->count + table->wild_count;
    if (table->head == NULL && size <= XUPA_SHARED_TABLE) {
        return 1;
    }
    return xsd_upa_visible_tables(state) >= size;
}

static int xsd_upa_push(xupa_state *state, const th_schema *schema, const xupa_item *item);

static int xsd_upa_push_entries(xupa_state *state, const th_schema *schema, const xupa_table *table, th_node *owner) {
    for (Py_ssize_t index = 0; index < table->count; index++) {
        const xupa_entry *entry = &table->items[index];
        const xupa_item element = {XUPA_ELEMENT, xsd_upa_taker(entry, owner), entry->name, entry->hash, NULL};
        if (xsd_upa_push(state, schema, &element) < 0) {
            return -1;
        }
    }
    for (Py_ssize_t index = 0; index < table->wild_count; index++) {
        const xupa_item wild = {XUPA_WILD, table->wilds[index], NULL, 0, NULL};
        if (xsd_upa_push(state, schema, &wild) < 0) {
            return -1;
        }
    }
    return 0;
}

/* Checks an item against the state and adds it, unless the state already holds it. Each check costs at most the state
   it meets, so stopping once the allowance is spent bounds the walk. */
static int xsd_upa_push(xupa_state *state, const th_schema *schema, const xupa_item *item) {
    if (state->steps < 0 || state->total_steps < 0) {
        return xsd_upa_clash(state, XUPA_LIMIT, &XUPA_NO_NAME);
    }
    if (item->kind == XUPA_TABLE && xsd_upa_spreads(state, item->table)) {
        /* a table the state took as its entries is held already, as a table it took whole is */
        const Py_ssize_t id = item->table->id;
        if (xsd_upa_show(state, id) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;                     /* GCOVR_EXCL_LINE */
        }
        const Py_ssize_t shown = state->shown[id];
        if (shown >= state->floor && state->log[shown].item.particle == item->particle &&
            (state->round_count == 0 || xsd_upa_unmet(state, shown) < 0)) {
            return 0;
        }
        if (xsd_upa_push_entries(state, schema, item->table, item->particle) < 0) {
            return -1;
        }
        /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
        if (xsd_upa_grow(state, (void **)&state->log, &state->cap, state->top + 1, sizeof(xupa_log), XUPA_LOG_BYTES,
                         XUPA_MODEL) < 0) {
            return -1; /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
        xsd_upa_chain(state, XUPA_SHOWN, (size_t)id, item->particle, NULL);
        return 0;
    }
    const int found = xsd_upa_query(state, schema, item);
    return found != 0 ? Py_MIN(found, 0) : xsd_upa_place(state, schema, item);
}

static int xsd_upa_push_all(xupa_state *state, const th_schema *schema, const xupa_item *items, Py_ssize_t count) {
    for (Py_ssize_t index = 0; index < count; index++) {
        if (xsd_upa_push(state, schema, &items[index]) < 0) {
            return -1;
        }
    }
    return 0;
}

/* Takes the state back to `mark` entries. */
static void xsd_upa_undo(xupa_state *state, Py_ssize_t mark) {
    while (state->top > mark) {
        const xupa_log *entry = &state->log[--state->top];
        if (entry->item.kind == XUPA_ELEMENT) {
            state->slots[entry->slot] = entry->prev;
            state->space_top[xsd_upa_space(entry->item.name)] = entry->space_prev;
        } else if (entry->item.kind >= XUPA_LINK) {
            *xsd_upa_head(state, entry->item.kind, entry->slot) = entry->prev;
        } else if (entry->item.kind == XUPA_TABLE) {
            state->table_top = entry->prev;
            state->shown[entry->item.table->id] = entry->space_prev;
        }
    }
    while (state->round_count > 0 && state->rounds[state->round_count - 1].start >= mark) {
        state->round_count--;
    }
}

static int xsd_upa_entry_order(const void *left, const void *right) {
    const xupa_entry *first = left, *second = right;
    if (first->hash != second->hash) {
        return first->hash < second->hash ? -1 : 1;
    }
    return (first->particle > second->particle) - (first->particle < second->particle);
}

/* The items as a definition keeps them: its own elements, wildcards and small tables merged into one new table, and the
   large tables it reaches shared. NULL with an exception when out of memory. */
/* Chains each name of a table to the table, for the element names a state takes beside it; -1 when out of memory. */
static int xsd_upa_hold(xupa_state *state, const xupa_table *table) {
    xupa_holder *holders = xsd_upa_alloc(state, table->count + 1, sizeof(xupa_holder), XUPA_HOLDER_BYTES);
    if (holders == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;         /* GCOVR_EXCL_LINE */
    }
    xsd_upa_spend(state, table->count);
    for (Py_ssize_t index = 0; index < table->count; index++) {
        xupa_holder **slot = &state->holders[table->items[index].hash & (state->slot_cap - 1)];
        holders[index] = (xupa_holder){table, &table->items[index], *slot};
        *slot = &holders[index];
    }
    return 0;
}

static int xsd_upa_kept_order(const void *left, const void *right) {
    const xupa_item *first = left, *second = right;
    if (first->table != second->table) {
        return first->table->id < second->table->id ? -1 : 1;
    }
    return (first->particle > second->particle) - (first->particle < second->particle);
}

static int xsd_upa_uri_order(const void *left, const void *right) {
    const xupa_uri *first = left, *second = right;
    return (first->hash > second->hash) - (first->hash < second->hash);
}

/* Indexes a table's wildcards as the state indexes its own: two per chain, and the namespaces they list sorted by hash
   with two wildcards for each. */
static int xsd_upa_index_table(xupa_state *state, const th_schema *schema, xupa_table *table) {
    Py_ssize_t count = 0;
    for (Py_ssize_t index = 0; index < table->wild_count; index++) {
        const named_vec *uris = xsd_upa_uris(schema, table->wilds[index]);
        count += uris != NULL ? uris->len : 0;
    }
    xupa_uri *entries = xsd_upa_alloc(state, count + 1, sizeof(xupa_uri), XUPA_URI_BYTES);
    if (entries == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;         /* GCOVR_EXCL_LINE */
    }
    xsd_upa_spend(state, count);
    Py_ssize_t filled = 0;
    for (Py_ssize_t index = 0; index < table->wild_count; index++) {
        th_node *wild = table->wilds[index];
        const named_vec *uris = xsd_upa_uris(schema, wild);
        if (uris == NULL) {
            xsd_upa_keep(table->open, wild);
        }
        for (int space = 0; space < 2; space++) {
            if (xsd_upa_admits(schema, wild, space)) {
                xsd_upa_keep(table->spaced_wilds[space], wild);
            }
        }
        const Py_ssize_t before = filled;
        for (Py_ssize_t at = 0; uris != NULL && at < uris->len; at++) {
            if (xsd_upa_foreign(schema, &uris->items[at])) {
                const named_node *uri = &uris->items[at];
                entries[filled++] = (xupa_uri){named_hash(uri->name, uri->len), uri, {wild, NULL}};
            }
        }
        if (filled > before) {
            xsd_upa_keep(table->listed, wild);
        }
    }
    qsort(entries, (size_t)filled, sizeof(xupa_uri), xsd_upa_uri_order);
    Py_ssize_t unique = 0;
    for (Py_ssize_t index = 0; index < filled; index++) {
        xupa_uri *last = unique > 0 ? &entries[unique - 1] : NULL;
        /* GCOVR_EXCL_BR_START: two namespaces whose 64-bit hashes agree cannot be forced */
        if (last != NULL && last->hash == entries[index].hash &&
            u_eq_u(last->uri->name, last->uri->len, entries[index].uri->name, entries[index].uri->len)) {
            /* GCOVR_EXCL_BR_STOP */
            xsd_upa_keep(last->wilds, entries[index].wilds[0]);
        } else {
            entries[unique++] = entries[index];
        }
    }
    table->uris = entries;
    table->uri_count = unique;
    return 0;
}

static xupa_item *xsd_upa_freeze(xupa_state *state, const th_schema *schema, const xupa_item *items, Py_ssize_t count,
                                 Py_ssize_t *out_count) {
    Py_ssize_t names = 0, wilds = 0, kept = 0;
    for (Py_ssize_t index = 0; index < count; index++) {
        const xupa_item *item = &items[index];
        if (item->kind == XUPA_TABLE && item->table->count + item->table->wild_count > XUPA_SHARED_TABLE) {
            kept++;
        } else if (item->kind == XUPA_TABLE) {
            names += item->table->count;
            wilds += item->table->wild_count;
        } else {
            names += item->kind == XUPA_ELEMENT;
            wilds += item->kind == XUPA_WILD;
        }
    }
    xsd_upa_spend(state, count + names + wilds);
    xupa_item *out = xsd_upa_alloc(state, kept + 1, sizeof(xupa_item), XUPA_ITEM_BYTES);
    xupa_entry *entries = xsd_upa_alloc(state, names + 1, sizeof(xupa_entry), XUPA_ENTRY_BYTES);
    th_node **wild_items = xsd_upa_alloc(state, wilds + 1, sizeof(th_node *), XUPA_WORD_BYTES);
    xupa_table *table = xsd_upa_alloc(state, 1, sizeof(xupa_table), XUPA_TABLE_BYTES);
    if (out == NULL || entries == NULL || wild_items == NULL || table == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM */
        return NULL;                                                             /* GCOVR_EXCL_LINE */
    }
    *table = (xupa_table){.items = entries, .wilds = wild_items, .id = state->tables++};
    /* the tables a state shows grow to fewer than two slots per table, and the arena keeps each array it grew from */
    xsd_upa_charge(state, 4 * (int64_t)XUPA_WORD_BYTES, XUPA_MODEL);
    Py_ssize_t at = 0;
    for (Py_ssize_t index = 0; index < count; index++) {
        const xupa_item *item = &items[index];
        if (item->kind == XUPA_TABLE && item->table->count + item->table->wild_count > XUPA_SHARED_TABLE) {
            out[at++] = *item;
            continue;
        }
        if (item->kind == XUPA_TABLE) {
            /* a table this small is another definition's, whose entries name their particles */
            for (Py_ssize_t entry = 0; entry < item->table->count; entry++) {
                entries[table->count++] = item->table->items[entry];
            }
            for (Py_ssize_t wild = 0; wild < item->table->wild_count; wild++) {
                wild_items[table->wild_count++] = item->table->wilds[wild];
            }
        } else if (item->kind == XUPA_ELEMENT) {
            entries[table->count++] = (xupa_entry){item->hash, item->name, item->particle};
        } else {
            wild_items[table->wild_count++] = item->particle;
        }
    }
    qsort(entries, (size_t)table->count, sizeof(xupa_entry), xsd_upa_entry_order);
    /* a name reaches the end under several particles in a group like (a | (b, a?)): one entry stands for them all,
       taken by a particle no other is */
    Py_ssize_t unique = 0;
    for (Py_ssize_t index = 0; index < table->count; index++) {
        xupa_entry *last = unique > 0 ? &entries[unique - 1] : NULL;
        if (last == NULL || !xsd_upa_same(last->name, entries[index].name)) {
            entries[unique++] = entries[index];
            table->spaced[xsd_upa_space(entries[index].name)] = entries[index].name;
        } else if (last->particle != entries[index].particle) {
            last->particle = &XUPA_MANY;
        }
    }
    table->count = unique;
    Py_ssize_t distinct = 0;
    for (Py_ssize_t index = 0; index < table->wild_count; index++) {
        unsigned char *mark = &state->marks[xsd_upa_index(schema, wild_items[index])];
        if (!*mark) {
            *mark = 1;
            wild_items[distinct++] = wild_items[index];
        }
    }
    for (Py_ssize_t index = 0; index < distinct; index++) {
        state->marks[xsd_upa_index(schema, wild_items[index])] = 0;
    }
    table->wild_count = distinct;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_index_table(state, schema, table) < 0 || xsd_upa_hold(state, table) < 0) {
        return NULL; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    /* a large table several particles reach is kept once */
    qsort(out, (size_t)at, sizeof(xupa_item), xsd_upa_kept_order);
    Py_ssize_t kept_unique = 0;
    for (Py_ssize_t index = 0; index < at; index++) {
        if (kept_unique == 0 || out[kept_unique - 1].table != out[index].table ||
            out[kept_unique - 1].particle != out[index].particle) {
            out[kept_unique++] = out[index];
        }
    }
    at = kept_unique;
    if (table->count + table->wild_count > 0) {
        out[at++] = (xupa_item){XUPA_TABLE, NULL, NULL, 0, table};
    }
    *out_count = at;
    return out;
}

/* The table of a head's substitution group: the head and every global element that may stand in for it, abstract ones
   excepted (§3.3.6, cos-equiv-class), the order the substitution group forest numbered them in. Built once per head.
   An abstract head without members leaves the table empty. */
static const xupa_table *xsd_upa_group_table(th_schema *schema, xupa_state *state, const xnode *head) {
    const size_t at = (size_t)(head - schema->xnodes);
    if (state->groups[at] != NULL) {
        return state->groups[at];
    }
    Py_ssize_t count = !head->abstract;
    for (int clock = head->enter + 1; clock < head->leave; clock++) {
        const xnode *member = state->forest[clock];
        count += member != NULL && !member->abstract && xsd_member_of(schema, member, head);
    }
    /* the first model to meet the head builds its table for all, so only the whole check pays for it */
    TH_WORK_STEPS_ADD(head->leave - head->enter);
    state->total_steps -= head->leave - head->enter;
    xupa_entry *entries = xsd_upa_take(state, (size_t)(count + 1) * sizeof(xupa_entry),
                                       (int64_t)(count + 1) * XUPA_ENTRY_BYTES, XUPA_SHARED);
    xupa_table *table = xsd_upa_take(state, sizeof(xupa_table), XUPA_TABLE_BYTES, XUPA_SHARED);
    if (entries == NULL || table == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return NULL;                        /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t filled = 0;
    if (!head->abstract) {
        entries[filled++] = (xupa_entry){xsd_upa_hash(&head->want), &head->want, NULL};
    }
    for (int clock = head->enter + 1; clock < head->leave; clock++) {
        const xnode *member = state->forest[clock];
        if (member != NULL && !member->abstract && xsd_member_of(schema, member, head)) {
            entries[filled++] = (xupa_entry){xsd_upa_hash(&member->want), &member->want, NULL};
        }
    }
    qsort(entries, (size_t)count, sizeof(xupa_entry), xsd_upa_entry_order);
    *table = (xupa_table){.items = entries, .count = count, .id = state->tables++, .head = head};
    xsd_upa_charge(state, 4 * (int64_t)XUPA_WORD_BYTES, XUPA_SHARED);
    /* the members of a head are global, so all share its namespace */
    table->spaced[xsd_upa_space(&head->want)] = count > 0 ? &head->want : NULL;
    if (xsd_upa_hold(state, table) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return NULL;                      /* GCOVR_EXCL_LINE */
    }
    state->groups[at] = table;
    return table;
}

/* Whether a particle can take anything at all: maxOccurs="0" makes it no component. */
static int xsd_upa_occurs(const xnode *own) {
    return own->maximum != 0;
}

/* Whether a particle repeats with its count left open after a round: the next round and what follows the particle then
   meet in one state. With a fixed count of a term that cannot be empty, the rounds are counted and never meet the
   end. */
static int xsd_upa_open_count(const xnode *own, int empty) {
    return own->maximum < 0 || own->maximum > own->minimum || empty;
}

static const xupa_summary *xsd_upa_summary(th_schema *schema, xupa_state *state, th_node *definition, int frozen);

/* The first items of a particle inside the definition the walk is in, computed once per particle with every particle
   below it, on an explicit stack. NULL when out of memory. */
static const xupa_first *xsd_upa_first(th_schema *schema, xupa_state *state, th_node *particle) {
    xupa_first *memo = &state->firsts[xsd_upa_index(schema, particle)];
    if (memo->done) {
        return memo;
    }
    Py_ssize_t depth = 0;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_grow(state, (void **)&state->trail, &state->trail_cap, 1, sizeof(xupa_frame), XUPA_FRAME_BYTES,
                     XUPA_MODEL) < 0) {
        return NULL; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    state->trail[depth++] = (xupa_frame){particle, 0, 0, 0, 0, 0};
    while (depth > 0) {
        xupa_frame *frame = &state->trail[depth - 1];
        const xnode *own = xsd_xnode(schema, schema_node_qname(schema, frame->node));
        xupa_first *first = &state->firsts[own - schema->xnodes];
        const xchild_entry *members = xsd_child_entry(schema, frame->node);
        const int group = own->kind == XSD_SEQUENCE || own->kind == XSD_CHOICE || own->kind == XSD_ALL;
        if (group && xsd_upa_occurs(own) && frame->index < (Py_ssize_t)members->particle_count) {
            /* a particle has one parent, and the first call of a definition reaches every particle under its root */
            th_node *child = members->particles[frame->index++].node;
            /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
            if (xsd_upa_grow(state, (void **)&state->trail, &state->trail_cap, depth + 1, sizeof(xupa_frame),
                             XUPA_FRAME_BYTES, XUPA_MODEL) < 0) {
                return NULL; /* GCOVR_EXCL_LINE */
            }
            /* GCOVR_EXCL_BR_STOP */
            state->trail[depth++] = (xupa_frame){child, 0, 0, 0, 0, 0};
            continue;
        }
        depth--;
        if (!xsd_upa_occurs(own)) {
            *first = (xupa_first){NULL, 0, own->maximum == 0, own->maximum == 0, 1, 0, own->maximum == 0};
            continue;
        }
        if (own->kind == XSD_ELEMENT) {
            const xnode *head = xsd_xnode(schema, schema_node_qname(schema, own->want.decl));
            const int grouped = own->want.decl != frame->node && (head->member_count > 0 || head->abstract);
            const xupa_table *table = grouped ? xsd_upa_group_table(schema, state, head) : NULL;
            if (grouped && table == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return NULL;                /* GCOVR_EXCL_LINE */
            }
            /* a small group joins the state name by name, so a choice of many heads costs a probe per name rather
               than a comparison per pair of heads */
            const Py_ssize_t count = table == NULL ? 1 : table->count <= XUPA_SHARED_TABLE ? table->count : 1;
            xupa_item *items = xsd_upa_alloc(state, count + 1, sizeof(xupa_item), XUPA_ITEM_BYTES);
            if (items == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return NULL;     /* GCOVR_EXCL_LINE */
            }
            if (table == NULL) {
                items[0] = (xupa_item){XUPA_ELEMENT, frame->node, &own->want, xsd_upa_hash(&own->want), NULL};
            } else if (table->count > XUPA_SHARED_TABLE) {
                items[0] = (xupa_item){XUPA_TABLE, frame->node, NULL, 0, table};
            } else {
                xsd_upa_spend(state, count);
                for (Py_ssize_t index = 0; index < count; index++) {
                    const xupa_entry *entry = &table->items[index];
                    items[index] = (xupa_item){XUPA_ELEMENT, frame->node, entry->name, entry->hash, NULL};
                }
            }
            /* a head that is abstract and has no member that may stand in for it takes no child */
            const int some = count > 0;
            *first = (xupa_first){items, count, own->minimum == 0, 0, 1, some, some || own->minimum == 0};
            continue;
        }
        if (own->kind == XSD_ANY) {
            /* namespace="" lists no namespace: the wildcard takes no child */
            const int some = own->wild == NULL || own->wild->other || own->wild->local || own->wild->target ||
                             own->wild->names.len > 0;
            xupa_item *item = xsd_upa_alloc(state, 1, sizeof(xupa_item), XUPA_ITEM_BYTES);
            if (item == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return NULL;    /* GCOVR_EXCL_LINE */
            }
            *item = (xupa_item){XUPA_WILD, frame->node, NULL, 0, NULL};
            *first = (xupa_first){item, some, own->minimum == 0, 0, 1, some, some || own->minimum == 0};
            continue;
        }
        if (own->kind == XSD_GROUP) {
            /* a group's own clash counts where the walk reaches a reference to it */
            const xupa_summary *summary = xsd_upa_summary(schema, state, xsd_group_target(schema, frame->node), 1);
            *first = (xupa_first){summary->first,
                                  summary->first_count,
                                  summary->nullable || own->minimum == 0,
                                  summary->nullable,
                                  1,
                                  summary->passable,
                                  summary->passable || own->minimum == 0};
            continue;
        }
        /* a model group: a sequence starts with its children up to the first that cannot be empty, a choice and an all
           with any child */
        Py_ssize_t count = 0;
        int empty = own->kind == XSD_SEQUENCE || own->kind == XSD_ALL;
        int complete = empty;
        int open = 1;
        for (size_t index = 0; index < members->particle_count; index++) {
            const xupa_first *child = &state->firsts[xsd_upa_index(schema, members->particles[index].node)];
            if (open) {
                count += child->count;
            }
            if (own->kind == XSD_CHOICE) {
                empty |= child->nullable;
                complete |= child->passable;
            } else {
                empty &= child->nullable;
                complete &= child->passable;
                open &= own->kind == XSD_ALL || child->nullable;
            }
        }
        xupa_item *items = xsd_upa_alloc(state, count + 1, sizeof(xupa_item), XUPA_ITEM_BYTES);
        if (items == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return NULL;     /* GCOVR_EXCL_LINE */
        }
        xsd_upa_spend(state, count + (int64_t)members->particle_count);
        Py_ssize_t filled = 0;
        for (size_t index = 0; index < members->particle_count; index++) {
            const xupa_first *child = &state->firsts[xsd_upa_index(schema, members->particles[index].node)];
            if (child->count > 0) {
                memcpy(items + filled, child->items, (size_t)child->count * sizeof(xupa_item));
                filled += child->count;
            }
            if (own->kind == XSD_SEQUENCE && !child->nullable) {
                break;
            }
        }
        *first =
            (xupa_first){items, filled, empty || own->minimum == 0, empty, 1, complete, complete || own->minimum == 0};
    }
    return memo;
}

/* Checks each state inside a group reference: its tail meets what follows the reference. Keeps the group for the
   check of groups reached twice. */
static int xsd_upa_reference(th_schema *schema, xupa_state *state, th_node *particle) {
    th_node *target = xsd_group_target(schema, particle);
    const xupa_summary *summary = xsd_upa_summary(schema, state, target, 1);
    if (summary->conflict != 0) {
        state->conflict = summary->conflict;
        state->clash = summary->clash;
        return -1;
    }
    state->counted |= summary->counted;
    state->refs = Py_MIN(state->refs + 1U + summary->refs, 2U);
    if (state->referred_count == state->referred_cap) {
        /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
        if (xsd_upa_grow(state, (void **)&state->referred, &state->referred_cap, state->referred_count + 1,
                         sizeof(th_node *), 0, XUPA_PREPAID) < 0) {
            return -1; /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
    }
    state->referred[state->referred_count++] = target;
    for (Py_ssize_t index = 0; index < summary->tail_count; index++) {
        if (xsd_upa_query(state, schema, &summary->tail[index]) < 0) {
            return -1;
        }
    }
    xsd_upa_record(state, summary->tail, summary->tail_count);
    return 0;
}

/* Enters a particle: what may follow each of its rounds is its first items as well, beside what follows it when the
   count stays open. 1 when the walk goes into its children, 0 when it is done, -1 on a clash. */
static int xsd_upa_enter(th_schema *schema, xupa_state *state, th_node *particle, xupa_frame *frame) {
    const xnode *own = xsd_xnode(schema, schema_node_qname(schema, particle));
    *frame = (xupa_frame){particle, 0, state->top, state->floor, 0, state->floor};
    if (!xsd_upa_occurs(own)) {
        return 0;
    }
    const xupa_first *first = xsd_upa_first(schema, state, particle);
    if (first == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    if (own->kind == XSD_SEQUENCE) {
        /* the walk goes last to first and starts at the first child that takes no sequence, or the last child */
        const xchild_entry *members = xsd_child_entry(schema, particle);
        const Py_ssize_t count = (Py_ssize_t)members->particle_count;
        Py_ssize_t limit = 0;
        while (limit < count && state->firsts[xsd_upa_index(schema, members->particles[limit].node)].passable) {
            limit++;
        }
        frame->index = frame->start = limit < count ? count - 1 - limit : 0;
    }
    /* past one round, the rounds are told apart unless the count is unbounded from at most one */
    state->counted |= own->maximum > 1 || (own->maximum < 0 && own->minimum > 1);
    if ((own->maximum < 0 || own->maximum > 1) && first->complete) {
        const int counted = !xsd_upa_open_count(own, first->empty);
        if (counted) {
            state->floor = state->top;
        }
        if (xsd_upa_push_all(state, schema, first->items, first->count) < 0) {
            return -1;
        }
        state->floor = frame->floor;
        if (counted && frame->mark > frame->floor) {
            /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
            if (xsd_upa_grow(state, (void **)&state->rounds, &state->round_cap, state->round_count + 1,
                             sizeof(xupa_rounds), XUPA_ROUNDS_BYTES, XUPA_MODEL) < 0) {
                return -1; /* GCOVR_EXCL_LINE */
            }
            /* GCOVR_EXCL_BR_STOP */
            state->rounds[state->round_count++] = (xupa_rounds){frame->mark, state->top};
        }
    }
    if (own->kind == XSD_GROUP) {
        return xsd_upa_reference(schema, state, particle) < 0 ? -1 : 0;
    }
    if (own->kind == XSD_ALL) {
        /* an xs:all is a whole content model, followed by its end alone; the members left once the required ones are
           in may meet the end, and the definition's start checks the members against each other */
        const xchild_entry *members = xsd_child_entry(schema, particle);
        for (size_t index = 0; index < members->particle_count; index++) {
            const xupa_first *first = xsd_upa_first(schema, state, members->particles[index].node);
            if (first == NULL) { /* GCOVR_EXCL_BR_LINE: an xs:all holds element particles only */
                return -1;       /* GCOVR_EXCL_LINE */
            }
            xsd_upa_record(state, first->items, first->nullable ? first->count : 0);
        }
        return 0;
    }
    return own->kind == XSD_SEQUENCE || own->kind == XSD_CHOICE;
}

/* Checks every state inside the particles under `root`, whose state on entry holds what follows it, on an explicit
   stack: a sequence's children are walked last to first, each adding its first items to what may follow the one
   before it, and hiding what came before unless it may be empty. */
static int xsd_upa_walk(th_schema *schema, xupa_state *state, th_node *root) {
    Py_ssize_t depth = 0;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_grow(state, (void **)&state->frames, &state->frame_cap, 1, sizeof(xupa_frame), XUPA_FRAME_BYTES,
                     XUPA_MODEL) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    int entered = xsd_upa_enter(schema, state, root, &state->frames[0]);
    if (entered <= 0) {
        xsd_upa_undo(state, state->frames[0].mark);
        state->floor = state->frames[0].floor;
        return entered;
    }
    depth = 1;
    while (depth > 0) {
        xupa_frame *frame = &state->frames[depth - 1];
        const xchild_entry *members = xsd_child_entry(schema, frame->node);
        const Py_ssize_t count = (Py_ssize_t)members->particle_count;
        const int sequence = xsd_xnode(schema, schema_node_qname(schema, frame->node))->kind == XSD_SEQUENCE;
        state->floor = frame->inner;
        if (frame->index > frame->start && sequence) {
            /* the child just walked may follow the one before it */
            const xupa_first *first = xsd_upa_first(schema, state, members->particles[count - frame->index].node);
            if (first == NULL) { /* GCOVR_EXCL_BR_LINE: the walk of the child computed it */
                return -1;       /* GCOVR_EXCL_LINE */
            }
            if (frame->index < count) {
                if (!first->nullable) {
                    state->floor = state->top;
                }
                if (xsd_upa_push_all(state, schema, first->items, first->count) < 0) {
                    return -1;
                }
            }
        }
        if (frame->index == count) {
            xsd_upa_undo(state, frame->mark);
            state->floor = frame->floor;
            depth--;
            continue;
        }
        th_node *child = members->particles[sequence ? count - 1 - frame->index : frame->index].node;
        frame->index++;
        frame->inner = state->floor;
        const xupa_first *first = xsd_upa_first(schema, state, child);
        if (first == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        if (!first->passable) {
            /* a child that takes no sequence leads nowhere: what follows its parent is never reached from inside it */
            state->floor = state->top;
        }
        /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
        if (xsd_upa_grow(state, (void **)&state->frames, &state->frame_cap, depth + 1, sizeof(xupa_frame),
                         XUPA_FRAME_BYTES, XUPA_MODEL) < 0) {
            return -1; /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
        entered = xsd_upa_enter(schema, state, child, &state->frames[depth]);
        if (entered < 0) {
            return -1;
        }
        if (entered > 0) {
            depth++;
        } else {
            xsd_upa_undo(state, state->frames[depth].mark);
        }
    }
    return 0;
}

/* Checks a definition's own particles from a state holding only the end, then the state the definition starts in;
   leaves its first items in *first and the items its tail gathered in state->tail. */
static int xsd_upa_definition(th_schema *schema, xupa_state *state, th_node *root, const xupa_first **first) {
    static const xupa_item end = {XUPA_END, NULL, NULL, 0, NULL};
    xsd_upa_undo(state, 0);
    state->floor = 0;
    state->tail_count = 0;
    state->recording = 1;
    if (xsd_upa_place(state, schema, &end) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;                                /* GCOVR_EXCL_LINE */
    }
    if (xsd_upa_walk(schema, state, root) < 0) {
        state->recording = 0;
        return -1;
    }
    *first = xsd_upa_first(schema, state, root);
    if (*first == NULL) { /* GCOVR_EXCL_BR_LINE: the walk computed it */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    if (!(*first)->nullable) {
        state->floor = state->top;
    }
    const int result = xsd_upa_push_all(state, schema, (*first)->items, (*first)->count);
    state->floor = 0;
    state->recording = 0;
    xsd_upa_undo(state, 0);
    return result;
}

/* Builds the summaries of the group definitions a definition's particles refer to, and queues the complexTypes of its
   local declarations, before its own walk takes the state; counts its particles into *particles. -1 when a group it
   refers to compiles unchecked. */
static int xsd_upa_prepare(th_schema *schema, xupa_state *state, th_node *root, Py_ssize_t *particles) {
    int descend = XEDC_MODEL_GROUPS[xsd_edc_kind(schema, root)];
    th_node *node = root;
    while (node != NULL) {
        const int kind = xsd_edc_kind(schema, node);
        xsd_upa_spend(state, 1);
        ++*particles;
        if (kind == XSD_GROUP) {
            const xupa_summary *group = xsd_upa_summary(schema, state, xsd_group_target(schema, node), 1);
            if (group == NULL || group->unchecked) {
                return -1;
            }
        } else if (kind == XSD_ELEMENT) {
            th_node *anonymous = xsd_child(schema, node, XSD_COMPLEX_TYPE);
            if (anonymous != NULL) {
                state->pending[state->pending_count++] = anonymous;
            }
        }
        if (node == root) {
            node = descend ? root->first_child : NULL;
            continue;
        }
        descend = XEDC_MODEL_GROUPS[kind];
        node = xsd_edc_next(root, node, descend);
    }
    return 0;
}

/* Where a definition's particles are, and the type an extension adds them to. */
static th_node *xsd_upa_model(th_schema *schema, th_node *definition, th_node **base) {
    if (xsd_xnode(schema, schema_node_qname(schema, definition))->kind == XSD_GROUP) {
        return xsd_child_entry(schema, definition)->model_group;
    }
    return xsd_content_model(schema, xsd_edc_root(schema, definition, base));
}

/* Keeps the clash the walk met in the summary; -1 when the walk overspent instead. */
static int xsd_upa_keep_clash(xupa_state *state, xupa_summary *summary) {
    if (state->conflict == XUPA_LIMIT) {
        if (state->steps < 0) {
            state->model_overspent = 1;
        } else {
            state->overspent = 1;
        }
        return -1;
    }
    summary->conflict = state->conflict;
    summary->clash = state->clash;
    return 0;
}

/* Builds the summary `xsd_upa_summary` keeps for a definition, within the allowance of the definition's own particles.
   NULL when it, or a group or base it uses, runs out of its allowance, or when the whole check does, with an exception
   when memory runs out. */
static const xupa_summary *xsd_upa_build(th_schema *schema, xupa_state *state, th_node *definition, int frozen,
                                         xupa_summary *summary) {
    *summary = (xupa_summary){.nullable = 1, .passable = 1, .built = 1};
    th_node *base = NULL;
    th_node *model = xsd_upa_model(schema, definition, &base);
    const xupa_summary *inherited = NULL;
    if (base != NULL && ((inherited = xsd_upa_summary(schema, state, base, 1)) == NULL || inherited->unchecked)) {
        return NULL;
    }
    if (inherited != NULL && inherited->conflict != 0) {
        summary->conflict = inherited->conflict;
        summary->clash = inherited->clash;
        return summary;
    }
    Py_ssize_t particles = 0;
    if (model != NULL && xsd_upa_prepare(schema, state, model, &particles) < 0) {
        return NULL;
    }
    state->steps = TH_XSD_UPA_MODEL_STEPS(particles) - (XUPA_UNCOUNTED - state->steps);
    state->bytes = TH_XSD_UPA_MODEL_BYTES(particles) - (XUPA_UNCOUNTED - state->bytes);
    /* past a base that takes no sequence, the extension's own particles are never reached */
    const int reached = inherited == NULL || inherited->passable;
    const xupa_first *first = NULL;
    state->conflict = 0;
    state->counted = inherited != NULL && inherited->counted;
    state->refs = inherited != NULL ? inherited->refs : 0U;
    state->referred_count = 0;
    if (model != NULL && reached && xsd_upa_definition(schema, state, model, &first) < 0) {
        if (state->conflict == 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return NULL;            /* GCOVR_EXCL_LINE */
        }
        return xsd_upa_keep_clash(state, summary) < 0 ? NULL : summary;
    }
    summary->counted = state->counted;
    summary->refs = state->refs;
    if (state->referred_count > 0) {
        const size_t nodes = (size_t)schema->sqname_count, count = (size_t)state->referred_count;
        if (state->lists == NULL) {
            state->lists = xsd_upa_take(state, nodes * sizeof(th_node **), 0, XUPA_PREPAID);
            if (state->lists == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return NULL;            /* GCOVR_EXCL_LINE */
            }
            memset(state->lists, 0, nodes * sizeof(th_node **));
        }
        th_node **groups = xsd_upa_take(state, (count + 1) * sizeof(th_node *), 0, XUPA_PREPAID);
        if (groups == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return NULL;      /* GCOVR_EXCL_LINE */
        }
        memcpy(groups, state->referred, count * sizeof(th_node *));
        groups[count] = NULL;
        state->lists[xsd_upa_index(schema, definition)] = groups;
    }
    /* the type's content is the base's then its own: it starts as the base does, or as its own part does where the
       base may be empty, and it ends as its own part does, or as the base does where its own part may be empty */
    const Py_ssize_t first_count = first != NULL ? first->count : 0, tail_count = first != NULL ? state->tail_count : 0;
    const Py_ssize_t base_first = inherited != NULL ? inherited->first_count : 0;
    const Py_ssize_t base_tail = inherited != NULL ? inherited->tail_count : 0;
    const int nullable = first == NULL || first->nullable;
    if (inherited != NULL && first_count > 0) {
        /* the base's content runs first: the extension's start meets each state the base can end in */
        xsd_upa_undo(state, 0);
        state->floor = 0;
        for (Py_ssize_t index = 0; index < base_tail; index++) {
            const int placed = xsd_upa_place(state, schema, &inherited->tail[index]);
            if (placed < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return NULL;  /* GCOVR_EXCL_LINE */
            }
        }
        for (Py_ssize_t index = 0; index < first_count; index++) {
            if (xsd_upa_query(state, schema, &first->items[index]) < 0) {
                xsd_upa_undo(state, 0);
                summary->conflict = state->conflict;
                summary->clash = state->clash;
                return summary;
            }
        }
        xsd_upa_undo(state, 0);
    }
    summary->nullable = nullable && (inherited == NULL || inherited->nullable);
    summary->passable = reached && (first == NULL || first->passable);
    if (!frozen) {
        return summary;
    }
    xupa_item *start = xsd_upa_alloc(state, first_count + base_first + 1, sizeof(xupa_item), XUPA_ITEM_BYTES);
    xupa_item *end = xsd_upa_alloc(state, tail_count + base_tail + 1, sizeof(xupa_item), XUPA_ITEM_BYTES);
    if (start == NULL || end == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return NULL;                    /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t start_count = 0, end_count = tail_count;
    if (tail_count > 0) {
        memcpy(end, state->tail, (size_t)tail_count * sizeof(xupa_item));
    }
    if (inherited != NULL) {
        if (base_first > 0) {
            memcpy(start, inherited->first, (size_t)base_first * sizeof(xupa_item));
        }
        start_count = base_first;
        if (nullable && base_tail > 0) {
            memcpy(end + end_count, inherited->tail, (size_t)base_tail * sizeof(xupa_item));
            end_count += base_tail;
        }
    }
    if ((inherited == NULL || inherited->nullable) && first_count > 0) {
        memcpy(start + start_count, first->items, (size_t)first_count * sizeof(xupa_item));
        start_count += first_count;
    }
    summary->frozen = 1;
    summary->first = xsd_upa_freeze(state, schema, start, start_count, &summary->first_count);
    summary->tail = xsd_upa_freeze(state, schema, end, end_count, &summary->tail_count);
    if (summary->first == NULL || summary->tail == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return NULL;                                       /* GCOVR_EXCL_LINE */
    }
    return summary;
}

/* The summary of a group definition or complexType, built once, and its first and tail tables when `frozen` asks for
   them: a type that no extension names as its base needs none, so a type checked before an extension names it is walked
   a second time. A group's clash is kept for the types that use it, as a group no type uses is no content model, and a
   summary that keeps a clash needs no tables. Each build has an allowance of its own, so a model past it compiles
   unchecked without taking the check from the models after it. NULL when the whole check overspends, with an exception
   when memory runs out. */
static const xupa_summary *xsd_upa_summary(th_schema *schema, xupa_state *state, th_node *definition, int frozen) {
    xupa_summary *summary = &state->summaries[xsd_upa_index(schema, definition)];
    if (summary->built && (summary->frozen || summary->conflict != 0 || summary->unchecked)) {
        return summary;
    }
    const int64_t steps = state->steps, bytes = state->bytes;
    const int model_overspent = state->model_overspent;
    state->steps = state->bytes = XUPA_UNCOUNTED;
    state->model_overspent = 0;
    state->total_bytes += XUPA_MODEL_SHARE;
    const xupa_summary *built = xsd_upa_build(schema, state, definition, frozen, summary);
    /* a walk past its allowance may have read a refused allocation as no clash, so what it found proves nothing */
    if (state->overspent) {
        built = NULL;
    } else if (!state->mem.no_memory && (built == NULL || state->model_overspent)) { /* GCOVR_EXCL_BR_LINE: OOM */
        *summary = (xupa_summary){.built = 1, .unchecked = 1};
        built = summary;
    }
    state->steps = steps;
    state->bytes = bytes;
    state->model_overspent = model_overspent;
    return built;
}

/* The search of the states several configurations of one particle reach. A configuration is a particle of the model
   and the round each counted particle around it is in, the rounds of an unbounded count past its minimum read as one:
   the copies Appendix H unrolls a count into. The walk above checks what may follow one configuration at a time, but
   the rounds of nested counts can end after different children, so two configurations of one particle can follow the
   same children, and then what may follow either is one state. The search builds a complexType's model with its base's
   content and its groups' particles in place and runs the subset construction over configurations: it follows each
   configuration alone to find the states several configurations reach, and checks each such state as the walk checks
   one. Two references to one group put its particles in the model twice under one name each, which the subset
   construction reads the same way. A model only searches when it counts rounds or reaches one group twice, and two
   configurations of one particle can follow one state, and within an allowance of its own, drawn from one that the
   searches of the whole check share: past either, it compiles with the check of one configuration at a time. */

/* The memory the search takes costs it a step per this many bytes, so its step allowance bounds both. */
#define XUPA_SEARCH_BYTES 8
/* A span that has not entered its particle's round yet. */
#define XUPA_BEGIN (-2)

/* Grows an array of the search's arena to hold `need` items of `size` bytes, each charged `charge`; -1 out of memory.
 */
static int xsd_upa_search_grow(xupa_state *state, void **items, Py_ssize_t *cap, Py_ssize_t need, size_t size,
                               int64_t charge) {
    if (need <= *cap) {
        return 0;
    }
    const Py_ssize_t next = Py_MAX(Py_MAX(*cap * 2, need), 16);
    xsd_upa_spend(state, next * charge / XUPA_SEARCH_BYTES);
    void *grown = arena_alloc(&state->search.mem, (size_t)next * size);
    if (grown == NULL) {          /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        state->mem.no_memory = 1; /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();         /* GCOVR_EXCL_LINE */
        return -1;                /* GCOVR_EXCL_LINE */
    }
    if (*cap > 0) {
        memcpy(grown, *items, (size_t)*cap * size);
    }
    *items = grown;
    *cap = next;
    return 0;
}

/* Makes room in an index for one more of `count` entries, each an item of `size` bytes that starts with its hash,
   keeping it at most half full; -1 out of memory. */
static int xsd_upa_reserve(xupa_state *state, xupa_index *index, const void *items, size_t size, Py_ssize_t count) {
    if ((count + 1) * 2 <= index->cap) {
        return 0;
    }
    Py_ssize_t *slots = NULL, cap = 0;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_search_grow(state, (void **)&slots, &cap, Py_MAX(index->cap * 2, 64), sizeof(Py_ssize_t),
                            XUPA_WORD_BYTES) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    const size_t mask = (size_t)cap - 1;
    for (Py_ssize_t slot = 0; slot < cap; slot++) {
        slots[slot] = -1;
    }
    for (Py_ssize_t entry = 0; entry < count; entry++) {
        size_t slot = *(const uint64_t *)((const char *)items + (size_t)entry * size) & mask;
        while (slots[slot] >= 0) {
            slot = (slot + 1) & mask;
        }
        slots[slot] = entry;
    }
    xsd_upa_spend(state, count);
    index->slots = slots;
    index->cap = cap;
    return 0;
}

/* The configuration of element particle or wildcard `occ` in the rounds search->now holds, added when new; -1 out of
   memory. */
static Py_ssize_t xsd_upa_config(xupa_state *state, Py_ssize_t occ) {
    xupa_search *search = &state->search;
    const Py_ssize_t depth = search->occs[occ].depth;
    xsd_upa_spend(state, depth);
    uint64_t hash = (uint64_t)occ * 0x9E3779B97F4A7C15u;
    for (Py_ssize_t index = 0; index < depth; index++) {
        hash = (hash ^ (uint64_t)search->now[index]) * 0x100000001B3u;
    }
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_reserve(state, &search->config_index, search->configs, sizeof(xupa_config), search->config_count) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    const size_t mask = (size_t)search->config_index.cap - 1;
    size_t slot = hash & mask;
    for (;; slot = (slot + 1) & mask) {
        const Py_ssize_t id = search->config_index.slots[slot];
        if (id < 0) {
            break;
        }
        const xupa_config *config = &search->configs[id];
        if (config->occ == occ &&
            memcmp(search->values + config->values, search->now, (size_t)depth * sizeof(int64_t)) == 0) {
            return id;
        }
    }
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_search_grow(state, (void **)&search->configs, &search->config_cap, search->config_count + 1,
                            sizeof(xupa_config), XUPA_CONFIG_BYTES) < 0 ||
        xsd_upa_search_grow(state, (void **)&search->values, &search->value_cap, search->value_count + depth,
                            sizeof(int64_t), XUPA_WORD_BYTES) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    if (depth > 0) {
        memcpy(search->values + search->value_count, search->now, (size_t)depth * sizeof(int64_t));
    }
    search->configs[search->config_count] = (xupa_config){hash, occ, search->value_count, 0};
    search->value_count += depth;
    search->config_index.slots[slot] = search->config_count;
    return search->config_count++;
}

/* Lists into the picks the configurations the particles under `occ` start with in its rounds `round` to `last`, the
   rounds of the counted particles around it read from search->now: each child of a choice, and each child of a
   sequence up to the first that takes some child, in each round of its own the rounds before may leave empty. -1 when
   the allowance or memory runs out. */
static int xsd_upa_starts(th_schema *schema, xupa_state *state, Py_ssize_t occ, int64_t round, int64_t last) {
    xupa_search *search = &state->search;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_search_grow(state, (void **)&search->spans, &search->span_cap, 1, sizeof(xupa_span), XUPA_SPAN_BYTES) <
        0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    search->spans[0] = (xupa_span){occ, XUPA_BEGIN, round, last};
    Py_ssize_t depth = 1;
    while (depth > 0) {
        xsd_upa_spend(state, 1);
        if (state->steps < 0) {
            return -1;
        }
        xupa_span *span = &search->spans[depth - 1];
        const xupa_occ *at = &search->occs[span->occ];
        Py_ssize_t next = at->child;
        if (span->child == XUPA_BEGIN) {
            if (at->counter >= 0) {
                search->now[at->counter] = span->round;
            }
            if (at->first != NULL) {
                const Py_ssize_t config = xsd_upa_config(state, span->occ);
                /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
                if (config < 0 || xsd_upa_search_grow(state, (void **)&search->picks, &search->pick_cap,
                                                      search->pick_count + 1, sizeof(xupa_pick), XUPA_PICK_BYTES) < 0) {
                    return -1; /* GCOVR_EXCL_LINE */
                }
                /* GCOVR_EXCL_BR_STOP */
                search->picks[search->pick_count++] = (xupa_pick){xsd_upa_index(schema, at->particle), config};
            }
        } else {
            const xupa_occ *child = &search->occs[span->child];
            next = at->sequence && !child->nullable ? -1 : child->next;
        }
        if (next >= 0) {
            span->child = next;
            /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
            if (xsd_upa_search_grow(state, (void **)&search->spans, &search->span_cap, depth + 1, sizeof(xupa_span),
                                    XUPA_SPAN_BYTES) < 0) {
                return -1; /* GCOVR_EXCL_LINE */
            }
            /* GCOVR_EXCL_BR_STOP */
            const xupa_occ *entered = &search->occs[next];
            search->spans[depth++] = (xupa_span){next, XUPA_BEGIN, 1, entered->empty ? entered->rounds : 1};
        } else if (span->round < span->last) {
            span->round++;
            span->child = XUPA_BEGIN;
        } else {
            depth--;
        }
    }
    return 0;
}

/* Lists into the picks what may follow configuration `config`: going out from its particle, the next rounds of each
   particle whose round it may end, and the particles after it in each sequence up to the first that takes some child,
   until a particle whose count holds it in. -1 when the allowance or memory runs out. */
static int xsd_upa_follow(th_schema *schema, xupa_state *state, Py_ssize_t config) {
    xupa_search *search = &state->search;
    Py_ssize_t at = search->configs[config].occ;
    const int64_t *values = search->values + search->configs[config].values;
    memcpy(search->now, values, (size_t)search->occs[at].depth * sizeof(int64_t));
    for (;;) {
        const xupa_occ *node = &search->occs[at];
        const int64_t round = node->counter >= 0 ? search->now[node->counter] : 1;
        int64_t first = round + 1, last = round + 1;
        if (node->maximum < 0) {
            first = Py_MIN(first, node->rounds);
            last = node->empty ? node->rounds : first;
        } else if (node->empty) {
            last = node->maximum;
        }
        if ((node->maximum < 0 || round < node->maximum) && xsd_upa_starts(schema, state, at, first, last) < 0) {
            return -1;
        }
        if ((round < node->minimum && !node->empty) || node->parent < 0) {
            return 0;
        }
        if (search->occs[node->parent].sequence) {
            for (Py_ssize_t sibling = node->next; sibling >= 0; sibling = search->occs[sibling].next) {
                const xupa_occ *entered = &search->occs[sibling];
                if (xsd_upa_starts(schema, state, sibling, 1, entered->empty ? entered->rounds : 1) < 0) {
                    return -1;
                }
                if (!entered->nullable) {
                    return 0;
                }
            }
        }
        at = node->parent;
    }
}

static int xsd_upa_pick_order(const void *left, const void *right) {
    const xupa_pick *first = left, *second = right;
    if (first->particle != second->particle) {
        return first->particle < second->particle ? -1 : 1;
    }
    return (first->config > second->config) - (first->config < second->config);
}

/* Queues state `next` of the search; -1 out of memory. */
static int xsd_upa_queue(xupa_state *state, Py_ssize_t next) {
    xupa_search *search = &state->search;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_search_grow(state, (void **)&search->todo, &search->todo_cap, search->todo_count + 1,
                            sizeof(Py_ssize_t), XUPA_WORD_BYTES) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    search->todo[search->todo_count++] = next;
    return 0;
}

/* Queues the state the configurations members[start ..] reach, unless the search met it already; -1 out of memory. */
static int xsd_upa_queue_set(xupa_state *state, Py_ssize_t start) {
    xupa_search *search = &state->search;
    const Py_ssize_t count = search->member_count - start;
    if (count == 1) {
        xupa_config *config = &search->configs[search->members[start]];
        search->member_count = start;
        if (config->visited) {
            return 0;
        }
        config->visited = 1;
        return xsd_upa_queue(state, 2 * (config - search->configs));
    }
    uint64_t hash = (uint64_t)count;
    for (Py_ssize_t index = start; index < search->member_count; index++) {
        hash = (hash ^ (uint64_t)search->members[index]) * 0x100000001B3u;
    }
    xsd_upa_spend(state, count);
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_reserve(state, &search->set_index, search->sets, sizeof(xupa_set), search->set_count) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    const size_t mask = (size_t)search->set_index.cap - 1;
    size_t slot = hash & mask;
    for (;; slot = (slot + 1) & mask) {
        const Py_ssize_t id = search->set_index.slots[slot];
        if (id < 0) {
            break;
        }
        const xupa_set *set = &search->sets[id];
        if (set->count == count &&
            memcmp(search->members + set->start, search->members + start, (size_t)count * sizeof(Py_ssize_t)) == 0) {
            search->member_count = start;
            return 0;
        }
    }
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_search_grow(state, (void **)&search->sets, &search->set_cap, search->set_count + 1, sizeof(xupa_set),
                            XUPA_SET_BYTES) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    search->sets[search->set_count] = (xupa_set){hash, start, count};
    search->set_index.slots[slot] = search->set_count;
    return xsd_upa_queue(state, 2 * search->set_count++ + 1);
}

/* Takes the picks as what may follow a state: when several configurations reached the state, checks that no two
   particles among them take one name, as the walk checks a state, then queues the state each particle that takes some
   name leads to. 1 on a clash, which the state keeps, -1 when memory runs out. */
static int xsd_upa_reach(th_schema *schema, xupa_state *state, int several) {
    xupa_search *search = &state->search;
    const xupa_pick *picks = search->picks;
    const Py_ssize_t count = search->pick_count;
    /* the picks stay unallocated until the first one, and qsort takes no null array even when empty */
    if (count > 1) {
        qsort(search->picks, (size_t)count, sizeof(xupa_pick), xsd_upa_pick_order);
    }
    xsd_upa_spend(state, count);
    if (several) {
        /* the picks paid for the check, which stays within the state they hold */
        const int64_t steps = state->steps;
        state->steps = XUPA_UNCOUNTED;
        xsd_upa_undo(state, 0);
        state->floor = 0;
        int clash = 0;
        for (Py_ssize_t index = 0; index < count; index++) {
            const xupa_first *first = search->occs[search->configs[picks[index].config].occ].first;
            if ((index == 0 || picks[index].particle != picks[index - 1].particle) &&
                xsd_upa_push_all(state, schema, first->items, first->count) < 0) {
                clash = 1;
                break;
            }
        }
        xsd_upa_undo(state, 0);
        state->steps = steps;
        if (clash) {
            return state->conflict == 0 ? -1 : 1; /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        }
    }
    for (Py_ssize_t index = 0; index < count;) {
        const xupa_first *first = search->occs[search->configs[picks[index].config].occ].first;
        const Py_ssize_t start = search->member_count;
        const size_t particle = picks[index].particle;
        for (; index < count && picks[index].particle == particle; index++) {
            if (search->member_count == start || picks[index].config != picks[index - 1].config) {
                /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
                if (xsd_upa_search_grow(state, (void **)&search->members, &search->member_cap, search->member_count + 1,
                                        sizeof(Py_ssize_t), XUPA_WORD_BYTES) < 0) {
                    return -1; /* GCOVR_EXCL_LINE */
                }
                /* GCOVR_EXCL_BR_STOP */
                search->members[search->member_count++] = picks[index].config;
            }
        }
        if (first->count == 0) {
            /* a particle that takes nothing leads nowhere */
            search->member_count = start;
        } else if (xsd_upa_queue_set(state, start) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;                                    /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

/* Adds a particle of the model under `parent`, -1 for the root, and gives its index; -1 out of memory. */
static Py_ssize_t xsd_upa_occ(xupa_state *state, Py_ssize_t parent, th_node *particle, const xnode *own, int sequence) {
    xupa_search *search = &state->search;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_search_grow(state, (void **)&search->occs, &search->occ_cap, search->occ_count + 1, sizeof(xupa_occ),
                            XUPA_OCC_BYTES) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    xsd_upa_spend(state, 1);
    /* the sequence an extension makes of its base's content and its own, and a particle that occurs at most zero times,
       which takes the empty sequence only as §3.9.2 makes it no component, are sequences that occur once */
    const int64_t minimum = own != NULL && own->maximum != 0 ? own->minimum : own != NULL ? 0 : 1;
    const int64_t maximum = own != NULL && own->maximum != 0 ? own->maximum : 1;
    const int64_t rounds = maximum < 0 ? Py_MAX(minimum, 1) : maximum;
    const Py_ssize_t id = search->occ_count++;
    const int depth = parent >= 0 ? search->occs[parent].depth : 0;
    search->occs[id] = (xupa_occ){NULL,
                                  particle,
                                  parent,
                                  -1,
                                  -1,
                                  -1,
                                  minimum,
                                  maximum,
                                  rounds,
                                  -1,
                                  rounds > 1 ? depth : -1,
                                  depth + (rounds > 1),
                                  0,
                                  (unsigned char)sequence,
                                  0,
                                  0};
    if (parent >= 0) {
        xupa_occ *above = &search->occs[parent];
        if (above->last >= 0) {
            search->occs[above->last].next = id;
        } else {
            above->child = id;
        }
        above->last = id;
    }
    return id;
}

/* Puts `node` on the stack the model is built from, to go under particle `under`; -1 out of memory. */
static int xsd_upa_stack(xupa_state *state, Py_ssize_t *depth, th_node *node, Py_ssize_t under) {
    xupa_search *search = &state->search;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_search_grow(state, (void **)&search->stack, &search->stack_cap, *depth + 1, sizeof(th_node *),
                            XUPA_WORD_BYTES) < 0 ||
        xsd_upa_search_grow(state, (void **)&search->below, &search->below_cap, *depth + 1, sizeof(Py_ssize_t),
                            XUPA_WORD_BYTES) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    search->stack[*depth] = node;
    search->below[(*depth)++] = under;
    return 0;
}

/* Builds complexType `type`'s model into search->occs, its root first and each particle before those under it: an
   extension's content is a sequence of its base's content and its own, and a group reference a sequence of the group's
   model group with the reference's count. The model holds no xs:all: one is a whole content model that no extension
   adds to, and the walk reads no count or reference among its members. 1 when built, 0 when the allowance runs out, -1
   out of memory. */
static int xsd_upa_expand(th_schema *schema, xupa_state *state, th_node *type) {
    xupa_search *search = &state->search;
    Py_ssize_t depth = 0;
    if (xsd_upa_stack(state, &depth, type, -1) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;                                    /* GCOVR_EXCL_LINE */
    }
    while (depth > 0) {
        if (state->steps < 0) {
            return 0;
        }
        th_node *node = search->stack[--depth];
        const Py_ssize_t under = search->below[depth];
        const xnode *own = xsd_xnode(schema, schema_node_qname(schema, node));
        th_node *base = NULL;
        th_node *inner = NULL;
        Py_ssize_t id = under;
        if (own->kind == XSD_COMPLEX_TYPE) {
            inner = xsd_upa_model(schema, node, &base);
            if (base != NULL) {
                id = xsd_upa_occ(state, under, NULL, NULL, 1);
                if (id < 0) {  /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                    return -1; /* GCOVR_EXCL_LINE */
                }
            }
        } else {
            const int leaf = own->maximum != 0 && (own->kind == XSD_ELEMENT || own->kind == XSD_ANY);
            id = xsd_upa_occ(state, under, leaf ? node : NULL, own, own->kind != XSD_CHOICE && !leaf);
            if (id < 0) {  /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return -1; /* GCOVR_EXCL_LINE */
            }
            if (leaf) {
                search->occs[id].first = xsd_upa_first(schema, state, node);
                if (search->occs[id].first == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                    return -1;                        /* GCOVR_EXCL_LINE */
                }
                const size_t at = xsd_upa_index(schema, node);
                search->repeated |= state->visits[at] == state->walk;
                state->visits[at] = state->walk;
            }
            if (own->maximum == 0 || leaf) {
                continue;
            }
            if (own->kind == XSD_GROUP) {
                inner = xsd_upa_model(schema, xsd_group_target(schema, node), &base);
            } else {
                const xchild_entry *members = xsd_child_entry(schema, node);
                for (size_t index = members->particle_count; index-- > 0;) {
                    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
                    if (xsd_upa_stack(state, &depth, members->particles[index].node, id) < 0) {
                        return -1; /* GCOVR_EXCL_LINE */
                    }
                    /* GCOVR_EXCL_BR_STOP */
                }
            }
        }
        if (inner != NULL) {
            if (xsd_upa_stack(state, &depth, inner, id) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return -1;                                     /* GCOVR_EXCL_LINE */
            }
        }
        /* the base goes on last so it comes first */
        if (base != NULL) {
            if (xsd_upa_stack(state, &depth, base, id) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return -1;                                    /* GCOVR_EXCL_LINE */
            }
        }
    }
    return 1;
}

/* Settles what each particle of the model may take, from the leaves up, then whether two configurations of one
   particle can follow one state: a counted particle whose term may be empty lists its first particles in several
   rounds; a repeat inside another that can start and end the other's round, with a particle that tells its rounds
   apart between them, lists its first particles both in its own next round and in the other's; and so does a sequence
   of children that may all be empty inside such a repeat, for the children after the one that ends. */
static int xsd_upa_diverges(xupa_search *search) {
    for (Py_ssize_t index = search->occ_count - 1; index >= 0; index--) {
        xupa_occ *occ = &search->occs[index];
        if (occ->sequence) {
            occ->empty = occ->hard == 0;
        }
        occ->nullable = occ->minimum == 0 || occ->empty;
        if (occ->parent >= 0) {
            xupa_occ *parent = &search->occs[occ->parent];
            if (parent->sequence) {
                parent->hard += !occ->nullable;
            } else {
                parent->empty |= occ->nullable;
            }
        }
    }
    int diverges = search->repeated;
    for (Py_ssize_t index = 0; index < search->occ_count; index++) {
        xupa_occ *occ = &search->occs[index];
        if (occ->parent >= 0) {
            const xupa_occ *parent = &search->occs[occ->parent];
            const int passes = !parent->sequence || parent->hard == 0 || (parent->hard == 1 && !occ->nullable);
            const int repeats = parent->maximum < 0 || parent->maximum > 1;
            const int64_t above = repeats ? parent->rounds : parent->chain;
            occ->chain = passes && above >= 0 ? Py_MAX(occ->rounds, above) : -1;
        }
        const int repeats = occ->maximum < 0 || occ->maximum > 1;
        const int parts = occ->sequence && occ->empty && occ->child >= 0 && search->occs[occ->child].next >= 0;
        diverges |= (occ->rounds > 1 && occ->empty) || (occ->chain > 1 && (repeats || parts));
    }
    return diverges;
}

/* Runs the subset construction over the configurations of the model search->occs holds, from the configurations it
   starts with. 1 on a clash, 0 when there is none, -1 when the allowance or memory runs out. */
static int xsd_upa_explore(th_schema *schema, xupa_state *state) {
    xupa_search *search = &state->search;
    Py_ssize_t depth = 1;
    for (Py_ssize_t index = 0; index < search->occ_count; index++) {
        depth = Py_MAX(depth, search->occs[index].depth);
    }
    /* a model without a count reads zero rounds at offset 0 of both arrays, which must not be NULL */
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_search_grow(state, (void **)&search->now, &search->now_cap, depth, sizeof(int64_t), XUPA_WORD_BYTES) <
            0 ||
        xsd_upa_search_grow(state, (void **)&search->values, &search->value_cap, 1, sizeof(int64_t), XUPA_WORD_BYTES) <
            0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    if (xsd_upa_starts(schema, state, 0, 1, search->occs[0].empty ? search->occs[0].rounds : 1) < 0) {
        return -1;
    }
    int reached = xsd_upa_reach(schema, state, 0);
    while (reached == 0 && search->todo_count > 0) {
        const Py_ssize_t next = search->todo[--search->todo_count];
        const xupa_set *set = next % 2 != 0 ? &search->sets[next / 2] : NULL;
        search->pick_count = 0;
        for (Py_ssize_t index = 0; index < (set != NULL ? set->count : 1); index++) {
            if (xsd_upa_follow(schema, state, set != NULL ? search->members[set->start + index] : next / 2) < 0) {
                return -1;
            }
        }
        reached = xsd_upa_reach(schema, state, set != NULL);
    }
    return reached;
}

/* Searches complexType `type`'s model for a state several configurations of one particle reach that two particles
   take one name in, within the search's allowance, and keeps a clash it finds in the type's summary. -1 out of
   memory. */
static int xsd_upa_search(th_schema *schema, xupa_state *state, th_node *type) {
    const int64_t steps = state->steps, bytes = state->bytes, total_steps = state->total_steps;
    const int64_t total_bytes = state->total_bytes;
    const int64_t left = state->search_steps;
    state->bytes = state->total_steps = state->total_bytes = XUPA_UNCOUNTED;
    state->conflict = 0;
    state->walk++;
    /* the model is built within what a model the size of the schema may spend, then searched within its own size's */
    state->steps = Py_MIN(left, TH_XSD_UPA_MODEL_STEPS(schema->sqname_count));
    const int64_t start = state->steps;
    const int built = xsd_upa_expand(schema, state, type);
    int64_t used = start - state->steps;
    int clash = 0;
    if (built > 0 && xsd_upa_diverges(&state->search)) {
        const int64_t allowed = Py_MIN(state->steps, TH_XSD_UPA_MODEL_STEPS(state->search.occ_count) - used);
        state->steps = allowed;
        clash = xsd_upa_explore(schema, state);
        used += allowed - state->steps;
    }
    const int no_memory = state->mem.no_memory;
    if (clash > 0) {
        xupa_summary *summary = &state->summaries[xsd_upa_index(schema, type)];
        summary->conflict = state->conflict;
        summary->clash = state->clash;
    }
    arena_free(&state->search.mem);
    state->search = (xupa_search){0};
    state->search_steps = left - used;
    state->steps = steps;
    state->bytes = bytes;
    state->total_steps = total_steps;
    state->total_bytes = total_bytes;
    return no_memory ? -1 : 0; /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
}

/* Queues the group definitions a definition's own particles refer to, charging the searches' allowance. */
static int xsd_upa_refer(xupa_state *state, size_t at) {
    th_node *const *groups = state->lists[at];
    Py_ssize_t count = 0;
    while (groups != NULL && groups[count] != NULL) {
        count++;
    }
    state->search_steps -= 1 + count;
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (xsd_upa_grow(state, (void **)&state->referred, &state->referred_cap, state->referred_count + count,
                     sizeof(th_node *), 0, XUPA_PREPAID) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    if (count > 0) {
        memcpy(state->referred + state->referred_count, groups, (size_t)count * sizeof(th_node *));
        state->referred_count += count;
    }
    return 0;
}

/* Whether complexType `type`'s model reaches one group definition twice, through its own references, those of its
   base's chain and those of the groups they reach, which puts the group's particles in it twice; what it walks is
   charged to the searches' allowance, and 0 when that runs out. */
static int xsd_upa_reuses(th_schema *schema, xupa_state *state, th_node *type) {
    state->walk++;
    state->referred_count = 0;
    for (th_node *definition = type; definition != NULL;) {
        /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
        if (xsd_upa_refer(state, xsd_upa_index(schema, definition)) < 0) {
            return 0; /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
        th_node *base = NULL;
        xsd_upa_model(schema, definition, &base);
        definition = base;
    }
    int reuses = 0;
    while (!reuses && state->referred_count > 0 && state->search_steps > 0) {
        const size_t at = xsd_upa_index(schema, state->referred[--state->referred_count]);
        reuses = state->visits[at] == state->walk;
        state->visits[at] = state->walk;
        if (xsd_upa_refer(state, at) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return 0;                       /* GCOVR_EXCL_LINE */
        }
    }
    state->referred_count = 0;
    return reuses;
}

/* How an error names a complexType: by its name, or by the element whose anonymous type it is. */
/* A wildcard's namespace attribute as written, ##any when it has none. */
static const char *xsd_upa_wild_spec(th_schema *schema, th_node *wild, char *buffer, size_t size) {
    Py_ssize_t len = 0;
    const Py_UCS4 *spec = xsd_attr(schema->tree, wild, "namespace", &len);
    if (spec == NULL) {
        snprintf(buffer, size, "##any");
        return buffer;
    }
    return name_utf8(spec, len, buffer, size);
}

static const char *xsd_upa_subject(th_schema *schema, th_node *type, char *buffer, size_t size) {
    char name[200];
    Py_ssize_t len = 0;
    const Py_UCS4 *own = xsd_attr(schema->tree, type, "name", &len);
    if (own != NULL) {
        snprintf(buffer, size, "complex type '%s'", name_utf8(own, len, name, sizeof(name)));
    } else {
        const edecl *element = &xsd_xnode(schema, schema_node_qname(schema, type->parent))->want;
        snprintf(buffer, size, "the complex type of element '%s'",
                 name_utf8(element->local, element->local_len, name, sizeof(name)));
    }
    return buffer;
}

/* Checks a complexType's content: its own particles, the groups they use, and the base content an extension follows. */
static int xsd_upa_type(th_schema *schema, xupa_state *state, th_node *type) {
    state->subject = type;
    const xupa_summary *summary = xsd_upa_summary(schema, state, type, 0);
    if (summary == NULL) {
        return -1;
    }
    /* two configurations of one particle can only follow one state when rounds are told apart or a group is reached
       twice */
    if (summary->conflict == 0 && !summary->unchecked && (summary->counted || summary->refs > 1) &&
        state->search_steps > 0) {
        if (state->visits == NULL) {
            state->visits = xsd_upa_take(state, (size_t)schema->sqname_count * sizeof(int), 0, XUPA_PREPAID);
            if (state->visits == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return -1;               /* GCOVR_EXCL_LINE */
            }
            memset(state->visits, 0, (size_t)schema->sqname_count * sizeof(int));
        }
        if (summary->counted || xsd_upa_reuses(schema, state, type)) {
            if (xsd_upa_search(schema, state, type) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                return -1;                                 /* GCOVR_EXCL_LINE */
            }
        }
    }
    if (summary->conflict == 0) {
        return 0;
    }
    char subject[256], name[200];
    const edecl *clashed = summary->clash.name;
    const char *shown = name_utf8(clashed->local, clashed->local_len, name, sizeof(name));
    if (summary->conflict == XUPA_ELEMENT) {
        PyErr_Format(PyExc_ValueError,
                     "the content model of %s is ambiguous: two particles can take element '%s' (Unique Particle "
                     "Attribution)",
                     xsd_upa_subject(schema, type, subject, sizeof(subject)), shown);
    } else if (clashed != &XUPA_NO_NAME) {
        PyErr_Format(PyExc_ValueError,
                     "the content model of %s is ambiguous: a wildcard and an element particle can both take element "
                     "'%s' (Unique Particle Attribution)",
                     xsd_upa_subject(schema, type, subject, sizeof(subject)), shown);
    } else {
        /* document order names them, whichever the walk met first */
        th_node *const *wilds = summary->clash.wilds;
        const int later = wilds[0]->seq > wilds[1]->seq;
        char first[200], second[200];
        PyErr_Format(PyExc_ValueError,
                     "the content model of %s is ambiguous: wildcards of namespace '%s' and '%s' can both take an "
                     "element of the same namespace (Unique Particle Attribution)",
                     xsd_upa_subject(schema, type, subject, sizeof(subject)),
                     xsd_upa_wild_spec(schema, wilds[later], first, sizeof(first)),
                     xsd_upa_wild_spec(schema, wilds[!later], second, sizeof(second)));
    }
    return -1;
}

static int xsd_upa_check(th_schema *schema, xupa_state *state) {
    const size_t nodes = (size_t)schema->sqname_count;
    state->steps = state->bytes = XUPA_UNCOUNTED;
    state->ceiling = PY_SSIZE_T_MAX;
    state->unmet = -1;
    state->total_steps = state->search_steps = TH_XSD_UPA_STEPS(nodes);
    state->slot_cap = 64;
    while (state->slot_cap < nodes) {
        state->slot_cap *= 2;
    }
    state->pair_cap = 64; /* the memo of compared tables doubles as it fills */
    int clocks = 1;
    for (Py_ssize_t index = 0; index < schema->elements.len; index++) {
        const xnode *global = xsd_xnode(schema, schema_node_qname(schema, schema->elements.items[index].node));
        clocks = Py_MAX(clocks, global->leave + 1);
    }
    /* the arrays of one entry per node stay outside the allowance */
    state->firsts = xsd_upa_take(state, nodes * sizeof(xupa_first), 0, XUPA_PREPAID);
    state->summaries = xsd_upa_take(state, nodes * sizeof(xupa_summary), 0, XUPA_PREPAID);
    state->groups = xsd_upa_take(state, nodes * sizeof(const xupa_table *), 0, XUPA_PREPAID);
    state->pending = xsd_upa_take(state, nodes * sizeof(th_node *), 0, XUPA_PREPAID);
    state->slots = xsd_upa_take(state, state->slot_cap * sizeof(Py_ssize_t), 0, XUPA_PREPAID);
    state->holders = xsd_upa_take(state, state->slot_cap * sizeof(xupa_holder *), 0, XUPA_PREPAID);
    state->marks = xsd_upa_take(state, nodes, 0, XUPA_PREPAID);
    state->pairs = xsd_upa_take(state, state->pair_cap * sizeof(xupa_pair), 0, XUPA_PREPAID);
    state->forest = xsd_upa_take(state, (size_t)clocks * sizeof(xnode *), 0, XUPA_PREPAID);
    /* GCOVR_EXCL_BR_START: arena OOM is unforceable */
    if (!state->firsts || !state->summaries || !state->groups || !state->pending || !state->slots || !state->holders ||
        !state->marks || !state->pairs || !state->forest) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    state->total_bytes = TH_XSD_UPA_BYTES(nodes);
    memset(state->firsts, 0, nodes * sizeof(xupa_first));
    memset(state->summaries, 0, nodes * sizeof(xupa_summary));
    memset(state->groups, 0, nodes * sizeof(const xupa_table *));
    memset(state->pairs, 0, state->pair_cap * sizeof(xupa_pair));
    memset(state->forest, 0, (size_t)clocks * sizeof(xnode *));
    memset(state->marks, 0, nodes);
    memset(state->holders, 0, state->slot_cap * sizeof(xupa_holder *));
    for (size_t slot = 0; slot < state->slot_cap; slot++) {
        state->slots[slot] = -1;
    }
    for (int chain = 0; chain < XUPA_LINKS; chain++) {
        state->links[chain] = -1;
    }
    state->table_top = state->space_top[0] = state->space_top[1] = -1;
    for (Py_ssize_t index = 0; index < schema->elements.len; index++) {
        xnode *global = xsd_xnode(schema, schema_node_qname(schema, schema->elements.items[index].node));
        state->forest[global->enter] = global;
    }
    for (th_node *child = schema->root->first_child; child != NULL; child = child->next_sibling) {
        const int kind = xsd_edc_kind(schema, child);
        if (kind == XSD_GROUP) {
            /* an unused group is no content model, but the complexTypes of its local declarations are */
            if (xsd_upa_summary(schema, state, child, 1) == NULL) {
                return -1;
            }
            continue;
        }
        th_node *type = kind == XSD_ELEMENT        ? xsd_child(schema, child, XSD_COMPLEX_TYPE)
                        : kind == XSD_COMPLEX_TYPE ? child
                                                   : NULL;
        if (type != NULL && xsd_upa_type(schema, state, type) < 0) {
            return -1;
        }
    }
    while (state->pending_count > 0) {
        if (xsd_upa_type(schema, state, state->pending[--state->pending_count]) < 0) {
            return -1;
        }
    }
    return 0;
}

/* Checks Unique Particle Attribution on the content model of every complexType of the schema, once the types and
   substitution groups are built; keeps nothing once it ends. */
static int xsd_check_unique_particles(th_schema *schema) {
    xupa_state state = {0};
    int result = xsd_upa_check(schema, &state);
    if (state.overspent) {
        result = 0;
    }
    if (state.mem.no_memory) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable; the allocation raised it */
        result = -1;           /* GCOVR_EXCL_LINE */
    }
    arena_free(&state.mem);
    return result;
}

/* ---- compile & entry ---- */

enum { CHAIN_GROUP, CHAIN_ATTRGROUP, CHAIN_TYPE };

static int xsd_check_chains(th_schema *schema, int kind);
static int xsd_check_expansion(th_schema *schema);
static int xsd_check_all_extension(th_schema *schema, th_node *node);
static int xsd_check_varieties(th_schema *schema);
static int xsd_check_restrictions(th_schema *schema);
static int xsd_check_inline_content(th_schema *schema);

/* The schema's elementFormDefault or attributeFormDefault, a formChoice like form: 1 for qualified, 0 for unqualified
   or when absent, and -1 with an exception for any other value, which would leave every local declaration's namespace
   unknown. */
static int xsd_form_default(th_schema *schema, const char *attr) {
    Py_ssize_t len = 0;
    const Py_UCS4 *value = xsd_attr(schema->tree, schema->root, attr, &len);
    const int qualified = value != NULL ? xsd_form_qualified(value, len) : 0;
    if (qualified < 0) {
        char buffer[256];
        PyErr_Format(PyExc_ValueError, "%s must be qualified or unqualified, not '%s'", attr,
                     name_utf8(value, len, buffer, sizeof(buffer)));
    }
    return qualified;
}

static int xsd_compile(th_schema *schema) {
    th_tree *tree = schema->tree;
    if (!is_schema_el(schema, schema->root, XSD_NS, "schema")) {
        PyErr_SetString(PyExc_ValueError, "root element is not an xs:schema");
        return 0;
    }
    xsd_sort_attrs(schema);
    Py_ssize_t ns_len = 0;
    const Py_UCS4 *ns = xsd_attr(tree, schema->root, "targetNamespace", &ns_len);
    schema->target_ns = ns;
    schema->target_ns_len = ns == NULL ? 0 : ns_len;
    schema->xsd_target = is_xsd_uri(ns, ns_len);
    schema->element_qualified = xsd_form_default(schema, "elementFormDefault");
    if (schema->element_qualified < 0) {
        return 0;
    }
    schema->attribute_qualified = xsd_form_default(schema, "attributeFormDefault");
    if (schema->attribute_qualified < 0) {
        return 0;
    }

    for (th_node *child = schema->root->first_child; child != NULL; child = child->next_sibling) {
        if (child->type != TH_NODE_ELEMENT) {
            continue;
        }
        Py_ssize_t name_len = 0;
        const Py_UCS4 *name = xsd_attr(tree, child, "name", &name_len);
        named_vec *bucket = NULL;
        const char *kind = NULL;
        if (is_schema_el(schema, child, XSD_NS, "element")) {
            bucket = &schema->elements;
            kind = "element";
        } else if (is_schema_el(schema, child, XSD_NS, "complexType")) {
            bucket = &schema->complex_types;
            kind = "complexType";
        } else if (is_schema_el(schema, child, XSD_NS, "simpleType")) {
            bucket = &schema->simple_types;
            kind = "simpleType";
        } else if (is_schema_el(schema, child, XSD_NS, "attribute")) {
            bucket = &schema->attributes;
            kind = "attribute";
        } else if (is_schema_el(schema, child, XSD_NS, "group")) {
            bucket = &schema->groups;
            kind = "group";
        } else if (is_schema_el(schema, child, XSD_NS, "attributeGroup")) {
            bucket = &schema->attr_groups;
            kind = "attributeGroup";
        } else if (name_len > 0 && is_schema_el(schema, child, XSD_NS, "notation")) {
            /* a notation without a name declares no name a NOTATION value can hold */
            bucket = &schema->notations;
            kind = "notation";
        }
        if (bucket == NULL) {
            continue;
        }
        if (name == NULL || name_len == 0) {
            PyErr_Format(PyExc_ValueError, "global %s requires a name", kind);
            return 0;
        }
        /* the built-in types are in every schema (§3.14.7), so a type of the same name and namespace is a second
           definition of it (sch-props-correct.2) */
        if (schema->xsd_target && (bucket == &schema->complex_types || bucket == &schema->simple_types) &&
            xsd_is_builtin_type(name, name_len)) {
            char buffer[256];
            PyErr_Format(PyExc_ValueError, "%s '%s' redefines a built-in type of the XML Schema namespace", kind,
                         name_utf8(name, name_len, buffer, sizeof(buffer)));
            return 0;
        }
        named_push(schema, bucket, name, name_len, child);
    }
    named_vec *tables[] = {&schema->elements, &schema->complex_types, &schema->simple_types, &schema->attributes,
                           &schema->groups,   &schema->attr_groups,   &schema->notations};
    for (size_t index = 0; index < sizeof(tables) / sizeof(tables[0]); index++) {
        if (named_index(schema, tables[index]) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            PyErr_NoMemory();                         /* GCOVR_EXCL_LINE */
            return 0;                                 /* GCOVR_EXCL_LINE */
        }
    }
    /* the cycle checks below assume every group, attributeGroup and base ref resolves */
    if (xsd_cache_facets(schema, schema->root) < 0) {
        if (!PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: only an arena OOM returns without an exception set */
            PyErr_NoMemory();    /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE: llvm attributes the unexecuted fall-through to this brace */
        return 0;
    }
    if (xsd_check_chains(schema, CHAIN_GROUP) < 0 || xsd_check_chains(schema, CHAIN_ATTRGROUP) < 0 ||
        xsd_check_chains(schema, CHAIN_TYPE) < 0 || xsd_check_expansion(schema) < 0 ||
        (schema->complex_extension && xsd_check_all_extension(schema, schema->root) < 0)) {
        return 0;
    }
    if (schema->facet_count > 1) {
        qsort(schema->facet_entries, schema->facet_count, sizeof(xfacet_entry), xsd_facet_order);
    }
    if (xsd_link_facets(schema) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory();              /* GCOVR_EXCL_LINE */
        return 0;                      /* GCOVR_EXCL_LINE */
    }
    if (xsd_check_varieties(schema) < 0 || xsd_check_restrictions(schema) < 0) {
        return 0;
    }
    xsd_resolve_decls(schema);
    if (xsd_build_types(schema) < 0 || xsd_check_inline_content(schema) < 0) {
        return 0;
    }
    if (xsd_check_consistent(schema) < 0 || xsd_check_value_constraints(schema) < 0) {
        return 0;
    }
    if (xsd_check_unique_particles(schema) < 0) {
        return 0;
    }
    if (xsd_index_choices(schema) < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return 0;                        /* GCOVR_EXCL_LINE */
    }
    xsd_index_all_heads(schema);
    if (schema->all_count > 1) {
        qsort(schema->all_entries, schema->all_count, sizeof(xall_entry), xsd_all_order);
    }
    return 1;
}

/* How far a chain reaches: the refs it follows and the particles it nests on the way. The matcher recurses once per
   particle of every group it crosses, not once per ref, so a group chain is held to both. */
typedef struct {
    int hops;
    int levels;
} chain_len;

static named_vec *xsd_chain_vec(th_schema *schema, int kind);
static int xsd_chain_visit(th_schema *schema, int kind, Py_ssize_t start, chain_len *state);
static int xsd_check_group_uses(th_schema *schema, const chain_len *state);

/* The node after `node` in document order within `root`'s subtree, or NULL at its end, with `*depth` moved by the
   levels the step goes down or up. */
static th_node *xsd_walk_depth(const th_node *root, th_node *node, int *depth) {
    if (node->first_child != NULL) {
        (*depth)++;
        return node->first_child;
    }
    while (node != root && node->next_sibling == NULL) {
        node = node->parent;
        (*depth)--;
    }
    return node == root ? NULL : node->next_sibling;
}

/* The depth of the deepest element under `root`, counting `root` as 1. */
static int xsd_tree_height(th_node *root) {
    int depth = 1, height = 1;
    for (th_node *node = root; node != NULL; node = xsd_walk_depth(root, node, &depth)) {
        if (node->type == TH_NODE_ELEMENT && depth > height) {
            height = depth;
        }
    }
    return height;
}

static int xsd_check_chains(th_schema *schema, int kind) {
    named_vec *vec = xsd_chain_vec(schema, kind);
    if (vec->len == 0) {
        return 0;
    }
    chain_len *state = arena_alloc(&schema->mem, (size_t)vec->len * sizeof(chain_len));
    if (state == NULL) {  /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    memset(state, 0, (size_t)vec->len * sizeof(chain_len));
    for (Py_ssize_t index = 0; index < vec->len; index++) {
        if (state[index].hops == 0 && xsd_chain_visit(schema, kind, index, state) < 0) {
            return -1;
        }
    }
    if (kind != CHAIN_GROUP) {
        return 0;
    }
    int deepest = 0;
    for (Py_ssize_t index = 0; index < vec->len; index++) {
        if (state[index].levels > deepest) {
            deepest = state[index].levels;
        }
    }
    /* a ref sits no deeper than the tree, so the walk can refuse only when the tree and the deepest chain together
       reach the limit */
    if (deepest + xsd_tree_height(schema->root) < TH_VALIDATE_MAX_DEPTH) {
        return 0;
    }
    return xsd_check_group_uses(schema, state);
}

static named_vec *xsd_chain_vec(th_schema *schema, int kind) {
    if (kind == CHAIN_GROUP) {
        return &schema->groups;
    }
    if (kind == CHAIN_ATTRGROUP) {
        return &schema->attr_groups;
    }
    return &schema->complex_types;
}

static const char *xsd_chain_kind(int kind);

/* Whether a chain is past a cap, with the error set if so. Hops alone do not bound the matcher: every group on a chain
   can hold its ref under as many particles as the tree limit leaves room for, so the particles a chain nests are held
   to the depth a schema tree may have without refs. */
static int xsd_chain_too_long(int kind, chain_len length) {
    if (length.hops > TH_XSD_MAX_REF_DEPTH) {
        PyErr_Format(PyExc_ValueError, "%s reference chain exceeds %d hops; flatten the schema or shorten the chain",
                     xsd_chain_kind(kind), TH_XSD_MAX_REF_DEPTH);
        return 1;
    }
    if (length.levels >= TH_VALIDATE_MAX_DEPTH) {
        PyErr_Format(PyExc_ValueError,
                     "%s reference chain nests %d levels or deeper; flatten the schema or shorten the chain",
                     xsd_chain_kind(kind), TH_VALIDATE_MAX_DEPTH);
        return 1;
    }
    return 0;
}

/* A definition the chain check is inside, with the refs below it still to follow. */
typedef struct {
    Py_ssize_t index;  /* the definition's slot in the table of its kind */
    th_node *cursor;   /* the next node under the definition to look at for a ref, NULL once all are seen */
    chain_len depth;   /* the hops and particles from the definition the check started at down to this one */
    chain_len longest; /* the longest chain below the definition found so far */
    int level;         /* the particles between the definition and the cursor */
    int ref_level;     /* the particles from the definition down to the ref last returned, counting the ref */
} xchain_frame;

/* Folds a chain that starts at the ref `frame` last returned into the longest one below its definition. */
static void xsd_chain_reach(xchain_frame *frame, const chain_len *below) {
    if (below->hops > frame->longest.hops) {
        frame->longest.hops = below->hops;
    }
    if (frame->ref_level + below->levels > frame->longest.levels) {
        frame->longest.levels = frame->ref_level + below->levels;
    }
}

/* The complex type a type derives from: A-extends-B-extends-A is a cycle; a built-in or simple-type base ends the chain
   with -1. The type is a top-level definition, so xsd_require_derivation has given its content an xs:extension or
   xs:restriction, and xsd_require_base that a base attribute. */
static Py_ssize_t xsd_type_base_index(th_schema *schema, th_node *ctype) {
    th_node *content = xsd_type_content(schema, ctype);
    if (content == NULL) {
        return -1;
    }
    th_node *deriv = first_schema_child(schema, content, XSD_NS, "extension");
    if (deriv == NULL) {
        deriv = first_schema_child(schema, content, XSD_NS, "restriction");
    }
    const qname *base = &schema_node_entry(schema, deriv)->base;
    return named_find_index(&schema->complex_types, base->local, base->local_len);
}

/* The definition the next ref under `frame` names, or -1 once none is left. A type derives from a single base. Group
   refs sit inside model groups, so those are descended and each counts as a particle the matcher nests; an element is
   a leaf since no ref reaches across one. */
static Py_ssize_t xsd_chain_next(th_schema *schema, int kind, xchain_frame *frame) {
    named_vec *vec = xsd_chain_vec(schema, kind);
    th_node *definition = vec->items[frame->index].node;
    if (kind == CHAIN_TYPE) {
        if (frame->cursor == NULL) {
            return -1;
        }
        frame->cursor = NULL;
        return xsd_type_base_index(schema, definition);
    }
    const char *ref_el = kind == CHAIN_GROUP ? "group" : "attributeGroup";
    while (frame->cursor != NULL) {
        th_node *child = frame->cursor;
        const int level = frame->level + 1;
        if (kind == CHAIN_GROUP && child->first_child != NULL && xsd_is_particle(schema, child, XSD_MODEL_GROUPS, 3)) {
            frame->cursor = child->first_child;
            frame->level = level;
        } else {
            th_node *walk = child;
            while (walk != definition && walk->next_sibling == NULL) {
                walk = walk->parent;
                frame->level--;
            }
            frame->cursor = walk == definition ? NULL : walk->next_sibling;
        }
        if (child->type != TH_NODE_ELEMENT) {
            continue;
        }
        if (level > frame->longest.levels) {
            frame->longest.levels = level;
        }
        const qname *ref = &schema_node_refs(schema, child)->ref;
        if (ref->local != NULL && is_schema_el(schema, child, XSD_NS, ref_el)) {
            frame->ref_level = level;
            return named_find_index(vec, ref->local, ref->local_len);
        }
    }
    return -1;
}

/* state[index].hops is 0 unvisited, -1 on the DFS stack (a back edge is a cycle), else state[index] is the resolved
   chain length. The caps apply on the way down and again to the resolved length, which also catches a chain reached
   through memoized definitions. Group definitions nest model groups as deep as the schema between hops, so the walk
   keeps the definitions it is inside on an explicit stack and its scan of each one on parent links. */
static int xsd_chain_visit(th_schema *schema, int kind, Py_ssize_t start, chain_len *state) {
    named_vec *vec = xsd_chain_vec(schema, kind);
    xchain_frame local[16];
    xchain_frame *stack = local;
    Py_ssize_t depth = 1, cap = 16;
    th_node *first = kind == CHAIN_TYPE ? vec->items[start].node : vec->items[start].node->first_child;
    stack[0] = (xchain_frame){start, first, {0, 0}, {0, 0}, 0, 0};
    state[start].hops = -1;
    int status = -1;
    for (;;) {
        xchain_frame *top = &stack[depth - 1];
        const Py_ssize_t target = xsd_chain_next(schema, kind, top);
        if (target >= 0) {
            if (state[target].hops == -1) {
                char buffer[256];
                PyErr_Format(PyExc_ValueError, "circular %s reference to '%s'", xsd_chain_kind(kind),
                             name_utf8(vec->items[target].name, vec->items[target].len, buffer, sizeof(buffer)));
                break;
            }
            if (state[target].hops > 0) {
                xsd_chain_reach(top, &state[target]);
                continue;
            }
            const chain_len below = {top->depth.hops + 1, top->depth.levels + top->ref_level};
            if (xsd_chain_too_long(kind, (chain_len){below.hops + 1, below.levels})) {
                break;
            }
            xchain_frame *grown = walk_reserve(stack, local, depth, &cap, sizeof(xchain_frame));
            if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                break;           /* GCOVR_EXCL_LINE */
            }
            stack = grown;
            th_node *definition = vec->items[target].node;
            stack[depth] =
                (xchain_frame){target, kind == CHAIN_TYPE ? definition : definition->first_child, below, {0, 0}, 0, 0};
            depth++;
            state[target].hops = -1;
            continue;
        }
        top->longest.hops++;
        if (xsd_chain_too_long(kind, top->longest)) {
            break;
        }
        state[top->index] = top->longest;
        if (--depth == 0) {
            status = 0;
            break;
        }
        xsd_chain_reach(&stack[depth - 1], &state[top->index]);
    }
    walk_release(stack, local);
    return status;
}

/* A group is matched wherever a ref names it, below the particles that ref already sits under, so every ref in the tree
   is held to the depth limit with its chain expanded in place. th_node_check_max_depth counts the document as depth 0,
   which puts xs:schema at 1. */
static int xsd_check_group_uses(th_schema *schema, const chain_len *state) {
    th_node *root = schema->root;
    int depth = 1;
    for (th_node *node = xsd_walk_depth(root, root, &depth); node != NULL; node = xsd_walk_depth(root, node, &depth)) {
        const qname *ref = is_schema_el(schema, node, XSD_NS, "group") ? &schema_node_refs(schema, node)->ref : NULL;
        if (ref != NULL && ref->local != NULL) {
            Py_ssize_t target = named_find_index(&schema->groups, ref->local, ref->local_len);
            if (xsd_chain_too_long(CHAIN_GROUP, (chain_len){0, depth + state[target].levels})) {
                return -1;
            }
        }
    }
    return 0;
}

static const char *xsd_chain_kind(int kind) {
    if (kind == CHAIN_GROUP) {
        return "group";
    }
    if (kind == CHAIN_ATTRGROUP) {
        return "attribute group";
    }
    return "complex type";
}

/* The chain checks bound how deep references go, not how much they unfold to in total. */
#define TH_XSD_MAX_EXPANSION 20000

static int xsd_expansion_cap(int total) {
    return total > TH_XSD_MAX_EXPANSION ? TH_XSD_MAX_EXPANSION + 1 : total;
}

/* A scope or particle the expansion count is inside. A scope is a complex type, a derivation or a referenced
   definition, and a particle a model group; each counts its children. */
typedef struct {
    th_node *next;       /* the next child to count */
    th_node *content;    /* a complex type's derivation slot */
    th_node *derivation; /* a derivation whose own children are counted once its base is */
    int *memo;           /* where a referenced definition's size goes, NULL for an inline scope */
    int total, own;
    int bias;       /* added to the count when it goes to the level above */
    int particles;  /* a scope that holds particles; a group holds no attributes and an attributeGroup no particles */
    int attributes; /* a scope that holds attributes; a particle frame holds neither and counts its particle children */
} xexp_frame;

/* Puts `node` on the stack; `scope` picks between a scope and a model group particle. */
static xexp_frame *xsd_expansion_push(th_schema *schema, xexp_frame *stack, const xexp_frame *local, Py_ssize_t *depth,
                                      Py_ssize_t *cap, th_node *node, int scope, int own, int bias, int *memo) {
    xexp_frame *grown = walk_reserve(stack, local, *depth, cap, sizeof(xexp_frame));
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;     /* GCOVR_EXCL_LINE */
    }
    const int particles = scope && !is_schema_el(schema, node, XSD_NS, "attributeGroup");
    const int attributes = scope && !is_schema_el(schema, node, XSD_NS, "group");
    th_node *content =
        scope && is_schema_el(schema, node, XSD_NS, "complexType") ? xsd_type_content(schema, node) : NULL;
    grown[(*depth)++] = (xexp_frame){node->first_child, content, NULL, memo, own, own, bias, particles, attributes};
    return grown;
}

/* Counts what a scope of `own` weight unfolds to through the refs validation follows; xsd_check_chains has found them
   acyclic and shallow, and each referenced definition is counted once into `memo`. Model groups nest as deep as the
   schema at every hop, so the scopes and particles under way sit on an explicit stack. -1 when out of memory. */
static int xsd_scope_expansion(th_schema *schema, th_node *scope, int *const *memo) {
    static const char *const models[] = {"sequence", "choice", "all", "group"};
    xexp_frame local[16] = {0};
    xexp_frame *stack = local;
    Py_ssize_t depth = 0, cap = 16;
    int result = -1;
    (void)xsd_expansion_push(schema, stack, local, &depth, &cap, scope, 1, 0, 0, NULL); /* the local array has room */
    for (;;) {
        xexp_frame *top = &stack[depth - 1];
        th_node *push = NULL;
        int push_scope = 1, push_own = top->own, push_bias = 0;
        int *push_memo = NULL;
        th_node *child = top->next;
        if (top->derivation != NULL) {
            push = top->derivation;
            top->derivation = NULL;
        } else if (child == NULL || top->total > TH_XSD_MAX_EXPANSION) {
            const int size = xsd_expansion_cap(top->total);
            if (top->memo != NULL) {
                *top->memo = size;
            }
            if (--depth == 0) {
                result = size;
                break;
            }
            stack[depth - 1].total += top->bias + size;
            continue;
        } else {
            top->next = child->next_sibling;
            int ref_kind = -1;
            if (!top->particles && !top->attributes) {
                if (!xsd_is_particle(schema, child, XSD_PARTICLES, 6)) {
                    continue;
                }
                if (is_schema_el(schema, child, XSD_NS, "element") || is_schema_el(schema, child, XSD_NS, "any")) {
                    top->total += top->own;
                    continue;
                }
                if (is_schema_el(schema, child, XSD_NS, "group")) {
                    ref_kind = CHAIN_GROUP;
                    push_bias = top->own;
                } else {
                    push = child;
                    push_scope = 0;
                }
            } else if (top->attributes && (is_schema_el(schema, child, XSD_NS, "attribute") ||
                                           is_schema_el(schema, child, XSD_NS, "anyAttribute"))) {
                top->total += top->own;
                continue;
            } else if (top->attributes && is_schema_el(schema, child, XSD_NS, "attributeGroup")) {
                ref_kind = CHAIN_ATTRGROUP;
                push_bias = top->own;
            } else if (top->particles && xsd_is_particle(schema, child, models, 4)) {
                if (is_schema_el(schema, child, XSD_NS, "group")) {
                    ref_kind = CHAIN_GROUP;
                    push_bias = top->own;
                } else {
                    push = child;
                    push_scope = 0;
                }
            } else if (child == top->content) {
                th_node *derivation = first_schema_child(schema, child, XSD_NS, "extension");
                if (derivation == NULL) {
                    derivation = first_schema_child(schema, child, XSD_NS, "restriction");
                }
                if (derivation == NULL) {
                    continue;
                }
                top->derivation = derivation;
                ref_kind = CHAIN_TYPE;
                child = derivation;
            } else {
                continue;
            }
            if (ref_kind >= 0) {
                /* a ref adds what its definition unfolds to, measured once: a measured definition counts itself, so
                   its size is never 0 */
                const qname *ref = ref_kind == CHAIN_TYPE ? &schema_node_entry(schema, child)->base
                                                          : &schema_node_refs(schema, child)->ref;
                const Py_ssize_t index =
                    ref->local != NULL ? named_find_index(xsd_chain_vec(schema, ref_kind), ref->local, ref->local_len)
                                       : -1;
                if (index < 0 || memo[ref_kind][index] != 0) {
                    top->total += push_bias + (index < 0 ? 0 : memo[ref_kind][index]);
                    continue;
                }
                push = xsd_chain_vec(schema, ref_kind)->items[index].node;
                push_own = 1;
                push_memo = &memo[ref_kind][index];
            }
        }
        xexp_frame *grown =
            xsd_expansion_push(schema, stack, local, &depth, &cap, push, push_scope, push_own, push_bias, push_memo);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            break;           /* GCOVR_EXCL_LINE */
        }
        stack = grown;
    }
    walk_release(stack, local);
    return result;
}

/* An xs:all content model, written directly or as a group ref to one. */
static int xsd_is_all_model(th_schema *schema, th_node *model) {
    return model != NULL && (is_schema_el(schema, model, XSD_NS, "all") ||
                             (is_schema_el(schema, model, XSD_NS, "group") && xsd_group_all(schema, model) != NULL));
}

/* XSD 1.0 cos-all-limited: an xs:all content model cannot be extended with particles, since the base's members would
   then sit beside particles the base does not allow. Nor can it be the particle an extension adds to a base with
   content, since the base's particles would then sit beside it. */
static int xsd_check_all_extension(th_schema *schema, th_node *node) {
    for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
        if (is_schema_el(schema, child, XSD_NS, "complexType")) {
            th_node *complex_content = first_schema_child(schema, child, XSD_NS, "complexContent");
            th_node *extension =
                complex_content != NULL ? first_schema_child(schema, complex_content, XSD_NS, "extension") : NULL;
            th_node *base = xsd_extension_base(schema, child);
            th_node *inherited = base != NULL ? xsd_inherited_model(schema, base) : NULL;
            if (inherited != NULL && is_schema_el(schema, inherited, XSD_NS, "all")) {
                if (xsd_content_model(schema, extension) != NULL) {
                    PyErr_SetString(PyExc_ValueError, "an xs:all content model cannot be extended with particles");
                    return -1;
                }
                schema->all_inherited = 1;
            } else if (inherited != NULL && xsd_is_all_model(schema, xsd_content_model(schema, extension))) {
                PyErr_SetString(PyExc_ValueError, "an xs:all content model cannot extend a base type with content");
                return -1;
            }
        }
        if (xsd_check_all_extension(schema, child) < 0) {
            return -1;
        }
    }
    return 0;
}

/* Every complex type, named or inline, is what some element is validated against. */
static int xsd_check_type_expansion(th_schema *schema, th_node *root, int *const *memo) {
    for (th_node *node = schema_walk_next(root, root); node != NULL; node = schema_walk_next(root, node)) {
        if (!is_schema_el(schema, node, XSD_NS, "complexType")) {
            continue;
        }
        const int size = xsd_scope_expansion(schema, node, memo);
        if (size < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;  /* GCOVR_EXCL_LINE */
        }
        if (size > TH_XSD_MAX_EXPANSION) {
            PyErr_Format(PyExc_ValueError,
                         "complex type references expand to more than %d particles and attributes; flatten the schema "
                         "or refer to each group, attribute group, and base type fewer times",
                         TH_XSD_MAX_EXPANSION);
            return -1;
        }
    }
    return 0;
}

static int xsd_check_expansion(th_schema *schema) {
    /* a reference resolves only to a named definition, so without one no type can expand */
    if (schema->groups.len == 0 && schema->attr_groups.len == 0 && schema->complex_types.len == 0) {
        return 0;
    }
    Py_ssize_t groups = schema->groups.len, attr_groups = schema->attr_groups.len;
    size_t bytes = (size_t)(groups + attr_groups + schema->complex_types.len) * sizeof(int);
    int *sizes = arena_alloc(&schema->mem, bytes);
    if (sizes == NULL) {  /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    memset(sizes, 0, bytes);
    int *const memo[] = {sizes, sizes + groups, sizes + groups + attr_groups}; /* in CHAIN_* order */
    return xsd_check_type_expansion(schema, schema->root, memo);
}

/* A value of a union is tried against its member types until one accepts it, and a member that is itself a list or
   union is tried through its own members, so the checks one value takes can multiply at every level. The limit is well
   above the handful of member types a real union has. */
#define TH_XSD_MAX_UNION_TRIALS 1000

/* For a list or union a value is checked against: the atomic checks one value of it can take, and how many levels of
   lists and unions it nests. trials is 0 until measured and -1 while it is measured. */
typedef struct {
    int trials, depth;
} xsd_reach;

/* A list or union whose members are being measured, and the member it resolves next. */
typedef struct {
    const xfacet_entry *root;
    Py_ssize_t next;
    int trials, deepest;
} xsd_visit;

/* Measures `start` and every list or union its members reach. An explicit stack holds the ones under way, since a
   definition can nest as deep as the schema does and compiling does not recurse. */
static int xsd_measure_root(th_schema *schema, const xfacet_entry *start, xsd_reach *memo, xsd_visit *stack) {
    static const xsd_reach atomic = {1, 0};
    size_t depth = 1;
    memo[start - schema->facet_entries].trials = -1;
    stack[0] = (xsd_visit){start, 0, 0, 0};
    while (depth > 0) {
        xsd_visit *top = &stack[depth - 1];
        if (top->next == top->root->member_count) {
            if (top->deepest >= TH_XSD_MAX_REF_DEPTH) {
                PyErr_Format(PyExc_ValueError,
                             "simple type nests xs:list and xs:union definitions more than %d deep; flatten the schema "
                             "or shorten the chain",
                             TH_XSD_MAX_REF_DEPTH);
                return -1;
            }
            xsd_reach *reach = &memo[top->root - schema->facet_entries];
            reach->trials = top->trials;
            reach->depth = top->deepest + 1;
            depth--;
            continue;
        }
        const xsd_member *member = &top->root->members[top->next];
        const xfacet_entry *type = member->type != NULL ? xsd_facet_entry(schema, member->type) : NULL;
        const xfacet_entry *child = type != NULL ? type->root : NULL;
        const xsd_reach *reached = &atomic;
        if (child != NULL) {
            xsd_reach *measured = &memo[child - schema->facet_entries];
            if (measured->trials == 0) {
                measured->trials = -1;
                stack[depth++] = (xsd_visit){child, 0, 0, 0};
                continue;
            }
            if (measured->trials < 0) {
                PyErr_SetString(PyExc_ValueError, "circular simple type definition through xs:list or xs:union");
                return -1;
            }
            reached = measured;
        }
        Py_ssize_t checks = 0;
        if (type != NULL) {
            checks = type->checks;
        }
        if (child != NULL) {
            checks += reached->trials + (child->member_count == 1);
        }
        checks = Py_MAX(checks, 1);
        if (checks > TH_XSD_MAX_UNION_TRIALS - top->trials) {
            PyErr_Format(
                PyExc_ValueError,
                "simple type tries a value against more than %d list or union member checks; flatten the schema or "
                "name each member type fewer times",
                TH_XSD_MAX_UNION_TRIALS);
            return -1;
        }
        top->trials += (int)checks;
        if (reached->depth > top->deepest) {
            top->deepest = reached->depth;
        }
        top->next++;
    }
    return 0;
}

/* How an error names the simple type a facet entry derives: by its name, the complex type whose simple content it is,
   or as anonymous. */
static const char *xsd_facet_subject(th_schema *schema, th_node *node, char *buffer, size_t size) {
    char name[200];
    Py_ssize_t len = 0;
    const Py_UCS4 *own = xsd_attr(schema->tree, node, "name", &len);
    if (own != NULL) {
        snprintf(buffer, size, "simple type '%s'", name_utf8(own, len, name, sizeof(name)));
        return buffer;
    }
    if (!is_schema_el(schema, node, XSD_NS, "simpleContent")) {
        snprintf(buffer, size, "an anonymous simple type");
        return buffer;
    }
    const Py_UCS4 *outer = xsd_attr(schema->tree, node->parent, "name", &len);
    if (outer == NULL) {
        snprintf(buffer, size, "the simple content of an anonymous complex type");
    } else {
        snprintf(buffer, size, "the simple content of complex type '%s'", name_utf8(outer, len, name, sizeof(name)));
    }
    return buffer;
}

/* The folded facets a derivation restricts: its inline type's, its named base's, or a built-in type's, with the integer
   types' fractionDigits of 0 that Datatypes 3.3.13 fixes. A simple content restriction that names a base and holds an
   inline type restricts the inline type with its facets (Structures 3.4.2, {content type} clause 1.1). */
static const facetset *xsd_restricted(const xfacet_entry *entry, facetset *builtin, facet_limits *limits) {
    if (entry->inner != NULL) {
        return &entry->inner->facets;
    }
    if (entry->base != NULL) {
        return &entry->base->facets;
    }
    facetset_init(builtin, entry->base_id);
    if (entry->base_id >= DT_INTEGER && entry->base_id <= DT_UNSIGNED_BYTE) {
        *limits = (facet_limits){0};
        builtin->limits = limits;
        builtin->has_fraction_digits = 1;
        builtin->fixed = FACET_FIX_FRACTION_DIGITS;
    }
    return builtin;
}

/* Whether two folded facetsets give the facet of FACET_FIX_NAMES index `facet` one value, bounds read for `id`. */
static int xsd_facet_same(int id, const facetset *left, const facetset *right, int facet) {
    switch (facet) {
    case 0:
        return left->limits->length == right->limits->length;
    case 1:
        return left->limits->min_length == right->limits->min_length;
    case 2:
        return left->limits->max_length == right->limits->max_length;
    case 3:
        return left->ws == right->ws;
    case 8:
        return left->limits->total_digits == right->limits->total_digits;
    case 9:
        return left->limits->fraction_digits == right->limits->fraction_digits;
    default:
        return facet_bound_cmp(id, left, facet - 4, right, facet - 4) == 0;
    }
}

/* Which comparisons of a derivation's bound against its base's break the facets' valid-restriction rules (Datatypes
   4.3.7.4-4.3.10.4), by RANGE_ slot of the derivation's bound and then of the base's: bit 0 when below, bit 1 when
   equal, bit 2 when above. A derivation's {facets} hold the base's bounds it does not restate, so a minExclusive equal
   to the base's maxInclusive also breaks minExclusive < maxInclusive of 4.3.9.4, which clause 2 of its valid
   restriction, refusing only one above, leaves out. */
static const unsigned char XSD_BOUND_RULES[RANGE_COUNT][RANGE_COUNT] = {
    [RANGE_MIN_INCLUSIVE] = {1, 4, 3, 6},
    [RANGE_MAX_INCLUSIVE] = {1, 4, 3, 6},
    [RANGE_MIN_EXCLUSIVE] = {1, 6, 1, 6},
    [RANGE_MAX_EXCLUSIVE] = {3, 4, 3, 4},
};

/* The bound a derivation states that XSD_BOUND_RULES refuses against its base's, as an index of FACET_FIX_NAMES, or
   -1. A bound the base type's order does not place against the base's breaks no rule. */
static int xsd_widened_bound(const facetset *own, const facetset *facets, const facetset *base) {
    const int own_bounds[] = {own->has_min_inclusive, own->has_max_inclusive, own->has_min_exclusive,
                              own->has_max_exclusive};
    const int base_bounds[] = {base->has_min_inclusive, base->has_max_inclusive, base->has_min_exclusive,
                               base->has_max_exclusive};
    for (int slot = 0; slot < RANGE_COUNT; slot++) {
        for (int other = 0; own_bounds[slot] && other < RANGE_COUNT; other++) {
            const int order = base_bounds[other] ? facet_bound_cmp(facets->base_id, facets, slot, base, other) : 2;
            if (order != 2 && (XSD_BOUND_RULES[slot][other] >> (order + 1) & 1)) {
                return 4 + slot;
            }
        }
    }
    return -1;
}

/* The minInclusive and maxInclusive an integer built-in type has in its {facets} (Datatypes 3.3.14-3.3.25), held in
   `ranges` and `text`; whether it has any. A restriction keeps them until it states a narrower bound of the same name,
   so every derivation from the type is held to them. */
static int xsd_builtin_bounds(int id, facetset *bounds, facet_range ranges[RANGE_COUNT], Py_UCS4 text[2][24]) {
    facetset_init(bounds, id);
    bounds->ranges = ranges;
    for (size_t index = 0; index < sizeof(INT_RANGES) / sizeof(INT_RANGES[0]); index++) {
        if (INT_RANGES[index].id != id) {
            continue;
        }
        const char *ends[] = {INT_RANGES[index].lo, INT_RANGES[index].hi};
        const int slots[] = {RANGE_MIN_INCLUSIVE, RANGE_MAX_INCLUSIVE};
        for (int side = 0; side < 2; side++) {
            if (ends[side] == NULL) {
                continue;
            }
            const Py_ssize_t len = (Py_ssize_t)strlen(ends[side]);
            for (Py_ssize_t at = 0; at < len; at++) {
                text[side][at] = (unsigned char)ends[side][at];
            }
            facet_range *range = &bounds->ranges[slots[side]];
            range->text = (strspan){text[side], len, NULL};
            range->valid = 1;
            range->digits = dt_decimal_of(text[side], len);
        }
        bounds->has_min_inclusive = ends[0] != NULL;
        bounds->has_max_inclusive = ends[1] != NULL;
        return 1;
    }
    return 0;
}

/* The facet a derivation states that leaves the value space of its base instead of narrowing it, as an index of
   FACET_FIX_NAMES, or -1 when each narrows it (Datatypes 4.3.1.4-4.3.3.4, 4.3.6.4-4.3.12.4, length-minLength-maxLength
   and fractionDigits-totalDigits). */
static int xsd_widened_facet(const facetset *own, const facetset *facets, const facetset *base) {
    const facet_limits *mine = facets->limits, *theirs = base->limits;
    if (own->ws >= 0 && facets->ws < base->ws) {
        return 3;
    }
    if (own->has_length && ((base->has_length && mine->length != theirs->length) ||
                            (base->has_min_length && mine->length < theirs->min_length) ||
                            (base->has_max_length && mine->length > theirs->max_length))) {
        return 0;
    }
    if (own->has_min_length && ((base->has_min_length && mine->min_length < theirs->min_length) ||
                                (base->has_max_length && mine->min_length > theirs->max_length) ||
                                (base->has_length && mine->min_length > theirs->length))) {
        return 1;
    }
    if (own->has_max_length && ((base->has_max_length && mine->max_length > theirs->max_length) ||
                                (base->has_min_length && mine->max_length < theirs->min_length) ||
                                (base->has_length && mine->max_length < theirs->length))) {
        return 2;
    }
    const int bound = xsd_widened_bound(own, facets, base);
    if (bound >= 0) {
        return bound;
    }
    if (own->has_total_digits && ((base->has_total_digits && mine->total_digits > theirs->total_digits) ||
                                  (base->has_fraction_digits && mine->total_digits < theirs->fraction_digits))) {
        return 8;
    }
    if (own->has_fraction_digits && ((base->has_fraction_digits && mine->fraction_digits > theirs->fraction_digits) ||
                                     (base->has_total_digits && mine->fraction_digits > theirs->total_digits))) {
        return 9;
    }
    return -1;
}

/* The FACET_FIX_ bits of the facets that apply to a derivation's base, with XSD_FACET_ENUMERATION for enumeration
   (Datatypes 4.1.5 cos-applicable-facets, the {facets} each primitive lists in section 3.2, 4.1.2.2 for a list and
   4.1.2.3 for a union). pattern applies to every simple type. xs:anySimpleType, which has none, is not checked. */
enum { XSD_FACET_ENUMERATION = 1 << 10 };

static unsigned xsd_applicable_facets(const xfacet_entry *entry) {
    const unsigned lengths = FACET_FIX_LENGTH | FACET_FIX_MIN_LENGTH | FACET_FIX_MAX_LENGTH;
    const unsigned bounds =
        FACET_FIX_MIN_INCLUSIVE | FACET_FIX_MAX_INCLUSIVE | FACET_FIX_MIN_EXCLUSIVE | FACET_FIX_MAX_EXCLUSIVE;
    const unsigned common = (unsigned)FACET_FIX_WHITE_SPACE | (unsigned)XSD_FACET_ENUMERATION;
    const int variety = entry->root != NULL ? entry->root->variety : XSD_ATOMIC;
    if (variety == XSD_UNION) {
        return XSD_FACET_ENUMERATION;
    }
    int id = entry->facets.base_id;
    if (variety == XSD_LIST || id == DT_NMTOKENS || id == DT_IDREFS || id == DT_ENTITIES) {
        return common | lengths;
    }
    while (id != DT_ANY_SIMPLE_TYPE && XSD_BUILTIN_BASES[id] != DT_ANY_SIMPLE_TYPE) {
        id = XSD_BUILTIN_BASES[id];
    }
    switch (id) {
    case DT_ANY_SIMPLE_TYPE:
        return ~0U;
    case DT_BOOLEAN:
        return FACET_FIX_WHITE_SPACE;
    case DT_DECIMAL:
        return common | bounds | FACET_FIX_TOTAL_DIGITS | FACET_FIX_FRACTION_DIGITS;
    case DT_STRING:
    case DT_ANY_URI:
    case DT_QNAME:
    case DT_NOTATION:
    case DT_HEX_BINARY:
    case DT_BASE64_BINARY:
        return common | lengths;
    default: /* float, double, duration and the date and time types */
        return common | bounds;
    }
}

/* Checks of values the schema writes -- enumeration values, default and fixed values -- against their simple type, made
   once the types are folded. They run in one schema session, as validation does, opened on the first check. */
typedef struct {
    th_schema session;
    valctx ctx;
    int open;
} xsd_value_check;

static void xsd_value_check_close(xsd_value_check *check) {
    if (check->open) {
        arena_free(&check->session.mem);
    }
}

static th_schema *xsd_value_session(xsd_value_check *check, th_schema *schema) {
    if (!check->open) {
        schema_session(&check->session, schema);
        check->ctx = (valctx){NULL, schema->tree, &check->session, {NULL, 0, 0}, 0, 0, 0, 0, NULL, NULL, NULL};
        check->open = 1;
    }
    return &check->session;
}

/* Whether `value`, written on the schema element `at`, is a value of a simple type: the simpleType or simpleContent
   `simple` of the schema, or else the built-in `builtin`. A QName or NOTATION value's prefix resolves where the value
   is written. `passed`, when given, holds the tails of the type's levels the value is known to pass, which are not
   checked again. A check that runs out of pattern steps cannot tell, and counts as valid; -1 when
   memory runs out. */
static int xsd_value_valid(xsd_value_check *check, th_schema *schema, th_node *at, int builtin, th_node *simple,
                           const Py_UCS4 *value, Py_ssize_t len, strspan *key, const facet_levels *passed) {
    th_schema *session = xsd_value_session(check, schema);
    if (session->regex_scratch != NULL) {
        session->regex_scratch->budget = RX_BUDGET_BASE;
    }
    check->ctx.error_count = 0;
    check->ctx.want_key = key != NULL;
    check->ctx.passed_enums = passed != NULL ? passed->enums : NULL;
    check->ctx.passed_patterns = passed != NULL ? passed->patterns : NULL;
    check->ctx.qname_scope = at;
    session->key_len = 0;
    xsd_check_simple(&check->ctx, at, builtin, simple, value, len, 0);
    if (key != NULL) {
        *key = (strspan){session->key_buffer, session->key_len, NULL};
    }
    if (session->mem.no_memory) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory();         /* GCOVR_EXCL_LINE */
        return -1;                /* GCOVR_EXCL_LINE */
    }
    if (regex_exhausted(session) || session->stack_exhausted) {
        session->stack_exhausted = 0;
        if (key != NULL) {
            key->ptr = NULL;
        }
        return 1;
    }
    return check->ctx.error_count == 0;
}

static int xsd_key_order(const void *left, const void *right) {
    return dt_key_cmp(left, right);
}

/* The enumeration value of a derivation that is no value of its base, the base's own facets included (Datatypes
   4.3.5.4 enumeration valid restriction), or NULL. The base is the inline type a derivation narrows, else its named
   base, else the built-in its base attribute names. Once every value is one, the derivation keeps their keys, which
   validation compares a value's key with: equal values match however they are written; and their texts as the base
   normalizes them, which a value written alike matches before any key is made. A value whose check ran out of
   pattern steps or stack has no key, and the derivation then compares values as written. *status is -1 when memory
   runs out.

   A value that its base's nearest enumerating derivation lists as well, written the same once whitespace is processed,
   is checked down to that derivation only: the levels below it saw that very text when its own values were checked.
   A chain that restates an enumeration at each step is checked in linear steps, not in the square of its length. */
static th_node *xsd_stray_enumeration(xsd_value_check *check, th_schema *schema, const xfacet_entry *entry,
                                      int *status) {
    const xfacet_entry *base = entry->inner != NULL ? entry->inner : entry->base;
    th_node *simple = base != NULL ? base->node : NULL;
    /* xsd_gather_facets reads the facets of an extension as well */
    th_node *derivation = first_schema_child(schema, entry->node, XSD_NS, "restriction");
    if (derivation == NULL) {
        derivation = first_schema_child(schema, entry->node, XSD_NS, "extension");
    }
    strspan *keys = arena_alloc(&schema->mem, (size_t)entry->own->enum_count * 2 * sizeof(strspan));
    facet_checked *checked = arena_alloc(&schema->mem, sizeof(facet_checked));
    if (keys == NULL || checked == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        *status = -1;                      /* GCOVR_EXCL_LINE */
        return NULL;                       /* GCOVR_EXCL_LINE */
    }
    strspan *texts = keys + entry->own->enum_count;
    const int atomic = base == NULL || base->root == NULL;
    const facetset *nearest = atomic && base != NULL && base->levels.enums != NULL ? base->levels.enums->set : NULL;
    const facet_checked *known = nearest != NULL ? nearest->checked : NULL;
    /* the whitespace rule the base checks a value with, as xsd_check_simple and xsd_check_list apply it; a union's is
       the member's that accepts the value, so its texts stay as written */
    const int ws = !atomic        ? (base->root->variety == XSD_LIST ? 2 : -1)
                   : base != NULL ? base->facets.ws
                                  : dt_default_ws(entry->base_id);
    const int expandable = !atomic || entry->facets.base_id == DT_QNAME || entry->facets.base_id == DT_NOTATION;
    Py_ssize_t keyed = 0;
    for (th_node *facet = derivation->first_child; facet != NULL; facet = facet->next_sibling) {
        Py_ssize_t len = 0;
        const Py_UCS4 *value =
            is_schema_el(schema, facet, XSD_NS, "enumeration") ? xsd_attr(schema->tree, facet, "value", &len) : NULL;
        if (value == NULL) {
            continue;
        }
        strspan text = {NULL, 0, NULL};
        if (known != NULL) {
            text.ptr = dt_normalize_ws(xsd_value_session(check, schema), ws, value, len, &text.len);
        }
        const int listed = known != NULL && bsearch(&text, known->texts, (size_t)nearest->enum_count, sizeof(strspan),
                                                    xsd_key_order) != NULL;
        strspan key;
        const int valid = xsd_value_valid(check, schema, facet, entry->base_id, simple, value, len, &key,
                                          listed ? &known->below : NULL);
        if (valid <= 0) {
            *status = valid;
            return facet;
        }
        if (key.ptr == NULL || keyed < 0) {
            keyed = -1;
            continue;
        }
        Py_UCS4 *copy = arena_alloc(&schema->mem, (size_t)key.len * sizeof(Py_UCS4) + 1);
        text = (strspan){value, len, NULL};
        if (ws >= 0) {
            text.ptr = dt_normalize_ws_arena(&schema->mem, ws, value, len, &text.len);
        }
        if (copy == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            *status = -1;   /* GCOVR_EXCL_LINE */
            return NULL;    /* GCOVR_EXCL_LINE */
        }
        memcpy(copy, key.ptr, (size_t)key.len * sizeof(Py_UCS4));
        keys[keyed] = (strspan){copy, key.len, NULL};
        /* a QName written alike may name another namespace, so its text is its key, which no written value matches */
        texts[keyed] = expandable && xsd_key_expanded(&keys[keyed]) ? keys[keyed] : text;
        keyed++;
    }
    if (keyed == entry->own->enum_count) {
        /* sorted, the texts and keys answer a value, or each value of a restriction that restates them, in log steps */
        qsort(keys, (size_t)keyed, sizeof(strspan), xsd_key_order);
        qsort(texts, (size_t)keyed, sizeof(strspan), xsd_key_order);
        static const facet_levels none = {NULL, NULL, 0, 0};
        *checked = (facet_checked){keys, texts, atomic && base != NULL ? base->levels : none};
        entry->own->checked = checked;
    }
    return NULL;
}

/* The bound a derivation states that is no value of the built-in type it derives from (Datatypes 4.3.7.2-4.3.10.2), as
   an index of FACET_FIX_NAMES, or -1. The base's own facets do not count: a restriction may restate the base's
   maxExclusive, which is no value of the base. */
static int xsd_bound_outside_type(const xfacet_entry *entry) {
    const facetset *own = entry->own;
    const int stated[] = {own->has_min_inclusive, own->has_max_inclusive, own->has_min_exclusive,
                          own->has_max_exclusive};
    for (int slot = 0; slot < RANGE_COUNT; slot++) {
        if (!stated[slot]) {
            continue;
        }
        const Py_UCS4 *text = own->ranges[slot].text.ptr;
        Py_ssize_t len = own->ranges[slot].text.len;
        dt_trim_bound(&text, &len);
        if (!dt_check_lexical(entry->facets.base_id, text, len)) {
            return 4 + slot;
        }
    }
    return -1;
}

/* Whether a derivation restricts xs:anySimpleType itself, which no atomic type may name as its base (Structures 3.14.1,
   cos-st-restricts.1.1): a simpleType restriction of it, or a simpleContent restriction of a type whose content an
   extension of it gives. A restriction of a schema type that restricts xs:anySimpleType is refused at that type. A
   list or union folds to xs:string, so a chain that ends in one never reads as xs:anySimpleType. */
static int xsd_restricts_any_simple_type(th_schema *schema, const xfacet_entry *entry) {
    if (entry->facets.base_id != DT_ANY_SIMPLE_TYPE || entry->inner != NULL) {
        return 0;
    }
    if (!is_schema_el(schema, entry->node, XSD_NS, "simpleType") &&
        first_schema_child(schema, entry->node, XSD_NS, "restriction") == NULL) {
        return 0;
    }
    return entry->base == NULL || first_schema_child(schema, entry->base->node, XSD_NS, "extension") != NULL;
}

/* A derivation states only facets that apply to its base, keeps each facet its base fixes at the base's value
   (Datatypes 4.3.1-4.3.12, {fixed}) and narrows the rest. Runs once the facets are folded, so each side reads as its
   whole chain does. */
static int xsd_check_restrictions(th_schema *schema) {
    /* first, so the checks below never read xs:anySimpleType's facets, which it has none of, as a base's */
    for (size_t index = 0; index < schema->facet_count; index++) {
        const xfacet_entry *entry = &schema->facet_entries[index];
        if (xsd_restricts_any_simple_type(schema, entry) && !xsd_in_annotation(schema, entry->node)) {
            char subject[256];
            PyErr_Format(PyExc_ValueError, "%s restricts xs:anySimpleType; restrict a primitive type such as xs:string",
                         xsd_facet_subject(schema, entry->node, subject, sizeof(subject)));
            return -1;
        }
    }
    for (size_t index = 0; index < schema->facet_count; index++) {
        const xfacet_entry *entry = &schema->facet_entries[index];
        const unsigned stated = entry->own != NULL ? facet_stated(entry->own) : 0;
        if (entry->own != NULL) {
            const unsigned given = stated | (entry->own->enum_count > 0 ? XSD_FACET_ENUMERATION : 0);
            /* xs:appinfo and xs:documentation content is no schema component, so the checks below refuse none of it */
            const unsigned stray = given & ~xsd_applicable_facets(entry);
            if (stray != 0 && !xsd_in_annotation(schema, entry->node)) {
                int facet = 0;
                while (!(stray >> facet & 1)) {
                    facet++;
                }
                char subject[256];
                PyErr_Format(PyExc_ValueError, "%s states %s, which does not apply to its base type",
                             xsd_facet_subject(schema, entry->node, subject, sizeof(subject)),
                             stray == XSD_FACET_ENUMERATION ? "enumeration" : FACET_FIX_NAMES[facet]);
                return -1;
            }
            const int outside = xsd_bound_outside_type(entry);
            if (outside >= 0 && !xsd_in_annotation(schema, entry->node)) {
                char subject[256];
                PyErr_Format(PyExc_ValueError, "%s gives %s a value its base type does not allow",
                             xsd_facet_subject(schema, entry->node, subject, sizeof(subject)),
                             FACET_FIX_NAMES[outside]);
                return -1;
            }
        }
        facetset builtin;
        facet_limits limits;
        const facetset *base = stated != 0 ? xsd_restricted(entry, &builtin, &limits) : NULL;
        if (base == NULL) {
            continue;
        }
        unsigned kept = base->fixed & stated;
        if (kept != 0 && xsd_in_annotation(schema, entry->node)) {
            kept = 0;
        }
        for (int facet = 0; kept != 0 && facet < (int)(sizeof(FACET_FIX_NAMES) / sizeof(FACET_FIX_NAMES[0])); facet++) {
            if ((kept >> facet & 1) && !xsd_facet_same(entry->facets.base_id, &entry->facets, base, facet)) {
                char subject[256];
                PyErr_Format(PyExc_ValueError, "%s changes %s, which its base type fixes",
                             xsd_facet_subject(schema, entry->node, subject, sizeof(subject)), FACET_FIX_NAMES[facet]);
                return -1;
            }
        }
        int widened = xsd_widened_facet(entry->own, &entry->facets, base);
        facetset bounds;
        facet_range ranges[RANGE_COUNT];
        Py_UCS4 text[2][24];
        if (widened < 0 && xsd_builtin_bounds(entry->facets.base_id, &bounds, ranges, text)) {
            widened = xsd_widened_bound(entry->own, &entry->facets, &bounds);
        }
        if (widened >= 0) {
            char subject[256];
            PyErr_Format(PyExc_ValueError, "%s gives %s a value its base type does not allow",
                         xsd_facet_subject(schema, entry->node, subject, sizeof(subject)), FACET_FIX_NAMES[widened]);
            return -1;
        }
    }
    return 0;
}

/* The enumeration values of every derivation against its base (Datatypes 4.3.5.4), each derivation once those it is
   checked through have keyed theirs. */
static int xsd_check_enumerations(th_schema *schema, xsd_value_check *check) {
    int cyclic = 0;
    xfacet_entry **order = xsd_entries_in_check_order(schema, &cyclic);
    if (order == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    for (size_t index = 0; index < schema->facet_count; index++) {
        const xfacet_entry *entry = order[index];
        if (entry->own == NULL || entry->own->enum_count == 0) {
            continue;
        }
        int status = 0;
        th_node *listed = xsd_stray_enumeration(check, schema, entry, &status);
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            return -1;    /* GCOVR_EXCL_LINE */
        }
        if (listed != NULL && !xsd_in_annotation(schema, entry->node)) {
            char subject[256], value[256];
            Py_ssize_t len = 0;
            const Py_UCS4 *text = xsd_attr(schema->tree, listed, "value", &len);
            PyErr_Format(PyExc_ValueError, "%s gives enumeration the value '%s', which its base type does not allow",
                         xsd_facet_subject(schema, entry->node, subject, sizeof(subject)),
                         name_utf8(text, len, value, sizeof(value)));
            return -1;
        }
    }
    return 0;
}

/* Whether a simple type is xs:ID or derives from it by restriction: a list or union of IDs does not. */
static int xsd_derives_from_id(const th_schema *schema, int builtin, th_node *simple) {
    int id = builtin;
    if (simple != NULL) {
        const xfacet_entry *entry = xsd_facet_entry(schema, simple);
        if (entry->root != NULL) {
            return 0;
        }
        id = entry->facets.base_id;
    }
    while (id != DT_ID && id != DT_ANY_SIMPLE_TYPE) {
        id = XSD_BUILTIN_BASES[id];
    }
    return id == DT_ID;
}

/* Whether an attribute reference's value constraint breaks its declaration's fixed one (Structures 3.5.6
   au-props-correct.2): it is a default, or a fixed value other than the declaration's. `key` is the reference's
   value's, from checking it; the values compare by key, as enumerations do, and one whose check ran out of pattern
   steps or stack matches. -1 when memory runs out. */
static int xsd_use_breaks_fixed(xsd_value_check *check, th_schema *schema, th_node *decl, int builtin, th_node *simple,
                                int fixed, const strspan *key, const Py_UCS4 *value, Py_ssize_t len) {
    if (!fixed) {
        return 1;
    }
    if (key->ptr == NULL) {
        return 0;
    }
    /* the declaration's check writes its key where this one is */
    Py_UCS4 *copy = arena_alloc(&check->session.mem, (size_t)key->len * sizeof(Py_UCS4));
    if (copy == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    memcpy(copy, key->ptr, (size_t)key->len * sizeof(Py_UCS4));
    const strspan use = {copy, key->len, NULL};
    strspan own;
    const int valid = xsd_value_valid(check, schema, decl, builtin, simple, value, len, &own, NULL);
    if (valid < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        return -1;   /* GCOVR_EXCL_LINE */
    }
    /* a fixed value its type refuses is reported at the declaration */
    return valid > 0 && own.ptr != NULL && dt_key_cmp(&use, &own) != 0;
}

/* A declaration's default or fixed value that its type does not allow (Structures 3.3.6 e-props-correct.2 for an
   element, 3.2.6 a-props-correct.2 for an attribute), or that its type, being or deriving from xs:ID, takes none
   (e-props-correct.5, a-props-correct.3). *reason is 0 for a default and 1 for a fixed value the type refuses, 2 for
   an ID, and 3 for a default and 4 for a fixed value of an attribute reference whose declaration fixes another
   (au-props-correct.2). An attribute ref's value is read against the declaration xsd_resolve_decls found for it. An
   element whose content is mixed or xs:anyType's takes any string, and xsd_check_value_constraints already refused one
   whose content cannot hold a value. *status is -1 when memory runs out. */
static th_node *xsd_stray_value_constraint(xsd_value_check *check, th_schema *schema, int *reason, int *status) {
    for (Py_ssize_t index = 0; index < schema->sqname_count; index++) {
        const xnode *own = &schema->xnodes[index];
        if ((own->kind != XSD_ELEMENT && own->kind != XSD_ATTRIBUTE) || own->value_constraint == 0) {
            continue;
        }
        th_node *decl = schema->sqnames[index].node;
        Py_ssize_t len = 0;
        *reason = (own->value_constraint & XSD_VALUE_FIXED) != 0;
        const Py_UCS4 *value = xsd_attr(schema->tree, decl, *reason ? "fixed" : "default", &len);
        int builtin = DT_STRING;
        th_node *simple = NULL;
        if (own->kind == XSD_ATTRIBUTE) {
            simple = xsd_attr_type(schema, own->want.decl, &builtin);
        } else {
            const xtype *def = &schema->types[own->type];
            if (def->complex && (def->node == NULL || xsd_extends_any_type(schema, def->node))) {
                continue;
            }
            simple = def->complex ? xsd_child(schema, def->node, XSD_SIMPLE_CONTENT) : def->node;
            if (def->complex && simple == NULL) {
                continue;
            }
            builtin = def->node == NULL ? own->type : DT_STRING;
        }
        if (xsd_derives_from_id(schema, builtin, simple) && !xsd_in_annotation(schema, decl)) {
            *reason = 2;
            return decl;
        }
        Py_ssize_t fixed_len = 0;
        const Py_UCS4 *fixed = own->kind == XSD_ATTRIBUTE && own->want.decl != decl
                                   ? xsd_attr(schema->tree, own->want.decl, "fixed", &fixed_len)
                                   : NULL;
        strspan key = {NULL, 0, NULL};
        const int valid =
            xsd_value_valid(check, schema, decl, builtin, simple, value, len, fixed != NULL ? &key : NULL, NULL);
        if (valid < 0) {  /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
            *status = -1; /* GCOVR_EXCL_LINE */
            return NULL;  /* GCOVR_EXCL_LINE */
        }
        if (xsd_in_annotation(schema, decl)) {
            continue;
        }
        if (valid == 0) {
            return decl;
        }
        if (fixed != NULL) {
            const int breaks =
                xsd_use_breaks_fixed(check, schema, own->want.decl, builtin, simple, *reason, &key, fixed, fixed_len);
            if (breaks < 0) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
                *status = -1; /* GCOVR_EXCL_LINE */
                return NULL;  /* GCOVR_EXCL_LINE */
            }
            if (breaks) {
                *reason += 3;
                return decl;
            }
        }
    }
    return NULL;
}

/* The values a schema writes, checked against their types once xsd_compile has run and regex_cache_schema has compiled
   the patterns those types may hold. */
static int xsd_check_values(th_schema *schema) {
    xsd_value_check check = {.open = 0};
    int status = xsd_check_enumerations(schema, &check);
    int reason = 0;
    th_node *decl = status == 0 ? xsd_stray_value_constraint(&check, schema, &reason, &status) : NULL;
    xsd_value_check_close(&check);
    if (status < 0 || decl == NULL) {
        return status;
    }
    char name[256];
    Py_ssize_t len = 0;
    const Py_UCS4 *written = xsd_attr(schema->tree, decl, "name", &len);
    if (written == NULL) {
        written = xsd_attr(schema->tree, decl, "ref", &len);
    }
    const char *kind = is_schema_el(schema, decl, XSD_NS, "element") ? "element" : "attribute";
    name_utf8(written, len, name, sizeof(name));
    if (reason == 2) {
        PyErr_Format(PyExc_ValueError, "%s '%s' is an ID, which takes no default or fixed value", kind, name);
    } else if (reason > 2) {
        PyErr_Format(PyExc_ValueError, "attribute '%s' has a %s value, but its declaration fixes %s", name,
                     reason == 3 ? "default" : "fixed", reason == 3 ? "the value" : "another value");
    } else {
        PyErr_Format(PyExc_ValueError, "%s '%s' has a %s value its type does not allow", kind, name,
                     reason ? "fixed" : "default");
    }
    return -1;
}

/* Validation follows item and member types by C recursion, so a definition that leads back to itself, nests too deep
   or fans out too far is a compile error. Each list and union is measured once. */
static int xsd_check_varieties(th_schema *schema) {
    const size_t bytes = schema->facet_count * sizeof(xsd_reach);
    xsd_reach *memo = arena_alloc(&schema->mem, bytes);
    xsd_visit *stack = arena_alloc(&schema->mem, schema->facet_count * sizeof(xsd_visit));
    if (memo == NULL || stack == NULL) { /* GCOVR_EXCL_BR_LINE: arena OOM is unforceable */
        PyErr_NoMemory();                /* GCOVR_EXCL_LINE */
        return -1;                       /* GCOVR_EXCL_LINE */
    }
    memset(memo, 0, bytes);
    for (size_t index = 0; index < schema->facet_count; index++) {
        const xfacet_entry *entry = &schema->facet_entries[index];
        const xfacet_entry *root = entry->root;
        /* A list or union can accept text that the inherited atomic range comparator cannot read. It may still
           restrict xs:anySimpleType content, or xs:anyType and mixed content, which read as xs:string here. */
        const int content = entry->base != NULL ? entry->base->facets.base_id : entry->base_id;
        if (root != NULL && entry->inner != NULL && entry->base_id >= 0 &&
            (entry->base == NULL || entry->base->root == NULL) && content != DT_STRING &&
            content != DT_ANY_SIMPLE_TYPE) {
            PyErr_SetString(PyExc_ValueError, "inline list or union cannot restrict atomic simple content");
            return -1;
        }
        if (root != NULL && memo[root - schema->facet_entries].trials == 0 &&
            xsd_measure_root(schema, root, memo, stack) < 0) {
            return -1;
        }
    }
    return 0;
}

/* The content type a complex type with simple content has, as a type of schema->types: the simple type its chain of
   simpleContent extensions starts from. -1 when a step restricts, which makes an anonymous content type, and -2 when
   a step has no simple content, which the check of inline types leaves alone. The built-in types, xs:anyType the last
   of them, end the chain. */
static int xsd_simple_content_type(th_schema *schema, int type) {
    while (type > XSD_ANY_TYPE && schema->types[type].complex) {
        th_node *content = xsd_child(schema, schema->types[type].node, XSD_SIMPLE_CONTENT);
        if (content == NULL) {
            return -2;
        }
        if (xsd_child(schema, content, XSD_RESTRICTION) != NULL) {
            return -1;
        }
        type = schema->types[type].base;
    }
    return type;
}

/* A simpleContent restriction of a complex type with simple content restricts the base's content type, so the inline
   simpleType it holds must derive from that type (Structures 3.4.6 derivation-ok-restriction.5.2.2.1). A base whose
   content type a restriction made is anonymous, and no inline type derives from it. Runs once the types are built. */
static int xsd_check_inline_content(th_schema *schema) {
    for (size_t index = 0; index < schema->facet_count; index++) {
        const xfacet_entry *entry = &schema->facet_entries[index];
        th_node *restriction = entry->inner_node != NULL && entry->base_id >= 0
                                   ? first_schema_child(schema, entry->node, XSD_NS, "restriction")
                                   : NULL;
        th_node *base =
            restriction != NULL ? xsd_xnode(schema, schema_node_qname(schema, restriction))->reference : NULL;
        if (base == NULL) {
            continue;
        }
        const int content = xsd_simple_content_type(schema, xsd_xnode(schema, schema_node_qname(schema, base))->type);
        const int inline_type = xsd_xnode(schema, schema_node_qname(schema, entry->inner_node))->type;
        if (content == -2 || (content >= 0 && xsd_derives(schema, inline_type, content, 0, 0)) ||
            xsd_in_annotation(schema, entry->node)) {
            continue;
        }
        char subject[256];
        PyErr_Format(PyExc_ValueError, "%s holds an inline type that does not derive from its base's %s content type",
                     xsd_facet_subject(schema, entry->node, subject, sizeof(subject)),
                     content == -1 ? "anonymous" : "simple");
        return -1;
    }
    return 0;
}

static void xsd_validate_root(valctx *ctx, th_node *root) {
    th_schema *schema = ctx->schema;
    ns_scope_enter_ancestors(schema, ctx->tree, root);
    qname name = element_qname_scoped(schema, ctx->tree, root);
    th_node *decl = named_find(&schema->elements, name.local, name.local_len);
    if (decl == NULL) {
        report(ctx, root, "structure", "no global element declaration for the document root");
        return;
    }
    edecl want;
    xsd_element_name(schema, decl, &want);
    if (!qname_eq(&name, &want)) {
        report(ctx, root, "structure", "document root is in the wrong namespace");
        return;
    }
    schema->xsd_steps = 1000000;
    xsd_validate_tree(ctx, root, decl, 0);
    if (schema->xsd_steps < 0) {
        ctx->failed = 1;
        PyErr_SetString(PyExc_ValueError, "XML Schema content model too ambiguous to validate");
        return;
    }
    xsd_check_identities(ctx, root);
}

#endif /* TURBOHTML_VALIDATE_XSD_H */
