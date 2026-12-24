/* The Query facade's primitives: the set algebra and the joins behind turbohtml.query.Query.

   Query is a pyquery-shaped wrapper over an ordered, duplicate-free element set. Deciding what is in that set --
   deduplicating by node identity, collecting siblings, reading and writing the tokenized class attribute -- and
   joining the text or an attribute of the whole set are what the facade computes, so they run here rather than in
   the typed layer, which only forwards a list and wraps the answer. Every entry point takes the wrapper objects the
   Python layer holds and borrows each one's node, so the traversal walks the arena rather than the object graph. */

#include "core/common.h"
#include "core/node_map.h"
#include "dom/nodes.h"
#include "dom/tree.h"

#include <string.h>

/* The member at `index` when it is a `type` instance, else NULL with a TypeError naming what it is. */
static PyObject *facade_member(PyObject *nodes, Py_ssize_t index, PyObject *type, const char *expected) {
    PyObject *member = PyList_GET_ITEM(nodes, index);
    if (PyObject_TypeCheck(member, (PyTypeObject *)type)) {
        return member;
    }
    PyObject *name = PyType_GetName(Py_TYPE(member));
    if (name != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_Format(PyExc_TypeError, "Query members must be %s, not %U", expected, name);
        Py_DECREF(name);
    }
    return NULL;
}

/* Unpack the (nodes, text) arguments, naming the text argument in the TypeError when it is not a str. */
static int facade_list_and_str(PyObject *args, PyObject **nodes, PyObject **text, const char *what) {
    if (!PyArg_ParseTuple(args, "O!O", &PyList_Type, nodes, text)) {
        return -1;
    }
    if (!PyUnicode_Check(*text)) {
        PyErr_Format(PyExc_TypeError, "%s must be a str", what);
        return -1;
    }
    return 0;
}

/* Borrow the node behind one Element wrapper, rejecting anything else. */
TH_NODE_API(static, th_node *, facade_node, (PyObject * module, PyObject *element), (module, element),
            (PyObject * module, PyObject *element),
            is_node(element, PyModule_GetState(module)) ? (NodeObject *)element : NULL, NULL) {
    th_tree *tree;
    th_node *node;
    if (turbohtml_node_borrow(module, element, &tree, &node) < 0) {
        return NULL;
    }
    return node;
}

static int facade_keep_new(PyObject *out, PyObject *seen, PyObject *element) {
    Py_ssize_t before = PySet_GET_SIZE(seen);
    int added = PySet_Add(seen, element);
    /* GCOVR_EXCL_BR_START: set insertion only fails on allocation failure */
    if (added < 0) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    if (PySet_GET_SIZE(seen) == before) {
        return 0; /* a duplicate of an element already in the set */
    }
    return PyList_Append(out, element); /* GCOVR_EXCL_BR_LINE: list append only fails on allocation failure */
}

/* _query_unique(module, elements) -> list[Element]: the elements in order, dropping any later duplicate. */
PyObject *turbohtml_query_unique(PyObject *module, PyObject *elements) {
    PyObject *iterator = PyObject_GetIter(elements);
    if (iterator == NULL) {
        return NULL;
    }
    PyObject *out = PyList_New(0);
    PyObject *seen = PySet_New(NULL);
    /* GCOVR_EXCL_BR_START: list and set allocation cannot be forced to fail */
    if (out == NULL || seen == NULL) {
        Py_XDECREF(out);     /* GCOVR_EXCL_LINE */
        Py_XDECREF(seen);    /* GCOVR_EXCL_LINE */
        Py_DECREF(iterator); /* GCOVR_EXCL_LINE */
        return NULL;         /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    PyObject *element;
    int status = 0;
    while (status == 0 && (element = PyIter_Next(iterator)) != NULL) {
        th_node *node = facade_node(module, element);
        status = node == NULL ? -1 : facade_keep_new(out, seen, element);
        Py_DECREF(element);
    }
    Py_DECREF(iterator);
    Py_DECREF(seen);
    if (status < 0 || PyErr_Occurred() != NULL) {
        Py_DECREF(out);
        return NULL;
    }
    return out;
}

#ifdef Py_GIL_DISABLED
static int facade_siblings(module_state *state, NodeObject *owner, PyObject *out, PyObject *seen, PyObject *parents);
#endif

/* _query_siblings(module, nodes) -> list[Element]: every element sibling of every wrapped element, deduplicated. */
PyObject *turbohtml_query_siblings(PyObject *module, PyObject *args) {
    PyObject *nodes;
    if (!PyArg_ParseTuple(args, "O!", &PyList_Type, &nodes)) {
        return NULL;
    }
    PyObject *out = PyList_New(0);
#ifndef Py_GIL_DISABLED
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;   /* GCOVR_EXCL_LINE */
    }
#else
    PyObject *seen = PySet_New(NULL);
    PyObject *parents = PyDict_New();
    /* GCOVR_EXCL_BR_START: list and set allocation cannot be forced to fail */
    if (out == NULL || seen == NULL || parents == NULL) {
        Py_XDECREF(out);     /* GCOVR_EXCL_LINE */
        Py_XDECREF(seen);    /* GCOVR_EXCL_LINE */
        Py_XDECREF(parents); /* GCOVR_EXCL_LINE */
        return NULL;         /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
#endif
#ifndef Py_GIL_DISABLED
    th_node_map parents = {0};
#endif
    module_state *state = PyModule_GetState(module);
    int status = 0;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(nodes); index++) {
        PyObject *owner = PyList_GET_ITEM(nodes, index);
        th_node *node = facade_node(module, owner);
        if (node == NULL) {
            status = -1;
            break;
        }
#ifdef Py_GIL_DISABLED
        status = facade_siblings(state, (NodeObject *)owner, out, seen, parents);
        if (status < 0) {
            break;
        }
#else
        /* the document root has no parent, and a node whose parent is not an element has no element siblings */
        if (node->parent == NULL || node->parent->type != TH_NODE_ELEMENT) {
            continue;
        }
        /* The memo must not outlive exclusive traversal access to the tree. */
        const Py_ssize_t first = th_node_map_find(&parents, node->parent);
        if (first != 0) {
            if (first <= PyList_GET_SIZE(nodes)) {
                status =
                    PyList_Append(out, PyList_GET_ITEM(nodes, first - 1)); /* GCOVR_EXCL_BR_LINE: allocation failure */
                parents.entries[th_node_map_slot(&parents, node->parent)].value = PyList_GET_SIZE(nodes) + 1;
                if (status < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    break;        /* GCOVR_EXCL_LINE */
                }
            }
            continue;
        }
        /* GCOVR_EXCL_BR_START: allocation failure */
        if (th_node_map_insert(&parents, node->parent, index + 1) < 0) {
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            status = -1;      /* GCOVR_EXCL_LINE */
            break;            /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE */
        /* GCOVR_EXCL_BR_STOP */
        for (th_node *sibling = node->parent->first_child; sibling != NULL; sibling = sibling->next_sibling) {
            if (sibling->type != TH_NODE_ELEMENT || sibling == node) {
                continue;
            }
            PyObject *wrapper = node_wrap_locked(state, ((NodeObject *)owner)->handle, sibling);
            /* GCOVR_EXCL_BR_START: wrapper allocation cannot be forced to fail */
            if (wrapper == NULL) {
                status = -1; /* GCOVR_EXCL_LINE */
                break;       /* GCOVR_EXCL_LINE */
            }
            /* GCOVR_EXCL_BR_STOP */
            status = PyList_Append(out, wrapper); /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_DECREF(wrapper);
            if (status < 0) { /* GCOVR_EXCL_BR_LINE: the append only fails on allocation failure */
                break;        /* GCOVR_EXCL_LINE */
            }
        }
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: the append only fails on allocation failure */
            break;        /* GCOVR_EXCL_LINE */
        }
#endif
    }
#ifndef Py_GIL_DISABLED
    PyMem_Free(parents.entries);
#else
    Py_DECREF(seen);
    Py_DECREF(parents);
#endif
    if (status < 0) {
        Py_DECREF(out);
        return NULL;
    }
    return out;
}

#ifdef Py_GIL_DISABLED
static int facade_siblings(module_state *state, NodeObject *owner, PyObject *out, PyObject *seen, PyObject *parents) {
    for (;;) {
        node_guard guard;
        node_guard_begin(&guard, owner, NULL);
        th_node *parent_node = owner->node->parent;
        if (parent_node == NULL || parent_node->type != TH_NODE_ELEMENT) {
            node_guard_end(&guard);
            return 0;
        }
        PyObject *parent = node_wrap_locked(state, owner->handle, parent_node);
        node_guard_end(&guard);
        if (parent == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        PyObject *first = PyDict_GetItem(parents, parent);
        node_guard_begin(&guard, owner, (NodeObject *)first);
        /* Adoption may change either owner while the memo is read. */
        if (!node_owned_by((NodeObject *)parent, guard.first) || owner->node->parent != ((NodeObject *)parent)->node) {
            node_guard_end(&guard);
            Py_DECREF(parent);
            continue;
        }
        int status = 0;
        PyObject **wrappers = NULL;
        Py_ssize_t count = 0;
        if (first != NULL) {
            th_node *excluded = ((NodeObject *)first)->node;
            if (excluded != owner->node && excluded->parent == owner->node->parent) {
                status = facade_keep_new(out, seen, first);
            }
        } else {
            Py_ssize_t capacity = 0;
            for (th_node *sibling = owner->node->parent->first_child; sibling != NULL;
                 sibling = sibling->next_sibling) {
                TH_WORK_STEP();
                capacity += sibling->type == TH_NODE_ELEMENT && sibling != owner->node;
            }
            if (capacity != 0) {
                wrappers = PyMem_Malloc((size_t)capacity * sizeof(PyObject *));
                if (wrappers == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    PyErr_NoMemory();   /* GCOVR_EXCL_LINE */
                    status = -1;        /* GCOVR_EXCL_LINE */
                }
            }
            for (th_node *sibling = owner->node->parent->first_child; status == 0 && sibling != NULL;
                 sibling = sibling->next_sibling) {
                TH_WORK_STEP();
                if (sibling->type != TH_NODE_ELEMENT || sibling == owner->node) {
                    continue;
                }
                PyObject *wrapper = node_wrap_locked(state, owner->handle, sibling);
                if (wrapper == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    status = -1;       /* GCOVR_EXCL_LINE */
                    break;             /* GCOVR_EXCL_LINE */
                }
                wrappers[count++] = wrapper;
                status = facade_keep_new(out, seen, wrapper);
            }
        }
        node_guard_end(&guard);
        /* A duplicate wrapper's deallocator can suspend a held tree guard. */
        for (Py_ssize_t index = 0; index < count; index++) {
            Py_DECREF(wrappers[index]);
        }
        PyMem_Free(wrappers);
        if (status == 0 && first == NULL) {
            status = PyDict_SetItem(parents, parent, (PyObject *)owner);
        }
        Py_DECREF(parent);
        return status;
    }
}
#endif

/* _query_parents(module, nodes) -> list[Element]: the element parent of every wrapped element, deduplicated,
   since siblings share one. */
PyObject *turbohtml_query_parents(PyObject *module, PyObject *args) {
    PyObject *nodes;
    if (!PyArg_ParseTuple(args, "O!", &PyList_Type, &nodes)) {
        return NULL;
    }
#ifndef Py_GIL_DISABLED
    PyObject *local[16];
    PyObject **wrappers = local;
    Py_ssize_t count = 0;
    Py_ssize_t capacity = 16;
    th_node_map seen = {0};
#else
    PyObject *out = PyList_New(0);
    PyObject *seen = PySet_New(NULL);
    /* GCOVR_EXCL_BR_START: list and set allocation cannot be forced to fail */
    if (out == NULL || seen == NULL) {
        Py_XDECREF(out);  /* GCOVR_EXCL_LINE */
        Py_XDECREF(seen); /* GCOVR_EXCL_LINE */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
#endif
    module_state *state = PyModule_GetState(module);
    int status = 0;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(nodes); index++) {
        PyObject *owner = PyList_GET_ITEM(nodes, index);
#ifndef Py_GIL_DISABLED
        if (!is_node(owner, state)) {
            PyErr_SetString(PyExc_TypeError, "expected a turbohtml element");
            status = -1;
            break;
        }
        th_node *node = ((NodeObject *)owner)->node;
#else
        th_node *node = facade_node(module, owner);
        if (node == NULL) {
            status = -1;
            break;
        }
#endif
#ifdef Py_GIL_DISABLED
        node_guard guard;
        node_guard_begin(&guard, (NodeObject *)owner, NULL);
        do {
            node = ((NodeObject *)owner)->node;
#endif
            th_node *parent = node->parent;
            if (parent == NULL || parent->type != TH_NODE_ELEMENT) {
                continue; /* the document root, or a fragment's top-level element */
            }
#ifndef Py_GIL_DISABLED
            /* Query inputs are unique, so an only child's parent cannot recur. */
            if (parent->first_child != node || node->next_sibling != NULL) {
                if (th_node_map_find(&seen, parent) != 0) {
                    continue;
                }
                if (th_node_map_insert(&seen, parent, 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    PyErr_NoMemory();                           /* GCOVR_EXCL_LINE */
                    status = -1;                                /* GCOVR_EXCL_LINE */
                    break;                                      /* GCOVR_EXCL_LINE */
                } /* GCOVR_EXCL_LINE */
            }
#endif
            PyObject *wrapper = node_wrap_nonnull(state, ((NodeObject *)owner)->handle, parent, 1);
            if (wrapper == NULL) { /* GCOVR_EXCL_BR_LINE: wrapper allocation cannot be forced to fail */
                status = -1;       /* GCOVR_EXCL_LINE */
                break;             /* GCOVR_EXCL_LINE */
            }
#ifndef Py_GIL_DISABLED
            if (count == capacity) {
                /* One input yields at most one parent, so this can grow only once. */
                Py_ssize_t grown = PyList_GET_SIZE(nodes);
                PyObject **buffer = PyMem_Malloc((size_t)grown * sizeof(PyObject *));
                if (buffer == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure */
                    Py_DECREF(wrapper); /* GCOVR_EXCL_LINE */
                    PyErr_NoMemory();   /* GCOVR_EXCL_LINE */
                    status = -1;        /* GCOVR_EXCL_LINE */
                    break;              /* GCOVR_EXCL_LINE */
                }
                memcpy(buffer, local, sizeof(local));
                wrappers = buffer;
                capacity = grown;
            }
            wrappers[count++] = wrapper;
#else
        TH_WORK_STEP();
        status = facade_keep_new(out, seen, wrapper);
        Py_DECREF(wrapper);
#endif
#ifdef Py_GIL_DISABLED
            if (status < 0) { /* GCOVR_EXCL_BR_LINE: the append only fails on allocation failure */
                break;        /* GCOVR_EXCL_LINE */
            }
        } while (0);
        node_guard_end(&guard);
        if (status < 0) {
            break;
        }
#endif
    }
#ifndef Py_GIL_DISABLED
    PyMem_Free(seen.entries);
    PyObject *out = status < 0 ? NULL : PyList_New(count);
    if (out == NULL) {
        for (Py_ssize_t index = 0; index < count; index++) { /* GCOVR_EXCL_BR_LINE: valid Query allocation failure */
            Py_DECREF(wrappers[index]);                      /* GCOVR_EXCL_LINE: valid Query allocation failure */
        } /* GCOVR_EXCL_LINE: valid Query allocation failure */
    } else {
        for (Py_ssize_t index = 0; index < count; index++) {
            PyList_SET_ITEM(out, index, wrappers[index]);
        }
    }
    if (wrappers != local) {
        PyMem_Free(wrappers);
    }
#else
    Py_DECREF(seen);
    if (status < 0) {
        Py_DECREF(out);
        return NULL;
    }
#endif
    return out;
}

/* _query_children(module, nodes) -> list[Element]: the element children of every wrapped node, in order. A set of
   distinct parents has distinct children, so nothing is deduplicated. */
PyObject *turbohtml_query_children(PyObject *module, PyObject *args) {
    PyObject *nodes;
    if (!PyArg_ParseTuple(args, "O!", &PyList_Type, &nodes)) {
        return NULL;
    }
    PyObject *out = PyList_New(0);
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: list allocation cannot be forced to fail */
        return NULL;   /* GCOVR_EXCL_LINE */
    }
    int status = 0;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(nodes); index++) {
        PyObject *owner = PyList_GET_ITEM(nodes, index);
        th_node *node = facade_node(module, owner);
        if (node == NULL) {
            status = -1;
            break;
        }
#ifdef Py_GIL_DISABLED
        node_guard guard;
        node_guard_begin(&guard, (NodeObject *)owner, NULL);
        do {
            node = ((NodeObject *)owner)->node;
#endif
            module_state *state = PyModule_GetState(module);
            for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
                if (child->type != TH_NODE_ELEMENT) {
                    continue;
                }
                PyObject *wrapper = node_wrap_locked(state, ((NodeObject *)owner)->handle, child);
                if (wrapper == NULL) { /* GCOVR_EXCL_BR_LINE: wrapper allocation cannot be forced to fail */
                    status = -1;       /* GCOVR_EXCL_LINE */
                    break;             /* GCOVR_EXCL_LINE */
                }
                status = PyList_Append(out, wrapper);
                Py_DECREF(wrapper);
                if (status < 0) { /* GCOVR_EXCL_BR_LINE: the append only fails on allocation failure */
                    break;        /* GCOVR_EXCL_LINE */
                }
            }
#ifdef Py_GIL_DISABLED
        } while (0);
        node_guard_end(&guard);
#endif
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: wrapper or list allocation failure */
            break;        /* GCOVR_EXCL_LINE */
        }
    }
    if (status < 0) {
        Py_DECREF(out);
        return NULL;
    }
    return out;
}

/* _query_closest(module, nodes, selector) -> list[Element]: the nearest self-or-ancestor of every wrapped element
   that matches the selector, deduplicated, since siblings share one. */
PyObject *turbohtml_query_closest(PyObject *module, PyObject *args) {
    PyObject *nodes;
    PyObject *selector;
    if (facade_list_and_str(args, &nodes, &selector, "selector") < 0) {
        return NULL;
    }
    PyObject *out = PyList_New(0);
    if (out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;   /* GCOVR_EXCL_LINE */
    }
    /* the walk lives with the selector bindings: it shares one compiled selector and its memos across the set */
    if (node_css_closest_each(module, nodes, selector, out) < 0) {
        Py_DECREF(out);
        return NULL;
    }
    return out;
}

/* Join `parts` with a single space. */
static PyObject *facade_join(PyObject *parts) {
    PyObject *space = PyUnicode_FromString(" ");
    /* GCOVR_EXCL_BR_START: string allocation cannot be forced to fail */
    if (space == NULL) {
        return NULL; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    PyObject *joined = PyUnicode_Join(space, parts);
    Py_DECREF(space);
    return joined;
}

/* How many other members of nodes enclose each member, as a PyMem array the caller frees, or NULL with an exception
   set. above maps a climbed node to one more than the members at or above it, so a climb stops at a node an earlier
   climb passed and each ancestor is climbed once. */
static Py_ssize_t *facade_member_depths(PyObject *module, PyObject *nodes) {
    Py_ssize_t count = PyList_GET_SIZE(nodes);
    Py_ssize_t *depths = PyMem_Calloc((size_t)count, sizeof(Py_ssize_t));
    th_node_map members = {0};
    th_node_map above = {0};
    int failed = depths == NULL;
    for (Py_ssize_t index = 0; !failed && index < count; index++) { /* GCOVR_EXCL_BR_LINE: failed only on allocation */
        th_node *member = facade_node(module, PyList_GET_ITEM(nodes, index));
        if (member == NULL) {            /* GCOVR_EXCL_BR_LINE: the set holds the elements _query_unique checked */
            PyMem_Free(depths);          /* GCOVR_EXCL_LINE */
            PyMem_Free(members.entries); /* GCOVR_EXCL_LINE */
            return NULL;                 /* GCOVR_EXCL_LINE */
        }
        failed = th_node_map_insert(&members, member, 1) < 0;
    }
    for (Py_ssize_t index = 0; !failed && index < count; index++) { /* GCOVR_EXCL_BR_LINE: failed only on allocation */
        PyObject *element = PyList_GET_ITEM(nodes, index);
        Py_BEGIN_CRITICAL_SECTION(((NodeObject *)element)->handle);
        th_node *member = ((NodeObject *)element)->node;
        Py_ssize_t enclosing = 1;
        th_node *stop = member;
        for (; stop != NULL && th_node_map_find(&above, stop) == 0; stop = stop->parent) {
            TH_WORK_STEP();
            enclosing += th_node_map_find(&members, stop);
        }
        enclosing += stop == NULL ? 0 : th_node_map_find(&above, stop) - 1;
        for (th_node *node = member; node != stop; node = node->parent) {
            TH_WORK_STEP();
            failed |= th_node_map_insert(&above, node, enclosing) < 0;
            enclosing -= th_node_map_find(&members, node);
        }
        depths[index] = th_node_map_find(&above, member) - 2;
        Py_END_CRITICAL_SECTION();
    }
    PyMem_Free(members.entries);
    PyMem_Free(above.entries);
    if (failed) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(depths); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyErr_NoMemory();   /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return depths;
}

/* _query_text(module, nodes) -> str: the wrapped elements' text, joined with a space. */
PyObject *turbohtml_query_text(PyObject *module, PyObject *args) {
    PyObject *nodes;
    if (!PyArg_ParseTuple(args, "O!", &PyList_Type, &nodes)) {
        return NULL;
    }
    PyObject *parts = PyList_New(0);
    /* GCOVR_EXCL_BR_START: list allocation cannot be forced to fail */
    if (parts == NULL) {
        return NULL; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    /* A member's text is collected again for each member it is nested in. The HTML parser nests no deeper than
       TH_MAX_TREE_DEPTH, so only members past that depth, which only XML or built trees reach, draw on the allowance.
       Every member draws on it until it first runs out, so a small result never measures the depths. */
    PyObject *node_type = ((module_state *)PyModule_GetState(module))->node_type;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(nodes); index++) {
        if (facade_member(nodes, index, node_type, "nodes") == NULL) {
            Py_DECREF(parts);
            return NULL;
        }
    }
    Py_ssize_t remaining = (Py_ssize_t)64 * 1024 * 1024;
    Py_ssize_t *depths = NULL;
    int status = 0;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(nodes); index++) {
        PyObject *text = PyObject_GetAttrString(PyList_GET_ITEM(nodes, index), "text");
        /* GCOVR_EXCL_BR_START: the text property only fails on allocation failure */
        if (text == NULL) {
            status = -1; /* GCOVR_EXCL_LINE */
            break;       /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
        Py_ssize_t length = PyUnicode_GET_LENGTH(text);
        if (depths == NULL && length > remaining) {
            depths = facade_member_depths(module, nodes);
            /* GCOVR_EXCL_BR_START: allocation failure cannot be forced from a test */
            if (depths == NULL) {
                Py_DECREF(text); /* GCOVR_EXCL_LINE */
                status = -1;     /* GCOVR_EXCL_LINE */
                break;           /* GCOVR_EXCL_LINE */
            }
            /* GCOVR_EXCL_BR_STOP */
            remaining = (Py_ssize_t)64 * 1024 * 1024;
            for (Py_ssize_t before = 0; before < index; before++) {
                if (depths[before] >= TH_MAX_TREE_DEPTH) {
                    remaining -= PyUnicode_GET_LENGTH(PyList_GET_ITEM(parts, before));
                }
            }
        }
        if (depths == NULL || depths[index] >= TH_MAX_TREE_DEPTH) {
            if (length > remaining) {
                PyErr_SetString(PyExc_ValueError, "query text exceeds allowance");
                Py_DECREF(text);
                status = -1;
                break;
            }
            remaining -= length;
        }
        status = PyList_Append(parts, text);
        Py_DECREF(text);
        /* GCOVR_EXCL_BR_START: the append only fails on allocation failure */
        if (status < 0) {
            break; /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
    }
    PyMem_Free(depths);
    PyObject *joined = status < 0 ? NULL : facade_join(parts);
    Py_DECREF(parts);
    return joined;
}

/* The `attrs` mapping of one wrapper. */
static PyObject *facade_attrs(PyObject *element) {
    return PyObject_GetAttrString(element, "attrs");
}

/* _query_attr(module, nodes, name) -> str | None: the first element's attribute, a tokenized one joined with a
   space, or None when the set is empty or the attribute is absent. */
PyObject *turbohtml_query_attr(PyObject *module, PyObject *args) {
    PyObject *nodes;
    PyObject *name;
    if (facade_list_and_str(args, &nodes, &name, "attribute name") < 0) {
        return NULL;
    }
    if (PyList_GET_SIZE(nodes) == 0) {
        Py_RETURN_NONE;
    }
    PyObject *element =
        facade_member(nodes, 0, ((module_state *)PyModule_GetState(module))->element_type, "Element instances");
    if (element == NULL) {
        return NULL;
    }
    PyObject *attrs = facade_attrs(element);
    if (attrs == NULL) { /* GCOVR_EXCL_BR_LINE: the attrs property cannot fail for an element */
        return NULL;     /* GCOVR_EXCL_LINE */
    }
    PyObject *value = PyObject_GetItem(attrs, name);
    Py_DECREF(attrs);
    if (value == NULL) {
        PyErr_Clear(); /* absent, which reads as None rather than an error */
        Py_RETURN_NONE;
    }
    if (!PyList_Check(value)) {
        return value; /* a plain attribute is its own answer */
    }
    PyObject *joined = facade_join(value); /* class and the other tokenized attributes read back space-joined */
    Py_DECREF(value);
    return joined;
}

/* The `class` attribute as a fresh list of its tokens; the tree stores it tokenized or omits it entirely. */
static PyObject *facade_class_list(PyObject *element) {
    PyObject *attrs = facade_attrs(element);
    if (attrs == NULL) { /* GCOVR_EXCL_BR_LINE: the attrs property cannot fail for an element */
        return NULL;     /* GCOVR_EXCL_LINE */
    }
    PyObject *key = PyUnicode_FromString("class");
    PyObject *value = key == NULL ? NULL : PyObject_GetItem(attrs, key); /* GCOVR_EXCL_BR_LINE: allocation */
    Py_XDECREF(key);
    Py_DECREF(attrs);
    if (value == NULL) {
        PyErr_Clear(); /* no class attribute, which is an empty token list rather than an error */
        return PyList_New(0);
    }
    /* the tree stores class tokenized whatever a caller assigns, so the value is always a list here */
    PyObject *copy = PyList_GetSlice(value, 0, PyList_GET_SIZE(value));
    Py_DECREF(value);
    return copy;
}

/* Store `classes` as the element's class attribute. */
static int facade_set_classes(PyObject *element, PyObject *classes) {
    PyObject *attrs = facade_attrs(element);
    if (attrs == NULL) { /* GCOVR_EXCL_BR_LINE: the attrs property cannot fail for an element */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    PyObject *key = PyUnicode_FromString("class");
    int status = key == NULL ? -1 : PyObject_SetItem(attrs, key, classes); /* GCOVR_EXCL_BR_LINE: allocation */
    Py_XDECREF(key);
    Py_DECREF(attrs);
    return status; /* GCOVR_EXCL_BR_LINE: the assignment only fails on allocation failure */
}

/* _query_has_class(module, nodes, name) -> bool: does any wrapped element carry the class? */
PyObject *turbohtml_query_has_class(PyObject *module, PyObject *args) {
    PyObject *nodes;
    PyObject *name;
    if (facade_list_and_str(args, &nodes, &name, "class name") < 0) {
        return NULL;
    }
    PyObject *element_type = ((module_state *)PyModule_GetState(module))->element_type;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(nodes); index++) {
        PyObject *element = facade_member(nodes, index, element_type, "Element instances");
        if (element == NULL) {
            return NULL;
        }
        PyObject *classes = facade_class_list(element);
        if (classes == NULL) { /* GCOVR_EXCL_BR_LINE: the class read cannot fail for an element */
            return NULL;       /* GCOVR_EXCL_LINE */
        }
        int held = PySequence_Contains(classes, name);
        Py_DECREF(classes);
        if (held != 0) { /* GCOVR_EXCL_BR_LINE: string membership cannot fail */
            return Py_NewRef(Py_True);
        }
    }
    Py_RETURN_FALSE;
}

enum facade_class_edit { FACADE_CLASS_ADD, FACADE_CLASS_REMOVE, FACADE_CLASS_TOGGLE };

/* Apply one class edit across the wrapped elements; the caller answers with its own query object. */
static PyObject *facade_edit_classes(PyObject *module, PyObject *args, enum facade_class_edit edit) {
    PyObject *nodes;
    PyObject *name;
    if (facade_list_and_str(args, &nodes, &name, "class name") < 0) {
        return NULL;
    }
    PyObject *element_type = ((module_state *)PyModule_GetState(module))->element_type;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(nodes); index++) {
        PyObject *element = facade_member(nodes, index, element_type, "Element instances");
        if (element == NULL) {
            return NULL;
        }
        PyObject *classes = facade_class_list(element);
        if (classes == NULL) { /* GCOVR_EXCL_BR_LINE: the class read cannot fail for an element */
            return NULL;       /* GCOVR_EXCL_LINE */
        }
        int held = PySequence_Contains(classes, name);
        int status = 0;
        if (held < 0) {  /* GCOVR_EXCL_BR_LINE: string membership cannot fail */
            status = -1; /* GCOVR_EXCL_LINE */
        } else if (held == 0 && edit != FACADE_CLASS_REMOVE) {
            /* absent: add and toggle both put it on, and only they write when nothing changes for remove */
            /* GCOVR_EXCL_BR_START: the append only fails on allocation failure */
            status = PyList_Append(classes, name);
            status = status < 0 ? -1 : facade_set_classes(element, classes);
            /* GCOVR_EXCL_BR_STOP */
        } else if (held == 1 && edit != FACADE_CLASS_ADD) {
            /* present: remove and toggle both take it off, keeping every other token in order */
            PyObject *kept = PyList_New(0);
            status = kept == NULL ? -1 : 0; /* GCOVR_EXCL_BR_LINE: list allocation cannot be forced to fail */
            for (Py_ssize_t at = 0; at < PyList_GET_SIZE(classes); at++) {
                PyObject *token = PyList_GET_ITEM(classes, at);
                /* GCOVR_EXCL_BR_START: the append only fails on allocation failure */
                status = PyUnicode_Compare(token, name) == 0 ? status : PyList_Append(kept, token);
                /* GCOVR_EXCL_BR_STOP */
            }
            status = status < 0 ? -1 : facade_set_classes(element, kept); /* GCOVR_EXCL_BR_LINE: allocation */
            Py_XDECREF(kept);
        }
        Py_DECREF(classes);
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: every failure above is an allocation failure */
            return NULL;  /* GCOVR_EXCL_LINE */
        }
    }
    Py_RETURN_NONE;
}

/* _query_add_class(module, nodes, name) -> None */
PyObject *turbohtml_query_add_class(PyObject *module, PyObject *args) {
    return facade_edit_classes(module, args, FACADE_CLASS_ADD);
}

/* _query_remove_class(module, nodes, name) -> None */
PyObject *turbohtml_query_remove_class(PyObject *module, PyObject *args) {
    return facade_edit_classes(module, args, FACADE_CLASS_REMOVE);
}

/* _query_toggle_class(module, nodes, name) -> None */
PyObject *turbohtml_query_toggle_class(PyObject *module, PyObject *args) {
    return facade_edit_classes(module, args, FACADE_CLASS_TOGGLE);
}
