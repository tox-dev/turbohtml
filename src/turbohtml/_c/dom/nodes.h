/* Shared internals for the Node type cluster: the wrapper structs, the per-tree handle and
   selector/XPath caches, and the hot inline helpers every split translation unit calls. */

#ifndef TURBOHTML_DOM_NODES_H
#define TURBOHTML_DOM_NODES_H

#include "tokenizer/binding.h"
#include "core/common.h"

#include "core/ascii.h"
#include "core/vec.h"
#include "core/work_steps.h"
#include "dom/tree.h"
#include "dom/ownership.h"
#include "query/xpath/xpath.h"

/* A per-tree cache of compiled CSS selectors. A repeated select()/select_one()
   with the same selector string then reuses the parse instead of re-running the
   UCS4 copy, recursive-descent parse, and allocations on every call. The cache is
   per tree because attribute atoms resolve against the tree, and is keyed by both
   the selector str and the tree's attribute generation so a mutation that interns
   a new attribute name (which could change an "absent" resolution) invalidates a
   stale entry. Move-to-front, capped, guarded by the handle's critical section. */
#define SEL_CACHE_CAP 16
#define XPATH_CACHE_CAP 16

typedef struct {
    PyObject *key;     /* the selector str (a strong reference) */
    void *compiled;    /* sel_compiled* compiled against this handle's tree; opaque here so the */
                       /* selector types stay confined to the query units that include selector.h */
    uint32_t attr_gen; /* tree attribute generation when compiled */
} sel_cache_entry;

/* A compiled XPath program is tree-independent (it resolves atoms at evaluation),
   so unlike the selector cache it needs no generation to invalidate it. */
typedef struct {
    PyObject *key; /* the expression str (a strong reference) */
    xp_program *prog;
} xpath_cache_entry;

/* One bucket of the css_path id-occurrence map: an id value (a stable pointer into
   the tree's attribute storage), its length, and the number of elements carrying it
   (so the anchor uniqueness test reads "exactly one" in O(id-length)). A NULL value
   marks a free slot. */
typedef struct {
    const Py_UCS4 *value;
    Py_ssize_t len;
    Py_ssize_t count;
} path_id_slot;

/* Lazy per-tree open-addressed map from id value to its occurrence count, built on
   the first css_path and dropped with the element index on any structural mutation.
   ci folds id case the way the quirks-mode id selector does, so the map's keys
   compare exactly as path_id_unique used to. */
typedef struct {
    path_id_slot *slots;
    size_t mask; /* capacity - 1; capacity is a power of two */
    uint64_t id_version;
    int ci;
    int keyed; /* 1 once the fill on FNV-1a walked past TH_FAST_PROBE_LIMIT and moved to the keyed hash */
} path_id_map;

typedef struct {
    th_node *node;
    Py_hash_t hash;
} node_hash_override;

/* An open-addressing table from a node imported into this tree to the hash its
   wrapper carried in the source tree, so importing keeps hash() stable. A NULL
   node marks an empty slot, and entries are never removed. */
typedef struct {
    size_t mask; /* capacity - 1; capacity is a power of two */
    Py_ssize_t len;
    node_hash_override items[];
} node_hash_overrides;

typedef union {
    struct NodeObject *node;
    uint16_t next;
} node_binding_slot;

typedef struct {
    th_node *node;
    struct NodeObject *binding;
} node_binding_overflow;

typedef struct {
    PyObject_HEAD th_tree *tree;
#ifndef Py_GIL_DISABLED
    module_state *state;
#endif
    PyObject *source;   /* the input str whose storage the tree's spans borrow */
    PyObject *encoding; /* the resolved encoding name for bytes input, else None */
    /* Lazy per-tree element index, bucketed by tag atom: index_nodes holds every
       element in document (pre-order) order grouped by atom, with the bucket for
       atom a spanning index_nodes[index_offsets[a] .. index_offsets[a + 1]).
       Built on the first whole-tree query and reused until a structural mutation
       drops it. Read and written only under the handle's critical section. */
    th_node **index_nodes;
    struct radio_index *radios;
    Py_ssize_t *index_offsets; /* th_tag_count + 2 entries; NULL until built */
    path_id_map *path_ids;     /* css_path id-occurrence map; NULL until first css_path */
    void *path_positions;
    void *md_ordinals; /* to_markdown's cache for list items (serialize/markdown.c); NULL until one needs it */
    PyObject *article_meta;
    uint64_t article_attr_version;
    void *path_child_positions; /* xpath_path "*[n]" indices; NULL until a tag name needs one */
    node_hash_overrides *hash_overrides;
    uint64_t hash_salt; /* unique to this handle; see handle_node_hash */
    /* etree positional access: the element children last reached by position, so element[i] in a loop walks on from
       the previous one. Valid while view_cursor_version equals mutation_version; see view_element_at. */
    struct view_cursor {
        th_node *parent;
        th_node *child;
        Py_ssize_t skip; /* element siblings before child (forward) or after it */
        int forward;
    } view_cursors[4];
    uint64_t view_cursor_version;
    unsigned view_cursor_next;
    /* Range child offsets: children recently mapped to or from their index, so a loop of Range calls over a long child
       list steps from the last one it used. Valid while sibling_cursor_version equals mutation_version and
       sibling_cursor_unlinks equals th_tree_unlinks(); see sibling_index in dom/range.c. */
    struct sibling_cursor {
        th_node *parent;
        th_node *child;
        Py_ssize_t index;
    } sibling_cursors[4];
    uint64_t sibling_cursor_version;
    uint64_t sibling_cursor_unlinks;
    unsigned sibling_cursor_next;
    node_binding_slot *bindings;
    node_binding_slot inline_bindings[16];
    uint16_t binding_capacity;
    uint16_t binding_next;
    uint16_t binding_free;
    node_binding_overflow *binding_overflow;
    size_t binding_overflow_mask;
    size_t binding_overflow_count;
    /* WHATWG encoding confidence: a byte-order mark, the encoding argument, or a <meta>
       declaration makes it certain; a prescan-free sniff leaves it a guess. Meaningless,
       and always 0, when encoding is None. */
    int encoding_certain;
    int index_built;
    int index_wanted;
    sel_cache_entry *sel_cache;
    int sel_cache_len;
    xpath_cache_entry *xpath_cache;
    int xpath_cache_len;
    void *css_sheets;
    Py_ssize_t css_sheet_count;
    Py_ssize_t css_sheet_chain; /* the longest chain of any sheet's rule (sel_compiled.chain), set with the sheets */
    uint32_t css_sheet_attr_gen;
    uint64_t css_sheet_attr_version; /* the tree's attribute version the <style> types were last checked at */
    int css_sheets_ready;
    void *css_computed;
    void *slot_cache;       /* the slot tables of the shadow roots read through it (dom/shadow.c), or NULL */
    uint32_t slot_scans;    /* long slot scans since the slot cache was last dropped */
    int32_t slot_scan_wait; /* plain slot scans left before the next counted one or cache read */
    uint64_t mutation_version;
    /* The attribute values imported nodes copied into this tree, kept for the handle's life so that a later import
       from the same source shares a value an earlier one copied (see import_node). */
    th_copy_memo copies;
} HandleObject;

static inline size_t hash_override_slot(const th_node *node, size_t mask) {
    uint64_t mixed = (uint64_t)(uintptr_t)node * UINT64_C(0x9E3779B97F4A7C15);
    return (size_t)(mixed >> 32) & mask;
}

static inline Py_hash_t handle_node_hash(const HandleObject *handle, const th_node *node) {
    const node_hash_overrides *overrides = handle->hash_overrides;
    if (overrides != NULL) {
        for (size_t slot = hash_override_slot(node, overrides->mask); overrides->items[slot].node != NULL;
             slot = (slot + 1) & overrides->mask) {
            if (overrides->items[slot].node == node) {
                return overrides->items[slot].hash;
            }
        }
    }
    /* Addresses repeat once a tree is freed, and a moved node keeps its hash, so each handle salts its own. */
    Py_hash_t hash = (Py_hash_t)((uint64_t)(uintptr_t)node ^ handle->hash_salt);
    return hash == -1 ? -2 : hash; /* GCOVR_EXCL_BR_LINE: no test can place a node at its salt's complement */
}

/* Put node's hash in the first free slot of its probe run. A tree never frees a
   node, and an imported node is always a fresh copy, so node is never already in
   the table. */
static inline void hash_override_put(node_hash_overrides *overrides, th_node *node, Py_hash_t hash) {
    size_t slot = hash_override_slot(node, overrides->mask);
    while (overrides->items[slot].node != NULL) {
        slot = (slot + 1) & overrides->mask;
    }
    overrides->items[slot] = (node_hash_override){node, hash};
    overrides->len++;
}

static inline int handle_add_hash_override(HandleObject *handle, th_node *node, Py_hash_t hash) {
    node_hash_overrides *overrides = handle->hash_overrides;
    size_t capacity = overrides == NULL ? 0 : overrides->mask + 1;
    if ((size_t)(overrides == NULL ? 0 : overrides->len) * 2 >= capacity) {
        /* keep the load at or under a half, so a probe stays short */
        size_t grown = capacity == 0 ? 16 : capacity * 2;
        if (grown > (SIZE_MAX - sizeof(node_hash_overrides)) / sizeof(node_hash_override)) { /* GCOVR_EXCL_BR_LINE */
            return -1; /* GCOVR_EXCL_LINE: a table this size cannot be allocated */
        }
        node_hash_overrides *table = PyMem_Calloc(1, sizeof(node_hash_overrides) + grown * sizeof(node_hash_override));
        if (table == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        table->mask = grown - 1;
        for (size_t slot = 0; slot < capacity; slot++) {
            if (overrides->items[slot].node != NULL) {
                hash_override_put(table, overrides->items[slot].node, overrides->items[slot].hash);
            }
        }
        PyMem_Free(overrides);
        handle->hash_overrides = overrides = table;
    }
    hash_override_put(overrides, node, hash);
    return 0;
}

node_binding_overflow *node_overflow_slot(HandleObject *handle, th_node *node);
void node_free_binding(HandleObject *handle, th_node *node);

static inline NodeObject **node_binding_pointer(HandleObject *handle, th_node *node) {
    if (node->binding_id == UINT16_MAX) {
        return &node_overflow_slot(handle, node)->binding;
    }
    return &handle->bindings[node->binding_id].node;
}

static inline NodeObject *node_binding(HandleObject *handle, th_node *node) {
    return node->binding_id == 0 ? NULL : *node_binding_pointer(handle, node);
}

NodeObject **node_grow_bindings(HandleObject *handle, th_node *node);

static inline NodeObject **node_reserve_binding(HandleObject *handle, th_node *node) {
#ifdef Py_GIL_DISABLED
    if (node->binding_id != 0) {
        return node_binding_pointer(handle, node);
    }
#endif
    if (handle->binding_free != 0) {
        node->binding_id = handle->binding_free;
        handle->binding_free = handle->bindings[node->binding_id].next;
    } else if (handle->binding_next < handle->binding_capacity) {
        node->binding_id = handle->binding_next++;
    } else {
        return node_grow_bindings(handle, node);
    }
    NodeObject **binding = &handle->bindings[node->binding_id].node;
#ifdef Py_GIL_DISABLED
    *binding = NULL;
#endif
    return binding;
}

static inline void node_release_binding(HandleObject *handle, th_node *node) {
#ifndef Py_GIL_DISABLED
    /* Repeated walks can reuse slots without growing the retained cache beyond 128 KiB. */
    if (node->binding_id < 16384) {
        handle->bindings[node->binding_id].node = NULL;
        return;
    }
#endif
    node_free_binding(handle, node);
}

static inline int node_bind(NodeObject *self, PyObject *handle, th_node *node, NodeObject **binding) {
    HandleObject *owner = (HandleObject *)handle;
#ifdef Py_GIL_DISABLED
    self->ownership_lock = PyThread_allocate_lock();
    if (self->ownership_lock == NULL) {
        PyErr_NoMemory();
        return -1;
    }
#endif
    if (binding == NULL) {
        binding = node_reserve_binding(owner, node);
    }
    if (binding == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
#ifdef Py_GIL_DISABLED
        PyThread_free_lock(self->ownership_lock);
#endif
        return -1; /* GCOVR_EXCL_LINE */
    }
#ifdef Py_GIL_DISABLED
    if (*binding != NULL) {
        self->identity = (*binding)->identity;
    } else {
        self->identity = PyMem_Malloc(sizeof(node_identity));
        if (self->identity == NULL) {
            node_release_binding(owner, node);
            PyThread_free_lock(self->ownership_lock);
            PyErr_NoMemory();
            return -1;
        }
        self->identity->hash = handle_node_hash(owner, node);
    }
#endif
    self->handle = Py_NewRef(handle);
    self->node = node;
#ifdef Py_GIL_DISABLED
    self->previous_binding = NULL;
    self->next_binding = *binding;
    if (*binding != NULL) {
        (*binding)->previous_binding = self;
    }
#endif
    *binding = self;
    return 0;
}

static inline void node_unbind(NodeObject *self) {
#ifdef Py_GIL_DISABLED
    node_guard guard;
    node_guard_begin(&guard, self, NULL);
#endif
    HandleObject *handle = (HandleObject *)self->handle;
#ifdef Py_GIL_DISABLED
    if (self->previous_binding != NULL) {
        self->previous_binding->next_binding = self->next_binding;
    } else {
        *node_binding_pointer(handle, self->node) = self->next_binding;
    }
    if (self->next_binding != NULL) {
        self->next_binding->previous_binding = self->previous_binding;
    }
    if (node_binding(handle, self->node) == NULL) {
        PyMem_Free(self->identity);
        node_release_binding(handle, self->node);
    }
#else
    node_release_binding(handle, self->node);
#endif
#ifdef Py_GIL_DISABLED
    node_guard_end(&guard);
    PyThread_free_lock(self->ownership_lock);
#endif
    Py_DECREF(self->handle);
}

enum walk_mode { WALK_DESCENDANTS, WALK_ANCESTORS, WALK_NEXT_SIBLINGS, WALK_PREVIOUS_SIBLINGS, WALK_PRECEDING };

/* The axes find()/find_all() search over; the order matches the Axis enum members
   so a member's value is its enum index. */
enum th_axis {
    TH_AXIS_DESCENDANTS,
    TH_AXIS_CHILDREN,
    TH_AXIS_ANCESTORS,
    TH_AXIS_NEXT_SIBLINGS,
    TH_AXIS_PREVIOUS_SIBLINGS,
    TH_AXIS_FOLLOWING,
    TH_AXIS_PRECEDING,
};

/* Member counts of the three public enums, also the size of their cached-member
   arrays in module_state. */
#define TH_NAMESPACE_COUNT 3
#define TH_AXIS_COUNT 7
#define TH_FORMATTER_COUNT 3

typedef struct {
    PyObject_HEAD PyObject *handle;
    th_node *root;    /* subtree bound for pre-order walks, preceding_skip's origin (unused for ancestors) */
    th_node *current; /* next node to yield, or NULL when exhausted */
    int mode;
} WalkerObject;

typedef struct {
    PyObject_HEAD PyObject *owner;
    PyObject *scope;
    PyObject *tags;
    PyObject *pending;
    uint64_t tag_atoms[4];
    int started;
    int include_self;
#ifdef Py_GIL_DISABLED
    PyThread_type_lock lock;
#endif
} ElementWalkerObject;

typedef struct {
    PyObject_HEAD PyObject *handle;
    th_node *root;    /* the subtree whose Text descendants are yielded */
    th_node *current; /* next node to consider in pre-order, or NULL when exhausted */
    int strip;        /* drop surrounding whitespace and skip blank runs */
} StringWalkerObject;

typedef struct {
    PyObject_HEAD PyObject *handle; /* keeps the tree and root node alive and carries the per-tree lock */
    PyObject *layout;               /* keeps the Indent options alive, NULL when compact */
    th_node *root;                  /* the subtree being serialized */
    th_serialize_opts opts;         /* escape / attribute-order / meta options; opts.charset is a static "utf-8" */
    th_ser_cursor cursor;           /* the walk's resume point between chunks */
    const th_indent_opts *indent;
    uint64_t mutation_version; /* the handle's mutation_version when the stream started */
} SerializeIterObject;

typedef struct {
    PyObject_HEAD NodeObject *owner;
    int flat;
} AttrsObject;

/* The serialize(minify=...) options object: four independent round-trip-safe markup
   transforms plus an opt-in inline-<script> JS pass and an opt-in <style>/style="" CSS
   pass. minify_js/minify_css gate their passes and cache the JSMinify toggles and the
   CSSMinify baseline as plain fields, so the object stays immutable, reference-free and
   outside the garbage collector like Token (each getter rebuilds a value-equal config on
   demand from the module-state type). */
typedef struct {
    PyObject_HEAD unsigned char collapse_whitespace;
    unsigned char omit_optional_tags;
    unsigned char unquote_attributes;
    unsigned char strip_comments;
    unsigned char minify_js; /* run the inline-<script> JS pass */
    unsigned char minify_js_fold;
    unsigned char minify_js_mangle;
    unsigned char minify_css; /* run the CSS pass over <style> bodies and style="" values */
    int minify_css_baseline;  /* the CSSMinify baseline year bounding the output syntax, 0 for None */
} MinifyObject;

/* The tag sets hold only exact strings, so the layout cannot participate in a reference cycle. */
typedef struct {
    PyObject_HEAD th_indent_opts opts;
} IndentObject;

/* A precompiled, reusable XPath 1.0 expression (issue #267). It owns the immutable
   compiled program, which holds no tree pointers and no mutable state, so one
   instance is shareable across threads: evaluation reads only the program and the
   per-call context node and variables. smart_strings and the extensions dict are
   bound here at construction. It keeps Python references (the source string and the
   extensions dict, which a callable could cycle back to), so it is garbage-collected. */
typedef struct {
    PyObject_HEAD xp_program *prog;
    PyObject *expression; /* the source expression str, for .path and repr */
    PyObject *extensions; /* {(namespace, name): callable}, or NULL when none was bound */
    int smart_strings;
} XPathObject;

static inline module_state *state_of(PyObject *self) {
    return PyType_GetModuleState(Py_TYPE(self));
}

static inline th_tree *tree_of(PyObject *self) {
    return ((HandleObject *)((NodeObject *)self)->handle)->tree;
}

static inline PyObject *ucs4_to_str(const Py_UCS4 *data, Py_ssize_t len) {
    return PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, data, len);
}

/* Realize one of the th_node_* accessors (which return a PyMem UCS4 buffer) into
   a str, freeing the buffer. */
static inline PyObject *str_from_accessor(Py_UCS4 *(*accessor)(th_tree *, th_node *, Py_ssize_t *), th_tree *tree,
                                          th_node *node) {
    Py_ssize_t len;
    Py_UCS4 *buf = accessor(tree, node, &len);
    if (buf == NULL) {
        /* inner_xml leaves its ValueError set; a bare NULL with no exception is the unforceable allocation failure */
        if (PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: the no-exception NULL is an unforceable allocation failure */
            return NULL;
        }
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *result = ucs4_to_str(buf, len);
    PyMem_Free(buf);
    return result;
}

static inline PyObject *type_for_node(module_state *state, const th_node *node) {
    switch ((enum th_node_type)node->type) { /* GCOVR_EXCL_BR_LINE: node types are exhaustive */
    case TH_NODE_DOCUMENT:
        return state->document_type;
    case TH_NODE_ELEMENT:
        return state->element_type;
    case TH_NODE_TEXT:
        return state->text_type;
    case TH_NODE_COMMENT:
        return state->comment_type;
    case TH_NODE_DOCTYPE:
        return state->doctype_type;
    case TH_NODE_PI:
        return state->pi_type;
    case TH_NODE_CDATA:
        return state->cdata_type;
    case TH_NODE_CONTENT:
        return (node->tag_flags & TH_SHADOW_ROOT) != 0 ? state->shadow_root_type : state->document_fragment_type;
    }
    return state->node_type; /* GCOVR_EXCL_LINE: every node type returns above */
}

/* an unoptimized build keeps the call, so gcov counts each branch once rather than once per inlined call site */
#if defined(_MSC_VER)
#define TH_NODE_WRAP_INLINE __forceinline
#elif defined(__GNUC__) && defined(__OPTIMIZE__)
#define TH_NODE_WRAP_INLINE inline __attribute__((always_inline))
#else
#define TH_NODE_WRAP_INLINE inline
#endif

/* Forced: every node handed to Python passes through here, and LTO's unit-wide inline budget runs out before it reaches
   some callers, such as XPath's result conversion, whenever code elsewhere in the extension grows. */
static TH_NODE_WRAP_INLINE PyObject *node_wrap_nonnull(module_state *state, PyObject *handle, th_node *node,
                                                       int element) {
    NodeObject **binding = NULL;
#ifndef Py_GIL_DISABLED
    if (node->binding_id != 0) {
        binding = node_binding_pointer((HandleObject *)handle, node);
        if (*binding != NULL) {
            return Py_NewRef((PyObject *)*binding);
        }
    }
#endif
    PyTypeObject *type = (PyTypeObject *)(element ? state->element_type : type_for_node(state, node));
    NodeObject *self;
#ifndef Py_GIL_DISABLED
    if (state->node_freelist != NULL) {
        self = (NodeObject *)state->node_freelist;
#ifdef FUZZING_BUILD_MODE_UNSAFE_FOR_PRODUCTION
        TH_FUZZ_UNPOISON(self, sizeof(NodeObject));
#endif
        state->node_freelist = (PyObject *)self->node; /* the next link rode in the node field */
        state->node_freelist_len--;
        PyObject_Init((PyObject *)self, type); /* revive: refcount 1, restamp ob_type (+incref heaptype) */
    } else
#endif
    {
        self = (NodeObject *)type->tp_alloc(type, 0);
        if (self == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    if (node_bind(self, handle, node, binding) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        type->tp_free(self);                          /* GCOVR_EXCL_LINE */
        Py_DECREF(type);                              /* GCOVR_EXCL_LINE */
        return NULL;                                  /* GCOVR_EXCL_LINE */
    }
    return (PyObject *)self;
}

static inline PyObject *node_wrap_locked(module_state *state, PyObject *handle, th_node *node) {
    if (node == NULL) {
        Py_RETURN_NONE;
    }
    return node_wrap_nonnull(state, handle, node, 0);
}

static inline PyObject *element_wrap(module_state *state, PyObject *handle, th_node *node) {
    PyObject *result;
    Py_BEGIN_CRITICAL_SECTION(handle);
    result = node_wrap_nonnull(state, handle, node, 1);
    Py_END_CRITICAL_SECTION();
    return result;
}

static inline PyObject *node_wrap(module_state *state, PyObject *handle, th_node *node) {
    PyObject *result;
    Py_BEGIN_CRITICAL_SECTION(handle);
    result = node_wrap_locked(state, handle, node);
    Py_END_CRITICAL_SECTION();
    return result;
}

/* The node before this one in document order: the deepest last descendant of the
   previous sibling, else the parent. */
static inline th_node *previous_element(th_node *node) {
    if (node->prev_sibling != NULL) {
        th_node *back = node->prev_sibling;
        while (back->last_child != NULL) {
            back = back->last_child;
        }
        return back;
    }
    return node->parent;
}

/* The node after this one's whole subtree in document order: the next sibling, or
   the nearest ancestor's next sibling, or NULL at the end of the document. */
static inline th_node *subtree_next(th_node *node) {
    while (node != NULL) {
        if (node->next_sibling != NULL) {
            return node->next_sibling;
        }
        node = node->parent;
    }
    return NULL;
}

/* The next node after node's whole subtree in document order, bounded to root's
   subtree (NULL once the walk leaves root). Like subtree_next but stopping at
   root, so pruning one node's subtree never escapes into the rest of the tree. */
static inline th_node *subtree_after(th_node *node, th_node *root) {
    while (node != root) {
        if (node->next_sibling != NULL) {
            return node->next_sibling;
        }
        node = node->parent;
    }
    return NULL;
}

static inline int is_ancestor(th_node *candidate, th_node *node) {
    for (th_node *parent = node->parent; parent != NULL; parent = parent->parent) {
        if (parent == candidate) {
            return 1;
        }
    }
    return 0;
}

static inline Py_ssize_t node_index(th_node *node) {
    Py_ssize_t index = 0;
    for (th_node *previous = node->prev_sibling; previous != NULL; previous = previous->prev_sibling) {
        TH_WORK_STEP();
        index++;
    }
    return index;
}

/* A shadow root, document, or detached node can each top a connected tree. */
static inline th_node *node_root(th_node *node) {
    while (node->parent != NULL) {
        TH_WORK_STEP();
        node = node->parent;
    }
    return node;
}

/* Climb two different nodes of one tree, at the depths given, to the children of their lowest common ancestor. Returns
   1 when *right is an ancestor of *left, -1 for the reverse, else 0 with *left and *right on two siblings. */
static inline int node_climb_to_siblings(th_node **left, Py_ssize_t left_depth, th_node **right,
                                         Py_ssize_t right_depth) {
    th_node *left_at = *left;
    th_node *right_at = *right;
    while (left_depth > right_depth) {
        left_at = left_at->parent;
        left_depth--;
        if (left_at == *right) {
            return 1;
        }
    }
    while (right_depth > left_depth) {
        right_at = right_at->parent;
        right_depth--;
        if (right_at == *left) {
            return -1;
        }
    }
    while (left_at->parent != right_at->parent) {
        left_at = left_at->parent;
        right_at = right_at->parent;
    }
    *left = left_at;
    *right = right_at;
    return 0;
}

/* The tree order of two different nodes whose depths the caller already knows: -1 when left comes first, else 1. */
static inline int node_order_at(th_node *left, Py_ssize_t left_depth, th_node *right, Py_ssize_t right_depth) {
    int order = node_climb_to_siblings(&left, left_depth, &right, right_depth);
    if (order != 0) {
        return order;
    }
    /* Nearby roots need only the distance between them, even at the end of a long child list. */
    th_node *before = left;
    th_node *after = left;
    for (;;) {
        TH_WORK_STEP();
        before = before->prev_sibling;
        after = after->next_sibling;
        if (before == NULL || after == right) {
            return -1;
        }
        if (after == NULL || before == right) {
            return 1;
        }
    }
}

/* Walk back in document order from current past origin's ancestors, which keeps the preceding axis disjoint from the
   ancestors axis. A backward walk meets those ancestors nearest first, so the one due next is always the parent of the
   last one passed; *origin climbs with the walk, which keeps each test one compare however deep the origin sits. */
static inline th_node *preceding_skip(th_node *current, th_node **origin) {
    while (current != NULL && current == (*origin)->parent) {
        TH_WORK_STEP();
        *origin = current;
        current = previous_element(current);
    }
    return current;
}

/* Attribute names the HTML standard treats as space-separated token lists. They
   surface in Element.attrs as a list[str] instead of a single string, so class
   membership and similar reads hit a list rather than re-splitting. The set is by
   name (its interned atom), not by element; invalid markup such as <div rel> is
   the only case where that differs from a tag-specific table. */
static inline int attr_is_token_list(uint32_t name_atom) {
    switch (name_atom) {
    case TH_ATTR_CLASS:
    case TH_ATTR_REL:
    case TH_ATTR_REV:
    case TH_ATTR_HEADERS:
    case TH_ATTR_ACCESSKEY:
    case TH_ATTR_DROPZONE:
    case TH_ATTR_SIZES:
    case TH_ATTR_SANDBOX:
    case TH_ATTR_ARCHIVE:
    case TH_ATTR_ACCEPT_CHARSET:
        return 1;
    default:
        return 0;
    }
}

/* Split a token-list attribute value on ASCII whitespace, dropping empty runs:
   "  a  b " yields ["a", "b"] and "" yields []. */
static inline PyObject *split_token_list(const Py_UCS4 *value, Py_ssize_t value_len) {
    PyObject *tokens = PyList_New(0);
    if (tokens == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t cursor = 0;
    while (cursor < value_len) {
        while (cursor < value_len && is_space(value[cursor])) {
            cursor++;
        }
        Py_ssize_t start = cursor;
        while (cursor < value_len && !is_space(value[cursor])) {
            cursor++;
        }
        if (cursor > start) {
            PyObject *token = ucs4_to_str(&value[start], cursor - start);
            if (token == NULL || PyList_Append(tokens, token) < 0) { /* GCOVR_EXCL_BR_LINE: alloc failure */
                Py_XDECREF(token);                                   /* GCOVR_EXCL_LINE: alloc-failure path */
                Py_DECREF(tokens);                                   /* GCOVR_EXCL_LINE: alloc-failure path */
                return NULL;                                         /* GCOVR_EXCL_LINE: alloc-failure path */
            }
            Py_DECREF(token);
        }
    }
    return tokens;
}

/* Build the Element.attrs mapping: token-list attributes (class and friends)
   become a list[str], everything else is a str; a valueless or empty attribute is
   the empty string (or the empty list for a token-list attribute). */
/* One attribute's name as a str. Surrogatepass reads back a lone surrogate the parser or a DOM edit kept in a name. */
static inline PyObject *attr_name_obj(th_tree *tree, const th_node_attr *attr) {
    Py_ssize_t name_len;
    const char *bytes = th_attr_name(tree, attr->name_atom, &name_len);
    return PyUnicode_DecodeUTF8(bytes, name_len, "surrogatepass");
}

/* One attribute's value as the public object: a list[str] for a token-list attribute
   (class, rel, ...), else the str. A valueless (<x a>) or empty (<x a="">) attribute
   has value == NULL and reports "", the way getAttribute returns the empty string. */
static inline PyObject *attr_value_obj(const th_node_attr *attr) {
    if (attr_is_token_list(attr->name_atom)) {
        return attr->value == NULL ? PyList_New(0) : split_token_list(attr->value, attr->value_len);
    }
    return attr->value == NULL ? PyUnicode_FromString("") : ucs4_to_str(attr->value, attr->value_len);
}

/* The index of the attribute named name in node, or -1 when it has none. */
static inline Py_ssize_t find_attr_index(th_tree *tree, th_node *node, const char *name, Py_ssize_t name_len) {
    return th_node_attr_find(tree, node, name, name_len);
}

/* The attribute carrying name_atom on a node, or NULL when absent. */
static inline const th_node_attr *find_node_attr(th_node *node, uint32_t atom) {
    for (Py_ssize_t index = 0; index < node->attr_count; index++) {
        TH_WORK_STEP();
        if (node->attrs[index].name_atom == atom) {
            return &node->attrs[index];
        }
    }
    return NULL;
}

/* Release the css_path id-occurrence map, if any. */
static inline void path_id_map_free(path_id_map *map) {
    if (map != NULL) {
        PyMem_Free(map->slots);
        PyMem_Free(map);
    }
}

/* Build the per-atom element index for the whole tree. Returns 0 on success (the
   index is cached on the handle), -1 on allocation failure. The caller holds the
   handle's critical section. */
static inline int handle_build_index(HandleObject *handle) {
    th_node *document = th_tree_document(handle->tree);
    Py_ssize_t *offsets = PyMem_Calloc((size_t)th_tag_count + 2, sizeof(Py_ssize_t));
    if (offsets == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t total = 0;
    for (th_node *node = document->first_child; node != NULL; node = preorder_next(node, document)) {
        TH_WORK_STEP();
        if (node->type == TH_NODE_ELEMENT) {
            offsets[node->atom + 1]++;
            total++;
        }
    }
    for (int atom = 0; atom <= th_tag_count; atom++) {
        offsets[atom + 1] += offsets[atom];
    }
    th_node **nodes = PyMem_Malloc(((size_t)total + 1) * sizeof(th_node *));
    if (nodes == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(offsets); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;           /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t *cursor = PyMem_Malloc(((size_t)th_tag_count + 1) * sizeof(Py_ssize_t));
    if (cursor == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(offsets); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(nodes);   /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;           /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (int atom = 0; atom <= th_tag_count; atom++) {
        cursor[atom] = offsets[atom];
    }
    for (th_node *node = document->first_child; node != NULL; node = preorder_next(node, document)) {
        TH_WORK_STEP();
        if (node->type == TH_NODE_ELEMENT) {
            nodes[cursor[node->atom]++] = node;
        }
    }
    PyMem_Free(cursor);
    handle->index_offsets = offsets;
    handle->index_nodes = nodes;
    handle->index_built = 1;
    return 0;
}

/* Whether a query rooted at origin may use the whole-tree atom index: the index
   covers every element under the document node, so only a query whose origin is
   that document node enumerates the right candidate set. */
static inline int handle_index_usable(HandleObject *handle, th_node *origin) {
    return origin == th_tree_document(handle->tree);
}

/* A limited query often stops near the root. Defer indexing until the next lookup after a long document walk. */
static inline void handle_note_walk(HandleObject *handle, th_node *origin, Py_ssize_t walked) {
    handle->index_wanted |= walked > 64 && handle_index_usable(handle, origin);
}

/* Whether an eligible query (a known subject tag, rooted at the document) can read
   the whole-tree atom index, building it on the first such query and reusing it
   after. Returns 0 when the query is ineligible, the origin is a subtree, or a
   build fails (out of memory); the caller then falls back to a pre-order walk. */
static inline int handle_use_index(HandleObject *handle, th_node *origin, int eligible) {
    if (!eligible || !handle_index_usable(handle, origin)) {
        return 0;
    }
    if (handle->index_built) {
        return 1;
    }
    return handle_build_index(handle) ==
           0; /* GCOVR_EXCL_BR_LINE: an index build only fails on unforceable allocation */
}

static inline PyObject *node_wrap_indexed(module_state *state, PyObject *handle, uint16_t tag, Py_ssize_t limit) {
    HandleObject *owner = (HandleObject *)handle;
    Py_ssize_t count = owner->index_offsets[tag + 1] - owner->index_offsets[tag];
    if (limit >= 0 && limit < count) {
        count = limit;
    }
    PyObject *out;
    for (;;) {
        out = PyList_New(count);
        if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;   /* GCOVR_EXCL_LINE */
        }
#if PY_VERSION_HEX < 0x030C0000 && !defined(PYPY_VERSION)
        /* CPython 3.12 defers collection until the eval breaker; older allocations can mutate the document. */
        if (!owner->index_built && handle_build_index(owner) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_DECREF(out);                                         /* GCOVR_EXCL_LINE */
            PyErr_NoMemory();                                       /* GCOVR_EXCL_LINE */
            return NULL;                                            /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t refreshed = owner->index_offsets[tag + 1] - owner->index_offsets[tag];
        if (limit >= 0 && limit < refreshed) {
            refreshed = limit;
        }
        if (count == refreshed) {
            break;
        }
        Py_DECREF(out);
        count = refreshed;
#else
        break;
#endif
    }
    Py_ssize_t start = owner->index_offsets[tag];
    for (Py_ssize_t index = 0; index < count; index++) {
        PyObject *wrapped = node_wrap_nonnull(state, handle, owner->index_nodes[start + index], 1);
        if (wrapped == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_DECREF(out);    /* GCOVR_EXCL_LINE */
            return NULL;       /* GCOVR_EXCL_LINE */
        }
        PyList_SET_ITEM(out, index, wrapped);
    }
    return out;
}

/* Wrap node and append it to the result list; -1 on allocation failure. */
static inline int append_wrapped(PyObject *out, module_state *state, PyObject *handle, th_node *node) {
    PyObject *wrapped = element_wrap(state, handle, node);
    if (wrapped == NULL || PyList_Append(out, wrapped) < 0) { /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
        Py_XDECREF(wrapped);                                  /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;                                            /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_DECREF(wrapped);
    return 0;
}

/* Free a handle's compiled-selector and compiled-XPath caches. Lives in query/methods.c
   with the bindings that populate them. */
void handle_clear_caches(HandleObject *handle);

/* Defined in cssom.c, where the private css_sheet type lives. The edit form keeps the compiled sheets across an edit
   that involves no <style> element. */
void handle_clear_css_cache(HandleObject *handle);
void handle_clear_css_edit(HandleObject *handle, const th_node *parent, th_node *const *nodes, Py_ssize_t count);
void handle_css_data_edit(HandleObject *handle, th_node *node, const Py_UCS4 *text, Py_ssize_t len);

/* Drop a handle's cached selector index and id map after a structural mutation. Lives in
   element.c beside the mutation bindings; query/methods.c calls it from prune/remove/strip. The edit form is for a
   mutation that only links or unlinks whole nodes (see handle_clear_css_edit). */
void handle_drop_index(PyObject *handle_obj);
void handle_drop_index_edit(PyObject *handle_obj, const th_node *parent, th_node *const *nodes, Py_ssize_t count);
/* Free a handle's slot cache, which must exist. Defined in shadow.c, where the private slot table types live. */
void handle_free_slots(HandleObject *handle);

/* Drop a handle's slot cache, if it has one. Inline, so a handle without one pays one test. */
static inline void handle_drop_slots(HandleObject *handle) {
    if (handle->slot_cache != NULL) {
        handle_free_slots(handle);
    }
}
void path_positions_free(void *positions);
void handle_drop_radios(HandleObject *handle);

/* Encode an attribute-name str into a freshly allocated (PyMem_Free) UTF-8 buffer for a
   lookup on tree, folding case for HTML but not XML, or NULL with an exception set.
   Defined in element.c; query/methods.c reuses it for re(). */
char *attr_key_utf8(th_tree *tree, PyObject *key, Py_ssize_t *out_len);

/* Encode serialized markup under a codec label: PyUnicode_AsEncodedString, strict or (charrefs) "xmlcharrefreplace",
   that keeps content from writing its own ISO-2022 shift codes. Defined in node.c beside encode(); elementtree.c's
   tostring() encodes through it too. */
PyObject *markup_encode(module_state *state, PyObject *text, const char *encoding, int charrefs);
PyObject *declared_encode(PyObject *tables, const char *label, PyObject *text, const char *encoding);

/* The name the codec registry gives encoding, as a new reference: None when its CodecInfo carries no name, or NULL with
   the lookup's exception set for an unknown codec. Defined in node.c beside markup_encode. */
PyObject *codec_registry_name(const char *encoding);

/* The WHATWG name a meta_charset declaration writes for an encode() codec, or NULL with no exception set when no label
   names it. Defined in document.c beside the codec registry, which holds the label table. */
const char *meta_charset_label(const char *encoding);

PyObject *node_get_text(PyObject *self, void *Py_UNUSED(closure));
PyObject *element_get_tag(PyObject *self, void *Py_UNUSED(closure));
PyObject *element_get_attrs(PyObject *self, void *Py_UNUSED(closure));
PyObject *node_find(PyObject *self, PyObject *args, PyObject *kwargs);
PyObject *node_find_all(PyObject *self, PyObject *args, PyObject *kwargs);
PyObject *node_select(PyObject *self, PyObject *arg);
PyObject *node_select_one(PyObject *self, PyObject *arg);
PyObject *node_re(PyObject *self, PyObject *args, PyObject *kwds);
PyObject *node_re_first(PyObject *self, PyObject *args, PyObject *kwds);
PyObject *node_xpath(PyObject *self, PyObject *args, PyObject *kwds);
PyObject *node_xpath_iter(PyObject *self, PyObject *args, PyObject *kwds);
PyObject *node_xpath_one(PyObject *self, PyObject *args, PyObject *kwds);
PyObject *node_css_matches(PyObject *self, PyObject *arg);
PyObject *node_css_closest(PyObject *self, PyObject *arg);
int node_css_closest_each(PyObject *module, PyObject *nodes, PyObject *selector, PyObject *out);
PyObject *node_prune(PyObject *self, PyObject *arg);
PyObject *node_remove(PyObject *self, PyObject *arg);
PyObject *node_strip_tags(PyObject *self, PyObject *arg);
PyObject *wrap_fresh_tree_node(module_state *state, th_tree *tree, th_node *node);
PyObject *data_node_in_fresh_tree(module_state *state, int node_type, PyObject *data);
PyObject *node_copy(PyObject *self, PyObject *Py_UNUSED(ignored));
PyObject *node_deepcopy(PyObject *self, PyObject *Py_UNUSED(memo));
PyObject *make_element(PyTypeObject *type, PyObject *tag, PyObject *attrs, int xml, int keep_case);
PyObject *node_insert_before(PyObject *self, PyObject *nodes);
PyObject *node_insert_after(PyObject *self, PyObject *nodes);
PyObject *node_replace_with(PyObject *self, PyObject *nodes);
PyObject *node_wrap_in(PyObject *self, PyObject *wrapper_obj);
PyObject *node_wrap_siblings(PyObject *self, PyObject *args, PyObject *kwds);
PyObject *node_unwrap(PyObject *self, PyObject *Py_UNUSED(ignored));
PyObject *node_extract(PyObject *self, PyObject *Py_UNUSED(ignored));
PyObject *node_decompose(PyObject *self, PyObject *Py_UNUSED(ignored));
Py_UCS4 *assigned_str(PyObject *value, const char *what, Py_ssize_t *len);
PyObject *pi_get_target(PyObject *self, void *Py_UNUSED(closure));
PyObject *pi_get_data(PyObject *self, void *Py_UNUSED(closure));
PyObject *doctype_get_name(PyObject *self, void *Py_UNUSED(closure));
PyObject *doctype_get_public_id(PyObject *self, void *Py_UNUSED(closure));
PyObject *doctype_get_system_id(PyObject *self, void *Py_UNUSED(closure));
PyObject *parse_error_new(module_state *state, const th_parse_error *error);
PyObject *handle_new(module_state *state, th_tree *tree, PyObject *source, PyObject *encoding, int encoding_certain);
PyObject *node_reduce(PyObject *self, PyObject *Py_UNUSED(ignored));

/* Prepare child_obj to become a child of dest_parent in anchor's tree, returning the
   th_node to link. Defined in element.c; shadow.c reuses it for ShadowRoot.append. */
/* Import the node argument *slot (an owned reference) when it lives outside dest_handle's tree: a node is deep-copied
   in and its wrapper re-pointed at the copy; a DocumentFragment's children are copied into a new local fragment that
   replaces *slot, and the source fragment is emptied. Non-nodes and Documents are left for the caller to reject.
   Returns 1 when it imported, 0 when the argument needed no import, -1 on allocation failure. Importing suspends the
   caller's critical section, so a caller that relinks around tree state it reads must repeat until it returns 0. */
int import_foreign_node(PyObject *dest_handle, PyObject **slot);

/* Prepare child_obj to become a child of dest_parent in anchor's tree, returning the th_node to link: a node of the
   same tree moves in place and one of another tree is imported. NULL with a TypeError on a non-node or a Document.
   Defined in element.c; document.c reuses it to link a rebuilt pickle child. */
th_node *adopt_child(NodeObject *anchor, th_node *dest_parent, PyObject *child_obj);

/* Append child (a node, or a DocumentFragment whose children move in) as the last child of self: append() on an
   element, a DocumentFragment, and a ShadowRoot. */
PyObject *node_append_child(PyObject *self, PyObject *child);

/* Raise the first well-formedness error of an XML fragment parse (the parse error parse_xml raises), shifting a
   first-line column left by the length of the wrapper start tag so it counts from the fragment's own start. Frees
   tree and returns -1 when it raised; returns 0 when the parse was well-formed. */
int raise_xml_fragment_error(module_state *state, th_tree *tree, Py_ssize_t start_len);

/* Shadow DOM bindings (dom/shadow.c): attach_shadow / shadow_root / slot assignment /
   flattened traversal, plus the ShadowRoot type. */
PyObject *element_attach_shadow(PyObject *self, PyObject *args, PyObject *kwds);
PyObject *element_get_shadow_root(PyObject *self, void *closure);
PyObject *element_assigned_nodes(PyObject *self, PyObject *args, PyObject *kwds);
PyObject *element_assigned_elements(PyObject *self, PyObject *args, PyObject *kwds);
PyObject *node_get_assigned_slot(PyObject *self, void *closure);
PyObject *node_get_flattened_children(PyObject *self, void *closure);
extern PyType_Spec document_fragment_spec;
extern PyType_Spec shadow_root_spec;

extern PyType_Spec walker_spec;
extern PyType_Spec element_walker_spec;
extern PyType_Spec tree_walker_spec;
extern PyType_Spec node_iterator_spec;
extern PyType_Spec string_walker_spec;
extern PyType_Spec serialize_iter_spec;
extern PyType_Spec node_spec;
extern PyType_Spec attrs_spec;
extern PyType_Spec element_spec;
extern PyType_Spec tag_maker_spec;
extern PyType_Spec tag_factory_spec;
/* The _html module definition, for finding its state from a type a Python class derives from. */
extern struct PyModuleDef htmlmodule;
PyObject *element_vectorcall(PyObject *type, PyObject *const *args, size_t nargsf, PyObject *kwnames);
extern PyType_Spec minify_spec;
extern PyType_Spec indent_spec;
extern PyType_Spec xpath_compiled_spec;
extern PyType_Spec text_spec;
extern PyType_Spec comment_spec;
extern PyType_Spec cdata_spec;
extern PyType_Spec pi_spec;
extern PyType_Spec doctype_spec;
extern PyType_Spec parse_error_spec;

#endif /* TURBOHTML_DOM_NODES_H */
