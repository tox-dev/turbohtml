#ifndef TURBOHTML_C14N_URI_H
#define TURBOHTML_C14N_URI_H

#include "core/work_steps.h"

#include <stdlib.h>

typedef struct {
    const Py_UCS4 *uri;
    Py_ssize_t uri_len;
    Py_ssize_t rank; /* in code point order, equal URIs share one */
} c14n_uri;

static int c14n_uri_cmp_text(const void *left, const void *right) {
    const c14n_uri *first = left;
    const c14n_uri *second = right;
    Py_ssize_t common = first->uri_len < second->uri_len ? first->uri_len : second->uri_len;
    for (Py_ssize_t index = 0; index < common; index++) {
        TH_WORK_STEP();
        if (first->uri[index] != second->uri[index]) {
            return first->uri[index] < second->uri[index] ? -1 : 1;
        }
    }
    return (first->uri_len > second->uri_len) - (first->uri_len < second->uri_len);
}

/* A declaration is known by where its value is stored. */
static int c14n_uri_cmp_address(const void *left, const void *right) {
    uintptr_t first = (uintptr_t)((const c14n_uri *)left)->uri;
    uintptr_t second = (uintptr_t)((const c14n_uri *)right)->uri;
    return (first > second) - (first < second);
}

/* Rank declarations by URI text once so sorting attributes never rereads a long shared URI. */
static void c14n_uri_sort(c14n_uri *items, Py_ssize_t count) {
    qsort(items, (size_t)count, sizeof(c14n_uri), c14n_uri_cmp_text);
    for (Py_ssize_t index = 1; index < count; index++) {
        c14n_uri *item = &items[index];
        item->rank = item[-1].rank + (c14n_uri_cmp_text(item - 1, item) != 0);
    }
    qsort(items, (size_t)count, sizeof(c14n_uri), c14n_uri_cmp_address);
}

/* Every declaration in reach is listed, so the search ends on its address. */
static Py_ssize_t c14n_uri_find(const c14n_uri *items, Py_ssize_t count, const Py_UCS4 *uri) {
    Py_ssize_t low = 0;
    Py_ssize_t high = count;
    while (low < high) {
        Py_ssize_t middle = low + (high - low) / 2;
        if ((uintptr_t)items[middle].uri < (uintptr_t)uri) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return items[low].rank;
}

#endif
