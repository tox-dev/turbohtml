/* WHATWG HTML tokenizer state machine.

   The machine consumes code points from an owned input buffer one at a time.
   Each state is a label in the big switch in run(); the structure mirrors the
   spec's "tokenizer" section so the two read side by side. Two reusable token
   records carry output: one for coalesced text runs, one for the markup token
   (tag, comment, doctype) that ends a run. A short pending queue holds them and
   hands them to the caller one at a time.

   Resumption: when the machine needs a character that has not been fed yet and
   end-of-file has not been signaled, it rewinds to the last safe point and
   reports NEED_MORE. Two states use multi-character lookahead (markup
   declaration open and the character-reference helper); both save the position
   of the opening character so a rewind re-runs them cleanly once more input
   arrives. Everything else consumes a single character per step, so suspending
   leaves the state unchanged and returns.

   The spec's parse errors take their recovery transitions and, when the caller attaches an
   error sink, are reported through it: every tokenizer error the WHATWG algorithm names,
   plus the preprocessing errors a control, noncharacter, or surrogate code point raises
   just by being in the input, which th_input_stream_errors finds in its own pass. */

#include "tokenizer/statemachine.h"

#include "core/ascii.h"
#include "core/hash.h"
#include "core/vec.h"
#include "core/work_steps.h"
#include "data/tag_atom.h"

#include <stdint.h>
#include <string.h>

#if !defined(TH_FORCE_SCALAR) && (defined(__aarch64__) || defined(_M_ARM64))
#include <arm_neon.h>
#define TH_SCAN_NEON 1
#elif !defined(TH_FORCE_SCALAR) && (defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2))
#include <emmintrin.h>
#define TH_SCAN_SSE2 1
#endif

#include "tokenizer/charref.h"

#define REPLACEMENT 0xFFFD

#if defined(_MSC_VER)
#define TH_NOINLINE __declspec(noinline)
#elif defined(__GNUC__) || defined(__clang__)
#define TH_NOINLINE __attribute__((noinline))
#else
#define TH_NOINLINE
#endif

static void buf_init(th_buf *buf) {
    buf->data = NULL;
    buf->len = 0;
    buf->cap = 0;
    buf->kind = PyUnicode_1BYTE_KIND;
}

static void buf_free(th_buf *buf) {
    PyMem_Free(buf->data);
    buf_init(buf);
}

static void buf_reset(th_buf *buf) {
    buf->len = 0;
    buf->kind = PyUnicode_1BYTE_KIND;
}

/* Grow the storage to at least need bytes. */
static int buf_ensure(th_buf *buf, Py_ssize_t need) {
    if (need <= buf->cap) {
        return 0;
    }
    size_t cap;
    size_t bytes;
    int grew = th_grow_cap((size_t)need, (size_t)buf->cap, 16, sizeof(char), &cap, &bytes);
    if (!grew) {   /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
        return -1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
    }
    char *grown = PyMem_Realloc(buf->data, bytes);
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    buf->data = grown;
    buf->cap = (Py_ssize_t)cap;
    return 0;
}

/* Widen the storage so code points of width kind fit, rewriting the existing
   content in place from the back (safe because the copy never overlaps). */
static int buf_promote(th_buf *buf, int kind) {
    if (buf_ensure(buf, buf->len * kind) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int narrow = buf->kind;
    buf->kind = kind;
    for (Py_ssize_t index = buf->len - 1; index >= 0; index--) {
        buf_write(buf, index, PyUnicode_READ(narrow, buf->data, index));
    }
    return 0;
}

/* Buffers store code points at the narrowest width their content needs (the
   compact-unicode layout), so building a Python string from a buffer is a
   plain copy and an all-ASCII document never pays for UCS4. Equal content
   always has equal kind because reset returns to the 1-byte width. */
static int buf_push(th_buf *buf, Py_UCS4 ch) {
    if (ch < 0x100 && buf->kind == PyUnicode_1BYTE_KIND) {
        /* the dominant path: a Latin-1 code point into a 1-byte buffer */
        if (buf->len == buf->cap && buf_ensure(buf, buf->len + 1) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;                                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        ((Py_UCS1 *)buf->data)[buf->len++] = (Py_UCS1)ch;
        return 0;
    }
    int width = ucs_width(ch);
    if (width > buf->kind && buf_promote(buf, width) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (buf_ensure(buf, (buf->len + 1) * buf->kind) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    buf_write(buf, buf->len++, ch);
    return 0;
}

enum state {
    ST_DATA,
    ST_RCDATA,
    ST_RAWTEXT,
    ST_SCRIPT,
    ST_PLAINTEXT,
    ST_TAG_OPEN,
    ST_END_TAG_OPEN,
    ST_TAG_NAME,
    ST_RCDATA_LT,
    ST_RCDATA_END_OPEN,
    ST_RCDATA_END_NAME,
    ST_RAWTEXT_LT,
    ST_RAWTEXT_END_OPEN,
    ST_RAWTEXT_END_NAME,
    ST_SCRIPT_LT,
    ST_SCRIPT_END_OPEN,
    ST_SCRIPT_END_NAME,
    ST_SCRIPT_ESC_START,
    ST_SCRIPT_ESC_START_DASH,
    ST_SCRIPT_ESCAPED,
    ST_SCRIPT_ESCAPED_DASH,
    ST_SCRIPT_ESCAPED_DASH_DASH,
    ST_SCRIPT_ESCAPED_LT,
    ST_SCRIPT_ESCAPED_END_OPEN,
    ST_SCRIPT_ESCAPED_END_NAME,
    ST_SCRIPT_DOUBLE_ESC_START,
    ST_SCRIPT_DOUBLE_ESCAPED,
    ST_SCRIPT_DOUBLE_ESCAPED_DASH,
    ST_SCRIPT_DOUBLE_ESCAPED_DASH_DASH,
    ST_SCRIPT_DOUBLE_ESCAPED_LT,
    ST_SCRIPT_DOUBLE_ESC_END,
    ST_BEFORE_ATTR_NAME,
    ST_ATTR_NAME,
    ST_AFTER_ATTR_NAME,
    ST_BEFORE_ATTR_VALUE,
    ST_ATTR_VALUE_DQ,
    ST_ATTR_VALUE_SQ,
    ST_ATTR_VALUE_UNQ,
    ST_AFTER_ATTR_VALUE_QUOTED,
    ST_SELF_CLOSING_START_TAG,
    ST_PI_OPEN,
    ST_PI_TARGET,
    ST_AFTER_PI_TARGET,
    ST_PI_DATA,
    ST_PI_QUESTIONABLE,
    ST_BOGUS_COMMENT,
    ST_MARKUP_DECL_OPEN,
    ST_COMMENT_START,
    ST_COMMENT_START_DASH,
    ST_COMMENT,
    ST_COMMENT_LT,
    ST_COMMENT_LT_BANG,
    ST_COMMENT_LT_BANG_DASH,
    ST_COMMENT_LT_BANG_DASH_DASH,
    ST_COMMENT_END_DASH,
    ST_COMMENT_END,
    ST_COMMENT_END_BANG,
    ST_DOCTYPE,
    ST_BEFORE_DOCTYPE_NAME,
    ST_DOCTYPE_NAME,
    ST_AFTER_DOCTYPE_NAME,
    ST_AFTER_DOCTYPE_PUBLIC_KW,
    ST_BEFORE_DOCTYPE_PUBLIC_ID,
    ST_DOCTYPE_PUBLIC_ID_DQ,
    ST_DOCTYPE_PUBLIC_ID_SQ,
    ST_AFTER_DOCTYPE_PUBLIC_ID,
    ST_BETWEEN_DOCTYPE_PUB_SYS,
    ST_AFTER_DOCTYPE_SYSTEM_KW,
    ST_BEFORE_DOCTYPE_SYSTEM_ID,
    ST_DOCTYPE_SYSTEM_ID_DQ,
    ST_DOCTYPE_SYSTEM_ID_SQ,
    ST_AFTER_DOCTYPE_SYSTEM_ID,
    ST_BOGUS_DOCTYPE,
    ST_CDATA,
    ST_CDATA_BRACKET,
    ST_CDATA_END,
};

/* One open-addressing slot in the per-tag duplicate-attribute index. A slot is
   occupied only when its epoch matches the tokenizer's current attr_epoch, so a
   new tag "clears" the whole table by bumping the epoch -- an O(1) reset that a
   per-tag memset over a table grown to the largest tag ever seen would itself
   turn quadratic. index points into tok.attrs; the name hash lives on the
   attribute (th_attr.name_hash). */
typedef struct {
    uint64_t epoch;
    Py_ssize_t index;
} th_attr_slot;

struct th_tokenizer {
    enum state state;
    int oom;                /* an allocation failed; reported once as TH_STEP_ERROR */
    int flush_before_cdata;
    int cdata_ok;           /* the adjusted current node is foreign, so <![CDATA[ opens a
                               real CDATA section instead of a bogus comment */
    int resolve_references; /* fold references into text (1) or split them into
                               TH_CHARREF tokens (0) */
    int capture_source;     /* record the verbatim source span of markup tokens */
    Py_ssize_t cdata_off;   /* input index of the open CDATA section's "<![CDATA[", under capture_source */
    int capture_attributes; /* retain tag attributes for emitted tokens */
    int capture_locations;  /* stamp the granular tag/attribute source spans */
    int building;           /* a markup token is mid-construction, so its source
                               span's opening '<' must survive input compaction */

    th_buf input;    /* owned, newline-normalized code points */
    Py_ssize_t pos;  /* next code point to read */
    int last_cr;     /* the last fed code point was '\r' (CRLF may span feeds) */
    int eof;         /* close() was called */
    Py_ssize_t line; /* 1-based, advanced as input is consumed */
    Py_ssize_t col;
    Py_ssize_t mark_line; /* position of the '<' that opened the current tag-ish
                             construct; tokens and '<' text fallbacks begin here */
    Py_ssize_t mark_col;
    Py_ssize_t mark_pos; /* input index of that '<', for the verbatim source span */

    th_buf text; /* coalesced character run */
    Py_ssize_t text_line;
    Py_ssize_t text_col;
    int text_open;          /* a run is in progress */
    Py_ssize_t slice_start; /* while the run is an untouched span of the input */
    Py_ssize_t slice_len;
    int input_borrowed; /* input.data is caller-owned storage, never freed here */

    th_token tok;  /* tag/comment/doctype under construction */
    th_attr *attr; /* attribute under construction (points into tok.attrs) */
    th_attr_loc *attr_loc;
    th_attr oom_attr; /* writable sink for attribute data after an allocation failure */
    th_attr_loc oom_attr_loc;

    th_attr_slot *attr_seen;  /* per-tag open-addressing set of kept attribute names */
    Py_ssize_t attr_seen_cap; /* power-of-two slot count, 0 until the first attribute */
    /* attrs from this index on take attr_seen_slow: half the slots, or 0 once keyed */
    Py_ssize_t attr_seen_fast;
    uint64_t attr_epoch; /* current tag generation; other epochs mark empty slots */
    int attr_keyed;      /* 1 once the duplicate index has moved to th_name_hash, for the rest of the input */

    th_buf last_tag; /* last emitted start tag name, for appropriate end tags */
    th_buf temp;     /* spec "temporary buffer" for raw-text end tags and script */

    th_token text_record;    /* materialized text run handed to the caller */
    th_token charref_record; /* an unresolved character reference handed out */
    th_buf ref;              /* scratch for a reference's resolved code points */
    Py_ssize_t ref_line;     /* position of the '&' that opened the reference */
    Py_ssize_t ref_col;
    /* A reference that suspends inside a run of unbounded length (the digits after "&#", the
       alphanumerics past the longest table name) resumes where it stopped: starting over at the
       '&' on every feed would cost the square of a run delivered in small chunks. The offset
       counts from the '&', which stays under `pos` until the reference resolves, so input
       compaction does not disturb it. */
    Py_ssize_t ref_scanned; /* code points scanned from the '&', 0 when no such run is suspended */
    Py_UCS4 ref_num;        /* the numeric reference's value over the digits scanned so far */
    int ref_overflow;
    int ref_hex;            /* the suspended numeric reference is hexadecimal */
    Py_ssize_t ref_dropped; /* digits of a suspended numeric run removed from the input buffer (not output), folded into
                               col on resolve */
    int ref_decided; /* a named reference past its longest name emitted its head; 1 when no table entry matched, 2
                        otherwise */

    th_token *queue[2];
    int queue_head;
    int queue_len;
    th_token *returned; /* reset at the next call so its buffers can be reused */
    int done;

    th_error_sink *err_sink; /* parse errors are recorded here when non-NULL */
    const char *eof_code;    /* the parse-error code to report if EOF arrives with
                                this tag/comment/doctype construct still open */
    int eof_reported;        /* the construct's EOF error has already been recorded */
};

static void token_reset(th_token *tok) {
    buf_reset(&tok->name);
    buf_reset(&tok->text);
    for (Py_ssize_t index = 0; index < tok->attr_count; index++) {
        buf_reset(&tok->attrs[index].name);
        buf_reset(&tok->attrs[index].value);
        tok->attrs[index].has_value = 0;
    }
    tok->attr_count = 0;
    tok->self_closing = 0;
    tok->self_closing_acknowledged = 0;
    buf_reset(&tok->public_id);
    buf_reset(&tok->system_id);
    tok->has_public_id = 0;
    tok->has_system_id = 0;
    tok->force_quirks = 0;
    tok->is_slice = 0;
    tok->src_off = 0;
    tok->src_span = 0;
    tok->has_source = 0;
}

static void token_free(th_token *tok);

static int buf_copy(th_buf *dst, const th_buf *src) {
    if (buf_ensure(dst, src->len * src->kind) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return -1;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    memcpy(dst->data, src->data, (size_t)(src->len * src->kind));
    dst->len = src->len;
    dst->kind = src->kind;
    return 0;
}

void th_token_clear(th_token *tok) {
    token_free(tok);
}

static void token_free(th_token *tok) {
    buf_free(&tok->name);
    buf_free(&tok->text);
    for (Py_ssize_t index = 0; index < tok->attr_cap; index++) {
        buf_free(&tok->attrs[index].name);
        buf_free(&tok->attrs[index].value);
    }
    PyMem_Free(tok->attrs);
    tok->attrs = NULL;
    PyMem_Free(tok->attr_locs);
    tok->attr_locs = NULL;
    tok->attr_cap = 0;
    tok->attr_count = 0;
    buf_free(&tok->public_id);
    buf_free(&tok->system_id);
}

th_tokenizer *th_tok_new(void) {
    th_tokenizer *self = PyMem_New(th_tokenizer, 1);
    if (self == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    memset(self, 0, sizeof(*self));
    self->resolve_references = 1;
    self->capture_source = 0;
    self->capture_attributes = 1;
    th_tok_reset(self);
    /* buf_copy memcpys a start tag's name, and memcpy may not read NULL storage even for zero bytes; with room
       reserved up front the first name character never fails, so every copied name is non-empty. th_tag_key reads a
       whole word of the name, so the reservation is that word, not whatever the growth policy starts at: the fuzz
       build starts every buffer at two bytes */
    if (buf_ensure(&self->tok.name, (Py_ssize_t)sizeof(uint64_t)) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyMem_Free(self);                                                /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                                                     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return self;
}

void th_tok_set_options(th_tokenizer *self, int resolve_references, int capture_source, int capture_attributes) {
    self->resolve_references = resolve_references;
    self->capture_source = capture_source;
    self->capture_attributes = capture_attributes;
}

void th_tok_capture_attributes(th_tokenizer *self, int on) {
    self->capture_attributes = on;
}

void th_tok_capture_locations(th_tokenizer *self, int on) {
    self->capture_locations = on;
}

/* Append ch to buf, recording any allocation failure on the tokenizer; the
   sticky flag keeps the per-character hot paths free of error branches and
   th_tok_next checks it once per call. */
static void push(th_tokenizer *self, th_buf *buf, Py_UCS4 ch) {
    if (buf_push(buf, ch) < 0) /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        self->oom = 1;         /* GCOVR_EXCL_LINE: out-of-memory path, unreachable from a test */
}

TH_NOINLINE int th_error_sink_push(th_error_sink *sink, const char *code, Py_ssize_t line, Py_ssize_t col) {
    return th_error_sink_append(sink, code, line, col);
}

void th_error_sink_free(th_error_sink *sink) {
    PyMem_Free(sink->items);
    sink->items = NULL;
    sink->len = 0;
    sink->cap = 0;
}

void th_tok_set_error_sink(th_tokenizer *self, th_error_sink *sink) {
    self->err_sink = sink;
}

/* Record a parse error at the current input position. The sink check keeps the
   sink-free path (the standalone tokenizer) free of any per-error work; a sink's
   own allocation failure marks the sink failed, which the drain turns into a failed parse. */
static void tok_error(th_tokenizer *self, const char *code) {
    if (self->err_sink != NULL) {
        th_error_sink_push(self->err_sink, code, self->line, self->col);
    }
}

/* Record a parse error at a column the caller computed. The character-reference helper
   scans ahead of the cursor, and the spec reports its errors where the scan stopped rather
   than at the '&'; a reference never spans a newline, so the line is the cursor's. */
static void tok_error_at(th_tokenizer *self, const char *code, Py_ssize_t col) {
    if (self->err_sink != NULL) {
        th_error_sink_push(self->err_sink, code, self->line, col);
    }
}

void th_tok_reset(th_tokenizer *self) {
    self->state = ST_DATA;
    self->oom = 0;
    self->attr = NULL;
    self->attr_loc = NULL;
    buf_reset(&self->input);
    self->pos = 0;
    self->last_cr = 0;
    self->eof = 0;
    self->line = 1;
    self->col = 0;
    self->mark_line = 1;
    self->mark_col = 0;
    self->mark_pos = 0;
    self->building = 0;
    buf_reset(&self->text);
    self->text_open = 0;
    self->slice_start = 0;
    self->slice_len = 0;
    buf_reset(&self->ref);
    self->ref_scanned = 0;
    self->ref_dropped = 0;
    self->ref_decided = 0;
    token_reset(&self->tok);
    token_reset(&self->charref_record);
    buf_reset(&self->last_tag);
    buf_reset(&self->temp);
    self->queue_head = 0;
    self->queue_len = 0;
    self->returned = NULL;
    self->done = 0;
    self->eof_code = NULL;
    self->eof_reported = 0;
    /* err_sink is owned and set by the caller (the tree builder); a reset of the
       streaming tokenizer keeps it as configured rather than detaching it */
}

void th_tok_free(th_tokenizer *self) {
    if (self->input_borrowed) {
        buf_init(&self->input);
    }
    buf_free(&self->input);
    buf_free(&self->text);
    buf_free(&self->ref);
    token_free(&self->tok);
    token_free(&self->text_record);
    token_free(&self->charref_record);
    buf_free(&self->oom_attr.name);
    buf_free(&self->oom_attr.value);
    buf_free(&self->last_tag);
    buf_free(&self->temp);
    PyMem_Free(self->attr_seen);
    PyMem_Free(self);
}

void th_tok_switch(th_tokenizer *self, enum th_initial_state state) {
    static const enum state initial_states[] = {ST_DATA, ST_RCDATA, ST_RAWTEXT, ST_SCRIPT, ST_PLAINTEXT, ST_CDATA};
    self->state = initial_states[state];
}

enum th_initial_state th_tok_content_model(const th_tokenizer *self, const th_buf **end_tag) {
    static const uint8_t models[ST_CDATA_END + 1] = {
        [ST_RCDATA] = TH_INIT_RCDATA,
        [ST_RCDATA_LT] = TH_INIT_RCDATA,
        [ST_RCDATA_END_OPEN] = TH_INIT_RCDATA,
        [ST_RCDATA_END_NAME] = TH_INIT_RCDATA,
        [ST_RAWTEXT] = TH_INIT_RAWTEXT,
        [ST_RAWTEXT_LT] = TH_INIT_RAWTEXT,
        [ST_RAWTEXT_END_OPEN] = TH_INIT_RAWTEXT,
        [ST_RAWTEXT_END_NAME] = TH_INIT_RAWTEXT,
        [ST_PLAINTEXT] = TH_INIT_PLAINTEXT,
        [ST_SCRIPT] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_LT] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_END_OPEN] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_END_NAME] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_ESC_START] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_ESC_START_DASH] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_ESCAPED] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_ESCAPED_DASH] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_ESCAPED_DASH_DASH] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_ESCAPED_LT] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_ESCAPED_END_OPEN] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_ESCAPED_END_NAME] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_DOUBLE_ESC_START] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_DOUBLE_ESCAPED] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_DOUBLE_ESCAPED_DASH] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_DOUBLE_ESCAPED_DASH_DASH] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_DOUBLE_ESCAPED_LT] = TH_INIT_SCRIPT_DATA,
        [ST_SCRIPT_DOUBLE_ESC_END] = TH_INIT_SCRIPT_DATA,
    };
    *end_tag = &self->last_tag;
    return (enum th_initial_state)models[self->state];
}

void th_tok_set_cdata(th_tokenizer *self, int allowed, int flush_before_cdata) {
    self->cdata_ok = allowed;
    self->flush_before_cdata = flush_before_cdata;
}

void th_tok_widen_input(th_tokenizer *self, int kind) {
    self->input.kind = kind;
}

void th_tok_set_initial(th_tokenizer *self, enum th_initial_state state, const Py_UCS4 *last_tag,
                        Py_ssize_t last_tag_len) {
    th_tok_switch(self, state);
    buf_reset(&self->last_tag);
    for (Py_ssize_t index = 0; index < last_tag_len; index++) {
        push(self, &self->last_tag, last_tag[index]);
    }
}

/* Append chunk[from..to) to the input buffer, widening either side as needed. */
static void input_append(th_tokenizer *self, int kind, const void *data, Py_ssize_t from, Py_ssize_t to) {
    th_buf *buf = &self->input;
    Py_ssize_t count = to - from;
    if (count == 0) { /* a chunk opening with '\r' on a still-NULL buffer: even a zero offset into NULL is undefined */
        return;
    }
    int promote = kind > buf->kind ? buf_promote(buf, kind) : 0;
    /* GCOVR_EXCL_START: allocation failure cannot be forced from a test */
    if (promote < 0 || buf_ensure(buf, (buf->len + count) * buf->kind) < 0) {
        self->oom = 1;
        return;
    }
    /* GCOVR_EXCL_STOP */
    if (kind == buf->kind) {
        memcpy((char *)buf->data + buf->len * kind, (const char *)data + from * kind, (size_t)(count * kind));
        buf->len += count;
    } else {
        /* a narrow chunk into a buffer a wider chunk promoted earlier */
        for (Py_ssize_t index = from; index < to; index++) {
            buf_write(buf, buf->len++, PyUnicode_READ(kind, data, index));
        }
    }
}

/* Append fed code points, normalizing CRLF and CR to LF per the spec's input
   preprocessing so downstream states and emitted text never see '\r'. Runs
   between carriage returns move as one block; only the '\r' handling itself
   is per character. */
/* Reclaim the consumed prefix of the input buffer so a long-lived streaming
   tokenizer does not grow without bound. The only live offsets into the buffer
   are `pos` and, while a text run is open, `slice_start`; an emitted record still
   spanning the buffer (queue_len != 0) pins it, so skip until it has drained.
   Captured locations and source depend on offsets into the full input, so those
   tokenizers do not reclaim the buffer. */
static void compact_input(th_tokenizer *self) {
    if (self->queue_len != 0 || self->capture_locations || self->capture_source) {
        return;
    }
    Py_ssize_t keep_from = self->slice_len > 0 ? self->slice_start : self->pos;
    if (keep_from <= 0) {
        return;
    }
    th_buf *buf = &self->input;
    Py_ssize_t remaining = buf->len - keep_from;
    if (remaining > 0) {
        memmove(buf->data, (char *)buf->data + keep_from * buf->kind, (size_t)(remaining * buf->kind));
    }
    buf->len = remaining;
    self->pos -= keep_from;
    self->slice_start = 0;
    self->mark_pos -= keep_from;
    self->tok.src_off -= keep_from; /* a token under construction stamped its '<' before the reclaim */
}

void th_tok_feed(th_tokenizer *self, int kind, const void *data, Py_ssize_t length) {
    if (length == 0) {
        return;
    }
    if (self->pos > 0) { /* nothing is consumed yet on a one-shot or first feed, so skip the call */
        compact_input(self);
    }
    Py_ssize_t start = 0;
    if (self->last_cr) {
        self->last_cr = 0;
        if (PyUnicode_READ(kind, data, 0) == '\n') {
            start = 1; /* the CR was already appended as LF; drop the LF of CRLF */
        }
    }
    while (start < length) {
        Py_ssize_t cr;
        if (kind == PyUnicode_1BYTE_KIND) {
            const char *hit = memchr((const char *)data + start, '\r', (size_t)(length - start));
            cr = hit ? hit - (const char *)data : length;
        } else {
            cr = start;
            while (cr < length && PyUnicode_READ(kind, data, cr) != '\r') {
                cr++;
            }
        }
        input_append(self, kind, data, start, cr);
        if (cr == length) {
            return;
        }
        push(self, &self->input, '\n');
        if (cr + 1 < length) {
            start = cr + 1 + (PyUnicode_READ(kind, data, cr + 1) == '\n');
        } else {
            self->last_cr = 1;
            return;
        }
    }
}

int th_tok_scan_cr_nul(int kind, const void *data, Py_ssize_t length, int *has_nul) {
    if (kind == PyUnicode_1BYTE_KIND) {
        *has_nul = memchr(data, '\0', (size_t)length) != NULL;
        return memchr(data, '\r', (size_t)length) != NULL;
    }
    int has_cr = 0;
    int nul = 0;
    Py_ssize_t index = 0;
    if (kind == PyUnicode_2BYTE_KIND) {
        const Py_UCS2 *units = (const Py_UCS2 *)data;
        /* both bytes are rare, so the vector loop only ors the compares together and the scalar tail reads the rest */
#if defined(TH_SCAN_NEON)
        uint16x8_t crv = vdupq_n_u16('\r');
        uint16x8_t cr_seen = vdupq_n_u16(0);
        uint16x8_t nul_seen = vdupq_n_u16(0);
        for (; index + 8 <= length; index += 8) {
            uint16x8_t block = vld1q_u16(units + index);
            cr_seen = vorrq_u16(cr_seen, vceqq_u16(block, crv));
            nul_seen = vorrq_u16(nul_seen, vceqzq_u16(block));
        }
        has_cr = vmaxvq_u16(cr_seen) != 0;
        nul = vmaxvq_u16(nul_seen) != 0;
#elif defined(TH_SCAN_SSE2)
        __m128i crv = _mm_set1_epi16('\r');
        __m128i zerov = _mm_setzero_si128();
        __m128i cr_seen = zerov;
        __m128i nul_seen = zerov;
        for (; index + 8 <= length; index += 8) {
            __m128i block = _mm_loadu_si128((const __m128i *)(units + index));
            cr_seen = _mm_or_si128(cr_seen, _mm_cmpeq_epi16(block, crv));
            nul_seen = _mm_or_si128(nul_seen, _mm_cmpeq_epi16(block, zerov));
        }
        has_cr = _mm_movemask_epi8(cr_seen) != 0;
        nul = _mm_movemask_epi8(nul_seen) != 0;
#endif
        for (; index < length; index++) {
            has_cr |= units[index] == '\r';
            nul |= units[index] == 0;
        }
    } else {
        const Py_UCS4 *units = (const Py_UCS4 *)data;
        for (; index < length; index++) {
            has_cr |= units[index] == '\r';
            nul |= units[index] == 0;
        }
    }
    *has_nul = nul;
    return has_cr;
}

void th_tok_borrow_input(th_tokenizer *self, int kind, const void *data, Py_ssize_t length) {
    self->input.data = (void *)data;
    self->input.len = length;
    self->input.cap = 0;
    self->input.kind = kind;
    self->input_borrowed = 1;
}

void th_tok_seek(th_tokenizer *self, Py_ssize_t pos, Py_ssize_t line, Py_ssize_t col) {
    self->pos = pos;
    self->line = line;
    self->col = col;
    self->mark_pos = pos;
    self->mark_line = line;
    self->mark_col = col;
}

int th_tok_failed(const th_tokenizer *self) {
    return self->oom;
}

const void *th_tok_input_data(const th_tokenizer *self, int *kind) {
    *kind = self->input.kind;
    return self->input.data;
}

Py_ssize_t th_tok_position(const th_tokenizer *self) {
    return self->pos;
}

void *th_tok_take_input(th_tokenizer *self, int *kind, Py_ssize_t *length) {
    *kind = self->input.kind;
    *length = self->input.len;
    void *data = self->input.data;
    buf_init(&self->input);
    return data;
}

void th_tok_close(th_tokenizer *self) {
    self->eof = 1;
}

static void enqueue(th_tokenizer *self, th_token *tok) {
    self->queue[(self->queue_head + self->queue_len) % 2] = tok;
    self->queue_len++;
}

/* Move the coalesced run into text_record (swapping storage, no copy) and
   queue it. */
static void flush_text(th_tokenizer *self) {
    self->text_open = 0;
    th_token *rec = &self->text_record;
    if (self->slice_len > 0) {
        /* the run is an untouched span of the input: hand out indices only */
        token_reset(rec);
        rec->kind = TH_TEXT;
        rec->is_slice = 1;
        rec->src_start = self->slice_start;
        rec->src_len = self->slice_len;
        rec->line = self->text_line;
        rec->col = self->text_col;
        self->slice_len = 0;
        enqueue(self, rec);
        return;
    }
    if (self->text.len == 0) {
        return;
    }
    token_reset(rec);
    rec->kind = TH_TEXT;
    rec->is_slice = 0;
    rec->line = self->text_line;
    rec->col = self->text_col;
    th_buf swap = rec->text;
    rec->text = self->text;
    self->text = swap;
    buf_reset(&self->text);
    enqueue(self, rec);
}

/* Append the input span [start, start+count) to an arbitrary buffer with one bulk
   copy (or a widening loop), used to scan quoted attribute values in blocks
   rather than character by character. */
static void buf_append_input(th_tokenizer *self, th_buf *buf, Py_ssize_t start, Py_ssize_t count) {
    int promote = self->input.kind > buf->kind ? buf_promote(buf, self->input.kind) : 0;
    /* GCOVR_EXCL_START: allocation failure cannot be forced from a test */
    if (promote < 0 || buf_ensure(buf, (buf->len + count) * buf->kind) < 0) {
        self->oom = 1;
        return;
    }
    /* GCOVR_EXCL_STOP */
    if (self->input.kind == buf->kind) {
        memcpy((char *)buf->data + buf->len * buf->kind, (const char *)self->input.data + start * buf->kind,
               (size_t)(count * buf->kind));
        buf->len += count;
    } else {
        for (Py_ssize_t index = 0; index < count; index++) {
            buf_write(buf, buf->len++, buf_read(&self->input, start + index));
        }
    }
}

/* Copy the input span [start, start+count) into the text buffer, widening when the
   input is at a wider width than the text. */
static void copy_input_range(th_tokenizer *self, Py_ssize_t start, Py_ssize_t count) {
    buf_append_input(self, &self->text, start, count);
}

/* Copy the pending slice span into the text buffer; from here on the run is
   materialized (a synthesized character or a reference is about to land). */
static void text_materialize(th_tokenizer *self) {
    if (self->slice_len > 0) {
        copy_input_range(self, self->slice_start, self->slice_len);
        self->slice_len = 0;
    }
}

static void text_push(th_tokenizer *self, Py_UCS4 ch) {
    if (!self->text_open) {
        self->text_open = 1;
        self->text_line = self->line;
        self->text_col = self->col;
    }
    /* a character whose value sits at the cursor extends (or starts) the
       zero-copy span; anything synthesized materializes the run first */
    if (self->text.len == 0 && self->pos < self->input.len && ch == buf_read(&self->input, self->pos) &&
        (self->slice_len == 0 || self->pos == self->slice_start + self->slice_len)) {
        if (self->slice_len == 0) {
            self->slice_start = self->pos;
        }
        self->slice_len++;
        return;
    }
    text_materialize(self);
    push(self, &self->text, ch);
}

/* Queue the markup token, flushing any pending text run ahead of it. The
   verbatim source runs from the opening '<' (src_off, stamped when the token
   began) to the current cursor, just past the '>' the emit consumed. */
static void emit_tok(th_tokenizer *self) {
    if (self->capture_source) {
        self->tok.src_span = self->pos - self->tok.src_off;
        self->tok.has_source = 1;
    }
    self->building = 0;
    /* the construct is complete, so a later EOF no longer reports against it */
    self->eof_code = NULL;
    flush_text(self);
    enqueue(self, &self->tok);
}

/* Record where the markup token under construction began, so its source span
   covers the opening '<' (still protected from compaction since MARK) once the
   closing '>' is reached. */
static void begin_markup_source(th_tokenizer *self) {
    self->tok.src_off = self->mark_pos;
}

static void start_tag(th_tokenizer *self, int end_tag, Py_UCS4 first) {
    token_reset(&self->tok);
    self->tok.kind = end_tag ? TH_END_TAG : TH_START_TAG;
    self->tok.line = self->mark_line;
    self->tok.col = self->mark_col;
    begin_markup_source(self);
    self->eof_code = "eof-in-tag"; /* until the tag is emitted, EOF is eof-in-tag */
    push(self, &self->tok.name, first);
}

/* Begin a new attribute and point self->attr at it. On allocation failure the
   oom_attr sink keeps subsequent appends writing into valid storage until the
   sticky flag is reported. */
/* Route the attribute that found no slot to the discard sink and fail the token. Dropping
   attribute capture keeps finish_attr_name off the slot that does not exist; the sticky
   oom flag ends tokenization, so the option never matters again. */
/* GCOVR_EXCL_START: runs only when an attribute slot fails to allocate */
static TH_NOINLINE void attr_alloc_failed(th_tokenizer *self) {
    self->oom = 1;
    self->capture_attributes = 0;
    self->attr = &self->oom_attr;
    self->attr_loc = &self->oom_attr_loc;
}
/* GCOVR_EXCL_STOP */

static void new_attr(th_tokenizer *self) {
    if (!self->capture_attributes) {
        self->attr = &self->oom_attr;
        self->attr_loc = &self->oom_attr_loc;
        return;
    }
    th_token *tok = &self->tok;
    if (tok->attr_count == tok->attr_cap) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)(tok->attr_cap + 1), (size_t)tok->attr_cap, 4, sizeof(th_attr), &cap, &bytes);
        if (!grew) {                 /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            attr_alloc_failed(self); /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return;                  /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        th_attr *grown = PyMem_Realloc(tok->attrs, bytes);
        if (grown == NULL) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            attr_alloc_failed(self); /* GCOVR_EXCL_LINE: allocation-failure path */
            return;                  /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        for (Py_ssize_t index = tok->attr_cap; index < (Py_ssize_t)cap; index++) {
            buf_init(&grown[index].name);
            buf_init(&grown[index].value);
            grown[index].has_value = 0;
        }
        tok->attrs = grown;
        if (self->capture_locations) {
            th_attr_loc *grown_locs = PyMem_Realloc(tok->attr_locs, cap * sizeof(th_attr_loc));
            if (grown_locs == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                attr_alloc_failed(self); /* GCOVR_EXCL_LINE: allocation-failure path */
                return;                  /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            tok->attr_locs = grown_locs;
        }
        tok->attr_cap = cap;
    }
    th_attr *attr = &tok->attrs[tok->attr_count++];
    buf_reset(&attr->name);
    buf_reset(&attr->value);
    attr->has_value = 0;
    if (self->capture_locations) {
        /* the cursor sits on the first name code point (or the '=' a name may open
           with); the end span is filled as the name and any value complete */
        th_attr_loc *loc = &tok->attr_locs[tok->attr_count - 1];
        loc->name_line = self->line;
        loc->name_col = self->col;
        loc->name_off = self->pos;
        self->attr_loc = loc;
    }
    self->attr = attr;
}

/* Two attribute names are the same when they hold identical code points. Reading
   per code point compares across storage widths without a width guard, so a hash
   collision between a narrow and a wide name of equal length still resolves
   correctly. */
static int attr_name_dup(const th_attr *a, const th_attr *b) {
    TH_WORK_STEP();
    if (a->name.len != b->name.len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < a->name.len; index++) {
        if (PyUnicode_READ(a->name.kind, a->name.data, index) != PyUnicode_READ(b->name.kind, b->name.data, index)) {
            return 0;
        }
    }
    return 1;
}

/* FNV-1a over a name's raw storage bytes. Equal names share width and content
   (buffers reset to the 1-byte kind and promote only on demand), so equal names
   always hash equal; a hash collision between distinct names is resolved by
   attr_name_dup. Once the index is keyed, attr_seen_slow replaces it with
   th_name_hash of the same bytes. */
static uint32_t attr_name_hash(const th_buf *name) {
    return th_fnv1a_bytes(name->data, name->len * name->kind);
}

/* Seat attrs[0, count) in the duplicate index at the current epoch. They go in the order
   attr_seen_probe seated them, so in a doubled index none lands further from its home
   than it sat before. */
static void attr_seen_seat(th_tokenizer *self, Py_ssize_t count) {
    const th_attr *attrs = self->tok.attrs;
    Py_ssize_t mask = self->attr_seen_cap - 1;
    for (Py_ssize_t index = 0; index < count; index++) {
        Py_ssize_t slot = (Py_ssize_t)(attrs[index].name_hash & (uint32_t)mask);
        while (self->attr_seen[slot].epoch == self->attr_epoch) {
            TH_WORK_STEP();
            slot = (slot + 1) & mask;
        }
        self->attr_seen[slot].epoch = self->attr_epoch;
        self->attr_seen[slot].index = index;
    }
}

/* Move the duplicate index to th_name_hash for the rest of this tokenizer's input:
   rehash attrs[0, cur] and seat attrs[0, seated) again. FNV-1a is fixed, so a
   document can pick names that share one home; the key spreads them. Every later
   attribute takes attr_seen_slow, which hashes it under the key. */
static TH_NOINLINE void attr_seen_rekey(th_tokenizer *self, Py_ssize_t cur, Py_ssize_t seated) {
    th_attr *attrs = self->tok.attrs;
    self->attr_keyed = 1;
    self->attr_seen_fast = 0;
    for (Py_ssize_t index = 0; index <= cur; index++) {
        attrs[index].name_hash = th_name_hash(attrs[index].name.data, attrs[index].name.len * attrs[index].name.kind);
    }
    memset(self->attr_seen, 0, (size_t)self->attr_seen_cap * sizeof(*self->attr_seen));
    attr_seen_seat(self, seated);
}

/* The path attr_seen_probe takes for attrs[cur] once cur reaches attr_seen_fast: on
   a keyed index it rehashes the name under th_name_hash, and when the index would
   pass half full it doubles and re-seats attrs[0, cur) -- which by construction are
   exactly the distinct names kept so far, since a dropped duplicate never holds a
   permanent slot; the fresh table is zeroed to epoch 0, which no tag uses. Folding
   both into the one bound keeps the per-attribute path to a single comparison. */
static int attr_seen_slow(th_tokenizer *self, Py_ssize_t cur) {
    th_attr *attrs = self->tok.attrs;
    if (self->attr_keyed) {
        attrs[cur].name_hash = th_name_hash(attrs[cur].name.data, attrs[cur].name.len * attrs[cur].name.kind);
    }
    if (cur * 2 < self->attr_seen_cap) {
        return 0;
    }
    Py_ssize_t cap = self->attr_seen_cap ? self->attr_seen_cap * 2 : 16;
    th_attr_slot *table = PyMem_Calloc((size_t)cap, sizeof(th_attr_slot));
    if (table == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        self->oom = 1;   /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyMem_Free(self->attr_seen);
    self->attr_seen = table;
    self->attr_seen_cap = cap;
    self->attr_seen_fast = self->attr_keyed ? 0 : cap / 2;
    attr_seen_seat(self, cur);
    return 0;
}

/* Return 1 when the tag already carries attrs[cur]'s name, else record cur and
   return 0. Open addressing keyed by the name hash keeps duplicate detection
   O(1) amortized, so a tag with n distinct attributes costs O(n) rather than the
   O(n^2) a pairwise scan would pay on adversarial input. The index stays at most
   half full. A name is seated where the miss for it ended, so the distance it
   lands from its home bounds every later probe that reaches it; one more than
   TH_FAST_PROBE_LIMIT moves the index off FNV-1a (core/hash.h). */
static int attr_seen_probe(th_tokenizer *self, Py_ssize_t cur) {
    if (cur >= self->attr_seen_fast) {
        if (attr_seen_slow(self, cur) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return 0;                        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    const th_attr *attrs = self->tok.attrs;
    Py_ssize_t mask = self->attr_seen_cap - 1;
    Py_ssize_t home = (Py_ssize_t)(attrs[cur].name_hash & (uint32_t)mask);
    Py_ssize_t slot = home;
    while (self->attr_seen[slot].epoch == self->attr_epoch) {
        TH_WORK_STEP();
        if (attr_name_dup(&attrs[self->attr_seen[slot].index], &attrs[cur])) {
            return 1;
        }
        slot = (slot + 1) & mask;
    }
    if (TH_UNLIKELY(!self->attr_keyed && ((slot - home) & mask) > TH_FAST_PROBE_LIMIT)) {
        attr_seen_rekey(self, cur, cur + 1); /* attrs[cur] missed every kept name, so it is seated as kept */
        return 0;
    }
    self->attr_seen[slot].epoch = self->attr_epoch;
    self->attr_seen[slot].index = cur;
    return 0;
}

/* Extend the current attribute's source span to the cursor (a no-op unless
   locations are being captured). Called on leaving the name state and after each
   value delimiter, so the span ends past the last name or value code point. */
static void attr_end_here(th_tokenizer *self) {
    if (self->capture_locations) {
        self->attr_loc->end_line = self->line;
        self->attr_loc->end_col = self->col;
        self->attr_loc->end_off = self->pos;
    }
}

/* Per WHATWG, on leaving the attribute name state: if the token already carries
   an attribute with this exact name it is a duplicate-attribute parse error and
   the new attribute is dropped, so the first occurrence wins. The dropped slot's
   value is routed to the oom sink so the value states keep writing into valid
   storage. The first attribute of each tag bumps the epoch, which clears the
   duplicate index in O(1) without walking the table. */
static void finish_attr_name(th_tokenizer *self) {
    if (!self->capture_attributes) {
        return;
    }
    attr_end_here(self); /* a valueless attribute ends here; a value overwrites it */
    th_token *tok = &self->tok;
    Py_ssize_t cur = tok->attr_count - 1;
    if (cur == 0) {
        /* a tag's first attribute starts a fresh epoch, clearing the duplicate index in
           O(1); a 64-bit counter bumped once per tag cannot wrap in any real run */
        self->attr_epoch++;
    }
    tok->attrs[cur].name_hash = attr_name_hash(&tok->attrs[cur].name);
    if (attr_seen_probe(self, cur)) {
        tok_error(self, "duplicate-attribute");
        tok->attr_count = cur;
        self->attr = &self->oom_attr;
        self->attr_loc = &self->oom_attr_loc;
    }
}

/* When a start tag is emitted, remember its name for appropriate-end-tag
   checks; spec discards attributes on end tags but we keep the structure. */
static void remember_start_tag(th_tokenizer *self) {
    if (buf_copy(&self->last_tag, &self->tok.name) < 0) /* GCOVR_EXCL_BR_LINE: allocation failure */
        self->oom = 1;                                  /* GCOVR_EXCL_LINE: alloc-failure path */
}

/* The accumulated end-tag name matches the last start tag (appropriate end
   tag). Only such an end tag closes a raw-text/RCDATA/script element. */
static int appropriate_end_tag(th_tokenizer *self) {
    if (self->tok.name.len != self->last_tag.len) {
        return 0;
    }
    if (self->tok.name.kind != self->last_tag.kind) {
        return 0;
    }
    return memcmp(self->tok.name.data, self->last_tag.data, (size_t)(self->tok.name.len * self->tok.name.kind)) == 0;
}

static void text_begin(th_tokenizer *self) {
    if (!self->text_open) {
        self->text_open = 1;
        self->text_line = self->line;
        self->text_col = self->col;
    }
}

/* Open a text run at the marked '<', used when a tag-ish construct turns out to
   be text after its opening characters were consumed. The construct produced no
   markup token, so its source mark no longer needs protecting. */
static void text_begin_mark(th_tokenizer *self) {
    self->building = 0;
    if (!self->text_open) {
        self->text_open = 1;
        self->text_line = self->mark_line;
        self->text_col = self->mark_col;
    }
}

/* Append input[pos..stop) to the text buffer in one step, advancing the
   line/column counters by the run's newline structure. The plain-text states
   scan ahead for their next special character and move whole runs here instead
   of dispatching per character (html5ever and lexbor take the same fast path).
   newlines is how many '\n' the run holds and col the column the run leaves the
   cursor at (characters after its last newline); a newline-free run passes 0/0
   and only advances the column by its length. */
static void text_append_run_lc(th_tokenizer *self, Py_ssize_t stop, Py_ssize_t newlines, Py_ssize_t col) {
    Py_ssize_t count = stop - self->pos;
    text_begin(self);
    if (self->text.len == 0 && (self->slice_len == 0 || self->pos == self->slice_start + self->slice_len)) {
        /* still an untouched span of the input: extend the indices, copy nothing */
        if (self->slice_len == 0) {
            self->slice_start = self->pos;
        }
        self->slice_len += count;
    } else {
        text_materialize(self);
        copy_input_range(self, self->pos, count);
    }
    self->pos = stop;
    if (newlines > 0) {
        self->line += newlines;
        self->col = col;
    } else {
        self->col += count;
    }
}

/* Append a run guaranteed free of newlines (every plain-text state but DATA,
   whose scan stops at every newline). */
static void text_append_run(th_tokenizer *self, Py_ssize_t stop) {
    text_append_run_lc(self, stop, 0, 0);
}

static void init_markup(th_tokenizer *self, enum th_kind kind) {
    token_reset(&self->tok);
    self->tok.kind = kind;
    self->tok.line = self->mark_line;
    self->tok.col = self->mark_col;
    begin_markup_source(self);
}

static int buf_ascii_iequals(const th_buf *buf, const char *text, Py_ssize_t len) {
    if (buf->len != len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        if (lower_ascii(buf_read(buf, index)) != (Py_UCS4)(unsigned char)text[index]) {
            return 0;
        }
    }
    return 1;
}

static void pi_from_temp(th_tokenizer *self) {
    init_markup(self, TH_PI);
    /* only a target whose first character failed to allocate is empty, and its storage is still NULL */
    if (self->temp.len == 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return;                /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (buf_copy(&self->tok.name, &self->temp) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        self->oom = 1;                                /* GCOVR_EXCL_LINE: allocation-failure path */
    } /* GCOVR_EXCL_LINE: buffer allocation failure cannot be forced through the public API */
}

static void pi_temp_to_comment(th_tokenizer *self) {
    init_markup(self, TH_COMMENT);
    push(self, &self->tok.text, '?');
    for (Py_ssize_t index = 0; index < self->temp.len; index++) {
        push(self, &self->tok.text, buf_read(&self->temp, index));
    }
    self->eof_code = NULL;
}

/* Queue the CDATA section that just ended as one text token spanning its source, delimiters included. Only under
   capture_source, where the run before the section was flushed as it opened: a consumer copying tokens out verbatim
   would otherwise write the section's text bare, and its "<" would turn into markup. An empty section still yields a
   token, to carry its source. */
static void flush_cdata(th_tokenizer *self) {
    th_token *rec = &self->text_record;
    text_materialize(self);
    flush_text(self);
    if (self->queue_len == 0) {
        token_reset(rec);
        rec->kind = TH_TEXT;
        buf_reset(&rec->text);
        rec->line = self->line;
        rec->col = self->col;
        enqueue(self, rec);
    }
    rec->src_off = self->cdata_off;
    rec->src_span = self->pos - self->cdata_off;
    rec->has_source = 1;
}

/* Queue a TH_CHARREF token for an unresolved reference: the resolved code points
   (already decoded into self->ref) become its data, and [amp, amp + consumed) is
   its verbatim source. Flush any pending text run ahead of it so order holds. */
static void emit_charref(th_tokenizer *self, Py_ssize_t amp, Py_ssize_t consumed) {
    flush_text(self);
    th_token *rec = &self->charref_record;
    token_reset(rec);
    rec->kind = TH_CHARREF;
    th_buf swap = rec->text;
    rec->text = self->ref;
    self->ref = swap;
    buf_reset(&self->ref);
    rec->src_off = amp;
    rec->src_span = consumed;
    rec->has_source = 1;
    rec->line = self->ref_line;
    rec->col = self->ref_col;
    enqueue(self, rec);
}

/* Emit "</" plus the raw end-tag-name characters held in temp as text, used
   when a raw-text/RCDATA/script end tag turns out not to match. */
static void rawtext_fallback(th_tokenizer *self, enum state ret) {
    text_begin_mark(self);
    text_push(self, '<');
    text_push(self, '/');
    for (Py_ssize_t index = 0; index < self->temp.len; index++) {
        text_push(self, buf_read(&self->temp, index));
    }
    /* the speculative end tag turned out to be text, so no tag is open any more and an
       EOF here is not eof-in-tag */
    self->eof_code = NULL;
    self->state = ret;
}

static void finish_tag(th_tokenizer *self) {
    self->state = ST_DATA;
    /* interned once here for every consumer: the tree builder, the Tokenizer following open elements, the rewriter */
    const th_buf *name = &self->tok.name;
    uint64_t key = 0;
    uint16_t atom = TH_TAG_UNKNOWN; /* the table holds only ASCII names */
    if (name->kind == PyUnicode_1BYTE_KIND) {
        key = th_tag_key(name->data, name->len);
        atom = key != 0 ? th_tag_key_atom(key) : th_tag_hash_atom(name->data, name->len);
    }
    self->tok.name_key = key;
    self->tok.atom = atom;
    self->tok.tag_flags = th_tag_atom_flags[atom];
    if (self->capture_locations) {
        /* the cursor has just passed the closing '>', so it marks the tag's end span */
        self->tok.end_line = self->line;
        self->tok.end_col = self->col;
        self->tok.end_off = self->pos;
    }
    if (self->tok.kind == TH_START_TAG) {
        remember_start_tag(self);
    } else {
        /* the spec attaches both to the end tag's emission, not to any one state, and
           reports them at the '>' the cursor has just passed */
        if (self->tok.attr_count > 0) {
            tok_error_at(self, "end-tag-with-attributes", self->col - 1);
        }
        if (self->tok.self_closing) {
            tok_error_at(self, "end-tag-with-trailing-solidus", self->col - 1);
        }
    }
    emit_tok(self);
}

enum run_result { RUN_EMITTED, RUN_NEED_MORE, RUN_DONE };

/* Consume the current code point, keeping the line/column counters current.
   Branchless so call sites where the character is already known (and never a
   newline) carry no untakeable branch. */
#define CONSUME()                                                                                                      \
    do {                                                                                                               \
        Py_ssize_t nl = ch == '\n';                                                                                    \
        self->line += nl;                                                                                              \
        self->col = (self->col + 1) * (1 - nl);                                                                        \
        self->pos++;                                                                                                   \
    } while (0)

/* Remember the position of a '<' about to be consumed; tokens it opens and
   text fallbacks that re-emit it report this position (Token.line/col). */
/* The marked '<' opens a construct that may become a token whose source span
   starts here, so from now until it resolves to a token (emit_tok) or to text
   (text_begin_mark) its prefix must survive input compaction. */
#define MARK()                                                                                                         \
    do {                                                                                                               \
        self->mark_line = self->line;                                                                                  \
        self->mark_col = self->col;                                                                                    \
        self->mark_pos = self->pos;                                                                                    \
        self->building = 1;                                                                                            \
    } while (0)

/* These two always return, so they are plain blocks rather than do/while(0)
   wrappers: the dead loop-exit edge a while(0) leaves behind lands on the
   caller's closing brace and reads as an uncovered line. */
#define EOF_FLUSH()                                                                                                    \
    {                                                                                                                  \
        flush_text(self);                                                                                              \
        return RUN_DONE;                                                                                               \
    }

/* Emit the markup token and return to the data state; on the EOF paths the
   data state then reports DONE, so a token is never emitted twice. */
#define EMIT_MARKUP()                                                                                                  \
    {                                                                                                                  \
        self->state = ST_DATA;                                                                                         \
        emit_tok(self);                                                                                                \
        return RUN_EMITTED;                                                                                            \
    }

/* Give up on the doctype's remaining syntax. Clearing eof_code matters: the bogus
   DOCTYPE state emits its token at EOF without an eof-in-doctype error, where every
   state that leads here would have reported one. */
#define BOGUS_DOCTYPE()                                                                                                \
    {                                                                                                                  \
        self->eof_code = NULL;                                                                                         \
        self->state = ST_BOGUS_DOCTYPE;                                                                                \
        continue;                                                                                                      \
    }

#define TH_ONES UINT64_C(0x0101010101010101)
#define TH_HIGHS UINT64_C(0x8080808080808080)
#define TH_HASZERO(word) (((word) - TH_ONES) & ~(word) & TH_HIGHS)

/* The parse error a code point raises simply by being in the input stream, or NULL. The
   spec's preprocessing step reports these before tokenization looks at the character, so a
   separate scan finds them rather than any one state. NUL is absent on purpose: the states
   report it as unexpected-null-character. */
static const char *input_stream_error(Py_UCS4 cp) {
    if (cp >= 0xD800 && cp <= 0xDFFF) {
        return "surrogate-in-input-stream";
    }
    if ((cp >= 0xFDD0 && cp <= 0xFDEF) || (cp & 0xFFFE) == 0xFFFE) {
        return "noncharacter-in-input-stream";
    }
    if ((cp != 0 && cp < 0x20 && cp != 0x09 && cp != 0x0A && cp != 0x0C && cp != 0x0D) || (cp >= 0x7F && cp <= 0x9F)) {
        return "control-character-in-input-stream"; /* a control that is neither NUL nor ASCII whitespace */
    }
    return NULL;
}

#define TH_LOW7 UINT64_C(0x7F7F7F7F7F7F7F7F)

/* The high bit set in exactly the lanes whose byte is zero. TH_HASZERO answers whether any lane is one, but the borrow
   it relies on can light a neighbor's high bit too, so its result is a predicate and never a per-lane mask. */
static uint64_t bytes_zero(uint64_t word) {
    return ~(((word & TH_LOW7) + TH_LOW7) | word) & TH_HIGHS;
}

#define TH_BYTES_EQ(word, byte) bytes_zero((word) ^ (TH_ONES * (byte)))

/* Whether eight 1-byte code points can be stepped over whole: none raises a preprocessing error, and none breaks the
   line, so the column simply advances by eight. A byte below U+0020 has its top three bits clear, which is the test
   here; the tab, form feed, and the NUL every state reports for itself are the three that are ordinary text and so are
   masked back out. U+000A and U+000D stay in, because a block carrying one has to walk the characters that count the
   line. The C1 test matches a byte whose top three bits are 100 (U+0080..U+009F), and U+007F stands on its own.
   Latin-1 accents (U+00A0 and above) are not errors, so a page full of them still skips. */
static int block_skippable(uint64_t word) {
    uint64_t high_bits = word & (TH_ONES * 0xE0);
    uint64_t below_space = bytes_zero(high_bits);
    uint64_t ordinary = TH_BYTES_EQ(word, 0x00) | TH_BYTES_EQ(word, 0x09) | TH_BYTES_EQ(word, 0x0C);
    uint64_t c1 = TH_BYTES_EQ(high_bits, 0x80);
    return !((below_space & ~ordinary) | c1 | TH_BYTES_EQ(word, 0x7F));
}

void th_input_scan_init(th_input_scan *scan) {
    scan->line = 1;
    scan->col = 0;
    scan->after_cr = 0;
}

/* The offset the sweep starts at: past a U+000A that finishes the line break the previous chunk's
   trailing U+000D opened. */
static Py_ssize_t scan_resume(th_input_scan *scan, Py_UCS4 first) {
    if (!scan->after_cr) {
        return 0;
    }
    scan->after_cr = 0;
    return first == '\n';
}

#if defined(TH_SCAN_SSE2)
/* Whether sixteen bytes are all printable ASCII: no control, line break, NUL, or byte at or above 0x80, so each one
   only advances the column. The signed compares put every high byte below the range, since it reads negative. */
static int printable_ascii16(const Py_UCS1 *bytes) {
    __m128i block = _mm_loadu_si128((const __m128i *)bytes);
    __m128i printable =
        _mm_and_si128(_mm_cmpgt_epi8(block, _mm_set1_epi8(0x1F)), _mm_cmplt_epi8(block, _mm_set1_epi8(0x7F)));
    return _mm_movemask_epi8(printable) == 0xFFFF;
}
#endif

/* The preprocessing errors over 1-byte input, where the corpora live. */
static void input_errors_ucs1(th_input_scan *scan, const Py_UCS1 *bytes, Py_ssize_t len, th_error_sink *sink) {
    Py_ssize_t index = scan_resume(scan, bytes[0]);
    while (index < len) {
#if defined(TH_SCAN_SSE2)
        if (index + 16 <= len && printable_ascii16(bytes + index)) {
            index += 16;
            scan->col += 16;
            continue;
        }
#endif
        if (index + 8 <= len) {
            uint64_t word;
            memcpy(&word, bytes + index, sizeof(word));
            if (block_skippable(word)) {
                index += 8;
                scan->col += 8;
                continue;
            }
        }
        unsigned char byte = bytes[index];
        const char *code = input_stream_error(byte);
        if (code != NULL) {
            th_error_sink_push(sink, code, scan->line, scan->col);
        }
        /* the tokenizer reads a newline-normalized stream, so CRLF and a lone CR are one */
        if (byte == '\r') {
            if (index + 1 < len) {
                index += bytes[index + 1] == '\n';
            } else {
                scan->after_cr = 1; /* the U+000A that would pair with it can only arrive in the next chunk */
            }
            byte = '\n';
        }
        if (byte == '\n') {
            scan->line++;
            scan->col = 0;
        } else {
            scan->col++;
        }
        index++;
    }
}

void th_input_stream_errors_chunk(th_input_scan *scan, int kind, const void *data, Py_ssize_t len,
                                  th_error_sink *sink) {
    if (len == 0) { /* an empty chunk decides nothing: a pending U+000D still awaits the next chunk's first byte */
        return;
    }
    if (kind == PyUnicode_1BYTE_KIND) {
        input_errors_ucs1(scan, data, len, sink);
        return;
    }
    Py_ssize_t index = scan_resume(scan, PyUnicode_READ(kind, data, 0));
    while (index < len) {
        Py_UCS4 cp = PyUnicode_READ(kind, data, index);
        const char *code = input_stream_error(cp);
        if (code != NULL) {
            th_error_sink_push(sink, code, scan->line, scan->col);
        }
        if (cp == '\r') {
            if (index + 1 < len) {
                index += PyUnicode_READ(kind, data, index + 1) == '\n';
            } else {
                scan->after_cr = 1;
            }
            cp = '\n';
        }
        if (cp == '\n') {
            scan->line++;
            scan->col = 0;
        } else {
            scan->col++;
        }
        index++;
    }
}

void th_input_stream_errors(int kind, const void *data, Py_ssize_t len, th_error_sink *sink) {
    th_input_scan scan;
    th_input_scan_init(&scan);
    th_input_stream_errors_chunk(&scan, kind, data, len, sink);
}

/* Merge the preprocessing errors into the tokenizer's, both already in document order. A
   preprocessing error precedes a tokenizer error at the same position, because the spec
   reports it before the tokenizer consumes the character. */
int th_error_sink_merge(th_error_sink *dst, const th_error_sink *src) {
    if (th_error_sink_failed(dst) || th_error_sink_failed(src)) { /* GCOVR_EXCL_BR_LINE: only an allocation fails */
        return -1;                                                /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (src->len == 0) {
        return 0;
    }
    Py_ssize_t total = dst->len + src->len;
    th_parse_error *merged = PyMem_New(th_parse_error, total); /* GCOVR_EXCL_BR_LINE: the size-overflow guard needs a
                                                                  count no allocation could hold */
    if (merged == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t out = 0, from_input = 0, from_tokenizer = 0;
    while (from_input < src->len || from_tokenizer < dst->len) {
        int take_input = from_tokenizer == dst->len;
        if (!take_input && from_input < src->len) {
            const th_parse_error *input = &src->items[from_input];
            const th_parse_error *tokenized = &dst->items[from_tokenizer];
            take_input =
                input->line < tokenized->line || (input->line == tokenized->line && input->col <= tokenized->col);
        }
        merged[out++] = take_input ? src->items[from_input++] : dst->items[from_tokenizer++];
    }
    PyMem_Free(dst->items);
    dst->items = merged;
    dst->len = total;
    dst->cap = total;
    return 0;
}

/* Find the first of up to four stop bytes (duplicates allowed) in the 1-byte
   input from position index on. A vector loop skips 16-byte blocks containing
   no stop byte (NEON or SSE2, the same shape html5ever's data-state fast path
   uses), falling back to the eight-byte SWAR scan escape.c uses elsewhere;
   the scalar tail then pinpoints the stop, comparing with bitwise or so every
   lane is one branch. */
static Py_ssize_t scan_stops_ucs1(const th_tokenizer *self, Py_ssize_t index, Py_UCS1 s1, Py_UCS1 s2, Py_UCS1 s3,
                                  Py_UCS1 s4) {
    const Py_UCS1 *data = (const Py_UCS1 *)self->input.data;
    Py_ssize_t len = self->input.len;
#if defined(TH_SCAN_NEON)
    uint8x16_t v1 = vdupq_n_u8(s1), v2 = vdupq_n_u8(s2), v3 = vdupq_n_u8(s3), v4 = vdupq_n_u8(s4);
    while (index + 16 <= len) {
        uint8x16_t block = vld1q_u8(data + index);
        uint8x16_t hit = vorrq_u8(vorrq_u8(vceqq_u8(block, v1), vceqq_u8(block, v2)),
                                  vorrq_u8(vceqq_u8(block, v3), vceqq_u8(block, v4)));
        if (vmaxvq_u8(hit)) {
            break;
        }
        index += 16;
    }
#elif defined(TH_SCAN_SSE2)
    __m128i v1 = _mm_set1_epi8((char)s1), v2 = _mm_set1_epi8((char)s2);
    __m128i v3 = _mm_set1_epi8((char)s3), v4 = _mm_set1_epi8((char)s4);
    while (index + 16 <= len) {
        __m128i block = _mm_loadu_si128((const __m128i *)(data + index));
        __m128i hit = _mm_or_si128(_mm_or_si128(_mm_cmpeq_epi8(block, v1), _mm_cmpeq_epi8(block, v2)),
                                   _mm_or_si128(_mm_cmpeq_epi8(block, v3), _mm_cmpeq_epi8(block, v4)));
        if (_mm_movemask_epi8(hit)) {
            break;
        }
        index += 16;
    }
#else
    uint64_t m1 = TH_ONES * s1, m2 = TH_ONES * s2, m3 = TH_ONES * s3, m4 = TH_ONES * s4;
    while (index + 8 <= len) {
        uint64_t word;
        memcpy(&word, data + index, sizeof(word));
        if (TH_HASZERO(word ^ m1) | TH_HASZERO(word ^ m2) | TH_HASZERO(word ^ m3) | TH_HASZERO(word ^ m4)) {
            break;
        }
        index += 8;
    }
#endif
    while (index < len && !((data[index] == s1) | (data[index] == s2) | (data[index] == s3) | (data[index] == s4))) {
        index++;
    }
    return index;
}

#if defined(TH_SCAN_NEON)
static TH_NOINLINE Py_ssize_t scan_data_ucs1_neon_long(const th_tokenizer *self, Py_ssize_t index, Py_ssize_t newlines,
                                                       Py_ssize_t *out_newlines, Py_ssize_t *out_last_nl) {
    const Py_UCS1 *data = (const Py_UCS1 *)self->input.data;
    Py_ssize_t len = self->input.len;
    uint8x16_t amp = vdupq_n_u8('&'), lt = vdupq_n_u8('<'), nlv = vdupq_n_u8('\n');

    while (index + 32 <= len) {
        uint8x16_t left = vld1q_u8(data + index);
        uint8x16_t left_hit = vorrq_u8(vorrq_u8(vceqq_u8(left, amp), vceqq_u8(left, lt)), vceqzq_u8(left));
        if (vmaxvq_u8(left_hit)) {
            goto scalar_tail;
        }
        newlines += vaddvq_u8(vshrq_n_u8(vceqq_u8(left, nlv), 7));

        uint8x16_t right = vld1q_u8(data + index + 16);
        uint8x16_t right_hit = vorrq_u8(vorrq_u8(vceqq_u8(right, amp), vceqq_u8(right, lt)), vceqzq_u8(right));
        if (vmaxvq_u8(right_hit)) {
            index += 16;
            goto scalar_tail;
        }
        newlines += vaddvq_u8(vshrq_n_u8(vceqq_u8(right, nlv), 7));
        index += 32;
    }
    while (index + 16 <= len) {
        uint8x16_t block = vld1q_u8(data + index);
        if (vmaxvq_u8(vorrq_u8(vorrq_u8(vceqq_u8(block, amp), vceqq_u8(block, lt)), vceqzq_u8(block)))) {
            goto scalar_tail;
        }
        newlines += vaddvq_u8(vshrq_n_u8(vceqq_u8(block, nlv), 7)); /* 0xFF >> 7 == 1 per match */
        index += 16;
    }

scalar_tail:
    while (index < len && data[index] != '&' && data[index] != '<' && data[index] != 0) {
        newlines += data[index] == '\n';
        index++;
    }
    *out_newlines = newlines;
    Py_ssize_t last_nl = -1;
    if (newlines > 0) {
        last_nl = index - 1;
        while (data[last_nl] != '\n') {
            last_nl--;
        }
    }
    *out_last_nl = last_nl;
    return index;
}
#elif defined(TH_SCAN_SSE2)
static TH_NOINLINE Py_ssize_t scan_data_ucs1_sse2_long(const th_tokenizer *self, Py_ssize_t index, Py_ssize_t newlines,
                                                       Py_ssize_t *out_newlines, Py_ssize_t *out_last_nl) {
    const Py_UCS1 *data = (const Py_UCS1 *)self->input.data;
    Py_ssize_t len = self->input.len;
    __m128i amp = _mm_set1_epi8('&'), lt = _mm_set1_epi8('<'), nlv = _mm_set1_epi8('\n');
    __m128i onesv = _mm_set1_epi8(1), zerov = _mm_setzero_si128();

    /* a NUL stops the block as '&' and '<' do: the data state reports it, so it must not be scanned past */
    while (index + 32 <= len) {
        __m128i left = _mm_loadu_si128((const __m128i *)(data + index));
        __m128i left_hit = _mm_or_si128(_mm_or_si128(_mm_cmpeq_epi8(left, amp), _mm_cmpeq_epi8(left, lt)),
                                        _mm_cmpeq_epi8(left, zerov));
        if (_mm_movemask_epi8(left_hit)) {
            goto scalar_tail;
        }
        __m128i ones = _mm_and_si128(_mm_cmpeq_epi8(left, nlv), onesv);
        __m128i sums = _mm_sad_epu8(ones, zerov);
        newlines += _mm_cvtsi128_si32(sums) + _mm_extract_epi16(sums, 4);

        __m128i right = _mm_loadu_si128((const __m128i *)(data + index + 16));
        __m128i right_hit = _mm_or_si128(_mm_or_si128(_mm_cmpeq_epi8(right, amp), _mm_cmpeq_epi8(right, lt)),
                                         _mm_cmpeq_epi8(right, zerov));
        if (_mm_movemask_epi8(right_hit)) {
            index += 16;
            goto scalar_tail;
        }
        ones = _mm_and_si128(_mm_cmpeq_epi8(right, nlv), onesv);
        sums = _mm_sad_epu8(ones, zerov);
        newlines += _mm_cvtsi128_si32(sums) + _mm_extract_epi16(sums, 4);
        index += 32;
    }
    while (index + 16 <= len) {
        __m128i block = _mm_loadu_si128((const __m128i *)(data + index));
        if (_mm_movemask_epi8(_mm_or_si128(_mm_or_si128(_mm_cmpeq_epi8(block, amp), _mm_cmpeq_epi8(block, lt)),
                                           _mm_cmpeq_epi8(block, _mm_setzero_si128())))) {
            goto scalar_tail;
        }
        /* sum one-per-newline across the lanes with SAD (escape.c's reduction), so
           the count needs no popcount intrinsic MSVC lacks */
        __m128i ones = _mm_and_si128(_mm_cmpeq_epi8(block, nlv), onesv);
        __m128i sums = _mm_sad_epu8(ones, zerov);
        newlines += _mm_cvtsi128_si32(sums) + _mm_extract_epi16(sums, 4);
        index += 16;
    }

scalar_tail:
    while (index < len && data[index] != '&' && data[index] != '<' && data[index] != 0) {
        newlines += data[index] == '\n';
        index++;
    }
    *out_newlines = newlines;
    Py_ssize_t last_nl = -1;
    if (newlines > 0) {
        last_nl = index - 1;
        while (data[last_nl] != '\n') {
            last_nl--;
        }
    }
    *out_last_nl = last_nl;
    return index;
}
#endif

/* The DATA-state text scan: find the next '&' or '<' from index on while folding
   in line/column tracking, so a multi-line prose run between tags is one vector
   sweep rather than one scan per wrapped line. *out_newlines receives how many
   newlines the run [index, return) holds, and *out_last_nl the index of its last
   newline (-1 when none), from which the caller derives the ending column. The
   per-block newline count is a SIMD population count; the last newline alone
   needs a position, found by a short backward scan bounded by the final line. */
static Py_ssize_t scan_data_ucs1(const th_tokenizer *self, Py_ssize_t index, Py_ssize_t *out_newlines,
                                 Py_ssize_t *out_last_nl) {
    const Py_UCS1 *data = (const Py_UCS1 *)self->input.data;
    Py_ssize_t len = self->input.len;
    Py_ssize_t newlines = 0;
#if defined(TH_SCAN_NEON)
    uint8x16_t amp = vdupq_n_u8('&'), lt = vdupq_n_u8('<'), nlv = vdupq_n_u8('\n');
    while (index + 16 <= len) {
        uint8x16_t block = vld1q_u8(data + index);
        if (vmaxvq_u8(vorrq_u8(vorrq_u8(vceqq_u8(block, amp), vceqq_u8(block, lt)), vceqzq_u8(block)))) {
            break;
        }
        newlines += vaddvq_u8(vshrq_n_u8(vceqq_u8(block, nlv), 7)); /* 0xFF >> 7 == 1 per match */
        index += 16;
        if (index + 32 <= len) {
            return scan_data_ucs1_neon_long(self, index, newlines, out_newlines, out_last_nl);
        }
    }
#elif defined(TH_SCAN_SSE2)
    __m128i amp = _mm_set1_epi8('&'), lt = _mm_set1_epi8('<'), nlv = _mm_set1_epi8('\n');
    while (index + 16 <= len) {
        __m128i block = _mm_loadu_si128((const __m128i *)(data + index));
        if (_mm_movemask_epi8(_mm_or_si128(_mm_or_si128(_mm_cmpeq_epi8(block, amp), _mm_cmpeq_epi8(block, lt)),
                                           _mm_cmpeq_epi8(block, _mm_setzero_si128())))) {
            break;
        }
        /* sum one-per-newline across the lanes with SAD (escape.c's reduction), so
           the count needs no popcount intrinsic MSVC lacks */
        __m128i ones = _mm_and_si128(_mm_cmpeq_epi8(block, nlv), _mm_set1_epi8(1));
        __m128i sums = _mm_sad_epu8(ones, _mm_setzero_si128());
        newlines += _mm_cvtsi128_si32(sums) + _mm_extract_epi16(sums, 4);
        index += 16;
        if (index + 32 <= len) {
            return scan_data_ucs1_sse2_long(self, index, newlines, out_newlines, out_last_nl);
        }
    }
#else
    uint64_t amp = TH_ONES * '&', lt = TH_ONES * '<', nlv = TH_ONES * '\n';
    while (index + 8 <= len) {
        uint64_t word;
        memcpy(&word, data + index, sizeof(word));
        if (TH_HASZERO(word ^ amp) | TH_HASZERO(word ^ lt) | TH_HASZERO(word)) {
            break;
        }
        /* summing the lanes needs a mask that is exact per lane, which TH_HASZERO is not */
        newlines += (Py_ssize_t)(((bytes_zero(word ^ nlv) >> 7) * TH_ONES) >> 56);
        index += 8;
    }
#endif
    while (index < len && data[index] != '&' && data[index] != '<' && data[index] != 0) {
        newlines += data[index] == '\n';
        index++;
    }
    *out_newlines = newlines;
    /* newlines > 0 guarantees a '\n' lies in [start, index), so the backward walk
       is bounded by that newline and needs no explicit start guard (the same
       guaranteed-terminator pattern th_node_doctype_ids uses). */
    Py_ssize_t last_nl = -1;
    if (newlines > 0) {
        last_nl = index - 1;
        while (data[last_nl] != '\n') {
            last_nl--;
        }
    }
    *out_last_nl = last_nl;
    return index;
}

/* The 2-byte twin of scan_data_ucs1. A document turns 2-byte over a single code point past U+00FF, so most of its
   text is still ASCII prose that wraps over many lines; without the newline folding every wrapped line costs a scan,
   a text_push for the newline, and a fresh scan. The vector loop tests eight units per block and counts the newlines
   with the same SAD reduction, as the high byte of each 0/1 unit is zero. */
static Py_ssize_t scan_data_ucs2(const th_tokenizer *self, Py_ssize_t index, Py_ssize_t *out_newlines,
                                 Py_ssize_t *out_last_nl) {
    const Py_UCS2 *data = (const Py_UCS2 *)self->input.data;
    Py_ssize_t len = self->input.len;
    Py_ssize_t newlines = 0;
#if defined(TH_SCAN_NEON)
    uint16x8_t amp = vdupq_n_u16('&'), lt = vdupq_n_u16('<'), nlv = vdupq_n_u16('\n');
    while (index + 8 <= len) {
        uint16x8_t block = vld1q_u16(data + index);
        if (vmaxvq_u16(vorrq_u16(vorrq_u16(vceqq_u16(block, amp), vceqq_u16(block, lt)), vceqzq_u16(block)))) {
            break;
        }
        newlines += vaddvq_u16(vshrq_n_u16(vceqq_u16(block, nlv), 15));
        index += 8;
    }
#elif defined(TH_SCAN_SSE2)
    __m128i amp = _mm_set1_epi16('&'), lt = _mm_set1_epi16('<'), nlv = _mm_set1_epi16('\n');
    __m128i onesv = _mm_set1_epi16(1), zerov = _mm_setzero_si128();
    while (index + 8 <= len) {
        __m128i block = _mm_loadu_si128((const __m128i *)(data + index));
        if (_mm_movemask_epi8(_mm_or_si128(_mm_or_si128(_mm_cmpeq_epi16(block, amp), _mm_cmpeq_epi16(block, lt)),
                                           _mm_cmpeq_epi16(block, zerov)))) {
            break;
        }
        __m128i sums = _mm_sad_epu8(_mm_and_si128(_mm_cmpeq_epi16(block, nlv), onesv), zerov);
        newlines += _mm_cvtsi128_si32(sums) + _mm_extract_epi16(sums, 4);
        index += 8;
    }
#endif
    while (index < len && data[index] != '&' && data[index] != '<' && data[index] != 0) {
        newlines += data[index] == '\n';
        index++;
    }
    *out_newlines = newlines;
    Py_ssize_t last_nl = -1;
    if (newlines > 0) {
        last_nl = index - 1;
        while (data[last_nl] != '\n') {
            last_nl--;
        }
    }
    *out_last_nl = last_nl;
    return index;
}

/* The 2-byte twin of scan_stops_ucs1: the stop set is ASCII, so a code point
   that is not a stop never equals one of the narrow comparands. */
static Py_ssize_t scan_stops_ucs2(const th_tokenizer *self, Py_ssize_t index, Py_UCS2 s1, Py_UCS2 s2, Py_UCS2 s3,
                                  Py_UCS2 s4) {
    const Py_UCS2 *data = (const Py_UCS2 *)self->input.data;
    Py_ssize_t len = self->input.len;
#if defined(TH_SCAN_NEON)
    uint16x8_t v1 = vdupq_n_u16(s1), v2 = vdupq_n_u16(s2), v3 = vdupq_n_u16(s3), v4 = vdupq_n_u16(s4);
    while (index + 8 <= len) {
        uint16x8_t block = vld1q_u16(data + index);
        uint16x8_t hit = vorrq_u16(vorrq_u16(vceqq_u16(block, v1), vceqq_u16(block, v2)),
                                   vorrq_u16(vceqq_u16(block, v3), vceqq_u16(block, v4)));
        if (vmaxvq_u16(hit)) {
            break;
        }
        index += 8;
    }
#elif defined(TH_SCAN_SSE2)
    __m128i v1 = _mm_set1_epi16((short)s1), v2 = _mm_set1_epi16((short)s2);
    __m128i v3 = _mm_set1_epi16((short)s3), v4 = _mm_set1_epi16((short)s4);
    while (index + 8 <= len) {
        __m128i block = _mm_loadu_si128((const __m128i *)(data + index));
        __m128i hit = _mm_or_si128(_mm_or_si128(_mm_cmpeq_epi16(block, v1), _mm_cmpeq_epi16(block, v2)),
                                   _mm_or_si128(_mm_cmpeq_epi16(block, v3), _mm_cmpeq_epi16(block, v4)));
        if (_mm_movemask_epi8(hit)) {
            break;
        }
        index += 8;
    }
#endif
    while (index < len && !((data[index] == s1) | (data[index] == s2) | (data[index] == s3) | (data[index] == s4))) {
        index++;
    }
    return index;
}

/* The 4-byte twin of scan_stops_ucs1. */
static Py_ssize_t scan_stops_ucs4(const th_tokenizer *self, Py_ssize_t index, Py_UCS4 s1, Py_UCS4 s2, Py_UCS4 s3,
                                  Py_UCS4 s4) {
    const Py_UCS4 *data = (const Py_UCS4 *)self->input.data;
    Py_ssize_t len = self->input.len;
#if defined(TH_SCAN_NEON)
    uint32x4_t v1 = vdupq_n_u32(s1), v2 = vdupq_n_u32(s2), v3 = vdupq_n_u32(s3), v4 = vdupq_n_u32(s4);
    while (index + 4 <= len) {
        uint32x4_t block = vld1q_u32(data + index);
        uint32x4_t hit = vorrq_u32(vorrq_u32(vceqq_u32(block, v1), vceqq_u32(block, v2)),
                                   vorrq_u32(vceqq_u32(block, v3), vceqq_u32(block, v4)));
        if (vmaxvq_u32(hit)) {
            break;
        }
        index += 4;
    }
#elif defined(TH_SCAN_SSE2)
    __m128i v1 = _mm_set1_epi32((int)s1), v2 = _mm_set1_epi32((int)s2);
    __m128i v3 = _mm_set1_epi32((int)s3), v4 = _mm_set1_epi32((int)s4);
    while (index + 4 <= len) {
        __m128i block = _mm_loadu_si128((const __m128i *)(data + index));
        __m128i hit = _mm_or_si128(_mm_or_si128(_mm_cmpeq_epi32(block, v1), _mm_cmpeq_epi32(block, v2)),
                                   _mm_or_si128(_mm_cmpeq_epi32(block, v3), _mm_cmpeq_epi32(block, v4)));
        if (_mm_movemask_epi8(hit)) {
            break;
        }
        index += 4;
    }
#endif
    while (index < len && !((data[index] == s1) | (data[index] == s2) | (data[index] == s3) | (data[index] == s4))) {
        index++;
    }
    return index;
}

/* Keep the rare PI grammar out of all three width-specialized hot loops. */
static TH_NOINLINE enum run_result run_pi(th_tokenizer *self) {
    for (;;) {
        if (self->pos >= self->input.len) {
            if (!self->eof) {
                return RUN_NEED_MORE;
            }
            if (self->state == ST_BOGUS_COMMENT) {
                self->state = ST_DATA;
                emit_tok(self);
                return RUN_EMITTED;
            }
            if (!self->eof_reported) {
                tok_error(self, self->eof_code);
                self->eof_reported = 1;
            }
            self->building = 0;
            self->eof_code = NULL;
            flush_text(self);
            return RUN_DONE;
        }

        Py_UCS4 ch = buf_read(&self->input, self->pos);
        switch (self->state) { /* GCOVR_EXCL_BR_LINE: called only for the PI states and their bogus-comment fallback */
        case ST_PI_OPEN:
            if (is_ascii_alpha(ch) || ch == '_') {
                self->state = ST_PI_TARGET;
                continue;
            }
            tok_error(self, "invalid-first-character-of-processing-instruction-target");
            pi_temp_to_comment(self);
            self->state = ST_BOGUS_COMMENT;
            continue;

        case ST_PI_TARGET:
            if (is_space(ch) || ch == '?' || ch == '>') {
                if (buf_ascii_iequals(&self->temp, "xml", 3) || buf_ascii_iequals(&self->temp, "xml-stylesheet", 14)) {
                    tok_error(self, "disallowed-processing-instruction-target");
                    pi_temp_to_comment(self);
                    self->state = ST_BOGUS_COMMENT;
                    continue;
                }
                pi_from_temp(self);
                self->state = ST_AFTER_PI_TARGET;
                continue;
            }
            if (is_ascii_alpha(ch) || (ch >= '0' && ch <= '9') || ch == '-' || ch == '_') {
                push(self, &self->temp, ch);
                goto consume;
            }
            tok_error(self, "invalid-processing-instruction-target");
            pi_temp_to_comment(self);
            self->state = ST_BOGUS_COMMENT;
            continue;

        case ST_AFTER_PI_TARGET:
            if (is_space(ch)) {
                goto consume;
            }
            self->state = ST_PI_DATA;
            continue;

        case ST_PI_DATA:
            if (ch == '?') {
                self->state = ST_PI_QUESTIONABLE;
                goto consume;
            }
            if (ch == '>') {
                goto emit;
            }
            push(self, &self->tok.text, ch);
            goto consume;

        case ST_PI_QUESTIONABLE:
            if (ch == '>') {
                goto emit;
            }
            push(self, &self->tok.text, '?');
            self->state = ST_PI_DATA;
            continue;

        default: /* ST_BOGUS_COMMENT after a target error */
            if (ch == '>') {
                goto emit;
            }
            if (ch == 0) {
                tok_error(self, "unexpected-null-character");
            }
            push(self, &self->tok.text, ch == 0 ? REPLACEMENT : ch);
            goto consume;
        }

    consume:
        {
            Py_ssize_t newline = ch == '\n';
            self->line += newline;
            self->col = (self->col + 1) * (1 - newline);
            self->pos++;
            continue;
        }
    emit:
        self->pos++;
        self->col++;
        self->state = ST_DATA;
        emit_tok(self);
        return RUN_EMITTED;
    }
}

/* Stamp the tokenizer core once per input storage width. */
#define TH_NAME(name) name##_ucs1
#define TH_CHAR Py_UCS1
#define TH_SCAN scan_stops_ucs1
#define TH_SCAN_DATA scan_data_ucs1
#include "tokenizer/statemachine_run.h"
#undef TH_NAME
#undef TH_CHAR
#undef TH_SCAN
#undef TH_SCAN_DATA

#define TH_NAME(name) name##_ucs2
#define TH_CHAR Py_UCS2
#define TH_SCAN scan_stops_ucs2
#define TH_SCAN_DATA scan_data_ucs2
#include "tokenizer/statemachine_run.h"
#undef TH_NAME
#undef TH_CHAR
#undef TH_SCAN
#undef TH_SCAN_DATA

#define TH_NAME(name) name##_ucs4
#define TH_CHAR Py_UCS4
#define TH_SCAN scan_stops_ucs4
#include "tokenizer/statemachine_run.h"
#undef TH_NAME
#undef TH_CHAR
#undef TH_SCAN

static enum run_result run(th_tokenizer *self) {
    if (self->input.kind == PyUnicode_1BYTE_KIND) {
        return run_ucs1(self);
    }
    if (self->input.kind == PyUnicode_2BYTE_KIND) {
        return run_ucs2(self);
    }
    return run_ucs4(self);
}

enum th_step th_tok_next(th_tokenizer *self, th_token **out) {
    if (self->returned != NULL) {
        token_reset(self->returned);
        self->returned = NULL;
    }
    for (;;) {
        if (self->oom) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return TH_STEP_ERROR; /* GCOVR_EXCL_LINE: the only step error is an out-of-memory condition */
        }
        if (self->queue_len > 0) {
            th_token *tok = self->queue[self->queue_head];
            self->queue_head = (self->queue_head + 1) % 2;
            self->queue_len--;
            self->returned = tok;
            *out = tok;
            return TH_STEP_TOKEN;
        }
        if (self->done) {
            return TH_STEP_DONE;
        }
        switch (run(self)) { /* GCOVR_EXCL_BR_LINE: enum-complete switch; the out-of-range edge is unreachable */
        case RUN_NEED_MORE:
            return TH_STEP_NEED_MORE;
        case RUN_DONE:
            self->done = 1;
            continue;
        case RUN_EMITTED:
            continue;
        }
    }
}
