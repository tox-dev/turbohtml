from __future__ import annotations

import codecs
import io
import re
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # the test runs a fixed command in a subprocess
import sys
import textwrap
from dataclasses import dataclass
from functools import partial
from html.entities import codepoint2name
from itertools import combinations_with_replacement, product, starmap
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NoReturn, Protocol, cast
from xml.etree import (  # ruff:ignore[suspicious-xml-etree-import]  # parsing turbohtml's own output, not untrusted input
    ElementTree as ET,
)

import pytest

import turbohtml.detect  # ruff:ignore[unused-import]  # importing registers the whatwg-* codecs the sampled round trip decodes through
from turbohtml import (
    Canonical,
    CData,
    Comment,
    Document,
    Element,
    Formatter,
    Html,
    Indent,
    Markdown,
    Minify,
    Node,
    PlainText,
    ProcessingInstruction,
    Range,
    ShadowRoot,
    Text,
    parse,
    parse_fragment,
    parse_xml,
)
from turbohtml.build import ElementMaker
from turbohtml.etree import ElementView, fragment_fromstring, tostring

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from work_steps import WorkSteps
    from wpt_tree_corpus import WptHtmlTreeCorpus

    _CodecSearch = Callable[[str], codecs.CodecInfo | None]

_PRETTY: Final[Html] = Html(layout=Indent())
_XHTML: Final[str] = ' xmlns="http://www.w3.org/1999/xhtml"'
_XHTML_CLARK: Final[str] = "{http://www.w3.org/1999/xhtml}"
_XML_E: Final[ElementMaker] = ElementMaker(xml=True)


@pytest.mark.parametrize(
    ("html", "selector", "expected"),
    [
        pytest.param("<p>a<b>b</b>c</p>", "p", "<p>a<b>b</b>c</p>", id="inline-in-paragraph"),
        pytest.param(
            "<div><span>a</span><span>b</span></div>", "div", "<div><span>a</span><span>b</span></div>", id="spans"
        ),
        pytest.param('<p><a href="x">link</a>, more</p>', "p", '<p><a href="x">link</a>, more</p>', id="anchor"),
        pytest.param(
            "<table><tr><td>a</td><td>b <i>c</i></td></tr></table>",
            "tr",
            "<tr>\n  <td>a</td>\n  <td>b <i>c</i></td>\n</tr>",
            id="table-cells",
        ),
        pytest.param(
            "<math><mi>x</mi><mo>+</mo></math>", "math", "<math>\n  <mi>x</mi>\n  <mo>+</mo>\n</math>", id="mathml"
        ),
        pytest.param(
            "<div>text<div>block</div>tail</div>",
            "div",
            "<div>\n  text\n  <div>block</div>\n  tail\n</div>",
            id="runs-between-blocks",
        ),
        pytest.param(
            "<div> a <b>b</b> <p>x</p> c </div>",
            "div",
            "<div>\n  a <b>b</b>\n  <p>x</p>\n  c\n</div>",
            id="run-edges-trimmed",
        ),
        pytest.param(
            "<div>\n  <p>x</p>\n  <p>y</p>\n</div>",
            "div",
            "<div>\n  <p>x</p>\n  <p>y</p>\n</div>",
            id="whitespace-between-blocks-dropped",
        ),
        pytest.param("<div> </div>", "div", "<div></div>", id="whitespace-only-block"),
        pytest.param("<div><!--c--><p>x</p></div>", "div", "<div>\n  <!--c-->\n  <p>x</p>\n</div>", id="comment-run"),
        pytest.param(
            "<svg><text><tspan>a</tspan><tspan>b</tspan></text></svg>",
            "svg",
            "<svg>\n  <text><tspan>a</tspan><tspan>b</tspan></text>\n</svg>",
            id="svg-text-verbatim",
        ),
        pytest.param("<svg>\n<g></g></svg>", "svg", "<svg>\n<g></g></svg>", id="foreign-with-text-verbatim"),
        pytest.param("<div><pre> a </pre></div>", "div", "<div>\n  <pre> a </pre>\n</div>", id="pre-verbatim"),
        pytest.param(
            "<div><listing><p>x</p></listing></div>",
            "div",
            "<div>\n  <listing><p>x</p></listing>\n</div>",
            id="listing-verbatim",
        ),
        pytest.param("<div><xmp> a </xmp></div>", "div", "<div>\n  <xmp> a </xmp>\n</div>", id="raw-block-verbatim"),
        pytest.param("<span><div>x</div></span>", "span", "<span><div>x</div></span>", id="inline-holding-block"),
    ],
)
def test_indent_layout(html: str, selector: str, expected: str) -> None:
    assert _pretty(html, selector) == expected


def _pretty(html: str, selector: str) -> str:
    node = parse(html).select_one(selector)
    assert node is not None
    return node.serialize(_PRETTY)


@pytest.mark.parametrize(
    ("html", "selector"),
    [
        pytest.param("<p>a<b>b</b>c</p>", "p", id="bold"),
        pytest.param("<p>x<span>y</span>z</p>", "p", id="span"),
        pytest.param('<p><a href="x">link</a>, more</p>', "p", id="anchor"),
        pytest.param("<p>1<math><mi>x</mi></math>2</p>", "p", id="inline-math"),
    ],
)
def test_indent_keeps_inline_text(html: str, selector: str) -> None:
    reparsed: Final[list[Element]] = parse(_pretty(html, selector)).select(selector)
    assert [node.text for node in reparsed] == [node.text for node in parse(html).select(selector)]


def test_indent_document() -> None:
    source: Final[str] = "<!DOCTYPE html><title>t</title><h1>T</h1><p>a <b>b</b></p><script>x</script>"
    assert parse(source).serialize(_PRETTY) == (
        "<!DOCTYPE html>\n<html>\n  <head>\n    <title>t</title>\n  </head>\n  <body>\n    <h1>T</h1>\n"
        "    <p>a <b>b</b></p>\n    <script>x</script>\n  </body>\n</html>"
    )


def test_indent_body_with_only_inline_content() -> None:
    assert (
        parse("text <b>only</b>").serialize(_PRETTY)
        == "<html>\n  <head></head>\n  <body>text <b>only</b></body>\n</html>"
    )


def test_indent_reindent_is_fixpoint(wpt_html_tree_corpus: WptHtmlTreeCorpus) -> None:
    # only markup the compact serializer round-trips can be asked to reindent stably
    unstable: Final[list[str]] = [
        case["data"]
        for case in wpt_html_tree_corpus["cases"]
        if _compact_roundtrips(case["data"]) and not _pretty_is_fixpoint(case["data"])
    ]
    assert unstable == []


def _compact_roundtrips(source: str) -> bool:
    compact = parse(source).serialize()
    return parse(compact).serialize() == compact


def _pretty_is_fixpoint(source: str) -> bool:
    pretty = parse(source).serialize(_PRETTY)
    return parse(pretty).serialize(_PRETTY) == pretty


def test_indent_drops_empty_and_blank_text_nodes() -> None:
    root: Final[Element] = Element(
        "div", children=[Text(""), Element("p", children=[Text("x")]), Text(""), Text(" \n")]
    )
    assert root.serialize(_PRETTY) == "<div>\n  <p>x</p>\n</div>"


def test_indent_keeps_blank_text_inside_a_run() -> None:
    root: Final[Element] = Element(
        "p", children=[Element("b", children=[Text("a")]), Text(""), Text(" "), Element("i")]
    )
    assert root.serialize(_PRETTY) == "<p><b>a</b> <i></i></p>"


def test_indent_comment_in_document() -> None:
    assert parse("<!--a--><p>x</p>").serialize(_PRETTY).splitlines()[0] == "<!--a-->"


def test_indent_text_root() -> None:
    assert Text(" a ").serialize(_PRETTY) == " a "


def test_indent_shadow_root() -> None:
    shadow: Final[ShadowRoot] = Element("div").attach_shadow()
    shadow.set_inner_html(" a <p>x</p><b>y</b> ")
    assert shadow.serialize(_PRETTY) == "a\n<p>x</p>\n<b>y</b>"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "<x-card>one</x-card><x-card>two</x-card>",
            "<x-card>one</x-card>\n<x-card>two</x-card>",
            id="block-siblings",
        ),
        pytest.param("one<x-inline>two</x-inline>three", "one<x-inline>two</x-inline>three", id="mixed-content"),
    ],
)
def test_indent_default_block_in_a_shadow_root(source: str, expected: str) -> None:
    shadow = Element("div").attach_shadow()
    shadow.set_inner_html(source)
    assert shadow.serialize(Html(layout=Indent(default_block=True))) == expected


def test_indent_inline_inner_root_is_verbatim() -> None:
    root: Final[Node] = parse_fragment("<span> a <b>b</b> </span>").children[0]
    assert root.serialize(_PRETTY, inner=True) == " a <b>b</b> "


def test_indent_xml_syntax_empties_blank_block() -> None:
    root: Final[Node] = parse_fragment("<div> </div>").children[0]
    assert root.serialize(Html(xml=True, layout=Indent())) == '<div xmlns="http://www.w3.org/1999/xhtml"/>'


def test_indent_xml_syntax_trims_run_text() -> None:
    root: Final[Node] = parse_fragment("<div> a&lt; <p>x</p></div>").children[0]
    assert root.serialize(Html(xml=True, layout=Indent())) == (
        '<div xmlns="http://www.w3.org/1999/xhtml">\n  a&lt;\n  <p>x</p>\n</div>'
    )


def test_indent_xml_tree() -> None:
    document: Final[Document] = parse_xml("<root><a>x</a><b><c/></b></root>")
    assert document.serialize(Html(xml=True, layout=Indent())) == "<root>\n  <a>x</a>\n  <b>\n    <c/>\n  </b>\n</root>"


def test_indent_xml_tree_is_fixpoint() -> None:
    options: Final[Html] = Html(xml=True, layout=Indent())
    pretty: Final[str] = parse_xml("<root><a>x</a><b><c/></b></root>").serialize(options)
    assert parse_xml(pretty).serialize(options) == pretty


def test_indent_meta_charset_skips_foreign_root() -> None:
    root: Final[Element | None] = parse("<svg><g></g></svg>").select_one("svg")
    assert root is not None
    assert root.serialize(Html(layout=Indent(), meta_charset=True)) == "<svg>\n  <g></g>\n</svg>"


@pytest.mark.parametrize(
    ("html", "selector", "expected"),
    [
        pytest.param("<p>x</p>", "p", "<p>x</p>", id="element"),
        pytest.param("<p class='a b'>x</p>", "p", '<p class="a b">x</p>', id="attribute-quoting"),
        pytest.param("<input disabled>", "input", '<input disabled="">', id="void-no-end-tag"),
        pytest.param("<br>", "br", "<br>", id="void-br"),
        pytest.param("<frameset><frame>", "frameset", "<frameset><frame></frameset>", id="void-frame"),
        pytest.param("<p>a<b>c</b>d</p>", "p", "<p>a<b>c</b>d</p>", id="nested"),
        pytest.param("<style>a > b { x }</style>", "style", "<style>a > b { x }</style>", id="rawtext-style"),
        pytest.param("<script>1 < 2 && 3</script>", "script", "<script>1 < 2 && 3</script>", id="rawtext-script"),
        pytest.param("<xmp><b></xmp>", "xmp", "<xmp><b></xmp>", id="rawtext-xmp"),
        pytest.param("<plaintext>a & <b>", "plaintext", "<plaintext>a & <b></plaintext>", id="rawtext-plaintext"),
        pytest.param(
            "<body><noscript>a&lt;b</noscript>", "noscript", "<noscript>a&lt;b</noscript>", id="noscript-escaped"
        ),
        pytest.param("<svg><circle r=5></circle></svg>", "svg", '<svg><circle r="5"></circle></svg>', id="foreign-svg"),
        pytest.param("<svg><title>a&b</title></svg>", "svg", "<svg><title>a&amp;b</title></svg>", id="foreign-text"),
    ],
)
def test_html_serialization(find: Callable[[str, str], Element], html: str, selector: str, expected: str) -> None:
    assert find(html, selector).html == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a&lt;b&gt;c", "a&lt;b&gt;c", id="angle-brackets"),
        pytest.param("a&amp;b", "a&amp;b", id="ampersand"),
        pytest.param("a&nbsp;b", "a&nbsp;b", id="nbsp"),
        pytest.param("a&#13;b", "a&#13;b", id="carriage-return"),
    ],
)
def test_text_is_escaped_in_html(find: Callable[[str, str], Element], source: str, expected: str) -> None:
    assert find(f"<p>{source}</p>", "p").html == f"<p>{expected}</p>"


@pytest.mark.parametrize("length", range(1, 18))
@pytest.mark.parametrize(
    ("char", "formatter", "escaped"),
    [
        pytest.param("&", Formatter.WHATWG, "&amp;", id="amp"),
        pytest.param("<", Formatter.WHATWG, "&lt;", id="lt"),
        pytest.param(">", Formatter.WHATWG, "&gt;", id="gt"),
        pytest.param('"', Formatter.WHATWG, '"', id="quot"),
        pytest.param("\r", Formatter.WHATWG, "&#13;", id="cr"),
        pytest.param("\r", Formatter.MINIMAL, "&#13;", id="cr-minimal"),
        pytest.param("\xa0", Formatter.WHATWG, "&nbsp;", id="nbsp"),
        pytest.param("\xa0", Formatter.MINIMAL, "\xa0", id="nbsp-minimal"),
    ],
)
def test_special_escaped_at_every_offset(char: str, formatter: Formatter, escaped: str, length: int) -> None:
    # the clean-run scan takes a different path for runs under four, four to seven, and eight or more code points
    filler = "a1é\U0001f600"
    for first, second in combinations_with_replacement(range(length), 2):
        value = "".join(char if index in {first, second} else filler[index % 4] for index in range(length))
        element = Element("p")
        element.attrs["title"] = value
        element.append(Text(value))
        text = "".join(escaped if character == char else character for character in value)
        attribute = text.replace('"', "&quot;")
        assert element.serialize(Html(formatter=formatter)) == f'<p title="{attribute}">{text}</p>'


@pytest.mark.parametrize(
    ("markup", "expected_value"),
    [
        pytest.param('"a&b"', "&amp;", id="amp-in-value"),
        pytest.param('"a\u00a0b"', "&nbsp;", id="nbsp-in-value"),
        pytest.param("'say \"hi\"'", "&quot;", id="quote-in-value"),
    ],
)
def test_attribute_values_are_escaped(find: Callable[[str, str], Element], markup: str, expected_value: str) -> None:
    assert expected_value in find(f"<p title={markup}>x</p>", "p").html


def test_document_html_round_trips() -> None:
    source = "<!DOCTYPE html><html><head></head><body><p>hi</p></body></html>"
    assert parse(source).html == source


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<!DOCTYPE o SYSTEM "s"><r>', id="doctype-system-id"),
        pytest.param('<!DOCTYPE o PUBLIC "p" "s"><r>', id="doctype-public-id"),
        pytest.param('<!DOCTYPE o PUBLIC "p"><r>', id="doctype-public-id-no-system"),
        pytest.param("<!DOCTYPE o SYSTEM 'a\"b'><r>", id="doctype-system-id-with-quote"),
        pytest.param("<!DOCTYPE café><r>", id="doctype-non-ascii-name"),
        pytest.param('<!DOCTYPE o SYSTEM "a\x01b"><r>', id="doctype-system-id-control"),
        pytest.param('<!DOCTYPE o SYSTEM "a\uffffb"><r>', id="doctype-system-id-noncharacter"),
        pytest.param("<!DOCTYPE><p>", id="doctype-empty-name"),
        pytest.param("<!DOCTYPE 1><p>", id="doctype-invalid-name"),
        pytest.param("<div><template></template></div>", id="empty-template"),
        pytest.param("<div><template><b>x</b></template></div>", id="non-empty-template"),
        pytest.param("<div>\x08</div>", id="only-invalid-text"),
        pytest.param("<svg xlink:href=a>", id="injected-namespace-declarations"),
        pytest.param("<svg><xlink:m>", id="xlink-prefixed-svg-element"),
        pytest.param("<math><xlink:i>", id="xlink-prefixed-mathml-element"),
    ],
)
def test_xml_serialization_re_reads_unchanged(source: str) -> None:
    once = parse(source).serialize(Html(xml=True))
    assert parse_xml(once).serialize(Html(xml=True)) == once


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param('<!DOCTYPE o SYSTEM "s"><r>', '<!DOCTYPE o SYSTEM "s">', id="system"),
        pytest.param('<!DOCTYPE o PUBLIC "wxyzYZ" "s"><r>', '<!DOCTYPE o PUBLIC "wxyzYZ" "s">', id="public"),
    ],
)
def test_xml_serialization_keeps_doctype_external_ids(source: str, expected: str) -> None:
    assert parse(source).serialize(Html(xml=True)).startswith(expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param('<!DOCTYPE o PUBLIC "a<" "x&"><r>', '<!DOCTYPE o SYSTEM "x&">', id="less-than"),
        pytest.param('<!DOCTYPE o PUBLIC "a<" ""><r>', '<!DOCTYPE o SYSTEM "">', id="empty-system"),
        pytest.param('<!DOCTYPE o PUBLIC "a&"><r>', "<!DOCTYPE o>", id="ampersand-without-system"),
        pytest.param('<!DOCTYPE o PUBLIC "café" "s"><r>', '<!DOCTYPE o SYSTEM "s">', id="non-ascii"),
    ],
)
def test_xml_serialization_omits_invalid_public_id(source: str, expected: str) -> None:
    serialized: Final[str] = parse(source).serialize(Html(xml=True))
    assert parse_xml(serialized).serialize(Html(xml=True)) == f"{expected}<html{_XHTML}><head/><body><r/></body></html>"


@pytest.mark.parametrize("invalid", [pytest.param("\x01", id="control"), pytest.param("\uffff", id="noncharacter")])
def test_xml_serialization_drops_invalid_system_id_characters(invalid: str) -> None:
    assert (
        parse(f'<!DOCTYPE o SYSTEM "a{invalid}b"><r>').serialize(Html(xml=True)).startswith('<!DOCTYPE o SYSTEM "ab">')
    )


def test_xml_serialization_drops_a_doctype_without_an_xml_name() -> None:
    assert "DOCTYPE" not in parse("<!DOCTYPE><p>").serialize(Html(xml=True))


def test_xml_serialization_self_closes_an_empty_template() -> None:
    assert "<template/>" in parse("<div><template></template></div>").serialize(Html(xml=True))


def test_document_text_skips_comments_and_doctype() -> None:
    doc = parse("<!-- c --><!DOCTYPE html><html><body>hello</body></html>")
    assert doc.text == "hello"


def test_template_content_serializes_and_collects_text(find: Callable[[str, str], Element]) -> None:
    template = find("<template>inner</template>", "template")
    assert (template.html, template.text) == ("<template>inner</template>", "inner")


# the chunk stream must join back to exactly the one-shot output, for every document
# shape and every options object it supports (Minify, which needs the whole tree, is
# rejected instead and covered separately)
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "<!doctype html><html><head><title>t</title></head><body><p>a&amp;b</p></body></html>", id="document"
        ),
        pytest.param("<div id=x class='a b'><span>text</span><br><img src=y></div>", id="void-and-attrs"),
        pytest.param("<ul>\n  <li>one</li>\n  <li>two</li>\n</ul>", id="nested-whitespace"),
        pytest.param("<style>a > b { c: d }</style><script>1 < 2 && 3</script>", id="rawtext"),
        pytest.param("<pre>keep\n  this\nverbatim</pre>", id="pre-preserve"),
        pytest.param("<svg><circle r=5></circle></svg><!--note-->", id="foreign-and-comment"),
        pytest.param("plain text with a &amp; and \U0001f600 astral", id="text-only"),
        pytest.param("", id="empty"),
    ],
)
@pytest.mark.parametrize(
    "options",
    [
        pytest.param(None, id="defaults"),
        pytest.param(Html(), id="empty-config"),
        pytest.param(Html(layout=Indent(2)), id="indent"),
        pytest.param(Html(layout=Indent("\t")), id="indent-tab"),
        pytest.param(Html(sort_attributes=True), id="sort-attributes"),
        pytest.param(Html(meta_charset=True), id="meta-charset"),
        pytest.param(Html(layout=Indent(2), sort_attributes=True, meta_charset=True), id="indent-sort-meta"),
    ],
)
def test_serialize_iter_joins_to_serialize(source: str, options: Html | None) -> None:
    root = parse(source)
    assert "".join(root.serialize_iter(options)) == root.serialize(options)


def test_serialize_iter_matches_serialize_on_an_element_subtree(find: Callable[[str, str], Element]) -> None:
    node = find("<body><section><p z=1 a=2>hi</p><p>bye</p></section></body>", "section")
    assert "".join(node.serialize_iter()) == node.serialize()


def test_serialize_iter_empty_subtree_yields_no_chunks() -> None:
    # a subtree that serializes to "" finishes without ever yielding a chunk, so the
    # stream is empty rather than carrying a trailing "" (the terminal empty chunk)
    document = parse("")
    for child in list(document.children):
        child.decompose()
    assert not document.serialize()
    assert list(document.serialize_iter()) == []


@pytest.mark.parametrize("layout", [pytest.param(None, id="compact"), pytest.param(Indent(2), id="indent")])
def test_serialize_iter_bounds_each_chunk_and_joins(layout: Indent | None) -> None:
    # a document past the ~8 KiB chunk size must split into several bounded chunks
    # that still reconstruct the one-shot output exactly, under either walk
    root = parse("".join(f"<section id='s{index}'><p>row {index} &amp; more</p></section>" for index in range(400)))
    options = Html(layout=layout)
    chunks = list(root.serialize_iter(options))
    assert len(chunks) > 1
    assert max(len(chunk) for chunk in chunks[:-1]) < 32 * 1024  # a per-node boundary keeps chunks near the target
    assert "".join(chunks) == root.serialize(options)


_ITER_CHANGED: Final[str] = (
    "the tree changed while serialize_iter was streaming it; finish or discard the iterator before editing the tree"
)


def test_serialize_iter_raises_after_a_mid_stream_edit() -> None:
    # each edit detaches the resume node and a regression climbs through its NULL parent and kills the interpreter, so
    # the edits run in one child; the second next() checks that the error sticks
    iter_mutation = """
import turbohtml
from turbohtml import Html, Indent

SOURCE = "<div>" + "".join(f"<p>par{index:04d}</p>" for index in range(4000)) + "</div>"
EDITS = {
    "extract": lambda document, root, cut: cut.extract(),
    "decompose": lambda document, root, cut: cut.decompose(),
    "clear": lambda document, root, cut: root.clear(),
    "set-inner-html": lambda document, root, cut: root.set_inner_html("x"),
    "reparent-outside": lambda document, root, cut: document.select_one("body").append(cut.extract()),
    "replace-with": lambda document, root, cut: cut.replace_with(turbohtml.Element("span")),
    "set-text": lambda document, root, cut: root.set_text("x"),
}
LAYOUTS = {"compact": None, "indent": Html(layout=Indent()), "xml": Html(xml=True)}
for edit_name, edit in EDITS.items():
    for layout_name, options in LAYOUTS.items():
        document = turbohtml.parse(SOURCE)
        root = document.select_one("div")
        walk = root.serialize_iter(options)
        first = next(walk)
        edit(document, root, root.select("p")[first.count("<p>") - 1])
        for _ in range(2):
            try:
                next(walk)
            except RuntimeError as exc:
                print(edit_name, layout_name, exc)
"""
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # argv is a fixed list, so no shell is involved
        [sys.executable, "-c", iter_mutation], capture_output=True, text=True, timeout=120, check=False
    )
    iter_edits = ("extract", "decompose", "clear", "set-inner-html", "reparent-outside", "replace-with", "set-text")
    iter_layouts = ("compact", "indent", "xml")
    expected = "".join(
        f"{edit} {layout} {_ITER_CHANGED}\n" for edit, layout, _ in product(iter_edits, iter_layouts, range(2))
    )
    assert (result.returncode, result.stdout) == (0, expected), result.stderr


def test_serialize_iter_raises_when_normalize_detaches_the_cursor() -> None:
    # normalize unlinks the resume node through its own fast path, which must still count as an edit; a regression
    # serializes a detached node and kills the interpreter.
    script: Final[str] = textwrap.dedent("""
        from turbohtml import Element, Text

        root = Element("div", children=[Text("x" * 200000), Text("y"), Element("p", children=[Text("z" * 200000)])])
        walk = root.serialize_iter()
        next(walk)  # the huge first text ends the chunk; the cursor resumes on Text("y")
        root.normalize()  # merges Text("y") into the first text and unlinks it
        try:
            next(walk)
        except RuntimeError as exc:
            print(exc)
    """)
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # argv is a fixed list, so no shell is involved
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120, check=False
    )
    assert (result.returncode, result.stdout) == (0, f"{_ITER_CHANGED}\n"), result.stderr


@pytest.mark.parametrize(
    "moved",
    [
        pytest.param(lambda _: 0, id="emitted-paragraph"),
        pytest.param(lambda first: first.count("<p>") - 1, id="resume-paragraph"),
    ],
)
def test_serialize_iter_raises_after_a_move_within_the_subtree(moved: Callable[[str], int]) -> None:
    root = parse(f"<div>{''.join(f'<p>par{index:04d}</p>' for index in range(4000))}</div>").select_one("div")
    assert root is not None
    walk = root.serialize_iter()
    root.append(root.select("p")[moved(next(walk))])
    with pytest.raises(RuntimeError, match=f"^{re.escape(_ITER_CHANGED)}$"):
        next(walk)


def test_serialize_iter_emits_a_huge_text_node_as_one_chunk(find: Callable[[str, str], Element]) -> None:
    # a single text node larger than the chunk target cannot be split mid-node, so it
    # rides in one oversized chunk rather than being dropped or truncated
    body = find(f"<body>{'x' * 50000}</body>", "body")
    chunks = list(body.serialize_iter())
    assert "".join(chunks) == body.serialize()


def test_serialize_iter_streams_to_a_file_like_sink() -> None:
    root = parse("<html><body><p>chunked</p><ul><li>a</li><li>b</li></ul></body></html>")
    sink = io.StringIO()
    for chunk in root.serialize_iter():
        sink.write(chunk)
    assert sink.getvalue() == root.serialize()


def test_serialize_iter_rejects_extra_positional() -> None:
    with pytest.raises(TypeError):
        parse("<p>x</p>").serialize_iter(Html(), Html())  # ty: ignore[too-many-positional-arguments]  # a second arg is rejected


def test_serialize_iter_rejects_a_minify_layout() -> None:
    with pytest.raises(ValueError, match="cannot stream a Minify layout"):
        list(parse("<p>x</p>").serialize_iter(Html(layout=Minify())))


def test_serialize_iter_rejects_a_non_layout() -> None:
    with pytest.raises(TypeError, match="layout must be an Indent"):
        parse("<p>x</p>").serialize_iter(Html(layout=True))  # ty: ignore[invalid-argument-type]  # non-layout rejected


def test_serialize_iter_rejects_a_non_formatter() -> None:
    with pytest.raises(TypeError, match="formatter must be a Formatter"):
        parse("<p>x</p>").serialize_iter(Html(formatter=object()))  # ty: ignore[invalid-argument-type]  # non-formatter rejected


def test_serialize_iter_rejects_another_renderers_config() -> None:
    with pytest.raises(TypeError, match="options must be a Html, not Markdown"):
        parse("<p>x</p>").serialize_iter(Markdown())  # ty: ignore[invalid-argument-type]  # the wrong config class is rejected


def test_serialize_iter_propagates_a_raising_truthiness() -> None:
    # the Html bool fields are read with PyObject_IsTrue, so a value whose __bool__
    # raises surfaces the error instead of being silently coerced
    class _Boom:
        def __bool__(self) -> bool:
            msg = "boom"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        parse("<p>x</p>").serialize_iter(Html(sort_attributes=_Boom()))  # ty: ignore[invalid-argument-type]  # a raising __bool__ on purpose


@pytest.mark.parametrize("layout", [pytest.param(None, id="compact"), pytest.param(Indent(2), id="indent")])
def test_serialize_iter_joins_to_serialize_over_corpus(
    wpt_html_tree_corpus: WptHtmlTreeCorpus, layout: Indent | None
) -> None:
    options = Html(layout=layout)
    mismatches = [
        f"{case['file']}: {data!r}"
        for case in wpt_html_tree_corpus["cases"]
        if case["context"] is None and case["scripting"] is not True
        for data in [case["data"]]
        if "".join((root := parse(data)).serialize_iter(options)) != root.serialize(options)
    ]
    assert not mismatches, f"{len(mismatches)} chunked outputs differ\n\n" + "\n\n".join(mismatches[:5])


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<!---->", "<!----><html><head></head><body></body></html>", id="empty-comment"),
        pytest.param(
            "<img sc<a.png alt=pic><br><hr><input>\n<!--",
            '<html><head></head><body><img sc<a.png="" alt="pic"><br><hr><input>\n<!----></body></html>',
            id="fuzz-empty-run",
        ),
    ],
)
def test_serialize_empty_run(html: str, expected: str) -> None:
    # An empty comment (or an unclosed <!-- the parser closes) serializes a zero-length run whose text pointer is
    # NULL; the run must be skipped rather than handed to memcpy, whose source is declared non-null even for length 0.
    assert parse(html).serialize() == expected


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="empty"),
        pytest.param('a<&>"', id="escaping"),
        pytest.param("\x7f\u0080\u07ff", id="two-byte-boundaries"),
        pytest.param("\u0800\ud7ff\ue000\uffff", id="three-byte-boundaries"),
        pytest.param("\U00010000\U0010ffff", id="four-byte-boundaries"),
    ],
)
@pytest.mark.parametrize("encoding", ["utf-8", "UTF8", "utf-16-le"])
@pytest.mark.parametrize(
    "options",
    [
        pytest.param(Html(), id="compact"),
        pytest.param(Html(layout=Indent("é😀")), id="indent"),
        pytest.param(Html(layout=Minify()), id="minify"),
        pytest.param(Html(xml=True), id="xml"),
    ],
)
@pytest.mark.parametrize("inner", [pytest.param(False, id="outer"), pytest.param(True, id="inner")])
def test_encode_unicode(text: str, encoding: str, options: Html, *, inner: bool) -> None:
    root: Final[Element] = Element("p", children=[Text(text)])
    assert root.encode(encoding, options, inner=inner) == root.serialize(options, inner=inner).encode(encoding)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("\ud800", id="lone-high"),
        pytest.param("a\udfff", id="lone-low"),
        pytest.param("é😀\ud800\udfff", id="mixed"),
    ],
)
@pytest.mark.parametrize("inner", [pytest.param(False, id="outer"), pytest.param(True, id="inner")])
def test_encode_surrogate_error(text: str, *, inner: bool) -> None:
    root: Final[Element] = Element("p", children=[Text(text)])
    with pytest.raises(UnicodeEncodeError) as expected:
        root.serialize(inner=inner).encode()
    with pytest.raises(UnicodeEncodeError) as actual:
        root.encode(inner=inner)
    assert actual.value.args == expected.value.args


class _Render(Protocol):
    def __call__(self, root: Element, options: Html, *, inner: bool) -> str: ...


_INDENT_RENDERS: Final[MappingProxyType[str, _Render]] = MappingProxyType({
    "serialize": lambda root, options, *, inner: root.serialize(options, inner=inner),
    "encode": lambda root, options, *, inner: root.encode(options=options, inner=inner).decode(),
    "stream": lambda root, options, *, inner: "".join(root.serialize_iter(options, inner=inner)),
})


@pytest.mark.parametrize(
    ("layout", "expected"),
    [
        pytest.param(
            Indent(),
            "<div>\n  <x-panel><p>first</p></x-panel>\n  <section>\n    <p>second</p>\n  </section>\n</div>",
            id="default",
        ),
        pytest.param(
            Indent(default_block=True),
            """\
<div>
  <x-panel>
    <p>first</p>
  </x-panel>
  <section>
    <p>second</p>
  </section>
</div>""",
            id="infer-custom-blocks",
        ),
        pytest.param(
            Indent(block_tags={"X-PANEL"}, inline_tags={"SECTION"}),
            """\
<div>
  <x-panel>
    <p>first</p>
  </x-panel>
  <section><p>second</p></section>
</div>""",
            id="override-default",
        ),
        pytest.param(
            Indent(default_block=True, inline_tags={"x-panel"}),
            """\
<div>
  <x-panel><p>first</p></x-panel>
  <section>
    <p>second</p>
  </section>
</div>""",
            id="override-inferred",
        ),
    ],
)
@pytest.mark.parametrize("method", list(_INDENT_RENDERS))
def test_indent_tag_layout(layout: Indent, expected: str, method: str) -> None:
    source = "<x-panel><p>first</p></x-panel><section><p>second</p></section>"
    assert _INDENT_RENDERS[method](parse_fragment(source), Html(layout=layout), inner=False) == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("one<x-inline> two </x-inline>three", id="prose"),
        pytest.param("<span>one</span><x-inline>two</x-inline>", id="inline-sibling"),
        pytest.param("<svg><text>one</text></svg><x-inline>two</x-inline>", id="foreign-sibling"),
        pytest.param("<p>one <x-inline> two </x-inline> three</p>", id="nested-prose"),
        pytest.param("<x-inline>one</x-inline> <span>two</span>", id="blank-sibling-between-inline"),
        pytest.param("<!--note--><x-inline>one</x-inline><span>two</span>", id="comment-before-inline"),
    ],
)
def test_indent_default_block_keeps_mixed_content(source: str) -> None:
    options = Html(layout=Indent(default_block=True))
    assert parse_fragment(source).serialize(options, inner=True) == source


@pytest.mark.parametrize("method", list(_INDENT_RENDERS))
def test_indent_formats_blocks_beside_an_inline_run(method: str) -> None:
    source = (
        "<p>Intro</p>one<x-inline>two</x-inline><x-inline>three</x-inline>"
        "<section><p>later</p></section><x-card><p>Final</p></x-card>"
    )
    expected = """\
<p>Intro</p>
one<x-inline>two</x-inline><x-inline>three</x-inline>
<section>
  <p>later</p>
</section>
<x-card>
  <p>Final</p>
</x-card>"""
    assert _INDENT_RENDERS[method](parse_fragment(source), Html(layout=Indent(default_block=True)), inner=True) == (
        expected
    )


def test_indent_stream_keeps_inferred_blocks_across_chunks() -> None:
    line = f"<x-card>{'a' * 1024}</x-card>"
    source = f"{line * 25}<div></div><x-inline>b</x-inline><span>c</span>"
    expected = "\n".join([*[line] * 25, "<div></div>", "<x-inline>b</x-inline><span>c</span>"])
    options = Html(layout=Indent(default_block=True))
    assert "".join(parse_fragment(source).serialize_iter(options, inner=True)) == expected


def test_indent_can_format_nested_inferred_blocks() -> None:
    root = parse_fragment(f"{'<x-panel>' * 12}text{'</x-panel>' * 12}")
    options = Html(layout=Indent(default_block=True))
    expected = [
        *(f"{'  ' * level}<x-panel>" for level in range(11)),
        f"{'  ' * 11}<x-panel>text</x-panel>",
        *(f"{'  ' * level}</x-panel>" for level in reversed(range(11))),
    ]
    assert root.serialize(options, inner=True).splitlines() == expected


def test_indent_accepts_inline_overrides_in_head() -> None:
    document = parse("<title>site</title><meta name=one><meta name=two>")
    options = Html(layout=Indent(inline_tags=["meta"]))
    assert document.serialize(options) == (
        '<html>\n  <head>\n    <title>site</title>\n    <meta name="one"><meta name="two">\n  </head>\n'
        "  <body></body>\n</html>"
    )


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param("<span> hi there </span> ", id="known-inline"),
        pytest.param("<svg><text>hi</text></svg>", id="foreign-inline"),
        pytest.param("<x-label>one</x-label> <x-label>two</x-label>", id="forced-inline"),
    ],
)
def test_indent_default_block_keeps_inferred_block_contents(contents: str) -> None:
    options = Html(layout=Indent(default_block=True, inline_tags=["x-label"]))
    assert parse_fragment(f"<x-card>{contents}</x-card>").serialize(options) == (
        f"<div>\n  <x-card>{contents}</x-card>\n</div>"
    )


@pytest.mark.parametrize("default_block", [pytest.param(False, id="default"), pytest.param(True, id="infer")])
def test_indent_can_force_a_known_inline_tag_to_block(*, default_block: bool) -> None:
    options = Html(layout=Indent(default_block=default_block, block_tags=("SPAN",)))
    assert parse_fragment("<span>one</span><span>two</span>").serialize(options, inner=True) == (
        "<span>one</span>\n<span>two</span>"
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "<pre> a <b>b</b> </pre><listing> c </listing>",
            "<div>\n  <pre> a <b>b</b> </pre>\n  <listing> c </listing>\n</div>",
            id="pre-and-listing",
        ),
        pytest.param(
            "<textarea> a </textarea><script> x() </script>",
            "<div>\n  <textarea> a </textarea>\n  <script> x() </script>\n</div>",
            id="textarea-and-script",
        ),
    ],
)
def test_indent_tag_layout_keeps_whitespace_sensitive_contents(source: str, expected: str) -> None:
    options = Html(layout=Indent(default_block=True, block_tags=("pre", "listing", "textarea", "script")))
    assert parse_fragment(source).serialize(options) == expected


@pytest.mark.parametrize("context", [pytest.param("pre", id="preformatted"), pytest.param("script", id="rawtext")])
def test_indent_tag_override_preserves_fragment_context_whitespace(context: str) -> None:
    root = parse_fragment("  text  ", context=context)
    options = Html(layout=Indent(block_tags=[context]))
    assert root.serialize(options) == f"<{context}>  text  </{context}>"


@pytest.mark.parametrize(
    ("source", "scripting", "expected"),
    [
        pytest.param("  text  ", True, "<noscript>  text  </noscript>", id="rawtext"),
        pytest.param("<p>part</p>", False, "<noscript>\n  <p>part</p>\n</noscript>", id="markup"),
    ],
)
def test_indent_tag_override_respects_fragment_scripting(source: str, *, scripting: bool, expected: str) -> None:
    root = parse_fragment(source, context="noscript", scripting=scripting)
    assert root.serialize(Html(layout=Indent(block_tags=["noscript"]))) == expected


def test_indent_default_block_keeps_html_fragment_structure() -> None:
    root = parse_fragment("<head></head><body><x-card>body</x-card></body>", context="html")
    assert root.serialize(Html(layout=Indent(default_block=True))) == (
        "<html>\n  <head></head>\n  <body>\n    <x-card>body</x-card>\n  </body>\n</html>"
    )


@pytest.mark.parametrize(
    ("context", "layout", "expected"),
    [
        pytest.param("span", Indent(default_block=True), "<span><p>one</p><p>two</p></span>", id="built-in-inline"),
        pytest.param(
            "section",
            Indent(inline_tags=["section"]),
            "<section><p>one</p><p>two</p></section>",
            id="overridden",
        ),
    ],
)
def test_indent_keeps_an_inline_root_compact(context: str, layout: Indent, expected: str) -> None:
    root = parse_fragment("<p>one</p><p>two</p>", context=context)
    assert root.serialize(Html(layout=layout)) == expected


def test_indent_can_replace_whitespace_between_inferred_children() -> None:
    root = parse_fragment("<x-card><!--note--><x-panel>one</x-panel> <x-panel>two</x-panel></x-card>")
    assert root.serialize(Html(layout=Indent(default_block=True)), inner=True) == (
        "<x-card>\n  <!--note-->\n  <x-panel>one</x-panel>\n  <x-panel>two</x-panel>\n</x-card>"
    )


def test_indent_default_block_respects_renamed_fragment_root() -> None:
    root = parse_fragment("  a <b>b</b>  ")
    root.tag = "pre"
    assert root.serialize(Html(layout=Indent(default_block=True))) == "<pre>  a <b>b</b>  </pre>"


@pytest.mark.parametrize("tag", [pytest.param("div", id="known-parent"), pytest.param("x-card", id="inferred-parent")])
def test_indent_default_block_keeps_cdata_beside_inline_content(tag: str) -> None:
    node = Element(tag, children=[CData("a>b"), Element("x-label", children=[Text("c")])])
    assert node.serialize(Html(layout=Indent(default_block=True))) == f"<{tag}>a&gt;b<x-label>c</x-label></{tag}>"


def test_indent_tag_layout_leaves_xml_element_layout_to_xml_rules() -> None:
    options = Html(xml=True, layout=Indent(default_block=True, inline_tags=("x-card",)))
    assert parse_xml("<x-card><p>one</p><p>two</p></x-card>").serialize(options) == (
        "<x-card>\n  <p>one</p>\n  <p>two</p>\n</x-card>"
    )


def test_indent_default_block_reindents_its_own_output() -> None:
    options = Html(layout=Indent(default_block=True))
    output = parse_fragment("<x-list><x-item>first</x-item><p>second</p></x-list>").serialize(options, inner=True)
    assert parse_fragment(output).serialize(options, inner=True) == output


@pytest.mark.parametrize(
    "unit",
    [
        pytest.param("", id="empty"),
        pytest.param(" ", id="space"),
        pytest.param("\t ", id="mixed"),
        pytest.param("é😀", id="unicode"),
        pytest.param("\t " * 1000, id="chunk-boundary"),
    ],
)
@pytest.mark.parametrize("method", list(_INDENT_RENDERS))
def test_indent_repetition_inner(unit: str, method: str) -> None:
    root: Final[Element] = parse_fragment("<section><p>x</p></section>")
    output = _INDENT_RENDERS[method](root, Html(layout=Indent(unit)), inner=True)
    assert output == f"<section>\n{unit}<p>x</p>\n</section>"


@pytest.mark.parametrize(
    "unit",
    [
        pytest.param("", id="empty"),
        pytest.param(" ", id="space"),
        pytest.param("\t ", id="mixed"),
        pytest.param("é😀", id="unicode"),
        pytest.param("\t " * 1000, id="chunk-boundary"),
    ],
)
@pytest.mark.parametrize("method", list(_INDENT_RENDERS))
def test_indent_repetition_outer(unit: str, method: str) -> None:
    root: Final[Element] = parse_fragment("<section><p>x</p></section>")
    output = _INDENT_RENDERS[method](root, Html(layout=Indent(unit)), inner=False)
    assert output == f"<div>\n{unit}<section>\n{unit * 2}<p>x</p>\n{unit}</section>\n</div>"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("<p>a<b>b</b>c</p>", "a<b>b</b>c", id="mixed"),
        pytest.param("<p></p>", "", id="empty"),
        pytest.param("<script>a < b && c</script>", "a < b && c", id="raw-text"),
        pytest.param("<pre>\n\n a</pre>", "\n a", id="leading-newline"),
        pytest.param("<template><b>x</b></template>", "<b>x</b>", id="template"),
        pytest.param("<p>a&amp;b</p>", "a&amp;b", id="escaping"),
        pytest.param("<br>", "", id="void"),
    ],
)
def test_inner_compact(source: str, expected: str) -> None:
    root: Final[Node] = parse_fragment(source).children[0]
    assert root.serialize(inner=True) == expected


_LAYOUTS: Final[list[pytest.ParameterSet]] = [
    pytest.param(None, id="none"),
    pytest.param(Indent(), id="indent"),
    pytest.param(Minify(), id="minify"),
]


@pytest.mark.parametrize("layout", _LAYOUTS)
@pytest.mark.parametrize(
    "node",
    [
        pytest.param(Text("x"), id="text"),
        pytest.param(Comment("x"), id="comment"),
        pytest.param(Element("p"), id="element"),
    ],
)
def test_inner_empty(layout: Indent | Minify | None, node: Node) -> None:
    assert not node.serialize(Html(layout=layout), inner=True)


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_inner_document(layout: Indent | Minify | None) -> None:
    root: Final[Document] = parse("<p>a</p>")
    options: Final[Html] = Html(layout=layout)
    assert root.serialize(options, inner=True) == root.serialize(options)


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("pre", id="pre"),
        pytest.param("textarea", id="textarea"),
        pytest.param("listing", id="listing"),
        pytest.param("script", id="script"),
        pytest.param("style", id="style"),
    ],
)
@pytest.mark.parametrize("layout", [pytest.param(Indent(), id="indent"), pytest.param(Minify(), id="minify")])
def test_inner_preserve(tag: str, layout: Indent | Minify) -> None:
    root: Final[Element] = Element(tag, children=[Text("  a\n b  ")])
    assert root.serialize(Html(layout=layout), inner=True) == "  a\n b  "


def test_inner_indent() -> None:
    root: Final[Node] = parse_fragment("<div><p>a</p><p>b</p></div>").children[0]
    assert root.serialize(Html(layout=Indent()), inner=True) == "<p>a</p>\n<p>b</p>"


def test_inner_minify_state() -> None:
    root: Final[Element] = Element("div", children=[Text("a "), Comment("x"), Text(" b")])
    assert root.serialize(Html(layout=Minify()), inner=True) == "a b"


def test_inner_xml() -> None:
    root: Final[Node] = parse_fragment("<p>a<br>b</p>").children[0]
    assert root.serialize(Html(xml=True), inner=True) == 'a<br xmlns="http://www.w3.org/1999/xhtml"/>b'


@pytest.mark.parametrize("layout", [pytest.param(None, id="none"), pytest.param(Indent(), id="indent")])
@pytest.mark.parametrize(
    "source",
    [
        pytest.param("<p>a<b>b</b>c</p>", id="inline-formatting"),
        pytest.param("<script>a < b</script>", id="script-text"),
        pytest.param("<pre> a\n b</pre>", id="pre-newline"),
        pytest.param("<br>", id="void-element"),
    ],
)
def test_inner_iterator(layout: Indent | None, source: str) -> None:
    root: Final[Node] = parse_fragment(source).children[0]
    options: Final[Html] = Html(layout=layout)
    assert "".join(root.serialize_iter(options, inner=True)) == root.serialize(options, inner=True)


def test_inner_iterator_chunks() -> None:
    root: Final[Node] = parse_fragment(f"<div>{'<p>abcdefgh</p>' * 3000}</div>").children[0]
    chunks: Final[tuple[str, ...]] = tuple(root.serialize_iter(inner=True))
    assert (len(chunks) > 1, "".join(chunks)) == (True, "<p>abcdefgh</p>" * 3000)


def test_inner_iterator_rejects_minify() -> None:
    with pytest.raises(ValueError, match="cannot stream"):
        Element("p").serialize_iter(Html(layout=Minify()), inner=True)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "iso-8859-1"])
def test_inner_encode(encoding: str) -> None:
    root: Final[Element] = Element("p", children=[Text("café")])
    assert root.encode(encoding, inner=True) == "café".encode(encoding)


def test_inner_encode_error() -> None:
    with pytest.raises(UnicodeEncodeError):
        Element("p", children=[Text("é")]).encode("ascii", inner=True)


def test_inner_default_unchanged() -> None:
    assert Element("p", children=[Text("x")]).serialize() == "<p>x</p>"


def test_inner_indent_nested_preserve() -> None:
    root: Final[Element] = Element("div", children=[Element("pre", children=[Element("b", children=[Text(" a ")])])])
    assert root.serialize(Html(layout=Indent()), inner=True) == "<pre><b> a </b></pre>"


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        pytest.param("serialize", (None, True), id="serialize"),
        pytest.param("serialize_iter", (None, True), id="serialize-iter"),
        pytest.param("encode", ("utf-8", None, True), id="encode"),
    ],
)
def test_inner_keyword_only(method: str, arguments: tuple[str | bool | None, ...]) -> None:
    with pytest.raises(TypeError):
        getattr(Element("p"), method)(*arguments)


@pytest.fixture
def frame_with_child() -> Element:
    frame = Element("frame")
    frame.append(Text("not emitted"))
    return frame


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_inner_frame_ignores_children(frame_with_child: Element, layout: Indent | Minify | None) -> None:
    assert not frame_with_child.serialize(Html(layout=layout), inner=True)


def test_inner_html_frame_ignores_children(frame_with_child: Element) -> None:
    assert not frame_with_child.inner_html


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<svg><frame>x</frame></svg>", id="svg"),
        pytest.param("<math><frame>x</frame></math>", id="mathml"),
    ],
)
def test_inner_html_foreign_frame_keeps_children(markup: str) -> None:
    assert _one(markup, "frame").inner_html == "x"


def _one(html: str, selector: str) -> Node:
    node = parse(html).select_one(selector)
    assert node is not None
    return node


def test_indent_title_contents_keep_surrounding_whitespace() -> None:
    options = Html(layout=Indent(block_tags=("title",)))
    assert _one("<title> one </title>", "title").serialize(options) == "<title> one </title>"


def test_indent_tag_layout_leaves_svg_element_layout_to_foreign_rules() -> None:
    options = Html(layout=Indent(default_block=True, inline_tags=("svg", "g")))
    assert _one("<svg><g><circle></circle></g></svg>", "svg").serialize(options) == (
        "<svg>\n  <g>\n    <circle></circle>\n  </g>\n</svg>"
    )


@pytest.mark.parametrize("layout", _LAYOUTS)
@pytest.mark.parametrize(
    "content",
    [
        pytest.param("", id="empty"),
        pytest.param("<title>x</title>", id="title"),
        pytest.param('<meta charset="utf-8">', id="meta"),
    ],
)
def test_inner_meta_charset(layout: Indent | Minify | None, content: str) -> None:
    root: Final[Element] = parse(f"<head>{content}</head>").find_all("head")[0]
    result: Final[str] = root.serialize(Html(layout=layout, meta_charset=True), inner=True)
    assert result.count("charset") == 1
    assert "<head>" not in result


def test_inner_xml_indent() -> None:
    root: Final[Element] = Element("p", children=[Element("br")])
    options: Final[Html] = Html(xml=True, layout=Indent())
    assert (root.serialize(options, inner=True), "".join(root.serialize_iter(options, inner=True))) == (
        f"<br{_XHTML}/>",
        f"<br{_XHTML}/>",
    )


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_inner_foreign_context(layout: Indent | Minify | None) -> None:
    root: Final[Node] = parse_fragment("<svg><g></g></svg>").children[0]
    assert root.serialize(Html(layout=layout), inner=True) == "<g></g>"


def test_inner_metadata_on_other_context() -> None:
    root: Final[Element] = Element("div", children=[Text("x")])
    assert root.serialize(Html(layout=Indent(), meta_charset=True), inner=True) == "x"


def test_inner_minify_nested_raw_text() -> None:
    root: Final[Node] = parse_fragment("<div><script>a < b</script></div>").children[0]
    assert root.serialize(Html(layout=Minify()), inner=True) == "<script>a < b</script>"


def test_inner_shadow_root() -> None:
    root: Final[Element] = Element("div")
    shadow: Final[ShadowRoot] = root.attach_shadow()
    shadow.set_inner_html("<b>  x  </b>")
    assert shadow.serialize(Html(layout=Minify()), inner=True) == "<b> x </b>"


@pytest.mark.parametrize("layout", [pytest.param(None, id="none"), pytest.param(Indent(), id="indent")])
def test_inner_raw_context_only_applies_to_direct_text(layout: Indent | None) -> None:
    root: Final[Element] = Element("script", children=[Element("b", children=[Text("<&")])])
    assert root.serialize(Html(layout=layout), inner=True) == "<b>&lt;&amp;</b>"


_XML: Final[Html] = Html(xml=True)


@pytest.mark.parametrize(
    ("markup", "selector", "expected"),
    [
        pytest.param("<div></div>", "div", '<div xmlns="http://www.w3.org/1999/xhtml"/>', id="empty-self-closes"),
        pytest.param("<br>", "br", '<br xmlns="http://www.w3.org/1999/xhtml"/>', id="void-self-closes"),
        pytest.param(
            "<input name=q value=1>",
            "input",
            '<input xmlns="http://www.w3.org/1999/xhtml" name="q" value="1"/>',
            id="void-with-attrs",
        ),
        pytest.param("<p>x</p>", "p", '<p xmlns="http://www.w3.org/1999/xhtml">x</p>', id="non-empty-keeps-end-tag"),
        pytest.param(
            "<p><b>y</b></p>", "p", '<p xmlns="http://www.w3.org/1999/xhtml"><b>y</b></p>', id="nested-children"
        ),
        pytest.param("<img src=a>", "img", '<img xmlns="http://www.w3.org/1999/xhtml" src="a"/>', id="void-img"),
    ],
)
def test_empty_elements_self_close(markup: str, selector: str, expected: str) -> None:
    assert _fragment(markup, selector).serialize(_XML) == expected


def _fragment(markup: str, selector: str) -> Element:
    node = parse(markup).select_one(selector)
    assert node is not None
    return node


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("a&b", "a&amp;b", id="ampersand"),
        pytest.param("a<b", "a&lt;b", id="less-than"),
        pytest.param("a>b", "a&gt;b", id="greater-than"),
        pytest.param("a\rb", "a&#13;b", id="carriage-return"),
        pytest.param('a"b', 'a"b', id="quote-stays-literal"),
        pytest.param("a\tb\nc", "a\tb\nc", id="tab-newline-stay-literal"),
        pytest.param("a\xa0b", "a\xa0b", id="nbsp-stays-literal"),
    ],
)
def test_text_escaping(text: str, expected: str) -> None:
    assert Element("p", children=[Text(text)]).serialize(_XML) == f"<p{_XHTML}>{expected}</p>"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("a&b", "a&amp;b", id="ampersand"),
        pytest.param("a<b", "a&lt;b", id="less-than"),
        pytest.param("a>b", "a&gt;b", id="greater-than"),
        pytest.param('a"b', "a&quot;b", id="quote"),
        pytest.param("a\tb", "a&#9;b", id="tab"),
        pytest.param("a\nb", "a&#10;b", id="newline"),
        pytest.param("a\rb", "a&#13;b", id="carriage-return"),
        pytest.param("a\xa0b", "a\xa0b", id="nbsp-stays-literal"),
    ],
)
def test_attribute_escaping(value: str, expected: str) -> None:
    assert Element("p", {"title": value}).serialize(_XML) == f'<p{_XHTML} title="{expected}"/>'


@pytest.mark.parametrize("tag", ["script", "style", "xmp", "iframe", "noembed", "noframes"])
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("a\rb", "a\nb", id="cr"),
        pytest.param("a\r\nb", "a\nb", id="crlf"),
        pytest.param("a\r\r\nb", "a\n\nb", id="cr-then-crlf"),
        pytest.param("a\r", "a\n", id="trailing-cr"),
        pytest.param("ab\r", "ab\n", id="odd-trailing-cr"),
        pytest.param("abc\rd", "abc\nd", id="cr-in-later-pair"),
        pytest.param("ab\nc", "ab\nc", id="lf-even-length"),
        pytest.param("a\nb", "a\nb", id="lf-stays"),
    ],
)
def test_raw_text_carriage_return_is_written_as_line_feed(tag: str, text: str, expected: str) -> None:
    out = Element(tag, children=[Text(text)]).serialize()
    assert out == f"<{tag}>{expected}</{tag}>"
    assert _fragment(out, tag).serialize() == out


@pytest.mark.parametrize("tag", ["script", "style", "xmp", "iframe", "noembed", "noframes"])
def test_parsed_raw_text_carriage_return_is_line_feed(tag: str) -> None:
    assert _fragment(f"<{tag}>a\rb\r\nc</{tag}>", tag).serialize() == f"<{tag}>a\nb\nc</{tag}>"


def test_script_content_is_escaped_not_raw() -> None:
    node = _fragment("<script>if(a<b){}</script>", "script")
    assert node.serialize(_XML) == '<script xmlns="http://www.w3.org/1999/xhtml">if(a&lt;b){}</script>'


def test_style_content_is_escaped_not_raw() -> None:
    node = _fragment("<style>a>b{}</style>", "style")
    assert node.serialize(_XML) == '<style xmlns="http://www.w3.org/1999/xhtml">a&gt;b{}</style>'


def test_svg_root_declares_default_namespace() -> None:
    node = _fragment("<svg><rect x=1><circle/></rect></svg>", "svg")
    assert node.serialize(_XML) == '<svg xmlns="http://www.w3.org/2000/svg"><rect x="1"><circle/></rect></svg>'


def test_mathml_root_declares_default_namespace() -> None:
    node = _fragment("<math><mi>x</mi></math>", "math")
    assert node.serialize(_XML) == '<math xmlns="http://www.w3.org/1998/Math/MathML"><mi>x</mi></math>'


def test_nested_foreign_element_does_not_redeclare_default() -> None:
    node = _fragment("<svg><g><rect/></g></svg>", "svg")
    assert "xmlns=" not in node.serialize(_XML).split("<g", 1)[1]


@pytest.mark.parametrize(
    ("markup", "selector", "expected"),
    [
        pytest.param(
            "<svg><foreignObject><div>x</div></foreignObject></svg>",
            "svg",
            (
                '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div xmlns="http://www.w3.org/1999/xhtml">x'
                "</div></foreignObject></svg>"
            ),
            id="svg-to-html",
        ),
        pytest.param(
            '<math><annotation-xml encoding="text/html"><div>x</div></annotation-xml></math>',
            "math",
            '<math xmlns="http://www.w3.org/1998/Math/MathML"><annotation-xml encoding="text/html"><div '
            'xmlns="http://www.w3.org/1999/xhtml">x</div></annotation-xml></math>',
            id="mathml-to-html",
        ),
        pytest.param(
            "<svg><foreignObject><p><svg><circle/></svg></p></foreignObject></svg>",
            "svg",
            '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><p xmlns="http://www.w3.org/1999/xhtml"><svg '
            'xmlns="http://www.w3.org/2000/svg"><circle/></svg></p></foreignObject></svg>',
            id="svg-to-html-to-svg",
        ),
    ],
)
def test_html_subtree_clears_foreign_default_namespace(markup: str, selector: str, expected: str) -> None:
    assert _fragment(markup, selector).serialize(_XML) == expected


def test_detached_foreign_element_declares_namespace() -> None:
    svg = _fragment("<svg></svg>", "svg")
    svg.extract()
    assert svg.serialize(_XML) == '<svg xmlns="http://www.w3.org/2000/svg"/>'


def test_xlink_attribute_declares_prefix() -> None:
    node = _fragment("<svg xlink:href=x></svg>", "svg")
    assert node.serialize(_XML) == (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="x"/>'
    )


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        pytest.param(lambda: Element("xlink:m"), "", id="html"),
        pytest.param(
            lambda: _in_xml(Element("xlink:m")), '<xlink:m xmlns:xlink="http://www.w3.org/1999/xlink"/>', id="xml"
        ),
    ],
)
def test_xlink_prefixed_element_is_in_xlink_only_in_an_xml_tree(build: Callable[[], Element], expected: str) -> None:
    assert build().serialize(_XML) == expected


def test_xlink_prefixed_element_reuses_inherited_binding() -> None:
    source: Final[str] = '<r xmlns:xlink="http://www.w3.org/1999/xlink"><xlink:m/></r>'
    assert parse_xml(source).serialize(_XML) == source


def test_foreign_element_without_xlink_omits_prefix() -> None:
    node = _fragment("<svg width=10></svg>", "svg")
    assert "xmlns:xlink" not in node.serialize(_XML)


_SVG_NS: Final[str] = 'xmlns="http://www.w3.org/2000/svg"'
_XLINK_NS: Final[str] = 'xmlns:xlink="http://www.w3.org/1999/xlink"'


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param("<o:p>word</o:p>", '<body xmlns="http://www.w3.org/1999/xhtml">word</body>', id="element"),
        pytest.param("<div foo:bar='x'>", '<body xmlns="http://www.w3.org/1999/xhtml"><div/></body>', id="attribute"),
        pytest.param(
            "<p xmlns:q='urn:q' other:x='gone' q:keep='yes'>",
            '<body xmlns="http://www.w3.org/1999/xhtml"><p/></body>',
            id="xmlns-attribute-declares-nothing",
        ),
        pytest.param("<svg><foo:m>", f"<body{_XHTML}><svg {_SVG_NS}/></body>", id="foreign-element"),
        pytest.param("<svg foo:href='x'>", f"<body{_XHTML}><svg {_SVG_NS}/></body>", id="foreign-attribute"),
        pytest.param("<svg><xmlns:m>", f"<body{_XHTML}><svg {_SVG_NS}/></body>", id="xmlns-prefixed-element"),
        pytest.param("<o:p><q:r>a</q:r>b</o:p>", '<body xmlns="http://www.w3.org/1999/xhtml">ab</body>', id="nested"),
        pytest.param(
            "<p xmlns:o=''><o:m o:a='1'>x",
            '<body xmlns="http://www.w3.org/1999/xhtml"><p>x</p></body>',
            id="empty-declaration",
        ),
        pytest.param(
            "<o:p xmlns:o='urn:o'>x",
            '<body xmlns="http://www.w3.org/1999/xhtml">x</body>',
            id="xmlns-attribute-on-element",
        ),
        pytest.param(
            "<div xmlns:o='urn:o'><o:p o:a='1'>x",
            '<body xmlns="http://www.w3.org/1999/xhtml"><div>x</div></body>',
            id="xmlns-attribute-on-ancestor",
        ),
        pytest.param(
            "<q:r xmlns:o='urn:o'><o:p>x",
            '<body xmlns="http://www.w3.org/1999/xhtml">x</body>',
            id="xmlns-attribute-on-left-out-ancestor",
        ),
        pytest.param(
            "<div xmlns:o='urn:o'><p xmlns:o=''><o:m>x",
            '<body xmlns="http://www.w3.org/1999/xhtml"><div><p>x</p></div></body>',
            id="empty-xmlns-attribute-under-another",
        ),
        pytest.param(
            "<p xmlns:o='http://www.w3.org/2000/xmlns/'><o:m>x</o:m></p>"
            "<p xmlns:o='http://www.w3.org/2000/xmlnsx'><o:m>y",
            '<body xmlns="http://www.w3.org/1999/xhtml"><p>x</p><p>y</p></body>',
            id="same-length-namespace-values",
        ),
        pytest.param(
            "<p xmlns:o:p='urn:p'>x",
            '<body xmlns="http://www.w3.org/1999/xhtml"><p>x</p></body>',
            id="colon-in-declared-prefix",
        ),
        pytest.param(
            "<p xml:lang='en'><svg xlink:href='x'>",
            f'<body{_XHTML}><p><svg {_SVG_NS} {_XLINK_NS} xlink:href="x"/></p></body>',
            id="xml-and-xlink",
        ),
        pytest.param(
            "<p xml:lang='en' foo:bar='x'><svg xlink:href='y' foo:baz='z'>",
            f'<body{_XHTML}><p><svg {_SVG_NS} {_XLINK_NS} xlink:href="y"/></p></body>',
            id="xml-and-xlink-beside-unbound",
        ),
        pytest.param(
            "<svg xml:lang='en' xml:base='b' xlink:foo='f' xlink:href='h'>",
            f'<body{_XHTML}><svg {_SVG_NS} {_XLINK_NS} xml:lang="en" xlink:href="h"/></body>',
            id="xml-and-xlink-names-the-parser-leaves-in-no-namespace",
        ),
        pytest.param(
            "<p xlink:href='h' xml:base='javascript:x' xml:id='i'>x",
            f"<body{_XHTML}><p>x</p></body>",
            id="xml-and-xlink-of-an-html-element",
        ),
        pytest.param(
            "<xlink:script>alert(1)</xlink:script><xml:x>y</xml:x><svg><xlink:g><g/>",
            f"<body{_XHTML}>alert(1)y<svg {_SVG_NS}><g/></svg></body>",
            id="xml-and-xlink-elements",
        ),
    ],
)
def test_xml_leaves_out_unbound_prefix(markup: str, expected: str) -> None:
    assert _fragment(markup, "body").serialize(_XML) == expected
    assert parse_xml(expected).serialize(_XML) == expected


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        *(
            pytest.param(f"xlink:{local}", f' {_XLINK_NS} xlink:{local}="v"', id=f"xlink-{local}")
            for local in ("actuate", "arcrole", "href", "role", "show", "title", "type")
        ),
        pytest.param("xml:lang", ' xml:lang="v"', id="xml-lang"),
        pytest.param("xml:space", ' xml:space="v"', id="xml-space"),
        pytest.param("xlink:file", "", id="xlink-four-letters"),
        pytest.param("xlink:fives", "", id="xlink-five-letters"),
        pytest.param("xlink:arcfold", "", id="xlink-seven-letters"),
        pytest.param("xlink:a", "", id="xlink-other-length"),
        pytest.param("xml:base", "", id="xml-four-letters"),
        pytest.param("xml:spade", "", id="xml-five-letters"),
        pytest.param("xml:id", "", id="xml-other-length"),
    ],
)
def test_xml_keeps_the_xml_and_xlink_attributes_the_parser_puts_in_a_namespace(name: str, kept: str) -> None:
    svg = _fragment(f'<svg {name}="v" x="1" xl="2" xmlfoo="3"><p {name}="v">', "body")
    assert svg.serialize(_XML) == f'<body{_XHTML}><svg {_SVG_NS}{kept} x="1" xl="2" xmlfoo="3"/><p/></body>'


@pytest.mark.parametrize(
    ("markup", "names"),
    [
        pytest.param("<o:p xmlns:o='urn:o'>x", [f"{_XHTML_CLARK}body"], id="xmlns-attribute-on-element"),
        pytest.param(
            "<div xmlns:o='urn:o'><o:p o:a='1'>x",
            [f"{_XHTML_CLARK}body", f"{_XHTML_CLARK}div"],
            id="xmlns-attribute-on-ancestor",
        ),
        pytest.param(
            "<q:r xmlns:o='urn:o'><h:script xmlns:h='http://www.w3.org/1999/xhtml'>x",
            [f"{_XHTML_CLARK}body"],
            id="xmlns-attribute-naming-xhtml",
        ),
        pytest.param(
            "<p xml:lang='en'><svg xlink:href='x'>",
            [
                f"{_XHTML_CLARK}body",
                f"{_XHTML_CLARK}p",
                "{http://www.w3.org/2000/svg}svg",
                "{http://www.w3.org/1999/xlink}href",
            ],
            id="xml-and-xlink",
        ),
        pytest.param(
            "<xlink:script xml:lang='en'>alert(1)</xlink:script><p xml:base='javascript:x' xlink:href='h'>",
            [f"{_XHTML_CLARK}body", f"{_XHTML_CLARK}p"],
            id="xml-and-xlink-names-of-html-elements",
        ),
    ],
)
def test_xml_names_read_back_in_their_namespace(markup: str, names: list[str]) -> None:
    root = ET.fromstring(_fragment(markup, "body").serialize(_XML))  # ruff:ignore[suspicious-xml-element-tree-usage]  # our own output, parsed to read its expanded names
    assert [name for element in root.iter() for name in (element.tag, *element.attrib)] == names


@pytest.mark.parametrize(
    ("write", "expected"),
    [
        pytest.param(
            lambda node: "".join(node.serialize_iter(_XML)),
            '<body xmlns="http://www.w3.org/1999/xhtml"><div>x</div>y</body>',
            id="serialize-iter",
        ),
        pytest.param(
            lambda node: node.inner_xml,
            '<div xmlns="http://www.w3.org/1999/xhtml">x</div>y',
            id="inner-xml",
        ),
        pytest.param(
            lambda node: node.serialize(Html(xml=True, layout=Indent())),
            '<body xmlns="http://www.w3.org/1999/xhtml">\n  <div>x</div>\n  y\n</body>',
            id="indented",
        ),
    ],
)
def test_xml_writers_leave_out_unbound_prefix(write: Callable[[Element], str], expected: str) -> None:
    markup = "<div xmlns:o='urn:o'><o:p q:a='1'>x</o:p></div><q:r xmlns:q='' o:b='2'>y</q:r>"
    assert write(_fragment(markup, "body")) == expected


def test_xml_subtree_leaves_out_prefix_bound_above_it() -> None:
    node = _fragment("<div xmlns:o='urn:o'><p><o:m o:a='1'>x", "p")
    assert (node.serialize(_XML), node.inner_xml) == (f"<p{_XHTML}>x</p>", "x")


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<r xmlns:o="urn:o"><o:p o:a="1"/></r>', id="declared-on-root"),
        pytest.param('<o:r xmlns:o="urn:o"><a xmlns:q="urn:q" q:b="1"><q:c/></a></o:r>', id="declared-on-child"),
        pytest.param('<r xmlns:o="urn:o"><a xmlns:o="urn:p"><o:b/></a><o:c/></r>', id="redeclared"),
    ],
)
def test_xml_tree_bindings_round_trip(source: str) -> None:
    assert parse_xml(source).serialize(_XML) == source


def test_xml_tree_subtree_keeps_prefix_bound_above_it() -> None:
    node = parse_xml('<r xmlns:o="urn:o"><a><o:p o:a="1"/></a></r>').children[0].children[0]
    assert (node.serialize(_XML), node.inner_xml) == (
        '<a xmlns:o="urn:o"><o:p o:a="1"/></a>',
        '<o:p xmlns:o="urn:o" o:a="1"/>',
    )


def _prefixed_chain(count: int) -> Element:
    node = Element("o:p", attrs={"o:a": "1"})
    for index in range(count):
        node = Element("q:r", attrs={"xmlns:o": f"urn:{index}"}, children=[Element("o:p", children=[node])])
    return node


def _prefixed_siblings(count: int) -> Element:
    return Element(
        "div",
        children=[
            Element("q:r", attrs={"xmlns:o": "urn:o"}, children=[Element("o:p", attrs={"o:a": "1"})])
            for _ in range(count)
        ],
    )


@pytest.mark.parametrize(
    "build", [pytest.param(_prefixed_chain, id="deep"), pytest.param(_prefixed_siblings, id="wide")]
)
@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda node: node.serialize(_XML), id="serialize"),
        pytest.param(lambda node: node.serialize(Html(xml=True, layout=Indent())), id="indented"),
        pytest.param(lambda node: node.inner_xml, id="inner-xml"),
    ],
)
def test_xml_prefix_walk_steps_grow_linearly(
    build: Callable[[int], Element], write: Callable[[Element], str], work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda count: partial(write, _in_xml(build(count))), (500, 2000))


def _in_xml(node: Element) -> Element:
    # an XML tree reads xmlns:P attributes as declarations and xml: and xlink: names in their namespaces, also on an
    # element built outside it
    holder = parse_xml("<w/>").root
    assert holder is not None
    holder.append(node)
    moved = holder.children[0]
    assert isinstance(moved, Element)
    return moved


def test_xml_tree_subtree_leaves_out_prefix_declared_beside_it() -> None:
    node = cast("Element", parse_xml('<r><a xmlns:p="urn:p"/><b/></r>').children[0].children[1])
    node.append(Element("p:x", children=[Element("c")]))
    assert (node.serialize(_XML), node.inner_xml) == ("<b><c/></b>", "<c/>")


def test_xml_tree_leaves_out_inserted_unbound_prefix() -> None:
    document = parse_xml('<r xmlns:o="urn:o"><a><o:p/></a></r>')
    node = cast("Element", document.children[0].children[0])
    node.append(Element("q:x", children=[Element("b")]))
    node.attrs["q:y"] = "1"
    assert (document.serialize(_XML), node.inner_xml) == (
        '<r xmlns:o="urn:o"><a><o:p/><b/></a></r>',
        '<o:p xmlns:o="urn:o"/><b/>',
    )


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda template: template.children[0].serialize(_XML), id="contents"),
        pytest.param(lambda template: template.children[0].inner_xml, id="contents-inner-xml"),
        pytest.param(lambda template: template.inner_xml, id="template-inner-xml"),
    ],
)
def test_template_children_written_without_its_tag_declare_their_namespace(write: Callable[[Element], str]) -> None:
    assert write(_fragment("<template><p>x<b>y</b></p></template>", "template")) == f"<p{_XHTML}>x<b>y</b></p>"


def test_html_element_declares_the_xhtml_namespace() -> None:
    assert _fragment("<p id=a>x</p>", "p").serialize(_XML) == f'<p{_XHTML} id="a">x</p>'


def test_sort_attributes_composes_with_xml() -> None:
    node = _fragment("<p z=1 a=2>x", "p")
    assert node.serialize(Html(xml=True, sort_attributes=True)) == (
        '<p xmlns="http://www.w3.org/1999/xhtml" a="2" z="1">x</p>'
    )


def test_formatter_is_ignored_under_xml() -> None:
    node = Element("p", children=[Text("a\xa0b")])
    assert node.serialize(Html(xml=True, formatter=Formatter.NAMED_ENTITIES)) == (
        '<p xmlns="http://www.w3.org/1999/xhtml">a\xa0b</p>'
    )


def test_meta_charset_is_ignored_under_xml() -> None:
    out = parse("<p>x").serialize(Html(xml=True, meta_charset=True))
    assert "meta" not in out
    assert out == '<html xmlns="http://www.w3.org/1999/xhtml"><head/><body><p>x</p></body></html>'


def test_document_serialize_self_closes_empty_head() -> None:
    assert parse("<p>x").serialize(_XML) == (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head/><body><p>x</p></body></html>'
    )


def test_comment_and_doctype_pass_through() -> None:
    out = parse("<!doctype html><!--note--><p>x").serialize(_XML)
    assert out == (
        '<!DOCTYPE html><!--note--><html xmlns="http://www.w3.org/1999/xhtml"><head/><body><p>x</p></body></html>'
    )


def test_indent_pretty_xml_self_closes_empties() -> None:
    node = _fragment("<div><p>hi</p><br></div>", "div")
    assert node.serialize(Html(xml=True, layout=Indent(2))) == (
        '<div xmlns="http://www.w3.org/1999/xhtml">\n  <p>hi</p>\n  <br/>\n</div>'
    )


def test_indent_pretty_xml_escapes_text() -> None:
    node = _fragment('<p xmlns="http://www.w3.org/1999/xhtml">a&lt;b</p>', "p")
    assert node.serialize(Html(xml=True, layout=Indent(2))) == '<p xmlns="http://www.w3.org/1999/xhtml">a&lt;b</p>'


def test_indent_pretty_xml_empty_root_self_closes() -> None:
    assert _fragment("<div></div>", "div").serialize(Html(xml=True, layout=Indent(2))) == (
        '<div xmlns="http://www.w3.org/1999/xhtml"/>'
    )


def test_xml_processing_instruction_closes_with_question_mark() -> None:
    node = Element("doc", children=[ProcessingInstruction("t", "d")])
    assert node.serialize(_XML) == '<doc xmlns="http://www.w3.org/1999/xhtml"><?t d?></doc>'
    assert node.serialize(Html(xml=True, layout=Indent(2))) == '<doc xmlns="http://www.w3.org/1999/xhtml"><?t d?></doc>'


@pytest.mark.parametrize(
    "invalid",
    [pytest.param("\x00", id="nul"), pytest.param("\x0c", id="form-feed"), pytest.param("\uffff", id="noncharacter")],
)
def test_xml_processing_instruction_drops_forbidden_characters(invalid: str) -> None:
    output: Final[str] = Element("doc", children=[ProcessingInstruction("t", f"a{invalid}b")]).serialize(_XML)
    assert output == '<doc xmlns="http://www.w3.org/1999/xhtml"><?t ab?></doc>'
    ET.fromstring(output)  # ruff:ignore[suspicious-xml-element-tree-usage]  # the assertion checks our own XML output


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param("\tbar", "bar", id="tab"),
        pytest.param("\rbar", "bar", id="carriage-return"),
        pytest.param("\x00\tbar", "bar", id="invalid-before-tab"),
        pytest.param(" \nbar", "bar", id="multiple-spaces"),
        pytest.param("\x00\t", "", id="empty-after-filtering"),
        pytest.param("a\tbar", "a\tbar", id="internal-tab"),
    ],
)
def test_xml_processing_instruction_normalizes_leading_data_space(data: str, expected: str) -> None:
    output = Element("doc", children=[ProcessingInstruction("t", data)]).serialize(_XML)
    assert output == f"<doc{_XHTML}><?t {expected}?></doc>"
    assert parse_xml(output).serialize(_XML) == output


@pytest.mark.parametrize(
    "target",
    [
        pytest.param("xml", id="reserved-lowercase"),
        pytest.param("Xml", id="reserved-mixed-case"),
        pytest.param("1x", id="digit-start"),
        pytest.param(":a", id="colon-start"),
        pytest.param("a:b", id="colon"),
        pytest.param("a?b", id="question-mark"),
        pytest.param("a\u00d7", id="unicode-name-gap"),
    ],
)
def test_xml_processing_instruction_omits_invalid_target(target: str) -> None:
    assert Element("doc", children=[ProcessingInstruction(target, "d")]).serialize(_XML) == (
        '<doc xmlns="http://www.w3.org/1999/xhtml"/>'
    )


@pytest.mark.parametrize(
    "target",
    [
        pytest.param("xml-stylesheet", id="reserved-prefix-is-allowed"),
        pytest.param("é", id="unicode-start"),
        pytest.param("a\u0301", id="unicode-continuation"),
        pytest.param("😀", id="supplementary-start"),
    ],
)
def test_xml_processing_instruction_keeps_valid_target(target: str) -> None:
    assert Element("doc", children=[ProcessingInstruction(target, "d")]).serialize(_XML) == (
        f"<doc{_XHTML}><?{target} d?></doc>"
    )


_XML_ONLY_NODES: Final[str] = "<r><![CDATA[a><b>c</b>]]><![CDATA[x < y]]><?pi a><i>p</i>--?><?ok x y?></r>"


def test_xml_only_nodes_holding_gt_change_form_in_html() -> None:
    assert parse_xml(_XML_ONLY_NODES).html == (
        "<r>a&gt;&lt;b&gt;c&lt;/b&gt;<![CDATA[x < y]]><!--?pi a><i>p</i>- - --><?ok x y></r>"
    )


@pytest.mark.parametrize(
    "render",
    [
        pytest.param(lambda doc: doc.html, id="compact"),
        pytest.param(lambda doc: doc.serialize(_PRETTY), id="indent"),
        pytest.param(lambda doc: doc.serialize(Html(layout=Minify())), id="minify"),
        pytest.param(lambda doc: "".join(doc.serialize_iter()), id="iter"),
    ],
)
def test_xml_only_nodes_stay_inert_in_html(render: Callable[[Node], str]) -> None:
    assert parse(render(parse_xml(_XML_ONLY_NODES))).select("b, i") == []


def test_serialize_iter_streams_xml() -> None:
    node = _fragment("<div><br><p>x</p></div>", "div")
    assert "".join(node.serialize_iter(_XML)) == '<div xmlns="http://www.w3.org/1999/xhtml"><br/><p>x</p></div>'


def test_serialize_iter_streams_indented_xml() -> None:
    node = _fragment("<div><br></div>", "div")
    assert "".join(node.serialize_iter(Html(xml=True, layout=Indent(2)))) == (
        '<div xmlns="http://www.w3.org/1999/xhtml"><br/></div>'
    )


def test_encode_emits_xml_bytes() -> None:
    assert _fragment("<br>", "br").encode(options=_XML) == b'<br xmlns="http://www.w3.org/1999/xhtml"/>'


def test_minify_layout_stays_html_under_xml() -> None:
    node = _fragment("<br>", "br")
    assert node.serialize(Html(xml=True, layout=Minify())) == "<br>"


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<div><br><p class='a&b<c'>x&amp;<b>y</b></p></div>", id="mixed"),
        pytest.param("<svg xlink:href=x><a xlink:title=t><rect/></a></svg>", id="foreign-xlink"),
        pytest.param("<math><mi mathvariant=bold>x</mi></math>", id="mathml"),
        pytest.param("<p title='a\tb\nc'>t&lt;u</p>", id="whitespace-attrs"),
        pytest.param("<script>if(a<b&&c>d){}</script>", id="script"),
    ],
)
def test_output_is_well_formed_xml(markup: str) -> None:
    node = parse(markup).select_one("div,svg,math,script,p")
    assert node is not None
    ET.fromstring(node.serialize(_XML))  # ruff:ignore[suspicious-xml-element-tree-usage]  # our own serialized output, parsed only to assert well-formedness


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("\u00d7", '<p xmlns="http://www.w3.org/1999/xhtml">x</p>', id="invalid-two-byte-start"),
        pytest.param("a\u00d7", '<p xmlns="http://www.w3.org/1999/xhtml">x</p>', id="invalid-two-byte-continued"),
        pytest.param("\u0301", '<p xmlns="http://www.w3.org/1999/xhtml">x</p>', id="invalid-three-byte-start"),
        pytest.param("\U000f0000", '<p xmlns="http://www.w3.org/1999/xhtml">x</p>', id="invalid-four-byte-start"),
        pytest.param("é", '<p xmlns="http://www.w3.org/1999/xhtml" é="v">x</p>', id="valid-two-byte-start"),
        pytest.param("a\u0301", '<p xmlns="http://www.w3.org/1999/xhtml" á="v">x</p>', id="valid-three-byte-continued"),
        pytest.param("・", '<p xmlns="http://www.w3.org/1999/xhtml" ・="v">x</p>', id="valid-three-byte-start"),
        pytest.param("😀", '<p xmlns="http://www.w3.org/1999/xhtml" 😀="v">x</p>', id="valid-four-byte-start"),
    ],
)
def test_xml_attribute_name_unicode(name: str, expected: str) -> None:
    assert _fragment(f'<p {name}="v">x', "p").serialize(_XML) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param(":a", '<p xmlns:a="urn:a"/>', id="leading-colon"),
        pytest.param("a:", '<p xmlns:a="urn:a"/>', id="trailing-colon"),
        pytest.param("a:b", '<p xmlns:a="urn:a" a:b="v"/>', id="single-colon"),
        pytest.param("a:b:c", '<p xmlns:a="urn:a"/>', id="multiple-colons"),
        pytest.param("b:c", '<p xmlns:a="urn:a"/>', id="undeclared-prefix-as-long-as-declared"),
        pytest.param("bb:c", '<p xmlns:a="urn:a"/>', id="undeclared-prefix-longer-than-declared"),
    ],
)
def test_xml_attribute_name_colons(name: str, expected: str) -> None:
    assert _in_xml(Element("p", attrs={"xmlns:a": "urn:a", name: "v"})).serialize(_XML) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("é:", '<p xmlns:a="urn:a" xmlns:é="urn:e"/>', id="trailing-colon"),
        pytest.param("é:a", '<p xmlns:a="urn:a" xmlns:é="urn:e" é:a="v"/>', id="single-colon"),
        pytest.param("é:a:b", '<p xmlns:a="urn:a" xmlns:é="urn:e"/>', id="multiple-colons"),
        pytest.param("a:bé", '<p xmlns:a="urn:a" xmlns:é="urn:e" a:bé="v"/>', id="ascii-prefix"),
    ],
)
def test_xml_unicode_attribute_name_colons(name: str, expected: str) -> None:
    node = _in_xml(Element("p", attrs={"xmlns:a": "urn:a", "xmlns:é": "urn:e", name: "v"}))
    assert node.serialize(_XML) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param(":a", "", id="leading-colon"),
        pytest.param("a:", "", id="trailing-colon"),
        pytest.param("a:b", '<a:b xmlns:a="urn:a"/>', id="single-colon"),
        pytest.param("a:b:c", "", id="multiple-colons"),
    ],
)
def test_xml_element_name_colons(name: str, expected: str) -> None:
    assert _in_xml(Element(name, attrs={"xmlns:a": "urn:a"})).serialize(_XML) == expected


@pytest.mark.parametrize("name", ["a:b", "h:script"])
def test_html_xml_element_name_with_xmlns_attribute_is_left_out(name: str) -> None:
    node = Element(name, attrs={"xmlns:a": "urn:a", "xmlns:h": "http://www.w3.org/1999/xhtml"}, children=[Text("x")])
    assert node.serialize(_XML) == "x"


@pytest.mark.parametrize(
    ("local", "expected"),
    [
        pytest.param("1", "<p>kept</p>", id="digit"),
        pytest.param("-a", "<p>kept</p>", id="hyphen"),
        pytest.param(".a", "<p>kept</p>", id="period"),
        pytest.param("\u0301a", "<p>kept</p>", id="combining-mark"),
        pytest.param("é1\u0301", '<p xml:é1́="v"><xml:é1́>kept</xml:é1́></p>', id="unicode-letter"),
    ],
)
def test_xml_qualified_names_require_a_local_name_start(local: str, expected: str) -> None:
    tag = f"xml:{local}"
    out = _in_xml(_fragment(f'<p {tag}="v"><{tag}>kept</{tag}></p>', "p")).serialize(_XML)
    assert out == expected
    assert parse_xml(out).serialize(_XML) == out


def test_xml_visible_child_after_invalid_wrapper() -> None:
    node = Element("p", children=[Element(":a", children=[ProcessingInstruction("1x", "")]), Element("b")])
    assert node.serialize(_XML) == '<p xmlns="http://www.w3.org/1999/xhtml"><b/></p>'


def test_round_trip_reparses_to_same_html() -> None:
    node = _fragment('<div xmlns="http://www.w3.org/1999/xhtml"><br><p>x&amp;y</p></div>', "div")
    reparsed = parse(node.serialize(_XML)).select_one("div")
    assert reparsed is not None
    assert reparsed.serialize() == node.serialize()


def test_xml_serialize_makes_a_comment_well_formed() -> None:
    # XML forbids `--` inside a comment and holds no C0 control, so serialize(xml) spaces the one and drops the other
    assert Element("doc", children=[Comment("a--b\x01")]).serialize(_XML) == (
        '<doc xmlns="http://www.w3.org/1999/xhtml"><!--a- -b--></doc>'
    )


@pytest.mark.parametrize(
    ("text", "content", "decoded"),
    [
        pytest.param("a\x01b", "ab", "ab", id="c0-control"),
        pytest.param("a\ufffeb", "ab", "ab", id="noncharacter-fffe"),
        pytest.param("a\uffffb", "ab", "ab", id="noncharacter-ffff"),
        pytest.param("a\ud800b", "ab", "ab", id="lone-surrogate"),
        pytest.param("]]\x01>", "]]]]><![CDATA[>", "]]>", id="drop-joins-closing-brackets"),
        pytest.param("a]\x01]>b", "a]]]]><![CDATA[>b", "a]]>b", id="drop-joins-brackets-across-gap"),
        pytest.param("]\x01>", "]>", "]>", id="drop-keeps-a-single-bracket"),
        pytest.param("\x01]]>", "]]]]><![CDATA[>", "]]>", id="leading-drop"),
    ],
)
def test_serialize_xml_cdata_drops_characters_xml_cannot_hold(text: str, content: str, decoded: str) -> None:
    out = Element("p", children=[CData(text)]).serialize(_XML)
    assert out == f"<p{_XHTML}><![CDATA[{content}]]></p>"
    assert ET.fromstring(out).text == decoded  # ruff:ignore[suspicious-xml-element-tree-usage]  # our own output, parsed to assert the dropped characters are the only change


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<p>a\x01\x0b\x0c\x1fb</p>", id="c0-controls-in-text"),
        pytest.param("<p>&#x7;x</p>", id="char-ref-control-in-text"),
        pytest.param("<p>\ud800x</p>", id="lone-surrogate-in-text"),
        pytest.param("<p>￾￿x</p>", id="noncharacters-in-text"),
        pytest.param('<p title="a&#x1;b">x</p>', id="control-in-attribute-value"),
        pytest.param("<style>a{b:1}\x01</style>", id="control-in-style-body"),
        pytest.param("<p a\x01b=1>x</p>", id="control-in-attribute-name"),
        pytest.param("<d<>x<p>y</p>", id="invalid-element-name"),
        pytest.param("<d<>", id="empty-invalid-element-name"),
        pytest.param("<a:b:c>x</a:b:c>", id="multiple-element-colons"),
        pytest.param("<z:>", id="incomplete-namespace-prefix"),
        pytest.param("<l :>", id="invalid-attribute-prefix"),
        pytest.param("<!--a--b\x01--><p>x</p>", id="double-hyphen-and-control-in-comment"),
        pytest.param("<!--end-\x01--><p>x</p>", id="trailing-hyphen-after-control"),
        pytest.param("<!--a-\x01-b--><p>x</p>", id="double-hyphen-across-control"),
    ],
)
def test_serialize_xml_output_reparses_as_xml(markup: str) -> None:
    # parse_xml raises on output that is not well-formed XML, and re-serializing what it reads must be a fixpoint
    out = parse(markup).serialize(_XML)
    assert parse_xml(out).serialize(_XML) == out


def test_serialize_xml_drops_an_attribute_name_xml_cannot_hold() -> None:
    # a tag-soup attribute name the HTML parser keeps would break the XML start tag, so serialize(xml) omits it
    assert Element("p", {'a"b': "1", "ok": "v"}, children=[Text("t")]).serialize(_XML) == (
        '<p xmlns="http://www.w3.org/1999/xhtml" ok="v">t</p>'
    )


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param(
            Html(xml=True),
            '<html xmlns="http://www.w3.org/1999/xhtml"><head/><body>x<p>y</p></body></html>',
            id="compact",
        ),
        pytest.param(
            Html(xml=True, layout=Indent()),
            '<html xmlns="http://www.w3.org/1999/xhtml">\n  <head/>\n  <body>x<p>y</p></body>\n</html>',
            id="indent",
        ),
    ],
)
def test_serialize_xml_drops_invalid_element_wrapper(options: Html, expected: str) -> None:
    assert parse("<d<>x<p>y</p>").serialize(options) == expected


def test_serialize_xml_keeps_bound_element_prefix() -> None:
    markup = '<Root><p:f xmlns:p="urn:p"/></Root>'
    assert parse_xml(markup).serialize(Html(xml=True)) == markup


def test_serialize_xml_keeps_bound_attribute_prefix() -> None:
    markup = '<Root xmlns:p="urn:p" p:f="x"/>'
    assert parse_xml(markup).serialize(Html(xml=True)) == markup


@pytest.mark.parametrize(
    "options",
    [pytest.param(Html(xml=True), id="plain"), pytest.param(Html(xml=True, layout=Indent()), id="indent")],
)
def test_serialize_iter_xml_drops_invalid_element_wrapper(options: Html) -> None:
    document: Final[Document] = parse("<d<>x<p>y</p>")
    assert "".join(document.serialize_iter(options)) == document.serialize(options)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("\u00a0bad", "x", id="nonbreaking-space-first"),
        pytest.param("a\u00a0b", "x", id="nonbreaking-space-later"),
        pytest.param("\u0301bad", "x", id="combining-mark-first"),
        pytest.param("é", '<é xmlns="http://www.w3.org/1999/xhtml">x</é>', id="valid-non-ascii"),
    ],
)
def test_serialize_xml_checks_unicode_element_names(name: str, expected: str) -> None:
    assert Element(name, children=[Text("x")]).serialize(Html(xml=True)) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("note", "<!--note-->", id="benign-unchanged"),
        pytest.param("a--b", "<!--a- -b-->", id="double-hyphen-split"),
        pytest.param("a---b", "<!--a- - -b-->", id="triple-hyphen-split"),
        pytest.param("end-", "<!--end- -->", id="trailing-hyphen-spaced"),
        pytest.param("end-\x01", "<!--end- -->", id="trailing-hyphen-after-control"),
        pytest.param("a-\x01-b", "<!--a- -b-->", id="double-hyphen-across-control"),
        pytest.param("a-\x01b", "<!--a-b-->", id="hyphen-before-dropped-control"),
        pytest.param("--", "<!--- - -->", id="only-hyphens"),
        pytest.param("a\x0cb", "<!--ab-->", id="control-char-dropped"),
        pytest.param("\x06>", "<!-- >-->", id="leading-control-before-closer"),
        pytest.param("\x06->", "<!-- ->-->", id="leading-control-before-short-closer"),
    ],
)
def test_inner_xml_comment_is_made_well_formed(body: str, expected: str) -> None:
    from turbohtml import (  # ruff:ignore[import-outside-top-level]  # only this comment-body suite needs the leaf type
        Comment,
    )

    out = _inner_xml(Comment(body))
    assert out == expected
    ET.fromstring(f"<doc>{out}</doc>")  # ruff:ignore[suspicious-xml-element-tree-usage]  # our own output, parsed to assert the neutralized comment reparses


def _inner_xml(node: Node) -> str:
    # Serialize one node through the inner_xml path, which emits the same well-formed XML Node.serialize(xml) does.
    return Element("root", children=[node]).inner_xml


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("a\x0cb", "ab", id="form-feed-dropped"),
        pytest.param("a\x01b", "ab", id="control-dropped"),
        pytest.param("a\tb", "a\tb", id="tab-kept"),
        pytest.param("a\ud800b", "ab", id="surrogate-dropped"),
        pytest.param("a\ufffeb", "ab", id="noncharacter-fffe-dropped"),
        pytest.param("a\uffffb", "ab", id="noncharacter-ffff-dropped"),
        pytest.param("a\U0001f600b", "a\U0001f600b", id="astral-kept"),
    ],
)
def test_inner_xml_drops_characters_absent_from_xml(text: str, expected: str) -> None:
    assert _inner_xml(Element("p", children=[Text(text)])) == f"<p{_XHTML}>{expected}</p>"


def test_inner_xml_drops_invalid_characters_in_attribute_values() -> None:
    assert _inner_xml(Element("p", {"title": "a\x0cb&c"})) == (
        '<p xmlns="http://www.w3.org/1999/xhtml" title="ab&amp;c"/>'
    )


def test_inner_xml_serializes_children_only() -> None:
    node = _fragment("<div><br><p>x&amp;y</p></div>", "div")
    assert (node.inner_xml, node.inner_html) == (f"<br{_XHTML}/><p{_XHTML}>x&amp;y</p>", "<br><p>x&amp;y</p>")


def test_inner_xml_does_not_duplicate_a_stored_xmlns() -> None:
    out = _parsed_inner_xml('<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>')
    assert out.count("xmlns=") == 1
    assert out == '<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'


def _parsed_inner_xml(markup: str) -> str:
    # Serialize parsed markup through inner_xml, for nodes (foreign, tag-soup names) the constructor rejects.
    node = parse(f"<div>{markup}</div>").select_one("div")
    assert node is not None
    return node.inner_xml


def test_inner_xml_does_not_duplicate_a_stored_xmlns_prefix() -> None:
    out = _parsed_inner_xml('<svg xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="x"></svg>')
    assert out.count("xmlns:xlink=") == 1
    ET.fromstring(out)  # ruff:ignore[suspicious-xml-element-tree-usage]  # our own output, parsed to assert the single declaration is well-formed


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param("<b <script>x</b>", '<b xmlns="http://www.w3.org/1999/xhtml">x</b>', id="invalid-first-char"),
        pytest.param('<p a"b=1>x', '<p xmlns="http://www.w3.org/1999/xhtml">x</p>', id="invalid-later-char"),
        pytest.param("<p a:b:c=1>x", '<p xmlns="http://www.w3.org/1999/xhtml">x</p>', id="multiple-colons"),
    ],
)
def test_inner_xml_drops_attributes_with_invalid_names(markup: str, expected: str) -> None:
    out = _parsed_inner_xml(markup)
    assert out == expected
    ET.fromstring(out)  # ruff:ignore[suspicious-xml-element-tree-usage]  # our own output, parsed to assert dropping the bad name left it well-formed


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param("<p xmlns:p>", '<p xmlns="http://www.w3.org/1999/xhtml"/>', id="empty-prefix-uri"),
        pytest.param('<p xmlns:xml="urn:x">', '<p xmlns="http://www.w3.org/1999/xhtml"/>', id="rebound-xml-prefix"),
        pytest.param('<p xmlns:xmlns="urn:x">', '<p xmlns="http://www.w3.org/1999/xhtml"/>', id="xmlns-prefix"),
        pytest.param(
            '<p xmlns:p="http://www.w3.org/XML/1998/namespace">',
            '<p xmlns="http://www.w3.org/1999/xhtml"/>',
            id="reserved-xml-uri",
        ),
        pytest.param(
            '<p xmlns:p="http://www.w3.org/2000/xmlns/">',
            '<p xmlns="http://www.w3.org/1999/xhtml"/>',
            id="reserved-xmlns-uri",
        ),
        pytest.param(
            '<p xmlns="http://www.w3.org/XML/1998/namespace">',
            '<p xmlns="http://www.w3.org/1999/xhtml"/>',
            id="default-xml-uri",
        ),
        pytest.param(
            '<p xmlns="http://www.w3.org/2000/xmlns/">',
            '<p xmlns="http://www.w3.org/1999/xhtml"/>',
            id="default-xmlns-uri",
        ),
        pytest.param('<p xmlns:1="urn:x">', '<p xmlns="http://www.w3.org/1999/xhtml"/>', id="invalid-prefix-name"),
        pytest.param(
            '<xml:1 xmlns:1="urn:x"><p>',
            '<p xmlns="http://www.w3.org/1999/xhtml"/>',
            id="invalid-prefix-on-unwrapped-element",
        ),
        pytest.param(
            '<p xmlns:p="urn:x\x01">', '<p xmlns="http://www.w3.org/1999/xhtml"/>', id="invalid-prefix-uri-character"
        ),
        pytest.param('<p xmlns:p="urn:p">', '<p xmlns="http://www.w3.org/1999/xhtml"/>', id="valid-prefix-uri"),
        pytest.param(
            '<p xmlns:xml="http://www.w3.org/XML/1998/namespace">',
            '<p xmlns="http://www.w3.org/1999/xhtml"/>',
            id="valid-xml-prefix",
        ),
        pytest.param('<p xmlns="">', '<p xmlns="http://www.w3.org/1999/xhtml"/>', id="empty-default-uri"),
        pytest.param('<p xmlns="urn:x">', '<p xmlns="http://www.w3.org/1999/xhtml"/>', id="html-default-uri"),
        pytest.param('<p xmlns:xlink="urn:x">', '<p xmlns="http://www.w3.org/1999/xhtml"/>', id="unused-xlink"),
    ],
)
def test_inner_xml_namespace_declaration_bindings(markup: str, expected: str) -> None:
    output = _parsed_inner_xml(markup)
    assert output == expected
    parse_xml(output)


_XML_NS: Final[str] = "http://www.w3.org/XML/1998/namespace"
_XMLNS_NS: Final[str] = "http://www.w3.org/2000/xmlns/"


@pytest.mark.parametrize(
    ("children", "expected"),
    [
        pytest.param([("p", {"xmlns:p": _XML_NS})], "<p/>", id="reserved-xml-uri"),
        pytest.param([("p", {"xmlns:p": _XMLNS_NS})], "<p/>", id="reserved-xmlns-uri"),
        pytest.param([("p", {"xmlns": _XML_NS})], "<p/>", id="default-xml-uri"),
        pytest.param([("p", {"xmlns": _XMLNS_NS})], "<p/>", id="default-xmlns-uri"),
        pytest.param([("p", {"xmlns": "urn:x\x01"})], "<p/>", id="invalid-default-uri-character"),
        pytest.param([("p", {"xmlns:1": "urn:x"})], "<p/>", id="invalid-prefix-name"),
        pytest.param([("p", {"xmlns:a:b": "urn:x", "a:b:c": "1"})], "<p/>", id="colon-in-prefix"),
        pytest.param([("p", {"xmlns:p": "urn:x\x01"})], "<p/>", id="invalid-prefix-uri-character"),
        pytest.param([("p", {"xmlns:p": ""})], "<p/>", id="empty-prefix-uri"),
        pytest.param([("p", {"xmlns:xmlns": "urn:x"})], "<p/>", id="xmlns-prefix"),
        pytest.param([("p", {"xmlns:xml": "urn:x"})], "<p/>", id="xml-prefix-other-uri"),
        pytest.param([("p", {"xmlns:xml": _XML_NS})], f'<p xmlns:xml="{_XML_NS}"/>', id="valid-xml-prefix"),
        pytest.param(
            [("p", {"xmlns:p": "urn:p", "b:c": "1", "p:d": "2"})], '<p xmlns:p="urn:p" p:d="2"/>', id="valid-prefix-uri"
        ),
        pytest.param([("p", {"xmlns": "urn:x"})], '<p xmlns="urn:x"/>', id="default-uri"),
        pytest.param(
            [("i", {"xmlns:q": "urn:q"}), ("p", {"q:a": "1"})],
            '<i xmlns:q="urn:q"/><p/>',
            id="declared-on-closed-sibling",
        ),
    ],
)
def test_built_inner_xml_namespace_declaration_bindings(
    children: list[tuple[str, dict[str, str]]], expected: str
) -> None:
    # Element() builds an element whose xmlns attributes declare once it is in an XML tree
    holder = parse_xml("<w/>").root
    assert holder is not None
    holder.append(Element("div", children=list(starmap(Element, children))))
    output = holder.children[0].inner_xml
    assert output == expected
    parse_xml(f"<r>{output}</r>")


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param('<p xmlns:p="urn:p" b:c="1" p:d="2">', "<p/>", id="prefix-uri"),
        pytest.param('<p xmlns="urn:x">', "<p/>", id="default-uri"),
        pytest.param('<p xmlns:xml="http://www.w3.org/XML/1998/namespace">', "<p/>", id="xml-prefix"),
        pytest.param('<i xmlns:q="urn:q"></i><p q:a="1">', "<i/><p/>", id="declared-on-closed-sibling"),
        pytest.param('<h:script xmlns:h="http://www.w3.org/1999/xhtml">x</h:script>', "x", id="prefixed-element"),
    ],
)
def test_moved_inner_xml_writes_no_html_namespace_attribute(markup: str, expected: str) -> None:
    assert _moved_inner_xml(markup) == expected


def _moved_inner_xml(markup: str) -> str:
    # the HTML parser fixed the namespaces of what it made, so an xmlns or xmlns:P attribute of it declares nothing in
    # the XML tree it moves into either
    holder = parse_xml("<w/>").root
    assert holder is not None
    holder.append(_fragment(f"<div>{markup}</div>", "div"))
    return holder.children[0].inner_xml


_WIDE: Final[str] = "".join(f' xmlns:p{index}="urn:p{index}"' for index in range(9))
_SCOPES: Final[tuple[pytest.ParameterSet, ...]] = (
    pytest.param(' xmlns:xlink="urn:o"', id="narrow-scope"),
    pytest.param(f' xmlns:xlink="urn:o"{_WIDE}', id="wide-scope"),
    pytest.param(_WIDE, id="wide-scope-without-xlink"),
)


@pytest.mark.parametrize("declarations", _SCOPES)
def test_moved_svg_subtree_copies_no_outer_xlink_binding_to_its_adjusted_attribute(declarations: str) -> None:
    # adjust foreign attributes put xlink:href in XLink, so the subtree's start tag needs no outer binding of the
    # prefix: the attribute's own element declares XLink
    holder = parse_xml(f"<r{declarations}><d/></r>").select_one("d")
    assert holder is not None
    holder.append(_fragment('<svg><a xlink:abcd="1" xlink:href="u"><g></g></a></svg>', "svg"))
    output = holder.serialize(_XML)
    assert "urn:o" not in output
    tree = ET.fromstring(output)  # ruff:ignore[suspicious-xml-element-tree-usage]  # our own serialized output
    links = [element.attrib for element in tree.iter() if element.tag.endswith("}a")]
    assert [link["{http://www.w3.org/1999/xlink}href"] for link in links] == ["u"]


def test_moved_xlink_named_element_takes_the_outer_xlink_binding() -> None:
    # HTML keeps xlink:foo as a tag name in no namespace, which only an attribute adjust foreign attributes put in XLink
    # would rebind, so the prefix resolves to what the XML tree binds it to
    holder = parse_xml('<w xmlns:xlink="urn:o"/>').root
    assert holder is not None
    holder.append(_fragment("<div><xlink:foo>t</xlink:foo></div>", "div"))
    assert holder.serialize(_XML) == '<w xmlns:xlink="urn:o"><div><xlink:foo>t</xlink:foo></div></w>'


@pytest.mark.parametrize("declarations", _SCOPES[:2])
def test_xml_subtree_copies_the_outer_bindings_an_html_element_between_leaves(declarations: str) -> None:
    # the moved element's xmlns attributes declare nothing, so the XML element below it reads the bindings from above
    holder = parse_xml(f'<r xmlns:abcde="urn:e"{declarations}><d/></r>').select_one("d")
    moved = _fragment('<div xmlns:xlink="urn:w" xmlns:abcde="urn:w"></div>', "div")
    assert holder is not None
    holder.append(moved)
    moved.append(_XML_E("x", {"xlink:t": "1", "abcde:u": "2"}))
    for output in (holder.serialize(_XML), moved.children[0].serialize(_XML)):
        assert "urn:w" not in output
        tree = ET.fromstring(output)  # ruff:ignore[suspicious-xml-element-tree-usage]  # our own serialized output
        assert [element.attrib for element in tree.iter() if element.tag == "x"] == [{"{urn:o}t": "1", "{urn:e}u": "2"}]


def test_inner_xml_rebinds_invalid_xlink_declaration() -> None:
    output = _parsed_inner_xml('<svg xmlns:xlink="" xlink:href="x"></svg>')
    assert output == (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="x"/>'
    )
    parse_xml(output)


@pytest.mark.parametrize(
    "uri",
    ["http://www.w3.org/XML/1998/namespace", "http://www.w3.org/2000/xmlns/"],
)
def test_xml_drops_reserved_default_namespace_after_mutation(uri: str) -> None:
    root = parse_xml("<r/>").root
    assert root is not None
    root.attrs["xmlns"] = uri
    assert root.serialize(_XML) == "<r/>"


def test_xml_rebinds_empty_xlink_namespace_after_mutation() -> None:
    root = parse_xml('<r xmlns:xlink="urn:old" xlink:href="v"/>').root
    assert root is not None
    root.attrs["xmlns:xlink"] = ""
    assert root.serialize(_XML) == '<r xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="v"/>'


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        pytest.param({"ü": "1"}, '<p xmlns="http://www.w3.org/1999/xhtml" ü="1"/>', id="non-ascii-start"),
        pytest.param({"data-ü": "1"}, '<p xmlns="http://www.w3.org/1999/xhtml" data-ü="1"/>', id="non-ascii-later"),
        pytest.param({"data-x": "1"}, '<p xmlns="http://www.w3.org/1999/xhtml" data-x="1"/>', id="ascii-name-kept"),
        pytest.param(
            {"aria-hidden": "1"},
            '<p xmlns="http://www.w3.org/1999/xhtml" aria-hidden="1"/>',
            id="eleven-char-name-not-a-declaration",
        ),
    ],
)
def test_inner_xml_keeps_valid_attribute_names(attributes: dict[str, str], expected: str) -> None:
    assert _inner_xml(Element("p", attributes)) == expected


@pytest.mark.parametrize(
    ("html", "selector", "inner", "outer"),
    [
        pytest.param(
            "<div><p>hi</p><span>x</span></div>",
            "div",
            "<p>hi</p><span>x</span>",
            "<div><p>hi</p><span>x</span></div>",
            id="children-only",
        ),
        pytest.param("<p>x</p>", "p", "x", "<p>x</p>", id="leaf-text-child"),
        pytest.param("<br>", "br", "", "<br>", id="void-has-no-children"),
    ],
)
def test_inner_html(html: str, selector: str, inner: str, outer: str) -> None:
    node = _one(html, selector)
    assert (node.inner_html, node.html) == (inner, outer)


def test_whatwg_attribute_escapes_angles() -> None:
    # a literal `<` or `>` in an attribute can become markup after a reparse through foreign content or <noscript>
    anchor = _one('<a title="a&amp;b&lt;c&gt;d&quot;e&nbsp;f">t</a>', "a")
    assert anchor.html == '<a title="a&amp;b&lt;c&gt;d&quot;e&nbsp;f">t</a>'


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(Html(), id="default"),
        pytest.param(Html(layout=Minify()), id="minify"),
        pytest.param(Html(layout=Indent()), id="indent"),
    ],
)
def test_attribute_angle_brackets_do_not_become_markup_on_reparse(options: Html) -> None:
    # the input holds no <b>: in foreign content <style> is an ordinary element and the markup stays in the attribute,
    # but a reparse of unescaped output reads that <style> as raw text, which the attribute's `</style>` then closes
    source = '<math><mtext><table><mglyph><svg><mtext><style><a title="</style><b>x</b>">'
    out = parse_fragment(source, "body").serialize(options, inner=True)
    assert parse_fragment(out, "body").select("b") == []


def test_whatwg_text_keeps_a_literal_quote() -> None:
    assert _one("<p>say &quot;hi&quot;</p>", "p").inner_html == 'say "hi"'


def test_default_formatter_keeps_non_ascii_literal() -> None:
    assert _one("<p>café &amp; résumé&nbsp;x</p>", "p").inner_html == "café &amp; résumé&nbsp;x"


@pytest.mark.parametrize(
    ("html", "selector", "formatter", "expected"),
    [
        pytest.param(
            "<p>a&amp;b&lt;c&gt;d&nbsp;e</p>",
            "p",
            Formatter.MINIMAL,
            "<p>a&amp;b&lt;c&gt;d\xa0e</p>",
            id="minimal-text",
        ),
        pytest.param(
            '<a title="a&lt;b&quot;c&nbsp;d">t</a>',
            "a",
            Formatter.MINIMAL,
            '<a title="a&lt;b&quot;c\xa0d">t</a>',
            id="minimal-attribute",
        ),
        pytest.param(
            "<p>café &amp; résumé&nbsp;x</p>",
            "p",
            Formatter.NAMED_ENTITIES,
            "<p>caf&eacute; &amp; r&eacute;sum&eacute;&nbsp;x</p>",
            id="named-uses-html-names",
        ),
        pytest.param("<p>ab12</p>", "p", Formatter.NAMED_ENTITIES, "<p>ab12</p>", id="named-keeps-unnamed"),
        pytest.param(
            "<p>é&amp;😀\u03b1a</p>",
            "p",
            Formatter.NAMED_ENTITIES,
            "<p>&eacute;&amp;😀&alpha;a</p>",
            id="named-mixed-text",
        ),
        pytest.param("<p>a&#xd;b</p>", "p", Formatter.WHATWG, "<p>a&#13;b</p>", id="whatwg-carriage-return"),
        pytest.param("<p>a&#xd;b</p>", "p", Formatter.MINIMAL, "<p>a&#13;b</p>", id="minimal-carriage-return"),
        pytest.param("<p>a&#xd;b</p>", "p", Formatter.NAMED_ENTITIES, "<p>a&#13;b</p>", id="named-carriage-return"),
        pytest.param(
            '<a title="a&#xd;b">t</a>',
            "a",
            Formatter.NAMED_ENTITIES,
            '<a title="a&#13;b">t</a>',
            id="named-attribute-carriage-return",
        ),
        pytest.param(
            '<p title="é&amp;😀\u03b1a">x</p>',
            "p",
            Formatter.NAMED_ENTITIES,
            '<p title="&eacute;&amp;😀&alpha;a">x</p>',
            id="named-mixed-attribute",
        ),
        pytest.param(
            "<p>a&lt;b&gt;c&quot;d&amp;e</p>",
            "p",
            Formatter.NAMED_ENTITIES,
            "<p>a&lt;b&gt;c&quot;d&amp;e</p>",
            id="named-escapes-structural-ascii",
        ),
        # a C1 control below the table and an astral emoji above it have no named
        # reference, so they stay literal (exercising both ends of the table search)
        pytest.param(
            "<p>\x85\U0001f600</p>",
            "p",
            Formatter.NAMED_ENTITIES,
            "<p>\x85\U0001f600</p>",
            id="named-passes-unnamed-non-ascii",
        ),
        # HTML5 decodes &lang;/&rang; to U+27E8/U+27E9, not HTML4's U+2329/U+232A
        pytest.param("<p>〈〉</p>", "p", Formatter.NAMED_ENTITIES, "<p>〈〉</p>", id="named-keeps-html4-angles"),
        pytest.param("<p>⟨⟩</p>", "p", Formatter.NAMED_ENTITIES, "<p>&lang;&rang;</p>", id="named-html5-angles"),
    ],
)
def test_formatter_serialize(html: str, selector: str, formatter: Formatter, expected: str) -> None:
    assert _one(html, selector).serialize(Html(formatter=formatter)) == expected


_QUOTED_TITLE_LINK: Final[str] = '<a title="x&quot; data-y=&quot;1" href="/">hi</a>'


@pytest.mark.parametrize(
    ("layout", "expected"),
    [
        pytest.param(Indent(), _QUOTED_TITLE_LINK, id="indent"),
        # minify picks the quote the value lacks, so the double quotes stay literal
        pytest.param(Minify(), "<a title='x\" data-y=\"1' href=/>hi</a>", id="minify"),
    ],
)
def test_minimal_formatter_escapes_quote_in_attribute_under_layout(layout: Indent | Minify, expected: str) -> None:
    link = _one(_QUOTED_TITLE_LINK, "a")
    assert link.serialize(Html(layout=layout, formatter=Formatter.MINIMAL)) == expected


def test_minimal_formatter_stream_escapes_quote_in_attribute() -> None:
    link = _one(_QUOTED_TITLE_LINK, "a")
    assert "".join(link.serialize_iter(Html(formatter=Formatter.MINIMAL))) == _QUOTED_TITLE_LINK


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("ab", "ab", id="ascii"),
        pytest.param("caf\xe9 " * 64, "caf&eacute; " * 64, id="latin1-outgrows-twice-the-input"),
        pytest.param("\u03b1\u2211" * 64, "&alpha;&sum;" * 64, id="wide"),
    ],
)
@pytest.mark.parametrize(
    ("layout", "tail"),
    [pytest.param(None, "</p></body></html>", id="compact"), pytest.param(Minify(), "", id="minify")],
)
def test_named_entities_serialize_whole_document(text: str, expected: str, layout: Minify | None, tail: str) -> None:
    html = parse(f"<p>{text}</p>").serialize(Html(layout=layout, formatter=Formatter.NAMED_ENTITIES))
    assert html.endswith(f"<p>{expected}{tail}")


def test_named_entities_reparse_to_the_same_text() -> None:
    text: Final[str] = f"{''.join(chr(codepoint) for codepoint in sorted(codepoint2name))}⟨⟩"
    node: Final[Element] = Element("p", children=[Text(text)])
    reparsed: Final[list[Element]] = parse(node.serialize(Html(formatter=Formatter.NAMED_ENTITIES))).select("p")
    assert [paragraph.text for paragraph in reparsed] == [text]


@pytest.mark.parametrize(
    ("html", "selector", "indent", "expected"),
    [
        pytest.param(
            "<ul><li>a</li><li>b</li></ul>",
            "ul",
            2,
            "<ul>\n  <li>a</li>\n  <li>b</li>\n</ul>",
            id="int-pretty-prints",
        ),
        pytest.param("<div><p>x</p></div>", "div", "\t", "<div>\n\t<p>x</p>\n</div>", id="str-unit-verbatim"),
        pytest.param("<div><p>x</p></div>", "div", 0, "<div>\n<p>x</p>\n</div>", id="zero-newlines-no-indent"),
        pytest.param("<div></div>", "div", 2, "<div></div>", id="empty-element-one-line"),
        pytest.param("<p><br></p>", "p", 2, "<p><br></p>", id="void-element"),
        pytest.param("<frameset><frame>", "frameset", 2, "<frameset>\n  <frame>\n</frameset>", id="void-frame"),
        pytest.param("<div><pre>\n\nkeep</pre></div>", "div", 2, "<div>\n  <pre>\n\nkeep</pre>\n</div>", id="raw-pre"),
        pytest.param("<div><script>a<b</script></div>", "div", 2, "<div><script>a<b</script></div>", id="raw-script"),
        pytest.param(
            "<template><p>x</p></template>",
            "template",
            2,
            "<template><p>x</p></template>",
            id="template-content",
        ),
        # a foreign element is laid out like any non-void element, not preserved
        pytest.param(
            "<svg><circle r=1></circle></svg>", "svg", 2, '<svg>\n  <circle r="1"></circle>\n</svg>', id="foreign"
        ),
        # plain content (no leading newline) so the element-name test, not the
        # leading-newline rule, drives the decision to preserve
        pytest.param("<div><pre>plain</pre></div>", "div", 2, "<div>\n  <pre>plain</pre>\n</div>", id="preserve-pre"),
        pytest.param(
            "<div><textarea>x</textarea></div>",
            "div",
            2,
            "<div><textarea>x</textarea></div>",
            id="preserve-textarea",
        ),
        pytest.param(
            "<div><listing>a b</listing></div>",
            "div",
            2,
            "<div>\n  <listing>a b</listing>\n</div>",
            id="preserve-listing",
        ),
    ],
)
def test_serialize_indent(html: str, selector: str, indent: int | str, expected: str) -> None:
    assert _one(html, selector).serialize(Html(layout=Indent(indent))) == expected


def test_serialize_without_layout_is_compact() -> None:
    assert _one("<div><p>x</p></div>", "div").serialize(Html()) == "<div><p>x</p></div>"


# the parser drops one newline after <pre>; serialization restores it so a
# two-newline source round-trips, while plain content is left unchanged
@pytest.mark.parametrize(
    ("html", "selector", "expected"),
    [
        pytest.param("<pre>\n\nkeep</pre>", "pre", "<pre>\n\nkeep</pre>", id="pre-double-newline"),
        pytest.param(
            "<textarea>\n\nx</textarea>", "textarea", "<textarea>\n\nx</textarea>", id="textarea-double-newline"
        ),
        pytest.param("<listing>\n\ny</listing>", "listing", "<listing>\n\ny</listing>", id="listing-double-newline"),
        pytest.param("<pre>plain</pre>", "pre", "<pre>plain</pre>", id="no-leading-newline"),
        pytest.param("<pre><span>x</span></pre>", "pre", "<pre><span>x</span></pre>", id="non-text-first-child"),
        pytest.param("<pre></pre>", "pre", "<pre></pre>", id="empty"),
    ],
)
def test_pre_leading_newline_rule(html: str, selector: str, expected: str) -> None:
    assert _one(html, selector).html == expected


def test_pretty_document_includes_doctype_and_comment() -> None:
    pretty = parse("<!DOCTYPE html><!--c--><title>t").serialize(Html(layout=Indent(2)))
    assert pretty.startswith("<!DOCTYPE html>\n<!--c-->\n<html>\n  <head>")


def test_default_serialize_matches_html() -> None:
    div = _one("<div><p>hi</p></div>", "div")
    assert div.serialize() == div.html  # WHATWG, compact


def test_indent_defaults_to_two_spaces() -> None:
    assert Indent().unit == "  "


def test_indent_int_and_str_units() -> None:
    assert Indent(4).unit == "    "
    assert Indent("\t").unit == "\t"
    assert not Indent(0).unit


def test_indent_repr() -> None:
    assert repr(Indent(2)) == "Indent('  ')"


def test_indent_equality_and_hash() -> None:
    assert Indent(2) == Indent("  ")
    assert Indent(2) != Indent(4)
    assert Indent(2) != "Indent(2)"
    assert (Indent(2) == 3) is False
    assert hash(Indent(2)) == hash(Indent("  "))


def test_indent_tag_options_are_snapshots() -> None:
    blocks = ["X-Ä", "x-Ä"]
    layout = Indent(default_block=True, block_tags=blocks, inline_tags=iter(["SPAN"]))
    blocks.clear()
    assert (layout.default_block, layout.block_tags, layout.inline_tags) == (
        True,
        frozenset({"x-Ä"}),
        frozenset({"span"}),
    )


@pytest.mark.parametrize(
    ("layout", "expected"),
    [
        pytest.param(
            Indent(default_block=True, block_tags={"x-card"}, inline_tags={"span"}),
            "Indent('  ', default_block=True, block_tags=frozenset({'x-card'}), inline_tags=frozenset({'span'}))",
            id="inferred",
        ),
        pytest.param(
            Indent(inline_tags={"span"}),
            "Indent('  ', default_block=False, block_tags=frozenset(), inline_tags=frozenset({'span'}))",
            id="default",
        ),
    ],
)
def test_indent_tag_options_in_repr(layout: Indent, expected: str) -> None:
    assert repr(layout) == expected


def test_indent_tag_options_in_equality_and_hash() -> None:
    assert len({Indent(block_tags=["X-PANEL", "x-list"]), Indent(block_tags=["X-LIST", "x-panel"])}) == 1


@pytest.mark.parametrize(
    "layout",
    [
        pytest.param(Indent(default_block=True), id="mode"),
        pytest.param(Indent(block_tags=["x-panel"]), id="block-tags"),
        pytest.param(Indent(inline_tags=["x-panel"]), id="inline-tags"),
    ],
)
def test_indent_tag_options_affect_equality(layout: Indent) -> None:
    assert layout != Indent()


@pytest.mark.parametrize(
    "make_layout",
    [
        pytest.param(lambda: Indent(block_tags="span"), id="bare-string"),
        pytest.param(
            lambda: Indent(block_tags=17),  # ty: ignore[invalid-argument-type]  # exercise the native constructor
            id="non-iterable",
        ),
        pytest.param(
            lambda: Indent(inline_tags=["p", 17]),  # ty: ignore[invalid-argument-type]  # exercise an invalid item
            id="non-string-item",
        ),
    ],
)
def test_indent_rejects_invalid_tag_collections(make_layout: Callable[[], Indent]) -> None:
    with pytest.raises(TypeError):
        make_layout()


def test_indent_rejects_conflicting_tag_overrides() -> None:
    with pytest.raises(ValueError, match="block_tags and inline_tags must be disjoint"):
        Indent(block_tags=["X-PANEL"], inline_tags=["x-panel"])


def test_indent_unorderable() -> None:
    with pytest.raises(TypeError):
        _ = Indent(2) < Indent(4)  # ty: ignore[unsupported-operator]  # ordering is unsupported on purpose


def test_indent_not_equal_same_length() -> None:
    # same unit length, different content: forces the value comparison, not the length shortcut
    assert Indent(" ") != Indent("\t")


def test_indent_rejects_extra_positional() -> None:
    with pytest.raises(TypeError):
        Indent(2, 4)  # ty: ignore[too-many-positional-arguments]  # takes one argument


@pytest.mark.parametrize(
    ("html", "selector", "call", "expected"),
    [
        pytest.param("<p>café</p>", "p", lambda node: node.encode(), "<p>café</p>".encode(), id="defaults-to-utf8"),
        pytest.param(
            "<p>café</p>",
            "p",
            lambda node: node.encode("ascii", Html(formatter=Formatter.NAMED_ENTITIES)),
            b"<p>caf&eacute;</p>",
            id="ascii-with-named-entities",
        ),
        pytest.param(
            "<div><p>x</p></div>",
            "div",
            lambda node: node.encode(options=Html(layout=Indent(2))),
            b"<div>\n  <p>x</p>\n</div>",
            id="honours-indent",
        ),
    ],
)
def test_encode(html: str, selector: str, call: Callable[[Node], bytes], expected: bytes) -> None:
    assert call(_one(html, selector)) == expected


@pytest.mark.parametrize(
    ("html", "kwargs", "exception"),
    [
        pytest.param("<p>x</p>", {"encoding": "not-a-codec"}, LookupError, id="unknown-encoding"),
        pytest.param(
            "<p>\x1b</p>", {"encoding": "iso-2022-not-a-codec"}, LookupError, id="unknown-encoding-shift-code"
        ),
        # the default WHATWG formatter keeps é literal, so ascii cannot represent it
        pytest.param("<p>café</p>", {"encoding": "ascii"}, UnicodeEncodeError, id="unencodable-character"),
    ],
)
def test_encode_raises(html: str, kwargs: dict[str, str], exception: type[Exception]) -> None:
    with pytest.raises(exception):
        _one(html, "p").encode(**kwargs)  # ty: ignore[invalid-argument-type]  # object-typed kwargs


@pytest.mark.parametrize(
    ("call", "exception", "match"),
    [
        pytest.param(
            lambda node: node.serialize(Html(formatter="whatwg")),  # ty: ignore[invalid-argument-type]  # pass a non-Formatter to test serialize rejects it
            TypeError,
            "Formatter",
            id="serialize-non-formatter",
        ),
        pytest.param(
            lambda node: node.serialize(Html(layout=Indent(1.5))),  # ty: ignore[invalid-argument-type]  # pass a non-int/str to test Indent rejects it
            TypeError,
            "indent",
            id="indent-bad-type",
        ),
        pytest.param(
            lambda node: node.serialize(Html(layout=Indent(-1))), ValueError, "negative", id="indent-negative"
        ),
        pytest.param(
            lambda node: node.serialize(Html(layout="whatwg")),  # ty: ignore[invalid-argument-type]  # pass a non-layout to test serialize rejects it
            TypeError,
            "layout",
            id="serialize-bad-layout",
        ),
        pytest.param(
            lambda node: node.encode(options=Html(formatter="whatwg")),  # ty: ignore[invalid-argument-type]  # pass a non-Formatter to test encode rejects it
            TypeError,
            "Formatter",
            id="encode-non-formatter",
        ),
    ],
)
def test_serialize_encode_argument_validation(
    call: Callable[[Node], object], exception: type[Exception], match: str | None
) -> None:
    with pytest.raises(exception, match=match):
        call(_one("<p>x</p>", "p"))


def test_explicit_none_is_the_default() -> None:
    node = _one("<div><p>hi</p></div>", "div")
    assert node.serialize(None) == node.serialize()
    assert node.encode("utf-8", None) == node.encode()


def test_serialize_options_must_be_an_html() -> None:
    with pytest.raises(TypeError, match="options must be a Html"):
        _one("<p>x</p>", "p").serialize(object())  # ty: ignore[invalid-argument-type]  # pass a non-Html to test the type error


def test_encode_options_must_be_an_html() -> None:
    with pytest.raises(TypeError, match="options must be a Html"):
        _one("<p>x</p>", "p").encode("utf-8", object())  # ty: ignore[invalid-argument-type]  # pass a non-Html to test the type error


def test_serialize_rejects_extra_positional() -> None:
    with pytest.raises(TypeError):
        _one("<p>x</p>", "p").serialize(Html(), Html())  # ty: ignore[too-many-positional-arguments]  # a second arg is rejected


def test_encode_rejects_extra_positional() -> None:
    with pytest.raises(TypeError):
        _one("<p>x</p>", "p").encode("utf-8", Html(), "extra")  # ty: ignore[too-many-positional-arguments]  # a third arg is rejected


def test_serialize_propagates_a_raising_truthiness() -> None:
    # the Html bool fields are read with PyObject_IsTrue, so a value whose __bool__
    # raises surfaces the error instead of being silently coerced
    class _Boom:
        def __bool__(self) -> bool:
            msg = "boom"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        _one("<p>x</p>", "p").serialize(Html(sort_attributes=_Boom()))  # ty: ignore[invalid-argument-type]  # a raising __bool__ on purpose


@pytest.mark.parametrize(
    ("member", "value"),
    [
        pytest.param(Formatter.WHATWG, "whatwg", id="whatwg"),
        pytest.param(Formatter.MINIMAL, "minimal", id="minimal"),
        pytest.param(Formatter.NAMED_ENTITIES, "named", id="named"),
    ],
)
def test_formatter_members(member: Formatter, value: str) -> None:
    assert member.value == value


@pytest.mark.parametrize(
    ("markup", "selector", "expected"),
    [
        pytest.param("<p z=1 a=2 m=3>x", "p", '<p a="2" m="3" z="1">x</p>', id="three-attrs"),
        pytest.param("<p a=1>x", "p", '<p a="1">x</p>', id="single-attr-unchanged"),
        pytest.param("<p>x", "p", "<p>x</p>", id="no-attrs-unchanged"),
        pytest.param("<input name=q value=1>", "input", '<input name="q" value="1">', id="void-element"),
    ],
)
def test_sort_attributes_orders_by_name(markup: str, selector: str, expected: str) -> None:
    node: Final[Element | None] = parse(markup).select_one(selector)
    assert node is not None
    assert node.serialize(Html(sort_attributes=True)) == expected


def test_sort_attributes_off_keeps_source_order() -> None:
    node: Final[Element | None] = parse("<p z=1 a=2>x").select_one("p")
    assert node is not None
    assert node.serialize() == '<p z="1" a="2">x</p>'


@pytest.mark.parametrize("tag", ["pre", "textarea", "listing"])
def test_serialize_empty_leading_text(tag: str) -> None:
    element: Final[Element] = Element(tag, children=[Text("")])
    assert element.serialize() == f"<{tag}></{tag}>"


@pytest.mark.parametrize("tag", ["pre", "textarea", "listing"])
def test_serialize_cleared_leading_text(tag: str) -> None:
    text: Final[Text] = Text("x")
    element: Final[Element] = Element(tag, children=[text])
    text.data = ""
    assert element.serialize() == f"<{tag}></{tag}>"


@pytest.mark.parametrize(
    ("attrs", "expected"),
    [
        pytest.param({"ab": "1", "a": "2"}, '<x a="2" ab="1"></x>', id="prefix-name-after-longer"),
        pytest.param({"a": "1", "ab": "2"}, '<x a="1" ab="2"></x>', id="prefix-name-before-longer"),
    ],
)
def test_sort_attributes_orders_prefix_names(attrs: dict[str, str], expected: str) -> None:
    assert Element("x", attrs).serialize(Html(sort_attributes=True)) == expected


@pytest.mark.parametrize("count", [8, 64, 65, 1024])
@pytest.mark.parametrize(
    "ordered",
    [pytest.param(lambda names: names, id="sorted"), pytest.param(lambda names: list(reversed(names)), id="reversed")],
)
@pytest.mark.parametrize(
    ("xml", "declared"), [pytest.param(False, "", id="html"), pytest.param(True, _XHTML, id="xml")]
)
@pytest.mark.parametrize(
    "render",
    [
        pytest.param(lambda element, options: element.serialize(options), id="serialize"),
        pytest.param(lambda element, options: element.encode(options=options).decode(), id="encode"),
    ],
)
def test_sort_attributes_by_width(
    count: int,
    ordered: Callable[[list[str]], list[str]],
    *,
    xml: bool,
    declared: str,
    render: Callable[[Element, Html], str],
) -> None:
    names: Final[list[str]] = sorted(f"a{index}" for index in range(count))
    element: Final[Element] = Element("x", dict.fromkeys(ordered(names), ""), children=[Text("x")])
    result: Final[str] = render(element, Html(xml=xml, sort_attributes=True))
    assert result == f"""<x{declared} {" ".join(f'{name}=""' for name in names)}>x</x>"""


def test_sort_attributes_composes_with_indent() -> None:
    node: Final[Element | None] = parse("<p z=1 a=2>x").select_one("p")
    assert node is not None
    assert node.serialize(Html(layout=Indent(2), sort_attributes=True)) == '<p a="2" z="1">x</p>'


def test_sort_attributes_composes_with_minify() -> None:
    node: Final[Element | None] = parse("<p z=1 a=2>x").select_one("p")
    assert node is not None
    assert node.serialize(Html(layout=Minify(), sort_attributes=True)) == "<p a=2 z=1>x</p>"


def test_meta_charset_injects_into_empty_head() -> None:
    out: Final[str] = parse("<p>x").serialize(Html(meta_charset=True))
    assert out == '<html><head><meta charset="utf-8"></head><body><p>x</p></body></html>'


def test_meta_charset_injects_before_existing_head_content() -> None:
    out: Final[str] = parse("<link rel=icon>").serialize(Html(meta_charset=True))
    assert out == '<html><head><meta charset="utf-8"><link rel="icon"></head><body></body></html>'


def test_meta_charset_normalizes_existing_charset_meta() -> None:
    out: Final[str] = parse("<meta charset=ascii>").serialize(Html(meta_charset=True))
    assert out == '<html><head><meta charset="utf-8"></head><body></body></html>'


def test_meta_charset_keeps_other_attributes_on_charset_meta() -> None:
    out: Final[str] = parse("<meta charset=ascii id=enc>").serialize(Html(meta_charset=True))
    assert out == '<html><head><meta charset="utf-8" id="enc"></head><body></body></html>'


def test_meta_charset_normalizes_http_equiv_content_type() -> None:
    out: Final[str] = parse('<meta http-equiv=content-type content="text/html; charset=ascii">').serialize(
        Html(meta_charset=True)
    )
    expected: Final[str] = '<html><head><meta http-equiv="content-type" content="text/html; charset=utf-8">'
    assert out.startswith(expected)
    assert out.count("charset=") == 1


def test_meta_charset_matches_mixed_case_http_equiv_value() -> None:
    out: Final[str] = parse('<meta http-equiv="Content-Type" content="text/html; charset=ascii">').serialize(
        Html(meta_charset=True)
    )
    expected: Final[str] = '<html><head><meta http-equiv="Content-Type" content="text/html; charset=utf-8">'
    assert out.startswith(expected)
    assert out.count("charset=") == 1


def test_meta_charset_ignores_unrelated_http_equiv() -> None:
    out: Final[str] = parse('<meta http-equiv=refresh content="5">').serialize(Html(meta_charset=True))
    assert out.startswith('<html><head><meta charset="utf-8"><meta http-equiv="refresh" content="5">')


def test_meta_charset_ignores_http_equiv_content_type_without_content() -> None:
    out: Final[str] = parse("<meta http-equiv=content-type>").serialize(Html(meta_charset=True))
    assert out.startswith('<html><head><meta charset="utf-8"><meta http-equiv="content-type">')


@pytest.mark.parametrize(
    "equiv",
    [
        pytest.param("content", id="shorter-prefix"),
        pytest.param("content-type-x", id="longer-than-label"),
    ],
)
def test_meta_charset_http_equiv_label_mismatch_injects(equiv: str) -> None:
    out: Final[str] = parse(f'<meta http-equiv="{equiv}" content="x">').serialize(Html(meta_charset=True))
    assert out.startswith('<html><head><meta charset="utf-8">')


def test_meta_charset_ignores_meta_without_charset_or_http_equiv() -> None:
    out: Final[str] = parse('<meta name=viewport content="width=1">').serialize(Html(meta_charset=True))
    assert out.startswith('<html><head><meta charset="utf-8"><meta name="viewport" content="width=1">')


def test_meta_charset_keeps_seven_char_attr_on_charset_meta() -> None:
    out: Final[str] = parse('<meta charset=ascii content="x">').serialize(Html(meta_charset=True))
    assert out.startswith('<html><head><meta charset="utf-8" content="x">')


def test_meta_charset_keeps_seven_char_attr_on_content_type_meta() -> None:
    out: Final[str] = parse('<meta http-equiv=content-type content="text/html" enabled="x">').serialize(
        Html(meta_charset=True)
    )
    assert out.startswith('<html><head><meta http-equiv="content-type" content="text/html; charset=utf-8" enabled="x">')


def test_meta_charset_with_indent_leaves_foreign_element() -> None:
    out: Final[str] = parse("<svg></svg>").serialize(Html(layout=Indent(2), meta_charset=True))
    assert '<meta charset="utf-8">' in out
    assert "<svg></svg>" in out


def test_meta_charset_skips_non_element_head_children() -> None:
    out: Final[str] = parse("<head><!--note--><title>t").serialize(Html(meta_charset=True))
    assert out == ('<html><head><meta charset="utf-8"><!--note--><title>t</title></head><body></body></html>')


def test_meta_charset_off_injects_nothing() -> None:
    assert parse("<p>x").serialize() == "<html><head></head><body><p>x</p></body></html>"


def test_meta_charset_no_head_is_a_no_op() -> None:
    node: Final[Element | None] = parse("<p id=a>x").select_one("p")
    assert node is not None
    assert node.serialize(Html(meta_charset=True)) == '<p id="a">x</p>'


def test_meta_charset_leaves_foreign_elements_untouched() -> None:
    node: Final[Element | None] = parse("<svg><circle r=5></circle></svg>").select_one("svg")
    assert node is not None
    assert node.serialize(Html(meta_charset=True)) == '<svg><circle r="5"></circle></svg>'


def test_meta_charset_reparses_to_one_declaration() -> None:
    out: Final[str] = parse("<title>t").serialize(Html(meta_charset=True))
    metas: Final[list[Element]] = parse(out).select("meta")
    assert len(metas) == 1
    assert metas[0].attrs["charset"] == "utf-8"


def test_meta_charset_with_indent_indents_injected_meta() -> None:
    out: Final[str] = parse("<p>x").serialize(Html(layout=Indent(2), meta_charset=True))
    assert out == (
        '<html>\n  <head>\n    <meta charset="utf-8">\n  </head>\n  <body>\n    <p>x</p>\n  </body>\n</html>'
    )


def test_meta_charset_with_indent_non_empty_head() -> None:
    out: Final[str] = parse("<link rel=icon>").serialize(Html(layout=Indent(2), meta_charset=True))
    assert out == (
        '<html>\n  <head>\n    <meta charset="utf-8">\n    <link rel="icon">\n  </head>\n  <body></body>\n</html>'
    )


def test_meta_charset_with_indent_normalizes_existing_meta() -> None:
    out: Final[str] = parse("<meta charset=ascii>").serialize(Html(layout=Indent(2), meta_charset=True))
    assert out == ('<html>\n  <head>\n    <meta charset="utf-8">\n  </head>\n  <body></body>\n</html>')


def test_meta_charset_with_minify_injects() -> None:
    out: Final[str] = parse("<title>t").serialize(Html(layout=Minify(), meta_charset=True))
    assert out.startswith('<meta charset="utf-8">')
    metas: Final[list[Element]] = parse(out).select("meta")
    assert len(metas) == 1
    assert metas[0].attrs["charset"] == "utf-8"


def test_meta_charset_with_minify_normalizes_existing_meta() -> None:
    out: Final[str] = parse("<meta charset=ascii><title>t").serialize(Html(layout=Minify(), meta_charset=True))
    metas: Final[list[Element]] = parse(out).select("meta")
    assert len(metas) == 1
    assert metas[0].attrs["charset"] == "utf-8"
    assert 'charset="utf-8"' in out


def test_encode_meta_charset_uses_target_encoding() -> None:
    out: Final[bytes] = parse("<p>x").encode("iso-8859-1", Html(meta_charset=True))
    assert out == ('<html><head><meta charset="windows-1252"></head><body><p>x</p></body></html>'.encode("latin-1"))


@pytest.mark.parametrize("encoding", [pytest.param("latin-1", id="latin-1"), pytest.param("iso-8859-1", id="alias")])
@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<p>\x80</p>", id="text-first-c1"),
        pytest.param("<p>\x85</p>", id="text-ellipsis-slot"),
        pytest.param("<p>\x9f</p>", id="text-last-c1"),
        pytest.param('<p title="\x85">x</p>', id="attribute-value"),
        pytest.param("<!--\x85--><p>x</p>", id="comment"),
    ],
)
def test_encode_meta_charset_refuses_c1_controls_under_windows_1252(markup: str, encoding: str) -> None:
    with pytest.raises(ValueError, match="windows-1252"):
        parse(markup).encode(encoding, Html(meta_charset=True))


@pytest.mark.parametrize(
    "character",
    [
        pytest.param("\x81", id="unassigned-81"),
        pytest.param("\x8d", id="unassigned-8d"),
        pytest.param("\x8f", id="unassigned-8f"),
        pytest.param("\x90", id="unassigned-90"),
        pytest.param("\x9d", id="unassigned-9d"),
    ],
)
def test_encode_meta_charset_keeps_c1_windows_1252_reads_back(character: str) -> None:
    # windows-1252 maps these five bytes to the same C1 code points, so the declared label reads them back as written
    out: Final[bytes] = parse(f"<p>{character}</p>").encode("latin-1", Html(meta_charset=True))
    assert out == f'<html><head><meta charset="windows-1252"></head><body><p>{character}</p></body></html>'.encode(
        "latin-1"
    )


@pytest.mark.parametrize("encoding", [pytest.param("iso-8859-9", id="latin5"), pytest.param("latin5", id="alias")])
def test_encode_meta_charset_refuses_c1_under_windows_1254(encoding: str) -> None:
    # the WHATWG label of ISO-8859-9 is windows-1254, which reads 0x85 as an ellipsis
    with pytest.raises(ValueError, match="windows-1254"):
        parse("<p>\x85</p>").encode(encoding, Html(meta_charset=True))


@pytest.mark.parametrize(
    ("encoding", "character", "label"),
    [
        pytest.param("koi8-u", "\u255d", "KOI8-U", id="koi8-u-box-drawing"),
        pytest.param("tis-620", "\x80", "windows-874", id="tis-620-windows-874"),
        pytest.param("big5", "\u3040", "Big5", id="big5-hiragana"),
        pytest.param("cp932", "\uf8f1", "Shift_JIS", id="cp932-user-defined"),
    ],
)
def test_encode_meta_charset_refuses_a_character_the_declared_label_has_no_byte_for(
    encoding: str, character: str, label: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(f"meta_charset cannot declare {label}")):
        parse(f"<p>{character}</p>").encode(encoding, Html(meta_charset=True))


@pytest.mark.parametrize(
    ("codec", "character", "label"),
    [
        pytest.param("big5", "\u0401", "Big5", id="big5-cyrillic"),
        pytest.param("big5", "\U00020021", "Big5", id="big5-plane-two"),
        pytest.param("euc_kr", "\uac02", "EUC-KR", id="euc-kr-hangul"),
        pytest.param("gb18030", "\u1e3f", "gb18030", id="gb18030-four-byte"),
        pytest.param("gb18030", "\U0001f600", "gb18030", id="gb18030-astral"),
        pytest.param("gb2312", "\u20ac", "GBK", id="gbk-euro"),
        pytest.param("shift_jis", "\ue000", "Shift_JIS", id="shift-jis-private-use"),
        pytest.param("shift_jis", "\uff61", "Shift_JIS", id="shift-jis-half-width-katakana"),
        pytest.param("euc_jp", "\u01ce", "EUC-JP", id="euc-jp-jis0212"),
        pytest.param("euc_jp", "\uff61", "EUC-JP", id="euc-jp-half-width-katakana"),
    ],
)
def test_encode_meta_charset_writes_bytes_the_declared_label_reads_back(codec: str, character: str, label: str) -> None:
    doc: Final[Document] = parse(parse(f"<p>{character}</p>").encode(codec, Html(meta_charset=True)))
    paragraph: Final[Element | None] = doc.find("p")
    assert paragraph is not None
    assert (doc.encoding, paragraph.text) == (label, character)


_TWO_BYTE_SEQUENCES: Final[list[bytes]] = [
    bytes([lead, trail]) for lead in range(0x81, 0xFF) for trail in range(0x40, 0xFF, 5)
]
_ISO_2022_JP_SEQUENCES: Final[list[bytes]] = [
    b"\x1b$B" + bytes([lead, trail]) + b"\x1b(B" for lead in range(0x21, 0x7F, 3) for trail in range(0x21, 0x7F, 3)
]
_SINGLE_BYTE_SEQUENCES: Final[list[bytes]] = [bytes([byte]) for byte in range(0x80, 0x100)]


@pytest.mark.parametrize(
    ("codec", "decoder", "label", "sequences"),
    [
        pytest.param("big5", "whatwg-big5", "Big5", _TWO_BYTE_SEQUENCES, id="big5"),
        pytest.param("euc_kr", "whatwg-euc-kr", "EUC-KR", _TWO_BYTE_SEQUENCES, id="euc-kr"),
        pytest.param("gb18030", "whatwg-gb18030", "gb18030", _TWO_BYTE_SEQUENCES, id="gb18030"),
        pytest.param("gb2312", "whatwg-gbk", "GBK", _TWO_BYTE_SEQUENCES, id="gbk"),
        pytest.param("shift_jis", "whatwg-shift_jis", "Shift_JIS", _TWO_BYTE_SEQUENCES, id="shift-jis"),
        pytest.param("euc_jp", "whatwg-euc-jp", "EUC-JP", _TWO_BYTE_SEQUENCES, id="euc-jp"),
        pytest.param("iso2022_jp", "whatwg-iso-2022-jp", "ISO-2022-JP", _ISO_2022_JP_SEQUENCES, id="iso-2022-jp"),
        pytest.param("latin_1", "whatwg-iso-8859-1", "windows-1252", _SINGLE_BYTE_SEQUENCES, id="latin-1"),
        pytest.param("koi8_u", "whatwg-koi8-u", "KOI8-U", _SINGLE_BYTE_SEQUENCES, id="koi8-u"),
    ],
)
def test_encode_meta_charset_round_trips_sampled_index_characters(
    codec: str, decoder: str, label: str, sequences: list[bytes]
) -> None:
    text: Final[str] = _sampled_index_text(decoder, sequences)
    doc: Final[Document] = parse(parse(f"<p>{text}</p>").encode(codec, Html(meta_charset=True)))
    paragraph: Final[Element | None] = doc.find("p")
    assert paragraph is not None
    assert (doc.encoding, paragraph.text) == (label, text)


def _sampled_index_text(decoder: str, sequences: list[bytes]) -> str:
    chars: Final[list[str]] = []
    for sequence in sequences:
        text: Final[str] = sequence.decode(decoder, "replace")
        if len(text) == 1 and text != "\ufffd" and text.isprintable():
            chars.append(text)
    return "".join(chars)


@pytest.mark.parametrize(
    ("codec", "character"),
    [
        pytest.param("euc_kr", "\U0001f600", id="euc-kr-plane-one"),
        pytest.param("euc_kr", "\U00020021", id="euc-kr-plane-two"),
        pytest.param("big5", "\U0001f600", id="big5-plane-one"),
        pytest.param("shift_jis", "\U0001f600", id="shift-jis-astral"),
    ],
)
def test_encode_meta_charset_refuses_only_characters_with_no_byte(codec: str, character: str) -> None:
    with pytest.raises(ValueError, match=r"\(U\+[0-9A-F]{4,6}\) at position \d+ has no byte in"):
        parse(f"<p>{character}</p>").encode(codec, Html(meta_charset=True))


def test_encode_meta_charset_names_the_refused_character_and_its_position() -> None:
    prefix: Final[str] = '<html><head><meta charset="windows-1252"></head><body><p>'
    position: Final[int] = len(prefix) + 1
    message: Final[str] = (
        f"meta_charset cannot declare windows-1252 for latin-1: '\\x80' (U+0080) at position {position} "
        "has no byte in windows-1252"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        parse("<p>a\x80</p>").encode("latin-1", Html(meta_charset=True))


def test_encode_meta_charset_writes_euro_as_the_windows_1252_byte() -> None:
    out: Final[bytes] = parse("<p>\u20ac</p>").encode("latin-1", Html(meta_charset=True))
    assert out == b'<html><head><meta charset="windows-1252"></head><body><p>\x80</p></body></html>'


def test_encode_meta_charset_iso2022_jp_writes_roman_escapes_for_yen_and_overline() -> None:
    out: Final[bytes] = parse("<p>\u00a5\u203e</p>").encode("iso2022_jp", Html(meta_charset=True))
    assert b"<p>\x1b(J\\~\x1b(B</p>" in out
    paragraph: Final[Element | None] = parse(out).find("p")
    assert paragraph is not None
    assert paragraph.text == "\u00a5\u203e"


def test_encode_meta_charset_iso2022_jp_switches_between_ascii_and_jis0208() -> None:
    out: Final[bytes] = parse("<p>a\u65e5b</p>").encode("iso2022_jp", Html(meta_charset=True))
    assert b"<p>a\x1b$BF|\x1b(Bb</p>" in out
    paragraph: Final[Element | None] = parse(out).find("p")
    assert paragraph is not None
    assert paragraph.text == "a\u65e5b"


@pytest.mark.parametrize(
    "character",
    [
        pytest.param("\x0e", id="shift-out"),
        pytest.param("\x0f", id="shift-in"),
        pytest.param("\x1b", id="escape"),
        pytest.param("\uff61", id="half-width-katakana"),
        pytest.param("\U0001f600", id="astral"),
    ],
)
def test_encode_meta_charset_iso2022_jp_refuses_a_character_with_no_byte(character: str) -> None:
    with pytest.raises(ValueError, match=re.escape("meta_charset cannot declare ISO-2022-JP for iso2022_jp")):
        parse(f"<p>{character}</p>").encode("iso2022_jp", Html(meta_charset=True))


@pytest.mark.parametrize("encoding", [pytest.param("latin-1", id="first"), pytest.param("latin-1", id="repeat")])
def test_encode_meta_charset_refuses_c1_on_every_call(encoding: str) -> None:
    # the reverse map is cached per label, so the second and later calls must still refuse the character
    for _ in range(2):
        with pytest.raises(ValueError, match="windows-1252"):
            parse("<p>\x85</p>").encode(encoding, Html(meta_charset=True))
    assert (
        parse("<p>a\xe9</p>")
        .encode(encoding, Html(meta_charset=True))
        .decode("latin-1")
        .endswith("<p>a\xe9</p></body></html>")
    )


@pytest.mark.parametrize(
    "offset", [pytest.param(0, id="first"), pytest.param(37, id="middle"), pytest.param(390, id="last")]
)
def test_encode_meta_charset_finds_c1_at_any_offset_of_long_output(offset: int) -> None:
    filler: Final[str] = "a" * 400
    markup: Final[str] = f"<p>{filler[:offset]}\x85{filler[offset:]}</p>"
    with pytest.raises(ValueError, match="windows-1252"):
        parse(markup).encode("latin-1", Html(meta_charset=True))


def test_encode_meta_charset_long_latin1_output_without_c1_is_kept() -> None:
    body: Final[str] = "".join(f"<p>caf\u00e9 {index} \u00fc</p>" for index in range(200))
    out: Final[str] = parse(body).encode("latin-1", Html(meta_charset=True)).decode("latin-1")
    assert out.startswith('<html><head><meta charset="windows-1252"></head>')
    assert "<p>caf\u00e9 199 \u00fc</p></body></html>" in out


def test_encode_meta_charset_utf8_keeps_c1_controls() -> None:
    out: Final[bytes] = parse("<p>\x85</p>").encode("utf-8", Html(meta_charset=True))
    assert out.decode("utf-8").endswith("<p>\x85</p></body></html>")


@pytest.mark.parametrize(
    ("markup", "body"),
    [
        pytest.param("<p>\x7f</p>", "<p>\x7f</p>", id="delete"),
        pytest.param("<p>\xff</p>", "<p>\xff</p>", id="latin-small-y-diaeresis"),
        pytest.param("<p>\xa0</p>", "<p>&nbsp;</p>", id="no-break-space"),
    ],
)
def test_encode_meta_charset_keeps_latin1_outside_c1(markup: str, body: str) -> None:
    out: Final[bytes] = parse(markup).encode("latin-1", Html(meta_charset=True))
    assert out == f'<html><head><meta charset="windows-1252"></head><body>{body}</body></html>'.encode("latin-1")


def test_encode_without_meta_charset_writes_c1_bytes_unchanged() -> None:
    assert parse("<p>\x85</p>").encode("latin-1") == b"<html><head></head><body><p>\x85</p></body></html>"


def test_encode_meta_charset_inner_writes_no_declaration_so_c1_is_kept() -> None:
    element: Final[Element | None] = parse("<p>\x85</p>").find("p")
    assert element is not None
    assert element.encode("latin-1", Html(meta_charset=True), inner=True) == b"\x85"


@pytest.mark.parametrize(
    ("codec", "text", "label"),
    [
        pytest.param("iso2022_jp", "日本語", "ISO-2022-JP", id="iso2022-jp"),
        pytest.param("utf8", "café", "UTF-8", id="utf8"),
        pytest.param("shift_jis", "日本語", "Shift_JIS", id="shift-jis"),
        pytest.param("cp932", "日本語", "Shift_JIS", id="cp932"),
        pytest.param("euc_jp", "日本語", "EUC-JP", id="euc-jp"),
        pytest.param("euc_kr", "한국어", "EUC-KR", id="euc-kr"),
        pytest.param("cp949", "한국어", "EUC-KR", id="cp949"),
        pytest.param("gb2312", "中文", "GBK", id="gb2312"),
        pytest.param("big5hkscs", "中文", "Big5", id="big5hkscs"),
        pytest.param("cp950", "中文", "Big5", id="cp950"),
        pytest.param("iso8859_16", "Ș", "ISO-8859-16", id="iso8859-16"),
        pytest.param("cp1251", "Привет", "windows-1251", id="cp1251"),
        pytest.param("koi8_u", "Привіт", "KOI8-U", id="koi8-u"),
        pytest.param("mac_roman", "café", "macintosh", id="mac-roman"),
        pytest.param("tis_620", "สวัสดี", "windows-874", id="tis-620"),
    ],
)
def test_encode_meta_charset_declares_the_whatwg_label(codec: str, text: str, label: str) -> None:
    doc: Final[Document] = parse(parse(f"<p>{text}</p>").encode(codec, Html(meta_charset=True)))
    paragraph: Final[Element | None] = doc.find("p")
    assert paragraph is not None
    assert (doc.encoding, paragraph.text) == (label, text)


def test_meta_charset_tables_belong_to_each_interpreter() -> None:
    script = textwrap.dedent("""
        import sys
        labels = ("windows-1251", "euc-jp", "euc-kr", "gb18030", "shift_jis", "koi8-r")
        encode = '''
        from turbohtml import Html, parse
        for label in labels:
            print(parse("<p>x").encode(label, Html(meta_charset=True)).endswith(b"<p>x</p></body></html>"))
        '''
        if sys.version_info < (3, 14):
            exec(encode)
        else:
            from concurrent import interpreters
            first = interpreters.create()
            second = interpreters.create()
            first.prepare_main(labels=labels[:1])
            first.exec(encode)
            second.prepare_main(labels=labels[1:])
            second.exec(encode)
            second.close()
            first.close()
    """)
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed code isolates interpreter shutdown
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120, check=False
    )
    assert (result.returncode, result.stdout) == (0, "True\n" * 6), result.stderr


@pytest.mark.parametrize("text", [pytest.param("¥", id="roman"), pytest.param("日", id="jis")])
def test_minified_iso_2022_jp_ends_in_ascii(text: str) -> None:
    encoded = parse(f"<p>{text}").encode("iso-2022-jp", Html(meta_charset=True, layout=Minify()))
    assert encoded == b'<meta charset="ISO-2022-JP"><p>' + text.encode("iso-2022-jp")


def test_encode_meta_charset_declares_utf_8_for_the_bom_codec() -> None:
    out: Final[bytes] = parse("<p>x").encode("utf-8-sig", Html(meta_charset=True))
    assert out == b'\xef\xbb\xbf<html><head><meta charset="utf-8"></head><body><p>x</p></body></html>'


@pytest.mark.parametrize(
    "codec",
    [
        pytest.param("iso2022_jp_2", id="iso2022-jp-2"),
        pytest.param("iso2022_kr", id="iso2022-kr"),
        pytest.param("hz", id="hz"),
        pytest.param("utf-16", id="utf-16"),
        pytest.param("utf-7", id="utf-7"),
        pytest.param("utf-32", id="utf-32"),
    ],
)
def test_encode_meta_charset_refuses_a_codec_without_a_label(codec: str) -> None:
    with pytest.raises(ValueError, match="no WHATWG encoding label"):
        parse("<p>x").encode(codec, Html(meta_charset=True))


def test_encode_meta_charset_refuses_an_existing_charset_meta() -> None:
    with pytest.raises(ValueError, match="no WHATWG encoding label"):
        parse('<meta charset="ascii"><p>x').encode("utf-16", Html(meta_charset=True))


@pytest.mark.parametrize("codec", ["iso2022_jp_2", "utf-16", "hz"])
def test_encode_meta_charset_declares_nothing_for_an_element(codec: str) -> None:
    element: Final[Element | None] = parse("<p>x").select_one("p")
    assert element is not None
    assert element.encode(codec, Html(meta_charset=True)) == element.encode(codec)


@pytest.mark.parametrize("codec", ["iso2022_jp_2", "utf-16", "hz"])
def test_encode_meta_charset_declares_nothing_for_a_fragment(codec: str) -> None:
    fragment: Final[Element] = parse_fragment("<p>x")
    assert fragment.encode(codec, Html(meta_charset=True)) == fragment.encode(codec)


@pytest.mark.parametrize("codec", ["iso2022_jp_2", "utf-16", "hz"])
def test_encode_without_meta_charset_writes_a_codec_without_a_label(codec: str) -> None:
    assert parse("<p>x").encode(codec).decode(codec) == "<html><head></head><body><p>x</p></body></html>"


def test_encode_meta_charset_rejects_an_unknown_codec() -> None:
    with pytest.raises(LookupError):
        parse("<p>x").encode("turbohtml-no-such-codec", Html(meta_charset=True))


_ISO_2022_CODECS: Final[list[str]] = [
    "iso2022_jp",
    "iso2022_jp_1",
    "iso2022_jp_2",
    "iso2022_jp_2004",
    "iso2022_jp_3",
    "iso2022_jp_ext",
    "iso2022_kr",
]


@pytest.mark.parametrize("label", ["iso-2022-jp", "ISO-2022-JP", "csiso2022jp", "iso-2022-kr", *_ISO_2022_CODECS])
@pytest.mark.parametrize(
    "shift",
    [pytest.param("\x0e", id="shift-out"), pytest.param("\x0f", id="shift-in"), pytest.param("\x1b", id="escape")],
)
def test_encode_iso_2022_refuses_a_shift_code(label: str, shift: str) -> None:
    # CPython's encoder would write it as a byte, which a decoder reads as a shift code
    doc: Final[Document] = parse(f'<a title="{shift}x">y</a>{shift}z')
    with pytest.raises(UnicodeEncodeError, match="shift code") as refused:
        doc.encode(label)
    assert refused.value.start == doc.serialize().index(shift)


@pytest.mark.parametrize("codec", _ISO_2022_CODECS)
def test_encode_refuses_a_shift_code_in_an_iso_2022_codec_under_another_name(codec: str) -> None:
    info: Final[codecs.CodecInfo] = codecs.lookup(codec)
    renamed: Final[codecs.CodecInfo] = codecs.CodecInfo(info.encode, info.decode, name="turbohtml_renamed_iso")
    search: Final[_CodecSearch] = {"turbohtml_renamed_iso": renamed}.get
    codecs.register(search)
    try:
        with pytest.raises(UnicodeEncodeError, match="shift code") as refused:
            parse("<p>\x0e</p>").select("p")[0].encode("turbohtml_renamed_iso")
        assert refused.value.start == 3
    finally:
        codecs.unregister(search)


@pytest.mark.parametrize("shift", [pytest.param(b"\x0e", id="shift-out"), pytest.param(b"\x0f", id="shift-in")])
def test_encode_refuses_a_shift_code_under_a_codec_that_switches_on_one_byte(shift: bytes) -> None:
    # no escape sequence precedes the lone shift byte, so the probe has to find it on its own
    def encode(text: str, errors: str = "strict") -> tuple[bytes, int]:
        return shift + text.encode("ascii", errors), len(text)

    info: Final[codecs.CodecInfo] = codecs.CodecInfo(
        encode, codecs.lookup("ascii").decode, name="turbohtml_one_byte_switch"
    )
    search: Final[_CodecSearch] = {"turbohtml_one_byte_switch": info}.get
    codecs.register(search)
    try:
        with pytest.raises(UnicodeEncodeError, match="shift code"):
            parse("<p>\x0e</p>").select("p")[0].encode("turbohtml_one_byte_switch")
    finally:
        codecs.unregister(search)


def test_encode_keeps_markup_under_a_codec_that_refuses_the_probe_text() -> None:
    def encode(text: str, errors: str = "strict") -> tuple[bytes, int]:
        if any(ord(character) > 0x7F for character in text):
            msg = "refused"
            raise ValueError(msg)
        return text.encode("ascii", errors), len(text)

    info: Final[codecs.CodecInfo] = codecs.CodecInfo(
        encode, codecs.lookup("ascii").decode, name="turbohtml_refuses_probe"
    )
    search: Final[_CodecSearch] = {"turbohtml_refuses_probe": info}.get
    codecs.register(search)
    try:
        assert parse("<p>x</p>").select("p")[0].encode("turbohtml_refuses_probe") == b"<p>x</p>"
    finally:
        codecs.unregister(search)


@pytest.fixture
def register_codec() -> Iterator[Callable[[str, codecs.CodecInfo], None]]:
    searches: Final[list[_CodecSearch]] = []

    def register(name: str, info: codecs.CodecInfo) -> None:
        search: Final[_CodecSearch] = {name: info}.get
        codecs.register(search)
        searches.append(search)

    yield register
    for search in searches:
        codecs.unregister(search)


def test_encode_refuses_a_shift_code_past_a_codec_switch_for_a_later_character(
    register_codec: Callable[[str, codecs.CodecInfo], None],
) -> None:
    # the CJK samples are outside the codec's repertoire, so only the sweep reaches U+0100 and its switch; each sweep
    # run holds characters the codec refuses, so the probe tries them one at a time, past unshifted ones to U+0100
    register_codec("turbohtml_esc_latin", _codec_info(_EscLatinEncoder))
    doc: Final[Document] = parse("<p>a\x1b</p>")
    with pytest.raises(UnicodeEncodeError, match="shift code") as refused:
        doc.encode("turbohtml_esc_latin")
    assert refused.value.start == doc.serialize().index("\x1b")


def _codec_info(encoder: type[codecs.IncrementalEncoder]) -> codecs.CodecInfo:
    def encode(text: str, errors: str = "strict") -> tuple[bytes, int]:
        return encoder(errors).encode(text, final=True), len(text)

    return codecs.CodecInfo(
        encode=encode,
        decode=codecs.lookup("ascii").decode,
        incrementalencoder=encoder,
        incrementaldecoder=codecs.IncrementalDecoder,
    )


class _EscLatinEncoder(codecs.IncrementalEncoder):
    def __init__(self, errors: str = "strict") -> None:
        super().__init__(errors)
        self.extended = False

    def encode(self, input: str, final: bool = False) -> bytes:  # ruff:ignore[builtin-parameter-shadowing, boolean-annotated-positional-parameter, boolean-positional-parameter-default]  # the codecs API passes final positionally
        out = bytearray()
        for character in input:
            if (code := ord(character)) < 0x80:
                if self.extended:
                    out += b"\x1b(B"
                    self.extended = False
                out += character.encode("ascii")
            elif 0xA0 <= code <= 0xBF:
                out.append(code)
            elif 0x100 <= code <= 0x13F:
                if not self.extended:
                    out += b"\x1b$B"
                    self.extended = True
                out.append(code - 0x100 + 0x21)
            else:
                msg = "esc-latin"
                raise UnicodeEncodeError(msg, input, 0, 1, "unsupported")
        if final and self.extended:
            out += b"\x1b(B"
            self.extended = False
        return bytes(out)


def test_element_tree_writes_a_shift_code_as_a_reference_under_a_stateful_codec(
    register_codec: Callable[[str, codecs.CodecInfo], None],
) -> None:
    register_codec("turbohtml_esc_latin_etree", _codec_info(_EscLatinEncoder))
    tree: Final[ElementView] = fragment_fromstring("<p>Āāa\x1b</p>")
    assert tostring(tree, encoding="turbohtml_esc_latin_etree", method="text") == b'\x1b$B!"\x1b(Ba&#27;'


def test_encode_keeps_a_shift_code_under_a_stateless_codec_with_a_narrow_repertoire(
    register_codec: Callable[[str, codecs.CodecInfo], None],
) -> None:
    register_codec("turbohtml_narrow_latin", _codec_info(_NarrowEncoder))
    assert parse("<p>\x1bĀ</p>").select("p")[0].encode("turbohtml_narrow_latin") == b"<p>\x1b\x80</p>"


class _NarrowEncoder(codecs.IncrementalEncoder):
    def encode(self, input: str, final: bool = False) -> bytes:  # ruff:ignore[builtin-parameter-shadowing, boolean-annotated-positional-parameter, boolean-positional-parameter-default, unused-method-parameter, unused-self]  # the codecs API passes final positionally
        return codecs.charmap_encode(input, "strict", _NARROW_TABLE)[0]


_NARROW_TABLE: Final[dict[int, int]] = {code: code for code in range(0x80)} | {
    0x100 + offset: 0x80 + offset for offset in range(0x80)
}


def test_encode_refuses_a_shift_code_under_a_codec_that_switches_only_in_its_final_flush(
    register_codec: Callable[[str, codecs.CodecInfo], None],
) -> None:
    # the body writes no escape, so the switch is the flush after a character of the narrow repertoire
    register_codec("turbohtml_flush_latin", _codec_info(_FlushShiftEncoder))
    with pytest.raises(UnicodeEncodeError, match="shift code"):
        parse("<p>\x1b</p>").select("p")[0].encode("turbohtml_flush_latin")


class _FlushShiftEncoder(_NarrowEncoder):
    def __init__(self, errors: str = "strict") -> None:
        super().__init__(errors)
        self.wide = False

    def encode(self, input: str, final: bool = False) -> bytes:  # ruff:ignore[builtin-parameter-shadowing, boolean-annotated-positional-parameter, boolean-positional-parameter-default]  # the codecs API passes final positionally
        self.wide = self.wide or any(0x100 <= ord(character) <= 0x17F for character in input)
        out = super().encode(input, final)
        if final and self.wide:
            out += b"\x1b(B"
            self.wide = False
        return out


def test_encode_probes_a_codec_once(register_codec: Callable[[str, codecs.CodecInfo], None]) -> None:
    created: list[str] = []

    class CountingEncoder(_NarrowEncoder):
        def __init__(self, errors: str = "strict") -> None:
            created.append(errors)
            super().__init__(errors)

    info: Final[codecs.CodecInfo] = codecs.CodecInfo(
        encode=lambda text, errors="strict": codecs.charmap_encode(text, errors, _NARROW_TABLE),
        decode=codecs.lookup("ascii").decode,
        incrementalencoder=CountingEncoder,
    )
    register_codec("turbohtml_counted_latin", info)
    first: Final[bytes] = parse("<p>x</p>").encode("turbohtml_counted_latin")
    probes: Final[int] = len(created)
    assert probes > 0
    assert parse("<p>x</p>").encode("turbohtml_counted_latin") == first
    assert len(created) == probes


def test_encode_probes_a_codec_again_after_it_is_re_registered() -> None:
    narrow: Final[_CodecSearch] = {"turbohtml_swapped_latin": _codec_info(_NarrowEncoder)}.get
    codecs.register(narrow)
    try:
        assert parse("<p>\x1b</p>").select("p")[0].encode("turbohtml_swapped_latin") == b"<p>\x1b</p>"
    finally:
        codecs.unregister(narrow)
    swapped: Final[_CodecSearch] = {"turbohtml_swapped_latin": _codec_info(_EscLatinEncoder)}.get
    codecs.register(swapped)
    try:
        with pytest.raises(UnicodeEncodeError, match="shift code"):
            parse("<p>aĀ\x1b</p>").select("p")[0].encode("turbohtml_swapped_latin")
    finally:
        codecs.unregister(swapped)


def test_encode_probes_codec_infos_that_compare_equal_separately() -> None:
    # CodecInfo compares as its four functions and streams, so these two are equal but for their incremental encoders
    def encode(text: str, errors: str = "strict") -> tuple[bytes, int]:
        return codecs.charmap_encode(text, errors, _NARROW_TABLE)

    plain: Final[codecs.CodecInfo] = codecs.CodecInfo(
        encode, codecs.lookup("ascii").decode, incrementalencoder=_NarrowEncoder
    )
    flushing: Final[codecs.CodecInfo] = codecs.CodecInfo(
        encode, codecs.lookup("ascii").decode, incrementalencoder=_FlushShiftEncoder
    )
    assert plain == flushing
    plain_search: Final[_CodecSearch] = {"turbohtml_equal_plain": plain}.get
    codecs.register(plain_search)
    try:
        assert parse("<p>\x1b</p>").select("p")[0].encode("turbohtml_equal_plain") == b"<p>\x1b</p>"
    finally:
        codecs.unregister(plain_search)
    flushing_search: Final[_CodecSearch] = {"turbohtml_equal_flushing": flushing}.get
    codecs.register(flushing_search)
    try:
        with pytest.raises(UnicodeEncodeError, match="shift code"):
            parse("<p>\x1b</p>").select("p")[0].encode("turbohtml_equal_flushing")
    finally:
        codecs.unregister(flushing_search)


def test_encode_refuses_a_shift_code_under_a_plain_tuple_codec_info(
    register_codec: Callable[[str, codecs.CodecInfo], None],
) -> None:
    # a search function may return a bare 4-tuple, which has no incremental encoder attribute
    def encode(text: str, errors: str = "strict") -> tuple[bytes, int]:
        return _EscLatinEncoder(errors).encode(text, final=True), len(text)

    register_codec("turbohtml_plain_esc", cast("codecs.CodecInfo", (encode, codecs.lookup("ascii").decode, None, None)))
    with pytest.raises(UnicodeEncodeError, match="shift code"):
        parse("<p>a\x1b</p>").select("p")[0].encode("turbohtml_plain_esc")


@pytest.mark.parametrize("kind", ["constructor-fails", "flush-fails", "returns-text"])
def test_encode_keeps_a_shift_code_when_the_incremental_encoder_fails(
    kind: str, register_codec: Callable[[str, codecs.CodecInfo], None]
) -> None:
    # a probe that cannot run is not one that writes shift codes, as with a one-shot encode that refuses the sample text
    encoder: Final[type[codecs.IncrementalEncoder]] = {
        "constructor-fails": _StartFailsEncoder,
        "flush-fails": _FlushFailsEncoder,
        "returns-text": _TextEncoder,
    }[kind]
    info: Final[codecs.CodecInfo] = codecs.CodecInfo(
        encode=lambda text, errors="strict": codecs.charmap_encode(text, errors, _NARROW_TABLE),
        decode=codecs.lookup("ascii").decode,
        incrementalencoder=encoder,
    )
    register_codec("turbohtml_broken_incremental", info)
    assert parse("<p>\x1b</p>").select("p")[0].encode("turbohtml_broken_incremental") == b"<p>\x1b</p>"


class _StartFailsEncoder(codecs.IncrementalEncoder):
    def __init__(self, errors: str = "strict") -> None:  # ruff:ignore[unused-method-parameter]  # the constructor is what fails
        msg = "cannot start"
        raise ValueError(msg)


class _FlushFailsEncoder(_NarrowEncoder):
    def encode(self, input: str, final: bool = False) -> bytes:  # ruff:ignore[builtin-parameter-shadowing, boolean-annotated-positional-parameter, boolean-positional-parameter-default]  # the codecs API passes final positionally
        if final:
            msg = "flush refused"
            raise ValueError(msg)
        return super().encode(input, final)


class _TextEncoder(_NarrowEncoder):
    def encode(self, input: str, final: bool = False) -> bytes:  # ruff:ignore[builtin-parameter-shadowing, boolean-annotated-positional-parameter, boolean-positional-parameter-default, unused-method-parameter, unused-self]  # the codecs API passes final positionally
        return cast("bytes", input)


def test_encode_keeps_a_shift_code_when_a_codec_info_attribute_lookup_fails(
    register_codec: Callable[[str, codecs.CodecInfo], None],
) -> None:
    # the lookup error is an exception from the probe, so it is cleared and the codec is not flagged
    info: Final[_BrokenInfo] = _BrokenInfo((codecs.lookup("ascii").encode, codecs.lookup("ascii").decode, None, None))
    register_codec("turbohtml_broken_info", cast("codecs.CodecInfo", info))
    assert parse("<p>\x1b</p>").select("p")[0].encode("turbohtml_broken_info") == b"<p>\x1b</p>"


class _BrokenInfo(tuple):
    __slots__ = ()

    def __getattr__(self, name: str) -> NoReturn:
        if name == "incrementalencoder":
            msg = "broken codec"
            raise RuntimeError(msg)
        raise AttributeError(name)


@pytest.mark.parametrize("codec", ["hz", "utf-7"])
def test_encode_writes_shift_codes_that_a_stateful_codec_reads_back(codec: str) -> None:
    doc: Final[Document] = parse("<p>\x0e\x0f\x1b~{+</p>")
    assert doc.encode(codec).decode(codec) == doc.serialize()


def test_encode_rejects_an_unknown_codec_for_markup_with_a_shift_code() -> None:
    with pytest.raises(LookupError):
        parse("<p>\x0e</p>").encode("turbohtml-no-such-codec")


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("a\x1bb\x0ec\x0f", id="escape-first"),
        pytest.param("a\x0fb\x1bc\x0e", id="shift-in-first"),
        pytest.param("a\x0eb\x0fc\x1b", id="shift-out-first"),
    ],
)
def test_encode_iso_2022_reports_the_first_shift_code(text: str) -> None:
    with pytest.raises(UnicodeEncodeError) as refused:
        parse(f"<p>{text}").select("p")[0].encode("iso-2022-jp")
    assert (refused.value.start, refused.value.end) == (4, 5)


@pytest.mark.parametrize(
    "codec",
    [
        pytest.param("shift_jis", id="shift-jis"),
        pytest.param("euc-jp", id="euc-jp"),
        pytest.param("shift_jis_2004", id="jis-2004"),
        pytest.param("shift_jisx0213", id="jis-x0213"),
    ],
)
@pytest.mark.parametrize("text", [pytest.param("¥‾", id="yen"), pytest.param("‾", id="overline")])
def test_encode_rejects_ascii_aliases(codec: str, text: str) -> None:
    with pytest.raises(UnicodeEncodeError) as refused:
        parse_fragment(f"<p>{text}</p>").encode(codec, inner=True)
    assert (refused.value.start, refused.value.end) == (3, 4)


def test_etree_escapes_ascii_aliases() -> None:
    assert tostring(fragment_fromstring("<p>¥‾</p>"), encoding="shift_jis", method="text") == b"&#165;&#8254;"


def test_encode_rejects_arabic_percent_as_ascii() -> None:
    with pytest.raises(UnicodeEncodeError) as refused:
        parse_fragment("50٪41").encode("cp864", inner=True)
    assert (refused.value.start, refused.value.end) == (2, 3)
    assert tostring(fragment_fromstring("<p>50٪41</p>"), encoding="cp864", method="text") == b"50&#1642;41"


def test_encode_rejects_registered_ascii_alias(register_codec: Callable[[str, codecs.CodecInfo], None]) -> None:
    def encode(text: str, errors: str = "strict") -> tuple[bytes, int]:
        return text.replace("Ω", "x").encode("ascii", errors), len(text)

    register_codec("turbohtml_alias", codecs.CodecInfo(encode, codecs.lookup("ascii").decode))
    with pytest.raises(UnicodeEncodeError, match="ASCII"):
        parse_fragment("Ω").encode("turbohtml_alias", inner=True)


def test_encode_preserves_yen_in_other_codecs() -> None:
    assert parse_fragment("¥").encode("latin-1", inner=True) == b"\xa5"


@pytest.mark.parametrize("codec", [pytest.param("cp037", id="cp037"), pytest.param("cp273", id="cp273")])
def test_encode_keeps_ebcdic_letters_below_128(codec: str) -> None:
    assert parse_fragment("<p>Grüße é</p>").encode(codec, inner=True) == "<p>Grüße é</p>".encode(codec)


def test_encode_keeps_distinct_single_byte_mappings(register_codec: Callable[[str, codecs.CodecInfo], None]) -> None:
    table = {ord("¥"): 0xA5, ord("‾"): 0xAF}

    def encode(text: str, errors: str = "strict") -> tuple[bytes, int]:
        return codecs.charmap_encode(text, errors, table)

    register_codec("turbohtml_roman", codecs.CodecInfo(encode, codecs.lookup("latin-1").decode))
    assert parse_fragment("¥‾").encode("turbohtml_roman", inner=True) == b"\xa5\xaf"


def test_encode_reports_nonbytes_codec_output(register_codec: Callable[[str, codecs.CodecInfo], None]) -> None:
    def encode(text: str, errors: str = "strict") -> tuple[memoryview, int]:
        return memoryview(text.encode("shift_jis", errors)), len(text)

    register_codec("turbohtml_view", cast("codecs.CodecInfo", (encode, codecs.lookup("shift_jis").decode, None, None)))
    with pytest.raises(TypeError, match="memoryview"):
        parse_fragment("¥").encode("turbohtml_view", inner=True)


def test_encode_iso_2022_jp_round_trips_without_a_shift_code() -> None:
    doc: Final[Document] = parse("<p>日本語</p><p>tail</p>")
    assert parse(doc.encode("iso-2022-jp"), encoding="iso-2022-jp").serialize() == doc.serialize()


@pytest.mark.parametrize("label", ["shift_jis", "euc-jp", "utf-8"])
def test_encode_keeps_a_shift_code_outside_iso_2022(label: str) -> None:
    assert parse("<p>\x1b").select("p")[0].encode(label) == b"<p>\x1b</p>"


_UTF8: Final[codecs.CodecInfo] = codecs.lookup("utf-8")


@pytest.mark.parametrize(
    "info",
    [
        pytest.param(cast("codecs.CodecInfo", tuple(_UTF8)), id="plain-tuple"),
        pytest.param(codecs.CodecInfo(*_UTF8, name=None), id="nameless-codec-info"),
        pytest.param(_UTF8, id="named-utf-8"),
    ],
)
def test_encode_keeps_a_shift_code_in_a_codec_that_is_not_iso_2022(info: codecs.CodecInfo) -> None:
    search: Final[_CodecSearch] = {"turbohtml_2022_nameless": info}.get
    codecs.register(search)
    try:
        assert parse("<p>\x1b").select("p")[0].encode("turbohtml_2022_nameless") == b"<p>\x1b</p>"
    finally:
        codecs.unregister(search)


@pytest.mark.parametrize("kind", ["plain-tuple", "nameless-codec-info", "lone-surrogate-name", "name-too-long"])
def test_encode_meta_charset_refuses_a_registered_codec_without_a_label(kind: str) -> None:
    info: Final[codecs.CodecInfo] = {
        "plain-tuple": cast("codecs.CodecInfo", tuple(_UTF8)),
        "nameless-codec-info": codecs.CodecInfo(*_UTF8, name=None),
        "lone-surrogate-name": codecs.CodecInfo(*_UTF8, name="\udc80"),
        "name-too-long": codecs.CodecInfo(*_UTF8, name="x" * 64),
    }[kind]
    search: Final[_CodecSearch] = {"turbohtml_meta_unlabelled": info}.get
    codecs.register(search)
    try:
        with pytest.raises(ValueError, match="no WHATWG encoding label"):
            parse("<p>x").encode("turbohtml_meta_unlabelled", Html(meta_charset=True))
    finally:
        codecs.unregister(search)


def test_encode_sort_attributes() -> None:
    node: Final[Element | None] = parse("<p z=1 a=2>x").select_one("p")
    assert node is not None
    assert node.encode(options=Html(sort_attributes=True)) == b'<p a="2" z="1">x</p>'


def test_serialize_rejects_another_renderers_config() -> None:
    with pytest.raises(TypeError, match="options must be a Html, not Markdown"):
        parse("<p>x</p>").serialize(Markdown())  # ty: ignore[invalid-argument-type]  # the wrong config class is rejected


@dataclass(frozen=True, slots=True, kw_only=True)
class _SortedHtml(Html):
    sort_attributes: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class _ImageText(PlainText):
    images: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class _CommentedCanonical(Canonical):
    with_comments: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class _ExtendedHtml(_SortedHtml):
    extra: str = "value"


@dataclass(frozen=True, slots=True, kw_only=True)
class _ExtendedText(_ImageText):
    extra: str = "value"


@dataclass(frozen=True, slots=True, kw_only=True)
class _ExtendedCanonical(_CommentedCanonical):
    extra: str = "value"


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param(Html(), '<p z="1" a="2"><img alt="picture"><!--note--></p>', id="html-default"),
        pytest.param(_SortedHtml(), '<p a="2" z="1"><img alt="picture"><!--note--></p>', id="html-subclass"),
        pytest.param(PlainText(), "", id="text-default"),
        pytest.param(_ImageText(), "picture", id="text-subclass"),
        pytest.param(
            Canonical(),
            b'<p xmlns="http://www.w3.org/1999/xhtml" a="2" z="1"><img alt="picture"></img></p>',
            id="canonical-default",
        ),
        pytest.param(
            _CommentedCanonical(),
            b'<p xmlns="http://www.w3.org/1999/xhtml" a="2" z="1"><img alt="picture"></img><!--note--></p>',
            id="canonical-subclass",
        ),
    ],
)
def test_render_options_preserve_subclass_defaults(
    options: Html | PlainText | Canonical, expected: str | bytes
) -> None:
    assert _render(options) == expected


def _render(options: Html | PlainText | Canonical) -> str | bytes:
    document: Final[Element] = parse('<p z="1" a="2"><img alt="picture"><!--note--></p>').select("p")[0]
    if isinstance(options, Html):
        return document.serialize(options)
    if isinstance(options, PlainText):
        return document.to_text(options)
    return document.canonicalize(options)


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(_ExtendedHtml(), id="html"),
        pytest.param(_ExtendedText(), id="text"),
        pytest.param(_ExtendedCanonical(), id="canonical"),
    ],
)
def test_render_options_reject_subclass_extra_fields(options: Html | PlainText | Canonical) -> None:
    with pytest.raises(AttributeError, match="has no attribute 'extra'"):
        _render(options)


@pytest.mark.parametrize("text", [pytest.param("admin", id="plain"), pytest.param("]]>", id="split")])
def test_indent_preserves_xml_cdata(text: str) -> None:
    document = Element("user", children=[Element("role", children=[CData(text)]), Element("name")])
    out = parse_xml(document.serialize(_XML)).serialize(Html(xml=True, layout=Indent()))
    assert parse_xml(out).select("role")[0].serialize(_XML) == document.children[0].serialize(_XML)


@pytest.mark.parametrize(
    "layout", [pytest.param(Indent(), id="default"), pytest.param(Indent(default_block=True), id="block")]
)
def test_indent_keeps_cdata_inline_in_html_head(layout: Indent) -> None:
    head = Element("head", children=[CData("admin")])
    assert head.serialize(Html(xml=True, layout=layout)) == (
        '<head xmlns="http://www.w3.org/1999/xhtml"><![CDATA[admin]]></head>'
    )


def test_serialize_iter_stops_after_text_edit() -> None:
    document = parse(f"<p>{'x' * 9000}</p>trailing")
    text = document.select("body")[0].children[-1]
    assert isinstance(text, Text)
    stream = document.serialize_iter(Html(layout=Indent(2)))
    next(stream)
    text.data = " " * len(text.data)
    with pytest.raises(RuntimeError, match=_ITER_CHANGED):
        next(stream)


def test_serialize_iter_stops_after_css_rewrite() -> None:
    document = parse(f"<p>{'x' * 9000}</p><style>a{{background:url(image.png)}}</style>")
    stream = document.serialize_iter()
    next(stream)
    document.resolve_links("https://example.com/")
    with pytest.raises(RuntimeError, match=_ITER_CHANGED):
        next(stream)


def test_serialize_iter_stops_after_range_text_deletion() -> None:
    document = parse(f"<p>{'x' * 9000}</p>trailing")
    text = document.select("body")[0].children[-1]
    boundary = Range(text, 0)
    boundary.set_end(text, 1)
    stream = document.serialize_iter()
    next(stream)
    boundary.delete_contents()
    with pytest.raises(RuntimeError, match=_ITER_CHANGED):
        next(stream)


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda element: element.attrs.__setitem__("class", "changed"), id="set"),
        pytest.param(lambda element: element.attrs.__delitem__("class"), id="delete"),
        pytest.param(lambda element: element.attrs.clear(), id="clear"),
    ],
)
def test_serialize_iter_stops_after_attribute_edit(edit: Callable[[Element], None]) -> None:
    document = parse(f"<p>{'x' * 9000}</p><p class='kept'>trailing</p>")
    stream = document.serialize_iter()
    next(stream)
    edit(document.select("p")[-1])
    with pytest.raises(RuntimeError, match=_ITER_CHANGED):
        next(stream)


def test_indent_trims_inline_run_with_empty_text_and_cdata() -> None:
    node = Element("div", children=[Text(" a"), Text(""), CData("b"), Text("c ")])
    assert node.serialize(Html(layout=Indent())) == "<div>a<![CDATA[b]]>c</div>"


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<pre>\n\nlead</pre>", id="pre"),
        pytest.param("<textarea>\nlead</textarea>", id="textarea"),
        pytest.param("<listing>\nlead</listing>", id="listing"),
        pytest.param("<PRE>\nlead</PRE>", id="upper-case"),
        pytest.param('<pre xmlns="urn:other">\nlead</pre>', id="other-namespace"),
        pytest.param("<pre><!--c-->\nlead</pre>", id="after-comment"),
        pytest.param('<x:pre xmlns:x="urn:other">\nlead</x:pre>', id="prefixed"),
    ],
)
@pytest.mark.parametrize(
    "render",
    [
        pytest.param(lambda node: node.serialize(), id="compact"),
        pytest.param(lambda node: node.serialize(Html(layout=Minify())), id="minify"),
        pytest.param(lambda node: node.to_source(), id="source"),
    ],
)
def test_html_of_xml_tree_reparses_to_the_same_leading_newline(markup: str, render: Callable[[Node], str]) -> None:
    source = parse_xml(f'<html xmlns="http://www.w3.org/1999/xhtml"><body>{markup}</body></html>')
    reparsed = parse(render(source))
    assert reparsed.select("body")[0].children[0].text == source.select("body")[0].children[0].text


_PRESIZE_BULK: Final[str] = "<p>yy</p>" * 50_000
_PRESIZE_LONG: Final[str] = "y" * 2_000_000
_PRESIZE_SUBTREE: Final[str] = "<div id=first><p>x</p></div>"


@pytest.mark.parametrize(
    ("source", "edit"),
    [
        pytest.param(f"<div id=first><p></p></div>{_PRESIZE_BULK}", lambda _: None, id="pristine"),
        *(
            pytest.param(source, lambda _: None, id=name)
            for name, source in {
                "text-after": f"{_PRESIZE_SUBTREE}<p>{_PRESIZE_LONG}</p>",
                "text-before": f"<p>{_PRESIZE_LONG}</p>{_PRESIZE_SUBTREE}",
                "attribute-after": f"{_PRESIZE_SUBTREE}<p title='{_PRESIZE_LONG}'></p>",
                "attribute-before": f"<p title='{_PRESIZE_LONG}'></p>{_PRESIZE_SUBTREE}",
                "comment-after": f"{_PRESIZE_SUBTREE}<!--{_PRESIZE_LONG}-->",
                "comment-before": f"<!--{_PRESIZE_LONG}-->{_PRESIZE_SUBTREE}",
                "script-after": f"{_PRESIZE_SUBTREE}<script>{_PRESIZE_LONG}</script>",
                "script-before": f"<script>{_PRESIZE_LONG}</script>{_PRESIZE_SUBTREE}",
                "nested-deep": f"<div id=first>{'<div>' * 100}x{'</div>' * 100}</div><p>{_PRESIZE_LONG}</p>",
            }.items()
        ),
        pytest.param(
            f"<div id=first><p></p></div>{_PRESIZE_BULK}",
            lambda document: document.select("#first p")[0].append(Element("b")),
            id="append",
        ),
        pytest.param(
            f"<div id=first><p></p></div>{_PRESIZE_BULK}",
            lambda document: document.select("#first p")[0].insert(0, Element("b")),
            id="insert-at-front",
        ),
        pytest.param(
            f"<div id=first><p></p></div><section>{_PRESIZE_BULK}</section>",
            lambda document: document.select("#first")[0].append(document.select("section")[0].children[-1]),
            id="move",
        ),
        pytest.param(
            f"<div id=first><p></p></div>{_PRESIZE_BULK}",
            lambda document: document.select("#first")[0].append(parse("<i>x</i>").select("i")[0]),
            id="adopt",
        ),
        pytest.param(
            f"<div id=first><section>{_PRESIZE_BULK}</section><p>hi</p></div>",
            lambda document: document.select("section")[0].decompose(),
            id="remove",
        ),
    ],
)
@pytest.mark.parametrize("render", ["serialize", "to_text", "to_markdown"])
def test_subtree_render_allocates_for_its_output(source: str, edit: Callable[[Document], None], render: str) -> None:
    tracemalloc = pytest.importorskip("tracemalloc")
    document = parse(source)
    edit(document)
    first = document.select("#first")[0]
    getattr(first, render)()  # the first render builds per-tree caches that outlive it
    tracemalloc.start()
    output = getattr(first, render)()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 65_536 + 16 * len(output), f"{render}() of {len(output)} characters allocated {peak} bytes"
