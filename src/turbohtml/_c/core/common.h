/* Internal header shared by the turbohtml._html translation units.

   The module is split per feature for readability (escape.c, unescape.c) but
   compiled into a single _html extension. Each feature file implements one
   public entry point declared here; core/module.c wires them into the module. */

#ifndef TURBOHTML_H
#define TURBOHTML_H

#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include "core/pycompat.h"

#include <stdint.h>

/* Mark an intentional switch fall-through. gcc turns on -Wimplicit-fallthrough with
   -Wextra and only honors the fallthrough attribute across versions; the C23
   [[fallthrough]] spelling is unavailable under c_std=c11, and MSVC has no C
   equivalent and does not raise the warning. */
#if defined(__GNUC__) || defined(__clang__)
#define TH_FALLTHROUGH __attribute__((fallthrough))
#else
#define TH_FALLTHROUGH ((void)0)
#endif

/* Implemented in core/module.c. A caller's iterable read item by item into a new list, a tuple, or (for the
   PySequence_Fast_GET_* macros) itself when it is an exact list or tuple. CPython's list(), tuple() and
   PySequence_Fast allocate up front for the length __len__ or __length_hint__ reports, so an object reporting
   sys.maxsize raised MemoryError before its first item was read. th_fast_of raises TypeError with message when the
   object is not iterable, as PySequence_Fast does. */
PyObject *th_list_of(PyObject *iterable);
PyObject *th_tuple_of(PyObject *iterable);
PyObject *th_fast_of(PyObject *iterable, const char *message);

/* Implemented in escape.c. Signature matches METH_VARARGS | METH_KEYWORDS. */
PyObject *turbohtml_escape(PyObject *module, PyObject *args, PyObject *kwds);

/* Implemented in unescape.c. Signature matches METH_O. */
PyObject *turbohtml_unescape(PyObject *module, PyObject *arg);

/* Implemented in css.c, the value-safe CSS minifier. Both match METH_VARARGS: (source, baseline). */
PyObject *turbohtml_minify_css(PyObject *module, PyObject *args);
PyObject *turbohtml_minify_css_inline(PyObject *module, PyObject *args);

/* Implemented in markup.c, the markupsafe-compatible escape surface. escape,
   escape_silent, soft_str, and _register_markup all match METH_O. */
PyObject *turbohtml_markup_escape(PyObject *module, PyObject *s);
PyObject *turbohtml_markup_escape_silent(PyObject *module, PyObject *s);
PyObject *turbohtml_markup_soft_str(PyObject *module, PyObject *s);
PyObject *turbohtml_register_markup(PyObject *module, PyObject *type);

/* Implemented in dom/node.c. _register_xpath_string stores the str subclass that
   smart_strings xpath() results carry; signature matches METH_O. */
PyObject *turbohtml_register_xpath_string(PyObject *module, PyObject *type);

/* Implemented in dom/document.c, next to the parse_bytes sniffing pipeline it
   reuses. _detect runs the encoding sniff (BOM, <meta> prescan, content detection)
   over a byte buffer without parsing, narrowed by the host's rightmost DNS label when one
   is given; the turbohtml.detect facade shapes its (winner, certain, ranked scores, bom)
   tuple into EncodingMatch results, or, given a cache dict and a settle callable, takes a
   settled answer from the cache. METH_FASTCALL. */
PyObject *turbohtml_extract_boilerplate(PyObject *module, PyObject *args);
PyObject *turbohtml_detect_encoding(PyObject *module, PyObject *const *args, Py_ssize_t nargs);
PyObject *turbohtml_detect_rank(PyObject *module, PyObject *args);

/* The streaming encoding detector type, registered on the module as _DetectStream. */
extern PyType_Spec detect_stream_spec;
/* The single-byte detector's derived tables: th_detect_tables_build (dom/document.c) fills them, and
   th_detect_tables_ensure (core/module.c) runs it once across every interpreter and thread before the first
   scored detection. */
void th_detect_tables_build(void);
void th_detect_tables_ensure(void);
PyObject *turbohtml_decode(PyObject *module, PyObject *args);
PyObject *turbohtml_detect_language(PyObject *module, PyObject *args);
/* _codec_label(name) resolves a whatwg-* codec name to (delegate, label) for the codecs registry, or None when
   the name is not one of ours; the label choice the registry search function used to make. METH_O. */
PyObject *turbohtml_codec_label(PyObject *module, PyObject *name);

/* Implemented in unicode/normalize.c. normalize(form, text) applies one of the
   four Unicode normalization forms, named "NFC", "NFD", "NFKC" or "NFKD", to text;
   is_normalized(form, text) tests membership. Both are METH_FASTCALL | METH_KEYWORDS. */
PyObject *turbohtml_normalize(PyObject *module, PyObject *const *args, Py_ssize_t count, PyObject *kwnames);
PyObject *turbohtml_is_normalized(PyObject *module, PyObject *const *args, Py_ssize_t count, PyObject *kwnames);
/* _collapse_whitespace(text) joins the text's words with single spaces, the str.split() fold (METH_O). */
PyObject *turbohtml_collapse_whitespace(PyObject *module, PyObject *text);

/* Implemented in css/select/to_xpath.c, which reuses the selector parser.
   _css_to_xpath(selector, prefix) translates a CSS selector list to an
   equivalent XPath 1.0 expression; matches METH_VARARGS. */
PyObject *turbohtml_css_to_xpath(PyObject *module, PyObject *args);
PyObject *turbohtml_xpath_literal(PyObject *module, PyObject *value);
PyObject *turbohtml_css_specificity(PyObject *module, PyObject *args);
PyObject *turbohtml_matches_many(PyObject *module, PyObject *args);
PyObject *turbohtml_select_many(PyObject *module, PyObject *args);
/* _select_limited(node, selector, limit) returns the first `limit` matching descendants of a node (all for
   0), the Matcher.select limit applied inside the walk. METH_VARARGS. */
PyObject *turbohtml_select_limited(PyObject *module, PyObject *args);
PyObject *turbohtml_xslt_resolve_imports(PyObject *module, PyObject *args);

/* Implemented in css/cssom/cssom.c: the CSS Object Model cascade (issue #546).
   _css_parse_declarations(text) and _css_parse_rules(text) parse a declaration block
   and a whole stylesheet (both METH_O); _css_computed_style(element) resolves the
   cascade for one element and returns its computed longhands (METH_O). */
PyObject *turbohtml_css_parse_declarations(PyObject *module, PyObject *text);
PyObject *turbohtml_css_parse_rules(PyObject *module, PyObject *text);
/* _css_declaration_index(items) maps each property to its winning (last) declaration in first-seen order and
   _css_declaration_text(items) serializes the declarations, the two StyleDeclaration accessors (both METH_O). */
PyObject *turbohtml_css_declaration_index(PyObject *module, PyObject *items);
PyObject *turbohtml_css_declaration_text(PyObject *module, PyObject *items);
PyObject *turbohtml_css_computed_style(PyObject *module, PyObject *arg);

/* CSS.escape per the CSSOM serialize-an-identifier rules, behind turbohtml.query.escape_identifier.
   Matches METH_O. */
PyObject *turbohtml_css_escape_identifier(PyObject *module, PyObject *arg);

/* Implemented in dom/element.c: stores the SelectorSyntaxError type the selector
   and XPath parsers raise on a malformed expression (METH_O); turbohtml._selectors
   registers it on import. */
PyObject *turbohtml_register_selector_error(PyObject *module, PyObject *type);
PyObject *turbohtml_register_xpath_depth_error(PyObject *module, PyObject *type);

/* Implemented in linkify.c. The scan methods find URL/email spans in text runs;
   _linkify_apply snapshots targets and rewrites them around callback invocations. */
PyObject *turbohtml_query_unique(PyObject *module, PyObject *elements);
PyObject *turbohtml_query_siblings(PyObject *module, PyObject *args);
PyObject *turbohtml_query_parents(PyObject *module, PyObject *args);
PyObject *turbohtml_query_children(PyObject *module, PyObject *args);
PyObject *turbohtml_query_closest(PyObject *module, PyObject *args);
PyObject *turbohtml_query_text(PyObject *module, PyObject *args);
PyObject *turbohtml_query_attr(PyObject *module, PyObject *args);
PyObject *turbohtml_query_has_class(PyObject *module, PyObject *args);
PyObject *turbohtml_query_add_class(PyObject *module, PyObject *args);
PyObject *turbohtml_query_remove_class(PyObject *module, PyObject *args);
PyObject *turbohtml_query_toggle_class(PyObject *module, PyObject *args);
PyObject *turbohtml_linkify_scan(PyObject *module, PyObject *args);
PyObject *turbohtml_linkify_find(PyObject *module, PyObject *args);
PyObject *turbohtml_linkify_has(PyObject *module, PyObject *args);
PyObject *turbohtml_linkify_nofollow(PyObject *module, PyObject *link);
PyObject *turbohtml_linkify_target_blank(PyObject *module, PyObject *link);
PyObject *turbohtml_phone_config_compile(PyObject *module, PyObject *spec);
PyObject *turbohtml_phone_number_check(PyObject *module, PyObject *args);
PyObject *turbohtml_phone_number_format(PyObject *module, PyObject *args);
/* _phone_e164(country_code, national_number) answers the E.164 form or None past fifteen digits; _phone_regions(codes)
   strips, upper-cases (ASCII only) and deduplicates region codes in order; _linkify_fold(values, name, kind)
   lowercases, deduplicates and sorts a configuration name list (kind 1 strips a leading ".", 2 a trailing ":", 3
   surrounding whitespace). */
PyObject *turbohtml_phone_e164(PyObject *module, PyObject *args);
PyObject *turbohtml_phone_regions(PyObject *module, PyObject *codes);
PyObject *turbohtml_linkify_fold(PyObject *module, PyObject *args);
PyObject *turbohtml_phone_parse(PyObject *module, PyObject *args);
PyObject *turbohtml_transform_node(PyObject *module, PyObject *const *args, Py_ssize_t count);
PyObject *turbohtml_collapse_whitespace_node(PyObject *module, PyObject *owner);
PyObject *turbohtml_strip_comments_node(PyObject *module, PyObject *owner);
/* Implemented in dom/verify.c. _tree_verify(node) counts the broken tree invariants around node. METH_O. */
PyObject *turbohtml_tree_verify(PyObject *module, PyObject *owner);
PyObject *turbohtml_linkify_apply(PyObject *module, PyObject *args);

/* Implemented in url/url.c. _url_split(url) breaks a URL into (scheme, netloc,
   path, query, fragment, userinfo, host, port, has_port, host_kind) the way the
   WHATWG basic parser bounds the components, the split step the _urls.py cleaner
   delegates instead of urllib.parse.urlsplit. METH_O. _url_percent_encode(text,
   set_id) and _url_percent_decode(text) are the component percent-coders the
   cleaner reaches instead of urllib.parse.quote/unquote; encode raises
   UnicodeEncodeError on a lone surrogate (the shim rewraps it as ValueError). */
PyObject *turbohtml_url_split(PyObject *module, PyObject *arg);
PyObject *turbohtml_url_percent_encode(PyObject *module, PyObject *args);
PyObject *turbohtml_url_percent_decode(PyObject *module, PyObject *arg);

/* Implemented in url/url.c. th_url_join resolves a (possibly relative) reference against a base URL, the RFC 3986 5.3
   reference transform urllib.parse.urljoin runs; the feed xml:base reader calls it, and _url_join(base, target) exposes
   it to Python. Both arguments are borrowed str references; returns a new reference, NULL with a ValueError set when a
   component cannot be split (an unbalanced IPv6 bracket). th_url_join_link is th_url_join for a link a browser follows:
   under a special scheme other than file it skips the slashes past the two that open the authority, as the WHATWG URL
   parser does, so the host is read after them instead of as a path on the base's host. clean.c's extract_links fallback
   calls it, and _url_join_link(base, target) exposes it to Node.resolve_links. The document base, meta refresh and
   structured data use th_url_document_join (url.h), which runs the same link join. */
PyObject *th_url_join(PyObject *base, PyObject *target);
PyObject *th_url_join_link(PyObject *base, PyObject *target);
PyObject *th_url_join_c14n_raw(const Py_UCS4 *base, Py_ssize_t base_len, PyObject *target);
PyObject *turbohtml_url_join(PyObject *module, PyObject *args);
PyObject *turbohtml_url_join_link(PyObject *module, PyObject *args);

/* _url_is_tracker(key): whether a lowercased query-parameter name names a referral rather than content, so a
   crawl-oriented cleaner drops it. Matches METH_O. */
PyObject *turbohtml_url_is_tracker(PyObject *module, PyObject *arg);

/* _url_remove_dot_segments(path): resolve the "." and ".." segments of a path, in either their literal or
   %2E spelling, as the WHATWG path state does (spec 4.4). Matches METH_O. */
PyObject *turbohtml_url_remove_dot_segments(PyObject *module, PyObject *arg);

/* _url_scrub(url): undo the HTML transport damage a scraped URL carries (edge C0/space strip, whitespace removal, CDATA
   unwrap, markup-delimiter truncation, &amp; unescape) before it is split. Matches METH_O. */
PyObject *turbohtml_url_scrub(PyObject *module, PyObject *arg);

/* _url_variant_key(url): the scheme-and-trailing-slash-collapsed dedup key extract_links compares links by. METH_O. */
PyObject *turbohtml_url_variant_key(PyObject *module, PyObject *arg);

/* Implemented in url/clean.c, the crawl-oriented cleaning pipeline behind turbohtml.extract.clean_url, normalize_url
   and extract_links. _url_normalize(url, strict, trailing_slash, strip_fragment, allow, deny, content,
   language_params) returns the canonical spelling; _url_clean adds language and iso_639_1 and returns the cleaned
   web URL or None; Document._extract_links(base_url, external_only, ...the same knobs) returns the cleaned,
   deduplicated anchor set. */
PyObject *turbohtml_url_normalize(PyObject *module, PyObject *args);
PyObject *turbohtml_url_clean(PyObject *module, PyObject *args);
PyObject *turbohtml_document_extract_links(PyObject *self, PyObject *args);

/* _url_normalize_query(query, allow, deny, strict, content, language): drop denied, tracker, or non-allowlisted query
   parameters, encode the survivors, and sort them, the crawl cleaner's per-pair loop. Matches METH_VARARGS. */
PyObject *turbohtml_url_normalize_query(PyObject *module, PyObject *args);

/* _url_language_matches(query, path, hostname, language, strict, language_params, iso_639_1): judge a URL's own
   language markers (a lang/language query parameter, a leading path segment, a strict-mode host label) against the
   target language, the per-URL heuristics behind clean_url's language filter. Matches METH_VARARGS. */
PyObject *turbohtml_url_language_matches(PyObject *module, PyObject *args);

/* Implemented in url/idna.c. th_url_to_ascii runs the WHATWG domain-to-ASCII step (Unicode IDNA ToASCII, UTS #46 with
   Transitional_Processing=false and UseSTD3ASCIIRules=false): UTS #46 mapping, NFC, and per-label punycode. _urls.py
   reaches _url_to_ascii(host) for its registered-name hosts instead of the IDNA-2003 str.encode("idna") codec; the host
   is a borrowed str, the result a new ASCII str, NULL with a ValueError when a label holds a code point punycode cannot
   encode (an unpaired surrogate). METH_O. */
PyObject *th_url_to_ascii(PyObject *host, int *too_long);
PyObject *turbohtml_url_to_ascii(PyObject *module, PyObject *arg);

/* Implemented in url/url.c. th_url_host_canonical runs the rest of the WHATWG host parser
   (https://url.spec.whatwg.org/#concept-host-parser) over the bracket-stripped host url_split reports, so two spellings
   of one address compare equal. A host invalid for its form falls back to its lowercased spelling, the advisory
   behavior normalize_url takes for an unencodable label. The checked variant lets clean_url reject an address
   a browser cannot fetch: it returns None for an IPv6 literal that does not parse and raises ValueError for a host
   that fails IDNA or an invalid IPv4 form. NULL with an error set otherwise only on allocation failure. */
PyObject *th_url_host_canonical(PyObject *host, int kind);
PyObject *th_url_host_canonical_checked(PyObject *host, int kind);

/* Implemented in url/registrable.c. _registrable_domain(host) returns a lowercased
   host's registrable domain (eTLD+1) from the shipped IANA and Public Suffix List
   tables, the site boundary behind extract_links(external_only=True). METH_O. */
PyObject *turbohtml_registrable_domain(PyObject *module, PyObject *arg);

/* Implemented in sanitize.c. _sanitize filters a parsed fragment in place against
   a policy; signature matches METH_VARARGS. turbohtml_node_borrow is implemented
   in dom/node.c and lends sanitize.c the tree+node a Python element wraps. */
struct th_tree;
struct th_node;
int turbohtml_node_borrow(PyObject *module, PyObject *obj, struct th_tree **tree, struct th_node **node);
PyObject *turbohtml_bleach_attributes(PyObject *module, PyObject *args);
PyObject *turbohtml_bleach_allow_relative(PyObject *module, PyObject *schemes);

/* _sanitize_policy(attributes, add_link_rel, set_attributes, attribute_values, allowed_styles, transform_tags,
   transform_type) compiles a Policy's mappings into the forms _sanitize indexes: the rel value, the frozen value
   sets, the lowercased style properties with their compiled patterns, and the normalized transform rules
   (METH_VARARGS). */
PyObject *turbohtml_sanitize_policy(PyObject *module, PyObject *args);

/* Implemented in dom/element.c. _build_element(tag, mapping_type, *parts) is the turbohtml.build call: a leading
   mapping sets the attributes, a str argument becomes a Text child, a node passes through (METH_FASTCALL). */
PyObject *turbohtml_build_element(PyObject *module, PyObject *const *args, Py_ssize_t nargs);
PyObject *turbohtml_sanitize(PyObject *module, PyObject *args);

/* Implemented in annotation.c, the inscriptis annotation output processors over
   the (text, spans) pair Node.to_annotated_text() returns. annotation_surface
   groups the matched substrings by label; annotation_tags weaves them back into
   the text as inline <label>...</label> markup. Both match METH_VARARGS. */
PyObject *turbohtml_annotation_surface(PyObject *module, PyObject *args);
PyObject *turbohtml_annotation_tags(PyObject *module, PyObject *args);

/* Implemented in links.c, the engine behind Node.links()/rewrite_links()/
   resolve_links(). Each takes the wrapping node (owner, for the per-tree handle
   and the Element wrappers) and the already-derived tree+root the thin C methods
   in dom/node.c hand over: turbohtml_node_links enumerates every link-bearing
   location as Link records, turbohtml_node_rewrite_links replaces each via a
   callback, turbohtml_node_resolve_links absolutizes them against a base URL with
   urllib.parse.urljoin. _register_links stores the Link record type (METH_O).
   turbohtml_node_handle and turbohtml_node_wrap_in (dom/node.c) lend links.c the
   per-tree handle for the critical section and the node->Element wrapper. */
PyObject *turbohtml_node_handle(PyObject *obj);
PyObject *turbohtml_node_wrap_in(PyObject *owner, struct th_node *node);
PyObject *turbohtml_register_links(PyObject *module, PyObject *type);

/* Implemented in dom/node.c: stores the Article record type Node.article() builds
   (METH_O); turbohtml._article registers it on import. */
PyObject *turbohtml_register_article(PyObject *module, PyObject *type);

/* Implemented in dom/node.c: stores the SourceLocation and SourceSpan record types
   Element.source_location builds (METH_VARARGS); turbohtml._locations registers
   them on import. */
PyObject *turbohtml_register_locations(PyObject *module, PyObject *args);

/* Implemented in dom/node.c: stores the Markdown/PlainText/Html config types in
   module state so to_markdown()/to_text()/serialize() can isinstance-check the
   options they are handed (METH_VARARGS); turbohtml._render registers them on
   import. */
PyObject *turbohtml_register_render_configs(PyObject *module, PyObject *args);
PyObject *turbohtml_node_links(PyObject *owner, struct th_tree *tree, struct th_node *root);
PyObject *turbohtml_node_rewrite_links(PyObject *owner, struct th_tree *tree, struct th_node *root, PyObject *replace);
PyObject *turbohtml_node_resolve_links(PyObject *owner, struct th_tree *tree, struct th_node *root, PyObject *base_url);

/* Implemented in extract/structured_data.c, the engine behind the Document.structured_data()/json_ld()/opengraph()/
   microdata() methods (wired into the document method table in dom/document.c). Each gathers one structured-data format
   from the document in a pure-C tree walk under the per-tree critical section. structured_data()/opengraph()/
   microdata() match METH_VARARGS | METH_KEYWORDS for their optional base_url that absolutizes URL-valued fields;
   json_ld() matches METH_NOARGS, gathering the raw <script type=application/ld+json> texts and parsing them through the
   Python facade. structured_data() and microdata() hand their gathered fields to the StructuredData / MicrodataItem
   record classes the facade defines. _register_structured_data (METH_VARARGS) stores the JSON-LD parser and those two
   classes. */
PyObject *turbohtml_document_structured_data(PyObject *self, PyObject *args, PyObject *kwargs);
PyObject *turbohtml_document_json_ld(PyObject *self, PyObject *unused);
PyObject *turbohtml_document_opengraph(PyObject *self, PyObject *args, PyObject *kwargs);
PyObject *turbohtml_document_microdata(PyObject *self, PyObject *args, PyObject *kwargs);
PyObject *turbohtml_document_rdfa(PyObject *self, PyObject *args, PyObject *kwargs);
PyObject *turbohtml_document_dublin_core(PyObject *self, PyObject *unused);
PyObject *turbohtml_microdata_as_dict(PyObject *module, PyObject *item);
PyObject *turbohtml_register_structured_data(PyObject *module, PyObject *args);

/* Implemented in extract/feed.c, the engine behind Document.feed() (wired into the document method table in
   dom/document.c). Normalizes an RSS 2.0, Atom 1.0, or RDF/RSS-1.0 document into one Feed record in a pure-C tree walk
   under the per-tree critical section, handing the gathered fields to the Feed / Entry NamedTuple classes the facade
   defines. _register_feed (METH_VARARGS) stores those two classes. */
PyObject *turbohtml_document_feed(PyObject *self, PyObject *unused);
PyObject *turbohtml_register_feed(PyObject *module, PyObject *args);

/* Implemented in dom/document.c, the URL-resolution routine base_url() runs, shared with the extraction methods so
   their base_url reuses it rather than reinventing RFC 3986 resolution. th_url_resolve joins a (possibly relative)
   target onto a base and percent-encodes the result; th_document_base_url resolves the document's <base href> against a
   fallback. Both return a new reference, NULL with a ValueError set when a component cannot be split.
   TH_BASE_URL_MAX bounds the base URL, in code points, that a document sets through <base href> or xml:base. Every
   relative URL in the document is joined onto that base, so an unbounded base makes the output grow with its length
   times the link count. A longer base counts as one that fails to parse and is ignored. The caller's own URL is not
   limited. */
#define TH_BASE_URL_MAX 2048
PyObject *th_url_resolve(PyObject *base, PyObject *target);
PyObject *th_document_base_url(PyObject *self, PyObject *fallback);
PyObject *th_url_base_resolve(PyObject *href, PyObject *fallback);
PyObject *th_url_base_parse(PyObject *href);
PyObject *th_url_normalize_base(PyObject *base);
/* The URL parser's input: `href` without its leading and trailing C0 controls and spaces, and without any tab, LF or
   CR. A new reference. */
PyObject *th_url_parser_input(PyObject *href);

/* Implemented in tables.c, the engine behind Element.rows()/records() and Node.tables(). Each takes the wrapping node
   (owner, for the per-tree handle) and the already-derived tree+node the thin C methods in dom/element.c and dom/node.c
   hand over: turbohtml_element_table_rows reads one table as list[list[str]] with rowspan/colspan expanded,
   turbohtml_element_table_records keys the first row over the rest as list[dict], and turbohtml_node_tables returns
   rows() for every table in the subtree. */
PyObject *turbohtml_element_table_rows(PyObject *owner, struct th_tree *tree, struct th_node *table);
PyObject *turbohtml_element_table_records(PyObject *owner, struct th_tree *tree, struct th_node *table);
PyObject *turbohtml_node_tables(PyObject *owner, struct th_tree *tree, struct th_node *root);

/* Implemented in extract/dates.c, the pure date-string parser turbohtml._dates
   delegates instead of the datetime module and its re patterns. _date_scan(text,
   year) returns the first numeric date (ISO 8601, an 8-digit stamp, or a
   day-month-year spelling) as a (year, month, day) tuple or None; _date_scan_all
   returns every ISO, day-month-year, and written-out date for the text stage's
   frequency scoring; both match METH_VARARGS and take the current year as the pivot
   _correct_year expands a two-digit year against. _date_url(url) returns the
   /YYYY/MM/DD/ date a URL path carries (METH_O). */
PyObject *turbohtml_date_scan(PyObject *module, PyObject *args);
PyObject *turbohtml_date_scan_all(PyObject *module, PyObject *args);
PyObject *turbohtml_date_url(PyObject *module, PyObject *url);

/* Document._dates(want, current_year, min_y, min_m, min_d, max_y, max_m, max_d, extensive)
   -> (year, month, day, signal) or None. The whole of turbohtml.extract.dates
   after parsing: the URL, meta, JSON-LD, time and (with extensive) text stages
   tried in htmldate's order, each fusing its walk with the wanted-role selection,
   and the first in-window date wins. The shim only formats the tuple. */
PyObject *turbohtml_document_dates(PyObject *self, PyObject *args);

/* Implemented in tokenizer/tokenizer.c. tokenize() matches METH_VARARGS | METH_KEYWORDS;
   the internal conformance hook _tokenize_states matches METH_VARARGS. */
PyObject *turbohtml_tokenize(PyObject *module, PyObject *args, PyObject *kwargs);
PyObject *turbohtml_tokenize_states(PyObject *module, PyObject *args);

/* Implemented in dom/binding.c. The internal conformance hooks _parse_tree
   and _parse_fragment return the html5lib "#document" serialization of a parsed
   document / innerHTML fragment. */
PyObject *turbohtml_parse_tree(PyObject *module, PyObject *args);
PyObject *turbohtml_parse_fragment(PyObject *module, PyObject *args);
PyObject *turbohtml_parse_only(PyObject *module, PyObject *arg);

/* Implemented in dom/node.c: the document minify behind turbohtml.clean.minify. */
PyObject *turbohtml_minify_document(PyObject *module, PyObject *args);

/* Implemented in query/xslt.c. _xslt_compile builds immutable stylesheet state;
   _xslt_transform applies it with source-specific execution state. */
PyObject *turbohtml_xslt_compile(PyObject *module, PyObject *args);
PyObject *turbohtml_xslt_transform(PyObject *module, PyObject *args);

/* Implemented in query/xpath/functions.c. _xpath_parse compiles an XPath expression and returns a
   canonical S-expression of the parsed AST; the conformance hook the parser tests
   diff against. Signature matches METH_O. */
PyObject *turbohtml_xpath_parse(PyObject *module, PyObject *arg);

/* Implemented in js/lexdump.c. minify_js is the one minifier, exposed as
   _minify_js(source, fold, mangle) (METH_VARARGS); the _tokens / _parse hooks are not
   minifiers but conformance dumps of the token stream and the AST that the JS lexer and
   parser tests diff against (METH_O). */
PyObject *turbohtml_minify_js(PyObject *module, PyObject *args);
PyObject *turbohtml_minify_js_tokens(PyObject *module, PyObject *arg);
PyObject *turbohtml_minify_js_parse(PyObject *module, PyObject *arg);

/* Implemented in dom/formatters.c: store the JSMinify / CSSMinify config types in module state so
   Minify(minify_js=...)/Minify(minify_css=...) validation and their getters reach them with a
   pointer load rather than an import (METH_O); turbohtml._jsminify and turbohtml._cssmin register
   them on import. */
PyObject *turbohtml_register_js_minify(PyObject *module, PyObject *type);
PyObject *turbohtml_register_css_minify(PyObject *module, PyObject *type);

/* SWAR lane probes over a 64-bit word holding four UCS-2 / two UCS-4 code
   points. The has-zero test is exact as an existence test: the subtraction can
   only borrow across a lane when that lane itself is zero, so the mask is
   nonzero iff some lane equals the searched value. Lane positions inside the
   mask depend on byte order, so callers treat a nonzero mask as "somewhere in
   these lanes" and resolve the exact index with a scalar scan. */

/* Implemented in validate/schema.c, the XSD / RELAX NG schema validator behind
   turbohtml.validate (issue #539). _schema_compile(kind, source) parses and compiles a
   schema (kind 0 = XSD, 1 = RELAX NG) into a PyCapsule, raising ValueError on a
   malformed schema; _schema_validate(capsule, node) validates a parse_xml document or
   element against it, returning (valid, [errors]) where each error is a (message, path,
   line, type) tuple. */
PyObject *turbohtml_schema_compile(PyObject *module, PyObject *args);
PyObject *turbohtml_schema_validate(PyObject *module, PyObject *args, PyObject *kwargs);
/* _schema_scope(element): the (name, value) declarations in scope at element that its own start tag does not write,
   the nearest of each name on its ancestors, for a schema compiled from an element embedded in another document. */
PyObject *turbohtml_schema_scope(PyObject *module, PyObject *element);

#ifdef FUZZING_BUILD_MODE_UNSAFE_FOR_PRODUCTION
/* Implemented in core/fuzzing.c: add the fuzz-only functions to the module and wrap the PyMem allocator. Returns 0 or
   -1. */
int th_fuzz_register(PyObject *module);

/* Implemented in validate/schema.c: read the byte after a fresh schema arena allocation of `size` bytes, which the
   crash self-test expects ASan to report. */
char th_fuzz_schema_arena_overread(size_t size);
#endif

#ifdef TH_WORK_STEPS
/* Implemented in core/work_steps.c: the calling thread's loop-step total, which only ever grows. */
PyObject *turbohtml_work_steps(PyObject *module, PyObject *ignored);
#endif

#ifdef TH_COVERAGE_FLUSH
/* Implemented in core/coverage_flush.c: write this process's gcov counters to the .gcda files now and zero them. */
PyObject *turbohtml_coverage_flush(PyObject *module, PyObject *ignored);
PyObject *turbohtml_coverage_schema_stack_guard(PyObject *module, PyObject *guard);
/* Implemented in query/xslt.c: the result tree allowance of the calling thread's transforms, 0 for the default. */
PyObject *turbohtml_coverage_xslt_result_tree_bytes(PyObject *module, PyObject *bytes);
/* Implemented in css/select/selector.c: the memo limit of the calling thread's selector queries, 0 for the default. */
PyObject *turbohtml_coverage_query_memo_limit(PyObject *module, PyObject *limit);
#endif

/* Implemented in validate/conformance.c, the HTML5 authoring-conformance checker behind
   turbohtml.conformance (issue #541). _conformance_check(node) walks a parsed document or
   subtree and returns (valid, findings), each finding a (code, severity, message, line,
   column) tuple -- the document-conformance requirements (img alt, obsolete markup,
   duplicate id, ARIA role, heading and section structure, document title and language)
   the parser does not raise as a ParseError; valid is whether none is an error. Matches
   METH_O. _conformance_filter(messages, severity) returns the messages of one severity,
   the report's errors/warnings/infos views (METH_VARARGS). */
PyObject *turbohtml_conformance_check(PyObject *module, PyObject *arg);
PyObject *turbohtml_conformance_filter(PyObject *module, PyObject *args);

#define UCS2_LANES 4
#define UCS4_LANES 2

/* The escape writers take the lowest set bit first, so the first input byte must occupy the low byte. */
static inline uint64_t swar_mask_in_input_order(uint64_t mask) {
#if PY_BIG_ENDIAN
    return __builtin_bswap64(mask);
#else
    return mask;
#endif
}

static inline uint64_t swar_haslane16(uint64_t word, uint16_t value) {
    uint64_t lanes = word ^ (0x0001000100010001ULL * value);
    return (lanes - 0x0001000100010001ULL) & ~lanes & 0x8000800080008000ULL;
}

static inline uint64_t swar_haslane32(uint64_t word, uint32_t value) {
    uint64_t lanes = word ^ (0x0000000100000001ULL * value);
    return (lanes - 0x0000000100000001ULL) & ~lanes & 0x8000000080000000ULL;
}

/* Call str's own `name` method on the str `value`. A subclass override could return something that is not a str, so
   only an exact str takes the cheaper bound-method call. */
static inline PyObject *th_str_method(PyObject *value, const char *name) {
    return PyUnicode_CheckExact(value) ? PyObject_CallMethod(value, name, NULL)
                                       : PyObject_CallMethod((PyObject *)&PyUnicode_Type, name, "O", value);
}

#endif /* TURBOHTML_H */
