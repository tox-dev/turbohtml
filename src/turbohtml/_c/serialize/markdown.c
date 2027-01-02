/* Turns a scraped page into clean GitHub-Flavored Markdown -- headings, lists,
   tables, links and emphasis -- so a `scrape -> markdown` pipeline needs no
   second dependency.

   It shares the sbuf buffer, need_text(), the tag atoms, the attribute lookup,
   and the block/whitespace predicates from serialize/internal.h. The walk is a
   depth-first descent over the finished tree on a heap stack of frames, so no
   nesting depth exhausts the C stack: block elements are laid out vertically
   with collapsed blank-line margins, inline elements wrap their content in
   markdown markers, and runs of whitespace collapse to one space the way the CSS
   normal flow does. Output is opinionated GFM with no options.

   The single non-obvious piece is whitespace. Text whitespace is never emitted
   eagerly: a run sets space_pending, and the deferred space is flushed (as one
   space) only just before the next real character, and only when the current
   line already holds content. That one rule collapses runs, drops the space at
   block and line starts, and -- because a closing marker does not flush -- moves a
   trailing inner space out of `**bold** ` instead of leaving `**bold **`, which
   is invalid markdown. */

#include "serialize/internal.h"
#include "core/work_steps.h"
#include "css/cssom/cssom.h"

#include "dom/tree.h"
#include "dom/tree_internal.h"

#include <limits.h>
#include <string.h>

#if defined(_MSC_VER)
#define TH_FORCEINLINE __forceinline
#elif defined(__GNUC__) || defined(__clang__)
#define TH_FORCEINLINE inline __attribute__((always_inline))
#else
#define TH_FORCEINLINE inline
#endif

/* Whether an element's own Markdown markup is dropped under the strip/convert
   filter, leaving its children to render transparently in the surrounding flow.
   A strip set names the tags to drop; a convert set names the only tags to keep,
   so every tag outside it is dropped. */
static int md_tag_filtered(const md_opts *opt, uint16_t atom) {
    if (opt->tag_filter == TH_MD_FILTER_NONE) {
        return 0;
    }
    int present = (opt->filter_tags[atom >> 6] >> (atom & 63)) & 1;
    return opt->tag_filter == TH_MD_FILTER_STRIP ? present : !present;
}

md_opts th_markdown_default_opts(void) {
    md_opts opt = {0};
    opt.heading_style = TH_MD_HEADING_ATX;
    opt.bullets = "-";
    opt.strong = "**";
    opt.emphasis = "*";
    opt.strikethrough = "~~";
    opt.keep_emphasis = 1;
    opt.keep_strikethrough = 1;
    opt.code_block_style = TH_MD_CODE_FENCED;
    opt.code_language = "";
    opt.link_style = TH_MD_LINK_INLINE;
    opt.autolink = 1;
    opt.skip_internal_links = 0;
    opt.image_mode = TH_MD_IMAGE_MARKDOWN;
    opt.default_image_alt = "";
    opt.base_url = "";
    opt.table_mode = TH_MD_TABLE_MARKDOWN;
    opt.table_header = TH_MD_HEADER_FIRST;
    opt.cell_blocks = TH_MD_CELL_HTML;
    opt.quote_open = "\"";
    opt.quote_close = "\"";
    opt.escape_mode = TH_MD_ESCAPE_MINIMAL;
    opt.escape_asterisks = 1;
    opt.escape_underscores = 1;
    opt.line_break = TH_MD_BREAK_SPACES;
    opt.wrap_width = 0;
    opt.wrap_list_items = 0;
    opt.wrap_links = 1;
    opt.transliterate = 0;
    opt.document_strip = TH_MD_DOC_STRIP;
    opt.sub = "";
    opt.sup = "";
    opt.google_doc = 0;
    opt.google_list_indent = 36;
    opt.hide_strikethrough = 0;
    opt.raw_list_html = 1;
    opt.tag_filter = TH_MD_FILTER_NONE;
    opt.converters = NULL;
    opt.wrap_node = NULL;
    opt.wrap_node_ctx = NULL;
    return opt;
}

/* A reference-style link or image collected during the walk, flushed as a
   numbered "[n]: url" definition at the end. */
typedef struct {
    const Py_UCS4 *url;
    Py_ssize_t url_len;
    const Py_UCS4 *title;
    Py_ssize_t title_len;
} md_reference;

/* Where a code span the writer put in a table cell starts and ends in the output. */
typedef struct {
    Py_ssize_t start;
    Py_ssize_t end;
} md_code_span;

/* The element a code span the writer put in a converted element came from, which writes its code again where the
   span may not hold (md_unspan_code); block marks a code block written inline. */
typedef struct {
    th_node *node;
    int block;
} md_span_source;

/* An emphasis/strikethrough marker or a link's opening bracket whose run is deferred
   until the first visible character of its content, so a leading inner space lands
   outside the marker (`a<b> x</b>` -> `a **x**`, never the invalid `a** x**`). The
   open markers stack outermost first.

   open/close hold what is written for the run; they start as the Markdown delimiter
   and are swapped at emit time when the delimiter would not round-trip: for the other
   emphasis character where that one can pair, else for the element's HTML tag (CommonMark
   6 allows raw inline HTML). The flanking context of a single-text-node element is kept
   as two bits, filled in O(1) so the decision needs no subtree scan. */
enum md_html { MD_HTML_NONE, MD_HTML_EM, MD_HTML_STRONG, MD_HTML_DEL, MD_HTML_S, MD_HTML_STRIKE };

/* The raw-HTML fallback tags, indexed by enum md_html minus one. */
static const char *const MD_HTML_TAGS[][2] = {
    {"<em>", "</em>"}, {"<strong>", "</strong>"}, {"<del>", "</del>"}, {"<s>", "</s>"}, {"<strike>", "</strike>"},
};

enum {
    MD_MARK_STRIKE = 1,      /* a ~~ run: it must not touch another ~~ run */
    MD_MARK_OPEN_PUNCT = 2,  /* the content starts with punctuation */
    MD_MARK_CLOSE_FAILS = 4, /* the content ends with punctuation and an ordinary character follows */
    MD_MARK_LABEL = 8,       /* a link's `[` written where a paragraph starts, which a reader may take as a label's */
    MD_MARK_LABEL_READ = 16, /* md_line_opens_paragraph confirmed MD_MARK_LABEL, which it clears where it does not */
};

/* A code span written in link text whose `]:` may end the label of the link's `[` (md_code_ends_link_label): where it
   starts, its text starts and ends, its `:` sits and it ends in out. Whether a reader takes the line as a definition
   shows once the line ends (md_settle_label). */
typedef struct {
    Py_ssize_t start; /* -1 when no span waits */
    Py_ssize_t text;
    Py_ssize_t text_end;
    Py_ssize_t colon;
    Py_ssize_t end;
} md_label_span;

/* What the last backward walk for a label's `[` (md_code_ends_label, md_code_ends_link_label) read: from the output
   length from down to low, with result as its answer. A later walk that reaches from in the same state reads on as that
   one did, so it takes the answer from here, or 1 where its own bound cuts the stretch short, the label still open that
   far back. Text written over or cut from the output before from drops the record (md_forget_label_walks). */
typedef struct {
    Py_ssize_t from; /* -1 when no walk is held */
    Py_ssize_t low;
    Py_ssize_t label; /* md_code_ends_link_label: where its link's `[` is */
    int result;
} md_label_walk;

typedef struct {
    const char *open;
    const char *close;
    th_node *node;       /* the wrapped element when it has an HTML fallback, else NULL */
    Py_ssize_t open_at;  /* where the open run was written in out */
    Py_ssize_t open_len; /* how many code points it takes there: open is UTF-8, so not its strlen */
    uint8_t html;        /* enum md_html */
    uint8_t flags;       /* MD_MARK_* */
    uint8_t emitted;     /* the open run was written, so the close run must be too */
    uint8_t spanning;    /* HTML marker for deep nesting */
} md_marker;

/* The layout state one list threads through its items, including the items it
   finds inside a wrapper element it looks through. */
typedef struct {
    Py_ssize_t number;     /* the next ordered item's number */
    Py_ssize_t sub_indent; /* how far content attached to the last item indents: its marker's width */
    Py_UCS4 bullet;        /* a code point, since a configured bullet may be non-ASCII */
    char delimiter;        /* what follows an ordered item's number */
    int ordered;
    int loose;
    int item_seen;          /* an item has opened, so content between items continues it */
    int in_run;             /* content between items is in the middle of an inline run */
    th_node *checked_item;  /* the first item md_enter_list decided against the text before the list */
    Py_ssize_t checked_len; /* the output length at that decision */
} md_list_state;

/* How a frame walks its node's children. */
enum md_walk {
    MD_WALK_NONE,      /* no children: the frame only restores state once the frames above it finish */
    MD_WALK_INLINE,    /* each child renders in the inline flow */
    MD_WALK_BLOCK,     /* inline runs open lines, block children lay out as blocks */
    MD_WALK_LIST,      /* items take markers, other content continues the last item */
    MD_WALK_WRAPPER,   /* an element wrapping list items, laid out as part of the owner list */
    MD_WALK_CELL_FLAT, /* a block inside a pipe cell, flattened to inline text */
    MD_WALK_TABLE,     /* captions, then cells row by row */
};

/* What a frame writes or restores once its children are done. */
enum md_leave {
    MD_LEAVE_NONE,
    MD_LEAVE_WRAP,  /* close the emphasis marker, if it opened */
    MD_LEAVE_QUOTE, /* the closing <q> wrapper */
    MD_LEAVE_LINK,  /* the "](url)" or "][n]" after the link text */
    MD_LEAVE_RAW_LINK,
    MD_LEAVE_NO_WRAP,
    MD_LEAVE_GOOGLE, /* close the CSS-derived markers and restore the inherited style */
    MD_LEAVE_SETEXT,
    MD_LEAVE_ATX,
    MD_LEAVE_ITEM,
    MD_LEAVE_LIST,
    MD_LEAVE_CONVERT, /* hand the rendered children to the converter */
    MD_LEAVE_CELL,    /* collapse the cell onto its row */
    MD_LEAVE_TABLE,
    MD_LEAVE_BLOCKQUOTE, /* mark a quote that opened no block of its own */
    MD_LEAVE_BLOCK_END,  /* the block inside an inline element is done */
    MD_LEAVE_CELL_QUOTE,
    MD_LEAVE_SPACE, /* a flattened block's end reads as a space */
};

enum md_table_phase {
    MD_TABLE_CAPTIONS,
    MD_TABLE_STRIP,  /* each row a block of space-joined cell text */
    MD_TABLE_PADDED, /* cells rendered into a grid, laid out once every width is known */
    MD_TABLE_ROWS,   /* cells written straight into pipe rows */
};

/* A table being laid out: its rows, where the walk is, and the output state one
   cell's own rendering set aside. */
typedef struct {
    th_node **rows;
    sbuf *grid;         /* padded: each cell's collapsed text */
    Py_ssize_t *widths; /* padded: each column's widest cell */
    th_node *cell;      /* the cell rendered last in the current row, NULL before the first */
    Py_ssize_t count;
    Py_ssize_t columns;
    Py_ssize_t row;
    Py_ssize_t column;
    int phase; /* enum md_table_phase */
    int has_header;
    int in_row;
    sbuf saved_out;
    sbuf saved_prefix;
    Py_ssize_t saved_marker_base;
    int saved_started;
    int saved_line;
    Py_ssize_t saved_line_number_start;
    Py_ssize_t saved_line_number_checked;
    Py_ssize_t saved_break_start;
    Py_ssize_t saved_break_end;
    int saved_space;
    int saved_drop;
    Py_ssize_t saved_table_end;
    Py_ssize_t saved_lead_scan;
    int saved_lead_in;
    Py_ssize_t saved_result_end;
    Py_ssize_t saved_fence_end;
    Py_ssize_t saved_origin_base;
} md_table;

/* The places a reader may stand in a link that converter results opened with a `](` (CommonMark 6.3): right after the
   `(`, in a bare destination or one in `<>`, past the destination with or without whitespace after it, in a title of
   either quote or of parentheses, and past the title. */
enum {
    MD_LINK_START = 1 << 0,
    MD_LINK_BARE = 1 << 1,
    MD_LINK_ANGLE = 1 << 2,
    MD_LINK_TIGHT = 1 << 3,
    MD_LINK_SPACED = 1 << 4,
    MD_LINK_DOUBLE = 1 << 5,
    MD_LINK_SINGLE = 1 << 6,
    MD_LINK_PAREN = 1 << 7,
    MD_LINK_TITLED = 1 << 8,
};
#define MD_LINK_TITLES (MD_LINK_DOUBLE | MD_LINK_SINGLE | MD_LINK_PAREN | MD_LINK_TITLED)
/* the places in a destination, where the writer's text read would go into the URL */
#define MD_LINK_DESTINATION (MD_LINK_START | MD_LINK_BARE | MD_LINK_ANGLE)

#define MD_LINK_HEAD 16
#define MD_MARKS_ROOM 16  /* the origins of a result kept in place rather than in a new buffer (md_push_origin) */
#define MD_STACK_TEXT 256 /* the characters of a result or its content read in place rather than in a new buffer */
#define MD_EDITS_ROOM 8   /* the backslashes of each kind a result gets kept in place (md_link_edits) */

/* Links that converter results opened and left open, which a `)` that a later result returns could still end, held
   as every place a reader may stand in one of them. */
typedef struct {
    unsigned places;   /* MD_LINK_* */
    Py_ssize_t least;  /* the fewest parentheses a bare destination may have open */
    Py_ssize_t most;   /* the most it may have open */
    Py_ssize_t origin; /* the converter call whose result opened every link held, -1 when they differ */
    Py_ssize_t opener; /* the `(` of the first link held in the text read last, -1 when one opened before that */
    uint32_t ticks;    /* the backtick runs open before they opened: a run of one closes a code span around them */
    uint32_t inner;    /* the backtick runs open since they opened: a run of one past a `)` makes a code span of it */
} md_hold;

/* The links a reader holds: those no text of the writer's was read into, those it was read into that opened before
   the text read last, and those it was read into that opened in it. A `)` that ends a link of the last two would take
   the writer's text into its URL or title. Links opened in the title of one held are links only where that title
   never closes: those no text of the writer's was read into, and those it was. */
enum { MD_HOLD_CLEAN, MD_HOLD_TITLE, MD_HOLD_OLD, MD_HOLD_NEW, MD_HOLD_TITLE_HELD, MD_HOLDS };

#define MD_LINK_ITEMS 16

/* What a reader reads of the final output from where converter results opened a link: the links it may stand in, the
   backtick runs that may open a code span around a later one, and the block a line opened. */
typedef struct {
    Py_ssize_t end; /* where in out the text read ends, -1 when nothing is read */
    md_hold hold[MD_HOLDS];
    Py_UCS4 previous; /* the last character read, 0 after an escaped one */
    uint32_t runs;    /* the lengths of the backtick runs in the paragraph that no run closed yet, outside links */
    int raw;          /* MD_RAW_*: the code block or HTML block a line opened, where no link opens */
    int between;      /* no paragraph is open, so a line indented four columns opens a code block */
    Py_ssize_t items[MD_LINK_ITEMS]; /* the columns the content of each list item the line is in starts at */
    int depth;                       /* how many of those there are */
    int items_lost;                  /* more items nest than items holds, so no line is taken for indented code */
    int item_empty;      /* the innermost item started with a blank line and holds nothing yet: a blank line ends it */
    Py_ssize_t margin;   /* the columns of the container prefix the writer puts before each line of a result */
    Py_ssize_t line_col; /* the column the line's text starts at, past that prefix and its quote markers */
    int tag;             /* a `<` read is not closed yet: a `)` past it may sit in an autolink or HTML tag */
    int html;            /* the start condition of that HTML block */
    Py_UCS4 fence;       /* the character of that code fence */
    Py_ssize_t fence_len;
    int line_open;          /* no newline ended the line read last yet */
    int line_single;        /* it is a block of one line, an ATX heading, whose end ends the links in it */
    Py_ssize_t line_quotes; /* the block quote markers it starts with */
    /* those the paragraph's first line starts with, past which a marker opens a block quote that ends it: none on the
       writer's own lines, where reading starts */
    Py_ssize_t quotes;
    int line_doubt;             /* its head left open whether it opens a block */
    int line_tick;              /* past its head, a backtick */
    int line_content;           /* past its head, a character other than a space or tab */
    int line_mixed;             /* past its head, a character other than those and the first one of the head */
    int line_ends;              /* the end conditions of HTML blocks 1 to 5 it meets, as bits */
    int line_closer;            /* how far it reads as a closing fence: MD_CLOSER_* */
    Py_ssize_t closer_len;      /* the fence characters it starts with */
    Py_ssize_t head_len;        /* how much of the line head holds */
    Py_UCS4 head[MD_LINK_HEAD]; /* the line's first characters */
    Py_UCS4 tail[12];           /* its last characters, folded to lower case */
} md_link;

enum { MD_RAW_NONE, MD_RAW_FENCE, MD_RAW_HTML, MD_RAW_INDENT };
enum { MD_CLOSER_INDENT, MD_CLOSER_RUN, MD_CLOSER_SPACE, MD_CLOSER_NOT };

#define MD_NO_LINK ((md_link){.end = -1})

/* From out offset at on, or from index at in a result, the text is what converter call id returned, the writer's own
   text (MD_ORIGIN_WRITER), the text of a code block the writer fenced in a converted element, which reads as the
   writer's text but opens no link reference definition (MD_ORIGIN_CODE or below: the length of the block's fence,
   negated), the closing fence of such a block with no text (MD_ORIGIN_FENCE), or either of the writer's and a
   converter's (MD_ORIGIN_EITHER), up to the next one. */
typedef struct {
    Py_ssize_t at;
    Py_ssize_t id;
} md_origin;

enum { MD_ORIGIN_CODE = -3, MD_ORIGIN_FENCE = -2, MD_ORIGIN_EITHER = -1, MD_ORIGIN_WRITER = 0 };

/* A code span the writer put in a converted element, from its opening backtick run on, takes an origin from this one
   down, MD_ORIGIN_SPAN less the origin indexing its element in span_sources; it reads as the writer's text, and lies
   far below the negated length of any code fence. The writer's origin follows the span: a table cell escapes the `|`
   in a result as it lands, which moves the origins past it but changes the span's length. */
#define MD_ORIGIN_SPAN (PY_SSIZE_T_MIN / 2)

/* The part of an sbuf the writer uses. It fills its buffers through sbuf_reserve and the append helpers, which
   touch these fields alone, and calls none of the HTML serializers' clone, raw text or text-only helpers that keep the
   rest, so on every buffer here the rest stays as {0} set it, and saving this part saves the buffer. */
typedef struct {
    Py_UCS4 *data;
    Py_ssize_t len;
    Py_ssize_t cap;
    int failed;
} md_buffer;

static md_buffer md_buffer_of(const sbuf *buffer) {
    return (md_buffer){.data = buffer->data, .len = buffer->len, .cap = buffer->cap, .failed = buffer->failed};
}

static void md_buffer_set(sbuf *buffer, md_buffer held) {
    buffer->data = held.data;
    buffer->len = held.len;
    buffer->cap = held.cap;
    buffer->failed = held.failed;
}

#define MD_SCAN_DEPTH 32

/* A container a reader holds open: a block quote, or a list item whose content starts at a column. */
typedef struct {
    Py_ssize_t width; /* the column the list item's content starts at, or -1 for a block quote */
    int empty;        /* the list item holds nothing yet, so a blank line ends it (CommonMark 5.2) */
} md_scan_box;

/* How a reader takes the lines of the output, from the first converter result that may leave a code fence or a
   container open (md_scan_start) on, each line read once as the writer goes (md_scan_line): the block quotes and list
   items a line keeps open or opens, and the code fence, HTML block, paragraph or table the innermost of them holds.
   Where readers may part ways, or past MD_SCAN_DEPTH containers, it gives up (lost). */
typedef struct {
    Py_ssize_t at; /* where the next line to read starts in out, or -1 while no result asked for the reading */
    int depth;     /* the containers open */
    md_scan_box box[MD_SCAN_DEPTH];
    Py_UCS4 fence;           /* the character of the code fence the innermost container holds open, or 0 */
    Py_ssize_t fence_len;    /* its length */
    Py_ssize_t fence_indent; /* the columns its opening line is indented by, which a reader strips from its lines */
    int html;                /* the start condition of the HTML block it holds open, or 0 */
    int para;                /* it holds a paragraph open */
    int pipe;                /* the paragraph's last line holds a `|`, so a delimiter row after it makes a table */
    int table;               /* it is a table to markdown-it, whose rows end on other lines than a paragraph does */
    int lazy;                /* how many containers the first lazy line kept to every reader, or -1: a reader may hold
                                the lines after it in the containers past those or after them */
    int lost;                /* the readers may part ways from here on */
    int risky;        /* a result read holds a backtick, tilde or `<`, which may open a block past a blank line */
    int bar;          /* the last line read opened a container or a block other than a paragraph, and holds a `|` */
    Py_ssize_t start; /* where the paragraph the last line read opens starts, or -1 */
} md_scan;

/* Text read a character at a time for a run of three backticks or tildes that only container markers and spaces lead
   on its line, so that it may open a code fence (CommonMark 4.5). */
typedef struct {
    Py_UCS4 last;   /* the character read last */
    Py_ssize_t run; /* the length of the run of backticks or tildes it ends */
    int lead;       /* the line holds only container markers and spaces so far */
    int head;       /* the run starts where it does */
    int fence;      /* a run that may open a code fence was read */
} md_fence_lead;

/* The output state a converted element's children render without, restored before
   the converter runs. */
typedef struct {
    PyObject *tag;
    PyObject *converter; /* A nested converter can replace its entry before the outer call. */
    md_buffer out;
    md_buffer prefix;
    Py_ssize_t marker_base;
    Py_ssize_t line_start;
    Py_ssize_t line_checked;
    int started;
    int line_has_content;
    Py_ssize_t line_number_start;
    Py_ssize_t line_number_checked;
    Py_ssize_t break_start;
    Py_ssize_t break_end;
    int space_pending;
    int drop_space;
    int pending_loose;
    int suppress_break;
    int interrupt_blank;
    int block_ended;
    int item_marker;
    int item_widen;
    Py_ssize_t item_line;
    int item_interrupts;
    int item_after;
    int tight;
    int list_depth;
    int g_bold;
    int g_italic;
    int inline_only;
    int deep_block_span;
    Py_UCS4 list_end_marker;
    Py_ssize_t list_end;
    Py_ssize_t list_end_prefix;
    Py_ssize_t list_over;
    Py_ssize_t table_end;
    Py_ssize_t code_span_base;
    Py_ssize_t code_span_count;
    Py_ssize_t html_head;
    Py_ssize_t html_mark;
    Py_ssize_t html_tail;
    Py_ssize_t lead_scan;
    int lead_in;
    int lead_bracket;
    Py_ssize_t fence_read_to;
    md_fence_lead fence_read;
    int code_open;
    int code_raw;
    uint8_t paren;
    Py_ssize_t link_end; /* the open link's end (md_ctx): a link is followed only outside every converted element */
    Py_ssize_t origin_base;
    Py_ssize_t result_end;
    Py_ssize_t fence_end;
    Py_ssize_t code_end;
    Py_ssize_t fence_tail;
    Py_ssize_t top_line;
    int converting;
    md_scan *scan; /* the reading of the output around the element, held while it is armed, else NULL */
} md_converting;

/* One element whose children are being rendered: the child it reached and what it
   writes or restores once they are done. Frames live on a heap stack, so nesting
   costs memory rather than C stack. */
typedef struct {
    th_node *node;
    th_node *child;         /* the child rendered last, NULL before the first */
    Py_ssize_t prefix_base; /* the prefix length (with saved_tight) to restore, or -1 */
    Py_ssize_t marker;      /* the deferred marker this frame opened, or -1 */
    union {
        struct {
            md_list_state state;
            Py_ssize_t start; /* the output length when the list opened */
        } list;
        Py_ssize_t owner; /* wrapper: the list frame whose state it continues */
        struct {
            Py_ssize_t owner; /* the frame numbering the items, or -1 */
            Py_ssize_t number;
            int ordered;
        } flat;
        struct {
            Py_ssize_t mark; /* where the heading text starts */
            int level;
            int outer_in_heading;
        } heading;
        struct {
            const Py_UCS4 *href;
            const Py_UCS4 *title;
            Py_ssize_t href_len;
            Py_ssize_t title_len;
            int relative;
        } link;
        struct {
            Py_ssize_t italic_marker; /* bold uses marker */
            int outer_bold;
            int outer_italic;
        } google;
        md_converting *convert;
        md_table *table;
    };
    int saved_tight;
    int saved_levels; /* the indent_levels to restore with the prefix */
    int in_run;       /* block walk: inside a run of inline children */
    uint8_t walk;
    uint8_t leave;
} md_frame;

/* Frames and markers start in storage on the C stack and move to the heap only past it. The Readability test pages
   and the CodSpeed corpora peak at 39 frames (one page at 67) and 4 markers. */
#define MD_INLINE_FRAMES 64
#define MD_INLINE_MARKERS 16

typedef struct {
    sbuf out;
    th_tree *tree;
    const md_opts *opt;
    void **ordinals;  /* the handle's md_ordinal_cache slot, for a root that is an ordered-list item */
    sbuf prefix;      /* what every continuation line starts with: list indent + "> " quotes */
    md_frame *frames; /* the elements being rendered, outermost first */
    md_frame *inline_frames;
    Py_ssize_t frame_count;
    Py_ssize_t frame_cap;
    md_marker *markers; /* the inline markers still open, outermost first */
    md_marker *inline_markers;
    Py_ssize_t marker_count;
    Py_ssize_t marker_cap;
    Py_ssize_t marker_base;     /* markers below it belong to the output a cell or converter set aside */
    Py_ssize_t cell_quote_base; /* first marker inside a flattened quote, or -1 */
    Py_ssize_t open_markers;    /* emitted markers that still need closing at a block */
    md_marker *pending;         /* the innermost marker above marker_base, NULL when there is none */
    md_reference *refs;         /* collected reference-link targets */
    Py_ssize_t ref_count;
    Py_ssize_t ref_cap;
    /* Where the text in a converted element's output came from, in output order: the converter results placed there
       and the writer's own text. Its parent may move that text anywhere in its own result, so what the text does to a
       link is read only once a result lands in the final output, from these. */
    md_origin *origins;
    Py_ssize_t origin_base; /* entries below it belong to the output a converter set aside */
    Py_ssize_t origin_count;
    Py_ssize_t origin_cap;
    Py_ssize_t origin_next; /* the id the next converter call's result gets */
    /* origins are recorded under the outermost converted element only from where a link may be open in it: the final
       output held one open where it starts, or a result there holds a `(`. Text before that is no link's, and text
       with no origin recorded reads as the writer's, which can only add escapes */
    int tracing;
    md_span_source *span_sources; /* the elements of the code spans written in converted elements (MD_ORIGIN_SPAN) */
    Py_ssize_t span_source_count; /* cleared as each outermost converted element's result lands */
    Py_ssize_t span_source_cap;
    int span_doubt;  /* a converter's own text around such spans holds a backtick or backslash (md_unspan_code) */
    int code_traced; /* under the outermost converted element, a code block's fence took an origin (md_unfence_code) */
    md_code_span *code_spans;  /* the code spans written in the current cell, in output order */
    Py_ssize_t code_span_base; /* spans below it belong to the output a converter set aside */
    Py_ssize_t code_span_count;
    Py_ssize_t code_span_cap;
    int started;          /* has any block content been emitted yet */
    int line_has_content; /* real content past the prefix/marker on the current line */
    Py_ssize_t line_number_start;
    Py_ssize_t line_number_checked; /* digits up to here are verified as the run line_number_start opens */
    Py_ssize_t line_start;
    Py_ssize_t line_checked;
    int space_pending;       /* a collapsed-away whitespace run is owed one space */
    int pending_word;        /* code points in the word the owed space precedes, for greedy wrapping */
    int no_wrap;             /* >0 inside verbatim/grid/unbreakable content: never insert a wrap break */
    int inline_only;         /* >0 inside link text: a block flattens to inline, never opens a line */
    th_node *link;           /* the link whose text is being written, kept for a converter's content too */
    int in_cell;             /* inside a table cell: a pipe is escaped as it is written, a block turns into HTML */
    int in_heading;          /* inside a heading: a <br> becomes a space, since a heading is one line of text; 2 for a
                                setext one, which a line ending does not end */
    int drop_space;          /* swallow the next pending space (block/inline start) without emitting */
    int pending_loose;       /* the previous block wants a blank line after it */
    int suppress_break;      /* the next block attaches to the current (list marker) line */
    int block_ended;         /* a block in an inline element closed: next content opens a block */
    int interrupt_blank;     /* the next block cannot interrupt the paragraph before it, so a blank line ends it */
    int item_marker;         /* the line holds a list marker alone, so the item's first block takes no blank line */
    int item_widen;          /* a result put whitespace alone after a list item's marker (md_widen_item) */
    Py_ssize_t item_line;    /* where the line md_settle_item_line reads starts past its prefix, else 0 (-1: next) */
    int item_interrupts;     /* the last list item is its list's first and goes on under a line with content */
    int item_after;          /* the line read is the one after that item's marker line, which it left blank */
    int para_start;          /* the line was started as a block's, not as a hard or wrap break's continuation */
    md_label_span label;     /* a code span that may end a link's label, until its line ends */
    md_label_walk code_walk; /* md_code_ends_label's last walk */
    md_label_walk link_walk; /* md_code_ends_link_label's last walk */
    int tight;               /* inside a list item: inline runs do not add blank lines */
    int list_depth;          /* nesting depth of the current list, for bullet cycling */
    int indent_levels;       /* list and quote nesting that indents the prefix, capped by TH_MAX_INDENT_LEVELS */
    Py_ssize_t clone_budget; /* the attribute characters the parser's clones of an element may still write */
    Py_ssize_t padding_left; /* the spaces padded tables may still add */
    Py_ssize_t tags_left;    /* the tag characters runs reopened as raw HTML may still add */
    Py_ssize_t list_end;     /* output length when the last list closed, to spot a list right after it */
    Py_ssize_t list_end_prefix; /* the prefix length that list was laid out under */
    Py_UCS4 list_end_marker;    /* its bullet or ordered delimiter; 0 until a list closes */
    Py_ssize_t table_end;       /* output length when the last pipe table closed, -1 when none ends the output */
    Py_ssize_t table_prefix;    /* the prefix length that table was laid out under */
    Py_ssize_t list_over;       /* output length where a reader is out of that list; behind list_end until then */
    Py_ssize_t html_head;       /* where a converter left the head of the last line unsettled, or -1 */
    Py_ssize_t html_mark;       /* the output length then, past which a newline ends that line */
    Py_ssize_t html_tail;       /* where the whitespace that line then ended with started, or -1 when unknown */
    Py_ssize_t tag_line;        /* md_line_tag: the head of the line it read, or -1 when it must read one afresh */
    Py_ssize_t tag_scan;        /* where its scan of that line stopped */
    int tag_kind;               /* what the line opens as far as that scan read */
    int tag_quoted;             /* whether a double quote is open there */
    Py_ssize_t code_end;        /* the output length where the last code span the writer fenced with backticks ends */
    Py_ssize_t fence_tail;      /* where a backtick fence opener a result wrote ends, whose info string text joins */
    int raw_lost;               /* a result left a fence or HTML block open, which a later result's line may end */
    int result_tag;             /* a result holds a `<` at a line's head, which may have left an HTML block open */
    int result_lt;              /* a converter wrote a `<` in a result that left raw HTML open (md_result_lt) */
    sbuf lt_held;               /* the results with such a `<` md_result_lt has yet to read (md_hold_written) */
    int lt_written;             /* a converter wrote one in the outermost result being written */
    int html_nested;   /* a result wrote a container marker at the head of a line, which its lines may sit in */
    int g_bold;        /* google_doc: a CSS font-weight bold is in force from an ancestor */
    int g_italic;      /* google_doc: a CSS font-style italic is in force from an ancestor */
    int converting;    /* rendering a converted element's children, which its converter extends */
    int code_open;     /* a converter's result left a backtick run that the rest of the paragraph could close */
    int code_raw;      /* a result left a backtick run unmatched or a link destination open: code spans go raw */
    int dest_open;     /* the writer's own link is written where a result left a link destination open */
    int title_open;    /* a result ended a definition's destination, so the text written next may open its title */
    md_link open_link; /* a link the results placed in the final output so far leave open */
    /* A converter's children render into a buffer of their own, whose start continues the line the element sits on
       when lead_in is set: until the buffer's first newline, nothing there starts a line or a block. */
    int lead_in;
    int lead_bracket;      /* that line ends in a `]` no backslash escapes, which md_after_bracket reads at the start */
    Py_ssize_t lead_scan;  /* how far the buffer was searched for that newline */
    Py_ssize_t result_end; /* where the last converter result ends in out, -1 when none was written there */
    int fence_doubt;       /* a converter's result may have left a code fence open (md_html_block_open) */
    Py_ssize_t fence_end;  /* where a result ended on a closing fence, which text written on after it undoes, or -1 */
    int failed;            /* a reference buffer allocation failed */
    int escape_prose;      /* escape what a reader would parse in prose; off under Escaping(mode="none") */
    int amp_open;          /* the last text node ended in an `&` and name, which the next can finish */
    int deep_block_span;   /* nested inline tags crossed a block boundary */
    int raw_emphasis;      /* HTML tags keep nested delimiters and breaks from changing on reparse */
    th_node *br_from;      /* the node md_br_trailing last answered for... */
    th_node *br_link;      /* ...the link it was in... */
    int br_trailing;       /* ...and the answer, which a scan from there has for every node it steps over */
    uint8_t escape_mask;   /* the MD_ASCII classes the options escape */
    uint8_t run_stop;      /* the MD_ASCII classes that end a bulk-copied run */
    Py_UCS4 folded_space;  /* U+00A0 under transliteration, else past U+10FFFF so it matches no character */
    Py_ssize_t break_start; /* where the last hard break was written in out... */
    Py_ssize_t break_end;   /* ...and where it ended, -1 when there is none */
    md_scan scan;
    Py_ssize_t top_line;      /* where the last top-level block after a blank line starts in out */
    Py_ssize_t held_to;       /* how far md_in_result_fence read the line the reading stands at, or -1... */
    int held;                 /* ...and whether a fence a result left open holds that line */
    Py_ssize_t fence_read_to; /* how far md_out_fence_lead read the output's last line, or -1... */
    md_fence_lead fence_read; /* ...and what it read */
} md_ctx;

/* The output changed before its end, or another buffer took its place: what the label walks and md_out_fence_lead
   read is gone. */
static void md_forget_label_walks(md_ctx *ctx) {
    ctx->code_walk.from = -1;
    ctx->link_walk.from = -1;
    ctx->fence_read_to = -1;
}

static int md_is_emphasis_node(const th_node *node) {
    if (node == NULL || node->type != TH_NODE_ELEMENT || node->ns != TH_NS_HTML) {
        return 0;
    }
    switch (node->atom) {
    case TH_TAG_STRONG:
    case TH_TAG_B:
    case TH_TAG_EM:
    case TH_TAG_I:
    case TH_TAG_DEL:
    case TH_TAG_S:
    case TH_TAG_STRIKE:
        return 1;
    default:
        return 0;
    }
}

static int md_needs_raw_emphasis(th_tree *tree, th_node *root) {
    th_node *previous = NULL;
    Py_ssize_t open = 0;
    for (th_node *current = root; current != NULL; current = preorder_next(current, root)) {
        if (previous != NULL) {
            for (th_node *ancestor = previous; ancestor != current->parent; ancestor = ancestor->parent) {
                open -= md_is_emphasis_node(ancestor);
            }
        }
        if (md_is_emphasis_node(current)) {
            open++;
            if (current->last_child != NULL && current->last_child->atom == TH_TAG_BR &&
                ((current->first_child != current->last_child && current->first_child->atom == TH_TAG_BR) ||
                 (current->prev_sibling != NULL && current->prev_sibling->atom == TH_TAG_BR))) {
                return 1;
            }
        } else if (current->type == TH_NODE_TEXT && (open > 1 || md_is_emphasis_node(current->parent))) {
            int source_span = text_is_span(current);
            Py_ssize_t offset = source_span ? text_span_offset(current) : 0;
            for (Py_ssize_t index = 0; index < current->text_len; index++) {
                Py_UCS4 ch =
                    source_span ? PyUnicode_READ(tree->kind, tree->data, offset + index) : current->text[index];
                if (open > 1 && (ch >= 0x80 || ch == '&' || ch == '\\' || ch == '|')) {
                    return 1;
                }
                if (ch >= 0x80 &&
                    ((current->parent->prev_sibling != NULL && current->parent->prev_sibling->type == TH_NODE_TEXT &&
                      current->parent->prev_sibling->text_len > 0) ||
                     (current->parent->next_sibling != NULL && current->parent->next_sibling->type == TH_NODE_TEXT &&
                      current->parent->next_sibling->text_len > 0))) {
                    return 1;
                }
                if (ch == '\\') {
                    if (md_is_emphasis_node(current->parent->prev_sibling) ||
                        md_is_emphasis_node(current->parent->next_sibling)) {
                        return 1;
                    }
                }
            }
        }
        previous = current;
    }
    return 0;
}

static int md_text_visible(th_tree *tree, th_node *node) {
    const Py_UCS4 *text = need_text(tree, node);
    if (text == NULL && node->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
        return 0;                             /* GCOVR_EXCL_LINE: the walk reports the failure */
    }
    for (Py_ssize_t index = 0; index < node->text_len; index++) {
        if (!Py_UNICODE_ISSPACE(text[index])) {
            return 1;
        }
    }
    return 0;
}

static int md_subtree_visible(th_tree *tree, th_node *root) {
    th_node *current = root;
    while (current != NULL) {
        TH_WORK_STEP();
        if (current->type == TH_NODE_TEXT && md_text_visible(tree, current)) {
            return 1;
        }
        if (current->type == TH_NODE_ELEMENT && is_md_skipped(current)) {
            while (current != root && current->next_sibling == NULL) {
                current = current->parent;
            }
            current = current == root ? NULL : current->next_sibling;
            continue;
        }
        current = preorder_next(current, root);
    }
    return 0;
}

static int md_is_html_br(const th_node *node) {
    return node->type == TH_NODE_ELEMENT && node->ns == TH_NS_HTML && node->atom == TH_TAG_BR;
}

/* Whether the siblings strictly between from and to write a visible character, checking their own text before any
   subtree. A converter can render any element as nothing, so with converters only text counts. */
static int md_gap_visible(md_ctx *ctx, th_node *from, th_node *to) {
    for (th_node *node = from->next_sibling; node != to; node = node->next_sibling) {
        if (node->type == TH_NODE_TEXT && md_text_visible(ctx->tree, node)) {
            return 1;
        }
    }
    if (ctx->opt->converters != NULL) {
        return 0;
    }
    for (th_node *node = from->next_sibling; node != to; node = node->next_sibling) {
        if (node->type == TH_NODE_ELEMENT && md_subtree_visible(ctx->tree, node)) {
            return 1;
        }
    }
    return 0;
}

/* Two hard breaks with nothing visible between them would end the paragraph inside the emphasis, so a break next to
   such a gap is written as a tag. */
static int md_repeated_br_in_emphasis(md_ctx *ctx, th_node *node) {
    if (!md_is_emphasis_node(node->parent)) {
        return 0;
    }
    th_node *before = node->prev_sibling;
    while (before != NULL && !md_is_html_br(before)) {
        before = before->prev_sibling;
    }
    if (before != NULL && !md_gap_visible(ctx, before, node)) {
        return 1;
    }
    th_node *after = node->next_sibling;
    while (after != NULL && !md_is_html_br(after)) {
        after = after->next_sibling;
    }
    return after != NULL && !md_gap_visible(ctx, node, after);
}

/* Emit a configured option string, which may hold non-ASCII (a typographic
   quote, a unicode bullet), decoding its UTF-8 to code points. */
static void md_puts8(sbuf *out, const char *text) {
    sbuf_put_utf8(out, text, (Py_ssize_t)strlen(text));
}

/* The first code point of a configured option string, which reads as 0 when it is empty. */
static Py_UCS4 md_first_cp(const char *text) {
    Py_ssize_t index = 0;
    return utf8_next(text, (Py_ssize_t)strlen(text), &index);
}

/* How many code points a configured option string holds: the bytes that do not continue a sequence. */
static Py_ssize_t md_cp_len(const char *text) {
    Py_ssize_t count = 0;
    for (const char *cursor = text; *cursor != '\0'; cursor++) {
        count += (*cursor & 0xC0) != 0x80;
    }
    return count;
}

/* The unordered-list marker for a list depth levels deep: the bullets' code points, cycled. */
static Py_UCS4 md_bullet_at(const char *bullets, Py_ssize_t depth) {
    if (bullets[1] == '\0') {
        return (unsigned char)bullets[0];
    }
    Py_ssize_t len = (Py_ssize_t)strlen(bullets);
    Py_ssize_t index = 0;
    for (Py_ssize_t skip = depth % md_cp_len(bullets); skip > 0; skip--) {
        utf8_next(bullets, len, &index);
    }
    return utf8_next(bullets, len, &index);
}

/* Indent what follows by count more columns, one list level deeper, and return the
   prefix length to pop back to after the nested block. Past TH_MAX_INDENT_LEVELS the
   prefix stops growing and deeper content lays out at that depth. */
static Py_ssize_t md_indent(md_ctx *ctx, Py_ssize_t count) {
    Py_ssize_t base = ctx->prefix.len;
    ctx->indent_levels += 2;
    if (ctx->indent_levels <= TH_MAX_INDENT_LEVELS) {
        for (Py_ssize_t index = 0; index < count; index++) {
            sbuf_putc(&ctx->prefix, ' ');
        }
    }
    return base;
}

/* Write the continuation prefix at the head of a fresh line. */
static void md_write_prefix(md_ctx *ctx) {
    sbuf_put_run(&ctx->out, ctx->prefix.data, ctx->prefix.len);
}

/* Write the prefix for a blank separator line with its trailing spaces trimmed,
   so a plain blank line stays empty and a blockquote shows ">" not "> ". */
static void md_write_blank_prefix(md_ctx *ctx) {
    Py_ssize_t len = ctx->prefix.len;
    while (len > 0 && ctx->prefix.data[len - 1] == ' ') {
        len--;
    }
    sbuf_put_run(&ctx->out, ctx->prefix.data, len);
}

static Py_ssize_t md_line_end(const md_ctx *ctx) {
    Py_ssize_t end = ctx->out.len;
    while (end > 0) {
        Py_UCS4 ch = ctx->out.data[end - 1];
        if (ch == '\n' || (!Py_UNICODE_ISSPACE(ch) && ch != 0xFEFF)) {
            break;
        }
        end--;
    }
    return end;
}

/* What a line opens for a reader: nothing, the HTML block of a tag alone on its line, or another HTML block that only a
   blank line ends. */
enum { MD_HTML_LINE_NONE, MD_HTML_LINE_TAG, MD_HTML_LINE_BLOCK };

static int md_html_block_start(const Py_UCS4 *data, Py_ssize_t start, Py_ssize_t end, int whole, Py_ssize_t *after);
static int md_html_space(Py_UCS4 ch);
static int md_scan_pipe(const Py_UCS4 *data, Py_ssize_t first, Py_ssize_t end);
static void md_scan_line(md_scan *scan, const Py_UCS4 *data, Py_ssize_t start, Py_ssize_t end);
static void md_scan_to(md_ctx *ctx, Py_ssize_t stop);
static int md_scan_match(md_scan *scan, const Py_UCS4 *data, Py_ssize_t end, Py_ssize_t last, Py_ssize_t *pos,
                         Py_ssize_t *col);
static int md_scan_plain(Py_UCS4 ch);
static int md_scan_delimiter(const Py_UCS4 *data, Py_ssize_t first, Py_ssize_t end);
static void md_link_cross(md_link *link, const sbuf *out, const sbuf *prefix, int in_cell);
static int md_link_ends(const md_hold *link);

/* The places a reader may stand in the links held, in all of them. */
static unsigned md_link_held(const md_link *link) {
    unsigned held = 0;
    for (int index = 0; index < MD_HOLDS; index++) {
        held |= link->hold[index].places;
    }
    return held;
}

/* Whether the line being written is the first of a converter's buffer and continues the line around the element. The
   buffer is searched for a newline only past where the last call stopped, so the calls cost linear time in all. */
static int md_lead_continues(md_ctx *ctx) {
    while (ctx->lead_in && ctx->lead_scan < ctx->out.len) {
        TH_WORK_STEP();
        ctx->lead_in = ctx->out.data[ctx->lead_scan++] != '\n';
    }
    return ctx->lead_in;
}

/* md_line_html's reading of a document without converters, where only the walk writes a line: a raw table or list on
   one line (start condition 6), or a single tag with nothing else on its line, as a `<br>` or a raw `<img>` leaves
   (condition 7). Escaped prose never puts a bare `<` there before a letter; an autolink does, and its scheme or address
   runs on where a tag name ends at a space or `>`. A tag's attribute values are double-quoted and may hold a `>`.

   The line only grows between calls, so what its head settles holds for the rest of it, and the scan for an unquoted
   `>` resumes where the last one stopped: a line read again once per space the wrap check meets costs its length once.
   The writer resets tag_line wherever it rewrites text the scan read or swaps the output, and a newline past the scan
   starts a new line. */
static int md_line_tag(md_ctx *ctx, Py_ssize_t end) {
    static const char lead[] = " >-*+.)0123456789";
    const Py_UCS4 *data = ctx->out.data;
    for (;;) {
        if (ctx->tag_line < 0) {
            Py_ssize_t start = end;
            while (start > 0 && data[start - 1] != '\n') {
                TH_WORK_STEP();
                start--;
            }
            while (start < end && data[start] < 0x80 && memchr(lead, (int)data[start], sizeof(lead) - 1) != NULL) {
                TH_WORK_STEP();
                start++;
            }
            /* a head of the container lead alone is left unread, as the text written next extends it */
            if (start + 1 >= end) {
                return MD_HTML_LINE_NONE;
            }
            ctx->tag_line = start;
            ctx->tag_kind = MD_HTML_LINE_NONE;
            ctx->tag_quoted = 0;
            Py_ssize_t name = start + 1 + (data[start + 1] == '/');
            Py_ssize_t scan = name;
            while (data[start] == '<' && is_ascii_alpha(data[scan])) { /* the line ends on a `>`, which is no letter */
                TH_WORK_STEP();
                scan++;
            }
            ctx->tag_scan = scan;
            if (scan > name && (data[scan] == ' ' || data[scan] == '>')) {
                int block = ser_value_iequals(&data[name], scan - name, "table") ||
                            ser_value_iequals(&data[name], scan - name, "ol") ||
                            ser_value_iequals(&data[name], scan - name, "ul") ||
                            ser_value_iequals(&data[name], scan - name, "menu") ||
                            ser_value_iequals(&data[name], scan - name, "blockquote");
                ctx->tag_kind = block ? MD_HTML_LINE_BLOCK : MD_HTML_LINE_TAG;
            }
        }
        int fresh = 1;
        for (; ctx->tag_scan < end - 1; ctx->tag_scan++) {
            TH_WORK_STEP();
            Py_UCS4 ch = data[ctx->tag_scan];
            if (ch == '\n') {
                fresh = 0;
                break;
            }
            if (ctx->tag_kind != MD_HTML_LINE_TAG) {
                continue;
            }
            if (ch == '"') {
                ctx->tag_quoted = !ctx->tag_quoted;
            } else if (ch == '>' && !ctx->tag_quoted) {
                ctx->tag_kind = MD_HTML_LINE_NONE; /* the tag ends before the line does, so it is not alone on it */
            }
        }
        if (fresh) {
            return ctx->tag_kind;
        }
        ctx->tag_line = -1;
    }
}

/* Past the container markers the line from data[at] to end opens with (CommonMark 5.1, 5.2), and the whitespace,
   spaces or tabs, around them: a quote's `>`, and a list item's `-`, `+`, `*`, or one to nine digits and a `.` or `)`,
   which is a marker only when whitespace or the line end follows; whole says the line is complete, so a marker that
   ends it so far is not one the text written next may still run into. */
static Py_ssize_t md_html_line_head(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end, int whole) {
    for (;;) {
        TH_WORK_STEP();
        while (at < end && (data[at] == ' ' || data[at] == '\t')) {
            TH_WORK_STEP();
            at++;
        }
        if (at < end && data[at] == '>') {
            at++;
            continue;
        }
        Py_ssize_t marker = at;
        while (marker < end && marker - at < 10 && is_ascii_digit(data[marker])) {
            marker++;
        }
        if (marker > at) {
            marker +=
                marker - at < 10 && marker < end && (data[marker] == '.' || data[marker] == ')') ? 1 : at - marker;
        } else if (at < end && (data[at] == '-' || data[at] == '+' || data[at] == '*')) {
            marker++;
        }
        if (marker == at || (marker == end ? !whole : data[marker] != ' ' && data[marker] != '\t')) {
            return at;
        }
        at = marker;
    }
}

/* The HTML block start condition (md_html_block_start) of the line that ends at data[end], read past its container
   markers. */
static int md_line_block_start(const Py_UCS4 *data, Py_ssize_t end) {
    Py_ssize_t start = end;
    while (start > 0 && data[start - 1] != '\n') {
        TH_WORK_STEP();
        start--;
    }
    Py_ssize_t after;
    return md_html_block_start(data, md_html_line_head(data, start, end, 1), end, 1, &after);
}

/* What the line written so far opens (CommonMark 4.6). A reader copies the lines after an HTML block out verbatim,
   their backslash escapes and code fences dead, so the caller keeps what it writes next off them. The line is read from
   the output rather than from the prefix, past whatever a container leads a line with (indentation, quote markers, a
   list item's marker), since the prefix may have grown or shrunk since the line was written and a reader need not agree
   that its container closed. A document with converters reads its lines by the grammar (md_html_block_start): a
   converter's result may hold any tag there, and any line of start condition 6 opens a block; every line is then read
   at most twice in a row by the wrap check, since the word it lets onto a lone tag's line ends that tag's being alone.
   One without them keeps md_line_tag's reading. */
static int md_line_html(md_ctx *ctx) {
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t end = md_line_end(ctx);
    /* the walk writes a raw block and a lone tag whole, each ending on its `>`, so the scan back is skipped for any
       other line; a converter's result, which may stop anywhere, is read as it returns (md_html_block_open) */
    if (end == 0 || data[end - 1] != '>' || md_lead_continues(ctx)) {
        return MD_HTML_LINE_NONE;
    }
    if (ctx->opt->converters == NULL) {
        return md_line_tag(ctx, end);
    }
    int kind = md_line_block_start(data, end);
    return kind == 7 ? MD_HTML_LINE_TAG : kind == 6 ? MD_HTML_LINE_BLOCK : MD_HTML_LINE_NONE;
}

static int md_line_opens_html(md_ctx *ctx) {
    return md_line_html(ctx) != MD_HTML_LINE_NONE;
}

/* Whether the output ends with a pipe table that the next line, written at the table's depth or deeper, would
   join: a GFM reader takes the line under a table as one more row (GFM 4.10) and cuts it at every pipe before it
   reads inline spans, so a code span holding one is split and its text read as markup. A line of a container the
   table sat in is not a row, so an item marker after the table's own item stays tight. */
static int md_after_table(md_ctx *ctx) {
    return ctx->out.len == ctx->table_end && ctx->prefix.len >= ctx->table_prefix;
}

/* Position the cursor at the start of a fresh, prefixed line for the next block,
   collapsing the margin with the previous block (a blank line when either side
   is loose). loose marks whether this block wants blank lines around it. */
static void md_suspend_markers(md_ctx *ctx, Py_ssize_t base);
static void md_close_open_syntax(md_ctx *ctx);
static void md_scan_close(md_ctx *ctx);
static TH_NOINLINE int md_result_closed(md_ctx *ctx, PyObject *result, unsigned seen, int starts);
static int md_result_heads(PyObject *result);
static int md_head_blank(md_ctx *ctx, Py_ssize_t at);
static int md_head_run(md_ctx *ctx, PyObject *result);
static Py_ssize_t md_head_digits(md_ctx *ctx);
static int md_result_delimits(PyObject *result);

/* A result's closing fence closes only if the line ends where the result left it (md_html_block_open). */
static void md_settle_fence(md_ctx *ctx) {
    ctx->fence_doubt |= ctx->fence_end >= 0 && ctx->fence_end != ctx->out.len;
    ctx->fence_end = -1;
}

/* Where md_settle_label settles a code span: at a line ending inside its block, at the block's end, or where a
   converter's result goes on with the line, which the writer cannot read yet. */
enum { MD_SETTLE_LINE, MD_SETTLE_BLOCK, MD_SETTLE_FORCE, MD_SETTLE_SPAN };

static void md_settle_label(md_ctx *ctx, int when);

/* Whether the next block line of a started block gets a blank line before it: a list item starts with at most one
   blank line (CommonMark 5.2), and a marker line with nothing after it already is one; an HTML block ends at a blank
   line alone (4.6), so one follows it in a tight item and under single spacing too. */
static int md_blank_before(md_ctx *ctx, int loose) {
    return ((ctx->pending_loose || loose) && !ctx->tight && !ctx->opt->block_spacing_single && !ctx->item_marker) ||
           ctx->interrupt_blank || md_after_table(ctx) || md_line_opens_html(ctx);
}

/* Whether a block element's result would go on the line after the output's with no blank line between, where a
   paragraph a converter's result left going takes it in (md_block_line). */
static int md_block_runs_on(md_ctx *ctx) {
    return (ctx->line_has_content || (ctx->started && !ctx->suppress_break)) && !md_blank_before(ctx, 1);
}

/* How the writer leaves the line md_settle_item_line reads: for a block of its own, at a line ending inside a block,
   which may be a converter's, or as the item ends. */
enum { MD_ITEM_BLOCK, MD_ITEM_BREAK, MD_ITEM_END };

/* Settle the line of the last list item's marker, or the line after it, as the writer leaves it the way how says.
   Where the marker's line holds whitespace alone past the marker, the item starts with a blank line (CommonMark 5.2
   rule 3), which cannot interrupt a paragraph and which a blank line after it ends. Under a line with content an
   empty comment takes the place of that whitespace, which shows nothing at the end of a line, so the item starts with
   that HTML block instead, its content where the writer indents it. Elsewhere the line after is read too: one the
   writer leaves for a block of its own holding whitespace alone, as an inline element that writes nothing leaves it,
   takes the comment the same way, so it is no blank line; a blank line a converter's result writes there ends the
   item as it would anywhere. A block put past a marker line left blank takes no blank line before it (item_marker). */
static void md_settle_item_line(md_ctx *ctx, int how) {
    Py_ssize_t at = ctx->item_line;
    if (at == 0) {
        return;
    }
    ctx->item_line = 0;
    for (Py_ssize_t index = at; index < ctx->out.len; index++) {
        TH_WORK_STEP();
        if (ctx->out.data[index] != ' ' && ctx->out.data[index] != '\t') {
            return;
        }
    }
    if (ctx->item_after ? how == MD_ITEM_BLOCK : ctx->item_interrupts) {
        ctx->out.len = at;
        ctx->break_end = -1; /* as for the trim in md_start_line */
        md_forget_label_walks(ctx);
        md_puts8(&ctx->out, "<!---->");
        ctx->line_has_content = 1;
        return;
    }
    if (ctx->item_after || how == MD_ITEM_END) {
        return;
    }
    if (how == MD_ITEM_BLOCK) {
        /* the line holds no paragraph for the block to interrupt */
        ctx->item_marker = 1;
        ctx->interrupt_blank = 0;
    }
    ctx->item_line = -1; /* the line the writer opens next is read once it leaves it */
}

/* Mark the line just opened after a list item's marker line that md_settle_item_line left blank. */
static void md_item_next_line(md_ctx *ctx) {
    if (ctx->item_line < 0) {
        ctx->item_line = ctx->out.len;
        ctx->item_after = 1;
    }
}

static void md_start_line(md_ctx *ctx, int loose) {
    if (ctx->label.start >= 0) {
        md_settle_label(ctx, MD_SETTLE_BLOCK);
    }
    md_settle_fence(ctx);
    ctx->tag_line = -1; /* the trim below may cut the output back past where md_line_tag read */
    md_suspend_markers(ctx, ctx->marker_base);
    ctx->block_ended = 0;
    ctx->html_head = -1; /* the line ends, and the trim below may cut the output back past where it was recorded */
    ctx->code_end = -1;
    ctx->fence_tail = -1;
    int started = ctx->started;
    int ends = started || !md_lead_continues(ctx);
    if (!ctx->started) {
        ctx->started = 1;
        md_write_prefix(ctx);
    } else if (ctx->suppress_break) {
        ctx->suppress_break = 0;
    } else {
        /* a list item that starts with a blank line ends at the next one */
        md_settle_item_line(ctx, MD_ITEM_BLOCK);
        /* an empty block quote left its "> " prefix on the line with nothing after
           it; trim the trailing spaces so the quoted blank line reads as ">" */
        if (!ctx->line_has_content) {
            Py_ssize_t end = ctx->out.len;
            while (end > 0 && ctx->out.data[end - 1] == ' ') {
                end--;
            }
            if (end > 0 && ctx->out.data[end - 1] == '>') {
                ctx->out.len = end;
                ctx->break_end = -1; /* a hard break that ended on the trimmed line no longer ends the output */
                md_forget_label_walks(ctx);
            }
        }
        if (ctx->scan.at >= 0) {
            md_scan_close(ctx);
        }
        int blank = md_blank_before(ctx, loose);
        if (blank) {
            sbuf_putc(&ctx->out, '\n');
            md_write_blank_prefix(ctx);
            ctx->title_open = 0; /* a title does not run past a blank line */
            /* a top-level block after a blank line, past the line ending written next, starts where no paragraph,
               container or construct a result may leave open goes on, unless a result had a fence or container to
               leave open there (md_scan_start); the first starts at 0 */
            if (ctx->prefix.len == 0) {
                ctx->top_line = ctx->out.len + 1;
            }
        }
        /* past a line ending alone, a paragraph a converter's result left going takes the next block's line in, and
           with it the backtick run or link destination the result left open */
        ends = blank;
        sbuf_putc(&ctx->out, '\n');
        md_write_prefix(ctx);
        md_item_next_line(ctx);
        ctx->line_has_content = 0;
    }
    if (ends) {
        /* a converted element's first line is the line its result goes on, which a backtick run an earlier result
           left open still pairs on, so the code spans in it stay raw */
        int raw = ctx->code_raw && !started;
        md_close_open_syntax(ctx);
        ctx->code_raw = raw;
    }
    ctx->interrupt_blank = 0;
    ctx->item_marker = 0;
    ctx->para_start = 1;
    ctx->pending_loose = loose;
    ctx->space_pending = 0;
    ctx->drop_space = 1;
}

static void md_block_line(md_ctx *ctx, int loose) {
    /* A stripped wrapper or task checkbox can leave text on a line reserved for a block. */
    if (ctx->line_has_content) {
        ctx->started = 1;
        ctx->suppress_break = 0;
    }
    md_start_line(ctx, loose);
}

/* Start a new continuation line inside the current block (a <br> or a code-block
   line break): one newline plus the prefix, content reset but the block open. */
static void md_newline(md_ctx *ctx) {
    if (ctx->label.start >= 0) {
        md_settle_label(ctx, MD_SETTLE_LINE);
    }
    md_settle_fence(ctx);
    md_settle_item_line(ctx, MD_ITEM_BREAK);
    sbuf_putc(&ctx->out, '\n');
    md_write_prefix(ctx);
    md_item_next_line(ctx);
    ctx->line_has_content = 0;
    ctx->para_start = 0;
    ctx->space_pending = 0;
    ctx->drop_space = 1;
}

/* Write a hard break, remembering where it sits so an emphasis run that closes right
   after it can put its closing delimiter in front of it (md_put_close). A line of only
   spaces is blank (CommonMark 4.9) and ends the paragraph, so a break with nothing
   before it on its line takes the backslash spelling whatever the style. So does a
   break after a tag alone on its line: with only spaces behind it the tag opens an HTML
   block (4.6) that takes the rest of the paragraph as raw HTML. */
static int md_opener_ends_output(md_ctx *ctx) {
    Py_ssize_t index = ctx->marker_count;
    while (index > ctx->marker_base && !ctx->markers[index - 1].emitted) {
        index--;
    }
    if (index == ctx->marker_base) {
        return 0;
    }
    const md_marker *marker = &ctx->markers[index - 1];
    return marker->open_at + marker->open_len == md_line_end(ctx);
}

static void md_write_break(md_ctx *ctx) {
    if (ctx->block_ended) {
        md_block_line(ctx, 1); /* the break opens the block after an inner one, so it leads that block's line */
    }
    ctx->break_start = ctx->out.len;
    /* a run opened with nothing after it would take the spaces as the space after its delimiter, which settles it
       as a raw tag, and the break would leave that tag alone on its line */
    int backslash = ctx->opt->line_break == TH_MD_BREAK_BACKSLASH || !ctx->line_has_content ||
                    md_line_opens_html(ctx) || md_opener_ends_output(ctx);
    sbuf_puts(&ctx->out, backslash ? "\\" : "  ");
    md_newline(ctx);
    ctx->break_end = ctx->out.len;
}

/* Write an emphasis run's closing delimiter. When the run's content ended with a hard
   break that nothing has followed yet, the delimiter would open the next line, where it
   is not right-flanking (CommonMark 6.2) and cannot close, so it goes in front of the
   break and the break is written again after it. The record of the break belongs to the
   output as it stands: a converter or table cell sets it aside with the output and starts
   with none, and whatever cuts the output back (here, or md_block_line trimming the line
   the break left) drops it, so only a break that still ends this output matches. */
static void md_put_close(md_ctx *ctx, const char *close) {
    if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return;            /* GCOVR_EXCL_LINE: allocation failure */
    }
    if (ctx->out.len == ctx->break_end) {
        ctx->out.len = ctx->break_start;
        ctx->break_end = -1; /* md_write_break can close enclosing runs before it records the break again */
        md_forget_label_walks(ctx);
        ctx->tag_line = -1; /* the line the break ended runs on */
        md_puts8(&ctx->out, close);
        ctx->line_has_content = 1;
        md_write_break(ctx);
        return;
    }
    md_puts8(&ctx->out, close);
}

static Py_ssize_t md_line_column(md_ctx *ctx) {
    for (Py_ssize_t cursor = ctx->out.len; cursor > ctx->line_checked; cursor--) {
        if (ctx->out.data[cursor - 1] == '\n') {
            ctx->line_start = cursor;
            break;
        }
    }
    ctx->line_checked = ctx->out.len;
    return ctx->out.len - ctx->line_start;
}

/* Emit the one space a collapsed whitespace run owes, unless it falls at a line
   start or has been marked for dropping (the start of a block). When word
   wrapping is on, a break replaces the space once the following word would carry
   the line past wrap_width (greedy: never split a word, honor the prefix). */
static void md_flush_space(md_ctx *ctx) {
    int drop = ctx->drop_space;
    ctx->drop_space = 0;
    int word = ctx->pending_word;
    ctx->pending_word = 0;
    if (!ctx->space_pending) {
        return;
    }
    ctx->space_pending = 0;
    /* every line start sets drop_space, so a line-start space is already covered
       by drop and the wrap check below only ever sees a mid-line space */
    if (drop) {
        return;
    }
    /* a tag left alone on its line by a wrap would open an HTML block there, so its line runs on */
    if (ctx->opt->wrap_width > 0 && ctx->no_wrap == 0 && md_line_column(ctx) + 1 + word > ctx->opt->wrap_width &&
        md_line_html(ctx) != MD_HTML_LINE_TAG) {
        md_newline(ctx);
        /* the break consumed the owed space and the wrapped word follows it with
           no leading space, so clear the drop md_newline raised for a real <br> */
        ctx->drop_space = 0;
        return;
    }
    sbuf_putc(&ctx->out, ' ');
}

static void md_settle_pending(md_ctx *ctx) {
    ctx->pending = ctx->marker_count > ctx->marker_base ? &ctx->markers[ctx->marker_count - 1] : NULL;
}

/* What a character is to the CommonMark flanking rules: whitespace, ASCII punctuation,
   or (0) anything else. */
enum { MD_EDGE_SPACE = 1, MD_EDGE_PUNCT = 2 };
/* U+3000 is the highest Zs space; direct indexing keeps the ASCII lookup unchanged. */
static const uint8_t MD_EDGE[0x3001] = {
    ['\t'] = MD_EDGE_SPACE,   ['\n'] = MD_EDGE_SPACE,   ['\f'] = MD_EDGE_SPACE,   ['\r'] = MD_EDGE_SPACE,
    [' '] = MD_EDGE_SPACE,    ['!'] = MD_EDGE_PUNCT,    ['"'] = MD_EDGE_PUNCT,    ['#'] = MD_EDGE_PUNCT,
    ['$'] = MD_EDGE_PUNCT,    ['%'] = MD_EDGE_PUNCT,    ['&'] = MD_EDGE_PUNCT,    ['\''] = MD_EDGE_PUNCT,
    ['('] = MD_EDGE_PUNCT,    [')'] = MD_EDGE_PUNCT,    ['*'] = MD_EDGE_PUNCT,    ['+'] = MD_EDGE_PUNCT,
    [','] = MD_EDGE_PUNCT,    ['-'] = MD_EDGE_PUNCT,    ['.'] = MD_EDGE_PUNCT,    ['/'] = MD_EDGE_PUNCT,
    [':'] = MD_EDGE_PUNCT,    [';'] = MD_EDGE_PUNCT,    ['<'] = MD_EDGE_PUNCT,    ['='] = MD_EDGE_PUNCT,
    ['>'] = MD_EDGE_PUNCT,    ['?'] = MD_EDGE_PUNCT,    ['@'] = MD_EDGE_PUNCT,    ['['] = MD_EDGE_PUNCT,
    ['\\'] = MD_EDGE_PUNCT,   [']'] = MD_EDGE_PUNCT,    ['^'] = MD_EDGE_PUNCT,    ['_'] = MD_EDGE_PUNCT,
    ['`'] = MD_EDGE_PUNCT,    ['{'] = MD_EDGE_PUNCT,    ['|'] = MD_EDGE_PUNCT,    ['}'] = MD_EDGE_PUNCT,
    ['~'] = MD_EDGE_PUNCT,    [0xA0] = MD_EDGE_SPACE,   [0x1680] = MD_EDGE_SPACE, [0x2000] = MD_EDGE_SPACE,
    [0x2001] = MD_EDGE_SPACE, [0x2002] = MD_EDGE_SPACE, [0x2003] = MD_EDGE_SPACE, [0x2004] = MD_EDGE_SPACE,
    [0x2005] = MD_EDGE_SPACE, [0x2006] = MD_EDGE_SPACE, [0x2007] = MD_EDGE_SPACE, [0x2008] = MD_EDGE_SPACE,
    [0x2009] = MD_EDGE_SPACE, [0x200A] = MD_EDGE_SPACE, [0x202F] = MD_EDGE_SPACE, [0x205F] = MD_EDGE_SPACE,
    [0x3000] = MD_EDGE_SPACE,
};

static inline uint8_t md_edge(Py_UCS4 ch) {
    return ch < sizeof(MD_EDGE) ? MD_EDGE[ch] : 0;
}

static int md_is_ascii_punct(Py_UCS4 ch) {
    return md_edge(ch) == MD_EDGE_PUNCT;
}

static const char *md_alternate_run(md_ctx *ctx, const md_marker *marker);

/* Whether a backslash escapes data[at]: an odd run of them ends right before it, as an even run escapes only itself. */
static int md_escaped(const Py_UCS4 *data, Py_ssize_t at) {
    if (at == 0 || data[at - 1] != '\\') {
        return 0;
    }
    Py_ssize_t run = at - 1;
    while (run > 0 && data[run - 1] == '\\') {
        TH_WORK_STEP();
        run--;
    }
    return (at - run) % 2 == 1;
}

/* Whether marker[index] must fall back to raw inline HTML because its Markdown
   delimiter would not survive a round-trip. Three ways it fails: it touches an
   identical delimiter, the run of an enclosing marker opened in the same batch included,
   so the two runs merge into one, unless the other emphasis character can take its
   place; a ~~ run nests directly in another, which opens a code fence (and commonmark.js
   has no strikethrough); or its flanking context (CommonMark 6.2) leaves neither side
   able to pair. The flanking test runs only for a single-text-node element, where the
   surrounding characters are known without a subtree scan, so the walk stays linear;
   md_settle_run checks the rest once the content is written. */
static int md_marker_html(md_ctx *ctx, Py_ssize_t index, Py_ssize_t first) {
    md_marker *marker = &ctx->markers[index];
    if (marker->node == NULL) {
        return 0;
    }
    Py_ssize_t len = ctx->out.len;
    /* an enclosing `*` opened together with this `**` reads as `***`, which nests the
       same way (CommonMark 6.2 rule 14), so only that pairing keeps its delimiters */
    if (len > 0 && ctx->out.data[len - 1] == md_first_cp(marker->open) && !md_escaped(ctx->out.data, len - 1) &&
        !(index > first && md_cp_len(ctx->markers[index - 1].open) < md_cp_len(marker->open))) {
        const char *alternate = md_alternate_run(ctx, marker);
        if (alternate == NULL) {
            return 1;
        }
        marker->open = alternate;
        marker->close = alternate;
        return 0;
    }
    /* a ~~ run directly inside another: the pair would read as `~~~~`. Split rather than one
       compound condition: clang's branch instrumentation miscounts the short-circuit edges of
       (... && ...) || ... and, depending on the fuzz corpus, fails the gate */
    if (marker->flags & MD_MARK_STRIKE) {
        if (index > first && (ctx->markers[index - 1].flags & MD_MARK_STRIKE)) {
            return 1;
        }
        if (index + 1 < ctx->marker_count && (ctx->markers[index + 1].flags & MD_MARK_STRIKE)) {
            return 1;
        }
    }
    return (marker->flags & MD_MARK_CLOSE_FAILS) ||
           ((marker->flags & MD_MARK_OPEN_PUNCT) && md_edge(len > 0 ? ctx->out.data[len - 1] : ' ') == 0);
}

/* The characters a run's raw-HTML open and close tags take together. */
static Py_ssize_t md_tags_len(uint8_t html) {
    return (Py_ssize_t)(strlen(MD_HTML_TAGS[html - 1][0]) + strlen(MD_HTML_TAGS[html - 1][1]));
}

/* Spend md_ctx.tags_left on one more pair of a run's raw-HTML tags; 0 when it does not cover them. */
static int md_fund_tags(md_ctx *ctx, uint8_t html) {
    Py_ssize_t cost = md_tags_len(html);
    if (cost > ctx->tags_left) {
        return 0;
    }
    ctx->tags_left -= cost;
    return 1;
}

/* Whether md_emit_pending left an emphasis run closed for the block: it wrote nothing, so it owes no close either. */
static inline int md_folded(const md_marker *marker) {
    return marker->html != MD_HTML_NONE && marker->open[0] == '\0';
}

static Py_ssize_t md_head_start(const Py_UCS4 *out, Py_ssize_t at);
static void md_widen_item(md_ctx *ctx, PyObject *result);

/* Emit the deferred opening markers from outermost to innermost (skipping any
   already written), so nested emphasis opens in source order. */
static TH_NOINLINE void md_emit_pending(md_ctx *ctx) {
    Py_ssize_t first = ctx->marker_count;
    while (first > ctx->marker_base && !ctx->markers[first - 1].emitted) {
        first--;
    }
    unsigned opened = 0; /* the kinds of run, as bits of enum md_html, opened here around the next one */
    for (Py_ssize_t index = first; index < ctx->marker_count; index++) {
        md_marker *marker = &ctx->markers[index];
        /* An inner close next to its parent's star run otherwise merges into one run. */
        if (marker->node != NULL && strcmp(marker->open, "*") == 0 && marker->node->next_sibling == NULL &&
            marker->node->parent->ns == TH_NS_HTML &&
            (marker->node->parent->atom == TH_TAG_EM || marker->node->parent->atom == TH_TAG_I) && ctx->out.len > 0 &&
            md_edge(ctx->out.data[ctx->out.len - 1]) == MD_EDGE_PUNCT) {
            marker->open = "_";
            marker->close = "_";
        }
        if ((ctx->deep_block_span || marker->spanning) && marker->html != 0) {
            marker->open = MD_HTML_TAGS[marker->html - 1][0];
            marker->close = MD_HTML_TAGS[marker->html - 1][1];
            marker->spanning = 1;
            /* Every block and table cell reopens all the runs around it, which multiplies the output by the nesting
               depth unless the tags are paid for. The outermost run of each kind always reopens, so the block keeps
               its emphasis; a run inside one of its own kind changes nothing a reader sees, so it needs the budget
               to cover its tags and stays closed for this block when it does not. */
            if (ctx->deep_block_span && (opened & (1u << marker->html)) && !md_fund_tags(ctx, marker->html)) {
                marker->open = "";
                marker->close = "";
            }
            opened |= 1u << marker->html;
        } else if (md_marker_html(ctx, index, first)) {
            marker->open = MD_HTML_TAGS[marker->html - 1][0];
            marker->close = MD_HTML_TAGS[marker->html - 1][1];
        }
        if (marker->open[0] == '[' && marker->open[1] == '\0' && ctx->out.len > 0 &&
            ctx->out.data[ctx->out.len - 1] == '!') {
            Py_ssize_t slash = ctx->out.len - 1;
            while (slash > 0 && ctx->out.data[slash - 1] == '\\') {
                slash--;
            }
            if (((ctx->out.len - 1 - slash) & 1) == 0) {
                /* CommonMark reads an unescaped ! before a link as an image. */
                ctx->out.data[ctx->out.len - 1] = '\\';
                sbuf_putc(&ctx->out, '!');
                md_forget_label_walks(ctx);
            }
        }
        if (marker->open[0] == '[' && TH_UNLIKELY(ctx->result_end >= 0)) {
            /* a line a result began or put markers on may start a paragraph whatever the lines before hold */
            Py_ssize_t line = md_head_start(ctx->out.data, ctx->out.len);
            if (line >= 0 && ctx->result_end >= line) {
                marker->flags |= MD_MARK_LABEL | MD_MARK_LABEL_READ;
            } else if (!ctx->line_has_content) {
                marker->flags |= MD_MARK_LABEL;
            }
        } else if (marker->open[0] == '[' && !ctx->line_has_content && ctx->para_start) {
            marker->flags |= MD_MARK_LABEL;
        }
        marker->open_at = ctx->out.len;
        if (marker->open[0] != '\0' && marker->open[1] == '\0') {
            sbuf_putc(&ctx->out, (unsigned char)marker->open[0]);
        } else {
            md_puts8(&ctx->out, marker->open);
        }
        marker->open_len = ctx->out.len - marker->open_at;
        marker->emitted = 1;
        ctx->open_markers++;
        /* an empty delimiter writes nothing, so the next character still starts the line */
        if (marker->open_len > 0) {
            ctx->line_has_content = 1;
        }
    }
}

/* Called just before any visible character: settle the owed space first (so it
   stays outside an emphasis run), then open any markers that were waiting for
   real content. */
static void md_before_visible(md_ctx *ctx) {
    if (ctx->block_ended) {
        md_block_line(ctx, 1);
    }
    md_flush_space(ctx);
    if (TH_UNLIKELY(ctx->item_widen)) {
        ctx->item_widen = 0;
        md_widen_item(ctx, NULL);
    }
    if (ctx->pending != NULL && !ctx->pending->emitted) {
        md_emit_pending(ctx);
    }
}

/* What each ASCII character means to running text, as bits, so one lookup answers
   both whether it escapes under the options (md_ctx.escape_mask) and whether it ends
   a bulk-copied run (md_ctx.run_stop). Leading line markers (#, >, -, +, =, |, :) are
   handled separately, only at the very start of a line. */
enum {
    MD_CH_ESCAPE = 1,     /* always escaped; GFM strikes through text between tildes */
    MD_CH_ASTERISK = 2,   /* escaped unless Escaping(asterisks=False) */
    MD_CH_UNDERSCORE = 4, /* escaped unless Escaping(underscores=False) */
    MD_CH_ALL = 8,        /* escaped only by the "all" mode */
    MD_CH_CONTEXT = 16,   /* escaped by what follows it (md_escape_by_context) */
    MD_CH_SPACE = 32,     /* part of a whitespace run */
    MD_CH_PAREN = 64,     /* escaped while a converter's result leaves a link destination open */
    MD_CH_SLOW = 128,     /* a backtick or `)`, which may escape another way or not at all; in no mask */
};

static const uint8_t MD_ASCII[128] = {
    ['\t'] = MD_CH_SPACE,
    ['\n'] = MD_CH_SPACE,
    ['\f'] = MD_CH_SPACE,
    ['\r'] = MD_CH_SPACE,
    [' '] = MD_CH_SPACE,
    ['\\'] = MD_CH_ESCAPE,
    ['`'] = MD_CH_ESCAPE | MD_CH_SLOW,
    ['['] = MD_CH_ESCAPE,
    [']'] = MD_CH_ESCAPE,
    ['~'] = MD_CH_ESCAPE,
    ['*'] = MD_CH_ASTERISK,
    ['_'] = MD_CH_UNDERSCORE,
    ['<'] = MD_CH_ALL | MD_CH_CONTEXT,
    ['&'] = MD_CH_ALL | MD_CH_CONTEXT,
    ['>'] = MD_CH_ALL,
    ['#'] = MD_CH_ALL,
    ['+'] = MD_CH_ALL,
    ['-'] = MD_CH_ALL,
    ['='] = MD_CH_ALL,
    ['|'] = MD_CH_ALL,
    ['!'] = MD_CH_ALL,
    [')'] = MD_CH_PAREN | MD_CH_SLOW,
};

/* Whether the `&` at text[index] opens something CommonMark decodes as a character
   reference: `&name;`, `&#digits;` or `&#xhex;`. The name is not looked up, so a
   shape that names no entity is escaped too, which renders the same. */
static int md_starts_reference(const Py_UCS4 *text, Py_ssize_t index, Py_ssize_t len) {
    Py_ssize_t scan = index + 1;
    if (scan < len && text[scan] == '#') {
        scan++;
        if (scan < len && (text[scan] == 'x' || text[scan] == 'X')) {
            scan++;
        }
    }
    Py_ssize_t start = scan;
    while (scan < len && (is_ascii_alpha(text[scan]) || is_ascii_digit(text[scan]))) {
        scan++;
    }
    return scan > start && scan < len && text[scan] == ';';
}

/* Whether a `<` or `&` in running text needs a backslash, which depends on what
   follows it: a `&` can open a character reference, and a `<` before anything but
   whitespace can open raw HTML, a comment or an autolink. The run's end counts as
   a possible tag start, since the next node's text continues the line. A U+2190
   arrow transliterates to "<-", and what follows it decides that `<` the same way,
   since `-` can start an email autolink's local part. */
static int md_escape_by_context(const Py_UCS4 *text, Py_ssize_t index, Py_ssize_t len) {
    if (text[index] == '&') {
        return md_starts_reference(text, index, len);
    }
    return index + 1 == len || !is_space(text[index + 1]);
}

/* The transliterate map: common non-ASCII typography folded to an ASCII spelling.
   Punctuation/symbols plus the Latin-1 and a few Latin-Extended-A accented
   letters, kept as data so the scan is one branch and the ASCII path is free. */
typedef struct {
    Py_UCS4 cp;
    const char *ascii;
} md_translit_entry;

static const md_translit_entry MD_TRANSLIT[] = {
    {0x00A9, "(C)"}, {0x00AB, "\""}, {0x00AE, "(R)"}, {0x00B7, "*"},  {0x00BB, "\""}, {0x00C0, "A"},    {0x00C1, "A"},
    {0x00C2, "A"},   {0x00C3, "A"},  {0x00C4, "A"},   {0x00C5, "A"},  {0x00C6, "AE"}, {0x00C7, "C"},    {0x00C8, "E"},
    {0x00C9, "E"},   {0x00CA, "E"},  {0x00CB, "E"},   {0x00CC, "I"},  {0x00CD, "I"},  {0x00CE, "I"},    {0x00CF, "I"},
    {0x00D0, "D"},   {0x00D1, "N"},  {0x00D2, "O"},   {0x00D3, "O"},  {0x00D4, "O"},  {0x00D5, "O"},    {0x00D6, "O"},
    {0x00D7, "x"},   {0x00D8, "O"},  {0x00D9, "U"},   {0x00DA, "U"},  {0x00DB, "U"},  {0x00DC, "U"},    {0x00DD, "Y"},
    {0x00DE, "Th"},  {0x00DF, "ss"}, {0x00E0, "a"},   {0x00E1, "a"},  {0x00E2, "a"},  {0x00E3, "a"},    {0x00E4, "a"},
    {0x00E5, "a"},   {0x00E6, "ae"}, {0x00E7, "c"},   {0x00E8, "e"},  {0x00E9, "e"},  {0x00EA, "e"},    {0x00EB, "e"},
    {0x00EC, "i"},   {0x00ED, "i"},  {0x00EE, "i"},   {0x00EF, "i"},  {0x00F0, "d"},  {0x00F1, "n"},    {0x00F2, "o"},
    {0x00F3, "o"},   {0x00F4, "o"},  {0x00F5, "o"},   {0x00F6, "o"},  {0x00F8, "o"},  {0x00F9, "u"},    {0x00FA, "u"},
    {0x00FB, "u"},   {0x00FC, "u"},  {0x00FD, "y"},   {0x00FE, "th"}, {0x00FF, "y"},  {0x0152, "OE"},   {0x0153, "oe"},
    {0x0160, "S"},   {0x0161, "s"},  {0x0178, "Y"},   {0x017D, "Z"},  {0x017E, "z"},  {0x2010, "-"},    {0x2011, "-"},
    {0x2013, "-"},   {0x2014, "--"}, {0x2018, "'"},   {0x2019, "'"},  {0x201A, "'"},  {0x201C, "\""},   {0x201D, "\""},
    {0x201E, "\""},  {0x2022, "*"},  {0x2026, "..."}, {0x2190, "<-"}, {0x2192, "->"}, {0x2122, "(TM)"},
};

/* The ASCII spelling for a code point, or NULL to emit it unchanged. ASCII never
   maps, so the common path costs one comparison. */
static const char *md_translit(Py_UCS4 ch) {
    if (ch < 0x80) {
        return NULL;
    }
    for (size_t index = 0; index < sizeof(MD_TRANSLIT) / sizeof(MD_TRANSLIT[0]); index++) {
        if (MD_TRANSLIT[index].cp == ch) {
            return MD_TRANSLIT[index].ascii;
        }
    }
    return NULL;
}

/* Record that the text in out from offset at on came from id (md_origin). */
static void md_add_origin(md_ctx *ctx, Py_ssize_t at, Py_ssize_t id) {
    if (ctx->origin_count > ctx->origin_base) {
        md_origin *last = &ctx->origins[ctx->origin_count - 1];
        if (last->id == id) {
            return;
        }
        if (last->at == at) {
            last->id = id;
            return;
        }
    }
    if (ctx->origin_count == ctx->origin_cap) {
        size_t cap;
        size_t bytes;
        int grew =
            th_grow_cap((size_t)(ctx->origin_count + 1), (size_t)ctx->origin_cap, 8, sizeof(md_origin), &cap, &bytes);
        if (!grew) {             /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return;              /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        md_origin *grown = PyMem_Realloc(ctx->origins, bytes);
        if (grown == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        ctx->origins = grown;
        ctx->origin_cap = (Py_ssize_t)cap;
    }
    ctx->origins[ctx->origin_count++] = (md_origin){at, id};
}

/* Move the origins recorded past offset at by shift, for text put at at. They are in output order, so the walk stops
   at the first one before it. */
static void md_shift_origins(md_ctx *ctx, Py_ssize_t at, Py_ssize_t shift) {
    if (ctx->open_link.end > at) {
        ctx->open_link.end += shift; /* the text the link has read stays read */
    }
    for (Py_ssize_t index = ctx->origin_count - 1; index >= ctx->origin_base && ctx->origins[index].at > at; index--) {
        TH_WORK_STEP();
        ctx->origins[index].at += shift;
    }
}

/* A code span or link destination a converter's result left open ends with its paragraph. */
static void md_close_open_syntax(md_ctx *ctx) {
    ctx->code_open = 0;
    ctx->code_raw = 0;
    ctx->open_link.end = -1;
    ctx->escape_mask &= (uint8_t)~MD_CH_PAREN;
    ctx->run_stop &= (uint8_t)~MD_CH_PAREN;
}

/* Whether the output ends with a `]` no backslash escapes that a converter's result put there: the writer's own `]`
   closes link text it wrote whole, so only a result's can still take a destination. */
static int md_after_bracket(const md_ctx *ctx) {
    Py_ssize_t at = ctx->out.len;
    if (at == 0) {
        return ctx->lead_in && ctx->lead_bracket;
    }
    if (at != ctx->result_end || ctx->out.data[at - 1] != ']') {
        return 0;
    }
    Py_ssize_t slashes = 0;
    while (at - 2 - slashes >= 0 && ctx->out.data[at - 2 - slashes] == '\\') {
        slashes++;
    }
    return slashes % 2 == 0;
}

/* Write one code point of running text. escape says the caller found it escapes
   wherever it sits: an escaped character under the options, or a `<` or `&` that
   what follows turns into markup. A transliterated "<-" passes that on to its `<`.
   At a line start `=` and `-` also escape: after a paragraph line they would
   underline it into a setext heading. */
static TH_NOINLINE int md_link_paren_ends(md_ctx *ctx);

/* Whether the writer escapes a character of the given MD_ASCII classes in a transliteration: a `)` there never for a
   link a result left open, as each follows the `(` its transliteration opens, which no reader lets it end the link
   past. */
static inline int md_text_escapes(md_ctx *ctx, uint8_t kind) {
    return (kind & ctx->escape_mask & ~MD_CH_PAREN) != 0;
}

static inline void md_put_char(md_ctx *ctx, Py_UCS4 ch, int escape);

/* Write the ASCII md_translit gives ch, one character at a time, returning 0 when it gives none. Kept out of
   md_put_char, which the escapes of its characters would otherwise weigh down on every call. */
static TH_NOINLINE int md_put_translit(md_ctx *ctx, Py_UCS4 ch, int escape) {
    const char *ascii = md_translit(ch);
    if (ascii == NULL) {
        return 0;
    }
    for (const char *cursor = ascii; *cursor != '\0'; cursor++) {
        unsigned char folded = (unsigned char)*cursor;
        md_put_char(ctx, folded, md_text_escapes(ctx, MD_ASCII[folded]) || (folded == '<' && escape));
    }
    return 1;
}

static void md_put_plain(md_ctx *ctx, Py_UCS4 ch, int escape) {
    if (TH_UNLIKELY(ctx->title_open)) {
        /* a converter's text may never reach the output, so only text written outside one uses the flag up */
        ctx->title_open = ctx->converting;
        /* after a definition's destination a result ended, a quote or `(` would open its title */
        escape |= ch == '"' || ch == '\'' || ch == '(';
    }
    int line_start_marker = !ctx->line_has_content &&
                            (ch == '#' || ch == '>' || ch == '-' || ch == '+' || ch == '=' || ch == '|' || ch == ':') &&
                            ctx->escape_prose;
    if (escape || line_start_marker) {
        if (ch == '`' && ctx->code_open) {
            md_puts8(&ctx->out, "&#96;"); /* a backslash does not escape inside a code span, so `\`` would close it */
            ctx->line_has_content = 1;
            return;
        }
        sbuf_putc(&ctx->out, '\\');
    } else if ((ctx->in_cell && ch == '|') ||
               ((ch == '(' || ch == ':') && ctx->escape_prose && md_after_bracket(ctx))) {
        /* after a `]` a converter left, `(` would open an inline link's destination and `:` a link reference
           definition */
        sbuf_putc(&ctx->out, '\\');
    }
    sbuf_putc(&ctx->out, ch);
    ctx->line_has_content = 1;
}

static inline void md_put_char(md_ctx *ctx, Py_UCS4 ch, int escape) {
    if (ctx->opt->transliterate && md_put_translit(ctx, ch, escape)) {
        return;
    }
    md_put_plain(ctx, ch, escape);
}

/* Write ch behind a backslash, both in one reservation. */
static inline void md_put_escaped(sbuf *out, Py_UCS4 ch) {
    sbuf_reserve(out, 2);
    if (out->failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;        /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    out->data[out->len] = '\\';
    out->data[out->len + 1] = ch;
    out->len += 2;
}

/* Write one content code point, escaping a pipe that would otherwise end the table
   cell it sits in. GFM puts that escape on the cell's *content* ("include a pipe in a
   cell's content by escaping it, including inside other inline spans"), so every writer
   of content goes through here or md_put_run and escapes it exactly once, where it is
   written. Escaping the rendered cell instead cannot tell a literal pipe from one this
   writer already escaped: `\|` becomes `\\|`, a backslash followed by a live break. */
static void md_put_literal(md_ctx *ctx, Py_UCS4 ch) {
    if (ctx->in_cell && ch == '|') {
        sbuf_putc(&ctx->out, '\\');
    }
    sbuf_putc(&ctx->out, ch);
}

/* The same rule over a run, which is how prose and embedded markup are written. */
static void md_put_run(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t len) {
    if (!ctx->in_cell) {
        sbuf_put_run(&ctx->out, text, len);
        return;
    }
    Py_ssize_t start = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (text[index] == '|') {
            sbuf_put_run(&ctx->out, &text[start], index - start);
            sbuf_puts(&ctx->out, "\\|");
            start = index + 1;
        }
    }
    sbuf_put_run(&ctx->out, &text[start], len - start);
}

/* At a line start, "12. " or "3) " would be read as an ordered-list item, so a
   leading run of digits before a dot or paren is escaped. Returns how many code
   points were consumed (0 when the run is not list-like). */
static Py_ssize_t md_escape_line_number(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t index, Py_ssize_t len) {
    /* the caller only enters here on a digit, so the run is at least one long */
    Py_ssize_t scan = index;
    while (scan < len && text[scan] >= '0' && text[scan] <= '9') {
        scan++;
    }
    if (scan >= len || (text[scan] != '.' && text[scan] != ')')) {
        return 0;
    }
    sbuf_put_run(&ctx->out, &text[index], scan - index);
    sbuf_putc(&ctx->out, '\\');
    sbuf_putc(&ctx->out, text[scan]);
    ctx->line_has_content = 1;
    return scan + 1 - index;
}

/* md_escape_by_context for running text, which also notes an `&` whose name runs to
   the node's end, so the next node can tell whether it finishes a reference. */
static int md_escape_in_text(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t index, Py_ssize_t len) {
    if (md_escape_by_context(text, index, len)) {
        return 1;
    }
    if (text[index] == '&') {
        Py_ssize_t scan = index + 1;
        while (scan < len && (is_ascii_alpha(text[scan]) || is_ascii_digit(text[scan]) || text[scan] == '#')) {
            scan++;
        }
        ctx->amp_open = scan == len;
    }
    return 0;
}

/* md_starts_reference sees one text node at a time, so a node that continues the
   output right after an unescaped `&` and the start of a name or number (`&` then
   `amp;`) can finish a reference across the two. The shape is checked over both,
   capped where no reference CommonMark decodes reaches (2.5: a WHATWG entity name is
   at most 31 letters, a number at most 7 digits), and the `&` escaped in place. The
   node's first character follows with no space, so no wrap check has measured the line
   past the `&`. */
static void md_escape_split_reference(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t len) {
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t amp = ctx->out.len;
    while (amp > 0 && ctx->out.len - amp < 34 &&
           (is_ascii_alpha(data[amp - 1]) || is_ascii_digit(data[amp - 1]) || data[amp - 1] == '#')) {
        amp--;
    }
    Py_ssize_t slashes = 0;
    while (amp - 1 - slashes > 0 && data[amp - 2 - slashes] == '\\') {
        slashes++;
    }
    if (amp == 0 || data[amp - 1] != '&' || slashes % 2 == 1) {
        return;
    }
    Py_UCS4 shape[40];
    Py_ssize_t tail = ctx->out.len - amp + 1; /* the `&` and the name or number after it */
    memcpy(shape, &data[amp - 1], (size_t)tail * sizeof(Py_UCS4));
    Py_ssize_t count = tail;
    for (Py_ssize_t index = 0; index < len && count < 40; index++) {
        shape[count++] = text[index];
        if (text[index] == ';') {
            break;
        }
    }
    if (!md_starts_reference(shape, 0, count)) {
        return;
    }
    sbuf_reserve(&ctx->out, 1);
    if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;            /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    memmove(&ctx->out.data[amp], &ctx->out.data[amp - 1], (size_t)tail * sizeof(Py_UCS4));
    ctx->out.data[amp - 1] = '\\';
    ctx->out.len++;
    md_forget_label_walks(ctx);
    md_shift_origins(ctx, amp - 1, 1);
    ctx->tag_line = -1; /* the text md_line_tag read moved */
}

/* Emit inline text with normal-flow whitespace collapsing and markdown escaping.
   Prose is mostly plain runs, so after the first character of a word is placed
   (which resolves the deferred space, markers and escapes) the rest of the run --
   no whitespace, nothing to escape -- is bulk-copied in one memcpy. */
static int md_br_trailing(md_ctx *ctx, th_node *node);

static inline int md_non_ascii_space(Py_UCS4 ch) {
    return Py_UNICODE_ISSPACE(ch); /* GCOVR_EXCL_BR_LINE: ch >= 128 makes the macro's ASCII arm unreachable */
}

/* Whether every character written since the line's first digit is a digit, the run a line-numbered marker starts in.
   The scan resumes where the last one stopped, so a run of digits costs its length once and not once per text node
   written after it. */
static int md_line_digits_only(md_ctx *ctx) {
    Py_ssize_t index = ctx->line_number_checked;
    while (index < ctx->out.len && is_ascii_digit(ctx->out.data[index])) {
        TH_WORK_STEP();
        index++;
    }
    ctx->line_number_checked = index;
    return index == ctx->out.len;
}

static void md_emit_text(md_ctx *ctx, th_node *node, const Py_UCS4 *text, Py_ssize_t len) {
    if (text == NULL && len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
        ctx->out.failed = 1;       /* GCOVR_EXCL_LINE: allocation failure */
        return;                    /* GCOVR_EXCL_LINE: allocation failure */
    }
    if (ctx->line_number_start > 0 && !ctx->space_pending && ctx->pending == NULL) {
        if (md_line_digits_only(ctx)) {
            Py_ssize_t scan = 0;
            while (scan < len && text[scan] >= '0' && text[scan] <= '9') {
                scan++;
            }
            if (scan < len && (text[scan] == '.' || text[scan] == ')')) {
                md_emit_text(ctx, node, text, scan);
                sbuf_putc(&ctx->out, '\\');
                md_emit_text(ctx, node, &text[scan], len - scan);
                return;
            }
        } else {
            ctx->line_number_start = 0;
        }
    }
    /* Source text funds at most the same number of attribute characters repeated by clones. */
    ctx->clone_budget += len;
    /* Source text funds at most the same number of reopened tag characters. */
    ctx->tags_left += len;
    /* a reference continues only when nothing comes between the last node's `&` and name
       and this node's first character; what is already written md_escape_split_reference
       reads back, and an opening run still pending would come between */
    if (ctx->amp_open) {
        ctx->amp_open = 0;
        if (ctx->pending == NULL || ctx->pending->emitted) {
            md_escape_split_reference(ctx, text, len);
        }
    }
    int translit = ctx->opt->transliterate;
    Py_ssize_t index = 0;
    Py_ssize_t trailing_space_start = -1;
    int at_line_end = -1;
    while (index < len) {
        Py_UCS4 ch = text[index];
        uint8_t kind = ch < 0x80 ? MD_ASCII[ch] : 0;
        if ((kind & MD_CH_SPACE) || (translit && ch == 0xA0)) {
            ctx->space_pending = 1;
            index++;
            continue;
        }
        if (ctx->space_pending && !ctx->drop_space && ctx->opt->wrap_width > 0 && ctx->no_wrap == 0) {
            Py_ssize_t word_end = index;
            while (word_end < len && !is_space(text[word_end]) && text[word_end] != ctx->folded_space) {
                word_end++;
            }
            ctx->pending_word = (int)(word_end - index);
        }
        md_before_visible(ctx);
        if (!ctx->line_has_content && ch >= '0' && ch <= '9' && ctx->escape_prose) {
            Py_ssize_t consumed = md_escape_line_number(ctx, text, index, len);
            if (consumed > 0) {
                index += consumed;
                continue;
            }
            ctx->line_number_start = ctx->out.len + 1;
            ctx->line_number_checked = ctx->out.len;
        }
        int by_context = ((kind & MD_CH_CONTEXT) || (translit && ch == 0x2190)) && ctx->escape_prose &&
                         md_escape_in_text(ctx, text, index, len);
        /* markdown-it decodes &#133; as U+FFFD. */
        if (ch >= 0x80 && ch != 0x85 && !translit && ctx->escape_prose && ctx->marker_count == 0 &&
            md_non_ascii_space(ch)) {
            if (trailing_space_start < 0) {
                trailing_space_start = len;
                while (trailing_space_start > index && Py_UNICODE_ISSPACE(text[trailing_space_start - 1])) {
                    trailing_space_start--;
                }
            }
            if (index >= trailing_space_start && at_line_end < 0) {
                at_line_end = node == NULL || md_br_trailing(ctx, node);
            }
            if (ctx->in_heading || !ctx->line_has_content || (index >= trailing_space_start && at_line_end)) {
                sbuf_puts(&ctx->out, "&#");
                md_put_decimal(&ctx->out, (Py_ssize_t)ch);
                sbuf_putc(&ctx->out, ';');
                ctx->line_has_content = 1;
            } else {
                md_put_char(ctx, ch, 0);
            }
        } else {
            uint8_t hit = kind & ctx->escape_mask;
            int escape = by_context;
            if (TH_UNLIKELY(hit != 0)) {
                escape = hit != MD_CH_PAREN || md_link_paren_ends(ctx); /* no context escapes a `)` */
            }
            if (translit) {
                md_put_char(ctx, ch, escape);
            } else {
                md_put_plain(ctx, ch, escape);
            }
        }
        index++;
        /* past the word's first character nothing is at a line start, so an escaped
           character only needs its backslash and the plain runs between them copy whole */
        while (1) {
            Py_ssize_t start = index;
            while (index < len && (text[index] < 0x80 ? !(MD_ASCII[text[index]] & ctx->run_stop)
                                                      : !translit && (!ctx->escape_prose || ctx->marker_count > 0 ||
                                                                      !md_non_ascii_space(text[index])))) {
                index++;
            }
            if (index > start) {
                md_put_run(ctx, &text[start], index - start);
            }
            uint8_t bits = index == len || text[index] >= 0x80 ? 0 : MD_ASCII[text[index]];
            uint8_t hit = bits & ctx->escape_mask;
            if (hit == 0) {
                break;
            }
            if (TH_UNLIKELY(bits & MD_CH_SLOW) && text[index] == '`' && ctx->code_open) {
                md_puts8(&ctx->out, "&#96;");
            } else if (TH_UNLIKELY(bits & MD_CH_SLOW) && hit == MD_CH_PAREN && !md_link_paren_ends(ctx)) {
                sbuf_putc(&ctx->out, ')'); /* a `)` only escapes where it would end a link a result left open */
            } else {
                md_put_escaped(&ctx->out, text[index]);
            }
            index++;
        }
    }
}

/* Case-insensitive ASCII compare of a code-point slice to a lowercase C key. */
static int md_ucs4_ieq(const Py_UCS4 *text, Py_ssize_t len, const char *key) {
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 character = text[index];
        if (character >= 'A' && character <= 'Z') {
            character += 'a' - 'A';
        }
        if (key[index] == '\0' || character != (Py_UCS4)(unsigned char)key[index]) {
            return 0;
        }
    }
    return key[len] == '\0';
}

/* Find the declaration `prop: value` in an inline style string (a `style`
   attribute value), matching the property case-insensitively and trimming the
   value. Returns 1 with the value slice set when present. */
static int md_css_prop(const Py_UCS4 *style, Py_ssize_t style_len, const char *prop, const Py_UCS4 **out_value,
                       Py_ssize_t *out_len) {
    Py_ssize_t prop_len = (Py_ssize_t)strlen(prop);
    Py_ssize_t cursor = 0;
    while (cursor < style_len) {
        Py_ssize_t name_start = cursor;
        while (cursor < style_len && style[cursor] != ':' && style[cursor] != ';') {
            cursor++;
        }
        Py_ssize_t name_end = cursor;
        if (cursor >= style_len || style[cursor] == ';') {
            cursor++; /* a declaration without a colon: skip past its terminator */
            continue;
        }
        cursor++; /* past ':' */
        Py_ssize_t value_start = cursor;
        while (cursor < style_len && style[cursor] != ';') {
            cursor++;
        }
        Py_ssize_t value_end = cursor;
        cursor++; /* past ';' */
        while (name_start < name_end && is_space(style[name_start])) {
            name_start++;
        }
        while (name_end > name_start && is_space(style[name_end - 1])) {
            name_end--;
        }
        while (value_start < value_end && is_space(style[value_start])) {
            value_start++;
        }
        while (value_end > value_start && is_space(style[value_end - 1])) {
            value_end--;
        }
        if (name_end - name_start == prop_len && md_ucs4_ieq(&style[name_start], prop_len, prop)) {
            *out_value = &style[value_start];
            *out_len = value_end - value_start;
            return 1;
        }
    }
    return 0;
}

static int md_css_whitespace(md_ctx *ctx, th_node *node, int inherited) {
    Py_ssize_t length;
    const Py_UCS4 *style = md_attr(ctx->tree, node, "style", &length);
    if (length == 0) {
        return inherited;
    }
    int mode = th_css_inline_whitespace(style, length, inherited);
    if (mode == -2) {        /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return inherited;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return mode;
}

/* Whether the value is one of the four bold weights a Google Docs export emits. */
static int md_css_bold(const Py_UCS4 *value, Py_ssize_t len) {
    static const char *const weights[] = {"bold", "700", "800", "900"};
    for (size_t index = 0; index < sizeof(weights) / sizeof(weights[0]); index++) {
        if (md_ucs4_ieq(value, len, weights[index])) {
            return 1;
        }
    }
    return 0;
}

/* Whether the value names one of the fixed-width fonts Google Docs uses for code. */
static int md_css_fixed(const Py_UCS4 *value, Py_ssize_t len) {
    static const char *const fonts[] = {"courier new", "consolas"};
    for (size_t index = 0; index < sizeof(fonts) / sizeof(fonts[0]); index++) {
        if (md_ucs4_ieq(value, len, fonts[index])) {
            return 1;
        }
    }
    return 0;
}

/* Whether a list-style-type value renders as an unordered bullet rather than a
   number, mirroring inscriptis/html2text's set of bullet keywords. */
static int md_css_unordered(const Py_UCS4 *value, Py_ssize_t len) {
    static const char *const bullets[] = {"disc", "circle", "square", "none"};
    for (size_t index = 0; index < sizeof(bullets) / sizeof(bullets[0]); index++) {
        if (md_ucs4_ieq(value, len, bullets[index])) {
            return 1;
        }
    }
    return 0;
}

/* The leading integer pixel count of a length value ("72px" -> 72). */
static int md_css_px(const Py_UCS4 *value, Py_ssize_t len) {
    int pixels = 0;
    for (Py_ssize_t index = 0; index < len && value[index] >= '0' && value[index] <= '9'; index++) {
        int digit = (int)(value[index] - '0');
        if (pixels > (INT_MAX - digit) / 10) {
            return INT_MAX;
        }
        pixels = pixels * 10 + digit;
    }
    return pixels;
}

/* Double a full render stack, moving it off the caller's inline storage on the first
   growth. Returns 0, or -1 after setting ctx->failed. */
static int md_grow_stack(md_ctx *ctx, void **items, Py_ssize_t *cap, const void *inline_items, size_t item_size) {
    size_t grown_cap;
    size_t bytes;
    int fits = th_grow_cap((size_t)*cap + 1, (size_t)*cap, 1, item_size, &grown_cap, &bytes);
    if (!fits) {         /* GCOVR_EXCL_BR_LINE: size overflow needs a depth no allocation could hold */
        ctx->failed = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        return -1;       /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
    }
    void *grown = *items == inline_items ? PyMem_Malloc(bytes) : PyMem_Realloc(*items, bytes);
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (*items == inline_items) {
        memcpy(grown, inline_items, (size_t)*cap * item_size);
    }
    *items = grown;
    *cap = (Py_ssize_t)grown_cap;
    return 0;
}

/* Reserve the next frame, with no prefix to restore and no marker. NULL after setting
   ctx->failed when the stack cannot grow; the caller then skips the subtree. */
static inline md_frame *md_push(md_ctx *ctx, th_node *node, enum md_walk walk, enum md_leave leave) {
    if (ctx->frame_count == ctx->frame_cap) {
        int grown = md_grow_stack(ctx, (void **)&ctx->frames, &ctx->frame_cap, ctx->inline_frames, sizeof(md_frame));
        if (grown < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return NULL; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    md_frame *frame = &ctx->frames[ctx->frame_count++];
    frame->node = node;
    frame->child = NULL;
    frame->prefix_base = -1;
    frame->marker = -1;
    frame->walk = (uint8_t)walk;
    frame->leave = (uint8_t)leave;
    frame->in_run = 0;
    return frame;
}

/* Open a deferred marker, returning its index, or -1 after setting ctx->failed. */
static Py_ssize_t md_push_marker(md_ctx *ctx, const char *text) {
    if (ctx->marker_count == ctx->marker_cap) {
        int grown =
            md_grow_stack(ctx, (void **)&ctx->markers, &ctx->marker_cap, ctx->inline_markers, sizeof(md_marker));
        if (grown < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    ctx->markers[ctx->marker_count] = (md_marker){.open = text, .close = text};
    ctx->pending = &ctx->markers[ctx->marker_count];
    return ctx->marker_count++;
}

static int md_is_emphasis(uint16_t atom) {
    switch (atom) {
    case TH_TAG_STRONG:
    case TH_TAG_B:
    case TH_TAG_EM:
    case TH_TAG_I:
    case TH_TAG_DEL:
    case TH_TAG_S:
    case TH_TAG_STRIKE:
        return 1;
    default:
        return 0;
    }
}

/* Whether a delimiter run between before and after is left- or right-flanking
   (CommonMark 6.2), classifying whitespace and punctuation as md_edge does. */
static int md_left_flanking(Py_UCS4 before, Py_UCS4 after) {
    uint8_t next = md_edge(after);
    return next != MD_EDGE_SPACE && (next != MD_EDGE_PUNCT || md_edge(before) != 0);
}

static int md_right_flanking(Py_UCS4 before, Py_UCS4 after) {
    uint8_t prev = md_edge(before);
    return prev != MD_EDGE_SPACE && (prev != MD_EDGE_PUNCT || md_edge(after) != 0);
}

/* Whether a run of `*` or `~` (star) or of `_` can open, or close, emphasis
   (CommonMark 6.2 rules 1-8; GFM strikethrough flanks as `*` does). */
static int md_run_opens(Py_UCS4 before, Py_UCS4 after, int star) {
    return md_left_flanking(before, after) &&
           (star || !md_right_flanking(before, after) || md_edge(before) == MD_EDGE_PUNCT);
}

static int md_run_closes(Py_UCS4 before, Py_UCS4 after, int star) {
    return md_right_flanking(before, after) &&
           (star || !md_left_flanking(before, after) || md_edge(after) == MD_EDGE_PUNCT);
}

/* The first character of a non-empty text node, or fallback when realizing its span
   fails; md_run then stops on the tree's failure and the render raises MemoryError. */
static Py_UCS4 md_text_first(md_ctx *ctx, th_node *node, Py_UCS4 fallback) {
    const Py_UCS4 *text = need_text(ctx->tree, node);
    return text == NULL ? fallback : text[0]; /* GCOVR_EXCL_BR_LINE: lazy text OOM */
}

static int md_is_link(md_ctx *ctx, th_node *node);

/* How far md_char_after reads past a closing run, in nodes. The character that follows is
   nearly always in the next node or two: only elements that hold no text stretch the walk,
   and an inline SVG icon is the long case a real page has. */
#define MD_AFTER_REACH 256

/* An empty opening mark or a non-ASCII mark reads as ordinary: the content or the closing mark
   comes first, and an ordinary character is the safe answer when unsure (md_char_after). */
static Py_UCS4 md_quote_edge(const char *mark) {
    unsigned char first = (unsigned char)mark[0];
    return first != '\0' && first < 0x80 ? first : 'a';
}

/* Whether a converter is registered for the element's tag; an allocation failure answers yes, the uncertain side. */
static int md_has_converter(md_ctx *ctx, th_node *node) {
    PyObject *tag = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, node->text, node->text_len);
    if (tag == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int found = PyDict_Contains(ctx->opt->converters, tag);
    Py_DECREF(tag);
    if (found < 0) {     /* GCOVR_EXCL_BR_LINE: a str key never raises on lookup */
        ctx->failed = 1; /* GCOVR_EXCL_LINE: unreachable hash-error path */
        return 1;        /* GCOVR_EXCL_LINE: unreachable hash-error path */
    }
    return found;
}

/* The character the output holds right after an inline element, read off the tree for
   the flanking test of its closing run: the next text's first character, a line end at
   a block or cell boundary or a break, the punctuation an enclosing run, link or quote
   closes with, or the punctuation that a following link, quote, run or code span opens
   with. An image, preserved white space, or anything a converter writes, reads as
   ordinary: an ordinary character is where a run after punctuation cannot close, so an
   uncertain answer only ever trades a delimiter for the raw-HTML tag. A converter writes
   only for the elements registered with it, so the scan gives up where it meets one: an
   element it would step into, or an enclosing one whose converter adds to what its
   children wrote. Inside a converted element a block's line can end the converted text,
   which the converter then extends, so there a block boundary reads as ordinary too.
   Every element that writes without holding a text node has to end the scan, or a line
   of them is scanned to its end from the run around each; for one this function does not
   know, the scan gives the uncertain answer past MD_AFTER_REACH nodes. The climb ends at the block around the
   element, or past the top of a tree that has none above it (a fragment, a shadow root, a
   detached inline element, an XML document, whose elements carry no HTML atom), where the
   output ends like a line. */
static Py_UCS4 md_char_after(md_ctx *ctx, th_node *node) {
    const md_opts *opt = ctx->opt;
    int converters = opt->converters != NULL;
    th_node *cursor = node;
    th_node *next = node->next_sibling;
    int depth = 0;       /* how far the scan has descended into the elements after node */
    int punct_depth = 0; /* the outermost entered element that writes punctuation before its text, 0 for none */
    int code_depth = 0;  /* the outermost entered code span, which writes only the text it holds, 0 for none */
    for (int reach = 0; reach < MD_AFTER_REACH; reach++) {
        TH_WORK_STEP();
        while (next == NULL) {
            cursor = cursor->parent;
            if (cursor == NULL) {
                return '\n'; /* past a parentless root nothing follows */
            }
            if (depth > 0) {
                /* an entered element ran out without text, so it wrote nothing */
                punct_depth = punct_depth == depth ? 0 : punct_depth;
                code_depth = code_depth == depth ? 0 : code_depth;
                depth--;
                next = cursor->next_sibling;
                continue;
            }
            if (converters && md_has_converter(ctx, cursor)) {
                return 'a';
            }
            uint16_t atom = cursor->ns == TH_NS_HTML ? cursor->atom : TH_TAG_UNKNOWN;
            if (is_md_block(atom) || atom == TH_TAG_TD || atom == TH_TAG_TH) {
                return ctx->converting ? 'a' : '\n';
            }
            if (md_is_emphasis(atom)) {
                return '*';
            }
            /* inside link text only that link closes with a bracket: an `a` in it is a placeholder */
            if (ctx->link != NULL ? cursor == ctx->link : md_is_link(ctx, cursor)) {
                return ']';
            }
            if (atom == TH_TAG_Q && opt->quote_close[0] != '\0' && !md_tag_filtered(opt, atom)) {
                return md_quote_edge(opt->quote_close);
            }
            next = cursor->next_sibling;
        }
        cursor = next;
        next = cursor->next_sibling;
        if (cursor->type == TH_NODE_TEXT) {
            if (cursor->text_len > 0) {
                return punct_depth > 0 ? '*' : md_text_first(ctx, cursor, '*');
            }
            continue;
        }
        if (cursor->type != TH_NODE_ELEMENT) {
            continue;
        }
        if (converters && md_has_converter(ctx, cursor)) {
            return punct_depth > 0 ? '*' : 'a'; /* a converter runs before an element is skipped */
        }
        if (is_md_skipped(cursor)) {
            continue;
        }
        uint16_t atom = cursor->ns == TH_NS_HTML ? cursor->atom : TH_TAG_UNKNOWN;
        if (is_md_block(atom) || atom == TH_TAG_BR) {
            return '\n';
        }
        if (code_depth == 0 && cursor->attr_count > 0 && md_css_whitespace(ctx, cursor, TH_WS_NORMAL) != TH_WS_NORMAL) {
            /* preserved white space is written whole, empty or not (md_render_whitespace) */
            return punct_depth > 0 ? '*' : 'a';
        }
        if (atom == TH_TAG_IMG) {
            return punct_depth > 0 ? '*' : 'a';
        }
        if (atom == TH_TAG_Q && code_depth == 0 && !md_tag_filtered(opt, atom)) {
            /* a quote opens the runs waiting around it, then writes its marks, empty or not */
            if (punct_depth > 0) {
                return '*';
            }
            if (opt->quote_open[0] != '\0' || opt->quote_close[0] != '\0') {
                return md_quote_edge(opt->quote_open);
            }
        }
        if (ctx->link == NULL && md_is_link(ctx, cursor)) {
            return '['; /* link text opens with its bracket, empty or not; inside link text an `a` is a placeholder */
        }
        if ((atom == TH_TAG_DEL || atom == TH_TAG_S || atom == TH_TAG_STRIKE) && !opt->keep_strikethrough) {
            continue; /* struck-through content is not written */
        }
        if (cursor->first_child != NULL) {
            depth++;
            int code = atom == TH_TAG_CODE || atom == TH_TAG_KBD || atom == TH_TAG_SAMP;
            if (punct_depth == 0 && (md_is_emphasis(atom) || code)) {
                punct_depth = depth;
            }
            if (code_depth == 0 && code) {
                code_depth = depth;
            }
            next = cursor->first_child;
        }
    }
    return 'a'; /* out of reach */
}

/* Replace the len characters written at offset at with the ASCII text, moving the content after them and every
   recorded output offset past them along. Returns 0 when the output fails to grow. */
static int md_splice_ascii(md_ctx *ctx, Py_ssize_t at, Py_ssize_t len, const char *text) {
    Py_ssize_t shift = (Py_ssize_t)strlen(text) - len;
    sbuf_reserve(&ctx->out, shift);
    if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return 0;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_UCS4 *data = &ctx->out.data[at];
    memmove(data + len + shift, data + len, (size_t)(ctx->out.len - at - len) * sizeof(Py_UCS4));
    for (Py_ssize_t index = 0; text[index] != '\0'; index++) {
        data[index] = (Py_UCS4)(unsigned char)text[index];
    }
    ctx->out.len += shift;
    md_forget_label_walks(ctx);
    ctx->tag_line = -1;  /* the text md_line_tag read changed */
    ctx->html_tail = -1; /* and so may the whitespace md_html_block_open found ending the line */
    md_shift_origins(ctx, at + len - 1, shift);
    /* a break recorded past the run moves with it; one before it no longer ends the output */
    if (ctx->break_end >= 0 && ctx->break_start > at) {
        ctx->break_start += shift;
        ctx->break_end += shift;
    }
    /* and so does a code span past it that waits for its line to end */
    if (ctx->label.start >= at + len) {
        ctx->label.start += shift;
        ctx->label.text += shift;
        ctx->label.text_end += shift;
        ctx->label.colon += shift;
        ctx->label.end += shift;
    }
    /* spans are in output order, so the ones past the run are the newest; stopping at the first one
       before it keeps this to the content the memmove above already moved */
    for (Py_ssize_t index = ctx->code_span_count - 1; index >= ctx->code_span_base && ctx->code_spans[index].start > at;
         index--) {
        TH_WORK_STEP();
        ctx->code_spans[index].start += shift;
        ctx->code_spans[index].end += shift;
    }
    /* the wrap column rescans the line from the last newline */
    ctx->line_start = 0;
    ctx->line_checked = 0;
    /* the shift can put markup inside the digit run, so the run is checked again from its start */
    ctx->line_number_checked = ctx->line_number_start - 1;
    return 1;
}

/* Rewrite a written open run as the element's raw-HTML tag. A tag alone on its line opens an HTML block (CommonMark
   4.6 start condition 7) that copies the lines after it out raw, their escapes dead; a converter's result that puts
   a line ending first in the run, after whitespace at most, leaves the tag there, so an empty comment joins it, which
   no reader shows. */
static void md_rewrite_open(md_ctx *ctx, md_marker *marker) {
    const char *open = MD_HTML_TAGS[marker->html - 1][0];
    if (!md_splice_ascii(ctx, marker->open_at, marker->open_len, open)) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return;                                                           /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    marker->open = open;
    marker->open_len = (Py_ssize_t)strlen(open);
    marker->close = MD_HTML_TAGS[marker->html - 1][1];
    Py_ssize_t end = marker->open_at + marker->open_len;
    Py_ssize_t after = end;
    while (after < ctx->out.len && ctx->out.data[after] != '\n' && md_html_space(ctx->out.data[after])) {
        TH_WORK_STEP();
        after++;
    }
    if (after < ctx->out.len && ctx->out.data[after] == '\n' && md_line_block_start(ctx->out.data, end) >= 6) {
        static const char comment[] = "<!---->";
        if (md_splice_ascii(ctx, end, 0, comment)) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            marker->open_len += (Py_ssize_t)sizeof(comment) - 1;
        }
    }
}

/* Whether data[at] is the delimiter character with no backslash escaping it. */
static int md_live_delimiter(const Py_UCS4 *data, Py_ssize_t at, Py_UCS4 delimiter) {
    return data[at] == delimiter && !md_escaped(data, at);
}

/* Once a run's content is written the characters around both of its delimiters are
   known, so a run that cannot open or close where it sits (CommonMark 6.2), or whose
   opener could close an enclosing open run of the same character instead, falls back to
   its raw-HTML tag. Flanking is judged for the whole delimiter run, which takes in the
   same character written right next to this one by a neighboring element. md_marker_html
   decided before any content existed and sees only an element holding one text node, so
   this settles the rest. node is the element, whose closing run md_char_after looks
   past, or NULL when a line end follows the close. */
static void md_settle_run(md_ctx *ctx, Py_ssize_t index, th_node *node) {
    md_marker *marker = &ctx->markers[index];
    if (!marker->emitted || marker->node == NULL || marker->open[0] == '<' || md_folded(marker)) {
        return;
    }
    const Py_UCS4 *data = ctx->out.data;
    /* the run is read back as written: a configured wrapper may be non-ASCII, and out
       holds it decoded, one element per code point */
    Py_UCS4 delimiter = data[marker->open_at];
    Py_ssize_t open_len = marker->open_len;
    /* md_put_close moves a close that would follow a hard break in front of it */
    int moved = ctx->out.len == ctx->break_end;
    Py_ssize_t close_at = moved ? ctx->break_start : ctx->out.len;
    /* the usual shape settles at a glance: a star run after a space or a line start,
       around content that starts and ends with an ordinary character, opens (it cannot
       close) and its close closes, and with equal runs on both sides the rule of 3 never
       applies; a run that nothing was written after has no first character to read */
    if (delimiter == '*' && marker->open_at + open_len < close_at && md_edge(data[marker->open_at + open_len]) == 0 &&
        md_edge(data[close_at - 1]) == 0 &&
        (marker->open_at == 0 || md_edge(data[marker->open_at - 1]) == MD_EDGE_SPACE)) {
        return;
    }
    Py_ssize_t run_start = marker->open_at;
    while (run_start > 0 && md_live_delimiter(data, run_start - 1, delimiter)) {
        run_start--;
    }
    Py_ssize_t run_end = marker->open_at + open_len;
    while (run_end < close_at && data[run_end] == delimiter) {
        run_end++;
    }
    Py_UCS4 before = run_start > 0 ? data[run_start - 1] : '\n';
    Py_UCS4 after = run_end < close_at ? data[run_end] : '\n';
    int star = delimiter != '_';
    int settled = md_run_opens(before, after, star);
    for (Py_ssize_t outer = ctx->marker_base; settled && outer < index; outer++) {
        /* an enclosing run written into this same delimiter run opens with it instead */
        settled = !(md_first_cp(ctx->markers[outer].open) == md_first_cp(marker->open) &&
                    ctx->markers[outer].open_at < run_start && md_run_closes(before, after, star));
    }
    if (settled) {
        Py_ssize_t last = close_at - 1;
        while (last > run_end && md_live_delimiter(data, last, delimiter)) {
            last--;
        }
        Py_UCS4 follow = '\n';
        if (moved) {
            follow = ctx->opt->line_break == TH_MD_BREAK_BACKSLASH ? '\\' : ' ';
        } else if (ctx->space_pending) {
            follow = ' ';
        } else if (node != NULL && (!star || md_edge(data[last]) != 0)) {
            /* after an ordinary character a star run closes whatever follows */
            follow = md_char_after(ctx, node);
        }
        settled = md_run_closes(data[last], follow, star);
        /* when either run can both open and close, the two pair only if their lengths do
           not sum to a multiple of 3, unless both lengths are (CommonMark 6.2 rule 9); with
           the sum a multiple of 3, the opener's length decides both */
        Py_ssize_t open_run = run_end - run_start;
        Py_ssize_t close_run = close_at - 1 - last + open_len; /* a delimiter closes with the run it opens with */
        if (settled && (md_run_closes(before, after, star) || md_run_opens(data[last], follow, star)) &&
            (open_run + close_run) % 3 == 0 && open_run % 3 != 0) {
            settled = 0;
        }
    }
    Py_ssize_t suffix_start = close_at;
    while (suffix_start > marker->open_at + open_len && md_live_delimiter(data, suffix_start - 1, delimiter)) {
        suffix_start--;
    }
    /* A nested close of the same width would merge with this close into one run. */
    if (close_at - suffix_start == open_len) {
        settled = 0;
    }
    /* GFM can bind adjacent strike and emphasis runs across a punctuation edge. */
    if (settled && delimiter == '~' && marker->open_at > 0) {
        Py_UCS4 previous = data[marker->open_at - 1];
        if (previous == '*' || previous == '_') {
            Py_ssize_t boundary = marker->open_at;
            while (boundary > 0 && md_live_delimiter(data, boundary - 1, previous)) {
                boundary--;
            }
            if (boundary > 0 && md_edge(data[boundary - 1]) == MD_EDGE_PUNCT) {
                settled = 0;
            }
        }
    }
    if (settled && delimiter != '~' && marker->open_at >= 2 && data[marker->open_at - 1] == '~' &&
        data[marker->open_at - 2] == '~' && md_edge(data[marker->open_at + open_len]) == MD_EDGE_PUNCT) {
        settled = 0;
    }
    if (!settled) {
        md_rewrite_open(ctx, marker);
    }
}

/* Close the marker a frame opened, returning its closing run when the open run was
   written (so the close run must be too), NULL otherwise. */
/* A delimiter run pairs only within one block's inline content (CommonMark 6.2).
   Deep raw HTML markers also need closing here, or the HTML reader may drop
   formatting when it reconstructs later blocks. */
static void md_suspend_markers(md_ctx *ctx, Py_ssize_t base) {
    if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        return;            /* GCOVR_EXCL_LINE: allocation failure */
    }
    if (ctx->marker_count - base > 8) {
        ctx->deep_block_span = 1;
    }
    if (ctx->open_markers == 0) {
        return;
    }
    for (Py_ssize_t index = ctx->marker_count; index > base; index--) {
        md_marker *marker = &ctx->markers[index - 1];
        if (!marker->emitted) {
            continue;
        }
        if (!marker->spanning) {
            md_settle_run(ctx, index - 1, NULL);
            if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                return;            /* GCOVR_EXCL_LINE: allocation failure */
            }
        }
        marker->emitted = 0;
        ctx->open_markers--;
        if (md_folded(marker)) {
            continue;
        }
        md_put_close(ctx, marker->close);
        if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return;            /* GCOVR_EXCL_LINE: allocation failure */
        }
    }
}

static const char *md_pop_marker(md_ctx *ctx, Py_ssize_t marker) {
    if (marker < 0) {
        return NULL;
    }
    for (Py_ssize_t index = marker; index < ctx->marker_count; index++) {
        if (ctx->markers[index].emitted) {
            ctx->open_markers--;
        }
    }
    ctx->marker_count = marker;
    if (ctx->marker_count - ctx->marker_base <= 8) {
        ctx->deep_block_span = 0;
    }
    md_settle_pending(ctx);
    const md_marker *popped = &ctx->markers[marker];
    return popped->emitted && !md_folded(popped) ? popped->close : NULL;
}

static TH_NOINLINE int md_enter_converter(md_ctx *ctx, th_node *node);

static inline int md_apply_converter(md_ctx *ctx, th_node *node) {
    return ctx->opt->converters != NULL && node->type == TH_NODE_ELEMENT && md_enter_converter(ctx, node);
}
static void md_render_block(md_ctx *ctx, th_node *node);

/* Whether whitespace or punctuation follows the element in the output, which a closing
   `_` run needs to pair (commonmark.js 0.31.2 inlines.js L295-L297) and is enough for a
   `*` run too. It is known in O(1) when a text sibling follows, or when the element ends
   a block laid out in the normal flow, whose line then ends. Link text, a text-mode
   table cell and the converter of an enclosing element can each put text right after a
   block, so there it is not. */
static int md_followed_by_break(md_ctx *ctx, th_node *node) {
    th_node *sibling = node->next_sibling;
    if (sibling == NULL) {
        /* a node that is not an element carries TH_TAG_UNKNOWN, never a block atom */
        th_node *parent = node->parent;
        if (parent->ns == TH_NS_HTML && md_is_emphasis(parent->atom)) {
            /* the enclosing run's closing delimiter or tag is punctuation, unless a converter writes it instead */
            return ctx->opt->converters == NULL || !md_has_converter(ctx, parent);
        }
        return parent->ns == TH_NS_HTML && is_md_block(parent->atom) && ctx->inline_only == 0 && !ctx->in_cell &&
               !ctx->converting;
    }
    if (sibling->type != TH_NODE_TEXT || sibling->text_len == 0) {
        return 0;
    }
    return md_edge(md_text_first(ctx, sibling, ' ')) != 0;
}

static const char *const MD_ALTERNATES[][2] = {{"*", "_"}, {"_", "*"}, {"**", "__"}, {"__", "**"}};

/* The other emphasis character for a run that would merge with the identical run the
   element before it left (`*a*_b_`), or NULL when that cannot round-trip either. Right
   after the earlier run's punctuation it always opens; it closes where whitespace or
   punctuation follows, and the prose must escape it so no literal one joins the run. */
static const char *md_alternate_run(md_ctx *ctx, const md_marker *marker) {
    for (size_t index = 0; index < sizeof(MD_ALTERNATES) / sizeof(MD_ALTERNATES[0]); index++) {
        if (strcmp(marker->open, MD_ALTERNATES[index][0]) == 0) {
            const char *alternate = MD_ALTERNATES[index][1];
            return MD_ASCII[(unsigned char)alternate[0]] & ctx->escape_mask && md_followed_by_break(ctx, marker->node)
                       ? alternate
                       : NULL;
        }
    }
    return NULL;
}

/* Record, as MD_MARK_OPEN_PUNCT and MD_MARK_CLOSE_FAILS, the flanking context an
   emphasis/strikethrough element needs to choose between its delimiter and the raw-HTML
   fallback: whether the first visible content character is punctuation, and whether the
   last one is punctuation with an ordinary character after the element. Only an element
   whose content is one text node is handled, so the lookup is O(1) and never descends
   the tree; any richer content keeps the delimiter. A run around ordinary text always
   flanks, so it returns after one look at each end. An element at the end of its
   parent, or before a non-text sibling, is treated as followed by whitespace, which is
   what the end of a line is to the flanking rules. */
static void md_wrap_flank(md_ctx *ctx, th_node *node, md_marker *marker) {
    th_node *only = node->first_child;
    if (only == NULL || only->next_sibling != NULL || only->type != TH_NODE_TEXT || only->text_len == 0) {
        return;
    }
    const Py_UCS4 *text = need_text(ctx->tree, only);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
        return;         /* GCOVR_EXCL_LINE: the walk reports the allocation failure */
    }
    Py_ssize_t start = 0;
    Py_ssize_t end = only->text_len;
    Py_UCS4 first = text[start];
    Py_UCS4 last = text[end - 1];
    if ((first | last) < 128 && (MD_EDGE[first] | MD_EDGE[last]) == 0) {
        return; /* ordinary characters at both ends: the run flanks wherever it sits */
    }
    while (start < end && is_space(text[start])) {
        start++;
    }
    while (end > start && is_space(text[end - 1])) {
        end--;
    }
    if (start == end) {
        return;
    }
    if (md_is_ascii_punct(text[start])) {
        marker->flags |= MD_MARK_OPEN_PUNCT;
    }
    if (md_is_ascii_punct(text[end - 1])) {
        th_node *sibling = node->next_sibling;
        Py_UCS4 next = end < only->text_len ? ' '
                       : sibling != NULL && sibling->type == TH_NODE_TEXT && sibling->text_len > 0
                           ? md_text_first(ctx, sibling, ' ')
                           : ' ';
        if (md_edge(next) == 0) {
            marker->flags |= MD_MARK_CLOSE_FAILS;
        }
    }
}

/* Wrap an inline element's content in a marker (** , * , ~~). The open run is
   deferred (md_before_visible writes it at the first visible character) so a
   leading inner space moves outside; the close run is written only if the open
   one was, so an empty <b></b> leaves nothing behind. The owed space is left
   pending across the close, so a trailing inner space also lands outside. Returns the
   marker's index, or -1 after an allocation failure. */
static Py_ssize_t md_enter_wrap(md_ctx *ctx, th_node *node, const char *delim) {
    md_frame *frame = md_push(ctx, node, MD_WALK_INLINE, MD_LEAVE_WRAP);
    if (frame == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return frame->marker = md_push_marker(ctx, delim);
}

/* Wrap an emphasis or strikethrough element, giving its marker the raw-HTML fallback
   (html) used when the delimiter would not round-trip, and its flanking context. */
static void md_enter_emphasis(md_ctx *ctx, th_node *node, const char *delim, uint8_t html) {
    Py_ssize_t index = md_enter_wrap(ctx, node, delim);
    if (index < 0) { /* GCOVR_EXCL_BR_LINE: -1 only on an allocation failure */
        return;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (delim[0] == '\0') {
        return; /* the options drop the markup, so there is nothing to fall back from */
    }
    md_marker *marker = &ctx->markers[index];
    marker->node = node;
    marker->html = html;
    ctx->tags_left += md_tags_len(html); /* each element pays for one pair of its own tags */
    if (ctx->raw_emphasis) {
        marker->open = MD_HTML_TAGS[html - 1][0];
        marker->close = MD_HTML_TAGS[html - 1][1];
    }
    marker->flags = html >= MD_HTML_DEL ? MD_MARK_STRIKE : 0;
    md_wrap_flank(ctx, node, marker);
}

static int md_all_spaces(const Py_UCS4 *text, Py_ssize_t len) {
    for (Py_ssize_t index = 0; index < len; index++) {
        if (text[index] != ' ') {
            return 0;
        }
    }
    return 1;
}

/* The longest run of backticks anywhere in s, so an inline code span can fence
   with one more backtick than that and never be split by its own content. */
static Py_ssize_t md_max_backtick_run(const Py_UCS4 *text, Py_ssize_t len) {
    Py_ssize_t best = 0;
    Py_ssize_t run = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (text[index] == '`') {
            run++;
            if (run > best) {
                best = run;
            }
        } else {
            run = 0;
        }
    }
    return best;
}

enum { MD_CODE_INLINE, MD_CODE_LINE, MD_CODE_BREAK, MD_CODE_SKIPPED };

/* How code text treats an element: a block, or a table row or cell that the table
   model sets apart from its neighbors, lays out on lines of its own; hidden subtrees
   contribute no text, and anything else runs inline. */
static int md_code_kind(const th_node *node) {
    if (is_md_skipped(node)) {
        return MD_CODE_SKIPPED;
    }
    if (node->ns != TH_NS_HTML) {
        return MD_CODE_INLINE;
    }
    switch (node->atom) {
    case TH_TAG_BR:
        return MD_CODE_BREAK;
    case TH_TAG_TR:
    case TH_TAG_TD:
    case TH_TAG_TH:
        return MD_CODE_LINE;
    default:
        return is_md_block(node->atom) ? MD_CODE_LINE : MD_CODE_INLINE;
    }
}

/* Write the separator a block edge owes before a run that starts with first. */
static inline void md_code_boundary(sbuf *out, Py_UCS4 separator, Py_UCS4 first) {
    if (out->len > 0 && (separator == '\n' ? out->data[out->len - 1] != '\n'
                                           : !is_space(out->data[out->len - 1]) && !is_space(first))) {
        sbuf_putc(out, separator);
    }
}

/* Block descendants need a separator when flattened into code text, but inline
   descendants and explicit whitespace must keep their original adjacency. In a code
   block (separator '\n') a block edge and a <br> each end the line, as CSS lays them
   out, so a block's edge adds a newline unless the line already ended; in a span
   (separator ' ') both read as one space. */
static void md_collect_code_text(th_tree *tree, th_node *root, sbuf *out, Py_UCS4 separator) {
    int boundary = 0;
    th_node *parent = root;
    th_node *child = root->first_child;
    for (;;) {
        while (child == NULL) {
            if (parent == root) {
                return;
            }
            if (md_code_kind(parent) == MD_CODE_LINE) {
                boundary = 1;
            }
            child = parent->next_sibling;
            parent = parent->parent;
        }
        if (child->type == TH_NODE_TEXT && child->text_len > 0) {
            const Py_UCS4 *text = need_text(tree, child);
            if (text == NULL) {  /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                out->failed = 1; /* GCOVR_EXCL_LINE: allocation failure */
                return;          /* GCOVR_EXCL_LINE: allocation failure */
            }
            if (boundary) {
                md_code_boundary(out, separator, text[0]);
            }
            sbuf_put_run(out, text, child->text_len);
            boundary = 0;
        } else if (child->type == TH_NODE_ELEMENT) {
            int kind = md_code_kind(child);
            if (kind == MD_CODE_BREAK) {
                /* a break ends the line as a newline does */
                if (boundary) {
                    md_code_boundary(out, separator, separator);
                }
                sbuf_putc(out, separator);
                boundary = 0;
            } else if (kind != MD_CODE_SKIPPED) {
                boundary |= kind == MD_CODE_LINE;
                parent = child;
                child = child->first_child;
                continue;
            }
        }
        child = child->next_sibling;
    }
}

static void md_add_code_span(md_ctx *ctx, Py_ssize_t start);

static Py_ssize_t md_code_newlines(Py_UCS4 *text, Py_ssize_t len) {
    Py_ssize_t written = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (text[index] == '\r') {
            text[written++] = '\n';
            if (index + 1 < len && text[index + 1] == '\n') {
                index++;
            }
        } else {
            text[written++] = text[index];
        }
    }
    return written;
}

/* How far back from a code span md_code_ends_label and md_code_ends_link_label look for the `[` of the label its text
   would end, past the 999 characters commonmark.js reads a label to: markdown-it reads one to any length, so a label
   still open that far back counts as open. */
#define MD_LABEL_REACH 1024

/* Record a walk from from that read down to low and answered result, which it returns. */
static int md_label_walk_ends(md_label_walk *walk, Py_ssize_t from, Py_ssize_t low, int result) {
    walk->from = from;
    walk->low = low;
    walk->result = result;
    return result;
}

/* A walk from from with the bound stop reached where the held walk started: its own answer is the held one where that
   walk read nowhere at or below stop, or at the bound as it does (exact, the bound the same for both), and 1 where
   stop falls in what the held walk read, as the label reaches back past the bound. */
static int md_label_walked(md_label_walk *walk, Py_ssize_t from, Py_ssize_t stop, int exact) {
    if (walk->low > stop || exact) {
        walk->from = from;
        return walk->result;
    }
    return md_label_walk_ends(walk, from, stop, 1);
}

/* Whether code text, written as a code span, would end the label of a link reference definition that a converter's
   result opened at the head of a line before it: a reader reads a label to its first `]` no backslash escapes with no
   regard to code spans (CommonMark 4.7), so the span's `]:` would make a definition of the paragraph, the document text
   in the span its destination. The writer's own text escapes its brackets, and its own link text keeps its `[`. In a
   converted element's text the converter may put a `[` anywhere, so every such span counts as ending a label there. */
static int md_code_ends_label(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t len) {
    if ((ctx->origin_next == 0 && !ctx->converting) || !ctx->escape_prose || ctx->in_cell) {
        return 0;
    }
    Py_ssize_t index = 0;
    while (index < len && text[index] != '[' && text[index] != ']') {
        TH_WORK_STEP();
        index += text[index] == '\\' ? 2 : 1;
    }
    if (index + 1 >= len || text[index] != ']' || text[index + 1] != ':') {
        return 0;
    }
    /* a converter may put a `[` anywhere in the text it is handed, right before the span too */
    if (ctx->converting) {
        return 1;
    }
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t at = ctx->out.len;
    Py_ssize_t stop = at > MD_LABEL_REACH ? at - MD_LABEL_REACH : 0;
    md_label_walk *walk = &ctx->code_walk;
    Py_ssize_t floor = walk->from > stop ? walk->from : stop;
    int blank = 0; /* the line after the newline the walk reaches holds only whitespace and quote markers */
    for (;;) {
        if (at == floor) {
            /* the span the held walk was for starts at from with a backtick or `<`, so this walk reads on from there as
               the held one did, its line not blank */
            return at == walk->from ? md_label_walked(walk, ctx->out.len, stop, stop == 0)
                                    : md_label_walk_ends(walk, ctx->out.len, stop, stop > 0);
        }
        TH_WORK_STEP();
        Py_UCS4 ch = data[--at];
        if (ch == '\n') {
            if (blank) {
                /* a blank line ends the paragraph, and a label with it */
                return md_label_walk_ends(walk, ctx->out.len, at, 0);
            }
            blank = 1;
            continue;
        }
        blank &= ch == ' ' || ch == '\t' || ch == '>';
        if (ch != '[' && ch != ']') {
            continue;
        }
        Py_ssize_t slash = at;
        while (slash > stop && data[slash - 1] == '\\') {
            TH_WORK_STEP();
            slash--;
        }
        /* where the walk stops, a backslash before it may escape the bracket */
        if (slash == stop && stop > 0) {
            return md_label_walk_ends(walk, ctx->out.len, stop, 1);
        }
        if ((at - slash) % 2 == 1) {
            continue;
        }
        if (ch == ']') {
            return md_label_walk_ends(walk, ctx->out.len, slash, 0);
        }
        break;
    }
    for (Py_ssize_t mark = ctx->marker_base; mark < ctx->marker_count; mark++) {
        TH_WORK_STEP();
        const md_marker *marker = &ctx->markers[mark];
        if (marker->open_at <= at && at < marker->open_at + marker->open_len) {
            return 0; /* the `[` opens the writer's own link text */
        }
    }
    /* a definition starts a line, past the indent and the block quote and list item markers its containers put there,
       which a result may have opened too, so any indent counts */
    Py_ssize_t line = at;
    while (line > stop && (data[line - 1] == ' ' || data[line - 1] == '\t' || data[line - 1] == '>' ||
                           data[line - 1] == '-' || data[line - 1] == '+' || data[line - 1] == '*' ||
                           data[line - 1] == '.' || data[line - 1] == ')' || is_ascii_digit(data[line - 1]))) {
        TH_WORK_STEP();
        line--;
    }
    return md_label_walk_ends(walk, ctx->out.len, line, line == 0 || data[line - 1] == '\n' || line == stop);
}

/* Whether a definition whose `]:` ends at at in code text may take a destination and title: the span's closing
   backtick, or the space before it that a padded span holds (md_emit_code_span), sits on the definition's line, where
   past a destination the text ends at a space only a title may follow and past a title the text closes nothing may.
   A destination or title that runs on past the text ends with what the writer puts next. */
static int md_code_takes_destination(const Py_UCS4 *text, Py_ssize_t at, Py_ssize_t len) {
    /* md_emit_code_span's padding, for text that holds a `]:` and so is never all spaces */
    int pad = text[0] == '`' || text[len - 1] == '`' || (text[0] == ' ' && text[len - 1] == ' ');
    while (at < len && (text[at] == ' ' || text[at] == '\t')) {
        TH_WORK_STEP();
        at++;
    }
    if (at == len) {
        return 1;
    }
    if (text[at] == '<') {
        while (at < len && text[at] != '>') {
            TH_WORK_STEP();
            at += text[at] == '\\' ? 2 : 1;
        }
        if (at >= len) {
            return 1;
        }
        at++;
        if (at < len && text[at] != ' ' && text[at] != '\t') {
            return 0;
        }
    } else {
        while (at < len && text[at] != ' ' && text[at] != '\t') {
            TH_WORK_STEP();
            at++;
        }
        if (at == len) {
            return !pad;
        }
    }
    while (at < len && (text[at] == ' ' || text[at] == '\t')) {
        TH_WORK_STEP();
        at++;
    }
    if (at == len || (text[at] != '"' && text[at] != '\'' && text[at] != '(')) {
        return 0;
    }
    /* a title the text closes leaves the backtick after it on its line */
    Py_UCS4 close = text[at] == '(' ? ')' : text[at];
    for (at++; at < len && text[at] != close; at += text[at] == '\\' ? 2 : 1) {
        TH_WORK_STEP();
    }
    return at >= len;
}

/* Whether a reader starts a paragraph at the `[` at at, which the writer put at the head of a line it started as a
   block's: past a blank line or a heading, thematic break or fence line, in a list item or block quote the line
   opens, or past a line indented as code, but not where the line goes on with the paragraph of the line before, as
   it does under single block spacing. */
static int md_line_opens_paragraph(const Py_UCS4 *data, Py_ssize_t at) {
    Py_ssize_t line = at;
    while (line > 0 && data[line - 1] != '\n') {
        TH_WORK_STEP();
        line--;
        if (data[line] != ' ' && data[line] != '>') {
            return 1; /* a list item marker */
        }
    }
    if (line == 0) {
        return 1;
    }
    Py_ssize_t end = line - 1;
    Py_ssize_t start = end;
    while (start > 0 && data[start - 1] != '\n') {
        TH_WORK_STEP();
        start--;
    }
    /* the writer puts a blank line between blocks of different quote depth, so the line above is as deep or deeper */
    Py_ssize_t head = start;
    while (head < end && (data[head] == ' ' || data[head] == '>')) {
        TH_WORK_STEP();
        head++;
    }
    if (head == end || head - start >= at - line + 4) {
        return 1;
    }
    Py_ssize_t digits = head;
    while (digits < end && is_ascii_digit(data[digits])) {
        TH_WORK_STEP();
        digits++;
    }
    int bullet = digits == head && (data[head] == '-' || data[head] == '+' || data[head] == '*');
    /* an item marker the line ends with opens an empty item, which takes no paragraph on from it */
    if ((bullet || (digits > head && (data[digits] == '.' || data[digits] == ')'))) &&
        (digits + 1 == end || data[digits + 1] == ' ')) {
        head = digits + 1;
        while (head < end && data[head] == ' ') {
            TH_WORK_STEP();
            head++;
        }
        if (head == end) {
            return 1;
        }
    }
    Py_UCS4 first = data[head];
    if (first == '#') {
        return 1;
    }
    /* a fence line, or one that is only a thematic break's or a setext underline's character */
    Py_ssize_t run = head;
    while (run < end && (data[run] == first || data[run] == ' ')) {
        TH_WORK_STEP();
        run++;
    }
    return run == end && (first == '-' || first == '*' || first == '_' || first == '=' ||
                          ((first == '`' || first == '~') && end - head >= 3));
}

/* Whether code text, written as a code span in link text whose `[` starts a paragraph, would end that `[` as a link
   reference definition's label: a reader reads a label to its first `]` no backslash escapes with no regard to code
   spans (CommonMark 4.7), so the span's `]:` would make a definition of the paragraph, its destination the code's
   text. The writer escapes the brackets of its own text, but not those of a code span. */
static int md_code_ends_link_label(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t len, Py_ssize_t *colon) {
    if (ctx->link == NULL || ctx->in_cell) {
        return 0;
    }
    Py_ssize_t index = 0;
    while (index < len && text[index] != '[' && text[index] != ']') {
        TH_WORK_STEP();
        index += text[index] == '\\' ? 2 : 1;
    }
    if (index + 1 >= len || text[index] != ']' || text[index + 1] != ':' ||
        !md_code_takes_destination(text, index + 2, len)) {
        return 0;
    }
    *colon = index + 1;
    /* the link's `[`, which a converted element's output holds none of */
    md_marker *label = NULL;
    for (Py_ssize_t mark = ctx->marker_base; mark < ctx->marker_count; mark++) {
        TH_WORK_STEP();
        if (ctx->markers[mark].open_len == 1 && ctx->out.data[ctx->markers[mark].open_at] == '[') {
            label = &ctx->markers[mark];
            break;
        }
    }
    if (label == NULL || !(label->flags & MD_MARK_LABEL)) {
        return 0;
    }
    /* the lines before the `[` stay as they are, so each link reads them once */
    if (!(label->flags & MD_MARK_LABEL_READ)) {
        if (!md_line_opens_paragraph(ctx->out.data, label->open_at)) {
            label->flags &= (uint8_t)~MD_MARK_LABEL;
            return 0;
        }
        label->flags |= MD_MARK_LABEL_READ;
    }
    /* a span still waiting for its line goes raw if that line defines, its `]` escaped, and this span's `]` then
       ends the label; so it settles now, by what this span's fence leaves of the definition, and the walk reads past
       it */
    if (ctx->label.start >= 0) {
        md_settle_label(ctx, MD_SETTLE_SPAN);
    }
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t stop =
        ctx->out.len - label->open_at > MD_LABEL_REACH ? ctx->out.len - MD_LABEL_REACH : label->open_at + 1;
    md_label_walk *walk = &ctx->link_walk;
    if (walk->label != label->open_at) {
        walk->from = -1;
        walk->label = label->open_at;
    }
    Py_ssize_t floor = walk->from > stop ? walk->from : stop;
    Py_ssize_t at = ctx->out.len;
    while (at > floor) {
        TH_WORK_STEP();
        Py_UCS4 ch = data[--at];
        if (ch == '[' || ch == ']') {
            Py_ssize_t slash = at;
            while (slash > stop && data[slash - 1] == '\\') {
                TH_WORK_STEP();
                slash--;
            }
            if (slash == stop && stop > label->open_at + 1) {
                return md_label_walk_ends(walk, ctx->out.len, stop, 1);
            }
            if ((at - slash) % 2 == 0) {
                return md_label_walk_ends(walk, ctx->out.len, slash, 0);
            }
        }
    }
    if (at == walk->from) {
        return md_label_walked(walk, ctx->out.len, stop, stop == label->open_at + 1);
    }
    return md_label_walk_ends(walk, ctx->out.len, stop, 1);
}

/* Whether the text from the `:` at colon in data to len holds the rest of a link reference definition (CommonMark
   4.7): a destination, then optionally a title after whitespace, then a line ending, which a block written after the
   span's line may put before len. 2 when a title is still open at len, which the next line may go on with. The span's
   closing backtick ends the whitespace after the `:` before len. */
static int md_line_defines(const Py_UCS4 *data, Py_ssize_t colon, Py_ssize_t len) {
    Py_ssize_t at = colon + 1;
    while (data[at] == ' ' || data[at] == '\t') {
        TH_WORK_STEP();
        at++;
    }
    if (data[at] == '<') {
        for (at++; at < len && data[at] != '>'; at += data[at] == '\\' ? 2 : 1) {
            TH_WORK_STEP();
            if (data[at] == '<' || data[at] == '\n') {
                return 0;
            }
        }
        if (at >= len) {
            return 0;
        }
        at++;
    } else {
        Py_ssize_t depth = 0;
        Py_ssize_t from = at;
        int escaped = 0; /* the character at at is behind a backslash */
        for (; at < len && data[at] > ' '; at++) {
            TH_WORK_STEP();
            /* a parenthesis behind a backslash counts for none, one behind an escaped backslash does */
            if (escaped || data[at] == '\\') {
                escaped = !escaped;
                continue;
            }
            if (data[at] == ')' && depth == 0) {
                break;
            }
            depth += data[at] == '(' ? 1 : data[at] == ')' ? -1 : 0;
        }
        if (at == from || depth != 0) {
            return 0;
        }
    }
    Py_ssize_t gap = at;
    while (at < len && (data[at] == ' ' || data[at] == '\t')) {
        TH_WORK_STEP();
        at++;
    }
    if (at == len || data[at] == '\n') {
        return 1;
    }
    if (at == gap || (data[at] != '"' && data[at] != '\'' && data[at] != '(')) {
        return 0;
    }
    Py_UCS4 close = data[at] == '(' ? ')' : data[at];
    for (at++; at < len && data[at] != close; at += data[at] == '\\' ? 2 : 1) {
        TH_WORK_STEP();
        if (close == ')' && data[at] == '(') {
            return 0;
        }
    }
    if (at >= len) {
        return 2;
    }
    for (at++; at < len && (data[at] == ' ' || data[at] == '\t'); at++) {
        TH_WORK_STEP();
    }
    return at == len || data[at] == '\n';
}

/* Settle the code span waiting to end its link's label (md_label_span) once its line ends: where the line holds the
   definition whole, or where a converter's result goes on with it (MD_SETTLE_FORCE), the span is rewritten as raw
   inline HTML, its `]` escaped, and the output after it moves along. A title still open waits for the next line. A
   span whose own `]` would end the label once this one goes raw settles it first (MD_SETTLE_SPAN), raw unless the
   definition already failed. */
static void md_settle_label(md_ctx *ctx, int when) {
    md_label_span span = ctx->label;
    int defines = 1;
    if (when == MD_SETTLE_SPAN) {
        /* read as if the next span's opening backtick, which no definition's whitespace or title closer lets on its
           line, were already written past the end */
        sbuf_reserve(&ctx->out, 1);
        if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return;            /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        ctx->out.data[ctx->out.len] = '`';
        defines = md_line_defines(ctx->out.data, span.colon, ctx->out.len + 1) != 0;
    } else if (when != MD_SETTLE_FORCE) {
        defines = md_line_defines(ctx->out.data, span.colon, ctx->out.len);
    }
    /* a title that goes on past the line settles at a later line's end, read again from the `:` for as long as a label
       is read; the block's end leaves it unclosed, which makes no definition */
    if (defines == 2 && when == MD_SETTLE_LINE && ctx->out.len - span.colon <= MD_LABEL_REACH) {
        return;
    }
    ctx->label.start = -1;
    if (defines == 0 || (defines == 2 && when == MD_SETTLE_BLOCK)) {
        return;
    }
    Py_ssize_t count = span.text_end - span.text;
    Py_UCS4 *text = PyMem_Malloc(sizeof(Py_UCS4) * (size_t)count);
    if (text == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    memcpy(text, &ctx->out.data[span.text], sizeof(Py_UCS4) * (size_t)count);
    Py_ssize_t raw = (Py_ssize_t)strlen("<code></code>");
    for (Py_ssize_t index = 0; index < count; index++) {
        TH_WORK_STEP();
        raw += md_is_ascii_punct(text[index]) ? 2 : 1;
    }
    Py_ssize_t shift = raw - (span.end - span.start);
    sbuf_reserve(&ctx->out, shift);
    if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(text);  /* GCOVR_EXCL_LINE: allocation-failure path */
        return;            /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_UCS4 *data = ctx->out.data;
    memmove(&data[span.end + shift], &data[span.end], sizeof(Py_UCS4) * (size_t)(ctx->out.len - span.end));
    ctx->out.len += shift;
    Py_ssize_t at = span.start;
    for (const char *tag = "<code>"; *tag != '\0'; tag++) {
        data[at++] = (unsigned char)*tag;
    }
    for (Py_ssize_t index = 0; index < count; index++) {
        TH_WORK_STEP();
        if (md_is_ascii_punct(text[index])) {
            data[at++] = '\\';
        }
        data[at++] = text[index];
    }
    for (const char *tag = "</code>"; *tag != '\0'; tag++) {
        data[at++] = (unsigned char)*tag;
    }
    PyMem_Free(text);
    /* a walk that started past the span may have read its `]`, now escaped; one that started at the span read none of
       it, and the span after a line's last settles stays readable from there; md_code_ends_link_label settles a waiting
       span before it walks, so only md_code_ends_label's walk starts past one */
    if (ctx->code_walk.from > span.start) {
        ctx->code_walk.from = -1;
    }
    /* what was recorded past the span moves with it, as a block that closed before the line's end records its end;
       a converter's result settles the span first (md_enter_converter), so what results marked lies before it */
    for (Py_ssize_t mark = ctx->marker_base; mark < ctx->marker_count; mark++) {
        TH_WORK_STEP();
        ctx->markers[mark].open_at += ctx->markers[mark].open_at > span.start ? shift : 0;
    }
    Py_ssize_t *offsets[] = {&ctx->break_start, &ctx->break_end, &ctx->list_end,   &ctx->list_over, &ctx->table_end,
                             &ctx->top_line,    &ctx->fence_end, &ctx->fence_tail, &ctx->lead_scan, &ctx->html_mark};
    for (size_t index = 0; index < sizeof(offsets) / sizeof(offsets[0]); index++) {
        *offsets[index] += *offsets[index] > span.start ? shift : 0;
    }
    /* the span is no longer fenced, and a fenced one after it on its line ends past it */
    ctx->code_end = ctx->code_end == span.end ? -1 : ctx->code_end + shift;
    ctx->tag_line = -1;
    ctx->fence_read_to = -1;
    ctx->html_tail = -1;
    ctx->line_start = 0;
    ctx->line_checked = 0;
    ctx->line_number_checked = ctx->line_number_start - 1;
}

/* Record that a code span of node's starts at out offset at in a converted element (MD_ORIGIN_SPAN), where the results
   around it may break it, so origins are traced from here on. */
static void md_add_span_origin(md_ctx *ctx, Py_ssize_t at, th_node *node, int block) {
    if (ctx->span_source_count == ctx->span_source_cap) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)(ctx->span_source_count + 1), (size_t)ctx->span_source_cap, 8,
                               sizeof(md_span_source), &cap, &bytes);
        if (!grew) {             /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return;              /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        md_span_source *grown = PyMem_Realloc(ctx->span_sources, bytes);
        if (grown == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        ctx->span_sources = grown;
        ctx->span_source_cap = (Py_ssize_t)cap;
    }
    md_add_origin(ctx, at, MD_ORIGIN_SPAN - ctx->span_source_count);
    ctx->span_sources[ctx->span_source_count++] = (md_span_source){node, block};
    ctx->tracing = 1;
}

/* Whether the end of the output sits in a code fence that a converter's result left open (md_scan_start) on a line
   before the one it is on, which that line keeps open: a span written there is the fence's text, and a backtick run
   left open before the fence pairs with nothing in it. A span on the line that opens the fence is its info string, and
   one on a line that leaves the fence's container may pair with a run earlier on that line. A table cell writes to a
   buffer of its own, which the reading does not cover. */
static int md_in_result_fence(md_ctx *ctx) {
    if (ctx->converting || ctx->in_cell || ctx->scan.at < 0) {
        return 0;
    }
    const Py_UCS4 *data = ctx->out.data;
    /* the line's start and its container markers decide, and a span after them keeps the line from closing the fence or
       reading as a table's delimiter row, so the answer holds for the rest of the line */
    int known = ctx->held_to >= ctx->scan.at;
    Py_ssize_t stop = known ? ctx->held_to : ctx->scan.at;
    Py_ssize_t line = ctx->out.len;
    while (line > stop && data[line - 1] != '\n') {
        TH_WORK_STEP();
        line--;
    }
    ctx->held_to = ctx->out.len;
    if (known && line == stop) {
        return ctx->held;
    }
    /* the lines before this one are whole, so the reading takes them once; of this one only the container markers
       count, which a reader matches the same once the line is whole */
    md_scan_to(ctx, line);
    md_scan *scan = &ctx->scan;
    Py_ssize_t pos = line;
    Py_ssize_t col = 0;
    ctx->held = scan->fence != 0 && !scan->lost &&
                md_scan_match(scan, data, ctx->out.len, ctx->out.len, &pos, &col) == scan->depth && !scan->lost;
    return ctx->held;
}

/* Write an element's text as a code span. block marks a code block written inline,
   whose final newline ends its last line and draws nothing, as md_render_pre drops it;
   a break there ends the line as that newline does. */
static void md_emit_code_span(md_ctx *ctx, th_node *node, int block) {
    sbuf content = {0};
    md_collect_code_text(ctx->tree, node, &content, block ? '\n' : ' ');
    if (content.failed) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->out.failed = 1;      /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(content.data); /* GCOVR_EXCL_LINE: allocation-failure path */
        return;                   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t len = md_code_newlines(content.data, content.len);
    if (block && len > 0 && content.data[len - 1] == '\n') {
        len--;
    }
    if (len == 0) {
        PyMem_Free(content.data);
        return;
    }
    /* a reader turns a line ending in a code span into a space (CommonMark 6.1), and
       written as a newline it could open a block on the next line, so write the space */
    for (Py_ssize_t index = 0; index < len; index++) {
        if (content.data[index] == '\n') {
            content.data[index] = ' ';
        }
    }
    md_before_visible(ctx);
    /* a backtick right before this span would merge the two code runs into one (CommonMark 6.1), and a backtick run or
       link destination a converter's result left open would take this span's fence, or a `)` in it, as its end and
       read the code as Markdown; raw inline HTML holds neither, its content escaped so a reader takes it literally,
       and its `]` escaped ends no link label a result opened. A span that may end the label of its link's `[` goes raw
       too, its `]` escaped, once the line it ends shows the definition whole (md_settle_label) */
    Py_ssize_t colon = -1;
    int label = md_code_ends_link_label(ctx, content.data, len, &colon);
    Py_ssize_t start = ctx->out.len; /* past a waiting span the call above settled */
    int raw = ctx->code_raw && !md_in_result_fence(ctx);
    /* a converted element's text lands where its converter puts it, so it cannot wait for its line to end */
    if ((start > 0 && ctx->out.data[start - 1] == '`') || raw || (label && ctx->converting) ||
        md_code_ends_label(ctx, content.data, len)) {
        /* a backtick fence opener that a result left as the line's head takes the text after it as its info string,
           which holds a backtick in the fenced form; a comment holding one keeps the raw form from opening the fence */
        Py_ssize_t tail = ctx->fence_tail;
        while (tail >= 0 && tail < start && ctx->out.data[tail] != '\n') {
            TH_WORK_STEP();
            tail++;
        }
        if (tail == start) { /* a wrap break past the opener leaves the span on a line of its own */
            md_puts8(&ctx->out, "<!--`-->");
        }
        sbuf_puts(&ctx->out, "<code>");
        for (Py_ssize_t index = 0; index < len; index++) {
            if (content.data[index] == '`' && raw) {
                md_puts8(&ctx->out, "&#96;"); /* a backslash is literal in an open run, so `\`` would end it */
                continue;
            }
            if (md_is_ascii_punct(content.data[index])) {
                sbuf_putc(&ctx->out, '\\');
            }
            sbuf_putc(&ctx->out, content.data[index]);
        }
        sbuf_puts(&ctx->out, "</code>");
    } else {
        Py_ssize_t fence = md_max_backtick_run(content.data, len) + 1;
        if (ctx->converting) {
            md_add_span_origin(ctx, start, node, block);
        }
        /* a reader strips one space from each end of content that both starts and ends with
           one (CommonMark 6.1), so such content, like content edged with a backtick, gets
           one more on each side */
        int pad = content.data[0] == '`' || content.data[len - 1] == '`' ||
                  (content.data[0] == ' ' && content.data[len - 1] == ' ' && !md_all_spaces(content.data, len));
        for (Py_ssize_t index = 0; index < fence; index++) {
            sbuf_putc(&ctx->out, '`');
        }
        if (pad) {
            sbuf_putc(&ctx->out, ' ');
        }
        Py_ssize_t text = ctx->out.len;
        md_put_run(ctx, content.data, len);
        if (pad) {
            sbuf_putc(&ctx->out, ' ');
        }
        for (Py_ssize_t index = 0; index < fence; index++) {
            sbuf_putc(&ctx->out, '`');
        }
        ctx->code_end = ctx->out.len;
        if (ctx->converting) {
            md_add_origin(ctx, ctx->out.len, MD_ORIGIN_WRITER);
        }
        if (label) {
            ctx->label = (md_label_span){start, text, text + len, text + colon, ctx->out.len};
        }
    }
    if (ctx->in_cell) {
        md_add_code_span(ctx, start);
    }
    ctx->fence_tail = -1;
    ctx->line_has_content = 1;
    PyMem_Free(content.data);
}

/* Record a code span written in a table cell, so md_flatten_cell keeps its spaces. A
   reader pairs backticks only outside link destinations, titles, autolinks and HTML
   tags, which can hold a bare backtick, so the cell's finished Markdown cannot be
   rescanned for spans; the writer knows where it put them. */
static void md_add_code_span(md_ctx *ctx, Py_ssize_t start) {
    if (ctx->code_span_count == ctx->code_span_cap) {
        size_t cap;
        size_t bytes;
        int grew = th_grow_cap((size_t)(ctx->code_span_count + 1), (size_t)ctx->code_span_cap, 8, sizeof(md_code_span),
                               &cap, &bytes);
        if (!grew) {             /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return;              /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        md_code_span *grown = PyMem_Realloc(ctx->code_spans, bytes);
        if (grown == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        ctx->code_spans = grown;
        ctx->code_span_cap = (Py_ssize_t)cap;
    }
    ctx->code_spans[ctx->code_span_count++] = (md_code_span){start, ctx->out.len};
}

static void md_emit_url_without_breaks(md_ctx *ctx, const char *base, const Py_UCS4 *url, Py_ssize_t len);
static int md_attr_has_space_run(const Py_UCS4 *value, Py_ssize_t len);
static void md_emit_raw_html(md_ctx *ctx, th_node *node);
static void md_put_html_run(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t len, int encode_lf);

/* What a destination character means to md_emit_url, so one table load per character
   answers every test the layout pass makes. */
enum { MD_URL_ANGLE = 1, MD_URL_LT = 2, MD_URL_OPEN = 4, MD_URL_CLOSE = 8, MD_URL_BREAK = 16 };
static const uint8_t MD_URL[128] = {
    ['\t'] = MD_URL_BREAK, ['\n'] = MD_URL_BREAK, ['\r'] = MD_URL_BREAK, [' '] = MD_URL_ANGLE,  ['<'] = MD_URL_LT,
    ['('] = MD_URL_OPEN,   [')'] = MD_URL_CLOSE,  [0x00] = MD_URL_ANGLE, [0x01] = MD_URL_ANGLE, [0x02] = MD_URL_ANGLE,
    [0x03] = MD_URL_ANGLE, [0x04] = MD_URL_ANGLE, [0x05] = MD_URL_ANGLE, [0x06] = MD_URL_ANGLE, [0x07] = MD_URL_ANGLE,
    [0x08] = MD_URL_ANGLE, [0x0b] = MD_URL_ANGLE, [0x0c] = MD_URL_ANGLE, [0x0e] = MD_URL_ANGLE, [0x0f] = MD_URL_ANGLE,
    [0x10] = MD_URL_ANGLE, [0x11] = MD_URL_ANGLE, [0x12] = MD_URL_ANGLE, [0x13] = MD_URL_ANGLE, [0x14] = MD_URL_ANGLE,
    [0x15] = MD_URL_ANGLE, [0x16] = MD_URL_ANGLE, [0x17] = MD_URL_ANGLE, [0x18] = MD_URL_ANGLE, [0x19] = MD_URL_ANGLE,
    [0x1a] = MD_URL_ANGLE, [0x1b] = MD_URL_ANGLE, [0x1c] = MD_URL_ANGLE, [0x1d] = MD_URL_ANGLE, [0x1e] = MD_URL_ANGLE,
    [0x1f] = MD_URL_ANGLE, [0x7f] = MD_URL_ANGLE,
};

static int md_space_in_run(const Py_UCS4 *text, Py_ssize_t len, Py_ssize_t index) {
    return (index > 0 && text[index - 1] == ' ') || (index + 1 < len && text[index + 1] == ' ');
}

/* Write a link destination (CommonMark 6.3) after an optional base prefix. A bare
   destination cannot hold a space or an ASCII control character or start with `<`,
   and takes parentheses only in balanced pairs; anything else goes in the `<...>`
   form, which takes any parenthesis but no unescaped angle bracket. Parentheses stay
   bare while they balance, so a `wiki/Foo_(bar)` URL reads as written, up to the 32
   nesting levels readers take in a bare destination. A backslash, and a `&` that would
   decode as a character reference, are escaped in either form. So are a `<`, which the
   bare form would take as written, and a backtick or square bracket: a reader that does
   not take the link (a link inside the link text) reads the destination as running
   text, where they would open raw HTML, a code span or another link. A tab or line
   break is left out: no destination form holds a line ending (CommonMark 6.3), and the
   URL parser removes every tab and newline anyway (URL Standard 4.4). */
/* Whether a link destination that a result left open goes on where the writer writes next: past the text read so far,
   in the final output; inside a converted element, wherever a `](` in a result may have left one. */
static int md_link_destination_open(md_ctx *ctx) {
    if (!(ctx->escape_mask & MD_CH_PAREN)) {
        return 0;
    }
    if (ctx->converting) {
        return 0; /* the result that holds the element reads its text, the writer's links among it, for links */
    }
    md_link_cross(&ctx->open_link, &ctx->out, &ctx->prefix, ctx->in_cell);
    return ctx->open_link.end >= 0 && (md_link_held(&ctx->open_link) & MD_LINK_DESTINATION) != 0;
}

/* Whether a `)` the writer writes next would end a link that a result left open, past the text read so far. */
static TH_NOINLINE int md_link_paren_ends(md_ctx *ctx) {
    if (ctx->converting) {
        return 0;
    }
    md_link_cross(&ctx->open_link, &ctx->out, &ctx->prefix, ctx->in_cell);
    int ends = 0;
    for (int index = 0; index < MD_HOLDS; index++) {
        ends |= ctx->open_link.hold[index].places != 0 && md_link_ends(&ctx->open_link.hold[index]);
    }
    return ctx->open_link.end >= 0 && ends;
}

static void md_emit_url(md_ctx *ctx, const char *base, const Py_UCS4 *url, Py_ssize_t len) {
    /* an empty destination is spelled "<>": bare, a following title or a reference
       definition's line end would be read in its place (CommonMark 4.7, 6.3) */
    int angle = len == 0 && *base == '\0';
    int depth = 0;
    int unbalanced = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        uint8_t kind = url[index] < 128 ? MD_URL[url[index]] : 0;
        if (kind == 0) {
            continue;
        }
        if (kind & MD_URL_BREAK) {
            md_emit_url_without_breaks(ctx, base, url, len);
            return;
        }
        if ((kind & MD_URL_ANGLE) || ((kind & MD_URL_LT) && index == 0 && *base == '\0')) {
            angle = 1;
        } else if (kind & MD_URL_OPEN) {
            depth++;
            angle |= depth > 32; /* markdown-it stops reading a bare destination beyond this depth */
        } else if (kind & MD_URL_CLOSE) {
            unbalanced |= depth == 0;
            depth -= depth > 0;
        }
    }
    unbalanced |= depth > 0;
    if (angle) {
        sbuf_putc(&ctx->out, '<');
    }
    md_puts8(&ctx->out, base);
    for (Py_ssize_t index = 0; index < len; index++) {
        TH_WORK_STEP();
        Py_UCS4 ch = url[index];
        if (ctx->in_cell && ch == ' ' && md_space_in_run(url, len, index)) {
            sbuf_puts(&ctx->out, "&#32;");
            continue;
        }
        /* a link destination a result left open reads this one as its own text, where its parentheses could end it */
        int paren = (unbalanced || ctx->dest_open) && (ch == '(' || ch == ')');
        int bracket = ch == '<' || (angle ? ch == '>' : paren);
        if (bracket || ch == '`' || ch == '[' || ch == ']' || ch == '\\' ||
            (ch == '&' && md_starts_reference(url, index, len))) {
            sbuf_putc(&ctx->out, '\\');
        }
        md_put_literal(ctx, ch);
    }
    if (angle) {
        sbuf_putc(&ctx->out, '>');
    }
}

/* Write a destination that holds a tab or line break without them. Only such a rare
   destination pays for the copy, made so that a reference split by a break is seen. */
static void md_emit_url_without_breaks(md_ctx *ctx, const char *base, const Py_UCS4 *url, Py_ssize_t len) {
    Py_UCS4 *kept = PyMem_Malloc((size_t)len * sizeof(Py_UCS4));
    if (kept == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t count = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (url[index] >= 128 || !(MD_URL[url[index]] & MD_URL_BREAK)) {
            kept[count++] = url[index];
        }
    }
    md_emit_url(ctx, base, kept, count);
    PyMem_Free(kept);
}

/* Write a link/image title inside its `"..."` delimiters: a `"` would close the
   title early and a `\` would escape the next character, so both are backslashed, as
   is a `&` that would decode as a character reference. A `<` is escaped as prose
   escapes it: a reader that does not take the link reads the title as running text,
   where that `<` would open raw HTML. A line break is written as its numeric
   reference, which a title decodes (CommonMark 6.3): written raw, the next line could
   open a block (a `>` quote, a `#` heading) and end the paragraph mid-link. A cell's
   copy-out collapses a space run, so a space in one is a reference too (CommonMark 2.5). */
static void md_emit_title(md_ctx *ctx, const Py_UCS4 *title, Py_ssize_t len) {
    for (Py_ssize_t index = 0; index < len; index++) {
        TH_WORK_STEP();
        if (title[index] == '\n' || title[index] == '\r') {
            sbuf_puts(&ctx->out, title[index] == '\n' ? "&#10;" : "&#13;");
            continue;
        }
        if (ctx->in_cell && title[index] == ' ' && md_space_in_run(title, len, index)) {
            sbuf_puts(&ctx->out, "&#32;");
            continue;
        }
        int paren = ctx->dest_open && (title[index] == '(' || title[index] == ')');
        if (title[index] == '`' || title[index] == '[' || title[index] == ']' || title[index] == '"' ||
            title[index] == '\\' || paren ||
            ((title[index] == '<' || title[index] == '&') && md_escape_by_context(title, index, len))) {
            sbuf_putc(&ctx->out, '\\');
        }
        md_put_literal(ctx, title[index]);
    }
}

/* A "#fragment" href targets the same document. The caller only reaches here with
   a present, non-empty href (an empty attribute resolves to no href at all). */
static int md_href_internal(const Py_UCS4 *href) {
    return href[0] == '#';
}

/* An href that already carries a scheme ("https://", "mailto:") is absolute and
   takes no base-url prefix; the autolink shortcut also needs an absolute target. */
static int md_href_absolute(const Py_UCS4 *href, Py_ssize_t len) {
    for (Py_ssize_t index = 0; index < len; index++) {
        if (href[index] == ':') {
            return 1;
        }
        if (href[index] == '/' || href[index] == '#' || href[index] == '?') {
            return 0;
        }
    }
    return 0;
}

/* An autolink `<url>` takes its content literally and ends at the first `>`, so it
   holds only a URL free of spaces, angle brackets and control characters. */
static int md_href_autolinkable(const Py_UCS4 *href, Py_ssize_t len) {
    if (!is_ascii_alpha(href[0])) {
        return 0;
    }
    Py_ssize_t index = 1;
    while (index < len && (is_ascii_alpha(href[index]) || is_ascii_digit(href[index]) || href[index] == '+' ||
                           href[index] == '-' || href[index] == '.')) {
        index++;
    }
    if (index < 2 || index > 32 || index == len || href[index] != ':') {
        return 0;
    }
    for (index++; index < len; index++) {
        if (href[index] <= ' ' || href[index] == '<' || href[index] == '>' || href[index] == 0x7F ||
            href[index] == '|' || href[index] == '`') {
            return 0;
        }
    }
    return 1;
}

/* Record a reference-style target, returning its 1-based number. On allocation
   failure it sets ctx->failed and returns 0; the caller then renders inline. */
static Py_ssize_t md_add_reference(md_ctx *ctx, const Py_UCS4 *url, Py_ssize_t url_len, const Py_UCS4 *title,
                                   Py_ssize_t title_len) {
    if (ctx->ref_count == ctx->ref_cap) {
        size_t cap;
        size_t bytes;
        int grew =
            th_grow_cap((size_t)(ctx->ref_count + 1), (size_t)ctx->ref_cap, 8, sizeof(md_reference), &cap, &bytes);
        if (!grew) {         /* GCOVR_EXCL_BR_LINE: size overflow needs a length no allocation could hold */
            ctx->failed = 1; /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
            return 0;        /* GCOVR_EXCL_LINE: size-overflow path, unreachable from a test */
        }
        md_reference *grown = PyMem_Realloc(ctx->refs, bytes);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return 0;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        ctx->refs = grown;
        ctx->ref_cap = (Py_ssize_t)cap;
    }
    ctx->refs[ctx->ref_count].url = url;
    ctx->refs[ctx->ref_count].url_len = url_len;
    ctx->refs[ctx->ref_count].title = title;
    ctx->refs[ctx->ref_count].title_len = title_len;
    return ++ctx->ref_count;
}

/* The tree builder reopens an unclosed formatting element in every block after it, and each copy repeats the attributes
   the source spelled once. Rendered text funds the budget a copy's attributes spend, so the output cannot grow with the
   block count; a copy the budget does not cover keeps its text and drops the link or language. */
static int md_clone_pays(md_ctx *ctx, const th_node *node, Py_ssize_t len) {
    if (!(node->tag_flags & TH_ELEM_IMPLIED)) {
        ctx->clone_budget += len;
        return 1;
    }
    if (len > ctx->clone_budget) {
        return 0;
    }
    ctx->clone_budget -= len;
    return 1;
}

static void md_enter_link(md_ctx *ctx, th_node *node) {
    const md_opts *opt = ctx->opt;
    Py_ssize_t href_len;
    const Py_UCS4 *href = md_attr(ctx->tree, node, "href", &href_len);
    if (href == NULL && th_node_attr_find(ctx->tree, node, "href", 4) >= 0) {
        /* an empty href links to the document itself (WHATWG 4.6.2); only a missing one
           leaves a placeholder */
        static const Py_UCS4 empty_href[1] = {0};
        href = empty_href;
    }
    int ignored = href == NULL || opt->ignore_links || (opt->skip_internal_links && md_href_internal(href));
    if (ctx->in_cell && !ignored && md_attr_has_space_run(href, href_len) && opt->link_style != TH_MD_LINK_REFERENCE &&
        !opt->link_title && (*opt->base_url == '\0' || md_href_absolute(href, href_len) || md_href_internal(href))) {
        Py_ssize_t len;
        Py_UCS4 *opening = th_node_markdown_open_tag(ctx->tree, node, TH_MARKDOWN_HTML_CELL, &ctx->clone_budget, &len);
        if (opening == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        md_before_visible(ctx);
        md_put_html_run(ctx, opening, len, 1);
        PyMem_Free(opening);
        ctx->line_has_content = 1;
        if (md_push(ctx, node, MD_WALK_INLINE, MD_LEAVE_RAW_LINK) == NULL) { /* GCOVR_EXCL_BR_LINE */
            return; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        ctx->inline_only++;
        return;
    }
    /* wrap_links off keeps the whole [text](url) construct on one line */
    if (!opt->wrap_links) {
        ctx->no_wrap++;
    }
    Py_ssize_t title_len;
    const Py_UCS4 *title = md_attr(ctx->tree, node, "title", &title_len);
    /* a link cannot hold a link (CommonMark 6.3): a reader takes the inner one alone and reads the outer
       destination and title as text, where a `<` opens raw HTML, so inside link text an `a` is a placeholder too */
    if (ignored || ctx->link != NULL || !md_clone_pays(ctx, node, href_len + title_len)) {
        md_push(ctx, node, MD_WALK_INLINE, opt->wrap_links ? MD_LEAVE_NONE : MD_LEAVE_NO_WRAP);
        return;
    }
    int relative = *opt->base_url != '\0' && !md_href_absolute(href, href_len) && !md_href_internal(href);
    /* an autolink takes a backslash literally, so where a result left a link destination open, whose `)` its own would
       end, the link is written inline with its parentheses escaped */
    int closes = 0;
    for (Py_ssize_t index = 0; !closes && index < href_len; index++) {
        closes = href[index] == ')';
    }
    closes = closes && md_link_destination_open(ctx);
    if (opt->autolink && title == NULL && !relative && !closes && md_href_autolinkable(href, href_len)) {
        /* the bare-URL shortcut <url> applies when the visible text is the href */
        Py_ssize_t text_len;
        Py_UCS4 *text = th_node_text(ctx->tree, node, &text_len);
        int matches = 0;
        if (text == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        } else if (text_len == href_len && memcmp(text, href, (size_t)href_len * sizeof(Py_UCS4)) == 0) {
            matches = 1;
        }
        PyMem_Free(text);
        if (matches) {
            md_before_visible(ctx);
            sbuf_putc(&ctx->out, '<');
            sbuf_put_run(&ctx->out, href, href_len);
            sbuf_putc(&ctx->out, '>');
            ctx->line_has_content = 1;
            if (!opt->wrap_links) {
                ctx->no_wrap--;
            }
            return;
        }
    }
    md_frame *frame = md_push(ctx, node, MD_WALK_INLINE, MD_LEAVE_LINK);
    if (frame == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    frame->link.href = href;
    frame->link.href_len = href_len;
    frame->link.title = title;
    frame->link.title_len = title_len;
    frame->link.relative = relative;
    /* the opening bracket waits for the first visible character, as an emphasis
       marker does, so a leading inner space lands before it: `x<a> t</a>` gives
       `x [t](...)` */
    frame->marker = md_push_marker(ctx, "[");
    ctx->inline_only++;
    ctx->link = node;
}

static void md_leave_link(md_ctx *ctx, md_frame *frame) {
    const md_opts *opt = ctx->opt;
    ctx->inline_only--;
    ctx->link = NULL;
    if (frame->marker >= 0 && !ctx->markers[frame->marker].emitted) { /* GCOVR_EXCL_BR_LINE: -1 only on failure */
        md_before_visible(ctx); /* link text with nothing visible still gets its brackets */
    }
    md_pop_marker(ctx, frame->marker);
    const Py_UCS4 *href = frame->link.href;
    Py_ssize_t href_len = frame->link.href_len;
    const Py_UCS4 *title = frame->link.title;
    Py_ssize_t title_len = frame->link.title_len;
    if (title == NULL && opt->link_title) {
        title = href;
        title_len = href_len;
    }
    if (opt->link_style == TH_MD_LINK_REFERENCE) {
        Py_ssize_t number = md_add_reference(ctx, href, href_len, title, title_len);
        if (!ctx->failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            sbuf_puts(&ctx->out, "][");
            md_put_decimal(&ctx->out, number);
            sbuf_putc(&ctx->out, ']');
        }
    } else {
        ctx->dest_open = md_link_destination_open(ctx);
        sbuf_puts(&ctx->out, "](");
        md_emit_url(ctx, frame->link.relative ? opt->base_url : "", href, href_len);
        if (title != NULL) {
            sbuf_puts(&ctx->out, " \"");
            md_emit_title(ctx, title, title_len);
            sbuf_putc(&ctx->out, '"');
        }
        sbuf_putc(&ctx->out, ')');
        ctx->dest_open = 0;
    }
    if (!opt->wrap_links) {
        ctx->no_wrap--;
    }
}

/* Text and attribute CRs are already escaped as &#13;, so a raw HTML run only has line feeds to encode. */
static void md_put_html_run(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t len, int encode_lf) {
    Py_ssize_t run = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        if (encode_lf && text[index] == '\n') {
            md_put_run(ctx, text + run, index - run);
            sbuf_puts(&ctx->out, "&#10;");
            run = index + 1;
        }
    }
    md_put_run(ctx, text + run, len - run);
}

/* Pass a node's outer HTML through on one line (the image/table/list escape hatch). */
static void md_emit_raw_html(md_ctx *ctx, th_node *node) {
    sbuf cell_open = {0};
    sbuf cell_close = {0};
    /* a reader takes an HTML block verbatim, so the runs open around a block reach its text only as tags inside it,
       while an image sits in the inline content those runs already enclose */
    if (node->atom != TH_TAG_IMG) {
        /* every cell takes the whole wrap, so past the depth where runs span blocks as raw HTML it holds only the
           outermost run of each kind, or the output grows with the nesting depth times the cell count */
        Py_ssize_t nested[MD_HTML_STRIKE + 1] = {0};
        for (Py_ssize_t index = ctx->marker_base; index < ctx->marker_count; index++) {
            uint8_t marker_html = ctx->markers[index].html;
            if (marker_html != MD_HTML_NONE && (nested[marker_html]++ == 0 || !ctx->deep_block_span)) {
                sbuf_puts(&cell_open, MD_HTML_TAGS[marker_html - 1][0]);
            }
        }
        for (Py_ssize_t index = ctx->marker_count; index > ctx->marker_base; index--) {
            uint8_t marker_html = ctx->markers[index - 1].html;
            if (marker_html != MD_HTML_NONE && (--nested[marker_html] == 0 || !ctx->deep_block_span)) {
                sbuf_puts(&cell_close, MD_HTML_TAGS[marker_html - 1][1]);
            }
        }
    }
    if (cell_open.failed || cell_close.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        ctx->out.failed = 1;                     /* GCOVR_EXCL_LINE: allocation failure */
        PyMem_Free(cell_open.data);              /* GCOVR_EXCL_LINE: allocation failure */
        PyMem_Free(cell_close.data);             /* GCOVR_EXCL_LINE: allocation failure */
        return;                                  /* GCOVR_EXCL_LINE: allocation failure */
    }
    const th_cell_wrap wrap = {cell_open.data, cell_open.len, cell_close.data, cell_close.len};
    th_markdown_html context =
        ctx->in_cell || node->atom == TH_TAG_TABLE ? TH_MARKDOWN_HTML_CELL : TH_MARKDOWN_HTML_BLOCK;
    Py_ssize_t len;
    Py_UCS4 *html =
        cell_open.len > 0
            ? th_node_markdown_wrapped_html(ctx->tree, node, context, &wrap, &ctx->clone_budget, &len)
            : th_node_markdown_html(ctx->tree, node, ctx->in_cell ? TH_MARKDOWN_HTML_CELL : TH_MARKDOWN_HTML_BLOCK,
                                    &ctx->clone_budget, &len);
    PyMem_Free(cell_open.data);
    PyMem_Free(cell_close.data);
    if (html == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    md_put_html_run(ctx, html, len, 1);
    if (node->atom != TH_TAG_IMG) {
        ctx->interrupt_blank = 1;
    }
    ctx->line_has_content = 1;
    PyMem_Free(html);
}

/* The length of a bare `<tbody>`/`</tbody>` tag at the head of text, or 0 for
   anything else. One with attributes is not bare and keeps its markup. */
static Py_ssize_t md_tbody_tag(const Py_UCS4 *text, Py_ssize_t len) {
    static const char *const tags[] = {"<tbody>", "</tbody>"};
    for (size_t which = 0; which < sizeof(tags) / sizeof(tags[0]); which++) {
        Py_ssize_t tag_len = (Py_ssize_t)strlen(tags[which]);
        if (len < tag_len) {
            continue;
        }
        Py_ssize_t index = 0;
        while (index < tag_len && text[index] == (Py_UCS4)(unsigned char)tags[which][index]) {
            index++;
        }
        if (index == tag_len) {
            return tag_len;
        }
    }
    return 0;
}

/* The length of the tag at the head of text, which starts at its `<`. Text never holds a bare `<` and an attribute
   value never holds a `>`, since the serializer writes them as `&lt;` and `&gt;`; inline HTML has no comment, raw text
   or processing instruction, which would. The one `<!` left is a CDATA section, and it holds no `>`: one that does is
   written as escaped text. */
static Py_ssize_t md_markup_length(const Py_UCS4 *text, Py_ssize_t len) {
    for (Py_ssize_t index = 1; index < len; index++) { /* GCOVR_EXCL_BR_LINE */
        if (text[index] == '>') {
            return index + 1;
        }
    }
    return len; /* GCOVR_EXCL_LINE */
}

/* Write a block a pipe-table cell cannot hold -- a nested table or list -- as its
   source HTML, which is inline content and so legal in a cell (and renders as the
   real thing wherever embedded HTML is allowed). The `<tbody>` the parser inserts
   around every row group is dropped on the way out: it reparses back in and only
   widens the column. The text between the tags is still read as inline Markdown,
   unlike inside a raw HTML block, so it is escaped as running text is. The caller's
   whitespace collapse puts the rest on one line. */
static void md_emit_cell_html(md_ctx *ctx, th_node *node) {
    Py_ssize_t len;
    Py_UCS4 *html = th_node_markdown_html(ctx->tree, node, TH_MARKDOWN_HTML_INLINE, &ctx->clone_budget, &len);
    if (html == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    md_before_visible(ctx);
    Py_ssize_t start = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 ch = html[index];
        if (ch == '<') {
            Py_ssize_t tag = md_tbody_tag(&html[index], len - index);
            if (tag > 0) {
                md_put_html_run(ctx, &html[start], index - start, 0);
                index += tag - 1;
                start = index + 1;
            } else {
                Py_ssize_t markup = md_markup_length(&html[index], len - index);
                md_put_html_run(ctx, &html[start], index - start, 0);
                /* Cell whitespace collapse must not change an attribute value. */
                md_put_html_run(ctx, &html[index], markup, html[index + 1] != '!');
                index += markup - 1;
                start = index + 1;
            }
        } else if (ch < 0x80 && (MD_ASCII[ch] & ctx->escape_mask)) {
            md_put_html_run(ctx, &html[start], index - start, 0);
            sbuf_putc(&ctx->out, '\\');
            start = index;
        }
    }
    md_put_html_run(ctx, &html[start], len - start, 0);
    ctx->line_has_content = 1;
    PyMem_Free(html);
}

/* GFM pipe cells cannot hold nested block markup. */
static int md_is_cell_block(uint16_t atom) {
    return atom == TH_TAG_TABLE || atom == TH_TAG_UL || atom == TH_TAG_OL || atom == TH_TAG_MENU;
}

/* Only runs that started inside the outermost quote split at its block boundaries. Link text stays on one line. */
static void md_cell_quote_boundary(md_ctx *ctx) {
    if (ctx->cell_quote_base >= 0 && !ctx->inline_only) {
        md_suspend_markers(ctx, Py_MAX(ctx->marker_base, ctx->cell_quote_base));
    }
}

/* Collapsed block boundaries need spaces to keep adjacent words apart. */
static int md_is_cell_scaffold(uint16_t atom) {
    switch (atom) {
    case TH_TAG_TABLE:
    case TH_TAG_THEAD:
    case TH_TAG_TBODY:
    case TH_TAG_TFOOT:
    case TH_TAG_TR:
    case TH_TAG_TD:
    case TH_TAG_TH:
    case TH_TAG_UL:
    case TH_TAG_OL:
    case TH_TAG_MENU:
    case TH_TAG_LI:
        return 1;
    default:
        return 0;
    }
}

static Py_ssize_t md_list_number_attr(md_ctx *ctx, th_node *node, const char *name, Py_ssize_t fallback);

/* Flatten a block a pipe cell cannot hold into the cell's inline flow. A list numbers
   its own items; a table starts over unnumbered; any other scaffold keeps numbering
   for the list it sits in, which owner names (-1 for none). */
static void md_enter_cell_flat(md_ctx *ctx, th_node *node, Py_ssize_t owner) {
    md_frame *frame = md_push(ctx, node, MD_WALK_CELL_FLAT, MD_LEAVE_NONE);
    if (frame == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    frame->flat.owner = owner;
    if (node->atom == TH_TAG_TABLE) {
        frame->flat.owner = -1;
    } else if (node->atom == TH_TAG_UL || node->atom == TH_TAG_OL || node->atom == TH_TAG_MENU) {
        frame->flat.owner = ctx->frame_count - 1;
        frame->flat.ordered = node->atom == TH_TAG_OL;
        frame->flat.number = frame->flat.ordered ? md_list_number_attr(ctx, node, "start", 1) : 1;
    }
}

static void md_render_inline(md_ctx *ctx, th_node *node);
static int md_render_whitespace(md_ctx *ctx, th_node *node, int inherited);

static void md_cell_flat_child(md_ctx *ctx, Py_ssize_t owner, th_node *child) {
    if (child->type != TH_NODE_ELEMENT || child->ns != TH_NS_HTML || !md_is_cell_scaffold(child->atom)) {
        md_render_inline(ctx, child);
        return;
    }
    ctx->space_pending = 1;
    if (child->atom != TH_TAG_LI) {
        md_enter_cell_flat(ctx, child, owner);
        return;
    }
    /* Pipe rows cannot wrap, and every item has just opened a separator. */
    if (!ctx->drop_space) {
        sbuf_putc(&ctx->out, ' ');
    }
    ctx->space_pending = 0;
    ctx->drop_space = 0;
    ctx->pending_word = 0;
    md_emit_pending(ctx);
    if (owner >= 0 && ctx->frames[owner].flat.ordered) {
        md_frame *list = &ctx->frames[owner];
        list->flat.number = md_list_number_attr(ctx, child, "value", list->flat.number);
        md_put_decimal(&ctx->out, list->flat.number);
        sbuf_puts(&ctx->out, ". ");
        if (list->flat.number < PY_SSIZE_T_MAX) {
            list->flat.number++;
        }
    } else {
        if (ctx->pending != NULL) {
            sbuf_putc(&ctx->out, '\\');
        }
        sbuf_puts(&ctx->out, "* ");
    }
    ctx->line_has_content = 1;
    md_enter_cell_flat(ctx, child, -1);
}

/* Write an image's alt text, falling back to the configured default. Inside the
   `![...]` description a bracket, backslash or backtick is escaped the same way
   link text escapes them: an unescaped `]` would close the description early, and
   a backtick pairs with a later one into a code span, which CommonMark 6.3 reads
   before the image brackets. The description is inline content whose plain text
   becomes the alt (CommonMark 6.4), so an emphasis delimiter, or a `<` or `&` that
   would open raw HTML or a character reference, is escaped as prose escapes it, and
   a line break, which could open a block on the next line, is written as its numeric
   reference (6.5). The alt-only image mode writes no description: there the alt
   text is prose (md_emit_image). */
static void md_emit_alt(md_ctx *ctx, const Py_UCS4 *alt, Py_ssize_t alt_len) {
    if (alt != NULL) {
        for (Py_ssize_t index = 0; index < alt_len; index++) {
            Py_UCS4 ch = alt[index];
            uint8_t kind = ch < 0x80 ? MD_ASCII[ch] : 0;
            if (kind != 0) { /* a character in no class needs no escape */
                if (ch == '\n' || ch == '\r') {
                    sbuf_puts(&ctx->out, ch == '\n' ? "&#10;" : "&#13;");
                    continue;
                }
                if (ch == '[' || ch == ']' || ch == '\\' || ch == '`' || (kind & ctx->escape_mask) ||
                    ((kind & MD_CH_CONTEXT) && ctx->escape_prose && md_escape_by_context(alt, index, alt_len))) {
                    sbuf_putc(&ctx->out, '\\');
                }
            }
            md_put_literal(ctx, ch);
        }
    } else {
        md_puts8(&ctx->out, ctx->opt->default_image_alt);
    }
    ctx->line_has_content = 1;
}

static void md_emit_html_attribute(sbuf *out, const Py_UCS4 *value, Py_ssize_t len, int in_cell) {
    for (Py_ssize_t index = 0; index < len; index++) {
        switch (value[index]) {
        case '&':
            sbuf_puts(out, "&amp;");
            break;
        case '<':
            sbuf_puts(out, "&lt;");
            break;
        case '"':
            sbuf_puts(out, "&quot;");
            break;
        case '\n':
            sbuf_puts(out, "&#10;");
            break;
        case '\r':
            sbuf_puts(out, "&#13;");
            break;
        case '\t':
            sbuf_puts(out, "&#9;");
            break;
        case '\f':
            sbuf_puts(out, "&#12;");
            break;
        case '|':
            /* the row splits into cells before the raw HTML is parsed, and that split drops the backslash */
            sbuf_puts(out, in_cell ? "\\|" : "|");
            break;
        case ' ':
            if (in_cell) {
                sbuf_puts(out, "&#32;");
            } else {
                sbuf_putc(out, ' ');
            }
            break;
        default:
            sbuf_putc(out, value[index]);
            break;
        }
    }
}

static int md_attr_has_space_run(const Py_UCS4 *value, Py_ssize_t len) {
    for (Py_ssize_t index = 1; index < len; index++) {
        if (value[index - 1] == ' ' && value[index] == ' ') {
            return 1;
        }
    }
    return 0;
}

/* Alt text the prose writer would copy unchanged is written as one run. A digit only
   matters as the first character, where it may start a line-numbered list item. */
static int md_alt_is_plain(const md_ctx *ctx, const Py_UCS4 *alt, Py_ssize_t alt_len) {
    if (is_ascii_digit(alt[0]) || ctx->opt->transliterate || ctx->opt->wrap_width > 0 || ctx->amp_open ||
        ctx->line_number_start > 0) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < alt_len; index++) {
        if (alt[index] >= 0x80 || MD_ASCII[alt[index]] != 0) {
            return 0;
        }
    }
    return 1;
}

static void md_emit_image(md_ctx *ctx, th_node *node) {
    const md_opts *opt = ctx->opt;
    if (opt->image_mode == TH_MD_IMAGE_IGNORE) {
        return;
    }
    Py_ssize_t alt_len;
    const Py_UCS4 *alt = md_attr(ctx->tree, node, "alt", &alt_len);
    if (opt->image_mode == TH_MD_IMAGE_ALT && (alt != NULL ? alt_len == 0 : *opt->default_image_alt == '\0')) {
        return; /* no alt text to write, so nothing visible follows: a pending run must not open for it */
    }
    if (opt->image_mode == TH_MD_IMAGE_ALT && alt != NULL) {
        /* with no brackets around it the alt text joins the prose, and a reader parses it as it does any text */
        if (md_alt_is_plain(ctx, alt, alt_len)) {
            md_before_visible(ctx);
            md_put_run(ctx, alt, alt_len);
            ctx->line_has_content = 1;
            ctx->clone_budget += alt_len;
            ctx->tags_left += alt_len;
        } else {
            md_emit_text(ctx, node, alt, alt_len);
        }
        return;
    }
    md_before_visible(ctx);
    if (opt->image_mode == TH_MD_IMAGE_HTML) {
        md_emit_raw_html(ctx, node);
        return;
    }
    if (opt->image_mode == TH_MD_IMAGE_ALT) {
        md_emit_alt(ctx, NULL, 0); /* no alt text: the configured default */
        return;
    }
    Py_ssize_t src_len;
    const Py_UCS4 *src = md_attr(ctx->tree, node, "src", &src_len);
    Py_ssize_t title_len;
    const Py_UCS4 *title = md_attr(ctx->tree, node, "title", &title_len);
    int use_html = ctx->in_cell && (md_attr_has_space_run(alt, alt_len) || md_attr_has_space_run(src, src_len) ||
                                    md_attr_has_space_run(title, title_len));
    if (src != NULL) {
        for (Py_ssize_t index = 0; index < src_len; index++) {
            if (src[index] == '\n' || src[index] == '\r' || src[index] == '\t' || src[index] == '\f') {
                use_html = 1;
                break;
            }
        }
    }
    if (use_html) {
        sbuf_puts(&ctx->out, "<img src=\"");
        if (src != NULL) {
            md_emit_html_attribute(&ctx->out, src, src_len, ctx->in_cell);
        }
        sbuf_puts(&ctx->out, "\" alt=\"");
        if (alt != NULL) {
            md_emit_html_attribute(&ctx->out, alt, alt_len, ctx->in_cell);
        }
        if (title != NULL) {
            sbuf_puts(&ctx->out, "\" title=\"");
            md_emit_html_attribute(&ctx->out, title, title_len, ctx->in_cell);
        }
        sbuf_puts(&ctx->out, "\">");
        ctx->line_has_content = 1;
        return;
    }
    ctx->dest_open = md_link_destination_open(ctx);
    sbuf_puts(&ctx->out, "![");
    md_emit_alt(ctx, alt, alt_len);
    sbuf_puts(&ctx->out, "](");
    if (src != NULL) {
        int relative = *opt->base_url != '\0' && !md_href_absolute(src, src_len) && !md_href_internal(src);
        md_emit_url(ctx, relative ? opt->base_url : "", src, src_len);
    } else {
        sbuf_puts(&ctx->out, "<>"); /* a missing src is an empty destination */
    }
    if (title != NULL) {
        sbuf_puts(&ctx->out, " \"");
        md_emit_title(ctx, title, title_len);
        sbuf_putc(&ctx->out, '"');
    }
    sbuf_putc(&ctx->out, ')');
    ctx->dest_open = 0;
    ctx->line_has_content = 1;
}

static int md_is_code_span(uint16_t atom) {
    return atom == TH_TAG_CODE || atom == TH_TAG_KBD || atom == TH_TAG_SAMP;
}

/* Whether a code span writes anything for an element: the text md_emit_code_span would
   collect, even spaces alone; block marks a code block written inline, whose last line
   ending draws nothing. */
static int md_code_writes_text(md_ctx *ctx, th_node *node, int block) {
    sbuf content = {0};
    md_collect_code_text(ctx->tree, node, &content, block ? '\n' : ' ');
    Py_ssize_t len = md_code_newlines(content.data, content.len);
    int writes = len > (block && len > 0 && content.data[len - 1] == '\n');
    ctx->out.failed |= content.failed; /* a failed probe reads as empty, which would pick the wrong lead */
    PyMem_Free(content.data);
    return writes;
}

/* Whether an element renders as a Markdown link, whose text cannot hold a block: the
   cases md_enter_link leaves as a placeholder are not. Inside link text every other
   link is a placeholder too, which the callers decide from md_ctx.link. */
static int md_is_link(md_ctx *ctx, th_node *node) {
    if (node->ns != TH_NS_HTML || node->atom != TH_TAG_A || ctx->opt->ignore_links ||
        md_tag_filtered(ctx->opt, TH_TAG_A) || th_node_attr_find(ctx->tree, node, "href", 4) < 0) {
        return 0;
    }
    Py_ssize_t href_len;
    const Py_UCS4 *href = md_attr(ctx->tree, node, "href", &href_len);
    return !(ctx->opt->skip_internal_links && href != NULL && md_href_internal(href));
}

/* Whether a <br> sits at the end of its block, where a hard break does nothing
   (CommonMark 6.7): no visible content follows it before a block boundary. The scan
   walks forward in document order: non-space text, an image, a quote or a code span
   with text is visible content, and a block ends the run; another break, or an inline
   element holding none of these (an empty link draws nothing either), is looked
   through, as is nothing when a converter could write anything. Climbing out of an
   inline wrapper reaches the block that encloses the break. A tree need not have one:
   a fragment, a shadow root and a detached inline element have no block above their
   content, and an XML document has none at all, its elements carrying no HTML atom.
   There the climb runs past the parentless root, where the output ends and the run
   with it.

   The scan starts after node, in link (NULL outside link text). Given a target, it also
   stops, with -1, when it starts at target or steps over it in target_link: from there
   on it is the scan that starts after target, so the two end alike. */
static inline int md_br_scan(md_ctx *ctx, th_node *node, th_node *link, th_node *target, th_node *target_link,
                             Py_ssize_t *steps) {
    th_node *cursor = node;
    th_node *next = node->next_sibling;
    th_node *omitted_link = NULL;
    for (;;) {
        TH_WORK_STEP();
        (*steps)++;
        if (cursor == target && next == cursor->next_sibling) {
            if (link == target_link) {
                return -1;
            }
            /* The renderer can omit a cloned link. Follow the target's block boundaries
               until both scans leave that link and the cached answer applies again. */
            if (target_link != NULL) {
                return 0;
            }
            omitted_link = link;
            link = target_link;
        }
        while (next == NULL) {
            cursor = cursor->parent;
            if (cursor == NULL ||
                (link == NULL && is_md_block(cursor->ns == TH_NS_HTML ? cursor->atom : TH_TAG_UNKNOWN))) {
                return 1;
            }
            if (cursor == omitted_link) {
                return -1;
            }
            if (cursor == link) {
                link = NULL;
            }
            next = cursor->next_sibling;
        }
        cursor = next;
        next = cursor->next_sibling;
        if (cursor->type == TH_NODE_TEXT) {
            const Py_UCS4 *text = need_text(ctx->tree, cursor);
            if (text == NULL && cursor->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                return 0;                               /* GCOVR_EXCL_LINE: the walk reports the failure */
            }
            for (Py_ssize_t index = 0; index < cursor->text_len; index++) {
                if (!is_space(text[index])) {
                    return 0;
                }
            }
        } else if (cursor->type == TH_NODE_ELEMENT && !is_md_skipped(cursor)) {
            uint16_t atom = cursor->ns == TH_NS_HTML ? cursor->atom : TH_TAG_UNKNOWN;
            if (link == NULL && is_md_block(atom)) {
                return 1;
            }
            if (ctx->opt->converters != NULL || atom == TH_TAG_IMG || atom == TH_TAG_Q) {
                return 0;
            }
            /* link text writes a code block as a code span (md_render_inline_tag) */
            if (md_is_code_span(atom) || (link != NULL && atom == TH_TAG_PRE)) {
                if (md_code_writes_text(ctx, cursor, atom == TH_TAG_PRE)) {
                    return 0; /* a code span writes its text, blocks and all */
                }
            } else if (cursor->first_child != NULL) {
                link = link == NULL && md_is_link(ctx, cursor) ? cursor : link;
                next = cursor->first_child;
            }
        }
    }
}

/* md_br_scan with a memo, so that a run of breaks costs its length and not the square of
   it. The scan for one break steps over the breaks after it on the way to whatever
   decides them all, so going over the last scan again from where it started meets a
   later break of the run at once and hands it the same answer, however the run is laid
   out and whichever of its breaks are asked about. Only a node the last scan never
   stepped over is scanned for afresh. A scan that stays short is cheaper than its
   replay, so the memo is kept only after a scan walks past MD_BR_MEMO_STEPS nodes. */
#define MD_BR_MEMO_STEPS 8

static int md_br_trailing(md_ctx *ctx, th_node *node) {
    /* link text flattens its blocks onto its line (md_render_inline_tag), so inside a
       link a block ends nothing; link holds the link the scan is in */
    th_node *link = ctx->inline_only > 0 ? ctx->link : NULL;
    Py_ssize_t steps = 0;
    if (ctx->opt->converters != NULL) {
        /* a converter can edit the tree, so no node is kept across one; with converters
           a scan ends at the next element anyway */
        return md_br_scan(ctx, node, link, NULL, NULL, &steps);
    }
    if (ctx->br_from != NULL && md_br_scan(ctx, ctx->br_from, ctx->br_link, node, link, &steps) < 0) {
        ctx->br_from = node;
        ctx->br_link = link;
        return ctx->br_trailing;
    }
    steps = 0;
    ctx->br_trailing = md_br_scan(ctx, node, link, NULL, NULL, &steps);
    ctx->br_from = steps > MD_BR_MEMO_STEPS ? node : NULL;
    ctx->br_link = link;
    return ctx->br_trailing;
}

/* Whether a heading flattened into link text or a cell holds a node, however deep in the heading's blocks, which
   flatten with it. The climb ends at the cell, past which no heading flattens into it, and outside a cell at the
   link; a table or list a cell writes as HTML writes its breaks with it and never asks. */
static int md_in_heading_element(const md_ctx *ctx, th_node *node) {
    /* GCOVR_EXCL_BR_START: the climb meets the cell or the link before the root */
    for (th_node *block = node->parent; block != NULL; block = block->parent) {
        /* GCOVR_EXCL_BR_STOP */
        TH_WORK_STEP();
        if (block->ns == TH_NS_HTML && block->atom >= TH_TAG_H1 && block->atom <= TH_TAG_H6) {
            return 1;
        }
        /* a cell is any td or th, as the table walk takes one */
        if (ctx->in_cell ? block->atom == TH_TAG_TD || block->atom == TH_TAG_TH : block == ctx->link) {
            return 0;
        }
    }
    return 0; /* GCOVR_EXCL_LINE: the climb meets the cell or the link before the root */
}

/* Render an element (or content node) by its tag, the common path shared by the
   plain walk and the google_doc CSS wrapper. Text is handled by the caller. */
static void md_render_inline_tag(md_ctx *ctx, th_node *node) {
    const md_opts *opt = ctx->opt;
    uint16_t atom = node->ns == TH_NS_HTML ? node->atom : TH_TAG_UNKNOWN;
    switch (atom) {
    case TH_TAG_STRONG:
    case TH_TAG_B:
        md_enter_emphasis(ctx, node, opt->keep_emphasis ? opt->strong : "", MD_HTML_STRONG);
        return;
    case TH_TAG_EM:
    case TH_TAG_I:
        md_enter_emphasis(ctx, node, opt->keep_emphasis ? opt->emphasis : "", MD_HTML_EM);
        return;
    case TH_TAG_DEL:
    case TH_TAG_S:
    case TH_TAG_STRIKE:
        if (!opt->keep_strikethrough) {
            return; /* hide struck-through content entirely */
        }
        /* the fallback keeps the element's own tag so the round-trip reaches the same element */
        md_enter_emphasis(ctx, node, opt->keep_emphasis ? opt->strikethrough : "",
                          atom == TH_TAG_DEL ? MD_HTML_DEL : (atom == TH_TAG_S ? MD_HTML_S : MD_HTML_STRIKE));
        return;
    case TH_TAG_SUB:
        md_enter_wrap(ctx, node, opt->sub);
        return;
    case TH_TAG_SUP:
        md_enter_wrap(ctx, node, opt->sup);
        return;
    case TH_TAG_Q:
        md_before_visible(ctx);
        md_puts8(&ctx->out, opt->quote_open);
        md_push(ctx, node, MD_WALK_INLINE, MD_LEAVE_QUOTE);
        return;
    case TH_TAG_CODE:
    case TH_TAG_KBD:
    case TH_TAG_SAMP:
        md_emit_code_span(ctx, node, 0);
        return;
    case TH_TAG_A:
        md_enter_link(ctx, node);
        return;
    case TH_TAG_IMG:
        md_emit_image(ctx, node);
        return;
    case TH_TAG_BR:
        if (ctx->in_heading || ((ctx->inline_only || ctx->in_cell) && md_in_heading_element(ctx, node))) {
            /* a hard break ends the line, but an ATX heading is one line and a
               setext heading joins its lines, so the break reads as a space; a heading
               flattened into link text or a cell keeps that reading */
            ctx->space_pending = 1;
            return;
        }
        if (ctx->in_cell) {
            /* a row is one line, so the markdown spellings of a break cannot be used
               here: their marker would survive the collapse to a row and the break
               itself would not. HTML's own break does work inside a cell. */
            if (opt->cell_blocks == TH_MD_CELL_HTML) {
                sbuf_puts(&ctx->out, "<br>");
                ctx->line_has_content = 1;
            } else {
                ctx->space_pending = 1;
            }
            return;
        }
        if (md_br_trailing(ctx, node)) {
            /* a hard break at the end of a block does nothing (CommonMark 6.7); emitting
               it would leave a line of spaces that reads as a blank line */
            return;
        }
        if (ctx->block_ended) {
            /* the break opens the block after an inner one: a tag written here would sit on that block's last
               line, and behind a closing code fence it keeps the fence from closing */
            md_write_break(ctx);
            return;
        }
        if (ctx->raw_emphasis && md_is_emphasis_node(node->parent)) {
            sbuf_puts(&ctx->out, "<br>");
            ctx->line_has_content = 1;
            return;
        }
        if (md_repeated_br_in_emphasis(ctx, node)) {
            sbuf_puts(&ctx->out, "<br>");
            ctx->line_has_content = 1;
            return;
        }
        for (Py_ssize_t index = ctx->marker_base; index < ctx->marker_count; index++) {
            md_marker *marker = &ctx->markers[index];
            if (!marker->emitted || marker->node == NULL) {
                continue;
            }
            /* a <q> with an empty quote_open opens the run and writes nothing, so the run may still end the output */
            if (marker->open_at + marker->open_len < ctx->out.len &&
                md_edge(ctx->out.data[marker->open_at + marker->open_len]) == MD_EDGE_SPACE) {
                sbuf_puts(&ctx->out, "<br>");
                ctx->line_has_content = 1;
                return;
            }
        }
        md_write_break(ctx);
        return;
    case TH_TAG_WBR:
        return;
    default:
        break;
    }
    if (is_md_skipped(node)) {
        return;
    }
    if (is_md_block(atom)) {
        if (!ctx->inline_only && !ctx->in_heading && !ctx->in_cell) {
            /* the content after the block belongs to a new block, so note where it ends */
            md_push(ctx, node, MD_WALK_NONE, MD_LEAVE_BLOCK_END);
            md_render_block(ctx, node);
            return;
        }
        if (ctx->in_cell && !ctx->inline_only && md_is_cell_block(atom)) {
            md_render_block(ctx, node); /* a nested table or list keeps its HTML or flattens item by item */
            return;
        }
        if (ctx->in_cell && opt->cell_blocks == TH_MD_CELL_TEXT && md_is_cell_block(atom)) {
            ctx->space_pending = 1;
            md_enter_cell_flat(ctx, node, -1);
            return;
        }
        /* inside link text, a heading or a table cell a block cannot open its own line (a
           blank line would split the CommonMark link, a heading is one line, and a GFM
           cell holds inline content, 4.10), so it flattens to inline; its boundary still
           reads as a space so adjacent words never fuse */
        md_cell_quote_boundary(ctx);
        ctx->space_pending = 1;
        if (atom == TH_TAG_PRE) {
            md_emit_code_span(ctx, node, 1); /* a code span is the inline form of a code block (CommonMark 6.1) */
            ctx->space_pending = 1;
            return;
        }
        if (ctx->in_cell && atom == TH_TAG_BLOCKQUOTE && ctx->cell_quote_base < 0) {
            ctx->cell_quote_base = ctx->marker_count;
            md_push(ctx, node, MD_WALK_INLINE, MD_LEAVE_CELL_QUOTE);
        } else {
            md_push(ctx, node, MD_WALK_INLINE, MD_LEAVE_SPACE);
        }
        return;
    }
    if (atom == TH_TAG_TR || atom == TH_TAG_TD || atom == TH_TAG_TH) {
        /* only a table flattened into a line reaches its rows here, and its cells must not fuse */
        ctx->space_pending = 1;
        md_push(ctx, node, MD_WALK_INLINE, MD_LEAVE_SPACE);
        return;
    }
    md_push(ctx, node, MD_WALK_INLINE, MD_LEAVE_NONE);
}

/* Render an element in google_doc mode: turn the inline-CSS styling a Google Docs
   export carries into Markdown. A font-weight/font-style/fixed-width font opens
   the matching marker (only on the transition the ancestor did not already set,
   so nested spans do not double the markup), and a line-through drops the text
   when hide_strikethrough is on. The markers are deferred like md_enter_wrap so a
   leading inner space lands outside and an empty span leaves nothing behind. */
static void md_render_google(md_ctx *ctx, th_node *node) {
    const md_opts *opt = ctx->opt;
    Py_ssize_t style_len;
    const Py_UCS4 *style = md_attr(ctx->tree, node, "style", &style_len);
    const Py_UCS4 *value;
    Py_ssize_t value_len;
    if (opt->hide_strikethrough && style != NULL &&
        md_css_prop(style, style_len, "text-decoration", &value, &value_len) &&
        md_ucs4_ieq(value, value_len, "line-through")) {
        return; /* the struck-through subtree is hidden entirely */
    }
    int outer_bold = ctx->g_bold, outer_italic = ctx->g_italic;
    int bold = outer_bold, italic = outer_italic, fixed = 0;
    if (style != NULL) {
        if (md_css_prop(style, style_len, "font-weight", &value, &value_len)) {
            bold = md_css_bold(value, value_len);
        }
        if (md_css_prop(style, style_len, "font-style", &value, &value_len)) {
            italic = md_ucs4_ieq(value, value_len, "italic");
        }
        if (md_css_prop(style, style_len, "font-family", &value, &value_len)) {
            fixed = md_css_fixed(value, value_len);
        }
    }
    md_frame *frame = md_push(ctx, NULL, MD_WALK_NONE, MD_LEAVE_GOOGLE);
    if (frame == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    frame->google.outer_bold = outer_bold;
    frame->google.outer_italic = outer_italic;
    frame->google.italic_marker = -1;
    if (italic && !outer_italic) {
        frame->google.italic_marker = md_push_marker(ctx, opt->emphasis);
    }
    if (bold && !outer_bold) {
        frame->marker = md_push_marker(ctx, opt->strong);
    }
    ctx->g_bold = bold;
    ctx->g_italic = italic;
    if (fixed) {
        /* a fixed-width run renders as an inline code span; its subtree is consumed
           as text, so a nested fixed span is never reached and needs no dedup */
        md_emit_code_span(ctx, node, 0);
    } else {
        md_render_inline_tag(ctx, node);
    }
}

static void md_leave_google(md_ctx *ctx, md_frame *frame) {
    ctx->g_bold = frame->google.outer_bold;
    ctx->g_italic = frame->google.outer_italic;
    const char *close = md_pop_marker(ctx, frame->marker);
    if (close != NULL) {
        md_put_close(ctx, close);
    }
    close = md_pop_marker(ctx, frame->google.italic_marker);
    if (close != NULL) {
        md_put_close(ctx, close);
    }
}

/* Render one node encountered in an inline run. A block element nested in inline
   flow (rare, e.g. a <div> inside a <span>) is laid out as its own block. */
static void md_render_inline(md_ctx *ctx, th_node *node) {
    if (node->type == TH_NODE_TEXT) {
        md_emit_text(ctx, node, need_text(ctx->tree, node), node->text_len);
        return;
    }
    if (node->type != TH_NODE_ELEMENT) {
        return;
    }
    if (md_apply_converter(ctx, node)) {
        return;
    }
    if (node->attr_count > 0 && md_render_whitespace(ctx, node, TH_WS_NORMAL)) {
        return;
    }
    uint16_t atom = node->ns == TH_NS_HTML ? node->atom : TH_TAG_UNKNOWN;
    if (md_tag_filtered(ctx->opt, atom) && !is_md_skipped(node)) {
        /* drop this tag's markup but keep its inline content (a skipped tag, e.g.
           <script>, still vanishes whole, so it falls through to the no-op below) */
        md_push(ctx, node, MD_WALK_INLINE, MD_LEAVE_NONE);
        return;
    }
    if (ctx->opt->google_doc) {
        /* a content node carries no style, so it passes through unstyled */
        md_render_google(ctx, node);
        return;
    }
    md_render_inline_tag(ctx, node);
}

/* A block that lays out as a plain paragraph run, as opposed to a list, blockquote,
   table, heading, rule or pre that frames its own lines. Its first paragraph rides
   the list marker, and a second such block makes the item loose. <p> is the explicit
   paragraph; <div> is the generic flow container browsers render the same way. */
static int md_is_paragraph_block(uint16_t atom) {
    return atom == TH_TAG_P || atom == TH_TAG_DIV;
}

/* What an element's content writes first, which decides whether it can ride a list
   marker's line, whether a list it starts can interrupt a paragraph, and whether an
   inline wrapper needs a run line of its own. */
enum md_lead {
    MD_LEAD_NOTHING = -1,
    MD_LEAD_BLOCK = 0,    /* a self-framing block */
    MD_LEAD_INLINE = 1,   /* inline content */
    MD_LEAD_IN_BLOCK = 2, /* a paragraph's content or an ATX heading, which opens its own line */
};

static TH_NOINLINE int md_task_checkbox(md_ctx *ctx, th_node *node) {
    if (ctx->opt->converters != NULL || ctx->opt->tag_filter != TH_MD_FILTER_NONE) {
        return 0;
    }
    Py_ssize_t length;
    const Py_UCS4 *type = md_attr(ctx->tree, node, "type", &length);
    if (type == NULL || !md_ucs4_ieq(type, length, "checkbox")) {
        return 0;
    }
    return th_node_attr_find(ctx->tree, node, "checked", 7) >= 0 ? 2 : 1;
}

/* A loose item needs its first block on the marker line even when a transparent
   container wraps it; otherwise CommonMark reads that block as code. The scan descends
   into such containers, into inline elements and into paragraphs, and climbs back out of
   one that leads with nothing: an inline element that writes nothing (an empty <em>, a
   link placeholder) does not count as content. A code span writes all its text, spaces
   and blocks included, on one line, so it leads inline once it holds any. */
static int md_leads_with_inline(md_ctx *ctx, th_node *root, int *task, int for_list_interrupt) {
    th_node *parent = root;
    th_node *child = root->first_child;
    th_node *paragraph = NULL; /* the outermost paragraph block the scan is inside */
    for (;;) {
        while (child == NULL) {
            if (parent == root) {
                return MD_LEAD_NOTHING;
            }
            paragraph = parent == paragraph ? NULL : paragraph;
            child = parent->next_sibling;
            parent = parent->parent;
        }
        if (child->type == TH_NODE_TEXT) {
            const Py_UCS4 *text = need_text(ctx->tree, child);
            if (text == NULL && child->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                return MD_LEAD_NOTHING;                /* GCOVR_EXCL_LINE: the walk reports the failure */
            }
            for (Py_ssize_t index = 0; index < child->text_len; index++) {
                if (!is_space(text[index])) {
                    /* leading visible text rides on the bullet line */
                    return paragraph != NULL ? MD_LEAD_IN_BLOCK : MD_LEAD_INLINE;
                }
            }
            child = child->next_sibling; /* whitespace-only: keep looking past it */
            continue;
        }
        if (child->type != TH_NODE_ELEMENT || is_md_skipped(child)) {
            child = child->next_sibling;
            continue;
        }
        uint16_t atom = child->ns == TH_NS_HTML ? child->atom : TH_TAG_UNKNOWN;
        if (atom == TH_TAG_INPUT && task != NULL && *task == 0 && (parent == root || parent == paragraph)) {
            int state = md_task_checkbox(ctx, child);
            *task = state == 0 ? -1 : state;
            child = child->next_sibling;
            continue;
        }
        if (md_is_code_span(atom)) {
            if (md_code_writes_text(ctx, child, 0)) {
                return paragraph != NULL ? MD_LEAD_IN_BLOCK : MD_LEAD_INLINE;
            }
            child = child->next_sibling;
            continue;
        }
        /* A trailing break writes nothing, so its empty item cannot interrupt a paragraph. */
        if (atom == TH_TAG_IMG || (atom == TH_TAG_BR && (!for_list_interrupt || !md_br_trailing(ctx, child))) ||
            atom == TH_TAG_Q || (atom == TH_TAG_A && th_node_attr_find(ctx->tree, child, "href", 4) >= 0)) {
            return paragraph != NULL ? MD_LEAD_IN_BLOCK : MD_LEAD_INLINE; /* it writes markup even with no text */
        }
        if (atom >= TH_TAG_H1 && atom <= TH_TAG_H6) {
            return ctx->opt->heading_style != TH_MD_HEADING_SETEXT || atom > TH_TAG_H2 ? MD_LEAD_IN_BLOCK
                                                                                       : MD_LEAD_BLOCK;
        }
        switch (atom) {
        case TH_TAG_BLOCKQUOTE:
        case TH_TAG_PRE:
        case TH_TAG_HR:
        case TH_TAG_UL:
        case TH_TAG_OL:
        case TH_TAG_MENU:
        case TH_TAG_TABLE:
            return MD_LEAD_BLOCK;
        default:
            if (paragraph == NULL && md_is_paragraph_block(atom)) {
                paragraph = child;
            }
            parent = child;
            child = child->first_child;
        }
    }
}

/* What an inline element writes first: an empty one writes something only when it is a
   break, an image, a quote or a link, and a code span leads inline once it holds text. */
static int md_element_lead(md_ctx *ctx, th_node *node, uint16_t atom) {
    if (atom == TH_TAG_A && th_node_attr_find(ctx->tree, node, "href", 4) >= 0) {
        return MD_LEAD_INLINE; /* the brackets are written even around nothing */
    }
    if (atom == TH_TAG_Q && ctx->opt->quote_open[0] != '\0' && !md_tag_filtered(ctx->opt, atom)) {
        return MD_LEAD_INLINE; /* the opening mark is written before whatever the quote holds, a block included */
    }
    if (md_is_code_span(atom)) {
        return md_code_writes_text(ctx, node, 0) ? MD_LEAD_INLINE : MD_LEAD_NOTHING;
    }
    if (node->first_child == NULL) {
        return atom == TH_TAG_BR || atom == TH_TAG_IMG || atom == TH_TAG_Q ? MD_LEAD_INLINE : MD_LEAD_NOTHING;
    }
    return md_leads_with_inline(ctx, node, NULL, 0);
}

/* What an inline child at a run start leads with, to decide whether it opens a run line:
   an inline element that writes nothing (an empty emphasis, a link placeholder) opens no
   run, and an inline wrapper whose first content sits in a block (a paragraph, a nested
   list, quote or table) has no inline run of its own; opening one would leave an empty
   line that reads as a blank line and splits the surrounding item, so the inner block
   opens its own line instead. Kept out of line so md_block_child keeps its shape on the
   common path. */
static TH_NOINLINE int md_run_lead(md_ctx *ctx, th_node *child, uint16_t atom) {
    if (ctx->opt->converters != NULL) {
        return MD_LEAD_INLINE;
    }
    return md_element_lead(ctx, child, atom);
}

/* Whether a list item lays out as more than one paragraph, so it renders as a
   CommonMark loose item (a blank line between its blocks): two runs of visible inline
   content split by a paragraph block, also when a div, a link or an emphasis wraps
   them, since a tight item writes its paragraphs on consecutive lines that read as one.
   Content after a nested list, quote or table needs the blank line too, or it
   continues that block lazily (CommonMark 5.1, 5.2) or as a row (GFM 4.10). A
   heading, rule or code block ends on its own line and does not force looseness, so a
   tight item can still carry one, and the scan never enters a self-framing block. */
static int md_item_is_loose(md_ctx *ctx, th_node *node) {
    if (node->first_child == NULL ||
        (node->first_child == node->last_child && node->first_child->type == TH_NODE_TEXT)) {
        return 0;
    }
    int units = 0;
    int in_run = 0;
    int absorbs = 0; /* the last block reads a following line as its own */
    th_node *parent = node;
    th_node *child = node->first_child;
    for (;;) {
        while (child == NULL) {
            if (parent == node) {
                return 0;
            }
            if (is_md_block(parent->ns == TH_NS_HTML ? parent->atom : TH_TAG_UNKNOWN)) {
                in_run = 0;
            }
            child = parent->next_sibling;
            parent = parent->parent;
        }
        int visible = 0;
        if (child->type == TH_NODE_TEXT) {
            /* inside a run more text only extends it, so only a run's first text is read */
            if (!in_run) {
                const Py_UCS4 *text = need_text(ctx->tree, child);
                if (text == NULL && child->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                    return 0;                              /* GCOVR_EXCL_LINE: the walk reports the failure */
                }
                for (Py_ssize_t index = 0; index < child->text_len && !visible; index++) {
                    visible = !is_space(text[index]);
                }
            }
        } else if (child->type == TH_NODE_ELEMENT && !is_md_skipped(child)) {
            uint16_t atom = child->ns == TH_NS_HTML ? child->atom : TH_TAG_UNKNOWN;
            if (is_md_block(atom)) {
                in_run = 0;
                switch (atom) {
                case TH_TAG_TABLE:
                    /* a table cannot interrupt the lazy paragraph a nested block leaves open, which would read its
                       rows as text (GFM 4.10) */
                    if (absorbs) {
                        return 1;
                    }
                    absorbs = 1;
                    child = child->next_sibling;
                    continue;
                case TH_TAG_UL:
                case TH_TAG_OL:
                case TH_TAG_MENU:
                case TH_TAG_BLOCKQUOTE:
                    absorbs = 1;
                    child = child->next_sibling;
                    continue;
                case TH_TAG_PRE:
                case TH_TAG_HR:
                case TH_TAG_H1:
                case TH_TAG_H2:
                case TH_TAG_H3:
                case TH_TAG_H4:
                case TH_TAG_H5:
                case TH_TAG_H6:
                    absorbs = 0;
                    child = child->next_sibling;
                    continue;
                default:
                    break;
                }
            }
            if (md_is_code_span(atom)) {
                /* a code span writes its breaks and blocks as spaces, so its text is read as it writes it */
                visible = !in_run && md_code_writes_text(ctx, child, 0);
            } else {
                /* an image, and a link even with no text, write markup of their own */
                visible =
                    atom == TH_TAG_IMG || (atom == TH_TAG_A && th_node_attr_find(ctx->tree, child, "href", 4) >= 0);
                if (!visible && child->first_child != NULL) {
                    parent = child;
                    child = child->first_child;
                    continue;
                }
            }
        }
        if (visible && !in_run) {
            if (++units > 1 || absorbs) {
                return 1;
            }
            in_run = 1;
        }
        child = child->next_sibling;
    }
}

/* Lay out one child of a block container: a block child opens its own block, and an
   inline child joins the paragraph-like run *in_run tracks, opening it on a fresh line
   unless it is whitespace alone. in_run may sit in the frame stack, so it is settled
   before anything is pushed. */
static inline void md_block_child(md_ctx *ctx, th_node *child, int *in_run) {
    uint16_t atom = TH_TAG_UNKNOWN;
    int block = 0;
    if (child->type == TH_NODE_ELEMENT) {
        atom = child->ns == TH_NS_HTML ? child->atom : TH_TAG_UNKNOWN;
        if (is_md_skipped(child)) {
            return;
        }
        block = is_md_block(atom);
    } else if (child->type == TH_NODE_CONTENT) {
        md_push(ctx, child, MD_WALK_BLOCK, MD_LEAVE_NONE);
        return;
    } else if (child->type != TH_NODE_TEXT) {
        return;
    }
    if (block) {
        *in_run = 0;
        md_render_block(ctx, child);
        return;
    }
    if (!*in_run) {
        if (atom == TH_TAG_BR && md_br_trailing(ctx, child)) {
            return; /* nothing visible follows, so the break does nothing (CommonMark 6.7) */
        }
        int only_ws = child->type == TH_NODE_TEXT;
        if (only_ws) {
            const Py_UCS4 *text = need_text(ctx->tree, child);
            if (text == NULL && child->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                ctx->out.failed = 1;                   /* GCOVR_EXCL_LINE: allocation failure */
                return;                                /* GCOVR_EXCL_LINE: allocation failure */
            }
            for (Py_ssize_t index = 0; index < child->text_len; index++) {
                if (!is_space(text[index])) {
                    only_ws = 0;
                    break;
                }
            }
        }
        if (only_ws) {
            return;
        }
        /* the element test keeps the scan off the common run that starts with text */
        if (child->type == TH_NODE_ELEMENT &&
            (child->first_child == NULL || child->first_child->type == TH_NODE_ELEMENT)) {
            int lead = md_run_lead(ctx, child, atom);
            if (lead != MD_LEAD_INLINE) {
                /* inline content after a wrapper that wrote anything continues the line it
                   ended on, or the block a closing inner block leaves owed */
                *in_run = lead != MD_LEAD_NOTHING;
                md_render_inline(ctx, child);
                return;
            }
        }
        md_start_line(ctx, ctx->tight ? 0 : 1);
        *in_run = 1;
    }
    md_render_inline(ctx, child);
}

static Py_UCS4 md_previous_list_marker(md_ctx *ctx);

/* Whether the output is link text or a heading outside a table cell, which hold one line of inline content: a block
   there flattens to inline, its edges reading as spaces (md_render_inline_tag), and so does a converter's result. A
   cell gets there its own way, as its rendering is put on one line once it is done (md_flatten_cell). */
static int md_on_line(const md_ctx *ctx) {
    return (ctx->inline_only || ctx->in_heading) && !ctx->in_cell;
}

/* Run the per-tag converter hook for an element: its children render into a
   standalone Markdown string for the converter to wrap. They render on the live ctx
   with a swapped-in buffer and a reset layout state, so the inner content carries
   no outer prefix, but the reference-link accumulator stays shared so a link inside
   the subtree still registers globally. Returns 1 when the element is handled (its
   built-in rendering replaced, or the walk aborted by an error that leaves
   ctx->failed and a Python exception set), 0 when no converter applies and the
   caller should render the element normally. */
static TH_NOINLINE int md_enter_converter(md_ctx *ctx, th_node *node) {
    PyObject *tag = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, node->text, node->text_len);
    if (tag == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *converter = PyDict_GetItemWithError(ctx->opt->converters, tag); /* borrowed */
    if (converter == NULL) {
        Py_DECREF(tag);
        if (PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: a str key never raises on lookup */
            ctx->failed = 1;    /* GCOVR_EXCL_LINE: unreachable hash-error path */
            return 1;           /* GCOVR_EXCL_LINE: unreachable hash-error path */
        }
        return 0;
    }
    if (ctx->label.start >= 0) {
        md_settle_label(ctx, MD_SETTLE_FORCE); /* the converter's result goes on with the line */
    }
    md_converting *saved = PyMem_Malloc(sizeof(md_converting));
    md_frame *frame = NULL;
    if (saved != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        /* link text, a heading and a cell hold no block, so there the content flattens as it does unconverted: a
           code block laid out here would put its fence mid-line, where it opens nothing and leaves the code raw */
        int flat = ctx->inline_only || ctx->in_heading || ctx->in_cell;
        frame = md_push(ctx, node, flat ? MD_WALK_INLINE : MD_WALK_BLOCK, MD_LEAVE_CONVERT);
    }
    if (frame == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(saved); /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_DECREF(tag);    /* GCOVR_EXCL_LINE: allocation-failure path */
        ctx->failed = 1;   /* GCOVR_EXCL_LINE: allocation-failure path */
        return 1;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    frame->convert = saved;
    *saved = (md_converting){
        .tag = tag,
        .converter = Py_NewRef(converter),
        .out = md_buffer_of(&ctx->out),
        .prefix = md_buffer_of(&ctx->prefix),
        .marker_base = ctx->marker_base,
        .line_start = ctx->line_start,
        .line_checked = ctx->line_checked,
        .started = ctx->started,
        .line_has_content = ctx->line_has_content,
        .line_number_start = ctx->line_number_start,
        .line_number_checked = ctx->line_number_checked,
        .break_start = ctx->break_start,
        .break_end = ctx->break_end,
        .space_pending = ctx->space_pending,
        .drop_space = ctx->drop_space,
        .pending_loose = ctx->pending_loose,
        .suppress_break = ctx->suppress_break,
        .interrupt_blank = ctx->interrupt_blank,
        .block_ended = ctx->block_ended,
        .item_marker = ctx->item_marker,
        .item_widen = ctx->item_widen,
        .item_line = ctx->item_line,
        .item_interrupts = ctx->item_interrupts,
        .item_after = ctx->item_after,
        .tight = ctx->tight,
        .list_depth = ctx->list_depth,
        .g_bold = ctx->g_bold,
        .g_italic = ctx->g_italic,
        .inline_only = ctx->inline_only,
        .deep_block_span = ctx->deep_block_span,
        .list_end_marker = ctx->list_end_marker,
        .list_end = ctx->list_end,
        .list_end_prefix = ctx->list_end_prefix,
        .list_over = ctx->list_over,
        .table_end = ctx->table_end,
        .code_span_base = ctx->code_span_base,
        .code_span_count = ctx->code_span_count,
        .html_head = ctx->html_head,
        .html_mark = ctx->html_mark,
        .html_tail = ctx->html_tail,
        .lead_scan = ctx->lead_scan,
        .fence_read_to = ctx->fence_read_to,
        .fence_read = ctx->fence_read,
        .lead_in = ctx->lead_in,
        .lead_bracket = ctx->lead_bracket,
        .result_end = ctx->result_end,
        .code_open = ctx->code_open,
        .code_raw = ctx->code_raw,
        .paren = ctx->escape_mask & MD_CH_PAREN,
        .link_end = ctx->open_link.end,
        .origin_base = ctx->origin_base,
        .fence_end = ctx->fence_end,
        .code_end = ctx->code_end,
        .fence_tail = ctx->fence_tail,
        .top_line = ctx->top_line,
        .converting = ctx->converting,
    };
    /* an inline element's result lands where the element sits, after any opener still pending there, which may be in
       the middle of a line; a block element's result starts a line of its own (md_emit_converted), unless it sits in
       link text or a heading */
    int block = !md_on_line(ctx) && node->ns == TH_NS_HTML && is_md_block(node->atom);
    int lead_in =
        !block && (ctx->line_has_content || (ctx->pending != NULL && !ctx->pending->emitted) || md_lead_continues(ctx));
    int lead_bracket = md_after_bracket(ctx);
    int runs_on = block && md_block_runs_on(ctx);
    ctx->list_end_marker = md_previous_list_marker(ctx);
    ctx->code_span_base = ctx->code_span_count;
    md_buffer_set(&ctx->out, (md_buffer){0});
    md_buffer_set(&ctx->prefix, (md_buffer){0});
    md_forget_label_walks(ctx);
    ctx->marker_base = ctx->marker_count;
    ctx->pending = NULL;
    ctx->started = 0;
    ctx->line_has_content = 0;
    ctx->line_number_start = 0;
    ctx->break_end = -1;
    ctx->line_start = 0;
    ctx->line_checked = 0;
    ctx->space_pending = 0;
    ctx->drop_space = 1;
    ctx->pending_loose = 0;
    ctx->suppress_break = 0;
    ctx->interrupt_blank = 0;
    ctx->block_ended = 0;
    ctx->item_widen = 0;
    ctx->item_line = 0;
    ctx->tight = 0;
    ctx->list_depth = 0;
    ctx->g_bold = 0;
    ctx->g_italic = 0;
    ctx->deep_block_span = 0; /* it counts the markers above marker_base, and a run closing in here must not clear it */
    ctx->list_end = 0;
    ctx->list_end_prefix = 0;
    ctx->list_over = 0;
    ctx->table_end = -1;
    ctx->html_head = -1;
    ctx->lead_in = lead_in;
    /* a block element's result goes past the end of the paragraph a result left a backtick run open in, outside a
       table cell, which holds it on the cell's line, and unless it goes on the next line, which the paragraph takes */
    ctx->code_raw &= ctx->in_cell || !block || runs_on;
    ctx->lead_bracket = lead_bracket;
    ctx->lead_scan = 0;
    ctx->result_end = -1;
    ctx->tracing = ctx->converting ? ctx->tracing : ctx->open_link.end >= 0;
    ctx->open_link.end = -1; /* the children's text is read for links where their converter's result lands */
    ctx->origin_base = ctx->origin_count;
    ctx->fence_end = -1;
    ctx->code_end = -1;
    ctx->fence_tail = -1;
    ctx->converting = 1;
    if (ctx->scan.at >= 0) {
        saved->scan = PyMem_Malloc(sizeof(md_scan));
        if (saved->scan == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->failed = 1;       /* GCOVR_EXCL_LINE: allocation-failure path */
            return 1;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        *saved->scan = ctx->scan;
        ctx->scan.at = -1;
    }
    return 1;
}

/* Whether the content an element renders starts (from_start) or ends with
   whitespace, judged by what comes first or last in document order: a text node's
   edge character, a line break (which reads as whitespace), or an image or form
   control (visible, so no). Any other empty element renders nothing and is
   looked past. */
static int md_edge_space(md_ctx *ctx, th_node *root, int from_start) {
    th_node *node = from_start ? root->first_child : root->last_child;
    while (node != NULL) {
        if (node->type == TH_NODE_TEXT && node->text_len > 0) {
            const Py_UCS4 *text = need_text(ctx->tree, node);
            if (text == NULL) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                return 0;       /* GCOVR_EXCL_LINE: the walk reports the allocation failure */
            }
            return is_space(text[from_start ? 0 : node->text_len - 1]);
        }
        if (node->type == TH_NODE_ELEMENT && !is_md_skipped(node)) {
            uint16_t atom = node->ns == TH_NS_HTML ? node->atom : TH_TAG_UNKNOWN;
            if (atom == TH_TAG_BR) {
                return 1;
            }
            if (atom == TH_TAG_IMG || atom == TH_TAG_INPUT) {
                return 0;
            }
            th_node *inner = from_start ? node->first_child : node->last_child;
            if (inner != NULL) {
                node = inner;
                continue;
            }
        }
        while (node != root && (from_start ? node->next_sibling : node->prev_sibling) == NULL) {
            node = node->parent;
        }
        if (node == root) {
            return 0;
        }
        node = from_start ? node->next_sibling : node->prev_sibling;
    }
    return 0;
}

/* Move the cursor to where a converter's non-empty result goes: a registered block tag opens its own block line,
   anything else flows inline, and so does a block in link text or a heading, after a space. */
static void md_place_converted(md_ctx *ctx, th_node *node, PyObject *text) {
    int block = node->ns == TH_NS_HTML && is_md_block(node->atom);
    if (block && !md_on_line(ctx)) {
        md_block_line(ctx, 1);
        return;
    }
    /* the content reached the converter trimmed, so whitespace at its edges is
       owed around the converted text instead, as it lands outside a marker */
    if (ctx->line_has_content && (block || md_edge_space(ctx, node, 1))) {
        ctx->space_pending = 1;
    }
    md_before_visible(ctx);
    /* a backtick the result starts with would make the closing fence of the writer's code span before it a longer
       run, which closes nothing, so the code reads as Markdown; an empty comment, which renders as nothing, keeps them
       apart */
    if (ctx->escape_prose && ctx->code_end == ctx->out.len && PyUnicode_READ_CHAR(text, 0) == '`') {
        md_puts8(&ctx->out, "<!---->");
    }
}

/* Splice a converter's returned Markdown into the output at the element's position, where md_place_converted put the
   cursor for a non-empty one. A newline inside the string starts a fresh continuation line so an outer list or
   blockquote prefix keeps applying; every other code point is copied verbatim, since the converter already produced
   final Markdown. An empty result emits nothing, leaving no stray blank line behind. The ascending indexes in open
   (md_lt_open) and in marks, all below the result's length, are turned into the output offsets their characters land
   at. */
static void md_emit_converted(md_ctx *ctx, th_node *node, PyObject *text, int blank, Py_ssize_t *open,
                              Py_ssize_t open_count, md_origin *marks, Py_ssize_t mark_count) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(text);
    if (len == 0) {
        return;
    }
    Py_ssize_t mark = 0;
    int block = node->ns == TH_NS_HTML && is_md_block(node->atom);
    int line_start = md_on_line(ctx) && !ctx->line_has_content;
    int kind = PyUnicode_KIND(text);
    const void *data = PyUnicode_DATA(text);
    Py_ssize_t next = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 character = PyUnicode_READ(kind, data, index);
        if (next < open_count && open[next] == index) {
            open[next++] = ctx->out.len;
        }
        while (mark < mark_count && marks[mark].at == index) {
            marks[mark++].at = ctx->out.len;
        }
        if (character == '\n') {
            md_newline(ctx);
        } else {
            md_put_literal(ctx, character);
            ctx->line_has_content = 1;
        }
    }
    /* a reader skips the spaces and tabs a line of link text starts with after a hard break, so a result of them alone,
       which holds no line ending there (md_leave_converter), leaves the line start where the writer's text may still
       open a block */
    if (line_start) {
        Py_ssize_t index = 0;
        while (index < len && (PyUnicode_READ(kind, data, index) == ' ' || PyUnicode_READ(kind, data, index) == '\t')) {
            index++;
        }
        ctx->line_has_content = index < len;
    }
    /* a newline in the result left the drop a line start raises, but the line it started now holds text, so a space
       owed after the element is a space between words */
    if (ctx->line_has_content) {
        ctx->drop_space = 0;
    }
    /* content that is whitespace alone owes one space, already placed before it; a block flattened into its line
       ends at a space */
    if (block ? md_on_line(ctx) : !blank && md_edge_space(ctx, node, 0)) {
        ctx->space_pending = 1;
    }
}

/* The tag names that open an HTML block a blank line ends (CommonMark 4.6 start condition 6, with GFM's `source`),
   sorted for md_html_block_name. */
static const char *const MD_HTML_BLOCK_NAMES[] = {
    "address",  "article",    "aside",  "base",    "basefont", "blockquote", "body",     "caption",  "center",
    "col",      "colgroup",   "dd",     "details", "dialog",   "dir",        "div",      "dl",       "dt",
    "fieldset", "figcaption", "figure", "footer",  "form",     "frame",      "frameset", "h1",       "h2",
    "h3",       "h4",         "h5",     "h6",      "head",     "header",     "hr",       "html",     "iframe",
    "legend",   "li",         "link",   "main",    "menu",     "menuitem",   "nav",      "noframes", "ol",
    "optgroup", "option",     "p",      "param",   "search",   "section",    "source",   "summary",  "table",
    "tbody",    "td",         "tfoot",  "th",      "thead",    "title",      "tr",       "track",    "ul"};

/* The raw text names of start condition 1, whose block runs to the line holding any of their end tags. */
static const char *const MD_HTML_RAW_NAMES[] = {"pre", "script", "style", "textarea"};
static const char *const MD_HTML_RAW_ENDS[] = {"</pre>", "</script>", "</style>", "</textarea>"};

/* What ends the blocks of start conditions 2 to 5, indexed by the condition. */
static const char *const MD_HTML_BLOCK_ENDS[] = {"", "", "-->", "?>", ">", "]]>"};

/* Whether the len characters at text, case folded, name a start condition 6 tag. A writer line that starts with a tag
   is read for one each time it ends on `>`, so the list is searched by halves. */
static int md_html_block_name(const Py_UCS4 *text, Py_ssize_t len) {
    size_t low = 0;
    size_t high = sizeof(MD_HTML_BLOCK_NAMES) / sizeof(MD_HTML_BLOCK_NAMES[0]);
    while (low < high) {
        size_t middle = low + (high - low) / 2;
        const char *key = MD_HTML_BLOCK_NAMES[middle];
        Py_ssize_t index = 0;
        Py_UCS4 character = 0;
        for (; index < len; index++) {
            character = text[index] >= 'A' && text[index] <= 'Z' ? text[index] + ('a' - 'A') : text[index];
            if (key[index] == '\0' || character != (Py_UCS4)(unsigned char)key[index]) {
                break;
            }
        }
        if (index == len && key[len] == '\0') {
            return 1;
        }
        /* text sorts after the key when it runs past it or differs by a greater character */
        if (index < len && (key[index] == '\0' || character > (Py_UCS4)(unsigned char)key[index])) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return 0;
}

static int md_iprefix(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end, const char *key) {
    Py_ssize_t len = (Py_ssize_t)strlen(key);
    return end - at >= len && md_ucs4_ieq(&data[at], len, key);
}

/* Whitespace as a reader of tags takes it: markdown-it matches it with JavaScript's \s, wider than CommonMark's. */
static int md_html_space(Py_UCS4 ch) {
    return Py_UNICODE_ISSPACE(ch) || ch == 0xFEFF;
}

static Py_ssize_t md_html_skip_space(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end) {
    while (at < end && md_html_space(data[at])) {
        TH_WORK_STEP();
        at++;
    }
    return at;
}

static Py_ssize_t md_html_skip_name(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end, const char *extra) {
    while (at < end && (is_ascii_alpha(data[at]) || is_ascii_digit(data[at]) ||
                        (data[at] - 1 < 0x7F && strchr(extra, (int)data[at]) != NULL))) {
        TH_WORK_STEP();
        at++;
    }
    return at;
}

/* Past the `>` of the open or closing tag (CommonMark 6.6) at data[start], whose name md_html_block_start found to
   start with a letter, or 0 when the text holds no such tag there. */
static Py_ssize_t md_html_tag_end(const Py_UCS4 *data, Py_ssize_t start, Py_ssize_t end) {
    int closing = data[start + 1] == '/';
    Py_ssize_t at = md_html_skip_name(data, start + 1 + closing, end, "-");
    if (closing) {
        at = md_html_skip_space(data, at, end);
        return at < end && data[at] == '>' ? at + 1 : 0;
    }
    for (;;) {
        Py_ssize_t space = at;
        at = md_html_skip_space(data, at, end);
        if (md_iprefix(data, at, end, "/>")) {
            return at + 2;
        }
        if (at < end && data[at] == '>') {
            return at + 1;
        }
        if (at == space || at == end || !(is_ascii_alpha(data[at]) || data[at] == '_' || data[at] == ':')) {
            return 0;
        }
        at = md_html_skip_name(data, at, end, "_.:-");
        Py_ssize_t value = md_html_skip_space(data, at, end);
        if (value == end || data[value] != '=') {
            continue; /* the attribute takes no value, and the space read past belongs to the next one */
        }
        at = md_html_skip_space(data, value + 1, end);
        if (at < end && (data[at] == '"' || data[at] == '\'')) {
            Py_UCS4 quote = data[at++];
            while (at < end && data[at] != quote) {
                TH_WORK_STEP();
                at++;
            }
            if (at++ == end) {
                return 0;
            }
            continue;
        }
        value = at;
        /* a reader takes U+0000 for U+FFFD (CommonMark 2.3), which a value may hold; strchr would find it as the
           string's end */
        while (at < end &&
               (data[at] == 0 || (data[at] > ' ' && (data[at] >= 0x80 || strchr("\"'=<>`", (int)data[at]) == NULL)))) {
            TH_WORK_STEP();
            at++;
        }
        if (at == value) {
            return 0;
        }
    }
}

/* The CommonMark 4.6 start condition (1 to 7) the text from start to end opens an HTML block with, or 0; *after is
   set past the opener, where the end condition of conditions 1 to 5 is looked for, and for 1 and 6 to the end of
   the tag name. Condition 7, a complete tag with nothing but whitespace after it, is looked for only when whole says
   the line is complete, since its tag may run the line's length, and taken even where it could not interrupt a
   paragraph; a tag named like a condition 1 element is taken too, as markdown-it does. Short of a whole line the
   scan reads a bounded head, so a line written in many pieces costs its length once. */
static int md_html_block_start(const Py_UCS4 *data, Py_ssize_t start, Py_ssize_t end, int whole, Py_ssize_t *after) {
    if (end - start < 2 || data[start] != '<') {
        return 0;
    }
    *after = start + 2;
    if (md_iprefix(data, start, end, "<![cdata[")) {
        return 5;
    }
    if (md_iprefix(data, start, end, "<!--")) {
        return 2;
    }
    if (data[start + 1] == '?') {
        return 3;
    }
    if (data[start + 1] == '!') {
        return start + 2 < end && is_ascii_alpha(data[start + 2]) ? 4 : 0;
    }
    Py_ssize_t name = start + 1 + (data[start + 1] == '/');
    if (name == end || !is_ascii_alpha(data[name])) {
        return 0;
    }
    /* "blockquote" and "figcaption" are the longest names conditions 1 and 6 list */
    Py_ssize_t scan = md_html_skip_name(data, name, name + 11 < end ? name + 11 : end, "-");
    *after = scan;
    int delimited = scan == end || md_html_space(data[scan]) || data[scan] == '>';
    for (size_t index = 0;
         name == start + 1 && delimited && index < sizeof(MD_HTML_RAW_NAMES) / sizeof(MD_HTML_RAW_NAMES[0]); index++) {
        if (md_ucs4_ieq(&data[name], scan - name, MD_HTML_RAW_NAMES[index])) {
            return 1;
        }
    }
    if ((delimited || md_iprefix(data, scan, end, "/>")) && md_html_block_name(&data[name], scan - name)) {
        return 6;
    }
    if (!whole) {
        return 0;
    }
    Py_ssize_t tag_end = md_html_tag_end(data, start, end);
    return tag_end > 0 && md_html_skip_space(data, tag_end, end) == end ? 7 : 0;
}

static int md_html_block_ends(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end, int kind) {
    for (; at < end; at++) {
        if (kind > 1) {
            if (md_iprefix(data, at, end, MD_HTML_BLOCK_ENDS[kind])) {
                return 1;
            }
            continue;
        }
        for (size_t index = 0; index < sizeof(MD_HTML_RAW_ENDS) / sizeof(MD_HTML_RAW_ENDS[0]); index++) {
            if (md_iprefix(data, at, end, MD_HTML_RAW_ENDS[index])) {
                return 1;
            }
        }
    }
    return 0;
}

/* The end tag of the raw text element (start condition 1) whose start tag begins at data[at]. */
static const char *md_html_raw_end(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end) {
    size_t index = 0;
    while (!md_iprefix(data, at + 1, end, MD_HTML_RAW_NAMES[index])) {
        index++;
    }
    return MD_HTML_RAW_ENDS[index];
}

/* The length of the code fence opener at data[at] (CommonMark 4.5), three or more backticks or tildes with no backtick
   after a backtick run, with *mark set to its character; 0 for anything else. */
static Py_ssize_t md_fence_run(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end, Py_UCS4 *mark) {
    Py_ssize_t run = at;
    while (run < end && (data[run] == '`' || data[run] == '~') && data[run] == data[at]) {
        TH_WORK_STEP();
        run++;
    }
    if (run - at < 3) {
        return 0;
    }
    for (Py_ssize_t index = run; data[at] == '`' && index < end; index++) {
        TH_WORK_STEP();
        if (data[index] == '`') {
            return 0;
        }
    }
    *mark = data[at];
    return run - at;
}

/* Where the content of the line at data[at] starts past the block quote and list item markers that open it (CommonMark
   5.1, 5.2). Of the ordered markers only `1.` and `1)` count, the ones that may interrupt a paragraph, so a line read
   here as opening a container opens it wherever it stands. */
static Py_ssize_t md_container_end(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end) {
    for (;;) {
        Py_ssize_t marker = at;
        while (marker < end && marker - at < 3 && data[marker] == ' ') {
            TH_WORK_STEP();
            marker++;
        }
        if (marker < end && data[marker] == '>') {
            at = marker + 1 + (marker + 1 < end && data[marker + 1] == ' ');
            continue;
        }
        Py_ssize_t after = marker;
        if (marker < end && (data[marker] == '-' || data[marker] == '+' || data[marker] == '*')) {
            after = marker + 1;
        } else if (marker + 1 < end && data[marker] == '1' && (data[marker + 1] == '.' || data[marker + 1] == ')')) {
            after = marker + 2;
        }
        if (after == marker || after >= end || data[after] != ' ') {
            return at;
        }
        Py_ssize_t content = after;
        while (data[content] == ' ') { /* the line's end is trimmed of spaces, so one that is not stops this */
            TH_WORK_STEP();
            content++;
        }
        /* past five spaces or more the item's content starts one space in, as indented code */
        at = content - after > 4 ? after + 1 : content;
    }
}

/* Whether the line content at data[at], where md_container_end stopped, opens with a list item marker in a form a
   reader takes and md_container_end does not (CommonMark 5.2), past up to three spaces: `-+*`, or one to nine digits
   and `.` or `)`, followed by a tab or the line's end, or a number other than 1. md_container_end has taken any quote
   marker. */
static int md_container_marker(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end) {
    for (int indent = 0; indent < 3 && at < end && data[at] == ' '; indent++) {
        at++;
    }
    Py_ssize_t marker = at;
    while (marker < end && marker - at < 9 && is_ascii_digit(data[marker])) {
        TH_WORK_STEP();
        marker++;
    }
    if (marker > at ? marker < end && (data[marker] == '.' || data[marker] == ')')
                    : at < end && (data[at] == '-' || data[at] == '+' || data[at] == '*')) {
        marker++;
    } else {
        return 0;
    }
    return marker == end || data[marker] == ' ' || data[marker] == '\t';
}

/* Whether a converter's result ends on a backtick fence opener at the head of its line (CommonMark 4.5), past the
   container markers it writes there. A result that neither holds a line ending nor starts the line (starts) puts its
   backtick into whatever info string the line has, which ends that line's being an opener.
   Inlined into md_leave_converter, its one caller, which outgrew the compiler's own limit for it. */
static TH_FORCEINLINE int md_fence_tail(const Py_UCS4 *data, Py_ssize_t len, int starts) {
    Py_ssize_t at = len;
    while (at > 0 && data[at - 1] != '\n') {
        TH_WORK_STEP();
        at--;
    }
    if (at == 0 && !starts) {
        return 0;
    }
    at = md_container_end(data, at, len);
    for (int indent = 0; indent < 3 && at < len && data[at] == ' '; indent++) {
        at++;
    }
    Py_UCS4 mark = 0;
    return md_fence_run(data, at, len, &mark) > 0 && mark == '`';
}

/* Where the line at data[at] goes on past the containers that a fence opener's line opens over data[lead:body], or -1
   when it leaves one: it needs a quote marker where the opener has one and a space for each other character, and a
   blank line keeps only the list items. A fenced code block ends with its container, lazy lines included (5.1). */
static Py_ssize_t md_fence_continues(const Py_UCS4 *data, Py_ssize_t lead, Py_ssize_t body, Py_ssize_t at,
                                     Py_ssize_t end) {
    for (; lead < body; lead++, at++) {
        TH_WORK_STEP();
        if (at >= end ? data[lead] == '>' : data[at] != (data[lead] == '>' ? '>' : ' ')) {
            return -1;
        }
    }
    return at < end ? at : end;
}

/* The elements whose content the HTML tokenizer reads as text up to their end tag. */
static const char *const MD_HTML_TEXT_NAMES[] = {"iframe", "noembed", "noframes", "noscript", "plaintext",
                                                 "script", "style",   "textarea", "title",    "xmp"};

/* The HTML tokenizer states (HTML Living Standard 13.2.5) a block's lines can leave it in, merged where they read the
   rest of the document alike. */
enum {
    MD_TOK_DATA,
    MD_TOK_LT,       /* after `<` */
    MD_TOK_END_LT,   /* after `</` */
    MD_TOK_NAME,     /* in a tag name */
    MD_TOK_ATTRS,    /* where an attribute name starts, or past a value */
    MD_TOK_ATTR,     /* in an attribute name or past it, where `=` starts the value */
    MD_TOK_VALUE,    /* past the `=` */
    MD_TOK_UNQUOTED, /* in an unquoted value */
    MD_TOK_QUOTED,   /* in a quoted value */
    MD_TOK_SLASH,    /* after a `/` in a tag */
    MD_TOK_MARKUP,   /* after `<!` */
    MD_TOK_COMMENT,  /* in a comment */
    MD_TOK_BOGUS,    /* in a bogus comment, which the next `>` ends */
    MD_TOK_TEXT,     /* in the text of an MD_HTML_TEXT_NAMES element */
};

typedef struct {
    int state;
    int start;      /* the tag being read is a start tag */
    int text;       /* the MD_HTML_TEXT_NAMES entry it names, or -1 */
    int dashes;     /* in a comment, how many `-` came last, up to two */
    unsigned loose; /* bit n: an end tag with more than spaces before its `>` ended the text of entry n */
    Py_UCS4 quote;  /* the quote of a quoted value */
    Py_ssize_t name;
} md_tok;

/* Text md_html_block_open puts at an output offset. */
typedef struct {
    Py_ssize_t at;
    char text[16];
} md_tag_close;

static int md_tok_space(Py_UCS4 ch) {
    return ch == ' ' || ch == '\t' || ch == '\n' || ch == '\f';
}

/* Whether data[at] starts the end tag of the element whose text the tokenizer is in. */
static int md_tok_text_ends(const md_tok *tok, const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end) {
    const char *name = MD_HTML_TEXT_NAMES[tok->text];
    Py_ssize_t after = at + 2 + (Py_ssize_t)strlen(name);
    return md_iprefix(data, at, end, "</") && md_iprefix(data, at + 2, end, name) &&
           (after == end || md_tok_space(data[after]) || data[after] == '/' || data[after] == '>');
}

/* Feed the tokenizer the text from at up to stop, of a line that ends at end, where a line ending follows; returns
   where the next character to feed is, which a `<!--` or an end tag read whole puts past stop. */
static Py_ssize_t md_tok_run(md_tok *tok, const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t stop, Py_ssize_t end) {
    for (; at < stop; at++) {
        TH_WORK_STEP();
        Py_UCS4 ch = at < end ? data[at] : '\n';
        int space = md_tok_space(ch);
        switch (tok->state) {
        case MD_TOK_DATA:
            tok->state = ch == '<' ? MD_TOK_LT : MD_TOK_DATA;
            break;
        case MD_TOK_LT:
            tok->start = 1;
            tok->name = at;
            if (is_ascii_alpha(ch)) {
                tok->state = MD_TOK_NAME;
            } else if (ch == '/') {
                tok->state = MD_TOK_END_LT;
            } else if (ch == '!') {
                tok->state = MD_TOK_MARKUP;
            } else if (ch == '?') {
                tok->state = MD_TOK_BOGUS;
            } else {
                tok->state = ch == '<' ? MD_TOK_LT : MD_TOK_DATA;
            }
            break;
        case MD_TOK_END_LT:
            tok->start = 0;
            tok->name = at;
            if (is_ascii_alpha(ch)) {
                tok->state = MD_TOK_NAME;
            } else {
                tok->state = ch == '>' ? MD_TOK_DATA : MD_TOK_BOGUS;
            }
            break;
        case MD_TOK_NAME:
            if (space || ch == '/' || ch == '>') {
                tok->text = -1;
                /* the names run from three letters to nine */
                int named = tok->start && at - tok->name >= 3 && at - tok->name <= 9;
                for (int index = 0; named && index < (int)(sizeof(MD_HTML_TEXT_NAMES) / sizeof(char *)); index++) {
                    if (md_ucs4_ieq(&data[tok->name], at - tok->name, MD_HTML_TEXT_NAMES[index])) {
                        tok->text = index;
                    }
                }
                tok->state = MD_TOK_ATTRS;
                at--;
            }
            break;
        case MD_TOK_SLASH:
        case MD_TOK_ATTRS:
        case MD_TOK_ATTR:
            if (ch == '>') {
                tok->state = tok->text >= 0 ? MD_TOK_TEXT : MD_TOK_DATA;
            } else if (ch == '/') {
                tok->state = MD_TOK_SLASH;
            } else if (ch == '=' && tok->state == MD_TOK_ATTR) {
                tok->state = MD_TOK_VALUE;
            } else if (!space) {
                tok->state = MD_TOK_ATTR;
            } else if (tok->state == MD_TOK_SLASH) {
                tok->state = MD_TOK_ATTRS;
            }
            break;
        case MD_TOK_VALUE:
            if (ch == '"' || ch == '\'') {
                tok->quote = ch;
                tok->state = MD_TOK_QUOTED;
            } else if (!space) {
                tok->state = MD_TOK_UNQUOTED;
                at--;
            }
            break;
        case MD_TOK_UNQUOTED:
            if (space || ch == '>') {
                tok->state = MD_TOK_ATTRS;
                at -= ch == '>';
            }
            break;
        case MD_TOK_QUOTED:
            tok->state = ch == tok->quote ? MD_TOK_ATTRS : MD_TOK_QUOTED;
            break;
        case MD_TOK_MARKUP:
            /* `<!--` opens a comment, which `<!-->` and `<!--->` already end; any other `<!` reads to a `>` */
            if (md_iprefix(data, at, end, "--")) {
                tok->state = MD_TOK_COMMENT;
                tok->dashes = 2;
                at++;
            } else {
                tok->state = MD_TOK_BOGUS;
                at--;
            }
            break;
        case MD_TOK_COMMENT:
            if (ch == '>' && tok->dashes >= 2) {
                tok->state = MD_TOK_DATA;
            } else if (ch == '-') {
                tok->dashes += tok->dashes < 2;
            } else if (!(ch == '!' && tok->dashes >= 2 && at + 1 < end && data[at + 1] == '>')) {
                tok->dashes = 0;
            }
            break;
        case MD_TOK_BOGUS:
            tok->state = ch == '>' ? MD_TOK_DATA : MD_TOK_BOGUS;
            break;
        default: /* MD_TOK_TEXT */
            if (md_tok_text_ends(tok, data, at, end)) {
                Py_ssize_t after = at + 2 + (Py_ssize_t)strlen(MD_HTML_TEXT_NAMES[tok->text]);
                while (after < end && md_tok_space(data[after])) {
                    TH_WORK_STEP();
                    after++;
                }
                tok->loose |= (unsigned)(after == end || data[after] != '>') << tok->text;
                tok->state = MD_TOK_END_LT;
                at++;
            }
            break;
        }
    }
    return at;
}

/* Feed the tokenizer the line from at to end and the line ending after it. */
static void md_tok_line(md_tok *tok, const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end) {
    md_tok_run(tok, data, at, end + 1, end);
}

/* What closes the tag the tokenizer stands in, so that the text after the block reads as text again, into buffer
   (room for 16 characters); empty outside a tag. A start tag of a raw text element is closed by its end tag too,
   which leaves the element empty instead of turning the text after it into its content. */
static void md_tok_close(const md_tok *tok, char *buffer) {
    buffer[0] = '\0';
    if (tok->state < MD_TOK_NAME || tok->state > MD_TOK_SLASH) {
        return;
    }
    char *at = buffer;
    if (tok->state == MD_TOK_QUOTED) {
        *at++ = (char)tok->quote;
    }
    *at++ = '>';
    *at = '\0';
    if (tok->text >= 0 && strcmp(MD_HTML_TEXT_NAMES[tok->text], "plaintext") != 0) {
        snprintf(at, 14, "</%s>", MD_HTML_TEXT_NAMES[tok->text]);
    }
}

/* Whether the line head at data[head] that an earlier result left unsettled stays so past the text from data[from]
   on, which md_html_block_open then need not read: that text ends no line, and the head is a character before it that
   leads no container marker, code fence or tag, nor the prefix, which holds only spaces and `>`. The line read from
   the head would open nothing and leave the head where it is. */
static int md_head_settled(const md_ctx *ctx, Py_ssize_t head, Py_ssize_t from) {
    static const char lead[] = " \t>-+*<0123456789";
    if (head >= from) {
        return 0;
    }
    const Py_UCS4 *data = ctx->out.data;
    Py_UCS4 ch = data[head];
    if (ch < 0x80 &&
        (memchr(lead, (int)ch, sizeof(lead) - 1) != NULL || (!ctx->fence_doubt && (ch == '`' || ch == '~')))) {
        return 0;
    }
    while (from < ctx->out.len && data[from] != '\n') {
        TH_WORK_STEP();
        from++;
    }
    return from == ctx->out.len;
}

/* Whether the last line of the output sits in an HTML block (CommonMark 4.6) that a line the converter's result wrote
   opens. The result is spliced in verbatim and may hold such a block, of any start condition; the escaped text written
   after it on that line would be copied out raw with the block. A line the result continues opens a block only by its
   head, which content written before (from) settled: prose never leads with a tag, and a converter that left a block
   open there ended its line, but one that left the head unsettled, a `<` that a later result's `div>` may finish,
   recorded where the head scan stopped, so the scan resumes there instead of rereading the line. A line past that one
   starts with the prefix, and a blank line holds that prefix alone. A block of start conditions 1 to 5 still waiting
   for its end condition sets *close to the text that meets it.

   With fences set, the lines of a code fence the result writes (4.5) are code, not openers, and *settled is set past
   the last of them: a `<` before it sits in a block that ended or in code, where the text written next finishes
   nothing. A fence counts only from a line read whole, as a container opener on its line before from may hold it, and
   not from the last line, whose info string the text written next joins. It counts only while no result may have left
   a fence open: a fence run this reading takes for no opener or closer, a closer that text written next joins
   (md_settle_fence), or a fence left open at the end may begin or end a fence that later lines then sit outside or
   inside of, so from there on every line is read as text again. Indented code (4.4) is read as text too, as a list
   item that an earlier result opened can hold its lines as live content. Past a line where the result wrote a
   container marker at the head no fence counts either, as a fence the reader puts inside that container ends with it,
   at a lazy, blank or outdented line, while the writer's own containers go on in the prefix of every line; a fence
   opened on the marker's own line ends where md_fence_continues finds the container gone.

   A block that ends inside a tag gets the text closing the tag (md_tok_close) at the end of its last line, and the
   count output offsets in open, *settled and the fence end move along with it.

   The block read here is followed only while it is one a reader opens too and ends where it ends: one that opens on a
   line without a container marker of the result's, at most three spaces in, while no result has written such a marker
   (html_nested), as a reader ends a block with its quote or list item, at a lazy, blank or outdented line, and of a
   start condition other than 7, which may not interrupt the paragraph before it. Every other line is also read as one
   a reader may open a block on, past any container markers and indentation, and such a block is taken to last until
   its end condition, or for conditions 6 and 7 a blank line, is met past the markers of a later line. A line it may
   hold gets a tag left open on it closed at its end, as the block may end there, and when one may still hold the last
   line, *close gets the end of every block of conditions 1 to 5 that may be open, all on one line. Returns -1 when the
   text closing a tag finds no room. */
static int md_html_block_open(md_ctx *ctx, Py_ssize_t from, int continued, int fences, char *close, Py_ssize_t *settled,
                              Py_ssize_t *open, Py_ssize_t count) {
    /* a cell goes on one line, its line endings turned into spaces (md_flatten_cell), and holds no block, so the lines
       a result writes there are inline content, a tag left open in them included */
    if (ctx->in_cell) {
        ctx->html_head = -1;
        ctx->html_mark = ctx->out.len;
        return 0;
    }
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t start = from;
    /* a result that starts with a line ending completes the line before it, which the writer may have led with a tag
       of its own, such as a `<strong>` it reopens past a block, so that line is read whole */
    int complete = data[from] == '\n';
    Py_ssize_t resume = continued && !complete ? ctx->html_head : -1;
    for (Py_ssize_t at = ctx->html_mark; resume >= 0 && at < from; at++) {
        TH_WORK_STEP();
        resume = data[at] == '\n' ? -1 : resume;
    }
    if (resume >= 0 && md_head_settled(ctx, resume, from)) {
        ctx->html_mark = ctx->out.len;
        ctx->html_tail = -1;
        close[0] = '\0';
        return 0;
    }
    if (resume >= 0) {
        start = resume;
    } else if (continued && !complete) {
        while (start < ctx->out.len && data[start] != '\n') {
            start++;
        }
        start++;
    } else {
        while (start > 0 && data[start - 1] != '\n') {
            start--;
        }
    }
    int kind = 0;
    int in_block = 0;
    Py_ssize_t opener = 0;
    Py_ssize_t unsettled = -1;
    int whole = resume < 0; /* the line is read from its start */
    Py_UCS4 fence_mark = 0;
    Py_ssize_t fence = 0; /* the length of the open code fence, 0 outside one */
    Py_ssize_t fence_lead = 0;
    Py_ssize_t fence_body = 0;
    int nested = ctx->html_nested; /* a result wrote a container marker at the head of a line */
    Py_ssize_t last = 0;           /* where the last line read ended */
    unsigned maybe = 0;     /* the start conditions 1 to 5 of a block a reader may still have open, one bit each */
    int maybe_loose = 0;    /* a reader may still have a block of start condition 6 or 7 open */
    Py_ssize_t raw_at = -1; /* the last opener of start condition 1 among them */
    int trusted = 0;        /* the block read here is open to a reader too, up to where it ends here */
    Py_ssize_t header = -1; /* where that block opened on the line before, which markdown-it may read as a table head */
    Py_ssize_t header_end = 0;
    int tabled = 0; /* markdown-it reads a table where that block opens, and the lines after its head as blocks */
    md_tok maybe_tok = {.state = MD_TOK_DATA, .text = -1};
    int touched = 0; /* the line may be one of such a block, and so is what is written next on the last one */
    md_tok tok = {.state = MD_TOK_DATA, .text = -1};
    md_tag_close *tags = NULL;
    Py_ssize_t tag_count = 0;
    Py_ssize_t tag_cap = 0;
    Py_ssize_t grow = 0;
    /* a line that results of whitespace alone keep extending would be trimmed whole again for each one, so the
       resumed line is trimmed only back to where the last reading stopped, and from there to where its trim ended */
    Py_ssize_t tail_mark = resume >= 0 && ctx->html_tail >= 0 ? ctx->html_mark : -1;
    Py_ssize_t tail = -1;
    while (start <= ctx->out.len) {
        unsettled = -1;
        Py_ssize_t stop = start > from ? start : from; /* the line holds no newline before from */
        while (stop < ctx->out.len && data[stop] != '\n') {
            stop++;
        }
        Py_ssize_t end = stop;
        while (end > (tail_mark >= 0 ? tail_mark : start) && is_space(data[end - 1])) {
            TH_WORK_STEP();
            end--;
        }
        end = end == tail_mark ? ctx->html_tail : end;
        tail_mark = -1;
        tail = end;
        /* a blank line holds the prefix with its trailing spaces trimmed; the last line takes the text written next.
           An empty prefix may never have been allocated, and memcmp takes no NULL even for zero bytes. */
        Py_ssize_t shared = end - start < ctx->prefix.len ? end - start : ctx->prefix.len;
        Py_ssize_t head = start;
        if (shared > 0 && memcmp(&data[start], ctx->prefix.data, (size_t)shared * sizeof(Py_UCS4)) == 0) {
            head += shared;
        }
        Py_ssize_t ended = -1; /* where a block that ends leaves its last line */
        Py_ssize_t read = head;
        Py_ssize_t line_head = head;
        Py_ssize_t body = fence > 0 ? md_fence_continues(data, fence_lead, fence_body, head, end) : -1;
        /* markdown-it tries a table before an HTML block: a delimiter row under the opener's line, which holds a `|`,
           makes one of it, and a line the block holds for commonmark.js may end that table and open a block */
        tabled =
            kind != 0 &&
            (tabled || (header >= 0 && md_scan_delimiter(data, head, end) && md_scan_pipe(data, header, header_end)));
        header = -1;
        int coded = !tabled && (body >= 0 || (kind != 0 && trusted));
        Py_ssize_t own = line_head > from ? line_head : from; /* where the result's part of the line starts */
        if (whole && !(kind != 0 && trusted)) {
            ctx->html_nested |=
                md_html_skip_space(data, own, end) < md_html_line_head(data, own, end, stop < ctx->out.len);
        }
        /* a fence that ends with its container may have ended later to a reader, past lines read here as openers */
        ctx->fence_doubt |= fence > 0 && body < 0;
        if (body >= 0) {
            *settled = stop;
            Py_ssize_t indent = body;
            while (indent < end && indent - body < 3 && data[indent] == ' ') {
                TH_WORK_STEP();
                indent++;
            }
            Py_UCS4 mark = 0;
            Py_ssize_t run = md_fence_run(data, indent, end, &mark);
            if (mark == fence_mark && run >= fence && indent + run == end) {
                fence = 0;
                ctx->fence_end = stop == ctx->out.len ? stop : -1;
            }
        } else if (kind >= 6 && head >= end && stop < ctx->out.len) {
            kind = 0;
            ended = last;
        } else if (kind == 0) {
            fence = 0;
            /* a block a reader may have open holds a fence opener as raw HTML */
            if (fences && whole && !ctx->fence_doubt && stop < ctx->out.len && maybe == 0 && !maybe_loose) {
                fence_body = md_container_end(data, head, end);
                Py_ssize_t indent = fence_body;
                while (indent < end && indent - fence_body < 4 && data[indent] == ' ') {
                    TH_WORK_STEP();
                    indent++;
                }
                Py_ssize_t base = head > from ? head : from; /* where the result's own markers may start */
                /* the writer's markers on the line the result starts take the width its prefix holds on the lines
                   after, which md_fence_continues reads past */
                fence_lead = base < fence_body ? base : fence_body;
                int marked = fence_body > base || md_container_marker(data, base > fence_body ? base : fence_body, end);
                fence =
                    (!nested || !marked) && indent - fence_body < 4 ? md_fence_run(data, indent, end, &fence_mark) : 0;
                /* an opener indented by one space at most closes the containers before it, as no list item's content
                   starts that far left; one indented further may sit in a list item an earlier line opened, so its
                   lines go on only as long as they keep that indentation */
                int outdented = !marked && indent - fence_body <= 1;
                fence_body = fence > 0 && nested && !outdented ? indent : fence_body;
                nested = (nested && !(fence > 0 && outdented)) || marked;
                *settled = fence > 0 ? stop : *settled;
                coded = fence > 0;
            }
            head = md_html_line_head(data, head, end, stop < ctx->out.len);
            Py_UCS4 mark = 0;
            /* nothing clears the flag, and each later result reads this line again from its head, so a run that
               grows with every result is read only until it raises the flag */
            if (fence == 0 && !ctx->fence_doubt && md_fence_run(data, head, end, &mark) > 0) {
                ctx->fence_doubt = 1;
            }
            if (fence == 0) {
                opener = unsettled = read = head;
                /* the text written next joins the last line, so a tag there is not alone on it */
                kind = md_html_block_start(data, head, end, stop < ctx->out.len, &head);
                tok.state = MD_TOK_DATA;
                /* a block behind a container marker the result wrote ends with that container, and one of start
                   condition 7 may not interrupt the paragraph before it, so a reader may read the lines after either
                   one as text or as blocks of their own */
                Py_ssize_t indent = own;
                while (indent < end && indent - own < 3 && data[indent] == ' ') {
                    TH_WORK_STEP();
                    indent++;
                }
                trusted = kind < 7 && !ctx->html_nested && indent == opener;
                coded = kind != 0 && trusted;
                header = coded && stop < ctx->out.len ? opener : -1;
                header_end = end;
            }
        }
        touched = maybe != 0 || maybe_loose;
        if (!coded && whole && line_head >= end && stop < ctx->out.len) {
            maybe_loose = 0;
        } else if (!coded && whole) {
            Py_ssize_t lead = md_html_line_head(data, line_head, end, stop < ctx->out.len);
            for (int maybe_kind = 1; maybe_kind < 6; maybe_kind++) {
                maybe &= (maybe >> maybe_kind & 1) && md_html_block_ends(data, lead, end, maybe_kind)
                             ? ~(1u << maybe_kind)
                             : ~0u;
            }
            Py_ssize_t past = lead;
            int maybe_kind = md_html_block_start(data, lead, end, stop < ctx->out.len, &past);
            maybe_loose |= maybe_kind >= 6;
            touched |= maybe_kind > 0;
            if (maybe_kind > 0 && maybe_kind < 6 && !md_html_block_ends(data, past, end, maybe_kind)) {
                maybe |= 1u << maybe_kind;
                raw_at = maybe_kind == 1 ? lead : raw_at;
            }
            if (maybe_kind > 0) {
                maybe_tok.state = MD_TOK_DATA;
                maybe_tok.text = -1;
            }
        }
        if (touched) {
            md_tok_line(&maybe_tok, data, line_head, end);
        }
        in_block = kind != 0;
        if (in_block) {
            md_tok_line(&tok, data, read, end);
        }
        if (kind > 0 && kind < 6 && md_html_block_ends(data, head, end, kind)) {
            kind = 0;
            ended = stop;
        }
        whole = 1;
        if (in_block && stop == ctx->out.len) {
            ended = stop;
        }
        /* a tag left open on a line that a block a reader may have open holds is closed at the line's end, as the
           block may end there with its container */
        char texts[2][16];
        Py_ssize_t at[2] = {ended, touched ? stop : -1};
        md_tok_close(&tok, texts[0]);
        md_tok_close(&maybe_tok, texts[1]);
        maybe_tok.state = at[1] >= 0 && texts[1][0] != '\0' ? MD_TOK_DATA : maybe_tok.state;
        at[1] = at[0] == at[1] && strcmp(texts[0], texts[1]) == 0 ? -1 : at[1];
        for (int pass = 0; pass < 2; pass++) {
            const char *text = texts[pass];
            if (at[pass] < 0 || text[0] == '\0') {
                continue;
            }
            if (tag_count == tag_cap) {
                tag_cap = tag_cap * 2 + 2;
                md_tag_close *grown = PyMem_Realloc(tags, (size_t)tag_cap * sizeof(md_tag_close));
                if (grown == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                    PyMem_Free(tags); /* GCOVR_EXCL_LINE: allocation-failure path */
                    return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                tags = grown;
            }
            tags[tag_count].at = at[pass];
            memcpy(tags[tag_count++].text, text, sizeof(texts[pass]));
            grow += (Py_ssize_t)strlen(text);
            /* the text closes the tag that the reading above follows too, where it holds that line, or the lines are
               ones the doubtful reading holds as well and closes at every line end */
            tok.state = MD_TOK_DATA;
        }
        last = stop;
        start = stop + 1;
    }
    ctx->fence_doubt |= fence > 0;
    if (tag_count > 0) {
        sbuf_reserve(&ctx->out, grow);
        if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyMem_Free(tags);  /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        md_forget_label_walks(ctx);
        Py_UCS4 *out = ctx->out.data;
        Py_ssize_t tail = ctx->out.len;
        Py_ssize_t shift = grow;
        Py_ssize_t next = count;
        Py_ssize_t origin = ctx->origin_count;
        /* each offset moves by the text put at or before it, counted against where it stood */
        Py_ssize_t was[] = {opener, raw_at, *settled, ctx->fence_end, unsettled, ctx->open_link.end};
        Py_ssize_t *moved[] = {&opener, &raw_at, settled, &ctx->fence_end, &unsettled, &ctx->open_link.end};
        for (Py_ssize_t index = tag_count; index > 0; index--) {
            md_tag_close *tag = &tags[index - 1];
            memmove(&out[tag->at + shift], &out[tag->at], (size_t)(tail - tag->at) * sizeof(Py_UCS4));
            while (next > 0 && open[next - 1] >= tag->at) {
                open[--next] += shift;
            }
            while (origin > ctx->origin_base && ctx->origins[origin - 1].at >= tag->at) {
                TH_WORK_STEP();
                ctx->origins[--origin].at += shift;
            }
            for (size_t offset = 0; offset < sizeof(was) / sizeof(was[0]); offset++) {
                *moved[offset] += was[offset] >= tag->at ? (Py_ssize_t)strlen(tag->text) : 0;
            }
            shift -= (Py_ssize_t)strlen(tag->text);
            for (Py_ssize_t at = 0; tag->text[at] != '\0'; at++) {
                out[tag->at + shift + at] = (Py_UCS4)(unsigned char)tag->text[at];
            }
            tail = tag->at;
        }
        ctx->out.len += grow;
        PyMem_Free(tags);
    }
    /* every block a reader may have open gets the text that ends it, all on one line: none of them ends the others
       early, and where none is open the line is text. Where a result put the block in a container of its own, or a
       converter around the element may move the line, the line may be out of the block's container, which ends the
       block there (CommonMark 5.1) and leaves its raw HTML open to a browser, so the line reads as raw HTML there too:
       an end tag goes inline in a paragraph, and the end of a comment is an empty one, `<!-->`, which a line may start
       an HTML block with (4.6) and which holds no `--` before its end for markdown-it to read past */
    const char *comment_end = ctx->converting || ctx->html_nested ? "<!-->" : "-->";
    close[0] = '\0';
    if (kind == 1) {
        strcat(close, md_html_raw_end(ctx->out.data, opener, ctx->out.len));
    } else if (maybe >> 1 & 1) {
        strcat(close, md_html_raw_end(ctx->out.data, raw_at, ctx->out.len));
    }
    unsigned model = kind > 1 && kind < 6 ? 1u << kind : 0;
    for (int end_kind = 2; end_kind < 6; end_kind++) {
        if ((model | maybe) >> end_kind & 1) {
            strcat(close, end_kind == 2 ? comment_end : MD_HTML_BLOCK_ENDS[end_kind]);
        }
    }
    in_block |= touched;
    ctx->html_head = in_block ? -1 : unsettled;
    ctx->html_mark = ctx->out.len;
    ctx->html_tail = tag_count > 0 ? -1 : tail; /* a closing text put on the line moved what follows it */
    return in_block;
}

/* What a `<` in a converter's result begins: text, an inline construct that ends inside the result, or one still open
   at its end, which whatever the writer puts after the result could finish. */
enum { MD_LT_TEXT, MD_LT_DONE, MD_LT_OPEN };

/* The ends md_lt_find looks for, indexed by kind. */
static const char *const MD_LT_ENDS[] = {"\"", "'", "-->", "?>", "]]>", ">"};
enum { MD_LT_DOUBLE, MD_LT_SINGLE, MD_LT_COMMENT, MD_LT_INSTRUCTION, MD_LT_CDATA, MD_LT_DECLARATION, MD_LT_KINDS };

/* Stand in md_lt_open's copy of a result, past every code point, for a line ending that may end the paragraph
   (MD_LT_BREAK), where a construct still open is taken as open, since the reader may read on, and for one that does
   (MD_LT_END), which like a blank line leaves the opener of anything open as text. */
#define MD_LT_BREAK ((Py_UCS4)0x110000)
#define MD_LT_END ((Py_UCS4)0x110001)

typedef struct {
    const Py_UCS4 *data;
    Py_ssize_t len;
    Py_ssize_t from[MD_LT_KINDS]; /* the last search for each end started here ... */
    Py_ssize_t stop[MD_LT_KINDS]; /* ... and stopped here, so a later one starting in between stops there too */
    Py_ssize_t *last_run;         /* the start of the last backtick run of each length up to run_end, built at the */
    Py_ssize_t run_end;           /* first backtick before an MD_LT_BREAK or MD_LT_END, which no code span crosses */
} md_lt_scan;

/* Whether a line ending at data[at] is followed by a blank line, which ends the paragraph and every inline construct
   open in it. */
static int md_lt_blank(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len) {
    if (data[at] != '\n') {
        return 0;
    }
    at++;
    while (at < len && (data[at] == ' ' || data[at] == '\t')) {
        TH_WORK_STEP();
        at++;
    }
    return at < len && data[at] == '\n';
}

/* Where the end of the given kind first occurs at or after at, where a blank line before it starts, or len. Searches
   for one kind mostly start further on each time, and one that starts inside the stretch the last one crossed stops
   where it stopped, so a run of openers left open costs the text's length once. */
static Py_ssize_t md_lt_find(md_lt_scan *scan, int kind, Py_ssize_t at) {
    if (scan->from[kind] <= at && at <= scan->stop[kind]) {
        return scan->stop[kind];
    }
    Py_ssize_t stop = at;
    while (stop < scan->len && scan->data[stop] < MD_LT_BREAK &&
           !md_iprefix(scan->data, stop, scan->len, MD_LT_ENDS[kind]) && !md_lt_blank(scan->data, stop, scan->len)) {
        TH_WORK_STEP();
        stop++;
    }
    scan->from[kind] = at;
    scan->stop[kind] = stop;
    return stop;
}

/* What a body that runs to the end of the given kind makes of the construct: open when the text holds no such end or
   an MD_LT_BREAK comes first, text when a blank line or an MD_LT_END does. */
static int md_lt_body(md_lt_scan *scan, int kind, Py_ssize_t at, Py_ssize_t *after) {
    Py_ssize_t stop = md_lt_find(scan, kind, at);
    if (stop == scan->len || scan->data[stop] == MD_LT_BREAK) {
        return MD_LT_OPEN;
    }
    if (scan->data[stop] != (Py_UCS4)MD_LT_ENDS[kind][0]) {
        return MD_LT_TEXT;
    }
    *after = stop + (Py_ssize_t)strlen(MD_LT_ENDS[kind]);
    return MD_LT_DONE;
}

/* Whitespace past ASCII, which markdown-it reads as a tag's whitespace and CommonMark does not, or an MD_LT_BREAK:
   either leaves the tag it comes in open. The range test comes last: md_lt_space passes ASCII too, so the ASCII arm
   Python 3.11's Py_UNICODE_ISSPACE macro holds is taken. */
static int md_lt_wide_space(Py_UCS4 ch) {
    return (ch == MD_LT_BREAK || Py_UNICODE_ISSPACE(ch) || ch == 0xFEFF) && ch >= 0x80;
}

/* Past the whitespace at data[at]: -1 when a blank line or MD_LT_END in it ends the paragraph, -2 at a
   md_lt_wide_space. */
static Py_ssize_t md_lt_space(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len) {
    while (at < len) {
        Py_UCS4 ch = data[at];
        if (ch == MD_LT_END) {
            return -1;
        }
        if (md_lt_wide_space(ch)) {
            return -2;
        }
        if (!is_space(ch) && ch != '\v') {
            break;
        }
        if (md_lt_blank(data, at, len)) {
            return -1;
        }
        TH_WORK_STEP();
        at++;
    }
    return at;
}

static Py_ssize_t md_lt_name(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len, const char *extra) {
    while (at < len && (is_ascii_alpha(data[at]) || is_ascii_digit(data[at]) ||
                        (data[at] - 1 < 0x7F && strchr(extra, (int)data[at]) != NULL))) {
        TH_WORK_STEP();
        at++;
    }
    return at;
}

/* An open or closing tag (CommonMark 6.6) at data[at], whose `<` a letter or `/` follows. A whitespace character
   only markdown-it takes counts as open, so the `<` is escaped and both readers see text. */
static int md_lt_tag(md_lt_scan *scan, Py_ssize_t at, Py_ssize_t *after) {
    const Py_UCS4 *data = scan->data;
    Py_ssize_t len = scan->len;
    int closing = data[at + 1] == '/';
    at += 1 + closing;
    if (at == len) {
        return MD_LT_OPEN;
    }
    if (!is_ascii_alpha(data[at])) {
        return MD_LT_TEXT;
    }
    at = md_lt_name(data, at, len, "-");
    for (;;) {
        Py_ssize_t space = at;
        at = md_lt_space(data, at, len);
        if (at < 0 || at == len) {
            return at == -1 ? MD_LT_TEXT : MD_LT_OPEN;
        }
        if (data[at] == '>') {
            *after = at + 1;
            return MD_LT_DONE;
        }
        if (!closing && data[at] == '/') {
            if (at + 1 == len) {
                return MD_LT_OPEN;
            }
            *after = at + 2;
            return data[at + 1] == '>' ? MD_LT_DONE : MD_LT_TEXT;
        }
        if (closing || at == space || !(is_ascii_alpha(data[at]) || data[at] == '_' || data[at] == ':')) {
            return MD_LT_TEXT;
        }
        at = md_lt_name(data, at, len, "_.:-");
        Py_ssize_t value = md_lt_space(data, at, len);
        if (value < 0 || value == len) {
            return value == -1 ? MD_LT_TEXT : MD_LT_OPEN;
        }
        if (data[value] != '=') {
            continue; /* the attribute takes no value, and the space read past belongs to the next one */
        }
        at = md_lt_space(data, value + 1, len);
        if (at < 0 || at == len) {
            return at == -1 ? MD_LT_TEXT : MD_LT_OPEN;
        }
        if (data[at] == '"' || data[at] == '\'') {
            int found = md_lt_body(scan, data[at] == '"' ? MD_LT_DOUBLE : MD_LT_SINGLE, at + 1, &at);
            if (found != MD_LT_DONE) {
                return found;
            }
            continue;
        }
        value = at;
        /* a wide space ends the value for markdown-it, so the next pass reads it as open */
        while (at < len && data[at] > ' ' &&
               (data[at] >= 0x80 ? data[at] != MD_LT_END && !md_lt_wide_space(data[at])
                                 : strchr("\"'=<>`", (int)data[at]) == NULL)) {
            TH_WORK_STEP();
            at++;
        }
        if (at == value) {
            return MD_LT_TEXT;
        }
    }
}

/* Raw HTML (CommonMark 6.6) at the `<` at data[at]: a tag, a comment, a processing instruction, a declaration or a
   CDATA section. */
static int md_lt_html(md_lt_scan *scan, Py_ssize_t at, Py_ssize_t *after) {
    const Py_UCS4 *data = scan->data;
    Py_ssize_t len = scan->len;
    if (data[at + 1] == '?') {
        return md_lt_body(scan, MD_LT_INSTRUCTION, at + 2, after);
    }
    if (data[at + 1] != '!') {
        return data[at + 1] == '/' || is_ascii_alpha(data[at + 1]) ? md_lt_tag(scan, at, after) : MD_LT_TEXT;
    }
    static const char cdata[] = "<![CDATA[";
    Py_ssize_t matched = 2;
    while (matched < 9 && at + matched < len && data[at + matched] == (Py_UCS4)cdata[matched]) {
        matched++;
    }
    if (at + matched == len) {
        return MD_LT_OPEN; /* `<!`, `<![CD`: a declaration, comment or CDATA section may follow */
    }
    if (matched == 9) {
        return md_lt_body(scan, MD_LT_CDATA, at + 9, after);
    }
    if (is_ascii_alpha(data[at + 2])) {
        return md_lt_body(scan, MD_LT_DECLARATION, at + 3, after);
    }
    if (data[at + 2] != '-') {
        return MD_LT_TEXT;
    }
    if (at + 3 == len || data[at + 3] != '-') {
        return at + 3 == len ? MD_LT_OPEN : MD_LT_TEXT;
    }
    Py_ssize_t body = at + 4;
    if (md_iprefix(data, body, len, ">") || md_iprefix(data, body, len, "->")) {
        *after = body + 1 + (data[body] == '-');
        return MD_LT_DONE; /* `<!-->` and `<!--->` */
    }
    int found = md_lt_body(scan, MD_LT_COMMENT, body, after);
    /* markdown-it reads past a `-->` that follows a dash in the body, which CommonMark ends the comment with */
    return found == MD_LT_DONE && *after - 3 > body && data[*after - 4] == '-' ? MD_LT_OPEN : found;
}

/* A URI autolink (CommonMark 6.5) at the `<` at data[at], whose scheme starts with the letter after it. */
static int md_lt_uri(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len, Py_ssize_t *after) {
    Py_ssize_t scheme = at + 1;
    Py_ssize_t scan = scheme + 1;
    while (scan < len && scan - scheme < 32 &&
           (is_ascii_alpha(data[scan]) || is_ascii_digit(data[scan]) || data[scan] == '+' || data[scan] == '.' ||
            data[scan] == '-')) {
        TH_WORK_STEP();
        scan++;
    }
    if (scan == len) {
        return MD_LT_OPEN;
    }
    if (data[scan] != ':' || scan - scheme < 2) {
        return MD_LT_TEXT;
    }
    scan++;
    while (scan < len && data[scan] > ' ' && data[scan] != '<' && data[scan] != '>' && data[scan] < MD_LT_BREAK) {
        TH_WORK_STEP();
        scan++;
    }
    if (scan == len) {
        return MD_LT_OPEN;
    }
    *after = scan + 1;
    return data[scan] == '>' ? MD_LT_DONE : MD_LT_TEXT;
}

static int md_lt_local(Py_UCS4 ch) {
    static const char local[] = ".!#$%&'*+/=?^_`{|}~-";
    return is_ascii_alpha(ch) || is_ascii_digit(ch) || (ch < 0x80 && memchr(local, (int)ch, sizeof(local) - 1) != NULL);
}

/* An email autolink (CommonMark 6.5) at the `<` at data[at], whose local part starts with the character after it:
   the domain's labels each start and end with a letter or digit and hold at most 63 characters. */
static int md_lt_email(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len, Py_ssize_t *after) {
    Py_ssize_t scan = at + 1;
    while (scan < len && md_lt_local(data[scan])) {
        TH_WORK_STEP();
        scan++;
    }
    if (scan == len) {
        return MD_LT_OPEN;
    }
    if (data[scan] != '@') {
        return MD_LT_TEXT;
    }
    Py_ssize_t label = 0;
    for (scan++; scan < len; scan++) {
        TH_WORK_STEP();
        Py_UCS4 ch = data[scan];
        int ends = label > 0 && data[scan - 1] != '-'; /* the label so far may end here */
        if (is_ascii_alpha(ch) || is_ascii_digit(ch) || (ch == '-' && label > 0)) {
            if (++label > 63) {
                return MD_LT_TEXT;
            }
        } else if (ch == '.' && ends) {
            label = 0;
        } else {
            *after = scan + 1;
            return ch == '>' && ends ? MD_LT_DONE : MD_LT_TEXT;
        }
    }
    return MD_LT_OPEN;
}

/* What the `<` at data[at] begins, read as each construct a reader tries there; a construct that some reader could
   still finish counts as open over one that another finishes. */
static int md_lt_at(md_lt_scan *scan, Py_ssize_t at, Py_ssize_t *after) {
    const Py_UCS4 *data = scan->data;
    if (at + 1 == scan->len) {
        return MD_LT_OPEN;
    }
    Py_ssize_t html_after = 0;
    Py_ssize_t uri_after = 0;
    Py_ssize_t email_after = 0;
    int html = md_lt_html(scan, at, &html_after);
    int uri = is_ascii_alpha(data[at + 1]) ? md_lt_uri(data, at, scan->len, &uri_after) : MD_LT_TEXT;
    int email = md_lt_local(data[at + 1]) ? md_lt_email(data, at, scan->len, &email_after) : MD_LT_TEXT;
    if (html == MD_LT_OPEN || uri == MD_LT_OPEN || email == MD_LT_OPEN) {
        return MD_LT_OPEN;
    }
    /* readers try autolinks first, and the two kinds never finish on the same text */
    *after = uri == MD_LT_DONE ? uri_after : email == MD_LT_DONE ? email_after : html_after;
    return uri == MD_LT_DONE || email == MD_LT_DONE || html == MD_LT_DONE ? MD_LT_DONE : MD_LT_TEXT;
}

/* Record, at the backtick at data[at], where the last backtick run of each length up to the next line ending that
   md_lt_mark_lines marked starts, so md_lt_code_close tells an opener that no closer follows without looking, as
   markdown-it does. Each stretch between marks is indexed once, from its first backtick. Returns 0 when the
   allocation fails. */
static int md_lt_index_runs(md_lt_scan *scan, Py_ssize_t at) {
    if (scan->last_run != NULL && at < scan->run_end) {
        return 1;
    }
    if (scan->last_run == NULL) {
        scan->last_run = PyMem_Malloc((size_t)(scan->len + 1) * sizeof(Py_ssize_t));
    }
    if (scan->last_run == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return 0;                 /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t end = at;
    while (end < scan->len && scan->data[end] < MD_LT_BREAK) {
        TH_WORK_STEP();
        end++;
    }
    scan->run_end = end;
    Py_ssize_t start = at;
    for (Py_ssize_t index = at; index <= end; index++) {
        TH_WORK_STEP();
        scan->last_run[index - at] = -1;
        if (index == end || scan->data[index] != '`') {
            scan->last_run[index - start] = start; /* a run of none lands on length 0, which no opener has */
            start = index + 1;
        }
    }
    return 1;
}

/* Where the code span opened by the backtick run of the given length at data[at] closes, or -1 when no run of that
   length follows. */
static Py_ssize_t md_lt_code_close(md_lt_scan *scan, Py_ssize_t at, Py_ssize_t run) {
    const Py_UCS4 *data = scan->data;
    if (scan->last_run[run] <= at) {
        return -1;
    }
    for (Py_ssize_t index = at + run;;) {
        Py_ssize_t start = index;
        while (index < scan->len && data[index] == '`') {
            TH_WORK_STEP();
            index++;
        }
        if (index - start == run) {
            return start;
        }
        index += index == start;
    }
}

/* The indexes of the `<` characters in a converter's result that begin an inline construct open at its end (see
   MD_LT_TEXT), read the way a reader walks inline content: a backslash escape and a code span hide what they hold, a
   finished construct hides the `<` inside it, and a `<` that begins an open one is followed by the text inside it,
   which escaping that `<` leaves to be read again. data is a copy of the result the scan may change: a reader takes
   U+0000 for U+FFFD (CommonMark 2.3), which a tag's name ends at and its value goes on past, so it is read as one.
   Sets *unmatched when a backtick run there has no closer. Returns their count, -1 when an allocation fails. */
static Py_ssize_t md_lt_open(Py_UCS4 *data, Py_ssize_t len, Py_ssize_t **open, int *unmatched) {
    for (Py_ssize_t index = 0; index < len; index++) {
        TH_WORK_STEP();
        data[index] = data[index] == 0 ? 0xFFFD : data[index];
    }
    *open = NULL;
    Py_ssize_t count = 0;
    Py_ssize_t cap = 0;
    md_lt_scan scan = {.data = data, .len = len};
    for (int kind = 0; kind < MD_LT_KINDS; kind++) {
        scan.from[kind] = len + 1;
    }
    for (Py_ssize_t at = 0; at < len;) {
        TH_WORK_STEP();
        Py_UCS4 ch = data[at];
        if (ch == '\\' && at + 1 < len && md_is_ascii_punct(data[at + 1])) {
            at += 2;
        } else if (ch == '`') {
            int indexed = md_lt_index_runs(&scan, at);
            if (!indexed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                count = -1; /* GCOVR_EXCL_LINE: allocation-failure path */
                break;      /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            Py_ssize_t run = at;
            while (run < len && data[run] == '`') {
                run++;
            }
            Py_ssize_t close = md_lt_code_close(&scan, at, run - at);
            *unmatched |= close < 0;
            at = close < 0 ? run : close + run - at;
        } else if (ch != '<') {
            at++;
        } else {
            Py_ssize_t after = at + 1;
            int kind = md_lt_at(&scan, at, &after);
            if (kind == MD_LT_OPEN && count == cap) {
                cap = cap * 2 + 4;
                Py_ssize_t *grown = PyMem_Realloc(*open, (size_t)cap * sizeof(Py_ssize_t));
                if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                    count = -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
                    break;           /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                *open = grown;
            }
            if (kind == MD_LT_OPEN) {
                (*open)[count++] = at;
            }
            at = kind == MD_LT_DONE ? after : at + 1;
        }
    }
    PyMem_Free(scan.last_run);
    return count;
}

/* Whether a link destination that a `](` in a converter's result opens is still open at its end (CommonMark 6.3): read
   as the parentheses after the last `(` that opened one balancing to none, which takes a title's parentheses and a
   space in it too, so it may answer open for a link a reader closes, never the reverse. */
static int md_destination_open(PyObject *result) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_ssize_t depth = 0;
    Py_UCS4 previous = 0;
    for (Py_ssize_t at = 0; at < len; at++) {
        TH_WORK_STEP();
        Py_UCS4 ch = PyUnicode_READ_CHAR(result, at);
        if (ch == '\\') {
            at++; /* an escaped character neither opens nor closes, and a backslash before anything else is text */
            ch = 0;
        } else if (ch == '(') {
            depth += depth > 0 || previous == ']';
        } else if (ch == ')' && depth > 0) {
            depth--;
        }
        previous = ch;
    }
    return depth > 0;
}

/* What the line from data[at] to end may be to a reader (CommonMark 4 and 5, GFM 4.10), read past the quote markers
   and list item markers it opens with: MD_LT_LINE for a block that ends the paragraph before it and ends with the
   line, an ATX heading, a code fence or a thematic break; MD_LT_MAYBE for one that ends the paragraph before it in
   some context, a container (a quote or list line may continue a quote's or item's paragraph), a setext underline, a
   table's delimiter row (a line of `|:-` and spaces); 0 for paragraph text. md_lt_mark_lines reads HTML blocks. For a
   code fence sets *head to where it starts, *fence to its length and *bare when only spaces follow it, as a closing
   fence does; *fence is 0 for any other line. Sets *row to whether the line is a delimiter row with a pipe in it, after
   which the lines may be table rows, and *contained to whether a container marker opens the line. A block past such a
   marker is MD_LT_MAYBE at most: the marker may not start a container where the line stands (`2.` does not interrupt a
   paragraph), and where it does, the lines after it continue the container only as its marker or indentation goes on.
   whole says the line is complete: the text written next joins a result's last line, which a rule of `-*_=` then no
   longer is, nor a backtick fence once that text puts a backtick in its info string. */
enum { MD_LT_MAYBE = 1, MD_LT_LINE };

static int md_lt_block_line(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end, int whole, Py_ssize_t *head,
                            Py_ssize_t *fence, int *bare, int *row, int *contained) {
    static const char rules[] = "-*_=";
    Py_ssize_t other[sizeof(rules) - 1]; /* the last character that is neither a space nor the rule's */
    int table = 1;                       /* every character is one a delimiter row holds */
    int pipe = 0;
    for (size_t rule = 0; rule < sizeof(rules) - 1; rule++) {
        other[rule] = at - 1;
    }
    for (Py_ssize_t index = at; index < end; index++) {
        TH_WORK_STEP();
        Py_UCS4 ch = data[index];
        int space = ch == ' ' || ch == '\t';
        for (size_t rule = 0; rule < sizeof(rules) - 1; rule++) {
            other[rule] = space || ch == (Py_UCS4)rules[rule] ? other[rule] : index;
        }
        table &= ch == '|' || ch == ':' || ch == '-' || space;
        pipe |= ch == '|';
    }
    *row = table && pipe;
    *fence = 0;
    *contained = 0;
    int kind = 0;
    int line = MD_LT_LINE; /* what a block of one line counts as past the markers read so far */
    for (;;) {
        for (Py_ssize_t indent = 0; indent < 3 && at < end && data[at] == ' '; indent++) {
            at++;
        }
        if (at == end) {
            return kind;
        }
        Py_UCS4 first = data[at];
        const char *rule = first > 0 && first < 0x80 ? strchr(rules, (int)first) : NULL;
        if (whole && rule != NULL && other[rule - rules] < at) {
            return first == '=' ? MD_LT_MAYBE : line;
        }
        Py_ssize_t run = at;
        while (run < end && (is_ascii_digit(first) ? is_ascii_digit(data[run]) : data[run] == first)) {
            run++;
        }
        Py_UCS4 mark = 0;
        if (((first == '`' && whole) || first == '~') && md_fence_run(data, at, end, &mark) > 0) {
            *head = at;
            *fence = run - at;
            while (run < end && (data[run] == ' ' || data[run] == '\t')) {
                run++;
            }
            *bare = run == end;
            return line;
        }
        if (first == '#') {
            return run - at <= 6 && (run == end ? whole : data[run] == ' ' || data[run] == '\t') ? line : kind;
        }
        if (table && first != ' ' && first != '\t') {
            return MD_LT_MAYBE;
        }
        Py_ssize_t marker =
            at; /* past a quote marker, or a list item marker: `-+*`, or one to nine digits and `.` or `)` */
        if (first == '>') {
            marker = at + 1;
        } else if (is_ascii_digit(first) && run - at <= 9 && run < end && (data[run] == '.' || data[run] == ')')) {
            marker = run + 1;
        } else if ((first == '-' || first == '+' || first == '*') && run == at + 1) {
            marker = run;
        }
        if (marker == at || (first != '>' && marker < end && data[marker] != ' ' && data[marker] != '\t')) {
            return kind;
        }
        at = marker + (marker < end && (data[marker] == ' ' || data[marker] == '\t'));
        kind = line = MD_LT_MAYBE;
        *contained = 1;
    }
}

/* Whether the code fence that md_lt_block_line found at data[head] on the line from data[start] opens where
   md_container_end and md_fence_continues read the containers before it: up to three spaces past the markers that
   md_container_end takes. A tab after a marker or an ordered marker other than `1.` and `1)` falls outside that, and
   the fence is then read as text. */
static int md_fence_head(const Py_UCS4 *data, Py_ssize_t start, Py_ssize_t head, Py_ssize_t end) {
    Py_ssize_t body = md_container_end(data, start, end);
    while (body < head && head - body <= 3 && data[body] == ' ') {
        TH_WORK_STEP();
        body++;
    }
    return body == head;
}

/* Whether the line content from data[body] to end closes a code fence of length characters of mark (CommonMark 4.5):
   up to three spaces, a run of mark at least as long, and only spaces or tabs after it. */
static int md_fence_closes(const Py_UCS4 *data, Py_ssize_t body, Py_ssize_t end, Py_UCS4 mark, Py_ssize_t length) {
    for (int indent = 0; indent < 3 && body < end && data[body] == ' '; indent++) {
        body++;
    }
    Py_UCS4 found = 0;
    Py_ssize_t run = md_fence_run(data, body, end, &found);
    for (body += run; body < end && (data[body] == ' ' || data[body] == '\t'); body++) {
        TH_WORK_STEP();
    }
    return found == mark && run >= length && body == end;
}

/* Prepare md_lt_open's copy of a converter's result for a scan that walks it as one paragraph. A line ending that
   ends the paragraph becomes MD_LT_END: one next to a block of one line (MD_LT_LINE); one that may end it becomes
   MD_LT_BREAK: one before a line that may open a block, and one after a line that may be a table row. A result in
   link text or a heading holds none (md_leave_converter); in a table cell, which the writer puts on one line, each
   becomes the space it turns into. The lines of a code fence and of an HTML block of start conditions 1 to 6, which a
   reader copies out without reading inline constructs, become spaces, as long as no line before has opened with a
   container marker: a fence or block inside a quote or list item ends where its container does, which a lazy line, a
   blank line or an outdented line may bring about (CommonMark 5.1, 5.2), so from such a line on the lines are read as
   text, where a `<` left open is escaped even if a reader keeps it in code. A fence that opens with a container
   marker counts while its lines go on in that container (md_fence_continues). A fence or block opener indented by one
   space at most closes every container before it, as no list item's content starts that far left and neither may be
   a lazy line, so the lines are read for blocks again from there. A fence opener indented further, after such a line,
   may sit in a list item: it counts while the lines after it keep its indentation, which ends it no later than a
   reader does. Once a fence ends that way, or an HTML block opens on such an indented line, which a reader may put at
   the top level, the reading may have lost track of a fence or block that a reader still has open, and no line after
   is read as code or raw HTML. So it is for every later result once one ends inside a fence or HTML block, as the
   reader keeps that open across the text between and a later result's line may close it (raw_lost). An HTML block
   this reading does not take as raw, one past a container marker or the indentation of a list item, or one of start
   condition 7, may still hold the lines for a reader: one of conditions 1 to 5 makes the reading lost too, and one of
   6 or 7 keeps lines from opening a fence or block up to the next blank line. starts says the result begins its line,
   so its first line may open a block too. */
static void md_lt_mark_lines(md_ctx *ctx, Py_UCS4 *text, Py_ssize_t len, int starts) {
    int row = 0;
    int before = 0; /* what the line before may be */
    Py_UCS4 fence = 0;
    Py_ssize_t fence_len = 0;
    Py_ssize_t fence_lead = 0; /* the containers the fence's opener opens, as md_fence_continues reads them */
    Py_ssize_t fence_body = 0;
    int html = 0;                  /* the start condition of the HTML block the lines are in, or 0 */
    int nested = ctx->html_nested; /* a line, or an earlier result's, has opened with a container marker */
    int lost = ctx->raw_lost; /* a fence or HTML block may hold the lines without this reading knowing where it ends */
    int held = 0; /* a block of start condition 6 or 7 that this reading does not follow may hold the lines */
    for (Py_ssize_t start = 0; start <= len;) {
        Py_ssize_t end = start;
        while (end < len && text[end] != '\n') {
            TH_WORK_STEP();
            end++;
        }
        if (ctx->in_cell) {
            if (end < len) {
                text[end] = ' ';
            }
            start = end + 1;
            continue;
        }
        int opens = start > 0 || starts; /* the line starts where a block may */
        Py_ssize_t head = start;
        Py_ssize_t run = 0;
        int bare = 0;
        int delimiter = 0;
        int contained = 0;
        int kind =
            opens ? md_lt_block_line(text, start, end, end < len, &head, &run, &bare, &delimiter, &contained) : 0;
        Py_ssize_t lead = start;
        while (lead < end && lead - start < 3 && text[lead] == ' ') {
            lead++;
        }
        Py_ssize_t after = lead;
        Py_ssize_t body = fence != 0 ? md_fence_continues(text, fence_lead, fence_body, start, end) : -1;
        lost |= fence != 0 && body < 0;
        fence = body >= 0 ? fence : 0;
        int raw = fence != 0 || html != 0; /* code or raw HTML */
        int inside = raw;                  /* its container markers are code */
        if (fence != 0) {
            fence = end < len && md_fence_closes(text, body, end, fence, fence_len) ? 0 : fence;
        } else if (html >= 6) {
            raw = md_html_skip_space(text, start, end) < end; /* a blank line ends the block */
            html = raw ? html : 0;
        } else if (html != 0) {
            html = md_html_block_ends(text, start, end, html) ? 0 : html;
        } else if (!lost && !held && run > 0 && md_fence_head(text, start, head, end) && !(nested && contained)) {
            fence = text[head];
            fence_len = run;
            fence_lead = start;
            nested &= lead - start > 1;
            fence_body = nested ? lead : md_container_end(text, start, end);
            raw = 1;
        } else if (!lost && !held && !(nested && lead - start > 1) && opens && !contained &&
                   (html = md_html_block_start(text, lead, end, 1, &after)) < 7) {
            raw = html != 0;
            nested &= !raw;
            html = html > 0 && html < 6 && md_html_block_ends(text, after, end, html) ? 0 : html;
        } else {
            html = 0; /* a lone tag (start condition 7) may not end the paragraph before it */
        }
        if (!raw && opens) {
            /* a block that opens past a container marker, or past the indentation of a list item an earlier line
               may have opened, ends with that container, at a line this reading cannot place; one of start
               condition 7 may stand where it cannot interrupt a paragraph. Either may hold the lines after it. */
            Py_ssize_t past = lead;
            int block =
                md_html_block_start(text, md_html_line_head(text, start, end, end < len), end, end < len, &past);
            lost |= block > 0 && block < 6;
            held |= block >= 6;
            html = 0;
        }
        held &= md_html_skip_space(text, start, end) < end; /* a blank line ends both */
        nested |= contained && !inside;
        if (raw) {
            kind = MD_LT_LINE;
            /* the opener's container markers stay for md_fence_continues to read the lines after it against; they
               hold no `<` and follow a line ending that ends whatever was open */
            for (Py_ssize_t index = fence != 0 && fence_lead == start ? fence_body : start; index < end; index++) {
                text[index] = ' ';
            }
        }
        if (start > 0 && (before == MD_LT_LINE || kind == MD_LT_LINE)) {
            text[start - 1] = MD_LT_END;
        } else if (start > 0 && (kind != 0 || row)) {
            text[start - 1] = MD_LT_BREAK;
        }
        row |= delimiter && !raw;
        before = kind;
        start = end + 1;
    }
    ctx->raw_lost |= fence != 0 || html != 0;
}

/* Escape each `<` at the given output offsets, in ascending order, with one pass over the text after the first. */
static void md_escape_open(md_ctx *ctx, const Py_ssize_t *open, Py_ssize_t count) {
    sbuf_reserve(&ctx->out, count);
    if (ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;            /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    md_forget_label_walks(ctx);
    Py_UCS4 *data = ctx->out.data;
    Py_ssize_t end = ctx->out.len;
    Py_ssize_t origin = ctx->origin_count;
    for (Py_ssize_t index = count; index > 0; index--) {
        Py_ssize_t from = open[index - 1];
        memmove(&data[from + index], &data[from], (size_t)(end - from) * sizeof(Py_UCS4));
        data[from + index - 1] = '\\';
        while (origin > ctx->origin_base && ctx->origins[origin - 1].at > from) {
            TH_WORK_STEP();
            ctx->origins[--origin].at += index;
        }
        end = from;
    }
    ctx->out.len += count;
}

/* The characters md_leave_converter reads a converter's result for, as bits: one pass over the result finds which it
   holds, and the passes that look for any it lacks are skipped. */
enum {
    MD_RESULT_LT = 1,
    MD_RESULT_TICK = 2,
    MD_RESULT_TILDE = 4,
    MD_RESULT_NEWLINE = 8,
    MD_RESULT_BRACKET = 16,
    MD_RESULT_PAREN = 32,
    MD_RESULT_LINK = MD_RESULT_BRACKET | MD_RESULT_PAREN, /* a `](` may open a link destination */
    MD_RESULT_RETURN = 64,
    MD_RESULT_COLON = 128,
};

static const uint8_t MD_RESULT_CHARS[128] = {
    ['<'] = MD_RESULT_LT,      ['`'] = MD_RESULT_TICK,  ['~'] = MD_RESULT_TILDE,   ['\n'] = MD_RESULT_NEWLINE,
    [']'] = MD_RESULT_BRACKET, ['('] = MD_RESULT_PAREN, ['\r'] = MD_RESULT_RETURN, [':'] = MD_RESULT_COLON,
};

static unsigned md_result_chars(PyObject *result) {
    int kind = PyUnicode_KIND(result);
    const void *data = PyUnicode_DATA(result);
    unsigned seen = 0;
    for (Py_ssize_t at = 0; at < PyUnicode_GET_LENGTH(result); at++) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, at);
        seen |= ch < 0x80 ? MD_RESULT_CHARS[ch] : 0;
    }
    return seen;
}

/* Hand the rendered children to the converter and splice in what it returns. The
   walk never begins a block with whitespace, so only a trailing hard break and
   whitespace are trimmed off the children's Markdown. */
/* What the writer puts after a converter's result could finish Markdown the result leaves open: a backtick run
   closes on an escaped backtick, since a backslash is literal in a code span; a `)` ends a link destination after
   `](`; a name or number after an `&` completes a character reference. Which of them are open is not worked out:
   the writer spells the closer another way that renders the same, for the rest of the paragraph. */
static void md_note_open_syntax(md_ctx *ctx, PyObject *result, unsigned seen, int after_bracket) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    if (seen & MD_RESULT_TICK) {
        ctx->code_open = 1;
    }
    if (after_bracket) {
        ctx->escape_mask |= MD_CH_PAREN;
        ctx->run_stop |= MD_CH_PAREN;
    }
    for (Py_ssize_t at = (seen & MD_RESULT_LINK) == MD_RESULT_LINK ? PyUnicode_FindChar(result, ']', 0, len, 1) : -1;
         at >= 0 && at + 1 < len; at = PyUnicode_FindChar(result, ']', at + 1, len, 1)) {
        if (PyUnicode_READ_CHAR(result, at + 1) == '(') {
            ctx->escape_mask |= MD_CH_PAREN;
            ctx->run_stop |= MD_CH_PAREN;
            break;
        }
    }
    ctx->amp_open = 1;
}

/* Where each place a reader may stand in the links goes on the character ch, which escaped says a backslash escapes. */
static inline void md_link_step(md_hold *link, Py_UCS4 ch, int escaped) {
    unsigned places = link->places;
    int space = !escaped && (ch == ' ' || ch == '\t' || ch == '\n');
    int open = !escaped && ch == '(';
    int close = !escaped && ch == ')';
    if (places == MD_LINK_BARE && !space && (!close || link->most > 0)) {
        /* in a bare destination, all but whitespace and a `)` that closes no parenthesis keep it one */
        link->least = close ? (link->least > 0 ? link->least - 1 : 0) : link->least + open;
        link->most += open - close;
        return;
    }
    unsigned next = 0;
    Py_ssize_t least = PY_SSIZE_T_MAX;
    Py_ssize_t most = -1;
    if (places & MD_LINK_START) {
        if (space) {
            next |= MD_LINK_START;
        } else if (!escaped && ch == '<') {
            /* the writer may escape a `<` that it finds a tag left open after, which makes a bare destination */
            next |= MD_LINK_ANGLE | MD_LINK_BARE;
            least = most = 0;
        } else if (!close) {
            next |= MD_LINK_BARE;
            least = most = open;
        }
    }
    if (places & MD_LINK_BARE) {
        if (space) {
            next |= link->least == 0 ? MD_LINK_SPACED : 0; /* with parentheses open, whitespace fails it */
        } else if (close) {
            if (link->most > 0) {
                next |= MD_LINK_BARE;
                least = link->least > 0 ? link->least - 1 : 0;
                most = link->most - 1;
            }
        } else {
            next |= MD_LINK_BARE;
            least = Py_MIN(least, link->least + open);
            most = Py_MAX(most, link->most + open);
        }
    }
    if ((places & MD_LINK_ANGLE) && (escaped || ch != '\n')) {
        next |= !escaped && ch == '>' ? MD_LINK_TIGHT : MD_LINK_ANGLE;
    }
    if ((places & (MD_LINK_TIGHT | MD_LINK_SPACED)) && space) {
        next |= MD_LINK_SPACED;
    }
    if ((places & MD_LINK_SPACED) && !escaped) {
        next |= ch == '"' ? MD_LINK_DOUBLE : ch == '\'' ? MD_LINK_SINGLE : open ? MD_LINK_PAREN : 0;
    }
    if (places & MD_LINK_DOUBLE) {
        next |= !escaped && ch == '"' ? MD_LINK_TITLED : MD_LINK_DOUBLE;
    }
    if (places & MD_LINK_SINGLE) {
        next |= !escaped && ch == '\'' ? MD_LINK_TITLED : MD_LINK_SINGLE;
    }
    if ((places & MD_LINK_PAREN) && !open) {
        next |= close ? MD_LINK_TITLED : MD_LINK_PAREN;
    }
    if ((places & MD_LINK_TITLED) && space) {
        next |= MD_LINK_TITLED;
    }
    link->places = next;
    link->least = least;
    link->most = most;
    link->ticks = next != 0 ? link->ticks : 0;
}

/* What an ASCII character is to md_link_read: 0 for plain text, a run of which past a plain character steps every hold
   to where the first left it, and apart from that a parenthesis or another character it reads as more than text. */
enum { MD_LC_OTHER = 1, MD_LC_OPEN, MD_LC_CLOSE };

static const uint8_t MD_LINK_MARKS[128] = {
    ['\\'] = MD_LC_OTHER, ['`'] = MD_LC_OTHER,  ['<'] = MD_LC_OTHER,  ['>'] = MD_LC_OTHER,  ['('] = MD_LC_OPEN,
    [')'] = MD_LC_CLOSE,  ['['] = MD_LC_OTHER,  [']'] = MD_LC_OTHER,  ['"'] = MD_LC_OTHER,  ['\''] = MD_LC_OTHER,
    [' '] = MD_LC_OTHER,  ['\t'] = MD_LC_OTHER, ['\r'] = MD_LC_OTHER, ['\n'] = MD_LC_OTHER,
};

static inline unsigned md_link_class(Py_UCS4 ch) {
    return ch < 0x80 ? MD_LINK_MARKS[ch] : 0;
}

/* The holds that hold a link, one bit each. */
static inline unsigned md_link_live(const md_link *link) {
    unsigned live = 0;
    for (int index = 0; index < MD_HOLDS; index++) {
        live |= (unsigned)(link->hold[index].places != 0) << index;
    }
    return live;
}

/* Whether a backtick run read may still open a code span: one the paragraph holds, or one before or in a link held. */
static int md_link_waiting(const md_link *link) {
    uint32_t runs = link->runs;
    for (int index = 0; index < MD_HOLDS; index++) {
        runs |= link->hold[index].ticks | link->hold[index].inner;
    }
    return runs != 0;
}

/* Whether a reader may stand in any link. */
static int md_link_alive(const md_link *link) {
    return md_link_held(link) != 0;
}

/* Add the links held in from to those in into, and empty from. */
static void md_hold_merge(md_hold *into, md_hold *from) {
    if (from->places == 0) {
        return;
    }
    if (into->places == 0) {
        *into = *from;
    } else {
        int bare = into->places & MD_LINK_BARE;
        int other = from->places & MD_LINK_BARE;
        into->least = !other ? into->least : !bare ? from->least : Py_MIN(into->least, from->least);
        into->most = !other ? into->most : !bare ? from->most : Py_MAX(into->most, from->most);
        into->places |= from->places;
        into->origin = into->origin == from->origin ? into->origin : -1;
        into->opener = into->opener < 0 || from->opener < 0 ? -1 : Py_MIN(into->opener, from->opener);
        into->ticks |= from->ticks;
        into->inner |= from->inner;
    }
    *from = (md_hold){0};
}

/* The writer's text is read: the links held clean where it went into a destination now hold it. In a title, or past
   the destination, it leaves the URL the converter's own. */
static void md_link_cross_holds(md_link *link) {
    for (int index = MD_HOLD_CLEAN; index <= MD_HOLD_TITLE; index++) {
        md_hold *clean = &link->hold[index];
        md_hold crossed = *clean;
        crossed.places &= MD_LINK_DESTINATION;
        clean->places &= ~(unsigned)MD_LINK_DESTINATION;
        if (clean->places == 0) {
            *clean = (md_hold){0};
        }
        int into = index == MD_HOLD_TITLE ? MD_HOLD_TITLE_HELD : crossed.opener >= 0 ? MD_HOLD_NEW : MD_HOLD_OLD;
        md_hold_merge(&link->hold[into], &crossed);
    }
}

/* Drop every link held, and the backtick runs and `<` that wait for a close: the paragraph ends. */
static void md_link_drop(md_link *link) {
    for (int index = 0; index < MD_HOLDS; index++) {
        link->hold[index] = (md_hold){0};
    }
    link->runs = 0;
    link->tag = 0;
}

/* Whether a `)` ends a link at one of the places a reader may stand in them. */
static int md_link_ends(const md_hold *link) {
    return (link->places & (MD_LINK_START | MD_LINK_TIGHT | MD_LINK_SPACED | MD_LINK_TITLED)) != 0 ||
           ((link->places & MD_LINK_BARE) && link->least == 0);
}

/* The column past ch, which stands at column col: a tab reaches the next multiple of four. */
static Py_ssize_t md_column(Py_ssize_t col, Py_UCS4 ch) {
    return ch == '\t' ? col + 4 - col % 4 : col + 1;
}

/* The columns the spaces and tabs data starts with take, standing from column start on, with in *at where they end,
   before end. */
static Py_ssize_t md_lead_columns(const Py_UCS4 *data, Py_ssize_t end, Py_ssize_t start, Py_ssize_t *at) {
    Py_ssize_t col = start;
    Py_ssize_t index = 0;
    for (; index < end && (data[index] == ' ' || data[index] == '\t'); index++) {
        col = md_column(col, data[index]);
    }
    *at = index;
    return col - start;
}

/* The column the content of the innermost list item the line is in starts at, 0 outside one. */
static Py_ssize_t md_item(const md_link *link) {
    return link->depth > 0 ? link->items[link->depth - 1] : 0;
}

/* The column a line's blocks start at: the innermost list item's content, or past the container prefix and quote
   markers, whichever is further. */
static Py_ssize_t md_block_col(const md_link *link) {
    return Py_MAX(md_item(link), link->line_col);
}

/* Leave the list items a line indented lead columns is outside of. */
static void md_item_leave(md_link *link, Py_ssize_t lead) {
    while (link->depth > 0 && lead < link->items[link->depth - 1]) {
        link->depth--;
    }
    link->items_lost &= link->depth > 0;
}

/* Whether the line whose head link holds ends the paragraph before it wherever it stands (CommonMark 4, 5): a blank
   line, or past up to three spaces a block that may interrupt a paragraph: a code fence, an ATX heading, a thematic
   break or setext underline, a list item that is not empty, with `1` for an ordered one, or an HTML block of start
   condition 1 to 6. A code fence or HTML block it opens goes in link->raw. whole says a newline ended the line; short
   of that, the text read next may still make it a paragraph line, so only a line its head already settles counts. A
   line read here as going on with the paragraph keeps a link open longer, where a `)` it escapes renders as one. */
static int md_line_ends_paragraph(md_link *link, int whole) {
    const Py_UCS4 *data = link->head;
    Py_ssize_t end = link->head_len;
    int full = end == MD_LINK_HEAD;
    whole &= !(full && link->line_mixed); /* only the head is read once the rest decides */
    Py_ssize_t at = 0;
    /* columns count from the line's start, the container prefix and quote markers before line_col included, the way
       list items are recorded, so an item the writer opened and one a result opens compare alike */
    Py_ssize_t lead = link->line_col + md_lead_columns(data, end, link->line_col, &at);
    if (at == end) {
        link->depth -= whole && link->item_empty;
        link->item_empty &= !whole;
        link->between |= whole;
        return whole;
    }
    /* a line indented less than a list item's content leaves it, but as a paragraph's lazy line, or a block it starts
     */
    int outside = lead < md_item(link);
    if (link->between) {
        md_item_leave(link, lead);
    }
    link->item_empty = 0;
    if (!link->items_lost && lead - md_block_col(link) >= 4) {
        link->raw = link->between ? MD_RAW_INDENT : MD_RAW_NONE; /* indented code does not interrupt a paragraph */
        return link->between;
    }
    int opened = 0; /* an item opened on this line, whose content opens a block of its own */
    for (;;) {
        Py_UCS4 first = data[at];
        Py_ssize_t after = at;
        int html = md_html_block_start(data, at, end, 0, &after);
        if ((html >= 2 && html <= 5) || ((html == 1 || html == 6) && (after < end || whole))) {
            link->raw = MD_RAW_HTML;
            link->html = html;
            link->between = 1;
            md_item_leave(link, lead);
            return 1;
        }
        Py_UCS4 mark = 0;
        Py_ssize_t fence =
            first == '~' || (first == '`' && whole && !link->line_tick) ? md_fence_run(data, at, end, &mark) : 0;
        if (fence > 0) {
            link->raw = MD_RAW_FENCE;
            link->fence = mark;
            link->fence_len = fence;
            link->between = 1;
            md_item_leave(link, lead);
            return 1;
        }
        Py_ssize_t run = at;
        while (run < end && data[run] == first) {
            run++;
        }
        if (first == '#') {
            link->line_single =
                run - at <= 6 && (run == end ? whole && !link->line_content : data[run] == ' ' || data[run] == '\t');
            link->between |= link->line_single;
            if (link->line_single) {
                md_item_leave(link, lead);
            }
            link->between &= link->line_single || !opened;
            return link->line_single || opened;
        }
        /* a thematic break: three or more of `-`, `*` or `_`, spaces and tabs between them; a setext underline, which
           only a paragraph has: a run of `=` or `-` with nothing but spaces and tabs after it. A break wins over an
           item */
        int rule = 0;
        int underline = 0;
        if (whole && (first == '-' || first == '*' || first == '_' || first == '=')) {
            Py_ssize_t count = 0;
            int other = 0;
            int spaced = 0;
            int gap = 0;
            for (Py_ssize_t index = at; index < end; index++) {
                other |= data[index] != first && data[index] != ' ' && data[index] != '\t';
                gap |= spaced && data[index] == first;
                spaced |= data[index] != first;
                count += data[index] == first;
            }
            rule = !other && first != '=' && (count >= 3 || full);
            underline = !other && !gap && !link->between && (first == '=' || first == '-');
        }
        if (rule || underline) {
            link->between = 1;
            if (rule) {
                md_item_leave(link, lead);
            }
            return 1;
        }
        /* a list item (CommonMark 5.2): a bullet, or one to nine digits and `.` or `)`, W columns wide, then whitespace
           or the line's end. Its content starts past N columns of whitespace, at W + N when N is 1 to 4, and at W + 1
           when N is 5 or more, where the rest is indented code, or when the item starts with a blank line. One
           interrupts a paragraph only when it holds content and, ordered, starts at 1; one left of the item the line is
           in is its sibling. Its content opens a block of its own, an item among them */
        Py_ssize_t digits = at;
        while (digits < end && digits - at < 9 && is_ascii_digit(data[digits])) {
            digits++;
        }
        int ordered = digits > at && digits < end && (data[digits] == '.' || data[digits] == ')');
        Py_ssize_t marker = ordered ? digits + 1 : data[at] == '-' || data[at] == '+' || data[at] == '*' ? at + 1 : at;
        if (marker == at || (marker == end ? !whole : data[marker] != ' ' && data[marker] != '\t')) {
            link->between &= !opened;
            return opened;
        }
        Py_ssize_t col = lead + marker - at;
        Py_ssize_t content = col;
        Py_ssize_t index = marker;
        for (; index < end && (data[index] == ' ' || data[index] == '\t'); index++) {
            content = md_column(content, data[index]);
        }
        int blank = index == end && !link->line_content;
        Py_ssize_t zeros = at;
        while (zeros + 1 < digits && data[zeros] == '0') {
            zeros++;
        }
        int one = !ordered || (digits - zeros == 1 && data[zeros] == '1'); /* the number is 1, which `01.` is too */
        if (!(index < end || whole || link->line_content) || !(opened || link->between || outside || (!blank && one))) {
            link->between &= !opened;
            return opened;
        }
        int code = !blank && content - col >= 5;
        md_item_leave(link, lead);
        link->items_lost |= link->depth == MD_LINK_ITEMS;
        link->depth -= link->depth == MD_LINK_ITEMS;
        link->items[link->depth++] = blank || code ? col + 1 : content;
        link->item_empty = blank;
        link->raw = code ? MD_RAW_INDENT : MD_RAW_NONE;
        link->between = blank || code;
        opened = 1;
        if (blank || code || index == end) {
            return 1;
        }
        at = index;
        lead = content;
        link->between = 1; /* the item's content opens a block of its own */
    }
}

/* Whether the characters folded into tail end with key. */
static int md_tail_ends(const Py_UCS4 *tail, const char *key) {
    size_t size = strlen(key);
    for (size_t index = 0; index < size; index++) {
        if (tail[12 - size + index] != (Py_UCS4)(unsigned char)key[index]) {
            return 0;
        }
    }
    return 1;
}

/* md_link_line for a line that may open or end a block. */
static TH_NOINLINE void md_link_line_read(md_link *link, const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len) {
    for (; at < len && data[at] != '\n'; at++) {
        TH_WORK_STEP();
        Py_UCS4 ch = data[at];
        int space = ch == ' ' || ch == '\t';
        memmove(link->tail, link->tail + 1, sizeof(link->tail) - sizeof(link->tail[0]));
        link->tail[11] = ch < 0x80 ? (Py_UCS4)tolower((int)ch) : ch;
        /* every end an HTML block's line may hold ends with `>` */
        for (int kind = 2; ch == '>' && kind <= 5; kind++) {
            link->line_ends |= md_tail_ends(link->tail, MD_HTML_BLOCK_ENDS[kind]) << kind;
        }
        for (size_t index = 0; ch == '>' && index < sizeof(MD_HTML_RAW_ENDS) / sizeof(MD_HTML_RAW_ENDS[0]); index++) {
            link->line_ends |= md_tail_ends(link->tail, MD_HTML_RAW_ENDS[index]) << 1;
        }
        int closer = link->line_closer;
        link->line_closer = closer == MD_CLOSER_INDENT && ch == ' ' && link->head_len < 3 ? MD_CLOSER_INDENT
                            : closer <= MD_CLOSER_RUN && ch == link->fence                ? MD_CLOSER_RUN
                            : closer >= MD_CLOSER_RUN && closer != MD_CLOSER_NOT && space ? MD_CLOSER_SPACE
                                                                                          : MD_CLOSER_NOT;
        link->closer_len += link->line_closer == MD_CLOSER_RUN;
        if (link->head_len < MD_LINK_HEAD) {
            link->head[link->head_len++] = ch;
            continue;
        }
        Py_ssize_t lead = 0;
        while (lead < MD_LINK_HEAD - 1 && (link->head[lead] == ' ' || link->head[lead] == '\t')) {
            lead++;
        }
        link->line_tick |= ch == '`';
        link->line_content |= !space;
        link->line_mixed |= !space && ch != link->head[lead];
    }
    int whole = at < len;
    if (link->line_doubt && link->raw == MD_RAW_INDENT) {
        /* a code block an indented line opened goes on over lines indented as far, and blank ones */
        Py_ssize_t blank = 0;
        int indented =
            !link->items_lost &&
            link->line_col + md_lead_columns(link->head, link->head_len, link->line_col, &blank) - md_block_col(link) >=
                4;
        link->raw = indented || blank == link->head_len ? MD_RAW_INDENT : MD_RAW_NONE;
        link->line_doubt = link->raw == MD_RAW_NONE || (!indented && !whole);
    }
    int doubt = link->line_doubt && link->raw == MD_RAW_NONE;
    int ends = doubt && md_line_ends_paragraph(link, whole);
    /* the line goes on with a paragraph, or opens one, once it ends, or once its head is past what any block start
       needs, but for a run of `=` or `-` that may still underline the line before */
    int run = link->head_len == MD_LINK_HEAD && !link->line_mixed;
    for (Py_ssize_t index = 0; run && index < MD_LINK_HEAD; index++) {
        Py_UCS4 ch = link->head[index];
        run = ch == ' ' || ch == '\t' || ch == '=' || ch == '-';
    }
    link->between = doubt && (whole || (link->head_len == MD_LINK_HEAD && !run)) && !ends ? 0 : link->between;
    if (ends) {
        md_link_drop(link);
        link->quotes = link->line_quotes;
        link->line_doubt = 0;
        link->line_closer = MD_CLOSER_NOT; /* the line that opens a code fence does not close it */
    }
    /* a full head past which the line holds another character decides it: a paragraph's line, read no further */
    int decided = doubt && !ends && link->head_len == MD_LINK_HEAD && link->line_mixed;
    link->line_doubt &= !whole && !decided && (link->raw == MD_RAW_NONE || link->raw == MD_RAW_INDENT);
    link->line_open = !whole;
    if (!whole || link->raw == MD_RAW_NONE || link->raw == MD_RAW_INDENT) {
        return;
    }
    if (link->raw == MD_RAW_FENCE) {
        link->raw = link->line_closer >= MD_CLOSER_RUN && link->line_closer != MD_CLOSER_NOT &&
                            link->closer_len >= link->fence_len
                        ? MD_RAW_NONE
                        : MD_RAW_FENCE;
    } else if (link->html >= 6) {
        Py_ssize_t blank = 0;
        while (blank < link->head_len && (link->head[blank] == ' ' || link->head[blank] == '\t')) {
            blank++;
        }
        link->raw = blank == link->head_len && !link->line_content ? MD_RAW_NONE : MD_RAW_HTML;
    } else {
        link->raw = link->line_ends >> link->html & 1 ? MD_RAW_NONE : MD_RAW_HTML;
    }
}

/* Read the line at data[at] into link's line up to its newline or len, and settle what the line does once that is
   known: one that opens a block ends the paragraph and every link open in it, and one in a code block or HTML block
   may end that block. The caller starts the next line at the newline, and reads no line in a table cell, whose
   newlines end none: a cell's text starts with no link open. Returns 1 when the line is a paragraph's that is no
   block start, whose end the caller finds, and whose reading up to there it charges, leaving the line open until
   then. */
static inline int md_link_line(md_link *link, const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len) {
    if (!link->line_doubt && link->raw == MD_RAW_NONE) {
        return 1; /* nothing in a paragraph's line that is no block start counts before its end */
    }
    md_link_line_read(link, data, at, len);
    return 0;
}

/* Start a line in link at data[at], past prefix: the container prefix the writer puts at the head of its lines, and
   past block quote markers, which a reader takes as no text of the line whether they go on with a quote or open one.
   Returns where the line's text starts. */
static Py_ssize_t md_link_new_line(md_link *link, const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len,
                                   const sbuf *prefix) {
    Py_ssize_t from = at;
    /* GCOVR_EXCL_BR_START: the writer puts the whole prefix down before any read reaches it; at < len guards the read */
    for (Py_ssize_t index = 0; prefix != NULL && index < prefix->len && at < len && data[at] == prefix->data[index];
         index++) {
        /* GCOVR_EXCL_BR_STOP */
        TH_WORK_STEP();
        at++;
    }
    link->line_quotes = 0;
    for (Py_ssize_t quote = at;; at = quote) {
        while (quote < len && quote - at < 3 && data[quote] == ' ') {
            TH_WORK_STEP();
            quote++;
        }
        if (quote == len || data[quote] != '>') {
            break;
        }
        quote += 1 + (quote + 1 < len && data[quote + 1] == ' ');
        link->line_quotes++;
    }
    /* a result's line stands past the prefix the writer puts before it, which the writer's own lines hold */
    link->line_col = prefix == NULL ? link->margin : 0;
    for (Py_ssize_t index = from; index < at; index++) {
        TH_WORK_STEP();
        link->line_col = md_column(link->line_col, data[index]);
    }
    link->line_open = 1;
    link->line_doubt = 1;
    link->line_single = 0;
    link->line_tick = 0;
    link->line_content = 0;
    link->line_mixed = 0;
    link->line_ends = 0;
    link->line_closer = MD_CLOSER_INDENT;
    link->closer_len = 0;
    link->head_len = 0;
    memset(link->tail, 0, sizeof(link->tail));
    return at;
}

/* Append value to the index list items of *count entries and room for *room, which starts out as the caller's start,
   moved to a new buffer once it outgrows that. Returns -1 when it fails to grow. */
static int md_push_index(Py_ssize_t **items, Py_ssize_t *count, Py_ssize_t *room, const Py_ssize_t *start,
                         Py_ssize_t value) {
    if (*count == *room) {
        *room *= 2;
        Py_ssize_t *grown = *items == start ? PyMem_Malloc(sizeof(**items) * (size_t)*room)
                                            : PyMem_Realloc(*items, sizeof(**items) * (size_t)*room);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (*items == start) {
            memcpy(grown, start, sizeof(**items) * (size_t)*count);
        }
        *items = grown;
    }
    (*items)[(*count)++] = value;
    return 0;
}

/* Collect the opener at data[opener] into openers: its `]` and the `[` that pairs with it in data, both escaped, so the
   brackets of any link text around it and the parentheses of any destination around it pair as they did. Where the
   `[` is out of reach only the `]` is, which fails the link all the same. Returns -1 when the list fails to grow. */
static int md_push_opener(Py_ssize_t **openers, Py_ssize_t *count, Py_ssize_t *room, const Py_ssize_t *start,
                          const Py_UCS4 *data, Py_ssize_t opener) {
    Py_ssize_t open = -1;
    Py_ssize_t depth = 0;
    for (Py_ssize_t at = opener - 1; data[opener] == ']' && open < 0 && at >= 0; at--) {
        TH_WORK_STEP();
        if ((data[at] == '[' || data[at] == ']') && md_escaped(data, at)) {
            continue; /* an escaped bracket pairs with none */
        }
        depth += data[at] == ']';
        open = data[at] == '[' && depth == 0 ? at : -1;
        depth -= data[at] == '[' && depth > 0;
    }
    /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
    if (open >= 0 && md_push_index(openers, count, room, start, open) < 0) {
        return -1; /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* GCOVR_EXCL_BR_STOP */
    return md_push_index(openers, count, room, start, opener);
}

/* The backslashes a result gets to keep the writer's text out of a link: before each `)` in escapes, and before each
   `(` in openers, which fails a link where it opens. */
typedef struct {
    Py_ssize_t *escapes;
    Py_ssize_t count;
    Py_ssize_t room;
    Py_ssize_t *openers;
    Py_ssize_t opener_count;
    Py_ssize_t opener_room;
    int find; /* the openers are still to be found: the first of two readings */
    /* where escapes and openers start out (md_push_index), which holds the few most results need */
    Py_ssize_t escapes_start[MD_EDITS_ROOM];
    Py_ssize_t openers_start[MD_EDITS_ROOM];
} md_link_edits;

/* The characters of text, in room when they fit there (MD_STACK_TEXT of them) or else in a new buffer; NULL when that
   allocation fails. */
static Py_UCS4 *md_ucs4(PyObject *text, Py_UCS4 *room) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(text);
    if (len >= MD_STACK_TEXT) {
        return PyUnicode_AsUCS4Copy(text);
    }
    if (PyUnicode_KIND(text) != PyUnicode_1BYTE_KIND) {
        return PyUnicode_AsUCS4(text, room, MD_STACK_TEXT, 0);
    }
    const Py_UCS1 *data = PyUnicode_1BYTE_DATA(text); /* most results, which the general copy is slow to start on */
    for (Py_ssize_t index = 0; index < len; index++) {
        room[index] = data[index];
    }
    return room;
}

/* The lengths of the backtick runs from each index of text on up to a blank line, which ends the paragraph, one bit
   each, which close a code span that a run opened, escaped or not; NULL when the allocation fails. */
static uint32_t *md_later_runs(const Py_UCS4 *data, Py_ssize_t len) {
    uint32_t *later = PyMem_Malloc(sizeof(uint32_t) * (size_t)(len + 1));
    if (later == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return NULL;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    later[len] = 0;
    uint32_t seen = 0;
    Py_ssize_t count = 0; /* the backticks from here on in a row */
    for (Py_ssize_t at = len - 1; at >= 0; at--) {
        TH_WORK_STEP();
        count = data[at] == '`' ? count + 1 : 0;
        seen = md_lt_blank(data, at, len) ? 0 : seen;
        /* in a code span a backslash is text, so one before a run does not stop it closing the span */
        if (count > 0 && count < 32 && (at == 0 || data[at - 1] != '`')) {
            seen |= (uint32_t)1 << count;
        }
        later[at] = seen;
    }
    return later;
}

/* Read data, of len characters, into the links that converter results open with a `](` (CommonMark 6.3), the way a
   reader reads it, from where the text before left them. The text is the writer's when edits is NULL, with prefix the
   container prefix it starts its lines with. Otherwise it is a result, whose characters come from converter call own
   but where the ascending marks say otherwise (md_origin): the writer's text, or another call's result, that its
   converter put in it. in_cell says a table cell holds it, whose newlines the writer turns into spaces.

   The writer's text read into a link that is still open would sit in its URL or title once a `)` ends it, so edits
   gets a backslash before every such `)` but one from the same source as the `(` that opened the link: a converter
   may put its own content in a link it builds, and the writer writes its own links whole. `\)` ends no destination or
   title, and a link whose destination or title only a `)` may follow fails. The link stays open past it, so the
   escaping goes on until the text fails the link wherever a reader may stand in it, or a line ends the paragraph, which
   no link reads across. A `\)` in a code span would show its backslash, so where the link opened in the same result,
   the first reading collects the `(` that opened it into edits instead, which fails the link before any of it; the
   second reading escapes those and the `)` still left. Returns -1 when edits fail to grow. */
static int md_link_read(md_link *link, const Py_UCS4 *data, Py_ssize_t len, const sbuf *prefix, int in_cell,
                        const md_origin *marks, Py_ssize_t mark_count, Py_ssize_t own, md_link_edits *edits) {
    uint32_t *later = NULL; /* md_later_runs, read once a link that a code span may void meets a `)` */
    /* md_link_line left the line the text starts on to this reading, which charges it once its end is found; every
       line after a newline starts in doubt, which md_link_line reads */
    int settled = link->line_open && md_link_line(link, data, 0, len);
    /* the openers in the text read before are out of reach */
    md_hold_merge(&link->hold[MD_HOLD_OLD], &link->hold[MD_HOLD_NEW]);
    link->hold[MD_HOLD_CLEAN].opener = -1;
    Py_ssize_t origin = own;
    Py_ssize_t mark = 0;
    Py_ssize_t given = 0; /* the next opener the second reading escapes, at next_given */
    /* a second reading follows only a first that found openers */
    Py_ssize_t next_given = edits != NULL && !edits->find ? edits->openers[0] : -1;
    int escaped_next = 0;
    /* markdown-it reads a backslash in a destination or title together with the character after it, whatever that
       is, so a link a reader following CommonMark ends at that character may go on there: pair holds the links as
       that reading has them past the two, which join those held once the second is read */
    md_hold pair[MD_HOLDS];
    int paired = 0;
    int pair_ready = 0;     /* pair is cleared, which only a reading that pairs needs */
    Py_ssize_t run_end = 0; /* past the backtick run read last */
    /* where a `<` in a result ends the autolink or HTML it starts, read once per result as md_lt_open reads one, set up
       at the first `<` that needs it */
    md_lt_scan scan;
    int scanning = 0;
    for (Py_ssize_t at = 0; at < len; at++) {
        TH_WORK_STEP();
        while (mark < mark_count && marks[mark].at <= at) {
            origin = marks[mark].id < MD_ORIGIN_EITHER ? MD_ORIGIN_WRITER : marks[mark].id;
            mark++;
        }
        Py_UCS4 ch = data[at];
        int escaped = escaped_next;
        escaped_next = !escaped && ch == '\\' && at + 1 < len && md_is_ascii_punct(data[at + 1]);
        if (escaped_next) {
            link->previous = ch;
            continue;
        }
        int written = 0; /* a backtick the second reading writes as `&#96;`, which no code span reads */
        if (TH_UNLIKELY(at == next_given)) {
            given++;
            next_given = given < edits->opener_count ? edits->openers[given] : -1;
            escaped = 1;
            written = ch == '`';
        }
        /* a backslash escapes a backtick, but one that a code span may be open around is that span's text */
        if (ch == '`' && !written && at >= run_end && link->raw == MD_RAW_NONE && (!escaped || md_link_waiting(link))) {
            run_end = at;
            while (run_end < len && data[run_end] == '`') {
                run_end++;
            }
            uint32_t size = run_end - at < 32 ? (uint32_t)1 << (run_end - at) : 0;
            int closes = 0;
            for (int index = 0; index < MD_HOLDS; index++) {
                if (link->hold[index].ticks & size) {
                    link->hold[index] = (md_hold){0}; /* a code span from before the links covers their openers */
                    closes = 1;
                }
            }
            link->runs = closes ? link->runs & ~size : md_link_alive(link) ? link->runs : link->runs ^ size;
            for (int index = 0; index < MD_HOLDS; index++) {
                link->hold[index].inner ^= link->hold[index].places != 0 ? size : 0;
            }
        }
        if (!escaped && link->raw == MD_RAW_NONE && (ch == '<' || ch == '>')) {
            /* a `<` that opens an angle destination makes no autolink or tag */
            unsigned starts = md_link_held(link);
            /* only a `<` whose autolink or tag the result closes holds a `)`: one a reader takes as text holds none,
               and the writer escapes one that the result leaves open */
            Py_ssize_t after = 0;
            if (ch == '<' && edits != NULL && !scanning) {
                scan = (md_lt_scan){.data = data, .len = len};
                for (int kind = 0; kind < MD_LT_KINDS; kind++) {
                    scan.from[kind] = len + 1;
                }
                scanning = 1;
            }
            int inert = ch == '<' && edits != NULL && md_lt_at(&scan, at, &after) != MD_LT_DONE;
            link->tag = ch == '<' ? link->tag || (!(starts & MD_LINK_START) && !inert) : 0;
        }
        if (!escaped && ch == ')' && edits != NULL) {
            int need[MD_HOLDS] = {0};
            for (int index = MD_HOLD_OLD; index < MD_HOLDS; index++) {
                md_hold *hold = &link->hold[index];
                need[index] =
                    hold->places != 0 && md_link_ends(hold) && !(origin >= MD_ORIGIN_WRITER && hold->origin == origin);
                if (need[index] && (hold->ticks | hold->inner) != 0 && later == NULL) {
                    later = md_later_runs(data, len);
                    if (later == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
                        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
                    }
                }
                need[index] = need[index] && (hold->ticks == 0 || !(later[at] & hold->ticks));
            }
            /* a link the `)` ends unescaped closes, and the links opened in its title with it */
            int completes = !need[MD_HOLD_OLD] && !need[MD_HOLD_NEW];
            int ends = 0;
            for (int index = MD_HOLD_CLEAN; completes && index <= MD_HOLD_NEW; index++) {
                md_hold *hold = &link->hold[index];
                ends |= index != MD_HOLD_TITLE && hold->places != 0 && md_link_ends(hold);
            }
            if (completes && ends) {
                need[MD_HOLD_TITLE_HELD] = 0;
                link->hold[MD_HOLD_TITLE] = (md_hold){0};
                link->hold[MD_HOLD_TITLE_HELD] = (md_hold){0};
            }
            int needs = need[MD_HOLD_OLD] || need[MD_HOLD_NEW] || need[MD_HOLD_TITLE_HELD];
            /* once the link fails, a backtick run opened in it and closed past the `)`, or an autolink or tag it is in,
               would show a backslash before it: the link fails at its `(` instead, or where that is out of reach, the
               `)` ends it */
            uint32_t inner = 0;
            for (int index = MD_HOLD_OLD; index < MD_HOLDS; index++) {
                inner |= need[index] ? link->hold[index].inner : 0;
            }
            int fragile = needs && (link->tag || (inner != 0 && (later[at] & inner)));
            int failed = 0;
            /* a `)` that ends a link opened in the result fails it at its opener: one opened before that the same `)`
               ends too is the second reading's, which escapes the `)` where the first opener no longer holds it */
            if (need[MD_HOLD_NEW] && edits->find) {
                Py_ssize_t opener = link->hold[MD_HOLD_NEW].opener;
                /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
                failed = (edits->opener_count == 0 || edits->openers[edits->opener_count - 1] != opener) &&
                         md_push_opener(&edits->openers, &edits->opener_count, &edits->opener_room,
                                        edits->openers_start, data, opener) < 0;
                /* GCOVR_EXCL_BR_STOP */
                escaped = 1;
            } else if (needs && !fragile) {
                failed = md_push_index(&edits->escapes, &edits->count, &edits->room, edits->escapes_start, at) < 0;
                escaped = 1;
            }
            if (failed) {          /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
                PyMem_Free(later); /* GCOVR_EXCL_LINE: allocation-failure path */
                return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
        int opens = !escaped && ch == '(' && link->previous == ']' && link->raw == MD_RAW_NONE;
        /* a `](` in the title of a link held is the title's text, but a link of its own where that title never
           closes */
        unsigned held =
            opens ? link->hold[MD_HOLD_CLEAN].places | link->hold[MD_HOLD_OLD].places | link->hold[MD_HOLD_NEW].places
                  : 0;
        int titled = held != 0 && (held & ~(unsigned)(MD_LINK_DOUBLE | MD_LINK_SINGLE | MD_LINK_PAREN)) == 0;
        int pairs = paired;
        paired = 0;
        if (pairs || md_link_alive(link)) {
            paired = !escaped && ch == '\\' && at + 1 < len;
            if (paired && !pair_ready) {
                memset(pair, 0, sizeof(pair));
                pair_ready = 1;
            }
            for (int index = 0; index < MD_HOLDS; index++) {
                if (link->hold[index].places == 0) {
                    continue; /* a hold that holds no link stays empty, and so does its pair */
                }
                if (paired) {
                    pair[index] = link->hold[index];
                    md_link_step(&pair[index], 'x', 0);
                }
                md_link_step(&link->hold[index], in_cell && ch == '\n' ? ' ' : ch, escaped);
            }
            for (int index = 0; pairs && index < MD_HOLDS; index++) {
                md_hold_merge(&link->hold[index], &pair[index]);
            }
            if (origin <= MD_ORIGIN_WRITER) {
                md_link_cross_holds(link); /* the writer's character is in the links it leaves open */
            }
        }
        if (opens) {
            md_hold *clean = &link->hold[MD_HOLD_CLEAN];
            /* the opener escapes at its `]` where the result holds that, so the `(` still counts in the parentheses of
               every destination around it, whose balance an escaped `(` would change; one opened in a title is a link
               only where that title's link fails, which escaping its opener would not fail: its `)` is escaped
               instead */
            Py_ssize_t opener = edits == NULL || titled ? -1 : at > 0 ? at - 1 : at;
            md_hold fresh = {.places = MD_LINK_START, .origin = origin, .opener = opener, .ticks = link->runs};
            md_hold_merge(titled ? &link->hold[MD_HOLD_TITLE] : clean, &fresh);
        }
        link->previous = escaped ? 0 : ch;
        if (ch == '\n' && !in_cell) {
            if (settled) {
                TH_WORK_STEPS_ADD(at);
                settled = 0;
            }
            int single = link->line_single;
            if (single) {
                md_link_drop(link);
            }
            Py_ssize_t start = md_link_new_line(link, data, at + 1, len, edits == NULL ? prefix : NULL);
            /* a quote marker past those of the paragraph opens a block quote, which ends it; one fewer goes on with it
             */
            if (!single && link->line_quotes > link->quotes && link->raw == MD_RAW_NONE) {
                md_link_drop(link);
                single = 1;
            }
            link->quotes = single ? link->line_quotes : link->quotes;
            link->between |= single; /* past a heading's line, or in a new block quote, no paragraph is open */
            md_link_line(link, data, start, len);
            at = start - 1; /* the prefix and quote markers are no text of the link's */
        } else if (md_link_class(ch) != MD_LC_OTHER && at + 1 < len &&
                   (md_link_class(ch) == 0 ? md_link_class(data[at + 1]) == 0 && !escaped && !pairs
                                           : md_link_class(data[at + 1]) >= MD_LC_OPEN)) {
            /* up to where the text changes origin, the plain characters past a plain one leave every hold where it left
               them; and where the one link held is a bare destination with parentheses open, parentheses only count
               them, and no `(` opens a link where no `]` comes before it */
            unsigned live = ch == '(' || ch == ')' ? md_link_live(link) : 0;
            int index = live != 0 && (live & (live - 1)) == 0 ? sbuf_ctz(live) : 0;
            /* a clean hold that the writer's text went into has crossed already (md_link_cross_holds), so a bare one
               reads the converter's own text, where parentheses only count */
            int bare = live != 0 && (live & (live - 1)) == 0 && link->hold[index].places == MD_LINK_BARE;
            if (bare || (ch != '(' && ch != ')')) {
                Py_ssize_t stop = mark < mark_count ? marks[mark].at : len; /* every origin starts in the result */
                Py_ssize_t run = at + 1;
                if (bare) {
                    md_hold *hold = &link->hold[index];
                    Py_UCS4 previous = link->previous;
                    /* no `]` comes before a `(` in the run, and no opener the second reading escapes is one: those
                       are brackets and backticks, or a `(` that starts the result */
                    for (; run < stop; run++) {
                        unsigned kind = md_link_class(data[run]);
                        if (kind == MD_LC_OPEN) {
                            hold->least++;
                            hold->most++;
                        } else if (kind == MD_LC_CLOSE && hold->least > 0) {
                            hold->least--;
                            hold->most--;
                        } else if (kind != 0) {
                            break;
                        }
                        previous = data[run];
                    }
                    link->previous = previous;
                } else {
                    while (run < stop && md_link_class(data[run]) == 0) {
                        run++;
                    }
                    link->previous = data[run - 1];
                }
                TH_WORK_STEPS_ADD(run - at - 1);
                at = run - 1;
            }
        }
    }
    if (settled) {
        TH_WORK_STEPS_ADD(len);
    }
    if (later != NULL) { /* most readings need none, and freeing nothing still costs a call */
        PyMem_Free(later);
    }
    return 0;
}

/* Read the writer's text in out from where the link open there ends to the end. */
static void md_link_cross(md_link *link, const sbuf *out, const sbuf *prefix, int in_cell) {
    if (link->end >= 0 && link->end < out->len) {
        md_link_read(link, out->data + link->end, out->len - link->end, prefix, in_cell, NULL, 0, 0, NULL);
        link->end = out->len;
    }
}

static int md_index_order(const void *left, const void *right) {
    Py_ssize_t a = *(const Py_ssize_t *)left;
    Py_ssize_t b = *(const Py_ssize_t *)right;
    return (a > b) - (a < b);
}

/* Follow the links that converter results open with a `](` through result, a result of converter call own placed in
   the final output, as md_link_read does, and return it with the backslashes that keeps the writer's text out of
   them, as a new reference, or NULL on failure. */
/* Whether the line of out that starts at at holds content indented four columns past the prefix the writer puts
   before it, which reads as code with no paragraph open and as more of one with a paragraph open. The line ends with a
   newline, which no prefix holds, so the reads stop there. */
static int md_line_indented(const Py_UCS4 *data, Py_ssize_t at, const sbuf *prefix) {
    for (Py_ssize_t index = 0; index < prefix->len && data[at] == prefix->data[index]; index++) {
        TH_WORK_STEP();
        at++;
    }
    int col = 0;
    while (data[at] == ' ' || data[at] == '\t') {
        TH_WORK_STEP();
        col = data[at] == '\t' ? col + 4 - col % 4 : col + 1;
        at++;
    }
    return col >= 4 && data[at] != '\n';
}

/* A reader of the final output where a result is about to land, with no link open: past the line before and the
   whitespace, block quote and list item markers the result's line holds so far, when the result starts the line's
   content, which settles whether a paragraph is open there and how far the line is indented. Mid-line the result goes
   on with a paragraph. The look back stops at the `(` of the result before on the line, which made it look too. */
static md_link md_link_at_line(md_ctx *ctx) {
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t line = ctx->out.len;
    while (line > 0 && (data[line - 1] == ' ' || data[line - 1] == '\t' || data[line - 1] == '>' ||
                        data[line - 1] == '-' || data[line - 1] == '+' || data[line - 1] == '*' ||
                        data[line - 1] == '.' || data[line - 1] == ')' || is_ascii_digit(data[line - 1]))) {
        TH_WORK_STEP();
        line--;
    }
    md_link link = MD_NO_LINK;
    if (ctx->in_cell || (line > 0 && data[line - 1] != '\n')) {
        return link;
    }
    /* a line before indented four columns is code only with no paragraph open before it, so the look back goes on
       past such lines to one that settles that, for as many lines as a line head holds, and past that takes the
       paragraph as open */
    Py_ssize_t before = line;
    int lines = 0;
    do {
        before = before > 0 ? before - 1 : 0;
        while (before > 0 && data[before - 1] != '\n') {
            TH_WORK_STEP();
            before--;
        }
    } while (before > 0 && md_line_indented(data, before, &ctx->prefix) && ++lines < MD_LINK_HEAD);
    link.between = lines < MD_LINK_HEAD; /* the line before goes on with no paragraph, or the output starts with it */
    link.end = md_link_new_line(&link, data, before, ctx->out.len, &ctx->prefix);
    md_link_cross(&link, &ctx->out, &ctx->prefix, 0);
    return link;
}

static PyObject *md_follow_link(md_ctx *ctx, PyObject *result, int after_bracket, const md_origin *marks,
                                Py_ssize_t mark_count, Py_ssize_t own) {
    /* the link read from, which stays as it is for a second reading until the last one takes its place */
    md_link *start = &ctx->open_link;
    if (start->end < 0) {
        *start = md_link_at_line(ctx);
    }
    start->margin = 0;
    for (Py_ssize_t index = 0; !ctx->in_cell && index < ctx->prefix.len; index++) {
        TH_WORK_STEP();
        start->margin = md_column(start->margin, ctx->prefix.data[index]);
    }
    start->previous = after_bracket ? ']' : start->previous;
    start->line_single |= ctx->in_heading == 1; /* the heading's line, which a newline ends */
    md_link link = *start;
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_UCS4 room[MD_STACK_TEXT];
    Py_UCS4 *data = md_ucs4(result, room);
    md_link_edits edits; /* no initializer, which would clear the rooms that only count entries of are read */
    edits.escapes = edits.escapes_start;
    edits.count = 0;
    edits.room = MD_EDITS_ROOM;
    edits.openers = edits.openers_start;
    edits.opener_count = 0;
    edits.opener_room = MD_EDITS_ROOM;
    edits.find = 1;
    /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
    int failed = data == NULL || md_link_read(&link, data, len, NULL, ctx->in_cell, marks, mark_count, own, &edits) < 0;
    /* a link the result leaves open past a backtick run it opened in it would show a backslash before the `)` that
       ends it, wherever that comes, so it fails at its `(` now */
    md_hold *left = &link.hold[MD_HOLD_CLEAN];
    if (!failed && left->places != 0 && left->opener >= 0 && left->inner != 0) {
        failed = md_push_opener(&edits.openers, &edits.opener_count, &edits.opener_room, edits.openers_start, data,
                                left->opener) < 0;
    }
    /* a link opened before the result, which it leaves open past a backtick run, is out of reach: the run is written
       as `&#96;` instead, every backtick of the last one of each such length, so no code span the `)` past it sits in
       opens; a backslash would not do, since a code span open before the run takes it as text and closes there */
    uint32_t inner = left->opener < 0 && left->places != 0 ? left->inner : 0;
    for (int index = MD_HOLD_OLD; index < MD_HOLDS; index++) {
        inner |= link.hold[index].places != 0 ? link.hold[index].inner : 0;
    }
    for (Py_ssize_t at = len; !failed && inner != 0 && at > 0;) {
        TH_WORK_STEP();
        Py_ssize_t stop = at;
        while (stop > 0 && data[stop - 1] != '`') {
            stop--;
        }
        at = stop;
        while (at > 0 && data[at - 1] == '`') {
            at--;
        }
        uint32_t size = stop - at < 32 ? (uint32_t)1 << (stop - at) : 0;
        if (stop > at && (inner & size) && !md_escaped(data, at)) {
            inner &= ~size;
            for (Py_ssize_t tick = at; !failed && tick < stop; tick++) {
                failed = md_push_index(&edits.openers, &edits.opener_count, &edits.opener_room, edits.openers_start,
                                       tick) < 0;
            }
        }
    }
    if (!failed && edits.opener_count > 0) {
        qsort(edits.openers, (size_t)edits.opener_count, sizeof(*edits.openers), md_index_order);
        Py_ssize_t unique = 0;
        for (Py_ssize_t index = 0; index < edits.opener_count; index++) {
            TH_WORK_STEP();
            if (unique == 0 || edits.openers[unique - 1] != edits.openers[index]) {
                edits.openers[unique++] = edits.openers[index];
            }
        }
        edits.opener_count = unique;
        edits.find = 0;
        edits.count = 0;
        link = *start;
        failed = md_link_read(&link, data, len, NULL, ctx->in_cell, marks, mark_count, own, &edits) < 0;
    }
    Py_ssize_t ticks = 0; /* each takes `&#96;` for itself, four characters more than it */
    for (Py_ssize_t index = 0; data != NULL && index < edits.opener_count; index++) {
        TH_WORK_STEP();
        ticks += data[edits.openers[index]] == '`';
    }
    if (data != room) {
        PyMem_Free(data);
    }
    /* GCOVR_EXCL_BR_STOP */
    /* the reader's state goes on while it holds a link, or waits for the close of a backtick run, a `<` or a block;
       past that, the next result that may open a link starts afresh */
    int waits = link.runs != 0 || link.tag || link.raw != MD_RAW_NONE || link.between;
    link.end = md_link_alive(&link) || waits ? ctx->out.len : -1;
    ctx->open_link = link;
    Py_ssize_t count = edits.count + edits.opener_count;
    PyObject *copy = NULL;
    if (!failed) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        copy =
            count == 0 ? Py_NewRef(result) : PyUnicode_New(len + count + 3 * ticks, PyUnicode_MAX_CHAR_VALUE(result));
    }
    if (copy != NULL && count > 0) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        /* the copy has the result's kind, so its characters move as they are */
        int kind = PyUnicode_KIND(result);
        const char *source = PyUnicode_DATA(result);
        char *target = PyUnicode_DATA(copy);
        Py_ssize_t from = 0;
        Py_ssize_t to = 0;
        Py_ssize_t escape = 0;
        Py_ssize_t opener = 0;
        while (escape < edits.count || opener < edits.opener_count) {
            TH_WORK_STEP();
            int take =
                opener == edits.opener_count || (escape < edits.count && edits.escapes[escape] < edits.openers[opener]);
            Py_ssize_t at = take ? edits.escapes[escape++] : edits.openers[opener++];
            memcpy(target + to * kind, source + from * kind, (size_t)((at - from) * kind));
            to += at - from;
            from = at;
            if (PyUnicode_READ(kind, source, at) == '`') {
                for (const char *entity = "&#96;"; *entity != '\0'; entity++) {
                    PyUnicode_WRITE(kind, target, to++, (Py_UCS4)*entity);
                }
                from++;
            } else {
                PyUnicode_WRITE(kind, target, to++, '\\');
            }
        }
        memcpy(target + to * kind, source + from * kind, (size_t)((len - from) * kind));
    }
    if (edits.escapes != edits.escapes_start) {
        PyMem_Free(edits.escapes);
    }
    if (edits.openers != edits.openers_start) {
        PyMem_Free(edits.openers);
    }
    if (failed) {         /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return copy;
}

/* Append the origin {at, id} to *marks, which holds *count of them and room for *room, and starts out as the caller's
   room (MD_MARKS_ROOM of them), moved to a new buffer once it outgrows that. Returns -1 when it fails to grow. */
static int md_push_origin(md_origin **marks, Py_ssize_t *count, Py_ssize_t *room, const md_origin *start, Py_ssize_t at,
                          Py_ssize_t id) {
    if (*count > 0 && (*marks)[*count - 1].id == id) {
        return 0;
    }
    if (*count == *room) {
        *room *= 2;
        md_origin *grown = *marks == start ? PyMem_Malloc(sizeof(**marks) * (size_t)*room)
                                           : PyMem_Realloc(*marks, sizeof(**marks) * (size_t)*room);
        if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (*marks == start) {
            memcpy(grown, start, sizeof(**marks) * (size_t)*count);
        }
        *marks = grown;
    }
    (*marks)[(*count)++] = (md_origin){at, id};
    return 0;
}

/* Where the text in result, which converter call own returned for content, came from (md_origin), into *marks, which
   starts out as room (md_push_origin): the children's text, which children says the origins of in output order, keeps
   them where the result holds it as it is, or else with the whitespace at its ends stripped; the rest is the
   converter's own. Children's text found in more than one place could be any of them, so the stretch from the first
   to the end of the last holds text that could be either (MD_ORIGIN_EITHER). A result that holds the text in neither
   form rewrote it and owns all of it, as it does when the text is blank. Returns how many origins *marks holds, or -1
   on failure. */
static Py_ssize_t md_result_origins(PyObject *result, PyObject *content, const md_origin *children,
                                    Py_ssize_t child_count, Py_ssize_t own, md_origin **marks, md_origin *room) {
    *marks = room;
    Py_ssize_t size = PyUnicode_GET_LENGTH(content);
    Py_ssize_t first = 0;
    Py_ssize_t last = size;
    while (first < last && Py_UNICODE_ISSPACE(PyUnicode_READ_CHAR(content, first))) {
        TH_WORK_STEP();
        first++;
    }
    while (last > first && Py_UNICODE_ISSPACE(PyUnicode_READ_CHAR(content, last - 1))) {
        TH_WORK_STEP();
        last--;
    }
    if (first == last) {
        return 0;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    PyObject *core = NULL; /* the stripped text, when only that is found */
    /* a converter that hands its content back holds it once, from the start */
    Py_ssize_t found = result == content ? 0 : PyUnicode_Find(result, content, 0, len, 1);
    if (found == -1 && (first > 0 || last < size)) {
        core = PyUnicode_Substring(content, first, last);
        /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
        found = core == NULL ? -2 : PyUnicode_Find(result, core, 0, len, 1);
        /* GCOVR_EXCL_BR_STOP */
        size = last - first;
    } else {
        first = 0;
        last = size;
    }
    PyObject *needle = core != NULL ? core : content;
    /* a second place starts past the first, so a result with no room for it after the first holds the text once */
    Py_ssize_t again = found >= 0 && found + 1 + size <= len ? PyUnicode_Find(result, needle, found + 1, len, 1) : -1;
    Py_ssize_t count = 0;
    Py_ssize_t capacity = MD_MARKS_ROOM;
    int failed = found < -1 || again < -1;    /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
    if (!failed && found >= 0 && again < 0) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        Py_ssize_t origin = MD_ORIGIN_WRITER;
        Py_ssize_t index = 0;
        for (; index < child_count && children[index].at <= first; index++) {
            TH_WORK_STEP();
            origin = children[index].id;
        }
        failed = md_push_origin(marks, &count, &capacity, room, found, origin) < 0;
        /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
        for (; !failed && index < child_count && children[index].at < last; index++) {
            TH_WORK_STEP();
            failed = md_push_origin(marks, &count, &capacity, room, children[index].at - first + found,
                                    children[index].id) < 0;
        }
        failed |=
            !failed && found + size < len && md_push_origin(marks, &count, &capacity, room, found + size, own) < 0;
        /* GCOVR_EXCL_BR_STOP */
    }
    /* each run of overlapping places that hold the text could be either */
    /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
    for (Py_ssize_t start = again >= 0 ? found : -1; !failed && start >= 0;) {
        TH_WORK_STEP();
        Py_ssize_t end = start + size;
        Py_ssize_t next = again;
        while (next >= 0 && next <= end) {
            TH_WORK_STEP();
            end = next + size;
            next = PyUnicode_Find(result, needle, next + 1, len, 1);
        }
        failed = next < -1 || md_push_origin(marks, &count, &capacity, room, start, MD_ORIGIN_EITHER) < 0 ||
                 (end < len && md_push_origin(marks, &count, &capacity, room, end, own) < 0);
        /* GCOVR_EXCL_BR_STOP */
        start = next;
        again = next >= 0 ? PyUnicode_Find(result, needle, next + 1, len, 1) : -1;
    }
    Py_XDECREF(core);
    if (failed) {               /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        if (*marks != room) {   /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(*marks); /* GCOVR_EXCL_LINE: allocation-failure path */
        } /* GCOVR_EXCL_LINE: allocation-failure path */
        *marks = room; /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return count;
}

/* Start reading the output for the blocks a reader sees (md_scan), from the last top-level block after a blank line,
   or in a converter's own output from its start: a converter result may have left a code fence or a list item open. */
static void md_scan_start(md_ctx *ctx) {
    if (ctx->scan.at < 0) {
        ctx->scan = (md_scan){.at = ctx->converting ? 0 : ctx->top_line, .lazy = -1};
        ctx->held_to = -1;
    }
}

static TH_NOINLINE PyObject *md_unify_line_endings(PyObject *text) {
    PyObject *crlf = PyUnicode_FromString("\r\n");
    PyObject *cr = PyUnicode_FromString("\r");
    PyObject *lf = PyUnicode_FromString("\n");
    PyObject *joined = NULL;
    PyObject *unified = NULL;
    /* GCOVR_EXCL_BR_START: a string that fails to allocate cannot be forced from a test */
    if (crlf != NULL && cr != NULL && lf != NULL) {
        joined = PyUnicode_Replace(text, crlf, lf, -1);
    }
    if (joined != NULL) {
        unified = PyUnicode_Replace(joined, cr, lf, -1);
    }
    /* GCOVR_EXCL_BR_STOP */
    Py_XDECREF(crlf);
    Py_XDECREF(cr);
    Py_XDECREF(lf);
    Py_XDECREF(joined);
    return unified;
}

/* Where the text of the line from data[at] to end starts past the quote and list item markers it opens with, as a
   reader reads them. *indent says whether that text is indented by four columns or more: 1 before any marker, 2 past
   one, which opens a block of its own; 0 when it is not, or when the line holds no text. */
static Py_ssize_t md_line_body(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end, int *indent) {
    int marked = 0;
    for (;;) {
        Py_ssize_t width = 0;
        for (; at < end && (data[at] == ' ' || data[at] == '\t'); at++) {
            TH_WORK_STEP();
            width += data[at] == '\t' ? 4 : 1;
        }
        if (at == end || width >= 4) {
            *indent = at < end ? 1 + marked : 0;
            return at;
        }
        Py_ssize_t marker = at;
        while (marker < end && marker - at < 9 && is_ascii_digit(data[marker])) {
            TH_WORK_STEP();
            marker++;
        }
        int ordered = marker > at && marker < end && (data[marker] == '.' || data[marker] == ')');
        int bullet = data[at] == '-' || data[at] == '+' || data[at] == '*';
        marker = ordered || bullet ? marker + 1 : at + (data[at] == '>');
        if (marker == at || ((ordered || bullet) && marker < end && data[marker] != ' ' && data[marker] != '\t')) {
            *indent = 0;
            return at;
        }
        at = marker;
        marked = 1;
    }
}

/* Whether a reader may take the line from data[at] to end, past the quote and list item markers it opens with, for one
   that opens or holds a code block, or that opens an HTML block of start conditions 2 to 5, which hides the lines
   after it up to its end marker (CommonMark 4.4 to 4.6, 5.1, 5.2): an indented line, a run of three backticks or
   tildes, `<!--`, `<?`, `<!` and a letter. An indented line goes on with a paragraph before it rather than opening code
   (CommonMark 4.4), so it counts only where code says no paragraph goes on, or past a container marker. It answers yes
   for some lines a reader takes as text, never the reverse. */
static int md_line_hides(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end, int code) {
    int indent;
    at = md_line_body(data, at, end, &indent);
    if (indent) {
        return code || indent == 2;
    }
    Py_ssize_t after = at;
    int html = md_html_block_start(data, at, end, 0, &after);
    int fence =
        end - at >= 3 && (data[at] == '`' || data[at] == '~') && data[at + 1] == data[at] && data[at + 2] == data[at];
    return fence || (html >= 2 && html <= 5);
}

/* Whether an indented line after the line from data[at] to end, one that hides nothing (md_line_hides), goes on with a
   paragraph: no when the line is blank, an ATX heading, a run of one of `-`, `*`, `_` and `=` that may be a thematic
   break or a setext underline, which end any paragraph before them, or a line that may open an HTML block or hold a
   table row, which are no paragraph. It answers no for some lines a reader goes on from, never the reverse. */
static int md_line_continues(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t end) {
    int indent;
    at = md_line_body(data, at, end, &indent);
    if (indent || at == end) {
        return indent != 0;
    }
    if (data[at] == '<') {
        return 0;
    }
    for (Py_ssize_t cell = at; cell < end; cell++) {
        TH_WORK_STEP();
        if (data[cell] == '|') {
            return 0;
        }
    }
    Py_ssize_t hashes = at;
    while (hashes < end && data[hashes] == '#') {
        hashes++;
    }
    if (hashes > at && hashes - at <= 6 && (hashes == end || data[hashes] == ' ' || data[hashes] == '\t')) {
        return 0;
    }
    Py_UCS4 mark = data[at];
    if (mark != '-' && mark != '*' && mark != '_' && mark != '=') {
        return 1;
    }
    for (; at < end; at++) {
        TH_WORK_STEP();
        if (data[at] != mark && data[at] != ' ' && data[at] != '\t') {
            return 1;
        }
    }
    return 0;
}

/* A converter's result for link text or a heading, which hold one line of inline content, with each line ending of
   the converter's own written as a space. A line ending in a copy of content, the text the converter was handed, is
   the writer's, a hard break or a wrapped line of link text, and stays as the writer put it, so the copy still tells
   which text was handed (md_result_origins). The lines of a code block or of an HTML block that hides them showed as
   written or not at all, so from the first line that may open one (md_line_hides) on, every ASCII punctuation
   character outside a code span of the joined line gets a backslash and shows as written: the text stays the
   converter's, and nothing that showed as code turns into markup. content is NULL in a heading, whose line the
   writer's text never ends. opens says the first line starts where a block may; otherwise it goes on the line before
   it, an ATX heading's when atx says so and a paragraph's when not. As a new reference, or NULL when an allocation
   fails. */
static TH_NOINLINE PyObject *md_join_lines(PyObject *text, PyObject *content, int opens, int atx) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(text);
    Py_ssize_t handed = content != NULL ? PyUnicode_GET_LENGTH(content) : 0;
    /* only a copy whose line endings would change needs finding; one past the text when there is none */
    Py_ssize_t copy = handed > 0 && PyUnicode_FindChar(content, '\n', 0, handed, 1) >= 0
                          ? PyUnicode_Find(text, content, 0, len, 1)
                          : -1;
    copy = copy < 0 ? len : copy;
    Py_UCS4 room[MD_STACK_TEXT];
    Py_UCS4 *data = md_ucs4(text, room);
    if (data == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t hide = len;
    int lines = 0;
    int paragraph = !opens && !atx; /* a paragraph goes on before the line */
    for (Py_ssize_t start = 0; start < len;) {
        Py_ssize_t end = start;
        while (end < len && data[end] != '\n') {
            TH_WORK_STEP();
            end++;
        }
        if (hide == len && (start > 0 || opens)) {
            hide = md_line_hides(data, start, end, !paragraph) ? start : len;
            /* the first line of a result in an ATX heading ends the heading, which no indented line goes on from */
            paragraph = (start > 0 || !atx) && md_line_continues(data, start, end);
        }
        while (copy + handed <= end && copy < len) {
            copy = PyUnicode_Find(text, content, copy + handed, len, 1);
            copy = copy < 0 ? len : copy;
        }
        if (end < len && end < copy) {
            data[end] = ' ';
            lines = 1;
        }
        start = end + 1;
    }
    /* a block element's result of one line that opens nothing stays the very text, which tells it was handed back */
    if (!lines && hide == len) {
        if (data != room) {
            PyMem_Free(data);
        }
        return Py_NewRef(text);
    }
    sbuf joined = {0};
    md_lt_scan scan = {.data = data, .len = len};
    for (Py_ssize_t at = 0; at < len;) {
        TH_WORK_STEP();
        Py_ssize_t next = at + 1;
        if (data[at] == '\\' && at + 1 < len && md_is_ascii_punct(data[at + 1])) {
            next = at + 2;
        } else if (data[at] == '`') {
            /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
            if (!md_lt_index_runs(&scan, at)) {
                joined.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
                break;             /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            /* GCOVR_EXCL_BR_STOP */
            while (next < len && data[next] == '`') {
                next++;
            }
            Py_ssize_t close = md_lt_code_close(&scan, at, next - at);
            if (close >= 0) {
                next = close + next - at;
                sbuf_put_run(&joined, &data[at], next - at);
                at = next;
                continue;
            }
        }
        for (; at < next; at++) {
            if (at >= hide && md_is_ascii_punct(data[at])) {
                sbuf_putc(&joined, '\\');
            }
            sbuf_putc(&joined, data[at]);
        }
    }
    PyMem_Free(scan.last_run);
    PyObject *result = NULL;
    if (joined.failed) {  /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    } else {
        result = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, joined.data, joined.len);
    }
    PyMem_Free(joined.data);
    if (data != room) {
        PyMem_Free(data);
    }
    return result;
}

/* Whether a cell follows node in its row. */
static int md_later_cell(const th_node *node) {
    const th_node *cell = node->next_sibling;
    while (cell != NULL && (cell->type != TH_NODE_ELEMENT || (cell->atom != TH_TAG_TD && cell->atom != TH_TAG_TH))) {
        cell = cell->next_sibling;
    }
    return cell != NULL;
}

/* Whether text the writer puts down after node lands in the block node's output ends, past the node's siblings and
   those of its inline ancestors. A pipe cell holds no definition, so a cell's row is reached only in a stripped table,
   whose rows join their cells on one line. */
static int md_followed_in_block(const th_node *node) {
    for (;; node = node->parent) {
        uint16_t atom = node->parent != NULL && node->parent->ns == TH_NS_HTML ? node->parent->atom : TH_TAG_UNKNOWN;
        if (atom == TH_TAG_TR) {
            return md_later_cell(node);
        }
        if (node->next_sibling != NULL) {
            return 1;
        }
        if (node->parent == NULL || is_md_block(atom)) {
            return 0;
        }
    }
}

/* Where the `:` is after the `]` that closes the link label (CommonMark 4.7) data holds from at, a place inside the
   label, or -1 where an unescaped `[`, a blank line or the end of data comes first or no `:` follows the `]`. A label
   may span lines and has no length bound here: markdown-it reads one past CommonMark's 999 characters. text is set
   where the part read holds more than whitespace; blank tells whether the line at is on holds no more than whitespace
   before it. */
static Py_ssize_t md_label_colon(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len, int *text, int blank) {
    for (; at < len && data[at] != ']'; at++) {
        TH_WORK_STEP();
        if (data[at] == '[' || (data[at] == '\n' && blank)) {
            return -1;
        }
        int space = data[at] == ' ' || data[at] == '\t';
        blank = data[at] == '\n' || (blank && space);
        *text |= !space && data[at] != '\n';
        at += data[at] == '\\' && at + 1 < len && data[at + 1] != '\n';
    }
    return at + 1 < len && data[at + 1] == ':' ? at + 1 : -1;
}

/* Where the line of out that holds at starts, where no more than whitespace and block quote and list item markers come
   before at on it, or -1; past a line head's worth of them, a line head before at, as at may still start the content
   there. */
static Py_ssize_t md_head_start(const Py_UCS4 *out, Py_ssize_t at) {
    Py_ssize_t line = at;
    while (line > 0 && at - line < (Py_ssize_t)4 * MD_LINK_HEAD &&
           (out[line - 1] == ' ' || out[line - 1] == '\t' || out[line - 1] == '>' || out[line - 1] == '-' ||
            out[line - 1] == '+' || out[line - 1] == '*' || out[line - 1] == '.' || out[line - 1] == ')' ||
            is_ascii_digit(out[line - 1]))) {
        TH_WORK_STEP();
        line--;
    }
    return line == 0 || out[line - 1] == '\n' || at - line == (Py_ssize_t)4 * MD_LINK_HEAD ? line : -1;
}

/* The column text from from to to ends at, from column 0, with a tab going on to the next multiple of 4. */
static Py_ssize_t md_columns(const Py_UCS4 *text, Py_ssize_t from, Py_ssize_t to) {
    Py_ssize_t column = 0;
    for (; from < to; from++) {
        TH_WORK_STEP();
        column = text[from] == '\t' ? column + 4 - column % 4 : column + 1;
    }
    return column;
}

/* Where the content starts of the line data holds from at, at column column: past the indentation and the block quote
   and list item markers (CommonMark 5.1, 5.2) the line opens, or -1 where the content is indented code. */
static Py_ssize_t md_line_content(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len, Py_ssize_t column) {
    Py_ssize_t indent = 0; /* columns of a tab after a block quote marker past the one the marker takes */
    for (;;) {
        TH_WORK_STEP();
        while (at < len && (data[at] == ' ' || data[at] == '\t')) {
            TH_WORK_STEP();
            Py_ssize_t next = data[at] == '\t' ? column + 4 - column % 4 : column + 1;
            indent += next - column;
            column = next;
            at++;
        }
        if (indent >= 4) {
            return -1;
        }
        indent = 0;
        if (at < len && data[at] == '>') {
            at++;
            column++;
            if (at < len && (data[at] == ' ' || data[at] == '\t')) {
                Py_ssize_t next = data[at] == '\t' ? column + 4 - column % 4 : column + 1;
                indent = next - column - 1;
                column = next;
                at++;
            }
            continue;
        }
        Py_ssize_t marker = at;
        while (marker < len && marker - at < 9 && is_ascii_digit(data[marker])) {
            TH_WORK_STEP();
            marker++;
        }
        int ordered = marker > at && marker < len && (data[marker] == '.' || data[marker] == ')');
        if (!ordered && (marker > at || at == len || (data[at] != '-' && data[at] != '+' && data[at] != '*'))) {
            return at;
        }
        /* the marker's spacing: one to four columns, or one before indented code */
        Py_ssize_t after = marker + 1;
        Py_ssize_t spaced = column + after - at;
        while (after < len && (data[after] == ' ' || data[after] == '\t')) {
            TH_WORK_STEP();
            spaced = data[after] == '\t' ? spaced + 4 - spaced % 4 : spaced + 1;
            after++;
        }
        Py_ssize_t width = spaced - (column + marker + 1 - at);
        if (width == 0) {
            return at;
        }
        if (width > 4) {
            return -1;
        }
        at = after;
        column = spaced;
    }
}

/* Whether the line of data from line to end, at column column, goes on in each block quote and list item that the line
   from open, at column open_column, opens before first, where its content starts (md_line_content): a block quote
   needs its marker, and a list item the indentation of its content or a blank line (CommonMark 5.1, 5.2). An HTML
   block goes on in no other line, as only a paragraph goes on lazily. A quote's marker goes on after any indentation,
   as markdown-it reads it; where CommonMark takes four columns of it for indented code, the line holds no block's
   start either. */
static int md_html_contained(const Py_UCS4 *data, Py_ssize_t open, Py_ssize_t first, Py_ssize_t open_column,
                             Py_ssize_t line, Py_ssize_t end, Py_ssize_t column) {
    for (;;) {
        TH_WORK_STEP();
        while (open < first && (data[open] == ' ' || data[open] == '\t')) {
            TH_WORK_STEP();
            open_column = data[open] == '\t' ? open_column + 4 - open_column % 4 : open_column + 1;
            open++;
        }
        if (open == first) {
            return 1;
        }
        while (line < end && (data[line] == ' ' || data[line] == '\t')) {
            TH_WORK_STEP();
            column = data[line] == '\t' ? column + 4 - column % 4 : column + 1;
            line++;
        }
        if (data[open] == '>') {
            if (line == end || data[line] != '>') {
                return 0;
            }
            open++;
            open_column++;
            line++;
            column++;
            continue;
        }
        /* a list item's marker, which md_line_content found spaced from its content */
        while (data[open] != ' ' && data[open] != '\t') {
            TH_WORK_STEP();
            open++;
            open_column++;
        }
        while (open < first && (data[open] == ' ' || data[open] == '\t')) {
            TH_WORK_STEP();
            open_column = data[open] == '\t' ? open_column + 4 - open_column % 4 : open_column + 1;
            open++;
        }
        if (line < end && column < open_column) {
            return 0;
        }
    }
}

/* Whether the line of out from at to end, of whitespace and `>` alone, is blank to a reader: it holds no `>` that an
   indentation of four columns turns into text. */
static int md_line_blank(const Py_UCS4 *out, Py_ssize_t at, Py_ssize_t end) {
    Py_ssize_t column = 0;
    Py_ssize_t indent = 0;
    for (; at < end; at++) {
        TH_WORK_STEP();
        if (out[at] == '>' && indent >= 4) {
            return 0;
        }
        Py_ssize_t next = out[at] == '\t' ? column + 4 - column % 4 : column + 1;
        /* a block quote marker takes the column after it with it */
        indent = out[at] == '>' ? -1 : indent + next - column;
        column = next;
    }
    return 1;
}

/* How many backslashes come right before at in data. */
static Py_ssize_t md_backslashes_before(const Py_UCS4 *data, Py_ssize_t at) {
    Py_ssize_t run = at;
    while (run > 0 && data[run - 1] == '\\') {
        TH_WORK_STEP();
        run--;
    }
    return at - run;
}

/* Where data from at holds whitespace with at most one line ending in it, where it ends. */
static Py_ssize_t md_definition_gap(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len) {
    int lines = 0;
    while (at < len && (data[at] == ' ' || data[at] == '\t' || (data[at] == '\n' && lines++ == 0))) {
        TH_WORK_STEP();
        at++;
    }
    return at;
}

/* How the definition whose `:` is at colon in data stands at the end of data (CommonMark 4.7): 1 where the next
   character goes on with it, as it does with no destination yet, one not ended or a title still open; 2 where its
   destination ended and a title may still follow; 0 where it is finished or no definition. A bare destination at the
   end ends there unless followed says text goes on with it. */
static int md_definition_unfinished(const Py_UCS4 *data, Py_ssize_t colon, Py_ssize_t len, int followed) {
    Py_ssize_t at = md_definition_gap(data, colon + 1, len);
    if (at == len) {
        return 1; /* the destination is whatever comes next */
    }
    if (data[at] == '<') {
        while (at < len && data[at] != '>' && data[at] != '\n') {
            TH_WORK_STEP();
            at += data[at] == '\\' && at + 1 < len ? 2 : 1;
        }
        if (at >= len || data[at] == '\n') {
            return at >= len;
        }
        at++;
    } else {
        while (at < len && data[at] != ' ' && data[at] != '\t' && data[at] != '\n') {
            TH_WORK_STEP();
            at++;
        }
        if (at == len) {
            return followed ? 1 : 2;
        }
    }
    Py_ssize_t gap = at;
    at = md_definition_gap(data, at, len);
    if (at == len) {
        return 2;
    }
    if (at == gap || (data[at] != '"' && data[at] != '\'' && data[at] != '(')) {
        return 0;
    }
    Py_UCS4 close = data[at] == '(' ? ')' : data[at];
    for (at++; at < len && data[at] != close; at += data[at] == '\\' ? 2 : 1) {
        TH_WORK_STEP();
    }
    return at >= len;
}

/* Where in data the `:` is of a link reference definition (CommonMark 4.7) whose label opens at the `[` at at, a line's
   first content, and that it leaves unfinished at the end of data, or -1. *parsed gets the `:` of the definition,
   finished or not, or -1. */
static Py_ssize_t md_definition_open_at(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len, int followed,
                                        Py_ssize_t *parsed) {
    *parsed = -1;
    int text = 0;
    Py_ssize_t colon = md_label_colon(data, at + 1, len, &text, 0);
    if (!text || colon < 0) {
        return -1;
    }
    *parsed = colon;
    return md_definition_unfinished(data, colon, len, followed) ? colon : -1;
}

/* Whether the `[` at at in the output starts the content of its line, past the continuation prefix the line starts
   with as far as it matches the writer's and the markers after it. */
static int md_opens_label(const md_ctx *ctx, Py_ssize_t at) {
    const Py_UCS4 *out = ctx->out.data;
    Py_ssize_t line = md_head_start(out, at);
    if (line < 0) {
        return 0;
    }
    Py_ssize_t shared = 0;
    while (shared < ctx->prefix.len && out[line + shared] == ctx->prefix.data[shared]) {
        TH_WORK_STEP();
        shared++;
    }
    return md_line_content(out, line + shared, at + 1, md_columns(ctx->prefix.data, 0, shared)) == at;
}

/* Where in data, a result the writer puts at the end of out, the `:` is of a link reference definition whose label a
   line of out opens and data closes, leaving the destination unfinished at its end, or -1. The look-back stops at the
   nearest unescaped bracket or blank line, and runs only from a `]` that closes the label and stays in out for every
   later look-back to stop at, so together they read each character of out about once. */
static Py_ssize_t md_definition_continued(const md_ctx *ctx, const Py_UCS4 *data, Py_ssize_t len, int followed) {
    const Py_UCS4 *text = ctx->out.data;
    Py_ssize_t at = ctx->out.len;
    Py_ssize_t colon = 0;
    if (data[0] == ':' && at > 0 && text[at - 1] == ']' && md_backslashes_before(text, at - 1) % 2 == 0) {
        at--;
    } else {
        /* the output's last line goes on into the result, so a blank line may start in one and end in the other */
        Py_ssize_t line = at;
        while (line > 0 && (text[line - 1] == ' ' || text[line - 1] == '\t' || text[line - 1] == '>')) {
            TH_WORK_STEP();
            line--;
        }
        int label = 0;
        colon =
            md_label_colon(data, 0, len, &label, line > 0 && text[line - 1] == '\n' && md_line_blank(text, line, at));
    }
    if (colon < 0 || !md_definition_unfinished(data, colon, len, followed)) {
        return -1;
    }
    /* whether the line after the newline next read, which ends at end, holds no more than whitespace and `>`; the
       output's last line goes on into the result */
    int blank = 0;
    Py_ssize_t end = at;
    while (at > 0) {
        TH_WORK_STEP();
        Py_UCS4 character = text[--at];
        if (character == '\n' && blank && md_line_blank(text, at + 1, end)) {
            return -1;
        }
        if ((character == '[' || character == ']') && md_backslashes_before(text, at) % 2 == 0) {
            return character == '[' && md_opens_label(ctx, at) ? colon : -1;
        }
        end = character == '\n' ? at : end;
        blank = character == '\n' || (blank && (character == ' ' || character == '\t' || character == '>'));
    }
    return -1;
}

/* Where the nearest bracket no backslash escapes is in data before at and past stop, or stop. */
static Py_ssize_t md_bracket_before(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t stop) {
    for (at--; at > stop; at--) {
        TH_WORK_STEP();
        if ((data[at] == '[' || data[at] == ']') && md_backslashes_before(data, at) % 2 == 0) {
            return at;
        }
    }
    return stop;
}

#define MD_LABEL_READINGS 4

/* The ways readers may take the lines of a result, each read with md_scan from the result's start up to the line of a
   label: the line of the output the result lands on may hold a paragraph open or not, and the line after a blank one,
   or after one that may end an HTML block an earlier result left open, may start anew. */
typedef struct {
    int count;     /* the readings kept, 0 before the first line is read, or -1 once one is lost or there are more */
    Py_ssize_t at; /* where the next line to read starts */
    int tabbed;    /* the lines land at a column off a tab stop, so a tab in them stops elsewhere than md_scan reads */
    int code;      /* read for md_label_fenced */
    int item; /* for md_label_fenced, how the writer's list item the lines go on in starts (md_writer_item_start) */
    md_scan scan[MD_LABEL_READINGS];
} md_label_reading;

/* Add a reading for a line that starts anew, unless one already has nothing open. */
static void md_reading_fresh(md_label_reading *reading) {
    for (int index = 0; index < reading->count; index++) {
        const md_scan *scan = &reading->scan[index];
        if ((scan->depth | scan->html | scan->para) == 0 && scan->fence == 0) {
            return;
        }
    }
    if (reading->count == MD_LABEL_READINGS) {
        reading->count = -1;
        return;
    }
    reading->scan[reading->count++] = (md_scan){.lazy = -1, .start = -1};
}

/* Whether ch may come among the indentation and container markers a line opens with. */
static int md_line_lead(Py_UCS4 ch) {
    static const char lead[] = " \t>-+*.)0123456789";
    return ch < 0x80 && memchr(lead, (int)ch, sizeof(lead) - 1) != NULL;
}

/* Whether the columns the tabs in the line of data from start to end stop at leave every reading as md_scan reads
   it, for a reading for md_label_fenced: none is among the indentation and container markers the line opens with, or
   every reading holds a code fence open outside every container, which the line, past its indentation, cannot close. */
static int md_reading_tabs_moot(const md_label_reading *reading, const Py_UCS4 *data, Py_ssize_t start,
                                Py_ssize_t end) {
    Py_ssize_t at = start;
    int tab = 0;
    while (at < end && md_line_lead(data[at])) {
        TH_WORK_STEP();
        tab |= data[at] == '\t';
        at++;
    }
    if (!tab) {
        return 1;
    }
    Py_ssize_t text = start;
    while (text < end && (data[text] == ' ' || data[text] == '\t')) {
        TH_WORK_STEP();
        text++;
    }
    int moot = text == end || (data[text] != '`' && data[text] != '~');
    for (int index = 0; index < reading->count; index++) {
        moot &= reading->scan[index].fence != 0 && reading->scan[index].depth == 0;
    }
    return moot;
}

/* Read the line of data from reading->at to end in every reading: whether one of them may take the line to open a
   paragraph, as every one does once the readings are given up. */
static int md_reading_line(md_label_reading *reading, const Py_UCS4 *data, Py_ssize_t end, int tagged) {
    Py_ssize_t start = reading->at;
    int blank = 1;
    int closer = 0; /* the line holds a `>`, which every end of an HTML block of start conditions 1 to 5 does */
    int tab = 0;
    for (Py_ssize_t index = start; index < end; index++) {
        TH_WORK_STEP();
        tab |= data[index] == '\t';
        blank &= data[index] == ' ';
        closer |= data[index] == '>';
    }
    if (tab && reading->tabbed && !(reading->code && md_reading_tabs_moot(reading, data, start, end))) {
        reading->count = -1;
    }
    int opens = 0;
    for (int index = 0; index < reading->count; index++) {
        md_scan *scan = &reading->scan[index];
        md_scan_line(scan, data, start, end);
        opens |= scan->start >= 0;
        reading->count = scan->lost ? -1 : reading->count;
    }
    reading->at = end + 1;
    if (reading->count > 0 && ((blank && (tagged || !reading->code)) || (tagged && closer))) {
        md_reading_fresh(reading);
    }
    return opens || reading->count < 0;
}

#define MD_PARAGRAPH_LOOK 1024

/* Whether the paragraph a result's line goes on, if any, holds no link reference definition to any reader, whose title
   the result's lines might go on to close and start another definition after: back to a blank line or the start of
   the output, every line holds paragraph text to every reader wherever it stands, past the writer's continuation
   prefix and the markers after it, and none starts with `[`. marked tells the output's last line holds no more than
   markers, or else text, which the result's first line goes on. The look back stops after MD_PARAGRAPH_LOOK
   characters, and then it does not. */
static int md_writer_paragraph(const md_ctx *ctx, int marked) {
    const Py_UCS4 *out = ctx->out.data;
    Py_ssize_t from = ctx->out.len;
    if (marked) {
        /* a line of markers alone goes on the paragraph of the lines before it, if any */
        while (from > 0 && out[from - 1] != '\n') {
            TH_WORK_STEP();
            from--;
        }
        if (from == 0) {
            return 1;
        }
        from--;
    }
    Py_ssize_t stop = from > MD_PARAGRAPH_LOOK ? from - MD_PARAGRAPH_LOOK : 0;
    for (Py_ssize_t end = from;; end--) {
        Py_ssize_t line = end;
        int blank = 1;
        while (line > stop && out[line - 1] != '\n') {
            TH_WORK_STEP();
            line--;
            blank &= out[line] == ' ' || out[line] == '\t' || out[line] == '>';
        }
        if (line > 0 && out[line - 1] != '\n') {
            return 0;
        }
        if (blank && md_line_blank(out, line, end)) {
            return 1;
        }
        /* the prefix holds whitespace and `>` alone, which the line's end or its text past the markers is not */
        Py_ssize_t shared = 0;
        while (shared < ctx->prefix.len && out[line + shared] == ctx->prefix.data[shared]) {
            TH_WORK_STEP();
            shared++;
        }
        Py_ssize_t content = md_line_content(out, line + shared, end, md_columns(ctx->prefix.data, 0, shared));
        /* past a line of markers alone the readings take on what holds the paragraph, all but a title it may hold */
        if (content < 0 || (content < end && out[content] == '[') ||
            (!marked && (content == end || !md_scan_plain(out[content])))) {
            return 0;
        }
        if (line == 0) {
            return 1;
        }
        end = line;
    }
}

/* Whether data, a result the writer puts on an output line of its own container markers alone, starts with whitespace
   after a list item marker, the last of them unless the line ends in a block quote marker: the whitespace moves the
   column the item's content starts at past the writer's continuation prefix, which md_widen_item widens to it only as
   the result is written (CommonMark 5.2). */
static int md_item_widened(const md_ctx *ctx, const Py_UCS4 *data) {
    if (data[0] != ' ' && data[0] != '\t') {
        return 0;
    }
    Py_ssize_t at = ctx->out.len;
    while (at > 0 && ctx->out.data[at - 1] == ' ') {
        TH_WORK_STEP();
        at--;
    }
    return at > 0 && ctx->out.data[at - 1] != '>' && ctx->out.data[at - 1] != '\n';
}

/* The column md_widen_item widens the continuation prefix to for result, or -1 where it leaves the prefix as it is,
   with *alone set where result is whitespace alone, which leaves the widening to the text put after it. */
static Py_ssize_t md_item_column(const md_ctx *ctx, PyObject *result, int *alone) {
    const Py_UCS4 *out = ctx->out.data;
    /* five whitespace characters after the marker take five columns or more, and output of whitespace alone has none */
    Py_ssize_t floor = ctx->out.len > 5 ? ctx->out.len - 5 : 0;
    Py_ssize_t marker = ctx->out.len;
    while (marker > floor && (out[marker - 1] == ' ' || out[marker - 1] == '\t')) {
        TH_WORK_STEP();
        marker--;
    }
    if (marker == floor) {
        return -1;
    }
    Py_UCS4 last = out[marker - 1];
    if (last != '-' && last != '+' && last != '*' && last != '.' && last != ')') {
        return -1;
    }
    /* a marker line that holds no content yet holds container markers and whitespace alone, which md_head_start reads
       back over, stopping at the first other character */
    Py_ssize_t line = md_head_start(out, marker);
    /* every line opens with the prefix but the marker's, where the marker and one space take its last columns; the
       prefix holds spaces and `>` alone, a column each */
    Py_ssize_t content = ctx->prefix.len;
    if (line < 0 || md_columns(out, line, marker) + 1 != content) {
        return -1;
    }
    Py_ssize_t column = md_columns(out, line, ctx->out.len);
    if (result != NULL) {
        Py_ssize_t len = PyUnicode_GET_LENGTH(result);
        Py_ssize_t index = 0;
        Py_UCS4 character = 0;
        for (; index < len; index++) {
            TH_WORK_STEP();
            character = PyUnicode_READ_CHAR(result, index);
            if (character != ' ' && character != '\t') {
                break;
            }
            column = character == '\t' ? column + 4 - column % 4 : column + 1;
            if (column - content >= 4) {
                return -1;
            }
        }
        *alone = index == len;
        if (index == len || character == '\n') {
            return -1;
        }
    }
    return column - content < 4 ? column : -1;
}

/* Widen the continuation prefix to the column the content of the list item starts at, where the output's line holds the
   writer's marker for the item the prefix ends with and whitespace alone after it, and then result, unless NULL for
   the writer's own text, goes on. One to four columns of whitespace after the marker put the content past them, five
   or more start it with indented code one column past the marker, where the prefix ends (CommonMark 5.2 rules 1 and
   2), and a first line of whitespace alone starts the item with a blank line, past which the content goes there too
   (rule 3). A result of whitespace alone leaves that to the text put on the line after it, if any (item_widen). */
static void md_widen_item(md_ctx *ctx, PyObject *result) {
    int alone = 0;
    Py_ssize_t column = md_item_column(ctx, result, &alone);
    ctx->item_widen |= alone;
    for (Py_ssize_t content = ctx->prefix.len; column > content; content++) {
        sbuf_putc(&ctx->prefix, ' ');
    }
}

/* Whether the lines of out back to a line of whitespace alone or its start hold no `<` past the indentation and
   container markers they open with, so none opens an HTML block that a line the writer puts after them goes on in:
   the only blocks the writer's own lines leave open are paragraphs, tables and those that start with a `<`, a result
   with a `<` at a line's head is read with result_tag, and one that leaves a code fence or container open with scan.
   The look back stops after MD_PARAGRAPH_LOOK characters, and then they may. */
static int md_writer_unblocked(const md_ctx *ctx) {
    const Py_UCS4 *out = ctx->out.data;
    Py_ssize_t stop = ctx->out.len > MD_PARAGRAPH_LOOK ? ctx->out.len - MD_PARAGRAPH_LOOK : 0;
    /* the output's last line is the one the result goes on, which ends no block */
    for (Py_ssize_t end = ctx->out.len, last = 1;; last = 0) {
        Py_ssize_t line = end;
        int blank = 1;
        while (line > stop && out[line - 1] != '\n') {
            TH_WORK_STEP();
            line--;
            blank &= out[line] == ' ' || out[line] == '\t';
        }
        if (line > 0 && out[line - 1] != '\n') {
            return 0;
        }
        if (blank && !last) {
            return 1;
        }
        Py_ssize_t at = line;
        while (at < end && md_line_lead(out[at])) {
            TH_WORK_STEP();
            at++;
        }
        if (at < end && out[at] == '<') {
            return 0;
        }
        if (line == 0) {
            return 1;
        }
        end = line - 1;
    }
}

/* Whether the `[` at open in data, a result the writer puts at the end of out, may open a link label to a reader: it
   starts the content of its line past the block quote and list item markers and indentation the line opens with, from
   the column the output's line or the writer's continuation prefix ends at, and on a line after the result's first no
   reading of the lines before takes the line into a paragraph, code fence or HTML block. Where the writer reads its
   output for the blocks results leave open, the line is taken to open one. */
static int md_label_opens(const md_ctx *ctx, const Py_UCS4 *data, Py_ssize_t len, Py_ssize_t open,
                          md_label_reading *reading) {
    Py_ssize_t line = md_head_start(data, open);
    if (line < 0) {
        return 0;
    }
    if (line > 0 && data[line - 1] != '\n') {
        return 1; /* a line head's worth of markers, which no line of the writer's holds */
    }
    Py_ssize_t head = md_head_start(ctx->out.data, ctx->out.len);
    if (line == 0) {
        return head >= 0 && md_line_content(data, 0, open + 1, md_columns(ctx->out.data, head, ctx->out.len)) == open;
    }
    /* indentation that is code past the writer's prefix may not be in a list item a line before opened */
    Py_ssize_t later = md_columns(ctx->prefix.data, 0, ctx->prefix.len);
    Py_ssize_t content = open == line ? open : md_line_content(data, line, open + 1, later);
    if (content >= 0 && content != open) {
        return 0;
    }
    if (ctx->scan.at >= 0) {
        return 1;
    }
    if (reading->count == 0) {
        /* md_scan reads every line from one column, which a first line put after other markers does not start at, and
           takes a paragraph it goes on for one without a definition */
        if ((head >= 0 && (md_columns(ctx->out.data, head, ctx->out.len) != later || md_item_widened(ctx, data))) ||
            !md_writer_paragraph(ctx, head >= 0)) {
            reading->count = -1;
            return 1;
        }
        reading->scan[0] = (md_scan){.para = 1, .lazy = -1, .start = -1};
        reading->scan[1] = (md_scan){.lazy = -1, .start = -1};
        reading->tabbed = later % 4 != 0;
        reading->code = 0;
        /* a first line that goes on the output's line goes on the writer's paragraph there, unless an earlier result's
           `<` may hold it in an HTML block this line ends, after which the line after may start anew */
        reading->count = head < 0 ? 1 + ctx->result_tag : 2;
        if (head < 0) {
            while (data[reading->at] != '\n') {
                TH_WORK_STEP();
                reading->at++;
            }
            reading->at++;
        }
    }
    while (reading->count > 0 && reading->at < line) {
        Py_ssize_t end = reading->at;
        while (data[end] != '\n') {
            TH_WORK_STEP();
            end++;
        }
        md_reading_line(reading, data, end, ctx->result_tag);
    }
    if (reading->count < 0) {
        return 1;
    }
    Py_ssize_t end = line;
    while (end < len && data[end] != '\n') {
        TH_WORK_STEP();
        end++;
    }
    return md_reading_line(reading, data, end, ctx->result_tag);
}

/* How the list item starts that a result goes on in from the output's last line, from head on, which holds markers
   alone, as an item that starts with a blank line ends at the next one (CommonMark 5.2): 2 where that line holds the
   item's marker, so the result's first line is the item's first; 1 where the line before it holds the marker and
   nothing after it; -1 where blank lines come between the two, so the item has ended and the lines the writer goes on
   with under its prefix are out of it; else 0. The look back stops after MD_PARAGRAPH_LOOK characters, and then it is
   -1. */
static int md_writer_item_start(const md_ctx *ctx, Py_ssize_t head) {
    const Py_UCS4 *out = ctx->out.data;
    Py_ssize_t last = ctx->out.len;
    while (last > head && out[last - 1] == ' ') {
        TH_WORK_STEP();
        last--;
    }
    /* the line is as wide as the writer's prefix, so it is the prefix or the line of the marker the prefix is for */
    if (last > head && out[last - 1] != '>') {
        return 2;
    }
    /* the writer puts one space after a block quote marker and two or more for a list item */
    if (ctx->out.len - last < 2) {
        return 0;
    }
    Py_ssize_t column = md_columns(out, head, ctx->out.len);
    Py_ssize_t stop = head > MD_PARAGRAPH_LOOK ? head - MD_PARAGRAPH_LOOK : 0;
    int blank = 0; /* a line of markers alone comes between the line read and head */
    for (Py_ssize_t end = head; end > stop; blank = 1) {
        Py_ssize_t line = end - 1;
        int markers = 1; /* the line holds whitespace and block quote markers alone */
        while (line > stop && out[line - 1] != '\n') {
            TH_WORK_STEP();
            line--;
            markers &= out[line] == ' ' || out[line] == '\t' || out[line] == '>';
        }
        if (!markers) {
            last = end - 1;
            while (out[last - 1] == ' ') {
                TH_WORK_STEP();
                last--;
            }
            static const char item_marks[] = "-+*.)";
            Py_UCS4 marker = out[last - 1];
            int opens = marker < 0x80 && memchr(item_marks, (int)marker, sizeof(item_marks) - 1) != NULL &&
                        md_head_start(out, last) == line && md_columns(out, line, last) + 1 == column;
            return !opens ? 0 : blank ? -1 : 1;
        }
        end = line;
    }
    return -1;
}

/* Set scan to read from a line that starts anew, with a paragraph open where para: as (md_scan){.para = para,
   .lazy = -1, .start = -1} does, with no container to clear. */
static void md_scan_fresh(md_scan *scan, int para) {
    scan->at = 0;
    scan->depth = 0;
    scan->fence = 0;
    scan->fence_len = scan->fence_indent = 0;
    scan->html = scan->pipe = scan->table = scan->lost = scan->risky = scan->bar = 0;
    scan->para = para;
    scan->lazy = -1;
    scan->start = -1;
}

/* Copy the reading from to into, with the readings it keeps alone. */
static void md_reading_copy(md_label_reading *into, const md_label_reading *from) {
    into->count = from->count;
    into->at = from->at;
    into->tabbed = from->tabbed;
    into->code = from->code;
    into->item = from->item;
    for (int index = 0; index < from->count; index++) {
        into->scan[index] = from->scan[index];
    }
}

#ifdef MD_CHECK_PASSES
static void md_reading_check(const md_label_reading *check, const md_label_reading *reading) {
    if (check->count != reading->count || check->at != reading->at) {
        abort();
    }
    for (int index = 0; index < check->count; index++) {
        const md_scan *a = &check->scan[index];
        const md_scan *b = &reading->scan[index];
        if (a->depth != b->depth || a->fence != b->fence || (a->fence != 0 && a->fence_len != b->fence_len) ||
            (a->fence != 0 && a->fence_indent != b->fence_indent) || a->html != b->html || a->para != b->para ||
            a->pipe != b->pipe || a->table != b->table || a->lazy != b->lazy || a->lost != b->lost ||
            a->bar != b->bar || a->start != b->start) {
            abort();
        }
    }
}
#endif

/* Read the line of data from reading->at to end as md_reading_line does where every reader takes it for a line of a
   paragraph outside every container, which it starts unless one is open, or for a blank line there: it starts with a
   letter or holds spaces alone, holds no tab, no reading holds a container, code fence or HTML block open, and no
   blank line or `>` may end an HTML block an earlier result left open. Whether it was read so. */
static int md_reading_plain_line(md_label_reading *reading, const Py_UCS4 *data, Py_ssize_t end, int tagged) {
    Py_ssize_t start = reading->at;
    Py_ssize_t text = start;
    while (text < end && data[text] == ' ') {
        TH_WORK_STEP();
        text++;
    }
    int blank = text == end;
    if (!blank && (text > start || !is_ascii_alpha(data[start]))) {
        return 0;
    }
    int pipe = 0;
    int other = blank && tagged; /* a tab, or a blank line or `>` a tagged result's reading reads apart */
    for (Py_ssize_t index = text; index < end; index++) {
        TH_WORK_STEP();
        pipe |= data[index] == '|';
        other |= data[index] == '\t' || (tagged && data[index] == '>');
    }
    int plain = reading->count > 0 && !other;
    for (int index = 0; index < reading->count; index++) {
        const md_scan *scan = &reading->scan[index];
        plain &= (scan->depth | scan->html) == 0 && scan->fence == 0;
    }
    if (!plain) {
        return 0;
    }
    for (int index = 0; index < reading->count; index++) {
        md_scan *scan = &reading->scan[index];
        scan->start = scan->para || blank ? -1 : start;
        scan->bar = 0;
        scan->pipe = blank ? scan->pipe : pipe;
        scan->table = blank ? 0 : scan->table;
        scan->para = !blank;
    }
    reading->at = end + 1;
    return 1;
}

/* Read the lines of data, a result the writer puts at the end of out, that start before stop, for md_label_fenced. */
static void md_fence_reading_to(const md_ctx *ctx, const Py_UCS4 *data, Py_ssize_t len, Py_ssize_t stop,
                                md_label_reading *reading) {
    if (reading->count == 0) {
        Py_ssize_t head = md_head_start(ctx->out.data, ctx->out.len);
        Py_ssize_t later = md_columns(ctx->prefix.data, 0, ctx->prefix.len);
        if ((head >= 0 && (md_columns(ctx->out.data, head, ctx->out.len) != later || md_item_widened(ctx, data))) ||
            !md_writer_unblocked(ctx)) {
            reading->count = -1;
            return;
        }
        reading->item = head >= 0 ? md_writer_item_start(ctx, head) : 0;
        if (reading->item < 0) {
            reading->count = -1;
            return;
        }
        md_scan_fresh(&reading->scan[0], 1);
        md_scan_fresh(&reading->scan[1], 0);
        reading->tabbed = later % 4 != 0;
        reading->code = 1;
        reading->count = head < 0 ? 1 + ctx->result_tag : 2;
        if (head < 0) {
            while (data[reading->at] != '\n') {
                TH_WORK_STEP();
                reading->at++;
            }
            reading->at++;
        }
    }
    while (reading->count > 0 && reading->at < stop) {
        Py_ssize_t end = reading->at;
        while (end < len && data[end] != '\n') {
            TH_WORK_STEP();
            end++;
        }
        if (reading->item > 0) {
            Py_ssize_t text = reading->at;
            while (text < end && (data[text] == ' ' || data[text] == '\t')) {
                TH_WORK_STEP();
                text++;
            }
            /* a blank line after the writer's list item's blank first line leaves the item */
            reading->count = reading->item == 1 && text == end ? -1 : reading->count;
            reading->item = text == end ? reading->item - 1 : 0;
        }
#ifdef MD_CHECK_PASSES
        md_label_reading check;
        md_reading_copy(&check, reading);
        md_reading_line(&check, data, end, ctx->result_tag);
        if (md_reading_plain_line(reading, data, end, ctx->result_tag)) {
            md_reading_check(&check, reading);
        } else {
            md_reading_line(reading, data, end, ctx->result_tag);
        }
#else
        if (!md_reading_plain_line(reading, data, end, ctx->result_tag)) {
            md_reading_line(reading, data, end, ctx->result_tag);
        }
#endif
    }
}

/* Whether every reading of the lines of data, a result the writer puts at the end of out, up to the line of the `[`
   at open holds a code fence open on that line, so no reader takes the line for a definition (CommonMark 4.5). The
   lines are read from the output's line on as md_label_opens reads them, past writer's lines that open no HTML block
   (md_writer_unblocked), with two differences. As the readings take in every block those lines leave open, a blank line
   starts a reading anew only for one an earlier result may have left open; and a tab among the indentation a line opens
   with in a fence every reading holds outside every container, before no fence character, leaves the readings be. Where
   a reading is lost, or the writer reads its output for the blocks results leave open, it does not. */
static int md_label_fenced(const md_ctx *ctx, const Py_UCS4 *data, Py_ssize_t len, Py_ssize_t open,
                           md_label_reading *reading) {
    Py_ssize_t line = open;
    while (line > 0 && data[line - 1] != '\n') {
        TH_WORK_STEP();
        line--;
    }
    if (line == 0 || ctx->scan.at >= 0) {
        return 0;
    }
    /* the label's line too, which may leave the container that holds the fence */
    md_fence_reading_to(ctx, data, len, line + 1, reading);
    int fenced = reading->count > 0;
    for (int index = 0; index < reading->count; index++) {
        fenced &= reading->scan[index].fence != 0;
    }
    return fenced;
}

/* Whether a line of the result holds a `<` past no more than whitespace and block quote and list item markers, where
   it may open an HTML block; the first line counts as one, wherever the output's line leaves it. */
static int md_result_tag_head(PyObject *result) {
    static const char lead[] = " \t>-+*.)0123456789";
    int kind = PyUnicode_KIND(result);
    const void *text = PyUnicode_DATA(result);
    int head = 1;
    for (Py_ssize_t at = 0; at < PyUnicode_GET_LENGTH(result); at++) {
        TH_WORK_STEP();
        Py_UCS4 ch = PyUnicode_READ(kind, text, at);
        if (ch == '<' && head) {
            return 1;
        }
        head = ch == '\n' || (head && ch < 0x80 && memchr(lead, (int)ch, sizeof(lead) - 1) != NULL);
    }
    return 0;
}

/* Write a code block's text, text up to end with the skip characters after each line ending left out, as a raw
   `<pre>` on one line, every space and ASCII punctuation character as a character reference: no line of it can close a
   code fence or end an HTML block, whatever a reader has open around it, and no character of it is markup. Its class
   names lang, or language where lang is empty and language is not NULL; apart puts a space in the `<code>` tag where
   it has no class, so it ends a link destination text before it starts (CommonMark 4.7, 6.3). */
static void md_put_raw_code(sbuf *out, const Py_UCS4 *text, Py_ssize_t end, Py_ssize_t skip, const Py_UCS4 *lang,
                            Py_ssize_t lang_len, const char *language, int apart) {
    sbuf_puts(out, "<pre><code");
    if (lang_len > 0) {
        sbuf_puts(out, " class=\"language-");
        sbuf_put_run(out, lang, lang_len);
        sbuf_putc(out, '"');
    } else if (language != NULL) {
        sbuf_puts(out, " class=\"language-");
        md_puts8(out, language);
        sbuf_putc(out, '"');
    } else if (apart) {
        sbuf_putc(out, ' ');
    }
    sbuf_putc(out, '>');
    for (Py_ssize_t index = 0; index < end; index++) {
        TH_WORK_STEP();
        if (is_space(text[index]) || md_is_ascii_punct(text[index])) {
            sbuf_puts(out, "&#");
            md_put_decimal(out, text[index]);
            sbuf_putc(out, ';');
        } else {
            sbuf_putc(out, text[index]);
        }
        index += text[index] == '\n' ? skip : 0;
    }
    sbuf_puts(out, "</code></pre>");
}

/* Whether every reading holds the writer's code fence of fence backticks open, from an opening line indented by no
   columns where indented, or with fence 0, no code fence. */
static int md_reading_holds(const md_label_reading *reading, Py_ssize_t fence, int indented) {
    int holds = reading->count > 0;
    for (int index = 0; index < reading->count; index++) {
        const md_scan *scan = &reading->scan[index];
        holds &= fence == 0 ? scan->fence == 0
                            : scan->fence == '`' && scan->fence_len == fence && (!indented || scan->fence_indent == 0);
    }
    return holds;
}

/* Whether some reading holds a container open, or the code fence indented by some columns. */
static int md_reading_contained(const md_label_reading *reading) {
    int contained = 0;
    for (int index = 0; index < reading->count; index++) {
        contained |= reading->scan[index].depth > 0 || reading->scan[index].fence_indent > 0;
    }
    return contained;
}

/* Whether every reading holds the writer's code fence of fence backticks open outside every container, with the text
   lines past the opening one read next as they are: no such line can close the fence or change a reading, as a reader
   matches no container before it, and only a line that may end an HTML block an earlier result left open, or a tab
   whose stop the writer's prefix moves, changes the readings. The fence's opening line is the writer's, whose info
   string holds no `|`, so no reading takes the first text line for a table's delimiter row. */
static int md_reading_skips_code(const md_label_reading *reading, Py_ssize_t fence, int tagged) {
    int skips = !tagged && !reading->tabbed && reading->item == 0 && md_reading_holds(reading, fence, 0);
    for (int index = 0; index < reading->count; index++) {
        skips &= reading->scan[index].depth == 0;
    }
    return skips;
}

/* Whether every reading leaves a code fence of the writer's that opens at the start of the next line, with no prefix,
   to hold every line of its text and close on its closing line: each holds no container, block or lazy line open but
   a paragraph, which the fence ends, and no line of the block makes another reading or loses one (md_reading_line).
   With no prefix the result goes on in no list item of the writer's, and a lazy line keeps the container it goes on
   in open. */
static int md_reading_passes_block(const md_label_reading *reading, int tagged) {
    int passes = reading->count > 0 && !reading->tabbed && !tagged;
    for (int index = 0; index < reading->count; index++) {
        const md_scan *scan = &reading->scan[index];
        passes &= (scan->depth | scan->html | scan->table | scan->bar) == 0 && scan->fence == 0;
    }
    return passes;
}

/* Take every reading past a block md_reading_passes_block passes, of a fence of fence backticks: as md_scan_line
   leaves it after the closing line. */
static void md_reading_past_block(md_label_reading *reading, Py_ssize_t fence) {
    for (int index = 0; index < reading->count; index++) {
        md_scan *scan = &reading->scan[index];
        scan->fence_len = fence;
        scan->fence_indent = 0;
        scan->para = scan->pipe = 0;
        scan->start = -1;
    }
}

/* Whether a block written on one line (md_put_raw_code) after the line of data from line to start, and before the
   after_len characters at after that the line goes on with, starts a line of its own, under the writer's prefix: after
   a run of backticks or tildes, or on a line that may open a code fence past whitespace and container markers, it would
   go into the fence. Where every reading of the lines before (held, at the line where it holds any) takes the line up
   to start alone for an opening backtick fence, the whole line opens none, as its info string holds a backtick past
   the block (CommonMark 4.5), and a line of its own would make the line before it one: there it stays, unless a run
   past it as long as the opening one pairs with that into a code span (6.1), which would show the block as its HTML
   source. The block holds no backtick. A result's first line goes on the output's, and so holds the block only where
   the writer put the result at the head of a line of its own, which the readings start at. */
static int md_line_opens_fence(const md_label_reading *held, const Py_UCS4 *data, Py_ssize_t line, Py_ssize_t start,
                               const Py_UCS4 *after, Py_ssize_t after_len) {
    Py_ssize_t at = line;
    while (at < start && md_line_lead(data[at])) {
        TH_WORK_STEP();
        at++;
    }
    Py_UCS4 mark = 0;
    Py_ssize_t run = md_fence_run(data, at, start, &mark);
    if (run == 0) {
        return data[start - 1] == '`' || data[start - 1] == '~';
    }
    int ticked = 0;
    int paired = 0;
    for (Py_ssize_t index = 0; mark == '`' && index < after_len;) {
        Py_ssize_t ticks = 0;
        while (index < after_len && after[index] == '`') {
            TH_WORK_STEP();
            ticks++;
            index++;
        }
        ticked |= ticks > 0;
        paired |= ticks == run;
        index += ticks == 0;
    }
    /* a tab among the indentation and markers stops at a column the readings do not count */
    int opens = ticked && !paired && held->count > 0;
    for (Py_ssize_t index = line; opens && held->tabbed && index < at; index++) {
        TH_WORK_STEP();
        opens = data[index] != '\t';
    }
    for (int index = 0; opens && index < held->count; index++) {
        md_scan scan = held->scan[index];
        md_scan_line(&scan, data, line, start);
        opens = !scan.lost && held->scan[index].fence == 0 && scan.fence == '`';
    }
    return !opens;
}

/* Whether the result goes on past the closing fence of the code block the writer fenced at marks[mark], on the fence's
   line, with text that keeps the fence from closing: anything but more backticks and then spaces and tabs (CommonMark
   4.5). The text after it would be code up to the next fence. */
static int md_fence_tailed(PyObject *result, const md_origin *marks, Py_ssize_t mark, Py_ssize_t mark_count) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    int kind = PyUnicode_KIND(result);
    const void *data = PyUnicode_DATA(result);
    /* as md_unfence_code finds the closing fence */
    Py_ssize_t past = mark + 1 < mark_count ? marks[mark + 1].at : len;
    Py_ssize_t at = past;
    if (marks[mark].id != MD_ORIGIN_FENCE) {
        Py_ssize_t opener = marks[mark].at - 1;
        while (PyUnicode_READ(kind, data, opener) != '\n') {
            TH_WORK_STEP();
            opener--;
        }
        at = past + 1 + (marks[mark].at - opener - 1) - marks[mark].id;
    }
    while (at < len && PyUnicode_READ(kind, data, at) == '`') {
        TH_WORK_STEP();
        at++;
    }
    while (at < len && (PyUnicode_READ(kind, data, at) == ' ' || PyUnicode_READ(kind, data, at) == '\t')) {
        TH_WORK_STEP();
        at++;
    }
    return at < len && PyUnicode_READ(kind, data, at) != '\n';
}

/* Whether origin id marks text rather than a code block the writer fenced. */
static inline int md_origin_text(Py_ssize_t id) {
    return id >= MD_ORIGIN_EITHER || id <= MD_ORIGIN_SPAN;
}

/* The code of the element source names, into content, as md_emit_code_span reads it: its length. */
static Py_ssize_t md_span_code_text(md_ctx *ctx, const md_span_source *source, sbuf *content) {
    md_collect_code_text(ctx->tree, source->node, content, source->block ? '\n' : ' ');
    Py_ssize_t len = md_code_newlines(content->data, content->len);
    /* the span was written, so only an allocation failure leaves no code */
    if (source->block && len > 0 && content->data[len - 1] == '\n') { /* GCOVR_EXCL_BR_LINE: unforceable */
        len--;
    }
    return len;
}

/* How md_put_span_code writes a span's code. */
enum { MD_SPAN_HTML, MD_SPAN_BARE, MD_SPAN_PLAIN };

/* The code of the element source names as inline HTML (MD_SPAN_HTML): a `<code>` element holding it as character
   references, which no Markdown reads into, and a line break of a code block as `<br>`, the one way a line of a heading
   or a table cell can show it. MD_SPAN_BARE writes the references alone, a line break one of them, which hold no `<`,
   `>`, quote or backtick for raw HTML around them to end at or a backtick of the converters to pair with.
   MD_SPAN_PLAIN writes the code as it is, a line ending as a space, for a code span of the converters that holds it,
   which shows it as written (md_unspan_plain). */
static void md_put_span_code(md_ctx *ctx, sbuf *out, const md_span_source *source, int form) {
    sbuf content = {0};
    Py_ssize_t len = md_span_code_text(ctx, source, &content);
    out->failed |= content.failed;
    if (form == MD_SPAN_PLAIN) {
        for (Py_ssize_t index = 0; index < len; index++) {
            TH_WORK_STEP();
            sbuf_putc(out, content.data[index] == '\n' ? ' ' : content.data[index]);
        }
        PyMem_Free(content.data);
        return;
    }
    int bare = form == MD_SPAN_BARE;
    sbuf_puts(out, bare ? "" : "<code>");
    int colon = 0;
    for (Py_ssize_t index = 0; bare && !colon && index < len; index++) {
        TH_WORK_STEP();
        colon = content.data[index] == ':';
    }
    if (colon) { /* a link destination decodes the references, so the span's backtick keeps them from naming a scheme */
        sbuf_puts(out, "&#96;");
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        TH_WORK_STEP();
        Py_UCS4 character = content.data[index];
        if (character == '\n' && source->block && !bare) {
            sbuf_puts(out, "<br>");
        } else if (is_space(character) || md_is_ascii_punct(character)) {
            sbuf_puts(out, "&#");
            md_put_decimal(out, character);
            sbuf_putc(out, ';');
        } else {
            sbuf_putc(out, character);
        }
    }
    sbuf_puts(out, bare ? "" : "</code>");
    PyMem_Free(content.data);
}

static void md_fence_lead_step(md_fence_lead *read, Py_UCS4 character) {
    int mark = character == '`' || character == '~';
    read->head = mark && character == read->last ? read->head : read->lead;
    read->run = mark && character == read->last ? read->run + 1 : mark;
    static const char markers[] = " \t>-*+.)0123456789";
    read->lead = character == '\n' ||
                 (read->lead && character < 128 && memchr(markers, (int)character, sizeof markers - 1) != NULL);
    read->fence |= read->run >= 3 && read->head;
    read->last = character;
}

/* The output's last line read as md_fence_lead_step reads it. The line only grows between calls, so the reading
   resumes where the last one stopped, and a line that many results go on costs its length once and not once per
   result; md_forget_label_walks drops the reading wherever the output changes before its end or gives way to another
   buffer. */
static md_fence_lead md_out_fence_lead(md_ctx *ctx) {
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t stop = ctx->fence_read_to < 0 ? 0 : ctx->fence_read_to;
    Py_ssize_t line = ctx->out.len;
    while (line > stop && data[line - 1] != '\n') {
        TH_WORK_STEP();
        line--;
    }
    if (ctx->fence_read_to < 0 || line > stop) {
        ctx->fence_read = (md_fence_lead){.lead = 1};
    } else {
        line = ctx->fence_read_to;
    }
    for (Py_ssize_t index = line; index < ctx->out.len; index++) {
        TH_WORK_STEP();
        md_fence_lead_step(&ctx->fence_read, data[index]);
    }
    ctx->fence_read_to = ctx->out.len;
    return ctx->fence_read;
}

/* Whether the `<` at data[at] may open raw HTML to a reader (CommonMark 6.6), which reads it as text where it starts a
   tag whose name runs into a character a tag name cannot hold, as in `<http://`, an end tag with more than whitespace
   after its name, or `<!` with no comment, CDATA section or declaration after it. */
static int md_html_named(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len) {
    if (at + 1 < len && data[at + 1] == '!') {
        return (at + 2 < len && is_ascii_alpha(data[at + 2])) || md_iprefix(data, at, len, "<!--") ||
               md_iprefix(data, at, len, "<![cdata[");
    }
    int end = at + 1 < len && data[at + 1] == '/';
    Py_ssize_t from = at + 1 + end;
    if (from == len || !is_ascii_alpha(data[from])) {
        return !end;
    }
    Py_ssize_t to = from + 1;
    while (to < len && (is_ascii_alpha(data[to]) || is_ascii_digit(data[to]) || data[to] == '-')) {
        TH_WORK_STEP();
        to++;
    }
    while (end && to < len && is_space(data[to])) {
        TH_WORK_STEP();
        to++;
    }
    return to == len || data[to] == '>' || (!end && (is_space(data[to]) || data[to] == '/'));
}

/* The end a reader waits for in the raw HTML that the `<` at data[at] opens where a browser's tokenizer may end it
   sooner (CommonMark 6.6), with *least set to the length of the shortest such construct, or NULL where the two end it
   alike: a processing instruction ends at `?>`, a comment at `-->`, which `<!-->` holds already, and a CDATA section at
   `]]>`, where a browser ends each at the first `>`, or a comment at `--!>` too. */
static const char *md_html_awaits(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len, Py_ssize_t *least) {
    if (md_iprefix(data, at, len, "<?")) {
        *least = 4;
        return "?>";
    }
    if (md_iprefix(data, at, len, "<!--")) {
        *least = 5;
        return "-->";
    }
    if (md_iprefix(data, at, len, "<![cdata[")) {
        *least = 12;
        return "]]>";
    }
    return NULL;
}

enum { MD_HTML_SPAN_IN = 1, MD_HTML_LEFT_OPEN = 2 };

/* Whether a blank line follows the line ending at data[at], which ends the paragraph. */
static int md_blank_after(const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t len) {
    Py_ssize_t index = at + 1;
    while (index < len && (data[index] == ' ' || data[index] == '\t')) {
        TH_WORK_STEP();
        index++;
    }
    return index < len && data[index] == '\n';
}

/* Whether the `<` at data[open], which only spaces lead on its line or which starts data, may open an HTML block
   (CommonMark 4.6): one that runs past a blank line, or one whose raw HTML a browser reads on past it. A line ending
   follows it. */
static int md_html_block_may(const Py_UCS4 *data, Py_ssize_t open) {
    Py_ssize_t start = open;
    while (start > 0 && (data[start - 1] == ' ' || data[start - 1] == '\t')) {
        TH_WORK_STEP();
        start--;
    }
    Py_ssize_t end = open;
    while (data[end] != '\n') {
        TH_WORK_STEP();
        end++;
    }
    Py_ssize_t after = 0;
    return (start == 0 || data[start - 1] == '\n') && md_html_block_start(data, open, end, 1, &after) != 0;
}

/* The longest backtick run md_tick_skip pairs, a longer one read as text. */
#define MD_TICKS 16

typedef struct {
    Py_ssize_t end;                /* the runs below are read up to here, a blank line or the end of the stretch */
    Py_ssize_t last[MD_TICKS + 1]; /* the start of the last run of each length, -1 for none */
} md_ticks;

/* Past the code span that the converters' backtick run at data[at] opens in their stretch of text up to past, which a
   reader reads as code and no raw HTML: past its closing run of as many backticks, which ticks tells exists without
   looking, as md_lt_code_close does; past the run alone where none follows before a blank line or past, or where it
   is longer than MD_TICKS. A closing run in the writer's text is not looked for, which leaves the code read as text. */
static Py_ssize_t md_tick_skip(md_ticks *ticks, const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t past, Py_ssize_t len) {
    Py_ssize_t end = at;
    while (end < past && data[end] == '`') {
        TH_WORK_STEP();
        end++;
    }
    if (at >= ticks->end) {
        Py_ssize_t stop = at;
        while (stop < past && !(data[stop] == '\n' && md_blank_after(data, stop, len))) {
            TH_WORK_STEP();
            stop++;
        }
        ticks->end = stop;
        for (int run = 0; run <= MD_TICKS; run++) {
            ticks->last[run] = -1;
        }
        Py_ssize_t start = at;
        for (Py_ssize_t index = at; index <= stop; index++) {
            TH_WORK_STEP();
            if (index == stop || data[index] != '`') {
                /* a run that the writer's text after the stretch lengthens is no closing run */
                int whole = index - start <= MD_TICKS && (index == len || data[index] != '`');
                ticks->last[whole ? index - start : 0] = start;
                start = index + 1;
            }
        }
    }
    Py_ssize_t run = end - at;
    if (run > MD_TICKS || ticks->last[run] < end) {
        return end;
    }
    for (Py_ssize_t index = end;;) {
        Py_ssize_t start = index;
        while (index < ticks->end && data[index] == '`') {
            TH_WORK_STEP();
            index++;
        }
        if (index - start == run) {
            return index;
        }
        index += index == start;
    }
}

/* The reading md_html_reach keeps from one stretch of the text to the next (md_reach_read). */
typedef struct {
    md_tok tok;
    const char *awaits;
    Py_ssize_t least;
    Py_ssize_t open;
    int inner;  /* a `<` that may open raw HTML was read since open */
    int linked; /* a `<` read as text that a `>` may still end as an autolink */
    Py_ssize_t index;
} md_reach;

/* Whether reach stands in raw HTML: a browser's tokenizer or a reader has yet to end it. */
static inline int md_reach_open(const md_reach *reach) {
    return reach->tok.state != MD_TOK_DATA || reach->awaits != NULL;
}

/* Read on in data, as md_html_reach does, over the stretch from at to past whose origin is id. */
static void md_reach_read(md_reach *reach, const Py_UCS4 *data, Py_ssize_t len, Py_ssize_t at, Py_ssize_t id,
                          Py_ssize_t past) {
    md_tok tok = reach->tok;
    const char *awaits = reach->awaits;
    Py_ssize_t least = reach->least;
    Py_ssize_t open = reach->open;
    int inner = reach->inner;
    int linked = reach->linked;
    Py_ssize_t index = reach->index;
    int converter = id > MD_ORIGIN_WRITER || id == MD_ORIGIN_EITHER;
    md_ticks ticks = {.end = 0};
    index = index > at ? index : at;
    while (index < past && (converter || tok.state != MD_TOK_DATA || awaits != NULL)) {
        TH_WORK_STEP();
        int markdown = converter && tok.state == MD_TOK_DATA && awaits == NULL;
        Py_UCS4 character = data[index];
        /* the tokenizer reads text outside raw HTML up to a `<` as text */
        if (markdown && character != '<' && character != '\\' && (character != '`' || linked)) {
            linked &= character != '>' && !is_space(character);
            index++;
            continue;
        }
        if (markdown && character == '`') {
            index = md_tick_skip(&ticks, data, index, past, len);
            continue;
        }
        if (markdown && character == '\\' && index + 1 < len && md_is_ascii_punct(data[index + 1])) {
            index += 2;
            continue;
        }
        if (markdown && character == '<' && !md_html_named(data, index, len)) {
            linked = 1;
            index++;
            continue;
        }
        if (markdown && character == '<') {
            awaits = md_html_awaits(data, index, len, &least);
            open = index;
            inner = 0;
        }
        if (!markdown && character == '\n' && tok.state != MD_TOK_TEXT && !inner && md_blank_after(data, index, len) &&
            !md_html_block_may(data, open)) {
            tok = (md_tok){.state = MD_TOK_DATA, .text = -1};
            awaits = NULL;
            continue;
        }
        inner |= !markdown && character == '<' && data[index - 1] != '\\' && md_html_named(data, index, len);
        /* in a tag or the text of a raw text element, which no reader ends early, the tokenizer reads on up to the
           `>` that may end it, a `<` or backslash that may open more once it does or a line ending */
        Py_ssize_t stop = index + 1;
        while (awaits == NULL && tok.state != MD_TOK_DATA && stop < past && data[stop - 1] != '>' &&
               data[stop] != '<' && data[stop] != '\\' && data[stop] != '\n') {
            TH_WORK_STEP();
            stop++;
        }
        index = md_tok_run(&tok, data, index, stop, len);
        Py_ssize_t size = awaits == NULL ? 0 : (Py_ssize_t)strlen(awaits);
        if (awaits != NULL && index - open >= least && md_ucs4_ieq(&data[index - size], size, awaits)) {
            awaits = NULL;
        }
    }
    *reach = (md_reach){tok, awaits, least, open, inner, linked, index};
}

/* Where raw HTML that a `<` of the converters opened stands in data, which marks tell (md_result_origins), or all of
   which is the converters' without marks: MD_HTML_SPAN_IN where a code span of the writer's starts in it, and
   MD_HTML_LEFT_OPEN where it is open at the end. It is open from the `<` until both a browser's tokenizer
   (md_tok_run) and a reader (md_html_awaits) end it, reading the converters' text and the writer's text it holds; a
   `<` a reader takes for text (md_html_named), one in a code span of the converters' (md_tick_skip) or a backslash of
   the converters' escapes opens nothing. A construct left open at the end of its paragraph counts as open, since what
   follows the result may end it, unless a blank line ends the paragraph, which leaves its `<` as text to a reader:
   one that may open an HTML block, the text of a raw text element and one with a `<` that may open raw HTML after it
   stay open, since a browser may read on in them. A backtick after a `<` that takes no `>` up to it may sit in an
   autolink and opens no span. */
static int md_html_reach(const Py_UCS4 *data, Py_ssize_t len, const md_origin *marks, Py_ssize_t mark_count) {
    md_reach reach = {.tok = {.state = MD_TOK_DATA, .text = -1}};
    for (Py_ssize_t mark = -1; mark < mark_count; mark++) {
        Py_ssize_t id = mark < 0 ? MD_ORIGIN_EITHER : marks[mark].id;
        if (id <= MD_ORIGIN_SPAN && md_reach_open(&reach)) {
            return MD_HTML_SPAN_IN;
        }
        md_reach_read(&reach, data, len, mark < 0 ? 0 : marks[mark].at, id,
                      mark + 1 < mark_count ? marks[mark + 1].at : len);
    }
    return md_reach_open(&reach) ? MD_HTML_LEFT_OPEN : 0;
}

/* Feed tok the text from at to past, of data whose length is len, on from where *fed left off, which a `<!--` or an end
   tag read whole may put past at. */
static void md_tok_feed(md_tok *tok, Py_ssize_t *fed, const Py_UCS4 *data, Py_ssize_t at, Py_ssize_t past,
                        Py_ssize_t len) {
    *fed = md_tok_run(tok, data, *fed > at ? *fed : at, past, len);
}

/* The most md_reach_shut writes: two quotes, a `>` and two end tags of the longest raw text element name. */
#define MD_REACH_CLOSER 32

/* End, into out, the tag that a browser stands in at data[at] in either reading, where a span goes as its code's
   character references alone: reach, as a reader passes the text on, and raw, as a browser reads it whole, which an
   HTML block does, a backslash escaping nothing there. A browser decodes the references in an attribute value, a URL
   or a handler among them, and reads letters as a tag or attribute name, so the tag ends before them with the quote of
   a quoted value and a `>`, the end tag of a raw text element after it, which would read them as script. A reader
   reads such a tag as text or ends it there too. The reading in no tag reads what ends the other's. Returns how much
   it wrote, at *point. */
static Py_ssize_t md_reach_shut(md_reach *reach, md_tok *raw, const Py_UCS4 *data, Py_ssize_t at, sbuf *out,
                                Py_ssize_t *point) {
    md_tok *toks[2] = {&reach->tok, raw};
    int tagged[2];
    for (int index = 0; index < 2; index++) {
        int state = toks[index]->state;
        tagged[index] = state >= MD_TOK_LT && state <= MD_TOK_SLASH && (index == 1 || reach->awaits == NULL);
        if (tagged[index] && state == MD_TOK_NAME) {
            md_tok_run(toks[index], data, at, at + 1, at); /* the name ends where the span starts */
        }
    }
    if (!tagged[0] && !tagged[1]) {
        return 0;
    }
    /* at the head of a line the `>` would open a block quote, so it goes after the tag's last text instead */
    Py_ssize_t back = out->len;
    int broken = 0;
    /* GCOVR_EXCL_BR_START: the tag's `<` goes before, so only a buffer that failed to grow runs out */
    while (back > 0 && (out->data[back - 1] == ' ' || out->data[back - 1] == '\t' || out->data[back - 1] == '\n')) {
        /* GCOVR_EXCL_BR_STOP */
        TH_WORK_STEP();
        broken |= out->data[--back] == '\n';
    }
    *point = broken ? back : out->len;
    Py_ssize_t from = out->len;
    Py_UCS4 quote = 0;
    int text = -1;
    for (int index = 0; index < 2; index++) {
        if (tagged[index] && toks[index]->state == MD_TOK_QUOTED && toks[index]->quote != quote) {
            quote = toks[index]->quote;
            sbuf_putc(out, quote);
        }
    }
    sbuf_putc(out, '>');
    for (int index = 0; index < 2; index++) {
        /* past `<` or `</` it is an earlier tag's */
        if (tagged[index] && toks[index]->state >= MD_TOK_NAME && toks[index]->text >= 0 && toks[index]->text != text) {
            text = toks[index]->text;
            md_puts8(out, "</");
            md_puts8(out, MD_HTML_TEXT_NAMES[text]);
            sbuf_putc(out, '>');
        }
    }
    Py_ssize_t size = out->len - from;
    if (!out->failed && *point < from) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        Py_UCS4 closer[MD_REACH_CLOSER];
        memcpy(closer, &out->data[from], sizeof(Py_UCS4) * (size_t)size);
        memmove(&out->data[*point + size], &out->data[*point], sizeof(Py_UCS4) * (size_t)(from - *point));
        memcpy(&out->data[*point], closer, sizeof(Py_UCS4) * (size_t)size);
    }
    for (int index = 0; index < 2; index++) {
        if (tagged[index]) {
            *toks[index] = (md_tok){.state = MD_TOK_DATA, .text = -1};
        } else {
            md_tok_run(toks[index], out->data, *point, *point + size, out->len);
        }
    }
    return size;
}

/* Ends each result md_hold_written keeps, which no code point of the text reaches. */
#define MD_HELD_END ((Py_UCS4)0x110000)

/* Keep the outermost result, written from emitted on in the output, for md_result_lt to read: whole, as the
   converters' text, which holds the writer's escaped, past the prefix the writer put at the head of each of its lines,
   as a reader reads them. Only a later result's span asks whether it left raw HTML open, so most are never read. */
static TH_NOINLINE void md_hold_written(md_ctx *ctx, Py_ssize_t emitted) {
    sbuf *held = &ctx->lt_held;
    sbuf_reserve(held, ctx->out.len - emitted + 1);
    if (held->failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;         /* GCOVR_EXCL_LINE: allocation-failure path, unreachable from a test */
    }
    /* the prefix read at the head of the line, which md_newline writes whole after each line ending */
    Py_ssize_t shared = ctx->prefix.len;
    for (Py_ssize_t index = emitted; ctx->prefix.len > 0 && index < ctx->out.len; index++) {
        TH_WORK_STEP();
        Py_UCS4 character = ctx->out.data[index];
        int skip = shared < ctx->prefix.len;
        shared = character == '\n' ? 0 : shared + skip;
        held->data[held->len] = character;
        held->len += !skip;
    }
    if (ctx->prefix.len == 0) {
        memcpy(&held->data[held->len], &ctx->out.data[emitted], sizeof(Py_UCS4) * (size_t)(ctx->out.len - emitted));
        held->len += ctx->out.len - emitted;
    }
    held->data[held->len++] = MD_HELD_END;
}

/* Whether a result a converter wrote a `<` in may have left raw HTML open (md_html_reach), reading the results
   md_hold_written kept once, each from the tokenizer's data state. */
static int md_result_lt(md_ctx *ctx) {
    sbuf *held = &ctx->lt_held;
    Py_ssize_t start = 0;
    for (Py_ssize_t index = 0; !ctx->result_lt && index < held->len; index++) {
        TH_WORK_STEP();
        if (held->data[index] == MD_HELD_END) {
            ctx->result_lt = md_html_reach(&held->data[start], index - start, NULL, 0) != 0;
            start = index + 1;
        }
    }
    ctx->result_lt |= held->failed;
    held->len = 0;
    return ctx->result_lt;
}

/* Whether the run of backticks or tildes that ends at data[at], which only container markers and spaces lead on its
   line, opens a code fence (CommonMark 4.5): a backtick fence takes no backtick in its info string. With spanned, the
   spans the line holds, from marks walked from mark on, are read as written as HTML, which takes their backticks off
   it. */
static int md_fence_opens(const Py_UCS4 *data, Py_ssize_t len, Py_ssize_t at, const md_origin *marks,
                          Py_ssize_t mark_count, Py_ssize_t mark, int spanned) {
    if (data[at] == '~') {
        return 1;
    }
    int run = 1;
    for (Py_ssize_t index = at + 1; index < len && data[index] != '\n'; index++) {
        TH_WORK_STEP();
        while (mark + 1 < mark_count && marks[mark + 1].at <= index) {
            mark++;
        }
        int tick = data[index] == '`' && !(spanned && mark >= 0 && marks[mark].id <= MD_ORIGIN_SPAN);
        if (tick && !run) {
            return 0;
        }
        run &= tick;
    }
    return 1;
}

/* What a code span of the result may sit in that the `<code>` form of md_put_span_code would break, so that no span of
   the result takes it: MD_UNSPAN_FENCE past a run of three backticks or tildes that opens a code fence, in the fence
   or on its opening line (CommonMark 4.5), where the spans stay as the writer wrote them; MD_UNSPAN_HTML in raw HTML
   a `<` of the converters opened and left open there (md_html_reach), or that an earlier result left open (held), a
   comment, a processing instruction, a declaration, a tag or the text of a raw text element, which the `>` of its
   HTML would end early, but which a reader may take for text all the same; 0 for neither, -1 on failure. Writing the
   spans before such a place and not the ones after would leave a backtick of the converters that the earlier ones
   paired with to pair with a later one instead. A run that opens a fence only once the spans' backticks leave its
   line keeps none: where it ends goes in *runs, ascending, *run_count of them, for a backtick to keep it shut. */
enum { MD_UNSPAN_FENCE = 1, MD_UNSPAN_HTML = 2 };

static int md_unspan_raw(md_ctx *ctx, const Py_UCS4 *data, Py_ssize_t len, const md_origin *marks,
                         Py_ssize_t mark_count, int held, Py_ssize_t **runs, Py_ssize_t *run_count) {
    Py_ssize_t last = 0; /* the last span's mark, or the first mark when none is a span */
    for (Py_ssize_t mark = 0; mark < mark_count; mark++) {
        TH_WORK_STEP();
        last = marks[mark].id <= MD_ORIGIN_SPAN ? mark : last;
    }
    /* the line the result goes on, which line_start, read only for wrapping, may not have reached */
    md_fence_lead read = md_out_fence_lead(ctx);
    int fence = read.fence;
    Py_ssize_t mark = -1;
    for (Py_ssize_t index = 0; !fence && index < marks[last].at; index++) {
        TH_WORK_STEP();
        md_fence_lead_step(&read, data[index]);
        /* a run that leads its line, read where it ends, or where the last span starts, past which none is read */
        if (read.run < 3 || !read.head || (data[index + 1] == data[index] && index + 1 < marks[last].at)) {
            continue;
        }
        /* the last span's mark is past index */
        while (marks[mark + 1].at <= index) {
            TH_WORK_STEP();
            mark++;
        }
        fence = md_fence_opens(data, len, index, marks, mark_count, mark, 0);
        /* the converters' part of the run, which is all of it once the spans' backticks leave the line */
        Py_ssize_t at = index + 1 - read.run;
        Py_ssize_t owner = mark;
        while (owner >= 0 && marks[owner].at > at) {
            TH_WORK_STEP();
            owner--;
        }
        Py_ssize_t end = at;
        Py_ssize_t held = owner; /* the mark that holds the character before end */
        while (end <= index && !(owner >= 0 && marks[owner].id <= MD_ORIGIN_SPAN)) {
            TH_WORK_STEP();
            held = owner;
            end++;
            owner += marks[owner + 1].at == end;
        }
        int opens = !fence && end - at >= 3 && md_fence_opens(data, len, end - 1, marks, mark_count, held, 1);
        if (opens) {
            Py_ssize_t *grown = PyMem_Realloc(*runs, sizeof(Py_ssize_t) * (size_t)(*run_count + 1));
            if (grown == NULL) {  /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
                PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
                return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            *runs = grown;
            grown[(*run_count)++] = end;
        }
    }
    if (fence || held) {
        return fence ? MD_UNSPAN_FENCE : MD_UNSPAN_HTML;
    }
    /* only a `<` of the converters opens raw HTML */
    int lt = 0;
    for (Py_ssize_t index = 0; index < marks[0].at; index++) {
        TH_WORK_STEP();
        lt |= data[index] == '<';
    }
    for (Py_ssize_t at = 0; at < mark_count; at++) {
        Py_ssize_t id = marks[at].id;
        Py_ssize_t past = at + 1 < mark_count ? marks[at + 1].at : len;
        for (Py_ssize_t index = marks[at].at; (id > MD_ORIGIN_WRITER || id == MD_ORIGIN_EITHER) && index < past;
             index++) {
            TH_WORK_STEP();
            lt |= data[index] == '<';
        }
    }
    return lt && (md_html_reach(data, len, marks, mark_count) & MD_HTML_SPAN_IN) ? MD_UNSPAN_HTML : 0;
}

/* The marks with each closer md_reach_shut put in (shuts, where it went and its length in pairs) read as text of the
   converter whose tag it ends, the last one with a mark before it or else own, and the text after it as before: a
   rewrite of the writer's text that came after this one would otherwise take the closer for the writer's and end
   nothing. A mark where the closer went starts after it. 0, or -1 when the marks fail to grow. */
static int md_shut_marks(md_origin **marks, Py_ssize_t *mark_count, md_origin *room, const Py_ssize_t *shuts,
                         Py_ssize_t shut_count, Py_ssize_t own) {
    md_origin *grown = PyMem_Malloc(sizeof(md_origin) * (size_t)(*mark_count + 2 * shut_count));
    if (grown == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    const md_origin *old = *marks;
    Py_ssize_t count = 0;
    Py_ssize_t mark = 0;
    Py_ssize_t converter = own;
    Py_ssize_t id = MD_ORIGIN_EITHER;
    for (Py_ssize_t shut = 0; shut < shut_count; shut++) {
        Py_ssize_t point = shuts[2 * shut];
        Py_ssize_t past = point + shuts[2 * shut + 1];
        /* the span the closer goes before has a mark at or past it */
        for (; old[mark].at < point; mark++) {
            TH_WORK_STEP();
            id = old[mark].id;
            converter = id > MD_ORIGIN_WRITER ? id : converter;
            grown[count++] = old[mark];
        }
        grown[count++] = (md_origin){point, converter};
        int moved = 0;
        for (; mark < *mark_count && old[mark].at == point; mark++) {
            TH_WORK_STEP();
            id = old[mark].id;
            grown[count++] = (md_origin){past, id};
            moved = 1;
        }
        if (!moved) {
            grown[count++] = (md_origin){past, id};
        }
    }
    for (; mark < *mark_count; mark++) {
        TH_WORK_STEP();
        grown[count++] = old[mark];
    }
    if (*marks != room) {
        PyMem_Free(*marks);
    }
    *marks = grown;
    *mark_count = count;
    return 0;
}

/* Whether each backtick run of text, read from its start outside a code span, opens a code span that the next run of
   its length closes (CommonMark 6.1), with no backslash before a backtick outside one, which readers part ways on: 1
   with in[index] set for each character a code span holds, 0 where a run, or one longer than MD_TICKS, has no closer,
   -1 on failure. */
static int md_ticks_pair(const Py_UCS4 *text, Py_ssize_t len, uint8_t *in) {
    Py_ssize_t count = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        TH_WORK_STEP();
        count += text[index] == '`' && (index == 0 || text[index - 1] != '`');
    }
    Py_ssize_t *start = PyMem_Malloc(sizeof(Py_ssize_t) * 3 * (size_t)(count + 1));
    if (start == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t *size = &start[count + 1];
    Py_ssize_t *next = &size[count + 1];
    Py_ssize_t run = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        TH_WORK_STEP();
        if (text[index] == '`' && (index == 0 || text[index - 1] != '`')) {
            start[run] = index;
            size[run] = 0;
            while (index + size[run] < len && text[index + size[run]] == '`') {
                TH_WORK_STEP();
                size[run]++;
            }
            run++;
        }
    }
    Py_ssize_t last[MD_TICKS + 1];
    for (int ticks = 0; ticks <= MD_TICKS; ticks++) {
        last[ticks] = -1;
    }
    for (run = count - 1; run >= 0; run--) {
        TH_WORK_STEP();
        next[run] = size[run] <= MD_TICKS ? last[size[run]] : -1;
        if (size[run] <= MD_TICKS) {
            last[size[run]] = run;
        }
    }
    int paired = 1;
    run = 0;
    for (Py_ssize_t index = 0; paired && index < len;) {
        TH_WORK_STEP();
        if (text[index] == '\\' && index + 1 < len && md_is_ascii_punct(text[index + 1])) {
            paired = text[index + 1] != '`';
            index += 2;
            continue;
        }
        if (text[index] != '`') {
            index++;
            continue;
        }
        /* a backtick read here starts the next run: what precedes it is text, an escape or the end of a span */
        Py_ssize_t close = next[run];
        paired = close >= 0;
        for (Py_ssize_t at = index + size[run]; paired && at < start[close]; at++) {
            TH_WORK_STEP();
            in[at] = 1;
        }
        index = paired ? start[close] + size[close] : len;
        run = close + 1;
    }
    PyMem_Free(start);
    return paired;
}

/* Which code spans of the result md_unspan_code rewrites a code span of the converters' text holds, read on the result
   with the spans written as their code alone (MD_SPAN_PLAIN): there a reader shows the code as written, where the
   `<code>` form shows its references. Only a result that holds every backtick run it opens is read, one line that holds
   no `<`, `]` or `|` outside the spans, which no raw HTML, link or table cell may reach into, set outside a table cell
   and a definition's title, where no backtick right before it changes how its runs pair. A backtick run or link
   destination an earlier result left open has the writer write its spans raw, which leaves none to read. A span whose
   code holds a `|` keeps its form, and where the code of some spans changes the pairing, only those with neither a
   backtick nor a backslash, which pair nothing, are read. Sets plain by mark: 1 when any is set, 0, or -1 on failure.
 */
static int md_unspan_plain(md_ctx *ctx, const Py_UCS4 *data, Py_ssize_t len, const md_origin *marks,
                           Py_ssize_t mark_count, uint8_t *plain) {
    if (ctx->in_cell || ctx->title_open || (ctx->out.len > 0 && ctx->out.data[ctx->out.len - 1] == '`')) {
        return 0;
    }
    int ticked = 0;
    for (Py_ssize_t index = 0; index < marks[0].at; index++) {
        TH_WORK_STEP();
        if (data[index] == '\n' || data[index] == '<' || data[index] == ']' || data[index] == '|') {
            return 0;
        }
        ticked |= data[index] == '`';
    }
    /* the code of each span rewritten, by mark, from code[2 * mark] to code[2 * mark + 1] in codes, or -1 */
    Py_ssize_t *code = PyMem_Malloc(sizeof(Py_ssize_t) * 2 * (size_t)mark_count);
    if (code == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    sbuf codes = {0};
    int simple = 1; /* no code holds a backtick or a backslash */
    int found = 0;
    for (Py_ssize_t mark = 0; mark < mark_count; mark++) {
        TH_WORK_STEP();
        Py_ssize_t at = marks[mark].at;
        Py_ssize_t id = marks[mark].id;
        Py_ssize_t past = mark + 1 < mark_count ? marks[mark + 1].at : len;
        code[2 * mark] = -1;
        for (Py_ssize_t index = at; id > MD_ORIGIN_SPAN && index < past; index++) {
            TH_WORK_STEP();
            if (data[index] == '\n' || data[index] == '<' || data[index] == ']' || data[index] == '|') {
                PyMem_Free(code);
                PyMem_Free(codes.data);
                return 0;
            }
            ticked |= (id > MD_ORIGIN_WRITER || id == MD_ORIGIN_EITHER) && data[index] == '`';
        }
        Py_ssize_t slashes = 0;
        while (id <= MD_ORIGIN_SPAN && slashes < at && data[at - 1 - slashes] == '\\') {
            TH_WORK_STEP();
            slashes++;
        }
        const md_span_source *source = id <= MD_ORIGIN_SPAN ? &ctx->span_sources[MD_ORIGIN_SPAN - id] : NULL;
        if (source == NULL || source->block || !(ticked || slashes % 2 == 1 || (past < len && data[past] == '`'))) {
            continue;
        }
        sbuf text = {0};
        Py_ssize_t size = md_span_code_text(ctx, source, &text);
        int piped = 0;
        int paired = 0;
        for (Py_ssize_t index = 0; index < size; index++) {
            TH_WORK_STEP();
            piped |= text.data[index] == '|';
            paired |= text.data[index] == '`' || text.data[index] == '\\';
            text.data[index] = text.data[index] == '\n' ? ' ' : text.data[index];
        }
        codes.failed |= text.failed;
        if (!piped) {
            code[2 * mark] = codes.len;
            sbuf_put_run(&codes, text.data, size);
            code[2 * mark + 1] = codes.len;
            simple &= !paired;
            found = 1;
        }
        PyMem_Free(text.data);
    }
    found &= !codes.failed;
    Py_UCS4 *line = found ? PyMem_Malloc(sizeof(Py_UCS4) * (size_t)(len + codes.len)) : NULL;
    uint8_t *in = line != NULL ? PyMem_Malloc((size_t)(len + codes.len)) : NULL;
    /* where each span's code goes in line, by mark, or -1 */
    Py_ssize_t *put = in != NULL ? PyMem_Malloc(sizeof(Py_ssize_t) * (size_t)mark_count) : NULL;
    int any = found && put == NULL ? -1 : 0; /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
    /* first with every span's code; where that pairs differently or leaves a span out, with the codes that pair nothing
       alone, whose spans left out of a code span change nothing for the others */
    int done = put == NULL;
    for (int round = 0; !done && round < 2 - simple; round++) {
        Py_ssize_t written = 0;
        for (Py_ssize_t index = 0; index < marks[0].at; index++) {
            line[written++] = data[index];
        }
        for (Py_ssize_t mark = 0; mark < mark_count; mark++) {
            TH_WORK_STEP();
            Py_ssize_t from = code[2 * mark];
            int coded = from >= 0;
            for (Py_ssize_t index = from; coded && round == 1 && index < code[2 * mark + 1]; index++) {
                TH_WORK_STEP();
                coded = codes.data[index] != '`' && codes.data[index] != '\\';
            }
            put[mark] = coded ? written : -1;
            Py_ssize_t past = mark + 1 < mark_count ? marks[mark + 1].at : len;
            if (coded) {
                memcpy(&line[written], &codes.data[from], sizeof(Py_UCS4) * (size_t)(code[2 * mark + 1] - from));
                written += code[2 * mark + 1] - from;
            } else if (marks[mark].id <= MD_ORIGIN_SPAN) {
                line[written++] = 'a'; /* a span left as it is pairs its own runs, and one written as HTML holds none */
            } else {
                memcpy(&line[written], &data[marks[mark].at], sizeof(Py_UCS4) * (size_t)(past - marks[mark].at));
                written += past - marks[mark].at;
            }
        }
        memset(in, 0, (size_t)written);
        int paired = md_ticks_pair(line, written, in);
        if (paired < 0) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            any = -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
            break;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int all = 1;
        for (Py_ssize_t mark = 0; mark < mark_count; mark++) {
            TH_WORK_STEP();
            int held = paired && put[mark] >= 0;
            for (Py_ssize_t index = put[mark]; held && index < put[mark] + code[2 * mark + 1] - code[2 * mark];
                 index++) {
                TH_WORK_STEP();
                held = in[index];
            }
            plain[mark] = (uint8_t)held;
            all &= put[mark] < 0 || held;
            any |= held;
        }
        done = paired && (all || round == 1 - simple);
        if (!done) {
            memset(plain, 0, (size_t)mark_count);
            any = 0;
        }
    }
    PyMem_Free(put);
    PyMem_Free(in);
    PyMem_Free(line);
    PyMem_Free(code);
    PyMem_Free(codes.data);
    return any;
}

/* The result with each code span the writer put in a converted element (MD_ORIGIN_SPAN) that the converters' text may
   break written as md_put_span_code writes it: a backtick of theirs before the span may open a span that the span's
   own run closes, or that a run in its code does, or lengthen its opening run, and a backtick right after it, or an
   odd run of backslashes right before it, changes the run that ends or opens it. Any of them leaves the code to read as
   Markdown, its markup live. The writer's own text holds a backtick only escaped, in a code fence or in a code span,
   after whose closing run it writes a span raw, so without such text (span_doubt) no span needs it. Where the spans
   may sit in raw HTML that the `>` of `<code>` would end (md_unspan_raw), such a span is written as its code's
   character references alone, which no raw HTML ends at and no reader takes for markup, at the cost of its code font;
   in a tag, whose attribute values a browser decodes them in, after what ends it (md_reach_shut), read on the text as
   rewritten. Marks move with the text, and what ends a tag takes marks of its own (md_shut_marks). A span that a code
   span of the converters holds goes as its code alone (md_unspan_plain), which sets *plained. As a new reference, or
   NULL on failure. */
static PyObject *md_unspan_code(md_ctx *ctx, PyObject *result, md_origin **marked, Py_ssize_t *marked_count,
                                md_origin *room_marks, Py_ssize_t own, int *plained) {
    md_origin *marks = *marked;
    Py_ssize_t mark_count = *marked_count;
    *plained = 0;
    /* an earlier result may have left a code fence open where the result goes, whose text the spans are */
    if (!ctx->span_doubt || md_in_result_fence(ctx)) {
        return Py_NewRef(result);
    }
    int held = md_result_lt(ctx);
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_UCS4 room[MD_STACK_TEXT];
    Py_UCS4 *data = md_ucs4(result, room);
    if (data == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t *runs = NULL;
    Py_ssize_t run_count = 0;
    int raw = md_unspan_raw(ctx, data, len, marks, mark_count, held, &runs, &run_count);
    if (raw < 0 || raw == MD_UNSPAN_FENCE) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        PyMem_Free(runs);
        if (data != room) {
            PyMem_Free(data);
        }
        return raw < 0 ? NULL : Py_NewRef(result); /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
    }
    int bare = raw == MD_UNSPAN_HTML;
    /* the raw HTML the bare spans go in, as a reader passes it on and as a browser reads the text whole */
    md_reach reach = {.tok = {.state = MD_TOK_DATA, .text = -1}};
    md_tok whole = {.state = MD_TOK_DATA, .text = -1};
    Py_ssize_t fed = 0;
    if (bare) {
        md_reach_read(&reach, data, len, 0, MD_ORIGIN_EITHER, marks[0].at);
        md_tok_feed(&whole, &fed, data, 0, marks[0].at, len);
    }
    /* where each closer went and its length, in pairs, one at most for each span */
    Py_ssize_t *shuts = bare ? PyMem_Malloc(sizeof(Py_ssize_t) * 2 * (size_t)mark_count) : NULL;
    if (bare && shuts == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        PyMem_Free(runs);        /* GCOVR_EXCL_LINE: allocation-failure path */
        if (data != room) {      /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(data);    /* GCOVR_EXCL_LINE: allocation-failure path */
        } /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL; /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* a comment after a fence run changes how the backticks pair, so with one no span goes as its code */
    uint8_t *plain = bare || run_count > 0 ? NULL : PyMem_Calloc((size_t)mark_count, 1);
    *plained = plain != NULL ? md_unspan_plain(ctx, data, len, marks, mark_count, plain) : 0;
    /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
    if ((!bare && run_count == 0 && plain == NULL) || *plained < 0) {
        /* GCOVR_EXCL_BR_STOP */
        PyErr_NoMemory();     /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(plain);    /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(runs);     /* GCOVR_EXCL_LINE: allocation-failure path */
        if (data != room) {   /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(data); /* GCOVR_EXCL_LINE: allocation-failure path */
        } /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL; /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    sbuf text = {0}; /* from the first span rewritten on, the result as rewritten up to copied */
    Py_ssize_t shut_count = 0;
    Py_ssize_t copied = 0;
    Py_ssize_t run = 0;
    int ticked = 0; /* the converters' text so far holds a backtick, from the text before the first mark on */
    for (Py_ssize_t index = 0; !ticked && index < marks[0].at; index++) {
        TH_WORK_STEP();
        ticked = data[index] == '`';
    }
    for (Py_ssize_t mark = 0; mark < mark_count; mark++) {
        TH_WORK_STEP();
        Py_ssize_t at = marks[mark].at;
        Py_ssize_t id = marks[mark].id;
        Py_ssize_t past = mark + 1 < mark_count ? marks[mark + 1].at : len;
        /* a backtick in a comment after the run keeps it from opening a fence, and a reader the comment from showing;
           where raw HTML may hold the run, whose processing instruction a browser would end at the `>`, an escaped one
         */
        for (; run < run_count && runs[run] <= at; run++) {
            sbuf_put_run(&text, &data[copied], runs[run] - copied);
            md_puts8(&text, bare ? "\\`" : "<!--`-->");
            copied = runs[run];
        }
        marks[mark].at += text.len - copied;
        for (Py_ssize_t index = at; !ticked && (id > MD_ORIGIN_WRITER || id == MD_ORIGIN_EITHER) && index < past;
             index++) {
            TH_WORK_STEP();
            ticked = data[index] == '`';
        }
        Py_ssize_t slashes = 0;
        while (id <= MD_ORIGIN_SPAN && slashes < at && data[at - 1 - slashes] == '\\') {
            TH_WORK_STEP();
            slashes++;
        }
        if (id > MD_ORIGIN_SPAN || (!ticked && slashes % 2 == 0 && (past == len || data[past] != '`'))) {
            if (bare) {
                md_reach_read(&reach, data, len, at, id, past);
                md_tok_feed(&whole, &fed, data, at, past, len);
            }
            continue;
        }
        sbuf_put_run(&text, &data[copied], at - copied);
        int form = bare ? MD_SPAN_BARE : plain != NULL && plain[mark] ? MD_SPAN_PLAIN : MD_SPAN_HTML;
        /* the converter's backslash would escape the `<`; paired, it shows as written, as it does in a code span */
        if (slashes % 2 == 1 && form != MD_SPAN_PLAIN) {
            sbuf_putc(&text, '\\');
        }
        Py_ssize_t point = text.len;
        Py_ssize_t shut = bare ? md_reach_shut(&reach, &whole, data, at, &text, &point)
                               : 0; /* a mark past where the closer went moves on with the text after it */
        for (Py_ssize_t moved = mark; shut > 0 && moved >= 0 && marks[moved].at > point; moved--) {
            TH_WORK_STEP();
            marks[moved].at += shut;
        }
        /* the backslash that pairs with the converter's goes with the closer, or a rewrite would read it as escaping
           the closer's first character */
        if (shut > 0) {
            int paired = slashes % 2 == 1; /* no blank comes between the two, so the closer goes right after it */
            shuts[2 * shut_count] = point - paired;
            shuts[2 * shut_count + 1] = shut + paired;
            shut_count++;
        }
        Py_ssize_t code = text.len;
        md_put_span_code(ctx, &text, &ctx->span_sources[MD_ORIGIN_SPAN - id], form);
        /* the references move a comment's dashes on and end nothing else; the span's own text is not read */
        if (bare && reach.tok.state != MD_TOK_DATA) {
            md_tok_run(&reach.tok, text.data, code, text.len, text.len);
        }
        if (bare && whole.state != MD_TOK_DATA) {
            md_tok_run(&whole, text.data, code, text.len, text.len);
        }
        copied = past;
    }
    PyObject *written = NULL;
    if (copied == 0) {
        written = Py_NewRef(result);
    } else {
        sbuf_put_run(&text, &data[copied], len - copied);
        /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
        if (!text.failed &&
            (shut_count == 0 || md_shut_marks(marked, marked_count, room_marks, shuts, shut_count, own) == 0)) {
            /* GCOVR_EXCL_BR_STOP */
            written = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, text.data, text.len);
        }
    }
    PyMem_Free(plain);
    PyMem_Free(shuts);
    PyMem_Free(runs);
    PyMem_Free(text.data);
    if (data != room) {
        PyMem_Free(data);
    }
    return written;
}

#ifdef MD_CHECK_PASSES
/* Abort when the result as the writer's rewrites leave it, read afresh from its start, has a code block it left fenced
   outside the block's own code fence at the end of the block's text in every reading, where the writer assumed it
   inside. Every rewrite that changes which of the result's lines open or close a block comes before this reading, the
   code span rewrite included; a result read on from an open block of the output's (scan) has no fresh start to read
   from. The readings cover the states the output before the result may leave, so only none holding the fence is sure
   to be wrong. */
static void md_unfence_check(const md_ctx *ctx, const Py_UCS4 *data, Py_ssize_t len, const md_origin *marks,
                             Py_ssize_t mark_count) {
    if (ctx->scan.at >= 0) {
        return;
    }
    md_label_reading reading;
    reading.count = 0;
    reading.at = 0;
    reading.tabbed = reading.code = reading.item = 0;
    for (Py_ssize_t mark = 0; mark < mark_count && reading.count >= 0; mark++) {
        if (md_origin_text(marks[mark].id) || marks[mark].id == MD_ORIGIN_FENCE) {
            continue;
        }
        Py_ssize_t end = mark + 1 < mark_count ? marks[mark + 1].at : len;
        md_fence_reading_to(ctx, data, len, end, &reading);
        int held = 0;
        for (int index = 0; index < reading.count; index++) {
            held |= reading.scan[index].fence == '`' && reading.scan[index].fence_len == -marks[mark].id;
        }
        if (reading.count > 0 && !held) {
            abort();
        }
    }
}

/* Abort when a code span the writer wrote as HTML in the result as its rewrites leave it may sit in raw HTML a
   converter opened: a comment, processing instruction, declaration, tag, raw text element or HTML block, which its `>`
   would end early. Each needs a `<` of the converters before it, in the result (md_html_reach) or in an earlier one
   that left it open. */
static void md_unspan_check(const md_ctx *ctx, const Py_UCS4 *data, Py_ssize_t len, const md_origin *marks,
                            Py_ssize_t mark_count) {
    /* the spans left as spans count as the writer's text */
    md_origin *coded = PyMem_Malloc(sizeof(md_origin) * (size_t)mark_count);
    for (Py_ssize_t mark = 0; coded != NULL && mark < mark_count; mark++) {
        Py_ssize_t at = marks[mark].at;
        int html = at < len && (data[at] == '<' || (data[at] == '\\' && at + 1 < len && data[at + 1] == '<'));
        int span = marks[mark].id <= MD_ORIGIN_SPAN && html;
        if (span && ctx->result_lt) {
            abort();
        }
        coded[mark] = (md_origin){at, span || marks[mark].id > MD_ORIGIN_SPAN ? marks[mark].id : MD_ORIGIN_WRITER};
    }
    if (coded != NULL && (md_html_reach(data, len, coded, mark_count) & MD_HTML_SPAN_IN)) {
        abort();
    }
    PyMem_Free(coded);
}
#endif

/* The result with each code block the writer fenced in its text (MD_ORIGIN_CODE, MD_ORIGIN_FENCE) written as
   md_put_raw_code writes it wherever a converter wrote some of the result before the block and the result's lines may
   hold a line of the block out of the writer's code fence: there the text reads as Markdown, its markup live, and the
   writer's closing fence opens a fence of its own. So is a block whose closing fence the result goes on past on its
   line (md_fence_tailed). Each block is read as the blocks before it are written. A block's marks move to its end, the
   others with the text. Without a code block's fence traced (code_traced) it is left as it is. As a new reference, or
   NULL on failure. */
static PyObject *md_unfence_code(const md_ctx *ctx, PyObject *result, md_origin *marks, Py_ssize_t mark_count) {
    if (!ctx->code_traced) {
        return Py_NewRef(result);
    }
    /* the first block after text of the converter's, or with text after its closing fence, before which the result is
       left as it is, unless the output before the result may hold a block open that the result goes on in */
    Py_ssize_t first = 0;
    for (int rewritten = marks[0].at > 0 || ctx->scan.at >= 0;
         first < mark_count &&
         (md_origin_text(marks[first].id) || !(rewritten || md_fence_tailed(result, marks, first, mark_count)));
         first++) {
        TH_WORK_STEP();
        rewritten |= marks[first].id > MD_ORIGIN_WRITER || marks[first].id == MD_ORIGIN_EITHER;
    }
    if (first == mark_count) {
        return Py_NewRef(result);
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_UCS4 room[MD_STACK_TEXT];
    Py_UCS4 *data = md_ucs4(result, room);
    if (data == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    sbuf text = {0}; /* from the first block rewritten on, the result as rewritten up to copied */
    Py_ssize_t copied = 0;
    Py_ssize_t shift = 0; /* where in text a character of data past copied lands, less its index in data */
    md_label_reading reading;
    reading.count = 0;
    reading.at = 0;
    reading.tabbed = reading.code = reading.item = 0;
    md_label_reading held; /* the reading up to the line a block opens on, which a rewrite leaves as it is */
    int unfenced = 0;
    for (Py_ssize_t mark = first; mark < mark_count; mark++) {
        TH_WORK_STEP();
        Py_ssize_t code = marks[mark].at;
        if (md_origin_text(marks[mark].id)) {
            marks[mark].at += shift;
            continue;
        }
        /* the text ends at the line ending before the writer's closing fence line, and starts past the line ending of
           the opening one and the writer's prefix, which starts each line of the text after its first too; the mark of
           a block with no text but a blank line runs on to the end of the closing fence, which may end the result and
           the marks */
        int empty = marks[mark].id == MD_ORIGIN_FENCE;
        Py_ssize_t fence = empty ? 3 : -marks[mark].id;
        Py_ssize_t past = mark + 1 < mark_count ? marks[mark + 1].at : len;
        Py_ssize_t end = empty ? code : past;
        Py_ssize_t opener = code - 1;
        while (data[opener] != '\n') {
            TH_WORK_STEP();
            opener--;
        }
        Py_ssize_t skip = code - opener - 1;
        Py_ssize_t info = opener;
        while (data[info - 1] != '`') {
            TH_WORK_STEP();
            info--;
        }
        Py_ssize_t line = info;
        while (line > 0 && data[line - 1] != '\n') {
            TH_WORK_STEP();
            line--;
        }
        /* the readings read the result as rewritten so far, which past the first rewrite is a copy, up to the end of
           the closing fence's line, as the result may go on past the fence on it */
        if (unfenced) {
            Py_ssize_t tail = empty ? code : end + 1;
            while (tail < len && data[tail] != '\n') {
                TH_WORK_STEP();
                tail++;
            }
            sbuf_put_run(&text, &data[copied], tail - copied);
            copied = tail;
        }
        const Py_UCS4 *lines = unfenced ? text.data : data;
        Py_ssize_t lines_len = unfenced ? text.len : len;
        if (ctx->scan.at < 0) {
            md_fence_reading_to(ctx, lines, lines_len, line + shift, &reading);
        }
        Py_ssize_t start = info - fence;
        Py_ssize_t close = empty ? past : end + 1 + skip + fence;
        /* a block on lines of its own past lines that leave nothing open it may go in is the writer's as written */
        if (!empty && ctx->scan.at < 0 && skip == 0 && start == line && reading.at == line + shift &&
            (close == len || data[close] == '\n') && md_reading_passes_block(&reading, ctx->result_tag)) {
#ifdef MD_CHECK_PASSES
            md_label_reading check;
            md_reading_copy(&check, &reading);
            md_fence_reading_to(ctx, lines, lines_len, close - fence + 1 + shift, &check);
#endif
            md_reading_past_block(&reading, fence);
            reading.at = close + shift + 1;
#ifdef MD_CHECK_PASSES
            md_reading_check(&check, &reading);
#endif
            marks[mark].at += shift;
            continue;
        }
        md_reading_copy(&held, &reading);
        int fenced;
        int marked = empty; /* the closing line may be read in other containers than the text's lines */
        if (empty) {
            fenced = md_label_fenced(ctx, lines, lines_len, opener + shift, &reading) &&
                     md_reading_holds(&reading, fence, 0);
        } else {
            /* no line of the text holds as long a run of backticks as the fence, so a reading that holds the fence past
               the last line held it on every line from the opening one on, and no line before opened it but the opening
               one, or that one closes it */
            fenced = ctx->scan.at < 0;
            if (fenced) {
                md_fence_reading_to(ctx, lines, lines_len, code + shift, &reading);
                reading.at = md_reading_skips_code(&reading, fence, ctx->result_tag) ? end + shift + 1 : reading.at;
                md_fence_reading_to(ctx, lines, lines_len, end + shift, &reading);
                fenced = md_reading_holds(&reading, fence, 0);
            }
            /* whitespace a line of the text starts with is the text's only where the fence is indented by no columns,
               and whitespace or a `>` it starts with may keep a container the closing line, which lacks it, leaves */
            if (fenced && md_reading_contained(&reading)) {
                int indented = 0;
                for (Py_ssize_t at = code; at < end; at += skip + 1) {
                    TH_WORK_STEP();
                    indented |= data[at] == ' ' || data[at] == '\t';
                    marked |= indented || data[at] == '>';
                    while (at < end && data[at] != '\n') {
                        TH_WORK_STEP();
                        at++;
                    }
                }
                fenced = md_reading_holds(&reading, fence, indented);
            }
        }
        /* the closing line closes the fence rather than opens one: it would not where the result goes on past it on its
           line, or where text on a line of the block put it in a container the opening line opened, as a reader takes
           the whitespace or `>` the text starts with for the container's, which the closing line lacks */
        fenced = fenced && (close == len || data[close] == '\n');
        if (fenced && marked) {
            md_fence_reading_to(ctx, lines, lines_len, close - fence + 1 + shift, &reading);
            fenced = md_reading_holds(&reading, 0, 0);
        }
        if (fenced) {
            marks[mark].at += shift;
            continue;
        }
        /* the readings read the line the block is on again, as rewritten */
        md_reading_copy(&reading, &held);
        if (unfenced) {
            text.len = start + shift;
        } else {
            sbuf_put_run(&text, data, start);
        }
        /* on a line that opens or closes a code fence, the block would go into the fence, so it starts a line of its
           own, under the writer's prefix */
        Py_ssize_t tail = close;
        while (tail < len && data[tail] != '\n') {
            TH_WORK_STEP();
            tail++;
        }
        int run =
            start > line && md_line_opens_fence(&held, lines, line + shift, start + shift, &data[close], tail - close);
        if (run) {
            sbuf_putc(&text, '\n');
            sbuf_put_run(&text, &data[opener + 1], skip);
        }
        md_put_raw_code(&text, &data[code], end - code, skip, &data[info], opener - info, NULL,
                        !run && start > line && !is_space(data[start - 1]));
        shift = text.len - close;
        copied = close;
        unfenced = 1;
        marks[mark].id = MD_ORIGIN_WRITER;
        marks[mark].at = text.len;
        /* the mark after the text, which the next pass moves with the text, goes past the closing fence */
        if (!empty) {
            marks[mark + 1].at = close;
        }
    }
    PyObject *written = NULL;
    if (!unfenced) {
        written = Py_NewRef(result);
    } else {
        sbuf_put_run(&text, &data[copied], len - copied);
        if (!text.failed) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            written = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, text.data, text.len);
        }
    }
    PyMem_Free(text.data);
    if (data != room) {
        PyMem_Free(data);
    }
    return written;
}

/* Where the `:` is of a link reference definition that the line of data from start opens, past the block quote and
   list item markers the line holds, to escape: one, finished or not, whose label a converter call other than own wrote
   and whose destination or title holds the writer's text, which the marks say came from it, or -1. A label in the text
   of a code block the writer fenced is in the fence still (md_unfence_code). The lines are read in order, so *seen,
   the marks before the line's `[`, goes on from where the line before left it. */
static Py_ssize_t md_definition_to_close(const Py_UCS4 *data, Py_ssize_t start, Py_ssize_t len, const md_origin *marks,
                                         Py_ssize_t mark_count, Py_ssize_t own, Py_ssize_t *seen) {
    Py_ssize_t at = start;
    while (at < len && (data[at] == ' ' || data[at] == '\t' || data[at] == '>' || data[at] == '-' || data[at] == '+' ||
                        data[at] == '*' || data[at] == '.' || data[at] == ')' || is_ascii_digit(data[at]))) {
        TH_WORK_STEP();
        at++;
    }
    /* the label is read only when a nested call wrote its `[`, which most lines of most results fail */
    if (at == len || data[at] != '[') {
        return -1;
    }
    Py_ssize_t mark = *seen;
    while (mark < mark_count && marks[mark].at <= at) {
        TH_WORK_STEP();
        mark++;
    }
    *seen = mark;
    Py_ssize_t origin = mark > 0 ? marks[mark - 1].id : own;
    /* a definition the converter writes is its own, around the text it was handed too */
    if (origin == own || origin <= MD_ORIGIN_CODE) {
        return -1;
    }
    Py_ssize_t parsed;
    (void)md_definition_open_at(data, at, len, 0, &parsed);
    if (parsed < 0) {
        return -1;
    }
    /* the destination may start on the next line, past that line's block quote markers */
    int broken = 0;
    for (at = parsed + 1; at < len; at++) {
        TH_WORK_STEP();
        if (data[at] == '\n' && !broken) {
            broken = 1;
        } else if (data[at] != ' ' && data[at] != '\t' && !(broken && data[at] == '>')) {
            break;
        }
    }
    /* a backslash in an angle destination escapes the character after it; one that ends data takes end one past it,
       where the walk below reads only the marks */
    int angle = at < len && data[at] == '<';
    Py_ssize_t end = at + angle;
    for (; end < len && data[end] != '\n' && (angle ? data[end] != '>' : data[end] != ' ' && data[end] != '\t');
         end++) {
        TH_WORK_STEP();
        end += angle && data[end] == '\\';
    }
    /* a title may follow past whitespace and one line ending, to its closer or the end of data */
    Py_ssize_t title = md_definition_gap(data, end + (end < len && data[end] == '>'), len);
    Py_ssize_t title_end = end;
    if (title > end && title < len && (data[title] == '"' || data[title] == '\'' || data[title] == '(')) {
        Py_UCS4 close = data[title] == '(' ? ')' : data[title];
        for (title_end = title + 1; title_end < len && data[title_end] != close;
             title_end += data[title_end] == '\\' ? 2 : 1) {
            TH_WORK_STEP();
        }
        title_end = title_end < len ? title_end + 1 : len;
    } else {
        title = end;
    }
    /* the destination's characters, then the title's */
    for (Py_ssize_t index = at; index < title_end; index++) {
        TH_WORK_STEP();
        index = index == end ? title : index;
        for (; mark < mark_count && marks[mark].at <= index; mark++) {
            origin = marks[mark].id;
        }
        if (origin <= MD_ORIGIN_WRITER) {
            return parsed;
        }
    }
    return -1;
}

/* The result with its `:` escaped where it leaves a link reference definition open at its end, which would take the
   text after it into the definition's destination, and where a definition a converter call nested in it wrote takes
   the writer's text into its destination (md_definition_to_close): as a new reference, or NULL on failure. The marks
   of the result's origins move past each backslash. A definition the result finishes, or one whose destination it
   ends where its block does, stays the converter's. */
static PyObject *md_close_definition(md_ctx *ctx, th_node *node, PyObject *result, md_origin *marks,
                                     Py_ssize_t mark_count, Py_ssize_t own) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_UCS4 room[MD_STACK_TEXT];
    Py_UCS4 *data = md_ucs4(result, room);
    if (data == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* in link text the writer's `](` or `][` follows the result */
    int followed = ctx->link != NULL || md_followed_in_block(node);
    Py_ssize_t colon = md_definition_continued(ctx, data, len, followed);
    /* a definition left unfinished holds no line ending past its `:` but the one right after it, so the `:` is on one
       of the result's last two lines, and its label opens at the nearest unescaped bracket before the `]` */
    Py_ssize_t tail = len;
    for (int ends = 0; colon < 0 && tail > 0 && ends + (data[tail - 1] == '\n') < 2; tail--) {
        TH_WORK_STEP();
        ends += data[tail - 1] == '\n';
    }
    md_label_reading reading[2]; /* their readings are set as the first line after the result's first is read */
    reading[0].count = reading[1].count = 0;
    reading[0].at = reading[1].at = 0;
    Py_ssize_t stop = -1;
    for (Py_ssize_t at = tail > 0 ? tail : 1; colon < 0 && at < len; at++) {
        TH_WORK_STEP();
        if (data[at] != ':' || data[at - 1] != ']' || md_backslashes_before(data, at - 1) % 2 != 0) {
            continue;
        }
        Py_ssize_t open = md_bracket_before(data, at - 1, stop);
        stop = at - 1;
        Py_ssize_t parsed;
        if (open >= 0 && data[open] == '[' && md_definition_open_at(data, open, len, followed, &parsed) == at &&
            md_label_opens(ctx, data, len, open, &reading[0]) && !md_label_fenced(ctx, data, len, open, &reading[1])) {
            colon = at;
        }
    }
    /* a definition whose destination the result ends stays the converter's, and the text after it opens no title */
    if (colon >= 0 && md_definition_unfinished(data, colon, len, followed) == 2) {
        ctx->title_open = 1;
        colon = -1;
    }
    Py_ssize_t colons_start[MD_EDITS_ROOM];
    Py_ssize_t *colons = colons_start;
    Py_ssize_t count = 0;
    Py_ssize_t colon_room = MD_EDITS_ROOM;
    PyObject *closed = NULL;
    /* only a result whose origins were kept holds a nested call's text; its first line opens a definition only where
       the output's line holds no more than whitespace and block quote and list item markers yet */
    int first = mark_count > 0 && md_head_start(ctx->out.data, ctx->out.len) >= 0;
    Py_ssize_t seen = 0;
    for (Py_ssize_t start = 0; mark_count > 0 && start < len;) {
        Py_ssize_t nested =
            start > 0 || first ? md_definition_to_close(data, start, len, marks, mark_count, own, &seen) : -1;
        /* the `:` of the definition left unfinished goes among these in order, and once */
        if (colon >= 0 && colon < nested) {
            /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
            if (md_push_index(&colons, &count, &colon_room, colons_start, colon) < 0) {
                goto done; /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            /* GCOVR_EXCL_BR_STOP */
            colon = -1;
        }
        colon = colon == nested ? -1 : colon;
        /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
        if (nested >= 0 && md_push_index(&colons, &count, &colon_room, colons_start, nested) < 0) {
            goto done; /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        /* GCOVR_EXCL_BR_STOP */
        for (start++; start < len && data[start - 1] != '\n'; start++) {
            TH_WORK_STEP();
        }
    }
    /* GCOVR_EXCL_BR_START: only an unforceable allocation fails */
    if (colon >= 0 && md_push_index(&colons, &count, &colon_room, colons_start, colon) < 0) {
        goto done; /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* GCOVR_EXCL_BR_STOP */
    closed = count == 0 ? Py_NewRef(result) : PyUnicode_New(len + count, PyUnicode_MAX_CHAR_VALUE(result));
    if (closed != NULL && count > 0) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        int kind = PyUnicode_KIND(closed);
        void *target = PyUnicode_DATA(closed);
        Py_ssize_t shift = 0;
        Py_ssize_t mark = 0;
        for (Py_ssize_t index = 0; index < len; index++) {
            for (; mark < mark_count && marks[mark].at <= index; mark++) {
                marks[mark].at += shift;
            }
            if (shift < count && colons[shift] == index) {
                PyUnicode_WRITE(kind, target, index + shift++, '\\');
            }
            PyUnicode_WRITE(kind, target, index + shift, data[index]);
        }
    }
done:
    if (colons != colons_start) {
        PyMem_Free(colons);
    }
    if (data != room) {
        PyMem_Free(data);
    }
    return closed;
}

/* Keep the origin of the text from emitted on, a result converter call own returned that may leave a block open,
   where no origin was kept yet: the parent's result is read for the blocks after it (md_unfence_code). */
static TH_NOINLINE void md_trace_open_result(md_ctx *ctx, Py_ssize_t emitted, Py_ssize_t own) {
    md_add_origin(ctx, emitted, own);
    md_add_origin(ctx, ctx->out.len, MD_ORIGIN_WRITER);
    ctx->tracing = 1;
}

static th_node *md_pre_code(md_ctx *ctx, th_node *node);
static const Py_UCS4 *md_pre_language(md_ctx *ctx, th_node *node, th_node *code, Py_ssize_t *length);

/* The state the HTML tokenizer is in past data from 0 to end, read from its data state. */
static md_tok md_tok_state(const Py_UCS4 *data, Py_ssize_t end) {
    md_tok tok = {.state = MD_TOK_DATA, .text = -1};
    Py_ssize_t start = 0;
    for (Py_ssize_t index = 0; index < end; index++) {
        TH_WORK_STEP();
        if (data[index] == '\n') {
            md_tok_line(&tok, data, start, index);
            start = index + 1;
        }
    }
    /* md_tok_line reads a line ending past end too, which takes no state out of a tag, a comment or an element's text
       but that after a lone `<` right before end, which the `<pre>` written there leaves text all the same */
    md_tok_line(&tok, data, start, end);
    return tok;
}

/* The result a pre's converter returned, with the text it was handed, the pre's code laid out as escaped prose, written
   as md_put_raw_code writes the code wherever the converter's text before it may put that text in raw HTML: a `<` at
   the head of a line may open an HTML block (CommonMark 4.6), and one on the text's first line a tag it sits in, where
   the backslashes that escape the prose do not apply. Elsewhere the text reads as prose, as it does unconverted. Only
   the one place that holds the text is written, and only where a browser reads it as markup: in a comment, a tag or
   the text of a script, style or textarea, the code element would end what holds the text, or its end tag the HTML
   block, where the writer then would not close the element. As a new reference, or NULL on failure. */
static TH_NOINLINE PyObject *md_pre_result(md_ctx *ctx, th_node *node, PyObject *result, PyObject *content) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_ssize_t size = PyUnicode_GET_LENGTH(content);
    Py_ssize_t found = result == content ? 0 : PyUnicode_Find(result, content, 0, len, 1);
    /* a converter's text that holds the pre's text twice leaves which one it was handed unknown */
    Py_ssize_t again = found + 1 + size <= len ? PyUnicode_Find(result, content, found + 1, len, 1) : -1;
    if (found < -1 || again < -1) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return NULL;                /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (again >= 0) {
        return Py_NewRef(result);
    }
    Py_ssize_t line = found;
    while (line > 0 && PyUnicode_READ_CHAR(result, line - 1) != '\n') {
        TH_WORK_STEP();
        line--;
    }
    int raw = 0;
    int lead = 1;
    for (Py_ssize_t index = 0; !raw && index < found; index++) {
        TH_WORK_STEP();
        Py_UCS4 character = PyUnicode_READ_CHAR(result, index);
        raw = character == '<' && (lead || index >= line);
        lead = character == '\n' || (lead && md_line_lead(character));
    }
    Py_UCS4 room[MD_STACK_TEXT];
    Py_UCS4 *data = raw ? md_ucs4(result, room) : NULL;
    if (raw && data == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return NULL;           /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    md_tok read = raw ? md_tok_state(data, found) : (md_tok){.state = MD_TOK_TEXT};
    if (read.state != MD_TOK_DATA) {
        if (data != room) {
            PyMem_Free(data);
        }
        return Py_NewRef(result);
    }
    th_node *code = md_pre_code(ctx, node);
    th_node *source = code != NULL && code == node->first_child && code->next_sibling == NULL ? code : node;
    sbuf text = {0};
    md_collect_code_text(ctx->tree, source, &text, '\n');
    Py_ssize_t end = md_code_newlines(text.data, text.len);
    if (end > 0 && text.data[end - 1] == '\n') {
        end--;
    }
    Py_ssize_t lang_len = 0;
    const Py_UCS4 *lang = md_pre_language(ctx, node, code, &lang_len);
    sbuf written = {0};
    sbuf_put_run(&written, data, found);
    /* a reader that takes an end tag only as `</name>` with spaces before the `>`, as CommonMark's inline HTML does
       (6.6), reads the one that ended the element for text and leaves the element open over the rest of the document */
    for (int index = 0; index < (int)(sizeof(MD_HTML_TEXT_NAMES) / sizeof(char *)); index++) {
        if (read.loose >> index & 1U) {
            sbuf_puts(&written, "</");
            sbuf_puts(&written, MD_HTML_TEXT_NAMES[index]);
            sbuf_putc(&written, '>');
        }
    }
    md_put_raw_code(&written, text.data, end, 0, lang, lang_len, NULL, 0);
    sbuf_put_run(&written, &data[found + size], len - found - size);
    PyObject *replaced = NULL;
    if (!(text.failed || written.failed)) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        replaced = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, written.data, written.len);
    }
#ifdef MD_CHECK_PASSES
    /* the converter's text around the code stays as it wrote it, and leaves no element's text open that it closed */
    Py_ssize_t tail = len - found - size;
    if (memcmp(written.data, data, (size_t)found * sizeof(Py_UCS4)) != 0 ||
        memcmp(&written.data[written.len - tail], &data[found + size], (size_t)tail * sizeof(Py_UCS4)) != 0 ||
        (md_tok_state(written.data, written.len).state == MD_TOK_TEXT &&
         md_tok_state(data, len).state != MD_TOK_TEXT)) {
        abort();
    }
#endif
    PyMem_Free(text.data);
    PyMem_Free(written.data);
    if (data != room) {
        PyMem_Free(data);
    }
    return replaced;
}

/* Whether the text of converter call own in result, which marks tell (md_result_origins), holds a backtick or a
   backslash, which may break a code span the writer wrote in the text it was handed (md_unspan_code). Text that could
   be either its own or the children's counts as its own. */
static TH_NOINLINE int md_result_adds_ticks(PyObject *result, const md_origin *marks, Py_ssize_t mark_count,
                                            Py_ssize_t own) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    int ticks = 0;
    for (Py_ssize_t mark = -1; !ticks && mark < mark_count; mark++) {
        Py_ssize_t id = mark < 0 ? own : marks[mark].id;
        Py_ssize_t past = mark + 1 < mark_count ? marks[mark + 1].at : len;
        for (Py_ssize_t index = mark < 0 ? 0 : marks[mark].at;
             !ticks && (id == own || id == MD_ORIGIN_EITHER) && index < past; index++) {
            TH_WORK_STEP();
            Py_UCS4 character = PyUnicode_READ_CHAR(result, index);
            ticks = character == '`' || character == '\\';
        }
    }
    return ticks;
}

/* Whether a `<` with only spaces or tabs between it and ch, the character before them, may open an HTML block where a
   line starts: after a line ending or a container marker. Some marker characters are prose too; those only cost the
   full reading. */
static int md_html_line_lead(Py_UCS4 ch) {
    return ch == '\n' || ch == '>' || ch == '-' || ch == '+' || ch == '*' || ch == '.' || ch == ')';
}

/* Where the converter's quiet tag at the `<` at index of result ends, past its `>`, or -1 where it is none: a start or
   end tag with a bare name, `<b>` or `</b>`, that ends before past, names no raw text element and starts no line, nor
   follows a container marker, where it could start an HTML block (in a table cell no line opens one). The result's
   first line starts a line where nothing before it on the line was written (md_lead_continues). Such a tag holds none
   of the writer's text after it. */
static Py_ssize_t md_html_quiet_tag(md_ctx *ctx, PyObject *result, Py_ssize_t index, Py_ssize_t past) {
    int kind = PyUnicode_KIND(result);
    const void *text = PyUnicode_DATA(result);
    /* the letters raw text element names start with: iframe, noembed, noframes, noscript, plaintext, script, style,
       textarea, title, xmp */
    const unsigned raw = 1U << ('i' - 'a') | 1U << ('n' - 'a') | 1U << ('p' - 'a') | 1U << ('s' - 'a') |
                         1U << ('t' - 'a') | 1U << ('x' - 'a');
    Py_ssize_t lead = index;
    while (lead > 0 && (PyUnicode_READ(kind, text, lead - 1) == ' ' || PyUnicode_READ(kind, text, lead - 1) == '\t')) {
        TH_WORK_STEP();
        lead--;
    }
    if (!ctx->in_cell && (lead > 0 ? md_html_line_lead(PyUnicode_READ(kind, text, lead - 1))
                                   : !ctx->line_has_content && !md_lead_continues(ctx))) {
        return -1;
    }
    int end = index + 1 < past && PyUnicode_READ(kind, text, index + 1) == '/';
    Py_ssize_t name = index + 1 + end;
    /* a name longer than plaintext, the longest raw text element name, is left to the full reading */
    Py_ssize_t stop = past - name > 10 ? name + 10 : past;
    Py_ssize_t after = name;
    while (after < stop && (PyUnicode_READ(kind, text, after) | 0x20) - 'a' < 26) {
        TH_WORK_STEP();
        after++;
    }
    if (after == name || after == stop || PyUnicode_READ(kind, text, after) != '>') {
        return -1;
    }
    Py_UCS4 first = PyUnicode_READ(kind, text, name) | 0x20;
    for (int entry = 0;
         !end && (raw >> (first - 'a') & 1) && entry < (int)(sizeof(MD_HTML_TEXT_NAMES) / sizeof(char *)); entry++) {
        const char *candidate = MD_HTML_TEXT_NAMES[entry];
        Py_ssize_t at = 0;
        while (at < after - name && candidate[at] == (char)(PyUnicode_READ(kind, text, name + at) | 0x20)) {
            TH_WORK_STEP();
            at++;
        }
        if (at == after - name && candidate[at] == '\0') {
            return -1;
        }
    }
    return after + 1;
}

/* Whether text starts or ends with whitespace, as md_result_origins strips it. */
static int md_edge_whitespace(PyObject *text) {
    int kind = PyUnicode_KIND(text);
    const void *data = PyUnicode_DATA(text);
    return Py_UNICODE_ISSPACE(PyUnicode_READ(kind, data, 0)) ||
           Py_UNICODE_ISSPACE(PyUnicode_READ(kind, data, PyUnicode_GET_LENGTH(text) - 1));
}

/* Whether converter call own wrote a `<` in result, 1 or 0, or -1 on failure: in its own text, which marks tell
   (md_result_origins), or without marks anywhere but the one place that holds the text it was handed, whose `<` the
   writer wrote, escaped or in code. Text that could be either its own or the children's counts as its own. Without
   marks, *place is set to where that one place starts, -1 where the result holds the text nowhere, and -2 where it
   holds it more than once or was not searched; there *quiet says each `<` before that one place is a quiet tag
   (md_html_quiet_tag), which leaves the text out of raw HTML. */
static TH_NOINLINE int md_result_own_lt(md_ctx *ctx, PyObject *result, PyObject *content, const md_origin *marks,
                                        Py_ssize_t mark_count, Py_ssize_t own, Py_ssize_t *place, int *quiet) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_ssize_t size = PyUnicode_GET_LENGTH(content);
    Py_ssize_t from = len;
    Py_ssize_t to = len;
    if (mark_count == 0 && result != content && size > 0) {
        Py_ssize_t found = PyUnicode_Find(result, content, 0, len, 1);
        /* a second place starts past the first with the text's first character, which a short search rules out */
        Py_ssize_t lead =
            found >= 0 && found + 1 + size <= len
                ? PyUnicode_FindChar(result, PyUnicode_READ_CHAR(content, 0), found + 1, len - size + 1, 1)
                : -1;
        Py_ssize_t again = lead >= 0 ? PyUnicode_Find(result, content, lead, len, 1) : -1;
        if (found < -1 || lead < -1 || again < -1) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            return -1;                               /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        from = found >= 0 && again < 0 ? found : len;
        to = found >= 0 && again < 0 ? found + size : len;
        *place = again < 0 ? found : -2;
    }
    Py_ssize_t at = len; /* where its first `<` is */
    for (Py_ssize_t mark = -1; at == len && result != content && mark < mark_count; mark++) {
        Py_ssize_t id = mark < 0 ? own : marks[mark].id;
        Py_ssize_t past = mark + 1 < mark_count ? marks[mark + 1].at : len;
        for (Py_ssize_t index = mark < 0 ? 0 : marks[mark].at;
             at == len && (id == own || id == MD_ORIGIN_EITHER) && index < past; index++) {
            TH_WORK_STEP();
            index = index == from ? to : index;
            at = index < past && PyUnicode_READ_CHAR(result, index) == '<' ? index : len;
        }
    }
    int lt = at < len;
    int kind = PyUnicode_KIND(result);
    const void *text = PyUnicode_DATA(result);
    Py_ssize_t index = !lt || from == len ? -1 : at < from ? md_html_quiet_tag(ctx, result, at, from) : from;
    while (index >= 0 && index < from) {
        TH_WORK_STEP();
        index = PyUnicode_READ(kind, text, index) == '<' ? md_html_quiet_tag(ctx, result, index, from) : index + 1;
    }
    /* a result that holds the text nowhere, even with the whitespace at its ends stripped (md_result_origins), holds
       none of the writer's */
    *quiet = index >= 0 || (*place == -1 && !md_edge_whitespace(content));
    return lt;
}

/* Whether text leaves a backtick run with no closer, as md_lt_open reads it: 1 or 0, or -1 on failure. */
static TH_NOINLINE int md_ticks_left_open(PyObject *text) {
    Py_UCS4 *data = PyUnicode_AsUCS4Copy(text);
    if (data == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t *open = NULL;
    int unmatched = 0;
    Py_ssize_t count = md_lt_open(data, PyUnicode_GET_LENGTH(text), &open, &unmatched);
    PyMem_Free(open);
    PyMem_Free(data);
    return count < 0 ? -1 : unmatched; /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
}

/* Whether text at index of a result came from the writer, by marks (md_result_origins), walked from *mark on in index
   order: the children's text, code and spans the writer wrote as Markdown included, and text that could be either the
   writer's or the converter's, not a converter's own. A span md_unspan_code wrote as HTML, a `<code>` element that
   holds its code as character references, reads as raw HTML would. */
static int md_writer_at(const Py_UCS4 *data, const md_origin *marks, Py_ssize_t mark_count, Py_ssize_t *mark,
                        Py_ssize_t index) {
    while (*mark + 1 < mark_count && marks[*mark + 1].at <= index) {
        TH_WORK_STEP();
        (*mark)++;
    }
    Py_ssize_t id = *mark >= 0 ? marks[*mark].id : MD_ORIGIN_WRITER + 1;
    return id <= MD_ORIGIN_WRITER && !(id <= MD_ORIGIN_SPAN && data[marks[*mark].at] == '<');
}

/* The reference that keeps a character of the writer's from ending a value, adding an attribute or ending the tag it
   stands in, or NULL for one that does none of these. With spaces, outside a quoted value, whitespace becomes a space,
   which a value keeps as text; a line ending stays, as the lines it ends are read for blocks. */
static const char *md_tag_reference(Py_UCS4 ch, int spaces) {
    return ch == '"'                                  ? "&#34;"
           : ch == '\''                               ? "&#39;"
           : ch == '='                                ? "&#61;"
           : spaces && ch != '\n' && md_tok_space(ch) ? "&#32;"
                                                      : NULL;
}

/* Whether a character of the writer's needs no reference and opens no escape inside raw HTML, where md_html_result
   reads it one by one: in a tag, or where whitespace takes one too (spaces), and not a line ending, whose next line is
   read for a block. */
static int md_html_plain(Py_UCS4 ch, int tag, int spaces) {
    return ch != '\\' && ch != '<' && ch != '\n' && ch != '>' && !(tag && (ch == '"' || ch == '\'' || ch == '=')) &&
           !(spaces && md_tok_space(ch));
}

/* The result a converter returned, with the writer's text in it written as character references wherever the
   converter's own text puts it in raw HTML, which a reader passes on as written: there a backslash escape is literal,
   so an escaped `<` would open a tag. It is read once, front to back.

   An HTML block (CommonMark 4.6) opens at a line head, past the indentation and container markers a reader takes
   there (md_line_content), with a start condition 1 to 7 in the converter's text, condition 7 even where it could not
   interrupt a paragraph, and a list item marker even where it could not, as md_html_block_start reads it;
   conditions 1 to 5 end on the line that holds their end marker, read once the writer's text is rewritten, and 6 and 7
   before a blank line. On the lines such a block holds, the writer's `<`, escaped or in code, and its escaped `&` and
   `>` become `&#60;`, `&#38;` and `&#62;`.

   Outside a block, a `<` of the converter's opens what a browser's tokenizer reads from it (md_tok_run): a tag, a
   comment, a processing instruction, a declaration or CDATA section, which both read as a bogus comment, and the
   content of a raw text element such as `<script>`. It stays open until both the tokenizer and a reader
   (md_html_awaits) end it, or until a blank line or a block start ends its paragraph, past which a reader takes its
   `<` for text; the content of a raw text element goes on to its end tag. Inside it the writer's `<` and `>`, escaped
   or not, become references too, and inside a tag, or anything but raw text that a `<` of the converter's opened, so
   do its quotes and `=`, and inside a tag, outside a quoted value, its whitespace: whichever construct a reader takes,
   the writer's text ends no value, adds no attribute and ends it nowhere, and a reader that takes none reads the
   references as the characters they stand for.
   A backslash escape in the converter's text opens nothing.

   marks says where the writer's text lies (md_result_origins), and moves with it; starts says the result's first line
   starts a line, at column column, where the content of the writer's innermost container starts, as each later line
   does at column later; cell says it goes in a table cell, whose lines the writer joins into one, which opens no
   block and holds no blank line. As a new reference, or NULL on failure. */
static TH_NOINLINE PyObject *md_html_result(PyObject *result, md_origin *marks, Py_ssize_t mark_count, int starts,
                                            Py_ssize_t column, Py_ssize_t later, int cell) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_UCS4 room[MD_STACK_TEXT];
    Py_UCS4 *data = md_ucs4(result, room);
    if (data == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* where each mark lands in the text written, set apart while the marks are still read where the result had them */
    Py_ssize_t *landed = NULL;
    /* until the first reference the text written is data up to index, which is copied out only then */
    sbuf written = {0};
    int kind = 0;
    /* the line the open HTML block started on, or -1 where no container markers open it, where its content starts
       there, and the column the line starts at */
    Py_ssize_t block_line = 0;
    Py_ssize_t block_first = 0;
    Py_ssize_t block_column = 0;
    int changed = 0;
    Py_ssize_t mark = -1;
    /* where a line's head and the text the Markdown skip starts at stand among the marks: each reads on from where the
       last one stopped, as both only move forward */
    Py_ssize_t head_mark = -1;
    Py_ssize_t skip_mark = -1;
    Py_ssize_t moved = 0;
    /* the tokenizer reads the converter's text, and the writer's inside a construct, with a `_` where a reference went,
       in data, which it reads ahead in */
    md_tok tok = {.state = MD_TOK_DATA, .text = -1};
    Py_ssize_t fed = 0;
    Py_ssize_t open = -1;      /* where the `<` of the construct open inline went in the text written, or -1 */
    const char *awaits = NULL; /* the end a reader waits for past the browser's in the open construct */
    Py_ssize_t least = 0;      /* the length of the shortest such construct */
    Py_ssize_t end = -1;
    Py_ssize_t head = 0;
    Py_ssize_t check = 0;
    for (Py_ssize_t index = 0; index < len;) {
        TH_WORK_STEP();
        if (index > end) {
            Py_ssize_t line = index;
            end = line;
            while (end < len && data[end] != '\n') {
                TH_WORK_STEP();
                end++;
            }
            /* past the container markers the converter's text opens the line with, or -1 for indented code */
            Py_ssize_t first = line > 0 || starts ? md_line_content(data, line, end, line > 0 ? later : column) : -1;
            int blank = !cell && md_html_skip_space(data, line, end) == end;
            int left = kind != 0 && block_line >= 0 &&
                       !md_html_contained(data, block_line, block_first, block_column, line, end, later);
            kind = (blank && kind >= 6) || left ? 0 : kind;
            int opens =
                !cell && kind == 0 && !blank && first >= 0 && !md_writer_at(data, marks, mark_count, &head_mark, first);
            /* a block's end marker is looked for in the line's content, where a block quote's `>` is not */
            Py_ssize_t after = first >= 0 ? first : md_html_line_head(data, line, end, 1);
            int started = opens ? md_html_block_start(data, first, end, 1, &after) : 0;
            /* the paragraph ends, and what it held open inline with it; raw text goes on to its end tag */
            if ((blank || left || started != 0) && tok.state != MD_TOK_TEXT) {
                tok = (md_tok){.state = MD_TOK_DATA, .text = -1};
                awaits = NULL;
                open = -1;
            }
            if (started != 0) {
                kind = started;
                block_line = md_html_skip_space(data, line, first) < first ? line : -1;
                block_first = first;
                block_column = line > 0 ? later : column;
            }
            check = after - line;
            head = changed ? written.len : line;
        }
        /* outside raw HTML only a `<` or a backslash does anything, and in Markdown only the converter's, so the text
           up to one is copied as it is: the writer's whole, since its lines open no block */
        Py_ssize_t stop = index;
        int markdown = tok.state == MD_TOK_DATA && open < 0;
        int skip = markdown && kind == 0 && md_writer_at(data, marks, mark_count, &skip_mark, index);
        Py_ssize_t limit = !markdown ? index : !skip ? end : skip_mark + 1 < mark_count ? marks[skip_mark + 1].at : len;
        stop = skip ? limit : stop;
        while (stop < limit && data[stop] != '<' && data[stop] != '\\') {
            TH_WORK_STEP();
            stop++;
        }
        for (; moved < mark_count && marks[moved].at <= stop; moved++) {
            if (changed) {
                landed[moved] = written.len + (marks[moved].at > index ? marks[moved].at - index : 0);
            }
        }
        if (stop > index && changed) {
            sbuf_put_run(&written, &data[index], stop - index);
        }
        if (stop > end) {
            /* the line the copy ends on is the line read next where it starts there, else one whose head was read */
            Py_ssize_t last = stop - 1;
            while (data[last] != '\n') {
                TH_WORK_STEP();
                last--;
            }
            for (end = last + 1 < stop ? stop : last; end < len && end > last && data[end] != '\n'; end++) {
                TH_WORK_STEP();
            }
        }
        if (stop > index) {
            fed = fed > stop ? fed : stop;
            index = stop;
            continue;
        }
        Py_UCS4 character = data[index];
        int writer = md_writer_at(data, marks, mark_count, &mark, index);
        int inside = tok.state != MD_TOK_DATA || open >= 0;
        int in_tag = tok.state >= MD_TOK_LT && tok.state <= MD_TOK_SLASH;
        int tag = in_tag || (open >= 0 && tok.state != MD_TOK_TEXT);
        int spaces = in_tag && tok.state != MD_TOK_QUOTED;
        /* the writer's text that takes no reference goes up to one that does, or to its line's end, as one: none of it
           ends what holds it, so what may take a reference stays the same */
        if (writer && md_html_plain(character, tag, spaces)) {
            Py_ssize_t past = mark + 1 < mark_count && marks[mark + 1].at < end ? marks[mark + 1].at : end;
            Py_ssize_t run = index + 1;
            while (run < past && md_html_plain(data[run], tag, spaces)) {
                TH_WORK_STEP();
                run++;
            }
            if (changed) {
                sbuf_put_run(&written, &data[index], run - index);
            }
            if (fed < run) {
                fed = md_tok_run(&tok, data, fed > index ? fed : index, run, len);
            }
            fed = fed > run ? fed : run;
            /* it may end a `<` that opened nothing to a browser, as a non-letter after it does */
            open = awaits == NULL && (tok.state == MD_TOK_DATA || tok.state == MD_TOK_TEXT) ? -1 : open;
            index = run;
            continue;
        }
        /* so does the converter's inside raw HTML up to a `<` or backslash: the tokenizer reads it in one go, and the
           end a reader awaits is looked for at each character of it */
        if (!writer && inside && character != '<' && character != '\\') {
            Py_ssize_t past = mark + 1 < mark_count && marks[mark + 1].at < end ? marks[mark + 1].at : end;
            Py_ssize_t run = index + 1;
            while (run < past && data[run] != '<' && data[run] != '\\') {
                TH_WORK_STEP();
                run++;
            }
            Py_ssize_t out = changed ? written.len : index;
            if (changed) {
                sbuf_put_run(&written, &data[index], run - index);
            }
            /* a `<!--` read whole may have fed it already */
            fed = md_tok_run(&tok, data, fed > index ? fed : index, run, len);
            fed = fed > run ? fed : run;
            const Py_UCS4 *view = changed ? written.data : data;
            Py_ssize_t size = awaits == NULL ? 0 : (Py_ssize_t)strlen(awaits);
            for (Py_ssize_t at = out + 1; awaits != NULL && at <= out + run - index; at++) {
                TH_WORK_STEP();
                awaits = at - open >= least && md_ucs4_ieq(&view[at - size], size, awaits) ? NULL : awaits;
            }
            open = awaits == NULL && (tok.state == MD_TOK_DATA || tok.state == MD_TOK_TEXT) ? -1 : open;
            index = run;
            continue;
        }
        Py_UCS4 escaped = character == '\\' && index + 1 < end ? data[index + 1] : 0;
        /* an escape read as one: the writer's that a reference replaces or that escapes a backslash, and the
           converter's where it is Markdown */
        int pair = writer ? escaped == '\\' || escaped == '<' || escaped == '&' || escaped == '>' ||
                                (tag && (escaped == '"' || escaped == '\'' || escaped == '='))
                          : kind == 0 && markdown && md_is_ascii_punct(escaped);
        /* the writer's backslash before whitespace, which is the writer's too and becomes `&#32;`, would read as
           escaping the `&` to a later pass, the parent's included, so it takes a reference too; raw HTML shows it as
           written */
        int slash = writer && !pair && spaces && md_tok_space(escaped);
        const char *reference = !writer                                          ? NULL
                                : slash                                          ? "&#92;"
                                : escaped == '<' || character == '<'             ? "&#60;"
                                : escaped == '&'                                 ? "&#38;"
                                : escaped == '>' || (inside && character == '>') ? "&#62;"
                                : tag
                                    ? md_tag_reference(pair ? escaped : character, in_tag && tok.state != MD_TOK_QUOTED)
                                    : NULL;
        Py_ssize_t next = index + 1 + pair;
        if (reference != NULL && !changed) {
            landed = PyMem_Malloc(sizeof(Py_ssize_t) * (size_t)mark_count);
            written.failed |= landed == NULL; /* GCOVR_EXCL_BR_LINE: unforceable failure */
            if (written.failed) {             /* GCOVR_EXCL_BR_LINE: unforceable failure */
                break;                        /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            for (Py_ssize_t at = 0; at < moved; at++) {
                landed[at] = marks[at].at;
            }
            written.len = 0;
            sbuf_put_run(&written, data, index);
            changed = 1;
        }
        if (reference != NULL) {
            md_puts8(&written, reference);
            for (Py_ssize_t at = index; at < next; at++) {
                data[at] = '_';
            }
        } else if (changed) {
            sbuf_put_run(&written, &data[index], next - index);
        }
        int lt = kind == 0 && open < 0 && !writer && character == '<' && tok.state == MD_TOK_DATA;
        if (lt && md_html_named(data, index, len)) {
            open = changed ? written.len - 1 : index;
            awaits = md_html_awaits(data, index, len, &least);
        } else if (lt) {
            fed = next; /* a reader reads it as text */
        }
        if (fed < next && (!writer || inside) && !(pair && !writer)) {
            fed = md_tok_run(&tok, data, fed > index ? fed : index, next, len);
        }
        fed = fed > next ? fed : next;
        const Py_UCS4 *view = changed ? written.data : data;
        Py_ssize_t out = changed ? written.len : next;
        /* every end a reader awaits ends in a `>`, which only the converter's text in one go above holds */
        if (awaits == NULL && (tok.state == MD_TOK_DATA || tok.state == MD_TOK_TEXT)) {
            open = -1;
        }
        index = next;
        if (index > end && kind >= 1 && kind <= 5 && md_html_block_ends(view, head + check, out - (end < len), kind)) {
            kind = 0;
        }
    }
    for (Py_ssize_t index = 0; changed && index < mark_count; index++) {
        marks[index].at = landed[index];
    }
    PyMem_Free(landed);
    PyObject *coded = NULL;
    if (written.failed) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    } else if (!changed) {
        coded = Py_NewRef(result);
    } else {
        coded = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, written.data, written.len);
    }
    PyMem_Free(written.data);
    if (data != room) {
        PyMem_Free(data);
    }
    return coded;
}

/* md_result_origins with no children's origins, from the one place md_result_own_lt found the text in, where
   md_result_origins finds it too. */
static TH_NOINLINE Py_ssize_t md_html_origins(PyObject *result, PyObject *content, Py_ssize_t own, Py_ssize_t place,
                                              md_origin **marks, md_origin *room) {
    Py_ssize_t size = PyUnicode_GET_LENGTH(content);
    if (place < 0) {
        return md_result_origins(result, content, NULL, 0, own, marks, room);
    }
    *marks = room;
    room[0] = (md_origin){place, MD_ORIGIN_WRITER};
    room[1] = (md_origin){place + size, own};
    return 1 + (place + size < PyUnicode_GET_LENGTH(result));
}

/* Whether the stretch of result from marks[mark] on is the writer's text, as md_writer_at reads it. */
static int md_writer_char(PyObject *result, const md_origin *marks, Py_ssize_t mark) {
    Py_ssize_t id = marks[mark].id;
    return id <= MD_ORIGIN_WRITER && !(id <= MD_ORIGIN_SPAN && PyUnicode_READ_CHAR(result, marks[mark].at) == '<');
}

/* Whether no raw HTML of the converter's can hold the writer's text in result, by marks, without reading it: every `<`
   of the converter's before the end of that text is a quiet tag (md_html_quiet_tag) in its stretch of text. */
static int md_html_quiet(md_ctx *ctx, PyObject *result, const md_origin *marks, Py_ssize_t mark_count) {
    Py_ssize_t last = mark_count - 1; /* the writer's last stretch */
    while (last >= 0 && !md_writer_char(result, marks, last)) {
        TH_WORK_STEP();
        last--;
    }
    for (Py_ssize_t mark = -1; mark < last; mark++) {
        Py_ssize_t past = marks[mark + 1].at;
        Py_ssize_t index = mark < 0 ? 0 : md_writer_char(result, marks, mark) ? past : marks[mark].at;
        while (index >= 0 && index < past) {
            TH_WORK_STEP();
            index = PyUnicode_READ_CHAR(result, index) == '<' ? md_html_quiet_tag(ctx, result, index, past) : index + 1;
        }
        if (index < 0) {
            return 0;
        }
    }
    return 1;
}

/* *result as md_html_result rewrites it, where it holds text of the writer's, by marks, that md_html_quiet does not
   rule out, with *seen (md_result_chars) and *len following it; widen says an earlier result left whitespace alone
   after a list item's marker (md_widen_item). On failure it sets ctx->failed and leaves *result as it was, which the
   writer then discards with the rest of its output. */
static TH_NOINLINE void md_html_rewrite(md_ctx *ctx, PyObject **result, md_origin *marks, Py_ssize_t mark_count,
                                        int widen, unsigned *seen, Py_ssize_t *len) {
    if (md_html_quiet(ctx, *result, marks, mark_count)) {
        return;
    }
    int starts = !ctx->line_has_content && !md_lead_continues(ctx);
    int cell = ctx->in_cell;
    Py_ssize_t line = ctx->out.len;
    while (line > 0 && ctx->out.data[line - 1] != '\n') {
        TH_WORK_STEP();
        line--;
    }
    Py_ssize_t column = md_columns(ctx->out.data, line, ctx->out.len);
    /* the later lines start where the prefix ends once whitespace the result starts with widens it */
    Py_ssize_t later = ctx->prefix.len;
    Py_UCS4 lead = PyUnicode_READ_CHAR(*result, 0);
    if (later > 0 && (widen || lead == ' ' || lead == '\t')) {
        int alone = 0;
        Py_ssize_t widened = md_item_column(ctx, *result, &alone);
        later = widened >= 0 ? widened : later;
    }
    PyObject *coded = md_html_result(*result, marks, mark_count, starts, column, later, cell);
    if (coded == NULL) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        ctx->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
#ifdef MD_CHECK_PASSES
    /* the writer's text that the first pass rewrote holds nothing a second one would */
    PyObject *again = md_html_result(coded, marks, mark_count, starts, column, later, cell);
    if (again != NULL && again != coded) {
        abort();
    }
    Py_XDECREF(again);
#endif
    if (coded != *result) {
        *seen = md_result_chars(coded);
        *len = PyUnicode_GET_LENGTH(coded);
    }
    Py_SETREF(*result, coded);
}

static int md_list_lingers(md_ctx *ctx);

/* End a list a reader still holds open (md_list_lingers) before result, a converter's text put at the head of a line
   laid out under the prefix the list was, whose first line with text opens with whitespace that reaches past the
   column every item's content starts at or past: there the line would go on in the list's last item, which the
   writer's own lines, never indented, leave. An empty comment on a line of its own ends the list (CommonMark 5.2),
   and the whitespace then means what it does where the result was put. */
static TH_NOINLINE void md_end_lingering_list(md_ctx *ctx, PyObject *result) {
    if (ctx->line_has_content || ctx->in_cell || md_on_line(ctx) || ctx->prefix.len != ctx->list_end_prefix ||
        md_lead_continues(ctx) || !md_list_lingers(ctx)) {
        return;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_ssize_t column = ctx->prefix.len;
    for (Py_ssize_t index = 0; index < len; index++) {
        TH_WORK_STEP();
        Py_UCS4 character = PyUnicode_READ_CHAR(result, index);
        if (character == '\n') {
            column = ctx->prefix.len;
        } else if (character == ' ' || character == '\t') {
            column = character == '\t' ? column + 4 - column % 4 : column + 1;
        } else {
            /* a list marker and the space after it take two columns at least */
            if (column - ctx->prefix.len >= 2) {
                md_puts8(&ctx->out, "<!---->");
                md_newline(ctx);
            }
            return;
        }
    }
}

static TH_NOINLINE void md_leave_converter(md_ctx *ctx, md_frame *frame) {
    md_converting *saved = frame->convert;
    Py_UCS4 *data = ctx->out.data;
    Py_ssize_t end = ctx->out.len == ctx->break_end ? ctx->break_start : ctx->out.len;
    while (end > 0 && is_space(data[end - 1])) {
        end--;
    }
    int table_ended = end == ctx->table_end; /* the converted children end with a pipe table */
    int raw_ended = ctx->interrupt_blank;
    /* where the children's text came from, from the writer or from the results placed in it */
    Py_ssize_t child_origins = ctx->origin_base;
    Py_ssize_t child_origin_count = ctx->origin_count - child_origins;
    /* link text, a heading and a cell hold no block of their own, so a block boundary there would split them */
    int block_context = !saved->inline_only && !ctx->in_heading && !ctx->in_cell;
    int block_start =
        block_context && end > 0 && data[0] != '\n' && md_leads_with_inline(ctx, frame->node, NULL, 0) == MD_LEAD_BLOCK;
    int block_ended = block_context && (ctx->block_ended || (!frame->in_run && end > 0));
    Py_UCS4 list_marker = end > 0 && end == ctx->list_end ? ctx->list_end_marker : 0;
    PyObject *content = NULL;
    if (!(ctx->out.failed | ctx->prefix.failed)) { /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        content = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, data, end);
    }
    PyMem_Free(data);
    PyMem_Free(ctx->prefix.data);
    md_buffer_set(&ctx->out, saved->out);
    md_buffer_set(&ctx->prefix, saved->prefix);
    md_forget_label_walks(ctx);
    /* the output is back as md_out_fence_lead read it, until what settles below changes it */
    ctx->fence_read_to = saved->fence_read_to;
    ctx->fence_read = saved->fence_read;
    ctx->marker_base = saved->marker_base;
    md_settle_pending(ctx);
    ctx->started = saved->started;
    ctx->line_has_content = saved->line_has_content;
    ctx->line_number_start = saved->line_number_start;
    ctx->line_number_checked = saved->line_number_checked;
    ctx->break_start = saved->break_start;
    ctx->break_end = saved->break_end;
    ctx->line_start = saved->line_start;
    ctx->line_checked = saved->line_checked;
    ctx->space_pending = saved->space_pending;
    ctx->drop_space = saved->drop_space;
    ctx->pending_loose = saved->pending_loose;
    ctx->suppress_break = saved->suppress_break;
    ctx->interrupt_blank = saved->interrupt_blank;
    ctx->block_ended = saved->block_ended;
    /* the result goes on the list marker's line, which the children's lines did not */
    ctx->item_marker = saved->item_marker;
    ctx->item_widen = saved->item_widen;
    ctx->item_line = saved->item_line;
    ctx->item_interrupts = saved->item_interrupts;
    ctx->item_after = saved->item_after;
    ctx->tight = saved->tight;
    ctx->list_depth = saved->list_depth;
    ctx->g_bold = saved->g_bold;
    ctx->g_italic = saved->g_italic;
    ctx->inline_only = saved->inline_only;
    ctx->deep_block_span = saved->deep_block_span;
    ctx->list_end_marker = saved->list_end_marker;
    ctx->list_end = saved->list_end;
    ctx->list_end_prefix = saved->list_end_prefix;
    ctx->list_over = saved->list_over;
    ctx->table_end = saved->table_end;
    /* the spans written in here hold offsets into the converter's own output, which it replaces */
    ctx->code_span_base = saved->code_span_base;
    ctx->code_span_count = saved->code_span_count;
    ctx->html_head = saved->html_head;
    ctx->html_mark = saved->html_mark;
    ctx->html_tail = saved->html_tail;
    ctx->lead_scan = saved->lead_scan;
    ctx->lead_in = saved->lead_in;
    ctx->lead_bracket = saved->lead_bracket;
    ctx->result_end = saved->result_end;
    /* a block the children started may have reset these, but the result lands back on the element's line */
    ctx->code_open = saved->code_open;
    ctx->code_raw = saved->code_raw;
    ctx->open_link.end = saved->link_end;
    ctx->origin_count = ctx->origin_base;
    ctx->origin_base = saved->origin_base;
    ctx->escape_mask = (uint8_t)((ctx->escape_mask & ~MD_CH_PAREN) | saved->paren);
    ctx->run_stop = (uint8_t)((ctx->run_stop & ~MD_CH_PAREN) | saved->paren);
    ctx->fence_end = saved->fence_end;
    ctx->code_end = saved->code_end;
    ctx->fence_tail = saved->fence_tail;
    ctx->top_line = saved->top_line;
    ctx->converting = saved->converting;
    if (saved->scan != NULL) {
        ctx->scan = *saved->scan;
        PyMem_Free(saved->scan);
    } else {
        ctx->scan.at = -1;
    }
    PyObject *tag = saved->tag;
    PyObject *converter = saved->converter;
    PyMem_Free(saved);
    th_node *node = frame->node;
    if (content == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(converter); /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_DECREF(tag);       /* GCOVR_EXCL_LINE: allocation-failure path */
        ctx->failed = 1;      /* GCOVR_EXCL_LINE: allocation-failure path */
        return;               /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *element = ctx->opt->wrap_node(ctx->opt->wrap_node_ctx, node);
    if (element == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(converter); /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_DECREF(tag);       /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_DECREF(content);   /* GCOVR_EXCL_LINE: allocation-failure path */
        ctx->failed = 1;      /* GCOVR_EXCL_LINE: allocation-failure path */
        return;               /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int blank = PyUnicode_GET_LENGTH(content) == 0;
    uint64_t version = *ctx->opt->mutation_version;
    PyObject *result = PyObject_CallFunctionObjArgs(converter, element, content, NULL);
    Py_ssize_t own = ++ctx->origin_next;
    Py_DECREF(converter);
    Py_DECREF(element);
    if (result != NULL && version != *ctx->opt->mutation_version) {
        Py_DECREF(result);
        result = NULL;
        PyErr_SetString(PyExc_RuntimeError, "to_markdown converter modified the tree");
    }
    if (result == NULL) {
        Py_DECREF(content);
        Py_DECREF(tag);
        ctx->failed = 1;
        return;
    }
    if (!PyUnicode_Check(result)) {
        PyErr_Format(PyExc_TypeError, "to_markdown converter for <%U> must return a str, not %.200s", tag,
                     Py_TYPE(result)->tp_name);
        Py_DECREF(content);
        Py_DECREF(tag);
        Py_DECREF(result);
        ctx->failed = 1;
        return;
    }
    Py_DECREF(tag);
    unsigned seen = md_result_chars(result);
    /* a reader ends a line at a carriage return, alone or before a newline, as at a newline (CommonMark 2.1), and
       the writer reads the lines it writes at newlines alone, so a result's line endings become newlines */
    if (seen & MD_RESULT_RETURN) {
        PyObject *unified = md_unify_line_endings(result);
        Py_DECREF(result);
        result = unified;
        if (result == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(content); /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;    /* GCOVR_EXCL_LINE: allocation-failure path */
            return;             /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        seen = (seen & ~MD_RESULT_RETURN) | MD_RESULT_NEWLINE;
    }
    /* a line ending would end the line of link text or a heading, and a blank line or block syntax after it would
       leave the rest outside, so it becomes the space a block there turns into (md_render_inline_tag), as in a cell
       (md_flatten_cell); the result's first line is read as one that may open a block where nothing goes before it on
       its line, and for a block element, whose result elsewhere starts a line, even when it holds no line ending */
    int block_tag = node->ns == TH_NS_HTML && is_md_block(node->atom);
    if (md_on_line(ctx) && ((seen & MD_RESULT_NEWLINE) || block_tag)) {
        PyObject *joined = md_join_lines(result, ctx->in_heading ? NULL : content, !ctx->line_has_content || block_tag,
                                         ctx->in_heading == 1);
        Py_DECREF(result);
        result = joined;
        if (result == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(content); /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;    /* GCOVR_EXCL_LINE: allocation-failure path */
            return;             /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        seen = md_result_chars(result);
    }
    if (ctx->escape_prose && (seen & MD_RESULT_LT) && node->ns == TH_NS_HTML && node->atom == TH_TAG_PRE) {
        PyObject *coded = md_pre_result(ctx, node, result, content);
        if (coded == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(result);  /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(content); /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;    /* GCOVR_EXCL_LINE: allocation-failure path */
            return;             /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        seen = coded != result ? md_result_chars(coded) : seen;
        Py_DECREF(result);
        result = coded;
    }
    md_origin room[MD_MARKS_ROOM];
    md_origin *marks = room;
    Py_ssize_t mark_count = 0;
    /* a result that may open a link, or a definition, which needs a `]` and a `:`, has its origins kept for the parent
       results that read it */
    ctx->tracing |= (seen & MD_RESULT_PAREN) || (~seen & (MD_RESULT_BRACKET | MD_RESULT_COLON)) == 0;
    /* a nested converter's `<`, as its own text, is not the writer's text that a parent's HTML block holds */
    ctx->tracing |= ctx->converting && (seen & MD_RESULT_LT);
    /* the origins are places in the result as the writer puts it down, so they are found after its line endings
       change; the children's text holds none to change, since the writer writes a carriage return as a space */
    if (ctx->tracing) {
        /* no origin was recorded yet when the children hold only the writer's text */
        const md_origin *children = child_origin_count > 0 ? &ctx->origins[child_origins] : NULL;
        mark_count = md_result_origins(result, content, children, child_origin_count, own, &marks, room);
    }
    int handed_back = result == content; /* the converter's own text is none */
    if (mark_count < 0) {                /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        Py_DECREF(content);              /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_DECREF(result);               /* GCOVR_EXCL_LINE: allocation-failure path */
        ctx->failed = 1;                 /* GCOVR_EXCL_LINE: allocation-failure path */
        return;                          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* code spans the writer put in the children, which keep the origins traced, are checked against the converters'
       text around them only once the outermost result lands, and only where some of that text holds a backtick or
       backslash */
    ctx->span_doubt |= ctx->span_source_count > 0 && !ctx->span_doubt && !handed_back &&
                       md_result_adds_ticks(result, marks, mark_count, own);
    if (ctx->line_has_content && block_start) {
        ctx->block_ended = 1;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_ssize_t *open = NULL;
    Py_ssize_t open_count = 0;
    int unmatched = 0;
    /* a result that starts with `(` right after a `]` opens a link destination as one holding `](` does */
    int after_bracket = len > 0 && PyUnicode_READ_CHAR(result, 0) == '(' && md_after_bracket(ctx);
    /* the result, not the writer's text after it, goes on where an earlier result left whitespace alone */
    int widen = ctx->item_widen;
    if (len > 0) {
        ctx->item_widen = 0;
        md_place_converted(ctx, node, result);
        Py_UCS4 first = PyUnicode_READ_CHAR(result, 0);
        if (first == ' ' || first == '\t' || first == '\n') {
            md_end_lingering_list(ctx, result);
        }
    }
    /* a tag of the converter's opens an HTML block only at a line head, so the result is read where the writer put it:
       after an earlier block, a block element's result starts a line of its own, while before placement the output
       still ends on that block's last line */
    Py_ssize_t place = -2;
    int quiet = 0;
    int own_lt =
        (seen & MD_RESULT_LT) ? md_result_own_lt(ctx, result, content, marks, mark_count, own, &place, &quiet) : 0;
    /* a converter's `<` may open raw HTML around the writer's text, which needs to know where that text lies: without
       marks of the traced kind, those of the result alone go in their room, which nothing else reads then */
    Py_ssize_t html_count = !ctx->escape_prose || handed_back || own_lt <= 0 || quiet ? 0
                            : mark_count == 0 ? md_html_origins(result, content, own, place, &marks, room)
                                              : mark_count;
    Py_DECREF(content);
    if (own_lt < 0 || html_count < 0) {           /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
        PyMem_Free(marks != room ? marks : NULL); /* GCOVR_EXCL_LINE: allocation-failure path */
        Py_DECREF(result);                        /* GCOVR_EXCL_LINE: allocation-failure path */
        ctx->failed = 1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
        return;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* the `<` a converter at any depth wrote may leave raw HTML open past the outermost result it goes into */
    ctx->lt_written |= own_lt > 0;
    /* only a result that holds the text it was handed holds a code block the writer fenced, which marks tell. The code
       spans go first: writing one as HTML takes its backticks off its line, which may then open a code fence, so the
       fences are read on the result as the spans leave it. Every later rewrite reads the result as these two leave it:
       the definitions and links escape text a fence line holds none of, and an HTML block's end marker goes on a line
       of its own, after the result was read */
    int ticks_open = 0;
    int plained = 0;
    if (!ctx->converting && ctx->escape_prose && mark_count > 0) {
        PyObject *unspanned = md_unspan_code(ctx, result, &marks, &mark_count, room, own, &plained);
        html_count = html_count > 0 ? mark_count : 0;
        if (unspanned == NULL) {                      /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            PyMem_Free(marks != room ? marks : NULL); /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(result);                        /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
            return;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        /* a backtick run the result as the converter wrote it leaves open pairs with a later result's code span as
           main writes it, so the spans after it go raw as on main, though the spans written as HTML here close it */
        ticks_open = unspanned != result ? md_ticks_left_open(result) : 0;
        if (ticks_open < 0) {                         /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            Py_DECREF(unspanned);                     /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(marks != room ? marks : NULL); /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(result);                        /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
            return;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *unfenced = md_unfence_code(ctx, unspanned, marks, mark_count);
        Py_DECREF(unspanned);
        if (unfenced == NULL) {                       /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            PyMem_Free(marks != room ? marks : NULL); /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(result);                        /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
            return;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (unfenced != result) {
            seen = md_result_chars(unfenced);
            len = PyUnicode_GET_LENGTH(unfenced);
        }
        Py_DECREF(result);
        result = unfenced;
#ifdef MD_CHECK_PASSES
        Py_UCS4 check_room[MD_STACK_TEXT];
        Py_UCS4 *check = md_ucs4(result, check_room);
        if (check != NULL && ctx->code_traced) {
            md_unfence_check(ctx, check, len, marks, mark_count);
        }
        if (check != NULL) {
            md_unspan_check(ctx, check, len, marks, mark_count);
        }
        if (check != check_room) {
            PyMem_Free(check);
        }
#endif
    }
    /* the spans and code blocks those rewrites wrote as HTML hold their code as character references already */
    if (html_count > 0) {
        md_html_rewrite(ctx, &result, marks, html_count, widen, &seen, &len);
    }
    if (!ctx->converting) {
        ctx->span_doubt = 0;
        ctx->code_traced = 0;
        ctx->span_source_count = 0;
    }
    int has_tag = (seen & MD_RESULT_LT) != 0;
    int has_run = (seen & MD_RESULT_TICK) != 0;
    /* a definition takes the text after it into its destination wherever the writer puts it, and a definition that a
       nested converter call writes takes the writer's text in the result; before the links are read, the marks still
       index the result as the converter returned it */
    if (!ctx->converting && !ctx->in_cell && ctx->escape_prose && len > 0 && (seen & MD_RESULT_COLON)) {
        PyObject *closed = md_close_definition(ctx, node, result, marks, mark_count, own);
        Py_DECREF(result);
        result = closed;
        if (result == NULL) {                         /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            PyMem_Free(marks != room ? marks : NULL); /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
            return;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        len = PyUnicode_GET_LENGTH(result);
    }
    /* a result lands in the final output outside every converted element, where its links are read: one that holds
       no `(` opens none, so only one that does, or a link held open, needs the reading */
    if (!ctx->converting && ctx->escape_prose && len > 0 && (ctx->open_link.end >= 0 || (seen & MD_RESULT_PAREN))) {
        md_link_cross(&ctx->open_link, &ctx->out, &ctx->prefix, ctx->in_cell);
        PyObject *followed = md_follow_link(ctx, result, after_bracket, marks, mark_count, own);
        Py_DECREF(result);
        result = followed;
        if (result == NULL) {                         /* GCOVR_EXCL_BR_LINE: only an unforceable allocation fails */
            PyMem_Free(marks != room ? marks : NULL); /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
            return;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        len = PyUnicode_GET_LENGTH(result);
    }
    /* inside a converted element, the result's text keeps where it came from for the parent's result */
    int traced = ctx->converting && ctx->tracing && len > 0;
    int starts = !ctx->line_has_content && !md_lead_continues(ctx); /* the result's first line may open a block */
    /* so may one put after markers and whitespace alone, which may leave the line no content to a reader */
    int heads =
        starts || (!ctx->in_cell &&
                   (seen & (MD_RESULT_TICK | MD_RESULT_TILDE) || ctx->opt->code_block_style == TH_MD_CODE_INDENTED) &&
                   md_result_heads(result) && md_head_blank(ctx, ctx->out.len));
    /* or lengthen a backtick or tilde run before it into a fence that neither opens alone */
    int extends = !ctx->in_cell && seen & (MD_RESULT_TICK | MD_RESULT_TILDE) && md_head_run(ctx, result);
    /* or put the `.` or `)` of an ordered list item marker after the digits written before it */
    int numbered = md_head_digits(ctx) >= 0 && md_result_delimits(result);
    /* placing the result may have rewritten the output before it: a pending `**` that turns into `<strong>` */
    Py_ssize_t spliced = ctx->out.len;
    int fence_tail = has_run || !(seen & MD_RESULT_NEWLINE) ? -1 : 0; /* -1 keeps the last one */
    /* a tilde fence the result leaves open holds no `<` or backtick, yet a later result's line may close it */
    int has_tilde = (seen & MD_RESULT_TILDE) != 0;
    /* a line the result neither starts nor ends opens no block, its backtick joins the info string of any fence there,
       and without a `<` it leaves none open, so only a backtick run it leaves unmatched is left to find, which changes
       nothing once code spans went raw */
    int plain = !has_tag && !(seen & MD_RESULT_NEWLINE) && !starts;
    fence_tail = plain && has_run && ctx->escape_prose ? 0 : fence_tail;
    if ((has_tag || has_run || has_tilde) && ctx->escape_prose && !(plain && (ctx->code_raw || !has_run))) {
        Py_UCS4 *text = PyUnicode_AsUCS4Copy(result);
        /* GCOVR_EXCL_BR_START: a copy that fails to allocate cannot be forced from a test */
        if (text != NULL && has_run) {
            fence_tail = md_fence_tail(text, len, starts);
        }
        if (text != NULL) {
            md_lt_mark_lines(ctx, text, len, starts);
        }
        open_count = text == NULL ? -1 : md_lt_open(text, len, &open, &unmatched);
        /* GCOVR_EXCL_BR_STOP */
        PyMem_Free(text);
        if (open_count < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyMem_Free(open); /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(marks != room ? marks : NULL); /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(result);                        /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
            return;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    Py_UCS4 lead = len > 0 ? PyUnicode_READ_CHAR(result, 0) : 0;
    /* a list item's marker line is the only one the writer starts short of its prefix, which a top-level one lacks */
    if (len > 0 && ctx->prefix.len > 0 && (widen || lead == ' ' || lead == '\t')) {
        md_widen_item(ctx, result);
    }
    Py_ssize_t emitted = ctx->out.len;
    md_emit_converted(ctx, node, result, blank, open, open_count, traced ? marks : NULL, traced ? mark_count : 0);
    /* the code a span of the converters holds as written reads as Markdown once a backtick after the result lengthens
       the run closing that span, so the result's run counts as the closing fence of a code span of the writer's */
    if (plained && ctx->out.data[ctx->out.len - 1] == '`') {
        ctx->code_end = ctx->out.len;
    }
    if (traced) {
        md_add_origin(ctx, emitted, own);
        for (Py_ssize_t index = 0; index < mark_count; index++) {
            TH_WORK_STEP();
            md_add_origin(ctx, marks[index].at, marks[index].id);
        }
    }
    PyMem_Free(marks != room ? marks : NULL);
    ctx->fence_tail = fence_tail > 0 ? ctx->out.len : fence_tail == 0 ? -1 : ctx->fence_tail;
    if (len > 0) {
        char close[32];
        Py_ssize_t settled = 0;
        /* the result can finish a tag that an earlier result on its line began, so it is read without a `<` too */
        int block = md_html_block_open(ctx, spliced, !starts, block_context, close, &settled, open, open_count);
        if (block < 0) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            PyMem_Free(open);  /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(result); /* GCOVR_EXCL_LINE: allocation-failure path */
            ctx->failed = 1;   /* GCOVR_EXCL_LINE: allocation-failure path */
            return;            /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int isolated = block || (raw_ended && has_tag);
        /* the text written next joins a closing fence on the last line, which then closes nothing; a block element's
           result is followed by a blank line instead */
        int coded = settled == ctx->out.len;
        Py_ssize_t skipped = 0;
        while (skipped < open_count && open[skipped] < settled) {
            skipped++;
        }
        /* text after an HTML block the result opens starts past a blank line, which ends any construct left open;
           without one, whatever the writer puts next would join a construct the result began and did not finish */
        if (!isolated && open_count > skipped) {
            md_escape_open(ctx, open + skipped, open_count - skipped);
            /* the backslashes shift the line head md_html_block_open recorded; one put at the head itself leaves it
               on the backslash, so a later result cannot finish the escaped `<` into a block opener */
            Py_ssize_t before = skipped;
            while (before < open_count && open[before] < ctx->html_head) {
                before++;
            }
            ctx->html_head += before - skipped;
            ctx->html_mark += open_count - skipped;
            ctx->html_tail = -1;
        }
        /* a backslash that ends the result escapes whatever the writer puts next, the backslash of an escape or a
           hard break included; a second one makes both a literal backslash, which is what the lone one shows */
        Py_ssize_t slashes = 0;
        while (slashes < len && PyUnicode_READ_CHAR(result, len - 1 - slashes) == '\\') {
            slashes++;
        }
        if (slashes % 2 == 1 && !isolated && !coded) {
            sbuf_putc(&ctx->out, '\\');
        }
        /* what the writer added to the result so far reads as part of it, unlike the writer's text after it */
        if (traced) {
            md_add_origin(ctx, ctx->out.len, MD_ORIGIN_WRITER);
        }
        if (!ctx->converting && ctx->open_link.end >= 0) {
            ctx->open_link.end = ctx->out.len;
        }
        /* a converter that hands its content back leaves a table that ended it at the end of the output; text
           after it would run on along the table's last line, as one more row of a pipe table or inside the HTML
           block of a raw one, so it opens a block of its own */
        if (table_ended) {
            ctx->table_end = ctx->out.len;
            ctx->table_prefix = ctx->prefix.len;
        }
        if (isolated) {
            /* a blank line ends no block of start conditions 1 to 5, so one the result leaves open gets the end marker
               it waits for on a line of its own, or the rest of the document would read as raw HTML */
            if (close[0] != '\0') {
                md_newline(ctx);
                /* the marker ends the result's raw HTML, so a parent's result reads it as the converter's markup */
                if (traced) {
                    md_add_origin(ctx, ctx->out.len, own);
                }
                md_puts8(&ctx->out, close);
                if (traced) {
                    md_add_origin(ctx, ctx->out.len, MD_ORIGIN_WRITER);
                }
                ctx->line_has_content = 1;
            }
            ctx->interrupt_blank = 1;
        } else if (ctx->escape_prose) {
            md_note_open_syntax(ctx, result, seen, after_bracket);
            ctx->code_raw |=
                unmatched || ticks_open || ((seen & MD_RESULT_LINK) == MD_RESULT_LINK && md_destination_open(result));
        }
        if (list_marker != 0) {
            ctx->list_end_marker = list_marker;
            ctx->list_end = ctx->list_over = ctx->out.len;
            ctx->list_end_prefix = ctx->prefix.len;
        }
        if (ctx->interrupt_blank || table_ended || block_ended) {
            ctx->block_ended = 1;
        }
        /* digits the result leaves at the head of a line make a `.` or `)` the writer puts next an ordered list item
           marker, so the writer escapes it as it does after digits of its own (md_emit_text) */
        Py_ssize_t digits = ctx->escape_prose && !isolated ? md_head_digits(ctx) : -1;
        if (digits >= 0) {
            ctx->line_number_start = digits + 1;
            ctx->line_number_checked = digits;
        }
        ctx->result_end = ctx->out.len;
    }
    /* a result may leave a code fence open, and where code blocks are indented a list item, from a line it starts
       or one past a line ending in it; a table cell holds one line of a row, written to a buffer of its own */
    if ((seen & MD_RESULT_NEWLINE || heads || extends || numbered) && !ctx->in_cell &&
        (seen & (MD_RESULT_TICK | MD_RESULT_TILDE) || ctx->opt->code_block_style == TH_MD_CODE_INDENTED)) {
        /* markers that may not open a container leave a reader its line either way, so a result after them is read
           both as continuing the line and as starting one */
        int closed = !extends && !numbered &&
                     ((!(seen & MD_RESULT_NEWLINE) && !starts) || md_result_closed(ctx, result, seen, starts));
        closed &= heads == starts || md_result_closed(ctx, result, seen, 1);
        if (!closed) {
            md_scan_start(ctx);
            if (ctx->converting && !traced) {
                md_trace_open_result(ctx, emitted, own);
            }
        }
    }
    ctx->scan.risky |= ctx->scan.at >= 0 && seen & (MD_RESULT_TICK | MD_RESULT_TILDE | MD_RESULT_LT);
    /* a result in a converter's text is read again as part of the result that text goes into */
    ctx->result_tag |= !ctx->converting && (seen & MD_RESULT_LT) && !ctx->result_tag && md_result_tag_head(result);
    if (!ctx->converting && ctx->lt_written && !ctx->result_lt) {
        md_hold_written(ctx, emitted);
    }
    ctx->lt_written &= ctx->converting;
    PyMem_Free(open);
    Py_DECREF(result);
}

/* The largest number an ordered list marker holds: CommonMark 5.2 reads one to nine digits as a marker, and a longer
   number as paragraph text. */
#define MD_LIST_NUMBER_MAX 999999999

static Py_ssize_t md_list_number_attr(md_ctx *ctx, th_node *node, const char *name, Py_ssize_t fallback) {
    Py_ssize_t length;
    const Py_UCS4 *value = md_attr(ctx->tree, node, name, &length);
    if (value == NULL) {
        return fallback;
    }
    Py_ssize_t index = 0;
    while (index < length && is_space(value[index])) {
        index++;
    }
    if (index < length && value[index] == '+') {
        index++;
    }
    if (index == length || value[index] < '0' || value[index] > '9') {
        return fallback;
    }
    Py_ssize_t number = 0;
    for (; index < length && value[index] >= '0' && value[index] <= '9'; index++) {
        Py_ssize_t digit = value[index] - '0';
        if (number > (PY_SSIZE_T_MAX - digit) / 10) {
            return fallback;
        }
        number = number * 10 + digit;
    }
    return number;
}

static int md_list_number_needs_html(md_ctx *ctx, th_node *node, const char *name) {
    Py_ssize_t length;
    const Py_UCS4 *value = md_attr(ctx->tree, node, name, &length);
    if (value == NULL) {
        return 0;
    }
    Py_ssize_t index = 0;
    while (index < length && is_space(value[index])) {
        index++;
    }
    if (index < length && value[index] == '-') {
        return index + 1 < length && value[index + 1] >= '0' && value[index + 1] <= '9';
    }
    return md_list_number_attr(ctx, node, name, 1) > MD_LIST_NUMBER_MAX;
}

/* Whether a list child is a wrapper around list items (`<ul><div><li>`), which the
   list looks through so its items keep their markers and numbering. */
static int md_is_item_wrapper(th_node *node) {
    if (node->type != TH_NODE_ELEMENT || node->ns != TH_NS_HTML) {
        return 0;
    }
    for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
        TH_WORK_STEP();
        if (child->type == TH_NODE_ELEMENT && child->ns == TH_NS_HTML && child->atom == TH_TAG_LI) {
            return 1;
        }
    }
    return 0;
}

static int md_is_list_atom(uint16_t atom) {
    return atom == TH_TAG_UL || atom == TH_TAG_OL || atom == TH_TAG_MENU;
}

/* Both scans stop at the list boundary, even if a wrapper hides the target item. */
static th_node *md_after_item_wrapper(th_node **parent, th_node *list, th_node *stop, Py_ssize_t *nested) {
    while (*parent != list) {
        th_node *wrapper = *parent;
        *parent = wrapper->parent;
        if (nested != NULL) {
            *nested -= md_is_list_atom(wrapper->atom);
        }
        if (wrapper->next_sibling != NULL) {
            return wrapper->next_sibling;
        }
    }
    return stop;
}

/* Scan through item wrappers once for both loose layout and ordinals that GFM
   cannot carry. Subsequent list-marker numbers are ignored by GFM readers. */
static int md_list_layout(md_ctx *ctx, th_node *list, int ordered, int *raw_html) {
    th_node *parent = list;
    th_node *scan = list->first_child;
    int loose = 0;
    int first = 1;
    for (;;) {
        if (scan == NULL) {
            scan = md_after_item_wrapper(&parent, list, NULL, NULL);
            if (scan == NULL) {
                return loose;
            }
        }
        if (scan->type == TH_NODE_ELEMENT && scan->ns == TH_NS_HTML && scan->atom == TH_TAG_LI) {
            if (!loose && md_item_is_loose(ctx, scan)) {
                loose = 1;
            }
            if (ordered && scan->attr_count > 0) {
                Py_ssize_t length;
                if (md_attr(ctx->tree, scan, "value", &length) != NULL) {
                    *raw_html |= !first || md_list_number_needs_html(ctx, scan, "value");
                }
            }
            if (ordered) {
                first = 0;
            }
        } else if (md_is_item_wrapper(scan)) {
            parent = scan;
            scan = scan->first_child;
            continue;
        }
        if (loose && (!ordered || *raw_html)) {
            return loose;
        }
        if (loose && parent == list) {
            scan = scan->next_sibling;
            while (scan != NULL && scan->atom == TH_TAG_LI && scan->attr_count == 0) {
                scan = scan->next_sibling;
            }
            continue;
        }
        scan = scan->next_sibling;
    }
}

static int md_list_raw_safe(th_tree *tree, th_node *list) {
    th_node *scan = list;
    for (;;) {
        if (scan->type == TH_NODE_ELEMENT && scan->ns == TH_NS_HTML) {
            switch (scan->atom) {
            case TH_TAG_OL:
                if (scan->attr_count > 0 &&
                    scan->attr_count > (th_node_attr_find(tree, scan, "start", 5) >= 0) +
                                           (th_node_attr_find(tree, scan, "reversed", 8) >= 0)) {
                    return 0;
                }
                break;
            case TH_TAG_LI:
                if (scan->attr_count > 0 && (scan->attr_count > 1 || th_node_attr_find(tree, scan, "value", 5) < 0)) {
                    return 0;
                }
                break;
            case TH_TAG_UL:
            case TH_TAG_MENU:
            case TH_TAG_P:
            case TH_TAG_DIV:
            case TH_TAG_SPAN:
            case TH_TAG_B:
            case TH_TAG_STRONG:
            case TH_TAG_I:
            case TH_TAG_EM:
            case TH_TAG_S:
            case TH_TAG_DEL:
            case TH_TAG_STRIKE:
            case TH_TAG_CODE:
            case TH_TAG_PRE:
            case TH_TAG_BR:
            case TH_TAG_BLOCKQUOTE:
                if (scan->attr_count > 0) {
                    return 0;
                }
                break;
            default:
                return 0;
            }
        } else if (scan->type != TH_NODE_TEXT) {
            return 0;
        }
        if (scan->first_child != NULL) {
            scan = scan->first_child;
            continue;
        }
        while (scan != list && scan->next_sibling == NULL) {
            scan = scan->parent;
        }
        if (scan == list) {
            return 1;
        }
        scan = scan->next_sibling;
    }
}

/* Whether a list item cannot interrupt the paragraph on the line before it: it starts with a blank marker line, or it
   is numbered other than 1 (CommonMark 5.2). */
static TH_NOINLINE int md_item_cannot_interrupt(md_ctx *ctx, th_node *item, int ordered, Py_ssize_t number) {
    return md_leads_with_inline(ctx, item, NULL, 1) <= 0 ||
           (ordered && md_list_number_attr(ctx, item, "value", number) != 1);
}

/* Open one list item: its marker on a fresh line, then its children laid out as
   blocks indented under the marker. */
static void md_render_item(md_ctx *ctx, th_node *child, md_list_state *state) {
    /* what a list holds before its first item is laid out as a block of its own, which that item then follows the way
       the list follows a paragraph */
    /* md_enter_list already decided this item, and nothing has been written since */
    if (!state->item_seen && ctx->line_has_content &&
        !(child == state->checked_item && ctx->out.len == state->checked_len) &&
        md_item_cannot_interrupt(ctx, child, state->ordered, state->number)) {
        ctx->interrupt_blank = 1;
    }
    int interrupts = !state->item_seen && ctx->line_has_content && !ctx->interrupt_blank;
    md_block_line(ctx, state->loose);
    Py_ssize_t lead = 0;
    if (ctx->opt->google_doc) {
        /* Google Docs flattens nested lists, signaling depth with margin-left
           instead, so each google_list_indent pixels add one indent level */
        Py_ssize_t style_len;
        const Py_UCS4 *style = md_attr(ctx->tree, child, "style", &style_len);
        const Py_UCS4 *value;
        Py_ssize_t value_len;
        if (style != NULL && md_css_prop(style, style_len, "margin-left", &value, &value_len)) {
            int nest = md_css_px(value, value_len) / ctx->opt->google_list_indent;
            /* Four spaces start code. Only an unordered marker can reliably open a nested list
               under the previous item, since an ordered marker above 1 cannot interrupt prose. */
            Py_ssize_t limit = state->item_seen && !state->ordered ? state->sub_indent / 2 : 1;
            limit = Py_MIN(limit, TH_MAX_INDENT_LEVELS / 2);
            if (nest > limit) {
                nest = (int)limit;
            }
            for (int level = 0; level < nest; level++) {
                sbuf_puts(&ctx->out, "  ");
            }
            lead = (Py_ssize_t)nest * 2;
        }
    }
    Py_ssize_t width;
    if (state->ordered) {
        state->number = md_list_number_attr(ctx, child, "value", state->number);
        /* a marker over nine digits reads as paragraph text, and the item's indented blocks would continue it */
        if (state->number > MD_LIST_NUMBER_MAX) {
            state->number = MD_LIST_NUMBER_MAX;
        }
        width = lead + md_put_decimal(&ctx->out, state->number) + 2;
        sbuf_putc(&ctx->out, (Py_UCS4)(unsigned char)state->delimiter);
        sbuf_putc(&ctx->out, ' ');
        state->number++;
    } else {
        sbuf_putc(&ctx->out, state->bullet);
        sbuf_putc(&ctx->out, ' ');
        width = lead + 2;
    }
    /* the item's content starts its own line: `- 1. x` would nest an ordered list */
    ctx->line_has_content = 0;
    ctx->item_marker = 1;
    ctx->list_over = ctx->out.len; /* a marker ends the list that closed before it */
    ctx->item_line = ctx->out.len;
    ctx->item_interrupts = interrupts;
    ctx->item_after = 0;
    state->sub_indent = width;
    state->item_seen = 1;
    state->in_run = 0;
    int saved_levels = ctx->indent_levels;
    Py_ssize_t base = md_indent(ctx, width);
    int saved_tight = ctx->tight;
    ctx->tight = !state->loose;
    th_node *only = child->first_child;
    int task = 0;
    ctx->suppress_break = (only != NULL && only == child->last_child && only->type == TH_NODE_TEXT &&
                           only->text_len > 0 && !is_space(md_text_first(ctx, only, ' '))) ||
                          md_leads_with_inline(ctx, child, &task, 0) > 0;
    if (task > 0) {
        sbuf_puts(&ctx->out, task == 2 ? "[x]" : "[ ]");
        if (ctx->suppress_break) {
            sbuf_putc(&ctx->out, ' ');
        }
        ctx->line_has_content = 1;
    }
    if (!ctx->opt->wrap_list_items) {
        ctx->no_wrap++;
    }
    md_frame *frame = md_push(ctx, child, MD_WALK_BLOCK, MD_LEAVE_ITEM);
    if (frame != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        frame->prefix_base = base;
        frame->saved_tight = saved_tight;
        frame->saved_levels = saved_levels;
    }
}

/* Indent what follows under the last item, restoring the prefix and tightness once
   the frames pushed on top of this one are done. */
static void md_push_indent(md_ctx *ctx, Py_ssize_t width, int tight) {
    int saved_levels = ctx->indent_levels;
    Py_ssize_t base = md_indent(ctx, width);
    int saved_tight = ctx->tight;
    ctx->tight = tight;
    md_frame *frame = md_push(ctx, NULL, MD_WALK_NONE, MD_LEAVE_NONE);
    if (frame != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        frame->prefix_base = base;
        frame->saved_tight = saved_tight;
        frame->saved_levels = saved_levels;
    }
}

/* Lay out one child of a list, whose state the frame at owner holds. Content that is
   neither an item nor a nested list is still rendered, the way a browser shows it:
   before the first item it is a block of its own, and after an item it continues
   that item, indented under its marker so the list stays one list. */
static void md_list_child(md_ctx *ctx, Py_ssize_t owner, th_node *child) {
    md_list_state *state = &ctx->frames[owner].list.state;
    if (child->type == TH_NODE_ELEMENT && child->ns == TH_NS_HTML) {
        if (child->atom == TH_TAG_LI) {
            md_render_item(ctx, child, state);
            return;
        }
        if (child->atom == TH_TAG_UL || child->atom == TH_TAG_OL || child->atom == TH_TAG_MENU) {
            /* a list nested directly in a list (a sibling of the <li>s, not wrapped
               in one) belongs to the preceding item as a sublist; the parser makes
               this shape, and dropping it would lose every nested item. The nested
               list re-applies the wrap guard per item, so none is needed here.
               Before the first item no marker exists to indent under. */
            state->in_run = 0;
            if (state->item_seen) {
                md_push_indent(ctx, state->sub_indent, 1);
            }
            md_render_block(ctx, child);
            return;
        }
        if (md_is_item_wrapper(child)) {
            md_frame *frame = md_push(ctx, child, MD_WALK_WRAPPER, MD_LEAVE_NONE);
            if (frame != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                frame->owner = owner;
            }
            return;
        }
    }
    if (!state->item_seen) {
        md_block_child(ctx, child, &state->in_run);
    } else if (child->type == TH_NODE_TEXT) {
        /* text pushes no frame, so its indent is undone right here */
        int saved_levels = ctx->indent_levels;
        Py_ssize_t base = md_indent(ctx, state->sub_indent);
        int saved_tight = ctx->tight;
        ctx->tight = !state->loose;
        md_block_child(ctx, child, &state->in_run);
        ctx->tight = saved_tight;
        ctx->prefix.len = base;
        ctx->indent_levels = saved_levels;
    } else {
        md_push_indent(ctx, state->sub_indent, !state->loose);
        md_block_child(ctx, child, &ctx->frames[owner].list.state.in_run);
    }
}

/* Whether only line breaks and line prefixes were written since offset, as an empty
   block leaves them, so nothing a reader sees separates what came before from what
   follows. offset sits mid-line, right after the last character written there. */
static int md_blank_since(md_ctx *ctx, Py_ssize_t offset) {
    /* text last on the output answers at once: a line prefix holds only spaces and `>` */
    if (ctx->out.len > offset) {
        Py_UCS4 last = ctx->out.data[ctx->out.len - 1];
        if (last != '\n' && last != ' ' && last != '>') {
            return 0;
        }
    }
    Py_ssize_t column = ctx->prefix.len;
    for (Py_ssize_t index = offset; index < ctx->out.len; index++) {
        if (ctx->out.data[index] == '\n') {
            column = 0;
        } else if (column < ctx->prefix.len) {
            column++; /* every line opens with the prefix, so the first prefix.len characters are it */
        } else {
            return 0;
        }
    }
    return 1;
}

static Py_UCS4 md_previous_list_marker(md_ctx *ctx) {
    if (ctx->list_end_marker != 0 && ctx->list_end_prefix == ctx->prefix.len && md_blank_since(ctx, ctx->list_end)) {
        return ctx->list_end_marker;
    }
    return 0;
}

static int md_list_ordered(md_ctx *ctx, th_node *node) {
    int ordered = node->atom == TH_TAG_OL;
    if (ctx->opt->google_doc) {
        /* a Google Docs export keeps the ol/ul element but states the real marker
           kind in list-style-type, so honor it when present */
        Py_ssize_t style_len;
        const Py_UCS4 *style = md_attr(ctx->tree, node, "style", &style_len);
        const Py_UCS4 *value;
        Py_ssize_t value_len;
        if (style != NULL && md_css_prop(style, style_len, "list-style-type", &value, &value_len)) {
            ordered = !md_css_unordered(value, value_len);
        }
    }
    return ordered;
}

/* The item that decides whether a list can interrupt the paragraph on the line before it: only
   the list's first element child, and only when it is an item. Anything before it renders as a
   block of its own. */
static TH_NOINLINE th_node *md_list_first_item(th_node *list) {
    th_node *item = list->first_child;
    while (item != NULL && item->type != TH_NODE_ELEMENT) {
        item = item->next_sibling;
    }
    return item != NULL && item->ns == TH_NS_HTML && item->atom == TH_TAG_LI ? item : NULL;
}

/* Whether a container under parent needs more indent levels than the prefix can hold, so a block there would sit
   outside its own column. An item adds two levels and a block quote one; a child of a list that is not an item is
   indented by two more (md_list_child). Past TH_MAX_INDENT_LEVELS the prefix stops growing, so the outermost
   container that does not fit is written as one raw HTML block instead. */
static int md_nesting_exceeds(md_ctx *ctx, th_node *parent, int in_list, int room) {
    typedef struct {
        int in_list;
        int room;
    } md_indent;
    md_indent local[MD_INLINE_FRAMES];
    md_indent *stack = local;
    Py_ssize_t capacity = MD_INLINE_FRAMES;
    Py_ssize_t depth = 0;
    th_node *child = parent->first_child;
    int exceeds = 0;
    for (;;) {
        while (child == NULL) {
            if (depth == 0) {
                goto done;
            }
            md_indent saved = stack[--depth];
            in_list = saved.in_list;
            room = saved.room;
            child = parent->next_sibling;
            parent = parent->parent;
        }
        TH_WORK_STEP();
        int step = in_list ? 2 : 0;
        int child_in_list = 0;
        if (child->type == TH_NODE_ELEMENT && child->ns == TH_NS_HTML) {
            if (child->atom == TH_TAG_LI) {
                step = 2;
            } else if (child->atom == TH_TAG_BLOCKQUOTE) {
                step += 1;
            } else if (child->atom == TH_TAG_UL || child->atom == TH_TAG_OL || child->atom == TH_TAG_MENU) {
                child_in_list = 1;
            } else if (in_list && md_is_item_wrapper(child)) {
                step = 0;
                child_in_list = in_list;
            }
        }
        if (step > room) {
            exceeds = 1;
            break;
        }
        if (child->first_child == NULL) {
            child = child->next_sibling;
            continue;
        }
        if (depth == capacity) {
            int grown = md_grow_stack(ctx, (void **)&stack, &capacity, local, sizeof(md_indent));
            if (grown < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                break;       /* GCOVR_EXCL_LINE: allocation failure */
            }
        }
        stack[depth++] = (md_indent){in_list, room};
        in_list = child_in_list;
        room -= step;
        parent = child;
        child = child->first_child;
    }
done:
    if (stack != local) {
        PyMem_Free(stack);
    }
    return exceeds;
}

static void md_enter_list(md_ctx *ctx, th_node *node) {
    /* a top container that fits holds every container under it within the cap, so only the outermost one walks */
    if (ctx->indent_levels == 0 && md_nesting_exceeds(ctx, node, 1, TH_MAX_INDENT_LEVELS)) {
        md_block_line(ctx, 0);
        md_emit_raw_html(ctx, node);
        return;
    }
    int ordered = md_list_ordered(ctx, node);
    Py_ssize_t number = ordered ? md_list_number_attr(ctx, node, "start", 1) : 1;
    int preserve_ordinals = node->atom == TH_TAG_OL && ctx->opt->raw_list_html;
    int raw_html = preserve_ordinals && (th_node_attr_find(ctx->tree, node, "reversed", 8) >= 0 ||
                                         md_list_number_needs_html(ctx, node, "start"));
    int loose = raw_html ? 0 : md_list_layout(ctx, node, preserve_ordinals, &raw_html);
    if (raw_html && !md_list_raw_safe(ctx->tree, node)) {
        raw_html = 0;
        loose = md_list_layout(ctx, node, 0, &raw_html);
    }
    if (raw_html) {
        md_block_line(ctx, 1);
        md_emit_raw_html(ctx, node);
        return;
    }
    th_node *checked_item = ctx->line_has_content ? md_list_first_item(node) : NULL;
    if (checked_item != NULL && md_item_cannot_interrupt(ctx, checked_item, ordered, number)) {
        ctx->interrupt_blank = 1;
    }
    md_list_state state = {
        .number = number,
        .bullet = md_bullet_at(ctx->opt->bullets, ctx->list_depth),
        .delimiter = '.',
        .ordered = ordered,
        .loose = loose,
        .checked_item = checked_item,
        .checked_len = ctx->out.len,
    };
    /* CommonMark keeps items with the same bullet or ordered delimiter in one list,
       blank line or not, so a list that follows one of its own kind with nothing in
       between switches its marker to stay a separate list */
    Py_UCS4 previous = md_previous_list_marker(ctx);
    if (ordered && previous == '.') {
        state.delimiter = ')';
    } else if (!ordered && previous == state.bullet) {
        state.bullet = state.bullet == '-' ? '*' : '-';
    }
    md_frame *frame = md_push(ctx, node, MD_WALK_LIST, MD_LEAVE_LIST);
    if (frame == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    frame->list.state = state;
    frame->list.start = ctx->out.len;
    ctx->list_depth++;
}

static void md_leave_list(md_ctx *ctx, md_frame *frame) {
    ctx->list_depth--;
    if (ctx->out.len > frame->list.start) {
        /* a list with no items writes nothing, so the one before it stays the neighbor */
        ctx->list_end = ctx->out.len;
        ctx->list_end_prefix = ctx->prefix.len;
        ctx->list_end_marker =
            frame->list.state.ordered ? (Py_UCS4)frame->list.state.delimiter : frame->list.state.bullet;
    }
}

/* Kept on the handle between to_markdown() calls, so converting a list item by item does not recount the list for each
   item. An item maps to the complement of its number, which is never zero and so marks an absent node. The numbers read
   the start and value attributes, so an attribute write drops the cache; a structural change drops it through
   handle_drop_index. */
typedef struct {
    th_node_map map;
    th_node_map wrappers; /* 1 where md_is_item_wrapper holds, 2 where it does not */
    uint64_t attr_version;
} md_ordinal_cache;

void th_markdown_ordinals_free(void *ordinals) {
    md_ordinal_cache *const cache = ordinals;
    if (cache != NULL) {
        PyMem_Free(cache->map.entries);
        PyMem_Free(cache->wrappers.entries);
        PyMem_Free(cache);
    }
}

static md_ordinal_cache *md_ordinal_cache_get(md_ctx *ctx) {
    md_ordinal_cache *cache = *ctx->ordinals;
    if (cache != NULL && cache->attr_version != ctx->tree->attr_version) {
        th_markdown_ordinals_free(cache);
        *ctx->ordinals = cache = NULL;
    }
    if (cache == NULL) {
        *ctx->ordinals = cache = PyMem_Calloc(1, sizeof(*cache));
        if (cache == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        cache->attr_version = ctx->tree->attr_version;
    }
    return cache;
}

static int md_is_item(const th_node *node) {
    return node->type == TH_NODE_ELEMENT && node->ns == TH_NS_HTML && node->atom == TH_TAG_LI;
}

/* Walk back from target over the items md_list_number_before counts for container, in the reverse of its order, to
   the nearest one whose number map holds; NULL when no item before target has one. An item inside a list that scan
   enters as a wrapper does not qualify: the scan counts it, but what map holds for it is its number in that list. */
static th_node *md_numbered_item_before(const th_node_map *map, const th_node *container, th_node *target) {
    th_node *node = target;
    Py_ssize_t nested = 0; /* the lists among the wrappers the walk is inside */
    for (;;) {
        while (node->prev_sibling == NULL) {
            node = node->parent;
            if (node == container) {
                return NULL;
            }
            nested -= md_is_list_atom(node->atom);
        }
        node = node->prev_sibling;
        TH_WORK_STEP();
        while (!md_is_item(node) && md_is_item_wrapper(node)) {
            nested += md_is_list_atom(node->atom);
            node = node->last_child;
        }
        if (nested == 0 && md_is_item(node) && th_node_map_find(map, node) != 0) {
            return node;
        }
    }
}

/* Count the ordinals of the items before target, looking through item wrappers. The
   scan starts at from, an item before target whose number *number holds, or at the top
   of container when from is NULL. The caller found container by climbing from target
   through those wrappers, so the scan reaches target before it runs out of container.
   With a map, each item passed after from enters it with the number before that item,
   unless the scan is inside a list it entered as a wrapper: it counts those items, but
   they number from their own list. Returns 0, or -1 when map cannot grow. */
static int md_list_number_before(md_ctx *ctx, th_node *container, th_node *from, th_node *target, Py_ssize_t *number,
                                 th_node_map *map) {
    th_node *parent = from != NULL ? from->parent : container;
    th_node *child = from != NULL ? from : container->first_child;
    Py_ssize_t nested = 0; /* the lists among the wrappers the scan is inside */
    for (;;) {
        if (child == NULL) {
            child = md_after_item_wrapper(&parent, container, target, &nested);
        }
        if (child == target) {
            return 0;
        }
        TH_WORK_STEP();
        if (md_is_item(child)) {
            if (map != NULL && nested == 0 && child != from) {
                if (th_node_map_insert(map, child, ~*number) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                    return -1;                                      /* GCOVR_EXCL_LINE: allocation failure */
                }
            }
            *number = md_list_number_attr(ctx, child, "value", *number);
            if (*number < PY_SSIZE_T_MAX) {
                (*number)++;
            }
        } else if (md_is_item_wrapper(child)) {
            nested += md_is_list_atom(child->atom);
            parent = child;
            child = child->first_child;
            continue;
        }
        child = child->next_sibling;
    }
}

/* A number not yet known counts on from the nearest earlier item that has one, and the items passed on the way keep
   theirs. The first item counted after a change keeps only its own, so one conversion does not pay for numbers nobody
   asks for. */
static Py_ssize_t md_root_item_number(md_ctx *ctx, md_ordinal_cache *cache, th_node *list, th_node *node) {
    Py_ssize_t known = th_node_map_find(&cache->map, node);
    if (known != 0) {
        return ~known;
    }
    th_node_map *passed = cache->map.count > 0 ? &cache->map : NULL; /* where the items passed go, if anywhere */
    th_node *from = passed != NULL ? md_numbered_item_before(passed, list, node) : NULL;
    Py_ssize_t number = from != NULL ? ~th_node_map_find(passed, from) : md_list_number_attr(ctx, list, "start", 1);
    int failed = md_list_number_before(ctx, list, from, node, &number, passed) < 0;
    failed |= th_node_map_insert(&cache->map, node, ~number) < 0;
    if (failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        /* GCOVR_EXCL_START: allocation-failure path */
        th_markdown_ordinals_free(cache); /* GCOVR_EXCL_LINE: allocation-failure path */
        *ctx->ordinals = NULL;            /* GCOVR_EXCL_LINE: allocation-failure path */
        ctx->out.failed = 1;              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* GCOVR_EXCL_STOP */
    return number;
}

/* md_is_item_wrapper, remembered on the handle: the climb from an item asks each wrapper it passes, and a wrapper with
   many children that are not items would otherwise be scanned once for every item behind it. */
static int md_is_item_wrapper_cached(md_ctx *ctx, th_node *node) {
    md_ordinal_cache *cache = md_ordinal_cache_get(ctx);
    if (cache == NULL) {                 /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return md_is_item_wrapper(node); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t known = th_node_map_find(&cache->wrappers, node);
    if (known != 0) {
        return known == 1;
    }
    int wrapper = md_is_item_wrapper(node);
    if (th_node_map_insert(&cache->wrappers, node, wrapper ? 1 : 2) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        /* GCOVR_EXCL_START: allocation-failure path */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* GCOVR_EXCL_STOP */
    return wrapper;
}

static void md_render_root_item(md_ctx *ctx, th_node *node) {
    th_node *list = node->parent;
    /* an item is never a wrapper, even around an item the parser foster-parented into it: the list renders and counts
       that item and looks for none inside, so climbing through it would name a list whose scan cannot reach node.
       An HTML parent element holds node, so it is a wrapper without a scan. */
    while (list != NULL && list->atom != TH_TAG_UL && list->atom != TH_TAG_OL && list->atom != TH_TAG_MENU &&
           list->atom != TH_TAG_LI &&
           (list == node->parent ? list->type == TH_NODE_ELEMENT && list->ns == TH_NS_HTML
                                 : md_is_item_wrapper_cached(ctx, list))) {
        list = list->parent;
    }
    int in_list = list != NULL && list->ns == TH_NS_HTML &&
                  (list->atom == TH_TAG_UL || list->atom == TH_TAG_OL || list->atom == TH_TAG_MENU);
    int ordered = in_list && md_list_ordered(ctx, list);
    md_ordinal_cache *cache = ordered ? md_ordinal_cache_get(ctx) : NULL;
    Py_ssize_t number = 1;
    if (cache != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        number = md_root_item_number(ctx, cache, list, node);
    }
    Py_ssize_t depth = 0;
    for (th_node *ancestor = node->parent; ancestor != NULL; ancestor = ancestor->parent) {
        if (ancestor->ns == TH_NS_HTML &&
            (ancestor->atom == TH_TAG_UL || ancestor->atom == TH_TAG_OL || ancestor->atom == TH_TAG_MENU)) {
            depth++;
        }
    }
    md_list_state state = {
        .number = number,
        .bullet = md_bullet_at(ctx->opt->bullets, depth > 0 ? depth - 1 : 0),
        .delimiter = '.',
        .ordered = ordered,
        .loose = md_item_is_loose(ctx, node),
    };
    ctx->list_depth = (int)depth;
    md_render_item(ctx, node, &state);
}

/* Start rendering a cell's content on its own, collapsing whitespace outside code spans to
   single spaces so the cell stays on one row once md_leave_cell copies it out. in_cell steers
   the writers themselves: a pipe is escaped where it is written, a block that a cell cannot
   hold becomes HTML and a code span records where it lies, so nothing here has to
   reinterpret finished markdown. */
static void md_enter_cell(md_ctx *ctx, md_table *table) {
    table->saved_out = ctx->out;
    table->saved_prefix = ctx->prefix;
    table->saved_marker_base = ctx->marker_base;
    table->saved_started = ctx->started;
    table->saved_line = ctx->line_has_content;
    table->saved_line_number_start = ctx->line_number_start;
    table->saved_line_number_checked = ctx->line_number_checked;
    table->saved_break_start = ctx->break_start;
    table->saved_break_end = ctx->break_end;
    table->saved_space = ctx->space_pending;
    table->saved_drop = ctx->drop_space;
    table->saved_table_end = ctx->table_end;
    table->saved_lead_in = ctx->lead_in;
    table->saved_lead_scan = ctx->lead_scan;
    table->saved_result_end = ctx->result_end;
    ctx->result_end = -1;
    ctx->open_link.end = -1; /* a cell's text is its own, which no link outside it reaches into */
    /* the cell renders into a buffer of its own, which goes into the table reflowed: what of it came from results is
       lost there, and the table reads as the writer's text */
    table->saved_origin_base = ctx->origin_base;
    ctx->origin_base = ctx->origin_count;
    ctx->lead_in = 0; /* the cell's buffer is its own line, which line_has_content already marks as continued */
    table->saved_fence_end = ctx->fence_end;
    ctx->table_end = -1;
    ctx->fence_end = -1;
    ctx->out = (sbuf){0};
    ctx->prefix = (sbuf){0};
    md_forget_label_walks(ctx);
    ctx->html_head = -1; /* the table breaks the line, and the cell writes to an output of its own */
    ctx->tag_line = -1;
    ctx->code_end = -1;
    ctx->fence_tail = -1;
    Py_ssize_t outer = ctx->marker_count;
    ctx->marker_base = outer;
    ctx->pending = NULL;
    /* a cell's text renders on its own, but emphasis around the table styles it too, and
       a pipe cell holds inline content (GFM 4.10), so every enclosing run reopens in it */
    for (Py_ssize_t index = table->saved_marker_base; index < outer; index++) {
        md_marker copy = ctx->markers[index];
        Py_ssize_t pushed = md_push_marker(ctx, copy.open);
        if (pushed >= 0) { /* GCOVR_EXCL_BR_LINE: -1 only on an allocation failure */
            copy.emitted = 0;
            copy.flags &= MD_MARK_STRIKE; /* the flanking the element saw outside does not hold in the cell */
            ctx->markers[pushed] = copy;
        }
    }
    ctx->line_has_content = 1;
    ctx->line_number_start = 0;
    ctx->break_end = -1;
    ctx->space_pending = 0;
    ctx->drop_space = 1;
    ctx->in_cell = 1;
}

static void md_flatten_cell(sbuf *dst, const sbuf *rendered, const md_code_span *spans, Py_ssize_t span_count);

static void md_leave_cell(md_ctx *ctx, md_table *table) {
    if (ctx->marker_count > ctx->marker_base) {
        md_suspend_markers(ctx, ctx->marker_base); /* the runs reopened in the cell close inside it */
        ctx->marker_count = ctx->marker_base;
    }
    sbuf rendered = ctx->out;
    /* the cell's buffers and its padded grid slot fail apart from the output, so their flags join it here */
    int failed = rendered.failed | ctx->prefix.failed;
    PyMem_Free(ctx->prefix.data);
    ctx->out = table->saved_out;
    ctx->prefix = table->saved_prefix;
    md_forget_label_walks(ctx);
    ctx->marker_base = table->saved_marker_base;
    md_settle_pending(ctx);
    ctx->started = table->saved_started;
    ctx->line_has_content = table->saved_line;
    ctx->line_number_start = table->saved_line_number_start;
    ctx->line_number_checked = table->saved_line_number_checked;
    ctx->break_start = table->saved_break_start;
    ctx->break_end = table->saved_break_end;
    ctx->space_pending = table->saved_space;
    ctx->drop_space = table->saved_drop;
    ctx->table_end = table->saved_table_end;
    ctx->lead_in = table->saved_lead_in;
    ctx->lead_scan = table->saved_lead_scan;
    ctx->result_end = table->saved_result_end;
    ctx->fence_end = table->saved_fence_end;
    ctx->origin_count = ctx->origin_base;
    ctx->origin_base = table->saved_origin_base;
    ctx->open_link.end = -1; /* a table row's line ends no link the cell leaves open */
    ctx->html_head = -1;
    ctx->tag_line = -1;
    ctx->code_end = -1;
    ctx->fence_tail = -1;
    ctx->in_cell = 0;
    if (table->column >= table->columns) { /* GCOVR_EXCL_START: converter edits stop the walk before the next cell */
        PyMem_Free(rendered.data);
        PyErr_SetString(PyExc_RuntimeError, "to_markdown table changed during rendering");
        ctx->failed = 1;
        return;
    } /* GCOVR_EXCL_STOP */
    sbuf *dst = table->grid != NULL ? &table->grid[table->row * table->columns + table->column] : &ctx->out;
    md_flatten_cell(dst, &rendered, ctx->code_spans, ctx->code_span_count);
    ctx->code_span_count = 0; /* a cell holds no table of its own (it becomes HTML), so the next cell starts empty */
    PyMem_Free(rendered.data);
    ctx->out.failed |= failed | dst->failed;
    if (table->grid != NULL) {
        if (dst->len > table->widths[table->column]) {
            table->widths[table->column] = dst->len;
        }
    } else {
        sbuf_puts(&ctx->out, " |");
    }
    table->column++;
}

/* Copy a rendered cell onto one line. A block in the cell opens on a fresh line, so the
   rendering can start with a whitespace run; only a run between two characters becomes a
   space. A code span's spaces are its content (CommonMark 6.1), so each span the writer
   recorded is copied as written; it holds no line ending, which the writer turned into a
   space. */
static void md_flatten_cell(sbuf *dst, const sbuf *rendered, const md_code_span *spans, Py_ssize_t span_count) {
    int space_run = 0;
    int wrote = 0;
    Py_ssize_t span = 0;
    for (Py_ssize_t index = 0; index < rendered->len; index++) {
        Py_UCS4 ch = rendered->data[index];
        if (ch == '\n' || ch == ' ') {
            space_run = wrote;
            continue;
        }
        if (space_run) {
            sbuf_putc(dst, ' ');
            space_run = 0;
        }
        wrote = 1;
        if (span < span_count && spans[span].start == index) {
            sbuf_put_run(dst, &rendered->data[index], spans[span].end - index);
            index = spans[span++].end - 1;
            continue;
        }
        sbuf_putc(dst, ch);
    }
}

/* A row's element children come only from HTML table parsing (foreign content is
   foster-parented out of the table), so the td/th atoms already imply the HTML
   namespace and no separate ns test is needed in these loops. */
/* A row reads as a header when it sits in a <thead> or holds a <th> cell. A
   collected row always has an element parent (the table or a section), so its
   namespace and type need no guard. */
static int md_row_is_header(th_node *row) {
    if (row->parent->atom == TH_TAG_THEAD) {
        return 1;
    }
    for (th_node *cell = row->first_child; cell != NULL; cell = cell->next_sibling) {
        if (cell->type == TH_NODE_ELEMENT && cell->atom == TH_TAG_TH) {
            return 1;
        }
    }
    return 0;
}

static TH_NOINLINE int md_cell_has_span(th_node *cell) {
    for (Py_ssize_t index = 0; index < cell->attr_count; index++) {
        uint32_t atom = cell->attrs[index].name_atom;
        if (atom == TH_ATTR_COLSPAN || atom == TH_ATTR_ROWSPAN) {
            return 1;
        }
    }
    return 0;
}

/* Collect the table's rows in document order across nested thead/tbody/tfoot wrappers
   and return the widest row's column count. With rows NULL it only counts, so the
   array is sized by the same walk that fills it. A row with no cell draws nothing,
   while every pipe row holds at least one cell (GFM 4.10), so it is left out. */
static Py_ssize_t md_collect_rows(th_node *table, th_node **rows, Py_ssize_t *count, int *has_spans) {
    Py_ssize_t columns = 0;
    Py_ssize_t fewest = PY_SSIZE_T_MAX;
    th_node *node = table->first_child;
    while (node != NULL) {
        if (node->type == TH_NODE_ELEMENT) {
            if (node->atom == TH_TAG_TR) {
                if (rows == NULL) {
                    (*count)++;
                } else {
                    Py_ssize_t cells = 0;
                    for (th_node *cell = node->first_child; cell != NULL; cell = cell->next_sibling) {
                        if (cell->type == TH_NODE_ELEMENT && (cell->atom == TH_TAG_TD || cell->atom == TH_TAG_TH)) {
                            cells++;
                            if (cell->attr_count != 0 && md_cell_has_span(cell)) {
                                *has_spans = 1;
                            }
                        }
                    }
                    if (cells > 0) {
                        rows[(*count)++] = node;
                        if (cells < fewest) {
                            fewest = cells;
                        }
                    }
                    if (cells > columns) {
                        columns = cells;
                    }
                }
            } else if ((node->atom == TH_TAG_THEAD || node->atom == TH_TAG_TBODY || node->atom == TH_TAG_TFOOT) &&
                       node->first_child != NULL) {
                node = node->first_child;
                continue;
            }
        }
        while (node->next_sibling == NULL && node->parent != table) {
            node = node->parent;
        }
        node = node->next_sibling;
    }
    if (rows != NULL && fewest < columns) {
        *has_spans = 1;
    }
    return columns;
}

/* Emit one padded grid row: each cell's text then spaces out to the column
   width, wrapped in pipes. A NULL grid emits an all-spaces (empty header) row, and
   NULL widths a row without padding. */
static void md_emit_padded_row(md_ctx *ctx, sbuf *grid, Py_ssize_t row, Py_ssize_t columns, const Py_ssize_t *widths) {
    sbuf_putc(&ctx->out, '|');
    for (Py_ssize_t column = 0; column < columns; column++) {
        sbuf_putc(&ctx->out, ' ');
        Py_ssize_t len = 0;
        if (grid != NULL) {
            sbuf *cell = &grid[row * columns + column];
            sbuf_put_run(&ctx->out, cell->data, cell->len);
            len = cell->len;
        }
        for (Py_ssize_t pad = len; widths != NULL && pad < widths[column]; pad++) {
            TH_WORK_STEP();
            sbuf_putc(&ctx->out, ' ');
        }
        sbuf_puts(&ctx->out, " |");
    }
    ctx->line_has_content = 1;
}

/* Whether the cells fund aligning the table, spending the budget when they do. Every row is padded out to its
   column's widest cell, so one wide cell over many short rows would multiply the output by the row count. Each
   cell funds three spaces per character it holds and twelve for itself; the count stops once it passes the budget. */
static int md_padding_funded(md_ctx *ctx, const md_table *table) {
    Py_ssize_t columns = table->columns;
    for (Py_ssize_t index = 0; index < table->count * columns; index++) {
        TH_WORK_STEP();
        ctx->padding_left += 3 * table->grid[index].len + 12;
    }
    Py_ssize_t padding = 0;
    for (Py_ssize_t column = 0; !table->has_header && column < columns; column++) {
        padding += table->widths[column]; /* the empty header row is all padding */
    }
    for (Py_ssize_t index = 0; index < table->count * columns && padding <= ctx->padding_left; index++) {
        padding += table->widths[index % columns] - table->grid[index].len;
    }
    if (padding > ctx->padding_left) {
        return 0;
    }
    ctx->padding_left -= padding;
    return 1;
}

/* Lay out the rendered cells as an aligned pipe grid: each column as wide as its
   widest cell (html2text's pad_tables). A table the padding budget does not cover is
   written whole as plain pipe rows, which GFM reads the same, so no table comes out
   aligned in part. */
static void md_emit_padded(md_ctx *ctx, md_table *table) {
    Py_ssize_t columns = table->columns;
    for (Py_ssize_t column = 0; column < columns; column++) {
        if (table->widths[column] < 3) {
            table->widths[column] = 3; /* the "---" separator needs at least three dashes */
        }
    }
    const Py_ssize_t *widths = md_padding_funded(ctx, table) ? table->widths : NULL;
    md_emit_padded_row(ctx, table->has_header ? table->grid : NULL, 0, columns, widths);
    md_newline(ctx);
    sbuf_putc(&ctx->out, '|');
    for (Py_ssize_t column = 0; column < columns; column++) {
        sbuf_putc(&ctx->out, ' ');
        for (Py_ssize_t pad = 0; pad < (widths != NULL ? widths[column] : 3); pad++) {
            sbuf_putc(&ctx->out, '-');
        }
        sbuf_puts(&ctx->out, " |");
    }
    ctx->line_has_content = 1;
    for (Py_ssize_t row = table->has_header ? 1 : 0; row < table->count; row++) {
        md_newline(ctx);
        md_emit_padded_row(ctx, table->grid, row, columns, widths);
    }
}

static void md_emit_separator_row(md_ctx *ctx, Py_ssize_t columns) {
    md_newline(ctx);
    sbuf_putc(&ctx->out, '|');
    for (Py_ssize_t column = 0; column < columns; column++) {
        sbuf_puts(&ctx->out, " --- |");
    }
    ctx->line_has_content = 1;
}

/* GFM pipe tables cannot encode merged cells, so spans require raw HTML. */
static void md_enter_table(md_ctx *ctx, th_node *node) {
    Py_ssize_t cap = 0;
    md_collect_rows(node, NULL, &cap, NULL);
    th_node **rows = PyMem_Malloc((size_t)(cap > 0 ? cap : 1) * sizeof(th_node *));
    if (rows == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t count = 0;
    int has_spans = 0;
    Py_ssize_t columns = md_collect_rows(node, rows, &count, &has_spans);
    if (ctx->opt->table_mode == TH_MD_TABLE_HTML || (ctx->opt->table_mode == TH_MD_TABLE_MARKDOWN && has_spans)) {
        if (count > 0) { /* a collected row holds a cell, so there are columns too */
            md_block_line(ctx, 1);
            md_emit_raw_html(ctx, node);
        }
        PyMem_Free(rows);
        return;
    }
    md_table *table = PyMem_Calloc(1, sizeof(md_table));
    md_frame *frame = NULL;
    if (table != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        frame = md_push(ctx, node, MD_WALK_TABLE, MD_LEAVE_TABLE);
    }
    if (frame == NULL) {     /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(table);   /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(rows);    /* GCOVR_EXCL_LINE: allocation-failure path */
        ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return;              /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    table->rows = rows;
    table->count = count;
    table->columns = columns;
    frame->table = table;
    /* a wrap break inside a cell would corrupt the pipe grid, so the whole
       table renders unbreakable regardless of wrap_width */
    ctx->no_wrap++;
}

/* Once the captions are out, pick how the rows render. Returns 0 when the table has
   no grid to draw. */
static int md_table_layout(md_ctx *ctx, md_table *table) {
    if (table->count == 0) {
        return 0;
    }
    const md_opts *opt = ctx->opt;
    if (opt->table_mode == TH_MD_TABLE_STRIP) {
        /* drop the grid, keep each cell's text as a space-joined block per row */
        table->phase = MD_TABLE_STRIP;
        return 1;
    }
    /* the header is the first row when it reads as one (or always, when inferred);
       header="none" keeps every row in the body under an empty header */
    table->has_header = opt->table_header == TH_MD_HEADER_FIRST ||
                        (opt->table_header == TH_MD_HEADER_DETECT && md_row_is_header(table->rows[0]));
    md_block_line(ctx, 1);
    if (opt->pad_tables) {
        table->phase = MD_TABLE_PADDED;
        table->grid = PyMem_Calloc((size_t)(table->count * table->columns), sizeof(sbuf));
        table->widths = PyMem_Calloc((size_t)table->columns, sizeof(Py_ssize_t));
        if (table->grid == NULL || table->widths == NULL) { /* GCOVR_EXCL_BR_LINE: cannot force an allocation failure */
            ctx->out.failed = 1;                            /* GCOVR_EXCL_LINE: allocation-failure path */
            return 0;                                       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        return 1;
    }
    table->phase = MD_TABLE_ROWS;
    if (!table->has_header) {
        sbuf_putc(&ctx->out, '|');
        for (Py_ssize_t column = 0; column < table->columns; column++) {
            sbuf_puts(&ctx->out, "  |");
        }
        ctx->line_has_content = 1;
        md_emit_separator_row(ctx, table->columns);
    }
    return 1;
}

static int md_text_only(const th_node *node) {
    for (const th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
        if (child->type != TH_NODE_TEXT) {
            return 0;
        }
    }
    return 1;
}

static th_node *md_table_next_cell(md_table *table) {
    th_node *cell = table->cell == NULL ? table->rows[table->row]->first_child : table->cell->next_sibling;
    while (cell != NULL && (cell->type != TH_NODE_ELEMENT || (cell->atom != TH_TAG_TD && cell->atom != TH_TAG_TH))) {
        cell = cell->next_sibling;
    }
    table->cell = cell;
    return cell;
}

/* Advance a table to its next caption or cell, pushing the frame that renders it.
   Returns 0 once the table is complete. */
static int md_table_step(md_ctx *ctx, md_frame *frame) {
    md_table *table = frame->table;
    if (table->phase == MD_TABLE_CAPTIONS) {
        /* a pipe table has no caption row, so each <caption> renders as a paragraph
           above the grid, where CSS draws it (caption-side: top) wherever the source
           put it */
        th_node *child = frame->child == NULL ? frame->node->first_child : frame->child->next_sibling;
        while (child != NULL && (child->type != TH_NODE_ELEMENT || child->atom != TH_TAG_CAPTION)) {
            child = child->next_sibling;
        }
        if (child != NULL) {
            frame->child = child;
            md_push(ctx, child, MD_WALK_BLOCK, MD_LEAVE_NONE);
            return 1;
        }
        if (!md_table_layout(ctx, table)) {
            return 0;
        }
    }
    for (;;) {
        if (!table->in_row) {
            if (table->row == table->count) {
                if (table->phase == MD_TABLE_PADDED) {
                    md_emit_padded(ctx, table);
                }
                return 0;
            }
            if (table->phase == MD_TABLE_STRIP) {
                md_block_line(ctx, 1);
            } else if (table->phase == MD_TABLE_ROWS) {
                if (!table->has_header || table->row > 0) {
                    md_newline(ctx);
                }
                sbuf_putc(&ctx->out, '|');
            }
            table->in_row = 1;
            table->column = 0;
            table->cell = NULL;
        }
        th_node *cell = md_table_next_cell(table);
        if (cell == NULL) {
            if (table->phase == MD_TABLE_ROWS) {
                ctx->line_has_content = 1;
                if (table->has_header && table->row == 0) {
                    md_emit_separator_row(ctx, table->columns);
                }
            }
            table->in_row = 0;
            table->row++;
            continue;
        }
        if (table->phase == MD_TABLE_STRIP) {
            if (table->column++ > 0) {
                sbuf_putc(&ctx->out, ' ');
            }
        } else {
            if (table->phase == MD_TABLE_ROWS) {
                sbuf_putc(&ctx->out, ' ');
            }
            md_enter_cell(ctx, table);
        }
        if (cell->attr_count > 0 && md_render_whitespace(ctx, cell, TH_WS_NORMAL)) {
            if (table->phase != MD_TABLE_STRIP) {
                md_leave_cell(ctx, table);
            }
            continue;
        }
        if (!md_text_only(cell)) {
            md_frame *walk =
                md_push(ctx, cell, MD_WALK_INLINE, table->phase == MD_TABLE_STRIP ? MD_LEAVE_NONE : MD_LEAVE_CELL);
            if (walk != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                walk->table = table;
            }
            return 1;
        }
        /* a cell of text alone renders in place, with no frame of its own */
        for (th_node *child = cell->first_child; child != NULL; child = child->next_sibling) {
            md_emit_text(ctx, child, need_text(ctx->tree, child), child->text_len);
        }
        if (table->phase != MD_TABLE_STRIP) {
            md_leave_cell(ctx, table);
        }
    }
}

static void md_leave_table(md_ctx *ctx, md_table *table) {
    if (table->phase == MD_TABLE_ROWS || table->phase == MD_TABLE_PADDED) {
        ctx->table_end = ctx->out.len;
        ctx->table_prefix = ctx->prefix.len;
    }
    if (table->grid != NULL) {
        for (Py_ssize_t index = 0; index < table->count * table->columns; index++) {
            PyMem_Free(table->grid[index].data);
        }
    }
    PyMem_Free(table->grid);
    PyMem_Free(table->widths);
    PyMem_Free(table->rows);
    PyMem_Free(table);
    ctx->no_wrap--;
}

/* Emit preformatted text verbatim, restarting the line prefix at each newline so
   a fence indent or blockquote marker carries down every line. */
static void md_emit_pre_text(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t end) {
    for (Py_ssize_t index = 0; index < end; index++) {
        if (text[index] == '\n') {
            md_newline(ctx);
        } else {
            md_put_literal(ctx, text[index]);
            ctx->line_has_content = 1;
        }
    }
}

/* A pipe can turn a fence into a GFM table header, and a backtick can cancel the fence. */
static int md_valid_language(int kind, const void *data, Py_ssize_t len) {
    for (Py_ssize_t i = 0; i < len; i++) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, i);
        if (!is_ascii_alpha(ch) && !is_ascii_digit(ch) && ch != '_' && ch != '+' && ch != '.' && ch != '#' &&
            ch != '-') {
            return 0;
        }
    }
    return 1;
}

static const Py_UCS4 *md_code_language(md_ctx *ctx, th_node *node, Py_ssize_t *length) {
    Py_ssize_t class_len;
    const Py_UCS4 *classes = md_attr(ctx->tree, node, "class", &class_len);
    for (Py_ssize_t start = 0; start < class_len;) {
        if (is_space(classes[start])) {
            start++;
            continue;
        }
        Py_ssize_t end = start;
        while (end < class_len && !is_space(classes[end])) {
            end++;
        }
        static const Py_UCS4 prefix[] = {'l', 'a', 'n', 'g', 'u', 'a', 'g', 'e', '-'};
        if (end - start > 9 && memcmp(classes + start, prefix, sizeof(prefix)) == 0 &&
            md_valid_language(PyUnicode_4BYTE_KIND, classes + start + 9, end - start - 9)) {
            *length = end - start - 9;
            return classes + start + 9;
        }
        start = end;
    }
    return NULL;
}

static th_node *md_pre_code(md_ctx *ctx, th_node *node) {
    th_node *code = NULL;
    for (th_node *child = node->first_child; child != NULL; child = child->next_sibling) {
        if (child->type == TH_NODE_TEXT) {
            const Py_UCS4 *text = need_text(ctx->tree, child);
            if (text == NULL && child->text_len > 0) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                return NULL;                           /* GCOVR_EXCL_LINE: the walk reports the failure */
            }
            for (Py_ssize_t index = 0; index < child->text_len; index++) {
                if (!is_space(text[index])) {
                    return NULL;
                }
            }
        } else if (child->type == TH_NODE_ELEMENT && child->ns == TH_NS_HTML && child->atom == TH_TAG_CODE &&
                   code == NULL) {
            code = child;
        } else {
            return NULL;
        }
    }
    return code;
}

static void md_render_pre_content(md_ctx *ctx, Py_UCS4 *text, Py_ssize_t text_len, const Py_UCS4 *lang,
                                  Py_ssize_t lang_len);

static const Py_UCS4 *md_pre_language(md_ctx *ctx, th_node *node, th_node *code, Py_ssize_t *length) {
    const Py_UCS4 *language = code == NULL ? NULL : md_code_language(ctx, code, length);
    if (language != NULL && !md_clone_pays(ctx, code, *length)) {
        language = NULL; /* a cloned <code> repeats its class in every <pre> it is reopened in */
    }
    return language == NULL ? md_code_language(ctx, node, length) : language;
}

static void md_render_pre(md_ctx *ctx, th_node *node) {
    th_node *code = md_pre_code(ctx, node);
    th_node *content = code != NULL && code == node->first_child && code->next_sibling == NULL ? code : node;
    Py_ssize_t lang_len = 0;
    const Py_UCS4 *lang = md_pre_language(ctx, node, code, &lang_len);
    Py_ssize_t text_len;
    Py_UCS4 *text;
    th_node *first = content->first_child;
    if (first == NULL || (first->type == TH_NODE_TEXT && first->next_sibling == NULL)) {
        text = th_node_text(ctx->tree, content, &text_len);
        if (text == NULL) {      /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->out.failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return;              /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    } else {
        sbuf code_text = {0};
        md_collect_code_text(ctx->tree, content, &code_text, '\n');
        if (code_text.failed) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            ctx->out.failed = 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(code_text.data); /* GCOVR_EXCL_LINE: allocation-failure path */
            return;                     /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        text_len = code_text.len;
        text = code_text.data;
    }
    md_render_pre_content(ctx, text, text_len, lang, lang_len);
    PyMem_Free(text);
}

/* Whether a reader can still be inside the list that closed last, whatever was laid out since. An item marker written
   after it ends it, and so do a blank line and then a line of something else: with nothing after the blank line the
   list is still open, and without the blank line that line can read as the last item's lazy continuation
   (CommonMark 5.1). Where the list ends is kept, so the blocks after it do not each scan up to there. */
static int md_list_lingers(md_ctx *ctx) {
    if (ctx->list_end_marker == 0 || ctx->list_over > ctx->list_end) {
        return 0;
    }
    Py_ssize_t index = ctx->list_end;
    /* an emphasis run the list sat in closes on the last item's own line */
    while (index < ctx->out.len && ctx->out.data[index] != '\n') {
        index++;
    }
    /* the line under it is blank when it holds a trimmed line prefix alone */
    for (index++; index < ctx->out.len && ctx->out.data[index] != '\n'; index++) {
        if (ctx->out.data[index] != ' ' && ctx->out.data[index] != '>') {
            return 1;
        }
    }
    for (; index < ctx->out.len; index++) {
        Py_UCS4 ch = ctx->out.data[index];
        if (ch != '\n' && ch != ' ' && ch != '>') {
            ctx->list_over = index + 1;
            return 0;
        }
    }
    return 1;
}

/* Whether a reader takes four-space lines as code where this block stands; a fence is read as code anywhere. Under a
   list a reader still holds open, the indent continues the last item as a paragraph (CommonMark 5.2), as it does under
   an item nested too deep for the prefix to indent. An indented code block cannot start with a blank line either (4.4),
   and behind a list marker that line leaves the item empty, which cannot interrupt a paragraph (5.2). */
static int md_code_can_indent(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t end) {
    if (ctx->indent_levels > TH_MAX_INDENT_LEVELS || md_list_lingers(ctx)) {
        return 0;
    }
    Py_ssize_t index = 0;
    while (index < end && text[index] != '\n' && is_space(text[index])) {
        index++;
    }
    return index < end && text[index] != '\n';
}

/* Whether the line just opened holds its prefix alone under a blank line or at the head of the output, going by the
   text written rather than the layout state: a quote that follows another in a tight item opens its own line, yet
   continues the quote on the line above it. */
static int md_under_blank_line(md_ctx *ctx) {
    int lines = 0;
    for (Py_ssize_t index = ctx->out.len; index > 0 && lines < 2; index--) {
        Py_UCS4 last = ctx->out.data[index - 1];
        if (last == '\n') {
            lines++;
        } else if (last != ' ' && last != '>') {
            return 0;
        }
    }
    return 1;
}

/* Whether a line that starts with ch, past its indentation, is text to every reader wherever it stands. */
static int md_scan_plain(Py_UCS4 ch) {
    return ch >= 0x80 || strchr("<>-+*#=_`~|:0123456789", (int)ch) == NULL;
}

/* What the content of a line opens at data[first], indented by at most three columns. */
typedef struct {
    Py_UCS4 mark;       /* the character of a code fence it opens */
    Py_ssize_t run;     /* that fence's length, or 0 */
    int rule;           /* a thematic break */
    int underline;      /* a setext heading underline, to a paragraph before it */
    int heading;        /* an ATX heading */
    int kind;           /* the start condition of an HTML block, or 0 */
    int quoted;         /* a block quote marker */
    int listed;         /* a list item marker */
    int interrupts;     /* it starts a block whatever the line before it holds, so it ends a paragraph */
    Py_ssize_t content; /* where the content of the container it opens starts */
    Py_ssize_t shift;   /* the columns from first to there */
} md_scan_lead;

static md_scan_lead md_scan_read(md_scan *scan, const Py_UCS4 *data, Py_ssize_t first, Py_ssize_t end) {
    md_scan_lead lead = {0};
    Py_UCS4 ch = data[first];
    lead.run = md_fence_run(data, first, end, &lead.mark);
    if (ch == '-' || ch == '*' || ch == '_' || ch == '=') {
        /* a thematic break or setext underline: ch repeated, spaces between making it no underline */
        Py_ssize_t count = 0;
        Py_ssize_t last = first;
        Py_ssize_t index = first;
        for (; index < end && (data[index] == ch || data[index] == ' ' || data[index] == '\t'); index++) {
            TH_WORK_STEP();
            if (data[index] == ch) {
                count++;
                last = index;
            }
        }
        lead.rule = index == end && ch != '=' && count >= 3;
        lead.underline = index == end && (ch == '=' || ch == '-') && last - first + 1 == count;
    }
    Py_ssize_t hashes = first;
    while (hashes < end && data[hashes] == '#') {
        TH_WORK_STEP();
        hashes++;
    }
    lead.heading =
        hashes > first && hashes - first <= 6 && (hashes == end || data[hashes] == ' ' || data[hashes] == '\t');
    Py_ssize_t after = first;
    lead.kind = md_html_block_start(data, first, end, 1, &after);
    if (lead.kind == 7) {
        /* readers take the whitespace after a lone tag by JavaScript's rules, which the writer's only come near */
        for (Py_ssize_t space = md_html_tag_end(data, first, end); space < end; space++) {
            TH_WORK_STEP();
            scan->lost |= data[space] != ' ' && data[space] != '\t';
        }
    }
    /* a list item marker: `-+*`, or one to nine digits and `.` or `)`, then a space, a tab or the line's end */
    Py_ssize_t marker = first;
    while (marker < end && marker - first < 9 && is_ascii_digit(data[marker])) {
        marker++;
    }
    int ordered = marker > first;
    Py_ssize_t digits = marker;
    Py_ssize_t zeros = first;
    while (zeros + 1 < digits && data[zeros] == '0') {
        zeros++;
    }
    int one = digits - zeros == 1 && data[zeros] == '1'; /* the number is 1, which `01.` is too */
    if (ordered ? marker < end && (data[marker] == '.' || data[marker] == ')') : ch == '-' || ch == '+' || ch == '*') {
        marker++;
    }
    lead.listed = marker > digits && (marker == end || data[marker] == ' ' || data[marker] == '\t') && !lead.rule;
    lead.quoted = ch == '>';
    Py_ssize_t pad = lead.quoted ? first + 1 : marker;
    while (pad < end && data[pad] == ' ') {
        TH_WORK_STEP();
        pad++;
    }
    /* a tab after a marker gives the content part of its columns, which readers count apart */
    scan->lost |= (lead.quoted || lead.listed) && pad < end && data[pad] == '\t';
    if (lead.quoted) {
        lead.content = pad > first + 1 ? first + 2 : first + 1;
    } else {
        /* past four spaces, or with nothing after the marker, the content starts one space after it */
        lead.content = pad == end || pad - marker > 4 ? marker + 1 : pad;
    }
    lead.shift = lead.content - first;
    /* an empty item, and an ordered one that does not start at 1, cannot interrupt a paragraph (5.2) */
    int item = lead.listed && pad < end && (!ordered || one);
    lead.interrupts =
        lead.run > 0 || (lead.kind > 0 && lead.kind < 7) || lead.heading || lead.rule || lead.quoted || item;
    return lead;
}

/* How many of the open containers the line from data[*pos] keeps open, moving *pos and *col past their markers and
   indentation. last is where the line's content ends, so a line that holds nothing past a marker is blank inside it. */
static int md_scan_match(md_scan *scan, const Py_UCS4 *data, Py_ssize_t end, Py_ssize_t last, Py_ssize_t *pos,
                         Py_ssize_t *col) {
    int matched = 0;
    for (; matched < scan->depth; matched++) {
        const md_scan_box *box = &scan->box[matched];
        Py_ssize_t at = *pos;
        Py_ssize_t column = *col;
        Py_ssize_t limit = box->width < 0 ? column + 3 : box->width;
        while (at < end && column < limit && (data[at] == ' ' || data[at] == '\t')) {
            TH_WORK_STEP();
            column = data[at++] == '\t' ? column + 4 - column % 4 : column + 1;
        }
        if (box->width < 0) {
            /* a quote goes on at a `>` indented by three columns at most, with the space after it */
            if (column > limit || at == end || data[at] != '>') {
                return matched;
            }
            at++;
            column++;
            if (at < end && data[at] == ' ') {
                at++;
                column++;
            }
            scan->lost |= at < end && data[at] == '\t';
        } else if (at >= last) {
            /* a blank line goes on in an item that holds something already (5.2) */
            if (box->empty) {
                return matched;
            }
        } else if (column < limit) {
            return matched;
        } else {
            /* a tab across the content column splits, which readers count apart */
            scan->lost |= column > limit;
        }
        *pos = at;
        *col = column;
    }
    return matched;
}

/* Read a paragraph line, from data[first] to end: a `|` in it and a delimiter row after it make a table of it to
   markdown-it, whose rows end on other lines than a paragraph does. */
static void md_scan_text(md_scan *scan, const Py_UCS4 *data, Py_ssize_t first, Py_ssize_t end) {
    int pipe = 0;
    int delimiter = scan->para;
    for (Py_ssize_t index = first; index < end; index++) {
        TH_WORK_STEP();
        pipe |= data[index] == '|';
        delimiter &= data[index] == '|' || data[index] == ':' || data[index] == '-' || is_space(data[index]);
    }
    scan->table |= delimiter && scan->pipe;
    scan->pipe = pipe;
    scan->para = 1;
}

/* Whether data[first] to end holds a `|`. */
static int md_scan_pipe(const Py_UCS4 *data, Py_ssize_t first, Py_ssize_t end) {
    for (Py_ssize_t index = first; index < end; index++) {
        TH_WORK_STEP();
        if (data[index] == '|') {
            return 1;
        }
    }
    return 0;
}

/* Whether data[first] to end is a table delimiter row to markdown-it: `|`, `:`, `-` and spaces, a `-` among them. */
static int md_scan_delimiter(const Py_UCS4 *data, Py_ssize_t first, Py_ssize_t end) {
    int dash = 0;
    for (Py_ssize_t index = first; index < end; index++) {
        TH_WORK_STEP();
        if (data[index] == '-') {
            dash = 1;
        } else if (data[index] != '|' && data[index] != ':' && !is_space(data[index])) {
            return 0;
        }
    }
    return dash;
}

/* Read one line of the output, from data[start] to end, as md_scan describes. */
static void md_scan_line(md_scan *scan, const Py_UCS4 *data, Py_ssize_t start, Py_ssize_t end) {
    scan->start = -1;
    Py_ssize_t last = end;
    while (last > start && (data[last - 1] == ' ' || data[last - 1] == '\t')) {
        TH_WORK_STEP();
        last--;
    }
    Py_ssize_t col = 0;
    Py_ssize_t pos = start;
    int matched = md_scan_match(scan, data, end, last, &pos, &col);
    Py_ssize_t first = pos;
    Py_ssize_t indent = col;
    while (first < end && (data[first] == ' ' || data[first] == '\t')) {
        TH_WORK_STEP();
        indent = data[first++] == '\t' ? indent + 4 - indent % 4 : indent + 1;
    }
    /* markdown-it reads a line with a `|` and a delimiter row after it as a table before any other block the first
       line opens, a code fence, block quote or list item included, which commonmark.js does not have */
    scan->lost |= scan->bar && md_scan_delimiter(data, first, end);
    scan->bar = 0;
    Py_ssize_t content = first;
    int blank = first >= last;
    if (matched == scan->depth && scan->fence != 0) {
        scan->fence =
            indent - col <= 3 && md_fence_closes(data, first, end, scan->fence, scan->fence_len) ? 0 : scan->fence;
        return;
    }
    if (matched == scan->depth && scan->html != 0) {
        scan->html = (scan->html >= 6 ? blank : md_html_block_ends(data, pos, end, scan->html)) ? 0 : scan->html;
        return;
    }
    /* past a lazy line, which a reader may have kept in its containers or put after them, a line in those containers
       that is not text to both may open a block in one reading only */
    if (scan->lazy >= 0 && matched > scan->lazy && !blank && !md_scan_plain(data[first])) {
        scan->lost = 1;
        return;
    }
    md_scan_lead lead = {0};
    if (!blank && indent - col <= 3) {
        lead = md_scan_read(scan, data, first, end);
    }
    if (matched < scan->depth) {
        if (scan->para && !blank && !lead.interrupts) {
            /* a lazy line continues the paragraph; a lone tag, an underline or a list marker that cannot interrupt
               the paragraph is one too, but not to every reader */
            scan->lost |= lead.kind == 7 || lead.underline || lead.listed;
            scan->lazy = scan->lazy >= 0 && scan->lazy < matched ? scan->lazy : matched;
            md_scan_text(scan, data, first, end);
            return;
        }
        scan->depth = matched;
        scan->fence = 0;
        scan->html = scan->para = scan->table = scan->pipe = 0;
        scan->lazy = scan->lazy < matched ? scan->lazy : -1;
    }
    if (blank) {
        scan->para = scan->table = 0;
        return;
    }
    int opened = 0;
    while (lead.quoted || (lead.listed && (!scan->para || lead.interrupts))) {
        opened = 1;
        if (scan->table || scan->depth == MD_SCAN_DEPTH) {
            /* markdown-it may end a table at a list marker commonmark.js takes into the paragraph */
            scan->lost = 1;
            return;
        }
        if (scan->depth > 0) {
            scan->box[scan->depth - 1].empty = 0;
        }
        md_scan_box *box = &scan->box[scan->depth++];
        first += lead.shift;
        indent += lead.shift;
        box->width = lead.quoted ? -1 : indent;
        box->empty = !lead.quoted;
        scan->para = scan->table = scan->pipe = 0;
        col = indent;
        while (first < end && (data[first] == ' ' || data[first] == '\t')) {
            TH_WORK_STEP();
            indent = data[first++] == '\t' ? indent + 4 - indent % 4 : indent + 1;
        }
        if (first >= last) {
            return;
        }
        box->empty = 0;
        lead = (md_scan_lead){0};
        if (indent - col <= 3) {
            lead = md_scan_read(scan, data, first, end);
        }
    }
    if (scan->depth > 0) {
        scan->box[scan->depth - 1].empty = 0;
    }
    if (indent - col >= 4) {
        /* indented code, or a line of the paragraph */
        scan->lost |= scan->table;
        return;
    }
    if (scan->table && (lead.listed || lead.underline)) {
        scan->lost = 1;
        return;
    }
    if (lead.run > 0) {
        scan->fence = lead.mark;
        scan->fence_len = lead.run;
        scan->fence_indent = indent - col;
    } else if (scan->para && lead.underline) {
        /* a setext heading, unless markdown-it takes a `|` line and a delimiter row for a table */
        scan->lost |= scan->pipe;
    } else if (lead.rule || lead.heading) {
    } else if (lead.kind > 0 && (lead.kind < 7 || !scan->para)) {
        scan->html = lead.kind < 6 && md_html_block_ends(data, first, end, lead.kind) ? 0 : lead.kind;
    } else {
        /* a paragraph that starts with a link reference definition, whose label ends at its first `]` unless the line
           ends first, has it taken out by markdown-it before the lines after it are read and by commonmark.js once the
           paragraph has ended, so the two read those lines apart */
        if (!scan->para && data[first] == '[') {
            Py_ssize_t index = first + 1;
            while (index < end && data[index] != ']') {
                TH_WORK_STEP();
                index += data[index] == '\\' ? 2 : 1;
            }
            scan->lost |= index >= end || (index + 1 < end && data[index + 1] == ':');
        }
        scan->start = scan->para ? -1 : first;
        md_scan_text(scan, data, first, end);
        scan->bar = opened && md_scan_pipe(data, content, end);
        return;
    }
    scan->bar = md_scan_pipe(data, content, end);
    scan->para = scan->table = scan->pipe = 0;
}

/* Read the lines of the output that start before stop, the last of them ending there unless a line ending ends it
   first: a reader ends lines at a carriage return too, and at one followed by a newline once. */
static void md_scan_lines(md_scan *scan, const Py_UCS4 *data, Py_ssize_t stop) {
    while (!scan->lost && scan->at < stop) {
        Py_ssize_t end = scan->at;
        while (end < stop && data[end] != '\n') {
            TH_WORK_STEP();
            end++;
        }
        md_scan_line(scan, data, scan->at, end);
        scan->at = end + 1;
    }
}

static void md_scan_to(md_ctx *ctx, Py_ssize_t stop) {
    md_scan_lines(&ctx->scan, ctx->out.data, stop);
}

/* Whether a result read as the start of a line could open a block there: a line is paragraph text unless it starts
   with a character a block marker or indentation does, and a backtick or tilde starts a fence only in a run of three.
 */
static int md_result_heads(PyObject *result) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    if (len == 0) {
        return 0;
    }
    int kind = PyUnicode_KIND(result);
    const void *data = PyUnicode_DATA(result);
    Py_UCS4 first = PyUnicode_READ(kind, data, 0);
    Py_ssize_t run = 1;
    while (run < 3 && run < len && PyUnicode_READ(kind, data, run) == first) {
        run++;
    }
    return first == '`' || first == '~' ? run == 3 : first == ' ' || first == '\t' || !md_scan_plain(first);
}

/* Whether the line holds nothing before the end of the output but container and list item markers and whitespace,
   which another result or a hard break may have put there: a result written next starts the line to a reader. The
   look back stops after 64 characters, past the markers of any nesting a reader keeps apart, and takes the line for
   one. */
static int md_head_blank(md_ctx *ctx, Py_ssize_t at) {
    static const char lead[] = " \t>-*+.)0123456789";
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t stop = at > 64 ? at - 64 : 0;
    while (at > stop && data[at - 1] != '\n') {
        TH_WORK_STEP();
        if (data[at - 1] >= 0x80 || memchr(lead, (int)data[at - 1], sizeof(lead) - 1) == NULL) {
            return 0;
        }
        at--;
    }
    return 1;
}

/* Whether the output ends in a run of the backtick or tilde the result starts with, after nothing on the line but what
   md_head_blank allows, and the two runs together make three: a fence whose opening line the result reads alone as
   text. A run of three before the result may already be a fence line, whose closing fence the result can turn into
   text, so that run is taken as one without looking back past it. */
static int md_head_run(md_ctx *ctx, PyObject *result) {
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t at = ctx->out.len;
    Py_UCS4 fence = at > 0 ? data[at - 1] : 0;
    if ((fence != '`' && fence != '~') || PyUnicode_READ_CHAR(result, 0) != fence) {
        return 0;
    }
    Py_ssize_t head = 1;
    while (head < 3 && at > head && data[at - 1 - head] == fence) {
        head++;
    }
    if (head == 3) {
        return 1;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_ssize_t run = head + 1;
    for (Py_ssize_t index = 1; run < 3 && index < len && PyUnicode_READ_CHAR(result, index) == fence; index++) {
        run++;
    }
    return run == 3 && md_head_blank(ctx, at - head);
}

/* Where the run of one to nine digits that the output ends in starts, when the line holds nothing before it but what
   md_head_blank allows: a `.` or `)` written next makes it an ordered list item marker. -1 otherwise. */
static Py_ssize_t md_head_digits(md_ctx *ctx) {
    const Py_UCS4 *data = ctx->out.data;
    Py_ssize_t at = ctx->out.len;
    while (at > 0 && ctx->out.len - at < 10 && is_ascii_digit(data[at - 1])) {
        at--;
    }
    Py_ssize_t digits = ctx->out.len - at;
    return digits > 0 && digits < 10 && md_head_blank(ctx, at) ? at : -1;
}

/* Whether a result starts with the `.` or `)` that ends an ordered list item marker: followed by a space, a tab, a line
   ending or nothing. */
static int md_result_delimits(PyObject *result) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_UCS4 first = len > 0 ? PyUnicode_READ_CHAR(result, 0) : 0;
    Py_UCS4 next = len > 1 ? PyUnicode_READ_CHAR(result, 1) : ' ';
    return (first == '.' || first == ')') && (next == ' ' || next == '\t' || next == '\n');
}

/* Whether a result that starts a line or holds a line ending leaves no block open that the lines after it could fall
   into, read from its own lines alone. */
static TH_NOINLINE int md_result_closed(md_ctx *ctx, PyObject *result, unsigned seen, int starts) {
    if (!(seen & MD_RESULT_NEWLINE) && !md_result_heads(result)) {
        return 1;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(result);
    Py_UCS4 *text = PyUnicode_AsUCS4Copy(result);
    if (text == NULL) {  /* GCOVR_EXCL_BR_LINE: a copy that fails to allocate cannot be forced from a test */
        ctx->failed = 1; /* GCOVR_EXCL_LINE: allocation-failure path */
        return 1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* the first line of a result that does not start its line continues the writer's paragraph */
    md_scan scan = {.para = !starts, .lazy = -1};
    while (!starts && text[scan.at] != '\n') {
        TH_WORK_STEP();
        scan.at++;
    }
    /* text the writer puts after the result joins its last line, where it may turn a closing fence into none */
    Py_ssize_t last = len;
    while (last > scan.at && text[last - 1] != '\n') {
        TH_WORK_STEP();
        last--;
    }
    md_scan_lines(&scan, text, last);
    int closed = !scan.lost && scan.depth == 0 && scan.fence == 0 && scan.html == 0;
    md_scan_lines(&scan, text, len);
    /* and may make a list item, a rule or a blank line of anything but paragraph text into another block, a marker
       with nothing after it, which cannot interrupt a paragraph, into an item that can, and space at the start of a
       line after a list marker moves the item's content */
    Py_ssize_t first = last;
    while (first < len && text[first] == ' ') {
        TH_WORK_STEP();
        first++;
    }
    if (first < len) {
        md_scan_lead lead = md_scan_read(&scan, text, first, len);
        closed &= !lead.listed || lead.interrupts;
    }
    closed &= !scan.lost && scan.depth == 0 && scan.fence == 0 && scan.html == 0 && (last == len || scan.para) &&
              !(starts && text[0] == ' ');
    /* a tab in a line's indentation stops at a column that depends on where the line lands */
    for (Py_ssize_t index = 0; index < len && closed; index++) {
        TH_WORK_STEP();
        closed = text[index] != '\t';
    }
    PyMem_Free(text);
    return closed;
}

/* Close the code fence a converter result left open at the top level where the block it is in ends, as the writer
   ends the line before its next block: the writer's lines would be code in it, and a fence of the writer's own would
   close it and leave the code after it as Markdown. */
static void md_scan_close(md_ctx *ctx) {
    md_scan *scan = &ctx->scan;
    if (ctx->converting) {
        return;
    }
    md_scan_to(ctx, ctx->out.len);
    if (scan->lost || scan->depth > 0) {
        return;
    }
    if (scan->fence != 0) {
        sbuf_putc(&ctx->out, '\n');
        for (Py_ssize_t index = 0; index < scan->fence_len; index++) {
            sbuf_putc(&ctx->out, scan->fence);
        }
    }
    /* an HTML block of start conditions 1 to 5 runs past blank lines to its end marker, which the writer, reading the
       lines a result left without knowing which fences are open, may have put where a reader takes it as code */
    static const char *const ends[] = {"", "</pre>", "-->", "?>", ">", "]]>"};
    if (scan->html >= 1 && scan->html <= 5) {
        sbuf_putc(&ctx->out, '\n');
        md_puts8(&ctx->out, ends[scan->html]);
    }
    /* a reading that is exact and leaves nothing open past the blocks closed here needs no more of the writer's own
       lines until a result leaves a block open again */
    if (scan->html <= 5) {
        scan->at = -1;
    }
}

static void md_raw_code(md_ctx *ctx, const Py_UCS4 *text, Py_ssize_t end, const Py_UCS4 *lang, Py_ssize_t lang_len) {
    int fallback =
        ctx->opt->code_language[0] != '\0' &&
        md_valid_language(PyUnicode_1BYTE_KIND, ctx->opt->code_language, (Py_ssize_t)strlen(ctx->opt->code_language));
    md_put_raw_code(&ctx->out, text, end, 0, lang, lang != NULL ? lang_len : 0,
                    fallback ? ctx->opt->code_language : NULL, 0);
    ctx->line_has_content = 1;
}

/* a code fence a converter result left open would end at the fence written here and leave the code as Markdown,
   and a container it left open would take indented code in, so where a reader holds a fence open in the container
   the block goes in it is closed first, the block fenced while a container is open, and where the reading cannot
   tell, the block written so that no reader state changes it; in a converter's output, which the converter may
   move or repeat, a fence open there is not closed but the block written that way too; whether the block is indented
   as asked, or -1 where it is written that way */
static TH_NOINLINE int md_pre_reading(md_ctx *ctx, int indented) {
    md_scan *scan = &ctx->scan;
    /* the code block's line starts past the last line ending, or where the reading started without one before it */
    Py_ssize_t line = ctx->out.len;
    while (line > scan->at && ctx->out.data[line - 1] != '\n') {
        line--;
    }
    md_scan_to(ctx, line);
    /* the line holds the writer's prefix, and the marker of a list item the block opens */
    Py_ssize_t pos = line;
    Py_ssize_t col = 0;
    int matched = md_scan_match(scan, ctx->out.data, ctx->out.len, ctx->out.len + 1, &pos, &col);
    int inside = matched == scan->depth && md_html_skip_space(ctx->out.data, pos, ctx->out.len) == ctx->out.len;
    /* where readers part ways only on which container or paragraph a line is in, which a result without a
       backtick, tilde or `<` leaves them doing, a fence at the start of a line of its own ends every container
       in every reading */
    int doubt = (scan->lost && (scan->risky || line < ctx->out.len)) || (scan->lazy >= 0 && matched > scan->lazy) ||
                (inside && scan->html != 0);
    /* indented code goes four columns past the content of the innermost container, where the prefix ends */
    indented &= !scan->lost && (matched == 0 || scan->box[matched - 1].width < 0 ||
                                scan->box[matched - 1].width == ctx->out.len - line);
    int raw = doubt || (inside && scan->fence != 0 && ctx->converting);
    indented &= inside && scan->fence == 0;
    if (!raw && inside && scan->fence != 0) {
        for (Py_ssize_t index = 0; index < scan->fence_len; index++) {
            sbuf_putc(&ctx->out, scan->fence);
        }
        ctx->line_has_content = 1;
        md_newline(ctx);
    }
    return raw ? -1 : indented;
}

static void md_render_pre_content(md_ctx *ctx, Py_UCS4 *text, Py_ssize_t text_len, const Py_UCS4 *lang,
                                  Py_ssize_t lang_len) {
    const md_opts *opt = ctx->opt;
    /* drop one trailing newline so the close is not preceded by a blank line */
    Py_ssize_t end = md_code_newlines(text, text_len);
    if (end > 0 && text[end - 1] == '\n') {
        end--;
    }
    /* the text is written unescaped, so it takes the four-space style only where a reader takes that as code */
    int indented = !ctx->converting && opt->code_mark_open == NULL && opt->code_block_style == TH_MD_CODE_INDENTED &&
                   md_code_can_indent(ctx, text, end);
    if (indented && ctx->line_has_content) {
        /* an indented code block cannot interrupt a paragraph (CommonMark 4.4): it would be its continuation text */
        ctx->interrupt_blank = 1;
    }
    md_block_line(ctx, 1);
    /* a block that opens a list item is fenced too: its marker line may itself continue a paragraph above it */
    if (indented && !md_under_blank_line(ctx)) {
        indented = 0;
    }
    if (ctx->scan.at >= 0) {
        indented = md_pre_reading(ctx, indented);
    }
    if (opt->code_mark_open != NULL) {
        md_puts8(&ctx->out, opt->code_mark_open);
        ctx->line_has_content = 1;
        md_newline(ctx);
    }
    if (indented < 0) {
        md_raw_code(ctx, text, end, lang, lang_len);
        if (opt->code_mark_open != NULL) {
            md_newline(ctx);
            md_puts8(&ctx->out, opt->code_mark_close);
            ctx->line_has_content = 1;
        }
    } else if (indented) {
        /* indent every line by four spaces instead of fencing it */
        Py_ssize_t base = ctx->prefix.len;
        sbuf_puts(&ctx->prefix, "    ");
        sbuf_puts(&ctx->out, "    ");
        ctx->line_has_content = 1;
        md_emit_pre_text(ctx, text, end);
        ctx->prefix.len = base;
    } else {
        Py_ssize_t fence = md_max_backtick_run(text, text_len);
        fence = fence + 1 > 3 ? fence + 1 : 3;
        for (Py_ssize_t index = 0; index < fence; index++) {
            sbuf_putc(&ctx->out, '`');
        }
        if (lang != NULL) {
            TH_WORK_STEPS_ADD(lang_len);
            sbuf_put_run(&ctx->out, lang, lang_len);
        } else if (md_valid_language(PyUnicode_1BYTE_KIND, opt->code_language,
                                     (Py_ssize_t)strlen(opt->code_language))) {
            md_puts8(&ctx->out, opt->code_language);
        }
        ctx->line_has_content = 1;
        md_newline(ctx);
        /* an empty body takes no content line, since a blank one reads as a newline of code; a converter may hand the
           block back after text that leaves its lines out of the fence (md_unfence_code), so the results around it tell
           where its text is, or its closing fence where it has none */
        if (ctx->converting) {
            md_add_origin(ctx, ctx->out.len, end > 0 ? -fence : MD_ORIGIN_FENCE);
            ctx->tracing = 1;
            ctx->code_traced = 1;
        }
        if (text_len > 0) {
            md_emit_pre_text(ctx, text, end);
            if (ctx->converting && end > 0) {
                md_add_origin(ctx, ctx->out.len, MD_ORIGIN_WRITER);
            }
            md_newline(ctx);
        }
        for (Py_ssize_t index = 0; index < fence; index++) {
            sbuf_putc(&ctx->out, '`');
        }
        if (ctx->converting && end == 0) {
            md_add_origin(ctx, ctx->out.len, MD_ORIGIN_WRITER);
        }
        ctx->line_has_content = 1;
        if (opt->code_mark_open != NULL) {
            md_newline(ctx);
            md_puts8(&ctx->out, opt->code_mark_close);
            ctx->line_has_content = 1;
        }
    }
}

/* The setext heading that has written none of its text yet, or NULL. The innermost heading is the one being written,
   unless a converter inside it renders into a buffer of its own. */
static md_frame *md_unstarted_setext(md_ctx *ctx) {
    for (Py_ssize_t index = ctx->frame_count; index-- > 0;) { /* GCOVR_EXCL_BR_LINE: in_heading has a frame */
        md_frame *frame = &ctx->frames[index];
        if (frame->leave == MD_LEAVE_SETEXT && frame->heading.mark == ctx->out.len) {
            return frame;
        }
        if (frame->leave == MD_LEAVE_SETEXT || frame->leave == MD_LEAVE_ATX || frame->leave == MD_LEAVE_CONVERT) {
            break;
        }
    }
    return NULL;
}

/* Get ready to write the inline fragment of md_render_whitespace. A line that starts with <pre is an HTML block
   (CommonMark 4.6, start condition 1): it interrupts a paragraph and takes its whole line as raw HTML, the escaped
   text after </pre> included. A setext heading that has written nothing is written as an ATX one, as an empty one is,
   and a hard break just written is spelled <br> and the line goes on, as in a cell. A heading holds no hard break, and
   a cell or converter starts with no record, so a break written to another output never matches. A converter can
   move any fragment to the start of a line, where only the span form keeps the following escapes intact. */
static int md_before_inline_pre(md_ctx *ctx) {
    ctx->no_wrap++;
    md_before_visible(ctx);
    ctx->no_wrap--;
    if (ctx->in_heading) {
        md_frame *heading = md_unstarted_setext(ctx);
        if (heading != NULL) {
            for (int index = 0; index < heading->heading.level; index++) {
                sbuf_putc(&ctx->out, '#');
            }
            sbuf_putc(&ctx->out, ' ');
            heading->heading.mark = ctx->out.len;
            heading->leave = MD_LEAVE_ATX;
            ctx->no_wrap++;
        }
    } else if (ctx->out.len == ctx->break_end) {
        ctx->out.len = ctx->break_start;
        ctx->break_end = -1; /* the record is spent: what is written next may reach its old end again */
        md_forget_label_walks(ctx);
        ctx->tag_line = -1; /* the line the break ended runs on */
        sbuf_puts(&ctx->out, "<br>");
    }
    /* spaces and tabs a converter's result put at the start of a line leave the fragment at its start for a reader */
    Py_ssize_t end = ctx->out.len;
    while (end > 0 && (ctx->out.data[end - 1] == ' ' || ctx->out.data[end - 1] == '\t')) {
        end--;
    }
    return ctx->converting || (end > 0 && ctx->out.data[end - 1] == '\n');
}

static int md_render_whitespace(md_ctx *ctx, th_node *node, int inherited) {
    int mode = md_css_whitespace(ctx, node, inherited);
    if (mode == TH_WS_NORMAL || is_md_skipped(node)) {
        return 0;
    }
    sbuf text = {0};
    int inline_modes[MD_INLINE_FRAMES];
    int *modes = inline_modes;
    Py_ssize_t capacity = MD_INLINE_FRAMES;
    Py_ssize_t depth = 0;
    int pending = 0;
    int boundary = 0;
    th_node *parent = node;
    th_node *child = node->first_child;
    for (;;) {
        while (child == NULL) {
            if (parent == node) {
                goto done;
            }
            boundary |= md_code_kind(parent) == MD_CODE_LINE;
            child = parent->next_sibling;
            parent = parent->parent;
            mode = modes[--depth];
        }
        if (child->type == TH_NODE_TEXT && child->text_len > 0) {
            const Py_UCS4 *data = need_text(ctx->tree, child);
            if (data == NULL) {  /* GCOVR_EXCL_BR_LINE: lazy text OOM */
                text.failed = 1; /* GCOVR_EXCL_LINE: allocation failure */
                goto done;       /* GCOVR_EXCL_LINE: allocation failure */
            }
            if (boundary) {
                md_code_boundary(&text, '\n', data[0]);
                boundary = 0;
                pending = 0;
            }
            for (Py_ssize_t index = 0; index < child->text_len; index++) {
                Py_UCS4 character = data[index];
                if (mode != TH_WS_PRESERVE && is_space(character)) {
                    if (mode == TH_WS_LINES && character == '\n') {
                        sbuf_putc(&text, '\n');
                        pending = 0;
                    } else {
                        pending = 1;
                    }
                    continue;
                }
                if (pending && text.len > 0 && text.data[text.len - 1] != '\n') {
                    sbuf_putc(&text, ' ');
                }
                pending = 0;
                sbuf_putc(&text, character);
            }
        } else if (child->type == TH_NODE_ELEMENT) {
            int kind = md_code_kind(child);
            if (kind == MD_CODE_BREAK) {
                sbuf_putc(&text, '\n');
                pending = 0;
                boundary = 0;
            } else if (kind != MD_CODE_SKIPPED) {
                if (depth == capacity) {
                    int grown = md_grow_stack(ctx, (void **)&modes, &capacity, inline_modes, sizeof(int));
                    if (grown < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
                        goto done;   /* GCOVR_EXCL_LINE: allocation-failure path */
                    }
                }
                modes[depth++] = mode;
                mode = md_css_whitespace(ctx, child, child->atom == TH_TAG_PRE ? TH_WS_PRESERVE : mode);
                boundary |= kind == MD_CODE_LINE;
                parent = child;
                child = child->first_child;
                continue;
            }
        }
        child = child->next_sibling;
    }
done:
    if (modes != inline_modes) {
        PyMem_Free(modes);
    }
    ctx->out.failed |= text.failed;
    if (ctx->in_cell || ctx->inline_only || ctx->in_heading) {
        int use_span = md_before_inline_pre(ctx);
        sbuf_puts(&ctx->out, use_span ? "<span style=\"white-space:pre\">" : "<pre>");
        for (Py_ssize_t index = 0; index < text.len; index++) {
            Py_UCS4 character = text.data[index];
            if (is_space(character) || md_is_ascii_punct(character)) {
                sbuf_puts(&ctx->out, "&#");
                md_put_decimal(&ctx->out, character);
                sbuf_putc(&ctx->out, ';');
            } else {
                sbuf_putc(&ctx->out, character);
            }
        }
        sbuf_puts(&ctx->out, use_span ? "</span>" : "</pre>");
        ctx->line_has_content = 1;
    } else {
        static const Py_UCS4 empty_language[] = {0};
        Py_ssize_t language_len = 0;
        const Py_UCS4 *language = node->atom == TH_TAG_PRE
                                      ? md_pre_language(ctx, node, md_pre_code(ctx, node), &language_len)
                                      : empty_language;
        md_render_pre_content(ctx, text.data, text.len, language, language_len);
        ctx->block_ended = 1;
    }
    PyMem_Free(text.data);
    return 1;
}

static void md_render_block(md_ctx *ctx, th_node *node) {
    if (md_apply_converter(ctx, node)) {
        return;
    }
    if (node->attr_count > 0 && md_render_whitespace(ctx, node, TH_WS_NORMAL)) {
        return;
    }
    /* only an HTML element is ever classified as a block, so the namespace check
       the callers already made guarantees node is HTML here */
    uint16_t atom = node->atom;
    if (md_tag_filtered(ctx->opt, atom)) {
        /* drop the block's own markup but keep laying its children out as blocks */
        md_push(ctx, node, MD_WALK_BLOCK, MD_LEAVE_NONE);
        return;
    }
    if (ctx->in_cell) {
        /* a cell walks its content inline, so the only block laid out in one is a nested table or list. GFM 4.10
           excludes nested blocks from pipe cells; retain HTML or collapse their layout while keeping list-item
           boundaries visible. */
        if (ctx->opt->cell_blocks == TH_MD_CELL_HTML) {
            md_emit_cell_html(ctx, node);
        } else {
            md_enter_cell_flat(ctx, node, -1);
        }
        return;
    }
    switch (atom) {
    case TH_TAG_H1:
    case TH_TAG_H2:
    case TH_TAG_H3:
    case TH_TAG_H4:
    case TH_TAG_H5:
    case TH_TAG_H6: {
        md_block_line(ctx, 1);
        int level = atom - TH_TAG_H1 + 1;
        int setext = ctx->opt->heading_style == TH_MD_HEADING_SETEXT && level <= 2;
        if (!setext) {
            ctx->no_wrap++;
            for (int index = 0; index < level; index++) {
                sbuf_putc(&ctx->out, '#');
            }
            sbuf_putc(&ctx->out, ' ');
            ctx->line_has_content = 1;
        }
        ctx->drop_space = 1;
        md_frame *frame = md_push(ctx, node, MD_WALK_INLINE, setext ? MD_LEAVE_SETEXT : MD_LEAVE_ATX);
        if (frame != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            frame->heading.mark = ctx->out.len;
            frame->heading.level = level;
            frame->heading.outer_in_heading = ctx->in_heading;
        }
        ctx->in_heading = setext ? 2 : 1;
        return;
    }
    case TH_TAG_HR: {
        const char *rule = ctx->item_marker || (ctx->converting && !ctx->started) ? "___" : "---";
        ctx->interrupt_blank = ctx->line_has_content;
        md_block_line(ctx, 1);
        sbuf_puts(&ctx->out, rule);
        ctx->line_has_content = 1;
        return;
    }
    case TH_TAG_UL:
    case TH_TAG_MENU:
    case TH_TAG_OL:
        md_enter_list(ctx, node);
        return;
    case TH_TAG_PRE:
        md_render_pre(ctx, node);
        return;
    case TH_TAG_TABLE:
        md_enter_table(ctx, node);
        return;
    case TH_TAG_BLOCKQUOTE: {
        if (ctx->indent_levels == 0 && md_nesting_exceeds(ctx, node, 0, TH_MAX_INDENT_LEVELS - 1)) {
            md_block_line(ctx, 0);
            md_emit_raw_html(ctx, node);
            return;
        }
        /* the quote opens its lines here rather than through md_block_line, so it closes
           the runs before it (CommonMark 6.2 pairs them within one block) and takes the
           block start an inner block left pending */
        md_suspend_markers(ctx, ctx->marker_base);
        ctx->block_ended = 0;
        Py_ssize_t base = ctx->prefix.len;
        int saved_levels = ctx->indent_levels;
        const char *marker = ++ctx->indent_levels <= TH_MAX_INDENT_LEVELS ? "> " : "";
        if (ctx->started || ctx->line_has_content) {
            ctx->started = 1;
            if (ctx->scan.at >= 0) {
                md_scan_close(ctx);
            }
            /* close the previous block and open the separator with the OUTER
               prefix, so the blank line is not itself quoted, before adding the
               "> " that every line inside the quote carries; an HTML block before
               the quote ends at that blank line alone, so a tight item writes it too */
            md_settle_item_line(ctx, MD_ITEM_BLOCK);
            ctx->item_line = 0; /* the quote's line, which follows, is no blank line */
            if ((!ctx->tight && !ctx->item_marker) || ctx->interrupt_blank || md_after_table(ctx) ||
                md_line_opens_html(ctx)) {
                sbuf_putc(&ctx->out, '\n');
                md_write_blank_prefix(ctx);
            }
            sbuf_putc(&ctx->out, '\n');
            ctx->item_marker = 0;
            sbuf_puts(&ctx->prefix, marker);
            md_write_prefix(ctx);
            ctx->line_has_content = 0;
            ctx->space_pending = 0;
            ctx->drop_space = 1;
            ctx->pending_loose = 1;
            ctx->suppress_break = 1;
        } else {
            sbuf_puts(&ctx->prefix, marker);
        }
        int saved_tight = ctx->tight;
        ctx->tight = 0;
        md_frame *frame = md_push(ctx, node, MD_WALK_BLOCK, MD_LEAVE_BLOCKQUOTE);
        if (frame != NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            frame->prefix_base = base;
            frame->saved_tight = saved_tight;
            frame->saved_levels = saved_levels;
        }
        return;
    }
    default:
        md_push(ctx, node, MD_WALK_BLOCK, MD_LEAVE_NONE);
        return;
    }
}

/* Close a heading: a setext one underlines its text with a run of '=' (h1) or '-'
   (h2) as wide as the text; an ATX one closes with its '#' run or escapes a trailing
   one that would read as a closing sequence. */
static void md_leave_heading(md_ctx *ctx, md_frame *frame) {
    ctx->in_heading = frame->heading.outer_in_heading;
    Py_ssize_t mark = frame->heading.mark;
    int level = frame->heading.level;
    if (frame->leave == MD_LEAVE_SETEXT) {
        Py_ssize_t width = ctx->out.len - mark;
        if (width == 0) {
            sbuf_puts(&ctx->out, level == 1 ? "#" : "##");
            ctx->line_has_content = 1;
            return;
        }
        if (md_line_opens_html(ctx)) {
            return; /* the underline would only be one more line of the HTML block the text opens */
        }
        md_newline(ctx);
        Py_UCS4 rule = level == 1 ? '=' : '-';
        for (Py_ssize_t index = 0; index < width; index++) {
            sbuf_putc(&ctx->out, rule);
        }
        ctx->line_has_content = 1;
        return;
    }
    ctx->no_wrap--;
    if (ctx->opt->heading_style == TH_MD_HEADING_ATX_CLOSED) {
        sbuf_putc(&ctx->out, ' ');
        for (int index = 0; index < level; index++) {
            sbuf_putc(&ctx->out, '#');
        }
        return;
    }
    /* a trailing `#` run after a space reads as the optional closing sequence and
       vanishes; escaping its first `#` keeps it text. The run is all `#`, so the
       backslash overwrites its head and one more `#` restores its length. */
    Py_ssize_t run = ctx->out.len;
    while (run > mark && ctx->out.data[run - 1] == '#') {
        run--;
    }
    if (ctx->escape_prose && run < ctx->out.len && (run == mark || ctx->out.data[run - 1] == ' ')) {
        ctx->out.data[run] = '\\';
        sbuf_putc(&ctx->out, '#');
        md_forget_label_walks(ctx);
    }
}

static void md_leave(md_ctx *ctx) {
    md_frame *frame = &ctx->frames[--ctx->frame_count];
    if (frame->leave == MD_LEAVE_NONE && frame->prefix_base < 0) {
        return;
    }
    switch (frame->leave) {
    case MD_LEAVE_WRAP: {
        if (frame->marker >= 0) { /* GCOVR_EXCL_BR_LINE: -1 only on an allocation failure */
            md_settle_run(ctx, frame->marker, frame->node);
        }
        const char *close = md_pop_marker(ctx, frame->marker);
        if (close != NULL) {
            md_put_close(ctx, close);
        }
        break;
    }
    case MD_LEAVE_QUOTE:
        if (ctx->block_ended && ctx->opt->quote_close[0] != '\0') {
            /* after an inner block the mark opens the next one, since on that block's last line it would spoil
               a closing fence; only then, because a space owed after inline content belongs outside the mark */
            md_before_visible(ctx);
        }
        md_puts8(&ctx->out, ctx->opt->quote_close);
        break;
    case MD_LEAVE_LINK:
        md_leave_link(ctx, frame);
        break;
    case MD_LEAVE_RAW_LINK:
        sbuf_puts(&ctx->out, "</a>");
        ctx->line_has_content = 1;
        ctx->inline_only--;
        break;
    case MD_LEAVE_NO_WRAP:
        ctx->no_wrap--;
        break;
    case MD_LEAVE_GOOGLE:
        md_leave_google(ctx, frame);
        break;
    case MD_LEAVE_SETEXT:
    case MD_LEAVE_ATX:
        md_leave_heading(ctx, frame);
        break;
    case MD_LEAVE_ITEM:
        md_settle_item_line(ctx, MD_ITEM_END);
        if (!ctx->opt->wrap_list_items) {
            ctx->no_wrap--;
        }
        break;
    case MD_LEAVE_LIST:
        md_leave_list(ctx, frame);
        break;
    case MD_LEAVE_CONVERT:
        md_leave_converter(ctx, frame);
        break;
    case MD_LEAVE_CELL:
        md_leave_cell(ctx, frame->table);
        break;
    case MD_LEAVE_TABLE:
        md_leave_table(ctx, frame->table);
        break;
    case MD_LEAVE_BLOCK_END:
        ctx->block_ended = 1;
        break;
    case MD_LEAVE_CELL_QUOTE:
        ctx->cell_quote_base = -1;
        ctx->space_pending = 1;
        break;
    case MD_LEAVE_SPACE:
        md_cell_quote_boundary(ctx);
        ctx->space_pending = 1;
        break;
    case MD_LEAVE_BLOCKQUOTE:
        /* a leading quote writes its marker only with its first block; CommonMark
           reads a lone ">" as an empty quote, so keep one when no block came */
        if (!ctx->started) {
            ctx->started = 1;
            md_write_blank_prefix(ctx);
            ctx->pending_loose = 1;
        }
        break;
    default:
        break;
    }
    if (frame->prefix_base >= 0) {
        ctx->tight = frame->saved_tight;
        ctx->indent_levels = frame->saved_levels;
        ctx->prefix.len = frame->prefix_base;
        /* a list item or block quote defers its marker line's break for the first
           block to ride; an empty one emits no such block, so the pending break has
           to be released here or the next block attaches to the marker */
        ctx->suppress_break = 0;
        ctx->item_marker = 0;
    }
}

/* Render the pushed frames to completion. Each step renders the next child of the
   innermost frame, which may push frames of its own, so the C stack stays flat at any
   nesting depth. The next child is read only once the previous one is done, as a
   recursive walk would, so a converter that edits the tree sees the same walk. */
static void md_run(md_ctx *ctx) {
    while (ctx->frame_count > 0 && !ctx->failed) {
        if (ctx->tree->failed || ctx->out.failed) { /* GCOVR_EXCL_BR_LINE: OOM */
            break;                                  /* GCOVR_EXCL_LINE: allocation failure */
        }
        md_frame *frame = &ctx->frames[ctx->frame_count - 1];
        th_node *child = NULL;
        if (frame->walk == MD_WALK_TABLE) {
            if (md_table_step(ctx, frame)) {
                continue;
            }
        } else if (frame->walk != MD_WALK_NONE) {
            child = frame->child == NULL ? frame->node->first_child : frame->child->next_sibling;
            /* text lays out without running Python or pushing a frame, so a run of it renders in place */
            if (frame->walk == MD_WALK_INLINE) {
                for (; child != NULL && child->type == TH_NODE_TEXT && !ctx->tree->failed; /* GCOVR_EXCL_BR_LINE: OOM */
                     child = child->next_sibling) {
                    md_emit_text(ctx, child, need_text(ctx->tree, child), child->text_len);
                }
            } else if (frame->walk == MD_WALK_BLOCK) {
                for (; child != NULL && child->type == TH_NODE_TEXT && !ctx->tree->failed; /* GCOVR_EXCL_BR_LINE: OOM */
                     child = child->next_sibling) {
                    md_block_child(ctx, child, &frame->in_run);
                }
            }
        }
        if (ctx->tree->failed) { /* GCOVR_EXCL_BR_LINE: lazy text OOM */
            break;               /* GCOVR_EXCL_LINE: allocation failure */
        }
        if (child == NULL) {
            md_leave(ctx);
            continue;
        }
        frame->child = child;
        switch (frame->walk) {
        case MD_WALK_INLINE:
            md_render_inline(ctx, child);
            break;
        case MD_WALK_BLOCK:
            md_block_child(ctx, child, &frame->in_run);
            break;
        case MD_WALK_LIST:
            md_list_child(ctx, ctx->frame_count - 1, child);
            break;
        case MD_WALK_WRAPPER:
            md_list_child(ctx, frame->owner, child);
            break;
        default:
            md_cell_flat_child(ctx, frame->flat.owner, child);
            break;
        }
    }
}

/* Append the collected reference definitions ("[n]: url \"title\"") after the
   body, one per line, when link_style is reference. */
static void md_flush_references(md_ctx *ctx) {
    if (ctx->ref_count == 0) {
        return;
    }
    sbuf_puts(&ctx->out, "\n\n");
    for (Py_ssize_t index = 0; index < ctx->ref_count; index++) {
        if (index > 0) {
            sbuf_putc(&ctx->out, '\n');
        }
        sbuf_putc(&ctx->out, '[');
        md_put_decimal(&ctx->out, index + 1);
        sbuf_puts(&ctx->out, "]: ");
        md_emit_url(ctx, "", ctx->refs[index].url, ctx->refs[index].url_len);
        if (ctx->refs[index].title != NULL) {
            sbuf_puts(&ctx->out, " \"");
            md_emit_title(ctx, ctx->refs[index].title, ctx->refs[index].title_len);
            sbuf_putc(&ctx->out, '"');
        }
    }
}

static int md_inherited_whitespace(md_ctx *ctx, th_node *node) {
    for (th_node *parent = node->parent; parent != NULL; parent = parent->parent) {
        if (parent->type == TH_NODE_ELEMENT) {
            int mode = md_css_whitespace(ctx, parent, -1);
            if (mode >= 0) {
                return mode;
            }
            if (parent->atom == TH_TAG_PRE) {
                return TH_WS_PRESERVE;
            }
        }
    }
    return TH_WS_NORMAL;
}

Py_UCS4 *th_node_markdown(th_tree *tree, th_node *node, const md_opts *opt, void **ordinals, Py_ssize_t *out_len) {
    md_frame inline_frames[MD_INLINE_FRAMES];
    md_marker inline_markers[MD_INLINE_MARKERS];
    md_ctx ctx = {0};
    ctx.tree = tree;
    ctx.opt = opt;
    ctx.ordinals = ordinals;
    ctx.frames = ctx.inline_frames = inline_frames;
    ctx.frame_cap = MD_INLINE_FRAMES;
    ctx.markers = ctx.inline_markers = inline_markers;
    ctx.marker_cap = MD_INLINE_MARKERS;
    ctx.cell_quote_base = -1;
    ctx.break_end = -1;
    ctx.table_end = -1;
    ctx.html_head = -1;
    ctx.result_end = -1;
    ctx.open_link = MD_NO_LINK;
    ctx.fence_end = -1;
    ctx.para_start = 1;
    ctx.label.start = -1;
    ctx.code_walk.from = -1;
    ctx.link_walk.from = -1;
    ctx.tag_line = -1;
    ctx.code_end = -1;
    ctx.fence_tail = -1;
    ctx.held_to = -1;
    ctx.fence_read_to = -1;
    ctx.scan.at = -1;
    /* a few short targets repeat in clones before any rendered text funds the budget */
    ctx.clone_budget = TH_CLONE_ALLOWANCE;
    /* Let a few deep runs reopen in full before source text has to fund them. */
    ctx.tags_left = 256;
    /* The first tables may align on this allowance before any cells have funded padding. */
    ctx.padding_left = 256;
    ctx.raw_emphasis = opt->keep_emphasis && md_needs_raw_emphasis(tree, node);
    /* mode="none" leaves prose as written apart from the asterisk and underscore
       choices, keeping only the cell pipe escape a pipe table cannot do without */
    ctx.escape_prose = opt->escape_mode != TH_MD_ESCAPE_NONE;
    ctx.escape_mask = (ctx.escape_prose ? MD_CH_ESCAPE : 0) | (opt->escape_asterisks ? MD_CH_ASTERISK : 0) |
                      (opt->escape_underscores ? MD_CH_UNDERSCORE : 0) |
                      (opt->escape_mode == TH_MD_ESCAPE_ALL ? MD_CH_ALL : 0);
    ctx.run_stop = ctx.escape_mask | (ctx.escape_prose ? MD_CH_CONTEXT : 0) | MD_CH_SPACE;
    ctx.folded_space = opt->transliterate ? 0xA0 : 0x110000;
    sbuf_presize_for_root(&ctx.out, tree, node);
    if (node->type == TH_NODE_TEXT) {
        ctx.started = 1;
        ctx.line_has_content = 1;
        md_emit_text(&ctx, NULL, need_text(tree, node), node->text_len);
    } else if (md_apply_converter(&ctx, node) ||
               (node->type == TH_NODE_ELEMENT &&
                md_render_whitespace(&ctx, node, md_inherited_whitespace(&ctx, node)))) {
    } else if (node->type == TH_NODE_ELEMENT && node->ns == TH_NS_HTML && node->atom == TH_TAG_LI) {
        md_render_root_item(&ctx, node);
    } else if (is_md_block(node->ns == TH_NS_HTML ? node->atom : TH_TAG_UNKNOWN)) {
        md_render_block(&ctx, node);
    } else {
        md_push(&ctx, node, MD_WALK_BLOCK, MD_LEAVE_NONE);
    }
    md_run(&ctx);
    if (ctx.label.start >= 0) {
        md_settle_label(&ctx, MD_SETTLE_BLOCK);
    }
    while (ctx.frame_count > 0) {
        md_frame *frame = &ctx.frames[--ctx.frame_count];
        if (frame->leave == MD_LEAVE_CONVERT) {
            Py_DECREF(frame->convert->converter);
            Py_DECREF(frame->convert->tag);
            PyMem_Free(frame->convert->out.data);
            PyMem_Free(frame->convert->prefix.data);
            PyMem_Free(frame->convert->scan);
            PyMem_Free(frame->convert);
        } else if (frame->leave == MD_LEAVE_CELL) {
            PyMem_Free(frame->table->saved_out.data);
            PyMem_Free(frame->table->saved_prefix.data);
        } else if (frame->leave == MD_LEAVE_TABLE) {
            md_leave_table(&ctx, frame->table);
        }
    }
    if (!ctx.failed) {
        md_flush_references(&ctx);
    }
    if (ctx.frames != inline_frames) {
        PyMem_Free(ctx.frames);
    }
    if (ctx.markers != inline_markers) {
        PyMem_Free(ctx.markers);
    }
    /* the line prefix fails apart from the output buffer */
    ctx.out.failed |= ctx.prefix.failed | tree->failed;
    PyMem_Free(ctx.prefix.data);
    PyMem_Free(ctx.lt_held.data);
    PyMem_Free(ctx.refs);
    PyMem_Free(ctx.code_spans);
    PyMem_Free(ctx.span_sources);
    PyMem_Free(ctx.origins);
    if (ctx.failed) {
        PyMem_Free(ctx.out.data);
        return NULL;
    }
    md_trim(&ctx.out, opt->document_strip);
    if (ctx.out.len > 0 && ctx.out.data[0] == 0xFEFF) {
        /* Some Markdown readers consume a leading BOM as an input signature. */
        sbuf_reserve(&ctx.out, 7);
        if (!ctx.out.failed) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            const Py_UCS4 reference[] = {'&', '#', '6', '5', '2', '7', '9', ';'};
            memmove(&ctx.out.data[8], &ctx.out.data[1], (size_t)(ctx.out.len - 1) * sizeof(Py_UCS4));
            memcpy(ctx.out.data, reference, sizeof(reference));
            ctx.out.len += 7;
        }
    }
    return sbuf_finish(&ctx.out, out_len);
}
