/* URL and email detection plus linkification.

   C snapshots eligible nodes, scans text runs, and applies completed rewrites.
   Python runs for configured callbacks. Detection uses the trigger-then-expand
   model from the Rust `linkify` crate, not a regex:
   scan for the few bytes that can begin a link (`:` for a scheme, `@` for an
   email, `.` for a bare domain), then expand left and right from the trigger to
   the link's bounds. A bare domain counts as a link only when its last label is
   a real TLD, matched case-insensitively against the generated tld_table.h, the
   same rule bleach used. Matches are returned as (start, end, kind) spans into
   the input; the scan never allocates per match. */

#include "clean/phone_binding.h"
#include "core/ascii.h"
#include "core/common.h"
#include "core/work_steps.h"
#include "dom/nodes.h"
#include "dom/tree.h"
#include "tokenizer/binding.h"
#include "url/url.h"

#include "data/tld_table.h"

#include <stdint.h>
#include <stdio.h>
#include <string.h>

#if defined(_MSC_VER)
#define TH_FORCEINLINE __forceinline
#elif defined(__GNUC__) || defined(__clang__)
#define TH_FORCEINLINE inline __attribute__((always_inline))
#else
#define TH_FORCEINLINE inline
#endif

enum th_link_kind {
    /* A bare domain (``example.com``): no scheme of its own, so the Python layer prefixes ``http://``. */
    TH_LINK_URL = 0,
    TH_LINK_EMAIL = 1,
    /* A registered scheme-less URL (``tel:+1``, ``bitcoin:1abc``): its opaque part carries the scheme. */
    TH_LINK_SCHEME = 2,
    /* A ``scheme://host`` URL: the scanner matched an explicit scheme, so the match is kept verbatim. Classifying it
       here spares the Python layer a per-match re.match against the scheme grammar. */
    TH_LINK_HAS_SCHEME = 3,
    /* A phone number the recognizer accepted: the href is its tel: URI, built from the digits it resolved. */
    TH_LINK_PHONE = 4,
    /* A written ``mailto:`` URI whose payload is an address: the span covers the scheme too, so the URI links as one
       anchor rather than a stranded ``mailto:`` beside one. */
    TH_LINK_MAILTO = 5,
};

/* A non-ASCII Unicode White_Space code point (the ASCII ones are c <= 0x20). UTS46
   domain-to-ASCII forbids these in host labels, and they end a URL in running text,
   so they bound a host or URL the way an ASCII space does; the zero-width format
   characters (ZWSP, BOM, word joiner) are not White_Space and stay in the URL. */
static inline int is_unicode_space(Py_UCS4 c) {
    return c == 0x85 || c == 0xA0 || c == 0x1680 || (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 ||
           c == 0x202F || c == 0x205F || c == 0x3000;
}

/* A host label character: ASCII alphanumeric, underscore (an RFC 3986 unreserved
   character, valid anywhere in a reg-name host, as in ``_dmarc``/``cdn_1``), or
   any non-ASCII code point that is not Unicode whitespace, so an internationalized
   domain stays in one piece (the IRI case) but an ``&nbsp;`` ends the host. */
static inline int is_label_char(Py_UCS4 c) {
    return is_ascii_alpha(c) || is_ascii_digit(c) || c == '_' || (c >= 0x80 && !is_unicode_space(c));
}

/* Email local-part atext, per the addr-spec dot-atom plus the characters real
   addresses use; non-ASCII is allowed for internationalized local parts. */
static inline int is_local_char(Py_UCS4 c) {
    switch (c) {
    case '!':
    case '#':
    case '$':
    case '%':
    case '&':
    case '\'':
    case '*':
    case '+':
    case '-':
    case '/':
    case '=':
    case '?':
    case '^':
    case '_':
    case '`':
    case '{':
    case '|':
    case '}':
    case '~':
        return 1;
    default:
        return is_ascii_alpha(c) || is_ascii_digit(c) || (c >= 0x80 && !is_unicode_space(c));
    }
}

/* A code point that can appear in the path/query/fragment tail of a URL. The
   exclusions are the WHATWG "forbidden host" and whitespace bytes plus the few
   that end a URL in running text; brackets and parens are handled by balancing,
   not exclusion, so a Wikipedia URL keeps its trailing ``)``. */
static inline int is_url_tail_char(Py_UCS4 c) {
    if (c <= 0x20 || c == 0x7F || is_unicode_space(c)) {
        return 0;
    }
    switch (c) {
    case '"':
    case '<':
    case '>':
    case '`':
    case '|':
        return 0;
    default:
        return 1;
    }
}

/* Read one code point of any storage width. */
#define READ(index) PyUnicode_READ(kind, data, index)

/* Does the label [start, end) appear in a caller-supplied tuple of lowercased
   names (the custom TLDs or scheme-less schemes)? The candidate is already lower,
   so only the input is folded; the compare reads both strings in place and never
   allocates. A NULL tuple (the default, scan-only path) matches nothing. */
static int tuple_has_label(PyObject *names, int kind, const void *data, Py_ssize_t start, Py_ssize_t end) {
    if (names == NULL) {
        return 0;
    }
    Py_ssize_t length = end - start;
    Py_ssize_t count = PyTuple_GET_SIZE(names);
    for (Py_ssize_t index = 0; index < count; index++) {
        PyObject *candidate = PyTuple_GET_ITEM(names, index);
        if (PyUnicode_GET_LENGTH(candidate) != length) {
            continue;
        }
        int candidate_kind = PyUnicode_KIND(candidate);
        const void *candidate_data = PyUnicode_DATA(candidate);
        int matched = 1;
        for (Py_ssize_t offset = 0; offset < length; offset++) {
            if (PyUnicode_READ(candidate_kind, candidate_data, offset) != lower_ascii(READ(start + offset))) {
                matched = 0;
                break;
            }
        }
        if (matched) {
            return 1;
        }
    }
    return 0;
}

/* Is the label [start, end) one of the internationalized TLDs written as its Unicode
   U-label (``рф``, ``中国``)? IANA lists only the punycode A-label, so the generated
   table carries the decoded spelling, sorted by code point, with an upper-case entry
   of its own wherever the script has case. Binary search, no allocation. */
static int is_known_unicode_tld(int kind, const void *data, Py_ssize_t start, Py_ssize_t end) {
    Py_ssize_t length = end - start;
    int low = 0;
    int high = th_tld_unicode_count;
    while (low < high) {
        int middle = low + (high - low) / 2;
        const th_tld_unicode_entry *entry = &th_tld_unicode[middle];
        Py_ssize_t compared = length < entry->len ? length : entry->len;
        int order = 0;
        for (Py_ssize_t offset = 0; offset < compared; offset++) {
            Py_UCS4 candidate = READ(start + offset);
            if (candidate != entry->points[offset]) {
                order = candidate < entry->points[offset] ? -1 : 1;
                break;
            }
        }
        if (order == 0 && length != entry->len) {
            order = length < entry->len ? -1 : 1;
        }
        if (order < 0) {
            high = middle;
        } else if (order > 0) {
            low = middle + 1;
        } else {
            return 1;
        }
    }
    return 0;
}

/* Is the label [start, end) a known TLD? Matched case-insensitively in the
   first-byte bucket of the generated table, which includes the xn-- punycode
   TLDs, so a real xn--p1ai matches and an invented xn--whatever does not. A
   caller's extra_tlds tuple extends the table with custom TLDs (e.g. an internal
   .corp); a custom TLD whose first byte is not ASCII a-z still matches there. */
static int is_known_tld(int kind, const void *data, Py_ssize_t start, Py_ssize_t end, PyObject *extra_tlds) {
    Py_ssize_t length = end - start;
    if (length < 2) {
        return 0;
    }
    Py_UCS4 first = lower_ascii(READ(start));
    if (first < 'a' || first > 'z') {
        return is_known_unicode_tld(kind, data, start, end) || tuple_has_label(extra_tlds, kind, data, start, end);
    }
    int low = th_tld_first[first];
    int high = th_tld_first[first + 1];
    while (low < high) {
        int middle = low + (high - low) / 2;
        Py_ssize_t compared = length < th_tld_table[middle].name_len ? length : th_tld_table[middle].name_len;
        int order = 0;
        for (Py_ssize_t offset = 0; offset < compared; offset++) {
            Py_UCS4 candidate = lower_ascii(READ(start + offset));
            Py_UCS4 table = (unsigned char)th_tld_table[middle].name[offset];
            if (candidate != table) {
                order = candidate < table ? -1 : 1;
                break;
            }
        }
        if (order == 0 && length != th_tld_table[middle].name_len) {
            order = length < th_tld_table[middle].name_len ? -1 : 1;
        }
        if (order < 0) {
            high = middle;
        } else if (order > 0) {
            low = middle + 1;
        } else {
            return 1;
        }
    }
    /* a U-label whose first code point is ASCII (the o-umlaut of vermoegensberater) misses the bucket above */
    return is_known_unicode_tld(kind, data, start, end) || tuple_has_label(extra_tlds, kind, data, start, end);
}

/* Does an underscore appear in the host's last two labels? A domain name may hold
   one but a host name may not, so ``_example.com`` is not a bare domain while the
   ``_dmarc.example.com`` of a DNS record still is -- the rule GFM's autolink
   literals use. Read backwards over the two labels once the host is known rather
   than per character, so the scan loop stays as tight as it was. */
static int host_name_underscored(int kind, const void *data, Py_ssize_t start, Py_ssize_t end) {
    for (Py_ssize_t pos = start; pos < end; pos++) {
        if (READ(pos) == '_') {
            return 1;
        }
    }
    return 0;
}

/* Scan a host of dot-separated labels starting at `start`, requiring at least
   one dot. With require_tld the final label must be a known TLD and its last two
   labels must be host-name shaped (the bare-domain rules); a scheme URL passes 0,
   so a numeric host like 1.2.3.4 is accepted. Returns the index past the host on
   success, or -1. Hyphens are allowed inside a label, not at its edges, and a
   trailing one is punctuation the host ends before. A non-NULL `tail` receives
   the start of the last two labels read, the ones the bare-domain rules judge. */
static Py_ssize_t scan_host(int kind, const void *data, Py_ssize_t start, Py_ssize_t len, int require_tld,
                            PyObject *extra_tlds, Py_ssize_t *tail) {
    Py_ssize_t pos = start;
    Py_ssize_t last_label_start = start;
    Py_ssize_t previous_label_start = start;
    Py_ssize_t host_end = start;
    int label_len = 0;
    int label_ended_with_hyphen = 0;
    int dots = 0;
    while (pos < len) {
        TH_WORK_STEP();
        Py_UCS4 c = READ(pos);
        if (is_label_char(c)) {
            label_len++;
            label_ended_with_hyphen = 0;
            pos++;
            host_end = pos;
        } else if (c == '-') {
            if (label_len == 0) {
                break;
            }
            label_ended_with_hyphen = 1;
            pos++;
        } else if (c == '.' && pos + 1 < len && is_label_char(READ(pos + 1))) {
            if (label_len == 0 || label_ended_with_hyphen) {
                break;
            }
            dots++;
            previous_label_start = last_label_start;
            last_label_start = pos + 1;
            label_len = 0;
            pos++;
        } else {
            break;
        }
    }
    if (tail != NULL) {
        *tail = previous_label_start;
    }
    /* A bare domain needs a dot to be told apart from an ordinary word; an authority written behind an explicit
       scheme does not, so `http://localhost:8000/` and `http://intranet/` are the links their authors wrote. */
    if (host_end == start || (require_tld && dots < 1)) {
        return -1;
    }
    if (require_tld && host_name_underscored(kind, data, previous_label_start, host_end)) {
        return -1;
    }
    if (require_tld && !is_known_tld(kind, data, last_label_start, host_end, extra_tlds)) {
        return -1;
    }
    return host_end;
}

/* Scan an RFC 3986 IP-literal host: ``[``, the hex digits, ``:`` and ``.`` of an
   IPv6 address, an optional ``%`` zone id, then ``]``. Returns the index past the
   ``]``, or -1. The address itself is not validated -- a link in prose is located,
   not resolved -- but the brackets bound it, so nothing else in the text is
   swallowed. */
static Py_ssize_t scan_ip_literal(int kind, const void *data, Py_ssize_t start, Py_ssize_t len) {
    Py_ssize_t pos = start + 1;
    int zone = 0;
    while (pos < len) {
        Py_UCS4 c = READ(pos);
        if (c == ']') {
            return pos > start + 1 ? pos + 1 : -1;
        }
        if (c == '%' && !zone) {
            zone = 1;
        } else if (!(zone ? is_label_char(c) : is_ascii_hexdigit(c) || c == ':' || c == '.')) {
            return -1;
        }
        pos++;
    }
    return -1;
}

/* Scan the host of a ``scheme://`` authority: an IP literal in brackets, else a
   run of labels with no bare-domain TLD rule to meet. */
static Py_ssize_t scan_authority_host(int kind, const void *data, Py_ssize_t start, Py_ssize_t len) {
    if (start < len && READ(start) == '[') {
        return scan_ip_literal(kind, data, start, len);
    }
    return scan_host(kind, data, start, len, 0, NULL, NULL);
}

/* Real URL tails nest brackets a handful deep. A walk that finds an unclosed opener keeps reading past the link it
   returns, so a run of links that each end in one re-reads every later link. The cap bounds how many walks re-read
   a byte. */
#define LINK_MAX_BRACKET_DEPTH 32

/* Consume a run of URL tail characters from `begin`, balancing brackets and
   trimming trailing punctuation so a link in prose keeps only what belongs to it.
   Returns the index of the last byte that can legally end the link. Shared by the
   scheme://host path tail and the opaque tail of a registered scheme-less URL. */
static Py_ssize_t scan_balanced(int kind, const void *data, Py_ssize_t begin, Py_ssize_t len) {
    Py_ssize_t pos = begin;
    Py_ssize_t end = begin;
    int round = 0;
    int square = 0;
    int curly = 0;
    while (pos < len) {
        TH_WORK_STEP();
        Py_UCS4 c = READ(pos);
        if (!is_url_tail_char(c)) {
            break;
        }
        /* Braces balance like parens and brackets, so a template path keeps its
           ``/{id}`` but a brace-scoped ``{http://...}`` drops the stray closer. */
        if (c == '(') {
            round++;
        } else if (c == ')') {
            if (round == 0) {
                break;
            }
            round--;
        } else if (c == '[') {
            square++;
        } else if (c == ']') {
            if (square == 0) {
                break;
            }
            square--;
        } else if (c == '{') {
            curly++;
        } else if (c == '}') {
            if (curly == 0) {
                break;
            }
            curly--;
        }
        if (round + square + curly > LINK_MAX_BRACKET_DEPTH) {
            break;
        }
        pos++;
        /* a closing bracket or a non-trailing-punctuation byte can end the link;
           trailing . , ! ? : ; and a lone ' (a single-quoted URL's closer) are
           valid inside it but never its last byte. '*' is an RFC 3986 sub-delim
           that bleach and linkify_it keep, so it ends a link. */
        if (round == 0 && square == 0 && curly == 0 && c != '.' && c != ',' && c != '!' && c != '?' && c != ':' &&
            c != ';' && c != '\'') {
            end = pos;
        }
    }
    return end;
}

/* Consume an optional ``:port`` and ``/``-or-``?``-led tail after the host,
   balancing brackets so a link in prose keeps only what belongs to it. Returns
   the index past the link. */
static Py_ssize_t scan_url_tail(int kind, const void *data, Py_ssize_t host_end, Py_ssize_t len) {
    Py_ssize_t pos = host_end;
    if (pos < len && READ(pos) == ':') {
        Py_ssize_t port = pos + 1;
        long value = 0;
        while (port < len && is_ascii_digit(READ(port))) {
            /* stop accumulating once the run is out of range, so a thousand digits cannot overflow the counter */
            value = value > 65535 ? value : value * 10 + (long)(READ(port) - '0');
            port++;
        }
        /* a port is at most 65535, so a larger run is not one: `example.com:500000` links the host alone */
        if (port > pos + 1 && value <= 65535) {
            pos = port;
        }
    }
    if (pos >= len || (READ(pos) != '/' && READ(pos) != '?' && READ(pos) != '#')) {
        return pos;
    }
    return scan_balanced(kind, data, pos, len);
}

/* True when the character before `start` blocks a link there: bleach's
   (?<![@.]) plus a word character, so an email's domain half and a mid-word run
   are not re-matched. */
static int blocked_on_left(int kind, const void *data, Py_ssize_t start) {
    if (start == 0) {
        return 0;
    }
    Py_UCS4 before = READ(start - 1);
    return before == '@' || before == '.' || is_label_char(before);
}

/* True when what sits left of `start` is URL syntax the scanner already declined, so
   the host there belongs to that URL and is not an independent bare domain: a scheme's
   ``:``, whatever slashes follow it (``https:x.com``, ``https:/x.com``, ``hppt://x.com``,
   ``http:////x.com``, ``path:to:file.pm``), or a run of three or more slashes
   (``///x.com``). Exactly ``//`` with no colon is a protocol-relative URL and still
   links. Hyphens the caller trimmed off the first label are stepped back over, so
   ``http://-example.com`` is seen for the declined scheme URL it is. */
static int after_url_syntax(int kind, const void *data, Py_ssize_t start) {
    Py_ssize_t pos = start;
    while (pos > 0 && READ(pos - 1) == '-') {
        pos--;
    }
    Py_ssize_t slash_end = pos;
    while (pos > 0 && READ(pos - 1) == '/') {
        pos--;
    }
    if (pos > 0 && READ(pos - 1) == ':') {
        return 1;
    }
    return slash_end - pos > 2;
}

/* Expand left from a scheme's ``:`` over the scheme characters; returns the
   scheme start if one of the autolinked schemes is present, else -1. */
static Py_ssize_t scan_scheme_start(int kind, const void *data, Py_ssize_t colon, Py_ssize_t start) {
    Py_ssize_t pos = colon;
    while (pos > start && th_scheme_char(READ(pos - 1))) {
        pos--;
    }
    if (pos == colon || !is_ascii_alpha(READ(pos))) {
        return -1;
    }
    return pos;
}

/* Try to match a scheme:// URL whose ``:`` is at `colon`. A non-NULL url_schemes
   tuple restricts the scheme to that lowercased allowlist (http/https/ftp plus any
   registered scheme), so a typo like ``hppt://`` or a ``javascript://`` payload is
   not linked; NULL keeps the permissive, any-scheme scan the raw binding exposes. */
static int match_url(int kind, const void *data, Py_ssize_t colon, Py_ssize_t start, Py_ssize_t len,
                     Py_ssize_t *out_start, Py_ssize_t *out_end, PyObject *url_schemes) {
    if (colon + 2 >= len || READ(colon + 1) != '/' || READ(colon + 2) != '/') {
        return 0;
    }
    Py_ssize_t scheme_start = scan_scheme_start(kind, data, colon, start);
    if (scheme_start < 0 || blocked_on_left(kind, data, scheme_start)) {
        return 0;
    }
    if (url_schemes != NULL && !tuple_has_label(url_schemes, kind, data, scheme_start, colon)) {
        return 0;
    }
    /* Most URLs have no userinfo, so scan the host directly and only hunt for a
       user[:password]@ prefix when that host fails or is followed by ':' or '@';
       the common case stays a single host scan. The last '@' before the path wins,
       so http://user:pass@host links the host, not the embedded email. */
    Py_ssize_t host_start = colon + 3;
    Py_ssize_t host_end = scan_authority_host(kind, data, host_start, len);
    if (host_end < 0 || (host_end < len && (READ(host_end) == ':' || READ(host_end) == '@'))) {
        Py_ssize_t userinfo_end = -1;
        for (Py_ssize_t scan = host_start; scan < len; scan++) {
            Py_UCS4 c = READ(scan);
            if (c == '@') {
                userinfo_end = scan;
            } else if (c == '/' || c == '?' || c == '#' || !is_url_tail_char(c)) {
                break;
            }
        }
        if (userinfo_end >= 0) {
            host_start = userinfo_end + 1;
            host_end = scan_authority_host(kind, data, host_start, len);
        }
    }
    if (host_end < 0) {
        return 0;
    }
    *out_start = scheme_start;
    *out_end = scan_url_tail(kind, data, host_end, len);
    return 1;
}

/* Where the bare-domain matcher's last refused host scan started, up to the last two labels of its run. A label in
   [from, until) would read the same run and be refused the same way, so it is refused without another scan. */
typedef struct {
    Py_ssize_t from;
    Py_ssize_t until;
} host_refusal;

/* Try to match a bare domain (no scheme) whose first label dot triggered it; the
   domain starts by expanding left over label characters from `dot`. */
static int match_domain(int kind, const void *data, Py_ssize_t dot, Py_ssize_t start, Py_ssize_t len,
                        Py_ssize_t *out_start, Py_ssize_t *out_end, PyObject *extra_tlds, host_refusal *refused) {
    Py_ssize_t pos = dot;
    while (pos > start) {
        Py_UCS4 before = READ(pos - 1);
        if (is_label_char(before) || before == '-') {
            pos--;
        } else {
            break;
        }
    }
    while (pos < dot && READ(pos) == '-') { /* a label cannot start with a hyphen, so drop any the sweep pulled in */
        pos++;
    }
    if (pos == dot || blocked_on_left(kind, data, pos) || after_url_syntax(kind, data, pos)) {
        return 0;
    }
    if (pos >= refused->from && pos < refused->until) {
        return 0;
    }
    Py_ssize_t tail;
    Py_ssize_t host_end = scan_host(kind, data, pos, len, 1, extra_tlds, &tail);
    if (host_end < 0) {
        refused->from = pos;
        refused->until = tail;
        return 0;
    }
    *out_start = pos;
    *out_end = scan_url_tail(kind, data, host_end, len);
    return 1;
}

/* Try to match an email whose ``@`` is at `at`; expand left over the local part
   and scan the domain to the right. */
static int match_email(int kind, const void *data, Py_ssize_t at, Py_ssize_t start, Py_ssize_t len,
                       Py_ssize_t *out_start, Py_ssize_t *out_end, PyObject *extra_tlds) {
    Py_ssize_t pos = at;
    while (pos > start) {
        Py_UCS4 before = READ(pos - 1);
        /* a dot joins the local part only between two local characters, never at its edge */
        if (is_local_char(before) || (before == '.' && pos - 1 > start && is_local_char(READ(pos - 2)))) {
            pos--;
        } else {
            break;
        }
    }
    if (pos == at || (pos > start && READ(pos - 1) == '@')) {
        return 0;
    }
    Py_ssize_t host_end = scan_host(kind, data, at + 1, len, 1, extra_tlds, NULL);
    if (host_end < 0) {
        return 0;
    }
    *out_start = pos;
    *out_end = host_end;
    return 1;
}

/* Try to match a registered scheme-less URL whose ``:`` is at `colon`: a scheme
   like ``tel`` or ``mailto`` that carries an opaque part with no ``//`` authority.
   The scheme left of the colon must be one of the caller's `schemes`; the opaque
   part is one run of URL tail characters, trimmed like a path. Returns the match
   start at the scheme and end past the opaque part. */
static int match_scheme_less(int kind, const void *data, Py_ssize_t colon, Py_ssize_t start, Py_ssize_t len,
                             Py_ssize_t *out_start, Py_ssize_t *out_end, PyObject *schemes) {
    Py_ssize_t scheme_start = scan_scheme_start(kind, data, colon, start);
    if (scheme_start < 0 || blocked_on_left(kind, data, scheme_start)) {
        return 0;
    }
    if (!tuple_has_label(schemes, kind, data, scheme_start, colon)) {
        return 0;
    }
    Py_ssize_t end = scan_balanced(kind, data, colon + 1, len);
    if (end <= colon + 1) {
        return 0;
    }
    *out_start = scheme_start;
    *out_end = end;
    return 1;
}

/* Does the scheme in [start, colon) equal the lowercase ASCII `name`? */
static int scheme_is(int kind, const void *data, Py_ssize_t start, Py_ssize_t colon, const char *name,
                     Py_ssize_t name_len) {
    if (colon - start != name_len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < name_len; index++) {
        if (lower_ascii(READ(start + index)) != (Py_UCS4)(unsigned char)name[index]) {
            return 0;
        }
    }
    return 1;
}

/* Try to match a written ``mailto:`` URI whose ``:`` is at `colon`: the scheme, then an
   address the email matcher accepts. The span covers the URI as written, the way GFM's
   protocol autolink does, so the whole URI becomes one anchor. */
static int match_mailto(int kind, const void *data, Py_ssize_t colon, Py_ssize_t start, Py_ssize_t len,
                        Py_ssize_t *out_start, Py_ssize_t *out_end, PyObject *extra_tlds) {
    Py_ssize_t scheme_start = scan_scheme_start(kind, data, colon, start);
    if (scheme_start < 0 || blocked_on_left(kind, data, scheme_start) ||
        !scheme_is(kind, data, scheme_start, colon, "mailto", 6)) {
        return 0;
    }
    Py_ssize_t at = colon + 1;
    while (at < len && READ(at) != '@') {
        if (!is_local_char(READ(at)) && READ(at) != '.') {
            return 0;
        }
        at++;
    }
    if (at >= len || !match_email(kind, data, at, colon + 1, len, out_start, out_end, extra_tlds) ||
        *out_start != colon + 1) {
        return 0;
    }
    *out_start = scheme_start;
    return 1;
}

/* The scan reads the text through one view: the code-point accessor the recognizer takes, the matcher policy,
   `resume`, the end of the last emitted span, which bounds every leftward expansion so a matcher never reads into a
   link already emitted, and `refused`, the labels the bare-domain matcher need not start a host scan from again. */
typedef struct {
    PyObject *text;
    int kind;
    const void *data;
    Py_ssize_t len;
    int parse_email;
    int bare_domains;
    PyObject *extra_tlds;
    PyObject *schemes;
    PyObject *url_schemes;
    const PhoneConfigObject *phone;
    /* With `unique`, the set of hrefs already reported, so a repeated address is answered once; NULL reports every
       match. The href is the identity, not the matched text, so a bare domain and its written-out scheme collapse. */
    PyObject *seen;
    Py_ssize_t resume;
    host_refusal refused;
} scan_view;

static uint32_t read_point(const void *text, size_t index) {
    const scan_view *view = text;
    return PyUnicode_READ(view->kind, view->data, (Py_ssize_t)index);
}

/* One trigger the phone path evaluated ahead of the scan; the scan reads it back instead of matching twice. */
typedef struct {
    Py_ssize_t pos;
    int found;
    Py_ssize_t start;
    Py_ssize_t end;
    enum th_link_kind link_kind;
    th_phone_match number;
} trigger_memo;

/* Plain prose holds none of the bytes that begin a link, so the scan skips one-byte text a block at a time and the
   per-character switch sees only the blocks that hold a `.`, `:`, `@` or, with phone detection on, a digit. */
#if !defined(TH_FORCE_SCALAR) && (defined(__aarch64__) || defined(_M_ARM64))

#include <arm_neon.h>

#define TRIGGER_BLOCK 16

static inline int block_has_trigger(const uint8_t *block, int digits) {
    uint8x16_t bytes = vld1q_u8(block);
    uint8x16_t hits = vorrq_u8(vorrq_u8(vceqq_u8(bytes, vdupq_n_u8('.')), vceqq_u8(bytes, vdupq_n_u8(':'))),
                               vceqq_u8(bytes, vdupq_n_u8('@')));
    if (digits) {
        hits = vorrq_u8(hits, vcleq_u8(vsubq_u8(bytes, vdupq_n_u8('0')), vdupq_n_u8(9)));
    }
    return vmaxvq_u8(hits) != 0;
}

#elif !defined(TH_FORCE_SCALAR) && (defined(__SSE2__) || defined(_M_X64))

#include <emmintrin.h>

#define TRIGGER_BLOCK 16

static inline int block_has_trigger(const uint8_t *block, int digits) {
    __m128i bytes = _mm_loadu_si128((const __m128i *)block);
    __m128i hits =
        _mm_or_si128(_mm_or_si128(_mm_cmpeq_epi8(bytes, _mm_set1_epi8('.')), _mm_cmpeq_epi8(bytes, _mm_set1_epi8(':'))),
                     _mm_cmpeq_epi8(bytes, _mm_set1_epi8('@')));
    if (digits) {
        /* a byte is a digit when its wrapping distance from '0' is at most 9, an unsigned max against 9 */
        __m128i distance = _mm_sub_epi8(bytes, _mm_set1_epi8('0'));
        hits = _mm_or_si128(hits, _mm_cmpeq_epi8(_mm_max_epu8(distance, _mm_set1_epi8(9)), _mm_set1_epi8(9)));
    }
    return _mm_movemask_epi8(hits) != 0;
}

#else

#define TRIGGER_BLOCK 8
#define TRIGGER_ONES 0x0101010101010101ULL
#define TRIGGER_HIGHS 0x8080808080808080ULL

static inline uint64_t word_has_byte(uint64_t word, uint8_t byte) {
    uint64_t lanes = word ^ (TRIGGER_ONES * byte);
    return (lanes - TRIGGER_ONES) & ~lanes & TRIGGER_HIGHS;
}

/* Any lane strictly between low and high (Anderson's hasbetween): the digits are the lanes between '/' and ':'. */
static inline uint64_t word_has_between(uint64_t word, uint8_t low, uint8_t high) {
    uint64_t sevens = TRIGGER_ONES * 127;
    return (TRIGGER_ONES * (127 + high) - (word & sevens)) & ~word & ((word & sevens) + TRIGGER_ONES * (127 - low)) &
           TRIGGER_HIGHS;
}

static inline int block_has_trigger(const uint8_t *block, int digits) {
    uint64_t word;
    memcpy(&word, block, sizeof(word));
    uint64_t hits = word_has_byte(word, '.') | word_has_byte(word, ':') | word_has_byte(word, '@');
    if (digits) {
        hits |= word_has_between(word, '/', ':');
    }
    return hits != 0;
}

#endif

static Py_ssize_t skip_plain(const uint8_t *bytes, Py_ssize_t pos, Py_ssize_t len, int digits) {
    while (pos + TRIGGER_BLOCK <= len && !block_has_trigger(bytes + pos, digits)) {
        pos += TRIGGER_BLOCK;
    }
    return pos;
}

static Py_ssize_t skip_ucs2(const Py_UCS2 *points, Py_ssize_t pos, Py_ssize_t len) {
    while (pos < len && points[pos] != ':' && points[pos] != '@' && points[pos] != '.') {
        pos++;
    }
    return pos;
}

static Py_ssize_t skip_ucs4(const Py_UCS4 *points, Py_ssize_t pos, Py_ssize_t len) {
    while (pos < len && points[pos] != ':' && points[pos] != '@' && points[pos] != '.') {
        pos++;
    }
    return pos;
}

/* With phone detection on, th_phone_parse refuses a tel: payload over TH_PHONE_MAX_PARSE_CHARS, so the walk stops one
   past that limit: otherwise each tel: in a run walks to the end of the run. */
static TH_FORCEINLINE Py_ssize_t scheme_less_len(const scan_view *scan, Py_ssize_t colon) {
    if (scan->phone == NULL) {
        return scan->len;
    }
    Py_ssize_t bound = colon + 1 + TH_PHONE_MAX_PARSE_CHARS + 1;
    if (bound >= scan->len) {
        return scan->len;
    }
    Py_ssize_t scheme_start = scan_scheme_start(scan->kind, scan->data, colon, scan->resume);
    if (scheme_start < 0 || !scheme_is(scan->kind, scan->data, scheme_start, colon, "tel", 3)) {
        return scan->len;
    }
    return bound;
}

static TH_FORCEINLINE int match_trigger(scan_view *scan, Py_UCS4 c, Py_ssize_t pos, Py_ssize_t *start, Py_ssize_t *end,
                                        enum th_link_kind *link_kind, th_phone_match *number) {
    int kind = scan->kind;
    const void *data = scan->data;
    if (c == ':') {
        if (match_url(kind, data, pos, scan->resume, scan->len, start, end, scan->url_schemes)) {
            *link_kind = TH_LINK_HAS_SCHEME; /* a scheme://host URL carries its own scheme, kept verbatim */
            return 1;
        }
        if (scan->parse_email && match_mailto(kind, data, pos, scan->resume, scan->len, start, end, scan->extra_tlds)) {
            *link_kind = TH_LINK_MAILTO;
            return 1;
        }
        *link_kind = TH_LINK_SCHEME;
        if (scan->schemes == NULL ||
            !match_scheme_less(kind, data, pos, scan->resume, scheme_less_len(scan, pos), start, end, scan->schemes)) {
            return 0;
        }
        /* a written tel: URI links only when its payload reads as a number, so `tel:not-a-number` stays text */
        if (scan->phone == NULL || !scheme_is(kind, data, *start, pos, "tel", 3)) {
            return 1;
        }
        /* a written tel: URI is a phone link once its payload reads as a number: the href comes from that number,
           the way every other phone link's does, and the span carries it */
        if (!th_phone_parse(read_point, scan, (size_t)pos + 1, (size_t)*end, &scan->phone->config, number)) {
            return 0;
        }
        *link_kind = TH_LINK_PHONE;
        return 1;
    }
    if (c == '@') {
        *link_kind = TH_LINK_EMAIL;
        return scan->parse_email && match_email(kind, data, pos, scan->resume, scan->len, start, end, scan->extra_tlds);
    }
    *link_kind = TH_LINK_URL;
    return scan->bare_domains &&
           match_domain(kind, data, pos, scan->resume, scan->len, start, end, scan->extra_tlds, &scan->refused);
}

static inline int match_trigger_wide(scan_view *scan, Py_UCS4 point, Py_ssize_t pos, Py_ssize_t *start, Py_ssize_t *end,
                                     enum th_link_kind *link_kind) {
    if (point == ':') {
        if (match_url(scan->kind, scan->data, pos, scan->resume, scan->len, start, end, scan->url_schemes)) {
            *link_kind = TH_LINK_HAS_SCHEME;
            return 1;
        }
        if (scan->parse_email &&
            match_mailto(scan->kind, scan->data, pos, scan->resume, scan->len, start, end, scan->extra_tlds)) {
            *link_kind = TH_LINK_MAILTO;
            return 1;
        }
        *link_kind = TH_LINK_SCHEME;
        return scan->schemes != NULL &&
               match_scheme_less(scan->kind, scan->data, pos, scan->resume, scan->len, start, end, scan->schemes);
    }
    if (point == '@') {
        *link_kind = TH_LINK_EMAIL;
        return scan->parse_email &&
               match_email(scan->kind, scan->data, pos, scan->resume, scan->len, start, end, scan->extra_tlds);
    }
    *link_kind = TH_LINK_URL;
    return scan->bare_domains && match_domain(scan->kind, scan->data, pos, scan->resume, scan->len, start, end,
                                              scan->extra_tlds, &scan->refused);
}

/* Does a domain the `.` arm would link overlap the number just recognized? It keeps winning, so `1password.com` is
   what it was before phone detection was on. A `.` is the only trigger a number can hold or end on: `:` and `@` are
   not punctuation a run allows, and a number touching `@` was rejected with its neighbors. A domain found from a
   dot inside or right after the number includes the number's digits, so finding one is overlapping. The trigger that
   decided it is memoized for the scan to read back. */
static int token_overlaps(scan_view *scan, Py_ssize_t start, Py_ssize_t end, trigger_memo *memo) {
    Py_ssize_t probe_end = end < scan->len ? end + 1 : end;
    for (Py_ssize_t probe = start; probe < probe_end; probe++) {
        if (PyUnicode_READ(scan->kind, scan->data, probe) != '.') {
            continue;
        }
        memo->pos = probe;
        memo->link_kind = TH_LINK_URL;
        memo->found = scan->bare_domains && match_domain(scan->kind, scan->data, probe, scan->resume, scan->len,
                                                         &memo->start, &memo->end, scan->extra_tlds, &scan->refused);
        if (memo->found) {
            return 1;
        }
    }
    return 0;
}

/* The tel: URI of a recognized number, RFC 3966: the global number when it fits E.164's fifteen digits, else the
   local number with its calling code as the phone-context; `;ext=` comes first among the parameters, as the RFC
   orders them. */
static PyObject *phone_url(const th_phone_match *number) {
    char buffer[4 + 1 + 3 + TH_PHONE_NSN_CAPACITY + 5 + TH_PHONE_MAX_EXTENSION + 15 + 1 + 3 + 1];
    char code[4];
    int code_len = snprintf(code, sizeof(code), "%u", (unsigned)number->country_code);
    int global = code_len + number->nsn_len <= 15;
    int written = snprintf(buffer, sizeof(buffer), "tel:%s%s%.*s", global ? "+" : "", global ? code : "",
                           (int)number->nsn_len, number->nsn);
    if (number->ext_len) {
        written += snprintf(buffer + written, sizeof(buffer) - (size_t)written, ";ext=%.*s", (int)number->ext_len,
                            number->ext);
    }
    if (!global) {
        written += snprintf(buffer + written, sizeof(buffer) - (size_t)written, ";phone-context=+%s", code);
    }
    return PyUnicode_FromStringAndSize(buffer, written);
}

static PyObject *matched_url(PyObject *text, Py_ssize_t start, Py_ssize_t end, enum th_link_kind link_kind) {
    PyObject *matched = PyUnicode_Substring(text, start, end);
    /* GCOVR_EXCL_BR_START: substring allocation cannot be forced */
    /* every other kind wrote its own scheme, so the match is already the href */
    if (matched == NULL || (link_kind != TH_LINK_URL && link_kind != TH_LINK_EMAIL)) {
        return matched;
    }
    /* GCOVR_EXCL_BR_STOP */
    PyObject *prefix = PyUnicode_FromString(link_kind == TH_LINK_EMAIL ? "mailto:" : "http://");
    /* GCOVR_EXCL_BR_START: prefix/concatenation allocation cannot be forced */
    PyObject *url = prefix == NULL ? NULL : PyUnicode_Concat(prefix, matched);
    /* GCOVR_EXCL_BR_STOP */
    Py_XDECREF(prefix);
    Py_DECREF(matched);
    return url;
}

static int append_span(PyObject *spans, const scan_view *scan, Py_ssize_t start, Py_ssize_t end,
                       enum th_link_kind link_kind, const PhoneConfigObject *phone, const th_phone_match *number) {
    PyObject *phone_object = Py_NewRef(Py_None);
    if (link_kind == TH_LINK_PHONE) {
        Py_SETREF(phone_object, turbohtml_phone_number_new(phone, number));
        if (phone_object == NULL) {
            return -1;
        }
    }
    PyObject *url = link_kind == TH_LINK_PHONE ? phone_url(number) : matched_url(scan->text, start, end, link_kind);
    if (url == NULL) {           /* GCOVR_EXCL_BR_LINE: href allocation cannot be forced to fail */
        Py_DECREF(phone_object); /* GCOVR_EXCL_LINE */
        return -1;               /* GCOVR_EXCL_LINE */
    }
    if (scan->seen != NULL) {
        Py_ssize_t known = PySet_GET_SIZE(scan->seen);
        int added = PySet_Add(scan->seen, url);
        if (added < 0 || PySet_GET_SIZE(scan->seen) == known) { /* GCOVR_EXCL_BR_LINE: insertion cannot be forced */
            Py_DECREF(url);
            Py_DECREF(phone_object);
            return added; /* an href already reported answers 0, a failed insertion -1 */
        }
    }
    /* the scanner decides what an address is, so the span carries that answer rather than a code to re-read */
    PyObject *is_email = link_kind == TH_LINK_EMAIL || link_kind == TH_LINK_MAILTO ? Py_True : Py_False;
    /* GCOVR_EXCL_BR_START: tuple allocation cannot be forced */
    PyObject *span = Py_BuildValue("(nniOOO)", start, end, (int)link_kind, url, phone_object, is_email);
    Py_DECREF(url);
    Py_DECREF(phone_object);
    if (span == NULL) {
        return -1; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    int rc = PyList_Append(spans, span);
    Py_DECREF(span);
    return rc; /* GCOVR_EXCL_BR_LINE: PyList_Append only fails on allocation failure */
}

static int record_match(PyObject *spans, scan_view *scan, Py_ssize_t start, Py_ssize_t end, enum th_link_kind link_kind,
                        const th_phone_match *number, Py_ssize_t *pos) {
    if (spans == NULL) {
        return 1;
    }
    if (append_span(spans, scan, start, end, link_kind, scan->phone, number) < 0) {
        return -1;
    }
    *pos = end;
    scan->resume = end;
    return 0;
}

static int scan_matches_wide(PyObject *text, int parse_email, int bare_domains, PyObject *extra_tlds, PyObject *schemes,
                             PyObject *url_schemes, PyObject *seen, PyObject *spans) {
    scan_view view = {
        .text = text,
        .kind = PyUnicode_KIND(text),
        .data = PyUnicode_DATA(text),
        .len = PyUnicode_GET_LENGTH(text),
        .parse_email = parse_email,
        .bare_domains = bare_domains,
        .extra_tlds = extra_tlds,
        .schemes = schemes,
        .url_schemes = url_schemes,
        .phone = NULL,
        .seen = seen,
        .resume = 0,
        .refused = {0, 0},
    };
    scan_view *scan = &view;
    Py_ssize_t pos = 0;
    while (pos < scan->len) {
        pos = scan->kind == PyUnicode_2BYTE_KIND ? skip_ucs2(scan->data, pos, scan->len)
                                                 : skip_ucs4(scan->data, pos, scan->len);
        if (pos >= scan->len) {
            break;
        }
        Py_UCS4 point = PyUnicode_READ(scan->kind, scan->data, pos);
        Py_ssize_t match_start = 0;
        Py_ssize_t match_end = 0;
        enum th_link_kind link_kind;
        if (match_trigger_wide(scan, point, pos, &match_start, &match_end, &link_kind)) {
            int status = record_match(spans, scan, match_start, match_end, link_kind, NULL, &pos);
            if (status != 0) {
                return status;
            }
        } else {
            pos++;
        }
    }
    return 0;
}

/* Scan one text run for links; with `spans` NULL, stop at the first (the presence test builds nothing). `resume`
   is the end of the last emitted span; `phone_retry` is where the recognizer said the next digit may start a probe,
   so a run it rejected is not probed again from each of its digits, while `.`, `@` and `:` inside it still reach
   their own arms. */
static int scan_matches(PyObject *text, int parse_email, int bare_domains, PyObject *extra_tlds, PyObject *schemes,
                        PyObject *url_schemes, const PhoneConfigObject *phone, PyObject *seen, PyObject *spans) {
    scan_view scan = {
        .text = text,
        .kind = PyUnicode_KIND(text),
        .data = PyUnicode_DATA(text),
        .len = PyUnicode_GET_LENGTH(text),
        .parse_email = parse_email,
        .bare_domains = bare_domains,
        .extra_tlds = extra_tlds,
        .schemes = schemes,
        .url_schemes = url_schemes,
        .phone = phone,
        .seen = seen,
        .resume = 0,
        .refused = {0, 0},
    };
    trigger_memo memo = {.pos = -1, .link_kind = TH_LINK_URL};
    Py_ssize_t pos = 0;
    Py_ssize_t checked_until = 0;
    Py_ssize_t phone_retry = 0;
    while (pos < scan.len) {
        if (scan.kind == PyUnicode_1BYTE_KIND && pos >= checked_until) {
            pos = skip_plain(scan.data, pos, scan.len, phone != NULL);
            checked_until = pos + TRIGGER_BLOCK;
            if (pos >= scan.len) {
                break;
            }
        }
        Py_UCS4 c = PyUnicode_READ(scan.kind, scan.data, pos);
        Py_ssize_t match_start = 0;
        Py_ssize_t match_end = 0;
        enum th_link_kind link_kind = TH_LINK_URL;
        int found = 0;
        th_phone_match number;
        if (c == ':' || c == '@' || c == '.') {
            if (memo.pos == pos) {
                found = memo.found;
                match_start = memo.start;
                match_end = memo.end;
                link_kind = memo.link_kind;
            } else {
                found = match_trigger(&scan, c, pos, &match_start, &match_end, &link_kind, &number);
            }
        } else if (phone != NULL && pos >= phone_retry &&
                   (scan.kind == PyUnicode_1BYTE_KIND ? is_ascii_digit(c) : th_phone_digit_value(c) >= 0)) {
            size_t retry;
            found = th_phone_find(read_point, &scan, (size_t)scan.len, (size_t)scan.resume, (size_t)pos, &phone->config,
                                  &number, &retry);
            phone_retry = (Py_ssize_t)retry;
            if (found) {
                match_start = (Py_ssize_t)number.start;
                match_end = (Py_ssize_t)number.end;
                link_kind = TH_LINK_PHONE;
                if (token_overlaps(&scan, match_start, match_end, &memo)) {
                    found = 0;
                    phone_retry = match_end;
                }
            }
        }
        if (found) {
            int status = record_match(spans, &scan, match_start, match_end, link_kind, &number, &pos);
            if (status != 0) {
                return status;
            }
        } else {
            pos++;
        }
    }
    return 0;
}

static PyObject *collect_matches(PyObject *text, int parse_email, int bare_domains, PyObject *extra_tlds,
                                 PyObject *schemes, PyObject *url_schemes, const PhoneConfigObject *phone, int unique) {
    PyObject *spans = PyList_New(0);
    PyObject *seen = unique ? PySet_New(NULL) : NULL;
    /* GCOVR_EXCL_BR_START: allocation failure cannot be forced from a test */
    if (spans == NULL || (unique && seen == NULL)) {
        Py_XDECREF(spans); /* GCOVR_EXCL_LINE */
        Py_XDECREF(seen);  /* GCOVR_EXCL_LINE */
        return NULL;       /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    int scan_status =
        phone == NULL && PyUnicode_KIND(text) != PyUnicode_1BYTE_KIND
            ? scan_matches_wide(text, parse_email, bare_domains, extra_tlds, schemes, url_schemes, seen, spans)
            : scan_matches(text, parse_email, bare_domains, extra_tlds, schemes, url_schemes, phone, seen, spans);
    Py_XDECREF(seen);
    if (scan_status < 0) {
        Py_DECREF(spans);
        return NULL;
    }
    return spans;
}

/* The phone argument of the scanner bindings: None, or a _PhoneConfig of this module. */
static int phone_config_arg(PyObject *module, PyObject *object, const PhoneConfigObject **phone) {
    if (object == Py_None) {
        *phone = NULL;
        return 0;
    }
    if (!turbohtml_phone_config_check(module, object)) {
        PyErr_SetString(PyExc_TypeError, "phones must be a _PhoneConfig or None");
        return -1;
    }
    *phone = (const PhoneConfigObject *)object;
    return 0;
}

static int candidate_is_web(PyObject *url) {
    static const char scheme[] = "https";
    Py_ssize_t length = PyUnicode_GET_LENGTH(url);
    int kind = PyUnicode_KIND(url);
    const void *data = PyUnicode_DATA(url);
    Py_ssize_t pos = 0;
    while (pos < length && READ(pos) <= ' ') {
        pos++;
    }
    int slash = 0;
    Py_ssize_t matched = 0;
    for (; pos < length; pos++) {
        Py_UCS4 ch = READ(pos);
        if (ch == '\t' || ch == '\n' || ch == '\r') {
            continue;
        }
        if (slash) {
            return ch == '/' || ch == '\\';
        }
        if (matched == 0 && (ch == '/' || ch == '\\')) {
            slash = 1;
        } else if (ch == ':') {
            return matched >= 4;
        } else if (matched == 5 || lower_ascii(ch) != (Py_UCS4)scheme[matched]) {
            return 0;
        } else {
            matched++;
        }
    }
    return 0;
}

/* The `url` and `attrs` of a LinkCandidate as new references, or -1 with the error set. */
static int candidate_parts(PyObject *link, const char *name, PyObject **url, PyObject **attrs) {
    *url = PyObject_GetAttrString(link, "url");
    *attrs = *url == NULL ? NULL : PyObject_GetAttrString(link, "attrs");
    if (*attrs != NULL && PyUnicode_Check(*url) && PyDict_Check(*attrs)) {
        return 0;
    }
    PyErr_Clear();
    PyErr_Format(PyExc_TypeError, "%s expects a LinkCandidate", name);
    Py_XDECREF(*url);
    Py_XDECREF(*attrs);
    return -1;
}

/* Put `value` on the candidate's attribute `name`, owning nothing on return. */
static int candidate_set(PyObject *attrs, const char *name, PyObject *value) {
    if (value == NULL) { /* GCOVR_EXCL_BR_LINE: string allocation cannot be forced to fail */
        return -1;       /* GCOVR_EXCL_LINE */
    }
    int status = PyDict_SetItemString(attrs, name, value);
    Py_DECREF(value);
    return status; /* GCOVR_EXCL_BR_LINE: dict insertion only fails on allocation failure */
}

/* Add rel="nofollow" to attrs when url is a web link. */
static int nofollow_attrs(PyObject *url, PyObject *attrs) {
    int status = 0;
    if (candidate_is_web(url)) {
        PyObject *rel = PyDict_GetItemString(attrs, "rel"); /* borrowed; NULL when the link carries no rel yet */
        PyObject *tokens = rel == NULL ? PyList_New(0) : PyObject_CallMethod(rel, "split", NULL);
        PyObject *wanted = PyUnicode_FromString("nofollow");
        PyObject *space = PyUnicode_FromString(" ");
        /* GCOVR_EXCL_BR_START: list, string and str.split allocation cannot be forced to fail */
        if (tokens == NULL || wanted == NULL || space == NULL) {
            status = -1; /* GCOVR_EXCL_LINE */
        } else {         /* GCOVR_EXCL_LINE: brace of the allocation-failure branch */
            /* GCOVR_EXCL_BR_STOP */
            int held = PySequence_Contains(tokens, wanted);
            if (held == 0) { /* not listed yet; a link already carrying it keeps the one copy */
                held = PyList_Append(tokens, wanted);
            }
            /* GCOVR_EXCL_BR_START: membership and append only fail on allocation failure */
            status = held < 0 ? -1 : candidate_set(attrs, "rel", PyUnicode_Join(space, tokens));
            /* GCOVR_EXCL_BR_STOP */
        }
        Py_XDECREF(space);
        Py_XDECREF(wanted);
        Py_XDECREF(tokens);
    }
    return status;
}

/* Set target="_blank" in attrs when url is a web link, and drop a stale target otherwise. */
static int target_blank_attrs(PyObject *url, PyObject *attrs) {
    if (candidate_is_web(url)) {
        return candidate_set(attrs, "target", PyUnicode_FromString("_blank"));
    }
    /* a stale target on a non-web link would leak through, so it goes */
    return PyDict_GetItemString(attrs, "target") == NULL ? 0 : PyDict_DelItemString(attrs, "target");
}

/* nofollow(link) -> link: add rel="nofollow" to a web link, leaving mailto: and the rest alone. */
PyObject *turbohtml_linkify_nofollow(PyObject *Py_UNUSED(module), PyObject *link) {
    PyObject *url;
    PyObject *attrs;
    if (candidate_parts(link, "nofollow", &url, &attrs) < 0) {
        return NULL;
    }
    int status = nofollow_attrs(url, attrs);
    Py_DECREF(url);
    Py_DECREF(attrs);
    return status < 0 ? NULL : Py_NewRef(link); /* GCOVR_EXCL_BR_LINE: every failure above is an allocation failure */
}

/* target_blank(link) -> link: open a web link in a new tab, clearing a stale target from a non-web one. */
PyObject *turbohtml_linkify_target_blank(PyObject *Py_UNUSED(module), PyObject *link) {
    PyObject *url;
    PyObject *attrs;
    if (candidate_parts(link, "target_blank", &url, &attrs) < 0) {
        return NULL;
    }
    int status = target_blank_attrs(url, attrs);
    Py_DECREF(url);
    Py_DECREF(attrs);
    return status < 0 ? NULL : Py_NewRef(link); /* GCOVR_EXCL_BR_LINE: every failure above is an allocation failure */
}

/* _linkify_scan(text, parse_email, bare_domains, extra_tlds=(), url_schemes=None)
   -> list[(start, end, kind, url, None)]. extra_tlds is a tuple of lowercased custom TLDs
   extending the built-in table for bare-domain and email host recognition.
   url_schemes, when given, is a tuple of lowercased schemes the rewrite path allows
   for scheme://host URLs; omitting it keeps the permissive any-scheme scan. */
PyObject *turbohtml_linkify_scan(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *text;
    int parse_email;
    int bare_domains;
    PyObject *extra_tlds = NULL;
    PyObject *url_schemes = NULL;
    if (!PyArg_ParseTuple(args, "Upp|O!O!:_linkify_scan", &text, &parse_email, &bare_domains, &PyTuple_Type,
                          &extra_tlds, &PyTuple_Type, &url_schemes)) {
        return NULL;
    }
    return collect_matches(text, parse_email, bare_domains, extra_tlds, NULL, url_schemes, NULL, 0);
}

/* _linkify_find(text, emails, bare_domains, extra_tlds, schemes, url_schemes, phones, unique)
   -> list[(start, end, kind, url, phone)]. extra_tlds and schemes are tuples of lowercased
   names; an empty schemes tuple still enables the scheme-less path (matching
   nothing), so the detector can register zero or more schemes uniformly. url_schemes
   is the lowercased allowlist for scheme://host URLs. phones is a compiled
   _PhoneConfig, or None to leave digits alone. With unique, only the first span of
   each distinct href is emitted. */
PyObject *turbohtml_linkify_find(PyObject *module, PyObject *args) {
    PyObject *text;
    int emails;
    int bare_domains;
    PyObject *extra_tlds;
    PyObject *schemes;
    PyObject *url_schemes;
    PyObject *phone_object;
    int unique;
    if (!PyArg_ParseTuple(args, "UppO!O!O!Op:_linkify_find", &text, &emails, &bare_domains, &PyTuple_Type, &extra_tlds,
                          &PyTuple_Type, &schemes, &PyTuple_Type, &url_schemes, &phone_object, &unique)) {
        return NULL;
    }
    const PhoneConfigObject *phone;
    if (phone_config_arg(module, phone_object, &phone) < 0) {
        return NULL;
    }
    return collect_matches(text, emails, bare_domains, extra_tlds, schemes, url_schemes, phone, unique);
}

PyObject *turbohtml_linkify_has(PyObject *module, PyObject *args) {
    PyObject *text;
    int emails;
    int bare_domains;
    PyObject *extra_tlds;
    PyObject *schemes;
    PyObject *url_schemes;
    PyObject *phone_object;
    if (!PyArg_ParseTuple(args, "UppO!O!O!O:_linkify_has", &text, &emails, &bare_domains, &PyTuple_Type, &extra_tlds,
                          &PyTuple_Type, &schemes, &PyTuple_Type, &url_schemes, &phone_object)) {
        return NULL;
    }
    const PhoneConfigObject *phone;
    if (phone_config_arg(module, phone_object, &phone) < 0) {
        return NULL;
    }
    return PyBool_FromLong(
        phone == NULL && PyUnicode_KIND(text) != PyUnicode_1BYTE_KIND
            ? scan_matches_wide(text, emails, bare_domains, extra_tlds, schemes, url_schemes, NULL, NULL)
            : scan_matches(text, emails, bare_domains, extra_tlds, schemes, url_schemes, phone, NULL, NULL));
}

/* Where an XML element's local name starts: parse_xml keeps the prefix in the name. */
static Py_ssize_t local_name_start(const th_node *node) {
    Py_ssize_t start = node->text_len;
    while (start > 0 && node->text[start - 1] != ':') {
        start--;
    }
    return start;
}

/* An XML element matches by its ASCII-lowercased local name, the way link_atom resolves it; skip_tags is lowercase. */
static int tag_matches_str(const th_node *node, int xml, PyObject *tag) {
    Py_ssize_t start = xml ? local_name_start(node) : 0;
    Py_ssize_t len = PyUnicode_GET_LENGTH(tag);
    if (node->text_len - start != len) {
        return 0;
    }
    int kind = PyUnicode_KIND(tag);
    const void *data = PyUnicode_DATA(tag);
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 ch = node->text[start + index];
        if ((xml ? lower_ascii(ch) : ch) != PyUnicode_READ(kind, data, index)) {
            return 0;
        }
    }
    return 1;
}

static int tag_in_tuple(th_tree *tree, const th_node *node, PyObject *tags) {
    int xml = th_tree_is_xml(tree);
    for (Py_ssize_t index = 0; index < PyTuple_GET_SIZE(tags); index++) {
        if (tag_matches_str(node, xml, PyTuple_GET_ITEM(tags, index))) {
            return 1;
        }
    }
    return 0;
}

static int append_target(PyObject *targets, PyObject *owner, th_node *node) {
    PyObject *wrapped = turbohtml_node_wrap_in(owner, node);
    if (wrapped == NULL || PyList_Append(targets, wrapped) < 0) { /* GCOVR_EXCL_BR_LINE: wrapper/list allocation */
        Py_XDECREF(wrapped);                                      /* GCOVR_EXCL_LINE */
        return -1;                                                /* GCOVR_EXCL_LINE */
    }
    Py_DECREF(wrapped);
    return 0;
}

static uint16_t link_atom(th_tree *tree, const th_node *node) {
    if (node->atom != TH_TAG_UNKNOWN || node->type != TH_NODE_ELEMENT) {
        return node->atom;
    }
    /* XML elements carry only their names. The longest text-only tag is plaintext. */
    Py_ssize_t start = th_tree_is_xml(tree) ? local_name_start(node) : 0;
    char name[9];
    Py_ssize_t length = node->text_len - start;
    if (length > (Py_ssize_t)sizeof(name)) {
        return TH_TAG_UNKNOWN;
    }
    for (Py_ssize_t index = 0; index < length; index++) {
        Py_UCS4 ch = node->text[start + index];
        if (ch >= 128) {
            return TH_TAG_UNKNOWN;
        }
        name[index] = (char)lower_ascii(ch);
    }
    return th_tag_lookup(name, length);
}

static int skip_element(th_tree *tree, const th_node *node, uint16_t atom, PyObject *tags) {
    if (atom == TH_TAG_SCRIPT || atom == TH_TAG_STYLE || tag_in_tuple(tree, node, tags)) {
        return 1;
    }
    if (node->ns != TH_NS_HTML) {
        return 0;
    }
    if (atom == TH_TAG_NOSCRIPT) {
        return th_tree_scripting(tree);
    }
    return atom == TH_TAG_PLAINTEXT || (th_tag_flags(atom) & (TH_TAG_RAWTEXT | TH_TAG_RCDATA)) != 0;
}

static int skip_owner(th_tree *tree, const th_node *node, PyObject *tags) {
    for (; node != NULL; node = node->parent) {
        if (node->type == TH_NODE_ELEMENT) {
            uint16_t atom = link_atom(tree, node);
            if (atom == TH_TAG_A || skip_element(tree, node, atom, tags)) {
                return 1;
            }
        }
    }
    return 0;
}

TH_NODE_API(static, PyObject *, collect_targets, (PyObject * owner, int process_existing, PyObject *skip_tags),
            (owner, process_existing, skip_tags), (PyObject * owner, int process_existing, PyObject *skip_tags),
            (NodeObject *)owner, NULL) {
    PyObject *targets = PyList_New(0);
    if (targets == NULL) { /* GCOVR_EXCL_BR_LINE: target list allocation cannot be forced from a test */
        return NULL;       /* GCOVR_EXCL_LINE */
    }
    int error = 0;
    PyObject *handle = turbohtml_node_handle(owner);
    (void)handle;
    Py_BEGIN_CRITICAL_SECTION(handle);
    /* the caller already checked that owner is a node, so read its tree and node without checking again */
    th_tree *tree = ((HandleObject *)handle)->tree;
    th_node *root = ((NodeObject *)owner)->node;
    th_node *node = skip_owner(tree, root, skip_tags) ? NULL : root->first_child;
    Py_ssize_t anchors = 0;
    while (node != NULL) {
        uint16_t atom = link_atom(tree, node);
        if (node->type == TH_NODE_TEXT && anchors == 0) {
            if (append_target(targets, owner, node) < 0) { /* GCOVR_EXCL_BR_LINE: wrapper/list allocation */
                error = 1;                                 /* GCOVR_EXCL_LINE */
                break;                                     /* GCOVR_EXCL_LINE */
            }
        }
        if (atom == TH_TAG_A) {
            anchors++;
        }
        if (node->first_child != NULL &&
            (atom == TH_TAG_A ? process_existing : !skip_element(tree, node, atom, skip_tags))) {
            node = node->first_child;
            continue;
        }
        /* Finish nested anchors first so a veto cannot detach a pending callback's target. */
        while (node != root) {
            if (link_atom(tree, node) == TH_TAG_A) {
                anchors--;
                if (process_existing && append_target(targets, owner, node) < 0) { /* GCOVR_EXCL_BR_LINE: allocation */
                    error = 1;                                                     /* GCOVR_EXCL_LINE */
                    break;                                                         /* GCOVR_EXCL_LINE */
                }
            }
            if (node->next_sibling != NULL) {
                break;
            }
            node = node->parent;
        }
        if (error) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            break;   /* GCOVR_EXCL_LINE: allocation failure */
        }
        node = node == root ? NULL : node->next_sibling;
    }
    Py_END_CRITICAL_SECTION();
    if (error) {            /* GCOVR_EXCL_BR_LINE: target wrapper/list allocation cannot be forced from a test */
        Py_DECREF(targets); /* GCOVR_EXCL_LINE */
        return NULL;        /* GCOVR_EXCL_LINE */
    }
    return targets;
}

static PyObject *attr_text(const th_node_attr *attr) {
    return attr == NULL || attr->value == NULL
               ? PyUnicode_FromString("")
               : PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, attr->value, attr->value_len);
}

static PyObject *anchor_attrs(th_tree *tree, th_node *anchor) {
    PyObject *attrs = PyDict_New();
    if (attrs == NULL) { /* GCOVR_EXCL_BR_LINE: attribute dict allocation cannot be forced from a test */
        return NULL;     /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < anchor->attr_count; index++) {
        Py_ssize_t name_len;
        const char *name = th_attr_name(tree, anchor->attrs[index].name_atom, &name_len);
        if (name_len == 4 && memcmp(name, "href", 4) == 0) {
            continue;
        }
        PyObject *key = PyUnicode_DecodeUTF8(name, name_len, "surrogatepass");
        PyObject *value = attr_text(&anchor->attrs[index]);
        if (key == NULL || value == NULL || /* GCOVR_EXCL_BR_LINE: attribute string allocation cannot be forced */
            PyDict_SetItem(attrs, key, value) < 0) { /* GCOVR_EXCL_BR_LINE: attribute dict insertion allocation */
            Py_XDECREF(key);                         /* GCOVR_EXCL_LINE */
            Py_XDECREF(value);                       /* GCOVR_EXCL_LINE */
            Py_DECREF(attrs);                        /* GCOVR_EXCL_LINE */
            return NULL;                             /* GCOVR_EXCL_LINE */
        }
        Py_DECREF(key);
        Py_DECREF(value);
    }
    return attrs;
}

typedef struct {
    PyObject *callbacks;
    PyObject *candidate_type;
    PyObject *nofollow; /* the default nofollow callback; with native set, every callback is it or target_blank */
    int native;
} link_callbacks;

static PyObject *new_candidate(PyObject *candidate_type, PyObject *url, PyObject *text, PyObject *attrs, int existing,
                               PyObject *phone) {
    PyObject *candidate = PyObject_CallFunctionObjArgs(candidate_type, url, text, attrs, NULL);
    if (candidate == NULL) {
        return NULL;
    }
    if ((existing && PyObject_SetAttrString(candidate, "existing", Py_True) < 0) ||
        (phone != Py_None && PyObject_SetAttrString(candidate, "phone", phone) < 0)) {
        Py_DECREF(candidate);
        return NULL;
    }
    return candidate;
}

static int run_callbacks(PyObject *callbacks, PyObject **candidate) {
    for (Py_ssize_t index = 0; index < PyTuple_GET_SIZE(callbacks); index++) {
        PyObject *result = PyObject_CallOneArg(PyTuple_GET_ITEM(callbacks, index), *candidate);
        if (result == NULL) {
            return -1;
        }
        Py_SETREF(*candidate, result);
        if (result == Py_None) {
            return 1;
        }
    }
    return 0;
}

typedef struct {
    PyObject *url;
    PyObject *text;
    PyObject *attrs;
    int vetoed;
} candidate_result;

static void clear_candidate_result(candidate_result *result) {
    Py_CLEAR(result->url);
    Py_CLEAR(result->text);
    Py_CLEAR(result->attrs);
}

/* The default callbacks only edit the attributes of a web link, so with no other callback configured they run on
   attrs itself: building a LinkCandidate and calling through Python costs more than finding the link. */
static int prepare_native(const link_callbacks *link, PyObject *url, PyObject *text, PyObject *attrs,
                          candidate_result *result) {
    for (Py_ssize_t index = 0; index < PyTuple_GET_SIZE(link->callbacks); index++) {
        int status = PyTuple_GET_ITEM(link->callbacks, index) == link->nofollow ? nofollow_attrs(url, attrs)
                                                                                : target_blank_attrs(url, attrs);
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: the attribute edits only fail on allocation failure */
            return -1;    /* GCOVR_EXCL_LINE */
        }
    }
    result->url = Py_NewRef(url);
    result->text = Py_NewRef(text);
    result->attrs = Py_NewRef(attrs);
    return 0;
}

static int prepare_candidate(const link_callbacks *link, PyObject *url, PyObject *text, PyObject *attrs, int existing,
                             PyObject *phone, candidate_result *result) {
    if (link->native) {
        return prepare_native(link, url, text, attrs, result);
    }
    PyObject *candidate = new_candidate(link->candidate_type, url, text, attrs, existing, phone);
    if (candidate == NULL) {
        return -1;
    }
    int status = run_callbacks(link->callbacks, &candidate);
    if (status != 0) {
        Py_DECREF(candidate);
        if (status > 0) {
            result->vetoed = 1;
            return 0;
        }
        return -1;
    }
    /* CPython attribute lookups require a clear exception indicator. */
    result->url = PyObject_GetAttrString(candidate, "url");
    result->text = result->url == NULL ? NULL : PyObject_GetAttrString(candidate, "text");
    PyObject *candidate_attrs = result->text == NULL ? NULL : PyObject_GetAttrString(candidate, "attrs");
    Py_DECREF(candidate);
    if (candidate_attrs == NULL) {
        clear_candidate_result(result);
        return -1;
    }
    if (!PyUnicode_Check(result->url) || !PyUnicode_Check(result->text) || !PyDict_Check(candidate_attrs)) {
        Py_DECREF(candidate_attrs);
        clear_candidate_result(result);
        PyErr_SetString(PyExc_TypeError, "a link callback must return string fields and a dict of attributes");
        return -1;
    }
    result->attrs = PyDict_Copy(candidate_attrs);
    Py_DECREF(candidate_attrs);
    if (result->attrs == NULL) {        /* GCOVR_EXCL_BR_LINE: attribute dict copy cannot be forced from a test */
        clear_candidate_result(result); /* GCOVR_EXCL_LINE */
        return -1;                      /* GCOVR_EXCL_LINE */
    }
    PyObject *name;
    PyObject *value;
    Py_ssize_t pos = 0;
    while (PyDict_Next(result->attrs, &pos, &name, &value)) {
        if (!PyUnicode_Check(name) || !PyUnicode_Check(value)) {
            clear_candidate_result(result);
            PyErr_SetString(PyExc_TypeError, "link attribute names and values must be str");
            return -1;
        }
    }
    return 0;
}

/* Give anchor, which carries no attributes, the candidate's href and attributes. */
static int set_candidate_attrs(th_tree *tree, th_node *anchor, PyObject *url, PyObject *attrs, int include_empty_url) {
    PyObject *name;
    PyObject *value;
    Py_ssize_t pos = 0;
    int status = 0;
    if (include_empty_url || PyUnicode_GET_LENGTH(url) > 0) {
        Py_UCS4 *url_points = PyUnicode_AsUCS4Copy(url);
        if (url_points == NULL) { /* GCOVR_EXCL_BR_LINE: URL UCS4 allocation cannot be forced from a test */
            return -1;            /* GCOVR_EXCL_LINE */
        }
        status = th_node_attr_set(tree, anchor, "href", 4, url_points, PyUnicode_GET_LENGTH(url), 1);
        PyMem_Free(url_points);
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: attribute arena allocation cannot be forced from a test */
            return -1;    /* GCOVR_EXCL_LINE */
        }
    }
    while (PyDict_Next(attrs, &pos, &name, &value)) {
        PyObject *name_bytes = PyUnicode_AsEncodedString(name, "utf-8", "surrogatepass");
        Py_UCS4 *value_points = PyUnicode_AsUCS4Copy(value);
        if (name_bytes == NULL || value_points == NULL) { /* GCOVR_EXCL_BR_LINE: UTF-8/UCS4 allocation */
            Py_XDECREF(name_bytes);                       /* GCOVR_EXCL_LINE */
            PyMem_Free(value_points);                     /* GCOVR_EXCL_LINE */
            return -1;                                    /* GCOVR_EXCL_LINE */
        }
        status = th_node_attr_set(tree, anchor, PyBytes_AS_STRING(name_bytes), PyBytes_GET_SIZE(name_bytes),
                                  value_points, PyUnicode_GET_LENGTH(value), 1);
        Py_DECREF(name_bytes);
        PyMem_Free(value_points);
        if (status < 0) { /* GCOVR_EXCL_BR_LINE: attribute arena allocation cannot be forced from a test */
            return -1;    /* GCOVR_EXCL_LINE */
        }
    }
    return 0;
}

static int replace_anchor_text(th_tree *tree, th_node *anchor, PyObject *text) {
    Py_UCS4 *points = PyUnicode_AsUCS4Copy(text);
    if (points == NULL) { /* GCOVR_EXCL_BR_LINE: text UCS4 allocation cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    while (anchor->first_child != NULL) {
        th_node_remove_observed(tree, anchor->first_child);
    }
    Py_ssize_t text_len = PyUnicode_GET_LENGTH(text);
    th_node *child = text_len > 0 ? th_tree_make_data_node(tree, TH_NODE_TEXT, points, text_len) : NULL;
    PyMem_Free(points);
    if (text_len > 0 && child == NULL) { /* GCOVR_EXCL_BR_LINE: text-node arena allocation */
        return -1;                       /* GCOVR_EXCL_LINE */
    }
    if (child != NULL) {
        th_node_insert_before_live(tree, anchor, child, NULL);
    }
    return 0;
}

/* a vetoing callback can detach the anchor, leaving no sibling list to splice its children into */
static void unwrap_anchor(th_tree *tree, th_node *anchor) {
    th_node *parent = anchor->parent;
    if (parent == NULL) {
        return;
    }
    /* An HTML anchor under a MathML text point keeps mglyph and malignmark in HTML. A span preserves that boundary. */
    if (parent->ns == TH_NS_MATHML && parent->atom != TH_TAG_ANNOTATION_XML && anchor->ns == TH_NS_HTML) {
        for (th_node *child = anchor->first_child; child != NULL; child = child->next_sibling) {
            if (child->atom == TH_TAG_MGLYPH || child->atom == TH_TAG_MALIGNMARK) {
                th_node_attrs_clear(tree, anchor);
                th_node_rename(tree, anchor, NULL, 0, TH_TAG_SPAN);
                return;
            }
        }
    }
    while (anchor->first_child != NULL) {
        th_node *child = anchor->first_child;
        th_node_remove_observed(tree, child);
        th_node_insert_before_live(tree, parent, child, anchor);
    }
    th_node_remove_observed(tree, anchor);
}

TH_NODE_API(static, int, snapshot_existing,
            (PyObject * module, PyObject *target, PyObject **text_out, PyObject **url_out, PyObject **attrs_out),
            (module, target, text_out, url_out, attrs_out),
            (PyObject * module, PyObject *target, PyObject **text_out, PyObject **url_out, PyObject **attrs_out),
            (NodeObject *)target, NULL) {
    PyObject *handle = turbohtml_node_handle(target);
    (void)handle;
    th_tree *tree;
    th_node *anchor;
    PyObject *text;
    PyObject *url;
    PyObject *attrs;
    Py_BEGIN_CRITICAL_SECTION(handle);
    (void)turbohtml_node_borrow(module, target, &tree, &anchor);
    Py_ssize_t text_len;
    Py_UCS4 *points = th_node_text(tree, anchor, &text_len);
    if (text_len == 0) {
        text = PyUnicode_FromString("");
    } else if (points == NULL) { /* GCOVR_EXCL_BR_LINE: flattened-text allocation */
        text = NULL;             /* GCOVR_EXCL_LINE */
    } else {                     /* GCOVR_EXCL_LINE: llvm-cov assigns this line to the allocation-failure edge */
        text = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, points, text_len);
    }
    PyMem_Free(points);
    Py_ssize_t href_index = th_node_attr_find(tree, anchor, "href", 4);
    url = attr_text(href_index < 0 ? NULL : &anchor->attrs[href_index]);
    attrs = anchor_attrs(tree, anchor);
    Py_END_CRITICAL_SECTION();
    if (text == NULL || url == NULL || attrs == NULL) { /* GCOVR_EXCL_BR_LINE: text/URL/attribute snapshot allocation */
        Py_XDECREF(text);                               /* GCOVR_EXCL_LINE */
        Py_XDECREF(url);                                /* GCOVR_EXCL_LINE */
        Py_XDECREF(attrs);                              /* GCOVR_EXCL_LINE */
        return -1;                                      /* GCOVR_EXCL_LINE */
    }
    *text_out = text;
    *url_out = url;
    *attrs_out = attrs;
    return 0;
}

TH_NODE_API(static, int, apply_existing,
            (PyObject * module, PyObject *target, const candidate_result *result, int replace_text),
            (module, target, result, replace_text),
            (PyObject * module, PyObject *target, const candidate_result *result, int replace_text),
            (NodeObject *)target, NULL) {
    PyObject *handle = turbohtml_node_handle(target);
    (void)handle;
    th_tree *tree;
    th_node *anchor;
    int status = 0;
    Py_BEGIN_CRITICAL_SECTION(handle);
    (void)turbohtml_node_borrow(module, target, &tree, &anchor);
    /* unwrapping the anchor or replacing its text edits the child lists the element index and the path caches read */
    handle_drop_index(handle);
    if (result->vetoed) {
        unwrap_anchor(tree, anchor);
    } else {
        th_node_attrs_clear(tree, anchor);
        status = set_candidate_attrs(tree, anchor, result->url, result->attrs, 0);
        if (status == 0 && replace_text) { /* GCOVR_EXCL_BR_LINE: attribute encoding/arena allocation */
            status = replace_anchor_text(tree, anchor, result->text);
        }
    }
    /* the unwrap relinks the anchor's children and clears its attributes, both out of the slot cache's sight */
    handle_drop_slots((HandleObject *)handle);
    Py_END_CRITICAL_SECTION();
    return status;
}

static int process_existing(PyObject *module, PyObject *target, const link_callbacks *link) {
    PyObject *text;
    PyObject *url;
    PyObject *attrs;
    if (snapshot_existing(module, target, &text, &url, &attrs) < 0) { /* GCOVR_EXCL_BR_LINE: snapshot allocation */
        return -1;                                                    /* GCOVR_EXCL_LINE */
    }
    candidate_result result = {NULL, NULL, NULL, 0};
    int status = prepare_candidate(link, url, text, attrs, 1, Py_None, &result);
    Py_DECREF(url);
    Py_DECREF(attrs);
    if (status == 0) {
        int replace_text = 0;
        if (!result.vetoed) {
            int equal = PyObject_RichCompareBool(text, result.text, Py_EQ);
            if (equal < 0) {
                status = -1;
            } else {
                replace_text = equal == 0;
            }
        }
        if (status == 0) {
            status = apply_existing(module, target, &result, replace_text);
        }
    }
    clear_candidate_result(&result);
    Py_DECREF(text);
    return status;
}

static int append_data_slice(th_tree *tree, th_node *fragment, const Py_UCS4 *points, Py_ssize_t start,
                             Py_ssize_t end) {
    if (end <= start) {
        return 0;
    }
    th_node *text = th_tree_make_data_node(tree, TH_NODE_TEXT, points + start, end - start);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: text-node arena allocation cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    th_node_append_child(fragment, text);
    return 0;
}

/* Build the candidate for one detected span: the matched text, the href the scan built, and the PhoneNumber when
   the span is a number. */
static int prepare_detected(PyObject *text, PyObject *span, const link_callbacks *link, candidate_result *result) {
    Py_ssize_t start = PyLong_AsSsize_t(PyTuple_GET_ITEM(span, 0));
    Py_ssize_t end = PyLong_AsSsize_t(PyTuple_GET_ITEM(span, 1));
    PyObject *matched = PyUnicode_Substring(text, start, end);
    PyObject *attrs = PyDict_New();
    if (matched == NULL || attrs == NULL) { /* GCOVR_EXCL_BR_LINE: substring/dict allocation cannot be forced */
        Py_XDECREF(matched);                /* GCOVR_EXCL_LINE */
        Py_XDECREF(attrs);                  /* GCOVR_EXCL_LINE */
        return -1;                          /* GCOVR_EXCL_LINE */
    }
    int status =
        prepare_candidate(link, PyTuple_GET_ITEM(span, 3), matched, attrs, 0, PyTuple_GET_ITEM(span, 4), result);
    Py_DECREF(matched);
    Py_DECREF(attrs);
    return status;
}

static int append_result(th_tree *tree, th_node *fragment, const Py_UCS4 *points, Py_ssize_t start, Py_ssize_t end,
                         const candidate_result *result) {
    if (result->vetoed) {
        return append_data_slice(tree, fragment, points, start, end);
    }
    static const Py_UCS4 anchor_tag[] = {'a'};
    th_node *anchor = th_tree_make_element(tree, anchor_tag, 1, TH_TAG_A, 0);
    /* GCOVR_EXCL_BR_START: anchor arena allocation cannot be forced */
    int status = anchor == NULL ? -1 : set_candidate_attrs(tree, anchor, result->url, result->attrs, 1);
    /* GCOVR_EXCL_BR_STOP */
    if (status == 0) { /* GCOVR_EXCL_BR_LINE: attribute encoding/arena allocation */
        status = replace_anchor_text(tree, anchor, result->text);
    }
    if (status == 0) { /* GCOVR_EXCL_BR_LINE: text encoding/arena allocation */
        th_node_append_child(fragment, anchor);
    }
    return status;
}

TH_NODE_API(static, PyObject *, snapshot_text, (PyObject * module, PyObject *target), (module, target),
            (PyObject * module, PyObject *target), (NodeObject *)target, NULL) {
    PyObject *handle = turbohtml_node_handle(target);
    (void)handle;
    th_tree *tree;
    th_node *node;
    PyObject *text;
    Py_BEGIN_CRITICAL_SECTION(handle);
    (void)turbohtml_node_borrow(module, target, &tree, &node);
    const Py_UCS4 *points = th_node_realize_text(tree, node);
    /* GCOVR_EXCL_BR_START: text realization and Unicode snapshot allocation cannot be forced */
    text = points == NULL ? NULL : PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, points, node->text_len);
    /* GCOVR_EXCL_BR_STOP */
    Py_END_CRITICAL_SECTION();
    return text;
}

TH_NODE_API(static, int, apply_text,
            (PyObject * module, PyObject *target, PyObject *text, PyObject *spans, const candidate_result *results),
            (module, target, text, spans, results),
            (PyObject * module, PyObject *target, PyObject *text, PyObject *spans, const candidate_result *results),
            (NodeObject *)target, NULL) {
    /* process_text retains this immutable snapshot through callbacks and the tree update. */
    int borrowed = PyUnicode_KIND(text) == PyUnicode_4BYTE_KIND;
    Py_UCS4 *points = borrowed ? PyUnicode_4BYTE_DATA(text) : PyUnicode_AsUCS4Copy(text);
    if (points == NULL) { /* GCOVR_EXCL_BR_LINE: UCS4 input copy cannot be forced from a test */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    PyObject *handle = turbohtml_node_handle(target);
    (void)handle;
    th_tree *tree;
    th_node *node;
    int status = 0;
    Py_BEGIN_CRITICAL_SECTION(handle);
    (void)turbohtml_node_borrow(module, target, &tree, &node);
    th_node *fragment = th_tree_make_fragment(tree);
    if (fragment == NULL) { /* GCOVR_EXCL_BR_LINE: fragment arena allocation cannot be forced from a test */
        status = -1;        /* GCOVR_EXCL_LINE */
    } else {                /* GCOVR_EXCL_LINE: brace of the allocation-failure branch */
        Py_ssize_t cursor = 0;
        /* GCOVR_EXCL_BR_START: child allocation failure short-circuits the loop */
        for (Py_ssize_t index = 0; status == 0 && index < PyList_GET_SIZE(spans); index++) {
            /* GCOVR_EXCL_BR_STOP */
            PyObject *span = PyList_GET_ITEM(spans, index);
            Py_ssize_t start = PyLong_AsSsize_t(PyTuple_GET_ITEM(span, 0));
            Py_ssize_t end = PyLong_AsSsize_t(PyTuple_GET_ITEM(span, 1));
            status = append_data_slice(tree, fragment, points, cursor, start);
            if (status == 0) { /* GCOVR_EXCL_BR_LINE: leading text-node allocation */
                status = append_result(tree, fragment, points, start, end, &results[index]);
            }
            cursor = end;
        }
        if (status == 0) { /* GCOVR_EXCL_BR_LINE: prior child allocation */
            status = append_data_slice(tree, fragment, points, cursor, PyUnicode_GET_LENGTH(text));
        }
        /* a callback can detach the node after collect_targets() listed it, leaving nothing to splice into */
        if (status == 0 && node->parent != NULL) { /* GCOVR_EXCL_BR_LINE: fragment child allocation */
            th_node *parent = node->parent;
            th_tree_note_deepened(tree);
            handle_drop_index(handle); /* the new anchors enter a child list the element index and path caches read */
            /* no iterator can point into the fragment this call built, so its children move without the steps */
            while (fragment->first_child != NULL) {
                th_node *child = fragment->first_child;
                th_node_remove(child);
                th_node_insert_before_live(tree, parent, child, node);
            }
            th_node_remove_observed(tree, node);
            handle_drop_slots((HandleObject *)handle);
        }
    }
    Py_END_CRITICAL_SECTION();
    if (!borrowed) {
        PyMem_Free(points);
    }
    return status;
}

typedef struct {
    int parse_email;
    PyObject *extra_tlds;
    PyObject *url_schemes;
    PyObject *schemes; /* ("tel",) with phone detection on, so a written tel: URI links as itself */
    const PhoneConfigObject *phone;
    link_callbacks link;
} apply_policy;

static int process_text(PyObject *module, PyObject *target, const apply_policy *policy) {
    PyObject *text = snapshot_text(module, target);
    if (text == NULL) { /* GCOVR_EXCL_BR_LINE: text snapshot allocation cannot be forced from a test */
        return -1;      /* GCOVR_EXCL_LINE */
    }
    PyObject *spans = collect_matches(text, policy->parse_email, 1, policy->extra_tlds, policy->schemes,
                                      policy->url_schemes, policy->phone, 0);
    if (spans == NULL) {
        Py_DECREF(text);
        return -1;
    }
    if (PyList_GET_SIZE(spans) == 0) {
        Py_DECREF(spans);
        Py_DECREF(text);
        return 0;
    }
    Py_ssize_t count = PyList_GET_SIZE(spans);
    candidate_result *results = PyMem_Calloc((size_t)count, sizeof(candidate_result));
    if (results == NULL) { /* GCOVR_EXCL_BR_LINE: candidate result array allocation cannot be forced from a test */
        Py_DECREF(spans);  /* GCOVR_EXCL_LINE */
        Py_DECREF(text);   /* GCOVR_EXCL_LINE */
        return -1;         /* GCOVR_EXCL_LINE */
    }
    int status = 0;
    Py_ssize_t prepared = 0;
    for (; prepared < count; prepared++) {
        PyObject *span = PyList_GET_ITEM(spans, prepared);
        if (prepare_detected(text, span, &policy->link, &results[prepared]) < 0) {
            status = -1;
            break;
        }
    }
    if (status == 0) {
        status = apply_text(module, target, text, spans, results);
    }
    for (Py_ssize_t index = 0; index < prepared; index++) {
        clear_candidate_result(&results[index]);
    }
    PyMem_Free(results);
    Py_DECREF(spans);
    Py_DECREF(text);
    return status;
}

/* Linker keeps its folded names as plain attributes a caller can reassign, and the matchers read every member as a
   str. Returns -1 with a TypeError naming the attribute. */
static int require_str_tuple(PyObject *names, const char *field) {
    for (Py_ssize_t index = 0; index < PyTuple_GET_SIZE(names); index++) {
        PyObject *name = PyTuple_GET_ITEM(names, index);
        if (!PyUnicode_Check(name)) {
            PyErr_Format(PyExc_TypeError, "Linker.%s must hold only str, not %.100s", field, Py_TYPE(name)->tp_name);
            return -1;
        }
    }
    return 0;
}

PyObject *turbohtml_linkify_apply(PyObject *module, PyObject *args) {
    PyObject *owner;
    PyObject *callbacks;
    int parse_email;
    PyObject *extra_tlds;
    PyObject *url_schemes;
    int process_existing_flag;
    PyObject *skip_tags;
    PyObject *candidate_type;
    PyObject *phone_object;
    PyObject *nofollow = NULL;
    PyObject *target_blank = NULL;
    /* GCOVR_EXCL_BR_START: Linker passes tuple-backed compiled fields */
    if (!PyArg_ParseTuple(args, "OO!pO!O!pO!OO|OO:_linkify_apply", &owner, &PyTuple_Type, &callbacks, &parse_email,
                          &PyTuple_Type, &extra_tlds, &PyTuple_Type, &url_schemes, &process_existing_flag,
                          &PyTuple_Type, &skip_tags, &candidate_type, &phone_object, &nofollow, &target_blank)) {
        return NULL; /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    if (require_str_tuple(extra_tlds, "extra_tlds") < 0 || require_str_tuple(url_schemes, "url_schemes") < 0 ||
        require_str_tuple(skip_tags, "skip_tags") < 0) {
        return NULL;
    }
    /* nofollow and target_blank, when given, are the default callbacks the walk may run natively */
    int native = nofollow != NULL;
    for (Py_ssize_t index = 0; native && index < PyTuple_GET_SIZE(callbacks); index++) {
        PyObject *callback = PyTuple_GET_ITEM(callbacks, index);
        native = callback == nofollow || callback == target_blank;
    }
    apply_policy policy = {parse_email, extra_tlds, url_schemes,
                           NULL,        NULL,       {callbacks, candidate_type, nofollow, native}};
    if (phone_config_arg(module, phone_object, &policy.phone) < 0) {
        return NULL;
    }
    if (!is_node(owner, PyModule_GetState(module))) {
        PyErr_SetString(PyExc_TypeError, "expected a turbohtml element");
        return NULL;
    }
    PyObject *targets = collect_targets(owner, process_existing_flag, skip_tags);
    if (targets == NULL) { /* GCOVR_EXCL_BR_LINE: target list/wrapper allocation */
        return NULL;       /* GCOVR_EXCL_LINE */
    }
    if (policy.phone != NULL) {
        policy.schemes = Py_BuildValue("(s)", "tel");
        if (policy.schemes == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            Py_DECREF(targets);       /* GCOVR_EXCL_LINE */
            return NULL;              /* GCOVR_EXCL_LINE */
        }
    }
    int status = 0;
    for (Py_ssize_t index = 0; status == 0 && index < PyList_GET_SIZE(targets); index++) {
        PyObject *target = PyList_GET_ITEM(targets, index);
        if (PyObject_TypeCheck(target, (PyTypeObject *)((module_state *)PyModule_GetState(module))->text_type)) {
            status = process_text(module, target, &policy);
        } else {
            status = process_existing(module, target, &policy.link);
        }
    }
    Py_XDECREF(policy.schemes);
    Py_DECREF(targets);
    if (status < 0) {
        /* the walk's buffer and arena allocations fail with a bare -1; a callback or encoder sets its own exception */
        if (!PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: alloc */
            PyErr_NoMemory();    /* GCOVR_EXCL_LINE */
        } /* GCOVR_EXCL_LINE: brace of the never-taken alloc-failure branch */
        return NULL;
    }
    Py_RETURN_NONE;
}

/* _linkify_fold(values, name, kind) -> tuple: the configuration names lowercased, deduplicated and sorted, the
   spelling the scanner's tables index. kind 1 also strips a leading "." from a top-level domain, kind 2 a trailing
   ":" from a scheme, and kind 3 surrounding whitespace from a word; kind 0 only lowercases. A value that is not a
   str is a TypeError naming the field. */
PyObject *turbohtml_linkify_fold(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *values;
    const char *name;
    int kind;
    if (!PyArg_ParseTuple(args, "Osi:_linkify_fold", &values, &name, &kind)) {
        return NULL;
    }
    /* a str is iterable, so skip_tags="pre" would otherwise skip the tags p, r and e */
    if (PyUnicode_Check(values) || PyBytes_Check(values) || PyByteArray_Check(values)) {
        PyErr_Format(PyExc_TypeError, "%s must be a collection of str, not %.100s", name, Py_TYPE(values)->tp_name);
        return NULL;
    }
    PyObject *iterator = PyObject_GetIter(values);
    if (iterator == NULL) {
        return NULL;
    }
    PyObject *folded = PySet_New(NULL);
    if (folded == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(iterator); /* GCOVR_EXCL_LINE */
        return NULL;         /* GCOVR_EXCL_LINE */
    }
    PyObject *value;
    while ((value = PyIter_Next(iterator)) != NULL) {
        if (!PyUnicode_Check(value)) {
            PyErr_Format(PyExc_TypeError, "%s entries must be str", name);
            Py_DECREF(value);
            break;
        }
        PyObject *lowered = th_str_method(value, kind == 3 ? "strip" : "lower");
        Py_DECREF(value);
        if (lowered == NULL) { /* GCOVR_EXCL_BR_LINE: str.strip and str.lower only fail on allocation failure */
            break;             /* GCOVR_EXCL_LINE */
        }
        if (kind == 3) {
            Py_SETREF(lowered, PyObject_CallMethod(lowered, "lower", NULL));
            if (lowered == NULL) { /* GCOVR_EXCL_BR_LINE: str.lower only fails on allocation failure */
                break;             /* GCOVR_EXCL_LINE */
            }
        }
        Py_ssize_t start = 0;
        Py_ssize_t end = PyUnicode_GET_LENGTH(lowered);
        if (kind == 1 && end > 0 && PyUnicode_READ_CHAR(lowered, 0) == '.') {
            start = 1;
        }
        while (kind == 2 && end > start && PyUnicode_READ_CHAR(lowered, end - 1) == ':') {
            end--;
        }
        if (start != 0 || end != PyUnicode_GET_LENGTH(lowered)) {
            Py_SETREF(lowered, PyUnicode_Substring(lowered, start, end));
            if (lowered == NULL) { /* GCOVR_EXCL_BR_LINE: a substring only fails on allocation failure */
                break;             /* GCOVR_EXCL_LINE */
            }
        }
        int added = PySet_Add(folded, lowered);
        Py_DECREF(lowered);
        if (added < 0) { /* GCOVR_EXCL_BR_LINE: a str insert only fails on allocation failure */
            break;       /* GCOVR_EXCL_LINE */
        }
    }
    Py_DECREF(iterator);
    if (PyErr_Occurred()) {
        Py_DECREF(folded);
        return NULL;
    }
    PyObject *ordered = PySequence_List(folded);
    Py_DECREF(folded);
    if (ordered == NULL || PyList_Sort(ordered) < 0) { /* GCOVR_EXCL_BR_LINE: sorting str only fails on OOM */
        Py_XDECREF(ordered);                           /* GCOVR_EXCL_LINE */
        return NULL;                                   /* GCOVR_EXCL_LINE */
    }
    PyObject *result = PyList_AsTuple(ordered);
    Py_DECREF(ordered);
    return result;
}
