/* URL splitting: break a URL into its components and classify the host, the WHATWG basic-URL-parser split step the
   _urls.py cleaner delegates here instead of reaching urllib.parse.urlsplit (tox-dev/turbohtml#478).

   The split follows the URL standard's basic parser as far as component boundaries: it drops the leading C0-control and
   space bytes and every tab, newline, and carriage return (spec 4.4), reads a scheme when a leading letter is followed
   by scheme characters up to a ':', a special-scheme host even without '//', and the path, query, and fragment at the
   first '?' and '#'. Percent-encoding, dot-segment resolution, IDNA host ToASCII, and relative joining are not this
   unit's job -- the Python shim keeps those for now -- so the host is reported as raw ASCII spans plus a kind tag
   (IPv6 literal, IPv4 literal, or registered name), never decoded or lowercased here. Unbalanced authority brackets
   are the one split-time failure, matching the shim's "Invalid IPv6 URL". */

#include <stdint.h>

#include "core/ascii.h"
#include "url/url.h"

#if defined(_MSC_VER)
#define TH_NOINLINE __declspec(noinline)
#elif defined(__GNUC__) || defined(__clang__)
#define TH_NOINLINE __attribute__((noinline))
#else
#define TH_NOINLINE
#endif

/* Pins a hot URL function's entry to a cache line, so its loop padding does not shift when link-time partitioning
   moves it. */
#if defined(__GNUC__) || defined(__clang__)
#define TH_LINE_ALIGNED __attribute__((aligned(64)))
#else
#define TH_LINE_ALIGNED
#endif

/* The coverage build compiles at -O0, where a forced copy in each caller would split gcov's branch counts. */
#if defined(_MSC_VER)
#define TH_JOIN_INLINE __forceinline
#elif defined(__OPTIMIZE__)
#define TH_JOIN_INLINE inline __attribute__((always_inline))
#else
#define TH_JOIN_INLINE inline
#endif

/* The characters each URL component keeps raw, complementing the WHATWG percent-encode sets (URL standard 1.3): every
   byte outside its set is UTF-8 percent-encoded. The special-query set drops ' and keeps `, while the non-special set
   keeps both. The path set keeps neither, the fragment set keeps ' but not `, and the opaque path set keeps printable
   ASCII. All sets keep '%', so an already-encoded %XX passes through unchanged. */
#define URL_UNRESERVED TH_URL_ALPHA "0123456789-._~"
static const char URL_PATH_KEEP[] = URL_UNRESERVED "!$%&'()*+,/:;=@[\\]|";
static const char URL_SPECIAL_PATH_KEEP[] = URL_UNRESERVED "!$%&'()*+,/:;=@[]|";
static const char URL_QUERY_KEEP[] = URL_UNRESERVED "!$%&()*+,/:;=?@[\\]^`{|}";
static const char URL_FRAGMENT_KEEP[] = URL_UNRESERVED "!#$%&'()*+,/:;=?@[\\]^{|}";
static const char URL_OPAQUE_PATH_KEEP[] = URL_UNRESERVED " !\"#$%&'()*+,/:;<=>?@[\\]^`{|}";
static const char URL_USERINFO_KEEP[] = URL_UNRESERVED "!$%&'()*+,";
static const char URL_QUERY_NON_SPECIAL_KEEP[] = URL_UNRESERVED "!$%&'()*+,/:;=?@[\\]^`{|}";
static const char *const URL_KEEP_SETS[] = {URL_PATH_KEEP,     URL_QUERY_KEEP,       URL_FRAGMENT_KEEP,
                                            URL_USERINFO_KEEP, URL_OPAQUE_PATH_KEEP, URL_QUERY_NON_SPECIAL_KEEP};
static const size_t URL_KEEP_LENS[] = {sizeof(URL_PATH_KEEP) - 1,        sizeof(URL_QUERY_KEEP) - 1,
                                       sizeof(URL_FRAGMENT_KEEP) - 1,    sizeof(URL_USERINFO_KEEP) - 1,
                                       sizeof(URL_OPAQUE_PATH_KEEP) - 1, sizeof(URL_QUERY_NON_SPECIAL_KEEP) - 1};
static const char HEX_UPPER[] = "0123456789ABCDEF";

/* The value of a hex digit, or -1 when `ch` is not one; a memchr over the digit set, never a chained range test, so the
   two hex probes an escape needs stay branch-gate stable when clang inlines them. */
static int hex_value(Py_UCS4 ch) {
    static const char HEX_DIGITS[] = "0123456789abcdefABCDEF";
    if (ch > 0x7F) {
        return -1;
    }
    const char *found = memchr(HEX_DIGITS, (char)ch, sizeof(HEX_DIGITS) - 1);
    if (found == NULL) {
        return -1;
    }
    Py_ssize_t offset = found - HEX_DIGITS;
    return offset < 16 ? (int)offset : (int)(offset - 6); /* 'A'..'F' sit past the lowercase run, so fold back by 6 */
}

Py_ssize_t th_url_encode_span(char *out, Py_ssize_t at, const char *bytes, Py_ssize_t start, Py_ssize_t end,
                              int set_id) {
    const char *keep = URL_KEEP_SETS[set_id];
    size_t keep_len = URL_KEEP_LENS[set_id];
    for (Py_ssize_t index = start; index < end; index++) {
        unsigned char byte = (unsigned char)bytes[index];
        if (th_url_in_set(byte, keep, keep_len)) {
            out[at++] = (char)byte;
        } else {
            out[at++] = '%';
            out[at++] = HEX_UPPER[byte >> 4];
            out[at++] = HEX_UPPER[byte & 0x0F];
        }
    }
    return at;
}

/* th_url_percent_encode_obj(text, set_id): the per-component encoder body, exposed so the query normalizer can encode a
   surviving pair without rebuilding an argument tuple. It UTF-8 encodes the component (a lone surrogate has no
   encoding, so this raises the UnicodeEncodeError PyUnicode_AsUTF8AndSize sets), then rewrites an existing %XX to
   uppercase hex and percent-encodes every byte outside the set. Since '%' stays in every keep set, a valid escape
   survives; a stray '%' or a truncated %X is a literal byte the set keeps. */
static inline PyObject *percent_encode_obj(PyObject *text, int set_id, int special_path) {
    Py_ssize_t len;
    const char *bytes = PyUnicode_AsUTF8AndSize(text, &len);
    if (bytes == NULL) {
        return NULL;
    }
    char *out = PyMem_Malloc((size_t)len * 3 + 1); /* every byte encodes to at most "%HH" */
    if (out == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    const char *keep = special_path ? URL_SPECIAL_PATH_KEEP : URL_KEEP_SETS[set_id];
    size_t keep_len = special_path ? sizeof(URL_SPECIAL_PATH_KEEP) - 1 : URL_KEEP_LENS[set_id];
    Py_ssize_t at = 0;
    Py_ssize_t index = 0;
    while (index < len) {
        unsigned char byte = (unsigned char)bytes[index];
        int high = byte == '%' && index + 2 < len ? hex_value((Py_UCS4)(unsigned char)bytes[index + 1]) : -1;
        int low = high >= 0 ? hex_value((Py_UCS4)(unsigned char)bytes[index + 2]) : -1;
        if (low >= 0) {
            out[at++] = '%';
            out[at++] = HEX_UPPER[high];
            out[at++] = HEX_UPPER[low];
            index += 3;
        } else if (th_url_in_set(byte, keep, keep_len)) {
            out[at++] = (char)byte;
            index++;
        } else if (special_path && byte == '\\') {
            out[at++] = '/';
            index++;
        } else {
            out[at++] = '%';
            out[at++] = HEX_UPPER[byte >> 4];
            out[at++] = HEX_UPPER[byte & 0x0F];
            index++;
        }
    }
    PyObject *result = PyUnicode_DecodeUTF8(out, at, "strict"); /* out is pure ASCII by construction, so strict holds */
    PyMem_Free(out);
    return result; /* NULL only on the excluded decode-failure path */
}

PyObject *th_url_percent_encode_obj(PyObject *text, int set_id) {
    return percent_encode_obj(text, set_id, 0);
}

/* _url_percent_encode(text, set_id): the shim's per-component encoder, replacing urllib.parse.quote plus a preceding
   uppercase-escape sweep. A lone surrogate has no encoding, so this raises; the shim rewraps that UnicodeEncodeError.
 */
PyObject *turbohtml_url_percent_encode(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *text;
    int set_id;
    if (!PyArg_ParseTuple(args, "Ui", &text, &set_id)) {
        return NULL;
    }
    return th_url_percent_encode_obj(text, set_id);
}

/* Flush the decoded byte run to the UCS4 output as UTF-8 with U+FFFD replacement (urllib's errors="replace"), so an
   invalid sequence never fails; returns -1 with an error set only on the excluded allocation-failure path. */
static int decode_flush(const unsigned char *run, Py_ssize_t run_len, Py_UCS4 *out, Py_ssize_t *out_len) {
    if (run_len == 0) {
        return 0;
    }
    PyObject *piece = PyUnicode_DecodeUTF8((const char *)run, run_len, "replace");
    if (piece == NULL) { /* GCOVR_EXCL_BR_LINE: replace never raises on content, only on allocation */
        return -1;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int kind = PyUnicode_KIND(piece);
    const void *data = PyUnicode_DATA(piece);
    Py_ssize_t piece_len = PyUnicode_GET_LENGTH(piece);
    for (Py_ssize_t index = 0; index < piece_len; index++) {
        out[(*out_len)++] = PyUnicode_READ(kind, data, index);
    }
    Py_DECREF(piece);
    return 0;
}

/* th_url_percent_decode_obj(text): the per-component decoder body, exposed so the query normalizer and language filter
   can decode a key span without an argument tuple. It walks the string, turning a %XX inside an ASCII run into its byte
   and keeping any other ASCII char or non-ASCII code point verbatim, then UTF-8 decodes each ASCII byte run with U+FFFD
   replacement. A non-ASCII input char ends the current run, matching the ascii/non-ascii split unquote makes, so a raw
   code point (even a lone surrogate) survives unencoded. */
PyObject *th_url_percent_decode_obj(PyObject *arg) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(arg);
    if (PyUnicode_FindChar(arg, '%', 0, len, 1) == -1) {
        return Py_NewRef(arg);
    }
    int kind = PyUnicode_KIND(arg);
    const void *data = PyUnicode_DATA(arg);
    size_t span = (size_t)len;
    Py_UCS4 *out = PyMem_Malloc(span * sizeof(Py_UCS4)); /* decoding never grows the code-point count */
    unsigned char *run = PyMem_Malloc(span);
    if (out == NULL || run == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(out);              /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(run);              /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory();      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t out_len = 0;
    Py_ssize_t run_len = 0;
    Py_ssize_t index = 0;
    while (index < len) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, index);
        int high = ch == '%' && index + 2 < len ? hex_value(PyUnicode_READ(kind, data, index + 1)) : -1;
        int low = high >= 0 ? hex_value(PyUnicode_READ(kind, data, index + 2)) : -1;
        if (low >= 0) {
            run[run_len++] = (unsigned char)(high * 16 + low);
            index += 3;
        } else if (ch <= 0x7F) {
            run[run_len++] = (unsigned char)ch;
            index++;
        } else {
            if (decode_flush(run, run_len, out, &out_len) < 0) { /* GCOVR_EXCL_BR_LINE: replace only fails on alloc */
                PyMem_Free(out);                                 /* GCOVR_EXCL_LINE: allocation-failure path */
                PyMem_Free(run);                                 /* GCOVR_EXCL_LINE: allocation-failure path */
                return NULL;                                     /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            run_len = 0;
            out[out_len++] = ch;
            index++;
        }
    }
    PyObject *result = NULL;
    if (decode_flush(run, run_len, out, &out_len) == 0) { /* GCOVR_EXCL_BR_LINE: replace only fails on alloc */
        result = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, out, out_len);
    }
    PyMem_Free(out);
    PyMem_Free(run);
    return result; /* NULL only on the excluded flush- or build-failure path */
}

/* _url_percent_decode(text): the shim's per-component decoder, replacing urllib.parse.unquote. */
PyObject *turbohtml_url_percent_decode(PyObject *Py_UNUSED(module), PyObject *arg) {
    return th_url_percent_decode_obj(arg);
}

/* The bytes the basic parser removes from anywhere in the input (spec 4.4 step 2). Leading C0-or-space is stripped
   separately; these three are also excised mid-URL. An array probe, not a chained ||, keeps the branch gate stable. */
static int is_removed(Py_UCS4 ch) {
    static const Py_UCS4 removed[] = {'\t', '\n', '\r'};
    for (size_t index = 0; index < sizeof(removed) / sizeof(removed[0]); index++) {
        if (ch == removed[index]) {
            return 1;
        }
    }
    return 0;
}

static PyObject *span_str(const Py_UCS4 *work, Py_ssize_t start, Py_ssize_t end) {
    return PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, work + start, end - start);
}

/* One code-point read for both preprocessing loops. Routing every read of the input through a single site keeps the
   PyUnicode_READ width switch (its 1/2/4-byte arms) from multiplying across the loops under the -O0 coverage build. */
static Py_UCS4 input_char(int kind, const void *data, Py_ssize_t index) {
    return PyUnicode_READ(kind, data, index);
}

/* Decompose the authority work[start,end) into userinfo (before the last '@'), host, and port. A '['-led host is an
   IPv6 literal reported without its brackets; a host of only ASCII digits and dots is an IPv4 literal; anything else is
   a registered name. The kind tells the shim which hosts skip IDNA and the sanitizer which to reject as a literal, so
   this is a literal-shape test, not a full address parse -- IPv4/IPv6 canonicalization is a later step. */
void th_url_authority(const Py_UCS4 *work, Py_ssize_t start, Py_ssize_t end, th_authority *out) {
    out->user_start = start;
    Py_ssize_t at = -1;
    for (Py_ssize_t index = start; index < end; index++) {
        if (work[index] == '@') {
            at = index;
        }
    }
    Py_ssize_t info = start;
    if (at >= 0) {
        out->user_end = at;
        info = at + 1;
    } else {
        out->user_end = start;
    }
    out->has_port = 0;
    out->port_start = end;
    out->port_end = end;
    if (info < end && work[info] == '[') {
        out->kind = TH_HOST_IPV6;
        out->host_start = info + 1;
        Py_ssize_t close = end;
        for (Py_ssize_t index = info + 1; index < end; index++) {
            if (work[index] == ']') {
                close = index;
                break;
            }
        }
        out->host_end = close;
        if (close + 1 < end && work[close + 1] == ':') {
            out->has_port = 1;
            out->port_start = close + 2;
        }
        return;
    }
    out->host_start = info;
    out->host_end = end;
    for (Py_ssize_t index = info; index < end; index++) {
        if (work[index] == ':') {
            out->host_end = index;
            out->has_port = 1;
            out->port_start = index + 1;
            break;
        }
    }
    int numeric = out->host_end > out->host_start;
    for (Py_ssize_t index = out->host_start; index < out->host_end; index++) {
        Py_UCS4 ch = work[index];
        if (!((ch >= '0' && ch <= '9') || ch == '.')) {
            numeric = 0;
            break;
        }
    }
    out->kind = numeric ? TH_HOST_IPV4 : TH_HOST_REGNAME;
}

static int ipv6_parse(const Py_UCS4 *cp, Py_ssize_t len, uint16_t out[8]);
static PyObject *ipv6_serialize(const uint16_t pieces[8]);
static PyObject *domain_to_ascii(PyObject *host, int checked);
static PyObject *maybe_ipv4(PyObject *ascii);
static int host_ends_in_number(PyObject *ascii);
static int ipv4_number(const Py_UCS4 *cp, Py_ssize_t start, Py_ssize_t end, uint64_t *out);

static PyObject *ipv6_canonical(PyObject *host, int checked) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(host);
    int host_kind = PyUnicode_KIND(host);
    const void *data = PyUnicode_DATA(host);
    Py_UCS4 *cp = PyMem_Malloc(((size_t)len + 1) * sizeof(Py_UCS4));
    if (cp == NULL) {            /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        cp[index] = PyUnicode_READ(host_kind, data, index);
    }
    uint16_t pieces[8];
    int parsed = ipv6_parse(cp, len, pieces);
    PyObject *result = parsed    ? ipv6_serialize(pieces)
                       : checked ? Py_NewRef(Py_None)
                                 : PyObject_CallMethod(host, "lower", NULL);
    PyMem_Free(cp);
    return result;
}

PyObject *th_url_opaque_host_canonical(PyObject *host) {
    static const char forbidden[] = "\t\n\r #/:<>?@[\\]^|";
    int kind = PyUnicode_KIND(host);
    const void *data = PyUnicode_DATA(host);
    Py_ssize_t len = PyUnicode_GET_LENGTH(host);
    if (len > PTRDIFF_MAX / 12) { /* GCOVR_EXCL_BR_LINE: a Python str cannot reach this allocation limit */
        return PyErr_NoMemory();  /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t encoded = len;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, index);
        if (ch == 0 || (ch < 0x80 && memchr(forbidden, (char)ch, sizeof(forbidden) - 1) != NULL)) {
            PyErr_SetString(PyExc_ValueError, "host contains a forbidden host code point");
            return NULL;
        }
        if (ch >= 0xd800 && ch <= 0xdfff) {
            PyErr_Format(PyExc_ValueError,
                         "URL component %R has a character that cannot be percent-encoded: surrogates not allowed",
                         host);
            return NULL;
        }
        if (ch < 0x20 || ch == 0x7f) {
            encoded += 2;
        } else if (ch >= 0x80) {
            encoded += ch < 0x800 ? 5 : ch < 0x10000 ? 8 : 11;
        }
    }
    if (encoded == len) {
        return Py_NewRef(host);
    }
    PyObject *result = PyUnicode_New(encoded, 0x7f);
    if (result == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_UCS1 *out = PyUnicode_1BYTE_DATA(result);
    Py_ssize_t at = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, index);
        if (ch >= 0x20 && ch < 0x7f) {
            out[at++] = (Py_UCS1)ch;
            continue;
        }
        unsigned char utf8[4];
        int count;
        if (ch < 0x80) {
            utf8[0] = (unsigned char)ch;
            count = 1;
        } else if (ch < 0x800) {
            utf8[0] = 0xc0 | (ch >> 6);
            utf8[1] = 0x80 | (ch & 0x3f);
            count = 2;
        } else if (ch < 0x10000) {
            utf8[0] = 0xe0 | (ch >> 12);
            utf8[1] = 0x80 | ((ch >> 6) & 0x3f);
            utf8[2] = 0x80 | (ch & 0x3f);
            count = 3;
        } else {
            utf8[0] = 0xf0 | (ch >> 18);
            utf8[1] = 0x80 | ((ch >> 12) & 0x3f);
            utf8[2] = 0x80 | ((ch >> 6) & 0x3f);
            utf8[3] = 0x80 | (ch & 0x3f);
            count = 4;
        }
        for (int byte_index = 0; byte_index < count; byte_index++) {
            unsigned char byte = utf8[byte_index];
            out[at++] = '%';
            out[at++] = HEX_UPPER[byte >> 4];
            out[at++] = HEX_UPPER[byte & 0x0f];
        }
    }
    return result;
}

static PyObject *host_canonical(PyObject *host, int kind, int checked) {
    if (kind == TH_HOST_IPV6) {
        return ipv6_canonical(host, checked);
    }
    if (checked && PyUnicode_IS_ASCII(host)) {
        const char *bytes = (const char *)PyUnicode_1BYTE_DATA(host);
        Py_ssize_t length = PyUnicode_GET_LENGTH(host);
        unsigned char last = (unsigned char)(bytes[length - 1] | 0x20);
        if (last >= 'g' && last <= 'z' && last != 'x') {
            Py_ssize_t index = 0;
            for (; index < length; index++) {
                unsigned char ch = (unsigned char)bytes[index];
                unsigned char lower = (unsigned char)(ch | 0x20);
                if (!((lower >= 'a' && lower <= 'z') || (ch >= '0' && ch <= '9') || ch == '-' || ch == '.' ||
                      ch == '_')) {
                    break;
                }
            }
            if (index == length) {
                return PyObject_CallMethod(host, "lower", NULL);
            }
        }
    }
    PyObject *decoded = th_url_percent_decode_obj(host);
    if (decoded == NULL) { /* GCOVR_EXCL_BR_LINE: decode only fails on the excluded allocation path */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *ascii = domain_to_ascii(decoded, checked);
    Py_DECREF(decoded);
    if (ascii == NULL) {
        return NULL;
    }
    PyObject *ipv4 = maybe_ipv4(ascii);
    if (ipv4 != NULL) {
        Py_DECREF(ascii);
        return ipv4;
    }
    if (PyErr_Occurred()) {
        Py_DECREF(ascii);
        return NULL;
    }
    if (checked && host_ends_in_number(ascii)) {
        Py_DECREF(ascii);
        PyErr_SetString(PyExc_ValueError, "invalid IPv4 host");
        return NULL;
    }
    return ascii;
}

PyObject *th_url_host_canonical(PyObject *host, int kind) {
    return host_canonical(host, kind, 0);
}

PyObject *th_url_host_canonical_checked(PyObject *host, int kind) {
    return host_canonical(host, kind, 1);
}

static int ipv4_in_ipv6_parse(const Py_UCS4 *cp, Py_ssize_t len, uint16_t out[2]) {
    uint8_t octets[4];
    Py_ssize_t index = 0;
    for (int part = 0; part < 4; part++) {
        if (index == len || cp[index] < '0' || cp[index] > '9') {
            return 0;
        }
        int value = 0;
        int digits = 0;
        while (index < len && cp[index] >= '0' && cp[index] <= '9') {
            if (digits && value == 0) {
                return 0;
            }
            value = value * 10 + (int)(cp[index++] - '0');
            if (value > 255) {
                return 0;
            }
            digits++;
        }
        octets[part] = (uint8_t)value;
        if (part < 3) {
            if (index == len || cp[index] != '.') {
                return 0;
            }
            index++;
        }
    }
    if (index != len) {
        return 0;
    }
    out[0] = (uint16_t)((octets[0] << 8) | octets[1]);
    out[1] = (uint16_t)((octets[2] << 8) | octets[3]);
    return 1;
}

static int ipv6_parse(const Py_UCS4 *cp, Py_ssize_t len, uint16_t out[8]) {
    for (int index = 0; index < 8; index++) {
        out[index] = 0;
    }
    if (len == 0) {
        return 0;
    }
    int piece = 0;
    int compress = -1;
    Py_ssize_t index = 0;
    if (cp[0] == ':') {
        if (len < 2 || cp[1] != ':') {
            return 0; /* a lone leading ':' is not the "::" compressor */
        }
        index = 2;
        compress = 0;
    }
    while (index < len) {
        if (piece == 8) {
            return 0; /* more than eight pieces */
        }
        if (cp[index] == ':') {
            if (compress >= 0) {
                return 0; /* a second "::" */
            }
            index++;
            compress = piece;
            continue;
        }
        uint32_t value = 0;
        int length = 0;
        while (length < 4 && index < len) {
            int digit = hex_value(cp[index]);
            if (digit < 0) {
                break;
            }
            value = value * 16 + (uint32_t)digit;
            index++;
            length++;
        }
        if (length == 0) {
            return 0; /* a group with no hex digit (a '.' tail or stray byte) */
        }
        if (index < len && cp[index] == '.') {
            if (piece > 6 || !ipv4_in_ipv6_parse(cp + index - length, len - index + length, out + piece)) {
                return 0;
            }
            piece += 2;
            break;
        }
        out[piece++] = (uint16_t)value;
        if (index == len) {
            break;
        }
        if (cp[index] != ':') {
            return 0;
        }
        index++;
        if (index == len) {
            return 0; /* a trailing ':' with no group after it */
        }
    }
    if (compress >= 0) {
        int swaps = piece - compress;
        int at = 8; /* swaps <= piece <= 8, so swaps reaches 0 before at does */
        while (swaps > 0) {
            uint16_t tmp = out[at - 1];
            out[at - 1] = out[compress + swaps - 1];
            out[compress + swaps - 1] = tmp;
            at--;
            swaps--;
        }
    } else if (piece != 8) {
        return 0; /* no compressor, so all eight pieces must be present */
    }
    return 1;
}

/* The WHATWG IPv6 serializer (https://url.spec.whatwg.org/#concept-ipv6-serializer). */
static PyObject *ipv6_serialize(const uint16_t pieces[8]) {
    int best_start = -1;
    int best_len = 0;
    int run_start = -1;
    int run_len = 0;
    for (int index = 0; index < 8; index++) {
        if (pieces[index] != 0) {
            run_start = -1;
            run_len = 0;
            continue;
        }
        if (run_start < 0) {
            run_start = index;
        }
        run_len++;
        if (run_len > best_len) {
            best_len = run_len;
            best_start = run_start;
        }
    }
    int compress = best_len >= 2 ? best_start : -1;
    static const char hex[] = "0123456789abcdef";
    char buf[8 * 5]; /* eight pieces of up to four hex digits, each followed by at most one ':' */
    int at = 0;
    int ignore_zeros = 0;
    for (int index = 0; index < 8; index++) {
        if (ignore_zeros && pieces[index] == 0) {
            continue;
        }
        ignore_zeros = 0;
        if (index == compress) {
            buf[at++] = ':';
            if (index == 0) {
                buf[at++] = ':';
            }
            ignore_zeros = 1;
            continue;
        }
        unsigned piece = pieces[index];
        unsigned digits = 1;
        while (digits < 4 && (piece >> (4U * digits)) != 0) {
            digits++;
        }
        while (digits > 0) {
            digits--;
            buf[at++] = hex[(piece >> (4U * digits)) & 0xFU];
        }
        if (index != 7) {
            buf[at++] = ':';
        }
    }
    return PyUnicode_FromStringAndSize(buf, at);
}

/* The crawl normalizer retains invalid Unicode hosts; the web cleaner rejects them. */
static PyObject *domain_to_ascii(PyObject *host, int checked) {
    if (PyUnicode_IS_ASCII(host)) {
        return PyObject_CallMethod(host, "lower", NULL);
    }
    int too_long;
    PyObject *encoded = th_url_to_ascii(host, &too_long);
    if (encoded != NULL) {
        if (PyUnicode_GET_LENGTH(encoded) == 0) {
            Py_DECREF(encoded);
            PyErr_SetString(PyExc_ValueError, "host maps to an empty domain");
            return NULL;
        }
        return encoded;
    }
    if (!PyErr_ExceptionMatches(PyExc_ValueError)) { /* GCOVR_EXCL_BR_LINE: ToASCII raises nothing else */
        return NULL;                                 /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (checked || too_long) {
        return NULL;
    }
    PyErr_Clear();
    return PyObject_CallMethod(host, "lower", NULL);
}

static int host_ends_in_number(PyObject *ascii) {
    Py_ssize_t end = PyUnicode_GET_LENGTH(ascii);
    if (end > 1 && PyUnicode_READ_CHAR(ascii, end - 1) == '.') {
        end--;
    }
    if (end == 0) { /* GCOVR_EXCL_BR_LINE: clean_url rejects an empty host before canonicalization */
        return 0;   /* GCOVR_EXCL_LINE: empty hosts never reach this helper */
    }
    Py_UCS4 last = PyUnicode_READ_CHAR(ascii, end - 1);
    if (!((last >= '0' && last <= '9') || (last >= 'a' && last <= 'f') || last == 'x')) {
        return 0;
    }
    Py_ssize_t start = end;
    while (start > 0 &&
           PyUnicode_READ_CHAR(ascii, start - 1) != '.') { /* GCOVR_EXCL_BR_LINE: checked hosts contain a dot */
        start--;
    }
    int decimal = 1;
    for (Py_ssize_t index = start; index < end; index++) {
        Py_UCS4 ch = PyUnicode_READ_CHAR(ascii, index);
        decimal &= ch >= '0' && ch <= '9';
    }
    if (decimal) {
        return 1;
    }
    if (end - start < 2 || PyUnicode_READ_CHAR(ascii, start) != '0' || PyUnicode_READ_CHAR(ascii, start + 1) != 'x') {
        return 0;
    }
    for (Py_ssize_t index = start + 2; index < end; index++) {
        if (hex_value(PyUnicode_READ_CHAR(ascii, index)) < 0) {
            return 0;
        }
    }
    return 1;
}

/* The dotted-decimal form of `ascii` read by the WHATWG IPv4 parser (https://url.spec.whatwg.org/#concept-ipv4-parser),
   or NULL with no error set when it is not an address, so the caller keeps the domain. Reject forbidden domain
   characters before a serialization can reinterpret them as component delimiters. */
static PyObject *maybe_ipv4(PyObject *ascii) {
    static const unsigned char FORBIDDEN_DOMAIN[128] = {
        1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
        1, 0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 1, 0, 1, 1,
        1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 1,
    };
    Py_ssize_t len = PyUnicode_GET_LENGTH(ascii);
    if (len == 0) {
        return NULL;
    }
    int kind = PyUnicode_KIND(ascii);
    const void *data = PyUnicode_DATA(ascii);
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 codepoint = PyUnicode_READ(kind, data, index);
        if (codepoint < 0x80 && FORBIDDEN_DOMAIN[codepoint]) {
            PyErr_SetString(PyExc_ValueError, "host contains a forbidden domain code point");
            return NULL;
        }
    }
    Py_UCS4 first = PyUnicode_READ(kind, data, 0);
    if (first < '0' || first > '9') {
        return NULL;
    }
    Py_UCS4 *cp = PyMem_Malloc((size_t)len * sizeof(Py_UCS4));
    if (cp == NULL) {            /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        cp[index] = PyUnicode_READ(kind, data, index);
    }
    Py_ssize_t part_start[5];
    Py_ssize_t part_end[5];
    int count = 0;
    int too_many = 0;
    Py_ssize_t segment = 0;
    for (Py_ssize_t index = 0; index <= len; index++) {
        if (index != len && cp[index] != '.') {
            continue;
        }
        if (count == 5) {
            too_many = 1;
            break;
        }
        part_start[count] = segment;
        part_end[count] = index;
        count++;
        segment = index + 1;
    }
    if (!too_many && count > 1 && part_end[count - 1] == part_start[count - 1]) {
        count--; /* a single trailing dot, "1.2.3.4.", drops its empty final part */
    }
    uint64_t numbers[4] = {0};
    int ok = !too_many && count <= 4;
    for (int part = 0; ok && part < count; part++) {
        ok = ipv4_number(cp, part_start[part], part_end[part], &numbers[part]);
    }
    PyMem_Free(cp);
    if (!ok) {
        return NULL;
    }
    for (int part = 0; part < count - 1; part++) {
        if (numbers[part] > 255) {
            return NULL; /* every part but the last is a single octet */
        }
    }
    uint64_t limit = 1;
    for (int octet = 0; octet < 5 - count; octet++) {
        limit *= 256;
    }
    if (numbers[count - 1] >= limit) {
        return NULL; /* the last part fills the remaining octets, so it is bounded by 256^(5-count) */
    }
    uint32_t address = (uint32_t)numbers[count - 1];
    for (int part = 0; part < count - 1; part++) {
        address += (uint32_t)numbers[part] << (8 * (3 - part));
    }
    char buf[16];
    return PyUnicode_FromStringAndSize(buf, snprintf(buf, sizeof(buf), "%u.%u.%u.%u", (unsigned)(address >> 24 & 0xFF),
                                                     (unsigned)(address >> 16 & 0xFF), (unsigned)(address >> 8 & 0xFF),
                                                     (unsigned)(address & 0xFF)));
}

/* The WHATWG IPv4 number parser (https://url.spec.whatwg.org/#ipv4-number-parser), returning 1 with *out set. The
   caller lowercases the host first, so only the lowercase "0x" prefix appears. */
static int ipv4_number(const Py_UCS4 *cp, Py_ssize_t start, Py_ssize_t end, uint64_t *out) {
    Py_ssize_t len = end - start;
    if (len == 0) {
        return 0;
    }
    int radix = 10;
    Py_ssize_t index = start;
    if (len >= 2 && cp[start] == '0' && cp[start + 1] == 'x') {
        radix = 16;
        index = start + 2;
    } else if (len >= 2 && cp[start] == '0') {
        radix = 8;
        index = start + 1;
    }
    uint64_t value = 0;
    for (; index < end; index++) {
        int digit = hex_value(cp[index]); /* 0-15 or -1; the radix check rejects a digit the base does not allow */
        if (digit < 0 || digit >= radix) {
            return 0;
        }
        value = value * (uint64_t)radix + (uint64_t)digit;
        if (value > 0xFFFFFFFFULL) {
            return 0; /* a single IPv4 number never exceeds the 32-bit address space */
        }
    }
    *out = value; /* an all-prefix part ("0", "0x") leaves value 0, the empty-after-prefix number */
    return 1;
}

static int host_may_be_ipv4(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t end) {
    for (Py_ssize_t index = start; index < end; index++) {
        if (value[index] == '%' || value[index] >= 0x80) {
            return 1;
        }
    }
    Py_ssize_t stop = value[end - 1] == '.' ? end - 1 : end;
    Py_ssize_t label = stop;
    while (label > start && value[label - 1] != '.') {
        label--;
    }
    if (label == stop) {
        return 0;
    }
    int decimal = 1;
    for (Py_ssize_t index = label; index < stop; index++) {
        decimal &= value[index] >= '0' && value[index] <= '9';
    }
    if (decimal) {
        return 1;
    }
    if (stop - label < 2 || value[label] != '0' || (value[label + 1] | 0x20) != 'x') {
        return 0;
    }
    for (Py_ssize_t index = label + 2; index < stop; index++) {
        if (hex_value(value[index]) < 0) {
            return 0;
        }
    }
    return 1;
}

int th_url_host_may_end_in_number(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t end) {
    Py_ssize_t stop = end > start && value[end - 1] == '.' ? end - 1 : end;
    if (stop == start) {
        return 0;
    }
    Py_UCS4 last = lower_ascii(value[stop - 1]);
    if (last >= 'g' && last <= 'z' && last != 'x') {
        return 0;
    }
    Py_ssize_t label = stop;
    while (label > start && value[label - 1] != '.') {
        label--;
    }
    return label < stop && host_may_be_ipv4(value, label, stop);
}

/* The host buf[start,end) read the way the WHATWG host parser reads a special scheme's: percent-decoded, mapped to
   ASCII, then parsed as an IPv4 address when it ends in a number. Returns 1 with *out the dotted-decimal address, 0
   with *out the ASCII registered name, 2 for a host the parser rejects (a forbidden code point, a failed mapping, or a
   number that is no address), or -1 with an error set. */
static int url_host_ipv4(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end, PyObject **out) {
    PyObject *raw = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, buf + start, end - start);
    if (raw == NULL) { /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *decoded = th_url_percent_decode_obj(raw);
    Py_DECREF(raw);
    if (decoded == NULL) { /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *ascii = domain_to_ascii(decoded, 1);
    Py_DECREF(decoded);
    if (ascii == NULL) {
        if (!PyErr_ExceptionMatches(PyExc_ValueError)) { /* GCOVR_EXCL_LINE: ToASCII raises nothing else */
            return -1;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyErr_Clear();
        return 2;
    }
    PyObject *ipv4 = maybe_ipv4(ascii);
    if (ipv4 != NULL) {
        Py_DECREF(ascii);
        *out = ipv4;
        return 1;
    }
    if (PyErr_Occurred()) {
        if (!PyErr_ExceptionMatches(PyExc_ValueError)) { /* GCOVR_EXCL_LINE: allocation-failure path */
            Py_DECREF(ascii);                            /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyErr_Clear();
        Py_DECREF(ascii);
        return 2;
    }
    if (host_ends_in_number(ascii)) {
        Py_DECREF(ascii);
        return 2;
    }
    *out = ascii;
    return 0;
}

static int url_scheme_special(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end);
static int url_slash(Py_UCS4 ch, int special);
static Py_ssize_t authority_end(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t len, int special,
                                int host_brackets_only);

/* _url_split(url) -> (scheme, netloc, path, query, fragment, userinfo, host, port, has_port, host_kind). scheme is
   lowercased; the host is the bracket-stripped ASCII span; every other component is the verbatim slice. Raises
   ValueError on an authority with an unbalanced '['/']' pair. The shim guarantees a str argument, as the other _html
   entry points assume. */
int th_url_split(PyObject *arg, th_url_parts *out, int host_brackets_only) {
    Py_ssize_t raw_len = PyUnicode_GET_LENGTH(arg);
    int kind = PyUnicode_KIND(arg);
    const void *data = PyUnicode_DATA(arg);
    Py_UCS4 *work = PyMem_Malloc((size_t)(raw_len + 1) * sizeof(Py_UCS4));
    if (work == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE */
    }
    Py_ssize_t read = 0;
    while (read < raw_len && input_char(kind, data, read) <= 0x20) {
        read++;
    }
    while (read < raw_len && input_char(kind, data, raw_len - 1) <= 0x20) {
        raw_len--;
    }
    Py_ssize_t len = 0;
    for (; read < raw_len; read++) {
        Py_UCS4 ch = input_char(kind, data, read);
        if (!is_removed(ch)) {
            work[len++] = ch;
        }
    }
    Py_ssize_t scheme_end = th_url_scheme_colon(work, 0, len);
    for (Py_ssize_t index = 0; index < scheme_end; index++) {
        work[index] |= 0x20; /* scheme chars are ASCII; |0x20 lowercases a letter and is identity on a digit or +-. */
    }
    int network_path = scheme_end < 0 && len >= 2 && url_slash(work[0], 1) && url_slash(work[1], 1);
    int special = network_path || (scheme_end > 0 && url_scheme_special(work, 0, scheme_end));
    int file_scheme = special && scheme_end == 4 && work[0] == 'f';
    Py_ssize_t body = scheme_end >= 0 ? scheme_end + 1 : 0;
    Py_ssize_t netloc_start = body;
    Py_ssize_t netloc_end = body;
    Py_ssize_t rem = body;
    if (body + 1 < len && url_slash(work[body], special) && url_slash(work[body + 1], special)) {
        netloc_start = body + 2;
        netloc_end = authority_end(work, netloc_start, len, special, host_brackets_only);
        rem = netloc_end;
        if (netloc_end < 0) {
            PyMem_Free(work);
            PyErr_SetString(PyExc_ValueError, "Invalid IPv6 URL");
            return -1;
        }
    }
    if (special && !file_scheme && netloc_start == netloc_end) {
        Py_ssize_t host_start = rem;
        while (host_start < len && url_slash(work[host_start], 1)) {
            host_start++;
        }
        if (host_start < len && work[host_start] != '?' && work[host_start] != '#') {
            netloc_start = host_start;
            netloc_end = authority_end(work, host_start, len, 1, host_brackets_only);
            if (netloc_end < 0) {
                PyMem_Free(work);
                PyErr_SetString(PyExc_ValueError, "Invalid IPv6 URL");
                return -1;
            }
            rem = netloc_end;
        }
    }
    Py_ssize_t hash = -1;
    for (Py_ssize_t index = rem; index < len; index++) {
        if (work[index] == '#') {
            hash = index;
            break;
        }
    }
    Py_ssize_t url_end = hash >= 0 ? hash : len;
    Py_ssize_t frag_start = hash >= 0 ? hash + 1 : len;
    Py_ssize_t query_at = -1;
    for (Py_ssize_t index = rem; index < url_end; index++) {
        if (work[index] == '?') {
            query_at = index;
            break;
        }
    }
    Py_ssize_t path_end = query_at >= 0 ? query_at : url_end;
    Py_ssize_t query_start = query_at >= 0 ? query_at + 1 : url_end;
    if (file_scheme && netloc_end - netloc_start == 2 && is_ascii_alpha(work[netloc_start]) &&
        (work[netloc_start + 1] == ':' || work[netloc_start + 1] == '|')) {
        rem = netloc_start - 1;
        netloc_end = netloc_start;
    }
    th_authority auth;
    th_url_authority(work, netloc_start, netloc_end, &auth);
    if (host_brackets_only && auth.kind == TH_HOST_IPV6 && auth.host_end + 1 < netloc_end &&
        work[auth.host_end + 1] != ':') {
        PyMem_Free(work);
        PyErr_SetString(PyExc_ValueError, "Invalid IPv6 URL");
        return -1;
    }
    if (auth.host_start == auth.host_end && auth.host_start > netloc_start && work[auth.host_start - 1] == '@') {
        PyMem_Free(work);
        PyErr_SetString(PyExc_ValueError, "missing host after credentials");
        return -1;
    }
    Py_ssize_t spans[8][2] = {
        {0, scheme_end >= 0 ? scheme_end : 0},
        {netloc_start, netloc_end},
        {rem, path_end},
        {query_start, url_end},
        {frag_start, len},
        {auth.user_start, auth.user_end},
        {auth.host_start, auth.host_end},
        {auth.port_start, auth.port_end},
    };
    for (int index = 0; index < TH_URL_PART_COUNT; index++) {
        out->part[index] = span_str(work, spans[index][0], spans[index][1]);
        if (out->part[index] == NULL) {      /* GCOVR_EXCL_BR_LINE: only span_str allocation can fail */
            while (index-- > 0) {            /* GCOVR_EXCL_LINE: allocation-failure unwind */
                Py_DECREF(out->part[index]); /* GCOVR_EXCL_LINE */
            } /* GCOVR_EXCL_LINE */
            PyMem_Free(work); /* GCOVR_EXCL_LINE */
            return -1;        /* GCOVR_EXCL_LINE */
        }
    }
    out->has_authority = netloc_start > body || netloc_end > netloc_start;
    out->has_port = auth.has_port;
    out->has_query = query_at >= 0;
    out->has_fragment = hash >= 0;
    out->kind = auth.kind;
    out->special = special;
    out->opaque_host = scheme_end > 0 && !special;
    PyMem_Free(work);
    return 0;
}

void th_url_parts_clear(th_url_parts *parts) {
    for (int index = 0; index < TH_URL_PART_COUNT; index++) {
        Py_DECREF(parts->part[index]);
    }
}

PyObject *turbohtml_url_split(PyObject *Py_UNUSED(module), PyObject *arg) {
    th_url_parts parts;
    if (th_url_split(arg, &parts, 0) < 0) {
        return NULL;
    }
    PyObject *result =
        Py_BuildValue("(OOOOOOOONi)", parts.part[0], parts.part[1], parts.part[2], parts.part[3], parts.part[4],
                      parts.part[5], parts.part[6], parts.part[7], PyBool_FromLong(parts.has_port), parts.kind);
    th_url_parts_clear(&parts);
    return result;
}

/* The schemes RFC 3986 relative resolution applies to, urllib's uses_relative list minus the empty scheme (the caller
   short-circuits that on truthiness). A reference whose scheme equals the base's but is absent from this set is
   returned verbatim, the "opaque" reference urllib's urljoin leaves alone. Membership is a short linear scan; the list
   is tiny and the compared scheme is already lowercased. */
static const char *const URL_RELATIVE_SCHEMES[] = {
    "ftp",  "http",  "gopher", "nntp",     "imap", "wais", "file",    "https", "shttp", "mms",
    "rtsp", "rtsps", "rtspu",  "prospero", "sftp", "svn",  "svn+ssh", "ws",    "wss",
};

/* A URL broken into the five RFC 3986 components with a present/absent flag on each optional one, the split urljoin
   resolves a reference against a base with. Unlike turbohtml_url_split this keeps the authority verbatim (no host
   classification) and records whether the query and fragment delimiters were present, since the empty-path branch
   distinguishes a bare "?" from a missing query. The buffer is the preprocessed code points every span indexes. */
typedef struct {
    Py_UCS4 *buf;
    int has_scheme;
    Py_ssize_t scheme_start, scheme_end;
    int has_netloc;
    Py_ssize_t netloc_start, netloc_end;
    Py_ssize_t path_start, path_end;
    int has_query;
    Py_ssize_t query_start, query_end;
    int has_fragment;
    Py_ssize_t fragment_start, fragment_end;
} url_ref;

/* Split `src` into a url_ref the way urllib's _urlsplit bounds the components: strip the leading C0-or-space and every
   tab, newline, and carriage return, read a scheme when a leading letter runs to the first ':' over scheme characters,
   an authority after '//', and the query and fragment at the first '?' and '#'. Owns a freshly allocated buffer stored
   in `out->buf`. Returns -1 with a ValueError on unbalanced host brackets, allowing brackets before the last '@'. A
   schemeless reference inherits `special_hint`, the base's specialness. */
static int parse_ref(PyObject *src, url_ref *out, int special_hint, int raw) {
    Py_ssize_t raw_len = PyUnicode_GET_LENGTH(src);
    int kind = PyUnicode_KIND(src);
    const void *data = PyUnicode_DATA(src);
    Py_UCS4 *buf = PyMem_Malloc((size_t)(raw_len + 1) * sizeof(Py_UCS4));
    if (buf == NULL) {    /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t len = 0;
    if (raw) {
        for (Py_ssize_t index = 0; index < raw_len; index++) {
            buf[len++] = input_char(kind, data, index);
        }
    } else {
        Py_ssize_t read = 0;
        while (read < raw_len && input_char(kind, data, read) <= 0x20) {
            read++;
        }
        for (; read < raw_len; read++) {
            Py_UCS4 ch = input_char(kind, data, read);
            if (!is_removed(ch)) {
                buf[len++] = ch;
            }
        }
    }
    out->buf = buf;
    out->has_scheme = 0;
    out->scheme_start = out->scheme_end = 0;
    out->netloc_start = out->netloc_end = 0;
    out->query_start = out->query_end = 0;
    out->fragment_start = out->fragment_end = 0;
    Py_ssize_t rest = 0;
    Py_ssize_t colon = th_url_scheme_colon(buf, 0, len);
    if (colon > 0) {
        if (!raw) {
            for (Py_ssize_t index = 0; index < colon; index++) {
                buf[index] |= 0x20; /* scheme chars are ASCII; |0x20 lowercases a letter, identity on a digit or +-. */
            }
        }
        out->has_scheme = 1;
        out->scheme_start = 0;
        out->scheme_end = colon;
        rest = colon + 1;
    }
    out->has_netloc = 0;
    int special = out->has_scheme ? url_scheme_special(buf, out->scheme_start, out->scheme_end) : special_hint;
    if (rest + 1 < len && url_slash(buf[rest], special) && url_slash(buf[rest + 1], special)) {
        Py_ssize_t netloc_start = rest + 2;
        Py_ssize_t netloc_end = authority_end(buf, netloc_start, len, special, 0);
        if (netloc_end < 0) {
            netloc_end = authority_end(buf, netloc_start, len, special, 1);
            if (netloc_end < 0) {
                PyMem_Free(buf);
                PyErr_SetString(PyExc_ValueError, "Invalid IPv6 URL");
                return -1;
            }
        }
        out->has_netloc = 1;
        out->netloc_start = netloc_start;
        out->netloc_end = netloc_end;
        rest = netloc_end;
    }
    Py_ssize_t body_end = len;
    out->has_fragment = 0;
    for (Py_ssize_t index = rest; index < len; index++) {
        if (buf[index] == '#') {
            out->has_fragment = 1;
            out->fragment_start = index + 1;
            out->fragment_end = len;
            body_end = index;
            break;
        }
    }
    out->has_query = 0;
    Py_ssize_t path_end = body_end;
    for (Py_ssize_t index = rest; index < body_end; index++) {
        if (buf[index] == '?') {
            out->has_query = 1;
            out->query_start = index + 1;
            out->query_end = body_end;
            path_end = index;
            break;
        }
    }
    out->path_start = rest;
    out->path_end = path_end;
    return 0;
}

/* Whether the lowercased scheme span equals `scheme`, the two-string equality the reference-vs-base comparison and the
   uses_relative membership scan need. */
static int scheme_eq(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end, const char *scheme) {
    for (Py_ssize_t index = start; index < end; index++) {
        if (scheme[index - start] == '\0' || buf[index] != (Py_UCS4)(unsigned char)scheme[index - start]) {
            return 0;
        }
    }
    return scheme[end - start] == '\0';
}

/* Whether two spans hold the same code points, the reference-scheme-equals-base-scheme test the join guard runs. */
static int spans_equal(const Py_UCS4 *left, Py_ssize_t left_start, Py_ssize_t left_end, const Py_UCS4 *right,
                       Py_ssize_t right_start, Py_ssize_t right_end) {
    if (left_end - left_start != right_end - right_start) {
        return 0;
    }
    for (Py_ssize_t offset = 0; offset < left_end - left_start; offset++) {
        if (left[left_start + offset] != right[right_start + offset]) {
            return 0;
        }
    }
    return 1;
}

static int scheme_is_relative(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end) {
    for (size_t index = 0; index < sizeof(URL_RELATIVE_SCHEMES) / sizeof(URL_RELATIVE_SCHEMES[0]); index++) {
        if (scheme_eq(buf, start, end, URL_RELATIVE_SCHEMES[index])) {
            return 1;
        }
    }
    return 0;
}

/* Whether the segment buf[start,end) is the literal `text`, the "." / ".." test dot-segment resolution runs. */
static int segment_eq(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end, const char *text) {
    Py_ssize_t text_len = (Py_ssize_t)strlen(text);
    if (end - start != text_len) {
        return 0;
    }
    for (Py_ssize_t index = 0; index < text_len; index++) {
        if (buf[start + index] != (Py_UCS4)(unsigned char)text[index]) {
            return 0;
        }
    }
    return 1;
}

typedef struct {
    const Py_UCS4 *buf;
    Py_ssize_t start, end;
} url_seg;

/* Split buf[start,end) on '/' into `out`, returning the segment count; an empty span is one empty segment, matching
   Python's "".split('/') == [''], so a trailing '/' yields a trailing empty segment. `out` holds at most end-start+1.
 */
static Py_ssize_t split_segments(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end, int special, url_seg *out) {
    Py_ssize_t count = 0;
    Py_ssize_t segment_start = start;
    for (Py_ssize_t index = start; index < end; index++) {
        if (url_slash(buf[index], special)) {
            out[count++] = (url_seg){buf, segment_start, index};
            segment_start = index + 1;
        }
    }
    out[count++] = (url_seg){buf, segment_start, end};
    return count;
}

/* 1 for a single-dot path segment, 2 for a double-dot one, 0 for any other segment. %2e reads as a dot in any case in
   every scheme, so "%2E%2e" is a double-dot segment (https://url.spec.whatwg.org/#single-dot-path-segment). */
static int url_dot_candidate(const url_seg *segment) {
    return segment->start < segment->end &&
           (segment->buf[segment->start] == '.' || segment->buf[segment->start] == '%');
}

static int url_dot_segment(const url_seg *segment) {
    const Py_UCS4 *buf = segment->buf;
    Py_ssize_t index = segment->start;
    int dots = 0;
    while (index < segment->end && dots < 2) {
        if (buf[index] == '.') {
            index++;
        } else if (index + 2 < segment->end && buf[index] == '%' && buf[index + 1] == '2' &&
                   (buf[index + 2] | 0x20) == 'e') {
            index += 3;
        } else {
            break;
        }
        dots++;
    }
    return index == segment->end ? dots : 0;
}

/* Resolve the relative reference path against the base path (RFC 3986 5.2.3 merge plus 5.2.4 remove_dot_segments, in
   urllib's segment-list form) into `out`, returning its length. `scratch` holds the working segment lists, sized for
   both paths' segments. The merge drops the base's trailing non-directory segment, joins on a rooted reference path or
   splices a relative one onto the base directory (collapsing the redundant empty segments urllib's filter removes),
   then walks the segments popping ".." and dropping ".". */
static Py_ssize_t merge_path(const url_ref *base, const url_ref *ref, url_seg *scratch, url_seg *resolved, Py_UCS4 *out,
                             int preserve_slashes, int c14n, int special, int keep_root) {
    int ref_absolute = url_slash(ref->buf[ref->path_start], special); /* the caller only merges a non-empty path */
    Py_ssize_t total;
    if (ref_absolute) {
        total = split_segments(ref->buf, ref->path_start, ref->path_end, special, scratch);
    } else {
        total = split_segments(base->buf, base->path_start, base->path_end, special, scratch);
        if (c14n && base->path_start == base->path_end && !base->has_netloc) {
            total = 0;
        }
        if (total > 0 && (preserve_slashes || scratch[total - 1].end > scratch[total - 1].start)) {
            total--; /* the base's last segment is a file, not a directory, so the reference replaces it */
        }
        total += split_segments(ref->buf, ref->path_start, ref->path_end, special, scratch + total);
        if (!preserve_slashes &&
            total > 2) { /* drop the empty interior segments a splice would re-join into redundant slashes */
            Py_ssize_t write = 1;
            for (Py_ssize_t index = 1; index < total - 1; index++) {
                if (scratch[index].end > scratch[index].start) {
                    scratch[write++] = scratch[index];
                }
            }
            scratch[write++] = scratch[total - 1];
            total = write;
        }
    }
    int last_is_dot = url_dot_candidate(&scratch[total - 1]) && url_dot_segment(&scratch[total - 1]) != 0;
    Py_ssize_t kept = 0;
    int rooted_base = base->path_start < base->path_end && url_slash(base->buf[base->path_start], special);
    Py_ssize_t floor =
        (keep_root && ref_absolute) || ((preserve_slashes || c14n) && (ref_absolute || rooted_base)) ? 1 : 0;
    for (Py_ssize_t index = 0; index < total; index++) {
        url_seg segment = scratch[index];
        int dot = url_dot_candidate(&segment) ? url_dot_segment(&segment) : 0;
        if (dot == 2) {
            if (kept > floor && (!c14n || !segment_eq(resolved[kept - 1].buf, resolved[kept - 1].start,
                                                      resolved[kept - 1].end, ".."))) {
                kept--;
            } else if (c14n && floor == 0) {
                resolved[kept++] = segment;
            }
        } else if (dot != 1) {
            resolved[kept++] = segment;
        }
    }
    if (last_is_dot) {
        resolved[kept++] = (url_seg){base->buf, 0, 0}; /* a trailing "." or ".." leaves the resolved path a directory */
    }
    Py_ssize_t at = 0;
    for (Py_ssize_t index = 0; index < kept; index++) {
        if (index > 0) {
            out[at++] = '/';
        }
        for (Py_ssize_t cursor = resolved[index].start; cursor < resolved[index].end; cursor++) {
            out[at++] = resolved[index].buf[cursor];
        }
    }
    if (at == 0 && !c14n) {
        out[at++] = '/'; /* an empty join serializes as the root, urllib's "'/'.join(...) or '/'" */
    }
    return at;
}

/* Serialize the resolved components (urllib's _urlunsplit, restricted to the cases reference resolution reaches: a base
   always carries a scheme and, in practice, an authority, so the no-authority path with a "//"-leading body never
   arises). Copies the scheme, "//" + authority, path, "?" + query, and "#" + fragment into one allocation. */
static PyObject *build_url(int scheme_has, const Py_UCS4 *scheme_buf, Py_ssize_t scheme_start, Py_ssize_t scheme_end,
                           int netloc_has, const Py_UCS4 *netloc_buf, Py_ssize_t netloc_start, Py_ssize_t netloc_end,
                           const Py_UCS4 *path_buf, Py_ssize_t path_start, Py_ssize_t path_end, int query_has,
                           const Py_UCS4 *query_buf, Py_ssize_t query_start, Py_ssize_t query_end, int fragment_has,
                           const Py_UCS4 *fragment_buf, Py_ssize_t fragment_start, Py_ssize_t fragment_end) {
    Py_ssize_t bound = (scheme_end - scheme_start) + (netloc_end - netloc_start) + (path_end - path_start) +
                       (query_end - query_start) + (fragment_end - fragment_start) + 8;
    Py_UCS4 *out = PyMem_Malloc((size_t)bound * sizeof(Py_UCS4));
    if (out == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t at = 0;
    if (scheme_has) {
        for (Py_ssize_t index = scheme_start; index < scheme_end; index++) {
            out[at++] = scheme_buf[index];
        }
        out[at++] = ':';
    }
    if (netloc_has) {
        out[at++] = '/';
        out[at++] = '/';
        for (Py_ssize_t index = netloc_start; index < netloc_end; index++) {
            out[at++] = netloc_buf[index];
        }
        if (path_end > path_start && path_buf[path_start] != '/') {
            out[at++] = '/'; /* a ".." that popped the root leaves a rootless path an authority must re-root */
        }
    }
    for (Py_ssize_t index = path_start; index < path_end; index++) {
        out[at++] = path_buf[index];
    }
    if (query_has) {
        out[at++] = '?';
        for (Py_ssize_t index = query_start; index < query_end; index++) {
            out[at++] = query_buf[index];
        }
    }
    if (fragment_has) {
        out[at++] = '#';
        for (Py_ssize_t index = fragment_start; index < fragment_end; index++) {
            out[at++] = fragment_buf[index];
        }
    }
    PyObject *result = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, out, at);
    PyMem_Free(out);
    return result;
}

/* Whether buf[start,end) names a special scheme other than file. The link join reads a special scheme's authority and
   backslashes the way WHATWG does; file keeps its own host and drive rules, so it stays on the RFC 3986 reading. */
static int url_special_nonfile(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end) {
    return url_scheme_special(buf, start, end) && !scheme_eq(buf, start, end, "file");
}

/* Whether the URL has an authority or a rooted path, so its path is hierarchical and dot segments apply to it; an
   opaque path (no slash after the scheme) keeps them as written (https://url.spec.whatwg.org/#url-opaque-path). */
static int url_hierarchical(const url_ref *ref) {
    return ref->has_netloc || (ref->path_end > ref->path_start && ref->buf[ref->path_start] == '/');
}

/* The default port of the special scheme buf[start,end), or -1 for any other scheme
   (https://url.spec.whatwg.org/#default-port). */
static int url_default_port(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end) {
    if (scheme_eq(buf, start, end, "http") || scheme_eq(buf, start, end, "ws")) {
        return 80;
    }
    if (scheme_eq(buf, start, end, "https") || scheme_eq(buf, start, end, "wss")) {
        return 443;
    }
    if (scheme_eq(buf, start, end, "ftp")) {
        return 21;
    }
    return -1;
}

/* The authority buf[start,end) as WHATWG writes it (https://url.spec.whatwg.org/#port-state and
   https://url.spec.whatwg.org/#host-parsing): an empty port, or the default port of the special scheme, is dropped, a
   port with leading zeros is written in decimal, a host that reads as an IPv4 address is written dotted, and the ASCII
   letters of the host are lowercase. Userinfo keeps its case. Returns 0 when the authority is already written that way,
   1 with *out holding a new buffer of *len code points, or -1 with an error set. A port above 65535, an empty host, and
   a host the IPv4 parser rejects are parse failures, which the join leaves as written. */
static int url_authority_port_fixed(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end, int def, Py_UCS4 **out,
                                    Py_ssize_t *len) {
    *out = NULL;
    if (def < 0) {
        return 0;
    }
    th_authority authority;
    th_url_authority(buf, start, end, &authority);
    Py_ssize_t host_start = authority.host_start - (authority.kind == TH_HOST_IPV6);
    Py_ssize_t digits = authority.port_start;
    int has_port = authority.has_port;
    Py_ssize_t host_end = has_port ? digits - 1 : end;
    if (host_end == host_start) {
        return 0;
    }
    int upper = 0;
    for (Py_ssize_t index = host_start; index < host_end; index++) {
        upper |= buf[index] >= 'A' && buf[index] <= 'Z';
    }
    int drop = 0;
    int zeros = 0;
    long port = 0;
    if (has_port && digits == end) {
        drop = 1;
    } else if (has_port) {
        zeros = end - digits > 1 && buf[digits] == '0';
        for (Py_ssize_t index = digits; index < end; index++) {
            if (!is_ascii_digit(buf[index])) {
                return 0;
            }
            port = port * 10 + (buf[index] - '0');
            if (port > 65535) {
                port = 65536;
            }
        }
        if (port > 65535) {
            return 0;
        }
        drop = port == def;
    }
    PyObject *host_text = NULL;
    if (host_may_be_ipv4(buf, host_start, host_end)) {
        int status = url_host_ipv4(buf, host_start, host_end, &host_text);
        if (status < 0) { /* GCOVR_EXCL_LINE: allocation-failure path */
            return -1;    /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (status == 2) {
            return 0;
        }
    }
    if (!upper && !drop && !zeros && host_text == NULL) {
        return 0;
    }
    Py_ssize_t host_length = host_text != NULL ? PyUnicode_GET_LENGTH(host_text) : host_end - host_start;
    /* GCOVR_EXCL_BR_START: Python strings cannot approach this allocation size */
    if (host_length > (Py_ssize_t)(SIZE_MAX >> 1) / (Py_ssize_t)sizeof(Py_UCS4) - (host_start - start) - 8) {
        Py_XDECREF(host_text); /* GCOVR_EXCL_LINE */
        PyErr_NoMemory();      /* GCOVR_EXCL_LINE */
        return -1;             /* GCOVR_EXCL_LINE */
    }
    /* GCOVR_EXCL_BR_STOP */
    Py_UCS4 *fixed = PyMem_Malloc((size_t)(host_start - start + host_length + 8) * sizeof(Py_UCS4));
    if (fixed == NULL) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_XDECREF(host_text); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyErr_NoMemory();      /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;             /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t written = 0;
    for (Py_ssize_t index = start; index < host_start; index++) {
        fixed[written++] = buf[index];
    }
    if (host_text != NULL) {
        for (Py_ssize_t index = 0; index < PyUnicode_GET_LENGTH(host_text); index++) {
            fixed[written++] = PyUnicode_READ_CHAR(host_text, index);
        }
    } else {
        for (Py_ssize_t index = host_start; index < host_end; index++) {
            Py_UCS4 c = buf[index];
            fixed[written++] = c >= 'A' && c <= 'Z' ? c | 0x20 : c;
        }
    }
    if (has_port && !drop) {
        char text[8];
        int count = snprintf(text, sizeof(text), ":%ld", port);
        for (int index = 0; index < count; index++) {
            fixed[written++] = (Py_UCS4)(unsigned char)text[index];
        }
    }
    Py_XDECREF(host_text);
    *out = fixed;
    *len = written;
    return 1;
}

/* The path of ref from `from` to its query and fragment, with dot segments resolved; a special scheme also reads each
   backslash as a separator. Returns a new buffer of *len code points, or NULL with MemoryError set. */
static const Py_UCS4 ROOT_PATH[] = {'/'};

static Py_UCS4 *url_special_path(const url_ref *ref, Py_ssize_t from, Py_ssize_t *len, int special) {
    Py_ssize_t capacity = ref->path_end - from + 4;
    url_seg *scratch = PyMem_Malloc((size_t)capacity * sizeof(url_seg));
    url_seg *resolved = PyMem_Malloc((size_t)capacity * sizeof(url_seg));
    Py_UCS4 *out = PyMem_Malloc((size_t)capacity * sizeof(Py_UCS4));
    if (scratch == NULL || resolved == NULL || out == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
        PyMem_Free(scratch);                                  /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(resolved);                                 /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(out);                                      /* GCOVR_EXCL_LINE: allocation-failure path */
        PyErr_NoMemory();                                     /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                                          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    *len = 0;
    if (ref->path_end > from) {
        url_ref tail = *ref;
        tail.path_start = from;
        url_ref none = {0};
        none.buf = ref->buf;
        none.path_start = none.path_end = from;
        *len = merge_path(&none, &tail, scratch, resolved, out, 0, 0, special, 1);
    }
    if (*len == 0 && special) {
        out[(*len)++] = '/';
    }
    PyMem_Free(scratch);
    PyMem_Free(resolved);
    return out;
}

/* Whether ch is percent-encoded in a userinfo (https://url.spec.whatwg.org/#userinfo-percent-encode-set): a C0 control,
   a space, DEL or a non-ASCII code point, or one of the delimiters " # < > ? ` { } / : ; = @ [ \\ ] ^ |. */
static int userinfo_escaped(Py_UCS4 ch) {
    return ch <= 0x20 || ch > 0x7E || strchr("\"#<>?`{}/:;=@[\\]^|", (int)ch) != NULL;
}

static int userinfo_utf8_bytes(Py_UCS4 ch, unsigned char *bytes) {
    if (ch < 0x80) {
        bytes[0] = (unsigned char)ch;
        return 1;
    }
    if (ch < 0x800) {
        bytes[0] = (unsigned char)(0xC0 | (ch >> 6));
        bytes[1] = (unsigned char)(0x80 | (ch & 0x3F));
        return 2;
    }
    if (ch < 0x10000) {
        bytes[0] = (unsigned char)(0xE0 | (ch >> 12));
        bytes[1] = (unsigned char)(0x80 | ((ch >> 6) & 0x3F));
        bytes[2] = (unsigned char)(0x80 | (ch & 0x3F));
        return 3;
    }
    bytes[0] = (unsigned char)(0xF0 | (ch >> 18));
    bytes[1] = (unsigned char)(0x80 | ((ch >> 12) & 0x3F));
    bytes[2] = (unsigned char)(0x80 | ((ch >> 6) & 0x3F));
    bytes[3] = (unsigned char)(0x80 | (ch & 0x3F));
    return 4;
}

/* The authority buf[start,end) with its userinfo (everything before the last '@') percent-encoded as WHATWG writes it.
   The first ':' is the username's end and stays as written. Returns 0 when nothing needs escaping, 1 with *out a new
   buffer of *len code points, or -1 with an error set. */
static int url_encode_userinfo(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end, Py_UCS4 **out, Py_ssize_t *len) {
    *out = NULL;
    Py_ssize_t at = end;
    while (at > start && buf[at - 1] != '@') {
        at--;
    }
    if (at == start) {
        return 0;
    }
    Py_ssize_t user_end = at - 1;
    int need = 0;
    int colon = 0;
    for (Py_ssize_t index = start; index < user_end; index++) {
        if (buf[index] == ':' && !colon) {
            colon = 1;
        } else {
            need |= userinfo_escaped(buf[index]);
        }
    }
    if (!need) {
        return 0;
    }
    Py_UCS4 *fixed = PyMem_Malloc((size_t)(end - start) * 12 * sizeof(Py_UCS4) + sizeof(Py_UCS4));
    if (fixed == NULL) {  /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
        return -1;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t written = 0;
    colon = 0;
    for (Py_ssize_t index = start; index < user_end; index++) {
        Py_UCS4 ch = buf[index];
        if (ch == ':' && !colon) {
            colon = 1;
            fixed[written++] = ch;
        } else if (userinfo_escaped(ch)) {
            unsigned char bytes[4];
            int count = userinfo_utf8_bytes(ch, bytes);
            for (int byte = 0; byte < count; byte++) {
                fixed[written++] = '%';
                fixed[written++] = (Py_UCS4)(unsigned char)HEX_UPPER[bytes[byte] >> 4];
                fixed[written++] = (Py_UCS4)(unsigned char)HEX_UPPER[bytes[byte] & 0x0f];
            }
        } else {
            fixed[written++] = ch;
        }
    }
    for (Py_ssize_t index = user_end; index < end; index++) {
        fixed[written++] = buf[index];
    }
    *out = fixed;
    *len = written;
    return 1;
}

/* https://url.spec.whatwg.org/#special-authority-slashes-state and
   https://url.spec.whatwg.org/#special-authority-ignore-slashes-state: a special scheme that is not the base's reads
   its host after every slash and backslash that follows the scheme, zero or more of them, so `ftp:h/p` and `ftp:/h/p`
   read the host `h`. A reference that shares the base's scheme reads it only with an empty authority, since `https:h/p`
   is relative. Backslashes in the path are separators for a special scheme, so the path is copied with each written as
   '/'. Returns the joined URL (NULL with an exception when the allocation fails), or a borrowed Py_None when the
   scheme is not one of these, the reference has none of the forms above, or no host follows, so the caller goes on
   with the RFC 3986 join. It never writes either part, so the join keeps no extra value alive across the call. */
/* join_extra_slash_authority returns None for every other reference, so the link join only calls it for these. */
static int reaches_extra_slash_authority(const url_ref *base_parts, const url_ref *ref_parts, PyObject *target) {
    if (ref_parts->has_scheme &&
        (!base_parts->has_scheme || !spans_equal(base_parts->buf, base_parts->scheme_start, base_parts->scheme_end,
                                                 ref_parts->buf, ref_parts->scheme_start, ref_parts->scheme_end))) {
        return 1;
    }
    return ref_parts->has_netloc && (ref_parts->netloc_end == ref_parts->netloc_start ||
                                     PyUnicode_FindChar(target, '\\', 0, PyUnicode_GET_LENGTH(target), 1) != -1);
}

static TH_NOINLINE PyObject *join_extra_slash_authority(const url_ref *base_parts, const url_ref *ref_parts) {
    int empty_authority = ref_parts->has_netloc && ref_parts->netloc_end == ref_parts->netloc_start;
    int same_scheme = ref_parts->has_scheme && base_parts->has_scheme &&
                      spans_equal(ref_parts->buf, ref_parts->scheme_start, ref_parts->scheme_end, base_parts->buf,
                                  base_parts->scheme_start, base_parts->scheme_end);
    int backslash_path = 0;
    for (Py_ssize_t index = ref_parts->path_start; index < ref_parts->path_end && !backslash_path; index++) {
        backslash_path = ref_parts->buf[index] == '\\';
    }
    if ((!ref_parts->has_scheme || same_scheme) && !empty_authority && !backslash_path) {
        return Py_None;
    }
    const url_ref *scheme_parts = ref_parts->has_scheme ? ref_parts : base_parts;
    if (!url_special_nonfile(scheme_parts->buf, scheme_parts->scheme_start, scheme_parts->scheme_end)) {
        return Py_None;
    }
    Py_ssize_t host_start = ref_parts->has_netloc ? ref_parts->netloc_start : ref_parts->path_start;
    while (host_start < ref_parts->path_end && url_slash(ref_parts->buf[host_start], 1)) {
        host_start++;
    }
    Py_ssize_t host_end = authority_end(ref_parts->buf, host_start, ref_parts->path_end, 1, 1);
    if (host_end <= host_start) {
        return Py_None;
    }
    Py_ssize_t path_len;
    Py_UCS4 *path = url_special_path(ref_parts, host_end, &path_len, 1);
    if (path == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_UCS4 *escaped = NULL;
    Py_ssize_t escaped_len = 0;
    int user = url_encode_userinfo(ref_parts->buf, host_start, host_end, &escaped, &escaped_len);
    if (user < 0) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(path); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    const Py_UCS4 *source = user ? escaped : ref_parts->buf;
    Py_ssize_t source_start = user ? 0 : host_start;
    Py_ssize_t source_end = user ? escaped_len : host_end;
    Py_UCS4 *netloc = NULL;
    Py_ssize_t netloc_len = source_end - source_start;
    int fixed = url_authority_port_fixed(
        source, source_start, source_end,
        url_default_port(scheme_parts->buf, scheme_parts->scheme_start, scheme_parts->scheme_end), &netloc,
        &netloc_len);
    if (fixed < 0) {         /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(path);    /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(escaped); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *joined =
        build_url(1, scheme_parts->buf, scheme_parts->scheme_start, scheme_parts->scheme_end, 1,
                  fixed ? netloc : source, fixed ? 0 : source_start, fixed ? netloc_len : source_end, path, 0, path_len,
                  ref_parts->has_query, ref_parts->buf, ref_parts->query_start, ref_parts->query_end,
                  ref_parts->has_fragment, ref_parts->buf, ref_parts->fragment_start, ref_parts->fragment_end);
    PyMem_Free(netloc);
    PyMem_Free(escaped);
    PyMem_Free(path);
    return joined;
}

/* A URL with no host whose path starts with two slashes is written with "/." in front, so the path is not read back as
   an authority (https://url.spec.whatwg.org/#url-path-serializer). The path buffer has room for the two extra code
   points. */
static void url_guard_hostless_path(Py_UCS4 *path, Py_ssize_t *path_len, int has_netloc) {
    if (!has_netloc && *path_len > 1 && path[0] == '/' && path[1] == '/') {
        memmove(path + 2, path, (size_t)*path_len * sizeof(Py_UCS4));
        path[0] = '/';
        path[1] = '.';
        *path_len += 2;
    }
}

/* A reference that names a non-special scheme and is hierarchical is a URL of its own, so its dot segments go as WHATWG
   removes them for every scheme (https://url.spec.whatwg.org/#path-state); its authority is kept as written. */
static PyObject *join_nonspecial_absolute(const url_ref *ref) {
    Py_ssize_t path_len;
    Py_UCS4 *path = url_special_path(ref, ref->path_start, &path_len, 0);
    if (path == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    url_guard_hostless_path(path, &path_len, ref->has_netloc);
    Py_UCS4 *escaped = NULL;
    Py_ssize_t escaped_len = 0;
    int user =
        ref->has_netloc ? url_encode_userinfo(ref->buf, ref->netloc_start, ref->netloc_end, &escaped, &escaped_len) : 0;
    if (user < 0) {       /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(path); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *joined = build_url(
        1, ref->buf, ref->scheme_start, ref->scheme_end, ref->has_netloc, user ? escaped : ref->buf,
        user ? 0 : ref->netloc_start, user ? escaped_len : ref->netloc_end, path, 0, path_len, ref->has_query, ref->buf,
        ref->query_start, ref->query_end, ref->has_fragment, ref->buf, ref->fragment_start, ref->fragment_end);
    PyMem_Free(escaped);
    PyMem_Free(path);
    return joined;
}

/* A special scheme's base with no authority reads its first segment as the host, after any slashes
   (https://url.spec.whatwg.org/#special-authority-ignore-slashes-state), so "http:opaque" is the host "opaque". Returns
   the base rewritten with that authority as a new string, None when there is no host to read, or NULL with an error. */
static PyObject *url_special_base_with_authority(const url_ref *base) {
    Py_ssize_t host_start = base->path_start;
    while (host_start < base->path_end && url_slash(base->buf[host_start], 1)) {
        host_start++;
    }
    Py_ssize_t host_end = host_start;
    while (host_end < base->path_end && !url_slash(base->buf[host_end], 1)) {
        host_end++;
    }
    if (host_end == host_start) {
        Py_RETURN_NONE;
    }
    return build_url(1, base->buf, base->scheme_start, base->scheme_end, 1, base->buf, host_start, host_end, base->buf,
                     host_end, base->path_end, base->has_query, base->buf, base->query_start, base->query_end,
                     base->has_fragment, base->buf, base->fragment_start, base->fragment_end);
}

static PyObject *join_url(PyObject *base, PyObject *target, int document, int link);

/* Whether the text holds a code point the URL standard percent-encodes or removes in a URL: a C0 control or space, DEL,
   or a non-ASCII code point. */
static int url_text_needs_encoding(PyObject *text) {
    if (!PyUnicode_IS_ASCII(text)) {
        return 1;
    }
    const unsigned char *data = PyUnicode_1BYTE_DATA(text);
    Py_ssize_t length = PyUnicode_GET_LENGTH(text);
    for (Py_ssize_t index = 0; index < length; index++) {
        if (data[index] <= 0x20 || data[index] == 0x7F) {
            return 1;
        }
    }
    return 0;
}

/* Join a (possibly relative) reference onto a base URL, the RFC 3986 5.3 reference-transform urllib.parse.urljoin runs,
   ported so the C entry points (th_url_join, th_url_join_link, th_url_document_join, and the c14n base join) resolve
   links without importing urllib.parse. `base` and `target` are borrowed str references. Returns a new reference, or
   NULL with a ValueError set when a host has an unbalanced IPv6 bracket. `link` reads the reference's host the way a
   browser reads an HTML link's, skipping the slashes RFC 3986 takes for an empty authority and a rooted path. Forced
   inline so th_url_join_link, the per-link join, gets its own copy with both flags folded to constants; the other
   entry points share join_url. */
/* A file: reference is resolved the way the URL standard resolves it against the base, which gives an empty host or
   path its root, drops `localhost` and reads a drive letter as a path. A reference that does not parse on its own is
   kept as written. */
static PyObject *file_link_whatwg(PyObject *target, PyObject *base) {
    PyObject *empty = PyUnicode_New(0, 0);
    if (empty == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *alone = th_url_base_resolve(target, empty);
    Py_DECREF(empty);
    if (alone == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int parses = PyUnicode_GET_LENGTH(alone) > 0;
    Py_DECREF(alone);
    return parses ? th_url_base_resolve(target, base) : Py_NewRef(target);
}

static TH_JOIN_INLINE PyObject *join_url_body(PyObject *base, PyObject *target, int document, int link) {
    int c14n = document == 2;
    if (PyUnicode_GET_LENGTH(base) == 0 && !c14n) {
        return Py_NewRef(target); /* an empty base leaves the reference as the whole URL */
    }
    if (PyUnicode_GET_LENGTH(target) == 0) {
        if (c14n) {
            Py_ssize_t length = PyUnicode_GET_LENGTH(base);
            int kind = PyUnicode_KIND(base);
            const void *data = PyUnicode_DATA(base);
            for (Py_ssize_t index = 0; index < length; index++) {
                if (PyUnicode_READ(kind, data, index) == '#') {
                    return PyUnicode_Substring(base, 0, index);
                }
            }
            return Py_NewRef(base);
        }
        if (!document) {
            return Py_NewRef(base); /* RFC 3986 joining keeps the base fragment */
        }
        if (PyUnicode_IS_ASCII(base)) {
            Py_ssize_t length = PyUnicode_GET_LENGTH(base);
            const unsigned char *chars = PyUnicode_1BYTE_DATA(base);
            Py_ssize_t prefix = length >= 8 && memcmp(chars, "https://", 8) == 0  ? 8
                                : length >= 7 && memcmp(chars, "http://", 7) == 0 ? 7
                                                                                  : 0;
            if (prefix) {
                Py_ssize_t fragment = length;
                int simple = 1;
                for (Py_ssize_t pos = prefix; pos < length; pos++) {
                    if (chars[pos] == '#') {
                        fragment = pos;
                        break;
                    }
                    if (chars[pos] <= 0x20 || chars[pos] == '[' || chars[pos] == ']' || chars[pos] == '\\') {
                        simple = 0;
                        break;
                    }
                }
                if (simple) {
                    return fragment == length ? Py_NewRef(base) : PyUnicode_Substring(base, 0, fragment);
                }
            }
        }
        url_ref parts;
        if (parse_ref(base, &parts, 0, c14n) < 0) {
            return NULL;
        }
        int hierarchical =
            parts.has_netloc || (parts.path_end > parts.path_start && parts.buf[parts.path_start] == '/');
        PyObject *result = hierarchical && parts.has_fragment
                               ? build_url(parts.has_scheme, parts.buf, parts.scheme_start, parts.scheme_end,
                                           parts.has_netloc, parts.buf, parts.netloc_start, parts.netloc_end, parts.buf,
                                           parts.path_start, parts.path_end, parts.has_query, parts.buf,
                                           parts.query_start, parts.query_end, 0, parts.buf, 0, 0)
                               : Py_NewRef(base);
        PyMem_Free(parts.buf);
        return result;
    }
    url_ref base_parts;
    url_ref ref_parts;
    if (parse_ref(base, &base_parts, 0, c14n) < 0) {
        return NULL;
    }
    /* a schemeless reference inherits the base's scheme, so its '\' handling follows whether the base is special */
    int base_special =
        base_parts.has_scheme && url_scheme_special(base_parts.buf, base_parts.scheme_start, base_parts.scheme_end);
    if (link && base_special && (!base_parts.has_netloc || base_parts.netloc_start == base_parts.netloc_end) &&
        !scheme_eq(base_parts.buf, base_parts.scheme_start, base_parts.scheme_end, "file")) {
        PyObject *rewritten = url_special_base_with_authority(&base_parts);
        if (rewritten == NULL) {        /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(base_parts.buf); /* GCOVR_EXCL_LINE: allocation failure */
            return NULL;                /* GCOVR_EXCL_LINE: allocation failure */
        }
        if (rewritten != Py_None) {
            PyMem_Free(base_parts.buf);
            PyObject *joined = join_url(rewritten, target, document, link);
            Py_DECREF(rewritten);
            return joined;
        }
        Py_DECREF(rewritten);
    }
    /* A link holding whitespace or non-ASCII takes the URL standard's parse, which encodes it; one that does not parse
       stays as written. th_url_resolve reaches the document join with this same target, which must not come back. */
    if (link && !document && url_text_needs_encoding(target)) {
        PyMem_Free(base_parts.buf);
        PyObject *input = th_url_parser_input(target);
        if (input == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return NULL;     /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *resolved = th_url_resolve(base, input);
        Py_DECREF(input);
        if (resolved == NULL && PyErr_ExceptionMatches(PyExc_ValueError)) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyErr_Clear();
            return Py_NewRef(target);
        }
        return resolved;
    }
    if (parse_ref(target, &ref_parts, c14n ? 0 : base_special, c14n) < 0) {
        PyMem_Free(base_parts.buf);
        return NULL;
    }
    if (link && base_parts.has_scheme && !base_special && !url_hierarchical(&base_parts) && !ref_parts.has_scheme &&
        !ref_parts.has_netloc && ref_parts.path_end == ref_parts.path_start && !ref_parts.has_query) {
        PyObject *fragment_only = build_url(
            1, base_parts.buf, base_parts.scheme_start, base_parts.scheme_end, 0, base_parts.buf, 0, 0, base_parts.buf,
            base_parts.path_start, base_parts.path_end, base_parts.has_query, base_parts.buf, base_parts.query_start,
            base_parts.query_end, 1, ref_parts.buf, ref_parts.fragment_start, ref_parts.fragment_end);
        PyMem_Free(base_parts.buf);
        PyMem_Free(ref_parts.buf);
        return fragment_only;
    }
    if (link && ref_parts.has_scheme &&
        scheme_eq(ref_parts.buf, ref_parts.scheme_start, ref_parts.scheme_end, "file")) {
        PyMem_Free(base_parts.buf);
        PyMem_Free(ref_parts.buf);
        return file_link_whatwg(target, base);
    }
    /* The effective scheme is the reference's own or, lacking one, the base's. Relative resolution only runs when that
       scheme is the base's and is one RFC 3986 resolves against; otherwise urljoin returns the reference verbatim
       (leading whitespace and all) -- a reference under a foreign scheme, or any reference under a base whose scheme is
       opaque (mailto:, tel:). */
    const Py_UCS4 *scheme_buf = ref_parts.has_scheme ? ref_parts.buf : base_parts.buf;
    Py_ssize_t scheme_start = ref_parts.has_scheme ? ref_parts.scheme_start : base_parts.scheme_start;
    Py_ssize_t scheme_end = ref_parts.has_scheme ? ref_parts.scheme_end : base_parts.scheme_end;
    int scheme_has = ref_parts.has_scheme ? 1 : base_parts.has_scheme;
    int scheme_differs =
        ref_parts.has_scheme &&
        !(base_parts.has_scheme && spans_equal(base_parts.buf, base_parts.scheme_start, base_parts.scheme_end,
                                               ref_parts.buf, ref_parts.scheme_start, ref_parts.scheme_end));
    int nonspecial_base = link && base_parts.has_scheme && !base_special && url_hierarchical(&base_parts);
    int relative = c14n || (scheme_has && scheme_is_relative(scheme_buf, scheme_start, scheme_end)) ||
                   (nonspecial_base && !ref_parts.has_scheme);
    if (c14n && (ref_parts.has_scheme || ref_parts.has_netloc)) {
        Py_ssize_t path_capacity = ref_parts.path_end - ref_parts.path_start + 4;
        url_seg *scratch = PyMem_Malloc((size_t)path_capacity * sizeof(url_seg));
        url_seg *resolved = PyMem_Malloc((size_t)path_capacity * sizeof(url_seg));
        Py_UCS4 *path = PyMem_Malloc((size_t)path_capacity * sizeof(Py_UCS4));
        if (scratch == NULL || resolved == NULL || path == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            PyMem_Free(scratch);                                   /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(resolved);                                  /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(path);                                      /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(base_parts.buf);                            /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(ref_parts.buf);                             /* GCOVR_EXCL_LINE: allocation-failure path */
            return PyErr_NoMemory();                               /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        url_ref empty_base = {0};
        empty_base.buf = ref_parts.buf;
        empty_base.path_start = ref_parts.path_start;
        empty_base.path_end = ref_parts.path_start;
        Py_ssize_t path_len = ref_parts.path_end == ref_parts.path_start
                                  ? 0
                                  : merge_path(&empty_base, &ref_parts, scratch, resolved, path, 0, 1, 0, 0);
        PyObject *absolute =
            build_url(scheme_has, scheme_buf, scheme_start, scheme_end, ref_parts.has_netloc, ref_parts.buf,
                      ref_parts.netloc_start, ref_parts.netloc_end, path, 0, path_len, ref_parts.has_query,
                      ref_parts.buf, ref_parts.query_start, ref_parts.query_end, 0, ref_parts.buf, 0, 0);
        PyMem_Free(scratch);
        PyMem_Free(resolved);
        PyMem_Free(path);
        PyMem_Free(base_parts.buf);
        PyMem_Free(ref_parts.buf);
        return absolute;
    }
    if (link && reaches_extra_slash_authority(&base_parts, &ref_parts, target)) {
        PyObject *authority = join_extra_slash_authority(&base_parts, &ref_parts);
        if (authority != Py_None) {
            PyMem_Free(base_parts.buf);
            PyMem_Free(ref_parts.buf);
            return authority;
        }
    }
    if (link && ref_parts.has_scheme &&
        !url_scheme_special(ref_parts.buf, ref_parts.scheme_start, ref_parts.scheme_end)) {
        PyObject *absolute = url_hierarchical(&ref_parts) ? join_nonspecial_absolute(&ref_parts) : Py_NewRef(target);
        PyMem_Free(base_parts.buf);
        PyMem_Free(ref_parts.buf);
        return absolute;
    }
    if (scheme_differs || (scheme_has && !relative)) {
        PyMem_Free(base_parts.buf);
        PyMem_Free(ref_parts.buf);
        return Py_NewRef(target);
    }
    PyObject *result;
    if (ref_parts.has_netloc && ((!base_special && document) || ref_parts.netloc_end > ref_parts.netloc_start)) {
        Py_UCS4 *netloc = NULL;
        Py_ssize_t netloc_len = ref_parts.netloc_end - ref_parts.netloc_start;
        Py_ssize_t path_len = ref_parts.path_end - ref_parts.path_start;
        Py_UCS4 *path = ref_parts.buf;
        Py_ssize_t path_from = ref_parts.path_start;
        int netloc_fixed = 0;
        Py_UCS4 *escaped = NULL;
        Py_ssize_t escaped_len = 0;
        const Py_UCS4 *source = ref_parts.buf;
        Py_ssize_t source_start = ref_parts.netloc_start;
        Py_ssize_t source_end = ref_parts.netloc_end;
        if (link && !scheme_eq(base_parts.buf, base_parts.scheme_start, base_parts.scheme_end, "file")) {
            int user = url_encode_userinfo(ref_parts.buf, source_start, source_end, &escaped, &escaped_len);
            if (user < 0) {                 /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                PyMem_Free(base_parts.buf); /* GCOVR_EXCL_LINE: allocation-failure path */
                PyMem_Free(ref_parts.buf);  /* GCOVR_EXCL_LINE: allocation-failure path */
                return NULL;                /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            if (user) {
                source = escaped;
                source_start = 0;
                source_end = escaped_len;
            }
        }
        if (link && base_special) {
            netloc_fixed = url_authority_port_fixed(
                source, source_start, source_end,
                url_default_port(base_parts.buf, base_parts.scheme_start, base_parts.scheme_end), &netloc, &netloc_len);
        }
        if (link) {
            path = url_special_path(&ref_parts, ref_parts.path_start, &path_len, base_special);
            if (path == NULL) {             /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                PyMem_Free(base_parts.buf); /* GCOVR_EXCL_LINE: allocation-failure path */
                PyMem_Free(ref_parts.buf);  /* GCOVR_EXCL_LINE: allocation-failure path */
                return NULL;                /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            path_from = 0;
        }
        result = build_url(base_parts.has_scheme, base_parts.buf, base_parts.scheme_start, base_parts.scheme_end, 1,
                           netloc_fixed ? netloc : source, netloc_fixed ? 0 : source_start,
                           netloc_fixed ? netloc_len : source_end, path, path_from, path_from + path_len,
                           ref_parts.has_query, ref_parts.buf, ref_parts.query_start, ref_parts.query_end,
                           ref_parts.has_fragment, ref_parts.buf, ref_parts.fragment_start, ref_parts.fragment_end);
        if (path != ref_parts.buf) {
            PyMem_Free(path);
        }
        PyMem_Free(escaped);
        PyMem_Free(netloc);
    } else if (ref_parts.path_end == ref_parts.path_start) {
        int query_has = ref_parts.has_query;
        Py_ssize_t query_start = ref_parts.query_start;
        Py_ssize_t query_end = ref_parts.query_end;
        const Py_UCS4 *query_buf = ref_parts.buf;
        int fragment_has = ref_parts.has_fragment;
        Py_ssize_t fragment_start = ref_parts.fragment_start;
        Py_ssize_t fragment_end = ref_parts.fragment_end;
        const Py_UCS4 *fragment_buf = ref_parts.buf;
        if (!ref_parts.has_query) {
            query_has = base_parts.has_query;
            query_start = base_parts.query_start;
            query_end = base_parts.query_end;
            query_buf = base_parts.buf;
            if (!ref_parts.has_fragment) {
                fragment_has = base_parts.has_fragment;
                fragment_start = base_parts.fragment_start;
                fragment_end = base_parts.fragment_end;
                fragment_buf = base_parts.buf;
            }
        }
        int root_path = link && base_special && base_parts.has_netloc && base_parts.path_end == base_parts.path_start;
        result = build_url(base_parts.has_scheme, base_parts.buf, base_parts.scheme_start, base_parts.scheme_end,
                           base_parts.has_netloc, base_parts.buf, base_parts.netloc_start, base_parts.netloc_end,
                           root_path ? ROOT_PATH : base_parts.buf, root_path ? 0 : base_parts.path_start,
                           root_path ? 1 : base_parts.path_end, query_has, query_buf, query_start, query_end,
                           fragment_has, fragment_buf, fragment_start, fragment_end);
    } else {
        Py_ssize_t base_len = base_parts.path_end - base_parts.path_start;
        Py_ssize_t ref_len = ref_parts.path_end - ref_parts.path_start;
        Py_ssize_t seg_cap = base_len + ref_len + 4;
        url_seg *scratch = PyMem_Malloc((size_t)seg_cap * sizeof(url_seg));
        url_seg *resolved = PyMem_Malloc((size_t)seg_cap * sizeof(url_seg));
        Py_UCS4 *path = PyMem_Malloc((size_t)(base_len + ref_len + 4) * sizeof(Py_UCS4));
        if (scratch == NULL || resolved == NULL || path == NULL) { /* GCOVR_EXCL_BR_LINE: alloc cannot be forced */
            PyMem_Free(scratch);                                   /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(resolved);                                  /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(path);                                      /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(base_parts.buf);                            /* GCOVR_EXCL_LINE: allocation-failure path */
            PyMem_Free(ref_parts.buf);                             /* GCOVR_EXCL_LINE: allocation-failure path */
            return PyErr_NoMemory();                               /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int path_special =
            link && base_special && !scheme_eq(base_parts.buf, base_parts.scheme_start, base_parts.scheme_end, "file");
        Py_ssize_t path_len = merge_path(&base_parts, &ref_parts, scratch, resolved, path, document == 1, c14n,
                                         path_special, link && (base_parts.has_netloc || !base_special));
        if (document == 1 || nonspecial_base) {
            url_guard_hostless_path(path, &path_len, base_parts.has_netloc);
        }
        result = build_url(base_parts.has_scheme, base_parts.buf, base_parts.scheme_start, base_parts.scheme_end,
                           base_parts.has_netloc, base_parts.buf, base_parts.netloc_start, base_parts.netloc_end, path,
                           0, path_len, ref_parts.has_query, ref_parts.buf, ref_parts.query_start, ref_parts.query_end,
                           ref_parts.has_fragment, ref_parts.buf, ref_parts.fragment_start, ref_parts.fragment_end);
        PyMem_Free(scratch);
        PyMem_Free(resolved);
        PyMem_Free(path);
    }
    PyMem_Free(base_parts.buf);
    PyMem_Free(ref_parts.buf);
    return result;
}

static PyObject *join_url(PyObject *base, PyObject *target, int document, int link) {
    return join_url_body(base, target, document, link);
}

PyObject *th_url_join(PyObject *base, PyObject *target) {
    return join_url(base, target, 0, 0);
}

/* resolve_links and extract_links run this join per link. Out of line so the callers' loops keep their own code. */
TH_NOINLINE PyObject *th_url_join_link(PyObject *base, PyObject *target) {
    return join_url_body(base, target, 0, 1);
}

static int c14n_appendable_target(PyObject *target) {
    if (!PyUnicode_IS_ASCII(target)) {
        return 0;
    }
    Py_ssize_t length = PyUnicode_GET_LENGTH(target);
    if (length == 0) {
        return 0;
    }
    const unsigned char *data = PyUnicode_1BYTE_DATA(target);
    if (data[0] == '.') {
        if (length == 1 || (length == 2 && data[1] == '.')) {
            return 0;
        }
    }
    for (Py_ssize_t index = 0; index < length; index++) {
        if (data[index] == '/' || data[index] == ':' || data[index] == '?' || data[index] == '#') {
            return 0;
        }
    }
    return 1;
}

static PyObject *c14n_join_objects(PyObject *base, PyObject *target) {
    Py_ssize_t base_length = PyUnicode_GET_LENGTH(base);
    int base_kind = PyUnicode_KIND(base);
    const void *base_data = PyUnicode_DATA(base);
    Py_ssize_t path_end = base_length;
    for (Py_ssize_t index = 0; index < base_length; index++) {
        Py_UCS4 character = PyUnicode_READ(base_kind, base_data, index);
        if (character == '?' || character == '#') {
            path_end = index;
            break;
        }
    }
    PyObject *adjusted = Py_NewRef(base);
    if (path_end >= 2 && PyUnicode_READ(base_kind, base_data, path_end - 2) == '.' &&
        PyUnicode_READ(base_kind, base_data, path_end - 1) == '.' &&
        (path_end == 2 || PyUnicode_READ(base_kind, base_data, path_end - 3) == '/' ||
         PyUnicode_READ(base_kind, base_data, path_end - 3) == ':')) {
        Py_DECREF(adjusted);
        adjusted = PyUnicode_New(base_length + 1, PyUnicode_MAX_CHAR_VALUE(base));
        if (adjusted == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int kind = PyUnicode_KIND(adjusted);
        void *data = PyUnicode_DATA(adjusted);
        for (Py_ssize_t index = 0; index < path_end; index++) {
            PyUnicode_WRITE(kind, data, index, PyUnicode_READ(base_kind, base_data, index));
        }
        PyUnicode_WRITE(kind, data, path_end, '/');
        for (Py_ssize_t index = path_end; index < base_length; index++) {
            PyUnicode_WRITE(kind, data, index + 1, PyUnicode_READ(base_kind, base_data, index));
        }
    }
    Py_ssize_t target_length = PyUnicode_GET_LENGTH(target);
    int target_kind = PyUnicode_KIND(target);
    const void *target_data = PyUnicode_DATA(target);
    PyObject *reference = Py_NewRef(target);
    for (Py_ssize_t index = 0; index < target_length; index++) {
        if (PyUnicode_READ(target_kind, target_data, index) == '#') {
            Py_DECREF(reference);
            reference = PyUnicode_Substring(target, 0, index);
            break;
        }
    }
    if (reference == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(adjusted); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *joined = join_url(adjusted, reference, 2, 0);
    Py_DECREF(adjusted);
    Py_DECREF(reference);
    return joined;
}

static int c14n_appendable_base_raw(const Py_UCS4 *base, Py_ssize_t length) {
    if (length == 0 || base[length - 1] != '/') {
        return 0;
    }
    Py_ssize_t start = 0;
    int parent_prefix = 1;
    for (Py_ssize_t index = 0; index < length; index++) {
        Py_UCS4 character = base[index];
        if (character > 0x7F || character == ':' || character == '?' || character == '#') {
            return 0;
        }
        if (character != '/') {
            continue;
        }
        Py_ssize_t segment_length = index - start;
        if (segment_length == 0 || (segment_length == 1 && base[start] == '.')) {
            return 0;
        }
        if (segment_length == 2 && base[start] == '.' && base[start + 1] == '.') {
            if (!parent_prefix) {
                return 0;
            }
        } else {
            parent_prefix = 0;
        }
        start = index + 1;
    }
    return 1;
}

PyObject *th_url_join_c14n_raw(const Py_UCS4 *base, Py_ssize_t base_len, PyObject *target) {
    if (c14n_appendable_base_raw(base, base_len) && c14n_appendable_target(target)) {
        Py_ssize_t target_len = PyUnicode_GET_LENGTH(target);
        if (base_len > (Py_ssize_t)(SIZE_MAX >> 1) - target_len) { /* GCOVR_EXCL_BR_LINE: size overflow */
            return PyErr_NoMemory();                               /* GCOVR_EXCL_LINE: size overflow */
        }
        PyObject *joined = PyUnicode_New(base_len + target_len, 0x7F);
        if (joined == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        unsigned char *data = PyUnicode_1BYTE_DATA(joined);
        for (Py_ssize_t index = 0; index < base_len; index++) {
            data[index] = (unsigned char)base[index];
        }
        memcpy(data + base_len, PyUnicode_1BYTE_DATA(target), (size_t)target_len);
        return joined;
    }
    PyObject *source = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, base, base_len);
    if (source == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *joined = c14n_join_objects(source, target);
    Py_DECREF(source);
    return joined;
}

PyObject *th_url_document_join(PyObject *base, PyObject *target) {
    return join_url(base, target, 1, 1);
}

static int file_drive(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end) {
    return end - start >= 2 && th_scheme_start(buf[start]) && (buf[start + 1] == ':' || buf[start + 1] == '|') &&
           (end - start == 2 || buf[start + 2] == '/');
}

static Py_ssize_t file_drive_start(const url_ref *ref) {
    Py_ssize_t start = ref->path_start;
    return start < ref->path_end && ref->buf[start] == '/' ? start + 1 : start;
}

static void file_slashes(url_ref *ref) {
    for (Py_ssize_t index = ref->path_start; index < ref->path_end; index++) {
        if (ref->buf[index] == '\\') {
            ref->buf[index] = '/';
        }
    }
}

static Py_ssize_t file_path(const url_ref *base, const url_ref *ref, int base_is_file, int rooted, int drive,
                            Py_UCS4 *out) {
    Py_ssize_t at = 0;
    if (drive) {
        out[at++] = '/';
        Py_ssize_t start = file_drive_start(ref);
        out[at++] = ref->buf[start];
        out[at++] = ':';
        for (Py_ssize_t index = start + 2; index < ref->path_end; index++) {
            out[at++] = ref->buf[index];
        }
        return at;
    }
    if (rooted) {
        if (base_is_file && file_drive(base->buf, file_drive_start(base), base->path_end)) {
            Py_ssize_t start = file_drive_start(base);
            out[at++] = '/';
            out[at++] = base->buf[start];
            out[at++] = ':';
        }
    } else if (base_is_file) {
        for (Py_ssize_t index = base->path_start; index < base->path_end; index++) {
            out[at++] = base->buf[index];
        }
        while (at > 0 && out[at - 1] != '/') {
            at--;
        }
    }
    if (at == 0 && (ref->path_start == ref->path_end || ref->buf[ref->path_start] != '/')) {
        out[at++] = '/';
    }
    for (Py_ssize_t index = ref->path_start; index < ref->path_end; index++) {
        out[at++] = ref->buf[index];
    }
    return at;
}

PyObject *th_url_file_join(PyObject *base, PyObject *target) {
    url_ref base_parts;
    url_ref ref_parts;
    if (parse_ref(base, &base_parts, 0, 0) < 0) {
        return NULL;
    }
    if (parse_ref(target, &ref_parts, 1, 0) < 0) {
        PyMem_Free(base_parts.buf);
        return NULL;
    }
    int base_is_file = base_parts.has_scheme && scheme_eq(base_parts.buf, 0, base_parts.scheme_end, "file");
    int ref_is_file = ref_parts.has_scheme && scheme_eq(ref_parts.buf, 0, ref_parts.scheme_end, "file");
    if (ref_parts.has_scheme && !ref_is_file) {
        PyMem_Free(base_parts.buf);
        PyMem_Free(ref_parts.buf);
        return Py_NewRef(target);
    }
    file_slashes(&base_parts);
    file_slashes(&ref_parts);
    int has_authority = ref_parts.has_netloc;
    int inherit = base_is_file && !has_authority;
    int rooted = ref_parts.path_start < ref_parts.path_end && ref_parts.buf[ref_parts.path_start] == '/';
    int drive = file_drive(ref_parts.buf, file_drive_start(&ref_parts), ref_parts.path_end);
    int path_empty = ref_parts.path_start == ref_parts.path_end;
    Py_ssize_t cap = base_parts.path_end - base_parts.path_start + ref_parts.path_end - ref_parts.path_start + 8;
    Py_UCS4 *path = PyMem_Malloc((size_t)cap * sizeof(Py_UCS4));
    if (path == NULL) {             /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(base_parts.buf); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(ref_parts.buf);  /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory();    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t path_len;
    if (path_empty && inherit) {
        path_len = base_parts.path_end - base_parts.path_start;
        memcpy(path, base_parts.buf + base_parts.path_start, (size_t)path_len * sizeof(Py_UCS4));
    } else {
        path_len = file_path(&base_parts, &ref_parts, inherit, rooted, drive, path);
    }
    const url_ref *host = has_authority ? &ref_parts : &base_parts;
    int host_has = has_authority || inherit;
    if (has_authority && file_drive(ref_parts.buf, ref_parts.netloc_start, ref_parts.netloc_end)) {
        if (!path_empty) {
            memmove(path + 3, path, (size_t)path_len * sizeof(Py_UCS4));
        }
        path[0] = '/';
        path[1] = ref_parts.buf[ref_parts.netloc_start];
        path[2] = ':';
        path_len = path_empty ? 3 : path_len + 3;
        host_has = 0;
    }
    PyObject *raw_path = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, path, path_len);
    PyObject *normalized_path = NULL;
    if (raw_path != NULL) { /* GCOVR_EXCL_BR_LINE: raw_path only fails on allocation */
        normalized_path = th_url_remove_file_dot_segments(raw_path);
    }
    Py_XDECREF(raw_path);
    if (normalized_path == NULL) {  /* GCOVR_EXCL_BR_LINE: the path operations only fail on allocation */
        PyMem_Free(path);           /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(base_parts.buf); /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(ref_parts.buf);  /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    path_len = PyUnicode_GET_LENGTH(normalized_path);
    for (Py_ssize_t index = 0; index < path_len; index++) {
        path[index] = PyUnicode_READ_CHAR(normalized_path, index);
    }
    Py_DECREF(normalized_path);
    int query_has = ref_parts.has_query;
    const url_ref *query = &ref_parts;
    if (path_empty && !query_has && inherit) {
        query_has = base_parts.has_query;
        query = &base_parts;
    }
    static const Py_UCS4 FILE_SCHEME[] = {'f', 'i', 'l', 'e'};
    PyObject *result = build_url(1, FILE_SCHEME, 0, 4, 1, host->buf, host_has ? host->netloc_start : 0,
                                 host_has ? host->netloc_end : 0, path, 0, path_len, query_has, query->buf,
                                 query->query_start, query->query_end, ref_parts.has_fragment, ref_parts.buf,
                                 ref_parts.fragment_start, ref_parts.fragment_end);
    PyMem_Free(path);
    PyMem_Free(base_parts.buf);
    PyMem_Free(ref_parts.buf);
    return result;
}

/* Whether buf[start,end) names a WHATWG special scheme (https://url.spec.whatwg.org/#special-scheme), the only ones
   that treat '\' like '/'. An array+loop, not a chained ``||``, keeps the clang branch gate stable when this
   inlines. */
Py_ssize_t th_url_scheme_colon(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t len) {
    if (start == len || !th_scheme_start(value[start])) {
        return -1;
    }
    for (Py_ssize_t index = start + 1; index < len; index++) {
        if (value[index] == ':') {
            return index;
        }
        if (!th_scheme_char(value[index]) && !is_removed(value[index])) {
            return -1;
        }
    }
    return -1;
}

static int url_scheme_special(const Py_UCS4 *buf, Py_ssize_t start, Py_ssize_t end) {
    static const char *const SPECIAL[] = {"http", "https", "ws", "wss", "ftp", "file"};
    Py_ssize_t span = end - start;
    for (size_t choice = 0; choice < sizeof(SPECIAL) / sizeof(SPECIAL[0]); choice++) {
        const char *name = SPECIAL[choice];
        if ((Py_ssize_t)strlen(name) != span) {
            continue; /* a length check first keeps the compare loop free of a name-terminator branch */
        }
        Py_ssize_t index = 0;
        while (index < span && (buf[start + index] | 0x20) == (Py_UCS4)(unsigned char)name[index]) {
            index++; /* |0x20 folds an ASCII letter; a scheme is letters-only, so a non-letter just fails the compare */
        }
        if (index == span) {
            return 1;
        }
    }
    return 0;
}

int th_url_scheme_special(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t end) {
    Py_UCS4 name[5];
    Py_ssize_t size = 0;
    for (Py_ssize_t index = start; index < end; index++) {
        if (is_removed(value[index])) {
            continue;
        }
        if (size == 5) {
            return 0; /* longer than every special scheme */
        }
        name[size++] = value[index];
    }
    return url_scheme_special(name, 0, size);
}

/* https://url.spec.whatwg.org/#special-authority-slashes-state */
static int url_slash(Py_UCS4 ch, int special) {
    return ch == '/' || (special && ch == '\\');
}

/* URL joins and normalization check host brackets after the last '@'; raw splitting checks the whole authority. */
static Py_ssize_t authority_end(const Py_UCS4 *value, Py_ssize_t start, Py_ssize_t len, int special,
                                int host_brackets_only) {
    Py_ssize_t authority_start = start;
    int has_open = 0;
    int has_close = 0;
    for (; start < len; start++) {
        Py_UCS4 ch = value[start];
        if (ch == '/' || ch == '?' || ch == '#' || (special && ch == '\\')) {
            break;
        }
        has_open |= ch == '[';
        has_close |= ch == ']';
    }
    if (host_brackets_only && (has_open || has_close)) {
        Py_ssize_t host_start = start;
        while (host_start > authority_start && value[host_start - 1] != '@') {
            host_start--;
        }
        if (host_start > authority_start) {
            has_open = has_close = 0;
            for (Py_ssize_t index = host_start; index < start; index++) {
                has_open |= value[index] == '[';
                has_close |= value[index] == ']';
            }
        }
    }
    return has_open == has_close ? start : -1;
}

/* _url_join(base, target): the shim's relative-reference resolver, replacing urllib.parse.urljoin. Both arguments are
   str; returns the joined URL, or raises ValueError when a component cannot be split. */
PyObject *turbohtml_url_join(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *base;
    PyObject *target;
    if (!PyArg_ParseTuple(args, "UU", &base, &target)) {
        return NULL;
    }
    return th_url_join(base, target);
}

/* _url_join_link(base, target): _url_join for a link a browser follows, the resolver Node.resolve_links binds. */
PyObject *turbohtml_url_join_link(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *base;
    PyObject *target;
    if (!PyArg_ParseTuple(args, "UU", &base, &target)) {
        return NULL;
    }
    return th_url_join_link(base, target);
}

/* The tracking-parameter vocabulary. A crawl-oriented cleaner drops these query keys because they identify the
   referral, not the content, so two URLs differing only in them address the same page. Kept sorted so the exact-name
   test is a binary search. */
static const char *const TRACKER_NAMES[] = {
    "clickid", "dclid",  "efid",   "epik",   "fb_ref",   "fb_source", "fbclid",    "gbraid",
    "gclid",   "gclsrc", "igsh",   "igshid", "mkt_tok",  "msclkid",   "partnerid", "s_cid",
    "sc_cid",  "ttclid", "twclid", "wbraid", "wickedid", "yclid",     "ysclid",
};

static const char *const TRACKER_PREFIXES[] = {
    "ad_", "ads_", "ga_", "gs_", "hsa_", "itm_", "mc_", "mtm_", "oly_", "pk_", "utm_", "vero_",
};

/* The words a tracking key is built from, matched as a whole underscore-delimited word rather than a substring so
   "reference" is not read as "ref". */
static const char *const TRACKER_WORDS[] = {
    "aff", "affi",  "affiliate", "campaign", "cid",     "clid",   "keyword", "kwd",  "medium",
    "ref", "refer", "referer",   "referrer", "session", "source", "uid",     "xtor",
};

static int tracker_name_known(const char *key, size_t len) {
    size_t low = 0;
    size_t high = sizeof(TRACKER_NAMES) / sizeof(TRACKER_NAMES[0]);
    while (low < high) {
        size_t mid = low + (high - low) / 2;
        int order = strncmp(TRACKER_NAMES[mid], key, len);
        if (order == 0) {
            /* a NUL inside the key (a decoded %00) can end the match early, so the lengths break the tie */
            size_t name_len = strlen(TRACKER_NAMES[mid]);
            order = (name_len > len) - (name_len < len);
        }
        if (order == 0) {
            return 1;
        }
        if (order < 0) {
            low = mid + 1;
        } else {
            high = mid;
        }
    }
    return 0;
}

static int tracker_word_at(const char *key, size_t start, size_t end) {
    size_t len = end - start;
    for (size_t index = 0; index < sizeof(TRACKER_WORDS) / sizeof(TRACKER_WORDS[0]); index++) {
        if (strlen(TRACKER_WORDS[index]) == len && strncmp(TRACKER_WORDS[index], key + start, len) == 0) {
            return 1;
        }
    }
    return 0;
}

/* th_url_is_tracker_obj(key): whether a lowercased query-parameter name identifies a referral rather than content;
   returns 1 for a tracker, 0 otherwise, and -1 with a UnicodeEncodeError set when the key carries a lone surrogate (a
   raw surrogate the caller's URL held, which has no UTF-8 form). Exposed so the query normalizer decides a pair without
   materializing a Py_True/Py_False per key. */
int th_url_is_tracker_obj(PyObject *key_obj) {
    Py_ssize_t size;
    const char *key = PyUnicode_AsUTF8AndSize(key_obj, &size);
    if (key == NULL) {
        return -1;
    }
    size_t len = (size_t)size;
    if (tracker_name_known(key, len)) {
        return 1;
    }
    for (size_t index = 0; index < sizeof(TRACKER_PREFIXES) / sizeof(TRACKER_PREFIXES[0]); index++) {
        size_t plen = strlen(TRACKER_PREFIXES[index]);
        if (len >= plen && strncmp(key, TRACKER_PREFIXES[index], plen) == 0) {
            return 1;
        }
    }
    if (len >= 4 && strncmp(key + len - 4, "clid", 4) == 0) {
        return 1;
    }
    /* each underscore-delimited word, so a tracking word anywhere in the name matches but a longer word containing
       one does not */
    size_t start = 0;
    for (size_t index = 0; index <= len; index++) {
        if (index == len || key[index] == '_') {
            if (tracker_word_at(key, start, index)) {
                return 1;
            }
            start = index + 1;
        }
    }
    return 0;
}

/* _url_is_tracker(key): whether a lowercased query-parameter name identifies a referral rather than content. */
PyObject *turbohtml_url_is_tracker(PyObject *Py_UNUSED(module), PyObject *arg) {
    if (!PyUnicode_Check(arg)) {
        PyErr_SetString(PyExc_TypeError, "_url_is_tracker() argument must be str");
        return NULL;
    }
    int tracker = th_url_is_tracker_obj(arg);
    if (tracker < 0) { /* a lone-surrogate key has no UTF-8 form, so the UnicodeEncodeError propagates */
        return NULL;
    }
    return PyBool_FromLong(tracker);
}

/* Whether the segment work[start,end) spells "." or ".." once its %2E escapes are read as dots; `dots` receives the
   dot count so the caller can tell the two apart. A segment of anything else answers zero. */
static int dot_segment(const Py_UCS4 *work, Py_ssize_t start, Py_ssize_t end, int *dots) {
    int count = 0;
    for (Py_ssize_t index = start; index < end;) {
        if (work[index] == '.') {
            index += 1;
        } else if (index + 2 < end && work[index] == '%' && work[index + 1] == '2' &&
                   (work[index + 2] == 'E' || work[index + 2] == 'e')) {
            index += 3;
        } else {
            return 0;
        }
        count += 1;
        if (count > 2) {
            return 0;
        }
    }
    *dots = count;
    return count == 1 || count == 2;
}

PyObject *th_url_literalize_dot_segments(PyObject *url) {
    url_ref ref;
    if (parse_ref(url, &ref, 0, 0) < 0) {
        return NULL;
    }
    if (ref.has_scheme && !ref.has_netloc && (ref.path_start == ref.path_end || ref.buf[ref.path_start] != '/')) {
        PyMem_Free(ref.buf);
        return Py_NewRef(url);
    }
    Py_ssize_t length = ref.has_fragment ? ref.fragment_end : ref.has_query ? ref.query_end : ref.path_end;
    Py_UCS4 *out = PyMem_Malloc((size_t)(length + 1) * sizeof(Py_UCS4));
    if (out == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(ref.buf);     /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t written = 0;
    for (Py_ssize_t index = 0; index < ref.path_start; index++) {
        out[written++] = ref.buf[index];
    }
    int changed = 0;
    Py_ssize_t start = ref.path_start;
    for (Py_ssize_t index = start; index <= ref.path_end; index++) {
        if (index < ref.path_end && ref.buf[index] != '/') {
            continue;
        }
        int dots = 0;
        if (dot_segment(ref.buf, start, index, &dots) && index - start != dots) {
            for (int dot = 0; dot < dots; dot++) {
                out[written++] = '.';
            }
            changed = 1;
        } else {
            for (Py_ssize_t cursor = start; cursor < index; cursor++) {
                out[written++] = ref.buf[cursor];
            }
        }
        if (index < ref.path_end) {
            out[written++] = '/';
        }
        start = index + 1;
    }
    for (Py_ssize_t index = ref.path_end; index < length; index++) {
        out[written++] = ref.buf[index];
    }
    PyObject *result = changed ? PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, out, written) : Py_NewRef(url);
    PyMem_Free(out);
    PyMem_Free(ref.buf);
    return result;
}

/* _url_remove_dot_segments(path): resolve the "." and ".." segments of a path, in either their literal or %2E
   spelling, keeping every other segment's encoding verbatim. */
static TH_LINE_ALIGNED PyObject *remove_dot_segments(PyObject *arg, int file) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(arg);
    if (PyUnicode_FindChar(arg, '.', 0, len, 1) == -1 && PyUnicode_FindChar(arg, '%', 0, len, 1) == -1) {
        return Py_NewRef(arg);
    }
    Py_ssize_t floor = file && len >= 4 && is_ascii_alpha(PyUnicode_READ_CHAR(arg, 1)) &&
                               PyUnicode_READ_CHAR(arg, 2) == ':' && PyUnicode_READ_CHAR(arg, 3) == '/'
                           ? 2
                           : 1;
    int kind = PyUnicode_KIND(arg);
    const void *data = PyUnicode_DATA(arg);
    Py_UCS4 *work = PyMem_Malloc((size_t)(len + 1) * sizeof(Py_UCS4));
    if (work == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = 0; index < len; index++) {
        work[index] = PyUnicode_READ(kind, data, index);
    }
    /* segment starts, so popping a ".." is dropping the last recorded start */
    Py_ssize_t *starts = PyMem_Malloc((size_t)(len + 2) * sizeof(Py_ssize_t));
    Py_ssize_t *ends = PyMem_Malloc((size_t)(len + 2) * sizeof(Py_ssize_t));
    if (starts == NULL || ends == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(work);                 /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(starts);               /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(ends);                 /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory();          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t kept = 0;
    Py_ssize_t start = 0;
    int last_dots = 0;
    for (Py_ssize_t index = 0; index <= len; index++) {
        if (index != len && work[index] != '/') {
            continue;
        }
        last_dots = 0;
        int single = dot_segment(work, start, index, &last_dots);
        if (single && last_dots == 1) {
            last_dots = 1;
        } else if (single) {
            /* a ".." drops the previous segment, but never the leading empty one a rooted path opens with */
            if (kept > floor) {
                kept -= 1;
            }
        } else {
            starts[kept] = start;
            ends[kept] = index;
            kept += 1;
            last_dots = 0;
        }
        start = index + 1;
    }
    if (last_dots != 0) { /* a trailing dot segment leaves the path ending in a separator */
        starts[kept] = 0;
        ends[kept] = 0;
        kept += 1;
    }
    Py_ssize_t total = kept - 1; /* kept >= 1: the final segment always records one entry or bumps the trailing dot */
    for (Py_ssize_t index = 0; index < kept; index++) {
        total += ends[index] - starts[index];
    }
    Py_UCS4 *out = PyMem_Malloc((size_t)(total + 1) * sizeof(Py_UCS4));
    if (out == NULL) {           /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        PyMem_Free(work);        /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(starts);      /* GCOVR_EXCL_LINE: allocation-failure path */
        PyMem_Free(ends);        /* GCOVR_EXCL_LINE: allocation-failure path */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t at = 0;
    for (Py_ssize_t index = 0; index < kept; index++) {
        if (index != 0) {
            out[at++] = '/';
        }
        for (Py_ssize_t scan = starts[index]; scan < ends[index]; scan++) {
            out[at++] = work[scan];
        }
    }
    PyObject *result = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, out, at);
    PyMem_Free(work);
    PyMem_Free(starts);
    PyMem_Free(ends);
    PyMem_Free(out);
    return result;
}

PyObject *turbohtml_url_remove_dot_segments(PyObject *Py_UNUSED(module), PyObject *arg) {
    if (!PyUnicode_Check(arg)) {
        PyErr_SetString(PyExc_TypeError, "_url_remove_dot_segments() argument must be str");
        return NULL;
    }
    return remove_dot_segments(arg, 0);
}

PyObject *th_url_remove_dot_segments(PyObject *path) {
    return remove_dot_segments(path, 0);
}

PyObject *th_url_remove_file_dot_segments(PyObject *path) {
    return remove_dot_segments(path, 1);
}

/* Where the authority th_url_split reads from work[lo,hi) ends: past the scheme, the slashes after it, and the run up
   to the next '/', '\', '?' or '#'; the start of the URL when it has no scheme. These are the special-scheme rules, the
   ones the http and https URLs clean keeps are split by. The authority is read from its end (the userinfo stops at the
   last '@', the site is the last labels of the host) and the URL parser keeps '<', '>' and '"' in the userinfo and '"'
   in the host, so a cut inside it can leave a different host than the one the parser reads. The caller's range holds a
   delimiter above 0x20, which stops the control run and the slash run before hi. */
static Py_ssize_t scrub_authority_end(const Py_UCS4 *work, Py_ssize_t lo, Py_ssize_t hi) {
    while (work[lo] <= 0x20) {
        lo++; /* a control a CDATA wrapper hid from the edge strip, which th_url_split strips before the scheme */
    }
    Py_ssize_t colon = th_url_scheme_colon(work, lo, hi);
    if (colon < 0) {
        return lo;
    }
    Py_ssize_t index = colon + 1;
    while (url_slash(work[index], 1)) {
        index++;
    }
    while (index < hi && !url_slash(work[index], 1) && work[index] != '?' && work[index] != '#') {
        index++;
    }
    return index;
}

/* Whether cutting work[cut,end), the rest of the authority from a markup delimiter on, leaves the host the URL parser
   reads alone. An '@' in it turns what is kept into userinfo, so the host is elsewhere and the cut would rename it.
   Without one the host runs through the cut text, and a '<' or '>' there is a forbidden host code point: the URL parser
   rejects the URL and no browser reads another host from it. That leaves a '"', which a host may hold: the cut is then
   the tail of the host's last label, which resolves nowhere, unless a '.' follows that makes what is kept a subdomain,
   whether spelled out, percent-encoded, or a non-ASCII code point IDNA maps to one. */
static int scrub_cut_keeps_host(const Py_UCS4 *work, Py_ssize_t cut, Py_ssize_t end) {
    int rejected = 0;
    int extends = 0;
    for (Py_ssize_t index = cut; index < end; index++) {
        Py_UCS4 ch = work[index];
        if (ch == '@') {
            return 0;
        }
        rejected |= ch == '<' || ch == '>';
        extends |= ch == '.' || ch == '%' || ch >= 0x80;
    }
    return rejected || !extends;
}

/* The cut for the markup delimiter at work[index]. An authority the cut would rename is kept whole, so the cut moves
   to the first delimiter after it. Out of line, so the truncation loop in turbohtml_url_scrub keeps its shape. */
static TH_NOINLINE Py_ssize_t scrub_cut(const Py_UCS4 *work, Py_ssize_t lo, Py_ssize_t hi, Py_ssize_t index) {
    Py_ssize_t authority = scrub_authority_end(work, lo, hi);
    if (index >= authority || scrub_cut_keeps_host(work, index, authority)) {
        return index;
    }
    Py_ssize_t next = authority;
    while (next < hi && work[next] != '<' && work[next] != '>' && work[next] != '"') {
        next++;
    }
    return next;
}

/* _url_scrub(url): undo the HTML transport damage a scraped URL carries before it is split. It strips the leading and
   trailing C0-control and space bytes the WHATWG basic parser removes (spec 4.4 steps 1-2), drops every whitespace
   character str.split() would so a URL broken across lines rejoins, unwraps a <![CDATA[...]]> wrapper, truncates at the
   first '<', '>', or '"' a stray markup delimiter left (one inside the authority only when the cut cannot rename the
   host), undoes a leftover &amp; escape, and drops a trailing '&' left dangling after a '/'. Replaces the Python
   scrub's strip/split/join, regex split, and replace chain, run once per URL. */
PyObject *turbohtml_url_scrub(PyObject *Py_UNUSED(module), PyObject *arg) {
    if (!PyUnicode_Check(arg)) {
        PyErr_SetString(PyExc_TypeError, "_url_scrub() argument must be str");
        return NULL;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(arg);
    int kind = PyUnicode_KIND(arg);
    const void *data = PyUnicode_DATA(arg);
    /* strip(_C0_AND_SPACE): the edge run of code points at or below U+0020, which includes the non-whitespace C0
       controls str.split() would keep in the middle */
    Py_ssize_t start = 0;
    Py_ssize_t end = len;
    while (start < end && PyUnicode_READ(kind, data, start) <= 0x20) {
        start++;
    }
    while (end > start && PyUnicode_READ(kind, data, end - 1) <= 0x20) {
        end--;
    }
    Py_UCS4 *work = PyMem_Malloc((size_t)(end - start + 1) * sizeof(Py_UCS4));
    if (work == NULL) {          /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return PyErr_NoMemory(); /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* drop the ASCII tab and line breaks the URL standard removes everywhere, so a URL broken across lines rejoins; the
       other whitespace stays for the split and the percent-encoder, which encode it where a browser does */
    Py_ssize_t count = 0;
    for (Py_ssize_t index = start; index < end; index++) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, index);
        if (ch != '\t' && ch != '\n' && ch != '\r') {
            work[count++] = ch;
        }
    }
    Py_ssize_t lo = 0;
    Py_ssize_t hi = count;
    static const Py_UCS4 CDATA_OPEN[] = {'<', '!', '[', 'C', 'D', 'A', 'T', 'A', '['};
    Py_ssize_t cdata_len = (Py_ssize_t)(sizeof(CDATA_OPEN) / sizeof(CDATA_OPEN[0]));
    int is_cdata = hi - lo >= cdata_len;
    for (Py_ssize_t index = 0; is_cdata && index < cdata_len; index++) {
        is_cdata = work[lo + index] == CDATA_OPEN[index];
    }
    if (is_cdata) {
        lo += cdata_len;
        if (hi - lo >= 3 && work[hi - 3] == ']' && work[hi - 2] == ']' && work[hi - 1] == '>') {
            hi -= 3; /* removesuffix("]]>") applies only after the prefix was stripped */
        }
    }
    for (Py_ssize_t index = lo; index < hi; index++) { /* truncate at the first markup delimiter, the regex split */
        Py_UCS4 ch = work[index];
        if (ch == '<' || ch == '>' || ch == '"') {
            hi = scrub_cut(work, lo, hi, index);
            break;
        }
    }
    /* replace("&amp;", "&") in place: the write cursor never overtakes the read cursor, so no second buffer is needed
     */
    Py_ssize_t at = 0;
    for (Py_ssize_t index = lo; index < hi;) {
        if (hi - index >= 5 && work[index] == '&' && work[index + 1] == 'a' && work[index + 2] == 'm' &&
            work[index + 3] == 'p' && work[index + 4] == ';') {
            work[at++] = '&';
            index += 5;
        } else {
            work[at++] = work[index];
            index++;
        }
    }
    Py_ssize_t before_trim = at;
    while (at > 0 && work[at - 1] <= 0x20) {
        at--;
    }
    /* Normalization drops empty query/fragment markers, which can leave a dangling '&' for the next clean pass. */
    if (at < before_trim) {
        if (at >= 4 && work[at - 4] == '/' && work[at - 3] == '&' && work[at - 2] == '?' && work[at - 1] == '#') {
            at -= 2;
        } else if (at >= 3 && work[at - 3] == '/' && work[at - 2] == '&' &&
                   (work[at - 1] == '?' || work[at - 1] == '#')) {
            at--;
        }
    }
    if (at >= 2 && work[at - 2] == '/' && work[at - 1] == '&') {
        at -= 1; /* removesuffix("&") on a "/&" tail, the dangling separator a stripped &amp; can leave */
    }
    PyObject *result = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, work, at);
    PyMem_Free(work);
    return result;
}

/* _url_variant_key(url): collapse the scheme and a bare trailing slash so the http/https and slash twins of one address
   deduplicate. The key is everything after the first "://" (nothing when the URL carries no authority marker); a key
   holding a '?' or '#' keeps its trailing slashes, since there a slash is content, otherwise the trailing run is
   trimmed. Runs once per surviving link in the extract_links dedup walk. */
PyObject *turbohtml_url_variant_key(PyObject *Py_UNUSED(module), PyObject *arg) {
    if (!PyUnicode_Check(arg)) {
        PyErr_SetString(PyExc_TypeError, "_url_variant_key() argument must be str");
        return NULL;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(arg);
    int kind = PyUnicode_KIND(arg);
    const void *data = PyUnicode_DATA(arg);
    Py_ssize_t start = len; /* the partition("://")[2] start, or len (an empty remainder) when the marker is absent */
    for (Py_ssize_t index = 0; index + 2 < len; index++) {
        if (PyUnicode_READ(kind, data, index) == ':' && PyUnicode_READ(kind, data, index + 1) == '/' &&
            PyUnicode_READ(kind, data, index + 2) == '/') {
            start = index + 3;
            break;
        }
    }
    Py_ssize_t end = len;
    int keep_slashes = 0;
    for (Py_ssize_t index = start; index < len; index++) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, index);
        if (ch == '?' || ch == '#') {
            keep_slashes = 1;
            break;
        }
    }
    if (!keep_slashes) {
        while (end > start && PyUnicode_READ(kind, data, end - 1) == '/') {
            end--;
        }
    }
    return PyUnicode_Substring(arg, start, end);
}

/* Percent-encode one component for its set, rewrapping the encoder's UnicodeEncodeError as the ValueError
   normalize_url raises, so a lone surrogate reports the "cannot be percent-encoded" message with the component. */
static PyObject *encode_component(PyObject *text, int set_id, int special_path) {
    PyObject *encoded = percent_encode_obj(text, set_id, special_path);
    if (encoded != NULL) {
        return encoded;
    }
    if (!PyErr_ExceptionMatches(PyExc_UnicodeEncodeError)) { /* GCOVR_EXCL_BR_LINE: encoder OOM */
        return NULL;                                         /* GCOVR_EXCL_LINE: allocation failure */
    }
    PyObject *type;
    PyObject *value;
    PyObject *traceback;
    PyErr_Fetch(&type, &value, &traceback);
    PyErr_NormalizeException(&type, &value, &traceback);
    PyObject *reason = PyObject_GetAttrString(value, "reason"); /* UnicodeEncodeError always carries a reason str */
    if (reason != NULL) {                                       /* GCOVR_EXCL_BR_LINE: reason lookup OOM */
        PyErr_Format(PyExc_ValueError, "URL component %R has a character that cannot be percent-encoded: %U", text,
                     reason);
    }
    Py_XDECREF(reason); /* GCOVR_EXCL_BR_LINE: reason lookup OOM */
    Py_DECREF(type);
    Py_DECREF(value);
    Py_XDECREF(traceback);
    return NULL;
}

PyObject *th_url_encode_component(PyObject *text, int set_id) {
    return encode_component(text, set_id, 0);
}

PyObject *th_url_encode_special_path(PyObject *text) {
    return encode_component(text, TH_URL_SET_PATH, 1);
}

/* Percent-encode the query pair query[start:end) for the query set. */
static PyObject *encode_pair(PyObject *query, Py_ssize_t start, Py_ssize_t end, int set_id) {
    PyObject *pair = PyUnicode_Substring(query, start, end);
    if (pair == NULL) { /* GCOVR_EXCL_BR_LINE: substring of an existing string cannot fail here */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *encoded = th_url_encode_component(pair, set_id);
    Py_DECREF(pair);
    return encoded;
}

/* _url_normalize_query(query, allow, deny, strict, content, language): drop denied, tracker, or non-allowlisted query
   parameters, encode each survivor for the query set, and sort them, the per-pair loop the crawl cleaner ran in Python.
   `allow` is a lowercased name set or None (keep only these), `deny` a lowercased name set (always drop); `strict`
   keeps only the `content` and `language` parameter names. Each pair's key is percent-decoded and lowercased for the
   filter, while the kept pair keeps its raw encoding. Runs once per URL query (and per query-shaped fragment). */
PyObject *turbohtml_url_normalize_query(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *query;
    PyObject *allow;
    PyObject *deny;
    int strict;
    PyObject *content;
    PyObject *language;
    if (!PyArg_ParseTuple(args, "UOOpOO", &query, &allow, &deny, &strict, &content, &language)) {
        return NULL;
    }
    return th_url_normalize_query(query, allow, deny, strict, content, language, TH_URL_SET_QUERY);
}

TH_LINE_ALIGNED PyObject *th_url_normalize_query(PyObject *query, PyObject *allow, PyObject *deny, int strict,
                                                 PyObject *content, PyObject *language, int set_id) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(query);
    int kind = PyUnicode_KIND(query);
    const void *data = PyUnicode_DATA(query);
    PyObject *kept = PyList_New(0);
    if (kept == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t pair_start = 0;
    for (Py_ssize_t index = 0; index <= len; index++) {
        if (index != len && PyUnicode_READ(kind, data, index) != '&') {
            continue;
        }
        if (index == pair_start) { /* an empty pair, which "".split("&") drops */
            pair_start = index + 1;
            continue;
        }
        Py_ssize_t key_end = pair_start;
        while (key_end < index && PyUnicode_READ(kind, data, key_end) != '=') {
            key_end++;
        }
        PyObject *raw_key = PyUnicode_Substring(query, pair_start, key_end);
        if (raw_key == NULL) { /* GCOVR_EXCL_BR_LINE: substring of an existing string cannot fail here */
            goto error;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *decoded = th_url_percent_decode_obj(raw_key);
        Py_DECREF(raw_key);
        if (decoded == NULL) { /* GCOVR_EXCL_BR_LINE: decode only fails on the excluded allocation path */
            goto error;        /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *key = PyObject_CallMethod(decoded, "lower", NULL);
        Py_DECREF(decoded);
        if (key == NULL) { /* GCOVR_EXCL_BR_LINE: str.lower cannot fail on a decoded key */
            goto error;    /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int drop = PySet_Contains(deny, key);
        if (drop == 0) {
            if (allow != Py_None) {
                drop = !PySet_Contains(allow, key);
            } else if (strict) {
                drop = !(PySet_Contains(content, key) || PySet_Contains(language, key));
            } else {
                drop = th_url_is_tracker_obj(key);
            }
        }
        if (drop < 0) { /* the tracker test hit a lone-surrogate key with no UTF-8 form; propagate its error */
            Py_DECREF(key);
            goto error;
        }
        if (drop == 0) {
            PyObject *encoded = encode_pair(query, pair_start, index, set_id);
            if (encoded == NULL) {
                Py_DECREF(key);
                goto error;
            }
            /* sort each survivor by (lowercased key, encoded pair), the tuple order sorted(kept) compares */
            PyObject *pair = PyTuple_Pack(2, key, encoded);
            Py_DECREF(encoded);
            if (pair == NULL || PyList_Append(kept, pair) < 0) { /* GCOVR_EXCL_BR_LINE: append cannot fail here */
                Py_XDECREF(pair);                                /* GCOVR_EXCL_LINE: allocation-failure path */
                Py_DECREF(key);                                  /* GCOVR_EXCL_LINE: allocation-failure path */
                goto error;                                      /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            Py_DECREF(pair);
        }
        Py_DECREF(key);
        pair_start = index + 1;
    }
    if (PyList_Sort(kept) < 0) { /* GCOVR_EXCL_BR_LINE: a list of (str, str) tuples sorts without error */
        goto error;              /* GCOVR_EXCL_LINE: sort-failure path */
    }
    Py_ssize_t survivors = PyList_GET_SIZE(kept);
    PyObject *values = PyList_New(survivors);
    if (values == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        goto error;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    for (Py_ssize_t index = 0; index < survivors; index++) {
        PyObject *encoded = PyTuple_GET_ITEM(PyList_GET_ITEM(kept, index), 1);
        Py_INCREF(encoded);
        PyList_SET_ITEM(values, index, encoded);
    }
    Py_DECREF(kept);
    PyObject *separator = PyUnicode_FromString("&");
    if (separator == NULL) { /* GCOVR_EXCL_BR_LINE: interning "&" cannot fail here */
        Py_DECREF(values);   /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *result = PyUnicode_Join(separator, values);
    Py_DECREF(separator);
    Py_DECREF(values);
    return result;
error:
    Py_DECREF(kept);
    return NULL;
}

/* An ASCII lowercase letter, the [a-z] the language-segment pattern matches (the leading path segment is already
   lowercased, so an uppercase or non-ASCII code point fails and the segment is not a language marker). */
static int is_ascii_lower(Py_UCS4 ch) {
    return ch >= 'a' && ch <= 'z';
}

/* The two-letter language code the leading path segment carries, or -1 for a segment that is not a language marker.
   Mirrors _LANGUAGE_SEGMENT.fullmatch: exactly two lowercase letters, optionally followed by a '-'/'_' separator and a
   two- or three-letter subtag, with nothing else. `code` receives the first two code points on a match. */
static int language_segment_code(const Py_UCS4 *segment, Py_ssize_t len, Py_UCS4 code[2]) {
    if (len != 2 && len != 5 && len != 6) {
        return -1;
    }
    if (!is_ascii_lower(segment[0]) || !is_ascii_lower(segment[1])) {
        return -1;
    }
    if (len != 2) {
        if (segment[2] != '-' && segment[2] != '_') {
            return -1;
        }
        for (Py_ssize_t index = 3; index < len; index++) {
            if (!is_ascii_lower(segment[index])) {
                return -1;
            }
        }
    }
    code[0] = segment[0];
    code[1] = segment[1];
    return 0;
}

/* The leading path segment as a language marker reads it (RFC 3986 section 6.2.2.2): a percent-encoded unreserved
   character is equivalent to its decoded form, so it is decoded, while an escape of any other character stays literal
   and fails the marker test. Writes at most `cap` lowercased characters and returns their count, or -1 when the segment
   holds a literal escape, a malformed escape, or more than `cap` characters. */
static Py_ssize_t decode_marker_segment(int kind, const void *data, Py_ssize_t start, Py_ssize_t end, Py_UCS4 *out,
                                        Py_ssize_t cap) {
    static const char UNRESERVED[] = TH_URL_ALPHA "0123456789-._~";
    Py_ssize_t count = 0;
    for (Py_ssize_t index = start; index < end; index++) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, index);
        if (ch == '%') {
            int high = index + 2 < end ? hex_value(PyUnicode_READ(kind, data, index + 1)) : -1;
            int low = high >= 0 ? hex_value(PyUnicode_READ(kind, data, index + 2)) : -1;
            if (low < 0) {
                return -1;
            }
            ch = (Py_UCS4)(high * 16 + low);
            if (!th_url_in_set((unsigned char)ch, UNRESERVED, sizeof(UNRESERVED) - 1)) {
                return -1;
            }
            ch = lower_ascii(ch);
            index += 2;
        }
        if (count == cap) {
            return -1;
        }
        out[count++] = ch;
    }
    return count;
}

/* Whether the two-letter code[2] is a known ISO 639-1 language that differs from `language`, so a URL marked for it
   points at another language and the filter rejects the URL. Returns 1 to reject, 0 to keep, -1 on error. */
static int language_code_rejects(const Py_UCS4 code[2], PyObject *language, PyObject *iso_639_1) {
    PyObject *code_obj = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, code, 2);
    if (code_obj == NULL) { /* GCOVR_EXCL_BR_LINE: a two-code-point string cannot fail to build */
        return -1;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int known = PySet_Contains(iso_639_1, code_obj);
    int differs = known > 0 ? PyUnicode_Compare(code_obj, language) != 0 : 0;
    Py_DECREF(code_obj);
    if (known < 0) { /* GCOVR_EXCL_BR_LINE: a two-letter str is hashable, so membership cannot error */
        return -1;   /* GCOVR_EXCL_LINE: membership-failure path */
    }
    return known > 0 && differs;
}

/* Whether the query carries a lang/language parameter naming a different language, so the URL is rejected. Returns 1 to
   reject, 0 to keep, -1 on error. */
static int language_query_rejects(PyObject *query, PyObject *language, PyObject *language_params) {
    Py_ssize_t len = PyUnicode_GET_LENGTH(query);
    int kind = PyUnicode_KIND(query);
    const void *data = PyUnicode_DATA(query);
    Py_ssize_t pair_start = 0;
    for (Py_ssize_t index = 0; index <= len; index++) {
        if (index != len && PyUnicode_READ(kind, data, index) != '&') {
            continue;
        }
        Py_ssize_t equals = pair_start;
        while (equals < index && PyUnicode_READ(kind, data, equals) != '=') {
            equals++;
        }
        if (equals < index) { /* a pair with a '=' separator, the only shape carrying a language value */
            PyObject *raw_key = PyUnicode_Substring(query, pair_start, equals);
            if (raw_key == NULL) { /* GCOVR_EXCL_BR_LINE: substring of an existing string cannot fail here */
                return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            PyObject *decoded_key = th_url_percent_decode_obj(raw_key);
            Py_DECREF(raw_key);
            if (decoded_key == NULL) { /* GCOVR_EXCL_BR_LINE: decode only fails on the excluded allocation path */
                return -1;             /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            PyObject *key = PyObject_CallMethod(decoded_key, "lower", NULL);
            Py_DECREF(decoded_key);
            if (key == NULL) { /* GCOVR_EXCL_BR_LINE: str.lower cannot fail on a decoded key */
                return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            int is_language = PySet_Contains(language_params, key);
            Py_DECREF(key);
            if (is_language < 0) { /* GCOVR_EXCL_BR_LINE: a str key is hashable, so membership cannot error */
                return -1;         /* GCOVR_EXCL_LINE: membership-failure path */
            }
            if (is_language) {
                PyObject *raw_value = PyUnicode_Substring(query, equals + 1, index);
                if (raw_value == NULL) { /* GCOVR_EXCL_BR_LINE: substring of an existing string cannot fail here */
                    return -1;           /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                PyObject *decoded_value = th_url_percent_decode_obj(raw_value);
                Py_DECREF(raw_value);
                if (decoded_value == NULL) { /* GCOVR_EXCL_BR_LINE: decode only fails on the excluded alloc path */
                    return -1;               /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                PyObject *code = PyObject_CallMethod(decoded_value, "lower", NULL);
                Py_DECREF(decoded_value);
                if (code == NULL) { /* GCOVR_EXCL_BR_LINE: str.lower cannot fail on a decoded value */
                    return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
                }
                Py_ssize_t code_len = PyUnicode_GET_LENGTH(code);
                int mismatched = code_len > 0 && PyUnicode_Tailmatch(code, language, 0, code_len, -1) == 0;
                Py_DECREF(code);
                if (mismatched) {
                    return 1;
                }
            }
        }
        pair_start = index + 1;
    }
    return 0;
}

/* _url_language_matches(query, path, hostname, language, strict, language_params, iso_639_1): judge a URL's own
   language markers against the target `language`, the URL-based heuristics clean_url's language filter runs. A
   lang/language query parameter, a leading path segment that is an ISO 639-1 tag (its percent-encoded unreserved
   characters decoded), and -- in strict mode -- a two-letter host label each reject the URL when they name a different
   language. `path` and `query` are raw components; `hostname` is the canonical host the cleaner emits, so its label is
   the one a browser opens. Returns True to keep, False to reject. Runs once per URL, only when a language filter is
   active. */
PyObject *turbohtml_url_language_matches(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *query;
    PyObject *path;
    PyObject *hostname;
    PyObject *language;
    int strict;
    PyObject *language_params;
    PyObject *iso_639_1;
    if (!PyArg_ParseTuple(args, "UUUUpOO", &query, &path, &hostname, &language, &strict, &language_params,
                          &iso_639_1)) {
        return NULL;
    }
    int matches = th_url_language_matches(query, path, hostname, language, strict, language_params, iso_639_1);
    if (matches < 0) { /* GCOVR_EXCL_BR_LINE: the filter only fails on the excluded alloc paths */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    return PyBool_FromLong(matches);
}

int th_url_language_matches(PyObject *query, PyObject *path, PyObject *hostname, PyObject *language, int strict,
                            PyObject *language_params, PyObject *iso_639_1) {
    int rejected = language_query_rejects(query, language, language_params);
    if (rejected < 0) { /* GCOVR_EXCL_BR_LINE: the decode/lower/membership steps only fail on the excluded alloc path */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (rejected) {
        return 0;
    }
    PyObject *lowered = PyObject_CallMethod(path, "lower", NULL);
    if (lowered == NULL) { /* GCOVR_EXCL_BR_LINE: str.lower cannot fail on a path component */
        return -1;         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(lowered);
    int kind = PyUnicode_KIND(lowered);
    const void *data = PyUnicode_DATA(lowered);
    Py_ssize_t leading_start = 0;
    while (leading_start < len && PyUnicode_READ(kind, data, leading_start) == '/') {
        leading_start++; /* skip empty segments so the first non-empty path segment is the language marker */
    }
    Py_ssize_t leading_end = leading_start;
    while (leading_end < len && PyUnicode_READ(kind, data, leading_end) != '/') {
        leading_end++;
    }
    Py_UCS4 segment[6];
    Py_UCS4 code[2];
    int rejects = 0;
    Py_ssize_t leading_len = decode_marker_segment(kind, data, leading_start, leading_end, segment, 6);
    if (leading_len >= 2 && language_segment_code(segment, leading_len, code) == 0) {
        rejects = language_code_rejects(code, language, iso_639_1);
    }
    Py_DECREF(lowered);
    if (rejects < 0) { /* GCOVR_EXCL_BR_LINE: building a two-letter code and testing membership cannot error */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (rejects) {
        return 0;
    }
    if (strict) {
        Py_ssize_t host_len = PyUnicode_GET_LENGTH(hostname);
        int host_kind = PyUnicode_KIND(hostname);
        const void *host_data = PyUnicode_DATA(hostname);
        Py_ssize_t label_end = 0;
        while (label_end < host_len && PyUnicode_READ(host_kind, host_data, label_end) != '.') {
            label_end++;
        }
        if (label_end == 2) {
            code[0] = PyUnicode_READ(host_kind, host_data, 0);
            code[1] = PyUnicode_READ(host_kind, host_data, 1);
            int label_rejects = language_code_rejects(code, language, iso_639_1);
            if (label_rejects < 0) { /* GCOVR_EXCL_BR_LINE: a two-letter code test cannot error */
                return -1;           /* GCOVR_EXCL_LINE: membership-failure path */
            }
            if (label_rejects) {
                return 0;
            }
        }
    }
    return 1;
}
