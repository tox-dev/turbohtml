/* The crawl-oriented URL cleaner behind turbohtml.extract.clean_url, normalize_url and extract_links.

   url.c holds the WHATWG primitives (split, percent-encode, dot-segment removal, relative join, the query and language
   filters); this unit is the pipeline that runs them in the order the spec and courlan/w3lib users expect, and the
   page walk that feeds anchors into it. The shim keeps only the option record: the knobs arrive here as plain flags
   and name sets, and every decision about what a caller gets back -- which URLs survive, in which spelling, and which
   anchors count -- is made here.

   Normalization: lowercase scheme and host, domain-to-ASCII for a registered name (host parsing, URL standard 3.5),
   default-port removal (port state), dot-segment resolution (path state), the component percent-encode sets (1.3), the
   empty-path-to-"/" serialization of a special URL (4.5), then the beyond-spec query sort and tracker removal and the
   fragment scrub. Cleaning wraps that in the scrub of markup damage and the web-scheme, host and language gates.
   Extraction walks the anchors, resolves each against the document base, cleans it, and deduplicates the http/https
   and trailing-slash twins, first in document order winning. */

#include "core/ascii.h"
#include "core/common.h"
#include "dom/nodes.h"
#include "tokenizer/binding.h" /* Py_BEGIN_CRITICAL_SECTION shim for the GIL/pre-3.13 build */
#include "url/url.h"

#include <string.h>

/* The knobs of turbohtml.extract.UrlCleaning, plus the two vocabularies the shim holds as configuration. `allow` is a
   lowercased name set or None, `deny` a lowercased name set; `language` is an ISO 639-1 code or None. */
typedef struct {
    int strict;
    int trailing_slash;
    int strip_fragment;
    PyObject *allow;
    PyObject *deny;
    PyObject *content;
    PyObject *language_params;
    PyObject *language;
    PyObject *iso_639_1;
} clean_options;

/* A new set holding the lowercased spelling of every name in `names`, or None when `names` is None: the query filter
   compares decoded, lowercased parameter names, so the caller's allow and deny lists fold once per call. */
static PyObject *lowered_names(PyObject *names, const char *field) {
    if (names == Py_None) {
        return Py_NewRef(Py_None);
    }
    /* a str is iterable, so query_deny="id" would otherwise drop the parameters i and d */
    if (PyUnicode_Check(names) || PyBytes_Check(names) || PyByteArray_Check(names)) {
        PyErr_Format(PyExc_TypeError, "%s must be a collection of str, not %.100s", field, Py_TYPE(names)->tp_name);
        return NULL;
    }
    PyObject *iterator = PyObject_GetIter(names);
    if (iterator == NULL) {
        return NULL;
    }
    PyObject *lowered = PySet_New(NULL);
    if (lowered == NULL) {   /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        Py_DECREF(iterator); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;         /* GCOVR_EXCL_LINE */
    }
    PyObject *name;
    while ((name = PyIter_Next(iterator)) != NULL) {
        if (!PyUnicode_Check(name)) {
            PyErr_Format(PyExc_TypeError, "query parameter names must be str, got %s", Py_TYPE(name)->tp_name);
            Py_DECREF(name);
            break;
        }
        PyObject *folded = th_str_method(name, "lower");
        Py_DECREF(name);
        if (folded == NULL) { /* GCOVR_EXCL_BR_LINE: str.lower only fails on allocation failure */
            break;            /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int added = PySet_Add(lowered, folded);
        Py_DECREF(folded);
        if (added < 0) { /* GCOVR_EXCL_BR_LINE: a str insert only fails on allocation failure */
            break;       /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    Py_DECREF(iterator);
    if (PyErr_Occurred()) {
        Py_DECREF(lowered);
        return NULL;
    }
    return lowered;
}

/* Fill the options from the trailing arguments every entry point shares; returns -1 with an error set. `allow` and
   `deny` are owned by the options afterwards, so clean_options_clear must run. */
static int clean_options_take(clean_options *options, PyObject *allow, PyObject *deny) {
    if (deny == Py_None) { /* only the allowlist has a None form: the query filter tests deny membership */
        PyErr_SetString(PyExc_TypeError, "query_deny must be a frozenset of str, not None");
        return -1;
    }
    options->allow = lowered_names(allow, "query_allow");
    if (options->allow == NULL) {
        return -1;
    }
    options->deny = lowered_names(deny, "query_deny");
    return options->deny == NULL ? -1 : 0;
}

/* The language gates read the language as a str: UrlCleaning checks it on construction, but an instance rebuilt by
   pickle or object.__setattr__ skips that. Returns -1 with a TypeError set. */
static int clean_options_check_language(const clean_options *options) {
    if (options->language == Py_None || PyUnicode_Check(options->language)) {
        return 0;
    }
    PyErr_Format(PyExc_TypeError, "language must be a str or None, not %.100s", Py_TYPE(options->language)->tp_name);
    return -1;
}

static void clean_options_clear(clean_options *options) {
    Py_XDECREF(options->allow);
    Py_XDECREF(options->deny);
}

static int str_equals(PyObject *text, const char *literal) {
    return PyUnicode_CompareWithASCIIString(text, literal) == 0;
}

/* Whether `text` starts with `literal`, without materializing a str for the literal. */
static int str_has_prefix(PyObject *text, const char *literal) {
    Py_ssize_t width = (Py_ssize_t)strlen(literal);
    if (PyUnicode_GET_LENGTH(text) < width) {
        return 0;
    }
    int kind = PyUnicode_KIND(text);
    const void *data = PyUnicode_DATA(text);
    for (Py_ssize_t index = 0; index < width; index++) {
        if (PyUnicode_READ(kind, data, index) != (Py_UCS4)(unsigned char)literal[index]) {
            return 0;
        }
    }
    return 1;
}

static int str_holds(PyObject *text, Py_UCS4 needle) {
    return PyUnicode_FindChar(text, needle, 0, PyUnicode_GET_LENGTH(text), 1) >= 0;
}

static PyObject *port_suffix(const th_url_parts *parts) {
    PyObject *port = parts->part[TH_URL_PORT];
    Py_ssize_t len = PyUnicode_GET_LENGTH(port);
    if (!parts->has_port || len == 0) {
        return PyUnicode_FromString("");
    }
    int kind = PyUnicode_KIND(port);
    const void *data = PyUnicode_DATA(port);
    unsigned int value = 0;
    for (Py_ssize_t index = 0; index < len; index++) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, index);
        if (ch < '0' || ch > '9' || value > (65535 - (ch - '0')) / 10) {
            PyErr_SetString(PyExc_ValueError, "invalid URL port");
            return NULL;
        }
        value = value * 10 + (unsigned int)(ch - '0');
    }
    static const struct {
        const char *scheme;
        unsigned int port;
    } defaults[] = {{"ftp", 21}, {"http", 80}, {"ws", 80}, {"https", 443}, {"wss", 443}};
    PyObject *scheme = parts->part[TH_URL_SCHEME];
    for (size_t index = 0; index < sizeof(defaults) / sizeof(*defaults); index++) {
        if (value == defaults[index].port && str_equals(scheme, defaults[index].scheme)) {
            return PyUnicode_FromString("");
        }
    }
    return th_str_format(":%u", value);
}

static PyObject *normalize_userinfo(PyObject *userinfo) {
    Py_ssize_t length = PyUnicode_GET_LENGTH(userinfo);
    Py_ssize_t colon = PyUnicode_FindChar(userinfo, ':', 0, length, 1);
    PyObject *username = colon < 0 ? Py_NewRef(userinfo) : PyUnicode_Substring(userinfo, 0, colon);
    if (username == NULL) { /* GCOVR_EXCL_BR_LINE: substring of an existing str only fails on allocation */
        return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *encoded_username = th_url_encode_component(username, TH_URL_SET_USERINFO);
    Py_DECREF(username);
    if (encoded_username == NULL) {
        return NULL;
    }
    if (colon < 0 || colon + 1 == length) {
        return encoded_username;
    }
    PyObject *password = PyUnicode_Substring(userinfo, colon + 1, length);
    if (password == NULL) {          /* GCOVR_EXCL_BR_LINE: substring of an existing str only fails on allocation */
        Py_DECREF(encoded_username); /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;                 /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *encoded_password = th_url_encode_component(password, TH_URL_SET_USERINFO);
    Py_DECREF(password);
    if (encoded_password == NULL) {
        Py_DECREF(encoded_username);
        return NULL;
    }
    PyObject *result = th_str_format("%U:%U", encoded_username, encoded_password);
    Py_DECREF(encoded_username);
    Py_DECREF(encoded_password);
    return result;
}

/* The WHATWG-canonical host of an authority: checked for a web URL, so a host a browser cannot fetch comes back None
   or raises a ValueError. */
static PyObject *canonical_host(const th_url_parts *parts, int checked) {
    if (checked) {
        return th_url_host_canonical_checked(parts->part[TH_URL_HOST], parts->kind);
    }
    return parts->opaque_host && parts->kind != TH_HOST_IPV6
               ? th_url_opaque_host_canonical(parts->part[TH_URL_HOST])
               : th_url_host_canonical(parts->part[TH_URL_HOST], parts->kind);
}

/* The authority rebuilt from its canonical host (borrowed; None when the host is not fetchable) and port. */
static PyObject *netloc_from_host(const th_url_parts *parts, PyObject *canonical, int web_only) {
    if (canonical == Py_None) {
        return Py_NewRef(canonical);
    }
    PyObject *host = parts->kind == TH_HOST_IPV6 ? th_str_format("[%U]", canonical) : Py_NewRef(canonical);
    if (host == NULL) { /* GCOVR_EXCL_BR_LINE: the host fold only fails on allocation failure */
        return NULL;    /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *suffix = port_suffix(parts);
    if (suffix == NULL) {
        Py_DECREF(host);
        return NULL;
    }
    PyObject *userinfo = parts->part[TH_URL_USERINFO];
    PyObject *netloc;
    if (PyUnicode_GET_LENGTH(userinfo) == 0) {
        netloc = th_str_format("%U%U", host, suffix);
    } else {
        PyObject *encoded_userinfo = normalize_userinfo(userinfo);
        if (encoded_userinfo == NULL) {
            Py_DECREF(suffix);
            Py_DECREF(host);
            return NULL;
        }
        netloc = PyUnicode_GET_LENGTH(encoded_userinfo) > 0 ? th_str_format("%U@%U%U", encoded_userinfo, host, suffix)
                                                            : th_str_format("%U%U", host, suffix);
        Py_DECREF(encoded_userinfo);
    }
    Py_DECREF(suffix);
    if (netloc == NULL) { /* GCOVR_EXCL_BR_LINE: rebuilding the authority only fails on allocation failure */
        Py_DECREF(host);  /* GCOVR_EXCL_LINE: allocation-failure path */
        return NULL;      /* GCOVR_EXCL_LINE */
    }
    /* Port normalization can erase the colon that admitted a dotless host. */
    if (web_only && !str_holds(host, '.') && !str_holds(netloc, ':')) {
        Py_SETREF(netloc, Py_NewRef(Py_None));
    }
    Py_DECREF(host);
    return netloc;
}

static PyObject *normalize_netloc(const th_url_parts *parts, int web_only, int checked) {
    PyObject *canonical = canonical_host(parts, checked);
    if (canonical == NULL) {
        return NULL;
    }
    PyObject *netloc = netloc_from_host(parts, canonical, web_only);
    Py_DECREF(canonical);
    return netloc;
}

/* The query with denied, tracker, or non-allowlisted parameters dropped and the rest sorted. */
static PyObject *normalize_query(PyObject *query, const clean_options *options, int set_id) {
    return th_url_normalize_query(query, options->allow, options->deny, options->strict, options->content,
                                  options->language_params, set_id);
}

/* The fragment percent-encoded, after scrubbing one shaped like a query string the way the query is: a `&`-joined
   list goes through the query filter, a lone `key=value` is dropped when the key is a tracker. */
static PyObject *normalize_fragment(PyObject *fragment, const clean_options *options) {
    if (!str_holds(fragment, '=')) {
        return th_url_encode_component(fragment, TH_URL_SET_FRAGMENT);
    }
    if (str_holds(fragment, '&')) {
        return normalize_query(fragment, options, TH_URL_SET_FRAGMENT);
    }
    Py_ssize_t equals = PyUnicode_FindChar(fragment, '=', 0, PyUnicode_GET_LENGTH(fragment), 1);
    PyObject *key = PyUnicode_Substring(fragment, 0, equals);
    if (key == NULL) { /* GCOVR_EXCL_BR_LINE: a substring only fails on allocation failure */
        return NULL;   /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *decoded = th_url_percent_decode_obj(key);
    Py_DECREF(key);
    if (decoded == NULL) { /* GCOVR_EXCL_BR_LINE: the decode only fails on allocation failure */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *lowered = PyObject_CallMethod(decoded, "lower", NULL);
    Py_DECREF(decoded);
    if (lowered == NULL) { /* GCOVR_EXCL_BR_LINE: str.lower only fails on allocation failure */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int tracker = th_url_is_tracker_obj(lowered);
    Py_DECREF(lowered);
    if (tracker < 0) { /* a key holding a lone surrogate has no UTF-8 form, the encoder's UnicodeEncodeError */
        return NULL;
    }
    return tracker ? PyUnicode_FromString("") : th_url_encode_component(fragment, TH_URL_SET_FRAGMENT);
}

static int scheme_is_special(PyObject *scheme) {
    const char *text = (const char *)PyUnicode_1BYTE_DATA(scheme);
    switch (PyUnicode_GET_LENGTH(scheme)) {
    case 2:
        return memcmp(text, "ws", 2) == 0;
    case 3:
        return memcmp(text, "ftp", 3) == 0 || memcmp(text, "wss", 3) == 0;
    case 4:
        return memcmp(text, "file", 4) == 0 || memcmp(text, "http", 4) == 0;
    case 5:
        return memcmp(text, "https", 5) == 0;
    default:
        return 0;
    }
}

static PyObject *unsplit(PyObject *scheme, PyObject *netloc, PyObject *path, PyObject *query, PyObject *fragment,
                         int has_netloc, int has_query, int has_fragment) {
    int has_scheme = PyUnicode_GET_LENGTH(scheme) > 0;
    if (!has_netloc && has_scheme && scheme_is_special(scheme)) {
        has_netloc = 1;
    }
    const char *marker = has_netloc ? "//" : str_has_prefix(path, "//") ? "/." : "";
    return th_str_format("%U%s%s%U%U%s%U%s%U", scheme, has_scheme ? ":" : "", marker, netloc, path,
                         has_query ? "?" : "", query, has_fragment ? "#" : "", fragment);
}

/* The path with a trailing slash run trimmed (any path but the root, and only without a query), the fold of
   "/dir/" and "/dir" into one form that trailing_slash=False asks for. */
static PyObject *trim_trailing_slash(PyObject *path) {
    Py_ssize_t end = PyUnicode_GET_LENGTH(path);
    while (end > 1 && PyUnicode_READ_CHAR(path, end - 1) == '/') {
        end--;
    }
    return PyUnicode_Substring(path, 0, end);
}

static PyObject *normalize_file_path(PyObject *path) {
    Py_ssize_t length = PyUnicode_GET_LENGTH(path);
    if (length == 0) {
        return PyUnicode_FromString("/");
    }
    if (length < 3 ||
        (PyUnicode_IS_ASCII(path) ? PyUnicode_1BYTE_DATA(path)[2] : PyUnicode_READ_CHAR(path, 2)) != '|') {
        if (!str_holds(path, '\\')) {
            return Py_NewRef(path);
        }
        return PyObject_CallMethod(path, "replace", "ss", "\\", "/");
    }
    PyObject *normalized =
        str_holds(path, '\\') ? PyObject_CallMethod(path, "replace", "ss", "\\", "/") : Py_NewRef(path);
    if (normalized == NULL) { /* GCOVR_EXCL_BR_LINE: replacement only fails on allocation failure */
        return NULL;          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (is_ascii_alpha(PyUnicode_READ_CHAR(normalized, 1)) &&
        (length == 3 || PyUnicode_READ_CHAR(normalized, 3) == '/')) {
        PyObject *drive_path = PyObject_CallMethod(normalized, "replace", "ssi", "|", ":", 1);
        Py_DECREF(normalized);
        return drive_path;
    }
    return normalized;
}

static PyObject *normalize_hostless_file_path(PyObject *path) {
    if (PyUnicode_GET_LENGTH(path) == 0) {
        return PyUnicode_FromString("/");
    }
    PyObject *slashed = str_holds(path, '\\') ? PyObject_CallMethod(path, "replace", "ss", "\\", "/") : Py_NewRef(path);
    if (slashed == NULL) { /* GCOVR_EXCL_BR_LINE: replacement only fails on allocation failure */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *rooted = PyUnicode_READ_CHAR(slashed, 0) == '/' ? Py_NewRef(slashed) : th_str_format("/%U", slashed);
    Py_DECREF(slashed);
    if (rooted == NULL) { /* GCOVR_EXCL_BR_LINE: formatting only fails on allocation failure */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *normalized = normalize_file_path(rooted);
    Py_DECREF(rooted);
    return normalized;
}

Py_ssize_t th_url_document_web_authority(PyObject *url) {
    if (!PyUnicode_IS_ASCII(url)) {
        return -1;
    }
    const char *text = (const char *)PyUnicode_1BYTE_DATA(url);
    Py_ssize_t length = PyUnicode_GET_LENGTH(url);
    Py_ssize_t authority = 0;
    if (length >= 7 && memcmp(text, "http://", 7) == 0) {
        authority = 7;
    } else if (length >= 8 && memcmp(text, "https://", 8) == 0) {
        authority = 8;
    } else if (length >= 6 && (memcmp(text, "ftp://", 6) == 0 || memcmp(text, "wss://", 6) == 0)) {
        authority = 6;
    } else if (length >= 5 && memcmp(text, "ws://", 5) == 0) {
        authority = 5;
    } else {
        return -1;
    }
    Py_ssize_t end = authority;
    while (end < length && text[end] != '/' && text[end] != '?' && text[end] != '#') {
        unsigned char byte = (unsigned char)text[end];
        if (!((byte >= 'a' && byte <= 'z') || (byte >= '0' && byte <= '9') || byte == '-' || byte == '.')) {
            return -1;
        }
        end++;
    }
    if (end == authority || end == length || text[end] != '/' || text[end - 1] == '.') {
        return -1;
    }
    unsigned char last = (unsigned char)text[end - 1];
    return (last >= '0' && last <= '9') || (last >= 'a' && last <= 'f') ||
                   (last == 'x' && end - authority >= 2 && text[end - 2] == '0' &&
                    (end - authority == 2 || text[end - 3] == '.'))
               ? -1
               : end;
}

PyObject *th_url_document_canonical(PyObject *url, int normalize_dot) {
    if (!normalize_dot && th_url_document_web_authority(url) >= 0) {
        return Py_NewRef(url);
    }
    th_url_parts parts;
    if (th_url_split(url, &parts, 1) < 0) {
        return NULL;
    }
    PyObject *scheme = parts.part[TH_URL_SCHEME];
    int is_file = str_equals(scheme, "file");
    int has_netloc = PyUnicode_GET_LENGTH(parts.part[TH_URL_NETLOC]) > 0;
    if ((parts.special && !is_file && PyUnicode_GET_LENGTH(parts.part[TH_URL_HOST]) == 0) ||
        (parts.has_port && PyUnicode_GET_LENGTH(parts.part[TH_URL_HOST]) == 0)) {
        th_url_parts_clear(&parts);
        PyErr_SetString(PyExc_ValueError, "special URL requires a host");
        return NULL;
    }
    if (is_file && parts.has_port) {
        th_url_parts_clear(&parts);
        PyErr_SetString(PyExc_ValueError, "file URL cannot have a port");
        return NULL;
    }
    PyObject *netloc = has_netloc ? normalize_netloc(&parts, 0, parts.special || parts.kind == TH_HOST_IPV6)
                                  : PyUnicode_FromString("");
    PyObject *path = NULL;
    PyObject *result = NULL;
    if (netloc == NULL) {
        goto done;
    }
    if (netloc == Py_None) {
        PyErr_SetString(PyExc_ValueError, "invalid URL host");
        goto done;
    }
    if (is_file) {
        if (str_holds(parts.part[TH_URL_NETLOC], '@')) {
            PyErr_SetString(PyExc_ValueError, "file URL cannot contain userinfo");
            goto done;
        }
        if (str_equals(netloc, "localhost")) {
            Py_SETREF(netloc, PyUnicode_FromString(""));
            if (netloc == NULL) { /* GCOVR_EXCL_BR_LINE: an empty Unicode string only fails on allocation */
                goto done;        /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
        path = normalize_file_path(parts.part[TH_URL_PATH]);
        if (path == NULL) { /* GCOVR_EXCL_BR_LINE: file path normalization only fails on allocation */
            goto done;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        Py_SETREF(path, th_url_remove_file_dot_segments(path));
    } else if (has_netloc && parts.special && PyUnicode_GET_LENGTH(parts.part[TH_URL_PATH]) == 0) {
        path = PyUnicode_FromString("/");
    } else {
        path = Py_NewRef(parts.part[TH_URL_PATH]);
    }
    if (path == NULL) { /* GCOVR_EXCL_BR_LINE: path creation only fails on allocation */
        goto done;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (normalize_dot) {
        Py_SETREF(path, th_url_remove_dot_segments(path));
        if (path == NULL) { /* GCOVR_EXCL_BR_LINE: dot segment removal only fails on allocation */
            goto done;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    Py_ssize_t length = PyUnicode_GET_LENGTH(url);
    Py_ssize_t hash = PyUnicode_FindChar(url, '#', 0, length, 1);
    Py_ssize_t query = PyUnicode_FindChar(url, '?', 0, hash < 0 ? length : hash, 1);
    const char *marker = parts.has_authority ? "//" : "";
    result =
        th_str_format("%U%s%s%U%U%s%U%s%U", scheme, PyUnicode_GET_LENGTH(scheme) > 0 ? ":" : "", marker, netloc, path,
                      query < 0 ? "" : "?", parts.part[TH_URL_QUERY], hash < 0 ? "" : "#", parts.part[TH_URL_FRAGMENT]);
done:
    Py_XDECREF(netloc);
    Py_XDECREF(path);
    th_url_parts_clear(&parts);
    return result;
}

static int opaque_path_needs_encoding(PyObject *path) {
    int kind = PyUnicode_KIND(path);
    const void *data = PyUnicode_DATA(path);
    for (Py_ssize_t index = 0; index < PyUnicode_GET_LENGTH(path); index++) {
        Py_UCS4 ch = PyUnicode_READ(kind, data, index);
        if (ch < 0x20 || ch > 0x7E || ch == '%') {
            return 1;
        }
    }
    return 0;
}

/* An opaque path with its trailing space as %20, which the next parse would otherwise strip. Steals path. */
static PyObject *escape_trailing_space(PyObject *path) {
    Py_ssize_t length = PyUnicode_GET_LENGTH(path);
    if (length == 0 || PyUnicode_READ_CHAR(path, length - 1) != ' ') {
        return path;
    }
    PyObject *prefix = PyUnicode_Substring(path, 0, length - 1);
    Py_DECREF(path);
    if (prefix == NULL) { /* GCOVR_EXCL_BR_LINE: substring of an existing string only fails on allocation */
        return NULL;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *escaped = th_str_format("%U%%20", prefix);
    Py_DECREF(prefix);
    return escaped;
}

/* The path percent-encoded for the URL's shape: a file path after its drive-letter and backslash fixes, an opaque path
   only when it holds something to escape, a special or other hierarchical path with its own set. Returns NULL with a
   ValueError for a lone surrogate. */
static PyObject *encode_path(const th_url_parts *parts, int is_file, int has_netloc) {
    PyObject *raw = parts->part[TH_URL_PATH];
    if (is_file) {
        /* A literal backslash can become an authority delimiter on the next parse. */
        PyObject *file_path = parts->has_authority ? normalize_file_path(raw) : normalize_hostless_file_path(raw);
        if (file_path == NULL) { /* GCOVR_EXCL_BR_LINE: file-path rewriting only fails on allocation failure */
            return NULL;         /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyObject *path = th_url_encode_component(file_path, TH_URL_SET_PATH);
        Py_DECREF(file_path);
        return path;
    }
    int opaque = !has_netloc && PyUnicode_GET_LENGTH(parts->part[TH_URL_SCHEME]) > 0 && !str_has_prefix(raw, "/") &&
                 !parts->special;
    if (!opaque) {
        return parts->special ? th_url_encode_special_path(raw) : th_url_encode_component(raw, TH_URL_SET_PATH);
    }
    PyObject *path =
        opaque_path_needs_encoding(raw) ? th_url_encode_component(raw, TH_URL_SET_OPAQUE_PATH) : Py_NewRef(raw);
    if (path == NULL) {
        return NULL;
    }
    return escape_trailing_space(path);
}

/* The schemes whose URL with a host never serializes an empty path. */
static int has_root_path(PyObject *scheme) {
    static const char *const ROOTED[] = {"http", "https", "ftp", "ws", "wss"};
    for (size_t index = 0; index < sizeof(ROOTED) / sizeof(ROOTED[0]); index++) {
        if (str_equals(scheme, ROOTED[index])) {
            return 1;
        }
    }
    return 0;
}

/* The query's encode set: a non-special scheme keeps its own set unless the query holds an apostrophe. */
static int query_encode_set(PyObject *scheme, PyObject *raw_query) {
    if (PyUnicode_GET_LENGTH(raw_query) > 0 && !scheme_is_special(scheme) && str_holds(raw_query, '\'')) {
        return TH_URL_SET_QUERY_NON_SPECIAL;
    }
    return TH_URL_SET_QUERY;
}

/* The path without the dangling "/&" suffix the scrub can leave once query and fragment cleanup empties both. Steals
   path. */
static PyObject *drop_dangling_ampersand(PyObject *path) {
    Py_ssize_t length = PyUnicode_GET_LENGTH(path);
    if (length < 2 || PyUnicode_READ_CHAR(path, length - 1) != '&' || PyUnicode_READ_CHAR(path, length - 2) != '/') {
        return path;
    }
    Py_SETREF(path, PyUnicode_Substring(path, 0, length - 1));
    return path;
}

/* Rebuild the URL from spec-normalized components plus the beyond-spec query/fragment canonicalization. Returns NULL
   with a ValueError when a component cannot be percent-encoded (a lone surrogate). */
static PyObject *normalize_parts(const th_url_parts *parts, const clean_options *options, int web_only,
                                 PyObject *canonical) {
    PyObject *scheme = parts->part[TH_URL_SCHEME];
    int is_file =
        PyUnicode_GET_LENGTH(scheme) == 4 && PyUnicode_READ_CHAR(scheme, 0) == 'f' && str_equals(scheme, "file");
    if (is_file && parts->has_port) {
        PyErr_SetString(PyExc_ValueError, "file URL cannot have a port");
        return NULL;
    }
    if (parts->has_port && PyUnicode_GET_LENGTH(parts->part[TH_URL_HOST]) == 0) {
        PyErr_SetString(PyExc_ValueError, "URL port requires a host");
        return NULL;
    }
    int has_netloc = PyUnicode_GET_LENGTH(parts->part[TH_URL_NETLOC]) > 0;
    PyObject *owned = NULL;
    if (has_netloc && canonical == NULL) {
        owned = canonical_host(parts, web_only);
        if (owned == NULL) {
            return NULL;
        }
        canonical = owned;
    }
    PyObject *netloc = has_netloc ? netloc_from_host(parts, canonical, web_only) : PyUnicode_FromString("");
    Py_XDECREF(owned);
    PyObject *path = NULL;
    PyObject *query = NULL;
    PyObject *fragment = NULL;
    PyObject *result = NULL;
    if (netloc == NULL) {
        goto done;
    }
    if (netloc == Py_None) {
        return netloc;
    }
    if (is_file) {
        if (str_holds(parts->part[TH_URL_NETLOC], '@')) {
            PyErr_SetString(PyExc_ValueError, "file URL cannot contain userinfo");
            goto done;
        }
        if (PyUnicode_GET_LENGTH(netloc) == 9 && str_equals(netloc, "localhost")) {
            Py_SETREF(netloc, PyUnicode_FromString(""));
            if (netloc == NULL) { /* GCOVR_EXCL_BR_LINE: the empty host only fails on allocation failure */
                goto done;        /* GCOVR_EXCL_LINE: allocation-failure path */
            }
        }
    }
    path = encode_path(parts, is_file, has_netloc);
    if (path == NULL) {
        goto done;
    }
    if (has_netloc || (PyUnicode_GET_LENGTH(scheme) > 0 && str_has_prefix(path, "/"))) {
        Py_SETREF(path,
                  is_file ? th_url_remove_file_dot_segments(path) : turbohtml_url_remove_dot_segments(NULL, path));
        if (path == NULL) { /* GCOVR_EXCL_BR_LINE: dot-segment removal only fails on allocation failure */
            goto done;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    query = normalize_query(parts->part[TH_URL_QUERY], options, query_encode_set(scheme, parts->part[TH_URL_QUERY]));
    if (query == NULL) {
        goto done;
    }
    if (has_netloc && PyUnicode_GET_LENGTH(path) == 0 && has_root_path(scheme)) {
        Py_SETREF(path, PyUnicode_FromString("/"));
    }
    if (!options->trailing_slash && PyUnicode_GET_LENGTH(query) == 0 && PyUnicode_GET_LENGTH(path) > 1 &&
        PyUnicode_READ_CHAR(path, PyUnicode_GET_LENGTH(path) - 1) == '/') {
        Py_SETREF(path, trim_trailing_slash(path));
    }
    if (path == NULL) { /* GCOVR_EXCL_BR_LINE: the path rewrites only fail on allocation failure */
        goto done;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    fragment = options->strict || options->strip_fragment ? PyUnicode_FromString("")
                                                          : normalize_fragment(parts->part[TH_URL_FRAGMENT], options);
    if (fragment == NULL) {
        goto done;
    }
    if (web_only && PyUnicode_GET_LENGTH(query) == 0 && PyUnicode_GET_LENGTH(fragment) == 0) {
        path = drop_dangling_ampersand(path);
        if (path == NULL) { /* GCOVR_EXCL_BR_LINE: substring only fails on allocation failure */
            goto done;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    int keep_empty_query = !web_only && parts->has_query && PyUnicode_GET_LENGTH(parts->part[TH_URL_QUERY]) == 0;
    int keep_empty_fragment = !web_only && !options->strict && !options->strip_fragment && parts->has_fragment &&
                              PyUnicode_GET_LENGTH(parts->part[TH_URL_FRAGMENT]) == 0;
    result = unsplit(scheme, netloc, path, query, fragment, has_netloc || parts->has_authority,
                     PyUnicode_GET_LENGTH(query) > 0 || keep_empty_query,
                     PyUnicode_GET_LENGTH(fragment) > 0 || keep_empty_fragment);
done:
    Py_XDECREF(netloc);
    Py_XDECREF(path);
    Py_XDECREF(query);
    Py_XDECREF(fragment);
    return result;
}

/* Reject anything but a str with the message the shim raised. */
static int require_str(PyObject *url) {
    if (PyUnicode_Check(url)) {
        return 0;
    }
    PyErr_Format(PyExc_TypeError, "url must be a str, got %s", Py_TYPE(url)->tp_name);
    return -1;
}

/* _url_normalize(url, strict, trailing_slash, strip_fragment, allow, deny, content, language_params) -> str: the
   canonical form of a URL, so that two spellings of the same resource compare equal. Raises TypeError for a non-str
   and ValueError when the URL cannot be split or a component cannot be percent-encoded. */
PyObject *turbohtml_url_normalize(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *url, *allow, *deny;
    clean_options options = {0};
    if (!PyArg_ParseTuple(args, "OpppOOOO:_url_normalize", &url, &options.strict, &options.trailing_slash,
                          &options.strip_fragment, &allow, &deny, &options.content, &options.language_params)) {
        return NULL;
    }
    th_url_parts parts;
    if (require_str(url) < 0 || th_url_split(url, &parts, 1) < 0) {
        return NULL;
    }
    PyObject *result = NULL;
    if (clean_options_take(&options, allow, deny) == 0) {
        result = normalize_parts(&parts, &options, 0, NULL);
    }
    clean_options_clear(&options);
    th_url_parts_clear(&parts);
    return result;
}

/* Whether the scrubbed, split URL can be a fetchable web address: an http/https scheme and a non-empty host. The
   dotted-or-ported rule waits for normalize_netloc, because the spelled host can gain its dots only once canonical. */
static int is_web_url(const th_url_parts *parts) {
    PyObject *scheme = parts->part[TH_URL_SCHEME];
    if (!str_equals(scheme, "http") && !str_equals(scheme, "https")) {
        return 0;
    }
    return PyUnicode_GET_LENGTH(parts->part[TH_URL_HOST]) > 0;
}

/* clean_url's pipeline over one str: scrub, split, the web gate, the language gate, then normalization. Returns the
   cleaned URL, None for anything that is not a fetchable web URL, or NULL on an error that is not a rejection. */
static PyObject *clean(PyObject *url, const clean_options *options) {
    PyObject *scrubbed = turbohtml_url_scrub(NULL, url);
    if (scrubbed == NULL) { /* GCOVR_EXCL_BR_LINE: the scrub of a str only fails on allocation failure */
        return NULL;        /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    th_url_parts parts;
    int split = th_url_split(scrubbed, &parts, 1);
    Py_DECREF(scrubbed);
    if (split < 0) {
        if (!PyErr_ExceptionMatches(PyExc_ValueError)) { /* GCOVR_EXCL_BR_LINE: the split raises nothing else */
            return NULL;                                 /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyErr_Clear();
        Py_RETURN_NONE;
    }
    PyObject *result = NULL;
    PyObject *host = NULL;
    if (!is_web_url(&parts)) {
        result = Py_NewRef(Py_None);
        goto done;
    }
    host = canonical_host(&parts, 1);
    if (host == NULL) {
        if (!PyErr_ExceptionMatches(PyExc_ValueError)) { /* GCOVR_EXCL_BR_LINE: the checked host raises nothing else */
            goto done;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        PyErr_Clear();
        result = Py_NewRef(Py_None);
        goto done;
    }
    if (host == Py_None) {
        result = Py_NewRef(Py_None);
        goto done;
    }
    if (options->language != Py_None) {
        int matches =
            th_url_language_matches(parts.part[TH_URL_QUERY], parts.part[TH_URL_PATH], host, options->language,
                                    options->strict, options->language_params, options->iso_639_1);
        if (matches < 0) { /* GCOVR_EXCL_BR_LINE: the language filter only fails on allocation failure */
            goto done;     /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        if (!matches) {
            result = Py_NewRef(Py_None);
            goto done;
        }
    }
    result = normalize_parts(&parts, options, 1, host);
    if (result == NULL) {
        if (!PyErr_ExceptionMatches(PyExc_ValueError)) { /* GCOVR_EXCL_BR_LINE: normalization raises nothing else */
            goto done;                                   /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        /* Invalid ports and unencodable components are not fetchable URLs. */
        PyErr_Clear();
        result = Py_NewRef(Py_None);
    }
done:
    Py_XDECREF(host);
    th_url_parts_clear(&parts);
    return result;
}

/* _url_clean(url, strict, trailing_slash, strip_fragment, allow, deny, content, language_params, language, iso_639_1)
   -> str | None: scrub a URL scraped from markup and normalize it, or None when nothing usable remains. */
PyObject *turbohtml_url_clean(PyObject *Py_UNUSED(module), PyObject *args) {
    PyObject *url, *allow, *deny;
    clean_options options = {0};
    if (!PyArg_ParseTuple(args, "OpppOOOOOO:_url_clean", &url, &options.strict, &options.trailing_slash,
                          &options.strip_fragment, &allow, &deny, &options.content, &options.language_params,
                          &options.language, &options.iso_639_1)) {
        return NULL;
    }
    if (require_str(url) < 0 || clean_options_check_language(&options) < 0) {
        return NULL;
    }
    PyObject *result = NULL;
    if (clean_options_take(&options, allow, deny) == 0) {
        result = clean(url, &options);
    }
    clean_options_clear(&options);
    return result;
}

/* The registrable domain (eTLD+1) that defines a URL's external_only site, or "" for no host. The host is canonicalized
   first so a Unicode base compares against the ASCII hosts clean emits. Raises ValueError when the URL cannot be
   split. */
static PyObject *site_of(PyObject *url) {
    th_url_parts parts;
    if (th_url_split(url, &parts, 0) < 0) {
        return NULL;
    }
    PyObject *host = th_url_host_canonical(parts.part[TH_URL_HOST], parts.kind);
    th_url_parts_clear(&parts);
    if (host == NULL) {
        return NULL;
    }
    PyObject *site = turbohtml_registrable_domain(NULL, host);
    Py_DECREF(host);
    return site;
}

/* The whitespace str.split() splits on: Unicode White_Space, not only the ASCII set. Kept out of line so the
   macro's ASCII fast path is one branch site rather than one per scanning loop. */
static int rel_space(Py_UCS4 ch) {
    return Py_UNICODE_ISSPACE(ch) != 0;
}

/* Whether a rel attribute carries the nofollow token: the value split on whitespace the way str.split() does, each
   token compared to "nofollow" without regard to ASCII case. */
static int rel_has_nofollow(const Py_UCS4 *value, Py_ssize_t len) {
    Py_ssize_t pos = 0;
    while (pos < len) {
        while (pos < len && rel_space(value[pos])) {
            pos++;
        }
        Py_ssize_t start = pos;
        while (pos < len && !rel_space(value[pos])) {
            pos++;
        }
        if (pos - start != 8) {
            continue;
        }
        int matched = 1;
        for (Py_ssize_t offset = 0; offset < 8; offset++) {
            if (lower_ascii(value[start + offset]) != (Py_UCS4)(unsigned char)"nofollow"[offset]) {
                matched = 0;
            }
        }
        if (matched) {
            return 1;
        }
    }
    return 0;
}

/* Whether an anchor's hreflang names the target language: a missing or empty value always does, so does x-default,
   otherwise the primary subtag (before the first '-') must equal the code. Returns -1 on allocation failure. */
static int hreflang_matches(const Py_UCS4 *value, Py_ssize_t len, PyObject *language) {
    if (value == NULL) {
        return 1; /* absent, or empty: the parser stores an empty value as no value */
    }
    PyObject *raw = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, value, len);
    if (raw == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *code = PyObject_CallMethod(raw, "lower", NULL);
    Py_DECREF(raw);
    if (code == NULL) { /* GCOVR_EXCL_BR_LINE: str.lower only fails on allocation failure */
        return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int matches = str_equals(code, "x-default");
    if (!matches) {
        Py_ssize_t dash = PyUnicode_FindChar(code, '-', 0, PyUnicode_GET_LENGTH(code), 1);
        Py_ssize_t primary_len = dash < 0 ? PyUnicode_GET_LENGTH(code) : dash;
        matches = primary_len == PyUnicode_GET_LENGTH(language) &&
                  PyUnicode_Tailmatch(code, language, 0, primary_len, -1) == 1;
    }
    Py_DECREF(code);
    return matches;
}

/* The value of a by-name attribute, or NULL when the element has none (or it is valueless). */
static const Py_UCS4 *anchor_attr(th_tree *tree, th_node *node, const char *name, Py_ssize_t *out_len) {
    Py_ssize_t index = th_node_attr_find(tree, node, name, (Py_ssize_t)strlen(name));
    if (index < 0 || node->attrs[index].value == NULL) {
        *out_len = 0;
        return NULL;
    }
    *out_len = node->attrs[index].value_len;
    return node->attrs[index].value;
}

/* Collect the href of every <a>/<area> that is neither rel=nofollow nor, under a language filter, hreflang'd to
   another language, in document order, trimmed the way Node.links() reports a URL attribute. Pure tree reads plus
   str allocation, so it runs under the document's critical section. The tree builder reopens an unclosed <a> in every
   block that follows it, and each of those clones borrows the one href buffer of the start tag: an anchor that holds
   the buffer just collected adds nothing to a result that is a set, and a str per clone would cost href length x
   clones. Returns -1 on allocation failure. */
static int collect_hrefs(th_tree *tree, th_node *root, PyObject *language, PyObject *hrefs) {
    const Py_UCS4 *collected = NULL;
    for (th_node *node = root->first_child; node != NULL; node = preorder_next(node, root)) {
        if (node->type != TH_NODE_ELEMENT || (node->atom != TH_TAG_A && node->atom != TH_TAG_AREA)) {
            continue;
        }
        Py_ssize_t len = 0;
        const Py_UCS4 *href = anchor_attr(tree, node, "href", &len);
        Py_ssize_t start = 0;
        Py_ssize_t end = len;
        while (start < end && is_space(href[start])) {
            start++;
        }
        while (end > start && is_space(href[end - 1])) {
            end--;
        }
        if (end == start) {
            continue;
        }
        Py_ssize_t rel_len = 0;
        const Py_UCS4 *rel = anchor_attr(tree, node, "rel", &rel_len);
        if (rel != NULL && rel_has_nofollow(rel, rel_len)) {
            continue;
        }
        if (language != Py_None) {
            Py_ssize_t hreflang_len = 0;
            const Py_UCS4 *hreflang = anchor_attr(tree, node, "hreflang", &hreflang_len);
            int matches = hreflang_matches(hreflang, hreflang_len, language);
            if (matches < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
                return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
            }
            if (!matches) {
                continue;
            }
        }
        if (href == collected) {
            continue;
        }
        collected = href;
        PyObject *url = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, href + start, end - start);
        if (url == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
            return -1;     /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        int appended = PyList_Append(hrefs, url);
        Py_DECREF(url);
        if (appended < 0) { /* GCOVR_EXCL_BR_LINE: a list append only fails on allocation failure */
            return -1;      /* GCOVR_EXCL_LINE: allocation-failure path */
        }
    }
    return 0;
}

/* The cleaned form of one href, resolved against `base` when it is relative, memoized in `cleaned_of` because pages
   repeat hrefs (navigation, pagination). A borrowed reference into the memo, or NULL on error. */
static PyObject *cleaned_href(PyObject *href, PyObject *base, const clean_options *options, PyObject *cleaned_of) {
    PyObject *cached = PyDict_GetItemWithError(cleaned_of, href);
    if (cached != NULL || PyErr_Occurred()) { /* GCOVR_EXCL_BR_LINE: a str key lookup cannot raise */
        return cached;
    }
    PyObject *candidate;
    if (base == Py_None || th_url_web_authority(href) != TH_URL_WEB_AUTHORITY_NONE) {
        candidate = Py_NewRef(href);
    } else {
        int kind = PyUnicode_KIND(href);
        const void *data = PyUnicode_DATA(href);
        Py_UCS4 first = PyUnicode_READ(kind, data, 0);
        int special_slashes =
            first == '\\' || (first == '/' && PyUnicode_GET_LENGTH(href) > 2 &&
                              (PyUnicode_READ(kind, data, 1) == '/' || PyUnicode_READ(kind, data, 1) == '\\') &&
                              (PyUnicode_READ(kind, data, 2) == '/' || PyUnicode_READ(kind, data, 2) == '\\'));
        candidate = special_slashes ? th_url_resolve(base, href) : th_url_join_link(base, href);
        if (candidate == NULL) {
            return NULL; /* the document base cannot be split (an unbalanced IPv6 bracket) */
        }
    }
    PyObject *cleaned = clean(candidate, options);
    Py_DECREF(candidate);
    if (cleaned == NULL) { /* GCOVR_EXCL_BR_LINE: cleaning a joined URL only fails on allocation failure */
        return NULL;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    int stored = PyDict_SetItem(cleaned_of, href, cleaned);
    Py_DECREF(cleaned);
    return stored < 0 ? NULL : cleaned; /* GCOVR_EXCL_BR_LINE: a dict insert only fails on allocation failure */
}

/* Document._extract_links(base_url, external_only, strict, trailing_slash, strip_fragment, allow, deny, content,
   language_params, language, iso_639_1) -> set[str]: the cleaned page links, the courlan.extract_links counterpart.
   Each anchor href resolves against the document base (a <base href> wins over base_url, HTML spec 4.2.3), is cleaned,
   and is deduplicated across the http/https and trailing-slash twins, the first in document order winning. With
   external_only only links leaving base_url's registrable domain survive. */
TH_NODE_API(, PyObject *, turbohtml_document_extract_links, (PyObject * self, PyObject *args), (self, args),
            (PyObject * self, PyObject *args), (NodeObject *)self,
            args != NULL && is_node(args, state_of(self)) ? (NodeObject *)args : NULL) {
    PyObject *base_url, *allow, *deny;
    int external_only;
    clean_options options = {0};
    if (!PyArg_ParseTuple(args, "OppppOOOOOO:_extract_links", &base_url, &external_only, &options.strict,
                          &options.trailing_slash, &options.strip_fragment, &allow, &deny, &options.content,
                          &options.language_params, &options.language, &options.iso_639_1)) {
        return NULL;
    }
    if (base_url != Py_None && !PyUnicode_Check(base_url)) {
        PyErr_Format(PyExc_TypeError, "base_url must be a str or None, not %.100s", Py_TYPE(base_url)->tp_name);
        return NULL;
    }
    if (clean_options_check_language(&options) < 0) {
        return NULL;
    }
    if (external_only && base_url == Py_None) {
        PyErr_SetString(PyExc_ValueError, "external_only requires a base_url to compare hosts against");
        return NULL;
    }
    PyObject *site = base_url == Py_None || !external_only ? PyUnicode_FromString("") : site_of(base_url);
    if (site == NULL) {
        return NULL;
    }
    PyObject *fallback = base_url == Py_None ? PyUnicode_FromString("") : Py_NewRef(base_url);
    PyObject *base = th_document_base_url(self, fallback);
    Py_DECREF(fallback);
    PyObject *hrefs = NULL;
    PyObject *found = NULL;
    PyObject *seen = NULL;
    PyObject *cleaned_of = NULL;
    if (base == NULL) { /* GCOVR_EXCL_BR_LINE: invalid hrefs use the fallback; only allocation can fail */
        goto done;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    PyObject *normalized = th_url_normalize_base(base);
    Py_DECREF(base);
    base = normalized;
    if (base == NULL) { /* GCOVR_EXCL_BR_LINE: only allocation can fail here */
        goto done;      /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    hrefs = PyList_New(0);
    if (hrefs == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        goto done;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (PyUnicode_GET_LENGTH(base) == 0) {
        Py_SETREF(base, Py_NewRef(Py_None)); /* no fetch URL and no <base href>: relative links cannot resolve */
    }
    int collected;
    Py_BEGIN_CRITICAL_SECTION(((NodeObject *)self)->handle);
    collected = collect_hrefs(tree_of(self), ((NodeObject *)self)->node, options.language, hrefs);
    Py_END_CRITICAL_SECTION();
    if (collected < 0) { /* GCOVR_EXCL_BR_LINE: the walk only fails on allocation failure */
        goto done;       /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (clean_options_take(&options, allow, deny) < 0) {
        goto done;
    }
    PyObject *links = PySet_New(NULL);
    seen = PySet_New(NULL);
    cleaned_of = PyDict_New();
    if (links == NULL || seen == NULL || cleaned_of == NULL) { /* GCOVR_EXCL_BR_LINE: allocation cannot be forced */
        Py_XDECREF(links);                                     /* GCOVR_EXCL_LINE: allocation-failure path */
        goto done;                                             /* GCOVR_EXCL_LINE */
    }
    for (Py_ssize_t index = 0; index < PyList_GET_SIZE(hrefs); index++) {
        PyObject *cleaned = cleaned_href(PyList_GET_ITEM(hrefs, index), base, &options, cleaned_of);
        if (cleaned == NULL) { /* the base cannot be split, or a parameter name is not a str */
            Py_DECREF(links);
            goto done;
        }
        if (cleaned == Py_None) {
            continue;
        }
        if (external_only) {
            PyObject *link_site = site_of(cleaned);
            if (link_site == NULL) { /* GCOVR_EXCL_BR_LINE: a cleaned URL always splits */
                Py_DECREF(links);    /* GCOVR_EXCL_LINE: allocation-failure path */
                goto done;           /* GCOVR_EXCL_LINE */
            }
            int internal = PyUnicode_Compare(link_site, site) == 0;
            Py_DECREF(link_site);
            if (internal) {
                continue;
            }
        }
        PyObject *key = turbohtml_url_variant_key(NULL, cleaned);
        if (key == NULL) {    /* GCOVR_EXCL_BR_LINE: the key of a str only fails on allocation failure */
            Py_DECREF(links); /* GCOVR_EXCL_LINE: allocation-failure path */
            goto done;        /* GCOVR_EXCL_LINE */
        }
        Py_ssize_t before = PySet_GET_SIZE(seen);
        int added = PySet_Add(seen, key);
        Py_DECREF(key);
        if (added < 0) {      /* GCOVR_EXCL_BR_LINE: a str insert only fails on allocation failure */
            Py_DECREF(links); /* GCOVR_EXCL_LINE: allocation-failure path */
            goto done;        /* GCOVR_EXCL_LINE */
        }
        if (PySet_GET_SIZE(seen) == before) {
            continue; /* a scheme or trailing-slash twin of a link already kept */
        }
        if (PySet_Add(links, cleaned) < 0) { /* GCOVR_EXCL_BR_LINE: a str insert only fails on allocation failure */
            Py_DECREF(links);                /* GCOVR_EXCL_LINE: allocation-failure path */
            goto done;                       /* GCOVR_EXCL_LINE */
        }
    }
    found = links;
done:
    clean_options_clear(&options);
    Py_XDECREF(cleaned_of);
    Py_XDECREF(seen);
    Py_XDECREF(hrefs);
    Py_XDECREF(base);
    Py_DECREF(site);
    return found;
}
