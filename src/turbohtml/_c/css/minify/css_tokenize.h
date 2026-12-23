#ifndef TURBOHTML_CSS_TOKENIZE_H
#define TURBOHTML_CSS_TOKENIZE_H

#include "core/vec.h"

/* clang and gcc expose __builtin_{mul,add}_overflow, but MSVC does not on every target (notably arm64), so the calc
   engine routes its checked 64-bit arithmetic through these. The product's high word, from the __mulh intrinsic MSVC
   ships for x64 and arm64, must sign-extend the low word for a 64x64 multiply not to overflow; a signed addition
   overflows when both operands share a sign the result does not. */
#if defined(_MSC_VER)
#include <intrin.h>
static inline int css_mul_overflow(long long left, long long right, long long *out) {
    long long high = __mulh(left, right);
    *out = (long long)((unsigned long long)left * (unsigned long long)right);
    return high != (*out >> 63);
}
static inline int css_add_overflow(long long left, long long right, long long *out) {
    *out = (long long)((unsigned long long)left + (unsigned long long)right);
    return ((left ^ *out) & (right ^ *out)) < 0;
}
#else
static inline int css_mul_overflow(long long left, long long right, long long *out) {
    return __builtin_mul_overflow(left, right, out);
}
static inline int css_add_overflow(long long left, long long right, long long *out) {
    return __builtin_add_overflow(left, right, out);
}
#endif

#if defined(_MSC_VER)
static inline int css_ctz64(uint64_t value) {
    unsigned long index;
    _BitScanForward64(&index, value);
    return (int)index;
}
#else
#define css_ctz64(value) __builtin_ctzll(value)
#endif

/* Scanning an identifier is the tokenizer's hottest loop, so its common run -- ASCII letters, digits, '-' and '_' with
   no escape or non-ASCII byte -- advances sixteen bytes per step on NEON/SSE2 (a scalar byte loop elsewhere). The
   caller resumes scalar handling at the first byte the fast run rejects (a '\' escape, a non-ASCII byte, or a stop
   character), so the result is byte-identical to a pure scalar scan; only the plain stretch is skipped faster. */
#if !defined(TH_FORCE_SCALAR) && (defined(__aarch64__) || defined(_M_ARM64))
#include <arm_neon.h>
#define CSS_IDENT_SIMD 1
static inline uint64_t css_ident_stop_mask(const unsigned char *p) {
    uint8x16_t bytes = vld1q_u8(p);
    uint8x16_t plain = vorrq_u8(vorrq_u8(vandq_u8(vcgeq_u8(bytes, vdupq_n_u8('0')), vcleq_u8(bytes, vdupq_n_u8('9'))),
                                         vandq_u8(vcgeq_u8(bytes, vdupq_n_u8('A')), vcleq_u8(bytes, vdupq_n_u8('Z')))),
                                vorrq_u8(vandq_u8(vcgeq_u8(bytes, vdupq_n_u8('a')), vcleq_u8(bytes, vdupq_n_u8('z'))),
                                         vorrq_u8(vceqq_u8(bytes, vdupq_n_u8('-')), vceqq_u8(bytes, vdupq_n_u8('_')))));
    uint8x16_t stop = vmvnq_u8(plain);
    return vget_lane_u64(vreinterpret_u64_u8(vshrn_n_u16(vreinterpretq_u16_u8(stop), 4)), 0);
}
#define CSS_IDENT_STOP_INDEX(mask) (css_ctz64(mask) >> 2)
#elif !defined(TH_FORCE_SCALAR) && (defined(__SSE2__) || defined(_M_X64))
#include <emmintrin.h>
#define CSS_IDENT_SIMD 1
static inline uint64_t css_ident_stop_mask(const unsigned char *p) {
    __m128i bytes = _mm_loadu_si128((const __m128i *)p);
    __m128i digit =
        _mm_and_si128(_mm_cmpgt_epi8(bytes, _mm_set1_epi8('0' - 1)), _mm_cmplt_epi8(bytes, _mm_set1_epi8('9' + 1)));
    __m128i upper =
        _mm_and_si128(_mm_cmpgt_epi8(bytes, _mm_set1_epi8('A' - 1)), _mm_cmplt_epi8(bytes, _mm_set1_epi8('Z' + 1)));
    __m128i lower =
        _mm_and_si128(_mm_cmpgt_epi8(bytes, _mm_set1_epi8('a' - 1)), _mm_cmplt_epi8(bytes, _mm_set1_epi8('z' + 1)));
    __m128i punct = _mm_or_si128(_mm_cmpeq_epi8(bytes, _mm_set1_epi8('-')), _mm_cmpeq_epi8(bytes, _mm_set1_epi8('_')));
    __m128i plain = _mm_or_si128(_mm_or_si128(digit, upper), _mm_or_si128(lower, punct));
    return (~(uint64_t)(unsigned int)_mm_movemask_epi8(plain)) & 0xFFFFULL;
}
#define CSS_IDENT_STOP_INDEX(mask) css_ctz64(mask)
#endif

/* The count of leading plain-identifier bytes (ASCII alnum, '-', '_') in [p, p+avail). */
static inline Py_ssize_t css_ident_plain_run(const unsigned char *p, Py_ssize_t avail) {
    Py_ssize_t index = 0;
#if defined(CSS_IDENT_SIMD)
    for (; index + 16 <= avail; index += 16) {
        uint64_t stop = css_ident_stop_mask(p + index);
        if (stop != 0) {
            return index + (Py_ssize_t)CSS_IDENT_STOP_INDEX(stop);
        }
    }
#endif
    while (index < avail) {
        unsigned char c = p[index];
        if (!((c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '-' || c == '_')) {
            break;
        }
        index++;
    }
    return index;
}

/* The engine works on the input's UTF-8 bytes, one byte per code unit. CSS structure is pure ASCII, so a non-ASCII
   byte (>= 0x80) only ever appears inside a string, comment, url or identifier, where it is copied through verbatim;
   the minified bytes are valid UTF-8 that the binding decodes back to a str. Bytes mean four times less memory traffic
   than 4-byte code points and no widening, and -- unlike dispatching on the str's storage kind -- this path is taken
   even when one stray em-dash or bullet in a comment would otherwise make the whole str 2-byte. */
typedef unsigned char css_char;

/* The engine routes every allocation through these so the core compiles two ways: in the extension they are the
   PyMem (pymalloc) allocator, identical codegen to calling it directly; under -DCSS_MINIFY_STANDALONE they are libc
   malloc so the pure-C harness runs with no interpreter, no suppressions and no libpython. The selection is a
   compile-time macro, so there is no runtime indirection. */
#ifdef CSS_MINIFY_STANDALONE
#define css_malloc(size) malloc(size)
#define css_calloc(count, size) calloc(count, size)
#define css_realloc(ptr, size) realloc((ptr), (size))
#define css_free(ptr) free(ptr)
#else
#define css_malloc(size) PyMem_Malloc(size)
#define css_calloc(count, size) PyMem_Calloc(count, size)
#define css_realloc(ptr, size) PyMem_Realloc((ptr), (size))
#define css_free(ptr) PyMem_Free(ptr)
#endif

/* Keeps a helper's locals out of a recursive caller's frame, where inlining multiplies them by the nesting depth. */
#if defined(_MSC_VER)
#define CSS_NOINLINE __declspec(noinline)
#elif defined(__GNUC__) || defined(__clang__)
#define CSS_NOINLINE __attribute__((noinline))
#else
#define CSS_NOINLINE
#endif

/* A growable code-point buffer, the engine's only output sink. It mirrors the shared serializer sbuf but routes its
   allocation through css_realloc so the core stays allocator-agnostic without touching shared infrastructure. Every
   buffer and vector of one call points oom at that call's single flag: a failed growth anywhere sets it, the entry
   point reports it, and readers of the pool check it before trusting an offset. */
typedef struct {
    css_char *data;
    Py_ssize_t len;
    Py_ssize_t cap;
    int *oom;
} css_buf;

/* Grows the buffer to hold extra more code points, doubling so a run of appends stays amortized O(1). Out of line:
   inlined, the growth would be copied into every cbuf_reserve caller, and the fast path is the one that runs. A failed
   growth sets the call's oom flag and leaves the buffer as it was. */
static CSS_NOINLINE int cbuf_grow(css_buf *buffer, Py_ssize_t extra) {
    size_t cap;
    size_t bytes;
    int grew = th_grow_cap((size_t)(buffer->len + extra), (size_t)buffer->cap, 256, sizeof(css_char), &cap, &bytes);
    if (!grew || cap > PTRDIFF_MAX) { /* GCOVR_EXCL_BR_LINE: a one-byte buffer past 2 GiB needs a 32-bit build */
        *buffer->oom = 1;             /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        return 0;                     /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
    }
    css_char *grown = css_realloc(buffer->data, bytes);
    if (grown == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        *buffer->oom = 1; /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
        return 0;         /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    buffer->data = grown;
    buffer->cap = (Py_ssize_t)cap;
    return 1;
}

/* Whether extra more code points fit, growing the buffer when they do not. */
static inline int cbuf_reserve(css_buf *buffer, Py_ssize_t extra) {
    if (buffer->len + extra <= buffer->cap) {
        return 1;
    }
    return cbuf_grow(buffer, extra);
}

static inline void cbuf_putc(css_buf *buffer, css_char character) {
    if (!cbuf_reserve(buffer, 1)) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;                     /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    buffer->data[buffer->len++] = character;
}

static inline void cbuf_put_run(css_buf *buffer, const css_char *text, Py_ssize_t len) {
    /* an empty run carries a NULL text pointer, and memcpy declares its source non-null even for 0; `<=` rather than
       `==` keeps gcc's -Wstringop-overflow from reading the negative range as a 2^63 byte copy */
    if (len <= 0) {
        return;
    }
    if (!cbuf_reserve(buffer, len)) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;                       /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    memcpy(buffer->data + buffer->len, text, (size_t)len * sizeof(css_char));
    buffer->len += len;
}

static inline void cbuf_puts(css_buf *buffer, const char *text) {
    Py_ssize_t len = (Py_ssize_t)strlen(text);
    if (!cbuf_reserve(buffer, len)) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;                       /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    memcpy(buffer->data + buffer->len, text, (size_t)len);
    buffer->len += len;
}

static inline void cbuf_free(css_buf *buffer) {
    css_free(buffer->data);
}

typedef enum {
    CSS_WS,
    CSS_COMMENT,
    CSS_CDO,
    CSS_STR,
    CSS_AT,
    CSS_HASH,
    CSS_NUM,
    CSS_URANGE,
    CSS_URL,
    CSS_IDENT,
    CSS_DELIM,
    CSS_BAD,
} css_kind;

/* A token points into the source buffer (zero-copy). For CSS_NUM, text is the numeric part and unit the dimension;
   for CSS_DELIM, delim is the single character. CSS_BAD is a string a newline cut short (a <bad-string-token>, CSS
   Syntax 3 §4.3.5) or a `\` a newline follows (no escape, §4.3.8), whose text keeps that newline, so printing it
   verbatim leaves it bad instead of letting the string run on to the next quote or the `\` escape what comes next; or
   an unquoted url() holding a quote (a <bad-url-token>, §4.3.6). */
typedef struct {
    const css_char *text;
    Py_ssize_t text_len;
    Py_ssize_t unit_len;
    css_kind kind;
    css_char delim;
} css_token;

/* A bang comment the tokenizer replaced with a placeholder token. The parser writes each one exactly once, after the
   rule-list step holding its token, so no construct the minifier drops takes its banner with it. */
typedef struct {
    Py_ssize_t index;
    const css_char *text;
    Py_ssize_t text_len;
    int done;
} css_bang;

typedef struct {
    css_token *items;
    Py_ssize_t len;
    Py_ssize_t cap;
    int *oom;
    const css_char *source;
    Py_ssize_t source_len;
    int depth;   /* parser recursion depth, kept on the vector every parser holds to avoid a thread-local lookup */
    int bad;     /* whether any token is CSS_BAD, so valid input skips the per-declaration scan for one */
    int escaped; /* whether a name holds an escape, so input without one skips css_spell_names */
    int escapes; /* whether output can end in an escape, so input that cannot skips every check for one */
    css_bang *bangs;
    Py_ssize_t bang_len;
    Py_ssize_t bang_cap;
    /* closers[index], once set above zero, is css_match_paren's answer for the `(` at index with the whole vector to
       scan; NULL until a call first meets a nested `(`, as a value without nested functions never asks twice. */
    Py_ssize_t *closers;
    struct calc_result **calcs;
} token_vec;

enum { CSS_INVALID_SPAN = -1 };

/* The text every bang comment token points at. An empty comment spells nothing, so the placeholder keeps the token
   boundaries the bang comment made. */
static const css_char css_bang_placeholder[4] = {'/', '*', '*', '/'};
static const css_char css_end_tag_space = ' ';

static int css_is_bang(const css_token *token) {
    return token->kind == CSS_COMMENT && token->text == css_bang_placeholder;
}

static int css_is_synthetic(const css_token *token) {
    return css_is_bang(token) || token->text == &css_end_tag_space;
}

/* The position in vec->bangs of the first bang comment whose token index is at least index. */
static Py_ssize_t css_bang_first(const token_vec *vec, Py_ssize_t index) {
    Py_ssize_t low = 0;
    Py_ssize_t high = vec->bang_len;
    while (low < high) {
        Py_ssize_t mid = low + (high - low) / 2;
        if (vec->bangs[mid].index < index) {
            low = mid + 1;
        } else {
            high = mid;
        }
    }
    return low;
}

/* The source end of the raw span tokens [start, end) copy. A bang comment token points at the placeholder, not the
   source, so the span ends at its last token that is not one, and the bangs it holds are marked written: the copy
   writes them where they stand. A bang at the end is left to the step's hoist, which writes it once after the step. */
static const css_char *css_raw_end(token_vec *vec, Py_ssize_t start, Py_ssize_t end, const css_char *copy_start) {
    Py_ssize_t last = end - 1;
    while (last > start && css_is_synthetic(&vec->items[last])) {
        last--;
    }
    for (Py_ssize_t index = css_bang_first(vec, start); index < vec->bang_len && vec->bangs[index].index < last;
         index++) {
        vec->bangs[index].done = 1;
    }
    const css_token *token = &vec->items[last];
    const uintptr_t token_start = (uintptr_t)token->text;
    const uintptr_t raw_end = token_start + (size_t)token->text_len + (size_t)token->unit_len;
    const uintptr_t source = (uintptr_t)vec->source;
    const uintptr_t first = (uintptr_t)copy_start;
    if (token_start < source || first < source ||                        /* GCOVR_EXCL_BR_LINE: invalid token vectors */
        raw_end < token_start ||                                         /* GCOVR_EXCL_BR_LINE: invalid token vectors */
        raw_end < first || raw_end - source > (size_t)vec->source_len) { /* GCOVR_EXCL_BR_LINE: invalid token vectors */
        *vec->oom = CSS_INVALID_SPAN; /* GCOVR_EXCL_LINE: malformed token vectors cannot come from CSS input */
        return copy_start;            /* GCOVR_EXCL_LINE: reject the copy before it reads outside the source */
    }
    return token->text + token->text_len + token->unit_len;
}

/* Write the bang comment at token index where it stands, as raw text of a step, which marks it written. */
static void css_put_bang(css_buf *out, token_vec *vec, Py_ssize_t index) {
    css_bang *bang = &vec->bangs[css_bang_first(vec, index)];
    cbuf_put_run(out, bang->text, bang->text_len);
    bang->done = 1;
}

static void css_token_vec_free(token_vec *vec) {
    if (vec->calcs != NULL) {
        for (Py_ssize_t index = 0; index < vec->len; index++) {
            css_free(vec->calcs[index]);
        }
        css_free(vec->calcs);
    }
    css_free(vec->items);
    css_free(vec->bangs);
    css_free(vec->closers);
}

/* Untrusted nesting drives the parsers into C recursion. 100 sits between rust-cssparser's 75 and WebKit's 128. On
   s390x, where every frame carries a 160-byte register save area, a level of the costliest shape, nested calc() groups,
   takes about 730 bytes with gcc -O3, so the deepest input leaves a third of a 128 KiB thread free. */
#define CSS_MAX_NESTING TH_DEPTH_LIMIT(100)

static inline int css_nesting_enter(token_vec *vec) {
    if (vec->depth >= CSS_MAX_NESTING) {
        return 0;
    }
    vec->depth++;
    return 1;
}

static inline void css_nesting_leave(token_vec *vec) {
    vec->depth--;
}

/* Keep hot helpers inline when additional callers would make the compiler outline them. The coverage build compiles at
   -O0, where an inlined copy lands in every call site and gcc counts its branches once per copy, so a debug build keeps
   one copy, as TH_HOT does in encoding/decode.h. */
#if defined(_MSC_VER)
#define CSS_FORCEINLINE __forceinline
#elif defined(__OPTIMIZE__)
#define CSS_FORCEINLINE inline __attribute__((always_inline))
#else
#define CSS_FORCEINLINE inline
#endif

/* The growth path of token_vec_push, kept out of line so the push inlines into the tokenizer's hot loop. */
static CSS_NOINLINE int token_vec_grow(token_vec *vec) {
    size_t cap;
    size_t bytes;
    int grew = th_grow_cap((size_t)(vec->len + 1), (size_t)vec->cap, 64, sizeof(css_token), &cap, &bytes);
    if (!grew) {       /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
        *vec->oom = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        return 0;      /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
    }
    css_token *grown = css_realloc(vec->items, bytes);
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        *vec->oom = 1;   /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
        return 0;        /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    vec->items = grown;
    vec->cap = (Py_ssize_t)cap;
    return 1;
}

static CSS_FORCEINLINE void token_vec_push(token_vec *vec, css_token token) {
    if (vec->len == vec->cap && !token_vec_grow(vec)) { /* GCOVR_EXCL_BR_LINE: allocation failure only */
        return;                                         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    vec->items[vec->len++] = token;
}

/* Record the bang comment about to be pushed as the next token. Out of line: only a bang comment reaches it. */
CSS_NOINLINE static void css_bang_push(token_vec *vec, const css_char *text, Py_ssize_t text_len) {
    if (vec->bang_len == vec->bang_cap) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)vec->bang_len + 1, (size_t)vec->bang_cap, 8, sizeof(css_bang), &cap, &bytes);
        if (!grew) {       /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            *vec->oom = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return;        /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        css_bang *grown = css_realloc(vec->bangs, bytes);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            *vec->oom = 1;   /* GCOVR_EXCL_LINE: allocation-failure path */
            return;          /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        vec->bangs = grown;
        vec->bang_cap = (Py_ssize_t)cap;
    }
    vec->bangs[vec->bang_len++] = (css_bang){vec->len, text, text_len, 0};
}

/* Character-class bitmask over the 7-bit ASCII range, the rcssmin trick: the hot tokenizer classifiers become a single
   indexed load + mask rather than a chain of range comparisons. A code point >= 0x80 is handled by the callers. */
#define CSS_CM_WS 1
#define CSS_CM_DIGIT 2
#define CSS_CM_IDENT 4
#define CSS_CM_HEX 8

static const unsigned char css_charmask[128] = {
    4,  0,  0,  0,  0,  0,  0,  0,  0,  1,  1, 0, 1, 1, 0, 0, /* 0x00: NUL reads as U+FFFD, \t \n \f \r */
    0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0, 0, 0, 0, 0, 0, /* 0x10 */
    1,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0, 0, 0, 4, 0, 0, /* 0x20: space, '-' */
    14, 14, 14, 14, 14, 14, 14, 14, 14, 14, 0, 0, 0, 0, 0, 0, /* 0x30: 0-9 */
    0,  12, 12, 12, 12, 12, 12, 4,  4,  4,  4, 4, 4, 4, 4, 4, /* 0x40: A-F, G-O */
    4,  4,  4,  4,  4,  4,  4,  4,  4,  4,  4, 0, 4, 0, 0, 4, /* 0x50: P-Z, '\\', '_' */
    0,  12, 12, 12, 12, 12, 12, 4,  4,  4,  4, 4, 4, 4, 4, 4, /* 0x60: a-f, g-o */
    4,  4,  4,  4,  4,  4,  4,  4,  4,  4,  4, 0, 0, 0, 0, 0, /* 0x70: p-z */
};

/* What ends the plain run of a quoted string or url argument: a quote, the `\` of an escape, or a newline, which cuts
   the string short as a <bad-string-token> (CSS Syntax 3 §4.3.5). One load per byte keeps the plain run to one test. */
enum { CSS_QUOTED_PLAIN, CSS_QUOTED_QUOTE, CSS_QUOTED_ESCAPE, CSS_QUOTED_NEWLINE };

static const unsigned char css_quoted_stop[256] = {
    ['"'] = CSS_QUOTED_QUOTE,    ['\''] = CSS_QUOTED_QUOTE,   ['\\'] = CSS_QUOTED_ESCAPE,
    ['\n'] = CSS_QUOTED_NEWLINE, ['\r'] = CSS_QUOTED_NEWLINE, ['\f'] = CSS_QUOTED_NEWLINE,
};

static inline int css_is_ws(css_char character) {
    return character < 128 && (css_charmask[character] & CSS_CM_WS);
}

static inline css_char css_lower(css_char character) {
    return (character >= 'A' && character <= 'Z') ? character + 32 : character;
}

static inline int css_is_digit(css_char character) {
    return character < 128 && (css_charmask[character] & CSS_CM_DIGIT);
}

/* An identifier code point: alphanumeric, -, _, backslash escape, or any non-ASCII. */
static inline int css_is_ident(css_char character) {
    return character >= 0x80 || (css_charmask[character] & CSS_CM_IDENT);
}

static inline int css_is_hex(css_char character) {
    return character < 128 && (css_charmask[character] & CSS_CM_HEX);
}

/* Whether text starting with next, written straight after output ending in last, tokenizes differently from the two
   tokens apart (CSS Syntax 3 §9.1): name code points extend an identifier, number, hash or at-keyword, a lone `#`,
   `@` or `-` becomes part of a name, `.`, `+` or `-` becomes part of a number, a number takes a following `%`, `/`
   opens a comment before `*`, and an identifier becomes a function before `(`. A removed comment or whitespace has
   to leave a separator between such a pair. */
static int css_would_merge(css_char last, int last_is_ident, const css_char *next, Py_ssize_t next_len) {
    css_char first = next[0];
    int fraction =
        first == '.' && next_len > 1; /* a token of two or more code points that opens with `.` is a number */
    /* an ident token extends over a following name code point even when its own last byte is not one, which happens
       when it ends in an escaped delimiter (`\!` ends in `!`): `\!` then `U` reads as the single ident `\!U` */
    if ((css_is_ident(last) || last_is_ident) && (css_is_ident(first) || (first == '(' && last_is_ident))) {
        return 1;
    }
    switch (last) {
    case '#':
    case '@':
        return css_is_ident(first);
    case '.':
        return css_is_digit(first);
    case '+':
        return css_is_digit(first) || fraction;
    case '-': /* a digit or name code point after `-` already merged above */
        return fraction;
    case '/':
        return first == '*';
    default:
        return !last_is_ident && css_is_digit(last) && (first == '%' || fraction);
    }
}

/* Whether text[pos..] begins a numeric token: a digit, a dot before a digit, or a sign before either. */
static CSS_FORCEINLINE int css_starts_number(const css_char *text, Py_ssize_t pos, Py_ssize_t length) {
    css_char character = text[pos];
    if (css_is_digit(character)) {
        return 1;
    }
    if (character == '.' && pos + 1 < length && css_is_digit(text[pos + 1])) {
        return 1;
    }
    if ((character == '+' || character == '-') && pos + 1 < length) {
        css_char following = text[pos + 1];
        if (css_is_digit(following)) {
            return 1;
        }
        if (following == '.' && pos + 2 < length && css_is_digit(text[pos + 2])) {
            return 1;
        }
    }
    return 0;
}

static CSS_FORCEINLINE Py_ssize_t css_scan_number(const css_char *text, Py_ssize_t pos, Py_ssize_t length) {
    /* callers pass a numeric token, so its optional sign and first digit/dot need no bounds check */
    Py_ssize_t scan = pos;
    if (text[scan] == '+' || text[scan] == '-') {
        scan++;
    }
    if (text[scan] == '.') {
        scan++;
        while (scan < length && css_is_digit(text[scan])) {
            scan++;
        }
    } else {
        scan++;
        while (scan < length && css_is_digit(text[scan])) {
            scan++;
        }
        if (scan < length && text[scan] == '.' && scan + 1 < length && css_is_digit(text[scan + 1])) {
            scan++;
            while (scan < length && css_is_digit(text[scan])) {
                scan++;
            }
        }
    }
    if (scan < length && (text[scan] == 'e' || text[scan] == 'E')) {
        Py_ssize_t exp = scan + 1;
        if (exp < length && (text[exp] == '+' || text[exp] == '-')) {
            exp++;
        }
        if (exp < length && css_is_digit(text[exp])) {
            exp++;
            while (exp < length && css_is_digit(text[exp])) {
                exp++;
            }
            scan = exp;
        }
    }
    return scan;
}

/* Whether source[pos..], a byte the caller has read, starts an ident sequence (CSS Syntax 3 §4.3.9): a letter, `_`,
   `-`, non-ASCII byte or valid escape (a `\` before anything but a newline or the end), optionally after one `-`. */
static inline int css_starts_ident(const css_char *source, Py_ssize_t pos, Py_ssize_t length) {
    pos += source[pos] == '-';
    if (pos >= length || !css_is_ident(source[pos]) || css_is_digit(source[pos])) {
        return 0;
    }
    if (source[pos] != '\\') {
        return 1;
    }
    return pos + 1 < length && source[pos + 1] != '\n' && source[pos + 1] != '\r' && source[pos + 1] != '\f';
}

/* The end of the escape whose `\` sits at pos (CSS Syntax 3 §4.3.7): a hex escape takes up to six hex digits and one
   whitespace after them, a CRLF counting as one (§3.3); any other escape takes the byte after the `\`. Out of line,
   which keeps it off the identifier scan. */
CSS_NOINLINE static Py_ssize_t css_scan_escape(const css_char *source, Py_ssize_t pos, Py_ssize_t length) {
    Py_ssize_t scan = pos + 1;
    if (scan == length || !css_is_hex(source[scan])) {
        return scan + (scan < length);
    }
    Py_ssize_t limit = scan + 6 < length ? scan + 6 : length;
    while (scan < limit && css_is_hex(source[scan])) {
        scan++;
    }
    if (scan < length && css_is_ws(source[scan])) {
        scan += source[scan] == '\r' && scan + 1 < length && source[scan + 1] == '\n' ? 2 : 1;
    }
    return scan;
}

/* The end of what the `\` at pos opens inside a quoted string (CSS Syntax 3 §4.3.5): a line continuation, a CRLF
   counting as one newline (§3.3), or else an escape. A hex escape takes the whitespace after it, so a newline there
   belongs to the escape and does not cut the string short. */
static inline Py_ssize_t css_scan_quoted_escape(const css_char *source, Py_ssize_t pos, Py_ssize_t length) {
    if (pos + 2 < length && source[pos + 1] == '\r' && source[pos + 2] == '\n') {
        return pos + 3;
    }
    if (pos + 1 < length && !css_is_hex(source[pos + 1])) {
        return pos + 2;
    }
    return css_scan_escape(source, pos, length);
}

/* Whether source[pos], a byte the caller has read, is a `\` before a newline. That pair is no escape (CSS Syntax 3
   §4.3.8), so the `\` ends a name and is a delimiter, and a new token starts after the newline. */
static inline int css_is_bad_escape(const css_char *source, Py_ssize_t pos, Py_ssize_t length) {
    return source[pos] == '\\' && pos + 1 < length && css_quoted_stop[source[pos + 1]] == CSS_QUOTED_NEWLINE;
}

/* The end of the ident sequence at scan (CSS Syntax 3 §4.3.12): the plain run, then an escape or a non-ASCII byte,
   repeated. An escape sets *escaped, and a `\` before a newline, which is none, ends the sequence. */
static inline Py_ssize_t css_scan_ident(const css_char *source, Py_ssize_t scan, Py_ssize_t length, int *escaped) {
    for (;;) {
        scan += css_ident_plain_run(source + scan, length - scan);
        if (scan >= length || !css_is_ident(source[scan]) || css_is_bad_escape(source, scan, length)) {
            return scan;
        }
        if (source[scan] == '\\') {
            *escaped = 1;
            scan = css_scan_escape(source, scan, length);
        } else {
            scan++;
        }
    }
}

static int css_is_url_name(const css_char *source, Py_ssize_t start, Py_ssize_t end) {
    static const css_char url[] = {'u', 'r', 'l'};
    int letters = 0;
    for (Py_ssize_t index = start; index < end; letters++) {
        if (letters == 3) {
            return 0;
        }
        uint32_t value = source[index++];
        if (value == '\\') {
            if (index == end) { /* GCOVR_EXCL_BR_LINE: a trailing escape cannot precede a function opener */
                return 0;       /* GCOVR_EXCL_LINE: tokenizer keeps the escaped character in the name */
            }
            value = source[index++];
            if (css_is_hex(value)) {
                value = 0;
                int digits = 0;
                index--;
                while (index < end && digits < 6 && css_is_hex(source[index])) {
                    css_char hex = source[index++];
                    value = value * 16 + (hex <= '9' ? (uint32_t)(hex - '0') : (uint32_t)((hex | 0x20) - 'a' + 10));
                    digits++;
                }
                if (index < end && css_is_ws(source[index])) {
                    /* GCOVR_EXCL_BR_START: an ident ending at CR cannot be a URL function name */
                    index += source[index] == '\r' && index + 1 < end && source[index + 1] == '\n' ? 2 : 1;
                    /* GCOVR_EXCL_BR_STOP */
                }
            }
        }
        if (value > 0x7F || css_lower((css_char)value) != url[letters]) {
            return 0;
        }
    }
    return letters == 3;
}

/* The end of a unit whose ASCII letters run from after_number to scan, where an ident code point stops them: the rest
   of the ident sequence, if the letters began one or the unit starts one here. Out of line, which keeps it off the
   tokenizer's loop. */
CSS_NOINLINE static Py_ssize_t css_scan_unit(const css_char *source, Py_ssize_t after_number, Py_ssize_t scan,
                                             Py_ssize_t length, int *escaped) {
    if (scan > after_number || css_starts_ident(source, scan, length)) {
        return css_scan_ident(source, scan, length, escaped);
    }
    return scan;
}

/* Whether a token in [start, end) is CSS_BAD. No declaration value or selector admits one, so the grammar drops what
   holds it. Out of line: only input with a bad token reaches it. */
CSS_NOINLINE static int css_holds_bad(const token_vec *vec, Py_ssize_t start, Py_ssize_t end) {
    for (Py_ssize_t index = start; index < end; index++) {
        if (vec->items[index].kind == CSS_BAD) {
            return 1;
        }
    }
    return 0;
}

/* Whether a token in [start, end) is a string cut short or a bad url, the CSS_BAD tokens that are not the `\` before a
   newline. That `\` is a delimiter, which a custom property's value admits (CSS Variables 1 §2); a bad string or bad
   url is admitted nowhere. Out of line as css_holds_bad is. */
CSS_NOINLINE static int css_holds_cut(const token_vec *vec, Py_ssize_t start, Py_ssize_t end) {
    for (Py_ssize_t index = start; index < end; index++) {
        if (vec->items[index].kind == CSS_BAD && vec->items[index].text[0] != '\\') {
            return 1;
        }
    }
    return 0;
}

/* The end of the unicode-range that opens at the `u` at pos, or 0 when there is none. CSS Syntax 3 has no such token,
   so a range is one token only where the text after it does not merge with it: otherwise the renderer spaces the two
   apart and splits a name. Only a name code point, `%` or `.` can merge with a range end, so the common `,` after a
   range skips the check. The next text is passed two code points long when a number starts there, so a `.` before a
   digit merges as the start of `.5`. */
static inline Py_ssize_t css_scan_urange(const css_char *source, Py_ssize_t pos, Py_ssize_t length) {
    if (pos + 2 >= length || source[pos + 1] != '+' || !(css_is_hex(source[pos + 2]) || source[pos + 2] == '?')) {
        return 0;
    }
    Py_ssize_t scan = pos + 2;
    Py_ssize_t digits = 0;
    while (scan < length && digits < 6 && css_is_hex(source[scan])) {
        scan++;
        digits++;
    }
    int wildcard = 0;
    while (scan < length && digits < 6 && source[scan] == '?') {
        scan++;
        digits++;
        wildcard = 1;
    }
    if (!wildcard && scan < length && source[scan] == '-') {
        scan++;
        digits = 0;
        while (scan < length && digits < 6 && css_is_hex(source[scan])) {
            scan++;
            digits++;
        }
    }
    if (scan < length && (css_is_ident(source[scan]) || source[scan] == '%' || source[scan] == '.') &&
        css_would_merge(source[scan - 1], 0, &source[scan], 1 + css_starts_number(source, scan, length))) {
        return 0;
    }
    return scan;
}

/* Whether the url( with this body reads a string: a quote opens the body, past its whitespace. That url( is a function
   token and the string its first argument (CSS Syntax 3 §4.3.4); any other body is a url-token (§4.3.6), in which a
   quote opens nothing. */
static inline int css_url_quoted(const css_char *body, Py_ssize_t len) {
    Py_ssize_t pos = 0;
    while (pos < len && css_is_ws(body[pos])) {
        pos++;
    }
    return pos < len && (body[pos] == '"' || body[pos] == '\'');
}

/* The end of the url( whose body starts at body, or -1 when its arguments tokenize one by one.
   A quoted url( is a function, so its arguments are ordinary tokens. It stays one token while the `)` that ends it is
   in plain sight: past the string, which may hold a `)` of its own (a data URI's SVG transform="rotate(45)"), and past
   the whitespace, comments and <url-modifier> identifiers after it. A newline cutting the string short, a comment left
   open, or anything after the string that can hold a `)` (another string, a block, a function, an escape) leaves the
   caller to emit the name alone, and the arguments take the token paths every function's do.
   An unquoted url( ends at the next `)` no escape covers, whatever it holds. A quote there opens no string: it makes
   the token a <bad-url-token> (§4.3.14). */
CSS_NOINLINE static Py_ssize_t css_scan_url(const css_char *source, Py_ssize_t body, Py_ssize_t length,
                                            css_token *token, token_vec *vec) {
    Py_ssize_t end = body;
    token->kind = CSS_URL;
    if (!css_url_quoted(source + body, length - body)) {
        while (end < length && source[end] != ')') {
            if (source[end] == '"' || source[end] == '\'') {
                token->kind = CSS_BAD;
                vec->bad = 1;
            }
            if (source[end] == '\\' && end + 1 < length) {
                vec->escapes = 1;
                end++;
            }
            end++;
        }
        return end + (end < length);
    }
    while (css_is_ws(source[end])) {
        end++;
    }
    css_char quote = source[end++];
    while (end < length && source[end] != quote) {
        unsigned char stop = css_quoted_stop[source[end]];
        if (stop == CSS_QUOTED_NEWLINE) {
            return -1;
        }
        if (stop == CSS_QUOTED_ESCAPE && end + 1 < length) {
            vec->escapes = 1;
        }
        /* a hex escape takes the newline after it, as in a string token, so that newline does not cut the string */
        end = stop == CSS_QUOTED_ESCAPE ? css_scan_quoted_escape(source, end, length) : end + 1;
    }
    end += end < length;
    while (end < length && source[end] != ')') {
        css_char character = source[end];
        if (character == '/' && end + 1 < length && source[end + 1] == '*') {
            end += 2;
            while (end + 1 < length && (source[end] != '*' || source[end + 1] != '/')) {
                end++;
            }
            if (end + 1 >= length) {
                return -1;
            }
            end += 2;
            continue;
        }
        if (character == '"' || character == '\'' || character == '\\' || character == '(' || character == '[' ||
            character == '{') {
            return -1;
        }
        end++;
    }
    return end + (end < length);
}

/* Tokenize the whole source into vec; tokens point into source (zero-copy). */
static void css_tokenize(const css_char *source, Py_ssize_t length, token_vec *vec) {
    vec->source = source;
    vec->source_len = length;
    Py_ssize_t pos = 0;
    while (pos < length) {
        css_char character = source[pos];
        css_token token = {0};
        Py_ssize_t urange_end = 0;
        if (css_is_ws(character)) {
            Py_ssize_t scan = pos + 1;
            while (scan < length && css_is_ws(source[scan])) {
                scan++;
            }
            token.kind = CSS_WS;
            token.text = &source[pos];
            token.text_len = 1;
            token_vec_push(vec, token);
            pos = scan;
        } else if (character == '<' && length - pos >= 4 && memcmp(source + pos, "<!--", 4) == 0) {
            token.kind = CSS_CDO;
            token.text = source + pos;
            token.text_len = 4;
            token_vec_push(vec, token);
            pos += 4;
        } else if (character == '/' && pos + 1 < length && source[pos + 1] == '*') {
            Py_ssize_t scan = pos + 2;
            Py_ssize_t end = length; /* an unterminated comment runs to EOF */
            int closed = 0;
            while (scan + 1 < length) {
                const css_char *star = memchr(source + scan, '*', (size_t)(length - scan - 1));
                if (star == NULL) {
                    break;
                }
                scan = (Py_ssize_t)(star - source);
                if (source[scan + 1] == '/') {
                    end = scan + 2;
                    closed = 1;
                    break;
                }
                scan++;
            }
            if (closed && source[pos + 2] == '!') {
                css_bang_push(vec, &source[pos], end - pos);
                token.kind = CSS_COMMENT;
                token.text = css_bang_placeholder;
                token.text_len = (Py_ssize_t)sizeof css_bang_placeholder;
                token_vec_push(vec, token);
                pos = end;
                continue;
            }
            /* dropping this comment would join `<` and `/`, which starts the `</style` end tag once the stylesheet
               sits inside an HTML <style> */
            int splits_end_tag = vec->len > 0 && vec->items[vec->len - 1].kind == CSS_DELIM &&
                                 vec->items[vec->len - 1].delim == '<' && end < length && source[end] == '/';
            token.kind = splits_end_tag ? CSS_WS : CSS_COMMENT;
            token.text = splits_end_tag ? &css_end_tag_space : &source[pos];
            token.text_len = splits_end_tag ? 1 : end - pos;
            token_vec_push(vec, token);
            pos = end;
        } else if (character == '"' || character == '\'') {
            Py_ssize_t scan = pos + 1;
            token.kind = CSS_STR;
            while (scan < length) {
                unsigned char stop = css_quoted_stop[source[scan]];
                if (stop == CSS_QUOTED_PLAIN) {
                    scan++;
                    continue;
                }
                if (stop == CSS_QUOTED_ESCAPE) {
                    scan = css_scan_quoted_escape(source, scan, length);
                    continue;
                }
                if (stop == CSS_QUOTED_NEWLINE) {
                    scan++;
                    token.kind = CSS_BAD;
                    vec->bad = 1;
                    break;
                }
                scan++;
                if (source[scan - 1] == character) {
                    break;
                }
            }
            token.text = &source[pos];
            token.text_len = scan - pos;
            token_vec_push(vec, token);
            pos = scan;
        } else if (character == '@' && pos + 1 < length && css_starts_ident(source, pos + 1, length)) {
            Py_ssize_t scan = css_scan_ident(source, pos + 1, length, &vec->escaped);
            token.kind = CSS_AT;
            token.text = &source[pos];
            token.text_len = scan - pos;
            token_vec_push(vec, token);
            pos = scan;
        } else if (character == '#' && pos + 1 < length && css_is_ident(source[pos + 1]) &&
                   !css_is_bad_escape(source, pos + 1, length)) {
            Py_ssize_t scan = css_scan_ident(source, pos + 1, length, &vec->escaped);
            token.kind = CSS_HASH;
            token.text = &source[pos];
            token.text_len = scan - pos;
            token_vec_push(vec, token);
            pos = scan;
        } else if (css_starts_number(source, pos, length)) {
            Py_ssize_t after_number = css_scan_number(source, pos, length);
            Py_ssize_t unit_end = after_number;
            if (unit_end < length && source[unit_end] == '%') {
                unit_end++;
            } else {
                /* ASCII letters make up nearly every unit, so they go first; any other ident code point after them, or
                   a unit that starts another way, takes the full ident scan */
                while (unit_end < length) {
                    css_char unit_char = source[unit_end];
                    if ((css_char)((unit_char | 0x20) - 'a') < 26) {
                        unit_end++;
                        continue;
                    }
                    if (css_is_ident(unit_char)) {
                        unit_end = css_scan_unit(source, after_number, unit_end, length, &vec->escaped);
                    }
                    break;
                }
            }
            token.kind = CSS_NUM;
            token.text = &source[pos];
            token.text_len = after_number - pos;
            token.unit_len = unit_end - after_number;
            token_vec_push(vec, token);
            pos = unit_end;
        } else if ((character == 'u' || character == 'U') && (urange_end = css_scan_urange(source, pos, length)) != 0) {
            token.kind = CSS_URANGE;
            token.text = &source[pos];
            token.text_len = urange_end - pos;
            token_vec_push(vec, token);
            pos = urange_end;
        } else if (css_is_ident(character)) {
            if (css_is_bad_escape(source, pos, length)) {
                /* the `\` is a delimiter no selector or typed value admits, so it is bad like a string cut short. The
                   token takes the newline: printed without it, the `\` would escape the byte that follows */
                token.kind = CSS_BAD;
                vec->bad = 1;
                token.text = &source[pos];
                token.text_len = 2;
                token_vec_push(vec, token);
                pos += 2;
                continue;
            }
            Py_ssize_t scan = css_scan_ident(source, pos, length, &vec->escaped);
            int is_url = scan < length && css_is_url_name(source, pos, scan) && source[scan] == '(';
            Py_ssize_t end = is_url ? css_scan_url(source, scan + 1, length, &token, vec) : -1;
            if (end >= 0) {
                token.text = &source[pos];
                token.text_len = end - pos;
                token_vec_push(vec, token);
                pos = end;
            } else {
                token.kind = CSS_IDENT;
                token.text = &source[pos];
                token.text_len = scan - pos;
                token_vec_push(vec, token);
                pos = scan;
            }
        } else {
            token.kind = CSS_DELIM;
            token.text = &source[pos];
            token.text_len = 1;
            token.delim = character;
            token_vec_push(vec, token);
            pos++;
        }
    }
    /* a string ends in its unescaped closing quote, so only a name, a url (whose minified body can drop the whitespace
       an escape held), or a bad string kept with its newline can end the output in an escape */
    vec->escapes = vec->escapes || vec->escaped || (vec->bad && memchr(source, '\\', (size_t)length) != NULL);
}

#endif /* TURBOHTML_CSS_TOKENIZE_H */
