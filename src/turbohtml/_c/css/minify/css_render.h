#ifndef TURBOHTML_CSS_RENDER_H
#define TURBOHTML_CSS_RENDER_H

/* Collect into blocks the blocks a value's or at-rule prelude's tokens [start, end) leave open: consuming a simple
   block returns it at the end of input (CSS Syntax 3 §5.4.7), so without its closer the `}` ending the rule would land
   inside it. With skip_functions, a function's arguments are skipped, as css_render_components prints them through
   css_emit_function, which closes its own blocks. */
static void css_collect_open_blocks(token_vec *vec, Py_ssize_t start, Py_ssize_t end, int skip_functions,
                                    css_blocks *blocks) {
    Py_ssize_t index = start;
    while (index < end) {
        css_token *token = &vec->items[index];
        if (skip_functions && token->kind == CSS_IDENT && index + 1 < end && vec->items[index + 1].kind == CSS_DELIM &&
            vec->items[index + 1].delim == '(') {
            index = css_match_paren(vec, index + 1, end) + 1;
            continue;
        }
        if (token->kind == CSS_DELIM) {
            css_blocks_step(blocks, token->delim);
        }
        index++;
    }
}

CSS_NOINLINE static void css_close_function_args(token_vec *vec, Py_ssize_t start, Py_ssize_t end, css_buf *args) {
    css_blocks blocks = {.deep = {NULL, 0, 0, args->oom}};
    css_collect_open_blocks(vec, start, end, 1, &blocks);
    css_blocks_close_at_end(&blocks, args);
}

/* Whether the tokens [start, end) of a declaration leave a block open. Kept out of line: only a name that is not one
   ident, and a `!important` ending a stylesheet that runs to the end of the input, reach it. */
CSS_NOINLINE static int css_leaves_block_open(token_vec *vec, Py_ssize_t start, Py_ssize_t end) {
    css_blocks blocks = {.deep = {NULL, 0, 0, vec->oom}};
    css_collect_open_blocks(vec, start, end, 0, &blocks);
    int open = blocks.len > 0;
    cbuf_free(&blocks.deep);
    return open;
}

/* Append a closer component for each bare block a rendered value leaves open. Kept out of line: only a value that runs
   to the end of the input reaches it. */
CSS_NOINLINE static void css_close_bare_blocks(css_buf *pool, token_vec *vec, Py_ssize_t start, Py_ssize_t end,
                                               comp_vec *comps) {
    css_blocks blocks = {.deep = {NULL, 0, 0, pool->oom}};
    css_collect_open_blocks(vec, start, end, 1, &blocks);
    Py_ssize_t closers = pool->len;
    css_blocks_close_at_end(&blocks, pool);
    for (Py_ssize_t index = closers; index < pool->len; index++) {
        css_comp closer = {0};
        closer.off = index;
        closer.len = 1;
        closer.kind = CK_DELIM;
        comp_vec_push(comps, closer);
    }
}

/* Write a closer for each block a raw value leaves open, functions included: the raw path prints a function's `(` as a
   plain delimiter. Kept out of line: only a value that runs to the end of the input reaches it. */
CSS_NOINLINE static void css_close_raw_blocks(token_vec *vec, Py_ssize_t start, Py_ssize_t end, css_buf *out) {
    css_blocks blocks = {.deep = {NULL, 0, 0, vec->oom}};
    css_collect_open_blocks(vec, start, end, 0, &blocks);
    css_blocks_close_at_end(&blocks, out);
}

/* Whether a function name ends in 3d, as translate3d, scale3d and rotate3d do: the cheap test that spares every other
   function the property and name comparisons. */
static int css_is_3d_name(const css_token *name) {
    return name->text_len >= 7 && name->text[name->text_len - 2] == '3' &&
           css_lower(name->text[name->text_len - 1]) == 'd';
}

/* Whether a property is transform, bare or behind a vendor prefix. */
static int css_is_transform_property(const css_calc_context *context) {
    const css_char *prop = context->prop;
    Py_ssize_t length = context->prop_len;
    if (length < 9 || !css_run_ieq(prop + length - 9, 9, "transform")) {
        return 0;
    }
    if (length == 9) {
        return 1;
    }
    Py_ssize_t dash = 1;
    while (dash < length - 10 && prop[dash] != '-') {
        dash++;
    }
    return prop[0] == '-' && dash == length - 10 && prop[dash] == '-';
}

/* Rewrite a rendered 3D transform function, whose text css_render_function writes as `name(...)` with name_len bytes
   of name, when its fixed arguments make it one of the single-axis forms CSS Transforms 2 §13 defines it as:
   translate3d(0,0,z) is translateZ(z), scale3d(1,1,z) scaleZ(z), and rotate3d about a unit axis rotateX(), rotateY()
   or rotateZ(). Each form is the same 3D function by definition, and interpolation converts both to the same
   primitive, so an animation between them runs the same. The 2D forms are left alone: swapping a 3D function for one
   changes whether the box gets a 3D transform. The fixed arguments render as single digits, so they are matched as
   text, and the last argument must hold no comma of its own. */
CSS_NOINLINE static void css_shorten_transform(css_buf *pool, Py_ssize_t off, Py_ssize_t *len, Py_ssize_t name_len,
                                               const css_calc_context *context) {
    css_char *text = pool->data + off;
    Py_ssize_t length = *len;
    const css_char *args = text + name_len + 1;
    Py_ssize_t args_len = length - name_len - 2;
    const char *axis_name = NULL;
    Py_ssize_t fixed = 4;
    /* the arguments rule out most calls, so they are read before the name and the property */
    if (name_len == 11) {
        if (args_len <= fixed || memcmp(args, "0,0,", 4) != 0 || !css_run_ieq(text, name_len, "translate3d")) {
            return;
        }
        axis_name = "translateZ(";
    } else if (name_len == 7) {
        if (args_len <= fixed || memcmp(args, "1,1,", 4) != 0 || !css_run_ieq(text, name_len, "scale3d")) {
            return;
        }
        axis_name = "scaleZ(";
    } else {
        fixed = 6;
        if (name_len != 8 || args_len <= fixed || args[1] != ',' || args[3] != ',' || args[5] != ',') {
            return;
        }
        const char *names[] = {"rotateX(", "rotateY(", "rotateZ("};
        for (Py_ssize_t axis = 0; axis < 3; axis++) {
            css_char digit = args[2 * axis];
            if (digit == '1' && axis_name == NULL) {
                axis_name = names[axis];
            } else if (digit != '0') {
                return;
            }
        }
        if (axis_name == NULL || !css_run_ieq(text, name_len, "rotate3d")) {
            return;
        }
    }
    if (!css_is_transform_property(context)) {
        return;
    }
    int depth = 0;
    for (Py_ssize_t index = fixed; index < args_len; index++) {
        if (args[index] == '(') {
            depth++;
        } else if (args[index] == ')') {
            depth--;
        } else if (args[index] == ',' && depth == 0) {
            return;
        }
    }
    /* every short form is shorter than the prefix it replaces, so the rewrite stays inside the rendered text */
    Py_ssize_t axis_len = (Py_ssize_t)strlen(axis_name);
    Py_ssize_t kept = name_len + 1 + fixed;
    memmove(text + axis_len, text + kept, (size_t)(length - kept) * sizeof(css_char));
    memcpy(text, axis_name, (size_t)axis_len);
    *len = axis_len + length - kept;
}

/* Render a value's tokens [start, end) into components in the pool. A bare `(` or `[` (one not opened by a function)
   reaches the default branch below and prints without its closer, so a value that runs to the end of the input gets the
   closers from css_close_bare_blocks. A value that stops earlier has none open: css_read_until ends a declaration
   before the end of the input only at a `;` or `}` outside every block. */
static CSS_FORCEINLINE void css_render_components(css_buf *pool, token_vec *vec, Py_ssize_t start, Py_ssize_t end,
                                                  int color_mode, int drop_zero_unit, const css_calc_context *context,
                                                  comp_vec *comps) {
    Py_ssize_t index = start;
    int gap = 0;
    while (index < end) {
        css_token *token = &vec->items[index];
        if (token->kind == CSS_WS || token->kind == CSS_COMMENT) {
            gap = 1;
            index++;
            continue;
        }
        css_comp comp = {0};
        comp.spaced = gap;
        gap = 0;
        if (token->kind == CSS_DELIM && (token->delim == ',' || token->delim == '/')) {
            comp.off = pool->len;
            cbuf_putc(pool, token->delim);
            comp.len = 1;
            comp.isfunc = 2;
            comp.kind = CK_SEP;
            comp_vec_push(comps, comp);
            index++;
            continue;
        }
        if (token->kind == CSS_IDENT && index + 1 < end && vec->items[index + 1].kind == CSS_DELIM &&
            vec->items[index + 1].delim == '(') {
            Py_ssize_t close_index = css_match_paren(vec, index + 1, end);
            css_emit_function(pool, vec, index, close_index, context, &comp.off, &comp.len, &comp.kind);
            if (comp.kind == CK_FUNC && css_is_3d_name(&vec->items[index])) {
                css_shorten_transform(pool, comp.off, &comp.len, vec->items[index].text_len, context);
            }
            comp.isfunc = comp.kind == CK_FUNC;
            comp_vec_push(comps, comp);
            index = close_index + 1;
            continue;
        }
        if (token->kind == CSS_NUM) {
            css_format_dimension(pool, token, drop_zero_unit, context->prop, context->prop_len, &comp.off, &comp.len);
            comp.kind = token->unit_len ? CK_DIM : CK_NUM;
        } else if (token->kind == CSS_HASH) {
            if (!css_color_keyword_or_hash(pool, token, color_mode != 0, &comp.off, &comp.len)) {
                comp.off = pool_run(pool, token->text, token->text_len); /* GCOVR_EXCL_LINE: hash always renders */
                comp.len = token->text_len;                              /* GCOVR_EXCL_LINE */
            }
            comp.kind = CK_HASH;
        } else if (token->kind == CSS_IDENT) {
            if (!css_color_keyword_or_hash(pool, token, color_mode == 1, &comp.off, &comp.len)) {
                comp.off = pool_run(pool, token->text, token->text_len);
                comp.len = token->text_len;
            }
            comp.kind = CK_IDENT;
        } else if (token->kind == CSS_URL) {
            css_minify_url(pool, token->text, token->text_len, &comp.off, &comp.len);
            comp.isfunc = 1;
            comp.kind = CK_URL;
        } else if (token->kind == CSS_STR) {
            css_minify_string(pool, token->text, token->text_len, &comp.off, &comp.len);
            comp.kind = CK_STR;
        } else {
            comp.off = pool_run(pool, token->text, token->text_len);
            comp.len = token->text_len;
            comp.kind = CK_DELIM;
        }
        /* every branch above renders at least one char (a delim is text_len 1, a string keeps its quotes, etc.) */
        comp_vec_push(comps, comp);
        index++;
    }
    if (end == vec->len) {
        css_close_bare_blocks(pool, vec, start, end, comps);
    }
}

/* Whether the `u` or `U` component at index is a one-character identifier that a `+` component follows. */
static int css_is_range_u(const css_buf *pool, const comp_vec *comps, Py_ssize_t index) {
    const css_comp *comp = &comps->items[index];
    return comp->kind == CK_IDENT && comp->len == 1 && (pool->data[comp->off] | 0x20) == 'u';
}

static int css_is_plus(const css_buf *pool, const comp_vec *comps, Py_ssize_t index) {
    const css_comp *comp = &comps->items[index];
    return comp->kind == CK_DELIM && comp->len == 1 && pool->data[comp->off] == '+';
}

static int css_is_question(const css_buf *pool, const comp_vec *comps, Py_ssize_t index) {
    const css_comp *comp = &comps->items[index];
    return comp->kind == CK_DELIM && comp->len == 1 && pool->data[comp->off] == '?';
}

/* Whether the component at index is a unicode-range token the tokenizer kept whole: the only delimiter component of
   three or more code points that starts with a `u`. */
static int css_is_range_token(const css_buf *pool, const comp_vec *comps, Py_ssize_t index) {
    const css_comp *comp = &comps->items[index];
    return comp->kind == CK_DELIM && comp->len >= 3 && (pool->data[comp->off] | 0x20) == 'u';
}

/* Whether the source separated the component at index from the one before it in a way the output must keep: a `u`
   and `+` that were apart, a `+` and a hex digit or `?` that were apart after a `u`, or a `?` and a hex digit or `?`
   that were apart. Written with no separator, such a pair reads as a unicode-range token, which only a hex digit
   followed by `?` marks may not continue; a pair the source ran together stays as it was. */
static int css_splits_range(const css_buf *pool, const comp_vec *comps, Py_ssize_t index) {
    const css_comp *comp = &comps->items[index];
    if (!comp->spaced) {
        return 0;
    }
    if (css_is_range_u(pool, comps, index - 1)) {
        return css_is_plus(pool, comps, index);
    }
    const css_char first = pool->data[comp->off];
    if (css_is_range_token(pool, comps, index - 1) || css_is_question(pool, comps, index - 1)) {
        return css_is_hex(first) || first == '?' || first == '-';
    }
    return index >= 2 && css_is_plus(pool, comps, index - 1) && css_is_range_u(pool, comps, index - 2) &&
           (css_is_hex(first) || first == '?');
}

/* Assemble components into the value buffer: a single space between components, except after a function/url/separator,
   before a parenthesised piece, around a bare delimiter, or between a unitless number and a negative unitless one: a
   `-` before a digit starts no unit, so `1-1` reads as two numbers (CSS Syntax 3 §4.3.3). A negative dimension still
   needs a space because `0-1px` is not a valid space-separated CSS value. */
static void css_assemble(css_buf *pool, comp_vec *comps, int escapes, css_buf *out) {
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        css_comp *comp = &comps->items[index];
        if (index > 0) {
            css_comp *prev = &comps->items[index - 1];
            const css_char *text = pool->data + comp->off;
            int starts_paren = text[0] == '('; /* every assembled comp has len >= 1 */
            /* inside an HTML <style>, a joined `</` would start the `</style` end tag */
            int opens_end_tag = pool->data[prev->off + prev->len - 1] == '<' && text[0] == '/';
            int glued = !opens_end_tag && (comp->isfunc == 2 || prev->isfunc == 1 || prev->isfunc == 2 ||
                                           starts_paren || comp->kind == CK_DELIM || prev->kind == CK_DELIM);
            int negative_after_number = comp->kind == CK_NUM &&
                                        (prev->kind == CK_NUM || (prev->kind == CK_DIM && prev->len == 1)) &&
                                        text[0] == '-';
            if (!negative_after_number &&
                (css_splits_range(pool, comps, index) || !glued ||
                 css_would_merge_after(escapes, pool->data + prev->off, prev->len, prev->kind == CK_IDENT,
                                       pool->data + comp->off, comp->len))) {
                cbuf_putc(out, ' ');
            }
        }
        cbuf_put_run(out, pool->data + comp->off, comp->len);
    }
}

/* Property classification for the value pipeline. */
static int css_color_eq_exact_len(const css_char *prop, Py_ssize_t len, const char *name) {
    for (Py_ssize_t index = 0; index < len; index++) {
        if (css_lower(prop[index]) != (css_char)(unsigned char)name[index]) {
            return 0;
        }
    }
    return 1;
}

#define CSS_COLOR_EQ(literal) (len == (Py_ssize_t)(sizeof(literal) - 1) && css_color_eq_exact_len(prop, len, literal))
static int css_prop_color_mode(const css_char *prop, Py_ssize_t len) {
    switch (css_lower(prop[0])) {
    case 'a':
        return CSS_COLOR_EQ("accent-color") ? 2 : 0;
    case 'b':
        if (CSS_COLOR_EQ("background") || CSS_COLOR_EQ("border")) {
            return 2;
        }
        if (CSS_COLOR_EQ("background-color") || CSS_COLOR_EQ("border-color") || CSS_COLOR_EQ("border-top-color") ||
            CSS_COLOR_EQ("border-right-color") || CSS_COLOR_EQ("border-bottom-color") ||
            CSS_COLOR_EQ("border-left-color")) {
            return 1;
        }
        return (CSS_COLOR_EQ("border-top") || CSS_COLOR_EQ("border-right") || CSS_COLOR_EQ("border-bottom") ||
                CSS_COLOR_EQ("border-left") || CSS_COLOR_EQ("border-block") || CSS_COLOR_EQ("border-inline") ||
                CSS_COLOR_EQ("border-block-start") || CSS_COLOR_EQ("border-block-end") ||
                CSS_COLOR_EQ("border-inline-start") || CSS_COLOR_EQ("border-inline-end") || CSS_COLOR_EQ("box-shadow"))
                   ? 2
                   : 0;
    case 'c':
        if (CSS_COLOR_EQ("color") || CSS_COLOR_EQ("caret-color") || CSS_COLOR_EQ("column-rule-color")) {
            return 1;
        }
        return CSS_COLOR_EQ("column-rule") ? 2 : 0;
    case 'f':
        return CSS_COLOR_EQ("fill") || CSS_COLOR_EQ("flood-color") ? 1 : 0;
    case 'l':
        return CSS_COLOR_EQ("lighting-color") ? 1 : 0;
    case 'o':
        if (CSS_COLOR_EQ("outline-color")) {
            return 1;
        }
        return CSS_COLOR_EQ("outline") ? 2 : 0;
    case 's':
        if (CSS_COLOR_EQ("stroke")) {
            return 1;
        }
        if (CSS_COLOR_EQ("stop-color")) {
            return 1;
        }
        return CSS_COLOR_EQ("scrollbar-color") ? 2 : 0;
    case 't':
        if (CSS_COLOR_EQ("text-decoration-color")) {
            return 1;
        }
        if (CSS_COLOR_EQ("text-emphasis-color")) {
            return 1;
        }
        switch (len) {
        case sizeof("text-decoration") - 1:
            return css_color_eq_exact_len(prop, len, "text-decoration") ? 2 : 0;
        case sizeof("text-emphasis") - 1:
            return css_color_eq_exact_len(prop, len, "text-emphasis") ? 2 : 0;
        case sizeof("text-shadow") - 1:
            return css_color_eq_exact_len(prop, len, "text-shadow") ? 2 : 0;
        default:
            return 0;
        }
    default:
        return 0;
    }
}
#undef CSS_COLOR_EQ

/* Render a custom property or otherwise-raw value: collapse whitespace and comments, keep everything else verbatim. */
CSS_NOINLINE static void css_render_raw_value(token_vec *vec, Py_ssize_t start, Py_ssize_t end, css_buf *out) {
    int pending_ws = 0;
    int any_ws = 0;
    int comment_gap = 0;
    int last_is_ident = 0;
    /* 1 after a `u` or `U` identifier, 2 after the `+` that follows one: a comment kept between the pieces of a range
       start, as a separator, stops them reading as a unicode-range token */
    int range_state = 0;
    int after_range = 0;
    Py_ssize_t written = 0;
    for (Py_ssize_t index = start; index < end; index++) {
        css_token *token = &vec->items[index];
        if (token->kind == CSS_WS) {
            pending_ws = 1;
            any_ws = 1;
            continue;
        }
        if (token->kind == CSS_COMMENT) {
            comment_gap = 1;
            continue;
        }
        css_char first = token->text[0];
        int range_split = range_state == 1   ? token->kind == CSS_DELIM && token->delim == '+'
                          : range_state == 2 ? css_is_hex(first) || first == '?'
                          : after_range      ? css_is_hex(first) || first == '?' || first == '-'
                                             : 0;
        if (pending_ws && written > 0) {
            cbuf_putc(out, ' ');
        } else if (written > 0 && comment_gap &&
                   (range_split || css_would_merge_after(vec->escapes, out->data, out->len, last_is_ident, token->text,
                                                         token->text_len))) {
            cbuf_puts(out, "/**/");
        }
        pending_ws = 0;
        comment_gap = 0;
        int is_u = token->kind == CSS_IDENT && token->text_len == 1 && css_lower(token->text[0]) == 'u';
        range_state = range_state == 1 && token->kind == CSS_DELIM && token->delim == '+' ? 2 : is_u;
        after_range = token->kind == CSS_URANGE || (token->kind == CSS_DELIM && token->delim == '?');
        last_is_ident = token->kind == CSS_IDENT;
        if (token->kind == CSS_NUM) {
            cbuf_put_run(out, token->text, token->text_len);
            cbuf_put_run(out, (token->text + token->text_len), token->unit_len);
        } else {
            cbuf_put_run(out, token->text, token->text_len);
        }
        written++;
    }
    /* strip(): trailing space cannot occur (only inserted before a piece); a pure-whitespace value folds to one space
     */
    if (written == 0 && any_ws) {
        cbuf_putc(out, ' ');
    }
    if (end == vec->len) {
        css_close_raw_blocks(vec, start, end, out);
    }
}

static int css_prop_in(const css_char *prop, Py_ssize_t len, const char *const *list, size_t count) {
    css_char first = css_lower(prop[0]);
    for (size_t index = 0; index < count; index++) {
        if (css_run_ieq_first(prop, len, first, list[index])) {
            return 1;
        }
    }
    return 0;
}

static int css_comp_text_eq(const css_buf *pool, const css_comp *left, const css_comp *right) {
    return left->len == right->len &&
           memcmp(pool->data + left->off, pool->data + right->off, (size_t)left->len * sizeof(css_char)) == 0;
}

static int css_comp_kw(const css_buf *pool, const css_comp *comp, const char *keyword) {
    return comp->kind == CK_IDENT && comp_ieq(pool, comp, keyword);
}

static void css_set_comp(css_buf *pool, css_comp *comp, const char *text, css_compkind kind) {
    comp->off = pool_cstr(pool, text);
    comp->len = (Py_ssize_t)strlen(text);
    comp->isfunc = 0;
    comp->kind = kind;
}

CSS_NOINLINE static int css_comp_is_zero(const css_buf *pool, const css_comp *comp) {
    if (comp->kind == CK_NUM) {
        return comp->len == 1 && pool->data[comp->off] == '0';
    }
    if (comp->kind != CK_DIM) {
        return 0;
    }
    if (comp->len == 3 && pool->data[comp->off] == '0' && pool->data[comp->off + 1] == 'p' &&
        pool->data[comp->off + 2] == 'x') {
        return 1;
    }
    char buffer[64];
    Py_ssize_t written = 0;
    for (Py_ssize_t index = 0; index < comp->len && written < 63; index++) {
        css_char character = pool->data[comp->off + index];
        if (character == '%') {
            break;
        }
        buffer[written++] = (char)character; /* numeric/percentage value text is ASCII only */
    }
    buffer[written] = '\0';
    char *unit;
    if (strtod(buffer, &unit) != 0.0) {
        return 0;
    }
    Py_ssize_t number_len = (Py_ssize_t)(unit - buffer);
    return css_unit_zero_droppable(pool->data + comp->off + number_len, comp->len - number_len);
}

/* Replace an ident component naming a color with its shortest hash. */
static void css_minify_color_comp(css_buf *pool, css_comp *comp) {
    if (comp->kind != CK_IDENT) {
        return;
    }
    Py_ssize_t off;
    Py_ssize_t len;
    if (css_name_to_hex(pool, pool->data + comp->off, comp->len, &off, &len)) {
        comp->off = off;
        comp->len = len;
        comp->kind = CK_HASH;
        comp->isfunc = 0;
    }
}

static const char *const CSS_BOX_PROPS[] = {"margin", "padding",       "border-width",  "border-style",
                                            "inset",  "border-radius", "scroll-margin", "scroll-padding",
                                            "gap",    "grid-gap",      "overflow",      "overscroll-behavior"};
static const char *const CSS_TWO_VALUE_BOX_PROPS[] = {"gap", "grid-gap", "overflow", "overscroll-behavior"};

static const char *const CSS_CURRENTCOLOR_INIT[] = {"border-left-color",     "border-right-color",
                                                    "border-top-color",      "border-bottom-color",
                                                    "text-decoration-color", "text-emphasis-color"};

static const char *const CSS_SINGLE_COLOR[] = {"color", "caret-color", "outline-color",
                                               "fill",  "stroke",      "background-color"};

CSS_NOINLINE static int css_box_is_wide_keyword(const css_buf *pool, const css_comp *comp) {
    return css_comp_kw(pool, comp, "inherit") || css_comp_kw(pool, comp, "initial") ||
           css_comp_kw(pool, comp, "unset") || css_comp_kw(pool, comp, "revert") ||
           css_comp_kw(pool, comp, "revert-layer");
}

/* Collapse a 2-4 value box shorthand (margin/padding/...) when the mirrored edges are equal. */
static void css_handle_box(const css_buf *pool, comp_vec *comps) {
    /* dispatched only when the value has no separator (css_apply_handler), so no component is a CK_SEP here */
    Py_ssize_t count = comps->len;
    if (count < 2 || count > 4) {
        return;
    }
    for (Py_ssize_t index = 0; index < count; index++) {
        css_compkind kind = comps->items[index].kind;
        if (kind != CK_IDENT && kind != CK_NUM && kind != CK_DIM) {
            return;
        }
    }
    if (count == 4 && css_comp_text_eq(pool, &comps->items[3], &comps->items[1])) {
        count = 3;
    }
    if (count == 3 && css_comp_text_eq(pool, &comps->items[2], &comps->items[0])) {
        count = 2;
    }
    if (count == 2 && css_comp_text_eq(pool, &comps->items[1], &comps->items[0])) {
        css_comp *first = &comps->items[0];
        if (first->len >= 5 && css_box_is_wide_keyword(pool, first)) {
            return;
        }
        count = 1;
    }
    comps->len = count;
}

static void css_handle_font_weight(css_buf *pool, comp_vec *comps) {
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        css_comp *comp = &comps->items[index];
        if (css_comp_kw(pool, comp, "normal")) {
            css_set_comp(pool, comp, "400", CK_NUM);
        } else if (css_comp_kw(pool, comp, "bold")) {
            css_set_comp(pool, comp, "700", CK_NUM);
        }
    }
}

static void css_handle_flex_basis(css_buf *pool, comp_vec *comps) {
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        css_comp *comp = &comps->items[index];
        if (css_comp_kw(pool, comp, "initial")) {
            css_set_comp(pool, comp, "auto", CK_IDENT);
        } else if (pool->data[comp->off + comp->len - 1] != '%' && css_comp_is_zero(pool, comp)) {
            /* a 0% basis resolves against an indefinite container to content, a zero length does not */
            css_set_comp(pool, comp, "0", CK_NUM);
        }
    }
}

static void css_handle_flex_grow(css_buf *pool, comp_vec *comps) {
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        if (css_comp_kw(pool, &comps->items[index], "initial")) {
            css_set_comp(pool, &comps->items[index], "0", CK_NUM);
        }
    }
}

static void css_handle_flex_shrink(css_buf *pool, comp_vec *comps) {
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        if (css_comp_kw(pool, &comps->items[index], "initial")) {
            css_set_comp(pool, &comps->items[index], "1", CK_NUM);
        }
    }
}

static void css_handle_color_single(css_buf *pool, comp_vec *comps, const css_char *prop, Py_ssize_t prop_len) {
    int currentcolor_init =
        css_prop_in(prop, prop_len, CSS_CURRENTCOLOR_INIT, sizeof(CSS_CURRENTCOLOR_INIT) / sizeof(char *));
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        css_comp *comp = &comps->items[index];
        if (comp->kind == CK_SEP) {
            continue;
        }
        if (currentcolor_init && css_comp_kw(pool, comp, "currentcolor")) {
            css_set_comp(pool, comp, "initial", CK_IDENT);
            continue;
        }
        css_minify_color_comp(pool, comp);
    }
}

static Py_ssize_t css_func_name_len(const css_buf *pool, const css_comp *comp) {
    Py_ssize_t length = 0;
    while (pool->data[comp->off + length] != '(') {
        length++;
    }
    return length;
}

CSS_NOINLINE static int css_text_decoration_drop_safe(css_buf *pool, const comp_vec *comps) {
    if (comps->len == 2 && comps->items[0].kind == CK_IDENT && comps->items[1].kind == CK_IDENT &&
        ((css_comp_kw(pool, &comps->items[0], "none") && css_comp_kw(pool, &comps->items[1], "solid")) ||
         (css_comp_kw(pool, &comps->items[0], "solid") && css_comp_kw(pool, &comps->items[1], "none")))) {
        return 1;
    }
    int none = 0;
    int solid = 0;
    int currentcolor = 0;
    int other_lines = 0;
    int other_styles = 0;
    int other_colors = 0;
    Py_ssize_t last_line = -1;
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        const css_comp *comp = &comps->items[index];
        if (comp->kind == CK_SEP) {
            return 0;
        }
        if (comp->kind == CK_FUNC) {
            static const char *const color_funcs[] = {"rgb",       "rgba",       "hsl",        "hsla",  "hwb",
                                                      "lab",       "lch",        "oklab",      "oklch", "color",
                                                      "color-mix", "light-dark", "device-cmyk"};
            static const char *const length_funcs[] = {"calc", "min", "max", "clamp"};
            const css_char *name = pool->data + comp->off;
            Py_ssize_t name_len = css_func_name_len(pool, comp);
            if (css_prop_in(name, name_len, color_funcs, sizeof(color_funcs) / sizeof(char *))) {
                other_colors++;
            } else if (!css_prop_in(name, name_len, length_funcs, sizeof(length_funcs) / sizeof(char *))) {
                return 0;
            }
            continue;
        }
        if (comp->kind == CK_IDENT) {
            if (css_comp_kw(pool, comp, "none")) {
                none++;
            } else if (css_comp_kw(pool, comp, "solid")) {
                solid++;
            } else if (css_comp_kw(pool, comp, "currentcolor")) {
                currentcolor++;
            } else if (css_comp_kw(pool, comp, "underline") || css_comp_kw(pool, comp, "overline") ||
                       css_comp_kw(pool, comp, "line-through") || css_comp_kw(pool, comp, "blink") ||
                       css_comp_kw(pool, comp, "spelling-error") || css_comp_kw(pool, comp, "grammar-error")) {
                if (last_line >= 0 && index != last_line + 1) {
                    return 0;
                }
                last_line = index;
                other_lines++;
            } else if (css_comp_kw(pool, comp, "double") || css_comp_kw(pool, comp, "dotted") ||
                       css_comp_kw(pool, comp, "dashed") || css_comp_kw(pool, comp, "wavy")) {
                other_styles++;
            } else if (css_comp_kw(pool, comp, "inherit") || css_comp_kw(pool, comp, "initial") ||
                       css_comp_kw(pool, comp, "unset") || css_comp_kw(pool, comp, "revert") ||
                       css_comp_kw(pool, comp, "revert-layer")) {
                return 0;
            } else if (!css_comp_kw(pool, comp, "auto") && !css_comp_kw(pool, comp, "from-font")) {
                other_colors++;
            }
        } else if (comp->kind == CK_HASH) {
            other_colors++;
        } else if (comp->kind != CK_DIM && comp->kind != CK_NUM) {
            return 0;
        }
    }
    return none <= 1 && solid <= 1 && currentcolor <= 1 && (!none || !other_lines) && (!solid || !other_styles) &&
           (!currentcolor || !other_colors);
}

static int css_text_emphasis_ident_role(css_buf *pool, const css_comp *comp) {
    switch (comp->len) {
    case 3:
        return css_comp_kw(pool, comp, "dot");
    case 4:
        return css_comp_kw(pool, comp, "open");
    case 5:
        return css_comp_kw(pool, comp, "unset") ? 2 : 0;
    case 6:
        switch (css_lower(pool->data[comp->off])) {
        case 'c':
            return css_comp_kw(pool, comp, "circle");
        case 'f':
            return css_comp_kw(pool, comp, "filled");
        case 's':
            return css_comp_kw(pool, comp, "sesame");
        case 'r':
            return css_comp_kw(pool, comp, "revert") ? 2 : 0;
        default:
            return 0;
        }
    case 7:
        return css_comp_kw(pool, comp, "inherit") || css_comp_kw(pool, comp, "initial") ? 2 : 0;
    case 8:
        return css_comp_kw(pool, comp, "triangle");
    case 12:
        return css_comp_kw(pool, comp, "revert-layer") ? 2 : 0;
    case 13:
        return css_comp_kw(pool, comp, "double-circle");
    default:
        return 0;
    }
}

CSS_NOINLINE static int css_text_emphasis_drop_safe(css_buf *pool, const comp_vec *comps) {
    static const char *const color_funcs[] = {"rgb",   "rgba",  "hsl",   "hsla",      "hwb",        "lab",        "lch",
                                              "oklab", "oklch", "color", "color-mix", "light-dark", "device-cmyk"};
    int none = 0;
    int currentcolor = 0;
    int other_style = 0;
    int other_color = 0;
    int color_after_style = 0;
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        const css_comp *comp = &comps->items[index];
        if (comp->kind == CK_SEP) {
            return 0;
        }
        if (comp->kind == CK_IDENT) {
            if (css_comp_kw(pool, comp, "none")) {
                none++;
            } else if (css_comp_kw(pool, comp, "currentcolor")) {
                currentcolor++;
                color_after_style = other_style > 0;
            } else {
                int role = css_text_emphasis_ident_role(pool, comp);
                if (role == 1) {
                    if (color_after_style) {
                        return 0;
                    }
                    other_style++;
                } else if (role == 2) {
                    return 0;
                } else {
                    other_color++;
                }
            }
        } else if (comp->kind == CK_HASH) {
            other_color++;
        } else if (comp->kind == CK_STR) {
            other_style++;
        } else if (comp->kind == CK_FUNC) {
            Py_ssize_t name_len = css_func_name_len(pool, comp);
            if (!css_prop_in(pool->data + comp->off, name_len, color_funcs, sizeof(color_funcs) / sizeof(char *))) {
                return 0;
            }
            other_color++;
        } else {
            return 0;
        }
    }
    return none <= 1 && currentcolor <= 1 && (!none || !other_style) && (!currentcolor || !other_color);
}

CSS_NOINLINE static int css_border_has_other_style(const css_buf *pool, const comp_vec *comps, Py_ssize_t dropped,
                                                   int outline) {
    static const char *const styles[] = {"none",   "hidden", "dotted", "dashed", "solid",
                                         "double", "groove", "ridge",  "inset",  "outset"};
    static const char *const dynamic_funcs[] = {"var", "env", "attr"};
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        TH_WORK_STEP();
        if (index == dropped) {
            continue;
        }
        const css_comp *comp = &comps->items[index];
        if (comp->kind == CK_IDENT && comp->len >= 4 && comp->len <= 6 &&
            (css_prop_in(pool->data + comp->off, comp->len, styles, sizeof(styles) / sizeof(char *)) ||
             (outline && css_comp_kw(pool, comp, "auto")))) {
            return 1;
        }
        if (comp->kind == CK_FUNC && css_prop_in(pool->data + comp->off, css_func_name_len(pool, comp), dynamic_funcs,
                                                 sizeof(dynamic_funcs) / sizeof(char *))) {
            return 1;
        }
    }
    return 0;
}

static CSS_FORCEINLINE int css_border_has_other_width(const css_buf *pool, const comp_vec *comps, Py_ssize_t dropped) {
    static const char *const widths[] = {"thin", "medium", "thick"};
    static const char *const width_funcs[] = {"calc", "min", "max", "clamp", "var", "env", "attr"};
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        TH_WORK_STEP();
        if (index == dropped) {
            continue;
        }
        const css_comp *comp = &comps->items[index];
        if (comp->kind == CK_NUM || comp->kind == CK_DIM) {
            return 1;
        }
        if (comp->kind == CK_IDENT &&
            css_prop_in(pool->data + comp->off, comp->len, widths, sizeof(widths) / sizeof(char *))) {
            return 1;
        }
        if (comp->kind == CK_FUNC && css_prop_in(pool->data + comp->off, css_func_name_len(pool, comp), width_funcs,
                                                 sizeof(width_funcs) / sizeof(char *))) {
            return 1;
        }
    }
    return 0;
}

static CSS_FORCEINLINE int css_border_maybe_color(const css_buf *pool, const css_comp *comp) {
    static const char *const non_colors[] = {"solid", "none",  "hidden", "dotted", "dashed", "double", "groove",
                                             "ridge", "inset", "outset", "thin",   "medium", "thick",  "auto"};
    static const char *const width_funcs[] = {"calc", "min", "max", "clamp"};
    if (comp->kind == CK_IDENT) {
        if (comp->len < 4 || comp->len > 6) {
            return 1;
        }
        if (comp->len == 5 && comp_ieq(pool, comp, "solid")) {
            return 0;
        }
    }
    return comp->kind != CK_NUM && comp->kind != CK_DIM &&
           (comp->kind != CK_IDENT ||
            !css_prop_in(pool->data + comp->off, comp->len, non_colors, sizeof(non_colors) / sizeof(char *))) &&
           (comp->kind != CK_FUNC || !css_prop_in(pool->data + comp->off, css_func_name_len(pool, comp), width_funcs,
                                                  sizeof(width_funcs) / sizeof(char *)));
}

static CSS_FORCEINLINE int css_border_has_other_color(const css_buf *pool, const comp_vec *comps, Py_ssize_t dropped) {
    if (comps->len == 2) {
        return css_border_maybe_color(pool, &comps->items[1 - dropped]);
    }
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        TH_WORK_STEP();
        if (index != dropped && css_border_maybe_color(pool, &comps->items[index])) {
            return 1;
        }
    }
    return 0;
}

static void css_handle_color_drop(css_buf *pool, comp_vec *comps, const css_char *prop, Py_ssize_t prop_len) {
    static const char *const border_drop[] = {"none", "currentcolor", "medium"};
    static const char *const outline_drop[] = {"none", "medium"};
    static const char *const column_drop[] = {"currentcolor", "none", "medium"};
    static const char *const decoration_drop[] = {"currentcolor", "none", "solid"};
    static const char *const emphasis_drop[] = {"currentcolor", "none"};
    const char *const *drop = border_drop;
    size_t drop_count = 3;
    if (css_run_ieq(prop, prop_len, "outline")) {
        drop = outline_drop;
        drop_count = 2;
    } else if (css_run_ieq(prop, prop_len, "column-rule")) {
        drop = column_drop;
    } else if (css_run_ieq(prop, prop_len, "text-decoration")) {
        if (comps->len > 1 && !css_text_decoration_drop_safe(pool, comps)) {
            return;
        }
        drop = decoration_drop;
    } else if (css_run_ieq(prop, prop_len, "text-emphasis")) {
        if (comps->len == 2) {
            const css_comp *first = &comps->items[0];
            const css_comp *second = &comps->items[1];
            Py_ssize_t keep = -1;
            int minify_color = 1;
            if (first->kind == CK_IDENT) {
                if (first->len == 4 && css_comp_kw(pool, first, "none")) {
                    if (second->kind == CK_HASH ||
                        (second->kind == CK_IDENT && !css_comp_kw(pool, second, "none") &&
                         !css_comp_kw(pool, second, "currentcolor") && !css_text_emphasis_ident_role(pool, second))) {
                        keep = 1;
                        minify_color = second->kind == CK_IDENT;
                    }
                } else if (first->len == 12 && css_comp_kw(pool, first, "currentcolor")) {
                    if (second->kind == CK_STR ||
                        (second->kind == CK_IDENT && css_text_emphasis_ident_role(pool, second) == 1)) {
                        keep = 1;
                        minify_color = 0;
                    }
                }
            }
            if (keep < 0 && second->kind == CK_IDENT) {
                if (second->len == 4 && css_comp_kw(pool, second, "none")) {
                    if (first->kind == CK_HASH ||
                        (first->kind == CK_IDENT && !css_comp_kw(pool, first, "none") &&
                         !css_comp_kw(pool, first, "currentcolor") && !css_text_emphasis_ident_role(pool, first))) {
                        keep = 0;
                        minify_color = first->kind == CK_IDENT;
                    }
                } else if (second->len == 12 && css_comp_kw(pool, second, "currentcolor")) {
                    if (first->kind == CK_STR ||
                        (first->kind == CK_IDENT && css_text_emphasis_ident_role(pool, first) == 1)) {
                        keep = 0;
                        minify_color = 0;
                    }
                }
            }
            if (keep >= 0) {
                css_comp value = comps->items[keep];
                if (minify_color) {
                    css_minify_color_comp(pool, &value);
                }
                comps->items[0] = value;
                comps->len = 1;
                return;
            }
        }
        if (comps->len > 1 && !css_text_emphasis_drop_safe(pool, comps)) {
            return;
        }
        drop = emphasis_drop;
        drop_count = 2;
    }
    Py_ssize_t write = 0;
    int any_value = 0;
    /* A rival scan walks the value, so each answer is computed once per value (-1 is not yet scanned) instead of once
       per keyword. It holds for later keywords of the same kind: a kept keyword is the rival a later one finds, and a
       keyword that finds no rival means no later keyword of its kind exists. */
    int other_style = -1;
    int other_width = -1;
    int other_color = -1;
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        css_comp comp = comps->items[index];
        if (comp.kind == CK_SEP) {
            comps->items[write++] = comp;
            continue;
        }
        if (comp.kind == CK_IDENT) {
            if (comp.len == 4 && comps->len > 1 && drop != decoration_drop && drop != emphasis_drop &&
                comp_ieq(pool, &comp, "none")) {
                const css_comp *other = comps->len == 2 ? &comps->items[1 - index] : NULL;
                if (!other || other->kind == CK_FUNC ||
                    (other->kind == CK_IDENT && other->len >= 4 && other->len <= 6)) {
                    if (other_style < 0) {
                        other_style = css_border_has_other_style(pool, comps, index, drop == outline_drop);
                    }
                    if (other_style) {
                        comps->items[write++] = comp;
                        any_value = 1;
                    }
                }
                continue;
            }
            int dropped = 0;
            for (size_t which = 0; which < drop_count; which++) {
                if (comp_ieq(pool, &comp, drop[which])) {
                    if (comp.len == 6 && comps->len > 1) {
                        const css_comp *other = comps->len == 2 ? &comps->items[1 - index] : NULL;
                        if (!other || other->kind == CK_NUM || other->kind == CK_DIM || other->kind == CK_FUNC ||
                            (other->kind == CK_IDENT && other->len >= 4 && other->len <= 6 &&
                             (css_lower(pool->data[other->off]) == 't' || css_lower(pool->data[other->off]) == 'm'))) {
                            if (other_width < 0) {
                                other_width = css_border_has_other_width(pool, comps, index);
                            }
                            if (other_width) {
                                break;
                            }
                        }
                    }
                    if (comp.len == 12 && comps->len > 1 && drop != decoration_drop && drop != emphasis_drop) {
                        if (other_color < 0) {
                            other_color = css_border_has_other_color(pool, comps, index);
                        }
                        if (other_color) {
                            break;
                        }
                    }
                    dropped = 1;
                    break;
                }
            }
            if (dropped) {
                continue;
            }
        }
        css_minify_color_comp(pool, &comp);
        comps->items[write++] = comp;
        any_value = 1;
    }
    comps->len = write;
    if (!any_value) {
        comps->len = 0;
        css_comp none = {0};
        css_set_comp(pool, &none, "none", CK_IDENT);
        comp_vec_push(comps, none);
    }
}

static void css_handle_border_color(css_buf *pool, comp_vec *comps) {
    Py_ssize_t value_count = 0;
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        if (comps->items[index].kind == CK_SEP) {
            if (comps->len > 1) {
                return;
            }
        } else {
            value_count++;
        }
    }
    Py_ssize_t write = 0;
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        css_comp comp = comps->items[index];
        if (comp.kind == CK_SEP) {
            continue;
        }
        if (css_comp_kw(pool, &comp, "currentcolor")) {
            /* a CSS-wide keyword is valid only as the sole value; in a multi-value list keep the color keyword
               (lowercased), since border-color:initial red would drop the whole declaration */
            css_set_comp(pool, &comp, value_count == 1 ? "initial" : "currentcolor", CK_IDENT);
        } else {
            css_minify_color_comp(pool, &comp);
        }
        comps->items[write++] = comp;
    }
    comps->len = write;
    if (write > 0 && write <= 4) {
        int all_equal = 1;
        for (Py_ssize_t index = 1; index < write; index++) {
            if (!css_comp_text_eq(pool, &comps->items[index], &comps->items[0])) {
                all_equal = 0;
                break;
            }
        }
        if (all_equal) {
            css_comp *first = &comps->items[0];
            if (write > 1 && first->kind == CK_FUNC) {
                static const char *const dynamic_funcs[] = {"var", "env", "attr"};
                if (css_prop_in(pool->data + first->off, css_func_name_len(pool, first), dynamic_funcs,
                                sizeof(dynamic_funcs) / sizeof(char *))) {
                    return;
                }
            }
            if (write > 1 && first->len >= 5 &&
                (css_lower(pool->data[first->off]) == 'i' || css_lower(pool->data[first->off]) == 'u' ||
                 css_lower(pool->data[first->off]) == 'r') &&
                (css_comp_kw(pool, first, "inherit") || css_comp_kw(pool, first, "initial") ||
                 css_comp_kw(pool, first, "unset") || css_comp_kw(pool, first, "revert") ||
                 css_comp_kw(pool, first, "revert-layer"))) {
                return;
            }
            comps->len = 1;
            /* the list collapsed to a single value, so a lone currentcolor is now safe to shorten to initial */
            if (css_comp_kw(pool, first, "currentcolor")) {
                css_set_comp(pool, first, "initial", CK_IDENT);
            }
        }
    }
}

static void css_handle_text_shadow(css_buf *pool, comp_vec *comps) {
    for (Py_ssize_t index = 0; index < comps->len; index++) {
        if (comps->items[index].kind != CK_SEP) {
            css_minify_color_comp(pool, &comps->items[index]);
        }
    }
}

/* Collapse a two-keyword background-repeat run (repeat repeat -> repeat, repeat no-repeat -> repeat-x, ...). */
static Py_ssize_t css_collapse_repeat_run(css_buf *pool, css_comp *items, Py_ssize_t count) {
    if (count == 2 && items[0].kind == CK_IDENT && items[1].kind == CK_IDENT) {
        if (css_comp_text_eq(pool, &items[0], &items[1]) &&
            (comp_ieq(pool, &items[0], "repeat") || comp_ieq(pool, &items[0], "no-repeat") ||
             comp_ieq(pool, &items[0], "round") || comp_ieq(pool, &items[0], "space"))) {
            return 1;
        }
        if (comp_ieq(pool, &items[0], "repeat") && comp_ieq(pool, &items[1], "no-repeat")) {
            css_set_comp(pool, &items[0], "repeat-x", CK_IDENT);
            return 1;
        }
        if (comp_ieq(pool, &items[0], "no-repeat") && comp_ieq(pool, &items[1], "repeat")) {
            css_set_comp(pool, &items[0], "repeat-y", CK_IDENT);
            return 1;
        }
    }
    return count;
}

/* Apply a per-run transform across comma-separated runs in place, rebuilding comps. */
typedef Py_ssize_t (*css_run_transform)(css_buf *pool, css_comp *items, Py_ssize_t count);

static void css_handle_runs(css_buf *pool, comp_vec *comps, css_run_transform transform) {
    comp_vec result = {NULL, 0, 0, pool->oom};
    Py_ssize_t run_start = 0;
    Py_ssize_t index = 0;
    while (index <= comps->len) {
        int at_sep = index < comps->len && comps->items[index].kind == CK_SEP;
        if (index == comps->len || at_sep) {
            Py_ssize_t kept = transform(pool, comps->items + run_start, index - run_start);
            for (Py_ssize_t pos = 0; pos < kept; pos++) {
                comp_vec_push(&result, comps->items[run_start + pos]);
            }
            if (at_sep) {
                comp_vec_push(&result, comps->items[index]);
            }
            run_start = index + 1;
        }
        index++;
    }
    css_free(comps->items);
    *comps = result;
}

static Py_ssize_t css_collapse_size_run(css_buf *pool, css_comp *items, Py_ssize_t count) {
    if (count == 2 && items[0].kind != CK_FUNC && comp_ieq(pool, &items[1], "auto") &&
        (items[0].kind != CK_IDENT || comp_ieq(pool, &items[0], "auto"))) {
        return 1;
    }
    return count;
}

static Py_ssize_t css_collapse_box_shadow_run(css_buf *pool, css_comp *items, Py_ssize_t count) {
    /* css_handle_runs splits on CK_SEP, so a run never contains a separator -- every item is a value to color-minify */
    for (Py_ssize_t index = 0; index < count; index++) {
        css_minify_color_comp(pool, &items[index]);
    }
    if (count == 1 && css_comp_kw(pool, &items[0], "initial")) {
        css_set_comp(pool, &items[0], "none", CK_IDENT);
        return 1;
    }
    Py_ssize_t numbers[8];
    Py_ssize_t number_count = 0;
    for (Py_ssize_t index = 0; index < count; index++) {
        if ((items[index].kind == CK_NUM || items[index].kind == CK_DIM) && number_count < 8) {
            numbers[number_count++] = index;
        }
    }
    /* drop a zero blur/spread (the 4th then 3rd length); delete the element in place, since a color may follow it */
    if (number_count == 4 && css_comp_is_zero(pool, &items[numbers[3]])) {
        if (numbers[3] != numbers[0] + 3) {
            return count;
        }
        for (Py_ssize_t index = numbers[3]; index + 1 < count; index++) {
            items[index] = items[index + 1];
        }
        count--;
        number_count = 3;
    }
    if (number_count == 3 && css_comp_is_zero(pool, &items[numbers[2]])) {
        if (numbers[2] != numbers[0] + 2) {
            return count;
        }
        for (Py_ssize_t index = numbers[2]; index + 1 < count; index++) {
            items[index] = items[index + 1];
        }
        count--;
    }
    return count;
}

/* The closer of the `(` at open_paren in a filter value's tokens [start, end), as css_match_paren finds it.
   css_handle_filter asks for each function it meets and then walks on into its arguments, so the first request
   matches every block of the value and the later ones read the table. */
static Py_ssize_t css_filter_closer(token_vec *vec, Py_ssize_t start, Py_ssize_t end, Py_ssize_t open_paren,
                                    Py_ssize_t **closers) {
    if (*closers == NULL) {
        *closers = css_match_blocks(vec, start, end);
        if (*closers == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return end;         /* GCOVR_EXCL_LINE: the call's oom flag fails it as a whole */
        }
    }
    return (*closers)[open_paren - start];
}

/* The end of the source a function spans through its closing `)`: the one it has, or, where the value ends before it,
   the one css_close_raw_blocks writes after the last token. A fold is measured against this span, so an unclosed
   function folds as it does once that closer is in the input, which is how the next minification reads it. */
static const css_char *css_filter_closed_span(token_vec *vec, Py_ssize_t end, Py_ssize_t close_index) {
    if (close_index < end) {
        return vec->items[close_index].text + vec->items[close_index].text_len;
    }
    while (end > 1 && css_is_synthetic(&vec->items[end - 1])) { /* GCOVR_EXCL_BR_LINE: filter names precede calc */
        end--;
    }
    const css_token *last = &vec->items[end - 1];
    return last->text + last->text_len + last->unit_len + 1;
}

/* Append a color-function-style filter value (progid alpha shortening), returning 1 when handled. */
static void css_handle_filter(css_buf *pool, token_vec *vec, Py_ssize_t start, Py_ssize_t end, const css_char *prop,
                              Py_ssize_t prop_len, css_buf *out) {
    css_buf joined = {NULL, 0, 0, pool->oom};
    Py_ssize_t *closers = NULL;
    int is_ms = css_run_ieq(prop, prop_len, "-ms-filter");
    Py_ssize_t keep_ws_end = -1;
    Py_ssize_t open_end = end;
    int pending_ws = 0;
    int last_is_ident = 0;
    for (Py_ssize_t index = start; index < end; index++) {
        css_token *token = &vec->items[index];
        if (token->kind == CSS_WS || token->kind == CSS_COMMENT) {
            pending_ws = 1;
            continue;
        }
        if (pending_ws && joined.len > 0 && /* GCOVR_EXCL_BR_LINE: only allocation failure empties an active function */
            ((index < keep_ws_end && joined.data[joined.len - 1] != '(' && joined.data[joined.len - 1] != ',' &&
              (token->kind != CSS_DELIM || (token->delim != ')' && token->delim != ','))) ||
             css_would_merge_after(vec->escapes, joined.data, joined.len, last_is_ident, token->text,
                                   token->text_len))) {
            cbuf_putc(&joined, ' ');
        }
        pending_ws = 0;
        last_is_ident = token->kind == CSS_IDENT;
        if (token->kind == CSS_IDENT && token->text_len == 11 && !is_ms &&
            css_run_ieq(token->text, token->text_len, "drop-shadow") && index + 1 < end &&
            vec->items[index + 1].kind == CSS_DELIM && vec->items[index + 1].delim == '(') {
            Py_ssize_t close_index = css_filter_closer(vec, start, end, index + 1, &closers);
            if (close_index < end) {
                keep_ws_end = close_index;
            }
        } else if (!is_ms && token->kind == CSS_IDENT && css_lower(token->text[0]) != 'b' && index + 1 < end &&
                   vec->items[index + 1].kind == CSS_DELIM && vec->items[index + 1].delim == '(' &&
                   token->text_len <= 5 && css_is_math_func(token->text, token->text_len)) {
            Py_ssize_t close_index = css_filter_closer(vec, start, end, index + 1, &closers);
            if (close_index < end && index >= keep_ws_end) {
                keep_ws_end = close_index;
            }
            if (token->text_len == 4 && css_run_ieq(token->text, token->text_len, "calc")) {
                css_calc_context context = {prop, prop_len, 0, 0};
                Py_ssize_t off;
                Py_ssize_t len;
                css_compkind kind;
                if (css_try_calc(pool, vec, index + 2, close_index, &context, &off, &len, &kind) &&
                    len < css_filter_closed_span(vec, end, close_index) - token->text) {
                    css_put_folded(&joined, pool->data + off, len, vec, close_index + 1, end);
                    /* the fold replaced the call, so a call left open closes only the blocks around it */
                    if (close_index >= end) {
                        open_end = index;
                    }
                    index = close_index;
                    last_is_ident = 0;
                    continue;
                }
            }
        }
        if (token->kind == CSS_NUM) {
            cbuf_put_run(&joined, token->text, token->text_len);
            cbuf_put_run(&joined, (token->text + token->text_len), token->unit_len);
        } else if (token->kind == CSS_STR) {
            Py_ssize_t off;
            Py_ssize_t len;
            css_minify_string(pool, token->text, token->text_len, &off, &len);
            if (*pool->oom) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                break;        /* GCOVR_EXCL_LINE: the string was never written to the pool */
            }
            cbuf_put_run(&joined, pool->data + off, len);
        } else if (token->kind == CSS_URL) {
            Py_ssize_t off;
            Py_ssize_t len;
            css_minify_url(pool, token->text, token->text_len, &off, &len);
            if (*pool->oom) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                break;        /* GCOVR_EXCL_LINE: the url was never written to the pool */
            }
            cbuf_put_run(&joined, pool->data + off, len);
        } else {
            cbuf_put_run(&joined, token->text, token->text_len);
        }
    }
    css_free(closers);
    if (*pool->oom) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        cbuf_free(&joined); /* GCOVR_EXCL_LINE: allocation-failure path */
        return;             /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (end == vec->len) {
        css_close_raw_blocks(vec, start, open_end, &joined);
    }
    const char *legacy = "progid:dximagetransform.microsoft.alpha(opacity=";
    Py_ssize_t legacy_len = (Py_ssize_t)strlen(legacy);
    /* Empty declarations are rejected before this handler, so a successful join contains a token. */
    int quote = joined.data[0] == '"' || joined.data[0] == '\'';
    Py_ssize_t scan = is_ms && quote ? 1 : 0;
    int matches_legacy = joined.len - scan >= legacy_len;
    for (Py_ssize_t index = 0; matches_legacy && index < legacy_len; index++) {
        if (css_lower(joined.data[scan + index]) != (css_char)(unsigned char)legacy[index]) {
            matches_legacy = 0;
        }
    }
    if (!is_ms && matches_legacy) {
        cbuf_puts(out, "alpha(opacity=");
        cbuf_put_run(out, joined.data + legacy_len, joined.len - legacy_len);
    } else if (is_ms && quote && matches_legacy) {
        cbuf_putc(out, joined.data[0]);
        cbuf_puts(out, "alpha(opacity=");
        cbuf_put_run(out, joined.data + 1 + legacy_len, joined.len - 1 - legacy_len);
    } else {
        cbuf_put_run(out, joined.data, joined.len);
    }
    cbuf_free(&joined);
}

static int css_parse_unicode_range(const css_char *data, Py_ssize_t len, long long *low, long long *high) {
    Py_ssize_t pos = 2;
    long long start = 0;
    Py_ssize_t wildcard_at = 0;
    while (pos < len && data[pos] != '-') {
        start *= 16;
        css_char character = css_lower(data[pos]);
        /* a U+ token's range body is only [0-9a-f?]; '-' ends this loop, so no char below '0' reaches here */
        if (character <= '9') {
            start += character - '0';
        } else if (character >= 'a') {
            start += character - 'a' + 10;
        } else if (wildcard_at == 0) {
            wildcard_at = pos; /* the only remaining body char is '?' */
        }
        pos++;
    }
    long long end = start;
    if (wildcard_at != 0) {
        long long span = 1;
        for (Py_ssize_t index = 0; index < len - wildcard_at; index++) {
            span *= 16;
        }
        end = start + span - 1;
    } else if (pos < len) { /* the first loop stops only at '-' or end, so a non-end position is always '-' */
        pos++;
        end = 0;
        while (pos < len) {
            end *= 16;
            css_char character = css_lower(data[pos]);
            /* the end body is only [0-9a-f] (no '?'), so the two hex classes are exhaustive */
            if (character <= '9') {
                end += character - '0';
            } else {
                end += character - 'a' + 10;
            }
            pos++;
        }
        if (end < start) {
            return 0;
        }
    }
    *low = start;
    *high = end;
    return 1;
}

static int css_unicode_range_cmp(const void *left_ptr, const void *right_ptr) {
    const long long *left = left_ptr;
    const long long *right = right_ptr;
    return (left[0] > right[0]) - (left[0] < right[0]);
}

/* Reverse a list of ranges in place. A strictly descending list sorts by reversal, since its starts are distinct. */
static void css_reverse_ranges(long long (*ranges)[2], Py_ssize_t count) {
    for (Py_ssize_t low = 0, high = count - 1; low < high; low++, high--) {
        long long start = ranges[low][0];
        long long end = ranges[low][1];
        ranges[low][0] = ranges[high][0];
        ranges[low][1] = ranges[high][1];
        ranges[high][0] = start;
        ranges[high][1] = end;
    }
}

/* Write value in uppercase hex with no leading zeros, the spelling a unicode-range code point takes. */
static void css_put_hex(css_buf *out, long long value) {
    char digits[16];
    int count = 0;
    do {
        digits[count++] = "0123456789ABCDEF"[value & 0xF];
        value >>= 4;
    } while (value != 0);
    while (count > 0) {
        cbuf_putc(out, (css_char)digits[--count]);
    }
}

/* Minify a unicode-range value, returning 1 when handled (every token was a range), 0 to fall through. */
static int css_handle_unicode_range(token_vec *vec, Py_ssize_t start, Py_ssize_t end, css_buf *out) {
    Py_ssize_t capacity = TH_INITIAL_CAPACITY(16);
    long long (*ranges)[2] = css_malloc((size_t)capacity * sizeof(*ranges));
    if (ranges == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        *out->oom = 1;    /* GCOVR_EXCL_LINE: allocation-failure path */
        return 1;         /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t count = 0;
    Py_ssize_t commas = 0;
    for (Py_ssize_t index = start; index < end; index++) {
        css_token *token = &vec->items[index];
        if (token->kind == CSS_WS || token->kind == CSS_COMMENT) {
            continue;
        }
        if (token->kind == CSS_DELIM && token->delim == ',') {
            commas++;
            continue;
        }
        if (token->kind != CSS_URANGE || commas != count) {
            css_free(ranges);
            return 0;
        }
        if (count == capacity) {
            size_t cap;
            size_t bytes;
            int grew = th_grow_cap((size_t)(capacity + 1), (size_t)capacity, 16, sizeof(*ranges), &cap, &bytes);
            if (!grew) {          /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
                css_free(ranges); /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
                return 0;         /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            }
            long long (*grown)[2] = css_realloc(ranges, bytes);
            if (grown == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                css_free(ranges); /* GCOVR_EXCL_LINE */
                *out->oom = 1;    /* GCOVR_EXCL_LINE: allocation-failure path */
                return 1;         /* GCOVR_EXCL_LINE */
            }
            ranges = grown;
            capacity = (Py_ssize_t)cap;
        }
        if (!css_parse_unicode_range(token->text, token->text_len, &ranges[count][0], &ranges[count][1])) {
            css_free(ranges);
            return 0;
        }
        count++;
    }
    if (count != commas + 1) {
        css_free(ranges);
        return 0;
    }
    if (count > 64) {
        Py_ssize_t index = 1;
        while (index < count && ranges[index - 1][0] <= ranges[index][0]) {
            index++;
        }
        if (index < count) {
            Py_ssize_t descending = 1;
            while (descending < count && ranges[descending - 1][0] > ranges[descending][0]) {
                descending++;
            }
            if (descending == count) {
                css_reverse_ranges(ranges, count);
            } else {
                qsort(ranges, (size_t)count, sizeof(*ranges), css_unicode_range_cmp);
            }
        }
    } else {
        for (Py_ssize_t outer = 1; outer < count; outer++) {
            long long low = ranges[outer][0];
            long long high = ranges[outer][1];
            Py_ssize_t inner = outer - 1;
            while (inner >= 0 && ranges[inner][0] > low) {
                ranges[inner + 1][0] = ranges[inner][0];
                ranges[inner + 1][1] = ranges[inner][1];
                inner--;
            }
            ranges[inner + 1][0] = low;
            ranges[inner + 1][1] = high;
        }
    }
    Py_ssize_t merged = 0;
    for (Py_ssize_t index = 0; index < count; index++) {
        if (merged > 0 && ranges[index][0] <= ranges[merged - 1][1] + 1) {
            if (ranges[index][1] > ranges[merged - 1][1]) {
                ranges[merged - 1][1] = ranges[index][1];
            }
        } else {
            ranges[merged][0] = ranges[index][0];
            ranges[merged][1] = ranges[index][1];
            merged++;
        }
    }
    for (Py_ssize_t index = 0; index < merged; index++) {
        if (index != 0) {
            cbuf_putc(out, ',');
        }
        long long low = ranges[index][0];
        long long high = ranges[index][1];
        if (low == high) {
            cbuf_puts(out, "U+");
            css_put_hex(out, low);
        } else {
            /* a descriptor takes no CSS-wide keyword, so a full U+0-10FFFF range is never rewritten to initial */
            int nibble = 0;
            while (nibble < 6 && ((low >> (nibble * 4)) & 0xF) == 0 && ((high >> (nibble * 4)) & 0xF) == 0xF) {
                nibble++;
            }
            int wildcards = nibble;
            while (nibble < 6) {
                if (((low >> (nibble * 4)) & 0xF) != ((high >> (nibble * 4)) & 0xF)) {
                    wildcards = 0;
                    break;
                }
                nibble++;
            }
            if (wildcards != 0) {
                long long prefix = low >> (wildcards * 4);
                cbuf_puts(out, "U+");
                if (prefix != 0) {
                    css_put_hex(out, prefix);
                }
                for (int pos = 0; pos < wildcards; pos++) {
                    cbuf_putc(out, '?');
                }
            } else {
                cbuf_puts(out, "U+");
                css_put_hex(out, low);
                cbuf_putc(out, '-');
                css_put_hex(out, high);
            }
        }
    }
    css_free(ranges);
    return 1;
}

#endif /* TURBOHTML_CSS_RENDER_H */
