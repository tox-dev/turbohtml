/* Shared internal contract for the JavaScript-minifier translation units: the
   token kinds, the lexer state, and the helpers the lexer/parser/printer call
   across their split-file boundaries. The pipeline mirrors the XPath engine
   (query/xpath/{lexer,parser,ast}.c): a lexer turns code points into tokens, a
   recursive-descent parser builds a flat arena AST, and a printer walks it back
   out into the shared serializer buffer. All symbols carry the jm_ (JS-minify)
   prefix; only th_js_minify in js/minify.h crosses into the rest of the module.

   This header grows by phase. Phase 1 lands the lexer surface only. */

#ifndef TURBOHTML_SERIALIZE_JS_INTERNAL_H
#define TURBOHTML_SERIALIZE_JS_INTERNAL_H

#include "js/jstypes.h"

#include "core/fuzzing.h"

#ifndef TH_NOINLINE
#if defined(_MSC_VER)
#define TH_NOINLINE __declspec(noinline)
#elif defined(__GNUC__)
#define TH_NOINLINE __attribute__((noinline))
#else
#define TH_NOINLINE
#endif
#endif

#ifndef TH_FORCEINLINE
/* an unoptimized build keeps the call, so gcov counts each branch once rather than once per inlined call site */
#if defined(_MSC_VER)
#define TH_FORCEINLINE __forceinline
#elif defined(__GNUC__) && defined(__OPTIMIZE__)
#define TH_FORCEINLINE inline __attribute__((always_inline))
#else
#define TH_FORCEINLINE inline
#endif
#endif

/* ECMAScript token kinds. The lexer never decides whether a `/` is division or a
   regular-expression literal (that needs grammar position): it always reports
   JT_DIV / JT_DIV_ASSIGN, and the parser calls jm_lex_rescan_regex when a value is
   expected. The same rewind trick re-reads a `}` as a template continuation. */
typedef enum {
    JT_EOF,
    JT_ERROR,

    /* value-bearing: text/text_len span the lexeme in the source */
    JT_IDENT,           /* identifier or keyword (the parser classifies keywords) */
    JT_PRIVATE,         /* #name - a private class member */
    JT_NUM,             /* numeric literal */
    JT_BIGINT,          /* numeric literal with the trailing n */
    JT_STRING,          /* '...' or "..." */
    JT_REGEX,           /* /body/flags - only ever produced by jm_lex_rescan_regex */
    JT_TEMPLATE,        /* `...` with no substitution */
    JT_TEMPLATE_HEAD,   /* `...${ */
    JT_TEMPLATE_MIDDLE, /* }...${ - only ever produced by jm_lex_rescan_template */
    JT_TEMPLATE_TAIL,   /* }...` - only ever produced by jm_lex_rescan_template */

    /* punctuators and operators */
    JT_LBRACE,
    JT_RBRACE,
    JT_LPAREN,
    JT_RPAREN,
    JT_LBRACK,
    JT_RBRACK,
    JT_DOT,
    JT_ELLIPSIS, /* ... */
    JT_SEMI,
    JT_COMMA,
    JT_ARROW,     /* => */
    JT_OPT_CHAIN, /* ?. */
    JT_QUESTION,
    JT_COLON,
    JT_LT,
    JT_GT,
    JT_LE,
    JT_GE,
    JT_EQ_EQ,    /* == */
    JT_NE,       /* != */
    JT_EQ_EQ_EQ, /* === */
    JT_NE_EQ,    /* !== */
    JT_PLUS,
    JT_MINUS,
    JT_STAR,
    JT_DIV,
    JT_MOD,
    JT_POW,  /* ** */
    JT_INC,  /* ++ */
    JT_DEC,  /* -- */
    JT_SHL,  /* << */
    JT_SHR,  /* >> */
    JT_USHR, /* >>> */
    JT_BIT_AND,
    JT_BIT_OR,
    JT_BIT_XOR,
    JT_NOT,     /* ! */
    JT_BIT_NOT, /* ~ */
    JT_AND,     /* && */
    JT_OR,      /* || */
    JT_NULLISH, /* ?? */
    JT_ASSIGN,
    JT_PLUS_ASSIGN,
    JT_MINUS_ASSIGN,
    JT_STAR_ASSIGN,
    JT_DIV_ASSIGN,
    JT_MOD_ASSIGN,
    JT_POW_ASSIGN,
    JT_SHL_ASSIGN,
    JT_SHR_ASSIGN,
    JT_USHR_ASSIGN,
    JT_AND_ASSIGN,     /* &= */
    JT_OR_ASSIGN,      /* |= */
    JT_XOR_ASSIGN,     /* ^= */
    JT_LAND_ASSIGN,    /* &&= */
    JT_LOR_ASSIGN,     /* ||= */
    JT_NULLISH_ASSIGN, /* ??= */
} jm_tok;

/* A license/banner comment kept through minification: a bang block comment (its body opens with `!`, the
   marker the CSS minifier also keeps) or one whose body carries an @license or @preserve annotation. text
   borrows the source span including the surrounding block-comment delimiters, so the printer re-emits it
   byte-exact; every other comment is discarded as trivia. */
typedef struct {
    const Py_UCS4 *text;
    Py_ssize_t len;
} jm_comment;

struct jm_program; /* the lexer accrues kept comments into the program's list (defined below) */

typedef struct {
    const Py_UCS4 *src;
    Py_ssize_t len;
    Py_ssize_t pos;   /* scan cursor: one past the current token */
    Py_ssize_t start; /* where the current token began (for rescan/lexeme) */

    jm_tok kind;
    const Py_UCS4 *text; /* lexeme of a value-bearing token (into src) */
    Py_ssize_t text_len;
    int newline_before; /* a line terminator (or a block comment with one) preceded this token */

    struct jm_program *sink; /* kept comments accrue here; NULL discards every comment (the token-dump path) */
    int32_t comment_count;   /* kept-comment count so far, rewound with the lexer on a speculative backtrack */

    int html_comments; /* Script goal: `<!--` and a line-leading `-->` open line comments (Annex B.1.1) */

    int error; /* a lexical error was hit; kind is JT_ERROR */
} jm_lexer;

/* Initialize a lexer over src[0..len) for the Script goal (HTML-like comments on). Does not read the
   first token; call jm_lex_next. The caller owns src for the lexer's lifetime; the lexer itself
   holds no owned memory (template nesting is tracked by the parser's recursion). */
void jm_lex_init(jm_lexer *lx, const Py_UCS4 *src, Py_ssize_t len);

/* Advance past the current token, leaving the next one in lx->kind. Treats `/` as
   division and `}` as a closing brace; the parser overrides those with the rescan
   entry points below before consuming the token. */
void jm_lex_next(jm_lexer *lx);

/* Re-read the current JT_DIV / JT_DIV_ASSIGN token as a JT_REGEX literal, rewinding
   to its `/`. The parser calls this when a value (not an operator) is expected. */
void jm_lex_rescan_regex(jm_lexer *lx);

/* Re-read the current JT_RBRACE token as a template continuation, rewinding to its
   `}`. The parser calls this after parsing a `${...}` substitution expression. The
   result is JT_TEMPLATE_MIDDLE (another `${`) or JT_TEMPLATE_TAIL (the closing `` ` ``). */
void jm_lex_rescan_template(jm_lexer *lx);

/* The parser asks this for nearly every token, and LTO's inlining budget does not reliably reach it from another
   file, so it is forced inline; a debug build keeps it a plain inline function, which the coverage gates need. */
#if defined(_MSC_VER)
#define JM_TOKEN_INLINE __forceinline
#elif defined(__OPTIMIZE__)
#define JM_TOKEN_INLINE inline __attribute__((always_inline))
#else
#define JM_TOKEN_INLINE inline
#endif

/* Whether the lexer's current value-bearing token text equals the ASCII keyword. */
static JM_TOKEN_INLINE int jm_text_eq(const jm_lexer *lx, const char *keyword) {
    Py_ssize_t index = 0;
    for (; keyword[index] != '\0'; index++) {
        if (index >= lx->text_len || lx->text[index] != (Py_UCS4)(unsigned char)keyword[index]) {
            return 0;
        }
    }
    return index == lx->text_len;
}

/* Whether ch may sit in an identifier, as its first code point (leads) or a later one, by the lexer's own
   classification. */
int jm_is_ident_char(Py_UCS4 ch, int leads);

/* A short, stable name for a token kind, used by the parser-test dump hook. */
const char *jm_tok_name(jm_tok kind);

/* The node kinds of the arena AST. One flat array of jm_node holds the whole tree
   (statements and expressions share the array); children are int32 indices into it,
   -1 for "none". A node's role for its index fields (a/b/c/d) and its str/num
   payload is documented per kind. Identifiers, literals and template chunks borrow
   their text from the source buffer (zero copy), which outlives the minify call. */
typedef enum {
    JN_PROGRAM, /* a = first statement (chained by next) */
    JN_BLOCK,   /* a = first statement */
    JN_EMPTY,
    JN_EXPR_STMT, /* a = expression */
    JN_VAR,       /* decl = 0 var / 1 let / 2 const; a = first JN_DECLR */
    JN_DECLR,     /* a = target (ident or pattern); b = init or -1 */
    JN_IF,        /* a = test; b = consequent; c = alternate or -1 */
    JN_FOR,       /* a = init or -1; b = test or -1; c = update or -1; d = body */
    JN_FORIN,     /* a = left; b = right; c = body */
    JN_FOROF,     /* a = left; b = right; c = body; flags JN_F_AWAIT */
    JN_WHILE,     /* a = test; b = body */
    JN_DOWHILE,   /* a = body; b = test */
    JN_RETURN,    /* a = argument or -1 */
    JN_THROW,     /* a = argument */
    JN_BREAK,     /* str = label or NULL */
    JN_CONTINUE,  /* str = label or NULL */
    JN_SWITCH,    /* a = discriminant; b = first JN_CASE */
    JN_CASE,      /* a = test or -1 (default); b = first statement */
    JN_TRY,       /* a = block; b = catch param or -1; c = catch block or -1; d = finally or -1 */
    JN_FUNC,      /* str = name or NULL; a = first param; b = body block; flags async/generator/expr */
    JN_CLASS,     /* str = name or NULL; a = superclass or -1; b = first JN_MEMBER */
    JN_MEMBER,    /* class member: a = key; b = value; flags static/computed; decl = member kind: 0 method,
                     1 get, 2 set, 3 field, 4 static block (no key; b = a parameterless function) */
    JN_LABEL,     /* str = label; a = statement */
    JN_WITH,      /* a = object; b = body */
    JN_DEBUGGER,

    JN_IDENT,    /* str = name; sym = symbol id (>=0) for a resolvable binding/reference, else -1 */
    JN_NUM,      /* str = lexeme */
    JN_STRING,   /* str = lexeme including quotes */
    JN_REGEX,    /* str = lexeme */
    JN_BIGINT,   /* str = lexeme including the trailing n */
    JN_TEMPLATE, /* a = first child: JN_QUASI and expression nodes alternating */
    JN_QUASI,    /* str = the raw chunk lexeme including its ` ${ } delimiters */
    JN_TAGGED,   /* a = tag expression; b = JN_TEMPLATE */
    JN_ARRAY,    /* a = first element (JN_HOLE marks an elision; JN_SPREAD a spread) */
    JN_HOLE,
    JN_OBJECT,      /* a = first JN_PROP */
    JN_PROP,        /* a = key; b = value; decl = prop kind; flags shorthand/computed/method/get/set */
    JN_SPREAD,      /* a = argument */
    JN_MEMBER_EXPR, /* a = object; b = property; flags computed/optional */
    JN_CALL,        /* a = callee; b = first argument; flags optional */
    JN_NEW,         /* a = callee; b = first argument */
    JN_UNARY,       /* op = operator token; a = argument */
    JN_UPDATE,      /* op = ++/--; a = argument; flags prefix */
    JN_BINARY,      /* op; a = left; b = right */
    JN_LOGICAL,     /* op = && / || / ??; a = left; b = right */
    JN_ASSIGN,      /* op = = or a compound assign; a = target; b = value */
    JN_COND,        /* a = test; b = consequent; c = alternate */
    JN_SEQ,         /* a = first expression (chained by next) - the comma operator */
    JN_ARROW,       /* a = first param; b = body (expression or JN_BLOCK); flags async/exprbody */
    JN_YIELD,       /* a = argument or -1; flags delegate */
    JN_AWAIT,       /* a = argument */
} jm_kind;

enum {
    JN_F_ASYNC = 1 << 0,
    JN_F_GENERATOR = 1 << 1,
    JN_F_EXPR = 1 << 2,      /* JN_FUNC/JN_CLASS used as an expression, not a declaration */
    JN_F_STATIC = 1 << 3,    /* class member */
    JN_F_COMPUTED = 1 << 4,  /* [key] member / property */
    JN_F_OPTIONAL = 1 << 5,  /* ?. member or call */
    JN_F_PREFIX = 1 << 6,    /* prefix ++/-- */
    JN_F_SHORTHAND = 1 << 7, /* { x } object shorthand */
    JN_F_METHOD = 1 << 8,    /* object/class method (value is a function printed without `function`) */
    JN_F_GET = 1 << 9,
    JN_F_SET = 1 << 10,
    JN_F_AWAIT = 1 << 11,     /* for-await-of */
    JN_F_EXPRBODY = 1 << 12,  /* arrow with an expression body */
    JN_F_DELEGATE = 1 << 13,  /* yield* */
    JN_F_PAREN = 1 << 14,     /* a parenthesized optional chain whose parens are load-bearing:
                                 `(a?.b).c` breaks the short-circuit that `a?.b.c` keeps */
    JN_F_VALUE = 1 << 15,     /* a callee, tag or delete/typeof operand the source wrote as a plain value
                                 (`(0,o.f)()`): marks the slot, so it survives an in-place rewrite */
    JN_F_DIRECTIVE = 1 << 16, /* an expression statement the source wrote in a directive prologue */
    JN_F_GROUPED = 1 << 17,   /* an expression the source wrote in parentheses, which no binding may be */
    JN_F_LOOP_HEAD = 1 << 18, /* a declaration outside a statement list cannot be split through next */
    JN_F_CANONICAL = 1 << 19, /* a string literal fold already spelled in its fewest bytes */
};

typedef struct {
    uint8_t kind; /* jm_kind */
    uint8_t decl; /* var-decl kind / class-member kind / property kind */
    uint16_t op;  /* jm_tok for operator nodes */
    uint32_t flags;
    int32_t sym; /* JN_IDENT symbol id, else -1 */
    int32_t a, b, c, d;
    int32_t next; /* sibling chain (-1 none) */
    const Py_UCS4 *str;
    Py_ssize_t str_len;
} jm_node;

/* Whether node, as a call's callee or template tag (identifiers 0) or as a delete/typeof operand
   (identifiers 1), is a Reference that position treats differently from the value it holds: a member
   access supplies the call's `this` (ECMA-262 §13.3.6.1 EvaluateCall) and is what delete removes
   (§13.5.1.2), a bare `eval` callee makes a direct eval (§13.3.6.1), and delete/typeof of a name act
   on the binding (§13.5.1.2, §13.5.3.1). A comma, logical or conditional in such a position yields a
   value, so once it folds to one of these the printer must keep it a value as `(0,x)`. */
static inline int jm_is_reference_operand(const jm_node *node, int identifiers) {
    if (node->kind == JN_MEMBER_EXPR) {
        return 1;
    }
    return node->kind == JN_IDENT &&
           (identifiers || (node->str_len == 4 && node->str[0] == 'e' && node->str[1] == 'v' && node->str[2] == 'a' &&
                            node->str[3] == 'l'));
}

/* A lexical binding. name borrows the source; resolved follows references to their
   declaration after the whole program is parsed (a reference's symbol points at the
   nearest enclosing declaration once scopes close). uses counts references so the
   mangler can spend the shortest names on the hottest bindings. mangled is the
   renamed code points the printer emits, or NULL to keep name. */
typedef struct {
    const Py_UCS4 *name;
    Py_ssize_t name_len;
    int32_t scope;      /* declaring scope id */
    int32_t scope_next; /* next symbol declared in the same scope, or -1 */
    uint8_t decl;       /* 0 var / 1 let / 2 const / 3 param / 4 function / 5 catch / 6 class */
    uint8_t read_before_init;
    uint8_t opens_function;
    uint8_t early;  /* a let, const or class reached where it may be uninitialized, which throws (9.1.1.1) */
    uint8_t pinned; /* kept as written: never renamed, dropped or inlined (the Annex B block-function case) */
    uint32_t uses;
    int32_t slot;       /* rename slot: bindings sharing a slot take the same short name */
    int32_t declr_prev; /* fits the pointer-alignment gap on 64-bit builds */
    Py_UCS4 *mangled;   /* assigned short name (owned), or NULL to keep the original */
    Py_ssize_t mangled_len;
    int32_t refs;
    int32_t writes;
    int32_t ref_node;
    int32_t ref_scope; /* common read scope, or -1 when reads span scopes */
    int32_t decl_node;
    int32_t declr_node;
    int32_t ref_prop; /* the `{ x }` property node when a read is a shorthand: the read doubles as
                         the key, so an inline must first give the property an explicit key */
    int32_t min_ref;  /* the lowest read node index: parse order is textual order, so a read below
                         the binding's own declarator index runs before it initializes */
    int32_t ref_stmt; /* the innermost expression, return or throw statement around ref_node, or -1;
                         with ref_scope it tells whether the one read sits directly in a given statement */
    /* the nearest function-scope binding of the same name this one shadows, or -1: the binding a `var` redeclaring
       a catch parameter declares */
    int32_t shadowed_var;
    /* Written by the analysis walk and read only for a function declaration it walked whose one read it saw, so
       jm_sym_new leaves them unset. */
    int32_t ref_depth; /* how deep, in analysis walk calls from the program root, ref_node sits */
    int32_t fn_depth;  /* a function declaration: how deep its node sits, */
    int32_t fn_height; /* how far below that its parameters and body reach, */
    int32_t fn_scope;  /* and its own scope */
} jm_sym;

/* A scope node in the lexical scope tree. kind distinguishes a function/block/catch/
   with scope (var hoisting stops at a function scope; with/eval poison renaming). */
typedef struct {
    int32_t parent;
    uint8_t kind;         /* 0 block / 1 function / 2 catch / 3 with */
    uint8_t poisoned;     /* a with or a direct eval makes renaming unsafe in this subtree */
    int32_t first_sym;    /* head of the chain of symbols declared here (jm_sym.scope == this) */
    int32_t first_child;  /* head of the child-scope list, for an O(scopes) tree walk */
    int32_t next_sibling; /* next scope with the same parent */
    int32_t sunk;         /* levels this pass's inlines moved the scope's function down, with all it holds */
    int32_t grown;        /* levels this pass's inlines added below nodes the scope holds */
    int32_t first_stmt;   /* a function scope's first body statement: nothing executes before it,
                             so a var literal declared there dominates every read (-1 elsewhere) */
    int32_t args_reads;   /* a function scope's free `arguments` reads, each one a read and a write of
                             every parameter */
    int32_t node;         /* a function scope's function node, else -1 */
} jm_scope;

/* What a fold pass learned about the function whose body is the node body: it changed nothing there (stamp names
   the fold call), at depth, with nothing below reaching deeper than reach. Keyed by the body, the mark follows the
   function when a rewrite copies its node into another slot, and never describes another function's. */
typedef struct {
    int32_t body; /* -1 for a free slot */
    int32_t stamp;
    int32_t depth;
    int32_t reach;
} jm_fold_mark;

/* The functions the last fold pass found unchanged, so the next one need not walk them again: an open-addressed table
   of cap (a power of two) slots keyed by body, count of them used. */
typedef struct {
    int32_t cap;
    int32_t count;
    jm_fold_mark slots[];
} jm_fold_marks;

/* A parsed program: the node arena, the symbol and scope tables, the root node, and
   the borrowed source. Owned by one minify call and freed with jm_program_free. */
typedef struct jm_program {
    jm_node *nodes;
    int32_t node_count;
    int32_t node_cap;
    int32_t root;

    jm_sym *syms;
    int32_t sym_count;
    int32_t sym_cap;

    jm_scope *scopes;
    int32_t scope_count;
    int32_t scope_cap;

    const Py_UCS4 *src;
    Py_ssize_t src_len;

    /* lexemes the fold pass synthesizes (a folded `1+2` -> `3`): the parser's nodes borrow the
       source, but a folded literal has no source span, so the program owns and frees these. */
    Py_UCS4 **owned;
    int32_t owned_count;
    int32_t owned_cap;

    /* license/banner comments kept through minification, in source order; the printer emits them as a
       leading block. Each borrows its source span (the source outlives the program), so only the array
       itself is owned. jm_comment_count is the committed count the parser copies from the lexer once the
       whole program is scanned, so a comment seen only on a backtracked branch never lands here. */
    jm_comment *comments;
    int32_t comment_count;
    int32_t comment_cap;

    jm_fold_marks *fold_marks; /* NULL until a fold pass marks a function */
    int32_t fold_stamp;        /* the running fold call's stamp, counted from 1 */

    uint8_t shadows_undefined; /* some binding is named `undefined`, so the fold pass must check each read */
    uint8_t never_undefined; /* a fold found no binding named `undefined`; no pass creates a binding, so none appears */
    uint8_t resolved;        /* every identifier carries its symbol from a with/eval-free resolution */
    uint8_t has_regex;       /* a regex literal was parsed: only then can a binding be initialized to one */
    /* How deep, in walk calls from the program root, a rewrite may leave the tree. The fold, mangle and print walks
       recurse once per level and are sized for the height the parser's nesting cap admits, but three rewrites turn
       something that cap never meters into height: the guard fold nests a statement list once per `if(c)return v;`,
       the logical-chain rotation joins sibling parenthesised groups into one spine, and the single-use function inline
       hangs a declaration's body under its read. Each stops growing the tree here, nine tenths of the parser's cap on
       the thread jm_parse ran on. */
    int32_t rewrite_limit;
    uintptr_t stack_floor;

    int failed;     /* sticky allocation failure: the minifier raises MemoryError instead of printing the tree */
    int *parse_err; /* the parser's error flag while jm_parse runs, else NULL: a failed node allocation stops the
                       parse the way a syntax error does, so no early-error walk follows a link into the sink */
} jm_program;

/* A block scopes its `let`/`const`/class/function declarations, so those keep their braces; a `var` or an ordinary
   statement does not, so a single one can shed the braces. */
static inline int jm_keeps_block_scope(const jm_program *prog, int32_t stmt) {
    int kind = prog->nodes[stmt].kind;
    return kind == JN_CLASS || kind == JN_FUNC || (kind == JN_VAR && prog->nodes[stmt].decl != 0);
}

enum { JM_NO_STATEMENT = -2 };

/* The statement a block prints braceless -- its single scope-free statement --, -1 when the braces stay (several
   statements, or one that needs the block scope), or JM_NO_STATEMENT when it holds none. */
static inline int32_t jm_block_single_stmt(const jm_program *prog, int32_t block) {
    int32_t only = -1;
    int count = 0;
    for (int32_t stmt = prog->nodes[block].a; stmt >= 0; stmt = prog->nodes[stmt].next) {
        if (prog->nodes[stmt].kind == JN_EMPTY) {
            continue;
        }
        only = stmt;
        if (++count > 1) {
            break;
        }
    }
    if (count == 0) {
        return JM_NO_STATEMENT;
    }
    return count == 1 && !jm_keeps_block_scope(prog, only) ? only : -1;
}

/* Overwrite node dst in place with a copy of src, keeping dst's sibling link and its JN_F_VALUE mark:
   the mark belongs to the slot, not to the expression that now fills it. */
static inline void jm_node_replace(jm_program *prog, int32_t dst, int32_t src) {
    int32_t next = prog->nodes[dst].next;
    uint32_t value = prog->nodes[dst].flags & JN_F_VALUE;
    prog->nodes[dst] = prog->nodes[src];
    prog->nodes[dst].next = next;
    prog->nodes[dst].flags = (uint16_t)((prog->nodes[dst].flags & ~JN_F_VALUE) | value);
}

/* Turn node idx into an empty statement in place, keeping its sibling link. Analysis treats JN_EMPTY as a leaf, so
   children left attached would keep symbol ids from an earlier pass that a later pass indexes its tables with. */
static inline void jm_node_empty(jm_program *prog, int32_t idx) {
    jm_node *node = &prog->nodes[idx];
    node->kind = JN_EMPTY;
    node->sym = -1;
    node->a = node->b = node->c = node->d = -1;
}

/* Copy len code points into a program-owned buffer (freed with the program) and return it, or NULL
   on allocation failure. Used by the fold pass for a literal it synthesizes. */
const Py_UCS4 *jm_program_own(jm_program *prog, const Py_UCS4 *buf, Py_ssize_t len);

/* For a fold that has just collapsed a subtree into a literal owned after upto, the buffers owned since mark and
   before upto belong to nodes the collapse unlinked; the ones from upto on stay owned. */
void jm_program_release(jm_program *prog, int32_t mark, int32_t upto);

/* The ECMA-262 §12.7 StringValue of an IdentifierName: src[0..len) with every `\uXXXX` / `\u{...}`
   escape decoded, so an escaped spelling binds and resolves as its plain form (`abc` == `abc`).
   The common escape-free name is returned as the borrowed source span (no copy); an escaped name is
   decoded into a program-owned buffer. *out_len receives the decoded length. Returns the source span
   unchanged on allocation failure (the binding may then miss-link, but nothing is corrupted), and NULL
   when an escape is malformed or names a code point an identifier cannot hold at that position. */
const Py_UCS4 *jm_ident_value(jm_program *prog, const Py_UCS4 *src, Py_ssize_t len, Py_ssize_t *out_len);

/* Decode a string literal (lexeme includes its surrounding quotes) to its ECMA-262 §12.9.4 String
   Value, writing the code points into out (capacity >= len is always enough: no escape expands) and
   returning the value length. A LineContinuation contributes nothing; a legacy octal, hex or unicode
   escape decodes to its code point. Returns -1 for a hex or unicode escape that is malformed or names
   a value past U+10FFFF: such a literal has no String Value. */
Py_ssize_t jm_str_decode(const Py_UCS4 *lexeme, Py_ssize_t len, Py_UCS4 *out);

/* Re-encode value[0..len) as the inner (quote-free) body of a string literal delimited by quote,
   writing into out (capacity >= 6*len is always enough) and returning the encoded length. Control
   code points take fixed-length escapes, so no variable-length octal escape can absorb a following
   digit; the delimiting quote and backslash are escaped. */
Py_ssize_t jm_str_encode(const Py_UCS4 *value, Py_ssize_t len, Py_UCS4 quote, Py_UCS4 *out);

/* Parse src[0..len) into a program. Returns NULL on a syntax error (a NUL-terminated
   message is written into errbuf, capacity errlen) or allocation failure (errbuf
   empty). The source must outlive the program (nodes borrow its code points). */
jm_program *jm_parse(const Py_UCS4 *src, Py_ssize_t len, int module, char *errbuf, size_t errlen);

void jm_program_free(jm_program *prog);

/* Resolve every identifier to its binding and rename local bindings to short names,
   in place (sets jm_sym.mangled, which the printer emits). Safe by construction: a
   binding is only renamed when its whole subtree is statically resolvable and the new
   name cannot capture a free name or shadow an enclosing binding that is referenced.
   An allocation failure sets prog->failed. */
/* Peephole-fold the AST into shorter equivalent forms (e.g. true -> !0) in place,
   before mangling. Value-exact; an allocation failure sets prog->failed. */
int jm_fold(jm_program *prog); /* 1 when any transform fired: the tree needs another look */

/* Fold again a tree the last jm_fold left at a fixpoint, after jm_fold_touch named every function a rewrite changed
   since: only those functions are walked. Returns 1 when any transform fired. */
int jm_fold_touched(jm_program *prog);

/* Note that a rewrite changed the statements of the function scope's function, or of the program when it is the
   global scope, and of every function around it. */
void jm_fold_touch(jm_program *prog, int32_t scope);

/* Note that a rewrite changed the function at func, whose own enclosing functions the caller notes as well. */
void jm_fold_touch_function(jm_program *prog, int32_t func);

/* The resolution of a settled tree, which jm_mangle reuses instead of resolving the tree again. */
typedef struct jm_analysis jm_analysis;

/* Run one compression pass: resolve every binding, then drop dead ones, inline single-use values, and
   collapse assignment temporaries. Returns 1 if the tree changed (run again), 0 at a fixpoint, -1 when
   with/eval or an allocation makes it unusable. Interleave with jm_fold until it returns <= 0. A 2 means only the
   declarator rewrites changed the tree, in ways that leave the resolution exact for every pass: it is a fixpoint
   once jm_fold_touched finds nothing to fold. A fixpoint or a 2 sets settled to the resolution the pass ran on, which
   jm_mangle takes over; otherwise settled is NULL. */
int jm_compress(jm_program *prog, jm_analysis **settled);

void jm_analysis_free(jm_analysis *analysis);

/* Assign names over the resolution settled, or over a fresh one when settled is NULL. */
void jm_mangle(jm_program *prog, jm_analysis *settled);

/* Append a scope (parent, kind 0 block / 1 function / 2 catch / 3 with) or a symbol
   declared in scope; return the index, or -1 on OOM. Used by the mangler. */
int32_t jm_scope_new(jm_program *prog, int32_t parent, uint8_t kind);
int32_t jm_sym_new(jm_program *prog, const Py_UCS4 *name, Py_ssize_t name_len, int32_t scope, uint8_t decl);

/* A program with an empty node arena that already holds the spare sink slot, or NULL on allocation failure. */
jm_program *jm_program_new(Py_ssize_t source_len);

/* Append a node of the given kind and return its index. All fields but kind are zeroed except
   a/b/c/d/next/sym which are set to -1. On allocation failure it sets prog->failed. During a parse it then returns
   the sink, a spare slot past the live nodes that the parser writes as if it were new, so no parser site checks;
   outside a parse it returns -1. */
int32_t jm_node_new(jm_program *prog, jm_kind kind);

/* Render the AST as a canonical S-expression (code points; *out_len receives the
   length), the form the parser tests diff against. PyMem-allocated; NULL on OOM. */
Py_UCS4 *jm_dump(const jm_program *prog, Py_ssize_t *out_len);

/* Print the program as minified code into a freshly PyMem-allocated buffer
   (*out_len receives the length). NULL on OOM. Phase 3: whitespace/semicolons. */
Py_UCS4 *jm_print(jm_program *prog, Py_ssize_t *out_len);
/* The shortest spelling of a JN_NUM, as the printer writes it; see printer.c. */
#define JM_NUMBER_SPELL_MAX 64
Py_ssize_t jm_number_spell(const jm_node *node, Py_UCS4 *buf);

#endif /* TURBOHTML_SERIALIZE_JS_INTERNAL_H */
