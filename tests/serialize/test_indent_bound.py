from __future__ import annotations

import copy
import re
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal

import pytest
from markdown_it import MarkdownIt

from turbohtml import Canonical, Html, Indent, Markdown, Minify, PlainText, parse, parse_xml
from turbohtml.clean import OnDisallowed, Policy, linkify, minify, sanitize

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from markdown_it.token import Token
    from work_steps import WorkSteps

    from turbohtml import Document, Element

_NESTED_ITEMS: Final[str] = f"{'<ul><li>' * 12}x"
# plain-text indent spends a budget that source text funds, so cap tests lead with enough text to pay for it
_FUNDING: Final[str] = "w" * 1024
_LABEL: Final[re.Pattern[str]] = re.compile(r"[LQ]\d+")


def test_markdown_list_past_the_nesting_cap_is_written_as_html() -> None:
    assert parse(_NESTED_ITEMS).to_markdown() == f"{'<ul><li>' * 12}x{'</li></ul>' * 12}"


def test_text_list_indent_stops_at_the_nesting_cap() -> None:
    capped = "\n".join([*(f"{'  ' * min(level, 8)}* " for level in range(11)), f"{'  ' * 8}* x"])
    assert parse(f"<p>{_FUNDING}</p>{_NESTED_ITEMS}").to_text() == f"{_FUNDING}\n\n{capped}"


def test_markdown_blockquote_past_the_nesting_cap_is_written_as_html() -> None:
    assert parse(f"{'<blockquote>' * 22}x").to_markdown() == f"{'<blockquote>' * 22}x{'</blockquote>' * 22}"


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param(
            f"<b>x{'<blockquote>' * 18}<p>y</p>",
            f"**x**\n\n<blockquote><strong>{'<blockquote>' * 17}<p>y</p>{'</blockquote>' * 17}</strong></blockquote>",
            id="quote",
        ),
        pytest.param(
            f"<b><i>{'<blockquote>' * 18}y",
            f"<blockquote><strong><em>{'<blockquote>' * 17}y{'</blockquote>' * 17}</em></strong></blockquote>",
            id="quote-in-two-runs",
        ),
        pytest.param(
            f"<b>{'<ul><li>' * 9}y<svg></svg>",
            f"<ul><li><strong>{'<ul><li>' * 8}y<svg></svg>{'</li></ul>' * 8}</strong></li></ul>",
            id="list",
        ),
        pytest.param(
            f"<b>{'<menu><li>' * 9}y",
            f"<menu><li><strong>{'<menu><li>' * 8}y{'</li></menu>' * 8}</strong></li></menu>",
            id="menu",
        ),
    ],
)
def test_markdown_runs_around_a_block_past_the_nesting_cap_go_inside_its_html(markup: str, expected: str) -> None:
    assert parse(markup).to_markdown() == expected


def test_markdown_source_runs_around_a_quote_past_the_nesting_cap_go_inside_its_html() -> None:
    markup = MarkdownIt("commonmark").render(f"<b>\x00\r{'>' * 18}\x00")
    quotes = "<blockquote>&#10;" * 17
    ends = "</blockquote>&#10;" * 17
    expected = f"**\ufffd**\n\n\n\n<blockquote><strong>&#10;{quotes}<p>\ufffd</p>&#10;{ends}</strong></blockquote>"
    assert parse(markup).to_markdown() == expected


def test_text_blockquote_indent_stops_at_the_nesting_cap() -> None:
    text = parse(f"<p>{_FUNDING}</p>{'<blockquote>' * 22}x").to_text()
    assert text.rsplit("\n", 1)[-1] == f"{' ' * 68}x"


def test_markdown_root_item_past_the_nesting_cap_stops_indenting() -> None:
    assert _root_item(f"{'<li><ul>' * 9}s").to_markdown() == "\n".join([*_root_item_markers(9), f"{' ' * 16}s"])


def _root_item(markup: str) -> Element:
    item = parse(markup).select_one("li")
    assert item is not None
    return item


# a list item rendered as the root is not walked for the cap, so its nested lists count from the item's indent
def _root_item_markers(count: int) -> list[str]:
    return [f"{'  ' * level}- " for level in range(count)]


def test_markdown_root_quote_past_the_nesting_cap_drops_its_marker() -> None:
    item = _root_item(f"{'<li><ul>' * 8}<blockquote><blockquote>q")
    lines = [*_root_item_markers(8), f"{' ' * 16}> ", f"{' ' * 16}>", f"{' ' * 16}> q"]
    assert item.to_markdown() == "\n".join(lines)


def test_markdown_root_code_past_the_nesting_cap_is_fenced() -> None:
    item = _root_item(f"{'<li><ul>' * 9}<pre>  c\n  d</pre>")
    fence = f"{' ' * 16}```"
    lines = [*_root_item_markers(9), fence, f"{' ' * 16}  c", f"{' ' * 16}  d", fence]
    assert item.to_markdown(Markdown(code=Markdown.Code(block_style="indented"))) == "\n".join(lines)


@pytest.mark.parametrize(
    ("source", "method", "expected"),
    [
        pytest.param("<ol><li>" * 8192, "to_markdown", 147_456, id="ordered-items-markdown"),
        pytest.param("<ol><li>" * 8192, "to_text", 55_537, id="ordered-items-text"),
        pytest.param("<blockquote>x<br>" * 4096, "to_markdown", 122_880, id="quoted-lines-markdown"),
        pytest.param("<blockquote>x<br>" * 4096, "to_text", 20_540, id="quoted-lines-text"),
    ],
)
def test_deep_nesting_output_stays_linear(source: str, method: str, expected: int) -> None:
    assert len(getattr(parse(source), method)()) == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("<blockquote>a" * 400, id="quotes"),
        pytest.param("<ol><li>a" * 400, id="ordered"),
        pytest.param("<ul><li>a" * 400, id="unordered"),
        pytest.param("<blockquote>a" * 200 + "<ul><li>a" * 200, id="lists-in-quotes"),
    ],
)
def test_text_indent_spends_the_padding_budget(source: str) -> None:
    # the fuzz amplify lane's to_text bound
    assert len(parse(source).to_text()) <= 2 * len(source) + 64


def test_text_table_padding_stays_linear() -> None:
    source = _uneven_table(256, 128)
    assert len(parse(source).to_text()) <= 2 * len(source)


def _uneven_table(width: int, rows: int) -> str:
    return f"<table><tr><td>{'X' * width}</td><td>y</td></tr>{'<tr><td>x</td><td>y</td></tr>' * rows}</table>"


def test_text_table_sparse_rows_stay_linear() -> None:
    source = f"<table><tr>{'<td>x</td>' * 200}</tr>{'<tr><td>x</td></tr>' * 200}</table>"
    assert len(parse(source).to_text()) <= 2 * len(source)


def test_annotated_table_keeps_cell_spans_after_padding_limit() -> None:
    text, spans = parse(_uneven_table(64, 16)).to_annotated_text({"td": ["cell"]})
    assert [text[start:end] for start, end, _label in spans] == ["X" * 64, "y", *["x", "y"] * 16]


# an unclosed formatting element: the tree builder reopens it, attributes and all, in every block that follows
def _clone_href(size: int) -> str:
    return f"<p>a<a href='{'u' * size}'>x{'<p>b' * size}"


def _clone_title(size: int) -> str:
    return f"<p>a<a href=u title='{'t' * size}'>x{'<p>b' * size}"


def _clone_language(size: int) -> str:
    return f"<p>a<code class=language-{'u' * size}>x{'<pre>b</pre>' * size}"


# longer than the allowance either renderer starts with, so only a start tag or rendered text can pay for a repeat
_LONG_TARGET: Final[str] = "u" * 300
# a target longer than the clone allowance plus the markup around it, so only the first clone can pay for it
_WIDE_TARGET: Final[str] = "u" * 1000


@pytest.mark.parametrize(
    ("markup", "options"),
    [
        pytest.param(_clone_href, Markdown(), id="href"),
        pytest.param(_clone_href, Markdown(links=Markdown.Links(style="reference")), id="href-reference"),
        pytest.param(_clone_title, Markdown(), id="title"),
        pytest.param(_clone_language, Markdown(), id="fence-language"),
    ],
)
def test_markdown_clone_attributes_stay_linear(
    markup: Callable[[int], str], options: Markdown, work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda n: partial(parse(markup(n)).to_markdown, options), (500, 2000))


def _raw_clone_href(size: int) -> str:
    return f"<table><tr><td colspan=2>{_clone_href(size)}"


def _raw_clone_title(size: int) -> str:
    return f"<table><tr><td colspan=2><p>a<b title={'u' * size}>x{'<p>b' * size}"


def _raw_list_clone_title(size: int) -> str:
    return f"<div>z<table><tr><td><ul><li><b title={'u' * size}>x{'<li>y' * size}"


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param(_raw_clone_href, id="href"),
        pytest.param(_raw_clone_title, id="title"),
        pytest.param(_raw_list_clone_title, id="list-in-cell"),
    ],
)
def test_markdown_raw_html_clone_attributes_stay_linear(markup: Callable[[int], str], work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: parse(markup(n)).to_markdown, (500, 2000))


@pytest.mark.parametrize("links", ["inline", "footnote"])
def test_text_clone_href_stays_linear(links: Literal["inline", "footnote"], work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(parse(_clone_href(n)).to_text, PlainText(links=links)), (500, 2000))


_DOCUMENT_WRITERS: Final[Mapping[str, Callable[[Document], str]]] = MappingProxyType({
    "html": lambda document: document.html,
    "inner-html": lambda document: document.inner_html,
    "inner-xml": lambda document: document.inner_xml,
    "serialize": lambda document: document.serialize(),
    "serialize-iter": lambda document: "".join(document.serialize_iter()),
    "serialize-xml": lambda document: document.serialize(Html(xml=True)),
    "indent": lambda document: document.serialize(Html(layout=Indent())),
    "minify-layout": lambda document: document.serialize(Html(layout=Minify())),
    "sorted": lambda document: document.serialize(Html(sort_attributes=True)),
    "to-source": lambda document: document.to_source(),
    "canonicalize": lambda document: document.canonicalize().decode(),
})
_STRING_WRITERS: Final[Mapping[str, Callable[[str], str]]] = MappingProxyType({
    "minify": minify,
    "sanitize": sanitize,
})


@pytest.mark.parametrize("write", _DOCUMENT_WRITERS.values(), ids=_DOCUMENT_WRITERS.keys())
def test_clone_attributes_stay_linear_in_each_writer(write: Callable[[Document], str], work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(write, parse(_clone_href(n))), (500, 2000))


@pytest.mark.parametrize("write", _STRING_WRITERS.values(), ids=_STRING_WRITERS.keys())
def test_clone_attributes_stay_linear_in_string_writers(write: Callable[[str], str], work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(write, _clone_href(n)), (500, 2000))


def test_clone_attributes_moved_into_an_xml_tree_stay_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(_xml_root_with(_clone_href(n)).serialize), (500, 2000))


# a clone moved into an XML tree keeps its implied flag, so the XML writers budget its attributes too
def _xml_root_with(markup: str) -> Element:
    root = parse_xml("<r xmlns:x='urn:x'/>").root
    body = parse(markup).select_one("body")
    assert root is not None
    assert body is not None
    root.append(body)
    return root


def test_clone_attributes_moved_into_an_xml_tree_canonicalize_stay_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(_xml_root_with(_clone_href(n)).canonicalize), (500, 2000))


def test_moved_clone_attributes_past_the_budget_are_left_out() -> None:
    text = _xml_root_with(f"<p><a href={_WIDE_TARGET}>one<p>two<p>three").canonicalize().decode()
    assert text.count(_WIDE_TARGET) == 2
    assert "three" in text


def test_moved_clone_namespace_attributes_declare_nothing() -> None:
    text = _xml_root_with(f"<p><a xmlns:y=urn:{_WIDE_TARGET} href=/u>one<p>two<p>three").canonicalize().decode()
    assert text.count("xmlns:y=") == 0
    assert text.count("href=") == 3


def test_clone_attributes_moved_back_into_an_html_tree_stay_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(getattr, _html_document_with(_clone_href(n)), "html"), (500, 2000))


# a clone that goes through an XML tree and back into an HTML one still keeps its implied flag
def _html_document_with(markup: str) -> Document:
    document = parse("<body>")
    body = document.select_one("body")
    assert body is not None
    body.append(_xml_root_with(markup))
    return document


def test_clone_attributes_moved_back_into_an_html_tree_past_the_budget_are_left_out() -> None:
    text = _html_document_with(f"<p><a href={_WIDE_TARGET}>one<p>two<p>three").html
    assert text.count(_WIDE_TARGET) == 2
    assert "three" in text


@pytest.mark.parametrize("write", _DOCUMENT_WRITERS.values(), ids=_DOCUMENT_WRITERS.keys())
def test_clone_attributes_past_the_budget_are_left_out(write: Callable[[Document], str]) -> None:
    text = write(parse(f"<p><a href={_WIDE_TARGET}>one<p>two<p>three"))
    assert text.count(_WIDE_TARGET) == 2
    assert "three" in text


def test_clone_attributes_left_out_of_xml_take_none_of_the_budget() -> None:
    text = parse(f"<p><a xml:base={_WIDE_TARGET} href={_WIDE_TARGET[1:]}>one<p>two<p>three").inner_xml
    assert text.count(_WIDE_TARGET) == 0
    assert text.count(_WIDE_TARGET[1:]) == 2


@pytest.mark.parametrize("write", _STRING_WRITERS.values(), ids=_STRING_WRITERS.keys())
def test_clone_string_writers_leave_attributes_past_the_budget_out(write: Callable[[str], str]) -> None:
    text = write(f"<p><a href={_WIDE_TARGET}>one<p>two<p>three")
    assert text.count(_WIDE_TARGET) == 2
    assert "three" in text


@pytest.mark.parametrize("write", _DOCUMENT_WRITERS.values(), ids=_DOCUMENT_WRITERS.keys())
def test_clone_past_the_budget_writes_none_of_its_start_tag(write: Callable[[Document], str]) -> None:
    text = write(parse(f"<p><a title=t href={_WIDE_TARGET}>one<p>two<p>three"))
    assert text.count(_WIDE_TARGET) == 2
    assert text.count("title") == 2
    assert "three" in text


@pytest.mark.parametrize("write", _DOCUMENT_WRITERS.values(), ids=_DOCUMENT_WRITERS.keys())
def test_clone_keeps_its_value_once_its_source_is_removed(write: Callable[[Document], str]) -> None:
    document = parse(f"<p><a href={_WIDE_TARGET}>1<p>2")
    source = document.select_one("a")
    assert source is not None
    source.decompose()
    assert write(document).count(_WIDE_TARGET) == 1


def test_moved_clone_keeps_its_value_once_its_source_is_removed() -> None:
    root = _xml_root_with(f"<p><a href={_WIDE_TARGET}>1<p>2")
    source = root.select_one("a")
    assert source is not None
    source.decompose()
    assert root.canonicalize().decode().count(_WIDE_TARGET) == 1


def test_prefix_declared_clone_keeps_its_value_once_its_source_is_removed() -> None:
    root = _moved_body(f"<p xmlns:y=urn:y><a href={_WIDE_TARGET}>1<p>2")
    source = root.select_one("a")
    assert source is not None
    source.decompose()
    assert root.canonicalize().decode().count(_WIDE_TARGET) == 1


def _moved_body(markup: str) -> Element:
    # an HTML parse's xmlns:P attributes declare nothing, in the XML tree the elements move into too
    body = parse(markup).select_one("body")
    holder = parse_xml("<w/>").root
    assert body is not None
    assert holder is not None
    for child in list(body.children):
        holder.append(child)
    return holder


def test_moved_clone_namespace_declarations_share_the_attribute_budget() -> None:
    root = _moved_body(f"<p><a xmlns:y=urn:{_WIDE_TARGET} href=/u>one<p>two<p>three")
    assert root.canonicalize() == parse_xml(root.serialize(Html(xml=True))).canonicalize()


@pytest.mark.parametrize(
    "options", [pytest.param(Canonical(), id="inclusive"), pytest.param(Canonical(exclusive=True), id="exclusive")]
)
def test_refused_clone_leaves_its_descendants_without_its_namespace(options: Canonical) -> None:
    root = _moved_body(f"<p><a xmlns:y=urn:y xlink:href=u title={_WIDE_TARGET}>one<p>two<p>three<y:e><b y:a=v>x</b>")
    canonical = root.canonicalize(options)
    assert canonical.endswith(b">three<b>x</b></a></p></w>")
    assert canonical == parse_xml(root.serialize(Html(xml=True))).canonicalize(options)


def test_prefix_declared_clone_past_the_budget_writes_none_of_its_start_tag() -> None:
    markup = f"<p xmlns:y=urn:y><a y:b=1 title=t href={_WIDE_TARGET}>one<p>two<p>three"
    text = _moved_body(markup).canonicalize().decode()
    assert text.count(_WIDE_TARGET) == 2
    assert text.count("title") == 2
    assert "three" in text


def test_xml_clone_leaves_out_an_attribute_name_xml_cannot_hold() -> None:
    text = parse('<p><a a"b=1 href=/u>one<p>two<p>three').serialize(Html(xml=True))
    assert text.count("href") == 3
    assert 'a"b' not in text


@pytest.mark.parametrize("build", [pytest.param(parse, id="html"), pytest.param(_moved_body, id="moved-html")])
def test_xml_clone_writes_no_namespace_attribute_of_an_html_parse(build: Callable[[str], Document | Element]) -> None:
    assert build("<p><a xmlns:y=urn:y href=/u>one<p>two").serialize(Html(xml=True)).count("xmlns:y") == 0


def test_markdown_raw_clone_leaves_out_an_attribute_name_commonmark_cannot_read() -> None:
    source = '<table><tr><td colspan=2><p><b a"b=1 title=t>one<p>two'
    assert parse(source).to_markdown() == (
        '<table><tbody><tr><td colspan="2"><p><b title="t">one</b></p><p><b title="t">two</b></p></td></tr></tbody>'
        "</table>"
    )


@pytest.mark.parametrize(
    "policy",
    [
        pytest.param(
            Policy(
                tags=frozenset({"a", "p"}), attributes={"*": frozenset({"href"})}, on_disallowed_tag=OnDisallowed.REMOVE
            ),
            id="remove",
        ),
        pytest.param(
            Policy(
                tags=frozenset({"a", "p"}),
                attributes={"*": frozenset({"href"})},
                remove_with_content=frozenset({"span"}),
            ),
            id="remove-with-content",
        ),
    ],
)
def test_clone_keeps_its_href_once_its_source_is_removed(policy: Policy) -> None:
    text = sanitize(f"<span><a href={_WIDE_TARGET}>1</span><p>2", policy)
    assert text == f'<p><a href="{_WIDE_TARGET}">2</a></p>'


def test_clones_of_many_value_sets_each_keep_their_attributes() -> None:
    source = "".join(f"<p><a href=/{index}>x<p>y" for index in range(64))
    assert parse(source).html.count("href=") == 128


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("<p><a href=/u title=t>one<p>two", '[one](/u "t")\n\n[two](/u "t")', id="allowance-pays"),
        pytest.param(
            f"<a href={_LONG_TARGET}><p>moved</a>",
            f"[]({_LONG_TARGET})\n\n[moved]({_LONG_TARGET})",
            id="start-tag-pays",
        ),
        pytest.param(
            f"<p><a href={_LONG_TARGET}>one<p>two<p>three",
            f"[one]({_LONG_TARGET})\n\n[two]({_LONG_TARGET})\n\nthree",
            id="link-unpaid",
        ),
        pytest.param(
            f"<p><a href={_LONG_TARGET}>one<p>two<p>{'w' * 300}<p>four",
            f"[one]({_LONG_TARGET})\n\n[two]({_LONG_TARGET})\n\n{'w' * 300}\n\n[four]({_LONG_TARGET})",
            id="text-pays",
        ),
        pytest.param("<p><code class=language-py>x<pre>y</pre>", "`x`\n\n```py\ny\n```", id="fence-paid"),
        pytest.param(f"<p><code class=language-{_LONG_TARGET}>x<pre>y</pre>", "`x`\n\n```\ny\n```", id="fence-unpaid"),
        pytest.param(
            "<table><tr><td colspan=2><p><b title=t>one<p>two",
            '<table><tbody><tr><td colspan="2"><p><b title="t">one</b></p><p><b title="t">two</b></p></td></tr></tbody>'
            "</table>",
            id="raw-html-allowance-pays",
        ),
        pytest.param(
            f"<table><tr><td colspan=2><p><b title={_LONG_TARGET} id=i>one<p>two<p>three",
            f'<table><tbody><tr><td colspan="2"><p><b title="{_LONG_TARGET}" id="i">one</b></p>'
            f'<p><b title="{_LONG_TARGET}" id="i">two</b></p><p><b>three</b></p></td></tr></tbody></table>',
            id="raw-html-clone-unpaid",
        ),
    ],
)
def test_markdown_clone_attributes_spend_a_budget(source: str, expected: str) -> None:
    assert parse(source).to_markdown() == expected


def test_markdown_raw_clone_past_the_budget_writes_none_of_its_attributes() -> None:
    # paid for one attribute at a time, a clone kept its href and target and lost the rel that guards them
    opening = f'<a href="https://e.example/" target="_blank" rel="noopener noreferrer" title="{"t" * 14}">'
    result = parse(f"<table><tr><td colspan=2><p>{opening}x{'<p>y' * 6}").to_markdown()
    assert (result.count(opening), result.count("<a>"), result.count("<a ")) == (5, 2, 5)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "<table><tr><td><a href='a  b'>x</a></td></tr></table>",
            '| <a href="a&#32;&#32;b">x</a> |\n| --- |',
            id="cell-link-target-with-space-run",
        ),
        pytest.param(
            "<table><tr><td><a href='a  b'>x<p>y",
            '| <a href="a&#32;&#32;b">x y</a> |\n| --- |',
            id="cell-link-clone",
        ),
        pytest.param(
            "<table><tr><td><b><i>x&amp;<table><tr><td colspan=2>y</td></tr></table>z</i></b></td></tr></table>",
            '| <strong><em>x&<table><tr><td colspan="2">y</td></tr></table>z</em></strong> |\n| --- |',
            id="emphasis-around-raw-table-in-cell",
        ),
        pytest.param(
            "<b><table><tr><th>a</th></tr><tr><td>b</td><td>c</td></tr></table></b>",
            "<table><tbody><tr><th><strong>a</strong></th></tr><tr><td><strong>b</strong></td>"
            "<td><strong>c</strong></td></tr></tbody></table>",
            id="marker-around-raw-table",
        ),
        pytest.param("<p><a>one<p>two", "one\n\ntwo", id="link-without-href"),
        pytest.param(
            "<p><code>x<pre>y</pre><pre>z</pre>", "`x`\n\n```\ny\n```\n\n```\nz\n```", id="fence-without-language"
        ),
    ],
)
def test_markdown_link_and_fence_shapes(source: str, expected: str) -> None:
    assert parse(source).to_markdown() == expected


def test_image_html_in_a_cell_keeps_its_tag() -> None:
    source = "<table><tr><td><img src=/a.png alt=a></td></tr></table>"
    assert parse(source).to_markdown(Markdown(images=Markdown.Images(mode="html"))) == (
        '| <img src="/a.png" alt="a"> |\n| --- |'
    )


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda document: document.html, id="html"),
        pytest.param(lambda document: document.serialize(), id="serialize"),
        pytest.param(lambda document: "".join(document.serialize_iter()), id="serialize-iter"),
    ],
)
def test_html_writers_keep_element_attributes(write: Callable[[Document], str]) -> None:
    assert write(parse("<p class=x>y")) == '<html><head></head><body><p class="x">y</p></body></html>'


@pytest.mark.parametrize(
    ("source", "links", "expected"),
    [
        pytest.param("<p><a href=/u>one<p>two", "inline", "one (/u)\n\ntwo (/u)", id="allowance-pays"),
        pytest.param(
            f"<a href={_LONG_TARGET}><p>moved</a>",
            "inline",
            f" ({_LONG_TARGET})\n\nmoved ({_LONG_TARGET})",
            id="start-tag-pays",
        ),
        pytest.param(
            f"<p><a href={_LONG_TARGET}>one<p>two<p>three",
            "footnote",
            f"one[1]\n\ntwo[2]\n\nthree\n\n[1] {_LONG_TARGET}\n[2] {_LONG_TARGET}",
            id="link-unpaid",
        ),
        pytest.param(
            f"<p><a href={_LONG_TARGET}>one<p>two<p>{'w' * 300}<p>four",
            "inline",
            f"one ({_LONG_TARGET})\n\ntwo ({_LONG_TARGET})\n\n{'w' * 300}\n\nfour ({_LONG_TARGET})",
            id="text-pays",
        ),
        pytest.param("<p><a href=/u>one<p>two", "none", "one\n\ntwo", id="links-none"),
        pytest.param("<p><a>one<p>two", "inline", "one\n\ntwo", id="link-without-href"),
    ],
)
def test_text_clone_href_spends_the_padding_budget(
    source: str, links: Literal["inline", "footnote", "none"], expected: str
) -> None:
    assert parse(source).to_text(PlainText(links=links)) == expected


def test_text_clone_href_of_a_removed_source_is_kept_once() -> None:
    document = parse(f"<p><a href={_LONG_TARGET}>one<p>two<p>three")
    source = document.select_one("a")
    assert source is not None
    source.decompose()
    assert document.to_text(PlainText(links="inline")) == f"two ({_LONG_TARGET})\n\nthree"


@pytest.mark.parametrize("header", ["detect", "none"])
def test_markdown_table_padding_stays_linear(header: Literal["detect", "none"], work_steps: WorkSteps) -> None:
    options: Final[Markdown] = Markdown(tables=Markdown.Tables(pad=True, header=header))
    work_steps.assert_linear(lambda n: partial(parse(_wide_cell_over_rows(n)).to_markdown, options), (500, 2000))


def _wide_cell_over_rows(size: int) -> str:
    return f"<table><tr><td>{'x' * size}{'<tr><td>' * size}</table>"


@pytest.mark.parametrize("header", ["detect", "none"])
def test_markdown_table_past_the_padding_budget_is_written_unpadded(header: Literal["detect", "none"]) -> None:
    source: Final[str] = f"<table><tr><td>{'x' * 2048}<td>y{'<tr><td>a<td>' * 256}</table>"
    padded: Final[str] = parse(source).to_markdown(Markdown(tables=Markdown.Tables(pad=True, header=header)))
    # no row is padded, so the table is the one the unpadded layout writes, and a reader still takes every row
    assert padded == parse(source).to_markdown(Markdown(tables=Markdown.Tables(header=header)))
    tokens: Final[list[Token]] = MarkdownIt("commonmark").enable("table").parse(padded)
    # 257 rows under the empty header a table without header cells takes
    assert sum(token.type == "tr_open" for token in tokens) == 258


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(f"<table>{'<tr><td>1</td><td>1</td><td>1</td><td>1</td>' * 40}</table>", id="short-cells"),
        pytest.param(f"<table>{'<tr><td><code>a</code><tr><td><code>aaaa</code>' * 32}</table>", id="code-cells"),
        pytest.param(f"<table>{'<tr><td><td>' * 50}</table>", id="empty-cells"),
        pytest.param(
            f"<table>{'<tr><td>a<td>short note' * 4}<tr><td>a<td>{'n' * 70}{'<tr><td>a<td>short note' * 8}</table>",
            id="one-long-note",
        ),
        pytest.param(
            f"<table><tr><td>{'x' * 300}{'<tr><td>' * 40}</table><table>{'<tr><td>a<td>a<td>a<td>a' * 10}</table>",
            id="table-after-an-unpadded-one",
        ),
    ],
)
@pytest.mark.parametrize("header", ["detect", "none"])
def test_markdown_table_cells_fund_their_own_padding(source: str, header: Literal["detect", "none"]) -> None:
    output: Final[str] = parse(source).to_markdown(Markdown(tables=Markdown.Tables(pad=True, header=header)))
    assert len({len(line) for line in output.split("\n\n")[-1].split("\n")}) == 1


def test_markdown_table_padding_budget_is_spent_once() -> None:
    wide: Final[str] = f"<table><tr><td>{'x' * 120}{'<tr><td>' * 5}</table>"
    output: Final[str] = parse(wide * 2).to_markdown(Markdown(tables=Markdown.Tables(pad=True)))
    # the first table aligns on the allowance the document starts with, which the second can no longer draw on
    assert [len({len(line) for line in table.split("\n")}) == 1 for table in output.split("\n\n")] == [True, False]


def test_google_doc_margin_indent_keeps_the_first_item_out_of_code() -> None:
    document = parse("<ul><li style='margin-left:99999999999px'>x</li><li style='margin-left:72px'>y</li></ul>")
    assert document.to_markdown(Markdown.google_doc()) == "  - x\n    - y"


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("".join(f"<ul><li>L{level}" for level in range(12)), id="lists"),
        pytest.param("".join(f"<blockquote>Q{level}" for level in range(22)), id="quotes"),
        pytest.param(
            "".join(f"<blockquote>Q{level}" for level in range(3)) + "".join(f"<ul><li>L{level}" for level in range(9)),
            id="lists-in-quotes",
        ),
        pytest.param(
            "".join(f"<ul><li>L{level}" for level in range(8)) + "".join(f"<blockquote>Q{level}" for level in range(4)),
            id="quotes-in-lists",
        ),
        pytest.param("".join(f"<ol><li>L{level}" for level in range(12)), id="ordered-lists"),
    ],
)
def test_markdown_past_the_cap_reads_back_under_commonmark_nesting(source: str) -> None:
    # markdown-it's CommonMark preset stops reading blocks at nesting level 20, so past the cap the reader takes the
    # written HTML as one raw block; the labels it shows are the ones the source holds
    labels = sorted(_LABEL.findall(source))
    rendered = parse(MarkdownIt("commonmark").render(parse(source).to_markdown()))
    assert sorted(_LABEL.findall(rendered.text)) == labels


def test_pretty_indent_stops_at_the_nesting_cap() -> None:
    depth: Final[int] = 67
    options = Html(layout=Indent())
    document = parse_xml("<a>" * depth + "</a>" * depth)
    pretty = document.serialize(options)
    opened = [f"{'  ' * min(level, 64)}<a>" for level in range(depth - 1)]
    closed = [line.replace("<a>", "</a>") for line in reversed(opened)]
    assert pretty.split("\n") == [*opened, f"{'  ' * 64}<a></a>", *closed]
    assert "".join(document.serialize_iter(options)) == pretty


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(Html(layout=Indent()), id="html"),
        pytest.param(Html(xml=True, layout=Indent()), id="xml"),
        pytest.param(Html(layout=Indent("\t")), id="tab"),
    ],
)
def test_pretty_deep_nesting_stays_linear(options: Html, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda depth: partial(_pretty_chain, depth, options), (500, 2000))


def _pretty_chain(depth: int, options: Html) -> str:
    return parse_xml("<a>" * depth + "</a>" * depth).serialize(options)


def test_pretty_inferred_sibling_scan_stays_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_pretty_inferred_siblings, (500, 2000))


def _pretty_inferred_siblings(size: int) -> Callable[[], str]:
    return partial(
        parse(f"<main>{'<x-card><p>x</p></x-card>' * size}</main>").serialize,
        Html(layout=Indent(default_block=True)),
    )


def _import_select(document: Document) -> str:
    target = parse("<div></div>")
    target.select("div")[0].append(document.select("select")[0])
    return target.serialize()


@pytest.mark.parametrize(
    "write",
    [
        *_DOCUMENT_WRITERS.values(),
        lambda doc: copy.copy(doc).serialize(),
        lambda doc: copy.deepcopy(doc).serialize(),
        lambda doc: copy.deepcopy(doc.select("select")[0]).serialize(),
        _import_select,
    ],
    ids=[*_DOCUMENT_WRITERS, "copy", "deepcopy", "subtree", "import"],
)
def test_refused_selectedcontent_copy_never_loses_script_type(write: Callable[[Document], str]) -> None:
    page = (
        "<select><button><selectedcontent></selectedcontent><selectedcontent></selectedcontent></button>"
        f'<option><script type="text/plain" data-padding="{"A" * 500}">data</script></option></select>'
    )
    output = write(parse(page))
    assert output.count("text/plain") == 2
    assert "<script>" not in output


@pytest.mark.parametrize("write", [pytest.param(minify, id="minify"), pytest.param(linkify, id="linkify")])
def test_selectedcontent_rebuilds_omitted_copy(write: Callable[[str], str]) -> None:
    page = (
        "<select><button><selectedcontent></selectedcontent><selectedcontent></selectedcontent></button>"
        f'<option><span title="A&amp;Bé">x</span><script type="text/plain" data-padding="{"A" * 200}">data</script>'
        "</option></select>"
    )
    output = write(page)
    assert "<script>" not in output
    assert parse(output).serialize() == parse(page).serialize()


def test_short_selectedcontent_copies_keep_attributes() -> None:
    option = '<span title="A&amp;Bé\t\n">x</span><span id="b">y</span>'
    page = f"<select><button>{'<selectedcontent></selectedcontent>' * 2}</button><option>{option}</option></select>"
    assert parse(page).serialize().count(option) == 3


def test_pretty_print_selectedcontent_as_root() -> None:
    document = parse("<select><selectedcontent></selectedcontent><option><span title=x>yes</span></option></select>")
    selected = document.select("selectedcontent")[0]
    assert selected.serialize(Html(layout=Indent())) == '<selectedcontent><span title="x">yes</span></selectedcontent>'


def test_selectedcontent_edited_after_copy_keeps_new_children() -> None:
    document = parse("<select><selectedcontent></selectedcontent><option><b>Hi</b></option></select>")
    document.select("selectedcontent")[0].append(parse("<p>added</p>").select("p")[0])
    assert "<selectedcontent><b>Hi</b><p>added</p></selectedcontent>" in document.serialize()


def test_selectedcontent_budget_includes_escaped_whitespace() -> None:
    option = f'<span title="{"&amp;" * 58}&#9;&#10;">x</span><span id="b">y</span>'
    page = f"<select><button>{'<selectedcontent></selectedcontent>' * 2}</button><option>{option}</option></select>"
    assert parse(page).serialize().count('id="b"') == 2
