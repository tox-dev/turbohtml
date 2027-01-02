/* Evaluates a compiled program against a tree: walks the axes, filters by predicate,
   converts between the four XPath value types, and compares and combines results. */

#include "core/common.h"
#include "core/hash.h"
#include "core/node_map.h"
#include "core/stack.h"
#include "core/vec.h"
#include "core/work_steps.h"
#include "dom/tree.h"
#include "dom/tree_internal.h"
#include "query/xpath/internal.h"
#include "query/xpath/regex.h"
#include "query/xpath/xpath.h"

#include <math.h>
#include <string.h>

/* The pattern walk calls the step helpers too, and with a second caller link-time optimization stopped inlining them
   into the forward path's step loop, so they are forced inline; a debug build keeps one copy, which the coverage gates
   need. */
#if defined(_MSC_VER)
#define XP_STEP_INLINE __forceinline
#elif defined(__OPTIMIZE__)
#define XP_STEP_INLINE inline __attribute__((always_inline))
#else
#define XP_STEP_INLINE
#endif

typedef struct {
    th_node_attr attribute;
    size_t references;
    Py_ssize_t ordinal;
    Py_ssize_t name_len;
    char name[];
} xp_attribute;

static xp_attribute *attribute_snapshot(Py_ssize_t attr) {
    uintptr_t address = (uintptr_t)attr & ~(uintptr_t)1;
    xp_attribute *snapshot;
    memcpy(&snapshot, &address, sizeof(xp_attribute *));
    return snapshot;
}

static xp_attribute *item_snapshot(xp_item item) {
    return xp_is_attribute(item.attr) && ((uintptr_t)item.attr & 1) ? attribute_snapshot(item.attr) : NULL;
}

const th_node_attr *xp_item_attribute(struct th_tree *tree, xp_item item) {
    (void)tree;
    return (uintptr_t)item.attr & 1 ? &attribute_snapshot(item.attr)->attribute : &item.node->attrs[item.attr >> 1];
}

const char *xp_item_attr_name(struct th_tree *tree, xp_item item, Py_ssize_t *len) {
    if ((uintptr_t)item.attr & 1) {
        xp_attribute *snapshot = attribute_snapshot(item.attr);
        *len = snapshot->name_len;
        return snapshot->name;
    }
    return th_attr_name(tree, item.node->attrs[item.attr >> 1].name_atom, len);
}

int xp_item_equal(xp_item left, xp_item right) {
    if (left.node != right.node) {
        return 0;
    }
    if (!xp_is_attribute(left.attr) || !xp_is_attribute(right.attr) ||
        !(((uintptr_t)left.attr | (uintptr_t)right.attr) & 1)) {
        return left.attr == right.attr;
    }
    return xp_item_attribute(NULL, left)->name_atom == xp_item_attribute(NULL, right)->name_atom;
}

uintptr_t xp_item_hash(xp_item item) {
    uintptr_t address = (uintptr_t)item.node;
    uintptr_t attr = xp_is_attribute(item.attr) ? xp_item_attribute(NULL, item)->name_atom : (uintptr_t)item.attr;
    return (address >> 4) ^ (address >> 13) ^ attr;
}

static void item_release(xp_item item) {
    xp_attribute *snapshot = item_snapshot(item);
    if (snapshot != NULL && --snapshot->references == 0) {
        PyMem_Free(snapshot);
    }
}

static int visit_set(const xp_nodeset *set, int (*visitor)(void *, struct th_node *), void *data) {
    for (Py_ssize_t index = 0; index < set->len; index++) {
        if (set->items[index].node != NULL) {
            TH_WORK_STEP();
            if (visitor(data, set->items[index].node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
    }
    return 0;
}

const xp_live_frame *xp_live_previous(const xp_live_frame *frame) {
    return frame->previous;
}

uint64_t xp_live_id(const xp_live_frame *frame) {
    return frame->id;
}

Py_ssize_t xp_live_append_count(const xp_live_frame *frame) {
    return frame->append != NULL ? frame->append->len : 0;
}

int xp_visit_frame_append(const xp_live_frame *frame, Py_ssize_t start, int (*visitor)(void *, struct th_node *),
                          void *data) {
    for (Py_ssize_t index = start; index < xp_live_append_count(frame); index++) {
        if (visitor(data, frame->append->items[index].node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                             /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

Py_ssize_t xp_live_result_count(const xp_live_frame *frame) {
    return frame->result_count;
}

/* A frame's results only grow (a function call stores its arguments one by one), so a caller that has seen the first
   `start` of them visits the rest. */
int xp_visit_frame_results(const xp_live_frame *frame, Py_ssize_t start, int (*visitor)(void *, struct th_node *),
                           void *data) {
    for (Py_ssize_t index = start; index < frame->result_count; index++) {
        if (frame->results[index].kind == XP_NODESET) {
            if (visit_set(&frame->results[index].nodes, visitor, data) < 0) { /* GCOVR_EXCL_BR_LINE: alloc failure */
                return -1;                                                    /* GCOVR_EXCL_LINE */
            }
        }
    }
    return 0;
}

int xp_visit_frame_nodes(const xp_live_frame *frame, int (*visitor)(void *, struct th_node *), void *data) {
    if (frame->node != NULL) {
        if (visitor(data, frame->node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                        /* GCOVR_EXCL_LINE */
        }
    }
    for (int index = 0; index < 2; index++) {
        if (frame->sets[index] != NULL) {
            if (visit_set(frame->sets[index], visitor, data) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                                          /* GCOVR_EXCL_LINE */
            }
        }
    }
    if (xp_visit_frame_results(frame, 0, visitor, data) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                             /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; frame->vars != NULL && index < frame->vars->len; index++) {
        const xp_result *value = &frame->vars->items[index].value;
        if (value->kind == XP_NODESET) {
            if (visit_set(&value->nodes, visitor, data) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                                     /* GCOVR_EXCL_LINE */
            }
        }
    }
    return xp_visit_frame_append(frame, 0, visitor, data);
}

#if defined(_MSC_VER)
#define TH_NOINLINE __declspec(noinline)
#elif defined(__GNUC__) || defined(__clang__)
#define TH_NOINLINE __attribute__((noinline))
#else
#define TH_NOINLINE
#endif

/* Growth stays out of line so ordinary result appends can inline. */
TH_NOINLINE int ns_grow(xp_nodeset *ns) {
    size_t cap;
    size_t bytes;
    int grew = th_grow_cap((size_t)ns->cap + 1, (size_t)ns->cap, 8, sizeof(xp_item), &cap, &bytes);
    if (!grew) {   /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
        return -1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
    }
    xp_item *grown = PyMem_Realloc(ns->items, bytes);
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    ns->items = grown;
    ns->cap = (Py_ssize_t)cap;
    return 0;
}

int ns_push(xp_nodeset *ns, struct th_node *node, Py_ssize_t attr) {
    if (ns_append(ns, node, attr) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                       /* GCOVR_EXCL_LINE */
    }
    xp_attribute *snapshot = item_snapshot((xp_item){node, attr});
    if (snapshot != NULL) {
        snapshot->references++;
        ns->snapshots = 1;
    }
    return 0;
}

static TH_NOINLINE void release_snapshots(const xp_nodeset *ns) {
    for (Py_ssize_t index = 0; index < ns->len; index++) {
        item_release(ns->items[index]);
    }
}

void xp_nodeset_free(xp_nodeset *ns) {
    if (ns->snapshots) {
        release_snapshots(ns);
    }
    ns->snapshots = 0;
    PyMem_Free(ns->items);
    ns->items = NULL;
    ns->len = ns->cap = 0;
}

static int push_attribute(xp_nodeset *set, xp_ctx *ctx, struct th_node *node, Py_ssize_t index) {
    if (ctx->live == NULL) {
        return ns_append(set, node, index << 1);
    }
    Py_ssize_t name_len;
    const char *name = th_attr_name(ctx->tree, node->attrs[index].name_atom, &name_len);
    xp_attribute *snapshot = PyMem_Malloc(sizeof(*snapshot) + (size_t)name_len);
    if (snapshot == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;          /* GCOVR_EXCL_LINE */
    }
    snapshot->attribute = node->attrs[index];
    snapshot->references = 1;
    snapshot->ordinal = index;
    snapshot->name_len = name_len;
    memcpy(snapshot->name, name, (size_t)name_len);
    xp_item item = {node, (Py_ssize_t)((uintptr_t)snapshot | 1)};
    int rc = ns_push(set, node, item.attr);
    item_release(item);
    return rc;
}

/* Resolve a name test to a static tag atom, or TH_TAG_UNKNOWN for a name no known
   HTML tag carries (non-ASCII, mixed case, or simply unknown); such a name then
   matches only unknown-atom elements with that exact spelling. */
static uint16_t resolve_tag_atom(const Py_UCS4 *name, Py_ssize_t len) {
    char buf[64];
    if (len >= (Py_ssize_t)sizeof(buf)) { /* a name this long is no known tag; the parser never makes an empty one */
        return TH_TAG_UNKNOWN;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (name[index] >= 0x80) {
            return TH_TAG_UNKNOWN;
        }
        buf[index] = (char)name[index];
    }
    return th_tag_lookup(buf, len);
}

static uint32_t resolve_attr_atom(struct th_tree *tree, const Py_UCS4 *name, Py_ssize_t len) {
    char buf[128];
    if (len >= (Py_ssize_t)sizeof(buf)) { /* no attribute name is this long; the parser never makes an empty one */
        return UINT32_MAX;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (name[index] >= 0x80) {
            return UINT32_MAX;
        }
        buf[index] = (char)name[index];
    }
    return th_attr_lookup(tree, buf, len);
}

int xp_single_attribute_atom(const xp_program *prog, struct th_tree *tree, uint32_t *atom) {
    const xn *path = &prog->nodes[prog->root];
    if (path->kind != XN_PATH || path->absolute || path->second >= 0) {
        return 0;
    }
    const xn *step = &prog->nodes[path->first];
    static const Py_UCS4 xmlns[] = {'x', 'm', 'l', 'n', 's'};
    /* the axis can leave an xmlns attribute out as a declaration (attribute_declares), which an atom compare cannot */
    if (step->axis != AX_ATTRIBUTE || step->test != NT_NAME || step->prefix_len != 0 || step->first >= 0 ||
        step->next >= 0 || (step->str_len == 5 && memcmp(step->str, xmlns, sizeof(xmlns)) == 0)) {
        return 0;
    }
    *atom = resolve_attr_atom(tree, step->str, step->str_len);
    return 1;
}

/* The node tests text() and node() take past enum xp_test on a tree that may hold text runs (th_tree_text_plain), where
   they have to tell a run's first member from the rest. */
#define NT_TEXT_RUNS (NT_NS_STAR + 1)
#define NT_NODE_RUNS (NT_NS_STAR + 2)

/* A step's name test resolved once before the axis walk: the local part (the suffix
   after any "prefix:"), its interned atoms, and the namespace constraint a bound prefix
   adds. With no prefix the test matches by local name in any namespace, as before. */
typedef struct {
    uint16_t atom;      /* tag atom of the local name (element axes), else 0 */
    uint32_t attr_atom; /* attr atom of the local name (attribute axis), else UINT32_MAX */
    const Py_UCS4 *local;
    Py_ssize_t local_len;
    int has_ns;         /* the test carried a namespace prefix */
    int ns_unmatchable; /* the bound URI names no namespace an HTML tree's elements carry */
    int xml_ns;         /* the prefix binds the XML namespace (xml:lang, xml:space) */
    int xlink_ns;       /* the prefix binds XLink, which only an HTML tree's adjusted foreign attributes are in */
    int foreign_only;   /* an attribute test that only a foreign element of an HTML tree can satisfy */
    uint8_t want_ns;    /* enum th_ns an element must carry when has_ns and not unmatchable */
    /* XP_DECLS_*: which attributes the attribute axis leaves out (attribute_declares) */
    uint8_t declarations;
    /* the step's node test, which node_test_matches switches on: enum xp_test, NT_TEXT_RUNS or NT_NODE_RUNS */
    uint8_t test;
    xp_name_test_fn name_test;
    void *name_test_ctx;
    const Py_UCS4 *qualified;
    Py_ssize_t qualified_len;
    int strict_no_ns;
    int first; /* the step only has to find a node: eval_first_step */
    /* one walk from one node with no predicate: a reverse axis hands its nodes back in document order, so the path
       needs no sort; any other step keeps the proximity order the sort or the predicates expect */
    int document_order;
    /* an XML tree with namespace declarations compares the namespace and local name ids of its index (ns_index), with
       the ids the step's name resolves to once */
    struct xp_ns_index *ns_index;
    uint32_t want_local_id;
    uint32_t want_ns_id;
    const Py_UCS4 *uri;
    Py_ssize_t uri_len;
} step_match;

static int ucs4_eq_ascii(const Py_UCS4 *text, Py_ssize_t text_len, const char *ascii, Py_ssize_t ascii_len) {
    if (text_len != ascii_len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < text_len; index++) {
        if (text[index] != (Py_UCS4)(unsigned char)ascii[index]) {
            return 0;
        }
    }
    return 1;
}

/* XML name tests. An unprefixed test matches only an element or attribute in no namespace, and a prefixed one matches a
   name whose own prefix binds the test's URI, as XPath 1.0 defines them. A tree that never held an xmlns declaration
   puts every name in no namespace, so its tests keep the plain compare. Any other XML tree carries a namespace index:
   each element and attribute records interned ids for its namespace and local name, filled lazily by one pass over the
   tree and refilled where a mutation can have changed them, so a name test compares integers per node. */

static const Py_UCS4 xp_xml_uri[] = {'h', 't', 't', 'p', ':', '/', '/', 'w', 'w', 'w', '.', 'w',
                                     '3', '.', 'o', 'r', 'g', '/', 'X', 'M', 'L', '/', '1', '9',
                                     '9', '8', '/', 'n', 'a', 'm', 'e', 's', 'p', 'a', 'c', 'e'};
#define XP_XML_URI_LEN ((Py_ssize_t)(sizeof(xp_xml_uri) / sizeof(xp_xml_uri[0])))
#define XP_XML_URI_UTF8 "http://www.w3.org/XML/1998/namespace"

#define NS_NONE 0u                     /* no namespace */
#define NS_UNBOUND (UINT32_MAX - 1)    /* a prefix no declaration binds, or a foreign element */
#define NS_IMPOSSIBLE (UINT32_MAX - 2) /* a test whose URI is empty: nothing matches it */
#define NS_UNSET UINT32_MAX            /* a slot the index has not filled */

typedef struct {
    uint32_t ns;         /* interned namespace id, NS_NONE or NS_UNBOUND */
    uint32_t local;      /* interned local name id, NS_UNSET while unfilled, 0 for a node that is not an element */
    uint32_t attrs;      /* base of this element's attribute pairs, then its declarations up to NS_UNSET */
    uint32_t attr_count; /* how many attribute pairs follow base */
    uint32_t attr_room;  /* how many pairs the run at base holds, so a refill reuses it */
    uint32_t parent;     /* the parent's seq + 1 at the fill, 0 for none */
    uint64_t checked;    /* the epoch in which the slot was last found to hold */
} ns_slot;

typedef struct {
    uint32_t ns;
    uint32_t local;
} ns_pair;

typedef struct {
    uint32_t atom;     /* the declaration attribute's atom */
    uint32_t previous; /* the id it bound before this element, NS_UNSET if none */
} ns_undo;

typedef struct {
    char *bytes;
    Py_ssize_t len;
    uint32_t hash;
} ns_string;

/* The most parentless nodes an epoch watches (ns_watch_top) before it starts over. */
#define NS_TOPS 64

/* The namespace index of one tree, owned by the tree and freed with it. slots are by node creation sequence, which a
   node keeps for the tree's lifetime; an element the index has not visited keeps NS_UNSET there, so a node added since
   the last fill is filled on first use. A slot holds while its node and every ancestor sit under the parent they had
   when filled, since the declarations in scope come from that chain alone. A node changes parent only by an unlink or
   by the insertion of a parentless node, so an epoch lasts until the process-wide unlink count moves or one of the
   parentless nodes it climbed to (tops) gains a parent; a slot checked within the epoch is trusted without a climb.
   The strings table interns UTF-8 names and URIs to ids that stay valid for the tree's lifetime. */
struct xp_ns_index {
    struct th_tree *tree;
    uint64_t attr_version;
    uint64_t xmlns_version;
    uint64_t unlinks;
    uint64_t epoch;
    struct th_node *tops[NS_TOPS];
    size_t top_count;
    ns_slot *slots;
    size_t slot_capacity;
    ns_pair *pairs;
    size_t pair_count;
    size_t pair_capacity;
    ns_string *strings;
    size_t string_count;
    size_t string_capacity;
    uint32_t *buckets;
    size_t bucket_capacity;
    uint32_t *latest; /* by declaration atom: the id bound by the nearest open declaration, NS_UNSET if none */
    size_t latest_capacity;
    ns_undo *undo;
    size_t undo_count;
    size_t undo_capacity;
    size_t *marks; /* undo_count when each open element was entered */
    size_t mark_count;
    size_t mark_capacity;
    char *scratch;
    size_t scratch_capacity;
    char *decls;
    size_t decls_capacity;
    uint32_t default_atom;
    uint32_t xml_id;
    ns_pair *scope; /* the namespaces in scope at scope_node as of scope_epoch: URI id and declaration atom */
    size_t scope_count;
    size_t scope_capacity;
    struct th_node *scope_node;
    uint64_t scope_epoch;
};

static Py_ssize_t xml_utf8(const Py_UCS4 *src, Py_ssize_t len, char *out) {
    Py_ssize_t pos = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 ch = src[index];
        if (ch < 0x80) {
            out[pos++] = (char)ch;
        } else if (ch < 0x800) {
            out[pos++] = (char)(0xC0 | (ch >> 6));
            out[pos++] = (char)(0x80 | (ch & 0x3F));
        } else if (ch < 0x10000) {
            out[pos++] = (char)(0xE0 | (ch >> 12));
            out[pos++] = (char)(0x80 | ((ch >> 6) & 0x3F));
            out[pos++] = (char)(0x80 | (ch & 0x3F));
        } else {
            out[pos++] = (char)(0xF0 | (ch >> 18));
            out[pos++] = (char)(0x80 | ((ch >> 12) & 0x3F));
            out[pos++] = (char)(0x80 | ((ch >> 6) & 0x3F));
            out[pos++] = (char)(0x80 | (ch & 0x3F));
        }
    }
    return pos;
}

static char *ns_scratch(struct xp_ns_index *index, size_t needed) {
    if (needed > index->scratch_capacity) {
        char *grown = PyMem_Realloc(index->scratch, needed);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;     /* GCOVR_EXCL_LINE */
        }
        index->scratch = grown;
        index->scratch_capacity = needed;
    }
    return index->scratch;
}

static uint32_t ns_hash(const char *bytes, Py_ssize_t len) {
    uint32_t hash = 2166136261u;
    for (Py_ssize_t at = 0; at < len; at++) {
        hash = (hash ^ (unsigned char)bytes[at]) * 16777619u;
    }
    return hash;
}

static int ns_rehash(struct xp_ns_index *index, size_t capacity) {
    uint32_t *buckets = PyMem_Calloc(capacity, sizeof(uint32_t));
    if (buckets == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;         /* GCOVR_EXCL_LINE */
    }
    for (size_t id = 0; id < index->string_count; id++) {
        size_t slot = index->strings[id].hash & (capacity - 1);
        while (buckets[slot] != 0) {
            slot = (slot + 1) & (capacity - 1);
        }
        buckets[slot] = (uint32_t)(id + 1);
    }
    PyMem_Free(index->buckets);
    index->buckets = buckets;
    index->bucket_capacity = capacity;
    return 0;
}

/* The id of a UTF-8 name, interned on first use; 0 out of memory. Ids start at 1, so 0 is never a real id. */
static uint32_t ns_intern(struct xp_ns_index *index, const char *bytes, Py_ssize_t len) {
    uint32_t hash = ns_hash(bytes, len);
    if ((index->string_count + 1) * 2 > index->bucket_capacity) {
        size_t capacity = index->bucket_capacity == 0 ? 16 : index->bucket_capacity * 2;
        if (ns_rehash(index, capacity) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return 0;                         /* GCOVR_EXCL_LINE */
        }
    }
    size_t mask = index->bucket_capacity - 1;
    size_t slot = hash & mask;
    while (index->buckets[slot] != 0) {
        const ns_string *known = &index->strings[index->buckets[slot] - 1];
        if (known->len == len && memcmp(known->bytes, bytes, (size_t)len) == 0) {
            return index->buckets[slot];
        }
        slot = (slot + 1) & mask;
    }
    if (index->string_count == index->string_capacity) {
        size_t capacity = index->string_capacity == 0 ? 16 : index->string_capacity * 2;
        ns_string *grown = PyMem_Realloc(index->strings, capacity * sizeof(ns_string));
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return 0;        /* GCOVR_EXCL_LINE */
        }
        index->strings = grown;
        index->string_capacity = capacity;
    }
    char *copy = PyMem_Malloc((size_t)len);
    if (copy == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return 0;       /* GCOVR_EXCL_LINE */
    }
    memcpy(copy, bytes, (size_t)len);
    index->strings[index->string_count] = (ns_string){copy, len, hash};
    index->string_count++;
    index->buckets[slot] = (uint32_t)index->string_count;
    return (uint32_t)index->string_count;
}

/* The id of a code point name, interned as its UTF-8 bytes; 0 out of memory. */
static uint32_t ns_intern_ucs4(struct xp_ns_index *index, const Py_UCS4 *text, Py_ssize_t len) {
    TH_WORK_STEPS_ADD(len);
    char *bytes = ns_scratch(index, (size_t)len * 4 + 1);
    if (bytes == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return 0;        /* GCOVR_EXCL_LINE */
    }
    return ns_intern(index, bytes, xml_utf8(text, len, bytes));
}

static int ns_reserve_slots(struct xp_ns_index *index, size_t needed) {
    if (needed <= index->slot_capacity) {
        return 0;
    }
    size_t capacity = needed * 2;
    ns_slot *grown = PyMem_Realloc(index->slots, capacity * sizeof(ns_slot));
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    for (size_t at = index->slot_capacity; at < capacity; at++) {
        grown[at] = (ns_slot){.ns = NS_NONE, .local = NS_UNSET};
    }
    index->slots = grown;
    index->slot_capacity = capacity;
    return 0;
}

static int ns_reserve_pairs(struct xp_ns_index *index, size_t needed) {
    if (needed <= index->pair_capacity) {
        return 0;
    }
    size_t capacity = needed * 2;
    ns_pair *grown = PyMem_Realloc(index->pairs, capacity * sizeof(ns_pair));
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    index->pairs = grown;
    index->pair_capacity = capacity;
    return 0;
}

static uint32_t ns_latest(const struct xp_ns_index *index, uint32_t atom) {
    if (atom == UINT32_MAX || atom >= index->latest_capacity) {
        return NS_UNSET;
    }
    return index->latest[atom];
}

static int ns_bind(struct xp_ns_index *index, uint32_t atom, uint32_t id) {
    if (atom >= index->latest_capacity) {
        size_t capacity = (size_t)atom * 2 + 16;
        uint32_t *grown = PyMem_Realloc(index->latest, capacity * sizeof(uint32_t));
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        for (size_t at = index->latest_capacity; at < capacity; at++) {
            grown[at] = NS_UNSET;
        }
        index->latest = grown;
        index->latest_capacity = capacity;
    }
    if (index->undo_count == index->undo_capacity) {
        size_t capacity = index->undo_capacity == 0 ? 16 : index->undo_capacity * 2;
        ns_undo *grown = PyMem_Realloc(index->undo, capacity * sizeof(ns_undo));
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        index->undo = grown;
        index->undo_capacity = capacity;
    }
    index->undo[index->undo_count++] = (ns_undo){atom, index->latest[atom]};
    index->latest[atom] = id;
    return 0;
}

static void ns_undo_to(struct xp_ns_index *index, size_t mark) {
    while (index->undo_count > mark) {
        const ns_undo *entry = &index->undo[--index->undo_count];
        index->latest[entry->atom] = entry->previous;
    }
}

static int ns_open(struct xp_ns_index *index) {
    if (index->mark_count == index->mark_capacity) {
        size_t capacity = index->mark_capacity == 0 ? 16 : index->mark_capacity * 2;
        size_t *grown = PyMem_Realloc(index->marks, capacity * sizeof(size_t));
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        index->marks = grown;
        index->mark_capacity = capacity;
    }
    index->marks[index->mark_count++] = index->undo_count;
    return 0;
}

static void ns_close(struct xp_ns_index *index) {
    ns_undo_to(index, index->marks[--index->mark_count]);
}

static int ns_is_declaration(const char *name, Py_ssize_t len) {
    return (len == 5 && memcmp(name, "xmlns", 5) == 0) || (len > 6 && memcmp(name, "xmlns:", 6) == 0);
}

static uint32_t ns_default_id(const struct xp_ns_index *index) {
    uint32_t bound = ns_latest(index, index->default_atom);
    return bound == NS_UNSET ? NS_NONE : bound;
}

/* The id a prefix binds in scope: xml by definition, else the nearest open declaration, NS_UNBOUND when none. */
static int ns_prefixed_id(struct xp_ns_index *index, struct th_tree *tree, const char *prefix, Py_ssize_t prefix_len,
                          uint32_t *id) {
    if (prefix_len == 3 && memcmp(prefix, "xml", 3) == 0) {
        *id = index->xml_id;
        return 0;
    }
    static const char xmlns_colon[6] = {'x', 'm', 'l', 'n', 's', ':'};
    size_t needed = (size_t)prefix_len + 6;
    if (needed > index->decls_capacity) {
        char *grown = PyMem_Realloc(index->decls, needed);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        index->decls = grown;
        index->decls_capacity = needed;
    }
    memcpy(index->decls, xmlns_colon, sizeof(xmlns_colon));
    memcpy(index->decls + 6, prefix, (size_t)prefix_len);
    uint32_t bound = ns_latest(index, th_attr_lookup(tree, index->decls, (Py_ssize_t)needed));
    *id = bound == NS_UNSET ? NS_UNBOUND : bound;
    return 0;
}

/* Binds the declarations node carries. A climb (outer set) meets the nearest declaration of a prefix first, so it
   binds only the prefixes no nearer element bound. */
static int ns_declare(struct xp_ns_index *index, struct th_tree *tree, struct th_node *node, int outer) {
    th_node_attr *attrs;
    Py_ssize_t count = node->html_attrs ? 0 : th_node_attributes(node, &attrs);
    for (Py_ssize_t at = 0; at < count; at++) {
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, attrs[at].name_atom, &name_len);
        if (!ns_is_declaration(name, name_len) || (outer && ns_latest(index, attrs[at].name_atom) != NS_UNSET)) {
            continue;
        }
        uint32_t id = NS_NONE;
        if (attrs[at].value_len > 0) {
            id = ns_intern_ucs4(index, attrs[at].value, attrs[at].value_len);
            if (id == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1; /* GCOVR_EXCL_LINE */
            }
        }
        if (ns_bind(index, attrs[at].name_atom, id) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                     /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

static uint32_t ns_parent_key(const struct th_node *node) {
    return node->parent == NULL ? 0 : node->parent->seq + 1;
}

/* The slot of node, its parent and epoch recorded; NULL out of memory. */
static ns_slot *ns_stamp(struct xp_ns_index *index, struct th_node *node) {
    if (ns_reserve_slots(index, (size_t)node->seq + 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;                                          /* GCOVR_EXCL_LINE */
    }
    ns_slot *slot = &index->slots[node->seq];
    slot->parent = ns_parent_key(node);
    slot->checked = index->epoch;
    return slot;
}

/* Binds the declarations of one element, then fills its slot and attribute pairs. */
static int ns_enter(struct xp_ns_index *index, struct th_tree *tree, struct th_node *node) {
    if (ns_declare(index, tree, node, 0) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                              /* GCOVR_EXCL_LINE */
    }
    th_node_attr *attrs;
    Py_ssize_t count = th_node_attributes(node, &attrs);
    char *qname = ns_scratch(index, (size_t)node->text_len * 4 + 1);
    if (qname == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t qname_len = xml_utf8(node->text, node->text_len, qname);
    /* an element an HTML parse made is its whole name, colon and all: HTML binds no prefix */
    const char *colon = node->html_attrs ? NULL : memchr(qname, ':', (size_t)qname_len);
    const char *local = colon == NULL ? qname : colon + 1;
    Py_ssize_t local_len = qname_len - (local - qname);
    uint32_t ns = NS_NONE;
    if (node->ns != TH_NS_HTML) {
        /* an SVG or MathML element an HTML parse made keeps that namespace, which the serializer declares for it */
        const char *uri = node->ns == TH_NS_SVG ? XP_SVG_NS_URI : XP_MATHML_NS_URI;
        ns = ns_intern(index, uri, (Py_ssize_t)strlen(uri));
        if (ns == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1; /* GCOVR_EXCL_LINE */
        }
    } else if (colon == NULL) {
        ns = ns_default_id(index);
    } else {
        if (ns_prefixed_id(index, tree, qname, colon - qname, &ns) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                                    /* GCOVR_EXCL_LINE */
        }
    }
    uint32_t local_id = ns_intern(index, local, local_len);
    if (local_id == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    ns_slot *slot = ns_stamp(index, node);
    if (slot == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    size_t run = (size_t)count + 1;
    for (Py_ssize_t at = 0; !node->html_attrs && at < count; at++) {
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, attrs[at].name_atom, &name_len);
        run += (size_t)ns_is_declaration(name, name_len);
    }
    /* a node refilled after each move would otherwise leave a run of pairs behind every time */
    if (slot->local == NS_UNSET || run > slot->attr_room) {
        if (ns_reserve_pairs(index, index->pair_count + run) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
            return -1;                                              /* GCOVR_EXCL_LINE */
        }
        slot->attrs = (uint32_t)index->pair_count;
        slot->attr_room = (uint32_t)run;
        index->pair_count += run;
    }
    size_t declared = (size_t)slot->attrs + (size_t)count;
    for (Py_ssize_t at = 0; at < count; at++) {
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, attrs[at].name_atom, &name_len);
        int declaration = ns_is_declaration(name, name_len);
        /* an attribute HTML's adjust foreign attributes put in a namespace keeps it, whatever binds its prefix where
           the element is now */
        const char *adjusted = node->ns != TH_NS_HTML ? xp_adjusted_attr_uri(name, name_len) : NULL;
        /* on an element an HTML parse made, any other attribute is its whole name in no namespace, colon and all */
        const char *attr_colon = node->html_attrs && adjusted == NULL ? NULL : memchr(name, ':', (size_t)name_len);
        const char *attr_local = name;
        Py_ssize_t attr_local_len = name_len;
        ns_pair pair = {NS_NONE, 0};
        if (attr_colon != NULL) {
            attr_local = attr_colon + 1;
            attr_local_len = name_len - (attr_local - name);
            if (adjusted != NULL) {
                pair.ns = ns_intern(index, adjusted, (Py_ssize_t)strlen(adjusted));
                if (pair.ns == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1;      /* GCOVR_EXCL_LINE */
                }
            } else if (ns_prefixed_id(index, tree, name, attr_colon - name, &pair.ns) < 0) { /* GCOVR_EXCL_BR_LINE */
                return -1; /* GCOVR_EXCL_LINE: allocation failure */
            }
        }
        pair.local = ns_intern(index, attr_local, attr_local_len);
        if (pair.local == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;         /* GCOVR_EXCL_LINE */
        }
        index->pairs[slot->attrs + (size_t)at] = pair;
        if (declaration && !node->html_attrs) {
            index->pairs[declared++] = (ns_pair){ns_latest(index, attrs[at].name_atom), attrs[at].name_atom};
        }
    }
    index->pairs[declared] = (ns_pair){NS_NONE, NS_UNSET};
    slot->ns = ns;
    slot->local = local_id;
    slot->attr_count = (uint32_t)count;
    return 0;
}

/* One pass over the subtree at top, binding declarations on the way down and undoing them on the way up. Every node
   gets a slot, so a climb through a node that is not an element can tell whether it moved. */
static int ns_walk(struct xp_ns_index *index, struct th_tree *tree, struct th_node *top) {
    struct th_node *node = top;
    for (;;) {
        TH_WORK_STEP();
        if (node->type == TH_NODE_ELEMENT) {
            if (ns_open(index) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;            /* GCOVR_EXCL_LINE */
            }
            if (ns_enter(index, tree, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                         /* GCOVR_EXCL_LINE */
            }
        } else {
            ns_slot *slot = ns_stamp(index, node);
            if (slot == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;      /* GCOVR_EXCL_LINE */
            }
            slot->local = 0;
        }
        if (node->first_child != NULL) {
            node = node->first_child;
            continue;
        }
        for (;;) {
            if (node->type == TH_NODE_ELEMENT) {
                ns_close(index);
            }
            if (node == top) {
                return 0;
            }
            if (node->next_sibling != NULL) {
                node = node->next_sibling;
                break;
            }
            node = node->parent;
        }
    }
}

static int ns_inherit(struct xp_ns_index *index, struct th_tree *tree, struct th_node *parent) {
    for (struct th_node *ancestor = parent; ancestor != NULL; ancestor = ancestor->parent) {
        TH_WORK_STEP();
        if (ancestor->type != TH_NODE_ELEMENT) {
            continue;
        }
        if (ns_declare(index, tree, ancestor, 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                  /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

/* Refills the subtree at top under the declarations its ancestors make. */
static int ns_fill(struct xp_ns_index *index, struct th_tree *tree, struct th_node *top) {
    index->default_atom = th_attr_lookup(tree, "xmlns", 5);
    index->mark_count = 0;
    index->undo_count = 0;
    int status = ns_inherit(index, tree, top->parent);
    if (status == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        status = ns_walk(index, tree, top);
    }
    ns_undo_to(index, 0);
    index->mark_count = 0;
    return status;
}

static void ns_new_epoch(struct xp_ns_index *index) {
    index->epoch++;
    index->top_count = 0;
}

/* Watches top, a parentless node a climb reached: once it gains a parent, an insertion that unlinks nothing, the
   chains through it are climbed again. A climb reaches only a top not yet checked this epoch, so no top repeats. */
static void ns_watch_top(struct xp_ns_index *index, struct th_node *top) {
    if (index->top_count == NS_TOPS) {
        ns_new_epoch(index);
    }
    index->tops[index->top_count++] = top;
}

static int ns_current(const struct xp_ns_index *index, const struct th_node *node) {
    return node->seq < index->slot_capacity && index->slots[node->seq].checked == index->epoch;
}

static int ns_holds(const struct xp_ns_index *index, const struct th_node *node) {
    return node->seq < index->slot_capacity && index->slots[node->seq].local != NS_UNSET &&
           index->slots[node->seq].parent == ns_parent_key(node);
}

/* Brings the slot of node up to date. The climb stops at the first ancestor checked this epoch or at the top. Only the
   highest node on it whose slot is unfilled or was filled under another parent can have moved, so only its subtree is
   refilled, and the rest of the climb is marked checked. */
static TH_NOINLINE int ns_ensure(struct xp_ns_index *index, struct th_node *node) {
    struct th_node *stale = NULL;
    struct th_node *top = node;
    struct th_node *climbed = node;
    while (climbed != NULL && !ns_current(index, climbed)) {
        TH_WORK_STEP();
        if (!ns_holds(index, climbed)) {
            stale = climbed;
        }
        top = climbed;
        climbed = climbed->parent;
    }
    if (climbed == NULL) {
        ns_watch_top(index, top);
    }
    for (struct th_node *held = stale == NULL ? node : stale->parent; held != climbed; held = held->parent) {
        index->slots[held->seq].checked = index->epoch;
    }
    if (stale != NULL && ns_fill(index, index->tree, stale) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                                 /* GCOVR_EXCL_LINE */
    }
    return 0;
}

/* The index slot of an element, filled on first use. NULL out of memory. */
static XP_STEP_INLINE const ns_slot *ns_element_slot(struct xp_ns_index *index, struct th_node *node) {
    if (!ns_current(index, node)) {
        if (ns_ensure(index, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;                  /* GCOVR_EXCL_LINE */
        }
    }
    return &index->slots[node->seq];
}

static XP_STEP_INLINE int ns_element_matches(const step_match *match, struct th_node *node) {
    const ns_slot *slot = ns_element_slot(match->ns_index, node);
    if (slot == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    return slot->local == match->want_local_id && slot->ns == match->want_ns_id;
}

/* The expanded name of one attribute of an element, from an index brought up to date with its attributes. NULL out of
   memory. */
static const ns_pair *ns_attribute_pair(struct xp_ns_index *index, struct th_node *node, Py_ssize_t attr) {
    th_node_attr *attrs;
    Py_ssize_t count = th_node_attributes(node, &attrs);
    if (!ns_current(index, node) || index->slots[node->seq].attr_count != (uint32_t)count) {
        if (node->seq < index->slot_capacity && index->slots[node->seq].attr_count != (uint32_t)count) {
            index->slots[node->seq].local = NS_UNSET; /* filled under the attributes it had, so refill it */
            index->slots[node->seq].checked = 0;
        }
        if (ns_ensure(index, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;                  /* GCOVR_EXCL_LINE */
        }
    }
    return &index->pairs[index->slots[node->seq].attrs + (size_t)attr];
}

static int ns_attribute_matches(const step_match *match, struct th_node *node, Py_ssize_t attr) {
    const ns_pair *pair = ns_attribute_pair(match->ns_index, node, attr);
    if (pair == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    return pair->local == match->want_local_id && pair->ns == match->want_ns_id;
}

/* Brings index up to date: a declaration edit or rename, or an attribute edit before an attribute test, empties its
   slots (lazily refilled) and its attribute pairs, and a node that may have changed parent starts a new epoch. */
static void ns_refresh(struct xp_ns_index *index, struct th_tree *tree, int attributes) {
    uint64_t attr_version = th_tree_attr_version(tree);
    /* Ordinary attribute edits can shift attribute pairs without changing any element name. */
    if (index->xmlns_version != tree->xmlns_version || (attributes && index->attr_version != attr_version)) {
        index->xmlns_version = tree->xmlns_version;
        for (size_t at = 0; at < index->slot_capacity; at++) {
            index->slots[at].local = NS_UNSET;
        }
        index->pair_count = 0;
        index->attr_version = attr_version;
        ns_new_epoch(index);
    }
    uint64_t unlinks = th_tree_unlinks();
    int moved = index->unlinks != unlinks;
    for (size_t at = 0; at < index->top_count && !moved; at++) {
        moved = index->tops[at]->parent != NULL;
    }
    if (moved) {
        index->unlinks = unlinks;
        ns_new_epoch(index);
    }
}

/* The namespace index of tree, created on first use and brought up to date (ns_refresh). NULL out of memory. */
static struct xp_ns_index *xp_ns_index_for(struct th_tree *tree, int attributes) {
    struct xp_ns_index *index = tree->ns_index;
    if (index == NULL) {
        index = PyMem_Calloc(1, sizeof(struct xp_ns_index));
        if (index == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;     /* GCOVR_EXCL_LINE */
        }
        index->tree = tree;
        index->epoch = 1; /* above the 0 an unchecked slot holds */
        tree->ns_index = index;
        index->xml_id = ns_intern(index, XP_XML_URI_UTF8, (Py_ssize_t)sizeof(XP_XML_URI_UTF8) - 1);
        if (index->xml_id == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;          /* GCOVR_EXCL_LINE */
        }
    }
    ns_refresh(index, tree, attributes);
    return index;
}

int xp_xml_name_parts(struct th_tree *tree, xp_item item, const char **uri, Py_ssize_t *uri_len, const char **local,
                      Py_ssize_t *local_len) {
    /* a tree that never held a declaration binds no prefix but xml */
    if (!th_tree_has_xml_ns(tree)) {
        return 0;
    }
    int attribute = xp_is_attribute(item.attr);
    Py_ssize_t position = attribute ? item.attr >> 1 : -1;
    xp_attribute *snapshot = item_snapshot(item);
    if (snapshot != NULL) {
        /* a snapshot names its attribute by atom; one its element no longer carries has left the scope it was in */
        th_node_attr *attrs;
        Py_ssize_t count = th_node_attributes(item.node, &attrs);
        position = -1;
        for (Py_ssize_t at = 0; at < count; at++) {
            TH_WORK_STEP();
            if (attrs[at].name_atom == snapshot->attribute.name_atom) {
                position = at;
                break;
            }
        }
        if (position < 0) {
            return 0;
        }
    }
    struct xp_ns_index *index = xp_ns_index_for(tree, attribute);
    if (index == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    ns_pair names;
    if (attribute) {
        const ns_pair *pair = ns_attribute_pair(index, item.node, position);
        if (pair == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;      /* GCOVR_EXCL_LINE */
        }
        names = *pair;
    } else {
        const ns_slot *slot = ns_element_slot(index, item.node);
        if (slot == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;      /* GCOVR_EXCL_LINE */
        }
        names = (ns_pair){slot->ns, slot->local};
    }
    const ns_string *named = &index->strings[names.local - 1];
    *local = named->bytes;
    *local_len = named->len;
    *uri = "";
    *uri_len = 0;
    if (names.ns != NS_NONE && names.ns != NS_UNBOUND) {
        *uri = index->strings[names.ns - 1].bytes;
        *uri_len = index->strings[names.ns - 1].len;
    }
    return 1;
}

static int ns_scope_push(struct xp_ns_index *index, ns_pair entry) {
    if (index->scope_count == index->scope_capacity) {
        size_t capacity = index->scope_capacity == 0 ? 8 : index->scope_capacity * 2;
        ns_pair *grown = PyMem_Realloc(index->scope, capacity * sizeof(ns_pair));
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        index->scope = grown;
        index->scope_capacity = capacity;
    }
    index->scope[index->scope_count++] = entry;
    return 0;
}

static void charge_namespace_climb(size_t eighths);

/* A declaration the climb of ns_scope reads, which looks up and binds its prefix: 2 to 3 ns, two eighths. */
#define XP_DECLARATION_EIGHTHS 2

/* The climb of ns_scope: every ancestor of a slot checked this epoch was checked too, so each one's declarations are
   current. It costs the evaluation the nodes it climbs and the declarations it reads, which grow with depth, not with
   the namespace nodes the scope gives. */
static int ns_scope_climb(struct xp_ns_index *index, struct th_node *element) {
    uint32_t xml_atom = th_attr_lookup(index->tree, "xmlns:xml", 9);
    size_t eighths = 0;
    for (struct th_node *node = element; node != NULL; node = node->parent) {
        TH_WORK_STEP();
        eighths += XP_NODE_EIGHTHS;
        if (node->type != TH_NODE_ELEMENT) {
            continue;
        }
        const ns_slot *slot = &index->slots[node->seq];
        for (const ns_pair *decl = &index->pairs[slot->attrs + slot->attr_count]; decl->local != NS_UNSET; decl++) {
            eighths += XP_DECLARATION_EIGHTHS;
            if (ns_latest(index, decl->local) != NS_UNSET) {
                continue;
            }
            if (ns_bind(index, decl->local, decl->ns) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
            if (decl->ns == NS_NONE || decl->local == xml_atom) {
                continue;
            }
            if (ns_scope_push(index, *decl) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                         /* GCOVR_EXCL_LINE */
            }
        }
    }
    charge_namespace_climb(eighths);
    return 0;
}

/* Lists in index->scope the namespaces in scope at element, nearest declaration first, each URI id with its declaration
   atom. A declaration shadows the farther ones of its prefix; one binding "" (xmlns="" undeclares the default) and one
   of the xml prefix give no namespace node. The list is kept for the last element asked until the epoch moves. -1 out
   of memory. */
static int ns_scope(struct xp_ns_index *index, struct th_node *element) {
    if (index->scope_node == element && index->scope_epoch == index->epoch) {
        return 0;
    }
    if (ns_element_slot(index, element) == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                 /* GCOVR_EXCL_LINE */
    }
    index->scope_count = 0;
    index->scope_node = NULL;
    int status = ns_scope_climb(index, element);
    ns_undo_to(index, 0);
    if (status < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;    /* GCOVR_EXCL_LINE */
    }
    index->scope_node = element;
    index->scope_epoch = index->epoch;
    return 0;
}

Py_ssize_t xp_namespace_count(struct th_tree *tree, struct th_node *element) {
    if (!tree->xml) {
        return 2;
    }
    if (!th_tree_has_xml_ns(tree)) {
        return 1;
    }
    struct xp_ns_index *index = xp_ns_index_for(tree, 0);
    if (index == NULL || ns_scope(index, element) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                       /* GCOVR_EXCL_LINE */
    }
    return 1 + (Py_ssize_t)index->scope_count;
}

int xp_namespace_parts(struct th_tree *tree, xp_item item, const char **prefix, Py_ssize_t *prefix_len,
                       const char **uri, Py_ssize_t *uri_len) {
    Py_ssize_t ordinal = xp_namespace_ordinal(item.attr);
    if (ordinal == 0) {
        *prefix = XP_XML_NS_PREFIX;
        *prefix_len = sizeof(XP_XML_NS_PREFIX) - 1;
        *uri = XP_XML_NS_URI;
        *uri_len = sizeof(XP_XML_NS_URI) - 1;
        return 1;
    }
    if (!tree->xml) {
        /* an HTML tree gives an element no other namespace node than the default one */
        *prefix = "";
        *prefix_len = 0;
        *uri = item.node->ns == TH_NS_SVG      ? XP_SVG_NS_URI
               : item.node->ns == TH_NS_MATHML ? XP_MATHML_NS_URI
                                               : XP_XHTML_NS_URI;
        *uri_len = (Py_ssize_t)strlen(*uri);
        return 1;
    }
    Py_ssize_t count = xp_namespace_count(tree, item.node);
    if (count < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;   /* GCOVR_EXCL_LINE */
    }
    if (ordinal >= count) {
        *prefix = "";
        *prefix_len = 0;
        *uri = "";
        *uri_len = 0;
        return 0;
    }
    const ns_pair *entry = &tree->ns_index->scope[ordinal - 1];
    const char *name = th_attr_name(tree, entry->local, prefix_len);
    /* xmlns names the default namespace, xmlns:p the prefix p */
    *prefix = *prefix_len == 5 ? "" : name + 6;
    *prefix_len = *prefix_len == 5 ? 0 : *prefix_len - 6;
    *uri = tree->ns_index->strings[entry->ns - 1].bytes;
    *uri_len = tree->ns_index->strings[entry->ns - 1].len;
    return 1;
}

void xp_ns_index_free(struct xp_ns_index *index) {
    if (index == NULL) {
        return;
    }
    for (size_t id = 0; id < index->string_count; id++) {
        PyMem_Free(index->strings[id].bytes);
    }
    PyMem_Free(index->strings);
    PyMem_Free(index->buckets);
    PyMem_Free(index->slots);
    PyMem_Free(index->pairs);
    PyMem_Free(index->latest);
    PyMem_Free(index->undo);
    PyMem_Free(index->marks);
    PyMem_Free(index->scratch);
    PyMem_Free(index->decls);
    PyMem_Free(index->scope);
    PyMem_Free(index);
}

static XP_STEP_INLINE int element_name_matches(struct th_node *node, const step_match *match) {
    if (match->name_test != NULL) {
        return match->name_test(match->name_test_ctx, node, -1, match->qualified, match->qualified_len);
    }
    if (match->ns_index != NULL) {
        return ns_element_matches(match, node);
    }
    /* An HTML element with a builtin atom is spelled as that atom, so the atoms decide.
       Every other element compares its spelling: an XML tree interns every element as
       TH_TAG_UNKNOWN, and a foreign element keeps the case the tree builder gave it, so
       the builtin foreignobject atom names an SVG element spelled foreignObject. */
    if (node->atom != TH_TAG_UNKNOWN && node->ns == TH_NS_HTML) {
        if (node->atom != match->atom) {
            return 0;
        }
    } else if (node->text_len != match->local_len ||
               memcmp(node->text, match->local, (size_t)match->local_len * sizeof(Py_UCS4)) != 0) {
        return 0;
    }
    if (match->strict_no_ns && node->ns != TH_NS_HTML) {
        return 0;
    }
    if (!match->has_ns) {
        return 1;
    }
    return !match->ns_unmatchable && node->ns == match->want_ns;
}

/* prefix:* on an element: element_name_matches without the local name. */
static int element_ns_matches(struct th_node *node, const step_match *match) {
    if (match->name_test != NULL) {
        return match->name_test(match->name_test_ctx, node, -1, match->qualified, match->qualified_len);
    }
    if (match->ns_index != NULL) {
        const ns_slot *slot = ns_element_slot(match->ns_index, node);
        if (slot == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;      /* GCOVR_EXCL_LINE */
        }
        return slot->ns == match->want_ns_id;
    }
    return !match->ns_unmatchable && node->ns == match->want_ns;
}

/* prefix:* on an attribute: an XML tree with declarations reads its index; otherwise, as for a prefixed name test, only
   an xml:-prefixed attribute of an XML tree is in the XML namespace, and only an adjusted attribute of a foreign
   element an HTML parse made is in XLink, or in an HTML tree in either. */
static int attribute_ns_matches(struct th_tree *tree, struct th_node *node, Py_ssize_t attr, const step_match *match) {
    if (match->name_test != NULL) {
        return match->name_test(match->name_test_ctx, node, attr, match->qualified, match->qualified_len);
    }
    if (match->ns_index != NULL) {
        const ns_pair *pair = ns_attribute_pair(match->ns_index, node, attr);
        if (pair == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;      /* GCOVR_EXCL_LINE */
        }
        return pair->ns == match->want_ns_id;
    }
    if (!(match->xml_ns || match->xlink_ns) || (match->foreign_only && node->ns == TH_NS_HTML)) {
        return 0;
    }
    th_node_attr *attrs;
    th_node_attributes(node, &attrs);
    Py_ssize_t name_len = 0;
    const char *name = th_attr_name(tree, attrs[attr].name_atom, &name_len);
    if (match->foreign_only) {
        const char *uri = xp_adjusted_attr_uri(name, name_len);
        return uri != NULL && strcmp(uri, match->xlink_ns ? XP_XLINK_NS_URI : XP_XML_NS_URI) == 0;
    }
    return name_len > 4 && memcmp(name, "xml:", 4) == 0;
}

/* XPath 1.0 section 5.3 makes no attribute node of an attribute that declares a namespace. In an XML tree that is every
   xmlns and xmlns:prefix attribute. An HTML tree follows DOM Level 3 XPath, which leaves out the attributes in the
   XMLNS namespace: the HTML parser puts only xmlns and xmlns:xlink on an SVG or MathML element there, and keeps every
   other spelling, and any spelling on an HTML element, an ordinary attribute. */
#define XP_DECLS_NONE 0
#define XP_DECLS_XML 1
#define XP_DECLS_FOREIGN 2

/* Read the flags in place: a predicate's attribute step resolves once per context node. */
static uint8_t tree_declarations(const struct th_tree *tree) {
    if (!tree->xml) {
        return XP_DECLS_FOREIGN;
    }
    return tree->has_xml_ns | tree->has_copied_ns ? XP_DECLS_XML : XP_DECLS_NONE;
}

/* Whether a name test spells xmlns as its name or prefix. Any other name test compares an atom or an expanded name no
   declaration has, so its step, the usual one inside a predicate, skips the name checks below. */
static int names_xmlns(const xn *step) {
    static const Py_UCS4 xmlns[] = {'x', 'm', 'l', 'n', 's'};
    Py_ssize_t prefix_len = step->prefix_len > 0 ? step->prefix_len : step->str_len;
    return prefix_len == 5 && memcmp(step->str, xmlns, sizeof(xmlns)) == 0;
}

/* Which declarations an element's attribute axis leaves out: an HTML element of an HTML tree has none, and an element
   an HTML parse made keeps that tree's rule in an XML tree. */
static XP_STEP_INLINE int element_declarations(const step_match *match, const struct th_node *element) {
    int declarations =
        match->declarations == XP_DECLS_XML && element->html_attrs ? XP_DECLS_FOREIGN : match->declarations;
    return declarations == XP_DECLS_FOREIGN && element->ns == TH_NS_HTML ? XP_DECLS_NONE : declarations;
}

/* No static atom spells a declaration, so only a dynamic atom's name needs reading. */
static XP_STEP_INLINE int attribute_declares(const struct th_tree *tree, int declarations, uint32_t atom) {
    if (atom < TH_ATTR__DYNAMIC_BASE) {
        return 0;
    }
    const th_attr_record *record = &tree->attr_recs[atom - TH_ATTR__DYNAMIC_BASE];
    Py_ssize_t len = record->name_len;
    if (len < 5 || record->name[0] != 'x' || memcmp(record->name, "xmlns", 5) != 0) {
        return 0;
    }
    if (declarations == XP_DECLS_FOREIGN) {
        return len == 5 || (len == 11 && memcmp(record->name + 5, ":xlink", 6) == 0);
    }
    return len == 5 || (len > 6 && record->name[5] == ':');
}

/* Whether a node satisfies a step's node test on an element-principal axis. */
static XP_STEP_INLINE int node_test_matches(struct th_node *node, const xn *step, const step_match *match) {
    switch (match->test) {
    case NT_NAME:
        return node->type == TH_NODE_ELEMENT ? element_name_matches(node, match) : 0;
    case NT_STAR:
        return node->type == TH_NODE_ELEMENT;
    case NT_NS_STAR:
        return node->type == TH_NODE_ELEMENT ? element_ns_matches(node, match) : 0;
    case NT_TEXT:
        return node->type == TH_NODE_TEXT;
    case NT_TEXT_RUNS:
        return xp_is_text(node) && !xp_text_hidden(node);
    case NT_NODE_RUNS: /* hidden text is part of the text node its run's first member stands for */
        return node->type != TH_NODE_DOCTYPE && !xp_text_hidden(node);
    case NT_COMMENT:
        return node->type == TH_NODE_COMMENT;
    case NT_PI: /* a literal names the one target to match: the text up to the split point */
        return node->type == TH_NODE_PI &&
               (step->str == NULL || (node->attr_count == step->str_len &&
                                      memcmp(node->text, step->str, (size_t)step->str_len * sizeof(Py_UCS4)) == 0));
    default: /* NT_NODE: every node but a doctype, which XPath 1.0 has no node type for */
        return node->type != TH_NODE_DOCTYPE;
    }
}

/* Pre-order successor over the whole tree, or NULL past the last node. */
struct th_node *document_next(struct th_node *node) {
    if (node->first_child != NULL) {
        return node->first_child;
    }
    while (node->parent != NULL && node->next_sibling == NULL) {
        node = node->parent;
    }
    return node->next_sibling;
}

/* Pre-order predecessor over the whole tree, or NULL before the first node. */
static struct th_node *document_previous(struct th_node *node) {
    if (node->prev_sibling == NULL) {
        return node->parent;
    }
    node = node->prev_sibling;
    while (node->last_child != NULL) {
        node = node->last_child;
    }
    return node;
}

/* Reverse the items in [from, out->len) in place (turns the document-order run a
   forward walk produced into the reverse-document proximity order). */
static TH_NOINLINE void reverse_items(xp_nodeset *out, Py_ssize_t from) {
    Py_ssize_t high = out->len - 1;
    while (from < high) {
        xp_item swap = out->items[from];
        out->items[from] = out->items[high];
        out->items[high] = swap;
        from++;
        high--;
    }
}

/* Push node when it passes the step's node test. Returns 0, or -1 on allocation
   failure (which cannot be forced from a test). */
static int emit_if_match(xp_nodeset *out, struct th_node *node, const xn *step, const step_match *match) {
    TH_WORK_STEP();
    out->tested++;
    int matched = node_test_matches(node, step, match);
    if (matched <= 0) {
        return matched;
    }
    return ns_append(out, node, -1);
}

static int apply_descendant_step(xp_nodeset *out, struct th_node *root, const xn *step, const step_match *match,
                                 const xp_nodeset *contexts, Py_ssize_t *covered) {
    while (*covered < contexts->len && contexts->items[*covered].node == root) {
        (*covered)++;
    }
    struct th_node *node = step->axis == AX_DESCENDANT_OR_SELF ? root : root->first_child;
    for (; node != NULL; node = preorder_next(node, root)) {
        while (*covered < contexts->len && contexts->items[*covered].node == node) {
            (*covered)++;
        }
        if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                   /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

/* A namespace node a namespace step examines: reading its prefix, testing it and appending it took 18 to 30 ns, two
   operations. */
#define XP_NAMESPACE_EIGHTHS 16

/* The namespace nodes one step's node-set may hold: the documented count, 64 MiB of items on a 64-bit build, the
   allowance of the evaluation's kept values. Every element has a namespace node per prefix in scope, so a document
   declaring a few thousand prefixes on its root gives a step over its elements a node-set of elements times prefixes,
   which no other axis reaches: 150 million items and 2 GB from 217 KB of input. */
#define XP_NAMESPACE_HELD_ITEMS ((size_t)4 * 1024 * 1024)

/* The namespace nodes of element (xp_namespace_count) the node test passes: a name test passes the one whose prefix it
   names, compared as UTF-8. They go to out, or with tally set are only counted there, which holds none of them. A node
   that is not an element, and a node test for text, comments or processing instructions, select none. -1 with
   MemoryError or ValueError set, -3 past the operation limit. */
static TH_NOINLINE int apply_namespace_step(xp_nodeset *out, xp_ctx *context, struct th_node *element, const xn *step,
                                            Py_ssize_t *tally) {
    if (element->type != TH_NODE_ELEMENT || (step->test != NT_STAR && step->test != NT_NODE && step->test != NT_NAME)) {
        return 0;
    }
    struct th_tree *tree = context->tree;
    Py_ssize_t count = xp_namespace_count(tree, element);
    if (count < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;   /* GCOVR_EXCL_LINE */
    }
    if (xp_charge_weighted(context, (size_t)count, XP_NAMESPACE_EIGHTHS) < 0) {
        return -3;
    }
    if (tally != NULL && step->test != NT_NAME) {
        *tally += count;
        return 0;
    }
    char *wanted = NULL;
    Py_ssize_t wanted_len = 0;
    if (step->test == NT_NAME) {
        wanted = PyMem_Malloc((size_t)step->str_len * 4 + 1);
        if (wanted == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        wanted_len = xml_utf8(step->str, step->str_len, wanted);
    }
    for (Py_ssize_t ordinal = 0; ordinal < count; ordinal++) {
        const char *prefix;
        Py_ssize_t prefix_len;
        const char *uri;
        Py_ssize_t uri_len;
        /* the count just listed the scope, so every ordinal below it is found */
        (void)xp_namespace_parts(tree, (xp_item){element, xp_namespace_attr(ordinal)}, &prefix, &prefix_len, &uri,
                                 &uri_len);
        if (wanted != NULL && (prefix_len != wanted_len || memcmp(prefix, wanted, (size_t)prefix_len) != 0)) {
            continue;
        }
        if (tally != NULL) {
            ++*tally;
            continue;
        }
        if ((size_t)out->len >= XP_NAMESPACE_HELD_ITEMS) {
            PyMem_Free(wanted);
            PyErr_SetString(PyExc_ValueError, "XPath evaluation exceeds the namespace node memory limit");
            return -1;
        }
        if (ns_append(out, element, xp_namespace_attr(ordinal)) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(wanted);                                        /* GCOVR_EXCL_LINE */
            return -1;                                                 /* GCOVR_EXCL_LINE */
        }
    }
    PyMem_Free(wanted);
    return 0;
}

static XP_STEP_INLINE int apply_step(xp_nodeset *out, struct th_node *ctx, enum xp_axis axis, const xn *step,
                                     const step_match *match, xp_ctx *context) {
    switch (axis) {
    case AX_ATTRIBUTE: {
        /* A namespace declaration is no attribute node (attribute_declares). node() and * both match every other
           attribute; a name test matches by atom; a
           prefixed name test matches only an xml:-prefixed attribute in the XML
           namespace, which an XML tree carries, or an adjusted foreign attribute in
           the XML namespace or XLink (the HTML parser leaves xml:lang and xlink:href
           on an HTML element in no namespace); text()/comment()/
           processing-instruction() match no attribute. A non-element context node
           carries no attribute storage, so the axis yields nothing. */
        th_node_attr *attrs;
        Py_ssize_t attr_count = th_node_attributes(ctx, &attrs);
        if (attr_count == 0) {
            return 0;
        }
        int eligible = !match->foreign_only || ctx->ns != TH_NS_HTML;
        int declarations = element_declarations(match, ctx);
        for (Py_ssize_t index = 0; index < attr_count; index++) {
            int hit = step->test == NT_STAR || step->test == NT_NODE ||
                      (step->test == NT_NAME && eligible && attrs[index].name_atom == match->attr_atom);
            if (step->test == NT_NAME && match->name_test != NULL) {
                hit = match->name_test(match->name_test_ctx, ctx, index, match->qualified, match->qualified_len);
                if (hit < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1; /* GCOVR_EXCL_LINE */
                }
            }
            if (step->test == NT_NAME && match->ns_index != NULL) {
                hit = ns_attribute_matches(match, ctx, index);
                if (hit < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1; /* GCOVR_EXCL_LINE */
                }
            }
            if (step->test == NT_NS_STAR) {
                hit = attribute_ns_matches(context->tree, ctx, index, match);
                if (hit < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1; /* GCOVR_EXCL_LINE */
                }
            }
            if (hit && (declarations == XP_DECLS_NONE ||
                        !attribute_declares(context->tree, declarations, attrs[index].name_atom))) {
                if (push_attribute(out, context, ctx, index) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1;                                      /* GCOVR_EXCL_LINE */
                }
            }
        }
        return 0;
    }
    case AX_SELF:
        return emit_if_match(out, ctx, step, match);
    case AX_CHILD:
        for (struct th_node *child = ctx->first_child; child != NULL; child = child->next_sibling) {
            if (emit_if_match(out, child, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                    /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    case AX_DESCENDANT_OR_SELF:
        if (emit_if_match(out, ctx, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;                                  /* GCOVR_EXCL_LINE */
        }
        TH_FALLTHROUGH; /* descendant-or-self is self plus the descendant walk */
    case AX_DESCENDANT:
        for (struct th_node *node = ctx->first_child; node != NULL; node = preorder_next(node, ctx)) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    case AX_PARENT:
        return ctx->parent != NULL ? emit_if_match(out, ctx->parent, step, match) : 0;
    case AX_ANCESTOR_OR_SELF:
    case AX_ANCESTOR: {
        Py_ssize_t from = out->len;
        struct th_node *node = axis == AX_ANCESTOR_OR_SELF ? ctx : ctx->parent;
        for (; node != NULL; node = node->parent) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        if (match->document_order) {
            reverse_items(out, from);
        }
        return 0;
    }
    case AX_FOLLOWING_SIBLING:
        for (struct th_node *node = ctx->next_sibling; node != NULL; node = node->next_sibling) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    case AX_FOLLOWING: {
        /* everything after ctx's whole subtree, in document order */
        struct th_node *start = NULL;
        for (struct th_node *up = ctx; up != NULL && start == NULL; up = up->parent) {
            start = up->next_sibling;
        }
        for (struct th_node *node = start; node != NULL; node = document_next(node)) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    }
    case AX_PRECEDING: {
        /* everything before ctx in document order except its ancestors, walked backward
           so it lands in the axis's reverse-document proximity order; that walk meets the
           ancestors nearest first, so the next one due is the only node to test against */
        struct th_node *ancestor = ctx->parent;
        Py_ssize_t from = out->len;
        for (struct th_node *node = document_previous(ctx); node != NULL; node = document_previous(node)) {
            TH_WORK_STEP();
            if (node == ancestor) {
                ancestor = node->parent;
                continue;
            }
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        if (match->document_order) {
            reverse_items(out, from);
        }
        return 0;
    }
    case AX_NAMESPACE:
        /* The node test matches a namespace node for *, node(), and a name equal to its prefix, but not
           text()/comment()/pi() or prefix:*, since a namespace node has no namespace URI. */
        return apply_namespace_step(out, context, ctx, step, NULL);
    default: { /* AX_PRECEDING_SIBLING */
        Py_ssize_t from = out->len;
        for (struct th_node *node = ctx->prev_sibling; node != NULL; node = node->prev_sibling) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        if (match->document_order) {
            reverse_items(out, from);
        }
        return 0;
    }
    }
}

/* An attribute or namespace node has no children and no siblings; its parent is the
   owner element, and in document order it follows the owner and precedes the owner's
   children (XPath 1.0 §5). Only node() matches it on the self axis, whose principal
   node type is element. */
static int apply_owned_step(xp_nodeset *out, xp_item item, const xn *step, const step_match *match) {
    switch (step->axis) {
    case AX_SELF:
    case AX_DESCENDANT_OR_SELF:
        return step->test == NT_NODE ? ns_push(out, item.node, item.attr) : 0;
    case AX_ANCESTOR_OR_SELF:
        if (step->test == NT_NODE && ns_push(out, item.node, item.attr) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;                                                         /* GCOVR_EXCL_LINE */
        }
        TH_FALLTHROUGH; /* the owner element is the nearest ancestor */
    case AX_ANCESTOR:
        return apply_step(out, item.node, AX_ANCESTOR_OR_SELF, step, match, NULL);
    case AX_PARENT:
        return apply_step(out, item.node, AX_SELF, step, match, NULL);
    case AX_FOLLOWING:
        if (apply_step(out, item.node, AX_DESCENDANT, step, match, NULL) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;                                                          /* GCOVR_EXCL_LINE */
        }
        return apply_step(out, item.node, AX_FOLLOWING, step, match, NULL);
    case AX_PRECEDING:
        return apply_step(out, item.node, AX_PRECEDING, step, match, NULL);
    default: /* the child, descendant, sibling, attribute, and namespace axes are empty */
        return 0;
    }
}

/* Push the first node the step selects from item, where apply_step and apply_owned_step push them all, for the axes
   that take a walk (match->first). Each walk starts at the node nearest to the context, so a match next to it is found
   at once. */
static int apply_first_step(xp_nodeset *out, xp_item item, const xn *step, const step_match *match) {
    struct th_node *ctx = item.node;
    struct th_node *node = NULL;
    enum xp_axis axis = step->axis;
    Py_ssize_t before = out->len;
    int owned = item.attr != -1;
    if (owned) {
        /* as in apply_owned_step: only node() matches the attribute or namespace node itself, it has no children
           and no siblings, and its owner element is its nearest ancestor */
        switch (axis) {
        case AX_DESCENDANT_OR_SELF:
        case AX_ANCESTOR_OR_SELF:
            if (step->test == NT_NODE) {
                return ns_push(out, item.node, item.attr);
            }
            if (axis == AX_DESCENDANT_OR_SELF) {
                return 0;
            }
            break;
        case AX_ANCESTOR:
            axis = AX_ANCESTOR_OR_SELF;
            break;
        case AX_FOLLOWING:
        case AX_PRECEDING:
            break;
        default:
            return 0;
        }
    }
    switch (axis) {
    case AX_CHILD:
    case AX_FOLLOWING_SIBLING:
        node = axis == AX_CHILD ? ctx->first_child : ctx->next_sibling;
        for (; node != NULL && out->len == before; node = node->next_sibling) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    case AX_PRECEDING_SIBLING:
        for (node = ctx->prev_sibling; node != NULL && out->len == before; node = node->prev_sibling) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    case AX_DESCENDANT:
    case AX_DESCENDANT_OR_SELF:
        node = axis == AX_DESCENDANT ? ctx->first_child : ctx;
        for (; node != NULL && out->len == before; node = preorder_next(node, ctx)) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    case AX_ANCESTOR:
    case AX_ANCESTOR_OR_SELF:
        node = axis == AX_ANCESTOR ? ctx->parent : ctx;
        for (; node != NULL && out->len == before; node = node->parent) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    case AX_FOLLOWING:
        /* what follows an attribute or namespace node starts with its owner's children, and what follows a node
           starts after its whole subtree */
        node = owned ? ctx->first_child : NULL;
        for (struct th_node *up = ctx; up != NULL && node == NULL; up = up->parent) {
            node = up->next_sibling;
        }
        for (; node != NULL && out->len == before; node = document_next(node)) {
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    default: { /* AX_PRECEDING */
        /* the walk back through the document meets the ancestors nearest first, so the next one due is the only
           node to leave out */
        struct th_node *ancestor = ctx->parent;
        for (node = document_previous(ctx); node != NULL && out->len == before; node = document_previous(node)) {
            if (node == ancestor) {
                ancestor = node->parent;
                continue;
            }
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        return 0;
    }
    }
}

/* The last step of a path that is only asked whether it selects a node: stop at the first one. Collecting the whole
   axis for every candidate of an outer step, to read nothing but the length of the set, is quadratic on a long sibling
   list. It stays out of line, and off apply_step, so that the ordinary step compiles as it did. */
static TH_NOINLINE int eval_first_step(const xn *step, const step_match *match, xp_ctx *ctx, const xp_nodeset *current,
                                       xp_nodeset *following) {
    (void)ctx; /* only the operation limit of a fuzz build reads it */
    for (Py_ssize_t index = 0; index < current->len && following->len == 0; index++) {
        size_t tested = following->tested;
        if (apply_first_step(following, current->items[index], step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;                                                             /* GCOVR_EXCL_LINE */
        }
#ifdef XP_OPERATION_LIMIT
        size_t tests = following->tested - tested;
        if (xp_charge_nodes(ctx, 1 + (size_t)following->len + tests) < 0) { /* GCOVR_EXCL_BR_LINE: release limit */
            return -3;                                                      /* GCOVR_EXCL_LINE */
        }
#endif
    }
    return 0;
}

/* A node's address through MurmurHash3's 64-bit finalizer: the key of the evaluator's node tables. core/node_map.h
   hashes the creation sequence instead, and a document chooses which sequences a node-set holds, so members picked to
   share one stretch of such a table make every probe a walk of the whole run. It does not choose where the allocator
   put the tree. */
static uint64_t node_address_hash(const struct th_node *node) {
    uint64_t key = (uint64_t)(uintptr_t)node;
    key ^= key >> 33;
    key *= UINT64_C(0xFF51AFD7ED558CCD);
    key ^= key >> 33;
    key *= UINT64_C(0xC4CEB9FE1A85EC53);
    key ^= key >> 33;
    return key;
}

/* The nodes one step's walks have passed, open addressed and at most half full. */
typedef struct {
    const struct th_node **slots;
    size_t capacity;
    size_t count;
} xp_seen;

static size_t seen_slot(const xp_seen *seen, const struct th_node *node) {
    size_t slot = (size_t)node_address_hash(node) & (seen->capacity - 1);
    while (seen->slots[slot] != NULL && seen->slots[slot] != node) {
        slot = (slot + 1) & (seen->capacity - 1);
    }
    return slot;
}

static int seen_has(const xp_seen *seen, const struct th_node *node) {
    return seen->capacity != 0 && seen->slots[seen_slot(seen, node)] != NULL;
}

/* Add a node that seen_has just reported absent. */
static int seen_add(xp_seen *seen, const struct th_node *node) {
    if ((seen->count + 1) * 2 > seen->capacity) {
        xp_seen grown = {NULL, seen->capacity == 0 ? 64 : seen->capacity * 2, seen->count};
        grown.slots = PyMem_Calloc(grown.capacity, sizeof(*grown.slots));
        if (grown.slots == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;             /* GCOVR_EXCL_LINE */
        }
        for (size_t index = 0; index < seen->capacity; index++) {
            if (seen->slots[index] != NULL) {
                grown.slots[seen_slot(&grown, seen->slots[index])] = seen->slots[index];
            }
        }
        PyMem_Free(seen->slots);
        *seen = grown;
    }
    seen->slots[seen_slot(seen, node)] = node;
    seen->count++;
    return 0;
}

/* The next node along an axis that follows a single link of the tree. */
static struct th_node *axis_link(const struct th_node *node, enum xp_axis axis) {
    switch (axis) {
    case AX_FOLLOWING_SIBLING:
        return node->next_sibling;
    case AX_PRECEDING_SIBLING:
        return node->prev_sibling;
    default: /* AX_ANCESTOR, AX_ANCESTOR_OR_SELF */
        return node->parent;
    }
}

/* An ancestor or sibling axis for one of several contexts. Each walk follows its link to the end, so this one stops at
   the first node an earlier context's walk passed: everything beyond it is in out already. */
static int apply_linked_step(xp_nodeset *out, xp_item item, const xn *step, const step_match *match, xp_seen *seen) {
    int ancestors = step->axis == AX_ANCESTOR || step->axis == AX_ANCESTOR_OR_SELF;
    struct th_node *node = item.node;
    Py_ssize_t from = out->len;
    if (item.attr != -1) {
        /* as in apply_owned_step: no siblings, and the owner element is the nearest ancestor */
        if (!ancestors) {
            return 0;
        }
    } else if (step->axis != AX_ANCESTOR_OR_SELF) {
        node = axis_link(node, step->axis);
    }
    for (; node != NULL && (!match->first || out->len == from) && !seen_has(seen, node);
         node = axis_link(node, step->axis)) {
        if (seen_add(seen, node) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;                  /* GCOVR_EXCL_LINE */
        }
        if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;                                   /* GCOVR_EXCL_LINE */
        }
    }
    /* No predicate reads the proximity order, so a backward run is left in document order, the attribute after its
       owner: sort_unique then has nothing to reorder when the contexts came in that order too. */
    if (step->axis != AX_FOLLOWING_SIBLING) {
        reverse_items(out, from);
    }
    if (item.attr != -1 && step->axis == AX_ANCESTOR_OR_SELF && step->test == NT_NODE) {
        return ns_push(out, item.node, item.attr);
    }
    return 0;
}

/* Drop from the items one context or walk just added, [from, set->len), the nodes an earlier one already contributed,
   and remember the rest. An attribute or namespace node is its context's own and leads them, so it neither repeats
   nor moves. */
static int drop_repeats(xp_nodeset *set, Py_ssize_t from, xp_seen *seen) {
    Py_ssize_t write_pos = from;
    for (Py_ssize_t read_pos = from; read_pos < set->len; read_pos++) {
        xp_item item = set->items[read_pos];
        if (item.attr == -1) {
            if (seen_has(seen, item.node)) {
                continue;
            }
            if (seen_add(seen, item.node) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                       /* GCOVR_EXCL_LINE */
            }
        }
        set->items[write_pos++] = item;
    }
    set->len = write_pos;
    return 0;
}

/* The following or preceding axis for several contexts at once. Each walk runs to an end of the document, so it also
   yields every node that a context it passes on the way would. Contexts in document order let one walk pass all the
   others. One that no walk passed (a variable or an extension function can hold nodes of several trees) gets a walk
   of its own, less the nodes an earlier walk yielded. */
static int apply_document_step(xp_nodeset *out, const xn *step, const step_match *match, const xp_nodeset *contexts,
                               xp_seen *seen) {
    const xp_item *items = contexts->items;
    if (step->axis == AX_PRECEDING) {
        Py_ssize_t left = contexts->len;
        while (left > 0) {
            /* backward from the last context left; the axis leaves out the context and its ancestors, and the walk
               meets those nearest first, so the next one due is the only node to test against */
            Py_ssize_t from = out->len;
            struct th_node *skip = items[left - 1].node;
            for (struct th_node *node = skip; node != NULL && (!match->first || out->len == 0);
                 node = document_previous(node)) {
                while (left > 0 && items[left - 1].node == node) {
                    left--;
                }
                if (node == skip) {
                    skip = node->parent;
                } else if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                    return -1;                                          /* GCOVR_EXCL_LINE */
                }
            }
            if (match->first && out->len > 0) {
                return 0;
            }
            reverse_items(out, from); /* into document order, which sort_unique keeps without sorting */
            if (left > 0 || seen->count > 0) {
                if (drop_repeats(out, from, seen) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                    return -1;                           /* GCOVR_EXCL_LINE */
                }
            }
        }
        return 0;
    }
    Py_ssize_t index = 0;
    while (index < contexts->len) {
        xp_item item = items[index++];
        /* a context inside this one ends no later, so its walk covers this one's */
        struct th_node *inner = index < contexts->len && item.attr == -1 ? items[index].node : NULL;
        while (inner != NULL && inner != item.node) {
            inner = inner->parent;
        }
        if (inner != NULL) {
            continue;
        }
        /* after the whole subtree of a node; after the owner element of an attribute or namespace node, as for the
           owner's other ones */
        while (index < contexts->len && items[index].node == item.node) {
            index++;
        }
        Py_ssize_t from = out->len;
        struct th_node *node = item.attr == -1 ? NULL : document_next(item.node);
        for (struct th_node *up = item.node; item.attr == -1 && up != NULL && node == NULL; up = up->parent) {
            node = up->next_sibling;
        }
        for (; node != NULL && (!match->first || out->len == 0); node = document_next(node)) {
            while (index < contexts->len && items[index].node == node) {
                index++;
            }
            if (emit_if_match(out, node, step, match) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                   /* GCOVR_EXCL_LINE */
            }
        }
        if (index < contexts->len || seen->count > 0) {
            if (drop_repeats(out, from, seen) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                           /* GCOVR_EXCL_LINE */
            }
        }
    }
    return 0;
}

/* A table keyed on the node's address. th_node_map starts its probe from the creation sequence, which the document
   chooses, so a document can crowd its members into one run of slots. Addresses are not the document's to choose, and
   the mix below spreads the low bits the allocator leaves zero. */
typedef struct {
    const struct th_node *node;
    union {
        Py_ssize_t value;         /* a sibling position */
        struct th_node *root;     /* a memoized root (root_store) */
        struct xp_index *index;   /* the positional index of a tree root */
        const th_node_attr *attr; /* a memoized language declaration (declaration_store) */
    };
} addr_entry;

typedef struct {
    addr_entry *entries;
    size_t capacity;
    size_t count;
} addr_map;

/* Probes count no work step: the allocator, not the document, decides how long they run, so counting them would change
   one input's step total from run to run. The other address-keyed tables leave their probes uncounted too. */
static size_t addr_slot(const addr_map *map, const struct th_node *node) {
    size_t slot = (size_t)node_address_hash(node) & (map->capacity - 1);
    while (map->entries[slot].node != NULL && map->entries[slot].node != node) {
        slot = (slot + 1) & (map->capacity - 1);
    }
    return slot;
}

static Py_ssize_t addr_map_find(const addr_map *map, const struct th_node *node) {
    return map->capacity == 0 ? 0 : map->entries[addr_slot(map, node)].value;
}

/* Values are positive indices; zero marks an absent node. Callers insert each node once. */
static int addr_map_insert(addr_map *map, const struct th_node *node, Py_ssize_t value) {
    if (map->count + 1 > map->capacity / 2) {
        size_t capacity;
        size_t bytes;
        const int grew = th_grow_cap((map->count + 1) * 2, map->capacity, 16, sizeof(addr_entry), &capacity, &bytes);
        if (!grew) {   /* GCOVR_EXCL_BR_LINE: allocation size overflow */
            return -1; /* GCOVR_EXCL_LINE: allocation size overflow */
        }
        addr_map grown = {PyMem_Calloc(1, bytes), capacity, map->count};
        if (grown.entries == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;               /* GCOVR_EXCL_LINE */
        }
        for (size_t index = 0; index < map->capacity; index++) {
            if (map->entries[index].node != NULL) {
                grown.entries[addr_slot(&grown, map->entries[index].node)] = map->entries[index];
            }
        }
        PyMem_Free(map->entries);
        *map = grown;
    }
    map->entries[addr_slot(map, node)] = (addr_entry){node, {value}};
    map->count++;
    return 0;
}

/* Point node at value, adding it when the map does not hold it yet. */
static int addr_map_set(addr_map *map, const struct th_node *node, Py_ssize_t value) {
    if (map->capacity != 0 && map->entries[addr_slot(map, node)].node == node) {
        map->entries[addr_slot(map, node)].value = value;
        return 0;
    }
    return addr_map_insert(map, node, value);
}

static struct th_node *known_root(const addr_map *roots, const struct th_node *node) {
    return roots->capacity == 0 ? NULL : roots->entries[addr_slot(roots, node)].root;
}

/* Point node at root in the roots map, replacing any root it held. Out of memory, node stays out of the map, which
   costs later climbs the steps it would have saved. */
static void root_store(addr_map *roots, const struct th_node *node, struct th_node *root) {
    if (known_root(roots, node) == NULL) {
        if (addr_map_insert(roots, node, 0) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return;                                /* GCOVR_EXCL_LINE */
        }
    }
    roots->entries[addr_slot(roots, node)].root = root;
}

/* The walk memo: what a predicate's axis walk found from each node it has passed, keyed by the node and a tag of the
   step and the walk (enum xp_walk_kind). Contexts whose walks share a stretch of the tree then read the stretch once.
   An entry summarizes the walk from its node in one direction: the nearest good node the walk reaches, and how many
   good nodes it reaches. */
enum xp_walk_kind {
    XW_GOOD,      /* the node passes the step's test and its rest; cached only when the step has a rest */
    XW_PARENT,    /* up through the ancestors */
    XW_PREV,      /* back through the preceding siblings */
    XW_NEXT,      /* on through the following siblings */
    XW_DOC_PREV,  /* back through the document, ancestors included */
    XW_DOC_NEXT,  /* on through the document, descendants included */
    XW_AFTER,     /* the node after the node's whole subtree; its nearest field, count unused */
    XW_PRECEDING, /* the nearest good preceding node that is not an ancestor: the preceding axis's answer */
};

typedef struct {
    const struct th_node *node;
    uint32_t tag;
    struct th_node *nearest;
    Py_ssize_t count;
} walk_entry;

typedef struct {
    walk_entry *entries;
    size_t capacity;
    size_t count;
    size_t *memo_bytes;
    size_t *memo_limit;
} walk_map;

#define XP_MEMO_BYTE_LIMIT ((size_t)64 * 1024 * 1024)

static int memo_reserve(size_t *used, size_t limit, size_t bytes) {
    if (bytes > limit - *used) {
        PyErr_SetString(PyExc_ValueError, "XPath evaluation exceeds the index memory limit");
        return -1;
    }
    *used += bytes;
    return 0;
}

static size_t walk_slot(const walk_map *map, const struct th_node *node, uint32_t tag) {
    uint64_t key = node_address_hash(node) + (uint64_t)tag * UINT64_C(0x9E3779B97F4A7C15);
    size_t slot = (size_t)key & (map->capacity - 1);
    while (map->entries[slot].node != NULL && (map->entries[slot].node != node || map->entries[slot].tag != tag)) {
        slot = (slot + 1) & (map->capacity - 1);
    }
    return slot;
}

static walk_entry *walk_find(const walk_map *map, const struct th_node *node, uint32_t tag) {
    if (map->capacity == 0) {
        return NULL;
    }
    walk_entry *entry = &map->entries[walk_slot(map, node, tag)];
    return entry->node == NULL ? NULL : entry;
}

/* Add an entry the caller has just found absent. */
static int walk_put(walk_map *map, const struct th_node *node, uint32_t tag, struct th_node *nearest,
                    Py_ssize_t count) {
    if ((map->count + 1) * 2 > map->capacity) {
        size_t capacity = map->capacity == 0 ? 64 : map->capacity * 2;
        if (memo_reserve(map->memo_bytes, *map->memo_limit, (capacity - map->capacity) * sizeof(walk_entry)) < 0) {
            return -1;
        }
        walk_map grown = {PyMem_Calloc(capacity, sizeof(walk_entry)), capacity, map->count, map->memo_bytes,
                          map->memo_limit};
        if (grown.entries == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;               /* GCOVR_EXCL_LINE */
        }
        for (size_t index = 0; index < map->capacity; index++) {
            if (map->entries[index].node != NULL) {
                grown.entries[walk_slot(&grown, map->entries[index].node, map->entries[index].tag)] =
                    map->entries[index];
            }
        }
        PyMem_Free(map->entries);
        *map = grown;
    }
    map->entries[walk_slot(map, node, tag)] = (walk_entry){node, tag, nearest, count};
    map->count++;
    return 0;
}

/* The positional index of one tree, built once per evaluation for the steps whose positional predicate the walk memo
   cannot answer (index_select). The nodes are numbered in document order, and each subtree spans the numbers from its
   own up to end. A chain links each good node to the nearest good node above it on an axis (its nearest good ancestor,
   or the nearest good sibling on one side), counts the good nodes above it, and carries a skew-binary jump pointer, so
   the node a given number of links away is found in O(log n). */
typedef struct {
    Py_ssize_t *parent; /* the next node of the chain, or -1 */
    Py_ssize_t *depth;  /* the good nodes above this one on the chain */
    Py_ssize_t *jump;   /* a jump pointer, see chain_jump */
} xp_chain;

typedef struct xp_steps xp_steps;

typedef struct xp_index xp_index;

struct xp_steps {
    int chains; /* XP_CHAIN_* bits of the chains built so far */
    Py_ssize_t count;
    Py_ssize_t *good;   /* the document-order numbers of the step's good nodes, ascending */
    Py_ssize_t *before; /* before[n]: the good nodes numbered below n */
    xp_chain ancestor;  /* parent: the nearest good proper ancestor */
    xp_chain next;      /* parent: the nearest good following sibling */
    xp_chain prev;      /* parent: the nearest good preceding sibling */
};

struct xp_index {
    xp_index *next;
    struct th_node *root;
    Py_ssize_t size;
    struct th_node **nodes; /* in document order */
    Py_ssize_t *end;        /* the last number of each node's subtree */
    addr_map numbers;       /* the document-order number of each node, plus one */
    xp_steps **steps;
    size_t step_count;
};

static void xp_chain_free(xp_chain *chain) {
    PyMem_Free(chain->parent);
    PyMem_Free(chain->depth);
    PyMem_Free(chain->jump);
}

void xp_index_free(xp_index *index) {
    for (size_t slot = 0; slot < index->step_count; slot++) {
        xp_steps *steps = index->steps == NULL ? NULL : index->steps[slot]; /* GCOVR_EXCL_BR_LINE: allocation failure */
        if (steps == NULL) {
            continue;
        }
        xp_chain_free(&steps->ancestor);
        xp_chain_free(&steps->next);
        xp_chain_free(&steps->prev);
        PyMem_Free(steps->good);
        PyMem_Free(steps->before);
        PyMem_Free(steps);
    }
    PyMem_Free(index->steps);
    PyMem_Free(index->nodes);
    PyMem_Free(index->end);
    PyMem_Free(index->numbers.entries);
    PyMem_Free(index);
}

/* The resolved name tests of one program, by step index, valid for the tree, attr_version and unlinks they were
   resolved against. Every caller evaluates a program with one set of namespaces, its own bindings or the
   evaluation's, so the namespaces need no check. */
typedef struct {
    const xp_program *program;
    struct th_tree *tree;
    uint64_t attr_version;
    uint64_t unlinks;
    step_match *matches;
    uint8_t *known;
} xp_name_slot;

/* An open-addressed table of xp_name_slot by program, so an XSLT run that alternates between expressions keeps each
   one's resolved names. A program is the key, so a caller that frees one while the memo lives must drop the memo. */
struct xp_name_memo {
    xp_name_slot *slots;
    size_t capacity;
    size_t count;
};

static size_t name_slot_index(const xp_name_memo *memo, const xp_program *prog) {
    size_t slot = (size_t)(((uintptr_t)prog >> 4) * UINT64_C(0x9E3779B97F4A7C15) >> 32) & (memo->capacity - 1);
    while (memo->slots[slot].program != NULL && memo->slots[slot].program != prog) {
        slot = (slot + 1) & (memo->capacity - 1);
    }
    return slot;
}

static void name_memo_clear(xp_name_memo *memo) {
    for (size_t slot = 0; slot < memo->capacity; slot++) {
        PyMem_Free(memo->slots[slot].matches);
        PyMem_Free(memo->slots[slot].known);
    }
    PyMem_Free(memo->slots);
}

void xp_name_memo_free(xp_name_memo *memo) {
    if (memo != NULL) {
        name_memo_clear(memo);
        PyMem_Free(memo);
    }
}

/* The slot of prog, added empty when absent; NULL with MemoryError set on allocation failure. */
static xp_name_slot *name_slot(xp_name_memo *memo, const xp_program *prog) {
    if ((memo->count + 1) * 2 > memo->capacity) {
        xp_name_memo grown = {PyMem_Calloc(memo->capacity == 0 ? 8 : memo->capacity * 2, sizeof(xp_name_slot)),
                              memo->capacity == 0 ? 8 : memo->capacity * 2, memo->count};
        if (grown.slots == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();      /* GCOVR_EXCL_LINE */
            return NULL;           /* GCOVR_EXCL_LINE */
        }
        for (size_t slot = 0; slot < memo->capacity; slot++) {
            if (memo->slots[slot].program != NULL) {
                grown.slots[name_slot_index(&grown, memo->slots[slot].program)] = memo->slots[slot];
            }
        }
        PyMem_Free(memo->slots);
        *memo = grown;
    }
    xp_name_slot *slot = &memo->slots[name_slot_index(memo, prog)];
    if (slot->program == NULL) {
        slot->matches = PyMem_Calloc((size_t)prog->count, sizeof(step_match));
        slot->known = PyMem_Calloc((size_t)prog->count, sizeof(uint8_t));
        if (slot->matches == NULL || slot->known == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(slot->matches);                      /* GCOVR_EXCL_LINE */
            PyMem_Free(slot->known);                        /* GCOVR_EXCL_LINE */
            *slot = (xp_name_slot){0};                      /* GCOVR_EXCL_LINE */
            PyErr_NoMemory();                               /* GCOVR_EXCL_LINE */
            return NULL;                                    /* GCOVR_EXCL_LINE */
        }
        slot->program = prog;
        memo->count++;
    }
    return slot;
}

typedef struct {
    const Py_UCS4 *source;
    Py_ssize_t length;
    double number;
} xp_number_verdict;

/* The positions map holds the sibling positions the evaluation has numbered, keyed by child. A parent's children are
   numbered together the first time two of them need ordering, so a set that keeps meeting one long sibling list walks
   it once per evaluation. The roots map holds the root a deep climb reached for each node it passed (climb_memoized),
   as of `unlinks`. The rank maps number each tree once the sorts have spent as much (rank_trees), until a mutation
   invalidates them. langs is the evaluation's lang() memo when its caller passes none (xp_lang_memoized). index holds
   the positional indexes of the evaluation's trees (index_select). names holds the resolved name tests
   (build_step_match). */
typedef struct {
    const struct th_node *node;
    int32_t expr;
    Py_ssize_t attr;
    int keep;
} xp_pred_verdict;

#define XP_PRED_VERDICTS 1024

/* The value of a hoisted expression (eval_hoisted), computed against root when the expression reads it. */
typedef struct {
    int kept;
    struct th_node *root;
    xp_result value;
} xp_hoisted_value;

/* What a kept step (step_kept in parser.c) selected from one node, as a stretch of the tables' items. */
typedef struct {
    const struct th_node *node;
    Py_ssize_t attr;
    int32_t key; /* the step's index, twice, plus one when the walk handed a reverse axis back in document order */
    Py_ssize_t start;
    Py_ssize_t len;
} xp_step_entry;

typedef struct {
    xp_step_entry *entries;
    size_t capacity;
    size_t count;
    xp_nodeset items;
} xp_step_tables;

/* The value a keyed expression (XK_KEYED) took in one context. position and size are 0 when it does not read them. */
typedef struct {
    const struct th_node *node; /* NULL for an empty slot */
    Py_ssize_t attr;
    Py_ssize_t position;
    Py_ssize_t size;
    int32_t expr;
    xp_result value;
} xp_keyed_value;

typedef struct {
    xp_keyed_value *entries;
    size_t capacity;
    size_t count;
} xp_keyed_values;

/* One copy of a string value that keyed values hold. */
typedef struct {
    uint32_t hash;
    Py_ssize_t len;
    Py_UCS4 text[];
} xp_shared_string;

typedef struct {
    xp_shared_string **entries;
    size_t capacity;
    size_t count;
} xp_shared_strings;

/* What an evaluation keeps while no Python code runs (memo_allowed), allocated on first use. */
typedef struct {
    xp_hoisted_value *hoisted; /* by expression index, hoisted_count of them */
    int32_t hoisted_count;
    xp_step_tables tables;
    xp_keyed_values values;
    xp_shared_strings strings; /* the text of every non-empty string among values, each held once */
    size_t table_bytes;        /* what tables, the hoisted values and the keyed values hold, up to XP_MEMO_BYTE_LIMIT */
} xp_kept;

/* The roots of the trees rank_trees numbered, and root_order's numbering of separate trees. Kept out of xp_caches,
   which every evaluation allocates, so that only an evaluation that ranks trees pays for them. */
typedef struct {
    struct th_node **ranked;
    Py_ssize_t ranked_count;
    addr_map orders;
} xp_tree_orders;

struct xp_caches {
    xr_cache regex;
    xp_number_verdict *numbers;
    const struct th_tree *numbers_tree;
    uint64_t numbers_version;
    addr_map positions;
    const struct th_tree *watched;
    uint64_t watched_edits;
    uint64_t watched_unlinks;
    addr_map roots;
    addr_map ranks;
    addr_map rank_roots; /* each ranked node's place in trees->ranked, from 1 */
    xp_tree_orders *trees;
    Py_ssize_t rank_spent;
    Py_ssize_t rank_checked;
    uint64_t rank_unlinks;
    uint64_t rank_frees;
    uint64_t unlinks;
    xp_lang_memo *langs;
    walk_map walks;
    Py_ssize_t gather_repeated;
    size_t memo_bytes;
    size_t memo_limit;
    size_t overlap_spent;
    xp_index *index;
    int32_t *canonical_steps;
    size_t walk_node_bytes;
    addr_map indexes;
    xp_pred_verdict *verdicts;
    size_t verdict_capacity;
    size_t verdict_count;
    int counted_descendants;
    xp_name_memo names;
    addr_map walk_counted; /* per tree root, how far direct_exists has counted it, see count_tree */
    int tree_counted;
    xp_kept *kept;
};

static xp_caches *caches_get(xp_caches **caches) {
    if (*caches == NULL) {
        *caches = PyMem_Calloc(1, sizeof(xp_caches));
        if (*caches != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            (*caches)->walks.memo_bytes = &(*caches)->memo_bytes;
            (*caches)->walks.memo_limit = &(*caches)->memo_limit;
            (*caches)->memo_limit = XP_MEMO_BYTE_LIMIT;
        }
    }
    return *caches;
}

static xp_tree_orders *tree_orders_get(xp_caches *caches) {
    if (caches->trees == NULL) {
        caches->trees = PyMem_Calloc(1, sizeof(xp_tree_orders));
    }
    return caches->trees;
}

static void tree_orders_free(xp_tree_orders *trees) {
    if (trees != NULL) {
        PyMem_Free(trees->ranked);
        PyMem_Free(trees->orders.entries);
        PyMem_Free(trees);
    }
}

Py_ssize_t xp_gather_spent(xp_ctx *ctx) {
    return *ctx->caches == NULL ? 0 : (*ctx->caches)->gather_repeated;
}

int xp_gather_add(xp_ctx *ctx, Py_ssize_t length) {
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    caches->gather_repeated += length;
    return 0;
}

void xp_gather_restore(xp_ctx *ctx, Py_ssize_t spent) {
    if (*ctx->caches != NULL) {
        (*ctx->caches)->gather_repeated = spent;
    }
}

xr_cache *xp_regex_cache(xp_ctx *ctx) {
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    return &caches->regex;
}

static Py_ssize_t growth_spent(xp_caches *const *caches) {
    return *caches == NULL ? 0 : (*caches)->regex.grown;
}

static void growth_restore(xp_caches **caches, Py_ssize_t spent) {
    if (*caches != NULL) {
        (*caches)->regex.grown = spent;
    }
}

static void charge_order(size_t eighths);

static void ranks_forget(xp_caches *caches) {
    PyMem_Free(caches->ranks.entries);
    PyMem_Free(caches->rank_roots.entries);
    caches->ranks = (addr_map){0};
    caches->rank_roots = (addr_map){0};
    if (caches->trees != NULL) {
        PyMem_Free(caches->trees->ranked);
        caches->trees->ranked = NULL;
        caches->trees->ranked_count = 0;
    }
    caches->rank_unlinks = th_tree_unlinks();
    caches->rank_frees = th_tree_frees();
}

/* Whether a node has left its parent or a tree was freed since the ranks were numbered (th_tree_frees). */
static int ranks_stale(const xp_caches *caches) {
    return caches->rank_unlinks != th_tree_unlinks() || caches->rank_frees != th_tree_frees();
}

static TH_NOINLINE void xp_order_forget(xp_caches *caches) {
    PyMem_Free(caches->positions.entries);
    caches->positions = (addr_map){0};
    ranks_forget(caches);
}

static void positions_refresh(xp_caches *caches, const struct th_tree *tree) {
    uint64_t edits = th_tree_id_version(tree);
    uint64_t unlinks = th_tree_unlinks();
    if (caches->watched != tree || caches->watched_edits != edits || caches->watched_unlinks != unlinks) {
        PyMem_Free(caches->positions.entries);
        caches->positions = (addr_map){0};
        caches->watched = tree;
        caches->watched_edits = edits;
        caches->watched_unlinks = unlinks;
    }
}

/* Positions numbered before the first callback have no tree version, so discard them once. The ranks stay: a callback
   that unlinks a node or frees a tree makes them stale (ranks_stale), and a node it adds has no rank, so a sort that
   meets one ranks its set again. */
TH_NOINLINE void xp_order_watch(xp_caches *caches, const struct th_tree *tree) {
    if (caches != NULL) {
        positions_refresh(caches, tree);
    }
}

static Py_ssize_t known_position(xp_caches *const *caches, struct th_node *node) {
    if (*caches == NULL) {
        return 0;
    }
    if ((*caches)->watched != NULL) {
        positions_refresh(*caches, (*caches)->watched);
    }
    return addr_map_find(&(*caches)->positions, node);
}

/* Ancestors a root climb passes before it consults the root memo, so the memo stays off the path of ordinary depths. */
#define XP_ROOT_CLIMB 32

/* The next node a climb from node visits: the root the memo holds for it, else its parent. */
static struct th_node *climb_step(const addr_map *roots, struct th_node *node) {
    struct th_node *known = known_root(roots, node);
    return known != NULL ? known : node->parent;
}

/* Climbs from `from`, a node XP_ROOT_CLIMB ancestors below the context, to the root through the root memo, then points
   every node visited at that root. A climb through a deep tree thus walks each node about once per evaluation, however
   many context nodes lie beneath it. A Python callback may move nodes, so the memo is kept only while no node has left
   its parent (th_tree_unlinks); a memoized root that has since gained a parent is climbed on from. */
static struct th_node *climb_memoized(xp_ctx *ctx, struct th_node *document, struct th_node *from) {
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) {                                  /* GCOVR_EXCL_BR_LINE: allocation failure */
        while (from != document && from->parent != NULL) { /* GCOVR_EXCL_LINE */
            from = from->parent;                           /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE */
        return from; /* GCOVR_EXCL_LINE */
    }
    uint64_t unlinks = th_tree_unlinks();
    if (caches->unlinks != unlinks) {
        PyMem_Free(caches->roots.entries);
        caches->roots = (addr_map){0};
        caches->unlinks = unlinks;
    }
    struct th_node *top = from;
    while (top != document && top->parent != NULL) {
        TH_WORK_STEP();
        top = climb_step(&caches->roots, top);
    }
    for (struct th_node *walked = from; walked != top;) {
        TH_WORK_STEP();
        struct th_node *next = climb_step(&caches->roots, walked);
        if (next != top) {
            root_store(&caches->roots, walked, top);
        }
        walked = next;
    }
    return top;
}

/* lang()'s answers past its first ancestors: each node a climb passed maps to the attribute declaring its language, or
   to the parentless top a climb that met no declaration reached. They are read off the tree's attributes and parent
   links, so the memo is kept only while no attribute was written (th_tree_attr_version; a write can also move the
   array an answer points into) and no node has left its parent (th_tree_unlinks). Python code between two lang() calls
   (an extension function, a finalizer the pins release) bumps one or the other when it edits either. Every other link
   gives a parentless node a parent: the declarations below a top stay where they were, but one can now sit above it,
   so a top that has gained a parent answers only for the nodes up to it. */
struct xp_lang_memo {
    addr_map declared;
    addr_map tops;
    uint64_t attr_version;
    uint64_t unlinks;
};

void xp_lang_memo_free(xp_lang_memo *memo) {
    if (memo != NULL) {
        PyMem_Free(memo->declared.entries);
        PyMem_Free(memo->tops.entries);
        PyMem_Free(memo);
    }
}

static const th_node_attr *known_declaration(const addr_map *declared, const struct th_node *node) {
    return declared->capacity == 0 ? NULL : declared->entries[addr_slot(declared, node)].attr;
}

/* Point node, which the map does not hold, at the attribute declaring its language. Out of memory, node stays out of
   the map, which costs later climbs the steps it would have saved. */
static void declaration_store(addr_map *declared, const struct th_node *node, const th_node_attr *attr) {
    if (addr_map_insert(declared, node, 0) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return;                                   /* GCOVR_EXCL_LINE */
    }
    declared->entries[addr_slot(declared, node)].attr = attr;
}

/* The memo of ctx's caller, else of its evaluation, emptied if the tree changed since it was filled; NULL out of
   memory. */
static xp_lang_memo *lang_memo(xp_ctx *ctx) {
    xp_lang_memo **slot = ctx->langs;
    if (slot == NULL) {
        xp_caches *caches = caches_get(ctx->caches);
        if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;      /* GCOVR_EXCL_LINE */
        }
        slot = &caches->langs;
    }
    if (*slot == NULL) {
        *slot = PyMem_Calloc(1, sizeof(xp_lang_memo));
        if (*slot == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;     /* GCOVR_EXCL_LINE */
        }
    }
    xp_lang_memo *memo = *slot;
    uint64_t attr_version = th_tree_attr_version(ctx->tree);
    uint64_t unlinks = th_tree_unlinks();
    if (memo->attr_version != attr_version || memo->unlinks != unlinks) {
        PyMem_Free(memo->declared.entries);
        PyMem_Free(memo->tops.entries);
        *memo = (xp_lang_memo){.attr_version = attr_version, .unlinks = unlinks};
    }
    return memo;
}

/* Climbs from `from` to the first node that declares a language, is the top, or has its answer in the memo, then
   points every node it passed at that answer. A predicate that asks for every node of a deep tree, or of one below an
   element with many attributes, thus reads each attribute and follows each parent link about once per memo. */
const th_node_attr *xp_lang_memoized(xp_ctx *ctx, struct th_node *from, uint32_t xml_lang_atom) {
    xp_lang_memo *memo = lang_memo(ctx);
    if (memo == NULL) {                             /* GCOVR_EXCL_BR_LINE: allocation failure */
        for (; from != NULL; from = from->parent) { /* GCOVR_EXCL_LINE */
            const th_node_attr *declared = xp_node_lang_attr(ctx->tree, from, xml_lang_atom); /* GCOVR_EXCL_LINE */
            if (declared != NULL) {                                                           /* GCOVR_EXCL_LINE */
                return declared;                                                              /* GCOVR_EXCL_LINE */
            }
        } /* GCOVR_EXCL_LINE */
        return NULL; /* GCOVR_EXCL_LINE */
    }
    const th_node_attr *declared = NULL;
    struct th_node *top = NULL;
    struct th_node *node = from;
    for (;;) {
        TH_WORK_STEP();
        declared = known_declaration(&memo->declared, node);
        if (declared != NULL) {
            break;
        }
        struct th_node *known = known_root(&memo->tops, node);
        if (known != NULL && known->parent == NULL) {
            top = known;
            break;
        }
        if (known != NULL) {
            node = known->parent;
            continue;
        }
        declared = xp_node_lang_attr(ctx->tree, node, xml_lang_atom);
        if (declared != NULL || node->parent == NULL) {
            top = node;
            node = node->parent;
            break;
        }
        node = node->parent;
    }
    for (struct th_node *walked = from; walked != node;) {
        TH_WORK_STEP();
        struct th_node *known = known_root(&memo->tops, walked);
        struct th_node *next = known != NULL ? known->parent : walked->parent;
        if (declared != NULL) {
            declaration_store(&memo->declared, walked, declared);
        } else {
            root_store(&memo->tops, walked, top);
        }
        walked = next;
    }
    return declared;
}

struct th_node *tree_root(xp_ctx *ctx) {
    xp_root *root = ctx->root;
    if (root->node != NULL && (root->fixed || !root->mixed)) {
        return root->node;
    }
    struct th_node *document = th_tree_document(ctx->tree);
    struct th_node *node = ctx->node;
    if (root->mixed) {
        for (int budget = XP_ROOT_CLIMB; node != document && node->parent != NULL; node = node->parent) {
            TH_WORK_STEP();
            if (--budget < 0) {
                return climb_memoized(ctx, document, node);
            }
        }
        return node;
    }
    while (node != document && node->parent != NULL) {
        TH_WORK_STEP();
        node = node->parent;
    }
    /* A parsed fragment's root is where `/` stops, yet the parent axis goes on to the document node above it, which
       is its own root: that one tree has two. */
    root->mixed |= document != NULL && document->parent != NULL;
    if (!root->mixed) {
        root->node = node;
    }
    return node;
}

/* The node's depth, or -1 once the walk spends *budget. */
static Py_ssize_t node_depth(struct th_node *node, Py_ssize_t *budget) {
    Py_ssize_t remaining = *budget;
    for (struct th_node *up = node->parent; up != NULL; up = up->parent) {
        TH_WORK_STEP();
        if (--remaining < 0) {
            *budget = 0;
            return -1;
        }
    }
    Py_ssize_t depth = *budget - remaining;
    *budget = remaining;
    return depth;
}

/* A sort shares xp_order_budget(len) steps across one set of len items for comparing positions through the tree links.
   A set whose order the links settle only after long walks (a wide sibling list, a deep chain) is ranked once instead,
   and so are nodes in separate trees, which no link orders. */
#define XP_ORDER_UNKNOWN 2

static inline Py_ssize_t xp_order_budget(Py_ssize_t len) {
    return 64 * len + 256;
}

/* The order of two children of one parent. The budget the caller shares across a whole sort keeps a long list from
   paying the sibling walk for every pair. */
static int sibling_order(struct th_node *left, struct th_node *right, Py_ssize_t *budget) {
    Py_ssize_t steps = *budget;
    struct th_node *ahead = left->next_sibling;
    while (ahead != right && ahead != NULL && steps > 0) {
        TH_WORK_STEP();
        ahead = ahead->next_sibling;
        steps--;
    }
    *budget = steps;
    if (ahead == right) {
        return -1;
    }
    if (ahead == NULL && left->parent == NULL) {
        /* A parentless node has no siblings, so its tree is not the right node's: the set's ranks decide. */
        return XP_ORDER_UNKNOWN;
    }
    return ahead == NULL ? 1 : XP_ORDER_UNKNOWN;
}

/* Negative when left precedes right in document (pre-order); positive otherwise; XP_ORDER_UNKNOWN once the walks spend
   the budget or the nodes lie in separate trees. Never called with left == right. Out of line, so item_order stays
   small enough to inline into the sort's loop. */
static TH_NOINLINE int node_before(xp_caches **caches, struct th_node *left, struct th_node *right,
                                   Py_ssize_t *budget) {
    if (*caches != NULL && (*caches)->ranks.count != 0) {
        if (ranks_stale(*caches)) {
            xp_order_forget(*caches);
        } else {
            Py_ssize_t left_root = addr_map_find(&(*caches)->rank_roots, left);
            if (left_root != 0 && left_root == addr_map_find(&(*caches)->rank_roots, right)) {
                return addr_map_find(&(*caches)->ranks, left) < addr_map_find(&(*caches)->ranks, right) ? -1 : 1;
            }
        }
    }
    struct th_node *left_parent = left->parent;
    struct th_node *right_parent = right->parent;
    if (right_parent == left) {
        return -1;
    }
    if (left_parent == right) {
        return 1;
    }
    struct th_node *walk_left = left;
    struct th_node *walk_right = right;
    /* Most pairs a sort meets are cousins a level or two apart: find their sibling ancestors without the walks to
       the root that the general case takes. */
    int near = left_parent != right_parent && left_parent != NULL && right_parent != NULL;
    if (near && left_parent->parent == right_parent) {
        walk_left = left_parent;
    } else if (near && right_parent->parent == left_parent) {
        walk_right = right_parent;
    } else if (near && left_parent->parent == right_parent->parent) {
        walk_left = left_parent;
        walk_right = right_parent;
    } else if (left_parent != right_parent) {
        Py_ssize_t dx = node_depth(left, budget);
        Py_ssize_t dy = dx < 0 ? -1 : node_depth(right, budget);
        if (dy < 0) {
            return XP_ORDER_UNKNOWN;
        }
        for (Py_ssize_t index = dx; index > dy; index--) {
            walk_left = walk_left->parent;
        }
        for (Py_ssize_t index = dy; index > dx; index--) {
            walk_right = walk_right->parent;
        }
        if (walk_left == walk_right) {
            return dx < dy ? -1 : 1; /* the shallower original node is an ancestor of the other */
        }
        while (walk_left->parent != walk_right->parent) {
            walk_left = walk_left->parent;
            walk_right = walk_right->parent;
        }
    }
    if (walk_left->next_sibling == walk_right) {
        return -1;
    }
    if (walk_right->next_sibling == walk_left) {
        return 1;
    }
    return sibling_order(walk_left, walk_right, budget);
}

/* Order items sharing a node: the node itself first, then its namespace nodes, then its attributes, as XPath 1.0
   section 5 orders them within an element. */
Py_ssize_t xp_item_rank(Py_ssize_t attr) {
    if (attr == -1) {
        return 0; /* the node */
    }
    if (xp_is_namespace(attr)) {
        return 1 + xp_namespace_ordinal(attr);
    }
    xp_attribute *snapshot = item_snapshot((xp_item){NULL, attr});
    return XP_ATTRIBUTE_RANK + (snapshot == NULL ? attr >> 1 : snapshot->ordinal);
}

static int same_node_order(const xp_item *left, const xp_item *right) {
    if (left->attr == right->attr) {
        return 0;
    }
    Py_ssize_t left_rank = xp_item_rank(left->attr);
    Py_ssize_t right_rank = xp_item_rank(right->attr);
    if (left_rank != right_rank) {
        return left_rank < right_rank ? -1 : 1;
    }
    uint32_t left_name = xp_item_attribute(NULL, *left)->name_atom;
    uint32_t right_name = xp_item_attribute(NULL, *right)->name_atom;
    return left_name < right_name ? -1 : 1;
}

static int item_order(xp_caches **caches, const xp_item *left, const xp_item *right, Py_ssize_t *budget) {
    TH_WORK_STEP();
    if (left->node == right->node) {
        return same_node_order(left, right);
    }
    /* inline for the next sibling, which a sorted step result meets at nearly every pair */
    return left->node->next_sibling == right->node ? -1 : node_before(caches, left->node, right->node, budget);
}

/* An item with its node's preorder rank among the set. */
typedef struct {
    xp_item item;
    Py_ssize_t rank;
    Py_ssize_t tree_rank;
} ranked_item;

/* item_order's answer for every pair, read from the ranks. Nodes of separate trees order by their trees' root_order;
   a comparator that answered 1 both ways for them would leave qsort's result to the libc. */
static TH_NOINLINE int ranked_order(const void *pa, const void *pb) {
    const ranked_item *left = pa;
    const ranked_item *right = pb;
    TH_WORK_STEP();
    if (left->item.node == right->item.node) {
        return same_node_order(&left->item, &right->item);
    }
    if (left->tree_rank != right->tree_rank) {
        return left->tree_rank < right->tree_rank ? -1 : 1; /* GCOVR_EXCL_BR_LINE: libc-dependent qsort order */
    }
    return left->rank < right->rank ? -1 : 1;
}

typedef struct {
    struct th_node *node;
    Py_ssize_t parent;
    Py_ssize_t child;
    Py_ssize_t sibling;
    Py_ssize_t rank;
} order_vertex;

typedef struct {
    order_vertex *items;
    Py_ssize_t len;
    Py_ssize_t cap;
    addr_map index;
} order_skeleton;

typedef struct {
    Py_ssize_t position;
    Py_ssize_t vertex;
} order_child;

static int child_order(const void *pa, const void *pb) {
    const order_child *left = pa;
    const order_child *right = pb;
    return (left->position > right->position) - (left->position < right->position);
}

/* One copy of the map insert for the ranking path, which only unusual sets reach. Inlined at each site, its growth
   counts against the LTO unit-growth budget and pushes unrelated hot inlines (the selector matcher's) over it. */
static TH_NOINLINE int rank_map_insert(addr_map *map, struct th_node *node, Py_ssize_t value) {
    return addr_map_insert(map, node, value);
}

static Py_ssize_t skeleton_add(order_skeleton *skeleton, struct th_node *node) {
    if (skeleton->len == skeleton->cap) {
        size_t cap;
        size_t bytes;
        int grew =
            th_grow_cap((size_t)skeleton->len + 1, (size_t)skeleton->cap, 16, sizeof(order_vertex), &cap, &bytes);
        order_vertex *grown = grew ? PyMem_Realloc(skeleton->items, bytes) : NULL; /* GCOVR_EXCL_BR_LINE: overflow */
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        skeleton->items = grown;
        skeleton->cap = (Py_ssize_t)cap;
    }
    if (rank_map_insert(&skeleton->index, node, skeleton->len + 1) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
        return -1;                                                        /* GCOVR_EXCL_LINE */
    }
    skeleton->items[skeleton->len] = (order_vertex){node, -1, -1, -1, 0};
    return skeleton->len++;
}

/* The node's position among its siblings, or -1 on allocation failure. */
static Py_ssize_t sibling_position(xp_caches **caches, struct th_node *node) {
    Py_ssize_t position = known_position(caches, node);
    if (position == 0) {
        xp_caches *owner = caches_get(caches);
        if (owner == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t index = 0;
        for (struct th_node *child = node->parent->first_child; child != NULL; child = child->next_sibling) {
            TH_WORK_STEP();
            if (rank_map_insert(&owner->positions, child, ++index) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                                /* GCOVR_EXCL_LINE */
            }
        }
        position = addr_map_find(&owner->positions, node);
    }
    return position;
}

/* Put the children of every skeleton vertex that has several in sibling order. */
static int order_children(xp_caches **caches, order_skeleton *skeleton) {
    order_child *children = PyMem_Malloc((size_t)skeleton->len * sizeof(*children));
    if (children == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;          /* GCOVR_EXCL_LINE */
    }
    order_vertex *vertices = skeleton->items;
    for (Py_ssize_t vertex = 0; vertex < skeleton->len; vertex++) {
        if (vertices[vertex].child < 0 || vertices[vertices[vertex].child].sibling < 0) {
            continue;
        }
        Py_ssize_t count = 0;
        for (Py_ssize_t child = vertices[vertex].child; child >= 0; child = vertices[child].sibling) {
            Py_ssize_t position = sibling_position(caches, vertices[child].node);
            if (position < 0) {       /* GCOVR_EXCL_BR_LINE: allocation failure */
                PyMem_Free(children); /* GCOVR_EXCL_LINE */
                return -1;            /* GCOVR_EXCL_LINE */
            }
            children[count++] = (order_child){position, child};
        }
        qsort(children, (size_t)count, sizeof(*children), child_order);
        vertices[vertex].child = children[0].vertex;
        for (Py_ssize_t index = 0; index < count; index++) {
            vertices[children[index].vertex].sibling = index + 1 < count ? children[index + 1].vertex : -1;
        }
    }
    PyMem_Free(children);
    return 0;
}

/* Climb from every distinct node one level per round, joining a climb to the first vertex another has reached, until
   one climb is left or every climb stands on a parentless node. That visits only the nodes between the set and the
   point where its paths join, not whole root paths. Returns how many climbs are left, their tops in heads, or -1 on
   allocation failure. */
static Py_ssize_t climb(order_skeleton *skeleton, Py_ssize_t *heads, const ranked_item *items, Py_ssize_t len) {
    Py_ssize_t active = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (addr_map_find(&skeleton->index, items[index].item.node) == 0) {
            heads[active] = skeleton_add(skeleton, items[index].item.node);
            if (heads[active++] < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;             /* GCOVR_EXCL_LINE */
            }
        }
    }
    for (int climbing = 1; active > 1 && climbing;) {
        climbing = 0;
        Py_ssize_t kept = 0;
        for (Py_ssize_t index = 0; index < active; index++) {
            TH_WORK_STEP();
            Py_ssize_t below = heads[index];
            struct th_node *parent = skeleton->items[below].node->parent;
            if (parent == NULL) {
                heads[kept++] = below;
                continue;
            }
            climbing = 1;
            Py_ssize_t above = addr_map_find(&skeleton->index, parent) - 1;
            if (above < 0) {
                above = skeleton_add(skeleton, parent);
                if (above < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1;   /* GCOVR_EXCL_LINE */
                }
                heads[kept++] = above;
            }
            skeleton->items[below].parent = above;
            skeleton->items[below].sibling = skeleton->items[above].child;
            skeleton->items[above].child = below;
        }
        active = kept;
    }
    return active;
}

/* Number the skeleton under each top in preorder, the tops one after another in the order the climb reached them. */
static void number_skeleton(order_skeleton *skeleton, const Py_ssize_t *heads, Py_ssize_t active) {
    order_vertex *vertices = skeleton->items;
    Py_ssize_t rank = 0;
    for (Py_ssize_t index = 0; index < active; index++) {
        Py_ssize_t top = heads[index];
        Py_ssize_t vertex = top;
        for (;;) {
            TH_WORK_STEP();
            vertices[vertex].rank = rank++;
            if (vertices[vertex].child >= 0) {
                vertex = vertices[vertex].child;
                continue;
            }
            while (vertex != top && vertices[vertex].sibling < 0) {
                vertex = vertices[vertex].parent;
            }
            if (vertex == top) {
                break;
            }
            vertex = vertices[vertex].sibling;
        }
    }
}

/* The top among heads whose numbering holds rank: number_skeleton gives each top's subtree the ranks from the top's own
   on, the tops in heads order. */
static Py_ssize_t skeleton_top(const Py_ssize_t *heads, Py_ssize_t active, const order_vertex *vertices,
                               Py_ssize_t rank) {
    Py_ssize_t low = 0;
    Py_ssize_t high = active - 1;
    while (low < high) {
        Py_ssize_t middle = low + (high - low + 1) / 2;
        if (vertices[heads[middle]].rank <= rank) {
            low = middle;
        } else {
            high = middle - 1;
        }
    }
    return heads[low];
}

/* Number every node of the items' trees, so later sorts read ranks instead of climbing. A tree is numbered only once
   the evaluation's sorts have spent more than its size, checked each time that spending doubles: an evaluation that
   sorts a few sets near its context never pays for the whole document. */
static void rank_trees(xp_caches **caches, const ranked_item *items, Py_ssize_t len, Py_ssize_t spent) {
    xp_caches *owner = caches_get(caches);
    if (owner == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return;          /* GCOVR_EXCL_LINE */
    }
    owner->rank_spent += spent;
    if (owner->rank_spent < owner->rank_checked * 2) {
        return;
    }
    owner->rank_checked = owner->rank_spent;
    owner->rank_unlinks = th_tree_unlinks();
    owner->rank_frees = th_tree_frees();
    for (Py_ssize_t index = 0; index < len; index++) {
        struct th_node *node = items[index].item.node;
        if (addr_map_find(&owner->rank_roots, node) != 0) {
            continue;
        }
        struct th_node *root = node;
        while (root->parent != NULL) {
            root = root->parent;
        }
        Py_ssize_t size = 0;
        for (node = root; node != NULL && size <= owner->rank_spent; node = preorder_next(node, root)) {
            TH_WORK_STEP();
            size++;
        }
        charge_order((size_t)size * XP_NODE_EIGHTHS);
        if (node != NULL) {
            return;
        }
        charge_order((size_t)size * XP_OPERATION_EIGHTHS);
        xp_tree_orders *trees = tree_orders_get(owner);
        if (trees == NULL) {        /* GCOVR_EXCL_BR_LINE: allocation failure */
            xp_order_forget(owner); /* GCOVR_EXCL_LINE */
            return;                 /* GCOVR_EXCL_LINE */
        }
        struct th_node **roots = PyMem_Realloc(trees->ranked, (size_t)(trees->ranked_count + 1) * sizeof(*roots));
        if (roots == NULL) {        /* GCOVR_EXCL_BR_LINE: allocation failure */
            xp_order_forget(owner); /* GCOVR_EXCL_LINE */
            return;                 /* GCOVR_EXCL_LINE */
        }
        trees->ranked = roots;
        roots[trees->ranked_count] = root;
        Py_ssize_t root_index = ++trees->ranked_count;
        Py_ssize_t rank = 0;
        for (node = root; node != NULL; node = preorder_next(node, root)) {
            TH_WORK_STEP();
            if (rank_map_insert(&owner->ranks, node, ++rank) < 0 ||          /* GCOVR_EXCL_BR_LINE: alloc */
                rank_map_insert(&owner->rank_roots, node, root_index) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                xp_order_forget(owner);                                      /* GCOVR_EXCL_LINE */
                return;                                                      /* GCOVR_EXCL_LINE */
            }
        }
    }
}

/* The place of the separate tree under root among those the evaluation has sorted, numbered as sorts first meet them,
   so every sort puts one tree's nodes before another's the same way and a union of two sorted sets merges into one
   without repeats. Node addresses would order the trees differently from run to run. 0 on allocation failure. */
static Py_ssize_t root_order(xp_caches *caches, struct th_node *root) {
    xp_tree_orders *trees = tree_orders_get(caches);
    if (trees == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return 0;        /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t order = addr_map_find(&trees->orders, root);
    if (order == 0) {
        order = (Py_ssize_t)trees->orders.count + 1;
        if (rank_map_insert(&trees->orders, root, order) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return 0;                                           /* GCOVR_EXCL_LINE */
        }
    }
    return order;
}

/* Set each item's tree_rank to its tree's root_order, the roots met in the items' order; roots[index] is the root of
   items[index]. A set within one tree leaves the numbering alone, so which sets the ranks spare a walk never changes
   it. -1 on allocation failure. */
static int order_trees(xp_caches **caches, ranked_item *items, Py_ssize_t len, struct th_node *const *roots) {
    Py_ssize_t index = 1;
    while (index < len && roots[index] == roots[0]) {
        index++;
    }
    xp_caches *owner = index == len ? NULL : caches_get(caches);
    for (index = 0; index < len; index++) {
        items[index].tree_rank = owner == NULL ? 0 : root_order(owner, roots[index]);
        if (owner != NULL && items[index].tree_rank == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                      /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

/* Fill each item's rank from the ranks numbered so far, or answer 0 when one is missing or a ranked tree has since been
   put into another, whose ranks number its nodes on their own. -1 on allocation failure. */
static int read_ranks(xp_caches **caches, ranked_item *items, Py_ssize_t len, struct th_node **roots) {
    for (Py_ssize_t index = 0; index < len; index++) {
        struct th_node *node = items[index].item.node;
        items[index].rank = addr_map_find(&(*caches)->ranks, node);
        if (items[index].rank == 0) {
            return 0;
        }
        roots[index] = (*caches)->trees->ranked[addr_map_find(&(*caches)->rank_roots, node) - 1];
        if (roots[index]->parent != NULL) {
            return 0;
        }
    }
    return order_trees(caches, items, len, roots) < 0 ? -1 : 1; /* GCOVR_EXCL_BR_LINE: allocation failure */
}

/* Fill each item's rank. Costs the skeleton between the set and where its paths join, plus one walk of each
   sibling list the evaluation has not numbered yet, instead of a walk per compared pair. */
static int rank_items(xp_caches **caches, ranked_item *items, Py_ssize_t len) {
    if (*caches != NULL && ranks_stale(*caches)) {
        xp_order_forget(*caches);
    }
    struct th_node **roots = PyMem_Malloc((size_t)len * sizeof(*roots));
    if (roots == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    int rc = *caches != NULL && (*caches)->ranks.count != 0 ? read_ranks(caches, items, len, roots) : 0;
    if (rc != 0) {
        PyMem_Free(roots);
        return rc < 0 ? -1 : 0; /* GCOVR_EXCL_BR_LINE: allocation failure */
    }
    order_skeleton skeleton = {0};
    Py_ssize_t *heads = PyMem_Malloc((size_t)len * sizeof(*heads));
    Py_ssize_t active = heads == NULL ? -1 : climb(&skeleton, heads, items, len); /* GCOVR_EXCL_BR_LINE: alloc */
    rc = active < 0 ? -1 : order_children(caches, &skeleton);                     /* GCOVR_EXCL_BR_LINE: alloc */
    if (rc == 0) {                                                                /* GCOVR_EXCL_BR_LINE: alloc */
        number_skeleton(&skeleton, heads, active);
        for (Py_ssize_t index = 0; index < len; index++) {
            items[index].rank = skeleton.items[addr_map_find(&skeleton.index, items[index].item.node) - 1].rank;
            roots[index] = skeleton.items[skeleton_top(heads, active, skeleton.items, items[index].rank)].node;
        }
        rc = order_trees(caches, items, len, roots);
    }
    Py_ssize_t spent = skeleton.len;
    charge_order((size_t)spent * XP_OPERATION_EIGHTHS);
    PyMem_Free(roots);
    PyMem_Free(heads);
    PyMem_Free(skeleton.items);
    PyMem_Free(skeleton.index.entries);
    if (rc == 0 && len >= 64) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        rank_trees(caches, items, len, spent);
    }
    return rc;
}

/* The items of both sets, target's first, ranked together; NULL on allocation failure. */
static TH_NOINLINE ranked_item *rank_sets(xp_caches **caches, const xp_nodeset *target, const xp_nodeset *source) {
    Py_ssize_t len = target->len + source->len;
    ranked_item *ranked = PyMem_Malloc((size_t)len * sizeof(*ranked));
    if (ranked == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        ranked[index].item = index < target->len ? target->items[index] : source->items[index - target->len];
    }
    if (rank_items(caches, ranked, len) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyMem_Free(ranked);                    /* GCOVR_EXCL_LINE */
        return NULL;                           /* GCOVR_EXCL_LINE */
    }
    return ranked;
}

/* Put ns in document order from ranks when the bounded walks found it out of order or could not settle its order. */
static int sort_ranked(xp_caches **caches, xp_nodeset *ns, int unsorted) {
    const xp_nodeset none = {0};
    ranked_item *ranked = rank_sets(caches, ns, &none);
    if (ranked == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 1; !unsorted && index < ns->len; index++) {
        unsorted = ranked_order(&ranked[index - 1], &ranked[index]) > 0;
    }
    if (unsorted) {
        qsort(ranked, (size_t)ns->len, sizeof(*ranked), ranked_order);
        for (Py_ssize_t index = 0; index < ns->len; index++) {
            ns->items[index] = ranked[index].item;
        }
    }
    PyMem_Free(ranked);
    return 0;
}

static int sort_unique(xp_caches **caches, xp_nodeset *ns) {
    if (ns->len < 2) {
        return 0;
    }
    if (ns->snapshots) {
        size_t capacity = 8;
        while (capacity / 2 < (size_t)ns->len) {
            capacity *= 2;
        }
        xp_item *entries = PyMem_Calloc(capacity, sizeof(*entries));
        if (entries == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;         /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t write = 0;
        for (Py_ssize_t index = 0; index < ns->len; index++) {
            xp_item item = ns->items[index];
            size_t slot = xp_item_hash(item) & (capacity - 1);
            while (entries[slot].node != NULL && !xp_item_equal(entries[slot], item)) {
                slot = (slot + 1) & (capacity - 1);
            }
            if (entries[slot].node == NULL) {
                entries[slot] = item;
                ns->items[write++] = item;
            } else {
                item_release(item);
            }
        }
        PyMem_Free(entries);
        ns->len = write;
    }
    /* Forward axes already produce tree order; preserve it without sorting again. */
    Py_ssize_t budget = xp_order_budget(ns->len);
    Py_ssize_t initial_budget = budget;
    for (Py_ssize_t index = 1; index < ns->len; index++) {
        int order_found = item_order(caches, &ns->items[index - 1], &ns->items[index], &budget);
        if (order_found > 0) {
            if (sort_ranked(caches, ns, order_found != XP_ORDER_UNKNOWN) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                                      /* GCOVR_EXCL_LINE */
            }
            break;
        }
    }
    charge_order((size_t)(initial_budget - budget) * XP_NODE_EIGHTHS);
    if (initial_budget - budget > ns->len * 16 && (*caches == NULL || (*caches)->ranks.count == 0)) {
        if (sort_ranked(caches, ns, 0) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                        /* GCOVR_EXCL_LINE */
        }
    }
    if (ns->snapshots) {
        return 0;
    }
    Py_ssize_t write_pos = 1;
    for (Py_ssize_t read_pos = 1; read_pos < ns->len; read_pos++) {
        if (ns->items[read_pos].node != ns->items[write_pos - 1].node ||
            ns->items[read_pos].attr != ns->items[write_pos - 1].attr) {
            ns->items[write_pos++] = ns->items[read_pos];
        }
    }
    ns->len = write_pos;
    return 0;
}

int xp_sort_unique(xp_caches **caches, xp_nodeset *set) {
    return sort_unique(caches, set);
}

void xp_result_free(xp_result *result) {
    if (result->kind == XP_STRING) {
        PyMem_Free(result->string);
        result->string = NULL;
    } else if (result->kind == XP_NODESET) {
        xp_nodeset_free(&result->nodes);
    }
}

void result_bool(xp_result *result, int value) {
    memset(result, 0, sizeof(*result));
    result->kind = XP_BOOLEAN;
    result->boolean = value != 0;
}

void result_number(xp_result *result, double value) {
    memset(result, 0, sizeof(*result));
    result->kind = XP_NUMBER;
    result->number = value;
}

void result_string(xp_result *result, Py_UCS4 *owned, Py_ssize_t len) {
    memset(result, 0, sizeof(*result));
    result->kind = XP_STRING;
    result->string = owned;
    result->string_len = len;
}

Py_UCS4 *ucs4_dup(const Py_UCS4 *src, Py_ssize_t len) {
    Py_UCS4 *buf = PyMem_Malloc((size_t)len * sizeof(Py_UCS4));
    if (buf == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return NULL;   /* GCOVR_EXCL_LINE */
    }
    if (len) {
        memcpy(buf, src, (size_t)len * sizeof(Py_UCS4));
    }
    return buf;
}

Py_UCS4 *ucs4_from_ascii(const char *src, Py_ssize_t length, Py_ssize_t *len) {
    *len = length;
    Py_UCS4 *buffer = PyMem_Malloc((size_t)length * sizeof(Py_UCS4));
    if (buffer == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < length; index++) {
        buffer[index] = (Py_UCS4)(unsigned char)src[index];
    }
    return buffer;
}

/* A UTF-8 name as code points. Surrogatepass reads back a lone surrogate a name holds, which no strict decode accepts.
 */
Py_UCS4 *ucs4_from_utf8(const char *src, Py_ssize_t length, Py_ssize_t *len) {
    PyObject *text = PyUnicode_DecodeUTF8(src, length, "surrogatepass");
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: a name with a lone surrogate decodes, so only allocation can fail */
        return NULL;    /* GCOVR_EXCL_LINE */
    }
    *len = PyUnicode_GET_LENGTH(text);
    Py_UCS4 *buffer = PyUnicode_AsUCS4Copy(text); /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
    Py_DECREF(text);
    return buffer;
}

/* Building a string-value walks the node's subtree and copies its text, which can cost far more than the one
   operation the call that asked for it was charged, and a predicate that reads the position builds the same
   string-value again for every context: //p[../p[../p[string-length(/) = position()]]] on 1,200 <p> ran for 30 seconds
   before the limit stopped it. Building each string-value twice costs at most two walks of every subtree, no more than
   a query that reads the string-value of every element twice, so the first two builds of a subtree of
   XP_STRING_TRACKED_WALK nodes or more are free, and the second keeps the text while the evaluation keeps fewer than
   XP_STRING_KEPT_CHARS characters. Every other build costs an operation per node walked, and every build or copy of
   kept text one per XP_STRING_CHARS_PER_OPERATION characters, which take about as long to copy as one operation. The
   threshold, XP_STRING_TRACKED_WALK, sits in internal.h for str:concat's in-place reads. */
#define XP_STRING_CHARS_PER_OPERATION 1024
#define XP_STRING_KEPT_CHARS ((Py_ssize_t)1 << 22)

typedef struct {
    Py_ssize_t len;
    Py_UCS4 text[];
} xp_kept_string;

/* The string-value reads of one top-level evaluation. item_string's callers hold the tree rather than the evaluation
   context, so the evaluation entry points publish it through a per-thread pointer. built maps each tracked node whose
   string-value was built to XP_STRING_BUILT, or to its xp_kept_string. */
typedef struct {
    size_t *operations;
    size_t entered;     /* *operations as the evaluation began; a pattern walk keeps it from match to match */
    size_t chars;       /* copied characters short of a whole operation */
    size_t built_chars; /* characters functions built or regex calls read, short of a whole operation */
    int stale;          /* an extension function ran, which can edit the tree, so kept text no longer stands */
    Py_ssize_t kept;
    th_node_map built;
    const th_node *free_node; /* the element whose build was the last read and walked free of the budget, or NULL */
    size_t free_walked;       /* the nodes that build walked */
} xp_string_scope;

#define XP_STRING_BUILT 1

static _Thread_local xp_string_scope *string_scope;
static _Thread_local size_t *operation_sink;

size_t *xp_operation_sink(size_t *sink) {
    size_t *outer = operation_sink;
    operation_sink = sink;
    return outer;
}

static xp_string_scope *string_scope_enter(xp_string_scope *scope) {
    xp_string_scope *outer = string_scope;
    scope->entered = *scope->operations;
    string_scope = scope;
    return outer;
}

static void string_scope_leave(xp_string_scope *scope, xp_string_scope *outer) {
    for (size_t index = 0; index < scope->built.capacity; index++) {
        if (scope->built.entries[index].node != NULL && scope->built.entries[index].value != XP_STRING_BUILT) {
            // NOLINTNEXTLINE(performance-no-int-to-ptr): the node map holds words, and this one came from a pointer
            PyMem_Free((xp_kept_string *)(uintptr_t)scope->built.entries[index].value);
        }
    }
    PyMem_Free(scope->built.entries);
    string_scope = outer;
    if (operation_sink != NULL) {
        *operation_sink += *scope->operations - scope->entered;
    }
}

void xp_string_forget(void) {
    string_scope->stale = 1;
}

/* String-value builds and sorts cannot fail the evaluation, so their charge saturates at the limit and the next
   xp_charge raises. */
static void charge_scope(xp_string_scope *scope, size_t eighths) {
    size_t room = (size_t)XP_OPERATION_LIMIT * XP_OPERATION_EIGHTHS - *scope->operations;
    *scope->operations += eighths < room ? eighths : room;
}

static void charge_string(xp_string_scope *scope, size_t walked, Py_ssize_t len) {
    scope->chars += (size_t)len;
    size_t cost = walked * XP_NODE_EIGHTHS + scope->chars / XP_STRING_CHARS_PER_OPERATION * XP_OPERATION_EIGHTHS;
    scope->chars %= XP_STRING_CHARS_PER_OPERATION;
    charge_scope(scope, cost);
}

/* Characters a function builds, or a regex call reads, for one operation. Concatenating, translating, case mapping and
   regex scanning measured 1 to 4 ns a character, so eight of them land in the 8 to 44 ns of the other operations. */
#define XP_BUILT_CHARS_PER_OPERATION 8

int xp_charge_built(xp_ctx *ctx, Py_ssize_t chars) {
    string_scope->built_chars += (size_t)chars;
    size_t operations = string_scope->built_chars / XP_BUILT_CHARS_PER_OPERATION;
    string_scope->built_chars %= XP_BUILT_CHARS_PER_OPERATION;
    return xp_charge(ctx, operations);
}

/* The order walks and rankings of a sort, which run inside an evaluation. They cost an eighth per node a walk passes
   and a whole operation per node a ranking numbers, which inserts it into a table. Ranks a callback leaves stale are
   built again, so without the charge an extension call per context made each sort of a deep tree pay its whole
   budget of walks uncounted. */
static void charge_order(size_t eighths) {
    charge_scope(string_scope, eighths);
}

/* The climb of ns_scope, which item_string and the name functions reach as well as the namespace axis. Outside an
   evaluation, as when a result is marshaled, nothing is charged. */
static void charge_namespace_climb(size_t eighths) {
    if (string_scope != NULL) {
        charge_scope(string_scope, eighths);
    }
}

/* Keep the text of a string-value built the second time, unless the evaluation went stale or has no room for it. */
static int string_keep(xp_string_scope *scope, th_node_map_entry *entry, const Py_UCS4 *text, Py_ssize_t len) {
    if (scope->stale || len > XP_STRING_KEPT_CHARS - scope->kept) {
        return 0;
    }
    xp_kept_string *kept = PyMem_Malloc(sizeof(xp_kept_string) + (size_t)len * sizeof(Py_UCS4));
    if (kept == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure leaves the build charged */
        return 0;       /* GCOVR_EXCL_LINE */
    }
    kept->len = len;
    memcpy(kept->text, text, (size_t)len * sizeof(Py_UCS4));
    scope->kept += len;
    entry->value = (Py_ssize_t)(uintptr_t)kept;
    return 1;
}

static XP_STEP_INLINE Py_UCS4 *element_string(xp_string_scope *scope, struct th_tree *tree, struct th_node *node,
                                              Py_ssize_t *len) {
    scope->free_node = NULL;
    th_node_map_entry *entry = NULL;
    if (scope->built.capacity != 0) {
        entry = &scope->built.entries[th_node_map_slot(&scope->built, node)];
        if (entry->node == NULL) {
            entry = NULL;
        } else if (entry->value != XP_STRING_BUILT && !scope->stale) {
            // NOLINTNEXTLINE(performance-no-int-to-ptr): the node map holds words, and this one came from a pointer
            const xp_kept_string *kept = (const xp_kept_string *)(uintptr_t)entry->value;
            *len = kept->len;
            TH_WORK_STEPS_ADD(*len);
            charge_string(scope, 0, *len);
            return ucs4_dup(kept->text, *len);
        }
    }
    size_t walked;
    Py_UCS4 *text = th_node_text_walked(tree, node, len, &walked);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return NULL;    /* GCOVR_EXCL_LINE */
    }
    if (walked >= XP_STRING_TRACKED_WALK && entry == NULL) {
        /* Without the record the next build is free too, as every build was before the evaluation charged them. */
        (void)th_node_map_insert(&scope->built, node, XP_STRING_BUILT);
        scope->free_node = node;
        scope->free_walked = walked;
        walked = 0;
    } else if (walked >= XP_STRING_TRACKED_WALK && string_keep(scope, entry, text, *len)) {
        scope->free_node = node;
        scope->free_walked = walked;
        walked = 0;
    }
    charge_string(scope, walked, *len);
    return text;
}

Py_UCS4 *xp_text_string(struct th_tree *tree, struct th_node *node, Py_ssize_t *len) {
    Py_ssize_t total = 0;
    for (struct th_node *member = node; member != NULL && xp_is_text(member); member = member->next_sibling) {
        TH_WORK_STEP();
        total += member->text_len;
    }
    *len = total;
    Py_UCS4 *text = PyMem_Malloc((size_t)total * sizeof(Py_UCS4));
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return NULL;    /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t at = 0;
    for (struct th_node *member = node; member != NULL && xp_is_text(member); member = member->next_sibling) {
        if (member->text_len == 0) {
            continue;
        }
        const Py_UCS4 *part = th_node_realize_text(tree, member);
        if (part == NULL) {   /* GCOVR_EXCL_BR_LINE: lazy text OOM */
            PyMem_Free(text); /* GCOVR_EXCL_LINE */
            return NULL;      /* GCOVR_EXCL_LINE */
        }
        memcpy(text + at, part, (size_t)member->text_len * sizeof(Py_UCS4));
        at += member->text_len;
    }
    return text;
}

/* Kept out of item_string, so it still inlines element_string for the common element case. */
static TH_NOINLINE Py_UCS4 *text_run_string(xp_string_scope *scope, struct th_tree *tree, struct th_node *node,
                                            Py_ssize_t *len) {
    Py_UCS4 *text = xp_text_string(tree, node, len);
    if (scope != NULL) {
        charge_string(scope, 0, *len);
    }
    return text;
}

Py_UCS4 *item_string(struct th_tree *tree, xp_item item, Py_ssize_t *len) {
    if (xp_is_namespace(item.attr)) {
        const char *prefix;
        Py_ssize_t prefix_len;
        const char *uri = "";
        Py_ssize_t uri_len = 0;
        if (xp_namespace_parts(tree, item, &prefix, &prefix_len, &uri, &uri_len) < 0) { /* GCOVR_EXCL_BR_LINE */
            return NULL;                                                                /* GCOVR_EXCL_LINE */
        }
        return ucs4_from_utf8(uri, uri_len, len);
    }
    xp_string_scope *scope = string_scope;
    if (xp_is_attribute(item.attr)) {
        const th_node_attr *attr_record = xp_item_attribute(tree, item);
        *len = attr_record->value == NULL ? 0 : attr_record->value_len;
        TH_WORK_STEPS_ADD(*len);
        if (scope != NULL) {
            charge_string(scope, 0, *len);
        }
        return ucs4_dup(attr_record->value, *len);
    }
    if (item.node->type == TH_NODE_TEXT || item.node->type == TH_NODE_COMMENT || item.node->type == TH_NODE_CDATA) {
        if (item.node->type != TH_NODE_COMMENT && xp_text_is_run(item.node)) {
            return text_run_string(scope, tree, item.node, len);
        }
        if (scope != NULL) {
            charge_string(scope, 0, item.node->text_len);
        }
        return th_node_data(tree, item.node, len);
    }
    if (item.node->type == TH_NODE_PI) { /* the data after the target and the space that splits them */
        Py_ssize_t start = item.node->attr_count + 1;
        *len = item.node->text_len - start;
        if (scope != NULL) {
            charge_string(scope, 0, *len);
        }
        return ucs4_dup(item.node->text + start, *len);
    }
    return scope != NULL ? element_string(scope, tree, item.node, len) : th_node_text(tree, item.node, len);
}

/* Clinger's fast path: a digit run whose mantissa fits 2^53 with at most 22 digits after the point is
   mantissa / 10^fraction_digits, two exact doubles divided with a single rounding. */
#define XP_EXACT_MANTISSA (UINT64_C(1) << 53)
#define XP_EXACT_FRACTION_DIGITS 22
static const double XP_POWERS_OF_TEN[] = {1e0,  1e1,  1e2,  1e3,  1e4,  1e5,  1e6,  1e7,  1e8,  1e9,  1e10, 1e11,
                                          1e12, 1e13, 1e14, 1e15, 1e16, 1e17, 1e18, 1e19, 1e20, 1e21, 1e22};

/* A decimal run too long for the exact fast path, converted by CPython's correctly
   rounded strtod. The run is ASCII digits and at most one '.', which Python's float
   grammar accepts, so only an allocation failure can make the conversion fail. */
static double decimal_value_slow(const Py_UCS4 *digits, Py_ssize_t len) {
    char *ascii = PyMem_Malloc((size_t)len + 1);
    if (ascii == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return (double)NAN; /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        ascii[index] = (char)digits[index];
    }
    ascii[len] = '\0';
    double value = PyOS_string_to_double(ascii, NULL, NULL);
    PyMem_Free(ascii);
    if (value == -1.0 && PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: only an allocation failure */
        PyErr_Clear();                       /* GCOVR_EXCL_LINE */
        return (double)NAN;                  /* GCOVR_EXCL_LINE */
    }
    return value;
}

double xp_decimal_value(const Py_UCS4 *digits, Py_ssize_t len) {
    uint64_t mantissa = 0;
    Py_ssize_t fraction_digits = 0;
    int after_dot = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (digits[index] == '.') {
            after_dot = 1;
            continue;
        }
        mantissa = mantissa * 10 + (digits[index] - '0');
        fraction_digits += after_dot;
        if (mantissa > XP_EXACT_MANTISSA || fraction_digits > XP_EXACT_FRACTION_DIGITS) {
            return decimal_value_slow(digits, len);
        }
    }
    return (double)mantissa / XP_POWERS_OF_TEN[fraction_digits];
}

/* XPath number parse: optional leading/trailing whitespace around an optional sign,
   digits, and attr_record fractional part; anything else is NaN. */
double parse_number(const Py_UCS4 *text, Py_ssize_t len) {
    Py_ssize_t index = 0;
    while (index < len && xp_is_space(text[index])) {
        TH_WORK_STEP();
        index++;
    }
    Py_ssize_t end = len;
    while (end > index && xp_is_space(text[end - 1])) {
        TH_WORK_STEP();
        end--;
    }
    if (index == end) {
        return (double)NAN;
    }
    int sign = 1;
    if (text[index] == '-') {
        sign = -1;
        index++;
    }
    uint64_t mantissa = 0;
    Py_ssize_t fraction_digits = 0;
    int exact = 1;
    int seen_digit = 0;
    int after_dot = 0;
    for (Py_ssize_t cursor = index; cursor < end; cursor++) {
        TH_WORK_STEP();
        Py_UCS4 ch = text[cursor];
        if (ch == '.' && !after_dot) {
            after_dot = 1;
        } else if (ch >= '0' && ch <= '9') {
            seen_digit = 1;
            if (exact) {
                mantissa = mantissa * 10 + (ch - '0');
                fraction_digits += after_dot;
                exact = mantissa <= XP_EXACT_MANTISSA && fraction_digits <= XP_EXACT_FRACTION_DIGITS;
            }
        } else {
            return (double)NAN;
        }
    }
    if (!seen_digit) {
        return (double)NAN;
    }
    if (!exact) {
        return sign * decimal_value_slow(text + index, end - index);
    }
    return sign * (fraction_digits == 0 ? (double)mantissa : (double)mantissa / XP_POWERS_OF_TEN[fraction_digits]);
}

/* Render a finite non-integer (or a large integer past the %lld fast path) as the plain
   decimal XPath 1.0 §4.2 requires: the fewest significant digits that round-trip the
   double, never an exponent. PyOS_double_to_string with the 'r' code gives the shortest
   round-tripping digits (the same repr Python's float uses); this expands its mantissa
   and decimal exponent into positional notation. Returns the written length, or -1 with
   a Python exception set on allocation failure. */
static Py_ssize_t decimal_expand(double value, char *out) {
    char *repr = PyOS_double_to_string(value, 'r', 0, 0, NULL);
    if (repr == NULL) { /* GCOVR_EXCL_BR_LINE: the repr allocation cannot be forced to fail */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    char digits[32];
    Py_ssize_t written = 0;
    const char *cursor = repr;
    if (*cursor == '-') {
        out[written++] = '-';
        cursor++;
    }
    Py_ssize_t digit_count = 0;
    Py_ssize_t point = -1; /* index in digits of the decimal point, or the end when absent */
    for (; *cursor != '\0' && *cursor != 'e'; cursor++) { /* the 'r' code always spells the exponent lowercase */
        if (*cursor == '.') {
            point = digit_count;
        } else {
            digits[digit_count++] = *cursor;
        }
    }
    if (point < 0) {
        point = digit_count;
    }
    Py_ssize_t exponent = *cursor == '\0' ? 0 : (Py_ssize_t)strtol(cursor + 1, NULL, 10);
    PyMem_Free(repr);
    Py_ssize_t split = point + exponent; /* digits left of the point after applying the exponent */
    if (split <= 0) {
        out[written++] = '0';
        out[written++] = '.';
        for (Py_ssize_t index = 0; index < -split; index++) {
            out[written++] = '0';
        }
        for (Py_ssize_t index = 0; index < digit_count; index++) {
            out[written++] = digits[index];
        }
    } else if (split >= digit_count) {
        for (Py_ssize_t index = 0; index < digit_count; index++) {
            out[written++] = digits[index];
        }
        for (Py_ssize_t index = 0; index < split - digit_count; index++) {
            out[written++] = '0';
        }
    } else {
        for (Py_ssize_t index = 0; index < split; index++) {
            out[written++] = digits[index];
        }
        out[written++] = '.';
        for (Py_ssize_t index = split; index < digit_count; index++) {
            out[written++] = digits[index];
        }
    }
    return written;
}

static int format_number(double value, Py_UCS4 **out, Py_ssize_t *out_len) {
    char buf[512]; /* the widest finite double expands to ~325 decimal digits */
    Py_ssize_t len;
    if (isnan(value)) { /* GCOVR_EXCL_BR_LINE: dead type-dispatch arm of the isnan macro */
        len = snprintf(buf, sizeof(buf), "NaN");
    } else if (isinf(value)) { /* GCOVR_EXCL_BR_LINE: dead type-dispatch arm of the isinf macro */
        len = snprintf(buf, sizeof(buf), "%s", value < 0 ? "-Infinity" : "Infinity");
    } else if (fabs(value) < 1e15 && value == (double)(long long)value) {
        len = snprintf(buf, sizeof(buf), "%lld", (long long)value);
    } else {
        len = decimal_expand(value, buf);
        if (len < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1; /* GCOVR_EXCL_LINE */
        }
    }
    Py_UCS4 *buffer = PyMem_Malloc((size_t)len * sizeof(Py_UCS4));
    if (buffer == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        buffer[index] = (Py_UCS4)(unsigned char)buf[index];
    }
    *out = buffer;
    *out_len = len;
    return 0;
}

int to_boolean(struct th_tree *tree, const xp_result *value) {
    switch (value->kind) {
    case XP_BOOLEAN:
        return value->boolean;
    case XP_NUMBER:
        return value->number != 0 && !isnan(value->number);
    case XP_STRING:
        return value->string_len > 0;
    default: /* XP_NODESET */
        (void)tree;
        return value->nodes.len > 0;
    }
}

/* The string-value of value, freshly allocated; *len receives the length. */
Py_UCS4 *to_string(struct th_tree *tree, const xp_result *value, Py_ssize_t *len) {
    switch (value->kind) {
    case XP_STRING:
        *len = value->string_len;
        return ucs4_dup(value->string, value->string_len);
    case XP_BOOLEAN: {
        const char *literal = value->boolean ? "true" : "false";
        *len = (Py_ssize_t)strlen(literal);
        Py_UCS4 *buffer = PyMem_Malloc((size_t)*len * sizeof(Py_UCS4));
        if (buffer == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
            return NULL;      /* GCOVR_EXCL_LINE */
        }
        for (Py_ssize_t index = 0; index < *len; index++) {
            buffer[index] = (Py_UCS4)(unsigned char)literal[index];
        }
        return buffer;
    }
    case XP_NUMBER: {
        Py_UCS4 *buffer = NULL;
        if (format_number(value->number, &buffer, len) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return NULL;                                      /* GCOVR_EXCL_LINE */
        }
        return buffer;
    }
    default: /* XP_NODESET: string-value of the first node in document order */
        if (value->nodes.len == 0) {
            *len = 0;
            return ucs4_dup(NULL, 0);
        }
        return item_string(tree, value->nodes.items[0], len);
    }
}

double to_number(struct th_tree *tree, const xp_result *value) {
    if (value->kind == XP_NUMBER) {
        return value->number;
    }
    if (value->kind == XP_BOOLEAN) {
        return value->boolean ? 1.0 : 0.0;
    }
    Py_ssize_t len;
    Py_UCS4 *text = to_string(tree, value, &len);
    if (text == NULL) {     /* GCOVR_EXCL_BR_LINE: alloc */
        return (double)NAN; /* GCOVR_EXCL_LINE */
    }
    double number = parse_number(text, len);
    PyMem_Free(text);
    return number;
}

/* Whether the evaluation may keep what it computed and use it again: no Python code runs between its steps, and no
   extension function has run yet, which can edit the tree (a stale string scope, as for kept string-values). */
static int memo_allowed(const xp_program *prog, const xp_ctx *ctx) {
    /* GCOVR_EXCL_BR_START: only 3.11, PyPy and free-threaded builds run built-in functions in Python */
    return !prog->has_python_calls && ctx->live == NULL && ctx->name_test == NULL && !string_scope->stale;
    /* GCOVR_EXCL_BR_STOP */
}

/* Whether a keyed value points into the table's shared strings rather than owning its text. */
static int keyed_shares(const xp_result *value) {
    return value->kind == XP_STRING && value->string_len > 0;
}

static void kept_free(xp_caches *caches) {
    xp_kept *kept = caches->kept;
    if (kept == NULL) {
        return;
    }
    for (int32_t index = 0; index < kept->hoisted_count; index++) {
        if (kept->hoisted[index].kept) {
            xp_result_free(&kept->hoisted[index].value);
        }
    }
    PyMem_Free(kept->hoisted);
    for (size_t index = 0; index < kept->values.capacity; index++) {
        const xp_keyed_value *entry = &kept->values.entries[index];
        if (entry->node != NULL && !keyed_shares(&entry->value)) {
            xp_result_free(&kept->values.entries[index].value);
        }
    }
    PyMem_Free(kept->values.entries);
    for (size_t index = 0; index < kept->strings.capacity; index++) {
        PyMem_Free(kept->strings.entries[index]);
    }
    PyMem_Free(kept->strings.entries);
    PyMem_Free(kept->tables.entries);
    PyMem_Free(kept->tables.items.items);
    PyMem_Free(kept);
    caches->kept = NULL;
}

/* The evaluation's kept values, or NULL with MemoryError set. */
static xp_kept *kept_get(xp_ctx *ctx) {
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    if (caches->kept == NULL) {
        caches->kept = PyMem_Calloc(1, sizeof(xp_kept));
        if (caches->kept == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();       /* GCOVR_EXCL_LINE */
        }
    }
    return caches->kept;
}

/* Take bytes from the allowance of the step tables, hoisted values and keyed values, or answer 0 when it has no room
   left: the step or expression then runs again the next time it is asked for, and is charged again. */
static int table_reserve(xp_kept *kept, size_t bytes) {
    if (bytes > XP_MEMO_BYTE_LIMIT - kept->table_bytes) {
        return 0;
    }
    kept->table_bytes += bytes;
    return 1;
}

/* The bytes a kept value holds beyond its xp_result. */
static size_t result_bytes(const xp_result *value) {
    return value->kind == XP_NODESET  ? (size_t)value->nodes.len * sizeof(xp_item)
           : value->kind == XP_STRING ? (size_t)value->string_len * sizeof(Py_UCS4)
                                      : 0;
}

/* A copy of a kept value. Unlike copy_result it keeps a node-set as its evaluation produced it, without sorting it
   again. The evaluation keeps values only while no Python code runs, so no node-set holds an attribute snapshot. */
static int result_clone(const xp_result *src, xp_result *dst) {
    *dst = *src;
    if (src->kind == XP_STRING) {
        dst->string = ucs4_dup(src->string, src->string_len);
        return dst->string == NULL ? -1 : 0; /* GCOVR_EXCL_BR_LINE: allocation failure */
    }
    if (src->kind == XP_NODESET) {
        dst->nodes = (xp_nodeset){0};
        if (src->nodes.len > 0) {
            dst->nodes.items = PyMem_Malloc((size_t)src->nodes.len * sizeof(xp_item));
            if (dst->nodes.items == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                  /* GCOVR_EXCL_LINE */
            }
            memcpy(dst->nodes.items, src->nodes.items, (size_t)src->nodes.len * sizeof(xp_item));
            dst->nodes.len = dst->nodes.cap = src->nodes.len;
        }
    }
    return 0;
}

static int eval_expr_inner(const xp_program *prog, int32_t idx, xp_ctx *ctx, xp_result *out, int exists);

/* Evaluate a kept expression as written, past the check that sends it to eval_kept. */
static int eval_as_written(const xp_program *prog, int32_t idx, xp_ctx *ctx, xp_result *out, int exists) {
    int32_t outer = ctx->computing;
    ctx->computing = idx + 1;
    int rc = eval_expr_inner(prog, idx, ctx, out, exists);
    ctx->computing = outer;
    return rc;
}

/* Copying a kept node-set moves 16 bytes per node with one memcpy, so 4 nodes take about as long as one operation;
   charging a whole operation per node stopped comparisons with a hoisted node-set long before the walks the hoisting
   saved would have. */
#define XP_KEPT_NODES_PER_OPERATION 4

/* Hand out a kept value, charging an operation for it, one per XP_KEPT_NODES_PER_OPERATION nodes and one per
   XP_STRING_CHARS_PER_OPERATION characters it copies. */
static int kept_value(xp_ctx *ctx, const xp_result *value, xp_result *out) {
#ifdef XP_OPERATION_LIMIT
    size_t cost = 1 + (size_t)(value->kind == XP_NODESET ? value->nodes.len : 0) / XP_KEPT_NODES_PER_OPERATION +
                  (size_t)(value->kind == XP_STRING ? value->string_len : 0) / XP_STRING_CHARS_PER_OPERATION;
    if (xp_charge(ctx, cost) < 0) { /* GCOVR_EXCL_BR_LINE: 100m-step release limit */
        return -3;                  /* GCOVR_EXCL_LINE */
    }
#endif
    return result_clone(value, out);
}

/* An expression the parser hoisted (mark_revisiting_predicates): it reads no context, so the value the evaluation
   computed first stands for every context, as long as the root it read, if any, is the same. Whether a caller only
   tests the value (exists) is up to the expression's parent, so every evaluation of one expression asks the same.
   Taking the kept value costs an operation per node and per XP_STRING_CHARS_PER_OPERATION characters it copies. */
static TH_NOINLINE int eval_hoisted(const xp_program *prog, int32_t idx, xp_ctx *ctx, xp_result *out, int exists) {
    if (!memo_allowed(prog, ctx)) {
        return eval_as_written(prog, idx, ctx, out, exists);
    }
    xp_kept *kept = kept_get(ctx);
    if (kept == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    if (kept->hoisted == NULL) {
        kept->hoisted = PyMem_Calloc((size_t)prog->count, sizeof(xp_hoisted_value));
        if (kept->hoisted == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();        /* GCOVR_EXCL_LINE */
            return -1;               /* GCOVR_EXCL_LINE */
        }
        kept->hoisted_count = prog->count;
    }
    xp_hoisted_value *slot = &kept->hoisted[idx];
    struct th_node *root = prog->nodes[idx].reads & XR_ROOT ? tree_root(ctx) : NULL;
    if (slot->kept && slot->root == root) {
        return kept_value(ctx, &slot->value, out);
    }
    int rc = eval_as_written(prog, idx, ctx, out, exists);
    if (rc < 0) {
        return rc;
    }
    if (slot->kept) {
        kept->table_bytes -= result_bytes(&slot->value);
        xp_result_free(&slot->value);
        slot->kept = 0;
    }
    /* Each hoisted expression keeps one value while the allowance has room for its nodes or characters, and a string
       no longer than the string-values the evaluation keeps (XP_STRING_KEPT_CHARS); any other value is built again for
       every context, and charged again. */
    if ((out->kind != XP_STRING || out->string_len <= XP_STRING_KEPT_CHARS) && table_reserve(kept, result_bytes(out))) {
        if (result_clone(out, &slot->value) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            xp_result_free(out);                   /* GCOVR_EXCL_LINE */
            return -1;                             /* GCOVR_EXCL_LINE */
        }
        *slot = (xp_hoisted_value){1, root, slot->value};
    }
    return 0;
}

/* The slot holding key's value, or the empty slot where it goes. */
static size_t keyed_slot(const xp_keyed_values *values, const xp_keyed_value *key) {
    size_t slot =
        (node_address_hash(key->node) + (uint64_t)key->expr * UINT64_C(0x9E3779B97F4A7C15) + (uint64_t)key->attr +
         (uint64_t)key->position * UINT64_C(0xC2B2AE3D27D4EB4F) + (uint64_t)key->size * UINT64_C(0x165667B19E3779F9)) &
        (values->capacity - 1);
    for (const xp_keyed_value *entry = &values->entries[slot];
         entry->node != NULL &&
         (((uintptr_t)entry->node ^ (uintptr_t)key->node) | ((uintptr_t)entry->attr ^ (uintptr_t)key->attr) |
          ((uintptr_t)entry->position ^ (uintptr_t)key->position) | ((uintptr_t)entry->size ^ (uintptr_t)key->size) |
          (uintptr_t)(entry->expr ^ key->expr)) != 0;
         entry = &values->entries[slot]) {
        slot = (slot + 1) & (values->capacity - 1);
    }
    return slot;
}

/* The slot holding the shared copy of text, or the empty slot where it goes. */
static size_t shared_slot(const xp_shared_strings *strings, uint32_t hash, const Py_UCS4 *text, Py_ssize_t len) {
    size_t slot = hash & (strings->capacity - 1);
    /* GCOVR_EXCL_BR_START: two texts that differ only past an equal keyed hash cannot be built on purpose */
    for (const xp_shared_string *entry = strings->entries[slot];
         entry != NULL &&
         (entry->hash != hash || entry->len != len || memcmp(entry->text, text, (size_t)len * sizeof(Py_UCS4)) != 0);
         entry = strings->entries[slot]) {
        /* GCOVR_EXCL_BR_STOP */
        slot = (slot + 1) & (strings->capacity - 1);
    }
    return slot;
}

/* Point value at the table's copy of its text, adding one when the table holds none and the allowance has room for
   it and the slots it may need. Keyed expressions often take one value in many contexts, as string(..) does under
   every child of one element, and one copy per context filled the allowance with repeats. The text is the
   document's, so it hashes under th_name_hash, as the set:distinct table does. 1 when value now shares, 0 when the
   allowance has no room, -1 with MemoryError set. */
static int share_string(xp_kept *kept, xp_result *value) {
    xp_shared_strings *strings = &kept->strings;
    uint32_t hash = th_name_hash(value->string, value->string_len * (Py_ssize_t)sizeof(Py_UCS4));
    xp_shared_string *shared =
        strings->capacity == 0 ? NULL : strings->entries[shared_slot(strings, hash, value->string, value->string_len)];
    if (shared == NULL) {
        size_t slots = strings->capacity;
        while ((strings->count + 1) * 2 > slots) {
            slots = slots == 0 ? 16 : slots * 2;
        }
        size_t bytes = sizeof(xp_shared_string) + (size_t)value->string_len * sizeof(Py_UCS4);
        if (!table_reserve(kept, (slots - strings->capacity) * sizeof(xp_shared_string *) + bytes)) {
            return 0;
        }
        shared = PyMem_Malloc(bytes);
        xp_shared_string **wider =
            slots == strings->capacity ? strings->entries : PyMem_Calloc(slots, sizeof(xp_shared_string *));
        if (shared == NULL || wider == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(shared);                /* GCOVR_EXCL_LINE */
            if (wider != strings->entries) {   /* GCOVR_EXCL_LINE */
                PyMem_Free(wider);             /* GCOVR_EXCL_LINE */
            } /* GCOVR_EXCL_LINE */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        if (wider != strings->entries) {
            xp_shared_strings grown = {wider, slots, strings->count};
            for (size_t index = 0; index < strings->capacity; index++) {
                const xp_shared_string *entry = strings->entries[index];
                if (entry != NULL) {
                    wider[shared_slot(&grown, entry->hash, entry->text, entry->len)] = strings->entries[index];
                }
            }
            PyMem_Free(strings->entries);
            *strings = grown;
        }
        shared->hash = hash;
        shared->len = value->string_len;
        memcpy(shared->text, value->string, (size_t)value->string_len * sizeof(Py_UCS4));
        strings->entries[shared_slot(strings, hash, shared->text, shared->len)] = shared;
        strings->count++;
    }
    value->string = shared->text;
    return 1;
}

/* Keep value under key, its text shared with the other keyed values (share_string), unless the allowance has no room
   for it and the slots it may need. Returns 0, or -1 with MemoryError set. */
static int keyed_keep(xp_kept *kept, xp_keyed_value key, const xp_result *value) {
    xp_keyed_values *values = &kept->values;
    size_t slots = values->capacity;
    while ((values->count + 1) * 2 > slots) {
        slots = slots == 0 ? 64 : slots * 2;
    }
    size_t slot_bytes = (slots - values->capacity) * sizeof(xp_keyed_value);
    if (!table_reserve(kept, slot_bytes + (keyed_shares(value) ? 0 : result_bytes(value)))) {
        return 0;
    }
    if (keyed_shares(value)) {
        key.value = *value;
        int shared = share_string(kept, &key.value);
        if (shared <= 0) {
            kept->table_bytes -= slot_bytes;
            return shared;
        }
    } else if (result_clone(value, &key.value) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();                             /* GCOVR_EXCL_LINE */
        return -1;                                    /* GCOVR_EXCL_LINE */
    }
    if (slots != values->capacity) {
        xp_keyed_values wider = {PyMem_Calloc(slots, sizeof(xp_keyed_value)), slots, values->count};
        if (wider.entries == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();        /* GCOVR_EXCL_LINE */
            return -1;               /* GCOVR_EXCL_LINE */
        }
        for (size_t index = 0; index < values->capacity; index++) {
            if (values->entries[index].node != NULL) {
                wider.entries[keyed_slot(&wider, &values->entries[index])] = values->entries[index];
            }
        }
        PyMem_Free(values->entries);
        *values = wider;
    }
    values->entries[keyed_slot(values, &key)] = key;
    values->count++;
    return 0;
}

/* An expression the parser keyed (mark_revisiting_predicates): what it reads of the context is some of its node,
   position and size, so its value in one such context stands for every time the evaluation meets that context again,
   as the context-value tables of Gottlob, Koch and Pichler keep it. The key holds the node even when the expression
   reads only the root, which shares fewer values but needs no root lookup. */
static TH_NOINLINE int eval_keyed(const xp_program *prog, int32_t idx, xp_ctx *ctx, xp_result *out, int exists) {
    if (!memo_allowed(prog, ctx)) {
        return eval_as_written(prog, idx, ctx, out, exists);
    }
    xp_kept *kept = kept_get(ctx);
    if (kept == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    uint8_t reads = prog->nodes[idx].reads;
    xp_keyed_value key = {ctx->node, ctx->attr, reads & XR_POSITION ? ctx->pos : 0, reads & XR_SIZE ? ctx->size : 0,
                          idx,       {0}};
    if (kept->values.capacity > 0) {
        const xp_keyed_value *entry = &kept->values.entries[keyed_slot(&kept->values, &key)];
        if (entry->node != NULL) {
            return kept_value(ctx, &entry->value, out);
        }
    }
    int rc = eval_as_written(prog, idx, ctx, out, exists);
    /* a string longer than the string-values the evaluation keeps (XP_STRING_KEPT_CHARS) is built again, as for a
       hoisted value */
    if (rc < 0 || (out->kind == XP_STRING && out->string_len > XP_STRING_KEPT_CHARS)) {
        return rc;
    }
    rc = keyed_keep(kept, key, out);
    if (rc < 0) {            /* GCOVR_EXCL_BR_LINE: allocation failure */
        xp_result_free(out); /* GCOVR_EXCL_LINE */
    }
    return rc;
}

static int eval_kept(const xp_program *prog, int32_t idx, xp_ctx *ctx, xp_result *out, int exists) {
    return prog->nodes[idx].kept == XK_HOISTED ? eval_hoisted(prog, idx, ctx, out, exists)
                                               : eval_keyed(prog, idx, ctx, out, exists);
}

/* The slot holding what the step key selected from item, or the empty slot where it goes. One comparison of the three
   fields, so a probe tests each entry it passes once. */
static size_t table_slot(const xp_step_tables *tables, int32_t key, xp_item item) {
    size_t slot =
        (node_address_hash(item.node) + (uint64_t)key * UINT64_C(0x9E3779B97F4A7C15) + (uint64_t)item.attr + 1) &
        (tables->capacity - 1);
    for (const xp_step_entry *entry = &tables->entries[slot];
         entry->node != NULL && (((uintptr_t)entry->node ^ (uintptr_t)item.node) |
                                 ((uintptr_t)entry->attr ^ (uintptr_t)item.attr) | (uintptr_t)(entry->key ^ key)) != 0;
         entry = &tables->entries[slot]) {
        slot = (slot + 1) & (tables->capacity - 1);
    }
    return slot;
}

/* What a kept step selected from item, or NULL when the tables hold no answer. */
static const xp_step_entry *table_find(const xp_step_tables *tables, int32_t key, xp_item item) {
    if (tables->capacity == 0) {
        return NULL;
    }
    const xp_step_entry *entry = &tables->entries[table_slot(tables, key, item)];
    return entry->node == NULL ? NULL : entry;
}

/* Keep the nodes from before on, which a kept step selected from item, unless the allowance has no room for the space
   the tables would grow by. Returns 0, or -1 with MemoryError set. */
static int table_keep(xp_kept *kept, int32_t key, xp_item item, const xp_nodeset *selected, Py_ssize_t before) {
    xp_step_tables *tables = &kept->tables;
    Py_ssize_t len = selected->len - before;
    size_t slots;
    size_t room;
    size_t bytes;
    /* GCOVR_EXCL_BR_START: the allowance keeps both sizes far from overflow */
    if (!th_grow_cap((tables->count + 1) * 2, tables->capacity, 64, sizeof(xp_step_entry), &slots, &bytes) ||
        !th_grow_cap((size_t)(tables->items.len + len), (size_t)tables->items.cap, 64, sizeof(xp_item), &room,
                     &bytes)) {
        return 0; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    if (!table_reserve(kept, (slots - tables->capacity) * sizeof(xp_step_entry) +
                                 (room - (size_t)tables->items.cap) * sizeof(xp_item))) {
        return 0;
    }
    if (slots != tables->capacity) {
        xp_step_tables wider = {PyMem_Calloc(slots, sizeof(xp_step_entry)), slots, tables->count, tables->items};
        if (wider.entries == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();        /* GCOVR_EXCL_LINE */
            return -1;               /* GCOVR_EXCL_LINE */
        }
        for (size_t index = 0; index < tables->capacity; index++) {
            const xp_step_entry *entry = &tables->entries[index];
            if (entry->node != NULL) {
                wider.entries[table_slot(&wider, entry->key, (xp_item){(struct th_node *)entry->node, entry->attr})] =
                    *entry;
            }
        }
        PyMem_Free(tables->entries);
        *tables = wider;
    }
    if (room != (size_t)tables->items.cap) {
        xp_item *items = PyMem_Realloc(tables->items.items, room * sizeof(xp_item));
        if (items == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        tables->items.items = items;
        tables->items.cap = (Py_ssize_t)room;
    }
    if (len > 0) {
        memcpy(tables->items.items + tables->items.len, selected->items + before, (size_t)len * sizeof(xp_item));
    }
    tables->entries[table_slot(tables, key, item)] = (xp_step_entry){item.node, item.attr, key, tables->items.len, len};
    tables->items.len += len;
    tables->count++;
    return 0;
}

/* The slot of expr's verdict on item: the one stored, or an empty slot (node NULL) for the caller to fill. The table
   grows before it is half full, so the probe always meets one of the two. */
static xp_pred_verdict *predicate_verdict(xp_ctx *ctx, int32_t expr, xp_item item) {
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    if (caches->verdicts == NULL) {
        caches->verdicts = PyMem_Calloc(XP_PRED_VERDICTS, sizeof(xp_pred_verdict));
        if (caches->verdicts == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();           /* GCOVR_EXCL_LINE */
            return NULL;                /* GCOVR_EXCL_LINE */
        }
        caches->verdict_capacity = XP_PRED_VERDICTS;
    } else if (caches->verdict_count >= caches->verdict_capacity / 2) {
        if (caches->verdict_capacity > SIZE_MAX / 2 / sizeof(xp_pred_verdict)) { /* GCOVR_EXCL_BR_LINE: size limit */
            PyErr_NoMemory();                                                    /* GCOVR_EXCL_LINE */
            return NULL;                                                         /* GCOVR_EXCL_LINE */
        }
        size_t capacity = caches->verdict_capacity * 2;
        xp_pred_verdict *grown = PyMem_Calloc(capacity, sizeof(xp_pred_verdict));
        if (grown == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return NULL;      /* GCOVR_EXCL_LINE */
        }
        for (size_t index = 0; index < caches->verdict_capacity; index++) {
            xp_pred_verdict entry = caches->verdicts[index];
            if (entry.node == NULL) {
                continue;
            }
            size_t slot = (node_address_hash(entry.node) + (uint64_t)entry.expr * UINT64_C(0x9E3779B97F4A7C15) +
                           (uint64_t)entry.attr + 1) &
                          (capacity - 1);
            while (grown[slot].node != NULL) {
                slot = (slot + 1) & (capacity - 1);
            }
            grown[slot] = entry;
        }
        PyMem_Free(caches->verdicts);
        caches->verdicts = grown;
        caches->verdict_capacity = capacity;
    }
    size_t slot =
        (node_address_hash(item.node) + (uint64_t)expr * UINT64_C(0x9E3779B97F4A7C15) + (uint64_t)item.attr + 1) &
        (caches->verdict_capacity - 1);
    while (caches->verdicts[slot].node != NULL &&
           (caches->verdicts[slot].node != item.node || caches->verdicts[slot].expr != expr ||
            caches->verdicts[slot].attr != item.attr)) {
        slot = (slot + 1) & (caches->verdict_capacity - 1);
    }
    return &caches->verdicts[slot];
}

/* The context a predicate runs in for the member of set at index. */
static xp_ctx predicate_context(const xp_ctx *ctx, const xp_nodeset *set, Py_ssize_t index, int held) {
    return (xp_ctx){
        ctx->tree,
        set->items[index].node,
        set->items[index].attr,
        index + 1,
        set->len,
        ctx->feature,
        ctx->vars,
        ctx->namespaces,
        ctx->extension,
        ctx->extension_ctx,
        ctx->depth + held,
        ctx->caches,
        ctx->live,
        ctx->before_python,
        ctx->name_test,
        ctx->name_test_ctx,
        ctx->strict_no_ns,
        0,
        ctx->root,
        ctx->langs,
#ifdef XP_OPERATION_LIMIT
        ctx->operations,
#endif
        ctx->names,
    };
}

static int calls_nullary(const xn *expr, const char *name, Py_ssize_t length) {
    return expr->kind == XN_FUNC && expr->first < 0 && ucs4_eq_ascii(expr->str, expr->str_len, name, length);
}

#define XP_SELECTS_ONE 1
#define XP_SELECTS_ALL 2

/* Whether a hoisted predicate, or one that compares position() with a hoisted expression, selects from set without
   running for each member: the predicate computes the hoisted expression once, and a number selects the member at
   that position, while another type keeps every member or none. Returns XP_SELECTS_ONE with *position set,
   XP_SELECTS_ALL, 0 when the predicate runs for each member, or a negative error. Out of line, so apply_predicates
   stays small enough for LTO to inline eval_guarded into it. */
static TH_NOINLINE int hoisted_selection(const xp_program *prog, int32_t expr, xp_ctx *ctx, const xp_nodeset *set,
                                         int held, double *position) {
    const xn *predicate = &prog->nodes[expr];
    int32_t fixed = expr;
    if (predicate->kind == XN_EQ && prog->nodes[predicate->second].kept == XK_HOISTED &&
        calls_nullary(&prog->nodes[predicate->first], "position", 8)) {
        fixed = predicate->second;
    } else if (predicate->kind == XN_EQ && prog->nodes[predicate->first].kept == XK_HOISTED &&
               calls_nullary(&prog->nodes[predicate->second], "position", 8)) {
        fixed = predicate->first;
    } else if (predicate->kept != XK_HOISTED) {
        return 0;
    }
    /* the members of a set from several trees read different roots */
    if (set->len == 0 || ((prog->nodes[fixed].reads & XR_ROOT) && ctx->root->mixed)) {
        return 0;
    }
    /* eval_held at XP_HELD_DEPTH less checks and charges what eval_guarded would */
    xp_ctx pctx = predicate_context(ctx, set, 0, held - XP_HELD_DEPTH);
    xp_result value;
    int rc = eval_held(prog, fixed, &pctx, &value, fixed == expr);
    if (rc < 0) {
        return rc;
    }
    rc = XP_SELECTS_ONE;
    *position = value.number;
    if (value.kind != XP_NUMBER && fixed != expr) {
        rc = 0;
    } else if (value.kind != XP_NUMBER) {
        *position = 0;
        rc = to_boolean(ctx->tree, &value) ? XP_SELECTS_ALL : XP_SELECTS_ONE;
    }
    xp_result_free(&value);
    return rc;
}

/* Apply each predicate in the XN_PRED chain from pred_head up to stop (-1 for the whole chain) to set, in place, in
   proximity order. held is the depth the caller's frames weigh beneath the predicate on top of the level its own
   expression counts. */
static int apply_predicates(const xp_program *prog, int32_t pred_head, int32_t stop, xp_ctx *ctx, xp_nodeset *set,
                            int held) {
    for (int32_t pr = pred_head; pr != stop; pr = prog->nodes[pr].next) {
        int32_t expr = prog->nodes[pr].first;
        const xn *predicate = &prog->nodes[expr];
        double position = 0;
        int fixed = 0;
        if (predicate->kept == XK_HOISTED ||
            (predicate->kind == XN_EQ &&
             (prog->nodes[predicate->first].kept == XK_HOISTED || prog->nodes[predicate->second].kept == XK_HOISTED))) {
            fixed = hoisted_selection(prog, expr, ctx, set, held, &position);
            if (fixed < 0) {
                return fixed;
            }
            if (fixed == XP_SELECTS_ALL) {
                continue;
            }
        }
        static const Py_UCS4 last[] = {'l', 'a', 's', 't'};
        if (fixed == XP_SELECTS_ONE || predicate->kind == XN_NUM ||
            (predicate->kind == XN_FUNC && predicate->first < 0 && predicate->str_len == 4 &&
             memcmp(predicate->str, last, sizeof(last)) == 0)) {
            if (fixed != XP_SELECTS_ONE) {
                position = predicate->kind == XN_NUM ? predicate->num : (double)set->len;
            }
            Py_ssize_t selected = position >= 1 && position <= (double)set->len && floor(position) == position
                                      ? (Py_ssize_t)position - 1
                                      : -1;
            xp_item item = selected >= 0 ? set->items[selected] : (xp_item){NULL, -1};
            if (set->snapshots) {
                for (Py_ssize_t index = 0; index < set->len; index++) {
                    if (index != selected) {
                        item_release(set->items[index]);
                    }
                    set->items[index] = (xp_item){NULL, -1};
                }
            }
            set->len = selected >= 0;
            if (set->len) {
                set->items[0] = item;
            }
            continue;
        }
        Py_ssize_t size = set->len;
        Py_ssize_t write_pos = 0;
        int memo = prog->nodes[pr].revisits && !prog->nodes[pr].positional &&
                   !prog->has_python_calls && /* GCOVR_EXCL_BR_LINE: only 3.11, PyPy and free-threaded builds */
                   ctx->extension == NULL;
        for (Py_ssize_t index = 0; index < set->len; index++) {
            xp_pred_verdict *verdict = NULL;
            if (memo && ctx->before_python == NULL && ctx->name_test == NULL) { /* GCOVR_EXCL_BR_LINE: name tests */
                verdict = predicate_verdict(ctx, expr, set->items[index]);
                if (verdict == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1;         /* GCOVR_EXCL_LINE */
                }
            }
            int keep;
            if (verdict != NULL && verdict->node != NULL) {
                keep = verdict->keep;
            } else {
                xp_ctx pctx = {
                    ctx->tree,
                    set->items[index].node,
                    set->items[index].attr,
                    index + 1,
                    size,
                    ctx->feature,
                    ctx->vars,
                    ctx->namespaces,
                    ctx->extension,
                    ctx->extension_ctx,
                    ctx->depth + held,
                    ctx->caches,
                    ctx->live,
                    ctx->before_python,
                    ctx->name_test,
                    ctx->name_test_ctx,
                    ctx->strict_no_ns,
                    0,
                    ctx->root,
                    ctx->langs,
#ifdef XP_OPERATION_LIMIT
                    ctx->operations,
#endif
                    ctx->names,
                };
                /* the strings a predicate builds are freed with its value, so the next node starts from what the
                   evaluation had spent before this one */
                Py_ssize_t spent = growth_spent(ctx->caches);
                xp_result value;
                int rc = eval_condition(prog, expr, &pctx, &value);
                if (rc < 0) {
                    return rc;
                }
                keep = value.kind == XP_NUMBER ? (double)(index + 1) == value.number : to_boolean(ctx->tree, &value);
                xp_result_free(&value);
                growth_restore(ctx->caches, spent);
                if (verdict != NULL) {
                    verdict = predicate_verdict(ctx, expr, set->items[index]);
                    if (verdict == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                        return -1;         /* GCOVR_EXCL_LINE */
                    }
                    xp_caches *caches = *ctx->caches;
                    caches->verdict_count += verdict->node == NULL;
                    *verdict = (xp_pred_verdict){set->items[index].node, expr, set->items[index].attr, keep};
                }
            }
            if (keep) {
                set->items[write_pos] = set->items[index];
                if (set->snapshots && write_pos != index) {
                    set->items[index] = (xp_item){NULL, -1};
                }
                write_pos++;
            } else if (set->snapshots) {
                item_release(set->items[index]);
                set->items[index] = (xp_item){NULL, -1};
            }
        }
        set->len = write_pos;
    }
    return 0;
}

/* Resolve a name-test prefix to the element namespace it constrains. On success fills
   match->want_ns (the enum th_ns an element must carry) and match->ns_unmatchable (set
   when the bound URI names no namespace an HTML tree's elements live in, e.g. a custom
   or the XML URI). Returns 0, or -1 when the prefix has no binding. The XML prefix is
   implicitly bound even without a mapping, matching lxml. */
static int resolve_step_ns(xp_ctx *ctx, const Py_UCS4 *prefix, Py_ssize_t prefix_len, step_match *match) {
    const Py_UCS4 *uri = NULL;
    Py_ssize_t uri_len = 0;
    int found = 0;
    if (ctx->namespaces != NULL) {
        for (Py_ssize_t index = 0; index < ctx->namespaces->len; index++) {
            const xp_namespace *binding = &ctx->namespaces->items[index];
            if (binding->prefix_len == prefix_len &&
                memcmp(binding->prefix, prefix, (size_t)prefix_len * sizeof(Py_UCS4)) == 0) {
                uri = binding->uri;
                uri_len = binding->uri_len;
                found = 1;
                break;
            }
        }
    }
    if (!found) {
        if (ucs4_eq_ascii(prefix, prefix_len, XP_XML_NS_PREFIX, sizeof(XP_XML_NS_PREFIX) - 1)) {
            match->ns_unmatchable = 1; /* no element in an HTML tree is in the xml namespace */
            match->xml_ns = 1;
            match->uri = xp_xml_uri;
            match->uri_len = XP_XML_URI_LEN;
            return 0;
        }
        return -1;
    }
    match->uri = uri;
    match->uri_len = uri_len;
    if (ucs4_eq_ascii(uri, uri_len, XP_XML_NS_URI, sizeof(XP_XML_NS_URI) - 1)) {
        match->ns_unmatchable = 1;
        match->xml_ns = 1;
    } else if (ucs4_eq_ascii(uri, uri_len, XP_SVG_NS_URI, sizeof(XP_SVG_NS_URI) - 1)) {
        match->want_ns = TH_NS_SVG;
    } else if (ucs4_eq_ascii(uri, uri_len, XP_MATHML_NS_URI, sizeof(XP_MATHML_NS_URI) - 1)) {
        match->want_ns = TH_NS_MATHML;
    } else if (ucs4_eq_ascii(uri, uri_len, XP_XLINK_NS_URI, sizeof(XP_XLINK_NS_URI) - 1)) {
        match->ns_unmatchable = 1;
        match->xlink_ns = 1;
    } else if (uri_len == 0 || (!th_tree_is_xml(ctx->tree) &&
                                ucs4_eq_ascii(uri, uri_len, XP_XHTML_NS_URI, sizeof(XP_XHTML_NS_URI) - 1))) {
        /* HTML and DOM put an HTML document's HTML elements in the XHTML namespace */
        match->want_ns = TH_NS_HTML;
    } else {
        match->ns_unmatchable = 1;
    }
    return 0;
}

/* The atom of an attribute in the XML namespace, or with xlink set in XLink: both trees store an XML-namespace
   attribute under its xml:-prefixed name, and an XLink one under xlink:. An HTML parse puts in those namespaces only
   the names HTML's "adjust foreign attributes" lists, so any other name a tree holds with the prefix gives UINT32_MAX,
   save an xml: name of an XML tree. In an XML tree without declarations, which binds no prefix to XLink, only a foreign
   element an HTML parse made, moved there, carries one. Out of line, so the name buffer stays out of the frame each
   location path keeps on the stack while its predicates recurse. */
static TH_NOINLINE uint32_t resolve_adjusted_attr_atom(struct th_tree *tree, int xlink, const Py_UCS4 *local,
                                                       Py_ssize_t local_len) {
    const char *prefix = xlink ? "xlink:" : "xml:";
    Py_ssize_t prefix_len = (Py_ssize_t)strlen(prefix);
    Py_UCS4 qualified[128];
    if (local_len >= (Py_ssize_t)(sizeof(qualified) / sizeof(qualified[0])) - prefix_len) {
        return UINT32_MAX;
    }
    for (Py_ssize_t index = 0; index < prefix_len; index++) {
        qualified[index] = (Py_UCS4)prefix[index];
    }
    memcpy(qualified + prefix_len, local, (size_t)local_len * sizeof(Py_UCS4));
    uint32_t atom = resolve_attr_atom(tree, qualified, prefix_len + local_len);
    if (atom != UINT32_MAX && (xlink || !th_tree_is_xml(tree))) {
        Py_ssize_t name_len = 0;
        const char *name = th_attr_name(tree, atom, &name_len);
        atom = xp_adjusted_attr_uri(name, name_len) != NULL ? atom : UINT32_MAX;
    }
    return atom;
}

/* Resolve a step's name test once: the local part after any prefix, its interned atoms,
   and the namespace the prefix binds. Returns 0, or -3 (with *feature set) for an
   unbound prefix. */
static int resolve_step_match(const xp_program *prog, xp_ctx *ctx, const xn *step, step_match *match) {
    memset(match, 0, sizeof(*match));
    match->attr_atom = UINT32_MAX;
    match->local = step->str;
    match->local_len = step->str_len;
    match->qualified = step->str;
    match->qualified_len = step->str_len;
    match->name_test = ctx->name_test;
    match->name_test_ctx = ctx->name_test_ctx;
    match->strict_no_ns = ctx->strict_no_ns;
    match->test = step->test;
    if (step->test != NT_NAME && step->test != NT_NS_STAR) {
        if (step->axis == AX_ATTRIBUTE) {
            match->declarations = tree_declarations(ctx->tree);
        } else if (step->test == NT_TEXT || (step->axis != AX_SELF && step->test == NT_NODE)) {
            /* self::node(), the "." of a predicate, never meets a later run member: a context node is a run's first.
               Outside XSLT, whose own functions edit nothing, a function the engine does not implement runs Python,
               which can make a run while the walks this test serves still go on, so the tree being plain now does not
               settle it. Only 3.11, PyPy and free-threaded builds have built-ins that call Python. */
            int calls = prog->has_extensions || prog->has_python_calls; /* GCOVR_EXCL_BR_LINE: see above */
            if ((calls && ctx->before_python != NULL) || !th_tree_text_plain(ctx->tree)) {
                match->test = step->test == NT_TEXT ? NT_TEXT_RUNS : NT_NODE_RUNS;
            }
        }
        return 0;
    }
    if (step->prefix_len > 0) {
        match->has_ns = 1;
        match->local = step->str + step->prefix_len + 1;
        match->local_len = step->str_len - step->prefix_len - 1;
        if (ctx->name_test == NULL && resolve_step_ns(ctx, step->str, step->prefix_len, match) < 0) {
            *ctx->feature = "undefined namespace prefix";
            return -3;
        }
        if (ctx->name_test != NULL && ctx->name_test(ctx->name_test_ctx, NULL, -1, step->str, step->str_len) < 0) {
            return -1;
        }
    }
    if (ctx->name_test == NULL && th_tree_has_xml_ns(ctx->tree)) {
        match->ns_index = xp_ns_index_for(ctx->tree, step->axis == AX_ATTRIBUTE);
        if (match->ns_index == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                 /* GCOVR_EXCL_LINE */
        }
        match->want_local_id = ns_intern_ucs4(match->ns_index, match->local, match->local_len);
        if (match->want_local_id == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                   /* GCOVR_EXCL_LINE */
        }
        if (!match->has_ns) {
            match->want_ns_id = NS_NONE;
        } else if (match->uri_len == 0) {
            match->want_ns_id = NS_IMPOSSIBLE;
        } else {
            match->want_ns_id = ns_intern_ucs4(match->ns_index, match->uri, match->uri_len);
            if (match->want_ns_id == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                /* GCOVR_EXCL_LINE */
            }
        }
    }
    if (step->axis == AX_ATTRIBUTE && (match->xml_ns || match->xlink_ns)) {
        match->attr_atom = resolve_adjusted_attr_atom(ctx->tree, match->xlink_ns, match->local, match->local_len);
        match->foreign_only = match->xlink_ns || !th_tree_is_xml(ctx->tree);
    } else if (step->axis == AX_ATTRIBUTE) {
        /* a prefix that binds any other namespace names no attribute a tree carries */
        if (!match->has_ns) {
            match->attr_atom = resolve_attr_atom(ctx->tree, match->local, match->local_len);
        }
        if (step->test == NT_NS_STAR || ctx->name_test != NULL || names_xmlns(step)) {
            match->declarations = tree_declarations(ctx->tree);
        }
    } else {
        match->atom = resolve_tag_atom(match->local, match->local_len);
    }
    return 0;
}

static int build_step_match(const xp_program *prog, xp_ctx *ctx, const xn *step, step_match *match) {
    if (step->test != NT_NAME || ctx->name_test != NULL || (step->prefix_len == 0 && step->str_len < 64)) {
        return resolve_step_match(prog, ctx, step, match);
    }
    xp_name_memo *memo;
    if (ctx->names != NULL) {
        if (*ctx->names == NULL) {
            *ctx->names = PyMem_Calloc(1, sizeof(xp_name_memo));
            if (*ctx->names == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                PyErr_NoMemory();      /* GCOVR_EXCL_LINE */
                return -1;             /* GCOVR_EXCL_LINE */
            }
        }
        memo = *ctx->names;
    } else {
        xp_caches *caches = caches_get(ctx->caches);
        if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        memo = &caches->names;
    }
    xp_name_slot *slot = name_slot(memo, prog);
    if (slot == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    uint64_t unlinks = th_tree_unlinks();
    uint64_t attr_version = th_tree_attr_version(ctx->tree);
    if (slot->tree != ctx->tree || slot->unlinks != unlinks || slot->attr_version != attr_version) {
        memset(slot->known, 0, (size_t)prog->count);
        slot->tree = ctx->tree;
        slot->unlinks = unlinks;
        slot->attr_version = attr_version;
    }
    size_t index = (size_t)(step - prog->nodes);
    if (!slot->known[index]) {
        int rc = resolve_step_match(prog, ctx, step, &slot->matches[index]);
        if (rc < 0) {
            return rc;
        }
        slot->known[index] = 1;
    }
    *match = slot->matches[index];
    if (match->ns_index != NULL) {
        /* the memo outlives a rename and an insertion, neither of which it watches */
        ns_refresh(match->ns_index, ctx->tree, step->axis == AX_ATTRIBUTE);
    }
    return 0;
}

static int eval_path_step(const xp_program *prog, const xn *step, const step_match *match, xp_ctx *ctx,
                          xp_nodeset *current, xp_nodeset *following);
static int eval_path_step_inner(const xp_program *prog, const xn *step, const step_match *match, xp_ctx *ctx,
                                xp_nodeset *current, xp_nodeset *following, xp_nodeset *accepted, xp_seen *seen);
static int eval_steps(const xp_program *prog, int32_t first, int32_t until, xp_ctx *ctx, xp_nodeset *contexts,
                      xp_nodeset *current, xp_nodeset *following, int exists);

/* The nodes the path's steps before until select, all of them at -1. */
static int eval_path_inner(const xp_program *prog, int32_t path_idx, int32_t until, xp_ctx *ctx, xp_nodeset *out,
                           xp_nodeset *current, xp_nodeset *following, int exists) {
    const xn *root = &prog->nodes[path_idx];
    xp_item start;
    xp_nodeset initial;
    xp_nodeset *contexts = current;
    if (root->second >= 0) {
        xp_result base;
        int rc = eval_held(prog, root->second, ctx, &base, 0);
        if (rc < 0) {
            return rc;
        }
        if (base.kind != XP_NODESET) {
            xp_result_free(&base);
            *ctx->feature = "a path step on a non-node-set";
            return -4;
        }
        if (sort_unique(ctx->caches, &base.nodes) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            xp_result_free(&base);                       /* GCOVR_EXCL_LINE */
            return -1;                                   /* GCOVR_EXCL_LINE */
        }
        *current = base.nodes; /* take ownership */
    } else {
        start = (xp_item){root->absolute ? tree_root(ctx) : ctx->node, root->absolute ? -1 : ctx->attr};
        if (root->first == until) {
            if (ns_push(current, start.node, start.attr) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                return -1;                                      /* GCOVR_EXCL_LINE */
            }
        } else {
            initial = (xp_nodeset){.items = &start, .len = 1};
            contexts = &initial;
        }
    }
    int rc = eval_steps(prog, root->first, until, ctx, contexts, current, following, exists);
    if (rc < 0) {
        return rc;
    }
    *out = *current;
    return 0;
}

static int eval_steps(const xp_program *prog, int32_t first, int32_t until, xp_ctx *ctx, xp_nodeset *contexts,
                      xp_nodeset *current, xp_nodeset *following, int exists) {
    for (int32_t si = first; si != until; si = prog->nodes[si].next) {
        const xn *step = &prog->nodes[si];
        step_match match;
        int resolved = build_step_match(prog, ctx, step, &match);
        if (resolved < 0) {
            xp_nodeset_free(current);
            xp_nodeset_free(following);
            return resolved;
        }
        /* A path that is only asked whether it selects a node needs one node of its last step, unless a predicate
           could reject the node found. Self, parent and attribute take no walk that could be cut short; a namespace
           step stops after the first context that has one, where its elements' namespace nodes could number elements
           times prefixes. */
        match.first = exists && step->next < 0 && step->first < 0 && step->axis != AX_SELF && step->axis != AX_PARENT &&
                      step->axis != AX_ATTRIBUTE;
        if (following->snapshots) {
            for (Py_ssize_t index = 0; index < following->len; index++) {
                item_release(following->items[index]);
            }
            following->snapshots = 0;
        }
        following->len = 0;
        /* One axis walk from one node, with no predicate to run code between its nodes, cannot repeat a node, and
           apply_step hands a reverse axis back in document order for it. */
        int single_walk = contexts->len == 1 && contexts->items[0].attr == -1 && step->first < 0;
        match.document_order = single_walk;
        int stepped = eval_path_step(prog, step, &match, ctx, contexts, following);
        if (stepped < 0) {
            xp_nodeset_free(current);
            xp_nodeset_free(following);
            return stepped;
        }
        xp_nodeset swap = *current;
        *current = *following;
        *following = swap;
        contexts = current;
        if (!single_walk && sort_unique(ctx->caches, current) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            xp_nodeset_free(current);                                /* GCOVR_EXCL_LINE */
            xp_nodeset_free(following);                              /* GCOVR_EXCL_LINE */
            return -1;                                               /* GCOVR_EXCL_LINE */
        }
    }
    xp_nodeset_free(following);
    return 0;
}

/* Whether several contexts walk an axis whose walks can meet, which eval_path_step_inner then shares. */
static inline int walks_overlap(const xn *step, const xp_nodeset *current) {
    return current->len > 1 && step->axis != AX_CHILD && step->axis != AX_ATTRIBUTE && step->axis != AX_SELF &&
           step->axis != AX_PARENT && step->axis != AX_NAMESPACE;
}

/* What eval_kept_step answers when the evaluation may keep nothing now (memo_allowed). */
#define XP_STEP_NOT_KEPT 1

static int eval_kept_step(const xp_program *prog, const xn *step, const step_match *match, xp_ctx *ctx,
                          xp_nodeset *current, xp_nodeset *following, xp_seen *seen);

static int eval_path_step(const xp_program *prog, const xn *step, const step_match *match, xp_ctx *ctx,
                          xp_nodeset *current, xp_nodeset *following) {
    xp_seen seen = {0};
    /* A kept step runs its own loop, which leaves the plain walk's code as it was. A step that only asks whether a
       node exists (match->first) takes eval_first_step, and shared walks keep nothing. */
    int rc = step->revisits && !match->first && !walks_overlap(step, current)
                 ? eval_kept_step(prog, step, match, ctx, current, following, &seen)
                 : XP_STEP_NOT_KEPT;
    if (rc == XP_STEP_NOT_KEPT && ctx->live == NULL) {
        rc = eval_path_step_inner(prog, step, match, ctx, current, following, NULL, &seen);
    } else if (rc == XP_STEP_NOT_KEPT) {
        xp_nodeset accepted = {0};
        xp_live_frame frame = {.sets = {current}, .append = &accepted};
        xp_live_enter(ctx, &frame);
        rc = eval_path_step_inner(prog, step, match, ctx, current, following, &accepted, &seen);
        xp_live_leave(ctx, &frame);
    }
    PyMem_Free(seen.slots);
    return rc;
}

/* The predicates from first to the end of a step's chain, applied to the nodes [before, following->len) it just
   appended. */
static int filter_slice(const xp_program *prog, int32_t first, xp_ctx *ctx, xp_nodeset *following, Py_ssize_t before,
                        xp_nodeset *accepted) {
    xp_nodeset slice = {following->items == NULL ? NULL : following->items + before, following->len - before, 0,
                        following->snapshots, 0};
    int rc;
    if (accepted != NULL) {
        *accepted = *following;
        accepted->len = before;
        xp_live_frame frame = {.sets = {&slice}};
        xp_live_enter(ctx, &frame);
        rc = apply_predicates(prog, first, -1, ctx, &slice, XP_HELD_DEPTH + XP_PREDICATE_DEPTH);
        xp_live_leave(ctx, &frame);
    } else {
        rc = apply_predicates(prog, first, -1, ctx, &slice, XP_HELD_DEPTH + XP_PREDICATE_DEPTH);
    }
    if (rc < 0) {
        return rc;
    }
    following->len = before + slice.len;
    return 0;
}

/* A step with a positional predicate from several contexts. Along the axes other than child, attribute, self, parent
   and namespace, the contexts' axes are stretches of walks they share: suffixes of a sibling list or of the document,
   prefixes of a sibling list, nested subtrees, root paths, or the document before a context less its root path. A
   predicate reads a position as an offset into its context's stretch, so the step walks once, works out from each
   stretch's length which positions survive, and marks them, instead of walking and testing the stretch once per
   context, which is quadratic on a long list or a deep path. The offsets cover predicates that test the node before
   and after the ones that test the position, and position tests that offset_formula (parser.c) accepts. Any other
   chain is evaluated per context over its stretch, for at most XP_EACH_LIMIT nodes. */
#define XP_EACH_LIMIT 10000000
#define XP_VIEW_NONE (-1) /* the context reaches no node along the axis */
#define XP_VIEW_SELF (-2) /* the context reaches only itself: an attribute's descendant-or-self::node() */

typedef struct {
    Py_ssize_t lo;
    Py_ssize_t hi;
} xp_span;

/* Positions from 1, as sorted runs that neither overlap nor touch. */
typedef struct {
    xp_span *items;
    Py_ssize_t len;
    Py_ssize_t cap;
} xp_spans;

/* Append the run [lo, hi], which starts no earlier than the last one, merging the two when they meet. */
static int spans_add(xp_spans *spans, Py_ssize_t lo, Py_ssize_t hi) {
    if (lo > hi) {
        return 0;
    }
    if (spans->len > 0 && spans->items[spans->len - 1].hi >= lo - 1) {
        if (spans->items[spans->len - 1].hi < hi) {
            spans->items[spans->len - 1].hi = hi;
        }
        return 0;
    }
    if (spans->len == spans->cap) {
        Py_ssize_t cap = spans->cap == 0 ? 4 : spans->cap * 2;
        xp_span *grown = PyMem_Realloc(spans->items, (size_t)cap * sizeof(xp_span));
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        spans->items = grown;
        spans->cap = cap;
    }
    spans->items[spans->len++] = (xp_span){lo, hi};
    return 0;
}

static Py_ssize_t spans_count(const xp_spans *spans) {
    Py_ssize_t count = 0;
    for (Py_ssize_t index = 0; index < spans->len; index++) {
        count += spans->items[index].hi - spans->items[index].lo + 1;
    }
    return count;
}

/* out gets the positions in both left and right, or with both unset in either. */
static int spans_merge(const xp_spans *left, const xp_spans *right, int both, xp_spans *out) {
    Py_ssize_t li = 0;
    Py_ssize_t ri = 0;
    while (both ? li < left->len && ri < right->len : li < left->len || ri < right->len) {
        xp_span span;
        if (both) {
            xp_span one = left->items[li];
            xp_span other = right->items[ri];
            span = (xp_span){one.lo > other.lo ? one.lo : other.lo, one.hi < other.hi ? one.hi : other.hi};
            if (one.hi < other.hi) {
                li++;
            } else {
                ri++;
            }
        } else {
            int from_left = ri == right->len || (li < left->len && left->items[li].lo <= right->items[ri].lo);
            span = from_left ? left->items[li++] : right->items[ri++];
        }
        if (spans_add(out, span.lo, span.hi) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                              /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

static int spans_invert(const xp_spans *spans, Py_ssize_t size, xp_spans *out) {
    Py_ssize_t next = 1;
    for (Py_ssize_t index = 0; index < spans->len; index++) {
        if (spans_add(out, next, spans->items[index].lo - 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                              /* GCOVR_EXCL_LINE */
        }
        next = spans->items[index].hi + 1;
    }
    return spans_add(out, next, size);
}

/* out gets the members of outer at the positions inner counts among them. */
static int spans_within(const xp_spans *outer, const xp_spans *inner, xp_spans *out) {
    Py_ssize_t at = 0;
    Py_ssize_t before = 0; /* members of outer's runs ahead of at */
    for (Py_ssize_t index = 0; index < inner->len; index++) {
        Py_ssize_t lo = inner->items[index].lo;
        Py_ssize_t hi = inner->items[index].hi;
        while (lo <= hi) { /* inner counts no further than outer holds, so a run is left while lo is */
            xp_span span = outer->items[at];
            Py_ssize_t past = before + span.hi - span.lo + 1;
            if (lo <= past) {
                Py_ssize_t end = hi < past ? hi : past;
                Py_ssize_t shift = span.lo - before - 1;
                if (spans_add(out, lo + shift, end + shift) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1;                                     /* GCOVR_EXCL_LINE */
                }
                lo = end + 1;
            }
            if (lo > past) {
                before = past;
                at++;
            }
        }
    }
    return 0;
}

/* One operation between position() and the comparison it feeds. */
typedef struct {
    uint8_t kind;  /* XN_ADD, XN_SUB, XN_MUL, XN_DIV or XN_NEG */
    uint8_t right; /* position() is in the right operand */
    double operand;
} xp_hop;

/* The value the chain gives at position, computed as the evaluator does; hops[0] is the outermost operation. */
static double hops_apply(const xp_hop *hops, int count, Py_ssize_t position) {
    double value = (double)position;
    for (int index = count - 1; index >= 0; index--) {
        double operand = hops[index].operand;
        switch (hops[index].kind) {
        case XN_ADD:
            value = value + operand;
            break;
        case XN_SUB:
            value = hops[index].right ? operand - value : value - operand;
            break;
        case XN_MUL:
            value = value * operand;
            break;
        case XN_DIV:
            value = value / operand;
            break;
        default: /* XN_NEG */
            value = -value;
            break;
        }
    }
    return value;
}

static int number_passes(double value, int op, double bound) {
    switch (op) {
    case XN_LT:
        return value < bound;
    case XN_LE:
        return value <= bound;
    case XN_GT:
        return value > bound;
    default: /* XN_GE */
        return value >= bound;
    }
}

/* The first position in [1, size] from which the chain's value passes op against bound, or size + 1. */
static Py_ssize_t first_passing(const xp_hop *hops, int count, Py_ssize_t size, int op, double bound) {
    Py_ssize_t low = 1;
    Py_ssize_t high = size + 1;
    while (low < high) {
        TH_WORK_STEP();
        Py_ssize_t middle = low + (high - low) / 2;
        if (number_passes(hops_apply(hops, count, middle), op, bound)) {
            high = middle;
        } else {
            low = middle + 1;
        }
    }
    return low;
}

/* The positions whose chain value compares to bound under op. The value only rises or only falls with the position,
   so the positions below, equal to and above bound are three runs, which two searches find. */
static int compare_spans(const xp_hop *hops, int count, Py_ssize_t size, int op, double bound, xp_spans *out) {
    int nan_bound = isnan(bound);
    if (nan_bound) {
        return op == XN_NE ? spans_add(out, 1, size) : 0;
    }
    int rising = hops_apply(hops, count, 1) <= hops_apply(hops, count, size);
    Py_ssize_t below_end = first_passing(hops, count, size, rising ? XN_GE : XN_LT, bound);
    Py_ssize_t above_end = first_passing(hops, count, size, rising ? XN_GT : XN_LE, bound);
    Py_ssize_t equal_lo = rising ? below_end : above_end;
    Py_ssize_t equal_hi = (rising ? above_end : below_end) - 1;
    switch (op) {
    case XN_EQ:
        return spans_add(out, equal_lo, equal_hi);
    case XN_NE:
        if (spans_add(out, 1, equal_lo - 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                             /* GCOVR_EXCL_LINE */
        }
        return spans_add(out, equal_hi + 1, size);
    case XN_LT:
        return rising ? spans_add(out, 1, below_end - 1) : spans_add(out, below_end, size);
    case XN_LE:
        return rising ? spans_add(out, 1, above_end - 1) : spans_add(out, above_end, size);
    case XN_GT:
        return rising ? spans_add(out, above_end, size) : spans_add(out, 1, above_end - 1);
    default: /* XN_GE */
        return rising ? spans_add(out, below_end, size) : spans_add(out, 1, below_end - 1);
    }
}

/* A part of a position test that reads neither the node nor the position. An error answers 1 instead, which sends the
   step to the per-context evaluation: it raises the error only where evaluating every node would have. */
static int fixed_value(const xp_program *prog, int32_t index, xp_ctx *pctx, int condition, xp_result *value) {
    int rc = condition ? eval_condition(prog, index, pctx, value) : eval_expr(prog, index, pctx, value);
    if (rc < 0) {
        PyErr_Clear();
        return 1;
    }
    return 0;
}

/* Collect the operations of a position chain (position_chain in parser.c) from its top down to position(). A chain
   whose operand is not finite, or whose factor or divisor is zero, can turn back or yield NaN: that answers 1. */
static int collect_hops(const xp_program *prog, int32_t index, xp_ctx *pctx, xp_hop *hops, int *count) {
    *count = 0;
    for (const xn *node = &prog->nodes[index]; node->kind != XN_FUNC;) {
        if (node->kind == XN_NEG) {
            hops[(*count)++] = (xp_hop){XN_NEG, 0, 0.0};
            node = &prog->nodes[node->first];
            continue;
        }
        int right = !prog->nodes[node->first].positional;
        xp_result value;
        int rc = fixed_value(prog, right ? node->first : node->second, pctx, 0, &value);
        if (rc != 0) {
            return rc;
        }
        double operand = to_number(pctx->tree, &value);
        xp_result_free(&value);
        int finite = isfinite(operand);
        if (!finite || ((node->kind == XN_MUL || node->kind == XN_DIV) && operand == 0)) {
            return 1;
        }
        hops[(*count)++] = (xp_hop){(uint8_t)node->kind, (uint8_t)right, operand};
        node = &prog->nodes[right ? node->second : node->first];
    }
    return 0;
}

/* The positions among pctx->size nodes that a position test (offset_formula in parser.c) keeps: 0, 1 when it needs
   the per-context evaluation after all, or a negative error. top is set for the predicate's own expression, where a
   number selects the position equal to it. */
static int formula_spans(const xp_program *prog, int32_t index, xp_ctx *pctx, int top, xp_spans *out) {
    const xn *node = &prog->nodes[index];
    Py_ssize_t size = pctx->size;
    if (!node->positional) {
        xp_result value;
        int rc = fixed_value(prog, index, pctx, 1, &value);
        if (rc != 0) {
            return rc;
        }
        int numeric = top && value.kind == XP_NUMBER;
        double position = numeric ? value.number : 0;
        int keep = !numeric && to_boolean(pctx->tree, &value);
        xp_result_free(&value);
        if (numeric) {
            return position >= 1 && position <= (double)size && floor(position) == position
                       ? spans_add(out, (Py_ssize_t)position, (Py_ssize_t)position)
                       : 0;
        }
        return keep ? spans_add(out, 1, size) : 0;
    }
    if (node->kind == XN_AND || node->kind == XN_OR) {
        xp_spans left = {0};
        xp_spans right = {0};
        int rc = formula_spans(prog, node->first, pctx, 0, &left);
        if (rc == 0) {
            rc = formula_spans(prog, node->second, pctx, 0, &right);
        }
        if (rc == 0) {
            rc = spans_merge(&left, &right, node->kind == XN_AND, out);
        }
        PyMem_Free(left.items);
        PyMem_Free(right.items);
        return rc;
    }
    if (node->kind == XN_FUNC) {
        if (node->str[0] != 'n') { /* boolean() rather than not() */
            return formula_spans(prog, node->first, pctx, 0, out);
        }
        xp_spans inner = {0};
        int rc = formula_spans(prog, node->first, pctx, 0, &inner);
        if (rc == 0) {
            rc = spans_invert(&inner, size, out);
        }
        PyMem_Free(inner.items);
        return rc;
    }
    int left = prog->nodes[node->first].positional;
    xp_result value;
    int rc = fixed_value(prog, left ? node->second : node->first, pctx, 0, &value);
    if (rc != 0) {
        return rc;
    }
    /* a node-set compares member by member, and a boolean makes = and != compare truth values */
    int scalar = value.kind == XP_NUMBER || value.kind == XP_STRING ||
                 (value.kind == XP_BOOLEAN && node->kind != XN_EQ && node->kind != XN_NE);
    double bound = scalar ? to_number(pctx->tree, &value) : 0;
    xp_result_free(&value);
    if (!scalar) {
        return 1;
    }
    xp_hop hops[XP_OFFSET_DEPTH + 1];
    int count;
    rc = collect_hops(prog, left ? node->first : node->second, pctx, hops, &count);
    if (rc != 0) {
        return rc;
    }
    int op = node->kind;
    if (!left) { /* bound op chain is chain op' bound */
        op = op == XN_LT ? XN_GT : op == XN_LE ? XN_GE : op == XN_GT ? XN_LT : op == XN_GE ? XN_LE : op;
    }
    return compare_spans(hops, count, size, op, bound, out);
}

typedef struct {
    const xp_program *prog;
    const xn *step;
    const step_match *match;
    xp_ctx *ctx;
    xp_nodeset *following;
    xp_nodeset *accepted;
    xp_seen *seen;
    int32_t tests;    /* the first predicate that reads the position */
    int32_t trailing; /* the first predicate after those, or -1 */
    int each;         /* evaluate every predicate per context, over the context's stretch */
    size_t *spent;    /* nodes handed to this evaluation */
} xp_overlap;

static int overlap_charge(xp_overlap *state, Py_ssize_t nodes) {
    if ((size_t)nodes <= XP_EACH_LIMIT - *state->spent) {
        *state->spent += (size_t)nodes;
        return 0;
    }
    *state->ctx->feature = "a positional predicate from several context nodes reached more than 10,000,000 nodes";
    return -3;
}

/* The positions among size nodes that the step's position tests keep, as runs into out. node is any node of the
   stretch: the tests read neither it nor the position outside position(). */
static int view_positions(const xp_overlap *state, struct th_node *node, Py_ssize_t size, xp_spans *out) {
    xp_ctx pctx = *state->ctx;
    pctx.node = node;
    pctx.attr = -1;
    pctx.pos = 1;
    /* the parts of a test run below its operators; charging the deepest any can sit keeps an expression that would
       nest past the limit from evaluating here, and the per-context evaluation then raises as it should */
    pctx.depth += XP_HELD_DEPTH + XP_PREDICATE_DEPTH + 2 * XP_OFFSET_DEPTH;
    Py_ssize_t spent = growth_spent(pctx.caches);
    out->len = 0;
    int rc = spans_add(out, 1, size);
    for (int32_t pr = state->tests; rc == 0 && pr != state->trailing && out->len > 0;
         pr = state->prog->nodes[pr].next) {
        xp_spans kept = {0};
        xp_spans within = {0};
        pctx.size = spans_count(out);
        rc = formula_spans(state->prog, state->prog->nodes[pr].first, &pctx, 1, &kept);
        if (rc == 0) {
            rc = spans_within(out, &kept, &within);
        }
        PyMem_Free(kept.items);
        PyMem_Free(out->items);
        *out = within;
    }
    growth_restore(pctx.caches, spent);
    return rc;
}

/* The per-context evaluation of the stretch the context just appended at before: every predicate, as over
   apply_step's output, then only the nodes no earlier context kept. */
static int each_filter(xp_overlap *state, Py_ssize_t before) {
    xp_nodeset *following = state->following;
    int rc = overlap_charge(state, following->len - before);
#ifdef XP_OPERATION_LIMIT
    size_t selected = (size_t)(following->len - before);
    if (rc == 0 && xp_charge_nodes(state->ctx, 1 + selected) < 0) { /* GCOVR_EXCL_BR_LINE: limit */
        rc = -3;                                                    /* GCOVR_EXCL_LINE */
    }
#endif
    if (rc == 0) {
        rc = filter_slice(state->prog, state->step->first, state->ctx, following, before, state->accepted);
    }
    if (rc == 0 && drop_repeats(following, before, state->seen) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        /* GCOVR_EXCL_START: allocation-failure path */
        rc = -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_STOP */
    return rc;
}

/* Whether item passes the node test and, unless the evaluation is per context, the predicates ahead of the position
   tests: 1 or 0, or a negative error. */
static int judge_item(const xp_overlap *state, xp_item item) {
    TH_WORK_STEP();
    int matched = item.attr == -1 ? node_test_matches(item.node, state->step, state->match) : 1;
    if (matched <= 0 || state->each || state->tests == state->step->first) {
        return matched;
    }
    xp_nodeset one = {&item, 1, 1, 0, 0};
    int rc = apply_predicates(state->prog, state->step->first, state->tests, state->ctx, &one,
                              XP_HELD_DEPTH + XP_PREDICATE_DEPTH);
    return rc < 0 ? rc : (int)one.len;
}

/* Clear the flag in keep of each node of seq that the predicates ahead of the position tests reject. */
static int filter_flagged(const xp_overlap *state, xp_nodeset *seq, uint8_t *keep) {
    xp_nodeset tested = {0};
    int rc = 0;
    for (Py_ssize_t index = 0; rc == 0 && index < seq->len; index++) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        if (keep[index]) {
            rc = ns_append(&tested, seq->items[index].node, -1);
        }
    }
    if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        rc = apply_predicates(state->prog, state->step->first, state->tests, state->ctx, &tested,
                              XP_HELD_DEPTH + XP_PREDICATE_DEPTH);
    }
    Py_ssize_t passed = 0;
    for (Py_ssize_t index = 0; rc == 0 && index < seq->len; index++) {
        if (keep[index]) {
            keep[index] = passed < tested.len && tested.items[passed].node == seq->items[index].node;
            passed += keep[index];
        }
    }
    PyMem_Free(tested.items);
    return rc;
}

/* Entries of a stack, bottom first, with the runs of positions marked on them: a run [lo, hi] counts once in
   starts[lo] and in ends[hi], and the entry popped off the top hands what still covers the one beneath it on (acc). */
typedef struct {
    Py_ssize_t *items;
    Py_ssize_t *acc;
    Py_ssize_t *starts;
    Py_ssize_t *ends;
    Py_ssize_t len;
    Py_ssize_t cap;
} xp_marks;

static int marks_push(xp_marks *marks, Py_ssize_t value) {
    if (marks->len == marks->cap) {
        Py_ssize_t cap = marks->cap == 0 ? 16 : marks->cap * 2;
        Py_ssize_t **arrays[] = {&marks->items, &marks->acc, &marks->starts, &marks->ends};
        for (size_t index = 0; index < sizeof(arrays) / sizeof(arrays[0]); index++) {
            Py_ssize_t *grown = PyMem_Realloc(*arrays[index], (size_t)cap * sizeof(Py_ssize_t));
            if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;       /* GCOVR_EXCL_LINE */
            }
            *arrays[index] = grown;
        }
        marks->cap = cap;
    }
    marks->items[marks->len] = value;
    marks->acc[marks->len] = marks->starts[marks->len] = marks->ends[marks->len] = 0;
    marks->len++;
    return 0;
}

/* Pop the top entry, answering how many runs cover it. */
static Py_ssize_t marks_pop(xp_marks *marks) {
    Py_ssize_t top = --marks->len;
    Py_ssize_t cover = marks->acc[top] + marks->ends[top];
    if (top > 0) {
        marks->acc[top - 1] += cover - marks->starts[top];
    }
    return cover;
}

/* How many entries hold at most value; the entries ascend. */
static Py_ssize_t marks_upto(const xp_marks *marks, Py_ssize_t value) {
    Py_ssize_t low = 0;
    Py_ssize_t high = marks->len;
    while (low < high) {
        TH_WORK_STEP();
        Py_ssize_t middle = low + (high - low) / 2;
        if (marks->items[middle] <= value) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return low;
}

static void marks_free(xp_marks *marks) {
    PyMem_Free(marks->items);
    PyMem_Free(marks->acc);
    PyMem_Free(marks->starts);
    PyMem_Free(marks->ends);
}

/* Advance a preorder walk from node: into its first child, else to the next sibling of node or of its nearest
   ancestor that has one. climbed counts the nodes whose subtree ended on the way, node first. The walk ends (NULL) at
   the end of the tree, or once bound's subtree ends when bound is set. */
static struct th_node *preorder_advance(struct th_node *node, const struct th_node *bound, Py_ssize_t *climbed) {
    *climbed = 0;
    if (node->first_child != NULL) {
        return node->first_child;
    }
    for (;;) {
        (*climbed)++;
        if (node == bound) {
            return NULL;
        }
        if (node->next_sibling != NULL) {
            return node->next_sibling;
        }
        node = node->parent;
        if (node == NULL) {
            return NULL;
        }
    }
}

/* The stretches of a sibling, following or descendant step: context index's axis is seq[lo, hi), in document order;
   a preceding-sibling step reads it backward. */
typedef struct {
    xp_nodeset seq;
    Py_ssize_t *lo;
    Py_ssize_t *hi;
} xp_ranges;

#define XP_VIEW_LEAD (-3) /* sibling axes: the first context of its list, which walks it */
#define XP_VIEW_WAIT (-4) /* sibling axes: a later context of a list, which the first one's walk meets */

/* One walk of a sibling list from (or, backward, up to) its first context, which meets the list's other contexts in
   document order. */
static int sibling_ranges(xp_overlap *state, const xp_nodeset *contexts, xp_ranges *ranges) {
    int forward = state->step->axis == AX_FOLLOWING_SIBLING;
    Py_ssize_t count = contexts->len;
    xp_nodeset *seq = &ranges->seq;
    Py_ssize_t *next = PyMem_Malloc((size_t)count * sizeof(Py_ssize_t));
    addr_map tails = {0};
    int rc = next == NULL ? -1 : 0;                                 /* GCOVR_EXCL_BR_LINE: allocation failure */
    for (Py_ssize_t index = 0; rc == 0 && index < count; index++) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        xp_item item = contexts->items[index];
        struct th_node *parent = item.node->parent;
        next[index] = -1;
        /* an attribute, namespace or parentless node has no siblings */
        ranges->lo[index] = item.attr != -1 || parent == NULL ? XP_VIEW_NONE : XP_VIEW_LEAD;
        if (ranges->lo[index] == XP_VIEW_LEAD) {
            Py_ssize_t tail = addr_map_find(&tails, parent);
            if (tail != 0) {
                next[tail - 1] = index;
                ranges->lo[index] = XP_VIEW_WAIT;
            }
            rc = addr_map_set(&tails, parent, index + 1);
        }
    }
    for (Py_ssize_t index = 0; rc == 0 && index < count; index++) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        struct th_node *own = contexts->items[index].node;
        Py_ssize_t start = seq->len;
        Py_ssize_t member = next[index];
        if (ranges->lo[index] == XP_VIEW_LEAD) {
            if (forward) {
                ranges->lo[index] = start;
                for (struct th_node *node = own->next_sibling; rc == 0 && node != NULL; /* GCOVR_EXCL_BR_LINE */
                     node = node->next_sibling) {
                    rc = emit_if_match(seq, node, state->step, state->match);
                    if (member >= 0 && contexts->items[member].node == node) {
                        ranges->lo[member] = seq->len;
                        member = next[member];
                    }
                }
            } else {
                member = index;
                /* the walk meets every context of the list, so it ends at the last one */
                for (struct th_node *node = own->parent->first_child; rc == 0 && member >= 0; /* GCOVR_EXCL_BR_LINE */
                     node = node->next_sibling) {
                    if (contexts->items[member].node == node) {
                        ranges->lo[member] = start;
                        ranges->hi[member] = seq->len;
                        member = next[member];
                    }
                    if (member >= 0) {
                        rc = emit_if_match(seq, node, state->step, state->match);
                    }
                }
            }
            for (Py_ssize_t met = index; forward && met != member; met = next[met]) {
                ranges->hi[met] = seq->len;
            }
        }
    }
    PyMem_Free(next);
    PyMem_Free(tails.entries);
    return rc;
}

/* Preorder walks for following and descendant steps. A following walk starts at the first context left and runs to
   the end of its tree; each context's stretch starts where its subtree ends, or, for an attribute or namespace node,
   after its owner element. A descendant walk covers the subtree of the first context left, and each context inside
   it takes its own subtree. The contexts are sorted, so each tree takes one walk. */
static int tree_ranges(xp_overlap *state, const xp_nodeset *contexts, xp_ranges *ranges) {
    const xn *step = state->step;
    int following = step->axis == AX_FOLLOWING;
    int self = step->axis == AX_DESCENDANT_OR_SELF;
    Py_ssize_t only = self && step->test == NT_NODE ? XP_VIEW_SELF : XP_VIEW_NONE; /* an attribute's stretch */
    Py_ssize_t count = contexts->len;
    xp_nodeset *seq = &ranges->seq;
    xp_marks open = {0};
    int rc = 0;
    for (Py_ssize_t index = 0; rc == 0 && index < count;) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        if (!following && contexts->items[index].attr != -1) {
            ranges->lo[index++] = only;
            continue;
        }
        Py_ssize_t first = index;
        struct th_node *root = contexts->items[index].node;
        for (struct th_node *node = root; rc == 0 && node != NULL;) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            TH_WORK_STEP();
            int matched = node_test_matches(node, step, state->match);
            if (index < count && contexts->items[index].node == node && contexts->items[index].attr == -1) {
                ranges->lo[index] = seq->len + (!self && matched > 0);
                rc = marks_push(&open, index++);
            }
            if (matched < 0) { /* GCOVR_EXCL_BR_LINE: the name test resolved its prefix up front; allocation */
                rc = -1;       /* GCOVR_EXCL_LINE */
            } else if (matched > 0 && rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                rc = ns_append(seq, node, -1);
            }
            /* the node's attribute and namespace items */
            while (index < count && contexts->items[index].node == node) {
                ranges->lo[index++] = following ? seq->len : only;
            }
            Py_ssize_t climbed;
            struct th_node *advance = preorder_advance(node, following ? NULL : root, &climbed);
            for (; climbed > 0; climbed--, node = node->parent) {
                if (open.len > 0 && contexts->items[open.items[open.len - 1]].node == node) {
                    Py_ssize_t closed = open.items[--open.len];
                    *(following ? &ranges->lo[closed] : &ranges->hi[closed]) = seq->len;
                }
            }
            node = advance;
        }
        for (Py_ssize_t walked = first; following && walked < index; walked++) {
            ranges->hi[walked] = seq->len;
        }
    }
    marks_free(&open);
    return rc;
}

/* Turn the stretches into the step's result: per context, or by marking the positions each stretch keeps. */
static int range_views(xp_overlap *state, const xp_nodeset *contexts, xp_ranges *ranges, xp_nodeset *found) {
    int backward = state->step->axis == AX_PRECEDING_SIBLING;
    xp_nodeset *seq = &ranges->seq;
    Py_ssize_t count = contexts->len;
    int rc = 0;
    if (state->each) {
        xp_live_frame frame = {.sets = {seq}};
        xp_live_enter(state->ctx, &frame);
        for (Py_ssize_t index = 0; rc == 0 && index < count; index++) {
            Py_ssize_t lo = ranges->lo[index];
            Py_ssize_t before = state->following->len;
            if (lo == XP_VIEW_SELF) {
                rc = ns_push(state->following, contexts->items[index].node, contexts->items[index].attr);
            }
            for (Py_ssize_t at = lo; rc == 0 && at >= 0 && at < ranges->hi[index]; at++) { /* GCOVR_EXCL_BR_LINE */
                Py_ssize_t pick = backward ? ranges->hi[index] - 1 - (at - lo) : at;
                rc = ns_append(state->following, seq->items[pick].node, -1);
            }
            if (rc == 0 && lo != XP_VIEW_NONE) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                rc = each_filter(state, before);
            }
        }
        xp_live_leave(state->ctx, &frame);
        return rc;
    }
    Py_ssize_t *marks = PyMem_Calloc((size_t)seq->len + 1, sizeof(Py_ssize_t));
    rc = marks == NULL ? -1 : 0;                         /* GCOVR_EXCL_BR_LINE: allocation failure */
    if (rc == 0 && state->tests != state->step->first) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        /* the predicates ahead of the position tests run once on each node some stretch holds, and the stretches
           shrink to the nodes they keep */
        uint8_t *keep = PyMem_Malloc((size_t)seq->len + 1);
        rc = keep == NULL ? -1 : 0;                                     /* GCOVR_EXCL_BR_LINE: allocation failure */
        for (Py_ssize_t index = 0; rc == 0 && index < count; index++) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            if (ranges->lo[index] >= 0) {
                marks[ranges->lo[index]]++;
                marks[ranges->hi[index]]--;
            }
        }
        Py_ssize_t open = 0;
        for (Py_ssize_t at = 0; rc == 0 && at < seq->len; at++) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            open += marks[at];
            keep[at] = open > 0;
        }
        if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            rc = filter_flagged(state, seq, keep);
        }
        Py_ssize_t write = 0;
        for (Py_ssize_t at = 0; rc == 0 && at <= seq->len; at++) {
            marks[at] = write; /* now where the node at `at` moves to */
            if (at < seq->len && keep[at]) {
                seq->items[write++] = seq->items[at];
            }
        }
        for (Py_ssize_t index = 0; rc == 0 && index < count; index++) {
            if (ranges->lo[index] >= 0) {
                ranges->lo[index] = marks[ranges->lo[index]];
                ranges->hi[index] = marks[ranges->hi[index]];
            }
        }
        if (rc == 0) {
            memset(marks, 0, ((size_t)seq->len + 1) * sizeof(Py_ssize_t));
            seq->len = write;
        }
        PyMem_Free(keep);
    }
    xp_spans spans = {0};
    for (Py_ssize_t index = 0; rc == 0 && index < count; index++) {
        xp_item item = contexts->items[index];
        Py_ssize_t lo = ranges->lo[index];
        Py_ssize_t hi = ranges->hi[index];
        Py_ssize_t size = lo == XP_VIEW_SELF ? judge_item(state, item) : lo >= 0 ? hi - lo : 0;
        if (size < 0) {
            rc = (int)size;
        } else if (size > 0) {
            rc = view_positions(state, lo == XP_VIEW_SELF ? item.node : seq->items[lo].node, size, &spans);
        }
        for (Py_ssize_t run = 0; rc == 0 && size > 0 && run < spans.len; run++) {
            xp_span span = spans.items[run];
            if (lo == XP_VIEW_SELF) {
                rc = ns_push(found, item.node, item.attr);
            } else if (backward) {
                marks[hi - span.hi]++;
                marks[hi - span.lo + 1]--;
            } else {
                marks[lo + span.lo - 1]++;
                marks[lo + span.hi]--;
            }
        }
    }
    Py_ssize_t open = 0;
    for (Py_ssize_t at = 0; rc == 0 && at < seq->len; at++) {
        open += marks[at];
        if (open > 0) {
            rc = ns_append(found, seq->items[at].node, -1);
        }
    }
    PyMem_Free(spans.items);
    PyMem_Free(marks);
    return rc;
}

/* An ancestor step. The contexts come in document order, so the path from the root to each one shares its top with
   the path to the one before: a climb stops at the first node on that path, which then drops what lies below, and a
   node it drops is below no later context. Each path node is tested once, when it first falls in a stretch; the
   tested ones that pass (kept) carry the runs the position tests mark, until they leave the path. */
static int chain_views(xp_overlap *state, const xp_nodeset *contexts, xp_nodeset *found) {
    const xn *step = state->step;
    xp_nodeset path = {0};
    xp_nodeset climb = {0};
    addr_map where = {0}; /* node -> its index on path + 1, or 0 once off it */
    xp_marks kept = {0};  /* path indices */
    xp_spans spans = {0};
    Py_ssize_t judged = 0; /* path[0, judged) are tested */
    xp_nodeset held = {0};
    xp_live_frame frame = {.append = &held};
    int rc = 0;
    if (state->each) {
        xp_live_enter(state->ctx, &frame);
    }
    for (Py_ssize_t index = 0; rc == 0 && index < contexts->len; index++) {
        xp_item item = contexts->items[index];
        Py_ssize_t stay = 0;
        climb.len = 0;
        for (struct th_node *node = item.node; rc == 0 && node != NULL; /* GCOVR_EXCL_BR_LINE: allocation failure */
             node = node->parent) {
            TH_WORK_STEP();
            stay = addr_map_find(&where, node);
            if (stay > 0) {
                break;
            }
            rc = ns_append(&climb, node, -1);
        }
        while (rc == 0 && path.len > stay) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            path.len--;
            where.entries[addr_slot(&where, path.items[path.len].node)].value = 0;
            /* only the offsets mark runs, so a per-context evaluation pops none that cover */
            if (kept.len > 0 && kept.items[kept.len - 1] == path.len && marks_pop(&kept) > 0) {
                rc = ns_append(found, path.items[path.len].node, -1);
            }
        }
        judged = judged < path.len ? judged : path.len;
        for (Py_ssize_t up = climb.len - 1; rc == 0 && up >= 0; up--) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            rc = ns_append(&path, climb.items[up].node, -1);
            if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                rc = addr_map_set(&where, climb.items[up].node, path.len);
                if (rc == 0 && state->ctx->live != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    rc = ns_append(&held, climb.items[up].node, -1);
                }
            }
        }
        /* an ancestor step leaves the context node itself out of its stretch */
        Py_ssize_t limit = step->axis == AX_ANCESTOR && item.attr == -1 ? path.len - 1 : path.len;
        for (; rc == 0 && judged < limit; judged++) {
            rc = judge_item(state, path.items[judged]);
            if (rc > 0) {
                rc = marks_push(&kept, judged);
            }
        }
        /* an attribute or namespace node is its own nearest ancestor-or-self, ahead of its owner element */
        int own = step->axis == AX_ANCESTOR_OR_SELF && item.attr != -1 && step->test == NT_NODE;
        if (rc == 0 && state->each) {
            Py_ssize_t before = state->following->len;
            if (own) {
                rc = ns_push(state->following, item.node, item.attr);
            }
            for (Py_ssize_t at = kept.len - 1; rc == 0 && at >= 0; at--) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                rc = ns_append(state->following, path.items[kept.items[at]].node, -1);
            }
            if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                rc = each_filter(state, before);
            }
            continue;
        }
        if (rc == 0 && own) {
            own = judge_item(state, item);
            rc = own < 0 ? own : 0;
        }
        Py_ssize_t size = own + kept.len;
        if (rc == 0 && size > 0) {
            rc = view_positions(state, item.node, size, &spans);
        }
        for (Py_ssize_t run = 0; rc == 0 && size > 0 && run < spans.len; run++) {
            Py_ssize_t lo = spans.items[run].lo;
            Py_ssize_t hi = spans.items[run].hi;
            if (own && lo == 1) {
                rc = ns_push(found, item.node, item.attr);
                lo++;
            }
            if (lo <= hi) { /* proximity counts from the context up, the stack from the root down */
                kept.starts[kept.len - (hi - own)]++;
                kept.ends[kept.len - (lo - own)]++;
            }
        }
    }
    while (rc == 0 && kept.len > 0) {
        Py_ssize_t top = kept.items[kept.len - 1];
        if (marks_pop(&kept) > 0) {
            rc = ns_append(found, path.items[top].node, -1);
        }
    }
    if (state->each) {
        xp_live_leave(state->ctx, &frame);
    }
    PyMem_Free(spans.items);
    marks_free(&kept);
    PyMem_Free(where.entries);
    PyMem_Free(climb.items);
    PyMem_Free(held.items);
    PyMem_Free(path.items);
    return rc;
}

/* The smallest index d below at whose node is the k-th of the stretch, counting from the document's start: kept
   counts the nodes ahead of each index, less those on the context's own root path. */
static Py_ssize_t nth_preceding(const Py_ssize_t *ahead, const xp_marks *path, Py_ssize_t at, Py_ssize_t k) {
    Py_ssize_t low = 0;
    Py_ssize_t high = at - 1;
    while (low < high) {
        TH_WORK_STEP();
        Py_ssize_t middle = low + (high - low) / 2;
        if (ahead[middle + 1] - marks_upto(path, middle) >= k) {
            high = middle;
        } else {
            low = middle + 1;
        }
    }
    return low;
}

/* A preceding step. One preorder walk from the root to the last context records the nodes passing the node test
   (seq) and where each context comes; a node falls in some stretch exactly when a context comes after its subtree
   ended. A second walk then keeps the root path of each context: its stretch is everything before it that is kept,
   less the kept nodes on that path, so a run of positions is a range of seq less a range of the path. */
static int preceding_views(xp_overlap *state, const xp_nodeset *contexts, xp_nodeset *found) {
    const xn *step = state->step;
    Py_ssize_t count = contexts->len;
    uint64_t version = th_tree_edit_version(state->ctx->tree);
    Py_ssize_t *at = PyMem_Malloc((size_t)count * sizeof(Py_ssize_t)); /* each context's place in seq */
    xp_nodeset seq = {0};
    xp_marks ended = {0}; /* per seq index: how many contexts came before its subtree ended */
    xp_marks open = {0};  /* the open nodes of a walk: their seq index, or -1 */
    xp_marks path = {0};  /* the kept nodes on the current root path, by seq index */
    xp_spans spans = {0};
    uint8_t *keep = NULL;
    Py_ssize_t *ahead = NULL;
    Py_ssize_t *marks = NULL;
    xp_live_frame frame = {.sets = {&seq}};
    int rc = at == NULL ? -1 : 0;                           /* GCOVR_EXCL_BR_LINE: allocation failure */
    for (Py_ssize_t index = 0; rc == 0 && index < count;) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        Py_ssize_t first = index;
        struct th_node *root = contexts->items[index].node;
        while (root->parent != NULL) {
            TH_WORK_STEP();
            root = root->parent;
        }
        seq.len = ended.len = open.len = 0;
        for (struct th_node *node = root; rc == 0 && node != NULL;) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            while (index < count && contexts->items[index].node == node) {
                at[index++] = seq.len;
            }
            if (index == count) {
                break;
            }
            TH_WORK_STEP();
            int matched = node_test_matches(node, step, state->match);
            /* the name test resolved its prefix up front, so only allocation fails here */
            rc = matched < 0 ? -1 : marks_push(&open, matched > 0 ? seq.len : -1); /* GCOVR_EXCL_BR_LINE */
            if (rc == 0 && matched > 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                rc = ns_append(&seq, node, -1);
                if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    rc = marks_push(&ended, PY_SSIZE_T_MAX);
                }
            }
            Py_ssize_t climbed;
            struct th_node *advance = preorder_advance(node, NULL, &climbed);
            for (; rc == 0 && climbed > 0; climbed--) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                Py_ssize_t closed = open.items[--open.len];
                if (closed >= 0) {
                    ended.items[closed] = index - first;
                }
            }
            node = advance;
        }
        PyMem_Free(keep);
        PyMem_Free(ahead);
        PyMem_Free(marks);
        keep = PyMem_Malloc((size_t)seq.len + 1);
        ahead = PyMem_Malloc(((size_t)seq.len + 1) * sizeof(Py_ssize_t));
        marks = PyMem_Calloc((size_t)seq.len + 2, sizeof(Py_ssize_t));
        if (rc == 0 && (keep == NULL || ahead == NULL || marks == NULL)) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            /* GCOVR_EXCL_START: allocation-failure path */
            rc = -1; /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_STOP */
        for (Py_ssize_t d = 0; rc == 0 && d < seq.len; d++) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            keep[d] = ended.items[d] < index - first;
            ended.items[d] = 0; /* from here on: the runs that cover the node but not its context's stretch */
        }
        if (rc == 0 && !state->each && state->tests != step->first) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            rc = filter_flagged(state, &seq, keep);
        }
        for (Py_ssize_t d = 0; rc == 0 && d <= seq.len; d++) {
            ahead[d] = d == 0 ? 0 : ahead[d - 1] + keep[d - 1];
        }
        if (state->each) {
            xp_live_enter(state->ctx, &frame);
        }
        Py_ssize_t next = 0; /* the seq index the second walk reaches next */
        open.len = path.len = 0;
        /* the walk meets every context of the tree, so it ends at the last one */
        for (struct th_node *node = root; rc == 0;) {
            for (; rc == 0 && first < index && contexts->items[first].node == node; first++) {
                Py_ssize_t context = first;
                xp_item item = contexts->items[context];
                Py_ssize_t size = ahead[at[context]] - path.len;
                if (state->each) {
                    Py_ssize_t before = state->following->len;
                    Py_ssize_t skip = path.len - 1;
                    for (Py_ssize_t d = at[context] - 1; rc == 0 && d >= 0; d--) { /* GCOVR_EXCL_BR_LINE: allocation */
                        if (skip >= 0 && path.items[skip] == d) {
                            skip--;
                        } else if (keep[d]) {
                            rc = ns_append(state->following, seq.items[d].node, -1);
                        }
                    }
                    if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                        rc = each_filter(state, before);
                        if (rc == 0 && version != th_tree_edit_version(state->ctx->tree)) {
                            PyErr_SetString(PyExc_RuntimeError, "tree changed during XPath preceding walk");
                            rc = -1;
                        }
                    }
                    continue;
                }
                if (size > 0) {
                    rc = view_positions(state, item.node, size, &spans);
                }
                for (Py_ssize_t run = 0; rc == 0 && size > 0 && run < spans.len; run++) {
                    /* proximity counts back from the context, seq forward from the root */
                    Py_ssize_t lo = nth_preceding(ahead, &path, at[context], size - spans.items[run].hi + 1);
                    Py_ssize_t hi = nth_preceding(ahead, &path, at[context], size - spans.items[run].lo + 1);
                    marks[lo]++;
                    marks[hi + 1]--;
                    Py_ssize_t below = marks_upto(&path, lo - 1);
                    Py_ssize_t above = marks_upto(&path, hi) - 1;
                    if (below <= above) { /* the context's own ancestors in that range are not in its stretch */
                        path.starts[below]++;
                        path.ends[above]++;
                    }
                }
            }
            if (first == index || rc != 0) { /* a failed predicate ends the walk; the marks below would overwrite rc */
                break;
            }
            Py_ssize_t here = next < seq.len && seq.items[next].node == node ? next++ : -1;
            rc = marks_push(&open, here);
            if (rc == 0 && here >= 0 && keep[here]) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                rc = marks_push(&path, here);
            }
            Py_ssize_t climbed;
            struct th_node *advance = preorder_advance(node, NULL, &climbed);
            for (; rc == 0 && climbed > 0; climbed--) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                Py_ssize_t closed = open.items[--open.len];
                if (closed >= 0 && keep[closed]) {
                    ended.items[closed] = marks_pop(&path);
                }
            }
            node = advance;
        }
        if (state->each) {
            xp_live_leave(state->ctx, &frame);
        }
        Py_ssize_t cover = 0;
        for (Py_ssize_t d = 0; rc == 0 && !state->each && d < seq.len; d++) {
            cover += marks[d];
            if (keep[d] && cover - ended.items[d] > 0) {
                rc = ns_append(found, seq.items[d].node, -1);
            }
        }
    }
    PyMem_Free(keep);
    PyMem_Free(ahead);
    PyMem_Free(marks);
    PyMem_Free(spans.items);
    marks_free(&path);
    marks_free(&open);
    marks_free(&ended);
    PyMem_Free(seq.items);
    PyMem_Free(at);
    return rc;
}

static int overlap_views(xp_overlap *state, const xp_nodeset *contexts, xp_nodeset *found) {
    switch (state->step->axis) {
    case AX_ANCESTOR:
    case AX_ANCESTOR_OR_SELF:
        return chain_views(state, contexts, found);
    case AX_PRECEDING:
        return preceding_views(state, contexts, found);
    default: {
        xp_ranges ranges = {{0},
                            PyMem_Calloc((size_t)contexts->len, sizeof(Py_ssize_t)),
                            PyMem_Calloc((size_t)contexts->len, sizeof(Py_ssize_t))};
        int rc = ranges.lo == NULL || ranges.hi == NULL ? -1 : 0; /* GCOVR_EXCL_BR_LINE: allocation failure */
        if (rc == 0) {                                            /* GCOVR_EXCL_BR_LINE: allocation failure */
            rc = state->step->axis == AX_FOLLOWING_SIBLING || state->step->axis == AX_PRECEDING_SIBLING
                     ? sibling_ranges(state, contexts, &ranges)
                     : tree_ranges(state, contexts, &ranges);
        }
        if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            rc = range_views(state, contexts, &ranges, found);
        }
        PyMem_Free(ranges.seq.items);
        PyMem_Free(ranges.lo);
        PyMem_Free(ranges.hi);
        return rc;
    }
    }
}

static TH_NOINLINE int eval_positional_overlap(const xp_program *prog, const xn *step, const step_match *match,
                                               xp_ctx *ctx, xp_nodeset *current, xp_nodeset *following,
                                               xp_nodeset *accepted, xp_seen *seen) {
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    xp_overlap state = {.prog = prog,
                        .step = step,
                        .match = match,
                        .ctx = ctx,
                        .following = following,
                        .accepted = accepted,
                        .seen = seen,
                        .tests = step->first,
                        .trailing = -1,
                        .each = !step->offsets || (ctx->live != NULL && !step->scalar),
                        .spent = &caches->overlap_spent};
    while (!prog->nodes[state.tests].positional) {
        state.tests = prog->nodes[state.tests].next;
    }
    for (state.trailing = state.tests; state.trailing >= 0 && prog->nodes[state.trailing].positional;) {
        state.trailing = prog->nodes[state.trailing].next;
    }
    xp_nodeset found = {0};
    int rc = overlap_views(&state, current, &found);
    if (rc == 1) {
        xp_nodeset_free(&found);
        found = (xp_nodeset){0};
        state.each = 1;
        rc = overlap_views(&state, current, &found);
    }
    if (rc == 0 && !state.each) {
        xp_nodeset swap = *following;
        *following = found;
        found = swap;
        if (state.trailing >= 0) {
            rc = filter_slice(prog, state.trailing, ctx, following, 0, accepted);
        }
    }
    xp_nodeset_free(&found);
#ifdef XP_OPERATION_LIMIT
    if (rc == 0 && xp_charge_nodes(ctx, (size_t)(current->len + following->len)) < 0) { /* GCOVR_EXCL_BR_LINE */
        rc = -3;                                                                        /* GCOVR_EXCL_LINE */
    }
#endif
    return rc;
}

/* A step the parser marked as kept (step_kept in parser.c), from contexts whose walks do not overlap. What it selects
   from a node depends on that node alone: the position and size its predicates read are those of what the axis selects
   from there. Once the step has run from a node, the evaluation takes its answer from the tables. */
static TH_NOINLINE int eval_kept_step(const xp_program *prog, const xn *step, const step_match *match, xp_ctx *ctx,
                                      xp_nodeset *current, xp_nodeset *following, xp_seen *seen) {
    if (!memo_allowed(prog, ctx)) {
        return XP_STEP_NOT_KEPT;
    }
    xp_kept *kept = kept_get(ctx);
    if (kept == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    int32_t key = (int32_t)(step - prog->nodes) * 2 + match->document_order;
    for (Py_ssize_t index = 0; index < current->len; index++) {
        xp_item item = current->items[index];
        const xp_step_entry *entry = table_find(&kept->tables, key, item);
        if (entry == NULL) {
            Py_ssize_t before = following->len;
            xp_nodeset one = {current->items + index, 1, 0, current->snapshots, 0};
            int rc = eval_path_step_inner(prog, step, match, ctx, &one, following, NULL, seen);
            if (rc < 0) {
                return rc;
            }
            if (table_keep(kept, key, item, following, before) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                                            /* GCOVR_EXCL_LINE */
            }
            continue;
        }
        const xp_item *from = kept->tables.items.items + entry->start;
        for (Py_ssize_t at = 0; at < entry->len; at++) {
            if (ns_append(following, from[at].node, from[at].attr) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
                return -1;                                                /* GCOVR_EXCL_LINE */
            }
        }
#ifdef XP_OPERATION_LIMIT
        if (xp_charge_nodes(ctx, 1 + (size_t)entry->len) < 0) { /* GCOVR_EXCL_BR_LINE: limit */
            return -3;                                          /* GCOVR_EXCL_LINE */
        }
#endif
    }
    return 0;
}

static int eval_path_step_inner(const xp_program *prog, const xn *step, const step_match *match, xp_ctx *ctx,
                                xp_nodeset *current, xp_nodeset *following, xp_nodeset *accepted, xp_seen *seen) {
    /* Along the remaining axes several contexts reach the same nodes, and appending those once per context is
       quadratic in time and memory. The contexts share their walks: with no positional predicate each predicate then
       runs once per node, and a positional one reads offsets into the shared walks (eval_positional_overlap). */
    int overlap = walks_overlap(step, current);
    if (overlap && step->positional) {
        return eval_positional_overlap(prog, step, match, ctx, current, following, accepted, seen);
    }
    /* Mark covered contexts during the subtree walk: checking ancestry per context is quadratic on deep trees. */
    int skip_nested = overlap && (step->axis == AX_DESCENDANT || step->axis == AX_DESCENDANT_OR_SELF);
    Py_ssize_t covered = 0;
    if (match->first && !overlap && step->axis != AX_NAMESPACE) { /* nested contexts keep the walk that covers all */
        return eval_first_step(step, match, ctx, current, following);
    }
    if (overlap && (step->axis == AX_FOLLOWING || step->axis == AX_PRECEDING)) {
        if (apply_document_step(following, step, match, current, seen) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;                                                        /* GCOVR_EXCL_LINE */
        }
        if (step->first >= 0) {
            int rc = filter_slice(prog, step->first, ctx, following, 0, accepted);
            if (rc < 0) {
                return rc;
            }
        }
#ifdef XP_OPERATION_LIMIT
        if (xp_charge_nodes(ctx, (size_t)(current->len + following->len)) < 0) { /* GCOVR_EXCL_BR_LINE: limit */
            return -3;                                                           /* GCOVR_EXCL_LINE */
        }
#endif
        return 0;
    }
    for (Py_ssize_t index = 0; index < current->len; index++) {
        Py_ssize_t before = following->len;
        size_t tested = following->tested;
        xp_item item = current->items[index];
        int stepped;
        if (skip_nested && item.attr == -1) {
            if (index < covered) {
                continue;
            }
            covered = index + 1;
            stepped = apply_descendant_step(following, item.node, step, match, current, &covered);
        } else if (overlap && !skip_nested) {
            stepped = apply_linked_step(following, item, step, match, seen);
        } else {
            stepped = item.attr == -1 ? apply_step(following, item.node, step->axis, step, match, ctx)
                                      : apply_owned_step(following, item, step, match);
        }
        if (stepped < 0) { /* a namespace step past its limits, or allocation failure */
            return stepped;
        }
#ifdef XP_OPERATION_LIMIT
        size_t tests = following->tested - tested;
        if (xp_charge_nodes(ctx, 1 + (size_t)(following->len - before) + tests) < 0) { /* GCOVR_EXCL_BR_LINE: limit */
            return -3;                                                                 /* GCOVR_EXCL_LINE */
        }
#endif
        if (step->first >= 0) {
            int rc = filter_slice(prog, step->first, ctx, following, before, accepted);
            if (rc < 0) {
                return rc;
            }
        }
        if (match->first && following->len > 0) {
            break;
        }
    }
    return 0;
}

/* A predicate path with one step on an ancestor, sibling, preceding or following axis, and at most a rest of steps
   after it, answers from the walk memo: a predicate evaluated from each of many nodes would otherwise walk the same
   stretch again for each, which is quadratic when no node passes the test. The first XP_WALK_SCAN candidates are walked
   directly, so a predicate that finds its node near by builds no memo. Each answer is the one the plain walk gives,
   and the memo is used only when no Python code can run during the evaluation to move nodes. */
#define XP_WALK_SCAN 16

typedef struct {
    struct th_node **items;
    size_t len;
    size_t cap;
} walk_chain;

static int chain_push(walk_chain *chain, struct th_node *node) {
    if (chain->len == chain->cap) {
        size_t cap = chain->cap == 0 ? 64 : chain->cap * 2;
        struct th_node **items = PyMem_Realloc(chain->items, cap * sizeof(*items));
        if (items == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        chain->items = items;
        chain->cap = cap;
    }
    chain->items[chain->len++] = node;
    return 0;
}

static int walk_store(walk_map *walks, const walk_chain *chain, uint32_t tag, struct th_node *nearest) {
    for (size_t index = 0; index < chain->len; index++) {
        if (walk_put(walks, chain->items[index], tag, nearest, 0) < 0) {
            return -1;
        }
    }
    return 0;
}

typedef struct {
    const xp_program *prog;
    const xn *step;
    step_match match;
    xp_ctx *ctx;
    walk_map *walks;
    uint32_t base;   /* the step's index shifted past the walk kinds */
    int32_t rest;    /* the step after the walked one, or -1 */
    int predicated;  /* the predicates ahead of stop judge each node */
    int judges_rest; /* the rest of the path judges each node, unless stop takes the nearest node that passes the rest
                      */
    int32_t stop;    /* the first positional predicate, which selects one node of the passing ones, or -1 */
    int32_t tail;    /* the predicates after stop, which judge the node it selects, or -1 */
    enum xp_axis axis;
    int owned; /* the context is an attribute or namespace node, and the walk starts at its owner element */
} walk_plan;

static struct th_node *walk_next(struct th_node *node, enum xp_walk_kind kind) {
    switch (kind) {
    case XW_PARENT:
        return node->parent;
    case XW_PREV:
        return node->prev_sibling;
    case XW_NEXT:
        return node->next_sibling;
    case XW_DOC_PREV:
        return document_previous(node);
    default: /* XW_DOC_NEXT */
        return document_next(node);
    }
}

static int walk_search(const walk_plan *plan, struct th_node *node, struct th_node **nearest);

/* The nodes the rest of the path selects from item, into out, which is empty on entry. A rest step on an axis the walk
   memo answers puts only its nearest node there, which is all an existence test needs. An attribute's axes start at its
   owner element but reach other nodes than the element's do, so an attribute item takes eval_steps. */
static int walk_rest_item(const walk_plan *plan, xp_item item, xp_nodeset *out) {
    const xn *step = &plan->prog->nodes[plan->rest];
    if (item.attr == -1 && !step->positional &&
        (step->axis == AX_ANCESTOR || step->axis == AX_ANCESTOR_OR_SELF || step->axis == AX_PRECEDING ||
         step->axis == AX_FOLLOWING || step->axis == AX_PRECEDING_SIBLING || step->axis == AX_FOLLOWING_SIBLING)) {
        xp_ctx sub = *plan->ctx;
        sub.node = item.node;
        sub.attr = -1;
        sub.pos = 1;
        sub.size = 1;
        sub.depth += XP_PREDICATE_DEPTH;
        if (sub.depth >= XP_STACK_CHECK_DEPTH && xp_too_deep(sub.depth)) {
            *sub.feature = "an expression nested too deeply";
            return -5;
        }
        walk_plan rest = {.prog = plan->prog,
                          .step = step,
                          .ctx = &sub,
                          .walks = plan->walks,
                          .base = (uint32_t)plan->rest << 3,
                          .rest = step->next,
                          .predicated = step->first >= 0,
                          .judges_rest = step->next >= 0,
                          .stop = -1,
                          .tail = -1,
                          .axis = step->axis};
        int rc = build_step_match(plan->prog, &sub, step, &rest.match);
        if (rc < 0) {
            return rc;
        }
        struct th_node *nearest = NULL;
        rc = walk_search(&rest, item.node, &nearest);
        if (rc < 0 || nearest == NULL) {
            return rc;
        }
        if (rest.rest >= 0) {
            return walk_rest_item(&rest, (xp_item){nearest, -1}, out);
        }
        return ns_push(out, nearest, -1);
    }
    xp_ctx sub = *plan->ctx;
    sub.node = item.node;
    sub.attr = item.attr;
    sub.pos = 1;
    sub.size = 1;
    sub.depth += XP_PREDICATE_DEPTH;
    xp_nodeset initial = {.items = &item, .len = 1};
    xp_nodeset following = {0};
    return eval_steps(plan->prog, plan->rest, -1, &sub, &initial, out, &following, 1);
}

/* The nodes the rest of the path selects from node, into out, which is empty on entry. */
static int walk_rest_run(const walk_plan *plan, struct th_node *node, xp_nodeset *out) {
    return walk_rest_item(plan, (xp_item){node, -1}, out);
}

static int walk_rest_holds(const walk_plan *plan, struct th_node *node) {
    xp_nodeset found = {0};
    int rc = walk_rest_run(plan, node, &found);
    if (rc < 0) {
        return rc;
    }
    int holds = found.len > 0;
    xp_nodeset_free(&found);
    return holds;
}

/* Whether node passes the step's predicates, which read nothing but the node. */
static int walk_predicates_hold(const walk_plan *plan, struct th_node *node) {
    xp_item item = {node, -1};
    xp_nodeset one = {.items = &item, .len = 1};
    int rc = apply_predicates(plan->prog, plan->step->first, plan->stop, plan->ctx, &one,
                              XP_HELD_DEPTH + XP_PREDICATE_DEPTH);
    return rc < 0 ? rc : (int)one.len;
}

/* Whether the predicates after the selecting one hold for the node it selected. They judge that node alone, where
   position() is 1 and last() is 1, as they would for the step's own single selection. */
static int walk_tail_holds(const walk_plan *plan, xp_item item) {
    if (plan->tail < 0) {
        return 1;
    }
    xp_nodeset one = {.items = &item, .len = 1};
    int rc = apply_predicates(plan->prog, plan->tail, -1, plan->ctx, &one, XP_HELD_DEPTH + XP_PREDICATE_DEPTH);
    return rc < 0 ? rc : (int)one.len;
}

static int walk_good(const walk_plan *plan, struct th_node *node) {
    TH_WORK_STEP();
    int matched = node_test_matches(node, plan->step, &plan->match);
    if (matched <= 0 || (!plan->predicated && !plan->judges_rest)) {
        return matched;
    }
    walk_entry *known = walk_find(plan->walks, node, plan->base + XW_GOOD);
    if (known != NULL) {
        return (int)known->count;
    }
    int holds = plan->predicated ? walk_predicates_hold(plan, node) : 1;
    if (holds > 0 && plan->judges_rest) {
        holds = walk_rest_holds(plan, node);
    }
    if (holds < 0) {
        return holds;
    }
    if (walk_put(plan->walks, node, plan->base + XW_GOOD, NULL, holds) < 0) {
        return -1;
    }
    return holds;
}

/* The summary of the walk from node in kind's direction, strictly after node. The nodes the walk has not passed yet
   are collected first and then filled from the far end, so each node is passed once per evaluation. */
static int walk_fill(const walk_plan *plan, enum xp_walk_kind kind, struct th_node *node, struct th_node **nearest,
                     Py_ssize_t *count) {
    uint32_t tag = plan->base + kind;
    walk_entry *known = walk_find(plan->walks, node, tag);
    if (known != NULL) {
        *nearest = known->nearest;
        *count = known->count;
        return 0;
    }
    walk_chain chain = {NULL, 0, 0};
    struct th_node *beyond = node;
    int rc = 0;
    while (beyond != NULL && walk_find(plan->walks, beyond, tag) == NULL) {
        TH_WORK_STEP();
        rc = chain_push(&chain, beyond);
        if (rc < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            break;    /* GCOVR_EXCL_LINE */
        }
        beyond = walk_next(beyond, kind);
    }
    struct th_node *below_nearest = NULL;
    Py_ssize_t below_count = 0;
    if (rc == 0 && beyond != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        walk_entry *entry = walk_find(plan->walks, beyond, tag);
        below_nearest = entry->nearest;
        below_count = entry->count;
    }
    for (size_t index = chain.len; rc == 0 && index-- > 0;) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        struct th_node *next = index + 1 < chain.len ? chain.items[index + 1] : beyond;
        int good = next != NULL ? walk_good(plan, next) : 0;
        if (good < 0) {
            rc = good;
            break;
        }
        struct th_node *value = good ? next : below_nearest;
        Py_ssize_t total = good + below_count;
        if (walk_put(plan->walks, chain.items[index], tag, value, total) < 0) {
            rc = -1;
            break;
        }
        below_nearest = value;
        below_count = total;
    }
    PyMem_Free(chain.items);
    if (rc == 0) {
        *nearest = below_nearest;
        *count = below_count;
    }
    return rc;
}

/* The node after the whole subtree of node, or NULL when none follows it. */
static int walk_after(const walk_plan *plan, struct th_node *node, struct th_node **after) {
    uint32_t tag = plan->base + XW_AFTER;
    walk_chain chain = {NULL, 0, 0};
    struct th_node *answer = NULL;
    struct th_node *cur = node;
    int rc = 0;
    for (;;) {
        walk_entry *known = walk_find(plan->walks, cur, tag);
        if (known != NULL) {
            answer = known->nearest;
            break;
        }
        rc = chain_push(&chain, cur);
        if (rc < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            break;    /* GCOVR_EXCL_LINE */
        }
        if (cur->next_sibling != NULL) {
            answer = cur->next_sibling;
            break;
        }
        if (cur->parent == NULL) {
            break;
        }
        cur = cur->parent;
    }
    if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        rc = walk_store(plan->walks, &chain, tag, answer);
    }
    PyMem_Free(chain.items);
    *after = answer;
    return rc;
}

/* The nearest good preceding node of node that is not an ancestor of it. The nearest good node before node is either
   such a node or an ancestor; an ancestor then is the nearest good ancestor, and nothing good lies between it and node,
   so the answer for node is the answer for that ancestor. Both walks are filled from node before this runs, and a
   filled walk has filled every node before it, so the lookups below find their entries. */
static int walk_preceding(const walk_plan *plan, struct th_node *node, struct th_node **nearest) {
    uint32_t tag = plan->base + XW_PRECEDING;
    walk_chain chain = {NULL, 0, 0};
    struct th_node *answer = NULL;
    struct th_node *cur = node;
    int rc = 0;
    for (;;) {
        walk_entry *known = walk_find(plan->walks, cur, tag);
        if (known != NULL) {
            answer = known->nearest;
            break;
        }
        rc = chain_push(&chain, cur);
        if (rc < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            break;    /* GCOVR_EXCL_LINE */
        }
        struct th_node *before = walk_find(plan->walks, cur, plan->base + XW_DOC_PREV)->nearest;
        struct th_node *ancestor = walk_find(plan->walks, cur, plan->base + XW_PARENT)->nearest;
        if (before == NULL || before != ancestor) {
            answer = before;
            break;
        }
        cur = before;
    }
    if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        rc = walk_store(plan->walks, &chain, tag, answer);
    }
    PyMem_Free(chain.items);
    *nearest = answer;
    return rc;
}

/* The nearest good node on the axis from node, in the order the axis lists its nodes, and how many there are. */
static int walk_axis(const walk_plan *plan, struct th_node *node, struct th_node **nearest, Py_ssize_t *count) {
    switch (plan->axis) {
    case AX_ANCESTOR:
        return walk_fill(plan, XW_PARENT, node, nearest, count);
    case AX_ANCESTOR_OR_SELF: {
        int good = walk_good(plan, node);
        if (good < 0) {
            return good;
        }
        struct th_node *up = NULL;
        Py_ssize_t up_count = 0;
        int rc = walk_fill(plan, XW_PARENT, node, &up, &up_count);
        if (rc < 0) {
            return rc;
        }
        *nearest = good ? node : up;
        *count = good + up_count;
        return 0;
    }
    case AX_PRECEDING_SIBLING:
        return walk_fill(plan, XW_PREV, node, nearest, count);
    case AX_FOLLOWING_SIBLING:
        return walk_fill(plan, XW_NEXT, node, nearest, count);
    case AX_PRECEDING: {
        struct th_node *before = NULL;
        struct th_node *ancestor = NULL;
        Py_ssize_t before_count = 0;
        Py_ssize_t ancestor_count = 0;
        int rc = walk_fill(plan, XW_DOC_PREV, node, &before, &before_count);
        if (rc == 0) {
            rc = walk_fill(plan, XW_PARENT, node, &ancestor, &ancestor_count);
        }
        if (rc == 0) {
            rc = walk_preceding(plan, node, nearest);
        }
        if (rc == 0) {
            *count = before_count - ancestor_count;
        }
        return rc;
    }
    default: { /* AX_FOLLOWING */
        struct th_node *after = plan->owned ? node->first_child : NULL;
        int rc = after != NULL ? 0 : walk_after(plan, node, &after);
        if (rc < 0 || after == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            *nearest = NULL;
            *count = 0;
            return rc;
        }
        int good = walk_good(plan, after);
        if (good < 0) {
            return good;
        }
        struct th_node *later = NULL;
        Py_ssize_t later_count = 0;
        rc = walk_fill(plan, XW_DOC_NEXT, after, &later, &later_count);
        if (rc < 0) {
            return rc;
        }
        *nearest = good ? after : later;
        *count = good + later_count;
        return 0;
    }
    }
}

#define XP_POSITION_LAST (-1)
#define XP_POSITION_ANY (-2) /* the existence of any node the axis selects, with no position */

/* The plain walk to the target-th good candidate (XP_POSITION_LAST: the last one), in the order apply_first_step visits
   them, spending one of *budget per candidate. Returns 0 with nearest set (NULL when no candidate is the target) when
   the walk settles, 1 when the budget runs out first, or a negative error. */
static int walk_scan(const walk_plan *plan, struct th_node *node, struct th_node **nearest, Py_ssize_t target,
                     Py_ssize_t *budget) {
    enum xp_walk_kind kind = XW_PARENT;
    struct th_node *ancestor = NULL;
    struct th_node *candidate = NULL;
    switch (plan->axis) {
    case AX_ANCESTOR:
        candidate = node->parent;
        break;
    case AX_ANCESTOR_OR_SELF:
        candidate = node;
        break;
    case AX_PRECEDING_SIBLING:
        kind = XW_PREV;
        candidate = node->prev_sibling;
        break;
    case AX_FOLLOWING_SIBLING:
        kind = XW_NEXT;
        candidate = node->next_sibling;
        break;
    case AX_PRECEDING:
        kind = XW_DOC_PREV;
        ancestor = node->parent;
        candidate = document_previous(node);
        break;
    default: { /* AX_FOLLOWING */
        kind = XW_DOC_NEXT;
        if (plan->owned && node->first_child != NULL) {
            candidate = node->first_child;
            break;
        }
        struct th_node *up = node;
        for (; up != NULL && up->next_sibling == NULL; up = up->parent) {
            if (--*budget == 0) {
                return 1;
            }
        }
        candidate = up == NULL ? NULL : up->next_sibling;
        break;
    }
    }
    struct th_node *last = NULL;
    for (; candidate != NULL; candidate = walk_next(candidate, kind)) {
        if ((*budget)-- == 0) {
            return 1;
        }
        if (candidate == ancestor) {
            ancestor = candidate->parent;
            continue;
        }
        int good = walk_good(plan, candidate);
        if (good < 0) {
            return good;
        }
        if (good && target == XP_POSITION_LAST) {
            last = candidate;
        } else if (good && --target == 0) {
            *nearest = candidate;
            return 0;
        }
    }
    *nearest = last;
    return 0;
}

static int walk_search(const walk_plan *plan, struct th_node *node, struct th_node **nearest) {
    Py_ssize_t budget = XP_WALK_SCAN;
    int rc = walk_scan(plan, node, nearest, 1, &budget);
    if (rc != 1) {
        return rc < 0 ? rc : 0;
    }
    Py_ssize_t count = 0;
    return walk_axis(plan, node, nearest, &count);
}

/* The position a number selects, 1 to 2^52 when it is a whole number, or 0 when no position equals it. */
static Py_ssize_t number_position(double value) {
    if (floor(value) != value || value < 1 || value > 4503599627370496.0) {
        return 0;
    }
    return (Py_ssize_t)value;
}

/* Whether expr is a call to the named function with no arguments. */
static int is_nullary_call(const xn *expr, const char *name) {
    return expr->kind == XN_FUNC && expr->first < 0 &&
           ucs4_eq_ascii(expr->str, expr->str_len, name, (Py_ssize_t)strlen(name));
}

/* The position a predicate operand selects: a number, or last(). Returns 0 for any other operand. */
static int selection_operand(const xp_program *prog, int32_t index, Py_ssize_t *target) {
    const xn *expr = &prog->nodes[index];
    if (expr->kind == XN_NUM) {
        *target = number_position(expr->num);
        return 1;
    }
    if (is_nullary_call(expr, "last")) {
        *target = XP_POSITION_LAST;
        return 1;
    }
    return 0;
}

/* Whether an operand is a call to position() with no arguments. */
static int position_call(const xp_program *prog, int32_t index) {
    return is_nullary_call(&prog->nodes[index], "position");
}

/* Reads a predicate that selects by position, as a number, last(), or position() equal to either. target receives the
   selected position (1-based), XP_POSITION_LAST, or 0 for a number no position equals. Returns 0 for any other
   predicate. */
static int position_selection(const xp_program *prog, int32_t index, Py_ssize_t *target) {
    const xn *expr = &prog->nodes[index];
    if (expr->kind == XN_EQ) {
        if (position_call(prog, expr->first)) {
            return selection_operand(prog, expr->second, target);
        }
        return position_call(prog, expr->second) && selection_operand(prog, expr->first, target);
    }
    return selection_operand(prog, index, target);
}

static int position_prefix(const xp_program *prog, int32_t index, Py_ssize_t *limit) {
    const xn *expr = &prog->nodes[index];
    int inclusive = expr->kind == XN_LE || expr->kind == XN_GE;
    if (!inclusive && expr->kind != XN_LT && expr->kind != XN_GT) {
        return 0;
    }
    int32_t number = -1;
    if (position_call(prog, expr->first) && (expr->kind == XN_LE || expr->kind == XN_LT)) {
        number = expr->second;
    } else if (position_call(prog, expr->second) && (expr->kind == XN_GE || expr->kind == XN_GT)) {
        number = expr->first;
    }
    if (number < 0 || prog->nodes[number].kind != XN_NUM) {
        return 0;
    }
    double value = prog->nodes[number].num;
    if (value > 4503599627370496.0) { /* a parsed literal is never NaN, and an overflowing one is +Infinity */
        return 0;
    }
    *limit = value <= 0 ? 0 : (Py_ssize_t)(inclusive ? floor(value) : ceil(value) - 1);
    return 1;
}

/* How a step's positional predicates resolve, in one pass: 0 when none reads the position, 1 when the first one
   selects the nearest node ([1]), 2 when it selects the target-th node or the last one, and -1 when the walks cannot
   answer. Every predicate ahead of the selecting one reads nothing but the node, so a walk judges each node with them
   and takes the nodes that pass in proximity order. The predicates after it judge the one node it selects. */
static int walk_trailing(const xp_program *prog, const xn *step, Py_ssize_t *target) {
    for (int32_t pred = step->first; pred >= 0; pred = prog->nodes[pred].next) {
        if (prog->nodes[pred].positional) {
            if (!position_selection(prog, prog->nodes[pred].first, target)) {
                return -1;
            }
            return *target == 1 ? 1 : 2;
        }
    }
    return 0;
}

/* The first positional predicate of a step, the one that selects, or -1 when it has none. */
static int32_t walk_selector(const xp_program *prog, const xn *step) {
    for (int32_t pred = step->first; pred >= 0; pred = prog->nodes[pred].next) {
        if (prog->nodes[pred].positional) {
            return pred;
        }
    }
    return -1;
}

/* Whether path can be answered from the walk memo or the positional index: it starts from one node, and no Python
   code can run during its evaluation, which could move nodes. The caller has checked that the path has a first step. */
static int walk_gate(const xp_program *prog, int32_t path_idx, const xp_ctx *ctx) {
    const xn *root = &prog->nodes[path_idx];
    return root->second < 0 && !prog->has_python_calls && ctx->before_python == NULL && /* GCOVR_EXCL_BR_LINE: 3.14 */
           ctx->extension == NULL && ctx->name_test == NULL;
}

#define XP_ROUTE_NONE 0
#define XP_ROUTE_WALK 1
#define XP_ROUTE_INDEX 2

static int32_t routed_step(const xp_program *prog, int32_t path_idx) {
    const xn *root = &prog->nodes[path_idx];
    int32_t first = root->first;
    if (first >= 0 && !root->absolute && prog->nodes[first].axis == AX_SELF && prog->nodes[first].test == NT_NODE &&
        prog->nodes[first].first < 0 && prog->nodes[first].next >= 0) {
        return prog->nodes[first].next;
    }
    return first;
}

/* How a path that is asked only whether it selects a node, or how many nodes it selects, is answered: by the walk memo
   (XP_ROUTE_WALK, a relative or absolute path whose walked step has no positional predicate or selects the nearest
   node with [1]), by the positional index (XP_ROUTE_INDEX, the walked steps with a position, and the descendant axes),
   or by the plain walk.
   Decided here once, so an ordinary path pays for one gate and one axis test. target receives the position the index
   selects, or XP_POSITION_ANY. Python code could move nodes mid-evaluation, so walk_gate turns both routes off then. */
static int path_route(const xp_program *prog, int32_t path_idx, const xp_ctx *ctx, Py_ssize_t *target) {
    if (!walk_gate(prog, path_idx, ctx)) {
        return XP_ROUTE_NONE;
    }
    const xn *root = &prog->nodes[path_idx];
    if (ctx->attr != -1 && routed_step(prog, path_idx) != root->first) {
        return XP_ROUTE_NONE;
    }
    const xn *step = &prog->nodes[routed_step(prog, path_idx)];
    int restricted = 0;
    switch (step->axis) {
    case AX_DESCENDANT:
    case AX_DESCENDANT_OR_SELF:
        *target = XP_POSITION_ANY;
        return walk_trailing(prog, step, target) >= 0 ? XP_ROUTE_INDEX : XP_ROUTE_NONE;
    case AX_ANCESTOR:
    case AX_PRECEDING:
    case AX_FOLLOWING:
        break;
    case AX_ANCESTOR_OR_SELF:
        restricted = ctx->attr != -1 && !root->absolute && step->test == NT_NODE;
        break;
    case AX_PRECEDING_SIBLING:
    case AX_FOLLOWING_SIBLING:
        restricted = ctx->attr != -1 && !root->absolute;
        break;
    default:
        return XP_ROUTE_NONE;
    }
    int kind = walk_trailing(prog, step, target);
    if (kind == 2) {
        return XP_ROUTE_INDEX;
    }
    return kind >= 0 && !restricted ? XP_ROUTE_WALK : XP_ROUTE_NONE;
}

/* Each distinct walked step adds up to three walk_map entries per tree node, and the map stays at most half full. The
   memo may hold XP_WALK_STEP_BYTES per node for each distinct first step of the program's paths, up to
   XP_WALK_STEPS_CHARGED of them, or XP_MEMO_BYTE_LIMIT when that is more: queries with a few distinct steps fit on
   large trees, an expression with many distinct steps on a small tree fails fast, and the memo stays linear in the
   tree. */
#define XP_WALK_STEP_BYTES ((size_t)400)
#define XP_WALK_STEPS_CHARGED ((size_t)10)

/* Numbers the walked steps of prog's paths (routed_step) once per evaluation: canonical_steps maps each, plus one, to
   the first of them with the same axis and node test, so paths that walk identical steps share their memo entries. A
   step with predicates or further steps, or on the ancestor axis (which a walk from an attribute widens), keeps its own
   number. walk_node_bytes receives the memo allowance per tree node for the distinct steps. */
static int walk_steps_scan(const xp_program *prog, xp_caches *caches) {
    size_t capacity;
    size_t bytes;
    /* GCOVR_EXCL_BR_START: impossible-size program */
    if (!th_grow_cap((size_t)prog->count * 2, 0, 16, sizeof(int32_t), &capacity, &bytes)) {
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: impossible-size program */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    int32_t *canonical = PyMem_Calloc((size_t)prog->count, sizeof(int32_t));
    int32_t *slots = PyMem_Calloc(capacity, sizeof(int32_t));
    if (canonical == NULL || slots == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyMem_Free(canonical);                /* GCOVR_EXCL_LINE */
        PyMem_Free(slots);                    /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();                     /* GCOVR_EXCL_LINE */
        return -1;                            /* GCOVR_EXCL_LINE */
    }
    size_t distinct = 0;
    for (int32_t index = 0; index < prog->count; index++) {
        const xn *path = &prog->nodes[index];
        if (path->kind != XN_PATH || path->first < 0) {
            continue;
        }
        int32_t first = routed_step(prog, index);
        const xn *step = &prog->nodes[first];
        distinct++;
        if (step->first >= 0 || step->next >= 0 || step->axis == AX_ANCESTOR) {
            canonical[first] = first + 1;
            continue;
        }
        uint32_t hash = th_name_hash(step->str, step->str_len * (Py_ssize_t)sizeof(Py_UCS4)) ^
                        ((uint32_t)step->axis << 16) ^ ((uint32_t)step->test << 8);
        size_t slot = (size_t)hash & (capacity - 1);
        while (slots[slot] != 0) {
            const xn *prior = &prog->nodes[slots[slot] - 1];
            if (prior->axis == step->axis && prior->test == step->test && prior->str_len == step->str_len &&
                (step->str_len == 0 || memcmp(prior->str, step->str, (size_t)step->str_len * sizeof(Py_UCS4)) == 0)) {
                distinct--;
                break;
            }
            slot = (slot + 1) & (capacity - 1);
        }
        if (slots[slot] == 0) {
            slots[slot] = first + 1;
        }
        canonical[first] = slots[slot];
    }
    PyMem_Free(slots);
    caches->canonical_steps = canonical;
    caches->walk_node_bytes =
        XP_WALK_STEP_BYTES * (distinct < XP_WALK_STEPS_CHARGED ? distinct : XP_WALK_STEPS_CHARGED);
    return 0;
}

static int walk_begin(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, walk_plan *plan, struct th_node **start) {
    const xn *root = &prog->nodes[path_idx];
    int32_t first = routed_step(prog, path_idx);
    const xn *step = &prog->nodes[first];
    int rc = build_step_match(prog, ctx, step, &plan->match);
    if (rc < 0) {
        return rc;
    }
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    if (caches->canonical_steps == NULL && walk_steps_scan(prog, caches) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
        return -1;                                                              /* GCOVR_EXCL_LINE */
    }
    size_t nodes = th_tree_node_count(ctx->tree);
    size_t per_node = caches->walk_node_bytes;
    size_t limit = nodes > SIZE_MAX / per_node ? SIZE_MAX : nodes * per_node; /* GCOVR_EXCL_BR_LINE: 32-bit only */
    if (limit > caches->memo_limit) {
        caches->memo_limit = limit;
    }
    plan->prog = prog;
    plan->step = step;
    plan->ctx = ctx;
    plan->walks = &caches->walks;
    plan->base = (uint32_t)(caches->canonical_steps[first] - 1) << 3;
    plan->rest = step->next;
    plan->stop = walk_selector(prog, step);
    plan->tail = plan->stop >= 0 ? prog->nodes[plan->stop].next : -1;
    plan->predicated = step->first >= 0 && step->first != plan->stop;
    plan->judges_rest = plan->rest >= 0 && plan->stop < 0;
    plan->owned = ctx->attr != -1 && !root->absolute;
    plan->axis = plan->owned && step->axis == AX_ANCESTOR ? AX_ANCESTOR_OR_SELF : step->axis;
    *start = root->absolute ? tree_root(ctx) : ctx->node;
    return 0;
}

/* The index's numbers run in document order and count from 0 at the tree's root. These are the chains' link kinds, see
   xp_steps. */
#define XP_CHAIN_ANCESTOR 1
#define XP_CHAIN_NEXT 2
#define XP_CHAIN_PREV 4

static Py_ssize_t index_number(const xp_index *index, const struct th_node *node) {
    return addr_map_find(&index->numbers, node) - 1;
}

static int index_good(const xp_steps *steps, Py_ssize_t number) {
    return steps->before[number + 1] - steps->before[number] == 1;
}

/* The node after node in document order within the subtree of root, or NULL past the subtree's last node. */
static struct th_node *subtree_next(struct th_node *node, const struct th_node *root) {
    if (node->first_child != NULL) {
        return node->first_child;
    }
    while (node != root && node->next_sibling == NULL) {
        node = node->parent;
    }
    return node == root ? NULL : node->next_sibling;
}

static xp_index *index_build(struct th_node *root, size_t step_count) {
    Py_ssize_t size = 0;
    for (struct th_node *node = root; node != NULL; node = subtree_next(node, root)) {
        TH_WORK_STEP();
        size++;
    }
    xp_index *index = PyMem_Calloc(1, sizeof(xp_index));
    if (index == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    index->root = root;
    index->size = size;
    if (step_count > SIZE_MAX / sizeof(*index->steps)) { /* GCOVR_EXCL_BR_LINE: impossible-size program */
        xp_index_free(index);                            /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();                                /* GCOVR_EXCL_LINE */
        return NULL;                                     /* GCOVR_EXCL_LINE */
    }
    index->steps = PyMem_Calloc(step_count, sizeof(*index->steps));
    index->step_count = step_count;
    index->nodes = PyMem_Malloc((size_t)size * sizeof(*index->nodes));
    index->end = PyMem_Malloc((size_t)size * sizeof(*index->end));
    /* GCOVR_EXCL_BR_START: allocation failure */
    if (index->steps == NULL || index->nodes == NULL || index->end == NULL) {
        xp_index_free(index); /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();     /* GCOVR_EXCL_LINE */
        return NULL;          /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    Py_ssize_t number = 0;
    for (struct th_node *node = root; node != NULL; node = subtree_next(node, root)) {
        TH_WORK_STEP();
        index->nodes[number] = node;
        index->end[number] = number;
        if (addr_map_insert(&index->numbers, node, number + 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            xp_index_free(index);                                     /* GCOVR_EXCL_LINE */
            PyErr_NoMemory();                                         /* GCOVR_EXCL_LINE */
            return NULL;                                              /* GCOVR_EXCL_LINE */
        }
        number++;
    }
    for (Py_ssize_t child = size - 1; child > 0; child--) {
        Py_ssize_t parent = index_number(index, index->nodes[child]->parent);
        if (index->end[child] > index->end[parent]) {
            index->end[parent] = index->end[child];
        }
    }
    return index;
}

/* The index of the tree holding start, built on first use. */
static int index_for(xp_ctx *ctx, struct th_node *start, size_t step_count, xp_index **out) {
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    struct th_node *root = climb_memoized(ctx, NULL, start);
    if (caches->indexes.capacity != 0) {
        *out = caches->indexes.entries[addr_slot(&caches->indexes, root)].index;
        if (*out != NULL) {
            return 0;
        }
    }
    xp_index *index = index_build(root, step_count);
    if (index == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    if (addr_map_insert(&caches->indexes, root, 0) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        xp_index_free(index);                             /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();                                 /* GCOVR_EXCL_LINE */
        return -1;                                        /* GCOVR_EXCL_LINE */
    }
    caches->indexes.entries[addr_slot(&caches->indexes, root)].index = index;
    index->next = caches->index;
    caches->index = index;
    *out = index;
    return 0;
}

/* The good nodes of a step: those that pass its node test and the predicates ahead of its positional predicate. Built
   on first use for each step of each tree. */
static int steps_for(xp_index *index, walk_plan *plan, int32_t step_index, xp_steps **out) {
    if (index->steps[step_index] != NULL) {
        *out = index->steps[step_index];
        return 0;
    }
    /* GCOVR_EXCL_BR_START: impossible-size program */
    if ((size_t)index->size > (SIZE_MAX - sizeof(Py_ssize_t) - sizeof(xp_steps)) / (2 * sizeof(Py_ssize_t))) {
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    size_t bytes = (size_t)index->size * sizeof(Py_ssize_t) * 2 + sizeof(Py_ssize_t) + sizeof(xp_steps);
    xp_caches *caches = *plan->ctx->caches;
    if (memo_reserve(&caches->memo_bytes, caches->memo_limit, bytes) < 0) {
        return -1;
    }
    xp_steps *steps = PyMem_Calloc(1, sizeof(xp_steps));
    if (steps == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    index->steps[step_index] = steps;
    steps->good = PyMem_Malloc((size_t)index->size * sizeof(*steps->good));
    steps->before = PyMem_Malloc(((size_t)index->size + 1) * sizeof(*steps->before));
    if (steps->good == NULL || steps->before == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();                               /* GCOVR_EXCL_LINE */
        return -1;                                      /* GCOVR_EXCL_LINE */
    }
    steps->before[0] = 0;
    for (Py_ssize_t number = 0; number < index->size; number++) {
        int passed = walk_good(plan, index->nodes[number]);
        if (passed < 0) {
            return passed;
        }
        if (passed) {
            steps->good[steps->count++] = number;
        }
        steps->before[number + 1] = steps->count;
    }
    *out = steps;
    return 0;
}

static int chains_alloc(xp_chain *chain, Py_ssize_t size) {
    size_t bytes = (size_t)size * sizeof(Py_ssize_t);
    chain->parent = PyMem_Malloc(bytes);
    chain->depth = PyMem_Malloc(bytes);
    chain->jump = PyMem_Malloc(bytes);
    if (chain->parent == NULL || chain->depth == NULL || chain->jump == NULL) { /* GCOVR_EXCL_BR_LINE: allocation */
        PyErr_NoMemory();                                                       /* GCOVR_EXCL_LINE */
        return -1;                                                              /* GCOVR_EXCL_LINE */
    }
    return 0;
}

/* Sets the depth and jump pointer of node, a good node under parent (-1 for the top of its chain). The jump is parent's
   own jump when the two jumps parent spans are equal, else parent itself: the skew-binary jump pointers of Myers, so a
   climb to any depth takes O(log n) steps. */
static void chain_jump(xp_chain *chain, Py_ssize_t node, Py_ssize_t parent) {
    if (parent < 0) {
        chain->depth[node] = 0;
        chain->jump[node] = node;
        return;
    }
    Py_ssize_t above = chain->jump[parent];
    chain->depth[node] = chain->depth[parent] + 1;
    int spans_equal =
        chain->depth[parent] - chain->depth[above] == chain->depth[above] - chain->depth[chain->jump[above]];
    chain->jump[node] = spans_equal ? chain->jump[above] : parent;
}

/* The nearest good ancestor of every node, and the good ancestors above it, in one pass over document order: a stack
   holds the good nodes whose subtrees still hold the current node. */
static int chain_ancestor_build(xp_index *index, xp_steps *steps) {
    xp_chain *chain = &steps->ancestor;
    if (chains_alloc(chain, index->size) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                              /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t *stack = PyMem_Malloc((size_t)index->size * sizeof(*stack));
    if (stack == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t open = 0;
    for (Py_ssize_t number = 0; number < index->size; number++) {
        TH_WORK_STEP();
        while (open > 0 && index->end[stack[open - 1]] < number) {
            open--;
        }
        Py_ssize_t parent = open > 0 ? stack[open - 1] : -1;
        chain->parent[number] = parent;
        if (index_good(steps, number)) {
            chain_jump(chain, number, parent);
            stack[open++] = number;
        } else {
            chain->depth[number] = open;
        }
    }
    PyMem_Free(stack);
    return 0;
}

/* The nearest good following sibling (forward) or preceding sibling of every node, with the good siblings beyond it.
   Each sibling list is walked from the side the chain points to, so a sibling's chain is ready before the sibling. */
static int chain_sibling_build(xp_index *index, xp_steps *steps, xp_chain *chain, int forward) {
    if (chains_alloc(chain, index->size) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                              /* GCOVR_EXCL_LINE */
    }
    chain->parent[0] = -1;
    chain->depth[0] = 0;
    chain->jump[0] = 0;
    for (Py_ssize_t number = 0; number < index->size; number++) {
        TH_WORK_STEP();
        struct th_node *child = forward ? index->nodes[number]->last_child : index->nodes[number]->first_child;
        Py_ssize_t nearest = -1;
        while (child != NULL) {
            Py_ssize_t sibling = index_number(index, child);
            chain->parent[sibling] = nearest;
            if (index_good(steps, sibling)) {
                chain_jump(chain, sibling, nearest);
                nearest = sibling;
            }
            child = forward ? child->prev_sibling : child->next_sibling;
        }
    }
    return 0;
}

/* Builds the chain kind, if it is not built yet in this evaluation. */
static int chain_ready(xp_index *index, xp_steps *steps, int kind) {
    if ((steps->chains & kind) != 0) {
        return 0;
    }
    int rc;
    if (kind == XP_CHAIN_ANCESTOR) {
        rc = chain_ancestor_build(index, steps);
    } else {
        rc = chain_sibling_build(index, steps, kind == XP_CHAIN_NEXT ? &steps->next : &steps->prev,
                                 kind == XP_CHAIN_NEXT);
    }
    if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        steps->chains |= kind;
    }
    return rc;
}

/* The node depth links above node on its chain, found by climbing: a jump pointer is taken while it stays at or below
   depth, so the climb takes O(log n) steps. */
static Py_ssize_t chain_climb(const xp_chain *chain, Py_ssize_t node, Py_ssize_t depth) {
    while (chain->depth[node] > depth) {
        Py_ssize_t jump = chain->jump[node];
        node = chain->depth[jump] >= depth ? jump : chain->parent[node];
    }
    return node;
}

/* The target-th node of a chain from start, nearest first, or the last one for XP_POSITION_LAST, and the chain's
   length in total. -1 when the chain holds no node the target selects. */
static Py_ssize_t chain_pick(const xp_chain *chain, Py_ssize_t start, Py_ssize_t target, Py_ssize_t *total) {
    *total = start < 0 ? 0 : chain->depth[start] + 1;
    if (target == XP_POSITION_LAST) {
        target = *total;
    }
    if (target < 1 || target > *total) {
        return -1;
    }
    return chain_climb(chain, start, chain->depth[start] - (target - 1));
}

/* The good non-ancestors of a node numbered self that lie above node: the good nodes numbered in (node, self), less the
   good ancestors of self that lie there. top is the good ancestor count of the nearest good ancestor of self. */
static Py_ssize_t nonancestors_above(const xp_steps *steps, const xp_chain *ancestor, Py_ssize_t below, Py_ssize_t top,
                                     Py_ssize_t node) {
    return below - 1 - steps->before[node] - (top - ancestor->depth[node]);
}

/* The target-th node of the preceding axis of the node numbered self, nearest first in reverse document order, or the
   last one. Its candidates are the good nodes numbered below self that are not ancestors of it, which are the good
   nodes below self less its good ancestors. The nearest candidate is the one with fewest candidates above it, so a
   climb along the ancestor chain finds the deepest good ancestor (cut) that still lies above fewer than target
   candidates; the answer is the candidate at the right rank between cut and the next good ancestor above it. */
static Py_ssize_t preceding_pick(const xp_steps *steps, const xp_chain *ancestor, Py_ssize_t self, Py_ssize_t target,
                                 Py_ssize_t *total) {
    Py_ssize_t below = steps->before[self];
    *total = below - ancestor->depth[self];
    if (target == XP_POSITION_LAST) {
        target = *total;
    }
    if (target < 1 || target > *total) {
        return -1;
    }
    Py_ssize_t nearest = ancestor->parent[self];
    if (nearest < 0) {
        return steps->good[below - target];
    }
    Py_ssize_t top = ancestor->depth[nearest];
    Py_ssize_t cut = -1;
    if (nonancestors_above(steps, ancestor, below, top, nearest) < target) {
        Py_ssize_t node = nearest;
        for (;;) {
            Py_ssize_t up = ancestor->parent[node];
            if (up < 0 || nonancestors_above(steps, ancestor, below, top, up) >= target) {
                break;
            }
            Py_ssize_t jump = ancestor->jump[node];
            int skip = nonancestors_above(steps, ancestor, below, top, jump) < target;
            node = skip ? jump : up;
        }
        cut = node;
    }
    if (cut < 0) {
        return steps->good[below - target];
    }
    Py_ssize_t rank = target - nonancestors_above(steps, ancestor, below, top, cut);
    return steps->good[steps->before[cut] - rank];
}

/* The target-th good node in document order from lo, through the good nodes numbered below hi, or the last one. */
static Py_ssize_t span_pick(const xp_steps *steps, Py_ssize_t lo, Py_ssize_t hi, Py_ssize_t target, Py_ssize_t *total) {
    *total = hi - lo;
    if (target == XP_POSITION_LAST) {
        target = *total;
    } else if (target == XP_POSITION_ANY) {
        target = 1;
    }
    if (target < 1 || target > *total) {
        return -1;
    }
    return steps->good[lo + target - 1];
}

/* Whether the attribute or namespace node of the context passes the predicates ahead of the positional one. */
static int attribute_passes(const xp_program *prog, const walk_plan *plan, xp_ctx *ctx) {
    if (!plan->predicated) {
        return 1;
    }
    xp_item item = {ctx->node, ctx->attr};
    xp_nodeset one = {.items = &item, .len = 1};
    int rc = apply_predicates(prog, plan->step->first, plan->stop, ctx, &one, XP_HELD_DEPTH + XP_PREDICATE_DEPTH);
    if (rc < 0) {  /* GCOVR_EXCL_BR_LINE: a predicate error on the owner element raised in steps_for */
        return rc; /* GCOVR_EXCL_LINE */
    }
    return (int)one.len;
}

/* The node, or the attribute or namespace item, the positional predicate of the path's walked step selects from the
   context: picked->node is NULL when no node is selected. plan receives the walk the caller reads the rest from. */
static int index_select(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, Py_ssize_t target, walk_plan *plan,
                        xp_item *picked, Py_ssize_t *count) {
    struct th_node *start = NULL;
    int rc = walk_begin(prog, path_idx, ctx, plan, &start);
    if (rc < 0) {
        return rc;
    }
    xp_index *index = NULL;
    rc = index_for(ctx, start, (size_t)prog->count, &index);
    if (rc < 0) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
        return rc; /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t self = index_number(index, start);
    xp_steps *steps = NULL;
    rc = steps_for(index, plan, (int32_t)(plan->base >> 3), &steps);
    if (rc < 0) {
        return rc;
    }
    const xn *step = plan->step;
    Py_ssize_t number = -1;
    Py_ssize_t total = 0;
    picked->node = NULL;
    picked->attr = -1;
    switch (step->axis) {
    case AX_ANCESTOR: {
        rc = chain_ready(index, steps, XP_CHAIN_ANCESTOR);
        if (rc < 0) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
            return rc; /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t from = steps->ancestor.parent[self];
        if (plan->owned && index_good(steps, self)) {
            from = self;
        }
        number = chain_pick(&steps->ancestor, from, target, &total);
        break;
    }
    case AX_ANCESTOR_OR_SELF: {
        rc = chain_ready(index, steps, XP_CHAIN_ANCESTOR);
        if (rc < 0) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
            return rc; /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t from = index_good(steps, self) ? self : steps->ancestor.parent[self];
        if (!plan->owned || step->test != NT_NODE) {
            number = chain_pick(&steps->ancestor, from, target, &total);
            break;
        }
        /* the attribute or namespace node leads its own list when node() tests it */
        int own = attribute_passes(prog, plan, ctx);
        if (own < 0) {  /* GCOVR_EXCL_BR_LINE: a predicate error on the owner element raised in steps_for */
            return own; /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t chain_total = from < 0 ? 0 : steps->ancestor.depth[from] + 1;
        if (target == XP_POSITION_LAST && chain_total == 0) {
            if (own) {
                *picked = (xp_item){ctx->node, ctx->attr};
            }
        } else {
            /* the attribute or namespace node holds position 1, so later positions shift by one; last() and 0 (a number
               no position equals) do not */
            number = chain_pick(&steps->ancestor, from, target < 1 ? target : target - own, &total);
        }
        break;
    }
    case AX_PRECEDING:
        rc = chain_ready(index, steps, XP_CHAIN_ANCESTOR);
        if (rc < 0) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
            return rc; /* GCOVR_EXCL_LINE */
        }
        number = preceding_pick(steps, &steps->ancestor, self, target, &total);
        break;
    case AX_FOLLOWING: {
        Py_ssize_t after = plan->owned ? self + 1 : index->end[self] + 1;
        number = span_pick(steps, steps->before[after], steps->count, target, &total);
        break;
    }
    case AX_DESCENDANT:
        if (plan->owned) {
            break;
        }
        number = span_pick(steps, steps->before[self + 1], steps->before[index->end[self] + 1], target, &total);
        break;
    case AX_DESCENDANT_OR_SELF:
        if (plan->owned) {
            /* an attribute or namespace node has no descendants, and node() selects it as its own only */
            if (step->test != NT_NODE) {
                break;
            }
            int own = attribute_passes(prog, plan, ctx);
            if (own < 0) {  /* GCOVR_EXCL_BR_LINE: a predicate error on the owner element raised in steps_for */
                return own; /* GCOVR_EXCL_LINE */
            }
            total = own;
            if (own && (target == 1 || target == XP_POSITION_LAST || target == XP_POSITION_ANY)) {
                *picked = (xp_item){ctx->node, ctx->attr};
            }
            break;
        }
        number = span_pick(steps, steps->before[self], steps->before[index->end[self] + 1], target, &total);
        break;
    case AX_PRECEDING_SIBLING:
        if (plan->owned) {
            break;
        }
        rc = chain_ready(index, steps, XP_CHAIN_PREV);
        if (rc < 0) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
            return rc; /* GCOVR_EXCL_LINE */
        }
        number = chain_pick(&steps->prev, steps->prev.parent[self], target, &total);
        break;
    default: /* AX_FOLLOWING_SIBLING */
        if (plan->owned) {
            break;
        }
        rc = chain_ready(index, steps, XP_CHAIN_NEXT);
        if (rc < 0) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
            return rc; /* GCOVR_EXCL_LINE */
        }
        number = chain_pick(&steps->next, steps->next.parent[self], target, &total);
        break;
    }
    if (number >= 0) {
        picked->node = index->nodes[number];
    }
    *count = total;
    return 0;
}

/* The exists result of an index-answered path, as walk_exists gives it. */
static int index_exists(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, Py_ssize_t target, xp_nodeset *out) {
    walk_plan plan;
    xp_item picked;
    Py_ssize_t total = 0;
    int rc = index_select(prog, path_idx, ctx, target, &plan, &picked, &total);
    if (rc < 0 || picked.node == NULL) {
        return rc;
    }
    int holds = walk_tail_holds(&plan, picked);
    if (holds <= 0) {
        return holds;
    }
    if (plan.rest < 0) {
        if (ns_push(out, picked.node, picked.attr) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                    /* GCOVR_EXCL_LINE */
        }
        return 0;
    }
    return walk_rest_item(&plan, picked, out);
}

/* The exists result of a path whose walked step selects nearest, or nothing when nearest is NULL. */
static int walk_answer(const walk_plan *plan, struct th_node *nearest, xp_nodeset *out) {
    if (nearest == NULL) {
        return 0;
    }
    int holds = walk_tail_holds(plan, (xp_item){nearest, -1});
    if (holds <= 0) {
        return holds;
    }
    if (plan->rest < 0) {
        if (ns_push(out, nearest, -1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                       /* GCOVR_EXCL_LINE */
        }
        return 0;
    }
    return walk_rest_run(plan, nearest, out);
}

/* The memo's answer for a path that walk_applies accepts, as eval_path's exists result: at least one node when the
   path selects any. */
static int walk_exists(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, xp_nodeset *out) {
    walk_plan plan;
    struct th_node *start = NULL;
    int rc = walk_begin(prog, path_idx, ctx, &plan, &start);
    if (rc < 0) {
        return rc;
    }
    struct th_node *nearest = NULL;
    rc = walk_search(&plan, start, &nearest);
    if (rc < 0) {
        return rc;
    }
    return walk_answer(&plan, nearest, out);
}

/* Counts visited more nodes of the tree under root, from where the last count of that tree stopped, and sets
   tree_counted once a count passes the last node. Each root keeps its own place: the contexts of one evaluation can
   lie in different trees, such as detached subtrees a variable holds, and a place in one tree means nothing in another.
   Returns 0, or -1 with a Python error set. */
static int count_tree(xp_caches *caches, struct th_node *root, Py_ssize_t visited) {
    addr_map *counted = &caches->walk_counted;
    if (counted->capacity == 0 || counted->entries[addr_slot(counted, root)].node == NULL) {
        if (addr_map_insert(counted, root, 0) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();                        /* GCOVR_EXCL_LINE */
            return -1;                               /* GCOVR_EXCL_LINE */
        }
        counted->entries[addr_slot(counted, root)].root = root;
    }
    addr_entry *entry = &counted->entries[addr_slot(counted, root)];
    struct th_node *node = entry->root;
    for (; visited > 0 && node != NULL; visited--) {
        TH_WORK_STEP();
        node = subtree_next(node, root);
    }
    entry->root = node;
    caches->tree_counted = node == NULL;
    return 0;
}

/* An existence test path_route sends to the positional index, answered by walking the axis from the context instead.
   Numbering the tree for the index costs the whole document, which an element-scoped call (issue #2816) pays on every
   call; a walk costs only the nodes it visits. Each walk counts as many nodes of the tree, so once the walks of an
   evaluation have visited as many nodes as the tree holds, the tests from its later contexts read the index: an
   evaluation spends at most about twice what the cheaper of the two would. */
static int direct_exists(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, Py_ssize_t target, xp_caches *caches,
                         xp_nodeset *out) {
    if (target == 0) {
        return 0; /* a position no node holds, such as [0.5] */
    }
    walk_plan plan;
    struct th_node *start = NULL;
    int rc = walk_begin(prog, path_idx, ctx, &plan, &start);
    if (rc < 0) {
        return rc;
    }
    struct th_node *nearest = NULL;
    Py_ssize_t visited = 0;
    if (plan.axis == AX_DESCENDANT || plan.axis == AX_DESCENDANT_OR_SELF) {
        Py_ssize_t wanted = target == XP_POSITION_ANY ? 1 : target;
        for (struct th_node *node = plan.axis == AX_DESCENDANT ? subtree_next(start, start) : start;
             node != NULL && wanted != 0; node = subtree_next(node, start)) {
            visited++;
            int good = walk_good(&plan, node);
            if (good < 0) {
                return good;
            }
            if (good && wanted != XP_POSITION_LAST) {
                wanted--;
            }
            if (good && wanted <= 0) {
                nearest = node;
            }
        }
    } else {
        Py_ssize_t budget = PY_SSIZE_T_MAX;
        rc = walk_scan(&plan, start, &nearest, target, &budget);
        if (rc < 0) {
            return rc;
        }
        visited = PY_SSIZE_T_MAX - budget;
    }
    if (count_tree(caches, tree_root(ctx), visited) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                         /* GCOVR_EXCL_LINE */
    }
    return walk_answer(&plan, nearest, out);
}

/* The count of a descendant step without a position, walked over the subtree once instead of read from the index: an
   evaluation that counts once, such as count(//a), would otherwise number the whole tree to read one span of it. The
   first such count of an evaluation walks; a later one, a predicate's count from the next context, builds the index
   and reads every span after from it. 0 leaves the count to the index. */
static int count_descendants_once(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, Py_ssize_t *count) {
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    if (caches->counted_descendants || ctx->attr != -1) {
        return 0;
    }
    caches->counted_descendants = 1;
    walk_plan plan;
    struct th_node *start = NULL;
    int rc = walk_begin(prog, path_idx, ctx, &plan, &start);
    if (rc < 0) {
        return rc;
    }
    Py_ssize_t total = 0;
    for (struct th_node *node = plan.axis == AX_DESCENDANT ? subtree_next(start, start) : start; node != NULL;
         node = subtree_next(node, start)) {
        int good = walk_good(&plan, node);
        if (good < 0) {
            return good;
        }
        total += good;
    }
    *count = total;
    return 1;
}

/* The last step of the path at path_idx when it is a namespace step with no predicate, else -1. Every element has a
   namespace node per prefix in scope, so such a step can select elements times prefixes: 5.6 million nodes from a
   1.5 MB document whose root declares 30 prefixes, past what a step may hold (XP_NAMESPACE_HELD_ITEMS). Its callers
   need only the count or the first node, and hold no more than one element's. */
static int32_t namespace_tail(const xp_program *prog, int32_t path_idx) {
    int32_t last = prog->nodes[path_idx].first;
    if (last < 0) {
        return -1;
    }
    while (prog->nodes[last].next >= 0) {
        last = prog->nodes[last].next;
    }
    return prog->nodes[last].axis == AX_NAMESPACE && prog->nodes[last].first < 0 ? last : -1;
}

/* count() of a path namespace_tail accepts: the steps before the namespace step select the elements, whose namespace
   nodes are counted, each charged as the step charges it. 0 for any other path. */
static int count_namespace_nodes(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, Py_ssize_t *count) {
    int32_t last = namespace_tail(prog, path_idx);
    if (last < 0) {
        return 0;
    }
    xp_nodeset contexts;
    xp_nodeset current = {0};
    xp_nodeset following = {0};
    int rc = eval_path_inner(prog, path_idx, last, ctx, &contexts, &current, &following, 0);
    if (rc < 0) {
        return rc;
    }
    Py_ssize_t total = 0;
    for (Py_ssize_t index = 0; index < contexts.len && rc == 0; index++) {
        xp_item item = contexts.items[index];
        if (item.attr == -1) { /* an attribute or namespace node has no namespace nodes */
            rc = apply_namespace_step(NULL, ctx, item.node, &prog->nodes[last], &total);
        }
    }
#ifdef XP_OPERATION_LIMIT
    if (rc == 0 && xp_charge_nodes(ctx, (size_t)(contexts.len + total)) < 0) { /* GCOVR_EXCL_BR_LINE: limit */
        rc = -3;                                                               /* GCOVR_EXCL_LINE */
    }
#endif
    xp_nodeset_free(&contexts);
    *count = total;
    return rc < 0 ? rc : 1;
}

int xp_first_namespace(const xp_program *prog, int32_t idx, xp_ctx *ctx, xp_result *out) {
    if (namespace_tail(prog, idx) < 0) {
        return 0;
    }
    xp_nodeset current = {0};
    xp_nodeset following = {0};
    memset(out, 0, sizeof(*out));
    out->kind = XP_NODESET;
    /* an existence test stops the namespace step after the first context that has a namespace node, and its nodes
       come first in document order */
    int rc = eval_path_inner(prog, idx, -1, ctx, &out->nodes, &current, &following, 1);
    return rc < 0 ? rc : 1;
}

int xp_count_walk(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, Py_ssize_t *count) {
    int counted = count_namespace_nodes(prog, path_idx, ctx, count);
    if (counted != 0) {
        return counted;
    }
    if (prog->nodes[path_idx].first < 0 || prog->nodes[prog->nodes[path_idx].first].next >= 0) {
        return 0;
    }
    Py_ssize_t target = 0;
    int route = path_route(prog, path_idx, ctx, &target);
    if (route == XP_ROUTE_INDEX && target == XP_POSITION_ANY) {
        int counted = count_descendants_once(prog, path_idx, ctx, count);
        if (counted != 0) {
            return counted;
        }
    }
    if (route == XP_ROUTE_INDEX) {
        walk_plan selected;
        xp_item picked;
        Py_ssize_t total = 0;
        int index_rc = index_select(prog, path_idx, ctx, target, &selected, &picked, &total);
        if (index_rc < 0) {
            return index_rc;
        }
        int holds = picked.node != NULL ? walk_tail_holds(&selected, picked) : 0;
        if (holds < 0) {
            return holds;
        }
        *count = target == XP_POSITION_ANY ? total : holds;
        return 1;
    }
    if (route != XP_ROUTE_WALK) {
        return 0;
    }
    walk_plan plan;
    struct th_node *start = NULL;
    int rc = walk_begin(prog, path_idx, ctx, &plan, &start);
    if (rc < 0) {
        return rc;
    }
    struct th_node *nearest = NULL;
    rc = walk_axis(&plan, start, &nearest, count);
    if (rc < 0) {
        return rc;
    }
    if (plan.stop >= 0 && *count > 0) {
        int holds = walk_tail_holds(&plan, (xp_item){nearest, -1});
        if (holds < 0) {
            return holds;
        }
        *count = holds;
    }
    return 1;
}

/* exists is set when the caller only asks whether the path selects a node: out then holds at least one of the nodes
   the path selects when there are any, and not necessarily all of them. */
/* Whether the first step of a path is on an axis path_route can answer. Checked first, so an existence test on any
   other axis, the attribute axis most of all, costs one comparison. */
static int route_axis(const xp_program *prog, int32_t path_idx) {
    int32_t first = routed_step(prog, path_idx);
    if (first < 0) {
        return 0;
    }
    switch (prog->nodes[first].axis) {
    case AX_ANCESTOR:
    case AX_ANCESTOR_OR_SELF:
    case AX_PRECEDING:
    case AX_FOLLOWING:
    case AX_PRECEDING_SIBLING:
    case AX_FOLLOWING_SIBLING:
    case AX_DESCENDANT:
    case AX_DESCENDANT_OR_SELF:
        return 1;
    default:
        return 0;
    }
}

static int prefix_value_path(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, xp_nodeset *out) {
    if (!walk_gate(prog, path_idx, ctx) || ctx->attr != -1) {
        return 0;
    }
    int32_t first = prog->nodes[path_idx].first;
    const xn *step = &prog->nodes[first];
    if (step->next >= 0 || (step->axis != AX_PRECEDING_SIBLING && step->axis != AX_FOLLOWING_SIBLING &&
                            step->axis != AX_ANCESTOR && step->axis != AX_ANCESTOR_OR_SELF)) {
        return 0;
    }
    int32_t selector = walk_selector(prog, step);
    Py_ssize_t limit;
    if (selector < 0 || !position_prefix(prog, prog->nodes[selector].first, &limit)) {
        return 0;
    }
    if (limit == 0) {
        return 0;
    }
    walk_plan plan;
    struct th_node *start = NULL;
    int rc = walk_begin(prog, path_idx, ctx, &plan, &start);
    if (rc < 0) {
        return rc;
    }
    struct th_node *node = step->axis == AX_ANCESTOR_OR_SELF ? start : axis_link(start, step->axis);
    for (; node != NULL && out->len < limit; node = axis_link(node, step->axis)) {
#ifdef XP_OPERATION_LIMIT
        if (xp_charge_nodes(ctx, 1) < 0) {
            return -3;
        }
#endif
        int good = walk_good(&plan, node);
        if (good < 0) {
            return good;
        }
        if (good && ns_push(out, node, -1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                            /* GCOVR_EXCL_LINE */
        }
    }
    if (plan.tail >= 0) {
        rc = apply_predicates(prog, plan.tail, -1, ctx, out, XP_HELD_DEPTH + XP_PREDICATE_DEPTH);
        if (rc < 0) {
            return rc;
        }
    }
    if (step->axis == AX_PRECEDING_SIBLING || step->axis == AX_ANCESTOR || step->axis == AX_ANCESTOR_OR_SELF) {
        reverse_items(out, 0);
    }
    return 1;
}

static int eval_path(const xp_program *prog, int32_t path_idx, xp_ctx *ctx, xp_nodeset *out, int exists) {
    if (route_axis(prog, path_idx)) {
        Py_ssize_t target = 0;
        int route = path_route(prog, path_idx, ctx, &target);
        const xn *step = &prog->nodes[prog->nodes[path_idx].first];
        if (exists || (walk_selector(prog, step) >= 0 && target != XP_POSITION_ANY && step->next < 0)) {
            if (route == XP_ROUTE_WALK) {
                return walk_exists(prog, path_idx, ctx, out);
            }
            if (route == XP_ROUTE_INDEX) {
                xp_caches *caches = caches_get(ctx->caches);
                if (caches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
                    return -1;        /* GCOVR_EXCL_LINE */
                }
                if (caches->index == NULL && !caches->tree_counted && ctx->attr == -1) {
                    return direct_exists(prog, path_idx, ctx, target, caches, out);
                }
                return index_exists(prog, path_idx, ctx, target, out);
            }
        }
    }
    if (!exists && route_axis(prog, path_idx)) {
        int rc = prefix_value_path(prog, path_idx, ctx, out);
        if (rc != 0) {
            return rc < 0 ? rc : 0;
        }
    }
    xp_nodeset current = {0};
    xp_nodeset following = {0};
    return eval_path_inner(prog, path_idx, -1, ctx, out, &current, &following, exists);
}

/* Existential comparison of two scalar values (neither a node-set). */
static int cmp_scalar(struct th_tree *tree, int op, const xp_result *left, const xp_result *right) {
    if (op == XN_EQ || op == XN_NE) {
        int eq;
        if (left->kind == XP_BOOLEAN || right->kind == XP_BOOLEAN) {
            eq = to_boolean(tree, left) == to_boolean(tree, right);
        } else if (left->kind == XP_NUMBER || right->kind == XP_NUMBER) {
            eq = to_number(tree, left) == to_number(tree, right);
        } else {
            eq = left->string_len == right->string_len &&
                 (left->string_len == 0 ||
                  memcmp(left->string, right->string, (size_t)left->string_len * sizeof(Py_UCS4)) == 0);
        }
        return op == XN_EQ ? eq : !eq;
    }
    double left_num = to_number(tree, left);
    double right_num = to_number(tree, right);
    switch (op) {
    case XN_LT:
        return left_num < right_num;
    case XN_LE:
        return left_num <= right_num;
    case XN_GT:
        return left_num > right_num;
    default: /* XN_GE */
        return left_num >= right_num;
    }
}

static Py_ssize_t nested_walk_limit(xp_ctx *ctx) {
    xp_root *root = ctx->root;
    if (root->nested_limit == 0) {
        Py_ssize_t length = ctx->tree->length;
        if (length > PY_SSIZE_T_MAX / 16) { /* GCOVR_EXCL_BR_LINE: input cannot approach this size */
            length = PY_SSIZE_T_MAX / 16;   /* GCOVR_EXCL_LINE */
        }
        root->nested_limit = length * 16 > XP_NESTED_WALK_MIN ? length * 16 : XP_NESTED_WALK_MIN;
    }
    return root->nested_limit;
}

/* A tree built or grown through the API can hold many more nodes than its source has characters, so once the source's
   allowance runs out it widens, once per evaluation, to 256 visits per node of the tree that holds node: about what 16
   per character gives markup that spends 16 characters on each node. */
static Py_ssize_t nested_walk_widen(xp_ctx *ctx, th_node *node) {
    xp_root *root = ctx->root;
    if (!root->nested_counted) {
        root->nested_counted = 1;
        th_node *top = node;
        while (top->parent != NULL) {
            TH_WORK_STEP();
            top = top->parent;
        }
        Py_ssize_t nodes = 1;
        for (th_node *each = top->first_child; each != NULL; each = preorder_next(each, top)) {
            TH_WORK_STEP();
            nodes++;
        }
        if (nodes > root->nested_limit / 256) {
            root->nested_limit = nodes * 256;
            return root->nested_limit;
        }
    }
    PyErr_SetString(PyExc_ValueError, "xpath: nested node-set members repeat too many subtree nodes");
    return -1;
}

int xp_charge_nested_build(xp_ctx *ctx, xp_item item) {
    xp_string_scope *scope = string_scope;
    if (item.attr != -1 || scope->free_node != item.node) {
        return 0;
    }
    scope->free_node = NULL;
    Py_ssize_t walked = (Py_ssize_t)scope->free_walked;
    Py_ssize_t limit = nested_walk_limit(ctx);
    while (walked > limit - ctx->root->nested_walked) {
        if ((limit = nested_walk_widen(ctx, item.node)) < 0) {
            return -1;
        }
    }
    ctx->root->nested_walked += walked;
    return 0;
}

/* A node-set member wrapped as left standalone string value. */
static int item_as_string(xp_ctx *ctx, xp_item item, xp_result *out, int *borrowed) {
    if (xp_is_attribute(item.attr)) {
        const th_node_attr *attribute = xp_item_attribute(ctx->tree, item);
        out->kind = XP_STRING;
        out->string = (Py_UCS4 *)attribute->value;
        out->string_len = attribute->value == NULL ? 0 : attribute->value_len;
        *borrowed = 1;
        return 0;
    }
    Py_ssize_t len;
    Py_UCS4 *text = item_string(ctx->tree, item, &len);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: alloc */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    if (xp_charge_nested_build(ctx, item) < 0) {
        PyMem_Free(text);
        return -1;
    }
    result_string(out, text, len);
    *borrowed = 0;
    return 0;
}

double attribute_number(xp_ctx *ctx, const th_node_attr *attribute) {
    if (attribute->value == NULL || attribute->value_len < 128) {
        return parse_number(attribute->value, attribute->value == NULL ? 0 : attribute->value_len);
    }
    xp_caches *caches = caches_get(ctx->caches);
    if (caches == NULL) {                                            /* GCOVR_EXCL_BR_LINE: optional cache allocation */
        return parse_number(attribute->value, attribute->value_len); /* GCOVR_EXCL_LINE */
    }
    if (caches->numbers == NULL) {
        caches->numbers = PyMem_Calloc(256, sizeof(*caches->numbers));
        if (caches->numbers == NULL) { /* GCOVR_EXCL_BR_LINE: optional cache allocation */
            return parse_number(attribute->value, attribute->value_len); /* GCOVR_EXCL_LINE */
        }
    }
    uint64_t version = th_tree_attr_version(ctx->tree);
    if (caches->numbers_tree != ctx->tree || caches->numbers_version != version) {
        memset(caches->numbers, 0, 256 * sizeof(*caches->numbers));
        caches->numbers_tree = ctx->tree;
        caches->numbers_version = version;
    }
    size_t slot = (((uintptr_t)attribute->value >> 4) ^ (size_t)attribute->value_len) & 255;
    if (caches->numbers[slot].source != attribute->value ||
        caches->numbers[slot].length != attribute->value_len) { /* GCOVR_EXCL_BR_LINE: length fixed until edit */
        caches->numbers[slot].source = attribute->value;
        caches->numbers[slot].length = attribute->value_len;
        caches->numbers[slot].number = parse_number(attribute->value, attribute->value_len);
    }
    return caches->numbers[slot].number;
}

static int compare_equal_sets(xp_ctx *ctx, const xp_nodeset *left, const xp_nodeset *right, int *result);
static int compare_unequal_sets(xp_ctx *ctx, const xp_nodeset *left, const xp_nodeset *right, int *result);
static int compare_ordered_sets(xp_ctx *ctx, int op, const xp_nodeset *left, const xp_nodeset *right, int *result);

static int compare(xp_ctx *ctx, int op, xp_result *first, xp_result *second, int *result) {
    struct th_tree *tree = ctx->tree;
    int a_ns = first->kind == XP_NODESET;
    int b_ns = second->kind == XP_NODESET;
    if (!a_ns && !b_ns) {
        *result = cmp_scalar(tree, op, first, second);
        return 0;
    }
    /* first node-set compared with first boolean uses the node-set's own boolean value */
    if ((a_ns && second->kind == XP_BOOLEAN) || (b_ns && first->kind == XP_BOOLEAN)) {
        *result = cmp_scalar(tree, op, first, second);
        return 0;
    }
    xp_nodeset *left = a_ns ? &first->nodes : NULL;
    xp_nodeset *right = b_ns ? &second->nodes : NULL;
    *result = 0;
    if (a_ns && b_ns) {
        if (op == XN_EQ && left->len >= 16 && right->len >= 16) {
            return compare_equal_sets(ctx, left, right, result);
        }
        if (op == XN_NE && left->len > 0 && right->len > 0) {
            return compare_unequal_sets(ctx, left, right, result);
        }
        if (op != XN_EQ && op != XN_NE && left->len > 0 && right->len > 0) {
            return compare_ordered_sets(ctx, op, left, right, result);
        }
        for (Py_ssize_t index = 0; index < left->len && !*result; index++) {
            xp_result si;
            int borrowed_left;
            if (item_as_string(ctx, left->items[index], &si, &borrowed_left) < 0) {
                return -1;
            }
            for (Py_ssize_t inner_index = 0; inner_index < right->len && !*result; inner_index++) {
                xp_result sj;
                int borrowed_right;
                if (item_as_string(ctx, right->items[inner_index], &sj, &borrowed_right) < 0) {
                    if (!borrowed_left) {
                        xp_result_free(&si);
                    }
                    return -1;
                }
                *result = cmp_scalar(tree, op, &si, &sj);
                if (!borrowed_right) {
                    xp_result_free(&sj);
                }
            }
            if (!borrowed_left) {
                xp_result_free(&si);
            }
        }
        return 0;
    }
    xp_nodeset *ns = a_ns ? left : right;
    xp_result *other = a_ns ? second : first;
    for (Py_ssize_t index = 0; index < ns->len && !*result; index++) {
        if (xp_is_attribute(ns->items[index].attr) && (other->kind == XP_NUMBER || (op != XN_EQ && op != XN_NE))) {
            xp_result value = {.kind = XP_NUMBER,
                               .number = attribute_number(ctx, xp_item_attribute(tree, ns->items[index]))};
            *result = a_ns ? cmp_scalar(tree, op, &value, other) : cmp_scalar(tree, op, other, &value);
            continue;
        }
        xp_result si;
        int borrowed;
        if (item_as_string(ctx, ns->items[index], &si, &borrowed) < 0) {
            return -1;
        }
        *result = a_ns ? cmp_scalar(tree, op, &si, other) : cmp_scalar(tree, op, other, &si);
        if (!borrowed) {
            xp_result_free(&si);
        }
    }
    return 0;
}

static PyObject *comparison_string(xp_ctx *ctx, xp_item item);

typedef struct {
    Py_hash_t hash;
    Py_ssize_t next;
} xp_hash_member;

static int compare_equal_sets(xp_ctx *ctx, const xp_nodeset *left, const xp_nodeset *right, int *result) {
    if (left->items[0].node == right->items[0].node && left->items[0].attr == right->items[0].attr) {
        *result = 1;
        return 0;
    }
    PyObject *first = comparison_string(ctx, left->items[0]);
    if (first == NULL) { /* GCOVR_EXCL_BR_LINE: budget exhaustion at the first member needs earlier work */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    size_t capacity = 32;
    while (capacity < (size_t)right->len * 2) {
        capacity *= 2;
    }
    Py_ssize_t *buckets = PyMem_Calloc(capacity, sizeof(*buckets));
    xp_hash_member *members = PyMem_Calloc((size_t)right->len, sizeof(*members));
    if (buckets == NULL || members == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyMem_Free(buckets);                  /* GCOVR_EXCL_LINE */
        PyMem_Free(members);                  /* GCOVR_EXCL_LINE */
        Py_DECREF(first);                     /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();                     /* GCOVR_EXCL_LINE */
        return -1;                            /* GCOVR_EXCL_LINE */
    }
    int rc = 0;
    for (Py_ssize_t index = 0; index < right->len; index++) {
        PyObject *text = comparison_string(ctx, right->items[index]);
        if (text == NULL) { /* GCOVR_EXCL_BR_LINE: budget exhaustion at this member needs earlier work */
            rc = -1;        /* GCOVR_EXCL_LINE */
            break;          /* GCOVR_EXCL_LINE */
        }
        *result = PyObject_RichCompareBool(first, text, Py_EQ);
        if (*result) {
            Py_DECREF(text);
            break;
        }
        Py_hash_t hash = PyObject_Hash(text);
        Py_DECREF(text);
        if (hash == -1 && PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: built-in string hash cannot fail */
            rc = -1;                          /* GCOVR_EXCL_LINE */
            break;                            /* GCOVR_EXCL_LINE */
        }
        size_t slot = (size_t)hash & (capacity - 1);
        members[index] = (xp_hash_member){hash, buckets[slot]};
        buckets[slot] = index + 1;
    }
    Py_DECREF(first);
    if (rc == 0) { /* GCOVR_EXCL_BR_LINE: only an allocation failure or the excluded slot interrupts this loop */
        for (Py_ssize_t index = 1; index < left->len && !*result; index++) {
            PyObject *text = comparison_string(ctx, left->items[index]);
            if (text == NULL) {
                rc = -1;
                break;
            }
            Py_hash_t hash = PyObject_Hash(text);
            if (hash == -1 && PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: built-in string hash cannot fail */
                Py_DECREF(text);                  /* GCOVR_EXCL_LINE */
                rc = -1;                          /* GCOVR_EXCL_LINE */
                break;                            /* GCOVR_EXCL_LINE */
            }
            for (Py_ssize_t candidate = buckets[(size_t)hash & (capacity - 1)]; candidate != 0;
                 candidate = members[candidate - 1].next) {
                if (members[candidate - 1].hash != hash) {
                    continue;
                }
                PyObject *other = comparison_string(ctx, right->items[candidate - 1]);
                if (other == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    rc = -1;         /* GCOVR_EXCL_LINE */
                    break;           /* GCOVR_EXCL_LINE */
                }
                *result = PyObject_RichCompareBool(text, other, Py_EQ);
                Py_DECREF(other);
                if (*result != 0) { /* GCOVR_EXCL_BR_LINE: distinct exact Unicode hash collisions cannot be forced */
                    /* GCOVR_EXCL_BR_START: exact Unicode comparison cannot fail */
                    if (*result < 0) {
                        rc = -1; /* GCOVR_EXCL_LINE */
                    }
                    /* GCOVR_EXCL_BR_STOP */
                    break;
                }
            }
            Py_DECREF(text);
            if (rc < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                break;    /* GCOVR_EXCL_LINE */
            }
        }
    }
    PyMem_Free(buckets);
    PyMem_Free(members);
    return rc;
}

static PyObject *comparison_string(xp_ctx *ctx, xp_item item) {
    if (xp_is_attribute(item.attr)) {
        const th_node_attr *attribute = xp_item_attribute(ctx->tree, item);
        return PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, attribute->value,
                                         attribute->value == NULL ? 0 : attribute->value_len);
    }
    Py_ssize_t len;
    Py_UCS4 *text = item_string(ctx->tree, item, &len);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;    /* GCOVR_EXCL_LINE: allocation failure */
    }
    if (xp_charge_nested_build(ctx, item) < 0) {
        PyMem_Free(text);
        return NULL;
    }
    PyObject *value = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, text, len);
    PyMem_Free(text);
    return value;
}

/* Inequality is existential too: it is false only when both nonempty sets contain one shared value. */
static int compare_unequal_sets(xp_ctx *ctx, const xp_nodeset *left, const xp_nodeset *right, int *result) {
    xp_result first;
    int borrowed_first;
    /* GCOVR_EXCL_BR_START: budget exhaustion at the first member needs earlier work */
    if (item_as_string(ctx, left->items[0], &first, &borrowed_first) < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    const xp_nodeset *sets[] = {right, left};
    int rc = 0;
    for (size_t side = 0; side < 2 && !*result; side++) {
        for (Py_ssize_t index = (Py_ssize_t)side; index < sets[side]->len && !*result; index++) {
            xp_result next;
            int borrowed_next;
            const int converted = item_as_string(ctx, sets[side]->items[index], &next, &borrowed_next);
            if (converted < 0) {
                rc = -1;
                break;
            }
            *result = cmp_scalar(ctx->tree, XN_NE, &first, &next);
            if (!borrowed_next) {
                xp_result_free(&next);
            }
        }
        if (rc < 0) {
            break;
        }
    }
    if (!borrowed_first) {
        xp_result_free(&first);
    }
    return rc;
}

static int comparison_number(xp_ctx *ctx, xp_item item, double *number);
static int comparison_fold(double *value, double number, int minimum);

static TH_NOINLINE int compare_ordered_sets(xp_ctx *ctx, int op, const xp_nodeset *left, const xp_nodeset *right,
                                            int *result) {
    struct th_tree *tree = ctx->tree;
    const int less = op == XN_LT || op == XN_LE;
    xp_result first = {.kind = XP_NUMBER, .number = NAN};
    xp_result second = {.kind = XP_NUMBER, .number = NAN};
    for (Py_ssize_t index = 0; index < left->len || index < right->len; index++) {
        if (index < left->len) {
            double number;
            if (comparison_number(ctx, left->items[index], &number) < 0) {
                return -1;
            }
            if (comparison_fold(&first.number, number, less) && cmp_scalar(tree, op, &first, &second)) {
                *result = 1;
                return 0;
            }
        }
        if (index < right->len) {
            double number;
            const int right_rc = comparison_number(ctx, right->items[index], &number);
            if (right_rc < 0) { /* GCOVR_EXCL_BR_LINE: budget exhaustion at this member needs earlier work */
                return -1;      /* GCOVR_EXCL_LINE */
            }
            if (comparison_fold(&second.number, number, !less) && cmp_scalar(tree, op, &first, &second)) {
                *result = 1;
                return 0;
            }
        }
    }
    *result = 0;
    return 0;
}

static int comparison_number(xp_ctx *ctx, xp_item item, double *number) {
    struct th_tree *tree = ctx->tree;
    if (xp_is_attribute(item.attr)) {
        *number = attribute_number(ctx, xp_item_attribute(tree, item));
        return 0;
    }
    Py_ssize_t len;
    Py_UCS4 *text = item_string(ctx->tree, item, &len);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;      /* GCOVR_EXCL_LINE: allocation failure */
    }
    if (xp_charge_nested_build(ctx, item) < 0) {
        PyMem_Free(text);
        return -1;
    }
    *number = parse_number(text, len);
    PyMem_Free(text);
    return 0;
}

/* Fold number into the running extreme of one side: its minimum when minimum is set, else its maximum. A NaN extreme
   (no number yet) takes the next number, and a NaN number never displaces one. Returns 1 when the extreme moved. */
static int comparison_fold(double *value, double number, int minimum) {
    const int missing = isnan(*value); /* GCOVR_EXCL_BR_LINE: dead type-dispatch arm of the isnan macro */
    if (!missing && !(minimum ? number < *value : number > *value)) {
        return 0;
    }
    *value = number;
    return 1;
}

/* Where target's item at left falls against source's item at right, as item_order answers, from ranks once the walks
   run out of budget or the items lie in separate trees; 3 on allocation failure. Out of line, as item_cmp was: inlined
   into the union that eval_expr_inner inlines, it grew that function until LTO spilled one more register on every
   evaluation. */
static TH_NOINLINE int union_order(xp_caches **caches, const xp_nodeset *target, const xp_nodeset *source,
                                   Py_ssize_t left, Py_ssize_t right, Py_ssize_t *budget, ranked_item **ranked) {
    if (*ranked == NULL) {
        int precedes = item_order(caches, &target->items[left], &source->items[right], budget);
        if (precedes != XP_ORDER_UNKNOWN) {
            return precedes;
        }
        *ranked = rank_sets(caches, target, source);
        if (*ranked == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return 3;          /* GCOVR_EXCL_LINE */
        }
    }
    return ranked_order(&(*ranked)[left], &(*ranked)[target->len + right]);
}

static int nodeset_union(xp_caches **caches, xp_nodeset *target, xp_nodeset *source, int defer) {
    if (defer || target->snapshots || source->snapshots) {
        for (Py_ssize_t index = 0; index < source->len; index++) {
            TH_WORK_STEP();
            int rc = ns_push(target, source->items[index].node, source->items[index].attr);
            if (rc < 0) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1; /* GCOVR_EXCL_LINE */
            }
        }
        xp_nodeset_free(source);
        return defer ? 0 : sort_unique(caches, target);
    }
    if (sort_unique(caches, target) < 0 || sort_unique(caches, source) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
        return -1;                                                            /* GCOVR_EXCL_LINE */
    }
    xp_nodeset merged = {0};
    ranked_item *ranked = NULL;
    Py_ssize_t budget = xp_order_budget(target->len + source->len);
    Py_ssize_t left = 0;
    Py_ssize_t right = 0;
    while (left < target->len || right < source->len) {
        const xp_item *item;
        if (left == target->len) {
            item = &source->items[right++];
        } else if (right == source->len) {
            item = &target->items[left++];
        } else {
            int precedes = union_order(caches, target, source, left, right, &budget, &ranked);
            if (precedes == 3) {          /* GCOVR_EXCL_BR_LINE: allocation failure */
                xp_nodeset_free(&merged); /* GCOVR_EXCL_LINE */
                return -1;                /* GCOVR_EXCL_LINE */
            }
            item = precedes <= 0 ? &target->items[left++] : &source->items[right];
            right += precedes >= 0;
        }
        if (ns_append(&merged, item->node, item->attr) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(ranked);                               /* GCOVR_EXCL_LINE: allocation failure */
            xp_nodeset_free(&merged);                         /* GCOVR_EXCL_LINE: allocation failure */
            return -1;                                        /* GCOVR_EXCL_LINE: allocation failure */
        }
    }
    charge_order((size_t)(xp_order_budget(target->len + source->len) - budget) * XP_NODE_EIGHTHS);
    PyMem_Free(ranked);
    xp_nodeset_free(target);
    xp_nodeset_free(source);
    *target = merged;
    return 0;
}

/* Deep-copy a bound variable's value so the reference owns its result. A node-set
   binding (an Element or an iterable of Elements from the caller) is copied and
   normalized to document order without duplicates, the canonical node-set form the
   rest of the evaluator assumes. */
/* Out of line: inlined, the sort's failure exit reshaped the variable lookup in eval_expr_inner and cost every string
   or number variable reference a few instructions. */
static TH_NOINLINE int copy_nodes(xp_ctx *ctx, const xp_nodeset *src, xp_nodeset *dst) {
    dst->items = PyMem_Malloc((size_t)src->len * sizeof(xp_item));
    if (dst->items == NULL) { /* GCOVR_EXCL_BR_LINE: alloc */
        return -1;            /* GCOVR_EXCL_LINE */
    }
    memcpy(dst->items, src->items, (size_t)src->len * sizeof(xp_item));
    dst->len = src->len;
    dst->cap = src->len;
    if (sort_unique(ctx->caches, dst) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        xp_nodeset_free(dst);                /* GCOVR_EXCL_LINE */
        return -1;                           /* GCOVR_EXCL_LINE */
    }
    return 0;
}

static int copy_result(xp_ctx *ctx, const xp_result *src, xp_result *dst) {
    memset(dst, 0, sizeof(*dst));
    dst->kind = src->kind;
    if (src->kind == XP_STRING) {
        dst->string = ucs4_dup(src->string, src->string_len);
        if (dst->string == NULL) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;             /* GCOVR_EXCL_LINE */
        }
        dst->string_len = src->string_len;
    } else if (src->kind == XP_NUMBER) {
        dst->number = src->number;
    } else if (src->kind == XP_NODESET) {
        if (src->nodes.len > 0) {
            return copy_nodes(ctx, &src->nodes, &dst->nodes);
        }
    } else {
        dst->boolean = src->boolean;
    }
    return 0;
}

/* The parser builds `a | b | c` as a left-leaning spine of XN_UNION nodes. Walking that spine here, instead of
   recursing into eval_expr once per operand, keeps a long selector list from counting against XP_MAX_DEPTH, while
   the operands still evaluate left to right as before. */
static int eval_union(const xp_program *prog, const xn *expr, xp_ctx *ctx, xp_result *out, int exists) {
    size_t count = 1;
    int32_t leftmost = expr->first;
    while (prog->nodes[leftmost].kind == XN_UNION) {
        leftmost = prog->nodes[leftmost].first;
        count++;
    }
    int32_t *operands = PyMem_Malloc(count * sizeof(int32_t));
    if (operands == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return -1;          /* GCOVR_EXCL_LINE */
    }
    const xn *node = expr;
    for (size_t index = count; index > 0; index--) {
        operands[index - 1] = node->second;
        node = &prog->nodes[node->first];
    }
    xp_result left;
    int rc = eval_guarded(prog, leftmost, ctx, &left, exists);
    if (rc == 0 && exists && left.kind == XP_NODESET && left.nodes.len > 0) {
        PyMem_Free(operands);
        *out = left;
        return 0;
    }
    xp_nodeset pending = {0};
    int collect = ctx->live != NULL && count > 1;
    xp_live_frame frame = {.results = &left, .result_count = 1, .append = &pending};
    xp_live_enter(ctx, &frame);
    Py_ssize_t deferred = 0;
    for (size_t index = 0; rc == 0 && index < count; index++) {
        xp_result right;
        rc = eval_guarded(prog, operands[index], ctx, &right, exists);
        if (rc < 0) {
            xp_result_free(&left);
            break;
        }
        if (left.kind != XP_NODESET || right.kind != XP_NODESET) {
            xp_result_free(&left);
            xp_result_free(&right);
            *ctx->feature = "a union of non-node-sets";
            rc = -4;
            break;
        }
        if (exists && right.nodes.len > 0) {
            xp_result_free(&left);
            left = right;
            break;
        }
        int defer = 0;
        xp_nodeset *source = &right.nodes;
        if (collect) {
            /* A large operand merges in one linear pass; batching it with others would sort it instead. */
            int small = 8 * right.nodes.len <= left.nodes.len;
            if (small || pending.len > 0) {
                for (Py_ssize_t item = 0; item < right.nodes.len; item++) {
                    TH_WORK_STEP();
                    xp_item next = right.nodes.items[item];
                    if (ns_push(&pending, next.node, next.attr) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                        xp_result_free(&left);                         /* GCOVR_EXCL_LINE */
                        xp_result_free(&right);                        /* GCOVR_EXCL_LINE */
                        rc = -1;                                       /* GCOVR_EXCL_LINE */
                        goto done;                                     /* GCOVR_EXCL_LINE */
                    }
                }
                xp_result_free(&right);
                if (small && index + 1 < count && pending.len <= left.nodes.len) {
                    continue;
                }
                source = &pending;
            }
            /* A merge reorders the pinned prefix. The next callback needs a fresh frame. */
            xp_live_leave(ctx, &frame);
            xp_live_enter(ctx, &frame);
        } else {
            /* Defer only operands small next to the last unique set, and merge once pending items exceed that set,
               even when every operand overlaps. A large operand merges in one linear pass, where deferring it costs
               a sort. */
            Py_ssize_t merged = left.nodes.len - deferred;
            defer = index + 1 < count && 8 * right.nodes.len <= merged && deferred + right.nodes.len <= merged;
            deferred = defer ? deferred + right.nodes.len : 0;
        }
        rc = nodeset_union(ctx->caches, &left.nodes, source, defer);
        if (rc < 0) {               /* GCOVR_EXCL_BR_LINE: allocation failure */
            xp_result_free(&left);  /* GCOVR_EXCL_LINE */
            xp_result_free(&right); /* GCOVR_EXCL_LINE: allocation failure */
            break;                  /* GCOVR_EXCL_LINE */
        }
    }
done:
    xp_live_leave(ctx, &frame);
    PyMem_Free(operands);
    xp_nodeset_free(&pending);
    if (rc == 0) {
        *out = left;
    }
    return rc;
}

/* The parser builds `a and b and c`, and likewise `or`, as a left-leaning spine of one operator, as it does a union.
   Walking that spine instead of recursing once per operator keeps a long chain, such as the one css_to_xpath writes
   for a compound selector, from counting against XP_MAX_DEPTH. The operands still evaluate left to right and stop at
   the first one that decides the result. */
static int eval_logical(const xp_program *prog, const xn *expr, xp_ctx *ctx, xp_result *out) {
    size_t count = 1;
    int32_t leftmost = expr->first;
    while (prog->nodes[leftmost].kind == expr->kind) {
        leftmost = prog->nodes[leftmost].first;
        count++;
    }
    int32_t *operands = PyMem_Malloc((count + 1) * sizeof(int32_t));
    if (operands == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return -1;          /* GCOVR_EXCL_LINE */
    }
    operands[0] = leftmost;
    const xn *node = expr;
    for (size_t index = count; index > 0; index--) {
        operands[index] = node->second;
        node = &prog->nodes[node->first];
    }
    int decisive = expr->kind == XN_OR;
    int value = !decisive;
    int rc = 0;
    for (size_t index = 0; index <= count; index++) {
        xp_result operand;
        rc = eval_condition(prog, operands[index], ctx, &operand);
        if (rc < 0) {
            break;
        }
        int truth = to_boolean(ctx->tree, &operand);
        xp_result_free(&operand);
        if (truth == decisive) {
            value = decisive;
            break;
        }
    }
    PyMem_Free(operands);
    if (rc == 0) {
        result_bool(out, value);
    }
    return rc;
}

static int eval_expr_inner(const xp_program *prog, int32_t idx, xp_ctx *ctx, xp_result *out, int exists) {
    const xn *expr = &prog->nodes[idx];
    if (expr->kept && ctx->computing != idx + 1) {
        return eval_kept(prog, idx, ctx, out, exists);
    }
    switch (expr->kind) {
    case XN_NUM:
        result_number(out, expr->num);
        return 0;
    case XN_LIT: {
        /* Copied here rather than through ucs4_dup: reading the literal from expr after the allocation keeps its
           pointer and length out of registers that this path would otherwise have to save. */
        Py_UCS4 *text = PyMem_Malloc((size_t)expr->str_len * sizeof(Py_UCS4));
        if (text == NULL) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;      /* GCOVR_EXCL_LINE */
        }
        if (expr->str_len) {
            memcpy(text, expr->str, (size_t)expr->str_len * sizeof(Py_UCS4));
        }
        result_string(out, text, expr->str_len);
        return 0;
    }
    case XN_VAR: {
        const xp_binding *binding = xp_binding_find(ctx->vars, expr->str, expr->str_len);
        if (binding != NULL) {
            ctx->root->mixed |= binding->value.kind == XP_NODESET;
            return copy_result(ctx, &binding->value, out);
        }
        *ctx->feature = "a reference to an unbound variable";
        return -3;
    }
    case XN_PATH: {
        xp_nodeset ns = {0};
        int rc = eval_path(prog, idx, ctx, &ns, exists);
        if (rc < 0) {
            return rc;
        }
        memset(out, 0, sizeof(*out));
        out->kind = XP_NODESET;
        out->nodes = ns;
        return 0;
    }
    case XN_FILTER: {
        xp_result primary;
        int rc = eval_expr(prog, expr->first, ctx, &primary);
        if (rc < 0) {
            return rc;
        }
        if (primary.kind != XP_NODESET) {
            xp_result_free(&primary);
            *ctx->feature = "a predicate on a non-node-set";
            return -4;
        }
        rc = sort_unique(ctx->caches, &primary.nodes);
        if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            xp_live_frame frame;
            if (ctx->live != NULL) {
                frame = (xp_live_frame){.results = &primary, .result_count = 1};
                xp_live_enter(ctx, &frame);
            }
            rc = apply_predicates(prog, expr->second, -1, ctx, &primary.nodes, XP_PREDICATE_DEPTH);
            xp_live_leave(ctx, &frame);
        }
        if (rc < 0) {
            xp_result_free(&primary);
            return rc;
        }
        *out = primary;
        return 0;
    }
    case XN_UNION:
        return eval_union(prog, expr, ctx, out, exists);
    case XN_OR:
    case XN_AND:
        return eval_logical(prog, expr, ctx, out);
    case XN_NEG: {
        xp_result left;
        int rc = eval_expr(prog, expr->first, ctx, &left);
        if (rc < 0) {
            return rc;
        }
        result_number(out, -to_number(ctx->tree, &left));
        xp_result_free(&left);
        return 0;
    }
    case XN_FUNC:
        return eval_function(prog, idx, ctx, out);
    default: { /* the comparison and arithmetic binary operators */
        xp_result left;
        xp_result right;
        int rc = eval_expr(prog, expr->first, ctx, &left);
        if (rc < 0) {
            return rc;
        }
        xp_live_frame frame;
        if (ctx->live != NULL) {
            frame = (xp_live_frame){.results = &left, .result_count = 1};
            xp_live_enter(ctx, &frame);
        }
        rc = eval_expr(prog, expr->second, ctx, &right);
        xp_live_leave(ctx, &frame);
        if (rc < 0) {
            xp_result_free(&left);
            return rc;
        }
        if (expr->kind <= XN_GE) { /* the default case holds only the comparison and arithmetic operators */
            int cmp = 0;
            xp_live_frame comparison = {
                .sets = {left.kind == XP_NODESET ? &left.nodes : NULL, right.kind == XP_NODESET ? &right.nodes : NULL}};
            xp_live_enter(ctx, &comparison);
            rc = xp_before_python(ctx);
            if (rc == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                rc = compare(ctx, expr->kind, &left, &right, &cmp);
            }
            xp_live_leave(ctx, &comparison);
            if (rc == 0) {
                result_bool(out, cmp);
            }
        } else {
            double left_value = to_number(ctx->tree, &left);
            double right_value = to_number(ctx->tree, &right);
            double value = expr->kind == XN_ADD   ? left_value + right_value
                           : expr->kind == XN_SUB ? left_value - right_value
                           : expr->kind == XN_MUL ? left_value * right_value
                           : expr->kind == XN_DIV ? left_value / right_value
                                                  : fmod(left_value, right_value);
            result_number(out, value);
        }
        xp_result_free(&left);
        xp_result_free(&right);
        return rc;
    }
    }
}

TH_NOINLINE int xp_too_deep(int depth) {
#ifdef TH_STACK_FLOOR
    return depth >= XP_MAX_DEPTH || TH_FRAME_ADDRESS() < th_stack_floor();
#else
    return depth >= XP_MAX_DEPTH;
#endif
}

/* Guard every recursive descent with a depth cap so a long operator spine or a deeply
   nested group raises past the bound instead of overflowing the C stack (issue #421). */
int eval_guarded(const xp_program *prog, int32_t idx, xp_ctx *ctx, xp_result *out, int exists) {
    if (ctx->depth >= XP_STACK_CHECK_DEPTH && xp_too_deep(ctx->depth)) {
        *ctx->feature = "an expression nested too deeply";
        return -5;
    }
#ifdef XP_OPERATION_LIMIT
    if (xp_charge(ctx, 1) < 0) { /* GCOVR_EXCL_BR_LINE: 100m-step release limit */
        return -3;               /* GCOVR_EXCL_LINE */
    }
#endif
    ctx->depth++;
    int rc;
    if (ctx->live == NULL) {
        rc = eval_expr_inner(prog, idx, ctx, out, exists);
    } else {
        xp_live_frame frame = {.node = ctx->node};
        xp_live_enter(ctx, &frame);
        rc = eval_expr_inner(prog, idx, ctx, out, exists);
        xp_live_leave(ctx, &frame);
    }
    ctx->depth--;
    return rc;
}

/* eval_guarded with the caller's frame charged in the same check and update, so a function call or a path base pays
   no instruction of its own for it. Out of line: inlined into eval_function, it grew the LTO unit enough to stop an
   unrelated inline in the selector matcher. */
TH_NOINLINE int eval_held(const xp_program *prog, int32_t idx, xp_ctx *ctx, xp_result *out, int exists) {
    if (ctx->depth + XP_HELD_DEPTH >= XP_STACK_CHECK_DEPTH && xp_too_deep(ctx->depth + XP_HELD_DEPTH)) {
        *ctx->feature = "an expression nested too deeply";
        return -5;
    }
#ifdef XP_OPERATION_LIMIT
    if (xp_charge(ctx, 1) < 0) { /* GCOVR_EXCL_BR_LINE: 100m-step release limit */
        return -3;               /* GCOVR_EXCL_LINE */
    }
#endif
    ctx->depth += 1 + XP_HELD_DEPTH;
    int rc;
    if (ctx->live == NULL) {
        rc = eval_expr_inner(prog, idx, ctx, out, exists);
    } else {
        xp_live_frame frame = {.node = ctx->node};
        xp_live_enter(ctx, &frame);
        rc = eval_expr_inner(prog, idx, ctx, out, exists);
        xp_live_leave(ctx, &frame);
    }
    ctx->depth -= 1 + XP_HELD_DEPTH;
    return rc;
}

/* Out of line, and only called on caches that exist: inlined, it made LTO stop inlining xp_eval_at into the XSLT
   callers, which cost 6.4% on the transform-key benchmark. */
static TH_NOINLINE void xp_caches_free(xp_caches *caches) {
    xr_cache_clear(&caches->regex);
    PyMem_Free(caches->numbers);
    PyMem_Free(caches->positions.entries);
    PyMem_Free(caches->roots.entries);
    PyMem_Free(caches->ranks.entries);
    PyMem_Free(caches->rank_roots.entries);
    tree_orders_free(caches->trees);
    PyMem_Free(caches->indexes.entries);
    PyMem_Free(caches->walk_counted.entries);
    PyMem_Free(caches->walks.entries);
    PyMem_Free(caches->canonical_steps);
    PyMem_Free(caches->verdicts);
    kept_free(caches);
    xp_lang_memo_free(caches->langs);
    for (xp_index *index = caches->index; index != NULL;) {
        xp_index *next = index->next;
        xp_index_free(index);
        index = next;
    }
    name_memo_clear(&caches->names);
    PyMem_Free(caches);
}

void xp_shared_caches_free(xp_caches *caches) {
    if (caches != NULL) {
        xp_caches_free(caches);
    }
}

static void xp_caches_clear_transient(xp_caches *caches) {
    xr_cache_clear(&caches->regex);
    caches->regex = (xr_cache){0};
    PyMem_Free(caches->positions.entries);
    caches->positions = (addr_map){0};
    /* The next evaluation may run on another tree, and this one may be freed before it. */
    caches->watched = NULL;
    PyMem_Free(caches->roots.entries);
    caches->roots = (addr_map){0};
    if (caches->trees != NULL) {
        PyMem_Free(caches->trees->orders.entries);
        caches->trees->orders = (addr_map){0};
    }
    PyMem_Free(caches->walks.entries);
    caches->walks = (walk_map){.memo_bytes = &caches->memo_bytes, .memo_limit = &caches->memo_limit};
    caches->memo_bytes = 0;
    caches->memo_limit = XP_MEMO_BYTE_LIMIT;
    caches->overlap_spent = 0;
    caches->gather_repeated = 0;
    caches->numbers_tree = NULL;
    /* The step numbers index the program just evaluated; the next evaluation may run another. */
    PyMem_Free(caches->canonical_steps);
    caches->canonical_steps = NULL;
    caches->walk_node_bytes = 0;
    /* Verdicts are keyed by this program's expression numbers and by nodes the caller may free before the next one. */
    PyMem_Free(caches->verdicts);
    caches->verdicts = NULL;
    caches->verdict_capacity = 0;
    caches->verdict_count = 0;
    kept_free(caches);
    xp_lang_memo_free(caches->langs);
    caches->langs = NULL;
    PyMem_Free(caches->indexes.entries);
    caches->indexes = (addr_map){0};
    for (xp_index *index = caches->index; index != NULL;) {
        xp_index *next = index->next;
        xp_index_free(index);
        index = next;
    }
    caches->index = NULL;
    caches->counted_descendants = 0;
    PyMem_Free(caches->walk_counted.entries);
    caches->walk_counted = (addr_map){0};
    caches->tree_counted = 0;
    name_memo_clear(&caches->names);
    caches->names = (xp_name_memo){0};
}

/* xp_eval_at, xp_eval_condition_at and xp_eval_object: one top-level evaluation, with exists set when the caller only
   converts the value to a boolean, and want_object when it turns the value into a Python object. */
static int eval_at(const xp_program *prog, struct th_tree *tree, const xp_item *context, struct th_node *known_root,
                   Py_ssize_t pos, Py_ssize_t size, const xp_bindings *vars, const xp_namespaces *namespaces,
                   xp_extension_fn extension, void *extension_ctx, xp_lang_memo **langs, xp_id_cache *ids,
                   xp_caches **shared_caches, xp_result *out, const char **feature, int exists, int want_object,
                   xp_name_memo **names) {
    if (namespaces == NULL && prog->bound.len > 0) {
        namespaces = &prog->bound;
    }
    xp_caches *caches = NULL;
    if (shared_caches != NULL) {
        /* an evaluation nested in this one, such as a key() build, takes caches of its own: sharing these, it would
           clear the allowances this one still holds, and this one would overwrite the caches it leaves */
        caches = *shared_caches;
        *shared_caches = NULL;
    }
#ifdef XP_OPERATION_LIMIT
    size_t operations = 0;
#endif
    xp_root root = {known_root, 0, known_root != NULL, ids, {NULL, NULL}, want_object, 0, 0, 0};
    xp_ctx ctx = {
        tree,        context->node, context->attr, pos,  size, feature, vars, namespaces, extension, extension_ctx,
        0,           &caches,       NULL,          NULL, NULL, NULL,    0,    0,          &root,     langs,
#ifdef XP_OPERATION_LIMIT
        &operations,
#endif
        names,
    };
    xp_string_scope strings = {.operations = ctx.operations};
    xp_string_scope *outer = string_scope_enter(&strings);
    int rc = eval_guarded(prog, prog->root, &ctx, out, exists);
    string_scope_leave(&strings, outer);
    if (shared_caches != NULL) {
        if (caches == NULL) {
            caches = *shared_caches;
        } else if (*shared_caches != NULL) {
            xp_caches_free(*shared_caches);
        }
        *shared_caches = caches;
        if (caches != NULL) {
            xp_caches_clear_transient(caches);
        }
    } else if (caches != NULL) {
        xp_caches_free(caches);
    }
    if (root.own.index != NULL) {
        xp_id_cache_clear(&root.own);
    }
    return rc;
}

int xp_eval_at(const xp_program *prog, struct th_tree *tree, const xp_item *context, struct th_node *known_root,
               Py_ssize_t pos, Py_ssize_t size, const xp_bindings *vars, const xp_namespaces *namespaces,
               xp_extension_fn extension, void *extension_ctx, xp_lang_memo **langs, xp_id_cache *ids,
               xp_caches **shared_caches, xp_result *out, const char **feature, xp_name_memo **names) {
    return eval_at(prog, tree, context, known_root, pos, size, vars, namespaces, extension, extension_ctx, langs, ids,
                   shared_caches, out, feature, 0, 0, names);
}

int xp_eval_condition_at(const xp_program *prog, struct th_tree *tree, const xp_item *context,
                         struct th_node *known_root, Py_ssize_t pos, Py_ssize_t size, const xp_bindings *vars,
                         const xp_namespaces *namespaces, xp_extension_fn extension, void *extension_ctx,
                         xp_lang_memo **langs, xp_id_cache *ids, xp_caches **shared_caches, xp_result *out,
                         const char **feature, xp_name_memo **names) {
    return eval_at(prog, tree, context, known_root, pos, size, vars, namespaces, extension, extension_ctx, langs, ids,
                   shared_caches, out, feature, 1, 0, names);
}

int xp_eval_pattern_at(const xp_program *prog, struct th_tree *tree, struct th_node *context, xp_extension_fn extension,
                       void *extension_ctx, xp_name_test_fn name_test, void *name_test_ctx, xp_result *out,
                       const char **feature) {
    xp_caches *caches = NULL;
#ifdef XP_OPERATION_LIMIT
    size_t operations = 0;
#endif
    xp_root root = {0};
    xp_ctx ctx = {
        tree,
        context,
        -1,
        1,
        1,
        feature,
        NULL,
        NULL,
        extension,
        extension_ctx,
        0,
        &caches,
        NULL,
        NULL,
        name_test,
        name_test_ctx,
        name_test == NULL,
        0,
        &root,
        NULL,
#ifdef XP_OPERATION_LIMIT
        &operations,
#endif
        NULL,
    };
    xp_string_scope strings = {.operations = ctx.operations};
    xp_string_scope *outer = string_scope_enter(&strings);
    int rc = eval_expr(prog, prog->root, &ctx, out);
    string_scope_leave(&strings, outer);
    if (caches != NULL) {
        xp_caches_free(caches);
    }
    if (root.own.index != NULL) {
        xp_id_cache_clear(&root.own);
    }
    return rc;
}

/* A walk recurses once per step of the path, so a longer one keeps the forward evaluation. */
#define XP_PATTERN_WALK_STEPS 32

/* Level n of a pattern walk stands for the path's first n steps, level 0 for the root it starts at. member records
   whether those steps select a node and within whether they select it or one of its ancestors (2 yes, 1 no, absent
   unknown). A child step whose predicate reads the position runs from the parent, once per parent: ran holds the
   parents it ran from, selected the children it selected there. */
typedef struct {
    const xn *step;
    step_match match;
    int positional;
    th_node_map member;
    th_node_map within;
    th_node_map ran;
    th_node_map selected;
} xp_walk_level;

struct xp_pattern_walk {
    const xp_program *prog;
    struct th_tree *tree;
    xp_name_test_fn name_test;
    void *name_test_ctx;
    xp_caches *caches;
    xp_root root;
#ifdef XP_OPERATION_LIMIT
    size_t operations;
#endif
    int32_t count;
    xp_walk_level levels[];
};

int xp_pattern_walks_back(const xp_program *prog) {
    const xn *path = &prog->nodes[prog->root];
    if (path->kind != XN_PATH || !path->absolute) {
        return 0;
    }
    int32_t count = 0;
    for (int32_t index = path->first; index >= 0; index = prog->nodes[index].next) {
        const xn *step = &prog->nodes[index];
        /* an attribute has no children and no descendants, so only the last step can select one */
        int fits = step->axis == AX_CHILD || (step->axis == AX_ATTRIBUTE && step->next < 0) ||
                   ((step->axis == AX_DESCENDANT || step->axis == AX_DESCENDANT_OR_SELF) &&
                    !xp_step_reads_position(prog, index));
        if (!fits || ++count > XP_PATTERN_WALK_STEPS) {
            return 0;
        }
    }
    return 1;
}

static int walk_member(const xp_program *prog, xp_pattern_walk *walk, xp_ctx *ctx, int32_t level, xp_item item);

static int walk_note(th_node_map *map, const struct th_node *node, int found) {
    if (th_node_map_insert(map, node, found + 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();                               /* GCOVR_EXCL_LINE */
        return -1;                                      /* GCOVR_EXCL_LINE */
    }
    return found;
}

/* Whether level selects node or one of its ancestors. The climb stops at the first node with an answer and records
   the answer on every node it passed, so the climbs of one walk pass each node once. */
static int walk_within(const xp_program *prog, xp_pattern_walk *walk, xp_ctx *ctx, int32_t level,
                       struct th_node *node) {
    th_node_map *known = &walk->levels[level].within;
    struct th_node *end = NULL;
    int found = 0;
    for (struct th_node *up = node; up != NULL; up = up->parent) {
        TH_WORK_STEP();
        Py_ssize_t seen = th_node_map_find(known, up);
        if (seen != 0) {
            found = seen == 2;
            end = up;
            break;
        }
        found = walk_member(prog, walk, ctx, level, (xp_item){up, -1});
        if (found != 0) {
            if (found < 0) {
                return found;
            }
            end = up->parent;
            break;
        }
    }
    for (struct th_node *up = node; up != end; up = up->parent) {
        if (walk_note(known, up, found) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                         /* GCOVR_EXCL_LINE */
        }
    }
    return found;
}

/* The nodes level's step selects from one context node, with its predicates applied in proximity order. */
static int walk_run(const xp_program *prog, const xp_walk_level *at, xp_ctx *ctx, struct th_node *from,
                    xp_nodeset *out) {
    *out = (xp_nodeset){0};
    /* the walk resolved the name test before it started, so only allocation can fail the axis walk */
    if (apply_step(out, from, at->step->axis, at->step, &at->match, ctx) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
        xp_nodeset_free(out);                                                   /* GCOVR_EXCL_LINE */
        return -1;                                                              /* GCOVR_EXCL_LINE */
    }
    int rc = at->step->first < 0
                 ? 0
                 : apply_predicates(prog, at->step->first, -1, ctx, out, XP_HELD_DEPTH + XP_PREDICATE_DEPTH);
    if (rc < 0) {
        xp_nodeset_free(out);
    }
    return rc;
}

/* Whether the attribute item is among those the last step, an attribute step, selects from its owner element. */
static int walk_attribute(const xp_program *prog, const xp_walk_level *at, xp_ctx *ctx, xp_item item) {
    xp_nodeset selected;
    int rc = walk_run(prog, at, ctx, item.node, &selected);
    if (rc < 0) {
        return rc;
    }
    int found = 0;
    for (Py_ssize_t index = 0; index < selected.len; index++) {
        found |= selected.items[index].attr == item.attr;
    }
    xp_nodeset_free(&selected);
    return found;
}

/* Whether a node that passes the step's node test and whose context the earlier steps select also passes the step's
   predicates: tested on the node alone, or for a positional child step looked up among the children the step
   selects from the parent. */
static int walk_predicates(const xp_program *prog, xp_walk_level *at, xp_ctx *ctx, struct th_node *node) {
    if (at->positional) {
        struct th_node *parent = node->parent;
        if (th_node_map_find(&at->ran, parent) == 0) {
            xp_nodeset selected;
            int rc = walk_run(prog, at, ctx, parent, &selected);
            if (rc < 0) {
                return rc;
            }
            for (Py_ssize_t index = 0; index < selected.len; index++) {
                if (walk_note(&at->selected, selected.items[index].node, 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
                    xp_nodeset_free(&selected);                                    /* GCOVR_EXCL_LINE */
                    return -1;                                                     /* GCOVR_EXCL_LINE */
                }
            }
            xp_nodeset_free(&selected);
            if (walk_note(&at->ran, parent, 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                            /* GCOVR_EXCL_LINE */
            }
        }
        return th_node_map_find(&at->selected, node) != 0;
    }
    for (int32_t pred = at->step->first; pred >= 0; pred = prog->nodes[pred].next) {
        xp_ctx pctx = *ctx;
        pctx.node = node;
        pctx.attr = -1;
        pctx.depth = ctx->depth + XP_HELD_DEPTH + XP_PREDICATE_DEPTH;
        xp_result value;
        int rc = eval_condition(prog, prog->nodes[pred].first, &pctx, &value);
        if (rc < 0) {
            return rc;
        }
        int keep = to_boolean(ctx->tree, &value);
        xp_result_free(&value);
        if (!keep) {
            return 0;
        }
    }
    return 1;
}

/* Whether the path's first level steps select item. The earlier steps are matched first, so a predicate runs only on
   the nodes the forward evaluation would run it on. */
static int walk_member(const xp_program *prog, xp_pattern_walk *walk, xp_ctx *ctx, int32_t level, xp_item item) {
    TH_WORK_STEP();
    if (level == 0) {
        return item.node == walk->root.node; /* the root carries no attribute */
    }
    xp_walk_level *at = &walk->levels[level];
    enum xp_axis axis = at->step->axis;
    if (axis == AX_ATTRIBUTE) {
        if (!xp_is_attribute(item.attr)) {
            return 0;
        }
        int found = walk_member(prog, walk, ctx, level - 1, (xp_item){item.node, -1});
        return found > 0 ? walk_attribute(prog, at, ctx, item) : found;
    }
    struct th_node *node = item.node;
    if (item.attr != -1 || (axis != AX_DESCENDANT_OR_SELF && node->parent == NULL)) {
        return 0;
    }
    Py_ssize_t seen = th_node_map_find(&at->member, node);
    if (seen != 0) {
        return seen == 2;
    }
    int found = node_test_matches(node, at->step, &at->match);
    if (found > 0) {
        if (axis == AX_CHILD) {
            found = walk_member(prog, walk, ctx, level - 1, (xp_item){node->parent, -1});
        } else {
            found = walk_within(prog, walk, ctx, level - 1, axis == AX_DESCENDANT ? node->parent : node);
        }
    }
    if (found > 0) {
        found = walk_predicates(prog, at, ctx, node);
    }
    return found < 0 ? found : walk_note(&at->member, node, found);
}

static xp_ctx walk_context(xp_pattern_walk *walk, xp_item item, xp_extension_fn extension, void *extension_ctx,
                           const char **feature) {
    return (xp_ctx){
        walk->tree,
        item.node,
        item.attr,
        1,
        1,
        feature,
        NULL,
        walk->prog->bound.len > 0 ? &walk->prog->bound : NULL,
        extension,
        extension_ctx,
        1,
        &walk->caches,
        NULL,
        NULL,
        walk->name_test,
        walk->name_test_ctx,
        0,
        0,
        &walk->root,
        NULL,
#ifdef XP_OPERATION_LIMIT
        &walk->operations,
#endif
        NULL,
    };
}

void xp_pattern_walk_free(xp_pattern_walk *walk) {
    if (walk == NULL) {
        return;
    }
    if (walk->caches != NULL) {
        xp_caches_free(walk->caches);
    }
    if (walk->root.own.index != NULL) {
        xp_id_cache_clear(&walk->root.own);
    }
    for (int32_t level = 0; level <= walk->count; level++) {
        PyMem_Free(walk->levels[level].member.entries);
        PyMem_Free(walk->levels[level].within.entries);
        PyMem_Free(walk->levels[level].ran.entries);
        PyMem_Free(walk->levels[level].selected.entries);
    }
    PyMem_Free(walk);
}

int xp_pattern_walk_start(const xp_program *prog, struct th_tree *tree, struct th_node *root, xp_name_test_fn name_test,
                          void *name_test_ctx, xp_pattern_walk **out, const char **feature) {
    const xn *path = &prog->nodes[prog->root];
    int32_t count = 0;
    for (int32_t index = path->first; index >= 0; index = prog->nodes[index].next) {
        count++;
    }
    xp_pattern_walk *walk = PyMem_Calloc(1, sizeof(*walk) + (size_t)(count + 1) * sizeof(xp_walk_level));
    if (walk == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    walk->prog = prog;
    walk->tree = tree;
    walk->name_test = name_test;
    walk->name_test_ctx = name_test_ctx;
    walk->root = (xp_root){root, 0, 1, NULL, {NULL, NULL}, 0, 0, 0, 0};
    walk->count = count;
    xp_ctx ctx = walk_context(walk, (xp_item){root, -1}, NULL, NULL, feature);
    int32_t level = 1;
    for (int32_t index = path->first; index >= 0; index = prog->nodes[index].next, level++) {
        xp_walk_level *at = &walk->levels[level];
        at->step = &prog->nodes[index];
        at->positional = xp_step_reads_position(prog, index);
        int rc = build_step_match(prog, &ctx, at->step, &at->match);
        if (rc < 0) {
            xp_pattern_walk_free(walk);
            return rc;
        }
    }
    *out = walk;
    return 0;
}

int xp_pattern_match(xp_pattern_walk *walk, xp_item item, xp_extension_fn extension, void *extension_ctx,
                     const char **feature) {
    xp_ctx ctx = walk_context(walk, item, extension, extension_ctx, feature);
    xp_string_scope strings = {.operations = ctx.operations};
    xp_string_scope *outer = string_scope_enter(&strings);
    int rc = walk_member(walk->prog, walk, &ctx, walk->count, item);
    string_scope_leave(&strings, outer);
    return rc;
}

int xp_eval_object(const xp_program *prog, struct th_tree *tree, struct th_node *context, const xp_bindings *vars,
                   const xp_namespaces *namespaces, xp_result *out, const char **feature) {
    return eval_at(prog, tree, &(xp_item){xp_text_head(context), -1}, NULL, 1, 1, vars, namespaces, NULL, NULL, NULL,
                   NULL, NULL, out, feature, 0, 1, NULL);
}

int xp_eval_snapshot(const xp_program *prog, struct th_tree *tree, struct th_node *context, const xp_bindings *vars,
                     const xp_namespaces *namespaces, xp_extension_fn extension, void *extension_ctx,
                     xp_before_python_fn before_python, xp_result *out, const char **feature) {
    xp_caches *caches = NULL;
    xp_live_registry live = {0};
#ifdef XP_OPERATION_LIMIT
    size_t operations = 0;
#endif
    xp_root root = {0};
    context = xp_text_head(context);
    xp_ctx ctx = {
        tree,        context,       -1,   1,    1, feature, vars,  namespaces, extension, extension_ctx, 0, &caches,
        &live,       before_python, NULL, NULL, 0, 0,       &root, NULL,
#ifdef XP_OPERATION_LIMIT
        &operations,
#endif
        NULL,
    };
    xp_live_frame frame = {.node = context, .vars = vars};
    xp_live_enter(&ctx, &frame);
    xp_string_scope strings = {.operations = ctx.operations};
    xp_string_scope *outer = string_scope_enter(&strings);
    int rc = eval_expr(prog, prog->root, &ctx, out);
    string_scope_leave(&strings, outer);
    if (caches != NULL) {
        xp_caches_free(caches);
    }
    if (root.own.index != NULL) {
        xp_id_cache_clear(&root.own);
    }
    return rc;
}

const xp_binding *xp_binding_find(const xp_bindings *vars, const Py_UCS4 *name, Py_ssize_t length) {
    if (vars == NULL) {
        return NULL;
    }
    Py_ssize_t index = vars->len;
    if (vars->heads != NULL) {
        index = vars->heads[th_name_hash(name, length * (Py_ssize_t)sizeof(Py_UCS4)) & vars->mask];
    }
    while (index != 0) {
        TH_WORK_STEP();
        const xp_binding *binding = &vars->items[index - 1];
        if (binding->name_len == length && memcmp(binding->name, name, (size_t)length * sizeof(Py_UCS4)) == 0) {
            return binding;
        }
        index = binding->previous;
    }
    return NULL;
}
