/* Elements and their attributes: the live attribute view, form-control value semantics, and the
   find/select/xpath/regex query plus structural-mutation bindings. */

#include "dom/nodes.h"
#include "dom/form_value.h"
#include "core/hash.h"
#include "core/node_map.h"

#include "core/vec.h" /* th_grow_cap overflow-safe buffer growth */

#include "css/select/selector.h"
#include "tokenizer/xml_names.h"

static uint64_t path_id_hash(const Py_UCS4 *value, Py_ssize_t len, int ci, int keyed);

static int element_attr_value(PyObject *value, Py_UCS4 *scratch, Py_UCS4 **points, Py_ssize_t *len, int *has_value);

/* Encode a str key into a freshly allocated UTF-8 buffer for an attribute lookup;
   *out_len its length. Folded to match an HTML tree's lowercased names, kept verbatim
   for a case-sensitive XML tree. NULL with TypeError when the key is not a str, or with
   MemoryError. Caller frees with PyMem_Free. */
char *attr_key_utf8(th_tree *tree, PyObject *key, Py_ssize_t *out_len) {
    if (!PyUnicode_Check(key)) {
        PyErr_SetString(PyExc_TypeError, "attribute name must be a str");
        return NULL;
    }
    Py_ssize_t len;
    const char *utf8 = PyUnicode_AsUTF8AndSize(key, &len);
    if (utf8 == NULL) { /* GCOVR_EXCL_BR_LINE: a lone-surrogate name cannot encode, hard to force */
        return NULL;    /* GCOVR_EXCL_LINE: surrogate path */
    }
    char *name = PyMem_Malloc((size_t)(len ? len : 1));
    if (name == NULL) {                  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return (void *)PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int fold = !th_tree_is_xml(tree);
    for (Py_ssize_t index = 0; index < len; index++) {
        char ch = utf8[index];
        name[index] = fold && ch >= 'A' && ch <= 'Z' ? (char)(ch + 32) : ch;
    }
    *out_len = len;
    return name;
}

/* The live mutable view of an element's attributes: a mapping name -> value over
   the node's own attribute array, so reads and edits go straight to the tree. */
static PyObject *attrs_new(module_state *state, NodeObject *owner) {
    PyTypeObject *type = (PyTypeObject *)state->attrs_type;
    AttrsObject *self = (AttrsObject *)type->tp_alloc(type, 0);
    if (self == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    self->owner = (NodeObject *)Py_NewRef((PyObject *)owner);
    return (PyObject *)self;
}

static void attrs_dealloc(PyObject *self) {
    PyTypeObject *type = Py_TYPE(self);
    Py_DECREF(((AttrsObject *)self)->owner);
    type->tp_free(self);
    Py_DECREF(type);
}

static PyObject *attrs_value(PyObject *self, const th_node_attr *attr) {
    if (((AttrsObject *)self)->flat) {
        return attr->value == NULL ? PyUnicode_FromString("") : ucs4_to_str(attr->value, attr->value_len);
    }
    return attr_value_obj(attr);
}

TH_NODE_API(static, Py_ssize_t, attrs_length, (PyObject * self), (self), (PyObject * self),
            ((AttrsObject *)self)->owner, NULL) {
    Py_ssize_t count;
    NodeObject *owner = ((AttrsObject *)self)->owner;
    Py_BEGIN_CRITICAL_SECTION(owner->handle);
    count = owner->node->attr_count;
    Py_END_CRITICAL_SECTION();
    return count;
}

TH_NODE_API(static, PyObject *, attrs_subscript, (PyObject * self, PyObject *key), (self, key),
            (PyObject * self, PyObject *key), ((AttrsObject *)self)->owner, NULL) {
    Py_ssize_t len;
    NodeObject *owner = ((AttrsObject *)self)->owner;
    char *name = attr_key_utf8(tree_of((PyObject *)owner), key, &len);
    if (name == NULL) {
        return NULL;
    }
    th_node *node = owner->node;
    Py_ssize_t index;
    PyObject *result = NULL;
    /* hold the per-tree lock across the lookup and the value read so a concurrent attr
       set/del cannot resize the attribute array between them (a no-op on the GIL build) */
    Py_BEGIN_CRITICAL_SECTION(owner->handle);
    index = find_attr_index(tree_of((PyObject *)owner), node, name, len);
    if (index >= 0) {
        result = attrs_value(self, &node->attrs[index]);
    }
    Py_END_CRITICAL_SECTION();
    PyMem_Free(name);
    if (index < 0) {
        PyErr_SetObject(PyExc_KeyError, key);
        return NULL;
    }
    return result;
}

TH_NODE_API(static, int, attrs_ass_subscript, (PyObject * self, PyObject *key, PyObject *value), (self, key, value),
            (PyObject * self, PyObject *key, PyObject *value), ((AttrsObject *)self)->owner, NULL) {
    NodeObject *owner = ((AttrsObject *)self)->owner;
    th_node *node = owner->node;
    th_tree *tree = tree_of((PyObject *)owner);
    if (value == NULL) {
        Py_ssize_t len;
        char *name = attr_key_utf8(tree, key, &len);
        if (name == NULL) {
            return -1;
        }
        int removed;
        Py_BEGIN_CRITICAL_SECTION(owner->handle);
        removed = th_node_attr_del(tree, node, name, len);
        Py_END_CRITICAL_SECTION();
        PyMem_Free(name);
        if (!removed) {
            PyErr_SetObject(PyExc_KeyError, key);
            return -1;
        }
        return 0;
    }
    if (!PyUnicode_Check(key)) {
        PyErr_SetString(PyExc_TypeError, "attribute name must be a str");
        return -1;
    }
    if (th_validate_markup_name(key, 1) < 0) {
        return -1;
    }
    Py_ssize_t len;
    char *name = attr_key_utf8(tree, key, &len);
    if (name == NULL) { /* GCOVR_EXCL_BR_LINE: a validated name encodes, so only an allocation fails here */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_UCS4 *points;
    Py_ssize_t value_len;
    int has_value;
    int bad = element_attr_value(value, NULL, &points, &value_len, &has_value) < 0;
    int rc = -1;
    if (!bad) {
        Py_BEGIN_CRITICAL_SECTION(owner->handle);
        rc = th_node_attr_set(tree, node, name, len, points, value_len, has_value);
        Py_END_CRITICAL_SECTION();
    }
    PyMem_Free(name);
    if (bad) {
        return -1;
    }
    PyMem_Free(points);
    if (rc < 0) {         /* GCOVR_EXCL_BR_LINE: th_node_attr_set only fails to allocate */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return 0;
}

TH_NODE_API(static, int, attrs_contains, (PyObject * self, PyObject *key), (self, key),
            (PyObject * self, PyObject *key), ((AttrsObject *)self)->owner, NULL) {
    if (!PyUnicode_Check(key)) {
        return 0; /* a non-str key is never an attribute name */
    }
    Py_ssize_t len;
    NodeObject *owner = ((AttrsObject *)self)->owner;
    char *name = attr_key_utf8(tree_of((PyObject *)owner), key, &len);
    if (name == NULL) { /* GCOVR_EXCL_BR_LINE: key is a str here, so this cannot fail */
        return -1;      /* GCOVR_EXCL_LINE: unreachable */
    }
    Py_ssize_t index;
    Py_BEGIN_CRITICAL_SECTION(owner->handle);
    index = find_attr_index(tree_of((PyObject *)owner), owner->node, name, len);
    Py_END_CRITICAL_SECTION();
    PyMem_Free(name);
    return index >= 0;
}

enum attrs_view { ATTRS_KEYS, ATTRS_VALUES, ATTRS_ITEMS };

/* Materialize the attribute names, values, or (name, value) pairs as a list. */
static PyObject *attrs_collect(PyObject *self, enum attrs_view kind) {
    NodeObject *owner = ((AttrsObject *)self)->owner;
    th_node *node = owner->node;
    th_tree *tree = tree_of((PyObject *)owner);
    const Py_ssize_t count = node->attr_count;
    const th_node_attr *attrs = node->attrs;
#if PY_VERSION_HEX < 0x030C0000 && !defined(PYPY_VERSION)
    /* Older CPython allocations can run callbacks that mutate or adopt the owner. */
    th_node_attr *snapshot = NULL;
    if (count > 0) {
        snapshot = PyMem_Malloc((size_t)count * sizeof(th_node_attr));
        if (snapshot == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure */
            return PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        }
        memcpy(snapshot, attrs, (size_t)count * sizeof(th_node_attr));
    }
    attrs = snapshot;
    PyObject *handle = Py_NewRef(owner->handle);
#endif
    PyObject *out;
    Py_BEGIN_CRITICAL_SECTION(owner->handle);
    out = PyList_New(count);
    if (out != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        for (Py_ssize_t index = 0; index < count; index++) {
            const th_node_attr *attr = &attrs[index];
            PyObject *item;
            if (kind == ATTRS_VALUES) {
                item = attrs_value(self, attr);
            } else {
                PyObject *name = attr_name_obj(tree, attr);
                if (name == NULL) { /* GCOVR_EXCL_BR_LINE: a stored name always decodes */
                    Py_DECREF(out); /* GCOVR_EXCL_LINE: decode-failure path */
                    out = NULL;     /* GCOVR_EXCL_LINE: decode-failure path */
                    break;          /* GCOVR_EXCL_LINE: decode-failure path */
                }
                if (kind == ATTRS_KEYS) {
                    item = name;
                } else {
                    PyObject *value = attrs_value(self, attr);
                    if (value == NULL) { /* GCOVR_EXCL_BR_LINE: value object build cannot be forced to fail */
                        Py_DECREF(name); /* GCOVR_EXCL_LINE: alloc-failure path */
                        Py_DECREF(out);  /* GCOVR_EXCL_LINE: alloc-failure path */
                        out = NULL;      /* GCOVR_EXCL_LINE: alloc-failure path */
                        break;           /* GCOVR_EXCL_LINE: alloc-failure path */
                    }
                    item = PyTuple_Pack(2, name, value);
                    Py_DECREF(name);
                    Py_DECREF(value);
                }
            }
            if (item == NULL) { /* GCOVR_EXCL_BR_LINE: item build cannot be forced to fail */
                Py_DECREF(out); /* GCOVR_EXCL_LINE: alloc-failure path */
                out = NULL;     /* GCOVR_EXCL_LINE: alloc-failure path */
                break;          /* GCOVR_EXCL_LINE: alloc-failure path */
            }
            PyList_SET_ITEM(out, index, item);
        }
    }
    Py_END_CRITICAL_SECTION();
#if PY_VERSION_HEX < 0x030C0000 && !defined(PYPY_VERSION)
    PyMem_Free(snapshot);
    Py_DECREF(handle);
#endif
    return out;
}

TH_NODE_API(static, PyObject *, attrs_iter, (PyObject * self), (self), (PyObject * self), ((AttrsObject *)self)->owner,
            NULL) {
    PyObject *names = attrs_collect(self, ATTRS_KEYS);
    if (names == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;     /* GCOVR_EXCL_LINE */
    }
    PyObject *iterator = PyObject_GetIter(names);
    Py_DECREF(names);
    return iterator;
}

TH_NODE_API(static, PyObject *, attrs_keys, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), ((AttrsObject *)self)->owner, NULL) {
    return attrs_collect(self, ATTRS_KEYS);
}

TH_NODE_API(static, PyObject *, attrs_values, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), ((AttrsObject *)self)->owner, NULL) {
    return attrs_collect(self, ATTRS_VALUES);
}

TH_NODE_API(static, PyObject *, attrs_items, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), ((AttrsObject *)self)->owner, NULL) {
    return attrs_collect(self, ATTRS_ITEMS);
}

TH_NODE_API(static, PyObject *, attrs_get, (PyObject * self, PyObject *args), (self, args),
            (PyObject * self, PyObject *args), ((AttrsObject *)self)->owner, NULL) {
    PyObject *key;
    PyObject *fallback = Py_None;
    if (!PyArg_ParseTuple(args, "O|O", &key, &fallback)) {
        return NULL;
    }
    if (PyUnicode_Check(key)) {
        Py_ssize_t len;
        NodeObject *owner = ((AttrsObject *)self)->owner;
        char *name = attr_key_utf8(tree_of((PyObject *)owner), key, &len);
        if (name == NULL) { /* GCOVR_EXCL_BR_LINE: key is a str here */
            return NULL;    /* GCOVR_EXCL_LINE: unreachable */
        }
        th_node *node = owner->node;
        Py_ssize_t index;
        PyObject *result = NULL;
        Py_BEGIN_CRITICAL_SECTION(owner->handle);
        index = find_attr_index(tree_of((PyObject *)owner), node, name, len);
        if (index >= 0) {
            result = attrs_value(self, &node->attrs[index]);
        }
        Py_END_CRITICAL_SECTION();
        PyMem_Free(name);
        if (index >= 0) {
            return result;
        }
    }
    return Py_NewRef(fallback);
}

/* A snapshot dict of the attributes, in source order. */
static PyObject *attrs_to_dict(PyObject *self) {
    PyObject *items = attrs_collect(self, ATTRS_ITEMS);
    if (items == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *mapping = PyObject_CallOneArg((PyObject *)&PyDict_Type, items);
    Py_DECREF(items);
    return mapping;
}

TH_NODE_API(static, PyObject *, attrs_repr, (PyObject * self), (self), (PyObject * self), ((AttrsObject *)self)->owner,
            NULL) {
    PyObject *mapping = attrs_to_dict(self);
    if (mapping == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *repr = PyObject_Repr(mapping);
    Py_DECREF(mapping);
    return repr;
}

TH_NODE_API(static, PyObject *, attrs_copy, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), ((AttrsObject *)self)->owner, NULL) {
    return attrs_to_dict(self);
}

/* Remove the attribute at index and return its value; the caller holds the tree lock. */
static PyObject *attrs_take(PyObject *self, th_tree *tree, th_node *node, Py_ssize_t index) {
    PyObject *value = attrs_value(self, &node->attrs[index]);
    th_node_attr_del_at(tree, node, index);
    return value;
}

TH_NODE_API(static, PyObject *, attrs_pop, (PyObject * self, PyObject *args), (self, args),
            (PyObject * self, PyObject *args), ((AttrsObject *)self)->owner, NULL) {
    PyObject *key;
    PyObject *fallback = NULL;
    if (!PyArg_ParseTuple(args, "O|O:pop", &key, &fallback)) {
        return NULL;
    }
    PyObject *result = NULL;
    if (PyUnicode_Check(key)) {
        Py_ssize_t len;
        NodeObject *owner = ((AttrsObject *)self)->owner;
        char *name = attr_key_utf8(tree_of((PyObject *)owner), key, &len);
        if (name == NULL) { /* GCOVR_EXCL_BR_LINE: key is a str here */
            return NULL;    /* GCOVR_EXCL_LINE: unreachable */
        }
        th_node *node = owner->node;
        /* one critical section, so another thread cannot remove the attribute between the read and the delete */
        Py_BEGIN_CRITICAL_SECTION(owner->handle);
        Py_ssize_t index = find_attr_index(tree_of((PyObject *)owner), node, name, len);
        if (index >= 0) {
            result = attrs_take(self, tree_of((PyObject *)owner), node, index);
        }
        Py_END_CRITICAL_SECTION();
        PyMem_Free(name);
    }
    if (result != NULL) {
        return result;
    }
    if (fallback != NULL) {
        return Py_NewRef(fallback);
    }
    PyErr_SetObject(PyExc_KeyError, key);
    return NULL;
}

TH_NODE_API(static, PyObject *, attrs_popitem, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), ((AttrsObject *)self)->owner, NULL) {
    NodeObject *owner = ((AttrsObject *)self)->owner;
    th_node *node = owner->node;
    th_tree *tree = tree_of((PyObject *)owner);
    PyObject *name = NULL;
    PyObject *value = NULL;
    Py_BEGIN_CRITICAL_SECTION(owner->handle);
    if (node->attr_count > 0) {
        Py_ssize_t last = node->attr_count - 1;
        name = attr_name_obj(tree, &node->attrs[last]);
        value = attrs_take(self, tree, node, last);
    }
    Py_END_CRITICAL_SECTION();
    if (name == NULL) {
        PyErr_SetString(PyExc_KeyError, "popitem(): attributes are empty");
        return NULL;
    }
    PyObject *pair = PyTuple_Pack(2, name, value);
    Py_DECREF(name);
    Py_DECREF(value);
    return pair;
}

TH_NODE_API(static, PyObject *, attrs_clear, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), ((AttrsObject *)self)->owner, NULL) {
    NodeObject *owner = ((AttrsObject *)self)->owner;
    th_node *node = owner->node;
    th_tree *tree = tree_of((PyObject *)owner);
    Py_BEGIN_CRITICAL_SECTION(owner->handle);
    /* last first and by position: no name scan and nothing to shift, so clearing is linear in the attribute count */
    while (node->attr_count > 0) {
        th_node_attr_del_at(tree, node, node->attr_count - 1);
    }
    Py_END_CRITICAL_SECTION();
    Py_RETURN_NONE;
}

TH_NODE_API(static, PyObject *, attrs_setdefault, (PyObject * self, PyObject *args), (self, args),
            (PyObject * self, PyObject *args), ((AttrsObject *)self)->owner, NULL) {
    PyObject *key;
    PyObject *fallback = Py_None;
    if (!PyArg_ParseTuple(args, "O|O:setdefault", &key, &fallback)) {
        return NULL;
    }
    PyObject *existing = attrs_subscript(self, key);
    if (existing != NULL || !PyErr_ExceptionMatches(PyExc_KeyError)) {
        return existing;
    }
    PyErr_Clear();
    if (attrs_ass_subscript(self, key, fallback) < 0) {
        return NULL;
    }
    return Py_NewRef(fallback);
}

/* Assign every pair of other (a mapping, or an iterable of pairs) and then of kwds, the way dict.update does. The
   pairs are gathered into a dict first, so a malformed argument fails before any attribute changes. */
static int attrs_merge(PyObject *self, PyObject *other, PyObject *kwds) {
    PyObject *pairs = other == NULL ? PyDict_New() : PyObject_CallOneArg((PyObject *)&PyDict_Type, other);
    if (pairs == NULL) {
        return -1;
    }
    int rc = kwds == NULL ? 0 : PyDict_Update(pairs, kwds);
    PyObject *key;
    PyObject *value;
    Py_ssize_t position = 0;
    while (rc == 0 && PyDict_Next(pairs, &position, &key, &value)) {
        rc = attrs_ass_subscript(self, key, value);
    }
    Py_DECREF(pairs);
    return rc;
}

TH_NODE_API(static, PyObject *, attrs_update, (PyObject * self, PyObject *args, PyObject *kwds), (self, args, kwds),
            (PyObject * self, PyObject *args, PyObject *kwds), ((AttrsObject *)self)->owner, NULL) {
    PyObject *other = NULL;
    if (!PyArg_UnpackTuple(args, "update", 0, 1, &other) || attrs_merge(self, other, kwds) < 0) {
        return NULL;
    }
    Py_RETURN_NONE;
}

/* Whether obj is an attrs view; the dealloc slot identifies the type without the module state. */
static int is_attrs(PyObject *obj) {
    return Py_TYPE(obj)->tp_dealloc == attrs_dealloc;
}

/* Whether obj is a mapping for comparison and |: a dict, a view, or any object with keys(), the test dict.update
   applies to its argument. */
static int is_mapping(PyObject *obj) {
    return PyDict_Check(obj) || is_attrs(obj) || PyObject_HasAttrString(obj, "keys");
}

/* A dict snapshot of obj: the attributes for an attrs view, else dict(obj). */
static PyObject *mapping_to_dict(PyObject *obj) {
    if (is_attrs(obj)) {
        return attrs_to_dict(obj);
    }
    return PyObject_CallOneArg((PyObject *)&PyDict_Type, obj);
}

TH_NODE_API(static, PyObject *, attrs_richcompare, (PyObject * self, PyObject *other, int op), (self, other, op),
            (PyObject * self, PyObject *other, int op), ((AttrsObject *)self)->owner,
            Py_TYPE(other) == Py_TYPE(self) ? ((AttrsObject *)other)->owner : NULL) {
    if (op != Py_EQ && op != Py_NE) {
        Py_RETURN_NOTIMPLEMENTED;
    }
    if (!is_mapping(other)) {
        Py_RETURN_NOTIMPLEMENTED;
    }
    PyObject *left = attrs_to_dict(self);
    PyObject *right = left == NULL ? NULL : mapping_to_dict(other); /* GCOVR_EXCL_BR_LINE: left is NULL on OOM only */
    PyObject *result = right == NULL ? NULL : PyObject_RichCompare(left, right, op);
    Py_XDECREF(left);
    Py_XDECREF(right);
    return result;
}

/* attrs | mapping and mapping | attrs return a new dict, as dict | dict does; the view itself is unchanged. */
static PyObject *attrs_or(PyObject *left, PyObject *right) {
    if (!is_mapping(left) || !is_mapping(right)) {
        Py_RETURN_NOTIMPLEMENTED;
    }
    PyObject *merged = mapping_to_dict(left);
    PyObject *extra = merged == NULL ? NULL : mapping_to_dict(right);
    int rc = extra == NULL ? -1 : PyDict_Update(merged, extra);
    Py_XDECREF(extra);
    if (rc < 0) {
        Py_XDECREF(merged);
        return NULL;
    }
    return merged;
}

TH_NODE_API(static, PyObject *, attrs_inplace_or, (PyObject * self, PyObject *other), (self, other),
            (PyObject * self, PyObject *other), ((AttrsObject *)self)->owner,
            Py_TYPE(other) == Py_TYPE(self) ? ((AttrsObject *)other)->owner : NULL) {
    if (!is_mapping(other)) {
        Py_RETURN_NOTIMPLEMENTED;
    }
    if (attrs_merge(self, other, NULL) < 0) {
        return NULL;
    }
    return Py_NewRef(self);
}

static PyMethodDef attrs_methods[] = {
    {"get", attrs_get, METH_VARARGS, "get(name, default=None) -> the value, or default when absent"},
    {"keys", attrs_keys, METH_NOARGS, "keys() -> the attribute names in source order"},
    {"values", attrs_values, METH_NOARGS, "values() -> the attribute values in source order"},
    {"items", attrs_items, METH_NOARGS, "items() -> the (name, value) pairs in source order"},
    {"pop", attrs_pop, METH_VARARGS, "pop(name[, default]) -> remove the attribute and return its value"},
    {"popitem", attrs_popitem, METH_NOARGS, "popitem() -> remove and return the last (name, value) pair"},
    {"setdefault", attrs_setdefault, METH_VARARGS,
     "setdefault(name, default=None) -> the value, setting default first when absent"},
    {"update", (PyCFunction)(void (*)(void))attrs_update, METH_VARARGS | METH_KEYWORDS,
     "update([other], **pairs) -> set every pair of other and then of pairs"},
    {"clear", attrs_clear, METH_NOARGS, "clear() -> remove every attribute"},
    {"copy", attrs_copy, METH_NOARGS, "copy()\n--\n\nReturn a dict snapshot of the attributes."},
    {NULL, NULL, 0, NULL},
};

static PyType_Slot attrs_slots[] = {
    {Py_tp_dealloc, attrs_dealloc},
    {Py_tp_repr, attrs_repr},
    {Py_mp_length, attrs_length},
    {Py_mp_subscript, attrs_subscript},
    {Py_mp_ass_subscript, attrs_ass_subscript},
    {Py_sq_contains, attrs_contains},
    {Py_tp_iter, attrs_iter},
    {Py_tp_methods, attrs_methods},
    {Py_tp_richcompare, attrs_richcompare},
    {Py_tp_hash, PyObject_HashNotImplemented},
    {Py_nb_or, attrs_or},
    {Py_nb_inplace_or, attrs_inplace_or},
    TH_SEALED_END,
};

PyType_Spec attrs_spec = {
    .name = "turbohtml._html._Attrs",
    .basicsize = sizeof(AttrsObject),
    .flags = Py_TPFLAGS_DEFAULT | TH_SEALED,
    .slots = attrs_slots,
};

TH_NODE_API(, PyObject *, element_get_tag, (PyObject * self, void *closure), (self, closure),
            (PyObject * self, void *Py_UNUSED(closure)), (NodeObject *)self, NULL) {
    th_node *node = ((NodeObject *)self)->node;
    return ucs4_to_str(node->text, node->text_len);
}

TH_NODE_API(static, PyObject *, element_get_namespace, (PyObject * self, void *closure), (self, closure),
            (PyObject * self, void *Py_UNUSED(closure)), (NodeObject *)self, NULL) {
    return Py_NewRef(state_of(self)->namespaces[((NodeObject *)self)->node->ns]);
}

TH_NODE_API(, PyObject *, element_get_attrs, (PyObject * self, void *closure), (self, closure),
            (PyObject * self, void *Py_UNUSED(closure)), (NodeObject *)self, NULL) {
    return attrs_new(state_of(self), (NodeObject *)self);
}

static int element_set_text(PyObject *self, PyObject *value, void *closure);

static int element_set_tag(PyObject *self, PyObject *value, void *closure);

static PyObject *element_get_field_value(PyObject *self, void *closure);

static int element_set_field_value(PyObject *self, PyObject *value, void *closure);

static PyObject *element_get_checked(PyObject *self, void *closure);

static int element_set_checked(PyObject *self, PyObject *value, void *closure);

PyDoc_STRVAR(field_value_doc, "the form control's value, with form semantics. Reading returns the value\n"
                              "attribute (defaulting to \"on\" for a checkbox/radio), a textarea's text, an\n"
                              "option's value (its stripped text when it has no value attribute), or the\n"
                              "selected option value(s) of a select (a list[str] when it is multiple, None\n"
                              "when nothing is selected); non-controls read None. Assigning a str writes the\n"
                              "value (selecting the matching option of a select), a list[str] selects a\n"
                              "multiple select, and None clears it. The checked state lives in\n"
                              "Element.checked, not here.");

PyDoc_STRVAR(checked_doc, "whether a checkbox or radio input is checked. Assigning requires a checkbox or\n"
                          "radio; setting a radio to True clears the other same-name radios in the owning\n"
                          "form (or document), the radio-group exclusivity rule.");

static PyGetSetDef element_getset[] = {
    {"tag", element_get_tag, element_set_tag,
     "the lowercased tag name; assigning renames the element in place, keeping its namespace, attributes and children",
     NULL},
    {"namespace", element_get_namespace, NULL, "the element's Namespace (HTML, SVG, or MATHML)", NULL},
    {"attrs", element_get_attrs, NULL,
     "the live mutable attribute mapping; token-list attributes (class, rel, ...) map to a list[str], a valueless "
     "attribute maps to None",
     NULL},
    {"text", node_get_text, element_set_text,
     "the element's text; assigning replaces all children with a single Text node", NULL},
    {"field_value", element_get_field_value, element_set_field_value, field_value_doc, NULL},
    {"checked", element_get_checked, element_set_checked, checked_doc, NULL},
    {"shadow_root", element_get_shadow_root, NULL,
     "this element's open shadow root, or None when it has none or the root is closed", NULL},
    {NULL, NULL, NULL, NULL, NULL},
};

/* Whether a code-point run equals a lowercase ASCII literal, comparing the run
   case-insensitively (the literal must already be lowercase). */
static int ucs4_iequals_ascii(const Py_UCS4 *value, Py_ssize_t len, const char *ascii) {
    for (Py_ssize_t index = 0; index < len; index++) {
        if (ascii[index] == '\0' || lower_ascii(value[index]) != (Py_UCS4)(unsigned char)ascii[index]) {
            return 0;
        }
    }
    return ascii[len] == '\0';
}

/* Whether two code-point runs are byte-for-byte equal (control name matching is
   case-sensitive, like form submission). */
static int ucs4_runs_equal(const Py_UCS4 *left, Py_ssize_t left_len, const Py_UCS4 *right, Py_ssize_t right_len) {
    if (left_len != right_len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < left_len; index++) {
        if (left[index] != right[index]) {
            return 0;
        }
    }
    return 1;
}

/* Whether an input element's type attribute equals a lowercase ASCII literal. */
static int input_type_is(th_node *node, const char *name) {
    const th_node_attr *type = find_node_attr(node, TH_ATTR_TYPE);
    return type != NULL && type->value != NULL && ucs4_iequals_ascii(type->value, type->value_len, name);
}

/* The submission category of an input by its type attribute. A missing or
   unrecognized type is text-like, the WHATWG default. */
enum field_kind { FIELD_TEXTLIKE, FIELD_CHECKABLE, FIELD_BUTTONLIKE, FIELD_FILE };

static enum field_kind input_kind(const th_node_attr *type) {
    if (type == NULL || type->value == NULL) {
        return FIELD_TEXTLIKE;
    }
    const Py_UCS4 *value = type->value;
    Py_ssize_t len = type->value_len;
    if (ucs4_iequals_ascii(value, len, "checkbox") || ucs4_iequals_ascii(value, len, "radio")) {
        return FIELD_CHECKABLE;
    }
    if (ucs4_iequals_ascii(value, len, "submit") || ucs4_iequals_ascii(value, len, "reset") ||
        ucs4_iequals_ascii(value, len, "button") || ucs4_iequals_ascii(value, len, "image")) {
        return FIELD_BUTTONLIKE;
    }
    if (ucs4_iequals_ascii(value, len, "file")) {
        return FIELD_FILE;
    }
    return FIELD_TEXTLIKE;
}

/* An attribute's value as a str, or the fallback str when the attribute is absent;
   a present-but-empty (or valueless) attribute is the empty string. */
static PyObject *attr_value_or(const th_node_attr *value, const char *fallback) {
    if (value == NULL) {
        return PyUnicode_FromString(fallback);
    }
    return value->value == NULL ? PyUnicode_FromString("") : ucs4_to_str(value->value, value->value_len);
}

static PyObject *value_attr_or(th_node *node, const char *fallback) {
    return attr_value_or(find_node_attr(node, TH_ATTR_VALUE), fallback);
}

/* A str from a code-point run with leading and trailing ASCII whitespace removed. */
static PyObject *stripped_str(const Py_UCS4 *buffer, Py_ssize_t len) {
    Py_ssize_t start = 0;
    Py_ssize_t end = len;
    while (start < end && is_space(buffer[start])) {
        start++;
    }
    while (end > start && is_space(buffer[end - 1])) {
        end--;
    }
    return ucs4_to_str(buffer + start, end - start);
}

/* An option's value: its value attribute if present (empty string when valueless),
   else its stripped text content (WHATWG option value rule). */
static PyObject *option_value_str(th_tree *tree, th_node *option) {
    const th_node_attr *value = find_node_attr(option, TH_ATTR_VALUE);
    if (value != NULL) {
        return value->value == NULL ? PyUnicode_FromString("") : ucs4_to_str(value->value, value->value_len);
    }
    Py_ssize_t len;
    Py_UCS4 *buffer = th_node_text(tree, option, &len);
    if (buffer == NULL) {        /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *result = stripped_str(buffer, len);
    PyMem_Free(buffer);
    return result;
}

/* The optgroups an option walk is inside and has already asked for their disabled attribute, outermost first. Every
   option asks its parent group, so without this a group's attribute list is searched once per option; with it, once
   per group. It is a stack, not one remembered group, because groups nest (the parser builds
   <optgroup><div><optgroup>) and an inner group's options then sit between two of the outer group's. Entries are
   compared and never dereferenced. A tree built by hand can nest groups deeper than the tree builder's cap; the groups
   past it are searched per option. */
typedef struct {
    uint64_t attr_version; /* the tree's attribute version the answers were read at */
    Py_ssize_t count;
    const th_node *groups[TH_MAX_TREE_DEPTH];
    uint8_t disabled[TH_MAX_TREE_DEPTH];
} optgroup_memo;

/* A walk starts with no answers; option_disabled records the version when it reads the first. */
static void optgroup_memo_init(optgroup_memo *memo) {
    memo->attr_version = 0;
    memo->count = 0;
}

/* Whether a select's list of options (HTML Standard) leaves out everything below node: an option under another
   option, a datalist, an hr, or a template's content has no nearest ancestor select, and one under a nested select
   belongs to that select, as option_nearest_select() has it in the tree builder. An SVG or MathML element that shares
   one of these atoms is none of them, so the list goes on below it. */
static int ends_option_descent(const th_node *node) {
    return ((node->atom == TH_TAG_OPTION || node->atom == TH_TAG_SELECT || node->atom == TH_TAG_DATALIST ||
             node->atom == TH_TAG_HR) &&
            node->ns == TH_NS_HTML) ||
           node->type == TH_NODE_CONTENT;
}

/* The node after node's subtree in root's preorder, or NULL past root's last descendant. As in preorder_next, the
   climb meets NULL when the cursor was detached (extract()) mid-walk. The memo drops each optgroup the climb leaves. */
static th_node *skip_option_subtree(th_node *node, th_node *root, optgroup_memo *memo) {
    while (node != NULL && node != root && node->next_sibling == NULL) { /* GCOVR_EXCL_BR_LINE: NULL as above */
        node = node->parent;
        if (memo != NULL && memo->count > 0 && memo->groups[memo->count - 1] == node) {
            memo->count--;
        }
    }
    return node == NULL || node == root ? NULL : node->next_sibling; /* GCOVR_EXCL_BR_LINE: NULL as above */
}

/* The next option after current in root's list of options, in document order. An option belongs to one select and
   no listed option holds another, so nested selects and nested options are each read once, not once per level. A walk
   that calls option_disabled passes its memo, which drops each optgroup as the walk climbs out of it; any other walk
   passes NULL. */
static th_node *next_option(th_node *current, th_node *root, optgroup_memo *memo) {
    /* current is root or an option this walk returned, and the list never goes below an option */
    th_node *node = current == root ? root->first_child : skip_option_subtree(current, root, memo);
    /* text nodes are TH_TAG_UNKNOWN, and an SVG or MathML element that shares the atom is no option */
    while (node != NULL && (node->atom != TH_TAG_OPTION || node->ns != TH_NS_HTML)) {
        node = node->first_child != NULL && !ends_option_descent(node) ? node->first_child
                                                                       : skip_option_subtree(node, root, memo);
    }
    return node;
}

/* WHATWG: an option is disabled if its own disabled attribute is present or it is a
   child of an optgroup whose disabled attribute is present. The memo belongs to the walk
   that reached the option and remembers the group's answer for its later options. */
static int option_disabled(th_tree *tree, th_node *option, optgroup_memo *memo) {
    if (find_node_attr(option, TH_ATTR_DISABLED) != NULL) {
        return 1;
    }
    /* an option enumerated within a select always has a parent; only optgroup elements
       carry this atom (text and content nodes are TH_TAG_UNKNOWN) */
    th_node *group = option->parent;
    if (group->atom != TH_TAG_OPTGROUP) {
        return 0;
    }
    /* Pair allocation can run callbacks, so drop the answers read before an attribute was last written. */
    uint64_t attr_version = th_tree_attr_version(tree);
    if (memo->attr_version != attr_version) {
        memo->attr_version = attr_version;
        memo->count = 0;
    }
    if (memo->count > 0 && memo->groups[memo->count - 1] == group) {
        return memo->disabled[memo->count - 1];
    }
    int disabled = find_node_attr(group, TH_ATTR_DISABLED) != NULL;
    if (memo->count < TH_MAX_TREE_DEPTH) {
        memo->groups[memo->count] = group;
        memo->disabled[memo->count++] = (uint8_t)disabled;
    }
    return disabled;
}

/* WHATWG display size of a single (non-multiple) select: the parsed non-negative
   integer of its size attribute when that parses to at least one digit, else 1. The
   default-first-option reset fires only when the display size is 1. */
static Py_ssize_t single_select_display_size(th_tree *tree, th_node *select) {
    Py_ssize_t index = find_attr_index(tree, select, "size", 4);
    if (index >= 0) {
        const th_node_attr *size = &select->attrs[index];
        if (size->value != NULL) {
            Py_ssize_t cursor = 0;
            while (cursor < size->value_len && is_space(size->value[cursor])) {
                cursor++;
            }
            Py_ssize_t number = 0;
            int digits = 0;
            while (cursor < size->value_len && size->value[cursor] >= '0' && size->value[cursor] <= '9') {
                number = number * 10 + (size->value[cursor] - '0');
                if (number > 0xffff) { /* a display size past this is meaningless and guards overflow */
                    number = 0xffff;
                }
                cursor++;
                digits = 1;
            }
            if (digits) {
                return number;
            }
        }
    }
    return 1;
}

/* The option a single (non-multiple) select resolves to: the last-marked selection
   (a disabled option still wins, keeping its selectedness), else the default first
   non-disabled option when the display size is 1, else NULL. Callers decide whether a
   disabled result is submittable. */
static th_node *single_select_selection(th_tree *tree, th_node *select) {
    th_node *selected = NULL;
    th_node *first_enabled = NULL;
    optgroup_memo memo;
    optgroup_memo_init(&memo);
    for (th_node *option = next_option(select, select, &memo); option != NULL;
         option = next_option(option, select, &memo)) {
        if (find_node_attr(option, TH_ATTR_SELECTED) != NULL) {
            selected = option;
        }
        if (first_enabled == NULL && !option_disabled(tree, option, &memo)) {
            first_enabled = option;
        }
    }
    if (selected != NULL) {
        return selected;
    }
    /* parse the size attribute only when an enabled option could actually be the
       default, so an empty or all-disabled select skips the scan */
    return first_enabled != NULL && single_select_display_size(tree, select) == 1 ? first_enabled : NULL;
}

/* The value(s) of a select: a list[str] of the selected options for a multiple
   select, else the resolved option's value, or None when no option is selected. */
static PyObject *select_value(th_tree *tree, th_node *select) {
    if (find_node_attr(select, TH_ATTR_MULTIPLE) != NULL) {
        PyObject *values = PyList_New(0);
        if (values == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        for (th_node *option = next_option(select, select, NULL); option != NULL;
             option = next_option(option, select, NULL)) {
            if (find_node_attr(option, TH_ATTR_SELECTED) == NULL) {
                continue;
            }
            PyObject *value = option_value_str(tree, option);
            if (value == NULL || PyList_Append(values, value) < 0) { /* GCOVR_EXCL_BR_LINE: alloc failure */
                Py_XDECREF(value);                                   /* GCOVR_EXCL_LINE: alloc-failure path */
                Py_DECREF(values);                                   /* GCOVR_EXCL_LINE: alloc-failure path */
                return NULL;                                         /* GCOVR_EXCL_LINE: alloc-failure path */
            }
            Py_DECREF(value);
        }
        return values;
    }
    th_node *use = single_select_selection(tree, select);
    if (use == NULL) {
        Py_RETURN_NONE;
    }
    return option_value_str(tree, use);
}

TH_NODE_API(static, PyObject *, element_get_field_value, (PyObject * self, void *closure), (self, closure),
            (PyObject * self, void *Py_UNUSED(closure)), (NodeObject *)self, NULL) {
    th_node *node = ((NodeObject *)self)->node;
    th_tree *tree = tree_of(self);
    PyObject *result = NULL;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    /* a foreign element that shares a control's atom has no value, as its text and options are not the control's */
    switch (node->ns == TH_NS_HTML ? node->atom : TH_TAG_UNKNOWN) {
    case TH_TAG_INPUT:
        result = value_attr_or(node, input_kind(find_node_attr(node, TH_ATTR_TYPE)) == FIELD_CHECKABLE ? "on" : "");
        break;
    case TH_TAG_TEXTAREA:
        result = str_from_accessor(th_node_text, tree, node);
        break;
    case TH_TAG_BUTTON:
        result = value_attr_or(node, "");
        break;
    case TH_TAG_OPTION:
        result = option_value_str(tree, node);
        break;
    case TH_TAG_SELECT:
        result = select_value(tree, node);
        break;
    default:
        result = Py_NewRef(Py_None);
        break;
    }
    Py_END_CRITICAL_SECTION();
    return result;
}

/* Write or, when value is None or a deletion, remove the value attribute. */
static int set_value_attr(PyObject *self, th_node *node, PyObject *value) {
    th_tree *tree = tree_of(self);
    if (value == NULL || value == Py_None) {
        Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
        th_node_attr_del(tree, node, "value", 5);
        Py_END_CRITICAL_SECTION();
        return 0;
    }
    if (!PyUnicode_Check(value)) {
        PyErr_SetString(PyExc_TypeError, "field_value must be a str or None");
        return -1;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(value);
    Py_UCS4 *points = PyUnicode_AsUCS4Copy(value);
    if (points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int rc;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    rc = th_node_attr_set(tree, node, "value", 5, points, len, 1);
    Py_END_CRITICAL_SECTION();
    PyMem_Free(points);
    if (rc < 0) {         /* GCOVR_EXCL_BR_LINE: th_node_attr_set only fails on OOM */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return 0;
}

/* Replace a textarea's children with a single Text node holding value, or clear it
   when value is None or a deletion. */
static int set_textarea_value(PyObject *self, th_node *node, PyObject *value) {
    int has_text = value != NULL && value != Py_None;
    if (has_text && !PyUnicode_Check(value)) {
        PyErr_SetString(PyExc_TypeError, "field_value must be a str or None");
        return -1;
    }
    Py_UCS4 *points = NULL;
    Py_ssize_t len = 0;
    if (has_text) {
        len = PyUnicode_GET_LENGTH(value);
        points = PyUnicode_AsUCS4Copy(value);
        if (points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    th_tree *tree = tree_of(self);
    int error = 0;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    handle_drop_index_edit(((NodeObject *)self)->handle, NULL, &node, 1);
    while (node->first_child != NULL) {
        th_node_remove_observed(tree, node->first_child);
    }
    th_node *text = len > 0 ? th_tree_make_data_node(tree, TH_NODE_TEXT, points, len) : NULL;
    /* GCOVR_EXCL_START: covered by the fuzz build's allocation-failure sweep */
    if (len > 0 && text == NULL) {
        PyErr_NoMemory();
        error = 1;
    }
    /* GCOVR_EXCL_STOP */
    if (text != NULL) {
        th_node_append_child_observed(tree, node, text);
    }
    Py_END_CRITICAL_SECTION();
    PyMem_Free(points);
    return error ? -1 : 0; /* GCOVR_EXCL_BR_LINE: error is set only on the excluded allocation failure */
}

/* The set of wanted option values for a select assignment: {value} for a single
   select (a str), the list members for a multiple select, or empty for None. */
static PyObject *wanted_values(th_node *select, PyObject *value) {
    int multiple = find_node_attr(select, TH_ATTR_MULTIPLE) != NULL;
    PyObject *wanted = PySet_New(NULL);
    if (wanted == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (value == NULL || value == Py_None) {
        return wanted;
    }
    if (multiple) {
        if (!PyList_Check(value)) {
            PyErr_SetString(PyExc_TypeError, "field_value of a multiple select must be a list of str or None");
            Py_DECREF(wanted);
            return NULL;
        }
        Py_ssize_t count = PyList_GET_SIZE(value);
        for (Py_ssize_t index = 0; index < count; index++) {
            PyObject *item = PyList_GET_ITEM(value, index);
            if (!PyUnicode_Check(item)) {
                PyErr_SetString(PyExc_TypeError, "field_value of a multiple select must be a list of str or None");
                Py_DECREF(wanted);
                return NULL;
            }
            if (PySet_Add(wanted, item) < 0) { /* GCOVR_EXCL_BR_LINE: PySet_Add only fails on OOM */
                Py_DECREF(wanted);             /* GCOVR_EXCL_LINE: allocation-failure path */
                return NULL;                   /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
        return wanted;
    }
    if (!PyUnicode_Check(value)) {
        PyErr_SetString(PyExc_TypeError, "field_value of a single select must be a str or None");
        Py_DECREF(wanted);
        return NULL;
    }
    if (PySet_Add(wanted, value) < 0) { /* GCOVR_EXCL_BR_LINE: PySet_Add only fails on OOM */
        Py_DECREF(wanted);              /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return wanted;
}

/* Select the options whose value is in wanted (only the first match for a single
   select) and deselect the rest. */
static int set_select_value(PyObject *self, th_node *select, PyObject *value) {
    PyObject *wanted = wanted_values(select, value);
    if (wanted == NULL) {
        return -1;
    }
    int multiple = find_node_attr(select, TH_ATTR_MULTIPLE) != NULL;
    th_tree *tree = tree_of(self);
    int error = 0;
    int selected_one = 0;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    for (th_node *option = next_option(select, select, NULL); option != NULL;
         option = next_option(option, select, NULL)) {
        PyObject *option_value = option_value_str(tree, option);
        if (option_value == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            error = 1;              /* GCOVR_EXCL_LINE: allocation-failure path */
            break;                  /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int want = PySet_Contains(wanted, option_value);
        Py_DECREF(option_value);
        if (want < 0) { /* GCOVR_EXCL_BR_LINE: membership of a str in a str set cannot raise */
            error = 1;  /* GCOVR_EXCL_LINE: allocation-failure path */
            break;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int select_it = want && (multiple || !selected_one);
        if (select_it) {
            selected_one = 1;
            if (th_node_attr_set(tree, option, "selected", 8, NULL, 0, 0) < 0) { /* GCOVR_EXCL_BR_LINE: OOM only */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
                error = 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
                break;            /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        } else {
            th_node_attr_del(tree, option, "selected", 8);
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(wanted);
    return error ? -1 : 0; /* GCOVR_EXCL_BR_LINE: error is set only on the excluded allocation failures */
}

TH_NODE_API(static, int, element_set_field_value, (PyObject * self, PyObject *value, void *closure),
            (self, value, closure), (PyObject * self, PyObject *value, void *Py_UNUSED(closure)), (NodeObject *)self,
            value != NULL && is_node(value, state_of(self)) ? (NodeObject *)value : NULL) {
    th_node *node = ((NodeObject *)self)->node;
    switch (node->ns == TH_NS_HTML ? node->atom : TH_TAG_UNKNOWN) {
    case TH_TAG_INPUT:
    case TH_TAG_BUTTON:
    case TH_TAG_OPTION:
        return set_value_attr(self, node, value);
    case TH_TAG_TEXTAREA:
        return set_textarea_value(self, node, value);
    case TH_TAG_SELECT:
        return set_select_value(self, node, value);
    default:
        PyErr_SetString(PyExc_TypeError, "field_value can only be set on a form control");
        return -1;
    }
}

TH_NODE_API(static, PyObject *, element_get_checked, (PyObject * self, void *closure), (self, closure),
            (PyObject * self, void *Py_UNUSED(closure)), (NodeObject *)self, NULL) {
    th_node *node = ((NodeObject *)self)->node;
    int present;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    present = find_node_attr(node, TH_ATTR_CHECKED) != NULL;
    Py_END_CRITICAL_SECTION();
    return PyBool_FromLong(present);
}

static int radio_tree_connected(th_tree *tree, th_node *root) {
    for (th_node *node = root; node != NULL;
         node = node->parent == NULL && th_node_is_shadow_root(node) ? th_shadow_host(tree, node) : node->parent) {
        if (node->type == TH_NODE_DOCUMENT) {
            return 1;
        }
    }
    return 0;
}

typedef struct {
    const Py_UCS4 *value;
    Py_ssize_t len;
    th_node *form;
} radio_id;

typedef struct {
    th_node *root;
    radio_id *ids;
    size_t mask;
    int keyed; /* 1 once a walk on FNV-1a passed TH_FAST_PROBE_LIMIT and ids moved to path_id_keyed */
    int connected;
} radio_group;

/* Seat every id under the root. 1 when a walk on FNV-1a went past TH_FAST_PROBE_LIMIT, which stops the fill, so the
   fill costs at most the limit per id before radio_ids_build starts it over keyed. */
static int radio_ids_fill(radio_group *group) {
    for (th_node *node = group->root; node != NULL; node = preorder_next(node, group->root)) {
        const th_node_attr *id = node->type == TH_NODE_ELEMENT ? find_node_attr(node, TH_ATTR_ID) : NULL;
        if (id == NULL || id->value_len == 0) {
            continue;
        }
        const size_t home = (size_t)path_id_hash(id->value, id->value_len, 0, group->keyed) & group->mask;
        size_t slot = home;
        while (group->ids[slot].value != NULL &&
               !ucs4_runs_equal(group->ids[slot].value, group->ids[slot].len, id->value, id->value_len)) {
            TH_WORK_STEP();
            slot = (slot + 1) & group->mask;
        }
        if (!group->keyed && ((slot - home) & group->mask) > TH_FAST_PROBE_LIMIT) {
            return 1;
        }
        if (group->ids[slot].value == NULL) {
            group->ids[slot] =
                (radio_id){id->value, id->value_len, node->ns == TH_NS_HTML && node->atom == TH_TAG_FORM ? node : NULL};
        }
    }
    return 0;
}

static int radio_ids_build(radio_group *group) {
    size_t count = 0;
    for (th_node *node = group->root; node != NULL; node = preorder_next(node, group->root)) {
        if (node->type == TH_NODE_ELEMENT && find_node_attr(node, TH_ATTR_ID) != NULL) {
            count++;
        }
    }
    size_t capacity = 8;
    while (capacity < count * 2) {
        capacity *= 2;
    }
    group->ids = PyMem_Calloc(capacity, sizeof(radio_id));
    if (group->ids == NULL) { /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
        PyErr_NoMemory();     /* GCOVR_EXCL_LINE */
        return -1;            /* GCOVR_EXCL_LINE */
    }
    group->mask = capacity - 1;
    if (radio_ids_fill(group)) {
        memset(group->ids, 0, capacity * sizeof(radio_id));
        group->keyed = 1;
        radio_ids_fill(group);
    }
    return 0;
}

/* radio_form_owner for a form id its path_id_hash walk missed: on keyed ids, the walk under path_id_keyed; on ids still
   on path_id_hash after a walk past TH_FAST_PROBE_LIMIT, that walk once the ids move to path_id_keyed for good. A miss
   walks to the end of the run its home falls in, and the page can line up homes into one long run without seating any
   id far from its own. Out of line, so the path_id_hash walk keeps its registers. */
static TH_NOINLINE int radio_form_owner_keyed(radio_group *group, const th_node_attr *form, th_node **owner) {
    if (!group->keyed) {
        PyMem_Free(group->ids);
        group->ids = NULL;
        group->keyed = 1;
        if (radio_ids_build(group) < 0) { /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
            return -1;                    /* GCOVR_EXCL_LINE */
        }
    }
    size_t slot = (size_t)path_id_hash(form->value, form->value_len, 0, 1) & group->mask;
    while (group->ids[slot].value != NULL) {
        if (ucs4_runs_equal(form->value, form->value_len, group->ids[slot].value, group->ids[slot].len)) {
            *owner = group->ids[slot].form;
            return 0;
        }
        TH_WORK_STEP();
        slot = (slot + 1) & group->mask;
    }
    return 0;
}

static int radio_form_owner(radio_group *group, th_node *ancestor, const th_node_attr *form, th_node **owner) {
    *owner = ancestor;
    if (form != NULL && group->connected) {
        *owner = NULL;
        if (form->value_len == 0) {
            return 0;
        }
        if (group->ids == NULL && radio_ids_build(group) < 0) { /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
            return -1;                                          /* GCOVR_EXCL_LINE */
        }
        /* The path_id_hash walk runs on keyed ids too: they hold each id once, so finding it anywhere is the answer,
           and runs under path_id_keyed are short wherever the walk starts. */
        size_t slot = (size_t)path_id_hash(form->value, form->value_len, 0, 0) & group->mask;
        const size_t home = slot;
        while (group->ids[slot].value != NULL) {
            if (ucs4_runs_equal(form->value, form->value_len, group->ids[slot].value, group->ids[slot].len)) {
                *owner = group->ids[slot].form;
                return 0;
            }
            TH_WORK_STEP();
            slot = (slot + 1) & group->mask;
        }
        return group->keyed || ((slot - home) & group->mask) > TH_FAST_PROBE_LIMIT
                   ? radio_form_owner_keyed(group, form, owner)
                   : 0;
    }
    return 0;
}

typedef struct radio_member {
    th_node *node;
    struct radio_member *next;
} radio_member;

struct radio_index {
    th_node_map by_node;
    radio_member *members;
};

typedef struct {
    th_node *owner;
    const th_node_attr *name;
    Py_ssize_t first;
    radio_member *last;
} radio_bucket;

void handle_drop_radios(HandleObject *handle) {
    if (handle->radios != NULL) {
        PyMem_Free(handle->radios->by_node.entries);
        PyMem_Free(handle->radios->members);
        PyMem_Free(handle->radios);
        handle->radios = NULL;
    }
}

static int radio_index_add(struct radio_index *index, radio_bucket *buckets, size_t mask, th_node *node, th_node *owner,
                           const th_node_attr *name) {
    size_t slot = (size_t)th_key_mix(path_id_hash(name->value, name->value_len, 0, 1) ^ (uintptr_t)owner) & mask;
    while (buckets[slot].name != NULL) {
        const th_node_attr *other = buckets[slot].name;
        if (buckets[slot].owner == owner &&
            ucs4_runs_equal(name->value, name->value_len, other->value, other->value_len)) {
            break;
        }
        slot = (slot + 1) & mask;
    }
    radio_bucket *bucket = &buckets[slot];
    radio_member *member = &index->members[index->by_node.count];
    member->node = node;
    if (bucket->last == NULL) {
        bucket->owner = owner;
        bucket->name = name;
        bucket->first = (Py_ssize_t)index->by_node.count + 1;
    } else {
        bucket->last->next = member;
    }
    bucket->last = member;
    return th_node_map_insert(&index->by_node, node, bucket->first);
}

/* Keep the enclosing forms on the traversal stack. An explicit form attribute overrides the nearest form only
   in a connected tree. The temporary buckets borrow attributes until the first checked attribute changes. */
static int radio_index_build(HandleObject *handle, th_node *radio) {
    th_node *root = radio;
    while (root->parent != NULL) {
        root = root->parent;
    }
    radio_group group = {.root = root, .connected = radio_tree_connected(handle->tree, root)};
    size_t count = 0, form_count = 0;
    for (th_node *node = root; node != NULL; node = preorder_next(node, root)) {
        TH_WORK_STEP();
        count += node->atom == TH_TAG_INPUT;
        form_count += node->atom == TH_TAG_FORM;
    }
    size_t capacity = 8;
    while (capacity < count * 2) {
        capacity *= 2;
    }
    radio_bucket *buckets = PyMem_Calloc(capacity, sizeof(*buckets));
    th_node **forms = PyMem_Calloc(form_count + 1, sizeof(*forms));
    handle->radios = PyMem_Calloc(1, sizeof(*handle->radios));
    if (buckets == NULL || forms == NULL || handle->radios == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        goto fail;                                                    /* GCOVR_EXCL_LINE */
    }
    handle->radios->members = PyMem_Calloc(count, sizeof(radio_member));
    if (handle->radios->members == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        goto fail;                         /* GCOVR_EXCL_LINE */
    }
    size_t depth = 0;
    for (th_node *node = root;;) {
        if (node->ns == TH_NS_HTML && node->atom == TH_TAG_FORM) {
            forms[++depth] = node;
        } else if (node->atom == TH_TAG_INPUT && input_type_is(node, "radio")) {
            const th_node_attr *name = find_node_attr(node, TH_ATTR_NAME);
            if (name != NULL && name->value_len != 0) {
                th_node *owner;
                const th_node_attr *form = find_node_attr(node, TH_ATTR_FORM);
                if (radio_form_owner(&group, forms[depth], form, &owner) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
                    goto fail;                                                  /* GCOVR_EXCL_LINE */
                }
                int added = radio_index_add(handle->radios, buckets, capacity - 1, node, owner, name);
                if (added < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    goto fail;   /* GCOVR_EXCL_LINE */
                }
            }
        }
        if (node->first_child != NULL) {
            node = node->first_child;
            continue;
        }
        while (node != root && node->next_sibling == NULL) {
            depth -= node == forms[depth];
            node = node->parent;
        }
        if (node == root) {
            break;
        }
        depth -= node == forms[depth];
        node = node->next_sibling;
    }
    PyMem_Free(group.ids);
    PyMem_Free(forms);
    PyMem_Free(buckets);
    return 0;
fail: /* GCOVR_EXCL_START: allocation failure */
    PyMem_Free(group.ids);
    PyMem_Free(forms);
    PyMem_Free(buckets);
    handle_drop_radios(handle);
    return -1;
    /* GCOVR_EXCL_STOP */
}

/* A small form without an id cannot own external radios. The document's input list also gives a complete
   group when all inputs are siblings. Bound both scans so larger forms pay for the index only once. */
static int clear_sibling_radios(HandleObject *handle, th_node *radio, const th_node_attr *name) {
    enum { limit = 32 };
    th_node *parent = radio->parent;
    if (parent == NULL || find_node_attr(radio, TH_ATTR_FORM) != NULL) {
        return 0;
    }
    th_node *checked[limit];
    int count = 0;
    if (parent->ns == TH_NS_HTML && parent->atom == TH_TAG_FORM && find_node_attr(parent, TH_ATTR_ID) == NULL) {
        int visited = 0;
        for (th_node *node = parent->first_child; node != NULL; node = node->next_sibling) {
            if (++visited > limit || node->first_child != NULL) {
                return 0;
            }
            if (node != radio && node->atom == TH_TAG_INPUT && find_node_attr(node, TH_ATTR_CHECKED) != NULL) {
                checked[count++] = node;
            }
        }
    } else {
        if (!handle->index_built) {
            return 0;
        }
        Py_ssize_t start = handle->index_offsets[TH_TAG_INPUT];
        Py_ssize_t end = handle->index_offsets[TH_TAG_INPUT + 1];
        if (end - start > limit) {
            return 0;
        }
        int found = 0;
        for (Py_ssize_t index = start; index < end; index++) {
            th_node *node = handle->index_nodes[index];
            if (node->parent != parent) {
                return 0;
            }
            if (node == radio) {
                found = 1;
            } else if (find_node_attr(node, TH_ATTR_CHECKED) != NULL) {
                checked[count++] = node;
            }
        }
        if (!found) {
            return 0;
        }
    }
    for (int index = 0; index < count; index++) {
        if (find_node_attr(checked[index], TH_ATTR_FORM) != NULL) {
            return 0;
        }
    }
    for (int index = 0; index < count; index++) {
        th_node *node = checked[index];
        const th_node_attr *other = find_node_attr(node, TH_ATTR_NAME);
        if (other != NULL && input_type_is(node, "radio") &&
            ucs4_runs_equal(name->value, name->value_len, other->value, other->value_len)) {
            th_node_attr_del(handle->tree, node, "checked", 7);
        }
    }
    return 1;
}

static int clear_radio_group(HandleObject *handle, th_node *radio) {
    const th_node_attr *name = find_node_attr(radio, TH_ATTR_NAME);
    if (name == NULL || name->value == NULL || name->value_len == 0) {
        return 0;
    }
    Py_ssize_t first = handle->radios == NULL ? 0 : th_node_map_find(&handle->radios->by_node, radio);
    if (first == 0) {
        if (clear_sibling_radios(handle, radio, name)) {
            return 0;
        }
        handle_drop_radios(handle);
        if (radio_index_build(handle, radio) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                              /* GCOVR_EXCL_LINE */
        }
        first = th_node_map_find(&handle->radios->by_node, radio);
    }
    /* Clear initial checks in document order for observers. From now on only the last selection can be checked. */
    radio_member *head = &handle->radios->members[first - 1];
    for (radio_member *member = head; member != NULL; member = member->next) {
        TH_WORK_STEP();
        if (member->node != radio && find_node_attr(member->node, TH_ATTR_CHECKED) != NULL) {
            th_node_attr_del(handle->tree, member->node, "checked", 7);
        }
    }
    *head = (radio_member){radio, NULL};
    return 0;
}

TH_NODE_API(static, int, element_set_checked, (PyObject * self, PyObject *value, void *closure), (self, value, closure),
            (PyObject * self, PyObject *value, void *Py_UNUSED(closure)), (NodeObject *)self,
            value != NULL && is_node(value, state_of(self)) ? (NodeObject *)value : NULL) {
    th_node *node = ((NodeObject *)self)->node;
    if (value == NULL) {
        PyErr_SetString(PyExc_TypeError, "cannot delete checked");
        return -1;
    }
    if (node->atom != TH_TAG_INPUT || (!input_type_is(node, "checkbox") && !input_type_is(node, "radio"))) {
        PyErr_SetString(PyExc_TypeError, "checked can only be set on a checkbox or radio input");
        return -1;
    }
    if (!PyBool_Check(value)) {
        int on = PyObject_IsTrue(value);
        if (on < 0) {
            return -1;
        }
        /* Truth callbacks can adopt the input into another tree. */
        return element_set_checked(self, on ? Py_True : Py_False, NULL);
    }
    th_tree *tree = tree_of(self);
    HandleObject *handle = (HandleObject *)((NodeObject *)self)->handle;
    int rc = 0;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    if (handle->radios != NULL && !th_tree_radio_index_valid(tree)) {
        handle_drop_radios(handle);
    }
    if (value == Py_True) {
        rc = th_node_attr_set(tree, node, "checked", 7, NULL, 0, 0);
        if (rc >= 0 && input_type_is(node, "radio")) { /* GCOVR_EXCL_BR_LINE: attr_set only fails on OOM */
            rc = clear_radio_group(handle, node);
        }
    } else {
        th_node_attr_del(tree, node, "checked", 7);
    }
    if (handle->radios != NULL) {
        th_tree_set_radio_index_valid(tree);
    }
    Py_END_CRITICAL_SECTION();
    if (rc < 0) {         /* GCOVR_EXCL_BR_LINE: the attribute store and the radio scan fail only to allocate */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return 0;
}

/* Whether node is an HTML element with this atom. An SVG or MathML element can share a local name with an HTML one, so
   the atom alone does not say which exclusion applies. */
static int is_html_atom(const th_node *node, uint16_t atom) {
    return node->atom == atom && node->ns == TH_NS_HTML;
}

static th_node *fieldset_first_legend(th_node *fieldset) {
    for (th_node *child = fieldset->first_child; child != NULL; child = child->next_sibling) {
        if (is_html_atom(child, TH_TAG_LEGEND)) {
            return child;
        }
    }
    return NULL;
}

/* CPython 3.12+ defers collection callbacks until this C call returns, so the control walk skips a disabled fieldset's
   subtree and no control needs to look up its ancestors. Older CPython, PyPy, and free-threaded builds walk instead. */
#if PY_VERSION_HEX < 0x030C0000 || defined(PYPY_VERSION) || defined(Py_GIL_DISABLED)
#define FORM_WALKS_ANCESTOR_FIELDSETS 1

static int control_in_first_legend(th_node *fieldset, th_node *control) {
    th_node *legend = fieldset_first_legend(fieldset);
    if (legend == NULL) {
        return 0;
    }
    for (th_node *ancestor = control->parent; ancestor != fieldset; ancestor = ancestor->parent) {
        if (ancestor == legend) {
            return 1;
        }
    }
    return 0;
}

/* Whether a disabling fieldset sits between a control and the form. */
static int fieldset_disables(th_node *control, th_node *form) {
    for (th_node *ancestor = control->parent; ancestor != form; ancestor = ancestor->parent) {
        if (ancestor == NULL) {
            return 1;
        }
        if (is_html_atom(ancestor, TH_TAG_FIELDSET) && find_node_attr(ancestor, TH_ATTR_DISABLED) != NULL &&
            !control_in_first_legend(ancestor, control)) {
            return 1;
        }
    }
    return 0;
}
#endif

/* The attributes a form control's submission reads, found in one pass over its attribute list (an element never
   holds two attributes of one name). */
typedef struct {
    const th_node_attr *name;
    const th_node_attr *type;
    const th_node_attr *value;
    const th_node_attr *checked;
    int disabled;
} control_attrs;

#ifdef FORM_WALKS_ANCESTOR_FIELDSETS
typedef PyObject form_pairs;
#else
typedef struct {
    PyObject **items;
    PyObject **local;
    Py_ssize_t count;
    Py_ssize_t capacity;
} form_pairs;
#endif

static control_attrs read_control_attrs(const th_node *node) {
    control_attrs found = {0};
    for (Py_ssize_t index = 0; index < node->attr_count; index++) {
        const th_node_attr *attr = &node->attrs[index];
        switch (attr->name_atom) {
        case TH_ATTR_NAME:
            found.name = attr;
            break;
        case TH_ATTR_TYPE:
            found.type = attr;
            break;
        case TH_ATTR_VALUE:
            found.value = attr;
            break;
        case TH_ATTR_CHECKED:
            found.checked = attr;
            break;
        case TH_ATTR_DISABLED:
            found.disabled = 1;
            break;
        default:
            break;
        }
    }
    return found;
}

/* Append a (name, value) pair, taking ownership of value and a new reference to the
   name str. Returns 0, or -1 with an exception set. */
static int emit_named_pair(form_pairs *pairs, PyObject *name_obj, PyObject *value) {
    if (value == NULL) { /* GCOVR_EXCL_BR_LINE: a value builder only fails on OOM */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *pair = PyTuple_New(2);
    if (pair == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(value); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyTuple_SET_ITEM(pair, 0, Py_NewRef(name_obj));
    PyTuple_SET_ITEM(pair, 1, value);
#ifdef FORM_WALKS_ANCESTOR_FIELDSETS
    int rc = PyList_Append(pairs, pair);
    Py_DECREF(pair);
    return rc; /* GCOVR_EXCL_BR_LINE: PyList_Append only fails on OOM */
#else
    if (pairs->count == pairs->capacity) {
        size_t capacity, bytes; /* GCOVR_EXCL_BR_START: address-space limit */
        if (!th_grow_cap((size_t)pairs->count + 1, (size_t)pairs->capacity, 16, sizeof(PyObject *), &capacity,
                         &bytes)) {
            Py_DECREF(pair);  /* GCOVR_EXCL_LINE */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_BR_STOP */
        PyObject **items = PyMem_Realloc(pairs->items == pairs->local ? NULL : pairs->items, bytes);
        if (items == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_DECREF(pair);  /* GCOVR_EXCL_LINE */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        if (pairs->items == pairs->local) {
            memcpy(items, pairs->local, (size_t)pairs->count * sizeof(PyObject *));
        }
        pairs->items = items;
        pairs->capacity = (Py_ssize_t)capacity;
    }
    pairs->items[pairs->count++] = pair;
    return 0;
#endif
}

/* Append a control's single (name, value) pair, taking ownership of value and stealing
   nothing from name. Returns 0, or -1 with an exception set. */
static int emit_pair(form_pairs *pairs, const th_node_attr *name, PyObject *value) {
    if (value == NULL) { /* GCOVR_EXCL_BR_LINE: a value builder only fails on OOM */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *name_obj = ucs4_to_str(name->value, name->value_len);
    if (name_obj == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(value);   /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int rc = emit_named_pair(pairs, name_obj, value);
    Py_DECREF(name_obj);
    return rc;
}

/* Charge the text an option without a value attribute submits against allowance. Returns 0, or -1 with ValueError
   once the text exceeds it. */
static int charge_option_text(th_node *option, Py_ssize_t *allowance) {
    const th_node_attr *value = find_node_attr(option, TH_ATTR_VALUE);
    if (value != NULL) {
        return 0;
    }
    for (th_node *child = option->first_child; child != NULL; child = preorder_next(child, option)) {
        if (th_node_is_text(child)) {
            if (child->text_len > *allowance) {
                PyErr_SetString(PyExc_ValueError, "form data exceeds text allowance");
                return -1;
            }
            *allowance -= child->text_len;
        }
    }
    return 0;
}

/* Append the submitted option(s) of a select as (name, value) pairs: every selected
   non-disabled option for a multiple select, else the resolved single selection. */
static int collect_select(th_tree *tree, th_node *select, const th_node_attr *name, form_pairs *pairs,
                          Py_ssize_t *allowance) {
    optgroup_memo memo;
    optgroup_memo_init(&memo);
    if (find_node_attr(select, TH_ATTR_MULTIPLE) != NULL) {
        /* One name str shared by every pair: a copy per selected option costs options x name length. */
        PyObject *name_obj = ucs4_to_str(name->value, name->value_len);
        if (name_obj == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;          /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int rc = 0;
        for (th_node *option = next_option(select, select, &memo); option != NULL;
             option = next_option(option, select, &memo)) {
            if (option_disabled(tree, option, &memo) || find_node_attr(option, TH_ATTR_SELECTED) == NULL) {
                continue;
            }
            if (charge_option_text(option, allowance) < 0) {
                rc = -1;
                break;
            }
            rc = emit_named_pair(pairs, name_obj, option_value_str(tree, option));
            if (rc < 0) { /* GCOVR_EXCL_BR_LINE: OOM only */
                break;    /* GCOVR_EXCL_LINE: alloc-failure */
            }
        }
        Py_DECREF(name_obj);
        return rc;
    }
    th_node *use = single_select_selection(tree, select);
    if (use == NULL || option_disabled(tree, use, &memo)) { /* a disabled resolved option is not submittable */
        return 0;
    }
    return charge_option_text(use, allowance) < 0 ? -1 : emit_pair(pairs, name, option_value_str(tree, use));
}

/* Append node's submission pair(s) to pairs when it is a successful control. */
static int collect_control(th_tree *tree, th_node *form, th_node *node, form_pairs *pairs, Py_ssize_t *allowance) {
    uint16_t atom = node->atom;
    /* Atoms span namespaces: an SVG or MathML element named like a control is not one. Unlike an HTML textarea those
       nest, so each in a chain would submit the text of every one below it. */
    if (node->ns != TH_NS_HTML || (atom != TH_TAG_INPUT && atom != TH_TAG_TEXTAREA && atom != TH_TAG_SELECT)) {
        return 0;
    }
    control_attrs attrs = read_control_attrs(node);
    const th_node_attr *name = attrs.name;
    if (name == NULL || name->value == NULL || name->value_len == 0 || attrs.disabled) {
        return 0;
    }
#ifdef FORM_WALKS_ANCESTOR_FIELDSETS
    if (fieldset_disables(node, form)) {
        return 0;
    }
#else
    (void)form;
#endif
    if (atom == TH_TAG_SELECT) {
        return collect_select(tree, node, name, pairs, allowance);
    }
    if (atom == TH_TAG_TEXTAREA) {
        return emit_pair(pairs, name, th_form_textarea_value(tree, node));
    }
    enum field_kind kind = input_kind(attrs.type);
    if (kind == FIELD_BUTTONLIKE || kind == FIELD_FILE) {
        return 0;
    }
    if (kind == FIELD_CHECKABLE) {
        return attrs.checked == NULL ? 0 : emit_pair(pairs, name, attr_value_or(attrs.value, "on"));
    }
    return emit_pair(pairs, name, th_form_input_value(node, attrs.type, attrs.value));
}

PyDoc_STRVAR(form_data_doc, "form_data()\n--\n\n"
                            "Collect this form's successful controls, following the WHATWG form-submission\n"
                            "entry-list rules. Controls without a non-empty name, disabled controls (their\n"
                            "own disabled or a disabling ancestor fieldset), buttons, and\n"
                            "file/submit/reset/image inputs are skipped; a checkbox or radio contributes\n"
                            "only when checked, a select one pair per selected non-disabled option (the\n"
                            "default first option only when its display size is 1). An input submits its\n"
                            "value after its type's value sanitization (newlines stripped, url/email\n"
                            "trimmed, an invalid number or date/time value emptied, datetime-local\n"
                            "normalized, range clamped to min/max/step); hidden and color inputs submit the\n"
                            "value attribute as written. A textarea submits its text with CRLF and CR\n"
                            "normalized to LF. Controls inside a datalist or a template's contents are\n"
                            "excluded. Controls are matched by containment in the form. An SVG or MathML element\n"
                            "named like a control or an option is not one.\n\n"
                            ":returns: the (name, value) pairs in document order.");

/* Whether no legend precedes this one among its siblings. Only the first legend of a disabled fieldset is walked
   into, so only it needs the fieldset's disabled attribute looked up before its later siblings are skipped; asking
   this first keeps that search to one per fieldset, not one per legend. Each legend looks back no further than the
   legend before it. */
static int legend_is_first(const th_node *legend) {
    for (const th_node *earlier = legend->prev_sibling; earlier != NULL; earlier = earlier->prev_sibling) {
        if (is_html_atom(earlier, TH_TAG_LEGEND)) {
            return 0;
        }
    }
    return 1;
}

static th_node *next_form_control(th_node *current, th_node *form) {
    if (is_html_atom(current, TH_TAG_FIELDSET) && find_node_attr(current, TH_ATTR_DISABLED) != NULL) {
        th_node *legend = fieldset_first_legend(current);
        if (legend != NULL) {
            return legend;
        }
    } else if (!is_html_atom(current, TH_TAG_TEMPLATE) && !is_html_atom(current, TH_TAG_DATALIST) &&
               current->first_child != NULL) {
        return current->first_child;
    }
    while (current != form) {
#if PY_VERSION_HEX < 0x030C0000 || defined(PYPY_VERSION) || defined(Py_GIL_DISABLED)
        if (current == NULL) {
            return NULL;
        }
#endif
        th_node *parent = current->parent;
        /* Pair allocation can run callbacks, so re-read fieldset state before skipping siblings. */
        if (current->next_sibling != NULL &&
            !(is_html_atom(current, TH_TAG_LEGEND) && is_html_atom(parent, TH_TAG_FIELDSET) &&
              legend_is_first(current) && find_node_attr(parent, TH_ATTR_DISABLED) != NULL)) {
            return current->next_sibling;
        }
        current = parent;
    }
    return NULL;
}

TH_NODE_API(static, PyObject *, element_form_data, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    th_node *node = ((NodeObject *)self)->node;
    if (node->atom != TH_TAG_FORM) {
        PyErr_SetString(PyExc_TypeError, "form_data can only be called on a form element");
        return NULL;
    }
    th_tree *tree = tree_of(self);
#ifdef FORM_WALKS_ANCESTOR_FIELDSETS
    form_pairs *pairs = PyList_New(0);
    if (pairs == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
#else
    /* Older runtimes must preserve allocation-triggered callbacks during collection. */
    PyObject *local[16];
    form_pairs buffer = {.items = local, .local = local, .count = 0, .capacity = 16};
    form_pairs *pairs = &buffer;
#endif
    int error = 0;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    /* Options do not nest in a conforming form, so each text node is charged at most once there; only options nested
       through other elements charge text again, and those may repeat it up to a fixed 1 MiB characters. The values
       then never hold more text than the form itself plus that allowance, whatever the source or later edits. */
    Py_ssize_t allowance = 1048576;
    for (th_node *child = node->first_child; child != NULL; child = preorder_next(child, node)) {
        if (th_node_is_text(child)) {
            allowance += child->text_len;
        }
    }
    th_node *control = next_form_control(node, node);
    while (control != NULL) {
        if (collect_control(tree, node, control, pairs, &allowance) < 0) {
            error = 1;
            break;
        }
        control = next_form_control(control, node);
    }
    Py_END_CRITICAL_SECTION();
#ifdef FORM_WALKS_ANCESTOR_FIELDSETS
    if (error) {
        Py_DECREF(pairs);
        return NULL;
    }
    return pairs;
#else
    PyObject *out = error ? NULL : PyList_New(pairs->count);
    if (out == NULL) {
        for (Py_ssize_t index = 0; index < pairs->count; index++) {
            Py_DECREF(pairs->items[index]);
        }
    } else {
        for (Py_ssize_t index = 0; index < pairs->count; index++) {
            PyList_SET_ITEM(out, index, pairs->items[index]);
        }
    }
    if (pairs->items != local) {
        PyMem_Free(pairs->items);
    }
    return out;
#endif
}

PyDoc_STRVAR(rows_doc, "rows()\n--\n\n"
                       "Return the table's cells as a list of rows, each a list[str], with rowspan and\n"
                       "colspan resolved by filling every spanned slot with a copy of the cell text.\n"
                       "Rows are padded to a rectangular width; a nested table's rows belong to that\n"
                       "table, not this one, and a row inside a cell is that cell's content. Cell text\n"
                       "is the cell's text content with surrounding whitespace stripped. Raises\n"
                       "TypeError on a non-table element, and ValueError when the spans and the padding\n"
                       "add more than 4,000,000 cells to the grid.");

TH_NODE_API(static, PyObject *, element_rows, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    th_node *node = ((NodeObject *)self)->node;
    if (node->atom != TH_TAG_TABLE) {
        PyErr_SetString(PyExc_TypeError, "rows can only be called on a table element");
        return NULL;
    }
    return turbohtml_element_table_rows(self, tree_of(self), node);
}

PyDoc_STRVAR(records_doc, "records()\n--\n\n"
                          "Return the table's data rows as a list of dicts, keyed by the first row (the\n"
                          "header, typically the thead row) over each later row, with rowspan and colspan\n"
                          "resolved as in rows(). A table with no rows or only a header yields an empty\n"
                          "list; a duplicated header keeps the rightmost column's value. Pass the result\n"
                          "to pandas.DataFrame for a frame. Raises TypeError on a non-table element, and\n"
                          "ValueError when the spans and the padding add more than 4,000,000 cells to the grid.");

TH_NODE_API(static, PyObject *, element_records, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    th_node *node = ((NodeObject *)self)->node;
    if (node->atom != TH_TAG_TABLE) {
        PyErr_SetString(PyExc_TypeError, "records can only be called on a table element");
        return NULL;
    }
    return turbohtml_element_table_records(self, tree_of(self), node);
}

PyDoc_STRVAR(attr_doc, "attr(name, /, default=None)\n--\n\n"
                       "Read one attribute as a single str. The raw value is returned, so a token-list\n"
                       "attribute like class reads back as \"a b c\" rather than a list, and a valueless\n"
                       "attribute reads back as the empty string.\n\n"
                       ":param name: the attribute name.\n"
                       ":param default: value returned when the attribute is absent.\n"
                       ":returns: the attribute value, or default when it is absent.");

TH_NODE_API(static, PyObject *, element_attr, (PyObject * self, PyObject *args, PyObject *kwds), (self, args, kwds),
            (PyObject * self, PyObject *args, PyObject *kwds), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    static char *kw[] = {"", "default", NULL};
    PyObject *name_obj;
    PyObject *fallback = Py_None;
    if (!PyArg_ParseTupleAndKeywords(args, kwds, "O|O:attr", kw, &name_obj, &fallback)) {
        return NULL;
    }
    Py_ssize_t name_len;
    char *name = attr_key_utf8(tree_of(self), name_obj, &name_len);
    if (name == NULL) {
        return NULL;
    }
    NodeObject *node = (NodeObject *)self;
    PyObject *value = NULL;
    int absent = 0;
    Py_BEGIN_CRITICAL_SECTION(node->handle);
    Py_ssize_t index = find_attr_index(tree_of(self), node->node, name, name_len);
    if (index < 0) {
        absent = 1;
    } else {
        const th_node_attr *attr = &node->node->attrs[index];
        value = attr->value == NULL ? PyUnicode_FromString("") : ucs4_to_str(attr->value, attr->value_len);
    }
    Py_END_CRITICAL_SECTION();
    PyMem_Free(name);
    if (absent) {
        return Py_NewRef(fallback);
    }
    return value;
}

static void drop_index(HandleObject *handle) {
    handle->mutation_version++;
    th_tree_note_edit(handle->tree);
    handle_drop_radios(handle);
    Py_CLEAR(handle->article_meta);
    /* only a whole-tree query builds the index, and most edits find none to free */
    if (handle->index_offsets != NULL) {
        PyMem_Free(handle->index_offsets);
        handle->index_offsets = NULL;
    }
    if (handle->index_nodes != NULL) {
        PyMem_Free(handle->index_nodes);
        handle->index_nodes = NULL;
    }
    handle->index_built = 0;
    handle->index_wanted = 0;
    if (handle->md_ordinals != NULL) {
        th_markdown_ordinals_free(handle->md_ordinals);
        handle->md_ordinals = NULL;
    }
}

/* Drop the cached element index so the next whole-tree query rebuilds it. Called
   under the handle's critical section from every structural mutator. */
void handle_drop_index(PyObject *handle_obj) {
    HandleObject *handle = (HandleObject *)handle_obj;
    handle_clear_css_cache(handle);
    th_tree_note_element_edit(handle->tree);
    drop_index(handle);
}

/* Past this many nodes an edit counts as touching ids: the next css_path() rebuilds the id map, and later edits find
   it stale and skip the walk, so moving a large subtree back and forth stays constant time per move. */
#define EDIT_ID_SCAN_NODES 256

static int edit_has_id(th_node *const *nodes, Py_ssize_t count) {
    Py_ssize_t budget = EDIT_ID_SCAN_NODES;
    for (Py_ssize_t index = 0; index < count; index++) {
        for (th_node *node = nodes[index]; node != NULL; node = preorder_next(node, nodes[index])) {
            TH_WORK_STEP();
            if (--budget < 0 || (node->type == TH_NODE_ELEMENT && find_node_attr(node, TH_ATTR_ID) != NULL)) {
                return 1;
            }
        }
    }
    return 0;
}

/* handle_drop_index for a mutator that only unlinks nodes, each with its subtree, or links them under parent (NULL
   when it links nothing): the compiled <style> sheets outlive an edit no <style> element is part of (see
   handle_clear_css_edit). Called before the edit, while each node still has the parent it leaves. */
void handle_drop_index_edit(PyObject *handle_obj, const th_node *parent, th_node *const *nodes, Py_ssize_t count) {
    HandleObject *handle = (HandleObject *)handle_obj;
    handle_clear_css_edit(handle, parent, nodes, count);
    if (handle->path_ids == NULL || handle->path_ids->id_version != th_tree_id_version(handle->tree) ||
        edit_has_id(nodes, count)) {
        th_tree_note_element_edit(handle->tree);
    }
    drop_index(handle);
}

PyDoc_STRVAR(element_doc, "An element node: a tag, a namespace, attributes, and child nodes.\n\n"
                          ":param tag: the tag name.\n"
                          ":param attrs: initial attributes; a list value sets a token-list attribute and\n"
                          "    None a valueless one.\n"
                          ":param children: initial child nodes, appended in order.\n"
                          ":raises TypeError: if tag or an attribute name is not a str, an attribute value\n"
                          "    is not a str, a list of str, or None, or a child is not a node.\n"
                          ":raises ValueError: if the tag or an attribute name carries a character HTML\n"
                          "    forbids there, or if children are given for a void element.");

static PyObject *element_new(PyTypeObject *type, PyObject *args, PyObject *kwds);

static int append_build_children(PyObject *element, PyObject *tag, PyObject *children);

static PyObject *element_append(PyObject *self, PyObject *child);

static PyObject *element_extend(PyObject *self, PyObject *iterable);

static PyObject *element_insert(PyObject *self, PyObject *args);

static PyObject *element_clear(PyObject *self, PyObject *ignored);

static PyObject *element_normalize(PyObject *self, PyObject *ignored);

static PyObject *element_wrap_children(PyObject *self, PyObject *wrapper_obj);

static PyObject *element_set_inner_html(PyObject *self, PyObject *html);

static PyObject *element_set_text_method(PyObject *self, PyObject *value);

static PyObject *element_insert_adjacent_html(PyObject *self, PyObject *args);

PyDoc_STRVAR(append_doc, "append(child, /)\n--\n\n"
                         "Add child as the last child of this element. A node already in a tree is\n"
                         "moved; a node from another tree is adopted by copy.\n\n"
                         ":param child: the node to append.\n"
                         ":raises TypeError: if child is not a node, or is a Document.\n"
                         ":raises ValueError: if child is an ancestor of this element (which would form a\n"
                         "    cycle).");

PyDoc_STRVAR(extend_doc, "extend(children, /)\n--\n\n"
                         "Append every node from the iterable in order, each one moved or adopted\n"
                         "like append().\n\n"
                         ":param children: the nodes to append.\n"
                         ":raises TypeError: if children is not iterable, or a member is not a node or is\n"
                         "    a Document.\n"
                         ":raises ValueError: if a member is an ancestor of this element (which would form\n"
                         "    a cycle).");

PyDoc_STRVAR(insert_doc, "insert(index, child, /)\n--\n\n"
                         "Insert child among this element's children, counted and clamped like\n"
                         "list.insert.\n\n"
                         ":param index: position among the existing children.\n"
                         ":param child: the node to insert.\n"
                         ":raises TypeError: if index is not an int, or child is not a node or is a\n"
                         "    Document.\n"
                         ":raises ValueError: if child is an ancestor of this element (which would form a\n"
                         "    cycle).");

PyDoc_STRVAR(clear_doc, "clear()\n--\n\n"
                        "Detach every child of this element, leaving it empty.");

PyDoc_STRVAR(normalize_doc, "normalize()\n--\n\n"
                            "Merge each run of adjacent Text descendants into one node and drop empty\n"
                            "Text nodes, throughout this element's subtree.");

PyDoc_STRVAR(wrap_children_doc, "wrap_children(wrapper, /)\n--\n\n"
                                "Move every child of this element into wrapper, make wrapper the sole child,\n"
                                "and return it. The bulk form of wrap() for a container's whole content; an\n"
                                "empty element gains an empty wrapper.\n\n"
                                ":param wrapper: the element to move the children into.\n"
                                ":returns: wrapper, now holding the moved children.\n"
                                ":raises TypeError: if wrapper is not an element.");

/* Whether the value run [start, end) equals the token. */
static int class_token_equals(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t end, const Py_UCS4 *token,
                              Py_ssize_t token_len) {
    if (end - start != token_len) {
        return 0;
    }
    for (Py_ssize_t offset = 0; offset < token_len; offset++) {
        if (value[start + offset] != token[offset]) {
            return 0;
        }
    }
    return 1;
}

/* Whether token appears among value's ASCII-whitespace-separated tokens. */
static int class_has_token(const Py_UCS4 *value, Py_ssize_t value_len, const Py_UCS4 *token, Py_ssize_t token_len) {
    Py_ssize_t cursor = 0;
    while (cursor < value_len) {
        while (cursor < value_len && is_space(value[cursor])) {
            cursor++;
        }
        Py_ssize_t start = cursor;
        while (cursor < value_len && !is_space(value[cursor])) {
            cursor++;
        }
        if (cursor > start && class_token_equals(value, start, cursor, token, token_len)) {
            return 1;
        }
    }
    return 0;
}

/* Decode a class-name argument to a UCS4 buffer the caller frees. Requires a str
   (TypeError otherwise). When require_token is set, also rejects an empty name or
   one carrying ASCII whitespace (ValueError) so the token round-trips through the
   space-separated class value; has_class skips that check, since such a string can
   never equal a stored token. NULL with an exception set on a rejection. */
static Py_UCS4 *class_token_arg(PyObject *arg, Py_ssize_t *out_len, int require_token) {
    if (!PyUnicode_Check(arg)) {
        PyErr_SetString(PyExc_TypeError, "class name must be a str");
        return NULL;
    }
    Py_ssize_t length = PyUnicode_GET_LENGTH(arg);
    if (require_token) {
        if (length == 0) {
            PyErr_SetString(PyExc_ValueError, "class name must not be empty");
            return NULL;
        }
        int kind = PyUnicode_KIND(arg);
        const void *data = PyUnicode_DATA(arg);
        for (Py_ssize_t index = 0; index < length; index++) {
            if (is_space(PyUnicode_READ(kind, data, index))) {
                PyErr_SetString(PyExc_ValueError, "class name must not contain whitespace");
                return NULL;
            }
        }
    }
    Py_UCS4 *points = PyUnicode_AsUCS4Copy(arg);
    if (points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    *out_len = length;
    return points;
}

PyDoc_STRVAR(has_class_doc, "has_class(name, /)\n--\n\n"
                            "Return whether name is one of this element's space-separated class tokens.");

TH_NODE_API(static, PyObject *, element_has_class, (PyObject * self, PyObject *arg), (self, arg),
            (PyObject * self, PyObject *arg), (NodeObject *)self,
            arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    Py_ssize_t token_len;
    Py_UCS4 *token = class_token_arg(arg, &token_len, 0);
    if (token == NULL) {
        return NULL;
    }
    NodeObject *node = (NodeObject *)self;
    int present = 0;
    Py_BEGIN_CRITICAL_SECTION(node->handle);
    const th_node_attr *attr = find_node_attr(node->node, TH_ATTR_CLASS);
    if (attr != NULL && attr->value != NULL) {
        present = class_has_token(attr->value, attr->value_len, token, token_len);
    }
    Py_END_CRITICAL_SECTION();
    PyMem_Free(token);
    return PyBool_FromLong(present);
}

/* The three mutating classList operations. */
enum class_op { CLASS_ADD, CLASS_REMOVE, CLASS_TOGGLE };

/* Apply op for token to self's class attribute, rewriting it as single-space-
   separated tokens (so redundant whitespace collapses, matching an attrs write).
   Returns a new reference to self, or NULL with an exception set. */
static PyObject *class_mutate(PyObject *self, PyObject *arg, enum class_op op) {
    Py_ssize_t token_len;
    Py_UCS4 *token = class_token_arg(arg, &token_len, 1);
    if (token == NULL) {
        return NULL;
    }
    NodeObject *node = (NodeObject *)self;
    th_tree *tree = tree_of(self);
    int failed = 0;
    Py_BEGIN_CRITICAL_SECTION(node->handle);
    const th_node_attr *attr = find_node_attr(node->node, TH_ATTR_CLASS);
    const Py_UCS4 *value = attr != NULL ? attr->value : NULL;
    Py_ssize_t value_len = value != NULL ? attr->value_len : 0;
    int present = value != NULL && class_has_token(value, value_len, token, token_len);
    int write = op == CLASS_TOGGLE || (op == CLASS_ADD && !present) || (op == CLASS_REMOVE && present);
    Py_UCS4 *rebuilt = write ? PyMem_Malloc((size_t)(value_len + token_len + 1) * sizeof(Py_UCS4)) : NULL;
    if (write && rebuilt == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        failed = 1;                 /* GCOVR_EXCL_LINE: allocation-failure path */
    } /* GCOVR_EXCL_LINE: fall-through brace of the unforceable alloc-failure arm */
    if (rebuilt != NULL) {
        Py_ssize_t out_len = 0;
        Py_ssize_t cursor = 0;
        while (cursor < value_len) {
            while (cursor < value_len && is_space(value[cursor])) {
                cursor++;
            }
            Py_ssize_t start = cursor;
            while (cursor < value_len && !is_space(value[cursor])) {
                cursor++;
            }
            if (cursor == start || (present && class_token_equals(value, start, cursor, token, token_len))) {
                continue;
            }
            if (out_len > 0) {
                rebuilt[out_len++] = ' ';
            }
            for (Py_ssize_t offset = start; offset < cursor; offset++) {
                rebuilt[out_len++] = value[offset];
            }
        }
        if (!present) {
            if (out_len > 0) {
                rebuilt[out_len++] = ' ';
            }
            for (Py_ssize_t offset = 0; offset < token_len; offset++) {
                rebuilt[out_len++] = token[offset];
            }
        }
        failed = th_node_attr_set(tree, node->node, "class", 5, rebuilt, out_len, 1);
        PyMem_Free(rebuilt);
    }
    Py_END_CRITICAL_SECTION();
    PyMem_Free(token);
    if (failed) {                /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return Py_NewRef(self);
}

PyDoc_STRVAR(add_class_doc, "add_class(name, /)\n--\n\n"
                            "Add name to this element's class tokens when absent and return the element.\n"
                            "Existing tokens keep their order; on a change the class value is rewritten\n"
                            "with single-space separators.\n\n"
                            ":raises TypeError: if name is not a str.\n"
                            ":raises ValueError: if name is empty or contains whitespace.");

TH_NODE_API(static, PyObject *, element_add_class, (PyObject * self, PyObject *arg), (self, arg),
            (PyObject * self, PyObject *arg), (NodeObject *)self,
            arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    return class_mutate(self, arg, CLASS_ADD);
}

PyDoc_STRVAR(remove_class_doc, "remove_class(name, /)\n--\n\n"
                               "Remove every occurrence of name from this element's class tokens and return\n"
                               "the element. Removing the last token leaves an empty class attribute.\n\n"
                               ":raises TypeError: if name is not a str.\n"
                               ":raises ValueError: if name is empty or contains whitespace.");

TH_NODE_API(static, PyObject *, element_remove_class, (PyObject * self, PyObject *arg), (self, arg),
            (PyObject * self, PyObject *arg), (NodeObject *)self,
            arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    return class_mutate(self, arg, CLASS_REMOVE);
}

PyDoc_STRVAR(toggle_class_doc, "toggle_class(name, /)\n--\n\n"
                               "Remove name from this element's class tokens when present, add it when\n"
                               "absent, and return the element.\n\n"
                               ":raises TypeError: if name is not a str.\n"
                               ":raises ValueError: if name is empty or contains whitespace.");

TH_NODE_API(static, PyObject *, element_toggle_class, (PyObject * self, PyObject *arg), (self, arg),
            (PyObject * self, PyObject *arg), (NodeObject *)self,
            arg != NULL && is_node(arg, state_of(self)) ? (NodeObject *)arg : NULL) {
    return class_mutate(self, arg, CLASS_TOGGLE);
}

PyDoc_STRVAR(set_inner_html_doc, "set_inner_html(html, /)\n--\n\n"
                                 "Replace this element's children with the nodes parsed from html, a fragment\n"
                                 "parsed in this element's own context (the DOM innerHTML= setter). In an\n"
                                 "HTML tree the string is run through the same HTML parser as parse(), so\n"
                                 "malformed markup is repaired the same way; in a parse_xml tree it is parsed\n"
                                 "as XML with the namespace declarations in scope, and must be well-formed.\n\n"
                                 ":raises TypeError: if html is not a str.\n"
                                 ":raises HTMLParseError: if this element is in a parse_xml tree and html is\n"
                                 "    not well-formed XML; the children are left unchanged.");

PyDoc_STRVAR(set_text_doc, "set_text(text, /)\n--\n\n"
                           "Replace this element's children with a single Text node holding text\n"
                           "verbatim (the DOM textContent= setter). text is never parsed, so any markup\n"
                           "in it is escaped on serialization. The Element.text= setter is equivalent.\n\n"
                           ":raises TypeError: if text is not a str.");

PyDoc_STRVAR(insert_adjacent_html_doc, "insert_adjacent_html(position, html, /)\n--\n\n"
                                       "Parse html as a fragment and insert it relative to this element at position,\n"
                                       "one of 'beforebegin', 'afterbegin', 'beforeend', or 'afterend' (the DOM\n"
                                       "insertAdjacentHTML, matched case-insensitively). 'beforebegin' and 'afterend'\n"
                                       "place the nodes among this element's siblings, so they require an element\n"
                                       "parent; 'afterbegin' and 'beforeend' add them as the first or last children.\n"
                                       "The fragment parses in the context of the element that will hold it.\n\n"
                                       ":raises TypeError: if position or html is not a str.\n"
                                       ":raises ValueError: if position is not one of the four keywords, or a\n"
                                       "    sibling-relative position is used on a node without an element parent.");

/* A growable code-point buffer for assembling a path string. failed records an
   allocation failure so the caller raises once, after the walk. */
typedef struct {
    Py_UCS4 *data;
    Py_ssize_t len;
    Py_ssize_t cap;
    int failed;
} path_buf;

/* Grow so at least extra more code points fit, doubling for amortized O(1). */
static void path_reserve(path_buf *buf, Py_ssize_t extra) {
    if (buf->len + extra <= buf->cap) {
        return;
    }
    size_t cap;
    size_t bytes;
    int grew = th_grow_cap((size_t)(buf->len + extra), (size_t)buf->cap, 64, sizeof(Py_UCS4), &cap, &bytes);
    if (!grew) {         /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
        buf->failed = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        return;          /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
    }
    Py_UCS4 *grown = PyMem_Realloc(buf->data, bytes);
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        buf->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    buf->data = grown;
    buf->cap = (Py_ssize_t)cap;
}

static void path_put_ucs4(path_buf *buf, const Py_UCS4 *text, Py_ssize_t len) {
    path_reserve(buf, len);
    if (buf->failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    memcpy(buf->data + buf->len, text, (size_t)len * sizeof(Py_UCS4));
    buf->len += len;
}

static void path_puts(path_buf *buf, const char *ascii) {
    Py_ssize_t len = (Py_ssize_t)strlen(ascii);
    path_reserve(buf, len);
    if (buf->failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        buf->data[buf->len + index] = (Py_UCS4)(unsigned char)ascii[index];
    }
    buf->len += len;
}

static void path_put_css_ident(path_buf *buf, const Py_UCS4 *text, Py_ssize_t len) {
    Py_ssize_t start = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 code = text[index];
        int digit = code >= '0' && code <= '9';
        int hex_escape = code <= 0x1F || code == 0x7F || (digit && (index == 0 || (index == 1 && text[0] == '-')));
        int slash_escape = !sel_is_ident(code) || (index == 0 && code == '-' && len == 1);
        if (!hex_escape && !slash_escape) {
            continue;
        }
        if (index > start) {
            path_put_ucs4(buf, text + start, index - start);
        }
        if (hex_escape) {
            char digits[8];
            int count = 1;
            digits[0] = "0123456789abcdef"[code & 15];
            code >>= 4;
            while (code != 0) {
                digits[count++] = "0123456789abcdef"[code & 15];
                code >>= 4;
            }
            path_reserve(buf, count + 2);
            if (!buf->failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                buf->data[buf->len++] = '\\';
                while (count > 0) {
                    buf->data[buf->len++] = (Py_UCS4)digits[--count];
                }
                buf->data[buf->len++] = ' ';
            }
        } else {
            path_reserve(buf, 2);
            if (!buf->failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                buf->data[buf->len++] = '\\';
                buf->data[buf->len++] = code;
            }
        }
        start = index + 1;
    }
    if (start < len) {
        path_put_ucs4(buf, text + start, len - start);
    }
}

static int path_css_ident_safe(const Py_UCS4 *text, Py_ssize_t len) {
    if (len == 1 && text[0] == '-') {
        return 0;
    }
    if (text[0] >= '0' && text[0] <= '9') {
        return 0;
    }
    if (len > 1 && text[0] == '-' && text[1] >= '0' && text[1] <= '9') {
        return 0;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (!sel_is_ident(text[index])) {
            return 0;
        }
    }
    return 1;
}

/* Write a positive integer in decimal. */
static void path_put_int(path_buf *buf, Py_ssize_t value) {
    char digits[20];
    int count = 0;
    do {
        digits[count++] = (char)('0' + (int)(value % 10));
        value /= 10;
    } while (value > 0);
    path_reserve(buf, count);
    if (buf->failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    while (count > 0) {
        buf->data[buf->len++] = (Py_UCS4)digits[--count];
    }
}

#define PATH_NAME_LIMIT 1024

static int path_id_safe(const Py_UCS4 *value, Py_ssize_t len, int *escaped) {
    if (len == 0) {
        return 0;
    }
    *escaped =
        (value[0] >= '0' && value[0] <= '9') || (value[0] == '-' && (len == 1 || (value[1] >= '0' && value[1] <= '9')));
    for (Py_ssize_t index = 0; index < len; index++) {
        /* CSS input preprocessing replaces these code points, so the selector would name a different ID. */
        if (value[index] == 0 || (value[index] >= 0xD800 && value[index] <= 0xDFFF)) {
            return 0;
        }
        *escaped |= !sel_is_ident(value[index]);
    }
    return 1;
}

/* The keyed hash (core/hash.h) of an id value, which an id table moves to once a walk on FNV-1a passes
   TH_FAST_PROBE_LIMIT, since the page picks its ids. Quirks mode folds case, and values the id selector treats as
   equal must hash equal, so there the folded code points go into a buffer that is hashed in one call; an id longer
   than the buffer is hashed a buffer at a time, each chained behind the hash of the one before. */
static TH_NOINLINE uint64_t path_id_keyed(const Py_UCS4 *value, Py_ssize_t len, int ci) {
    if (!ci) {
        return th_name_hash(value, len * (Py_ssize_t)sizeof(Py_UCS4));
    }
    enum { PATH_ID_BUFFER = 64 };
    uint32_t block[PATH_ID_BUFFER + 1];
    uint32_t chained = 0;
    for (Py_ssize_t start = 0; start < len; start += PATH_ID_BUFFER) {
        Py_ssize_t count = len - start < PATH_ID_BUFFER ? len - start : PATH_ID_BUFFER;
        block[0] = chained;
        for (Py_ssize_t index = 0; index < count; index++) {
            block[index + 1] = (uint32_t)sel_fold(value[start + index], ci);
        }
        chained = th_name_hash(block, (count + 1) * (Py_ssize_t)sizeof(uint32_t));
    }
    return chained;
}

/* FNV-1a over an id value, folding case in quirks mode so values that the id selector treats as equal hash equal: the
   hash the id tables start on (core/hash.h). path_id_keyed once keyed. */
static uint64_t path_id_hash(const Py_UCS4 *value, Py_ssize_t len, int ci, int keyed) {
    if (keyed) {
        return path_id_keyed(value, len, ci);
    }
    uint64_t hash = 14695981039346656037u;
    for (Py_ssize_t index = 0; index < len; index++) {
        hash ^= (uint64_t)sel_fold(value[index], ci);
        hash *= 1099511628211u;
    }
    return hash;
}

/* Count every id in the document into the map. 1 when a walk on FNV-1a went past TH_FAST_PROBE_LIMIT, which stops the
   fill, so the fill costs at most the limit per id before path_id_map_build starts it over keyed. */
static int path_id_map_fill(path_id_map *map, th_node *document) {
    for (th_node *node = document->first_child; node != NULL; node = preorder_next(node, document)) {
        const th_node_attr *id = node->type == TH_NODE_ELEMENT ? find_node_attr(node, TH_ATTR_ID) : NULL;
        if (id == NULL || id->value == NULL) {
            continue;
        }
        const size_t home = (size_t)path_id_hash(id->value, id->value_len, map->ci, map->keyed) & map->mask;
        size_t slot = home;
        TH_WORK_STEP();
        while (map->slots[slot].value != NULL &&
               !sel_eq(map->slots[slot].value, map->slots[slot].len, id->value, id->value_len, map->ci)) {
            TH_WORK_STEP();
            slot = (slot + 1) & map->mask;
        }
        if (!map->keyed && ((slot - home) & map->mask) > TH_FAST_PROBE_LIMIT) {
            return 1;
        }
        if (map->slots[slot].value == NULL) {
            map->slots[slot].value = id->value;
            map->slots[slot].len = id->value_len;
            map->slots[slot].count = 1;
        } else {
            map->slots[slot].count++;
        }
    }
    return 0;
}

/* Build the document's id-occurrence map: every element's id value mapped to how
   many elements carry it, so the anchor test is an O(id-length) probe instead of a
   whole-document scan. ci folds id case the way the quirks-mode id selector does.
   Returns the map (the caller caches it) or NULL on allocation failure. */
static path_id_map *path_id_map_build(th_tree *tree, th_node *document) {
    Py_ssize_t id_count = 0;
    for (th_node *node = document->first_child; node != NULL; node = preorder_next(node, document)) {
        const th_node_attr *id = node->type == TH_NODE_ELEMENT ? find_node_attr(node, TH_ATTR_ID) : NULL;
        if (id != NULL && id->value != NULL) {
            id_count++;
        }
    }
    size_t capacity = 8;
    while (capacity < (size_t)id_count * 2) {
        capacity *= 2;
    }
    path_id_map *map = PyMem_Malloc(sizeof(path_id_map));
    if (map == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    map->slots = PyMem_Calloc(capacity, sizeof(path_id_slot));
    if (map->slots == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(map);      /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    map->mask = capacity - 1;
    map->id_version = th_tree_id_version(tree);
    map->ci = th_tree_quirks(tree);
    map->keyed = 0;
    if (path_id_map_fill(map, document)) {
        memset(map->slots, 0, capacity * sizeof(path_id_slot));
        map->keyed = 1;
        path_id_map_fill(map, document);
    }
    return map;
}

/* Whether value names exactly one element, so #value selects it alone. Only an element inside the document probes,
   and the map counts every id there, so the candidate's own id is present and the probe ends on its slot, no further
   from its home than the fill walked to seat it. */
static int path_id_unique(const path_id_map *map, const Py_UCS4 *value, Py_ssize_t len) {
    size_t slot = (size_t)path_id_hash(value, len, map->ci, map->keyed) & map->mask;
    TH_WORK_STEP();
    while (!sel_eq(map->slots[slot].value, map->slots[slot].len, value, len, map->ci)) {
        TH_WORK_STEP();
        slot = (slot + 1) & map->mask;
    }
    return map->slots[slot].count == 1;
}

/* The per-tree position cache of css_path and xpath_path: every element of a resolved child list mapped to its 1-based
   position among the siblings of its type, shifted up one bit, the low bit set when the type occurs there more than
   once, so the step needs the position. */
typedef struct {
    th_node_map map;
    uint64_t seed; /* salts the type hash so chosen tag names cannot flood one bucket */
} path_position_map;

/* One element type of the child list being resolved. */
typedef struct {
    const th_node *first; /* the first child of the type; NULL marks a free slot */
    Py_ssize_t count;     /* children of the type so far */
} path_type_slot;

void path_positions_free(void *positions) {
    path_position_map *const cache = positions;
    if (cache != NULL) {
        PyMem_Free(cache->map.entries);
        PyMem_Free(cache);
    }
}

/* The slot of node's type, or the free slot it would take, hashed over what sel_same_type compares. */
static path_type_slot *path_type_find(path_type_slot *slots, size_t capacity, uint64_t seed, const th_node *node) {
    uint64_t hash = seed ^ ((uint64_t)node->ns << 32) ^ node->atom;
    if (node->atom == TH_TAG_UNKNOWN) {
        hash ^= (uint64_t)th_name_hash(node->text, node->text_len * (Py_ssize_t)sizeof(Py_UCS4)) << 32;
    }
    size_t slot = th_hash_slot(th_fibonacci_hash((uint32_t)(hash >> 32)), capacity);
    while (slots[slot].first != NULL && !sel_same_type(slots[slot].first, node)) {
        slot = (slot + 1) & (capacity - 1);
    }
    return &slots[slot];
}

static int path_position_store(th_node_map *map, const th_node *node, Py_ssize_t position) {
    if (th_node_map_find(map, node) == 0) {
        return th_node_map_insert(map, node, position);
    }
    map->entries[th_node_map_slot(map, node)].value = position;
    return 0;
}

/* Resolve every element child of parent in one pass. Resolving one element at a time walks back to the previous
   sibling of its type and forward to the next, the whole list for the only element of a type, so a path per element
   is quadratic in a list that holds such an element, and any order but document order recounts ordinary lists. */
static int path_positions_fill(path_position_map *cache, const th_node *parent) {
    size_t elements = 0;
    for (const th_node *child = parent->first_child; child != NULL; child = child->next_sibling) {
        elements += child->type == TH_NODE_ELEMENT;
    }
    size_t capacity;
    size_t bytes;
    /* GCOVR_EXCL_BR_START: allocation-size overflow */
    if (!th_grow_cap(elements * 2, 0, 16, sizeof(path_type_slot), &capacity, &bytes)) {
        return -1; /* GCOVR_EXCL_LINE: allocation-size overflow */
    }
    /* GCOVR_EXCL_BR_STOP */
    path_type_slot local[16] = {{0}}; /* most lists are short */
    path_type_slot *slots = capacity <= 16 ? local : PyMem_Calloc(1, bytes);
    /* GCOVR_EXCL_START: allocation failure */
    if (slots == NULL || th_node_map_reserve(&cache->map, cache->map.count + elements) < 0) {
        if (slots != local) {
            PyMem_Free(slots);
        }
        return -1;
    }
    /* GCOVR_EXCL_STOP */
    /* a run of one type, the usual list, reuses the slot of the element before */
    path_type_slot *slot = NULL;
    for (const th_node *child = parent->first_child; child != NULL; child = child->next_sibling) {
        TH_WORK_STEP();
        if (child->type != TH_NODE_ELEMENT) {
            continue;
        }
        if (slot == NULL || !sel_same_type(slot->first, child)) {
            slot = path_type_find(slots, capacity, cache->seed, child);
        }
        if (slot->first == NULL) {
            slot->first = child;
        } else if (slot->count == 1) {
            cache->map.entries[th_node_map_slot(&cache->map, slot->first)].value |= 1;
        }
        slot->count++;
        (void)path_position_store(&cache->map, child, (slot->count << 1) | (slot->count > 1));
    }
    if (slots != local) {
        PyMem_Free(slots);
    }
    return 0;
}

/* The 1-based position of node among the siblings of its type, setting *needs_index when there is more than one of
   them. alone is set for the first path, which counts its own steps by walking the siblings, so one
   path on a fresh tree does not pay to resolve every list it passes through; any later step resolves its list. */
static int path_step_index(HandleObject *handle, th_node *node, int alone, int *needs_index) {
    if (node->parent == NULL) {
        *needs_index = 0;
        return 1;
    }
    path_position_map *cache = handle->path_positions;
    if (cache == NULL) {
        /* Python's randomized bytes hash is the salt, as it is for the XML parser's duplicate-attribute table. */
        PyObject *salt = PyBytes_FromStringAndSize("turbohtml:path-type", 19);
        if (salt == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;      /* GCOVR_EXCL_LINE: allocation failure */
        }
        cache = PyMem_Calloc(1, sizeof(*cache));
        if (cache == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_DECREF(salt); /* GCOVR_EXCL_LINE: allocation failure */
            return -1;       /* GCOVR_EXCL_LINE: allocation failure */
        }
        cache->seed = (uint64_t)PyObject_Hash(salt);
        Py_DECREF(salt);
        handle->path_positions = cache;
    }
    Py_ssize_t value = node->parent->path_types_valid ? th_node_map_find(&cache->map, node) : 0;
    if (value == 0 && alone) {
        Py_ssize_t position = 1;
        for (const th_node *sibling = node->prev_sibling; sibling != NULL; sibling = sibling->prev_sibling) {
            TH_WORK_STEP();
            position += sibling->type == TH_NODE_ELEMENT && sel_same_type(node, sibling);
        }
        value = (position << 1) | (position > 1 || !sel_no_sibling(node, 1, 1));
        if (th_node_map_insert(&cache->map, node, value) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                          /* GCOVR_EXCL_LINE: allocation failure */
        }
    } else if (value == 0) {
        if (path_positions_fill(cache, node->parent) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                      /* GCOVR_EXCL_LINE: allocation failure */
        }
        value = th_node_map_find(&cache->map, node);
    }
    node->parent->path_types_valid = 1;
    *needs_index = (int)(value & 1);
    return (int)(value >> 1);
}

/* The 1-based position of node among all its element siblings, the index of the "*[n]" step xpath_path writes for a
   tag name XPath cannot spell. Cached like path_step_index, and a miss places every element of the child list in one
   pass, so taking the path of every child stays linear in any order. Returns -1 on allocation failure. */
static Py_ssize_t path_child_index(HandleObject *handle, th_node *node) {
    if (node->parent == NULL) {
        return 1;
    }
    th_node_map *map = handle->path_child_positions;
    if (map == NULL) {
        map = PyMem_Calloc(1, sizeof(*map));
        if (map == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;     /* GCOVR_EXCL_LINE: allocation failure */
        }
        handle->path_child_positions = map;
    }
    Py_ssize_t value = node->parent->path_children_valid ? th_node_map_find(map, node) : 0;
    if (value == 0) {
        const th_node *first = node->parent->first_child;
        Py_ssize_t position = 0;
        for (const th_node *sibling = first; sibling != NULL; sibling = sibling->next_sibling) {
            if (sibling->type != TH_NODE_ELEMENT) {
                continue;
            }
            position++;
            if (path_position_store(map, sibling, position) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;                                         /* GCOVR_EXCL_LINE: allocation failure */
            }
            value = sibling == node ? position : value;
        }
        node->parent->path_children_valid = 1;
    }
    return value;
}

/* Snapshot the element ancestor chain, node first up to the topmost element
   (its parent is the document or a non-element). Returns the count, fills *out
   with a PyMem array the caller frees, or -1 on allocation failure. */
static Py_ssize_t path_collect_chain(th_node *node, th_node ***out) {
    Py_ssize_t depth = 0;
    for (th_node *cursor = node; cursor != NULL && cursor->type == TH_NODE_ELEMENT; cursor = cursor->parent) {
        depth++;
    }
    th_node **chain = PyMem_Malloc((size_t)depth * sizeof(th_node *));
    if (chain == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t count = 0;
    for (th_node *cursor = node; cursor != NULL && cursor->type == TH_NODE_ELEMENT; cursor = cursor->parent) {
        chain[count++] = cursor;
    }
    *out = chain;
    return count;
}

PyDoc_STRVAR(css_path_doc, "css_path()\n--\n\n"
                           "Return a CSS selector that uniquely locates this element from the document\n"
                           "root, the way browser devtools \"copy selector\" does. The path is anchored at\n"
                           "the nearest ancestor (or the element itself) carrying a document-unique id\n"
                           "(\"#main > ...\"), otherwise it descends from the root with positional\n"
                           ":nth-of-type() steps (\"html > body > div > p:nth-of-type(3)\"). Feeding the\n"
                           "result back to select() on the document returns exactly this element.\n"
                           "An element outside the document gets the positional path from its topmost\n"
                           "ancestor, with no id anchor. The id and custom tag names of one path share\n"
                           "1024 characters: an id past them does not anchor, and a custom name past\n"
                           "them becomes a ``*:nth-child()`` step.");

TH_NODE_API(static, PyObject *, element_css_path, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    PyObject *handle = ((NodeObject *)self)->handle;
    th_node *node = ((NodeObject *)self)->node;
    path_buf buf = {0};
    th_node **chain = NULL;
    int error = 0;
    Py_BEGIN_CRITICAL_SECTION(handle);
    HandleObject *handle_obj = (HandleObject *)handle;
    th_tree *tree = handle_obj->tree;
    th_node *document = th_tree_document(tree);
    Py_ssize_t count = path_collect_chain(node, &chain);
    if (handle_obj->path_ids != NULL && handle_obj->path_ids->id_version != th_tree_id_version(tree)) {
        path_id_map_free(handle_obj->path_ids);
        handle_obj->path_ids = NULL;
    }
    th_node *root = node;
    while (root->parent != NULL) {
        root = root->parent;
    }
    /* select() on the document would match an attached element that carries the same id, so an element outside the
       document gets no id anchor */
    int attached = root == document;
    if (attached && handle_obj->path_ids == NULL) {
        handle_obj->path_ids = path_id_map_build(tree, document);
    }
    if (count < 0 || (attached && handle_obj->path_ids == NULL)) { /* GCOVR_EXCL_BR_LINE: alloc failure */
        error = 1;                                                 /* GCOVR_EXCL_LINE: alloc-failure */
    } else { /* GCOVR_EXCL_LINE: brace of the alloc-failure branch */
        const path_id_map *id_map = attached ? handle_obj->path_ids : NULL;
        const int alone = handle_obj->path_positions == NULL;
        Py_ssize_t top = count - 1;
        int anchored = 0;
        /* select() searches the document's descendants only, so a detached fragment root never anchors itself */
        Py_ssize_t remaining = PATH_NAME_LIMIT;
        const Py_ssize_t anchors = chain[count - 1] == document ? count - 1 : count;
        for (Py_ssize_t index = 0; index < anchors; index++) {
            const th_node_attr *id = find_node_attr(chain[index], TH_ATTR_ID);
            int escaped;
            if (id != NULL && id->value != NULL && id->value_len <= remaining &&
                path_id_safe(id->value, id->value_len, &escaped) && id_map != NULL &&
                path_id_unique(id_map, id->value, id->value_len)) {
                top = index;
                remaining -= id->value_len;
                anchored = escaped ? 2 : 1;
                break;
            }
        }
        for (Py_ssize_t index = top; index >= 0; index--) {
            th_node *element = chain[index];
            if (index != top) {
                path_puts(&buf, " > ");
            }
            if (anchored && index == top) {
                const th_node_attr *id = find_node_attr(element, TH_ATTR_ID);
                path_puts(&buf, "#");
                if (anchored == 2) {
                    path_put_css_ident(&buf, id->value, id->value_len);
                } else {
                    path_put_ucs4(&buf, id->value, id->value_len);
                }
            } else if (element->atom == TH_TAG_UNKNOWN && element->text_len > remaining) {
                const Py_ssize_t position = path_child_index(handle_obj, element);
                if (position < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    error = 1;      /* GCOVR_EXCL_LINE */
                    break;          /* GCOVR_EXCL_LINE */
                }
                path_puts(&buf, index == top ? ":root" : "*");
                path_puts(&buf, ":nth-child(");
                path_put_int(&buf, position);
                path_puts(&buf, ")");
            } else {
                if (element->atom == TH_TAG_UNKNOWN) {
                    remaining -= element->text_len;
                }
                if (element->atom == TH_TAG_UNKNOWN && element->css_name_safety != 1) {
                    if (element->css_name_safety == 0) {
                        element->css_name_safety = path_css_ident_safe(element->text, element->text_len) ? 1 : 2;
                    }
                    if (element->css_name_safety == 2) {
                        path_put_css_ident(&buf, element->text, element->text_len);
                    } else {
                        path_put_ucs4(&buf, element->text, element->text_len);
                    }
                } else {
                    path_put_ucs4(&buf, element->text, element->text_len);
                }
                int needs_index;
                int sibling_index = path_step_index(handle_obj, element, alone, &needs_index);
                if (sibling_index < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    error = 1;           /* GCOVR_EXCL_LINE: allocation failure */
                    break;               /* GCOVR_EXCL_LINE: allocation failure */
                }
                if (needs_index) {
                    path_puts(&buf, ":nth-of-type(");
                    path_put_int(&buf, sibling_index);
                    path_puts(&buf, ")");
                }
            }
        }
    }
    Py_END_CRITICAL_SECTION();
    PyMem_Free(chain);
    if (error || buf.failed) {   /* GCOVR_EXCL_BR_LINE: set only on an allocation failure */
        PyMem_Free(buf.data);    /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *result = ucs4_to_str(buf.data, buf.len);
    PyMem_Free(buf.data);
    return result;
}

PyDoc_STRVAR(xpath_path_doc, "xpath_path()\n--\n\n"
                             "Return the positional XPath that locates this element from the document\n"
                             "root, like lxml's getroottree().getpath(). Each step is the tag name with a\n"
                             "1-based [n] index among same-name siblings when more than one exists\n"
                             "(\"/html/body/div[2]/p[3]\"). A tag name XPath cannot write as a name test,\n"
                             "one with a namespace prefix or a character of XPath syntax, becomes ``*[n]``,\n"
                             "the position among all element siblings. Feeding the result back to xpath()\n"
                             "on the document returns exactly this element.");

TH_NODE_API(static, PyObject *, element_xpath_path, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    th_node *node = ((NodeObject *)self)->node;
    path_buf buf = {0};
    th_node **chain = NULL;
    int error = 0;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    Py_ssize_t count = path_collect_chain(node, &chain);
    if (count < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        error = 1;   /* GCOVR_EXCL_LINE: allocation-failure path */
    } else {         /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
        HandleObject *handle = (HandleObject *)((NodeObject *)self)->handle;
        const int alone = handle->path_positions == NULL;
        Py_ssize_t remaining = PATH_NAME_LIMIT;
        for (Py_ssize_t index = count - 1; index >= 0; index--) {
            th_node *element = chain[index];
            path_puts(&buf, "/");
            /* the tokenizer lets XPath syntax into a tag name ("|", "[", "(", ":", "*", "=", quotes) and XPath cannot
               escape it, so only a name the lexer reads back verbatim is written, which every builtin name is; any
               other takes a positional "*[n]" step, the form lxml's getpath uses for a name it cannot write */
            int needs_index = 1;
            Py_ssize_t sibling_index;
            if (element->atom != TH_TAG_UNKNOWN ||
                (element->text_len <= remaining && xp_is_plain_name(element->text, element->text_len))) {
                if (element->atom == TH_TAG_UNKNOWN) {
                    remaining -= element->text_len;
                }
                path_put_ucs4(&buf, element->text, element->text_len);
                sibling_index = path_step_index(handle, element, alone, &needs_index);
            } else {
                path_puts(&buf, "*");
                sibling_index = path_child_index(handle, element);
            }
            if (sibling_index < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                error = 1;           /* GCOVR_EXCL_LINE: allocation failure */
                break;               /* GCOVR_EXCL_LINE: allocation failure */
            }
            if (needs_index) {
                path_puts(&buf, "[");
                path_put_int(&buf, sibling_index);
                path_puts(&buf, "]");
            }
        }
    }
    Py_END_CRITICAL_SECTION();
    PyMem_Free(chain);
    if (error || buf.failed) {   /* GCOVR_EXCL_BR_LINE: set only on an allocation failure */
        PyMem_Free(buf.data);    /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *result = ucs4_to_str(buf.data, buf.len);
    PyMem_Free(buf.data);
    return result;
}

PyDoc_STRVAR(attach_shadow_doc, "attach_shadow(mode='open')\n--\n\n"
                                "Attach a shadow root to this element and return it, the DOM attachShadow.\n\n"
                                "The shadow root is a document-fragment-like container held off the light\n"
                                "tree, so it never appears among this element's children or in its\n"
                                "serialization; build its content with ShadowRoot.set_inner_html or append.\n\n"
                                ":param mode: 'open' (Element.shadow_root exposes the root) or 'closed' (it\n"
                                "    reads None, so only this returned reference reaches the shadow tree).\n"
                                ":returns: the new ShadowRoot.\n"
                                ":raises ValueError: if mode is not 'open' or 'closed', or the element already\n"
                                "    has a shadow root.");

PyDoc_STRVAR(assigned_nodes_doc, "assigned_nodes(*, flatten=False)\n--\n\n"
                                 "The nodes assigned to this <slot>, in tree order (the DOM assignedNodes).\n\n"
                                 "A slot is assigned the host's direct child nodes whose slot name matches its\n"
                                 "own name attribute (the default slot has the empty name). With flatten, empty\n"
                                 "slots fall back to their own children and nested shadow slots are expanded.\n\n"
                                 ":param flatten: return the flattened assignment instead of the direct one.\n"
                                 ":returns: the assigned nodes as a list.\n"
                                 ":raises TypeError: if the element is not a <slot>.");

PyDoc_STRVAR(assigned_elements_doc, "assigned_elements(*, flatten=False)\n--\n\n"
                                    "The elements assigned to this <slot> (assigned_nodes without the Text\n"
                                    "nodes), the DOM assignedElements.\n\n"
                                    ":param flatten: return the flattened assignment instead of the direct one.\n"
                                    ":returns: the assigned elements as a list.\n"
                                    ":raises TypeError: if the element is not a <slot>.");

static PyMethodDef element_methods[] = {
    {"append", element_append, METH_O, append_doc},
    {"extend", element_extend, METH_O, extend_doc},
    {"insert", element_insert, METH_VARARGS, insert_doc},
    {"clear", element_clear, METH_NOARGS, clear_doc},
    {"normalize", element_normalize, METH_NOARGS, normalize_doc},
    {"wrap_children", element_wrap_children, METH_O, wrap_children_doc},
    {"set_inner_html", element_set_inner_html, METH_O, set_inner_html_doc},
    {"set_text", element_set_text_method, METH_O, set_text_doc},
    {"insert_adjacent_html", element_insert_adjacent_html, METH_VARARGS, insert_adjacent_html_doc},
    {"form_data", element_form_data, METH_NOARGS, form_data_doc},
    {"rows", element_rows, METH_NOARGS, rows_doc},
    {"records", element_records, METH_NOARGS, records_doc},
    {"css_path", element_css_path, METH_NOARGS, css_path_doc},
    {"xpath_path", element_xpath_path, METH_NOARGS, xpath_path_doc},
    {"attr", (PyCFunction)(void (*)(void))element_attr, METH_VARARGS | METH_KEYWORDS, attr_doc},
    {"has_class", element_has_class, METH_O, has_class_doc},
    {"add_class", element_add_class, METH_O, add_class_doc},
    {"remove_class", element_remove_class, METH_O, remove_class_doc},
    {"toggle_class", element_toggle_class, METH_O, toggle_class_doc},
    {"attach_shadow", (PyCFunction)(void (*)(void))element_attach_shadow, METH_VARARGS | METH_KEYWORDS,
     attach_shadow_doc},
    {"assigned_nodes", (PyCFunction)(void (*)(void))element_assigned_nodes, METH_VARARGS | METH_KEYWORDS,
     assigned_nodes_doc},
    {"assigned_elements", (PyCFunction)(void (*)(void))element_assigned_elements, METH_VARARGS | METH_KEYWORDS,
     assigned_elements_doc},
    {NULL, NULL, 0, NULL},
};

static PyType_Slot element_slots[] = {
    {Py_tp_doc, (void *)element_doc},
    {Py_tp_getset, element_getset},
    {Py_tp_methods, element_methods},
    {Py_tp_new, element_new},
    {0, NULL},
};

PyType_Spec element_spec = {
    .name = "turbohtml._html.Element",
    .basicsize = sizeof(NodeObject),
    .flags = Py_TPFLAGS_DEFAULT,
    .slots = element_slots,
};

/* Whether a character makes a tag or attribute name invalid, so DOM createElement /
   setAttribute would raise InvalidCharacterError. A tag name must not carry
   whitespace, a control, "/", ">", "<", "=" or a quote, none of which round-trip
   through the tokenizer. An attribute name follows the DOM Standard's "valid
   attribute local name": no ASCII whitespace, U+0000, "/", "=" or ">". A quote, "<"
   or a control is allowed there, since the tokenizer produces such names from
   markup and serializes them back unchanged. */
static int name_rejects(Py_UCS4 character, int is_attr) {
    /* Every rejected character is below '@', so one bit per code point under 64 decides it: TAB, LF, FF, CR, space,
       NUL, '/', '=' and '>' for an attribute; NUL to space, '/', '>', '<', '=', '"' and '\'' for a tag. */
    uint64_t rejected = is_attr ? UINT64_C(0x6000800100003601) : UINT64_C(0x70008085ffffffff);
    return character < 64 && (rejected >> character) & 1;
}

int th_validate_markup_name(PyObject *name, int is_attr) {
    return th_validate_owned_name(name, is_attr, NULL);
}

int th_validate_owned_name(PyObject *name, int is_attr, const char *owner) {
    const char *space = owner == NULL ? "" : " ";
    owner = owner == NULL ? "" : owner;
    Py_ssize_t len = PyUnicode_GET_LENGTH(name);
    if (len == 0) {
        PyErr_Format(PyExc_ValueError, "%s%s%s", owner, space,
                     is_attr ? "attribute name must not be empty" : "tag must not be empty");
        return -1;
    }
    int kind = PyUnicode_KIND(name);
    const void *data = PyUnicode_DATA(name);
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 character =
            kind == PyUnicode_1BYTE_KIND ? ((const Py_UCS1 *)data)[index] : PyUnicode_READ(kind, data, index);
        if (name_rejects(character, is_attr)) {
            PyObject *ch = PyUnicode_FromOrdinal((int)character);
            if (ch != NULL) { /* GCOVR_EXCL_BR_LINE: a forbidden character is ASCII and always builds */
                PyErr_Format(PyExc_ValueError, "%s%s%s name %R contains an invalid character: %R (%s)", owner, space,
                             is_attr ? "attribute" : "tag", name, ch,
                             is_attr ? "an attribute name cannot hold ASCII whitespace, NUL, '/', '=' or '>'"
                                     : "a tag name cannot hold a space, a C0 control, '/', '<', '>', '=' or a quote");
                Py_DECREF(ch);
            }
            return -1;
        }
    }
    return 0;
}

/* On-stack room for the code points of a short attribute value. */
#define ELEMENT_ATTR_VALUE_STACK_POINTS 64

/* Resolve one attribute value to code points: None is valueless (points stays
   NULL, has_value 0); a str is itself; a list of str joins on a space. A value that fits `scratch` (when not NULL)
   is copied there; a longer one into a buffer the caller frees when it is not `scratch`. */
static int element_attr_value(PyObject *value, Py_UCS4 *scratch, Py_UCS4 **points, Py_ssize_t *len, int *has_value) {
    *points = NULL;
    *len = 0;
    *has_value = 0;
    if (value == Py_None) {
        return 0;
    }
    PyObject *as_str;
    if (PyUnicode_Check(value)) {
        as_str = Py_NewRef(value);
    } else if (PyList_Check(value)) {
        PyObject *space = PyUnicode_FromOrdinal(' ');
        if (space == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        as_str = PyUnicode_Join(space, value); /* a non-str member raises TypeError */
        Py_DECREF(space);
        if (as_str == NULL) {
            return -1;
        }
    } else {
        PyErr_SetString(PyExc_TypeError, "attribute value must be a str, a list of str, or None");
        return -1;
    }
    *len = PyUnicode_GET_LENGTH(as_str);
    *points = scratch != NULL && *len < ELEMENT_ATTR_VALUE_STACK_POINTS
                  ? PyUnicode_AsUCS4(as_str, scratch, ELEMENT_ATTR_VALUE_STACK_POINTS, 0)
                  : PyUnicode_AsUCS4Copy(as_str);
    Py_DECREF(as_str);
    if (*points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    *has_value = 1;
    return 0;
}

/* Whether one of the first filled attributes of node is named name. */
static int has_attr_named(th_tree *tree, const th_node *node, Py_ssize_t filled, const char *name,
                          Py_ssize_t name_len) {
    for (Py_ssize_t index = 0; index < filled; index++) {
        TH_WORK_STEP();
        Py_ssize_t existing_len;
        const char *existing = th_attr_name(tree, node->attrs[index].name_atom, &existing_len);
        if (existing_len == name_len && memcmp(existing, name, (size_t)name_len) == 0) {
            return 1;
        }
    }
    return 0;
}

/* The ASCII-lowercased UTF-8 spelling of one attribute key, in a buffer the caller frees. -1 with an exception set when
   the key is not a valid attribute name. */
static int folded_attr_key_name(PyObject *name, char **stored, Py_ssize_t *stored_len) {
    if (!PyUnicode_Check(name)) {
        PyErr_SetString(PyExc_TypeError, "attribute name must be a str");
        return -1;
    }
    if (th_validate_markup_name(name, 1) < 0) {
        return -1;
    }
    Py_ssize_t name_len;
    const char *name_utf8 = PyUnicode_AsUTF8AndSize(name, &name_len);
    if (name_utf8 == NULL) { /* GCOVR_EXCL_BR_LINE: a lone-surrogate name cannot encode, hard to force */
        return -1;           /* GCOVR_EXCL_LINE: surrogate path */
    }
    char *bytes = PyMem_Malloc((size_t)name_len);
    if (bytes == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t byte = 0; byte < name_len; byte++) {
        char ch = name_utf8[byte];
        bytes[byte] = ch >= 'A' && ch <= 'Z' ? (char)(ch + 32) : ch;
    }
    *stored = bytes;
    *stored_len = name_len;
    return 0;
}

/* fill_element_attrs for TH_WIDE_ATTR_COUNT or more keys. Every name is stored first and one sort marks the repeats,
   so a repeated key's value is never read, as in the scan below. */
static int fill_wide_element_attrs(th_tree *tree, th_node *node, PyObject *attrs, PyObject *keys) {
    Py_ssize_t count = PyList_GET_SIZE(keys);
    for (Py_ssize_t index = 0; index < count; index++) {
        char *stored;
        Py_ssize_t stored_len;
        if (folded_attr_key_name(PyList_GET_ITEM(keys, index), &stored, &stored_len) < 0) {
            return -1;
        }
        int rc = th_tree_set_attr_name(tree, node, index, stored, stored_len);
        PyMem_Free(stored);
        if (rc < 0) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    if (th_node_attr_mark_repeats(node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory();                      /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;                             /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = 0; index < count; index++) {
        if (node->attrs[index].name_atom == TH_ATTR_UNKNOWN) {
            continue;
        }
        PyObject *name = PyList_GET_ITEM(keys, index);
        PyObject *value = PyObject_GetItem(attrs, name);
        Py_UCS4 *points;
        Py_ssize_t value_len;
        int has_value;
        int bad = value == NULL || element_attr_value(value, NULL, &points, &value_len, &has_value) < 0;
        Py_XDECREF(value);
        if (bad) {
            return -1;
        }
        int rc = th_tree_set_attr_value(tree, node, index, points, value_len, has_value);
        PyMem_Free(points);
        if (rc < 0) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    th_node_attr_drop_marked(node);
    return 0;
}

/* On-stack scratch for the lowercased name of one attribute; a longer name takes a heap buffer. */
#define ELEMENT_ATTR_NAME_STACK_BYTES 64

/* Fill a constructed element's attribute slots from the keys of attrs. fold lowercases
   each name for an HTML tree; an XML tree keeps case, so its names are stored verbatim.
   Two keys that fold to one name keep the first, as the HTML tokenizer does for a
   repeated attribute, so the element never carries the same name twice. keys is NULL for an exact dict walked in
   place, which is safe while reading a value runs no Python code: a value other than a str, None or an exact list
   (a list subclass iterates through Python and can edit the dict) stops the walk with 1, before anything reads it,
   and the caller starts over from a snapshot of the keys. count is the slots the node was made with. */
static int fill_element_attrs(th_tree *tree, th_node *node, PyObject *attrs, PyObject *keys, Py_ssize_t count,
                              int fold) {
    Py_ssize_t filled = 0;
    Py_ssize_t position = 0;
    for (Py_ssize_t index = 0; index < count; index++) {
        PyObject *name;
        PyObject *value = NULL;
        if (keys == NULL) {
            /* the walk holds the dict's critical section, which joining a list value can suspend under free
               threading; a dict another thread shrank meanwhile ends the walk */
            if (!PyDict_Next(attrs, &position, &name, &value)) { /* GCOVR_EXCL_BR_LINE: needs a concurrent edit */
                break;                                           /* GCOVR_EXCL_LINE: concurrent-edit path */
            }
        } else {
            name = PyList_GET_ITEM(keys, index);
        }
        if (!PyUnicode_Check(name)) {
            PyErr_SetString(PyExc_TypeError, "attribute name must be a str");
            return -1;
        }
        /* an ASCII str holds its UTF-8, so one pass checks and folds it; any other name is checked first */
        int ascii = PyUnicode_IS_ASCII(name);
        if (!ascii && th_validate_markup_name(name, 1) < 0) {
            return -1;
        }
        Py_ssize_t name_len;
        const char *name_utf8 = ascii ? (const char *)PyUnicode_DATA(name) : PyUnicode_AsUTF8AndSize(name, &name_len);
        if (name_utf8 == NULL) { /* GCOVR_EXCL_BR_LINE: a lone-surrogate name cannot encode, hard to force */
            return -1;           /* GCOVR_EXCL_LINE: surrogate path */
        }
        if (ascii) {
            name_len = PyUnicode_GET_LENGTH(name);
        }
        char stack[ELEMENT_ATTR_NAME_STACK_BYTES];
        char *stored = name_len <= (Py_ssize_t)sizeof(stack) ? stack : PyMem_Malloc((size_t)name_len);
        if (stored == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int rejected = name_len == 0;
        for (Py_ssize_t byte = 0; byte < name_len; byte++) {
            char ch = name_utf8[byte];
            rejected |= name_rejects((unsigned char)ch, 1);
            stored[byte] = fold && ch >= 'A' && ch <= 'Z' ? (char)(ch + 32) : ch;
        }
        if (rejected) { /* only an ASCII name gets here unchecked; the check raises the error it carries */
            if (stored != stack) {
                PyMem_Free(stored);
            }
            th_validate_markup_name(name, 1);
            return -1;
        }
        if (fold && has_attr_named(tree, node, filled, stored, name_len)) {
            if (stored != stack) {
                PyMem_Free(stored);
            }
            continue;
        }
        if (keys == NULL && value != Py_None && !PyUnicode_Check(value) && !PyList_CheckExact(value)) {
            if (stored != stack) {
                PyMem_Free(stored);
            }
            return 1;
        }
        value = value == NULL ? PyObject_GetItem(attrs, name) : Py_NewRef(value);
        Py_UCS4 scratch[ELEMENT_ATTR_VALUE_STACK_POINTS];
        Py_UCS4 *points;
        Py_ssize_t value_len;
        int has_value;
        int bad = value == NULL || element_attr_value(value, scratch, &points, &value_len, &has_value) < 0;
        Py_XDECREF(value);
        if (bad) {
            if (stored != stack) {
                PyMem_Free(stored);
            }
            return -1;
        }
        int rc = th_tree_set_attr(tree, node, filled++, stored, name_len, points, value_len, has_value);
        if (stored != stack) {
            PyMem_Free(stored);
        }
        if (points != scratch) {
            PyMem_Free(points);
        }
        if (rc < 0) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    node->attr_count = filled;
    return 0;
}

/* On-stack scratch for ASCII-lowercasing a tag before the atom lookup; a tag
   whose UTF-8 exceeds this is treated as an unknown atom. */
#define ELEMENT_TAG_LOWER_STACK_BYTES 64

/* Resolve how an element stores tag: its atom, and the code points to copy (NULL
   when a known HTML name can point at its lowercase table entry). xml keeps the
   spelling and never resolves an atom; keep_case keeps the spelling but still
   resolves the atom, for an SVG or MathML name. An HTML unknown tag is
   ASCII-lowercased to match what the parser stores. -1 with MemoryError on
   allocation failure. */
static int tag_spelling(PyObject *tag, int xml, int keep_case, uint16_t *atom_out, Py_UCS4 **points_out) {
    uint16_t atom = TH_TAG_UNKNOWN;
    if (!xml) { /* an XML tree stores every element as an unknown atom, keeping its spelling */
        Py_ssize_t utf8_len = PyUnicode_GET_LENGTH(tag);
        /* an ASCII str holds its UTF-8 */
        const char *utf8 =
            PyUnicode_IS_ASCII(tag) ? (const char *)PyUnicode_DATA(tag) : PyUnicode_AsUTF8AndSize(tag, &utf8_len);
        char stack[ELEMENT_TAG_LOWER_STACK_BYTES];
        if (utf8 != NULL && utf8_len <= (Py_ssize_t)sizeof(stack)) {
            for (Py_ssize_t byte = 0; byte < utf8_len; byte++) {
                stack[byte] = utf8[byte] >= 'A' && utf8[byte] <= 'Z' ? (char)(utf8[byte] + 32) : utf8[byte];
            }
            atom = th_tag_lookup(stack, utf8_len);
        } else {
            PyErr_Clear(); /* a surrogate or very long custom tag is not in the table */
        }
    }
    Py_UCS4 *points = atom == TH_TAG_UNKNOWN || keep_case ? PyUnicode_AsUCS4Copy(tag) : NULL;
    if ((atom == TH_TAG_UNKNOWN || keep_case) && points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                                 /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(tag);
    for (Py_ssize_t index = 0; !xml && !keep_case && index < len && points != NULL; index++) {
        if (points[index] >= 'A' && points[index] <= 'Z') {
            points[index] += 32;
        }
    }
    *atom_out = atom;
    *points_out = points;
    return 0;
}

/* Build an Element wrapper for tag with attrs, without the public constructor's
   name validation. The parser and pickle reconstruction produce tag names (e.g.
   "a<b" from malformed input) that Element() rejects but that must round-trip
   unchanged, so the trusted callers reach the element through this helper. xml keeps
   the tag and attribute names case-sensitive (no fold, no builtin atom), so an element
   unpickled from an XML tree matches parse_xml's storage. keep_case keeps the spelling
   of an HTML-tree element's names while still resolving its atom, for an unpickled SVG
   or MathML element whose parser-adjusted case (foreignObject, viewBox) must survive. */
PyObject *make_element(PyTypeObject *type, PyObject *tag, PyObject *attrs, int xml, int keep_case) {
    Py_ssize_t tag_len = PyUnicode_GET_LENGTH(tag);
    PyObject *keys = NULL;
    Py_ssize_t attr_count = 0;
    int walk_dict = attrs != NULL && PyDict_CheckExact(attrs) && PyDict_GET_SIZE(attrs) < TH_WIDE_ATTR_COUNT;
    if (walk_dict) {
        attr_count = PyDict_GET_SIZE(attrs);
    } else if (attrs != NULL && attrs != Py_None) {
        PyObject *names = PyObject_CallMethod(attrs, "keys", NULL);
        keys = names == NULL ? NULL : th_list_of(names);
        Py_XDECREF(names);
        if (keys == NULL) {
            if (PyErr_ExceptionMatches(PyExc_AttributeError)) { /* a non-mapping has no keys() to enumerate */
                PyErr_SetString(PyExc_TypeError, "attrs must be a mapping");
            }
            return NULL;
        }
        attr_count = PyList_GET_SIZE(keys);
    }
    module_state *state = PyType_GetModuleState(type);
    th_tree *tree = th_tree_new_small();
    if (tree == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_XDECREF(keys);        /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_tree_set_xml(tree, xml);
    uint16_t atom;
    Py_UCS4 *tag_points;
    if (tag_spelling(tag, xml, keep_case, &atom, &tag_points) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        th_tree_free(tree);                                          /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_XDECREF(keys);                                            /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                                                 /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_node *node = th_tree_make_element(tree, tag_points, tag_len, atom, attr_count);
    PyMem_Free(tag_points);
    if (node == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        th_tree_free(tree);      /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_XDECREF(keys);        /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int fold = !xml && !keep_case;
    int filled;
    if (walk_dict) {
        Py_BEGIN_CRITICAL_SECTION(attrs);
        filled = fill_element_attrs(tree, node, attrs, NULL, attr_count, fold);
        Py_END_CRITICAL_SECTION();
        if (filled > 0) { /* a value can run Python code: start over from a snapshot of the keys */
            keys = PyDict_Keys(attrs);
            if (keys == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                th_tree_free(tree); /* GCOVR_EXCL_LINE: allocation-failure path */
                return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            /* no Python code ran since the count, so the keys fill the node's slots exactly */
            Py_ssize_t count = attr_count;
#ifdef Py_GIL_DISABLED
            if (PyList_GET_SIZE(keys) < count) { /* another thread can have shrunk the dict meanwhile */
                count = PyList_GET_SIZE(keys);
            }
#endif
            filled = fill_element_attrs(tree, node, attrs, keys, count, fold);
        }
    } else if (keys != NULL && fold && attr_count >= TH_WIDE_ATTR_COUNT) {
        filled = fill_wide_element_attrs(tree, node, attrs, keys);
    } else {
        filled = keys == NULL ? 0 : fill_element_attrs(tree, node, attrs, keys, attr_count, fold);
    }
    if (filled < 0) {
        th_tree_free(tree);
        Py_XDECREF(keys);
        return NULL;
    }
    Py_XDECREF(keys);
    return wrap_fresh_tree_node(state, tree, node);
}

static PyObject *element_construct(PyTypeObject *type, PyObject *tag, PyObject *attrs, PyObject *children) {
    if (!PyUnicode_Check(tag)) {
        PyErr_Format(PyExc_TypeError, "tag must be a str, not %.80s", Py_TYPE(tag)->tp_name);
        return NULL;
    }
    if (th_validate_markup_name(tag, 0) < 0) {
        return NULL;
    }
    PyObject *element = make_element(type, tag, attrs, 0, 0); /* the public constructor builds HTML elements */
    if (element == NULL) {
        return NULL;
    }
    /* built: its xmlns attributes declare once it is in an XML tree */
    th_node_note_html_attrs(tree_of(element), ((NodeObject *)element)->node);
    if (children != NULL && children != Py_None && append_build_children(element, tag, children) < 0) {
        Py_DECREF(element);
        return NULL;
    }
    return element;
}

static PyObject *element_new(PyTypeObject *type, PyObject *args, PyObject *kwds) {
    static char *keywords[] = {"tag", "attrs", "children", NULL};
    PyObject *tag;
    PyObject *attrs = NULL;
    PyObject *children = NULL;
    if (!PyArg_ParseTupleAndKeywords(args, kwds, "O|OO", keywords, &tag, &attrs, &children)) {
        return NULL;
    }
    return element_construct(type, tag, attrs, children);
}

/* Element(...) with one to three positional arguments skips building the argument tuple and parsing it; Element is
   final and its tp_init is object's, so tp_new alone is the whole call. Any other shape takes the tp_new route. */
PyObject *element_vectorcall(PyObject *type, PyObject *const *args, size_t nargsf, PyObject *kwnames) {
    Py_ssize_t nargs = PyVectorcall_NARGS(nargsf);
    if (kwnames == NULL && nargs >= 1 && nargs <= 3) {
        return element_construct((PyTypeObject *)type, args[0], nargs > 1 ? args[1] : NULL, nargs > 2 ? args[2] : NULL);
    }
    PyObject *positional = PyTuple_New(nargs);
    if (positional == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = 0; index < nargs; index++) {
        PyTuple_SET_ITEM(positional, index, Py_NewRef(args[index]));
    }
    PyObject *named = NULL;
    if (kwnames != NULL) {
        named = PyDict_New();
        if (named == NULL) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(positional); /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;           /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        for (Py_ssize_t index = 0; index < PyTuple_GET_SIZE(kwnames); index++) {
            PyObject *name = PyTuple_GET_ITEM(kwnames, index);
            if (PyDict_SetItem(named, name, args[nargs + index]) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                Py_DECREF(named);                                       /* GCOVR_EXCL_LINE: allocation-failure path */
                Py_DECREF(positional);                                  /* GCOVR_EXCL_LINE: allocation-failure path */
                return NULL;                                            /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
    }
    PyObject *element = element_new((PyTypeObject *)type, positional, named);
    Py_DECREF(positional);
    Py_XDECREF(named);
    return element;
}

/* Constant traversal flags avoid per-node dispatch during adoption. */
#if defined(_MSC_VER)
#define TH_RELOCATE_INLINE __forceinline
#elif defined(__OPTIMIZE__)
#define TH_RELOCATE_INLINE inline __attribute__((always_inline))
#else
#define TH_RELOCATE_INLINE
#endif

static TH_RELOCATE_INLINE int relocate_subtree_nodes(PyObject *dest_handle, PyObject *source_handle, th_node *root,
                                                     th_node *copy, int has_shadows, int descendants,
                                                     Py_ssize_t *released) {
    HandleObject *source_owner = (HandleObject *)source_handle;
    HandleObject *dest_owner = (HandleObject *)dest_handle;
    th_node *source = root;
    th_node *dest = copy;
    do {
        if (node_binding(source_owner, source) != NULL) {
            NodeObject **reserved = node_reserve_binding(dest_owner, dest);
            if (reserved == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return -1;          /* GCOVR_EXCL_LINE */
            }
            *reserved = NULL;
            Py_hash_t hash = handle_node_hash((HandleObject *)source_handle, source);
            if (handle_add_hash_override((HandleObject *)dest_handle, dest, hash) < 0) { /* GCOVR_EXCL_BR_LINE */
                return -1; /* GCOVR_EXCL_LINE: allocation failure */
            }
        }
        if (!descendants) {
            break;
        }
        source =
            has_shadows ? th_node_next_including_shadow(source_owner->tree, source, root) : preorder_next(source, root);
        dest = has_shadows ? th_node_next_including_shadow(dest_owner->tree, dest, copy) : preorder_next(dest, copy);
    } while (source != NULL);
    th_node_remove_observed(((HandleObject *)source_handle)->tree, root);
    source = root;
    dest = copy;
    do {
        NodeObject *binding = node_binding(source_owner, source);
        if (binding != NULL) {
            *node_binding_pointer(dest_owner, dest) = binding;
            node_release_binding(source_owner, source);
#ifdef Py_GIL_DISABLED
            do {
#endif
                PyObject *new_handle = Py_NewRef(dest_handle);
#ifdef Py_GIL_DISABLED
                PyThread_acquire_lock(binding->ownership_lock, WAIT_LOCK);
#endif
                binding->node = dest;
                binding->handle = new_handle;
#ifdef Py_GIL_DISABLED
                PyThread_release_lock(binding->ownership_lock);
#endif
                (*released)++;
#ifdef Py_GIL_DISABLED
                binding = binding->next_binding;
            } while (binding != NULL);
#endif
        }
        if (!descendants) {
            break;
        }
        source =
            has_shadows ? th_node_next_including_shadow(source_owner->tree, source, root) : preorder_next(source, root);
        dest = has_shadows ? th_node_next_including_shadow(dest_owner->tree, dest, copy) : preorder_next(dest, copy);
    } while (source != NULL);
    return 0;
}

static void release_handle(PyObject *handle, Py_ssize_t count) {
    for (; count > 0; count--) {
        Py_DECREF(handle);
    }
}

static int only_root_binding(HandleObject *handle, th_node *root) {
    if (handle->bindings != handle->inline_bindings) {
        return 0;
    }
    for (uint16_t index = 1; index < handle->binding_next; index++) {
        if (index != root->binding_id && handle->bindings[index].node != NULL) {
            return 0;
        }
    }
    return 1;
}

/* Each wrapper moved off source_handle held a reference to it, counted into released for the caller to drop once it
   has ended its critical sections: dropping one here can queue the handle for its owning thread's refcount merge, and
   that queue's lock suspends the sections mid-walk, letting another thread move the source tree under the walk. */
static int relocate_subtree(PyObject *dest_handle, PyObject *source_handle, th_node *root, th_node *copy,
                            Py_ssize_t *released) {
    HandleObject *owner = (HandleObject *)source_handle;
    if (th_tree_has_shadows(owner->tree)) {
        return relocate_subtree_nodes(dest_handle, source_handle, root, copy, 1, 1, released);
    }
    if (root->first_child == NULL || only_root_binding(owner, root)) {
        return relocate_subtree_nodes(dest_handle, source_handle, root, copy, 0, 0, released);
    }
    return relocate_subtree_nodes(dest_handle, source_handle, root, copy, 0, 1, released);
}

/* Taking the source lock can suspend the destination's critical section, so callers
   must recheck destination tree state after importing. dest_parent is where the caller links the copy, or NULL when
   the caller drops the caches itself once it has linked the copy. */
static th_node *import_node(PyObject *dest_handle, const th_node *dest_parent, NodeObject *child) {
    HandleObject *dest = (HandleObject *)dest_handle;
#ifdef Py_GIL_DISABLED
    node_guard guard;
    node_guard_begin_with_handle(&guard, dest_handle, child);
    PyObject *source_handle = guard.second;
#else
    PyObject *source_handle = node_owner_ref(child);
#endif
    th_node *copy;
    Py_ssize_t released = 0;
    Py_BEGIN_CRITICAL_SECTION2(dest_handle, source_handle);
    /* a handle's hash_salt is unique to it for the process, so copies made from one source never match another's */
    dest->copies.source = ((HandleObject *)source_handle)->hash_salt;
    copy = th_tree_adopt_copy_sharing(dest->tree, tree_of((PyObject *)child), child->node, &dest->copies);
    if (copy != NULL && /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        relocate_subtree(dest_handle, source_handle, child->node, copy, &released) == 0) {
        handle_drop_index(source_handle);
    } else {
        copy = NULL; /* GCOVR_EXCL_LINE */
    }
    Py_END_CRITICAL_SECTION2();
    release_handle(source_handle, released);
#ifdef Py_GIL_DISABLED
    node_guard_end(&guard);
#else
    Py_DECREF(source_handle);
#endif
    if (copy == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* a reader may have rebuilt the index while the section was suspended */
    handle_drop_index_edit(dest_handle, dest_parent, &copy, 1);
    return copy;
}

/* Whether obj is a DocumentFragment (a fragment or a shadow root): inserting one inserts its children in its place
   and leaves it empty (DOM insert). */
static int is_fragment_arg(module_state *state, PyObject *obj) {
    return PyObject_TypeCheck(obj, (PyTypeObject *)state->document_fragment_type);
}

/* Copy the children of fragment, a DocumentFragment of another tree, into a new fragment of dest_handle's tree and
   empty the source, as inserting a fragment leaves it. The argument keeps its own node, so a shadow root stays
   attached to its host; the returned wrapper of the local copy takes its place in the insertion. NULL with an
   exception on allocation failure. */
static PyObject *import_fragment_children(PyObject *dest_handle, NodeObject *fragment) {
    th_tree *dest_tree = ((HandleObject *)dest_handle)->tree;
#ifdef Py_GIL_DISABLED
    node_guard guard;
    node_guard_begin_with_handle(&guard, dest_handle, fragment);
    PyObject *source_handle = guard.second;
#else
    PyObject *source_handle = node_owner_ref(fragment);
#endif
    th_node *copy;
    Py_ssize_t released = 0;
    Py_BEGIN_CRITICAL_SECTION2(dest_handle, source_handle);
    copy = th_tree_make_fragment(dest_tree);
    th_copy_memo memo = {0}; /* one for all the children, so attribute values they share are copied once */
    /* copy is NULL only on allocation failure */
    for (th_node *child = fragment->node->first_child; copy != NULL && child != NULL; /* GCOVR_EXCL_BR_LINE */
         child = child->next_sibling) {
        th_node *child_copy = th_tree_adopt_copy_sharing(dest_tree, tree_of((PyObject *)fragment), child, &memo);
        if (child_copy == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            copy = NULL;          /* GCOVR_EXCL_LINE: allocation-failure path */
            break;                /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        th_node_append_child(copy, child_copy);
    }
    th_copy_memo_free(&memo);
    if (copy != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        handle_drop_index(source_handle);
        for (th_node *child_copy = copy->first_child; child_copy != NULL; child_copy = child_copy->next_sibling) {
            int status =
                relocate_subtree(dest_handle, source_handle, fragment->node->first_child, child_copy, &released);
            if (status < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                copy = NULL;  /* GCOVR_EXCL_LINE: allocation failure */
                break;        /* GCOVR_EXCL_LINE */
            }
        }
    }
    Py_END_CRITICAL_SECTION2();
    release_handle(source_handle, released);
#ifdef Py_GIL_DISABLED
    node_guard_end(&guard);
#else
    Py_DECREF(source_handle);
#endif
    if (copy == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* a reader may have rebuilt the index while the section was suspended */
    handle_drop_index_edit(dest_handle, NULL, &copy, 1);
    return node_wrap(state_of(dest_handle), dest_handle, copy);
}

/* Prepare wrapper_obj, an element the wrap methods link in, to become a child of dest_parent in anchor's tree and
   return the th_node to link (already detached from any old position). A node in the same tree is moved in place, its
   wrapper unchanged; a node from another tree is imported (see import_node). handle is the tree lock the caller
   holds. NULL with an exception on a cycle (making a node a descendant of itself) or allocation failure. The caches
   are dropped for the link under dest_parent only: the nodes the caller then moves into the wrapper keep their <style>
   elements and their text, so they do not change the sheets. */
static th_node *adopt_into(PyObject *handle, th_node *dest_parent, PyObject *wrapper_obj) {
    NodeObject *child = (NodeObject *)wrapper_obj;
    th_tree *dest_tree = ((HandleObject *)handle)->tree;
    if (!node_owned_by(child, handle)) {
        return import_node(handle, dest_parent, child);
    }
    if (th_node_contains(dest_tree, child->node, dest_parent)) {
        PyErr_SetString(PyExc_ValueError, "cannot insert a node into its own subtree");
        return NULL;
    }
    handle_drop_index_edit(handle, dest_parent, &child->node, 1);
    th_node_remove_observed(dest_tree, child->node);
    return child->node;
}

/* adopt_into for a child the caller has not checked: NULL with a TypeError on a non-node or a Document. */
th_node *adopt_child(NodeObject *anchor, th_node *dest_parent, PyObject *child_obj) {
    if (!PyObject_TypeCheck(child_obj, (PyTypeObject *)state_of((PyObject *)anchor)->node_type)) {
        PyErr_SetString(PyExc_TypeError, "child must be a node");
        return NULL;
    }
    if (PyObject_TypeCheck(child_obj, (PyTypeObject *)state_of((PyObject *)anchor)->document_type)) {
        PyErr_SetString(PyExc_TypeError, "a Document cannot be inserted as a child");
        return NULL;
    }
    return adopt_into(anchor->handle, dest_parent, child_obj);
}

int import_foreign_node(PyObject *dest_handle, PyObject **slot) {
    module_state *state = state_of(dest_handle);
    PyObject *node = *slot;
    if (!PyObject_TypeCheck(node, (PyTypeObject *)state->node_type) ||
        PyObject_TypeCheck(node, (PyTypeObject *)state->document_type) ||
        node_owned_by((NodeObject *)node, dest_handle)) {
        return 0;
    }
    if (is_fragment_arg(state, node)) {
        PyObject *local = import_fragment_children(dest_handle, (NodeObject *)node);
        if (local == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        Py_SETREF(*slot, local);
    } else if (import_node(dest_handle, NULL, (NodeObject *)node) == NULL) { /* GCOVR_EXCL_BR_LINE: OOM only */
        return -1;                                                           /* GCOVR_EXCL_LINE: OOM path */
    }
    return 1;
}

/* import_foreign_node for every item of list, replacing an imported fragment by its local copy. Returns how many it
   imported, or -1 on allocation failure. Reads and writes the items through the list accessors, not the item array,
   which PyPy's C-API layer does not expose. */
static Py_ssize_t import_foreign_list(PyObject *dest_handle, PyObject *list) {
    Py_ssize_t imported = 0;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(list); index++) {
        PyObject *item = PyList_GET_ITEM(list, index);
        PyObject *slot = Py_NewRef(item);
        int status = import_foreign_node(dest_handle, &slot);
        if (status < 0) {    /* GCOVR_EXCL_BR_LINE: OOM only */
            Py_DECREF(slot); /* GCOVR_EXCL_LINE */
            return -1;       /* GCOVR_EXCL_LINE */
        }
        if (slot != item) {
            PyList_SetItem(list, index, slot);
        } else {
            Py_DECREF(slot);
        }
        imported += status;
    }
    return imported;
}

/* The C nodes an insertion of the arguments in list places, in order: each node itself, or a DocumentFragment's
   children. skip (the node a sibling edit is anchored on, or NULL) is left out, since the edit keeps it in place.
   The whole call is checked before anything moves: a non-node or a Document raises TypeError; a node or fragment
   that contains parent, and anything the hierarchy rules reject before child or in place of the run (see
   th_pre_insert_error), raise ValueError. Every argument already lives in the tree of handle, the lock the caller
   holds (the import pass ran). Returns a PyMem array the caller frees, with *out_count entries, or NULL with an
   exception. */
static th_node **gather_insert(PyObject *handle, th_node *parent, PyObject *list, th_node *skip, th_node *child,
                               th_node *run_first, th_node *run_last, Py_ssize_t *out_count) {
    module_state *state = state_of(handle);
    Py_ssize_t capacity = 1;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(list); index++) {
        PyObject *item = PyList_GET_ITEM(list, index);
        if (!PyObject_TypeCheck(item, (PyTypeObject *)state->node_type)) {
            PyErr_SetString(PyExc_TypeError, "child must be a node");
            return NULL;
        }
        th_node *node = ((NodeObject *)item)->node;
        if (node->type == TH_NODE_DOCUMENT) {
            PyErr_SetString(PyExc_TypeError, "a Document cannot be inserted as a child");
            return NULL;
        }
        for (th_node *walk = node->first_child; is_fragment_arg(state, item) && walk != NULL;
             walk = walk->next_sibling) {
            capacity++;
        }
        capacity++;
    }
    th_node **nodes = PyMem_Malloc((size_t)capacity * sizeof(th_node *));
    if (nodes == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t count = 0;
    const char *message = NULL;
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(list); index++) {
        PyObject *item = PyList_GET_ITEM(list, index);
        th_node *node = ((NodeObject *)item)->node;
        if (node == skip) {
            continue;
        }
        if (th_node_contains(((HandleObject *)handle)->tree, node, parent)) {
            message = "cannot insert a node into its own subtree";
        }
        if (!is_fragment_arg(state, item)) {
            nodes[count++] = node;
            continue;
        }
        for (th_node *walk = node->first_child; walk != NULL; walk = walk->next_sibling) {
            nodes[count++] = walk;
        }
    }
    if (message == NULL) {
        message = th_pre_insert_error(parent, nodes, count, child, run_first, run_last);
    }
    if (message != NULL) {
        PyMem_Free(nodes);
        PyErr_SetString(PyExc_ValueError, message);
        return NULL;
    }
    *out_count = count;
    return nodes;
}

/* Move gathered nodes into parent: each before ref or, with after set, each right after the one before it, starting
   after ref. A node that is ref itself keeps its place. The caller holds the tree's lock. */
static void link_gathered(th_tree *tree, th_node *parent, th_node *const *nodes, Py_ssize_t count, th_node *ref,
                          int after) {
    for (Py_ssize_t index = 0; index < count; index++) {
        th_node *node = nodes[index];
        if (!after && node == ref) {
            ref = ref->next_sibling;
        }
        th_node_remove_observed(tree, node);
        th_node_insert_before_observed(tree, parent, node, after ? ref->next_sibling : ref);
        if (after) {
            ref = node;
        }
    }
}

/* The sibling that many links after node (forward) or before it, or NULL when the list ends first. An index past the
   end walks every sibling, so the links go in fixed blocks of eight that test only for the end; that keeps the walk no
   dearer per sibling than counting the children. */
static inline th_node *sibling_links_away(th_node *node, Py_ssize_t links, int forward) {
    for (; links >= 8; links -= 8) {
        for (int link = 0; link < 8; link++) {
            if (node == NULL) {
                return NULL;
            }
            TH_WORK_STEP();
            node = forward ? node->next_sibling : node->prev_sibling;
        }
    }
    for (; links > 0 && node != NULL; links--) {
        TH_WORK_STEP();
        node = forward ? node->next_sibling : node->prev_sibling;
    }
    return node;
}

/* Insert the arguments in list into parent before ref (NULL appends), the whole call checked first (see
   gather_insert). The caller holds the critical section of handle, parent's tree, and has imported the foreign
   arguments. Returns 0, or -1 with an exception. */
static int insert_gathered(PyObject *handle, th_node *parent, PyObject *list, th_node *ref) {
    Py_ssize_t count;
    th_node **nodes = gather_insert(handle, parent, list, NULL, ref, NULL, NULL, &count);
    if (nodes == NULL) {
        return -1;
    }
    handle_drop_index_edit(handle, parent, nodes, count);
    link_gathered(((HandleObject *)handle)->tree, parent, nodes, count, ref, 0);
    PyMem_Free(nodes);
    return 0;
}

/* Import every foreign argument in list into the tree of handle, repeating the pass until it imports nothing (see
   import_foreign_node). An import suspends the caller's lock on handle, and another thread can then move the node the
   caller edits into another tree, so the caller passes the handle it locked rather than rereading the node's. Returns
   0, or -1 on allocation failure. */
static int import_all(PyObject *handle, PyObject *list) {
    for (;;) {
        Py_ssize_t imported = import_foreign_list(handle, list);
        if (imported <= 0) {
            return (int)imported;
        }
    }
}

/* Append one node that is not a DocumentFragment as parent's last child: the same imports and checks as gathering it
   into a list (see gather_insert), without the list or the scratch array. A foreign node is imported first, which
   suspends the caller's critical section, so another thread can move it again, or link the imported copy, before the
   section resumes; the import repeats until the node belongs to this tree. A copy no other edit could have reached
   skips the ancestor walk and the unlink; any other node gets both, read afresh. Returns 0, or -1 with an exception. */
static int append_one(PyObject *self, th_node *parent, PyObject *item) {
    if (!PyObject_TypeCheck(item, (PyTypeObject *)state_of(self)->node_type)) {
        PyErr_SetString(PyExc_TypeError, "child must be a node");
        return -1;
    }
    NodeObject *child = (NodeObject *)item;
    if (PyObject_TypeCheck(item, (PyTypeObject *)state_of(self)->document_type)) {
        PyErr_SetString(PyExc_TypeError, "a Document cannot be inserted as a child");
        return -1;
    }
    /* the caller locked this handle with parent in its tree; self can move to another tree while an import suspends
       that lock, so the import and the checks stay on the handle the caller locked */
    PyObject *handle = ((NodeObject *)self)->handle;
    th_tree *tree = ((HandleObject *)handle)->tree;
    int fresh = 0;
    while (!node_owned_by(child, handle)) {
        uint64_t version = ((HandleObject *)handle)->mutation_version;
        if (import_node(handle, NULL, child) == NULL) { /* GCOVR_EXCL_BR_LINE: OOM only */
            return -1;                                  /* GCOVR_EXCL_LINE: OOM path */
        }
        /* the import bumps the version once; a further bump means another thread edited this tree while the import
           gave its lock up, and that edit can have linked the copy */
        fresh = ((HandleObject *)handle)->mutation_version == version + 1;
    }
    th_node *node = child->node;
    const char *message = NULL;
    if (!fresh && th_node_contains(tree, node, parent)) {
        message = "cannot insert a node into its own subtree";
    } else if (node->type == TH_NODE_DOCTYPE) { /* no Document appends: a doctype is the only rule that can fail */
        message = th_pre_insert_error(parent, &node, 1, NULL, NULL, NULL);
    }
    if (message != NULL) {
        PyErr_SetString(PyExc_ValueError, message);
        return -1;
    }
    handle_drop_index_edit(handle, parent, &node, 1);
    if (!fresh) {
        th_node_remove_observed(tree, node);
    }
    th_node_append_child_observed(tree, parent, node);
    return 0;
}

/* Import the foreign arguments in list, then append them all to parent (see insert_gathered). The caller has just
   locked self's handle, so the handle read here is the locked one. Returns 0, or -1 with an exception. */
static int append_gathered(PyObject *self, th_node *parent, PyObject *list) {
    if (PyList_GET_SIZE(list) == 1 && !is_fragment_arg(state_of(self), PyList_GET_ITEM(list, 0))) {
        return append_one(self, parent, PyList_GET_ITEM(list, 0));
    }
    PyObject *handle = ((NodeObject *)self)->handle;
    if (import_all(handle, list) < 0) { /* GCOVR_EXCL_BR_LINE: the import fails only on allocation failure */
        return -1;                      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return insert_gathered(handle, parent, list, NULL);
}

/* Append child (a node, or a fragment whose children move) as this node's last child: the body of append() on an
   element, a DocumentFragment, and a ShadowRoot. */
TH_NODE_API(, PyObject *, node_append_child, (PyObject * self, PyObject *child), (self, child),
            (PyObject * self, PyObject *child), (NodeObject *)self,
            child != NULL && is_node(child, state_of(self)) ? (NodeObject *)child : NULL) {
    int error;
    if (!is_fragment_arg(state_of(self), child)) {
        Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
        error = append_one(self, ((NodeObject *)self)->node, child) < 0;
        Py_END_CRITICAL_SECTION();
        return error ? NULL : Py_NewRef(Py_None);
    }
    PyObject *list = PyList_New(1);
    if (list == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyList_SET_ITEM(list, 0, Py_NewRef(child));
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    error = append_gathered(self, ((NodeObject *)self)->node, list) < 0;
    Py_END_CRITICAL_SECTION();
    Py_DECREF(list);
    if (error) {
        return NULL;
    }
    Py_RETURN_NONE;
}

/* Attach a freshly built element's children, rejecting content on a void tag the
   way the constructor rejects an invalid attribute name. A void element takes no
   children per the HTML spec, so storing them only for the serializer to drop
   would silently lose what the caller passed; a hard error at construction time
   surfaces the programming mistake instead. */
static int append_build_children(PyObject *element, PyObject *tag, PyObject *children) {
    PyObject *sequence = th_fast_of(children, "children must be iterable");
    if (sequence == NULL) {
        return -1;
    }
    Py_ssize_t count = PySequence_Fast_GET_SIZE(sequence);
    NodeObject *self = (NodeObject *)element;
    uint16_t atom = self->node->atom;
    /* the fragment serializer writes `frame` without children too, though the parser keeps it an ordinary element */
    if (count > 0 && (atom == TH_TAG_FRAME || th_tag_is_void(atom))) {
        Py_DECREF(sequence);
        PyErr_Format(PyExc_ValueError, "void element %R cannot have children", tag);
        return -1;
    }
    int error;
    PyObject *only = count == 1 ? PySequence_Fast_GET_ITEM(sequence, 0) : NULL;
    if (only != NULL && !is_fragment_arg(state_of(element), only)) { /* one plain child needs no list */
        Py_BEGIN_CRITICAL_SECTION(self->handle);
        error = append_one(element, self->node, only) < 0;
        Py_END_CRITICAL_SECTION();
        Py_DECREF(sequence);
        return error ? -1 : 0;
    }
    PyObject *list = PySequence_List(sequence);
    Py_DECREF(sequence);
    if (list == NULL) { /* GCOVR_EXCL_BR_LINE: a fast sequence always converts */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_BEGIN_CRITICAL_SECTION(self->handle);
    error = append_gathered(element, self->node, list) < 0;
    Py_END_CRITICAL_SECTION();
    Py_DECREF(list);
    return error ? -1 : 0;
}

/* Whether new_obj is a node wrapping the same C node as ref: inserting a node
   relative to itself is a no-op the link primitives must not be handed. */
static int is_same_node(PyObject *self, PyObject *new_obj, th_node *ref) {
    module_state *state = state_of(self);
    return PyObject_TypeCheck(new_obj, (PyTypeObject *)state->node_type) && ((NodeObject *)new_obj)->node == ref;
}

TH_NODE_API(static, PyObject *, element_append, (PyObject * self, PyObject *child), (self, child),
            (PyObject * self, PyObject *child), (NodeObject *)self,
            child != NULL && is_node(child, state_of(self)) ? (NodeObject *)child : NULL) {
    return node_append_child(self, child);
}

/* The iterable is drained before the tree lock is taken, so a generator that edits the tree runs outside it and the
   whole batch is checked before anything moves. */
TH_NODE_API(static, PyObject *, element_extend, (PyObject * self, PyObject *iterable), (self, iterable),
            (PyObject * self, PyObject *iterable), (NodeObject *)self,
            iterable != NULL && is_node(iterable, state_of(self)) ? (NodeObject *)iterable : NULL) {
    PyObject *list = th_list_of(iterable);
    if (list == NULL) {
        return NULL;
    }
    int error;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    error = append_gathered(self, ((NodeObject *)self)->node, list) < 0;
    Py_END_CRITICAL_SECTION();
    Py_DECREF(list);
    if (error) {
        return NULL;
    }
    Py_RETURN_NONE;
}

/* Extract an optional str argument for the page-shell builder as UCS4 code points.
   None yields NULL (the piece is omitted); a str yields a freshly allocated buffer,
   non-NULL even when empty, with *len set. Anything else raises TypeError naming the
   field and clears *ok. Caller frees a non-NULL buffer with PyMem_Free. */
static Py_UCS4 *shell_optional_ucs4(PyObject *arg, const char *what, Py_ssize_t *len, int *ok) {
    *ok = 1;
    if (arg == Py_None) {
        *len = 0;
        return NULL;
    }
    if (!PyUnicode_Check(arg)) {
        PyErr_Format(PyExc_TypeError, "%s must be a str or None, not %.80s", what, Py_TYPE(arg)->tp_name);
        *ok = 0;
        return NULL;
    }
    *len = PyUnicode_GET_LENGTH(arg);
    Py_UCS4 *points = PyUnicode_AsUCS4Copy(arg);
    if (points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        *ok = 0;          /* GCOVR_EXCL_LINE: allocation-failure path */
    } /* GCOVR_EXCL_LINE: llvm-cov counts the fall-through brace of the alloc-failure arm */
    return points;
}

/* The shape test of a builder argument: whether it is a mapping of mapping_type. For collections.abc.Mapping, the
   type the builder passes, an exact dict is decided without the ABC lookup, which costs more than a whole child,
   and so is an exact Element or Text. A subclass, or any other shape test, asks isinstance. */
static int is_builder_mapping(module_state *state, PyObject *item, PyObject *mapping_type) {
    if (mapping_type == state->mapping_abc) {
        if (PyDict_CheckExact(item)) {
            return 1;
        }
        PyTypeObject *type = Py_TYPE(item);
        if (type == (PyTypeObject *)state->element_type || type == (PyTypeObject *)state->text_type) {
            return 0;
        }
    }
    return PyObject_IsInstance(item, mapping_type);
}

/* Append every node from children into section (a head or body element of the
   fresh shell), through the same adoption path as extend(). Returns 0, or -1 with
   an exception set when children is not iterable or holds a non-node. */
/* The node list a document section's items become: a str becomes a Text node, anything else passes through for the
   tree to accept or reject. A bare str section is one item, not one Text node per character. */
static PyObject *build_children(module_state *state, PyObject *items) {
    PyObject *sequence =
        PyUnicode_Check(items) ? PyTuple_Pack(1, items) : th_fast_of(items, "children must be an iterable");
    if (sequence == NULL) {
        return NULL;
    }
    Py_ssize_t count = PySequence_Fast_GET_SIZE(sequence);
    PyObject *children = PyList_New(count);
    if (children == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(sequence); /* GCOVR_EXCL_LINE */
        return NULL;         /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < count; index++) {
        PyObject *item = PySequence_Fast_GET_ITEM(sequence, index);
        PyObject *child = PyUnicode_Check(item) ? PyObject_CallOneArg(state->text_type, item) : Py_NewRef(item);
        if (child == NULL) {     /* GCOVR_EXCL_BR_LINE: a Text from a str fails only to allocate */
            Py_DECREF(children); /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(sequence); /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyList_SET_ITEM(children, index, child);
    }
    Py_DECREF(sequence);
    return children;
}

static int shell_fill(module_state *state, PyObject *handle, th_node *section, PyObject *children) {
    PyObject *nodes = build_children(state, children);
    if (nodes == NULL) {
        return -1;
    }
    PyObject *wrapper = node_wrap(state, handle, section);
    if (wrapper == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(nodes);  /* GCOVR_EXCL_LINE */
        return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *result = element_extend(wrapper, nodes);
    Py_DECREF(nodes);
    Py_DECREF(wrapper);
    if (result == NULL) {
        return -1;
    }
    Py_DECREF(result);
    return 0;
}

PyObject *turbohtml_build_document(PyObject *module, PyObject *args, PyObject *kwds) {
    static char *keywords[] = {"head", "body", "title", "lang", "charset", NULL};
    PyObject *head_arg;
    PyObject *body_arg;
    PyObject *title_arg = Py_None;
    PyObject *lang_arg = Py_None;
    PyObject *charset_arg = Py_None;
    if (!PyArg_ParseTupleAndKeywords(args, kwds, "OO|OOO:_build_document", keywords, &head_arg, &body_arg, &title_arg,
                                     &lang_arg, &charset_arg)) {
        return NULL;
    }
    Py_ssize_t title_len;
    Py_ssize_t lang_len;
    Py_ssize_t charset_len;
    int ok;
    Py_UCS4 *title = shell_optional_ucs4(title_arg, "title", &title_len, &ok);
    if (!ok) {
        return NULL;
    }
    Py_UCS4 *lang = shell_optional_ucs4(lang_arg, "lang", &lang_len, &ok);
    if (!ok) {
        PyMem_Free(title);
        return NULL;
    }
    Py_UCS4 *charset = shell_optional_ucs4(charset_arg, "charset", &charset_len, &ok);
    if (!ok) {
        PyMem_Free(title);
        PyMem_Free(lang);
        return NULL;
    }
    module_state *state = PyModule_GetState(module);
    th_tree *tree = th_tree_new();
    if (tree == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(title);       /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(lang);        /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(charset);     /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_node *head_node;
    th_node *body_node;
    th_node *document =
        th_tree_build_shell(tree, lang, lang_len, title, title_len, charset, charset_len, &head_node, &body_node);
    PyMem_Free(title);
    PyMem_Free(lang);
    PyMem_Free(charset);
    if (document == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        th_tree_free(tree);      /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *doc = wrap_fresh_tree_node(state, tree, document);
    if (doc == NULL) { /* GCOVR_EXCL_BR_LINE: wrap_fresh_tree_node frees the tree on its own OOM */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *handle = ((NodeObject *)doc)->handle;
    if (shell_fill(state, handle, head_node, head_arg) < 0 || shell_fill(state, handle, body_node, body_arg) < 0) {
        Py_DECREF(doc);
        return NULL;
    }
    return doc;
}

TH_NODE_API(static, PyObject *, element_insert, (PyObject * self, PyObject *args), (self, args),
            (PyObject * self, PyObject *args), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    Py_ssize_t index;
    PyObject *child;
    if (!PyArg_ParseTuple(args, "nO", &index, &child)) {
        return NULL;
    }
    th_node *parent = ((NodeObject *)self)->node;
    PyObject *list = PyList_New(1);
    if (list == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyList_SET_ITEM(list, 0, Py_NewRef(child));
    int error = 1;
    PyObject *handle = ((NodeObject *)self)->handle;
    Py_BEGIN_CRITICAL_SECTION(handle);
    /* the index resolves after the import, which can suspend the section */
    if (import_all(handle, list) == 0) { /* GCOVR_EXCL_BR_LINE: the import fails only on allocation failure */
        /* walk from the end the index counts from, so an insert near either end skips the other siblings */
        th_node *ref;
        if (index < 0) {
            ref = sibling_links_away(parent->last_child, -1 - index, 0);
            if (ref == NULL) {
                ref = parent->first_child;
            }
        } else {
            ref = sibling_links_away(parent->first_child, index, 1);
        }
        error = insert_gathered(handle, parent, list, ref) < 0;
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(list);
    if (error) {
        return NULL;
    }
    Py_RETURN_NONE;
}

TH_NODE_API(static, PyObject *, element_clear, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    th_node *parent = ((NodeObject *)self)->node;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    handle_drop_index_edit(((NodeObject *)self)->handle, NULL, &parent, 1);
    while (parent->first_child != NULL) {
        th_node_remove_observed(tree_of(self), parent->first_child);
    }
    Py_END_CRITICAL_SECTION();
    Py_RETURN_NONE;
}

TH_NODE_API(static, PyObject *, element_normalize, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    int status;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    status = th_node_normalize(tree_of(self), ((NodeObject *)self)->node);
    /* merging and emptying Text nodes changes slottables without any index drop */
    handle_drop_slots((HandleObject *)((NodeObject *)self)->handle);
    Py_END_CRITICAL_SECTION();
    if (status < 0) {            /* GCOVR_EXCL_BR_LINE: allocation failure */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation failure */
    }
    Py_RETURN_NONE;
}

/* adopt_into detaches the wrapper before the child walk, so the loop only sees this
   element's own children; the moves are pure C under the per-tree lock. */
TH_NODE_API(static, PyObject *, element_wrap_children, (PyObject * self, PyObject *wrapper_obj), (self, wrapper_obj),
            (PyObject * self, PyObject *wrapper_obj), (NodeObject *)self,
            wrapper_obj != NULL && is_node(wrapper_obj, state_of(self)) ? (NodeObject *)wrapper_obj : NULL) {
    module_state *state = state_of(self);
    if (!PyObject_TypeCheck(wrapper_obj, (PyTypeObject *)state->element_type)) {
        PyErr_SetString(PyExc_TypeError, "wrapper must be an element");
        return NULL;
    }
    th_node *parent = ((NodeObject *)self)->node;
    PyObject *handle = ((NodeObject *)self)->handle;
    int error = 0;
    Py_BEGIN_CRITICAL_SECTION(handle);
    th_node *wrapper = adopt_into(handle, parent, wrapper_obj);
    if (wrapper == NULL) {
        error = 1;
    } else {
        th_tree *tree = ((HandleObject *)handle)->tree;
        while (parent->first_child != NULL) {
            th_node *child = parent->first_child;
            th_node_remove_observed(tree, child);
            th_node_append_child_observed(tree, wrapper, child);
        }
        th_node_append_child_observed(tree, parent, wrapper);
    }
    Py_END_CRITICAL_SECTION();
    if (error) {
        return NULL;
    }
    return Py_NewRef(wrapper_obj);
}

/* The parent for an edit that links nodes beside anchor, read under the critical section of handle, anchor's tree,
   once every foreign argument in list is imported. An import suspends that section (see import_node), so the parent
   is re-read until a pass imports nothing; the first read comes before any import, so a parentless node raises without
   moving the arguments. Another thread can move the wrapper of anchor to another tree while the section is suspended,
   so the caller passes the node and handle it locked rather than rereading the wrapper's. NULL with a ValueError when
   the node has no parent, or with MemoryError on allocation failure. */
static th_node *sibling_parent(th_node *anchor, PyObject *handle, PyObject *list) {
    for (;;) {
        th_node *parent = anchor->parent;
        if (parent == NULL) {
            PyErr_SetString(PyExc_ValueError, "node has no parent");
            return NULL;
        }
        Py_ssize_t imported = list == NULL ? 0 : import_foreign_list(handle, list);
        if (imported < 0) { /* GCOVR_EXCL_BR_LINE: OOM only */
            return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (imported == 0) {
            return parent;
        }
    }
}

/* The hierarchy rules for a wrap: the wrapper takes the place of the sibling run [first, last] in parent, and the run
   moves into the wrapper, so a doctype in the run is rejected. Sets a ValueError and returns -1 on a violation. */
static int reject_wrap(th_node *parent, th_node *wrapper, th_node *first, th_node *last) {
    const char *message = th_pre_insert_error(parent, &wrapper, 1, NULL, first, last);
    for (th_node *walk = first; message == NULL; walk = walk->next_sibling) {
        message = th_pre_insert_error(wrapper, &walk, 1, NULL, NULL, NULL);
        if (walk == last) {
            break;
        }
    }
    if (message != NULL) {
        PyErr_SetString(PyExc_ValueError, message);
        return -1;
    }
    return 0;
}

/* The wrapper wrap() links into parent in node's place, checked against the hierarchy rules first. NULL with an
   exception when they reject it or adoption fails. */
static th_node *adopt_wrapper(PyObject *handle, th_node *node, th_node *parent, PyObject *wrapper_obj) {
    if (reject_wrap(parent, ((NodeObject *)wrapper_obj)->node, node, node) < 0) {
        return NULL;
    }
    return adopt_into(handle, parent, wrapper_obj);
}

enum sibling_edit { SIBLING_BEFORE, SIBLING_AFTER, SIBLING_REPLACE };

/* insert_before / insert_after / replace_with: place the node arguments beside self, a DocumentFragment argument
   contributing its children. The structural edits hold the per-tree lock around the pointer rewiring so a concurrent
   read/mutate cannot observe a half-linked tree (a no-op on the GIL build). sibling_parent imports the foreign
   arguments before the edit reads the parent, and gather_insert checks the whole call, so nothing moves on a
   rejected call and nothing suspends the section between the parent read and the relink. Self among the arguments
   stays where it is; replace_with then inserts the others around it rather than removing it. */
static PyObject *sibling_edit(PyObject *self, PyObject *nodes, enum sibling_edit edit) {
    PyObject *list = PySequence_List(nodes);
    if (list == NULL) { /* GCOVR_EXCL_BR_LINE: a tuple always converts */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_node *anchor = ((NodeObject *)self)->node;
    PyObject *handle = ((NodeObject *)self)->handle;
    int error = 1;
    Py_BEGIN_CRITICAL_SECTION(handle);
    th_node *parent = sibling_parent(anchor, handle, list);
    /* once a pass imports nothing, each argument belongs to the locked tree, so the lock guards its wrapper's node */
    int keep_self = edit != SIBLING_REPLACE;
    for (Py_ssize_t index = 0; parent != NULL && index < PyList_GET_SIZE(list); index++) {
        keep_self |= is_same_node(self, PyList_GET_ITEM(list, index), anchor);
    }
    Py_ssize_t count;
    th_node **gathered = parent == NULL ? NULL
                                        : gather_insert(handle, parent, list, anchor,
                                                        edit == SIBLING_AFTER ? anchor->next_sibling : anchor,
                                                        keep_self ? NULL : anchor, keep_self ? NULL : anchor, &count);
    if (gathered != NULL) {
        error = 0;
        handle_drop_index_edit(handle, parent, gathered, count);
        link_gathered(((HandleObject *)handle)->tree, parent, gathered, count, anchor, edit == SIBLING_AFTER);
        PyMem_Free(gathered);
        if (!keep_self) {
            handle_drop_index_edit(handle, NULL, &anchor, 1);
            th_node_remove_observed(((HandleObject *)handle)->tree, anchor);
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(list);
    if (error) {
        return NULL;
    }
    Py_RETURN_NONE;
}

TH_NODE_API(, PyObject *, node_insert_before, (PyObject * self, PyObject *nodes), (self, nodes),
            (PyObject * self, PyObject *nodes), (NodeObject *)self,
            nodes != NULL && is_node(nodes, state_of(self)) ? (NodeObject *)nodes : NULL) {
    return sibling_edit(self, nodes, SIBLING_BEFORE);
}

TH_NODE_API(, PyObject *, node_insert_after, (PyObject * self, PyObject *nodes), (self, nodes),
            (PyObject * self, PyObject *nodes), (NodeObject *)self,
            nodes != NULL && is_node(nodes, state_of(self)) ? (NodeObject *)nodes : NULL) {
    return sibling_edit(self, nodes, SIBLING_AFTER);
}

TH_NODE_API(, PyObject *, node_replace_with, (PyObject * self, PyObject *nodes), (self, nodes),
            (PyObject * self, PyObject *nodes), (NodeObject *)self,
            nodes != NULL && is_node(nodes, state_of(self)) ? (NodeObject *)nodes : NULL) {
    return sibling_edit(self, nodes, SIBLING_REPLACE);
}

TH_NODE_API(, PyObject *, node_wrap_in, (PyObject * self, PyObject *wrapper_obj), (self, wrapper_obj),
            (PyObject * self, PyObject *wrapper_obj), (NodeObject *)self,
            wrapper_obj != NULL && is_node(wrapper_obj, state_of(self)) ? (NodeObject *)wrapper_obj : NULL) {
    module_state *state = state_of(self);
    if (!PyObject_TypeCheck(wrapper_obj, (PyTypeObject *)state->element_type)) {
        PyErr_SetString(PyExc_TypeError, "wrapper must be an element");
        return NULL;
    }
    NodeObject *node = (NodeObject *)self;
    if (((NodeObject *)wrapper_obj)->node == node->node) {
        PyErr_SetString(PyExc_ValueError, "wrapper cannot be the wrapped node");
        return NULL;
    }
    PyObject *wrapper_list = PyList_New(1);
    if (wrapper_list == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;            /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyList_SET_ITEM(wrapper_list, 0, Py_NewRef(wrapper_obj));
    int standalone = 0;
    int error = 0;
    PyObject *handle = node->handle;
    th_node *wrapped = node->node;
    Py_BEGIN_CRITICAL_SECTION(handle);
    /* read under the lock: a concurrent move detaches this node for a moment */
    if (wrapped->parent == NULL) {
        standalone = 1;
    } else {
        th_node *parent = sibling_parent(wrapped, handle, wrapper_list);
        /* parent is NULL only when another thread detached this node, or on OOM */
        th_node *wrapper = /* GCOVR_EXCL_LINE: detached node or OOM */
            parent == NULL ? NULL : adopt_wrapper(handle, wrapped, parent, wrapper_obj); /* GCOVR_EXCL_BR_LINE */
        if (wrapper == NULL) {
            error = 1;
        } else {
            th_tree *tree = ((HandleObject *)handle)->tree;
            th_node_insert_before_observed(tree, parent, wrapper, wrapped);
            th_node_remove_observed(tree, wrapped);
            th_node_append_child_observed(tree, wrapper, wrapped);
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(wrapper_list);
    if (error) {
        return NULL;
    }
    if (standalone) {
        /* a standalone node just moves into the wrapper, under the wrapper's tree lock */
        PyObject *appended = element_append(wrapper_obj, self);
        if (appended == NULL) {
            return NULL;
        }
        Py_DECREF(appended);
    }
    return Py_NewRef(wrapper_obj);
}

/* Wrap this node and the contiguous run of siblings after it in one new element.
   Everything happens under the per-tree lock and the run is resolved and rewired in
   pure C, so the sibling pointers are never dereferenced across a Python call that
   could relink the tree under free-threading. */
TH_NODE_API(, PyObject *, node_wrap_siblings, (PyObject * self, PyObject *args, PyObject *kwds), (self, args, kwds),
            (PyObject * self, PyObject *args, PyObject *kwds), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    static char *keywords[] = {"wrapper", "until", NULL};
    PyObject *wrapper_obj;
    PyObject *until_obj = Py_None;
    if (!PyArg_ParseTupleAndKeywords(args, kwds, "O|$O", keywords, &wrapper_obj, &until_obj)) {
        return NULL;
    }
    module_state *state = state_of(self);
    if (!PyObject_TypeCheck(wrapper_obj, (PyTypeObject *)state->element_type)) {
        PyErr_SetString(PyExc_TypeError, "wrapper must be an element");
        return NULL;
    }
    if (until_obj != Py_None && !PyObject_TypeCheck(until_obj, (PyTypeObject *)state->node_type)) {
        PyErr_SetString(PyExc_TypeError, "until must be a node or None");
        return NULL;
    }
    NodeObject *node = (NodeObject *)self;
    th_node *first = node->node;
    PyObject *wrapper_list = PyList_New(1);
    if (wrapper_list == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;            /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyList_SET_ITEM(wrapper_list, 0, Py_NewRef(wrapper_obj));
    int error = 0;
    const char *value_error = NULL;
    PyObject *handle = node->handle;
    Py_BEGIN_CRITICAL_SECTION(handle);
    /* The parent and the run are resolved under the lock after the wrapper import;
       reading them earlier could stale them against a concurrent move that relinks
       this node to another parent. */
    th_node *parent = sibling_parent(first, handle, wrapper_list);
    if (parent == NULL) {
        error = 1;
    } else {
        th_node *wrapper_node = ((NodeObject *)wrapper_obj)->node;
        th_node *last = NULL;
        /* the lock guards a wrapper's node only while the wrapper belongs to this tree; one from another tree is no
           sibling */
        th_node *until_node = until_obj == Py_None || !node_owned_by((NodeObject *)until_obj, handle)
                                  ? NULL
                                  : ((NodeObject *)until_obj)->node;
        if (until_obj == Py_None) {
            last = parent->last_child; /* the whole run from this node to the end */
        } else if (until_node == NULL || until_node->parent != parent) {
            value_error = "until must be this node or one of its following siblings";
        } else {
            for (th_node *walk = first; walk != NULL; walk = walk->next_sibling) {
                if (walk == until_node) {
                    last = walk;
                    break;
                }
            }
            if (last == NULL) {
                value_error = "until must be this node or one of its following siblings";
            }
        }
        if (value_error == NULL) {
            for (th_node *walk = first;; walk = walk->next_sibling) {
                if (walk == wrapper_node) {
                    value_error = "wrapper cannot be one of the wrapped nodes";
                    break;
                }
                if (walk == last) {
                    break;
                }
            }
        }
        if (value_error == NULL) {
            th_node *wrapper =
                reject_wrap(parent, wrapper_node, first, last) < 0 ? NULL : adopt_into(handle, parent, wrapper_obj);
            if (wrapper == NULL) {
                error = 1;
            } else {
                th_tree *tree = ((HandleObject *)handle)->tree;
                th_node_insert_before_observed(tree, parent, wrapper, first);
                for (th_node *cursor = first;;) {
                    th_node *next = cursor->next_sibling;
                    int is_last = cursor == last;
                    th_node_remove_observed(tree, cursor);
                    th_node_append_child_observed(tree, wrapper, cursor);
                    if (is_last) {
                        break;
                    }
                    cursor = next;
                }
            }
        }
    }
    Py_END_CRITICAL_SECTION();
    Py_DECREF(wrapper_list);
    if (value_error != NULL) {
        PyErr_SetString(PyExc_ValueError, value_error);
        return NULL;
    }
    if (error) {
        return NULL;
    }
    return Py_NewRef(wrapper_obj);
}

TH_NODE_API(, PyObject *, node_unwrap, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    th_node *node = ((NodeObject *)self)->node;
    int error = 0;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    th_node *parent = sibling_parent(node, NULL, NULL);
    if (parent == NULL) {
        error = 1;
    } else {
        handle_drop_index_edit(((NodeObject *)self)->handle, NULL, &node, 1);
        while (node->first_child != NULL) {
            th_node *child = th_unwrap_child(node);
            th_node_remove_observed(tree_of(self), child);
            if (child->type != TH_NODE_CONTENT) {
                th_node_insert_before_observed(tree_of(self), parent, child, node);
            }
        }
        th_node_remove_observed(tree_of(self), node);
    }
    Py_END_CRITICAL_SECTION();
    if (error) {
        return NULL;
    }
    return Py_NewRef(self);
}

TH_NODE_API(, PyObject *, node_extract, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    handle_drop_index_edit(((NodeObject *)self)->handle, NULL, &((NodeObject *)self)->node, 1);
    th_node_remove_observed(tree_of(self), ((NodeObject *)self)->node);
    Py_END_CRITICAL_SECTION();
    return Py_NewRef(self);
}

TH_NODE_API(, PyObject *, node_decompose, (PyObject * self, PyObject *ignored), (self, ignored),
            (PyObject * self, PyObject *Py_UNUSED(ignored)), (NodeObject *)self, NULL) {
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    handle_drop_index_edit(((NodeObject *)self)->handle, NULL, &((NodeObject *)self)->node, 1);
    th_node_remove_observed(tree_of(self), ((NodeObject *)self)->node);
    Py_END_CRITICAL_SECTION();
    Py_RETURN_NONE;
}

TH_NODE_API(static, int, element_set_text, (PyObject * self, PyObject *value, void *closure), (self, value, closure),
            (PyObject * self, PyObject *value, void *Py_UNUSED(closure)), (NodeObject *)self,
            value != NULL && is_node(value, state_of(self)) ? (NodeObject *)value : NULL) {
    if (value == NULL) {
        PyErr_SetString(PyExc_TypeError, "cannot delete text");
        return -1;
    }
    if (!PyUnicode_Check(value)) {
        PyErr_SetString(PyExc_TypeError, "text must be a str");
        return -1;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(value);
    th_node *node = ((NodeObject *)self)->node;
    th_tree *tree = tree_of(self);
    int error = 0;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    handle_drop_index_edit(((NodeObject *)self)->handle, NULL, &node, 1);
    while (node->first_child != NULL) {
        th_node_remove_observed(tree, node->first_child);
    }
    th_node *text = len > 0 ? th_tree_make_text_str(tree, value) : NULL;
    /* GCOVR_EXCL_START: covered by the fuzz build's allocation-failure sweep */
    if (len > 0 && text == NULL) {
        PyErr_NoMemory();
        error = 1;
    }
    /* GCOVR_EXCL_STOP */
    if (text != NULL) {
        th_node_append_child_observed(tree, node, text);
    }
    Py_END_CRITICAL_SECTION();
    return error ? -1 : 0; /* GCOVR_EXCL_BR_LINE: error is set only on the excluded allocation failure */
}

/* Rename the element in place. A <template> owns a content fragment that no other
   element has, so renaming to or from one would leave the tree half one shape. */
TH_NODE_API(static, int, element_set_tag, (PyObject * self, PyObject *value, void *closure), (self, value, closure),
            (PyObject * self, PyObject *value, void *Py_UNUSED(closure)), (NodeObject *)self,
            value != NULL && is_node(value, state_of(self)) ? (NodeObject *)value : NULL) {
    if (value == NULL) {
        PyErr_SetString(PyExc_TypeError, "cannot delete the tag");
        return -1;
    }
    if (!PyUnicode_Check(value)) {
        PyErr_Format(PyExc_TypeError, "tag must be a str, not %.80s", Py_TYPE(value)->tp_name);
        return -1;
    }
    if (th_validate_markup_name(value, 0) < 0) {
        return -1;
    }
    th_node *node = ((NodeObject *)self)->node;
    th_tree *tree = tree_of(self);
    int xml = th_tree_is_xml(tree);
    uint16_t atom;
    Py_UCS4 *points;
    if (tag_spelling(value, xml, !xml && node->ns != TH_NS_HTML, &atom, &points) < 0) { /* GCOVR_EXCL_BR_LINE */
        return -1; /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int html = !xml && node->ns == TH_NS_HTML;
    if (html && (node->atom == TH_TAG_TEMPLATE) != (atom == TH_TAG_TEMPLATE)) {
        PyMem_Free(points);
        PyErr_SetString(PyExc_ValueError, "cannot rename an element to or from template");
        return -1;
    }
    int failed;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    failed = th_node_rename(tree, node, points, PyUnicode_GET_LENGTH(value), atom) < 0;
    Py_END_CRITICAL_SECTION();
    PyMem_Free(points);
    if (failed) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    handle_drop_index(((NodeObject *)self)->handle);
    return 0;
}

TH_NODE_API(static, PyObject *, element_set_text_method, (PyObject * self, PyObject *value), (self, value),
            (PyObject * self, PyObject *value), (NodeObject *)self,
            value != NULL && is_node(value, state_of(self)) ? (NodeObject *)value : NULL) {
    if (element_set_text(self, value, NULL) < 0) {
        return NULL;
    }
    Py_RETURN_NONE;
}

/* The four DOM insertAdjacentHTML positions, also the splice mode for set_inner_html
   (which clears the element first, then inserts as for "beforeend"). */
enum th_adjacency { TH_ADJ_BEFOREBEGIN, TH_ADJ_AFTERBEGIN, TH_ADJ_BEFOREEND, TH_ADJ_AFTEREND };

/* Map a position string to its enum case-insensitively (the DOM keywords are ASCII
   case-insensitive), or -1 with a ValueError naming the offending value. */
static int resolve_adjacency(PyObject *position, enum th_adjacency *out) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(position);
    Py_UCS4 *points = PyUnicode_AsUCS4Copy(position);
    if (points == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int rc = 0;
    if (ucs4_iequals_ascii(points, len, "beforebegin")) {
        *out = TH_ADJ_BEFOREBEGIN;
    } else if (ucs4_iequals_ascii(points, len, "afterbegin")) {
        *out = TH_ADJ_AFTERBEGIN;
    } else if (ucs4_iequals_ascii(points, len, "beforeend")) {
        *out = TH_ADJ_BEFOREEND;
    } else if (ucs4_iequals_ascii(points, len, "afterend")) {
        *out = TH_ADJ_AFTEREND;
    } else {
        PyErr_Format(PyExc_ValueError,
                     "position must be 'beforebegin', 'afterbegin', 'beforeend', or 'afterend', not %R", position);
        rc = -1;
    }
    PyMem_Free(points);
    return rc;
}

/* Collect possible prefixes in one pass, including those on the context tag used as the wrapper.
   A colon in ordinary text can add a redundant declaration but cannot change a name's binding. */
static int xml_fragment_prefixes(PyObject *names, PyObject *source) {
    Py_ssize_t start = 0;
    for (Py_ssize_t at = 0; at < PyUnicode_GET_LENGTH(source); at++) {
        Py_UCS4 ch = PyUnicode_READ_CHAR(source, at);
        if (ch == ':') {
            if (at > start && is_name_start(PyUnicode_READ_CHAR(source, start))) {
                PyObject *prefix = PyUnicode_Substring(source, start, at);
                PyObject *name = prefix == NULL ? NULL : th_str_format("xmlns:%U", prefix); /* GCOVR_EXCL_BR_LINE */
                Py_XDECREF(prefix);
                if (name == NULL || PyDict_SetItem(names, name, Py_None) < 0) { /* GCOVR_EXCL_BR_LINE: OOM */
                    Py_XDECREF(name);                                           /* GCOVR_EXCL_LINE: OOM */
                    return -1;                                                  /* GCOVR_EXCL_LINE: OOM */
                }
                Py_DECREF(name);
            }
            start = at + 1;
        } else if (!is_name_char(ch)) {
            start = at + 1;
        }
    }
    return 0;
}

/* Whether an attribute name declares a namespace: xmlns, or xmlns:prefix. */
static int is_xmlns_name(const char *name, Py_ssize_t name_len) {
    if (name_len < 5 || memcmp(name, "xmlns", 5) != 0) {
        return 0;
    }
    return name_len == 5 || (name_len > 6 && name[5] == ':');
}

/* Scan scope's attributes for declarations of keys still mapped to None. Returns how many it resolved, or -1 with an
   exception on allocation failure. */
static Py_ssize_t scan_scope_declarations(th_tree *tree, th_node *scope, PyObject *declarations) {
    Py_ssize_t resolved = 0;
    for (Py_ssize_t index = 0; index < scope->attr_count; index++) {
        TH_WORK_STEP();
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, scope->attrs[index].name_atom, &name_len);
        if (!is_xmlns_name(name, name_len)) {
            continue;
        }
        PyObject *key = PyUnicode_DecodeUTF8(name, name_len, "surrogatepass");
        PyObject *seen = key == NULL ? NULL : PyDict_GetItemWithError(declarations, key); /* GCOVR_EXCL_BR_LINE */
        PyObject *value = seen == Py_None ? attr_value_obj(&scope->attrs[index]) : NULL;
        /* allocation failure cannot be forced from a test */
        int failed = key == NULL || (seen == NULL && PyErr_Occurred()) ||               /* GCOVR_EXCL_BR_LINE */
                     (seen == Py_None &&                                                /* GCOVR_EXCL_BR_LINE */
                      (value == NULL || PyDict_SetItem(declarations, key, value) < 0)); /* GCOVR_EXCL_BR_LINE */
        Py_XDECREF(key);
        Py_XDECREF(value);
        if (failed) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        resolved += seen == Py_None;
    }
    return resolved;
}

/* Look up each of the count names in pending that is still mapped to None on scope, and compact pending to the ones
   scope does not declare. Returns how many it resolved, or -1 with an exception on allocation failure. */
static Py_ssize_t find_scope_declarations(th_tree *tree, th_node *scope, PyObject *declarations, PyObject **pending,
                                          Py_ssize_t *count) {
    Py_ssize_t resolved = 0;
    Py_ssize_t kept = 0;
    for (Py_ssize_t at = 0; at < *count; at++) {
        PyObject *key = pending[at];
        if (PyDict_GetItemWithError(declarations, key) != Py_None) {
            continue;
        }
        TH_WORK_STEP();
        Py_ssize_t len;
        const char *name = PyUnicode_AsUTF8AndSize(key, &len);
        if (name == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        Py_ssize_t index = th_node_attr_find(tree, scope, name, len);
        if (index < 0) {
            pending[kept++] = key;
            continue;
        }
        PyObject *value = attr_value_obj(&scope->attrs[index]);
        if (value == NULL || PyDict_SetItem(declarations, key, value) < 0) { /* GCOVR_EXCL_BR_LINE: OOM */
            Py_XDECREF(value);                                               /* GCOVR_EXCL_LINE: OOM */
            return -1;                                                       /* GCOVR_EXCL_LINE: OOM */
        }
        Py_DECREF(value);
        resolved++;
    }
    *count = kept;
    return resolved;
}

/* Give each declarations key still mapped to None the value of its nearest declaration at or above context. An
   element with no more attributes than names left unresolved is scanned, otherwise each unresolved name is looked up,
   so an element costs the smaller of the two: neither declarations the fragment does not use nor colons in its text
   make one call scale with their product. Returns 0, or -1 with an exception on allocation failure. */
static int xml_resolve_declarations(th_tree *tree, th_node *context, PyObject *declarations) {
    Py_ssize_t remaining = PyDict_GET_SIZE(declarations);
    PyObject **pending = PyMem_New(PyObject *, remaining); /* GCOVR_EXCL_BR_LINE: size-overflow guard */
    if (pending == NULL) {                                 /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();                                  /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;                                         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t count = 0;
    Py_ssize_t position = 0;
    PyObject *key;
    while (PyDict_Next(declarations, &position, &key, NULL)) {
        pending[count++] = key;
    }
    for (th_node *scope = context; remaining > 0 && scope != NULL && scope->type == TH_NODE_ELEMENT;
         scope = scope->parent) {
        TH_WORK_STEP();
        /* an element an HTML parse made declares nothing */
        Py_ssize_t resolved = scope->html_attrs ? 0
                              : scope->attr_count <= remaining
                                  ? scan_scope_declarations(tree, scope, declarations)
                                  : find_scope_declarations(tree, scope, declarations, pending, &count);
        if (resolved < 0) {      /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(pending); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;           /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        remaining -= resolved;
    }
    PyMem_Free(pending);
    return 0;
}

/* value escaped for a double-quoted XML attribute: the three characters it cannot hold become references. NULL with
   an exception on allocation failure. */
static PyObject *escape_attribute_value(PyObject *value) {
    static const char *const replacements[][2] = {{"&", "&amp;"}, {"<", "&lt;"}, {"\"", "&quot;"}};
    PyObject *escaped = Py_NewRef(value);
    for (size_t index = 0; index < sizeof(replacements) / sizeof(replacements[0]); index++) {
        Py_SETREF(escaped,
                  PyObject_CallMethod(escaped, "replace", "ss", replacements[index][0], replacements[index][1]));
        if (escaped == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    return escaped;
}

/* The wrapped source for the XML fragment parse: html inside a start and end tag named like the context element,
   the start tag carrying the xmlns declarations in scope, so prefixes and the default namespace resolve as they would
   inside the context. *start_len receives the start tag's length, for shifting error columns. NULL with an exception
   on allocation failure. */
static PyObject *xml_fragment_source(PyObject *self, th_node *context, PyObject *html, Py_ssize_t *start_len) {
    PyObject *tag = ucs4_to_str(context->text, context->text_len);
    PyObject *declarations = Py_BuildValue("{sO}", "xmlns", Py_None);
    /* GCOVR_EXCL_START: allocation failure */
    if (tag == NULL || declarations == NULL || xml_fragment_prefixes(declarations, tag) < 0 ||
        xml_fragment_prefixes(declarations, html) < 0) {
        Py_XDECREF(declarations);
        Py_XDECREF(tag);
        return NULL;
    }
    /* GCOVR_EXCL_STOP */
    int failed;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    failed = xml_resolve_declarations(tree_of(self), context, declarations);
    Py_END_CRITICAL_SECTION();
    if (failed < 0) {            /* GCOVR_EXCL_BR_LINE: allocation failure */
        Py_DECREF(declarations); /* GCOVR_EXCL_LINE: OOM */
        Py_DECREF(tag);          /* GCOVR_EXCL_LINE: OOM */
        return NULL;             /* GCOVR_EXCL_LINE: OOM */
    }
    PyObject *parts = Py_BuildValue("[sO]", "<", tag);
    PyObject *name;
    PyObject *value;
    Py_ssize_t position = 0;
    while (parts != NULL && PyDict_Next(declarations, &position, &name, &value)) { /* GCOVR_EXCL_BR_LINE: OOM */
        if (value == Py_None) {
            continue;
        }
        PyObject *escaped = escape_attribute_value(value);
        if (escaped == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_CLEAR(parts);   /* GCOVR_EXCL_LINE: allocation-failure path */
            break;             /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *declaration = th_str_format(" %U=\"%U\"", name, escaped);
        Py_DECREF(escaped);
        if (declaration == NULL || PyList_Append(parts, declaration) < 0) { /* GCOVR_EXCL_BR_LINE: OOM only */
            Py_CLEAR(parts);                                                /* GCOVR_EXCL_LINE: OOM path */
        } /* GCOVR_EXCL_LINE */
        Py_XDECREF(declaration);
    }
    Py_DECREF(declarations);
    PyObject *empty = PyUnicode_FromString("");
    PyObject *start = parts == NULL || empty == NULL ? NULL : PyUnicode_Join(empty, parts); /* GCOVR_EXCL_BR_LINE */
    Py_XDECREF(empty);
    Py_XDECREF(parts);
    if (start == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_XDECREF(tag); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    *start_len = PyUnicode_GET_LENGTH(start) + 1;
    PyObject *source = th_str_format("%U>%U</%U>", start, html, tag);
    Py_DECREF(start);
    Py_DECREF(tag);
    return source;
}

/* The HTML standard's XML fragment parsing algorithm, used for a context element in an XML document: html is parsed
   as XML inside the wrapper xml_fragment_source builds, and the wrapper's children become the fragment's top-level
   nodes. A well-formedness error raises the parse error parse_xml raises, with a first-line column counted from the
   start of html. *keep_alive receives the source the fragment's text borrows; the caller releases it after the
   splice. */
static th_tree *parse_xml_fragment_in_context(PyObject *self, th_node *context, PyObject *html, PyObject **keep_alive) {
    Py_ssize_t start_len;
    PyObject *source = xml_fragment_source(self, context, html, &start_len);
    if (source == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_tree *fragment = th_tree_parse_xml(PyUnicode_KIND(source), PyUnicode_DATA(source), PyUnicode_GET_LENGTH(source));
    if (fragment == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(source);  /* GCOVR_EXCL_LINE: allocation-failure path */
        PyErr_NoMemory();   /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (raise_xml_fragment_error(state_of(self), fragment, start_len) < 0) {
        Py_DECREF(source);
        return NULL;
    }
    th_node *document = th_tree_document(fragment);
    th_node *wrapper = document->first_child;
    while (wrapper->first_child != NULL) {
        th_node *child = wrapper->first_child;
        th_node_remove(child);
        th_node_insert_before(document, child, wrapper);
    }
    th_node_remove(wrapper);
    *keep_alive = source;
    return fragment;
}

/* Parse html as a fragment in the context element's own context, so its content
   model and namespace drive the parse exactly as the DOM innerHTML setter requires
   (the context name is the tag, prefixed "svg "/"math " for a foreign element). The
   parse only borrows html and never touches the live tree, so it runs before the
   per-tree lock is taken and never holds a structural pointer across it. The caller
   owns the returned tree (free it with th_tree_free) and any *keep_alive the XML path
   sets. NULL with an exception set on a non-encodable (lone-surrogate) tag name, an XML
   well-formedness error, or an allocation failure. */
static th_tree *parse_fragment_in_context(PyObject *self, th_node *context, PyObject *html, PyObject **keep_alive) {
    if (th_tree_is_xml(tree_of(self))) {
        return parse_xml_fragment_in_context(self, context, html, keep_alive);
    }
    int scripting = th_tree_scripting(tree_of(self));
    PyObject *tag = ucs4_to_str(context->text, context->text_len);
    if (tag == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t tag_len;
    const char *tag_utf8 = PyUnicode_AsUTF8AndSize(tag, &tag_len);
    if (tag_utf8 == NULL) { /* a lone-surrogate tag name has no UTF-8 form */
        Py_DECREF(tag);
        return NULL;
    }
    const char *prefix = context->ns == TH_NS_SVG ? "svg " : context->ns == TH_NS_MATHML ? "math " : "";
    Py_ssize_t prefix_len = (Py_ssize_t)strlen(prefix);
    Py_ssize_t name_len = prefix_len + tag_len;
    char *name = PyMem_Malloc((size_t)name_len + 1);
    if (name == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(tag);   /* GCOVR_EXCL_LINE: allocation-failure path */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    memcpy(name, prefix, (size_t)prefix_len);
    memcpy(name + prefix_len, tag_utf8, (size_t)tag_len);
    name[name_len] = '\0';
    Py_DECREF(tag);
    int html_integration, in_form;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle); /* a concurrent setAttribute can rewrite the encoding */
    html_integration = th_annotation_xml_is_html(context);
    in_form = th_context_in_form(context);
    Py_END_CRITICAL_SECTION();
    th_tree *fragment =
        th_tree_parse_fragment_ex(PyUnicode_KIND(html), PyUnicode_DATA(html), PyUnicode_GET_LENGTH(html), name,
                                  name_len, 0, 0, scripting, 0, html_integration, in_form);
    PyMem_Free(name);
    if (fragment == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory();   /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return fragment;
}

/* Copy each top-level node of a parsed fragment into dest in document order and link
   it relative to target per position; parent is target's parent (read by the caller
   before the lock, used only by the sibling positions). The caller holds the per-tree
   lock and fragment is a private detached tree no other thread can see, so iterating
   its child pointers and copying are a pure-C pass that no concurrent mutation can
   tear. Returns 0, or -1 on a copy allocation failure (no exception set). */
static int splice_fragment(th_tree *dest, th_tree *fragment, th_node *parent, th_node *target,
                           enum th_adjacency position) {
    th_node *first_ref = position == TH_ADJ_AFTERBEGIN ? target->first_child : NULL;
    th_node *cursor = target;
    th_copy_memo memo = {0}; /* one for all the top-level nodes, so attribute values they share are copied once */
    for (th_node *child = th_tree_document(fragment)->first_child; child != NULL;) {
        th_node *next = child->next_sibling;
        th_node *copy = th_tree_copy_node_sharing(dest, fragment, child, &memo);
        if (copy == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            th_copy_memo_free(&memo); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        switch (position) { /* GCOVR_EXCL_BR_LINE: the enum is exhaustive; the implicit default is unreachable */
        case TH_ADJ_BEFOREBEGIN:
            th_node_insert_before_observed(dest, parent, copy, target);
            break;
        case TH_ADJ_AFTERBEGIN:
            th_node_insert_before_observed(dest, target, copy, first_ref);
            break;
        case TH_ADJ_BEFOREEND:
            th_node_append_child_observed(dest, target, copy);
            break;
        case TH_ADJ_AFTEREND:
            th_node_insert_before_observed(dest, parent, copy, cursor->next_sibling);
            cursor = copy;
            break;
        }
        child = next;
    }
    th_copy_memo_free(&memo);
    return 0;
}

TH_NODE_API(static, PyObject *, element_set_inner_html, (PyObject * self, PyObject *html), (self, html),
            (PyObject * self, PyObject *html), (NodeObject *)self,
            html != NULL && is_node(html, state_of(self)) ? (NodeObject *)html : NULL) {
    if (!PyUnicode_Check(html)) {
        PyErr_SetString(PyExc_TypeError, "html must be a str");
        return NULL;
    }
    th_node *node = ((NodeObject *)self)->node;
    PyObject *keep_alive = NULL;
    th_tree *fragment = parse_fragment_in_context(self, node, html, &keep_alive);
    if (fragment == NULL) {
        return NULL;
    }
    th_tree *dest = tree_of(self);
    th_node *const edited[] = {node, th_tree_document(fragment)};
    int error;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    handle_drop_index_edit(((NodeObject *)self)->handle, NULL, edited, 2);
    while (node->first_child != NULL) {
        th_node_remove_observed(dest, node->first_child);
    }
    error = splice_fragment(dest, fragment, NULL, node, TH_ADJ_BEFOREEND);
    Py_END_CRITICAL_SECTION();
    th_tree_free(fragment);
    Py_XDECREF(keep_alive);
    if (error) {                 /* GCOVR_EXCL_BR_LINE: splice only fails on a copy allocation failure */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_RETURN_NONE;
}

TH_NODE_API(static, PyObject *, element_insert_adjacent_html, (PyObject * self, PyObject *args), (self, args),
            (PyObject * self, PyObject *args), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    PyObject *position;
    PyObject *html;
    if (!PyArg_ParseTuple(args, "UU:insert_adjacent_html", &position, &html)) {
        return NULL;
    }
    enum th_adjacency position_kind;
    if (resolve_adjacency(position, &position_kind) < 0) {
        return NULL;
    }
    th_node *node = ((NodeObject *)self)->node;
    th_node *parent = NULL;
    th_node *context = node;
    if (position_kind == TH_ADJ_BEFOREBEGIN || position_kind == TH_ADJ_AFTEREND) {
        parent = node->parent;
        if (parent == NULL || parent->type == TH_NODE_DOCUMENT) {
            PyErr_SetString(PyExc_ValueError, "'beforebegin' and 'afterend' need an element parent to insert beside");
            return NULL;
        }
        context = parent;
    }
    PyObject *keep_alive = NULL;
    th_tree *fragment = parse_fragment_in_context(self, context, html, &keep_alive);
    if (fragment == NULL) {
        return NULL;
    }
    th_tree *dest = tree_of(self);
    th_node *incoming = th_tree_document(fragment);
    int error;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    handle_drop_index_edit(((NodeObject *)self)->handle, context, &incoming, 1);
    error = splice_fragment(dest, fragment, parent, node, position_kind);
    Py_END_CRITICAL_SECTION();
    th_tree_free(fragment);
    Py_XDECREF(keep_alive);
    if (error) {                 /* GCOVR_EXCL_BR_LINE: splice only fails on a copy allocation failure */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_RETURN_NONE;
}

/* Link the builder's children into element, a fresh one with no other reference: a str becomes a Text node made
   straight in the element's tree, and a node is appended as append() would. Every node is type-checked first, so a bad
   argument fails before any node leaves its tree. */
static int build_link_children(module_state *state, PyObject *element, PyObject *const *parts, Py_ssize_t count) {
    for (Py_ssize_t index = 0; index < count; index++) {
        PyObject *part = parts[index];
        if (PyUnicode_Check(part)) {
            continue;
        }
        if (!PyObject_TypeCheck(part, (PyTypeObject *)state->node_type)) {
            PyErr_SetString(PyExc_TypeError, "child must be a node");
            return -1;
        }
        if (PyObject_TypeCheck(part, (PyTypeObject *)state->document_type)) {
            PyErr_SetString(PyExc_TypeError, "a Document cannot be inserted as a child");
            return -1;
        }
    }
    NodeObject *self = (NodeObject *)element;
    int error = 0;
    Py_BEGIN_CRITICAL_SECTION(self->handle);
    for (Py_ssize_t index = 0; !error && index < count; index++) {
        PyObject *part = parts[index];
        if (PyUnicode_Check(part)) {
            th_tree *tree = tree_of(element);
            th_node *text = th_tree_make_text_str(tree, part);
            if (text == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
                error = 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
                break;            /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            handle_drop_index_edit(self->handle, self->node, &text, 1);
            th_node_append_child_observed(tree, self->node, text);
        } else if (is_fragment_arg(state, part)) {
            PyObject *list = PyList_New(1);
            if (list == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                error = 1;      /* GCOVR_EXCL_LINE: allocation-failure path */
                break;          /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            PyList_SET_ITEM(list, 0, Py_NewRef(part));
            error = append_gathered(element, self->node, list) < 0;
            Py_DECREF(list);
        } else {
            error = append_one(element, self->node, part) < 0;
        }
    }
    Py_END_CRITICAL_SECTION();
    return error ? -1 : 0;
}

/* Build tag from the builder arguments in parts: a leading mapping (by mapping_type) sets the attributes; every other
   part is a child, a str becoming a Text node, a node passing through, and a mapping past the first position a
   TypeError. */
static PyObject *build_tagged(module_state *state, PyObject *tag, PyObject *mapping_type, PyObject *const *parts,
                              Py_ssize_t count, int xml) {
    if (!PyUnicode_Check(tag)) {
        PyErr_Format(PyExc_TypeError, "tag must be a str, not %.80s", Py_TYPE(tag)->tp_name);
        return NULL;
    }
    PyObject *attrs = NULL;
    Py_ssize_t first = 0;
    if (count > 0) {
        int leading = is_builder_mapping(state, parts[0], mapping_type);
        if (leading < 0) {
            return NULL;
        }
        if (leading) {
            attrs = parts[0];
            first = 1;
        }
    }
    for (Py_ssize_t index = first; index < count; index++) {
        if (PyUnicode_Check(parts[index])) {
            continue;
        }
        int late_mapping = is_builder_mapping(state, parts[index], mapping_type);
        if (late_mapping < 0) { /* the shape test itself failed */
            return NULL;
        }
        if (late_mapping) {
            PyErr_SetString(PyExc_TypeError,
                            "a mapping argument sets attributes and must come first, before any child");
            return NULL;
        }
    }
    if (th_validate_markup_name(tag, 0) < 0) {
        return NULL;
    }
    PyObject *element = make_element((PyTypeObject *)state->element_type, tag, attrs, xml, 0);
    if (element == NULL) {
        return NULL;
    }
    if (!xml) { /* built: its xmlns attributes declare once it is in an XML tree, as an XML tree's element's do */
        th_node_note_html_attrs(tree_of(element), ((NodeObject *)element)->node);
    }
    if (count == first) {
        return element;
    }
    uint16_t atom = ((NodeObject *)element)->node->atom;
    /* the fragment serializer writes `frame` without children too, though the parser keeps it an ordinary element */
    if (atom == TH_TAG_FRAME || th_tag_is_void(atom)) {
        PyErr_Format(PyExc_ValueError, "void element %R cannot have children", tag);
        Py_DECREF(element);
        return NULL;
    }
    if (build_link_children(state, element, parts + first, count - first) < 0) {
        Py_DECREF(element);
        return NULL;
    }
    return element;
}

/* build_element(tag, mapping_type, xml, *parts) -> Element: the turbohtml.build call form, E(tag, *parts).
   `mapping_type` is collections.abc.Mapping. */
PyObject *turbohtml_build_element(PyObject *module, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs < 3) {
        PyErr_Format(PyExc_TypeError, "build_element() takes at least 3 arguments (%zd given)", nargs);
        return NULL;
    }
    return build_tagged(PyModule_GetState(module), args[0], args[1], args + 3, nargs - 3, args[2] == Py_True);
}

/* What E.<tag> returns: a callable building tag from its arguments as build_element() does. */
typedef struct {
    PyObject_HEAD PyObject *tag;
    int xml;
} TagFactoryObject;

static PyObject *tag_factory_new(PyTypeObject *type, PyObject *args, PyObject *kwds) {
    PyObject *tag;
    int xml = 0;
    if (kwds != NULL && PyDict_GET_SIZE(kwds) > 0) {
        PyErr_SetString(PyExc_TypeError, "TagFactory() takes no keyword arguments");
        return NULL;
    }
    if (!PyArg_ParseTuple(args, "U|p:TagFactory", &tag, &xml)) {
        return NULL;
    }
    TagFactoryObject *self = (TagFactoryObject *)type->tp_alloc(type, 0);
    if (self == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    self->tag = Py_NewRef(tag);
    self->xml = xml;
    return (PyObject *)self;
}

static void tag_factory_dealloc(PyObject *self) {
    PyTypeObject *type = Py_TYPE(self);
    Py_DECREF(((TagFactoryObject *)self)->tag);
    type->tp_free(self);
    Py_DECREF(type);
}

static PyObject *tag_factory_call(PyObject *self, PyObject *args, PyObject *kwds) {
    TagFactoryObject *factory = (TagFactoryObject *)self;
    if (kwds != NULL && PyDict_GET_SIZE(kwds) > 0) {
        PyErr_Format(PyExc_TypeError, "E.%U() takes no keyword arguments", factory->tag);
        return NULL;
    }
    module_state *state = state_of(self);
    return build_tagged(state, factory->tag, state->mapping_abc, ((PyTupleObject *)args)->ob_item,
                        PyTuple_GET_SIZE(args), factory->xml);
}

static PyObject *tag_factory_reduce(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    TagFactoryObject *factory = (TagFactoryObject *)self;
    return factory->xml ? Py_BuildValue("O(OO)", Py_TYPE(self), factory->tag, Py_True)
                        : Py_BuildValue("O(O)", Py_TYPE(self), factory->tag);
}

static PyObject *tag_factory_repr(PyObject *self) {
    TagFactoryObject *factory = (TagFactoryObject *)self;
    return th_str_format(factory->xml ? "ElementMaker(xml=True).%U" : "E.%U", factory->tag);
}

static PyMethodDef tag_factory_methods[] = {
    {"__reduce__", tag_factory_reduce, METH_NOARGS, NULL},
    {NULL, NULL, 0, NULL},
};

static PyType_Slot tag_factory_slots[] = {
    {Py_tp_new, tag_factory_new},   {Py_tp_dealloc, tag_factory_dealloc}, {Py_tp_call, tag_factory_call},
    {Py_tp_repr, tag_factory_repr}, {Py_tp_methods, tag_factory_methods}, {0, NULL},
};

PyType_Spec tag_factory_spec = {
    .name = "turbohtml._html.TagFactory",
    .basicsize = sizeof(TagFactoryObject),
    .flags = Py_TPFLAGS_DEFAULT,
    .slots = tag_factory_slots,
};

typedef struct {
    PyObject_HEAD int xml;
} TagMakerObject;

static PyObject *tag_maker_new(PyTypeObject *type, PyObject *Py_UNUSED(args), PyObject *kwds) {
    TagMakerObject *self = (TagMakerObject *)type->tp_alloc(type, 0);
    if (self == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* Unpickling calls __new__ without __init__. */
    self->xml = kwds != NULL && PyDict_GetItemString(kwds, "__xml__") == Py_True;
    return (PyObject *)self;
}

static int tag_maker_init(PyObject *self, PyObject *args, PyObject *kwds) {
    static char *keywords[] = {"xml", NULL};
    PyObject *xml = Py_False;
    if (!PyArg_ParseTupleAndKeywords(args, kwds, "|$O!:ElementMaker", keywords, &PyBool_Type, &xml)) {
        return -1;
    }
    Py_BEGIN_CRITICAL_SECTION(self);
    ((TagMakerObject *)self)->xml = xml == Py_True;
    Py_END_CRITICAL_SECTION();
    return 0;
}

static int tag_maker_mode(PyObject *self) {
    int xml;
    Py_BEGIN_CRITICAL_SECTION(self);
    xml = ((TagMakerObject *)self)->xml;
    Py_END_CRITICAL_SECTION();
    return xml;
}

static PyObject *tag_maker_xml(PyObject *self, void *Py_UNUSED(closure)) {
    return PyBool_FromLong(tag_maker_mode(self));
}

static PyObject *tag_maker_newargs(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    return tag_maker_mode(self) ? Py_BuildValue("(){s:O}", "__xml__", Py_True) : Py_BuildValue("(){}");
}

/* The base of turbohtml.build.ElementMaker: an attribute the normal lookup does not find names a tag, and reading it
   returns that tag's factory. The lookup runs first, so what a subclass or an instance defines wins, and a dunder name
   stays an AttributeError so the copy and pickle protocols are not hijacked. A Python __getattr__ would do the same,
   but its frame costs more than building the element it names. */
static PyObject *tag_maker_getattro(PyObject *self, PyObject *name) {
#ifdef PYPY_VERSION
    PyObject *found = PyObject_GenericGetAttr(self, name);
    if (found != NULL || !PyErr_ExceptionMatches(PyExc_AttributeError)) {
        return found;
    }
    PyErr_Clear();
#else
    PyObject *found = _PyObject_GenericGetAttrWithDict(self, name, NULL, 1);
    if (found != NULL || PyErr_Occurred()) {
        return found;
    }
#endif
    Py_ssize_t len = PyUnicode_GET_LENGTH(name); /* the lookup above rejects a name that is not a str */
    if (len >= 2 && PyUnicode_READ_CHAR(name, 0) == '_' && PyUnicode_READ_CHAR(name, 1) == '_' &&
        PyUnicode_READ_CHAR(name, len - 2) == '_' && PyUnicode_READ_CHAR(name, len - 1) == '_') {
        PyErr_SetObject(PyExc_AttributeError, name);
        return NULL;
    }
    PyObject *module = PyType_GetModuleByDef(Py_TYPE(self), &htmlmodule);
    if (module == NULL) { /* GCOVR_EXCL_BR_LINE: every instance's type derives from TagMaker */
        return NULL;      /* GCOVR_EXCL_LINE: unreachable */
    }
    PyTypeObject *type = (PyTypeObject *)((module_state *)PyModule_GetState(module))->tag_factory_type;
    TagFactoryObject *factory = (TagFactoryObject *)type->tp_alloc(type, 0);
    if (factory == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    factory->tag = Py_NewRef(name);
    factory->xml = tag_maker_mode(self);
    return (PyObject *)factory;
}

static PyGetSetDef tag_maker_getsets[] = {
    {"__xml__", tag_maker_xml, NULL, NULL, NULL},
    {NULL, NULL, NULL, NULL, NULL},
};

static PyMethodDef tag_maker_methods[] = {
    {"__getnewargs_ex__", tag_maker_newargs, METH_NOARGS, NULL},
    {NULL, NULL, 0, NULL},
};

static PyType_Slot tag_maker_slots[] = {
    {Py_tp_getattro, tag_maker_getattro}, {Py_tp_new, tag_maker_new},         {Py_tp_init, tag_maker_init},
    {Py_tp_getset, tag_maker_getsets},    {Py_tp_methods, tag_maker_methods}, {0, NULL},
};

PyType_Spec tag_maker_spec = {
    .name = "turbohtml._html.TagMaker",
    .basicsize = sizeof(TagMakerObject),
    .flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_BASETYPE,
    .slots = tag_maker_slots,
};
