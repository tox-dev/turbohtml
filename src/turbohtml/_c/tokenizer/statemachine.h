/* WHATWG HTML tokenizer state machine: pure C, no Python objects.

   This file is the algorithm. It reads code points from an internal buffer and
   emits token records through a small queue; it never creates PyObjects (only
   PyMem allocations for its growable buffers). The Python layer in
   tokenizer/tokenizer.c owns an instance, feeds it code points, and turns the
   emitted records into Token objects. Keeping the machine free of Python lets
   it be read straight against the spec and tested in isolation.

   The machine is resumable: feed() appends code points and steps until it runs
   out of input, suspending mid-token if necessary; close() supplies the
   end-of-file signal that flushes the final token. State, the token under
   construction, and all lookahead live in th_tokenizer across calls. */

#ifndef TURBOHTML_TOKENIZER_SM_H
#define TURBOHTML_TOKENIZER_SM_H

#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include "core/vec.h"

/* Emitted token kinds. Character tokens are coalesced into TEXT runs, except
   when resolve_references is off and a reference becomes its own TH_CHARREF. */
enum th_kind {
    TH_TEXT,
    TH_START_TAG,
    TH_END_TAG,
    TH_COMMENT,
    TH_DOCTYPE,
    TH_CHARREF,
    TH_PI,
};

/* Growable code-point buffer stored at the narrowest PyUnicode kind its
   content needs, so ASCII data stays one byte per character end to end.
   data may be NULL while len == 0; cap is in bytes. */
typedef struct {
    void *data;
    Py_ssize_t len;
    Py_ssize_t cap;
    int kind; /* PyUnicode_{1,2,4}BYTE_KIND */
} th_buf;

/* The storage width a code point needs; matches the PyUnicode kind values. Kept
   with th_buf (not in the Python-free core/ascii.h) because it reads the CPython
   PyUnicode kind constants the width-tagged buffers are stored at. */
static inline int ucs_width(Py_UCS4 ch) {
    return ch < 0x100 ? PyUnicode_1BYTE_KIND : ch < 0x10000 ? PyUnicode_2BYTE_KIND : PyUnicode_4BYTE_KIND;
}

static inline Py_UCS4 buf_read(const th_buf *buf, Py_ssize_t index) {
    return PyUnicode_READ(buf->kind, buf->data, index);
}

static inline void buf_write(th_buf *buf, Py_ssize_t index, Py_UCS4 ch) {
    PyUnicode_WRITE(buf->kind, buf->data, index, ch);
}

typedef struct {
    th_buf name;
    th_buf value;
    int has_value;      /* 0 for a valueless attribute (maps to None in Python) */
    uint32_t name_hash; /* hash of the name in the duplicate index's current mode, set when the index probes it */
} th_attr;

/* Source span of one attribute, allocated only while capture_locations is on. */
typedef struct {
    Py_ssize_t name_line, name_col, name_off;
    Py_ssize_t end_line, end_col, end_off;
} th_attr_loc;

/* One completed token. Buffers are owned and reused across tokens via reset;
   the Python layer copies what it needs out of them when it builds a Token.
   A TEXT token that is an untouched span of the input carries is_slice with
   src_start/src_len instead of filling text; resolve it against
   th_tok_input_data before the next th_tok_next call. */
typedef struct {
    enum th_kind kind;
    int is_slice;
    Py_ssize_t src_start;
    Py_ssize_t src_len;
    th_buf name; /* tag name (lowercased) or DOCTYPE name */
    /* The machine interns name to an atom (data/tag_atom.h) once per tag token
       and caches it here with its category flags, so the tree builder, the
       Tokenizer and the rewriter read a field instead of re-interning the same
       name. Meaningful only for start/end tags. */
    uint16_t atom;
    uint8_t tag_flags;
    uint64_t name_key; /* name packed by th_tag_key, 0 for one it does not pack; set with atom */
    th_buf text;       /* TEXT run or COMMENT data */
    th_attr *attrs;
    th_attr_loc *attr_locs;
    Py_ssize_t attr_count;
    Py_ssize_t attr_cap;
    int self_closing;
    int self_closing_acknowledged;
    /* DOCTYPE only */
    th_buf public_id;
    th_buf system_id;
    int has_public_id;
    int has_system_id;
    int force_quirks;
    /* Verbatim source span: the input slice [src_off, src_off + src_span) the
       token came from. Set for a TH_CHARREF (the raw reference text) always, and
       when capture_source is on for a markup token (the raw tag/comment/doctype
       source) and for the text of a CDATA section (the section, delimiters
       included). has_source gates whether Token.source resolves a string. */
    Py_ssize_t src_off;
    Py_ssize_t src_span;
    int has_source;
    /* 1-based source position where the token began */
    Py_ssize_t line;
    Py_ssize_t col;
    /* Source position just past the tag's closing '>' (its end span), filled only
       for start/end tags while capture_locations is on; the tag's start span is
       line/col and src_off. */
    Py_ssize_t end_line, end_col, end_off;
} th_token;

/* One reported WHATWG parse error: a static error-code string (so reporting
   never allocates the code) and the 1-based line / 0-based column where the
   machine detected it, matching Token.line / Token.col. */
typedef struct {
    const char *code;
    Py_ssize_t line;
    Py_ssize_t col;
} th_parse_error;

/* A growable sink the tokenizer and tree builder append parse errors to. A
   zeroed sink is a valid empty one; the owner frees items with PyMem_Free.
   A negative cap records a dropped error, so a reader fails instead of handing
   back an incomplete list, and checking it once at the end keeps every push site
   as cheap as a push that cannot fail. The flag reuses cap because a separate
   field would grow th_tree past pymalloc's 512-byte small-object limit. */
typedef struct {
    th_parse_error *items;
    Py_ssize_t len;
    Py_ssize_t cap;
} th_error_sink;

static inline int th_error_sink_failed(const th_error_sink *sink) {
    return sink->cap < 0;
}

/* Append one error to a sink, growing it as needed; -1 on allocation failure,
   after which the sink refuses every append and th_error_sink_failed reports it.
   Inline for the XML parser: called out of line from its hot name reader, the push
   cost parse-xml 8,400 instructions a call. */
static inline int th_error_sink_append(th_error_sink *sink, const char *code, Py_ssize_t line, Py_ssize_t col) {
    /* a failed sink's negative cap sends every append here, where the first check refuses it */
    if (sink->len >= sink->cap) {
        if (th_error_sink_failed(sink)) { /* GCOVR_EXCL_BR_LINE: a sink fails only on allocation failure */
            return -1;                    /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)(sink->cap + 1), (size_t)sink->cap, 8, sizeof(th_parse_error), &cap, &bytes);
        if (!grew) {        /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            sink->cap = -1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return -1;      /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        th_parse_error *grown = PyMem_Realloc(sink->items, bytes);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            sink->cap = -1;  /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
            return -1;       /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
        }
        sink->items = grown;
        sink->cap = (Py_ssize_t)cap;
    }
    sink->items[sink->len++] = (th_parse_error){code, line, col};
    return 0;
}

/* th_error_sink_append out of line, for the tokenizer states and the preprocessing scan:
   inlined there, its failure handling shifted register allocation in their hot loops and
   cost tokenize 6,700 instructions a call. Shared so the tree builder reports its
   construction errors into the same sink the tokenizer fills. */
int th_error_sink_push(th_error_sink *sink, const char *code, Py_ssize_t line, Py_ssize_t col);

/* Release a sink's storage and reset it to empty. */
void th_error_sink_free(th_error_sink *sink);

/* Report the WHATWG preprocessing parse errors -- a control, noncharacter, or surrogate
   code point anywhere in the input -- into sink, in document order. The tokenizer states
   never see these: the spec raises them as the input stream is read. */
void th_input_stream_errors(int kind, const void *data, Py_ssize_t len, th_error_sink *sink);

/* Where the preprocessing scan stands, so a streamed input can be swept a chunk at a time.
   after_cr remembers that the last chunk ended on U+000D: the tokenizer reads a
   newline-normalized stream, so a U+000A opening the next chunk finishes that one break
   rather than starting another. */
typedef struct {
    Py_ssize_t line;
    Py_ssize_t col;
    int after_cr;
} th_input_scan;

/* Seed a scan at the first code point of a document: line 1, column 0. */
void th_input_scan_init(th_input_scan *scan);

/* Sweep one chunk, appending its preprocessing errors to sink and advancing scan across the
   chunk boundary. th_input_stream_errors is this over a whole document. */
void th_input_stream_errors_chunk(th_input_scan *scan, int kind, const void *data, Py_ssize_t len, th_error_sink *sink);

/* Fold src's preprocessing errors into dst's tokenizer errors by source position. Returns
   -1 only on allocation failure, leaving dst untouched. */
int th_error_sink_merge(th_error_sink *dst, const th_error_sink *src);

/* Content-model states a consumer may start in. The public tokenizer always
   starts in DATA; the others are reachable through tag transitions and are
   selectable directly only by the conformance harness. */
enum th_initial_state {
    TH_INIT_DATA,
    TH_INIT_RCDATA,
    TH_INIT_RAWTEXT,
    TH_INIT_SCRIPT_DATA,
    TH_INIT_PLAINTEXT,
    TH_INIT_CDATA,
};

typedef struct th_tokenizer th_tokenizer;

/* Point the tokenizer at a caller-owned sink, or NULL to stop collecting. With
   no sink the per-character paths take no extra work; while one is set the
   machine records each parse error it detects. */
void th_tok_set_error_sink(th_tokenizer *self, th_error_sink *sink);

/* Lifecycle. th_tok_new returns NULL on allocation failure. */
th_tokenizer *th_tok_new(void);
void th_tok_free(th_tokenizer *self);
void th_tok_reset(th_tokenizer *self);

/* Select the output surface. resolve_references off splits each character
   reference in text into a TH_CHARREF token; capture_source records each markup
   token's verbatim span (including processing instructions); capture_attributes retains tag attributes. The options
   survive th_tok_reset because they are configuration rather than input state. */
void th_tok_set_options(th_tokenizer *self, int resolve_references, int capture_source, int capture_attributes);

/* Turn capture_attributes on or off for the tags that follow, leaving the other options alone. The public tokenizer
   flips it between tokens: tree construction reads a start tag's attributes in foreign content, so the machine keeps
   them there even for a caller who asked for none. */
void th_tok_capture_attributes(th_tokenizer *self, int on);

/* Record the granular source spans parse5's sourceCodeLocationInfo exposes: each
   tag's end position (past its '>') and each attribute's name/value span. Off by
   default and, like the other options, survives th_tok_reset. When off the state
   machine takes no extra work; the tree builder turns it on only when a parse
   requests source locations, so the common path pays nothing. */
void th_tok_capture_locations(th_tokenizer *self, int on);

/* Configure the starting content model and the last start tag name used for
   appropriate-end-tag checks. Call before the first feed; used by the harness. */
void th_tok_set_initial(th_tokenizer *self, enum th_initial_state state, const Py_UCS4 *last_tag,
                        Py_ssize_t last_tag_len);

/* Testing hook: pre-set the empty input buffer's storage width so the
   kind-stamped tokenizer cores can all be exercised with the same (mostly
   ASCII) conformance data; tokenization is invariant to storage width. */
void th_tok_widen_input(th_tokenizer *self, int kind);

/* Switch the current content model. The public tokenizer calls this after a
   start tag for a raw-text element (script, style, title, textarea, ...) so the
   element's contents tokenize correctly; the spec assigns this to tree
   construction, which the state machine itself does not perform. */
void th_tok_switch(th_tokenizer *self, enum th_initial_state state);

/* The content model the tokenizer reads its next code point in: TH_INIT_RCDATA, TH_INIT_RAWTEXT, TH_INIT_SCRIPT_DATA
   or TH_INIT_PLAINTEXT inside raw text, at any point of it, else TH_INIT_DATA. *end_tag is the name of the start tag
   that switched it, which the end tag leaving raw text has to repeat. */
enum th_initial_state th_tok_content_model(const th_tokenizer *self, const th_buf **end_tag);

/* Tell the tokenizer whether <![CDATA[ opens a real CDATA section (the
   adjusted current node is a foreign element) or a bogus comment. The tree
   builder and the streaming rewriter update this before pulling each token. */
void th_tok_set_cdata(th_tokenizer *self, int allowed, int flush_before_cdata);

/* Append code points read from a unicode object's storage. An allocation
   failure is reported by the next th_tok_next call as TH_STEP_ERROR. */
void th_tok_feed(th_tokenizer *self, int kind, const void *data, Py_ssize_t length);

/* Use caller-owned storage as the whole input without copying. Only valid on
   a fresh tokenizer and for data free of '\r' (the caller checks); the
   storage must stay alive and unchanged until the machine is freed, and no
   th_tok_feed or th_tok_reset may follow. tokenize() borrows and never exposes
   the machine; streaming feed() copies. */
void th_tok_borrow_input(th_tokenizer *self, int kind, const void *data, Py_ssize_t length);

/* Whether a unicode object's storage holds a '\r' (the return value) and whether it holds a NUL (*has_nul). */
int th_tok_scan_cr_nul(int kind, const void *data, Py_ssize_t length, int *has_nul);

/* Start reading the input at code point `pos`, which sits at line:col, in the data state. */
void th_tok_seek(th_tokenizer *self, Py_ssize_t pos, Py_ssize_t line, Py_ssize_t col);

/* The storage backing slice tokens: sets *kind, returns the base pointer. */
const void *th_tok_input_data(const th_tokenizer *self, int *kind);

/* The input index of the next code point to read: just past the '>' of the tag token th_tok_next last returned. */
Py_ssize_t th_tok_position(const th_tokenizer *self);

/* Transfer the owned input buffer to the caller after a one-shot fed parse. */
void *th_tok_take_input(th_tokenizer *self, int *kind, Py_ssize_t *length);

/* Signal end of input; the next th_tok_next calls flush remaining tokens. */
void th_tok_close(th_tokenizer *self);

/* Outcomes of th_tok_next. */
enum th_step {
    TH_STEP_TOKEN,     /* *out points to a completed token (valid until next call) */
    TH_STEP_NEED_MORE, /* input exhausted before EOF; feed more or close */
    TH_STEP_DONE,      /* EOF reached and everything flushed */
    TH_STEP_ERROR,     /* a buffer allocation failed; a Python error is NOT set here */
};

/* Advance until one token is produced or the machine stalls. */
enum th_step th_tok_next(th_tokenizer *self, th_token **out);

/* Whether an allocation failed, the condition th_tok_next reports as TH_STEP_ERROR; a
   drain reads it once after its loop instead of testing every step. */
int th_tok_failed(const th_tokenizer *self);

/* Free the buffers a consumer took ownership of (the moved-out text run). */
void th_token_clear(th_token *tok);

#endif /* TURBOHTML_TOKENIZER_SM_H */
