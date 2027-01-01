from __future__ import annotations

import gc
import json
import re
import weakref
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import partial
from html import escape
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, assert_type, cast

import pytest
from bench.operations import INPUTS

from turbohtml import Comment, Document, DocumentFragment, Element, Namespace, parse, parse_fragment, parse_xml
from turbohtml.build import E
from turbohtml.clean import (
    DEFAULT_ATTRIBUTES,
    DEFAULT_CSS_PROPERTIES,
    DEFAULT_SCHEMES,
    DEFAULT_TAGS,
    CSSMinify,
    Minify,
    OnDisallowed,
    Policy,
    Removed,
    Sanitizer,
    Transform,
    minify,
    sanitize,
    sanitize_node,
    sanitize_report,
    sanitize_report_node,
)
from turbohtml.migration.bleach import clean

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from types import ModuleType
    from typing import Never

    from work_steps import WorkSteps

    from turbohtml import Node


# frame and frameset are absent: the parser drops them outside a frameset document, so a fragment never contains one.
# style is absent too: unlike the others, allowlisting it keeps the element with its CSS scrubbed (see the style-body
# tests), rather than neutralizing it.
_UNSAFE_TAGS: Final[list[str]] = [
    "script", "iframe", "embed", "object", "noscript",
    "noembed", "noframes", "base", "basefont", "title", "xmp", "template",
]  # fmt: skip


# (tag, markup that yields it) -- col and area need a table/map context to parse as an element.
_VOID_CASES: Final[list[tuple[str, str]]] = [
    ("area", "<map><area></map>"), ("base", "<base>"), ("basefont", "<basefont>"), ("br", "<br>"),
    ("col", "<table><col></table>"), ("embed", "<embed>"), ("hr", "<hr>"), ("img", "<img>"),
    ("input", "<input>"), ("keygen", "<keygen>"), ("link", "<link>"), ("meta", "<meta>"),
    ("param", "<param>"), ("source", "<source>"), ("track", "<track>"), ("wbr", "<wbr>"),
]  # fmt: skip


_URL_ATTRS: Final[list[str]] = [
    "href", "src", "cite", "data", "ping", "action", "poster", "longdesc", "formaction", "background", "xlink:href",
]  # fmt: skip


def test_default_escapes_unknown_tags() -> None:
    assert sanitize("<p>hi</p>") == "&lt;p&gt;hi&lt;/p&gt;"


def test_default_keeps_allowlisted() -> None:
    assert sanitize('<a href="http://x.com" title="t">hi</a>') == '<a href="http://x.com" title="t">hi</a>'


def test_deep_input_is_sanitized_without_using_the_c_stack() -> None:
    output = sanitize(f"{'<div>' * 1_200}bottom{'</div>' * 1_200}", Policy(tags=frozenset({"div"})))
    assert (output.count("<div>"), "bottom" in output) == (1_200, True)


def test_deep_unwrap_preserves_kept_ancestors() -> None:
    source: Final[str] = f"{'<div>' * 40}<summary>x</summary>{'</div>' * 40}"
    expected: Final[str] = f"{'<div>' * 40}&lt;summary&gt;x&lt;/summary&gt;{'</div>' * 40}"
    assert sanitize(source, Policy(tags=frozenset({"div"}))) == expected


def test_deep_table_unwrap_keeps_nested_content_in_order() -> None:
    node: Element = E.span("x")
    for _layer in range(40):
        node = E.div(node)
    root: Final[Element] = E.div(E.table(E.tbody(E.tr(E.td(node)))))
    expected: Final[str] = (
        f"<div>&lt;table&gt;&lt;tbody&gt;&lt;tr&gt;&lt;td&gt;{'<div>' * 40}<span>x</span>{'</div>' * 40}"
        "&lt;/td&gt;&lt;/tr&gt;&lt;/tbody&gt;&lt;/table&gt;</div>"
    )
    assert sanitize_node(root, Policy(tags=frozenset({"div", "tr", "td", "span"}))).html == expected


def test_nested_unwrap_reaches_link_after_empty_escape() -> None:
    # the node entry point has to reparse to its own output at this depth, as the string entry point does
    source: Final[str] = f"{'<q><em>' * 18}<nobr><object><s><nobr><dt><ol><li>x</nobr></s>"
    policy: Final[Policy] = Policy(tags=frozenset({"q", "em", "nobr", "object", "s", "dt", "ol", "li"}))
    once: Final[str] = sanitize(source, policy)
    assert (parse_fragment(once).inner_html, sanitize_node(parse_fragment(source), policy).inner_html) == (once, once)


def test_deep_unwrap_in_table_context_settles_in_place() -> None:
    # the unwrapped row sits in a table context, which fosters its children, so its settle stays in place this deep
    source: Final[str] = f"{'<div>' * 40}<table><tr><td>x"
    policy: Final[Policy] = Policy(tags=frozenset({"table", "td"}))
    once: Final[str] = sanitize(source, policy)
    reparsed = sanitize_node(parse_fragment(once), policy).inner_html
    assert (reparsed, sanitize_node(parse_fragment(source), policy).inner_html) == (once, once)


@pytest.mark.parametrize(
    ("mode", "expected_open_count"),
    [
        pytest.param(OnDisallowed.STRIP, 0, id="strip"),
        pytest.param(OnDisallowed.ESCAPE, 1_200, id="escape"),
    ],
)
def test_deep_disallowed_input_completes_postorder_actions(mode: OnDisallowed, expected_open_count: int) -> None:
    output = sanitize(f"{'<x>' * 1_200}bottom{'</x>' * 1_200}", Policy(on_disallowed_tag=mode))
    assert (output.count("&lt;x&gt;"), "bottom" in output) == (expected_open_count, True)


def test_nested_escapes_move_text_once(work_steps: WorkSteps) -> None:
    def markup(depth: int) -> str:
        return f"{'<section>' * depth}text{'</section>' * depth}"

    work_steps.assert_linear(lambda depth: partial(sanitize_report, markup(depth)), (64, 256))
    assert sanitize_report(markup(64)) == (escape(markup(64)), [Removed("section", None)] * 64)


_XLINK: Final[str] = "http://www.w3.org/1999/xlink"
_XHTML: Final[str] = ' xmlns="http://www.w3.org/1999/xhtml"'


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(f'<svg xmlns:xlink="{_XLINK}"><a xlink:href="javascript:x">x</a></svg>', id="standard"),
        pytest.param(f'<svg xmlns:y="{_XLINK}"><a y:href="javascript:x">x</a></svg>', id="short"),
        pytest.param(f'<svg xmlns:xl="{_XLINK}"><a xl:href="javascript:x">x</a></svg>', id="alias"),
        pytest.param('<svg xmlns:y="urn:test"><a y:href="javascript:x">x</a></svg>', id="other"),
        pytest.param('<svg><a y:href="javascript:x">x</a></svg>', id="unbound"),
        pytest.param(f'<svg xmlns:y="{_XLINK}"><a xmlns:y="urn:test" y:href="javascript:x">x</a></svg>', id="shadowed"),
    ],
)
def test_xml_prefixed_href_checks_url(source: str) -> None:
    policy = Policy(tags=frozenset({"svg", "a"}), attributes={"*": frozenset({"*"})}, xml=True)
    assert "javascript:" not in sanitize(source, policy)


def test_xml_prefixed_href_checks_url_when_strip_unshadows() -> None:
    policy = Policy(
        tags=frozenset({"svg", "a"}),
        attributes={"*": frozenset({"*"})},
        xml=True,
        on_disallowed_tag=OnDisallowed.STRIP,
    )
    tree = parse_xml(f'<svg xmlns:y="{_XLINK}"><g xmlns:y="urn:test"><a y:href="javascript:x">x</a></g></svg>')
    assert sanitize(tree, policy) == f'<svg xmlns:y="{_XLINK}"><a>x</a></svg>'


def test_xml_prefixed_href_checks_url_when_declaration_dropped() -> None:
    policy = Policy(
        tags=frozenset({"svg", "a"}), attributes={"svg": frozenset({"*"}), "a": frozenset({"y:href"})}, xml=True
    )
    source = f'<svg xmlns:y="{_XLINK}"><a y:href="javascript:x" xmlns:y="urn:test">x</a></svg>'
    assert sanitize(parse_xml(source), policy) == f'<svg xmlns:y="{_XLINK}"><a>x</a></svg>'


def test_prefixed_href_checks_url_in_html_mode_tree() -> None:
    policy = Policy(tags=frozenset({"svg", "a"}), attributes={"*": frozenset({"*"})})
    tree = parse_fragment(f'<svg xmlns:y="{_XLINK}"><a y:href="javascript:x">x</a></svg>')
    assert "javascript:" not in sanitize_node(tree, policy).inner_xml


def test_xml_prefixed_href_keeps_allowed_url_and_declaration() -> None:
    policy = Policy(tags=frozenset({"svg", "a"}), attributes={"*": frozenset({"*"})}, xml=True)
    source = '<svg xmlns:href="custom:ns" xmlns:y="urn:test"><a y:href="https://example.com/">x</a></svg>'
    assert sanitize(parse_xml(source), policy) == source


def test_xml_html_xmlns_attribute_declares_nothing() -> None:
    policy = Policy(tags=frozenset({"svg", "a"}), attributes={"*": frozenset({"*"})}, xml=True)
    source = '<svg xmlns:y="urn:test"><a y:href="https://example.com/">x</a><h:script xmlns:h="http://www.w3.org/1999/xhtml">s</h:script></svg>'
    assert sanitize(source, policy) == (
        '<svg xmlns="http://www.w3.org/2000/svg"><a>x</a>'
        '&lt;h:script xmlns:h="http://www.w3.org/1999/xhtml"&gt;s&lt;/h:script&gt;</svg>'
    )


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("<div><svg/><math/></div>", id="html-output"),
        pytest.param('<div><svg xmlns="http://www.w3.org/2000/svg"/><math/></div>', id="html-with-namespace"),
    ],
)
def test_xml_input_respects_disabled_html_namespaces(source: str) -> None:
    policy = Policy(tags=frozenset({"div", "svg", "math"}), allow_svg=False, allow_mathml=False)
    result = sanitize(parse_xml(source), policy)
    assert parse_fragment(result).select("svg, math") == []
    assert "<div>" in result


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<svg xmlns="http://www.w3.org/2000/svg"/>', id="svg"),
        pytest.param('<math xmlns="http://www.w3.org/1998/Math/MathML"/>', id="math"),
        pytest.param('<s:g id="s" data-id="1" xmlns:t="urn:t" xmlns:s="http://www.w3.org/2000/svg"/>', id="qualified"),
    ],
)
def test_xml_output_respects_disabled_namespaces(source: str) -> None:
    policy = Policy(tags=frozenset({"div", "svg", "math", "s:g"}), allow_svg=False, allow_mathml=False, xml=True)
    assert sanitize(parse_xml(f"<div>{source}</div>"), policy).startswith("<div>&lt;")


def test_xml_profile_disables_only_mathml() -> None:
    policy = Policy(tags=frozenset({"div", "math"}), allow_mathml=False, xml=True)
    source = (
        '<div title="hello" xmlns="http://www.w3.org/2000/abc"><math xmlns="http://www.w3.org/1998/Math/MathML"/></div>'
    )
    assert sanitize(parse_xml(source), policy).startswith("<div>&lt;math")


def test_xml_profile_keeps_only_svg_elements() -> None:
    policy = Policy(tags=frozenset({"div", "svg", "g"}), attributes={"*": frozenset({"*"})}, allow_html=False, xml=True)
    source = '<svg xmlns="http://www.w3.org/2000/svg"><g id="x"/></svg>'
    assert sanitize(parse_xml(source), policy) == source


@pytest.mark.parametrize(
    ("source", "attributes", "expected"),
    [
        pytest.param(
            '<r xmlns:s="http://www.w3.org/2000/svg"><x xmlns:s="urn:o"><s:g/></x></r>',
            {"r": frozenset({"xmlns:s"})},
            '<r xmlns:s="http://www.w3.org/2000/svg"><x>&lt;s:g&gt;</x></r>',
            id="removed-declaration-unshadows",
        ),
        pytest.param(
            '<r xmlns:s="http://www.w3.org/2000/svg"><x xmlns:s="urn:o"><s:g/></x></r>',
            {"*": frozenset({"xmlns:s"})},
            '<r xmlns:s="http://www.w3.org/2000/svg"><x xmlns:s="urn:o"><s:g/></x></r>',
            id="kept-declaration-shadows",
        ),
        pytest.param(
            '<r xmlns:s="http://www.w3.org/2000/xyz" xmlns="http://www.w3.org/1998/Math/XXXXXX"><s:g/><math/></r>',
            {"*": frozenset({"xmlns", "xmlns:s"})},
            '<r xmlns:s="http://www.w3.org/2000/xyz" xmlns="http://www.w3.org/1998/Math/XXXXXX"><s:g/><math/></r>',
            id="same-length-uris",
        ),
    ],
)
def test_xml_output_resolves_namespaces_in_scope(
    source: str, attributes: dict[str, frozenset[str]], expected: str
) -> None:
    policy = Policy(
        tags=frozenset({"r", "x", "s:g", "math"}), attributes=attributes, allow_svg=False, allow_mathml=False, xml=True
    )
    assert sanitize(parse_xml(source), policy) == expected


def test_xml_output_resolves_namespaces_above_an_element_root() -> None:
    root = parse_xml('<r xmlns:s="http://www.w3.org/2000/svg"><s:g/></r>').find("r")
    assert root is not None
    assert sanitize(root, Policy(tags=frozenset({"s:g"}), allow_svg=False, xml=True)) == "&lt;s:g&gt;"


def test_xml_output_reads_no_namespace_off_a_moved_html_element() -> None:
    # the HTML parser fixed the namespaces of the element it made, so its xmlns attributes bind nothing in the XML tree
    # it moved into: neither its own name nor the prefix of an XML element below it is SVG
    document = parse_xml('<r xmlns:s="urn:o"><s:g/></r>')
    svg = "http://www.w3.org/2000/svg"
    moved = parse(f'<x xmlns:s="{svg}" xmlns="{svg}"><g></g></x>').select_one("x")
    assert document.root is not None
    assert moved is not None
    document.root.append(moved)
    moved.append(document.root.children[0])
    policy = Policy(
        tags=frozenset({"r", "x", "s:g", "g"}), attributes={"r": frozenset({"xmlns:s"})}, allow_svg=False, xml=True
    )
    assert sanitize(document, policy) == '<r xmlns:s="urn:o"><x><g/><s:g/></x></r>'


def test_xml_namespace_lookup_stays_linear(work_steps: WorkSteps) -> None:
    attributes = " ".join(f'a{index}="1"' for index in range(30))
    policy = Policy(tags=frozenset({"r", "a"}), attributes={"*": frozenset({"*"})}, allow_svg=False, xml=True)

    def markup(depth: int) -> str:
        return f'<r xmlns:s="urn:s">{f"<a {attributes}>" * depth}x{"</a>" * depth}</r>'

    work_steps.assert_linear(lambda depth: partial(sanitize, parse_xml(markup(depth)), policy), (500, 2_000))


def test_nested_escapes_keep_final_heading_balance() -> None:
    sections: Final[str] = f"{'<section>' * 33}y{'</section>' * 33}"
    policy: Final[Policy] = Policy(tags=frozenset({"h1", "h2"}), transform_tags={"div": "h1", "span": "h2"})
    assert sanitize(f"<div><span>x</span></div>{sections}", policy) == (
        f"<h1>&lt;h2&gt;x&lt;/h2&gt;</h1>{escape(sections)}"
    )


def test_nested_escapes_preserve_siblings_and_report_order() -> None:
    source: Final[str] = "<div>one<section><span>two</span><br></section><b>three</b></div>"
    root, removed = sanitize_report_node(parse_fragment(source))
    assert (root.inner_html, removed) == (
        "&lt;div&gt;one&lt;section&gt;&lt;span&gt;two&lt;/span&gt;&lt;br&gt;&lt;/section&gt;<b>three</b>&lt;/div&gt;",
        [Removed(tag, None) for tag in ("div", "section", "span", "br")],
    )


_UNWRAP_LIMIT: Final[int] = 3 * 512


def test_disallowed_elements_nested_to_the_limit_are_sanitized() -> None:
    document: Final[Document] = parse_xml("<x>" * _UNWRAP_LIMIT + "</x>" * _UNWRAP_LIMIT)
    assert sanitize(document).count("&lt;x&gt;") == _UNWRAP_LIMIT


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(sanitize, id="sanitize"),
        pytest.param(sanitize_report, id="sanitize-report"),
        pytest.param(sanitize_node, id="sanitize-node"),
        pytest.param(sanitize_report_node, id="sanitize-report-node"),
    ],
)
@pytest.mark.parametrize(
    "policy",
    [
        pytest.param(Policy(), id="escape"),
        pytest.param(Policy(on_disallowed_tag=OnDisallowed.STRIP), id="strip"),
        pytest.param(Policy(xml=True), id="plain-walk"),
    ],
)
def test_disallowed_elements_nested_past_the_limit_are_refused(
    call: Callable[[Document, Policy], object], policy: Policy
) -> None:
    # each escaped or stripped element lifts its content a level, so a longer chain costs the square of its length
    document: Final[Document] = parse_xml("<b><x>" * (_UNWRAP_LIMIT + 1) + "</x></b>" * (_UNWRAP_LIMIT + 1))
    with pytest.raises(RecursionError, match=f"sanitize does not support more than {_UNWRAP_LIMIT} nested"):
        call(document, policy)


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        pytest.param(Policy(), f"{'<b>' * 4_000}t{'</b>' * 4_000}", id="kept"),
        pytest.param(Policy(tags=frozenset(), on_disallowed_tag=OnDisallowed.REMOVE), "", id="removed"),
    ],
)
def test_deep_elements_that_move_nothing_are_not_limited(policy: Policy, expected: str) -> None:
    document: Final[Document] = parse_xml(f"{'<b>' * 4_000}t{'</b>' * 4_000}")
    assert sanitize(document, replace(policy, xml=True)) == expected


@pytest.mark.parametrize("parser", [pytest.param(parse, id="document"), pytest.param(parse_fragment, id="fragment")])
def test_deepest_parsed_tree_is_under_the_unwrap_limit(parser: Callable[[str], Document | Element]) -> None:
    # nested template contents double the tree builder's depth cap, the deepest tree it builds
    tree: Final[Document | Element] = parser(f"{'<template>' * 1_000}bottom")
    assert sanitize(tree) == "&lt;template&gt;"


def test_disallowed_attribute_dropped() -> None:
    assert sanitize('<a href="http://x" class="c" id="i">x</a>') == '<a href="http://x">x</a>'


def test_valueless_attribute_kept_when_allowed() -> None:
    policy = _allow_all({"input"}, {"disabled"})
    assert sanitize("<input disabled>", policy) == '<input disabled="">'


def _allow_all(tags: set[str], attrs: set[str]) -> Policy:
    # A permissive policy for exercising attribute and URL handling on otherwise-disallowed elements.
    return Policy(tags=frozenset(tags), attributes={"*": frozenset(attrs)}, url_schemes=DEFAULT_SCHEMES)


@pytest.mark.parametrize("tag", _UNSAFE_TAGS)
def test_unsafe_tag_never_survives_even_if_allowed(tag: str) -> None:
    # explicitly allow the unsafe tag; the baseline must still neutralize it
    out = sanitize(f"<{tag}>x</{tag}>", Policy(tags=DEFAULT_TAGS | {tag}))
    assert f"<{tag}>" not in out
    assert f"&lt;{tag}&gt;" in out


@pytest.mark.parametrize(("tag", "html"), _VOID_CASES, ids=[tag for tag, _ in _VOID_CASES])
def test_void_tag_escaped_without_end_tag(tag: str, html: str) -> None:
    out = sanitize(html, Policy.strict())
    assert f"&lt;{tag}&gt;" in out
    assert f"&lt;/{tag}&gt;" not in out


def test_non_void_escape_has_end_tag() -> None:
    assert sanitize("<div>x</div>", Policy.strict()) == "&lt;div&gt;x&lt;/div&gt;"


def test_escape_keeps_allowed_children_live() -> None:
    assert sanitize("<unknown><b>x</b></unknown>") == "&lt;unknown&gt;<b>x</b>&lt;/unknown&gt;"


def test_escape_reconstructs_attributes() -> None:
    assert sanitize('<unknown id="a" hidden>x</unknown>') == '&lt;unknown id="a" hidden&gt;x&lt;/unknown&gt;'


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("Favorite movie: <name of movie>", "Favorite movie: &lt;name of movie&gt;", id="unclosed-empty"),
        pytest.param("I love <sarcasm> this", "I love &lt;sarcasm&gt; this", id="unclosed-wrapping-run"),
        pytest.param("<p>hi", "&lt;p&gt;hi", id="unclosed-known-at-eof"),
        pytest.param("<name of movie>x</name>", "&lt;name of movie&gt;x&lt;/name&gt;", id="source-closed-unknown"),
        pytest.param("<div><p>x</div>", "&lt;div&gt;&lt;p&gt;x&lt;/div&gt;", id="source-closed-outer-implied-inner"),
    ],
)
def test_escape_reproduces_only_source_end_tags(html: str, expected: str) -> None:
    # escape mode renders the author's markup as text: a disallowed element gets a `</tag>` only where the source wrote
    # one, never a fabricated close tag after an unclosed or void element
    assert sanitize(html, Policy.strict()) == expected


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        pytest.param(
            E.div(E.span("x"), E.br(), "y"),
            "<div>&lt;span&gt;x&lt;/span&gt;&lt;br&gt;y</div>",
            id="built-closes-non-void",
        ),
        pytest.param(
            parse_xml("<r><a>1</a><b/></r>"), "&lt;r&gt;&lt;a&gt;1&lt;/a&gt;&lt;b&gt;&lt;/r&gt;", id="xml-self-closed"
        ),
    ],
)
def test_escape_node_end_tags_follow_its_markup(node: Element | Document, expected: str) -> None:
    # a built tree has no source, so escaping renders the end tags it serializes with; an XML tree keeps its source's
    assert sanitize_node(node, Policy.strict()).serialize() == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<table><tr><td>1</td></tr></table>",
            "<table><tr><td>1</td></tr></table>",
            id="implied-tbody",
        ),
        pytest.param(
            "<table><td>1</td></table>",
            "<table><tr><td>1</td></tr></table>",
            id="implied-tbody-allowed-implied-tr",
        ),
        pytest.param("<table><col></table>", "<table><col></table>", id="implied-colgroup"),
        pytest.param(
            "<table><tbody><tr><td>1</td></tr></tbody></table>",
            "&lt;tbody&gt;&lt;/tbody&gt;<table><tr><td>1</td></tr></table>",
            id="source-tbody",
        ),
        pytest.param(
            "<table><tr><td>1</td></tr></tbody></table>",
            "&lt;/tbody&gt;<table><tr><td>1</td></tr></table>",
            id="implied-tbody-source-end-tag",
        ),
        pytest.param("a</p>b", "a&lt;/p&gt;b", id="stray-p-end-tag"),
        pytest.param("a</br>b", "a&lt;/br&gt;b", id="stray-br-end-tag"),
    ],
)
def test_escape_reproduces_only_source_start_tags(html: str, expected: str) -> None:
    # a disallowed tbody is escaped only where the source wrote it, and its escaped text, being flow content in a table,
    # foster-parents out before the table; an implied tbody/tr/colgroup the policy omits is never written, since a
    # browser supplies it on re-parse, so kept rows and cells stay in place; a stray </p> or </br> stays escaped text
    assert sanitize(html, Policy(tags=frozenset({"table", "tr", "td", "col"}))) == expected


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<b>1<p>2</b>3</p>", id="adoption-agency-clone"),
        pytest.param("<p><b>1</p><p>2</p>", id="reconstructed-formatting"),
        pytest.param("<i>a<div>b</i>c</div>", id="adoption-agency-block"),
    ],
)
def test_escape_cloned_formatting_element_reproduces_source(html: str) -> None:
    # the tree builder clones a formatting element the source opened once; escaping renders its start tag once
    assert sanitize(html, Policy.strict()) == html.replace("<", "&lt;").replace(">", "&gt;")


def test_escape_document_skeleton_synthesized_at_eof_is_silent() -> None:
    assert not sanitize_node(parse(""), Policy.strict()).serialize()


def test_sanitized_document_answers_whole_document_readers() -> None:
    # structured_data snapshots the document from the node the tree records as its document, which the sanitized copy
    # left unset
    policy = Policy(
        tags=frozenset({"html", "head", "body", "p", "b", "i"}),
        attributes={"*": frozenset({"itemscope", "itemref", "itemprop", "id"})},
    )
    document = sanitize_node(
        parse('<p itemscope itemref="amount"><b itemprop="label">Gadget</b></p><i id="amount" itemprop="total">9</i>'),
        policy,
    )
    assert isinstance(document, Document)
    assert document.microdata()[0].properties == {"label": ["Gadget"], "total": ["9"]}
    assert document.structured_data().microdata == document.microdata()


@pytest.mark.parametrize(
    "disposition",
    [
        pytest.param(OnDisallowed.ESCAPE, id="escape"),
        pytest.param(OnDisallowed.STRIP, id="strip"),
        pytest.param(OnDisallowed.REMOVE, id="remove"),
    ],
)
def test_renamed_implied_element_is_unwrapped_in_every_mode(disposition: OnDisallowed) -> None:
    # the transform renames the parser's implied tbody to a disallowed section, which is unwrapped like any omitted
    # wrapper in every mode: its rows stay in the table and no tag for it is written
    policy = Policy(
        tags=frozenset({"table", "tr", "td"}), transform_tags={"tbody": "section"}, on_disallowed_tag=disposition
    )
    assert sanitize("<table><tr><td>1</td></tr></table>", policy) == "<table><tr><td>1</td></tr></table>"


_OMITTED_WRAPPER_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        "<table><td>x",
        Policy(tags=frozenset({"table", "td"})),
        "<table><td>x</td></table>",
        id="cell-without-row",
    ),
    pytest.param(
        "<table><tr><td>x",
        Policy(tags=frozenset({"table", "td"})),
        "&lt;tr&gt;<table><td>x</td></table>",
        id="escaped-row-leaves-cell",
    ),
    pytest.param(
        "<table><tfoot><tr><td>x</td></tr></tfoot></table>",
        Policy(tags=frozenset({"table", "td"})),
        "&lt;tfoot&gt;&lt;tr&gt;&lt;/tr&gt;&lt;/tfoot&gt;<table><td>x</td></table>",
        id="escaped-foot-leaves-cell",
    ),
    pytest.param(
        "<table><caption>c</caption><td>x",
        Policy(tags=frozenset({"table", "td"})),
        "&lt;caption&gt;c&lt;/caption&gt;<table><td>x</td></table>",
        id="escaped-caption-leaves-cell",
    ),
    pytest.param(
        "<table><td><table><td>inner",
        Policy(tags=frozenset({"table", "td"})),
        "<table><td><table><td>inner</td></table></td></table>",
        id="nested-tables",
    ),
    pytest.param(
        "<table><td>x",
        Policy(tags=frozenset({"table", "tr", "td"})),
        "<table><tr><td>x</td></tr></table>",
        id="tbody-omitted-keeps-row",
    ),
    pytest.param(
        "<table><td>x",
        Policy(tags=frozenset({"table", "tbody", "td"})),
        "<table><tbody><td>x</td></tbody></table>",
        id="tr-omitted-keeps-group",
    ),
    pytest.param(
        "<table><col><td>x",
        Policy(tags=frozenset({"table", "col", "td"})),
        "<table><col><td>x</td></table>",
        id="colgroup-omitted-keeps-col",
    ),
    pytest.param(
        "<table><thead><tr><td>x</td></tr></thead></table>",
        Policy(tags=frozenset({"table", "thead", "td"})),
        "&lt;tr&gt;&lt;/tr&gt;<table><thead><td>x</td></thead></table>",
        id="escaped-row-under-thead",
    ),
    pytest.param(
        "<table><tr><td>x</td></tr></table>",
        Policy(tags=frozenset({"table", "td"}), on_disallowed_tag=OnDisallowed.STRIP),
        "<table><td>x</td></table>",
        id="strip-keeps-cell",
    ),
    pytest.param(
        "<table><td>x</td></table>",
        Policy(tags=frozenset({"table", "td"}), on_disallowed_tag=OnDisallowed.REMOVE),
        "<table><td>x</td></table>",
        id="remove-keeps-cell",
    ),
    pytest.param(
        "<table><tbody><tr><td>x</td></tr></tbody></table>",
        Policy(tags=frozenset({"table", "tbody", "tr", "td"})),
        "<table><tbody><tr><td>x</td></tr></tbody></table>",
        id="allowed-structure-unchanged",
    ),
    pytest.param(
        "<select><option>a<option>b",
        Policy(tags=frozenset({"select", "option"})),
        "<select><option>a</option><option>b</option></select>",
        id="select-unchanged",
    ),
    pytest.param(
        "<table><td>x</td></tr></table>",
        Policy(tags=frozenset({"table", "td"}), on_disallowed_tag=OnDisallowed.REMOVE),
        "<table><td>x</td></table>",
        id="remove-stray-row-end",
    ),
    pytest.param(
        "<table><tr><td>x</td></tr></tbody></table>",
        Policy(tags=frozenset({"table", "tr", "td"}), on_disallowed_tag=OnDisallowed.REMOVE),
        "<table><tr><td>x</td></tr></table>",
        id="remove-row-group-end",
    ),
    pytest.param(
        "<table><col></colgroup></table>",
        Policy(tags=frozenset({"table", "col"}), on_disallowed_tag=OnDisallowed.REMOVE),
        "<table><col></table>",
        id="remove-colgroup-end",
    ),
    pytest.param(
        "<table><tr><td>1</td></tr></table>",
        Policy(tags=frozenset({"table", "tr", "td"})),
        "<table><tr><td>1</td></tr></table>",
        id="row-without-group-kept",
    ),
]


@pytest.mark.parametrize(("html", "policy", "expected"), _OMITTED_WRAPPER_CASES)
def test_omitted_implied_wrapper_is_not_written(html: str, policy: Policy, expected: str) -> None:
    # an implied tbody/tr/colgroup the policy omits is never written and removes no content, so the output names only
    # allowed tags, and sanitizing it again, from a string or from a parsed node, returns it unchanged
    once = sanitize(html, policy)
    assert once == expected
    assert sanitize(once, policy) == once
    assert sanitize_node(parse_fragment(html), policy).inner_html == expected
    assert sanitize_node(parse_fragment(once), policy).inner_html == once


def test_omitted_implied_wrapper_on_a_built_tree_is_not_written() -> None:
    # a built table has no parser-implied tbody, so the balancer wraps its cell and the wrapper is unwrapped afterwards
    policy = Policy(tags=frozenset({"table", "td"}))
    once = sanitize_node(E.table(E.td("x")), policy).html
    assert once == "<table><td>x</td></table>"
    assert sanitize_node(parse_fragment(once), policy).inner_html == once


@pytest.mark.parametrize(
    ("disposition", "expected"),
    [
        pytest.param(OnDisallowed.ESCAPE, "&lt;div&gt;<b>x</b>&lt;/div&gt;", id="escape"),
        pytest.param(OnDisallowed.STRIP, "<b>x</b>", id="strip"),
        pytest.param(OnDisallowed.REMOVE, "", id="remove"),
    ],
)
def test_dispositions(disposition: OnDisallowed, expected: str) -> None:
    assert sanitize("<div><b>x</b></div>", Policy(on_disallowed_tag=disposition)) == expected


@pytest.mark.parametrize(
    "disposition",
    [
        pytest.param(OnDisallowed.ESCAPE, id="escape"),
        pytest.param(OnDisallowed.STRIP, id="strip"),
        pytest.param(OnDisallowed.REMOVE, id="remove"),
    ],
)
def test_foreign_content_never_unwrapped(disposition: OnDisallowed) -> None:
    # an SVG <a> shares the name of an allowed HTML <a> but must not be treated as one
    out = sanitize("<svg><a href='http://x'>t</a></svg>", Policy(on_disallowed_tag=disposition))
    assert "<a href" not in out  # never a live HTML anchor


def test_allowlisted_foreign_element_is_kept() -> None:
    # an SVG/MathML element on the allowlist is kept, matching bleach and nh3
    assert sanitize("<svg>text</svg>", Policy(tags=frozenset({"svg"}))) == "<svg>text</svg>"


def test_allowlisted_foreign_subtree_keeps_html_integration_child() -> None:
    policy = Policy(tags=frozenset({"svg", "foreignObject", "p"}))
    out = sanitize("<svg><foreignObject><p>hi</p></foreignObject></svg>", policy)
    assert out == "<svg><foreignObject><p>hi</p></foreignObject></svg>"


def test_allowlisted_foreign_object_is_not_forged_by_non_ascii_name() -> None:
    # the name matches foreignObject only after truncation, so it is no integration point and must not be emitted as one
    policy = Policy(tags=frozenset({"svg", "foreignObject", "p"}))
    out = sanitize("<svg><forťignobject><p>x</p></forťignobject></svg>", policy)
    assert out == "<svg>&lt;forťignobject&gt;</svg><p>x</p>"


def test_allowlisted_foreign_script_is_still_escaped() -> None:
    # the unsafe-tag set neutralizes scripting in any namespace even when allowlisted
    out = sanitize("<svg><script>alert(1)</script></svg>", Policy(tags=frozenset({"svg", "script"})))
    assert "<script>" not in out


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("animate", id="animate"),
        pytest.param("animateColor", id="animate-color"),
        pytest.param("animateMotion", id="animate-motion"),
        pytest.param("animateTransform", id="animate-transform"),
        pytest.param("set", id="set"),
    ],
)
def test_svg_animation_is_blocked_by_an_allowlist(tag: str) -> None:
    policy = Policy(tags=frozenset({"svg", tag}), attributes={"*": frozenset({"*"})})
    assert f"<{tag}" not in sanitize(f'<svg><{tag} attributeName="xlink:href" to="javascript:x"></{tag}></svg>', policy)


def test_svg_animation_name_matching_is_case_adjusted() -> None:
    policy = Policy(tags=frozenset({"svg", "animate"}), attributes={"*": frozenset({"*"})})
    assert "<animate" not in sanitize(
        '<svg><ANIMATE ATTRIBUTENAME="xlink:href" TO="javascript:x"></ANIMATE></svg>', policy
    )


def test_html_element_named_animate_is_not_svg_animation() -> None:
    assert sanitize("<animate>text</animate>", Policy(tags=frozenset({"animate"}))) == "<animate>text</animate>"


def test_set_attributes_adds_absent_attributes() -> None:
    # set_attributes forces attributes onto kept elements even when the allowlist would not admit them
    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"href"})},
        set_attributes={"a": {"target": "_blank", "rel": "noopener"}},
    )
    out = sanitize('<a href="http://x">t</a>', policy)
    assert 'target="_blank"' in out
    assert 'rel="noopener"' in out


def test_set_attributes_overwrites_present_attribute() -> None:
    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"href", "target"})},
        set_attributes={"a": {"target": "_blank"}},
    )
    out = sanitize('<a href="http://x" target="_self">t</a>', policy)
    assert 'target="_blank"' in out
    assert "_self" not in out


def test_set_attributes_only_touches_named_tag() -> None:
    # a kept element whose tag is not in set_attributes is left alone
    policy = Policy(
        tags=frozenset({"a", "b"}), attributes={"a": frozenset({"href"})}, set_attributes={"a": {"rel": "x"}}
    )
    out = sanitize('<a href="http://x">t</a><b>y</b>', policy)
    assert out.count("rel=") == 1


def test_empty_set_attributes_rule_leaves_element_unchanged() -> None:
    policy = Policy(tags=frozenset({"a"}), set_attributes={"a": {}})
    assert sanitize("<a>x</a>", policy) == "<a>x</a>"


def test_set_attributes_skips_disallowed_elements() -> None:
    # a disallowed tag is escaped, so its set_attributes entry is never applied
    policy = Policy(tags=frozenset({"a"}), set_attributes={"script": {"rel": "x"}})
    assert "rel=" not in sanitize("<a>t</a><script>z</script>", policy)


@pytest.mark.parametrize(
    ("attribute", "value", "expected"),
    [
        pytest.param("href", "javascript:alert(1)", {}, id="url-scheme"),
        pytest.param("onclick", "alert(2)", {}, id="event-handler"),
        pytest.param("style", "color: url(javascript:alert(3))", {}, id="style"),
        pytest.param("srcset", "safe.png 1x, javascript:alert(4) 2x", {}, id="srcset"),
        pytest.param("title", "unsafe", {}, id="configured-value"),
        pytest.param("data-note", "{{secret}}", {"data-note": " "}, id="template-marker"),
        pytest.param("id", "location", {"id": "user-content-location"}, id="named-property"),
        pytest.param("x", "safe", {"x": "safe"}, id="safe-value"),
    ],
)
def test_set_attributes_pass_through_final_safety_checks(attribute: str, value: str, expected: dict[str, str]) -> None:
    policy = Policy(
        tags=frozenset({"a"}),
        attribute_values={"a": {"title": frozenset({"safe"})}},
        css_properties=frozenset({"color"}),
        strip_template_markers=True,
        isolate_named_props=True,
        set_attributes={"a": {attribute: value}},
    )
    element = parse_fragment(sanitize("<a>x</a>", policy)).find("a")
    assert isinstance(element, Element)
    assert dict(element.attrs) == expected


def test_set_attributes_canonicalizes_html_names_before_safety_checks() -> None:
    policy = Policy(
        tags=frozenset({"a"}),
        css_properties=frozenset({"color"}),
        set_attributes={
            "a": {
                "HREF": "javascript:alert(1)",
                "OnClick": "alert(2)",
                "STYLE": "color:url(javascript:alert(3))",
                "TITLE": "safe",
            }
        },
    )
    element = parse_fragment(sanitize("<a>x</a>", policy)).find("a")
    assert isinstance(element, Element)
    assert dict(element.attrs) == {"title": "safe"}


def test_set_attributes_preserves_foreign_attribute_case() -> None:
    policy = Policy(tags=frozenset({"svg"}), set_attributes={"svg": {"viewBox": "0 0 10 10"}})
    assert sanitize("<svg></svg>", policy) == '<svg viewBox="0 0 10 10"></svg>'


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        pytest.param('REL="x" title="t"', 'title="t" rel="noopener"', id="variant-without-exact-dropped"),
        pytest.param('rel="a" REL="b"', 'rel="noopener" REL="b"', id="variant-after-exact-kept"),
        pytest.param('REL="b" rel="a"', 'rel="noopener"', id="variant-before-exact-dropped"),
        pytest.param('REL="b" rel="a" Rel="c"', 'rel="noopener" Rel="c"', id="variants-around-exact"),
        pytest.param('data-id="1" REL="x"', 'data-id="1" rel="noopener"', id="non-letter-names-kept"),
    ],
)
def test_set_attributes_drops_case_variants_ahead_of_the_exact_name(attributes: str, expected: str) -> None:
    # an XML element keeps its names' case, so REL is a variant of the forced rel; only the variants written before
    # the exact rel are dropped, as a scan for each forced name drops them
    policy = Policy(
        tags=frozenset({"r", "a"}),
        attributes={"a": frozenset({"data-id", "rel", "REL", "Rel", "title"})},
        set_attributes={"a": {"rel": "noopener"}},
    )
    root = parse_xml(f"<r><a {attributes}/></r>").root
    assert root is not None
    assert sanitize_node(root, policy).html == f"<r><a {expected}></a></r>"


def test_set_attributes_forcing_many_names_is_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda count: partial(sanitize, "<a>t</a>", _forcing_policy(count)), (2000, 8000))


def _forcing_policy(count: int) -> Policy:
    return Policy(tags=frozenset({"a"}), set_attributes={"a": {f"data-{index}": "1" for index in range(count)}})


def test_set_attributes_over_many_case_variants_is_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_variants_under_forced_names, (2000, 8000))


def _variants_under_forced_names(count: int) -> Callable[[], object]:
    names = [f"DATA-{index}" for index in range(count)]
    policy = Policy(
        tags=frozenset({"r", "a"}),
        attributes={"a": frozenset(names)},
        set_attributes={"a": {f"data-{index}": "1" for index in range(count)}},
    )
    attributes = " ".join(f'{name}="1"' for name in names)
    root = parse_xml(f"<r><a {attributes}/></r>").root
    assert root is not None
    return partial(sanitize_node, root, policy)


def test_set_attributes_pass_through_media_host_check() -> None:
    policy = Policy(
        tags=frozenset({"p", "video"}),
        media_hosts=frozenset({"media.example"}),
        set_attributes={
            "p": {"title": "text"},
            "video": {"alt": "clip", "src": "https://attacker.example/movie.mp4", "title": "movie"},
        },
    )
    root = parse_fragment(sanitize("<p></p><video></video>", policy))
    paragraph = root.find("p")
    video = root.find("video")
    assert isinstance(paragraph, Element)
    assert isinstance(video, Element)
    assert dict(paragraph.attrs) == {"title": "text"}
    assert dict(video.attrs) == {"alt": "clip", "title": "movie"}


def test_final_safety_pass_keeps_non_event_o_attribute() -> None:
    policy = Policy(tags=frozenset({"details"}), set_attributes={"details": {"open": ""}})
    assert sanitize("<details>x</details>", policy) == '<details open="">x</details>'


def test_final_safety_pass_keeps_safe_style() -> None:
    policy = Policy(
        tags=frozenset({"p"}),
        css_properties=frozenset({"color"}),
        set_attributes={"p": {"style": "color: red"}},
    )
    assert sanitize("<p>x</p>", policy) == '<p style="color: red">x</p>'


def test_script_text_leaks_without_remove_with_content() -> None:
    # baseline: under the default ESCAPE mode a disallowed <script> is escaped, so its text stays visible
    out = sanitize("<b>ok</b><script>alert(1)</script>", Policy(tags=frozenset({"b"})))
    assert "alert(1)" in out


def test_remove_with_content_deletes_disallowed_subtree() -> None:
    # naming the tag in remove_with_content drops the tag and its whole subtree, so the text never leaks
    policy = Policy(tags=frozenset({"b"}), remove_with_content=frozenset({"script", "style"}))
    assert sanitize("<b>ok</b><script>alert(1)</script><style>x{}</style>", policy) == "<b>ok</b>"


def test_remove_with_content_does_not_drop_allowed_tags() -> None:
    # an allowlisted tag is kept even when it also appears in remove_with_content
    policy = Policy(tags=frozenset({"b"}), remove_with_content=frozenset({"b"}))
    assert sanitize("<b>kept</b>", policy) == "<b>kept</b>"


@pytest.mark.parametrize("size", [1, 300, 1_000, 3_000])
@pytest.mark.parametrize("clones", [1, 2, 8, 64])
def test_sanitize_kept_link_keeps_every_attribute(size: int, clones: int) -> None:
    # the tree builder reopens the link in every block, and a clone the output cannot fund is left out whole, so an
    # <a href> that survives keeps the title its source has
    policy = Policy(tags=frozenset({"a", "p"}), attributes={"*": frozenset({"href", "title"})})
    links = parse(sanitize(f"<p><a href={'u' * size} title=t>x{'<p>y' * clones}", policy)).select("a")
    kept = [link for link in links if "href" in link.attrs]
    assert len(kept) >= 1
    assert all(set(link.attrs) == {"href", "title"} for link in kept)


def test_remove_with_content_leaves_other_disallowed_tags_to_the_mode() -> None:
    # a disallowed tag that is not in the set still follows on_disallowed (escaped here)
    policy = Policy(tags=frozenset({"b"}), remove_with_content=frozenset({"script"}))
    assert "&lt;unknown&gt;" in sanitize("<b>ok</b><unknown>x</unknown>", policy)


@pytest.mark.parametrize(
    "mode",
    [
        pytest.param(OnDisallowed.ESCAPE, id="escape"),
        pytest.param(OnDisallowed.STRIP, id="strip"),
        pytest.param(OnDisallowed.REMOVE, id="remove"),
    ],
)
def test_remove_with_content_overrides_every_disposition(mode: OnDisallowed) -> None:
    # content removal happens before the escape/strip/remove dispatch, so it wins in every mode
    policy = Policy(tags=frozenset({"b"}), on_disallowed_tag=mode, remove_with_content=frozenset({"script"}))
    out = sanitize("<b>ok</b><script>alert(1)</script>", policy)
    assert "alert(1)" not in out
    assert "<b>ok</b>" in out


def test_style_dropped_when_not_allowed() -> None:
    # style is not in the default allowed attributes, so it is dropped without CSS scrubbing
    assert sanitize('<a href="http://x" style="color: red">t</a>') == '<a href="http://x">t</a>'


@pytest.mark.parametrize(
    "style",
    [
        pytest.param("position: fixed", id="drop-disallowed"),
        pytest.param("no-colon-declaration", id="declaration-without-colon"),
        pytest.param("", id="empty-value"),
        pytest.param("position: fixed; z-index: 9", id="all-dropped-removes-attribute"),
        pytest.param("é: red", id="non-ascii-property-name"),
        pytest.param("color: <!--url(q';z-index:1; width: 1px", id="cdo-then-unclosed-bad-url"),
        pytest.param("color: U+7furl(q'); width: 1px", id="unicode-range-then-bad-url"),
    ],
)
def test_style_scrubbing_drops_the_attribute(style: str) -> None:
    out = sanitize(f'<p style="{style}">x</p>', _style_policy())
    assert "style=" not in out


def _style_policy(
    *,
    css_properties: frozenset[str] = DEFAULT_CSS_PROPERTIES,
    attribute_filter: Callable[[str, str, str], str | None] | None = None,
) -> Policy:
    # A policy that allows <p style="...">, for exercising CSS scrubbing.
    return Policy(
        tags=frozenset({"p"}),
        attributes={"p": frozenset({"style"})},
        css_properties=css_properties,
        attribute_filter=attribute_filter,
    )


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        pytest.param("color: red", 'style="color: red"', id="keep-allowed"),
        pytest.param("COLOR: red", 'style="COLOR: red"', id="uppercase-name"),
        pytest.param("color: red; width: 5px", 'style="color: red; width: 5px"', id="two-kept-joined"),
        pytest.param("color: red; position: fixed", 'style="color: red"', id="keep-one-drop-one"),
        pytest.param("  color : red  ", 'style="color : red"', id="surrounding-whitespace-trimmed"),
        pytest.param("color: red; /* ; : x */ width: 1px", 'style="color: red', id="comment-holds-separators"),
        pytest.param("font-family: 'a;b:c'; color: red", "font-family: 'a;b:c'", id="string-holds-separators"),
        pytest.param("font-family: 'a\\'b'; color: red", "color: red", id="string-escaped-quote"),
        pytest.param("cursor: url(a;b:c); color: red", "cursor: url(a;b:c)", id="url-holds-separators"),
        pytest.param("cursor: url((nested)); color: red", "color: red", id="nested-parens"),
        pytest.param("color: red)", 'style="color: red)"', id="stray-close-paren"),
        pytest.param("color:", 'style="color:"', id="empty-value"),
        pytest.param("color: a:b", 'style="color: a:b"', id="value-has-second-colon"),
        pytest.param(": red; color: blue", 'style="color: blue"', id="empty-property-name"),
        pytest.param(";;; color: red ;;;", 'style="color: red"', id="extra-semicolons"),
        pytest.param(f"{'a' * 70}: red; color: blue", 'style="color: blue"', id="property-name-too-long"),
        # outside a string a CSS escape joins the next code point to an identifier, so it opens no string and ends no
        # declaration; the declarations a browser applies after it are scrubbed like any other
        pytest.param("color:red\\';position:fixed", 'style="color:red\\\'"', id="escaped-single-quote"),
        pytest.param("color:red\\;position:fixed", 'style="color:red\\;position:fixed"', id="escaped-semicolon"),
        pytest.param("color:blue\\ ; width:1px", 'style="color:blue\\ ; width:1px"', id="escaped-trailing-space"),
        pytest.param("color:blue\\\\ ; width:1px", 'style="color:blue\\\\; width:1px"', id="escaped-backslash-trimmed"),
        # a newline ends a string as a bad string, which invalidates its declaration and leaves the separators after it
        # live, so the declarations a browser applies there are scrubbed like any other
        pytest.param("color: red; font-family: 'x&#10;; position: fixed", 'style="color: red"', id="bad-string-lf"),
        pytest.param("color: red; font-family: 'x&#12;; position: fixed", 'style="color: red"', id="bad-string-ff"),
        pytest.param("color: red; font-family: 'x&#13;; position: fixed", 'style="color: red"', id="bad-string-cr"),
        pytest.param(
            "font-family: 'x\\&#10;; y'; color: red",
            "font-family: 'x\\\n; y'; color: red",
            id="string-line-continuation",
        ),
        pytest.param(
            "font-family: 'x\\&#13;&#10;; y'; color: red",
            "font-family: 'x\\&#13;\n; y'; color: red",
            id="string-crlf-continuation",
        ),
        pytest.param(
            "font-family: 'x\\41&#10;; y'; color: red",
            "font-family: 'x\\41\n; y'; color: red",
            id="string-hex-escape-consumes-newline",
        ),
        # an unquoted url() is one token whose body holds no comments or strings, so a `/*` or a quote in it hides no
        # separator
        pytest.param("cursor: url(x/*); position: fixed; */)", 'style="cursor: url(x/*)"', id="url-comment-opener"),
        pytest.param(
            "cursor: u\\72 l(x/*); position: fixed; */)", 'style="cursor: u\\72 l(x/*)"', id="url-escaped-name"
        ),
        pytest.param(
            "cursor: URL( x/*); position: fixed; */)", 'style="cursor: URL( x/*)"', id="url-upper-leading-space"
        ),
        pytest.param("cursor: url(x'y); color: red", 'style="color: red"', id="bad-url-quote"),
        pytest.param("cursor: url(x(y); color: red", 'style="color: red"', id="bad-url-paren"),
        pytest.param("cursor: url(x'\\);position:fixed); color: red", 'style="color: red"', id="bad-url-escaped-paren"),
        pytest.param(
            "cursor: url(x\\);y); color: red", 'style="cursor: url(x\\);y); color: red"', id="url-escaped-paren"
        ),
        pytest.param("cursor: url( 'a)b;color:red'); width: 1px", 'style="width: 1px"', id="url-quoted-is-function"),
        pytest.param(
            "cursor: urls(/*);color:red;*/); width: 1px",
            'style="cursor: urls(/*);color:red;*/); width: 1px"',
            id="longer-name-is-function",
        ),
        # `<!--` is one token, so the name after it starts afresh and a `url(` there is a url token
        pytest.param("font-family: <!--url(javascript:q); width: 1px", 'style="width: 1px"', id="cdo-then-url-scheme"),
        pytest.param("color: <!--a; width: <!-", 'style="color: &lt;!--a; width: &lt;!-"', id="cdo-then-name"),
        pytest.param("color: \\\\<!--url(javascript:q); width: 1px", 'style="width: 1px"', id="escaped-backslash-cdo"),
        pytest.param("color: <!--u+eurl(q');top:0;r:'); width: 1px", 'style="width: 1px"', id="cdo-then-unicode-range"),
        pytest.param("color: <!--expression(q); width: 1px", 'style="width: 1px"', id="cdo-then-expression"),
        pytest.param(
            "--a(1); width: a!--b(2) var(--c) -e(3) d+1 u+",
            'style="width: a!--b(2) var(--c) -e(3) d+1 u+"',
            id="dashed-names-without-cdo",
        ),
        # an escaped `<` joins the name before it, so the `<!--` after it is no CDO
        pytest.param(
            "color: a\\<!--url(q/*); width: '*/);top:0;r:'",
            'style="color: a\\&lt;!--url(q/*); width: \'*/)"',
            id="escaped-less-than-is-no-cdo",
        ),
        # a hash or an at-keyword takes the whole name, so the `(` after it opens a block whose comments count
        pytest.param(
            "color: #url(q/*); width: '*/);top:0;r:'",
            'style="color: #url(q/*); width: \'*/)"',
            id="hash-named-url-is-no-url",
        ),
        pytest.param(
            "color: @url(q/*); width: '*/);top:0;r:'",
            'style="color: @url(q/*); width: \'*/)"',
            id="at-keyword-named-url-is-no-url",
        ),
        pytest.param(
            "color: #u\\72l(q/*); width: '*/);top:0;r:'",
            'style="color: #u\\72l(q/*); width: \'*/)"',
            id="hash-escaped-name-is-no-url",
        ),
        # a legacy unicode-range token is dropped with its declaration, since tokenizers disagree on where it ends
        pytest.param("color: u+?url(javascript:x); width: 1px", 'style="width: 1px"', id="unicode-range-wildcard"),
        pytest.param("color: U+26; width: 1px", 'style="width: 1px"', id="unicode-range-drops-declaration"),
        pytest.param("color: au+e; width: U+g", 'style="color: au+e; width: U+g"', id="not-a-unicode-range"),
        pytest.param(
            "color: #U+26; width: @u+1", 'style="color: #U+26; width: @u+1"', id="sign-name-is-no-unicode-range"
        ),
        # a url token's body holds no comment, so a `/*` in it hides nothing after the token
        pytest.param(
            "cursor: url(q/*) url(javascript:r) /* */; width: 1px", 'style="width: 1px"', id="url-body-comment"
        ),
        pytest.param(
            "cursor: url(q/*) url(javascript:r); width: 1px", 'style="width: 1px"', id="url-body-open-comment"
        ),
        pytest.param(
            "cursor: url(q/*) url(s) /* */; width: 1px",
            'style="cursor: url(q/*) url(s) /* */; width: 1px"',
            id="url-body-comment-safe-urls",
        ),
        # a sign no name follows is a delimiter, so the `url(` after it is a url token
        pytest.param("cursor: # url(q/*); position: fixed; */)", 'style="cursor: # url(q/*)"', id="lone-hash-then-url"),
        pytest.param("color: red; width: 1px @", 'style="color: red; width: 1px @"', id="lone-at-sign-at-end"),
    ],
)
def test_style_scrubbing_keeps_the_declarations(style: str, expected: str) -> None:
    out = sanitize(f'<p style="{style}">x</p>', _style_policy())
    assert expected in out


def test_style_block_tail_stays_dead_when_minified() -> None:
    # the scrubber keeps `color:navy{}top:0` as one color declaration, which no browser applies; the CSS minifier reads
    # the value the same way, so minifying what the scrubber kept sets no top declaration free
    kept: Final[str] = sanitize('<p style="color:navy{}top:0;width:1px">x</p>', _style_policy())
    assert kept == '<p style="color:navy{}top:0; width:1px">x</p>'
    assert minify(kept, Minify(minify_css=CSSMinify())) == "<p style=color:navy{};width:1px>x"


def test_style_escaped_double_quote_opens_no_string() -> None:
    out = sanitize('<p style="color:red\\&quot;;position:fixed;top:0">x</p>', _style_policy())
    assert out == '<p style="color:red\\&quot;">x</p>'


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<p style="color: red; font-family: \'unterminated">x</p>', id="string"),
        pytest.param('<p style="color: red; width: 1px /* unterminated">x</p>', id="comment"),
    ],
)
def test_style_unterminated_token_is_safe(source: str) -> None:
    out = sanitize(source, _style_policy())
    assert "color: red" in out
    assert sanitize(out, _style_policy()) == out


def test_style_empty_property_set_drops_all_css() -> None:
    out = sanitize('<p style="color: red">x</p>', _style_policy(css_properties=frozenset()))
    assert "style=" not in out


def test_style_scrubbed_before_attribute_filter_sees_it() -> None:
    seen: list[str] = []

    def record(_tag: str, name: str, value: str) -> str:
        seen.append(f"{name}={value}")
        return value

    sanitize('<p style="color: red; position: fixed">x</p>', _style_policy(attribute_filter=record))
    assert seen == ["style=color: red"]  # the filter sees the already-scrubbed value


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<p style="color: red /* a*b */">x</p>', id="interior-asterisk"),
        pytest.param('<p style="color: red /* x *">x</p>', id="unterminated-final-asterisk"),
    ],
)
def test_style_comment_asterisk_does_not_end_declaration(source: str) -> None:
    assert "color: red" in sanitize(source, _style_policy())


def test_style_slash_not_starting_a_comment() -> None:
    # a '/' not followed by '*' is an ordinary character, including one at the very end
    assert "color: 1/2" in sanitize('<p style="color: 1/2">x</p>', _style_policy())
    assert "color: red/" in sanitize('<p style="color: red/">x</p>', _style_policy())


def test_style_double_quoted_css_string() -> None:
    # a double-quoted CSS string (in a single-quoted attribute) holds separators safely
    out = sanitize("<p style='font-family: \"a;b:c\"; color: red'>x</p>", _style_policy())
    assert "color: red" in out


@pytest.mark.parametrize(
    ("style", "kept"),
    [
        pytest.param("width: expression(alert(1))", False, id="expression"),
        pytest.param("width: EXPRESSION(alert(1))", False, id="expression-uppercase"),
        pytest.param("width: expression (alert(1))", False, id="expression-space-before-paren"),
        pytest.param("color: url(javascript:alert(1))", False, id="url-javascript"),
        pytest.param("color: image-set('javascript:x' 1x)", False, id="image-string"),
        pytest.param("color: -WEBKIT-IMAGE-SET(url(x), 'javascript:x' 2x)", False, id="webkit-image-string"),
        pytest.param(r"color: image-\73 et('java\73 c\72 ipt:x')", False, id="escaped-image-string"),
        pytest.param("color: image-set('x' type('javascript:x'))", True, id="image-type"),
        pytest.param("color: image-set(image-set('x'))", False, id="nested-image-set"),
        pytest.param("color: image-set('x') 'javascript:x'", True, id="string-after-image-set"),
        pytest.param("color: image-set", True, id="image-set-name"),
        pytest.param("color: image-set x", True, id="image-set-not-function"),
        pytest.param("color: var(--foreground-tone)", True, id="seventeen-character-name"),
        pytest.param("color: var(--foreground-color)", True, id="longer-than-function-name"),
        pytest.param("color: url('javascript:alert(1)')", False, id="url-javascript-single-quote"),
        pytest.param("color: url( javascript:x )", False, id="url-javascript-spaced"),
        pytest.param("color: url/* c */(javascript:x)", False, id="url-comment-before-paren"),
        pytest.param("color: url(http://x/a.png)", True, id="url-http-allowed"),
        pytest.param("color: url(http://x y)", False, id="url-unquoted-whitespace"),
        pytest.param("color: url/* c */(http://x)", True, id="url-comment-then-allowed"),
        pytest.param("color: url(/rel.png)", True, id="url-relative-allowed"),
        pytest.param("color: url()", True, id="url-empty"),
        pytest.param("color: expression", True, id="expression-bare-ident"),
        pytest.param("color: expression z", True, id="expression-ident-then-word"),
        pytest.param("color: url", True, id="url-bare-ident"),
        pytest.param("color: url z", True, id="url-ident-then-word"),
        pytest.param("color: ur", True, id="url-prefix-truncated"),
        pytest.param("cursor: curl(x)", True, id="url-mid-identifier"),
        pytest.param("color: url/x", True, id="url-slash-not-comment"),
        pytest.param("color: url/", True, id="url-trailing-slash"),
        pytest.param("color: url(", False, id="url-open-paren-at-end"),
        pytest.param("color: url(http://x", False, id="url-unterminated"),
        pytest.param("color: url/* unterminated", True, id="url-unterminated-comment"),
        pytest.param("color: url/* x*", True, id="url-comment-trailing-asterisk"),
        pytest.param("color: url/* a*b */(http://x)", True, id="url-comment-lone-asterisk-then-allowed"),
        pytest.param("color: a-b_1c", True, id="value-identifier-punctuation"),
        pytest.param("cursor: identifierlong(javascript:alert(1))", True, id="long-identifier"),
        pytest.param("cursor: url(#fragment)", True, id="fragment-url"),
        pytest.param("cursor: url(java\u200bscript:alert(1))", False, id="ignorable-format-character"),
        pytest.param("cursor: url(:relative)", True, id="colon-before-scheme"),
        pytest.param("cursor: url(h1:opaque)", False, id="scheme-with-digit"),
        pytest.param(f"cursor: url({'h' * 41}:opaque)", False, id="overlong-scheme"),
        pytest.param("cursor: url(https://example.com/(x)", False, id="open-paren-in-unquoted-url"),
        pytest.param("cursor: url(https://example.com/'x)", False, id="single-quote-in-unquoted-url"),
        pytest.param("cursor: url(https://example.com/\x7fx)", False, id="delete-in-unquoted-url"),
        pytest.param("cursor: url(https://example.com/\x01x)", False, id="control-in-unquoted-url"),
        pytest.param("cursor: url('https://example.com/\fpath')", False, id="form-feed-in-quoted-url"),
    ],
)
def test_style_value_rejects_expression_and_bad_url_scheme(style: str, kept: bool) -> None:  # ruff:ignore[boolean-annotated-positional-parameter]  # the parametrized flag selects the expected outcome
    # a kept property still has its value scrubbed: expression() and url(disallowed-scheme) drop the whole declaration
    out = sanitize(f'<p style="{style}">x</p>', _style_policy())
    assert ("style=" in out) is kept


def test_image_set_obeys_custom_scheme_policy() -> None:
    policy = Policy(
        tags=frozenset({"p"}),
        attributes={"p": frozenset({"style"})},
        css_properties=frozenset({"background-image"}),
        url_schemes=frozenset({"cid"}),
        allow_relative_urls=False,
    )
    html = """<p style='background-image:image-set("cid:x" 1x, "https://example.org/img" 2x)'>x</p>"""
    assert sanitize(html, policy) == "<p>x</p>"


@pytest.mark.parametrize(
    ("style", "kept"),
    [
        pytest.param(r"cursor: u\72l(javascript:alert(1))", False, id="escaped-function-hex"),
        pytest.param(r"cursor: u\72 l(javascript:alert(1))", False, id="escaped-function-hex-terminator"),
        pytest.param(r"cursor: u\rl(javascript:alert(1))", False, id="escaped-function-simple"),
        pytest.param(r"cursor: U\000052L(JaVaScRiPt:alert(1))", False, id="escaped-function-mixed-case"),
        pytest.param(r"cursor: url(jav\61script:alert(1))", False, id="escaped-scheme"),
        pytest.param(r'cursor: u\72l("jav\61script:alert(1)")', False, id="escaped-quoted-url"),
        pytest.param("cursor: u\\\nrl(javascript:alert(1))", False, id="escaped-newline"),
        pytest.param("cursor: \\", False, id="trailing-escape"),
        pytest.param(r"width: expr\65ssion(alert(1))", False, id="escaped-expression"),
        pytest.param(r"cursor: url(https://example.com/a), u\72l(jav\61script:alert(1))", False, id="multiple-urls"),
        pytest.param(r"cursor: url(jav\110000-script:x)", False, id="invalid-code-point-hides-scheme"),
        pytest.param(r"cursor: url(jav\0 -script:x)", False, id="null-escape-hides-scheme"),
        pytest.param(r"cursor: url(jav\d800 -script:x)", False, id="surrogate-escape-hides-scheme"),
        pytest.param(r"cursor: url(jav\1f642 -script:x)", False, id="non-bmp-code-point-hides-scheme"),
        pytest.param(r"cursor: abcdefghijk\0000612", True, id="six-digit-escape-before-hex"),
        pytest.param("cursor: url(jav\\\nascript:alert(1))", False, id="escaped-newline-in-url"),
        pytest.param(r'cursor: url("https://example.com" trailing)', False, id="garbage-after-quoted-url"),
        pytest.param(r'cursor: url("https://example.com)', False, id="unterminated-quoted-url"),
        pytest.param('cursor: url("https://example.com\npath")', False, id="newline-in-quoted-url"),
        pytest.param(r'cursor: url(https://example.com/"x)', False, id="quote-in-unquoted-url"),
    ],
)
def test_style_value_decodes_css_escapes(style: str, *, kept: bool) -> None:
    assert ("style=" in sanitize(f"<p style='{style}'>x</p>", _style_policy())) is kept


@pytest.mark.parametrize(
    "prefix_length",
    [pytest.param(40, id="inline-buffer"), pytest.param(96, id="grown-buffer")],
)
def test_style_url_scheme_lookup_does_not_truncate_long_names(prefix_length: int) -> None:
    allowed_prefix = "h" * prefix_length
    policy = Policy(
        tags=frozenset({"p"}),
        attributes={"p": frozenset({"style"})},
        css_properties=frozenset({"cursor"}),
        url_schemes=frozenset({allowed_prefix}),
    )
    assert "style=" not in sanitize(f'<p style="cursor: url({allowed_prefix}h:opaque)">x</p>', policy)


@pytest.mark.parametrize(
    ("style", "kept"),
    [
        pytest.param("content: 'a\\\rb'", True, id="carriage-return"),
        pytest.param("content: 'a\\\r\nb'", True, id="crlf"),
        pytest.param("content: 'a\\\r", True, id="carriage-return-at-end"),
        pytest.param("content: 'a\\", False, id="trailing-string-escape"),
        pytest.param("content: 'a\\zb'", True, id="simple-string-escape"),
        pytest.param("content: \\61", True, id="hex-escape-at-end"),
        pytest.param("content: \\61\r", True, id="hex-escape-carriage-return-at-end"),
        pytest.param("content: \\61\rblue", True, id="hex-escape-carriage-return-terminator"),
        pytest.param("content: \\61\r\nblue", True, id="hex-escape-crlf-terminator"),
    ],
)
def test_set_style_scanner_handles_escape_boundaries(style: str, *, kept: bool) -> None:
    policy = Policy(
        tags=frozenset({"p"}),
        css_properties=frozenset({"content", "cursor"}),
        set_attributes={"p": {"style": style}},
    )
    assert ("style=" in sanitize("<p>x</p>", policy)) is kept


@pytest.mark.parametrize(
    "style",
    [
        pytest.param("behavior: url(#x)", id="behavior"),
        pytest.param("BEHAVIOR: url(#x)", id="behavior-case"),
        pytest.param(r"beha\76ior: url(#x)", id="behavior-escape"),
        pytest.param("beha\\\nvior: url(#x)", id="invalid-property-escape"),
        pytest.param("-moz-binding: url(#x)", id="moz-binding"),
        pytest.param(r"-moz-b\69nding: url(#x)", id="moz-binding-escape"),
    ],
)
def test_legacy_executable_css_properties_cannot_be_allowlisted(style: str) -> None:
    policy = _style_policy(
        css_properties=frozenset({"behavior", "BEHAVIOR", r"beha\76ior", "-moz-binding", r"-moz-b\69nding"})
    )
    assert "style=" not in sanitize(f'<p style="{style}">x</p>', policy)


@pytest.mark.parametrize(
    "style",
    [
        pytest.param("content: 'url(javascript:alert(1))'", id="string"),
        pytest.param("color: /* url(javascript:alert(1)) */ red", id="comment"),
        pytest.param(r"cursor: safe\ url(javascript:alert(1))", id="escaped-identifier-space"),
        pytest.param("cursor: urlish(javascript:alert(1))", id="longer-identifier"),
    ],
)
def test_css_safety_scanner_ignores_inert_tokens(style: str) -> None:
    policy = _style_policy(css_properties=frozenset({"color", "content", "cursor"}))
    assert "style=" in sanitize(f'<p style="{style}">x</p>', policy)


def test_css_safety_scanner_keeps_url_text_inside_non_ascii_identifier() -> None:
    policy = _style_policy(css_properties=frozenset({"cursor"}))
    assert 'style="cursor: \u00e9url(javascript:alert(1))"' in sanitize(
        '<p style="cursor: \u00e9url(javascript:alert(1))">x</p>', policy
    )


def test_style_double_quoted_url_scheme_is_stripped() -> None:
    # a double-quoted url() (in a single-quoted attribute) cannot smuggle a disallowed scheme past the value scan
    assert "style=" not in sanitize("""<p style='color: url("javascript:x")'>y</p>""", _style_policy())


@pytest.mark.parametrize(
    "style",
    [
        pytest.param("color: red", id="value-fails-every-pattern"),
        pytest.param("width: 5px", id="property-not-listed-dropped"),
        pytest.param("color:", id="empty-value-no-pattern-matches"),
    ],
)
def test_allowed_styles_drops_the_attribute(style: str) -> None:
    out = sanitize(
        f'<p style="{style}">x</p>',
        _allowed_styles_policy({
            "*": {"color": [r"^#[0-9a-f]{3,6}$", r"^rgb\("], "text-align": [r"^left$|^right$|^center$"]}
        }),
    )
    assert "style=" not in out


def _allowed_styles_policy(
    allowed_styles: Mapping[str, Mapping[str, Sequence[str | re.Pattern[str]]]],
    *,
    css_properties: frozenset[str] = frozenset({"color", "text-align", "width"}),
) -> Policy:
    # A <p style> / <span style> policy carrying a per-property value allowlist for exercising allowed_styles.
    return Policy(
        tags=frozenset({"p", "span"}),
        attributes={"*": frozenset({"style"})},
        css_properties=css_properties,
        allowed_styles=allowed_styles,
    )


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        pytest.param("color: #fff", 'style="color: #fff"', id="value-matches-pattern"),
        pytest.param("text-align: center", 'style="text-align: center"', id="second-property-matches"),
        pytest.param("color: #fff; width: 5px", 'style="color: #fff"', id="listed-kept-unlisted-dropped"),
        pytest.param("color: rgb(1,2,3)", 'style="color: rgb(1,2,3)"', id="second-pattern-of-a-property"),
    ],
)
def test_allowed_styles_keeps_the_declarations(style: str, expected: str) -> None:
    out = sanitize(
        f'<p style="{style}">x</p>',
        _allowed_styles_policy({
            "*": {"color": [r"^#[0-9a-f]{3,6}$", r"^rgb\("], "text-align": [r"^left$|^right$|^center$"]}
        }),
    )
    assert expected in out


def test_allowed_styles_wildcard_applies_to_every_tag() -> None:
    # the "*" tag key matches any element, so a <span> is narrowed the same as a <p>
    policy = _allowed_styles_policy({"*": {"color": [r"^blue$"]}})
    assert sanitize('<span style="color: blue">x</span>', policy) == '<span style="color: blue">x</span>'
    assert "style=" not in sanitize('<span style="color: green">x</span>', policy)


def test_allowed_styles_tag_specific_leaves_other_tags_to_name_allowlist() -> None:
    # a rule keyed only by "span" narrows <span>; a <p> keeps the css_properties baseline (no value narrowing)
    policy = _allowed_styles_policy({"span": {"color": [r"^blue$"]}})
    assert "style=" not in sanitize('<span style="color: red; width: 5px">x</span>', policy)
    assert sanitize('<p style="color: red; width: 5px">x</p>', policy) == '<p style="color: red; width: 5px">x</p>'


def test_allowed_styles_merges_tag_and_wildcard() -> None:
    # a property listed by the tag and by "*" unions both pattern lists; distinct properties from each both apply
    policy = _allowed_styles_policy({
        "p": {"color": [r"^red$"]},
        "*": {"color": [r"^blue$"], "text-align": [r"^left$"]},
    })
    assert sanitize('<p style="color: red">x</p>', policy) == '<p style="color: red">x</p>'
    assert sanitize('<p style="color: blue">x</p>', policy) == '<p style="color: blue">x</p>'
    assert sanitize('<p style="text-align: left">x</p>', policy) == '<p style="text-align: left">x</p>'
    assert "style=" not in sanitize('<p style="color: green">x</p>', policy)


_TEST_ALLOWED_STYLES_ACCEPTS_PRECOMPILED_PATTERNS_PATTERN: Final[re.Pattern[str]] = re.compile(r"^teal$")


def test_allowed_styles_accepts_precompiled_patterns() -> None:
    policy = _allowed_styles_policy({"*": {"color": [_TEST_ALLOWED_STYLES_ACCEPTS_PRECOMPILED_PATTERNS_PATTERN]}})
    assert sanitize('<p style="color: teal">x</p>', policy) == '<p style="color: teal">x</p>'


def test_allowed_styles_patterns_search_unanchored() -> None:
    # a pattern is applied with re.search, so an unanchored one matches anywhere in the value, like sanitize-html
    policy = _allowed_styles_policy({"*": {"color": [r"e"]}})
    assert sanitize('<p style="color: red">x</p>', policy) == '<p style="color: red">x</p>'


def test_allowed_styles_still_requires_the_name_allowlist() -> None:
    # allowed_styles narrows on top of css_properties; a property it lists but css_properties omits stays dropped
    policy = _allowed_styles_policy({"*": {"color": [r"^red$"]}}, css_properties=frozenset({"width"}))
    assert "style=" not in sanitize('<p style="color: red">x</p>', policy)


@pytest.mark.parametrize(
    "style",
    [
        pytest.param("color: expression(alert(1))", id="expression"),
        pytest.param("color: url(javascript:alert(1))", id="javascript-url"),
    ],
)
def test_allowed_styles_cannot_admit_dangerous_values(style: str) -> None:
    # the safety baseline runs before the value patterns, so a permissive pattern cannot re-admit dangerous CSS
    policy = _allowed_styles_policy({"*": {"color": [r".*"]}})
    assert "style=" not in sanitize(f'<p style="{style}">x</p>', policy)


def test_allowed_styles_empty_is_a_noop() -> None:
    # the default empty mapping leaves css_properties as the only style filter
    policy = _allowed_styles_policy({})
    assert sanitize('<p style="color: red; width: 5px">x</p>', policy) == '<p style="color: red; width: 5px">x</p>'


@pytest.mark.parametrize(
    ("css", "expected_body"),
    [
        pytest.param("p{color:red;position:fixed}", "p{color:red;}", id="keep-one-drop-one"),
        pytest.param("p{position:fixed}", "p{}", id="drop-all-keeps-empty-rule"),
        pytest.param("a{color:red}b{width:5px}", "a{color:red;}b{width:5px;}", id="two-rules"),
        pytest.param("@media screen{p{color:red;position:fixed}}", "@media screen{p{color:red;}}", id="nested-at-rule"),
        pytest.param('@import "evil";p{color:red}', "p{color:red;}", id="at-statement-dropped"),
        pytest.param('@import "x.css" all,[{}', "", id="import-open-bracket"),
        pytest.param('@import "x.css" all,(]{}', "", id="mismatched-paren"),
        pytest.param('@import "x.css" all,[){}', "", id="mismatched-bracket"),
        pytest.param('@import "x.css" all,([)]{}', "", id="crossed-brackets"),
        pytest.param("a:is([href]){color:red}", "a:is([href]){color:red;}", id="nested-brackets"),
        pytest.param("u+a{(]}p{color:red}", "", id="skip-unclosed-paren"),
        pytest.param("p[{}]{color:red}", "", id="braces-inside-brackets"),
        pytest.param("u+a{[}]p{color:red}}b{color:red}", "b{color:red;}", id="skip-brackets-in-dropped-block"),
        pytest.param("p{color:expression(a)}", "p{}", id="expression-value-dropped"),
        pytest.param("p{color:url(javascript:x)}", "p{}", id="url-bad-scheme-dropped"),
        pytest.param("p{color:url(http://ok)}", "p{color:url(http://ok);}", id="url-allowed-scheme-kept"),
        pytest.param("p{color:image-set('x'){width:1px}}", "p{}", id="image-string-in-prelude"),
        pytest.param("p{color:rgb(1,2,3)}", "p{color:rgb(1,2,3);}", id="parenthesised-value-kept"),
        pytest.param("p{color:red", "p{color:red;}", id="unclosed-block-balanced"),
        pytest.param("}p{color:red}", "p{color:red;}", id="stray-close-brace-dropped"),
        pytest.param('p{content:"a{b};c";color:red}', "p{color:red;}", id="string-holds-separators"),
        pytest.param(
            "p{color:red/* ; : */;width:5px}", "p{color:red/* ; : */;width:5px;}", id="comment-holds-separators"
        ),
        pytest.param(r'p{font-family:"a\";b";color:red}', r'p{font-family:"a\";b";color:red;}', id="string-escape"),
        pytest.param("p{color:red}/", "p{color:red;}", id="trailing-slash-not-comment"),
        pytest.param("p{color:red}/* unterminated", "p{color:red;}", id="unterminated-comment"),
        pytest.param("p{color:red}/* x*", "p{color:red;}", id="comment-trailing-asterisk"),
        pytest.param("p{color:red}/* a*b */", "p{color:red;}", id="comment-lone-asterisk"),
        pytest.param("p{color:1/2}", "p{color:1/2;}", id="slash-not-comment-in-value"),
        pytest.param("p{color:red)}", "p{color:red);}", id="stray-close-paren"),
        pytest.param("p{color:a:b}", "p{color:a:b;}", id="value-has-second-colon"),
        pytest.param("  p  {color:red}", "p{color:red;}", id="prelude-whitespace-trimmed"),
        pytest.param("   {color:red}", "{color:red;}", id="whitespace-only-prelude"),
        pytest.param("p{content:'a;b';color:red}", "p{color:red;}", id="single-quoted-string"),
        pytest.param("p{novalue;color:red}", "p{color:red;}", id="declaration-without-colon-dropped"),
        pytest.param('p{color:red;a\\";position:fixed;x"{}}', "p{color:red;}", id="escaped-quote-opens-no-string"),
        # an unclosed block flushes its last declaration at the end of input, where a lone backslash escapes nothing
        pytest.param("p{color:red\\", "p{}", id="dangling-backslash-drops-declaration"),
        pytest.param("p{font-family:'x\n;position:fixed;'}", "p{}", id="bad-string-ends-at-newline"),
        pytest.param("p[title='x\n]{color:red}", "p[title='x\n]{color:red;}", id="bad-string-in-prelude"),
        pytest.param("p{cursor:url(x/*);position:fixed;*/)}", "p{cursor:url(x/*);}", id="url-body-holds-no-comment"),
        pytest.param("p{cursor:url(x'y);color:red}", "p{color:red;}", id="bad-url-dropped"),
        pytest.param("p{color:red;cursor:url(x", "p{color:red;}", id="unterminated-url-dropped"),
        pytest.param("p{color:red;cursor:url(x'", "p{color:red;}", id="unterminated-bad-url-dropped"),
        pytest.param("p{color:<!--url(q');top:0;r:'}", "p{}", id="cdo-then-bad-url"),
        pytest.param("p{color:U+7furl(q);width:1px}", "p{width:1px;}", id="unicode-range-drops-declaration"),
        pytest.param("u+a{color:red}p{color:red}", "p{color:red;}", id="unicode-range-in-prelude-drops-rule"),
        pytest.param("<!--u+a{color:red}p{color:red}", "p{color:red;}", id="cdo-then-unicode-range-prelude"),
        pytest.param("p{color:<!--u+e;width:1px}", "p{width:1px;}", id="cdo-then-unicode-range"),
        pytest.param(
            "p{color:#url(q/*);width:'*/);top:0}",
            "p{color:#url(q/*);width:'*/);}",
            id="hash-named-url-is-no-url",
        ),
    ],
)
def test_style_element_body_scrubbed(css: str, expected_body: str) -> None:
    # an allowlisted <style> keeps its element and structure; each declaration is vetted like a style attribute
    assert sanitize(f"<style>{css}</style>", _style_element_policy()) == f"<style>{expected_body}</style>"


def _style_element_policy(*, css_properties: frozenset[str] = DEFAULT_CSS_PROPERTIES) -> Policy:
    # A policy that allowlists the <style> element, so its stylesheet body is scrubbed rather than dropped.
    return Policy(tags=frozenset({"style"}), attributes={}, css_properties=css_properties)


@pytest.mark.parametrize(
    "style",
    [
        pytest.param(r"cursor:u\72l(javascript:alert(1))", id="escaped-function"),
        pytest.param(r"cursor:url(jav\61script:alert(1))", id="escaped-scheme"),
    ],
)
def test_style_element_body_decodes_css_escapes(style: str) -> None:
    policy = _style_element_policy(css_properties=frozenset({"cursor"}))
    once = sanitize(f"<style>p{{{style}}}</style>", policy)
    assert (once, sanitize(once, policy)) == ("<style>p{}</style>", once)


def test_allowed_styles_does_not_narrow_style_element_body() -> None:
    # allowed_styles targets inline style attributes; a <style> body stays governed by css_properties alone
    policy = Policy(
        tags=frozenset({"style"}),
        attributes={},
        css_properties=frozenset({"color"}),
        allowed_styles={"*": {"color": [r"^blue$"]}},
    )
    assert sanitize("<style>p{color:red}</style>", policy) == "<style>p{color:red;}</style>"


@pytest.mark.parametrize("css", [pytest.param("", id="no-text-child"), pytest.param("  ", id="whitespace-only")])
def test_style_element_kept_when_body_empty(css: str) -> None:
    # keeping the element is the point: an empty body leaves <style></style> standing, never escaped or dropped
    assert sanitize(f"<style>{css}</style>", _style_element_policy()) == "<style></style>"


def test_style_element_body_is_idempotent() -> None:
    # re-sanitizing the scrubbed output is a fixpoint, the correctness gate for a value-safe transform
    once = sanitize(
        "<style>a{color:red;position:fixed}@media(min-width:1px){p{width:5px;top:0}}</style>", _style_element_policy()
    )
    assert sanitize(once, _style_element_policy()) == once


@pytest.mark.parametrize(
    ("css", "expected_body"),
    [
        pytest.param("a{color:expression(alert(1)) {}}", "a{}", id="expression-value"),
        pytest.param("a{background:url(javascript:alert(1)){}}", "a{}", id="url-script-scheme"),
        pytest.param("a{background:url(http://evil.example/leak){}}", "a{}", id="url-tracking-host"),
        pytest.param("a{-moz-binding:url(http://evil/x.xml){}}", "a{}", id="moz-binding-xbl"),
        pytest.param("a{behavior:url(#default#time2){}}", "a{}", id="behavior-htc"),
        pytest.param("a{color:url(x){p{color:red}}}b{color:red}", "a{}b{color:red;}", id="nested-braces-skipped"),
        pytest.param('a{color:url(x){content:"}"}}b{color:red}', "a{}b{color:red;}", id="string-brace-not-a-close"),
        pytest.param("a{color:url(x){p:(})}}b{color:red}", "a{}b{color:red;}", id="paren-hides-brace"),
        pytest.param("a{color:url(x){)}}b{color:red}", "a{}b{color:red;}", id="stray-close-paren-in-block"),
        pytest.param("a{color:url(x){p{color:red}", "a{}", id="unterminated-dropped-block"),
        pytest.param("a:hover{color:red}", "a:hover{color:red;}", id="pseudo-class-selector-kept"),
        pytest.param("li:nth-child(2n){color:red}", "li:nth-child(2n){color:red;}", id="functional-pseudo-kept"),
        pytest.param("a{color:red{}}", "a{color:red{}}", id="url-free-prelude-kept-verbatim"),
    ],
)
def test_style_element_prelude_is_vetted(css: str, expected_body: str) -> None:
    # a pre-nesting browser applies a `property:value{}` prelude as a declaration, so one carrying expression() or
    # url() drops its whole block, nested braces included; pseudo-class selectors and url-free preludes stay verbatim
    out = sanitize(f"<style>{css}</style>", _style_element_policy())
    assert out == f"<style>{expected_body}</style>"
    assert sanitize(out, _style_element_policy()) == out


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        pytest.param(
            E.style("</style><img src=x onerror=alert(1)>{color:red}"),
            "<style><\\/style><img src=x onerror=alert(1)>{color:red;}</style>",
            id="end-tag-in-prelude",
        ),
        pytest.param(
            E.style('a{color:"</StYlE>"}'), '<style>a{color:"<\\/StYlE>";}</style>', id="mixed-case-end-tag-in-string"
        ),
        pytest.param(
            E.style(E.b("x"), "a{color:red;", E.i(), "position:fixed}"),
            "<style>a{color:red;}</style>",
            id="element-children-dropped-text-merged",
        ),
        pytest.param(E.style(E.b("x")), "<style></style>", id="only-element-child"),
    ],
)
def test_style_element_body_built_tree(style: Element, expected: str) -> None:
    assert (
        sanitize_node(E.div(style), _style_element_policy(css_properties=frozenset({"color"}))).inner_html == expected
    )


def test_style_element_escaped_end_tag_is_idempotent() -> None:
    policy = _style_element_policy(css_properties=frozenset({"color"}))
    once = sanitize_node(E.div(E.style("</style><img src=x onerror=alert(1)>{color:red}")), policy).inner_html
    assert sanitize(once, policy) == once


def test_style_element_transformed_from_text_keeps_end_tag_inert() -> None:
    policy = Policy(tags=frozenset({"style"}), transform_tags={"div": "style"})
    html = "<div>&lt;/style&gt;&lt;img src=x onerror=alert(1)&gt;{}</div>"
    assert sanitize(html, policy) == "<style><\\/style><img src=x onerror=alert(1)>{}</style>"


@pytest.mark.parametrize(
    ("css", "expected_body"),
    [
        pytest.param('a{color:"', "a{}", id="empty-string"),
        pytest.param("a{color:'x", "a{}", id="single-quoted-string"),
        pytest.param('a{content:"x;}b{color:red}', "a{}", id="string-swallows-later-rules"),
        pytest.param('a{color:red;content:"x', "a{color:red;}", id="earlier-declaration-kept"),
        pytest.param("a{color:red/* x", "a{}", id="comment"),
        pytest.param("a{color:red(", "a{}", id="open-paren"),
        pytest.param("a{color:red;content:x((", "a{color:red;}", id="open-parens-after-declaration"),
        pytest.param("@media screen{a{color:red(", "@media screen{a{}}", id="open-paren-in-nested-block"),
        pytest.param("a{color:red(;}b{color:red}", "a{}", id="open-paren-swallows-later-rules"),
        pytest.param("a{color:red[", "a{}", id="open-bracket"),
        pytest.param("a{color:red{", "a{color:red{}}", id="open-brace"),
    ],
)
def test_style_element_unterminated_construct_is_a_fixpoint(css: str, expected_body: str) -> None:
    policy = _style_element_policy(css_properties=frozenset({"color", "content"}))
    once = sanitize(f"<style>{css}</style>", policy)
    assert (once, sanitize(once, policy)) == (f"<style>{expected_body}</style>", once)


@pytest.mark.parametrize(
    ("css", "expected_body"),
    [
        pytest.param("h2{'\n{color:';width:1px;x:'}", "h2{'\n{color:';width:1px;x:';}}", id="bad-string-ends-prelude"),
        pytest.param("p['x\n] \t{color:red}", "p['x\n] \t{color:red;}", id="bad-string-inside-prelude"),
        pytest.param("p{div,\\ {}}", "p{div,\\ {}}", id="escaped-space-ends-prelude"),
        pytest.param("p{a\\\n{color:red}}", "p{a\\\n{color:red;}}", id="lone-backslash-ends-prelude"),
        pytest.param("\\ {color:red}", "\\ {color:red;}", id="escaped-space-is-prelude"),
        pytest.param("h1{span\\\\ {color:red}}", "h1{span\\\\{color:red;}}", id="escaped-backslash-ends-prelude"),
        pytest.param("p{color:blue\\ }", "p{color:blue\\ ;}", id="escaped-space-ends-declaration"),
        pytest.param("p{color:green\\\\ }", "p{color:green\\\\;}", id="escaped-backslash-ends-declaration"),
    ],
)
def test_style_element_trim_keeps_token_whitespace(css: str, expected_body: str) -> None:
    # trimming a prelude or a declaration never removes a whitespace that is part of a token: the newline that ends a
    # bad string keeps its quote from opening a string over the block, and a whitespace after a backslash keeps that
    # backslash from escaping the `{` or `;` written next. Either would turn text judged inert into live declarations
    once = sanitize(f"<style>{css}</style>", _style_element_policy())
    assert (once, sanitize(once, _style_element_policy())) == (f"<style>{expected_body}</style>", once)


def test_style_element_empty_property_set_drops_all_css() -> None:
    # an empty css_properties set means no declaration is allowlisted, so every rule scrubs to an empty block
    assert (
        sanitize("<style>p{color:red}</style>", _style_element_policy(css_properties=frozenset()))
        == "<style>p{}</style>"
    )


def test_style_element_attributes_still_scrubbed() -> None:
    # a kept <style> is a normal allowed element for attributes: a disallowed one is dropped, the body still scrubbed
    out = sanitize('<style bad="x">p{color:red;position:fixed}</style>', _style_element_policy())
    assert out == "<style>p{color:red;}</style>"


def test_style_element_attribute_filter_error_propagates() -> None:
    # a kept <style> runs its surviving attributes through the filter like any element, so a filter error surfaces
    def boom(_tag: str, name: str, _value: str) -> str:
        raise ValueError(name)

    policy = Policy(tags=frozenset({"style"}), attributes={"style": frozenset({"foo"})}, attribute_filter=boom)
    with pytest.raises(ValueError, match="foo"):
        sanitize('<style foo="x">p{color:red}</style>', policy)


def test_style_element_dropped_when_not_allowed() -> None:
    # the baseline is unchanged: a <style> the policy does not allowlist is escaped, never kept as live CSS
    out = sanitize("<style>p{color:red}</style>")
    assert "<style>" not in out
    assert "&lt;style&gt;" in out


def test_style_element_removed_with_content_when_named() -> None:
    # naming style in remove_with_content still drops the whole element, even though the tag is otherwise unsafe-exempt
    policy = Policy(tags=frozenset({"b"}), remove_with_content=frozenset({"style"}))
    assert sanitize("<b>ok</b><style>p{color:red}</style>", policy) == "<b>ok</b>"


@pytest.mark.parametrize("target", ["textarea", "svg", "math"])
@pytest.mark.parametrize("wrapper", [pytest.param("{}", id="child"), pytest.param("<b>{}</b>", id="nested")])
def test_style_element_inside_renamed_container_is_not_kept(target: str, wrapper: str) -> None:
    # the rename runs on the parsed tree, so the <style> is already an element below it; a reparse reads a textarea's
    # content as RCDATA and an HTML svg or math as foreign content, neither of which holds a raw-text <style>
    policy = Policy(tags=frozenset({target, "b", "style"}), transform_tags={"note": target})
    style = f'<style>a{{content:"</{target}><i>x</i>"}}</style>'
    expected = f"<{target}>{wrapper.format(escape(style, quote=False))}</{target}>"
    assert sanitize(f"<note>{wrapper.format(style)}</note>", policy) == expected


def test_style_element_inside_adopted_xml_textarea_is_not_kept() -> None:
    # an XML element moved into an HTML tree takes its HTML atom, so the <style> below the textarea would be raw text
    host = parse_fragment("")
    root = parse_xml('<textarea><style>a{content:"&lt;/textarea&gt;&lt;i&gt;x&lt;/i&gt;"}</style>t</textarea>').root
    assert root is not None
    host.append(root)
    policy = Policy(tags=frozenset({"textarea", "style"}), on_disallowed_tag=OnDisallowed.REMOVE)
    assert sanitize_node(host, policy).inner_html == "<textarea>t</textarea>"


def test_style_element_inside_textarea_root_is_not_kept() -> None:
    # the root passed to sanitize_node is not judged itself, but a reparse still reads its content as RCDATA
    root = E.textarea(E.style('a{content:"</textarea><i>x</i>"}'), "t")
    policy = Policy(tags=frozenset({"style"}), on_disallowed_tag=OnDisallowed.REMOVE)
    assert sanitize_node(root, policy).html == "<textarea>t</textarea>"


def test_style_element_inside_escaped_container_is_kept() -> None:
    # an escaped textarea is text, which opens no element on reparse, so the <style> and the comment are read in place
    policy = Policy(tags=frozenset({"style"}), transform_tags={"note": "textarea"}, strip_comments=False)
    html = "<note><!--c--><style>a{color:red;}</style></note>"
    assert sanitize(html, policy) == "&lt;textarea&gt;<!--c--><style>a{color:red;}</style>&lt;/textarea&gt;"


def test_style_element_at_parsed_integration_point_is_kept() -> None:
    # a parsed svg is in the SVG namespace, and its foreignObject puts the <style> back in HTML, where it is raw text
    policy = Policy(tags=frozenset({"svg", "foreignObject", "style"}))
    html = "<svg><foreignObject><style>a{color:red;}</style></foreignObject></svg>"
    assert sanitize(html, policy) == html
    svg = parse_fragment(html).select_one("svg")
    assert svg is not None
    assert sanitize_node(svg, policy).html == html


@pytest.mark.parametrize("tag", [pytest.param("svg", id="svg"), pytest.param("math", id="math")])
def test_sanitize_fragment_retains_foreign_context(tag: str) -> None:
    policy = Policy(tags=frozenset({"style"}))
    element = Element(tag)
    source = "<style>p{color:red}</style>"
    element.set_inner_html(source)
    assert sanitize_node(parse_fragment(source, context=tag), policy).html == sanitize_node(element, policy).html


@pytest.mark.parametrize(("tag", "child"), [("svg", "circle"), ("math", "mi")])
def test_sanitize_named_html_fragment(tag: str, child: str) -> None:
    source = f"<{child}>x</{child}>"
    fragment = parse_fragment(source, context=tag)
    assert fragment.namespace is Namespace.HTML
    policy = Policy(tags=frozenset({tag, child}))
    assert sanitize_node(fragment, policy).html == f"<{tag}>{source}</{tag}>"


_STYLE_IN_SELECT: Final[str] = "<style></select><br></style>"
_STYLE_IN_SELECT_TAGS: Final[frozenset[str]] = frozenset({
    "select",
    "option",
    "div",
    "marquee",
    "button",
    "svg",
    "desc",
    "style",
})
_STYLE_IN_SELECT_POLICY: Final[Policy] = Policy(tags=_STYLE_IN_SELECT_TAGS)


@pytest.mark.parametrize(
    "wrapper",
    [
        pytest.param("{}", id="child"),
        pytest.param("<option>{}</option>", id="option"),
        pytest.param("<div>{}</div>", id="flow"),
        pytest.param("<marquee>{}</marquee>", id="scoping"),
        pytest.param("<button>{}</button>", id="button"),
        pytest.param("<svg><desc>{}</desc></svg>", id="integration-point"),
    ],
)
def test_style_element_inside_select_is_not_kept(wrapper: str) -> None:
    # a parser with the "in select" insertion mode ignores the <style> start tag there, at any depth, and reads the
    # body as markup, so the element falls back to the unsafe-tag baseline and its body comes out as escaped text
    html = f"<select>{wrapper.format(_STYLE_IN_SELECT)}</select>"
    expected = f"<select>{wrapper.format('&lt;style&gt;&lt;/select&gt;&lt;br&gt;&lt;/style&gt;')}</select>"
    assert sanitize(html, _STYLE_IN_SELECT_POLICY) == expected
    assert sanitize_node(parse_fragment(html), _STYLE_IN_SELECT_POLICY).inner_html == expected


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        pytest.param(OnDisallowed.STRIP, "<select>&lt;/select&gt;&lt;br&gt;</select>", id="strip"),
        pytest.param(OnDisallowed.REMOVE, "<select></select>", id="remove"),
    ],
)
def test_style_element_inside_select_follows_on_disallowed_tag(mode: OnDisallowed, expected: str) -> None:
    policy = Policy(tags=_STYLE_IN_SELECT_TAGS, on_disallowed_tag=mode)
    assert sanitize(f"<select>{_STYLE_IN_SELECT}</select>", policy) == expected


def test_style_element_inside_select_is_reported() -> None:
    _, removed = sanitize_report("<select><style>p{color:red}</style></select>", Policy(tags=_STYLE_IN_SELECT_TAGS))
    assert removed == [Removed("style", None)]


def test_style_element_inside_select_root_is_not_kept() -> None:
    # the select a subtree call starts at stays around the result, so it counts although the policy never judged it
    select = E.select(E.option(E.style("</select><br>")))
    policy = Policy(tags=frozenset({"option", "style"}), on_disallowed_tag=OnDisallowed.REMOVE)
    assert sanitize_node(select, policy).inner_html == "<option></option>"


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<select><option>a</option></select><style>p{color:red;}</style>", id="sibling"),
        pytest.param("<div><select><div><b>a</b></div></select><style>p{color:red;}</style></div>", id="nested"),
    ],
)
def test_style_element_after_select_is_kept(html: str) -> None:
    # only the select's own content is read in that mode: its end tag leaves it, so a later <style> is raw text again
    policy = Policy(tags=_STYLE_IN_SELECT_TAGS | {"b"})
    assert (sanitize(html, policy), sanitize_node(parse_fragment(html), policy).inner_html) == (html, html)


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        pytest.param(
            Policy(tags=frozenset({"option", "style"}), on_disallowed_tag=OnDisallowed.ESCAPE),
            "&lt;select&gt;<option><style>p{color:red;}</style></option>&lt;/select&gt;",
            id="escape",
        ),
        pytest.param(
            Policy(tags=frozenset({"option", "style"}), on_disallowed_tag=OnDisallowed.STRIP),
            "<option><style>p{color:red;}</style></option>",
            id="strip",
        ),
    ],
)
def test_style_element_inside_dropped_select_is_kept(policy: Policy, expected: str) -> None:
    # a select the policy escapes or strips is not an element of the output, so nothing puts a parser in that mode
    html = "<select><option><style>p{color:red}</style></option></select>"
    assert (sanitize(html, policy), sanitize_node(parse_fragment(html), policy).inner_html) == (expected, expected)


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        pytest.param("http://x.com", True, id="http"),
        pytest.param("https://x.com", True, id="https"),
        pytest.param("mailto:a@b.com", True, id="mailto"),
        pytest.param("/relative/path", True, id="relative"),
        pytest.param("#fragment", True, id="fragment"),
        pytest.param("javascript:alert(1)", False, id="javascript"),
        pytest.param("JAVASCRIPT:alert(1)", False, id="javascript-upper"),
        pytest.param("data:text/html,x", False, id="data"),
        pytest.param("ftp://x.com", False, id="ftp-not-allowed"),
        pytest.param("a+very-long.scheme-that-overflows-the-buffer-aaaaaaaaaaaaaaaaaaa:x", False, id="overflow"),
        pytest.param(":no-scheme", True, id="leading-colon-is-relative"),
        pytest.param("h2+t-p.x:y", False, id="scheme-with-digit-plus-dash-dot"),
        pytest.param("java\x7fscript:alert(1)", False, id="del-byte-in-scheme"),
    ],
)
def test_url_scheme_allowlist(url: str, kept: bool) -> None:  # ruff:ignore[boolean-annotated-positional-parameter]  # kept is the pytest expectation, not a flag
    out = sanitize(f'<a href="{url}">x</a>')
    assert ("href=" in out) is kept


@pytest.mark.parametrize("attr", _URL_ATTRS)
def test_every_url_attribute_is_scheme_checked(attr: str) -> None:
    policy = _allow_all({"x"}, {attr})
    assert sanitize(f'<x {attr}="javascript:alert(1)">t</x>', policy) == "<x>t</x>"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("https://a/ /x", "<a>x</a>", id="relative"),
        pytest.param("https://a/\thttp://b/", "<a>x</a>", id="scheme"),
        pytest.param("https://a/ https://b/", '<a ping="https://a/ https://b/">x</a>', id="both-allowed"),
        pytest.param("", "<a>x</a>", id="empty"),
        pytest.param("   ", "<a>x</a>", id="blank"),
    ],
)
def test_ping_checks_each_url(value: str, expected: str) -> None:
    policy = Policy(attributes={"a": frozenset({"ping"})}, url_schemes=frozenset({"https"}), allow_relative_urls=False)
    assert sanitize(f'<a ping="{value}">x</a>', policy) == expected


@pytest.mark.parametrize("attr", ["srcset", "imagesrcset"])
@pytest.mark.parametrize(
    ("value", "kept"),
    [
        pytest.param("a.jpg 1x, b.jpg 2x", True, id="relative-candidates"),
        pytest.param("https://ok/a.jpg 1x, https://ok/b.jpg 2x", True, id="allowed-scheme"),
        pytest.param("a.jpg", True, id="single-no-descriptor"),
        pytest.param("", True, id="empty"),
        pytest.param("a.jpg,", True, id="trailing-comma"),
        pytest.param("a.jpg 1x,", True, id="trailing-descriptor-comma"),
        pytest.param("a.jpg,javascript:x 1x", True, id="internal-comma-is-url"),
        pytest.param("  ,  a.jpg 1x", True, id="leading-separators"),
        pytest.param("a.jpg\t1x,\nb.jpg\x0c2x", True, id="ascii-whitespace-separators"),
        pytest.param("javascript:alert(1) 1x", False, id="first-candidate-script"),
        pytest.param("a.jpg 1x, javascript:alert(1) 2x", False, id="later-candidate-script"),
        pytest.param("https://ok/a.jpg 1x, vbscript:msgbox(1) 2x", False, id="later-candidate-vbscript"),
        pytest.param("a.jpg (x,y) 1x, b.jpg 2x", True, id="parenthesised-descriptor"),
        pytest.param("hero.jpg (w,h),vbscript:msgbox(2) 1x", False, id="script-after-parenthesised-descriptor"),
        pytest.param("hero.jpg x),vbscript:msgbox(2) 1x", False, id="script-after-stray-close-paren"),
        pytest.param("hero.jpg (w,vbscript:msgbox 1x", True, id="unclosed-parens-are-one-descriptor"),
        pytest.param("hero.jpg 1w 2w, vbscript:msgbox(3) 1x", False, id="script-after-invalid-candidate"),
        pytest.param("vbscript:msgbox(3) 1w 2w", False, id="invalid-candidate"),
        pytest.param("hero.jpg 2h, vbscript:msgbox(3) 1x", False, id="script-after-height-without-width"),
        pytest.param("hero.jpg 1x 2x, https://ok/a.jpg 1x", True, id="allowed-after-invalid-candidate"),
        pytest.param("vbscript:msgbox(3) 0w", False, id="zero-width"),
        pytest.param("vbscript:msgbox(3) -1e-400x", False, id="density-rounds-to-zero"),
        pytest.param("vbscript:msgbox(3) -1x", False, id="negative-density"),
        pytest.param("vbscript:msgbox(3) 0x", False, id="zero-density-script-loaded"),
        pytest.param("hero.jpg 2x 1x , vbscript:msgbox(3) 1x", False, id="script-after-two-densities"),
    ],
)
def test_srcset_candidate_schemes_are_checked(attr: str, value: str, kept: bool) -> None:  # ruff:ignore[boolean-annotated-positional-parameter]  # the parametrized flag selects the expected outcome
    # a srcset is a comma-separated list of "URL descriptor" candidates; every candidate's scheme is
    # checked and the whole attribute is dropped if any candidate carries a disallowed scheme.
    out = sanitize(f'<img {attr}="{value}">', _allow_all({"img"}, {attr}))
    assert (attr in out) is kept


def test_srcset_data_url_comma_is_not_a_candidate_separator() -> None:
    policy = Policy(
        tags=frozenset({"img"}),
        attributes={"img": frozenset({"srcset"})},
        url_schemes=frozenset({"data"}),
        allow_relative_urls=False,
    )
    assert sanitize('<img srcset="data:image/gif;base64,R0lGODlh 1x">', policy) == (
        '<img srcset="data:image/gif;base64,R0lGODlh 1x">'
    )


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("0;url=javascript:alert(1)", id="script-url"),
        pytest.param("0; URL = 'javascript:alert(1)'", id="quoted-uppercase-prefix"),
        pytest.param("0,javascript:alert(1)", id="comma-bare-url"),
        pytest.param("0 javascript:alert(1)", id="space-bare-url"),
        pytest.param(".5;url=data:text/html,x", id="fractional-time-data-url"),
        pytest.param("0;url:alert(1)", id="url-word-without-equals-is-the-url"),
        pytest.param("0 ;url=javascript:alert(1)", id="space-before-separator"),
        pytest.param("0;url=&quot;javascript:alert(1)&quot;", id="double-quoted-url"),
        pytest.param("0;url='javascript:alert(1)", id="unterminated-quote"),
    ],
)
def test_meta_refresh_drops_the_url(content: str) -> None:
    out = sanitize(f'<meta http-equiv="Refresh" content="{content}">', _allow_all({"meta"}, {"http-equiv", "content"}))
    assert out == '<meta http-equiv="Refresh">'


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("0;url=https://example.org/", id="allowed-scheme"),
        pytest.param("0;url=/local", id="relative"),
        pytest.param("5", id="time-only"),
        pytest.param("5 ", id="time-trailing-space"),
        pytest.param("", id="empty"),
        pytest.param("0;url", id="url-word-alone"),
        pytest.param("0;u", id="short-u"),
        pytest.param("0;urx=javascript:x", id="u-prefix-not-url"),
        pytest.param("0;uxl=javascript:x", id="u-then-not-r"),
        pytest.param("0;url=", id="empty-url"),
        pytest.param("0;url=''", id="empty-quoted-url"),
        pytest.param("0;url='java'script:x", id="quote-ends-url"),
        pytest.param("x;url=javascript:x", id="no-time-no-refresh"),
        pytest.param("0x;url=javascript:x", id="bad-separator-no-refresh"),
    ],
)
def test_meta_refresh_keeps_the_url(content: str) -> None:
    html = f'<meta http-equiv="Refresh" content="{content}">'
    out = sanitize(html, _allow_all({"meta"}, {"http-equiv", "content"}))
    assert out == html


@pytest.mark.parametrize(
    "html",
    [
        pytest.param('<meta name="description" content="0;url=javascript:x">', id="no-http-equiv"),
        pytest.param('<meta http-equiv="content-type" content="0;url=javascript:x">', id="other-http-equiv"),
        pytest.param('<meta http-equiv="refrezh" content="0;url=javascript:x">', id="near-miss-http-equiv"),
        pytest.param('<x http-equiv="refresh" content="0;url=javascript:x"></x>', id="not-meta"),
    ],
)
def test_meta_content_without_refresh_is_not_scheme_checked(html: str) -> None:
    assert sanitize(html, _allow_all({"meta", "x"}, {"http-equiv", "content", "name"})) == html


_REFRESH_URL: Final[str] = "0;url=javascript:void(0)"
# the case variant, the refresh http-equiv and the content in every order, since the walk meets them one at a time
_REFRESH_ORDERS: Final[list[pytest.ParameterSet]] = [
    pytest.param(("variant", "refresh", "content"), id="variant-refresh-content"),
    pytest.param(("variant", "content", "refresh"), id="variant-content-refresh"),
    pytest.param(("refresh", "variant", "content"), id="refresh-variant-content"),
    pytest.param(("refresh", "content", "variant"), id="refresh-content-variant"),
    pytest.param(("content", "variant", "refresh"), id="content-variant-refresh"),
    pytest.param(("content", "refresh", "variant"), id="content-refresh-variant"),
]
_REFRESH_VARIANTS: Final[list[pytest.ParameterSet]] = [
    pytest.param("HTTP-EQUIV", id="upper"),
    pytest.param("Http-Equiv", id="title"),
]
# element attribute counts on either side of 32, where start tags used to take different paths
_REFRESH_SIZES: Final[list[pytest.ParameterSet]] = [
    pytest.param(31, id="31-attributes"),
    pytest.param(35, id="35-attributes"),
]
_REFRESH_KEPT: Final[str] = '<r><meta http-equiv="refresh"></meta></r>'


@pytest.mark.parametrize("total", _REFRESH_SIZES)
@pytest.mark.parametrize("variant", _REFRESH_VARIANTS)
@pytest.mark.parametrize("order", _REFRESH_ORDERS)
def test_refresh_content_is_judged_on_the_attributes_written(order: tuple[str, ...], variant: str, total: int) -> None:
    html = sanitize_node(_refresh_root(_refresh_xml(variant, order, total)), _refresh_policy()).html
    assert html == _REFRESH_KEPT
    refresh = parse(html).meta_refresh()
    assert refresh is None or not refresh[1].startswith("javascript:")


def _refresh_root(xml: str) -> Element:
    root = parse_xml(xml).root
    assert root is not None
    return root


def _refresh_xml(variant: str, order: tuple[str, ...], total: int) -> str:
    fields = {
        "variant": f'{variant}="x"',
        "refresh": 'http-equiv="refresh"',
        "content": f'content="{_REFRESH_URL}"',
    }
    padding = [f'pad{index}="v"' for index in range(total - len(order))]
    return f"<r><meta {' '.join([*(fields[name] for name in order), *padding])}/></r>"


def _refresh_policy() -> Policy:
    return Policy(tags=frozenset({"r", "meta"}), attributes={"meta": frozenset({"http-equiv", "content"})})


@pytest.mark.parametrize("total", _REFRESH_SIZES)
@pytest.mark.parametrize("variant", _REFRESH_VARIANTS)
@pytest.mark.parametrize("order", _REFRESH_ORDERS)
def test_refresh_content_removal_is_reported(order: tuple[str, ...], variant: str, total: int) -> None:
    out, removed = sanitize_report_node(_refresh_root(_refresh_xml(variant, order, total)), _refresh_policy())
    assert out.html == _REFRESH_KEPT
    expected = {("meta", name) for name in (variant, "content", *(f"pad{index}" for index in range(total - 3)))}
    assert {(item.tag, item.attribute) for item in removed} == expected
    assert len(removed) == len(expected)


@pytest.mark.parametrize("total", _REFRESH_SIZES)
@pytest.mark.parametrize("variant", _REFRESH_VARIANTS)
def test_refresh_content_is_checked_after_filter_deletes_variant(variant: str, total: int) -> None:
    policy = replace(_refresh_policy(), attribute_filter=lambda _tag, name, value: None if name == variant else value)
    html = sanitize_node(_refresh_root(_refresh_xml(variant, ("content", "variant", "refresh"), total)), policy).html
    assert html == _REFRESH_KEPT


@pytest.mark.parametrize("total", _REFRESH_SIZES)
@pytest.mark.parametrize("variant", _REFRESH_VARIANTS)
def test_refresh_content_is_checked_after_value_rule_removes_variant(variant: str, total: int) -> None:
    values = {variant: frozenset({"y"}), "http-equiv": frozenset({"refresh"})}
    policy = replace(_refresh_policy(), attribute_values={"meta": values})
    html = sanitize_node(_refresh_root(_refresh_xml(variant, ("content", "variant", "refresh"), total)), policy).html
    assert html == _REFRESH_KEPT


def test_refresh_content_is_checked_after_filter_writes_refresh() -> None:
    policy = replace(
        _refresh_policy(),
        attribute_filter=lambda _tag, name, value: "refresh" if name == "http-equiv" else value,
    )
    html = sanitize_node(_refresh_root(f'<r><meta content="{_REFRESH_URL}" http-equiv="x"/></r>'), policy).html
    assert html == _REFRESH_KEPT


def test_refresh_content_is_checked_after_set_attributes_writes_refresh() -> None:
    policy = replace(_refresh_policy(), set_attributes={"meta": {"http-equiv": "refresh"}})
    html = sanitize_node(_refresh_root(f'<r><meta content="{_REFRESH_URL}"/></r>'), policy).html
    assert html == _REFRESH_KEPT


def test_refresh_decision_propagates_a_failing_prefix_check() -> None:
    # the disallowed http-equiv is checked against the prefixes while the content's refresh decision is made; a
    # surrogate prefix fails the build, so it joins the mutable set afterwards
    prefixes: Final[set[str]] = set()
    sanitizer: Final[Sanitizer] = Sanitizer(
        replace(
            _refresh_policy(),
            attributes={"meta": frozenset({"content"})},
            attribute_prefixes=cast("frozenset[str]", prefixes),
        )
    )
    prefixes.add("\ud800")
    with pytest.raises(UnicodeEncodeError, match="surrogates not allowed"):
        sanitizer.sanitize_node(_refresh_root(f'<r><meta content="{_REFRESH_URL}" http-equiv="refresh"/></r>'))


def test_eleven_char_non_srcset_attribute_is_not_url_checked() -> None:
    # placeholder is eleven characters but is not imagesrcset, so its value is never scheme-checked.
    policy = _allow_all({"x"}, {"placeholder"})
    assert (
        sanitize('<x placeholder="javascript:not-a-url">t</x>', policy) == '<x placeholder="javascript:not-a-url">t</x>'
    )


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<a href='http://ok' href='javascript:alert(1)'>x</a>",
            '<a href="http://ok" rel="noopener noreferrer">x</a>',
            id="safe-first-survives",
        ),
        pytest.param("<a href='javascript:alert(1)' href='http://ok'>x</a>", "<a>x</a>", id="unsafe-first-dropped"),
    ],
)
def test_duplicate_url_attribute_collapses_to_first(html: str, expected: str) -> None:
    # the tokenizer drops a duplicate attribute name, keeping the first occurrence (WHATWG), so the
    # sanitizer only ever sees one href: a safe first value survives the scheme check, an unsafe one
    # is dropped, and no disallowed scheme can reach the output.
    assert sanitize(html, Policy.relaxed()) == expected


def test_duplicate_url_attribute_keeps_only_the_first() -> None:
    out = sanitize("<a href='http://a' href='http://b'>x</a>", Policy.relaxed())
    assert out == '<a href="http://a" rel="noopener noreferrer">x</a>'


def test_non_url_attribute_value_is_not_scheme_checked() -> None:
    policy = _allow_all({"x"}, {"title"})
    assert sanitize('<x title="javascript:not-a-url">t</x>', policy) == '<x title="javascript:not-a-url">t</x>'


def test_four_char_non_url_attribute_is_not_scheme_checked() -> None:
    # type is four characters but is none of href/cite/data/ping, so its value is never scheme-checked.
    policy = _allow_all({"x"}, {"type"})
    assert sanitize('<x type="javascript:not-a-url">t</x>', policy) == '<x type="javascript:not-a-url">t</x>'


def test_ten_char_non_url_attribute_is_not_scheme_checked() -> None:
    # data-thing is ten characters, same length as the URL attrs, but is not one: it must not be scheme-checked
    policy = _allow_all({"x"}, {"*"})
    assert sanitize('<x data-thing="javascript:ok">t</x>', policy) == '<x data-thing="javascript:ok">t</x>'


@pytest.mark.parametrize("url", ["ab{cd:x", "a=b:c", "a~b:c", "1http://x"])
def test_unusual_scheme_characters_are_treated_as_relative(url: str) -> None:
    # a byte that is not a scheme character before the colon makes the value a relative URL, which is kept
    assert sanitize(f'<a href="{url}">t</a>') == f'<a href="{url}">t</a>'


@pytest.mark.parametrize(
    "char",
    [
        pytest.param(chr(0x00AD), id="soft-hyphen"),
        pytest.param(chr(0x200B), id="zwsp"),
        pytest.param(chr(0x200C), id="zwnj"),
        pytest.param(chr(0x200D), id="zwj"),
        pytest.param(chr(0x2060), id="word-joiner"),
        pytest.param(chr(0xFEFF), id="bom"),
    ],
)
def test_zero_width_characters_cannot_obfuscate_a_scheme(char: str) -> None:
    # soft hyphen, zero-width, and BOM characters are stripped before the scheme is read, like browsers ignore them
    assert sanitize(f'<a href="java{char}script:alert(1)">x</a>') == "<a>x</a>"


def test_relative_url_dropped_when_disallowed() -> None:
    policy = Policy(allow_relative_urls=False)
    assert sanitize('<a href="/path">x</a>', policy) == "<a>x</a>"


# A code point the WHATWG scheme state stops on (anything but an ASCII scheme character or a removed tab/LF/CR) ends the
# scheme, so the value is a relative URL -- a browser resolves it same-origin, not as the allowlisted scheme spelled
# around the character. Dropping such a code point to read a scheme would bypass allow_relative_urls=False.
_SCHEME_SPLITTERS: Final[list[pytest.ParameterSet]] = [
    pytest.param("\u00a0", id="nbsp"),
    pytest.param("\u00ad", id="soft-hyphen"),
    pytest.param("\u200b", id="zero-width-space"),
    pytest.param("\u2028", id="line-separator"),
    pytest.param("\x01", id="c0-control"),
    pytest.param("\x7f", id="delete"),
    pytest.param("\uff54", id="fullwidth-letter"),
]


@pytest.mark.parametrize("splitter", _SCHEME_SPLITTERS)
def test_scheme_split_by_non_scheme_code_point_is_relative(splitter: str) -> None:
    # ftp<splitter>:// parses as a relative URL, so it is dropped when relative URLs are not allowed, even though ftp is
    # allowlisted: the value never reads as the ftp scheme to a browser.
    policy = Policy(tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, url_schemes=frozenset({"ftp"}),
                    allow_relative_urls=False)  # fmt: skip
    assert sanitize(f'<a href="ftp{splitter}://example.com/">x</a>', policy) == "<a>x</a>"


@pytest.mark.parametrize("splitter", _SCHEME_SPLITTERS)
def test_scheme_split_in_css_url_is_relative(splitter: str) -> None:
    # the CSS url() scheme check reads the scheme the same WHATWG way as a URL attribute, so the same split drops it.
    policy = Policy(tags=frozenset({"p"}), attributes={"p": frozenset({"style"})},
                    css_properties=frozenset({"background"}), url_schemes=frozenset({"ftp"}),
                    allow_relative_urls=False)  # fmt: skip
    assert sanitize(f"<p style='background:url(ftp{splitter}://example.com/)'>x</p>", policy) == "<p>x</p>"


def test_tab_in_scheme_is_removed_not_a_splitter() -> None:
    # the WHATWG parser removes tab/LF/CR anywhere, so ftp\t:// still reads as the ftp scheme and is kept when allowed.
    policy = Policy(tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, url_schemes=frozenset({"ftp"}))
    assert sanitize('<a href="ftp\t://example.com/">x</a>', policy) == '<a href="ftp\t://example.com/">x</a>'


def test_hidden_listed_scheme_kept_as_relative_when_relative_allowed() -> None:
    # a value the parser reads as relative but which de-obfuscates to a listed scheme is harmless relative markup, so it
    # survives when relative URLs are allowed; the browser still resolves it same-origin.
    policy = Policy(tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, url_schemes=frozenset({"http"}))
    assert "href=" in sanitize('<a href="htt\u00a0p://example.com/">x</a>', policy)


@pytest.mark.parametrize("splitter", _SCHEME_SPLITTERS)
def test_hidden_scheme_still_blocked_when_relative_allowed(splitter: str) -> None:
    # even where a relative URL is allowed, a disallowed scheme concealed by a code point the parser treats as a split
    # (java<splitter>script:) must not slip through: a consumer that strips the character would resolve it to a scheme.
    assert sanitize(f'<a href="java{splitter}script:alert(1)">x</a>') == "<a>x</a>"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("#fragment", '<a href="#fragment">x</a>', id="fragment"),
        pytest.param(" #javascript:bad()", '<a href=" #javascript:bad()">x</a>', id="fragment-with-scheme-text"),
        pytest.param("/path", "<a>x</a>", id="relative-path"),
    ],
)
def test_fragment_url_allowed_without_relative_urls(value: str, expected: str) -> None:
    assert sanitize(f'<a href="{value}">x</a>', Policy(allow_relative_urls=False, allow_fragment_urls=True)) == expected


def test_fragment_url_dropped_without_relative_or_fragment_urls() -> None:
    assert sanitize('<a href="#fragment">x</a>', Policy(allow_relative_urls=False)) == "<a>x</a>"


def test_event_handler_attribute_always_dropped() -> None:
    policy = _allow_all({"x"}, {"*"})
    assert sanitize('<x onclick="evil()" title="t">y</x>', policy) == '<x title="t">y</x>'


def test_wildcard_name_allows_any_attribute() -> None:
    policy = _allow_all({"x"}, {"*"})
    assert sanitize('<x data-z="1" title="t">y</x>', policy) == '<x data-z="1" title="t">y</x>'


def test_wildcard_tag_attributes() -> None:
    policy = Policy(tags=frozenset({"a", "span"}), attributes={"*": frozenset({"title"})})
    assert sanitize('<span title="t" id="i">x</span>', policy) == '<span title="t">x</span>'


def test_attribute_filter_rewrites_value() -> None:
    policy = _allow_all({"a"}, {"href"})
    policy = Policy(
        tags=policy.tags, attributes=policy.attributes, attribute_filter=lambda _t, _n, value: value.upper()
    )
    assert sanitize('<a href="http://x">y</a>', policy) == '<a href="HTTP://X">y</a>'


@pytest.mark.parametrize(
    ("tag", "html", "policy"),
    [
        pytest.param(
            "a",
            '<a href="/safe">x</a>',
            Policy(
                tags=frozenset({"a"}),
                attributes={"a": frozenset({"href"})},
                attribute_filter=lambda _tag, _name, _value: "javascript:alert(1)",
            ),
            id="url",
        ),
        pytest.param(
            "img",
            '<img srcset="safe.png 1x">',
            Policy(
                tags=frozenset({"img"}),
                attributes={"img": frozenset({"srcset"})},
                attribute_filter=lambda _tag, _name, _value: "safe.png 1x, javascript:alert(1) 2x",
            ),
            id="srcset",
        ),
        pytest.param(
            "p",
            '<p style="color: red">x</p>',
            Policy(
                tags=frozenset({"p"}),
                attributes={"p": frozenset({"style"})},
                css_properties=frozenset({"color"}),
                attribute_filter=lambda _tag, _name, _value: "color: url(javascript:alert(1))",
            ),
            id="style",
        ),
        pytest.param(
            "p",
            '<p style="cursor: auto">x</p>',
            Policy(
                tags=frozenset({"p"}),
                attributes={"p": frozenset({"style"})},
                css_properties=frozenset({"cursor"}),
                attribute_filter=lambda _tag, _name, _value: "cursor: u\\72\r\nl(javascript:alert(1))",
            ),
            id="style-escaped-crlf-terminator",
        ),
        pytest.param(
            "a",
            '<a title="safe">x</a>',
            Policy(
                tags=frozenset({"a"}),
                attributes={"a": frozenset({"title"})},
                attribute_values={"a": {"title": frozenset({"safe"})}},
                attribute_filter=lambda _tag, _name, _value: "unsafe",
            ),
            id="configured-value",
        ),
        pytest.param(
            "video",
            '<video src="https://media.example/movie.mp4"></video>',
            Policy(
                tags=frozenset({"video"}),
                attributes={"video": frozenset({"src"})},
                media_hosts=frozenset({"media.example"}),
                attribute_filter=lambda _tag, _name, _value: "https://attacker.example/movie.mp4",
            ),
            id="media-host",
        ),
    ],
)
def test_attribute_filter_replacement_passes_through_final_safety_checks(tag: str, html: str, policy: Policy) -> None:
    element = parse_fragment(sanitize(html, policy)).find(tag)
    assert isinstance(element, Element)
    assert dict(element.attrs) == {}


def test_attribute_filter_replacement_passes_through_final_rewrites() -> None:
    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"id", "title"})},
        strip_template_markers=True,
        isolate_named_props=True,
        attribute_filter=lambda _tag, name, _value: "location" if name == "id" else "{{secret}}",
    )
    element = parse_fragment(sanitize('<a id="safe" title="safe">x</a>', policy)).find("a")
    assert isinstance(element, Element)
    assert dict(element.attrs) == {"id": "user-content-location", "title": " "}


def test_attribute_filter_drops_with_none() -> None:
    policy = Policy(tags=frozenset({"a"}), attributes={"a": frozenset({"href", "title"})},
                    attribute_filter=lambda _t, name, value: None if name == "title" else value)  # fmt: skip
    assert sanitize('<a href="http://x" title="t">y</a>', policy) == '<a href="http://x">y</a>'


def test_attribute_filter_keeps_unchanged_value() -> None:
    policy = Policy(
        tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, attribute_filter=lambda _t, _n, value: value
    )
    assert sanitize('<a href="http://x">y</a>', policy) == '<a href="http://x">y</a>'


def test_attribute_filter_must_return_str_or_none() -> None:
    def bad_filter(_t: str, _n: str, _v: str) -> str | int | None:
        return 42

    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"href"})},
        attribute_filter=bad_filter,  # ty: ignore[invalid-argument-type]  # returns an int on purpose, to exercise the runtime check
    )
    with pytest.raises(TypeError):
        sanitize('<a href="http://x">y</a>', policy)


def test_attribute_filter_exception_propagates() -> None:
    def boom(_tag: str, name: str, _value: str) -> str:
        raise ValueError(name)

    policy = Policy(tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, attribute_filter=boom)
    with pytest.raises(ValueError, match="href"):
        sanitize('<a href="http://x">y</a>', policy)


def test_add_link_rel_added_to_anchor_with_href() -> None:
    assert (
        sanitize('<a href="http://x">y</a>', Policy.relaxed()) == '<a href="http://x" rel="noopener noreferrer">y</a>'
    )


def test_add_link_rel_skipped_without_href() -> None:
    assert sanitize("<a>y</a>", Policy.relaxed()) == "<a>y</a>"


def test_add_link_rel_scans_other_attributes_for_href() -> None:
    # name (same length as href, different bytes) and title (different length) exercise both has_attr comparisons
    assert sanitize('<a name="n" title="t">y</a>', Policy.relaxed()) == '<a name="n" title="t">y</a>'


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        pytest.param('rel="x" REL="y"', '<a rel="noopener" REL="y" href="http://x"></a>', id="exact-before-variant"),
        pytest.param('REL="y" rel="x"', '<a rel="noopener" href="http://x"></a>', id="variant-before-exact"),
    ],
)
def test_add_link_rel_replaces_exact_rel_ahead_of_case_variants(attributes: str, expected: str) -> None:
    # the HTML reparse keeps the first rel, so the forced value must land on the exact name whatever case variants sit
    # around it in a parse_xml element
    policy = Policy(
        tags=frozenset({"r", "a"}),
        attributes={"a": frozenset({"href", "rel", "REL"})},
        add_link_rel=frozenset({"noopener"}),
    )
    root = parse_xml(f'<r><a {attributes} href="http://x"/></r>').root
    assert root is not None
    assert sanitize_node(root, policy).html == f"<r>{expected}</r>"


def test_short_and_o_prefixed_attributes_are_not_event_handlers() -> None:
    policy = _allow_all({"x"}, {"*"})
    # a (one byte: too short to be on*), ox (starts with o but not on), title (does not start with o)
    assert sanitize('<x a="1" ox="2" title="t">y</x>', policy) == '<x a="1" ox="2" title="t">y</x>'


def test_comments_stripped_by_default() -> None:
    assert sanitize("a<!-- c -->b") == "ab"


def test_comments_kept_when_requested() -> None:
    assert sanitize("a<!-- c -->b", Policy(strip_comments=False)) == "a<!-- c -->b"


@pytest.mark.parametrize("wrapper", [pytest.param("{}", id="child"), pytest.param("<b>{}</b>", id="nested")])
def test_comment_inside_renamed_textarea_is_dropped(wrapper: str) -> None:
    # a kept comment is written verbatim, and a reparse reads one below a textarea as RCDATA its text can end
    policy = Policy(tags=frozenset({"textarea", "b", "svg"}), transform_tags={"note": "textarea"}, strip_comments=False)
    html = f"<svg><!--s--></svg><note>{wrapper.format('<!--</textarea><i>x</i>-->')}</note>"
    assert sanitize(html, policy) == f"<svg><!--s--></svg><textarea>{wrapper.format('')}</textarea>"


def test_comment_inside_built_textarea_is_dropped() -> None:
    root = E.div(Comment("a"), E.textarea(Comment("</textarea><i>x</i>"), "t"))
    policy = Policy(tags=frozenset({"div", "textarea"}), strip_comments=False)
    assert sanitize_node(root, policy).html == "<div><!--a--><textarea>t</textarea></div>"


def test_comment_inside_textarea_root_is_dropped() -> None:
    root = E.textarea(Comment("</textarea><i>x</i>"), "t", E.b(Comment("c")))
    policy = Policy(tags=frozenset({"b"}), strip_comments=False)
    assert sanitize_node(root, policy).html == "<textarea>t<b></b></textarea>"


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<svg><!--c--><circle></circle></svg>", id="svg"),
        pytest.param("<math><!--c--><mi>x</mi></math>", id="math"),
    ],
)
def test_comment_leading_a_foreign_element_under_a_removed_div_is_kept(html: str) -> None:
    # a built tree takes the balancing walk, where the removed inner div is a barrier that settles the b and the
    # foreign element below it
    policy = Policy(
        tags=frozenset({"b", "svg", "math", "circle", "mi"}),
        on_disallowed_tag=OnDisallowed.STRIP,
        strip_comments=False,
    )
    root = E.div(E.div(E.b(*parse_fragment(html).children)))
    assert sanitize_node(root, policy).inner_html == f"<b>{html}</b>"


_FOREIGN_TEXTAREA: Final[str] = "<svg><textarea>t<!--</textarea><br>--></textarea><!--s--></svg>"


def test_comment_inside_foreign_textarea_inside_select_is_dropped() -> None:
    # the "in select" insertion mode ignores the <svg> start tag and leaves the select at <textarea>, so the SVG
    # element the parser built here is an HTML textarea to a parser that predates customizable select
    policy = Policy(tags=frozenset({"select", "svg", "textarea"}), strip_comments=False)
    assert sanitize(f"<select>{_FOREIGN_TEXTAREA}</select>", policy) == (
        "<select><svg><textarea>t</textarea><!--s--></svg></select>"
    )


def test_comment_inside_foreign_textarea_root_is_dropped() -> None:
    # serialized on its own, the SVG element named textarea is an HTML one to whatever parses the result
    root = parse_fragment(_FOREIGN_TEXTAREA).select_one("textarea")
    assert root is not None
    assert sanitize_node(root, Policy(strip_comments=False)).html == "<textarea>t</textarea>"


_FOREIGN_SELECT_STYLE: Final[str] = (
    "<svg><select><foreignObject><style>p{color:red}</style></foreignObject></select></svg>"
)
_FOREIGN_SELECT_STYLE_POLICY: Final[Policy] = Policy(tags=frozenset({"svg", "select", "foreignObject", "style"}))


@pytest.mark.parametrize(
    ("root", "expected"),
    [
        pytest.param(
            "svg",
            "<select><foreignObject>&lt;style&gt;p{color:red}&lt;/style&gt;</foreignObject></select>",
            id="svg",
        ),
        pytest.param(
            "select",
            "<foreignObject>&lt;style&gt;p{color:red}&lt;/style&gt;</foreignObject>",
            id="select",
        ),
    ],
)
def test_style_element_inside_foreign_select_root_is_not_kept(root: str, expected: str) -> None:
    # a subtree serialized out of its SVG context reads a select below it as an HTML one, so the style under it is
    # escaped whichever element of the subtree the call starts at
    node = parse_fragment(_FOREIGN_SELECT_STYLE).select_one(root)
    assert node is not None
    assert sanitize_node(node, _FOREIGN_SELECT_STYLE_POLICY).inner_html == expected


def test_sanitize_uses_the_output_context_for_foreign_children() -> None:
    article = parse("<math><article><svg><mi><style><p>text</p>{}</style></mi></svg></article></math>").find("article")
    assert article is not None
    result = sanitize(article, Policy(tags=frozenset({"svg", "mi", "style"})))
    assert "<style>" not in result
    assert "text" in result


def test_style_element_inside_foreign_select_is_not_kept() -> None:
    assert sanitize(_FOREIGN_SELECT_STYLE, _FOREIGN_SELECT_STYLE_POLICY) == (
        "<svg><select><foreignObject>&lt;style&gt;p{color:red}&lt;/style&gt;</foreignObject></select></svg>"
    )


def test_policy_basic_is_the_default_allowlist() -> None:
    assert Policy.basic().tags == DEFAULT_TAGS


def test_strict_escapes_everything() -> None:
    assert sanitize("<b>x</b>", Policy.strict()) == "&lt;b&gt;x&lt;/b&gt;"


def test_relaxed_allows_rich_content() -> None:
    assert sanitize("<h1>T</h1><table><tr><td>c</td></tr></table>", Policy.relaxed()) == (
        "<h1>T</h1><table><tbody><tr><td>c</td></tr></tbody></table>"
    )


def test_sanitizer_is_reusable() -> None:
    sanitizer = Sanitizer(Policy.relaxed())
    assert sanitizer.sanitize("<h1>a</h1>") == "<h1>a</h1>"
    assert sanitizer.sanitize("<h2>b</h2>") == "<h2>b</h2>"


@pytest.mark.parametrize(
    ("field", "value", "type_name"),
    [
        pytest.param("tags", ["b"], "list", id="tags"),
        pytest.param("url_schemes", ["http"], "list", id="url_schemes"),
        pytest.param("remove_with_content", ["x"], "list", id="remove_with_content"),
        pytest.param("css_properties", "color", "str", id="css_properties"),
        pytest.param("attribute_prefixes", ["data-"], "list", id="attribute_prefixes"),
        pytest.param("media_hosts", ["x.com"], "list", id="media_hosts"),
    ],
)
def test_non_set_policy_field_raises_typeerror(field: str, value: list[str] | str, type_name: str) -> None:
    # a set-typed field given a non-set once reached a bare C SystemError deep in the walk; it now fails with a clear
    # TypeError naming the offending field and the type it got
    policy = Policy(**{field: value})  # ty: ignore[invalid-argument-type]  # the wrong type is what the guard rejects
    with pytest.raises(TypeError, match=rf"Policy\.{field} must be a set or frozenset, got {type_name}"):
        sanitize("<b>x", policy)


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        pytest.param({"a": ["href"]}, r"Policy\.attributes values must be a set or frozenset, got list", id="list"),
        pytest.param({"a": "href"}, r"Policy\.attributes values must be a set or frozenset, got str", id="str"),
        pytest.param({"a": 5}, r"Policy\.attributes values must be a set or frozenset, got int", id="int"),
        pytest.param(5, "'int' object is not iterable", id="not-a-mapping"),
    ],
)
def test_non_set_policy_attributes_value_raises_typeerror(
    attributes: dict[str, list[str] | str | int] | int, message: str
) -> None:
    policy = Policy(attributes=cast("dict[str, frozenset[str]]", attributes))
    with pytest.raises(TypeError, match=message):
        sanitize("<a href=x>l</a>", policy)


class _Items(Mapping[str, str]):
    # a Mapping whose items() hands back whatever it was given, pairs or not
    def __init__(self, items: list[tuple[str] | int]) -> None:
        self._items = items

    def __getitem__(self, key: str) -> str:
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return len(self._items)

    def items(self) -> list[tuple[str] | int]:  # ty: ignore[incompatible-method-override]  # the lie is the point
        return self._items


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        pytest.param(
            {"set_attributes": {"a": {"rel": 5}}},
            r"Policy\.set_attributes attribute values must be str, got int",
            id="set-attributes-int-value",
        ),
        pytest.param(
            {"set_attributes": {"a": {"rel": b"x"}}},
            r"Policy\.set_attributes attribute values must be str, got bytes",
            id="set-attributes-bytes-value",
        ),
        pytest.param(
            {"set_attributes": {"a": {5: "x"}}},
            r"Policy\.set_attributes attribute names must be str, got int",
            id="set-attributes-int-name",
        ),
        pytest.param(
            {"set_attributes": {5: {"rel": "x"}}},
            r"Policy\.set_attributes keys must be str, got int",
            id="set-attributes-int-tag",
        ),
        pytest.param(
            {"set_attributes": {"a": 5}},
            r"Policy\.set_attributes values must be a mapping, got int",
            id="set-attributes-int-table",
        ),
        pytest.param(
            {"set_attributes": 5}, r"Policy\.set_attributes must be a mapping, got int", id="set-attributes-int"
        ),
        pytest.param(
            {"set_attributes": _Items([("a",)])},
            r"Policy\.set_attributes items\(\) must yield \(key, value\) pairs, got tuple",
            id="set-attributes-one-tuple",
        ),
        pytest.param(
            {"set_attributes": _Items([5])},
            r"Policy\.set_attributes items\(\) must yield \(key, value\) pairs, got int",
            id="set-attributes-int-item",
        ),
        pytest.param(
            {"set_attributes": {"a": _Items([5])}},
            r"Policy\.set_attributes items\(\) must yield \(key, value\) pairs, got int",
            id="set-attributes-inner-int-item",
        ),
        pytest.param(
            {"attribute_values": _Items([("a",)])},
            r"Policy\.attribute_values items\(\) must yield \(key, value\) pairs, got tuple",
            id="attribute-values-one-tuple",
        ),
        pytest.param(
            {"attribute_values": {"a": {"title": [5]}}},
            r"Policy\.attribute_values allowed values must be str, got int",
            id="attribute-values-int-value",
        ),
        pytest.param(
            {"attribute_values": {"a": {"title": "safe"}}},
            r"Policy\.attribute_values allowed values must be a collection, not str",
            id="attribute-values-str",
        ),
        pytest.param(
            {"allowed_styles": _Items([("p",)])},
            r"Policy\.allowed_styles items\(\) must yield \(key, value\) pairs, got tuple",
            id="allowed-styles-one-tuple",
        ),
        pytest.param(
            {"allowed_styles": {"p": {"color": [5]}}},
            r"Policy\.allowed_styles patterns must be str or re\.Pattern\[str\], got int",
            id="allowed-styles-int-pattern",
        ),
        pytest.param(
            {"allowed_styles": {"p": {"color": [re.compile(rb"red")]}}},
            r"Policy\.allowed_styles patterns must be str or re\.Pattern\[str\], got re\.Pattern\[bytes\]",
            id="allowed-styles-bytes-pattern",
        ),
        pytest.param(
            {"allowed_styles": {"p": {"color": "red"}}},
            r"Policy\.allowed_styles pattern lists must be a collection, not str",
            id="allowed-styles-str",
        ),
        pytest.param(
            {"allowed_styles": {"p": {5: ["red"]}}},
            r"Policy\.allowed_styles property names must be str, got int",
            id="allowed-styles-int-property",
        ),
        pytest.param(
            {"attributes": {5: frozenset({"href"})}},
            r"Policy\.attributes keys must be str, got int",
            id="attributes-int-tag",
        ),
        pytest.param(
            {"transform_tags": _Items([("b",)])},
            r"Policy\.transform_tags items\(\) must yield \(key, value\) pairs, got tuple",
            id="transform-one-tuple",
        ),
        pytest.param(
            {"transform_tags": {5: "i"}}, r"Policy\.transform_tags keys must be str, got int", id="transform-int-source"
        ),
        pytest.param(
            {"transform_tags": {"b": Transform("i", {"c": 5})}},  # ty: ignore[invalid-argument-type]  # the guard
            r"Policy\.transform_tags attribute values must be str, got int",
            id="transform-int-attribute-value",
        ),
        pytest.param(
            {"transform_tags": {"b": Transform("i", {5: "x"})}},  # ty: ignore[invalid-argument-type]  # the guard
            r"Policy\.transform_tags attribute names must be str, got int",
            id="transform-int-attribute-name",
        ),
        pytest.param(
            {"transform_tags": {"b": Transform("i", 5)}},  # ty: ignore[invalid-argument-type]  # the guard
            r"Policy\.transform_tags attributes must be a mapping, got int",
            id="transform-int-attributes",
        ),
    ],
)
def test_mistyped_policy_mapping_raises_typeerror(
    fields: dict[str, object],  # simplint: ignore[imprecise-annotation]  # each case mistypes a different field
    message: str,
) -> None:
    # these shapes once crashed the interpreter, raised SystemError, or wrote bytes into an attribute value
    with pytest.raises(TypeError, match=message):
        Sanitizer(Policy(**fields))  # ty: ignore[invalid-argument-type]  # the wrong type is what the guard rejects


@pytest.mark.parametrize(
    ("value", "message"),
    [
        pytest.param(b"safe", r"^Policy\.attribute_values allowed values must be a collection, not bytes$", id="bytes"),
        pytest.param(
            bytearray(b"safe"),
            r"^Policy\.attribute_values allowed values must be a collection, not bytearray$",
            id="bytearray",
        ),
        pytest.param(5, r"^'int' object is not iterable$", id="int"),
    ],
)
def test_attribute_values_that_are_no_collection_raise_typeerror(value: bytes | bytearray | int, message: str) -> None:
    with pytest.raises(TypeError, match=message):
        Sanitizer(Policy(attribute_values={"a": {"title": value}}))  # ty: ignore[invalid-argument-type]  # the guard


class _UnreadableItems(_Items):
    def items(self) -> list[tuple[str] | int]:  # ruff:ignore[unused-self]  # it raises instead of reading
        msg = "unreadable"
        raise LookupError(msg)


class _UnreadableSet(set[str]):
    def __iter__(self) -> Iterator[str]:
        msg = "unreadable"
        raise LookupError(msg)


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"set_attributes": _UnreadableItems([])}, id="set-attributes-items"),
        pytest.param({"add_link_rel": _UnreadableSet({"noopener"})}, id="add-link-rel-iteration"),
    ],
)
def test_a_policy_read_error_propagates(fields: dict[str, _Items | set[str]]) -> None:
    with pytest.raises(LookupError, match=r"^unreadable$"):
        Sanitizer(Policy(**fields))  # ty: ignore[invalid-argument-type]  # one field per case, each well typed


def test_transform_tags_read_while_a_transform_empties_its_items() -> None:
    items: list[tuple[str, Transform | str]] = []

    class EmptyingTransform(Transform):
        def __getattribute__(self, name: str) -> str | Mapping[str, str]:
            items.clear()
            return super().__getattribute__(name)

    assert (len(_Items([("b",)])), "b" in _Items([("b",)]), [*_Items([("b",)])]) == (1, False, [])
    items.extend([("b", EmptyingTransform("strong")), ("i", "em")])
    sanitizer = Sanitizer(Policy(transform_tags=_Items(cast("list[tuple[str] | int]", items))))
    assert sanitizer.sanitize("<b>x</b><i>y</i>") == "<strong>x</strong><em>y</em>"
    assert items == []


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"set_attributes": {"a": {"\ud800": "x"}}}, id="set-attributes-name"),
        pytest.param({"transform_tags": {"b": "i\ud800"}}, id="transform-target"),
        pytest.param({"transform_tags": {"b": Transform("i", {"\ud800": "x"})}}, id="transform-attribute-name"),
        pytest.param({"attribute_prefixes": frozenset({"data-", "d\ud800"})}, id="attribute-prefix"),
        pytest.param({"attribute_prefixes": {"d\ud800"}}, id="attribute-prefix-mutable"),
    ],
)
def test_a_policy_name_that_cannot_encode_is_rejected_up_front(
    fields: dict[str, dict[str, dict[str, str]] | dict[str, str | Transform] | frozenset[str] | set[str]],
) -> None:
    with pytest.raises(UnicodeEncodeError):
        Sanitizer(Policy(**fields))  # ty: ignore[invalid-argument-type]  # one field per case, each well typed


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        pytest.param(
            {"set_attributes": {"a": {"x onclick": "d"}}},
            r"^Policy\.set_attributes attribute name 'x onclick' contains an invalid character: ' '",
            id="set-attributes-space",
        ),
        pytest.param(
            {"set_attributes": {"a": {"": "d"}}},
            r"^Policy\.set_attributes attribute name must not be empty$",
            id="set-attributes-empty",
        ),
        pytest.param(
            {"set_attributes": {"a": {"x=y": "d"}}},
            r"^Policy\.set_attributes attribute name 'x=y' contains an invalid character: '='",
            id="set-attributes-equals",
        ),
        pytest.param(
            {"transform_tags": {"b": Transform("i", {"": "d"})}},
            r"^Policy\.transform_tags attribute name must not be empty$",
            id="transform-attribute-empty",
        ),
        pytest.param(
            {"transform_tags": {"b": Transform("i", {"x>y": "d"})}},
            r"^Policy\.transform_tags attribute name 'x>y' contains an invalid character: '>'",
            id="transform-attribute-greater-than",
        ),
        pytest.param(
            {"transform_tags": {"b": "i onclick=alert(1)"}},
            r"^Policy\.transform_tags tag name 'i onclick=alert\(1\)' contains an invalid character: ' '",
            id="transform-target-space",
        ),
        pytest.param(
            {"transform_tags": {"b": Transform("i/b")}},
            r"^Policy\.transform_tags tag name 'i/b' contains an invalid character: '/'",
            id="transform-target-solidus",
        ),
        pytest.param(
            {"transform_tags": {"b": "1a"}},
            r"^Policy\.transform_tags tag '1a' must start with an ASCII letter$",
            id="transform-target-digit",
        ),
    ],
)
def test_a_policy_name_the_output_would_not_reparse_is_rejected(
    fields: dict[str, dict[str, dict[str, str]] | dict[str, str | Transform]], message: str
) -> None:
    # written verbatim, `x onclick` reparses as an onclick handler, and an empty name hung the walk
    with pytest.raises(ValueError, match=message):
        Sanitizer(Policy(**fields))  # ty: ignore[invalid-argument-type]  # one field per case, each well typed


def test_names_the_output_reparses_unchanged_are_written() -> None:
    policy = Policy(
        tags=frozenset({"i", "svg"}),
        attributes={"i": frozenset({"data-x", "aria-label", 'x"y', "é"}), "svg": frozenset({"xlink:href", "xml:lang"})},
        set_attributes={"svg": {"xlink:href": "#a", "xml:lang": "en"}},
        transform_tags={"b": Transform("I", {"data-x": "1", "aria-label": "l", 'x"y': "q", "é": "e"})},
    )
    once = sanitize("<b>t</b><svg></svg>", policy)
    assert (once, parse_fragment(once).inner_html) == (
        '<i data-x="1" aria-label="l" x"y="q" é="e">t</i><svg xlink:href="#a" xml:lang="en"></svg>',
        '<i data-x="1" aria-label="l" x"y="q" é="e">t</i><svg xlink:href="#a" xml:lang="en"></svg>',
    )


def test_a_transform_target_isinstance_error_propagates() -> None:
    with pytest.raises(LookupError):
        Sanitizer(Policy(transform_tags={"b": _ClassLookupFails()}))  # ty: ignore[invalid-argument-type]  # the guard


class _ClassLookupFails:
    @property
    def __class__(self) -> type:  # isinstance reads it and must see it fail
        raise LookupError(self)


def test_policy_keys_and_values_are_read_as_plain_str() -> None:
    # a str subclass reaching the walk would run its own comparison there; the compiled policy holds plain copies
    policy = Policy(
        tags=frozenset({"a", "b", "i"}),
        attributes={_Raising("a"): frozenset({"href", "rel"})},
        set_attributes={_Raising("a"): {_Raising("rel"): _Raising("nofollow")}},
        attribute_values={_Raising("a"): {_Raising("href"): frozenset({_Raising("/x")})}},
        transform_tags={_Raising("b"): Transform(_Raising("i"), {_Raising("title"): _Raising("t")})},
    )
    assert sanitize('<a href="/x">t</a><b>u</b>', policy) == '<a href="/x" rel="nofollow">t</a><i>u</i>'


class _Raising(str):  # ruff:ignore[subclass-builtin]  # the policy must copy a str subclass out of its keys
    __slots__ = ()
    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        raise AssertionError(other)


class _TagSet(set[str]):
    pass


class _TagFrozenSet(frozenset[str]):
    pass


@pytest.mark.parametrize(
    "tags",
    [
        pytest.param({"b"}, id="set"),
        pytest.param(frozenset({"b"}), id="frozenset"),
        pytest.param(_TagSet({"b"}), id="set-subclass"),
        pytest.param(_TagFrozenSet({"b"}), id="frozenset-subclass"),
    ],
)
def test_set_and_frozenset_tags_are_accepted(tags: frozenset[str]) -> None:
    # every set-like type (including subclasses) passes the type guard and sanitizes normally
    assert sanitize("<b>x</b>", Policy(tags=tags)) == "<b>x</b>"


@pytest.mark.parametrize(
    "names",
    [
        pytest.param(_TagSet({"href"}), id="set-subclass"),
        pytest.param(_TagFrozenSet({"href"}), id="frozenset-subclass"),
    ],
)
def test_set_subclass_attribute_names_are_accepted(names: frozenset[str]) -> None:
    assert sanitize('<a href="x" title="t">l</a>', Policy(attributes={"a": names})) == '<a href="x">l</a>'


def test_an_attribute_name_comparison_error_propagates() -> None:
    with pytest.raises(AssertionError, match="href"):
        sanitize('<a href="x">l</a>', Policy(attributes={"a": frozenset({_Raising("href")})}))


@pytest.mark.parametrize("disposition", [pytest.param("escape", id="str"), pytest.param(None, id="none")])
def test_on_disallowed_tag_must_be_an_enum_member(disposition: str | None) -> None:
    with pytest.raises(TypeError, match=r"Policy\.on_disallowed_tag must be an OnDisallowed, got"):
        Sanitizer(Policy(on_disallowed_tag=disposition))  # ty: ignore[invalid-argument-type]  # the guard is the point


def test_escape_propagates_a_child_filter_error() -> None:
    def boom(_tag: str, name: str, _value: str) -> str:
        raise ValueError(name)

    # default policy escapes <unknown> and allows the <a> inside it, whose attribute filter raises
    with pytest.raises(ValueError, match="href"):
        sanitize('<unknown><a href="http://x">y</a></unknown>', Policy(attribute_filter=boom))


def test_node_propagates_a_filter_error() -> None:
    def boom(_tag: str, name: str, _value: str) -> str:
        raise ValueError(name)

    policy = Policy(tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, attribute_filter=boom)
    with pytest.raises(ValueError, match="href"):
        sanitize_node(parse_fragment('<a href="http://x">y</a>'), policy)


def test_strip_propagates_a_child_filter_error() -> None:
    def boom(_tag: str, name: str, _value: str) -> str:
        raise ValueError(name)

    policy = Policy(on_disallowed_tag=OnDisallowed.STRIP, attribute_filter=boom)
    with pytest.raises(ValueError, match="href"):
        sanitize('<div><a href="http://x">y</a></div>', policy)


def test_module_constants_match_bleach_defaults() -> None:
    assert (
        frozenset({
            "a",
            "abbr",
            "acronym",
            "b",
            "blockquote",
            "code",
            "em",
            "i",
            "li",
            "ol",
            "strong",
            "ul",
        })
        == DEFAULT_TAGS
    )
    assert dict(DEFAULT_ATTRIBUTES) == {
        "a": frozenset({"href", "title"}),
        "abbr": frozenset({"title"}),
        "acronym": frozenset({"title"}),
    }
    assert frozenset({"http", "https", "mailto"}) == DEFAULT_SCHEMES


def test_attribute_prefix_allows_matching_family() -> None:
    out = sanitize(
        '<a href="http://x" data-id="1" data-role="nav" class="c">y</a>', _prefix_policy(frozenset({"data-"}))
    )
    assert out == '<a href="http://x" data-id="1" data-role="nav">y</a>'


def _prefix_policy(prefixes: frozenset[str]) -> Policy:
    # Allow <a href> plus any attribute matching one of the given name prefixes.
    return Policy(tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, attribute_prefixes=prefixes)


def test_attribute_prefix_multiple_prefixes_each_allow() -> None:
    policy = _prefix_policy(frozenset({"data-", "aria-"}))
    assert sanitize('<a href="http://x" aria-label="l" data-x="1">y</a>', policy) == (
        '<a href="http://x" aria-label="l" data-x="1">y</a>'
    )


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("dat", id="shorter-than-prefix"),
        pytest.param("datax", id="same-length-mismatch"),
        pytest.param("role", id="unrelated"),
    ],
)
def test_attribute_prefix_non_matching_name_dropped(name: str) -> None:
    # a name shorter than the prefix, or the prefix length but a different byte, is not a prefix match
    assert sanitize(f'<a href="http://x" {name}="1">y</a>', _prefix_policy(frozenset({"data-"}))) == (
        '<a href="http://x">y</a>'
    )


def test_attribute_prefix_default_policy_drops_data_attributes() -> None:
    # without a configured prefix set, prefix matching pays nothing and data-* is not admitted
    assert sanitize('<a href="http://x" data-id="1">y</a>') == '<a href="http://x">y</a>'


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("data-", id="ascii"),
        pytest.param("é-", id="latin1"),
        pytest.param("東京-", id="bmp"),
        pytest.param("😀-", id="astral"),
    ],
)
def test_attribute_prefix_unicode_names(prefix: str) -> None:
    policy: Final[Policy] = Policy(tags=frozenset({"p"}), attributes={}, attribute_prefixes=frozenset({prefix}))
    assert sanitize(f'<p {prefix}id="1" {prefix}role="2" other="3">x</p>', policy) == (
        f'<p {prefix}id="1" {prefix}role="2">x</p>'
    )


def test_attribute_prefix_mutation_from_callback() -> None:
    prefixes: Final[set[str]] = {"data-"}

    def change_prefixes(_tag: str, name: str, value: str) -> str:
        if name == "data-first":
            prefixes.clear()
            prefixes.add("aria-")
        return value

    policy: Final[Policy] = Policy(
        tags=frozenset({"p"}),
        attributes={},
        attribute_prefixes=cast("frozenset[str]", prefixes),
        attribute_filter=change_prefixes,
    )
    assert sanitize('<p data-first="1" data-second="2" aria-label="3">x</p>', policy) == (
        '<p data-first="1" aria-label="3">x</p>'
    )


@pytest.mark.parametrize(
    "attributes",
    [pytest.param({"a": frozenset({"href"})}, id="exact-rules"), pytest.param({}, id="no-exact-rules")],
)
@pytest.mark.parametrize("count", [pytest.param(1, id="single"), pytest.param(32, id="compacted")])
def test_attribute_prefix_surrogate_added_after_build_raises(attributes: dict[str, frozenset[str]], count: int) -> None:
    prefixes: Final[set[str]] = set()
    sanitizer: Final[Sanitizer] = Sanitizer(
        Policy(tags=frozenset({"a"}), attributes=attributes, attribute_prefixes=cast("frozenset[str]", prefixes))
    )
    prefixes.add("\ud800")
    html: Final[str] = f"""<a {" ".join(f'data-{index}="1"' for index in range(count))}>x</a>"""
    with pytest.raises(UnicodeEncodeError, match="surrogates not allowed"):
        sanitizer.sanitize(html)


def test_attribute_prefix_empty_string_raises_valueerror() -> None:
    with pytest.raises(ValueError, match="attribute_prefixes must not contain an empty prefix"):
        sanitize("<a>y</a>", _prefix_policy(frozenset({""})))


def test_attribute_prefix_non_string_raises_typeerror() -> None:
    policy = _prefix_policy(frozenset({123}))  # ty: ignore[invalid-argument-type]  # a non-str prefix is rejected
    with pytest.raises(TypeError, match="attribute_prefixes must contain only str, got int"):
        sanitize("<a>y</a>", policy)


@pytest.mark.parametrize(
    ("value", "kept"),
    [pytest.param("_blank", True, id="allowed"), pytest.param("_top", False, id="disallowed")],
)
def test_attribute_value_allowlist_restricts_target(value: str, kept: bool) -> None:  # ruff:ignore[boolean-annotated-positional-parameter]  # the parametrized flag selects the expected outcome
    out = sanitize(f'<a href="http://x" target="{value}">y</a>', _value_policy())
    assert (f'target="{value}"' in out) is kept


def _value_policy() -> Policy:
    # Allow <a href target> and <b>, restricting <a target> to two literal values.
    return Policy(
        tags=frozenset({"a", "b"}),
        attributes={"a": frozenset({"href", "target"}), "b": frozenset({"target"})},
        attribute_values={"a": {"target": frozenset({"_blank", "_self"})}},
    )


def test_attribute_value_allowlist_leaves_unrestricted_attribute() -> None:
    # href has no value entry, so its value is not constrained
    assert sanitize('<a href="http://weird" target="_self">y</a>', _value_policy()) == (
        '<a href="http://weird" target="_self">y</a>'
    )


def test_attribute_value_allowlist_leaves_unrestricted_tag() -> None:
    # <b> is not keyed in attribute_values, so its target is unrestricted
    assert sanitize('<b target="_top">y</b>', _value_policy()) == '<b target="_top">y</b>'


def test_attribute_value_allowlist_only_narrows_never_allows() -> None:
    # target is absent from <a>'s attribute allowlist, so a value entry cannot resurrect it
    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"href"})},
        attribute_values={"a": {"target": frozenset({"_blank"})}},
    )
    assert sanitize('<a href="http://x" target="_blank">y</a>', policy) == '<a href="http://x">y</a>'


@pytest.mark.parametrize("tag", ["video", "audio", "source", "track"])
def test_media_host_allowlist_keeps_allowed_host(tag: str) -> None:
    policy = _media_policy(frozenset({"youtube.com"}))
    assert f'<{tag} src="https://youtube.com/e/x">' in sanitize(f'<{tag} src="https://youtube.com/e/x">', policy)


def _media_policy(hosts: frozenset[str], *, extra_attrs: frozenset[str] = frozenset()) -> Policy:
    # Allow the embedded-media elements plus <img>, gating their src by host allowlist.
    return Policy(
        tags=frozenset({"video", "audio", "source", "track", "img"}),
        attributes={"*": frozenset({"src"}) | extra_attrs},
        media_hosts=hosts,
    )


@pytest.mark.parametrize(
    ("src", "kept"),
    [
        pytest.param("https://youtube.com/e/x", True, id="scheme-host-path"),
        pytest.param("https://youtube.com", True, id="host-no-path"),
        pytest.param("https://youtube.com?q=1", True, id="host-query"),
        pytest.param("https://youtube.com#f", True, id="host-fragment"),
        pytest.param("https://youtube.com:8080/x", True, id="host-port"),
        pytest.param("https://user@youtube.com/x", True, id="host-userinfo"),
        pytest.param("//youtube.com/x", True, id="protocol-relative"),
        pytest.param("https://evil.com/x", False, id="disallowed-host"),
        pytest.param("https:///x", False, id="empty-host"),
        pytest.param("local.mp4", False, id="relative-no-authority"),
        pytest.param("/local.mp4", False, id="rooted-relative"),
        pytest.param("x", False, id="single-char"),
        pytest.param("https:ab", False, id="allowed-scheme-opaque"),
        pytest.param("https:/x", False, id="allowed-scheme-one-slash"),
    ],
)
def test_media_host_allowlist_gates_src(src: str, kept: bool) -> None:  # ruff:ignore[boolean-annotated-positional-parameter]  # the parametrized flag selects the expected outcome
    out = sanitize(f'<video src="{src}">', _media_policy(frozenset({"youtube.com"})))
    assert ("src=" in out) is kept


def test_media_host_allowlist_matches_host_case_insensitively() -> None:
    assert 'src="https://YouTube.COM/x"' in sanitize(
        '<video src="https://YouTube.COM/x">', _media_policy(frozenset({"youtube.com"}))
    )


def test_media_host_allowlist_rejects_overlong_host() -> None:
    host = f"{'a' * 300}.com"
    assert "src=" not in sanitize(f'<video src="https://{host}/x">', _media_policy(frozenset({"youtube.com"})))


def test_media_host_allowlist_does_not_touch_non_media_src() -> None:
    # <img> is not an embedded-media element, so its src is not host-gated
    assert sanitize('<img src="https://evil.com/x">', _media_policy(frozenset({"youtube.com"}))) == (
        '<img src="https://evil.com/x">'
    )


def test_media_host_allowlist_skips_non_src_media_attributes() -> None:
    # only src is host-gated; a sibling attribute on the same media element is untouched
    policy = _media_policy(frozenset({"youtube.com"}), extra_attrs=frozenset({"alt", "width"}))
    out = sanitize('<video src="https://youtube.com/x" alt="a" width="10">', policy)
    assert 'src="https://youtube.com/x"' in out
    assert 'alt="a"' in out
    assert 'width="10"' in out


def test_media_host_default_policy_leaves_src_unrestricted() -> None:
    # with no media_hosts configured, the host check pays nothing and any allowed-scheme src survives
    policy = Policy(tags=frozenset({"video"}), attributes={"*": frozenset({"src"})})
    assert 'src="https://evil.com/x"' in sanitize('<video src="https://evil.com/x">', policy)


@pytest.mark.parametrize(
    ("src", "kept"),
    [
        pytest.param("https://evil.com@youtube.com/x", True, id="userinfo-evil-host-allowed"),
        pytest.param("https://youtube.com@evil.com/x", False, id="userinfo-allowed-host-evil"),
        pytest.param("https://good.com@evil.com/x", False, id="userinfo-and-host-evil"),
        pytest.param("https://user@name@youtube.com/x", True, id="double-at-last-wins"),
        pytest.param("http://youtube.com:80@evil.com/x", False, id="port-shaped-userinfo-host-evil"),
        pytest.param("https://youtube.com.evil.com/x", False, id="suffix-confusion"),
        pytest.param("https://youtube.com.evil.com", False, id="suffix-confusion-no-path"),
        pytest.param("https://youtube.com./x", True, id="trailing-dot-host-listed"),
        pytest.param("https://youtu\tbe.com/x", False, id="embedded-tab-blocked"),
        pytest.param("https://\tyoutube.com/x", False, id="leading-tab-blocked"),
        pytest.param("https://[::1]/x", False, id="ipv6-literal-blocked"),
        pytest.param("https://[::1]:8080/x", False, id="ipv6-literal-with-port-blocked"),
        pytest.param("https://user@[dead::beef]/x", False, id="ipv6-with-userinfo-blocked"),
    ],
)
def test_media_host_allowlist_host_confusion(src: str, kept: bool) -> None:  # ruff:ignore[boolean-annotated-positional-parameter]  # the parametrized flag selects the expected outcome
    # host-confusion parity: userinfo tricks resolve to the real host (the last '@' wins), a suffixed or
    # whitespace-obfuscated host never masquerades as the listed one, and an IPv6 literal is always rejected
    out = sanitize(f'<video src="{src}">', _media_policy(frozenset({"youtube.com", "youtube.com."})))
    assert ("src=" in out) is kept


@pytest.mark.parametrize(
    ("src", "kept"),
    [
        pytest.param(" //attacker.test/://videos.test/x", False, id="leading-space-protocol-relative"),
        pytest.param("\x01//attacker.test/://videos.test/x", False, id="leading-control-protocol-relative"),
        pytest.param("/\t/attacker.test/://videos.test/x", False, id="tab-between-slashes"),
        pytest.param("\\\t\\attacker.test/://videos.test/x", False, id="tab-between-backslashes"),
        pytest.param("https:\t//attacker.test/://videos.test/x", False, id="tab-after-scheme"),
        pytest.param("https:/\t/attacker.test/x://videos.test/x", False, id="tab-between-scheme-slashes"),
        pytest.param("http:attacker.test/://videos.test/x", False, id="special-scheme-no-slashes"),
        pytest.param("https://attacker.test/://videos.test/x", False, id="decoy-in-path"),
        pytest.param("https://attacker.test?u=https://videos.test/x", False, id="decoy-in-query"),
        pytest.param("//attacker.test#https://videos.test/x", False, id="decoy-in-fragment"),
        pytest.param("/x://videos.test/x", False, id="rooted-relative-decoy"),
        pytest.param("x/y://videos.test/x", False, id="relative-path-decoy"),
        pytest.param("1https://videos.test/x", False, id="digit-led-relative-decoy"),
        pytest.param(" https://videos.test/x", True, id="leading-space-allowed-host"),
        pytest.param("\n//videos.test/x", True, id="leading-newline-protocol-relative-allowed-host"),
        pytest.param("ht\ntps://videos.test/x", True, id="newline-in-scheme-allowed-host"),
        pytest.param("https://videos.test/://attacker.test/x", True, id="allowed-host-foreign-decoy"),
        pytest.param(" ", False, id="whitespace-only"),
        pytest.param("\t\n", False, id="controls-only"),
    ],
)
def test_media_host_allowlist_reads_authority_where_browser_does(src: str, *, kept: bool) -> None:
    # a browser opens the authority only after the scheme or at the start, so a later "://" is path, query, or fragment
    assert ("src=" in sanitize(f'<video src="{src}">', _media_policy(frozenset({"videos.test"})))) is kept


@pytest.mark.parametrize(
    ("src", "kept"),
    [
        pytest.param("foo://videos.test/x", True, id="non-special-allowed-host"),
        pytest.param("foo://attacker.test\\@videos.test/x", True, id="non-special-backslash-userinfo-allowed-host"),
        pytest.param("foo://videos.test\\@attacker.test/x", False, id="non-special-backslash-userinfo-decoy"),
        pytest.param("foo://videos.test\\x", False, id="non-special-backslash-in-host"),
        pytest.param("foo:\\\\videos.test/x", False, id="non-special-backslashes-open-no-authority"),
        pytest.param("f\too://videos.test\\@attacker.test/x", False, id="non-special-tab-in-scheme"),
        pytest.param("https://videos.test\\@attacker.test/x", True, id="special-backslash-ends-authority"),
        pytest.param("ht\ntps://videos.test\\@attacker.test/x", True, id="special-newline-in-scheme"),
        pytest.param(
            "custom+scheme://videos.test\\@attacker.test/x", False, id="non-special-long-scheme-userinfo-decoy"
        ),
        pytest.param("\\\\videos.test/x", True, id="relative-backslash-allowed-host"),
        pytest.param("\\\\attacker.test/x", False, id="relative-backslash-decoy"),
    ],
)
def test_media_host_allowlist_backslash_follows_scheme(src: str, *, kept: bool) -> None:
    # a browser reads '\' as '/' only under a special scheme (a value without one is relative to a special base);
    # under any other scheme it is part of the host
    policy = Policy(
        tags=frozenset({"video"}),
        attributes={"*": frozenset({"src"})},
        url_schemes=frozenset({"http", "https", "foo", "custom+scheme"}),
        media_hosts=frozenset({"videos.test"}),
    )
    assert ("src=" in sanitize(f'<video src="{src}">', policy)) is kept


def test_media_host_ipv6_literal_rejected_even_when_listed() -> None:
    # the shared authority parser extracts ::1 from [::1], but the sanitizer still rejects an IPv6 literal so a
    # bracketed host admits no media src -- the pre-unification behavior, kept so routing never weakens the allowlist
    policy = _media_policy(frozenset({"youtube.com", "::1"}))
    assert "src=" not in sanitize('<video src="https://[::1]/x">', policy)


@pytest.mark.parametrize(
    ("src", "kept"),
    [
        pytest.param("https://evil.com\\@youtube.com/x", False, id="backslash-userinfo-host-evil"),
        pytest.param("//evil.com\\@youtube.com/x", False, id="protocol-relative-backslash"),
        pytest.param("https:\\\\evil.com\\@youtube.com/x", False, id="backslash-authority-opener"),
        pytest.param("https://youtube.com\\@evil.com/x", True, id="backslash-ends-authority-at-listed-host"),
        pytest.param("https://youtube.com/a\\b", True, id="backslash-in-path-keeps-host"),
    ],
)
def test_media_host_allowlist_rejects_backslash_authority(src: str, *, kept: bool) -> None:
    # a browser ends a special-scheme authority at '\', so evil.com\@youtube.com resolves to evil.com
    assert ("src=" in sanitize(f'<video src="{src}">', _media_policy(frozenset({"youtube.com"})))) is kept


def test_report_records_a_removed_element() -> None:
    out, removed = sanitize_report("<p>ok <script>evil()</script> done</p>")
    assert Removed("script", None) in removed
    assert "evil" in out
    assert "<script>" not in out


def test_report_records_a_dropped_attribute() -> None:
    _, removed = sanitize_report('<a href="http://x" onclick="bad()">k</a>')
    assert removed == [Removed("a", "onclick")]


def test_report_records_a_disallowed_url_attribute() -> None:
    _, removed = sanitize_report('<a href="javascript:alert(1)">x</a>')
    assert removed == [Removed("a", "href")]


def test_report_orders_records_as_the_walk_reaches_them() -> None:
    _, removed = sanitize_report('<a class="c" title="t" href="ftp://x">k</a>')
    assert removed == [Removed("a", "class"), Removed("a", "href")]


def test_report_is_empty_when_nothing_is_dropped() -> None:
    out, removed = sanitize_report('<a href="http://x" title="t">ok</a>')
    assert removed == []
    assert out == '<a href="http://x" title="t">ok</a>'


def test_report_default_attribute_is_none() -> None:
    assert Removed("div") == Removed("div", None)


@pytest.fixture
def policy() -> Policy:
    return Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"href", "title", "id", "style"})},
        attribute_prefixes=frozenset({"data-"}),
        css_properties=frozenset({"color"}),
    )


@pytest.mark.parametrize("count", [0, 31, 32, 1_024])
def test_attribute_compaction_rejected_count(policy: Policy, count: int) -> None:
    attributes: Final[str] = "".join(f' bad-{index}="x"' for index in range(count))
    assert Sanitizer(policy).sanitize(f"<a{attributes}>x</a>") == "<a>x</a>"


@pytest.mark.parametrize("count", [0, 31, 32, 1_024])
def test_attribute_compaction_allowed_count(policy: Policy, count: int) -> None:
    attributes: Final[str] = "".join(f' data-{index}="x"' for index in range(count))
    assert Sanitizer(policy).sanitize(f"<a{attributes}>x</a>") == f"<a{attributes}>x</a>"


@pytest.mark.parametrize(
    ("attribute", "expected"),
    [
        pytest.param('href="javascript:alert(1)"', "", id="unsafe-url"),
        pytest.param('onclick="alert(1)"', "", id="event-handler"),
        pytest.param('style="color: red; position: fixed"', ' style="color: red"', id="style-safety"),
        pytest.param('href="/safe"', ' href="/safe"', id="safe-url"),
    ],
)
def test_attribute_compaction_safety(policy: Policy, attribute: str, expected: str) -> None:
    rejected: Final[str] = "".join(f' bad-{index}="x"' for index in range(32))
    assert Sanitizer(policy).sanitize(f"<a{rejected} {attribute}>x</a>") == f"<a{expected}>x</a>"


def test_attribute_compaction_retains_order(policy: Policy) -> None:
    attributes: Final[str] = "".join(f' bad-{index}="x" data-{index}="{index}"' for index in range(32))
    expected: Final[str] = "".join(f' data-{index}="{index}"' for index in range(32))
    assert Sanitizer(policy).sanitize(f"<a{attributes}>x</a>") == f"<a{expected}>x</a>"


def test_attribute_compaction_report_order(policy: Policy) -> None:
    rejected: Final[str] = "".join(f' bad-{index}="x"' for index in range(32))
    assert Sanitizer(policy).sanitize_report(f'<a first="x" href="javascript:x" onclick="x"{rejected}>x</a>') == (
        "<a>x</a>",
        [Removed("a", name) for name in ("first", "href", "onclick", *(f"bad-{index}" for index in range(32)))],
    )


def test_attribute_compaction_report_interleaves(policy: Policy) -> None:
    pairs: Final[list[str]] = [f' bad-{index}="x" data-{index}="x"' for index in range(32)]
    rest: Final[str] = ' onclick="x" title="t" last="x"'
    html: Final[str] = "".join(('<a first="x"', *pairs[:16], ' href="javascript:x"', *pairs[16:], rest, ">x</a>"))
    bad: Final[list[str]] = [f"bad-{index}" for index in range(32)]
    kept: Final[str] = "".join(f' data-{index}="x"' for index in range(32))
    assert Sanitizer(policy).sanitize_report(html) == (
        f'<a{kept} title="t">x</a>',
        [Removed("a", name) for name in ("first", *bad[:16], "href", *bad[16:], "onclick", "last")],
    )


@pytest.mark.parametrize(
    "callbacks",
    [
        pytest.param(Policy(), id="report"),
        pytest.param(Policy(attribute_filter=lambda _tag, _name, value: value), id="attribute-filter"),
        pytest.param(Policy(custom_element_check=lambda tag: tag == "x-card"), id="custom-element-check"),
        pytest.param(Policy(custom_attribute_check=lambda _tag, _name: True), id="custom-attribute-check"),
    ],
)
def test_attribute_compaction_report_matches_sanitize(policy: Policy, callbacks: Policy) -> None:
    sanitizer: Final[Sanitizer] = Sanitizer(
        replace(
            policy,
            attribute_filter=callbacks.attribute_filter,
            custom_element_check=callbacks.custom_element_check,
            custom_attribute_check=callbacks.custom_attribute_check,
        )
    )
    attributes: Final[str] = "".join(f' bad-{index}="x"' for index in range(4_096))
    html: Final[str] = f'<a{attributes} href="/safe">x</a>'
    out, removed = sanitizer.sanitize_report(html)
    assert (out, sanitizer.sanitize(html)) == ('<a href="/safe">x</a>', '<a href="/safe">x</a>')
    assert removed == [Removed("a", f"bad-{index}") for index in range(4_096)]


def test_attribute_compaction_custom_check_drops(policy: Policy) -> None:
    parts: Final[list[str]] = [f' bad-{index}="x"' for index in range(32)]
    parts[7] = ' bad-7="x" is="x"'
    attributes: Final[str] = "".join(parts)
    sanitizer: Final[Sanitizer] = Sanitizer(
        replace(
            policy,
            custom_element_check=lambda tag: tag == "x-card",
            custom_attribute_check=lambda _tag, name: name == "bad-7",
        )
    )
    assert sanitizer.sanitize_report(f"<x-card{attributes}>x</x-card>") == (
        '<x-card bad-7="x">x</x-card>',
        [Removed("x-card", name) for name in (*(f"bad-{index}" for index in range(7)), "is")]
        + [Removed("x-card", f"bad-{index}") for index in range(8, 32)],
    )


def test_attribute_compaction_custom_check_raises(policy: Policy) -> None:
    def boom(_tag: str, name: str) -> bool:
        raise ValueError(name)

    attributes: Final[str] = "".join(f' bad-{index}="x"' for index in range(32))
    sanitizer: Final[Sanitizer] = Sanitizer(
        replace(policy, custom_element_check=lambda tag: tag == "x-card", custom_attribute_check=boom)
    )
    with pytest.raises(ValueError, match="bad-0"):
        sanitizer.sanitize(f"<x-card{attributes}>x</x-card>")


@pytest.mark.parametrize(
    "callbacks",
    [
        pytest.param(Policy(), id="report"),
        pytest.param(Policy(attribute_filter=lambda _tag, _name, value: value), id="attribute-filter"),
    ],
)
def test_attribute_compaction_report_is_linear(policy: Policy, callbacks: Policy, work_steps: WorkSteps) -> None:
    sanitizer: Final[Sanitizer] = Sanitizer(replace(policy, attribute_filter=callbacks.attribute_filter))

    def markup(count: int) -> str:
        attributes: Final[str] = "".join(f' bad-{index:x}="x"' for index in range(count))
        return f'<a{attributes} href="/safe">x</a>'

    work_steps.assert_linear(lambda n: partial(sanitizer.sanitize_report, markup(n)), (500, 2000))
    assert sanitizer.sanitize_report(markup(500))[0] == '<a href="/safe">x</a>'


def test_attribute_compaction_filter_order(policy: Policy) -> None:
    names: Final[list[str]] = []

    def record(_tag: str, name: str, value: str) -> str:
        names.append(name)
        return value

    attributes: Final[str] = "".join(f' bad-{index}="x" data-{index}="x"' for index in range(32))
    Sanitizer(replace(policy, attribute_filter=record)).sanitize(f"<a{attributes}>x</a>")
    assert names == [f"data-{index}" for index in range(32)]


@pytest.mark.parametrize(
    ("prefix", "custom_attribute_check"),
    [
        pytest.param("bad-", lambda _tag, name: name.startswith("bad-"), id="custom-attributes"),
        pytest.param("data-", None, id="custom-element"),
    ],
)
def test_attribute_compaction_custom_checks(
    policy: Policy, prefix: str, custom_attribute_check: Callable[[str, str], bool] | None
) -> None:
    attributes: Final[str] = "".join(f' {prefix}{index}="x"' for index in range(32))
    sanitizer: Final[Sanitizer] = Sanitizer(
        replace(
            policy,
            custom_element_check=lambda tag: tag == "x-card",
            custom_attribute_check=custom_attribute_check,
        )
    )
    assert sanitizer.sanitize(f"<x-card{attributes}>x</x-card>") == f"<x-card{attributes}>x</x-card>"


def test_attribute_compaction_late_writes(policy: Policy) -> None:
    rejected: Final[str] = "".join(f' bad-{index}="x"' for index in range(32))
    sanitizer: Final[Sanitizer] = Sanitizer(
        replace(policy, set_attributes={"a": {"href": "javascript:x", "title": "kept", "onclick": "x"}})
    )
    assert sanitizer.sanitize(f"<a{rejected}>x</a>") == '<a title="kept">x</a>'


@pytest.mark.parametrize(
    ("attribute", "expected"),
    [
        pytest.param('id="heading"', 'id="user-content-heading"', id="named-property"),
        pytest.param('title="{{value}}"', 'title=" "', id="template-marker"),
    ],
)
def test_attribute_compaction_value_rewrites(policy: Policy, attribute: str, expected: str) -> None:
    rejected: Final[str] = "".join(f' bad-{index}="x"' for index in range(32))
    sanitizer: Final[Sanitizer] = Sanitizer(replace(policy, isolate_named_props=True, strip_template_markers=True))
    assert sanitizer.sanitize(f"<a{rejected} {attribute}>x</a>") == f"<a {expected}>x</a>"


def test_attribute_compaction_copies_source(policy: Policy) -> None:
    html: Final[str] = f"""<a{"".join(f' bad-{index}="x"' for index in range(32))} href="/safe">x</a>"""
    source: Final[Element] = parse_fragment(html)
    sanitized: Final[Element] = Sanitizer(policy).sanitize_node(source)
    assert (source.inner_html, sanitized.inner_html) == (html, '<a href="/safe">x</a>')


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param(0, "<p>x</p>", id="rejected"),
        pytest.param(1, f"""<p{"".join(f' data-{index}="x"' for index in range(1_024))}>x</p>""", id="allowed"),
        pytest.param(2, '<p data-a="x" data-b="x" data-c="x" data-d="x">x</p>' * 112, id="112-elements"),
    ],
)
def test_sanitize_attribute_benchmark(case: int, expected: str) -> None:
    sanitizer: Final[Sanitizer] = Sanitizer(Policy(tags=frozenset({"p"}), attribute_prefixes=frozenset({"data-"})))
    assert sanitizer.sanitize(cast("str", INPUTS["sanitize-attributes"]()[case][1])) == expected


_TEST_CUSTOM_ELEMENT_PREDICATE_PATTERN: Final[re.Pattern[str]] = re.compile(r"^x-a$")


@pytest.mark.parametrize(
    ("html", "check", "expected"),
    [
        pytest.param(
            "<my-widget>hi</my-widget>",
            lambda tag: tag.startswith("my-"),
            "<my-widget>hi</my-widget>",
            id="predicate-keeps-matching",
        ),
        pytest.param(
            "<other-el>hi</other-el>",
            lambda tag: tag.startswith("my-"),
            "&lt;other-el&gt;hi&lt;/other-el&gt;",
            id="predicate-escapes-non-matching",
        ),
        pytest.param(
            "<x-a>a</x-a><x-b>b</x-b>",
            lambda tag: bool(_TEST_CUSTOM_ELEMENT_PREDICATE_PATTERN.search(tag)),
            "<x-a>a</x-a>&lt;x-b&gt;b&lt;/x-b&gt;",
            id="regex-search-drives-the-predicate",
        ),
        pytest.param(
            "<font-face>x</font-face>",
            lambda _tag: True,
            "&lt;font-face&gt;x&lt;/font-face&gt;",
            id="reserved-name-is-never-a-custom-element",
        ),
        pytest.param(
            "<foobar>x</foobar>",
            lambda _tag: True,
            "&lt;foobar&gt;x&lt;/foobar&gt;",
            id="a-name-without-a-dash-is-not-a-custom-element",
        ),
        pytest.param(
            "<xy>x</xy>",
            lambda _tag: True,
            "&lt;xy&gt;x&lt;/xy&gt;",
            id="a-short-name-is-not-a-custom-element",
        ),
    ],
)
def test_custom_element_predicate(html: str, check: Callable[[str], bool], expected: str) -> None:
    # An unlisted basic custom element is kept when the matcher admits its name, and escaped otherwise.
    assert sanitize(html, Policy(tags=frozenset(), custom_element_check=check)) == expected


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("a1-b", id="digit-continues-a-name"),
        pytest.param("a_-b", id="underscore-continues-a-name"),
        pytest.param("a.-b", id="dot-continues-a-name"),
    ],
)
def test_custom_element_name_accepts_name_characters(tag: str) -> None:
    # The grammar admits ``[.\\w]`` characters between and after dashes, so each of these is a custom element.
    html = f"<{tag}>x</{tag}>"
    assert sanitize(html, _admit_all()) == html


def _admit_all() -> Policy:
    # A policy whose only allowance is a matcher that keeps every custom-element name it is asked about.
    return Policy(tags=frozenset(), custom_element_check=lambda _tag: True)


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("a~-b", id="a-non-name-character-rejects"),
        pytest.param("a--b", id="a-doubled-dash-rejects"),
        pytest.param("x-y-", id="a-trailing-dash-rejects"),
    ],
)
def test_custom_element_name_rejects_malformed_names(tag: str) -> None:
    # A non-name character, a doubled dash, or a trailing dash disqualifies a name, so the matcher never sees it.
    html = f"<{tag}>x</{tag}>"
    assert sanitize(html, _admit_all()) != html


def test_custom_attribute_check_keeps_matching_and_drops_others() -> None:
    # On a kept custom element, only attributes the attribute matcher admits survive; the rest are stripped.
    policy = Policy(
        tags=frozenset(),
        custom_element_check=lambda _tag: True,
        custom_attribute_check=lambda _tag, name: name.startswith("data-x"),
    )
    assert sanitize('<my-el data-x-id="1" foo="2">x</my-el>', policy) == '<my-el data-x-id="1">x</my-el>'


def test_custom_attribute_check_default_keeps_only_allowlisted() -> None:
    # Without an attribute matcher, a kept custom element keeps only the attributes ``attributes`` allowlists.
    policy = Policy(
        tags=frozenset(),
        attributes={"my-el": frozenset({"title"})},
        custom_element_check=lambda _tag: True,
    )
    assert sanitize('<my-el title="t" role="x">y</my-el>', policy) == '<my-el title="t">y</my-el>'


def test_custom_attribute_check_applies_to_an_allowlisted_custom_element() -> None:
    # A custom element admitted by ``tags`` still routes its unlisted attributes through the attribute matcher.
    policy = Policy(
        tags=frozenset({"my-el"}),
        custom_element_check=lambda _tag: True,
        custom_attribute_check=lambda _tag, name: name == "role",
    )
    assert sanitize('<my-el role="button" foo="x">y</my-el>', policy) == '<my-el role="button">y</my-el>'


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param('<button is="my-button">x</button>', '<button is="my-button">x</button>', id="is-value-matches"),
        pytest.param('<button is="evil">x</button>', "<button>x</button>", id="is-value-rejected"),
        pytest.param("<button is>x</button>", "<button>x</button>", id="valueless-is-dropped"),
    ],
)
def test_allow_customized_builtins(html: str, expected: str) -> None:
    # With ``allow_customized_builtins``, an ``is`` attribute survives only when its value names a custom element.
    policy = Policy(
        tags=frozenset({"button"}),
        custom_element_check=lambda tag: tag == "my-button",
        allow_customized_builtins=True,
    )
    assert sanitize(html, policy) == expected


def test_is_attribute_is_dropped_without_allow_customized_builtins() -> None:
    # The ``is`` attribute is not special unless ``allow_customized_builtins`` is on, so it is stripped by default.
    policy = Policy(tags=frozenset({"button"}), custom_element_check=lambda _tag: True)
    assert sanitize('<button is="my-button">x</button>', policy) == "<button>x</button>"


def test_the_is_rule_only_touches_a_valued_is_on_a_configured_policy() -> None:
    # Only a two-character ``is`` with a value is special: every other unlisted attribute drops as usual, and the
    # rule stays inert without a custom-element matcher to test the value against.
    configured = Policy(
        tags=frozenset({"button"}),
        custom_element_check=lambda tag: tag == "my-button",
        allow_customized_builtins=True,
    )
    # data-x (length != 2), ab (not "i..."), and id ("i" but not "is") all miss the is-rule and are stripped
    assert sanitize('<button is="my-button" data-x="1" ab="2" id="3">y</button>', configured) == (
        '<button is="my-button">y</button>'
    )
    # allow_customized_builtins on but no matcher: the is-rule has nothing to test the value against, so is drops
    uncheckable = Policy(tags=frozenset({"button"}), allow_customized_builtins=True)
    assert sanitize('<button is="my-button">y</button>', uncheckable) == "<button>y</button>"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param('<my-el onclick="steal()">x</my-el>', "<my-el>x</my-el>", id="event-handler-stripped"),
        pytest.param(
            '<my-el><a href="javascript:alert(1)">l</a></my-el>',
            "<my-el><a>l</a></my-el>",
            id="dangerous-url-scrubbed",
        ),
        pytest.param("<my-el><script>evil()</script></my-el>", "<my-el></my-el>", id="unsafe-child-removed"),
    ],
)
def test_baseline_holds_on_custom_elements(html: str, expected: str) -> None:
    # The non-configurable safety baseline still scrubs a kept custom element and its subtree.
    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"href"})},
        custom_element_check=lambda _tag: True,
        custom_attribute_check=lambda _tag, _name: True,
        remove_with_content=frozenset({"script"}),
    )
    assert sanitize(html, policy) == expected


def test_a_custom_matcher_never_keeps_an_unsafe_tag() -> None:
    # An unsafe raw-text tag is escaped regardless of the custom-element matcher, since it never reaches it.
    policy = Policy(tags=frozenset(), custom_element_check=lambda _tag: True)
    assert sanitize("<my-script>x</my-script>", policy) == "<my-script>x</my-script>"
    assert "&lt;script&gt;" in sanitize("<script>x</script>", policy)


_PROFILE_HTML: Final[str] = "<b>h</b><svg><circle></circle></svg><math><mi>m</mi></math>"


_PROFILE_TAGS: Final[frozenset[str]] = frozenset({"b", "svg", "circle", "math", "mi"})


@pytest.mark.parametrize(
    ("policy", "keeps", "drops"),
    [
        pytest.param(
            Policy(tags=_PROFILE_TAGS, allow_mathml=False), "<circle>", "<mi>", id="svg-only-keeps-svg-drops-mathml"
        ),
        pytest.param(
            Policy(tags=_PROFILE_TAGS, allow_svg=False), "<mi>", "<circle>", id="mathml-only-keeps-mathml-drops-svg"
        ),
        pytest.param(
            Policy(tags=_PROFILE_TAGS, allow_html=False, allow_svg=False), "<mi>", "<b>", id="no-html-drops-html"
        ),
    ],
)
def test_content_profiles(policy: Policy, keeps: str, drops: str) -> None:
    # Each namespace gate keeps its own content and drops the disabled namespace even when its tags are allowlisted.
    result = sanitize(_PROFILE_HTML, policy)
    assert keeps in result
    assert drops not in result


def test_all_profiles_on_by_default_keep_every_namespace() -> None:
    # The default gates keep HTML, SVG, and MathML together, so an allowlist governs each namespace as before.
    result = sanitize(_PROFILE_HTML, Policy(tags=_PROFILE_TAGS))
    assert "<circle>" in result
    assert "<mi>" in result


def test_a_disabled_namespace_ignores_a_matching_custom_element() -> None:
    # A foreign element never reaches the custom-element matcher, and a disabled HTML namespace short-circuits it.
    svg = Policy(tags=frozenset({"svg", "circle"}), custom_element_check=lambda _tag: True)
    assert sanitize("<svg><circle></circle></svg>", svg) == "<svg><circle></circle></svg>"
    no_html = Policy(tags=frozenset(), allow_html=False, custom_element_check=lambda _tag: True)
    assert sanitize("<my-el>x</my-el>", no_html) == "&lt;my-el&gt;x&lt;/my-el&gt;"


def test_a_raising_element_matcher_propagates() -> None:
    # An exception from the custom-element matcher surfaces to the caller rather than being swallowed.
    def boom(_tag: str) -> bool:
        msg = "element"
        raise ValueError(msg)

    with pytest.raises(ValueError, match="element"):
        sanitize("<my-el>x</my-el>", Policy(tags=frozenset(), custom_element_check=boom))


def test_a_raising_attribute_matcher_propagates() -> None:
    # An exception from the attribute matcher surfaces to the caller.
    def boom(_tag: str, _name: str) -> bool:
        msg = "attribute"
        raise ValueError(msg)

    policy = Policy(
        tags=frozenset(),
        custom_element_check=lambda _tag: True,
        custom_attribute_check=boom,
    )
    with pytest.raises(ValueError, match="attribute"):
        sanitize('<my-el foo="1">x</my-el>', policy)


def test_a_raising_is_matcher_propagates() -> None:
    # An exception from the matcher while checking an ``is`` value surfaces to the caller.
    def boom(_tag: str) -> bool:
        msg = "is-value"
        raise ValueError(msg)

    # button is allowlisted, so the matcher runs only against the is value "custom-name", where it raises
    policy = Policy(tags=frozenset({"button"}), custom_element_check=boom, allow_customized_builtins=True)
    with pytest.raises(ValueError, match="is-value"):
        sanitize('<button is="custom-name">x</button>', policy)


_ALLOW: Final[dict[str, frozenset[str]]] = {
    "a": frozenset({"id", "href", "hx"}),
    "form": frozenset({"name"}),
    "input": frozenset({"name", "id"}),
    "img": frozenset({"name", "src"}),
    "p": frozenset({"id", "class"}),
}


_TAGS: Final[frozenset[str]] = frozenset({"a", "form", "input", "img", "p"})


_ON: Final[Policy] = Policy(tags=_TAGS, attributes=_ALLOW, isolate_named_props=True)


_OFF: Final[Policy] = Policy(tags=_TAGS, attributes=_ALLOW)


@pytest.mark.parametrize(
    ("fragment", "expected"),
    [
        pytest.param(
            '<a id="location" href="http://x/">x</a>',
            '<a id="user-content-location" href="http://x/">x</a>',
            id="id-collision-prefixed",
        ),
        pytest.param(
            '<input name="attributes">', '<input name="user-content-attributes">', id="name-collision-prefixed"
        ),
        pytest.param(
            '<img name="body" src="http://x/i.png">',
            '<img name="user-content-body" src="http://x/i.png">',
            id="name-prefixed-url-kept",
        ),
        pytest.param(
            '<a id="user-content-foo">y</a>', '<a id="user-content-foo">y</a>', id="already-prefixed-untouched"
        ),
        pytest.param(
            '<a id="user-shortmismatch">y</a>',
            '<a id="user-content-user-shortmismatch">y</a>',
            id="shares-lead-then-differs",
        ),
        pytest.param('<a id="x">y</a>', '<a id="user-content-x">y</a>', id="short-value-prefixed"),
        pytest.param('<a id="">y</a>', '<a id="user-content-">y</a>', id="empty-value-prefixed"),
        pytest.param("<a id>y</a>", '<a id="user-content-">y</a>', id="bare-attribute-prefixed"),
        pytest.param('<a href="http://x/">y</a>', '<a href="http://x/">y</a>', id="href-not-a-named-prop"),
        pytest.param('<a hx="q">y</a>', '<a hx="q">y</a>', id="two-char-non-id-untouched"),
        pytest.param(
            '<p class="c" id="menu">t</p>', '<p class="c" id="user-content-menu">t</p>', id="only-id-among-siblings"
        ),
    ],
)
def test_isolate_named_props_on(fragment: str, expected: str) -> None:
    assert sanitize(fragment, _ON) == expected


@pytest.mark.parametrize(
    "fragment",
    [
        pytest.param('<a id="location" href="http://x/">x</a>', id="id"),
        pytest.param('<input name="attributes">', id="name"),
        pytest.param('<a hx="q">y</a>', id="other-attribute"),
    ],
)
def test_isolate_named_props_off_by_default(fragment: str) -> None:
    assert sanitize(fragment, _OFF) == fragment


def test_isolate_named_props_is_a_fixpoint() -> None:
    once = sanitize('<input name="attributes"><a id="location">x</a>', _ON)
    assert sanitize(once, _ON) == once


def test_isolate_named_props_runs_after_attribute_filter() -> None:
    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"id"})},
        attribute_filter=lambda _tag, name, value: value.upper() if name == "id" else value,
        isolate_named_props=True,
    )
    assert sanitize('<a id="menu">x</a>', policy) == '<a id="user-content-MENU">x</a>'


def test_isolate_named_props_keeps_safety_baseline() -> None:
    html, removed = sanitize_report('<a id="x" onclick="e()">t</a><script>bad()</script>', _ON)
    assert html == '<a id="user-content-x">t</a>&lt;script&gt;bad()&lt;/script&gt;'
    assert removed == [Removed("a", "onclick"), Removed("script")]


# The set of tags the reachability check reasons over, allowed together so only the namespace relationship can drop one.
_FOREIGN_TAGS: Final[frozenset[str]] = frozenset({
    "svg",
    "math",
    "foreignObject",
    "annotation-xml",
    "mtext",
    "circle",
    "p",
    "b",
    "i",
})


_FOREIGN_POLICY: Final[Policy] = Policy(tags=_FOREIGN_TAGS, attributes={"annotation-xml": frozenset({"encoding"})})


@pytest.mark.parametrize(
    ("html", "policy"),
    [
        pytest.param("<svg>x</svg>", _FOREIGN_POLICY, id="svg-enters-from-html"),
        pytest.param("<math>x</math>", _FOREIGN_POLICY, id="math-enters-from-html"),
        pytest.param("<svg><circle></circle></svg>", _FOREIGN_POLICY, id="svg-child-of-svg"),
        pytest.param("<svg><foreignObject><p>hi</p></foreignObject></svg>", _FOREIGN_POLICY, id="html-under-svg-point"),
        pytest.param("<math><mtext><b>hi</b></mtext></math>", _FOREIGN_POLICY, id="html-under-mathml-text-point"),
        pytest.param(
            '<math><annotation-xml encoding="text/html"><b>hi</b></annotation-xml></math>',
            _FOREIGN_POLICY,
            id="html-under-annotation-xml",
        ),
        pytest.param(
            '<math><annotation-xml encoding="application/xhtml+xml"><i>hi</i></annotation-xml></math>',
            _FOREIGN_POLICY,
            id="html-under-annotation-xml-xhtml",
        ),
        pytest.param("<svg><foreignObject><math>y</math></foreignObject></svg>", _FOREIGN_POLICY, id="math-under-svg"),
        pytest.param("<math><mtext><svg>z</svg></mtext></math>", _FOREIGN_POLICY, id="svg-under-mathml-text-point"),
        pytest.param(
            "<math><annotation-xml><svg>z</svg></annotation-xml></math>", _FOREIGN_POLICY, id="svg-under-annotation-xml"
        ),
    ],
)
def test_namespace_reachable_foreign_content_untouched(html: str, policy: Policy) -> None:
    # Every namespace transition the parser produces is reachable, so the check leaves valid foreign content as-is.
    assert sanitize(html, policy) == parse_fragment(html).inner_html


_ENCODING_POLICY: Final[Policy] = Policy(
    tags=frozenset({"math", "annotation-xml", "b", "i"}), attributes={"annotation-xml": frozenset({"encoding"})}
)


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            '<math><annotation-xml encoding="text/html"><b>x</b><i>y</i></annotation-xml></math>',
            '<math><annotation-xml encoding="text/html"><b>x</b><i>y</i></annotation-xml></math>',
            id="text-html",
        ),
        pytest.param(
            '<math><annotation-xml encoding="application/xhtml+xml"><b>x</b><i>y</i></annotation-xml></math>',
            '<math><annotation-xml encoding="application/xhtml+xml"><b>x</b><i>y</i></annotation-xml></math>',
            id="application-xhtml-xml",
        ),
        pytest.param(
            '<math><annotation-xml encoding="TEXT/HTML"><b>x</b><i>y</i></annotation-xml></math>',
            '<math><annotation-xml encoding="TEXT/HTML"><b>x</b><i>y</i></annotation-xml></math>',
            id="text-html-case-folded",
        ),
        pytest.param(
            "<math><annotation-xml><b>x</b><i>y</i></annotation-xml></math>",
            "<math><annotation-xml></annotation-xml></math><b>x</b><i>y</i>",
            id="no-encoding",
        ),
        pytest.param(
            '<math><annotation-xml encoding="text/xml"><b>x</b><i>y</i></annotation-xml></math>',
            '<math><annotation-xml encoding="text/xml"></annotation-xml></math><b>x</b><i>y</i>',
            id="other-encoding",
        ),
    ],
)
def test_annotation_xml_encoding_selects_integration_point(html: str, expected: str) -> None:
    assert sanitize(html, _ENCODING_POLICY) == expected


@pytest.mark.parametrize(
    "encoding",
    [
        pytest.param(' ENCODING="Text/HTML"', id="text-html"),
        pytest.param(' Encoding="Application/XHTML+XML"', id="application-xhtml-xml"),
    ],
)
def test_annotation_xml_integration_check_is_linear_in_children(encoding: str, work_steps: WorkSteps) -> None:
    policy: Final[Policy] = replace(_ENCODING_POLICY, attribute_prefixes=frozenset({"data-"}))

    def markup(count: int) -> str:
        attributes = " ".join(f"data-{index:x}" for index in range(count))
        return f"<math><annotation-xml {attributes}{encoding}>{'tx<b>n</b>' * count}"

    work_steps.assert_linear(lambda n: partial(sanitize, markup(n), policy), (500, 2000))
    assert work_steps(partial(sanitize, markup(500), policy)) >= 500


_ANNOTATION_TAGS: Final[frozenset[str]] = frozenset({"math", "annotation-xml", "style", "b"})


@pytest.mark.parametrize(
    ("html", "policy", "expected"),
    [
        pytest.param(
            '<math><annotation-xml encoding="text/html"><style><img src=x onerror=alert(1)>{}</style>',
            Policy(tags=_ANNOTATION_TAGS),
            "<math><annotation-xml>&lt;style&gt;&lt;img src=x onerror=alert(1)&gt;{}&lt;/style&gt;"
            "</annotation-xml></math>",
            id="stripped-encoding-escapes-html-child",
        ),
        pytest.param(
            '<math><annotation-xml encoding="text/html"><b>hi</b></annotation-xml></math>',
            Policy(
                tags=_ANNOTATION_TAGS,
                attributes={"annotation-xml": frozenset({"encoding"})},
                attribute_filter=lambda _tag, _name, _value: "text/htmx",
            ),
            '<math><annotation-xml encoding="text/htmx">&lt;b&gt;hi&lt;/b&gt;</annotation-xml></math>',
            id="rewritten-encoding-escapes-html-child",
        ),
        pytest.param(
            '<math><annotation-xml class="x" encoding="Text/HTML"><b>hi</b></annotation-xml></math>',
            Policy(tags=_ANNOTATION_TAGS, attributes={"annotation-xml": frozenset({"class", "encoding"})}),
            '<math><annotation-xml class="x" encoding="Text/HTML"><b>hi</b></annotation-xml></math>',
            id="kept-encoding-keeps-html-child",
        ),
    ],
)
def test_annotation_xml_integration_follows_kept_encoding(html: str, policy: Policy, expected: str) -> None:
    # annotation-xml keeps HTML children only while its serialized encoding makes it an integration point.
    assert sanitize(html, policy) == expected


_SPLICE_POLICY: Final[Policy] = Policy(
    tags=frozenset({"math", "annotation-xml", "textarea", "style"}),
    attributes={"annotation-xml": frozenset({"encoding"})},
    strip_comments=False,
)


def test_spliced_integration_point_content_sanitizes_like_the_parsed_string() -> None:
    # the textarea's content is raw text, so the comment and style below it are escaped; a splice that left the
    # textarea in MathML would keep both as live nodes
    host = parse('<math><annotation-xml encoding="text/html"></annotation-xml></math>')
    point = host.find("annotation-xml")
    root = host.find("math")
    assert point is not None
    assert root is not None
    inner = "<textarea>a<!--b--><style>p{color:red}</style></textarea>"
    point.set_inner_html(inner)
    expected = (
        '<math><annotation-xml encoding="text/html"><textarea>a&lt;!--b--&gt;&lt;style&gt;p{color:red}&lt;/style&gt;'
        "</textarea></annotation-xml></math>"
    )
    assert sanitize_node(root, _SPLICE_POLICY).html == expected
    assert (
        sanitize(f'<math><annotation-xml encoding="text/html">{inner}</annotation-xml></math>', _SPLICE_POLICY)
        == expected
    )


_MUTATION_POLICY: Final[Policy] = Policy(
    tags=frozenset({
        "math",
        "mi",
        "mo",
        "mrow",
        "mglyph",
        "malignmark",
        "annotation-xml",
        "textarea",
        "svg",
        "foreignObject",
        "g",
        "circle",
    }),
    attributes={"annotation-xml": frozenset({"encoding"})},
)


@pytest.mark.parametrize(
    ("host", "host_tag", "moved", "moved_tag", "expected"),
    [
        pytest.param(
            '<math><annotation-xml encoding="text/html"></annotation-xml></math>',
            "annotation-xml",
            "<math><mrow><textarea>a</textarea></mrow></math>",
            "textarea",
            '<math><annotation-xml encoding="text/html">&lt;textarea&gt;a&lt;/textarea&gt;</annotation-xml></math>',
            id="annotation-xml-mathml-textarea",
        ),
        pytest.param(
            '<math><annotation-xml encoding="text/html"></annotation-xml></math>',
            "annotation-xml",
            "<math><mi>a</mi></math>",
            "mi",
            '<math><annotation-xml encoding="text/html">&lt;mi&gt;a&lt;/mi&gt;</annotation-xml></math>',
            id="annotation-xml-mathml-mi",
        ),
        pytest.param(
            '<math><annotation-xml encoding="text/html"></annotation-xml></math>',
            "annotation-xml",
            "<math><mrow><math>a</math></mrow></math>",
            "math",
            '<math><annotation-xml encoding="text/html">'
            "<math><mrow><math>a</math></mrow></math></annotation-xml></math>",
            id="annotation-xml-mathml-math",
        ),
        pytest.param(
            "<math><mi></mi></math>",
            "mi",
            "<math><mrow><mo>a</mo></mrow></math>",
            "mo",
            "<math><mi>&lt;mo&gt;a&lt;/mo&gt;</mi></math>",
            id="text-point-mathml-mo",
        ),
        pytest.param(
            "<math><mi></mi></math>",
            "mi",
            "<math><mrow><mi>a</mi></mrow></math>",
            "mi",
            "<math><mi>&lt;mi&gt;a&lt;/mi&gt;</mi></math>",
            id="text-point-mathml-mi",
        ),
        pytest.param(
            "<math><mi></mi></math>",
            "mi",
            "<math><mrow><mglyph>a</mglyph></mrow></math>",
            "mglyph",
            "<math><mi><mglyph>a</mglyph></mi></math>",
            id="text-point-mathml-mglyph",
        ),
        pytest.param(
            "<math><mi></mi></math>",
            "mi",
            "<math><mrow><malignmark>a</malignmark></mrow></math>",
            "malignmark",
            "<math><mi><malignmark>a</malignmark></mi></math>",
            id="text-point-mathml-malignmark",
        ),
        pytest.param(
            "<math><mi></mi></math>",
            "mi",
            "<math><mrow><math>a</math></mrow></math>",
            "math",
            "<math><mi><math><mrow><math>a</math></mrow></math></mi></math>",
            id="text-point-mathml-math",
        ),
        pytest.param(
            "<math><mrow></mrow></math>",
            "mrow",
            "<math><mi>a</mi></math>",
            "mi",
            "<math><mrow><mi>a</mi></mrow></math>",
            id="plain-mathml-keeps-mi",
        ),
        pytest.param(
            "<svg><foreignObject></foreignObject></svg>",
            "foreignobject",
            "<svg><g>a</g></svg>",
            "g",
            "<svg><foreignObject>&lt;g&gt;a&lt;/g&gt;</foreignObject></svg>",
            id="foreign-object-svg-g",
        ),
        pytest.param(
            "<svg><foreignObject></foreignObject></svg>",
            "foreignobject",
            "<svg><svg>a</svg></svg>",
            "svg",
            "<svg><foreignObject><svg><svg>a</svg></svg></foreignObject></svg>",
            id="foreign-object-svg-svg",
        ),
        pytest.param(
            "<svg><g></g></svg>",
            "g",
            "<svg><circle></circle></svg>",
            "circle",
            "<svg><g><circle></circle></g></svg>",
            id="plain-svg-keeps-circle",
        ),
    ],
)
def test_foreign_child_moved_under_a_point_is_a_mutation(
    host: str, host_tag: str, moved: str, moved_tag: str, expected: str
) -> None:
    # the parser never puts these children under the host, so a DOM move is the only way to reach each case
    target = parse(host).find(host_tag)
    source = parse(moved).find(moved_tag)
    assert target is not None
    assert source is not None
    target.append(source)
    root = target.parent
    assert root is not None
    assert sanitize_node(root, _MUTATION_POLICY).html == expected


@pytest.mark.parametrize(
    "point",
    [
        pytest.param("mi", id="identifier"),
        pytest.param("mtext", id="text"),
        pytest.param("annotation-xml", id="annotation"),
    ],
)
def test_foreign_content_does_not_close_an_outer_anchor(point: str) -> None:
    source = (
        "<math><mtext><a><x><span><math>"
        f'<{point} encoding="text/html"><a>inner</a></{point}></math></span></x></a></mtext></math>'
    )
    result = sanitize(
        source,
        Policy(
            tags=frozenset({"a", "math", "span", "mtext", point}),
            attributes={"annotation-xml": frozenset({"encoding"})},
        ),
    )
    assert result.count("<a>") == 1
    assert parse_fragment(result).inner_html == result


def test_xml_tree_keeps_mathml_children_of_an_annotation_xml() -> None:
    # an XML tree serializes each node in its own namespace, so the HTML integration point rules leave it alone
    policy = Policy(
        tags=frozenset({"math", "annotation-xml", "mi"}),
        attributes={"annotation-xml": frozenset({"encoding"})},
        xml=True,
    )
    tree = parse_xml(
        '<math xmlns="http://www.w3.org/1998/Math/MathML">'
        '<annotation-xml encoding="text/html"><mi>x</mi></annotation-xml></math>'
    )
    assert (
        sanitize_node(tree, policy).html
        == '<math><annotation-xml encoding="text/html"><mi>x</mi></annotation-xml></math>'
    )


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<math><mtext><table><mglyph><style><img src=x onerror=alert(1)>{color:red}</style>",
            "<math><mtext>&lt;mglyph&gt;<style><img src=x onerror=alert(1)>{color:red;}</style>&lt;table&gt;"
            "</mtext></math>",
            id="html-mglyph-escaped",
        ),
        pytest.param(
            "<math><mi><table><malignmark><b>x</b>",
            "<math><mi>&lt;malignmark&gt;<b>x</b>&lt;table&gt;</mi></math>",
            id="html-malignmark-escaped",
        ),
        pytest.param(
            "<math><mtext><mglyph></mglyph></mtext></math>",
            "<math><mtext><mglyph></mglyph></mtext></math>",
            id="mathml-mglyph-kept",
        ),
    ],
)
def test_html_mglyph_under_mathml_text_point_is_unreachable(html: str, expected: str) -> None:
    # A text integration point parses mglyph/malignmark as MathML, so an HTML-namespace one there is not kept.
    policy = Policy(tags=frozenset({"math", "mi", "mtext", "mglyph", "malignmark", "style", "b"}))
    assert sanitize(html, policy) == expected


@pytest.mark.parametrize(
    ("html", "tags", "expected"),
    [
        pytest.param(
            "<svg><desc><style><img src=x onerror=alert(1)>{}</style></desc></svg>",
            {"svg", "style"},
            "<svg>&lt;desc&gt;&lt;style&gt;&lt;img src=x onerror=alert(1)&gt;{}&lt;/style&gt;&lt;/desc&gt;</svg>",
            id="style-out-of-svg-desc",
        ),
        pytest.param(
            "<math><mi><style><img src=x onerror=alert(1)>{}</style></mi></math>",
            {"math", "style"},
            "<math>&lt;mi&gt;&lt;style&gt;&lt;img src=x onerror=alert(1)&gt;{}&lt;/style&gt;&lt;/mi&gt;</math>",
            id="style-out-of-mathml-text-point",
        ),
        pytest.param(
            "<svg><circle></circle><title><b>hi</b></title></svg>",
            {"svg", "circle", "b"},
            "<svg><circle></circle>&lt;title&gt;&lt;b&gt;hi&lt;/b&gt;&lt;/title&gt;</svg>",
            id="after-a-kept-sibling",
        ),
        pytest.param(
            "<svg><foreignObject><p><b>x</b></p></foreignObject></svg>",
            {"svg", "p", "b"},
            "<svg>&lt;foreignObject&gt;&lt;p&gt;&lt;b&gt;x&lt;/b&gt;&lt;/p&gt;&lt;/foreignObject&gt;</svg>",
            id="nested-html-escaped-in-turn",
        ),
        pytest.param(
            "<div><section><b>hi</b></section></div>",
            {"div", "b"},
            "<div>&lt;section&gt;<b>hi</b>&lt;/section&gt;</div>",
            id="html-parent-keeps-hoisted-child",
        ),
    ],
)
def test_escape_rechecks_children_hoisted_into_foreign_parent(html: str, tags: set[str], expected: str) -> None:
    # Escaping an integration point escapes the HTML children it would otherwise leave directly under SVG/MathML.
    assert sanitize(html, Policy(tags=frozenset(tags))) == expected


def test_escape_removes_hoisted_content_removal_child() -> None:
    policy = Policy(tags=frozenset({"svg", "style"}), remove_with_content=frozenset({"style"}))
    assert sanitize("<svg><desc><style>a{}</style></desc></svg>", policy) == "<svg>&lt;desc&gt;&lt;/desc&gt;</svg>"


def test_escape_reports_hoisted_children_it_escapes() -> None:
    _, removed = sanitize_report("<svg><desc><b>hi</b></desc></svg>", Policy(tags=frozenset({"svg", "b"})))
    assert removed == [Removed("desc"), Removed("b")]


_POST: Final[str] = "<p onclick='x'>Hi <b>there</b> <script>evil()</script></p>"


def test_node_form_returns_a_sanitized_copy_of_the_same_kind() -> None:
    clean = assert_type(sanitize_node(parse_fragment(_POST), Policy.relaxed()), Element)
    assert isinstance(clean, Element)
    assert clean.inner_html == sanitize(_POST, Policy.relaxed())


def test_the_source_is_left_untouched() -> None:
    root = parse_fragment(_POST)
    before = root.inner_html
    sanitize_node(root, Policy.relaxed())
    assert root.inner_html == before


def test_the_node_itself_is_the_kept_context() -> None:
    # the policy never judges the node passed in, only its descendants, like the fragment root of the string form
    script = parse_fragment("<script>evil()</script>").select_one("script")
    assert script is not None
    clean = sanitize_node(script, Policy.relaxed())
    assert isinstance(clean, Element)
    assert clean.tag == "script"


def test_a_document_has_its_html_element_judged() -> None:
    document = parse("<p onclick='x'>hi</p>")
    clean = assert_type(sanitize_node(document, Policy(tags=frozenset({"html", "head", "body", "p"}))), Document)
    assert isinstance(clean, Document)
    assert clean.serialize() == "<html><head></head><body><p>hi</p></body></html>"


def test_a_document_under_a_fragment_policy_loses_its_shell() -> None:
    clean = sanitize_node(parse("<p>hi</p>"), Policy(tags=frozenset({"p"}), on_disallowed_tag=OnDisallowed.STRIP))
    assert clean.serialize() == "<p>hi</p>"


def test_the_copy_inherits_the_xml_flag() -> None:
    root = parse_xml("<r><b/><script>x</script></r>").root
    assert root is not None
    clean = sanitize_node(root, Policy(tags=frozenset({"b"}), on_disallowed_tag=OnDisallowed.STRIP))
    assert clean.inner_xml == "<b/>x"


@pytest.mark.parametrize(
    ("xml", "expected"),
    [
        pytest.param('<div ONCLICK="x">a</div>', "<div>a</div>", id="event-upper"),
        pytest.param('<div OnMouseOver="x">a</div>', "<div>a</div>", id="event-mixed"),
        pytest.param('<div HREF="javascript:x">a</div>', "<div>a</div>", id="url-upper"),
        pytest.param('<div FORMACTION="javascript:x">a</div>', "<div>a</div>", id="url-longest"),
        pytest.param('<div SRCSET="javascript:x 1x">a</div>', "<div>a</div>", id="srcset-upper"),
        pytest.param(
            '<div HREF="https://example.com/">a</div>', '<div HREF="https://example.com/">a</div>', id="url-safe"
        ),
        pytest.param('<div HREFS="javascript:x">a</div>', '<div HREFS="javascript:x">a</div>', id="not-a-url-name"),
        pytest.param('<div STYLE="color:red;position:fixed">a</div>', '<div STYLE="color:red">a</div>', id="style"),
        pytest.param('<div STYLE="position:fixed">a</div>', "<div>a</div>", id="style-emptied"),
    ],
)
def test_sanitize_xml_attribute_checks_ignore_case(xml: str, expected: str) -> None:
    # the HTML parser lowercases these names when it reads the output back, so the baseline must match them any case
    assert sanitize(parse_xml(xml), _xml_case_policy()) == expected


def _xml_case_policy(*tags: str, isolate_named_props: bool = False) -> Policy:
    return Policy(
        tags=frozenset({"div", *tags}),
        attributes=MappingProxyType({"*": frozenset({"*"})}),
        css_properties=frozenset({"color"}),
        isolate_named_props=isolate_named_props,
    )


def test_sanitize_xml_isolates_upper_case_id() -> None:
    assert (
        sanitize(parse_xml('<div ID="k">a</div>'), _xml_case_policy(isolate_named_props=True))
        == '<div ID="user-content-k">a</div>'
    )


@pytest.mark.parametrize("tag", [pytest.param(tag, id=tag) for tag in ("SCRIPT", "Iframe", "TEMPLATE")])
def test_sanitize_xml_escapes_upper_case_unsafe_tag(tag: str) -> None:
    assert (
        sanitize(parse_xml(f"<div><{tag}>1</{tag}></div>"), _xml_case_policy(tag))
        == f"<div>&lt;{tag}&gt;1&lt;/{tag}&gt;</div>"
    )


@pytest.mark.parametrize(
    ("xml", "expected"),
    [
        pytest.param(
            '<div><svg><animate attributeName="href"/></svg></div>',
            '<div><svg>&lt;animate attributeName="href"&gt;</svg></div>',
            id="animate-under-svg",
        ),
        pytest.param(
            '<div><svg xmlns="http://www.w3.org/2000/svg"><g><SET to="1"/></g></svg></div>',
            '<div><svg xmlns="http://www.w3.org/2000/svg"><g>&lt;SET to="1"&gt;</g></svg></div>',
            id="set-upper-case-nested",
        ),
        pytest.param('<div><set to="1"/></div>', '<div><set to="1"></set></div>', id="set-outside-svg-kept"),
    ],
)
def test_sanitize_xml_svg_animation_is_judged_as_reparsed(xml: str, expected: str) -> None:
    # the HTML parser reads these back as SVG animation elements, which the baseline never keeps
    assert sanitize(parse_xml(xml), _xml_case_policy("svg", "g", "animate", "SET", "set")) == expected


def test_sanitize_xml_scrubs_allowed_upper_case_style_element() -> None:
    xml = "<div><STYLE>p{color:red;position:fixed}</STYLE></div>"
    assert sanitize(parse_xml(xml), _xml_case_policy("STYLE")) == "<div><STYLE>p{color:red;}</STYLE></div>"


@pytest.mark.parametrize("tag", ["TextArea", "SVG", "Math"])
def test_sanitize_xml_style_element_inside_reparsed_container_is_not_kept(tag: str) -> None:
    # the HTML parser reads these names back as a textarea and as the foreign roots, whatever their case
    xml = f"<div><{tag}><STYLE>p{{color:red}}</STYLE></{tag}></div>"
    expected = f"<div><{tag}>&lt;STYLE&gt;p{{color:red}}&lt;/STYLE&gt;</{tag}></div>"
    assert sanitize(parse_xml(xml), _xml_case_policy(tag, "STYLE")) == expected


def test_sanitize_xml_style_element_inside_select_is_not_kept() -> None:
    xml = "<div><SELECT><STYLE>p{color:red}</STYLE></SELECT></div>"
    expected = "<div><SELECT>&lt;STYLE&gt;p{color:red}&lt;/STYLE&gt;</SELECT></div>"
    assert sanitize(parse_xml(xml), _xml_case_policy("SELECT", "STYLE")) == expected


@pytest.mark.parametrize(
    "tag",
    [pytest.param("SECTIONSECTIONSEC", id="longer-than-any-known-tag"), pytest.param("SCRIPTÉ", id="non-ascii")],
)
def test_sanitize_xml_keeps_allowed_unknown_tag(tag: str) -> None:
    assert sanitize(parse_xml(f"<div><{tag}>1</{tag}></div>"), _xml_case_policy(tag)) == f"<div><{tag}>1</{tag}></div>"


@pytest.mark.parametrize(
    ("xml", "expected"),
    [
        pytest.param(
            '<META http-equiv="refresh" content="0;url=javascript:x"/>',
            '<META http-equiv="refresh"></META>',
            id="tag-upper",
        ),
        pytest.param(
            '<meta HTTP-EQUIV="refresh" content="0;url=javascript:x"/>',
            '<meta HTTP-EQUIV="refresh"></meta>',
            id="http-equiv-upper",
        ),
        pytest.param(
            '<meta http-equiv="refresh" CONTENT="0;url=javascript:x"/>',
            '<meta http-equiv="refresh"></meta>',
            id="content-upper",
        ),
    ],
)
def test_sanitize_xml_checks_meta_refresh_in_any_case(xml: str, expected: str) -> None:
    assert sanitize(parse_xml(f"<div>{xml}</div>"), _xml_case_policy("meta", "META")) == f"<div>{expected}</div>"


@pytest.mark.parametrize(
    ("xml", "expected"),
    [
        pytest.param('<a HREF="https://x/">l</a>', '<a HREF="https://x/" rel="noopener">l</a>', id="href-upper"),
        pytest.param('<A href="https://x/">l</A>', '<A href="https://x/" rel="noopener">l</A>', id="tag-upper"),
        pytest.param(
            '<a href="https://x/" REL="opener">l</a>', '<a href="https://x/" rel="noopener">l</a>', id="rel-replaced"
        ),
    ],
)
def test_sanitize_xml_adds_link_rel_in_any_case(xml: str, expected: str) -> None:
    policy = replace(_xml_case_policy("a", "A"), add_link_rel=frozenset({"noopener"}))
    assert sanitize(parse_xml(f"<div>{xml}</div>"), policy) == f"<div>{expected}</div>"


def test_sanitize_xml_forced_attribute_replaces_other_case() -> None:
    policy = replace(_xml_case_policy("A"), set_attributes={"a": {"rel": "noopener"}})
    assert sanitize(parse_xml('<div><A REL="opener">l</A></div>'), policy) == '<div><A rel="noopener">l</A></div>'


@pytest.mark.parametrize(
    ("xml", "expected"),
    [
        pytest.param('<a TARGET="_top">l</a>', "<a>l</a>", id="attribute-upper"),
        pytest.param('<A target="_top">l</A>', "<A>l</A>", id="tag-upper"),
        pytest.param('<a TARGET="_blank">l</a>', '<a TARGET="_blank">l</a>', id="allowed-value-kept"),
    ],
)
def test_sanitize_xml_restricts_attribute_values_in_any_case(xml: str, expected: str) -> None:
    # a same-length key that differs ("height") comes first, so the retry has to compare every character
    values = {"a": {"height": frozenset({"1"}), "target": frozenset({"_blank"})}}
    policy = replace(_xml_case_policy("a", "A"), attribute_values=values)
    assert sanitize(parse_xml(f"<div>{xml}</div>"), policy) == f"<div>{expected}</div>"


def test_sanitize_xml_narrows_styles_by_tag_in_any_case() -> None:
    policy = replace(_xml_case_policy("P"), allowed_styles={"p": {"color": ["blue"]}})
    assert sanitize(parse_xml('<div><P style="color:red">x</P></div>'), policy) == "<div><P>x</P></div>"


def test_sanitize_xml_checks_media_host_in_any_case() -> None:
    policy = replace(_xml_case_policy("VIDEO"), media_hosts=frozenset({"good.example"}))
    assert (
        sanitize(parse_xml('<div><VIDEO src="https://evil.example/x.mp4"/></div>'), policy)
        == "<div><VIDEO></VIDEO></div>"
    )


def test_sanitize_xml_rejects_reserved_custom_name_in_any_case() -> None:
    policy = replace(_xml_case_policy(), custom_element_check=lambda _name: True)
    assert (
        sanitize(parse_xml("<div><annotation-XML>x</annotation-XML></div>"), policy)
        == "<div>&lt;annotation-XML&gt;x&lt;/annotation-XML&gt;</div>"
    )


def test_the_string_forms_accept_a_node() -> None:
    root = parse_fragment(_POST)
    assert sanitize(root, Policy.relaxed()) == sanitize(_POST, Policy.relaxed())
    assert sanitize_report(root, Policy.relaxed()) == sanitize_report(_POST, Policy.relaxed())


@pytest.mark.parametrize(
    "tag",
    [pytest.param(tag, id=tag) for tag in ("xmp", "style", "script", "iframe", "noembed", "noframes", "plaintext")],
)
def test_the_string_forms_escape_the_text_of_a_raw_text_node(tag: str) -> None:
    # the string leaves the node out, so text the node held verbatim as a raw-text element must not come back as markup
    node = parse(f"<{tag} id=u><b class=c>one</b> two").select_one("#u")
    assert node is not None
    assert node.inner_html == "<b class=c>one</b> two"
    escaped = "&lt;b class=c&gt;one&lt;/b&gt; two"
    assert sanitize(node) == escaped
    assert sanitize(node, Policy.strict()) == escaped
    assert sanitize(node, Policy.relaxed()) == escaped
    assert sanitize_report(node) == (escaped, [])


def test_the_string_forms_keep_escaped_elements_escaped_under_a_raw_text_node() -> None:
    # a built raw-text element can hold elements; one the policy escapes becomes text that has to stay escaped
    node = E.style(E.hr({"title": "t"}), E.em("yo"))
    assert sanitize(node) == '&lt;hr title="t"&gt;<em>yo</em>'


def test_the_tree_form_keeps_a_raw_text_node_around_its_text() -> None:
    node = parse("<xmp id=u><i>yo</i></xmp>").select_one("#u")
    assert node is not None
    assert sanitize_node(node).html == '<xmp id="u"><i>yo</i></xmp>'


def test_the_report_form_pairs_the_copy_with_the_drops() -> None:
    clean, removed = assert_type(
        sanitize_report_node(parse_fragment(_POST), Policy.relaxed()), tuple[Element, list[Removed]]
    )
    assert clean.inner_html == "<p>Hi <b>there</b> &lt;script&gt;evil()&lt;/script&gt;</p>"
    assert removed == [Removed(tag="p", attribute="onclick"), Removed(tag="script", attribute=None)]


def test_a_reusable_sanitizer_offers_both_node_forms() -> None:
    sanitizer = Sanitizer(Policy.relaxed())
    root = parse_fragment(_POST)
    assert assert_type(sanitizer.sanitize_node(root), Element).inner_html == sanitizer.sanitize(_POST)
    assert (
        assert_type(sanitizer.sanitize_report_node(root), tuple[Element, list[Removed]])[1]
        == sanitizer.sanitize_report(_POST)[1]
    )


def test_the_node_form_gets_a_fragment_context_the_markup_could_not_touch() -> None:
    # sanitize_node keeps the node it is given without judging it, so an <html> start tag in the untrusted markup must
    # not have put its attributes on the context element parse_fragment returns
    root = parse_fragment("<html hidden title=x>Nice <b>post</b>!")
    assert sanitize_node(root).html == "<div>Nice <b>post</b>!</div>"


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(sanitize_node, id="sanitize_node"),
        pytest.param(lambda node, policy: sanitize_report_node(node, policy)[0], id="sanitize_report_node"),
    ],
)
def test_the_node_forms_return_a_shadow_root_as_a_plain_fragment(entry: Callable[[Node, Policy], Node]) -> None:
    # the sanitized copy has no host in its own tree, so it comes back as the fragment a shadow root is without one
    host = parse('<div><template shadowrootmode="open"><b onclick="x()">1</b><i>2</i></template></div>').find("div")
    assert host is not None
    assert host.shadow_root is not None
    clean = entry(host.shadow_root, Policy.relaxed())
    assert type(clean) is DocumentFragment
    clean.append(clean.children[0])
    assert clean.html == "<i>2</i><b>1</b>"


@pytest.mark.parametrize(
    "entry",
    [pytest.param(sanitize_node, id="sanitize_node"), pytest.param(sanitize_report_node, id="sanitize_report_node")],
)
def test_the_node_forms_refuse_a_str(entry: Callable[[Node], object]) -> None:
    with pytest.raises(TypeError, match="pass a str to sanitize instead"):
        entry(_POST)  # ty: ignore[invalid-argument-type]  # the argument check is the point


@pytest.mark.parametrize(
    "entry", [pytest.param(sanitize, id="sanitize"), pytest.param(sanitize_node, id="sanitize_node")]
)
def test_a_foreign_object_is_rejected(entry: Callable[[str | Node], object]) -> None:
    with pytest.raises(TypeError):
        entry(42)  # ty: ignore[invalid-argument-type]  # the argument check is the point


def test_a_transform_target_must_be_a_str_or_transform() -> None:
    with pytest.raises(TypeError, match="transform_tags\\['i'\\] must be a str or Transform, got int"):
        Sanitizer(Policy(transform_tags={"i": 5}))  # ty: ignore[invalid-argument-type]  # tests the public guard


@pytest.mark.parametrize(
    "target", [pytest.param("", id="empty-str"), pytest.param(Transform(""), id="empty-transform")]
)
def test_a_transform_target_tag_must_be_non_empty(target: str | Transform) -> None:
    with pytest.raises(ValueError, match="target tag must be a non-empty string"):
        Sanitizer(Policy(transform_tags={"i": target}))


def test_a_transform_tag_that_is_not_a_str_is_rejected() -> None:
    with pytest.raises(ValueError, match="target tag must be a non-empty string"):
        Sanitizer(Policy(transform_tags={"i": Transform(5)}))  # ty: ignore[invalid-argument-type]  # tests the public guard


_XSS_CORPUS: Final[list[pytest.ParameterSet]] = [
    pytest.param("<script>alert(1)</script>", id="script"),
    pytest.param("<scr<script>ipt>alert(1)</scr</script>ipt>", id="nested-script"),
    pytest.param("<img src=x onerror=alert(1)>", id="img-onerror"),
    pytest.param("<a href='javascript:alert(1)'>x</a>", id="js-url"),
    pytest.param("<a href='java\tscript:alert(1)'>x</a>", id="js-url-tab"),
    pytest.param("<a href='java\nscript:alert(1)'>x</a>", id="js-url-newline"),
    pytest.param("<a href='&#106;avascript:alert(1)'>x</a>", id="js-url-entity"),
    pytest.param("<a href='ja&#x09;vascript:alert(1)'>x</a>", id="js-url-hex-entity"),
    pytest.param("<a href='JaVaScRiPt:alert(1)'>x</a>", id="js-url-case"),
    pytest.param("<a href='  javascript:alert(1)'>x</a>", id="js-url-leading-space"),
    pytest.param("<a href='\x01javascript:alert(1)'>x</a>", id="js-url-control"),
    pytest.param("<a href='data:text/html,<script>alert(1)</script>'>x</a>", id="data-url"),
    pytest.param("<a href='vbscript:msgbox(1)'>x</a>", id="vbscript-url"),
    pytest.param(
        "<svg><iframe><a title='</a><img src=x onerror=alert(1)>'>x</a></iframe></svg>", id="svg-ns-confusion"
    ),
    pytest.param(
        "<math><mtext><table><mglyph><style><img src=x onerror=alert(1)></style></table></mtext></math>",
        id="mathml-mglyph",
    ),
    pytest.param("<svg><a><circle/></a></svg>", id="svg-a-not-html-a"),
    pytest.param("<noscript><p title='</noscript><img src=x onerror=alert(1)>'>", id="noscript-context"),
    pytest.param("<style><img src=x onerror=alert(1)></style>", id="style-rawtext"),
    pytest.param("<title><img src=x onerror=alert(1)></title>", id="title-rawtext"),
    pytest.param("<textarea><img src=x onerror=alert(1)></textarea>", id="textarea-rcdata"),
    pytest.param("<xmp><img src=x onerror=alert(1)></xmp>", id="xmp-rawtext"),
    pytest.param("<!-- --><img src=x onerror=alert(1)>", id="comment-then-img"),
    pytest.param("<!--<img src=x onerror=alert(1)>-->", id="img-in-comment"),
    pytest.param("<![CDATA[<img src=x onerror=alert(1)>]]>", id="cdata"),
    pytest.param("<svg></p><style><a id=</style><img src=x onerror=alert(1)>", id="svg-style-attr-breakout"),
    pytest.param(
        "<form><math><mtext></form><form><mglyph><style></math><img src onerror=alert(1)>", id="form-math-mutation"
    ),
    pytest.param("<select><noscript><svg><style></select><img src onerror=alert(1)>", id="select-noscript-svg"),
    pytest.param("<b><i></b></i><img src=x onerror=alert(1)>", id="misnested-adoption"),
    pytest.param('<a href="javascript:alert(1)" onmouseover=alert(2)>x</a>', id="js-url-plus-handler"),
    pytest.param("<p title='\"><img src=x onerror=alert(1)>'>safe</p>", id="attr-value-breakout"),
    pytest.param("<a href='http://ok' href='javascript:alert(1)'>x</a>", id="dup-href-js-second"),
    pytest.param("<a href='javascript:alert(1)' href='http://ok'>x</a>", id="dup-href-js-first"),
    pytest.param("<a href='http://ok' href='data:text/html,<script>alert(1)</script>'>x</a>", id="dup-href-data"),
    pytest.param('<a href="http://ok" href="vbscript:msgbox(1)">x</a>', id="dup-href-vbscript"),
    pytest.param("<li><math><mtext><li>", id="li-math-mtext-nesting"),
]


_MODES: Final[list[pytest.ParameterSet]] = [
    pytest.param(Policy(), id="escape"),
    pytest.param(Policy(on_disallowed_tag=OnDisallowed.STRIP), id="strip"),
    pytest.param(Policy(on_disallowed_tag=OnDisallowed.REMOVE), id="remove"),
    pytest.param(Policy.relaxed(), id="relaxed"),
    pytest.param(Policy.strict(), id="strict"),
]


@pytest.mark.parametrize("payload", _XSS_CORPUS)
@pytest.mark.parametrize("policy", _MODES)
def test_no_live_danger(payload: str, policy: Policy) -> None:
    danger = _live_danger(sanitize(payload, policy))
    assert danger == [], f"live XSS survived: {danger}"


def _live_danger(html: str) -> list[str]:
    # Reparse sanitized HTML and list every executable construct that survived; an empty list means inert.
    survived: list[str] = []
    stack = list(parse_fragment(html).children)
    while stack:
        node = stack.pop()
        if isinstance(node, Element):
            if (element_hit := _dangerous_element(node)) is not None:
                survived.append(element_hit)
            survived.extend(
                hit
                for name, raw in node.attrs.items()
                if (hit := _dangerous_attribute(name, _attr_value(raw))) is not None
            )
            stack.extend(node.children)
    return survived


def _dangerous_element(node: Element) -> str | None:
    namespace = node.namespace.value
    if namespace == "svg" and node.tag in frozenset({
        "animate",
        "animateColor",
        "animateMotion",
        "animateTransform",
        "set",
    }):
        return _svg_animation_danger(node)
    if node.tag == "script" and namespace in {"html", "svg"}:
        return "<script>"
    if node.tag == "style" and namespace in {"html", "svg"}:
        return "style-body" if any(token in _style_body(node) for token in _DOMPURIFY_CSS_DANGER) else None
    if node.tag not in _DOMPURIFY_DANGER_TAGS or namespace != "html":
        return None
    return f"<{node.tag}>"


def _svg_animation_danger(node: Element) -> str | None:
    attrs = {name.lower(): _attr_value(value) for name, value in node.attrs.items()}
    target = attrs.get("attributename", "")
    if target.startswith("on"):
        return f"<{node.tag}>->{target}"
    if target in _DOMPURIFY_URL_ATTRS:
        for name in ("from", "to", "values"):
            if any(_bad_scheme(value) for value in attrs.get(name, "").split(";")):
                return f"<{node.tag}>->{target}"
    return None


def _bad_scheme(value: str) -> bool:
    # Whether a URL value resolves to a script-capable scheme once the control/whitespace obfuscation is stripped.
    return "".join(char for char in value if ord(char) > 0x20).startswith(("javascript:", "data:", "vbscript:"))


def _style_body(element: Element) -> str:
    # The lowercased text content of a ``<style>`` element (rawtext, so its children are text nodes).
    return "".join(getattr(child, "data", "") for child in element.children).lower()


def _dangerous_attribute(name: str, value: str) -> str | None:
    # A label for an executable attribute: an ``on*`` handler, dangerous CSS on ``style``, or a scriptable URL.
    if name.startswith("on"):
        return f"@{name}"
    if name == "style":
        return "@style" if any(token in value for token in _DOMPURIFY_CSS_DANGER) else None
    return f"{name}={value[:32]}" if name in _DOMPURIFY_URL_ATTRS and _bad_scheme(value) else None


def _attr_value(raw: str | list[str] | None) -> str:
    # The lowercased attribute value, joining a duplicate-attribute list and reading a boolean attr as empty.
    if raw is None:
        return ""
    return (" ".join(raw) if isinstance(raw, list) else raw).lower()


@pytest.mark.parametrize("payload", _XSS_CORPUS)
@pytest.mark.parametrize("policy", _MODES)
def test_round_trip_invariant(payload: str, policy: Policy) -> None:
    once = sanitize(payload, policy)
    assert sanitize(once, policy) == once, "sanitizing is not idempotent: a live mutation-XSS"


# Parse-stability balancer: the sanitized output must re-parse to exactly the tree the policy judged, so a browser
# cannot rebuild a different, live tree from it (the F-1 mXSS surface). Each case pins the exact output string and the
# re-parse invariant, and names the tree-construction rule family it exercises. The script-bypass PoC is the headline:
# two forms the form-element pointer would collapse on re-parse, re-exposing a MathML breakout into a live <img>.
_PARSE_STABLE_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        "<li><header><li>", Policy(tags=frozenset({"li"})), "<li>&lt;header&gt;&lt;li&gt;</li>", id="li-auto-close"
    ),
    pytest.param(
        "<dd><header><dt>",
        Policy(tags=frozenset({"dd", "dt"})),
        "<dd>&lt;header&gt;&lt;dt&gt;</dd>",
        id="dd-dt-auto-close",
    ),
    pytest.param(
        "<h1><b><h2>x", Policy(tags=frozenset({"h1", "h2"})), "<h1>&lt;b&gt;&lt;h2&gt;x</h1>", id="heading-in-heading"
    ),
    pytest.param(
        "<p><object><p>", Policy(tags=frozenset({"p"})), "<p>&lt;object&gt;&lt;p&gt;</p>", id="block-closes-p"
    ),
    pytest.param(
        "<option><i><option>",
        Policy(tags=frozenset({"option"})),
        "<option>&lt;i&gt;&lt;option&gt;</option>",
        id="option-auto-close",
    ),
    pytest.param(
        "<optgroup><i><optgroup>",
        Policy(tags=frozenset({"optgroup"})),
        "<optgroup>&lt;i&gt;&lt;optgroup&gt;</optgroup>",
        id="optgroup-auto-close",
    ),
    pytest.param(
        "<a><object><a>x", Policy(tags=frozenset({"a"})), "<a>&lt;object&gt;&lt;a&gt;x</a>", id="a-adoption-agency"
    ),
    pytest.param(
        "<nobr><object><nobr>x",
        Policy(tags=frozenset({"nobr"})),
        "<nobr>&lt;object&gt;&lt;nobr&gt;x</nobr>",
        id="nobr-adoption-agency",
    ),
    pytest.param(
        "<table><td>x",
        Policy(tags=frozenset({"table"}), on_disallowed_tag=OnDisallowed.STRIP),
        "x<table></table>",
        id="table-text-foster-parented",
    ),
    pytest.param(
        "<table><tr><td>x",
        Policy(tags=frozenset({"td"}), on_disallowed_tag=OnDisallowed.STRIP),
        "&lt;td&gt;x",
        id="orphan-table-cell",
    ),
    pytest.param(
        "<math><mtext><table><mglyph><style><img src=x onerror=alert(1)></style></table></mtext></math>",
        Policy(tags=frozenset({"math", "mtext", "mglyph", "style", "table"})),
        "<math><mtext>&lt;mglyph&gt;<style></style><table></table></mtext></math>",
        id="foreign-mathml-text-point",
    ),
    pytest.param(
        '<form><math><mtext></form><form><mglyph><style>p{font-family:"</math>'
        '<img src=x onerror=alert(1)>"}</style></mglyph></form></mtext></math></form>',
        Policy(tags=frozenset({"form", "math", "mtext", "mglyph", "style"}), css_properties=frozenset({"font-family"})),
        '<form><math><mtext>&lt;form&gt;&lt;mglyph&gt;<style>p{font-family:"</math>'
        '<img src=x onerror=alert(1)>";}</style>&lt;/mglyph&gt;</mtext></math></form>',
        id="form-pointer-mglyph-breakout",
    ),
]


@pytest.mark.parametrize("container", ["desc", "span"])
def test_sanitize_nested_option_under_kept_container_matches_string_path(container: str) -> None:
    markup: Final[str] = f"<option><{container}><option>"
    policy: Final[Policy] = Policy(tags=frozenset({"option", container}), on_disallowed_tag=OnDisallowed.REMOVE)
    expected: Final[str] = f"<option><{container}><option></option></{container}></option>"
    assert (sanitize(markup, policy), sanitize_node(parse_fragment(markup, "div"), policy).inner_html) == (
        expected,
        expected,
    )


_NESTED_OPTION_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        "<option><table><optgroup><option>x<option>y",
        Policy(tags=frozenset({"option", "optgroup", "table"})),
        "<option>&lt;optgroup&gt;&lt;option&gt;x&lt;option&gt;y<table></table></option>",
        id="option-run-behind-escaped-optgroup",
    ),
    pytest.param(
        "<option><table><optgroup><optgroup><option>x",
        Policy(tags=frozenset({"option", "optgroup", "table"})),
        "<option>&lt;optgroup&gt;&lt;optgroup&gt;&lt;option&gt;x<table></table></option>",
        id="optgroup-chain-behind-escaped-optgroup",
    ),
    pytest.param(
        "<option><table><optgroup><option><select>",
        Policy(tags=frozenset({"option", "optgroup", "table", "select"})),
        "<option>&lt;optgroup&gt;&lt;option&gt;<select></select><table></table></option>",
        id="option-with-select-behind-escaped-optgroup",
    ),
    pytest.param(
        "<option><td><table><optgroup><option>x",
        Policy(tags=frozenset({"option", "optgroup", "table", "td"})),
        "<option>&lt;optgroup&gt;&lt;option&gt;x<table></table></option>",
        id="option-behind-escaped-optgroup-in-cell-context",
    ),
    pytest.param(
        "<option><table><optgroup><option><td>x",
        Policy(tags=frozenset({"option", "optgroup", "table", "td", "tr", "tbody"})),
        "<option>&lt;optgroup&gt;&lt;option&gt;<table><tbody><tr><td>x</td></tr></tbody></table></option>",
        id="cell-under-nested-option",
    ),
    pytest.param(
        "<optgroup><option><table><optgroup><option>x",
        Policy(tags=frozenset({"option", "optgroup", "table"})),
        "<optgroup><option>&lt;optgroup&gt;&lt;option&gt;x<table></table></option></optgroup>",
        id="option-behind-escaped-optgroup-in-optgroup",
    ),
    pytest.param(
        "<option><table><optgroup><option>x",
        Policy(tags=frozenset({"option", "optgroup"}), on_disallowed_tag=OnDisallowed.STRIP),
        "<option>&lt;optgroup&gt;&lt;option&gt;x</option>",
        id="option-behind-stripped-table",
    ),
    pytest.param(
        "<option><table><optgroup><option>x",
        Policy(tags=frozenset({"option", "optgroup"}), on_disallowed_tag=OnDisallowed.REMOVE),
        "<option>&lt;optgroup&gt;&lt;option&gt;x</option>",
        id="option-behind-removed-table",
    ),
    pytest.param(
        "<option><table><optgroup><option>x",
        Policy(tags=frozenset({"option", "optgroup", "select"})),
        "<option>&lt;optgroup&gt;&lt;option&gt;x&lt;table&gt;</option>",
        id="option-behind-escaped-optgroup-table-escaped",
    ),
]


@pytest.mark.parametrize(("payload", "policy", "expected"), _NESTED_OPTION_CASES)
def test_nested_option_output_is_parse_stable(payload: str, policy: Policy, expected: str) -> None:
    assert (
        sanitize(payload, policy),
        sanitize_node(parse_fragment(payload), policy).inner_html,
        sanitize(expected, policy),
        parse_fragment(expected).inner_html,
    ) == (expected,) * 4


@pytest.mark.parametrize(("payload", "policy", "expected"), _PARSE_STABLE_CASES)
def test_parse_stable_output_matches_exactly(payload: str, policy: Policy, expected: str) -> None:
    assert sanitize(payload, policy) == expected


@pytest.mark.parametrize(("payload", "policy", "expected"), _PARSE_STABLE_CASES)
def test_parse_stable_output_reparses_to_itself(payload: str, policy: Policy, expected: str) -> None:
    # the guarantee: re-parsing the sanitized output rebuilds the judged tree, so serializing it again is a fixpoint
    once = sanitize(payload, policy)
    assert once == expected
    assert parse_fragment(once).inner_html == once


def test_form_pointer_breakout_poc_is_inert() -> None:
    # the F-1 proof: two forms the form-element pointer collapses on re-parse would re-expose a <style> under a MathML
    # text integration point, whose CSS text breaks out of MathML into a live <img onerror>
    policy = Policy(
        tags=frozenset({"form", "math", "mtext", "mglyph", "style"}), css_properties=frozenset({"font-family", "color"})
    )
    payload = (
        '<form><math><mtext></form><form><mglyph><style>p{font-family:"</math>'
        '<img src=x onerror=alert(1)>"}</style></mglyph></form></mtext></math></form>'
    )
    out = sanitize(payload, policy)
    assert _live_danger(out) == [], f"form-pointer mXSS survived: {out!r}"
    assert sanitize(out, policy) == out


# Broader parse-stability corpus: each input drives the balancer through a tree-construction rule a crafted policy
# exposes (a flow or foreign element stranded in a table context, a block or list item or form that closes an open p, a
# nested select, a table part under a foreign ancestor, an adoption-agency marker). The property checked is the
# guarantee, not a pinned string: re-parsing the output rebuilds its own tree, and nothing executable survives.
_PARSE_STABLE_RULES: Final[list[pytest.ParameterSet]] = [
    pytest.param("<h3><object><h4>x", frozenset({"h3", "h4"}), id="heading-h3-h4"),
    pytest.param("<h5><object><h6>x", frozenset({"h5", "h6"}), id="heading-h5-h6"),
    pytest.param("<dt><object><dt>x", frozenset({"dt"}), id="dt-closes-dt"),
    pytest.param("<li><section><li>x", frozenset({"li", "section"}), id="li-kept-behind-special-barrier"),
    pytest.param("<em><li>x", frozenset({"em", "li"}), id="li-scan-reaches-root"),
    pytest.param("<em><option>x", frozenset({"em", "option"}), id="option-scan-reaches-root"),
    pytest.param("<em><select>x", frozenset({"em", "select"}), id="select-scan-reaches-root"),
    pytest.param("<em><form>x", frozenset({"em", "form"}), id="form-scan-reaches-root"),
    pytest.param("<select><option>x", frozenset({"select", "option"}), id="option-stops-at-select"),
    pytest.param("<marquee><option>x", frozenset({"marquee", "option"}), id="option-stops-at-scoping"),
    pytest.param("<marquee><select>x", frozenset({"marquee", "select"}), id="select-stops-at-scoping"),
    pytest.param("<table><thead>x", frozenset({"table"}), id="text-in-thead"),
    pytest.param("<table><tfoot>y", frozenset({"table"}), id="text-in-tfoot"),
    pytest.param("<table><tbody>z", frozenset({"table"}), id="text-in-tbody"),
    pytest.param("<table> </table>", frozenset({"table"}), id="whitespace-in-table-kept"),
    pytest.param("<table><style>x</style>", frozenset({"table", "style"}), id="style-kept-in-table"),
    pytest.param("<table><form>q", frozenset({"table", "form"}), id="form-kept-in-table"),
    pytest.param("<table><td><form>r", frozenset({"table", "form"}), id="form-content-fosters-from-table"),
    pytest.param("<table><td><form><a>s", frozenset({"table", "form", "a"}), id="form-element-fosters-from-table"),
    pytest.param("<table><td><form> ", frozenset({"table", "tbody", "form"}), id="form-whitespace-leaves-form"),
    pytest.param("<table><td><form>\n<b> x", frozenset({"table", "form"}), id="form-whitespace-around-fostered"),
    pytest.param("<table><td><form> v", frozenset({"table", "tbody", "tr", "td", "form"}), id="form-in-cell"),
    pytest.param("<table><tbody><tr><td>u", frozenset({"table", "tbody", "tr", "td"}), id="row-under-tbody-valid"),
    pytest.param("<math><mi><a>x", frozenset({"math", "mi", "a"}), id="link-under-foreign"),
    pytest.param("<math><mi><select>x", frozenset({"math", "mi", "select"}), id="select-under-foreign"),
    pytest.param("<math><mi><option>x", frozenset({"math", "mi", "option"}), id="option-under-foreign"),
    pytest.param("<math><mi><h1>x", frozenset({"math", "mi", "h1"}), id="heading-under-foreign"),
    pytest.param("<table><td><span>y", frozenset({"table", "span"}), id="flow-fostered-from-cell"),
    pytest.param("<table><td><div>z", frozenset({"table", "div"}), id="block-fostered-from-cell"),
    pytest.param("<table><thead><tr><td>v", frozenset({"table", "thead", "tr", "td"}), id="row-under-thead-valid"),
    pytest.param("<table><tfoot><tr><td>w", frozenset({"table", "tfoot", "tr", "td"}), id="row-under-tfoot-valid"),
    pytest.param("<marquee><div>x", frozenset({"marquee", "div"}), id="block-under-scoping-marquee"),
    pytest.param("<button><object><div>x", frozenset({"button", "div"}), id="block-under-button"),
    pytest.param("<math><mi><li>x", frozenset({"math", "mi", "li"}), id="li-under-foreign"),
    pytest.param("<applet><a>x", frozenset({"applet", "a"}), id="link-under-applet-marker"),
    pytest.param("<marquee><a>x", frozenset({"marquee", "a"}), id="link-under-marquee-marker"),
    pytest.param("<table><caption><a>x", frozenset({"table", "caption", "a"}), id="link-under-caption-marker"),
    # escaping a barrier also exposes the hoisted content's own descendants, not just its top level, to a new scan
    pytest.param("<li><header><b><li>x", frozenset({"li", "b"}), id="li-behind-unwrapped-barrier"),
    pytest.param("<dd><header><b><dt>x", frozenset({"dd", "dt", "b"}), id="dt-behind-unwrapped-barrier"),
    pytest.param("<p><button><b><div>x", frozenset({"p", "b", "div"}), id="block-behind-unwrapped-button"),
    pytest.param("<a><object><b><a>x", frozenset({"a", "b"}), id="link-behind-unwrapped-marker"),
    # the nested link follows an emptied item, so the later scan has to step past that item
    pytest.param(
        "<nobr><object><s><nobr><dd><ul><li>x</nobr></s>",
        frozenset({"dd", "li", "nobr", "object", "s", "ul"}),
        id="nobr-behind-empty-escape",
    ),
    pytest.param("<nobr><object><b><nobr>x", frozenset({"nobr", "b"}), id="nobr-behind-unwrapped-marker"),
    pytest.param("<button><select><i><button>x", frozenset({"button"}), id="button-in-button"),
    pytest.param("<optgroup><optgroup>", frozenset({"optgroup"}), id="nested-optgroup-reopens"),
    pytest.param("<select><table>", frozenset({"select", "table"}), id="select-ignored-table-reopens"),
    pytest.param("<select><object><input>x", frozenset({"select", "input"}), id="input-closes-select"),
    pytest.param(
        "<select><dd><object><option>x", frozenset({"select", "dd", "option"}), id="option-closes-implied-parent"
    ),
    pytest.param("<ruby><rb>x<header><rp>y", frozenset({"ruby", "rb", "rp"}), id="rp-closes-rb"),
    pytest.param("<table><input type=hidden></table>", frozenset({"table", "input"}), id="hidden-input-loses-type"),
    pytest.param("<table><colgroup><col></colgroup></table>", frozenset({"table", "colgroup"}), id="text-in-colgroup"),
    # parser output that does not round-trip: only the reparse-hazard flag sends the str path to the whole-tree pass
    pytest.param("<h2><table><h2>x", frozenset({"h2", "table"}), id="foster-nests-heading"),
    pytest.param("<nobr><table><nobr>x", frozenset({"nobr", "table"}), id="foster-nests-nobr"),
    pytest.param("<b><h2><b><h2></b>x", frozenset({"b", "h2"}), id="adoption-nests-heading"),
    pytest.param("<nobr><select><nobr><select>x", frozenset({"nobr", "select"}), id="reconstruct-nests-nobr"),
    pytest.param(
        "<small><h2><nobr><math><h1><nobr><small>x",
        frozenset({"small", "h2", "nobr", "math", "h1"}),
        id="breakout-nests-nobr",
    ),
    pytest.param("<form><div></form><form>x", frozenset({"form", "div"}), id="form-reopened-under-descendant"),
    pytest.param(
        "<nobr><template><td></template><ul><nobr>x", frozenset({"nobr", "ul"}), id="template-marker-hides-nobr"
    ),
    pytest.param("<dt><p><isindex><dd>x", frozenset({"dt", "p", "dd"}), id="closed-p-pops-list-barrier"),
    pytest.param("<li><p><isindex><li>x", frozenset({"li", "p"}), id="closed-p-pops-list-item-barrier"),
]


_OMITTED_WRAPPER_RULES: Final[list[pytest.ParameterSet]] = [
    pytest.param("<table><tr>q", frozenset({"table", "tr"}), id="text-in-row"),
    pytest.param("<table><td><a>x", frozenset({"table", "td", "a"}), id="link-under-cell-marker"),
    pytest.param("<table><th><a>x", frozenset({"table", "th", "a"}), id="link-under-header-cell-marker"),
]
_OMITTED_WRAPPER_TREES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        lambda: E.div(E.table(E.th("c"))),
        frozenset({"div", "table", "th"}),
        "<div><table><th>c</th></table></div>",
        id="header-cell-wraps",
    ),
    pytest.param(
        lambda: E.div(E.table(E.tr(E.div("d")))),
        frozenset({"table", "tr", "div"}),
        "<div>&lt;div&gt;d&lt;/div&gt;<table><tr></tr></table></div>",
        id="flow-direct-in-row",
    ),
    pytest.param(
        lambda: E.div(E.span(E.table(E.td("x")))),
        frozenset({"div", "table", "td"}),
        "<div>&lt;span&gt;<table><td>x</td></table>&lt;/span&gt;</div>",
        id="table-under-an-escaped-inline",
    ),
    pytest.param(
        lambda: E.div(E.table(E.tr(E.td(_svg_child_named("g"))))),
        frozenset({"div", "table", "tr", "td", "svg", "g"}),
        "<div><table><tr><td><svg><g></g></svg></td></tr></table></div>",
        id="foreign-content-in-a-cell",
    ),
]


@pytest.mark.parametrize(("payload", "tags"), _OMITTED_WRAPPER_RULES)
def test_omitted_wrapper_rule_is_idempotent(payload: str, tags: frozenset[str]) -> None:
    # the serialized output is not a fixpoint here: a browser re-creates the tbody or tr the policy omits, so sanitizing
    # the output, from a string or from a parsed node, must return it unchanged
    policy = Policy(tags=tags)
    once = sanitize(payload, policy)
    assert sanitize(once, policy) == once, f"not idempotent: {once!r}"
    node_once = sanitize_node(parse_fragment(payload), policy).inner_html
    assert sanitize_node(parse_fragment(node_once), policy).inner_html == node_once, f"not idempotent: {node_once!r}"
    assert _live_danger(once) == []


@pytest.mark.parametrize(("build", "tags", "expected"), _OMITTED_WRAPPER_TREES)
def test_omitted_wrapper_tree_is_idempotent(build: Callable[[], Element], tags: frozenset[str], expected: str) -> None:
    policy = Policy(tags=tags)
    once = sanitize_node(build(), policy).html
    assert once == expected
    assert sanitize_node(parse_fragment(once), policy).inner_html == once
    assert _live_danger(once) == []


@pytest.mark.parametrize(("payload", "tags"), _PARSE_STABLE_RULES)
def test_parse_stable_rule_corpus(payload: str, tags: frozenset[str]) -> None:
    once = sanitize(payload, Policy(tags=tags))
    assert parse_fragment(once).inner_html == once, f"not parse-stable: {once!r}"
    assert _live_danger(once) == []


@pytest.mark.parametrize(("payload", "tags"), _PARSE_STABLE_RULES)
def test_parse_stable_rule_corpus_via_node(payload: str, tags: frozenset[str]) -> None:
    # the str entrypoint settles only the ranges it edits; the node entrypoint, which may receive a hand-built or
    # post-parse-mutated tree, takes the whole-tree pass. Route each case through it so every rule still holds there.
    once = sanitize_node(parse_fragment(payload), Policy(tags=tags)).inner_html
    assert parse_fragment(once).inner_html == once, f"not parse-stable via node: {once!r}"
    assert _live_danger(once) == []


_FORM_IN_TABLE_COMMENTS: Final[list[pytest.ParameterSet]] = [
    pytest.param("<table><td><form><!", "&lt;td&gt;<table><form></form><!----></table>", id="bogus-comment"),
    pytest.param("<table><td><form>\n<!--c--> ", "&lt;td&gt;<table><form></form>\n<!--c--> </table>", id="in-order"),
]


@pytest.mark.parametrize(("payload", "expected"), _FORM_IN_TABLE_COMMENTS)
def test_comment_leaves_form_in_table(payload: str, expected: str) -> None:
    # a re-parse pops a form inserted in a table context at once, so a comment nested in it would land beside it
    policy = Policy(tags=frozenset({"table", "form"}), strip_comments=False)
    once = sanitize(payload, policy)
    via_node = sanitize_node(parse_fragment(payload), policy).inner_html
    assert (once, via_node, parse_fragment(once).inner_html) == (expected, expected, expected)


def _svg_in_table() -> Element:
    # A table holding an SVG element directly: the parser fosters that at parse time, but a built tree keeps it.
    return E.div(E.table(next(child for child in parse_fragment("<svg></svg>").children if isinstance(child, Element))))


def _cell_under_math_text_point() -> Element:
    # A td inside a MathML text integration point: the td is reachable HTML there, but its ancestor is foreign.
    math = next(
        child for child in parse_fragment("<math><mtext></mtext></math>").children if isinstance(child, Element)
    )
    mtext = math.find("mtext")
    assert mtext is not None
    mtext.append(E.td("x"))
    return E.div(math)


_BUILT_TREE_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(E.div(E.li(E.div(E.li("x")))), frozenset({"li", "div"}), id="li-through-div"),
    pytest.param(E.div(E.li(E.address(E.li("x")))), frozenset({"li", "address"}), id="li-through-address"),
    pytest.param(E.div(E.li(E.p(E.li("x")))), frozenset({"li", "p"}), id="li-through-p"),
    pytest.param(E.div(E.table(E.div("k"))), frozenset({"table", "div"}), id="flow-direct-in-table"),
    pytest.param(E.div(E.table(E.tbody("z"))), frozenset({"table", "tbody"}), id="text-in-tbody"),
    pytest.param(E.div(E.select(E.div(E.select("x")))), frozenset({"select", "div"}), id="select-nested-through-div"),
    pytest.param(_svg_in_table(), frozenset({"div", "table", "svg"}), id="foreign-in-table"),
    pytest.param(_cell_under_math_text_point(), frozenset({"div", "math", "mtext", "td"}), id="cell-under-foreign"),
    pytest.param(E.div(E.table(E.caption("c"))), frozenset({"div", "table", "caption"}), id="caption-under-table"),
    pytest.param(
        E.div(E.table(E.tbody(E.tr(E.td("u"))))), frozenset({"div", "table", "tbody", "tr", "td"}), id="row-in-tbody"
    ),
    pytest.param(
        E.div(E.table(E.tfoot(E.tr(E.td("w"))))), frozenset({"div", "table", "tfoot", "tr", "td"}), id="row-in-tfoot"
    ),
    pytest.param(
        E.div(E.table(E.thead(E.tr(E.td("v"))))), frozenset({"div", "table", "thead", "tr", "td"}), id="row-in-thead"
    ),
    # an element handed to sanitize_node is the root, so a descendant's ancestor scan climbs to its NULL parent:
    # one case per rule family whose scan has to terminate at the top of a rootless tree
    pytest.param(E.span(E.dd("x")), frozenset({"span", "dd"}), id="dd-scan-to-root"),
    pytest.param(E.span(E.option("x")), frozenset({"span", "option"}), id="option-scan-to-root"),
    pytest.param(E.span(E.select("x")), frozenset({"span", "select"}), id="select-scan-to-root"),
    pytest.param(E.span(E.form("x")), frozenset({"span", "form"}), id="form-scan-to-root"),
    pytest.param(E.span(E.a("x")), frozenset({"span", "a"}), id="link-scan-to-root"),
    pytest.param(E.span(E.div("x")), frozenset({"span", "div"}), id="block-scan-to-root"),
    pytest.param(E.span(E.td("x")), frozenset({"span", "td"}), id="cell-scan-to-root"),
    pytest.param(E.span(E.tr(E.td("x"))), frozenset({"span", "tr", "td"}), id="row-scan-to-root"),
    pytest.param(E.div(E.colgroup("c")), frozenset({"div", "colgroup"}), id="colgroup-orphan"),
    pytest.param(E.div(E.col()), frozenset({"div", "col"}), id="col-orphan"),
    pytest.param(E.div(E.optgroup(E.optgroup("x"))), frozenset({"div", "optgroup"}), id="optgroup-in-optgroup"),
    pytest.param(
        E.div(E.table(E.colgroup(E.span("x")))), frozenset({"div", "table", "colgroup", "span"}), id="flow-in-colgroup"
    ),
]


@pytest.mark.parametrize(("tree", "tags"), _BUILT_TREE_CASES)
def test_parse_stable_built_trees(tree: Element, tags: frozenset[str]) -> None:
    # shapes the parser never produces (a list item nested through a div, a row group with no table, a foreign element
    # a table) reach the balancer only through sanitize_node on a built tree
    once = sanitize_node(tree, Policy(tags=tags)).inner_html
    assert parse_fragment(once).inner_html == once, f"not parse-stable: {once!r}"
    assert _live_danger(once) == []


def _math_text_point(*children: Element) -> Element:
    # A math element whose mi text integration point holds the given HTML children.
    math = cast("Element", parse_fragment("<math><mi></mi></math>").children[0])
    text_point = math.find("mi")
    assert text_point is not None
    for child in children:
        text_point.append(child)
    return math


def _foreign_object(*children: Element) -> Element:
    # An svg element whose foreignObject integration point holds the given HTML children.
    svg = cast("Element", parse_fragment("<svg><foreignObject></foreignObject></svg>").children[0])
    point = cast("Element", svg.children[0])
    for child in children:
        point.append(child)
    return svg


def _svg_child_named(name: str) -> Element:
    # An svg element holding one SVG child renamed to `name`, which the parser would never build.
    svg = cast("Element", parse_fragment("<svg><g></g></svg>").children[0])
    cast("Element", svg.children[0]).tag = name
    return svg


def _escaped_form_in_math() -> Element:
    # A form escaped inside a math text point, its mglyph child left behind in MathML.
    return E.form(_math_text_point(E.form(Element("mglyph"))))


def _option_past_item() -> Element:
    return E.div(E.select(E.li(E.span(E.div(E.li(E.option("x")))))))


_BALANCED_WALK_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        lambda: E.div(E.li(E.span(E.li("x"), E.li("y")))),
        frozenset({"div", "li"}),
        "<div><li>&lt;span&gt;&lt;li&gt;x&lt;/li&gt;&lt;li&gt;y&lt;/li&gt;&lt;/span&gt;</li></div>",
        id="items-recorded-under-an-escaped-inline",
    ),
    pytest.param(
        lambda: E.div(E.li(E.span(E.li(E.li("x"))))),
        frozenset({"div", "li"}),
        "<div><li>&lt;span&gt;&lt;li&gt;&lt;li&gt;x&lt;/li&gt;&lt;/li&gt;&lt;/span&gt;</li></div>",
        id="item-judged-past-a-recorded-item",
    ),
    pytest.param(
        lambda: E.div(E.li(E.span(E.b(E.li("x"))))),
        frozenset({"div", "li", "b"}),
        "<div><li>&lt;span&gt;<b>&lt;li&gt;x&lt;/li&gt;</b>&lt;/span&gt;</li></div>",
        id="item-recorded-below-the-hoisted-range",
    ),
    pytest.param(
        lambda: E.div(E.li(E.span(E.address(E.li("x"))))),
        frozenset({"div", "li", "address"}),
        "<div><li>&lt;span&gt;<address>&lt;li&gt;x&lt;/li&gt;</address>&lt;/span&gt;</li></div>",
        id="item-scan-passes-an-address",
    ),
    pytest.param(
        _option_past_item,
        frozenset({"div", "select", "li", "option"}),
        "<div><select><li>&lt;span&gt;<div>&lt;li&gt;<option>x</option>&lt;/li&gt;</div>&lt;/span&gt;</li></select></div>",
        id="option-judged-past-a-recorded-item",
    ),
    pytest.param(
        lambda: E.div(E.span(E.h1(E.em(E.h2("x"))))),
        frozenset({"div", "h1", "h2"}),
        "<div>&lt;span&gt;<h1>&lt;em&gt;&lt;h2&gt;x&lt;/h2&gt;&lt;/em&gt;</h1>&lt;/span&gt;</div>",
        id="settle-edit-under-an-escaped-inline",
    ),
    pytest.param(
        lambda: E.div(E.li(E.li(E.section(E.b("x"))))),
        frozenset({"div", "li", "b"}),
        "<div><li>&lt;li&gt;&lt;section&gt;<b>x</b>&lt;/section&gt;&lt;/li&gt;</li></div>",
        id="barrier-under-an-escaped-item",
    ),
    pytest.param(
        lambda: E.div(E.form(E.li(E.form(E.section(E.li("x")))))),
        frozenset({"div", "form", "li"}),
        "<div><form><li>&lt;form&gt;&lt;section&gt;&lt;li&gt;x&lt;/li&gt;&lt;/section&gt;&lt;/form&gt;</li></form></div>",
        id="barrier-under-a-dropped-form",
    ),
    pytest.param(
        lambda: E.div(E.li(E.li("a", E.section(E.b("x"))))),
        frozenset({"div", "li", "b"}),
        "<div><li>&lt;li&gt;a&lt;section&gt;<b>x</b>&lt;/section&gt;&lt;/li&gt;</li></div>",
        id="barrier-after-a-sibling-under-an-escaped-item",
    ),
    pytest.param(
        lambda: E.div(_escaped_form_in_math()),
        frozenset({"div", "form", "math", "mi", "mglyph"}),
        "<div><form><math><mi>&lt;form&gt;&lt;mglyph&gt;&lt;/mglyph&gt;&lt;/form&gt;</mi></math></form></div>",
        id="escaped-form-leaves-its-child-in-mathml",
    ),
    pytest.param(
        lambda: E.div(E.form(_math_text_point(E.form(E.section(Element("mglyph")))))),
        frozenset({"div", "form", "math", "mi", "mglyph"}),
        "<div><form><math><mi>&lt;form&gt;&lt;section&gt;&lt;mglyph&gt;&lt;/mglyph&gt;&lt;/section&gt;&lt;/form&gt;</mi></math>"
        "</form></div>",
        id="hoisted-child-of-an-escaped-form-in-mathml",
    ),
    pytest.param(
        lambda: E.form(E.div("x")),
        frozenset({"form"}),
        "<form>&lt;div&gt;x&lt;/div&gt;</form>",
        id="barrier-under-a-root-form",
    ),
    pytest.param(
        lambda: E.div(_svg_child_named("tbody")),
        frozenset({"div", "svg", "tbody"}),
        "<div><svg><tbody></tbody></svg></div>",
        id="foreign-element-named-like-a-table-part",
    ),
]


@pytest.mark.parametrize(("build", "tags", "expected"), _BALANCED_WALK_CASES)
def test_node_balanced_walk(build: Callable[[], Element], tags: frozenset[str], expected: str) -> None:
    # the node path balances inside the walk: verdicts under a disallowed element wait for its unwrap, a table balances
    # once walked, and an escaped element's children are judged against the parent they land under
    once = sanitize_node(build(), Policy(tags=tags)).html
    assert once == expected
    assert parse_fragment(once).inner_html == once


_SETTLE_SCAN_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        lambda: E.div(E.b(E.section(E.li("x")))),
        frozenset({"div", "li", "b"}),
        "<div><b>&lt;section&gt;<li>x</li>&lt;/section&gt;</b></div>",
        id="item-scan-reaches-the-root",
    ),
    pytest.param(
        lambda: E.div(E.li(E.div(E.section(E.li("x"))))),
        frozenset({"div", "li"}),
        "<div><li><div>&lt;section&gt;&lt;li&gt;x&lt;/li&gt;&lt;/section&gt;</div></li></div>",
        id="item-scan-passes-a-div",
    ),
    pytest.param(
        lambda: E.div(E.li(E.address(E.section(E.li("x"))))),
        frozenset({"div", "li", "address"}),
        "<div><li><address>&lt;section&gt;&lt;li&gt;x&lt;/li&gt;&lt;/section&gt;</address></li></div>",
        id="item-scan-passes-an-address",
    ),
    pytest.param(
        lambda: E.div(E.li(E.p(E.section(E.li("x"))))),
        frozenset({"div", "li", "p"}),
        "<div><li><p>&lt;section&gt;&lt;li&gt;x&lt;/li&gt;&lt;/section&gt;</p></li></div>",
        id="item-scan-passes-a-p",
    ),
    pytest.param(
        lambda: E.div(E.select(E.optgroup(E.section(E.optgroup("x"))))),
        frozenset({"div", "select", "optgroup"}),
        "<div><select><optgroup>&lt;section&gt;&lt;optgroup&gt;x&lt;/optgroup&gt;&lt;/section&gt;</optgroup></select></div>",
        id="optgroup-in-optgroup",
    ),
    pytest.param(
        lambda: E.div(E.select(E.optgroup(E.span(E.section(E.optgroup("x")))))),
        frozenset({"div", "select", "optgroup", "span"}),
        "<div><select><optgroup><span>&lt;section&gt;<optgroup>x</optgroup>&lt;/section&gt;</span></optgroup>"
        "</select></div>",
        id="optgroup-behind-span-stays-nested",
    ),
    pytest.param(
        lambda: E.div(E.span(E.section(E.option("x")))),
        frozenset({"div", "span", "option"}),
        "<div><span>&lt;section&gt;<option>x</option>&lt;/section&gt;</span></div>",
        id="option-scan-reaches-the-root",
    ),
    pytest.param(
        lambda: E.div(E.rp(E.section(E.rb("x")))),
        frozenset({"div", "rp", "rb"}),
        "<div><rp>&lt;section&gt;<rb>x</rb>&lt;/section&gt;</rp></div>",
        id="implied-end-without-ruby-in-scope",
    ),
    pytest.param(
        lambda: E.div(_foreign_object(E.section(E.form("x")))),
        frozenset({"div", "svg", "foreignobject", "form"}),
        "<div><svg>&lt;foreignObject&gt;&lt;section&gt;&lt;form&gt;x&lt;/form&gt;&lt;/section&gt;&lt;/foreignObject&gt;</svg></div>",
        id="form-scan-crosses-foreign-content",
    ),
    pytest.param(
        lambda: E.div(_foreign_object(E.section(E.td("x")))),
        frozenset({"div", "svg", "foreignobject", "td"}),
        "<div><svg>&lt;foreignObject&gt;&lt;section&gt;&lt;td&gt;x&lt;/td&gt;&lt;/section&gt;&lt;/foreignObject&gt;</svg></div>",
        id="cell-orphaned-by-foreign-content",
    ),
    pytest.param(
        lambda: E.table(E.tr(E.td(_escaped_form_in_math()))),
        frozenset({"table", "tbody", "tr", "td", "form", "math", "mi", "mglyph"}),
        "<table><tbody><tr><td><form><math><mi>&lt;form&gt;&lt;mglyph&gt;&lt;/mglyph&gt;&lt;/form&gt;</mi></math></form>"
        "</td></tr></tbody></table>",
        id="root-table-escape-exposes-a-namespace-confusion",
    ),
]


@pytest.mark.parametrize(("build", "tags", "expected"), _SETTLE_SCAN_CASES)
def test_node_settle_scans_the_hoisted_range(build: Callable[[], Element], tags: frozenset[str], expected: str) -> None:
    # unwrapping a barrier re-checks what it hoists by scanning the tree's ancestors, the same rules the walk carries
    # down as context bits; a table root balances the same way once the walk is done
    once = sanitize_node(build(), Policy(tags=tags)).html
    assert once == expected
    assert parse_fragment(once).inner_html == once


@pytest.mark.parametrize(
    ("tree", "expected"),
    [
        pytest.param(
            E.div(E.table(E.tbody(Comment("c"), E.tr(E.td("x"))))),
            "<div><table><tbody><!--c--><tr><td>x</td></tr></tbody></table></div>",
            id="in-a-walked-table",
        ),
        pytest.param(
            E.table(Comment("c"), E.tr(E.td("x"))),
            "<table><!--c--><tbody><tr><td>x</td></tr></tbody></table>",
            id="in-a-root-table",
        ),
    ],
)
def test_node_balance_keeps_a_comment_in_a_table(tree: Element, expected: str) -> None:
    policy = Policy(tags=frozenset({"div", "table", "tbody", "tr", "td"}), strip_comments=False)
    assert sanitize_node(tree, policy).html == expected


@pytest.mark.parametrize(("payload", "tags"), _PARSE_STABLE_RULES)
def test_parse_stable_rule_corpus_under_a_table_root(payload: str, tags: frozenset[str]) -> None:
    # a table part handed to sanitize_node as the root balances after the walk, scanning the tree's own ancestors, so
    # every rule must still hold there
    cell = E.td(*list(parse_fragment(payload).children))
    once = sanitize_node(E.table(E.tr(cell)), Policy(tags=tags | {"table", "tbody", "tr", "td"})).html
    assert parse_fragment(once).inner_html == once, f"not parse-stable under a table root: {once!r}"
    assert _live_danger(once) == []


@pytest.mark.parametrize("group", [pytest.param(group, id=group) for group in ("tbody", "thead", "tfoot")])
def test_node_pass_keeps_valid_table_structure(group: str) -> None:
    # the whole-tree pass must leave a cell in its row and a row in its row group in place, not escape them as orphans
    html = f"<table><{group}><tr><td>u</td></tr></{group}></table>"
    policy = Policy(tags=frozenset({"table", group, "tr", "td"}))
    assert sanitize_node(parse_fragment(html), policy).inner_html == html


_ESCAPED_TABLE_ORDER_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        "<table><tbody><tr><td>x</td></tr></tbody></table>",
        frozenset({"table", "td"}),
        "&lt;tbody&gt;&lt;tr&gt;&lt;/tr&gt;&lt;/tbody&gt;<table><td>x</td></table>",
        id="row-group",
    ),
    pytest.param(
        "<table><thead><tr><th>h</th></tr></thead><tfoot><tr><td>f</td></tr></tfoot></table>",
        frozenset({"table", "td", "th"}),
        "&lt;thead&gt;&lt;tr&gt;&lt;/tr&gt;&lt;/thead&gt;&lt;tfoot&gt;&lt;tr&gt;&lt;/tr&gt;&lt;/tfoot&gt;"
        "<table><th>h</th><td>f</td></table>",
        id="head-and-foot",
    ),
    pytest.param(
        "<table><colgroup><col></colgroup><tbody><tr><td>x</td></tr></tbody></table>",
        frozenset({"table", "td", "col"}),
        "&lt;colgroup&gt;&lt;/colgroup&gt;&lt;tbody&gt;&lt;tr&gt;&lt;/tr&gt;&lt;/tbody&gt;<table><col><td>x</td></table>",
        id="column-group",
    ),
    pytest.param(
        "<table><tbody><tr><td>a</td></tr><tr><td>b</td></tr></tbody></table>",
        frozenset({"table", "td"}),
        "&lt;tbody&gt;&lt;tr&gt;&lt;/tr&gt;&lt;tr&gt;&lt;/tr&gt;&lt;/tbody&gt;<table><td>a</td><td>b</td></table>",
        id="two-rows",
    ),
    pytest.param(
        "<table><tbody><tr><td><table><tbody><tr><td>y</td></tr></tbody></table></td></tr></tbody></table>",
        frozenset({"table", "td"}),
        "&lt;tbody&gt;&lt;tr&gt;&lt;/tr&gt;&lt;/tbody&gt;<table><td>&lt;tbody&gt;&lt;tr&gt;&lt;/tr&gt;&lt;/tbody&gt;"
        "<table><td>y</td></table></td></table>",
        id="nested-table",
    ),
    pytest.param(
        "<table><tbody><tr><td>x</td></tr></tbody></table>",
        frozenset({"td"}),
        "&lt;table&gt;&lt;tbody&gt;&lt;tr&gt;&lt;td&gt;x&lt;/td&gt;&lt;/tr&gt;&lt;/tbody&gt;&lt;/table&gt;",
        id="escaped-table",
    ),
]


@pytest.mark.parametrize(("source", "tags", "expected"), _ESCAPED_TABLE_ORDER_CASES)
def test_escaped_table_parts_keep_document_order(source: str, tags: frozenset[str], expected: str) -> None:
    # the escaped tags of table parts foster out of the table in the order the source wrote them
    policy = Policy(tags=tags)
    assert (sanitize(source, policy), sanitize_node(parse_fragment(source), policy).inner_html) == (expected, expected)


def test_table_parts_cannot_borrow_an_outer_table_across_a_cell() -> None:
    policy = Policy(tags=frozenset({"p", "table", "tbody", "tr", "td"}))
    source = "<table><tr><td><p><object><table><tr><td>inner</td></tr></table></object></p>after</td></tr></table>"
    result = sanitize(source, policy)
    assert parse_fragment(result).inner_html == result
    assert result.count("<td>") == 1


@pytest.mark.parametrize(
    ("tag", "part"),
    [
        pytest.param("th", E.tbody(E.tr(E.th(E.section(E.td("x"))))), id="heading"),
        pytest.param("td", E.tbody(E.tr(E.td(E.section(E.td("x"))))), id="cell"),
        pytest.param("caption", E.caption(E.section(E.td("x"))), id="caption"),
    ],
)
def test_escaped_wrapper_does_not_move_cell_to_outer_row(tag: str, part: Element) -> None:
    tree = E.div(E.table(part))
    result = sanitize_node(tree, Policy(tags=frozenset({"div", "table", "tbody", "tr", "td", tag}))).html
    assert f"<{tag}>&lt;section&gt;&lt;td&gt;x&lt;/td&gt;&lt;/section&gt;</{tag}>" in result
    assert parse_fragment(result).inner_html == result


_TABLE_CONTENT_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        lambda: E.div(E.table(E.tbody(E.td("a"), Comment("c"), E.td("b")))),
        "<div><table><tbody><td>a</td><!--c--><td>b</td></tbody></table></div>",
        id="comment-between-cells-stays-in-one-group",
    ),
    pytest.param(
        lambda: E.div(E.table(E.col(), "x", E.col())),
        "<div>x<table><col><col></table></div>",
        id="text-between-columns-closes-the-group",
    ),
]


@pytest.mark.parametrize(("build", "expected"), _TABLE_CONTENT_CASES)
def test_node_table_content_reparses_in_place(build: Callable[[], Element], expected: str) -> None:
    policy = Policy(tags=frozenset({"div", "table", "tbody", "td", "col"}), strip_comments=False)
    assert sanitize_node(build(), policy).html == expected


def test_node_table_root_keeps_escaped_parts_inside() -> None:
    # a table passed in as the root has no sibling slot to foster before, so the escaped tags stay inside it
    policy = Policy(tags=frozenset({"table", "td"}))
    assert sanitize_node(E.table(E.tbody(E.tr(E.td("x")))), policy).html == (
        "<table>&lt;tbody&gt;&lt;tr&gt;<td>x</td>&lt;/tr&gt;&lt;/tbody&gt;</table>"
    )


def test_node_unwrap_beside_a_bare_cell_keeps_the_walk_in_place() -> None:
    # unwrapping a barrier straight under a row group re-wraps only the cells it hoists: a run reaching the bare cell
    # after it would move the walk's next node into the new row
    cleaned = sanitize_node(E.tbody(E.fieldset(), E.th()), Policy(tags=frozenset()))
    assert cleaned.html == "<tbody>&lt;fieldset&gt;&lt;/fieldset&gt;&lt;th&gt;&lt;/th&gt;</tbody>"


def test_node_unwrap_between_bare_rows_sanitizes_the_later_row_groups() -> None:
    # wrapping the rows around a stripped barrier must not pull the next row group out of the walk's reach
    table = E.table(
        E.tr(E.td("1")), E.div(E.tr(E.td("2"))), E.tr(E.td("3")), E.tbody({"onclick": "x"}, E.tr(E.td("4")))
    )
    policy = Policy(tags=frozenset({"table", "tbody", "tr", "td"}), on_disallowed_tag=OnDisallowed.STRIP)
    once = sanitize_node(E.div(table), policy).inner_html
    assert once == (
        "<table><tbody><tr><td>1</td></tr></tbody><tbody><tr><td>2</td></tr></tbody>"
        "<tbody><tr><td>3</td></tr></tbody><tbody><tr><td>4</td></tr></tbody></table>"
    )
    assert parse_fragment(once).inner_html == once


def test_strip_of_a_barrier_balances_the_hoisted_descendants() -> None:
    # stripping the header removes the barrier the inner list item's scan stopped at, two levels below the hoist
    once = sanitize("<li><header><b><li>x", Policy(tags=frozenset({"li", "b"}), on_disallowed_tag=OnDisallowed.STRIP))
    assert once == "<li><b>&lt;li&gt;x</b></li>"


def test_whitespace_hoisted_into_a_table_stays_in_the_table() -> None:
    # stripping the row group hoists its row and whitespace into the table: the omitted tbody is not written, and the
    # whitespace stays, since a browser keeps whitespace in table text where it is
    policy = Policy(tags=frozenset({"table", "tr", "td"}), on_disallowed_tag=OnDisallowed.STRIP)
    once = sanitize("<table><tbody><tr><td>x</td></tr> </tbody></table>", policy)
    assert once == "<table><tr><td>x</td></tr> </table>"


def test_comment_hoisted_into_a_table_stays_in_the_table() -> None:
    # a comment is legal table content, so the hoist into the table leaves it in place rather than fostering it out
    policy = Policy(tags=frozenset({"table", "tr", "td"}), on_disallowed_tag=OnDisallowed.STRIP, strip_comments=False)
    once = sanitize("<table><tbody><!--c--><tr><td>x</td></tr></tbody></table>", policy)
    assert once == "<table><!--c--><tr><td>x</td></tr></table>"


@pytest.mark.parametrize(
    "clean",
    [
        pytest.param(sanitize_node, id="node"),
        pytest.param(lambda node, policy: sanitize_report_node(node, policy)[0], id="report"),
    ],
)
def test_xml_policy_allows_html_serialization_of_a_returned_node(clean: Callable[[Node, Policy], Node]) -> None:
    policy = Policy(tags=frozenset({"p", "style", "math", "mtext", "mglyph"}), xml=True)
    source = "<math><mtext><p><object><p></p></object><mglyph><style>p{}</style></mglyph></p></mtext></math>"
    result = clean(parse_fragment(source), policy).inner_html
    assert parse_fragment(result).inner_html == result
    assert "&lt;object&gt;" in result


def test_xml_output_keeps_a_nesting_only_html_reparsing_changes() -> None:
    # XML output round-trips through parse_xml, which has no heading rule, so the hoisted heading stays nested
    assert sanitize("<h1><b><h2>x", Policy(tags=frozenset({"h1", "h2"}), xml=True)) == (
        '<h1 xmlns="http://www.w3.org/1999/xhtml">&lt;b&gt;<h2>x</h2></h1>'
    )


_IMPLIED_END_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param("select", "dd", "option", True, id="option-closes-dd"),
    pytest.param("select", "dt", "option", True, id="option-closes-dt"),
    pytest.param("select", "li", "option", True, id="option-closes-li"),
    pytest.param("select", "p", "option", True, id="option-closes-p"),
    pytest.param("select", "option", "hr", True, id="hr-closes-option"),
    pytest.param("select", "optgroup", "hr", True, id="hr-closes-optgroup"),
    pytest.param("select", "dd", "optgroup", True, id="optgroup-closes-dd"),
    pytest.param("ruby", "rb", "rt", True, id="rt-closes-rb"),
    pytest.param("ruby", "rp", "rb", True, id="rb-closes-rp"),
    pytest.param("ruby", "rt", "rb", True, id="rb-closes-rt"),
    pytest.param("ruby", "rtc", "rb", True, id="rb-closes-rtc"),
    pytest.param("ruby", "rp", "rtc", True, id="rtc-closes-rp"),
    pytest.param("select", "optgroup", "option", False, id="option-spares-optgroup"),
    pytest.param("ruby", "rtc", "rp", False, id="rp-spares-rtc"),
    pytest.param("div", "dd", "option", False, id="option-without-select"),
]


@pytest.mark.parametrize(("trigger", "parent", "child", "closes"), _IMPLIED_END_CASES)
def test_implied_end_tag_closes_the_parent(trigger: str, parent: str, child: str, *, closes: bool) -> None:
    # with its trigger in scope the child's start tag pops an implied-end parent, so a kept child there is escaped
    tree = E.div(getattr(E, trigger)(getattr(E, parent)(getattr(E, child)())))
    once = sanitize_node(tree, Policy(tags=frozenset({"div", trigger, parent, child}))).inner_html
    assert (f"&lt;{child}&gt;" in once) is closes
    assert parse_fragment(once).inner_html == once


@pytest.mark.parametrize("tag", ["select", "input", "caption", "table", "tbody", "tfoot", "thead", "tr", "td", "th"])
def test_start_tag_that_closes_a_select_is_escaped_inside_one(tag: str) -> None:
    once = sanitize_node(E.div(E.select(getattr(E, tag)())), Policy(tags=frozenset({"div", "select", tag}))).inner_html
    assert f"&lt;{tag}&gt;" in once
    assert parse_fragment(once).inner_html == once


def test_button_behind_a_scoping_element_stays_nested() -> None:
    once = sanitize("<button><marquee><button>x", Policy(tags=frozenset({"button", "marquee"})))
    assert once == "<button><marquee><button>x</button></marquee></button>"


def test_hidden_input_with_its_type_kept_stays_in_the_table() -> None:
    policy = Policy(tags=frozenset({"table", "input"}), attributes={"input": frozenset({"type"})})
    assert sanitize("<table><input type=hidden></table>", policy) == '<table><input type="hidden"></table>'


@pytest.mark.parametrize(
    ("attributes", "kept"),
    [
        pytest.param({"name": "n", "type": "HIDDEN"}, True, id="hidden-after-another-attribute"),
        pytest.param({"name": "n"}, False, id="no-type"),
        pytest.param({"type": "text"}, False, id="other-type"),
        pytest.param({"type": "hiddex"}, False, id="near-miss-type"),
    ],
)
def test_only_a_hidden_input_stays_in_a_table(attributes: dict[str, str], *, kept: bool) -> None:
    policy = Policy(tags=frozenset({"div", "table", "input"}), attributes={"input": frozenset({"name", "type"})})
    once = sanitize_node(E.div(E.table(E.input(attributes))), policy).inner_html
    assert ("&lt;input" not in once) is kept
    assert parse_fragment(once).inner_html == once


def test_comment_hoisted_by_a_strip_is_balanced() -> None:
    # stripping a disallowed wrapper hoists its comment child into the settled range; a kept comment is neither element
    # nor text, so the range scan must skip it without mishandling
    policy = Policy(tags=frozenset({"p"}), on_disallowed_tag=OnDisallowed.STRIP, strip_comments=False)
    once = sanitize("<div><!--c--><p>x</p></div>", policy)
    assert once == "<!--c--><p>x</p>"
    assert parse_fragment(once).inner_html == once


def test_form_hoisted_to_non_table_keeps_its_content() -> None:
    # a form a strip hoists to a non-table parent stays on the re-parse stack, so its content is not fostered
    once = sanitize("<b><form>x</form></b>", Policy(tags=frozenset({"form"}), on_disallowed_tag=OnDisallowed.STRIP))
    assert once == "<form>x</form>"
    assert parse_fragment(once).inner_html == once


def test_node_pass_skips_a_kept_comment() -> None:
    # the node entrypoint runs the whole-tree pass; a kept comment is neither element nor text, so the walk must step
    # over it rather than treat it as fosterable content
    root = parse_fragment("<div><!--c-->x</div>")
    once = sanitize_node(root, Policy(tags=frozenset({"div"}), strip_comments=False)).inner_html
    assert once == "<div><!--c-->x</div>"
    assert parse_fragment(once).inner_html == once


def test_root_table_text_is_kept_in_place() -> None:
    # a table handed straight to sanitize_node is the root: its stray text has no sibling slot before it to foster into,
    # so it stays put rather than crashing the foster step
    cleaned = sanitize_node(E.table("x"), Policy(tags=frozenset({"table"})))
    assert "x" in cleaned.serialize()


def test_root_form_text_is_kept_in_place() -> None:
    # a form that is the root has no table above it, so its text is not a foster candidate and is left untouched
    cleaned = sanitize_node(E.form("x"), Policy(tags=frozenset({"form"})))
    assert cleaned.serialize() == "<form>x</form>"


def test_root_row_group_text_is_kept_in_place() -> None:
    # a row group handed to sanitize_node is a table context with no table above it, so its text has no table to
    # foster before and stays put
    cleaned = sanitize_node(E.tbody("x"), Policy(tags=frozenset({"tbody"})))
    assert "x" in cleaned.serialize()


def test_oracle_detects_a_real_handler() -> None:
    # guard the guard: _live_danger must flag an event handler that is genuinely live
    assert _live_danger('<img src=x onerror="alert(1)">') == ["@onerror"]


def test_oracle_detects_a_real_script() -> None:
    assert _live_danger("<script>alert(1)</script>") == ["<script>"]


def test_oracle_detects_a_dangerous_url() -> None:
    assert _live_danger('<a href="javascript:alert(1)">x</a>') == ["href=javascript:alert(1)"]


# Scheme-evasion parity: routing the sanitizer's scheme scan onto the shared grammar predicates keeps the exact
# allow/block decision. Every obfuscated dangerous scheme stays blocked; the benign counterparts stay allowed (a
# regression there would be over-blocking, not a hole, but the allowlist is only useful if normal URLs survive).
_SCHEME_PARITY: Final[list[pytest.ParameterSet]] = [
    pytest.param("javascript:alert(1)", False, id="javascript"),
    pytest.param("JaVaScRiPt:alert(1)", False, id="javascript-mixed-case"),
    pytest.param("DATA:text/html,x", False, id="data-upper"),
    pytest.param("vbscript:msgbox(1)", False, id="vbscript"),
    pytest.param("VBScript:msgbox(1)", False, id="vbscript-mixed-case"),
    pytest.param("about:blank", False, id="about"),
    pytest.param("blob:https://example.com/u", False, id="blob"),
    pytest.param("  javascript:alert(1)", False, id="leading-spaces"),
    pytest.param("\tjavascript:alert(1)", False, id="leading-tab"),
    pytest.param("\njavascript:alert(1)", False, id="leading-newline"),
    pytest.param("\rjavascript:alert(1)", False, id="leading-cr"),
    pytest.param("\x01javascript:alert(1)", False, id="leading-control"),
    pytest.param("\x1fjavascript:alert(1)", False, id="leading-unit-separator"),
    pytest.param("java\tscript:alert(1)", False, id="embedded-tab"),
    pytest.param("java\nscript:alert(1)", False, id="embedded-newline"),
    pytest.param("java\x7fscript:alert(1)", False, id="embedded-del"),
    pytest.param("java­script:alert(1)", False, id="embedded-soft-hyphen"),
    pytest.param("java\u200bscript:alert(1)", False, id="embedded-zero-width-space"),
    pytest.param("java‌script:alert(1)", False, id="embedded-zero-width-non-joiner"),
    pytest.param("java‍script:alert(1)", False, id="embedded-zero-width-joiner"),
    pytest.param("java⁠script:alert(1)", False, id="embedded-word-joiner"),
    pytest.param("java﻿script:alert(1)", False, id="embedded-bom"),
    pytest.param("javascript\t:alert(1)", False, id="tab-before-colon"),
    pytest.param("javascript­:alert(1)", False, id="soft-hyphen-before-colon"),
    pytest.param("­javascript:alert(1)", False, id="leading-soft-hyphen"),
    pytest.param("﻿javascript:alert(1)", False, id="leading-bom"),
    pytest.param("tel:+15551234", False, id="tel-not-allowlisted"),
    pytest.param("ftp://x.com", False, id="ftp-not-allowlisted"),
    pytest.param("http://example.com", True, id="http"),
    pytest.param("https://example.com/a?b#c", True, id="https-with-query-fragment"),
    pytest.param("HtTp://ok.com", True, id="http-mixed-case"),
    pytest.param("  https://ok.com", True, id="https-leading-space"),
    pytest.param("mailto:a@b.com", True, id="mailto"),
    pytest.param("MAILTO:a@b.com", True, id="mailto-upper"),
    pytest.param("/relative/path", True, id="rooted-relative"),
    pytest.param("relative/path", True, id="bare-relative"),
    pytest.param("#fragment", True, id="fragment-only"),
    pytest.param(":no-scheme", True, id="leading-colon-relative"),
    pytest.param("//other.example/x", True, id="protocol-relative"),
    pytest.param("1javascript:alert(1)", True, id="digit-prefixed-scheme-is-relative"),
]


_SCRIPT_SCHEME_POLICY: Final[Policy] = Policy(
    tags=frozenset({"a", "img", "p"}),
    attributes={"a": frozenset({"href"}), "img": frozenset({"srcset"}), "p": frozenset({"style"})},
    url_schemes=frozenset({"javascript", "http", "x-callback"}),
    css_properties=frozenset({"background"}),
)


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param('<a href="javascript:alert(1)">x</a>', "<a>x</a>", id="href"),
        pytest.param('<a href="JaVa&#9;ScRiPt:alert(1)">x</a>', "<a>x</a>", id="href-obfuscated"),
        pytest.param('<img srcset="javascript:alert(1) 1x">', "<img>", id="srcset"),
        pytest.param('<p style="background:url(javascript:alert)">x</p>', "<p>x</p>", id="style-url"),
        pytest.param('<a href="http://a.com">x</a>', '<a href="http://a.com">x</a>', id="other-listed-scheme-kept"),
        pytest.param('<a href="x-callback:go">x</a>', '<a href="x-callback:go">x</a>', id="same-length-scheme-kept"),
    ],
)
def test_javascript_scheme_dropped_even_when_allowlisted(html: str, expected: str) -> None:
    assert sanitize(html, _SCRIPT_SCHEME_POLICY) == expected


def test_javascript_scheme_dropped_from_style_element_even_when_allowlisted() -> None:
    policy = replace(_SCRIPT_SCHEME_POLICY, tags=frozenset({"style"}))
    assert sanitize("<style>p{background:url(javascript:alert)}</style>", policy) == "<style>p{}</style>"


@pytest.mark.parametrize(("url", "kept"), _SCHEME_PARITY)
def test_scheme_allowlist_parity(url: str, kept: bool) -> None:  # ruff:ignore[boolean-annotated-positional-parameter]  # the parametrized flag selects the expected outcome
    assert ("href=" in sanitize(f'<a href="{url}">x</a>', Policy())) is kept


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param("a&#xd;b", "a&#13;b", id="cr-text"),
        pytest.param("<div>&#xd;</div>", "&lt;div&gt;&#13;&lt;/div&gt;", id="cr-in-element"),
        pytest.param('<a href="x" title="a&#xd;b">x</a>', '<a href="x" title="a&#13;b">x</a>', id="cr-in-attribute"),
    ],
)
def test_carriage_return_is_stable_across_reparse(payload: str, expected: str) -> None:
    # a raw CR reparses as LF, so the sanitizer must write it as a reference for a second pass to match the first
    once = sanitize(payload)
    assert once == expected
    assert sanitize(once) == once
    assert _live_danger(once) == []


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("<select><plaintext></select><img src=x onerror=alert(1)>", id="plaintext-in-select"),
        pytest.param("<plaintext><img src=x onerror=alert(1)>", id="bare-plaintext"),
    ],
)
def test_allowlisted_plaintext_is_neutralized(payload: str) -> None:
    # a custom policy may allowlist <plaintext>, but its content is raw text that cannot
    # be escaped once the element is kept, so a </select><img onerror> tail would reparse
    # into a live image. Like <xmp>, <plaintext> must always be neutralized (#72).
    policy = Policy(tags=frozenset({"plaintext", "select", "img"}), attributes={"img": frozenset({"src"})})
    out = sanitize(payload, policy)
    assert _live_danger(out) == [], f"live XSS survived: {out!r}"
    assert sanitize(out, policy) == out, "sanitizing is not idempotent"


_SANITIZER_TEMPLATES_ON: Final[Policy] = Policy(
    tags=frozenset({"p", "a", "input"}),
    attributes={"a": frozenset({"href", "title"}), "input": frozenset({"disabled"})},
    strip_template_markers=True,
)


@pytest.mark.parametrize(
    ("fragment", "expected"),
    [
        pytest.param("<p>a{{x}}b</p>", "<p>a b</p>", id="mustache-closed"),
        pytest.param("<p>a${x}b</p>", "<p>a b</p>", id="tmplit-closed"),
        pytest.param("<p>a<%x%>b</p>", "<p>a b</p>", id="erb-closed"),
        pytest.param("<p>a{{x</p>", "<p>a </p>", id="mustache-unclosed"),
        pytest.param("<p>a${x</p>", "<p>a </p>", id="tmplit-unclosed"),
        pytest.param("<p>a<%x</p>", "<p>a </p>", id="erb-unclosed"),
        pytest.param("<p>x{{a}b}}y</p>", "<p>x y</p>", id="inner-close-lead-then-full-close"),
        pytest.param("<p>{{a}</p>", "<p> </p>", id="close-lead-at-last-char-stays-unclosed"),
        pytest.param("<p>a{b}c</p>", "<p>a{b}c</p>", id="brace-without-second-brace-kept"),
        pytest.param("<p>a$b c</p>", "<p>a$b c</p>", id="dollar-without-brace-kept"),
        pytest.param("<p>3 &lt; 5</p>", "<p>3 &lt; 5</p>", id="lt-without-percent-kept"),
        pytest.param("<p>a{</p>", "<p>a{</p>", id="brace-at-end-of-text-kept"),
        pytest.param("<p>a$</p>", "<p>a$</p>", id="dollar-at-end-of-text-kept"),
        pytest.param("<p>a&lt;</p>", "<p>a&lt;</p>", id="lt-at-end-of-text-kept"),
        pytest.param("<p>{{a}}{{b}}</p>", "<p>  </p>", id="two-runs-collapse-independently"),
        pytest.param("<p>café {{x}} fin</p>", "<p>café   fin</p>", id="latin1-marker"),
        pytest.param("<p>東京 ${x} fin</p>", "<p>東京   fin</p>", id="bmp-marker"),
        pytest.param("<p>😀 &lt;%x%&gt; fin</p>", "<p>😀   fin</p>", id="astral-marker"),
        pytest.param("<p>東京 {x} 😀 $x</p>", "<p>東京 {x} 😀 $x</p>", id="wide-false-openers"),
        pytest.param("<p>{{t}}{x} $x &lt;x</p>", "<p> {x} $x &lt;x</p>", id="false-openers-after-marker"),
        pytest.param(f"<p>{'plain ' * 100}{{{{x}}}}</p>", f"<p>{'plain ' * 100} </p>", id="late-marker"),
    ],
)
def test_templates_text_run_collapses(fragment: str, expected: str) -> None:
    assert sanitize(fragment, _SANITIZER_TEMPLATES_ON) == expected


@pytest.mark.parametrize(
    ("fragment", "mode", "expected"),
    [
        pytest.param("<p>{<!---->{x}}</p>", OnDisallowed.ESCAPE, "<p> </p>", id="removed-comment"),
        pytest.param("<p>{<b>{x}}</b></p>", OnDisallowed.STRIP, "<p> </p>", id="stripped-element"),
        pytest.param(
            '<p>{<b>zz</b>{constructor.constructor("alert(1)")()}}</p>', OnDisallowed.REMOVE, "<p> </p>", id="removed"
        ),
        pytest.param("<p>a<b>{</b>{x}}c</p>", OnDisallowed.STRIP, "<p>a c</p>", id="run-of-three"),
        pytest.param("<p><b>{</b>{</p>x", OnDisallowed.STRIP, "<p> </p>x", id="run-at-end-of-parent"),
        pytest.param("<p>{<b>x</b>}</p>", OnDisallowed.STRIP, "<p>{x}</p>", id="merged-without-marker"),
        pytest.param(
            '<p><b>{</b>{x}}<a href="/y">k</a></p>',
            OnDisallowed.STRIP,
            '<p> <a href="/y">k</a></p>',
            id="run-before-kept-element",
        ),
        pytest.param(
            '<p>{{x}}<a href="/y">k</a></p>',
            OnDisallowed.STRIP,
            '<p> <a href="/y">k</a></p>',
            id="single-text-before-kept-element",
        ),
        pytest.param(
            '<p><x-y title="{{x}}">a</x-y></p>',
            OnDisallowed.ESCAPE,
            '<p>&lt;x-y title=" "&gt;a&lt;/x-y&gt;</p>',
            id="escaped-tag-text",
        ),
    ],
)
def test_templates_joined_text_collapses(fragment: str, mode: OnDisallowed, expected: str) -> None:
    # Markers split across text the walk removes or unwraps an element between are still stripped.
    assert sanitize(fragment, replace(_SANITIZER_TEMPLATES_ON, on_disallowed_tag=mode)) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("{{t}}", " ", id="marker"),
        pytest.param("plain", "plain", id="plain"),
        pytest.param("", "", id="empty"),
        pytest.param("$", "$", id="single-opener"),
        pytest.param("café {{t}} fin", "café   fin", id="latin1-marker"),
        pytest.param("東京 ${t} fin", "東京   fin", id="bmp-marker"),
        pytest.param("😀 {{t", "😀  ", id="astral-unclosed"),
        pytest.param("東京 {x} 😀 $x", "東京 {x} 😀 $x", id="wide-false-openers"),
    ],
)
def test_templates_attribute_value(value: str, expected: str) -> None:
    assert sanitize(f'<a href="/x" title="{value}">k</a>', _SANITIZER_TEMPLATES_ON) == (
        f'<a href="/x" title="{expected}">k</a>'
    )


@pytest.mark.parametrize(
    "marker",
    [pytest.param("{{x}}", id="braces"), pytest.param("${x}", id="dollar"), pytest.param("<%x%", id="percent")],
)
def test_templates_in_attribute_names(marker: str) -> None:
    policy = Policy(attribute_prefixes=frozenset({"data-"}), strip_template_markers=True)
    assert sanitize(f'<b data-{marker}="x" data-{{%="y">ok</b>', policy) == '<b data-{%="y">ok</b>'


def test_templates_in_comments() -> None:
    assert sanitize("<!--a{{x}}b-->", Policy(strip_template_markers=True, strip_comments=False)) == "<!--a b-->"


def test_templates_valueless_attribute_survives() -> None:
    assert sanitize("<input disabled>", _SANITIZER_TEMPLATES_ON) == '<input disabled="">'


@pytest.mark.parametrize(
    ("css", "expected"),
    [
        ('<%/*%>@import "x";/* */p{color:red}', "/* */p{color:red;}"),
        ("p$ {color:red}", "p "),
        ("a{ {color:red}}", "a "),
    ],
)
def test_templates_in_stylesheets(css: str, expected: str) -> None:
    policy = Policy(tags=frozenset({"style"}), css_properties=frozenset({"color"}), strip_template_markers=True)
    assert sanitize(f"<style>{css}</style>", policy) == f"<style>{expected}</style>"


def test_templates_off_by_default_keeps_markers() -> None:
    keep = Policy(tags=frozenset({"p"}))
    assert sanitize("<p>a{{x}}b</p>", keep) == "<p>a{{x}}b</p>"


@pytest.mark.parametrize(
    ("fragment", "transform", "tags", "expected"),
    [
        pytest.param("<b>hi</b>", {"b": "strong"}, {"strong"}, "<strong>hi</strong>", id="string-rename"),
        pytest.param("<i>hi</i>", {"i": Transform("em")}, {"em"}, "<em>hi</em>", id="transform-rename-only"),
        pytest.param(
            "<b>a</b><i>b</i>", {"b": "strong"}, {"strong", "i"}, "<strong>a</strong><i>b</i>", id="one-of-two"
        ),
        pytest.param("<b>x</b>", {"b": "strong"}, {"em"}, "&lt;strong&gt;x&lt;/strong&gt;", id="target-not-allowed"),
        pytest.param("<p>x</p>", {"b": "strong"}, {"p"}, "<p>x</p>", id="no-rule-untouched"),
    ],
)
def test_transform_renames(fragment: str, transform: dict[str, Transform | str], tags: set[str], expected: str) -> None:
    assert sanitize(fragment, Policy(tags=frozenset(tags), transform_tags=transform)) == expected


@pytest.mark.parametrize("tag", [pytest.param("p", id="paragraph"), pytest.param("li", id="list-item")])
def test_renamed_elements_balance(tag: str) -> None:
    policy = Policy(tags=frozenset({tag}), transform_tags={"div": tag})
    source = "<div><div>inner</div>outer</div>"
    assert (
        sanitize(source, policy)
        == sanitize(parse_fragment(source), policy)
        == (f"<{tag}>&lt;{tag}&gt;inner&lt;/{tag}&gt;outer</{tag}>")
    )


def test_transform_nests_and_recurses() -> None:
    policy = Policy(tags=frozenset({"strong", "em"}), transform_tags={"b": "strong", "i": "em"})
    assert sanitize("<b>a<i>b</i>c</b>", policy) == "<strong>a<em>b</em>c</strong>"


def test_transform_adds_allowlisted_attribute() -> None:
    policy = Policy(
        tags=frozenset({"div"}),
        attributes={"div": frozenset({"class"})},
        transform_tags={"center": Transform("div", {"class": "center"})},
    )
    assert sanitize("<center>x</center>", policy) == '<div class="center">x</div>'


def test_transform_added_attribute_still_needs_allowlist() -> None:
    policy = Policy(tags=frozenset({"div"}), transform_tags={"center": Transform("div", {"class": "c"})})
    assert sanitize("<center>x</center>", policy) == "<div>x</div>"


def test_transform_added_attribute_overwrites_existing() -> None:
    policy = Policy(
        tags=frozenset({"div"}),
        attributes={"div": frozenset({"class"})},
        transform_tags={"div": Transform("div", {"class": "safe"})},
    )
    assert sanitize('<div class="danger">x</div>', policy) == '<div class="safe">x</div>'


@pytest.mark.parametrize(
    ("target", "fragment", "expected"),
    [
        pytest.param("script", "<b>evil</b>", "&lt;script&gt;evil&lt;/script&gt;", id="script"),
        pytest.param("iframe", "<b>x</b>", "&lt;iframe&gt;x&lt;/iframe&gt;", id="iframe"),
    ],
)
def test_transform_cannot_smuggle_unsafe_tag(target: str, fragment: str, expected: str) -> None:
    policy = Policy(tags=frozenset({"strong", target}), transform_tags={"b": target})
    assert sanitize(fragment, policy) == expected


def test_transform_added_url_attribute_is_scheme_scrubbed() -> None:
    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"href"})},
        transform_tags={"b": Transform("a", {"href": "javascript:alert(1)"})},
    )
    assert sanitize("<b>x</b>", policy) == "<a>x</a>"


def test_transform_target_never_bypasses_on_handler_scrub() -> None:
    policy = Policy(
        tags=frozenset({"div"}),
        attributes={"div": frozenset({"onclick"})},
        transform_tags={"b": Transform("div", {"onclick": "steal()"})},
    )
    assert sanitize("<b>x</b>", policy) == "<div>x</div>"


def test_transform_canonicalizes_html_names_before_safety_checks() -> None:
    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"href", "onclick", "title"})},
        transform_tags={"b": Transform("A", {"HREF": "javascript:x", "OnClick": "steal()", "TITLE": "safe"})},
    )
    assert sanitize("<b>x</b>", policy) == '<a title="safe">x</a>'


def test_transform_canonicalizes_unsafe_html_target() -> None:
    policy = Policy(tags=frozenset({"script"}), transform_tags={"b": "SCRIPT"})
    assert sanitize("<b>x</b>", policy) == "&lt;script&gt;x&lt;/script&gt;"


def test_transform_reports_target_name() -> None:
    html, removed = sanitize_report("<b>e</b>", Policy(tags=frozenset({"strong"}), transform_tags={"b": "script"}))
    assert html == "&lt;script&gt;e&lt;/script&gt;"
    assert [(item.tag, item.attribute) for item in removed] == [("script", None)]


def test_transform_skips_foreign_elements() -> None:
    policy = Policy(tags=frozenset({"svg", "strong"}), transform_tags={"b": "strong"})
    assert sanitize("<svg></svg><b>x</b>", policy) == "<svg></svg><strong>x</strong>"


@pytest.mark.parametrize(
    ("target", "error", "message"),
    [
        pytest.param(5, TypeError, "must be a str or Transform, got int", id="wrong-type"),
        pytest.param("", ValueError, "must be a non-empty string", id="empty-string"),
        pytest.param(Transform(""), ValueError, "must be a non-empty string", id="empty-transform-tag"),
    ],
)
def test_transform_rejects_bad_rule(target: Transform | str | int, error: type[Exception], message: str) -> None:
    with pytest.raises(error, match=message):
        Sanitizer(Policy(transform_tags={"b": target}))  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


_XML: Final[Policy] = Policy(
    tags=frozenset({"p", "br", "a", "strong", "em", "img", "svg", "rect", "math", "mi"}),
    attributes={"a": frozenset({"href"}), "img": frozenset({"src"})},
    xml=True,
)


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>a<br>b</p>", '<p xmlns="http://www.w3.org/1999/xhtml">a<br/>b</p>', id="void-self-closes"),
        pytest.param("<img src=a>", '<img xmlns="http://www.w3.org/1999/xhtml" src="a"/>', id="void-with-attr"),
        pytest.param(
            "<strong>x & y < z</strong>",
            '<strong xmlns="http://www.w3.org/1999/xhtml">x &amp; y &lt; z</strong>',
            id="text-escaped",
        ),
        pytest.param(
            '<a href="?a=1&b=2">l</a>',
            '<a xmlns="http://www.w3.org/1999/xhtml" href="?a=1&amp;b=2">l</a>',
            id="attr-escaped",
        ),
        pytest.param("<svg><rect></svg>", '<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>', id="svg-namespace"),
        pytest.param(
            "<math><mi>x</mi></math>",
            '<math xmlns="http://www.w3.org/1998/Math/MathML"><mi>x</mi></math>',
            id="mathml-namespace",
        ),
    ],
)
def test_xml_output_is_well_formed(html: str, expected: str) -> None:
    out = sanitize(html, _XML)
    assert out == expected
    _well_formed(out)


def _well_formed(fragment: str) -> None:
    # Assert a sanitized fragment reparses as XML once wrapped in a single root, so it is well-formed.
    parse_xml(f"<root>{fragment}</root>")


def test_control_characters_are_dropped_from_xml() -> None:
    out = sanitize("<p>bad\x0cchar\x01here</p>", _XML)
    assert out == '<p xmlns="http://www.w3.org/1999/xhtml">badcharhere</p>'
    _well_formed(out)


_EITHER_FORM: Final[Policy] = Policy(
    tags=frozenset({"p", "a", "style", "meta", "img", "video"}),
    attributes={
        "p": frozenset({"style", "title"}),
        "a": frozenset({"href"}),
        "meta": frozenset({"content", "http-equiv"}),
        "img": frozenset({"srcset"}),
        "video": frozenset({"src", "poster"}),
    },
    css_properties=frozenset({"color", "font-family", "background-image", "width"}),
    media_hosts=frozenset({"media.example"}),
    strip_comments=False,
    strip_template_markers=True,
)


@pytest.mark.parametrize(
    ("html", "as_html", "as_xml"),
    [
        pytest.param(
            '<p style=\'font-family:"q\\\x1f\\";width:1px;margin:0;"\'>x</p>',
            '<p style="font-family:&quot;q\\\\&quot;; width:1px">x</p>',
            f'<p{_XHTML} style="font-family:&quot;q\\\\&quot;; width:1px">x</p>',
            id="css-string-closed-by-drop",
        ),
        pytest.param(
            '<p style="color:red;background-image:u\x02rl(javascript:void(0))">x</p>',
            '<p style="color:red">x</p>',
            f'<p{_XHTML} style="color:red">x</p>',
            id="css-url-joined",
        ),
        pytest.param(
            f'<p style=\'font-family:"q\\\x1f\\";{"color:red;" * 6}x:1;"\'>x</p>',
            f'<p style="font-family:&quot;q\\\\&quot;{"; color:red" * 6}">x</p>',
            f'<p{_XHTML} style="font-family:&quot;q\\\\&quot;{"; color:red" * 6}">x</p>',
            id="css-rescrub-same-length",
        ),
        pytest.param(
            '<p style="width:expre\ufffession(1)">x</p>', "<p>x</p>", f"<p{_XHTML}>x</p>", id="css-expression-joined"
        ),
        pytest.param(
            "<style>i{background-image:u\x1erl(javascript:void(0));color:blue}</style>",
            "<style>i{color:blue;}</style>",
            f"<style{_XHTML}>i{{color:blue;}}</style>",
            id="stylesheet-url-joined",
        ),
        pytest.param("<p>${\x02x}</p>", "<p> </p>", f"<p{_XHTML}> </p>", id="template-text"),
        pytest.param("<p>${x}a$\x02</p>", "<p> a$\x02</p>", f"<p{_XHTML}> a$</p>", id="template-opener-at-end"),
        pytest.param("<p>&lt;\x02% x %\x02&gt;</p>", "<p> </p>", f"<p{_XHTML}> </p>", id="template-text-angle"),
        pytest.param(
            '<p title="{\x1f{ y }\x1f}">z</p>', '<p title=" ">z</p>', f'<p{_XHTML} title=" ">z</p>', id="template-attr"
        ),
        pytest.param(
            '<meta http-equiv="Re\x1fFresh" content="1; URL=javascript:void(0)">',
            '<meta http-equiv="Re\x1fFresh">',
            f'<meta{_XHTML} http-equiv="ReFresh"/>',
            id="refresh-joined",
        ),
        pytest.param(
            '<meta http-equiv="refreshed" content="1; URL=/next">',
            '<meta http-equiv="refreshed" content="1; URL=/next">',
            f'<meta{_XHTML} http-equiv="refreshed" content="1; URL=/next"/>',
            id="not-refresh",
        ),
        pytest.param('<a href="https:/\uffff/[x">y</a>', "<a>y</a>", f"<a{_XHTML}>y</a>", id="href-authority-joined"),
        pytest.param('<img srcset="https:/\uffff/[x 1x">', "<img>", f"<img{_XHTML}/>", id="srcset-authority-joined"),
        pytest.param(
            '<video src="https://media.example/clip\x02.mp4" poster="/still.png"></video>',
            '<video src="https://media.example/clip\x02.mp4" poster="/still.png"></video>',
            f'<video{_XHTML} src="https://media.example/clip.mp4" poster="/still.png"/>',
            id="media-host-kept",
        ),
        pytest.param(
            '<p style="color:gr\x02een" title="t\x02u">v\x02w</p>',
            '<p style="color:gr\x02een" title="t\x02u">v\x02w</p>',
            f'<p{_XHTML} style="color:green" title="tu">vw</p>',
            id="harmless-kept",
        ),
    ],
)
def test_checks_judge_the_form_each_serializer_writes(html: str, as_html: str, as_xml: str) -> None:
    # the XML serializer drops what XML cannot hold, joining its neighbors, so a value must pass in both forms
    node = sanitize_node(parse_fragment(html), _EITHER_FORM)
    assert (sanitize(html, _EITHER_FORM), node.inner_html) == (as_html, as_html)
    assert (sanitize(html, replace(_EITHER_FORM, xml=True)), node.inner_xml) == (as_xml, as_xml)
    _well_formed(as_xml)


def test_html_output_keeps_the_characters_xml_drops() -> None:
    html = '<p style="color:gr\x02een" title="t\x02u">{\x02x}</p>'
    assert sanitize(html, _EITHER_FORM) == html


@pytest.mark.parametrize(
    ("policy", "html", "expected"),
    [
        pytest.param(
            replace(_EITHER_FORM, attribute_predicate=lambda _tag, _name, value: "secret" not in value),
            '<p title="sec\x1fret">a</p><p title="sec\x1fond">b</p>',
            '<p>a</p><p title="sec\x1fond">b</p>',
            id="attribute-predicate",
        ),
        pytest.param(
            replace(_EITHER_FORM, attribute_values={"p": {"title": frozenset({"one\x01two"})}}),
            '<p title="one\x01two">a</p>',
            "<p>a</p>",
            id="attribute-values",
        ),
        pytest.param(
            Policy(
                tags=frozenset({"button"}),
                custom_element_check=lambda name: name != "x-blocked",
                allow_customized_builtins=True,
            ),
            '<button is="x-bl\x01ocked">a</button><button is="x-op\x01en">b</button>',
            '<button>a</button><button is="x-op\x01en">b</button>',
            id="customized-builtin",
        ),
        pytest.param(
            replace(_EITHER_FORM, attribute_filter=lambda _tag, _name, value: value.replace("?", "\x1f")),
            '<p title="$?{x}">a</p>',
            '<p title=" ">a</p>',
            id="attribute-filter",
        ),
        pytest.param(
            replace(
                _EITHER_FORM, set_attributes={"p": {"style": "background-image:u\x02rl(javascript:void(0));color:red"}}
            ),
            "<p>a</p>",
            '<p style="color:red">a</p>',
            id="set-attributes",
        ),
    ],
)
def test_policy_values_are_judged_in_the_xml_form(policy: Policy, html: str, expected: str) -> None:
    assert sanitize(html, policy) == expected


def test_attribute_predicate_raising_on_the_xml_form_propagates() -> None:
    def predicate(_tag: str, _name: str, value: str) -> bool:
        if "\x01" not in value:
            raise ValueError(value)
        return True

    with pytest.raises(ValueError, match=r"^ab$"):
        sanitize('<p title="a\x01b">c</p>', replace(_EITHER_FORM, attribute_predicate=predicate))


def test_kept_comment_is_neutralized_for_xml() -> None:
    out = sanitize("<p>a</p><!-- c--d- -->", Policy(tags=frozenset({"p"}), strip_comments=False, xml=True))
    assert out == '<p xmlns="http://www.w3.org/1999/xhtml">a</p><!-- c- -d- -->'
    _well_formed(out)


def test_kept_comment_for_xml_cannot_end_early_in_html() -> None:
    # `<!-->` is a whole comment to an HTML parser, so the XHTML output spaces a leading `>` away from the opener
    policy = Policy(tags=frozenset({"div"}), strip_comments=False, xml=True)
    out = sanitize(parse_xml("<div><!--><img src=x onerror=alert(1)>--></div>"), policy)
    assert out == "<div><!-- ><img src=x onerror=alert(1)>--></div>"
    _well_formed(out)


def test_default_policy_still_emits_html() -> None:
    assert sanitize("<p>a<br>b") == "&lt;p&gt;a&lt;br&gt;b"
    assert sanitize("<a href='http://x'>l</a>") == '<a href="http://x">l</a>'


def test_disallowed_tag_escaped_stays_well_formed() -> None:
    out = sanitize("<p>ok</p><script>evil()</script>", Policy(tags=frozenset({"p"}), xml=True))
    assert "<script" not in out
    _well_formed(out)


def test_report_reports_drops_and_emits_xml() -> None:
    out, removed = sanitize_report("<p>keep<br><span>drop</span></p>", _XML)
    assert out == '<p xmlns="http://www.w3.org/1999/xhtml">keep<br/>&lt;span&gt;drop&lt;/span&gt;</p>'
    assert [item.tag for item in removed] == ["span"]
    _well_formed(out)


def test_sanitizer_instance_reuses_xml_policy() -> None:
    cleaner = Sanitizer(_XML)
    assert cleaner.sanitize("<br>") == '<br xmlns="http://www.w3.org/1999/xhtml"/>'
    assert cleaner.sanitize("<img src=x>") == f'<img{_XHTML} src="x"/>'


_XML_ORACLE_POLICY: Final[Policy] = Policy(
    tags=frozenset({"p", "br", "a", "strong", "em", "img", "ul", "li", "svg", "rect", "circle", "math", "mi"}),
    attributes={"a": frozenset({"href"}), "img": frozenset({"src", "alt"})},
    strip_comments=False,
    xml=True,
)


@pytest.mark.parametrize(
    ("html", "tags", "text"),
    [
        pytest.param("<p>a<br>b<br>c</p>", ["p"], "abc", id="voids"),
        pytest.param("<ul><li>one<li>two</ul>", ["ul"], "onetwo", id="implied-end-tags"),
        pytest.param('<a href="?x=1&y=2&z">link & more</a>', ["a"], "link & more", id="entities"),
        pytest.param("<p>a<!-- c--d- -->b</p>", ["p"], "ab", id="comment"),
        pytest.param("<svg><rect/><circle/></svg>", ["svg"], "", id="svg"),
        pytest.param("<math><mi>x</mi></math>", ["math"], "x", id="mathml"),
        pytest.param("<p>ctrl\x0c\x01chars</p>", ["p"], "ctrlchars", id="control-chars"),
        pytest.param("<img src=x alt='a<b\"c'>", ["img"], "", id="attr-specials"),
        pytest.param(
            "<p>text</p><script>evil()</script><em>more</em>",
            ["p", "em"],
            "text<script>evil()</script>more",
            id="escaped-script",
        ),
    ],
)
@pytest.mark.oracle
def test_output_parses_under_lxml(html: str, tags: list[str], text: str) -> None:
    lxml_etree: Final[ModuleType] = pytest.importorskip("lxml.etree")
    root = lxml_etree.fromstring(f"<root>{sanitize(html, _XML_ORACLE_POLICY)}</root>".encode())
    assert ([lxml_etree.QName(child).localname for child in root], root.xpath("string(.)")) == (tags, text)


_DOMPURIFY_FIXTURE: Final[Path] = Path(__file__).parent / "data" / "dompurify_expect.mjs"


@dataclass(frozen=True, slots=True, kw_only=True)
class _DompurifyCase:
    payload: str
    accepted: frozenset[str]
    title: str


def _load_cases() -> list[_DompurifyCase]:
    # Extract the ``{payload, expected}`` entries from the ESM fixture by decoding each object with the JSON reader.
    body = _DOMPURIFY_FIXTURE.read_text(encoding="utf-8").split("export default", 1)[1]
    decoder = json.JSONDecoder()
    index = body.index("[") + 1
    cases: list[_DompurifyCase] = []
    while True:
        while body[index] in " \t\r\n,":  # whitespace and the array/element separators between entries
            index += 1
        if body[index] == "]":
            return cases
        entry, index = decoder.raw_decode(body, index)
        expected = entry["expected"]
        accepted = frozenset(expected if isinstance(expected, list) else [expected])
        cases.append(_DompurifyCase(payload=entry["payload"], accepted=accepted, title=entry.get("title", "")))


_DOMPURIFY_CASES: Final[list[_DompurifyCase]] = _load_cases()
_DOMPURIFY_IDS: Final[list[str]] = [
    f"{position:03d}-{re.sub(r'[^a-z0-9]+', '-', case.title.lower()).strip('-')[:48] or 'untitled'}"
    for position, case in enumerate(_DOMPURIFY_CASES)
]

# A max-permissive adversarial policy: keep the whole HTML/SVG/MathML structural surface and every attribute name so the
# only thing removing danger is the non-configurable C baseline (unsafe tags, on* handlers, non-allowlisted schemes,
# CSS scrubbing). This is the strongest bypass surface -- a restrictive policy would escape most payloads to inert text
# and never exercise a kept, attack-capable element.
_DOMPURIFY_PERMISSIVE_TAGS: Final[frozenset[str]] = frozenset({
    "a", "abbr", "b", "blockquote", "br", "button", "caption", "cite", "code", "col", "colgroup", "dd", "del", "div",
    "dl", "dt", "em", "figcaption", "figure", "form", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "input",
    "ins", "label", "li", "mark", "ol", "option", "p", "pre", "q", "s", "script", "select", "small", "span",
    "strong", "style",
    "sub", "sup", "table", "tbody", "td", "textarea", "tfoot", "th", "thead", "tr", "u", "ul",
    "svg", "g", "rect", "circle", "path", "defs", "filter", "fegaussianblur", "image", "title", "desc",
    "foreignobject", "text", "use", "animate", "animateColor", "animateMotion", "animateTransform", "set",
    "math", "mi", "mo", "mn", "ms", "mtext", "mrow", "mglyph", "annotation-xml",
})  # fmt: skip
_DOMPURIFY_PERMISSIVE: Final[Policy] = Policy(
    tags=_DOMPURIFY_PERMISSIVE_TAGS,
    attributes=MappingProxyType({"*": frozenset({"*"})}),
    url_schemes=DEFAULT_SCHEMES,
    css_properties=DEFAULT_CSS_PROPERTIES,
)
_DOMPURIFY_POLICIES: Final[list[pytest.ParameterSet]] = [
    pytest.param(Policy(), id="default"),
    pytest.param(Policy.relaxed(), id="relaxed"),
    pytest.param(_DOMPURIFY_PERMISSIVE, id="permissive"),
]

# Scriptable elements that execute or load code if they survive in the HTML namespace; scheme prefixes that run script.
_DOMPURIFY_DANGER_TAGS: Final[frozenset[str]] = frozenset({
    "script",
    "iframe",
    "object",
    "embed",
    "frame",
    "style",
    "noscript",
    "base",
})
_DOMPURIFY_URL_ATTRS: Final[frozenset[str]] = frozenset({
    "href",
    "src",
    "action",
    "xlink:href",
    "formaction",
    "poster",
    "background",
    "cite",
    "ping",
})
# CSS constructs that execute or fetch when a kept <style> body or style attribute survives the property scrub.
_DOMPURIFY_CSS_DANGER: Final[tuple[str, ...]] = (
    "javascript:",
    "vbscript:",
    "expression(",
    "@import",
    "behavior:",
    "-moz-binding",
)


@pytest.mark.parametrize("policy", _DOMPURIFY_POLICIES)
@pytest.mark.parametrize("case", _DOMPURIFY_CASES, ids=_DOMPURIFY_IDS)
def test_dompurify_payload_sanitizes_to_inert(case: _DompurifyCase, policy: Policy) -> None:
    survived = _live_danger(sanitize(case.payload, policy))
    assert survived == [], (
        f"sanitizer bypass -- executable markup survived DOMPurify payload {case.title!r}: {survived}"
    )


@pytest.mark.parametrize("case", _DOMPURIFY_CASES, ids=_DOMPURIFY_IDS)
def test_turbohtml_is_never_less_safe_than_dompurify(case: _DompurifyCase) -> None:
    # "output in the accepted set" is the wrong metric on its own: DOMPurify keeps data: image URIs and does not scrub
    # CSS, so its accepted outputs carry constructs turbohtml strips by design, and the two allowlists differ. The
    # security-equivalence claim is the one that holds every time -- turbohtml's output is byte-identical to an accepted
    # DOMPurify output, or, where the allowlists diverge, still provably inert. It is never a downgrade.
    out = sanitize(case.payload, _DOMPURIFY_PERMISSIVE)
    assert out in case.accepted or _live_danger(out) == [], f"downgrade vs DOMPurify on {case.title!r}: {out!r}"


def test_attr_value_normalizes_every_shape() -> None:
    assert (_attr_value(None), _attr_value(["A", "B"]), _attr_value("HrEf")) == ("", "a b", "href")


# Guard the oracle: each row pins the exact label _live_danger yields (or [] for the inert counterpart), so a checker
# that stopped detecting a class would fail here rather than silently green-light a bypass in the corpus run above.
@pytest.mark.parametrize(
    ("html", "survived"),
    [
        pytest.param("<script>alert(1)</script>", ["<script>"], id="scriptable-element"),
        pytest.param("<svg><script>alert(1)</script></svg>", ["<script>"], id="svg-script"),
        pytest.param("<style>a{background:url(javascript:alert(1))}</style>", ["style-body"], id="style-body-danger"),
        pytest.param("<style>a{color:red}</style>", [], id="style-body-benign"),
        pytest.param("<svg><style>a{behavior:url(#x)}</style></svg>", ["style-body"], id="svg-style-danger"),
        pytest.param("<svg><style>a{fill:red}</style></svg>", [], id="svg-style-benign"),
        pytest.param('<img src=x onerror="alert(1)">', ["@onerror"], id="event-handler"),
        pytest.param('<p style="behavior:url(#x)">x</p>', ["@style"], id="style-attr-danger"),
        pytest.param('<p style="color:red">x</p>', [], id="style-attr-benign"),
        pytest.param('<a href="javascript:alert(1)">x</a>', ["href=javascript:alert(1)"], id="url-danger"),
        pytest.param('<a href="https://example.com">x</a>', [], id="url-benign"),
        pytest.param(
            '<svg><animate attributeName="xlink:href" from="javascript:x"></animate></svg>',
            ["<animate>->xlink:href"],
            id="svg-animation-from",
        ),
        pytest.param(
            '<svg><set attributeName="XLINK:HREF" to="JAVASCRIPT:x"></set></svg>',
            ["<set>->xlink:href"],
            id="svg-animation-to-case",
        ),
        pytest.param(
            '<svg><animateTransform attributeName="xlink:href" values="https://safe;javascript:x"></animateTransform></svg>',
            ["<animateTransform>->xlink:href"],
            id="svg-animation-values",
        ),
        pytest.param(
            '<svg><animate attributeName="onload" to="alert(1)"></animate></svg>',
            ["<animate>->onload"],
            id="svg-animation-handler",
        ),
        pytest.param(
            '<svg><animate attributeName="fill" to="red"></animate></svg>',
            [],
            id="svg-animation-non-url-target",
        ),
        pytest.param(
            '<svg><animate attributeName="xlink:href" from="https://example.com"></animate></svg>',
            [],
            id="svg-animation-safe-url",
        ),
        pytest.param(
            '<animate attributeName="xlink:href" from="javascript:x"></animate>',
            [],
            id="html-animation-name-inert",
        ),
        pytest.param("<iframe></iframe>", ["<iframe>"], id="dangerous-html-element"),
    ],
)
def test_live_danger_labels_every_executable_construct(html: str, survived: list[str]) -> None:
    assert _live_danger(html) == survived


@pytest.mark.parametrize(
    "count", [pytest.param(0, id="empty"), pytest.param(1, id="single"), pytest.param(1024, id="wide")]
)
def test_escaped_opening_attribute_width(count: int) -> None:
    attributes: Final[str] = "".join(f' a{index}="{index}"' for index in range(count))
    expected: Final[str] = f"&lt;x{attributes}&gt;text&lt;/x&gt;"
    assert sanitize(f"<x{attributes}>text</x>", Policy(on_disallowed_tag=OnDisallowed.ESCAPE)) == expected


@pytest.mark.parametrize(
    "count", [pytest.param(0, id="empty"), pytest.param(1, id="single"), pytest.param(1024, id="wide")]
)
def test_stripped_opening_attribute_width(count: int) -> None:
    attributes: Final[str] = "".join(f' a{index}="{index}"' for index in range(count))
    assert sanitize(f"<x{attributes}>text</x>", Policy(on_disallowed_tag=OnDisallowed.STRIP)) == "text"


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        pytest.param('bare empty=""', "bare empty", id="bare-and-empty"),
        pytest.param('é="café" 東京="東京" 😀="😀"', 'é="café" 東京="東京" 😀="😀"', id="unicode-names-and-values"),
        pytest.param("a='&lt;&amp;&quot;é東京😀'", 'a="&lt;&amp;"é東京😀"', id="raw-value-quoting"),
    ],
)
def test_escaped_opening_raw_attributes(attributes: str, expected: str) -> None:
    assert sanitize(f"<x {attributes}>text</x>") == f"&lt;x {expected}&gt;text&lt;/x&gt;"


@pytest.mark.parametrize(
    "name", [pytest.param("\ud800", id="high-surrogate"), pytest.param("\udfff", id="low-surrogate")]
)
def test_escaped_opening_surrogate_attribute_name(name: str) -> None:
    assert sanitize(f'<x valid="v" {name}="v">text</x>') == f'&lt;x valid="v" {name}="v"&gt;text&lt;/x&gt;'


@pytest.mark.parametrize(
    "report",
    [
        pytest.param(lambda sanitizer, document, _policy: sanitizer.sanitize_report_node(document), id="sanitizer"),
        pytest.param(lambda _sanitizer, document, policy: sanitize_report_node(document, policy), id="function"),
    ],
)
def test_document_node_return_types(
    report: Callable[[Sanitizer, Document, Policy], tuple[Document, list[Removed]]],
) -> None:
    document: Final[Document] = parse("<p onclick='x'>hi</p>")
    policy: Final[Policy] = Policy(tags=frozenset({"html", "head", "body", "p"}))
    sanitizer: Final[Sanitizer] = Sanitizer(policy)
    cleaned: Final[Document] = assert_type(sanitizer.sanitize_node(document), Document)
    result: Final[tuple[Document, list[Removed]]] = assert_type(
        report(sanitizer, document, policy), tuple[Document, list[Removed]]
    )
    assert (cleaned.serialize(), result[0].serialize(), result[1]) == (
        "<html><head></head><body><p>hi</p></body></html>",
        "<html><head></head><body><p>hi</p></body></html>",
        [Removed("p", "onclick")],
    )


_LEADING_ATTRIBUTES: Final[str] = " ".join(f'data-{index}="x"' for index in range(31))


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param('<p \ud800="x">text</p>', "<p>text</p>", id="rejected-single"),
        pytest.param(
            f'<p {_LEADING_ATTRIBUTES} \ud800="x">text</p>',
            f"<p {_LEADING_ATTRIBUTES}>text</p>",
            id="rejected-compacted",
        ),
        pytest.param('<p data-\ud800="x">text</p>', '<p data-\ud800="x">text</p>', id="allowed-single"),
        pytest.param(
            f'<p {_LEADING_ATTRIBUTES} data-\ud800="x">text</p>',
            f'<p {_LEADING_ATTRIBUTES} data-\ud800="x">text</p>',
            id="allowed-compacted",
        ),
    ],
)
def test_kept_element_surrogate_attribute_name(html: str, expected: str) -> None:
    policy: Final[Policy] = Policy(tags=frozenset({"p"}), attributes={}, attribute_prefixes=frozenset({"data-"}))
    assert sanitize(html, policy) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param('<p a\ud800b="x" data-0="x">text</p>', '<p data-0="x">text</p>', id="inside-rejected"),
        pytest.param('<p data-a\ud800b="x">text</p>', '<p data-a\ud800b="x">text</p>', id="inside-prefix-allowed"),
    ],
)
def test_surrogate_attribute_name_policy(html: str, expected: str) -> None:
    policy: Final[Policy] = Policy(tags=frozenset({"p"}), attributes={}, attribute_prefixes=frozenset({"data-"}))
    assert sanitize(html, policy) == expected


@pytest.mark.parametrize(
    ("attributes", "prefixes", "expected"),
    [
        pytest.param({}, frozenset({"data-"}), '<p data-é="x">text</p>', id="unicode-prefix"),
        pytest.param({"p": frozenset({"é"})}, frozenset(), '<p é="x">text</p>', id="unicode-exact"),
        pytest.param({}, frozenset(), "<p>text</p>", id="unicode-rejected"),
    ],
)
def test_unicode_attribute_name_policy(
    attributes: dict[str, frozenset[str]], prefixes: frozenset[str], expected: str
) -> None:
    policy: Final[Policy] = Policy(tags=frozenset({"p"}), attributes=attributes, attribute_prefixes=prefixes)
    assert sanitize('<p class="x" é="x" data-é="x">text</p>', policy) == expected


def test_attribute_name_allowlist_mutation_from_callback() -> None:
    allowed: Final[set[str]] = {"data-first", "data-second"}

    def change_allowed(_tag: str, name: str, value: str) -> str:
        if name == "data-first":
            allowed.remove("data-second")
            allowed.add("data-third")
        return value

    policy: Final[Policy] = Policy(
        tags=frozenset({"p"}),
        attributes={"p": cast("frozenset[str]", allowed)},
        attribute_filter=change_allowed,
    )
    assert sanitize('<p data-first="1" data-second="2" data-third="3">text</p>', policy) == (
        '<p data-first="1" data-third="3">text</p>'
    )


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("http://[", id="open"),
        pytest.param("http://host]", id="close"),
        pytest.param("https://[host/path", id="before-path"),
        pytest.param("http://[host?query]", id="query-cannot-close"),
        pytest.param("http://[host#fragment]", id="fragment-cannot-close"),
        pytest.param("http://[host/path]", id="path-cannot-close"),
        pytest.param("//[", id="relative-authority-open"),
        pytest.param("//host]", id="relative-authority-close"),
        pytest.param("http://user[@host", id="userinfo-open"),
        pytest.param("http://user]@host", id="userinfo-close"),
        pytest.param(" \t\r\nHTTP://[", id="leading-whitespace"),
        pytest.param("\x01\x1fhttp://[", id="leading-controls"),
        pytest.param("h\tt\nt\rp://[", id="scheme-controls"),
        pytest.param("http:\t/\n/[", id="authority-controls"),
        pytest.param(" \t//[", id="relative-leading-whitespace"),
    ],
)
def test_clean_url_authority_drops_the_href(value: str) -> None:
    result: Final[str] = clean(f'<a href="{escape(value, quote=True)}">x</a>')
    assert dict(parse_fragment(result).select("a")[0].attrs) == {}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("http://[]", "http://[]", id="empty-literal"),
        pytest.param("http://[bad]", "http://[bad]", id="hostname-literal"),
        pytest.param("http://[::1]", "http://[::1]", id="ipv6"),
        pytest.param("http://x[y]", "http://x[y]", id="embedded-brackets"),
        pytest.param("http://]@[host", "http://]@[host", id="userinfo-pairs-host"),
        pytest.param("http://[user]@host", "http://[user]@host", id="userinfo-paired"),
        pytest.param("//[bad]", "//[bad]", id="relative-authority-paired"),
        pytest.param("http://host/path[", "http://host/path[", id="path"),
        pytest.param("http://host?query[", "http://host?query[", id="query"),
        pytest.param("http://host#fragment[", "http://host#fragment[", id="fragment"),
        pytest.param("/path[", "/path[", id="relative-path"),
        pytest.param("?query[", "?query[", id="relative-query"),
        pytest.param("#fragment[", "#fragment[", id="relative-fragment"),
        pytest.param("relative[", "relative[", id="plain-relative"),
        pytest.param("http:/[", "http:/[", id="single-slash"),
        pytest.param("http:", "http:", id="scheme-only"),
        pytest.param("http:/", "http:/", id="scheme-and-slash"),
        pytest.param("http://", "http://", id="empty-authority"),
        pytest.param("https[://host", "https[://host", id="invalid-scheme"),
        pytest.param("mailto:user[", "mailto:user[", id="opaque"),
    ],
)
def test_clean_url_authority_keeps_the_href(value: str, expected: str) -> None:
    result: Final[str] = clean(f'<a href="{escape(value, quote=True)}">x</a>')
    assert dict(parse_fragment(result).select("a")[0].attrs) == {"href": expected}


_URL_AUTHORITY_VALUES: Final[list[pytest.ParameterSet]] = [
    pytest.param(attribute, value, id=attribute)
    for attribute, value in (
        ("href", "http://["),
        ("src", "http://["),
        ("srcset", "safe.png 1x, http://[ 2x"),
        ("imagesrcset", "safe.png 1x, http://[ 2x"),
    )
]


@pytest.mark.parametrize(("attribute", "value"), _URL_AUTHORITY_VALUES)
def test_sanitize_url_authority_after_input(attribute: str, value: str) -> None:
    policy: Final[Policy] = Policy(tags=frozenset({"x"}), attributes={"x": frozenset({attribute})})
    result: Final[str] = sanitize(f'<x {attribute}="{value}"></x>', policy)
    assert dict(parse_fragment(result).select("x")[0].attrs) == {}


@pytest.mark.parametrize(("attribute", "value"), _URL_AUTHORITY_VALUES)
def test_sanitize_url_authority_after_rewrite(attribute: str, value: str) -> None:
    policy: Final[Policy] = Policy(
        tags=frozenset({"x"}),
        attributes={"x": frozenset({attribute})},
        attribute_filter=lambda _tag, _name, _value: value,
    )
    result: Final[str] = sanitize(f'<x {attribute}="https://safe.example/"></x>', policy)
    assert dict(parse_fragment(result).select("x")[0].attrs) == {}


@pytest.mark.parametrize(("attribute", "value"), _URL_AUTHORITY_VALUES)
def test_sanitize_url_authority_after_forced_value(attribute: str, value: str) -> None:
    policy: Final[Policy] = Policy(
        tags=frozenset({"x"}),
        attributes={"x": frozenset({attribute})},
        set_attributes={"x": {attribute: value}},
    )
    result: Final[str] = sanitize(f'<x {attribute}="https://safe.example/"></x>', policy)
    assert dict(parse_fragment(result).select("x")[0].attrs) == {}


def test_sanitize_data_url_brackets() -> None:
    value: Final[str] = f"data:text/plain,{'[' * 100_000}"
    policy: Final[Policy] = Policy(
        tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, url_schemes=frozenset({"data"})
    )
    result: Final[str] = sanitize(f'<a href="{value}">x</a>', policy)
    assert dict(parse_fragment(result).select("a")[0].attrs) == {"href": value}


def test_predicate_keeps_every_attribute() -> None:
    policy: Final[Policy] = Policy(attribute_predicate=lambda _tag, _name, _value: True)
    assert sanitize('<a title="first" href="https://example.com">x</a>', policy) == (
        '<a title="first" href="https://example.com">x</a>'
    )


def test_predicate_rejects_the_title() -> None:
    policy: Final[Policy] = Policy(attribute_predicate=lambda _tag, name, _value: name != "title")
    assert sanitize('<a title="first" href="https://example.com">x</a>', policy) == (
        '<a href="https://example.com">x</a>'
    )


def test_predicate_reads_original_attributes_once_in_source_order() -> None:
    seen: Final[list[tuple[str, str, str]]] = []

    def predicate(tag: str, name: str, value: str) -> bool:
        seen.append((tag, name, value))
        return True

    sanitize(
        '<a title="first" href="javascript:bad()" onclick="bad()" style="color: red; position: fixed" data-extra>x</a>',
        Policy(attributes={"a": frozenset({"*"})}, attribute_predicate=predicate),
    )
    assert seen == [
        ("a", "title", "first"),
        ("a", "href", "javascript:bad()"),
        ("a", "onclick", "bad()"),
        ("a", "style", "color: red; position: fixed"),
        ("a", "data-extra", ""),
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("&amp;", '<a data-key="&amp;">x</a>', id="truthy"),
        pytest.param("", "<a>x</a>", id="falsey"),
    ],
)
def test_c_predicate_uses_attribute_truth(value: str, expected: str) -> None:
    policy: Final[Policy] = Policy(attributes={"a": frozenset({"data-key"})}, attribute_predicate=getattr)
    assert sanitize(f'<a data-key="{value}">x</a>', policy) == expected


@pytest.mark.parametrize(
    "attribute",
    [
        pytest.param('href="javascript:bad()"', id="url"),
        pytest.param('onclick="bad()"', id="event"),
        pytest.param('style="position: fixed"', id="style"),
        pytest.param('data-extra="x"', id="unlisted"),
    ],
)
def test_predicate_cannot_bypass_safety_or_allowlists(attribute: str) -> None:
    policy: Final[Policy] = Policy(
        attributes={"a": frozenset({"href", "onclick", "style"})}, attribute_predicate=lambda *_: True
    )
    assert sanitize(f"<a {attribute}>x</a>", policy) == "<a>x</a>"


@pytest.mark.parametrize("attribute", [pytest.param("title", id="safe"), pytest.param("onclick", id="unsafe")])
def test_predicate_exception_propagates(attribute: str) -> None:
    def predicate(_tag: str, name: str, _value: str) -> bool:
        raise ValueError(name)

    with pytest.raises(ValueError, match=attribute):
        sanitize(f'<a {attribute}="bad()">x</a>', Policy(attribute_predicate=predicate))


def test_predicate_truth_exception_propagates() -> None:
    verdict: Final[weakref.ProxyType[set[Never]]] = weakref.proxy(set())
    gc.collect()
    with pytest.raises(ReferenceError, match="no longer exists"):
        sanitize('<a title="x">x</a>', Policy(attribute_predicate=lambda *_: cast("bool", verdict)))


def test_predicate_keeps_the_attribute_for_the_rewrite_filter() -> None:
    seen: Final[list[str]] = []

    def rewrite(_tag: str, name: str, value: str) -> str:
        seen.append(name)
        return value

    assert (
        sanitize('<a title="x">x</a>', Policy(attribute_predicate=lambda *_: True, attribute_filter=rewrite)),
        seen,
    ) == ('<a title="x">x</a>', ["title"])


def test_predicate_rejects_the_attribute_before_the_rewrite_filter() -> None:
    seen: Final[list[str]] = []
    policy: Final[Policy] = Policy(
        attribute_predicate=lambda *_: False, attribute_filter=lambda _tag, name, value: seen.append(name) or value
    )
    assert (sanitize('<a title="x">x</a>', policy), seen) == ("<a>x</a>", [])


def test_rewrite_filter_still_receives_scrubbed_values() -> None:
    seen: Final[list[tuple[str, str]]] = []

    def predicate(_tag: str, _name: str, value: str) -> bool:
        seen.append(("predicate", value))
        return True

    def rewrite(_tag: str, _name: str, value: str) -> str:
        seen.append(("filter", value))
        return value

    sanitize(
        '<a style="color: red; position: fixed">x</a>',
        Policy(attributes={"a": frozenset({"style"})}, attribute_predicate=predicate, attribute_filter=rewrite),
    )
    assert seen == [("predicate", "color: red; position: fixed"), ("filter", "color: red")]


def test_predicate_does_not_bypass_rewritten_value_safety() -> None:
    assert (
        sanitize(
            '<a href="https://example.com">x</a>',
            Policy(attribute_predicate=lambda *_: True, attribute_filter=lambda *_: "javascript:bad()"),
        )
        == "<a>x</a>"
    )


def test_predicate_rejections_are_reported() -> None:
    assert sanitize_report(
        '<a title="x" href="https://example.com">x</a>', Policy(attribute_predicate=lambda *_: False)
    ) == (
        "<a>x</a>",
        [Removed("a", "title"), Removed("a", "href")],
    )


@pytest.mark.parametrize("count", [pytest.param(31, id="small"), pytest.param(64, id="compacted")])
def test_predicate_keeps_order_across_attribute_compaction(count: int) -> None:
    seen: Final[list[str]] = []

    def predicate(_tag: str, name: str, _value: str) -> bool:
        seen.append(name)
        return name != "onclick"

    source: Final[str] = " ".join(f'data-{index}="{index}"' for index in range(count))
    policy: Final[Policy] = Policy(attributes={"a": frozenset({"*"})}, attribute_predicate=predicate)
    assert (sanitize(f'<a onclick="bad()" {source}>x</a>', policy), seen) == (
        f"<a {source}>x</a>",
        ["onclick", *(f"data-{index}" for index in range(count))],
    )


def test_predicate_does_not_filter_forced_attributes() -> None:
    assert (
        sanitize(
            '<a title="source">x</a>',
            Policy(attribute_predicate=lambda *_: False, set_attributes={"a": {"title": "forced"}}),
        )
        == '<a title="forced">x</a>'
    )


def test_predicate_filters_transform_attributes() -> None:
    assert (
        sanitize(
            "<span>x</span>",
            Policy(transform_tags={"span": Transform("a", {"title": "added"})}, attribute_predicate=lambda *_: False),
        )
        == "<a>x</a>"
    )


def test_predicate_source_mutations_do_not_change_the_copy() -> None:
    source: Final[Element] = parse_fragment('<a title="first" href="https://example.com">x</a>')
    destination: Final[Element] = Element("div")

    def predicate(_tag: str, _name: str, _value: str) -> bool:
        source.clear()
        destination.append(source)
        return True

    assert sanitize_node(source, Policy(attribute_predicate=predicate)).inner_html == (
        '<a title="first" href="https://example.com">x</a>'
    )


def test_predicate_rejections_do_not_change_reconstructed_elements() -> None:
    seen: Final[list[tuple[str, str]]] = []

    def predicate(_tag: str, name: str, value: str) -> bool:
        seen.append((name, value))
        return len(seen) > 1

    policy: Final[Policy] = Policy(
        tags=frozenset({"p", "b"}), attributes={"b": frozenset({"*"})}, attribute_predicate=predicate
    )
    assert (sanitize('<p><b title="x" lang="en">one</p>two', policy), seen) == (
        '<p><b lang="en">one</b></p><b title="x" lang="en">two</b>',
        [("title", "x"), ("lang", "en"), ("title", "x"), ("lang", "en")],
    )


@pytest.mark.parametrize(
    "attribute", [pytest.param("size", id="size"), pytest.param("face", id="face"), pytest.param("color", id="color")]
)
def test_forced_font_attribute_does_not_end_foreign_content(attribute: str) -> None:
    policy = Policy(tags=frozenset({"math", "font"}), set_attributes={"font": {attribute: "2"}})
    result = sanitize("<math><font>x</font></math>", policy)
    assert "<font" not in result
    assert parse_fragment(result).inner_html == result


def test_foreign_font_without_presentation_attributes_stays_in_math() -> None:
    source = "<math><font>x</font></math>"
    assert sanitize(source, Policy(tags=frozenset({"math", "font"}))) == source


def test_renamed_foreign_element_cannot_break_out() -> None:
    root = parse_fragment("<svg><g>x</g></svg>")
    root.select("g")[0].tag = "div"
    result = sanitize(root, Policy(tags=frozenset({"svg", "div"})))
    assert "<div>" not in result
    assert parse_fragment(result).inner_html == result


def test_unwrapped_font_cannot_move_svg_out_of_mathml() -> None:
    body = parse(
        "<math><annotation-xml><font><svg><mi><style>p{}<p><i id=x></i>{}</style></mi></svg></font></annotation-xml>"
        "</math>"
    ).find("body")
    assert body is not None
    body.strip_tags("font")
    result = sanitize(body, Policy(tags=DEFAULT_TAGS | {"math", "annotation-xml", "mi", "svg", "style"}))
    assert parse_fragment(result).find("i") is None
    assert parse_fragment(result).inner_html == result
