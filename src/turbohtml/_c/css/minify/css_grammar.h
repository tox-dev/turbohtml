#ifndef TURBOHTML_CSS_GRAMMAR_H
#define TURBOHTML_CSS_GRAMMAR_H

/* A value carrying a custom-property substitution cannot be hoisted into a shorthand: var()/env() expand at the
   shorthand level, where a multi-token or guaranteed-invalid expansion would change which sub-properties are set. */
static int css_decl_has_substitution(const css_buf *pool, const css_decl *decl) {
    const css_char *value = pool->data + decl->val_off;
    for (Py_ssize_t index = 0; index + 4 <= decl->val_len; index++) {
        if ((css_lower(value[index]) == 'v' && css_lower(value[index + 1]) == 'a' &&
             css_lower(value[index + 2]) == 'r' && value[index + 3] == '(') ||
            (css_lower(value[index]) == 'e' && css_lower(value[index + 1]) == 'n' &&
             css_lower(value[index + 2]) == 'v' && value[index + 3] == '(')) {
            return 1;
        }
    }
    return 0;
}

static Py_ssize_t css_find_active_decl(const decl_vec *decls, const css_buf *pool, const char *name) {
    /* name is a lower-case longhand literal; a declaration whose lowered first byte differs cannot match, so this
       skips the css_run_ieq call for every declaration that is not this longhand (nearly all of them). */
    css_char first = (css_char)(unsigned char)name[0];
    for (Py_ssize_t index = 0; index < decls->len; index++) {
        const css_decl *decl = &decls->items[index];
        if (!decl->dropped && css_lower(pool->data[decl->prop_off]) == first &&
            css_run_ieq(pool->data + decl->prop_off, decl->prop_len, name)) {
            return index;
        }
    }
    return -1;
}

static int css_has_repeated_active_decl(const decl_vec *decls, const css_buf *pool, const char *name,
                                        Py_ssize_t first) {
    /* A later value may be unsupported, so both declarations must survive. */
    for (Py_ssize_t index = first + 1; index < decls->len; index++) {
        const css_decl *decl = &decls->items[index];
        if (!decl->dropped && css_lower(pool->data[decl->prop_off]) == (css_char)(unsigned char)name[0] &&
            css_run_ieq(pool->data + decl->prop_off, decl->prop_len, name)) {
            return 1;
        }
    }
    return 0;
}

static int css_count_active_prefixed(const decl_vec *decls, const css_buf *pool, const char *prefix, Py_ssize_t len) {
    int count = 0;
    for (Py_ssize_t index = 0; index < decls->len; index++) {
        const css_decl *decl = &decls->items[index];
        if (decl->dropped || decl->prop_len < len) {
            continue;
        }
        int match = 1;
        for (Py_ssize_t pos = 0; pos < len; pos++) {
            if (css_lower(pool->data[decl->prop_off + pos]) != (css_char)(unsigned char)prefix[pos]) {
                match = 0;
                break;
            }
        }
        count += match;
    }
    return count;
}

static int css_shorthand_between(const decl_vec *decls, const css_buf *pool, const char *name, Py_ssize_t first,
                                 Py_ssize_t last) {
    for (Py_ssize_t index = first + 1; index < last; index++) {
        const css_decl *decl = &decls->items[index];
        if (!decl->dropped && css_run_ieq(pool->data + decl->prop_off, decl->prop_len, name)) {
            return 1;
        }
    }
    return 0;
}

/* Whether a value carries a space outside any parentheses, which marks a multi-part value such as an elliptical
   border-radius corner (``1px 2px``); a space inside ``calc(...)`` is not one. The only caller passes a length value,
   which nests solely with parentheses, so it does not track brackets. */
static int css_value_has_top_space(const css_buf *pool, const css_decl *decl) {
    int depth = 0;
    const css_char *value = pool->data + decl->val_off;
    for (Py_ssize_t index = 0; index < decl->val_len; index++) {
        css_char character = value[index];
        if (character == '(') {
            depth++;
        } else if (character == ')') {
            depth--;
        } else if (depth == 0 && css_is_ws(character)) {
            return 1;
        }
    }
    return 0;
}

static int css_box_edge_supported(const css_buf *pool, const css_decl *decl, int padding);

/* Merge four longhands (top, right, bottom, left order) into their shorthand when it is value-safe: all four present
   and the only sub-properties of that prefix in the rule (so no logical margin-inline/-block to reorder), same
   importance, no var()/env() substitution, and -- if any is a CSS-wide keyword -- all four the identical keyword. A
   non-NULL forbidden list names sibling longhands (the logical border-radius corners) whose presence blocks the merge
   for the same reordering reason; single_value blocks it when any value is multi-part (an elliptical corner needs the
   ``/`` syntax). The shorthand replaces the last longhand and a re-dedup removes any now-redundant earlier one. */
static void css_merge_box(css_buf *pool, decl_vec *decls, const char *shorthand, const char *const longhands[4],
                          const char *prefix, const char *const *forbidden, int single_value) {
    Py_ssize_t idx[4];
    for (int edge = 0; edge < 4; edge++) {
        idx[edge] = css_find_active_decl(decls, pool, longhands[edge]);
        if (idx[edge] < 0) {
            return;
        }
    }
    if (decls->check_repeats) {
        for (int edge = 0; edge < 4; edge++) {
            if (css_has_repeated_active_decl(decls, pool, longhands[edge], idx[edge])) {
                return;
            }
        }
    }
    Py_ssize_t first = idx[0];
    Py_ssize_t last = idx[0];
    for (int edge = 1; edge < 4; edge++) {
        if (idx[edge] < first) {
            first = idx[edge];
        }
        if (idx[edge] > last) {
            last = idx[edge];
        }
    }
    if (css_shorthand_between(decls, pool, shorthand, first, last)) {
        return;
    }
    if (prefix != NULL && css_count_active_prefixed(decls, pool, prefix, (Py_ssize_t)strlen(prefix)) != 4) {
        return; /* a NULL prefix (inset) needs no logical-sibling guard: its four longhands share no prefix */
    }
    for (int sibling = 0; forbidden != NULL && forbidden[sibling] != NULL; sibling++) {
        if (css_find_active_decl(decls, pool, forbidden[sibling]) >= 0) {
            return;
        }
    }
    for (int edge = 0; single_value && edge < 4; edge++) {
        if (css_value_has_top_space(pool, &decls->items[idx[edge]])) {
            return;
        }
    }
    int important = decls->items[idx[0]].important;
    for (int edge = 0; edge < 4; edge++) {
        if (decls->items[idx[edge]].important != important ||
            css_decl_has_substitution(pool, &decls->items[idx[edge]])) {
            return;
        }
    }
    int any_wide = 0;
    for (int edge = 0; edge < 4; edge++) {
        any_wide |= css_decl_is_wide_keyword(pool, &decls->items[idx[edge]]);
    }
    css_buf value = {NULL, 0, 0, pool->oom};
    if (any_wide) {
        for (int edge = 0; edge < 4; edge++) {
            if (!css_decl_is_wide_keyword(pool, &decls->items[idx[edge]]) ||
                !css_decl_value_eq(pool, &decls->items[idx[edge]], &decls->items[idx[0]])) {
                return; /* a CSS-wide keyword cannot mix with other values in a shorthand */
            }
        }
        cbuf_put_run(&value, pool->data + decls->items[idx[0]].val_off, decls->items[idx[0]].val_len);
    } else {
        for (int edge = 0; edge < 4; edge++) {
            if (!css_box_edge_supported(pool, &decls->items[idx[edge]], shorthand[0] == 'p' || shorthand[0] == 'b')) {
                return;
            }
        }
        int kept = 4;
        if (css_decl_value_eq(pool, &decls->items[idx[3]], &decls->items[idx[1]])) {
            kept = 3;
        }
        if (kept == 3 && css_decl_value_eq(pool, &decls->items[idx[2]], &decls->items[idx[0]])) {
            kept = 2;
        }
        if (kept == 2 && css_decl_value_eq(pool, &decls->items[idx[1]], &decls->items[idx[0]])) {
            kept = 1;
        }
        for (int edge = 0; edge < kept; edge++) {
            if (edge > 0) {
                cbuf_putc(&value, ' ');
            }
            cbuf_put_run(&value, pool->data + decls->items[idx[edge]].val_off, decls->items[idx[edge]].val_len);
        }
    }
    css_decl *merged = &decls->items[last];
    merged->prop_off = pool_cstr(pool, shorthand);
    merged->prop_len = (Py_ssize_t)strlen(shorthand);
    merged->val_off = pool_run(pool, value.data, value.len);
    merged->val_len = value.len;
    merged->important = important;
    for (int edge = 0; edge < 4; edge++) {
        if (idx[edge] != last) {
            decls->items[idx[edge]].dropped = 1;
        }
    }
    cbuf_free(&value);
    css_dedup(pool, decls);
}

/* An invalid edge would invalidate the shorthand and discard its valid edges (CSS Box 3 §3/§4). */
CSS_NOINLINE static int css_box_edge_supported(const css_buf *pool, const css_decl *decl, int padding) {
    const css_char *value = pool->data + decl->val_off;
    if (!padding && css_run_ieq(value, decl->val_len, "auto")) {
        return 1;
    }
    if (!css_starts_number(value, 0, decl->val_len) || (padding && value[0] == '-')) {
        return 0;
    }
    Py_ssize_t number_end = css_scan_number(value, 0, decl->val_len);
    if (number_end == decl->val_len) {
        return decl->val_len == 1 && value[0] == '0';
    }
    return css_run_ieq(value + number_end, decl->val_len - number_end, "%") ||
           css_unit_zero_droppable(value + number_end, decl->val_len - number_end);
}

static int css_decl_keyword_in(const css_buf *pool, const css_decl *decl, const char *const *keywords) {
    for (int index = 0; keywords[index] != NULL; index++) {
        if (css_run_ieq(pool->data + decl->val_off, decl->val_len, keywords[index])) {
            return 1;
        }
    }
    return 0;
}

static int css_pair_value_safe(const css_buf *pool, const css_decl *decl, const char *shorthand, int part) {
    static const char *const flex_direction[] = {"row", "row-reverse", "column", "column-reverse", NULL};
    static const char *const flex_wrap[] = {"nowrap", "wrap", "wrap-reverse", NULL};
    static const char *const align_content[] = {"normal",       "stretch",      "center",   "start",
                                                "end",          "flex-start",   "flex-end", "space-between",
                                                "space-around", "space-evenly", "baseline", NULL};
    static const char *const justify_content[] = {
        "normal",        "stretch",      "center",       "start", "end",   "flex-start", "flex-end",
        "space-between", "space-around", "space-evenly", "left",  "right", NULL};
    static const char *const items[] = {"normal",   "stretch",    "center",   "start",    "end", "self-start",
                                        "self-end", "flex-start", "flex-end", "baseline", NULL};
    static const char *const self[] = {"auto",       "normal",   "stretch",    "center",   "start",    "end",
                                       "self-start", "self-end", "flex-start", "flex-end", "baseline", NULL};
    static const char *const overflow[] = {"visible", "hidden", "clip", "scroll", "auto", NULL};
    if (strcmp(shorthand, "flex-flow") == 0) {
        return css_decl_keyword_in(pool, decl, part == 0 ? flex_direction : flex_wrap);
    }
    if (strcmp(shorthand, "place-content") == 0) {
        return css_decl_keyword_in(pool, decl, part == 0 ? align_content : justify_content);
    }
    if (strcmp(shorthand, "place-items") == 0 || strcmp(shorthand, "place-self") == 0) {
        const char *const *keywords = strcmp(shorthand, "place-items") == 0 ? items : self;
        return css_decl_keyword_in(pool, decl, keywords) ||
               (part == 1 && (css_run_ieq(pool->data + decl->val_off, decl->val_len, "left") ||
                              css_run_ieq(pool->data + decl->val_off, decl->val_len, "right") ||
                              (strcmp(shorthand, "place-items") == 0 &&
                               css_run_ieq(pool->data + decl->val_off, decl->val_len, "legacy"))));
    }
    if (strcmp(shorthand, "overflow") == 0) {
        return css_decl_keyword_in(pool, decl, overflow);
    }
    if (strcmp(shorthand, "gap") == 0) {
        return css_run_ieq(pool->data + decl->val_off, decl->val_len, "normal") ||
               css_box_edge_supported(pool, decl, 1);
    }
    return css_box_edge_supported(pool, decl, shorthand[0] == 'p');
}

/* Merge two longhands into a two-value shorthand (longhand0 then longhand1, collapsing to one value when both are
   equal), under the same value-safety gates as css_merge_box: both present, same importance, no var()/env(), and any
   CSS-wide keyword the identical sole value for both. A non-NULL forbidden list names siblings whose presence blocks
   the merge -- the physical longhand a logical one aliases (margin-inline-start resolves to margin-left or -right by
   writing mode), which the shorthand could reorder against. */
static void css_merge_pair(css_buf *pool, decl_vec *decls, const char *shorthand, const char *longhand0,
                           const char *longhand1, const char *const *forbidden) {
    Py_ssize_t idx0 = css_find_active_decl(decls, pool, longhand0);
    Py_ssize_t idx1 = css_find_active_decl(decls, pool, longhand1);
    if (idx0 < 0 || idx1 < 0) {
        return;
    }
    if (decls->check_repeats && (css_has_repeated_active_decl(decls, pool, longhand0, idx0) ||
                                 css_has_repeated_active_decl(decls, pool, longhand1, idx1))) {
        return;
    }
    if (css_shorthand_between(decls, pool, shorthand, idx0 < idx1 ? idx0 : idx1, idx0 > idx1 ? idx0 : idx1)) {
        return;
    }
    for (int sibling = 0; forbidden != NULL && forbidden[sibling] != NULL; sibling++) {
        if (css_find_active_decl(decls, pool, forbidden[sibling]) >= 0) {
            return;
        }
    }
    if (decls->items[idx0].important != decls->items[idx1].important ||
        css_decl_has_substitution(pool, &decls->items[idx0]) || css_decl_has_substitution(pool, &decls->items[idx1])) {
        return;
    }
    int wide0 = css_decl_is_wide_keyword(pool, &decls->items[idx0]);
    if (wide0 || css_decl_is_wide_keyword(pool, &decls->items[idx1])) {
        if (!wide0 || !css_decl_is_wide_keyword(pool, &decls->items[idx1]) ||
            !css_decl_value_eq(pool, &decls->items[idx0], &decls->items[idx1])) {
            return;
        }
    } else if (!css_pair_value_safe(pool, &decls->items[idx0], shorthand, 0) ||
               !css_pair_value_safe(pool, &decls->items[idx1], shorthand, 1)) {
        return;
    }
    css_buf value = {NULL, 0, 0, pool->oom};
    cbuf_put_run(&value, pool->data + decls->items[idx0].val_off, decls->items[idx0].val_len);
    if (!css_decl_value_eq(pool, &decls->items[idx0], &decls->items[idx1])) {
        cbuf_putc(&value, ' ');
        cbuf_put_run(&value, pool->data + decls->items[idx1].val_off, decls->items[idx1].val_len);
    }
    Py_ssize_t last = idx0 > idx1 ? idx0 : idx1;
    css_decl *merged = &decls->items[last];
    merged->prop_off = pool_cstr(pool, shorthand);
    merged->prop_len = (Py_ssize_t)strlen(shorthand);
    merged->val_off = pool_run(pool, value.data, value.len);
    merged->val_len = value.len;
    merged->important = decls->items[idx0].important;
    decls->items[idx0 > idx1 ? idx1 : idx0].dropped = 1;
    cbuf_free(&value);
    css_dedup(pool, decls);
}

static int css_outline_color_safe(const css_buf *pool, const css_decl *decl) {
    const css_char *value = pool->data + decl->val_off;
    Py_ssize_t len = decl->val_len;
    if (css_run_ieq(value, len, "currentcolor")) {
        return 1;
    }
    if (value[0] == '#' && (len == 4 || len == 5 || len == 7 || len == 9)) {
        for (Py_ssize_t index = 1; index < len; index++) {
            if (!css_is_hex(value[index])) {
                return 0;
            }
        }
        return 1;
    }
    for (int index = 0; index < th_css_hex_count; index++) {
        const th_css_color_entry *entry = &th_css_hex_to_name[index];
        if (entry->val_len == len && css_run_ieq(value, len, entry->val)) {
            return 1;
        }
    }
    return 0;
}

static int css_outline_value_safe(const css_buf *pool, const css_decl *decl, int part) {
    static const char *const widths[] = {"thin", "medium", "thick", NULL};
    static const char *const styles[] = {"auto",   "none",  "dotted", "dashed", "solid", "double",
                                         "groove", "ridge", "inset",  "outset", NULL};
    if (part == 0) {
        return css_decl_keyword_in(pool, decl, widths) ||
               (pool->data[decl->val_off + decl->val_len - 1] != '%' && css_box_edge_supported(pool, decl, 1));
    }
    return part == 1 ? css_decl_keyword_in(pool, decl, styles) : css_outline_color_safe(pool, decl);
}

/* Merge three longhands into a space-joined shorthand (lh0 lh1 lh2, always three parts) under the same value-safety
   gates as css_merge_pair: all present, same importance, no var()/env(), and -- if any is a CSS-wide keyword -- all
   three the identical keyword. Used for outline, whose shorthand covers only width/style/color and resets nothing
   else, so no sibling can be reordered against it. */
static void css_merge_triple(css_buf *pool, decl_vec *decls, const char *shorthand, const char *lh0, const char *lh1,
                             const char *lh2) {
    Py_ssize_t idx[3] = {css_find_active_decl(decls, pool, lh0), css_find_active_decl(decls, pool, lh1),
                         css_find_active_decl(decls, pool, lh2)};
    if (idx[0] < 0 || idx[1] < 0 || idx[2] < 0) {
        return;
    }
    if (decls->check_repeats && (css_has_repeated_active_decl(decls, pool, lh0, idx[0]) ||
                                 css_has_repeated_active_decl(decls, pool, lh1, idx[1]) ||
                                 css_has_repeated_active_decl(decls, pool, lh2, idx[2]))) {
        return;
    }
    Py_ssize_t first = idx[0] < idx[1] ? idx[0] : idx[1];
    Py_ssize_t last = idx[0] > idx[1] ? idx[0] : idx[1];
    if (idx[2] < first) {
        first = idx[2];
    }
    if (idx[2] > last) {
        last = idx[2];
    }
    if (css_shorthand_between(decls, pool, shorthand, first, last)) {
        return;
    }
    int important = decls->items[idx[0]].important;
    int any_wide = 0;
    for (int part = 0; part < 3; part++) {
        if (decls->items[idx[part]].important != important ||
            css_decl_has_substitution(pool, &decls->items[idx[part]])) {
            return;
        }
        any_wide |= css_decl_is_wide_keyword(pool, &decls->items[idx[part]]);
    }
    css_buf value = {NULL, 0, 0, pool->oom};
    if (any_wide) {
        for (int part = 0; part < 3; part++) {
            if (!css_decl_is_wide_keyword(pool, &decls->items[idx[part]]) ||
                !css_decl_value_eq(pool, &decls->items[idx[part]], &decls->items[idx[0]])) {
                return;
            }
        }
        cbuf_put_run(&value, pool->data + decls->items[idx[0]].val_off, decls->items[idx[0]].val_len);
    } else {
        for (int part = 0; part < 3; part++) {
            if (!css_outline_value_safe(pool, &decls->items[idx[part]], part)) {
                cbuf_free(&value);
                return;
            }
            if (part > 0) {
                cbuf_putc(&value, ' ');
            }
            cbuf_put_run(&value, pool->data + decls->items[idx[part]].val_off, decls->items[idx[part]].val_len);
        }
    }
    css_decl *merged = &decls->items[last];
    merged->prop_off = pool_cstr(pool, shorthand);
    merged->prop_len = (Py_ssize_t)strlen(shorthand);
    merged->val_off = pool_run(pool, value.data, value.len);
    merged->val_len = value.len;
    merged->important = important;
    for (int part = 0; part < 3; part++) {
        if (idx[part] != last) {
            decls->items[idx[part]].dropped = 1;
        }
    }
    cbuf_free(&value);
    css_dedup(pool, decls);
}

static void css_merge_shorthands(css_buf *pool, decl_vec *decls, int baseline) {
    static const char *const margin[4] = {"margin-top", "margin-right", "margin-bottom", "margin-left"};
    static const char *const padding[4] = {"padding-top", "padding-right", "padding-bottom", "padding-left"};
    static const char *const inset[4] = {"top", "right", "bottom", "left"};
    static const char *const radius[4] = {"border-top-left-radius", "border-top-right-radius",
                                          "border-bottom-right-radius", "border-bottom-left-radius"};
    static const char *const radius_logical[] = {"border-start-start-radius", "border-start-end-radius",
                                                 "border-end-start-radius", "border-end-end-radius", NULL};
    css_merge_box(pool, decls, "margin", margin, "margin-", NULL, 0);
    css_merge_box(pool, decls, "padding", padding, "padding-", NULL, 0);
    /* border-radius takes the four corners in TL, TR, BR, BL order; a logical corner in the rule could reorder against
       the shorthand, and an elliptical corner is multi-part, so both block the merge. */
    css_merge_box(pool, decls, "border-radius", radius, NULL, radius_logical, 1);
    css_merge_triple(pool, decls, "outline", "outline-width", "outline-style", "outline-color");
    css_merge_pair(pool, decls, "flex-flow", "flex-direction", "flex-wrap", NULL);
    css_merge_pair(pool, decls, "place-content", "align-content", "justify-content", NULL);
    css_merge_pair(pool, decls, "place-items", "align-items", "justify-items", NULL);
    css_merge_pair(pool, decls, "place-self", "align-self", "justify-self", NULL);
    if (baseline >= 2021) {
        /* These shorthands reached Baseline in 2021, so emit them only when the caller targets that year or later.
           inset resets nothing else and shares no prefix, so it merges with no guard; each logical margin/padding/inset
           pair is blocked when its physical alias is in the rule, which the shorthand could reorder against. */
        static const char *const margin_inline_alias[] = {"margin-left", "margin-right", "margin", NULL};
        static const char *const margin_block_alias[] = {"margin-top", "margin-bottom", "margin", NULL};
        static const char *const padding_inline_alias[] = {"padding-left", "padding-right", "padding", NULL};
        static const char *const padding_block_alias[] = {"padding-top", "padding-bottom", "padding", NULL};
        static const char *const inset_inline_alias[] = {"left", "right", "inset", NULL};
        static const char *const inset_block_alias[] = {"top", "bottom", "inset", NULL};
        css_merge_box(pool, decls, "inset", inset, NULL, NULL, 0);
        css_merge_pair(pool, decls, "overflow", "overflow-x", "overflow-y", NULL);
        css_merge_pair(pool, decls, "gap", "row-gap", "column-gap", NULL);
        css_merge_pair(pool, decls, "margin-inline", "margin-inline-start", "margin-inline-end", margin_inline_alias);
        css_merge_pair(pool, decls, "margin-block", "margin-block-start", "margin-block-end", margin_block_alias);
        css_merge_pair(pool, decls, "padding-inline", "padding-inline-start", "padding-inline-end",
                       padding_inline_alias);
        css_merge_pair(pool, decls, "padding-block", "padding-block-start", "padding-block-end", padding_block_alias);
        css_merge_pair(pool, decls, "inset-inline", "inset-inline-start", "inset-inline-end", inset_inline_alias);
        css_merge_pair(pool, decls, "inset-block", "inset-block-start", "inset-block-end", inset_block_alias);
    }
}

enum { CSS_DECL_NORMAL, CSS_DECL_FONT_VALUES, CSS_DECL_FONT_FEATURE };

static void css_render_declarations(css_buf *pool, decl_vec *decls, int baseline, css_buf *out, int mode) {
    /* a declaration parsed after a failed growth may point at pool text that was never written */
    if (*pool->oom) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (mode != CSS_DECL_FONT_FEATURE) {
        Py_ssize_t start = 0;
        for (Py_ssize_t index = 0; index <= decls->len; index++) {
            if (index < decls->len && !decls->items[index].nested) {
                continue;
            }
            if (index > start) {
                decl_vec run = {decls->items + start, index - start, index - start, pool->oom, 0};
                css_dedup(pool, &run);
                css_merge_shorthands(pool, &run, baseline);
            }
            start = index + 1;
        }
    }
    /* a shorthand merged after a failed growth points at the pool's start, which holds at least the longhands it
       replaced, so the merges read inside the pool; the render must not copy it */
    if (*pool->oom) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int first = 1;
    int previous_block = 0;
    for (Py_ssize_t index = 0; index < decls->len; index++) {
        css_decl *decl = &decls->items[index];
        if (decl->dropped) {
            continue;
        }
        if (!first && (mode != CSS_DECL_FONT_VALUES || !previous_block)) {
            cbuf_putc(out, ';');
        }
        first = 0;
        previous_block = decl->nested && !decl->at_statement;
        if (decl->nested) {
            cbuf_put_run(out, pool->data + decl->prop_off, decl->prop_len);
            continue;
        }
        cbuf_put_run(out, pool->data + decl->prop_off, decl->prop_len);
        cbuf_putc(out, ':');
        cbuf_put_run(out, pool->data + decl->val_off, decl->val_len);
        if (decl->important) {
            cbuf_puts(out, "!important");
        }
    }
}

static int css_is_nested_rule_at(const css_char *name, Py_ssize_t len) {
    return css_run_ieq(name, len, "@media") || css_run_ieq(name, len, "@supports") ||
           css_run_ieq(name, len, "@document") || css_run_ieq(name, len, "@-moz-document") ||
           css_run_ieq(name, len, "@container") || css_run_ieq(name, len, "@layer") ||
           css_run_ieq(name, len, "@scope") || css_run_ieq(name, len, "@starting-style");
}

static int css_is_font_feature_block_at(const css_char *name, Py_ssize_t len) {
    return css_run_ieq(name, len, "@stylistic") || css_run_ieq(name, len, "@historical-forms") ||
           css_run_ieq(name, len, "@styleset") || css_run_ieq(name, len, "@character-variant") ||
           css_run_ieq(name, len, "@swash") || css_run_ieq(name, len, "@ornaments") ||
           css_run_ieq(name, len, "@annotation");
}

static void css_parse_declarations(css_buf *pool, cursor *cur, decl_vec *decls, int preserve_names);
static void css_parse_rules(css_buf *pool, cursor *cur, int top, int keyframe, int media, css_buf *out);

/* Whether an @import/@namespace url() keeps its function form. text[start, end) is the url()'s whitespace-trimmed
   interior. A url() with a <url-modifier> after its URL (CSS Values 4 §4.5.4), any content beyond trailing whitespace
   past the quoted or bare URL, keeps it, since the @import grammar (CSS Cascade 5 §3.1) reads a token moved outside the
   url() as a media query, and @namespace reads it as the prefix. So does a bare URL holding a `(`: that makes it a bad
   url (CSS Syntax 3 §4.3.6), which no string spells. A bare URL holding a quote is already a bad-url token. */
static int css_url_keeps_function(const css_char *text, Py_ssize_t start, Py_ssize_t end) {
    if (start >= end) {
        return 0;
    }
    css_char first = text[start];
    if (first == '"' || first == '\'') {
        /* th_minify_css_bytes closes a string the input left open, so a quoted body's closing quote is present; a body
           that ends on it is the bare URL, anything after it (a modifier) leaves a different last byte */
        return text[end - 1] != first;
    }
    for (Py_ssize_t index = start; index < end; index++) {
        css_char character = text[index];
        if ((character > 0 && character <= ' ') || character == 0x7F || character == '(') {
            return 1;
        }
    }
    return 0;
}

/* Whether an @import/@namespace url() token prints as its quoted body, setting [*body_start, *body_end) to the body
   with its whitespace trimmed: it does unless the url() keeps its function form. th_minify_css_bytes closed a url the
   input left open, so the text ends in its `)`. A trailing whitespace after an unescaped `\` is not trimmed (see
   css_minify_url) and stays in the body, where it keeps the function form: without it the `\` would escape the quote
   of the string wrapped around the body. */
static int css_url_unwraps(const css_token *token, Py_ssize_t *body_start, Py_ssize_t *body_end) {
    *body_start = 4;
    *body_end = token->text_len - 1;
    while (*body_start < *body_end && css_is_ws(token->text[*body_start])) {
        (*body_start)++;
    }
    while (*body_end > *body_start && css_is_ws(token->text[*body_end - 1]) &&
           !css_escapes(token->text, *body_end - 1)) {
        (*body_end)--;
    }
    return !css_url_keeps_function(token->text, *body_start, *body_end);
}

/* Whether the space before prelude token index can go because a closed string sits on one side of it: a string ends at
   its quote and nothing reads past one (CSS Syntax 3 §4.3.5). The token before, past whitespace and comments, printed a
   closed string when it is a string token ending in its quote or an @import/@namespace url() printed as its body; a
   string a newline cut short keeps the space after it, the newline having ended it. The caller has written output for
   an earlier token, so the scan back stops on one. Kept out of line: only a space next to a quote reaches it. */
CSS_NOINLINE static int css_prelude_space_optional(const token_vec *vec, Py_ssize_t index, int allow_url_string) {
    Py_ssize_t prev = index - 1;
    while (vec->items[prev].kind == CSS_WS || vec->items[prev].kind == CSS_COMMENT) {
        prev--;
    }
    const css_token *before = &vec->items[prev];
    if (before->kind == CSS_STR) {
        return css_string_closed(before->text, before->text_len);
    }
    Py_ssize_t body_start;
    Py_ssize_t body_end;
    if (before->kind == CSS_URL && allow_url_string && css_url_unwraps(before, &body_start, &body_end)) {
        return 1;
    }
    return vec->items[index].kind == CSS_STR;
}

static CSS_FORCEINLINE void css_insert_space(css_buf *out, Py_ssize_t mark) {
    if (!cbuf_reserve(out, 1)) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;                  /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    memmove(out->data + mark + 1, out->data + mark, (size_t)(out->len - mark) * sizeof(css_char));
    out->data[mark] = ' ';
    out->len++;
}

/* Render an at-rule prelude into out: a leading space unless it opens with '(' or a string, where only @charset keeps
   one, since a stylesheet's encoding is sniffed from the exact bytes `@charset "` (CSS Syntax 3 §3.2). */
static void css_at_prelude(css_buf *pool, token_vec *vec, Py_ssize_t start, Py_ssize_t end, int allow_url_string,
                           const css_char *name, Py_ssize_t name_len, css_buf *out) {
    Py_ssize_t mark = out->len;
    int pending_ws = 0;
    for (Py_ssize_t index = start; index < end; index++) {
        css_token *token = &vec->items[index];
        if (token->kind == CSS_WS) {
            pending_ws = 1;
            continue;
        }
        if (token->kind == CSS_COMMENT) {
            /* a comment separates tokens: dropping it must leave a space so a commented-out `and (` does not glue
               into the function-token `and(` (an invalid media query), matching the declaration-value path */
            pending_ws = 1;
            continue;
        }
        if (token->kind == CSS_URL) {
            /* outside @import/@namespace the url() is part of a tested value (e.g. @supports (background:url(x))), so
               it is minified in place: unwrapping it to a string would change the condition the rule tests */
            Py_ssize_t body_start;
            Py_ssize_t body_end;
            int unwrap = allow_url_string && css_url_unwraps(token, &body_start, &body_end);
            css_char last = out->len > mark ? out->data[out->len - 1] : '(';
            /* a quote no backslash escapes closes a string, and nothing joins a closed string */
            if (pending_ws && !unwrap &&
                ((out->len > mark && css_ends_in_escape(out->data, out->len)) ||
                 (last != '(' && last != ',' && last != '"' && last != '\''))) {
                cbuf_putc(out, ' ');
            }
            pending_ws = 0;
            if (!unwrap) {
                Py_ssize_t off;
                Py_ssize_t len;
                css_minify_url(pool, token->text, token->text_len, &off, &len);
                cbuf_put_run(out, pool->data + off, len);
                continue;
            }
            if (body_end > body_start && (token->text[body_start] == '"' || token->text[body_start] == '\'')) {
                cbuf_put_run(out, token->text + body_start, body_end - body_start);
            } else {
                cbuf_putc(out, '"');
                cbuf_put_run(out, token->text + body_start, body_end - body_start);
                cbuf_putc(out, '"');
            }
            continue;
        }
        if (token->kind == CSS_DELIM && (token->delim == ':' || token->delim == ',')) {
            css_rtrim_name_end(vec->escapes, out);
            cbuf_putc(out, token->delim);
            pending_ws = 0;
            continue;
        }
        if (token->kind == CSS_DELIM && token->delim == '(') {
            if (pending_ws && out->len > mark &&
                (css_ends_in_escape(out->data, out->len) ||
                 (out->data[out->len - 1] != '(' && out->data[out->len - 1] != ',' && out->data[out->len - 1] != '"' &&
                  out->data[out->len - 1] != '\''))) {
                cbuf_putc(out, ' ');
            }
            cbuf_putc(out, '(');
            pending_ws = 0;
            continue;
        }
        if (token->kind == CSS_DELIM && token->delim == ')') {
            css_rtrim_name_end(vec->escapes, out);
            cbuf_putc(out, ')');
            pending_ws = 0;
            continue;
        }
        /* `)and`/`)or` tokenizes the same as `) and`/`) or` (Syntax 3 §4: a ')' then an ident), so the space before a
           combinator after a ')' is dropped; the space *after* it is kept by the '(' branch above, since `and(` would
           otherwise be one function token. */
        const css_char *next_text = token->text;
        Py_ssize_t next_len = token->text_len;
        if (token->kind == CSS_NUM) {
            Py_ssize_t off;
            Py_ssize_t len;
            css_format_dimension(pool, token, 1, NULL, 0, &off, &len);
            next_text = pool->data + off;
            next_len = len;
        }
        int after_paren_combinator =
            out->len > mark && out->data[out->len - 1] == ')' && token->kind == CSS_IDENT &&
            (css_run_ieq(token->text, token->text_len, "and") || css_run_ieq(token->text, token->text_len, "or"));
        int spaced = pending_ws && !after_paren_combinator && out->len > mark && out->data[out->len - 1] != '(' &&
                     out->data[out->len - 1] != ',' && out->data[out->len - 1] != ':' &&
                     !((out->data[out->len - 1] == '"' || out->data[out->len - 1] == '\'' || token->kind == CSS_STR) &&
                       css_prelude_space_optional(vec, index, allow_url_string));
        /* with no source whitespace, shortening a number (dropping a zero unit or sign) can glue it onto the previous
           token to read as one different token (CSS Syntax 3 §9.1), so keep the boundary the value path keeps */
        if (spaced ||
            (out->len > mark && css_would_merge_after(vec->escapes, out->data, out->len, 0, next_text, next_len))) {
            cbuf_putc(out, ' ');
        }
        pending_ws = 0;
        cbuf_put_run(out, next_text, next_len);
    }
    if (out->len <= mark) {
        return;
    }
    if (out->data[mark] == '(') {
        return;
    }
    switch (out->data[mark]) {
    case '"':
    case '\'':
        if (!css_run_ieq(name, name_len, "@charset")) {
            return;
        }
        break;
    default:
        break;
    }
    /* a raw name ending in a hex escape takes the closing space a spelled name already has, so the first pass writes
       what the second pass reads back; only input with an escape can end a name in one */
    if (vec->escapes && css_hex_escape_ends(out->data, mark)) {
        css_insert_space(out, mark);
    }
    css_insert_space(out, mark);
}

/* Write a closer for each block a statement at-rule's prelude leaves open at the end of input, where consuming a simple
   block returns it (CSS Syntax 3 §5.5.9); the `;` ending the stylesheet would otherwise land inside the block. Kept out
   of line: only an at-rule ending the input reaches it. */
CSS_NOINLINE static void css_close_prelude_blocks(token_vec *vec, Py_ssize_t start, Py_ssize_t end, css_buf *out) {
    css_blocks blocks = {.deep = {NULL, 0, 0, vec->oom}};
    css_collect_open_blocks(vec, start, end, 0, &blocks);
    css_blocks_close_at_end(&blocks, out);
}

/* Same-query @media blocks merge only in a rule list at most this deep. Joining two blocks re-minifies their text, and
   blocks that end and start with a nested twin join again one level down, so twins at every level of a nest d deep
   cost about d*d/2 parses of the innermost rules. The cap goes by where a block sits, which minifying does not change,
   so the blocks it leaves apart stay apart on the next pass. */
#define CSS_MAX_MEDIA_MERGE_DEPTH 8

/* Encoding sniffing reads `@charset "` only from a stylesheet's first bytes (CSS Syntax 3 §3.2), and browsers drop a
   @charset anywhere else. Rendering lowercases the name and respaces it, so a rule whose source does not open with
   those exact bytes reads as `@charset "` in the output. css_parse_rules drops such a rule only where it would open
   the output. A rendered prefix of `@charset "` puts the name at eight bytes, so the first token and the two tokens
   after it cover the bytes compared. */
static int css_unsniffed_charset(const css_buf *piece, const token_vec *vec, const css_token *at) {
    if (piece->len < 10 || memcmp(piece->data, "@charset \"", 10) != 0) {
        return 0;
    }
    return at != vec->items || vec->len < 3 || memcmp(vec->items[0].text, "@charset \"", 10) != 0;
}

/* Parse the declaration block of the at-rule called name into out. Kept out of line: the declaration list would sit
   in the frame of every rule list an @media nests in a declaration block. */
CSS_NOINLINE static void css_parse_at_declarations(css_buf *pool, cursor *cur, const css_char *name,
                                                   Py_ssize_t name_len, css_buf *out) {
    decl_vec decls = {NULL, 0, 0, pool->oom, 0};
    int font_feature_block = css_is_font_feature_block_at(name, name_len);
    css_parse_declarations(pool, cur, &decls, font_feature_block);
    css_render_declarations(pool, &decls, cur->baseline, out,
                            font_feature_block                                    ? CSS_DECL_FONT_FEATURE
                            : css_run_ieq(name, name_len, "@font-feature-values") ? CSS_DECL_FONT_VALUES
                                                                                  : CSS_DECL_NORMAL);
    css_free(decls.items);
}

/* Render the at-rule at the cursor into out. Returns -1 for a statement at-rule, the length of the header (name,
   prelude and '{') of an @media block that may merge with a same-query sibling, or 0 for another at-rule with a
   block. */
static CSS_FORCEINLINE Py_ssize_t css_parse_at(css_buf *pool, cursor *cur, css_buf *out, int in_declarations, int top) {
    Py_ssize_t media_head = 0;
    if (cur->index == cur->media_at) {
        /* out is the caller's fresh piece buffer, so it can take over the prelude css_media_continues rendered */
        *out = cur->media_next;
        cur->media_next = (css_buf){NULL, 0, 0, pool->oom};
        cur->index = cur->media_body;
        media_head = out->len;
        css_parse_rules(pool, cur, 0, 0, 1 + top, out);
        cbuf_putc(out, '}');
        return media_head;
    }
    css_token *name_token = &cur->vec->items[cur->index];
    const css_char *name = name_token->text;
    Py_ssize_t name_len = name_token->text_len;
    cur->index++;
    int allow_url_string = css_run_ieq(name, name_len, "@import") || css_run_ieq(name, name_len, "@namespace");
    Py_ssize_t prelude_start = cur->index;
    /* a top-level `}` closes no block, so the prelude reads on through it to a `;` or a block (CSS Syntax 3 §5.5.2):
       ended at the `}`, an at-rule a browser drops would come out as a statement of its own. Behind stray text the
       statement is part of the stray rule's prelude, which the next pass reads to a `;` or `}` like other stray text */
    Py_ssize_t prelude_end = css_read_until(cur, top && !cur->no_top_block ? ";{" : ";{}");
    css_token *token = cursor_peek(cur);
    /* css_read_until stops only on a stop DELIM (or EOF -> NULL peek), so a non-NULL peek is always that DELIM */
    if (token && token->delim == '{') {
        cur->index++;
        for (Py_ssize_t pos = 0; pos < name_len; pos++) {
            cbuf_putc(out, css_lower(name[pos]));
        }
        css_at_prelude(pool, cur->vec, prelude_start, prelude_end, allow_url_string, name, name_len, out);
        cbuf_putc(out, '{');
        int is_keyframes =
            css_run_ieq(name, name_len, "@keyframes") || css_run_ieq(name, name_len, "@-webkit-keyframes") ||
            css_run_ieq(name, name_len, "@-moz-keyframes") || css_run_ieq(name, name_len, "@-o-keyframes");
        if ((is_keyframes || css_is_nested_rule_at(name, name_len)) &&
            (!in_declarations || !css_run_ieq(name, name_len, "@starting-style"))) {
            /* a @keyframes body is a rule list (its "selectors" are keyframe selectors), so parse it as rules -- not as
               a declaration list, which would wrongly join the keyframe blocks with ';'. For @media, out holds the
               rendered prelude, so the inner parse pulls in the rules of an immediately following same-query @media
               (#1065), merging them in this pass instead of leaving adjacent blocks for the next call. */
            media_head =
                css_run_ieq(name, name_len, "@media") && cur->vec->depth <= CSS_MAX_MEDIA_MERGE_DEPTH ? out->len : 0;
            css_parse_rules(pool, cur, 0, is_keyframes, media_head > 0 ? 1 + top : 0, out);
        } else {
            css_parse_at_declarations(pool, cur, name, name_len, out);
        }
        cbuf_putc(out, '}');
        return media_head;
    }
    if (token && token->delim == ';') {
        cur->index++;
    }
    for (Py_ssize_t pos = 0; pos < name_len; pos++) {
        cbuf_putc(out, css_lower(name[pos]));
    }
    css_at_prelude(pool, cur->vec, prelude_start, prelude_end, allow_url_string, name, name_len, out);
    if (token == NULL) {
        css_close_prelude_blocks(cur->vec, prelude_start, prelude_end, out);
    }
    return -1;
}

/* Skip the rest of a block whose '{' the cursor has passed, through its closing '}'. Out of line: only a dropped or
   over-nested block reaches it, and its own copy of css_read_until would keep LTO from inlining the one that reads
   each declaration. */
CSS_NOINLINE static void css_skip_block(cursor *cur) {
    css_read_until(cur, "}");
    if (cur->index < cur->vec->len) {
        cur->index++;
    }
}

/* Skip the rest of a style="" item, up to the `;` that ends it or the end of the value. Out of line for the reason
   css_skip_block is: only an item a {} block or a stray `}` invalidates reaches it. */
CSS_NOINLINE static void css_skip_item(cursor *cur) {
    css_read_until(cur, ";");
}

static int css_style_attr_level(const cursor *cur) {
    return cur->style_attr && cur->vec->depth == 1;
}

/* Skip a block whose '{' the cursor has passed when a bad token invalidates it: one in its prelude [start, end), which
   no selector admits, or one inside the block when the prelude ends in ':'. Such a prelude (`color:{...}`; a custom
   property's block never gets here) is no selector either, so the block reads as a declaration value, which a bad token
   invalidates as a whole. Returns whether it skipped. Out of line: only input with a bad token reaches it. */
CSS_NOINLINE static int css_skip_bad_nested_block(cursor *cur, Py_ssize_t start, Py_ssize_t end) {
    int bad = css_holds_bad(cur->vec, start, end);
    if (!bad && start < end) {
        /* the caller skips leading whitespace and comments, so the backward scan stops at start at the latest */
        Py_ssize_t last = end - 1;
        while (cur->vec->items[last].kind == CSS_WS || cur->vec->items[last].kind == CSS_COMMENT) {
            last--;
        }
        if (cur->vec->items[last].kind == CSS_DELIM && cur->vec->items[last].delim == ':') {
            cursor block = *cur;
            css_skip_block(&block);
            bad = css_holds_bad(cur->vec, cur->index, block.index);
        }
    }
    if (bad) {
        css_skip_block(cur);
    }
    return bad;
}

/* Whether the item at index opens with a custom property name and a colon, which CSS Syntax 3 §5.5.5 makes a
   declaration that is never reparsed as a nested rule. The caller found a `{` after the item's first token, so the
   colon scan past a name stops inside the vector. */
static int css_starts_custom_property(const token_vec *vec, Py_ssize_t index) {
    const css_token *name = &vec->items[index];
    if (name->kind != CSS_IDENT) {
        return 0;
    }
    Py_ssize_t colon = index + 1;
    while (vec->items[colon].kind == CSS_WS || vec->items[colon].kind == CSS_COMMENT) {
        colon++;
    }
    return vec->items[colon].delim == ':' && css_name_is_custom(name->text);
}

/* Append the declaration the tokens [start, end) make, if they make one. Kept out of line: css_parse_declarations
   recurses once per nested block, and the value minifier inlined there would grow every level's frame. */
CSS_NOINLINE static void css_push_declaration(css_buf *pool, token_vec *vec, Py_ssize_t start, Py_ssize_t end,
                                              comp_vec *scratch, decl_vec *decls, int preserve_names) {
    css_decl decl = {0};
    if (css_make_declaration(pool, vec, start, end, scratch, &decl, preserve_names)) {
        decl_vec_push(decls, decl);
    }
}

/* Append the at-rule at the cursor, nested in a declaration list, to decls. Kept out of line for the reason
   css_push_declaration is. */
CSS_NOINLINE static void css_push_nested_at(css_buf *pool, cursor *cur, decl_vec *decls) {
    css_buf nested = {NULL, 0, 0, pool->oom};
    Py_ssize_t kind = css_parse_at(pool, cur, &nested, 1, 0);
    css_decl decl = {0};
    decl.prop_off = pool_run(pool, nested.data, nested.len);
    decl.prop_len = nested.len;
    decl.nested = 1;
    decl.at_statement = kind < 0;
    cbuf_free(&nested);
    decl_vec_push(decls, decl);
}

/* Append the nested rule with the selector tokens [start, end) and the declarations in inner, then free them. Kept out
   of line for the reason css_push_declaration is. */
CSS_NOINLINE static void css_push_nested_rule(css_buf *pool, const cursor *cur, Py_ssize_t start, Py_ssize_t end,
                                              decl_vec *inner, decl_vec *decls) {
    css_buf selector = {NULL, 0, 0, pool->oom};
    css_minify_selector(cur->vec, start, end, 0, &selector);
    css_buf body = {NULL, 0, 0, pool->oom};
    css_render_declarations(pool, inner, cur->baseline, &body, CSS_DECL_NORMAL);
    css_decl decl = {0};
    decl.prop_off = pool->len;
    cbuf_put_run(pool, selector.data, selector.len);
    cbuf_putc(pool, '{');
    cbuf_put_run(pool, body.data, body.len);
    cbuf_putc(pool, '}');
    decl.prop_len = pool->len - decl.prop_off;
    decl.nested = 1;
    css_free(inner->items);
    cbuf_free(&selector);
    cbuf_free(&body);
    decl_vec_push(decls, decl);
}

/* Parse a declaration list (between { }); appends declarations (and nested rules) to decls. */
static void css_parse_declarations(css_buf *pool, cursor *cur, decl_vec *decls, int preserve_names) {
    if (!css_nesting_enter(cur->vec)) {
        /* over-nested: drop this block's remaining declarations rather than recurse into a C stack overflow */
        css_skip_block(cur);
        return;
    }
    /* a bang comment inside the block is written after the rule holding it, since the block's text may be dropped */
    cur->quiet++;
    comp_vec scratch = {NULL, 0, 0, pool->oom}; /* reused across this list's values, freed once below */
    /* A style="" value sits in no block and holds no nested rule, so at its own level a browser reads a declaration
       through its `;` whatever it holds, as the sanitizer and the CSSOM do: a `}` closes nothing there, and the text
       after a {} block is the rest of the declaration that block makes invalid. Ending the item at either would set
       that rest free as a declaration of its own, so it is dropped instead, along with an item a stray `}` cuts
       short. */
    while (cur->index < cur->vec->len) {
        css_token *token = cursor_peek(cur);
        if (token->kind == CSS_WS || token->kind == CSS_COMMENT) {
            cur->index++;
            continue;
        }
        if (token->kind == CSS_DELIM && token->delim == '}') {
            if (css_style_attr_level(cur)) {
                css_skip_item(cur);
                continue;
            }
            cur->index++;
            break;
        }
        if (token->kind == CSS_AT) {
            css_push_nested_at(pool, cur, decls);
            continue;
        }
        Py_ssize_t segment_start = cur->index;
        Py_ssize_t segment_end = css_read_until(cur, ";{}");
        css_token *terminator = cursor_peek(cur);
        /* css_read_until stops only on a stop DELIM (or EOF -> NULL peek), so a non-NULL peek is always that DELIM */
        if (terminator && terminator->delim == '{' && css_starts_custom_property(cur->vec, segment_start)) {
            /* a custom property's value is any token sequence, {} blocks included (CSS Variables 1 §2), so the `{`
               opens a block inside the value */
            segment_end = css_read_until(cur, ";}");
            terminator = cursor_peek(cur);
        }
        if (terminator && terminator->delim == '{') {
            cur->index++;
            int attr = css_style_attr_level(cur);
            if (cur->vec->bad && css_skip_bad_nested_block(cur, segment_start, segment_end)) {
                if (attr) {
                    css_skip_item(cur);
                }
                continue;
            }
            decl_vec inner = {NULL, 0, 0, pool->oom, 0};
            css_parse_declarations(pool, cur, &inner, 0);
            css_push_nested_rule(pool, cur, segment_start, segment_end, &inner, decls);
            if (attr) {
                css_skip_item(cur);
            }
            continue;
        }
        int closed_brace = terminator && terminator->delim == '}';
        if (closed_brace && css_style_attr_level(cur)) {
            css_skip_item(cur);
            continue;
        }
        /* the '{' terminator already returned above, so a non-NULL terminator here is always ';' or '}' */
        if (terminator) {
            cur->index++;
        }
        css_push_declaration(pool, cur->vec, segment_start, segment_end, &scratch, decls, preserve_names);
        if (closed_brace) {
            break;
        }
    }
    css_free(scratch.items);
    cur->quiet--;
    css_nesting_leave(cur->vec);
}

/* A top-level node collected before serialization, so adjacent qualified rules can be merged. is_rule holds a
   selector + rendered body (no braces); otherwise it is opaque text (an at-rule, a bang comment, or stray recovery
   text), which breaks rule adjacency. A statement separator prevents the next node from joining its prelude, and
   stray marks recovered stray text. css_parse_qualified leaves an empty rule unwritten, with the token range of its
   prelude in sel_off and sel_len. */
typedef struct {
    int is_rule;
    /* 1 for stray recovery text; 2 when it is top-level text that opens no rule and a `;` or `}` was consumed after
       it. Fills the padding after is_rule, keeping the item at 64 bytes. */
    int stray;
    Py_ssize_t sel_off;
    Py_ssize_t sel_len;
    Py_ssize_t body_off;
    Py_ssize_t body_len;
    union {
        Py_ssize_t text_off;
        Py_ssize_t prev_live;
    };
    Py_ssize_t text_len;
    unsigned at_statement : 1;
    unsigned dropped : 1;
    unsigned unsniffed : 1;
    /* set by css_drop_repeated_items for a block its table takes */
    unsigned repeatable : 1;
    /* a bang comment css_hoist_bangs wrote: rules merge across it, since a comment takes no part in the cascade */
    unsigned bang : 1;
    unsigned selector_checked : 1;
    unsigned selector_safe : 1;
    unsigned body_checked : 1;
    unsigned body_expensive : 1;
} rule_item;

typedef struct {
    rule_item *items;
    Py_ssize_t len;
    Py_ssize_t cap;
    int *oom;
} rule_vec;

/* Inlined into its callers: out of line, passing the 64-byte item by value costs more than the push. */
static CSS_FORCEINLINE void rule_vec_push(rule_vec *vec, rule_item item) {
    if (vec->len == vec->cap) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)(vec->len + 1), (size_t)vec->cap, 16, sizeof(rule_item), &cap, &bytes);
        if (!grew) {       /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            *vec->oom = 1; /* GCOVR_EXCL_LINE */
            return;        /* GCOVR_EXCL_LINE */
        }
        rule_item *grown = css_realloc(vec->items, bytes);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            *vec->oom = 1;   /* GCOVR_EXCL_LINE */
            return;          /* GCOVR_EXCL_LINE */
        }
        vec->items = grown;
        vec->cap = (Py_ssize_t)cap;
    }
    vec->items[vec->len++] = item;
}

/* Index of the first depth-0 '{' from `from`, or -1. At the top level a qualified rule's prelude runs to this '{'
   (CSS Syntax 3 §5.4.3 consume a qualified rule), so a ';' or '}' before it is a prelude component value, not a
   boundary. */
static Py_ssize_t css_find_top_block(token_vec *vec, Py_ssize_t from) {
    Py_ssize_t parens_open = 0;
    for (Py_ssize_t index = from; index < vec->len; index++) {
        if (vec->items[index].kind != CSS_DELIM) {
            continue;
        }
        css_char delim = vec->items[index].delim;
        if (parens_open == 0 && delim == '{') {
            return index;
        }
        if (delim == '(') {
            parens_open++;
        } else if (delim == ')' && parens_open > 0) {
            parens_open--;
        } else if (delim == '[' || delim == '{') {
            Py_ssize_t found = css_scan_stacked(vec, index, vec->len, parens_open, "{");
            return found < vec->len ? found : -1;
        }
    }
    return -1;
}

/* Length of the run that starts text and opens no rule at the top level: whitespace, comments, `<!--` and `-->`, which
   consume a list of rules skips there (CSS Syntax 3 §5.4.1). */
CSS_NOINLINE static Py_ssize_t css_skip_top_blank(const css_char *text, Py_ssize_t len) {
    Py_ssize_t index = 0;
    while (index < len) {
        if (css_is_ws(text[index])) {
            index++;
        } else if (len - index >= 4 && memcmp(text + index, "<!--", 4) == 0) {
            index += 4;
        } else if (len - index >= 3 && memcmp(text + index, "-->", 3) == 0) {
            index += 3;
        } else if (text[index] == '/' && index + 1 < len && text[index + 1] == '*') {
            /* a comment runs to at least four code points and is closed: th_minify_css_bytes closes one the input
               leaves open */
            index += 4;
            while (text[index - 2] != '*' || text[index - 1] != '/') {
                index++;
            }
        } else {
            break;
        }
    }
    return index;
}

/* Render into item the qualified rule whose prelude is the tokens [prelude_start, prelude_end) and whose block holds
   decls, then free them. Kept out of line: css_parse_rules recurses through css_parse_qualified once per nesting
   level, and the rendering buffers would sit in every level's frame. */
CSS_NOINLINE static void css_render_qualified(css_buf *pool, const cursor *cur, Py_ssize_t prelude_start,
                                              Py_ssize_t prelude_end, int keyframe, decl_vec *decls, rule_item *item) {
    css_buf body = {NULL, 0, 0, pool->oom};
    css_render_declarations(pool, decls, cur->baseline, &body, CSS_DECL_NORMAL);
    if (body.len > 0) {
        /* render the selector straight into the pool (it reads only the source tokens, never the pool scratch),
           which avoids a per-rule temporary buffer allocation; the body needs its own buffer because rendering it
           uses the pool as value scratch, so it is interned afterwards */
        item->sel_off = pool->len;
        css_minify_selector(cur->vec, prelude_start, prelude_end, keyframe, pool);
        item->sel_len = pool->len - item->sel_off;
        /* an empty prelude is not a selector list (CSS Syntax 3 §5.4.3), so the rule is invalid and dropped rather
           than merged into the previous list as an empty entry; lightningcss 1.33.0 and csso 5.0.5 drop it too */
        if (item->sel_len > 0) {
            item->is_rule = 1;
            item->body_off = pool_run(pool, body.data, body.len);
            item->body_len = body.len;
        }
    } else {
        /* an empty rule writes nothing, yet a browser still counts it among the rules an @import has to precede,
           so css_parse_rules gets the prelude's token range to keep the rule where that matters */
        item->sel_off = prelude_start;
        item->sel_len = prelude_end - prelude_start;
    }
    css_free(decls->items);
    cbuf_free(&body);
}

/* Recover the segment [prelude_start, prelude_end), which token (a ';' or '}' stop, or NULL at the end) ends before
   any block, into item. Kept out of line for the reason css_render_qualified is. */
CSS_NOINLINE static void css_recover_stray(css_buf *pool, cursor *cur, int top, const css_token *token,
                                           Py_ssize_t prelude_start, Py_ssize_t prelude_end, rule_item *item) {
    /* A non-NULL token is a ';' or '}' stop (css_parse_qualified takes the '{' case). At the top level both are prelude
       component values, so read on to the block: if one follows, the prelude holds a token no selector list can, so
       the invalid rule is dropped with its block (CSS Syntax 3 §5.4.3), matching lightningcss 1.33.0 and csso 5.0.5.
       With no block it is stray recovery text kept verbatim, and a stray '}' is that text's terminator to consume. */
    if (top && token) {
        Py_ssize_t block = cur->no_top_block ? -1 : css_find_top_block(cur->vec, prelude_end);
        if (block >= 0) {
            cur->index = block + 1;
            css_skip_block(cur);
            return;
        }
        cur->no_top_block = 1;
        if (token->delim == '}') {
            cur->index++;
        }
    }
    if (token && token->delim == ';') {
        cur->index++;
        item->at_statement = !top;
    }
    /* a stray segment with no block: keep its trimmed text verbatim (error recovery). The caller (css_parse_rules)
       consumes leading whitespace/comments before dispatching here, so only the trailing edge needs trimming. */
    Py_ssize_t start = prelude_start;
    Py_ssize_t end = prelude_end;
    while (end > start && cur->vec->items[end - 1].kind == CSS_WS) {
        end--;
    }
    css_buf text = {NULL, 0, 0, pool->oom};
    for (Py_ssize_t index = start; index < end; index++) {
        css_token *piece = &cur->vec->items[index];
        if (css_is_bang(piece) && !cur->quiet) {
            css_put_bang(&text, cur->vec, index);
            continue;
        }
        cbuf_put_run(&text, piece->text, piece->text_len);
        if (piece->kind == CSS_NUM) {
            cbuf_put_run(&text, (piece->text + piece->text_len), piece->unit_len);
        }
    }
    if (!top && prelude_end == cur->vec->len) {
        /* the `}` written for the enclosing block follows, and a block the text leaves open would take it in */
        css_close_raw_blocks(cur->vec, start, end, &text);
    }
    item->text_off = pool_run(pool, text.data, text.len);
    item->text_len = text.len;
    /* With no text that opens a rule before it, the top-level `;` or `}` consumed above is what opened the invalid
       qualified rule that takes in the rest of the sheet, so css_parse_rules has to know it was there. */
    item->stray = top && token && css_skip_top_blank(text.data, text.len) == text.len ? 2 : 1;
    cbuf_free(&text);
}

/* Parse a qualified rule into item (selector + rendered body), or recover a stray segment as opaque text. */
static void css_parse_qualified(css_buf *pool, cursor *cur, int top, int keyframe, rule_item *item) {
    item->is_rule = 0;
    item->dropped = 0;
    item->at_statement = 0;
    item->text_off = 0;
    item->text_len = 0;
    Py_ssize_t prelude_start = cur->index;
    Py_ssize_t prelude_end = css_read_until(cur, "{};");
    css_token *token = cursor_peek(cur);
    /* css_read_until stops only on a stop DELIM (or EOF -> NULL peek), so a non-NULL peek is always that DELIM */
    if (token && token->delim == '{') {
        cur->index++;
        if (cur->vec->bad && css_holds_bad(cur->vec, prelude_start, prelude_end)) {
            css_skip_block(cur);
            return;
        }
        decl_vec decls = {NULL, 0, 0, pool->oom, 0};
        css_parse_declarations(pool, cur, &decls, 0);
        css_render_qualified(pool, cur, prelude_start, prelude_end, keyframe, &decls, item);
        return;
    }
    css_recover_stray(pool, cur, top, token, prelude_start, prelude_end, item);
}

static int rule_run_eq(const css_buf *pool, Py_ssize_t a_off, Py_ssize_t a_len, Py_ssize_t b_off, Py_ssize_t b_len) {
    return a_len == b_len && memcmp(pool->data + a_off, pool->data + b_off, (size_t)a_len * sizeof(css_char)) == 0;
}

/* A rule's selector or body hash for the live-rule set, so a rule whose selector and body are both new skips the
   backward merge scan. The set holds hashes only: a collision costs a scan that merges nothing, never a wrong merge.
   The stylesheet picks its selectors and bodies, so the set hashes under th_name_hash from its first rule, which on
   bodies, hashed eight bytes a round, also costs less than FNV-1a's byte a step. */
static uint32_t css_rule_hash(const css_buf *pool, Py_ssize_t off, Py_ssize_t len) {
    uint32_t hash = css_hash_run(pool->data + off, len, 1);
    return hash | (hash == 0);
}

static int css_rule_hash_seen(const uint32_t *table, size_t mask, uint32_t hash) {
    size_t slot = hash & mask;
    while (table[slot] != 0) {
        if (table[slot] == hash) {
            return 1;
        }
        TH_WORK_STEP();
        slot = (slot + 1) & mask;
    }
    return 0;
}

static void css_rule_hash_add(uint32_t *table, size_t mask, uint32_t hash) {
    size_t slot = hash & mask;
    while (table[slot] != 0 && table[slot] != hash) {
        TH_WORK_STEP();
        slot = (slot + 1) & mask;
    }
    table[slot] = hash;
}

/* Re-minify "prev_body;it_body" so a same-selector merge dedups overlapping declarations the same way one rule would.
 */
static void css_merge_rule_bodies(css_buf *pool, rule_item *prev, const rule_item *it, int baseline, int depth) {
    css_buf combined = {NULL, 0, 0, pool->oom};
    cbuf_put_run(&combined, pool->data + prev->body_off, prev->body_len);
    cbuf_putc(&combined, ';');
    cbuf_put_run(&combined, pool->data + it->body_off, it->body_len);
    /* the merged body parses below the rule list that holds it, so it inherits that list's depth */
    token_vec tokens = {.depth = depth, .oom = pool->oom};
    css_tokenize(combined.data, combined.len, &tokens);
    cursor inner = {&tokens, 0, baseline, -1, 0, {NULL, 0, 0, pool->oom}, 0, 0, 0};
    decl_vec decls = {NULL, 0, 0, pool->oom, 0};
    Py_ssize_t scratch = pool->len;
    css_parse_declarations(pool, &inner, &decls, 0);
    cbuf_free(&inner.media_next);
    css_buf body = {NULL, 0, 0, pool->oom};
    css_render_declarations(pool, &decls, baseline, &body, CSS_DECL_NORMAL);
    /* only decls points at what the parse and render interned, and body is a buffer of its own, so the pool gives that
       scratch back: left there, every merge would hold a parsed copy of the whole body until the call returns */
    pool->len = scratch;
    prev->body_off = pool_run(pool, body.data, body.len);
    prev->body_len = body.len;
    prev->body_checked = 0;
    css_token_vec_free(&tokens);
    css_free(decls.items);
    cbuf_free(&body);
    cbuf_free(&combined);
}

/* A physical-slot cap leaves dropped rules as invisible barriers on the next pass. Bound the live-rule search and stop
   growing a merged run once it reaches 10 KiB: an unbounded same-selector run costs O(n^2) time and memory (~115 KiB of
   CSS reached ~1 GiB). One merge may cross the limit, which keeps later passes from merging a split run. A merge
   re-minifies the whole target, and a rule that repeats the target's declarations never grows it toward that limit, so
   a rule merges only into a target up to 64 times its length: the re-minified bytes stay linear in the input. Shorter
   rules fold into each other first, and the merge back is retried once they add up. */
#define CSS_MAX_MERGE_REACH 256
#define CSS_MAX_MERGED_RUN_LENGTH 10240
#define CSS_MAX_MERGE_RATIO 64

static Py_ssize_t css_merge_attribute_end(const css_char *selector, Py_ssize_t len, Py_ssize_t open) {
    Py_ssize_t index = open + 1;
    Py_ssize_t start = index;
    while (index < len && css_is_ident(selector[index])) { /* GCOVR_EXCL_BR_LINE: unclosed [ */
        index++;
    }
    if (!css_is_ident_string(selector + start, index - start)) {
        return -1;
    }
    while (index < len && css_is_ws(selector[index])) { /* GCOVR_EXCL_BR_LINE: unclosed [ */
        index++;
    }
    if (index < len && selector[index] == ']') { /* GCOVR_EXCL_BR_LINE: unclosed [ */
        return index;
    }
    if (index < len && selector[index] == '=') { /* GCOVR_EXCL_BR_LINE: unclosed [ */
        index++;
    } else if (index + 1 < len && /* GCOVR_EXCL_BR_LINE: unclosed [ */
               (selector[index] == '~' || selector[index] == '|' || selector[index] == '^' || selector[index] == '$' ||
                selector[index] == '*') &&
               selector[index + 1] == '=') {
        index += 2;
    } else {
        return -1;
    }
    if (index < len &&                                         /* GCOVR_EXCL_BR_LINE: unclosed [ */
        (selector[index] == '\'' || selector[index] == '"')) { /* GCOVR_EXCL_BR_LINE: unclosed [ */
        css_char quote = selector[index++];
        while (index < len && selector[index] != quote) { /* GCOVR_EXCL_BR_LINE: unclosed quote */
            if (selector[index] == '\\') {
                index++;
            }
            index++;
        }
        if (index >= len) { /* GCOVR_EXCL_BR_LINE: unclosed quote */
            return -1;      /* GCOVR_EXCL_LINE: the CSS tokenizer consumes the rule on an unclosed quote */
        }
        index++;
    } else {
        start = index;
        while (index < len && css_is_ident(selector[index])) { /* GCOVR_EXCL_BR_LINE: unclosed [ */
            index++;
        }
        if (!css_is_ident_string(selector + start, index - start)) {
            return -1;
        }
    }
    while (index < len && css_is_ws(selector[index])) { /* GCOVR_EXCL_BR_LINE: unclosed [ */
        index++;
    }
    if (index < len && css_lower(selector[index]) == 'i' && /* GCOVR_EXCL_BR_LINE: unclosed [ */
        index + 1 < len &&                                  /* GCOVR_EXCL_BR_LINE: unclosed [ */
        (css_is_ws(selector[index + 1]) || selector[index + 1] == ']')) {
        index++;
        while (index < len && css_is_ws(selector[index])) { /* GCOVR_EXCL_BR_LINE: unclosed [ */
            index++;
        }
    }
    return index < len && selector[index] == ']' ? index : -1; /* GCOVR_EXCL_BR_LINE: unclosed [ */
}

static int css_merge_known_pseudo(const css_char *name, Py_ssize_t len, int element) {
    if (!element && len == 5 && (css_run_ieq(name, len, "hover") || css_run_ieq(name, len, "focus"))) {
        return 1;
    }
    if (!element && len == 6 && css_run_ieq(name, len, "active")) {
        return 1;
    }
    static const char *const classes[] = {
        "active",        "any-link",      "checked",      "default",      "defined",
        "disabled",      "empty",         "enabled",      "first-child",  "first-of-type",
        "focus",         "focus-visible", "focus-within", "hover",        "in-range",
        "indeterminate", "invalid",       "last-child",   "last-of-type", "link",
        "only-child",    "only-of-type",  "optional",     "out-of-range", "placeholder-shown",
        "read-only",     "read-write",    "required",     "root",         "scope",
        "target",        "user-invalid",  "valid",        "visited",      "before",
        "after",         "first-line",    "first-letter"};
    static const char *const elements[] = {"before",      "after",     "first-line", "first-letter",        "marker",
                                           "placeholder", "selection", "backdrop",   "file-selector-button"};
    const char *const *names = element ? elements : classes;
    size_t count = element ? sizeof(elements) / sizeof(elements[0]) : sizeof(classes) / sizeof(classes[0]);
    css_char initial = css_lower(name[0]);
    for (size_t index = 0; index < count; index++) {
        if (initial == (css_char)(unsigned char)names[index][0] && css_run_ieq(name, len, names[index])) {
            return element || index >= count - 4 ? 2 : 1;
        }
    }
    return 0;
}

/* Ordinary selector lists are unforgiving, so merge only selectors this subset can validate. */
static int css_check_selector(const css_buf *pool, const rule_item *rule) {
    const css_char *selector = pool->data + rule->sel_off;
    if ((rule->sel_len == 1 && css_is_name_start(selector[0])) ||
        (rule->sel_len == 2 && (selector[0] == '.' || selector[0] == '#') && css_is_name_start(selector[1]))) {
        return 1;
    }
    Py_ssize_t ident_start = selector[0] == '.' || selector[0] == '#';
    if (css_is_ident_string(selector + ident_start, rule->sel_len - ident_start)) {
        return 1;
    }
    if (selector[0] == '[' && css_merge_attribute_end(selector, rule->sel_len, 0) == rule->sel_len - 1) {
        return 1;
    }
    if (rule->sel_len > 20 && memchr(selector, '(', (size_t)rule->sel_len) != NULL) {
        return 0;
    }
    int arm = 0;
    int combinator = 0;
    int type_allowed = 1;
    int element = 0;
    for (Py_ssize_t index = 0; index < rule->sel_len; index++) {
        css_char ch = selector[index];
        if (css_is_ws(ch)) {
            if (arm && !combinator) { /* GCOVR_EXCL_BR_LINE: normalized space */
                type_allowed = 1;
            }
            continue;
        }
        if (element && ch != ',') {
            return 0;
        }
        if (ch == '[') {
            if ((index = css_merge_attribute_end(selector, rule->sel_len, index)) < 0) {
                return 0;
            }
            arm = 1;
            combinator = 0;
            type_allowed = 0;
            continue;
        }
        if (ch == ':') {
            int double_colon = index + 1 < rule->sel_len && selector[index + 1] == ':';
            Py_ssize_t start = index + 1 + double_colon;
            Py_ssize_t end = start;
            while (end < rule->sel_len && css_is_ident(selector[end])) {
                end++;
            }
            if (!css_is_ident_string(selector + start, end - start)) {
                return 0;
            }
            if (end < rule->sel_len && selector[end] == '(') {
                return 0;
            }
            int kind = css_merge_known_pseudo(selector + start, end - start, double_colon);
            if (!kind) {
                return 0;
            }
            element = kind == 2;
            index = end - 1;
            arm = 1;
            combinator = 0;
            type_allowed = 0;
            continue;
        }
        if (ch == '.' || ch == '#') {
            Py_ssize_t start = index + 1;
            Py_ssize_t end = start;
            while (end < rule->sel_len && css_is_ident(selector[end])) {
                end++;
            }
            if (!css_is_ident_string(selector + start, end - start)) {
                return 0;
            }
            index = end - 1;
            arm = 1;
            combinator = 0;
            type_allowed = 0;
            continue;
        }
        if (ch == '*') {
            if (!type_allowed) {
                return 0;
            }
            arm = 1;
            combinator = 0;
            type_allowed = 0;
            continue;
        }
        if (css_starts_ident(selector, index, rule->sel_len)) {
            Py_ssize_t end = index;
            while (end < rule->sel_len && css_is_ident(selector[end])) {
                end++;
            }
            if (end < rule->sel_len && end - index == 2 && selector[index] == '-' && selector[index + 1] == '-' &&
                (selector[end] == '>' || (selector[end] == ' ' && selector[end + 1] == '>'))) {
                /* a bare -- followed by > retokenizes as CDC; with the space css_minify_selector keeps between the two
                   it is a name, but not one every browser takes as a type selector. The selector is trimmed, so a
                   space in it has a code point after it */
                return 0;
            }
            if (!type_allowed || !css_is_ident_string(selector + index, end - index)) {
                return 0;
            }
            index = end - 1;
            arm = 1;
            combinator = 0;
            type_allowed = 0;
            continue;
        }
        if (ch == '>' || ch == '+' || ch == '~') {
            if (!arm || combinator) {
                return 0;
            }
            combinator = 1;
            type_allowed = 1;
            continue;
        }
        if (ch == ',') {
            if (!arm || combinator) {
                return 0;
            }
            arm = 0;
            type_allowed = 1;
            element = 0;
            continue;
        }
        return 0;
    }
    return arm && !combinator;
}

static int css_selector_merge_safe(const css_buf *pool, rule_item *rule) {
    if (!rule->selector_checked) {
        TH_WORK_STEPS_ADD(rule->sel_len);
        rule->selector_safe = (unsigned)css_check_selector(pool, rule);
        rule->selector_checked = 1;
    }
    return rule->selector_safe;
}

static int css_nested_merge_expensive(const css_buf *pool, rule_item *rule) {
    if (!rule->body_checked) {
        /* Each nested block can trigger another backward search when the target is parsed again. */
        Py_ssize_t cost = rule->body_len;
        for (Py_ssize_t offset = 0; offset < rule->body_len; offset++) {
            if (pool->data[rule->body_off + offset] == '{') {
                cost += CSS_MAX_MERGE_REACH;
            }
        }
        rule->body_expensive = cost > CSS_MAX_MERGED_RUN_LENGTH;
        rule->body_checked = 1;
    }
    return rule->body_expensive;
}

typedef struct {
    Py_ssize_t offset;
    Py_ssize_t length;
} css_type_arm;

static int css_ascii_type_char(css_char character) {
    return (character >= 'a' && character <= 'z') || /* GCOVR_EXCL_BR_LINE: ASCII type proof */
           (character >= 'A' && character <= 'Z') || (character >= '0' && character <= '9') || character == '-' ||
           character == '_';
}

static int css_type_arms(const css_char *selector, Py_ssize_t length, css_type_arm *arms) {
    if (!length) { /* GCOVR_EXCL_BR_LINE: empty rules removed earlier */
        return 0;  /* GCOVR_EXCL_LINE: empty rules removed earlier */
    }
    Py_ssize_t index = 0;
    int count = 0;
    while (index < length && count < 32) {
        Py_ssize_t start = index;
        if (!((selector[index] >= 'a' && selector[index] <= 'z') ||  /* GCOVR_EXCL_BR_LINE: ASCII type proof */
              (selector[index] >= 'A' && selector[index] <= 'Z'))) { /* GCOVR_EXCL_BR_LINE: ASCII type proof */
            return 0;
        }
        while (index < length && css_ascii_type_char(selector[index])) {
            index++;
        }
        arms[count++] = (css_type_arm){start, index - start};
        while (index < length && selector[index] != ',') {
            if (selector[index] == '[') {
                index++;
                Py_ssize_t attribute = index;
                while (index < length &&                       /* GCOVR_EXCL_BR_LINE: unclosed [ */
                       css_ascii_type_char(selector[index])) { /* GCOVR_EXCL_BR_LINE: unclosed [ rejected earlier */
                    index++;
                }
                if (index == attribute || index == length || /* GCOVR_EXCL_BR_LINE: unclosed [ */
                    selector[index] != ']') {                /* GCOVR_EXCL_BR_LINE: unclosed [ rejected earlier */
                    return 0;
                }
                index++;
            } else if (selector[index] == '.' || selector[index] == '#') {
                index++;
                Py_ssize_t qualifier = index;
                while (index < length && css_ascii_type_char(selector[index])) {
                    index++;
                }
                if (index == qualifier) {
                    return 0;
                }
            } else {
                return 0;
            }
        }
        if (index < length) {
            index++;
        }
    }
    return index == length && selector[length - 1] != ',' ? count : 0;
}

/* Distinct explicit type names cannot match one element, even when the declarations use unknown CSS shorthands. */
static int css_type_lists_disjoint(const css_buf *pool, const rule_item *left, const rule_item *right) {
    const css_char *left_selector = pool->data + left->sel_off;
    const css_char *right_selector = pool->data + right->sel_off;
    css_type_arm left_arms[32];
    css_type_arm right_arms[32];
    int left_count = css_type_arms(left_selector, left->sel_len, left_arms);
    int right_count = css_type_arms(right_selector, right->sel_len, right_arms);
    if (!left_count || !right_count) {
        return 0;
    }
    for (int outer = 0; outer < left_count; outer++) {
        for (int inner = 0; inner < right_count; inner++) {
            if (left_arms[outer].length != right_arms[inner].length) {
                continue;
            }
            Py_ssize_t position = 0;
            while (position < left_arms[outer].length &&
                   css_lower(left_selector[left_arms[outer].offset + position]) ==
                       css_lower(right_selector[right_arms[inner].offset + position])) {
                position++;
            }
            if (position == left_arms[outer].length) {
                return 0;
            }
        }
    }
    return 1;
}

typedef struct {
    Py_ssize_t offset;
    Py_ssize_t length;
    uint32_t hash;
} css_custom_name;

static int css_custom_names(const css_char *body, Py_ssize_t length, css_custom_name *names) {
    Py_ssize_t index = 0;
    int count = 0;
    while (index < length && count < 64) {
        Py_ssize_t start = index;
        if (index + 2 >= length || body[index] != '-' || /* GCOVR_EXCL_BR_LINE: invalid decl removed earlier */
            body[index + 1] != '-') {
            return 0;
        }
        index += 2;
        while (index < length &&                   /* GCOVR_EXCL_BR_LINE: invalid name */
               css_ascii_type_char(body[index])) { /* GCOVR_EXCL_BR_LINE: invalid name removed earlier */
            index++;
        }
        if (index == start + 2 || index == length || /* GCOVR_EXCL_BR_LINE: invalid decl removed earlier */
            body[index] != ':') {                    /* GCOVR_EXCL_BR_LINE: invalid decl */
            return 0;                                /* GCOVR_EXCL_LINE: invalid declaration removed earlier */
        }
        /* a filter before the comparison, not a table index, so FNV-1a collisions cost a memcmp each */
        names[count++] = (css_custom_name){start, index - start, css_hash_run(body + start, index - start, 0)};
        index++;
        while (index < length && body[index] != ';') {
            if (body[index] == '\\' || body[index] == '\'' || /* GCOVR_EXCL_BR_LINE: complex value */
                body[index] == '"' ||                         /* GCOVR_EXCL_BR_LINE: quoted value */
                body[index] == '{' || body[index] == '}' ||   /* GCOVR_EXCL_BR_LINE: nested body rejected earlier */
                (body[index] == '/' && index + 1 < length &&  /* GCOVR_EXCL_BR_LINE: comments removed */
                 body[index + 1] == '*')) {                   /* GCOVR_EXCL_LINE: comments removed earlier */
                return 0;
            }
            index++;
        }
        if (index < length) {
            index++;
        }
    }
    return index == length ? count : 0;
}

static int css_custom_bodies_disjoint(const css_buf *pool, const rule_item *left, const rule_item *right) {
    const css_char *left_body = pool->data + left->body_off;
    const css_char *right_body = pool->data + right->body_off;
    css_custom_name left_names[64];
    css_custom_name right_names[64];
    int left_count = css_custom_names(left_body, left->body_len, left_names);
    int right_count = css_custom_names(right_body, right->body_len, right_names);
    if (!left_count || !right_count) {
        return 0;
    }
    for (int outer = 0; outer < left_count; outer++) {
        for (int inner = 0; inner < right_count; inner++) {
            if (left_names[outer].hash == right_names[inner].hash &&
                left_names[outer].length == right_names[inner].length &&
                memcmp(left_body + left_names[outer].offset, right_body + right_names[inner].offset,
                       (size_t)left_names[outer].length) == 0) {
                return 0;
            }
        }
    }
    return 1;
}

/* Merge the rule at index into an earlier live rule: one with the same selector takes its declarations, one with the
   same body its selector. Given end, a run of rules right after index with that body joins the selector too, and *end
   moves past it. Returns the index of the rule merged into, or -1, and sets *rewritten when the merge changed that
   rule's selector or body: a same-selector merge whose declarations were already there leaves it as it was. An
   incomplete shorthand table cannot prove declarations independent, so the scan crosses only distinct type selectors or
   distinct custom-property names, which have no shorthand overlap. A rule an earlier merge dropped is skipped: its
   content now sits in a rule before it. The skip does not count against CSS_MAX_MERGE_REACH, so it also unlinks the
   rule from the prev_live that led to it: each dropped rule is stepped over once, not once per scan, which is
   O(rules^2) over a chain of them. */
static Py_ssize_t css_merge_back(css_buf *pool, rule_vec *items, Py_ssize_t index, Py_ssize_t *end, int *rewritten,
                                 int baseline, int depth) {
    rule_item *it = &items->items[index];
    *rewritten = 0;
    const int nested_body = memchr(pool->data + it->body_off, '{', (size_t)it->body_len) != NULL;
    Py_ssize_t reach = 0;
    Py_ssize_t remaining = CSS_MAX_MERGED_RUN_LENGTH;
    Py_ssize_t *link = &it->prev_live;
    for (Py_ssize_t back = *link; back >= 0; back = *link) {
        TH_WORK_STEP();
        rule_item *target = &items->items[back];
        if (target->dropped) {
            *link = target->prev_live;
            continue;
        }
        if (++reach > CSS_MAX_MERGE_REACH) {
            break;
        }
        if (reach > 1 && nested_body) {
            break;
        }
        if (!target->is_rule) {
            break;
        }
        remaining -= target->sel_len + target->body_len;
        if (remaining < 0) {
            break;
        }
        if (rule_run_eq(pool, target->sel_off, target->sel_len, it->sel_off, it->sel_len)) {
            if (target->body_len / CSS_MAX_MERGE_RATIO > it->body_len || css_nested_merge_expensive(pool, target)) {
                break;
            }
            /* only plain declarations merge to themselves: a nested block or a block-less at-rule is kept twice */
            if (!nested_body && memchr(pool->data + it->body_off, '@', (size_t)it->body_len) == NULL &&
                rule_run_eq(pool, target->body_off, target->body_len, it->body_off, it->body_len)) {
                it->dropped = 1;
                return back;
            }
            Py_ssize_t body_off = target->body_off;
            Py_ssize_t body_len = target->body_len;
            css_merge_rule_bodies(pool, target, it, baseline, depth);
            it->dropped = 1;
            *rewritten = !rule_run_eq(pool, body_off, body_len, target->body_off, target->body_len);
            return back;
        }
        if (rule_run_eq(pool, target->body_off, target->body_len, it->body_off, it->body_len) &&
            css_selector_merge_safe(pool, it) && css_selector_merge_safe(pool, target)) {
            Py_ssize_t length = target->sel_len + 1 + it->sel_len;
            Py_ssize_t stop = index + 1;
            Py_ssize_t between = index - 1;
            while (items->items[between].bang) {
                between--;
            }
            if (end != NULL && back == between) {
                while (stop < items->len) {
                    rule_item *next = &items->items[stop];
                    if (next->bang) {
                        stop++;
                        continue;
                    }
                    if (!next->is_rule ||
                        !rule_run_eq(pool, target->body_off, target->body_len, next->body_off, next->body_len) ||
                        memchr(pool->data + next->sel_off, ',', (size_t)next->sel_len) != NULL ||
                        !css_selector_merge_safe(pool, next)) {
                        break;
                    }
                    if (length >= CSS_MAX_MERGED_RUN_LENGTH) {
                        break;
                    }
                    length += 1 + next->sel_len;
                    stop++;
                }
                *end = stop;
            }
            css_buf selector = {NULL, 0, 0, pool->oom};
            cbuf_reserve(&selector, length);
            cbuf_put_run(&selector, pool->data + target->sel_off, target->sel_len);
            for (Py_ssize_t next = index; next < stop; next++) {
                rule_item *item = &items->items[next];
                if (item->bang) {
                    continue;
                }
                cbuf_putc(&selector, ',');
                cbuf_put_run(&selector, pool->data + item->sel_off, item->sel_len);
                item->dropped = 1;
            }
            target->sel_off = pool_run(pool, selector.data, selector.len);
            target->sel_len = selector.len;
            target->selector_checked = 0;
            cbuf_free(&selector);
            *rewritten = 1;
            return back;
        }
        if (memchr(pool->data + target->body_off, '{', (size_t)target->body_len) != NULL ||
            (!css_type_lists_disjoint(pool, it, target) && !css_custom_bodies_disjoint(pool, it, target))) {
            break;
        }
        link = &target->prev_live;
    }
    return -1;
}

/* Whether text opens with the at-keyword name, which the minifier writes lower-cased, and not a longer name. */
static int css_opens_at(const css_char *text, Py_ssize_t length, const char *name) {
    Py_ssize_t name_len = (Py_ssize_t)strlen(name);
    if (length <= name_len || memcmp(text, name, (size_t)name_len) != 0) {
        return 0;
    }
    css_char next = text[name_len];
    return !css_is_ident(next);
}

/* Whether item is an @media or @supports block, the kinds css_drop_repeated_items drops for a later copy. Style rules
   are left to css_merge_adjacent_rules, which already folds a repeated selector into its later copy, and drops none
   but rules, so no block reaches here dropped. */
static int css_repeatable(const css_buf *pool, const rule_item *item) {
    if (item->is_rule || item->at_statement || item->text_len < 9) {
        return 0;
    }
    const css_char *text = pool->data + item->text_off;
    return text[1] == 'm' ? css_opens_at(text, item->text_len, "@media")
                          : css_opens_at(text, item->text_len, "@supports");
}

/* Whether the copy of a block that a later identical one repeats must stay all the same. A bang comment it holds is
   written once; an @layer inside it declares the layer's order at its first occurrence; and every @font-face
   registers a face of its own rather than overriding an earlier one. */
static int css_repeat_observable(const css_buf *pool, const rule_item *item) {
    const css_char *text = pool->data + item->text_off;
    Py_ssize_t length = item->text_len;
    for (Py_ssize_t index = 0; index + 2 < length; index++) {
        if ((text[index] == '/' && text[index + 1] == '*' && text[index + 2] == '!') ||
            css_opens_at(text + index, length - index, "@layer") ||
            css_opens_at(text + index, length - index, "@font-face")) {
            return 1;
        }
    }
    return 0;
}

/* A css_drop_repeated_items table slot: later is one past the index of the block it holds, 0 while the slot is free. */
typedef struct {
    uint64_t hash;
    Py_ssize_t later;
} css_block_slot;

/* A 64-bit hash of a block's text, eight bytes a step under the per-process key: css_hash_run's byte-at-a-time rounds
   cost more than the rest of css_drop_repeated_items. Two different blocks sharing all 64 bits is as good as never,
   so the table settles a match on the hash and the length and only confirms it on the bytes. */
static uint64_t css_block_hash(const css_char *text, Py_ssize_t len) {
#ifndef CSS_MINIFY_STANDALONE
    uint64_t hash = th_name_hash_key[0] ^ ((uint64_t)len * 0x9E3779B97F4A7C15u);
#else
    uint64_t hash = (uint64_t)len * 0x9E3779B97F4A7C15u;
#endif
    Py_ssize_t index = 0;
    for (; index + 8 <= len; index += 8) {
        uint64_t word;
        memcpy(&word, text + index, 8);
        hash = (hash ^ word) * 0xBF58476D1CE4E5B9u;
    }
    hash ^= hash >> 32;
    /* the last eight bytes, overlapping the words already mixed in: css_repeatable passes no block under nine bytes */
    uint64_t tail;
    memcpy(&tail, text + len - 8, 8);
    hash = (hash ^ tail) * 0x94D049BB133111EBu;
    return hash ^ (hash >> 29);
}

/* Drop an @media or @supports block when an identical one follows it in the same list. The later copy holds the same
   rules under the same condition at a later position, so whatever the earlier copy sets the later one sets too and
   wins over every rule in between: the cascade comes out the same without it. A list holding stray recovery text is
   left alone, as its reparse reads the rules after it, and so are keyframe lists, whose blocks are steps. */
CSS_NOINLINE static void css_drop_repeated_items(css_buf *pool, rule_vec *items) {
    /* Trailing empty recovery delimiters cannot affect the reparse. At least two blocks carry text. */
    Py_ssize_t end = items->len;
    while (!items->items[end - 1].is_rule && items->items[end - 1].text_len == 0) {
        end--;
    }
    size_t candidates = 0;
    for (Py_ssize_t index = 0; index < end; index++) {
        if (items->items[index].stray) {
            return;
        }
        items->items[index].repeatable = (unsigned)css_repeatable(pool, &items->items[index]);
        candidates += items->items[index].repeatable;
    }
    if (candidates < 2) {
        return;
    }
    /* most lists hold a few blocks, which a table on the stack serves without an allocation */
    css_block_slot local[64];
    css_block_slot *table = local;
    size_t cap = 64;
    /* GCOVR_EXCL_BR_START: a table past SIZE_MAX needs a 32-bit build and over 100 million blocks */
    while (cap < candidates * 2 && cap <= SIZE_MAX / 2 / sizeof(css_block_slot)) {
        /* GCOVR_EXCL_BR_STOP */
        cap *= 2;
    }
    if (cap > 64) {
        table = css_malloc(cap * sizeof(css_block_slot));
        if (table == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            *pool->oom = 1;  /* GCOVR_EXCL_LINE: allocation-failure path */
            return;          /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    memset(table, 0, cap * sizeof(css_block_slot));
    size_t mask = cap - 1;
    for (Py_ssize_t index = items->len - 1; index >= 0; index--) {
        rule_item *item = &items->items[index];
        if (!item->repeatable) {
            continue;
        }
        uint64_t hash = css_block_hash(pool->data + item->text_off, item->text_len);
        size_t slot = (size_t)hash & mask;
        while (table[slot].later > 0 && table[slot].hash != hash) {
            TH_WORK_STEP();
            slot = (slot + 1) & mask;
        }
        if (table[slot].later == 0) {
            table[slot].hash = hash;
            table[slot].later = index + 1;
            continue;
        }
        const rule_item *later = &items->items[table[slot].later - 1];
        /* GCOVR_EXCL_BR_START: unequal blocks need a 64-bit collision */
        if (rule_run_eq(pool, later->text_off, later->text_len, item->text_off, item->text_len) &&
            !css_repeat_observable(pool, item)) {
            /* GCOVR_EXCL_BR_STOP */
            item->dropped = 1;
        }
    }
    if (table != local) {
        css_free(table);
    }
}

CSS_NOINLINE static void css_merge_adjacent_rules(css_buf *pool, rule_vec *items, int baseline, int depth) {
    uint32_t *hashes = NULL;
    size_t hash_cap = 0;
    /* GCOVR_EXCL_BR_START: over 134 million rules, 32-bit only; llvm-cov reports this branch on the first line */
    if (items->len > 32 && (size_t)items->len <= SIZE_MAX / 32) {
        /* GCOVR_EXCL_BR_STOP */
        hash_cap = 128;
        while (hash_cap < (size_t)items->len * 4) {
            hash_cap *= 2;
        }
        hashes = css_malloc(hash_cap * sizeof(uint32_t));
        if (hashes != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure falls back to the backward scan */
            memset(hashes, 0, hash_cap * sizeof(uint32_t));
        } else {
            *pool->oom = 1; /* GCOVR_EXCL_LINE: the backward scan below still merges correctly */
        } /* GCOVR_EXCL_LINE: llvm flags the OOM branch's closing brace */
    }
    Py_ssize_t last_live = -1;
    for (Py_ssize_t index = 0; index < items->len; index++) {
        rule_item *it = &items->items[index];
        if (!it->is_rule) {
            /* a dropped block shares prev_live's storage with its text, so no rule may link to it */
            if (!it->bang && !it->dropped) {
                last_live = index;
            }
            continue;
        }
        it->prev_live = last_live;
        uint32_t selector_hash = 0;
        uint32_t body_hash = 0;
        if (hashes != NULL) {
            selector_hash = css_rule_hash(pool, it->sel_off, it->sel_len);
            body_hash = css_rule_hash(pool, it->body_off, it->body_len);
            if (!css_rule_hash_seen(hashes, hash_cap - 1, selector_hash) &&
                !css_rule_hash_seen(hashes, hash_cap - 1, body_hash)) {
                css_rule_hash_add(hashes, hash_cap - 1, selector_hash);
                css_rule_hash_add(hashes, hash_cap - 1, body_hash);
                last_live = index;
                continue;
            }
        }
        Py_ssize_t end = index + 1;
        int rewritten = 0;
        Py_ssize_t merged = css_merge_back(pool, items, index, &end, &rewritten, baseline, depth);
        index = end - 1;
        /* a merge that rewrote the target's selector or body can make it match the rule before it, and the next pass
           would merge those two */
        while (rewritten) {
            Py_ssize_t again = css_merge_back(pool, items, merged, NULL, &rewritten, baseline, depth);
            if (again >= 0) {
                merged = again;
            }
        }
        if (hashes != NULL) {
            if (merged >= 0) {
                selector_hash = css_rule_hash(pool, items->items[merged].sel_off, items->items[merged].sel_len);
                body_hash = css_rule_hash(pool, items->items[merged].body_off, items->items[merged].body_len);
            }
            css_rule_hash_add(hashes, hash_cap - 1, selector_hash);
            css_rule_hash_add(hashes, hash_cap - 1, body_hash);
        }
        if (!it->dropped) {
            last_live = index;
        }
        /* the rewrite loop above drops the rule last_live names when that rule merges further back; its own chain
           leads to the live rule it went into, and no later rule may link to a dropped one */
        while (items->items[last_live].dropped) {
            last_live = items->items[last_live].prev_live;
        }
    }
    css_free(hashes);
}

/* An empty conditional group rule (@media/@supports/@container with a `{}` body) has no effect, so it is dropped. Other
   empty at-rules are kept: an empty @layer still declares its place in the cascade order, and an empty @keyframes still
   fires animation events, so removing either is observable. */
static int css_is_empty_conditional_atrule(const css_char *text, Py_ssize_t len) {
    if (text[len - 1] != '}' || text[len - 2] != '{') {
        return 0;
    }
    Py_ssize_t keyword = 1;
    /* the guard above proved the text ends with a `{}` body, so the scan always stops at the `{` before running off
       the end; no length bound is needed. */
    while (css_is_ident(text[keyword])) {
        keyword++;
    }
    return css_run_ieq(text + 1, keyword - 1, "media") || css_run_ieq(text + 1, keyword - 1, "supports") ||
           css_run_ieq(text + 1, keyword - 1, "container");
}

/* CSS Syntax 3 §5.4.1 skips CDO and CDC only at the top level. */
CSS_NOINLINE static Py_ssize_t css_comment_delim_tokens(const token_vec *vec, Py_ssize_t index) {
    const css_token *token = &vec->items[index];
    if (token->kind == CSS_CDO) {
        return 1;
    }
    return css_is_dashes_name(token) && token->text_len == 2 && index + 1 < vec->len &&
                   vec->items[index + 1].delim == '>'
               ? 2
               : 0;
}

/* Just past an @media block's '}', test whether the next node is another @media with the same query. out holds the
   "@media <query>{" text of the block we are inside and nothing else. Whitespace and ordinary comments are skipped as
   they are between any two rules; a bang comment, a qualified rule, or a different at-rule ends the run, so the cursor
   is restored and 0 returned. On a match the cursor is left just past the following block's '{', so the caller keeps
   collecting its rules into the same list -- merging them in this pass (#1065). A block at the top level skips a
   `<!--` or `-->` there too, as css_parse_rules does. */
static int css_media_continues(cursor *cur, css_buf *pool, css_buf *out, int top) {
    Py_ssize_t restore = cur->index;
    while (cur->index < cur->vec->len) {
        css_token *token = &cur->vec->items[cur->index];
        if (token->kind == CSS_WS) {
            cur->index++;
            continue;
        }
        Py_ssize_t skipped = top ? css_comment_delim_tokens(cur->vec, cur->index) : 0;
        if (skipped > 0) {
            cur->index += skipped;
            continue;
        }
        if (token->kind == CSS_COMMENT) {
            if (css_is_bang(token)) {
                break; /* a bang comment is a barrier between rules, so the blocks do not merge */
            }
            cur->index++;
            continue;
        }
        break;
    }
    css_token *name = cursor_peek(cur);
    /* out starts with the lowercased "@media", so a name of another length can neither match nor be handed over */
    if (!name || name->kind != CSS_AT || name->text_len != 6) {
        cur->index = restore;
        return 0;
    }
    Py_ssize_t name_index = cur->index;
    cur->index++;
    Py_ssize_t prelude_start = cur->index;
    Py_ssize_t prelude_end = css_read_until(cur, ";{}");
    css_token *stop = cursor_peek(cur);
    if (!stop || stop->delim != '{') {
        cur->index = restore;
        return 0;
    }
    css_buf *candidate = &cur->media_next;
    candidate->len = 0;
    for (Py_ssize_t pos = 0; pos < name->text_len; pos++) {
        cbuf_putc(candidate, css_lower(name->text[pos]));
    }
    css_at_prelude(pool, cur->vec, prelude_start, prelude_end, 0, name->text, name->text_len, candidate);
    cbuf_putc(candidate, '{');
    if (candidate->len == out->len && memcmp(candidate->data, out->data, (size_t)out->len * sizeof(css_char)) == 0) {
        cur->index++;
        return 1;
    }
    if (memcmp(candidate->data, out->data, 6 * sizeof(css_char)) == 0) {
        /* the caller parses this @media next and takes over the prelude rendered here rather than reading it twice */
        cur->media_at = name_index;
        cur->media_body = cur->index + 1;
    }
    cur->index = restore;
    return 0;
}

/* Same-query @media blocks joined across dropped nodes: the index of the first block's item, and the blocks' text
   without the closing '}'. */
typedef struct {
    Py_ssize_t item;
    css_buf text;
} media_run;

/* Join piece, an @media block whose header is head long, to the last node pushed to items when that node is an @media
   block with the same header; returns whether it did. A header ends at its first '{' outside parentheses, so only an
   @media block with the same header starts with it. Kept out of line with the run on the heap: css_parse_rules recurses
   per nesting level, so its frame stays as small as a list without a run needs. */
CSS_NOINLINE static int css_join_media(const css_buf *pool, const rule_vec *items, const css_buf *piece,
                                       Py_ssize_t head, media_run **run) {
    /* the last item's text may sit past what a failed growth wrote */
    if (items->len == 0 || *pool->oom) { /* GCOVR_EXCL_BR_LINE: the oom operand is an allocation failure */
        return 0;
    }
    const rule_item *last = &items->items[items->len - 1];
    const css_char *text = pool->data + last->text_off;
    if (last->text_len <= head || text[head - 1] != '{' ||
        memcmp(text, piece->data, (size_t)head * sizeof(css_char)) != 0) {
        return 0;
    }
    if (*run == NULL) {
        *run = css_malloc(sizeof(media_run));
        if (*run == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            *pool->oom = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return 0;       /* GCOVR_EXCL_LINE: the block stays unjoined */
        }
        (*run)->item = items->len - 1;
        (*run)->text = (css_buf){NULL, 0, 0, pool->oom};
        cbuf_put_run(&(*run)->text, text, last->text_len - 1);
    }
    /* a block's last at-statement is rendered without its ';', which the next body must not extend */
    cbuf_putc(&(*run)->text, ';');
    cbuf_put_run(&(*run)->text, piece->data + head, piece->len - head - 1);
    return 1;
}

/* Re-minify the joined text of run into its first block's item, so the later blocks' rules merge with the first
   block's as they would inside one block, then free the run. */
CSS_NOINLINE static void css_rejoin_media(css_buf *pool, cursor *cur, rule_vec *items, media_run *run) {
    cbuf_putc(&run->text, '}');
    /* the block parses where the first one did, so it inherits the rule list's depth */
    token_vec tokens = {.depth = cur->vec->depth, .oom = pool->oom};
    css_tokenize(run->text.data, run->text.len, &tokens);
    cursor inner = {&tokens, 0, cur->baseline, -1, 0, {NULL, 0, 0, pool->oom}, 0, 0, 0};
    css_buf merged = {NULL, 0, 0, pool->oom};
    css_parse_at(pool, &inner, &merged, 0, 0);
    cbuf_free(&inner.media_next);
    rule_item *block = &items->items[run->item];
    Py_ssize_t text_off = pool_run(pool, merged.data, merged.len);
    if (!*pool->oom) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        block->text_off = text_off;
        block->text_len = merged.len;
    }
    css_token_vec_free(&tokens);
    cbuf_free(&merged);
    cbuf_free(&run->text);
    css_free(run);
}

/* Whether node text ends in a code point that css_would_merge cannot judge from its value: an escaped one (`\!`), which
   leaves the last token a name, or whitespace. The text is trimmed, so whitespace there belongs to a token: an escape
   (`\ `, or the whitespace closing a hex escape, CSS Syntax 3 §4.3.7) or a bad string, and a space after it keeps the
   next node out of that token either way. */
static int css_ends_in_name(const css_char *text, Py_ssize_t len) {
    if (css_is_ws(text[len - 1])) {
        return 1;
    }
    Py_ssize_t backslashes = 0;
    while (backslashes < len - 1 && text[len - 2 - backslashes] == '\\') {
        backslashes++;
    }
    return backslashes % 2 == 1;
}

/* Whether text written straight after the len code points of out joins a name whose spelling depends on where it
   ends or starts, so that the next pass, reading the two as one name, spells it differently (css_serialize_name):
   whitespace closes a hex escape only before a hex digit or at the end of a name, a lone `-` or `--` is escaped only
   while nothing follows it, and a name holding an escape is spelled from its decoded whole, where a leading `-`, digit,
   or unit `e` before a digit is escaped only while nothing precedes it. */
static int css_join_respells(const css_char *out, Py_ssize_t len, const css_char *text, Py_ssize_t text_len) {
    Py_ssize_t pos = css_starts_number(text, 0, text_len) ? css_scan_number(text, 0, text_len) : 0;
    while (pos < text_len && text[pos] != '\\' && css_is_ident(text[pos])) {
        pos++;
    }
    if (pos < text_len && text[pos] == '\\') {
        return 1;
    }
    if (css_ends_in_hex_close(out, len)) {
        return !css_is_hex(text[0]);
    }
    /* out[len - 2] is in bounds: this join follows an at-statement, which holds at least two code points */
    return out[len - 1] == '-' && (css_escapes(out, len - 1) || (out[len - 2] == '-' && css_escapes(out, len - 2)));
}

/* Whether text written straight after out spells a `<!--` or `-->` across the join. Apart, the two sides open a
   qualified rule; joined, they are a token the top level skips (CSS Syntax 3 §5.4.1), so what follows would open a
   statement of its own. css_would_merge judges a join by one code point and sees only the `-` `-` splits. */
static int css_joins_comment_delim(const css_char *out, Py_ssize_t out_len, const css_char *text, Py_ssize_t len) {
    css_char last = out[out_len - 1];
    css_char before = out_len > 1 ? out[out_len - 2] : 0;
    if (text[0] == '>') {
        return last == '-' && before == '-';
    }
    if (len > 1 && text[0] == '-' && text[1] == '-') {
        return last == '!' && before == '<';
    }
    return len > 2 && text[0] == '!' && text[1] == '-' && text[2] == '-' && last == '<';
}

/* Whether text opens with an ident followed by `(`, or with `(`: written straight after a name, that `(` makes the two
   one function token (CSS Syntax 3 §4.3.4). */
static int css_opens_function(const css_char *text, Py_ssize_t len) {
    Py_ssize_t pos = 0;
    while (pos < len && css_is_ident(text[pos])) {
        pos++;
    }
    return pos < len && text[pos] == '(';
}

/* Write the separator stray text needs after the node or stray text before it. Kept out of line: only stray text
   reaches it. */
CSS_NOINLINE static void css_join_stray(css_buf *out, int prev_stray, const css_char *text, Py_ssize_t text_len) {
    if (css_hex_escape_ends(out->data, out->len)) {
        /* the `;` or `}` that kept the spelling pass from closing this hex escape is gone, so the next pass does */
        cbuf_putc(out, ' ');
    }
    int joins = prev_stray || css_join_respells(out->data, out->len, text, text_len);
    if ((prev_stray && css_joins_comment_delim(out->data, out->len, text, text_len)) ||
        (joins &&
         css_would_merge_escaped(out->data, out->len, css_ends_in_name(out->data, out->len), text, text_len)) ||
        ((css_ends_in_name(out->data, out->len) || css_is_ident(out->data[out->len - 1])) &&
         css_opens_function(text, text_len))) {
        /* nothing separates a node from the stray text before it, and the next pass reads the two as one stray text:
           a token the two would form there gets spelled as a whole. After an at-statement the two join the same way,
           which keeps the joined name's spelling unless css_join_respells changes it. A name joined to a `(` is spaced
           too: the two form a function token, which takes in the text after it */
        cbuf_putc(out, ' ');
    }
}

/* Append to *held, allocating it on first use, a top-level rule that minifies away: the empty rule with the prelude
   [start, end) as `{}`, or the empty conditional group rule in piece when it is not NULL. Kept out of line with the
   buffer on the heap: only a sheet holding such a rule reaches it, and css_parse_rules recurses per nesting level. */
CSS_NOINLINE static void css_hold_rule(css_buf **held, css_buf *pool, token_vec *vec, Py_ssize_t start, Py_ssize_t end,
                                       const css_buf *piece) {
    if (*held == NULL) {
        *held = css_malloc(sizeof(css_buf));
        if (*held == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            *pool->oom = 1;  /* GCOVR_EXCL_LINE: allocation-failure path */
            return;          /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        **held = (css_buf){NULL, 0, 0, pool->oom};
    }
    if (piece != NULL) {
        /* an @media rule is valid whatever its query, and as written it would join a same-query block next to it on
           the next pass; any valid rule holds its place. The piece is an empty @media, @supports or @container with
           its name lowercased, so its second code point tells them apart */
        if (piece->data[1] == 'm') {
            cbuf_puts(*held, "*{}");
        } else {
            cbuf_put_run(*held, piece->data, piece->len);
        }
        return;
    }
    /* the prelude goes out as written: whether a browser counts the rule depends on its selector being valid, which
       the selector minifier keeps only for a valid one */
    while (vec->items[end - 1].kind == CSS_WS) {
        end--;
    }
    for (Py_ssize_t index = start; index < end; index++) {
        const css_token *token = &vec->items[index];
        cbuf_put_run(*held, token->text, token->text_len);
        if (token->kind == CSS_NUM) {
            cbuf_put_run(*held, token->text + token->text_len, token->unit_len);
        }
    }
    cbuf_putc(*held, '{');
    cbuf_putc(*held, '}');
}

/* Whether the at-keyword name is one a browser honors only ahead of every rule other than @charset, @import, @layer
   and @namespace statements (CSS Cascade 5 §6.1, CSS Namespaces 3 §2). @charset counts once it is the first rule. A
   name left escaped counts too: only @charset keeps its escapes through css_spell_names. */
static int css_orders_rules(const css_char *name, Py_ssize_t len) {
    return css_run_ieq(name, len, "@import") || css_run_ieq(name, len, "@namespace") ||
           css_run_ieq(name, len, "@charset") || memchr(name, '\\', (size_t)len) != NULL;
}

/* Push the rules held so far as one item when the at-statement name is one css_orders_rules names. Kept out of line:
   only a sheet holding such a rule reaches it. */
CSS_NOINLINE static void css_put_held(css_buf *pool, rule_vec *items, css_buf *held, const css_token *name) {
    if (css_orders_rules(name->text, name->text_len)) {
        rule_item kept = {0};
        kept.text_off = pool_run(pool, held->data, held->len);
        kept.text_len = held->len;
        rule_vec_push(items, kept);
        held->len = 0;
    }
}

/* Append the bang comments of tokens [start, end) that no earlier step wrote, so each is written exactly once, after
   the items its step added. Kept out of line: only a sheet with a bang comment reaches it. */
CSS_NOINLINE static void css_hoist_bangs(css_buf *pool, token_vec *vec, Py_ssize_t start, Py_ssize_t end,
                                         rule_vec *items) {
    for (Py_ssize_t index = css_bang_first(vec, start); index < vec->bang_len && vec->bangs[index].index < end;
         index++) {
        css_bang *bang = &vec->bangs[index];
        if (bang->done) {
            continue;
        }
        bang->done = 1;
        rule_item item = {0};
        item.text_off = pool_run(pool, bang->text, bang->text_len);
        item.text_len = bang->text_len;
        item.bang = 1;
        rule_vec_push(items, item);
    }
}

/* Parse the qualified rule at the cursor and push it to items. Returns 0 when it minifies away, after holding its
   prelude at the top level. Kept out of line, so the item sits outside the frame css_parse_rules takes per nesting
   level. */
CSS_NOINLINE static int css_push_qualified(css_buf *pool, cursor *cur, int top, int keyframe, rule_vec *items,
                                           css_buf **held) {
    rule_item item = {0};
    css_parse_qualified(pool, cur, top, keyframe, &item);
    if (item.is_rule || item.text_len > 0 || item.stray == 2) {
        rule_vec_push(items, item);
        return 1;
    }
    if (top && item.sel_len > 0) {
        css_hold_rule(held, pool, cur->vec, item.sel_off, item.sel_off + item.sel_len, NULL);
    }
    return 0;
}

/* A rule list being collected: its items and the state css_parse_rules keeps between steps. */
typedef struct {
    rule_vec items;
    /* css_media_continues folds only blocks that whitespace and comments separate, since it cannot tell a node that
       minifies away, and the blocks it folds may each end and start with a nested same-query block. joinable_at is
       items.len after a dropped node or a folded block boundary; an @media block pushed then that repeats the last
       item's query joins the run, re-minified at the next at-rule or the end of the list. */
    Py_ssize_t joinable_at;
    media_run *run;
    /* at-rule blocks pushed, so a list with fewer than two skips css_drop_repeated_items */
    Py_ssize_t blocks;
    /* Top-level rules that minify away, written back in front of the next statement css_orders_rules names: dropped,
       they would let a browser honor a statement it ignores in the input. Each keeps its prelude, since a browser
       counts only a valid rule. */
    css_buf *held;
} rule_list;

/* Add the at-rule css_parse_at rendered into piece to list; kind is what css_parse_at returned for it. Kept out of
   line, so the item sits outside the frame css_parse_rules takes per nesting level. */
CSS_NOINLINE static void css_push_at(css_buf *pool, cursor *cur, rule_list *list, const css_buf *piece, Py_ssize_t kind,
                                     const css_token *name, int top) {
    /* css_parse_at always emits at least the lowercased at-rule name, so piece is never empty */
    if (css_is_empty_conditional_atrule(piece->data, piece->len)) {
        list->joinable_at = list->items.len;
        if (top) {
            css_hold_rule(&list->held, pool, cur->vec, 0, 0, piece);
        }
        return;
    }
    if (kind > 0 && list->joinable_at == list->items.len &&
        css_join_media(pool, &list->items, piece, kind, &list->run)) {
        return;
    }
    if (list->run != NULL) {
        css_rejoin_media(pool, cur, &list->items, list->run);
        list->run = NULL;
    }
    /* after stray text the statement is a prelude component value either way */
    if (list->held != NULL && list->held->len > 0 && kind < 0 && !cur->no_top_block) {
        css_put_held(pool, &list->items, list->held, name);
    }
    rule_item item = {0};
    item.text_off = pool_run(pool, piece->data, piece->len);
    item.text_len = piece->len;
    item.at_statement = kind < 0;
    item.unsniffed = css_unsniffed_charset(piece, cur->vec, name);
    rule_vec_push(&list->items, item);
    list->blocks += kind >= 0;
}

/* Merge and write the rules list collected, then free it. Kept out of line, so the writer's state sits outside the
   frame css_parse_rules takes per nesting level. */
CSS_NOINLINE static void css_finish_rules(css_buf *pool, cursor *cur, rule_list *list, int top, int keyframe,
                                          Py_ssize_t mark, css_buf *out) {
    if (list->run != NULL) {
        css_rejoin_media(pool, cur, &list->items, list->run);
    }
    if (list->held != NULL) {
        cbuf_free(list->held);
        css_free(list->held);
    }
    /* an item collected after a failed growth may point at pool text that was never written */
    if (*pool->oom) {                /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        css_free(list->items.items); /* GCOVR_EXCL_LINE: allocation-failure path */
        return;                      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* a block dropped for its later copy no longer stands between the rules around it, so they merge in this pass and
       not only when the output is minified again */
    if (!keyframe && list->blocks > 1) {
        css_drop_repeated_items(pool, &list->items);
    }
    css_merge_adjacent_rules(pool, &list->items, cur->baseline, cur->vec->depth);
    int prev_at_statement = 0;
    /* Top-level stray text reads on through the bang comments and at-statements after it when reparsed, and a block
       after it is dropped with it, so only those can follow it. The reparse consumes a `;` between them as stray text
       and drops it, so writing one would change the output of the next pass. */
    int after_stray = 0;
    int prev_stray = 0;
    /* A top-level `;` or `}` that nothing rule-opening preceded was consumed unwritten, and nothing written since opens
       the qualified rule it opened. That rule holds the rest of the sheet, so an at-keyword written next must not start
       a statement of its own (`;@import "a"` imports nothing): the delimiter goes back in front of it. The reparse
       reads the at-statements behind a written delimiter as at-statements again, so they keep their separators. */
    int delim_pending = 0;
    int delim_written = 0;
    int stray_since_delim = 0;
    for (Py_ssize_t index = 0; index < list->items.len; index++) {
        rule_item *item = &list->items.items[index];
        if (item->dropped || (item->unsniffed && top && out->len == 0)) {
            continue;
        }
        if (prev_at_statement && !after_stray) {
            cbuf_putc(out, ';');
        }
        if (item->is_rule) {
            cbuf_put_run(out, pool->data + item->sel_off, item->sel_len);
            cbuf_putc(out, '{');
            cbuf_put_run(out, pool->data + item->body_off, item->body_len);
            cbuf_putc(out, '}');
            prev_at_statement = 0;
            prev_stray = 0;
        } else {
            const css_char *text = pool->data + item->text_off;
            Py_ssize_t lead = delim_pending ? css_skip_top_blank(text, item->text_len) : item->text_len;
            /* a `<!--` or `-->` written first is one the next pass skips before stray text, so it needs the delimiter
               as much as an at-keyword does */
            if (delim_pending && item->text_len > 0 && ((item->stray && lead > 0) || text[0] == '@')) {
                cbuf_putc(out, ';');
                delim_written = 1;
                stray_since_delim = 0;
                prev_stray = 0;
            }
            if (lead < item->text_len) {
                delim_pending = 0;
            }
            if (item->text_len > 0 && (prev_stray || after_stray)) {
                css_join_stray(out, prev_stray, text, item->text_len);
            }
            cbuf_put_run(out, text, item->text_len);
            prev_at_statement = item->at_statement;
            if (item->stray == 2) {
                /* the text opens no rule, so only what was written earlier keeps what follows in one; behind a written
                   delimiter the text still needs its own, or the reparse reads an at-statement after it as its end */
                delim_pending = !after_stray && (!delim_written || item->text_len > 0 || stray_since_delim);
                stray_since_delim = stray_since_delim || item->text_len > 0;
                prev_stray = prev_stray || item->text_len > 0;
            } else {
                prev_stray = top && item->stray;
                after_stray = after_stray || prev_stray;
            }
        }
    }
    if (prev_at_statement && top && !after_stray) {
        /* a stylesheet ending in a statement at-rule keeps its `;`: once another sheet is appended, consume an at-rule
           (CSS Syntax 3 §5.5.2) would otherwise read on into the next rule and take its block */
        cbuf_putc(out, ';');
    }
    /* out holds the list now and the items go with it, so nothing reads what the list put in the pool again; left
       there, a nested block's text would stay once per level it sits below, and once more per re-minified join */
    pool->len = mark;
    css_free(list->items.items);
}

/* Parse a rule list, collecting nodes so adjacent rules can be merged, then serialize. At the top level, declarations
   between rules are stray text; nested (inside an at-block) a '}' ends the list. media is 1 for the list of an @media
   block that may merge with a same-query sibling, 2 when that block sits at the top level. */
static void css_parse_rules(css_buf *pool, cursor *cur, int top, int keyframe, int media, css_buf *out) {
    if (!css_nesting_enter(cur->vec)) {
        /* over-nested: drop the remaining rules rather than overflow the C stack; only a nested call bails, so
           consume its closing brace when the input has one */
        css_skip_block(cur);
        return;
    }
    rule_list list = {.items = {NULL, 0, 0, pool->oom}, .joinable_at = -1};
    Py_ssize_t mark = pool->len;
    /* A step is one node, one skipped run, or one comment, and every bang comment its tokens hold is written after the
       items the step added, so a comment inside a rule the minifier drops still reaches the output. */
    while (cur->index < cur->vec->len) {
        Py_ssize_t step_start = cur->index;
        int ends = 0;
        css_token *token = cursor_peek(cur);
        if (token->kind == CSS_WS || token->kind == CSS_COMMENT) {
            cur->index++;
            goto step_end;
        }
        if (top && !cur->no_top_block &&
            (token->kind == CSS_CDO || (token->kind == CSS_IDENT && token->text[0] == '-'))) {
            Py_ssize_t skipped = css_comment_delim_tokens(cur->vec, cur->index);
            if (skipped > 0) {
                cur->index += skipped;
                goto step_end;
            }
        }
        if (token->kind == CSS_DELIM && token->delim == '}' && !top) {
            cur->index++;
            /* a same-query @media right after this block's '}' is pulled into this rule list so its rules merge
               with ours now, not on the next call (#1065). Stray text that ends this list would become the prelude of
               the first joined rule, so a list that ends in some keeps the next block apart. */
            const rule_item *last = list.items.len > 0 ? &list.items.items[list.items.len - 1] : NULL;
            int ends_in_stray = last != NULL && last->stray && !last->at_statement;
            if (media && !ends_in_stray && css_media_continues(cur, pool, out, media == 2)) {
                list.joinable_at = list.items.len;
                goto step_end;
            }
            ends = 1;
            goto step_end;
        }
        if (token->kind == CSS_AT) {
            css_buf piece = {NULL, 0, 0, pool->oom};
            Py_ssize_t kind = css_parse_at(pool, cur, &piece, 0, top);
            css_push_at(pool, cur, &list, &piece, kind, token, top);
            cbuf_free(&piece);
        } else if (!css_push_qualified(pool, cur, top, keyframe, &list.items, &list.held)) {
            list.joinable_at = list.items.len;
        }
    step_end:
        if (cur->vec->bang_len > 0 && !cur->quiet) {
            css_hoist_bangs(pool, cur->vec, step_start, cur->index, &list.items);
        }
        if (ends) {
            break;
        }
    }
    css_finish_rules(pool, cur, &list, top, keyframe, mark, out);
    css_nesting_leave(cur->vec);
}

#endif /* TURBOHTML_CSS_GRAMMAR_H */
