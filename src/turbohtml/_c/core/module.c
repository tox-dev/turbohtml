/* turbohtml._html - module definition wiring the per-feature implementations.

   escape()/unescape() are stateless string functions (escape.c, unescape.c).
   The tokenizer adds the Token and Tokenizer types plus tokenize(); those heap
   types live in per-module state so the module supports sub-interpreters and
   the free-threaded build. These sources use only public, version-portable
   APIs, so they build on CPython 3.11 through 3.15. */

#if defined(_WIN32)
#include <windows.h>
#else
#include <pthread.h>
#endif

#include "core/common.h"
#include "core/hash.h"
#include "core/vec.h"

#include "css/cssom/cssom.h"
#include "tokenizer/binding.h"

/* The rest of an iterator's items in a new list, grown as they arrive rather than sized from __length_hint__. */
static PyObject *list_drain(PyObject *iterator) {
    PyObject *list = PyList_New(0);
    PyObject *item;
    while (list != NULL && (item = PyIter_Next(iterator)) != NULL) { /* GCOVR_EXCL_BR_LINE: NULL list is OOM */
        if (PyList_Append(list, item) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced */
            Py_CLEAR(list);                  /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        Py_DECREF(item);
    }
    if (PyErr_Occurred()) {
        Py_XDECREF(list);
        return NULL;
    }
    return list;
}

PyObject *th_list_of(PyObject *iterable) {
    if (PyList_CheckExact(iterable) || PyTuple_CheckExact(iterable) || PyAnySet_CheckExact(iterable)) {
        return PySequence_List(iterable);
    }
    /* list() copies a keys view under the dict's lock, so a resize by another thread cannot interrupt it the way it
       interrupts an iterator with "dictionary changed size during iteration" */
    if (Py_IS_TYPE(iterable, &PyDictKeys_Type)) {
        return PySequence_List(iterable);
    }
    PyObject *iterator = PyObject_GetIter(iterable);
    if (iterator == NULL) {
        return NULL;
    }
    PyObject *list = list_drain(iterator);
    Py_DECREF(iterator);
    return list;
}

PyObject *th_tuple_of(PyObject *iterable) {
    if (PyTuple_CheckExact(iterable)) {
        return Py_NewRef(iterable);
    }
    PyObject *list = th_list_of(iterable);
    if (list == NULL) {
        return NULL;
    }
    PyObject *tuple = PyList_AsTuple(list);
    Py_DECREF(list);
    return tuple;
}

PyObject *th_fast_of(PyObject *iterable, const char *message) {
    if (PyList_CheckExact(iterable) || PyTuple_CheckExact(iterable)) {
        return Py_NewRef(iterable);
    }
    PyObject *iterator = PyObject_GetIter(iterable);
    if (iterator == NULL) {
        if (PyErr_ExceptionMatches(PyExc_TypeError)) {
            PyErr_SetString(PyExc_TypeError, message);
        }
        return NULL;
    }
    PyObject *list = list_drain(iterator);
    Py_DECREF(iterator);
    return list;
}

/* Drive th_grow_cap directly so a test covers its size-overflow guards. Every reserve site shares
   those arms, but none can reach them through a real append, since they need a length no allocation
   could hold. Returns (grew, capacity, byte_size). */
static PyObject *turbohtml_grow_probe(PyObject *module, PyObject *args) {
    (void)module;
    unsigned long long needed;
    unsigned long long current;
    unsigned long long initial;
    unsigned long long elem_size;
    if (!PyArg_ParseTuple(args, "KKKK", &needed, &current, &initial, &elem_size)) {
        return NULL;
    }
    size_t cap = 0;
    size_t bytes = 0;
    int grew = th_grow_cap((size_t)needed, (size_t)current, (size_t)initial, (size_t)elem_size, &cap, &bytes);
    return Py_BuildValue("(iKK)", grew, (unsigned long long)cap, (unsigned long long)bytes);
}

/* Drive th_css_deep_memo_limit directly so a test covers its product and doubling overflow arms, which no
   stylesheet and tree can reach. */
static PyObject *turbohtml_deep_memo_limit_probe(PyObject *module, PyObject *args) {
    (void)module;
    unsigned long long rules;
    unsigned long long nodes;
    if (!PyArg_ParseTuple(args, "KK", &rules, &nodes)) {
        return NULL;
    }
    return PyLong_FromUnsignedLongLong(th_css_deep_memo_limit((size_t)rules, (size_t)nodes));
}

PyDoc_STRVAR(
    normalize_doc,
    "normalize(form, text, /)\n--\n\n"
    "Return *text* in a Unicode normalization form (UAX #15), the C successor to :func:`unicodedata.normalize`.\n\n"
    "The four forms pair a decomposition depth with whether the result is recomposed: ``NFD`` fully decomposes "
    "and\ncanonically orders combining marks, ``NFC`` decomposes then recomposes, and the ``NFK*`` forms "
    "decompose\ncompatibility equivalents too (folding ligatures, superscripts, and width variants onto their "
    "plain characters).\n``NFC`` is what you want to compare or store user text so ``\"\xc3\xa9\"`` written as a base "
    "plus a combining accent equals\n``\"\xc3\xa9\"`` written as one code point; ``NFKC`` additionally flattens "
    "presentation variants. A quick check returns\nalready-normalized text (the common case) without "
    "allocating.\n\n"
    ":param form: the normalization form, one of ``\"NFC\"``, ``\"NFD\"``, ``\"NFKC\"``, ``\"NFKD\"``.\n"
    ":param text: the string to normalize.\n"
    ":returns: the normalized string, the same object when it was already normalized.\n"
    ":raises ValueError: when *form* is not one of the four names.\n"
    ":raises TypeError: when *text* is not a ``str``.");

PyDoc_STRVAR(is_normalized_doc,
             "is_normalized(form, text, /)\n--\n\n"
             "Return whether *text* is already in a Unicode normalization form, the :func:`unicodedata.is_normalized` "
             "peer.\n\n"
             "This decides the same question as ``normalize(form, text) == text`` but the quick check settles almost "
             "every string\nin a single scan, without building the normalized copy.\n\n"
             ":param form: the normalization form, one of ``\"NFC\"``, ``\"NFD\"``, ``\"NFKC\"``, ``\"NFKD\"``.\n"
             ":param text: the string to test.\n"
             ":returns: ``True`` when *text* is unchanged by :func:`normalize` for *form*.\n"
             ":raises ValueError: when *form* is not one of the four names.\n"
             ":raises TypeError: when *text* is not a ``str``.");

PyDoc_STRVAR(escape_doc, "escape(s, quote=True)\n--\n\n"
                         "Replace special characters \"&\", \"<\" and \">\" with HTML-safe sequences.\n\n"
                         ":param s: text to escape.\n"
                         ":param quote: also translate the double (\") and single (') quotation marks,\n"
                         "    so the result is safe inside an attribute value.\n"
                         ":returns: the escaped text.\n"
                         ":raises TypeError: if s is not a str.");

PyDoc_STRVAR(unescape_doc, "unescape(s, /)\n--\n\n"
                           "Convert all named and numeric character references in s to the\n"
                           "corresponding Unicode characters, following the HTML5 rules.\n\n"
                           ":param s: text containing character references.\n"
                           ":returns: the text with every reference resolved.\n"
                           ":raises TypeError: if s is not a str.");

PyDoc_STRVAR(markup_escape_doc, "escape(s, /)\n--\n\n"
                                "Replace &, <, >, ', and \" with HTML-safe sequences and return a Markup.\n\n"
                                "An object with an __html__ method is trusted as already safe; any other\n"
                                "object is converted to a string first. Matches markupsafe.escape, including\n"
                                "the numeric &#34; and &#39; quote references.\n\n"
                                ":param s: value to escape; an __html__ method marks it already safe.\n"
                                ":returns: a Markup holding the escaped text.");

PyDoc_STRVAR(markup_escape_silent_doc, "escape_silent(s, /)\n--\n\n"
                                       "Like escape, but None becomes the empty Markup rather than 'None'.\n\n"
                                       ":param s: value to escape, or None for an empty Markup.\n"
                                       ":returns: a Markup holding the escaped text.");

PyDoc_STRVAR(markup_soft_str_doc, "soft_str(s, /)\n--\n\n"
                                  "Convert s to str only if it is not already one, preserving a Markup so\n"
                                  "already-safe text is not escaped a second time.\n\n"
                                  ":param s: value to coerce to text.\n"
                                  ":returns: s unchanged when it is already a str, otherwise str(s).");

PyDoc_STRVAR(tokenize_doc,
             "tokenize(s, /, *, resolve_references=True, capture_source=False, capture_attributes=True)\n--\n\n"
             "Tokenize a whole HTML string following the WHATWG tokenization algorithm.\n\n"
             ":param s: the HTML to tokenize.\n"
             ":param resolve_references: fold character references into the surrounding text\n"
             "    run; when False each one becomes its own CHARACTER_REFERENCE token.\n"
             ":param capture_source: record each markup token's verbatim source on\n"
             "    Token.source.\n"
             ":param capture_attributes: retain tag attributes; disable this when only tag names and\n"
             "    text are needed.\n"
             ":returns: an iterator of Token objects in document order.\n"
             ":raises TypeError: if s is not a str.");

PyDoc_STRVAR(parse_doc, "parse(markup, *, encoding=None, strict=False, detect_encoding=False, positions=True, "
                        "source_locations=False, scripting=False, allow_declarative_shadow_roots=True)\n"
                        "--\n\n"
                        "Parse a whole HTML document with the WHATWG tree-construction algorithm and\n"
                        "return a navigable Document.\n\n"
                        ":param markup: the document, as str, or bytes whose encoding is sniffed: a\n"
                        "    byte-order mark, then the encoding argument, then a <meta> charset, then a\n"
                        "    structural UTF-8 check, then windows-1252. A <meta> the 1024-byte prescan\n"
                        "    cannot reach redoes the parse against what it declares.\n"
                        ":param encoding: the encoding to decode bytes with. It outranks a <meta> charset\n"
                        "    and the sniff, and a byte-order mark outranks it.\n"
                        ":param strict: raise the first recovered parse error as HTMLParseError instead\n"
                        "    of collecting it on Document.errors.\n"
                        ":param detect_encoding: add the frequency-scored candidates to the sniff for\n"
                        "    bytes input, used only when the spec's encoding steps yield nothing. UTF-8\n"
                        "    is resolved structurally either way.\n"
                        ":param positions: record each element's source_line/source_col; pass False to\n"
                        "    skip it when memory or speed matters more than source locations.\n"
                        ":param source_locations: also record each element's granular start-/end-tag and\n"
                        "    per-attribute spans, read via Element.source_location (parse5's\n"
                        "    sourceCodeLocationInfo). Off by default; implies positions when on.\n"
                        ":param scripting: set the WHATWG scripting flag on. With it on, <noscript> is a\n"
                        "    raw-text element -- its content is raw text, not markup, and serializes\n"
                        "    unescaped -- reproducing the tree a scripting browser builds. Off by\n"
                        "    default so <noscript> content stays parsed and accessible.\n"
                        ":param allow_declarative_shadow_roots: honor a <template shadowrootmode>, which\n"
                        "    attaches a shadow root to its parent element and parses the template's\n"
                        "    content into it (Element.shadow_root). On by default, matching a browser\n"
                        "    navigating to the document; pass False to keep such templates as ordinary\n"
                        "    template elements.\n"
                        ":returns: the parsed Document.\n"
                        ":raises TypeError: if markup is neither a str nor a bytes-like object.\n"
                        ":raises LookupError: if encoding is not a label in the WHATWG Encoding\n"
                        "    Standard, which is neither Python's codec registry nor a subset of it.\n"
                        ":raises HTMLParseError: under strict=True, on the first recovered parse error;\n"
                        "    its error attribute carries the ParseError (code, line, col).");

PyDoc_STRVAR(parse_xml_doc, "parse_xml(markup)\n--\n\n"
                            "Parse a whole document under XML 1.0 well-formedness rather than the WHATWG\n"
                            "HTML rules, and return a navigable Document.\n\n"
                            "Unlike parse(), this applies XML productions with no HTML recovery: element\n"
                            "and attribute names are case-sensitive, `<x/>` self-closes any element, CDATA\n"
                            "sections and processing instructions become their own nodes, only the five\n"
                            "predefined entities (amp, lt, gt, quot, apos) and numeric character\n"
                            "references resolve, and a namespace prefix must be declared with xmlns. The\n"
                            "first well-formedness violation stops the parse and raises.\n\n"
                            ":param markup: the XML document, as str.\n"
                            ":returns: the parsed Document.\n"
                            ":raises TypeError: if markup is not a str.\n"
                            ":raises HTMLParseError: on the first well-formedness error (a mismatched or\n"
                            "    unclosed tag, an undeclared namespace prefix, an undefined entity, a\n"
                            "    duplicate attribute, and the rest); its error attribute carries the\n"
                            "    ParseError (code, line, col).");

PyDoc_STRVAR(parse_fragment_doc,
             "parse_fragment(html, context='div', *, positions=True, source_locations=False, scripting=False, "
             "allow_declarative_shadow_roots=False)\n--\n\n"
             "Parse an HTML fragment as the innerHTML of a context element.\n\n"
             ":param html: the fragment markup.\n"
             ":param context: the context element's tag name, optionally namespaced\n"
             "    (e.g. 'td', 'svg path'). A bare name is an HTML element, so 'svg' and\n"
             "    'math' parse as HTML elements of those names; 'svg svg' and 'math math'\n"
             "    give the SVG and MathML root elements.\n"
             ":param positions: record each element's source_line/source_col; pass\n"
             "    False to skip it.\n"
             ":param source_locations: also record each element's granular start-/end-tag and\n"
             "    per-attribute spans, read via Element.source_location. Implies positions.\n"
             ":param scripting: set the WHATWG scripting flag on, making <noscript> a\n"
             "    raw-text element (see parse). Off by default.\n"
             ":param allow_declarative_shadow_roots: honor a <template shadowrootmode> by\n"
             "    attaching a shadow root to its parent (see parse). Off by default, matching\n"
             "    the innerHTML fragment case; the setHTMLUnsafe path turns it on.\n"
             ":returns: the context Element with the parsed nodes as its children.\n"
             ":raises TypeError: if html or context is not a str.\n"
             ":raises ValueError: if context is not a known element tag.");

PyDoc_STRVAR(annotation_surface_doc, "annotation_surface(text, spans, /)\n--\n\n"
                                     "Group the annotated substrings by label, the inscriptis surface-form\n"
                                     "extractor.\n\n"
                                     ":param text: the rendered text from Node.to_annotated_text().\n"
                                     ":param spans: the (start, end, label) spans from the same call.\n"
                                     ":returns: a dict mapping each label to the list of text[start:end] slices\n"
                                     "    its spans cover, in document order.\n"
                                     ":raises MemoryError: if the total surface text exceeds the allowance.");

PyDoc_STRVAR(annotation_tags_doc, "annotation_tags(text, spans, /)\n--\n\n"
                                  "Weave the annotated spans back into the text as inline markup, the\n"
                                  "inscriptis inline-tagged (XML) exporter. The innermost span closes first,\n"
                                  "so properly nested spans stay well-formed. Text escapes &, < and >.\n\n"
                                  ":raises ValueError: if a label is not an XML name.\n"
                                  ":param text: the rendered text from Node.to_annotated_text().\n"
                                  ":param spans: the (start, end, label) spans from the same call.\n"
                                  ":returns: the text with each span wrapped in <label>...</label> tags.");

static PyMethodDef html_methods[] = {
    {"escape", (PyCFunction)(void (*)(void))turbohtml_escape, METH_VARARGS | METH_KEYWORDS, escape_doc},
    {"unescape", turbohtml_unescape, METH_O, unescape_doc},
    {"_minify_css", turbohtml_minify_css, METH_VARARGS, NULL},
    {"_minify_css_inline", turbohtml_minify_css_inline, METH_VARARGS, NULL},
    {"_markup_escape", turbohtml_markup_escape, METH_O, markup_escape_doc},
    {"_markup_escape_silent", turbohtml_markup_escape_silent, METH_O, markup_escape_silent_doc},
    {"_markup_soft_str", turbohtml_markup_soft_str, METH_O, markup_soft_str_doc},
    {"_register_markup", turbohtml_register_markup, METH_O, NULL},
    {"_register_xpath_string", turbohtml_register_xpath_string, METH_O, NULL},
    {"_register_links", turbohtml_register_links, METH_O, NULL},
    {"_register_selector_error", turbohtml_register_selector_error, METH_O, NULL},
    {"_register_xpath_depth_error", turbohtml_register_xpath_depth_error, METH_O, NULL},
    {"_query_unique", turbohtml_query_unique, METH_O, NULL},
    {"_query_siblings", turbohtml_query_siblings, METH_VARARGS, NULL},
    {"_query_parents", turbohtml_query_parents, METH_VARARGS, NULL},
    {"_query_children", turbohtml_query_children, METH_VARARGS, NULL},
    {"_query_closest", turbohtml_query_closest, METH_VARARGS, NULL},
    {"_query_text", turbohtml_query_text, METH_VARARGS, NULL},
    {"_query_attr", turbohtml_query_attr, METH_VARARGS, NULL},
    {"_query_has_class", turbohtml_query_has_class, METH_VARARGS, NULL},
    {"_query_add_class", turbohtml_query_add_class, METH_VARARGS, NULL},
    {"_query_remove_class", turbohtml_query_remove_class, METH_VARARGS, NULL},
    {"_query_toggle_class", turbohtml_query_toggle_class, METH_VARARGS, NULL},
    {"_linkify_nofollow", turbohtml_linkify_nofollow, METH_O, NULL},
    {"_linkify_target_blank", turbohtml_linkify_target_blank, METH_O, NULL},
    {"_microdata_as_dict", turbohtml_microdata_as_dict, METH_O, NULL},
    {"_register_structured_data", turbohtml_register_structured_data, METH_VARARGS, NULL},
    {"_register_feed", turbohtml_register_feed, METH_VARARGS, NULL},
    {"_register_article", turbohtml_register_article, METH_O, NULL},
    {"_register_locations", turbohtml_register_locations, METH_VARARGS, NULL},
    {"_register_js_minify", turbohtml_register_js_minify, METH_O, NULL},
    {"_register_css_minify", turbohtml_register_css_minify, METH_O, NULL},
    {"_register_render_configs", turbohtml_register_render_configs, METH_VARARGS, NULL},
    {"_register_mutation_record", turbohtml_register_mutation_record, METH_O, NULL},
    {"tokenize", (PyCFunction)(void (*)(void))turbohtml_tokenize, METH_VARARGS | METH_KEYWORDS, tokenize_doc},
    {"parse", (PyCFunction)(void (*)(void))turbohtml_parse, METH_VARARGS | METH_KEYWORDS, parse_doc},
    {"parse_xml", (PyCFunction)(void (*)(void))turbohtml_parse_xml, METH_VARARGS | METH_KEYWORDS, parse_xml_doc},
    {"parse_fragment", (PyCFunction)(void (*)(void))turbohtml_tree_parse_fragment, METH_VARARGS | METH_KEYWORDS,
     parse_fragment_doc},
    {"annotation_surface", turbohtml_annotation_surface, METH_VARARGS, annotation_surface_doc},
    {"annotation_tags", turbohtml_annotation_tags, METH_VARARGS, annotation_tags_doc},
    {"_reconstruct", turbohtml_reconstruct, METH_VARARGS, NULL},
    {"_reconstruct_tree", turbohtml_reconstruct_tree, METH_VARARGS, NULL},
    {"_build_document", (PyCFunction)(void (*)(void))turbohtml_build_document, METH_VARARGS | METH_KEYWORDS, NULL},
    {"_build_element", (PyCFunction)(void (*)(void))turbohtml_build_element, METH_FASTCALL, NULL},
    {"_tokenize_states", turbohtml_tokenize_states, METH_VARARGS, NULL},
    {"_sax_events", turbohtml_sax_events, METH_O, NULL},
    {"_sax_dispatch", turbohtml_sax_dispatch, METH_VARARGS, NULL},
    {"_parse_into", turbohtml_parse_into, METH_VARARGS, NULL},
    {"_rewrite", turbohtml_rewrite, METH_VARARGS, NULL},
    {"_builder_reads_attr", turbohtml_builder_reads_attr, METH_VARARGS, NULL},
    {"_tree_verify", turbohtml_tree_verify, METH_O, NULL},
    {"_parse_tree", turbohtml_parse_tree, METH_VARARGS, NULL},
    {"_parse_fragment", turbohtml_parse_fragment, METH_VARARGS, NULL},
    {"_parse_only", turbohtml_parse_only, METH_O, NULL},
    {"_minify_document", turbohtml_minify_document, METH_VARARGS, NULL},
    {"_xpath_parse", turbohtml_xpath_parse, METH_O, NULL},
    {"_css_to_xpath", turbohtml_css_to_xpath, METH_VARARGS, NULL},
    {"_xpath_literal", turbohtml_xpath_literal, METH_O, NULL},
    {"_matches_many", turbohtml_matches_many, METH_VARARGS, NULL},
    {"_select_many", turbohtml_select_many, METH_VARARGS, NULL},
    {"_select_limited", turbohtml_select_limited, METH_VARARGS, NULL},
    {"_xslt_resolve_imports", turbohtml_xslt_resolve_imports, METH_VARARGS, NULL},
    {"_xslt_compile", turbohtml_xslt_compile, METH_VARARGS, NULL},
    {"_xslt_transform", turbohtml_xslt_transform, METH_VARARGS, NULL},
    {"_css_specificity", turbohtml_css_specificity, METH_VARARGS, NULL},
    {"_css_parse_declarations", turbohtml_css_parse_declarations, METH_O, NULL},
    {"_css_declaration_index", turbohtml_css_declaration_index, METH_O, NULL},
    {"_css_declaration_text", turbohtml_css_declaration_text, METH_O, NULL},
    {"_css_parse_rules", turbohtml_css_parse_rules, METH_O, NULL},
    {"_css_computed_style", turbohtml_css_computed_style, METH_O, NULL},
    {"_css_escape_identifier", turbohtml_css_escape_identifier, METH_O, NULL},
    {"_minify_js", turbohtml_minify_js, METH_VARARGS, NULL},
    {"_minify_js_tokens", turbohtml_minify_js_tokens, METH_O, NULL},
    {"_minify_js_parse", turbohtml_minify_js_parse, METH_O, NULL},
    {"_decode", turbohtml_decode, METH_VARARGS, NULL},
    {"_boilerplate", turbohtml_extract_boilerplate, METH_VARARGS, NULL},
    {"_detect", (PyCFunction)(void (*)(void))turbohtml_detect_encoding, METH_FASTCALL, NULL},
    {"_detect_rank", turbohtml_detect_rank, METH_VARARGS, NULL},
    {"_detect_language", turbohtml_detect_language, METH_VARARGS, NULL},
    {"_codec_label", turbohtml_codec_label, METH_O, NULL},
    {"normalize", (PyCFunction)(void (*)(void))turbohtml_normalize, METH_FASTCALL | METH_KEYWORDS, normalize_doc},
    {"_collapse_whitespace", turbohtml_collapse_whitespace, METH_O, NULL},
    {"is_normalized", (PyCFunction)(void (*)(void))turbohtml_is_normalized, METH_FASTCALL | METH_KEYWORDS,
     is_normalized_doc},
    {"_linkify_scan", turbohtml_linkify_scan, METH_VARARGS, NULL},
    {"_linkify_find", turbohtml_linkify_find, METH_VARARGS, NULL},
    {"_linkify_has", turbohtml_linkify_has, METH_VARARGS, NULL},
    {"transform_node", (PyCFunction)(void (*)(void))turbohtml_transform_node, METH_FASTCALL,
     "transform_node(node, /, *steps)\n--\n\n"
     "Apply stages in order. A Node result replaces the root; None keeps it.\n"
     "Mutations before an exception remain. No pipeline lock or implicit copy."},
    {"collapse_whitespace_node", turbohtml_collapse_whitespace_node, METH_O,
     "collapse_whitespace_node(node, /)\n--\n\n"
     "Collapse HTML whitespace in text and return the same node.\n"
     "Preserve preformatted and foreign subtrees. Reject XML trees."},
    {"strip_comments_node", turbohtml_strip_comments_node, METH_O,
     "strip_comments_node(node, /)\n--\n\n"
     "Detach descendant comments and return the same context node.\n"
     "Retained comment references stay valid. Preserve the root itself."},
    {"_linkify_apply", turbohtml_linkify_apply, METH_VARARGS, NULL},
    {"_phone_config_compile", turbohtml_phone_config_compile, METH_O, NULL},
    {"_phone_number_check", turbohtml_phone_number_check, METH_VARARGS, NULL},
    {"_phone_number_format", turbohtml_phone_number_format, METH_VARARGS, NULL},
    {"_phone_e164", turbohtml_phone_e164, METH_VARARGS, NULL},
    {"_phone_regions", turbohtml_phone_regions, METH_O, NULL},
    {"_linkify_fold", turbohtml_linkify_fold, METH_VARARGS, NULL},
    {"_phone_parse", turbohtml_phone_parse, METH_VARARGS, NULL},
    {"_registrable_domain", turbohtml_registrable_domain, METH_O, NULL},
    {"_date_scan", turbohtml_date_scan, METH_VARARGS, NULL},
    {"_date_scan_all", turbohtml_date_scan_all, METH_VARARGS, NULL},
    {"_date_url", turbohtml_date_url, METH_O, NULL},
    {"_url_split", turbohtml_url_split, METH_O, NULL},
    {"_url_percent_encode", turbohtml_url_percent_encode, METH_VARARGS, NULL},
    {"_url_percent_decode", turbohtml_url_percent_decode, METH_O, NULL},
    {"_url_join", turbohtml_url_join, METH_VARARGS, NULL},
    {"_url_join_link", turbohtml_url_join_link, METH_VARARGS, NULL},
    {"_url_is_tracker", turbohtml_url_is_tracker, METH_O, NULL},
    {"_url_remove_dot_segments", turbohtml_url_remove_dot_segments, METH_O, NULL},
    {"_url_scrub", turbohtml_url_scrub, METH_O, NULL},
    {"_url_variant_key", turbohtml_url_variant_key, METH_O, NULL},
    {"_url_normalize_query", turbohtml_url_normalize_query, METH_VARARGS, NULL},
    {"_url_language_matches", turbohtml_url_language_matches, METH_VARARGS, NULL},
    {"_url_to_ascii", turbohtml_url_to_ascii, METH_O, NULL},
    {"_url_normalize", turbohtml_url_normalize, METH_VARARGS, NULL},
    {"_url_clean", turbohtml_url_clean, METH_VARARGS, NULL},
    {"_sanitize", turbohtml_sanitize, METH_VARARGS, NULL},
    {"_bleach_attributes", turbohtml_bleach_attributes, METH_VARARGS, NULL},
    {"_bleach_allow_relative", turbohtml_bleach_allow_relative, METH_O, NULL},

    {"_sanitize_policy", turbohtml_sanitize_policy, METH_VARARGS, NULL},
    {"_grow_probe", turbohtml_grow_probe, METH_VARARGS, NULL},
    {"_deep_memo_limit_probe", turbohtml_deep_memo_limit_probe, METH_VARARGS, NULL},
    {"_schema_compile", turbohtml_schema_compile, METH_VARARGS, NULL},
    {"_schema_scope", turbohtml_schema_scope, METH_O, NULL},
    {"_schema_validate", (PyCFunction)(void (*)(void))turbohtml_schema_validate, METH_VARARGS | METH_KEYWORDS, NULL},
    {"_conformance_check", turbohtml_conformance_check, METH_O, NULL},
    {"_conformance_filter", turbohtml_conformance_filter, METH_VARARGS, NULL},
#ifdef TH_WORK_STEPS
    {"_work_steps", turbohtml_work_steps, METH_NOARGS, NULL},
#endif
#ifdef TH_COVERAGE_FLUSH
    {"_coverage_flush", turbohtml_coverage_flush, METH_NOARGS, NULL},
    {"_coverage_schema_stack_guard", turbohtml_coverage_schema_stack_guard, METH_O, NULL},
    {"_coverage_xslt_result_tree_bytes", turbohtml_coverage_xslt_result_tree_bytes, METH_O, NULL},
    {"_coverage_query_memo_limit", turbohtml_coverage_query_memo_limit, METH_O, NULL},
#endif
    {NULL, NULL, 0, NULL},
};

/* The key core/hash.h hashes every name under, so a document cannot precompute attribute names that
   cluster in the tokenizer's or the tree's table. Python's randomized bytes hash supplies both halves,
   as it does for the XML parser's salt (th_tree_parse_xml): it draws from the OS per process yet
   collapses to a fixed value under PYTHONHASHSEED, so the C coverage and CodSpeed gates stay
   reproducible while production stays unpredictable. The hash secret is process-wide, so every
   interpreter that executes the module stores the same key. */
uint64_t th_name_hash_key[2];

static inline uint64_t sip_rotate(uint64_t word, int bits) {
    return (word << bits) | (word >> (64 - bits));
}

static inline void sip_round(uint64_t state[4]) {
    state[0] += state[1];
    state[1] = sip_rotate(state[1], 13) ^ state[0];
    state[0] = sip_rotate(state[0], 32);
    state[2] += state[3];
    state[3] = sip_rotate(state[3], 16) ^ state[2];
    state[0] += state[3];
    state[3] = sip_rotate(state[3], 21) ^ state[0];
    state[2] += state[1];
    state[1] = sip_rotate(state[1], 17) ^ state[2];
    state[2] = sip_rotate(state[2], 32);
}

TH_NOINLINE uint32_t th_name_hash(const void *data, Py_ssize_t len) {
    const unsigned char *bytes = data;
    uint64_t state[4] = {
        th_name_hash_key[0] ^ UINT64_C(0x736F6D6570736575),
        th_name_hash_key[1] ^ UINT64_C(0x646F72616E646F6D),
        th_name_hash_key[0] ^ UINT64_C(0x6C7967656E657261),
        th_name_hash_key[1] ^ UINT64_C(0x7465646279746573),
    };
    Py_ssize_t whole = len - len % 8;
    for (Py_ssize_t index = 0; index < whole; index += 8) {
        uint64_t word;
        memcpy(&word, bytes + index, sizeof(word));
        state[3] ^= word;
        sip_round(state);
        state[0] ^= word;
    }
    uint64_t last = (uint64_t)len << 56; /* the final word carries the length above the leftover bytes */
    for (Py_ssize_t index = whole; index < len; index++) {
        last |= (uint64_t)bytes[index] << (8 * (index - whole));
    }
    state[3] ^= last;
    sip_round(state);
    state[0] ^= last;
    state[2] ^= 0xFF;
    sip_round(state);
    sip_round(state);
    sip_round(state);
    return (uint32_t)(state[0] ^ state[1] ^ state[2] ^ state[3]);
}

static int name_hash_key_status;

static void name_hash_key_compute(void) {
    static const char *const salts[2] = {"turbohtml:name-hash:0", "turbohtml:name-hash:1"};
    for (int index = 0; index < 2; index++) {
        PyObject *salt = PyBytes_FromString(salts[index]);
        if (salt == NULL) {            /* GCOVR_EXCL_BR_LINE: bytes allocation cannot be forced from a test */
            name_hash_key_status = -1; /* GCOVR_EXCL_LINE: allocation-failure path */
            return;                    /* GCOVR_EXCL_LINE: allocation-failure path */
        }
        th_name_hash_key[index] = (uint64_t)PyObject_Hash(salt);
        Py_DECREF(salt);
    }
}

#if defined(_WIN32)
static INIT_ONCE name_hash_key_once = INIT_ONCE_STATIC_INIT;

static BOOL CALLBACK name_hash_key_compute_once(PINIT_ONCE once, PVOID parameter, PVOID *context) {
    (void)once;
    (void)parameter;
    (void)context;
    name_hash_key_compute();
    return TRUE;
}
#else
static pthread_once_t name_hash_key_once = PTHREAD_ONCE_INIT;
#endif

/* Every interpreter that executes the module runs this, possibly on another thread. The first computes the key, the
   rest wait for it, and the once primitive publishes the words to all of them; nothing writes the key after. */
static int name_hash_key_init(void) {
#if defined(_WIN32)
    InitOnceExecuteOnce(&name_hash_key_once, name_hash_key_compute_once, NULL, NULL);
#else
    pthread_once(&name_hash_key_once, name_hash_key_compute);
#endif
    return name_hash_key_status;
}

#if defined(_WIN32)
static INIT_ONCE detect_tables_once = INIT_ONCE_STATIC_INIT;

static BOOL CALLBACK detect_tables_build_once(PINIT_ONCE once, PVOID parameter, PVOID *context) {
    (void)once;
    (void)parameter;
    (void)context;
    th_detect_tables_build();
    return TRUE;
}
#else
static pthread_once_t detect_tables_once = PTHREAD_ONCE_INIT;
#endif

/* Built on the first scored detection rather than at import, which most programs never reach; the once primitive
   publishes the tables to every thread and interpreter, as it does the name hash key. */
void th_detect_tables_ensure(void) {
#if defined(_WIN32)
    InitOnceExecuteOnce(&detect_tables_once, detect_tables_build_once, NULL, NULL);
#else
    pthread_once(&detect_tables_once, th_detect_tables_build);
#endif
}

static int publish_native_names(PyObject *module) {
    static const char *const names[] = {
        "minify_css",
        "minify_css_inline",
        "markup_escape",
        "markup_escape_silent",
        "markup_soft_str",
        "register_markup",
        "register_xpath_string",
        "register_links",
        "register_selector_error",
        "register_xpath_depth_error",
        "query_unique",
        "query_siblings",
        "query_parents",
        "query_children",
        "query_closest",
        "query_text",
        "query_attr",
        "query_has_class",
        "query_add_class",
        "query_remove_class",
        "query_toggle_class",
        "linkify_nofollow",
        "linkify_target_blank",
        "microdata_as_dict",
        "register_structured_data",
        "register_feed",
        "register_article",
        "register_locations",
        "register_js_minify",
        "register_css_minify",
        "register_render_configs",
        "register_mutation_record",
        "build_document",
        "build_element",
        "sax_events",
        "sax_dispatch",
        "parse_into",
        "rewrite",
        "css_to_xpath",
        "xpath_literal",
        "matches_many",
        "select_many",
        "select_limited",
        "xslt_resolve_imports",
        "xslt_compile",
        "xslt_transform",
        "css_specificity",
        "css_parse_declarations",
        "css_declaration_index",
        "css_declaration_text",
        "css_parse_rules",
        "css_computed_style",
        "css_escape_identifier",
        "minify_js",
        "decode",
        "boilerplate",
        "detect",
        "detect_rank",
        "detect_language",
        "codec_label",
        "collapse_whitespace",
        "linkify_find",
        "linkify_has",
        "linkify_apply",
        "phone_config_compile",
        "phone_number_check",
        "phone_number_format",
        "phone_e164",
        "phone_regions",
        "linkify_fold",
        "phone_parse",
        "url_normalize",
        "url_clean",
        "sanitize",
        "bleach_attributes",
        "bleach_allow_relative",
        "sanitize_policy",
        "schema_compile",
        "schema_scope",
        "schema_validate",
        "conformance_check",
        "conformance_filter",
        "elementtree_document_fromstring",
        "elementtree_fromstring",
        "elementtree_fragment_fromstring",
        "elementtree_context",
        "elementtree_element",
        "elementtree_subelement",
        "elementtree_strip_tags",
        "elementtree_strip_elements",
        "elementtree_tostring",
        "elementtree_from_lxml",
        "elementtree_to_lxml",
        "elementtree_to_lxml_html",
        "DetectStream",
        "ElementXPath",
        "RewriteHandle",
        NULL,
    };
    for (int index = 0; names[index] != NULL; index++) {
        PyObject *legacy_name = th_str_format("_%s", names[index]);
        if (legacy_name == NULL) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;             /* GCOVR_EXCL_LINE: allocation failure */
        }
        PyObject *value = PyObject_GetAttr(module, legacy_name);
        Py_DECREF(legacy_name);
        if (value == NULL) { /* GCOVR_EXCL_BR_LINE: module initialization allocation failure */
            return -1;       /* GCOVR_EXCL_LINE: allocation failure */
        }
        int result = PyObject_SetAttrString(module, names[index], value);
        Py_DECREF(value);
        if (result < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure */
            return -1;    /* GCOVR_EXCL_LINE: allocation failure */
        }
    }
    return 0;
}

static int html_exec(PyObject *module) {
    module_state *state = PyModule_GetState(module);
    if (name_hash_key_init() < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;                  /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (token_register(module, state) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;                           /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* allocation failure cannot be forced from a test */
    if (tokenizer_register(module, state) < 0) { /* GCOVR_EXCL_BR_LINE */
        return -1;                               /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (sax_register(module, state) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;                         /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (rewrite_register(module, state) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;                             /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (phone_register(module, state) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;                           /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    /* allocation failure cannot be forced from a test */
    if (tree_register(module, state) < 0) { /* GCOVR_EXCL_BR_LINE */
        return -1;                          /* GCOVR_EXCL_LINE: allocation-failure path */
    }
    if (range_register(module, state) < 0) { /* GCOVR_EXCL_BR_LINE: allocation failure cannot be forced from a test */
        return -1;                           /* GCOVR_EXCL_LINE: allocation-failure path */
    }
#ifdef FUZZING_BUILD_MODE_UNSAFE_FOR_PRODUCTION
    if (th_fuzz_register(module) < 0) {
        return -1;
    }
#endif
    if (elementtree_register(module, state) < 0) { /* GCOVR_EXCL_BR_LINE: module-init allocation failure */
        return -1;                                 /* GCOVR_EXCL_LINE: allocation failure */
    }
    if (observe_register(module, state) < 0) { /* GCOVR_EXCL_BR_LINE: module initialization allocation failure */
        return -1;                             /* GCOVR_EXCL_LINE: allocation failure */
    }
    state->reverse_tables = PyDict_New();
    if (state->reverse_tables == NULL) { /* GCOVR_EXCL_BR_LINE: module initialization allocation failure */
        return -1;                       /* GCOVR_EXCL_LINE: allocation failure */
    }
    state->codec_shift_cache = PyDict_New();
    if (state->codec_shift_cache == NULL) { /* GCOVR_EXCL_BR_LINE: module initialization allocation failure */
        return -1;                          /* GCOVR_EXCL_LINE: allocation failure */
    }
    return publish_native_names(module);
}

static int html_traverse(PyObject *module, visitproc visit, void *arg) {
    module_state *state = PyModule_GetState(module);
    Py_VISIT(state->token_type); /* GCOVR_EXCL_BR_LINE: Py_VISIT's NULL arm is dead, module state is populated for the
                                    module's lifetime */
    Py_VISIT(state->tokenizer_type); /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->iter_type);      /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->kind_enum);      /* GCOVR_EXCL_BR_LINE: same */
    for (int index = 0; index < 5; index++) {
        Py_VISIT(state->kinds[index]); /* GCOVR_EXCL_BR_LINE: same */
    }
    Py_VISIT(state->node_type);                  /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_view_type);          /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_view_cache);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_view_iterator_type); /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_view_origins);       /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_view_context_type);  /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_view_xpath_type);    /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_view_xpath_cache);   /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_view_root_type);     /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_type);               /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->text_type);                  /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->comment_type);               /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->doctype_type);               /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->pi_type);                    /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->cdata_type);                 /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->document_type);              /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->document_fragment_type);     /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->shadow_root_type);           /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->tag_maker_type);             /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->tag_factory_type);           /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->parser_type);                /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->parse_error_type);           /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->parse_error_exc);            /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->handle_type);                /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->detect_stream_type);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->attrs_type);                 /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->walker_type);                /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->element_walker_type);        /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->tree_walker_type);           /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->node_iterator_type);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->string_walker_type);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->serialize_iter_type);        /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->sax_events_type);            /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->rewrite_handle_type);        /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->phone_config_type);          /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->namespace_enum);             /* GCOVR_EXCL_BR_LINE: same */
    for (int index = 0; index < 3; index++) {
        Py_VISIT(state->namespaces[index]); /* GCOVR_EXCL_BR_LINE: same */
    }
    Py_VISIT(state->axis_enum);              /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->formatter_enum);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->minify_type);            /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->indent_type);            /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->indent_empty_tags);      /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->pattern_type);           /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->re_compile);             /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->mapping_abc);            /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->dict_items_type);        /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->markup_type);            /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->xpath_string_type);      /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->xpath_type);             /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->selector_error);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->xpath_depth_error);      /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->link_type);              /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->json_ld_parser);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->microdata_item_type);    /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->rdfa_item_type);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->structured_data_type);   /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->opengraph_type);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->feed_type);              /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->entry_type);             /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->article_type);           /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->source_location_type);   /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->source_span_type);       /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->js_minify_type);         /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->css_minify_type);        /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->markdown_config_type);   /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->plaintext_config_type);  /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->html_config_type);       /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->canonical_config_type);  /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->range_type);             /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->static_range_type);      /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->mutation_observer_type); /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->mutation_record_type);   /* GCOVR_EXCL_BR_LINE: same */
    for (int index = 0; index < 7; index++) {
        Py_VISIT(state->axes[index]); /* GCOVR_EXCL_BR_LINE: same */
    }
    for (int index = 0; index < 3; index++) {
        Py_VISIT(state->formatters[index]); /* GCOVR_EXCL_BR_LINE: same */
    }
    Py_VISIT(state->codec_shift_cache); /* GCOVR_EXCL_BR_LINE: same */
    Py_VISIT(state->reverse_tables);    /* GCOVR_EXCL_BR_LINE: same */
    return 0;
}

static int html_clear(PyObject *module) {
    module_state *state = PyModule_GetState(module);
    th_node_freelist_clear(state); /* free pooled wrappers while their node types are still live */
    Py_CLEAR(state->token_type);
    Py_CLEAR(state->tokenizer_type);
    Py_CLEAR(state->iter_type);
    Py_CLEAR(state->kind_enum);
    for (int index = 0; index < 5; index++) {
        Py_CLEAR(state->kinds[index]);
    }
    Py_CLEAR(state->node_type);
    Py_CLEAR(state->element_view_cache);
    Py_CLEAR(state->element_view_iterator_type);
    Py_CLEAR(state->element_view_origins);
    Py_CLEAR(state->element_view_context_type);
    Py_CLEAR(state->element_view_xpath_type);
    Py_CLEAR(state->element_view_xpath_cache);
    Py_CLEAR(state->element_view_root_type);
    Py_CLEAR(state->element_view_type);
    Py_CLEAR(state->element_type);
    Py_CLEAR(state->text_type);
    Py_CLEAR(state->comment_type);
    Py_CLEAR(state->doctype_type);
    Py_CLEAR(state->pi_type);
    Py_CLEAR(state->cdata_type);
    Py_CLEAR(state->document_type);
    Py_CLEAR(state->document_fragment_type);
    Py_CLEAR(state->shadow_root_type);
    Py_CLEAR(state->tag_maker_type);
    Py_CLEAR(state->tag_factory_type);
    Py_CLEAR(state->parser_type);
    Py_CLEAR(state->parse_error_type);
    Py_CLEAR(state->parse_error_exc);
    Py_CLEAR(state->handle_type);
    Py_CLEAR(state->detect_stream_type);
    Py_CLEAR(state->attrs_type);
    Py_CLEAR(state->walker_type);
    Py_CLEAR(state->element_walker_type);
    Py_CLEAR(state->tree_walker_type);
    Py_CLEAR(state->node_iterator_type);
    Py_CLEAR(state->string_walker_type);
    Py_CLEAR(state->serialize_iter_type);
    Py_CLEAR(state->sax_events_type);
    Py_CLEAR(state->rewrite_handle_type);
    Py_CLEAR(state->phone_config_type);
    Py_CLEAR(state->namespace_enum);
    for (int index = 0; index < 3; index++) {
        Py_CLEAR(state->namespaces[index]);
    }
    Py_CLEAR(state->axis_enum);
    Py_CLEAR(state->formatter_enum);
    Py_CLEAR(state->minify_type);
    Py_CLEAR(state->indent_type);
    Py_CLEAR(state->indent_empty_tags);
    Py_CLEAR(state->pattern_type);
    Py_CLEAR(state->re_compile);
    Py_CLEAR(state->mapping_abc);
    Py_CLEAR(state->dict_items_type);
    Py_CLEAR(state->markup_type);
    Py_CLEAR(state->xpath_string_type);
    Py_CLEAR(state->xpath_type);
    Py_CLEAR(state->selector_error);
    Py_CLEAR(state->xpath_depth_error);
    Py_CLEAR(state->link_type);
    Py_CLEAR(state->json_ld_parser);
    Py_CLEAR(state->microdata_item_type);
    Py_CLEAR(state->rdfa_item_type);
    Py_CLEAR(state->structured_data_type);
    Py_CLEAR(state->opengraph_type);
    Py_CLEAR(state->feed_type);
    Py_CLEAR(state->entry_type);
    Py_CLEAR(state->article_type);
    Py_CLEAR(state->source_location_type);
    Py_CLEAR(state->source_span_type);
    Py_CLEAR(state->js_minify_type);
    Py_CLEAR(state->css_minify_type);
    Py_CLEAR(state->markdown_config_type);
    Py_CLEAR(state->plaintext_config_type);
    Py_CLEAR(state->html_config_type);
    Py_CLEAR(state->canonical_config_type);
    Py_CLEAR(state->range_type);
    Py_CLEAR(state->static_range_type);
    Py_CLEAR(state->mutation_observer_type);
    Py_CLEAR(state->mutation_record_type);
    for (int index = 0; index < 7; index++) {
        Py_CLEAR(state->axes[index]);
    }
    for (int index = 0; index < 3; index++) {
        Py_CLEAR(state->formatters[index]);
    }
    Py_CLEAR(state->codec_shift_cache);
    Py_CLEAR(state->reverse_tables);
    return 0;
}

static void html_free(void *module) {
    (void)html_clear((PyObject *)module);
}

/* Both slots below are CPython concepts: cpyext knows only Py_mod_create and Py_mod_exec, rejects
   any other slot ID at import, and defines neither macro. PyPy reports PY_VERSION_HEX as 3.11
   today, so the version guards alone already exclude them -- the PYPY_VERSION test is what keeps a
   future PyPy that reports 3.12+ compiling. */
static PyModuleDef_Slot html_slots[] = {
    {Py_mod_exec, html_exec},
#if PY_VERSION_HEX >= 0x030C0000 && !defined(PYPY_VERSION)
    {Py_mod_multiple_interpreters, Py_MOD_PER_INTERPRETER_GIL_SUPPORTED},
#endif
#if PY_VERSION_HEX >= 0x030D0000 && !defined(PYPY_VERSION)
    {Py_mod_gil, Py_MOD_GIL_NOT_USED},
#endif
    {0, NULL},
};

struct PyModuleDef htmlmodule = {
    PyModuleDef_HEAD_INIT,
    .m_name = "_html",
    .m_doc = "C accelerator for turbohtml escaping, unescaping, and tokenizing.",
    .m_size = sizeof(module_state),
    .m_methods = html_methods,
    .m_slots = html_slots,
    .m_traverse = html_traverse,
    .m_clear = html_clear,
    .m_free = html_free,
};

// NOLINTNEXTLINE(misc-use-internal-linkage): the module init must be exported under this exact name
PyMODINIT_FUNC PyInit__html(void) {
    return PyModuleDef_Init(&htmlmodule);
}
