"""pyquery: jQuery-style API over lxml -- read-path queries, content setters, and the mutating link/class edits."""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Final
from urllib.parse import urljoin

from lxml import html as lxml_html
from pyquery import PyQuery

from bench.link_attributes import element_links
from bench.timing import Mutating

if TYPE_CHECKING:
    from collections.abc import Callable

    from typing_extensions import TypedDict

    from bench.operations import Timed

_REQUIREMENTS: Final[tuple[str, ...]] = ("pyquery>=2.0.1",)
_LINKS_BASE: Final[str] = "https://example.com/base/"


@functools.cache
def _parsed(text: str) -> PyQuery:
    # Return a document parsed once, cached so the read-path operations time only the query.
    #
    # ``parser="html"`` is not optional. Left to itself PyQuery tries XML first, which succeeds on a page carrying an
    # ``xmlns`` and puts every element in the XHTML namespace; un-namespaced selectors then match nothing and the
    # operation times an empty node set instead of the query.
    return PyQuery(text, parser="html")


def _fresh(text: str) -> PyQuery:
    # Parse a fresh tree for the mutating operations, which each iteration must run on an unmodified document.
    #
    # Passing ``PyQuery`` itself as the factory would take the XML-first default and hit the empty-node-set trap the
    # cached parse above documents, so the mutation would run over nothing and time as though it were free.
    return PyQuery(text, parser="html")


def parse(text: str) -> None:
    # PyQuery has no parser option, so libxml2 parses with huge_tree here: its default nesting limit drops the rest
    # of a deeply nested page.
    PyQuery(lxml_html.document_fromstring(text, parser=lxml_html.HTMLParser(huge_tree=True)))


def find(text: str) -> None:
    # Collect every anchor with a pyquery selector call.
    _parsed(text)("a")


def select(text: str) -> None:
    # Run the descendant-attribute CSS selector with pyquery (cssselect translates it to XPath on lxml).
    _parsed(text)("div a[href]")


def find_text(text: str) -> None:
    # Collect every element whose text contains the marker with pyquery's ``:contains`` pseudo-class.
    _parsed(text)(":contains('test')")


def _find_text_exact(case: tuple[str, str, int]) -> None:
    text, needle, repeats = case
    document = _parsed(text)
    for _ in range(repeats):
        document("div").filter(lambda _index, node: "".join(node.itertext()) == needle)


def _find_attr_presence(case: tuple[str, bool]) -> None:
    _parsed(case[0])("p[data-x]" if case[1] else "p:not([data-x])")


def _select_relative(case: tuple[str, str, int]) -> None:
    selector, text, repeats = case
    document = _parsed(text)
    for _ in range(repeats):
        document(selector)


def _select_scaling(case: tuple[str, str]) -> None:
    selector, text = case
    _parsed(text)(selector)


def text_content(text: str) -> None:
    # Collect visible text from the body or fragment root.
    document: Final[PyQuery] = _parsed(text)
    body: Final[PyQuery] = document("body")
    (body or document).text()


def serialize(text: str) -> None:
    # Serialize a parsed document back to HTML with pyquery's str().
    _ = str(_parsed(text))


def navigate(text: str) -> None:
    # Walk every element with a pyquery ``*`` items() set.
    for _item in _parsed(text)("*").items():
        pass


def link_urls(text: str) -> list[str]:
    # Collect every link-bearing attribute and <style> url() over pyquery's elements, the set turbohtml's links() reads.
    return [
        link
        for element in _parsed(text)("*")
        for link in element_links(element.tag, element.attrib.items(), element.text if element.tag == "style" else None)
    ]


def links_extract(text: str) -> None:
    _ = link_urls(text)


def links_filter(text: str) -> None:
    # Collect the cleaned, absolutized, deduplicated page links, the work turbohtml's extract_links does.
    seen: dict[str, None] = {}
    for item in PyQuery(text, parser="html")("a").items():
        if href := item.attr("href"):
            seen[urljoin(_LINKS_BASE, href)] = None
    _ = list(seen)


def edit(page: PyQuery) -> None:
    # Tag every link with rel=nofollow on a freshly parsed tree through pyquery's attr setter.
    page("a").attr("rel", "nofollow")


def class_edit(text: str) -> None:
    # Add then drop a class token on every link with pyquery's add_class/remove_class (net no-op, cached).
    _parsed(text)("a").add_class("seen").remove_class("seen")


def links_absolutize(page: PyQuery) -> None:
    # Resolve every relative link on a freshly parsed tree against a base with pyquery's attr setter.
    for item in page("a").items():
        if (href := item.attr("href")) is not None:
            item.attr("href", urljoin(_LINKS_BASE, href))


def links_rewrite(text: str) -> None:
    # Rewrite every link through an identity callback with pyquery's attr setter (cached).
    for item in _parsed(text)("a").items():
        if (href := item.attr("href")) is not None:
            item.attr("href", href)


def socialcard(text: str) -> None:
    # Read every meta tag's property/content on a freshly parsed tree, the card-tag scan pyquery allows.
    for item in PyQuery(text, parser="html")("meta").items():
        item.attr("property")
        item.attr("content")


def extract_url(case: tuple[str, str]) -> None:
    # Read a freshly parsed document's own URL hint with pyquery: the base href or the meta refresh.
    kind, text = case
    document = PyQuery(text, parser="html")
    if kind == "base":
        document("base").attr("href")
    else:
        document("meta[http-equiv=refresh]").attr("content")


def strip_remove(text: str) -> None:
    # Drop every code/a/q subtree with pyquery's remove, then serialize.
    page = PyQuery(text, parser="html")
    page("code, a, q").remove()
    _ = str(page)


def strip_tags(text: str) -> None:
    # Unwrap every code/a/q element keeping its content with lxml's drop_tag under pyquery, then serialize.
    page = PyQuery(text, parser="html")
    for element in page("code, a, q"):
        element.drop_tag()
    _ = str(page)


def set_html(page: PyQuery) -> None:
    # Replace a freshly parsed body's children with pyquery's html(markup).
    page("body").html("<p>Updated <a href='/x'>link</a> and <b>bold</b>.</p><ul><li>one</li><li>two</li></ul>")


def set_text(page: PyQuery) -> None:
    # Replace a freshly parsed body's children with pyquery's text(value).
    page("body").text("Replacement text, escaped & verbatim.")


def chain(text: str) -> None:
    # Run a fluent jQuery-style chain with pyquery.
    _parsed(text)("a").filter("[href]").eq(0).add_class("seen").attr("href")


def extract_attr(text: str) -> None:
    # Read every anchor's href by iterating a pyquery ``.items()`` set.
    for item in _parsed(text)("a").items():
        item.attr("href")


def extract_text(text: str) -> None:
    # Read every anchor's text by iterating a pyquery ``.items()`` set.
    for item in _parsed(text)("a").items():
        item.text()


def match(text: str) -> None:
    # Test every anchor against a selector with pyquery's jQuery-style is_().
    for item in _parsed(text)("a").items():
        item.is_("div a[href]")


def _serialize_inner(text: str) -> str:
    return _body(text).html(method="html")


@functools.cache
def _body(text: str) -> PyQuery:
    return _parsed(text)("body")


def _encode_inner(text: str) -> bytes:
    return _serialize_inner(text).encode()


def _query_closest(case: tuple[int, bool]) -> PyQuery:
    if case[1]:
        unsupported: Final[str] = "Pyquery closest retains duplicate ancestors for multiple roots"
        raise NotImplementedError(unsupported)
    return _query_parents_case(case).closest("main")


def _query_parents(case: tuple[int, bool]) -> PyQuery:
    return _query_parents_case(case).parent()


@functools.cache
def _query_parents_case(case: tuple[int, bool]) -> PyQuery:
    count, shared = case
    text: Final[str] = f"<main>{'<p>x</p>' * count}</main>" if shared else "<main><p>x</p></main>" * count
    return PyQuery(text, parser="html")("p")


def _query_siblings(case: tuple[int, bool]) -> PyQuery:
    return _query_siblings_case(case).siblings()


@functools.cache
def _query_siblings_case(case: tuple[int, bool]) -> PyQuery:
    count, all_selected = case
    if all_selected:
        unsupported: Final[str] = (
            "Pyquery siblings retains duplicates and uses a different result order for multiple roots"
        )
        raise NotImplementedError(unsupported)
    return PyQuery(f"<main>{'<p>x</p>' * count}</main>", parser="html")("p").eq(0)


if TYPE_CHECKING:
    _Operations = TypedDict(
        "_Operations",
        {
            "query-closest": tuple[Callable[[tuple[int, bool]], PyQuery], str],
            "query-parents": tuple[Callable[[tuple[int, bool]], PyQuery], str],
        },
        extra_items=tuple[Timed, str],
    )


OPERATIONS: Final[_Operations] = {
    "query-closest": (_query_closest, "pyquery"),
    "query-parents": (_query_parents, "pyquery"),
    "query-siblings": (_query_siblings, "pyquery"),
    "serialize-inner": (_serialize_inner, "pyquery"),
    "encode-inner": (_encode_inner, "pyquery"),
    "parse": (parse, "pyquery"),
    "parse-formatting": (parse, "pyquery"),
    "parse-foster": (parse, "pyquery"),
    "parse-crlf": (parse, "pyquery"),
    "parse-nul": (parse, "pyquery"),
    "parse-afe": (parse, "pyquery"),
    "parse-scope": (parse, "pyquery"),
    "find": (find, "pyquery"),
    "select": (select, "pyquery"),
    "select-nth": (_select_scaling, "pyquery"),
    "select-relative": (_select_relative, "pyquery"),
    "find-text": (find_text, "pyquery"),
    "find-text-exact": (_find_text_exact, "pyquery"),
    "find-attr-presence": (_find_attr_presence, "pyquery"),
    "text-content": (text_content, "pyquery"),
    "serialize": (serialize, "pyquery"),
    "edit": (Mutating(setup=_fresh, run=edit), "pyquery"),
    "class-edit": (class_edit, "pyquery"),
    "strip-remove": (strip_remove, "pyquery"),
    "strip-tags": (strip_tags, "pyquery"),
    "set-html": (Mutating(setup=_fresh, run=set_html), "pyquery"),
    "set-text": (Mutating(setup=_fresh, run=set_text), "pyquery"),
    "navigate": (navigate, "pyquery"),
    "chain": (chain, "pyquery"),
    "links-extract": (links_extract, "pyquery"),
    "links-absolutize": (Mutating(setup=_fresh, run=links_absolutize), "pyquery"),
    "links-rewrite": (links_rewrite, "pyquery"),
    "socialcard": (socialcard, "pyquery"),
    "extract-attr": (extract_attr, "pyquery"),
    "extract-text": (extract_text, "pyquery"),
    "extract-url": (extract_url, "pyquery"),
    "links-filter": (links_filter, "pyquery"),
    "match": (match, "pyquery"),
}
