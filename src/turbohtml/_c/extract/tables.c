/* Table extraction over a parsed tree, the C engine behind Element.rows()/records() and Node.tables() (wired in
   dom/element.c and dom/node.c).

   A table is read into a dense cell grid: every <tr> belonging to the table (rows inside a nested table are excluded,
   they belong to that table, and rows inside a cell are that cell's content) contributes its <td>/<th> cells left to
   right, and a rowspan or colspan fills each spanned slot with the cell's text so the result is rectangular and a
   scraper never has to resolve spans by hand.
   rows() returns the grid as list[list[str]]; records() keys the first row as the header over the rest as list[dict];
   tables() returns rows() for every table in the subtree, nested tables included as their own entries.

   The walk runs entirely in C. Following the free-threading rule, build_grid_locked snapshots the whole grid (cell text
   copied into private C memory) under the per-tree critical section, and the Python list/dict/str objects are built
   from that snapshot afterwards, never while dereferencing live first_child/next_sibling/parent pointers. */

#include "core/common.h"

#include "core/ascii.h" /* is_space, for trimming cell text */
#include "core/vec.h"
#include "tokenizer/binding.h" /* Py_BEGIN_CRITICAL_SECTION shim for the GIL/pre-3.13 build */
#include "dom/tree.h"

#include <string.h>

#define TABLE_COLSPAN_LIMIT 1000
#define TABLE_ROWSPAN_LIMIT 65534
/* Code points of cell text one tables() call may copy for tables nested inside two or more of its other tables.
   Tables nested inside exactly one other table are pairwise disjoint, so together they copy no more text than the
   document holds; only deeper nesting repeats text at each level, and the tree builder's depth cap admits over a
   hundred levels. */
#define TABLE_NESTED_TEXT_LIMIT 16000000
/* Grid slots one call may add on top of one per <td>/<th>. A span fills a rowspan x colspan rectangle and every row is
   padded to the widest, so without a bound a few kilobytes of markup multiply into gigabytes of grid; a table's own
   cells always fit, whatever their number. */
#define TABLE_SPARE_SLOT_LIMIT 4000000

typedef struct grid_text {
    Py_ssize_t len;
    PyObject *value;
    struct grid_text *next;
    Py_UCS4 data[];
} grid_text;

/* One grid row, its cells grown on demand as cells and colspans reach further right. */
typedef struct {
    grid_text **cells;
    Py_ssize_t width;
    Py_ssize_t cap;
} grid_row;

/* A table's cell grid: row_count rows, each independently as wide as it needs to be. */
typedef struct {
    grid_row *rows;
    Py_ssize_t row_count;
    grid_text *texts;
} table_grid;

static void free_grid(table_grid *grid) {
    for (Py_ssize_t row = 0; row < grid->row_count; row++) {
        grid_row *current = &grid->rows[row];
        PyMem_Free(current->cells);
    }
    while (grid->texts != NULL) {
        grid_text *text = grid->texts;
        grid->texts = text->next;
        Py_XDECREF(text->value);
        PyMem_Free(text);
    }
    PyMem_Free(grid->rows);
    grid->rows = NULL;
    grid->row_count = 0;
}

/* The cell's span for name_atom (rowspan/colspan): the parsed non-negative integer (clamped to limit), or -1
   when the attribute is absent, valueless, or has no leading digits, so the caller can apply the per-span default. */
static Py_ssize_t parse_span(th_node *cell, uint32_t name_atom, Py_ssize_t limit) {
    const th_node_attr *attr = NULL;
    for (Py_ssize_t index = 0; index < cell->attr_count; index++) {
        if (cell->attrs[index].name_atom == name_atom) {
            attr = &cell->attrs[index];
            break;
        }
    }
    if (attr == NULL || attr->value == NULL) {
        return -1;
    }
    const Py_UCS4 *value = attr->value;
    Py_ssize_t length = attr->value_len;
    Py_ssize_t index = 0;
    while (index < length && is_space(value[index])) {
        index++;
    }
    Py_ssize_t number = 0;
    int digits = 0;
    while (index < length && value[index] >= '0' && value[index] <= '9') {
        number = number * 10 + (value[index] - '0');
        if (number > limit) {
            number = limit;
        }
        index++;
        digits = 1;
    }
    return digits ? number : -1;
}

/* Take `count` grid slots out of the call's allowance. -1 with ValueError set when fewer are left. */
static int spend_slots(Py_ssize_t *spare, Py_ssize_t count) {
    if (count > *spare) {
        PyErr_Format(PyExc_ValueError, "table spans and row padding add more than %d cells to the grid",
                     TABLE_SPARE_SLOT_LIMIT);
        return -1;
    }
    *spare -= count;
    return 0;
}

/* Grow row so column index `needed - 1` is addressable, zero-initializing the new slots and charging the added width
   to `spare`. -1 on allocation failure, or with ValueError set once the allowance is spent. */
static int ensure_columns(grid_row *row, Py_ssize_t needed, Py_ssize_t *spare) {
    if (needed > row->width) {
        if (spend_slots(spare, needed - row->width) < 0) {
            return -1;
        }
        row->width = needed;
    }
    if (needed <= row->cap) {
        return 0;
    }
    size_t cap;
    size_t bytes;
    int grew = th_grow_cap((size_t)needed, (size_t)row->cap, 8, sizeof(grid_text *), &cap, &bytes);
    if (!grew) {          /* GCOVR_EXCL_BR_LINE: size overflow needs a table no allocation could hold */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        return -1;        /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
    }
    grid_text **cells = PyMem_Realloc(row->cells, bytes);
    if (cells == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = row->cap; index < (Py_ssize_t)cap; index++) {
        cells[index] = NULL;
    }
    row->cells = cells;
    row->cap = (Py_ssize_t)cap;
    return 0;
}

/* Place a row's <td>/<th> cells into the grid, honoring spans: each cell takes the next free column, and a rowspan or
   colspan shares one text snapshot across its covered slots. group_remaining is the number of rows from row_index to
   the end of this row's row group (thead/tbody/tfoot): the WHATWG table model ends every rowspan there, and a
   rowspan=0 cell grows exactly that far. The slots a cell's spans add beyond its own are drawn from `spare`.
   nested_text is NULL, or for a table nested inside two or more other tables of the call what is left of
   TABLE_NESTED_TEXT_LIMIT. -1 on allocation failure, or with ValueError set once either allowance is spent. */
static int fill_row(th_tree *tree, table_grid *grid, Py_ssize_t row_index, th_node *tr, Py_ssize_t group_remaining,
                    Py_ssize_t *spare, Py_ssize_t *nested_text) {
    Py_ssize_t column = 0;
    for (th_node *child = tr->first_child; child != NULL; child = child->next_sibling) {
        if (child->type != TH_NODE_ELEMENT || (child->atom != TH_TAG_TD && child->atom != TH_TAG_TH)) {
            continue;
        }
        grid_row *home = &grid->rows[row_index];
        while (column < home->cap && home->cells[column] != NULL) {
            column++;
        }
        Py_ssize_t colspan = parse_span(child, TH_ATTR_COLSPAN, TABLE_COLSPAN_LIMIT);
        colspan = colspan <= 0 ? 1 : colspan; /* absent (-1) or a 0 span both mean one column */
        Py_ssize_t rowspan = parse_span(child, TH_ATTR_ROWSPAN, TABLE_ROWSPAN_LIMIT);
        if (rowspan < 0) {
            rowspan = 1; /* absent: a single row */
        } else if (rowspan == 0 || rowspan > group_remaining) {
            rowspan = group_remaining;
        }
        Py_ssize_t text_len;
        Py_UCS4 *raw = th_node_text(tree, child, &text_len);
        if (raw == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        Py_ssize_t start = 0;
        Py_ssize_t end = text_len;
        while (start < end && is_space(raw[start])) {
            start++;
        }
        while (end > start && is_space(raw[end - 1])) {
            end--;
        }
        if (nested_text != NULL) {
            if (end - start > *nested_text) {
                PyMem_Free(raw);
                PyErr_Format(PyExc_ValueError,
                             "nested tables repeat more than %d characters of cell text; read the tables one at a "
                             "time with rows()",
                             TABLE_NESTED_TEXT_LIMIT);
                return -1;
            }
            *nested_text -= end - start;
        }
        grid_text *text = PyMem_Malloc(sizeof(grid_text) + (size_t)(end - start) * sizeof(Py_UCS4));
        if (text == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(raw);  /* GCOVR_EXCL_LINE: allocation failure */
            PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation failure */
            return -1;        /* GCOVR_EXCL_LINE: allocation failure */
        }
        *text = (grid_text){end - start, NULL, grid->texts};
        memcpy(text->data, &raw[start], (size_t)(end - start) * sizeof(Py_UCS4));
        PyMem_Free(raw);
        grid->texts = text;
        for (Py_ssize_t row_offset = 0; row_offset < rowspan; row_offset++) {
            grid_row *target = &grid->rows[row_index + row_offset];
            if (ensure_columns(target, column + colspan, spare) < 0) {
                return -1;
            }
            for (Py_ssize_t col_offset = 0; col_offset < colspan; col_offset++) {
                /* Width accounts for each slot once. An overlapping span pays again for the overwrite. */
                if (target->cells[column + col_offset] != NULL && spend_slots(spare, 1) < 0) {
                    return -1;
                }
                target->cells[column + col_offset] = text;
            }
        }
        column += colspan;
    }
    return 0;
}

/* Collect the <tr> elements that belong to `table` in document order, skipping any nested table's subtree so its rows
   are not stolen, and any cell's: a <tr> below a <td>/<th> with no table between them (the parser nests them that way
   inside <svg>, <math> and <template>) is cell content, and reading it as a row would copy its text once more for
   every cell around it. The cells of one table are therefore disjoint subtrees. *rows is a PyMem array grown as
   needed. Each cell of a collected row is credited to `spare` here, in the same walk, so every cell brings its own slot
   before any span is charged: where a spanning cell sits among the real ones does not decide whether the table fits.
   -1 on allocation failure. */
static int collect_table_rows(th_node *table, th_node ***rows, Py_ssize_t *count, Py_ssize_t *cap, Py_ssize_t *spare) {
    th_node *current = table->first_child;
    while (current != NULL) {
        int opaque = current->type == TH_NODE_ELEMENT &&
                     (current->atom == TH_TAG_TABLE || current->atom == TH_TAG_TD || current->atom == TH_TAG_TH);
        *spare += current->type == TH_NODE_ELEMENT && (current->atom == TH_TAG_TD || current->atom == TH_TAG_TH) &&
                  current->parent->atom == TH_TAG_TR;
        if (current->type == TH_NODE_ELEMENT && current->atom == TH_TAG_TR) {
            if (*count == *cap) {
                size_t new_cap;
                size_t bytes;
                int grew = th_grow_cap((size_t)(*count + 1), (size_t)*cap, 8, sizeof(th_node *), &new_cap, &bytes);
                if (!grew) {          /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
                    PyErr_NoMemory(); /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
                    return -1;        /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
                }
                th_node **resized = PyMem_Realloc(*rows, bytes);
                if (resized == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                    PyErr_NoMemory();  /* GCOVR_EXCL_LINE: allocation-failure path */
                    return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                *rows = resized;
                *cap = (Py_ssize_t)new_cap;
            }
            (*rows)[(*count)++] = current;
        }
        if (!opaque && current->first_child != NULL) {
            current = current->first_child;
            continue;
        }
        while (current != table && current->next_sibling == NULL) {
            current = current->parent;
        }
        current = current == table ? NULL : current->next_sibling;
    }
    return 0;
}

/* The row group a <tr> belongs to: its nearest thead/tbody/tfoot ancestor below `table`, or `table` itself when the row
   sits directly in the table. A rowspan ends at the end of this group. A collected row always has
   `table` as an ancestor, so the walk terminates there; its ancestors up to `table` are all elements. */
static th_node *row_group(th_node *tr, th_node *table) {
    for (th_node *ancestor = tr->parent; ancestor != table; ancestor = ancestor->parent) {
        if (ancestor->atom == TH_TAG_THEAD || ancestor->atom == TH_TAG_TBODY || ancestor->atom == TH_TAG_TFOOT) {
            return ancestor;
        }
    }
    return table;
}

/* Put the collected rows in table-model order and record, for each, the number of rows from it to the end of its row
   group inclusive (>= 1). The WHATWG table model processes every tfoot after the other row groups, so tfoot rows move
   to the end, keeping tree order within each part. Rows of one group are then contiguous, so a backward pass extends
   the run whenever a row shares its successor's group. -1 on allocation failure. */
static int group_run_lengths(th_node *table, th_node **rows, Py_ssize_t count, Py_ssize_t **remaining) {
    if (count == 0) {
        return 0;
    }
    th_node **groups = PyMem_Malloc((size_t)count * 3 * sizeof(th_node *));
    Py_ssize_t *run = PyMem_Malloc((size_t)count * sizeof(Py_ssize_t));
    if (groups == NULL || run == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(groups);              /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(run);                 /* GCOVR_EXCL_LINE: allocation-failure path */
        PyErr_NoMemory();                /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;                       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_node **ordered_rows = groups + count;
    th_node **ordered_groups = groups + 2 * count;
    for (Py_ssize_t index = 0; index < count; index++) {
        groups[index] = row_group(rows[index], table);
    }
    Py_ssize_t placed = 0;
    for (int footer = 0; footer < 2; footer++) {
        for (Py_ssize_t index = 0; index < count; index++) {
            if ((groups[index]->atom == TH_TAG_TFOOT) == footer) {
                ordered_rows[placed] = rows[index];
                ordered_groups[placed++] = groups[index];
            }
        }
    }
    memcpy(rows, ordered_rows, (size_t)count * sizeof(th_node *));
    memcpy(groups, ordered_groups, (size_t)count * sizeof(th_node *));
    for (Py_ssize_t index = count - 1; index >= 0; index--) {
        run[index] = index + 1 < count && groups[index] == groups[index + 1] ? run[index + 1] + 1 : 1;
    }
    PyMem_Free(groups);
    *remaining = run;
    return 0;
}

/* The number of columns the widest row reaches; the rectangular width every row is padded to. A row's rightmost slot is
   always filled (cells are placed and spans grow the row left to right), so its width is simply its allocated cap. */
static Py_ssize_t grid_width(const table_grid *grid) {
    Py_ssize_t width = 0;
    for (Py_ssize_t row = 0; row < grid->row_count; row++) {
        if (grid->rows[row].width > width) {
            width = grid->rows[row].width;
        }
    }
    return width;
}

/* Snapshot `table` into `grid` under the caller's critical section: gather its rows, then fill the dense grid. The
   slots its spans and the padding to a rectangle add are drawn from `spare`; nested_text is as in fill_row. -1 on
   allocation failure, or with ValueError set once either allowance is spent (the partially built grid is left for
   free_grid to release). */
static int build_grid_locked(th_tree *tree, th_node *table, table_grid *grid, Py_ssize_t *spare,
                             Py_ssize_t *nested_text) {
    th_node **rows = NULL;
    Py_ssize_t count = 0;
    Py_ssize_t cap = 0;
    grid->rows = NULL;
    grid->row_count = 0;
    grid->texts = NULL;
    if (collect_table_rows(table, &rows, &count, &cap, spare) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyMem_Free(rows);                                            /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;                                                   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t *group_remaining = NULL;
    if (group_run_lengths(table, rows, count, &group_remaining) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyMem_Free(rows);                                              /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;                                                     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    grid->row_count = count;
    if (count > 0) {
        grid->rows = PyMem_Calloc((size_t)count, sizeof(grid_row));
        if (grid->rows == NULL) {        /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            grid->row_count = 0;         /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(rows);            /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(group_remaining); /* GCOVR_EXCL_LINE: allocation-failure path */
            PyErr_NoMemory();            /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    for (Py_ssize_t index = 0; index < count; index++) {
        if (fill_row(tree, grid, index, rows[index], group_remaining[index], spare, nested_text) < 0) {
            PyMem_Free(rows);
            PyMem_Free(group_remaining);
            return -1;
        }
    }
    PyMem_Free(rows);
    PyMem_Free(group_remaining);
    /* grid_to_rows and grid_to_records materialize every row at the table width, so the padding is charged as well */
    Py_ssize_t width = grid_width(grid);
    for (Py_ssize_t index = 0; index < count; index++) {
        if (spend_slots(spare, width - grid->rows[index].width) < 0) {
            return -1;
        }
    }
    return 0;
}

/* The text at (row, col) as a str: the trimmed cell text, or "" for an empty or never-filled slot. */
static PyObject *cell_to_str(const grid_row *row, Py_ssize_t col) {
    if (col >= row->width || row->cells[col] == NULL) {
        return PyUnicode_FromString("");
    }
    grid_text *text = row->cells[col];
    if (text->value == NULL) {
        text->value = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, text->data, text->len);
        if (text->value == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return NULL;           /* GCOVR_EXCL_LINE: allocation failure */
        }
    }
    return Py_NewRef(text->value);
}

/* Build list[list[str]] from the snapshot: every row padded to the table width. */
static PyObject *grid_to_rows(const table_grid *grid) {
    Py_ssize_t width = grid_width(grid);
    PyObject *result = PyList_New(grid->row_count);
    if (result == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t row = 0; row < grid->row_count; row++) {
        PyObject *cells = PyList_New(width);
        if (cells == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(result); /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        for (Py_ssize_t col = 0; col < width; col++) {
            PyObject *value = cell_to_str(&grid->rows[row], col);
            if (value == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                Py_DECREF(cells);  /* GCOVR_EXCL_LINE: allocation-failure path */
                Py_DECREF(result); /* GCOVR_EXCL_LINE: allocation-failure path */
                return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            PyList_SET_ITEM(cells, col, value);
        }
        PyList_SET_ITEM(result, row, cells);
    }
    return result;
}

/* Build list[dict[str, str]] from the snapshot: row 0 is the header, each later row a dict keyed by it. An empty grid
   yields []; a header-only grid yields []. A duplicated header keeps the rightmost column's value (dict semantics). */
static PyObject *grid_to_records(const table_grid *grid) {
    if (grid->row_count == 0) {
        return PyList_New(0);
    }
    Py_ssize_t width = grid_width(grid);
    PyObject *result = PyList_New(0);
    if (result == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject **headers = PyMem_Calloc((size_t)(width > 0 ? width : 1), sizeof(PyObject *));
    if (headers == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(result); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyErr_NoMemory();  /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *seen = PyDict_New();
    if (seen == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(headers); /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_DECREF(result);   /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int failed = 0;
    for (Py_ssize_t col = 0; col < width; col++) {
        headers[col] = cell_to_str(&grid->rows[0], col);
        if (headers[col] == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            failed = 1;             /* GCOVR_EXCL_LINE: allocation-failure path */
            break;                  /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *canonical = PyDict_SetDefault(seen, headers[col], headers[col]);
        if (canonical == NULL) { /* GCOVR_EXCL_BR_LINE: dict insertion fails only on allocation */
            failed = 1;          /* GCOVR_EXCL_LINE: allocation-failure path */
            break;               /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        Py_INCREF(canonical);
        Py_DECREF(headers[col]);
        headers[col] = canonical;
    }
    Py_XDECREF(seen);
    if (!failed) { /* GCOVR_EXCL_BR_LINE: failed is set only on an allocation failure building the header */
        for (Py_ssize_t row = 1; row < grid->row_count; row++) {
            PyObject *record = PyDict_New();
            if (record == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                failed = 1;       /* GCOVR_EXCL_LINE: allocation-failure path */
                break;            /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            for (Py_ssize_t col = 0; col < width; col++) {
                PyObject *value = cell_to_str(&grid->rows[row], col);
                if (value == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                    failed = 1;      /* GCOVR_EXCL_LINE: allocation-failure path */
                    break;           /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                int rc = PyDict_SetItem(record, headers[col], value);
                Py_DECREF(value);
                if (rc < 0) {   /* GCOVR_EXCL_BR_LINE: a dict set only fails on allocation failure */
                    failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
                    break;      /* GCOVR_EXCL_LINE: allocation-failure path */
                }
            }
            if (!failed) { /* GCOVR_EXCL_BR_LINE: failed is set only on an allocation failure populating the record */
                failed = PyList_Append(result, record) < 0; /* GCOVR_EXCL_BR_LINE: append only fails on allocation */
            }
            Py_DECREF(record);
            if (failed) { /* GCOVR_EXCL_BR_LINE: failed is set only on an allocation failure */
                break;    /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
    }
    for (Py_ssize_t col = 0; col < width; col++) {
        Py_XDECREF(headers[col]);
    }
    PyMem_Free(headers);
    if (failed) {          /* GCOVR_EXCL_BR_LINE: failed is set only on an allocation failure */
        Py_DECREF(result); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return result;
}

/* Element.rows() -> list[list[str]]. Snapshot the table under the per-tree lock, then materialize the grid. */
PyObject *turbohtml_element_table_rows(PyObject *owner, th_tree *tree, th_node *table) {
    table_grid grid = {0};
    Py_ssize_t spare = TABLE_SPARE_SLOT_LIMIT;
    int failed;
    PyObject *handle = turbohtml_node_handle(owner);
    (void)handle;                      /* only the per-tree lock on free-threaded builds; a no-op argument otherwise */
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock: no concurrent mutation mid-walk */
    failed = build_grid_locked(tree, table, &grid, &spare, NULL) < 0;
    Py_END_CRITICAL_SECTION();
    PyObject *result = failed ? NULL : grid_to_rows(&grid);
    free_grid(&grid);
    return result;
}

/* Element.records() -> list[dict[str, str]]. Same snapshot, keyed by the first row. */
PyObject *turbohtml_element_table_records(PyObject *owner, th_tree *tree, th_node *table) {
    table_grid grid = {0};
    Py_ssize_t spare = TABLE_SPARE_SLOT_LIMIT;
    int failed;
    PyObject *handle = turbohtml_node_handle(owner);
    (void)handle;                      /* only the per-tree lock on free-threaded builds; a no-op argument otherwise */
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock: no concurrent mutation mid-walk */
    failed = build_grid_locked(tree, table, &grid, &spare, NULL) < 0;
    Py_END_CRITICAL_SECTION();
    PyObject *result = failed ? NULL : grid_to_records(&grid);
    free_grid(&grid);
    return result;
}

/* Only an element carries a tag atom, so the atom alone tells a table. */
static th_node *next_counting_tables(th_node *current, th_node *root, Py_ssize_t *enclosing) {
    if (current->first_child != NULL) {
        *enclosing += current->atom == TH_TAG_TABLE;
        return current->first_child;
    }
    while (current->next_sibling == NULL) {
        current = current->parent;
        if (current == root) {
            return NULL;
        }
        *enclosing -= current->atom == TH_TAG_TABLE;
    }
    return current->next_sibling;
}

/* Node.tables() -> list[list[list[str]]]. Snapshot every table in the subtree (nested tables included as their own
   entries) under one critical section, then materialize each as rows(). The grids are all alive at once, so they share
   one slot allowance and the tables nested two or more deep one text allowance. */
PyObject *turbohtml_node_tables(PyObject *owner, th_tree *tree, th_node *root) {
    table_grid *grids = NULL;
    Py_ssize_t grid_count = 0;
    Py_ssize_t grid_cap = 0;
    Py_ssize_t spare = TABLE_SPARE_SLOT_LIMIT;
    Py_ssize_t nested_text = TABLE_NESTED_TEXT_LIMIT;
    Py_ssize_t enclosing = 0; /* tables below root that contain current */
    int failed = 0;
    PyObject *handle = turbohtml_node_handle(owner);
    (void)handle;                      /* only the per-tree lock on free-threaded builds; a no-op argument otherwise */
    Py_BEGIN_CRITICAL_SECTION(handle); /* per-tree lock: no concurrent mutation mid-walk */
    for (th_node *current = root->first_child; current != NULL;
         current = next_counting_tables(current, root, &enclosing)) {
        if (current->type != TH_NODE_ELEMENT || current->atom != TH_TAG_TABLE) {
            continue;
        }
        if (grid_count == grid_cap) {
            size_t cap;
            size_t bytes;
            int grew = th_grow_cap((size_t)(grid_count + 1), (size_t)grid_cap, 4, sizeof(table_grid), &cap, &bytes);
            if (!grew) {          /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
                failed = 1;       /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
                break;            /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            }
            table_grid *resized = PyMem_Realloc(grids, bytes);
            if (resized == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                PyErr_NoMemory();  /* GCOVR_EXCL_LINE: allocation-failure path */
                failed = 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
                break;             /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            grids = resized;
            grid_cap = (Py_ssize_t)cap;
        }
        failed = build_grid_locked(tree, current, &grids[grid_count], &spare, enclosing > 1 ? &nested_text : NULL) < 0;
        grid_count++;
        if (failed) { /* the partial grid is counted so it is freed */
            break;
        }
    }
    Py_END_CRITICAL_SECTION();
    PyObject *result = NULL;
    if (!failed) {
        result = PyList_New(grid_count);
        if (result != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            for (Py_ssize_t index = 0; index < grid_count; index++) {
                PyObject *rows = grid_to_rows(&grids[index]);
                if (rows == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                    Py_CLEAR(result); /* GCOVR_EXCL_LINE: allocation-failure path */
                    break;            /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                PyList_SET_ITEM(result, index, rows);
            }
        }
    }
    for (Py_ssize_t index = 0; index < grid_count; index++) {
        free_grid(&grids[index]);
    }
    PyMem_Free(grids);
    return result;
}
