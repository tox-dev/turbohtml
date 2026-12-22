/* RELAX NG simplification steps 4.5 to 4.7: resolve each include and externalRef href against the element's base URI,
   read the referenced schema through the shared resource policy, and graft it into the schema tree, so the compiler
   sees one grammar. Included once into validate/schema.c after relaxng.h; every definition is static. */

#ifndef TURBOHTML_VALIDATE_RELAXNG_RESOURCES_H
#define TURBOHTML_VALIDATE_RELAXNG_RESOURCES_H

#include "core/resource.h"

typedef struct {
    th_schema *schema;
    th_resource_policy policy;
    PyObject *urljoin;
    PyObject *active; /* resolved paths of the documents being loaded, outermost first, for the 4.6/4.7 loop check */
    PyObject *bases;  /* node address to (parent base URI, base URI), for each xml:base rng_base_uri has joined */
    int64_t unicode_base_budget;
} rng_loader;

typedef struct {
    th_node **items;
    Py_ssize_t len;
    size_t cap;
} rng_nodes;

static PyObject *rng_str(const Py_UCS4 *data, Py_ssize_t len) {
    return PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, data, len);
}

static int rng_collect_references(th_schema *schema, th_node *root, rng_nodes *out) {
    for (th_node *node = root; node != NULL; node = schema_walk_next(root, node)) {
        if (node->type != TH_NODE_ELEMENT || !rng_is_reference(schema, node)) {
            continue;
        }
        if (out->len == (Py_ssize_t)out->cap) {
            size_t capacity;
            size_t bytes;
            /* GCOVR_EXCL_BR_START: a schema tree cannot hold enough references to overflow size_t. */
            if (!th_grow_cap((size_t)out->len + 1, out->cap, 8, sizeof(th_node *), &capacity, &bytes)) {
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
                return -1;        /* GCOVR_EXCL_LINE */
            }
            /* GCOVR_EXCL_BR_STOP */
            th_node **grown = PyMem_Realloc(out->items, bytes);
            if (grown == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
                return -1;        /* GCOVR_EXCL_LINE */
            }
            out->items = grown;
            out->cap = capacity;
        }
        out->items[out->len++] = node;
    }
    return 0;
}

/* Every reference below an xml:base joins its href onto that base, and urljoin reads all of the base, so a base as long
   as the schema (a long query, or empty path segments that urljoin keeps) makes the references quadratic in the schema.
   File URIs are far shorter. */
#define RNG_BASE_URI_LIMIT 8192
#define RNG_UNICODE_BASE_PER_CHAR INT64_C(32)

/* An upper bound on the length of the authority urlsplit reads from `uri`: the text after the first '/' when a second
   '/' follows it, up to the next '/', '?' or '#'. A scheme holds no '/', so that is where urlsplit finds "//". urlsplit
   drops tabs and newlines before it splits, and urljoin hands back a URI with another scheme as written, so they are
   skipped here too. */
static Py_ssize_t rng_uri_authority_len(PyObject *uri) {
    const int kind = PyUnicode_KIND(uri);
    const void *data = PyUnicode_DATA(uri);
    const Py_ssize_t len = PyUnicode_GET_LENGTH(uri);
    int slashes = 0;
    Py_ssize_t count = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        const Py_UCS4 ch = PyUnicode_READ(kind, data, index);
        if (ch == '\t' || ch == '\n' || ch == '\r') {
            continue;
        }
        if (slashes == 2) {
            if (ch == '/' || ch == '?' || ch == '#') {
                break;
            }
            count++;
        } else if (slashes == 1) {
            if (ch != '/') {
                break;
            }
            slashes = 2;
        } else if (ch == '/') {
            slashes = 1;
        }
    }
    return count;
}

/* `parent_uri` with the xml:base of `node` applied, or NULL with an exception set. Consumes the reference to
   parent_uri. loader->bases keeps each join beside the parent URI it was made onto, so the references below one
   xml:base share a single join. */
static PyObject *rng_join_base(rng_loader *loader, th_node *node, const th_node_attr *base, PyObject *parent_uri) {
    /* the schema tree's arena keeps every node where it is for as long as the loader lives, so the address names it */
    PyObject *key = PyLong_FromVoidPtr(node);
    if (key == NULL) {         /* GCOVR_EXCL_BR_LINE: allocation failure */
        Py_DECREF(parent_uri); /* GCOVR_EXCL_LINE */
        return NULL;           /* GCOVR_EXCL_LINE */
    }
    PyObject *joined = NULL;
    PyObject *known = PyDict_GetItemWithError(loader->bases, key);
    if (known != NULL && PyTuple_GET_ITEM(known, 0) == parent_uri) {
        joined = Py_NewRef(PyTuple_GET_ITEM(known, 1));
    } else if (!PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: an int key lookup cannot raise */
        /* urljoin normalizes the authority of every non-ASCII base again, even when only the path changes. */
        if (!PyUnicode_IS_ASCII(parent_uri)) {
            loader->unicode_base_budget -= rng_uri_authority_len(parent_uri);
            if (loader->unicode_base_budget < 0) {
                Py_DECREF(key);
                Py_DECREF(parent_uri);
                PyErr_SetString(PyExc_ValueError, "RELAX NG xml:base normalization limit exceeded");
                return NULL;
            }
        }
        PyObject *value = rng_str(base->value, base->value_len);
        if (value != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            joined = PyObject_CallFunctionObjArgs(loader->urljoin, parent_uri, value, NULL);
            Py_DECREF(value);
        }
        if (joined != NULL && PyUnicode_GET_LENGTH(joined) > RNG_BASE_URI_LIMIT) {
            PyErr_Format(PyExc_ValueError, "RELAX NG xml:base gives a base URI longer than %d characters",
                         RNG_BASE_URI_LIMIT);
            Py_DECREF(joined);
            joined = NULL;
        }
        if (joined != NULL) {
            PyObject *pair = PyTuple_Pack(2, parent_uri, joined);
            /* GCOVR_EXCL_BR_START: the pair and its dict entry fail only on allocation */
            if (pair == NULL || PyDict_SetItem(loader->bases, key, pair) < 0) {
                /* GCOVR_EXCL_START: the pair and its dict entry fail only on allocation */
                Py_CLEAR(joined); /* GCOVR_EXCL_LINE */
            }
            /* GCOVR_EXCL_STOP */
            /* GCOVR_EXCL_BR_STOP */
            Py_XDECREF(pair);
        }
    }
    Py_DECREF(key);
    Py_DECREF(parent_uri);
    return joined;
}

/* An element on the way to a node that carries an xml:base. */
typedef struct {
    th_node *node;
    const th_node_attr *base;
} rng_base_step;

/* The base URI of node (XML Base 4.2): the document URI with every xml:base from the document element down to node
   applied in turn. A detached subtree, the root of a document just read, ends the walk at its own root. The elements
   on the way that carry an xml:base are gathered bottom up on an explicit stack, then applied top down. */
static PyObject *rng_base_uri(rng_loader *loader, th_node *node, PyObject *document_uri) {
    rng_base_step local[16];
    rng_base_step *steps = local;
    Py_ssize_t count = 0, cap = 16;
    PyObject *uri = NULL;
    for (th_node *walk = node;; walk = walk->parent) {
        const th_node_attr *base = attr_exact(loader->schema->tree, walk, "xml:base", 8);
        if (base != NULL) {
            rng_base_step *grown = walk_reserve(steps, local, count, &cap, sizeof(rng_base_step));
            if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                goto done;       /* GCOVR_EXCL_LINE */
            }
            steps = grown;
            steps[count++] = (rng_base_step){walk, base};
        }
        if (walk->parent == NULL || walk->parent->type != TH_NODE_ELEMENT) {
            break;
        }
    }
    uri = Py_NewRef(document_uri);
    while (count > 0 && uri != NULL) {
        count--;
        uri = rng_join_base(loader, steps[count].node, steps[count].base, uri);
    }
done:
    walk_release(steps, local);
    return uri;
}

static int rng_raise_loop(PyObject *active, PyObject *path) {
    PyObject *chain = PyList_New(0);
    if (chain == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t count = PyList_GET_SIZE(active);
    for (Py_ssize_t index = 0; index <= count; index++) {
        PyObject *part = PyObject_Str(index < count ? PyList_GET_ITEM(active, index) : path);
        if (part == NULL || PyList_Append(chain, part) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            Py_XDECREF(part);                                 /* GCOVR_EXCL_LINE */
            Py_DECREF(chain);                                 /* GCOVR_EXCL_LINE */
            return -1;                                        /* GCOVR_EXCL_LINE */
        }
        Py_DECREF(part);
    }
    PyObject *separator = PyUnicode_FromString(" -> ");
    PyObject *joined = separator == NULL ? NULL : PyUnicode_Join(separator, chain); /* GCOVR_EXCL_BR_LINE: alloc */
    Py_XDECREF(separator);
    Py_DECREF(chain);
    if (joined == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    PyErr_Format(PyExc_ValueError, "circular RELAX NG reference: %U", joined);
    Py_DECREF(joined);
    return -1;
}

/* The pattern elements of the RELAX NG grammar (section 3), the only roots an externalRef may load (4.6). */
static int rng_is_pattern(th_schema *schema, th_node *node) {
    static const char *const patterns[] = {"element",  "attribute",  "group",       "interleave", "choice",
                                           "optional", "zeroOrMore", "oneOrMore",   "list",       "mixed",
                                           "ref",      "parentRef",  "empty",       "text",       "value",
                                           "data",     "notAllowed", "externalRef", "grammar"};
    for (size_t index = 0; index < sizeof(patterns) / sizeof(patterns[0]); index++) {
        if (is_schema_el(schema, node, RNG_NS, patterns[index])) {
            return 1;
        }
    }
    return 0;
}

static int rng_is_overridden(th_schema *schema, th_node *node, const Py_UCS4 *name, Py_ssize_t name_len) {
    if (name == NULL) {
        return is_schema_el(schema, node, RNG_NS, "start");
    }
    if (!is_schema_el(schema, node, RNG_NS, "define")) {
        return 0;
    }
    const th_node_attr *defined = attr_exact(schema->tree, node, "name", 4);
    return defined != NULL && u_eq_u(defined->value, defined->value_len, name, name_len);
}

/* Section 4.7 removes the start components (name NULL) or the defines called name from an included grammar, looking
   through div, and an override that matches nothing is an error. */
static int rng_remove_overridden(th_schema *schema, th_node *container, const Py_UCS4 *name, Py_ssize_t name_len) {
    int found = 0;
    th_node *child = container->first_child;
    while (child != NULL) {
        if (rng_is_overridden(schema, child, name, name_len)) {
            th_node *next = schema_walk_skip(container, child);
            th_node_remove(child);
            found = 1;
            child = next;
        } else if (is_schema_el(schema, child, RNG_NS, "div")) {
            child = schema_walk_next(container, child);
        } else {
            child = schema_walk_skip(container, child);
        }
    }
    return found;
}

static int rng_apply_overrides(th_schema *schema, th_node *overrides, th_node *grammar, PyObject *path) {
    th_node *child = overrides->first_child;
    while (child != NULL) {
        if (is_schema_el(schema, child, RNG_NS, "div")) {
            child = schema_walk_next(overrides, child);
            continue;
        }
        if (is_schema_el(schema, child, RNG_NS, "start")) {
            if (!rng_remove_overridden(schema, grammar, NULL, 0)) {
                PyErr_Format(PyExc_ValueError,
                             "RELAX NG include overrides start, which the included grammar does not define: %S", path);
                return -1;
            }
        } else if (is_schema_el(schema, child, RNG_NS, "define")) {
            const th_node_attr *name = attr_exact(schema->tree, child, "name", 4);
            if (name != NULL && !rng_remove_overridden(schema, grammar, name->value, name->value_len)) {
                char buffer[256];
                PyErr_Format(PyExc_ValueError,
                             "RELAX NG include overrides define '%s', which the included grammar does not define: %S",
                             name_utf8(name->value, name->value_len, buffer, sizeof(buffer)), path);
                return -1;
            }
        }
        child = schema_walk_skip(overrides, child);
    }
    return 0;
}

/* Rename an element to div in its own namespace prefix, the form 4.7 turns an include and its grammar into. */
static int rng_rename_div(th_schema *schema, th_node *node) {
    const Py_UCS4 *local;
    const Py_UCS4 *prefix;
    Py_ssize_t local_len = 0;
    Py_ssize_t prefix_len = 0;
    split_prefix(node->text, node->text_len, &local, &local_len, &prefix, &prefix_len);
    Py_UCS4 tag[256];
    if (prefix_len + 4 > (Py_ssize_t)(sizeof(tag) / sizeof(tag[0]))) {
        PyErr_SetString(PyExc_ValueError, "RELAX NG namespace prefix is too long");
        return -1;
    }
    Py_ssize_t length = 0;
    if (prefix_len > 0) {
        memcpy(tag, prefix, (size_t)prefix_len * sizeof(Py_UCS4));
        tag[prefix_len] = ':';
        length = prefix_len + 1;
    }
    tag[length++] = 'd';
    tag[length++] = 'i';
    tag[length++] = 'v';
    if (th_node_rename(schema->tree, node, tag, length, TH_TAG_UNKNOWN) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
        PyErr_NoMemory();                                                      /* GCOVR_EXCL_LINE */
        return -1;                                                             /* GCOVR_EXCL_LINE */
    }
    return 0;
}

static th_node *rng_resolve_subtree(rng_loader *loader, th_node *top, PyObject *document_uri);

/* Read the document reference names into the schema tree, already resolved and pruned; NULL with an exception set. */
static th_node *rng_read_reference(rng_loader *loader, PyObject *path, int include) {
    th_schema *schema = loader->schema;
    PyObject *text = th_resource_read_text(&loader->policy, path);
    if (text == NULL) {
        return NULL;
    }
    loader->unicode_base_budget += PyUnicode_GET_LENGTH(text) * RNG_UNICODE_BASE_PER_CHAR;
    th_tree *loaded = parse_schema_source(text);
    if (loaded == NULL) {
        Py_DECREF(text);
        return NULL;
    }
    if (th_node_check_max_depth(th_tree_document(loaded), TH_VALIDATE_MAX_DEPTH, "schema compilation") < 0) {
        th_tree_free(loaded);
        Py_DECREF(text);
        return NULL;
    }
    /* loaded's text nodes are spans borrowing text, so text has to stay until the copy has materialized them */
    th_node *copy = th_tree_copy_node(schema->tree, loaded, document_root(loaded));
    th_tree_free(loaded);
    Py_DECREF(text);
    if (copy == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    if (include ? !is_schema_el(schema, copy, RNG_NS, "grammar") : !rng_is_pattern(schema, copy)) {
        PyErr_Format(PyExc_ValueError,
                     include ? "RELAX NG include target is not a grammar: %S"
                             : "RELAX NG externalRef target is not a pattern: %S",
                     path);
        return NULL;
    }
    rng_prune_annotations(schema, copy);
    /* the pruning walk flags attribute children; an externalRef whose whole pattern is one attribute needs this */
    schema->rng_attributes |= is_schema_el(schema, copy, RNG_NS, "attribute");
    PyObject *uri = PyObject_CallMethod(path, "as_uri", NULL);
    if (uri == NULL) { /* GCOVR_EXCL_BR_LINE: a resolved path is absolute, so as_uri cannot fail */
        return NULL;   /* GCOVR_EXCL_LINE */
    }
    if (PyList_Append(loader->active, path) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        Py_DECREF(uri);                            /* GCOVR_EXCL_LINE */
        return NULL;                               /* GCOVR_EXCL_LINE */
    }
    th_node *resolved = NULL;
    /* GCOVR_EXCL_BR_START: reaching the interpreter's C stack limit takes a chain of thousands of files */
    if (Py_EnterRecursiveCall(" while resolving RELAX NG references") == 0) {
        /* GCOVR_EXCL_BR_STOP */
        resolved = rng_resolve_subtree(loader, copy, uri);
        Py_LeaveRecursiveCall();
    }
    Py_DECREF(uri);
    /* The caller discards the stack on failure. Deleting an item requires a clear exception state. */
    if (resolved == NULL) {
        return NULL;
    }
    Py_ssize_t last = PyList_GET_SIZE(loader->active) - 1;
    if (PySequence_DelItem(loader->active, last) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;                                    /* GCOVR_EXCL_LINE */
    }
    return resolved;
}

/* Replace one include or externalRef with the schema its href names; returns the node now standing in its place. */
static th_node *rng_load_reference(rng_loader *loader, th_node *reference, PyObject *document_uri) {
    th_schema *schema = loader->schema;
    int include = is_schema_el(schema, reference, RNG_NS, "include");
    const th_node_attr *href = attr_exact(schema->tree, reference, "href", 4);
    for (Py_ssize_t index = 0; index < href->value_len; index++) {
        if (href->value[index] == '#') { /* 4.5: the href URI reference must not have a fragment identifier */
            PyErr_SetString(PyExc_ValueError, "RELAX NG href must not contain a fragment identifier");
            return NULL;
        }
    }
    PyObject *base = rng_base_uri(loader, reference, document_uri);
    if (base == NULL) {
        return NULL;
    }
    PyObject *href_text = rng_str(href->value, href->value_len);
    if (href_text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        Py_DECREF(base);     /* GCOVR_EXCL_LINE */
        return NULL;         /* GCOVR_EXCL_LINE */
    }
    PyObject *target = PyObject_CallFunctionObjArgs(loader->urljoin, base, href_text, NULL);
    Py_DECREF(href_text);
    Py_DECREF(base);
    if (target == NULL) {
        return NULL;
    }
    PyObject *located = th_resource_path(&loader->policy, target, "href");
    Py_DECREF(target);
    if (located == NULL) {
        return NULL;
    }
    PyObject *path = th_resource_resolve(located);
    if (path == NULL) {     /* GCOVR_EXCL_BR_LINE: Path.resolve fails here only on allocation */
        Py_DECREF(located); /* GCOVR_EXCL_LINE */
        return NULL;        /* GCOVR_EXCL_LINE */
    }
    int confined = th_resource_check_root(&loader->policy, path, located);
    Py_DECREF(located);
    if (confined < 0) {
        Py_DECREF(path);
        return NULL;
    }
    int looping = PySequence_Contains(loader->active, path);
    th_node *copy = looping ? NULL : rng_read_reference(loader, path, include);
    if (looping) {
        rng_raise_loop(loader->active, path);
    } else if (copy != NULL && include) {
        if (rng_apply_overrides(schema, reference, copy, path) < 0) {
            copy = NULL;
        }
    }
    Py_DECREF(path);
    if (copy == NULL) {
        return NULL;
    }
    /* 4.3 gives each document its own datatypeLibrary inheritance, so the graft must not pick up the referrer's */
    if (attr_exact(schema->tree, copy, "datatypeLibrary", 15) == NULL) {
        /* GCOVR_EXCL_BR_START: setting an attribute fails only on allocation */
        if (th_node_attr_set(schema->tree, copy, "datatypeLibrary", 15, EMPTY_UCS4, 0, 1) < 0) {
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return NULL;      /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
    }
    th_tree_note_deepened(schema->tree);
    if (include) {
        if (rng_rename_div(schema, reference) < 0 || rng_rename_div(schema, copy) < 0) {
            return NULL;
        }
        (void)th_node_attr_del(schema->tree, reference, "href", 4);
        th_node_insert_before(reference, copy, reference->first_child);
        return reference;
    }
    const th_node_attr *ns = attr_exact(schema->tree, reference, "ns", 2);
    if (ns != NULL && attr_exact(schema->tree, copy, "ns", 2) == NULL) {
        /* GCOVR_EXCL_BR_START: setting an attribute fails only on allocation */
        if (th_node_attr_set(schema->tree, copy, "ns", 2, ns->value, ns->value_len, 1) < 0) {
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
            return NULL;      /* GCOVR_EXCL_LINE */
        }
        /* GCOVR_EXCL_BR_STOP */
    }
    if (reference->parent != NULL) {
        th_node_insert_before(reference->parent, copy, reference);
        th_node_remove(reference);
    }
    return copy;
}

/* Resolve every reference at or below top; the subtree's root afterwards, which replaces top when top was itself an
   externalRef, or NULL with an exception set. */
static th_node *rng_resolve_subtree(rng_loader *loader, th_node *top, PyObject *document_uri) {
    rng_nodes references = {0};
    if (rng_collect_references(loader->schema, top, &references) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return NULL;                                                    /* GCOVR_EXCL_LINE */
    }
    th_node *root = top;
    for (Py_ssize_t index = 0; index < references.len; index++) {
        th_node *replacement = rng_load_reference(loader, references.items[index], document_uri);
        if (replacement == NULL) {
            root = NULL;
            break;
        }
        if (references.items[index] == top) {
            root = replacement;
        }
    }
    PyMem_Free(references.items);
    return root;
}

/* Graft every referenced schema into the tree before compilation; 0, or -1 with an exception set. */
static int rng_resolve_resources(th_schema *schema, PyObject *base_url, PyObject *include_root) {
    if (!schema->rng_references) {
        return 0;
    }
    if (base_url == Py_None) {
        PyErr_SetString(PyExc_ValueError, "RELAX NG include and externalRef need a base_url to resolve href against");
        return -1;
    }
    rng_loader loader = {.schema = schema,
                         .unicode_base_budget =
                             (1 << 18) + PyUnicode_GET_LENGTH(schema->source) * RNG_UNICODE_BASE_PER_CHAR};
    if (th_resource_policy_init(&loader.policy, "RELAX NG", "include_root", include_root) < 0) {
        return -1;
    }
    PyObject *located = th_resource_path(&loader.policy, base_url, "base_url");
    PyObject *path = located == NULL ? NULL : th_resource_resolve(located);
    Py_XDECREF(located);
    PyObject *uri = path == NULL ? NULL : PyObject_CallMethod(path, "as_uri", NULL);
    int status = -1;
    if (uri != NULL) {
        PyObject *parse = PyImport_ImportModule("urllib.parse");
        loader.urljoin =
            parse == NULL ? NULL : PyObject_GetAttrString(parse, "urljoin"); /* GCOVR_EXCL_BR_LINE: bundled module */
        Py_XDECREF(parse);
        loader.active = PyList_New(0);
        loader.bases = PyDict_New();
        /* GCOVR_EXCL_BR_START: only allocation fails the bundled urllib lookup, the one-item list and the empty dict */
        if (loader.urljoin != NULL && loader.active != NULL && loader.bases != NULL &&
            PyList_Append(loader.active, path) == 0) {
            /* GCOVR_EXCL_BR_STOP */
            th_node *root = rng_resolve_subtree(&loader, schema->root, uri);
            if (root != NULL) {
                schema->root = root;
                status = th_node_check_max_depth(th_tree_document(schema->tree), TH_VALIDATE_MAX_DEPTH,
                                                 "schema compilation");
            }
        }
        Py_XDECREF(loader.bases);
        Py_XDECREF(loader.active);
        Py_XDECREF(loader.urljoin);
        Py_DECREF(uri);
    }
    Py_XDECREF(path);
    th_resource_policy_clear(&loader.policy);
    return status;
}

#endif /* TURBOHTML_VALIDATE_RELAXNG_RESOURCES_H */
