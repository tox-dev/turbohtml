#ifndef TURBOHTML_CSS_VALUE_H
#define TURBOHTML_CSS_VALUE_H

#include "core/work_steps.h"
#include <limits.h>

/* A rendered value component refers to its already-minified text by (offset, length) into a per-call code-point pool,
   so the pool can grow without invalidating earlier components. isfunc is 0, 1 (function/url, no following space) or
   2 (a comma/slash separator); kind drives the per-property handlers and the spacing rules. */
typedef enum {
    CK_SEP,
    CK_FUNC,
    CK_IDENT,
    CK_DIM,
    CK_NUM,
    CK_HASH,
    CK_URL,
    CK_STR,
    CK_DELIM,
    CK_PCT,
} css_compkind;

typedef struct {
    Py_ssize_t off;
    Py_ssize_t len;
    int isfunc;
    css_compkind kind;
    int spaced; /* whether source whitespace or a comment came right before the component */
} css_comp;

typedef struct {
    css_comp *items;
    Py_ssize_t len;
    Py_ssize_t cap;
    int *oom;
} comp_vec;

static void comp_vec_push(comp_vec *vec, css_comp comp) {
    if (vec->len == vec->cap) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)(vec->len + 1), (size_t)vec->cap, 16, sizeof(css_comp), &cap, &bytes);
        if (!grew) {       /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            *vec->oom = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return;        /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        css_comp *grown = css_realloc(vec->items, bytes);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            *vec->oom = 1;   /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
            return;          /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
        }
        vec->items = grown;
        vec->cap = (Py_ssize_t)cap;
    }
    vec->items[vec->len++] = comp;
}

/* Append a run of code points to the pool and return its starting offset. A failed growth returns 0, the start of
   what the pool already holds, rather than the unwritten end; the oom flag tells the readers to ignore it. */
static Py_ssize_t pool_run(css_buf *pool, const css_char *text, Py_ssize_t len) {
    Py_ssize_t off = pool->len;
    cbuf_put_run(pool, text, len);
    return pool->len == off + len ? off : 0; /* GCOVR_EXCL_BR_LINE: 0 only after a failed growth */
}

/* Append an ASCII C string to the pool and return its starting offset, 0 after a failed growth as for pool_run. */
static Py_ssize_t pool_cstr(css_buf *pool, const char *text) {
    Py_ssize_t off = pool->len;
    cbuf_puts(pool, text);
    return pool->len > off ? off : 0; /* GCOVR_EXCL_BR_LINE: 0 only after a failed growth */
}

/* Case-insensitively compare a code-point run against an ASCII literal. */
static int css_run_ieq(const css_char *text, Py_ssize_t len, const char *ascii) {
    Py_ssize_t index = 0;
    for (; index < len && ascii[index]; index++) {
        if (css_lower(text[index]) != (css_char)(unsigned char)ascii[index]) {
            return 0;
        }
    }
    return index == len && ascii[index] == '\0';
}

static int comp_ieq(const css_buf *pool, const css_comp *comp, const char *ascii) {
    return css_run_ieq(pool->data + comp->off, comp->len, ascii);
}

/* css_run_ieq gated on a pre-lowered first byte. A property name shares a first letter with only a handful of the
   literals a dispatch chain tests, so the caller lowers prop[0] once and this skips the call for every literal that
   cannot match. The literals passed here are lower-case, so their first byte is the value first must equal. */
static inline int css_run_ieq_first(const css_char *text, Py_ssize_t len, css_char first, const char *ascii) {
    return (css_char)(unsigned char)ascii[0] == first && css_run_ieq(text, len, ascii);
}

/* Decimal integer width of a (possibly negative) exponent. */
static int css_int_width(int value) {
    int width = value < 0 ? 1 : 0;
    unsigned magnitude = value < 0 ? (unsigned)(-value) : (unsigned)value;
    do {
        width++;
        magnitude /= 10;
    } while (magnitude);
    return width;
}

/* Append the decimal digits of value to the pool (sign handled by the caller for the mantissa exponent). */
static void pool_put_int(css_buf *pool, int value) {
    char buffer[16];
    int written = snprintf(buffer, sizeof(buffer), "%d", value);
    for (int index = 0; index < written; index++) {
        cbuf_putc(pool, (css_char)(unsigned char)buffer[index]);
    }
}

static int css_parse_exponent(const css_char *text, Py_ssize_t len, long long *out) {
    int negative = text[0] == '-';
    Py_ssize_t index = text[0] == '+' || negative ? 1 : 0;
    long long exponent = 0;
    for (; index < len; index++) {
        if (css_mul_overflow(exponent, 10, &exponent) || css_add_overflow(exponent, text[index] - '0', &exponent)) {
            return 0;
        }
    }
    *out = negative ? -exponent : exponent;
    return 1;
}

/* Shorten a numeric run into the pool (CSS Syntax 3 §4.3.3, Values 4 §6.1): drop a leading +, drop redundant zeros,
   and use e-notation when shorter (only when scientific, i.e. for dimensions/percentages). Returns (offset, length). */
static void css_format_number(css_buf *pool, const css_char *num, Py_ssize_t numlen, int scientific,
                              Py_ssize_t *out_off, Py_ssize_t *out_len) {
    /* every caller passes a number-token or built-rational text with at least one digit, so numlen >= 1 */
    Py_ssize_t start = pool->len;
    int negative = num[0] == '-';
    Py_ssize_t cursor = (num[0] == '+' || num[0] == '-') ? 1 : 0;
    Py_ssize_t mant_end = numlen;
    for (Py_ssize_t index = cursor; index < numlen; index++) {
        if (num[index] == 'e' || num[index] == 'E') {
            mant_end = index;
            break;
        }
    }
    /* collect the mantissa's digits (without the dot), tracking the integer-part length and leading-zero count */
    css_char digits[128];
    Py_ssize_t digit_count = 0;
    Py_ssize_t int_len = 0;
    int seen_dot = 0;
    for (Py_ssize_t index = cursor; index < mant_end; index++) {
        if (num[index] == '.') {
            seen_dot = 1;
            continue;
        }
        if (!seen_dot) {
            int_len++;
        }
        if (digit_count == (Py_ssize_t)(sizeof(digits) / sizeof(digits[0]))) {
            goto preserve;
        }
        digits[digit_count++] = num[index];
    }
    Py_ssize_t lead = 0;
    while (lead < digit_count && digits[lead] == '0') {
        lead++;
    }
    Py_ssize_t first = lead;
    Py_ssize_t last = digit_count;
    while (last > first && digits[last - 1] == '0') {
        last--;
    }
    if (last == first) {
        cbuf_putc(pool, '0');
        *out_off = start;
        *out_len = pool->len - start;
        return;
    }
    long long exponent = 0;
    if (mant_end < numlen && !css_parse_exponent(num + mant_end + 1, numlen - mant_end - 1, &exponent)) {
        goto preserve;
    }
    Py_ssize_t significant = last - first;
    long long wide_scale;
    if (css_add_overflow(exponent, int_len - lead - significant, &wide_scale) || wide_scale > INT_MAX ||
        wide_scale < -INT_MAX) {
        goto preserve;
    }
    Py_ssize_t scale = (Py_ssize_t)wide_scale;
    long long plain_len =
        scale >= 0 ? (long long)significant + scale : (-scale >= significant ? 1LL - scale : significant + 1);
    int use_sci = 0;
    if (scientific && scale != 0) {
        Py_ssize_t sci_len = significant + 1 + css_int_width((int)scale);
        if (sci_len < plain_len) {
            use_sci = 1;
        }
    }
    if (!use_sci && plain_len > (Py_ssize_t)(sizeof(digits) / sizeof(digits[0]))) {
        goto preserve;
    }
    if (negative) {
        cbuf_putc(pool, '-');
    }
    if (use_sci) {
        cbuf_put_run(pool, digits + first, significant);
        cbuf_putc(pool, 'e');
        pool_put_int(pool, (int)scale);
    } else if (scale >= 0) {
        cbuf_put_run(pool, digits + first, significant);
        for (Py_ssize_t index = 0; index < scale; index++) {
            cbuf_putc(pool, '0');
        }
    } else if (-scale >= significant) {
        cbuf_putc(pool, '.');
        for (Py_ssize_t index = 0; index < -scale - significant; index++) {
            cbuf_putc(pool, '0');
        }
        cbuf_put_run(pool, digits + first, significant);
    } else {
        cbuf_put_run(pool, digits + first, significant + scale);
        cbuf_putc(pool, '.');
        cbuf_put_run(pool, digits + first + significant + scale, -scale);
    }
    *out_off = start;
    *out_len = pool->len - start;
    return;
preserve:
    cbuf_put_run(pool, num, numlen);
    *out_off = start;
    *out_len = pool->len - start;
}

/* Known dimension units, lower-cased for the zero-collapse check. */
static int css_unit_known(const css_char *unit, Py_ssize_t len) {
    static const char *const units[] = {"px", "em", "rem", "ex",  "ch",   "vw",   "vh",   "vmin", "vmax", "cm",
                                        "mm", "in", "pt",  "pc",  "q",    "deg",  "grad", "rad",  "turn", "s",
                                        "ms", "hz", "khz", "dpi", "dpcm", "dppx", "fr",   "%"};
    for (size_t index = 0; index < sizeof(units) / sizeof(units[0]); index++) {
        if (css_run_ieq(unit, len, units[index])) {
            return 1;
        }
    }
    return 0;
}

/* CSS Values 4 §6: a zero length may drop its unit (bare 0 is a valid <length>). No other dimension type may --
   bare 0 is not a valid <angle>/<time>/<frequency>/<resolution>/<flex>, so angle/time/etc. units stay. */
static int css_unit_zero_droppable(const css_char *unit, Py_ssize_t len) {
    static const char *const zero_units[] = {"px", "ch", "cm",  "em", "ex",   "in",   "mm", "pc",
                                             "pt", "q",  "rem", "vh", "vmax", "vmin", "vw"};
    for (size_t index = 0; index < sizeof(zero_units) / sizeof(zero_units[0]); index++) {
        if (css_run_ieq(unit, len, zero_units[index])) {
            return 1;
        }
    }
    return 0;
}

/* A unitless zero has length type only where the property grammar gives it no competing numeric meaning. */
CSS_NOINLINE static int css_zero_length_safe_property(const css_char *property, Py_ssize_t len) {
    if ((len == 6 && css_run_ieq(property, len, "margin")) || (len == 7 && css_run_ieq(property, len, "padding")) ||
        (len == 12 && css_run_ieq(property, len, "border-width"))) {
        return 1;
    }
    static const char *const names[] = {
        "background",
        "background-position",
        "background-position-x",
        "background-position-y",
        "background-size",
        "block-size",
        "border",
        "border-block",
        "border-block-end",
        "border-block-end-width",
        "border-block-start",
        "border-block-start-width",
        "border-block-width",
        "border-bottom",
        "border-bottom-left-radius",
        "border-bottom-right-radius",
        "border-bottom-width",
        "border-end-end-radius",
        "border-end-start-radius",
        "border-inline",
        "border-inline-end",
        "border-inline-end-width",
        "border-inline-start",
        "border-inline-start-width",
        "border-inline-width",
        "border-left",
        "border-left-width",
        "border-radius",
        "border-right",
        "border-right-width",
        "border-spacing",
        "border-start-end-radius",
        "border-start-start-radius",
        "border-top",
        "border-top-left-radius",
        "border-top-right-radius",
        "border-top-width",
        "border-width",
        "bottom",
        "column-gap",
        "column-height",
        "column-rule",
        "column-rule-width",
        "column-width",
        "flex-basis",
        "font-size",
        "gap",
        "grid-auto-columns",
        "grid-auto-rows",
        "grid-column-gap",
        "grid-gap",
        "grid-row-gap",
        "grid-template-columns",
        "grid-template-rows",
        "height",
        "inline-size",
        "inset",
        "inset-block",
        "inset-block-end",
        "inset-block-start",
        "inset-inline",
        "inset-inline-end",
        "inset-inline-start",
        "left",
        "letter-spacing",
        "margin",
        "margin-block",
        "margin-block-end",
        "margin-block-start",
        "margin-bottom",
        "margin-inline",
        "margin-inline-end",
        "margin-inline-start",
        "margin-left",
        "margin-right",
        "margin-top",
        "mask-position",
        "mask-size",
        "max-block-size",
        "max-height",
        "max-inline-size",
        "max-width",
        "min-block-size",
        "min-height",
        "min-inline-size",
        "min-width",
        "object-position",
        "offset-anchor",
        "offset-distance",
        "offset-position",
        "outline",
        "outline-offset",
        "outline-width",
        "overflow-clip-margin",
        "padding",
        "padding-block",
        "padding-block-end",
        "padding-block-start",
        "padding-bottom",
        "padding-inline",
        "padding-inline-end",
        "padding-inline-start",
        "padding-left",
        "padding-right",
        "padding-top",
        "perspective",
        "perspective-origin",
        "right",
        "row-gap",
        "scroll-margin",
        "scroll-margin-block",
        "scroll-margin-block-end",
        "scroll-margin-block-start",
        "scroll-margin-bottom",
        "scroll-margin-inline",
        "scroll-margin-inline-end",
        "scroll-margin-inline-start",
        "scroll-margin-left",
        "scroll-margin-right",
        "scroll-margin-top",
        "scroll-padding",
        "scroll-padding-block",
        "scroll-padding-block-end",
        "scroll-padding-block-start",
        "scroll-padding-bottom",
        "scroll-padding-inline",
        "scroll-padding-inline-end",
        "scroll-padding-inline-start",
        "scroll-padding-left",
        "scroll-padding-right",
        "scroll-padding-top",
        "shape-margin",
        "text-decoration-thickness",
        "text-indent",
        "text-underline-offset",
        "top",
        "transform-origin",
        "translate",
        "vertical-align",
        "view-timeline-inset",
        "width",
        "word-spacing",
    };
    static const uint8_t slots[256] = {
        0,   0,  0,   16,  0,   0,   0,   67,  0,   0,   11,  86,  0,  30,  135, 0,   105, 43,  0,   92,  128, 106,
        59,  73, 115, 104, 44,  118, 126, 129, 133, 132, 61,  141, 0,  60,  0,   0,   57,  58,  0,   0,   23,  39,
        0,   0,  69,  0,   0,   65,  0,   0,   0,   0,   0,   7,   51, 0,   0,   68,  83,  114, 136, 12,  80,  0,
        15,  55, 89,  76,  120, 127, 140, 0,   0,   0,   0,   0,   0,  77,  0,   0,   0,   139, 0,   0,   0,   0,
        0,   34, 111, 0,   0,   0,   131, 9,   24,  5,   0,   0,   0,  0,   3,   0,   37,  0,   38,  50,  107, 102,
        0,   36, 64,  70,  113, 19,  0,   81,  0,   0,   0,   52,  56, 66,  93,  63,  0,   21,  53,  48,  125, 0,
        17,  29, 0,   0,   42,  0,   0,   0,   103, 124, 99,  0,   0,  0,   0,   31,  6,   14,  88,  110, 117, 0,
        87,  0,  0,   1,   27,  46,  33,  94,  0,   0,   62,  78,  84, 134, 82,  0,   0,   0,   0,   0,   13,  0,
        0,   0,  0,   2,   72,  45,  95,  96,  98,  0,   0,   26,  28, 91,  0,   0,   0,   0,   10,  0,   137, 0,
        35,  32, 121, 0,   0,   8,   130, 0,   25,  47,  100, 142, 0,  0,   18,  101, 138, 0,   0,   0,   40,  85,
        54,  0,  109, 71,  75,  0,   22,  0,   0,   108, 97,  0,   0,  0,   90,  20,  0,   116, 0,   49,  74,  112,
        122, 0,  123, 41,  0,   0,   0,   4,   79,  119, 0,   0,   0,  0,
    };
    uint32_t hash = 2166136261u;
    for (Py_ssize_t index = 0; index < len; index++) {
        hash = (hash ^ (uint32_t)css_lower(property[index])) * 16777619u;
    }
    unsigned slot = hash & 255u;
    for (;;) {
        unsigned candidate = slots[slot];
        if (candidate == 0) {
            return 0;
        }
        if (css_run_ieq(property, len, names[candidate - 1])) {
            return 1;
        }
        slot = (slot + 1) & 255u;
    }
}

/* Whether a unit re-reads as the exponent of a preceding number: e/E, an optional '-' (an ident unit cannot carry a
   '+'), then a digit. Written after a shortened number that lost its own exponent, such a unit fuses into one number
   (CSS Syntax 3 §4.3.3 consume-a-number reads one exponent), so 1e1e3px -> 10 + e3px would read as 10e3. */
static int css_unit_reads_as_exponent(const css_char *unit, Py_ssize_t len) {
    if (len < 2 || (unit[0] != 'e' && unit[0] != 'E')) {
        return 0;
    }
    Py_ssize_t digit = unit[1] == '-' ? 2 : 1;
    return digit < len && css_is_digit(unit[digit]);
}

/* Rewrite the shortened millisecond count at pool[off, off + len) as seconds when that is shorter: 1s is 1000ms
   exactly (CSS Values 4 §7.3), so 200ms is .2s. Only a whole count converts: an engine turns milliseconds into seconds
   by dividing by 1000, which for a whole count lands on the same double as reading the decimal seconds, while a
   fractional count is already rounded before the division. The count moves its exponent down by three, and
   css_format_number picks the shortest spelling of the result. Returns 1 with the seconds written over the count. */
CSS_NOINLINE static int css_ms_as_seconds(css_buf *pool, Py_ssize_t off, Py_ssize_t len, Py_ssize_t *out_off,
                                          Py_ssize_t *out_len) {
    css_char scaled[40];
    Py_ssize_t mantissa = 0;
    if (len == 0) { /* GCOVR_EXCL_BR_LINE: the caller has a numeric count */
        return 0;   /* GCOVR_EXCL_LINE: no empty numeric token */
    }
    if (pool->data[off] == '-') {
        mantissa++;
    }
    Py_ssize_t digits = mantissa;
    while (mantissa < len && pool->data[off + mantissa] != 'e') {
        if (pool->data[off + mantissa] < '0' || pool->data[off + mantissa] > '9') {
            return 0;
        }
        mantissa++;
    }
    if (mantissa == digits || mantissa > 16) { /* GCOVR_EXCL_BR_LINE: count was formatted already */
        return 0;                              /* GCOVR_EXCL_LINE: malformed canonical count */
    }
    long exponent = 0;
    if (mantissa < len && mantissa + 1 == len) { /* GCOVR_EXCL_BR_LINE: formatter completes exponent */
        return 0;                                /* GCOVR_EXCL_LINE: malformed canonical exponent */
    }
    for (Py_ssize_t index = mantissa + 1; index < len && exponent < 16; index++) {
        if (pool->data[off + index] < '0' || /* GCOVR_EXCL_BR_LINE: formatted exponent */
            pool->data[off + index] > '9') { /* GCOVR_EXCL_BR_LINE: formatted exponent */
            return 0;                        /* GCOVR_EXCL_LINE: malformed exponent */
        }
        exponent = exponent * 10 + (pool->data[off + index] - '0');
    }
    /* past 15 digits a count need not be a double, so the division would start from a rounded value */
    if (mantissa - (pool->data[off] == '-') + exponent > 15) {
        return 0;
    }
    char suffix[8];
    int suffix_len = snprintf(suffix, sizeof(suffix), "e%ld", exponent - 3); /* GCOVR_EXCL_BR_LINE: bounded exponent */
    if (suffix_len < 0 || suffix_len >= (int)sizeof(suffix)) {               /* GCOVR_EXCL_LINE: exponent stops at 99 */
        return 0; /* GCOVR_EXCL_LINE: fixed format fits buffer */
    }
    memcpy(scaled, pool->data + off, (size_t)mantissa * sizeof(css_char));
    memcpy(scaled + mantissa, suffix, (size_t)suffix_len);
    Py_ssize_t seconds_off;
    Py_ssize_t seconds_len;
    css_format_number(pool, scaled, mantissa + suffix_len, 1, &seconds_off, &seconds_len);
    if (seconds_len + 1 >= len + 2) {
        pool->len = seconds_off;
        return 0;
    }
    memmove(pool->data + off, pool->data + seconds_off, (size_t)seconds_len * sizeof(css_char));
    pool->len = off + seconds_len;
    cbuf_putc(pool, 's');
    *out_off = off;
    *out_len = seconds_len + 1;
    return 1;
}

/* Render a dimension (number + unit) into the pool: shorten the number, lower-case a known unit, and drop the unit
   when the value is 0 and the unit is a length (CSS Values 4 §6). */
static void css_format_dimension(css_buf *pool, const css_token *token, int drop_zero_unit, const css_char *property,
                                 Py_ssize_t property_len, Py_ssize_t *out_off, Py_ssize_t *out_len) {
    Py_ssize_t off;
    Py_ssize_t len;
    css_format_number(pool, token->text, token->text_len, token->unit_len != 0, &off, &len);
    const css_char *unit = token->text + token->text_len;
    if (css_unit_reads_as_exponent(unit, token->unit_len)) {
        int has_exponent = 0;
        for (Py_ssize_t index = 0; index < len; index++) {
            /* a shortened number carries its exponent only as css_format_number's lower-case 'e'; a preserved source
               number is already rewritten verbatim below, so re-detecting its 'E' would only rewrite it to itself */
            if (pool->data[off + index] == 'e') {
                has_exponent = 1;
                break;
            }
        }
        if (!has_exponent) {
            /* the shortened number dropped its exponent; a unit starting one would fuse onto it, so keep the source
               number, which still carries its exponent and holds the token boundary */
            pool->len = off;
            cbuf_put_run(pool, token->text, token->text_len);
            len = pool->len - off;
        }
    }
    if (token->unit_len == 2 && css_lower(unit[0]) == 'm' && css_lower(unit[1]) == 's' &&
        css_ms_as_seconds(pool, off, len, out_off, out_len)) {
        return;
    }
    int is_zero = len == 1 && pool->data[off] == '0';
    if (is_zero && drop_zero_unit && css_unit_zero_droppable(unit, token->unit_len) &&
        (property_len == 0 || css_zero_length_safe_property(property, property_len))) {
        *out_off = off;
        *out_len = len;
        return;
    }
    if (css_unit_known(unit, token->unit_len)) {
        for (Py_ssize_t index = 0; index < token->unit_len; index++) {
            cbuf_putc(pool, css_lower(unit[index]));
        }
    } else {
        cbuf_put_run(pool, unit, token->unit_len);
    }
    *out_off = off;
    *out_len = pool->len - off;
}

/* keyword -> shortest hash via the first-byte bucketed table; returns 1 and sets (off,len) on a hit. */
static int css_name_to_hex(css_buf *pool, const css_char *name, Py_ssize_t len, Py_ssize_t *out_off,
                           Py_ssize_t *out_len) {
    css_char first = css_lower(name[0]);
    if (first < 'a' || first > 'z') {
        return 0;
    }
    for (int index = th_css_name_first[first]; index < th_css_name_first[first + 1]; index++) {
        const th_css_color_entry *entry = &th_css_name_to_hex[index];
        if (entry->key_len == len && css_run_ieq(name, len, entry->key)) {
            *out_off = pool_cstr(pool, entry->val);
            *out_len = entry->val_len;
            return 1;
        }
    }
    return 0;
}

/* hash string (with '#', lower-case) -> shortest keyword via binary search; returns the entry or NULL. */
static const th_css_color_entry *css_hex_to_name(const css_char *hash, Py_ssize_t len) {
    int low = 0;
    int high = th_css_hex_count - 1;
    while (low <= high) {
        int mid = (low + high) / 2;
        const th_css_color_entry *entry = &th_css_hex_to_name[mid];
        Py_ssize_t index = 0;
        int order = 0;
        for (; index < len && index < entry->key_len; index++) {
            css_char left = hash[index];
            css_char right = (css_char)(unsigned char)entry->key[index];
            if (left != right) {
                order = left < right ? -1 : 1;
                break;
            }
        }
        if (order == 0) {
            order = (int)(len - entry->key_len);
        }
        if (order == 0) {
            return entry;
        }
        if (order < 0) {
            high = mid - 1;
        } else {
            low = mid + 1;
        }
    }
    return NULL;
}

/* Try to shorten an ident (color keyword) or hash; returns 1 and sets (off,len) when it changes, else 0. */
static int css_color_keyword_or_hash(css_buf *pool, const css_token *token, int is_color_context, Py_ssize_t *out_off,
                                     Py_ssize_t *out_len) {
    if (!is_color_context) {
        return 0;
    }
    if (token->kind == CSS_IDENT) {
        return css_name_to_hex(pool, token->text, token->text_len, out_off, out_len);
    }
    /* a hash: lower-case it, drop an opaque alpha, then map to a keyword or a 3/4-digit short form */
    css_char data[10];
    Py_ssize_t len = token->text_len;
    if (len > 9) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (token->text[index] == '\\') {
            /* a backslash is no hex digit: packing its pairs would leave a lone one to escape the next character */
            return 0;
        }
        data[index] = css_lower(token->text[index]);
    }
    if (len == 9 && data[7] == 'f' && data[8] == 'f') {
        len = 7;
    }
    const th_css_color_entry *named = css_hex_to_name(data, len);
    if (named != NULL) {
        *out_off = pool_cstr(pool, named->val);
        *out_len = named->val_len;
        return 1;
    }
    if (len == 7 && data[1] == data[2] && data[3] == data[4] && data[5] == data[6]) {
        css_char packed[4] = {'#', data[1], data[3], data[5]};
        *out_off = pool_run(pool, packed, 4);
        *out_len = 4;
        return 1;
    }
    if (len == 9 && data[1] == data[2] && data[3] == data[4] && data[5] == data[6] && data[7] == data[8]) {
        css_char packed[5] = {'#', data[1], data[3], data[5], data[7]};
        *out_off = pool_run(pool, packed, 5);
        *out_len = 5;
        return 1;
    }
    /* unchanged except for lower-casing */
    *out_off = pool_run(pool, data, len);
    *out_len = len;
    return 1;
}

/* Whether a url body can drop its quotes and stay a url-token (CSS Syntax 3 §4): non-empty and free of whitespace,
   quotes, parens, backslash, and any non-printable code point (U+0000-08, U+000B, U+000E-1F, U+007F) -- a quoted
   string may carry those raw, but in url-token position they force a <bad-url-token>. */
static int css_url_unquotable(const css_char *text, Py_ssize_t len) {
    if (len == 0) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        css_char character = text[index];
        if (css_is_ws(character) || character < 0x20 || character == 0x7f || character == '"' || character == '\'' ||
            character == '(' || character == ')' || character == '\\') {
            return 0;
        }
    }
    return 1;
}

/* Whether text[end] follows an odd run of `\`: escapes pair from the token's start, so the run's last `\` escapes
   text[end]. */
static int css_escapes(const css_char *text, Py_ssize_t end) {
    Py_ssize_t start = end;
    while (start > 0 && text[start - 1] == '\\') {
        start--;
    }
    return (end - start) % 2;
}

/* Whether a hex escape, which takes up to six hex digits, ends right before text[end], so that whitespace there would
   close it (CSS Syntax 3 §4.3.7). */
static int css_hex_escape_ends(const css_char *text, Py_ssize_t end) {
    Py_ssize_t digits = 0;
    while (digits < 6 && digits < end && css_is_hex(text[end - 1 - digits])) {
        digits++;
    }
    return digits > 0 && css_escapes(text, end - digits);
}

/* Whether the output ends in a hex escape with fewer than six digits, which a following hex digit would extend. */
static int css_hex_escape_open(const css_char *text, Py_ssize_t end) {
    Py_ssize_t digits = 0;
    while (digits < 6 && digits < end && css_is_hex(text[end - 1 - digits])) {
        digits++;
    }
    return digits > 0 && digits < 6 && css_escapes(text, end - digits);
}

/* Drop CSS line continuations (a backslash followed by a newline) from a run, appending the rest to the pool. A
   continuation right after a hex escape can make the next code point part of that escape, so the whitespace that
   closes the escape is written when the next code point is a hex digit or whitespace (CSS Syntax 3 §4.3.7). */
static void css_strip_continuations(css_buf *pool, const css_char *text, Py_ssize_t len) {
    Py_ssize_t index = 0;
    while (index < len) {
        if (text[index] == '\\' && index + 1 < len && (text[index + 1] == '\n' || text[index + 1] == '\r')) {
            if (text[index + 1] == '\r' && index + 2 < len && text[index + 2] == '\n') {
                index += 3;
            } else {
                index += 2;
            }
            if (index < len && (css_is_hex(text[index]) || css_is_ws(text[index])) &&
                css_hex_escape_open(pool->data, pool->len)) {
                cbuf_putc(pool, ' ');
            }
            continue;
        }
        cbuf_putc(pool, text[index]);
        index++;
    }
}

/* Whether text ends in the whitespace closing a hex escape, where a CRLF counts as one (CSS Syntax 3 §3.3). */
static int css_ends_in_hex_close(const css_char *text, Py_ssize_t len) {
    Py_ssize_t last = len - 1 - (len > 1 && text[len - 1] == '\n' && text[len - 2] == '\r');
    return css_is_ws(text[last]) && css_hex_escape_ends(text, last);
}

/* Whether the last code point of text belongs to a name through an escape: one a backslash escapes, or the whitespace
   closing a hex escape. Such a name runs on into a following name code point although its last byte is no name code
   point or reads as a delimiter (CSS Syntax 3 §4.3.7, §4.3.11). Either needs a backslash before the last code point or
   whitespace as it, which the inline test checks before the walk back. */
CSS_NOINLINE static int css_ends_in_escape_walk(const css_char *text, Py_ssize_t len) {
    return css_escapes(text, len - 1) || css_ends_in_hex_close(text, len);
}

static CSS_FORCEINLINE int css_ends_in_escape(const css_char *text, Py_ssize_t len) {
    return (css_is_ws(text[len - 1]) || (len > 1 && text[len - 2] == '\\')) && css_ends_in_escape_walk(text, len);
}

/* css_would_merge for text written straight after the len code points of out, which may end in an escape. */
CSS_NOINLINE static int css_would_merge_escaped(const css_char *out, Py_ssize_t len, int last_is_ident,
                                                const css_char *next, Py_ssize_t next_len) {
    return (css_is_ident(next[0]) && css_ends_in_escape(out, len)) ||
           css_would_merge(out[len - 1], last_is_ident, next, next_len);
}

/* Only input whose token_vec.escapes is set can write an escape, so the rest takes css_would_merge itself. */
static CSS_FORCEINLINE int css_would_merge_after(int escapes, const css_char *out, Py_ssize_t len, int last_is_ident,
                                                 const css_char *next, Py_ssize_t next_len) {
    return escapes ? css_would_merge_escaped(out, len, last_is_ident, next, next_len)
                   : css_would_merge(out[len - 1], last_is_ident, next, next_len);
}

/* Whether a string token ends in its own closing quote, rather than before a newline or at the end of input. */
static int css_string_closed(const css_char *text, Py_ssize_t len) {
    return len > 1 && text[len - 1] == text[0] && !css_escapes(text, len - 1);
}

/* A CSS_STR token ends in its closing quote: th_minify_css_bytes closes a string the input leaves open at its end, and
   a newline makes the token CSS_BAD. */
static void css_minify_string(css_buf *pool, const css_char *text, Py_ssize_t len, Py_ssize_t *out_off,
                              Py_ssize_t *out_len) {
    Py_ssize_t off = pool->len;
    cbuf_putc(pool, text[0]);
    css_strip_continuations(pool, text + 1, len - 2);
    cbuf_putc(pool, text[0]);
    *out_off = off;
    *out_len = pool->len - off;
}

static void css_minify_url(css_buf *pool, const css_char *text, Py_ssize_t len, Py_ssize_t *out_off,
                           Py_ssize_t *out_len) {
    Py_ssize_t off = pool->len;
    cbuf_put_run(pool, text, 4); /* the "url(" prefix */
    Py_ssize_t inner_start = 4;
    Py_ssize_t inner_end = len - 1; /* th_minify_css_bytes closes a url the input leaves open */
    while (inner_start < inner_end && css_is_ws(text[inner_start])) {
        inner_start++;
    }
    /* a whitespace after an unescaped `\` is not trailing: a space or tab there is escaped and part of the url, a
       newline makes the url bad (CSS Syntax 3 §4.3.6). Trimming it would leave the `\` to escape the `)`, and the url
       would run on into whatever follows it */
    while (inner_end > inner_start && css_is_ws(text[inner_end - 1]) && !css_escapes(text, inner_end - 1)) {
        inner_end--;
    }
    Py_ssize_t inner_len = inner_end - inner_start;
    const css_char *inner = text + inner_start;
    if (inner_len >= 2 && (inner[0] == '"' || inner[0] == '\'') && inner[inner_len - 1] == inner[0]) {
        /* a quoted body: strip continuations, then drop the quotes when the body is url-unquotable */
        css_buf scratch = {NULL, 0, 0, pool->oom};
        css_strip_continuations(&scratch, inner + 1, inner_len - 2);
        if (css_url_unquotable(scratch.data, scratch.len)) {
            cbuf_put_run(pool, scratch.data, scratch.len);
        } else {
            cbuf_putc(pool, inner[0]);
            cbuf_put_run(pool, scratch.data, scratch.len);
            cbuf_putc(pool, inner[0]);
        }
        cbuf_free(&scratch);
    } else {
        cbuf_put_run(pool, inner, inner_len);
    }
    cbuf_putc(pool, ')');
    *out_off = off;
    *out_len = pool->len - off;
}

static double css_run_to_double(const css_char *text, Py_ssize_t len) {
    char buffer[64];
    Py_ssize_t copy = len < 63 ? len : 63;
    for (Py_ssize_t index = 0; index < copy; index++) {
        buffer[index] = (char)text[index]; /* numeric token text is ASCII [+-.0-9eE] only */
    }
    buffer[copy] = '\0';
    return strtod(buffer, NULL);
}

static double css_hue_to_rgb(double lower, double upper, double hue) {
    if (hue < 0) {
        hue += 1.0;
    }
    if (hue > 1) {
        hue -= 1.0;
    }
    if (hue * 6.0 < 1.0) {
        return lower + (upper - lower) * hue * 6.0;
    }
    if (hue * 2.0 < 1.0) {
        return upper;
    }
    if (hue * 3.0 < 2.0) {
        return lower + (upper - lower) * (2.0 / 3.0 - hue) * 6.0;
    }
    return lower;
}

static void css_hsl_to_rgb(double hue, double saturation, double lightness, double *red, double *green, double *blue) {
    double upper = lightness <= 0.5 ? lightness * (saturation + 1.0) : lightness + saturation - lightness * saturation;
    double lower = lightness * 2.0 - upper;
    *red = css_hue_to_rgb(lower, upper, hue + 1.0 / 3.0);
    *green = css_hue_to_rgb(lower, upper, hue);
    *blue = css_hue_to_rgb(lower, upper, hue - 1.0 / 3.0);
}

/* An rgb channel (a fraction in [0,1]) folds to a hex byte only when it lands exactly on an 8-bit value. CSS Color 4
   §4.1/§15 lets modern (space-separated) syntax keep more than 8 bits of precision, so rounding a fractional channel
   to 8-bit hex changes the value; we fold only the exact case and keep the functional form otherwise. Out-of-range
   values are clamped to [0,255] first (§15), which is itself value-safe. Returns 1 and the byte on an exact fold. */
static int css_channel_to_bits(double channel, int *out) {
    double bits = channel * 255.0;
    bits = bits < 0.0 ? 0.0 : (bits > 255.0 ? 255.0 : bits);
    double rounded = floor(bits + 0.5);
    if (fabs(bits - rounded) > 1e-6) {
        return 0;
    }
    *out = (int)rounded;
    return 1;
}

/* Render an opaque rgb triple (exact 8-bit channels) as the shortest hex or color keyword. */
static void css_rgb_to_hex(css_buf *pool, int red, int green, int blue, Py_ssize_t *out_off, Py_ssize_t *out_len) {
    char hex[8];
    snprintf(hex, sizeof(hex), "#%02x%02x%02x", red, green, blue);
    css_char wide[7];
    for (int index = 0; index < 7; index++) {
        wide[index] = (css_char)(unsigned char)hex[index];
    }
    const th_css_color_entry *named = css_hex_to_name(wide, 7);
    if (named != NULL) {
        *out_off = pool_cstr(pool, named->val);
        *out_len = named->val_len;
        return;
    }
    if (hex[1] == hex[2] && hex[3] == hex[4] && hex[5] == hex[6]) {
        css_char packed[4] = {'#', wide[1], wide[3], wide[5]};
        *out_off = pool_run(pool, packed, 4);
        *out_len = 4;
        return;
    }
    *out_off = pool_run(pool, wide, 7);
    *out_len = 7;
}

/* Append an alpha value in its shorter form, swapping between number and percentage (CSS Color 4 §15: a percentage and
   its equivalent number are interchangeable). */
static void css_append_num_pct(css_buf *out, const css_char *text, Py_ssize_t len) {
    if (len == 3 && text[len - 1] == '%' && text[1] == '0') {
        cbuf_putc(out, '.');
        cbuf_putc(out, text[0]);
        return;
    }
    if (len > 2 && text[0] == '.' && text[1] == '0') {
        if (text[2] == '0') {
            cbuf_putc(out, '.');
            cbuf_put_run(out, text + 3, len - 3);
            cbuf_putc(out, '%');
            return;
        }
        if (len == 3) {
            cbuf_putc(out, text[2]);
            cbuf_putc(out, '%');
            return;
        }
    }
    cbuf_put_run(out, text, len);
}

/* Append a color-function component: the minified number, with a percent sign when it is a percentage. */
static void css_append_color_number(css_buf *out, const css_token *raw, int is_pct) {
    css_buf scratch = {NULL, 0, 0, out->oom};
    Py_ssize_t off;
    Py_ssize_t len;
    css_format_number(&scratch, raw->text, raw->text_len, is_pct, &off, &len);
    cbuf_put_run(out, scratch.data + off, len);
    if (is_pct) {
        cbuf_putc(out, '%');
    }
    cbuf_free(&scratch);
}

/* Try to fold the rgb()/rgba()/hsl()/hsla() call whose arguments are [start, end) (its name token sits at start - 2) to
   a hex, keyword, transparent or shortest functional form. Returns 1 and sets (off, len) and the component kind on
   success, 0 when the name is not a color function or the argument shape is not a color, and -1 when a calc(), which
   rendering the arguments may fold, stands where a number belongs. The name comes from the tokens so the call passes
   every argument in a register. */
CSS_NOINLINE static int css_try_color_func(css_buf *pool, token_vec *vec, Py_ssize_t start, Py_ssize_t end,
                                           Py_ssize_t *out_off, Py_ssize_t *out_len, css_compkind *kind) {
    const css_char *name = vec->items[start - 2].text;
    Py_ssize_t name_len = vec->items[start - 2].text_len;
    int is_rgb = css_run_ieq(name, name_len, "rgb") || css_run_ieq(name, name_len, "rgba");
    int is_hsl = css_run_ieq(name, name_len, "hsl") || css_run_ieq(name, name_len, "hsla");
    if (!is_rgb && !is_hsl) {
        return 0;
    }
    double values[4];
    int types[4]; /* 1 = percentage, 0 = number */
    const css_token *raws[4];
    int count = 0;
    int comma_count = 0;
    int slash_count = 0;
    int slash_at = -1;
    for (Py_ssize_t index = start; index < end; index++) {
        css_token *token = &vec->items[index];
        if (token->kind == CSS_COMMENT || token->kind == CSS_WS) {
            continue;
        }
        if (token->kind == CSS_DELIM && token->delim == '/') {
            slash_at = count;
            slash_count++;
            continue;
        }
        if (token->kind == CSS_DELIM && token->delim == ',') {
            if (++comma_count != count) {
                return 0;
            }
            continue;
        }
        if (token->kind != CSS_NUM || count >= 4) {
            /* a var()/env()/none/calc() argument (or a 5th component) means this is not a plain numeric color we can
               fold; keep the function verbatim rather than drop or reorder its arguments */
            return token->kind == CSS_IDENT && css_run_ieq(token->text, token->text_len, "calc") ? -1 : 0;
        }
        if (token->text_len >= 64) {
            return 0;
        }
        double magnitude = css_run_to_double(token->text, token->text_len);
        int is_pct = token->unit_len == 1 && (token->text + token->text_len)[0] == '%';
        if (is_pct) {
            magnitude /= 100.0;
        } else if (token->unit_len) {
            return 0;
        }
        values[count] = magnitude;
        types[count] = is_pct;
        raws[count] = token;
        count++;
    }
    if (count < 3) {
        return 0;
    }
    /* keep the function verbatim unless the arguments form a legal rgb()/hsl() shape (CSS Color 4 §4): the legacy form
       separates every value with a comma, the modern form separates with whitespace and takes an optional alpha after a
       single slash. A mixed or otherwise malformed shape (e.g. `rgb(0 0 0 .5)`) is invalid, so folding or rebuilding it
       would turn an invalid declaration into a valid color. */
    int has_comma = comma_count > 0;
    int has_slash = slash_count > 0;
    if (has_comma) {
        if (has_slash || comma_count != count - 1) {
            return 0;
        }
        if (is_rgb && (types[0] != types[1] || types[1] != types[2])) {
            return 0;
        }
    } else if (has_slash) {
        if (slash_count != 1 || count != 4 || slash_at != 3) {
            return 0;
        }
    } else if (count != 3) {
        return 0;
    }
    /* Keep alpha syntax when HSL saturation exceeds 100%: browser color paths disagree on clamping. */
    int oversaturated = is_hsl && types[1] && values[1] > 1.0;
    double alpha = 1.0;
    int has_alpha = count == 4;
    if (has_alpha) {
        /* alpha clamps to [0,1], so any alpha <= 0 over a zero rgb triple is the keyword transparent (rgba(0,0,0,0)) */
        int all_zero = values[0] == 0.0 && values[1] == 0.0 && values[2] == 0.0 && values[3] <= 0.0;
        if (all_zero) { /* rgba(0,0,0,0) is the keyword transparent, whose shortest form is the 4-digit hex #0000 */
            *out_off = pool_cstr(pool, "#0000");
            *out_len = 5;
            *kind = CK_HASH;
            return 1;
        }
        if (values[3] >= 1.0 && !oversaturated) {
            has_alpha = 0;
            count = 3;
        } else {
            alpha = values[3];
        }
    }
    /* Browser float values lose degree precision for large hues, so leave normalization to the browser. */
    int large_hue = is_hsl && (values[0] <= -16777216.0 || values[0] >= 16777216.0);
    /* alpha stays exactly 1.0 only on the paths that also clear has_alpha (count==3, or a fourth value of 1) */
    if (alpha == 1.0 && !oversaturated) {
        int bits[3];
        int foldable = 1;
        if (is_rgb) {
            for (int index = 0; index < 3; index++) {
                if (!css_channel_to_bits(types[index] ? values[index] : values[index] / 255.0, &bits[index])) {
                    foldable = 0;
                }
            }
        } else if (!types[0] && types[1] && types[2] && !large_hue) {
            double hue = values[0] / 360.0;
            hue -= floor(hue);
            double sat = values[1] < 0.0 ? 0.0 : values[1];
            double light = values[2] < 0.0 ? 0.0 : (values[2] > 1.0 ? 1.0 : values[2]);
            double channels[3];
            css_hsl_to_rgb(hue, sat, light, &channels[0], &channels[1], &channels[2]);
            for (int index = 0; index < 3; index++) {
                if (!css_channel_to_bits(channels[index], &bits[index])) {
                    foldable = 0;
                }
            }
        } else {
            foldable = 0; /* an hsl() whose hue is a percentage or saturation/lightness a number is not a color */
        }
        if (foldable) {
            css_rgb_to_hex(pool, bits[0], bits[1], bits[2], out_off, out_len);
            *kind = pool->data[*out_off] == '#' ? CK_HASH : CK_IDENT;
            return 1;
        }
    }
    /* opaque-but-inexact or non-opaque: rebuild the function in shortest form, keeping rgb percentages as integers
       when they fall on exact 20% steps (51/102/.../255) */
    css_buf result = {NULL, 0, 0, pool->oom};
    /* rgb()/hsl() are the modern aliases of rgba()/hsla() and take an optional alpha, so always use the shorter
       three-letter name (CSS Color 4 §4): rgba(...) -> rgb(...), hsla(...) -> hsl(...) */
    cbuf_puts(&result, is_rgb ? "rgb" : "hsl");
    cbuf_putc(&result, '(');
    const char *separator = has_slash ? " " : (has_comma ? "," : " ");
    int exact = is_rgb;
    int bits[3];
    if (is_rgb) {
        for (int index = 0; index < 3; index++) {
            double scaled = values[index] * 5.0;
            if (!types[index] || scaled != floor(scaled + 0.5)) {
                exact = 0;
            } else {
                bits[index] = scaled <= 0.0 ? 0 : (scaled >= 5.0 ? 255 : 51 * (int)scaled);
            }
        }
    }
    for (int index = 0; index < 3; index++) {
        if (index > 0) {
            cbuf_puts(&result, separator);
        }
        if (is_rgb && exact) {
            char buffer[8];
            int written = snprintf(buffer, sizeof(buffer), "%d", bits[index]);
            for (int pos = 0; pos < written; pos++) {
                cbuf_putc(&result, (css_char)(unsigned char)buffer[pos]);
            }
        } else if (index == 0 && large_hue) {
            const css_token *raw = raws[index];
            Py_ssize_t offset = raw->text[0] == '+';
            cbuf_put_run(&result, raw->text + offset, raw->text_len - offset);
        } else {
            css_append_color_number(&result, raws[index], types[index]);
        }
    }
    if (has_alpha) {
        css_buf alpha_text = {NULL, 0, 0, pool->oom};
        css_append_color_number(&alpha_text, raws[3], types[3]);
        cbuf_puts(&result, has_slash ? "/" : ",");
        if (oversaturated) {
            cbuf_put_run(&result, alpha_text.data, alpha_text.len);
        } else {
            css_append_num_pct(&result, alpha_text.data, alpha_text.len);
        }
        cbuf_free(&alpha_text);
    }
    cbuf_putc(&result, ')');
    *out_off = pool_run(pool, result.data, result.len);
    *out_len = result.len;
    *kind = CK_FUNC;
    cbuf_free(&result);
    return 1;
}

/* A token cursor for the grammar. baseline is the Baseline year the caller targets (0 = only long-interoperable
   syntax), so the renderer can gate a transform on the year its output syntax reached Baseline: a transform tagged
   with year Y is emitted only when baseline >= Y. media_next holds the rendered prelude (name through '{') of the
   @media at token index media_at, which css_media_continues read and found to carry a different query; media_body is
   the index just past its '{'. media_at is -1 until then. */
typedef struct {
    token_vec *vec;
    Py_ssize_t index;
    int baseline;
    Py_ssize_t media_at;
    Py_ssize_t media_body;
    css_buf media_next;
    int no_top_block;
    int style_attr; /* the tokens are a style="" value, whose own level sits in no block and holds no nested rule */
    int quiet;      /* nesting depth of declaration blocks: their bang comments are written by the rule holding them */
} cursor;

static css_token *cursor_peek(cursor *cur) {
    return cur->index < cur->vec->len ? &cur->vec->items[cur->index] : NULL;
}

/* The simple blocks a run of delim tokens holds open, innermost last. Consuming a simple block ends only at the closer
   of its own kind (CSS Syntax 3 §5.4.7), so a `)` inside `[` or a `}` inside `(` is a plain component value. The
   first CSS_SHALLOW_BLOCKS openers live inline, so the common shallow run allocates nothing. */
#define CSS_SHALLOW_BLOCKS 32

typedef struct {
    css_char shallow[CSS_SHALLOW_BLOCKS];
    css_buf deep; /* the openers past the shallow ones */
    Py_ssize_t len;
} css_blocks;

static inline css_char css_blocks_top(const css_blocks *blocks) {
    return blocks->len <= CSS_SHALLOW_BLOCKS ? blocks->shallow[blocks->len - 1]
                                             : blocks->deep.data[blocks->len - CSS_SHALLOW_BLOCKS - 1];
}

static inline void css_blocks_pop(css_blocks *blocks) {
    blocks->len--;
    if (blocks->len >= CSS_SHALLOW_BLOCKS) {
        blocks->deep.len--;
    }
}

static inline void css_blocks_step(css_blocks *blocks, css_char delim) {
    if (delim == '(' || delim == '[' || delim == '{') {
        if (blocks->len < CSS_SHALLOW_BLOCKS) {
            blocks->shallow[blocks->len] = delim;
        } else {
            Py_ssize_t held = blocks->deep.len;
            cbuf_putc(&blocks->deep, delim);
            if (blocks->deep.len == held) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return;                     /* GCOVR_EXCL_LINE: the call's oom flag fails it as a whole */
            }
        }
        blocks->len++;
    } else if ((delim == ')' || delim == ']' || delim == '}') && blocks->len > 0 &&
               css_blocks_top(blocks) == (delim == ')' ? '(' : delim - 2)) {
        /* `[` and `{` sit two code points before their closers, `(` one */
        css_blocks_pop(blocks);
    }
}

/* Write the closer of each block still open, innermost first, and release the stack. */
static void css_blocks_close(css_blocks *blocks, css_buf *out) {
    while (blocks->len > 0) {
        css_char opener = css_blocks_top(blocks);
        cbuf_putc(out, opener == '(' ? ')' : opener + 2);
        css_blocks_pop(blocks);
    }
    cbuf_free(&blocks->deep);
}

/* css_blocks_close for closers written where the input ends: the spelling pass gives a name ending in a hex escape its
   closing space before a closer the input writes, so one written here gets that space too. */
static void css_blocks_close_at_end(css_blocks *blocks, css_buf *out) {
    if (blocks->len > 0 && css_hex_escape_ends(out->data, out->len)) {
        cbuf_putc(out, ' ');
    }
    css_blocks_close(blocks, out);
}

/* Scans that see only parentheses count them, since only a `)` closes one; the first `[` or `{` hands the scan to
   css_scan_stacked. Starting at that opener, with parens_open `(` blocks around it, return the index of the first
   delimiter in stops outside every block, or end. Kept out of line so the counting loops stay small. */
CSS_NOINLINE static Py_ssize_t css_scan_stacked(token_vec *vec, Py_ssize_t index, Py_ssize_t end,
                                                Py_ssize_t parens_open, const char *stops) {
    css_blocks blocks = {.deep = {NULL, 0, 0, vec->oom}};
    for (Py_ssize_t paren = 0; paren < parens_open; paren++) {
        css_blocks_step(&blocks, '(');
    }
    for (; index < end; index++) {
        if (vec->items[index].kind != CSS_DELIM) {
            continue;
        }
        css_char delim = vec->items[index].delim;
        if (blocks.len == 0 && strchr(stops, (int)delim) != NULL) {
            break;
        }
        css_blocks_step(&blocks, delim);
    }
    cbuf_free(&blocks.deep);
    return index;
}

/* Advance the cursor over a run of component values up to a stop delimiter outside every block, and return the end
   index; the run is [start, end). */
static Py_ssize_t css_read_until(cursor *cur, const char *stops) {
    Py_ssize_t parens_open = 0;
    while (cur->index < cur->vec->len) {
        css_token *token = &cur->vec->items[cur->index];
        if (token->kind == CSS_DELIM) {
            css_char delim = token->delim;
            if (parens_open == 0 && strchr(stops, (int)delim) != NULL) {
                break;
            }
            if (delim == '(') {
                parens_open++;
            } else if (delim == ')' && parens_open > 0) {
                parens_open--;
            } else if (delim == '[' || delim == '{') {
                cur->index = css_scan_stacked(cur->vec, cur->index, cur->vec->len, parens_open, stops);
                break;
            }
        }
        cur->index++;
    }
    return cur->index;
}

/* css_match_paren once a scan has met CSS_PAREN_MEMO_DEPTH nested calls. A walk asks about a function and then about
   each function in its arguments, so nested calls would each rescan the tokens of the calls inside them. This scan
   therefore records the closer of every nested `(` it passes in vec->closers, keeping the openers still waiting for one
   on a stack threaded through the same table as -(around + 2). A `[` or `{` hands the rest to css_scan_stacked, so the
   waiting openers go back to unknown, and a recorded closer is the one CSS Syntax 3 §5.4.9 matches to the opener.
   Every caller bounds the scan at the closer of an enclosing function or the end of a value, and neither can fall
   inside the opener's own block, so a recorded closer always sits before end. */
CSS_NOINLINE static Py_ssize_t css_match_paren_memo(token_vec *vec, Py_ssize_t open_paren, Py_ssize_t end) {
    Py_ssize_t *closers = vec->closers;
    if (closers == NULL) {
        closers = vec->closers = css_calloc((size_t)vec->len, sizeof(Py_ssize_t));
        if (closers == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            *vec->oom = 1;     /* GCOVR_EXCL_LINE: allocation-failure path */
            return end;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    if (closers[open_paren] > 0) {
        return closers[open_paren];
    }
    Py_ssize_t parens_open = 0;
    Py_ssize_t waiting = -1;
    for (Py_ssize_t index = open_paren + 1; index < end; index++) {
        TH_WORK_STEP();
        if (vec->items[index].kind != CSS_DELIM) {
            continue;
        }
        css_char delim = vec->items[index].delim;
        if (delim == '(') {
            parens_open++;
            closers[index] = -(waiting + 2);
            waiting = index;
        } else if (delim == ')' && parens_open-- == 0) {
            closers[open_paren] = index;
            return index;
        } else if (delim == ')') {
            Py_ssize_t around = -closers[waiting] - 2;
            closers[waiting] = index;
            waiting = around;
        } else if (delim == '[' || delim == '{') {
            while (waiting >= 0) {
                Py_ssize_t around = -closers[waiting] - 2;
                closers[waiting] = 0;
                waiting = around;
            }
            return css_scan_stacked(vec, index, end, parens_open, ")");
        }
    }
    while (waiting >= 0) {
        Py_ssize_t around = -closers[waiting] - 2;
        closers[waiting] = 0;
        waiting = around;
    }
    return end;
}

/* Find the index of the ')' matching an opening '(' that sits at open_paren, or end when the arguments run to it. Kept
   out of line: inlined into css_emit_function's nested-call path it runs slower than the call it saves. A value nesting
   CSS_PAREN_MEMO_DEPTH calls, which ordinary values never reach, moves to css_match_paren_memo for good: the table it
   keeps costs a cleared slot per token of the vector. */
#define CSS_PAREN_MEMO_DEPTH 4
CSS_NOINLINE static Py_ssize_t css_match_paren(token_vec *vec, Py_ssize_t open_paren, Py_ssize_t end) {
    if (vec->closers != NULL) {
        return css_match_paren_memo(vec, open_paren, end);
    }
    Py_ssize_t parens_open = 0;
    for (Py_ssize_t index = open_paren + 1; index < end; index++) {
        TH_WORK_STEP();
        if (vec->items[index].kind != CSS_DELIM) {
            continue;
        }
        css_char delim = vec->items[index].delim;
        if (delim == '(' && ++parens_open == CSS_PAREN_MEMO_DEPTH) {
            return css_match_paren_memo(vec, open_paren, end);
        } else if (delim == ')' && parens_open-- == 0) {
            return index;
        } else if (delim == '[' || delim == '{') {
            return css_scan_stacked(vec, index, end, parens_open, ")");
        }
    }
    return end;
}

/* css_match_paren for every block of the tokens [start, end) in one pass: closers[opener - start] is the index of the
   closer of the `(`, `[` or `{` at opener, or end when the block runs to it. It serves a walk that asks about a
   function and then about the functions in its arguments, where a css_match_paren each reads a nested call's tokens
   once for every function around it. An open block holds the index of the block around it until its closer turns up,
   so the table doubles as the stack. Returns NULL when the allocation fails. Kept out of line: only a filter value
   that calls a math function or drop-shadow() reaches it. */
CSS_NOINLINE static Py_ssize_t *css_match_blocks(token_vec *vec, Py_ssize_t start, Py_ssize_t end) {
    /* GCOVR_EXCL_START: a block count past SIZE_MAX needs a 32-bit build and a value of hundreds of megabytes */
    const size_t count = (size_t)(end - start);
    if (count > SIZE_MAX / sizeof(Py_ssize_t)) {
        *vec->oom = 1;
        return NULL;
    }
    /* GCOVR_EXCL_STOP */
    Py_ssize_t *closers = css_malloc(count * sizeof(Py_ssize_t));
    if (closers == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        *vec->oom = 1;     /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t open = -1;
    for (Py_ssize_t index = start; index < end; index++) {
        TH_WORK_STEP();
        if (vec->items[index].kind != CSS_DELIM) {
            continue;
        }
        css_char delim = vec->items[index].delim;
        if (delim == '(' || delim == '[' || delim == '{') {
            closers[index - start] = open;
            open = index;
        } else if ((delim == ')' || delim == ']' || delim == '}') && open >= 0 &&
                   vec->items[open].delim == (delim == ')' ? '(' : delim - 2)) {
            /* `[` and `{` sit two code points before their closers, `(` one */
            Py_ssize_t around = closers[open - start];
            closers[open - start] = index;
            open = around;
        }
    }
    while (open >= 0) {
        Py_ssize_t around = closers[open - start];
        closers[open - start] = end;
        open = around;
    }
    return closers;
}

/* The CSS Values 4 §10 math functions: their arguments are calculations, where a bare 0 is a <number> that no longer
   type-checks against a length, and a '+' or '-' operator needs whitespace on both sides. */
static int css_is_math_func(const css_char *name, Py_ssize_t len) {
    static const char *const math_funcs[] = {"abs", "acos", "asin",  "atan", "atan2", "calc", "clamp",
                                             "cos", "exp",  "hypot", "log",  "max",   "min",  "mod",
                                             "pow", "rem",  "round", "sign", "sin",   "sqrt", "tan"};
    css_char first = css_lower(name[0]);
    for (size_t index = 0; index < sizeof(math_funcs) / sizeof(math_funcs[0]); index++) {
        if (css_run_ieq_first(name, len, first, math_funcs[index])) {
            return 1;
        }
    }
    return 0;
}

/* Trim trailing spaces already written to a scratch buffer, but never below floor: the pool holds the text of earlier
   rules below a selector's start, and a leading combinator must not trim into it. A space an odd run of backslashes
   precedes is a `\ ` escape of U+0020 (CSS Syntax 3 §4.3.7), a name code point, so it is kept; after an even run (`\\`)
   the space is whitespace. */
static void css_rtrim_above(css_buf *buffer, Py_ssize_t floor) {
    while (buffer->len > floor && buffer->data[buffer->len - 1] == ' ' && !css_escapes(buffer->data, buffer->len - 1)) {
        buffer->len--;
    }
}

static void css_rtrim(css_buf *buffer) {
    css_rtrim_above(buffer, 0);
}

/* css_rtrim that keeps the space closing a hex escape. The spelling pass writes one after every name ending in a hex
   escape, and text kept as written (stray text) keeps it, so dropping it here spells the name differently once the
   next pass reads the output as such text. Only input whose token_vec.escapes is set can end in an escape, and the
   at-rule name before a prelude keeps the buffer non-empty. */
static CSS_FORCEINLINE void css_rtrim_name_end(int escapes, css_buf *buffer) {
    if (!escapes || !css_ends_in_hex_close(buffer->data, buffer->len)) {
        css_rtrim(buffer);
    }
}

static void css_minify_func_args(css_buf *pool, token_vec *vec, Py_ssize_t start, Py_ssize_t end, const css_char *name,
                                 Py_ssize_t name_len, css_buf *out, int *raw_fallback, Py_ssize_t split,
                                 Py_ssize_t *split_len);
static int css_is_ident_string(const css_char *text, Py_ssize_t len);
CSS_NOINLINE static void css_close_function_args(token_vec *vec, Py_ssize_t start, Py_ssize_t end, css_buf *args);
CSS_NOINLINE static void css_close_raw_blocks(token_vec *vec, Py_ssize_t start, Py_ssize_t end, css_buf *out);
static int css_can_unquote(const css_char *text, Py_ssize_t len, const token_vec *vec, Py_ssize_t next,
                           Py_ssize_t end) {
    if (!css_is_ident_string(text, len)) {
        return 0;
    }
    while (next < end && vec->items[next].kind == CSS_COMMENT) {
        next++;
    }
    return next == end || !css_would_merge(text[len - 1], 1, vec->items[next].text, vec->items[next].text_len);
}

static int css_arg_is_zero(const css_char *text, Py_ssize_t len) {
    return (len == 1 && text[0] == '0') || (len == 2 && text[0] == '0' && text[1] == '%');
}

/* The index of the comma between the two arguments of a translate() or scale() whose argument tokens are [start, end),
   or end for any other argument count. The comma is looked up among the tokens, outside every block: in the rendered
   text a comma inside a string, a comment or a nested block reads like a separator, and cutting the text there leaves
   that string, comment or block open. Kept out of line, as is css_collapse_transform_args: only translate() and
   scale() reach them, and inlined into css_emit_function they cost every other call there a register. */
CSS_NOINLINE static Py_ssize_t css_transform_comma(token_vec *vec, Py_ssize_t start, Py_ssize_t end) {
    Py_ssize_t comma = end;
    Py_ssize_t depth = 0;
    for (Py_ssize_t index = start; index < end; index++) {
        const css_token *token = &vec->items[index];
        if (token->kind != CSS_DELIM) {
            continue;
        }
        if (token->delim == '[' || token->delim == '{') {
            comma = css_scan_stacked(vec, start, end, 0, ",");
            if (comma < end && css_scan_stacked(vec, comma + 1, end, 0, ",") < end) {
                return end; /* more than two arguments: not a form we collapse */
            }
            return comma;
        }
        if (token->delim == '(') {
            depth++;
        } else if (token->delim == ')') { /* the call's own `)` ends the range, so no `)` here closes past it */
            depth--;
        } else if (token->delim == ',' && depth == 0) {
            if (comma < end) { /* more than two arguments: not a form we collapse */
                return end;
            }
            comma = index;
        }
    }
    return comma;
}

/* Drop a redundant trailing argument from a transform function: translate(x,0) -> translate(x) and
   translate(0,0) -> translate(0) (the omitted Y defaults to 0), scale(n,n) -> scale(n). These are exact identities,
   so the transform is value-safe; translate3d and the single-axis variants are intentionally left untouched. args
   holds the two rendered arguments around the comma css_transform_comma found, the first of them first_len long. */
CSS_NOINLINE static void css_collapse_transform_args(int is_translate, css_buf *args, Py_ssize_t first_len) {
    if (*args->oom) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;       /* GCOVR_EXCL_LINE: a failed growth may have dropped the comma */
    }
    const css_char *second = args->data + first_len + 1;
    Py_ssize_t second_len = args->len - first_len - 1;
    if ((is_translate && css_arg_is_zero(second, second_len)) ||
        (!is_translate && first_len == second_len &&
         memcmp(args->data, second, (size_t)first_len * sizeof(css_char)) == 0)) {
        args->len = first_len;
    }
}

/* Argument minification uses the pool as scratch; buffer arguments separately to avoid interleaving output. A function
   with no matching `)` runs to the end of the input, as css_read_until reads blocks the same way; the arguments then
   close their own blocks before the function's `)`, which would otherwise close an inner `(` on the next pass and leave
   the function open. A translate() or scale() renders its arguments in one pass that records where the comma falls,
   since only a math function takes the raw fallback, which rewrites the whole buffer. */
static void css_render_function(css_buf *pool, token_vec *vec, Py_ssize_t name_index, Py_ssize_t close_index,
                                Py_ssize_t *out_off, Py_ssize_t *out_len) {
    css_token *name_token = &vec->items[name_index];
    css_buf args = {NULL, 0, 0, pool->oom};
    int raw_fallback = 0;
    Py_ssize_t comma = close_index;
    /* the lengths spare every other function the name comparisons, and tell translate from scale afterwards */
    if ((name_token->text_len == 9 && css_run_ieq(name_token->text, name_token->text_len, "translate")) ||
        (name_token->text_len == 5 && css_run_ieq(name_token->text, name_token->text_len, "scale"))) {
        comma = css_transform_comma(vec, name_index + 2, close_index);
    }
    Py_ssize_t first_len = -1;
    css_minify_func_args(pool, vec, name_index + 2, close_index, name_token->text, name_token->text_len, &args,
                         &raw_fallback, comma, &first_len);
    if (first_len >= 0) {
        css_collapse_transform_args(name_token->text_len == 9, &args, first_len);
    }
    if (close_index == vec->len) {
        if (raw_fallback) {
            /* Raw arguments still contain nested functions, so their blocks must be counted too. */
            css_close_raw_blocks(vec, name_index + 2, close_index, &args);
        } else {
            css_close_function_args(vec, name_index + 2, close_index, &args);
        }
    }
    *out_off = pool->len;
    cbuf_put_run(pool, name_token->text, name_token->text_len);
    cbuf_putc(pool, '(');
    cbuf_put_run(pool, args.data, args.len);
    cbuf_free(&args);
    cbuf_putc(pool, ')');
    *out_len = pool->len - *out_off;
}

/* A calc() simplifier. It evaluates the expression exactly with rational arithmetic and bails -- keeping the input
   verbatim -- on anything it cannot prove safe: an opaque term (var/min/max/clamp/env/an unknown function), units
   that do not combine, integer overflow, or a non-terminating decimal result. So every rewrite is value-exact. */
#define CALC_MAX_TERMS 16
#define CALC_MAX_UNIT 12

#endif /* TURBOHTML_CSS_VALUE_H */
