/* Translate a CSS selector list into an equivalent XPath 1.0 expression, the engine
   behind turbohtml.convert.css_to_xpath (the cssselect replacement). compiled as its own
   translation unit (spec-tracked in issue #478); it reuses the selector parser (run with no
   tree: atoms stay unresolved, only the parsed structure matters).

   The output is not cssselect's string: every emitted predicate is context-free (no
   bare position() tests), so the same fragment is valid as a step predicate and inside
   a nested condition, and the selected node-set matches turbohtml's own CSS engine --
   including the HTML case-insensitive attribute set and the Selectors 4 semantics of
   :empty and the input pseudo-classes, where cssselect approximates. Constructs XPath
   1.0 cannot express (:scope beyond the leftmost compound, :dir(), :default, of-type
   pseudo-classes without a type) raise NotImplementedError, which the Python facade
   maps to turbohtml.convert.ExpressionError. */

#include "core/vec.h"
#include "core/work_steps.h"
#include "dom/nodes.h"
#include "css/select/selector.h"

/* The longest expression a selector may translate to, in code points. XPath 1.0 cannot name a subexpression, so every
   An+B term of :nth-child(An+B of S) spells the condition for S out again, and nesting such clauses multiplies the
   text by up to three per level; past the cap the selector is reported as untranslatable. */
#define XT_MAX_OUTPUT ((Py_ssize_t)1 << 24)

typedef struct {
    Py_UCS4 *data;
    Py_ssize_t len;
    Py_ssize_t cap;
    Py_ssize_t limit; /* the length the output may not pass, 0 for no bound */
    int failed;       /* an allocation failed or the output passed limit; emission becomes a no-op */
    int overlong;     /* the output passed limit */
} xt_buf;

typedef struct {
    xt_buf out;
    const char *error; /* the ExpressionError message, NULL while translatable */
} xt_ctx;

static void xt_reserve(xt_buf *buf, Py_ssize_t extra) {
    if (buf->len + extra <= buf->cap) {
        return;
    }
    if (buf->limit != 0 && buf->len + extra > buf->limit) {
        buf->failed = 1;
        buf->overlong = 1;
        return;
    }
    size_t cap;
    size_t bytes;
    int grew = th_grow_cap((size_t)(buf->len + extra), (size_t)buf->cap, 256, sizeof(Py_UCS4), &cap, &bytes);
    if (!grew) {         /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
        buf->failed = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        return;          /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
    }
    Py_UCS4 *fresh = PyMem_Realloc(buf->data, bytes);
    if (fresh == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        buf->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    buf->data = fresh;
    buf->cap = (Py_ssize_t)cap;
}

static void xt_char(xt_buf *buf, Py_UCS4 ch) {
    xt_reserve(buf, 1);
    if (buf->failed) {
        return;
    }
    buf->data[buf->len++] = ch;
}

/* Append an ASCII string (the emitters' fixed XPath syntax). */
static void xt_text(xt_buf *buf, const char *text) {
    Py_ssize_t length = (Py_ssize_t)strlen(text);
    xt_reserve(buf, length);
    if (buf->failed) {
        return;
    }
    for (Py_ssize_t index = 0; index < length; index++) {
        buf->data[buf->len++] = (Py_UCS4)(unsigned char)text[index];
    }
}

/* Append a code-point slice, ASCII-lowercased when fold is set. */
static void xt_slice(xt_buf *buf, const Py_UCS4 *text, Py_ssize_t length, int fold) {
    xt_reserve(buf, length);
    if (buf->failed) {
        return;
    }
    for (Py_ssize_t index = 0; index < length; index++) {
        buf->data[buf->len++] = sel_fold(text[index], fold);
    }
}

/* Append a copy of the buffer's own run at start; it is named by offset because growing the buffer may move it. */
static void xt_repeat(xt_buf *buf, Py_ssize_t start, Py_ssize_t length) {
    xt_reserve(buf, length);
    if (buf->failed) {
        return; /* the copy would pass the limit, or an allocation failed */
    }
    memcpy(buf->data + buf->len, buf->data + start, (size_t)length * sizeof(Py_UCS4));
    buf->len += length;
}

static void xt_int(xt_buf *buf, long value) {
    char digits[24];
    (void)snprintf(digits, sizeof(digits), "%ld", value);
    xt_text(buf, digits);
}

/* Whether a name can appear verbatim as an XPath name test / @-reference; the same
   conservative pattern cssselect uses. The letter and digit tests use the unsigned-wrap
   range form (one comparison each) so every gcov branch here is reachable. */
static int xt_safe_name(const Py_UCS4 *name, Py_ssize_t length) {
    /* the selector parser rejects empty identifiers, so length is at least 1 */
    if ((name[0] | 32) - 'a' >= 26 && name[0] != '_') {
        return 0;
    }
    for (Py_ssize_t index = 1; index < length; index++) {
        TH_WORK_STEP();
        Py_UCS4 ch = name[index];
        if ((ch | 32) - 'a' >= 26 && ch - '0' >= 10 && ch != '_' && ch != '.' && ch != '-') {
            return 0;
        }
    }
    return 1;
}

/* Whether the slice contains CSS whitespace (a ~= / class token can never match one). */
static int xt_has_space(const Py_UCS4 *text, Py_ssize_t length) {
    for (Py_ssize_t index = 0; index < length; index++) {
        if (is_space(text[index])) {
            return 1;
        }
    }
    return 0;
}

/* Emit an XPath 1.0 string literal. XPath has no quote escapes, so a value holding
   both quote kinds becomes a concat() of single-quoted runs and double-quoted
   apostrophe runs (the cssselect xpath_literal construction). */
static void xt_literal(xt_ctx *ctx, const Py_UCS4 *text, Py_ssize_t length) {
    int squote = 0;
    int dquote = 0;
    for (Py_ssize_t index = 0; index < length; index++) {
        TH_WORK_STEP();
        squote |= text[index] == '\'';
        dquote |= text[index] == '"';
    }
    if (!squote || !dquote) {
        Py_UCS4 quote = squote ? '"' : '\'';
        xt_char(&ctx->out, quote);
        xt_slice(&ctx->out, text, length, 0);
        xt_char(&ctx->out, quote);
        return;
    }
    xt_text(&ctx->out, "concat(");
    Py_ssize_t cursor = 0;
    int first = 1;
    while (cursor < length) {
        Py_UCS4 quote = text[cursor] == '\'' ? '"' : '\'';
        Py_ssize_t start = cursor;
        while (cursor < length && (text[cursor] == '\'') == (quote == '"')) {
            cursor++;
        }
        if (!first) {
            xt_char(&ctx->out, ',');
        }
        first = 0;
        xt_char(&ctx->out, quote);
        xt_slice(&ctx->out, text + start, cursor - start, 0);
        xt_char(&ctx->out, quote);
    }
    xt_text(&ctx->out, ")");
}

/* Emit a literal of the transformed attribute value: ASCII-lowercased when fold (the
   case-insensitive comparisons lowercase both sides), space-padded for the ~= token
   test, or dash-suffixed for the |= prefix test. */
static inline void xt_value_literal(xt_ctx *ctx, const Py_UCS4 *value, Py_ssize_t length, int fold, int pad, int dash) {
    if (!fold && !pad && !dash) {
        xt_literal(ctx, value, length);
        return;
    }
    /* GCOVR_EXCL_START: needs a 32-bit build and a value of over a billion code points */
    Py_UCS4 *temp = TH_UNLIKELY((size_t)(length + 3) > SIZE_MAX / sizeof(Py_UCS4))
                        ? NULL
                        : PyMem_Malloc((size_t)(length + 3) * sizeof(Py_UCS4));
    /* GCOVR_EXCL_STOP */
    if (temp == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t at = 0;
    if (pad) {
        temp[at++] = ' ';
    }
    for (Py_ssize_t index = 0; index < length; index++) {
        temp[at++] = sel_fold(value[index], fold);
    }
    if (pad) {
        temp[at++] = ' ';
    }
    if (dash) {
        temp[at++] = '-';
    }
    xt_literal(ctx, temp, at);
    PyMem_Free(temp);
}

/* Emit the node-set reference for an attribute: @name for a safe name, otherwise the
   attribute::*[name() = '...'] form XPath needs for names its grammar rejects. */
static void xt_attr_ref(xt_ctx *ctx, const sel_simple *simple) {
    if (xt_safe_name(simple->name, simple->name_len)) {
        xt_char(&ctx->out, '@');
        xt_slice(&ctx->out, simple->name, simple->name_len, 1);
        return;
    }
    xt_text(&ctx->out, "attribute::*[name() = ");
    xt_value_literal(ctx, simple->name, simple->name_len, 1, 0, 0);
    xt_char(&ctx->out, ']');
}

/* Emit the attribute's comparison value: the reference itself, wrapped in an
   ASCII-lowercasing translate() when the comparison is case-insensitive. */
static void xt_attr_value_ref(xt_ctx *ctx, const sel_simple *simple, int fold) {
    if (!fold) {
        xt_attr_ref(ctx, simple);
        return;
    }
    xt_text(&ctx->out, "translate(");
    xt_attr_ref(ctx, simple);
    xt_text(&ctx->out, ", 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')");
}

/* translate() of an absent attribute is also '', so a folded comparison against the
   empty value ([att="" i], [att|="" i]) would match elements without the attribute;
   guard such a match on the attribute's presence. */
static void xt_empty_folded_guard(xt_ctx *ctx, const sel_simple *simple, int fold) {
    if (fold && simple->value_len == 0) {
        xt_attr_ref(ctx, simple);
        xt_text(&ctx->out, " and ");
    }
}

/* Emit translate(@name, upper, lower) for a known safe ASCII attribute name (the
   input pseudo-classes compare @type and friends case-insensitively). */
static void xt_folded_attr(xt_ctx *ctx, const char *name) {
    xt_text(&ctx->out, "translate(@");
    xt_text(&ctx->out, name);
    xt_text(&ctx->out, ", 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')");
}

static int xt_compound_conds(xt_ctx *ctx, const sel_compound *compound);
static void xt_condition_alts(xt_ctx *ctx, const sel_complex *alts, int count);
static void xt_has_path(xt_ctx *ctx, const sel_complex *rel);

/* The compound's type simple, or NULL when it has none. The parser admits a type selector only first, so one look
   suffices; scanning the compound for each of-type pseudo-class is quadratic in its length. */
static const sel_simple *xt_type_simple(const sel_compound *compound) {
    return compound->simples[0].kind == 'e' ? &compound->simples[0] : NULL;
}

/* The sibling axis an nth-* condition counts over: the detached axis step and, under an 'of S' list, the run of the
   output that already holds the condition for S (the self test), which the step's predicate repeats. */
typedef struct {
    const Py_UCS4 *step;
    Py_ssize_t step_len;
    Py_ssize_t of_at;  /* where the 'of S' condition starts in the output */
    Py_ssize_t of_len; /* its length; 0 without an 'of S' list */
} xt_axis;

/* Emit the axis of one count() term. The 'of S' predicate is copied from the output rather than translated again,
   so S is translated once however many terms and nesting levels repeat it. */
static void xt_emit_axis(xt_ctx *ctx, const xt_axis *axis) {
    xt_slice(&ctx->out, axis->step, axis->step_len, 0);
    if (axis->of_len == 0) {
        return;
    }
    xt_char(&ctx->out, '[');
    xt_repeat(&ctx->out, axis->of_at, axis->of_len);
    xt_char(&ctx->out, ']');
}

/* Emit the An+B condition over a sibling count expression (the axis text), following
   the same derivation cssselect documents: with EXPR = count(axis) = position-1, an
   index matches An+B for some n >= 0 iff
     a == 0: EXPR = b-1
     a > 0:  EXPR >= b-1  and  (EXPR - (b-1)) mod a = 0
     a < 0:  EXPR <= b-1  and  ((b-1) - EXPR) mod -a = 0
   The mod operand is shifted by a non-negative constant so the dividend stays
   non-negative and truncating mod cannot flip its sign. Returns the number of
   condition terms written (0 when every index matches). */
static int xt_nth(xt_ctx *ctx, int nth_a, int nth_b, const xt_axis *axis) {
    long b_minus_1 = (long)nth_b - 1;
    if (nth_a == 1 && b_minus_1 <= 0) {
        return 0; /* n+b with b <= 1 matches every position */
    }
    if (nth_a <= 0 && b_minus_1 < 0) {
        xt_text(&ctx->out, "false()");
        return 1; /* a fixed or descending series that starts below the first position */
    }
    if (nth_a == 0) {
        xt_text(&ctx->out, "count(");
        xt_emit_axis(ctx, axis);
        xt_text(&ctx->out, ") = ");
        xt_int(&ctx->out, b_minus_1);
        return 1;
    }
    int wrote = 0;
    if (nth_a < 0 || b_minus_1 > 0) {
        xt_text(&ctx->out, "count(");
        xt_emit_axis(ctx, axis);
        xt_text(&ctx->out, nth_a > 0 ? ") >= " : ") <= ");
        xt_int(&ctx->out, b_minus_1);
        wrote = 1;
    }
    long step = nth_a > 0 ? nth_a : -(long)nth_a;
    if (step != 1) {
        if (wrote) {
            xt_text(&ctx->out, " and ");
        }
        long shift = ((-b_minus_1) % step + step) % step;
        if (shift != 0) {
            xt_text(&ctx->out, "(count(");
        } else {
            xt_text(&ctx->out, "count(");
        }
        xt_emit_axis(ctx, axis);
        xt_char(&ctx->out, ')');
        if (shift != 0) {
            xt_text(&ctx->out, " + ");
            xt_int(&ctx->out, shift);
            xt_char(&ctx->out, ')');
        }
        xt_text(&ctx->out, " mod ");
        xt_int(&ctx->out, step);
        xt_text(&ctx->out, " = 0");
        wrote++;
    }
    return wrote;
}

/* Copy the emitted tail of the output (from mark) into a fresh slice and truncate the
   output back, so a fragment can be re-spliced (the nth-* count axis appears in up to
   two terms). Returns NULL on a failed buffer, and fails the buffer on allocation failure. */
static Py_UCS4 *xt_detach(xt_ctx *ctx, Py_ssize_t mark, Py_ssize_t *out_len) {
    if (ctx->out.failed) {
        return NULL; /* a failed buffer keeps nothing more, so there is no fragment to splice */
    }
    *out_len = ctx->out.len - mark; /* never zero: every detached fragment starts with an axis name */
    Py_UCS4 *copy = PyMem_Malloc((size_t)*out_len * sizeof(Py_UCS4));
    if (copy == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    memcpy(copy, ctx->out.data + mark, (size_t)*out_len * sizeof(Py_UCS4));
    ctx->out.len = mark;
    return copy;
}

/* The lowercased type name as a string literal. A safe name needs no quoting or escaping, so it is written straight
   into the output; a folding literal would stage every name in a temporary buffer first. */
static void xt_type_literal(xt_ctx *ctx, const sel_simple *simple) {
    if (xt_safe_name(simple->name, simple->name_len)) {
        xt_char(&ctx->out, '\'');
        xt_slice(&ctx->out, simple->name, simple->name_len, 1);
        xt_char(&ctx->out, '\'');
        return;
    }
    xt_value_literal(ctx, simple->name, simple->name_len, 1, 0, 0);
}

/* Emit the of-type sibling node test for the compound: *[name() = '...'] over its type simple's name. Returns 0
   (with the error set) for a compound with no type selector, whose element type the translation cannot know. */
static int xt_of_type_test(xt_ctx *ctx, const sel_compound *compound) {
    const sel_simple *named = xt_type_simple(compound);
    if (named != NULL) {
        xt_text(&ctx->out, "*[name() = ");
        xt_type_literal(ctx, named);
        xt_char(&ctx->out, ']');
        return 1;
    }
    ctx->error = "the of-type pseudo-classes need a type selector";
    return 0;
}

/* Emit the whole nth-* condition for a pseudo-class: build the sibling-count axis
   (preceding or following, filtered to the compound's type or the 'of S' condition),
   then the An+B algebra over it; ANDs in the 'of S' self test when present. */
static void xt_nth_pseudo(xt_ctx *ctx, const sel_simple *simple, const sel_compound *compound) {
    int last = simple->pseudo == PSEUDO_NTH_LAST_CHILD || simple->pseudo == PSEUDO_NTH_LAST_OF_TYPE;
    int of_type = simple->pseudo == PSEUDO_NTH_OF_TYPE || simple->pseudo == PSEUDO_NTH_LAST_OF_TYPE;
    Py_ssize_t mark = ctx->out.len;
    xt_text(&ctx->out, last ? "following-sibling::" : "preceding-sibling::");
    if (of_type) {
        if (!xt_of_type_test(ctx, compound)) {
            ctx->out.len = mark;
            return;
        }
    } else {
        xt_char(&ctx->out, '*');
    }
    Py_ssize_t step_len = 0;
    Py_UCS4 *step = xt_detach(ctx, mark, &step_len);
    if (step == NULL) {
        return; /* the buffer failed: the output passed the cap, or an allocation failed */
    }
    xt_axis axis = {step, step_len, 0, 0};
    int wrote = 0;
    /* only :nth-child()/:nth-last-child() can carry an 'of S' list, never the of-type pair; S is translated here
       alone, and the axis predicates repeat this text, since translating S per use would double the work with every
       nesting level */
    if (simple->sub != NULL) {
        xt_char(&ctx->out, '(');
        axis.of_at = ctx->out.len;
        xt_condition_alts(ctx, simple->sub, simple->sub_count);
        axis.of_len = ctx->out.len - axis.of_at;
        xt_char(&ctx->out, ')');
        wrote = 1;
    }
    Py_ssize_t nth_mark = ctx->out.len;
    if (wrote) {
        xt_text(&ctx->out, " and ");
    }
    if (xt_nth(ctx, simple->nth_a, simple->nth_b, &axis) == 0) {
        ctx->out.len = nth_mark; /* every position matches: drop the dangling " and " */
    }
    PyMem_Free(step);
}

/* The elements HTML can disable, as a self-test union. */
static void xt_disableable(xt_ctx *ctx) {
    xt_text(&ctx->out, "(self::button or self::input or self::select or self::textarea"
                       " or self::optgroup or self::option or self::fieldset)");
}

/* The condition for HTML "actually disabled": an own disabled attribute on a
   disableable element, an option inside a disabled optgroup, or a form control inside
   a disabled fieldset but not inside that fieldset's first legend. The legend rule
   compares counts: every ancestor first-legend's disabled-fieldset parent is itself a
   disabled fieldset ancestor, so a strict surplus means one fieldset disables us. */
static void xt_disabled_cond(xt_ctx *ctx) {
    xt_text(&ctx->out, "(@disabled and ");
    xt_disableable(ctx);
    xt_text(&ctx->out, ") or (self::option and parent::optgroup[@disabled])"
                       " or ((self::button or self::input or self::select or self::textarea)"
                       " and count(ancestor::fieldset[@disabled])"
                       " > count(ancestor::legend[not(preceding-sibling::legend)]/parent::fieldset[@disabled]))");
}

/* The condition for :read-write: a mutable text input, a writable textarea, or an
   element made editable by its own contenteditable attribute. */
static void xt_read_write_cond(xt_ctx *ctx) {
    static const char *const mutable_types[] = {
        "text", "search",         "url",   "tel",  "email", "password", "number",
        "date", "datetime-local", "month", "week", "time",
    };
    xt_text(&ctx->out, "(self::input and (not(@type) or @type = ''");
    for (size_t index = 0; index < sizeof(mutable_types) / sizeof(mutable_types[0]); index++) {
        xt_text(&ctx->out, " or ");
        xt_folded_attr(ctx, "type");
        xt_text(&ctx->out, " = '");
        xt_text(&ctx->out, mutable_types[index]);
        xt_char(&ctx->out, '\'');
    }
    xt_text(&ctx->out, ") and not(@readonly) and not(");
    xt_disabled_cond(ctx);
    xt_text(&ctx->out, ")) or (self::textarea and not(@readonly) and not(");
    xt_disabled_cond(ctx);
    xt_text(&ctx->out, ")) or (@contenteditable = '' or ");
    xt_folded_attr(ctx, "contenteditable");
    xt_text(&ctx->out, " = 'true')");
}

/* Emit the comma-separated :lang() ranges as a condition on one attribute: its value
   matches a range by BCP 47 basic filtering. */
static void xt_lang_ranges(xt_ctx *ctx, const sel_simple *simple, const char *attr) {
    Py_ssize_t cursor = 0;
    int wrote = 0;
    while (cursor < simple->value_len) {
        Py_ssize_t start = cursor;
        while (cursor < simple->value_len && simple->value[cursor] != ',') {
            cursor++;
        }
        Py_ssize_t end = cursor;
        if (cursor < simple->value_len) {
            cursor++; /* step over the comma */
        }
        while (start < end && is_space(simple->value[start])) {
            start++;
        }
        while (end > start && is_space(simple->value[end - 1])) {
            end--;
        }
        if (end - start >= 2 && (simple->value[start] == '"' || simple->value[start] == '\'') &&
            simple->value[end - 1] == simple->value[start]) {
            start++;
            end--;
        }
        if (end == start) {
            continue; /* an empty range matches nothing, mirroring the matcher */
        }
        if (wrote) {
            xt_text(&ctx->out, " or ");
        }
        wrote = 1;
        xt_char(&ctx->out, '(');
        xt_folded_attr(ctx, attr);
        xt_text(&ctx->out, " = ");
        xt_value_literal(ctx, simple->value + start, end - start, 1, 0, 0);
        xt_text(&ctx->out, " or starts-with(");
        xt_folded_attr(ctx, attr);
        xt_text(&ctx->out, ", ");
        xt_value_literal(ctx, simple->value + start, end - start, 1, 0, 1);
        xt_text(&ctx->out, "))");
    }
    if (!wrote) {
        xt_text(&ctx->out, "false()");
    }
}

/* The condition for :lang(): the nearest element on the ancestor-or-self axis that
   declares a language matches one of the ranges. xml:lang in the XML namespace wins
   (XPath's @xml:lang selects only that one), then lang, which a MathML element does not
   honor (HTML "the lang and xml:lang attributes"). An empty value declares the language
   unknown, which with no declaration at all only a quoted empty range matches. */
static void xt_lang_cond(xt_ctx *ctx, const sel_simple *simple) {
    static const char declares[] =
        "ancestor-or-self::*[@xml:lang or @lang and namespace-uri() != 'http://www.w3.org/1998/Math/MathML'][1]";
    xt_char(&ctx->out, '(');
    if (simple->nth_a) {
        xt_text(&ctx->out, "not(");
        xt_text(&ctx->out, declares);
        xt_text(&ctx->out, ") or ");
    }
    xt_text(&ctx->out, declares);
    xt_text(&ctx->out, simple->nth_a ? "[(@xml:lang and (@xml:lang = '' or " : "[(@xml:lang and (");
    xt_lang_ranges(ctx, simple, "xml:lang");
    xt_text(&ctx->out, simple->nth_a ? ")) or (not(@xml:lang) and (@lang = '' or " : ")) or (not(@xml:lang) and (");
    xt_lang_ranges(ctx, simple, "lang");
    xt_text(&ctx->out, "))])");
}

/* Emit the condition for one pseudo-class simple; the compound provides the type
   selector the of-type family counts by. Returns 0 for a pseudo-class that holds on
   every element (no condition needed). */
static int xt_pseudo_cond(xt_ctx *ctx, const sel_simple *simple, const sel_compound *compound) {
    switch (simple->pseudo) { /* GCOVR_EXCL_BR_LINE: the parser only stores known pseudo ids */
    case PSEUDO_ROOT:
        xt_text(&ctx->out, "not(parent::*)");
        return 1;
    case PSEUDO_EMPTY:
        xt_text(&ctx->out, "not(*) and not(text()[normalize-space(.)])");
        return 1;
    case PSEUDO_FIRST_CHILD:
        xt_text(&ctx->out, "not(preceding-sibling::*)");
        return 1;
    case PSEUDO_LAST_CHILD:
        xt_text(&ctx->out, "not(following-sibling::*)");
        return 1;
    case PSEUDO_ONLY_CHILD:
        xt_text(&ctx->out, "not(preceding-sibling::*) and not(following-sibling::*)");
        return 1;
    case PSEUDO_FIRST_OF_TYPE:
    case PSEUDO_LAST_OF_TYPE:
    case PSEUDO_ONLY_OF_TYPE: {
        if (simple->pseudo != PSEUDO_LAST_OF_TYPE) {
            xt_text(&ctx->out, "not(preceding-sibling::");
            if (!xt_of_type_test(ctx, compound)) {
                return 1;
            }
            xt_char(&ctx->out, ')');
        }
        if (simple->pseudo == PSEUDO_ONLY_OF_TYPE) {
            xt_text(&ctx->out, " and ");
        }
        if (simple->pseudo != PSEUDO_FIRST_OF_TYPE) {
            xt_text(&ctx->out, "not(following-sibling::");
            if (!xt_of_type_test(ctx, compound)) {
                return 1;
            }
            xt_char(&ctx->out, ')');
        }
        return 1;
    }
    case PSEUDO_NTH_CHILD:
    case PSEUDO_NTH_LAST_CHILD:
    case PSEUDO_NTH_OF_TYPE:
    case PSEUDO_NTH_LAST_OF_TYPE: {
        /* a series every position satisfies (such as :nth-child(n)) emits nothing */
        Py_ssize_t mark = ctx->out.len;
        xt_nth_pseudo(ctx, simple, compound);
        return ctx->out.len != mark;
    }
    case PSEUDO_SCOPE:
        /* only the leftmost lone :scope compound is expressible (handled by the path
           emitter); anywhere else there is no XPath 1.0 way to name the context node */
        ctx->error = ":scope is only supported as the leftmost compound of a selector";
        return 1;
    case PSEUDO_CHECKED:
        xt_text(&ctx->out, "((self::input and @checked and (");
        xt_folded_attr(ctx, "type");
        xt_text(&ctx->out, " = 'checkbox' or ");
        xt_folded_attr(ctx, "type");
        xt_text(&ctx->out, " = 'radio')) or (self::option and @selected))");
        return 1;
    case PSEUDO_DISABLED:
        xt_char(&ctx->out, '(');
        xt_disabled_cond(ctx);
        xt_char(&ctx->out, ')');
        return 1;
    case PSEUDO_ENABLED:
        xt_char(&ctx->out, '(');
        xt_disableable(ctx);
        xt_text(&ctx->out, " and not(");
        xt_disabled_cond(ctx);
        xt_text(&ctx->out, "))");
        return 1;
    case PSEUDO_REQUIRED:
        xt_text(&ctx->out, "((self::input or self::select or self::textarea) and @required)");
        return 1;
    case PSEUDO_OPTIONAL:
        xt_text(&ctx->out, "((self::input or self::select or self::textarea) and not(@required))");
        return 1;
    case PSEUDO_READ_ONLY:
        xt_text(&ctx->out, "not(");
        xt_read_write_cond(ctx);
        xt_char(&ctx->out, ')');
        return 1;
    case PSEUDO_READ_WRITE:
        xt_char(&ctx->out, '(');
        xt_read_write_cond(ctx);
        xt_char(&ctx->out, ')');
        return 1;
    case PSEUDO_DEFAULT:
        /* the form's first submit control needs a node-identity test XPath 1.0 lacks */
        ctx->error = ":default cannot be expressed in XPath 1.0";
        return 1;
    case PSEUDO_LANG:
        xt_lang_cond(ctx, simple);
        return 1;
    case PSEUDO_DIR:
        if (simple->nth_a == 0) {
            xt_text(&ctx->out, "false()"); /* a direction that is neither ltr nor rtl */
            return 1;
        }
        /* dir=auto resolves from the first strong character of the content, which
           XPath 1.0 string functions cannot inspect */
        ctx->error = ":dir() cannot be expressed in XPath 1.0";
        return 1;
    case PSEUDO_ANY_LINK:
        xt_text(&ctx->out, "((self::a or self::area) and @href)");
        return 1;
    case PSEUDO_NEVER:
        xt_text(&ctx->out, "false()");
        return 1;
    case PSEUDO_IS:
    case PSEUDO_WHERE:
        if (simple->sub == NULL) {
            xt_text(&ctx->out, "false()"); /* a forgiving list whose arms all dropped */
            return 1;
        }
        xt_char(&ctx->out, '(');
        xt_condition_alts(ctx, simple->sub, simple->sub_count);
        xt_char(&ctx->out, ')');
        return 1;
    case PSEUDO_NOT:
        xt_text(&ctx->out, "not(");
        xt_condition_alts(ctx, simple->sub, simple->sub_count);
        xt_char(&ctx->out, ')');
        return 1;
    default: { /* PSEUDO_HAS; its non-forgiving list always parses at least one arm */
        xt_char(&ctx->out, '(');
        for (int index = 0; index < simple->sub_count; index++) {
            if (index > 0) {
                xt_text(&ctx->out, " or ");
            }
            xt_has_path(ctx, &simple->sub[index]);
        }
        xt_char(&ctx->out, ')');
        return 1;
    }
    }
}

/* Emit the condition for one simple selector. Returns 0 when the simple holds on every element (the universal
   selector). A type compares the element's qualified name: a name test would resolve a default namespace the
   selector never sees, and the CSS matcher compares the qualified name too. */
static int xt_simple_cond(xt_ctx *ctx, const sel_simple *simple, const sel_compound *compound) {
    switch (simple->kind) {
    case '*':
        return 0;
    case 'e':
        xt_text(&ctx->out, "name() = ");
        xt_type_literal(ctx, simple);
        return 1;
    case '#':
        xt_text(&ctx->out, "@id = ");
        xt_value_literal(ctx, simple->name, simple->name_len, 0, 0, 0);
        return 1;
    case '.':
        if (xt_has_space(simple->name, simple->name_len)) {
            xt_text(&ctx->out, "false()"); /* a class token can never contain whitespace */
            return 1;
        }
        xt_text(&ctx->out, "@class and contains(concat(' ', normalize-space(@class), ' '), ");
        xt_value_literal(ctx, simple->name, simple->name_len, 0, 1, 0);
        xt_char(&ctx->out, ')');
        return 1;
    case ':':
        return xt_pseudo_cond(ctx, simple, compound);
    default: { /* '[' attribute */
        int fold = simple->ci || simple->ci_default;
        switch (simple->op) {
        case OP_EXISTS:
            xt_attr_ref(ctx, simple);
            return 1;
        case OP_EQ:
            xt_empty_folded_guard(ctx, simple, fold);
            xt_attr_value_ref(ctx, simple, fold);
            xt_text(&ctx->out, " = ");
            xt_value_literal(ctx, simple->value, simple->value_len, fold, 0, 0);
            return 1;
        case OP_INCLUDE:
            if (simple->value_len == 0 || xt_has_space(simple->value, simple->value_len)) {
                xt_text(&ctx->out, "false()"); /* a token list never yields such a token */
                return 1;
            }
            xt_attr_ref(ctx, simple);
            xt_text(&ctx->out, " and contains(concat(' ', normalize-space(");
            xt_attr_value_ref(ctx, simple, fold);
            xt_text(&ctx->out, "), ' '), ");
            xt_value_literal(ctx, simple->value, simple->value_len, fold, 1, 0);
            xt_char(&ctx->out, ')');
            return 1;
        case OP_DASH:
            xt_empty_folded_guard(ctx, simple, fold);
            xt_char(&ctx->out, '(');
            xt_attr_value_ref(ctx, simple, fold);
            xt_text(&ctx->out, " = ");
            xt_value_literal(ctx, simple->value, simple->value_len, fold, 0, 0);
            xt_text(&ctx->out, " or starts-with(");
            xt_attr_value_ref(ctx, simple, fold);
            xt_text(&ctx->out, ", ");
            xt_value_literal(ctx, simple->value, simple->value_len, fold, 0, 1);
            xt_text(&ctx->out, "))");
            return 1;
        case OP_PREFIX:
        case OP_SUFFIX:
        default: /* OP_SUBSTR */
            if (simple->value_len == 0) {
                xt_text(&ctx->out, "false()"); /* the spec: an empty pattern matches nothing */
                return 1;
            }
            if (simple->op == OP_PREFIX) {
                xt_text(&ctx->out, "starts-with(");
                xt_attr_value_ref(ctx, simple, fold);
                xt_text(&ctx->out, ", ");
                xt_value_literal(ctx, simple->value, simple->value_len, fold, 0, 0);
                xt_char(&ctx->out, ')');
            } else if (simple->op == OP_SUBSTR) {
                xt_text(&ctx->out, "contains(");
                xt_attr_value_ref(ctx, simple, fold);
                xt_text(&ctx->out, ", ");
                xt_value_literal(ctx, simple->value, simple->value_len, fold, 0, 0);
                xt_char(&ctx->out, ')');
            } else {
                xt_text(&ctx->out, "substring(");
                xt_attr_value_ref(ctx, simple, fold);
                xt_text(&ctx->out, ", string-length(");
                xt_attr_value_ref(ctx, simple, fold);
                xt_text(&ctx->out, ") - ");
                xt_int(&ctx->out, (long)simple->value_len - 1);
                xt_text(&ctx->out, ") = ");
                xt_value_literal(ctx, simple->value, simple->value_len, fold, 0, 0);
            }
            return 1;
        }
    }
    }
}

/* Emit the compound's conditions joined by " and ". Returns the number of conditions written. */
static int xt_compound_conds(xt_ctx *ctx, const sel_compound *compound) {
    int wrote = 0;
    /* past the output limit nothing is kept, and each of-type pseudo-class would re-scan the type name */
    for (int index = 0; index < compound->count && !ctx->out.failed; index++) {
        TH_WORK_STEP();
        Py_ssize_t mark = ctx->out.len;
        if (wrote) {
            xt_text(&ctx->out, " and ");
        }
        if (!xt_simple_cond(ctx, &compound->simples[index], compound)) {
            ctx->out.len = mark; /* the simple needs no condition: drop the joiner */
        } else {
            wrote++;
        }
    }
    return wrote;
}

/* Emit the existence condition for the chain to the left of compounds[index]: the
   reverse axis named by the combinator, its target's node test, and (bracketed) the
   target's own conditions plus the chain further left. */
static void xt_left_chain(xt_ctx *ctx, const sel_complex *complex, int index) {
    int open = index - 1;
    for (;;) {
        char combinator = complex->compounds[index].combinator;
        const sel_compound *target = &complex->compounds[index - 1];
        switch (combinator) {
        case '>':
            xt_text(&ctx->out, "parent::");
            break;
        case '+':
            /* the nearest preceding element sibling: the reverse axis' position 1; its
               node test moves into the predicate as a self test */
            xt_text(&ctx->out, "preceding-sibling::*[1]");
            break;
        case '~':
            xt_text(&ctx->out, "preceding-sibling::");
            break;
        default: /* descendant */
            xt_text(&ctx->out, "ancestor::");
            break;
        }
        if (combinator != '+') {
            xt_char(&ctx->out, '*');
        }
        Py_ssize_t mark = ctx->out.len;
        xt_char(&ctx->out, '[');
        int wrote = xt_compound_conds(ctx, target);
        if (index > 1) {
            if (wrote) {
                xt_text(&ctx->out, " and ");
            }
            index--;
            continue;
        }
        if (wrote) {
            xt_char(&ctx->out, ']');
        } else {
            ctx->out.len = mark; /* a bare axis step needs no empty predicate */
        }
        break;
    }
    while (open-- > 0) {
        xt_char(&ctx->out, ']');
    }
}

/* Emit the condition that the context element is the subject of the complex selector:
   its own compound's conditions plus the left-chain existence test. */
static void xt_condition_complex(xt_ctx *ctx, const sel_complex *complex) {
    int subject = complex->count - 1;
    int wrote = xt_compound_conds(ctx, &complex->compounds[subject]);
    if (subject > 0) {
        if (wrote) {
            xt_text(&ctx->out, " and ");
        }
        xt_left_chain(ctx, complex, subject);
        wrote = 1;
    }
    if (!wrote) {
        xt_text(&ctx->out, "self::*"); /* the universal subject holds on every element */
    }
}

/* Emit '(arm) or (arm) ...' for a nested selector list (:is()/:not()/nth 'of S'). */
static void xt_condition_alts(xt_ctx *ctx, const sel_complex *alts, int count) {
    for (int index = 0; index < count; index++) {
        if (index > 0) {
            xt_text(&ctx->out, " or ");
        }
        xt_char(&ctx->out, '(');
        xt_condition_complex(ctx, &alts[index]);
        xt_char(&ctx->out, ')');
    }
}

/* Emit one location step: the node test plus the compound's bracketed conditions. */
/* A step that is a lone safe type name, the common selector, is written as one reserve: its name is ASCII, so the fold
   is a range check, and the step matches what the general path below writes. Returns 0 when the step is not one. */
static int xt_lone_type_step(xt_ctx *ctx, const sel_compound *compound) {
    if (compound->count != 1 || compound->simples[0].kind != 'e') {
        return 0;
    }
    const sel_simple *simple = &compound->simples[0];
    if (!xt_safe_name(simple->name, simple->name_len)) {
        return 0;
    }
    static const char head[] = "*[name() = '";
    const Py_ssize_t head_len = (Py_ssize_t)sizeof(head) - 1;
    xt_reserve(&ctx->out, head_len + simple->name_len + 2);
    if (ctx->out.failed) {
        return 1;
    }
    Py_UCS4 *out = ctx->out.data + ctx->out.len;
    for (Py_ssize_t index = 0; index < head_len; index++) {
        out[index] = (Py_UCS4)(unsigned char)head[index];
    }
    out += head_len;
    for (Py_ssize_t index = 0; index < simple->name_len; index++) {
        Py_UCS4 ch = simple->name[index];
        out[index] = ch >= 'A' && ch <= 'Z' ? ch + ('a' - 'A') : ch;
    }
    out += simple->name_len;
    out[0] = '\'';
    out[1] = ']';
    ctx->out.len += head_len + simple->name_len + 2;
    return 1;
}

static void xt_step(xt_ctx *ctx, const sel_compound *compound) {
    if (xt_lone_type_step(ctx, compound)) {
        return;
    }
    xt_char(&ctx->out, '*');
    Py_ssize_t mark = ctx->out.len;
    xt_char(&ctx->out, '[');
    if (xt_compound_conds(ctx, compound) == 0) {
        ctx->out.len = mark;
    } else {
        xt_char(&ctx->out, ']');
    }
}

/* Emit a :has() relative selector as a predicate path from the anchor: each compound
   becomes a step whose axis is named by its (leading or interior) combinator. */
static void xt_has_path(xt_ctx *ctx, const sel_complex *rel) {
    for (int index = 0; index < rel->count; index++) {
        if (index > 0) {
            xt_char(&ctx->out, '/');
        }
        switch (rel->compounds[index].combinator) {
        case '>':
            break; /* the default child axis */
        case '+':
            xt_text(&ctx->out, "following-sibling::*[1]/self::");
            break;
        case '~':
            xt_text(&ctx->out, "following-sibling::");
            break;
        default: /* descendant */
            xt_text(&ctx->out, "descendant::");
            break;
        }
        xt_step(ctx, &rel->compounds[index]);
    }
}

/* Whether the compound is a lone :scope, the one placement XPath can express. */
static int xt_is_lone_scope(const sel_compound *compound) {
    return compound->count == 1 && compound->simples[0].kind == ':' && compound->simples[0].pseudo == PSEUDO_SCOPE;
}

/* Emit the absolute path for one top-level complex selector after the prefix. */
static void xt_path_complex(xt_ctx *ctx, const sel_complex *complex) {
    for (int index = 0; index < complex->count; index++) {
        const sel_compound *compound = &complex->compounds[index];
        if (index == 0) {
            if (xt_is_lone_scope(compound)) {
                /* position 1 on the prefix's descendant-or-self axis is the context
                   node itself, the same trick cssselect uses for :scope */
                xt_text(&ctx->out, "*[1]");
                continue;
            }
        } else {
            switch (compound->combinator) {
            case '>':
                xt_char(&ctx->out, '/');
                break;
            case '+':
                xt_text(&ctx->out, "/following-sibling::*[1]/self::");
                break;
            case '~':
                xt_text(&ctx->out, "/following-sibling::");
                break;
            default: /* descendant */
                xt_text(&ctx->out, "/descendant::");
                break;
            }
        }
        xt_step(ctx, compound);
    }
}

/* _css_to_xpath(selector, prefix, /): translate a CSS selector list to XPath 1.0.
   Raises SelectorSyntaxError on a selector the CSS grammar rejects and NotImplementedError
   on a valid selector XPath 1.0 cannot express or whose expression would pass XT_MAX_OUTPUT;
   the facade maps the latter to ExpressionError. */
PyObject *turbohtml_css_to_xpath(PyObject *module, PyObject *args) {
    PyObject *selector = NULL;
    PyObject *prefix = NULL;
    if (!PyArg_ParseTuple(args, "UU:_css_to_xpath", &selector, &prefix)) {
        return NULL;
    }
    Py_UCS4 *source = PyUnicode_AsUCS4Copy(selector);
    if (source == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    sel_parser parser = {source, 0, PyUnicode_GET_LENGTH(selector), NULL, 0, 0, 0, "unexpected token", 0, 0, 0, 0};
    sel_complex *alts = NULL;
    int count = 0;
    if (sel_parse_alts(&parser, &alts, &count, 0, 0, 0) < 0) {
        sel_raise(((module_state *)PyModule_GetState(module))->selector_error, selector, &parser);
        PyMem_Free(source);
        return NULL;
    }
    /* Flat chains translate iteratively; nested selector lists still use the C stack. */
    if (sel_stack_check(parser.max_depth) < 0) {
        sel_free_alts(alts, count);
        PyMem_Free(source);
        return NULL;
    }
    Py_UCS4 *prefix_ucs4 = PyUnicode_AsUCS4Copy(prefix);
    if (prefix_ucs4 == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        sel_free_alts(alts, count); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(source);         /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    xt_ctx ctx = {{NULL, 0, 0, XT_MAX_OUTPUT, 0, 0}, NULL};
    for (int index = 0; index < count && ctx.error == NULL; index++) {
        if (index > 0) {
            xt_text(&ctx.out, " | ");
        }
        xt_slice(&ctx.out, prefix_ucs4, PyUnicode_GET_LENGTH(prefix), 0);
        xt_path_complex(&ctx, &alts[index]);
    }
    sel_free_alts(alts, count);
    PyMem_Free(source);
    PyMem_Free(prefix_ucs4);
    PyObject *result = NULL;
    if (ctx.error != NULL) {
        PyErr_SetString(PyExc_NotImplementedError, ctx.error);
    } else if (ctx.out.overlong) {
        PyErr_Format(PyExc_NotImplementedError,
                     "the selector needs more than %zd characters of XPath 1.0; split the selector list, or nest "
                     "fewer :nth-child(... of S) clauses",
                     XT_MAX_OUTPUT);
    } else if (!ctx.out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        result = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, ctx.out.data, ctx.out.len);
    } else {              /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyMem_Free(ctx.out.data);
    return result;
}

/* The XPath 1.0 string literal for a str: a string-valued parameter is passed as an XPath expression, so quoting it
   keeps quotes in the text from ending the literal and running the rest as a query. */
PyObject *turbohtml_xpath_literal(PyObject *Py_UNUSED(module), PyObject *value) {
    if (!PyUnicode_Check(value)) {
        PyErr_SetString(PyExc_TypeError, "value must be a str");
        return NULL;
    }
    Py_UCS4 *text = PyUnicode_AsUCS4Copy(value);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    xt_ctx ctx = {{NULL, 0, 0, 0, 0, 0}, NULL};
    xt_literal(&ctx, text, PyUnicode_GET_LENGTH(value));
    PyMem_Free(text);
    PyObject *result = NULL;
    if (!ctx.out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        result = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, ctx.out.data, ctx.out.len);
    } else {              /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyMem_Free(ctx.out.data);
    return result;
}

/* Specificity (CSS Selectors Level 4 §17): a counts #id, b counts .class, [attr], and pseudo-classes, c counts type
   and pseudo-element selectors; the universal * adds nothing. :is()/:not()/:has() take the specificity of their most
   specific argument, and :where() always contributes zero. Accumulated into the three out-parameters. */
static void spec_of_simple(const sel_simple *simple, int *spec_a, int *spec_b, int *spec_c) {
    if (simple->kind == '#') {
        (*spec_a)++;
        return;
    }
    if (simple->kind == 'e') {
        (*spec_c)++;
        return;
    }
    if (simple->kind == '.' || simple->kind == '[') {
        (*spec_b)++;
        return;
    }
    if (simple->kind == '*') {
        return; /* the universal selector adds nothing */
    }
    if (simple->pseudo == PSEUDO_WHERE) {
        return;
    }
    if (simple->pseudo != PSEUDO_IS && simple->pseudo != PSEUDO_NOT && simple->pseudo != PSEUDO_HAS) {
        (*spec_b)++;
        if (simple->pseudo != PSEUDO_NTH_CHILD && simple->pseudo != PSEUDO_NTH_LAST_CHILD) {
            return;
        }
    }
    int best_a = 0;
    int best_b = 0;
    int best_c = 0;
    for (int index = 0; index < simple->sub_count; index++) {
        int sub_a = 0;
        int sub_b = 0;
        int sub_c = 0;
        sel_specificity(&simple->sub[index], &sub_a, &sub_b, &sub_c);
        /* pack each non-negative count into a 20-bit field so the lexicographic max is one comparison, not a chain of
           them; a selector never carries a million of any one component, so no field overflows */
        unsigned long long sub_key = (unsigned long long)sub_a << 40 | (unsigned long long)sub_b << 20 | sub_c;
        unsigned long long best_key = (unsigned long long)best_a << 40 | (unsigned long long)best_b << 20 | best_c;
        if (sub_key > best_key) {
            best_a = sub_a;
            best_b = sub_b;
            best_c = sub_c;
        }
    }
    *spec_a += best_a;
    *spec_b += best_b;
    *spec_c += best_c;
}

void sel_specificity(const sel_complex *complex, int *spec_a, int *spec_b, int *spec_c) {
    for (int compound = 0; compound < complex->count; compound++) {
        const sel_compound *piece = &complex->compounds[compound];
        for (int simple = 0; simple < piece->count; simple++) {
            spec_of_simple(&piece->simples[simple], spec_a, spec_b, spec_c);
        }
    }
}

/* _css_specificity(selector) -> list[tuple[int, int, int]]: one (a, b, c) triple per comma-separated selector, the
   shape cssselect's Selector.specificity() returns. Parses the selector tree-lessly, the way _css_to_xpath does. */
PyObject *turbohtml_css_specificity(PyObject *module, PyObject *args) {
    PyObject *selector = NULL;
    if (!PyArg_ParseTuple(args, "U:_css_specificity", &selector)) {
        return NULL;
    }
    Py_UCS4 *source = PyUnicode_AsUCS4Copy(selector);
    if (source == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    sel_parser parser = {source, 0, PyUnicode_GET_LENGTH(selector), NULL, 0, 0, 0, "unexpected token", 0, 0, 0, 0};
    sel_complex *alts = NULL;
    int count = 0;
    if (sel_parse_alts(&parser, &alts, &count, 0, 0, 0) < 0) {
        sel_raise(((module_state *)PyModule_GetState(module))->selector_error, selector, &parser);
        PyMem_Free(source);
        return NULL;
    }
    PyObject *result = PyList_New(count);
    if (result == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        sel_free_alts(alts, count); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(source);         /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (int index = 0; index < count; index++) {
        int spec_a = 0;
        int spec_b = 0;
        int spec_c = 0;
        sel_specificity(&alts[index], &spec_a, &spec_b, &spec_c);
        PyObject *triple = Py_BuildValue("(iii)", spec_a, spec_b, spec_c);
        if (triple == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(result);          /* GCOVR_EXCL_LINE: allocation-failure path */
            sel_free_alts(alts, count); /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(source);         /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;                /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyList_SET_ITEM(result, index, triple);
    }
    sel_free_alts(alts, count);
    PyMem_Free(source);
    return result;
}
