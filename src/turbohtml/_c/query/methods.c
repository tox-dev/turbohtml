/* The Node query-method bindings: CSS select/matches/closest, the regex text
   search, XPath evaluation and the compiled-XPath type, plus the selector- and
   XPath-cache management they share. Split out of dom/element.c (issue #478) so
   the query surface lives under query/ beside the engines it drives; the DOM
   element and mutation bindings stay in element.c. */

#include "core/node_map.h"
#include "core/vec.h"
#include "core/work_steps.h"
#include "dom/nodes.h"
#include "css/select/selector.h"

#ifndef TH_NOINLINE
#if defined(_MSC_VER)
#define TH_NOINLINE __declspec(noinline)
#elif defined(__GNUC__)
#define TH_NOINLINE __attribute__((noinline))
#else
#define TH_NOINLINE
#endif
#endif

void handle_clear_caches(HandleObject *handle) {
    handle_clear_css_cache(handle);
    for (int index = 0; index < handle->sel_cache_len; index++) {
        selector_free(handle->sel_cache[index].compiled);
        Py_DECREF(handle->sel_cache[index].key);
    }
    for (int index = 0; index < handle->xpath_cache_len; index++) {
        xp_free(handle->xpath_cache[index].prog);
        Py_DECREF(handle->xpath_cache[index].key);
    }
    if (handle->sel_cache != NULL) {
        PyMem_Free(handle->sel_cache);
    }
    if (handle->xpath_cache != NULL) {
        PyMem_Free(handle->xpath_cache);
    }
}

/* The tag atom every alternative of compiled selects as its subject (rightmost
   compound), or TH_TAG_UNKNOWN when the subjects differ or any is not a plain
   type selector. Such a selector can enumerate just that atom's index bucket. An XML
   tree files every element under TH_TAG_UNKNOWN, so its selectors never use the index. */
static uint16_t selector_subject_atom(const sel_compiled *compiled) {
    if (th_tree_is_xml(compiled->tree)) {
        return TH_TAG_UNKNOWN;
    }
    uint16_t atom = TH_TAG_UNKNOWN;
    for (int alt = 0; alt < compiled->count; alt++) {
        const sel_complex *complex = &compiled->alts[alt];
        const sel_compound *subject = &complex->compounds[complex->count - 1];
        uint16_t found = TH_TAG_UNKNOWN;
        for (int index = 0; index < subject->count; index++) {
            const sel_simple *simple = &subject->simples[index];
            if (simple->kind == 'e' && simple->tag_atom != TH_TAG_UNKNOWN) {
                found = simple->tag_atom;
                break;
            }
        }
        if (found == TH_TAG_UNKNOWN || (atom != TH_TAG_UNKNOWN && found != atom)) {
            return TH_TAG_UNKNOWN;
        }
        atom = found;
    }
    return atom;
}

/* A missing required tag rules out a match before the sibling walk. */
static uint16_t selector_left_atom(const sel_compiled *compiled) {
    if (compiled->count != 1) {
        return TH_TAG_UNKNOWN;
    }
    const sel_complex *complex = &compiled->alts[0];
    for (int compound = complex->count - 2; compound >= 0; compound--) {
        for (int index = 0; index < complex->compounds[compound].count; index++) {
            const uint16_t atom = complex->compounds[compound].simples[index].tag_atom;
            if (atom != TH_TAG_UNKNOWN) {
                return atom;
            }
        }
    }
    return TH_TAG_UNKNOWN;
}

static int selector_use_index(HandleObject *handle, th_node *origin, sel_compiled *compiled) {
    if (!handle_index_usable(handle, origin)) {
        return 0;
    }
    if (compiled->subject_atom == TH_TAG_UNKNOWN) {
        uint16_t subject = selector_subject_atom(compiled);
        compiled->subject_atom = subject == TH_TAG_UNKNOWN ? UINT16_MAX : subject;
        if (subject != TH_TAG_UNKNOWN) {
            compiled->left_atom = selector_left_atom(compiled);
        }
    }
    if (compiled->subject_atom == UINT16_MAX) {
        return 0;
    }
    if (handle->index_built) {
        return 1;
    }
    return handle_build_index(handle) == 0;
}

static Py_ssize_t indexed_candidates_end(const HandleObject *handle, const sel_compiled *compiled) {
    const Py_ssize_t *offsets = handle->index_offsets;
    if (compiled->left_atom != TH_TAG_UNKNOWN && offsets[compiled->left_atom] == offsets[compiled->left_atom + 1]) {
        return offsets[compiled->subject_atom];
    }
    return offsets[compiled->subject_atom + 1];
}

/* Type-check arg as a selector str, returning 0, or -1 with a TypeError set. */
static int check_selector_arg(PyObject *arg) {
    if (!PyUnicode_Check(arg)) {
        PyErr_SetString(PyExc_TypeError, "selector must be a str");
        return -1;
    }
    return 0;
}

/* Look up arg in handle's per-tree compiled-selector cache, compiling and
   inserting on a miss (most recent first, capped at SEL_CACHE_CAP). An entry
   compiled before a new attribute name was interned is recompiled in place so a
   once-absent attribute now resolves. The caller must already hold the handle's
   critical section and have type-checked arg; the returned pointer is borrowed
   (the cache owns it). Returns NULL with a Python error set on a compile error, or when
   the calling thread's stack cannot match the selector's chain: the cache may hold a
   compile made on another thread, so the stack is checked on every call. */
static sel_compiled *cached_compile(PyObject *selector_error, HandleObject *handle, PyObject *arg) {
restart:;
    uint32_t gen = th_tree_attr_generation(handle->tree);
    for (int index = 0; index < handle->sel_cache_len; index++) {
        sel_cache_entry entry = handle->sel_cache[index];
        if (entry.key != arg && PyUnicode_Compare(entry.key, arg) != 0) {
            continue;
        }
        if (entry.attr_gen != gen) {
            sel_compiled *fresh = selector_compile(selector_error, handle->tree, arg);
            if (fresh == NULL) { /* GCOVR_EXCL_BR_LINE: recompiling a valid selector fails only on alloc */
                return NULL;     /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            selector_free(entry.compiled);
            entry.compiled = fresh;
            entry.attr_gen = gen;
            handle->sel_cache[index] = entry;
        }
        if (index > 0) {
            memmove(&handle->sel_cache[1], &handle->sel_cache[0], (size_t)index * sizeof(sel_cache_entry));
            handle->sel_cache[0] = entry;
        }
        sel_compiled *hit = entry.compiled;
        if (sel_stack_check(hit->chain) < 0) {
            return NULL;
        }
        return hit;
    }
    if (handle->sel_cache_len == SEL_CACHE_CAP) {
        sel_cache_entry evicted = handle->sel_cache[--handle->sel_cache_len];
        selector_free(evicted.compiled);
        /* A selector subclass finalizer can query or mutate this tree. */
        if (!PyUnicode_CheckExact(evicted.key)) {
            Py_DECREF(evicted.key);
            goto restart;
        }
        Py_DECREF(evicted.key);
    }
    sel_compiled *compiled = selector_compile(selector_error, handle->tree, arg);
    if (compiled == NULL) {
        return NULL;
    }
    if (handle->sel_cache == NULL) {
        handle->sel_cache = PyMem_Malloc(sizeof(sel_cache_entry) * SEL_CACHE_CAP);
        if (handle->sel_cache == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            selector_free(compiled);     /* GCOVR_EXCL_LINE: allocation-failure path */
            PyErr_NoMemory();            /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;                 /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    handle->sel_cache_len++;
    memmove(&handle->sel_cache[1], &handle->sel_cache[0],
            (size_t)(handle->sel_cache_len - 1) * sizeof(sel_cache_entry));
    handle->sel_cache[0] = (sel_cache_entry){Py_NewRef(arg), compiled, gen};
    if (sel_stack_check(compiled->chain) < 0) {
        return NULL;
    }
    return compiled;
}

/* Store the SelectorSyntaxError type the selector and CSS-to-XPath parsers raise on a
   malformed selector; turbohtml._selectors registers it on import. */
PyObject *turbohtml_register_selector_error(PyObject *module, PyObject *type) {
    module_state *state = PyModule_GetState(module);
    Py_XSETREF(state->selector_error, Py_NewRef(type));
    Py_RETURN_NONE;
}

/* Store the XPathDepthError type the evaluator raises past its nesting cap; turbohtml.query._xpath registers it. */
PyObject *turbohtml_register_xpath_depth_error(PyObject *module, PyObject *type) {
    module_state *state = PyModule_GetState(module);
    Py_XSETREF(state->xpath_depth_error, Py_NewRef(type));
    Py_RETURN_NONE;
}

/* Whether a memo of the query failed. The query then raises, or select_many() runs the root again with a memo of its
   own, so the candidates left would only repeat, without a memo, the walks that filled it: past the limit a sibling
   walk goes the whole run, so finishing a long run costs its length squared. */
static int memo_stopped(const sel_sibling_memo *own, const sel_sibling_memo *siblings) {
    return own->table.failed != 0 || (siblings != NULL && siblings->table.failed != 0);
}

/* siblings, when not NULL, is the caller's sibling memo, which outlives this root; NULL keeps one for the root.
   scope_roots, when not NULL, is sel_ctx.scope_roots. */
static int append_selected(PyObject *out, module_state *state, PyObject *handle, th_node *origin,
                           sel_compiled *compiled, Py_ssize_t limit, const sel_simple *single,
                           sel_position_memo *positions, sel_sibling_memo *siblings, const th_node_map *scope_roots) {
    int error = 0;
    sel_nth_memo nth_memo = {0};
    sel_default_memo default_memo = {0};
    sel_sibling_memo memo = {
        .table = {.limit = QUERY_MEMO_LIMIT, .work_left = QUERY_WORK_ALLOWANCE(compiled->tree), .work_limited = 1}};
    HandleObject *handle_obj = (HandleObject *)handle;
    sel_ctx ctx = {compiled->tree,
                   origin,
                   compiled->quirks,
                   selector_uses_has_memo(compiled) ? &memo.table : NULL,
                   &nth_memo,
                   &default_memo,
                   siblings != NULL ? siblings : &memo,
                   &memo.table,
                   positions,
                   &memo.table,
                   scope_roots};
    if ((limit == 0 || handle_obj->index_built) && selector_use_index(handle_obj, origin, compiled)) {
        Py_ssize_t end = indexed_candidates_end(handle_obj, compiled);
        for (Py_ssize_t pos = handle_obj->index_offsets[compiled->subject_atom]; pos < end; pos++) {
            th_node *node = handle_obj->index_nodes[pos];
            int matched = selector_matches_c(node, compiled, &ctx);
            if (matched && append_wrapped(out, state, handle, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
                error = 1;                                                 /* GCOVR_EXCL_LINE */
                break;                                                     /* GCOVR_EXCL_LINE */
            }
            if ((limit > 0 && PyList_GET_SIZE(out) == limit) || memo_stopped(&memo, siblings)) {
                break;
            }
        }
    } else {
        Py_ssize_t walked = 0;
        for (th_node *node = origin->first_child; node != NULL; node = preorder_next(node, origin)) {
            TH_WORK_STEP();
            walked++;
            if (node->type != TH_NODE_ELEMENT) {
                continue;
            }
            int matched =
                single != NULL ? sel_match_simple(node, single, &ctx) : selector_matches_c(node, compiled, &ctx);
            if (matched && append_wrapped(out, state, handle, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
                error = 1;                                                 /* GCOVR_EXCL_LINE */
                break;                                                     /* GCOVR_EXCL_LINE */
            }
            if ((limit > 0 && PyList_GET_SIZE(out) == limit) || memo_stopped(&memo, siblings)) {
                break;
            }
        }
        handle_note_walk(handle_obj, origin, walked);
    }
    sel_memo_free(&memo.table);
    if (memo.table.failed) {
        PyErr_SetString(PyExc_ValueError, "selector query exceeds memo allowance");
        error = 1;
    }
    if (error) { /* GCOVR_EXCL_START: append_wrapped failed to allocate */
        return -1;
    } /* GCOVR_EXCL_STOP */
    return 0;
}

/* The matching descendants of `self`, at most `limit` of them in document order (0 for all). */
static PyObject *select_limited(PyObject *self, PyObject *arg, Py_ssize_t limit) {
    if (check_selector_arg(arg) < 0) {
        return NULL;
    }
    module_state *state = state_of(self);
retry:;
    PyObject *out = PyList_New(0);
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *handle = Py_NewRef(((NodeObject *)self)->handle);
    int error = 0;
    int moved = 0;
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock: a concurrent mutate must not rewire mid-walk */
    HandleObject *handle_obj = (HandleObject *)handle;
    sel_compiled *compiled = cached_compile(state_of(self)->selector_error, handle_obj, arg);
    if (compiled == NULL) {
        error = -1;
    } else if (((NodeObject *)self)->handle != handle) {
        moved = 1;
    } else {
        th_node *origin = ((NodeObject *)self)->node;
        sel_deep_query deep;
        compiled = sel_deep_enter(compiled, &deep);
        const sel_simple *single = sel_single_simple(compiled);
        if (single != NULL && single->kind == 'e' && single->tag_atom != TH_TAG_UNKNOWN &&
            !th_tree_is_xml(compiled->tree) && handle_obj->index_built && handle_index_usable(handle_obj, origin)) {
            Py_SETREF(out, node_wrap_indexed(state, handle, single->tag_atom, limit > 0 ? limit : -1));
            error = out == NULL;
        } else {
            sel_position_memo positions = {0};
            error = append_selected(out, state, handle, origin, compiled, limit, single, &positions, NULL, NULL);
            sel_position_memo_free(&positions);
        }
        if (sel_deep_leave(&deep)) {
            error = 1;
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(handle);
    if (moved) {
        Py_DECREF(out);
        goto retry;
    }
    if (error) {
        Py_XDECREF(out);
        return NULL;
    }
    return out;
}

/* Build the element index a document-rooted query reads before the query runs, and raise
   MemoryError when the build fails, where the query itself would fall back to a walk. A
   failure branch inside select_limited lowered GCC's estimated loop frequency enough that
   LTO stopped inlining the matcher, costing select 3,000 instructions a call. */
static int index_prebuild(PyObject *self, PyObject *arg, int limited) {
    if (!PyUnicode_Check(arg)) {
        return 0; /* the query raises the TypeError */
    }
    PyObject *handle = Py_NewRef(((NodeObject *)self)->handle);
    int failed = 0;
    Py_BEGIN_CRITICAL_SECTION(handle);
    HandleObject *handle_obj = (HandleObject *)handle;
    th_node *origin = ((NodeObject *)self)->node;
    if ((!limited || handle_obj->index_wanted) && !handle_obj->index_built && handle_index_usable(handle_obj, origin)) {
        sel_compiled *compiled = cached_compile(state_of(self)->selector_error, handle_obj, arg);
        /* GCOVR_EXCL_BR_START: an eligible query reads the index unless its build failed to allocate */
        if (compiled == NULL) {
            failed = 1;
        } else if (!selector_use_index(handle_obj, origin, compiled) && compiled->subject_atom != UINT16_MAX) {
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
            failed = 1;       /* GCOVR_EXCL_LINE: allocation-failure path */
        } /* GCOVR_EXCL_LINE: llvm flags the OOM branch's closing brace */
        /* GCOVR_EXCL_BR_STOP */
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(handle);
    return -failed;
}

TH_NODE_API(, PyObject *, node_select, (PyObject * self, PyObject *arg), (self, arg), (PyObject * self, PyObject *arg),
            (NodeObject *)self, arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    if (index_prebuild(self, arg, 0) < 0) {
        return NULL;
    }
    return select_limited(self, arg, 0);
}

/* _select_limited(node, selector, limit) -> list[Element]: the first `limit` matching descendants in document order,
   or every one for a limit of 0 or less; the walk stops once it has enough. */
TH_NODE_API(, PyObject *, turbohtml_select_limited, (PyObject * module, PyObject *args), (module, args),
            (PyObject * module, PyObject *args), node_argument(PyModule_GetState(module), args, NULL, 0, NULL), NULL) {
    PyObject *node;
    PyObject *selector;
    Py_ssize_t limit;
    if (!PyArg_ParseTuple(args, "OUn:_select_limited", &node, &selector, &limit)) {
        return NULL;
    }
    th_tree *tree;
    th_node *borrowed;
    if (turbohtml_node_borrow(module, node, &tree, &borrowed) < 0) {
        return NULL;
    }
    /* Matcher validated the selector on construction, so only an allocation fails here */
    if (index_prebuild(node, selector, limit > 0) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;                                     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return select_limited(node, selector, limit > 0 ? limit : 0);
}

typedef struct {
    NodeObject *node;
    int processed;
    Py_ssize_t next;
    Py_ssize_t tail;
    Py_ssize_t next_group;
    Py_ssize_t next_handle;
} multi_root;

typedef struct {
    Py_ssize_t offset;
    Py_ssize_t size;
} multi_batch;

/* A candidate, keyed by the handle of its tree when the set was grouped. */
typedef struct {
    uintptr_t owner;
    Py_ssize_t index;
} query_entry;

/* Groups the entries by tree, each group in set order. Branch-free, as which pairs qsort compares depends on the
   libc. */
static int query_entry_order(const void *first, const void *second) {
    const query_entry *left = first;
    const query_entry *right = second;
    return 2 * ((left->owner > right->owner) - (left->owner < right->owner)) +
           ((left->index > right->index) - (left->index < right->index));
}

static uintptr_t query_owner_key(PyObject *item) {
    PyObject *handle = node_owner_ref((NodeObject *)item);
    Py_DECREF(handle);
    return (uintptr_t)handle;
}

PyObject *turbohtml_matches_many(PyObject *module, PyObject *args) {
    PyObject *nodes;
    PyObject *selector;
    if (!PyArg_ParseTuple(args, "O!O:_matches_many", &PyList_Type, &nodes, &selector) ||
        check_selector_arg(selector) < 0) {
        return NULL;
    }
    Py_ssize_t count = PyList_GET_SIZE(nodes);
    if (count == 0) {
        return PyList_New(0);
    }
    unsigned char *results = PyMem_Calloc((size_t)count, sizeof(unsigned char));
    if (results == NULL) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
    }
    module_state *state = PyModule_GetState(module);
    Py_ssize_t matched_count = 0;
    int error = 0;
    query_entry *order = NULL;
    for (Py_ssize_t first = 0; first < count;) {
        PyObject *item = PyList_GET_ITEM(nodes, order == NULL ? first : order[first].index);
        if (!Py_IS_TYPE(item, (PyTypeObject *)state->element_type)) {
            PyErr_SetString(PyExc_TypeError, "filter candidates must be Element instances");
            error = 1;
            break;
        }
        NodeObject *anchor = (NodeObject *)item;
        Py_ssize_t index = first;
        PyObject *handle = node_owner_ref(anchor);
        int moved = 0;
        Py_BEGIN_CRITICAL_SECTION(handle);
        sel_compiled *compiled = cached_compile(state->selector_error, (HandleObject *)handle, selector);
        if (compiled == NULL) {
            error = 1;
        } else if (!node_owned_by(anchor, handle)) {
            moved = 1;
        } else {
            /* each candidate is its own :scope, so the sibling memo serves only a selector without one */
            sel_sibling_memo sibling_memo = {.table = {.limit = QUERY_MEMO_LIMIT,
                                                       .work_left = QUERY_WORK_ALLOWANCE(compiled->tree),
                                                       .work_limited = 1}};
            sel_sibling_memo *memo = selector_uses_scope(compiled) ? NULL : &sibling_memo;
            sel_position_memo positions = {0}; /* a sibling position does not depend on the scope */
            sel_deep_query deep;
            compiled = sel_deep_enter(compiled, &deep);
            for (; index < count && !memo_stopped(&sibling_memo, NULL); index++) {
                item = PyList_GET_ITEM(nodes, order == NULL ? index : order[index].index);
                if (!Py_IS_TYPE(item, (PyTypeObject *)state->element_type)) {
                    PyErr_SetString(PyExc_TypeError, "filter candidates must be Element instances");
                    error = 1;
                    break;
                }
                NodeObject *candidate = (NodeObject *)item;
                if (!node_owned_by(candidate, handle)) {
                    break;
                }
                sel_ctx ctx = {compiled->tree,
                               candidate->node,
                               compiled->quirks,
                               selector_uses_has_memo(compiled) ? &sibling_memo.table : NULL,
                               NULL,
                               NULL,
                               memo,
                               &sibling_memo.table,
                               &positions,
                               &sibling_memo.table,
                               NULL};
                int matched = selector_matches_c(candidate->node, compiled, &ctx);
                results[order == NULL ? index : order[index].index] = (unsigned char)matched;
                matched_count += matched;
            }
            sel_memo_free(&sibling_memo.table);
            if (sibling_memo.table.failed) {
                PyErr_SetString(PyExc_ValueError, "selector query exceeds memo allowance");
                error = 1;
            }
            sel_position_memo_free(&positions);
            if (sel_deep_leave(&deep)) {
                error = 1;
            }
        }
        Py_END_CRITICAL_SECTION();
        Py_DECREF(handle);
        if (moved) {
            continue;
        }
        if (error) {
            break;
        }
        first = index;
        if (first < count && order == NULL) {
            order = PyMem_Malloc((size_t)count * sizeof(query_entry));
            if (order == NULL) {         /* GCOVR_EXCL_BR_LINE: allocation failure */
                PyMem_Free(results);     /* GCOVR_EXCL_LINE */
                return PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            }
            for (Py_ssize_t at = first; at < count; at++) {
                item = PyList_GET_ITEM(nodes, at);
                if (!Py_IS_TYPE(item, (PyTypeObject *)state->element_type)) {
                    PyErr_SetString(PyExc_TypeError, "filter candidates must be Element instances");
                    PyMem_Free(order);
                    PyMem_Free(results);
                    return NULL;
                }
                order[at] = (query_entry){query_owner_key(item), at};
            }
            qsort(order + first, (size_t)(count - first), sizeof(query_entry), query_entry_order);
        }
    }
    PyMem_Free(order);
    PyObject *out = NULL;
    if (!error && (out = PyList_New(matched_count)) != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        Py_ssize_t position = 0;
        for (Py_ssize_t index = 0; index < count; index++) {
            if (results[index] != 0) {
                PyList_SET_ITEM(out, position++, Py_NewRef(PyList_GET_ITEM(nodes, index)));
            }
        }
    }
    PyMem_Free(results);
    return out;
}

static int sort_sibling_roots(th_node **group, Py_ssize_t group_count) {
    th_node *parent = group[0]->parent;
    for (Py_ssize_t index = 1; index < group_count; index++) {
        if (group[index]->parent != parent) {
            return 0;
        }
    }
    th_node *after = parent->first_child;
    for (Py_ssize_t index = 0; index < group_count; index++) {
        after = after->next_sibling;
    }
    /* Unique roots cover their parent's children when the counts match. */
    if (after == NULL) {
        th_node *node = parent->first_child;
        for (Py_ssize_t index = 0; index < group_count; index++) {
            group[index] = node;
            node = node->next_sibling;
        }
        return 1;
    }
    th_node_map selected = {0};
    for (Py_ssize_t index = 0; index < group_count; index++) {
        if (th_node_map_insert(&selected, group[index], 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(selected.entries);                         /* GCOVR_EXCL_LINE */
            return -1;                                            /* GCOVR_EXCL_LINE */
        }
    }
    Py_ssize_t position = 0;
    for (th_node *node = parent->first_child; position < group_count; node = node->next_sibling) {
        TH_WORK_STEP();
        if (th_node_map_find(&selected, node) != 0) {
            group[position++] = node;
        }
    }
    PyMem_Free(selected.entries);
    return 1;
}

/* A mark's low bit says the node is one of the roots; the rest counts the node's marked children. */
#define ROOT_MARK_SELECTED 1
#define ROOT_MARK_CHILD 2

static inline th_node_map_entry *root_mark(const th_node_map *marks, const th_node *node) {
    if (marks->capacity == 0) {
        return NULL;
    }
    th_node_map_entry *mark = &marks->entries[th_node_map_slot(marks, node)];
    return mark->node != NULL ? mark : NULL;
}

/* node_order climbs to the top from both nodes and counts their preceding siblings, so comparing the roots pairwise is
   quadratic for roots nested in each other or under a wide parent. Mark each root and the ancestors it has not in
   common with an earlier root instead, then walk the marked nodes in document order from the roots' lowest common
   ancestor. The walk never enters an unmarked subtree nor a root, so it costs the marked nodes plus the siblings
   before each one, whatever the size of the tree around them, and it drops the roots inside another root. */
static Py_ssize_t sort_tree_roots(th_node **group, Py_ssize_t group_count) {
    th_node_map marks = {0};
    for (Py_ssize_t index = 0; index < group_count; index++) {
        th_node *node = group[index];
        th_node_map_entry *mark = root_mark(&marks, node);
        if (mark != NULL) {
            mark->value |= ROOT_MARK_SELECTED;
            continue;
        }
        if (th_node_map_insert(&marks, node, ROOT_MARK_SELECTED) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(marks.entries);                                  /* GCOVR_EXCL_LINE */
            return -1;                                                  /* GCOVR_EXCL_LINE */
        }
        for (th_node *parent = node->parent; parent != NULL; parent = parent->parent) {
            TH_WORK_STEP();
            mark = root_mark(&marks, parent);
            if (mark != NULL) {
                mark->value += ROOT_MARK_CHILD;
                break;
            }
            if (th_node_map_insert(&marks, parent, ROOT_MARK_CHILD) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                PyMem_Free(marks.entries);                                 /* GCOVR_EXCL_LINE */
                return -1;                                                 /* GCOVR_EXCL_LINE */
            }
        }
    }
    /* The lowest common ancestor is the highest node above a root that is a root or has two marked children. */
    th_node *top = group[0];
    for (th_node *node = top->parent; node != NULL; node = node->parent) {
        TH_WORK_STEP();
        if (th_node_map_find(&marks, node) != ROOT_MARK_CHILD) {
            top = node;
        }
    }
    Py_ssize_t kept = 0;
    for (th_node *node = top;;) {
        TH_WORK_STEP();
        if ((th_node_map_find(&marks, node) & ROOT_MARK_SELECTED) == 0) {
            node = node->first_child;
        } else {
            group[kept++] = node;
            /* leave every parent whose marked children are all visited */
            while (node != top && (root_mark(&marks, node->parent)->value -= ROOT_MARK_CHILD) == 0) {
                node = node->parent;
            }
            if (node == top) {
                break;
            }
            node = node->next_sibling;
        }
        while (th_node_map_find(&marks, node) == 0) {
            node = node->next_sibling;
        }
    }
    PyMem_Free(marks.entries);
    return kept;
}

static Py_ssize_t order_marked_roots(th_node **group, Py_ssize_t group_count) {
    int sorted = sort_sibling_roots(group, group_count);
    if (sorted != 0) {
        return sorted < 0 ? -1 : group_count; /* GCOVR_EXCL_BR_LINE: allocation failure */
    }
    return sort_tree_roots(group, group_count);
}

/* Put the roots of one tree in document order and drop those inside another root, whose matches that root already
   reports. Returns how many are left, or -1 on allocation failure. */
static Py_ssize_t sort_roots(th_node **group, Py_ssize_t group_count) {
    if (group_count >= 32) {
        return order_marked_roots(group, group_count);
    }
    if (group_count == 1) {
        return 1;
    }
    /* node_order climbs both roots on every comparison, so climb each root once and compare at known depths */
    Py_ssize_t depths[32];
    for (Py_ssize_t index = 0; index < group_count; index++) {
        depths[index] = 0;
        for (th_node *node = group[index]; node->parent != NULL; node = node->parent) {
            depths[index]++;
        }
    }
    for (Py_ssize_t index = 1; index < group_count; index++) {
        th_node *node = group[index];
        Py_ssize_t depth = depths[index];
        Py_ssize_t position = index;
        while (position > 0) {
            int order = node_order_at(node, depth, group[position - 1], depths[position - 1]);
            if (order == 0) {
                group[position] = node;
                return order_marked_roots(group, group_count);
            }
            if (order > 0) {
                break;
            }
            group[position] = group[position - 1];
            depths[position] = depths[position - 1];
            position--;
        }
        group[position] = node;
        depths[position] = depth;
    }
    /* a root is inside the last kept root when climbing it to that root's depth lands on it */
    Py_ssize_t kept = 1;
    for (Py_ssize_t index = 1; index < group_count; index++) {
        th_node *node = group[index];
        for (Py_ssize_t depth = depths[index]; depth > depths[kept - 1]; depth--) {
            node = node->parent;
        }
        if (node != group[kept - 1]) {
            group[kept] = group[index];
            depths[kept++] = depths[index];
        }
    }
    return kept;
}

#ifndef Py_GIL_DISABLED
static PyObject *index_root_handles(multi_root *roots, Py_ssize_t count, PyObject *selector) {
    if (count < 32 || !PyUnicode_CheckExact(selector)) {
        return NULL;
    }
    Py_ssize_t distinct = 1;
    while (distinct < count && roots[distinct].node->handle == roots[0].node->handle) {
        distinct++;
    }
    if (distinct == count) {
        return NULL;
    }
    PyObject *handles = PyDict_New();
    if (handles == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;       /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = count; index-- > 0;) {
        HandleObject *handle = (HandleObject *)roots[index].node->handle;
        PyObject *previous = PyDict_GetItemWithError(handles, (PyObject *)handle);
        if (previous == NULL) {
            /* Exact keys cannot run a destructor during later selector-cache eviction. */
            for (int entry = 0; entry < handle->sel_cache_len; entry++) {
                if (!PyUnicode_CheckExact(handle->sel_cache[entry].key)) {
                    Py_DECREF(handles);
                    return NULL;
                }
            }
        }
        roots[index].next_handle = previous == NULL ? count : PyLong_AsSsize_t(previous);
        PyObject *position = PyLong_FromSsize_t(index);
        if (position == NULL || PyDict_SetItem(handles, (PyObject *)handle, position) < 0) { /* GCOVR_EXCL_BR_LINE */
            Py_XDECREF(position); /* GCOVR_EXCL_LINE: allocation failure */
            Py_DECREF(handles);   /* GCOVR_EXCL_LINE: allocation failure */
            return NULL;          /* GCOVR_EXCL_LINE: allocation failure */
        }
        Py_DECREF(position);
    }
    return handles;
}
#endif

static Py_ssize_t index_root_group(th_node_map *groups, th_node *root, Py_ssize_t position) {
    size_t slot = 0;
    if (groups->capacity != 0) {
        slot = th_node_map_slot(groups, root);
        if (groups->entries[slot].node != NULL) {
            return groups->entries[slot].value;
        }
    }
    size_t capacity = groups->capacity;
    if (th_node_map_reserve(groups, groups->count + 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                            /* GCOVR_EXCL_LINE */
    }
    if (groups->capacity != capacity) {
        slot = th_node_map_slot(groups, root);
    }
    groups->entries[slot] = (th_node_map_entry){root, position};
    groups->count++;
    return 0;
}

/* node_root for a node under 32 levels deep. For a deeper one it returns NULL and leaves the ancestor 32 levels up
   in *passed. The fixed inner bound unrolls, so the climb costs no more than node_root. */
static inline th_node *climb_levels(th_node *node, th_node **passed) {
    for (int stride = 0; stride < 4; stride++) {
        for (int level = 0; level < 8; level++) {
            if (node->parent == NULL) {
                return node;
            }
            node = node->parent;
        }
    }
    *passed = node;
    return NULL;
}

/* The rest of node_root for the root at position, from node 32 levels above it. A climb to the top from every root is
   quadratic for roots nested in each other, or for siblings below a deep chain, so the climb stops at a node an earlier
   root passed and takes that root's top from root_tops, then records its own position on the nodes it passed. Tops
   have no parent, so they and the recorded nodes share the map without colliding. Returns NULL on allocation
   failure. */
static th_node *climb_deep_root(th_node_map *tops, th_node *node, th_node **root_tops, Py_ssize_t position) {
    th_node *stop = node;
    Py_ssize_t passer = 0;
    while (stop->parent != NULL && (passer = th_node_map_find(tops, stop)) == 0) {
        TH_WORK_STEP();
        stop = stop->parent;
    }
    for (th_node *passed = node; passed != stop; passed = passed->parent) {
        TH_WORK_STEP();
        if (th_node_map_insert(tops, passed, position) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;                                      /* GCOVR_EXCL_LINE */
        }
    }
    root_tops[position - 1] = passer == 0 ? stop : root_tops[passer - 1];
    return root_tops[position - 1];
}

/* Whether the walks of every member root of the group, one per member as select() runs them, fit the query's work
   allowance: their cost is the subtree sizes of the members summed, which for roots nested in each other grows with the
   square of how deep they nest. One walk of the outermost roots counts, at each node, the members above it. */
static int nested_walks_fit(const th_node_map *members, th_node **tops, Py_ssize_t top_count, size_t allowance) {
    size_t cost = 0;
    for (Py_ssize_t top = 0; top < top_count; top++) {
        size_t above = 1;
        for (th_node *node = tops[top]->first_child; node != NULL;) {
            TH_WORK_STEP();
            cost += above;
            if (cost > allowance) {
                PyErr_SetString(PyExc_ValueError, "selector query exceeds walk allowance");
                return 0;
            }
            if (node->first_child != NULL) {
                above += th_node_map_find(members, node) != 0;
                node = node->first_child;
                continue;
            }
            while (node != tops[top] && node->next_sibling == NULL) {
                node = node->parent;
                above -= th_node_map_find(members, node) != 0;
            }
            node = node == tops[top] ? NULL : node->next_sibling;
        }
    }
    return 1;
}

/* A selector that writes :scope matches against each root on its own, so a root inside another root reports matches
   the outer one does not, as `:scope > b` does from a section inside a div. When every such :scope sits above the
   subject (selector_scope_above_subject), the element it matches is a member root above the match, so one walk of the
   outermost roots, which sort_roots left in tops, with every member as a scope element finds each match once in
   document order. Otherwise every member runs on its own, while their walks fit the work allowance, and the walk of
   the outermost roots sends each match out once in document order. */
static int append_nested_scoped(PyObject *out, module_state *state, PyObject *handle, const multi_root *roots,
                                Py_ssize_t head, th_node **tops, Py_ssize_t top_count, sel_compiled *compiled,
                                sel_position_memo *positions) {
    th_node_map members = {0};
    int elements = 1;
    for (Py_ssize_t member = head; member != 0; member = roots[member - 1].next) {
        const th_node *node = roots[member - 1].node->node;
        elements &= node->type == TH_NODE_ELEMENT;
        if (th_node_map_find(&members, node) != 0) {
            continue;
        }
        if (th_node_map_insert(&members, node, 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(members.entries);                 /* GCOVR_EXCL_LINE */
            PyErr_NoMemory();                            /* GCOVR_EXCL_LINE */
            return -1;                                   /* GCOVR_EXCL_LINE */
        }
    }
    int error = 0;
    if (elements && selector_scope_above_subject(compiled)) {
        for (Py_ssize_t top = 0; !error && top < top_count; top++) {
            sel_deep_query deep;
            sel_compiled *matcher = sel_deep_enter(compiled, &deep);
            const int append_error = append_selected(out, state, handle, tops[top], matcher, 0,
                                                     sel_single_simple(matcher), positions, NULL, &members);
            error = sel_deep_leave(&deep) || append_error < 0;
        }
        PyMem_Free(members.entries);
        return error ? -1 : 0;
    }
    if (!nested_walks_fit(&members, tops, top_count, QUERY_WORK_ALLOWANCE(compiled->tree))) {
        PyMem_Free(members.entries);
        return -1;
    }
    PyObject *found = PyList_New(0);
    if (found == NULL) {             /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyMem_Free(members.entries); /* GCOVR_EXCL_LINE */
        return -1;                   /* GCOVR_EXCL_LINE */
    }
    /* seen takes each match to its 1-based place in found, which keeps the first wrapper of each node alone */
    th_node_map seen = {0};
    for (Py_ssize_t member = head; member != 0 && !error; member = roots[member - 1].next) {
        th_node *origin = roots[member - 1].node->node;
        /* a root listed twice walks once, as nested_walks_fit counted it */
        th_node_map_entry *walked = &members.entries[th_node_map_slot(&members, origin)];
        if (walked->value != 1) {
            continue;
        }
        walked->value = 2;
        const Py_ssize_t start = PyList_GET_SIZE(found);
        sel_deep_query deep;
        sel_compiled *matcher = sel_deep_enter(compiled, &deep);
        const int append_error = append_selected(found, state, handle, origin, matcher, 0, sel_single_simple(matcher),
                                                 positions, NULL, NULL);
        error = sel_deep_leave(&deep) || append_error < 0;
        Py_ssize_t kept = start;
        for (Py_ssize_t index = start; !error && index < PyList_GET_SIZE(found); index++) {
            PyObject *match = PyList_GET_ITEM(found, index);
            const th_node *node = ((NodeObject *)match)->node;
            if (th_node_map_find(&seen, node) != 0) {
                continue;
            }
            if (th_node_map_insert(&seen, node, kept + 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                PyErr_NoMemory();                                /* GCOVR_EXCL_LINE */
                error = 1;                                       /* GCOVR_EXCL_LINE */
                break;                                           /* GCOVR_EXCL_LINE */
            }
            PyList_SET_ITEM(found, index, PyList_GET_ITEM(found, kept));
            PyList_SET_ITEM(found, kept++, match);
        }
        if (!error && PyList_SetSlice(found, kept, PyList_GET_SIZE(found), NULL) < 0) { /* GCOVR_EXCL_BR_LINE */
            error = 1; /* GCOVR_EXCL_LINE: allocation failure */
        }
    }
    for (Py_ssize_t top = 0; !error && top < top_count; top++) {
        for (th_node *node = tops[top]->first_child; node != NULL; node = preorder_next(node, tops[top])) {
            TH_WORK_STEP();
            const Py_ssize_t index = th_node_map_find(&seen, node);
            if (index == 0) {
                continue;
            }
            if (PyList_Append(out, PyList_GET_ITEM(found, index - 1)) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
                error = 1;                                                   /* GCOVR_EXCL_LINE */
                break;                                                       /* GCOVR_EXCL_LINE */
            }
        }
    }
    PyMem_Free(members.entries);
    PyMem_Free(seen.entries);
    Py_DECREF(found);
    return error ? -1 : 0;
}

PyObject *turbohtml_select_many(PyObject *module, PyObject *args) {
    PyObject *roots_obj;
    PyObject *selector;
    if (!PyArg_ParseTuple(args, "O!O:_select_many", &PyList_Type, &roots_obj, &selector) ||
        check_selector_arg(selector) < 0) {
        return NULL;
    }
    Py_ssize_t count = PyList_GET_SIZE(roots_obj);
    module_state *state = PyModule_GetState(module);
    for (Py_ssize_t index = 0; index < count; index++) {
        PyObject *root = PyList_GET_ITEM(roots_obj, index);
        if (!is_node(root, state)) {
            PyObject *name = PyType_GetName(Py_TYPE(root));
            if (name != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                PyErr_Format(PyExc_TypeError, "select_many() roots must be nodes, not %U", name);
                Py_DECREF(name);
            }
            return NULL;
        }
    }
    PyObject *out = PyList_New(0);
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE */
    }
    if (count == 0) {
        return out;
    }
    multi_root *roots = PyMem_Calloc((size_t)count, sizeof(multi_root));
    th_node **group = PyMem_Malloc((size_t)count * sizeof(th_node *));
    multi_batch *batches = PyMem_Calloc((size_t)count, sizeof(multi_batch));
    if (roots == NULL || group == NULL || batches == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyMem_Free(roots);                                   /* GCOVR_EXCL_LINE */
        PyMem_Free(group);                                   /* GCOVR_EXCL_LINE */
        PyMem_Free(batches);                                 /* GCOVR_EXCL_LINE */
        Py_DECREF(out);                                      /* GCOVR_EXCL_LINE */
        return PyErr_NoMemory();                             /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < count; index++) {
        roots[index].node = (NodeObject *)PyList_GET_ITEM(roots_obj, index);
    }
    int error = 0;
    PyObject *handles = NULL;
#ifndef Py_GIL_DISABLED
    handles = index_root_handles(roots, count, selector);
    if (PyErr_Occurred() != NULL) { /* GCOVR_EXCL_BR_LINE: handle-index allocation failure */
        PyMem_Free(batches);        /* GCOVR_EXCL_LINE */
        PyMem_Free(group);          /* GCOVR_EXCL_LINE */
        PyMem_Free(roots);          /* GCOVR_EXCL_LINE */
        Py_DECREF(out);             /* GCOVR_EXCL_LINE */
        return NULL;                /* GCOVR_EXCL_LINE */
    }
#endif
    int ordered = 1;
    Py_ssize_t previous_group = 0;
    for (Py_ssize_t first = 0; first < count;) {
        if (roots[first].processed) {
            first++;
            continue;
        }
        NodeObject *anchor = roots[first].node;
        PyObject *handle = node_owner_ref(anchor);
        int moved = 0;
        Py_BEGIN_CRITICAL_SECTION(handle);
        sel_compiled *compiled = cached_compile(state->selector_error, (HandleObject *)handle, selector);
        if (compiled == NULL) {
            error = 1;
        } else if (!node_owned_by(anchor, handle)) {
            moved = 1;
        } else {
            th_node_map tops = {0};
            th_node *first_top = NULL;
            Py_ssize_t first_group = 0;
            Py_ssize_t last_group = 0;
            for (Py_ssize_t index = first; index < count;
                 index = handles == NULL ? index + 1 : roots[index].next_handle) {
                NodeObject *candidate = roots[index].node;
                if (roots[index].processed || !node_owned_by(candidate, handle)) {
                    continue;
                }
                th_node *passed = NULL;
                th_node *top = climb_levels(candidate->node, &passed);
                if (top == NULL) {
                    /* group holds the tops of the deep roots until the roots are grouped */
                    top = climb_deep_root(&tops, passed, group, index + 1);
                    if (top == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure */
                        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
                        error = 1;        /* GCOVR_EXCL_LINE */
                        break;            /* GCOVR_EXCL_LINE */
                    }
                }
                Py_ssize_t head = top == first_top   ? first_group
                                  : first_group == 0 ? 0
                                                     : index_root_group(&tops, top, index + 1);
                if (head < 0) {       /* GCOVR_EXCL_BR_LINE: allocation failure */
                    PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
                    error = 1;        /* GCOVR_EXCL_LINE */
                    break;            /* GCOVR_EXCL_LINE */
                }
                if (head == 0) {
                    if (first_group != 0) {
                        roots[last_group - 1].next_group = index + 1;
                    } else {
                        first_top = top;
                        first_group = index + 1;
                    }
                    last_group = index + 1;
                    roots[index].tail = index;
                } else {
                    roots[roots[head - 1].tail].next = index + 1;
                    roots[head - 1].tail = index;
                }
                roots[index].processed = 1;
            }
            PyMem_Free(tops.entries);
            /* Keep tracked-list allocation outside the lifetime of the root grouping. */
            for (Py_ssize_t head = first_group; head != 0; head = roots[head - 1].next_group) {
                if (error) { /* GCOVR_EXCL_BR_LINE: group-map or result allocation failure */
                    break;   /* GCOVR_EXCL_LINE */
                }
                Py_ssize_t tree_first = head - 1;
                ordered = ordered && tree_first >= previous_group;
                previous_group = tree_first;
                Py_ssize_t member_count = 0;
                for (Py_ssize_t member = head; member != 0; member = roots[member - 1].next) {
                    group[member_count++] = roots[member - 1].node->node;
                }
                const Py_ssize_t group_count = sort_roots(group, member_count);
                if (group_count < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    PyErr_NoMemory();  /* GCOVR_EXCL_LINE */
                    error = 1;         /* GCOVR_EXCL_LINE */
                    break;             /* GCOVR_EXCL_LINE */
                }
                batches[tree_first].offset = PyList_GET_SIZE(out);
                sel_position_memo positions = {0};
                /* Without :scope a sibling walk's answer holds for every root, so the roots share them: each root
                   repeating the walk up a long run of siblings above it made the search quadratic. */
                sel_sibling_memo siblings = {.table = {.limit = QUERY_MEMO_LIMIT}};
                if (group_count < member_count && selector_uses_scope(compiled)) {
                    error = append_nested_scoped(out, state, anchor->handle, roots, head, group, group_count, compiled,
                                                 &positions) < 0;
                } else {
                    sel_sibling_memo *shared = selector_uses_scope(compiled) ? NULL : &siblings;
                    for (Py_ssize_t index = 0; index < group_count; index++) {
                        th_node *origin = group[index];
                        const Py_ssize_t before = PyList_GET_SIZE(out);
                        /* each root is its own :scope, so each takes a stand-in of its own */
                        sel_deep_query deep;
                        sel_compiled *matcher = sel_deep_enter(compiled, &deep);
                        int append_error = append_selected(out, state, anchor->handle, origin, matcher, 0,
                                                           sel_single_simple(matcher), &positions, shared, NULL);
                        if (sel_deep_leave(&deep)) {
                            error = 1;
                            break;
                        }
                        if (append_error < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                            error = 1;          /* GCOVR_EXCL_LINE */
                            break;              /* GCOVR_EXCL_LINE */
                        }
                        /* The roots together outgrew the memo they share. This root runs again, and the rest follow,
                           with a memo of its own each, as select() runs them: find() raises only where a root's own
                           select() does, and stops at the first such root. */
                        if (shared != NULL && shared->table.failed) {
                            if (PyList_SetSlice(out, before, PyList_GET_SIZE(out), NULL) < 0) { /* GCOVR_EXCL_BR_LINE */
                                error = 1; /* GCOVR_EXCL_LINE: allocation failure */
                                break;     /* GCOVR_EXCL_LINE: allocation failure */
                            }
                            shared = NULL;
                            index--;
                        }
                    }
                }
                sel_memo_free(&siblings.table);
                sel_position_memo_free(&positions);
                batches[tree_first].size = PyList_GET_SIZE(out) - batches[tree_first].offset;
            }
        }
        Py_END_CRITICAL_SECTION();
        Py_DECREF(handle);
        if (moved) {
            continue;
        }
        if (error) {
            break;
        }
        first++;
    }
    Py_XDECREF(handles);
    if (!error && !ordered) {
        PyObject *result = PyList_New(PyList_GET_SIZE(out));
        if (result == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            error = 1;        /* GCOVR_EXCL_LINE */
        } else {              /* GCOVR_EXCL_LINE: clang attributes the allocation-failure edge to this brace */
            Py_ssize_t position = 0;
            for (Py_ssize_t index = 0; index < count; index++) {
                for (Py_ssize_t item = 0; item < batches[index].size; item++) {
                    PyList_SET_ITEM(result, position++, Py_NewRef(PyList_GET_ITEM(out, batches[index].offset + item)));
                }
            }
            Py_SETREF(out, result);
        }
    }
    PyMem_Free(batches);
    PyMem_Free(group);
    PyMem_Free(roots);
    if (error) {
        Py_DECREF(out);
        return NULL;
    }
    return out;
}

TH_NODE_API(, PyObject *, node_select_one, (PyObject * self, PyObject *arg), (self, arg),
            (PyObject * self, PyObject *arg), (NodeObject *)self,
            arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    if (index_prebuild(self, arg, 1) < 0 || check_selector_arg(arg) < 0) {
        return NULL;
    }
retry:;
    PyObject *handle = Py_NewRef(((NodeObject *)self)->handle);
    th_node *found = NULL;
    int error = 0;
    int moved = 0;
    sel_nth_memo nth_memo = {0};
    sel_default_memo default_memo = {0};
    sel_position_memo position_memo = {0};
    sel_sibling_memo memo = {
        .table = {.limit = QUERY_MEMO_LIMIT, .work_left = QUERY_WORK_ALLOWANCE(tree_of(self)), .work_limited = 1}};
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock around the walk */
    HandleObject *handle_obj = (HandleObject *)handle;
    sel_compiled *compiled = cached_compile(state_of(self)->selector_error, handle_obj, arg);
    if (compiled == NULL) {
        error = 1;
    } else if (((NodeObject *)self)->handle != handle) {
        moved = 1;
    } else {
        th_node *origin = ((NodeObject *)self)->node;
        sel_deep_query deep;
        compiled = sel_deep_enter(compiled, &deep);
        const sel_simple *single = sel_single_simple(compiled);
        sel_ctx ctx = {compiled->tree,
                       origin,
                       compiled->quirks,
                       selector_uses_has_memo(compiled) ? &memo.table : NULL,
                       &nth_memo,
                       &default_memo,
                       &memo,
                       &memo.table,
                       &position_memo,
                       &memo.table,
                       NULL};
        if (handle_obj->index_built && selector_use_index(handle_obj, origin, compiled)) {
            Py_ssize_t end = indexed_candidates_end(handle_obj, compiled);
            for (Py_ssize_t pos = handle_obj->index_offsets[compiled->subject_atom]; pos < end; pos++) {
                th_node *node = handle_obj->index_nodes[pos];
                if (single != NULL ? sel_match_simple(node, single, &ctx) : selector_matches_c(node, compiled, &ctx)) {
                    found = node;
                    break;
                }
                if (memo_stopped(&memo, NULL)) {
                    break;
                }
            }
        } else {
            Py_ssize_t walked = 0;
            for (th_node *node = origin->first_child; node != NULL; node = preorder_next(node, origin)) {
                TH_WORK_STEP();
                walked++;
                if (node->type != TH_NODE_ELEMENT) {
                    continue;
                }
                if (single != NULL ? sel_match_simple(node, single, &ctx) : selector_matches_c(node, compiled, &ctx)) {
                    found = node;
                    break;
                }
                if (memo_stopped(&memo, NULL)) {
                    break;
                }
            }
            handle_note_walk(handle_obj, origin, walked);
        }
        if (sel_deep_leave(&deep)) {
            error = 1;
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(handle);
    if (moved) {
        goto retry;
    }
    sel_memo_free(&memo.table);
    sel_position_memo_free(&position_memo);
    if (memo.table.failed) {
        PyErr_SetString(PyExc_ValueError, "selector query exceeds memo allowance");
        error = 1;
    }
    if (error) {
        return NULL;
    }
    return node_wrap(state_of(self), handle, found);
}

/* Turn the pattern argument into a compiled re.Pattern: a str is compiled through
   re.compile, an already-compiled pattern is returned with a new reference. NULL
   with an exception set on a bad type or a compile error. */
static PyObject *coerce_pattern(module_state *state, PyObject *pattern) {
    if (PyUnicode_Check(pattern)) {
        return PyObject_CallOneArg(state->re_compile, pattern);
    }
    if (PyObject_TypeCheck(pattern, (PyTypeObject *)state->pattern_type)) {
        return Py_NewRef(pattern);
    }
    PyErr_SetString(PyExc_TypeError, "pattern must be a str or a compiled re.Pattern");
    return NULL;
}

/* Snapshot the string a regex runs over: the node's text when attr_name is NULL,
   else the named attribute's value ("" for a valueless attribute). *absent is set
   when attr_name names an attribute the node does not carry, so the caller yields
   no match. Holds the per-tree lock so a concurrent mutate cannot rewire the
   subtree or resize the attribute array mid-read. NULL with *absent set and no
   exception for the absent case, or NULL with an exception on allocation failure. */
static PyObject *regex_source(PyObject *handle, th_tree *tree, th_node *node, const char *attr_name,
                              Py_ssize_t attr_len, int *absent) {
    *absent = 0;
    PyObject *source = NULL;
    (void)handle; /* only the per-tree lock on free-threaded builds; a no-op argument otherwise */
    Py_BEGIN_CRITICAL_SECTION(handle);
    if (attr_name == NULL) {
        source = str_from_accessor(th_node_text, tree, node);
    } else {
        Py_ssize_t index = find_attr_index(tree, node, attr_name, attr_len);
        if (index < 0) {
            *absent = 1;
        } else {
            const th_node_attr *attr = &node->attrs[index];
            source = attr->value == NULL ? PyUnicode_FromString("") : ucs4_to_str(attr->value, attr->value_len);
        }
    }
    Py_END_CRITICAL_SECTION();
    return source;
}

/* The number of capturing groups in a compiled pattern, or -1 with an exception. */
static long pattern_group_count(PyObject *compiled) {
    PyObject *groups = PyObject_GetAttrString(compiled, "groups");
    if (groups == NULL) { /* GCOVR_EXCL_BR_LINE: a compiled pattern always exposes .groups */
        return -1;        /* GCOVR_EXCL_LINE: unreachable on a real re.Pattern */
    }
    long count = PyLong_AsLong(groups);
    Py_DECREF(groups);
    return count; /* .groups is a non-negative int, so the AsLong overflow path cannot fire */
}

/* Every match of compiled over source as a list[str]: with zero or one capturing
   group re.findall already yields the strings; with two or more groups it yields
   tuples, so fall back to the whole match per finditer. */
static PyObject *regex_find_all(PyObject *compiled, PyObject *source) {
    long count = pattern_group_count(compiled);
    if (count < 0) { /* GCOVR_EXCL_BR_LINE: .groups is always a readable non-negative int */
        return NULL; /* GCOVR_EXCL_LINE: unreachable on a real re.Pattern */
    }
    if (count <= 1) {
        return PyObject_CallMethod(compiled, "findall", "O", source);
    }
    PyObject *iterator = PyObject_CallMethod(compiled, "finditer", "O", source);
    if (iterator == NULL) { /* GCOVR_EXCL_BR_LINE: finditer over a str cannot raise */
        return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *out = PyList_New(0);
    if (out == NULL) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(iterator); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *match;
    int error = 0;
    while ((match = PyIter_Next(iterator)) != NULL) {
        PyObject *whole = PyObject_CallMethod(match, "group", "i", 0);
        Py_DECREF(match);
        if (whole == NULL || PyList_Append(out, whole) < 0) { /* GCOVR_EXCL_BR_LINE: group(0)/append cannot fail */
            Py_XDECREF(whole);                                /* GCOVR_EXCL_LINE: allocation-failure path */
            error = 1;                                        /* GCOVR_EXCL_LINE: allocation-failure path */
            break;                                            /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        Py_DECREF(whole);
    }
    Py_DECREF(iterator);
    if (error) {        /* GCOVR_EXCL_BR_LINE: the loop body only breaks on unforceable allocation failure */
        Py_DECREF(out); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return out;
}

/* The first match of compiled over source as a str (its one capturing group when
   the pattern has exactly one, else the whole match), or a new reference to
   fallback when nothing matches. */
static PyObject *regex_find_first(PyObject *compiled, PyObject *source, PyObject *fallback) {
    PyObject *match = PyObject_CallMethod(compiled, "search", "O", source);
    if (match == NULL) { /* GCOVR_EXCL_BR_LINE: search over a str cannot raise */
        return NULL;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (match == Py_None) {
        Py_DECREF(match);
        return Py_NewRef(fallback);
    }
    long count = pattern_group_count(compiled);
    if (count < 0) {      /* GCOVR_EXCL_BR_LINE: .groups is always a readable non-negative int */
        Py_DECREF(match); /* GCOVR_EXCL_LINE: unreachable on a real re.Pattern */
        return NULL;      /* GCOVR_EXCL_LINE: unreachable on a real re.Pattern */
    }
    PyObject *value = PyObject_CallMethod(match, "group", "i", count == 1 ? 1 : 0);
    Py_DECREF(match);
    return value;
}

/* Resolve the optional attr keyword into a UTF-8 name for a lookup on tree (the caller
   frees it with PyMem_Free), leaving *name NULL when the regex should run over text. A
   non-str, non-None attr raises TypeError. Returns 0, or -1 with an exception. */
static int regex_attr_name(th_tree *tree, PyObject *attr_obj, char **name, Py_ssize_t *name_len) {
    *name = NULL;
    *name_len = 0;
    if (attr_obj == NULL || attr_obj == Py_None) {
        return 0;
    }
    *name = attr_key_utf8(tree, attr_obj, name_len);
    return *name == NULL ? -1 : 0;
}

TH_NODE_API(, PyObject *, node_re, (PyObject * self, PyObject *args, PyObject *kwds), (self, args, kwds),
            (PyObject * self, PyObject *args, PyObject *kwds), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    static char *kw[] = {"", "attr", NULL};
    PyObject *pattern;
    PyObject *attr_obj = NULL;
    if (!PyArg_ParseTupleAndKeywords(args, kwds, "O|$O:re", kw, &pattern, &attr_obj)) {
        return NULL;
    }
    char *attr_name;
    Py_ssize_t attr_len;
    if (regex_attr_name(tree_of(self), attr_obj, &attr_name, &attr_len) < 0) {
        return NULL;
    }
    module_state *state = state_of(self);
    PyObject *compiled = coerce_pattern(state, pattern);
    if (compiled == NULL) {
        PyMem_Free(attr_name);
        return NULL;
    }
    int absent;
    NodeObject *node = (NodeObject *)self;
    PyObject *source = regex_source(node->handle, tree_of(self), node->node, attr_name, attr_len, &absent);
    PyMem_Free(attr_name);
    if (absent) {
        Py_DECREF(compiled);
        return PyList_New(0);
    }
    if (source == NULL) {    /* GCOVR_EXCL_BR_LINE: with absent ruled out, only an allocation failure reaches here */
        Py_DECREF(compiled); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *result = regex_find_all(compiled, source);
    Py_DECREF(compiled);
    Py_DECREF(source);
    return result;
}

TH_NODE_API(, PyObject *, node_re_first, (PyObject * self, PyObject *args, PyObject *kwds), (self, args, kwds),
            (PyObject * self, PyObject *args, PyObject *kwds), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    static char *kw[] = {"", "default", "attr", NULL};
    PyObject *pattern;
    PyObject *fallback = Py_None;
    PyObject *attr_obj = NULL;
    if (!PyArg_ParseTupleAndKeywords(args, kwds, "O|O$O:re_first", kw, &pattern, &fallback, &attr_obj)) {
        return NULL;
    }
    char *attr_name;
    Py_ssize_t attr_len;
    if (regex_attr_name(tree_of(self), attr_obj, &attr_name, &attr_len) < 0) {
        return NULL;
    }
    module_state *state = state_of(self);
    PyObject *compiled = coerce_pattern(state, pattern);
    if (compiled == NULL) {
        PyMem_Free(attr_name);
        return NULL;
    }
    int absent;
    NodeObject *node = (NodeObject *)self;
    PyObject *source = regex_source(node->handle, tree_of(self), node->node, attr_name, attr_len, &absent);
    PyMem_Free(attr_name);
    if (absent) {
        Py_DECREF(compiled);
        return Py_NewRef(fallback);
    }
    if (source == NULL) {    /* GCOVR_EXCL_BR_LINE: with absent ruled out, only an allocation failure reaches here */
        Py_DECREF(compiled); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *result = regex_find_first(compiled, source, fallback);
    Py_DECREF(compiled);
    Py_DECREF(source);
    return result;
}

/* Return the compiled program for arg from handle's per-tree cache, compiling and
   inserting it on a miss (most recent first, capped at XPATH_CACHE_CAP). The program
   is tree-independent, so an entry never goes stale. The caller must hold the handle's
   critical section and have type-checked arg; the returned pointer is borrowed. NULL
   with a Python error set on a compile error. */
static xp_program *cached_xpath_compile(HandleObject *handle, PyObject *arg, PyObject *depth_error) {
    for (int index = 0; index < handle->xpath_cache_len; index++) {
        xpath_cache_entry entry = handle->xpath_cache[index];
        if (entry.key != arg && PyUnicode_Compare(entry.key, arg) != 0) {
            continue;
        }
        memmove(&handle->xpath_cache[1], &handle->xpath_cache[0], (size_t)index * sizeof(xpath_cache_entry));
        handle->xpath_cache[0] = entry;
        return entry.prog;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(arg);
    Py_UCS4 *src = PyUnicode_AsUCS4Copy(arg);
    if (src == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE */
    }
    char err[128];
    xp_program *prog = xp_compile(src, len, err, sizeof(err), depth_error);
    PyMem_Free(src);
    if (prog == NULL) {
        if (!PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: allocation error */
            PyErr_SetString(PyExc_ValueError, err);
        }
        return NULL;
    }
    if (handle->xpath_cache == NULL) {
        handle->xpath_cache = PyMem_Malloc(sizeof(xpath_cache_entry) * XPATH_CACHE_CAP);
        if (handle->xpath_cache == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            xp_free(prog);                 /* GCOVR_EXCL_LINE: allocation-failure path */
            PyErr_NoMemory();              /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    if (handle->xpath_cache_len == XPATH_CACHE_CAP) {
        xpath_cache_entry *evicted = &handle->xpath_cache[XPATH_CACHE_CAP - 1];
        xp_free(evicted->prog);
        Py_DECREF(evicted->key);
    } else {
        handle->xpath_cache_len++;
    }
    memmove(&handle->xpath_cache[1], &handle->xpath_cache[0],
            (size_t)(handle->xpath_cache_len - 1) * sizeof(xpath_cache_entry));
    handle->xpath_cache[0] = (xpath_cache_entry){Py_NewRef(arg), prog};
    return prog;
}

/* Marshal one evaluated node-set item: a namespace node and an attribute
   to their string value as str, a text node to its data as str, any other node to its
   element/comment/... wrapper. */
PyObject *turbohtml_register_xpath_string(PyObject *module, PyObject *type) {
    module_state *state = PyModule_GetState(module);
    Py_XSETREF(state->xpath_string_type, Py_NewRef(type));
    Py_RETURN_NONE;
}

/* Live frames past which a call into Python finds a pinned node through one index instead of each frame's own map.
   Common expressions stay below it and pay nothing for the index; nested predicates and operators can stack up to
   XP_MAX_DEPTH frames, where probing every frame for every pinned node costs the depth over again. */
#define XPATH_PIN_INDEX_FRAMES 16

/* A wrapper the live frames pin and how many of them hold it; the slot outlives them, empty, for the next to pin. */
typedef struct {
    PyObject *wrapper;
    size_t frames;
} xpath_index_pin;

typedef struct {
    th_node_map nodes[2]; /* a node's owner, and a text node's parent */
    xpath_index_pin *pins;
    size_t len;
    size_t cap;
} xpath_pin_index;

typedef struct xpath_ext_ctx {
    PyObject *extensions; /* {(None, name): callable}; only set when non-empty */
    PyObject *handle;
    module_state *state;
    th_tree *tree;
    PyObject **retained;
    size_t retained_len;
    size_t retained_cap;
    th_node_map owners;
    th_node_map text_parents;
    struct xpath_ext_ctx *previous;
    struct xpath_frame_pins **frames;
    size_t frame_count;
    xpath_pin_index *index; /* every frame's pins, once the frames first reach XPATH_PIN_INDEX_FRAMES */
} xpath_ext_ctx;

typedef struct xpath_frame_pins {
    uint64_t activation;
    size_t references;
    Py_ssize_t appended;
    Py_ssize_t results;
    xpath_ext_ctx pins;
} xpath_frame_pins;

static PyObject *xpath_owned_node(xpath_ext_ctx *ec, th_node *node);
static PyObject *xpath_text_parent(xpath_ext_ctx *ec, th_node *node);

static PyObject *xpath_item_to_py(module_state *state, PyObject *handle, th_tree *tree, xp_item item) {
    if (item.attr == -1 && item.node->type == TH_NODE_ELEMENT) {
        return element_wrap(state, handle, item.node);
    }
    if (xp_is_namespace(item.attr)) {
        const char *prefix;
        Py_ssize_t prefix_len;
        const char *uri = "";
        Py_ssize_t uri_len = 0;
        if (xp_namespace_parts(tree, item, &prefix, &prefix_len, &uri, &uri_len) < 0) { /* GCOVR_EXCL_BR_LINE */
            return PyErr_NoMemory();                                                    /* GCOVR_EXCL_LINE */
        }
        return PyUnicode_DecodeUTF8(uri, uri_len, "strict");
    }
    if (xp_is_attribute(item.attr)) {
        const th_node_attr *attr = xp_item_attribute(tree, item);
        return attr->value == NULL ? PyUnicode_New(0, 0) : ucs4_to_str(attr->value, attr->value_len);
    }
    if (xp_is_text(item.node)) {
        /* two calls, so each inlines its accessor */
        return xp_text_is_run(item.node) ? str_from_accessor(xp_text_string, tree, item.node)
                                         : str_from_accessor(th_node_data, tree, item.node);
    }
    return node_wrap(state, handle, item.node);
}

/* Translate an XPath evaluation status into a Python error: -4 a TypeError (a value where a
   node-set is required), -5 an XPathDepthError (an expression nested past the evaluator cap),
   -3 a ValueError (an unbound variable or an unbound prefix), -1 an allocation failure or an
   already-set exception (an unknown function, a wrong-arity call, a malformed regex, or an
   extension failure). */
static void *xpath_raise_status(module_state *state, int status, const char *feature) {
    if (PyErr_Occurred()) { /* a borrowed Python call already set the exception (regex, unknown function, ...) */
        return NULL;
    }
    if (status == -4) {
        PyErr_Format(PyExc_TypeError, "xpath: %s", feature);
        return NULL;
    }
    if (status == -5) {
        PyErr_Format(state->xpath_depth_error, "xpath: %s", feature);
        return NULL;
    }
    if (status == -3) { /* GCOVR_EXCL_BR_LINE: the remaining status -1 is an allocation failure */
        PyErr_Format(PyExc_ValueError, "xpath: %s", feature);
        return NULL;
    }
    return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: status == -1 is an allocation failure that cannot be forced */
}

static PyObject *xpath_scalar_to_py(const xp_result *result) {
    if (result->kind == XP_NUMBER) {
        return PyFloat_FromDouble(result->number);
    }
    if (result->kind == XP_STRING) {
        return ucs4_to_str(result->string, result->string_len);
    }
    return PyBool_FromLong(result->boolean);
}

/* Evaluate an expression and marshal it to a Python object: a node-set becomes a
   list (elements as Element, attribute/text values as str); a scalar becomes the
   matching float / str / bool. */
static int xpath_pyobject_to_scalar(PyObject *obj, xp_result *out);

typedef struct {
    PyObject *value;
    PyObject *parent;
    PyObject *attrname;
} xpath_snapshot_item;

typedef struct {
    xpath_snapshot_item *items;
    Py_ssize_t len;
} xpath_snapshot;

static void xpath_snapshot_free(xpath_snapshot *snapshot) {
    for (Py_ssize_t index = 0; index < snapshot->len; index++) {
        Py_XDECREF(snapshot->items[index].value);
        Py_XDECREF(snapshot->items[index].parent);
        Py_XDECREF(snapshot->items[index].attrname);
    }
    PyMem_Free(snapshot->items);
}

static int xpath_snapshot_prepare(module_state *state, PyObject *handle, th_tree *tree, int smart_strings,
                                  const xp_nodeset *nodes, xpath_snapshot *snapshot, xpath_ext_ctx *ec) {
    if (nodes->len == 0) {
        return 0;
    }
    snapshot->items = PyMem_Calloc((size_t)nodes->len, sizeof(xpath_snapshot_item));
    if (snapshot->items == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();          /* GCOVR_EXCL_LINE */
        return -1;                 /* GCOVR_EXCL_LINE */
    }
    snapshot->len = nodes->len;
    /* GC and smart-string constructors can adopt nodes before later results are wrapped. */
    for (Py_ssize_t index = 0; index < nodes->len; index++) {
        xp_item source = nodes->items[index];
        snapshot->items[index].value = ec != NULL && source.attr == -1 && !xp_is_text(source.node)
                                           ? xpath_owned_node(ec, source.node)
                                           : xpath_item_to_py(state, handle, tree, source);
        if (snapshot->items[index].value == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                              /* GCOVR_EXCL_LINE */
        }
        if (!smart_strings) {
            continue;
        }
        if (xp_is_attribute(source.attr) || xp_is_text(source.node)) {
            PyObject *parent = ec == NULL ? NULL : xpath_text_parent(ec, source.node);
            th_node *owner = xp_is_attribute(source.attr) ? source.node : source.node->parent;
            snapshot->items[index].parent = parent != NULL ? Py_NewRef(parent)
                                            : ec != NULL   ? xpath_owned_node(ec, owner)
                                                           : node_wrap(state, handle, owner);
            if (snapshot->items[index].parent == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                               /* GCOVR_EXCL_LINE */
            }
            if (xp_is_attribute(source.attr)) {
                Py_ssize_t length;
                const char *name = xp_item_attr_name(tree, source, &length);
                snapshot->items[index].attrname = PyUnicode_DecodeUTF8(name, length, "surrogatepass");
                if (snapshot->items[index].attrname == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1;                                 /* GCOVR_EXCL_LINE */
                }
            }
        }
    }
    return 0;
}

static PyObject *xpath_snapshot_materialize(module_state *state, const xpath_snapshot *snapshot) {
    PyObject *out = PyList_New(snapshot->len);
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;   /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < snapshot->len; index++) {
        xpath_snapshot_item item = snapshot->items[index];
        PyObject *value;
        if (item.parent == NULL) {
            value = Py_NewRef(item.value);
        } else {
            value = PyObject_CallFunction(state->xpath_string_type, "OOOO", item.value, item.parent,
                                          item.attrname == NULL ? Py_False : Py_True,
                                          item.attrname == NULL ? Py_None : item.attrname);
            if (value == NULL) { /* GCOVR_EXCL_BR_LINE: smart-string allocation failure */
                Py_CLEAR(out);   /* GCOVR_EXCL_LINE */
                return NULL;     /* GCOVR_EXCL_LINE */
            }
        }
        PyList_SET_ITEM(out, index, value);
    }
    return out;
}

static TH_NOINLINE PyObject *xpath_snapshot_to_py(module_state *state, PyObject *handle, th_tree *tree,
                                                  int smart_strings, const xp_nodeset *nodes, xpath_ext_ctx *ec) {
    xpath_snapshot snapshot = {0};
    int prepared = xpath_snapshot_prepare(state, handle, tree, smart_strings, nodes, &snapshot, ec);
    if (prepared < 0) {                 /* GCOVR_EXCL_BR_LINE: allocation failure */
        xpath_snapshot_free(&snapshot); /* GCOVR_EXCL_LINE */
        return NULL;                    /* GCOVR_EXCL_LINE */
    }
    PyObject *out = xpath_snapshot_materialize(state, &snapshot);
    xpath_snapshot_free(&snapshot);
    return out;
}

static int xpath_extension_retain(xpath_ext_ctx *ec, PyObject *object) {
    if (ec->retained_len == ec->retained_cap) {
        size_t capacity;
        size_t bytes;
        int grew = th_grow_cap(ec->retained_len + 1, ec->retained_cap, 8, sizeof(PyObject *), &capacity, &bytes);
        if (!grew) {          /* GCOVR_EXCL_BR_LINE: size overflow */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation size overflow */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        PyObject **retained = PyMem_Realloc(ec->retained, bytes);
        if (retained == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();   /* GCOVR_EXCL_LINE */
            return -1;          /* GCOVR_EXCL_LINE */
        }
        ec->retained = retained;
        ec->retained_cap = capacity;
    }
    ec->retained[ec->retained_len++] = Py_NewRef(object);
    return 0;
}

static PyObject *xpath_retained_node(xpath_ext_ctx *ec, th_node *node, int parent) {
    Py_ssize_t index = th_node_map_find(parent ? &ec->text_parents : &ec->owners, node);
    if (index != 0) {
        return ec->retained[index - 1];
    }
    if (ec->index != NULL) {
        index = th_node_map_find(&ec->index->nodes[parent], node);
        return index != 0 ? ec->index->pins[index - 1].wrapper : NULL;
    }
    for (size_t frame = 0; frame < ec->frame_count; frame++) {
        TH_WORK_STEP();
        xpath_ext_ctx *pins = &ec->frames[frame]->pins;
        index = th_node_map_find(parent ? &pins->text_parents : &pins->owners, node);
        if (index != 0) {
            return pins->retained[index - 1];
        }
    }
    return NULL;
}

static PyObject *xpath_text_parent(xpath_ext_ctx *ec, th_node *node) {
    return xpath_retained_node(ec, node, 1);
}

static PyObject *xpath_owned_node(xpath_ext_ctx *ec, th_node *node) {
    if (node == NULL) {
        return Py_NewRef(Py_None);
    }
    PyObject *owner = xpath_retained_node(ec, node, 0);
    return owner != NULL ? Py_NewRef(owner) : node_wrap(ec->state, ec->handle, node);
}

/* Count one more frame pinning node; the index keeps the wrapper while any frame does. */
static int xpath_index_hold(xpath_pin_index *index, const th_node *node, int parent, PyObject *wrapper) {
    Py_ssize_t slot = th_node_map_find(&index->nodes[parent], node);
    if (slot == 0) {
        if (index->len == index->cap) {
            size_t capacity;
            size_t bytes;
            int grew = th_grow_cap(index->len + 1, index->cap, 8, sizeof(xpath_index_pin), &capacity, &bytes);
            if (!grew) {          /* GCOVR_EXCL_BR_LINE: size overflow */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation size overflow */
                return -1;        /* GCOVR_EXCL_LINE */
            }
            xpath_index_pin *pins = PyMem_Realloc(index->pins, bytes);
            if (pins == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
                return -1;        /* GCOVR_EXCL_LINE */
            }
            index->pins = pins;
            index->cap = capacity;
        }
        slot = (Py_ssize_t)index->len + 1;
        if (th_node_map_insert(&index->nodes[parent], node, slot) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();                                            /* GCOVR_EXCL_LINE */
            return -1;                                                   /* GCOVR_EXCL_LINE */
        }
        index->pins[index->len++] = (xpath_index_pin){0};
    }
    xpath_index_pin *pin = &index->pins[slot - 1];
    if (pin->frames++ == 0) {
        pin->wrapper = Py_NewRef(wrapper);
    }
    return 0;
}

/* Count every node a frame pins, each held by the wrapper its map's value names in the frame. */
static int xpath_index_hold_frame(xpath_pin_index *index, const xpath_ext_ctx *pins) {
    for (int parent = 0; parent < 2; parent++) {
        const th_node_map *held = parent ? &pins->text_parents : &pins->owners;
        for (size_t slot = 0; slot < held->capacity; slot++) {
            const th_node_map_entry *entry = &held->entries[slot];
            if (entry->node == NULL) {
                continue;
            }
            int status = xpath_index_hold(index, entry->node, parent, pins->retained[entry->value - 1]);
            if (status < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;    /* GCOVR_EXCL_LINE */
            }
        }
    }
    return 0;
}

/* A frame's pins go away: uncount each node they held. */
static void xpath_index_release_frame(xpath_pin_index *index, const xpath_ext_ctx *pins) {
    for (int parent = 0; parent < 2; parent++) {
        const th_node_map *held = parent ? &pins->text_parents : &pins->owners;
        for (size_t slot = 0; slot < held->capacity; slot++) {
            if (held->entries[slot].node == NULL) {
                continue;
            }
            xpath_index_pin *pin = &index->pins[th_node_map_find(&index->nodes[parent], held->entries[slot].node) - 1];
            if (--pin->frames == 0) {
                Py_SETREF(pin->wrapper, NULL);
            }
        }
    }
}

static void xpath_index_free(xpath_pin_index *index) {
    for (size_t slot = 0; slot < index->len; slot++) {
        Py_XDECREF(index->pins[slot].wrapper);
    }
    PyMem_Free(index->pins);
    PyMem_Free(index->nodes[0].entries);
    PyMem_Free(index->nodes[1].entries);
    PyMem_Free(index);
}

/* The live frames reached XPATH_PIN_INDEX_FRAMES: index the pins of every frame still held. Every frame made from now
   until the evaluation ends counts its own pins in the index too. */
static int xpath_index_start(xpath_ext_ctx *ec) {
    ec->index = PyMem_Calloc(1, sizeof(xpath_pin_index));
    if (ec->index == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();    /* GCOVR_EXCL_LINE */
        return -1;           /* GCOVR_EXCL_LINE */
    }
    for (size_t index = 0; index < ec->frame_count; index++) {
        if (xpath_index_hold_frame(ec->index, &ec->frames[index]->pins) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
            return -1;                                                         /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

static int xpath_capture_owner(void *context, th_node *node) {
    xpath_ext_ctx *ec = context;
    if (th_node_map_find(&ec->owners, node) != 0) {
        return 0;
    }
    xpath_ext_ctx *previous = ec->previous != NULL ? ec->previous : ec;
    PyObject *wrapped = xpath_owned_node(previous, node);
    if (wrapped == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;         /* GCOVR_EXCL_LINE */
    }
    int status = xpath_extension_retain(ec, wrapped);
    Py_DECREF(wrapped);
    if (status < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;    /* GCOVR_EXCL_LINE */
    }
    if (th_node_map_insert(&ec->owners, node, (Py_ssize_t)ec->retained_len) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
        PyErr_NoMemory();                                                          /* GCOVR_EXCL_LINE */
        return -1;                                                                 /* GCOVR_EXCL_LINE */
    }
    if (xp_is_text(node)) {
        PyObject *prior = xpath_text_parent(previous, node);
        PyObject *parent = prior != NULL ? Py_NewRef(prior) : xpath_owned_node(previous, node->parent);
        if (parent == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        status = xpath_extension_retain(ec, parent);
        Py_DECREF(parent);
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;    /* GCOVR_EXCL_LINE */
        }
        int inserted = th_node_map_insert(&ec->text_parents, node, (Py_ssize_t)ec->retained_len);
        if (inserted < 0) {   /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

/* xpath_capture_owner for a frame the evaluation's index counts: the wrappers it retains, the node's own and then a
   text node's parent, are counted in the index as well. */
static int xpath_capture_counted(void *context, th_node *node) {
    xpath_ext_ctx *ec = context;
    size_t taken = ec->retained_len;
    if (xpath_capture_owner(ec, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                           /* GCOVR_EXCL_LINE */
    }
    for (size_t parent = 0; taken + parent < ec->retained_len; parent++) {
        int held = xpath_index_hold(ec->previous->index, node, (int)parent, ec->retained[taken + parent]);
        if (held < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;  /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

static void xpath_extension_clear(xpath_ext_ctx *ec) {
    for (size_t index = 0; index < ec->retained_len; index++) {
        Py_DECREF(ec->retained[index]);
    }
    PyMem_Free(ec->retained);
    PyMem_Free(ec->owners.entries);
    PyMem_Free(ec->text_parents.entries);
    for (size_t index = 0; index < ec->frame_count; index++) {
        xpath_frame_pins *frame = ec->frames[index];
        if (--frame->references == 0) {
            xpath_extension_clear(&frame->pins);
            PyMem_Free(frame);
        }
    }
    PyMem_Free(ec->frames);
}

/* An evaluation ends: its context goes away, and with it the index its frames started, which still counts the pins of
   the frames held at the end. */
static void xpath_evaluation_clear(xpath_ext_ctx *ec) {
    xpath_extension_clear(ec);
    if (ec->index != NULL) {
        xpath_index_free(ec->index);
    }
}

/* Pin into current the nodes of one live frame: every node of a frame new since the last call (pins NULL), or the
   results and appended nodes a frame the last call kept has gained since. */
static inline int xpath_pin_frame(xpath_ext_ctx *ec, xpath_ext_ctx *current, const xp_live_frame *active,
                                  xpath_frame_pins *pins, int (*capture)(void *, th_node *)) {
    if (pins == NULL) {
        pins = PyMem_Calloc(1, sizeof(xpath_frame_pins));
        if (pins == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        pins->activation = xp_live_id(active);
        pins->references = 1;
        pins->pins = (xpath_ext_ctx){.handle = ec->handle, .state = ec->state, .tree = ec->tree, .previous = ec};
        current->frames[current->frame_count++] = pins;
        if (xp_visit_frame_nodes(active, capture, &pins->pins) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                                /* GCOVR_EXCL_LINE */
        }
        pins->pins.previous = NULL;
        pins->appended = xp_live_append_count(active);
        pins->results = xp_live_result_count(active);
        return 0;
    }
    current->frames[current->frame_count++] = pins;
    if (pins->results < xp_live_result_count(active)) {
        pins->pins.previous = ec;
        int visited = xp_visit_frame_results(active, pins->results, capture, &pins->pins);
        pins->pins.previous = NULL;
        if (visited < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;     /* GCOVR_EXCL_LINE */
        }
        pins->results = xp_live_result_count(active);
    }
    if (pins->appended < xp_live_append_count(active)) {
        pins->pins.previous = ec;
        int visited = xp_visit_frame_append(active, pins->appended, capture, &pins->pins);
        pins->pins.previous = NULL;
        if (visited < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;     /* GCOVR_EXCL_LINE */
        }
        pins->appended = xp_live_append_count(active);
    }
    return 0;
}

/* The pinning of xpath_before_python once the evaluation has an index: every pin counts in it, and since the held
   frames run from the innermost out like the live ones and a frame entered later has the larger id, one pass over both
   pairs them. A frame only the last call held is freed with it, so its pins stop counting. */
static int xpath_pin_counted_frames(xpath_ext_ctx *ec, xpath_ext_ctx *current, const xp_live_frame *frame) {
    size_t held = 0;
    for (const xp_live_frame *active = frame; active != NULL; active = xp_live_previous(active)) {
        while (held < ec->frame_count && ec->frames[held]->activation > xp_live_id(active)) {
            TH_WORK_STEP();
            held++;
        }
        xpath_frame_pins *pins = NULL;
        if (held < ec->frame_count && ec->frames[held]->activation == xp_live_id(active)) {
            pins = ec->frames[held];
            pins->references++;
        }
        if (xpath_pin_frame(ec, current, active, pins, xpath_capture_counted) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            return -1;                                                               /* GCOVR_EXCL_LINE */
        }
    }
    for (size_t index = 0; index < ec->frame_count; index++) {
        if (ec->frames[index]->references == 1) {
            xpath_index_release_frame(ec->index, &ec->frames[index]->pins);
        }
    }
    return 0;
}

static int xpath_before_python(void *context, const xp_live_frame *frame) {
    xpath_ext_ctx *ec = context;
    xpath_ext_ctx current = {
        .extensions = ec->extensions, .handle = ec->handle, .state = ec->state, .tree = ec->tree, .previous = ec};
    size_t count = 0;
    for (const xp_live_frame *active = frame; active != NULL; active = xp_live_previous(active)) {
        count++;
    }
    if (count >= XPATH_PIN_INDEX_FRAMES && ec->index == NULL) {
        if (xpath_index_start(ec) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                   /* GCOVR_EXCL_LINE */
        }
    }
    current.frames = PyMem_Malloc(count * sizeof(xpath_frame_pins *));
    if (current.frames == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();         /* GCOVR_EXCL_LINE */
        return -1;                /* GCOVR_EXCL_LINE */
    }
    if (ec->index != NULL) {
        if (xpath_pin_counted_frames(ec, &current, frame) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            xpath_extension_clear(&current);                     /* GCOVR_EXCL_LINE */
            return -1;                                           /* GCOVR_EXCL_LINE */
        }
    } else {
        for (const xp_live_frame *active = frame; active != NULL; active = xp_live_previous(active)) {
            xpath_frame_pins *pins = NULL;
            for (size_t index = 0; index < ec->frame_count; index++) {
                TH_WORK_STEP();
                xpath_frame_pins *prior = ec->frames[index];
                if (prior->activation == xp_live_id(active)) {
                    pins = prior;
                    pins->references++;
                    break;
                }
            }
            if (xpath_pin_frame(ec, &current, active, pins, xpath_capture_owner) < 0) { /* GCOVR_EXCL_BR_LINE */
                xpath_extension_clear(&current); /* GCOVR_EXCL_LINE: allocation failure */
                return -1;                       /* GCOVR_EXCL_LINE */
            }
        }
    }
    xpath_ext_ctx previous = *ec;
    current.previous = NULL;
    current.index = previous.index;
    *ec = current;
    xpath_extension_clear(&previous);
    return 0;
}

/* Grow `set` by one node (attr -1, the node itself), doubling capacity as needed. */
static int xpath_nodeset_push(xp_nodeset *set, th_node *node) {
    if (set->len == set->cap) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)set->cap + 1, (size_t)set->cap, 8, sizeof(xp_item), &cap, &bytes);
        if (!grew) {          /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return -1;        /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        xp_item *grown = PyMem_Realloc(set->items, bytes);
        if (grown == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        set->items = grown;
        set->cap = (Py_ssize_t)cap;
    }
    set->items[set->len].node = node;
    set->items[set->len].attr = -1;
    set->len++;
    return 0;
}

/* Returned nodes must belong to the evaluation arena. */
static int xpath_check_result_owner(xpath_ext_ctx *ec, PyObject *obj) {
    if (!node_owned_by((NodeObject *)obj, ec->handle)) {
        PyErr_SetString(PyExc_ValueError, "xpath extension returned a node from a different document");
        return -1;
    }
    return 0;
}

static int xpath_append_result_node(xpath_ext_ctx *ec, PyObject *obj, xp_nodeset *set) {
    if (xpath_check_result_owner(ec, obj) < 0) {
        return -1;
    }
    /* the XPath data model has no node for a document type declaration (XPath 1.0 section 5) */
    if (((NodeObject *)obj)->node->type == TH_NODE_DOCTYPE) {
        PyErr_SetString(PyExc_ValueError, "xpath extension returned a doctype, which is not an XPath node");
        return -1;
    }
    /* a later member of a text run is the run's text node, which its first member stands for */
    th_node *node = xp_text_head(((NodeObject *)obj)->node);
    if (xpath_capture_owner(ec, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                           /* GCOVR_EXCL_LINE */
    }
    return xpath_nodeset_push(set, node);
}

/* Marshal an extension's return value into an xp_result: a Python scalar keeps the
   str/int/float/bool conversion; a single node or an iterable of nodes becomes
   a node-set (issue #265). */
static int xpath_extension_result(xpath_ext_ctx *ec, PyObject *obj, xp_result *out) {
    if (PyBool_Check(obj) || PyLong_Check(obj) || PyFloat_Check(obj) || PyUnicode_Check(obj)) {
        return xpath_pyobject_to_scalar(obj, out);
    }
    memset(out, 0, sizeof(*out));
    out->kind = XP_NODESET;
    if (is_node(obj, ec->state)) {
        return xpath_append_result_node(ec, obj, &out->nodes);
    }
    PyObject *iterator = PyObject_GetIter(obj);
    if (iterator == NULL) {
        PyErr_Format(PyExc_TypeError,
                     "xpath extension result must be str, int, float, bool, a node, or an iterable of nodes, "
                     "not %.80s",
                     Py_TYPE(obj)->tp_name);
        return -1;
    }
    xpath_ext_ctx yielded = {0};
    int status = -1;
    PyObject *item;
    while ((item = PyIter_Next(iterator)) != NULL) {
        if (!is_node(item, ec->state)) {
            PyErr_Format(PyExc_TypeError,
                         "xpath extension result must be str, int, float, bool, a node, or an iterable of nodes, "
                         "not %.80s",
                         Py_TYPE(item)->tp_name);
            Py_DECREF(item);
            goto done;
        }
        if (xpath_check_result_owner(ec, item) < 0) {
            Py_DECREF(item);
            goto done;
        }
        int rc = xpath_extension_retain(&yielded, item);
        Py_DECREF(item);
        if (rc < 0) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
            goto done; /* GCOVR_EXCL_LINE */
        }
    }
    if (PyErr_Occurred()) {
        goto done;
    }
    for (size_t index = 0; index < yielded.retained_len; index++) {
        if (xpath_append_result_node(ec, yielded.retained[index], &out->nodes) < 0) {
            xp_result_free(out);
            goto done;
        }
    }
    status = 0;
done:
    Py_DECREF(iterator);
    xpath_extension_clear(&yielded);
    return status;
}

/* SimpleNamespace(context_node=node): the lightweight context lxml extensions
   read .context_node off. */
static PyObject *xpath_extension_context(PyObject *element) {
    PyObject *types = PyImport_ImportModule("types");
    if (types == NULL) { /* GCOVR_EXCL_BR_LINE: the types import cannot be forced to fail */
        return NULL;     /* GCOVR_EXCL_LINE */
    }
    PyObject *ns_type = PyObject_GetAttrString(types, "SimpleNamespace");
    Py_DECREF(types);
    if (ns_type == NULL) { /* GCOVR_EXCL_BR_LINE: SimpleNamespace is always present */
        return NULL;       /* GCOVR_EXCL_LINE */
    }
    PyObject *context = PyObject_CallNoArgs(ns_type);
    Py_DECREF(ns_type);
    if (context == NULL) { /* GCOVR_EXCL_BR_LINE: a SimpleNamespace allocation cannot be forced */
        return NULL;       /* GCOVR_EXCL_LINE */
    }
    if (PyObject_SetAttrString(context, "context_node", element) < 0) { /* GCOVR_EXCL_BR_LINE: cannot be forced */
        Py_DECREF(context);                                             /* GCOVR_EXCL_LINE */
        return NULL;                                                    /* GCOVR_EXCL_LINE */
    }
    return context;
}

/* xp_extension_fn: resolve `name` against the (None, name) extension keys and run
   the callable over the marshaled context and arguments. */
static int xpath_call_extension(void *vctx, xp_item item, const Py_UCS4 *name, Py_ssize_t name_len,
                                const xp_result *args, int argc, xp_result *out) {
    xpath_ext_ctx *ec = vctx;
    typedef struct {
        xpath_snapshot nodes;
        PyObject *scalar;
    } argument;
    argument *values = argc == 0 ? NULL : PyMem_Calloc((size_t)argc, sizeof(argument));
    if (argc != 0 && values == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();              /* GCOVR_EXCL_LINE */
        return -1;                     /* GCOVR_EXCL_LINE */
    }
    int status = -1;
    PyObject *element = xpath_owned_node(ec, item.node);
    PyObject *func = NULL;
    PyObject *call_args = NULL;
    if (element == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        goto done;         /* GCOVR_EXCL_LINE */
    }
    for (int index = 0; index < argc; index++) {
        if (args[index].kind == XP_NODESET) {
            int prepared = xpath_snapshot_prepare(ec->state, ec->handle, ec->tree, 0, &args[index].nodes,
                                                  &values[index].nodes, ec);
            if (prepared < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                goto done;      /* GCOVR_EXCL_LINE */
            }
        } else {
            values[index].scalar = xpath_scalar_to_py(&args[index]);
            if (values[index].scalar == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                goto done;                      /* GCOVR_EXCL_LINE */
            }
        }
    }
    PyObject *name_obj = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, name, name_len);
    if (name_obj == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        goto done;          /* GCOVR_EXCL_LINE */
    }
    PyObject *key = Py_BuildValue("(OO)", Py_None, name_obj);
    Py_DECREF(name_obj);
    if (key == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        goto done;     /* GCOVR_EXCL_LINE */
    }
    Py_BEGIN_CRITICAL_SECTION(ec->extensions);
    func = Py_XNewRef(PyDict_GetItem(ec->extensions, key));
    Py_END_CRITICAL_SECTION();
    Py_DECREF(key);
    if (func == NULL) {
        status = -2;
        goto done;
    }
    PyObject *context = xpath_extension_context(element);
    if (context == NULL) { /* GCOVR_EXCL_BR_LINE: import or allocation failure */
        goto done;         /* GCOVR_EXCL_LINE */
    }
    call_args = PyTuple_New((Py_ssize_t)argc + 1);
    if (call_args == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        Py_DECREF(context);  /* GCOVR_EXCL_LINE */
        goto done;           /* GCOVR_EXCL_LINE */
    }
    PyTuple_SET_ITEM(call_args, 0, context);
    for (int index = 0; index < argc; index++) {
        PyObject *arg = values[index].scalar != NULL ? Py_NewRef(values[index].scalar)
                                                     : xpath_snapshot_materialize(ec->state, &values[index].nodes);
        if (arg == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            goto done;     /* GCOVR_EXCL_LINE */
        }
        PyTuple_SET_ITEM(call_args, index + 1, arg);
    }
    PyObject *result = PyObject_CallObject(func, call_args);
    if (result == NULL) {
        goto done;
    }
    status = xpath_extension_result(ec, result, out);
    Py_DECREF(result);
done:
    Py_XDECREF(func);
    Py_XDECREF(call_args);
    Py_XDECREF(element);
    for (int index = 0; index < argc; index++) {
        xpath_snapshot_free(&values[index].nodes);
        Py_XDECREF(values[index].scalar);
    }
    PyMem_Free(values);
    return status;
}

/* Marshal an evaluated xp_result to a Python object under the held handle critical
   section: a node-set to a list (elements as nodes, attribute/text values as str),
   a scalar to its float / str / bool. Always frees *result. Returns the object (a
   new reference), or NULL with a Python error set on an allocation failure. */
static PyObject *xpath_result_to_py(module_state *state, PyObject *handle, th_tree *tree, int smart_strings,
                                    xp_result *result, xpath_ext_ctx *ec) {
    PyObject *out;
    if (result->kind == XP_NODESET) {
        if (ec != NULL) {
            out = xpath_snapshot_to_py(state, handle, tree, smart_strings, &result->nodes, ec);
        } else {
#if PY_VERSION_HEX < 0x030C0000 && !defined(PYPY_VERSION)
            out = xpath_snapshot_to_py(state, handle, tree, smart_strings, &result->nodes, NULL);
#else
            if (smart_strings) {
                out = xpath_snapshot_to_py(state, handle, tree, smart_strings, &result->nodes, NULL);
            } else {
                const Py_ssize_t count = result->nodes.len;
                const xp_item *items = result->nodes.items;
                out = PyList_New(count);
                if (out == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure */
                    xp_result_free(result); /* GCOVR_EXCL_LINE */
                    return NULL;            /* GCOVR_EXCL_LINE */
                }
#ifndef PYPY_VERSION
                PyObject **values = ((PyListObject *)out)->ob_item;
#endif
                for (Py_ssize_t index = 0; index < count; index++) {
                    xp_item source = items[index];
                    PyObject *item = source.attr == -1 && source.node->type == TH_NODE_ELEMENT
                                         ? element_wrap(state, handle, source.node)
                                         : xpath_item_to_py(state, handle, tree, source);
                    if (item == NULL) {         /* GCOVR_EXCL_BR_LINE: allocation failure */
                        Py_DECREF(out);         /* GCOVR_EXCL_LINE */
                        xp_result_free(result); /* GCOVR_EXCL_LINE */
                        return NULL;            /* GCOVR_EXCL_LINE */
                    }
#ifdef PYPY_VERSION
                    PyList_SET_ITEM(out, index, item);
#else
                    values[index] = item;
#endif
                }
            }
#endif
        }
    } else if (result->kind == XP_PYSTRING) {
        out = result->object; /* taken over, so xp_result_free has nothing to release */
    } else {
        out = xpath_scalar_to_py(result); /* NULL with the error set on an unforced allocation failure */
    }
    xp_result_free(result);
    return out;
}

static PyObject *xpath_eval_object(PyObject *self, PyObject *arg, const xp_bindings *vars,
                                   const xp_namespaces *namespaces, int smart_strings, PyObject *extensions) {
    if (!PyUnicode_Check(arg)) {
        PyErr_SetString(PyExc_TypeError, "xpath expression must be a str");
        return NULL;
    }
    module_state *state = state_of(self);
    PyObject *handle = Py_NewRef(((NodeObject *)self)->handle);
    Py_XINCREF(extensions);
    th_node *origin = ((NodeObject *)self)->node;
    const char *feature = NULL;
    PyObject *out = NULL;
    int status = 0;
    int compiled = 0;
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock: the compile cache and the eval read the tree */
    HandleObject *handle_obj = (HandleObject *)handle;
    th_tree *tree = handle_obj->tree;
    xpath_ext_ctx ext_ctx = {.extensions = extensions, .handle = handle, .state = state, .tree = tree};
    xp_program *prog = cached_xpath_compile(handle_obj, arg, state->xpath_depth_error);
    if (prog != NULL) {
        compiled = 1;
        int callbacks = xp_calls_python(prog, extensions != NULL);
        if (callbacks) {
            xp_retain(prog);
        }
        xp_result result;
        status = callbacks ? xp_eval_snapshot(prog, tree, origin, vars, namespaces, /* GCOVR_EXCL_BR_LINE: 3.14 */
                                              extensions != NULL ? xpath_call_extension : NULL, &ext_ctx,
                                              xpath_before_python, &result, &feature)
                           : xp_eval_object(prog, tree, origin, vars, namespaces, &result, &feature);
        if (status == 0) {
            out = xpath_result_to_py(state, handle, tree, smart_strings, &result, callbacks ? &ext_ctx : NULL);
        }
        if (callbacks) {
            xp_free(prog);
        }
    }
    xpath_evaluation_clear(&ext_ctx);
    Py_END_CRITICAL_SECTION();
    Py_XDECREF(extensions);
    Py_DECREF(handle);
    if (!compiled) {
        return NULL; /* a compile error left a Python exception set */
    }
    if (status < 0) {
        return xpath_raise_status(state, status, feature);
    }
    return out; /* the result, or NULL with an error set if marshaling hit an allocation failure */
}

/* Evaluate an already-compiled program against a context node, taking the node's
   handle critical section. prog is borrowed and re-entrant; the caller owns vars.
   Returns the result object, or NULL with a Python error set. Shared by the
   precompiled XPath object's call. */
/* GCOVR_EXCL_BR_START: handle objects are mortal */
static PyObject *xpath_run_program(module_state *state, PyObject *handle, th_node *origin, const xp_program *prog,
                                   const xp_bindings *vars, int smart_strings, PyObject *extensions) {
    Py_INCREF(handle);
    /* GCOVR_EXCL_BR_STOP */
    Py_XINCREF(extensions);
    const char *feature = NULL;
    PyObject *out = NULL;
    int status = 0;
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock: the eval reads the tree */
    HandleObject *handle_obj = (HandleObject *)handle;
    th_tree *tree = handle_obj->tree;
    xpath_ext_ctx ext_ctx = {.extensions = extensions, .handle = handle, .state = state, .tree = tree};
    int callbacks = xp_calls_python(prog, extensions != NULL);
    xp_result result;
    status = callbacks ? xp_eval_snapshot(prog, tree, origin, vars, NULL, /* GCOVR_EXCL_BR_LINE: 3.14 */
                                          extensions != NULL ? xpath_call_extension : NULL, &ext_ctx,
                                          xpath_before_python, &result, &feature)
                       : xp_eval_object(prog, tree, origin, vars, NULL, &result, &feature);
    if (status == 0) {
        out = xpath_result_to_py(state, handle, tree, smart_strings, &result, callbacks ? &ext_ctx : NULL);
    }
    xpath_evaluation_clear(&ext_ctx);
    Py_END_CRITICAL_SECTION();
    Py_XDECREF(extensions);
    Py_DECREF(handle);
    if (status < 0) {
        return xpath_raise_status(state, status, feature);
    }
    return out;
}

/* Convert a Python scalar to an xp_result. Both callers (variable and extension-result
   marshaling) check the type is bool/int/float/str before calling, so the final branch
   is str rather than a guarded case with an unreachable type error. */
static int xpath_pyobject_to_scalar(PyObject *obj, xp_result *out) {
    memset(out, 0, sizeof(*out));
    if (PyBool_Check(obj)) {
        out->kind = XP_BOOLEAN;
        out->boolean = obj == Py_True;
    } else if (PyLong_Check(obj) || PyFloat_Check(obj)) {
        double value = PyFloat_AsDouble(obj);
        if (value == -1.0 && PyErr_Occurred()) {
            return -1;
        }
        out->kind = XP_NUMBER;
        out->number = value;
    } else {
        Py_ssize_t length = PyUnicode_GET_LENGTH(obj);
        Py_UCS4 *buf = PyUnicode_AsUCS4Copy(obj);
        if (buf == NULL) { /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
            return -1;     /* GCOVR_EXCL_LINE */
        }
        out->kind = XP_STRING;
        out->string = buf;
        out->string_len = length;
    }
    return 0;
}

/* Append one Element's node to a node-set variable value. Its node pointer is only
   valid inside the tree being queried, so a node wrapped against a different handle
   (another document) is rejected rather than dereferenced into a foreign arena. */
static int xpath_push_element(PyObject *obj, module_state *state, PyObject *reference_handle, xp_nodeset *ns) {
    if (!is_node(obj, state)) {
        PyErr_Format(PyExc_TypeError,
                     "xpath variable must be str, int, float, bool, a node, or an iterable of nodes, not %.80s",
                     Py_TYPE(obj)->tp_name);
        return -1;
    }
    NodeObject *element = (NodeObject *)obj;
    if (!node_owned_by(element, reference_handle)) {
        PyErr_SetString(PyExc_ValueError, "xpath variable refers to a node from a different tree");
        return -1;
    }
    /* the XPath data model has no node for a document type declaration (XPath 1.0 section 5) */
    if (element->node->type == TH_NODE_DOCTYPE) {
        PyErr_SetString(PyExc_ValueError, "xpath variable refers to a doctype, which is not an XPath node");
        return -1;
    }
    /* a later member of a text run is the run's text node, which its first member stands for */
    if (ns_push(ns, xp_text_head(element->node), -1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
        PyErr_NoMemory();                                   /* GCOVR_EXCL_LINE */
        return -1;                                          /* GCOVR_EXCL_LINE */
    }
    return 0;
}

/* Convert one keyword-argument value into a variable binding. A scalar maps to its
   XPath type; an Element or an iterable of Elements maps to a node-set the engine
   then orders and de-duplicates on reference. */
static int xpath_var_value(PyObject *obj, xp_result *out, module_state *state, PyObject *reference_handle) {
    if (PyBool_Check(obj) || PyLong_Check(obj) || PyFloat_Check(obj) || PyUnicode_Check(obj)) {
        return xpath_pyobject_to_scalar(obj, out);
    }
    memset(out, 0, sizeof(*out));
    out->kind = XP_NODESET;
    if (is_node(obj, state)) {
        return xpath_push_element(obj, state, reference_handle, &out->nodes);
    }
    PyObject *iterator = PyObject_GetIter(obj);
    if (iterator == NULL) {
        PyErr_Clear();
        PyErr_Format(PyExc_TypeError,
                     "xpath variable must be str, int, float, bool, a node, or an iterable of nodes, not %.80s",
                     Py_TYPE(obj)->tp_name);
        return -1;
    }
    PyObject *item;
    while ((item = PyIter_Next(iterator)) != NULL) {
        int rc = xpath_push_element(item, state, reference_handle, &out->nodes);
        Py_DECREF(item);
        if (rc < 0) {
            Py_DECREF(iterator);
            xp_nodeset_free(&out->nodes);
            return -1;
        }
    }
    Py_DECREF(iterator);
    if (PyErr_Occurred()) { /* the iterable raised partway through */
        xp_nodeset_free(&out->nodes);
        return -1;
    }
    return 0;
}

static void free_xpath_vars(xp_binding *items, Py_ssize_t len) {
    for (Py_ssize_t index = 0; index < len; index++) {
        PyMem_Free((void *)items[index].name);
        xp_result_free(&items[index].value);
    }
    PyMem_Free(items);
}

static void free_xpath_namespaces(xp_namespace *items, Py_ssize_t len) {
    for (Py_ssize_t index = 0; index < len; index++) {
        PyMem_Free((void *)items[index].prefix);
        PyMem_Free((void *)items[index].uri);
    }
    PyMem_Free(items);
}

/* Build the prefix-to-URI bindings from the `namespaces` keyword: a dict mapping str
   prefixes to str URIs. On error an exception is set and any partial bindings are freed. */
static int build_xpath_namespaces(PyObject *mapping, xp_namespace **out_items, Py_ssize_t *out_len) {
    *out_items = NULL;
    *out_len = 0;
    if (mapping == NULL || mapping == Py_None) {
        return 0;
    }
    if (!PyDict_Check(mapping)) {
        PyErr_SetString(PyExc_TypeError, "xpath namespaces must be a dict of prefix -> URI");
        return -1;
    }
    Py_ssize_t total = PyDict_GET_SIZE(mapping);
    if (total == 0) {
        return 0;
    }
    xp_namespace *items = PyMem_Calloc((size_t)total, sizeof(xp_namespace));
    if (items == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t count = 0;
    Py_ssize_t pos = 0;
    PyObject *key;
    PyObject *value;
    while (PyDict_Next(mapping, &pos, &key, &value)) {
        if (!PyUnicode_Check(key) || !PyUnicode_Check(value)) {
            free_xpath_namespaces(items, count);
            PyErr_SetString(PyExc_TypeError, "xpath namespaces must map str prefixes to str URIs");
            return -1;
        }
        Py_UCS4 *prefix = PyUnicode_AsUCS4Copy(key);
        if (prefix == NULL) {                    /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
            free_xpath_namespaces(items, count); /* GCOVR_EXCL_LINE */
            return -1;                           /* GCOVR_EXCL_LINE */
        }
        Py_UCS4 *uri = PyUnicode_AsUCS4Copy(value);
        if (uri == NULL) {                       /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
            PyMem_Free(prefix);                  /* GCOVR_EXCL_LINE */
            free_xpath_namespaces(items, count); /* GCOVR_EXCL_LINE */
            return -1;                           /* GCOVR_EXCL_LINE */
        }
        items[count].prefix = prefix;
        items[count].prefix_len = PyUnicode_GET_LENGTH(key);
        items[count].uri = uri;
        items[count].uri_len = PyUnicode_GET_LENGTH(value);
        count++;
    }
    *out_items = items;
    *out_len = count;
    return 0;
}

/* Build the $name bindings from the call's keyword arguments (kwargs keys are
   always str). With reserve_options set, the smart_strings and extensions keys are
   skipped because Node.xpath reads them as options off the same kwargs; the
   precompiled XPath object binds them at construction and clears the flag, so every
   keyword is a $variable. self is the context Node: it supplies the module state and
   the reference handle a bound Element is validated against. A node-set binding holds
   node pointers into that handle's tree, and the iterable it is read from runs Python
   that can move self into another tree, dropping the reference self holds on this one.
   So the handle is owned while the bindings are built, and a context Node that has left
   it by the end is an error, because the caller evaluates in whichever tree self is in
   afterwards. On error an exception is set and partial bindings freed. */
static int build_xpath_vars(PyObject *self, PyObject *kwds, int reserve_options, xp_binding **out_items,
                            Py_ssize_t *out_len) {
    *out_items = NULL;
    *out_len = 0;
    module_state *state = state_of(self);
    Py_ssize_t total = kwds == NULL ? 0 : PyDict_Size(kwds);
    if (total == 0) {
        return 0;
    }
    xp_binding *items = PyMem_Calloc((size_t)total, sizeof(xp_binding));
    if (items == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    PyObject *reference_handle = Py_NewRef(((NodeObject *)self)->handle);
    Py_ssize_t count = 0;
    Py_ssize_t pos = 0;
    PyObject *key;
    PyObject *value;
    while (PyDict_Next(kwds, &pos, &key, &value)) {
        if (reserve_options) {
            /* split rather than a chained || so clang's branch gate covers each edge */
            if (PyUnicode_CompareWithASCIIString(key, "smart_strings") == 0) {
                continue; /* a reserved option the caller reads, not a $variable */
            }
            if (PyUnicode_CompareWithASCIIString(key, "extensions") == 0) {
                continue;
            }
            if (PyUnicode_CompareWithASCIIString(key, "namespaces") == 0) {
                continue;
            }
        }
        Py_UCS4 *name = PyUnicode_AsUCS4Copy(key);
        if (name == NULL) {                /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
            Py_DECREF(reference_handle);   /* GCOVR_EXCL_LINE */
            free_xpath_vars(items, count); /* GCOVR_EXCL_LINE */
            return -1;                     /* GCOVR_EXCL_LINE */
        }
        if (xpath_var_value(value, &items[count].value, state, reference_handle) < 0) {
            Py_DECREF(reference_handle);
            PyMem_Free(name);
            free_xpath_vars(items, count);
            return -1;
        }
        items[count].name = name;
        items[count].name_len = PyUnicode_GET_LENGTH(key);
        items[count].previous = count;
        count++;
    }
    int moved = !node_owned_by((NodeObject *)self, reference_handle);
    Py_DECREF(reference_handle);
    if (moved) {
        PyErr_SetString(PyExc_ValueError, "xpath context node moved to a different tree while its variables were read");
        free_xpath_vars(items, count);
        return -1;
    }
    *out_items = items;
    *out_len = count;
    return 0;
}

/* The extensions= argument as the evaluation reads it, a new reference in *out or NULL when it binds nothing. A dict is
   used as given; any other collections.abc.Mapping is copied into a dict once, so its own __iter__ and __getitem__ run
   here, where an exception they raise can propagate, and not once per call of an extension. */
static int xpath_extensions_arg(PyObject *value, PyObject **out) {
    *out = NULL;
    if (value == NULL || value == Py_None) {
        return 0;
    }
    if (PyDict_Check(value)) {
        *out = PyDict_GET_SIZE(value) > 0 ? Py_NewRef(value) : NULL;
        return 0;
    }
    PyObject *abc = PyImport_ImportModule("collections.abc");
    if (abc == NULL) { /* GCOVR_EXCL_BR_LINE: collections.abc is always importable */
        return -1;     /* GCOVR_EXCL_LINE */
    }
    PyObject *mapping_type = PyObject_GetAttrString(abc, "Mapping");
    Py_DECREF(abc);
    if (mapping_type == NULL) { /* GCOVR_EXCL_BR_LINE: collections.abc always has Mapping */
        return -1;              /* GCOVR_EXCL_LINE */
    }
    int is_mapping = PyObject_IsInstance(value, mapping_type);
    Py_DECREF(mapping_type);
    if (is_mapping <= 0) {
        if (is_mapping == 0) {
            PyErr_SetString(PyExc_TypeError, "xpath extensions must be a mapping of (namespace, name) -> callable");
        }
        return -1;
    }
    PyObject *copy = PyDict_New();
    if (copy == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    if (PyDict_Merge(copy, value, 1) < 0) {
        Py_DECREF(copy);
        return -1;
    }
    if (PyDict_GET_SIZE(copy) == 0) {
        Py_DECREF(copy);
        return 0;
    }
    *out = copy;
    return 0;
}

/* Shared front end for xpath/xpath_iter/xpath_one: the expression is positional,
   every keyword argument is a $name variable binding. */
static PyObject *xpath_eval_with_vars(PyObject *self, PyObject *args, PyObject *kwds, const char *fname) {
    PyObject *expr_obj;
    char fmt[24];
    snprintf(fmt, sizeof(fmt), "O:%s", fname);
    if (!PyArg_ParseTuple(args, fmt, &expr_obj)) {
        return NULL;
    }
    int smart_strings = 0;
    PyObject *extensions = NULL;
    if (kwds != NULL) {
        PyObject *flag = PyDict_GetItemString(kwds, "smart_strings"); /* borrowed, no exception when absent */
        if (flag != NULL) {
            smart_strings = PyObject_IsTrue(flag);
            if (smart_strings < 0) { /* GCOVR_EXCL_BR_LINE: a __bool__ that raises cannot be forced */
                return NULL;         /* GCOVR_EXCL_LINE */
            }
        }
        if (xpath_extensions_arg(PyDict_GetItemString(kwds, "extensions"), &extensions) < 0) {
            return NULL;
        }
    }
    xp_namespace *ns_items;
    Py_ssize_t ns_len;
    PyObject *ns_arg = kwds == NULL ? NULL : PyDict_GetItemString(kwds, "namespaces"); /* borrowed */
    if (build_xpath_namespaces(ns_arg, &ns_items, &ns_len) < 0) {
        Py_XDECREF(extensions);
        return NULL;
    }
    xp_binding *items;
    Py_ssize_t len;
    if (build_xpath_vars(self, kwds, 1, &items, &len) < 0) {
        free_xpath_namespaces(ns_items, ns_len);
        Py_XDECREF(extensions);
        return NULL;
    }
    xp_bindings vars = {.items = items, .len = len};
    xp_namespaces namespaces = {.items = ns_items, .len = ns_len};
    PyObject *result = xpath_eval_object(self, expr_obj, len == 0 ? NULL : &vars, ns_len == 0 ? NULL : &namespaces,
                                         smart_strings, extensions);
    free_xpath_vars(items, len);
    free_xpath_namespaces(ns_items, ns_len);
    Py_XDECREF(extensions);
    return result;
}

TH_NODE_API(, PyObject *, node_xpath, (PyObject * self, PyObject *args, PyObject *kwds), (self, args, kwds),
            (PyObject * self, PyObject *args, PyObject *kwds), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    return xpath_eval_with_vars(self, args, kwds, "xpath");
}

TH_NODE_API(, PyObject *, node_xpath_iter, (PyObject * self, PyObject *args, PyObject *kwds), (self, args, kwds),
            (PyObject * self, PyObject *args, PyObject *kwds), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    PyObject *value = xpath_eval_with_vars(self, args, kwds, "xpath_iter");
    if (value == NULL) {
        return NULL;
    }
    PyObject *sequence = value;
    if (!PyList_Check(value)) { /* wrap a scalar result so it can still be iterated */
        sequence = PyList_New(1);
        if (sequence == NULL) { /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
            Py_DECREF(value);   /* GCOVR_EXCL_LINE */
            return NULL;        /* GCOVR_EXCL_LINE */
        }
        PyList_SET_ITEM(sequence, 0, value);
    }
    PyObject *iterator = PyObject_GetIter(sequence);
    Py_DECREF(sequence);
    return iterator;
}

TH_NODE_API(, PyObject *, node_xpath_one, (PyObject * self, PyObject *args, PyObject *kwds), (self, args, kwds),
            (PyObject * self, PyObject *args, PyObject *kwds), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    PyObject *value = xpath_eval_with_vars(self, args, kwds, "xpath_one");
    if (value == NULL) {
        return NULL;
    }
    if (!PyList_Check(value)) {
        return value; /* a scalar expression has a single value */
    }
    PyObject *first = PyList_GET_SIZE(value) == 0 ? Py_None : PyList_GET_ITEM(value, 0);
    Py_INCREF(first);
    Py_DECREF(value);
    return first;
}

/* XPath(expression, *, smart_strings=False, extensions=None), the precompiled
   reusable expression object (issue #267): parse the expression
   once into an immutable program and bind the two evaluation options. The program
   is tree-independent and re-entrant, so the object is shareable across threads. */
static PyObject *xpath_compiled_new(PyTypeObject *type, PyObject *args, PyObject *kwds) {
    static char *keywords[] = {"expression", "smart_strings", "extensions", NULL};
    PyObject *expr_obj;
    int smart_strings = 0;
    PyObject *extensions = NULL;
    if (!PyArg_ParseTupleAndKeywords(args, kwds, "U|$pO:XPath", keywords, &expr_obj, &smart_strings, &extensions)) {
        return NULL;
    }
    PyObject *bound_extensions; /* an empty mapping binds nothing, like Node.xpath */
    if (xpath_extensions_arg(extensions, &bound_extensions) < 0) {
        return NULL;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(expr_obj);
    Py_UCS4 *src = PyUnicode_AsUCS4Copy(expr_obj);
    if (src == NULL) {                /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
        Py_XDECREF(bound_extensions); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                  /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    char err[128];
    module_state *state = PyType_GetModuleState(type);
    xp_program *prog = xp_compile(src, len, err, sizeof(err), state->xpath_depth_error);
    PyMem_Free(src);
    if (prog == NULL) {
        if (!PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: allocation error */
            PyErr_SetString(PyExc_ValueError, err);
        }
        Py_XDECREF(bound_extensions);
        return NULL;
    }
    XPathObject *self = (XPathObject *)type->tp_alloc(type, 0);
    if (self == NULL) {               /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
        xp_free(prog);                /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_XDECREF(bound_extensions); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                  /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    self->prog = prog;
    self->expression = Py_NewRef(expr_obj);
    self->smart_strings = smart_strings;
    self->extensions = bound_extensions;
    return (PyObject *)self;
}

static int xpath_compiled_traverse(PyObject *self, visitproc visit, void *arg) {
    XPathObject *compiled = (XPathObject *)self;
    Py_VISIT(Py_TYPE(self));        /* GCOVR_EXCL_BR_LINE: the type is non-NULL for the object's lifetime */
    Py_VISIT(compiled->expression); /* GCOVR_EXCL_BR_LINE: set at creation, dropped only in clear/dealloc */
    Py_VISIT(compiled->extensions); /* GCOVR_EXCL_BR_LINE: the failing-visit arm needs a gc callback that errors */
    return 0;
}

static int xpath_compiled_clear(PyObject *self) {
    XPathObject *compiled = (XPathObject *)self;
    Py_CLEAR(compiled->expression); /* GCOVR_EXCL_BR_LINE: expression is non-NULL until the single clear */
    Py_CLEAR(compiled->extensions); /* the NULL arm runs for an XPath bound without extensions */
    return 0;
}

static void xpath_compiled_dealloc(PyObject *self) {
    PyTypeObject *type = Py_TYPE(self);
    PyObject_GC_UnTrack(self);
    xp_free(((XPathObject *)self)->prog);
    (void)xpath_compiled_clear(self);
    type->tp_free(self);
    Py_DECREF(type);
}

/* XPath.__call__(node, /, **variables): evaluate the compiled program against the
   context Node, binding each keyword as a $name variable. Returns the same result a
   matching Node.xpath call would. */
TH_NODE_API(static, PyObject *, xpath_compiled_call, (PyObject * self, PyObject *args, PyObject *kwds),
            (self, args, kwds), (PyObject * self, PyObject *args, PyObject *kwds),
            node_argument(state_of(self), args, NULL, 0, NULL), NULL) {
    XPathObject *compiled = (XPathObject *)self;
    module_state *state = state_of(self);
    if (PyTuple_GET_SIZE(args) != 1) {
        PyErr_SetString(PyExc_TypeError, "XPath takes exactly one context node");
        return NULL;
    }
    PyObject *node_obj = PyTuple_GET_ITEM(args, 0);
    if (!PyObject_TypeCheck(node_obj, (PyTypeObject *)state->node_type)) {
        PyErr_SetString(PyExc_TypeError, "XPath context must be a turbohtml Node");
        return NULL;
    }
    xp_binding *items;
    Py_ssize_t len;
    if (build_xpath_vars(node_obj, kwds, 0, &items, &len) < 0) {
        return NULL;
    }
    xp_bindings vars = {.items = items, .len = len};
    PyObject *handle = ((NodeObject *)node_obj)->handle;
    th_node *origin = ((NodeObject *)node_obj)->node;
    PyObject *result = xpath_run_program(state, handle, origin, compiled->prog, len == 0 ? NULL : &vars,
                                         compiled->smart_strings, compiled->extensions);
    free_xpath_vars(items, len);
    return result;
}

static PyObject *xpath_compiled_get_path(PyObject *self, void *Py_UNUSED(closure)) {
    return Py_NewRef(((XPathObject *)self)->expression);
}

static PyGetSetDef xpath_compiled_getset[] = {
    {"path", xpath_compiled_get_path, NULL, "the source expression string the object was compiled from", NULL},
    {NULL, NULL, NULL, NULL, NULL},
};

static PyObject *xpath_compiled_repr(PyObject *self) {
    return th_str_format("XPath(%R)", ((XPathObject *)self)->expression);
}

PyDoc_STRVAR(xpath_compiled_doc, "XPath(expression, *, smart_strings=False, extensions=None)\n--\n\n"
                                 "A precompiled XPath 1.0 expression, parsed once and evaluated against many\n"
                                 "context nodes. Call it with a context Node and optional $name keyword\n"
                                 "variables: XPath(\"//td[@class=$cls]\")(row, cls=\"num\"). It returns the same\n"
                                 "results as Node.xpath. smart_strings and the extensions dict are bound here\n"
                                 "at construction. The object is immutable and re-entrant, so one instance can\n"
                                 "be shared across threads.\n\n"
                                 ":raises TypeError: expression is not a str, a variable binding is of an\n"
                                 "    unsupported type, or a value is used where a node-set is required.\n"
                                 ":raises ValueError: the expression is not valid XPath (with the offending\n"
                                 "    token and its offset), nests past the depth limit, calls an unknown or\n"
                                 "    wrong-arity function, or references an unbound variable or prefix.");

static PyType_Slot xpath_compiled_slots[] = {
    {Py_tp_doc, (void *)xpath_compiled_doc},
    {Py_tp_new, xpath_compiled_new},
    {Py_tp_dealloc, xpath_compiled_dealloc},
    {Py_tp_traverse, xpath_compiled_traverse},
    {Py_tp_clear, xpath_compiled_clear},
    {Py_tp_call, xpath_compiled_call},
    {Py_tp_repr, xpath_compiled_repr},
    {Py_tp_getset, xpath_compiled_getset},
    {0, NULL},
};

PyType_Spec xpath_compiled_spec = {
    .name = "turbohtml._html.XPath",
    .basicsize = sizeof(XPathObject),
    .flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_HAVE_GC | Py_TPFLAGS_IMMUTABLETYPE,
    .slots = xpath_compiled_slots,
};

TH_NODE_API(, PyObject *, node_css_matches, (PyObject * self, PyObject *arg), (self, arg),
            (PyObject * self, PyObject *arg), (NodeObject *)self,
            arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    if (check_selector_arg(arg) < 0) {
        return NULL;
    }
retry:;
    PyObject *handle = Py_NewRef(((NodeObject *)self)->handle);
    int matched = 0;
    int error = 0;
    int moved = 0;
    Py_BEGIN_CRITICAL_SECTION(handle); /* selector_matches walks ancestors/siblings */
    sel_compiled *compiled = cached_compile(state_of(self)->selector_error, (HandleObject *)handle, arg);
    if (compiled == NULL) {
        error = 1;
    } else if (((NodeObject *)self)->handle != handle) {
        moved = 1;
    } else {
        th_node *node = ((NodeObject *)self)->node;
        /* matches() scopes :scope to the node being tested */
        if (node->type == TH_NODE_ELEMENT) {
            matched = sel_climbs_deep(compiled) ? selector_matches_deep(node, compiled, node)
                                                : selector_matches(node, compiled, node, NULL);
        }
        error = matched < 0;
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(handle);
    if (moved) {
        goto retry;
    }
    if (error) {
        return NULL;
    }
    return PyBool_FromLong(matched);
}

/* The closest driver and its helpers stay inline in node_css_closest: an out-of-line copy adds a call to every
 * closest(). */
#if defined(_MSC_VER)
#define CLOSEST_INLINE __forceinline
#elif defined(__GNUC__) || defined(__clang__)
#define CLOSEST_INLINE inline __attribute__((always_inline))
#else
#define CLOSEST_INLINE inline
#endif

static CLOSEST_INLINE int node_css_closest_borrowed(PyObject *self, PyObject *arg, th_node **found);

TH_NODE_API(, PyObject *, node_css_closest, (PyObject * self, PyObject *arg), (self, arg),
            (PyObject * self, PyObject *arg), (NodeObject *)self,
            arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    th_node *found;
    if (node_css_closest_borrowed(self, arg, &found) < 0) {
        return NULL;
    }
    return node_wrap(state_of(self), ((NodeObject *)self)->handle, found);
}

/* The nearest inclusive ancestor of scope that matches a :dir() selector, under one context for the whole walk so
   the ancestors below a dir=auto element share its answers. */
static TH_NOINLINE th_node *closest_sharing_dir(th_node *scope, const sel_compiled *compiled) {
    sel_memo legend_memo = {0};
    sel_ctx ctx = {compiled->tree, scope, compiled->quirks, NULL, NULL, NULL, NULL,
                   &legend_memo,   NULL,  &legend_memo,     NULL};
    th_node *found = NULL;
    for (th_node *node = scope; node != NULL; node = node->parent) {
        if (node->type == TH_NODE_ELEMENT && selector_matches_c(node, compiled, &ctx)) {
            found = node;
            break;
        }
    }
    sel_memo_free(&legend_memo);
    return found;
}

static CLOSEST_INLINE int node_css_closest_borrowed(PyObject *self, PyObject *arg, th_node **found) {
    if (check_selector_arg(arg) < 0) {
        return -1;
    }
retry:;
    PyObject *handle = Py_NewRef(((NodeObject *)self)->handle);
    *found = NULL;
    int error = 0;
    int moved = 0;
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock around the ancestor walk */
    sel_compiled *compiled = cached_compile(state_of(self)->selector_error, (HandleObject *)handle, arg);
    if (compiled == NULL) {
        error = 1;
    } else if (((NodeObject *)self)->handle != handle) {
        moved = 1;
    } else {
        /* closest() scopes :scope to the element it was invoked on */
        th_node *scope = ((NodeObject *)self)->node;
        sel_deep_query deep;
        compiled = sel_deep_enter(compiled, &deep);
        if (compiled->reads_dir) {
            *found = closest_sharing_dir(scope, compiled);
        } else {
            /* each ancestor's test reads the long values above it again */
            sel_sibling_memo memo = {.table = {.limit = QUERY_MEMO_LIMIT,
                                               .work_left = QUERY_WORK_ALLOWANCE(compiled->tree),
                                               .work_limited = 1}};
            sel_ctx ctx = {compiled->tree,
                           scope,
                           compiled->quirks,
                           selector_uses_has_memo(compiled) ? &memo.table : NULL,
                           NULL,
                           NULL,
                           &memo,
                           &memo.table,
                           NULL,
                           &memo.table,
                           NULL};
            for (th_node *node = scope; node != NULL; node = node->parent) {
                if (node->type != TH_NODE_ELEMENT) {
                    continue;
                }
                const int matched = selector_matches_c(node, compiled, &ctx);
                if (memo.table.failed) {
                    PyErr_SetString(PyExc_ValueError, "selector query exceeds memo allowance");
                    error = 1;
                    break;
                }
                if (matched) {
                    *found = node;
                    break;
                }
            }
            sel_memo_free(&memo.table);
        }
        if (sel_deep_leave(&deep)) {
            error = 1;
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(handle);
    if (moved) {
        goto retry;
    }
    if (error) {
        return -1;
    }
    return 0;
}

/* What node_css_closest_each holds for a node: whether an element at or above it matches. The match is in the output by
   then, so which one it is no longer matters. */
enum { CLOSEST_FOUND = 1, CLOSEST_NONE = 2 };

/* Until a climb gets this far, a run keeps no answers: ordinary markup nests far less deep, so it never pays for
   storing or looking one up (the threshold of the selector matcher's SEL_SIBLING_MEMO_MIN_RUN). */
#define CLOSEST_MEMO_MIN_RUN 32
#define CLOSEST_CHEAP_MEMO_MIN_RUN 8

/* closest() binds :scope to the node it starts from. A selector compares the scope only with the node it tests, the
   ancestors of that node and the siblings before them, apart from :has() arguments, which rebind the scope to their
   own anchor. Tested above its start, then, :scope matches nothing when the start is an element, and matches what it
   matches for every other start when the start is not one (the document element). The climbs above their starts share
   answers under these two stand-in scopes; only an element start is tested against its own. */
static th_node closest_above_element = {.type = TH_NODE_ELEMENT};
static th_node closest_above_other = {.type = TH_NODE_TEXT};

typedef struct {
    module_state *state;
    PyObject *nodes;
    PyObject *selector;
    PyObject *out;      /* the matches of the first run, appended as found */
    PyObject **found;   /* grouped runs: the match each node is the first of its run to reach, by index - first */
    Py_ssize_t first;   /* where the grouped runs start */
    query_entry *retry; /* grouped runs: the nodes that moved to another tree before their run took them */
    Py_ssize_t retries;
} closest_call;

/* What a run does with the node at position: CLOSEST_CLIMB from *start, CLOSEST_SKIP it (it moved to another tree
   and waits for the next round of the grouped runs), or CLOSEST_END the run there (a run without a group ends at the
   first node of another tree, or at one that is not a node). */
enum { CLOSEST_CLIMB, CLOSEST_SKIP, CLOSEST_END };

static CLOSEST_INLINE int closest_take(closest_call *call, PyObject *handle, const query_entry *group,
                                       Py_ssize_t position, Py_ssize_t *index, th_node **start) {
    *index = group != NULL ? group[position].index : position;
    PyObject *item = PyList_GET_ITEM(call->nodes, *index);
    /* a Query holds elements: the exact type spares them the subtype check of the other nodes; the grouped runs
       checked theirs up front */
    if (group == NULL && !Py_IS_TYPE(item, (PyTypeObject *)call->state->element_type) && !is_node(item, call->state)) {
        return CLOSEST_END;
    }
    if (!node_owned_by((NodeObject *)item, handle)) {
        if (group == NULL) {
            return CLOSEST_END;
        }
        call->retry[call->retries++] = group[position];
        return CLOSEST_SKIP;
    }
    *start = ((NodeObject *)item)->node;
    return CLOSEST_CLIMB;
}

/* Output node, the first match of its run, for the set node at index. Returns 0, or -1 with an exception set. */
static CLOSEST_INLINE int closest_emit(closest_call *call, PyObject *handle, const query_entry *group, Py_ssize_t index,
                                       th_node *node) {
    /* GCOVR_EXCL_BR_START: the wrapper and the append only fail on allocation failure */
    if (group == NULL) {
        return append_wrapped(call->out, call->state, handle, node);
    }
    return (call->found[index - call->first] = element_wrap(call->state, handle, node)) == NULL ? -1 : 0;
    /* GCOVR_EXCL_BR_STOP */
}

/* The run of a selector without :scope: climb from the nodes at positions from..to of group, one tree's entries, or
   from the nodes at indices from..to of the set when group is NULL. Without a group the run ends at the first node of
   another tree and sets *stop there. Returns 0, or -1 with an exception set.

   The HTML tree builder caps nesting at TH_MAX_TREE_DEPTH, but an XML or a programmatic tree nests without limit, and
   climbing from every node to its match is quadratic for nodes nested in each other or below one long chain of
   ancestors. A node that does not match answers as its parent does, so past the first CLOSEST_MEMO_MIN_RUN ancestors
   a climb stops at the first one whose answer the node map holds, and it stores its answer under each ancestor it
   passed from there. Cheap compounds wait eight steps before using the map, so flat trees do not allocate one; other
   selectors use it from their first step. Once a climb crosses the threshold, later climbs use the map from their
   first node. A match is in the map once it is output, so the same map tells which matches are new. */
static int closest_plain(closest_call *call, PyObject *handle, sel_compiled *compiled, const query_entry *group,
                         Py_ssize_t from, Py_ssize_t to, Py_ssize_t *stop) {
    const sel_simple *single = sel_single_simple(compiled);
    /* a builtin tag name on an HTML tree compares atoms, as select() does through the element index */
    uint16_t tag = TH_TAG_UNKNOWN;
    if (single != NULL && single->kind == 'e' && !th_tree_is_xml(compiled->tree)) {
        tag = single->tag_atom;
    }
    th_node_map known = {0};
    sel_sibling_memo memo = {
        .table = {.limit = QUERY_MEMO_LIMIT, .work_left = QUERY_WORK_ALLOWANCE(compiled->tree), .work_limited = 1}};
    sel_nth_memo nth_memo = {0};
    sel_position_memo position_memo = {0};
    /* the selector compares no node with the scope */
    sel_ctx ctx = {compiled->tree,
                   &closest_above_element,
                   compiled->quirks,
                   selector_uses_has_memo(compiled) ? &memo.table : NULL,
                   &nth_memo,
                   NULL,
                   &memo,
                   &memo.table,
                   &position_memo,
                   &memo.table,
                   NULL};
    int cheap = compiled->count == 1 && compiled->alts[0].count == 1;
    if (cheap) {
        const sel_compound *compound = &compiled->alts[0].compounds[0];
        for (int index = 0; index < compound->count; index++) {
            if (compound->simples[index].kind == ':') {
                cheap = 0;
                break;
            }
        }
    }
    int memo_after = cheap ? CLOSEST_CHEAP_MEMO_MIN_RUN : 0;
    th_node *last = NULL; /* the previous climb's answer, already in the map */
    int error = 0;
    Py_ssize_t position = from;
    for (; position < to && !memo_stopped(&memo, NULL); position++) {
        Py_ssize_t index;
        th_node *node;
        const int take = closest_take(call, handle, group, position, &index, &node);
        if (take != CLOSEST_CLIMB) {
            if (take == CLOSEST_END) {
                break;
            }
            continue;
        }
        th_node *memo_from = NULL;
        Py_ssize_t answer = 0;
        for (int walked = 0; node != NULL; node = node->parent, walked++) {
            TH_WORK_STEP();
            if (walked >= memo_after) {
                if (memo_from == NULL) {
                    memo_from = node;
                }
                if ((answer = th_node_map_find(&known, node)) != 0) {
                    break;
                }
            }
            if (node->type != TH_NODE_ELEMENT) {
                continue;
            }
            int matched;
            if (tag != TH_TAG_UNKNOWN) {
                matched = node->atom == tag;
            } else if (single != NULL) {
                matched = sel_match_simple(node, single, &ctx);
            } else {
                matched = selector_matches_c(node, compiled, &ctx);
            }
            if (matched) {
                break;
            }
        }
        if (memo_from != NULL) {
            memo_after = 0;
        }
        int fresh = 0;
        int failed = 0;
        if (answer == 0) {
            answer = node != NULL ? CLOSEST_FOUND : CLOSEST_NONE;
            /* a climb that has not asked the map yet can end on a match an earlier one stored */
            fresh = node != NULL && node != last && th_node_map_find(&known, node) == 0;
            if (fresh) {
                failed |= th_node_map_insert(&known, node, CLOSEST_FOUND) < 0;
            }
            last = node;
        }
        if (memo_from != NULL) {
            for (th_node *passed = memo_from; passed != node; passed = passed->parent) {
                failed |= th_node_map_insert(&known, passed, answer) < 0;
            }
        }
        if (failed) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
            error = 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
            break;            /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (fresh && closest_emit(call, handle, group, index, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
            error = 1;                                                     /* GCOVR_EXCL_LINE: allocation */
            break;                                                         /* GCOVR_EXCL_LINE: allocation */
        }
    }
    *stop = position;
    sel_memo_free(&memo.table);
    sel_position_memo_free(&position_memo);
    PyMem_Free(known.entries);
    if (memo.table.failed) {
        PyErr_SetString(PyExc_ValueError, "selector query exceeds memo allowance");
        error = 1;
    }
    return -error;
}

/* The run of a selector with :scope, as closest_plain. An element start is tested against its own scope, and the climb
   above it, or from a start that is not an element, answers under the stand-in scope of its kind, with a node map
   and a sibling memo of that kind. The matches output go to a map of their own: a start that matched against its own
   scope answers for no climb. */
static int closest_scoped(closest_call *call, PyObject *handle, sel_compiled *compiled, sel_compiled *source,
                          const query_entry *group, Py_ssize_t from, Py_ssize_t to, Py_ssize_t *stop) {
    const sel_simple *single = sel_single_simple(compiled);
    /* the stand-in of compiled keeps answers for one scope, so the climbs above a start that is not an element run on
       one of their own */
    sel_deep_query deep_other;
    sel_compiled *const compiled_other = sel_deep_enter(source, &deep_other);
    const sel_simple *single_other = sel_single_simple(compiled_other);
    th_node_map known = {0};
    sel_sibling_memo memo = {
        .table = {.limit = QUERY_MEMO_LIMIT, .work_left = QUERY_WORK_ALLOWANCE(compiled->tree), .work_limited = 1}};
    sel_nth_memo nth_memo = {0};
    sel_position_memo position_memo = {0};
    /* the climbs of both kinds and the starts read the same values, whose answers hold under any scope */
    sel_ctx above = {compiled->tree,
                     &closest_above_element,
                     compiled->quirks,
                     selector_uses_has_memo(compiled) ? &memo.table : NULL,
                     &nth_memo,
                     NULL,
                     &memo,
                     &memo.table,
                     &position_memo,
                     &memo.table,
                     NULL};
    th_node_map known_other = {0};
    sel_sibling_memo memo_other = {
        .table = {.limit = QUERY_MEMO_LIMIT, .work_left = QUERY_WORK_ALLOWANCE(compiled->tree), .work_limited = 1}};
    sel_ctx above_other = {compiled->tree,
                           &closest_above_other,
                           compiled->quirks,
                           selector_uses_has_memo(compiled_other) ? &memo.table : NULL,
                           &nth_memo,
                           NULL,
                           &memo_other,
                           &memo.table,
                           &position_memo,
                           &memo.table,
                           NULL};
    sel_ctx own = {compiled->tree,
                   NULL,
                   compiled->quirks,
                   selector_uses_has_memo(compiled) ? &memo.table : NULL,
                   &nth_memo,
                   NULL,
                   NULL,
                   &memo.table,
                   &position_memo,
                   &memo.table,
                   NULL};
    th_node_map emitted = {0};
    th_node *last = NULL; /* the previous climb's answer, already output */
    int error = 0;
    Py_ssize_t position = from;
    for (; position < to && !memo_stopped(&memo, &memo_other); position++) {
        Py_ssize_t index;
        th_node *start;
        const int take = closest_take(call, handle, group, position, &index, &start);
        if (take != CLOSEST_CLIMB) {
            if (take == CLOSEST_END) {
                break;
            }
            continue;
        }
        th_node *node = start;
        th_node_map *map = &known;
        const sel_ctx *ctx = &above;
        const sel_compiled *matcher = compiled;
        const sel_simple *test = single;
        th_node *memo_from = NULL;
        Py_ssize_t answer = 0;
        if (start->type != TH_NODE_ELEMENT) {
            map = &known_other;
            ctx = &above_other;
            matcher = compiled_other;
            test = single_other;
        } else {
            own.scope = start;
            if (single != NULL ? sel_match_simple(start, single, &own) : selector_matches_c(start, compiled, &own)) {
                goto settle;
            }
            node = start->parent;
        }
        for (; node != NULL; node = node->parent) {
            TH_WORK_STEP();
            if (memo_from == NULL) {
                memo_from = node;
            }
            if ((answer = th_node_map_find(map, node)) != 0) {
                break;
            }
            if (node->type == TH_NODE_ELEMENT &&
                (test != NULL ? sel_match_simple(node, test, ctx) : selector_matches_c(node, matcher, ctx))) {
                break;
            }
        }
    settle:;
        int fresh = 0;
        int failed = 0;
        if (answer == 0) {
            answer = node != NULL ? CLOSEST_FOUND : CLOSEST_NONE;
            fresh = node != NULL && node != last && th_node_map_find(&emitted, node) == 0;
            if (fresh) {
                failed |= th_node_map_insert(&emitted, node, CLOSEST_FOUND) < 0;
            }
            last = node;
        }
        if (memo_from != NULL) {
            for (th_node *passed = memo_from; passed != node; passed = passed->parent) {
                failed |= th_node_map_insert(map, passed, answer) < 0;
            }
        }
        if (failed) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
            error = 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
            break;            /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (fresh && closest_emit(call, handle, group, index, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
            error = 1;                                                     /* GCOVR_EXCL_LINE: allocation */
            break;                                                         /* GCOVR_EXCL_LINE: allocation */
        }
    }
    *stop = position;
    sel_memo_free(&memo.table);
    sel_memo_free(&memo_other.table);
    sel_position_memo_free(&position_memo);
    if (memo.table.failed || memo_other.table.failed) {
        PyErr_SetString(PyExc_ValueError, "selector query exceeds memo allowance");
        error = 1;
    }
    if (sel_deep_leave(&deep_other)) {
        error = 1;
    }
    PyMem_Free(known.entries);
    PyMem_Free(known_other.entries);
    PyMem_Free(emitted.entries);
    return -error;
}

/* One run over the tree of leader, under its critical section with one compiled selector. Without a group its matches
   go to out; a group sets aside its nodes that moved to another tree and leaves its matches in found. Returns 0, or
   -1 with an exception set. */
static int closest_run(closest_call *call, PyObject *leader, const query_entry *group, Py_ssize_t from, Py_ssize_t to,
                       Py_ssize_t *stop) {
    PyObject *handle = node_owner_ref((NodeObject *)leader);
    int status = -1;
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock around the ancestor walks */
    sel_compiled *compiled = cached_compile(call->state->selector_error, (HandleObject *)handle, call->selector);
    if (compiled != NULL) {
        sel_deep_query deep;
        sel_compiled *matcher = sel_deep_enter(compiled, &deep);
        status = selector_uses_scope(compiled) ? closest_scoped(call, handle, matcher, compiled, group, from, to, stop)
                                               : closest_plain(call, handle, matcher, group, from, to, stop);
        if (sel_deep_leave(&deep)) {
            status = -1;
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(handle);
    return status;
}

/* The runs after the first: group the nodes from call->first on by tree, take each tree in one run, and append the
   matches in the order the set reaches them, each once. A set that alternates between trees would otherwise start a
   run, and an empty node map, at every node. A node that moved to another tree before its run took it goes to a run of
   the next round. Returns 0, or -1 with an exception set. */
static int closest_grouped(closest_call *call) {
    Py_ssize_t count = PyList_GET_SIZE(call->nodes);
    Py_ssize_t limit = count;
    for (Py_ssize_t index = call->first; index < count; index++) {
        if (!is_node(PyList_GET_ITEM(call->nodes, index), call->state)) {
            limit = index; /* the nodes before it still run, so a selector error among them comes first */
            break;
        }
    }
    Py_ssize_t pending = limit - call->first;
    query_entry *order = PyMem_Malloc(2 * (size_t)pending * sizeof(query_entry));
    call->found = PyMem_Calloc((size_t)pending, sizeof(PyObject *));
    /* GCOVR_EXCL_BR_START: allocation failure cannot be forced from a test */
    if (order == NULL || call->found == NULL) {
        PyMem_Free(order);       /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(call->found); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyErr_NoMemory();        /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;               /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* GCOVR_EXCL_BR_STOP */
    call->retry = order + pending;
    for (Py_ssize_t entry = 0; entry < pending; entry++) {
        order[entry].index = call->first + entry;
    }
    int status = -1;
    PyObject *seen = NULL;
    while (pending > 0) {
        for (Py_ssize_t entry = 0; entry < pending; entry++) {
            order[entry].owner = query_owner_key(PyList_GET_ITEM(call->nodes, order[entry].index));
        }
        qsort(order, (size_t)pending, sizeof(query_entry), query_entry_order);
        call->retries = 0;
        for (Py_ssize_t start = 0, end; start < pending; start = end) {
            end = start + 1;
            while (end < pending && order[end].owner == order[start].owner) {
                end++;
            }
            Py_ssize_t stop;
            /* GCOVR_EXCL_BR_START: the first run compiled the selector, so only an allocation fails here */
            if (closest_run(call, PyList_GET_ITEM(call->nodes, order[start].index), order, start, end, &stop) < 0) {
                goto done; /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            /* GCOVR_EXCL_BR_STOP */
        }
        memcpy(order, call->retry, (size_t)call->retries * sizeof(query_entry));
        pending = call->retries;
    }
    /* the first run can have output a match that a later node of its tree reaches again */
    if ((seen = PySet_New(call->out)) == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        goto done;                               /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = call->first; index < limit; index++) {
        PyObject *wrapped = call->found[index - call->first];
        if (wrapped == NULL) {
            continue;
        }
        Py_ssize_t before = PySet_GET_SIZE(seen);
        if (PySet_Add(seen, wrapped) < 0) { /* GCOVR_EXCL_BR_LINE: the add only fails on allocation */
            goto done;                      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        /* GCOVR_EXCL_BR_START: the append only fails on allocation */
        if (PySet_GET_SIZE(seen) != before && PyList_Append(call->out, wrapped) < 0) {
            goto done; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        /* GCOVR_EXCL_BR_STOP */
    }
    if (limit < count) {
        PyErr_SetString(PyExc_TypeError, "expected a turbohtml element");
    } else {
        status = 0;
    }
done:
    for (Py_ssize_t index = call->first; index < limit; index++) {
        Py_XDECREF(call->found[index - call->first]);
    }
    Py_XDECREF(seen);
    PyMem_Free(call->found);
    PyMem_Free(order);
    return status;
}

/* Query.closest(): append to out the nearest self-or-ancestor match of every node in nodes, each match once and in the
   order the nodes reach it. Returns 0, or -1 with an exception set. The nodes of the first tree in the set take one
   run up to the first node of another tree; a set that goes on past them is grouped by tree. */
int node_css_closest_each(PyObject *module, PyObject *nodes, PyObject *selector, PyObject *out) {
    closest_call call = {PyModule_GetState(module), nodes, selector, out, NULL, 0, NULL, 0};
    if (PyList_GET_SIZE(nodes) == 0) {
        return 0;
    }
    PyObject *leader = PyList_GET_ITEM(nodes, 0);
    if (is_node(leader, call.state) && closest_run(&call, leader, NULL, 0, PyList_GET_SIZE(nodes), &call.first) < 0) {
        return -1;
    }
    return call.first == PyList_GET_SIZE(nodes) ? 0 : closest_grouped(&call);
}

/* prune()'s keep map values. A match keeps its whole subtree; an ancestor of a match keeps only
   the path to its matches, so its other children are still pruned. Zero marks a removed node. */
enum prune_mark {
    PRUNE_ANCESTOR = 1,
    PRUNE_MATCH = 2,
};

/* Record a match and its ancestor chain up to (but excluding) origin in the keep map. A match
   precedes its descendants in document order, so it is never recorded yet; an ancestor that is
   already recorded has its own chain recorded too, which ends the walk. Returns 0, or -1 on
   allocation failure. */
static int prune_keep_match(th_node_map *keep, th_node *node, th_node *origin) {
    if (th_node_map_insert(keep, node, PRUNE_MATCH) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();                                  /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;                                         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (th_node *ancestor = node->parent; ancestor != origin; ancestor = ancestor->parent) {
        if (th_node_map_find(keep, ancestor) != 0) {
            break;
        }
        if (th_node_map_insert(keep, ancestor, PRUNE_ANCESTOR) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();                                         /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                                                /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    return 0;
}

/* The query edits unlink under the tree lock with no Python call in between, so whether the tree holds a live
   iterator, a live Range or an observer holds for a whole pass; the callers pass it as a literal, so the compiler
   clones each pass and a tree with none of them unlinks without testing for one. */
static inline void query_unlink(th_tree *tree, th_node *node, int tracked) {
    if (tracked) {
        th_node_remove_observed(tree, node);
    } else {
        th_node_remove(node);
    }
}

static int tree_tracks_edits(const th_tree *tree) {
    return th_tree_has_iterators(tree) || th_tree_has_live_ranges(tree) || th_tree_has_observers(tree);
}

/* Remove every node under origin that keep does not hold. Removing one node rewires only links outside the nodes
   still to visit, and subtree_after reads them before the remove, so no snapshot pointer goes stale. */
static void prune_unkept(th_tree *tree, th_node *origin, const th_node_map *keep, int tracked) {
    th_node *node = origin->first_child;
    while (node != NULL) {
        Py_ssize_t mark = th_node_map_find(keep, node);
        if (mark == 0) {
            th_node *after = subtree_after(node, origin);
            query_unlink(tree, node, tracked);
            node = after;
        } else if (mark == PRUNE_MATCH) {
            node = subtree_after(node, origin); /* a match: keep its whole subtree, skip it */
        } else {
            node = node->first_child; /* an ancestor of a match always has a child to descend into */
        }
    }
}

TH_NODE_API(, PyObject *, node_prune, (PyObject * self, PyObject *arg), (self, arg), (PyObject * self, PyObject *arg),
            (NodeObject *)self, arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    if (check_selector_arg(arg) < 0) {
        return NULL;
    }
retry:;
    PyObject *handle = Py_NewRef(((NodeObject *)self)->handle);
    th_node_map keep = {0};
    int error = 0;
    int moved = 0;
    sel_nth_memo nth_memo = {0};
    sel_default_memo default_memo = {0};
    sel_position_memo position_memo = {0};
    sel_sibling_memo memo = {
        .table = {.limit = QUERY_MEMO_LIMIT, .work_left = QUERY_WORK_ALLOWANCE(tree_of(self)), .work_limited = 1}};
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock: match and edit must see one stable tree */
    sel_compiled *compiled = cached_compile(state_of(self)->selector_error, (HandleObject *)handle, arg);
    if (compiled == NULL) {
        error = 1;
    } else if (((NodeObject *)self)->handle != handle) {
        moved = 1;
    } else {
        th_node *origin = ((NodeObject *)self)->node;
        /* Pass 1: snapshot each match and its ancestor chain while the tree is
           intact. A string/regex selector can call back into Python, so no edit
           may run here; matching alone never rewires a node, so the snapshot lets
           pass 2 edit in pure C without dereferencing a stale pointer. */
        sel_deep_query deep;
        compiled = sel_deep_enter(compiled, &deep);
        const sel_simple *single = sel_single_simple(compiled);
        sel_ctx ctx = {compiled->tree,
                       origin,
                       compiled->quirks,
                       selector_uses_has_memo(compiled) ? &memo.table : NULL,
                       &nth_memo,
                       &default_memo,
                       &memo,
                       &memo.table,
                       &position_memo,
                       &memo.table,
                       NULL};
        for (th_node *node = origin->first_child; node != NULL && !memo_stopped(&memo, NULL);
             node = preorder_next(node, origin)) {
            if (node->type != TH_NODE_ELEMENT) {
                continue;
            }
            if (!(single != NULL ? sel_match_simple(node, single, &ctx) : selector_matches_c(node, compiled, &ctx))) {
                continue;
            }
            /* GCOVR_EXCL_BR_START: allocation failure */
            if (prune_keep_match(&keep, node, origin) < 0) {
                /* GCOVR_EXCL_BR_STOP */
                error = 1; /* GCOVR_EXCL_LINE: allocation path */
                break;     /* GCOVR_EXCL_LINE: allocation path */
            }
        }
        if (sel_deep_leave(&deep)) {
            error = 1;
        }
        if (memo.table.failed) {
            PyErr_SetString(PyExc_ValueError, "selector query exceeds memo allowance");
            error = 1;
        }
        if (!error) {
            /* Pass 2: pure-C edit (see prune_unkept). */
            handle_drop_index(handle);
            if (tree_tracks_edits(tree_of(self))) {
                prune_unkept(tree_of(self), origin, &keep, 1);
            } else {
                prune_unkept(tree_of(self), origin, &keep, 0);
            }
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(handle);
    if (moved) {
        goto retry;
    }
    sel_memo_free(&memo.table);
    sel_position_memo_free(&position_memo);
    PyMem_Free(keep.entries);
    if (error) {
        return NULL;
    }
    return Py_NewRef(self);
}

/* A growable array of matched nodes, the snapshot the bulk edits walk. */
typedef struct {
    th_node **items;
    Py_ssize_t count;
    Py_ssize_t capacity;
} node_snapshot;

/* Append node to the snapshot, doubling its capacity on demand. Returns 0, or
   -1 on allocation failure. */
static int snapshot_push(node_snapshot *snapshot, th_node *node) {
    if (snapshot->count == snapshot->capacity) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)snapshot->capacity + 1, (size_t)snapshot->capacity, 16, sizeof(th_node *), &cap,
                               &bytes);
        if (!grew) {   /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            return -1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        th_node **resized = PyMem_Realloc(snapshot->items, bytes);
        if (resized == NULL) { /* GCOVR_EXCL_BR_LINE: a realloc failure cannot be forced from a test */
            return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        snapshot->items = resized;
        snapshot->capacity = (Py_ssize_t)cap;
    }
    snapshot->items[snapshot->count++] = node;
    return 0;
}

/* Detach each matched node (see query_unlink). A node never frees on remove, only unlinks, and re-detaching an
   already-detached node is a no-op, so a nested match whose ancestor already left the tree drops harmlessly. */
static void remove_matches(th_tree *tree, const node_snapshot *snapshot, int tracked) {
    for (Py_ssize_t at = 0; at < snapshot->count; at++) {
        query_unlink(tree, snapshot->items[at], tracked);
    }
}

/* Record every element descendant of origin matching compiled, in document
   order, into snapshot. A string/regex selector can call back into Python, so
   matching must finish before any edit; matching alone never rewires a node, so
   the snapshot lets the edit pass run in pure C. Returns 0, or -1 on allocation
   failure. */
static int snapshot_matches(sel_compiled *compiled, th_node *origin, node_snapshot *snapshot) {
    sel_deep_query deep;
    compiled = sel_deep_enter(compiled, &deep);
    const sel_simple *single = sel_single_simple(compiled);
    sel_nth_memo nth_memo = {0};
    sel_default_memo default_memo = {0};
    sel_sibling_memo memo = {
        .table = {.limit = QUERY_MEMO_LIMIT, .work_left = QUERY_WORK_ALLOWANCE(compiled->tree), .work_limited = 1}};
    sel_position_memo position_memo = {0};
    sel_ctx ctx = {compiled->tree,
                   origin,
                   compiled->quirks,
                   selector_uses_has_memo(compiled) ? &memo.table : NULL,
                   &nth_memo,
                   &default_memo,
                   &memo,
                   &memo.table,
                   &position_memo,
                   &memo.table,
                   NULL};
    int result = 0;
    for (th_node *node = origin->first_child; node != NULL && !memo_stopped(&memo, NULL);
         node = preorder_next(node, origin)) {
        if (node->type != TH_NODE_ELEMENT) {
            continue;
        }
        if (!(single != NULL ? sel_match_simple(node, single, &ctx) : selector_matches_c(node, compiled, &ctx))) {
            continue;
        }
        if (snapshot_push(snapshot, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            result = -1;                         /* GCOVR_EXCL_LINE: allocation-failure path */
            break;                               /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    sel_memo_free(&memo.table);
    sel_position_memo_free(&position_memo);
    if (sel_deep_leave(&deep)) {
        result = -1;
    }
    if (memo.table.failed) {
        PyErr_SetString(PyExc_ValueError, "selector query exceeds memo allowance");
        result = -1;
    }
    return result;
}

TH_NODE_API(, PyObject *, node_remove, (PyObject * self, PyObject *arg), (self, arg), (PyObject * self, PyObject *arg),
            (NodeObject *)self, arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    if (check_selector_arg(arg) < 0) {
        return NULL;
    }
retry:;
    PyObject *handle = Py_NewRef(((NodeObject *)self)->handle);
    node_snapshot snapshot = {NULL, 0, 0};
    int error = 0;
    int moved = 0;
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock: match and edit must see one stable tree */
    sel_compiled *compiled = cached_compile(state_of(self)->selector_error, (HandleObject *)handle, arg);
    if (compiled == NULL) {
        error = 1;
    } else if (((NodeObject *)self)->handle != handle) {
        moved = 1;
    } else {
        th_node *origin = ((NodeObject *)self)->node;
        if (snapshot_matches(compiled, origin, &snapshot) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            error = 1;                                           /* GCOVR_EXCL_LINE: allocation-failure path */
        } else if (snapshot.count > 0) {
            handle_drop_index(handle);
            if (tree_tracks_edits(tree_of(self))) {
                remove_matches(tree_of(self), &snapshot, 1);
            } else {
                remove_matches(tree_of(self), &snapshot, 0);
            }
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(handle);
    if (moved) {
        goto retry;
    }
    PyMem_Free(snapshot.items);
    if (error) {
        return NULL;
    }
    return Py_NewRef(self);
}

TH_NODE_API(, PyObject *, node_strip_tags, (PyObject * self, PyObject *arg), (self, arg),
            (PyObject * self, PyObject *arg), (NodeObject *)self,
            arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    if (check_selector_arg(arg) < 0) {
        return NULL;
    }
retry:;
    PyObject *handle = Py_NewRef(((NodeObject *)self)->handle);
    node_snapshot snapshot = {NULL, 0, 0};
    int error = 0;
    int moved = 0;
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock: match and edit must see one stable tree */
    sel_compiled *compiled = cached_compile(state_of(self)->selector_error, (HandleObject *)handle, arg);
    if (compiled == NULL) {
        error = 1;
    } else if (((NodeObject *)self)->handle != handle) {
        moved = 1;
    } else {
        th_node *origin = ((NodeObject *)self)->node;
        if (snapshot_matches(compiled, origin, &snapshot) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            error = 1;                                           /* GCOVR_EXCL_LINE: allocation-failure path */
        } else if (snapshot.count > 0) {
            handle_drop_index(handle);
            /* GCOVR_EXCL_BR_START: allocation failure */
            if (th_node_unwrap_all(tree_of(self), origin, snapshot.items, snapshot.count) < 0) {
                /* GCOVR_EXCL_BR_STOP */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation failure */
                error = 1;        /* GCOVR_EXCL_LINE: allocation failure */
            }
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(handle);
    if (moved) {
        goto retry;
    }
    PyMem_Free(snapshot.items);
    if (error) {
        return NULL;
    }
    return Py_NewRef(self);
}
