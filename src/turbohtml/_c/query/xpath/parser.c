/* Parses the token stream into the immutable arena AST a compiled program holds, then
   collapses the `//X` abbreviation into a single descendant step where it is safe. */

#include "core/common.h"
#include "query/xpath/internal.h"
#include "query/xpath/xpath.h"

#include <string.h>

typedef struct {
    lexer lx;
    xp_program *prog;
    int failed;
    int out_of_memory;
    int depth_limit;
    int depth;      /* current parse recursion depth, capped at XP_MAX_DEPTH */
    int predicates; /* whether the expression has a predicate, the only place the XR_* marks and revisits matter */
    const char *msg;
    Py_ssize_t err_pos;     /* offset of the offending token when failed */
    const Py_UCS4 *err_tok; /* the offending token text (into the source) */
    Py_ssize_t err_tok_len;
} parser;

static void fail(parser *ps, const char *msg) {
    if (strcmp(msg, "out of memory") == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        ps->out_of_memory = 1;               /* GCOVR_EXCL_LINE */
    } /* GCOVR_EXCL_LINE */
    if (!ps->failed) {
        ps->failed = 1;
        ps->msg = msg;
        ps->err_pos = ps->lx.tokpos;
        ps->err_tok = ps->lx.src + ps->lx.tokpos;
        ps->err_tok_len = ps->lx.pos - ps->lx.tokpos;
    }
}

static int32_t new_node(parser *ps, enum xn_kind kind) {
    int32_t node = xn_new(ps->prog, kind);
    if (node < 0) {                /* GCOVR_EXCL_BR_LINE: allocation-failure path */
        fail(ps, "out of memory"); /* GCOVR_EXCL_LINE */
    } /* GCOVR_EXCL_LINE: brace of the allocation-failure branch */
    return node;
}

static int32_t parse_expr(parser *ps);
static int32_t parse_union(parser *ps);

static int accept(parser *ps, tok_kind kind) {
    /* a lexer error always leaves kind == TK_EOF, and accept is never called with
       TK_EOF, so kind == the (non-EOF) target already implies no pending error */
    if (ps->lx.kind == kind) {
        lex_next(&ps->lx);
        if (ps->lx.error) {
            fail(ps, "invalid character in expression");
        }
        return 1;
    }
    return 0;
}

static void expect(parser *ps, tok_kind kind, const char *msg) {
    if (!accept(ps, kind)) {
        fail(ps, msg);
    }
}

/* Copy the lexer's current NAME/LITERAL text into the node's owned string. */
static int copy_text(xp_program *prog, int32_t idx, const Py_UCS4 *src, Py_ssize_t len) {
    Py_UCS4 *buf = PyMem_Malloc((size_t)len * sizeof(Py_UCS4));
    if (buf == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE */
    }
    memcpy(buf, src, (size_t)len * sizeof(Py_UCS4));
    prog->nodes[idx].str = buf;
    prog->nodes[idx].str_len = len;
    return 0;
}

/* A NodeTest after an axis has been chosen; fills test/str on the step node. */
static void parse_node_test(parser *ps, int32_t step) {
    lexer *lx = &ps->lx;
    if (lx->kind == TK_STAR) {
        ps->prog->nodes[step].test = NT_STAR;
        lex_next(lx);
        return;
    }
    if (lx->kind == TK_NS_STAR) {
        ps->prog->nodes[step].test = NT_NS_STAR;
        ps->prog->nodes[step].prefix_len = lx->tprefix;
        if (copy_text(ps->prog, step, lx->tstart, lx->tlen) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            fail(ps, "out of memory");                             /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
        lex_next(lx);
        return;
    }
    if (lx->kind != TK_NAME) {
        fail(ps, "expected a node test");
        return;
    }
    /* node()/text()/comment()/processing-instruction() when followed by '(' */
    int is_node = xp_name_eq(lx, "node");
    int is_text = xp_name_eq(lx, "text");
    int is_comment = xp_name_eq(lx, "comment");
    int is_pi = xp_name_eq(lx, "processing-instruction");
    Py_ssize_t save = lx->pos;
    while (save < lx->len && xp_is_space(lx->src[save])) {
        save++;
    }
    int kind_test = (is_node || is_text || is_comment || is_pi) && save < lx->len && lx->src[save] == '(';
    if (kind_test) {
        ps->prog->nodes[step].test = (uint8_t)(is_node ? NT_NODE : is_text ? NT_TEXT : is_comment ? NT_COMMENT : NT_PI);
        lex_next(lx); /* the name */
        expect(ps, TK_LPAREN, "expected '('");
        if (is_pi && lx->kind == TK_LITERAL) {
            if (copy_text(ps->prog, step, lx->tstart, lx->tlen) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
                fail(ps, "out of memory");                             /* GCOVR_EXCL_LINE */
            } /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
            lex_next(lx);
        }
        expect(ps, TK_RPAREN, "expected ')'");
        return;
    }
    ps->prog->nodes[step].test = NT_NAME;
    ps->prog->nodes[step].prefix_len = lx->tprefix;            /* the resolved URI binds at eval time */
    if (copy_text(ps->prog, step, lx->tstart, lx->tlen) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
        fail(ps, "out of memory");                             /* GCOVR_EXCL_LINE */
    } /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
    lex_next(lx);
}

/* Parse the predicate list onto a step (or filter), returning the head index. */
static int32_t parse_predicates(parser *ps) {
    int32_t head = -1;
    int32_t tail = -1;
    while (ps->lx.kind == TK_LBRACK) {
        lex_next(&ps->lx);
        int32_t pred = new_node(ps, XN_PRED);
        if (pred < 0) {                /* GCOVR_EXCL_BR_LINE: alloc */
            fail(ps, "out of memory"); /* GCOVR_EXCL_LINE */
            return head;               /* GCOVR_EXCL_LINE */
        }
        ps->predicates = 1;
        int32_t expr = parse_expr(ps);
        ps->prog->nodes[pred].first = expr;
        expect(ps, TK_RBRACK, "expected ']'");
        if (head < 0) {
            head = pred;
        } else {
            ps->prog->nodes[tail].next = pred;
        }
        tail = pred;
    }
    return head;
}

static int axis_from_name(const lexer *lx, enum xp_axis *out) {
    static const struct {
        const char *name;
        enum xp_axis axis;
    } table[] = {
        {"child", AX_CHILD},
        {"descendant", AX_DESCENDANT},
        {"descendant-or-self", AX_DESCENDANT_OR_SELF},
        {"attribute", AX_ATTRIBUTE},
        {"self", AX_SELF},
        {"parent", AX_PARENT},
        {"ancestor", AX_ANCESTOR},
        {"ancestor-or-self", AX_ANCESTOR_OR_SELF},
        {"following-sibling", AX_FOLLOWING_SIBLING},
        {"preceding-sibling", AX_PRECEDING_SIBLING},
        {"following", AX_FOLLOWING},
        {"preceding", AX_PRECEDING},
        {"namespace", AX_NAMESPACE},
    };
    for (size_t index = 0; index < sizeof(table) / sizeof(table[0]); index++) {
        if (xp_name_eq(lx, table[index].name)) {
            *out = table[index].axis;
            return 1;
        }
    }
    return 0;
}

/* One Step: handles ., .., @abbrev, axis::, and a bare NodeTest, plus predicates. */
static int32_t parse_step(parser *ps) {
    lexer *lx = &ps->lx;
    if (lx->kind == TK_DOT) {
        lex_next(lx);
        int32_t step = new_node(ps, XN_STEP);
        if (step < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1;  /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[step].axis = AX_SELF;
        ps->prog->nodes[step].test = NT_NODE;
        return step;
    }
    if (lx->kind == TK_DOTDOT) {
        lex_next(lx);
        int32_t step = new_node(ps, XN_STEP);
        if (step < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1;  /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[step].axis = AX_PARENT;
        ps->prog->nodes[step].test = NT_NODE;
        return step;
    }
    int32_t step = new_node(ps, XN_STEP);
    if (step < 0) {                /* GCOVR_EXCL_BR_LINE: alloc */
        fail(ps, "out of memory"); /* GCOVR_EXCL_LINE */
        return -1;                 /* GCOVR_EXCL_LINE */
    }
    enum xp_axis axis = AX_CHILD;
    if (lx->kind == TK_AT) {
        lex_next(lx);
        axis = AX_ATTRIBUTE;
    } else if (lx->kind == TK_NAME) {
        /* an AxisName immediately followed by '::' */
        Py_ssize_t save = lx->pos;
        while (save + 1 < lx->len && xp_is_space(lx->src[save])) {
            save++;
        }
        enum xp_axis named;
        if (save + 1 < lx->len && lx->src[save] == ':' && lx->src[save + 1] == ':' && axis_from_name(lx, &named)) {
            axis = named;
            lex_next(lx); /* the axis name */
            expect(ps, TK_COLONCOLON, "expected '::'");
        }
    }
    ps->prog->nodes[step].axis = (uint8_t)axis;
    parse_node_test(ps, step);
    /* Resolve the predicate list before the store: parse_predicates calls xn_new,
       which may reallocate the arena, so computing &nodes[step].first up front would
       leave the assignment writing through a freed pointer. */
    int32_t predicates = parse_predicates(ps);
    ps->prog->nodes[step].first = predicates;
    return step;
}

static int starts_step(tok_kind kind) {
    return kind == TK_NAME || kind == TK_STAR || kind == TK_NS_STAR || kind == TK_AT || kind == TK_DOT ||
           kind == TK_DOTDOT;
}

/* A RelativeLocationPath chained onto an existing head step list (after / or //).
   Appends to *tail; inserts a synthetic descendant-or-self::node() for //. */
static void parse_relative_tail(parser *ps, int32_t *head, int32_t *tail, int dslash) {
    if (dslash) {
        int32_t ds = new_node(ps, XN_STEP);
        if (ds < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return;   /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[ds].axis = AX_DESCENDANT_OR_SELF;
        ps->prog->nodes[ds].test = NT_NODE;
        if (*head < 0) {
            *head = ds;
        } else {
            ps->prog->nodes[*tail].next = ds;
        }
        *tail = ds;
    }
    int32_t step = parse_step(ps);
    if (step < 0) { /* GCOVR_EXCL_BR_LINE: parse_step only returns negative on arena allocation failure */
        return;     /* GCOVR_EXCL_LINE */
    }
    if (*head < 0) {
        *head = step;
    } else {
        ps->prog->nodes[*tail].next = step;
    }
    *tail = step;
}

/* LocationPath / PathExpr without a leading FilterExpr. */
static int32_t parse_location_path(parser *ps) {
    int32_t path = new_node(ps, XN_PATH);
    if (path < 0) {                /* GCOVR_EXCL_BR_LINE: alloc */
        fail(ps, "out of memory"); /* GCOVR_EXCL_LINE */
        return -1;                 /* GCOVR_EXCL_LINE */
    }
    int32_t head = -1;
    int32_t tail = -1;
    if (ps->lx.kind == TK_SLASH) {
        ps->prog->nodes[path].absolute = 1;
        lex_next(&ps->lx);
        if (starts_step(ps->lx.kind)) {
            parse_relative_tail(ps, &head, &tail, 0);
        }
    } else if (ps->lx.kind == TK_DSLASH) {
        ps->prog->nodes[path].absolute = 1;
        lex_next(&ps->lx);
        parse_relative_tail(ps, &head, &tail, 1);
    } else {
        parse_relative_tail(ps, &head, &tail, 0);
    }
    while ((ps->lx.kind == TK_SLASH || ps->lx.kind == TK_DSLASH)) {
        int dslash = ps->lx.kind == TK_DSLASH;
        lex_next(&ps->lx);
        parse_relative_tail(ps, &head, &tail, dslash);
    }
    ps->prog->nodes[path].first = head;
    ps->prog->nodes[path].second = -1;
    return path;
}

/* PrimaryExpr: literal, number, ( expr ), function call. */
static int32_t parse_primary(parser *ps) {
    lexer *lx = &ps->lx;
    if (lx->kind == TK_LPAREN) {
        lex_next(lx);
        int32_t inner = parse_expr(ps);
        expect(ps, TK_RPAREN, "expected ')'");
        return inner;
    }
    if (lx->kind == TK_LITERAL) {
        int32_t lit = new_node(ps, XN_LIT);
        if (lit < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1; /* GCOVR_EXCL_LINE */
        }
        if (copy_text(ps->prog, lit, lx->tstart, lx->tlen) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            fail(ps, "out of memory");                            /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
        lex_next(lx);
        return lit;
    }
    if (lx->kind == TK_NUM) {
        int32_t num = new_node(ps, XN_NUM);
        if (num < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1; /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[num].num = lx->num;
        lex_next(lx);
        return num;
    }
    if (lx->kind == TK_DOLLAR) {
        lex_next(lx); /* the variable name */
        if (lx->kind != TK_NAME) {
            fail(ps, "expected a name after '$'");
            return -1;
        }
        int32_t var = new_node(ps, XN_VAR);
        if (var < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1; /* GCOVR_EXCL_LINE */
        }
        if (copy_text(ps->prog, var, lx->tstart, lx->tlen) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
            fail(ps, "out of memory");                            /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
        lex_next(lx);
        return var;
    }
    /* The only remaining primary is a FunctionCall: starts_filter() guarantees a
       NAME here once '(', a literal, and a number have been ruled out above. */
    int32_t fn = new_node(ps, XN_FUNC);
    if (fn < 0) {                  /* GCOVR_EXCL_BR_LINE: alloc */
        fail(ps, "out of memory"); /* GCOVR_EXCL_LINE */
        return -1;                 /* GCOVR_EXCL_LINE */
    }
    if (copy_text(ps->prog, fn, lx->tstart, lx->tlen) < 0) { /* GCOVR_EXCL_BR_LINE: alloc */
        fail(ps, "out of memory");                           /* GCOVR_EXCL_LINE */
    } /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
    lex_next(lx);
    expect(ps, TK_LPAREN, "expected '(' after function name");
    int32_t arg_head = -1;
    int32_t arg_tail = -1;
    if (lx->kind != TK_RPAREN) {
        for (;;) {
            int32_t arg = parse_expr(ps);
            if (arg < 0) {
                /* A failed argument (a '$' with no name, the depth cap) has no node and has recorded its error. Kept
                   as the tail, its -1 would chain the next argument through nodes[-1], in front of the arena. */
                break;
            }
            if (arg_head < 0) {
                arg_head = arg;
            } else {
                ps->prog->nodes[arg_tail].next = arg;
            }
            arg_tail = arg;
            if (!accept(ps, TK_COMMA)) {
                break;
            }
        }
    }
    expect(ps, TK_RPAREN, "expected ')'");
    ps->prog->nodes[fn].first = arg_head;
    return fn;
}

/* A FilterExpr begins with a literal, number, '(', or a function call (a NAME
   immediately before '(' that is neither an axis name nor a kind test). Anything
   else begins a LocationPath. */
static int starts_filter(parser *ps) {
    tok_kind kind = ps->lx.kind;
    if (kind == TK_LITERAL || kind == TK_NUM || kind == TK_LPAREN || kind == TK_DOLLAR) {
        return 1;
    }
    if (kind != TK_NAME) {
        return 0;
    }
    Py_ssize_t save = ps->lx.pos;
    while (save < ps->lx.len && xp_is_space(ps->lx.src[save])) {
        save++;
    }
    /* a name followed by '(' cannot also be followed by '::', so paren already
       excludes an axis; only the kind tests need ruling out */
    int paren = save < ps->lx.len && ps->lx.src[save] == '(';
    int kind_test = xp_name_eq(&ps->lx, "node") || xp_name_eq(&ps->lx, "text") || xp_name_eq(&ps->lx, "comment") ||
                    xp_name_eq(&ps->lx, "processing-instruction");
    return paren && !kind_test;
}

/* FilterExpr: PrimaryExpr Predicate*, optionally continuing a PathExpr with /steps.
   Filter predicates apply to the whole node-set (so `(//a)[1]` differs from `//a[1]`)
   and are kept on an XN_FILTER node, distinct from a step's per-context predicates. */
static int32_t parse_filter_or_path(parser *ps) {
    if (!starts_filter(ps)) {
        return parse_location_path(ps);
    }
    int32_t primary = parse_primary(ps);
    int32_t preds = parse_predicates(ps);
    int32_t base = primary;
    if (preds >= 0) {
        int32_t filter = new_node(ps, XN_FILTER);
        if (filter < 0) {              /* GCOVR_EXCL_BR_LINE: alloc */
            fail(ps, "out of memory"); /* GCOVR_EXCL_LINE */
            return -1;                 /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[filter].first = primary;
        ps->prog->nodes[filter].second = preds;
        base = filter;
    }
    if (ps->lx.kind != TK_SLASH && ps->lx.kind != TK_DSLASH) {
        return base;
    }
    int32_t path = new_node(ps, XN_PATH);
    if (path < 0) {                /* GCOVR_EXCL_BR_LINE: alloc */
        fail(ps, "out of memory"); /* GCOVR_EXCL_LINE */
        return -1;                 /* GCOVR_EXCL_LINE */
    }
    ps->prog->nodes[path].second = base;
    int32_t head = -1;
    int32_t tail = -1;
    while ((ps->lx.kind == TK_SLASH || ps->lx.kind == TK_DSLASH)) {
        int dslash = ps->lx.kind == TK_DSLASH;
        lex_next(&ps->lx);
        parse_relative_tail(ps, &head, &tail, dslash);
    }
    ps->prog->nodes[path].first = head;
    return path;
}

static int32_t parse_union(parser *ps) {
    int32_t left = parse_filter_or_path(ps);
    while (ps->lx.kind == TK_PIPE) {
        lex_next(&ps->lx);
        int32_t right = parse_filter_or_path(ps);
        int32_t union_node = new_node(ps, XN_UNION);
        if (union_node < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1;        /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[union_node].first = left;
        ps->prog->nodes[union_node].second = right;
        left = union_node;
    }
    return left;
}

/* Every recursion cycle -- a nested group, a predicate, a function argument, or a chain
   of unary minus -- descends through here, so a single depth cap bounds the whole
   parser's stack use and raises past the bound instead of overflowing (issue #421). */
static int32_t parse_unary(parser *ps) {
    if (ps->depth >= XP_STACK_CHECK_DEPTH && xp_too_deep(ps->depth)) {
        ps->depth_limit = 1;
        fail(ps, "expression nested too deeply");
        return -1;
    }
    ps->depth++;
    int32_t result;
    if (ps->lx.kind == TK_MINUS) {
        lex_next(&ps->lx);
        int32_t operand = parse_unary(ps);
        int32_t neg = new_node(ps, XN_NEG);
        if (neg < 0) {   /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            ps->depth--; /* GCOVR_EXCL_LINE */
            return -1;   /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[neg].first = operand;
        result = neg;
    } else {
        result = parse_union(ps);
    }
    ps->depth--;
    return result;
}

static int32_t parse_multiplicative(parser *ps) {
    int32_t left = parse_unary(ps);
    for (;;) {
        enum xn_kind op;
        if (ps->lx.kind == TK_STAR) {
            op = XN_MUL;
        } else if (ps->lx.kind == TK_DIV) {
            op = XN_DIV;
        } else if (ps->lx.kind == TK_MOD) {
            op = XN_MOD;
        } else {
            break;
        }
        lex_next(&ps->lx);
        int32_t right = parse_unary(ps);
        int32_t node = new_node(ps, op);
        if (node < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1;  /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[node].first = left;
        ps->prog->nodes[node].second = right;
        left = node;
    }
    return left;
}

static int32_t parse_additive(parser *ps) {
    int32_t left = parse_multiplicative(ps);
    for (;;) {
        enum xn_kind op;
        if (ps->lx.kind == TK_PLUS) {
            op = XN_ADD;
        } else if (ps->lx.kind == TK_MINUS) {
            op = XN_SUB;
        } else {
            break;
        }
        lex_next(&ps->lx);
        int32_t right = parse_multiplicative(ps);
        int32_t node = new_node(ps, op);
        if (node < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1;  /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[node].first = left;
        ps->prog->nodes[node].second = right;
        left = node;
    }
    return left;
}

static int32_t parse_relational(parser *ps) {
    int32_t left = parse_additive(ps);
    for (;;) {
        enum xn_kind op;
        if (ps->lx.kind == TK_LT) {
            op = XN_LT;
        } else if (ps->lx.kind == TK_LE) {
            op = XN_LE;
        } else if (ps->lx.kind == TK_GT) {
            op = XN_GT;
        } else if (ps->lx.kind == TK_GE) {
            op = XN_GE;
        } else {
            break;
        }
        lex_next(&ps->lx);
        int32_t right = parse_additive(ps);
        int32_t node = new_node(ps, op);
        if (node < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1;  /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[node].first = left;
        ps->prog->nodes[node].second = right;
        left = node;
    }
    return left;
}

static int32_t parse_equality(parser *ps) {
    int32_t left = parse_relational(ps);
    for (;;) {
        enum xn_kind op;
        if (ps->lx.kind == TK_EQ) {
            op = XN_EQ;
        } else if (ps->lx.kind == TK_NE) {
            op = XN_NE;
        } else {
            break;
        }
        lex_next(&ps->lx);
        int32_t right = parse_relational(ps);
        int32_t node = new_node(ps, op);
        if (node < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1;  /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[node].first = left;
        ps->prog->nodes[node].second = right;
        left = node;
    }
    return left;
}

static int32_t parse_and(parser *ps) {
    int32_t left = parse_equality(ps);
    while (ps->lx.kind == TK_AND) {
        lex_next(&ps->lx);
        int32_t right = parse_equality(ps);
        int32_t node = new_node(ps, XN_AND);
        if (node < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1;  /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[node].first = left;
        ps->prog->nodes[node].second = right;
        left = node;
    }
    return left;
}

static int32_t parse_expr(parser *ps) {
    int32_t left = parse_and(ps);
    while (ps->lx.kind == TK_OR) {
        lex_next(&ps->lx);
        int32_t right = parse_and(ps);
        int32_t node = new_node(ps, XN_OR);
        if (node < 0) { /* GCOVR_EXCL_BR_LINE: arena allocation failure cannot be forced */
            return -1;  /* GCOVR_EXCL_LINE */
        }
        ps->prog->nodes[node].first = left;
        ps->prog->nodes[node].second = right;
        left = node;
    }
    return left;
}

static int func_name_is(const xn *node, const char *name) {
    Py_ssize_t length = (Py_ssize_t)strlen(name);
    if (node->str_len != length) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < length; index++) {
        if (node->str[index] != (Py_UCS4)(unsigned char)name[index]) {
            return 0;
        }
    }
    return 1;
}

static int func_name_in(const xn *node, const char *const *names) {
    for (int index = 0; names[index] != NULL; index++) {
        if (func_name_is(node, names[index])) {
            return 1;
        }
    }
    return 0;
}

static const char *const NON_NUMBER_FUNCS[] = {"not",
                                               "boolean",
                                               "true",
                                               "false",
                                               "starts-with",
                                               "contains",
                                               "lang",
                                               "re:test",
                                               "matches",
                                               "string",
                                               "concat",
                                               "substring",
                                               "substring-before",
                                               "substring-after",
                                               "normalize-space",
                                               "translate",
                                               "name",
                                               "local-name",
                                               "namespace-uri",
                                               "id",
                                               NULL};
static const char *const CONTEXT_FUNCS[] = {"local-name",    "namespace-uri",   "name",   "string",
                                            "string-length", "normalize-space", "number", NULL};

/* The XR_* bits a call adds to what its arguments read. */
static uint8_t call_reads(const xn *node) {
    if (!xp_builtin(node)) {
        return XR_OPAQUE | XR_WORK;
    }
    if (node->first < 0) {
        return func_name_is(node, "position")      ? XR_POSITION
               : func_name_is(node, "last")        ? XR_SIZE
               : func_name_in(node, CONTEXT_FUNCS) ? XR_NODE | XR_WORK
                                                   : 0;
    }
    return func_name_is(node, "lang") ? XR_NODE | XR_WORK : func_name_is(node, "id") ? XR_ROOT | XR_WORK : XR_WORK;
}

/* What the predicates of a chain read that passes out of them. */
static uint8_t predicate_reads(const xp_program *prog, int32_t pred) {
    uint8_t reads = 0;
    for (; pred >= 0; pred = prog->nodes[pred].next) {
        reads |= prog->nodes[pred].reads & XR_OPAQUE;
    }
    return reads;
}

/* Whether an operand reads what its parent reads of the context and works (xn.works). */
static int works_alike(const xn *parent, const xn *operand) {
    return operand->works &&
           (operand->reads & (XR_NODE | XR_POSITION | XR_SIZE)) == (parent->reads & (XR_NODE | XR_POSITION | XR_SIZE));
}

/* Set the XR_* bits and the works flag of every node, children first. A long operator chain parses iteratively into a
   spine as deep as the chain is long, outside the parse depth cap, so the nodes are put in pre-order with a heap stack
   and read back in reverse, which meets each node after everything below it. The AST is a tree, so each node is pushed
   at most once. Returns -1 on an allocation failure. */
static int mark_reads(xp_program *prog) {
    int32_t *pending = PyMem_Malloc((size_t)prog->count * 2 * sizeof(int32_t));
    if (pending == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return -1;         /* GCOVR_EXCL_LINE */
    }
    int32_t *order = pending + prog->count;
    Py_ssize_t top = 0;
    Py_ssize_t count = 0;
    pending[top++] = prog->root;
    while (top > 0) {
        const xn *node = &prog->nodes[order[count++] = pending[--top]];
        const int32_t children[] = {node->next, node->second, node->first};
        for (size_t child = 0; child < sizeof(children) / sizeof(children[0]); child++) {
            if (children[child] >= 0) {
                pending[top++] = children[child];
            }
        }
    }
    while (count > 0) {
        xn *node = &prog->nodes[order[--count]];
        uint8_t first = node->first >= 0 ? prog->nodes[node->first].reads : 0;
        uint8_t second = node->second >= 0 ? prog->nodes[node->second].reads : 0;
        switch (node->kind) {
        case XN_NUM:
        case XN_LIT:
        case XN_VAR:
            break;
        case XN_PATH:
            node->reads = (uint8_t)((node->second >= 0 ? second
                                     : node->absolute  ? XR_ROOT
                                                       : XR_NODE) |
                                    first | XR_WORK);
            break;
        case XN_STEP:
            node->reads = (uint8_t)(predicate_reads(prog, node->first) | XR_WORK |
                                    (node->next >= 0 ? prog->nodes[node->next].reads : 0));
            break;
        case XN_PRED:
            node->reads = first;
            break;
        case XN_FILTER:
            node->reads = (uint8_t)(first | predicate_reads(prog, node->second) | XR_WORK);
            break;
        case XN_FUNC: {
            uint8_t reads = call_reads(node);
            for (int32_t arg = node->first; arg >= 0; arg = prog->nodes[arg].next) {
                reads |= prog->nodes[arg].reads;
            }
            node->reads = reads;
            /* a nullary call that works reads the context node's string-value */
            node->works = (uint8_t)(node->first < 0 && (reads & XR_WORK));
            for (int32_t arg = node->first; arg >= 0; arg = prog->nodes[arg].next) {
                node->works |= (uint8_t)works_alike(node, &prog->nodes[arg]);
            }
            break;
        }
        default: /* the operators */
            node->reads = (uint8_t)(first | second);
            node->works = (uint8_t)(works_alike(node, &prog->nodes[node->first]) ||
                                    (node->second >= 0 && works_alike(node, &prog->nodes[node->second])));
            break;
        }
        node->works |= (uint8_t)(node->kind == XN_PATH || node->kind == XN_STEP || node->kind == XN_FILTER);
    }
    PyMem_Free(pending);
    return 0;
}

/* A predicate is positional (so its result depends on the axis it runs over) when it may yield a number, or when it
   reads its own context's position() or last(), outside the predicates nested in it. Only a boolean, a string, a
   node-set or a call to one of NON_NUMBER_FUNCS is known not to yield a number; a variable or an extension function
   may, so it counts as positional. Such a predicate makes the //X collapse unsafe, because //p[1] is the first p child
   of each parent, not descendant::p[1]. */
static int predicate_is_positional(const xp_program *prog, int32_t index) {
    const xn *node = &prog->nodes[index];
    switch (node->kind) {
    case XN_OR:
    case XN_AND:
    case XN_EQ:
    case XN_NE:
    case XN_LT:
    case XN_LE:
    case XN_GT:
    case XN_GE:
    case XN_UNION:
    case XN_PATH:
    case XN_LIT:
        break;
    case XN_FUNC:
        if (!func_name_in(node, NON_NUMBER_FUNCS)) {
            return 1;
        }
        break;
    default:
        return 1;
    }
    return (node->reads & (XR_POSITION | XR_SIZE)) != 0;
}

static const char *const FIXED_FUNCS_0[] = {"last", "true", "false", NULL};
static const char *const FIXED_FUNCS_1[] = {"not",    "boolean",       "number",          "floor", "ceiling", "round",
                                            "string", "string-length", "normalize-space", "count", "sum",     NULL};
static const char *const FIXED_FUNCS_N[] = {"concat",           "contains",        "starts-with", "substring",
                                            "substring-before", "substring-after", "translate",   NULL};

/* Whether an expression reads neither the context node nor its position: literals and variables under operators and
   under functions that read only their arguments. last() counts, since the evaluator gives each context's stretch
   its own size. */
static int fixed_expression(const xp_program *prog, int32_t index, int depth) {
    const xn *node = &prog->nodes[index];
    if (depth > XP_OFFSET_DEPTH) {
        return 0;
    }
    switch (node->kind) {
    case XN_NUM:
    case XN_LIT:
    case XN_VAR:
        return 1;
    case XN_NEG:
        return fixed_expression(prog, node->first, depth + 1);
    case XN_FUNC: {
        int argc = 0;
        for (int32_t arg = node->first; arg >= 0; arg = prog->nodes[arg].next, argc++) {
            if (!fixed_expression(prog, arg, depth + 1)) {
                return 0;
            }
        }
        if (argc == 0) {
            return func_name_in(node, FIXED_FUNCS_0);
        }
        return (argc == 1 && func_name_in(node, FIXED_FUNCS_1)) || func_name_in(node, FIXED_FUNCS_N);
    }
    default:
        return node->kind <= XN_MOD && fixed_expression(prog, node->first, depth + 1) &&
               fixed_expression(prog, node->second, depth + 1);
    }
}

/* Whether an expression is position() under + - * div and unary minus, with a fixed operand beside each operation
   and never as a divisor: its value then only rises or only falls with the position. Marks the chain. */
static int position_chain(xp_program *prog, int32_t index, int depth) {
    xn *node = &prog->nodes[index];
    int chain = 0;
    if (depth > XP_OFFSET_DEPTH) {
        return 0;
    }
    if (node->kind == XN_FUNC) {
        chain = node->first < 0 && func_name_is(node, "position");
    } else if (node->kind == XN_NEG) {
        chain = position_chain(prog, node->first, depth + 1);
    } else if (node->kind >= XN_ADD && node->kind <= XN_DIV) {
        chain = (position_chain(prog, node->first, depth + 1) && fixed_expression(prog, node->second, depth + 1)) ||
                (node->kind != XN_DIV && fixed_expression(prog, node->first, depth + 1) &&
                 position_chain(prog, node->second, depth + 1));
    }
    node->positional = (uint8_t)chain;
    return chain;
}

/* Whether a positional predicate can be worked out from the size of a context's stretch alone (view_positions in
   eval.c): a fixed expression, whose number names a position, or and, or, not() and boolean() over comparisons of a
   position chain with a fixed expression. Marks the parts that read the position. */
static int offset_formula(xp_program *prog, int32_t index, int depth) {
    xn *node = &prog->nodes[index];
    int formula = 0;
    if (depth > XP_OFFSET_DEPTH) {
        return 0;
    }
    if (fixed_expression(prog, index, depth)) {
        return 1;
    }
    if (node->kind == XN_OR || node->kind == XN_AND) {
        formula = offset_formula(prog, node->first, depth + 1) && offset_formula(prog, node->second, depth + 1);
    } else if (node->kind == XN_FUNC) {
        formula = node->first >= 0 && prog->nodes[node->first].next < 0 &&
                  (func_name_is(node, "not") || func_name_is(node, "boolean")) &&
                  offset_formula(prog, node->first, depth + 1);
    } else if (node->kind <= XN_GE) { /* past and/or, the comparisons */
        formula = (position_chain(prog, node->first, depth + 1) && fixed_expression(prog, node->second, depth + 1)) ||
                  (fixed_expression(prog, node->first, depth + 1) && position_chain(prog, node->second, depth + 1));
    }
    node->positional = (uint8_t)formula;
    return formula;
}

/* Whether a step has a predicate that selects by position, which an extension function or a variable may also do by
   yielding a number. */
int xp_step_reads_position(const xp_program *prog, int32_t step_index) {
    for (int32_t pred = prog->nodes[step_index].first; pred >= 0; pred = prog->nodes[pred].next) {
        if (predicate_is_positional(prog, prog->nodes[pred].first)) {
            return 1;
        }
    }
    return 0;
}

static const char *const SCALAR_FUNCS_0[] = {"position", "last", "true", "false", NULL};
static const char *const SCALAR_FUNCS_1[] = {"not", "boolean", "number", "floor", "ceiling", "round", NULL};

/* Whether an expression only computes with numbers, strings and booleans, so evaluating it runs no Python code: no
   extension function, and no node-set whose comparison builds Python strings. */
static int scalar_expression(const xp_program *prog, int32_t index, int depth) {
    const xn *node = &prog->nodes[index];
    if (depth > XP_OFFSET_DEPTH) {
        return 0;
    }
    switch (node->kind) {
    case XN_NUM:
    case XN_LIT:
        return 1;
    case XN_NEG:
        return scalar_expression(prog, node->first, depth + 1);
    case XN_FUNC:
        if (node->first < 0) {
            return func_name_in(node, SCALAR_FUNCS_0);
        }
        return prog->nodes[node->first].next < 0 && func_name_in(node, SCALAR_FUNCS_1) &&
               scalar_expression(prog, node->first, depth + 1);
    default:
        return node->kind <= XN_MOD && scalar_expression(prog, node->first, depth + 1) &&
               scalar_expression(prog, node->second, depth + 1);
    }
}

/* Set once, after the descendant collapse has moved predicates between steps, for the evaluator to read. A step reads
   offsets when its positional predicates are offset formulas and sit together, between the ones that test the node
   only: those then filter the shared walks before or after the positions are worked out. */
static void mark_positional_steps(xp_program *prog) {
    for (int32_t index = 0; index < prog->count; index++) {
        if (prog->nodes[index].kind == XN_PRED) {
            prog->nodes[index].positional = (uint8_t)predicate_is_positional(prog, prog->nodes[index].first);
        }
    }
    for (int32_t index = 0; index < prog->count; index++) {
        if (prog->nodes[index].kind != XN_STEP) {
            continue;
        }
        int phase = 0; /* 0 ahead of the positional predicates, 1 among them, 2 past them */
        int offsets = 1;
        int scalar = 1;
        for (int32_t pred = prog->nodes[index].first; pred >= 0; pred = prog->nodes[pred].next) {
            scalar = scalar && scalar_expression(prog, prog->nodes[pred].first, 0);
            int positional = prog->nodes[pred].positional;
            if (positional) {
                offsets = offsets && phase < 2 && offset_formula(prog, prog->nodes[pred].first, 0);
                phase = 1;
            } else if (phase == 1) {
                phase = 2;
            }
        }
        prog->nodes[index].positional = (uint8_t)(phase > 0);
        prog->nodes[index].offsets = (uint8_t)(phase > 0 && offsets);
        prog->nodes[index].scalar = (uint8_t)scalar;
    }
}

#define XP_INSIDE_PREDICATE 1
#define XP_REVISITING_PATH 2
#define XP_UNDER_HOISTED 4
#define XP_IN_REVISITED 8 /* inside the expression of a predicate marked revisits */
/* Bits from XP_KEY_SHIFT up hold what the parent expression reads of the context (XR_NODE, XR_POSITION, XR_SIZE), or
   XP_KEY_NONE below a node that is no expression sharing the context, such as the root or a positional predicate. */
#define XP_KEY_SHIFT 4
#define XP_KEY_NONE 8
#define XP_KEY_READS (XR_NODE | XR_POSITION | XR_SIZE)

/* Whether the evaluator keeps what a step selects from each node it starts from (eval_path_step_inner): a step that
   can start from one node again, past the axes that select at most the node itself or its attributes unless it has a
   predicate, and whose predicates call no extension, so that what it selects depends on the node it starts from
   alone. Each predicate's position and size are its place in what the axis selects from there. */
static int step_kept(const xp_program *prog, const xn *step) {
    int cheap =
        step->axis == AX_SELF || step->axis == AX_PARENT || step->axis == AX_ATTRIBUTE || step->axis == AX_NAMESPACE;
    return (step->first >= 0 || !cheap) && !(predicate_reads(prog, step->first) & XR_OPAQUE);
}

/* Mark the predicates an evaluation can ask about one node again, the ones worth a verdict memo (apply_predicates):
   those inside another predicate's expression, which runs once for each node of the enclosing set, on a path that can
   reach one node from two of those contexts. A path of child, attribute, self and namespace steps from the context
   reaches disjoint nodes from distinct contexts, so a test like a[@href] keeps no verdicts; an absolute path, a filter
   primary or any other axis can meet a node again. The steps on such a path are marked the same way (step_kept).
   Also mark the outermost expressions inside a predicate that read no context (XR_CONTEXT) and do some work: the
   evaluator keeps their value instead of computing it again for every context (XK_HOISTED). Inside the expression of
   a predicate marked revisits, an expression that calls no extension, reads less of the context than its parent and
   works itself (xn.works) is keyed (XK_KEYED): the evaluator keeps its value per context it reads. An expression that
   only combines operands reading less runs again, as cheap as its operands' kept values. The predicate's own expression
   counts as reading less than its context when the predicate is positional; otherwise the verdict memo keeps it per
   node already. Walks with a heap stack, as mark_reads does. Returns -1 on an allocation failure, which
   fails the compile: without the marks those predicates would run without the verdict memo that bounds their work. */
static int mark_revisiting_predicates(xp_program *prog) {
    int32_t *pending = PyMem_Malloc((size_t)prog->count * 2 * sizeof(int32_t));
    if (pending == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        return -1;         /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t top = 0;
    pending[top++] = prog->root;
    pending[top++] = XP_KEY_NONE << XP_KEY_SHIFT;
    while (top > 0) {
        int32_t flags = pending[--top];
        xn *node = &prog->nodes[pending[--top]];
        int32_t revisiting =
            (flags & (XP_INSIDE_PREDICATE | XP_REVISITING_PATH)) == (XP_INSIDE_PREDICATE | XP_REVISITING_PATH);
        int expression = node->kind != XN_STEP && node->kind != XN_PRED && (flags & XP_INSIDE_PREDICATE) &&
                         !(flags & XP_UNDER_HOISTED) && (node->reads & (XR_OPAQUE | XR_WORK)) == XR_WORK;
        if (expression && !(node->reads & XP_KEY_READS)) {
            node->kept = XK_HOISTED;
        } else if (expression && node->works && (flags & XP_IN_REVISITED) &&
                   (node->reads & XP_KEY_READS) != flags >> XP_KEY_SHIFT) {
            node->kept = XK_KEYED;
        }
        int32_t inside = (flags & (XP_INSIDE_PREDICATE | XP_IN_REVISITED)) |
                         (node->reads & XP_KEY_READS) << XP_KEY_SHIFT |
                         (node->kept == XK_HOISTED || (flags & XP_UNDER_HOISTED) ? XP_UNDER_HOISTED : 0);
        int32_t following = flags; /* the next step, predicate or argument shares the node's context */
        int32_t first = inside;
        int32_t second = inside;
        switch (node->kind) {
        case XN_PATH:
            first = inside | (node->absolute || node->second >= 0 ? XP_REVISITING_PATH : 0);
            break;
        case XN_STEP:
            node->revisits = (uint8_t)(revisiting && !(flags & XP_UNDER_HOISTED) && step_kept(prog, node));
            if (node->axis != AX_CHILD && node->axis != AX_ATTRIBUTE && node->axis != AX_SELF &&
                node->axis != AX_NAMESPACE) {
                following = flags | XP_REVISITING_PATH;
            }
            first = following;
            break;
        case XN_PRED:
            node->revisits = (uint8_t)revisiting;
            first = XP_INSIDE_PREDICATE | (revisiting ? XP_IN_REVISITED : 0) |
                    (node->positional ? XP_KEY_NONE : XR_NODE) << XP_KEY_SHIFT;
            break;
        case XN_FILTER:
            second = inside | XP_REVISITING_PATH;
            break;
        default:
            break;
        }
        const int32_t children[] = {node->next, node->second, node->first};
        const int32_t within[] = {following, second, first};
        for (size_t child = 0; child < sizeof(children) / sizeof(children[0]); child++) {
            if (children[child] >= 0) {
                pending[top++] = children[child];
                pending[top++] = within[child];
            }
        }
    }
    PyMem_Free(pending);
    return 0;
}

/* Collapse `descendant-or-self::node()/child::X` (the `//X` abbreviation) into a
   single `descendant::X` step, so `//a` is one descendant walk testing for a rather
   than materializing every node and then filtering its children. The two forms are
   equivalent -- an element is a child of some node in descendant-or-self(context) iff
   it is a (proper) descendant of context -- as long as the child step carries no
   positional predicate, whose meaning differs between the two axes. */
static void optimize_descendant_steps(xp_program *prog) {
    for (int32_t index = 0; index < prog->count; index++) {
        if (prog->nodes[index].kind != XN_PATH) {
            continue;
        }
        for (int32_t cursor = prog->nodes[index].first; cursor >= 0; cursor = prog->nodes[cursor].next) {
            xn *step = &prog->nodes[cursor];
            if (step->axis != AX_DESCENDANT_OR_SELF || step->test != NT_NODE || step->first >= 0 || step->next < 0) {
                continue;
            }
            xn *follow = &prog->nodes[step->next];
            if (follow->axis != AX_CHILD || xp_step_reads_position(prog, step->next)) {
                continue;
            }
            step->axis = AX_DESCENDANT;
            step->test = follow->test;
            PyMem_Free(step->str); /* the node() test owns no name */
            step->str = follow->str;
            step->str_len = follow->str_len;
            step->prefix_len = follow->prefix_len;
            follow->str = NULL; /* ownership moved to step */
            follow->prefix_len = 0;
            step->first = follow->first;
            step->next = follow->next;
        }
    }
}

/* Write the parse error into errbuf: the reason, the source offset, and a short ASCII
   slice of the offending token (non-ASCII code points shown as '?'), or a note that the
   expression ended early when the failure is at end of input. */
static void format_error(char *errbuf, size_t errlen, const parser *ps) {
    /* ps->msg is NULL only when an arena OOM failed the parse without a message, which
       cannot be forced from a test */
    const char *reason = ps->msg != NULL ? ps->msg : "invalid XPath expression"; /* GCOVR_EXCL_BR_LINE */
    char token[32];
    Py_ssize_t span = ps->err_tok_len > 0 ? ps->err_tok_len : (ps->err_pos < ps->lx.len ? 1 : 0);
    Py_ssize_t count = span < (Py_ssize_t)sizeof(token) - 1 ? span : (Py_ssize_t)sizeof(token) - 1;
    for (Py_ssize_t index = 0; index < count; index++) {
        Py_UCS4 ch = ps->err_tok[index];
        token[index] = ch < 0x80 ? (char)ch : '?';
    }
    token[count] = '\0';
    if (count > 0) {
        snprintf(errbuf, errlen, "%s at offset %zd near '%s'", reason, ps->err_pos, token);
    } else {
        snprintf(errbuf, errlen, "%s at the end of the expression", reason);
    }
}

xp_program *xp_compile(const Py_UCS4 *src, Py_ssize_t len, char *errbuf, size_t errlen, PyObject *depth_error) {
    xp_program *prog = PyMem_Malloc(sizeof(*prog));
    if (prog == NULL) {                            /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        snprintf(errbuf, errlen, "out of memory"); /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();                          /* GCOVR_EXCL_LINE */
        return NULL;                               /* GCOVR_EXCL_LINE */
    }
    prog->references = 1;
    prog->has_python_calls = 0;
    prog->has_extensions = 0;
    prog->nodes = NULL;
    prog->count = 0;
    prog->cap = 0;
    prog->root = -1;
    prog->bound = (xp_namespaces){.items = NULL, .len = 0};
    parser ps = {0};
    ps.prog = prog;
    ps.lx.src = src;
    ps.lx.len = len;
    ps.lx.op_context = 0;
    lex_next(&ps.lx);
    if (ps.lx.error) {
        fail(&ps, "invalid character in expression");
    }
    prog->root = parse_expr(&ps);
    if (ps.lx.error) {
        /* a stray character that made the lexer stop where the parser also stopped
           (e.g. a lone '!') would otherwise look like a clean end of input */
        fail(&ps, "invalid character in expression");
    }
    if (!ps.failed && ps.lx.kind != TK_EOF) {
        fail(&ps, "unexpected trailing tokens");
    }
    /* root < 0 and a NULL message only arise from an arena allocation failure that
       did not record a message, so those branches cannot be forced from a test */
    if (ps.failed || prog->root < 0) { /* GCOVR_EXCL_BR_LINE: root < 0 is an unforced arena OOM */
        format_error(errbuf, errlen, &ps);
        if (ps.depth_limit) {
            PyErr_SetString(depth_error, errbuf);
        } else if (ps.out_of_memory || ps.msg == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_NoMemory();                            /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE */
        xp_free(prog);
        return NULL;
    }
    if (ps.predicates && mark_reads(prog) < 0) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
        snprintf(errbuf, errlen, "out of memory"); /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();                          /* GCOVR_EXCL_LINE */
        xp_free(prog);                             /* GCOVR_EXCL_LINE */
        return NULL;                               /* GCOVR_EXCL_LINE */
    }
    optimize_descendant_steps(prog);
    mark_positional_steps(prog);
    if (ps.predicates && mark_revisiting_predicates(prog) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        snprintf(errbuf, errlen, "out of memory");               /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();                                        /* GCOVR_EXCL_LINE */
        xp_free(prog);                                           /* GCOVR_EXCL_LINE */
        return NULL;                                             /* GCOVR_EXCL_LINE */
    }
#if PY_VERSION_HEX < 0x030C0000 || defined(PYPY_VERSION) || defined(Py_GIL_DISABLED)
    static const char *const PYTHON_FUNCS[] = {"lower-case", "upper-case", "set:distinct", NULL};
#endif
    for (int32_t index = 0; index < prog->count; index++) {
        const xn *node = &prog->nodes[index];
        if (node->kind == XN_FUNC) {
#if PY_VERSION_HEX < 0x030C0000 || defined(PYPY_VERSION) || defined(Py_GIL_DISABLED)
            if (func_name_in(node, PYTHON_FUNCS)) {
                prog->has_python_calls = 1;
                continue;
            }
#endif
            if (!xp_builtin(node)) {
                prog->has_extensions = 1;
            }
        }
    }
    return prog;
}

int xp_calls_python(const xp_program *prog, int extensions) {
    return prog->has_python_calls || /* GCOVR_EXCL_BR_LINE: only 3.11, PyPy and free-threaded builds */
           (extensions && prog->has_extensions);
}

void xp_retain(xp_program *prog) {
    prog->references++;
}

static void bindings_free(xp_namespaces *bound);

void xp_free(xp_program *prog) {
    if (prog == NULL) { /* GCOVR_EXCL_BR_LINE: callers never pass NULL */
        return;         /* GCOVR_EXCL_LINE */
    }
    if (--prog->references != 0) {
        return;
    }
    for (int32_t index = 0; index < prog->count; index++) {
        PyMem_Free(prog->nodes[index].str);
    }
    PyMem_Free(prog->nodes);
    bindings_free(&prog->bound);
    PyMem_Free(prog);
}

static void bindings_free(xp_namespaces *bound) {
    for (Py_ssize_t index = 0; index < bound->len; index++) {
        PyMem_Free((void *)bound->items[index].prefix);
    }
    PyMem_Free((void *)bound->items);
    bound->items = NULL;
    bound->len = 0;
}

static int copy_binding(xp_namespace *out, const Py_UCS4 *prefix, Py_ssize_t prefix_len, const Py_UCS4 *uri,
                        Py_ssize_t uri_len) {
    Py_UCS4 *prefix_copy = PyMem_Malloc((size_t)(prefix_len + 1) * sizeof(Py_UCS4));
    if (prefix_copy == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory();      /* GCOVR_EXCL_LINE */
        return -1;             /* GCOVR_EXCL_LINE */
    }
    memcpy(prefix_copy, prefix, (size_t)prefix_len * sizeof(Py_UCS4));
    *out = (xp_namespace){prefix_copy, prefix_len, uri, uri_len};
    return 0;
}

static int is_bound(const xp_namespace *items, Py_ssize_t len, const Py_UCS4 *prefix, Py_ssize_t prefix_len) {
    for (Py_ssize_t index = 0; index < len; index++) {
        if (items[index].prefix_len == prefix_len &&
            memcmp(items[index].prefix, prefix, (size_t)prefix_len * sizeof(Py_UCS4)) == 0) {
            return 1;
        }
    }
    return 0;
}

static int has_prefixed_name(const xp_program *prog) {
    for (int32_t index = 0; index < prog->count; index++) {
        const xn *node = &prog->nodes[index];
        if (node->kind == XN_STEP && node->prefix_len > 0) {
            return 1;
        }
    }
    return 0;
}

int xp_bind_namespaces(xp_program *prog, xp_prefix_resolve_fn resolve, void *context) {
    bindings_free(&prog->bound);
    if (!has_prefixed_name(prog)) {
        return 0;
    }
    xp_namespace *items = PyMem_Calloc((size_t)prog->count + 1, sizeof(*items));
    if (items == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t len = 0;
    int failed = 0;
    for (int32_t index = 0; index < prog->count; index++) {
        const xn *node = &prog->nodes[index];
        if (node->kind != XN_STEP || node->prefix_len == 0 || is_bound(items, len, node->str, node->prefix_len)) {
            continue;
        }
        const Py_UCS4 *uri = NULL;
        Py_ssize_t uri_len = 0;
        int resolved = resolve(context, node->str, node->prefix_len, &uri, &uri_len);
        if (resolved < 0) { /* GCOVR_EXCL_BR_LINE: a resolver error is an allocation failure */
            failed = 1;     /* GCOVR_EXCL_LINE */
            break;          /* GCOVR_EXCL_LINE */
        }
        if (resolved == 1) {
            if (copy_binding(&items[len], node->str, node->prefix_len, uri, uri_len) < 0) { /* GCOVR_EXCL_BR_LINE */
                failed = 1;                                                                 /* GCOVR_EXCL_LINE */
                break;                                                                      /* GCOVR_EXCL_LINE */
            }
            len++;
        }
    }
    prog->bound = (xp_namespaces){.items = items, .len = len};
    if (failed || len == 0) { /* GCOVR_EXCL_BR_LINE: failed is an allocation failure */
        bindings_free(&prog->bound);
    }
    return failed ? -1 : 0; /* GCOVR_EXCL_BR_LINE: allocation failure */
}
