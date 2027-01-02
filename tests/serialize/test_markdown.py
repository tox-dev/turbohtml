from __future__ import annotations

import re
import sys
from dataclasses import replace
from functools import partial
from html import escape, unescape
from itertools import product
from types import MappingProxyType
from typing import TYPE_CHECKING, Final
from urllib.parse import unquote

import pytest
from markdown_it import MarkdownIt

from turbohtml import Element, Markdown, PlainText, Range, Text, parse, parse_fragment, parse_xml

if TYPE_CHECKING:
    from work_steps import WorkSteps
    from wpt_tree_corpus import WptHtmlTreeCorpus


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pytest_mock import MockerFixture

    Converter = Callable[[Element, str], str]
if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from turbohtml import Document

if TYPE_CHECKING:
    from collections.abc import Callable

    from turbohtml import Node


@pytest.mark.parametrize("depth", [16, 32, 64])
def test_deep_inline_wrappers_spanning_blocks_have_linear_output(depth: int) -> None:
    source: Final[str] = f"{'<i><div>' * depth}x{'</div>' * depth}"
    result: Final[str] = md(source)
    assert len(result) <= len(source) * 2
    assert result.count("<em>") == depth
    assert result.count("</em>") == depth
    assert "x" in result


def md(html: str) -> str:
    return parse(html).to_markdown()


@pytest.mark.parametrize("depth", [16, 32])
def test_deep_emphasis_before_block_has_linear_output(depth: int) -> None:
    source: Final[str] = f"{'<i>y' * depth}<div>x</div>{'</i>' * depth}"
    result: Final[str] = md(source)
    assert "x" in result
    assert len(result) <= len(source) * 4


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("<b>" * 504 + "<p>x" * 2000, id="paragraphs"),
        pytest.param(f"{'<b>' * 504}<ul>{'<li>x' * 2000}", id="list-items"),
        pytest.param(f"{'<b>' * 504}<table>{'<tr><td>x' * 2000}", id="pipe-cells"),
        pytest.param(f"{'<b>' * 504}<table><tr><td colspan=2>y{'<tr><td>x' * 2000}", id="raw-table-cells"),
        pytest.param("<b><i><s>" * 168 + "<p>x" * 2000, id="mixed-kinds"),
    ],
)
def test_deep_emphasis_around_many_blocks_has_linear_output(source: str) -> None:
    result: Final[str] = md(source)
    assert result.count("x") == 2000
    assert len(result) <= len(source) * 10


def test_deep_emphasis_reopens_nested_runs_while_funded() -> None:
    blocks: Final[list[str]] = md("<b>" * 16 + "<p>x" * 5).split("\n\n")
    # each element pays for its own tags once; the 256 characters a document starts with reopen fifteen more runs and
    # each x a seventeenth of one, while the outermost run reopens for free
    assert [block.count("<strong>") for block in blocks] == [16, 16, 2, 1, 1]
    assert blocks[-1] == "<strong>x</strong>"


def test_deep_emphasis_reopens_in_full_where_text_funds_it() -> None:
    words: Final[str] = "word " * 60
    blocks: Final[list[str]] = md("<b>" * 16 + f"<p>{words}" * 8).split("\n\n")
    assert blocks == ["<strong>" * 16 + words.strip() + "</strong>" * 16] * 8


def test_deep_emphasis_keeps_one_run_of_each_kind_when_unfunded() -> None:
    blocks: Final[list[str]] = md("<b><i>" * 16 + "<p>x" * 12).split("\n\n")
    assert (blocks[0], blocks[-1]) == (f"{'<strong><em>' * 16}x{'</em></strong>' * 16}", "<strong><em>x</em></strong>")


def test_unfunded_emphasis_reopens_once_the_nesting_is_shallow_again() -> None:
    blocks: Final[list[str]] = md(f"{'<b>' * 8}<i>{'<p>x</p>' * 40}</i><p>z</p>").split("\n\n")
    assert (blocks[-2], blocks[-1]) == ("<strong><em>x</em></strong>", f"{'<strong>' * 8}z{'</strong>' * 8}")


@pytest.mark.parametrize(
    ("depth", "wrapped"),
    [
        pytest.param(2, f"{'<strong><em><strong>' * 2}x{'</strong></em></strong>' * 2}", id="shallow"),
        pytest.param(3, "<strong><em>x</em></strong>", id="deep"),
    ],
)
def test_raw_table_cell_takes_one_run_of_a_kind_under_deep_emphasis(depth: int, wrapped: str) -> None:
    result: Final[str] = md(f"{'<b><i><b>' * depth}<table><tr><td colspan=2>x</table>")
    assert result == f'<table><tbody><tr><td colspan="2">{wrapped}</td></tr></tbody></table>'


def test_emphasis_closing_in_a_converted_element_keeps_deep_nesting_unfunded() -> None:
    source: Final[str] = f"{'<b>' * 504}{'<p><span><b>x</b></span>' * 2000}"
    result: Final[str] = parse(source).to_markdown(Markdown(converters={"span": lambda _element, content: content}))
    assert result.count("x") == 2000
    assert len(result) <= len(source) * 10


def test_pending_emphasis_after_deep_block_keeps_text() -> None:
    source: Final[str] = f"{'<i>y' * 8}<i><div>x</div>{'</i>' * 9}"
    assert "x" in md(source)


def test_link_inside_deep_block_keeps_destination() -> None:
    source: Final[str] = f"{'<i>' * 9}<div>x</div><a href=/t>y</a>{'</i>' * 9}"
    assert "[y](/t)" in md(source)


def test_google_style_inside_deep_block_keeps_both_blocks() -> None:
    source: Final[str] = f'<span style="font-weight:bold">B{"<i>" * 9}<div>x</div><div>z</div>{"</i>" * 9}'
    result: Final[str] = parse(source).to_markdown(Markdown(google=Markdown.GoogleDoc(enabled=True)))
    assert "x" in result
    assert "z" in result
    assert len(result) <= len(source) * 4


def test_deep_xml_inside_html_quote() -> None:
    page = parse("<main></main>")
    root = parse_xml(f"<blockquote>{'<u>' * 200000}x{'</u>' * 200000}</blockquote>").root
    assert root is not None
    page.select("main")[0].append(root)
    assert page.to_markdown() == "> x"


def test_deep_list_keeps_paragraph_inside_innermost_item() -> None:
    source: Final[str] = f"{'<ul><li>' * 9}s<p>1</p>"
    result: Final[str] = parse_fragment(source).to_markdown()
    assert result == f"{'<ul><li>' * 9}s<p>1</p>{'</li></ul>' * 9}"
    assert MarkdownIt().render(result).count("<ul>") == 9


@pytest.mark.parametrize(
    ("head", "content", "options"),
    [
        pytest.param("<p>", "<q></q>", Markdown(), id="quote"),
        pytest.param("<p>", "<q></q>", Markdown(inline=Markdown.Inline(quote_open="")), id="quote-closing-mark"),
        pytest.param(
            "<p>",
            "<b><q></q></b>",
            Markdown(inline=Markdown.Inline(quote_open="", quote_close="")),
            id="quote-without-marks",
        ),
        pytest.param("<h1>", '<span style="white-space:pre"></span>', Markdown(), id="preserved-white-space"),
    ],
)
def test_emphasis_around_textless_output_stays_linear(
    head: str, content: str, options: Markdown, work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(
        lambda n: partial(parse(f"{head}{f'<em>{content}</em>' * n}").to_markdown, options), (500, 2000)
    )


def test_emphasis_around_google_doc_hidden_output_stays_linear(work_steps: WorkSteps) -> None:
    hidden: Final[str] = '<noembed style="font-style:italic;font-family:courier new">y</noembed>'
    google: Final[Markdown] = Markdown(google=Markdown.GoogleDoc(enabled=True))
    work_steps.assert_linear(
        lambda n: partial(parse(f"<p>{f'<em>{hidden}</em>' * n}").to_markdown, google), (500, 2000)
    )


def test_deep_list_with_attributes_is_written_as_html() -> None:
    source: Final[str] = f"{'<ul><li>' * 8}<ul class=x><li>s<p>1</p>"
    result: Final[str] = parse_fragment(source).to_markdown()
    assert result == f'{"<ul><li>" * 8}<ul class="x"><li>s<p>1</p></li></ul>{"</li></ul>" * 8}'


def test_many_trailing_breaks_keep_visible_text() -> None:
    assert md(f"x{'<br>' * 128}") == "x"


@pytest.mark.parametrize(
    ("markup", "options"),
    [
        pytest.param(lambda n: f"<p>a{'<br>' * n}x", Markdown(), id="before-text"),
        pytest.param(lambda n: f"<br>{'<br>' * n}x", Markdown(), id="opening-a-run"),
        pytest.param(lambda n: f"<p>a{'<br> ' * n}", Markdown(), id="trailing-with-spaces"),
        pytest.param(lambda n: f"<p>a{'<span><br></span>' * n}", Markdown(), id="trailing-in-wrappers"),
        pytest.param(lambda n: f"<p>a{'<a href=/x><br></a>' * n}", Markdown(), id="trailing-in-links"),
        pytest.param(lambda n: f"<p><a href=/x>link</p><table>{'<br><br><tr>' * n}", Markdown(), id="link-copies-pair"),
        pytest.param(
            lambda n: f"<p><a href=/x>link</p><table>{'<span><br></span><tr>' * n}", Markdown(), id="link-copies-nested"
        ),
        pytest.param(
            lambda n: f"<p><a href=/x>link</p><table>{'<br><span></span><tr>' * n}",
            Markdown(),
            id="link-copies-sibling",
        ),
        pytest.param(
            lambda n: f"<p><a href=https://example.com/>link</p><table>{'<br><tr>' * n}", Markdown(), id="link-copies"
        ),
        pytest.param(
            lambda n: f"<p>a{'<a href=/x><br></a>' * n}", Markdown(strip=["a"]), id="trailing-in-stripped-links"
        ),
        pytest.param(
            lambda n: f"<a href=/y>a{'<br><h3><br></h3>' * n}x</a>", Markdown(), id="around-headings-in-link-text"
        ),
    ],
)
def test_run_of_breaks_is_linear(markup: Callable[[int], str], options: Markdown, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(parse(markup(n)).to_markdown, options), (500, 2000))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("<p>b<br><br><br><br>y", "b  \n\\\n\\\n\\\ny", id="before-text"),
        pytest.param("<br><br><br><br>y", "\\\n\\\n\\\n\\\ny", id="opening-a-run"),
        pytest.param("<p>b<br> <br> <br> <br> ", "b", id="trailing-with-spaces"),
        pytest.param("<p>b<span><br></span><span><br></span><span><br></span>", "b", id="trailing-in-wrappers"),
        pytest.param(
            "<p>b<a href=/z><br></a><a href=/z><br></a><a href=/z><br></a>",
            "b[](/z)[](/z)[](/z)",
            id="trailing-in-links",
        ),
        pytest.param(
            "<a href=/q>b<br><h4><br></h4><br><h4><br></h4><br><h4><br></h4>y</a>",
            "[b  \n\\\n\\\n\\\n\\\n\\\ny](/q)",
            id="around-headings",
        ),
    ],
)
def test_run_of_breaks_renders(source: str, expected: str) -> None:
    assert parse(source).to_markdown() == expected


def test_break_in_stripped_link_is_not_decided_as_link_text() -> None:
    source: Final[str] = "<div>a<br><a href=u><br><p>c</p></a></div>"
    # a stripped link writes no link text, so the paragraph inside it ends the run of breaks as it does without the link
    assert parse(source).to_markdown(Markdown(strip=["a"])) == "a\n\nc"
    assert parse("<div>a<br><br><p>c</p></div>").to_markdown() == "a\n\nc"


def test_break_holding_content_is_not_decided_by_that_content() -> None:
    document: Final[Document] = parse("<p>a<br><br>x")
    text: Final[Node] = document.select("p")[0].children[-1]
    document.select("br")[1].append(text)
    # the first break sees the text inside the second, which has nothing after it
    assert document.to_markdown() == "a"


def test_run_of_breaks_is_not_decided_by_a_break_holding_content() -> None:
    document: Final[Document] = parse(f"<p>a{'<br>' * 11}z")
    document.select("br")[-1].append(Text("y"))
    assert document.to_markdown() == "a  \n" + "\\\n" * 10 + "z"


@pytest.mark.parametrize("wrapper", [pytest.param("a", id="link"), pytest.param("span", id="inline")])
def test_break_nested_in_unfunded_link_copy(wrapper: str) -> None:
    href = "u" * 300
    document = parse(f"<div><div><a href={href}>1</div>2</div>3</div>4")
    copy = document.select("a")[-1]
    for child in list(copy.children):
        child.extract()
    copy.insert_before(*(Element("br") for _ in range(10)))
    copy.append(Element(wrapper, {"href": "x"}, children=[Element("br")]))
    copy.append(Element("div", children=[Text("z")]))
    assert document.to_markdown().endswith("\n\nz")


def test_break_in_unfunded_link_copy_is_not_decided_by_the_link_before_it() -> None:
    href: Final[str] = "u" * 300
    document: Final[Document] = parse(f"<div><div><a href={href}>1</div>2</div>3</div>4")
    copy: Final[Element] = document.select("a")[-1]
    for child in list(copy.children):
        child.extract()
    copy.insert_before(*(Element("br") for _ in range(10)))
    copy.append(Element("br"))
    copy.append(Element("div", children=[Text("z")]))
    assert document.to_markdown() == f"[1]({href})\n\n[2]({href})\n\n" + "\\\n" * 10 + "\n\nz"


@pytest.mark.parametrize(
    "separator",
    [
        pytest.param("\n", id="lf"),
        pytest.param("\r", id="cr"),
        pytest.param("\t", id="tab"),
        pytest.param("\f", id="form-feed"),
    ],
)
@pytest.mark.parametrize(
    "attribute", [pytest.param("src", id="src"), pytest.param("alt", id="alt"), pytest.param("title", id="title")]
)
def test_image_url_whitespace_survives_markdown(separator: str, attribute: str) -> None:
    fragment: Final[Element] = parse_fragment("<img>")
    image: Final[Element] = fragment.select("img")[0]
    image.attrs["src"] = f'a{separator}&<"b'
    image.attrs["alt"] = 'x&<"'
    image.attrs["title"] = 'title&<"'
    rendered: Final[str] = MarkdownIt("commonmark", {"html": True}).render(fragment.to_markdown())
    result: Final[Element] = parse_fragment(rendered).select("img")[0]
    assert result.attr(attribute) == image.attr(attribute)


def test_image_url_whitespace_without_optional_attributes() -> None:
    fragment: Final[Element] = parse_fragment('<img src="a\nb">')
    rendered: Final[str] = MarkdownIt("commonmark", {"html": True}).render(fragment.to_markdown())
    assert parse_fragment(rendered).select("img")[0].attr("src") == "a\nb"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<h1>One</h1>", "# One", id="h1"),
        pytest.param("<h2>Two</h2>", "## Two", id="h2"),
        pytest.param("<h3>Three</h3>", "### Three", id="h3"),
        pytest.param("<h4>Four</h4>", "#### Four", id="h4"),
        pytest.param("<h5>Five</h5>", "##### Five", id="h5"),
        pytest.param("<h6>Six</h6>", "###### Six", id="h6"),
        pytest.param("<h1>A</h1><h2>B</h2>", "# A\n\n## B", id="two-headings-blank-line"),
        pytest.param("<h3>a<br>b</h3>", "### a b", id="heading-break-joins-with-space"),
        pytest.param("<h3>a<br></h3>", "### a", id="heading-trailing-break-dropped"),
        pytest.param(
            "<h1><div><h2>x<br>y</h2>z<br>w</div></h1>",
            "# x y z w",
            id="nested-heading-keeps-break-as-space",
        ),
        pytest.param("<h3><p>x</p></h3>", "### x", id="heading-paragraph-stays-in-heading"),
        pytest.param("<h2>a<p>b</p>c</h2>", "## a b c", id="heading-block-edges-read-as-spaces"),
        pytest.param("<h2><div>a</div><div>b</div></h2>", "## a b", id="heading-sibling-blocks-join"),
        pytest.param("<h1><pre>x\n</pre></h1>", "# `x`", id="heading-code-block-reads-as-code-span"),
        pytest.param("<h1><pre>x<br></pre></h1>", "# `x`", id="heading-code-block-last-break-draws-nothing"),
        pytest.param("<h1><pre>x<br><br></pre></h1>", "# `x `", id="heading-code-block-keeps-an-empty-last-line"),
        pytest.param("<h1><pre><br></pre>x</h1>", "# x", id="heading-code-block-of-one-break"),
        pytest.param("<h1><table><tr><th>a</th><td>b</td></tr></table></h1>", "# a b", id="heading-table-cells-split"),
        pytest.param("<h1><pre></pre>x</h1>", "# x", id="heading-empty-code-block"),
    ],
)
def test_headings(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<ul><li>Price<hr></li></ul>", id="tight-item"),
        pytest.param("<p>Price</p><hr>", id="paragraph"),
    ],
)
def test_rule_after_text_keeps_blank_line(html: str) -> None:
    markdown = parse(html).to_markdown(Markdown(document=Markdown.Document(block_spacing="single")))
    assert "<hr />" in MarkdownIt("gfm-like", {"linkify": False}).render(markdown)


@pytest.mark.parametrize("prefix", [pytest.param("", id="leading"), pytest.param("price", id="after-text")])
def test_converted_rule_stays_out_of_table(prefix: str) -> None:
    page = parse(f"<ul><li>| Price<div>{prefix}<hr></div></li></ul>")
    markdown = page.to_markdown(Markdown(converters={"div": lambda _, content: content}))
    assert "<hr />" in MarkdownIt("gfm-like", {"linkify": False}).render(markdown)


def test_setext_heading_keeps_block_content() -> None:
    config: Final[Markdown] = Markdown(headings=Markdown.Headings(style="setext"))
    assert parse_fragment("<h1>a<p>b</p></h1>").to_markdown(config) == "a b\n==="


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>Hello world</p>", "Hello world", id="paragraph"),
        pytest.param("<p>one</p><p>two</p>", "one\n\ntwo", id="two-paragraphs"),
        pytest.param("<div>a</div><div>b</div>", "a\n\nb", id="divs"),
        pytest.param("<p>a\n  b\t c</p>", "a b c", id="collapse-whitespace"),
        # &#13; injects a real U+000D past the CR->LF preprocessor fold; CR is HTML
        # whitespace, so it collapses and trims like the rest of the set.
        pytest.param("<p>a&#13;&#13;b</p>", "a b", id="collapse-carriage-return"),
        pytest.param("<p>  leading trailing  </p>", "leading trailing", id="trim-edges"),
        pytest.param("<p>\ufeffx</p>", "&#65279;x", id="leading-bom-encoded"),
        pytest.param("<span>\ufeffx</span>", "&#65279;x", id="leading-bom-in-inline-root"),
        pytest.param("<br><p>\ufeffx</p>", "&#65279;x", id="leading-bom-after-trimmed-break"),
        pytest.param("<p>a\ufeffx</p>", "a\ufeffx", id="interior-bom-unchanged"),
        pytest.param("<h1>\ufeffx</h1>", "# \ufeffx", id="heading-bom-after-marker"),
        pytest.param("<section><p>x</p></section>", "x", id="transparent-container"),
        pytest.param("<p>x<svg><style>.c{fill:red}</style></svg>y</p>", "xy", id="svg-style-suppressed"),
        pytest.param("<p>x<svg><script>a=1</script></svg>y</p>", "xy", id="svg-script-suppressed"),
    ],
)
def test_blocks_and_whitespace(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p><strong>s</strong></p>", "**s**", id="strong"),
        pytest.param("<p><b>b</b></p>", "**b**", id="b"),
        pytest.param("<p><em>e</em></p>", "*e*", id="em"),
        pytest.param("<p><i>i</i></p>", "*i*", id="i"),
        pytest.param("<p><del>d</del></p>", "~~d~~", id="del"),
        pytest.param("<p><s>s</s></p>", "~~s~~", id="s"),
        pytest.param("<p><strike>k</strike></p>", "~~k~~", id="strike"),
        pytest.param("<p>a <b>bold</b> b</p>", "a **bold** b", id="inline-in-text"),
        pytest.param("<p>a<b> bold </b>b</p>", "a **bold** b", id="chomp-inner-space"),
        pytest.param("<p>a<b></b>b</p>", "ab", id="empty-emphasis-dropped"),
        pytest.param("<p><em>x <strong>y</strong></em></p>", "*x **y***", id="nested-emphasis"),
        pytest.param("<p><span>plain</span></p>", "plain", id="span-transparent"),
        pytest.param("<p><mark>m</mark></p>", "m", id="passthrough-inline"),
        pytest.param("<strong>a<p>x</p>c</strong>", "**a**\n\n**x**\n\n**c**", id="emphasis-reopens-per-block"),
        pytest.param("<em><p>a</p><p>b</p></em>", "*a*\n\n*b*", id="emphasis-over-paragraphs"),
        pytest.param("<em>x <strong>y<p>z</p></strong></em>", "*x **y***\n\n***z***", id="nested-emphasis-reopens"),
        pytest.param("<strong>a<p></p></strong>", "**a**", id="emphasis-before-empty-block"),
        pytest.param("<span>a<p>x</p>c</span>", "a\n\nx\n\nc", id="inline-text-after-block-opens-block"),
        pytest.param("<strong>a<ul><li>i</li></ul>c</strong>", "**a**\n\n- **i**\n\n**c**", id="emphasis-around-list"),
        pytest.param("<em>a<blockquote>b</blockquote>c</em>", "*a*\n\n> *b*\n\n*c*", id="emphasis-around-quote"),
        pytest.param("<hr><code><hr>a</code>", "---\n\n`a`", id="code-span-holding-a-block-opens-its-line"),
        pytest.param("<hr><kbd><hr>a</kbd>", "---\n\n`a`", id="keyboard-input-holding-a-block-opens-its-line"),
        pytest.param("<hr><samp><hr>a</samp>", "---\n\n`a`", id="sample-output-holding-a-block-opens-its-line"),
    ],
)
def test_inline_emphasis(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p><i>&nbsp;</i></p>", "<em>\u00a0</em>", id="emphasis-only-nbsp"),
        pytest.param("<p><b>&nbsp;x</b></p>", "<strong>\u00a0x</strong>", id="strong-leading-nbsp"),
        pytest.param("<p><b>x&nbsp;</b></p>", "<strong>x\u00a0</strong>", id="strong-trailing-nbsp"),
        pytest.param("<p>a<b>&nbsp;</b>z</p>", "a<strong>\u00a0</strong>z", id="strong-between-text"),
    ],
)
def test_nonbreaking_space_emphasis(html: str, expected: str) -> None:
    assert md(html) == expected


_UNICODE_SPACES: Final[list[pytest.ParameterSet]] = [
    pytest.param("\u00a0", id="nbsp"),
    pytest.param("\u1680", id="ogham"),
    pytest.param("\u2000", id="en-quad"),
    pytest.param("\u200a", id="hair"),
    pytest.param("\u202f", id="narrow-nbsp"),
    pytest.param("\u205f", id="medium-math"),
    pytest.param("\u3000", id="ideographic"),
]


@pytest.mark.parametrize("space", _UNICODE_SPACES)
def test_unicode_space_emphasis(space: str) -> None:
    assert md(f"<p><b>{space}</b></p>") == f"<strong>{space}</strong>"


@pytest.mark.parametrize("space", _UNICODE_SPACES)
def test_unicode_space_between_letters_round_trip(space: str) -> None:
    output: Final[str] = md(f"<p>x{space}y</p>")
    paragraph: Final[Element | None] = parse_fragment(MarkdownIt("commonmark").render(output)).find("p")
    assert paragraph is not None
    assert (output, paragraph.text) == (f"x{space}y", f"x{space}y")


@pytest.mark.parametrize("space", _UNICODE_SPACES)
@pytest.mark.parametrize(
    ("before", "after"),
    [pytest.param("", "x", id="leading"), pytest.param("x", "", id="trailing")],
)
def test_unicode_space_at_a_prose_edge_is_a_reference(space: str, before: str, after: str) -> None:
    output: Final[str] = md(f"<p>{before}{space}{after}</p>")
    paragraph: Final[Element | None] = parse_fragment(MarkdownIt("commonmark").render(output)).find("p")
    assert paragraph is not None
    assert (output, paragraph.text) == (f"{before}&#{ord(space)};{after}", f"{before}{space}{after}")


@pytest.mark.parametrize(
    "suffix", [pytest.param("", id="none"), pytest.param(" ", id="space"), pytest.param("\n", id="newline")]
)
def test_multiple_unicode_spaces_at_prose_end(suffix: str) -> None:
    output: Final[str] = md(f"<p>x&nbsp;&nbsp;{suffix}</p>")
    paragraph: Final[Element | None] = parse_fragment(MarkdownIt("commonmark").render(output)).find("p")
    assert paragraph is not None
    assert (output, paragraph.text) == (
        "x&#160;&#160;",
        "x\u00a0\u00a0",
    )


def test_unicode_space_after_non_ascii_letter_at_prose_end() -> None:
    output: Final[str] = md("<p>xé&nbsp;</p>")
    paragraph: Final[Element | None] = parse_fragment(MarkdownIt("commonmark").render(output)).find("p")
    assert paragraph is not None
    assert (output, paragraph.text) == ("xé&#160;", "xé\u00a0")


def test_unicode_space_before_non_ascii_letter_at_prose_start() -> None:
    output: Final[str] = md("<p>&nbsp;é</p>")
    paragraph: Final[Element | None] = parse_fragment(MarkdownIt("commonmark").render(output)).find("p")
    assert paragraph is not None
    assert (output, paragraph.text) == ("&#160;é", "\u00a0é")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("<h4>&nbsp;é</h4>", "#### &#160;é", id="leading"),
        pytest.param("<h4>x&nbsp;y</h4>", "#### x&#160;y", id="middle"),
        pytest.param("<h4>x&nbsp;</h4>", "#### x&#160;", id="trailing"),
    ],
)
def test_heading_non_ascii_space_stays_after_markdown_reparse(source: str, expected: str) -> None:
    first: Final[str] = md(source)
    second: Final[str] = md(MarkdownIt("commonmark").render(first))
    assert (first, second) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("<strong><del>😀</del>1</strong>", "<strong><del>😀</del>1</strong>", id="nested-unicode"),
        pytest.param(
            "<strong><strong>a\\</strong><strong>b</strong></strong>",
            "<strong><strong>a\\\\</strong><strong>b</strong></strong>",
            id="nested-backslash",
        ),
        pytest.param("<b>_<br> <br></b>c", "**\\_<br><br>** c", id="repeated-breaks"),
        pytest.param(
            "d<b>😀=</b><del>;<strong>&gt",
            "d<strong>😀=</strong><del>;<strong>></strong></del>",
            id="adjacent-unicode-and-strike",
        ),
        pytest.param(
            "<b><b>\\ </b><strong>\\<g></b>~",
            "<strong><strong>\\\\</strong> <strong>\\\\</strong></strong><strong>\\~</strong>",
            id="nested-escaped-text",
        ),
        pytest.param("&nbsp<i>\\</i><i>(<i>", "&#160;<em>\\\\</em><em>(</em>", id="adjacent-backslash"),
        pytest.param("<i>x</i><i>\\</i>", "<em>x</em><em>\\\\</em>", id="backslash-after-emphasis"),
        pytest.param("<i>\\</i><i>x</i>", "<em>\\\\</em><em>x</em>", id="backslash-before-emphasis"),
        pytest.param(
            ";<strong><b>d </b><b>\\<t",
            ";<strong><strong>d</strong> <strong>\\\\</strong></strong>",
            id="single-backslash-in-nested-emphasis",
        ),
        pytest.param(
            "<del>[</del>\\<em><em>h|</em>>(<br><del><br><el",
            "<del>\\[</del>\\\\<em><em>h|</em>>(</em>",
            id="nested-punctuation-after-backslash",
        ),
        pytest.param("é<del>😀<del>", "é<del>😀</del>", id="unicode-before-strike"),
        pytest.param("<del><i></i>😀</del>a", "<del>😀</del>a", id="unicode-strike-before-text"),
        pytest.param("c<b>😀<em>", "c<strong>😀</strong>", id="unicode-strong-after-text"),
        pytest.param(
            "<ol><del><i></i>></ol><em>é<br></em>p",
            "<del>></del>\n\n<em>é<br></em>p",
            id="unicode-emphasis-before-break",
        ),
    ],
)
def test_emphasis_stays_after_markdown_reparse(source: str, expected: str) -> None:
    first: Final[str] = md(source)
    second: Final[str] = md(MarkdownIt("commonmark").render(first))
    assert (first, second) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "<p><em>[Image OCR]<br>text<br>[End OCR]</em></p>",
            "*\\[Image OCR\\]  \ntext  \n\\[End OCR\\]*",
            id="text-between",
        ),
        pytest.param("<p><em>a<br>&amp;<br>b</em></p>", "*a  \n&  \nb*", id="decoded-text-between"),
        pytest.param("<p><em>a<br><code>c</code><br>b</em></p>", "*a  \n`c`  \nb*", id="inline-element-between"),
        pytest.param(
            "<p><em>a<br><span><style>x</style>y</span><br>b</em></p>", "*a  \ny  \nb*", id="text-after-dropped"
        ),
        pytest.param("<p><em>a<br><br>b</em></p>", "*a<br><br>b*", id="adjacent"),
        pytest.param("<p><em>a<br> <br>b</em></p>", "*a<br><br> b*", id="space-between"),
        pytest.param("<p><em>a<br>&#8195;<br>b</em></p>", "*a<br>\u2003<br>b*", id="non-ascii-space-between"),
        pytest.param("<p><em>a<br><span> </span><br>b</em></p>", "*a<br><br> b*", id="blank-element-between"),
        pytest.param("<p><em>a<br><script>x</script><br>b</em></p>", "*a<br><br>b*", id="dropped-element-between"),
        pytest.param(
            "<p><em>a<br><span><style>x</style></span><br>b</em></p>", "*a<br><br>b*", id="dropped-text-between"
        ),
        pytest.param("<p><em>a<br>b<br><br>c</em></p>", "*a  \nb<br><br>c*", id="adjacent-after-separated"),
        pytest.param("<p><em>a<br><br>b<br>c</em></p>", "*a<br><br>b  \nc*", id="separated-after-adjacent"),
    ],
)
def test_emphasis_breaks_are_tags_only_when_adjacent(source: str, expected: str) -> None:
    first: Final[str] = md(source)
    second: Final[str] = md(MarkdownIt("commonmark").render(first))
    assert (first, second) == (expected, expected)


def test_emphasis_breaks_around_converted_element_are_tags() -> None:
    config: Final[Markdown] = Markdown(converters={"span": lambda _element, content: content})
    assert parse("<p><em>a<br><span>s</span><br>b</em></p>").to_markdown(config) == "*a<br>s<br>b*"


@pytest.mark.parametrize(
    ("source", "tag", "expected"),
    [
        pytest.param(
            "<div><p><em>[Image OCR]<br>MOCK<br>[End OCR]</em></p></div>",
            "u",
            "*\\[Image OCR\\]  \nMOCK  \n\\[End OCR\\]*",
            id="no-converted-element-follows",
        ),
        pytest.param(
            "<p><em>[x]</em></p><p><u>y</u></p>", "u", "*\\[x\\]*\n\ny", id="converted-element-past-the-block"
        ),
        pytest.param("<p><em>[x]</em><u> y</u></p>", "u", "<em>\\[x\\]</em> y", id="converted-next-sibling"),
        pytest.param(
            "<p><em>[x]</em><span><u> y</u></span></p>", "u", "<em>\\[x\\]</em> y", id="converted-first-descendant"
        ),
        pytest.param("<p><em>[x]</em><b><u>y</u></b></p>", "u", "*\\[x\\]*__y__", id="converted-inside-emphasis-after"),
        pytest.param("<p><u><em>[x]</em></u> y</p>", "u", "<em>\\[x\\]</em> y", id="converted-enclosing-element"),
        pytest.param(
            "<div><u><p><em>[x]</em></p></u></div>", "u", "<em>\\[x\\]</em>", id="block-ends-converted-content"
        ),
        pytest.param(
            "<p><b>x <em>a.</em><em>b</em></b>c</p>", "u", "<strong>x *a.*_b_</strong>c", id="enclosing-emphasis-closes"
        ),
        pytest.param(
            "<p><b>x <em>a.</em><em>b</em></b>c</p>", "b", "x *a.*<em>b</em>c", id="converted-enclosing-emphasis"
        ),
    ],
)
def test_emphasis_close_reads_past_elements_without_converters(source: str, tag: str, expected: str) -> None:
    config: Final[Markdown] = Markdown(converters={tag: lambda _element, content: content})
    assert parse(source).to_markdown(config) == expected


@pytest.mark.parametrize("source", ["<i>.<i>x</i></i>", "<em>.<i>x</i></em>"])
def test_nested_emphasis_after_punctuation_keeps_separate_delimiters(source: str) -> None:
    assert md(source) == "*._x_*"


def test_strike_after_emphasis_with_leading_text_keeps_delimiters() -> None:
    assert md("x<em>a</em><del>b</del>") == "x*a*~~b~~"


def test_emphasis_after_literal_tilde_keeps_punctuation() -> None:
    assert md("~<em>!</em>") == "\\~*!*"


def test_empty_text_before_strike_keeps_markup() -> None:
    root: Final[Element] = Element("p", children=[Text(""), Element("del", children=[Text("x")])])
    assert root.to_markdown() == "~~x~~"


@pytest.mark.parametrize(
    ("children", "expected"),
    [
        pytest.param([Text(""), Element("em", children=[Text("é")])], "*é*", id="empty-before"),
        pytest.param(
            [Element("em", children=[Text("é")]), Element("span", children=[Text("x")])], "*é*x", id="element-after"
        ),
        pytest.param([Element("em", children=[Text("é")]), Text("")], "*é*", id="empty-after"),
    ],
)
def test_unicode_emphasis_ignores_empty_or_element_siblings(children: list[Element | Text], expected: str) -> None:
    assert Element("p", children=children).to_markdown() == expected


def test_unrelated_empty_emphasis_does_not_change_breaks() -> None:
    assert md("<strong><b></b></strong><p><i><br></i><br>é") == "\\\n\\\né"


def test_backslash_emphasis_without_emphasis_sibling() -> None:
    assert md("<p><i>\\</i></p>") == "*\\\\*"


def test_repeated_breaks_in_emphasis_after_foreign_element() -> None:
    assert md("<b>x<svg></svg><br><br>y</b>") == "**x<br><br>y**"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>x&nbsp;<span>y</span></p>", "x\u00a0y", id="followed-by-inline-text"),
        pytest.param("<p>x&nbsp;<span></span></p>", "x&#160;", id="followed-by-empty-inline"),
    ],
)
def test_unicode_space_at_text_node_end(html: str, expected: str) -> None:
    assert md(html) == expected


def test_unicode_space_at_text_node_root_end() -> None:
    assert Text("x\u00a0").to_markdown() == "x&#160;"


def test_next_line_control_remains_literal() -> None:
    assert Text("x\u0085").to_markdown() == "x\u0085"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p><code>x&nbsp;</code></p>", "`x\u00a0`", id="code-span"),
        pytest.param("<p><a href='/'>x&nbsp;</a></p>", "[x\u00a0](/)", id="link-label"),
    ],
)
def test_unicode_space_inside_delimiters(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>x&nbsp;</p>", "x\u00a0", id="trailing"),
        pytest.param("<p>&nbsp;x</p>", "\u00a0x", id="leading"),
    ],
)
def test_unicode_space_with_escaping_disabled(html: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(escaping=Markdown.Escaping(mode="none"))) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>x&nbsp;</p>", "x", id="trailing"),
        pytest.param("<p>&nbsp;x</p>", "x", id="leading"),
        pytest.param("<p>x&nbsp;y</p>", "x y", id="middle"),
        pytest.param("<p>a<br>&nbsp;# b</p>", "a  \n\\# b", id="heading-after-break"),
    ],
)
def test_unicode_space_with_transliteration(html: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(document=Markdown.Document(transliterate=True))) == expected


@pytest.mark.parametrize("tag", ["code", "kbd", "samp"])
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("plain", "`plain`", id="plain"),
        pytest.param("`edge`", "`` `edge` ``", id="backtick-edges"),
        pytest.param("a``b", "```a``b```", id="backtick-run"),
        pytest.param("a<br>b", "`a b`", id="line-break"),
        pytest.param("", "", id="empty"),
        pytest.param("<b>x</b>", "`x`", id="nested-markup"),
    ],
)
def test_code_elements_preserve_text(tag: str, content: str, expected: str) -> None:
    assert md(f"<{tag}>{content}</{tag}>") == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param('<p><a href="http://x.com">link</a></p>', "[link](http://x.com)", id="link"),
        pytest.param('!<a href="/x">x</a>', "\\![x](/x)", id="bang-before-link"),
        pytest.param('a!<a href="/x">x</a>', "a\\![x](/x)", id="bang-before-link-mid-line"),
        pytest.param('!!<a href="/x">x</a>', "!\\![x](/x)", id="two-bangs-before-link"),
        pytest.param('! <a href="/x">x</a>', "! [x](/x)", id="bang-separated-from-link"),
        pytest.param('!<a href="/x"></a>', "\\![](/x)", id="bang-before-empty-link"),
        pytest.param(r'\!<a href="/x">x</a>', r"\\\![x](/x)", id="literal-backslash-before-bang-link"),
        pytest.param('<p><a href="/p" title="T">l</a></p>', '[l](/p "T")', id="link-title"),
        pytest.param("<p><a>no href</a></p>", "no href", id="link-no-href"),
        pytest.param('<p><a href="a b">l</a></p>', "[l](<a b>)", id="link-space-url"),
        pytest.param(
            '<a href="http://x.com" title="The &quot;Goog&quot;">G</a>',
            '[G](http://x.com "The \\"Goog\\"")',
            id="link-title-escapes-quote",
        ),
        pytest.param('<a href="http://x"><div>hi</div></a>', "[hi](http://x)", id="block-in-anchor-flattens"),
        pytest.param(
            '<a href="http://x"><div><img src="http://y/i.png"></div></a>',
            "[![](http://y/i.png)](http://x)",
            id="block-image-in-anchor-flattens",
        ),
        pytest.param('<p><img src="i.png" alt="cat"></p>', "![cat](i.png)", id="image"),
        pytest.param("<p><img></p>", "![](<>)", id="image-empty"),
        pytest.param('<p><img title="t"></p>', '![](<> "t")', id="image-empty-src-with-title"),
        pytest.param('<p><a href="">x</a></p>', "[x](<>)", id="link-empty-href"),
        pytest.param('<p><a href="" title="t">x</a></p>', '[x](<> "t")', id="link-empty-href-with-title"),
        pytest.param('<p><img src="a b.png" alt="x"></p>', "![x](<a b.png>)", id="image-space-url"),
        pytest.param('<img src="/i.jpg" alt="a]b">', "![a\\]b](/i.jpg)", id="image-alt-escapes-bracket"),
        pytest.param(
            '<img src="/i.jpg" alt="a[b\\c">', "![a\\[b\\\\c](/i.jpg)", id="image-alt-escapes-open-and-backslash"
        ),
        pytest.param('<p><img alt="`" src="x">`</p>', "![\\`](x)\\`", id="image-alt-escapes-backtick"),
        pytest.param('<a href="/u" title="a\\b">L</a>', '[L](/u "a\\\\b")', id="link-title-escapes-backslash"),
        pytest.param(
            '<img src="/i.jpg" alt="Alt text" title="Optional title">',
            '![Alt text](/i.jpg "Optional title")',
            id="image-title",
        ),
        pytest.param("x<a href='h'> t </a>y", "x [t](h) y", id="link-edge-spaces-move-outside"),
        pytest.param("x<a href='h'><b> t</b></a>y", "x [**t**](h)y", id="link-space-inside-emphasis-moves-outside"),
        pytest.param("<a href='h'> t</a>", "[t](h)", id="link-leading-space-at-line-start-dropped"),
        pytest.param("x<a href='h'></a>y", "x[](h)y", id="link-empty-text-keeps-brackets"),
        pytest.param("x<b><a href='h'> t</a></b>", "x **[t](h)**", id="link-inside-emphasis-opens-both"),
        pytest.param('<p><a href="t" title="\n&gt;">x</a></p>', '[x](t "&#10;>")', id="link-title-line-break"),
        pytest.param('<p><img src="i" title="a&#13;b"></p>', '![](i "a&#13;b")', id="image-title-carriage-return"),
        pytest.param(
            '<p><a href="t" title="a&amp;amp;">x</a></p>', '[x](t "a\\&amp;")', id="link-title-escapes-reference"
        ),
        pytest.param('<p><a href="t" title="a &amp; b">x</a></p>', '[x](t "a & b")', id="link-title-keeps-bare-amp"),
        pytest.param(
            '<p><a href="t" title="&lt;b&gt;a&lt;">x</a></p>', '[x](t "\\<b>a\\<")', id="link-title-escapes-angle"
        ),
        pytest.param('<p><img src="i" title="&lt;b&gt;"></p>', '![](i "\\<b>")', id="image-title-escapes-angle"),
        pytest.param('<p><a href="t" title="a &lt; b">x</a></p>', '[x](t "a < b")', id="link-title-keeps-spaced-angle"),
        pytest.param('<a href="/t"><pre>x\ny</pre></a>', "[`x y`](/t)", id="code-block-in-link-text"),
        pytest.param('<a href="/t"><pre>x<br>y<br></pre></a>', "[`x y`](/t)", id="code-block-breaks-in-link-text"),
        pytest.param('<a href="/t">x<br><pre> </pre></a>', "[x  \n` `](/t)", id="break-before-a-spaced-code-block"),
        pytest.param(
            '<br><a href="/t"><pre> </pre></a>', "\\\n[` `](/t)", id="break-before-a-link-of-a-spaced-code-block"
        ),
        pytest.param('<a href="/t"><br><pre><br></pre></a>', "[](/t)", id="break-before-an-empty-code-block"),
        pytest.param('<a href="/t">x<br><pre></pre>y</a>', "[x  \ny](/t)", id="break-over-an-empty-code-block"),
        pytest.param(
            '<a href="/t"><h1><math><mtext>a<br>b</mtext></math></h1></a>',
            "[a  \nb](/t)",
            id="heading-break-under-foreign-content-in-link-text",
        ),
        pytest.param('<a href="/t"><h1>a<br>b</h1></a>', "[a  \nb](/t)", id="heading-break-in-link-text"),
        pytest.param('<a href="/t"><h1><p>a<br>b</p></h1></a>', "[a  \nb](/t)", id="heading-block-break-in-link-text"),
        pytest.param(
            '<a href="/t"><h1><ul><li><br>b</li></ul></h1></a>', "\\\n[b](/t)", id="heading-list-break-in-link-text"
        ),
        pytest.param(
            '<a href="/t"><h1><table><tr><td>a<br>b</td></tr></table></h1></a>',
            "[a  \nb](/t)",
            id="heading-table-break-in-link-text",
        ),
        pytest.param('<a href="/t"><div>x<br>y</div></a>', "[x  \ny](/t)", id="break-in-block-in-link-text"),
        pytest.param('<p><img src="/i" alt="<p>"></p>', "![\\<p>](/i)", id="image-alt-escapes-tag"),
        pytest.param(
            '<p><img src="/i" alt="a*b* x_y_"></p>', "![a\\*b\\* x\\_y\\_](/i)", id="image-alt-escapes-emphasis"
        ),
        pytest.param(
            '<p><img src="/i" alt="&amp;amp; ~~s~~"></p>',
            "![\\&amp; \\~\\~s\\~\\~](/i)",
            id="image-alt-escapes-reference",
        ),
        pytest.param('<p><img src="/i" alt="a\n# b&#13;c"></p>', "![a&#10;# b&#13;c](/i)", id="image-alt-line-breaks"),
        pytest.param('<p><img src="/i" alt="é*"></p>', "![é\\*](/i)", id="image-alt-escapes-after-non-ascii"),
    ],
)
def test_links_and_images(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(Markdown(), id="inline"),
        pytest.param(Markdown(links=Markdown.Links(style="reference")), id="reference"),
        pytest.param(Markdown(escaping=Markdown.Escaping(mode="all")), id="already-escaped"),
    ],
)
def test_bang_before_link_keeps_link_semantics(config: Markdown) -> None:
    output: Final[str] = parse('!<a href="/x">x</a>').to_markdown(config)
    assert MarkdownIt("commonmark").render(output) == '<p>!<a href="/x">x</a></p>\n'


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>say <code>x = 1</code></p>", "say `x = 1`", id="code-span"),
        pytest.param("<p><code>a`b</code></p>", "``a`b``", id="code-span-backtick"),
        pytest.param("<p><code>`edge`</code></p>", "`` `edge` ``", id="code-span-backtick-edge"),
        pytest.param("<p><code>a\n> b</code></p>", "`a > b`", id="code-span-line-ending"),
        pytest.param("<p>`<code>a\n# b</code></p>", "\\`<code>a \\# b</code>", id="code-span-html-line-ending"),
        pytest.param("<pre><code>line1\nline2</code></pre>", "```\nline1\nline2\n```", id="pre-code"),
        pytest.param(
            '<pre><code class="language-python">x=1</code></pre>',
            "```python\nx=1\n```",
            id="pre-code-language",
        ),
        pytest.param("<pre>raw\ntext</pre>", "```\nraw\ntext\n```", id="pre-no-code"),
        pytest.param("<pre><code>a```b</code></pre>", "````\na```b\n````", id="pre-grows-fence"),
        pytest.param("<code><ul><li>one</li><li>two</li></ul></code>", "`one two`", id="code-list-boundaries"),
        pytest.param("<code><p>one</p><p>two</p></code>", "`one two`", id="code-paragraph-boundaries"),
        pytest.param("<code>before<p>inside</p>after</code>", "`before inside after`", id="code-block-edges"),
        pytest.param("<code>before <p>after</p></code>", "`before after`", id="code-existing-space-before-block"),
        pytest.param("<code>before<p> after</p></code>", "`before after`", id="code-existing-space-in-block"),
        pytest.param("<code>before\t<p>after</p></code>", "`before\tafter`", id="code-existing-tab-before-block"),
        pytest.param("<code>before<p>\tafter</p></code>", "`before\tafter`", id="code-existing-tab-in-block"),
        pytest.param("<code>before<br><p>after</p></code>", "`before after`", id="code-break-before-block"),
        pytest.param(
            "<pre><code><ul><li>one</li><li>two</li></ul></code></pre>",
            "```\none\ntwo\n```",
            id="pre-code-list-boundaries",
        ),
        pytest.param("<pre><code><p>one</p><p>two</p></code></pre>", "```\none\ntwo\n```", id="pre-code-paragraphs"),
        pytest.param(
            "<pre><code>before\n<p>after</p></code></pre>", "```\nbefore\nafter\n```", id="pre-existing-newline"
        ),
        pytest.param(
            "<pre><code>before<p>\nafter</p></code></pre>", "```\nbefore\n\nafter\n```", id="pre-newline-in-block"
        ),
        pytest.param(
            "<pre><code>before <p>after</p></code></pre>", "```\nbefore \nafter\n```", id="pre-space-before-block"
        ),
        pytest.param("<pre><code>a<br>b</code></pre>", "```\na\nb\n```", id="pre-code-break"),
        pytest.param("<pre><code>a<span>b</span>c</code></pre>", "```\nabc\n```", id="pre-code-inline-adjacent"),
        pytest.param("<p>x<code> a </code>y</p>", "x`  a  `y", id="code-span-edge-spaces"),
        pytest.param("<p><code> `a` </code></p>", "``  `a`  ``", id="code-span-edge-spaces-and-backticks"),
        pytest.param("<p>x<code>  </code>y</p>", "x`  `y", id="code-span-only-spaces"),
        pytest.param("<p>x<code> a</code>y</p>", "x` a`y", id="code-span-one-edge-space"),
        pytest.param("<pre>x<br><br>y</pre>", "```\nx\n\ny\n```", id="pre-repeated-break"),
        pytest.param("<pre><br>y</pre>", "```\n\ny\n```", id="pre-leading-break"),
        pytest.param("<pre>x<p><br></p></pre>", "```\nx\n\n```", id="pre-break-opening-block"),
        pytest.param(
            "<pre><table><tr><th>a</th><td>b</td></tr></table></pre>", "```\na\nb\n```", id="pre-table-cells-on-lines"
        ),
        pytest.param("<pre>a<script>s</script>b</pre>", "```\nab\n```", id="pre-skips-script"),
        pytest.param("<pre><svg><td>a</td><td>b</td></svg></pre>", "```\nab\n```", id="pre-foreign-cells-stay-inline"),
        pytest.param(
            "First <code>blah blah<br />blah blah</code> second",
            "First `blah blah blah blah` second",
            id="br-in-code-keeps-boundary",
        ),
        pytest.param(
            "<p>x <code>a<span>b</span><svg>s</svg><template>t</template><!--c-->d</code> y</p>",
            "x `absd` y",
            id="code-span-flattens-nested-content",
        ),
    ],
)
def test_code(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<del><del>x</del></del>", "<del><del>x</del></del>", id="strike-nested-del"),
        pytest.param("<s><s>x</s></s>", "<s><s>x</s></s>", id="strike-nested-s"),
        pytest.param(
            "<strike><strike>x</strike></strike>", "<strike><strike>x</strike></strike>", id="strike-nested-strike"
        ),
        pytest.param(
            "<del><del><del>x</del></del></del>", "<del><del><del>x</del></del></del>", id="strike-nested-deep"
        ),
        pytest.param("<s><b>x</b></s>", "~~**x**~~", id="strike-around-strong"),
        pytest.param("<p><del>a</del><del>b</del></p>", "~~a~~<del>b</del>", id="strike-adjacent"),
        pytest.param("<p><code>a</code><code>b</code></p>", "`a`<code>b</code>", id="code-adjacent"),
        pytest.param(
            "<p><code>a</code><code>*x*</code></p>", "`a`<code>\\*x\\*</code>", id="code-adjacent-escapes-content"
        ),
        pytest.param("<p><i>a</i><i>b</i></p>", "*a*_b_", id="emphasis-adjacent-alternates"),
        pytest.param("<p><i>a</i><i>b</i> c</p>", "*a*_b_ c", id="emphasis-adjacent-alternates-before-space"),
        pytest.param("<p><i>a</i><i>b</i>.</p>", "*a*_b_.", id="emphasis-adjacent-alternates-before-punct"),
        pytest.param("<p><i>a</i><i>b</i>c</p>", "*a*<em>b</em>c", id="emphasis-adjacent-before-letter-html"),
        pytest.param("<p><i>a</i><i>b</i><i>c</i></p>", "*a*<em>b</em>*c*", id="emphasis-adjacent-before-element-html"),
        pytest.param("<p><i>a</i><i>b</i><!-- c-->x</p>", "*a*<em>b</em>x", id="emphasis-adjacent-before-comment-html"),
        pytest.param("<p><b>a</b><b>b</b></p>", "**a**__b__", id="strong-adjacent-alternates"),
        pytest.param("<p><b>a</b><i>b</i></p>", "**a**_b_", id="strong-then-emphasis-alternates"),
        pytest.param("<p><span><i>a</i><i>b</i></span>x</p>", "*a*<em>b</em>x", id="emphasis-adjacent-in-span-html"),
        pytest.param("<p><template><i>a</i><i>b</i></template>x</p>", "x", id="emphasis-in-template-skipped"),
        pytest.param(
            "<p><math><mtext><i>a</i><i>b</i></mtext></math>x</p>",
            "*a*<em>b</em>x",
            id="emphasis-adjacent-in-mtext-html",
        ),
        pytest.param(
            "<a href='h'><div><i>a</i><i>b</i></div>x</a>", "[*a*<em>b</em> x](h)", id="emphasis-adjacent-in-link-html"
        ),
        pytest.param("<p><i>;</i>i</p>", "<em>;</em>i", id="emphasis-close-punct-before-letter"),
        pytest.param("<p>i<i>;</i></p>", "i<em>;</em>", id="emphasis-open-letter-before-punct"),
        pytest.param(
            "<p><b>c<i>\\</i></b></p>",
            "<strong>c<em>\\\\</em></strong>",
            id="emphasis-in-strong-backslash",
        ),
        pytest.param("<p><i>end.</i></p>", "*end.*", id="emphasis-trailing-punct-at-end-keeps-delimiter"),
        pytest.param("<p><i>;</i>.x</p>", "*;*.x", id="emphasis-close-before-punct-keeps-delimiter"),
        pytest.param("<p>.<i>;</i> z</p>", ".*;* z", id="emphasis-open-after-punct-keeps-delimiter"),
        pytest.param("<p>*<i>x</i></p>", "\\**x*", id="escaped-asterisk-before-emphasis-keeps-delimiter"),
        pytest.param("<p><i><i>x</i></i></p>", "*_x_*", id="nested-emphasis-alternates-delimiters"),
        pytest.param("<p><i>;</i><b>x</b></p>", "*;*__x__", id="emphasis-then-strong-adjacent"),
        pytest.param(
            "<p><del>a</del><strong>_</strong></p>", "~~a~~<strong>\\_</strong>", id="strike-before-strong-punct"
        ),
        pytest.param("<p><del>a</del><em>_</em></p>", "~~a~~<em>\\_</em>", id="strike-before-emphasis-punct"),
        pytest.param("<p><em>_</em><del>a</del></p>", "*\\_*<del>a</del>", id="emphasis-punct-before-strike"),
        pytest.param("<p><strong>_</strong><del>a</del></p>", "**\\_**<del>a</del>", id="strong-punct-before-strike"),
        pytest.param("<p><em><del>a</del></em></p>", "*~~a~~*", id="strike-in-emphasis-at-line-start"),
        pytest.param("<p>a<b>  </b>b</p>", "a b", id="whitespace-only-emphasis-dropped"),
        pytest.param("<p><strong><b>x</b>e</strong></p>", "**<strong>x</strong>e**", id="nested-strong-before-text"),
        pytest.param("<p><strong><em>x</em></strong></p>", "**_x_**", id="emphasis-inside-strong"),
        pytest.param(
            "<p>x<strong>&lt;<code></code></strong></p>",
            "x<strong>\\<</strong>",
            id="punctuation-opening-mixed-content",
        ),
        pytest.param("<p>x<i>&gt;<a></a></i></p>", "x<em>></em>", id="punctuation-before-placeholder"),
        pytest.param(
            "<p>&lt;<strong>/<strong>a</strong></strong></p>", "\\<<strong>/**a**</strong>", id="rule-of-three"
        ),
        pytest.param(
            "<p><strong>x<strong>p</strong></strong></p>", "**x<strong>p</strong>**", id="inner-opener-could-close"
        ),
        pytest.param('<p>x<em><a href=""></a></em></p>', "x<em>[](<>)</em>", id="emphasis-opening-a-link"),
        pytest.param("<p><b>&gt;</b><!--/-->p</p>", "<strong>></strong>p", id="close-before-a-comment"),
        pytest.param("<p>a<em>.</em><span>b</span></p>", "a<em>.</em>b", id="close-before-an-element"),
        pytest.param("<p><em><strong>x</strong></em></p>", "***x***", id="strong-inside-emphasis-at-line-start"),
        pytest.param(
            "<p>x<strong>&lt;<br>y</strong></p>", "x<strong>\\<  \ny</strong>", id="rewritten-run-holding-a-break"
        ),
        pytest.param(
            "<p>a<br>x<strong>&lt;<code></code></strong></p>",
            "a  \nx<strong>\\<</strong>",
            id="rewritten-run-after-a-break",
        ),
        pytest.param(
            "<table><tr><td>a<br>b</td></tr></table><p>x<strong>&lt;<code></code></strong></p>",
            "| a<br>b |\n| --- |\n\nx<strong>\\<</strong>",
            id="rewritten-run-after-a-cell-break",
        ),
        pytest.param("<p><em>a.</em><span><b></b></span>b</p>", "<em>a.</em>b", id="close-before-empty-elements"),
        pytest.param("<p><em>a.</em><strong><span></span></strong>b</p>", "<em>a.</em>b", id="close-before-empty-run"),
        pytest.param("<p><strong><em>x.</em></strong></p>", "**_x._**", id="close-before-enclosing-run"),
        pytest.param("<p><a href='t'><em>x.</em></a></p>", "[*x.*](t)", id="close-before-link-end"),
        pytest.param("<p><em>x.</em><script>s</script>b</p>", "<em>x.</em>b", id="close-before-a-skipped-element"),
        pytest.param("<p><em>x.</em><code>c</code></p>", "*x.*`c`", id="close-before-a-code-span"),
        pytest.param("<p><em>x.</em><span><img src='i'></span></p>", "<em>x.</em>![](i)", id="close-before-an-image"),
        pytest.param("<p><em>x.</em><a href='t'>y</a></p>", "*x.*[y](t)", id="close-before-a-link"),
        pytest.param("<p><em>x.</em><br>y</p>", "*x.*  \ny", id="close-before-a-break"),
        pytest.param("<table><tr><td><em>x.</em></td></tr></table>", "| *x.* |\n| --- |", id="close-at-cell-end"),
        pytest.param("<p>a<em>x_</em>b</p>", "a<em>x\\_</em>b", id="underscore-content-inside-word"),
        pytest.param("<p><em>x.</em>é</p>", "<em>x.</em>é", id="close-before-a-letter-outside-ascii"),
        pytest.param(
            "<p><math><mtext><em>x.</em></mtext></math>b</p>", "<em>x.</em>b", id="close-out-of-a-foreign-parent"
        ),
        pytest.param(
            "<table><tr><th><em>x.</em></th></tr></table>", "| *x.* |\n| --- |", id="close-at-header-cell-end"
        ),
        pytest.param("<p><a><em>x.</em></a>b</p>", "<em>x.</em>b", id="close-out-of-a-placeholder-link"),
        pytest.param("<p><em>x.</em><!--c-->b</p>", "<em>x.</em>b", id="close-before-a-comment-then-text"),
        pytest.param("<span><em>x.</em><div>b</div></span>", "*x.*\n\nb", id="close-before-a-block"),
        pytest.param("<p><em>x.</em><a>y</a></p>", "<em>x.</em>y", id="close-before-a-placeholder-link"),
        pytest.param("<p><em>x.</em><b><i>y</i></b></p>", "*x.*__*y*__", id="close-before-nested-runs"),
        pytest.param("<p><em>x.</em><kbd>k</kbd></p>", "*x.*`k`", id="close-before-keyboard-input"),
        pytest.param("<p><em>x.</em><samp>k</samp></p>", "*x.*`k`", id="close-before-sample-output"),
        pytest.param("<p>.<em><strong>.</strong></em>.</p>", ".***.***.", id="rule-of-three-both-multiples"),
        pytest.param("<p><em>x.</em><svg></svg>b</p>", "<em>x.</em>b", id="close-before-foreign-content"),
        pytest.param("<p><b>b<b> z</b></b>a</p>", "<strong>b **z**</strong>a", id="nested-strong-close-run"),
        pytest.param("<p><i>a<i> b</i></i>c</p>", "<em>a *b*</em>c", id="nested-emphasis-close-run"),
        pytest.param("<p><em>z.</em><q>w</q></p>", '*z.*"w"', id="close-before-a-quote"),
        pytest.param("<p><em>x.</em><q></q>b</p>", '*x.*""b', id="close-before-an-empty-quote"),
        pytest.param("<p><em>x.</em><b><q>y</q></b></p>", '*x.*__"y"__', id="close-before-quote-in-strong"),
        pytest.param("<p><q><em>x.</em></q>b</p>", '"*x.*"b', id="close-before-quote-end"),
        pytest.param("<p><em>x.</em><code><q></q></code>b</p>", "<em>x.</em>b", id="close-before-quote-in-code-span"),
        pytest.param(
            "<p><em>x.</em><code><kbd><q></q></kbd></code><q>y</q></p>",
            '*x.*"y"',
            id="close-before-a-quote-after-empty-code-spans",
        ),
        pytest.param(f"<p><em>z.</em>{'<wbr>' * 255} w</p>", "*z.* w", id="close-before-text-in-reach"),
        pytest.param(f"<p><em>z.</em>{'<wbr>' * 257} w</p>", "<em>z.</em> w", id="close-before-text-out-of-reach"),
        pytest.param(
            '<h1><em>x.</em><span style="white-space:pre">y</span></h1>',
            "# <em>x.</em><pre>y</pre>",
            id="close-before-preserved-white-space",
        ),
        pytest.param(
            '<h1><em>x.</em><b><span style="white-space:pre"></span></b>z</h1>',
            "# *x.*<strong><pre></pre></strong>z",
            id="close-before-preserved-white-space-in-strong",
        ),
        pytest.param(
            '<h1><em>x.</em><code><span style="white-space:pre"></span></code>z</h1>',
            "# <em>x.</em>z",
            id="close-before-preserved-white-space-in-code-span",
        ),
    ],
)
def test_inline_delimiter_round_trip(html: str, expected: str) -> None:
    assert md(html) == expected


def test_inline_delimiter_keeps_delimiter_before_empty_text() -> None:
    root = Element("p", children=[Element("i", children=[Text(";")]), Text("")])
    assert root.to_markdown() == "*;*"


def test_inline_delimiter_html_in_foreign_parent() -> None:
    document = parse("<p><svg><section></section></svg>x</p>")
    section = document.select_one("section")
    assert section is not None
    section.extend([Element("i", children=[Text("a")]), Element("i", children=[Text("b")])])
    assert document.to_markdown() == "*a*<em>b</em>x"


def test_inline_delimiter_skips_empty_text_content() -> None:
    root = Element("p", children=[Element("i", children=[Text("")]), Text("x")])
    assert root.to_markdown() == "x"


def test_inline_delimiter_html_before_empty_text() -> None:
    root = Element("p", children=[Element("i", children=[Text("a")]), Element("i", children=[Text("b")]), Text("")])
    assert root.to_markdown() == "*a*<em>b</em>"


@pytest.mark.parametrize(
    ("html", "options", "expected"),
    [
        pytest.param(
            "<p>*<i>x</i></p>",
            Markdown(escaping=Markdown.Escaping(asterisks=False)),
            "*_x_",
            id="alternates-after-unescaped-asterisk",
        ),
        pytest.param(
            "<p><i>a</i><i>b</i></p>",
            Markdown(inline=Markdown.Inline(emphasis="_")),
            "_a_*b*",
            id="underscore-emphasis-alternates-to-asterisk",
        ),
        pytest.param(
            "<p><em>!</em><del>b</del></p>",
            Markdown(inline=Markdown.Inline(emphasis="_")),
            "_!_<del>b</del>",
            id="underscore-punct-before-strike",
        ),
        pytest.param(
            "<p><b>a</b><b>b</b></p>",
            Markdown(inline=Markdown.Inline(strong="__")),
            "__a__**b**",
            id="underscore-strong-alternates-to-asterisks",
        ),
        pytest.param(
            "<p><i>a</i><i>b</i></p>",
            Markdown(escaping=Markdown.Escaping(underscores=False)),
            "*a*<em>b</em>",
            id="unescaped-underscores-keep-html",
        ),
        pytest.param(
            "<p><i>;</i>i</p>",
            Markdown(inline=Markdown.Inline(ignore_emphasis=True)),
            ";i",
            id="ignored-emphasis-gets-no-html",
        ),
        pytest.param(
            "<table><tr><td><div><i>a</i><i>b</i></div>x</td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| *a*<em>b</em> x |\n| --- |",
            id="text-cell-keeps-html",
        ),
        pytest.param(
            "<p><em>x.</em><a href='t'>y</a></p>",
            Markdown(links=Markdown.Links(ignore=True)),
            "<em>x.</em>y",
            id="close-before-an-ignored-link",
        ),
        pytest.param(
            "<p><em>x.</em><s>z</s>y</p>",
            Markdown(inline=Markdown.Inline(strikethrough="hide")),
            "<em>x.</em>y",
            id="close-before-hidden-strikethrough",
        ),
        pytest.param(
            "<p><em>x.</em><del>z</del>y</p>",
            Markdown(inline=Markdown.Inline(strikethrough="hide")),
            "<em>x.</em>y",
            id="close-before-hidden-del",
        ),
        pytest.param(
            "<p><em>x.</em><strike>z</strike>y</p>",
            Markdown(inline=Markdown.Inline(strikethrough="hide")),
            "<em>x.</em>y",
            id="close-before-hidden-strike",
        ),
        pytest.param("<p><em>x.</em><del>z</del>y</p>", Markdown(), "*x.*<del>z</del>y", id="close-before-kept-del"),
        pytest.param(
            "<p><em>x.</em><b><img src=a></b></p>", Markdown(), "*x.*__![](a)__", id="close-before-image-in-strong"
        ),
        pytest.param(
            "<p><em>z.</em><q>w</q></p>",
            Markdown(inline=Markdown.Inline(quote_open="«", quote_close="»")),
            "<em>z.</em>«w»",
            id="close-before-a-typographic-quote",
        ),
        pytest.param(
            "<p><q><em>x.</em></q></p>",
            Markdown(inline=Markdown.Inline(quote_open="«", quote_close="»")),
            "«<em>x.</em>»",
            id="close-before-typographic-quote-end",
        ),
        pytest.param(
            "<p><em>x.</em><q></q>b</p>",
            Markdown(inline=Markdown.Inline(quote_open="")),
            '<em>x.</em>"b',
            id="close-before-a-quote-without-opening-mark",
        ),
        pytest.param(
            "<p><q><em>x.</em></q> y</p>",
            Markdown(inline=Markdown.Inline(quote_close="")),
            '"*x.* y',
            id="close-before-quote-end-without-mark",
        ),
        pytest.param(
            "<p><em>x.</em><q> y</q></p>",
            Markdown(inline=Markdown.Inline(quote_open="", quote_close="")),
            "*x.* y",
            id="close-before-a-quote-without-marks",
        ),
        pytest.param(
            "<p><em>x.</em><b><q></q></b>y</p>",
            Markdown(inline=Markdown.Inline(quote_open="", quote_close="")),
            "*x.*<strong></strong>y",
            id="close-before-a-quote-without-marks-in-strong",
        ),
        pytest.param(
            "<p><em>z.</em><q>w</q></p>", Markdown(strip=["q"]), "<em>z.</em>w", id="close-before-stripped-quote"
        ),
        pytest.param(
            "<p><q><em>x.</em></q>y</p>", Markdown(strip=["q"]), "<em>x.</em>y", id="close-before-stripped-quote-end"
        ),
        pytest.param(
            "<p>(<em>.b.</em>)</p>",
            Markdown(inline=Markdown.Inline(emphasis="_")),
            "(_.b._)",
            id="underscore-run-flanking-both-ways",
        ),
        pytest.param(
            "<p>a<em>b<span>c</span></em> d</p>",
            Markdown(inline=Markdown.Inline(emphasis="_")),
            "a<em>bc</em> d",
            id="underscore-run-inside-a-word-cannot-open",
        ),
        pytest.param(
            "<p>x <em>b<span>c</span></em>d</p>",
            Markdown(inline=Markdown.Inline(emphasis="_")),
            "x <em>bc</em>d",
            id="underscore-run-inside-a-word-cannot-close",
        ),
        pytest.param(
            "<p><em>a.<br></em>b</p>",
            Markdown(document=Markdown.Document(line_break="backslash")),
            "*a.*\\\nb",
            id="close-moved-before-backslash-break",
        ),
        pytest.param(
            "<p><em>x.</em><del>z</del>y</p>",
            Markdown(inline=Markdown.Inline(strikethrough="hide")),
            "<em>x.</em>y",
            id="close-before-hidden-deletion",
        ),
        pytest.param(
            "<p><em>*</em></p>",
            Markdown(escaping=Markdown.Escaping(asterisks=False)),
            "<em>*</em>",
            id="unescaped-asterisk-content",
        ),
        pytest.param(
            "<p><em>x.</em><span>y</span></p>",
            Markdown(converters={"span": lambda _element, content: content}),
            "<em>x.</em>y",
            id="close-before-a-converted-element",
        ),
        pytest.param(
            '<div>x<br><a href="/t"><div>y</div></a></div>',
            Markdown(links=Markdown.Links(ignore=True)),
            "x\n\ny",
            id="break-before-block-in-ignored-link-dropped",
        ),
        pytest.param(
            '<div>x<br><a href="#t"><div>y</div></a></div>',
            Markdown(links=Markdown.Links(skip_internal=True)),
            "x\n\ny",
            id="break-before-block-in-skipped-link-dropped",
        ),
        pytest.param(
            "<div>x<br><a href><div>y</div></a></div>",
            Markdown(links=Markdown.Links(skip_internal=True)),
            "x  \n[y](<>)",
            id="break-before-block-in-valueless-link-kept",
        ),
        pytest.param(
            "<p>x<br><span>y</span></p>",
            Markdown(converters={"span": lambda _element, content: content}),
            "x  \ny",
            id="break-before-converted-element-kept",
        ),
        pytest.param(
            "<div><i>a</i><i>b</i></div>",
            Markdown(converters={"div": lambda _element, content: f"{content}x"}),
            "*a*<em>b</em>x",
            id="converter-keeps-html",
        ),
    ],
)
def test_adjacent_emphasis_alternation(html: str, options: Markdown, expected: str) -> None:
    assert parse(html).to_markdown(options) == expected


@pytest.mark.parametrize("separator", [pytest.param("&#13;", id="cr"), pytest.param("&#13;&#10;", id="crlf")])
def test_markdown_code_line_endings(separator: str) -> None:
    page = parse(f"<code>a{separator}# b</code><blockquote><pre>x{separator}y&#13;</pre></blockquote>")
    assert page.to_markdown() == "`a # b`\n\n> ```\n> x\n> y\n> ```"


def test_code_empty_text_keeps_block_boundary() -> None:
    code: Final[Element] = Element("code", children=[Element("p", children=[Text("one")]), Text(""), Text("two")])
    assert Element("main", children=[code]).to_markdown() == "`one two`"


_LOOSE_NAV_HTML: Final[str] = (
    '<ol start="13"><li>Before<p>More</p></li><li><nav><h4>Pagination</h4>'
    '<ul><li><a href="/next">Next</a></li></ul></nav></li><li>After</li></ol>'
)


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<ul><li>a</li><li>b</li></ul>", "- a\n- b", id="ul"),
        pytest.param("<ol><li>a</li><li>b</li></ol>", "1. a\n2. b", id="ol"),
        pytest.param('<ol start="3"><li>a</li><li>b</li></ol>', "3. a\n4. b", id="ol-start"),
        pytest.param('<ol start="x"><li>a</li></ol>', "1. a", id="ol-start-invalid"),
        pytest.param("<menu><li>a</li></menu>", "- a", id="menu"),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul></li></ul>",
            "- a\n  - b",
            id="nested-ul",
        ),
        pytest.param(
            "<ol><li>a<ol><li>x</li><li>y</li></ol></li><li>b</li></ol>",
            "1. a\n   1. x\n   2. y\n2. b",
            id="nested-ol-aligned-indent",
        ),
        pytest.param(
            "<ul><li><ul><li>only</li></ul></li></ul>",
            "- \n  - only",
            id="nested-without-leading-text",
        ),
        pytest.param(
            "<ul><li>a</li><ul><li>b</li><li>c</li></ul><li>d</li></ul>",
            "- a\n  - b\n  - c\n- d",
            id="list-nested-directly-in-list",
        ),
        pytest.param(
            "<ol><li>a</li><ol><li>b</li></ol><menu><li>c</li></menu></ol>",
            "1. a\n   1. b\n   - c",
            id="ordered-and-menu-nested-directly-in-list",
        ),
        pytest.param("<ul><li><em>a</em> b <strong>c</strong></li></ul>", "- *a* b **c**", id="item-inline-run"),
        pytest.param('<ul><li>a<img src="i"></li></ul>', "- a![](i)", id="item-text-then-image"),
        pytest.param("<ul><li><h2>x</h2><p>y</p></li></ul>", "- ## x\n  y", id="heading-on-item-marker"),
        pytest.param(
            _LOOSE_NAV_HTML,
            "13. Before\n\n    More\n\n14. #### Pagination\n\n    - [Next](/next)\n\n15. After",
            id="loose-item-heading-through-nav",
        ),
        pytest.param(
            '<ol start="13"><li>Before<p>More</p></li><li><nav></nav><section><h4>Pagination</h4></section>'
            '<ul><li><a href="/next">Next</a></li></ul></li><li>After</li></ol>',
            "13. Before\n\n    More\n\n14. #### Pagination\n\n    - [Next](/next)\n\n15. After",
            id="empty-wrapper-before-heading",
        ),
        pytest.param(
            "<ul><li><p>first para</p><p>second para</p></li></ul>",
            "- first para\n\n  second para",
            id="loose-item-two-paragraphs",
        ),
        pytest.param(
            "<ol><li><p>first para</p><p>second para</p></li></ol>",
            "1. first para\n\n   second para",
            id="loose-ordered-item-two-paragraphs",
        ),
        pytest.param("<ul><li><p>solo</p></li></ul>", "- solo", id="single-paragraph-item-rides-marker"),
        pytest.param("<ul><li>x<p><code><br></code></p></li></ul>", "- x\n\n  ` `", id="code-span-of-a-break-item"),
        pytest.param(
            "<ul><li>x<div><code><pre>c</pre></code></div></li></ul>", "- x\n\n  `c`", id="code-span-of-a-block-item"
        ),
        pytest.param(
            "<ul><li><code>a<p>b</p></code></li><li>c</li></ul>", "- `a b`\n- c", id="code-span-holding-a-block-item"
        ),
        pytest.param("<ul><li>x<p><code></code></p></li></ul>", "- x", id="empty-code-span-block-item"),
        pytest.param(
            "<ul><li>x<ul><li>y</li></ul><table><tr><td>a</td></tr></table></li></ul>",
            "- x\n\n  - y\n\n  | a |\n  | --- |",
            id="table-after-a-nested-list-item",
        ),
        pytest.param(
            "<ul><li>x<blockquote>q</blockquote><div><table><tr><td>a</td></tr></table></div></li></ul>",
            "- x\n\n  > q\n\n  | a |\n  | --- |",
            id="table-after-a-quote-item",
        ),
        pytest.param(
            "<ul><li>x<pre>c</pre><table><tr><td>a</td></tr></table></li></ul>",
            "- x\n  ```\n  c\n  ```\n  | a |\n  | --- |",
            id="table-after-a-code-block-item",
        ),
        pytest.param(
            "<ul><li><p>a</p><p>b</p></li><li>c</li></ul>",
            "- a\n\n  b\n\n- c",
            id="one-loose-item-makes-the-list-loose",
        ),
        pytest.param("<ul><div>x</div><li>y</li></ul>", "x\n\n- y", id="content-before-first-item"),
        pytest.param("<ul><li>a</li>tail<li>b</li></ul>", "- a\n  tail\n- b", id="text-between-items"),
        pytest.param("<ul><li>a</li><p>para</p><li>b</li></ul>", "- a\n  para\n- b", id="block-between-items"),
        pytest.param(
            "<ul><li><p>a</p><p>b</p></li><div>x</div><li>c</li></ul>",
            "- a\n\n  b\n\n  x\n\n- c",
            id="block-between-loose-items",
        ),
        pytest.param(
            "<blockquote><ul><li>a</li>tail</ul></blockquote>", "> - a\n>   tail", id="text-after-quoted-item"
        ),
        pytest.param("<ul><div><li>z</li></div></ul>", "- z", id="item-inside-wrapper"),
        pytest.param(
            "<ol><div><li>a</li><li>b</li></div><li>c</li></ol>",
            "1. a\n2. b\n3. c",
            id="wrapped-items-keep-numbering",
        ),
        pytest.param(
            "<ul><div><li><p>a</p><p>b</p></li></div><li>c</li></ul>",
            "- a\n\n  b\n\n- c",
            id="loose-item-inside-wrapper",
        ),
        pytest.param(
            "<ul><div><span>s</span><svg></svg></div><li>a</li></ul>",
            "s\n\n- a",
            id="wrapper-without-items-is-content",
        ),
        pytest.param("<ul><li>a</li><svg><text>t</text></svg></ul>", "- a\n  t", id="svg-after-item"),
        pytest.param("<ul><li>a</li></ul><ul><li>b</li></ul>", "- a\n* b", id="adjacent-bullet-lists-stay-apart"),
        pytest.param("<ol><li>a</li></ol><ol><li>b</li></ol>", "1. a\n1) b", id="adjacent-ordered-lists-stay-apart"),
        pytest.param(
            "<ol><li>a</li></ol> <ol><li>b</li></ol><ol><li>c</li></ol>",
            "1. a\n1) b\n1. c",
            id="three-adjacent-lists-alternate",
        ),
        pytest.param(
            "<ul><li>a</li></ul><ul></ul><ul><li>b</li></ul>",
            "- a\n* b",
            id="empty-list-between-adjacent-lists",
        ),
        pytest.param("<ul></ul><ul><li>a</li></ul>", "- a", id="list-after-empty-list"),
        pytest.param("<ul><li>a</li></ul><ol><li>b</li></ol>", "- a\n1. b", id="bullet-then-ordered-keeps-markers"),
        pytest.param(
            "<ul><li>a</li></ul><p>x</p><ul><li>b</li></ul>",
            "- a\n\nx\n\n- b",
            id="lists-split-by-a-paragraph-keep-markers",
        ),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul><ul><li>c</li></ul></li></ul>",
            "- a\n  - b\n  * c",
            id="adjacent-sublists-stay-apart",
        ),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul></li></ul><ul><li>c</li></ul>",
            "- a\n  - b\n* c",
            id="list-after-a-list-ending-in-a-sublist",
        ),
        pytest.param(
            "<blockquote><ul><li>a</li></ul></blockquote><ul><li>b</li></ul>",
            "> - a\n- b",
            id="list-after-a-quoted-list-keeps-its-marker",
        ),
        pytest.param(
            "<ol><li><ol><span><ol><li>x</li></ol></span></ol></li></ol>",
            "1. \n   1. x",
            id="nested-list-in-a-non-item-wrapper-stays-nested",
        ),
        pytest.param("<ol><ul><li>a</li></ul></ol>", "- a", id="list-before-any-item-is-not-indented"),
        pytest.param(
            "<ul><ul><li>a</li></ul><li>b</li><ul><ol><li>c</li></ol></ul></ul>",
            "- a\n- b\n  1. c",
            id="list-indents-under-the-item-before-it-only",
        ),
        pytest.param(
            "<p>x</p><ol><ul><pre>&lt;i&gt;\n\ny</pre></ul></ol>",
            "x\n\n```\n<i>\n\ny\n```",
            id="fence-in-lists-without-items-opens-its-own-block",
        ),
        pytest.param(
            "<ul><li>a</li></ul><p><span><br></span></p><ul><li>b</li></ul>",
            "- a\n\n\n\n* b",
            id="list-after-an-empty-paragraph-switches-marker",
        ),
        pytest.param(
            "<blockquote><ul><li>a</li></ul><p><span><br></span></p><ul><li>b</li></ul></blockquote>",
            "> - a\n>\n>\n>\n> * b",
            id="quoted-list-after-an-empty-paragraph-switches-marker",
        ),
        pytest.param(
            "<ul><li>a</li></ul><p>x&gt;</p><ul><li>b</li></ul>",
            "- a\n\nx>\n\n- b",
            id="list-after-text-ending-in-gt-keeps-marker",
        ),
        pytest.param("<ul><li>x<ul><li></li></ul></li></ul>", "- x\n\n  -", id="empty-nested-item-after-text"),
        pytest.param(
            "<ul><li>x<ol><li><br></li><li>y</li></ol></li></ul>",
            "- x\n\n  1. \n  2. y",
            id="trailing-break-does-not-occupy-first-nested-item",
        ),
        pytest.param(
            "<ul><li>x<ol><li><span><br></span></li><li>y</li></ol></li></ul>",
            "- x\n\n  1. \n  2. y",
            id="wrapped-trailing-break-does-not-occupy-first-nested-item",
        ),
        pytest.param("<p><b><code>><p>\n", "**`>`**\n\n**` `**", id="sweep-code-span-split-by-paragraph"),
        pytest.param("<p><strong><code>x<p>\n<d", "**`x`**\n\n**` `**", id="sweep-code-span-split-before-element"),
        pytest.param(
            "<p><strong>x</p><code><p><", "**x**\n\n**`<`**", id="sweep-emphasis-reopened-around-code-paragraph"
        ),
        pytest.param("<p>x<strong><code><p>\n", "x\n\n**` `**", id="sweep-code-span-of-newline-in-emphasis"),
        pytest.param("><p><b></p><code><p><", "\\>\n\n**`<`**", id="sweep-code-paragraph-after-empty-strong"),
        pytest.param("><p><code><strong><div>\n", "\\>\n\n` `", id="sweep-code-span-split-by-division"),
        pytest.param("><p><em></p><code><p><", "\\>\n\n*`<`*", id="sweep-code-paragraph-after-empty-emphasis"),
        pytest.param("><p><em></p><code><p>e", "\\>\n\n*`e`*", id="sweep-code-letter-after-empty-emphasis"),
        pytest.param("><p><s></p><code><p><", "\\>\n\n~~`<`~~", id="sweep-code-paragraph-after-empty-strikethrough"),
        pytest.param(
            "<p>x</p><strong><code><p>&lt;</p></code></strong>",
            "x\n\n**`<`**",
            id="code-span-holding-a-block-in-emphasis-opens-its-line",
        ),
        pytest.param(
            "<p><code>g</code></p><div><code><a> </a></code></div>",
            "`g`\n\n` `",
            id="code-span-of-spaces-opens-its-line",
        ),
        pytest.param("<pre></pre><p><code>\n</code></p>", "```\n```\n\n` `", id="code-span-of-a-newline-after-a-fence"),
        pytest.param(
            "<div><strong><p>x</p>y</strong>z</div>", "**x**\n\n**y**z", id="text-after-a-wrapper-continues-its-line"
        ),
        pytest.param(
            "<ul><li><em><p><img src='a'></p></em></li></ul>",
            "- *![](a)*",
            id="image-in-paragraph-in-emphasis-leads-item",
        ),
        pytest.param(
            "<ul><li><em><p><code>x</code></p></em></li></ul>",
            "- *`x`*",
            id="code-span-in-paragraph-in-emphasis-leads-item",
        ),
        pytest.param("<ul><li><q></q>x</li></ul>", '- ""x', id="empty-quote-leads-item"),
        pytest.param(
            '<ul><li>x<ol start="2"><li>y</li></ol></li></ul>', "- x\n\n  2. y", id="ordered-from-two-after-text"
        ),
        pytest.param(
            "<ul><li>x<ul><li><i></i></li></ul></li></ul>", "- x\n\n  -", id="item-of-empty-inline-after-text"
        ),
        pytest.param(
            '<ul><li>x<ol start="2">k<li>y</li></ol></li></ul>',
            "- x\n\n  k\n\n  2. y",
            id="ordered-from-two-after-text-in-the-list",
        ),
        pytest.param(
            "<ul><li>x<ul>k<li></li></ul></li></ul>", "- x\n\n  k\n\n  -", id="empty-item-after-text-in-the-list"
        ),
        pytest.param("<ul><li>x<ul>k<li>y</li></ul></li></ul>", "- x\n  k\n  - y", id="item-after-text-in-the-list"),
        pytest.param(
            "<ul><li><blockquote>q</blockquote><p>y</p><p>z</p></li></ul>",
            "- \n  > q\n\n  y\n\n  z",
            id="loose-item-opening-with-a-quote",
        ),
        pytest.param(
            "<ul><li><hr><p>y</p><p>z</p></li></ul>", "- \n  ___\n\n  y\n\n  z", id="loose-item-opening-with-a-rule"
        ),
        pytest.param(
            "<ul><li><i></i></li><li>y<p>z</p></li></ul>", "- \n\n- y\n\n  z", id="item-of-empty-inline-in-loose-list"
        ),
        pytest.param("<ul><li><em><p>x</p></em></li></ul>", "- *x*", id="item-wrapper-opening-with-a-paragraph"),
        pytest.param(
            "<ul><li>x<ul><li><q>y</q></li></ul></li></ul>", '- x\n  - "y"', id="nested-item-opening-with-a-quote"
        ),
        pytest.param(
            '<ul><li>x<ul><li><img src="i"></li></ul></li></ul>',
            "- x\n  - ![](i)",
            id="nested-item-opening-with-an-image",
        ),
        pytest.param(
            "<ul><li>x<ul><li><br>y</li></ul></li></ul>", "- x\n  - \\\n    y", id="nested-item-opening-with-a-break"
        ),
        pytest.param(
            "<ul><li><a><ul><li>x</li></ul></a></li></ul>", "- \n  - x", id="placeholder-link-opening-with-a-list"
        ),
        pytest.param(
            "<ul><li>x<ul><svg></svg><li>y</li></ul></li></ul>",
            "- x\n  - y",
            id="nested-list-opening-with-foreign-content",
        ),
        pytest.param(
            "<ul><li><div>y<p>z</p></div></li></ul>", "- y\n\n  z", id="paragraphs-in-a-wrapper-loosen-the-item"
        ),
        pytest.param(
            "<ul><li><a>y<p>z</p></a></li></ul>", "- y\n\n  z", id="paragraphs-in-a-placeholder-loosen-the-item"
        ),
        pytest.param(
            "<ul><li>w<ul><li>a</li></ul>x</li></ul>", "- w\n\n  - a\n\n  x", id="text-after-a-sublist-loosens"
        ),
        pytest.param(
            "<ul><li>w<blockquote>a</blockquote>x</li></ul>", "- w\n\n  > a\n\n  x", id="text-after-a-quote-loosens"
        ),
        pytest.param(
            "<ul><li>w<table><tr><td>a</td></tr></table>x</li></ul>",
            "- w\n\n  | a |\n  | --- |\n\n  x",
            id="text-after-a-table-loosens",
        ),
        pytest.param("<ul><li>x<p></p></li></ul>", "- x", id="empty-paragraph-keeps-the-item-tight"),
        pytest.param(
            '<ul><li>x<p><a href="/t"></a></p></li></ul>', "- x\n\n  [](/t)", id="empty-link-counts-as-a-paragraph"
        ),
        pytest.param(
            "<ul><li><h1>t</h1><ul><li>a</li></ul>x</li></ul>",
            "- # t\n\n  - a\n\n  x",
            id="first-text-after-a-sublist-loosens",
        ),
        pytest.param(
            "<ul><li><svg><text>a</text></svg><p>b</p></li></ul>", "- a\n\n  b", id="foreign-text-counts-as-a-run"
        ),
    ],
)
def test_lists(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<ul><li>x<ol><li><br></li><li>y</li></ol></li></ul>", id="break"),
        pytest.param("<ul><li>x<ol><li><span><br></span></li><li>y</li></ol></li></ul>", id="wrapped-break"),
    ],
)
def test_trailing_break_before_nested_list_keeps_items(html: str) -> None:
    rendered = parse_fragment(_render(parse_fragment(html).to_markdown()))
    assert [[item.text for item in nested.select("li")] for nested in rendered.select("ol")] == [["", "y"]]


def _render(markdown: str) -> str:

    return MarkdownIt("gfm-like", {"linkify": False}).render(markdown)


@pytest.mark.parametrize("depth", [4, 5, 7])
def test_code_in_lists_without_items_stays_code(depth: int) -> None:
    # no marker accounts for an indent here: four columns of it and a reader takes the fence for paragraph text
    html: Final[str] = f"<p>x</p>{'<ul>' * depth}<pre>&lt;em&gt;y&lt;/em&gt;\n\nz</pre>{'</ul>' * depth}"
    rendered: Final[Element] = parse_fragment(MarkdownIt("commonmark").render(parse_fragment(html).to_markdown()))
    assert rendered.select("em") == []
    assert [code.text for code in rendered.select("pre > code")] == ["<em>y</em>\n\nz\n"]


def test_loose_list_nested_heading_and_link_stay_structural() -> None:
    rendered: Final[Document] = parse(MarkdownIt("gfm-like", {"linkify": False}).render(md(_LOOSE_NAV_HTML)))
    assert (
        len(rendered.select("ol > li")),
        [(node.tag, node.text, node.attr("href")) for node in rendered.select("h4, a")],
    ) == (
        3,
        [("h4", "Pagination", None), ("a", "Next", "/next")],
    )


@pytest.mark.parametrize(
    ("html", "selector", "expected"),
    [
        pytest.param("<li>orphan</li>", "li", "- orphan", id="standalone"),
        pytest.param("<ul><li>a</li><li>b</li></ul>", "li:last-child", "- b", id="unordered-second"),
        pytest.param("<ol><li>a</li><li>b</li></ol>", "li:last-child", "2. b", id="ordered-second"),
        pytest.param('<ol start="3"><li>a</li><li>b</li></ol>', "li:last-child", "4. b", id="ordered-start"),
        pytest.param('<ol start=" +3"><li>a</li><li>b</li></ol>', "li:last-child", "4. b", id="signed-start"),
        pytest.param('<ol start="   +3"><li>a</li><li>b</li></ol>', "li:last-child", "4. b", id="spaced-start"),
        pytest.param('<ol start="   "><li>a</li></ol>', "li", "1. a", id="whitespace-start"),
        pytest.param('<ol start="+"><li>a</li></ol>', "li", "1. a", id="sign-only-start"),
        pytest.param('<ol start="-3"><li>a</li></ol>', "li", "1. a", id="negative-start-fallback"),
        pytest.param("<ol reversed><li>a</li><li>b</li></ol>", "li:last-child", "2. b", id="reversed-ascending"),
        pytest.param('<ol><li value="8">a</li><li>b</li></ol>', "li:last-child", "9. b", id="ordered-value"),
        pytest.param('<ol><li value="8">a</li></ol>', "li", "8. a", id="selected-value"),
        pytest.param('<ol><li value="+8">a</li></ol>', "li", "8. a", id="signed-value"),
        pytest.param('<ol><li value="8x">a</li></ol>', "li", "8. a", id="value-with-suffix"),
        pytest.param('<ol><li value="8/">a</li></ol>', "li", "8. a", id="value-with-punctuation"),
        pytest.param('<ol><li value="-8">a</li></ol>', "li", "1. a", id="negative-value-fallback"),
        pytest.param(
            '<ol start="3"><div><li>a</li><li value="8">b</li></div><li>c</li></ol>',
            "ol > li",
            "9. c",
            id="wrapped-preceding-items",
        ),
        pytest.param(
            '<ol start="3"><li>a</li><div><li>b</li></div></ol>',
            "div > li",
            "4. b",
            id="selected-wrapper-item",
        ),
        pytest.param(
            "<ol><li><table><li>nested</table></ol>",
            "li > li",
            "- nested",
            id="item-foster-parented-into-an-item",
        ),
        pytest.param(
            "<ol><li><table><li>other</table><div><table><li>nested</table></div></ol>",
            "div > li",
            "- nested",
            id="wrapped-item-below-an-item-holding-an-item",
        ),
        pytest.param('<ol><li value="x">a</li></ol>', "li", "1. a", id="invalid-value"),
        pytest.param('<ol><li value="999999999999999999999999999999">a</li></ol>', "li", "1. a", id="overflow-value"),
        pytest.param(
            f'<ol><li value="{sys.maxsize}">a</li></ol>',
            "li",
            "999999999. a",
            id="maximum-value",
        ),
        pytest.param(
            f'<ol><li value="{sys.maxsize}">a</li><li>b</li></ol>',
            "li:last-child",
            "999999999. b",
            id="maximum-preceding-value",
        ),
        pytest.param('<ol><li value="999999999">a</li></ol>', "li", "999999999. a", id="marker-limit-value"),
        pytest.param('<ol><li value="1000000005">a</li></ol>', "li", "999999999. a", id="value-past-marker-limit"),
        pytest.param('<ol><li value="">a</li></ol>', "li", "1. a", id="empty-value"),
        pytest.param(
            '<ol><li><h2><a href="https://example.com">Result</a></h2><p>Summary</p></li></ol>',
            "li",
            "1. ## [Result](https://example.com)\n   Summary",
            id="bing-heading",
        ),
        pytest.param("<ul><li>a<ul><li>b</li></ul></li></ul>", "ul ul li", "- b", id="nested"),
        pytest.param("<menu><li>a</li></menu>", "li", "- a", id="menu"),
        pytest.param("<ol><li>a</li>\n<li>b</li></ol>", "li:last-child", "2. b", id="text-between-items"),
        pytest.param("<ol><div>x</div><li>b</li></ol>", "li", "1. b", id="non-item-wrapper"),
        pytest.param("<ol><svg></svg><li>b</li></ol>", "li", "1. b", id="foreign-sibling"),
        pytest.param(
            "<ul><li><blockquote><p>x</p></blockquote></li></ul>",
            "li",
            "- \n  > x",
            id="leading-blockquote",
        ),
        pytest.param(
            "<svg><foreignObject><ol><li>b</li></ol></foreignObject></svg>",
            "li",
            "1. b",
            id="list-below-foreign-ancestor",
        ),
    ],
)
def test_selected_list_item(html: str, selector: str, expected: str) -> None:
    item = parse_fragment(html).select_one(selector)
    assert item is not None
    assert item.to_markdown() == expected


def test_detached_list_item() -> None:
    assert Element("li", children=[Text("x")]).to_markdown() == "- x"


def test_markdown_item_inside_unwrapped_template() -> None:
    page = parse("<ol><template><li>one</li></template><li>two</li></ol>")
    page.strip_tags("ol > :not(li)")
    assert [item.to_markdown() for item in page.select("li")] == ["1. one", "2. two"]


def test_template_item_and_appended_sibling_have_distinct_ordinals() -> None:
    page = parse("<ol><template><li>one</li></template><li>two</li></ol>")
    page.select("template")[0].append(Element("li", children=[Text("new")]))
    assert [item.to_markdown() for item in page.select("li")] == ["- one", "1. new", "2. two"]


def test_list_item_below_foreign_parent() -> None:
    parent = parse_fragment("<svg></svg>").select_one("svg")
    assert parent is not None
    item = Element("li", children=[Text("x")])
    parent.append(item)
    assert item.to_markdown() == "- x"


@pytest.mark.parametrize(
    "order",
    [
        pytest.param((0, 1, 2, 3, 4, 5, 6, 7), id="document-order"),
        pytest.param((7, 6, 5, 4, 3, 2, 1, 0), id="reverse-order"),
        pytest.param((2, 7, 0, 3, 5, 1, 4, 6), id="mixed-order"),
    ],
)
def test_list_items_selected_one_by_one_keep_their_numbers(order: tuple[int, ...]) -> None:
    # a call counts on from the nearest earlier item a call before it numbered, whichever order the calls come in;
    # the list counts what its wrappers hold, a nested list's items included, and those items number from their own list
    items = parse_fragment(
        '<ol start="3"><li>a</li> <div><li value="8">b</li><ol><li>n</li><li>m</li></ol><span>s</span><li>c</li></div>'
        "<ul><li>u</li></ul><menu><li>v</li></menu><li>d</li></ol>"
    ).select("li")
    expected = ("3. a", "8. b", "1. n", "2. m", "11. c", "- u", "- v", "14. d")
    assert [items[index].to_markdown() for index in order] == [expected[index] for index in order]


def test_list_item_numbers_follow_a_change() -> None:
    first, second, third = parse_fragment("<ol><li>a</li><li>b</li><li>c</li></ol>").select("li")
    assert [item.to_markdown() for item in (first, second, third)] == ["1. a", "2. b", "3. c"]
    first.attrs["value"] = "5"
    assert [item.to_markdown() for item in (third, second)] == ["7. c", "6. b"]
    first.extract()
    assert [item.to_markdown() for item in (third, second)] == ["2. c", "1. b"]


def test_item_behind_wrappers_follows_a_change() -> None:
    root = parse("<ol><div><hr><div><li>a</li></div></div></ol>")
    outer = root.select("div")[0]
    item = root.select("li")[0]
    assert item.to_markdown() == "- a"
    outer.append(parse_fragment("<li>b</li>").select("li")[0])
    assert item.to_markdown() == "1. a"


def test_each_item_of_a_long_ordered_list_converts_in_linear_steps(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda n: partial(_each_item_to_markdown, parse(f"<ol>{'<li>row <em>k</em>' * n}")), (400, 1600)
    )


def _each_item_to_markdown(document: Node) -> None:
    for item in document.select("li"):
        item.to_markdown()


def test_each_item_behind_wrappers_converts_in_linear_steps(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda n: partial(
            _each_item_to_markdown, parse(f"<ul><article>{'<br>' * n}<article>{'<li>row</li>' * n}</article></article>")
        ),
        (400, 1600),
    )


def test_ordered_list_item_value() -> None:
    assert md('<ol start="3"><li>a</li><li value="8">b</li><li>c</li></ol>') == (
        '<ol start="3"><li>a</li><li value="8">b</li><li>c</li></ol>'
    )


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<ol reversed><li>a</li><li>b</li></ol>",
            '<ol reversed=""><li>a</li><li>b</li></ol>',
            id="reversed",
        ),
        pytest.param(
            '<ol reversed start="5"><li>a</li><li>b</li></ol>',
            '<ol reversed="" start="5"><li>a</li><li>b</li></ol>',
            id="reversed-start",
        ),
        pytest.param(
            "<b><ol reversed><li>a</li><li>b</li></ol></b>",
            '<ol reversed=""><li><strong>a</strong></li><li><strong>b</strong></li></ol>',
            id="reversed-keeps-strong-in-each-item",
        ),
        pytest.param(
            "<b><ol reversed><li>a<ol><li>b</li></ol></li></ol></b>",
            '<ol reversed=""><li><strong>a<ol><li>b</li></ol></strong></li></ol>',
            id="reversed-keeps-strong-in-its-own-items-only",
        ),
        pytest.param(
            '<ol><li value="-3">a</li><li>b</li></ol>',
            '<ol><li value="-3">a</li><li>b</li></ol>',
            id="negative-first-value",
        ),
        pytest.param(
            '<ol start=" -5"><li>a</li></ol>',
            '<ol start=" -5"><li>a</li></ol>',
            id="negative-start-leading-space",
        ),
        pytest.param('<ol start=""><li>a</li></ol>', "1. a", id="empty-start"),
        pytest.param('<ol start=" "><li>a</li></ol>', "1. a", id="space-only-start"),
        pytest.param('<ol start="-"><li>a</li></ol>', "1. a", id="incomplete-negative-start"),
        pytest.param('<ol start="-/"><li>a</li></ol>', "1. a", id="nondigit-negative-start"),
        pytest.param('<ol start="-:"><li>a</li></ol>', "1. a", id="high-nondigit-negative-start"),
        pytest.param(
            '<ol start="1000000000"><li>a</li></ol>',
            '<ol start="1000000000"><li>a</li></ol>',
            id="gfm-marker-limit",
        ),
        pytest.param(
            '<ol start="999999997"><li>a</li><li>b</li><li>c</li><li>d</li></ol>',
            "999999997. a\n999999998. b\n999999999. c\n999999999. d",
            id="count-past-marker-limit",
        ),
        pytest.param(
            '<ol><li value="8">a</li><li>b</li></ol>',
            "8. a\n9. b",
            id="first-value-representable",
        ),
        pytest.param(
            '<ol><li>a</li><li value="2">b</li></ol>',
            '<ol><li>a</li><li value="2">b</li></ol>',
            id="explicit-subsequent-value",
        ),
        pytest.param(
            '<ol><li><p>a</p><p>b</p></li><li>c</li><li value="5">d</li></ol>',
            '<ol><li><p>a</p><p>b</p></li><li>c</li><li value="5">d</li></ol>',
            id="value-after-loose-items",
        ),
        pytest.param(
            "<ul><li>x<ol reversed><li>a</li><li>b</li></ol></li></ul>",
            '- x\n  <ol reversed=""><li>a</li><li>b</li></ol>',
            id="nested-reversed",
        ),
        pytest.param(
            "<blockquote><ol reversed><li>a</li><li>b</li></ol></blockquote>",
            '> <ol reversed=""><li>a</li><li>b</li></ol>',
            id="quoted-reversed",
        ),
        pytest.param(
            "<ol reversed><li>a\n\nb</li><li>c</li></ol>",
            '<ol reversed=""><li>a&#10;&#10;b</li><li>c</li></ol>',
            id="blank-line-in-item",
        ),
        pytest.param(
            "<ol reversed><li><pre>a\r\nb</pre></li></ol>",
            '<ol reversed=""><li><pre>a&#10;b</pre></li></ol>',
            id="pre-line-break",
        ),
    ],
)
def test_ordered_list_ordinals(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param(f"{'<ul><li>' * 9}x{'</li></ul>' * 9}", id="ul"),
        pytest.param(f"{'<menu><li>' * 9}x{'</li></menu>' * 9}", id="menu"),
        pytest.param(f"{'<blockquote>' * 18}x{'</blockquote>' * 18}", id="quote"),
    ],
)
def test_deep_raw_container_ends_before_text(markup: str) -> None:
    markdown = parse(f"{markup}<ul><li>&lt;i&gt;</li></ul>").to_markdown()
    assert "&lt;i&gt;" in MarkdownIt("commonmark").render(markdown)


def test_converter_suffix_after_raw_list() -> None:
    nested = f"{'<ol><li>' * 9}x{'</li></ol>' * 9}"
    markdown = parse(f"<i>x{nested}</i>&lt;i&gt;").to_markdown(Markdown(converters={"i": wrap("_")}))
    assert "&lt;i&gt;" in MarkdownIt("commonmark").render(markdown)


def test_converter_replacing_raw_list_keeps_text_inline() -> None:
    page = parse(f"<i>x{'<ol><li>' * 9}x{'</li></ol>' * 9}</i>z")
    assert page.to_markdown(Markdown(converters={"i": lambda _element, _text: "Q"})) == "Q\n\nz"


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("ol", id="ordered"),
        pytest.param("ul", id="unordered"),
        pytest.param("menu", id="menu"),
        pytest.param("blockquote", id="quote"),
        pytest.param("div", id="div"),
        pytest.param("section", id="section"),
        pytest.param("p", id="paragraph"),
        pytest.param("h1", id="heading"),
        pytest.param("pre", id="pre"),
        pytest.param("textarea", id="textarea"),
    ],
)
def test_converter_returns_a_raw_block(tag: str) -> None:
    page = parse("<p><u>items</u>&lt;i&gt;</p>")
    markdown = page.to_markdown(Markdown(converters={"u": lambda _element, text: f"<{tag}>{text}</{tag}>"}))
    assert markdown == f"<{tag}>items</{tag}>\n\n\\<i>"


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<!-- x -->", "<!-- x -->\n\n\\<i>", id="comment"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<?x?>", "<?x?>\n\n\\<i>", id="instruction"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<!X>", "<!X>\n\n\\<i>", id="declaration"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<![CDATA[x]]>", "<![CDATA[x]]>\n\n\\<i>", id="cdata"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<!1>", "<!1>\\<i>", id="no-declaration"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "a\n</DIV >", "a\n</DIV >\n\n\\<i>", id="later-line"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "a\n<div/>", "a\n<div/>\n\n\\<i>", id="self-closing"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<div\tx", "<div\tx>\n\n\\<i>", id="tab-after-name"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<x-a>\nb", "<x-a>\nb\n\n\\<i>", id="lone-tag"),
        pytest.param(
            "<p><u>u</u>&lt;i&gt;</p>", 'a\n<x-a b="c>d">\ne', 'a\n<x-a b="c>d">\ne\n\n\\<i>', id="quoted-bracket"
        ),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "a\n<x-a> <b>\nc", "a\n<x-a> <b>\nc\\<i>", id="two-tags"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "a\n<1\nb", "a\n<1\nb\\<i>", id="no-tag-name"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "a\n<\nb", "a\n<\nb\\<i>", id="bare-bracket"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "a\n<a\nb", "a\n\\<a\nb\\<i>", id="open-tag"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<x-a>", "<x-a>\\<i>", id="tag-joins-text"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<div>\n\nb", "<div>\n\nb\\<i>", id="blank-line-ends"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<pre>\n</pre>\nb", "<pre>\n</pre>\nb\\<i>", id="end-tag-ends"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<!--\n-->\nb", "<!--\n-->\nb\\<i>", id="comment-ends"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<div>\n", "<div>\n\n\n\\<i>", id="trailing-newline"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "a\n<!", "a\n\\<!\\<i>", id="bare-declaration"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "\u00e9\n<div>", "\u00e9\n<div>\n\n\\<i>", id="non-ascii-line"),
        pytest.param("<p>a <u>u</u>&lt;i&gt;</p>", "<div>", "a <div>\\<i>", id="mid-line"),
        pytest.param("<p>a <u>u</u>&lt;i&gt;</p>", "\n<div>", "a \n<div>\n\n\\<i>", id="mid-line-then-block"),
        pytest.param("<blockquote><u>u</u>&lt;i&gt;</blockquote>", "<div>\nb", "> <div>\n> b\n>\n> \\<i>", id="quote"),
        pytest.param(
            "<blockquote><u>u</u>&lt;i&gt;</blockquote>", "<div>\n\nb", "> <div>\n> \n> b\\<i>", id="quote-blank"
        ),
        pytest.param("<ul><li><u>u</u>&lt;i&gt;</li></ul>", "<div>\nb", "- <div>\n  b\n\n  \\<i>", id="item"),
        pytest.param(
            "<blockquote><p>a</p><u>u</u>&lt;i&gt;</blockquote>",
            "<div>",
            "> a\n>\n> <div>\n>\n> \\<i>",
            id="quote-after-paragraph",
        ),
    ],
)
def test_converter_html_block_ends_before_text(html: str, result: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: result})) == expected


@pytest.mark.parametrize(
    ("name", "end"),
    [
        *(
            pytest.param(name, "\n\n", id=name)
            for name in (
                "address",
                "article",
                "aside",
                "base",
                "basefont",
                "blockquote",
                "body",
                "caption",
                "center",
                "col",
                "colgroup",
                "dd",
                "details",
                "dialog",
                "dir",
                "div",
                "dl",
                "dt",
                "fieldset",
                "figcaption",
                "figure",
                "footer",
                "form",
                "frame",
                "frameset",
                "h1",
                "h2",
                "h3",
                "h4",
                "h5",
                "h6",
                "head",
                "header",
                "hr",
                "html",
                "iframe",
                "legend",
                "li",
                "link",
                "main",
                "menu",
                "menuitem",
                "nav",
                "noframes",
                "ol",
                "optgroup",
                "option",
                "p",
                "param",
                "search",
                "section",
                "source",
                "summary",
                "table",
                "tbody",
                "td",
                "tfoot",
                "th",
                "thead",
                "title",
                "tr",
                "track",
                "ul",
                "DIV",
                "FigCaption",
            )
        ),
        *(
            pytest.param(name, "", id=name)
            for name in ("a", "abbr", "code", "h7", "detail", "ula", "zzz", "col-x", "Optgroups", "\u00e9")
        ),
    ],
)
def test_converter_line_opening_with_a_block_tag_is_read_as_html_block(name: str, end: str) -> None:
    # a start condition 6 tag opens an HTML block even mid paragraph, whatever else its line holds (CommonMark 4.6)
    result = f"a\n<{name}> <b>\nc"
    converted = parse("<p><u>u</u>&lt;i&gt;</p>").to_markdown(
        Markdown(converters={"u": lambda _element, _text: result})
    )
    assert converted == f"{result}{end}\\<i>"


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("table", id="table"),
        pytest.param("ol", id="ol"),
        pytest.param("ul", id="ul"),
        pytest.param("menu", id="menu"),
        pytest.param("blockquote", id="blockquote"),
    ],
)
def test_converters_sharing_a_line_open_a_raw_block(name: str) -> None:
    # the second result continues the line the first began, so only the whole line shows the block they open together
    results = {"a": "1", "b": f". <{name} x>"}
    page = parse("<p><u>a</u><u>b</u>&lt;i&gt;</p>")
    markdown = page.to_markdown(Markdown(converters={"u": lambda _element, text: results[text]}))
    assert markdown == f"1. <{name} x>\n\n\\<i>"


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        pytest.param("é", "é<div> \\*c\\*", id="text"),
        pytest.param(">", "><div>\n\n\\*c\\*", id="quote-marker"),
    ],
)
def test_converter_tag_after_a_result_leading_its_line(first: str, expected: str) -> None:
    # the line opens a block only when the tag the second result writes stands at its head, past the quote marker
    results = {"a": first, "b": "<div>"}
    page = parse("<p><u>a</u><u>b</u> *c*</p>")
    assert page.to_markdown(Markdown(converters={"u": lambda _element, text: results[text]})) == expected


_AFTER_TEXT: Final[str] = "<p>x <u>a</u>{}</p>"


@pytest.mark.parametrize(
    ("html", "first", "second", "expected"),
    [
        pytest.param(
            _AFTER_TEXT.format("img src=x onerror=alert(1)&gt;"),
            "<",
            "",
            "x \\<img src=x onerror=alert(1)>",
            id="bare-bracket",
        ),
        pytest.param(
            _AFTER_TEXT.format(" src=x onerror=alert(1)&gt;"),
            "<img",
            "",
            "x \\<img src=x onerror=alert(1)>",
            id="tag-name",
        ),
        pytest.param(
            _AFTER_TEXT.format(" onerror=alert(1)&gt;"),
            "<img src=x",
            "",
            "x \\<img src=x onerror=alert(1)>",
            id="unquoted-value",
        ),
        pytest.param(
            _AFTER_TEXT.format("x onerror=alert(1)&gt;"),
            "<img src=",
            "",
            "x \\<img src=x onerror=alert(1)>",
            id="value-to-come",
        ),
        pytest.param(
            _AFTER_TEXT.format('x" onerror=alert(1)&gt;'),
            '<img title="',
            "",
            'x \\<img title="x" onerror=alert(1)>',
            id="double-quoted-value",
        ),
        pytest.param(
            _AFTER_TEXT.format("x' onerror=alert(1)&gt;"),
            "<img title='",
            "",
            "x \\<img title='x' onerror=alert(1)>",
            id="single-quoted-value",
        ),
        pytest.param(
            _AFTER_TEXT.format(" src=x onerror=alert(1)&gt;"),
            "<img\u00a0",
            "",
            "x \\<img\u00a0 src=x onerror=alert(1)>",
            id="space-only-markdown-it-reads",
        ),
        pytest.param(
            "<p>x <u>a</u>\n onerror=alert(1)&gt;</p>",
            "<img\nsrc=x",
            "",
            "x \\<img\nsrc=x onerror=alert(1)>",
            id="next-line",
        ),
        pytest.param(_AFTER_TEXT.format("a&gt;"), "</", "", "x \\</a>", id="closing-tag"),
        pytest.param(_AFTER_TEXT.format("x--&gt;"), "<!--", "", "x \\<!--x-->", id="comment"),
        pytest.param(_AFTER_TEXT.format("-x--&gt;"), "<!-", "", "x \\<!--x-->", id="comment-opener"),
        pytest.param(_AFTER_TEXT.format("x?&gt;"), "<?", "", "x \\<?x?>", id="instruction"),
        pytest.param(_AFTER_TEXT.format(" y&gt;"), "<!X", "", "x \\<!X y>", id="declaration"),
        pytest.param(_AFTER_TEXT.format("x]]&gt;"), "<![CDATA[", "", "x \\<![CDATA[x\\]\\]>", id="cdata"),
        pytest.param(_AFTER_TEXT.format("ATA[x]]&gt;"), "<![CD", "", "x \\<![CDATA\\[x\\]\\]>", id="cdata-opener"),
        pytest.param(_AFTER_TEXT.format("//e.com&gt;"), "<http:", "", "x \\<http://e.com>", id="uri-autolink"),
        pytest.param(_AFTER_TEXT.format("b.c&gt;"), "<a@", "", "x \\<a@b.c>", id="email-autolink"),
        pytest.param(_AFTER_TEXT.format("a@b.c&gt;"), "<#", "", "x \\<#a@b.c>", id="email-local-part"),
        pytest.param(
            "<p><u>a</u>img src=x onerror=alert(1)&gt;</p>",
            "<",
            "",
            "\\<img src=x onerror=alert(1)>",
            id="line-start",
        ),
        pytest.param(
            "<ul><li>x <u>a</u>img src=x onerror=alert(1)&gt;</li></ul>",
            "<",
            "",
            "- x \\<img src=x onerror=alert(1)>",
            id="list-item",
        ),
        pytest.param(
            "<p>x <em><u>a</u></em> src=x onerror=alert(1)&gt;</p>",
            "<img",
            "",
            "x *\\<img* src=x onerror=alert(1)>",
            id="emphasis-between",
        ),
        pytest.param(
            '<p><a href="/u">x <u>a</u></a>x" onerror=alert(1)&gt;</p>',
            '<img title="',
            "",
            '[x \\<img title="](/u)x" onerror=alert(1)>',
            id="link-syntax-between",
        ),
        pytest.param(
            "<p>x <u>a</u><u>b</u></p>",
            "<",
            "img src=x onerror=alert(1)>",
            "x \\<img src=x onerror=alert(1)>",
            id="next-result",
        ),
        pytest.param(
            _AFTER_TEXT.format(" onerror=alert(1)&gt;"),
            "`a` <b>c</b> <img src=x",
            "",
            "x `a` <b>c</b> \\<img src=x onerror=alert(1)>",
            id="after-finished-markup",
        ),
        pytest.param(
            _AFTER_TEXT.format(" y&gt;"),
            "<a title=\"<b c='",
            "",
            "x \\<a title=\"\\<b c=' y>",
            id="inside-an-open-value",
        ),
    ],
)
def test_converter_result_left_open_stays_text(html: str, first: str, second: str, expected: str) -> None:
    results = {"a": first, "b": second}
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, text: results[text]}))
    assert markdown == expected
    # a reader finds no markup but what the first result holds by itself
    assert _live_markup(markdown) == _live_markup(f"x {first}")


def _live_markup(markdown: str) -> list[str]:
    tokens = MarkdownIt("commonmark", {"html": True}).parse(markdown)
    children = [child for token in tokens for child in token.children or []]
    raw = [token.content for token in [*tokens, *children] if token.type in {"html_block", "html_inline"}]
    return raw + [str(child.attrs["href"]) for child in children if child.markup == "autolink" and child.nesting == 1]


@pytest.mark.parametrize(
    "result", [pytest.param("<!-- a --->", id="one-dash"), pytest.param("<!-- a ---->", id="two-dashes")]
)
def test_converter_comment_ending_after_a_dash_is_escaped(result: str) -> None:
    markdown = parse(_AFTER_TEXT.format(" b --&gt;")).to_markdown(
        Markdown(converters={"u": lambda _element, _text: result})
    )
    assert markdown == f"x \\{result} b -->"
    # markdown-it-py 4.4 reads the result alone as a comment, older releases read on to the text's `-->`
    assert _live_markup(markdown) == []


@pytest.mark.parametrize(
    "result",
    [
        pytest.param("<b>x</b>", id="element"),
        pytest.param("<img src=a>", id="tag"),
        pytest.param("a < b", id="spaced-bracket"),
        pytest.param('`<a title="`', id="code-span"),
        pytest.param("\\<img", id="escaped-bracket"),
        pytest.param("<!-- c -->", id="comment"),
        pytest.param("<!-->", id="empty-comment"),
        pytest.param("<?x?>", id="instruction"),
        pytest.param("<!X y>", id="declaration"),
        pytest.param("<![CDATA[x]]>", id="cdata"),
        pytest.param("<a@b.c>", id="email-autolink"),
        pytest.param("<http://e.com>", id="uri-autolink"),
        pytest.param("<a\nb='c'\n/> z", id="tag-over-lines"),
    ],
)
def test_converter_result_finishing_its_markup_is_kept(result: str) -> None:
    markdown = parse(_AFTER_TEXT.format("&lt;i&gt;")).to_markdown(
        Markdown(converters={"u": lambda _element, _text: result})
    )
    assert markdown == f"x {result}\\<i>"


@pytest.mark.parametrize(
    ("result", "written"),
    [
        pytest.param("<a\n \t\nb", "<a\n \t\nb", id="blank-line-in-tag"),
        pytest.param("<a\n ", "\\<a\n ", id="line-end-spaces"),
        pytest.param("<!--a\n\nb", "<!--a\n\nb", id="blank-line-in-comment"),
        pytest.param("<aé", "<aé", id="non-ascii-after-name"),
        pytest.param("<a\ufeffb", "\\<a\ufeffb", id="byte-order-mark"),
        pytest.param("<a\x0bb", "\\<a\x0bb", id="line-tabulation"),
        pytest.param("</1", "\\</1", id="closing-no-letter"),
        pytest.param("</a/", "\\</a/", id="closing-slash"),
        pytest.param("</a b", "</a b", id="closing-attribute"),
        pytest.param("<a/", "\\<a/", id="self-closing-open"),
        pytest.param("<a/b", "\\<a/b", id="slash-not-closing"),
        pytest.param("<a _b :c>", "<a _b :c>", id="attribute-start-chars"),
        pytest.param("<a b\n\nc", "<a b\n\nc", id="attribute-blank-line"),
        pytest.param("<a b\xa0", "\\<a b\xa0", id="attribute-wide-space"),
        pytest.param("<a b=\n\nc", "<a b=\n\nc", id="equals-blank-line"),
        pytest.param("<a b=\xa0", "\\<a b=\xa0", id="equals-wide-space"),
        pytest.param("<a b=é", "\\<a b=é", id="non-ascii-value"),
        pytest.param("<a b=x\xa0", "\\<a b=x\xa0", id="value-wide-space"),
        pytest.param("<a b==", "<a b==", id="empty-value"),
        pytest.param("<a b='c' d=\"e\">", "<a b='c' d=\"e\">", id="quoted-then-tag-end"),
        pytest.param("<!-x", "\\<!-x", id="dash-then-text"),
        pytest.param("<!-", "\\<!-", id="dash-at-end"),
        pytest.param("<!---->", "<!---->", id="empty-comment"),
        pytest.param("<!--->", "<!--->", id="dash-comment"),
        pytest.param("<a b=c d>", "<a b=c d>", id="unquoted-then-attribute"),
        pytest.param(
            "<aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:x>", "<aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:x>", id="long-scheme"
        ),
        pytest.param("<a+b.c-1:x>", "<a+b.c-1:x>", id="scheme-chars"),
        pytest.param("<a:b>", "<a:b>", id="one-letter-scheme"),
        pytest.param("<ab:c d>", "<ab:c d>", id="space-in-uri"),
        pytest.param(
            "<a@bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb>",
            "<a@bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb>",
            id="long-label",
        ),
        pytest.param("<a@-b>", "<a@-b>", id="dash-starts-label"),
        pytest.param("<a@b-.c>", "<a@b-.c>", id="dash-ends-label"),
        pytest.param("<a@b.>", "<a@b.>", id="dot-ends-domain"),
        pytest.param("<a@b->", "<a@b->", id="dash-ends-domain"),
        pytest.param("<a@b c", "<a@b c", id="space-in-domain"),
        pytest.param("<a@1.2>", "<a@1.2>", id="digit-labels"),
        pytest.param("`<a", "`\\<a", id="unclosed-backtick"),
        pytest.param("`<a` `<b`", "`<a` `<b`", id="two-code-spans"),
        pytest.param("<b>`", "<b>`", id="closing-run-ends"),
        pytest.param("\\a<b", "\\a\\<b", id="backslash-before-letter"),
        pytest.param("\\<b", "\\<b", id="escaped-bracket"),
        pytest.param("\\\\<b", "\\\\\\<b", id="escaped-backslash"),
        pytest.param("<!--<!--<!--<!--<!--", "\\<!--\\<!--\\<!--\\<!--\\<!--", id="many-open"),
        pytest.param("<<", "<\\<", id="bracket-before-bracket"),
        pytest.param("<-x", "\\<-x", id="no-construct"),
        pytest.param("<!X\n\ny", "<!X\n\ny", id="declaration-blank"),
        pytest.param("<?x?>", "<?x?>", id="instruction-done"),
    ],
)
def test_converter_result_markup_is_read_as_readers_read_it(result: str, written: str) -> None:
    options = Markdown(converters={"u": lambda _element, _text: result})
    assert parse(_AFTER_TEXT.format("&lt;i&gt;")).to_markdown(options) == f"x {written}\\<i>"


def test_converter_result_ending_the_output_in_a_backslash_is_kept() -> None:
    options = Markdown(converters={"u": lambda _element, _text: "<b>\\"})
    assert parse("<p>x <u>a</u></p>").to_markdown(options) == "x <b>\\\\"


def test_converter_result_left_open_is_kept_without_escaping() -> None:
    options = Markdown(converters={"u": lambda _element, _text: "<"}, escaping=Markdown.Escaping(mode="none"))
    assert parse(_AFTER_TEXT.format("img src=x&gt;")).to_markdown(options) == "x <img src=x>"


def test_converter_backtick_before_code_is_kept_without_escaping() -> None:
    options = Markdown(converters={"u": lambda _element, _text: "`"}, escaping=Markdown.Escaping(mode="none"))
    assert parse(_AFTER_TEXT.format("<code>b</code>")).to_markdown(options) == "x `<code>b</code>"


@pytest.mark.parametrize(
    "piece",
    [
        pytest.param("<!--", id="comments"),
        pytest.param("<?", id="instructions"),
        pytest.param("<![CDATA[", id="cdata"),
        pytest.param("<!X", id="declarations"),
        pytest.param('<a b="', id="double-quoted-values"),
        pytest.param("<a b='<c d=\"", id="alternating-quotes"),
        pytest.param("<a b ", id="attributes"),
        pytest.param("<a@", id="email-autolinks"),
        pytest.param("<ab:", id="uri-autolinks"),
        pytest.param("`<a ", id="backticks"),
        pytest.param("<!-- a --->", id="comment-ends-after-a-dash"),
        pytest.param("<a b=\0", id="nul-values"),
        pytest.param("](", id="link-destinations"),
    ],
)
def test_converter_result_open_markup_is_read_in_linear_steps(piece: str, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda n: partial(
            parse("<p><u>u</u>&lt;i&gt;</p>").to_markdown, Markdown(converters={"u": lambda _e, _t: piece * n})
        ),
        (500, 2000),
    )


@pytest.mark.parametrize(
    ("html", "width", "without_converters", "with_converters"),
    [
        pytest.param("<p>&lt;div&gt;x&lt;/div&gt;<br>y</p>", 0, "<div>x</div>  \ny", "<div>x</div>\\\ny", id="break"),
        pytest.param(
            "<ul><li>&lt;div&gt;x&lt;/div&gt;</li><li>y</li></ul>",
            0,
            "- <div>x</div>\n- y",
            "- <div>x</div>\n\n- y",
            id="tight-list",
        ),
        pytest.param("<p>&lt;div&gt; a&gt; b&gt; c&gt;</p>", 10, "<div> a>\nb> c>", "<div> a>\nb> c>", id="wrap-block"),
        pytest.param(
            "<p>&lt;br&gt; a&gt; b&gt; c&gt;</p>", 4, "<br> a>\nb>\nc>", "<br> a>\nb>\nc>", id="wrap-lone-tag"
        ),
        pytest.param("<p>&lt;x-a&gt; b&gt; c&gt;</p>", 4, "<x-a>\nb>\nc>", "<x-a> b>\nc>", id="wrap-custom-element"),
    ],
)
def test_html_line_read_loosely_only_without_converters(
    html: str, width: int, without_converters: str, with_converters: str
) -> None:
    options = Markdown(escaping=Markdown.Escaping(mode="none"), wrapping=Markdown.Wrapping(width=width))
    assert parse(html).to_markdown(options) == without_converters
    converters: dict[str, Converter] = {"u": lambda _element, text: text}
    assert parse(html).to_markdown(replace(options, converters=converters)) == with_converters


@pytest.mark.parametrize("name", ["table", "ol", "ul", "menu", "blockquote"])
def test_raw_block_line_wraps_without_converters(name: str) -> None:
    options = Markdown(escaping=Markdown.Escaping(mode="none"), wrapping=Markdown.Wrapping(width=4))
    # a lone tag would keep its line, so the block names read as a block and the line breaks after them
    assert parse(f"<p>&lt;{name}&gt; a&gt; b&gt;</p>").to_markdown(options) == f"<{name}>\na>\nb>"


@pytest.mark.parametrize("head", [pytest.param("&lt;div&gt; ", id="block"), pytest.param('&lt;x "', id="open-quote")])
@pytest.mark.parametrize(
    "converters",
    [
        pytest.param(None, id="without-converters"),
        pytest.param({"u": lambda _element, text: text}, id="with-converters"),
    ],
)
def test_wrap_check_on_an_html_line_is_linear(
    head: str, converters: dict[str, Converter] | None, work_steps: WorkSteps
) -> None:
    options = Markdown(
        converters=converters, escaping=Markdown.Escaping(mode="none"), wrapping=Markdown.Wrapping(width=10)
    )
    work_steps.assert_linear(lambda n: partial(parse(f"<p>{head}{'a&gt; ' * n}</p>").to_markdown, options), (500, 2000))


def test_converters_left_open_on_one_line_are_escaped_in_linear_steps(work_steps: WorkSteps) -> None:
    options = Markdown(converters={"u": lambda _element, _text: "<"})
    work_steps.assert_linear(
        lambda n: partial(parse(f"<p>{'<u>u</u>' * n}&lt;i&gt;</p>").to_markdown, options), (500, 2000)
    )


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<!--", "<!--\n-->\n\n\\<i>", id="comment"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<!-- a", "<!-- a\n-->\n\n\\<i>", id="comment-text"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<?x", "<?x\n?>\n\n\\<i>", id="instruction"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<!X", "<!X\n>\n\n\\<i>", id="declaration"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<![CDATA[x", "<![CDATA[x\n]]>\n\n\\<i>", id="cdata"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<pre>", "<pre>\n</pre>\n\n\\<i>", id="pre"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<script>", "<script>\n</script>\n\n\\<i>", id="script"),
        pytest.param(
            "<p><u>u</u>&lt;i&gt;</p>", "<SCRIPT type=x>", "<SCRIPT type=x>\n</script>\n\n\\<i>", id="script-upper-case"
        ),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<style>", "<style>\n</style>\n\n\\<i>", id="style"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<textarea>", "<textarea>\n</textarea>\n\n\\<i>", id="textarea"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "a\n<!--", "a\n<!--\n-->\n\n\\<i>", id="later-line"),
        pytest.param("<p><u>u</u>&lt;i&gt;</p>", "<!--\n", "<!--\n\n-->\n\n\\<i>", id="trailing-newline"),
        pytest.param(
            "<p><u>u</u>&lt;i&gt;</p>", "<!-- a -->\n<!--", "<!-- a -->\n<!--\n-->\n\n\\<i>", id="after-closed-comment"
        ),
        pytest.param(
            "<p><u>u</u>&lt;i&gt;</p>", "<pre>\n</pre>\n<?", "<pre>\n</pre>\n<?\n?>\n\n\\<i>", id="after-closed-pre"
        ),
        pytest.param(
            "<blockquote><u>u</u>&lt;i&gt;</blockquote>", "<!--\nb", "> <!--\n> b\n> -->\n>\n> \\<i>", id="quote"
        ),
        pytest.param(
            "<ul><li><u>u</u>&lt;i&gt;</li></ul>", "<script>", "- <script>\n  </script>\n\n  \\<i>", id="item"
        ),
        pytest.param("<p>a</p><u>u</u>", "<!--", "a\n\n<!--\n-->", id="document-end"),
    ],
)
def test_converter_html_block_left_open_gets_its_end(html: str, result: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: result})) == expected


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("<div title='", "<div title=''>\n\nx' onclick=alert(1) y='", id="single-quoted"),
        pytest.param('<div>\n<a title="', "<div>\n<a title=\"\">\n\nx' onclick=alert(1) y='", id="later-line"),
        pytest.param("<div title=a", "<div title=a>\n\nx' onclick=alert(1) y='", id="unquoted"),
        pytest.param("<div title='\n\nb", "<div title=''>\n\nbx' onclick=alert(1) y='", id="block-ended-in-result"),
        pytest.param("<pre title='", "<pre title=''>\n</pre>\n\nx' onclick=alert(1) y='", id="raw-block"),
        pytest.param("<!-- a --> <b title='", "<!-- a --> <b title=''>\n\nx' onclick=alert(1) y='", id="after-comment"),
        pytest.param("<div>\n<script", "<div>\n<script></script>\n\nx' onclick=alert(1) y='", id="raw-text-name"),
        pytest.param("<div>\n<script/", "<div>\n<script/></script>\n\nx' onclick=alert(1) y='", id="raw-text-slash"),
        pytest.param(
            "<div title='\n\nb <a title='", "<div title=''>\n\nb \\<a title='x' onclick=alert(1) y='", id="then-text"
        ),
        pytest.param("<div ={a title='", "<div ={a title=''>\n\nx' onclick=alert(1) y='", id="equals-first"),
        pytest.param('<div a= "x', "<div a= \"x\">\n\nx' onclick=alert(1) y='", id="space-before-value"),
        pytest.param("<div\f\rtitle='", "<div\f\ntitle=''>\n\nx' onclick=alert(1) y='", id="form-feed-and-return"),
        pytest.param(
            "<div><!-- a --!x <a b=' -->", "<div><!-- a --!x <a b=' -->\n\nx' onclick=alert(1) y='", id="bang"
        ),
        pytest.param(
            "<div><!-- a --!\n--> <a b='",
            "<div><!-- a --!\n--> <a b=''>\n\nx' onclick=alert(1) y='",
            id="bang-line-end",
        ),
        pytest.param(
            "<div><style></x></style/><a b='",
            "<div><style></x></style/><a b=''>\n\nx' onclick=alert(1) y='",
            id="text-slash",
        ),
        pytest.param("<div title='a'>", "<div title='a'>\n\nx' onclick=alert(1) y='", id="closed"),
        pytest.param("<div a='1'b>", "<div a='1'b>\n\nx' onclick=alert(1) y='", id="attribute-after-value"),
        pytest.param("<div a b=1 c>", "<div a b=1 c>\n\nx' onclick=alert(1) y='", id="attribute-names"),
        pytest.param("<div <a title='>", "<div <a title='>'>\n\nx' onclick=alert(1) y='", id="lt-in-name"),
        pytest.param("<div><!-- <a title=' -->", "<div><!-- <a title=' -->\n\nx' onclick=alert(1) y='", id="comment"),
        pytest.param("<div><!---->", "<div><!---->\n\nx' onclick=alert(1) y='", id="empty-comment"),
        pytest.param("<div><!-- a --!>", "<div><!-- a --!>\n\nx' onclick=alert(1) y='", id="comment-bang-end"),
        pytest.param("<div><!x <a b='>", "<div><!x <a b='>\n\nx' onclick=alert(1) y='", id="declaration"),
        pytest.param("<div><? <a b='>", "<div><? <a b='>\n\nx' onclick=alert(1) y='", id="instruction"),
        pytest.param("<div></ <a b='>", "<div></ <a b='>\n\nx' onclick=alert(1) y='", id="bogus-end"),
        pytest.param("<div></>", "<div></>\n\nx' onclick=alert(1) y='", id="empty-end"),
        pytest.param("<div><<a>", "<div><<a>\n\nx' onclick=alert(1) y='", id="double-lt"),
        pytest.param("<div>< a title='", "<div>< a title='\n\nx' onclick=alert(1) y='", id="lt-then-space"),
        pytest.param(
            "<div><textarea><a b='</textarea>", "<div><textarea><a b='</textarea>\n\nx' onclick=alert(1) y='", id="text"
        ),
        pytest.param(
            "<div><style></stylex><a b='</style >",
            "<div><style></stylex><a b='</style >\n\nx' onclick=alert(1) y='",
            id="text-end-tag-name",
        ),
        pytest.param("<div><xmp>\n<a b='", "<div><xmp>\n<a b='\n\nx' onclick=alert(1) y='", id="text-left-open"),
        pytest.param("<div><title></title", "<div><title></title>\n\nx' onclick=alert(1) y='", id="text-end-tag"),
        pytest.param("<div><plaintext a='", "<div><plaintext a=''>\n\nx' onclick=alert(1) y='", id="plaintext"),
        pytest.param("<x-a>\n<b title='", "<x-a>\n<b title=''>\n\nx' onclick=alert(1) y='", id="lone-tag-block"),
    ],
)
def test_converter_html_block_ending_inside_a_tag_closes_it(result: str, expected: str) -> None:
    html = "<p><u>a</u>x' onclick=alert(1) y='</p>"
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("[onclick]")


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("a <b\n<div title='", "a <b\n<div title=''>", id="open-tag-before"),
        pytest.param("<div title='\n\n```\nx\n```", "<div title=''>\n\n```\nx\n```", id="fence-after"),
        pytest.param("<div title='\n\n```\nx", "<div title=''>\n\n```\nx\n```", id="fence-left-open-after"),
        pytest.param(
            "<div title='\n\n```\nx\n```\n<p title='", "<div title=''>\n\n```\nx\n```\n<p title=''>", id="two-blocks"
        ),
    ],
)
def test_converter_block_result_ending_inside_a_tag_closes_it(result: str, expected: str) -> None:
    converters: dict[str, Converter] = {"section": lambda _element, _text: result}
    markdown = parse("<section>s</section>x onclick=alert(1)&gt;").to_markdown(Markdown(converters=converters))
    assert markdown == f"{expected}\n\nx onclick=alert(1)>"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("[onclick]")


def test_converter_html_block_ending_inside_a_tag_in_a_quote_closes_it() -> None:
    html = "<blockquote><u>a</u><p>x' onclick=alert(1) y='</p></blockquote>"
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: "<div>\n<a title='"}))
    assert markdown == "> <div>\n> <a title=''>\n>\n> x' onclick=alert(1) y='"


@pytest.mark.parametrize(
    "piece",
    [
        pytest.param("<div title='\n\n", id="blocks"),
        pytest.param("<div title='a' ", id="attributes"),
        pytest.param("<div><!-- -- ", id="comment"),
    ],
)
def test_converter_html_block_tags_are_read_in_linear_steps(piece: str, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda n: partial(
            parse("<p><u>u</u>&lt;i&gt;</p>").to_markdown, Markdown(converters={"u": lambda _e, _t: piece * n})
        ),
        (500, 2000),
    )


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param("<p><strong><u>a</u> {}</strong></p>", "\nb", "<strong><!---->\nb {}</strong>", id="paragraph"),
        pytest.param(
            "<blockquote><p><strong><u>a</u> {}</strong></p></blockquote>",
            "\nb",
            "> <strong><!---->\n> b {}</strong>",
            id="quote",
        ),
        pytest.param("<ul><li><s><u>a</u> {}</s></li></ul>", "\nb", "- <s><!---->\n  b {}</s>", id="item"),
        pytest.param(
            "<p>a<br><b><u>a</u> {}</b></p>", "\nb", "a  \n<strong><!---->\nb {}</strong>", id="after-a-break"
        ),
        pytest.param(
            "<p><strong>a</strong><strong><u>a</u> {}</strong></p>",
            "\nb",
            "**a**<strong>\nb {}</strong>",
            id="not-alone",
        ),
        pytest.param("<p><strong><u>a</u> {}</strong></p>", " \nb", "<strong><!----> \nb {}</strong>", id="space"),
        pytest.param("<p><strong><u>a</u> {}</strong></p>", "\t\nb", "<strong><!---->\t\nb {}</strong>", id="tab"),
        pytest.param(
            "<p><strong><u>a</u> {}</strong></p>",
            "\u3000\nb",
            "<strong><!---->\u3000\nb {}</strong>",
            id="ideographic-space",
        ),
        pytest.param("<p><strong><u>a</u> {}</strong></p>", "\tb", "<strong>\tb {}</strong>", id="space-then-text"),
    ],
)
def test_converter_line_end_after_a_raw_inline_tag_opens_no_html_block(html: str, result: str, expected: str) -> None:
    page = parse(html.format("&lt;img src=x onerror=alert(1)&gt;"))
    markdown = page.to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected.format("\\<img src=x onerror=alert(1)>")
    assert "&lt;img" in MarkdownIt("commonmark", {"html": True}).render(markdown)


def test_converter_line_ends_after_raw_inline_tags_are_read_in_linear_steps(work_steps: WorkSteps) -> None:
    options = Markdown(converters={"u": lambda _element, _text: "\nb"})
    work_steps.assert_linear(
        lambda n: partial(parse(f"<p>{'<strong><u>a</u> x</strong>' * n}</p>").to_markdown, options), (500, 2000)
    )


def test_converter_inline_result_after_a_raw_table_still_ends_the_block() -> None:
    html = "<div><u><table><tr><td colspan=2>c</td></tr></table></u>&lt;i&gt;</div>"
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: "<b>x</b>"}))
    assert markdown == "<b>x</b>\n\n\\<i>"


def test_converter_html_block_left_open_after_a_table_gets_its_end() -> None:
    html = "<div><u><table><tr><td>c</td></tr></table></u>&lt;i&gt;</div>"
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, text: f"{text}\n<!--"}))
    assert markdown == "| c |\n| --- |\n<!--\n-->\n\n\\<i>"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<pre><code>&lt;?php echo 1;\n</code></pre>", "```\n<?php echo 1;\n```\n\nafter", id="instruction"
        ),
        pytest.param("<pre><code>&lt;!-- note\n</code></pre>", "```\n<!-- note\n```\n\nafter", id="comment"),
        pytest.param("<pre><code>&lt;script&gt;\n</code></pre>", "```\n<script>\n```\n\nafter", id="script"),
        pytest.param(
            "<blockquote><pre><code>&lt;?x</code></pre></blockquote>", "> ```\n> <?x\n> ```\n\nafter", id="quote"
        ),
        pytest.param("<ul><li><pre><code>&lt;?x</code></pre></li></ul>", "- \n  ```\n  <?x\n  ```\n\nafter", id="item"),
        pytest.param(
            "<pre><code>&lt;?x</code></pre><pre><code>&lt;?y</code></pre>",
            "```\n<?x\n```\n\n```\n<?y\n```\n\nafter",
            id="two-blocks",
        ),
    ],
)
def test_converter_returning_a_code_block_adds_no_html_block_end(html: str, expected: str) -> None:
    converters: dict[str, Converter] = {"section": lambda _element, text: text}
    markdown = parse(f"<section>{html}</section><p>after</p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "<p>after</p>" in MarkdownIt("commonmark", {"html": True}).render(markdown)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("```\n<?x\n```\n", "```\n<?x\n```\n\\<i>", id="fence"),
        pytest.param("~~~\n<?x\n~~~~\n", "~~~\n<?x\n~~~~\n\\<i>", id="longer-closer"),
        pytest.param("> ```\n> <?x\n> ```\n", "> ```\n> <?x\n> ```\n\\<i>", id="quote"),
        pytest.param("1. ```\n   <?x\n   ```\n", "1. ```\n   <?x\n   ```\n\\<i>", id="ordered-item"),
        pytest.param("```\n<?x", "```\n<?x\\<i>", id="left-open"),
        pytest.param("```\n<?x\n``` x\n", "```\n<?x\n``` x\n\\<i>", id="no-closer"),
        pytest.param("<a title='\n```\nx\n```\n", "<a title='\n```\nx\n```\n\\<i>", id="tag-before-the-fence"),
        pytest.param(
            "<a title='\n```\nx\n```\n<b title='", "<a title='\n```\nx\n```\n\\<b title='\\<i>", id="tag-after-it"
        ),
        pytest.param("> ```\n<?x", "> ```\n<?x\n?>\n\n\\<i>", id="quote-left"),
        pytest.param("- ```\n<?x", "- ```\n<?x\n?>\n\n\\<i>", id="item-left"),
        pytest.param("x\n2. ```\n<?x", "x\n2. ```\n<?x\n?>\n\n\\<i>", id="ordered-in-a-paragraph"),
        pytest.param("-     ```\n<?x", "-     ```\n<?x\n?>\n\n\\<i>", id="indented-in-an-item"),
        pytest.param("    ```\n<?x\n", "    ```\n<?x\n\n?>\n\n\\<i>", id="indented"),
        pytest.param("``~\n<?x", "``~\n<?x\n?>\n\n\\<i>", id="mixed-run"),
        pytest.param("```a`\n<?x", "```a`\n<?x\n?>\n\n\\<i>", id="backtick-in-info"),
        pytest.param(">```\n><?x\n>```\n", ">```\n><?x\n>```\n\\<i>", id="quote-without-space"),
        pytest.param(">\n```\n<?x\n```\n", ">\n```\n<?x\n```\n\\<i>", id="after-empty-quote"),
        pytest.param("+ ```\n  <?x\n  ```\n", "+ ```\n  <?x\n  ```\n\\<i>", id="plus-item"),
        pytest.param("* ```\n  <?x\n  ```\n", "* ```\n  <?x\n  ```\n\\<i>", id="star-item"),
        pytest.param("1) ```\n   <?x\n   ```\n", "1) ```\n   <?x\n   ```\n\\<i>", id="parenthesis-item"),
        pytest.param("1\n```\n<?x\n```\n", "1\n```\n<?x\n```\n\\<i>", id="after-a-digit"),
        pytest.param("1x\n```\n<?x\n```\n", "1x\n```\n<?x\n```\n\\<i>", id="after-a-one"),
        pytest.param("-\n```\n<?x\n```\n", "-\n```\n<?x\n```\n\\<i>", id="after-an-empty-item"),
        pytest.param("-x\n```\n<?x\n```\n", "-x\n```\n<?x\n```\n\\<i>", id="after-a-dash"),
        pytest.param("> ```\n\n<?x", "> ```\n\n<?x\n?>\n\n\\<i>", id="blank-line-ends-the-quote"),
        pytest.param("- ```\n\n  <?x\n  ```\n", "- ```\n\n  <?x\n  ```\n\\<i>", id="blank-line-in-an-item"),
        pytest.param("```\n<?x\n    ```\n", "```\n<?x\n    ```\n\\<i>", id="closer-too-deep"),
        pytest.param("````\n<?x\n```\n", "````\n<?x\n```\n\\<i>", id="closer-too-short"),
        pytest.param("```\n<?x\n  ```\n", "```\n<?x\n  ```\n\\<i>", id="indented-closer"),
        pytest.param("```\nx\\", "```\nx\\\\<i>", id="backslash-in-code"),
    ],
)
def test_converter_code_fence_holds_no_html_block(result: str, expected: str) -> None:
    converters: dict[str, Converter] = {"u": lambda _element, _text: result}
    markdown = parse("<p><u>u</u>&lt;i&gt;</p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "<i>" not in MarkdownIt("commonmark", {"html": True}).render(markdown)


@pytest.mark.parametrize(
    ("result", "closer"),
    [
        pytest.param("~~~\n> ~~~\nx <a", "\n~~~", id="quote-line"),
        pytest.param("- ~~~\n  > ~~~\n  x <a", "", id="quote-line-in-an-item"),
    ],
)
def test_converter_fence_line_shaped_like_a_closer_in_a_quote_stays_code(result: str, closer: str) -> None:
    # the `> ~~~` line is code to a reader, as no quote opens in a fence, so the `<a` after it is code too; the writer
    # closes the fence where the result's block ends, and the item's fence ends with the item
    converters: dict[str, Converter] = {"section": lambda _element, _text: result}
    markdown = parse("<section>s</section><p>y</p>").to_markdown(Markdown(converters=converters))
    assert markdown == f"{result}{closer}\n\ny"
    assert "x &lt;a\n" in MarkdownIt("commonmark", {"html": True}).render(markdown)


@pytest.mark.parametrize(
    "result",
    [
        pytest.param("> ```\ny <a ", id="lazy-line-after-a-quote"),
        pytest.param("- ```\ny <a ", id="outdented-line-after-an-item"),
        pytest.param("1. ```\n  y <a ", id="line-short-of-an-ordered-item"),
        pytest.param("10. ```\n   y <a ", id="line-short-of-a-wide-item"),
        pytest.param("* ```\n y <a ", id="line-short-of-a-star-item"),
        pytest.param(" - ```\n  y <a ", id="line-short-of-an-indented-item"),
        pytest.param("- a\n  ```\ny <a ", id="fence-in-an-item-an-earlier-line-opened"),
        pytest.param("- a\n\n  ```\ny <a ", id="fence-after-a-blank-line-in-an-item"),
        pytest.param("- a\nb\n  ```\ny <a ", id="fence-after-a-lazy-line"),
        pytest.param("> a\n> ```\ny <a ", id="fence-in-a-quote-an-earlier-line-opened"),
        pytest.param("- > ```\n  y <a ", id="quote-in-an-item"),
        pytest.param("> - ```\n> y <a ", id="item-in-a-quote"),
        pytest.param("> > ```\n> y <a ", id="quote-in-a-quote"),
        pytest.param("- - ```\n  y <a ", id="item-in-an-item"),
        pytest.param("-\t```\ny <a ", id="tab-after-an-item-marker"),
        pytest.param(">\t```\ny <a ", id="tab-after-a-quote-marker"),
        pytest.param(">```\ny <a ", id="quote-marker-without-a-space"),
        pytest.param("> ```\n>\ny <a ", id="blank-quote-line-then-a-lazy-line"),
        pytest.param("> ```\n\ny <a ", id="blank-line-ends-the-quote"),
        pytest.param("- ```\n\ny <a ", id="blank-line-then-an-outdented-line"),
        pytest.param("a\n2. ```\ny <a ", id="ordered-marker-that-cannot-interrupt"),
        pytest.param("2. a\n   ```\ny <a ", id="fence-in-an-item-numbered-two"),
        pytest.param("2) a\n   ~~~\ny <a ", id="tilde-fence-in-an-item-numbered-two"),
        pytest.param("-\ta\n  ```\ny <a ", id="fence-in-an-item-with-a-tab"),
        pytest.param("- a\n   ```\n  ```\n  y <a ", id="closer-short-of-the-opener-indent"),
        pytest.param("- ```\n  x\n  ```\n  ~~~\ny <a ", id="second-fence-in-the-item"),
        pytest.param("> ```\n>x\n> ```\n> y <a ", id="quote-line-without-a-space"),
        pytest.param("> a\n  ```\n y\n```\nz <a ", id="top-level-fence-after-a-quote"),
        pytest.param("> a\n  <pre>\n```\n</pre>\ny <a ", id="html-block-after-a-quote"),
        pytest.param("```a`\ny <a ", id="backtick-in-the-info-string"),
        pytest.param("    ```\ny <a ", id="indented-code-not-a-fence"),
        pytest.param("````\n```\ny <a ", id="closer-too-short"),
        pytest.param("```\n~~~\ny <a ", id="closer-of-another-character"),
        pytest.param("```\n> ```\ny <a ", id="closer-behind-a-quote-marker"),
        pytest.param("> ```\n> y\n> ```\ny <a ", id="closed-in-the-quote"),
        pytest.param("> ~~~\n  y <a ", id="indented-line-after-a-quote"),
        pytest.param("- a\n<div>\ny <a ", id="html-block-after-an-item"),
        pytest.param("- a\n  <x-y>\ny <a ", id="lone-tag-in-an-item"),
        pytest.param("+\ta\n  ```\ny <a ", id="fence-in-a-plus-item-with-a-tab"),
        pytest.param("*\ta\n  ```\ny <a ", id="fence-in-a-star-item-with-a-tab"),
        pytest.param("1234567890) a\n  ```\ny <a ", id="number-too-long-for-an-item"),
        pytest.param("~~~\nx\n~~~\t\ny <a ", id="closer-with-a-trailing-tab"),
    ],
)
@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<p><u>a</u>x onclick=alert(1)&gt;</p>", id="paragraph"),
        pytest.param("<ul><li><u>a</u>x onclick=alert(1)&gt;</li></ul>", id="item"),
        pytest.param("<blockquote><p><u>a</u>x onclick=alert(1)&gt;</p></blockquote>", id="quote"),
        pytest.param("<p>w <u>a</u>x onclick=alert(1)&gt;</p>", id="mid-line"),
    ],
)
def test_converter_fence_in_a_container_leaves_no_live_tag(html: str, result: str) -> None:
    # a fence ends with its quote or list item (CommonMark 5.1, 5.2), so the text after it is read as Markdown again
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("[onclick]")


@pytest.mark.parametrize(
    "result",
    [
        pytest.param("1. <x-a>\n> ~~~\n  <pre>", id="lone-tag-in-an-item-then-a-quote-fence"),
        pytest.param("- <x-a>\n<pre>", id="lone-tag-in-an-item"),
        pytest.param("> <x-a>\n<pre>", id="lone-tag-in-a-quote"),
        pytest.param("- <div>\n> x\n<pre>", id="div-in-an-item-then-a-quote"),
        pytest.param("> <div>\n- x\n<!--", id="div-in-a-quote-then-an-item"),
        pytest.param("- a\n  > <div>\n  <?x", id="div-in-a-quote-in-an-item"),
        pytest.param("> - <x-a>\n<![CDATA[", id="lone-tag-in-an-item-in-a-quote"),
        pytest.param("- > <x-a>\n<!X", id="lone-tag-in-a-quote-in-an-item"),
        pytest.param("a\n</x-a>\n<pre>", id="end-tag-that-cannot-interrupt"),
        pytest.param("a\n<x-a>\n<pre>", id="lone-tag-that-cannot-interrupt"),
        pytest.param("</x-a>\n<pre>", id="end-tag-block"),
        pytest.param("- <pre>\n  x\n<!--", id="pre-in-an-item"),
        pytest.param("> <!--\n<pre>", id="comment-in-a-quote"),
        pytest.param("> <?x\n\n<pre>", id="instruction-in-a-quote-then-a-blank-line"),
        pytest.param("- <![CDATA[\n\n<pre>", id="cdata-in-an-item-then-a-blank-line"),
        pytest.param("> <!X\n<pre>", id="declaration-in-a-quote"),
        pytest.param("\t<![CDATA[\n<pre>", id="tab-indented-cdata"),
        pytest.param("    <div>\n<pre>", id="indented-div"),
        pytest.param("> <div>\n    <pre>", id="indented-pre-after-a-quote"),
        pytest.param("- a\n  ```\n<pre>", id="pre-after-a-fence-in-an-item"),
        pytest.param("> - - ```\n>   <pre>", id="pre-after-a-fence-in-nested-items"),
        pytest.param("- <x-a>\n  ```\n\n  <a title='", id="fence-in-a-lone-tag-block"),
        pytest.param("> <div>\n  ```\n\nx <a title='", id="fence-after-a-div-in-a-quote"),
        pytest.param("- <img title='\n<div>", id="tag-open-in-an-item"),
        pytest.param("> <img title='\n\n<pre>", id="tag-open-in-a-quote"),
        pytest.param("- <div><img title='\nx", id="tag-open-in-a-div-in-an-item"),
        pytest.param("> <pre><img title='\nx", id="tag-open-in-a-pre-in-a-quote"),
        pytest.param("- <!X\n  <img title='\n\nx", id="tag-open-in-a-declaration-in-an-item"),
        pytest.param("> <x-a>\n> <img title='\nx", id="tag-open-in-a-lone-tag-block-in-a-quote"),
        pytest.param("- <pre>\n  - </pre>\n<div>", id="pre-ended-in-an-item"),
        pytest.param("> > <pre>\n> x\n<!--", id="pre-in-nested-quotes"),
        pytest.param("1) <x-a>\n   x\n<pre>", id="lone-tag-in-an-ordered-item"),
        pytest.param("-\t<x-a>\n<pre>", id="tab-after-an-item-marker"),
        pytest.param(">\t<x-a>\n<pre>", id="tab-after-a-quote-marker"),
        pytest.param("10. <div>\n    x\n<pre>", id="div-in-a-wide-item"),
        pytest.param("> <x-a>\n<!-- x -->\n<pre>", id="comment-closed-on-its-line-after-a-quote"),
        pytest.param("> <div>\n<pre>\n\n~~~\nx", id="fence-after-a-pre-in-a-div-in-a-quote"),
        pytest.param("> <pre>\n</pre>\n~~~\nx", id="fence-after-an-end-tag-line"),
    ],
)
@pytest.mark.parametrize(
    "text",
    [
        pytest.param("&lt;b onclick=alert(1)&gt;", id="tag"),
        pytest.param("' onclick=alert(1) x='", id="attribute"),
    ],
)
@pytest.mark.parametrize(
    "host",
    [
        pytest.param("<p><u>a</u>{text}</p>", id="paragraph"),
        pytest.param("<ul><li><u>a</u>{text}</li></ul>", id="item"),
        pytest.param("<blockquote><p><u>a</u>{text}</p></blockquote>", id="quote"),
        pytest.param("<p>w <u>a</u>{text}</p>", id="mid-line"),
    ],
)
def test_converter_html_block_in_a_container_leaves_no_live_tag(host: str, text: str, result: str) -> None:
    # an HTML block ends with its quote or list item (CommonMark 5.1, 5.2), and the lines after may open another
    markdown = parse(host.format(text=text)).to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("[onclick]")


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("- <x-a>\n<pre>", "- <x-a>\n<pre>\n</pre>", id="block-after-an-item"),
        pytest.param("a\n</x-a>\n<pre>", "a\n</x-a>\n<pre>\n</pre>", id="block-after-a-tag-that-cannot-interrupt"),
        pytest.param("> <!--\n<pre>", "> <!--\n<pre>\n</pre><!-->", id="either-block-may-be-open"),
        pytest.param("- <div><img title='\nx", "- <div><img title=''>\nx", id="tag-closed-where-the-block-may-end"),
        pytest.param(
            "<div title='\n\n<div title='\n\n<pre>",
            "<div title=''>\n\n<div title=''>\n\n<pre>\n</pre>",
            id="block-after-two-closed-tags",
        ),
    ],
)
def test_converter_html_block_a_container_may_end_gets_its_end(result: str, expected: str) -> None:
    converters: dict[str, Converter] = {"u": lambda _element, _text: result}
    markdown = parse("<p><u>a</u>&lt;b onclick=alert(1)&gt;</p>").to_markdown(Markdown(converters=converters))
    assert markdown == f"{expected}\n\n\\<b onclick=alert(1)>"


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<section>s</section><p>z</p>",
            {"section": lambda _element, text: f"> <!--{text}"},
            "> <!--s\n<!-->\n\nz",
            id="quote",
        ),
        pytest.param(
            "<section>s</section><p>z</p>",
            {"section": lambda _element, text: f"- <!--{text}"},
            "- <!--s\n<!-->\n\nz",
            id="list-item",
        ),
        pytest.param(
            "<blockquote><article><h6>s</h6><p>z</p></article></blockquote>",
            {"article": lambda _element, text: f"> {text}", "h6": lambda _element, text: f"<!--{text}"},
            "> > <!--s\n> <!-->\n> \n> z",
            id="quote-around-the-result",
        ),
    ],
)
def test_converter_comment_left_open_in_a_container_gets_an_empty_comment(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # the writer's line that ends the comment lies outside the container the comment opened in, which a reader ends
    # there, leaving the comment open in the HTML; an empty comment there is an HTML block that ends it (4.6)
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert parse(MarkdownIt("commonmark").render(markdown)).select("p")[-1].text == "z"


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("<div>|\n|-|\n<pre>", "<div>|\n|-|\n<pre>\n</pre>", id="block-after-the-table-head"),
        pytest.param("<div>|\n|-|\n|a|\n<script>", "<div>|\n|-|\n|a|\n<script>\n</script>", id="block-after-a-row"),
        pytest.param(
            "<div>|\n|-|\n<!--\n-->\n<pre>", "<div>|\n|-|\n<!--\n-->\n<pre>\n</pre>", id="block-after-a-block"
        ),
        pytest.param("<!--|\n|-|\n<pre>", "<!--|\n|-|\n<pre>\n</pre>-->", id="raw-block-after-a-comment"),
        pytest.param("<pre>|\n|-|\n<script>", "<pre>|\n|-|\n<script>\n</pre>", id="other-raw-element"),
        pytest.param("<div>|\nx\n<pre>", "<div>|\nx\n<pre>", id="no-delimiter-row"),
        pytest.param("<div>\n|-|\n<pre>", "<div>\n|-|\n<pre>", id="no-pipe-in-the-head"),
        pytest.param("<pre></pre>|\n|-|\n<pre>", "<pre></pre>|\n|-|\n<pre>\n</pre>", id="block-ended-on-the-head"),
    ],
)
def test_converter_html_block_markdown_it_reads_as_a_table_gets_its_end(result: str, expected: str) -> None:
    # markdown-it tries a table before an HTML block, so a line the block holds for commonmark.js may open another
    converters: dict[str, Converter] = {"u": lambda _element, _text: result}
    markdown = parse("<p><u>a</u>&lt;b onclick=alert(1)&gt;</p>").to_markdown(Markdown(converters=converters))
    assert markdown == f"{expected}\n\n\\<b onclick=alert(1)>"
    assert not parse(MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)).select("[onclick]")


def test_converter_result_line_ending_reads_the_writer_tag_before_it() -> None:
    # the writer reopens `<strong>` past the block the first result ends, and the second result's line ending leaves
    # it alone on its line, where it opens an HTML block of start condition 7
    converters: dict[str, Converter] = {
        "u": lambda _element, _text: "\n<?`\n  \n```",
        "i": lambda _element, _text: "\n",
    }
    html = "<p><strong><u></u><i></i>&lt;b onclick=alert(1)&gt;</strong></p>"
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown.endswith("<strong>\n</strong>\n\n<strong>\\<b onclick=alert(1)></strong>")


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("> ```\ny <a ", "> ```\ny \\<a x onclick=alert(1)>", id="quote"),
        pytest.param("- ```\ny <a ", "- ```\ny \\<a x onclick=alert(1)>", id="item"),
    ],
)
def test_converter_fence_in_a_container_ends_with_it(result: str, expected: str) -> None:
    converters: dict[str, Converter] = {"u": lambda _element, _text: result}
    markdown = parse("<p><u>a</u>x onclick=alert(1)&gt;</p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("a\n~~~", "c\n~~~\n<a", id="tilde"),
        pytest.param("a\n```\nb", "c\n```\n<a", id="backtick"),
    ],
)
def test_converter_fence_a_result_leaves_open_is_closed_by_a_later_one(first: str, second: str) -> None:
    # the second result's fence line closes the first one's fence, so its `<a` is text
    converters: dict[str, Converter] = {"u": lambda _element, _text: first, "i": lambda _element, _text: second}
    markdown = parse("<p>w<u>a</u> <i>b</i> onclick=alert(1)&gt;</p>").to_markdown(Markdown(converters=converters))
    assert markdown.endswith("\n\\<a onclick=alert(1)>")
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("[onclick]")


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        pytest.param({}, "`<img src=x onclick=alert(1)>`", id="fence-text"),
        pytest.param(
            {"p": lambda _element, text: text},
            "<code>\\<img src\\=x onclick\\=alert\\(1\\)\\></code>",
            id="in-a-converted-paragraph",
        ),
    ],
)
def test_converter_fence_opener_comment_stays_on_the_opener_line(extra: dict[str, Converter], expected: str) -> None:
    # a wrap break ends the opener's line, so the span on the line after it is the fence's text, or raw with no comment
    # before it where a converter may still move it out of the fence, as `<!--` there would open an HTML block
    converters: dict[str, Converter] = {"u": lambda _element, _text: "a\n```", **extra}
    html = "<p><u>u</u> xxxxxxxxxx <code>&lt;img src=x onclick=alert(1)&gt;</code></p>"
    markdown = parse(html).to_markdown(Markdown(converters=converters, wrapping=Markdown.Wrapping(width=8)))
    assert markdown == f"a\n```\nxxxxxxxxxx\n{expected}"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p><u></u><u></u><s></s>x</p>", "  <div>\n\nx", id="tag"),
        pytest.param("<ul><li><u></u><u></u><s></s>x</li></ul>", "-   <div>\n\n    x", id="tag-in-item"),
        pytest.param("<p><u></u><u></u><i></i><u></u>x</p>", "  - x", id="marker"),
    ],
)
def test_converter_whitespace_results_leave_the_line_to_a_later_one(html: str, expected: str) -> None:
    # the line is read on from its unsettled head, past the whitespace an earlier result's reading already trimmed
    converters: dict[str, Converter] = {
        "u": lambda _element, _text: " ",
        "s": lambda _element, _text: "<div>",
        "i": lambda _element, _text: "-",
    }
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


_ITEM: Final[str] = "<ul><li><b>x</b><p>y</p></li></ul>"


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param(_ITEM, " {}", "-  x\n\n   y", id="space"),
        pytest.param(_ITEM, "   {}", "-    x\n\n     y", id="three-spaces"),
        pytest.param(_ITEM.replace("ul", "ol"), "\t{}", "1. \tx\n\n    y", id="tab"),
        pytest.param(_ITEM, "  {}\n\nz", "-   x\n    \n    z\n\n    y", id="result-blocks"),
        pytest.param("<ul><li><b>x</b> y<p>z</p></li></ul>", "  ", "-    y\n\n     z", id="whitespace-then-text"),
        pytest.param(
            "<ul><li><b>x</b><i>w</i>y<p>z</p></li></ul>", "  ", "-   wy\n\n    z", id="whitespace-then-result"
        ),
        pytest.param(
            f"<blockquote>{_ITEM.replace('ul', 'ol')}</blockquote>", "  {}", "> 1.   x\n>\n>      y", id="quoted"
        ),
        pytest.param(f"<ul><li>{_ITEM}</li></ul>", "  {}", "- \n  -   x\n\n      y", id="nested"),
        pytest.param(_ITEM, "    {}", "-     x\n\n  y", id="indented-code"),
        pytest.param("<ul><li><b>x</b> y<p>z</p></li></ul>", "\t ", "- \t  y\n\n  z", id="whitespace-then-code"),
        pytest.param(
            "<ol start='10'><li><b>x</b><p>y</p></li></ol>", "\t{}", "10. \tx\n\n    y", id="tab-indented-code"
        ),
        pytest.param(_ITEM, "  \n{}", "-   \n  x\n\n  y", id="blank-first-line"),
        pytest.param("<ul><li>a<b>x</b><p>y</p></li></ul>", " {}", "- a x\n\n  y", id="after-text"),
        pytest.param("<ul><li>a.<b>x</b><p>y</p></li></ul>", " {}", "- a. x\n\n  y", id="after-text-and-dot"),
        pytest.param("<ul><li>.<b>x</b><p>y</p></li></ul>", " {}", "- . x\n\n  y", id="after-dot"),
        pytest.param("<ul><li><em><b>x</b></em><p>y</p></li></ul>", " {}", "- <em> x</em>\n\n  y", id="after-emphasis"),
    ],
)
def test_converter_whitespace_after_item_marker_keeps_later_blocks_in_the_item(
    html: str, result: str, expected: str
) -> None:
    # one to four columns after the marker put the item's content past them, five or more start it with indented code,
    # and a blank first line leaves it one column past the marker (CommonMark 5.2 rules 1 to 3)
    converters: dict[str, Converter] = {
        "b": lambda _element, text: result.format(text),
        "i": lambda _element, text: text,
    }
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    items = parse(MarkdownIt("commonmark").render(markdown)).select("li")
    assert items[-1].text.rstrip().endswith(("y", "z"))


def test_converter_whitespace_after_item_marker_moves_an_indented_code_block() -> None:
    converters: dict[str, Converter] = {"b": lambda _element, text: f"  {text}"}
    options = Markdown(converters=converters, code=Markdown.Code(block_style="indented"))
    markdown = parse("<ul><li><p><b>x</b></p><pre>y</pre></li></ul>").to_markdown(options)
    assert markdown == "-   x\n\n        y"
    assert parse(MarkdownIt("commonmark").render(markdown)).select("li pre code")[0].text == "y\n"


@pytest.mark.parametrize(
    "result",
    [
        pytest.param("> a\n  <div>\n\n~~~\nx <a", id="indented-block"),
        pytest.param("> <!-- c -->\n~~~\nx <a", id="block-in-the-quote"),
    ],
)
def test_converter_fence_after_an_html_block_past_a_quote_is_code(result: str) -> None:
    # the fence line closes the quote, as neither a block nor a fence may be a lazy line, so the fence is top-level and
    # the writer closes it where the result's block ends
    converters: dict[str, Converter] = {"section": lambda _element, _text: result}
    markdown = parse("<section>s</section><p>y</p>").to_markdown(Markdown(converters=converters))
    assert markdown == f"{result}\n~~~\n\ny"
    assert "x &lt;a\n" in MarkdownIt("commonmark", {"html": True}).render(markdown)


@pytest.mark.parametrize(
    "result",
    [
        pytest.param("a\n```<b", id="later-line"),
        pytest.param("```<b", id="first-line"),
        pytest.param("a\n   ```<b", id="indented"),
    ],
)
def test_converter_fence_opener_on_its_last_line_is_read_as_text(result: str) -> None:
    converters: dict[str, Converter] = {"u": lambda _element, _text: result}
    markdown = parse("<p><u>u</u> title=x&gt;<code>c</code></p>").to_markdown(Markdown(converters=converters))
    # the result's unmatched run writes the code span raw, and a comment puts the backtick a fence's info string may not
    # hold in its place
    assert markdown == f"{result[:-2]}\\<b title=x><!--`--><code>c</code>"
    assert _live_markup(markdown) == ["<!--`-->", "<code>", "</code>"]


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("a\n    ```<b", "a\n    ```\\<b title=x><code>c</code>", id="indented-code"),
        pytest.param("a\n   `", "a\n   ` title=x><code>c</code>", id="spaces-to-the-end"),
        pytest.param("a\n~~~`<b", "a\n~~~`<b title=x>`c`", id="tilde-fence"),
    ],
)
def test_converter_line_that_opens_no_backtick_fence_keeps_raw_code_bare(result: str, expected: str) -> None:
    converters: dict[str, Converter] = {"u": lambda _element, _text: result}
    markdown = parse("<p><u>u</u> title=x&gt;<code>c</code></p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected


@pytest.mark.parametrize(
    ("html", "first", "expected"),
    [
        pytest.param("<p><u>u</u></p>", "```", "```\n```\n\n```\n<?x\n```\n\n?>\n\n\\<i>", id="left-open"),
        pytest.param(
            "<ul><li><u>u</u></li></ul>", "```", "- ```\n\n```\n<?x\n```\n\n?>\n\n\\<i>", id="left-open-in-an-item"
        ),
        pytest.param(
            "<p><u>u</u>a</p>", "```\nb\n```", "```\nb\n```a\n```\n\n```\n<?x\n```\n\n?>\n\n\\<i>", id="closer-joined"
        ),
        pytest.param(
            "<section><u>u</u></section>", "```\nb\n```", "```\nb\n```\n\n```\n<?x\n```\n\\<i>", id="closer-kept"
        ),
        pytest.param(
            "<p><u>u</u>a</p>", "x\n2. ```\nb", "x\n2. ```\nba\n\n```\n<?x\n```\n\n?>\n\n\\<i>", id="unread-fence"
        ),
        pytest.param("<h1><u>u</u></h1>", "```\nb\n```", "# ``` b ```\n\n```\n<?x\n```\n\\<i>", id="heading"),
    ],
)
def test_converter_fence_a_result_may_leave_open_turns_fence_reading_off(html: str, first: str, expected: str) -> None:
    converters: dict[str, Converter] = {
        "u": lambda _element, _text: first,
        "i": lambda _element, _text: "```\n<?x\n```\n",
    }
    markdown = parse(f"{html}<p><i>i</i>&lt;i&gt;</p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected


def test_quote_after_raw_list_in_tight_item() -> None:
    markdown = md("<ul><li><ol reversed><li>a</li></ol><blockquote>b</blockquote></li></ul>")
    assert parse(_render(markdown)).select("li blockquote")[0].text.strip() == "b"


def test_quote_after_converter_table_in_tight_item() -> None:
    page = parse("<ul><li><u>x</u><blockquote>b</blockquote></li></ul>")
    options = Markdown(converters={"u": lambda _, text: f"<table><tr><td>{text}</td></tr></table>"})
    assert parse(_render(page.to_markdown(options))).select("li blockquote")[0].text.strip() == "b"


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("<x-a>", "- <x-a>\n\n  > \\<i>", id="custom-element"),
        pytest.param("<h7x>", "- <h7x>\n\n  > \\<i>", id="digit-in-name"),
        pytest.param("</x-a >", "- </x-a >\n\n  > \\<i>", id="closing-tag"),
        pytest.param("<x\ty>", "- <x\ty>\n\n  > \\<i>", id="tab-before-attribute"),
        pytest.param("<x-a/>", "- <x-a/>\n\n  > \\<i>", id="self-closing"),
        pytest.param("<x a='>'>", "- <x a='>'>\n\n  > \\<i>", id="single-quoted-bracket"),
        pytest.param('<x a = "b" c=d :e _f>', '- <x a = "b" c=d :e _f>\n\n  > \\<i>', id="attributes"),
        pytest.param("<img src=a> z", "- <img src=a> z\n  > \\<i>", id="tag-then-text"),
        pytest.param("<b>x</b>", "- <b>x</b>\n  > \\<i>", id="element"),
        pytest.param("<x a=b=c>", "- <x a=b=c>\n  > \\<i>", id="equals-in-unquoted-value"),
        pytest.param("<x a='b>", "- \\<x a='b>\n  > \\<i>", id="unclosed-quote"),
        pytest.param("<x a=>", "- <x a=>\n  > \\<i>", id="empty-unquoted-value"),
        pytest.param("<x a>b>", "- <x a>b>\n  > \\<i>", id="text-after-tag"),
        pytest.param("<x a/b>", "- <x a/b>\n  > \\<i>", id="slash-inside"),
        pytest.param("<xa\u00e9>", "- <xa\u00e9>\n  > \\<i>", id="non-ascii-name"),
        pytest.param('<x a"b>', '- <x a"b>\n  > \\<i>', id="quote-in-name"),
        pytest.param("</x a>", "- </x a>\n  > \\<i>", id="closing-tag-attribute"),
        pytest.param("<-x>", "- <-x>\n  > \\<i>", id="no-letter-first"),
        pytest.param("<x\ufeffy>", "- \\<x\ufeffy>\n  > \\<i>", id="byte-order-mark-before-attribute"),
        pytest.param("<x a=\u00e9>", "- <x a=\u00e9>\n\n  > \\<i>", id="non-ascii-unquoted-value"),
        pytest.param("<x -a>", "- <x -a>\n  > \\<i>", id="attribute-without-a-letter"),
        pytest.param("</", "- \\</\n  > \\<i>", id="bare-closing"),
        pytest.param("<x\u00a0\nb", "- \\<x\u00a0\n  b\n  > \\<i>", id="space-then-line-end"),
        pytest.param("</x\nb", "- </x\n  b\n  > \\<i>", id="closing-name-then-line-end"),
        pytest.param("<x a\nb", "- \\<x a\n  b\n  > \\<i>", id="attribute-then-line-end"),
        pytest.param("<x a=\nb", "- \\<x a=\n  b\n  > \\<i>", id="equals-then-line-end"),
        pytest.param("<x a=b\nb", "- \\<x a=b\n  b\n  > \\<i>", id="unquoted-value-then-line-end"),
    ],
)
def test_converter_lone_tag_line_ends_before_a_tight_quote(result: str, expected: str) -> None:
    markdown = parse(_TIGHT_ITEM_THEN_QUOTE).to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected
    assert "&lt;i&gt;" in MarkdownIt("commonmark", {"html": True}).render(markdown)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("<img src=\0", "\\<img src=\0x onerror=alert(1)>", id="unquoted-value"),
        pytest.param("<img\0 src=", "<img\0 src=x onerror=alert(1)>", id="tag-name"),
        pytest.param("<img src='\0'", "\\<img src='\0'x onerror=alert(1)>", id="quoted-value"),
        pytest.param("<!-- \0", "<!-- \0\n-->\n\nx onerror=alert(1)>", id="comment"),
    ],
)
def test_converter_result_holding_nul_is_read_as_readers_read_it(result: str, expected: str) -> None:
    html = "<p><u>a</u>x onerror=alert(1)&gt;</p>"
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("[onerror]")


def test_converter_lone_tag_line_holding_nul_ends_before_a_tight_quote() -> None:
    markdown = parse(_TIGHT_ITEM_THEN_QUOTE).to_markdown(Markdown(converters={"u": lambda _element, _text: "<x a=\0>"}))
    assert markdown == "- <x a=\0>\n\n  > \\<i>"
    assert "&lt;i&gt;" in MarkdownIt("commonmark", {"html": True}).render(markdown)


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param(
            "<blockquote><p><u>a</u>{}</p></blockquote>", "\t<div>", "> \t<div>\n>\n> {}", id="tab-after-quote-prefix"
        ),
        pytest.param("<p><u>a</u>{}</p>", ">\t<div>", ">\t<div>\n\n{}", id="tab-after-quote-marker"),
        pytest.param("<p><u>a</u>{}</p>", "-\t<div>", "-\t<div>\n\n{}", id="tab-after-bullet"),
        pytest.param("<p><u>a</u>{}</p>", "1)\t<div>", "1)\t<div>\n\n{}", id="tab-after-number"),
        pytest.param("<p><u>a</u>{}</p>", "- > 2. <div>", "- > 2. <div>\n\n{}", id="nested-markers"),
        pytest.param("<p><u>a</u>a\n{}</p>", "-<pre>\n\n<?x", "-<pre>\n\n<?x\n?>\n\na {}", id="dash-then-tag"),
        pytest.param("<p><u>a</u>{}</p>", "1.<div>", "1.<div>{}", id="number-then-tag"),
        pytest.param("<p><u>a</u>{}</p>", "*<div>", "*<div>{}", id="star-then-tag"),
        pytest.param("<p><u>a</u>{}</p>", "1234567890. <div>", "1234567890. <div>{}", id="ten-digits"),
        pytest.param("<p><u>a</u>{}</p>", "+ <div>", "+ <div>\n\n{}", id="plus"),
        pytest.param("<p><u>a</u>{}</p>", "* <div>", "* <div>\n\n{}", id="star"),
        pytest.param("<p><u>a</u>{}</p>", "-\n<div>", "-\n<div>\n\n{}", id="empty-item"),
        pytest.param("<p><u>a</u>{}</p>", "a\n12", "a\n12{}", id="digits-at-line-end"),
        pytest.param("<p><u>a</u>{}</p>", "12<div>", "12<div>{}", id="digits-then-tag"),
    ],
)
def test_converter_html_block_is_read_past_container_markers(html: str, result: str, expected: str) -> None:
    page = parse(html.format("&lt;img src=x onerror=alert(1)&gt;"))
    markdown = page.to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected.format("\\<img src=x onerror=alert(1)>")
    assert "&lt;img" in MarkdownIt("commonmark", {"html": True}).render(markdown)


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param(
            "<p>x <u>a</u> <code>{}</code></p>",
            "`",
            r"x ` <code>\<img src\=x onerror\=alert\(1\)\></code>",
            id="unmatched-backtick",
        ),
        pytest.param(
            "<p>x <u>a</u> <code>x)</code> <code>{}</code></p>",
            "![a](",
            r"x ![a]( <code>x\)</code> <code>\<img src\=x onerror\=alert\(1\)\></code>",
            id="open-destination",
        ),
        pytest.param("<p>x <u>a</u> <code>a`b</code></p>", "`", "x ` <code>a&#96;b</code>", id="backtick-in-code"),
        pytest.param(
            "<p>x <u>a</u> <code>{}</code></p>", "`a`", "x `a` `<img src=x onerror=alert(1)>`", id="matched-backticks"
        ),
        pytest.param("<p>x <u>a</u> <code>x)</code></p>", "[a](/x)", "x [a](/x) `x)`", id="closed-destination"),
        pytest.param(
            "<p>x <u>a</u> <code>x)</code></p>", "[a](b(c)", r"x [a](b(c) <code>x\)</code>", id="nested-parens"
        ),
        pytest.param("<p>x <u>a</u> <code>x)</code></p>", r"[a](\(", r"x [a](\( <code>x\)</code>", id="escaped-paren"),
        pytest.param(
            "<p>x <u>a</u></p><p><code>{}</code></p>", "`", "x `\n\n`<img src=x onerror=alert(1)>`", id="next-paragraph"
        ),
        pytest.param("<p>x <u>a</u><code>b`c</code></p>", "`x`", r"x `x`<code>b\`c</code>", id="adjacent-span"),
        pytest.param("<p>x <u>a</u> <code>x)</code></p>", "(a", "x (a `x)`", id="paren-first"),
        pytest.param("<p>x <u>a</u> <code>x)</code></p>", "a)", "x a) `x)`", id="close-paren-only"),
        pytest.param("<p>x <u>a</u> <code>x)</code></p>", "a]b(c", "x a]b(c `x)`", id="bracket-apart-from-paren"),
        pytest.param("<p>x <u>a</u> <code>x)</code></p>", ")[a](/x)", "x )[a](/x) `x)`", id="close-paren-before-link"),
        pytest.param(
            "<p><code>{}</code><u>a</u> z</p>",
            "`x",
            "`<img src=x onerror=alert(1)>`<!---->`x z",
            id="backtick-after-span",
        ),
        pytest.param(
            "<p><code>{}</code><u>a</u> z</p>", "x`", "`<img src=x onerror=alert(1)>`x` z", id="text-after-span"
        ),
    ],
)
def test_converter_result_left_open_keeps_code_spans_closed(html: str, result: str, expected: str) -> None:
    page = parse(html.format("&lt;img src=x onerror=alert(1)&gt;"))
    markdown = page.to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param(
            "<div>x <u>a</u> <i>b<div>c</div>d</i> <code>{}</code></div>",
            "`",
            r"x ` c <code>\<img src\=x onerror\=alert\(1\)\></code>",
            id="unmatched-backtick",
        ),
        pytest.param(
            "<div>x <u>a</u><i>b<div>c</div>d</i><code>x)</code> <code>{}</code></div>",
            "![a](/y",
            r"x ![a](/yc<code>x\)</code> <code>\<img src\=x onerror\=alert\(1\)\></code>",
            id="open-destination",
        ),
    ],
)
def test_converter_result_left_open_survives_a_converted_element_holding_a_block(
    html: str, result: str, expected: str
) -> None:
    converters: dict[str, Converter] = {"u": lambda _element, _text: result, "i": lambda _element, _text: "c"}
    markdown = parse(html.format("&lt;img src=x onerror=alert(1)&gt;")).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


_ATTRIBUTE_TEXT: Final[str] = "x <u>a</u>' src=x onerror=alert(1)&gt;"


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param(
            f"<p>{_ATTRIBUTE_TEXT}</p>",
            "<a title='\n# <img title='>",
            "x <a title='\n# \\<img title='>' src=x onerror=alert(1)>",
            id="heading-line",
        ),
        pytest.param(
            f"<p>{_ATTRIBUTE_TEXT}</p>",
            "<a title='\n> <img title='>",
            "x \\<a title='\n> \\<img title='>' src=x onerror=alert(1)>",
            id="quote-line",
        ),
        pytest.param(
            f"<p>{_ATTRIBUTE_TEXT}</p>",
            "<a title='\n- <img title='>",
            "x \\<a title='\n- \\<img title='>' src=x onerror=alert(1)>",
            id="item-line",
        ),
        pytest.param(
            f"<p>{_ATTRIBUTE_TEXT}</p>",
            "<a title='\n---",
            "x \\<a title='\n---' src=x onerror=alert(1)>",
            id="rule-joined-by-text",
        ),
        pytest.param(
            "<p>x <u>a</u>`' src=x onerror=alert(1)&gt;</p>",
            "<a title='\n```",
            "x \\<a title='\n```&#96;' src=x onerror=alert(1)>",
            id="fence-joined-by-text",
        ),
        pytest.param(
            f"<p>{_ATTRIBUTE_TEXT}</p>",
            "<a title='\n#",
            "x \\<a title='\n#' src=x onerror=alert(1)>",
            id="hash-joined-by-text",
        ),
        pytest.param(
            f"<h1>{_ATTRIBUTE_TEXT}</h1>",
            "\n- <a title='\nb",
            "# x  - \\<a title=' b' src=x onerror=alert(1)>",
            id="lines-after-a-heading",
        ),
        pytest.param(
            f"<h2>{_ATTRIBUTE_TEXT}</h2>",
            "<a title='\n<img title='>",
            "## x <a title=' <img title='>' src=x onerror=alert(1)>",
            id="heading-element",
        ),
        pytest.param(
            "<table><tr><th>h</th></tr><tr><td>x <u>a</u> onerror=alert(1)&gt;</td></tr></table>",
            "<a title='\n\n<img title='",
            "| h |\n| --- |\n| x \\<a title=' \\<img title=' onerror=alert(1)> |",
            id="table-cell",
        ),
        pytest.param(
            f"<p>{_ATTRIBUTE_TEXT}</p>",
            "<img title='\nx'>",
            "x <img title='\nx'>' src=x onerror=alert(1)>",
            id="paragraph-line",
        ),
        pytest.param(
            f"<p>{_ATTRIBUTE_TEXT}</p>",
            "```\n<img title='\n```",
            "x ```\n<img title='\n```' src=x onerror=alert(1)>",
            id="fenced-code",
        ),
        pytest.param(
            f"<p>{_ATTRIBUTE_TEXT}</p>",
            "<a title='\n---\nb",
            "x <a title='\n---\nb' src=x onerror=alert(1)>",
            id="setext-heading",
        ),
    ],
)
def test_converter_result_lines_are_read_as_blocks(html: str, result: str, expected: str) -> None:
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)).select("[onerror]")


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("<a\n> b", "x \\<a\n> b' src=x onerror=alert(1)>", id="tag-before-quote"),
        pytest.param("<a\n# b", "x <a\n# b' src=x onerror=alert(1)>", id="tag-before-heading"),
        pytest.param("<a b=c\n# d", "x <a b=c\n# d' src=x onerror=alert(1)>", id="value-before-heading"),
        pytest.param("<ab:c\n> d", "x <ab:c\n> d' src=x onerror=alert(1)>", id="autolink-before-quote"),
        pytest.param("<a title='\n    # b", "x \\<a title='\n    # b' src=x onerror=alert(1)>", id="indented-hash"),
        pytest.param("<a title='\n\u0000b", "x \\<a title='\n\u0000b' src=x onerror=alert(1)>", id="nul-line"),
        pytest.param("<a title='\n===\nb", "x \\<a title='\n===\nb' src=x onerror=alert(1)>", id="equals-rule"),
        pytest.param("<a title='\n12\nb", "x \\<a title='\n12\nb' src=x onerror=alert(1)>", id="digits"),
        pytest.param("<a title='\n~~~\nb\n~~~", "x <a title='\n~~~\nb\n~~~' src=x onerror=alert(1)>", id="tilde-fence"),
        pytest.param(
            "<a title='\n```js\nb\n```", "x <a title='\n```js\nb\n```' src=x onerror=alert(1)>", id="fence-info"
        ),
        pytest.param(
            "<a title='\n``` \nb\n```", "x <a title='\n``` \nb\n```' src=x onerror=alert(1)>", id="fence-trailing-space"
        ),
        pytest.param(
            "<a title='\n#######\nb", "x \\<a title='\n#######\nb' src=x onerror=alert(1)>", id="seven-hashes"
        ),
        pytest.param("<a title='\n#\tb\nc", "x <a title='\n#\tb\nc' src=x onerror=alert(1)>", id="hash-tab"),
        pytest.param("<a title='\n#\nb", "x <a title='\n#\nb' src=x onerror=alert(1)>", id="empty-heading"),
        pytest.param("<a title='\n#b\nc", "x \\<a title='\n#b\nc' src=x onerror=alert(1)>", id="hash-then-text"),
        pytest.param(
            "<a title='\n|-|\n> |-|\nb", "x \\<a title='\n|-|\n> |-|\nb' src=x onerror=alert(1)>", id="delimiter-rows"
        ),
        pytest.param(
            "<a title='\n    |-|\nb", "x \\<a title='\n    |-|\nb' src=x onerror=alert(1)>", id="indented-delimiter-row"
        ),
        pytest.param("<a title='\n1)\tb", "x \\<a title='\n1)\tb' src=x onerror=alert(1)>", id="number-tab"),
        pytest.param(
            "<a title='\n1234567890. b", "x \\<a title='\n1234567890. b' src=x onerror=alert(1)>", id="ten-digits"
        ),
        pytest.param("<a title='\n1x\nb", "x \\<a title='\n1x\nb' src=x onerror=alert(1)>", id="digit-then-text"),
        pytest.param("<a title='\n-- x\nb", "x \\<a title='\n-- x\nb' src=x onerror=alert(1)>", id="double-dash"),
        pytest.param("<a title='\n-\tb", "x \\<a title='\n-\tb' src=x onerror=alert(1)>", id="dash-tab"),
        pytest.param("<a title='\n>b", "x \\<a title='\n>b' src=x onerror=alert(1)>", id="quote-without-space"),
        pytest.param("<a title='\n-x", "x \\<a title='\n-x' src=x onerror=alert(1)>", id="dash-then-text"),
        pytest.param("<a title='\n>\nb", "x \\<a title='\n>\nb' src=x onerror=alert(1)>", id="empty-quote"),
        pytest.param("<a title='\n1.\nb", "x \\<a title='\n1.\nb' src=x onerror=alert(1)>", id="empty-item"),
        pytest.param("<a title='\n+ x", "x \\<a title='\n+ x' src=x onerror=alert(1)>", id="plus-item"),
        pytest.param("<a title='\n* x", "x \\<a title='\n* x' src=x onerror=alert(1)>", id="star-item"),
        pytest.param(
            "```\n|-|\n```\n<a title='", "x ```\n|-|\n```\n<a title='' src=x onerror=alert(1)>", id="row-in-code-span"
        ),
        pytest.param(
            "````\n```\n<a title='\n~~~~\n````",
            "x ````\n```\n<a title='\n~~~~\n````' src=x onerror=alert(1)>",
            id="longer-fence",
        ),
        pytest.param(
            "```\n``` x\n<a title='\n```",
            "x ```\n``` x\n<a title='\n```' src=x onerror=alert(1)>",
            id="fence-with-info",
        ),
        pytest.param("<a title='\n~~\nb", "x \\<a title='\n~~\nb' src=x onerror=alert(1)>", id="two-tildes"),
        pytest.param(
            "<a title='\n```\t\nb\n```", "x <a title='\n```\t\nb\n```' src=x onerror=alert(1)>", id="fence-trailing-tab"
        ),
        pytest.param(
            "<a title='\n\t|-|\nb", "x \\<a title='\n\t|-|\nb' src=x onerror=alert(1)>", id="tab-delimiter-row"
        ),
        pytest.param(
            "<a title='\n```\nb\n~~~\n```",
            "x <a title='\n```\nb\n~~~\n```' src=x onerror=alert(1)>",
            id="other-fence-char",
        ),
        pytest.param(
            "<a title='\n```\n|-|\n```", "x <a title='\n```\n|-|\n```' src=x onerror=alert(1)>", id="row-in-fence"
        ),
        pytest.param(
            "<a title='\n```\nb\n``` x\n```",
            "x <a title='\n```\nb\n``` x\n```' src=x onerror=alert(1)>",
            id="closer-with-info",
        ),
        pytest.param(
            "<a title='\n````\nb\n```\n````",
            "x <a title='\n````\nb\n```\n````' src=x onerror=alert(1)>",
            id="shorter-closer",
        ),
    ],
)
def test_converter_result_lines_are_read_like_a_reader(result: str, expected: str) -> None:
    html = f"<p>{_ATTRIBUTE_TEXT}</p>"
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)).select("[onerror]")


def test_converter_result_after_a_line_ending_one_stays_in_the_heading() -> None:
    results = {"a": "\n", "b": "<a title='\nc"}
    page = parse("<h1>x <u>a</u> <u>b</u>' src=x onerror=alert(1)&gt;</h1>")
    markdown = page.to_markdown(Markdown(converters={"u": lambda _element, text: results[text]}))
    assert markdown == "# x   \\<a title=' c' src=x onerror=alert(1)>"
    rendered = parse(MarkdownIt("commonmark", {"html": True}).render(markdown))
    assert not rendered.select("[onerror]")
    assert rendered.select("h1")[0].text == "x   <a title=' c' src=x onerror=alert(1)>"


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param(
            "<table><tr><th>h</th></tr><tr><td>{}</td></tr></table>",
            "<img title='\n<div>",
            "| h |\n| --- |\n| x \\<img title=' <div>' onerror=alert(1) src=x> |",
            id="block-tag-in-a-cell",
        ),
        pytest.param(
            "<table><tr><th>{}</th></tr></table>",
            "<img title='\n<div>",
            "| x \\<img title=' <div>' onerror=alert(1) src=x> |\n| --- |",
            id="block-tag-in-a-header",
        ),
        pytest.param(
            "<table><tr><th>h</th></tr><tr><td>{}</td></tr></table>",
            "<img title='\n<![CDATA[",
            "| h |\n| --- |\n| x \\<img title=' \\<![CDATA[' onerror=alert(1) src=x> |",
            id="cdata-in-a-cell",
        ),
        pytest.param(
            "<table><tr><th>h</th></tr><tr><td>{}</td></tr></table>",
            "<img title='\n<pre>",
            "| h |\n| --- |\n| x \\<img title=' <pre>' onerror=alert(1) src=x> |",
            id="raw-block-in-a-cell",
        ),
        pytest.param(
            "<table><tr><th>h</th></tr><tr><td><a href='/y'>{}</a></td></tr></table>",
            "<img title='\n<div>",
            "| h |\n| --- |\n| [x \\<img title=' <div>' onerror=alert(1) src=x>](/y) |",
            id="link-text-in-a-cell",
        ),
        pytest.param(
            "<h2>{}</h2>",
            "<img title='\n<div>",
            "## x \\<img title=' <div>' onerror=alert(1) src=x>",
            id="block-tag-in-a-heading",
        ),
        pytest.param(
            "<p><a href='/y'>{}</a></p>",
            "<img title='\n<div>",
            "[x \\<img title=' <div>' onerror=alert(1) src=x>](/y)",
            id="block-tag-in-link-text",
        ),
    ],
)
def test_converter_result_lines_in_a_cell_open_no_html_block(html: str, result: str, expected: str) -> None:
    page = parse(html.format("x <u>a</u>' onerror=alert(1) src=x&gt;"))
    markdown = page.to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)).select("[onerror]")


_IMG: Final[str] = "<img src=x onerror=alert(1)>"
_SPAN_IMG: Final[str] = "<code>&lt;img src=x onerror=alert(1)&gt;</code>"
_BARE_SPAN_IMG: Final[str] = "&#60;img&#32;src&#61;x&#32;onerror&#61;alert&#40;1&#41;&#62;"
_CODED_SPAN_IMG: Final[str] = f"<code>{_BARE_SPAN_IMG}</code>"
_SETEXT: Final[Markdown.Headings] = Markdown.Headings(style="setext")
_INDENTED_IMAGE: Final[str] = "![x\n    cy](/i)"


@pytest.mark.parametrize(
    ("html", "options", "expected", "container", "text"),
    [
        pytest.param(
            "<h1>a <u>u</u> z</h1>",
            Markdown(converters={"u": lambda _element, _text: "b\n\nc"}),
            "# a b  c z",
            "h1",
            "a b  c z",
            id="atx-blank-line",
        ),
        pytest.param(
            "<h1>a <u>u</u> z</h1>",
            Markdown(converters={"u": lambda _element, _text: "b\n# c"}),
            "# a b # c z",
            "h1",
            "a b # c z",
            id="atx-heading",
        ),
        pytest.param(
            "<h1>a <u>u</u> z</h1>",
            Markdown(converters={"u": lambda _element, _text: "b\n- c"}),
            "# a b - c z",
            "h1",
            "a b - c z",
            id="atx-item",
        ),
        pytest.param(
            "<h1>a <u>u</u> z</h1>",
            Markdown(converters={"u": lambda _element, _text: f"b\n```\n{_IMG}\n```"}),
            f"# a b ``` {_IMG} ``` z",
            "h1",
            f"a b {_IMG} z",
            id="atx-fence",
        ),
        pytest.param(
            "<h1>a <u>u</u> z</h1>",
            Markdown(converters={"u": lambda _element, _text: f"b\n    {_IMG}"}),
            "# a b     \\<img src\\=x onerror\\=alert\\(1\\)\\> z",
            "h1",
            f"a b     {_IMG} z",
            id="atx-indented-code",
        ),
        pytest.param(
            "<h1>a <u>u</u> z</h1>",
            Markdown(converters={"u": lambda _element, _text: f"b\n<!-- {_IMG} -->"}),
            "# a b \\<\\!\\-\\- \\<img src\\=x onerror\\=alert\\(1\\)\\> \\-\\-\\> z",
            "h1",
            f"a b <!-- {_IMG} --> z",
            id="atx-comment",
        ),
        pytest.param(
            "<h1>a <u>u</u> z</h1>",
            Markdown(converters={"u": lambda _element, _text: "b\n`c\nd` e"}),
            "# a b `c d` e z",
            "h1",
            "a b c d e z",
            id="atx-code-span",
        ),
        pytest.param(
            "<h1>a <u>u</u> z</h1>",
            Markdown(converters={"u": lambda _element, _text: "b\n\nc"}, headings=_SETEXT),
            "a b  c z\n========",
            "h1",
            "a b  c z",
            id="setext-blank",
        ),
        pytest.param(
            "<h1>a <u>u</u> z</h1>",
            Markdown(converters={"u": lambda _element, _text: "b\n==="}, headings=_SETEXT),
            "a b === z\n=========",
            "h1",
            "a b === z",
            id="setext-rule",
        ),
        pytest.param(
            "<h2>a <div>u</div> z</h2>",
            Markdown(converters={"div": lambda _element, _text: "b"}),
            "## a b z",
            "h2",
            "a b z",
            id="atx-block-tag",
        ),
        pytest.param(
            "<h2>a <div>u</div> z</h2>",
            Markdown(converters={"div": lambda _element, _text: "```"}),
            "## a \\`\\`\\` z",
            "h2",
            "a ``` z",
            id="atx-block-fence",
        ),
        pytest.param(
            "<h2>a <div>u</div> z</h2>",
            Markdown(converters={"div": lambda _element, _text: "b\n\nc"}, headings=_SETEXT),
            "a b  c z\n--------",
            "h2",
            "a b  c z",
            id="setext-block-tag",
        ),
        pytest.param(
            "<p><a href='/u'>a <u>u</u> z</a></p>",
            Markdown(converters={"u": lambda _element, _text: "b\n\nc"}),
            "[a b  c z](/u)",
            "a",
            "a b  c z",
            id="link",
        ),
        pytest.param(
            "<p><a href='/u'>a <u>u</u> z</a></p>",
            Markdown(converters={"u": lambda _element, _text: "b\n> c"}),
            "[a b > c z](/u)",
            "a",
            "a b > c z",
            id="link-quote",
        ),
        pytest.param(
            "<p><a href='/u'>a <u>u</u> z</a></p>",
            Markdown(converters={"u": lambda _element, _text: f"b\n```\n{_IMG}\n```"}),
            f"[a b ``` {_IMG} ``` z](/u)",
            "a",
            f"a b {_IMG} z",
            id="link-fence",
        ),
        pytest.param(
            "<p><a href='/u'>a<br><u>u</u># b</a></p>",
            Markdown(converters={"u": lambda _element, _text: "\n"}),
            "[a  \n \\# b](/u)",
            "a",
            "a\n# b",
            id="link-line-after-break",
        ),
        pytest.param(
            "<section><a href='/u'>a <div>u</div> z</a></section>",
            Markdown(converters={"div": lambda _element, _text: "1. b"}),
            "[a 1. b z](/u)",
            "a",
            "a 1. b z",
            id="link-block-tag",
        ),
        pytest.param(
            "<h3><a href='/u'>a <u>u</u> z</a></h3>",
            Markdown(converters={"u": lambda _element, _text: "b\n\nc"}),
            "### [a b  c z](/u)",
            "h3 a",
            "a b  c z",
            id="link-in-heading",
        ),
        pytest.param(
            f"<p><a href='/u'><b>x<br>y {_SPAN_IMG}</b></a></p>",
            Markdown(converters={"b": lambda _element, text: f"`{text}"}),
            f"[`x  \ny {_CODED_SPAN_IMG}](/u)",
            "a",
            f"`x\ny {_IMG}",
            id="link-break-before-span",
        ),
        pytest.param(
            f"<p><a href='/u'><b>x<br>y {_SPAN_IMG}</b></a></p>",
            Markdown(converters={"b": lambda _element, text: f"{text}`"}),
            f"[x  \ny {_CODED_SPAN_IMG}`](/u)",
            "a",
            f"x\ny {_IMG}`",
            id="link-break-tick-after",
        ),
        pytest.param(
            f"<p><a href='/u'><b>{_SPAN_IMG} x<br>y</b></a></p>",
            Markdown(converters={"b": lambda _element, text: f"`{text}"}),
            f"[`{_CODED_SPAN_IMG} x  \ny](/u)",
            "a",
            f"`{_IMG} x\ny",
            id="link-break-after-span",
        ),
        pytest.param(
            f"<p><a href='/u'><b>x<br>y <i>{_SPAN_IMG}</i></b></a></p>",
            Markdown(converters={"b": lambda _element, text: f"`{text}", "i": lambda _element, text: text}),
            f"[`x  \ny {_CODED_SPAN_IMG}](/u)",
            "a",
            f"`x\ny {_IMG}",
            id="link-break-span-in-a-result",
        ),
        pytest.param(
            "<p><a href='/u'><b>x<br>y</b></a></p>",
            Markdown(converters={"b": lambda _element, text: f"q\n{text}\n{text}"}),
            "[q x  \ny x  \ny](/u)",
            "a",
            "q x\ny x\ny",
            id="link-break-twice",
        ),
        pytest.param(
            "<p><a href='/u'><b>x<br>y</b></a></p>",
            Markdown(converters={"b": lambda _element, text: text.upper()}),
            "[X   Y](/u)",
            "a",
            "X   Y",
            id="link-break-rewritten",
        ),
        pytest.param(
            "<h1>a <img src=/i alt=x> z</h1>",
            Markdown(converters={"img": lambda _element, _text: _INDENTED_IMAGE}, headings=_SETEXT),
            "a ![x     cy](/i) z\n===================",
            "h1 img",
            "",
            id="setext-indented-image",
        ),
        pytest.param(
            "<p><a href='/u'>a <img src=/i alt=x> z</a></p>",
            Markdown(converters={"img": lambda _element, _text: _INDENTED_IMAGE}),
            "[a ![x     cy](/i) z](/u)",
            "a img",
            "",
            id="link-indented-image",
        ),
        pytest.param(
            "<p><a href='/u'>a <u>u</u> z</a></p>",
            Markdown(converters={"u": lambda _element, _text: "b\n    c\n    d"}),
            "[a b     c     d z](/u)",
            "a",
            "a b     c     d z",
            id="link-indented-lines",
        ),
        *[
            pytest.param(
                "<p><a href='/u'>a <u>u</u> z</a></p>",
                Markdown(converters={"u": lambda _element, _text, line=line: f"b\n{line}\n    {_IMG}"}),
                f"[a b {line}     \\<img src\\=x onerror\\=alert\\(1\\)\\> z](/u)",
                "a",
                f"a b {line}     {_IMG} z",
                id=f"link-indented-after-{name}",
            )
            for name, line in (
                ("heading", "# c"),
                ("heading-after-tab", "#\tc"),
                ("rule", "***"),
                ("rule-of-spaced-underscores", "_ _\t_"),
                ("lt", "<3"),
                ("table-row", "c | d"),
            )
        ],
        pytest.param(
            "<p><a href='/u'>a <u>u</u> z</a></p>",
            Markdown(converters={"u": lambda _element, _text: f"b\n>     {_IMG}"}),
            "[a b \\>     \\<img src\\=x onerror\\=alert\\(1\\)\\> z](/u)",
            "a",
            f"a b >     {_IMG} z",
            id="link-indented-in-quote",
        ),
    ],
)
def test_converter_result_lines_stay_in_a_heading_or_link_text(
    html: str, options: Markdown, expected: str, container: str, text: str
) -> None:
    # link text and a heading hold one line, so a converter's own line endings become the spaces a block there turns
    # into, while the hard breaks in the text it was handed stay
    markdown = parse(html).to_markdown(options)
    assert markdown == expected
    rendered = parse(MarkdownIt("commonmark", {"html": True}).render(f"{markdown}\n\nafter"))
    assert [element.text for element in rendered.select(container)] == [text]
    assert rendered.select("p")[-1].text == "after"
    assert not rendered.select("[onerror]")


@pytest.mark.parametrize(
    ("tag", "result", "expected"),
    [
        pytest.param("u", "b\n1234567890. ```", "# a b 1234567890. ```", id="ten-digits"),
        pytest.param("u", "b\n12", "# a b 12", id="digits-alone"),
        pytest.param("u", "b\n1) ```", "# a b 1\\) \\`\\`\\`", id="fence-in-item"),
        pytest.param("u", "b\n1.x ```", "# a b 1.x ```", id="digits-then-text"),
        pytest.param("u", "b\n1.\t~~~ c", "# a b 1\\.\t\\~\\~\\~ c", id="tilde-fence-after-tab"),
        pytest.param("u", "b\n-", "# a b -", id="dash-alone"),
        pytest.param("u", "b\n-\t> <!-- c", "# a b \\-\t\\> \\<\\!\\-\\- c", id="comment-in-quote-in-item"),
        pytest.param("u", "b\n`", "# a b `", id="one-backtick"),
        pytest.param("u", "b\nabc", "# a b abc", id="letters"),
        pytest.param("u", "b\n~~a", "# a b ~~a", id="two-tildes"),
        pytest.param("u", "b\n~a~", "# a b ~a~", id="split-tildes"),
        pytest.param("u", "b\n``", "# a b ``", id="two-backticks"),
        pytest.param("u", "b\n``a", "# a b ``a", id="unclosed-backticks"),
        pytest.param("u", "b\n``a``", "# a b ``a``", id="code-span"),
        pytest.param("u", "b\n#c\n    d", "# a b #c     d", id="indented-after-hash-text"),
        pytest.param("u", "b\n####### c\n    d", "# a b ####### c     d", id="indented-after-seven-hashes"),
        pytest.param("u", "b\n-c\n    d", "# a b -c     d", id="indented-after-dash-text"),
        pytest.param("u", f"b\n{'c' * 300}", f"# a b {'c' * 300}", id="long-lines"),
        pytest.param("div", "c" * 300, f"# a {'c' * 300}", id="long-block-line"),
    ],
)
def test_converter_result_in_a_heading_shows_as_written(tag: str, result: str, expected: str) -> None:
    # a line that a reader would take for code, or hide, keeps its punctuation as text; any other line is Markdown
    page = parse(f"<h1>a <{tag}>u</{tag}></h1>")
    markdown = page.to_markdown(Markdown(converters={tag: lambda _element, _text: result}))
    assert markdown == expected
    rendered = parse(MarkdownIt("commonmark").render(markdown))
    assert [element.tag for element in rendered.select("body *")] in (["h1"], ["h1", "code"])


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param("<h1>{}</h1>", "<img title='", "# \\<img title=' z' onerror=alert(1)>", id="heading"),
        pytest.param("<h1><s>{}</s></h1>", "<img title='", "# \\<img title=' z' onerror=alert(1)>", id="in-a-result"),
        pytest.param(
            "<h1><s>{}</s></h1>",
            "```\n<img title='",
            "# \\`\\`\\` \\<img title\\=\\' z' onerror=alert(1)>",
            id="fence-in-a-result",
        ),
    ],
)
def test_converter_result_opening_an_atx_heading_text_opens_no_block(html: str, result: str, expected: str) -> None:
    page = parse(html.format("<u>u</u> z' onerror=alert(1)&gt;"))
    converters: dict[str, Converter] = {"s": lambda _element, text: text, "u": lambda _element, _text: result}
    markdown = page.to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("[onerror]")


@pytest.mark.parametrize(
    "piece",
    [
        pytest.param("<a title='\n# ", id="headings"),
        pytest.param("<a b='\n> - ", id="containers"),
        pytest.param("```\n<a b='\n", id="fences"),
        pytest.param("<div>\n<a b='\n\n", id="html-blocks"),
        pytest.param("|-|\n<a b='`\n", id="table-rows"),
        pytest.param("<!--\n<a b='\n", id="comments"),
    ],
)
def test_converter_result_lines_are_read_in_linear_steps(piece: str, work_steps: WorkSteps) -> None:
    options = Markdown(converters={"u": lambda _element, text: piece * text.count("a")})
    work_steps.assert_linear(
        lambda n: partial(parse(f"<p><u>{'a' * n}</u>&lt;i&gt;</p>").to_markdown, options), (500, 2000)
    )


_CODE_AFTER_RESULT: Final[str] = "<p><u>a</u></p><pre>&lt;i&gt;</pre>"
_CODE_AFTER_RESULT_IN_ITEM: Final[str] = "<ul><li><p><u>a</u></p><pre>&lt;i&gt;</pre></li></ul>"
_CODE_TWICE_AFTER_RESULT: Final[str] = "<p><u>a</u></p><pre>a</pre><pre>&lt;i&gt;</pre>"
_CODE_WITH_LANGUAGE_AFTER_RESULT: Final[str] = '<p><u>a</u></p><pre><code class="language-py">&lt;i&gt;</code></pre>'
_CODE_AFTER_RESULT_IN_QUOTE: Final[str] = "<blockquote><p><u>a</u></p><pre>&lt;i&gt;</pre></blockquote>"
_CODE_AFTER_RESULT_IN_NESTED_ITEM: Final[str] = (
    "<ul><li><ul><li><p><u>a</u></p><pre>&lt;i&gt;</pre></li></ul></li></ul>"
)
_CODE_AFTER_ITEM_IN_QUOTE: Final[str] = "<blockquote><ul><li><u>a</u></li></ul><pre>&lt;i&gt;</pre></blockquote>"
_CODE_AFTER_RESULT_IN_QUOTE_IN_ITEM: Final[str] = (
    "<ul><li><blockquote><p><u>a</u></p></blockquote><pre>&lt;i&gt;</pre></li></ul>"
)


@pytest.mark.parametrize(
    ("html", "result", "options", "expected"),
    [
        pytest.param(_CODE_AFTER_RESULT, "```", Markdown(), "```\n```\n\n```\n<i>\n```", id="fence"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "x\n```",
            Markdown(),
            "x\n```\n```\n\n```\n<i>\n```",
            id="fence-after-text",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n```",
            Markdown(),
            "```\n```\n\n```\n<i>\n```",
            id="fence-on-a-line",
        ),
        pytest.param(_CODE_AFTER_RESULT, "```a", Markdown(), "```a\n```\n\n```\n<i>\n```", id="fence-info"),
        pytest.param(_CODE_AFTER_RESULT, "~~~", Markdown(), "~~~\n~~~\n\n```\n<i>\n```", id="tilde-fence"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "`````",
            Markdown(),
            "`````\n`````\n\n```\n<i>\n```",
            id="long-fence",
        ),
        pytest.param(_CODE_AFTER_RESULT, "```\nx\n```", Markdown(), "```\nx\n```\n\n```\n<i>\n```", id="fence-closed"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "```\n    ```",
            Markdown(),
            "```\n    ```\n```\n\n```\n<i>\n```",
            id="indented-closer",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "```\n ```` x",
            Markdown(),
            "```\n ```` x\n```\n\n```\n<i>\n```",
            id="closer-with-text",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "```",
            Markdown(code=Markdown.Code(mark=True)),
            "```\n```\n\n[code]\n```\n<i>\n```\n[/code]",
            id="fence-with-marks",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "```",
            Markdown(code=Markdown.Code(language="py")),
            "```\n```\n\n```py\n<i>\n```",
            id="fence-with-language",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "```",
            Markdown(document=Markdown.Document(block_spacing="single")),
            "```\n```\n```\n<i>\n```",
            id="fence-single-spacing",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "```",
            Markdown(code=Markdown.Code(block_style="indented")),
            "```\n```\n\n    <i>",
            id="fence-indented-style",
        ),
        pytest.param(
            _CODE_TWICE_AFTER_RESULT,
            "```",
            Markdown(),
            "```\n```\n\n```\na\n```\n\n```\n<i>\n```",
            id="fence-before-two-blocks",
        ),
        pytest.param(_CODE_AFTER_RESULT, "\n<div>\nx`", Markdown(), "<div>\nx`\n\n```\n<i>\n```", id="html-block"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n<div>`",
            Markdown(document=Markdown.Document(block_spacing="single")),
            "<div>`\n\n```\n<i>\n```",
            id="html-block-single-spacing",
        ),
        pytest.param(_CODE_AFTER_RESULT, "\n<!--\nx -->`", Markdown(), "<!--\nx -->`\n\n```\n<i>\n```", id="comment"),
        pytest.param(
            _CODE_AFTER_RESULT, "\n<!-- x -->`", Markdown(), "<!-- x -->`\n\n```\n<i>\n```", id="comment-on-a-line"
        ),
        pytest.param(_CODE_AFTER_RESULT, "\n<x-a>\n`", Markdown(), "<x-a>\n`\n\n```\n<i>\n```", id="lone-tag"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n<x-a>\u000b\n`",
            Markdown(),
            "<x-a>\u000b\n`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="lone-tag-vertical-tab",
        ),
        pytest.param(
            _CODE_AFTER_RESULT, "x\n<x-a>\n`", Markdown(), "x\n<x-a>\n`\n\n```\n<i>\n```", id="tag-in-paragraph"
        ),
        pytest.param(_CODE_AFTER_RESULT, "\n> ```", Markdown(), "> ```\n\n```\n<i>\n```", id="quote"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- \n\n```",
            Markdown(),
            "- \n\n```\n```\n\n```\n<i>\n```",
            id="empty-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT, "\n- x\n\n  ```", Markdown(), "- x\n\n  ```\n\n```\n<i>\n```", id="fence-in-item"
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\ny\n```",
            Markdown(),
            "- x\ny\n```\n```\n\n```\n<i>\n```",
            id="lazy-line",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\ny\n<x-a>`",
            Markdown(),
            "- x\ny\n<x-a>`\n\n```\n<i>\n```",
            id="tag-after-lazy-line",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\n<x-a>\n`",
            Markdown(),
            "- x\n<x-a>\n`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="tag-after-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT, "\n- x\n---\n`", Markdown(), "- x\n---\n`\n\n```\n<i>\n```", id="underline-after-item"
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\n# h\n```",
            Markdown(),
            "- x\n# h\n```\n```\n\n```\n<i>\n```",
            id="heading-after-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\ny\nz\n```",
            Markdown(),
            "- x\ny\nz\n```\n```\n\n```\n<i>\n```",
            id="lazy-lines",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n|a|\n|-|\n    x`",
            Markdown(),
            "|a|\n|-|\n    x`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="table-indented-row",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n|a|\n|-|\n- x`",
            Markdown(),
            "|a|\n|-|\n- x`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="table-item-row",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n|a|\n---\n`",
            Markdown(),
            "|a|\n---\n`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="table-or-heading",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\na\n---\n```",
            Markdown(),
            "a\n---\n```\n```\n\n```\n<i>\n```",
            id="setext-heading",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\na\n- - -\n```",
            Markdown(),
            "a\n- - -\n```\n```\n\n```\n<i>\n```",
            id="thematic-break",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n***\n```",
            Markdown(),
            "***\n```\n```\n\n```\n<i>\n```",
            id="rule",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n## h\n```",
            Markdown(),
            "## h\n```\n```\n\n```\n<i>\n```",
            id="heading",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n####### h\n```",
            Markdown(),
            "####### h\n```\n```\n\n```\n<i>\n```",
            id="seven-hashes",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "x\n2. y\n```",
            Markdown(),
            "x\n2. y\n```\n```\n\n```\n<i>\n```",
            id="item-from-two",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "x\n01. y\n```",
            Markdown(),
            "x\n01. y\n```\n```\n\n```\n<i>\n```",
            id="item-from-zero-one",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "x\n1. y\n```",
            Markdown(),
            "x\n1. y\n```\n```\n\n```\n<i>\n```",
            id="item-from-one",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "x\n-\n```",
            Markdown(),
            "x\n-\n```\n```\n\n```\n<i>\n```",
            id="empty-item-after-text",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n-\tx`",
            Markdown(),
            "-\tx`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="tab-after-marker",
        ),
        pytest.param(_CODE_AFTER_RESULT, "\n-      x`", Markdown(), "-      x`\n\n```\n<i>\n```", id="wide-marker"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n1)  x\n    ```",
            Markdown(),
            "1)  x\n    ```\n\n```\n<i>\n```",
            id="fence-in-ordered-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n1234567890. x\n```",
            Markdown(),
            "1234567890. x\n```\n```\n\n```\n<i>\n```",
            id="ten-digits",
        ),
        pytest.param(_CODE_AFTER_RESULT, "\n    ```", Markdown(), "    ```\n\n```\n<i>\n```", id="indented-line"),
        pytest.param(_CODE_AFTER_RESULT, "\n\t```", Markdown(), "\t```\n\n```\n<i>\n```", id="tab-line"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\né\n```",
            Markdown(),
            "é\n```\n```\n\n```\n<i>\n```",
            id="non-ascii-line",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- ![a](",
            Markdown(code=Markdown.Code(block_style="indented")),
            "- ![a](\n\n```\n<i>\n```",
            id="item-before-indented-code",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x",
            Markdown(code=Markdown.Code(block_style="indented")),
            "- x\n\n```\n<i>\n```",
            id="item-text-before-indented-code",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n> x",
            Markdown(code=Markdown.Code(block_style="indented")),
            "> x\n\n    <i>",
            id="quote-before-indented-code",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n1. ",
            Markdown(code=Markdown.Code(block_style="indented")),
            "1. \n\n    <i>",
            id="empty-item-before-indented-code",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_ITEM,
            "```",
            Markdown(),
            "- ```\n  ```\n  ```\n  <i>\n  ```",
            id="fence-in-a-list",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_ITEM,
            "\n```",
            Markdown(),
            "- \n  ```\n  ```\n  ```\n  <i>\n  ```",
            id="fence-on-a-line-in-a-list",
        ),
        pytest.param(
            _CODE_WITH_LANGUAGE_AFTER_RESULT,
            "\n- x\ny\n  ```",
            Markdown(),
            '- x\ny\n  ```\n\n<pre><code class="language-py">&#60;i&#62;</code></pre>',
            id="raw-with-language",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\ny\n  ```",
            Markdown(code=Markdown.Code(language="py")),
            '- x\ny\n  ```\n\n<pre><code class="language-py">&#60;i&#62;</code></pre>',
            id="raw-with-default-language",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\ny\n  ```",
            Markdown(code=Markdown.Code(mark=True)),
            "- x\ny\n  ```\n\n[code]\n<pre><code>&#60;i&#62;</code></pre>\n[/code]",
            id="raw-with-marks",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_QUOTE,
            "```",
            Markdown(),
            "> ```\n>\n> ```\n> ```\n> <i>\n> ```",
            id="fence-in-a-quote",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_QUOTE,
            "\n```",
            Markdown(),
            "> \n> ```\n>\n> ```\n> ```\n> <i>\n> ```",
            id="fence-on-a-line-in-a-quote",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_QUOTE_IN_ITEM,
            "```",
            Markdown(),
            "- \n  > ```\n  ```\n  <i>\n  ```",
            id="fence-in-a-quote-in-a-list",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n<div>\nx`",
            Markdown(document=Markdown.Document(block_spacing="single")),
            "<div>\nx`\n\n```\n<i>\n```",
            id="html-block-open",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n<div>\nx`",
            Markdown(code=Markdown.Code(block_style="indented"), document=Markdown.Document(block_spacing="single")),
            "<div>\nx`\n\n    <i>",
            id="html-block-open-indented",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n-\tx`",
            Markdown(code=Markdown.Code(block_style="indented")),
            "-\tx`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="lost-indented",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "- ![a](",
            Markdown(code=Markdown.Code(block_style="indented")),
            "- ![a](\n\n```\n<i>\n```",
            id="item-starting-the-result",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\ny\né\n```",
            Markdown(),
            "- x\ny\né\n```\n```\n\n```\n<i>\n```",
            id="non-ascii-lazy-line",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_ITEM,
            "```\n```",
            Markdown(),
            "- ```\n  ```\n  ```\n  <i>\n  ```",
            id="fence-closed-in-a-list",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_ITEM,
            "```\n    ```",
            Markdown(),
            "- ```\n      ```\n  ```\n  ```\n  <i>\n  ```",
            id="indented-closer-in-a-list",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n>\t```",
            Markdown(),
            ">\t```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="tab-after-quote-marker",
        ),
        pytest.param(_CODE_AFTER_RESULT, "\n>```", Markdown(), ">```\n\n```\n<i>\n```", id="quote-without-space"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n|a|\n|:-|\n```",
            Markdown(),
            "|a|\n|:-|\n```\n```\n\n```\n<i>\n```",
            id="table-delimiter-row",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n|a|\n|-|\n===\n`",
            Markdown(),
            "|a|\n|-|\n===\n`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="table-underline",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n|a|\n|-|\nb|c\n```",
            Markdown(),
            "|a|\n|-|\nb|c\n```\n```\n\n```\n<i>\n```",
            id="table-row",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n___\n```",
            Markdown(),
            "___\n```\n```\n\n```\n<i>\n```",
            id="underscore-rule",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n-\t-\t-\n```",
            Markdown(),
            "-\t-\t-\n```\n```\n\n```\n<i>\n```",
            id="tab-rule",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n--x\n```",
            Markdown(),
            "--x\n```\n```\n\n```\n<i>\n```",
            id="dashes-then-text",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\na\n==\n```",
            Markdown(),
            "a\n==\n```\n```\n\n```\n<i>\n```",
            id="equals-underline",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n==\n```",
            Markdown(),
            "==\n```\n```\n\n```\n<i>\n```",
            id="equals-alone",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\na\n--\n```",
            Markdown(),
            "a\n--\n```\n```\n\n```\n<i>\n```",
            id="two-dashes",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n##\n```",
            Markdown(),
            "##\n```\n```\n\n```\n<i>\n```",
            id="empty-heading",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n#\th\n```",
            Markdown(),
            "#\th\n```\n```\n\n```\n<i>\n```",
            id="heading-after-a-tab",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n#x\n```",
            Markdown(),
            "#x\n```\n```\n\n```\n<i>\n```",
            id="hash-then-text",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n12\n```",
            Markdown(),
            "12\n```\n```\n\n```\n<i>\n```",
            id="digits",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n1x\n```",
            Markdown(),
            "1x\n```\n```\n\n```\n<i>\n```",
            id="digit-then-text",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "x\n10. y\n```",
            Markdown(),
            "x\n10. y\n```\n```\n\n```\n<i>\n```",
            id="item-from-ten",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n+ x\n```",
            Markdown(),
            "+ x\n```\n```\n\n```\n<i>\n```",
            id="plus-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n-x\n```",
            Markdown(),
            "-x\n```\n```\n\n```\n<i>\n```",
            id="dash-then-text",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n1.\n```",
            Markdown(),
            "1.\n```\n```\n\n```\n<i>\n```",
            id="empty-ordered-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT, "\n<x-a> \t\n`", Markdown(), "<x-a> \t\n`\n\n```\n<i>\n```", id="lone-tag-spaces"
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\n<div>\n`",
            Markdown(),
            "- x\n<div>\n`\n\n```\n<i>\n```",
            id="html-block-after-item",
        ),
        pytest.param(_CODE_AFTER_RESULT, "\n- x\n- ```", Markdown(), "- x\n- ```\n\n```\n<i>\n```", id="next-item"),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\n\ny\n```",
            Markdown(),
            "- x\n\ny\n```\n```\n\n```\n<i>\n```",
            id="text-after-blank",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- ```\ny\n```",
            Markdown(),
            "- ```\ny\n```\n```\n\n```\n<i>\n```",
            id="line-after-fence-in-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "x\n- y\n```",
            Markdown(),
            "x\n- y\n```\n```\n\n```\n<i>\n```",
            id="bullet-after-text",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- \tx`",
            Markdown(),
            "- \tx`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="tab-after-marker-space",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\n--\n`",
            Markdown(),
            "- x\n--\n`\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="underline-in-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_NESTED_ITEM,
            "```",
            Markdown(),
            "- \n  - ```\n    ```\n    ```\n    <i>\n    ```",
            id="fence-in-a-nested-list",
        ),
        pytest.param(
            _CODE_AFTER_ITEM_IN_QUOTE,
            "\n  ```x",
            Markdown(),
            "> - \n>     ```x\n>\n> ```\n> <i>\n> ```",
            id="fence-in-a-list-in-a-quote",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "x\r```",
            Markdown(),
            "x\n```\n```\n\n```\n<i>\n```",
            id="fence-after-a-carriage-return",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\r```",
            Markdown(),
            "```\n```\n\n```\n<i>\n```",
            id="fence-after-a-leading-carriage-return",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "x\r\n```",
            Markdown(),
            "x\n```\n```\n\n```\n<i>\n```",
            id="fence-after-a-crlf",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "```\r",
            Markdown(),
            "```\n\n```\n\n```\n<i>\n```",
            id="fence-before-a-carriage-return",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_ITEM,
            "\r```",
            Markdown(),
            "- \n  ```\n  ```\n  ```\n  <i>\n  ```",
            id="fence-after-a-carriage-return-in-a-list",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\ny\n\n  z\n",
            Markdown(),
            "- x\ny\n\n  z\n\n\n```\n<i>\n```",
            id="item-text-past-a-lazy-line",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n- x\ny\n  ```",
            Markdown(),
            "- x\ny\n  ```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="fence-in-an-item-past-a-lazy-line",
        ),
        pytest.param(
            "<ul><li><ul><li><u>a</u></li></ul><pre>&lt;i&gt;</pre></li></ul>",
            "```",
            Markdown(),
            "- \n  - ```\n  ```\n  <i>\n  ```",
            id="fence-ending-with-its-nested-list",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "[a]: /u\n2. x\n   ```",
            Markdown(),
            "[a]: /u\n2. x\n   ```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="reference-definition-before-an-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n[a]: /u\n- \n  ```",
            Markdown(),
            "[a]: /u\n- \n  ```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="reference-definition-before-an-empty-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n[a]:\n/u\n2. x\n   ```",
            Markdown(),
            "[a]:\n/u\n2. x\n   ```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="reference-definition-over-two-lines",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n[`a`](/u)\n- ```",
            Markdown(),
            "[`a`](/u)\n- ```\n\n```\n<i>\n```",
            id="link-before-an-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            "\n[a]\n- ```",
            Markdown(),
            "[a]\n- ```\n\n```\n<i>\n```",
            id="shortcut-link-before-an-item",
        ),
    ],
)
def test_converter_result_left_open_keeps_the_code_after_it_code(
    html: str, result: str, options: Markdown, expected: str
) -> None:
    markdown = parse(html).to_markdown(replace(options, converters={"u": lambda _element, _text: result}))
    assert markdown == expected
    rendered = parse(MarkdownIt("commonmark", {"html": True}).render(markdown))
    assert not rendered.select("i")
    assert "<i>" in [code.text.strip() for code in rendered.select("pre code")]


@pytest.mark.parametrize(
    "result",
    [
        pytest.param("\n```", id="fence"),
        pytest.param("\nx\n===", id="setext-heading"),
        pytest.param("\n# h\nx", id="heading"),
        pytest.param("\n- a\nb", id="list-item"),
        pytest.param("\n> a\n```", id="quote"),
        pytest.param("\n<div>\nx", id="html-block"),
        pytest.param("\n[a]: /u\n2. x\n   ```", id="reference-definition"),
        pytest.param("\n| a |\n| - |\n- x", id="table"),
        pytest.param("\n    x\n```", id="indented-code"),
        pytest.param("\n***\n```", id="thematic-break"),
        pytest.param("x\n", id="trailing-line-ending"),
    ],
)
@pytest.mark.parametrize(
    "options",
    [
        pytest.param(Markdown(), id="fenced"),
        pytest.param(Markdown(code=Markdown.Code(block_style="indented")), id="indented"),
    ],
)
@pytest.mark.parametrize("ending", [pytest.param("\r", id="cr"), pytest.param("\r\n", id="crlf")])
def test_converter_result_line_endings_read_as_newlines(result: str, options: Markdown, ending: str) -> None:
    def render(text: str) -> str:
        return parse(_CODE_AFTER_RESULT).to_markdown(replace(options, converters={"u": lambda _element, _text: text}))

    assert render(result.replace("\n", ending)) == render(result)


def test_converter_html_block_past_a_fence_a_result_closed_is_ended_before_the_text_after_it() -> None:
    converters = {"kbd": lambda _element, _text: " ```", "u": lambda _element, _text: "\n<!--\n  ```\n<pre>x"}
    markdown = parse("<p><kbd>k</kbd> <u>u</u></p><p>&lt;i&gt;</p>").to_markdown(Markdown(converters=converters))
    assert markdown == " ``` \n<!--\n  ```\n<pre>x\n-->\n</pre>\n\n\\<i>"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("i")


def test_converter_result_with_a_label_past_its_line_keeps_the_code_after_it_inert() -> None:
    converters = {"u": lambda _element, _text: "\n[a\\]b\n2. x\n   ```"}
    markdown = parse(_CODE_AFTER_RESULT).to_markdown(Markdown(converters=converters))
    assert markdown == "[a\\]b\n2. x\n   ```\n\n<pre><code>&#60;i&#62;</code></pre>"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("i")


@pytest.mark.parametrize(
    ("html", "results", "expected"),
    [
        pytest.param(
            _CODE_AFTER_RESULT, ["\n```x|\n---"], "```x|\n---\n\n<pre><code>&#60;i&#62;</code></pre>", id="fence"
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            ["\n~~~ a|b\n:-|-:"],
            "~~~ a|b\n:-|-:\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="tilde",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            ["\n```x|\n| --- | :-- |"],
            "```x|\n| --- | :-- |\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="spaced-delimiter",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            ["\n1. a|b\n   -|-\n   ```"],
            "1. a|b\n   -|-\n   ```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="ordered-item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            ["\n- a\\|\n  |--\n  ```"],
            "- a\\|\n  |--\n  ```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="item-escaped-pipe",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            ["\n> a|b\n-|-\n```"],
            "> a|b\n-|-\n```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="quote-lazy-delimiter",
        ),
        pytest.param(
            _CODE_AFTER_RESULT,
            ["\n```x|\ny"],
            "```x|\ny\n```\n\n```\n<i>\n```",
            id="no-delimiter",
        ),
        pytest.param(
            "<p><u>a</u><u>b</u></p><pre>&lt;i&gt;</pre>",
            ["\n```x", "|\n---"],
            "```x|\n---\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="split-header",
        ),
        pytest.param(
            "<p><u>a</u><u>b</u></p><pre>&lt;i&gt;</pre>",
            ["\n```x|\n-", "|-"],
            "```x|\n-|-\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="split-delimiter",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_ITEM,
            ["```x|\n---"],
            "- ```x|\n  ---\n  <pre><code>&#60;i&#62;</code></pre>",
            id="item",
        ),
        pytest.param(
            _CODE_AFTER_RESULT_IN_QUOTE,
            ["```x\\|y|\n---"],
            "> ```x\\|y|\n> ---\n>\n> <pre><code>&#60;i&#62;</code></pre>",
            id="quote-escaped-pipe",
        ),
    ],
)
def test_converter_result_read_as_a_table_keeps_the_code_after_it_code(
    html: str, results: list[str], expected: str
) -> None:
    pending = iter(results)
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: next(pending)}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)).select("i")


_CODE_AFTER_TWO_RESULTS: Final[str] = "<p><s>a</s><b>a</b></p><pre>&lt;i&gt;</pre>"


@pytest.mark.parametrize(
    ("html", "results", "expected"),
    [
        pytest.param(_CODE_AFTER_TWO_RESULTS, {"s": "\n  ", "b": "```"}, "  ```\n```\n\n```\n<i>\n```", id="spaces"),
        pytest.param(_CODE_AFTER_TWO_RESULTS, {"s": "\n ", "b": "```"}, " ```\n```\n\n```\n<i>\n```", id="space"),
        pytest.param(_CODE_AFTER_TWO_RESULTS, {"s": "\n  ", "b": "~~~"}, "  ~~~\n~~~\n\n```\n<i>\n```", id="tilde"),
        pytest.param(
            _CODE_AFTER_TWO_RESULTS, {"s": "\n  ", "b": "```\n"}, "  ```\n\n```\n\n```\n<i>\n```", id="line-ending"
        ),
        pytest.param(
            "<p><s>a</s><i>a</i><b>a</b></p><pre>&lt;i&gt;</pre>",
            {"s": "\n  ", "i": "", "b": "```"},
            "  ```\n```\n\n```\n<i>\n```",
            id="empty-between",
        ),
        pytest.param(
            "<blockquote><p><s>a</s><b>a</b></p><pre>&lt;i&gt;</pre></blockquote>",
            {"s": "\n  ", "b": "```"},
            "> \n>   ```\n>\n> ```\n> ```\n> <i>\n> ```",
            id="quote",
        ),
        pytest.param(
            "<ul><li>y<s>a</s><b>a</b><pre>&lt;i&gt;</pre></li></ul>",
            {"s": "  \n  ", "b": "```"},
            "- y  \n    ```\n  ```\n  ```\n  <i>\n  ```",
            id="item-hard-break",
        ),
        pytest.param(
            "<p>x<s>a</s> <b>a</b></p><pre>&lt;i&gt;</pre>",
            {"s": "  \n  ", "b": "```"},
            "x  \n   ```\n```\n\n```\n<i>\n```",
            id="text-hard-break",
        ),
        pytest.param(
            "<p>x<br><s>a</s><b>a</b></p><pre>&lt;i&gt;</pre>",
            {"s": "  ", "b": "```"},
            "x  \n  ```\n```\n\n```\n<i>\n```",
            id="writer-hard-break",
        ),
        pytest.param(
            "<p>x<s>a</s><b>a</b></p><pre>&lt;i&gt;</pre>", {"s": " ", "b": "```"}, "x ```\n\n```\n<i>\n```", id="text"
        ),
        pytest.param(
            _CODE_AFTER_TWO_RESULTS, {"s": "\n  ", "b": "```a```"}, "  ```a```\n\n```\n<i>\n```", id="code-span"
        ),
        pytest.param(_CODE_AFTER_TWO_RESULTS, {"s": "\n  ", "b": "é```"}, "  é```\n\n```\n<i>\n```", id="letter"),
        pytest.param(
            _CODE_AFTER_TWO_RESULTS, {"s": "\n\u00a0", "b": "```"}, "\u00a0```\n\n```\n<i>\n```", id="no-break-space"
        ),
        pytest.param(
            _CODE_AFTER_TWO_RESULTS,
            {"s": f"\n{'- ' * 40}", "b": "```"},
            f"{'- ' * 40}```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="long-head",
        ),
    ],
)
def test_converter_fence_after_whitespace_results_keeps_the_code_after_it_code(
    html: str, results: dict[str, str], expected: str
) -> None:
    markdown = parse(html).to_markdown(Markdown(converters={tag: _constant(result) for tag, result in results.items()}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("i")


def _constant(result: str) -> Converter:
    return lambda _element, _text: result


_CODE_AFTER_THREE_RESULTS: Final[str] = "<p><s>a</s><b>a</b><i>a</i></p><pre>&lt;i&gt;</pre>"


@pytest.mark.parametrize(
    ("html", "results", "expected"),
    [
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "``", "b": "`", "i": ""}, "```\n```\n\n```\n<i>\n```", id="two-then-one"
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "`", "b": "``", "i": ""}, "```\n```\n\n```\n<i>\n```", id="one-then-two"
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "`", "b": "`", "i": "`"}, "```\n```\n\n```\n<i>\n```", id="three-ones"
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "~~", "b": "~", "i": ""}, "~~~\n~~~\n\n```\n<i>\n```", id="tilde"
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS,
            {"s": "\n``", "b": "`", "i": ""},
            "```\n```\n\n```\n<i>\n```",
            id="after-line-ending",
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS,
            {"s": "\n  ``", "b": "`", "i": ""},
            "  ```\n```\n\n```\n<i>\n```",
            id="indented",
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "``", "b": "`py", "i": ""}, "```py\n```\n\n```\n<i>\n```", id="info-string"
        ),
        pytest.param(
            "<blockquote><p><s>a</s><b>a</b></p><pre>&lt;i&gt;</pre></blockquote>",
            {"s": "``", "b": "`"},
            "> ```\n>\n> ```\n> ```\n> <i>\n> ```",
            id="quote",
        ),
        pytest.param(
            "<ul><li><s>a</s><b>a</b><pre>&lt;i&gt;</pre></li></ul>",
            {"s": "``", "b": "`"},
            "- ```\n  ```\n  ```\n  <i>\n  ```",
            id="item",
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS,
            {"s": "`", "b": "```", "i": ""},
            "````\n````\n\n```\n<i>\n```",
            id="one-then-three",
        ),
        pytest.param(_CODE_AFTER_THREE_RESULTS, {"s": "`", "b": "`", "i": ""}, "``\n\n```\n<i>\n```", id="two-only"),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "`", "b": "`x", "i": ""}, "``x\n\n```\n<i>\n```", id="two-then-text"
        ),
        pytest.param(_CODE_AFTER_THREE_RESULTS, {"s": "~~", "b": "`", "i": ""}, "~~`\n\n```\n<i>\n```", id="mixed"),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "`` ", "b": "`", "i": ""}, "`` `\n\n```\n<i>\n```", id="space-between"
        ),
        pytest.param(
            "<p>x<s>a</s><b>a</b></p><pre>&lt;i&gt;</pre>", {"s": "``", "b": "`"}, "x```\n\n```\n<i>\n```", id="text"
        ),
        pytest.param("<p>``<b>a</b></p><pre>&lt;i&gt;</pre>", {"b": "`"}, "\\`\\``\n\n```\n<i>\n```", id="writer-run"),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS,
            {"s": f"\n{'- ' * 40}``", "b": "`", "i": ""},
            f"{'- ' * 40}```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="long-head",
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS,
            {"s": f"\n{'`' * 70}", "b": "`", "i": ""},
            f"{'`' * 71}\n{'`' * 71}\n\n```\n<i>\n```",
            id="long-run",
        ),
    ],
)
def test_converter_fence_run_split_across_results_keeps_the_code_after_it_code(
    html: str, results: dict[str, str], expected: str
) -> None:
    markdown = parse(html).to_markdown(Markdown(converters={tag: _constant(result) for tag, result in results.items()}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("i")


@pytest.mark.parametrize(
    ("html", "results", "expected"),
    [
        pytest.param(_CODE_AFTER_THREE_RESULTS, {"s": "\n1", "b": ". x", "i": ""}, "1. x\n\n```\n<i>\n```", id="dot"),
        pytest.param(_CODE_AFTER_THREE_RESULTS, {"s": "\n1", "b": ") x", "i": ""}, "1) x\n\n```\n<i>\n```", id="paren"),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "\n12", "b": ". x", "i": ""}, "12. x\n\n```\n<i>\n```", id="two-digits"
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "\n", "b": "1", "i": ". x"}, "1. x\n\n```\n<i>\n```", id="digit-alone"
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "\n1", "b": "", "i": ". x"}, "1. x\n\n```\n<i>\n```", id="empty-between"
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "1", "b": ". x", "i": ""}, "1. x\n\n```\n<i>\n```", id="paragraph-start"
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "z\n1", "b": ". x", "i": ""}, "z\n1. x\n\n```\n<i>\n```", id="interrupts"
        ),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS, {"s": "\n1", "b": ".     x", "i": ""}, "1.     x\n\n```\n<i>\n```", id="wide"
        ),
        pytest.param(_CODE_AFTER_THREE_RESULTS, {"s": "\n1", "b": ".\tx", "i": ""}, "1.\tx\n\n```\n<i>\n```", id="tab"),
        pytest.param(_CODE_AFTER_THREE_RESULTS, {"s": "\n1", "b": ".", "i": "\n"}, "1.\n\n\n    <i>", id="dot-alone"),
        pytest.param(_CODE_AFTER_THREE_RESULTS, {"s": "\n1", "b": ".\n", "i": ""}, "1.\n\n\n    <i>", id="line-ending"),
        pytest.param(_CODE_AFTER_THREE_RESULTS, {"s": "\n1", "b": ".5", "i": ""}, "1.5\n\n    <i>", id="no-space"),
        pytest.param(
            _CODE_AFTER_THREE_RESULTS,
            {"s": "\n1234567890", "b": ". x", "i": ""},
            "1234567890. x\n\n    <i>",
            id="ten-digits",
        ),
        pytest.param(
            "<blockquote><p><s>a</s><b>a</b></p><pre>&lt;i&gt;</pre></blockquote>",
            {"s": "\n1", "b": ". x"},
            "> \n> 1. x\n>\n> ```\n> <i>\n> ```",
            id="quote",
        ),
        pytest.param(
            "<ul><li><s>a</s><b>a</b><pre>&lt;i&gt;</pre></li></ul>",
            {"s": "\n1", "b": ". x"},
            "- \n  1. x\n\n  ```\n  <i>\n  ```",
            id="item",
        ),
        pytest.param("<p>1<b>a</b></p><pre>&lt;i&gt;</pre>", {"b": ". x"}, "1. x\n\n```\n<i>\n```", id="writer-digit"),
        pytest.param("<p><s>a</s>. x</p><pre>&lt;i&gt;</pre>", {"s": "\n1"}, "1\\. x\n\n    <i>", id="writer-dot"),
        pytest.param("<p><s>a</s>) x</p><pre>&lt;i&gt;</pre>", {"s": "\n1"}, "1\\) x\n\n    <i>", id="writer-paren"),
        pytest.param(
            "<p>x <s>a</s><b>a</b></p><pre>&lt;i&gt;</pre>",
            {"s": "1", "b": ". x"},
            "x 1. x\n\n    <i>",
            id="text-before",
        ),
    ],
)
def test_converter_ordered_marker_split_across_results_keeps_the_code_after_it_code(
    html: str, results: dict[str, str], expected: str
) -> None:
    converters = {tag: _constant(result) for tag, result in results.items()}
    markdown = parse(html).to_markdown(Markdown(converters=converters, code=Markdown.Code(block_style="indented")))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("i")


_CODE_AFTER_ONE_RESULT: Final[str] = "<p><u>a</u></p><pre>&lt;i&gt;</pre>"


@pytest.mark.parametrize(
    ("html", "results", "options", "expected"),
    [
        pytest.param(
            _CODE_AFTER_ONE_RESULT,
            {"u": "<div\fid=x>"},
            Markdown(),
            "<div\fid=x>\n\n```\n<i>\n```",
            id="form-feed-in-tag",
        ),
        pytest.param(
            _CODE_AFTER_ONE_RESULT,
            {"u": "> ```\n\t> a"},
            Markdown(),
            "> ```\n\t> a\n\n```\n<i>\n```",
            id="tab-before-quote",
        ),
        pytest.param(
            _CODE_AFTER_ONE_RESULT,
            {"u": "> ```\n    > a"},
            Markdown(),
            "> ```\n    > a\n\n```\n<i>\n```",
            id="indented-quote",
        ),
        pytest.param(
            _CODE_AFTER_ONE_RESULT,
            {"u": "> ```\n> \ta"},
            Markdown(),
            "> ```\n> \ta\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="tab-after-quote",
        ),
        pytest.param(
            _CODE_AFTER_ONE_RESULT,
            {"u": "> a\nb\n> c"},
            Markdown(code=Markdown.Code(block_style="indented")),
            "> a\nb\n> c\n\n    <i>",
            id="lazy-then-quoted",
        ),
        pytest.param(
            _CODE_AFTER_ONE_RESULT,
            {"u": "> a\n2. b"},
            Markdown(code=Markdown.Code(block_style="indented")),
            "> a\n2. b\n\n```\n<i>\n```",
            id="lazy-item",
        ),
        pytest.param(
            _CODE_AFTER_ONE_RESULT,
            {"u": "> > a\nb\n> c"},
            Markdown(code=Markdown.Code(block_style="indented")),
            "> > a\nb\n> c\n\n    <i>",
            id="lazy-twice",
        ),
        pytest.param(
            _CODE_AFTER_ONE_RESULT,
            {"u": "a|b\n-|-\n2. x"},
            Markdown(code=Markdown.Code(block_style="indented")),
            "a|b\n-|-\n2. x\n\n```\n<i>\n```",
            id="item-after-table",
        ),
        pytest.param(
            "<p><s>a</s><b>a</b></p><pre>&lt;i&gt;</pre>",
            {"s": f"\n{'- ' * 40}", "b": "```"},
            Markdown(code=Markdown.Code(language="a b")),
            f"{'- ' * 40}```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="raw-invalid-default-language",
        ),
        pytest.param(
            "<p><s>a</s><b>a</b></p><pre>a b</pre>",
            {"s": f"\n{'- ' * 40}", "b": "```"},
            Markdown(),
            f"{'- ' * 40}```\n\n<pre><code>a&#32;b</code></pre>",
            id="raw-space",
        ),
        pytest.param(
            "<p><u>a</u></p><ul><li><pre>&lt;i&gt;</pre></li></ul>",
            {"u": "```"},
            Markdown(),
            "```\n```\n\n- \n  ```\n  <i>\n  ```",
            id="item-opened-by-code",
        ),
        pytest.param(
            "<p><u>a</u></p><ul><li><pre>&lt;i&gt;</pre></li></ul>",
            {"u": "> a\n2. b"},
            Markdown(code=Markdown.Code(block_style="indented")),
            "> a\n2. b\n\n- \n  <pre><code>&#60;i&#62;</code></pre>",
            id="item-opened-by-code-after-lazy",
        ),
        pytest.param(
            "<ul><li><u>a</u><pre>&lt;i&gt;</pre></li></ul>",
            {"u": "\n1.   x"},
            Markdown(code=Markdown.Code(block_style="indented")),
            "- \n  1.   x\n\n  ```\n  <i>\n  ```",
            id="wide-item-before-code",
        ),
        pytest.param(
            "<ul><li><ul><li><u></u><pre>&lt;i&gt;</pre></li></ul></li></ul>",
            {"u": "\n  ```\n\t```"},
            Markdown(),
            "- \n  - \n    \n      ```\n    \t```\n    ```\n    <i>\n    ```",
            id="tab-in-nested-item",
        ),
        pytest.param(
            "<ul><li><u>a</u><blockquote><pre>&lt;i&gt;</pre></blockquote></li></ul>",
            {"u": "> a\nb"},
            Markdown(code=Markdown.Code(block_style="indented")),
            "- > a\n  b\n  > <pre><code>&#60;i&#62;</code></pre>",
            id="lazy-before-quote",
        ),
        pytest.param(
            "<div><p><u>a</u></p><blockquote><pre>&lt;i&gt;</pre></blockquote></div>",
            {"u": "```"},
            Markdown(),
            "```\n\n> ```\n> <i>\n> ```",
            id="quote-in-converted-block",
        ),
        pytest.param(
            "<p><u>a</u></p><blockquote><p>&lt;i&gt;</p></blockquote>",
            {"u": "```"},
            Markdown(),
            "```\n```\n\n> \\<i>",
            id="quote-after",
        ),
        pytest.param(
            "<div>t <span><u>a</u><pre>&lt;i&gt;</pre></span></div>",
            {"u": "<x-a>"},
            Markdown(code=Markdown.Code(block_style="indented"), document=Markdown.Document(block_spacing="single")),
            "t <x-a>\n<pre><code>&#60;i&#62;</code></pre>",
            id="tag-heading-a-converted-inline",
        ),
    ],
)
def test_converter_result_containers_keep_the_code_after_them_code(
    html: str, results: dict[str, str], options: Markdown, expected: str
) -> None:
    converters = {"div": lambda _element, text: text, "span": lambda _element, text: text} | {
        tag: _constant(result) for tag, result in results.items()
    }
    markdown = parse(html).to_markdown(replace(options, converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("i")


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        pytest.param("{text}", "```\n\n<pre><code>&#60;i&#62;</code></pre>", id="kept"),
        pytest.param("{text}\n```", "```\n\n<pre><code>&#60;i&#62;</code></pre>\n```", id="fence-closed-after"),
        pytest.param(
            "{text}\n\n{text}",
            "```\n\n<pre><code>&#60;i&#62;</code></pre>\n\n```\n\n<pre><code>&#60;i&#62;</code></pre>",
            id="repeated",
        ),
    ],
)
def test_converter_result_left_open_in_a_converted_block_keeps_the_code_after_it_code(
    template: str, expected: str
) -> None:
    converters = {"u": lambda _element, _text: "```", "div": lambda _element, text: template.format(text=text)}
    markdown = parse("<div><p><u>a</u></p><pre>&lt;i&gt;</pre></div>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("i")


@pytest.mark.parametrize(
    ("html", "result", "options", "expected"),
    [
        pytest.param(
            "<u>a</u><pre>x</pre>",
            "",
            Markdown(code=Markdown.Code(block_style="indented")),
            "    x",
            id="empty-at-the-start-indented",
        ),
        pytest.param("<u>a</u><pre>x</pre>", "", Markdown(), "```\nx\n```", id="empty-at-the-start-fenced"),
        pytest.param(
            "<u>a</u><pre>x</pre>",
            "",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            "    x",
            id="empty-at-the-start-wrapped",
        ),
        pytest.param(
            "<u>a</u><pre>x</pre>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented")),
            " \n\n    x",
            id="space-at-the-start-indented",
        ),
        pytest.param("<u>a</u><pre>x</pre>", " ", Markdown(), " \n\n```\nx\n```", id="space-at-the-start-fenced"),
        pytest.param(
            "<u>a</u><pre>x</pre>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            " \n\n    x",
            id="space-at-the-start-wrapped",
        ),
        pytest.param(
            "<p>t</p><u>a</u><pre>x</pre>",
            "",
            Markdown(code=Markdown.Code(block_style="indented")),
            "t\n\n\n\n    x",
            id="empty-after-a-block-indented",
        ),
        pytest.param(
            "<p>t</p><u>a</u><pre>x</pre>", "", Markdown(), "t\n\n\n\n```\nx\n```", id="empty-after-a-block-fenced"
        ),
        pytest.param(
            "<p>t</p><u>a</u><pre>x</pre>",
            "",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            "t\n\n\n\n    x",
            id="empty-after-a-block-wrapped",
        ),
        pytest.param(
            "<p>t</p><u>a</u><pre>x</pre>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented")),
            "t\n\n \n\n    x",
            id="space-after-a-block-indented",
        ),
        pytest.param(
            "<p>t</p><u>a</u><pre>x</pre>", " ", Markdown(), "t\n\n \n\n```\nx\n```", id="space-after-a-block-fenced"
        ),
        pytest.param(
            "<p>t</p><u>a</u><pre>x</pre>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            "t\n\n \n\n    x",
            id="space-after-a-block-wrapped",
        ),
        pytest.param(
            "<ul><li><u>a</u><pre>x</pre></li></ul>",
            "",
            Markdown(code=Markdown.Code(block_style="indented")),
            "- \n  ```\n  x\n  ```",
            id="empty-in-an-item-indented",
        ),
        pytest.param(
            "<ul><li><u>a</u><pre>x</pre></li></ul>",
            "",
            Markdown(),
            "- \n  ```\n  x\n  ```",
            id="empty-in-an-item-fenced",
        ),
        pytest.param(
            "<ul><li><u>a</u><pre>x</pre></li></ul>",
            "",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            "- \n  ```\n  x\n  ```",
            id="empty-in-an-item-wrapped",
        ),
        pytest.param(
            "<ul><li><u>a</u><pre>x</pre></li></ul>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented")),
            "-  \n  ```\n  x\n  ```",
            id="space-in-an-item-indented",
        ),
        pytest.param(
            "<ul><li><u>a</u><pre>x</pre></li></ul>",
            " ",
            Markdown(),
            "-  \n  ```\n  x\n  ```",
            id="space-in-an-item-fenced",
        ),
        pytest.param(
            "<ul><li><u>a</u><pre>x</pre></li></ul>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            "-  \n  ```\n  x\n  ```",
            id="space-in-an-item-wrapped",
        ),
        pytest.param(
            "<blockquote><u>a</u><pre>x</pre></blockquote>",
            "",
            Markdown(code=Markdown.Code(block_style="indented")),
            ">\n>\n>     x",
            id="empty-in-a-quote-indented",
        ),
        pytest.param(
            "<blockquote><u>a</u><pre>x</pre></blockquote>",
            "",
            Markdown(),
            ">\n>\n> ```\n> x\n> ```",
            id="empty-in-a-quote-fenced",
        ),
        pytest.param(
            "<blockquote><u>a</u><pre>x</pre></blockquote>",
            "",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            ">\n>\n>     x",
            id="empty-in-a-quote-wrapped",
        ),
        pytest.param(
            "<blockquote><u>a</u><pre>x</pre></blockquote>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented")),
            ">  \n>\n>     x",
            id="space-in-a-quote-indented",
        ),
        pytest.param(
            "<blockquote><u>a</u><pre>x</pre></blockquote>",
            " ",
            Markdown(),
            ">  \n>\n> ```\n> x\n> ```",
            id="space-in-a-quote-fenced",
        ),
        pytest.param(
            "<blockquote><u>a</u><pre>x</pre></blockquote>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            ">  \n>\n>     x",
            id="space-in-a-quote-wrapped",
        ),
        pytest.param(
            "<u>a</u><u>a</u><u>a</u><pre>x</pre>",
            "",
            Markdown(code=Markdown.Code(block_style="indented")),
            "    x",
            id="empty-in-a-row-indented",
        ),
        pytest.param("<u>a</u><u>a</u><u>a</u><pre>x</pre>", "", Markdown(), "```\nx\n```", id="empty-in-a-row-fenced"),
        pytest.param(
            "<u>a</u><u>a</u><u>a</u><pre>x</pre>",
            "",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            "    x",
            id="empty-in-a-row-wrapped",
        ),
        pytest.param(
            "<u>a</u><u>a</u><u>a</u><pre>x</pre>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented")),
            "   \n\n    x",
            id="space-in-a-row-indented",
        ),
        pytest.param(
            "<u>a</u><u>a</u><u>a</u><pre>x</pre>", " ", Markdown(), "   \n\n```\nx\n```", id="space-in-a-row-fenced"
        ),
        pytest.param(
            "<u>a</u><u>a</u><u>a</u><pre>x</pre>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            "   \n\n    x",
            id="space-in-a-row-wrapped",
        ),
        pytest.param(
            "<div><u>a</u><pre>x</pre></div>",
            "",
            Markdown(code=Markdown.Code(block_style="indented")),
            "```\nx\n```",
            id="empty-in-a-converted-block-indented",
        ),
        pytest.param(
            "<div><u>a</u><pre>x</pre></div>", "", Markdown(), "```\nx\n```", id="empty-in-a-converted-block-fenced"
        ),
        pytest.param(
            "<div><u>a</u><pre>x</pre></div>",
            "",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            "```\nx\n```",
            id="empty-in-a-converted-block-wrapped",
        ),
        pytest.param(
            "<div><u>a</u><pre>x</pre></div>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented")),
            " \n\n```\nx\n```",
            id="space-in-a-converted-block-indented",
        ),
        pytest.param(
            "<div><u>a</u><pre>x</pre></div>",
            " ",
            Markdown(),
            " \n\n```\nx\n```",
            id="space-in-a-converted-block-fenced",
        ),
        pytest.param(
            "<div><u>a</u><pre>x</pre></div>",
            " ",
            Markdown(code=Markdown.Code(block_style="indented"), wrapping=Markdown.Wrapping(width=5)),
            " \n\n```\nx\n```",
            id="space-in-a-converted-block-wrapped",
        ),
        pytest.param(
            "<u>a</u><div>b</div><pre>x</pre>",
            "",
            Markdown(code=Markdown.Code(block_style="indented")),
            "b\n\n    x",
            id="empty-then-text",
        ),
    ],
)
def test_converter_result_without_text_before_a_code_block(
    html: str, result: str, options: Markdown, expected: str
) -> None:
    converters = {"u": lambda _element, _text: result, "div": lambda _element, text: text}
    markdown = parse(html).to_markdown(replace(options, converters=converters))
    assert markdown == expected
    assert "x" in [code.text.strip() for code in parse(MarkdownIt("commonmark").render(markdown)).select("pre code")]


@pytest.mark.parametrize(
    ("html", "piece"),
    [
        pytest.param("<p><u>{a}</u></p><pre>x</pre>", "\n```", id="fences-before-one-block"),
        pytest.param("<p><u>{a}</u></p><pre>x</pre>", "\n- x\n  ```", id="items-before-one-block"),
        pytest.param("{blocks}", "```", id="fence-before-each-block"),
    ],
)
def test_converter_result_left_open_before_code_is_read_in_linear_steps(
    html: str, piece: str, work_steps: WorkSteps
) -> None:
    options = Markdown(converters={"u": lambda _element, text: piece * text.count("a")})
    work_steps.assert_linear(
        lambda n: partial(parse(html.format(a="a" * n, blocks="<p><u>a</u></p><pre>x</pre>" * n)).to_markdown, options),
        (500, 2000),
    )


def test_converter_unclosed_quote_line_without_escaping_stays_inline() -> None:
    options = Markdown(converters={"u": lambda _element, _text: "<x a='b>"}, escaping=Markdown.Escaping(mode="none"))
    assert parse(_TIGHT_ITEM_THEN_QUOTE).to_markdown(options) == "- <x a='b>\n  > <i>"


_TIGHT_ITEM_THEN_QUOTE: Final[str] = "<ul><li><u>a</u><blockquote>&lt;i&gt;</blockquote></li></ul>"
_PARAGRAPH_THEN_TAG: Final[str] = "<p><u>a</u><u>b</u>&lt;i&gt;</p>"


@pytest.mark.parametrize(
    ("html", "first", "second", "expected"),
    [
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "script>", "\\<script>\\<i>", id="raw-text"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "!-- x", "\\<!-- x\\<i>", id="comment"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "?x", "\\<?x\\<i>", id="instruction"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "!X", "\\<!X\\<i>", id="declaration"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "![CDATA[x", "\\<![CDATA[x\\<i>", id="cdata"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "div x>", "\\<div x>\\<i>", id="block-name"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<di", "v", "\\<div\\<i>", id="block-name-split"),
        pytest.param(_PARAGRAPH_THEN_TAG, "a\n<", "div", "a\n\\<div\\<i>", id="after-a-line"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "x\n<div>", "\\<x\n<div>\n\n\\<i>", id="next-line"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "x-a\nb", "\\<x-a\nb\\<i>", id="unfinished-tag-line"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "x-a>\nb", "\\<x-a>\nb\\<i>", id="lone-tag-line"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<", "b>x</b>", "\\<b>x</b>\\<i>", id="element"),
        pytest.param(_PARAGRAPH_THEN_TAG, "<img", " src=a> z", "\\<img src=a> z\\<i>", id="tag-then-text"),
        pytest.param(_PARAGRAPH_THEN_TAG, "1", ". <div>", "1. <div>\n\n\\<i>", id="list-marker"),
        pytest.param(
            "<ul><li><u>a</u><u>b</u><blockquote>&lt;i&gt;</blockquote></li></ul>",
            "<",
            "x-a y>",
            "- \\<x-a y>\n  > \\<i>",
            id="lone-tag",
        ),
        pytest.param("<p><u>a</u> <u>b</u>&lt;i&gt;</p>", "<", "div", "\\< div\\<i>", id="space-between"),
        pytest.param("<p><u>a</u><u>b</u></p><p>&lt;i&gt;</p>", "<", "div", "\\<div\n\n\\<i>", id="next-paragraph"),
        pytest.param("<p>c<br><u>a</u><u>b</u>&lt;i&gt;</p>", "<", "div", "c  \n\\<div\\<i>", id="after-a-break"),
        pytest.param("<p>c <u>a</u><u>b</u>&lt;i&gt;</p>", "<", "div x>", "c \\<div x>\\<i>", id="mid-line"),
        pytest.param("<p><u>a</u>di<u>b</u>&lt;i&gt;</p>", "<", "v x", "\\<div x\\<i>", id="text-between"),
        pytest.param("<p><u>a</u><br>c<u>b</u>&lt;i&gt;</p>", "<", "div x>", "\\<  \ncdiv x>\\<i>", id="break-between"),
        pytest.param(
            "<ul><li><u>a</u>div x&gt;<blockquote>&lt;i&gt;</blockquote></li></ul>",
            "<",
            "",
            "- \\<div x>\n  > \\<i>",
            id="text-finishes-the-tag",
        ),
    ],
)
def test_converters_sharing_a_line_open_an_html_block(html: str, first: str, second: str, expected: str) -> None:
    results = {"a": first, "b": second}
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, text: results[text]}))
    assert markdown == expected
    assert "&lt;i&gt;" in MarkdownIt("commonmark", {"html": True}).render(markdown)


@pytest.mark.parametrize(
    ("head", "piece"),
    [
        pytest.param("<", "a", id="tag-name"),
        pytest.param("<a", " b", id="attributes"),
        pytest.param("1", "1", id="list-marker"),
        pytest.param("-", "-", id="dashes"),
        pytest.param(">", "\t>", id="quote-markers"),
        pytest.param("<b>x</b>", "<b>x</b>", id="elements"),
    ],
)
def test_converters_on_one_line_are_read_in_linear_steps(head: str, piece: str, work_steps: WorkSteps) -> None:
    options = Markdown(converters={"s": lambda _element, _text: head, "u": lambda _element, _text: piece})
    work_steps.assert_linear(
        lambda n: partial(parse(f"<p><s>s</s>{'<u>u</u>' * n}&lt;i&gt;</p>").to_markdown, options), (500, 2000)
    )


def test_ordered_list_carriage_return_stays_inside_html_block() -> None:
    root: Final[Element] = Element("ol", {"reversed": ""}, [Element("li", children=[Text("a\rb")])])
    assert root.to_markdown() == '<ol reversed=""><li>a&#13;b</li></ol>'


def test_ordered_list_html_fallback_escapes_text_and_attributes() -> None:
    root: Final[Element] = Element("ol", {"reversed": 'a"&'}, [Element("li", children=[Text("<x&y>")])])
    assert root.to_markdown() == '<ol reversed="a&quot;&amp;"><li>&lt;x&amp;y&gt;</li></ol>'


def test_ordered_list_empty_text_item() -> None:
    root: Final[Element] = Element("ol", children=[Element("li", children=[Text("")])])
    assert root.to_markdown() == "1."


@pytest.mark.parametrize(
    ("html", "options"),
    [
        pytest.param(
            '<ol start="1000000005"><li><u>a</u><pre>&lt;b&gt;\n\nc</pre></li></ol>',
            None,
            id="start",
        ),
        pytest.param(
            '<ol><li value="1000000005"><u>a</u><pre>&lt;b&gt;\n\nc</pre></li></ol>',
            None,
            id="value",
        ),
        pytest.param(
            '<ol start="1000000005"><li>a<pre>&lt;b&gt;\n\nc</pre></li></ol>',
            Markdown(strip=["i"]),
            id="options",
        ),
    ],
)
def test_ordered_list_past_marker_limit_stays_a_list(html: str, options: Markdown | None) -> None:
    output: Final[str] = parse(html).to_markdown(options)
    assert output == "999999999. a\n           ```\n           <b>\n           \n           c\n           ```"
    assert MarkdownIt("commonmark", {"html": True}).render(output) == (
        '<ol start="999999999">\n<li>a<pre><code>&lt;b&gt;\n\nc\n</code></pre>\n</li>\n</ol>\n'
    )


def test_ordered_list_item_ordinal_follows_an_edit() -> None:
    page: Final[Document] = parse("<ol><li>a<li>b</ol>")
    item: Final[Element] = page.select("li")[1]
    assert item.to_markdown() == "2. b"
    page.select("ol")[0].insert(0, Element("li"))
    assert item.to_markdown() == "3. b"


def test_ordered_list_ordinals_with_explicit_default_options() -> None:
    assert parse("<ol reversed><li>a</li></ol>").to_markdown(Markdown()) == '<ol reversed=""><li>a</li></ol>'


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param(Markdown(strip=["b"]), "1. x\n2. y", id="strip"),
        pytest.param(Markdown(convert=["li"]), "x\n\ny", id="convert"),
        pytest.param(
            Markdown(converters={"b": lambda _element, _content: "Y"}),
            "1. Y\n2. y",
            id="converter",
        ),
    ],
)
def test_ordered_list_ordinal_fallback_preserves_conversion_options(options: Markdown, expected: str) -> None:
    assert parse("<ol reversed><li><b>x</b></li><li>y</li></ol>").to_markdown(options) == expected


@pytest.mark.parametrize(
    ("html", "options", "expected"),
    [
        pytest.param(
            "<ol reversed><li>a<script>alert(1)</script>b</li><li>c</li></ol>",
            None,
            "1. ab\n2. c",
            id="script",
        ),
        pytest.param(
            "<ol reversed><li>a<style>x{color:red}</style>b</li></ol>",
            None,
            "1. ab",
            id="style",
        ),
        pytest.param(
            '<ol reversed onclick="alert(1)"><li>a</li></ol>',
            None,
            "1. a",
            id="list-attribute",
        ),
        pytest.param(
            '<ol reversed><li onclick="alert(1)">a</li></ol>',
            None,
            "1. a",
            id="item-attribute",
        ),
        pytest.param(
            '<ol reversed><li><a href="/x">x</a></li></ol>',
            None,
            "1. [x](/x)",
            id="link",
        ),
        pytest.param(
            "<ol reversed><li><svg><text>x</text></svg></li></ol>",
            None,
            "1. x",
            id="foreign-element",
        ),
        pytest.param(
            '<ol reversed><li><img src="x" alt="a"></li></ol>',
            None,
            "1. ![a](x)",
            id="image",
        ),
        pytest.param(
            "<ol reversed><li>a<!-- hidden -->b</li></ol>",
            None,
            "1. ab",
            id="comment",
        ),
        pytest.param(
            '<ol reversed><li><p class="x">a</p></li></ol>',
            None,
            "1. a",
            id="paragraph-attribute",
        ),
        pytest.param(
            '<ol><li>a</li><li value="5" onclick="x">b</li></ol>',
            None,
            "1. a\n5. b",
            id="valued-item-extra-attribute",
        ),
        pytest.param(
            '<ol><li class="x">a</li><li>b</li></ol>',
            None,
            "1. a\n2. b",
            id="unrelated-item-attribute",
        ),
        pytest.param(
            '<ol><li><p>a</p><p>b</p></li><li class="x">c</li></ol>',
            None,
            "1. a\n\n   b\n\n2. c",
            id="loose-unrelated-item-attribute",
        ),
        pytest.param(
            "<ol><div><li><p>a</p><p>b</p></li></div><li>c</li></ol>",
            None,
            "1. a\n\n   b\n\n2. c",
            id="loose-wrapped-item",
        ),
        pytest.param(
            "<ol><li><p>a</p><p>b</p></li><p>x</p><li>c</li></ol>",
            None,
            "1. a\n\n   b\n\n   x\n\n2. c",
            id="loose-nonitem-sibling",
        ),
        pytest.param("<ol><li> a</li></ol>", None, "1. a", id="leading-space-item"),
        pytest.param(
            '<ol reversed><li><img src="x" alt="a"></li></ol>',
            Markdown(images=Markdown.Images(mode="ignore")),
            "1.",
            id="image-ignore",
        ),
        pytest.param(
            "<ol reversed><li>“a”</li><li>b</li></ol>",
            Markdown(document=Markdown.Document(transliterate=True)),
            '1. "a"\n2. b',
            id="transliterate",
        ),
    ],
)
def test_ordered_list_ordinal_fallback_keeps_existing_rendering(
    html: str, options: Markdown | None, expected: str
) -> None:
    assert parse(html).to_markdown(options) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<ul><li><input type=checkbox>done</li></ul>", "- [ ] done", id="unchecked"),
        pytest.param("<ul><li><input type=checkbox checked>done</li></ul>", "- [x] done", id="checked"),
        pytest.param("<ul><li><input type=checkbox checked></li></ul>", "- [x]", id="empty-task"),
        pytest.param("<ul><li> \n<input type=checkbox checked> done</li></ul>", "- [x] done", id="leading-space"),
        pytest.param("<ul><li><p><input type=checkbox>done</p></li></ul>", "- [ ] done", id="paragraph"),
        pytest.param("<ul><li><input type=CHECKBOX checked=false>done</li></ul>", "- [x] done", id="boolean-checked"),
        pytest.param("<ul><li><input type=text checked>done</li></ul>", "- done", id="other-input"),
        pytest.param("<ul><li><input checked>done</li></ul>", "- done", id="missing-type"),
        pytest.param(
            "<ul><li><input type=text><input type=checkbox checked>done</li></ul>",
            "- done",
            id="second-input",
        ),
        pytest.param("<ul><li><span><input type=checkbox checked>done</span></li></ul>", "- done", id="nested-input"),
        pytest.param("<ul><li>first<input type=checkbox checked>done</li></ul>", "- firstdone", id="later-input"),
        pytest.param("<ol><li><input type=checkbox checked>done</li></ol>", "1. [x] done", id="ordered-task"),
    ],
)
def test_task_list_checkbox(html: str, expected: str) -> None:
    assert md(html) == expected


def test_task_list_interrupts_paragraph() -> None:
    assert md("<p>a</p><ul><li><input type=checkbox checked>b</li></ul>") == "a\n\n- [x] b"


def test_list_text_before_first_item_after_paragraph() -> None:
    assert md("<p>a</p><ol><span>x</span><li>b</li></ol>") == "a\n\nx\n\n1. b"


def test_task_list_respects_input_strip() -> None:
    assert (
        parse("<ul><li><input type=checkbox checked>done</li></ul>").to_markdown(Markdown(strip=["input"])) == "- done"
    )


@pytest.mark.parametrize(
    ("html", "options"),
    [
        pytest.param("<span><div>x</div></span><pre>&lt;i&gt;</pre>", Markdown(strip=["div"]), id="strip"),
        pytest.param("<span><div>x</div></span><pre>&lt;i&gt;</pre>", Markdown(convert=["pre"]), id="convert"),
        pytest.param('<ul><li><input type="checkbox"><br><pre>&lt;i&gt;</pre></li></ul>', Markdown(), id="checkbox"),
    ],
)
def test_code_fence_starts_on_a_fresh_line(html: str, options: Markdown) -> None:
    assert "<pre><code>&lt;i&gt;\n</code></pre>" in MarkdownIt("commonmark").render(parse(html).to_markdown(options))


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        pytest.param("<ul><li>a</li></ul>", "x\n- a", id="list"),
        pytest.param("<blockquote>a</blockquote>", "x\n\n> a", id="quote"),
    ],
)
def test_block_after_stripped_wrapper(block: str, expected: str) -> None:
    page = parse(f"<span><div>x</div></span>{block}")
    assert page.to_markdown(Markdown(strip=["div"])) == expected


def test_table_after_checkbox() -> None:
    html = "<ul><li><input type=checkbox><br><table><tr><td>a</td></tr></table></li></ul>"
    assert parse(_render(md(html))).select("li table th")[0].text == "a"


def test_task_list_respects_item_strip() -> None:
    assert parse("<ul><li><input type=checkbox checked>done</li></ul>").to_markdown(Markdown(strip=["li"])) == "- done"


def test_task_list_respects_tag_allowlist() -> None:
    assert (
        parse("<ul><li><input type=checkbox checked>done</li></ul>").to_markdown(Markdown(convert=["input"])) == "done"
    )


def test_task_list_respects_converters() -> None:
    assert (
        parse("<ul><li><input type=checkbox checked>done</li></ul>").to_markdown(
            Markdown(converters={"input": lambda _element, _content: "X"})
        )
        == "- Xdone"
    )


def test_selected_nested_item_uses_list_depth() -> None:
    item = parse_fragment("<ul><li>a<ul><li>b</li></ul></li></ul>").select_one("ul ul li")
    assert item is not None
    assert item.to_markdown(Markdown(lists=Markdown.Lists(bullets="-*"))) == "* b"


def test_selected_item_keeps_nested_list_depth() -> None:
    item = parse_fragment("<ul><li>a<ul><li>b</li></ul></li></ul>").select_one("ul > li")
    assert item is not None
    assert item.to_markdown(Markdown(lists=Markdown.Lists(bullets="-*"))) == "- a\n  * b"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<hr>", "---", id="hr"),
        pytest.param("<p>a</p><hr><p>b</p>", "a\n\n---\n\nb", id="hr-between"),
        pytest.param("<blockquote><p>q</p></blockquote>", "> q", id="blockquote"),
        pytest.param("<blockquote><p>a</p><p>b</p></blockquote>", "> a\n>\n> b", id="blockquote-two"),
        pytest.param(
            "<blockquote><blockquote><p>deep</p></blockquote></blockquote>",
            "> > deep",
            id="blockquote-nested",
        ),
        pytest.param("<p>a<br>b</p>", "a  \nb", id="br"),
        pytest.param("<ol><li><p></p></li></ol><p>b</p>", "1. \n\nb", id="empty-item-keeps-next-block-out"),
        pytest.param(
            "<p>a</p><blockquote><p></p></blockquote><p>b</p>",
            "a\n\n>\n\nb",
            id="empty-quote-keeps-next-block-out",
        ),
        pytest.param("<blockquote><span></span></blockquote>", ">", id="empty-quote-with-empty-element"),
        pytest.param("<blockquote></blockquote>", ">", id="empty-quote"),
        pytest.param("<blockquote><p></p></blockquote>", ">", id="empty-quote-with-empty-paragraph"),
        pytest.param("<blockquote><blockquote></blockquote></blockquote>", "> >", id="empty-quote-nested"),
        pytest.param("<blockquote></blockquote><p>b</p>", ">\n\nb", id="empty-quote-before-block"),
        pytest.param("<blockquote></blockquote><ul><li>a</li></ul>", ">\n\n- a", id="empty-quote-before-list"),
        pytest.param("<p>a<br><br>b</p>", "a  \n\\\nb", id="double-break-kept"),
        pytest.param("<p><br>a</p>", "\\\na", id="leading-break-kept"),
        pytest.param("<ul><li>a<br></li><li>b</li></ul>", "- a\n- b", id="item-trailing-break-stays-tight"),
        pytest.param("<ul><li>a</li><br><li>b</li></ul>", "- a\n- b", id="break-between-items-dropped"),
        pytest.param("<ul><li><p>x</p>y</li></ul>", "- x\n\n  y", id="item-text-after-paragraph-is-loose"),
        pytest.param("<ul><li>x<ul></ul>y</li></ul>", "- x\n\n  y", id="item-text-around-empty-list-is-loose"),
        pytest.param("<ul><li>a<br>b</li><li>c</li></ul>", "- a  \n  b\n- c", id="item-inner-break-kept"),
        pytest.param("<p>a<br></p><p>c</p>", "a\n\nc", id="paragraph-trailing-break-dropped"),
        pytest.param("<blockquote>a<br></blockquote><p>c</p>", "> a\n\nc", id="quote-trailing-break-dropped"),
        pytest.param("<p>a<br> <i>c</i></p>", "a  \n*c*", id="break-before-space-then-inline-is-kept"),
        pytest.param("<p>a<br><!--x-->b</p>", "a  \nb", id="break-looks-past-a-comment"),
        pytest.param("<p>a<br><script>s</script>b</p>", "a  \nb", id="break-looks-past-a-skipped-element"),
        pytest.param("<p>a<br><svg></svg>b</p>", "a  \nb", id="break-before-a-foreign-element-is-kept"),
        pytest.param("<p>a<b>x<br></b>c</p>", "a**x**  \nc", id="break-climbs-out-of-inline-wrapper"),
        pytest.param("<p>a<i><b>x<br></b></i>c</p>", "a***x***  \nc", id="break-closes-nested-emphasis-first"),
        pytest.param("<ul><li><b>x<br></b>c</li></ul>", "- **x**  \n  c", id="break-closes-emphasis-in-item-first"),
        pytest.param("<p>a<b>x<br><!--c--></b>c</p>", "a**x**  \nc", id="break-closes-emphasis-past-a-comment"),
        pytest.param("<p>a<b>x<br>y</b>c</p>", "a**x  \ny**c", id="break-inside-emphasis-stays-inside"),
        pytest.param("<p>a<a href='u'>x<br></a>c</p>", "a[x  \n](u)c", id="break-stays-inside-link-text"),
        pytest.param("<math><mtext>x<br></mtext></math>", "x", id="break-climbs-out-of-a-foreign-parent"),
        pytest.param("<p>a<br><math><mtext>b</mtext></math></p>", "a  \nb", id="break-before-foreign-content-kept"),
        pytest.param("<p><br><a></a></p>", "", id="break-before-placeholder-link-dropped"),
        pytest.param("<p>x<br><em></em></p>", "x", id="break-before-empty-emphasis-dropped"),
        pytest.param('<p>x<br><a href="/t"></a></p>', "x[](/t)", id="break-before-empty-link-dropped"),
        pytest.param("<p>x<br><code>y</code></p>", "x  \n`y`", id="break-before-code-span-kept"),
        pytest.param("<a><p></p><br>y</a>", "\\\ny", id="break-after-inner-block-opens-next-block"),
        pytest.param('<a href="/t"><br><p>y</p></a>', "\\\n[y](/t)", id="break-before-block-in-link-text-kept"),
        pytest.param("<p>x<br><code><b>y</b></code></p>", "x  \n`y`", id="break-before-nested-code-text-kept"),
        pytest.param("<p>x<br><code></code></p>", "x", id="break-before-empty-code-span-dropped"),
        pytest.param("<p>x<br><kbd>k</kbd></p>", "x  \n`k`", id="break-before-keyboard-input-kept"),
        pytest.param("<p>x<br><samp>s</samp></p>", "x  \n`s`", id="break-before-sample-output-kept"),
        pytest.param("<p>x<br><q></q></p>", 'x  \n""', id="break-before-empty-quote-kept"),
        pytest.param('<p>x<br><img src="i"></p>', "x  \n![](i)", id="break-before-image-kept"),
        pytest.param("<p>x<br><a><span>y</span></a></p>", "x  \ny", id="break-before-text-in-placeholder-kept"),
        pytest.param(
            '<p><a href="/t">x<math><mtext>y<br></mtext></math></a>z</p>',
            "[xy  \n](/t)z",
            id="break-in-link-text-under-foreign-content",
        ),
        pytest.param('<p><a href="/t">x<br></a><span>y</span></p>', "[x  \n](/t)y", id="break-ending-link-text-kept"),
        pytest.param(
            '<div>x<br><a href="/t"><div>y</div></a></div>', "x  \n[y](/t)", id="break-before-block-in-later-link-kept"
        ),
    ],
)
def test_breaks_quotes_rules(html: str, expected: str) -> None:
    assert md(html) == expected


def test_break_in_skipped_link_inside_link_text() -> None:
    # a built tree can nest links; the skipped inner link leaves the outer one's text to flatten the block
    inner = Element("a", {"href": "#t"}, [Text("x"), Element("br"), Element("div", children=[Text("y")])])
    root = Element("p", children=[Element("a", {"href": "/u"}, [inner])])
    assert root.to_markdown(Markdown(links=Markdown.Links(skip_internal=True))) == "[x  \ny](/u)"


@pytest.mark.parametrize(
    ("html", "config", "expected"),
    [
        pytest.param(
            '<a href="/y" title="&lt;b&gt;"><table><tr><td><a href="/x">z</a></td></tr></table></a>',
            Markdown(),
            '[z](/y "\\<b>")',
            id="table-cell",
        ),
        pytest.param(
            '<a href="/y" title="&lt;b&gt;"><table><caption><a href="/x">z</a></caption></table></a>',
            Markdown(),
            '[z](/y "\\<b>")',
            id="caption",
        ),
        pytest.param(
            '<a href="/y" title="&lt;b&gt;"><object><a href="/x">z</a></object></a>',
            Markdown(),
            '[z](/y "\\<b>")',
            id="object",
        ),
        pytest.param(
            '<a href="/y" title="&lt;b&gt;"><marquee><a href="/x">z</a></marquee></a>',
            Markdown(),
            '[z](/y "\\<b>")',
            id="marquee",
        ),
        pytest.param(
            '<a href="/y?&lt;b&gt;"><table><tr><td><a href="/x">z</a></td></tr></table></a>',
            Markdown(),
            "[z](/y?\\<b>)",
            id="bare-destination",
        ),
        pytest.param(
            '<a href="b c"><table><tr><td><a href="/x">z</a></td></tr></table></a>',
            Markdown(),
            "[z](<b c>)",
            id="angle-destination",
        ),
        pytest.param(
            '<a href="/y" title="&lt;b&gt;"><table><tr><td><a href="http://x/">http://x/</a></td></tr></table></a>',
            Markdown(),
            '[http://x/](/y "\\<b>")',
            id="inner-autolink",
        ),
        pytest.param(
            '<a href="/y"><object>a<a href="/x">b<object><a href="/w">c</a></object></a></object></a>',
            Markdown(),
            "[abc](/y)",
            id="three-deep",
        ),
        pytest.param(
            '<a href="/y" title="&lt;b&gt;"><table><tr><td><a href="/x">z</a></td></tr></table></a>',
            Markdown(links=Markdown.Links(style="reference")),
            '[z][1]\n\n[1]: /y "\\<b>"',
            id="reference",
        ),
        pytest.param(
            '<a href="/y" title="&lt;b&gt;"><table><tr><td><span><a href="/x">z</a></span></td></tr></table></a>',
            Markdown(converters={"span": lambda _element, content: content}),
            '[z](/y "\\<b>")',
            id="converter-content",
        ),
        pytest.param(
            '<a href="/y" title="&lt;b&gt;"><object><a href="/x">z</a></object></a> <a href="/w">w</a>',
            Markdown(),
            '[z](/y "\\<b>") [w](/w)',
            id="link-after-the-outer-link-is-a-link",
        ),
        pytest.param(
            '<a href="/y"><table><tr><td>a <a href="/x">z</a> b</td></tr></table></a> c c c c',
            Markdown(wrapping=Markdown.Wrapping(width=4, links=False)),
            "[a z b](/y)\nc c\nc c",
            id="unwrapped-outer-link-then-wrapping-resumes",
        ),
    ],
)
def test_link_inside_link_text_is_written_as_its_content(html: str, config: Markdown, expected: str) -> None:
    # a CommonMark link cannot hold a link (6.3): written as one, the inner link alone would be read as a link and
    # the outer destination and title as text, where their `<` opens raw HTML
    output: Final[str] = parse(html).to_markdown(config)
    assert output == expected
    assert {element.tag for element in parse(_render(output)).select("body *")} == {"p", "a"}


@pytest.mark.parametrize(
    ("html", "config", "expected"),
    [
        pytest.param(
            "<a href=u>x<object><em>y.</em><a href=v>z</a></object></a>",
            Markdown(),
            "[x<em>y.</em>z](u)",
            id="before-a-link-inside-link-text",
        ),
        pytest.param(
            "<a href=u>x<object><a href=v><em>y.</em></a>z</object></a>",
            Markdown(),
            "[x<em>y.</em>z](u)",
            id="ending-a-link-inside-link-text",
        ),
        pytest.param("<a href=u>x<em>y.</em></a>z", Markdown(), "[x*y.*](u)z", id="ending-the-link"),
        pytest.param("<p><em>x.</em><a href=v>z</a></p>", Markdown(), "*x.*[z](v)", id="before-a-link"),
        pytest.param(
            "<p><em>x.</em><a href=v>z</a></p>", Markdown(strip=["a"]), "<em>x.</em>z", id="before-a-stripped-link"
        ),
        pytest.param(
            '<p><em>x.</em><a href="#i">z</a></p>',
            Markdown(links=Markdown.Links(skip_internal=True)),
            "<em>x.</em>z",
            id="before-a-skipped-internal-link",
        ),
    ],
)
def test_closing_run_next_to_a_link_placeholder(html: str, config: Markdown, expected: str) -> None:
    # a closing run after punctuation pairs only before more punctuation: a link writes a bracket, a placeholder none
    output: Final[str] = parse(html).to_markdown(config)
    assert output == expected
    assert [element.text for element in parse(_render(output)).select("em")] == [parse(html).select("em")[0].text]


def test_break_in_link_inside_link_text() -> None:
    # the inner link is a placeholder, so the outer one's text still flattens the block after it
    html: Final[str] = '<a href="/u"><object><a href="/t">x<br></a><div>y</div></object></a>'
    assert md(html) == "[x  \ny](/u)"


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        pytest.param("#t", "x\n\ny", id="skipped-link"),
        pytest.param("/t", "x  \n[y](/t)", id="kept-link"),
    ],
)
def test_break_before_block_in_link_with_internal_links_skipped(href: str, expected: str) -> None:
    # a skipped link is a placeholder, so the block in it stays a block and ends the one the break is in
    html: Final[str] = f'<div>x<br><a href="{href}"><div>y</div></a></div>'
    assert parse(html).to_markdown(Markdown(links=Markdown.Links(skip_internal=True))) == expected


def test_break_inside_raw_emphasis_survives_round_trip() -> None:
    output: Final[str] = md("<ol><li><em>&nbsp;<br>e</em></li></ol>")
    assert output == "1. <em>\u00a0<br>e</em>"
    assert MarkdownIt("commonmark").render(output) == "<ol>\n<li><em>\u00a0<br>e</em></li>\n</ol>\n"


@pytest.mark.parametrize(
    ("html", "options", "expected"),
    [
        pytest.param(
            '<p><span style="font-weight:700">x<br></span>c</p>',
            Markdown.google_doc(),
            "**x**  \nc",
            id="google-doc-bold-closes-before-break",
        ),
        pytest.param(
            "<p>a<br><span><b>xy</b></span></p>",
            Markdown(converters={"span": lambda _element, content: f"|{content}|"}),
            "a  \n|**xy**|",
            id="converted-emphasis-ignores-an-outer-break",
        ),
        pytest.param(
            "<p><b>x<br><u>y<br>z</u></b>w</p>",
            Markdown(converters={"u": lambda _element, _content: ""}),
            "**x**  \nw",
            id="converted-break-leaves-the-outer-break",
        ),
        pytest.param(
            "<blockquote><ul><li><ul><li>x<br><span></span></li></ul></li></ul></blockquote><p><b>b</b>c</p>",
            Markdown(converters={"u": lambda _element, content: content}),
            "> - \n>   - x  \n>\n\n**b**c",
            id="break-on-a-trimmed-quote-line-is-forgotten",
        ),
        pytest.param(
            "<b><i><blockquote>.<br><sub></sub></blockquote></i></b>x",
            Markdown(converters={"u": lambda _element, content: content}),
            "> **_._**\n\n\\\nx",
            id="break-moved-behind-a-close-is-forgotten",
        ),
    ],
)
def test_break_before_emphasis_close(html: str, options: Markdown, expected: str) -> None:
    assert parse(html).to_markdown(options) == expected


def test_break_after_tag_with_vertical_tab() -> None:
    markdown = parse("<p><b>\v<br>&lt;i&gt;word&lt;/i&gt;.</b>x</p>").to_markdown()
    assert "&lt;i&gt;word&lt;/i&gt;" in MarkdownIt("commonmark").render(markdown)


@pytest.mark.parametrize(
    "space",
    [
        pytest.param("\v", id="vertical-tab"),
        pytest.param("\xa0", id="nbsp"),
        pytest.param("\u2003", id="em"),
        pytest.param("\ufeff", id="bom"),
    ],
)
def test_break_after_converter_tag_with_trailing_space(space: str) -> None:
    page = parse("<p><u>x</u><br>&lt;i&gt;</p>")
    markdown = page.to_markdown(Markdown(converters={"u": lambda _element, _text: f"<b>{space}"}))
    assert markdown == f"<b>{space}\\\n\\<i>"


def test_trailing_break_at_an_inline_root_is_dropped() -> None:
    assert parse_fragment("x<br>").to_markdown() == "x"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<q><pre>x</pre></q>", '"\n\n```\nx\n```\n\n"', id="code-block"),
        pytest.param("<q>a<pre>x</pre></q> b", '"a\n\n```\nx\n```\n\n" b', id="code-block-after-text"),
        pytest.param("<b><q><pre>x</pre></q></b>", '**"**\n\n```\nx\n```\n\n**"**', id="code-block-in-emphasis"),
        pytest.param("<ul><li><q><pre>x</pre></q></li></ul>", '- "\n  ```\n  x\n  ```\n  "', id="code-block-in-item"),
        pytest.param(
            "<p>a</p><blockquote><q><pre>x</pre></q></blockquote>",
            'a\n\n> "\n>\n> ```\n> x\n> ```\n>\n> "',
            id="code-block-in-block-quote",
        ),
        pytest.param("<pre>x</pre><q><p>a</p></q>", '```\nx\n```\n\n"\n\na\n\n"', id="paragraph-after-code-block"),
        pytest.param("<q><ul><li>a</li></ul></q>", '"\n\n- a\n\n"', id="list"),
        pytest.param("<q>a </q>b", '"a" b', id="inline-content-keeps-owed-space-outside"),
    ],
)
def test_quote_marks_stay_off_the_lines_of_a_block(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<q><pre>&lt;b&gt;</pre></q>", id="opening-mark-before-fence"),
        pytest.param("<p>x</p><ul><li><q><pre>&lt;b&gt;</pre></q></li></ul>", id="opening-mark-on-item-marker-line"),
        pytest.param("<p>x</p><blockquote><q><pre>&lt;b&gt;</pre></q></blockquote>", id="opening-mark-on-quote-line"),
        pytest.param("<pre>x</pre><q><p>a</p></q><pre>&lt;b&gt;</pre>", id="opening-mark-after-fence"),
        pytest.param("<q>a<pre>x</pre></q><pre>&lt;b&gt;</pre>", id="closing-mark-after-fence"),
    ],
)
def test_code_block_beside_a_quote_mark_stays_code(html: str) -> None:
    assert "<b>" not in MarkdownIt("commonmark").render(md(html))


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param("<p>a</p><q><pre>x</pre></q>", Markdown(strip=["q"]), "a\n\n```\nx\n```", id="stripped"),
        pytest.param(
            "<p>a</p><q><pre>x</pre></q><p>b</p>",
            Markdown(inline=Markdown.Inline(quote_open="", quote_close="")),
            "a\n\n```\nx\n```\n\nb",
            id="empty-marks",
        ),
        pytest.param(
            "<p>a</p><q><pre>x</pre></q>",
            Markdown(inline=Markdown.Inline(quote_open="", quote_close="»")),
            "a\n\n```\nx\n```\n\n»",
            id="closing-mark-only",
        ),
        pytest.param(
            "<p>a</p><q></q>",
            Markdown(inline=Markdown.Inline(quote_open="", quote_close="»")),
            "a\n\n»",
            id="closing-mark-only-on-empty-quote",
        ),
    ],
)
def test_quote_around_a_block_opens_a_line_only_for_a_mark_it_writes(html: str, opts: Markdown, expected: str) -> None:
    assert parse(html).to_markdown(opts) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>",
            "| A | B |\n| --- | --- |\n| 1 | 2 |",
            id="table-basic",
        ),
        pytest.param(
            "<table><tr><th colspan=2>A</th></tr><tr><td>B</td><td>C</td></tr></table>",
            '<table><tbody><tr><th colspan="2">A</th></tr><tr><td>B</td><td>C</td></tr></tbody></table>',
            id="table-colspan-keeps-html",
        ),
        pytest.param(
            "<table><tr><td rowspan=2>A</td><td>B</td></tr><tr><td>C</td></tr></table>",
            '<table><tbody><tr><td rowspan="2">A</td><td>B</td></tr><tr><td>C</td></tr></tbody></table>',
            id="table-rowspan-keeps-html",
        ),
        pytest.param(
            "<table><tr><td>A</td><td>B</td></tr><tr><td>C</td></tr></table>",
            "<table><tbody><tr><td>A</td><td>B</td></tr><tr><td>C</td></tr></tbody></table>",
            id="table-ragged-rows-keep-html",
        ),
        pytest.param(
            "<table><thead><tr><th>H</th></tr></thead><tbody><tr><td>v</td></tr></tbody></table>",
            "| H |\n| --- |\n| v |",
            id="table-thead-tbody",
        ),
        pytest.param(
            "<table><tr><td>a|b</td></tr><tr><td>c</td></tr></table>",
            "| a\\|b |\n| --- |\n| c |",
            id="table-pipe-escape",
        ),
        pytest.param(
            "<table><tr><td>x<br>y</td></tr><tr><td>z</td></tr></table>",
            "| x<br>y |\n| --- |\n| z |",
            id="table-cell-break-kept-as-html",
        ),
        pytest.param(
            "<table><tr><td>a<table><tr><td>b</td></tr></table></td><td>c</td></tr></table>",
            "| a<table><tr><td>b</td></tr></table> | c |\n| --- | --- |",
            id="table-nested-becomes-cell-html",
        ),
        pytest.param(
            "<table><tr><td><blockquote><em>alpha<p>beta</p></em></blockquote></td></tr></table>",
            "| *alpha* *beta* |\n| --- |",
            id="table-block-splits-cell-emphasis",
        ),
        pytest.param(
            "<table><td><b>one<blockquote>two</blockquote>three</b></td></table>",
            "| **one two three** |\n| --- |",
            id="table-quote-inside-emphasis",
        ),
        pytest.param(
            "<table><td><b>one<blockquote><i>two<p>three</p></i></blockquote>four</b></td></table>",
            "| **one *two* *three* four** |\n| --- |",
            id="table-quote-splits-only-inner-emphasis",
        ),
        pytest.param(
            '<table><td><blockquote><a href="/x"><i>one<p>two</p></i></a></blockquote></td></table>',
            "| [*one two*](/x) |\n| --- |",
            id="table-quote-keeps-link-emphasis",
        ),
        pytest.param(
            "<table><td><blockquote><b>one<blockquote>two</blockquote>three</b></blockquote></td></table>",
            "| **one** **two** **three** |\n| --- |",
            id="table-nested-quote-splits-inner-emphasis",
        ),
        pytest.param(
            "<table><tr><td><ul><li>x</li><li>y</li></ul></td></tr><tr><td>z</td></tr></table>",
            "| <ul><li>x</li><li>y</li></ul> |\n| --- |\n| z |",
            id="table-list-in-cell-becomes-html",
        ),
        pytest.param(
            "<table><tr><td><table><tr><td>a|b</td></tr></table></td></tr></table>",
            "| <table><tr><td>a\\|b</td></tr></table> |\n| --- |",
            id="table-pipe-inside-nested-escaped-once",
        ),
        pytest.param(
            "<table><tr><td><table><tr><td>&#13;</td></tr></table></td></tr></table>",
            "| <table><tr><td>&#13;</td></tr></table> |\n| --- |",
            id="table-nested-carriage-return",
        ),
        pytest.param(
            "<table><tr><td><ul><li>&#13;</li></ul></td></tr></table>",
            "| <ul><li>&#13;</li></ul> |\n| --- |",
            id="table-list-carriage-return",
        ),
        pytest.param(
            "<table><tr><td><code>a|b</code></td></tr><tr><td>c</td></tr></table>",
            "| `a\\|b` |\n| --- |\n| c |",
            id="table-pipe-in-code-span-escaped",
        ),
        pytest.param(
            "<table><caption>Sales <b>2023</b></caption><tr><th>a</th></tr><tr><td>1</td></tr></table>",
            "Sales **2023**\n\n| a |\n| --- |\n| 1 |",
            id="table-caption-above-grid",
        ),
        pytest.param(
            "<table><tr><th>a</th></tr><caption>late</caption></table>",
            "late\n\n| a |\n| --- |",
            id="table-caption-after-rows-still-above",
        ),
        pytest.param(
            "<p>x</p><table><caption><p>one</p><p>two</p></caption><tr><td>1</td></tr></table>",
            "x\n\none\n\ntwo\n\n| 1 |\n| --- |",
            id="table-caption-with-blocks",
        ),
        pytest.param("<table><caption>only</caption></table>", "only", id="table-caption-without-rows"),
        pytest.param("<table><tr><td><p>A</p></td></tr></table>", "| A |\n| --- |", id="table-block-cell"),
        pytest.param(
            "<table><tr><td> <p>A</p> <p>B</p> </td></tr></table>",
            "| A B |\n| --- |",
            id="table-blocks-in-cell-join-with-one-space",
        ),
        pytest.param(
            "<table><tr><td>a</td></tr><tr><td>b</td><td>c</td></tr></table>",
            "<table><tbody><tr><td>a</td></tr><tr><td>b</td><td>c</td></tr></tbody></table>",
            id="table-short-row-keeps-html",
        ),
        pytest.param(
            "<b><table><tr><th>a</th></tr><tr><td>b</td><td>c</td></tr></table></b>",
            "<table><tbody><tr><th><strong>a</strong></th></tr><tr><td><strong>b</strong></td>"
            "<td><strong>c</strong></td></tr></tbody></table>",
            id="table-raw-keeps-strong-in-each-cell",
        ),
        pytest.param(
            "<b><table><tr><td><table><tr><td>a</td></tr></table></td></tr><tr><td>b</td><td>c</td></tr></table></b>",
            "<table><tbody><tr><td><strong><table><tbody><tr><td>a</td></tr></tbody></table></strong></td>"
            "</tr><tr><td><strong>b</strong></td><td><strong>c</strong></td></tr></tbody></table>",
            id="table-raw-wraps-outer-cells-only",
        ),
        pytest.param(
            "<b><table><tr><td><svg><text>x</text></svg></td></tr><tr><td>y</td><td>z</td></tr></table></b>",
            "<table><tbody><tr><td><strong><svg><text>x</text></svg></strong></td></tr>"
            "<tr><td><strong>y</strong></td><td><strong>z</strong></td></tr></tbody></table>",
            id="table-raw-keeps-foreign-cell-content",
        ),
        pytest.param("<em><table><tr><th>a</th></tr></table></em>", "| *a* |\n| --- |", id="table-in-emphasis"),
        pytest.param(
            "<strong><table><tr><td>a</td><td>b</td></tr></table></strong>",
            "| **a** | **b** |\n| --- | --- |",
            id="table-in-strong-every-cell",
        ),
        pytest.param(
            "<del><table><tr><td>a</td></tr></table></del>", "| ~~a~~ |\n| --- |", id="table-in-strikethrough"
        ),
        pytest.param("<table><tr><td>a</td></tr><tr></tr></table>", "| a |\n| --- |", id="table-empty-row-dropped"),
        pytest.param(
            "<table><tr></tr><tr><td>a</td></tr></table>", "| a |\n| --- |", id="table-empty-first-row-dropped"
        ),
        pytest.param("<table><tr><td><h1>x</h1></td></tr></table>", "| x |\n| --- |", id="table-heading-in-cell"),
        pytest.param(
            "<table><tr><td>a<p>b</p>c</td></tr></table>", "| a b c |\n| --- |", id="table-text-after-cell-block"
        ),
        pytest.param(
            "<table><tr><td><blockquote>q</blockquote></td></tr></table>", "| q |\n| --- |", id="table-quote-in-cell"
        ),
        pytest.param(
            "<table><tr><td><pre>x</pre></td></tr></table>", "| `x` |\n| --- |", id="table-code-block-in-cell"
        ),
        pytest.param(
            "<table><tr><td><pre>x<br></pre></td></tr></table>",
            "| `x` |\n| --- |",
            id="table-code-block-last-break-in-cell",
        ),
        pytest.param(
            "<table><tr><td><h1>a<br>b</h1></td></tr></table>", "| a<br>b |\n| --- |", id="table-heading-break-in-cell"
        ),
        pytest.param(
            "<table><tr><td><h1><p>a<br>b</p></h1></td></tr></table>",
            "| a<br>b |\n| --- |",
            id="table-heading-block-break-in-cell",
        ),
        pytest.param(
            '<table><tr><td><h1><a href="/t"><div>a<br>b</div></a></h1></td></tr></table>',
            "| [a<br>b](/t) |\n| --- |",
            id="table-heading-link-block-break-in-cell",
        ),
        pytest.param(
            "<table><tr><td><h1><ul><li>a<br>b</li></ul></h1></td></tr></table>",
            "| <ul><li>a<br>b</li></ul> |\n| --- |",
            id="table-heading-list-html-keeps-break-in-cell",
        ),
        pytest.param(
            '<table><tr><td><h1><ul><li><a href="/t">a<br>b</a></li></ul></h1></td></tr></table>',
            '| <ul><li><a href="/t">a<br>b</a></li></ul> |\n| --- |',
            id="table-heading-list-html-link-keeps-break-in-cell",
        ),
        pytest.param(
            '<table><tr><td><h1><a href="/t"><ul><li>a<br>b</li></ul></a></h1></td></tr></table>',
            "| [a<br>b](/t) |\n| --- |",
            id="table-heading-link-list-break-in-cell",
        ),
        pytest.param("<table><tr><th>a<br>b</th></tr></table>", "| a<br>b |\n| --- |", id="table-break-in-header-cell"),
        pytest.param(
            '<table><tr><td><a href="/t"><ul><li>a<br>b</li></ul></a></td></tr></table>',
            "| [a<br>b](/t) |\n| --- |",
            id="table-link-list-break-in-cell",
        ),
        pytest.param(
            "<table><tr><td><ul>\n<li>a</li>\n</ul></td></tr></table>",
            "| <ul> <li>a</li> </ul> |\n| --- |",
            id="table-list-html-in-cell-joins-lines",
        ),
        pytest.param(
            '<table><tr><td><a href="/t"><ul><li>x</li></ul></a></td></tr></table>',
            "| [x](/t) |\n| --- |",
            id="table-list-in-link-in-cell-flattens",
        ),
        pytest.param(
            '<table><tr><td><img alt="  "></td></tr></table>',
            '| <img src="" alt="&#32;&#32;"> |\n| --- |',
            id="table-image-alt-spaces",
        ),
        pytest.param(
            '<table><tr><td><img src="a  b" alt="x"></td></tr></table>',
            '| <img src="a&#32;&#32;b" alt="x"> |\n| --- |',
            id="table-image-src-spaces",
        ),
        pytest.param(
            '<table><tr><td><img src="x" alt="a b" title="c  d"></td></tr></table>',
            '| <img src="x" alt="a&#32;b" title="c&#32;&#32;d"> |\n| --- |',
            id="table-image-title-spaces",
        ),
        pytest.param(
            '<table><tr><td><img src="x" alt="a b"></td></tr></table>',
            "| ![a b](x) |\n| --- |",
            id="table-image-single-alt-space",
        ),
    ],
)
def test_tables(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    ("html", "selector", "expected"),
    [
        pytest.param(
            '<table><td><img src="a.png" alt="a  b|c">',
            "table th img",
            [{"src": "a.png", "alt": "a  b|c"}],
            id="cell-alt-space-run",
        ),
        pytest.param(
            '<table><td><img src="|\n">', "table th img", [{"src": "|\n", "alt": ""}], id="cell-src-line-break"
        ),
        pytest.param('<p><img src="|\n">', "img", [{"src": "|\n", "alt": ""}], id="outside-cell"),
    ],
)
def test_pipe_in_raw_html_image_attribute_survives_the_round_trip(
    html: str, selector: str, expected: list[dict[str, str]]
) -> None:
    assert [dict(image.attrs) for image in parse_fragment(_render(md(html))).select(selector)] == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<table><td><table><!-", "| <table></table> |\n| --- |", id="table-dash-comment-at-eof"),
        pytest.param(
            "<table><td><table><tr><td>a<!--b---></td></tr></table></td></table>",
            "| <table><tr><td>a</td></tr></table> |\n| --- |",
            id="table-dash-comment",
        ),
        pytest.param(
            "<table><td><table><tr><td>a<!--b-->c</td></tr></table></td></table>",
            "| <table><tr><td>ac</td></tr></table> |\n| --- |",
            id="table-comment",
        ),
        pytest.param(
            "<table><td><ul><li>a<!--b---></li></ul></td></table>",
            "| <ul><li>a</li></ul> |\n| --- |",
            id="ul-dash-comment",
        ),
        pytest.param(
            "<table><td><ul><li>a<!--b-->c</li></ul></td></table>", "| <ul><li>ac</li></ul> |\n| --- |", id="ul-comment"
        ),
        pytest.param(
            "<table><td><ol><li>a<!--b---></li></ol></td></table>",
            "| <ol><li>a</li></ol> |\n| --- |",
            id="ol-dash-comment",
        ),
        pytest.param(
            "<table><td><ol><li>a<!--b-->c</li></ol></td></table>", "| <ol><li>ac</li></ol> |\n| --- |", id="ol-comment"
        ),
        pytest.param(
            "<b><table><tr><td>a<!--b---></td></tr><tr><td>c</td><td>d</td></tr></table></b>",
            "<table><tbody><tr><td><strong>a</strong></td></tr>"
            "<tr><td><strong>c</strong></td><td><strong>d</strong></td></tr></tbody></table>",
            id="raw-table-dash-comment",
        ),
    ],
)
def test_comments_are_dropped_from_cell_html(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<table><td><ul><li><pre>a  b\nc</pre></ul></table>",
            "| <ul><li><pre>a&#32;&#32;b&#10;c</pre></li></ul> |\n| --- |",
            id="pre-in-list",
        ),
        pytest.param(
            "<table><td><ul><li><pre>\n\nx</pre></ul></table>",
            "| <ul><li><pre>&#10;&#10;x</pre></li></ul> |\n| --- |",
            id="pre-leading-newline",
        ),
        pytest.param(
            "<table><td><ul><li><pre> x </pre></ul></table>",
            "| <ul><li><pre> x </pre></li></ul> |\n| --- |",
            id="pre-edge-spaces",
        ),
        pytest.param(
            "<table><td><ol><li><textarea>a b\n  c</textarea></ol></table>",
            "| <ol><li><textarea>a b&#10;&#32;&#32;c</textarea></li></ol> |\n| --- |",
            id="textarea",
        ),
        pytest.param(
            "<table><td><ul><li><listing>a  b</listing></ul></table>",
            "| <ul><li><listing>a&#32;&#32;b</listing></li></ul> |\n| --- |",
            id="listing",
        ),
        pytest.param(
            "<table><td><table><tr><td><pre>a\n b</pre></table></table>",
            "| <table><tr><td><pre>a&#10; b</pre></td></tr></table> |\n| --- |",
            id="pre-in-table",
        ),
        pytest.param(
            "<table><td><ul><li>a  b\nc</ul></table>", "| <ul><li>a b c</li></ul> |\n| --- |", id="flowing-text"
        ),
        pytest.param(
            "<table><td><ul><li><svg><text>a  b</text></svg></ul></table>",
            "| <ul><li><svg><text>a b</text></svg></li></ul> |\n| --- |",
            id="foreign-text",
        ),
    ],
)
def test_cell_html_keeps_preformatted_whitespace(html: str, expected: str) -> None:
    assert md(html) == expected


def test_comments_stay_in_a_raw_html_block() -> None:
    assert md("<table><tr><td rowspan=2><!--c-->a</td></tr><tr><td>b</td></tr></table>") == (
        '<table><tbody><tr><td rowspan="2"><!--c-->a</td></tr><tr><td>b</td></tr></tbody></table>'
    )


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<table><td><table><tr><td>a<?php x?>b</td></tr></table></td></table>",
            "| <table><tr><td>ab</td></tr></table> |\n| --- |",
            id="table-pi-in-cell",
        ),
        pytest.param(
            "<table><td><ul><li>a<?php x?>b</li></ul></td></table>",
            "| <ul><li>ab</li></ul> |\n| --- |",
            id="ul-pi-in-cell",
        ),
        pytest.param(
            "<table><td><ol><li>a<?php x?>b</li></ol></td></table>",
            "| <ol><li>ab</li></ol> |\n| --- |",
            id="ol-pi-in-cell",
        ),
    ],
)
def test_processing_instructions_are_dropped_from_cell_html(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("x_y", id="underscore"),
        pytest.param("x:y", id="colon"),
        pytest.param("o:p", id="office"),
        pytest.param("café", id="accent"),
    ],
)
def test_cell_unwraps_non_commonmark_tag(name: str) -> None:
    page = parse(
        f'<table><tr><td><ul><li><{name} title="`">note</{name}></li></ul><code>&lt;b&gt;</code></td></tr></table>'
    )
    markdown = page.to_markdown()
    assert "<li>note</li>" in markdown
    assert "<code>&lt;b&gt;</code>" in MarkdownIt("gfm-like", {"linkify": False}).render(markdown)


def test_cell_unwraps_edited_tag_starting_with_non_ascii_letter() -> None:
    page = parse("<table><tr><td><ul><li></li></ul></td></tr></table>")
    page.select("li")[0].append(Element("é1", children=[Text("word")]))
    assert "<li>word</li>" in page.to_markdown()


def test_cell_preserves_custom_element_with_digit_and_hyphen() -> None:
    markdown = parse("<table><td><ul><li><x-2>text</x-2></li></ul></table>").to_markdown()
    assert "<x-2>text</x-2>" in markdown


def test_processing_instruction_in_raw_table_stays_html() -> None:
    markdown = md("<b><table><tr><td>a<?php x?>b</td></tr><tr><td>c</td><td>d</td></tr></table></b>")
    assert markdown == (
        "<table><tbody><tr><td><strong>a<?php x>b</strong></td></tr>"
        "<tr><td><strong>c</strong></td><td><strong>d</strong></td></tr></tbody></table>"
    )
    rendered = MarkdownIt("commonmark").render(markdown)
    assert "<?php x>" in rendered
    assert "&lt;?php" not in rendered


def test_raw_table_respects_ignored_emphasis() -> None:
    options: Final[Markdown] = Markdown(inline=Markdown.Inline(ignore_emphasis=True))
    assert parse("<b><table><tr><td>a</td></tr><tr><td>b</td><td>c</td></tr></table></b>").to_markdown(options) == (
        "<table><tbody><tr><td>a</td></tr><tr><td>b</td><td>c</td></tr></tbody></table>"
    )


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>a*b_c[d]</p>", "a\\*b\\_c\\[d\\]", id="escape-inline-specials"),
        pytest.param("<p>back\\slash</p>", "back\\\\slash", id="escape-backslash"),
        pytest.param("<p># not a heading</p>", "\\# not a heading", id="escape-line-start-hash"),
        pytest.param("<p>- not a bullet</p>", "\\- not a bullet", id="escape-line-start-dash"),
        pytest.param("<p>&gt; not a quote</p>", "\\> not a quote", id="escape-line-start-gt"),
        pytest.param("<p>+ not a bullet</p>", "\\+ not a bullet", id="escape-line-start-plus"),
        pytest.param("<p><sub>- x</sub></p>", "\\- x", id="escape-line-start-after-empty-run"),
        pytest.param("<p>a<br><sup>1. x</sup></p>", "a  \n1\\. x", id="escape-line-start-after-break-in-empty-run"),
        pytest.param("<p>mid - dash stays</p>", "mid - dash stays", id="no-escape-mid-line-dash"),
    ],
)
def test_escaping(html: str, expected: str) -> None:
    assert md(html) == expected


_COMMONMARK_TEXT_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param("<ul><li>1. x</li></ul>", "- 1\\. x", id="li-ordered-marker"),
    pytest.param("<ul><li>2) x</li></ul>", "- 2\\) x", id="li-paren-marker"),
    pytest.param("<ol><li>1) x</li></ol>", "1. 1\\) x", id="ol-paren-marker"),
    pytest.param("<ul><li>- inner</li></ul>", "- \\- inner", id="li-dash"),
    pytest.param("<ul><li>+ x</li></ul>", "- \\+ x", id="li-plus"),
    pytest.param("<ul><li># h</li></ul>", "- \\# h", id="li-hash"),
    pytest.param("<ol><li>&gt; q</li></ol>", "1. \\> q", id="li-gt"),
    pytest.param("<ul><li><p>- b</p></li></ul>", "- \\- b", id="li-paragraph-dash"),
    pytest.param("<ul><li>a<ul><li>- b</li></ul></li></ul>", "- a\n  - \\- b", id="nested-li-dash"),
    pytest.param("<blockquote><p>1. x</p></blockquote>", "> 1\\. x", id="blockquote-ordered-marker"),
    pytest.param("<p><span>1</span>.</p>", "1\\.", id="ordered-marker-split-after-digits"),
    pytest.param("<p>1<span>.</span></p>", "1\\.", id="ordered-marker-split-before-dot"),
    pytest.param("<p><span>1</span>2.</p>", "12\\.", id="ordered-marker-split-with-more-digits"),
    pytest.param("<p><span>1</span>) x</p>", "1\\) x", id="ordered-paren-marker-split"),
    pytest.param("<p><span>1</span>)</p>", "1\\)", id="ordered-paren-marker-without-space"),
    pytest.param("<p><span>1</span>2)</p>", "12\\)", id="ordered-paren-marker-after-more-digits"),
    pytest.param("<p><span>1</span>2</p>", "12", id="split-digits-without-marker"),
    pytest.param("<p><span>1</span>x</p>", "1x", id="split-digits-followed-by-letter"),
    pytest.param("<p><span>1</span> x</p>", "1 x", id="split-digits-followed-by-space"),
    pytest.param("<p>1 <span>.</span></p>", "1 .", id="split-marker-after-space"),
    pytest.param("<p>x <span>1</span>.</p>", "x 1.", id="mid-line-number-unchanged"),
    pytest.param("<p><em><span>1</span>.</em></p>", "*1.*", id="emphasis-number-unchanged"),
    pytest.param("<p><a href='/x'><span>1</span>.</a></p>", "[1.](/x)", id="link-number-unchanged"),
    pytest.param("<ul><li><span>1</span>. x</li></ul>", "- 1\\. x", id="list-item-ordered-marker-split"),
    pytest.param("<blockquote><p><span>1</span>. x</p></blockquote>", "> 1\\. x", id="quote-ordered-marker-split"),
    pytest.param("<p>~~x~~</p>", "\\~\\~x\\~\\~", id="double-tilde"),
    pytest.param("<p>~x~</p>", "\\~x\\~", id="single-tilde"),
    pytest.param("<p>~~~</p>", "\\~\\~\\~", id="tilde-fence"),
    pytest.param("<p>&lt;div&gt;</p>", "\\<div>", id="lt-tag"),
    pytest.param("<p>&lt;/p&gt;</p>", "\\</p>", id="lt-closing-tag"),
    pytest.param("<p>&lt;!-- c --&gt;</p>", "\\<!-- c -->", id="lt-comment"),
    pytest.param("<p>&lt;http://x.com&gt;</p>", "\\<http://x.com>", id="lt-autolink"),
    pytest.param("<p>a&lt;b</p>", "a\\<b", id="lt-mid-word"),
    pytest.param("<p>a &lt; b</p>", "a < b", id="lt-before-space"),
    pytest.param("<p>a&lt;<b>x</b></p>", "a\\<**x**", id="lt-at-run-end"),
    pytest.param("<p>&amp;amp;</p>", "\\&amp;", id="amp-named-reference"),
    pytest.param("<p>a&amp;#65;b</p>", "a\\&#65;b", id="amp-decimal-reference"),
    pytest.param("<p>&amp;#x41;</p>", "\\&#x41;", id="amp-hex-reference"),
    pytest.param("<p>&amp;#X41;</p>", "\\&#X41;", id="amp-upper-hex-reference"),
    pytest.param("<p>a &amp; b</p>", "a & b", id="amp-before-space"),
    pytest.param("<p>&amp;;</p>", "&;", id="amp-empty-name"),
    pytest.param("<p>&amp;#</p>", "&#", id="amp-hash-at-end"),
    pytest.param("<p>AT&amp;T</p>", "AT&T", id="amp-name-at-end"),
    pytest.param("<p>&amp;x y;</p>", "&x y;", id="amp-name-without-semicolon"),
    pytest.param("<p>&amp;<a>mp;</a></p>", "\\&mp;", id="amp-reference-split-across-nodes"),
    pytest.param("<p>&amp;am<span>p;</span></p>", "\\&amp;", id="amp-name-split-across-nodes"),
    pytest.param("<p>\\&amp;<span>amp;</span></p>", "\\\\\\&amp;", id="amp-after-escaped-backslash-split"),
    pytest.param("<p>&amp;<span>amp</span></p>", "&amp", id="amp-split-without-semicolon"),
    pytest.param("<p>&amp;#<span>65;</span></p>", "\\&#65;", id="amp-number-split-across-nodes"),
    pytest.param("<p>&amp;#1<span>2;</span></p>", "\\&#12;", id="amp-digits-split-across-nodes"),
    pytest.param("<p>&amp;am<code>x</code>p;</p>", "&am`x`p;", id="amp-split-by-code-span"),
    pytest.param(f"<p>&amp;{'a' * 40}<span>b;</span></p>", f"&{'a' * 40}b;", id="amp-name-past-longest-entity"),
    pytest.param(
        f"<p>&amp;{'a' * 20}<span>{'b' * 30};</span></p>",
        f"&{'a' * 20}{'b' * 30};",
        id="amp-split-shape-capped",
    ),
    pytest.param("<p>&amp;am<b>p;</b></p>", "&am**p;**", id="amp-split-by-emphasis"),
    pytest.param("<p><b>&amp;am<span>p;</span></b></p>", "**\\&amp;**", id="amp-split-inside-emphasis"),
    pytest.param(f"<p>{'a' * 40}<span>b;</span></p>", f"{'a' * 40}b;", id="long-word-before-node"),
    pytest.param("<h1>a # b #</h1>", "# a # b \\#", id="heading-trailing-hash"),
    pytest.param("<h2>x ##</h2>", "## x \\##", id="heading-trailing-hash-run"),
    pytest.param("<h1>#</h1>", "# \\#", id="heading-only-hash"),
    pytest.param("<h1>a#</h1>", "# a#", id="heading-hash-after-word"),
    pytest.param("<h1></h1>", "#", id="heading-empty"),
    pytest.param("<p>a<br>===</p>", "a  \n\\===", id="setext-equals-after-break"),
    pytest.param("<p>a<br>---</p>", "a  \n\\---", id="setext-dash-after-break"),
]


@pytest.mark.parametrize(("html", "expected"), _COMMONMARK_TEXT_CASES)
def test_escaping_commonmark(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(("html", "expected"), _COMMONMARK_TEXT_CASES)
def test_escaping_commonmark_renders_source_text(html: str, expected: str) -> None:
    assert _visible(_render(expected)) == _visible(html)


def _visible(html: str) -> str:
    return "".join(parse(html).text.split())


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>a ← b</p>", "a <- b", id="arrow-before-space"),
        pytest.param("<p>a ←b</p>", "a \\<-b", id="arrow-before-word"),
        pytest.param("<p>a ←</p>", "a \\<-", id="arrow-at-run-end"),
        pytest.param("<p>a • b</p>", "a \\* b", id="bullet-folds-to-escaped-asterisk"),
    ],
)
def test_escaping_transliterated(html: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(document=Markdown.Document(transliterate=True))) == expected


def test_escaping_arrow_kept_without_transliteration() -> None:
    assert md("<p>a ←b</p>") == "a ←b"


_NO_ESCAPING: Final[Markdown] = Markdown(escaping=Markdown.Escaping(mode="none"))


@pytest.mark.parametrize(
    ("html", "options", "expected"),
    [
        pytest.param("<p>see [22] a~b `c` \\ x</p>", _NO_ESCAPING, "see [22] a~b `c` \\ x", id="punctuation"),
        pytest.param("<p>&amp;copy; &lt;b&gt;</p>", _NO_ESCAPING, "&copy; <b>", id="reference-and-tag-shapes"),
        pytest.param("<p>- a</p><p>1. b</p><p># c</p>", _NO_ESCAPING, "- a\n\n1. b\n\n# c", id="line-start-markers"),
        pytest.param("<h2>Issue #</h2>", _NO_ESCAPING, "## Issue #", id="heading-closing-hashes"),
        pytest.param("<p>a*b_c</p>", _NO_ESCAPING, "a\\*b\\_c", id="asterisks-and-underscores-still-escaped"),
        pytest.param(
            "<p>a*b_c</p>",
            Markdown(escaping=Markdown.Escaping(mode="none", asterisks=False, underscores=False)),
            "a*b_c",
            id="asterisks-and-underscores-off",
        ),
        pytest.param(
            "<table><tr><td>a|b [x]</td></tr></table>", _NO_ESCAPING, "| a\\|b [x] |\n| --- |", id="cell-pipe"
        ),
        pytest.param(
            "<p>x ←b</p>",
            Markdown(escaping=Markdown.Escaping(mode="none"), document=Markdown.Document(transliterate=True)),
            "x <-b",
            id="transliterated-arrow",
        ),
        pytest.param('<img alt="a]b" src="s">', _NO_ESCAPING, "![a\\]b](s)", id="alt-text-keeps-its-syntax"),
        pytest.param(
            '<img alt="<p> &amp;amp;" src="s">', _NO_ESCAPING, "![<p> &amp;](s)", id="alt-text-tag-and-reference-shapes"
        ),
    ],
)
def test_escaping_none(html: str, options: Markdown, expected: str) -> None:
    assert parse(html).to_markdown(options) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param('<a href="http://x.com/a)b">t</a>', "[t](http://x.com/a\\)b)", id="unbalanced-close"),
        pytest.param('<a href="x(y">t</a>', "[t](x\\(y)", id="unclosed-open"),
        pytest.param('<a href="w/F_(b)">t</a>', "[t](w/F_(b))", id="balanced-kept"),
        pytest.param('<a href="x\\">t</a>', "[t](x\\\\)", id="backslash"),
        pytest.param('<a href="x&amp;amp;y">t</a>', "[t](x\\&amp;y)", id="reference-shaped-amp"),
        pytest.param('<a href="?a=1&amp;b=2">t</a>', "[t](?a=1&b=2)", id="query-amp"),
        pytest.param('<a href="&lt;x&gt;">t</a>', "[t](<\\<x\\>>)", id="leading-angle"),
        pytest.param('<a href="a&lt;b">t</a>', "[t](a\\<b)", id="inner-angle-bare"),
        pytest.param('<a href="a b)">t</a>', "[t](<a b)>)", id="space-takes-parens"),
        pytest.param('<img src="a)b" alt="x">', "![x](a\\)b)", id="image-unbalanced"),
        pytest.param(
            '<a href="http://x.com/a b">http://x.com/a b</a>',
            "[http://x.com/a b](<http://x.com/a b>)",
            id="no-autolink-space",
        ),
        pytest.param('<a href="http://x/&lt;">http://x/&lt;</a>', "[http://x/\\<](http://x/\\<)", id="no-autolink-lt"),
        pytest.param('<a href="http://x/&gt;">http://x/&gt;</a>', "[http://x/>](http://x/>)", id="no-autolink-gt"),
        pytest.param(
            '<a href="http://x/\x7f">http://x/\x7f</a>', "[http://x/\x7f](<http://x/\x7f>)", id="no-autolink-del"
        ),
        pytest.param('<a href="http://x/y">http://x/y</a>', "<http://x/y>", id="autolink"),
        pytest.param('<a href="a\nb">x</a>', "[x](ab)", id="newline-dropped"),
        pytest.param('<a href="a\tb">x</a>', "[x](ab)", id="tab-dropped"),
        pytest.param('<img src="i&#13;e">', '<img src="i&#13;e" alt="">', id="image-carriage-return-preserved"),
        pytest.param(
            '<img src="a &#13;b" alt="x y">', '<img src="a &#13;b" alt="x y">', id="image-raw-attribute-space"
        ),
        pytest.param('<a href="é\nx">t</a>', "[t](éx)", id="newline-dropped-after-non-ascii"),
        pytest.param('<a href="\n&lt;">x</a>', "[x](<\\<>)", id="leading-angle-after-dropped-newline"),
        pytest.param('<a href="a\x01b">x</a>', "[x](<a\x01b>)", id="control-takes-angle-form"),
        pytest.param('<img src="a\x0cb">', '<img src="a&#12;b" alt="">', id="image-form-feed-preserved"),
    ],
)
def test_link_destination(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    "html",
    [
        pytest.param('<a href="http://x.com/a)b">t</a>', id="unbalanced-close"),
        pytest.param('<a href="x(y">t</a>', id="unclosed-open"),
        pytest.param('<a href="x\\">t</a>', id="backslash"),
        pytest.param('<a href="x&amp;amp;y">t</a>', id="reference-shaped-amp"),
        pytest.param('<a href="&lt;x&gt;">t</a>', id="leading-angle"),
        pytest.param('<a href="a&lt;b">t</a>', id="inner-angle-bare"),
        pytest.param('<a href="a b)">t</a>', id="space-takes-parens"),
        pytest.param('<a href="http://x/&lt;">http://x/&lt;</a>', id="no-autolink-lt"),
        pytest.param('<a href="http://x/&gt;">http://x/&gt;</a>', id="no-autolink-gt"),
    ],
)
def test_link_destination_renders_source_href(html: str) -> None:
    rendered: Final[list[Element]] = parse(_render(md(html))).select("a")
    assert [unquote(link.attr("href") or "") for link in rendered] == [
        link.attr("href") for link in parse(html).select("a")
    ]


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param('<a href="a b">t</a>', "[t](<http://s/a b>)", id="space"),
        pytest.param('<a href="&lt;u">u</a>', "[u](http://s/\\<u)", id="leading-angle-after-base"),
        pytest.param('<a href="">e</a>', "[e](http://s/)", id="empty-href-resolves-to-base"),
    ],
)
def test_link_destination_base_url(html: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(links=Markdown.Links(base_url="http://s/"))) == expected


def test_reference_definition_escapes_destination() -> None:
    config: Final[Markdown] = Markdown(links=Markdown.Links(style="reference"))
    assert parse('<a href="a)b">t</a>').to_markdown(config) == "[t][1]\n\n[1]: a\\)b"


def test_link_title_and_destination_escape_inline_delimiters() -> None:
    markdown = parse('<a href="/[a]`" title="`[b]">word</a>').to_markdown()
    assert markdown == r'[word](/\[a\]\` "\`\[b\]")'


def test_bare_link_keeps_emphasis_and_image_markers() -> None:
    assert md('<a href="a*!_">word</a>') == "[word](a*!_)"


def test_deep_destination_renders_as_link() -> None:
    href = f"https://example.org/{'(' * 33}x{')' * 33}"
    assert parse(_render(md(f'<a href="{href}">word</a>'))).select("a")[0].attr("href") == href


def test_link_title_angle_renders_source_title() -> None:
    html: Final[str] = '<a href="t" title="&lt;b&gt; a &lt; b &lt;">x</a>'
    assert parse(_render(md(html))).select("a")[0].attr("title") == "<b> a < b <"


_DEEP: Final[str] = "(" * 40 + ")" * 40  # well past the nesting markdown-it reads in a bare destination
_SCRIPT: Final[str] = "&lt;script&gt;x&lt;/script&gt;"
_REFERENCE_LINKS: Final[Markdown] = Markdown(links=Markdown.Links(style="reference"))


@pytest.mark.parametrize(
    ("html", "config", "attr", "expected"),
    [
        pytest.param(
            f'<a href="http://a/{_DEEP}" title="{_SCRIPT}">t</a>',
            Markdown(),
            "title",
            "<script>x</script>",
            id="link-title",
        ),
        pytest.param(
            f'<img src="http://a/{_DEEP}" alt="t" title="{_SCRIPT}">',
            Markdown(),
            "title",
            "<script>x</script>",
            id="image-title",
        ),
        pytest.param(
            f'<a href="http://a/{_DEEP}{_SCRIPT}">t</a>',
            Markdown(),
            "href",
            f"http://a/{_DEEP}%3Cscript%3Ex%3C/script%3E",
            id="destination",
        ),
        pytest.param(
            f'<a href="http://a/{_DEEP}" title="{_SCRIPT}">t</a>',
            _REFERENCE_LINKS,
            "title",
            "<script>x</script>",
            id="definition-title",
        ),
        pytest.param(
            f'<a href="http://a/{_DEEP}{_SCRIPT}">t</a>',
            _REFERENCE_LINKS,
            "href",
            f"http://a/{_DEEP}%3Cscript%3Ex%3C/script%3E",
            id="definition-destination",
        ),
    ],
)
def test_deep_link_leaves_no_raw_html(html: str, config: Markdown, attr: str, expected: str) -> None:
    rendered: Final[Document] = parse(MarkdownIt("commonmark", {"html": True}).render(parse(html).to_markdown(config)))
    assert rendered.select("a, img")[0].attr(attr) == expected
    assert rendered.select("script") == []


@pytest.mark.parametrize(
    "href",
    [
        pytest.param("letters", id="relative"),
        pytest.param("x:value", id="short"),
        pytest.param(f"{'a' * 33}:value", id="long"),
        pytest.param("1x:value", id="digit"),
        pytest.param("abc_def:value", id="underscore"),
        pytest.param("http://a|b", id="pipe"),
        pytest.param("http://a`b", id="backtick"),
    ],
)
def test_ordinary_link_when_autolink_cannot_hold_url(href: str) -> None:
    markdown = parse(f'<a href="{href}">{href}</a>').to_markdown()
    assert markdown.startswith("[")
    assert markdown.endswith(")")


def test_refused_autolink_keeps_following_code_span() -> None:
    href = f"http://a/{_DEEP}`"
    html = f'<a href="{href}">{href}</a> <code>&lt;em&gt;word&lt;/em&gt;</code>'
    assert parse(_render(md(html))).select("code")[0].text == "<em>word</em>"


def test_autolink_accepts_scheme_punctuation() -> None:
    assert parse('<a href="a1+.-:x">a1+.-:x</a>').to_markdown() == "<a1+.-:x>"


def test_link_in_link_keeps_outer_destination_and_title() -> None:
    html: Final[str] = f'<a href="/a" title="{_SCRIPT}">x<table><tr><td><a href="/b">y</a></table></a>'
    rendered: Final[Document] = parse(_render(md(html)))
    assert [(link.attr("href"), link.attr("title")) for link in rendered.select("a")] == [
        ("/a", "<script>x</script>"),
    ]
    assert rendered.select("script") == []


@pytest.mark.parametrize("title", [pytest.param("`", id="backtick"), pytest.param("x", id="plain")])
def test_atx_heading_does_not_wrap_inside_link(title: str) -> None:
    page = parse(f'<h2><a href="/" title="{title}">a long link</a> <code>&lt;i&gt;</code></h2><p>one two three</p>')
    markdown = page.to_markdown(Markdown(wrapping=Markdown.Wrapping(width=8)))
    assert markdown.splitlines()[1:] == ["", "one two", "three"]
    assert "<code>&lt;i&gt;</code></h2>" in MarkdownIt("commonmark").render(markdown)


def test_atx_closed_heading_keeps_trailing_hash() -> None:
    config: Final[Markdown] = Markdown(headings=Markdown.Headings(style="atx_closed"))
    assert parse("<h1>a #</h1>").to_markdown(config) == "# a # #"


def test_setext_heading_escapes_line_start() -> None:
    config: Final[Markdown] = Markdown(headings=Markdown.Headings(style="setext"))
    assert parse("<h1>- a</h1>").to_markdown(config) == "\\- a\n===="


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("", "", id="empty-document"),
        pytest.param("<head><title>t</title></head><body>x</body>", "x", id="head-skipped"),
        pytest.param("<p>a</p><script>var x=1</script><p>b</p>", "a\n\nb", id="script-skipped"),
        pytest.param("<style>.x{}</style><p>b</p>", "b", id="style-skipped"),
        pytest.param("<p>a</p><title>t</title><p>b</p>", "a\n\nb", id="title-in-body-skipped"),
        pytest.param("<p>a<datalist><option>o</option></datalist>b</p>", "ab", id="datalist-skipped"),
        pytest.param("<p>a<noembed>n</noembed>b</p>", "ab", id="noembed-skipped"),
        pytest.param("<p>a<noframes>n</noframes>b</p>", "ab", id="noframes-skipped"),
        pytest.param("<p><ruby>a<rp>(</rp><rt>x</rt><rp>)</rp></ruby></p>", "ax", id="rp-skipped"),
        pytest.param("<p>x<svg><title>t</title></svg>y</p>", "xty", id="svg-title-kept"),
        pytest.param("<!-- comment --><p>x</p>", "x", id="comment-skipped"),
        pytest.param("<p>a&amp;b</p>", "a&b", id="entity-decoded"),
    ],
)
def test_document_structure(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p><b>a<!--c-->b</b></p>", "**ab**", id="comment-inside-inline"),
        pytest.param("<p>a<wbr>b</p>", "ab", id="wbr-produces-nothing"),
        pytest.param("<p><b>two words here</b></p>", "**two words here**", id="multi-word-emphasis"),
        pytest.param("<p>a</p> <p>b</p>", "a\n\nb", id="whitespace-between-blocks"),
        pytest.param("<ul><li>x<!--c--></li></ul>", "- x", id="li-trailing-comment"),
        pytest.param("<ul><li></li></ul>", "-", id="li-empty"),
        pytest.param("<ul><li><!--c-->after</li></ul>", "- after", id="li-leading-comment"),
        pytest.param("<ul><li><script>s</script>after</li></ul>", "- after", id="li-leading-script"),
        pytest.param("<ul><li> <ul><li>x</li></ul></li></ul>", "- \n  - x", id="li-leading-ws-then-list"),
        pytest.param("<pre><code>line\n</code></pre>", "```\nline\n```", id="pre-trailing-newline"),
        pytest.param(
            '<pre><code class="highlight-xx">y</code></pre>',
            "```\ny\n```",
            id="pre-class-not-language",
        ),
        pytest.param(
            '<pre><code class="language-py more">z</code></pre>',
            "```py\nz\n```",
            id="pre-language-extra-class",
        ),
    ],
)
def test_edge_cases(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    ("container", "expected"),
    [pytest.param("pre", "```\nshown\n```", id="pre"), pytest.param("code", "`shown`", id="code")],
)
@pytest.mark.parametrize("hidden", [pytest.param("title", id="title"), pytest.param("datalist", id="datalist")])
def test_code_omits_hidden_descendants(container: str, expected: str, hidden: str) -> None:
    fragment: Final[Element] = parse_fragment(f"<{container}><{hidden}>secret</{hidden}>shown</{container}>")
    assert fragment.to_markdown() == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td></tr></table>",
            "<table><tbody><tr><th>A</th><th>B</th></tr><tr><td>1</td></tr></tbody></table>",
            id="ragged-row-keeps-html",
        ),
        pytest.param(
            "<table><tr><!--c--><td>a</td></tr><tr><td>b</td></tr></table>",
            "| a |\n| --- |\n| b |",
            id="row-with-comment",
        ),
        pytest.param(
            "<table><!--c--><tr><td>a</td></tr><tr><td>b</td></tr></table>",
            "| a |\n| --- |\n| b |",
            id="table-with-comment",
        ),
        pytest.param(
            "<table><thead></thead><tbody><tr><td>a</td><td>b</td></tr></tbody></table>",
            "| a | b |\n| --- | --- |",
            id="empty-row-group",
        ),
    ],
)
def test_table_edge_cases(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>a\tb\fc</p>", "a b c", id="tab-and-formfeed-collapse"),
        pytest.param("<p>x`y</p>", "x\\`y", id="escape-backtick-in-text"),
        pytest.param("<p>5</p>", "5", id="digits-to-end-not-a-list"),
        pytest.param("<p>5a more</p>", "5a more", id="digit-then-letter-not-a-list"),
        pytest.param("<p>3) item</p>", "3\\) item", id="escape-line-start-paren-number"),
        pytest.param('<ol start="10"><li>a</li></ol>', "10. a", id="ol-two-digit-number"),
        pytest.param('<ol start="2x"><li>a</li></ol>', "2. a", id="ol-start-digits-then-letter"),
        pytest.param('<ol start="-5"><li>a</li></ol>', '<ol start="-5"><li>a</li></ol>', id="ol-start-negative"),
        pytest.param("<pre><svg></svg>code</pre>", "```\ncode\n```", id="pre-foreign-first-child"),
        pytest.param("<p><a href>x</a></p>", "[x](<>)", id="link-valueless-href"),
        pytest.param("<p><code></code></p>", "", id="code-span-empty"),
        pytest.param("<p><code>a`</code></p>", "`` a` ``", id="code-span-ends-with-backtick"),
        pytest.param("<p>before<template>t</template>after</p>", "beforeafter", id="template-inline-content-skipped"),
        pytest.param(
            "<p>a<span><template><b>x</b></template></span>b</p>", "ab", id="template-in-inline-element-skipped"
        ),
        pytest.param("<pre>a<template>t</template>b</pre>", "```\nab\n```", id="template-in-pre-skipped"),
        pytest.param("<p><code>a<template>t</template>b</code></p>", "`ab`", id="template-in-code-skipped"),
        pytest.param("<pre></pre>", "```\n```", id="pre-empty"),
        pytest.param("<pre><code></code></pre>", "```\n```", id="pre-empty-code"),
        pytest.param("<pre>\n\n</pre>", "```\n\n```", id="pre-blank-line"),
        pytest.param("<blockquote><pre></pre></blockquote>", "> ```\n> ```", id="pre-empty-in-quote"),
        pytest.param('<pre><code class="c">y</code></pre>', "```\ny\n```", id="pre-short-class"),
        pytest.param("<pre><code>a</code><code>b</code></pre>", "```\nab\n```", id="pre-code-with-sibling"),
        pytest.param("<pre><b>x</b></pre>", "```\nx\n```", id="pre-first-child-not-code"),
        pytest.param("<table></table>", "", id="table-empty"),
        pytest.param("<table><tr></tr></table>", "", id="table-row-no-cells"),
    ],
)
def test_more_edge_cases(html: str, expected: str) -> None:
    assert md(html) == expected


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<ul><li><svg></svg>x</li></ul>", id="foreign-leads-list-item"),
        pytest.param("<ul><svg></svg><li>a</li></ul>", id="foreign-in-list"),
        pytest.param("<table><tr><svg></svg><td>a</td></tr><tr><td>b</td></tr></table>", id="foreign-in-row"),
        pytest.param(
            "<table><tr><template>x</template><td>a</td></tr><tr><td>b</td></tr></table>",
            id="template-non-cell-in-row",
        ),
        pytest.param(
            "<table><caption>c</caption><thead><tr><th>h</th></tr></thead>"
            "<tbody><tr><td>a</td></tr></tbody><tfoot><tr><td>f</td></tr></tfoot></table>",
            id="full-table-sections",
        ),
        pytest.param("<ul><li>text<blockquote><p>q</p></blockquote></li></ul>", id="blockquote-in-tight-item"),
        pytest.param("<ul><li><h3>Sub</h3>more</li></ul>", id="heading-in-list-item"),
        pytest.param("<ul><li><p>a</p><p>b</p></li></ul>", id="two-paragraphs-in-item"),
    ],
)
def test_does_not_crash(html: str) -> None:
    # structural variants that exercise foreign-namespace and nesting branches
    assert isinstance(md(html), str)


def test_to_markdown_on_foreign_element() -> None:
    svg = parse("<p><svg><desc>caption</desc></svg></p>").find("svg")
    assert svg is not None
    assert svg.to_markdown() == "caption"


def test_to_markdown_on_template_content() -> None:
    template = parse("<template><p>inside</p></template>").find("template")
    assert template is not None
    assert template.to_markdown() == "inside"


def test_to_markdown_on_subtree() -> None:
    body = parse("<div><h1>T</h1><p>body</p></div>")
    heading = body.find("h1")
    assert heading is not None
    assert heading.to_markdown() == "# T"
    para = body.find("p")
    assert para is not None
    assert para.to_markdown() == "body"


def test_to_markdown_on_text_node() -> None:
    paragraph = parse("<p>just text</p>").find("p")
    assert paragraph is not None
    assert paragraph.children[0].to_markdown() == "just text"


def test_main_content_item_nested_in_an_item() -> None:
    # the extractor picks the <li> the parser foster-parented into the outer item, which no list numbers
    page: Final[str] = "<ol><li><table><li><p>Another sentence, with a comma, that scores well. "
    content: Final[Element | None] = parse(page).main_content()
    assert content is not None
    assert content.to_markdown() == "- Another sentence, with a comma, that scores well."


def test_to_markdown_on_xml_document() -> None:
    # no XML element is an HTML block, so nothing bounds the scan for what follows the trailing space
    assert parse_xml("<note><body>Total: 42 EUR\u00a0</body></note>").to_markdown() == "Total: 42 EUR&#160;"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>Kind regards,<br></p>", "Kind regards,", id="trailing-break"),
        pytest.param("<p><b>Note.</b></p>", "**Note.**", id="emphasis-ending-in-punctuation"),
        pytest.param('<p><a href="/next">next<br>page</a></p>', "[next  \npage](/next)", id="break-in-link"),
    ],
)
def test_to_markdown_on_fragment_without_block(html: str, expected: str) -> None:
    paragraph = parse(html).find("p")
    assert paragraph is not None
    contents = Range(paragraph, 0)
    contents.set_end(paragraph, len(paragraph))
    assert contents.clone_contents().to_markdown() == expected


def test_to_markdown_on_detached_inline_element() -> None:
    span = parse("<p><span>a<br><b>b.</b></span></p>").find("span")
    assert span is not None
    span.extract()
    assert span.to_markdown() == "a  \n**b.**"


def test_to_markdown_on_shadow_root() -> None:
    host = parse('<div><template shadowrootmode="open"><span>a&nbsp;</span></template></div>').find("div")
    assert host is not None
    assert host.shadow_root is not None
    assert host.shadow_root.to_markdown() == "a&#160;"


def test_kitchen_sink() -> None:
    html = (
        "<h1>Title</h1>"
        "<p>Intro with <b>bold</b>, <i>italics</i>, <code>code</code> and "
        '<a href="http://e.com">a link</a>.</p>'
        "<h2>List</h2><ul><li>first</li><li>second<ul><li>nested</li></ul></li></ul>"
        "<blockquote><p>A quote.</p></blockquote>"
        '<pre><code class="language-c">int main(void);</code></pre>'
        "<table><tr><th>K</th><th>V</th></tr><tr><td>a</td><td>1</td></tr></table>"
    )
    expected = (
        "# Title\n\n"
        "Intro with **bold**, *italics*, `code` and [a link](http://e.com).\n\n"
        "## List\n\n"
        "- first\n- second\n  - nested\n\n"
        "> A quote.\n\n"
        "```c\nint main(void);\n```\n\n"
        "| K | V |\n| --- | --- |\n| a | 1 |"
    )
    assert md(html) == expected


_WORD: Final[re.Pattern[str]] = re.compile(r"[0-9a-z]+")


@pytest.mark.parametrize(
    "html",
    [
        # cases mirroring the markdownify / html2text / CommonMark test suites
        pytest.param("<h1>Hello World</h1><p>Some <b>bold</b> text here.</p>", id="heading-para"),
        pytest.param('<p>A <a href="http://x">link</a> and <em>emphasis</em>.</p>', id="link-em"),
        pytest.param("<ul><li>apple</li><li>banana</li><li>cherry</li></ul>", id="bullet-list"),
        pytest.param('<ol start="2"><li>two</li><li>three</li></ol>', id="ordered-list"),
        pytest.param("<blockquote><p>quote one</p><p>quote two</p></blockquote>", id="blockquote"),
        pytest.param("<pre><code>code here\nsecond line</code></pre>", id="code-block"),
        pytest.param(
            "<table><tr><th>Name</th><th>Age</th></tr><tr><td>Alice</td><td>30</td></tr></table>",
            id="table",
        ),
        pytest.param("<p>nested <em>em <strong>both</strong> end</em> tail</p>", id="nested-inline"),
        pytest.param("<p>a &amp; b &lt; c and <code>x | y</code></p>", id="entities-and-code"),
        pytest.param("<h3>Heading # with hash</h3><p>1. not a list</p>", id="escaping-needed"),
        pytest.param("<div><p>para</p><ul><li>one<ul><li>deep</li></ul></li></ul></div>", id="nested-structure"),
    ],
)
def test_roundtrip_preserves_text(html: str) -> None:
    rendered = _render(md(html))
    assert _tokens(rendered) == _tokens(html)


def _tokens(html: str) -> list[str]:
    # Visible-text word tokens, with block boundaries kept apart so packed and
    # re-rendered markup tokenize the same way.
    return _WORD.findall(" ".join(parse(html).stripped_strings).lower())


@pytest.mark.parametrize("depth", [1, 2, 3, 5], ids=lambda depth: f"depth-{depth}")
def test_nested_table_pipe_escape_never_compounds(depth: int) -> None:
    # `\\|` reads as an escaped backslash followed by a live cell break, and escaping
    # an already-escaped cell once per nesting level is how it used to arrive
    assert "\\\\|" not in md(_nested_tables(depth))


def _nested_tables(depth: int) -> str:
    # `depth` tables, each the only cell of the one above it, around a pipe in text.
    html = "a|b"
    for _ in range(depth):
        html = f"<table><tr><td>{html}</td></tr></table>"
    return html


@pytest.mark.parametrize("depth", [2, 3, 5], ids=lambda depth: f"depth-{depth}")
def test_nested_table_survives_the_round_trip(depth: int) -> None:
    # the word-token round-trip below passes on a cell flattened to junk, so pin the
    # structure: every nested table comes back a table
    assert _render(md(_nested_tables(depth))).count("<table") == depth


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<table><td><table><td>`é`", "| <table><tr><td>\\`é\\`</td></tr></table> |\n| --- |", id="code-span"
        ),
        pytest.param(
            "<table><td><ul><li>*a*<li>[b]", "| <ul><li>\\*a\\*</li><li>\\[b\\]</li></ul> |\n| --- |", id="list"
        ),
        pytest.param(
            "<table><td><table><td title='x&quot;>`'>`t`",
            '| <table><tr><td title="x&quot;&gt;`">\\`t\\`</td></tr></table> |\n| --- |',
            id="attribute-kept",
        ),
        pytest.param(
            "<table><td><table><td><!-- it's `x` -- a > b -> c -->`t`",
            "| <table><tr><td>\\`t\\`</td></tr></table> |\n| --- |",
            id="comment-dropped",
        ),
    ],
)
def test_nested_block_text_in_a_cell_is_escaped(html: str, expected: str) -> None:
    assert md(html) == expected


def test_nested_block_text_in_a_cell_is_not_escaped_without_prose_escaping() -> None:
    config = Markdown(escaping=Markdown.Escaping(mode="none"))
    assert (
        parse_fragment("<table><td><table><td>`t`").to_markdown(config)
        == "| <table><tr><td>`t`</td></tr></table> |\n| --- |"
    )


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<table><td><table><td><script><`</script>`t`",
            "| <table><tr><td><script></script>\\`t\\`</td></tr></table> |\n| --- |",
            id="script",
        ),
        pytest.param(
            "<table><td><ul><li><style>a<b`</style>*t*",
            "| <ul><li><style></style>\\*t\\*</li></ul> |\n| --- |",
            id="style",
        ),
        pytest.param("<table><td><table><?l>", "| <table></table> |\n| --- |", id="processing-instruction"),
    ],
)
def test_nested_block_in_a_cell_drops_what_inline_markdown_cannot_hold(html: str, expected: str) -> None:
    assert md(html) == expected


def test_nested_block_raw_text_in_a_cell_keeps_the_text_after_it() -> None:
    html = "<table><tr><td><table><tr><td><script><`</script>`t`</td></tr></table></td></tr></table>"
    assert _tokens(_render(md(html))) == _tokens(html)


@pytest.mark.parametrize("depth", [1, 2], ids=lambda depth: f"depth-{depth}")
def test_nested_block_code_span_survives_the_round_trip(depth: int) -> None:
    html = "<table><tr><td>`t`</td></tr></table>"
    for _ in range(depth - 1):
        html = f"<table><tr><td>{html}</td></tr></table>"
    assert _tokens(_render(md(html))) == _tokens(html)


@pytest.mark.parametrize(
    "name", [pytest.param('"', id="quote"), pytest.param('a"b', id="inner-quote"), pytest.param("é", id="non-ascii")]
)
@pytest.mark.parametrize(
    ("html", "config", "selector", "expected"),
    [
        pytest.param("<table><td><table {}>", Markdown(), "table table", [{}], id="cell-table"),
        pytest.param(
            "<p>x <img {} src=a> y</p>",
            Markdown(images=Markdown.Images(mode="html")),
            "img",
            [{"src": "a"}],
            id="raw-image",
        ),
    ],
)
def test_raw_html_drops_attribute_names_commonmark_cannot_read(
    name: str, html: str, config: Markdown, selector: str, expected: list[dict[str, str]]
) -> None:
    # one such name makes the reader escape the whole tag as text
    rendered: Final[str] = _render(parse_fragment(html.format(name)).to_markdown(config))
    assert [dict(element.attrs) for element in parse_fragment(rendered).select(selector)] == expected


def test_corpus_never_crashes_and_renders(wpt_html_tree_corpus: WptHtmlTreeCorpus) -> None:
    inputs = [
        case["data"] for case in wpt_html_tree_corpus["cases"] if "�" not in case["data"] and len(case["data"]) < 200
    ][:400]
    for html in inputs:
        result = md(html)
        assert isinstance(result, str)
        assert isinstance(_render(result), str)


@pytest.mark.parametrize(
    "count", [pytest.param(1, id="one"), pytest.param(10, id="ten"), pytest.param(1000, id="thousand")]
)
def test_markdown_repeated_escapes(count: int) -> None:
    assert parse(f"<p>{'*' * count}</p>").to_markdown() == r"\*" * count


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>aa <em>***</em> zz</p>", "aa\n*\\*\\*\\**\nzz", id="deferred-emphasis"),
        pytest.param("<p>aa *** zz</p>", "aa\n\\*\\*\\*\nzz", id="escaped-word"),
        pytest.param("<p>  *** zz</p>", "\\*\\*\\*\nzz", id="leading-whitespace"),
        pytest.param("<p>aa café zz</p>", "aa\ncafe\nzz", id="transliteration"),
    ],
)
def test_markdown_escaped_word_wrapping(html: str, expected: str) -> None:
    config: Final[Markdown] = Markdown(
        wrapping=Markdown.Wrapping(width=5), document=Markdown.Document(transliterate=True)
    )
    assert parse(html).to_markdown(config) == expected


@pytest.mark.parametrize("width", [pytest.param(80, id="ordinary"), pytest.param(8192, id="wide")])
def test_markdown_many_words_wrap_at_requested_width(width: int) -> None:
    words: Final[list[str]] = ["aa"] * 10_000
    per_line: Final[int] = (width + 1) // 3
    expected: Final[str] = "\n".join(
        " ".join(words[start : start + per_line]) for start in range(0, len(words), per_line)
    )
    assert parse(f"<p>{' '.join(words)}</p>").to_markdown(Markdown(wrapping=Markdown.Wrapping(width=width))) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>aa bb cc</p><p>dd ee ff</p>", "aa bb\ncc\n\ndd ee\nff", id="paragraphs"),
        pytest.param(
            "<p>aa bb cc</p><table><tr><td>dd ee</td></tr></table><p>ff gg hh</p>",
            "aa bb\ncc\n\n| dd ee |\n| --- |\n\nff gg\nhh",
            id="table-buffer",
        ),
    ],
)
def test_markdown_wrapping_after_blocks(html: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(wrapping=Markdown.Wrapping(width=5))) == expected


def test_converter_after_inline_code_block_keeps_closing_fence() -> None:
    page = parse("<span><pre>make</pre><mark>CI</mark></span><pre>&lt;b&gt;</pre>")
    options = Markdown(converters={"mark": lambda _element, text: text})
    assert page.to_markdown(options) == "```\nmake\n```\n\nCI\n\n```\n<b>\n```"


@pytest.mark.parametrize(
    "block",
    [
        pytest.param("<pre>x</pre>", id="direct"),
        pytest.param("<span><pre>x</pre></span>", id="nested"),
    ],
)
def test_converter_preserves_both_edges_of_code_block(block: str) -> None:
    page = parse(f"a<mark>{block}</mark>b<pre>&lt;i&gt;</pre>")
    options = Markdown(converters={"mark": _keep_content})
    assert page.to_markdown(options) == "a\n\n```\nx\n```\n\nb\n\n```\n<i>\n```"


def _keep_content(_element: Element, content: str) -> str:
    return content


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<a href=/x>a<mark><p>p</p></mark>b</a>", "[apb](/x)", id="link"),
        pytest.param("<h1>a<mark><p>p</p></mark>b</h1>", "# apb", id="heading"),
        pytest.param("<table><tr><td>a<mark><p>p</p></mark>b</td></tr></table>", "| apb |\n| --- |", id="cell"),
        pytest.param("<a href=/x>a<mark><pre>&lt;i&gt;</pre></mark>b</a>", "[a`<i>`b](/x)", id="link-code"),
        pytest.param("<h1>a<mark><pre>&lt;i&gt;</pre></mark>b</h1>", "# a`<i>`b", id="heading-code"),
        pytest.param(
            "<table><tr><td>a<mark><pre>&lt;i&gt;</pre></mark>b</td></tr></table>",
            "| a`<i>`b |\n| --- |",
            id="cell-code",
        ),
    ],
)
def test_converted_block_stays_inline_where_no_block_opens(html: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(converters={"mark": _keep_content})) == expected


def test_converter_returning_raw_table_ends_block() -> None:
    page = parse("<mark>x</mark>y")
    options = Markdown(converters={"mark": lambda _, text: f"<table><tr><td>{text}</td></tr></table>"})
    assert page.to_markdown(options) == "<table><tr><td>x</td></tr></table>\n\ny"


def test_markdown_wrapping_after_converter_content() -> None:
    config: Final[Markdown] = Markdown(wrapping=Markdown.Wrapping(width=5), converters={"span": _keep_content})
    assert parse("<p>aa bb <span>cc dd ee</span>! ff gg</p>").to_markdown(config) == "aa bb\ncc dd\nee!\nff gg"


def wrap(marker: str) -> Converter:
    # A converter that surrounds the rendered child Markdown with a marker.
    return lambda _element, content: f"{marker}{content}{marker}"


@pytest.mark.parametrize(
    ("html", "tag", "converter", "expected"),
    [
        pytest.param(
            "<p>see <a href='https://x.test'>the site</a> now</p>",
            "a",
            lambda _el, text: f"[{text}]",
            "see [the site] now",
            id="inline-wrap",
        ),
        pytest.param("<p>a<b>x</b>b</p>", "b", wrap("=="), "a==x==b", id="inline-marker"),
        pytest.param("<p>a<span>x</span>b</p>", "span", lambda _e, _t: "", "ab", id="inline-drop"),
        pytest.param("<span>x</span>", "span", lambda _e, _t: "\ufeffx", "&#65279;x", id="leading-bom-from-converter"),
        pytest.param("<p>a<u>keep</u>b</p>", "u", lambda _e, text: text, "akeepb", id="inline-unwrap"),
        pytest.param("<p>only <i>italic</i></p>", "i", wrap("/"), "only /italic/", id="inline-trailing"),
        pytest.param("x<u> t </u>y", "u", wrap("_"), "x _t_ y", id="inline-edge-spaces-move-outside"),
        pytest.param("<u> t</u>", "u", wrap("_"), "_t_", id="inline-leading-space-at-line-start-dropped"),
        pytest.param("x<u><img src=i> t</u>y", "u", wrap("_"), "x_![](i) t_y", id="inline-image-edge-is-no-space"),
        pytest.param("x<u><!--c--> t</u>y", "u", wrap("_"), "x _t_y", id="inline-edge-looks-past-a-comment"),
        pytest.param("x<u><script>s</script> t</u>y", "u", wrap("_"), "x _t_y", id="inline-edge-looks-past-script"),
        pytest.param("x<u><span> <b>t</b></span></u>y", "u", wrap("_"), "x _**t**_y", id="inline-edge-found-nested"),
        pytest.param(
            "x<u><b>t </b><span></span></u>y", "u", wrap("_"), "x_**t**_ y", id="inline-edge-looks-past-empty"
        ),
        pytest.param("x<u>t<br></u>y", "u", wrap("_"), "x_t_ y", id="inline-edge-break-reads-as-space"),
        pytest.param("x<u> </u>y", "u", lambda _e, text: f"[{text}]", "x []y", id="inline-blank-owes-one-space"),
        pytest.param("x<u><b><span></span></b> t</u>y", "u", wrap("_"), "x _t_y", id="inline-edge-climbs-out-of-empty"),
        pytest.param(
            "x<u>t <b><span></span></b></u>y", "u", wrap("_"), "x_t_ y", id="inline-end-edge-climbs-out-of-empty"
        ),
        pytest.param("x<u><span></span></u>y", "u", wrap("_"), "x__y", id="inline-edge-of-only-empty-elements"),
        pytest.param("x<u></u>y", "u", wrap("_"), "x__y", id="inline-edge-of-empty-element"),
        pytest.param("x<u><svg></svg> t</u>y", "u", wrap("_"), "x _t_y", id="inline-edge-looks-past-empty-foreign"),
        pytest.param(
            "x<u><input type=checkbox> t</u>y",
            "u",
            lambda _e, text: f"<{text}>",
            "x<t>y",
            id="inline-edge-form-control-is-no-space",
        ),
    ],
)
def test_inline_converter(html: str, tag: str, converter: Converter, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(converters={tag: converter})) == expected


def test_inner_trailing_break_is_trimmed() -> None:
    # the <br> leaves a trailing "  \n" in the rendered child Markdown that the hook strips
    out = parse("<p>go <a href='https://x.test'>x<br></a> on</p>").to_markdown(Markdown(converters={"a": wrap("|")}))
    assert out == "go |x| on"


def test_inner_all_whitespace_trims_to_empty() -> None:
    # a child that renders to only a break trims away entirely, so the hook sees ""
    out = parse("<p>a<i><br></i>b</p>").to_markdown(Markdown(converters={"i": lambda _e, content: f"[{content}]"}))
    assert out == "a []b"


def test_inner_content_as_long_as_outer_break_is_kept() -> None:
    # the outer "a  \n" break ends at the same length as the hook's own "abcd", in another buffer
    out = parse("<p>a<br><i>abcd</i></p>").to_markdown(Markdown(converters={"i": lambda _e, content: f"[{content}]"}))
    assert out == "a  \n[abcd]"


def test_inner_break_is_forgotten_with_its_buffer() -> None:
    paragraph = parse("<p><i>abc<br></i><em>x</em>y</p>").select("p")[0]
    assert paragraph.to_markdown(Markdown(converters={"i": lambda _e, content: content})) == "abc *x*y"


@pytest.mark.parametrize("row", [pytest.param("|-|-", id="pipe"), pytest.param(":-|:-", id="colon")])
def test_prose_does_not_open_a_table(row: str) -> None:
    html = f"<ul><li><blockquote><code>a|b</code></blockquote><blockquote>{row}</blockquote></li></ul>"
    markdown = parse_fragment(html).to_markdown()
    assert markdown.endswith(f"\\{row}")
    assert "<code>a|b</code>" in MarkdownIt("gfm-like", {"linkify": False}).render(markdown)


def test_cell_after_converted_break_keeps_its_text() -> None:
    out = parse("<p><i>abc<br>x</i></p><table><tr><td><b>abcd</b></td></tr></table>").to_markdown(
        Markdown(converters={"i": lambda _e, content: content})
    )
    assert out == "abc  \nx\n\n| **abcd** |\n| --- |"


def test_inner_trailing_marker_space_is_trimmed() -> None:
    out = parse("<div><ul><li></li></ul></div>").to_markdown(
        Markdown(converters={"div": lambda _e, content: f"[{content}]"})
    )
    assert out == "[-]"


def test_strikethrough_with_trailing_space_keeps_markdown_delimiters() -> None:
    assert parse("<del>[ </del>p").to_markdown() == "~~\\[~~ p"


def test_custom_element_with_attribute() -> None:
    html = "<p>play <video src='m.mp4'>fallback</video> here</p>"
    out = parse(html).to_markdown(Markdown(converters={"video": lambda el, _t: f"[{el.attrs['src']}]"}))
    assert out == "play [m.mp4] here"


def test_converters_keep_the_run_line_before_blocks_in_emphasis() -> None:
    out = parse("<em><p>a</p><p>b</p></em>").to_markdown(Markdown(converters={"span": wrap("@")}))
    assert out == "*a*\n\n*b*"


def test_converter_on_foreign_element() -> None:
    # a non-HTML (SVG) element matches by tag name and flows inline, never as a block
    out = parse("<p>see <svg><title>chart</title></svg> now</p>").to_markdown(Markdown(converters={"title": wrap("@")}))
    assert out == "see @chart@ now"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<section><p>a</p><div>x</div><p>b</p></section>",
            "a\n\n<<x>>\n\nb",
            id="block-between-paragraphs",
        ),
        pytest.param("<ul><li>one<div>x</div></li></ul>", "- one\n\n  <<x>>", id="block-in-list-item"),
        pytest.param(
            "<blockquote><div>x</div></blockquote>",
            "> <<x>>",
            id="block-in-blockquote",
        ),
    ],
)
def test_block_converter(html: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(converters={"div": lambda _e, text: f"<<{text}>>"})) == expected


def test_block_converter_multiline_keeps_prefix() -> None:
    out = parse("<ul><li>one<div>x</div></li></ul>").to_markdown(
        Markdown(converters={"div": lambda _e, _t: "line1\nline2"}),
    )
    assert out == "- one\n\n  line1\n  line2"


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param("<p>x <u>a</u> y</p>", "a\nb", "x a\nb y", id="space-in-text"),
        pytest.param("<p>x <u>a </u>y</p>", "a\nb", "x a\nb y", id="space-at-element-edge"),
        pytest.param("<p>x <u>a</u> <em>y</em></p>", "a\nb", "x a\nb *y*", id="space-before-emphasis"),
        pytest.param("<blockquote>x <u>a</u> y</blockquote>", "a\nb", "> x a\n> b y", id="quote"),
        pytest.param("<ul><li>x <u>a</u> y</li></ul>", "a\nb", "- x a\n  b y", id="list-item"),
        pytest.param("<p>x <u>a</u> y</p>", "a\n", "x a\ny", id="result-ends-its-line"),
        pytest.param("<p>x <u>a</u>y</p>", "a\nb", "x a\nby", id="no-space"),
    ],
)
def test_converter_result_over_lines_keeps_the_space_after_it(html: str, result: str, expected: str) -> None:
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>x <span><u>a</u>y</span></p>", "x <div>a</div>y", id="paragraph"),
        pytest.param("<h1>x <span><u>a</u> y</span></h1>", "# x <div>a</div> y", id="heading"),
        pytest.param('<p><a href="/u">x <span><u>a</u> y</span></a></p>', "[x <div>a</div> y](/u)", id="link-text"),
        pytest.param('<p><a href="/u"><span><u>a</u></span>b</a></p>', "[<div>a</div>b](/u)", id="link-start"),
        pytest.param(
            '<a href="/u"><span><b><u>a</u></b></span>b</a>', "[<strong><div>a</div></strong>b](/u)", id="after-openers"
        ),
        pytest.param("<p>x <span><span><u>a</u></span>y</span></p>", "x <div>a</div>y", id="two-levels"),
        pytest.param("<p>x <span><u>a</u><br>y</span></p>", "x <div>a</div>  \ny", id="break-after"),
        pytest.param("<p><span><u>a</u>y</span></p>", "<div>a</div>\n\ny", id="line-start"),
        pytest.param("<p>x <span>z<br><u>a</u>y</span></p>", "x z  \n<div>a</div>\n\ny", id="after-a-break"),
        pytest.param(
            "<table><tr><td>x <span><u>a</u>y</span></td></tr></table>", "| x <div>a</div>y |\n| --- |", id="cell"
        ),
    ],
)
def test_nested_converter_result_continues_the_line_around_it(html: str, expected: str) -> None:
    converters: dict[str, Converter] = {"u": lambda _element, text: f"<div>{text}</div>", "span": lambda _e, text: text}
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("html", "first", "second", "expected"),
    [
        pytest.param(
            "<p>x <u>a</u><i>b</i>http://y.example)</p>", "[a](", "", "x [a](http://y.example\\)", id="empty-result"
        ),
        pytest.param(
            "<p>x <u>a</u><i>b</i>http://y.example)</p>", "[a](", "y", "x [a](yhttp://y.example\\)", id="text-result"
        ),
        pytest.param(
            "<p>x <u>a</u><i>http://y.example)</i></p>", "[a](", "{}", "x [a](http://y.example\\)", id="children"
        ),
        pytest.param(
            "<p>x <u>a</u><i>(http://y.example)</i></p>", "[a]", "{}", "x [a]\\(http://y.example)", id="children-paren"
        ),
        pytest.param(
            "<p>x <u>a</u><i>b</i>http://y.example)</p>", "[a]", "(", "x [a](http://y.example\\)", id="result-paren"
        ),
        pytest.param("<p>x <u>a</u><i>y`z</i></p>", "`", "{}", "x `y&#96;z", id="backtick"),
        pytest.param("<p>x <u>a</u><i>b</i>c)</p>", "[a", "(", "x [a(c)", id="paren-without-bracket"),
        pytest.param("<p>x <u>a</u></p><p><i>b</i>c)</p>", "[a](", "{}", "x [a](\n\nbc)", id="next-paragraph"),
    ],
)
def test_converter_result_left_open_holds_past_a_later_converted_element(
    html: str, first: str, second: str, expected: str
) -> None:
    converters: dict[str, Converter] = {
        "u": lambda _element, _text: first,
        "i": lambda _element, text: second.format(text),
    }
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "<a " not in MarkdownIt("commonmark").render(markdown)


@pytest.mark.parametrize(
    "converters",
    [pytest.param(None, id="without-converters"), pytest.param({"i": lambda _element, text: text}, id="with")],
)
def test_reference_link_the_writer_closes_takes_no_bracket_guard(converters: dict[str, Converter] | None) -> None:
    options = Markdown(converters=converters, links=Markdown.Links(style="reference"))
    html = '<p><a href="/u">a</a>(x) <a href="/v">b</a>: y</p>'
    assert parse(html).to_markdown(options) == "[a][1](x) [b][2]: y\n\n[1]: /u\n[2]: /v"


def test_nested_converter_can_replace_itself() -> None:
    def replace(converters: dict[str, Converter], _element: Element, content: str) -> str:
        converters["u"] = wrap("_")
        return f"**{content}**"

    converters: dict[str, Converter] = {}
    converters["u"] = partial(replace, converters)
    assert parse("<u>a<u>b</u></u><u>c</u>").to_markdown(Markdown(converters=converters)) == "**a**b****_c_"


@pytest.mark.parametrize(
    ("html", "result", "expected", "rendered"),
    [
        pytest.param(
            "<p>x <u>a</u>http://y.example)</p>",
            "[a](",
            "x [a](http://y.example\\)",
            "<p>x [a](http://y.example)</p>",
            id="link-destination",
        ),
        pytest.param(
            '<p>x <u>a</u>"y")</p>', "[a](b ", 'x [a](b "y"\\)', "<p>x [a](b &quot;y&quot;)</p>", id="link-title"
        ),
        pytest.param(
            "<p>x <u>a</u>(http://y.example)</p>",
            "[a]",
            "x [a]\\(http://y.example)",
            "<p>x [a](http://y.example)</p>",
            id="link-text",
        ),
        pytest.param(
            "<p>x <u>a</u>y.png)</p>", "![a](", "x ![a](y.png\\)", "<p>x ![a](y.png)</p>", id="image-destination"
        ),
        pytest.param(
            "<p><u>a</u>: http://y.example</p>",
            "[a]",
            "[a]\\: http://y.example",
            "<p>[a]: http://y.example</p>",
            id="link-reference-definition",
        ),
        pytest.param("<p>x <u>a</u>y`z</p>", "`", "x `y&#96;z", "<p>x `y`z</p>", id="code-span"),
        pytest.param("<p>x <u>a</u>y``z</p>", "``", "x ``y&#96;&#96;z", "<p>x ``y``z</p>", id="code-span-double"),
        pytest.param("<p>x <u>a</u>lt;y</p>", "&", "x \\&lt;y", "<p>x &amp;lt;y</p>", id="entity-name"),
        pytest.param("<p>x <u>a</u>60;y</p>", "&#", "x \\&#60;y", "<p>x &amp;#60;y</p>", id="entity-number"),
        pytest.param("<p>x <u>a</u>amp;</p>", "a&", "x a\\&amp;", "<p>x a&amp;amp;</p>", id="entity-after-text"),
        pytest.param("<p>x <u>a</u>c)</p>", "[a](b)", "x [a](b)c)", '<p>x <a href="b">a</a>c)</p>', id="finished-link"),
        pytest.param("<p>x <u>a</u>`b</p>", "`a`", "x `a`&#96;b", "<p>x <code>a</code>`b</p>", id="finished-code-span"),
        pytest.param(
            "<p>x <u>a</u>z</p><p>y)`</p>",
            "[a](`",
            "x \\[a\\](`z\n\ny)\\`",
            "<p>x [a](`z</p>\n<p>y)`</p>",
            id="next-paragraph",
        ),
        pytest.param("<p>x <u>a</u> (c)</p>", "[a]", "x [a] (c)", "<p>x [a] (c)</p>", id="space-after-bracket"),
        pytest.param("<p><u>a</u>(c)</p>", "]", "]\\(c)", "<p>](c)</p>", id="bracket-starts-the-output"),
        pytest.param("<p>x <u>a</u>(c)</p>", "[a\\]", "x [a\\](c)", "<p>x [a](c)</p>", id="escaped-bracket"),
    ],
)
def test_converter_result_left_unfinished_keeps_following_text(
    html: str, result: str, expected: str, rendered: str
) -> None:
    markdown = parse(html).to_markdown(Markdown(converters={"u": lambda _element, _text: result}))
    assert markdown == expected
    assert MarkdownIt("commonmark").render(markdown).strip() == rendered


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param("<p>x <u>a</u>b)`c</p>", "[a](", "x [a](b)`c", id="link-destination"),
        pytest.param("<p>x <u>a</u>(b)</p>", "[a]", "x [a](b)", id="link-text"),
    ],
)
def test_converter_result_left_unfinished_is_kept_without_escaping(html: str, result: str, expected: str) -> None:
    options = Markdown(converters={"u": lambda _element, _text: result}, escaping=Markdown.Escaping(mode="none"))
    assert parse(html).to_markdown(options) == expected


def _returns(result: str) -> Converter:
    return lambda _element, _text: result


def _passes(_element: Element, text: str) -> str:
    return text


@pytest.mark.parametrize(
    ("html", "converters", "expected", "rendered"),
    [
        pytest.param(
            "<p>x <i>a</i>//pwn.example<u>b</u></p>",
            {"i": _returns("![a]("), "u": _returns(")")},
            "x ![a](//pwn.example\\)",
            "<p>x ![a](//pwn.example)</p>",
            id="later-result",
        ),
        pytest.param(
            "<p>x <s><i>a</i>//pwn.example<u>b</u></s></p>",
            {"i": _returns("![a]("), "u": _returns(")"), "s": lambda _element, text: text},
            "x !\\[a\\](//pwn.example)",
            "<p>x ![a](//pwn.example)</p>",
            id="same-placement-breaks-opener",
        ),
        pytest.param(
            "<p>x <s><i>a</i>//pwn.example<u>b</u></s></p>",
            {"i": _returns("![a]("), "u": _returns(")"), "s": lambda _element, text: f"\n\n{text}"},
            "x \n\n!\\[a\\](//pwn.example)",
            "<p>x</p>\n<p>![a](//pwn.example)</p>",
            id="moved-by-parent",
        ),
        pytest.param(
            "<p>x <i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x`"), "u": _returns("`a)`")},
            "x \\[a\\](x`y`a)`",
            "<p>x [a](x<code>y</code>a)`</p>",
            id="code-span-after-opener",
        ),
        pytest.param(
            "<p>x</p><div><u>a</u>doc<i>b</i></div>",
            {"u": _returns("\n\n    [a]("), "i": _returns(")\n\n")},
            "x\n\n\n\n    [a](doc)",
            "<p>x</p>\n<pre><code>[a](doc)\n</code></pre>",
            id="indented-code",
        ),
        pytest.param(
            "<p>x <s><u>a</u>//pwn.example<i>b</i></s></p>",
            {"u": _returns("[a]("), "i": _returns(")"), "s": lambda _element, text: f"\n\n    {text}\n\n"},
            "x \n\n    [a](//pwn.example)",
            "<p>x</p>\n<pre><code>[a](//pwn.example)\n</code></pre>",
            id="indented-code-by-parent",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns('[a](x "'), "i": _returns('")')},
            '[a](x "//pwn.example")',
            '<p><a href="x" title="//pwn.example">a</a></p>',
            id="title-double",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("[a](/ok '"), "i": _returns("')")},
            "[a](/ok '//pwn.example')",
            '<p><a href="/ok" title="//pwn.example">a</a></p>',
            id="title-single",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("[a](x ("), "i": _returns("))")},
            "[a](x (//pwn.example))",
            '<p><a href="x" title="//pwn.example">a</a></p>',
            id="title-paren",
        ),
        pytest.param(
            "<p>x <s><u>a</u>//pwn.example<i>b</i></s></p>",
            {"u": _returns("[a]("), "i": _returns(")"), "s": lambda _element, text: f'[x](/y "{text}")'},
            'x [x](/y "[a](//pwn.example\\)")',
            '<p>x <a href="/y" title="[a](//pwn.example)">x</a></p>',
            id="title-by-parent",
        ),
        pytest.param(
            "<p><kbd>(</kbd>//pwn.example<i>a</i></p>",
            {"kbd": _returns("[a](x"), "i": _returns(")")},
            "[a](x//pwn.example\\)",
            "<p>[a](x//pwn.example)</p>",
            id="opener-matches-child-text",
        ),
        pytest.param(
            "<p><i>a</i>//pwn.example<u>b</u></p>",
            {"i": _returns("[a](x\\\ny"), "u": _returns(")")},
            "[a](x\\\ny//pwn.example\\)",
            "<p>[a](x<br />\ny//pwn.example)</p>",
            id="backslash-before-line-end",
        ),
        pytest.param(
            "<p><i>a</i>//pwn.example<u>b</u></p>",
            {"i": _returns("[a](<x\\\ny"), "u": _returns(">)")},
            "[a](<x\\\ny//pwn.example>\\)",
            "<p>[a](&lt;x<br />\ny//pwn.example&gt;)</p>",
            id="backslash-before-line-end-angle",
        ),
        pytest.param(
            "<p>x <i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x `"), "u": _returns(")`")},
            "x [a](x `y)`",
            "<p>x [a](x <code>y)</code></p>",
            id="code-span-before-opener",
        ),
        pytest.param(
            "<p><s><i>a</i>y</s><u>b</u></p>",
            {"i": _returns("[a]("), "s": lambda _element, text: text * 2, "u": _returns(")")},
            "[a](y[a](y\\)",
            "<p>[a](y[a](y)</p>",
            id="child-text-twice",
        ),
        pytest.param(
            "<p><s><i>a</i>y</s><u>b</u></p>",
            {"i": _returns("[a]("), "s": lambda _element, text: f"{text} {text}", "u": _returns(")")},
            "[a](y [a](y\\)",
            "<p>[a](y [a](y)</p>",
            id="child-text-twice-apart",
        ),
        pytest.param(
            "<p><s>y</s><u>b</u></p>",
            {"s": lambda _element, text: f"[a](y{text}", "u": _returns(")")},
            "[a](yy\\)",
            "<p>[a](yy)</p>",
            id="child-text-in-wrapper-text",
        ),
        pytest.param(
            "<p><s>y</s><u>b</u></p>",
            {"s": lambda _element, text: f"[a]({text}", "u": _returns(")")},
            "[a](y\\)",
            "<p>[a](y)</p>",
            id="single-character-child-text",
        ),
        pytest.param(
            f"<p><s>{'y' * 300}</s><u>b</u></p>",
            {"s": lambda _element, text: f"[a]({text}", "u": _returns(")")},
            f"[a]({'y' * 300}\\)",
            f"<p>[a]({'y' * 300})</p>",
            id="long-child-text",
        ),
        pytest.param(
            "<p><s><i>a</i>y<b>c</b></s><u>d</u></p>",
            {
                "i": _returns(" \t"),
                "b": _returns("\n "),
                "s": lambda _element, text: f"[a]({text.strip()}",
                "u": _returns(")"),
            },
            "[a](y\\)",
            "<p>[a](y)</p>",
            id="stripped-child-text",
        ),
        pytest.param(
            "<p><s></s><u>b</u></p>",
            {"s": lambda _element, text: f"[a](y{text}", "u": _returns(")")},
            "[a](y)",
            '<p><a href="y">a</a></p>',
            id="empty-child-text",
        ),
        pytest.param(
            "<p><s><i>a</i>yz</s><u>b</u></p>",
            {"i": _returns("[a]("), "s": lambda _element, text: text.upper(), "u": _returns(")")},
            "[A](YZ)",
            '<p><a href="YZ">A</a></p>',
            id="rewritten-child-text",
        ),
        pytest.param(
            "<p><span>x<u>a</u>//pwn.example<i>b</i></span></p>",
            {"span": lambda _element, text: f"- {text}", "u": _returns("\n\n    [a]("), "i": _returns(")")},
            "- x\n\n    \\[a\\](//pwn.example)",
            "<ul>\n<li>\n<p>x</p>\n<p>[a](//pwn.example)</p>\n</li>\n</ul>",
            id="indented-in-parent-item",
        ),
        pytest.param(
            "<p><span>x<u>a</u>//pwn.example<i>b</i></span></p>",
            {"span": lambda _element, text: f"1. {text}", "u": _returns("\n\n    [a]("), "i": _returns(")")},
            "1. x\n\n    \\[a\\](//pwn.example)",
            "<ol>\n<li>\n<p>x</p>\n<p>[a](//pwn.example)</p>\n</li>\n</ol>",
            id="indented-in-parent-ordered-item",
        ),
        pytest.param(
            "<div><u>a</u>//pwn.example<i>b</i></div>",
            {"u": _returns("\n\n\t[a]("), "i": _returns(")")},
            "\t[a](//pwn.example)",
            "<pre><code>[a](//pwn.example)\n</code></pre>",
            id="tab-indented-code",
        ),
        pytest.param(
            "<div><u>a</u>//pwn.example<i>b</i></div>",
            {"u": _returns("\n\n \t[a]("), "i": _returns(")")},
            " \t[a](//pwn.example)",
            "<pre><code>[a](//pwn.example)\n</code></pre>",
            id="space-tab-indented-code",
        ),
        pytest.param(
            "<blockquote><u>a</u>//pwn.example<i>b</i></blockquote>",
            {"u": _returns("\n\n\t[a]("), "i": _returns(")")},
            "> \n> \n> \t[a](//pwn.example\\)",
            "<blockquote>\n<p>[a](//pwn.example)</p>\n</blockquote>",
            id="tab-in-quote",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("# h\n    [a]("), "i": _returns(")")},
            "# h\n    [a](//pwn.example)",
            "<h1>h</h1>\n<pre><code>[a](//pwn.example)\n</code></pre>",
            id="indented-after-heading",
        ),
        pytest.param(
            "<p><span><u>a</u>//pwn.example<i>b</i></span></p>",
            {"span": lambda _element, text: f"# {text}", "u": _returns("\n    [a]("), "i": _returns(")")},
            "# \n    [a](//pwn.example)",
            "<h1></h1>\n<pre><code>[a](//pwn.example)\n</code></pre>",
            id="indented-after-parent-heading",
        ),
        pytest.param(
            "<u>a</u>//pwn.example<i>b</i>",
            {"u": _returns("\n    [a]("), "i": _returns(")")},
            "    [a](//pwn.example)",
            "<pre><code>[a](//pwn.example)\n</code></pre>",
            id="indented-at-document-start",
        ),
        pytest.param(
            "<p>x</p><s>s</s><u>a</u>//pwn.example<i>b</i>",
            {"s": _returns("\n\n  "), "u": _returns("  [a]("), "i": _returns(")")},
            "x\n\n\n\n    [a](//pwn.example)",
            "<p>x</p>\n<pre><code>[a](//pwn.example)\n</code></pre>",
            id="indent-split-across-results",
        ),
        pytest.param(
            "<ul><li><p>x</p><p><u>a</u>//pwn.example<i>b</i></p></li></ul>",
            {"u": _returns("\n      [a]("), "i": _returns(")")},
            "- x\n\n  \n        [a](//pwn.example)",
            "<ul>\n<li>\n<p>x</p>\n<pre><code>  [a](//pwn.example)\n</code></pre>\n</li>\n</ul>",
            id="indented-in-writer-item",
        ),
        pytest.param(
            "<p>x <u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("\n    [a]("), "i": _returns(")")},
            "x \n    [a](//pwn.example\\)",
            "<p>x\n[a](//pwn.example)</p>",
            id="indented-paragraph-line",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("[a](`"), "i": _returns(")`")},
            "\\[a\\](`//pwn.example)`",
            "<p>[a](<code>//pwn.example)</code></p>",
            id="backtick-in-opener-result",
        ),
        pytest.param(
            '<p><i>a</i>y<a href="http://e.test/)">http://e.test/)</a><u>b</u></p>',
            {"i": _returns("[a](x"), "u": _returns(")")},
            "[a](xy[http://e.test/\\)](http://e.test/\\))\\)",
            '<p>[a](xy<a href="http://e.test/)">http://e.test/)</a>)</p>',
            id="writer-autolink",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("`[a](x"), "u": _returns(")\\`")},
            "`[a](xy)\\`",
            "<p><code>[a](xy)\\</code></p>",
            id="escaped-backtick-closes-span",
        ),
        pytest.param(
            "<p>x <s>//y.example</s></p>",
            {"s": lambda _element, text: f"[a]({text})"},
            "x [a](//y.example)",
            '<p>x <a href="//y.example">a</a></p>',
            id="result-link-around-its-text",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("[a]("), "i": _returns("<)")},
            "[a](//pwn.example<\\)",
            "<p>[a](//pwn.example&lt;)</p>",
            id="lt-in-closer",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("![a]("), "i": _returns("<)")},
            "![a](//pwn.example<\\)",
            "<p>![a](//pwn.example&lt;)</p>",
            id="lt-in-image-closer",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("[a]("), "i": _returns("<)>")},
            "[a](//pwn.example<\\)>",
            "<p>[a](//pwn.example&lt;)&gt;</p>",
            id="lt-gt-in-closer",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("[a]("), "i": _returns("< )")},
            "[a](//pwn.example< \\)",
            "<p>[a](//pwn.example&lt; )</p>",
            id="lt-space-in-closer",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("[a]("), "i": _returns("<1)")},
            "[a](//pwn.example<1\\)",
            "<p>[a](//pwn.example&lt;1)</p>",
            id="lt-digit-in-closer",
        ),
        pytest.param(
            "<p><u>a</u><s>s</s>//pwn.example<i>b</i></p>",
            {"u": _returns("[a]("), "s": _returns("<"), "i": _returns(")")},
            "[a](\\<//pwn.example\\)",
            "<p>[a](&lt;//pwn.example)</p>",
            id="lt-in-sibling",
        ),
        pytest.param(
            "<p><u>a</u><s>s</s>//pwn.example<i>b</i></p>",
            {"u": _returns("[a]("), "s": _returns("<b"), "i": _returns(")")},
            "[a](\\<b//pwn.example\\)",
            "<p>[a](&lt;b//pwn.example)</p>",
            id="unclosed-tag-in-sibling",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("<[a]("), "i": _returns(")")},
            "<[a](//pwn.example\\)",
            "<p>&lt;[a](//pwn.example)</p>",
            id="lt-before-opener",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("<b [a]("), "i": _returns(")")},
            "<b [a](//pwn.example\\)",
            "<p>&lt;b [a](//pwn.example)</p>",
            id="unclosed-tag-before-opener",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("[a]("), "i": _returns('<b c=")">')},
            '[a](//pwn.example<b c=")">',
            '<p>[a](//pwn.example<b c=")"></p>',
            id="closed-tag-in-closer",
        ),
        pytest.param(
            "<p><u>a</u>//pwn.example<i>b</i></p>",
            {"u": _returns("[a](`"), "i": _returns(")\n\n`")},
            "\\[a\\](`//pwn.example)\n\n`",
            "<p>[a](`//pwn.example)</p>\n<p>`</p>",
            id="backtick-closed-past-blank-line",
        ),
        pytest.param(
            '<p><u>a</u><a href="http://e.test/(y)">http://e.test/(y)</a><i>b</i></p>',
            {"u": _returns("[a](/ok)"), "i": _returns("x")},
            "[a](/ok)<http://e.test/(y)>x",
            '<p><a href="/ok">a</a><a href="http://e.test/(y)">http://e.test/(y)</a>x</p>',
            id="writer-autolink-after-closed-link",
        ),
        pytest.param(
            '<p><u>a</u><a href="http://e.test/(y)">http://e.test/(y)</a><i>b</i></p>',
            {"u": _returns('[a](/ok "'), "i": _returns('")')},
            '[a](/ok "<http://e.test/(y)>")',
            '<p><a href="/ok" title="&lt;http://e.test/(y)&gt;">a</a></p>',
            id="writer-autolink-in-title",
        ),
        pytest.param(
            "<p>x <u>a</u><i>b</i>y)</p>",
            {"u": _returns("[a]("), "i": _returns("((a(b)))")},
            "x [a](((a(b)))y\\)",
            "<p>x [a](((a(b)))y)</p>",
            id="parenthesis-run-in-destination",
        ),
        pytest.param(
            "<p>x <u>a</u>c)</p>",
            {"u": _returns("[a](<(b)")},
            "x [a](<(b)c\\)",
            "<p>x [a](&lt;(b)c)</p>",
            id="parenthesis-after-angle-bracket",
        ),
        pytest.param(
            "<p>x <u>a</u>y)</p>",
            {"u": _returns("[a](\u2192")},
            "x [a](\u2192y\\)",
            "<p>x [a](\u2192y)</p>",
            id="wide-result",
        ),
        pytest.param(
            "<p>x <u>a</u>p<i>b</i></p>",
            {"u": _returns("[a]("), "i": _returns("\u2192)")},
            "x [a](p\u2192\\)",
            "<p>x [a](p\u2192)</p>",
            id="wide-result-escaped",
        ),
        pytest.param(
            "<p>x <u>a</u>p<i>b</i></p>",
            {"u": _returns("[a]("), "i": _returns("\U0001f600)")},
            "x [a](p\U0001f600\\)",
            "<p>x [a](p\U0001f600)</p>",
            id="astral-result-escaped",
        ),
        pytest.param(
            "<p>x <u>a</u>y)</p>",
            {"u": _returns("[a](\\x\\yz")},
            "x [a](\\x\\yzy\\)",
            "<p>x [a](\\x\\yzy)</p>",
            id="backslash-pairs-in-destination",
        ),
        pytest.param(
            "<table><tr><td><u>a</u>abcdefghijklmnopqrstuvwxyz <i>b</i>z)</td></tr></table>",
            {"u": _returns("[a]("), "i": _returns("x")},
            "| [a](abcdefghijklmnopqrstuvwxyz xz) |\n| --- |",
            "<p>| [a](abcdefghijklmnopqrstuvwxyz xz) |\n| --- |</p>",
            id="cell-line-past-its-head",
        ),
        pytest.param(
            "<p>x <u>a</u>c)</p>",
            {"u": _returns("[a](((b))")},
            "x [a](((b))c\\)",
            "<p>x [a](((b))c)</p>",
            id="parenthesis-run-in-one-result",
        ),
        pytest.param(
            "<p>x <s>q</s>y)</p>",
            {"s": lambda _element, text: f"[a](((\r\n\r\n{text}z"},
            "x [a](((\n\nqzy)",
            "<p>x [a](((</p>\n<p>qzy)</p>",
            id="carriage-returns-before-content",
        ),
        pytest.param(
            "<p>x <u>a</u><br>1<span>) y</span></p>",
            {"u": _returns("[a](b(")},
            "x [a](b(  \n1\\) y",
            "<p>x [a](b(<br />\n1) y</p>",
            id="list-marker-in-open-destination",
        ),
        pytest.param(
            "<p>x <s>((b))</s>c)</p>",
            {"s": lambda _element, text: f"[a]({text}"},
            "x [a](((b))c\\)",
            "<p>x [a](((b))c)</p>",
            id="parenthesis-run-in-content",
        ),
    ],
)
def test_converter_result_link_takes_no_document_text(
    html: str, converters: dict[str, Converter], expected: str, rendered: str
) -> None:
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert MarkdownIt("commonmark").render(markdown).strip() == rendered


_NESTED_OUTERS: Final[tuple[str, ...]] = ("[a](", "[a](y(", "[a](y()")
_NESTED_INNERS: Final[tuple[str, ...]] = ("[b](`", "[b](", "[b](y(", "x`[b](")
_NESTED_CLOSERS: Final[tuple[str, ...]] = (")`", "))`", ")", "`)", " )`)", "`)`)")
_SOURCE: Final[re.Pattern[str]] = re.compile(
    r"""
    (?:href|src)  # the attribute a link or an image keeps its URL in
    ="            # its quoted value opens
    ([^"]*)       # the URL
    "             # and closes
    """,
    re.VERBOSE,
)


@pytest.mark.parametrize(
    ("outer", "inner", "closer"),
    [
        pytest.param(outer, inner, closer, id=f"{outer}-{inner}-{closer}")
        for outer, inner, closer in product(_NESTED_OUTERS, _NESTED_INNERS, _NESTED_CLOSERS)
    ],
)
def test_converter_result_nested_links_take_no_document_text(outer: str, inner: str, closer: str) -> None:
    # an escape that fails one link leaves the parentheses every link around it counts as they were
    converters = {"i": _returns(outer), "u": _returns(inner), "q": _returns(closer)}
    markdown = parse("<p><i>a</i>//pwn.example<u>b</u>z<q>c</q></p>").to_markdown(Markdown(converters=converters))
    assert "pwn.example" not in "".join(_SOURCE.findall(MarkdownIt("commonmark").render(markdown)))


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            '<section><abbr>x</abbr><a href="http://x.example/a(b)">t</a></section>',
            {"abbr": lambda _element, text: f"[{text}](/x)", "section": lambda _element, text: f"<div>{text}</div>"},
            "<div>[x](/x)[t](http://x.example/a(b))</div>",
            id="link-after-closed-result-link-in-html",
        ),
        pytest.param(
            '<section><abbr>x</abbr><img src="/i(1).png" alt="a"></section>',
            {"abbr": lambda _element, text: f"[{text}](/x)", "section": lambda _element, text: f"```\n{text}\n```"},
            "```\n[x](/x)![a](/i(1).png)\n```",
            id="image-after-closed-result-link-in-code",
        ),
        pytest.param(
            "<ol><li><u>a</u>y)z</li></ol>",
            {"u": _returns("```\n![a](")},
            "1. ```\n   ![a](y)z",
            id="opener-in-fence-in-item",
        ),
        pytest.param(
            "<h1>x<u>a</u>y</h1>",
            {"u": lambda _element, text: f"\n    [a]({text}x){text}"},
            "# x     \\[a\\]\\(ax\\)ay",
            id="opener-in-code-after-heading",
        ),
    ],
)
def test_converter_result_link_escape_shows_nowhere(html: str, converters: dict[str, Converter], expected: str) -> None:
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "\\" not in MarkdownIt("commonmark").render(markdown)


_WRAPPERS: Final[tuple[tuple[str, str], ...]] = (
    ("![{}](/i)", '<img src="/i"'),
    ("[{}](/y)", '<a href="/y">'),
    ("[{}][r]\n\n[r]: /y", '<a href="/y">'),
)
_OPENERS: Final[tuple[str, ...]] = ("[a](", "![a](", "[a](`", "x[a](")


@pytest.mark.parametrize(
    ("wrapper", "element", "opener"),
    [
        pytest.param(wrapper, element, opener, id=f"{wrapper}-{opener}")
        for (wrapper, element), opener in product(_WRAPPERS, _OPENERS)
    ],
)
def test_converter_result_link_escape_keeps_wrapping_link(wrapper: str, element: str, opener: str) -> None:
    # escaping both brackets of the opener leaves the link text around it pairing as it did
    converters = {"u": _returns(opener), "i": _returns(")"), "span": lambda _element, text: wrapper.format(text)}
    markdown = parse("<p><span><u>a</u>//pwn.example<i>b</i></span></p>").to_markdown(Markdown(converters=converters))
    rendered = MarkdownIt("commonmark").render(markdown)
    assert element in rendered
    assert "pwn.example" not in "".join(_SOURCE.findall(rendered))


_HELD_LINES: Final[tuple[str, ...]] = (
    "2. q",
    "1. q",
    "- q",
    "+ q",
    "* q",
    "10) q",
    "# q",
    "> q",
    "===",
    "---",
    "```",
    "~~~",
    "    q",
    "\tq",
    "<div>",
)
_HELD_HOSTS: Final[tuple[str, ...]] = (
    "<p>{}</p>",
    "<blockquote><p>{}</p></blockquote>",
    "<ul><li><p>{}</p></li></ul>",
    "<ol><li>{}</li></ol>",
    "<ul><li>q<ul><li>{}</li></ul></li></ul>",
)
_HELD_TITLES: Final[tuple[str, ...]] = (' "t\n{}\nz', '\n"t\n{}\nz')


@pytest.mark.parametrize(
    ("host", "title", "line"),
    [
        pytest.param(host, title, line, id=f"{host}-{title!r}-{line!r}")
        for host, title, line in product(_HELD_HOSTS, _HELD_TITLES, _HELD_LINES)
    ],
)
def test_converter_result_held_title_line_takes_no_document_text(host: str, title: str, line: str) -> None:
    # a line in a held title that would start a block where none may interrupt a paragraph goes on with the title
    converters = {"i": _returns("[a](x"), "u": _returns(title.format(line)), "q": _returns('")')}
    markdown = parse(host.format("<i>a</i>y<u>b</u>w<q>c</q>")).to_markdown(Markdown(converters=converters))
    assert "xy" not in "".join(_SOURCE.findall(MarkdownIt("commonmark").render(markdown)))


_UNCLOSED_FIRSTS: Final[tuple[str, ...]] = ("[a](x '", '[a](x "', "[a](x (", "[a](x 't\n", "[a](<x")
_UNCLOSED_MIDDLES: Final[tuple[str, ...]] = ("y", "y\n", "")
_UNCLOSED_SECONDS: Final[tuple[str, ...]] = ("[a]( ", "[a](", "![a](")
_UNCLOSED_TAILS: Final[tuple[str, ...]] = (")", "<em>)</em>", ")'", ') "')


@pytest.mark.parametrize(
    ("first", "middle", "second", "tail"),
    [
        pytest.param(first, middle, second, tail, id=f"{first!r}-{middle!r}-{second!r}-{tail!r}")
        for first, middle, second, tail in product(
            _UNCLOSED_FIRSTS, _UNCLOSED_MIDDLES, _UNCLOSED_SECONDS, _UNCLOSED_TAILS
        )
    ],
)
def test_converter_result_link_in_unclosed_title_takes_no_document_text(
    first: str, middle: str, second: str, tail: str
) -> None:
    # a title or angle destination that never closes fails its link, and a link opened inside it is one then
    converters = {"u": _returns(first), "v": _returns(second)}
    html = f"<p><u>a</u>{middle}<v>b</v>//pwn.example{tail}</p>"
    rendered = MarkdownIt("commonmark").render(parse(html).to_markdown(Markdown(converters=converters)))
    assert "pwn.example" not in "".join(_SOURCE.findall(rendered))


_INDENTED_LINES: Final[tuple[str, ...]] = ("    y\n", "\ty\n", "     y\n", "    y\n    z\n", "  \ty\n")
_INDENTED_STARTS: Final[tuple[str, ...]] = ("\t", "    ", "")
_INDENTED_HOSTS: Final[tuple[str, ...]] = ("<p>{}</p>", "<ul><li>{}</li></ul>", "<blockquote><p>{}</p></blockquote>")


@pytest.mark.parametrize(
    ("lines", "start", "host"),
    [
        pytest.param(lines, start, host, id=f"{lines!r}-{start!r}-{host}")
        for lines, start, host in product(_INDENTED_LINES, _INDENTED_STARTS, _INDENTED_HOSTS)
    ],
)
def test_converter_result_link_after_indented_lines_takes_no_document_text(lines: str, start: str, host: str) -> None:
    # an indented line after a paragraph's goes on with it, so a link that opens on the next line is one
    converters = {"u": _returns(f"[x\n{lines}{start}"), "v": _returns("]("), "w": _returns(")")}
    html = host.format("<u>a</u><v>b</v>//pwn.example<w>c</w>")
    rendered = MarkdownIt("commonmark").render(parse(html).to_markdown(Markdown(converters=converters)))
    assert "pwn.example" not in "".join(_SOURCE.findall(rendered))


_RETURN_LEADS: Final[tuple[str, ...]] = ("\r\n" * 32, "a\r\n" * 32, "\r\n\r" * 16)
_RETURN_TEXTS: Final[tuple[str, ...]] = ("//pwn.example)", "a(b)//pwn.example)", "[b]//pwn.example)")
_RETURN_HOSTS: Final[tuple[str, ...]] = ("<p>x<i>{}</i>y)</p>", "<p>x<i>{}</i></p>", "<ul><li>x<i>{}</i></li></ul>")


@pytest.mark.parametrize(
    ("lead", "text", "host"),
    [
        pytest.param(lead, text, host, id=f"{lead[:3]!r}-{text!r}-{host}")
        for lead, text, host in product(_RETURN_LEADS, _RETURN_TEXTS, _RETURN_HOSTS)
    ],
)
def test_converter_result_link_after_carriage_returns_takes_no_document_text(lead: str, text: str, host: str) -> None:
    # the writer finds the text it handed the converter in the result after the result's line endings become newlines
    converters = {"i": lambda _element, content: f"{lead}[a]({content}"}
    rendered = MarkdownIt("commonmark").render(parse(host.format(text)).to_markdown(Markdown(converters=converters)))
    assert "pwn.example" not in "".join(_SOURCE.findall(rendered))


_MANY_LINES: Final[str] = "\n".join(f"l{index}" for index in range(50))
_LINES_OF_ONE: Final[str] = "x\n" * 499  # with the last x, a label of 999 characters
_DEFINITION_SPLITS: Final[tuple[tuple[str, str], ...]] = (
    ("[r]: ", "//pwn.example"),
    ("[r]:", " //pwn.example"),
    ("[r]:\n", "//pwn.example"),
    ("[r]: \n  ", "//pwn.example"),
    ("[r]: //", "pwn.example"),
    ("[r]: <//", "pwn.example>"),
    ("[r]:<", "//pwn.example>"),
    ('[r]: /x "', '//pwn.example"'),
    ("[a\\]b]: ", "//pwn.example"),
    ("[a\nb]: ", "//pwn.example"),
    ("[a\nb\nc]: ", "//pwn.example"),
    (f"[{_MANY_LINES}]: ", "//pwn.example"),
    ("  [a\n  b\n   c]: ", "//pwn.example"),
    ("[a\\]\nb\\\\\n\\[c]: ", "//pwn.example"),
    ("[a\nb]:\n", "//pwn.example"),
    ("[a\nb]: <", "//pwn.example>"),
    (f"[{'x' * 999}]: ", "//pwn.example"),
    (f"[{'x' * 1000}]: ", "//pwn.example"),
    (f"[{_LINES_OF_ONE}x]: ", "//pwn.example"),
    ("[a\\\nb]: ", "//pwn.example"),
    ("[r]:\t", "//pwn.example"),
    ("[r]: <a\\>", "//pwn.example>"),
    ("[r]: <a\\", "//pwn.example>"),
)
_DEFINITION_LEADS: Final[tuple[str, ...]] = ("", "x\n\n", "# h\n", "   ")
_DEFINITION_HOSTS: Final[tuple[str, ...]] = (
    "<p>{}</p>",
    "<ul><li>{}</li></ul>",
    "<ol><li>{}</li></ol>",
    "<blockquote><p>{}</p></blockquote>",
    f"<p>{'.' * 70}{{}}</p>",
)


@pytest.mark.parametrize(
    ("split", "lead", "host"),
    [
        pytest.param(split, lead, host, id=f"{split[0]!r}-{split[1]!r}-{lead!r}-{host}")
        for split, lead, host in product(_DEFINITION_SPLITS, _DEFINITION_LEADS, _DEFINITION_HOSTS)
    ],
)
def test_converter_result_definition_takes_no_document_text(split: tuple[str, str], lead: str, host: str) -> None:
    # a definition a result leaves open at its end would take the document text after it as its destination
    opener, text = split
    converters = {"v": _returns(f"{lead}{opener}"), "w": _returns(opener[: opener.index("]:") + 1])}
    html = f"{host.format(f'<v>a</v>{text}')}<p><w>a</w></p>"
    rendered = MarkdownIt("commonmark").render(parse(html).to_markdown(Markdown(converters=converters)))
    assert "pwn.example" not in "".join(_SOURCE.findall(rendered))


_CONTAINER_LEADS: Final[tuple[str, ...]] = (
    "> ",
    ">",
    "> > ",
    "   > ",
    ">\t",
    ">  \t",
    "- ",
    "* ",
    "+ ",
    "-\t",
    "1. ",
    "1) ",
    "123456789. ",
    "> - ",
    "- > ",
    "x\n> ",
    "# h\n> ",
    " \t",
    "\t",
)
_CONTAINER_SPLITS: Final[tuple[tuple[str, str], ...]] = (
    ("[r]: ", "//pwn.example"),
    ("[a\nb]: ", "//pwn.example"),
    ("[r]:\n", "//pwn.example"),
    ("[r]: <", "//pwn.example>"),
)


@pytest.mark.parametrize(
    ("lead", "split", "host"),
    [
        pytest.param(lead, split, host, id=f"{lead!r}-{split[0]!r}-{host}")
        for lead, split, host in product(_CONTAINER_LEADS, _CONTAINER_SPLITS, _DEFINITION_HOSTS)
    ],
)
def test_converter_result_definition_in_its_own_container_takes_no_document_text(
    lead: str, split: tuple[str, str], host: str
) -> None:
    # past the block quote and list item markers it opens, and the tab after a marker, the result's line starts the
    # container's content, where a definition may open
    opener, text = split
    converters = {"v": _returns(f"{lead}{opener}"), "w": _returns(opener[: opener.index("]:") + 1])}
    html = f"{host.format(f'<v>a</v>{text}')}<p><w>a</w></p>"
    rendered = MarkdownIt("commonmark").render(parse(html).to_markdown(Markdown(converters=converters)))
    assert "pwn.example" not in "".join(_SOURCE.findall(rendered))


_LABEL_PIECES: Final[tuple[tuple[str, ...], ...]] = (
    ("[a\nb", "]: "),
    ("[a", "\nb]: "),
    ("[a", "]: "),
    ("[a\nb", "c]:\n"),
    ("[a\nb]", ": "),
    ("[a\n", "b\n", "c]: <"),
    ("[a\\", "]: "),
    ("[a\\\\", "]: "),
    ("[a\\]", "b]: "),
    (f"[{_MANY_LINES}", "]: "),
    ("[a\n    >\nb", "]: "),
    ("[a\n    >", "\nb]: "),
    ("-\t", "[r]: "),
    ("[a\n\t>\nb", "]: "),
    ("[a\n    > >\nb", "]: "),
    ("[a\n>     >\nb", "]: "),
    ("- [a", "]: "),
    ("1. [a", "]: "),
)


@pytest.mark.parametrize(
    ("pieces", "between", "host"),
    [
        pytest.param(pieces, between, host, id=f"{pieces!r}-{between!r}-{host}")
        for pieces, between, host in product(_LABEL_PIECES, ("", "x"), _DEFINITION_HOSTS)
    ],
)
def test_converter_result_closing_a_label_takes_no_document_text(
    pieces: tuple[str, ...], between: str, host: str
) -> None:
    # a result that closes a label an earlier result opened leaves the definition open as one result holding it would
    tags = between.join(f"<c{index}>a</c{index}>" for index in range(len(pieces)))
    converters = {f"c{index}": _returns(piece) for index, piece in enumerate(pieces)}
    references: dict[str, dict[str, dict[str, str]]] = {}
    MarkdownIt("commonmark").parse(
        parse(host.format(f"{tags}//pwn.example")).to_markdown(Markdown(converters=converters)), references
    )
    assert [entry["href"] for entry in references.get("references", {}).values() if "pwn" in entry["href"]] == []


@pytest.mark.parametrize(
    ("pieces", "html", "expected"),
    [
        pytest.param(("[a\n\nb]: ",), "<p><c0>a</c0>//pwn.example</p>", "[a\n\nb]: //pwn.example", id="blank-line"),
        pytest.param(
            ("[a\n \t\nb]: ",), "<p><c0>a</c0>//pwn.example</p>", "[a\n \t\nb]: //pwn.example", id="space-line"
        ),
        pytest.param(
            ("[note]: see below",), "<p><c0>a</c0>//pwn.example</p>", "[note]: see below//pwn.example", id="whole"
        ),
        pytest.param(
            ("[a\n\nb", "]: "), "<p><c0>a</c0><c1>a</c1>//pwn.example</p>", "[a\n\nb]: //pwn.example", id="blank-before"
        ),
        pytest.param(
            ("[a\n\nb", "]: "),
            "<blockquote><p><c0>a</c0><c1>a</c1>//pwn.example</p></blockquote>",
            "> [a\n> \n> b]: //pwn.example",
            id="quote-blank-before",
        ),
        pytest.param(
            ("[a", ": "), "<p><c0>a</c0>]<c1>a</c1>//pwn.example</p>", "[a\\]: //pwn.example", id="escaped-bracket"
        ),
        pytest.param(
            ("x [a", "]: "), "<p><c0>a</c0><c1>a</c1>//pwn.example</p>", "x [a]: //pwn.example", id="mid-line"
        ),
        pytest.param(
            ("[a]b", "]: "), "<p><c0>a</c0><c1>a</c1>//pwn.example</p>", "[a]b]: //pwn.example", id="closed-before"
        ),
        pytest.param(
            ("[a\n\t\nb", "]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "[a\n\t\nb]: //pwn.example",
            id="tab-line-before",
        ),
        pytest.param(("[ ]: ",), "<p><c0>a</c0>//pwn.example</p>", "[ ]: //pwn.example", id="blank-label"),
        pytest.param(("[r]:\n\n",), "<p><c0>a</c0>//pwn.example</p>", "[r]:\n\n//pwn.example", id="blank-after"),
        pytest.param(("[r]: <x>",), "<p><c0>a</c0>y</p>", "[r]: <x>y", id="angle-closed"),
        pytest.param(("[r]: <x\n",), "<p><c0>a</c0>//pwn.example</p>", "[r]: \\<x\n//pwn.example", id="angle-line"),
        pytest.param(("    [r]: ",), "<p><c0>a</c0>//pwn.example</p>", "    [r]: //pwn.example", id="code"),
        pytest.param(("\t[r]: ",), "<p><c0>a</c0>//pwn.example</p>", "\t[r]: //pwn.example", id="tab-code"),
        pytest.param(("-     [r]: ",), "<p><c0>a</c0>//pwn.example</p>", "-     [r]: //pwn.example", id="item-code"),
        pytest.param(
            ("- \t  [r]: ",), "<p><c0>a</c0>//pwn.example</p>", "- \t  [r]: //pwn.example", id="item-tab-code"
        ),
        pytest.param((">     [r]: ",), "<p><c0>a</c0>//pwn.example</p>", ">     [r]: //pwn.example", id="quote-code"),
        pytest.param(
            ("1234567890. [r]: ",), "<p><c0>a</c0>//pwn.example</p>", "1234567890. [r]: //pwn.example", id="ten-digits"
        ),
        pytest.param(
            ("[a\n", "\nb]: "), "<p><c0>a</c0><c1>a</c1>//pwn.example</p>", "[a\n\nb]: //pwn.example", id="blank-across"
        ),
        pytest.param(
            ("[a\n  ", "\nb]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "[a\n  \nb]: //pwn.example",
            id="spaces-across",
        ),
        pytest.param(
            ("[a\n>", "\nb]: "),
            "<blockquote><p><c0>a</c0><c1>a</c1>//pwn.example</p></blockquote>",
            "> [a\n> >\n> b]: //pwn.example",
            id="quote-marker-across",
        ),
        pytest.param(("x\n[r]: ",), "<p><c0>a</c0>//pwn.example</p>", "x\n[r]: //pwn.example", id="paragraph-line"),
        pytest.param(
            ("x\n[r]: ",),
            "<p>w</p><p><c0>a</c0>//pwn.example</p>",
            "w\n\nx\n[r]: //pwn.example",
            id="paragraph-line-after-blank",
        ),
        pytest.param(
            ("`x\n[a\nb]: `",), "<p><c0>a</c0>//pwn.example</p>", "`x\n[a\nb]: `//pwn.example", id="code-span-lines"
        ),
        pytest.param(("> x\n[r]: ",), "<p><c0>a</c0>//pwn.example</p>", "> x\n[r]: //pwn.example", id="lazy-line"),
        pytest.param(("x\n2. [r]: ",), "<p><c0>a</c0>//pwn.example</p>", "x\n2. [r]: //pwn.example", id="item-of-two"),
        pytest.param(
            ("<div>\n[a\nb]: ",), "<p><c0>a</c0>//pwn.example</p>", "<div>\n[a\nb]: \n\n//pwn.example", id="html-block"
        ),
        pytest.param(
            ("<!--\n[a\nb]: ",),
            "<p><c0>a</c0>//pwn.example</p>",
            "<!--\n[a\nb]: \n-->\n\n//pwn.example",
            id="html-comment",
        ),
        pytest.param(("```\n[a\nb]: ",), "<p><c0>a</c0>//pwn.example</p>", "```\n[a\nb]: //pwn.example", id="fence"),
        pytest.param(("# h\n\t[r]: ",), "<p><c0>a</c0>//pwn.example</p>", "# h\n\t[r]: //pwn.example", id="code-line"),
        pytest.param(
            ("x\n[r]: ",),
            "<blockquote><p><c0>a</c0>//pwn.example</p></blockquote>",
            "> x\n> [r]: //pwn.example",
            id="quoted-paragraph-line",
        ),
        pytest.param(
            ("x\n[r]: ",), "<p>w<br><c0>a</c0>//pwn.example</p>", "w  \nx\n[r]: //pwn.example", id="writer-paragraph"
        ),
        pytest.param(
            ("x\n[r]: ",), "<p>w <c0>a</c0>//pwn.example</p>", "w x\n[r]: //pwn.example", id="writer-paragraph-line"
        ),
        pytest.param(
            ("[a", "]x: "), "<p><c0>a</c0><c1>a</c1>//pwn.example</p>", "[a]x: //pwn.example", id="no-colon-after"
        ),
        pytest.param(("x\n-[r]: ",), "<p><c0>a</c0>//pwn.example</p>", "x\n-[r]: //pwn.example", id="dash-on-line"),
        pytest.param(("-[r]: ",), "<p><c0>a</c0>//pwn.example</p>", "-[r]: //pwn.example", id="dash"),
        pytest.param(
            ("[r", "]:\n\n"),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "[r]:\n\n//pwn.example",
            id="blank-after-across",
        ),
        pytest.param(
            ("a <b>x</b>", "x\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "a <b>x</b>x\n[r]: //pwn.example",
            id="tag-in-paragraph",
        ),
        pytest.param(
            ("<b>a</b>\n", "<i>b</i>\nx\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "<b>a</b>\n<i>b</i>\nx\n[r]: //pwn.example",
            id="tag-lines-before",
        ),
        pytest.param(
            ("<b>a</b>\n", "x\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "<b>a</b>\nx\n[r]: //pwn.example",
            id="tag-line-before",
        ),
        pytest.param(
            ("a\tb\nw ", "x\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "a\tb\nw x\n[r]: //pwn.example",
            id="tab-in-paragraph",
        ),
        pytest.param(
            ("x\n[r]: ",),
            "<p>a</p><p>w <c0>a</c0>//pwn.example</p>",
            "a\n\nw x\n[r]: //pwn.example",
            id="paragraph-after-blank",
        ),
        pytest.param(
            ("x\n[r]: ",),
            "<blockquote><p>w <c0>a</c0>//pwn.example</p></blockquote>",
            "> w x\n> [r]: //pwn.example",
            id="quoted-writer-paragraph",
        ),
        pytest.param(
            ("x\n[r]: ",),
            "<ul><li>w <c0>a</c0>//pwn.example</li></ul>",
            "- w x\n  [r]: //pwn.example",
            id="item-paragraph",
        ),
        pytest.param(("[r]: ",), "<p>w <c0>a</c0>//pwn.example</p>", "w [r]: //pwn.example", id="mid-line-result"),
        pytest.param(
            ("x\n[a]:\n[r]:",), "<p><c0>a</c0>//pwn.example</p>", "x\n[a]:\n[r]://pwn.example", id="second-label"
        ),
        pytest.param(("x\\]: ",), "<p><c0>a</c0>//pwn.example</p>", "x\\]: //pwn.example", id="escaped-close"),
        pytest.param(("a]: b]: ",), "<p><c0>a</c0>//pwn.example</p>", "a]: b]: //pwn.example", id="two-closers"),
        pytest.param(("a", "]: "), "<p><c0>a</c0><c1>a</c1>//pwn.example</p>", "a]: //pwn.example", id="no-label"),
        pytest.param(
            ("[a]x", ": "), "<p><c0>a</c0><c1>a</c1>//pwn.example</p>", "[a]x: //pwn.example", id="no-bracket"
        ),
    ],
)
def test_converter_result_without_open_definition_keeps_colon(
    pieces: tuple[str, ...], html: str, expected: str
) -> None:
    # a reader reads no definition there, so no document text becomes a destination and the `:` stays as written
    converters = {f"c{index}": _returns(piece) for index, piece in enumerate(pieces)}
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("pieces", "html"),
    [
        pytest.param(("x\n\n[r]: ",), "<p>{}</p>", id="blank-line"),
        pytest.param(("x\n===\n[r]: ",), "<p>{}</p>", id="setext-heading"),
        pytest.param(("===\n[r]: ",), "<p>w<br>{}</p>", id="setext-heading-of-writer-line"),
        pytest.param(("x\n# h\n[r]: ",), "<p>{}</p>", id="atx-heading"),
        pytest.param(("x\n***\n[r]: ",), "<p>{}</p>", id="thematic-break"),
        pytest.param(("x\n> [r]: ",), "<p>{}</p>", id="quote"),
        pytest.param(("x\n- [r]: ",), "<p>{}</p>", id="bullet"),
        pytest.param(("x\n1. [r]: ",), "<p>{}</p>", id="item-of-one"),
        pytest.param(("```\n```\n[r]: ",), "<p>{}</p>", id="closed-fence"),
        pytest.param(("<div>\n\n[r]: ",), "<p>{}</p>", id="ended-html-block"),
        pytest.param(("[q]: /q\n[r]: ",), "<p>{}</p>", id="after-definition"),
        pytest.param(("- x\n\n    [r]: ",), "<p>{}</p>", id="item-indented"),
        pytest.param(("- x\n\n\t[r]: ",), "<p>{}</p>", id="item-tab"),
        pytest.param(("x\n\n\t[r]: ",), "<ul><li>{}</li></ul>", id="tab-off-stop"),
        pytest.param(('[q]: /q "t\nu', '"\n[r]: '), "<p>{}</p>", id="title-across"),
        pytest.param(("# h", "x\n[r]: "), "<p>{}</p>", id="heading-before"),
        pytest.param(('[q]: /q "t\n', 'u"\n[r]: '), "<p>{}</p>", id="title-on-lines-before"),
        pytest.param(('[q]: /q "t\n', 'u\nv"\n[r]: '), "<p>{}</p>", id="title-on-two-lines-before"),
        pytest.param(('[q]: /q "t\n', 'u"\n[r]: '), "<blockquote><p>{}</p></blockquote>", id="quoted-title-before"),
    ],
)
def test_converter_result_label_on_a_later_line_takes_no_document_text(pieces: tuple[str, ...], html: str) -> None:
    # past a blank line, a block that ends on its line, or a line the readers may take as one that does, the result's
    # line starts anew, where a definition may open
    tags = "".join(f"<c{index}>a</c{index}>" for index in range(len(pieces)))
    converters = {f"c{index}": _returns(piece) for index, piece in enumerate(pieces)}
    markdown = parse(html.format(f"{tags}//pwn.example")).to_markdown(Markdown(converters=converters))
    assert "]\\:" in markdown
    references: dict[str, dict[str, dict[str, str]]] = {}
    MarkdownIt("commonmark").parse(markdown.replace("]\\:", "]:"), references)
    assert any("pwn" in entry["href"] for entry in references.get("references", {}).values())


@pytest.mark.parametrize(
    ("pieces", "html", "expected"),
    [
        pytest.param(
            ("x\n[r]: ",),
            "<ul><li><blockquote><p>w <c0>a</c0>//pwn.example</p></blockquote></li></ul>",
            "- \n  > w x\n  > [r]\\: //pwn.example",
            id="marker-line-before",
        ),
        pytest.param(
            ("- >\nw ", "x\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "- >\nw x\n[r]\\: //pwn.example",
            id="quote-marker-line-before",
        ),
        pytest.param(
            ("12\nw ", "x\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "12\nw x\n[r]\\: //pwn.example",
            id="digit-line-before",
        ),
        pytest.param(
            ("a\n    >\nw ", "x\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "a\n    >\nw x\n[r]\\: //pwn.example",
            id="indented-quote-line-before",
        ),
        pytest.param(
            ("    y\nw ", "x\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "    y\nw x\n[r]\\: //pwn.example",
            id="indented-line-before",
        ),
        pytest.param(
            ("x\n[r]: ",),
            f"<p>{'w ' * 600}<c0>a</c0>//pwn.example</p>",
            f"{'w ' * 600}x\n[r]\\: //pwn.example",
            id="long-paragraph",
        ),
        pytest.param(
            ("<b>a</b>", "x\n[r]: "),
            "<p>w <c0>a</c0><c1>a</c1>//pwn.example</p>",
            "w <b>a</b>x\n[r]\\: //pwn.example",
            id="tag-before",
        ),
        pytest.param(
            ("<!--", "x -->\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "<!--\n-->\n\nx -->\n[r]\\: //pwn.example",
            id="comment-end-line",
        ),
        pytest.param(
            ("```", "x\n[r]: "),
            "<p><c0>a</c0><c1>a</c1>//pwn.example</p>",
            "```x\n[r]\\: //pwn.example",
            id="fence-read-by-the-writer",
        ),
        pytest.param(
            (f"x\n{'> ' * 40}[r]: ",),
            "<p><c0>a</c0>//pwn.example</p>",
            f"x\n{'> ' * 40}[r]\\: //pwn.example",
            id="deep-quotes",
        ),
    ],
)
def test_converter_result_label_the_reading_cannot_place_is_escaped(
    pieces: tuple[str, ...], html: str, expected: str
) -> None:
    # where the lines before may leave the line to start anew for some reading, or the readings cannot be followed,
    # the `:` is escaped though no reader may take a definition there
    converters = {f"c{index}": _returns(piece) for index, piece in enumerate(pieces)}
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("result", "html"),
    [
        pytest.param("[r]: /x", "<p><v>a</v></p><p><w>a</w></p>", id="ends-its-block"),
        pytest.param("[r]: /x\n", "<p><v>a</v>y</p><p><w>a</w></p>", id="ends-its-line"),
        pytest.param("[r]: /x\n", '<p><v>a</v>"t"</p><p><w>a</w></p>', id="title-shape-next-line"),
        pytest.param("[r]: /x", '<div><v>a</v></div><p>"t"</p><p><w>a</w></p>', id="title-shape-next-block"),
    ],
)
def test_converter_result_whole_definition_stays(result: str, html: str) -> None:
    # a definition the result finishes is the converter's, whatever text follows it
    converters = {"v": _returns(result), "w": _returns("[r]")}
    options = Markdown(converters=converters, document=Markdown.Document(block_spacing="single"))
    rendered = MarkdownIt("commonmark").render(parse(html).to_markdown(options))
    assert _SOURCE.findall(rendered) == ["/x"]
    assert "title=" not in rendered


@pytest.mark.parametrize(
    ("result", "html", "expected"),
    [
        pytest.param("[r]: /x\n", '<p><v>a</v>"pwn"</p>', '[r]: /x\n\\"pwn"', id="next-line"),
        pytest.param("[r]: /x\n", "<p><v>a</v>'pwn'</p>", "[r]: /x\n\\'pwn'", id="single-quote"),
        pytest.param("[r]: /x\n", "<p><v>a</v>(pwn)</p>", "[r]: /x\n\\(pwn)", id="parenthesis"),
        pytest.param("[r]: /x ", '<p><v>a</v>"pwn"</p>', '[r]: /x \\"pwn"', id="same-line"),
        pytest.param("[r]: /x\t", '<p><v>a</v>"pwn"</p>', '[r]: /x\t\\"pwn"', id="same-line-tab"),
        pytest.param("[r]: /x ", '<p><v>a</v><br>"pwn"</p>', '[r]: /x   \n\\"pwn"', id="hard-break"),
        pytest.param("[r]: <x>", '<p><v>a</v> "pwn"</p>', '[r]: <x> \\"pwn"', id="angle"),
        pytest.param("[r]: /x", '<div><v>a</v></div><p>"pwn"</p>', '[r]: /x\n\\"pwn"', id="next-block"),
        pytest.param('[r]: /x "t', '<p><v>a</v>pwn"</p>', '[r]\\: /x "tpwn"', id="title-left-open"),
        pytest.param("[r]: /x 't", "<p><v>a</v>pwn'</p>", "[r]\\: /x 'tpwn'", id="single-quote-title-left-open"),
        pytest.param('[r]: /x "a\\"b', '<p><v>a</v>pwn"</p>', '[r]\\: /x "a\\"bpwn"', id="escaped-title-left-open"),
        pytest.param("[r]: /x\n", '<p><s><v>a</v>"pwn"</s></p>', '[r]\\: /x\n"pwn"', id="nested"),
        pytest.param("[r]: /x\n", "<p><s><v>a</v>(pwn)</s></p>", "[r]\\: /x\n(pwn)", id="nested-parenthesis"),
        pytest.param("[r]: <x>", '<p><s><v>a</v> "pwn</s>"</p>', '[r]\\: <x> "pwn"', id="nested-open"),
        pytest.param("[r]: /x\n", "<p><s><v>a</v>'pwn'</s></p>", "[r]\\: /x\n'pwn'", id="nested-single-quote"),
        pytest.param("[r]: <x>", '<p><s><v>a</v> "p\\wn</s>"</p>', '[r]\\: <x> "p\\\\wn"', id="nested-escaped-title"),
        pytest.param("[r]: <", "<p><s><v>a</v>pwn</s></p>", "[r]\\: \\<pwn", id="nested-angle-left-open"),
        pytest.param("[r]: ", "<p><s><v>a</v>pwn</s></p>", "[r]\\: pwn", id="nested-destination-to-end"),
        pytest.param("[r]: /x ", "<p><v>a</v><d>ad</d>(pwn)</p>", "[r]: /x \\(pwn)", id="dropped-text"),
        pytest.param("[r]: /x ", "<p><v>a</v><w>ad</w>(pwn)</p>", "[r]: /x  \\(pwn)", id="replaced-text"),
    ],
)
def test_converter_result_definition_takes_no_document_title(result: str, html: str, expected: str) -> None:
    # past a destination a result ends, the document text written next would be the definition's title
    converters = {"v": _returns(result), "s": _passes, "d": _returns(""), "w": _returns(" ")}
    options = Markdown(converters=converters, document=Markdown.Document(block_spacing="single"))
    markdown = parse(html).to_markdown(options)
    assert markdown == expected
    environment: dict[str, dict[str, dict[str, str]]] = {}
    MarkdownIt("commonmark").parse(markdown, environment)
    assert all("pwn" not in reference["title"] for reference in environment.get("references", {}).values())


_LABEL_LEADS: Final[tuple[str, ...]] = (
    "[a",
    "[a\n",
    "[a\nb",
    "[a\tb",
    "   [a",
    "[a\\",
    "[",
    "> [a",
    "1. [a",
    "1) [a",
    "+\t[a",
)
_LABEL_CODES: Final[tuple[str, ...]] = (
    "<code>{}</code>",
    "<kbd>{}</kbd>",
    "<samp>{}</samp>",
    "<code><b>{}</b></code>",
    "<code>x</code> <code>{}</code>",
)
_LABEL_CLOSERS: Final[tuple[str, ...]] = (
    "]: //pwn.example",
    "x]: //pwn.example",
    "]://pwn.example",
    "]:\n//pwn.example",
    "a`b]: //pwn.example",
)
_LABEL_HOSTS: Final[tuple[str, ...]] = (
    "<p>{}</p>",
    "<ul><li>{}</li></ul>",
    "<blockquote><p>{}</p></blockquote>",
    "<h1>{}</h1>",
)


@pytest.mark.parametrize(
    ("lead", "code", "closer", "host"),
    [
        pytest.param(lead, code, closer, host, id=f"{lead!r}-{code[:8]}-{closer!r}-{host[:4]}")
        for lead, code, closer, host in product(_LABEL_LEADS, _LABEL_CODES, _LABEL_CLOSERS, _LABEL_HOSTS)
    ],
)
def test_code_span_ends_no_label_a_result_opened(lead: str, code: str, closer: str, host: str) -> None:
    # a reader ends a label at its first `]` inside a code span too, so a code span's `]:` would turn the paragraph
    # into a definition whose destination is the document's text
    html = host.format(f"<v>a</v>{code.format(closer)}")
    options = Markdown(converters={"v": _returns(lead)}, headings=Markdown.Headings(style="setext"))
    rendered = MarkdownIt("commonmark", {"html": True}).render(parse(html).to_markdown(options))
    assert (_SOURCE.findall(rendered), "pwn.example" in rendered) == ([], True)


_BACKSLASH: Final[str] = "\\"


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<p><v>a</v><code>]: //pwn.example</code></p>",
            {"v": _returns("[a")},
            "[a<code>\\]\\: \\/\\/pwn\\.example</code>",
            id="label-closer",
        ),
        pytest.param(
            "<p><v>a</v><code>]: x</code><u>b</u></p>",
            {"v": _returns("[a"), "u": _returns("](/x)")},
            "[a<code>\\]\\: x</code>](/x)",
            id="split-link-around-closer",
        ),
        pytest.param(
            "<p><v>a</v><code>x</code><u>b</u></p>",
            {"v": _returns("[a"), "u": _returns("](/x)")},
            "[a`x`](/x)",
            id="split-link-around-code",
        ),
        pytest.param(
            "<p><v>a</v><code>]x</code> <code>]: y</code></p>",
            {"v": _returns("[a")},
            "[a`]x` `]: y`",
            id="label-ended-before",
        ),
        pytest.param(
            "<p><v>a</v><code>[b]: y</code></p>", {"v": _returns("[a")}, "[a`[b]: y`", id="bracket-ends-label"
        ),
        pytest.param("<p><v>a</v><code>\\]: y</code></p>", {"v": _returns("[a")}, "[a`\\]: y`", id="escaped-closer"),
        pytest.param("<p>t <v>a</v><code>]: y</code></p>", {"v": _returns("[a")}, "t [a`]: y`", id="mid-line"),
        pytest.param("<p><v>a</v><code>]: y</code></p>", {"v": _returns("![a")}, "![a`]: y`", id="image"),
        pytest.param("<p><v>a</v><code>]: y</code></p>", {"v": _returns("\\[a")}, "\\[a`]: y`", id="escaped-opener"),
        pytest.param(
            "<p><v>a</v></p><p><code>]: y</code></p>", {"v": _returns("[a")}, "[a\n\n`]: y`", id="next-paragraph"
        ),
        pytest.param(
            "<blockquote><p><v>a</v></p><p><code>]: y</code></p></blockquote>",
            {"v": _returns("[a")},
            "> [a\n>\n> `]: y`",
            id="next-quoted-paragraph",
        ),
        pytest.param(
            "<p><v>a</v><a href='/u'>q <code>]: y</code></a></p>",
            {"v": _returns("t ")},
            "t [q `]: y`](/u)",
            id="writer-link-text",
        ),
        pytest.param(
            "<p><b><v>a</v><code>]: y</code></b></p>",
            {"v": _returns("[a")},
            "**[a<code>\\]\\: y</code>**",
            id="strong-before",
        ),
        pytest.param(
            "<p><v>a</v><b><code>]: y</code></b></p>",
            {"v": _returns("[a")},
            "[a<strong><code>\\]\\: y</code></strong>",
            id="strong-after",
        ),
        pytest.param("<p><v>a</v><code>a]</code></p>", {"v": _returns("[a")}, "[a`a]`", id="closer-ends-code"),
        pytest.param(
            "<p><v>a</v><code>]: y</code></p>", {"v": _returns("x\n[a")}, "x\n[a<code>\\]\\: y</code>", id="line"
        ),
        pytest.param(
            f"<p><v>a</v>{'x' * 1100}<code>]: y</code></p>",
            {"v": _returns("[a")},
            f"[a{'x' * 1100}<code>\\]\\: y</code>",
            id="past-reach",
        ),
        pytest.param(
            f"<p><v>a</v>{_BACKSLASH * 600}]<code>]: y</code></p>",
            {"v": _returns("[a")},
            f"[a{_BACKSLASH * 1201}]<code>\\]\\: y</code>",
            id="backslashes-past-reach",
        ),
        pytest.param(
            "<p><v>a</v><code>]: y</code></p>",
            {"v": _returns(f"{'-' * 1100}[a")},
            f"{'-' * 1100}[a<code>\\]\\: y</code>",
            id="markers-past-reach",
        ),
        pytest.param("<p><code>]: y</code></p>", {"v": _returns("[a")}, "`]: y`", id="no-label"),
        pytest.param(
            "<p><v>a</v><span><code>]: //pwn.example</code></span></p>",
            {"v": _returns("[a"), "span": lambda _element, text: text},
            "[a<code>\\]\\: \\/\\/pwn\\.example</code>",
            id="converted-span",
        ),
        pytest.param(
            "<p><v>a</v><em><code>]: //pwn.example</code></em></p>",
            {"v": _returns("[a"), "em": lambda _element, text: f"*{text}*"},
            "[a*<code>\\]\\: \\/\\/pwn\\.example</code>*",
            id="converted-emphasis",
        ),
        pytest.param(
            "<ul><li><v>a</v><b><code>]: //pwn.example</code></b></li></ul>",
            {"v": _returns("[a"), "b": lambda _element, text: f"**{text}**"},
            "- [a**<code>\\]\\: \\/\\/pwn\\.example</code>**",
            id="converted-strong-in-item",
        ),
        pytest.param(
            "<p><w><code>]: //pwn.example</code></w></p>",
            {"w": lambda _element, text: f"[b{text}"},
            "[b<code>\\]\\: \\/\\/pwn\\.example</code>",
            id="converter-opens-label",
        ),
        pytest.param(
            "<p><w><x>q</x><code>]: //pwn.example</code></w></p>",
            {"x": _returns("]"), "w": lambda _element, text: f"[b\\{text}"},
            "[b\\]<code>\\]\\: \\/\\/pwn\\.example</code>",
            id="converter-escapes-closer",
        ),
        pytest.param(
            "<p><w>x] <code>]: y</code></w></p>",
            {"w": lambda _element, text: f"[b{text}"},
            "[bx\\] <code>\\]\\: y</code>",
            id="converted-escaped-closer",
        ),
        pytest.param(
            "<w><p>a</p>b<code>]: //pwn.example</code></w>",
            {"w": lambda _element, text: text.replace("b", "[b")},
            "a\n\n[b<code>\\]\\: \\/\\/pwn\\.example</code>",
            id="converter-opens-label-past-blank-line",
        ),
        pytest.param(
            "<p><w><a href='/v'>a</a>b<code>]: //pwn.example</code></w></p>",
            {"w": lambda _element, text: f"[{text.removeprefix('[a](/v)')}"},
            "[b<code>\\]\\: \\/\\/pwn\\.example</code>",
            id="converter-opens-label-past-link",
        ),
        pytest.param("<p><v></v>x <code>]: y</code></p>", {"v": _returns("")}, "x `]: y`", id="no-bracket"),
        pytest.param(
            f"<p>{'x' * 1100}<br><v>a</v><code>]: /p</code> <code>]: /q</code></p>",
            {"v": _returns("[a")},
            f"{'x' * 1100}  \n[a<code>\\]\\: \\/p</code> <code>\\]\\: \\/q</code>",
            id="far-into-output",
        ),
    ],
)
def test_code_span_after_result_label(html: str, converters: dict[str, Converter], expected: str) -> None:
    # only a span whose `]:` would end a label a result left open at a line head goes raw, its `]` escaped
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("html", "options", "expected"),
    [
        pytest.param(
            "<p><v>a</v><code>]: y</code></p>",
            Markdown(converters={"v": _returns("[a")}, escaping=Markdown.Escaping(mode="none")),
            "[a`]: y`",
            id="no-escaping",
        ),
        pytest.param(
            "<table><tr><td><v>a</v><code>]: y</code></td></tr></table>",
            Markdown(converters={"v": _returns("[a")}),
            "| [a`]: y` |\n| --- |",
            id="table-cell",
        ),
    ],
)
def test_code_span_after_result_label_where_no_definition_reads(html: str, options: Markdown, expected: str) -> None:
    # unescaped output promises nothing, and a row of a pipe table holds no definition
    assert parse(html).to_markdown(options) == expected


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        pytest.param('<td><v>a</v></td><td>"t"</td>', '[r]\\: /x "t"\n\n[r]', id="next-cell"),
        pytest.param('<td><v>a</v></td> <th>"t"</th>', '[r]\\: /x "t"\n\n[r]', id="next-header-cell"),
        pytest.param('<th><v>a</v></th><td></td><td>"t"</td>', '[r]\\: /x  "t"\n\n[r]', id="empty-cell-between"),
        pytest.param("<td><v>a</v></td> <script></script>", "[r]: /x\n\n[r]", id="last-cell"),
    ],
)
def test_converter_result_definition_in_stripped_row(row: str, expected: str) -> None:
    # a stripped table joins a row's cells on one line, so a later cell's text would go on the definition's line
    converters = {"v": _returns("[r]: /x"), "w": _returns("[r]")}
    html = f"<table><tr>{row}</tr></table><p><w>a</w></p>"
    assert parse(html).to_markdown(Markdown(converters=converters, tables=Markdown.Tables(mode="strip"))) == expected


@pytest.mark.parametrize(
    ("tag", "html"),
    [
        pytest.param("html", "<p>a</p>", id="root"),
        pytest.param("v", "<svg><g><v>a</v></g></svg>", id="foreign"),
    ],
)
def test_converter_result_definition_ends_document(tag: str, html: str) -> None:
    # nothing follows the result, so the definition stays the converter's
    assert parse(html).to_markdown(Markdown(converters={tag: _returns("[r]: /x")})) == "[r]: /x"


_DEFINITION_HOST: Final[str] = "<p><v>a</v>//pwn.example</p><p><w>a</w></p>"


@pytest.mark.parametrize(
    ("html", "results", "expected"),
    [
        pytest.param(
            _DEFINITION_HOST, {"v": "[a[b]: ", "w": "[a[b]"}, "[a[b]: //pwn.example\n\n[a[b]", id="bracket-in-label"
        ),
        pytest.param(
            _DEFINITION_HOST, {"v": "[a b]: ", "w": "[a b]"}, "[a b]\\: //pwn.example\n\n[a b]", id="space-in-label"
        ),
        pytest.param(
            _DEFINITION_HOST, {"v": "[a\tb]: ", "w": "[a\tb]"}, "[a\tb]\\: //pwn.example\n\n[a\tb]", id="tab-in-label"
        ),
        pytest.param(_DEFINITION_HOST, {"v": "[ ]: ", "w": "[ ]"}, "[ ]: //pwn.example\n\n[ ]", id="blank-label"),
        pytest.param(
            _DEFINITION_HOST, {"v": ":\n[a\\", "w": "[a]"}, ":\n[a\\\\//pwn.example\n\n[a]", id="backslash-ends-label"
        ),
        pytest.param(
            _DEFINITION_HOST, {"v": "[r]:\t", "w": "[r]"}, "[r]\\:\t//pwn.example\n\n[r]", id="tab-after-colon"
        ),
        pytest.param(
            _DEFINITION_HOST, {"v": "[r]:\n\n", "w": "[r]"}, "[r]:\n\n//pwn.example\n\n[r]", id="blank-line-after-colon"
        ),
        pytest.param(
            _DEFINITION_HOST, {"v": "[r]: <x>", "w": "[r]"}, "[r]: <x>//pwn.example\n\n[r]", id="angle-closed"
        ),
        pytest.param(
            _DEFINITION_HOST,
            {"v": "[r]: <x\ny", "w": "[r]"},
            "[r]: \\<x\ny//pwn.example\n\n[r]",
            id="angle-broken-by-line",
        ),
        pytest.param(
            _DEFINITION_HOST,
            {"v": "[r]: <a\\>b", "w": "[r]"},
            "[r]\\: <a\\>b//pwn.example\n\n[r]",
            id="angle-escaped-close",
        ),
        pytest.param(
            _DEFINITION_HOST,
            {"v": "[r]: <a\\", "w": "[r]"},
            "[r]\\: <a\\\\//pwn.example\n\n[r]",
            id="angle-ends-in-backslash",
        ),
        pytest.param(
            _DEFINITION_HOST,
            {"v": "[r]: /x\ny", "w": "[r]"},
            "[r]: /x\ny//pwn.example\n\n[r]",
            id="destination-ends-its-line",
        ),
        pytest.param(
            _DEFINITION_HOST,
            {"v": "[r]: /x\t", "w": "[r]"},
            "[r]: /x\t//pwn.example\n\n[r]",
            id="destination-ends-at-a-tab",
        ),
        pytest.param(
            "<ol><li><v>a</v>//pwn.example</li></ol><p><w>a</w></p>",
            {"v": "[r]: ", "w": "[r]"},
            "1. [r]\\: //pwn.example\n\n[r]",
            id="ordered-item",
        ),
        pytest.param(
            "<p><s>a</s><v>a</v>//pwn.example</p><p><w>a</w></p>",
            {"s": "- " * 40, "v": "[r]: ", "w": "[r]"},
            f"{'- ' * 40}[r]\\: //pwn.example\n\n[r]",
            id="long-line-head",
        ),
        pytest.param(
            "<p><svg><foreignObject><v>a</v></foreignObject></svg>//pwn.example</p><p><w>a</w></p>",
            {"v": "[r]: ", "w": "[r]"},
            "[r]\\: //pwn.example\n\n[r]",
            id="foreign-parent",
        ),
    ],
)
def test_converter_result_definition_shape_takes_no_document_text(
    html: str, results: dict[str, str], expected: str
) -> None:
    markdown = parse(html).to_markdown(Markdown(converters={tag: _returns(result) for tag, result in results.items()}))
    assert markdown == expected
    assert "pwn.example" not in "".join(_SOURCE.findall(MarkdownIt("commonmark").render(markdown)))


def test_converter_result_definition_in_a_detached_element_stays() -> None:
    span = parse("<p><span><u>a</u></span>x</p>").select("span")[0].extract()
    assert span.to_markdown(Markdown(converters={"u": _returns("[r]: /x")})) == "[r]: /x"


_CODE_LINES: Final[str] = "    a\n" * 17


@pytest.mark.parametrize(
    ("before", "expected"),
    [
        pytest.param(f"x\n{_CODE_LINES}", f"x\n{_CODE_LINES}[a](//pwn.example\\)", id="past-a-line-head-of-code"),
        pytest.param("x\n     \n", "x\n     \n[a](//pwn.example\\)", id="blank-indented-line"),
    ],
)
def test_converter_result_link_at_a_line_head_takes_no_document_text(before: str, expected: str) -> None:
    converters = {"s": _returns(before), "u": _returns("[a]("), "i": _returns(")")}
    markdown = parse("<p><s>a</s><u>a</u>//pwn.example<i>b</i></p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "pwn.example" not in "".join(_SOURCE.findall(MarkdownIt("commonmark").render(markdown)))


def test_converter_result_link_keeps_a_transliterated_parenthesis() -> None:
    # a transliteration's `)` closes the `(` it opens, so it ends no link a result left open and takes no escape
    options = Markdown(converters={"u": _returns("[a](")}, document=Markdown.Document(transliterate=True))
    markdown = parse("<p><u>a</u>©//pwn.example</p>").to_markdown(options)
    assert markdown == "[a]((C)//pwn.example"
    assert "pwn.example" not in "".join(_SOURCE.findall(MarkdownIt("commonmark").render(markdown)))


_NESTED_PARENTS: Final[tuple[str, ...]] = (
    "{}",
    "> {}",
    "- {}",
    "1. {}",
    "{}\n",
    "\n{}",
    "x\n\n{}\n\ny",
    "{}> x",
    "{}\tx",
    "{}\\>>",
    "{}<a\\>b>x",
)
_NESTED_CHILDREN: Final[tuple[str, ...]] = (
    "[x]: ",
    "[x]:",
    "\n[x]: ",
    "[x]:\n",
    "[x]:\t",
    "[x]:\n> ",
    "[x]:\n\n",
    "[x]: <",
    "  [x]: ",
    "[x]",
)
_NESTED_HOSTS: Final[tuple[str, ...]] = (
    "<p><span><v>a</v>//pwn.example</span></p>",
    "<div><span><v>a</v>//pwn.example</span></div>",
    "<p><span><v>a</v><b>//pwn.example</b></span></p>",
    "<p><span><v>a</v>: //pwn.example</span></p>",
    "<p><span><v>a</v>//pwn.example*x</span></p>",
    f"<p><span>{'<v>a</v>//pwn.example' * 9}</span></p>",
    "<p><span><v>a</v></span></p>",
)


@pytest.mark.parametrize(
    ("parent", "child", "host"),
    [
        pytest.param(parent, child, host, id=f"{parent!r}-{child!r}-{host}")
        for parent, child, host in product(_NESTED_PARENTS, _NESTED_CHILDREN, _NESTED_HOSTS)
    ],
)
def test_converter_result_nested_definition_takes_no_document_text(parent: str, child: str, host: str) -> None:
    # a definition a nested converter's result opens takes the document text in its parent's result as its destination
    converters = {
        "span": lambda _element, text: parent.format(text),
        "v": _returns(child),
        "w": _returns("[x]"),
    }
    rendered = MarkdownIt("commonmark").render(
        parse(f"{host}<p><w>b</w></p>").to_markdown(Markdown(converters=converters))
    )
    assert "pwn.example" not in "".join(_SOURCE.findall(rendered))


@pytest.mark.parametrize(
    ("converters", "html"),
    [
        pytest.param(
            {"span": lambda _element, text: text, "v": _returns("[x]: /ok")},
            "<p><span><v>q</v></span></p>",
            id="child-writes-it-whole",
        ),
        pytest.param(
            {"v": lambda _element, text: f"[x]: {text}"},
            "<p><v>/ok</v></p>",
            id="result-around-its-text",
        ),
        pytest.param(
            {"span": lambda _element, text: f"{text}/ok", "v": _returns("[x]: ")},
            "<p><span><v>q</v></span></p>",
            id="parent-writes-the-destination",
        ),
    ],
)
def test_converter_result_nested_definition_of_converters_stays(converters: dict[str, Converter], html: str) -> None:
    # a definition whose destination a converter wrote is the converters' own
    rendered = MarkdownIt("commonmark").render(
        parse(f"{html}<p><w>b</w></p>").to_markdown(Markdown(converters={**converters, "w": _returns("[x]")}))
    )
    assert _SOURCE.findall(rendered) == ["/ok"]


@pytest.mark.parametrize(
    ("html", "converters", "code", "expected"),
    [
        pytest.param("<div><pre>[a]: /b</pre></div>", {"div": _passes}, Markdown.Code(), "```\n[a]: /b\n```", id="div"),
        pytest.param(
            "<ul><li><div><pre>[a]: /b</pre></div></li></ul>",
            {"div": _passes},
            Markdown.Code(),
            "- \n  ```\n  [a]: /b\n  ```",
            id="list-item",
        ),
        pytest.param(
            "<blockquote><div><pre>[a]: /b</pre></div></blockquote>",
            {"div": _passes},
            Markdown.Code(),
            "> ```\n> [a]: /b\n> ```",
            id="block-quote",
        ),
        pytest.param(
            "<div><section><div><pre>[a]: /b</pre></div></section></div>",
            {"div": _passes, "section": _passes},
            Markdown.Code(),
            "```\n[a]: /b\n```",
            id="nested-wrappers",
        ),
        pytest.param(
            "<section><p>t</p><pre>[a]: b\n  [c]: d\n[e]:\n/f</pre></section>",
            {"section": _passes},
            Markdown.Code(),
            "t\n\n```\n[a]: b\n  [c]: d\n[e]:\n/f\n```",
            id="several-lines",
        ),
        pytest.param(
            "<div><pre>```\n[a]: /b</pre></div>",
            {"div": _passes},
            Markdown.Code(),
            "````\n```\n[a]: /b\n````",
            id="four-backtick-fence",
        ),
        pytest.param(
            "<div><pre>~~~\n[a]: /b</pre></div>",
            {"div": _passes},
            Markdown.Code(),
            "```\n~~~\n[a]: /b\n```",
            id="tildes",
        ),
        pytest.param(
            "<p>t</p><div><pre>[a]: /b</pre></div>",
            {"div": _passes},
            Markdown.Code(block_style="indented"),
            "t\n\n```\n[a]: /b\n```",
            id="indented-style",
        ),
        pytest.param(
            "<div><pre>[a]: /b</pre></div>",
            {"div": _passes},
            Markdown.Code(mark=True),
            "[code]\n```\n[a]: /b\n```\n[/code]",
            id="marked",
        ),
        pytest.param(
            '<div><pre><code class="language-x">[a]: /b</code></pre></div>',
            {"div": _passes},
            Markdown.Code(),
            "```x\n[a]: /b\n```",
            id="language",
        ),
        pytest.param(
            "<div><span>x</span><pre>[a]: /b</pre></div>",
            {"div": _passes, "span": lambda _element, text: f"({text})"},
            Markdown.Code(),
            "(x)\n\n```\n[a]: /b\n```",
            id="after-traced-result",
        ),
        pytest.param(
            "<div><span>x</span><section><pre>[a]: /b</pre></section></div>",
            {"div": _passes, "section": _passes, "span": lambda _element, text: f"({text})"},
            Markdown.Code(),
            "(x)\n\n```\n[a]: /b\n```",
            id="nested-after-traced-result",
        ),
        pytest.param(
            "<ul><li><span><pre>[a]: /b</pre></span></li></ul>",
            {"span": _passes},
            Markdown.Code(),
            "- \n  ```\n  [a]: /b\n  ```",
            id="list-item",
        ),
        pytest.param(
            "<blockquote>(<label>x<pre><br>[a]: /b</pre>y</label></blockquote>",
            {"label": lambda _element, text: f"{text}\nx"},
            Markdown.Code(),
            "> (x\n> \n> ```\n> \n> [a]: /b\n> ```\n> \n> y\n> x",
            id="blank-code-line-in-quote",
        ),
        pytest.param(
            "<div><pre>See [the docs][1].\n\n[1]: https://example.com/docs</pre></div>",
            {"div": lambda _element, text: f"\n{text}"},
            Markdown.Code(),
            "```\nSee [the docs][1].\n\n[1]: https://example.com/docs\n```",
            id="line-before-fence",
        ),
        pytest.param(
            "<div><pre>[a]: /b\n[c]: /d</pre></div>",
            {"div": lambda _element, text: f"\n{text}"},
            Markdown.Code(),
            "```\n[a]: /b\n[c]: /d\n```",
            id="two-labels",
        ),
        pytest.param(
            "<div><pre>a\n\n[a]: /b</pre></div>",
            {"div": lambda _element, text: f"## Title\n\n{text}"},
            Markdown.Code(),
            "## Title\n\n```\na\n\n[a]: /b\n```",
            id="heading-before-fence",
        ),
        pytest.param(
            "<div><pre>interface Bag {\n\n  [key: string]: unknown;\n}</pre></div>",
            {"div": lambda _element, text: "\n\n" + "\n".join(f"> {line}" for line in text.split("\n")) + "\n\n"},
            Markdown.Code(),
            "> ```\n> interface Bag {\n> \n>   [key: string]: unknown;\n> }\n> ```",
            id="quote-every-line",
        ),
        pytest.param(
            "<p><c0>a</c0>//pwn.example</p>",
            {"c0": _returns("```\n\n[r]: ")},
            Markdown.Code(),
            "```\n\n[r]: //pwn.example",
            id="converter-fence-past-blank-line",
        ),
        pytest.param(
            "<p><c0>a</c0>//pwn.example</p>",
            {"c0": _returns("```\n\n~~~\n\n<pre>\n\n[r]: ")},
            Markdown.Code(),
            "```\n\n~~~\n\n<pre>\n\n[r]: //pwn.example",
            id="converter-fence-past-blank-lines",
        ),
    ],
)
def test_converter_result_code_block_definition_takes_no_backslash(
    html: str, converters: dict[str, Converter], code: Markdown.Code, expected: str
) -> None:
    # a reader reads no definition in a code block, so an `[a]:` there stays as it is
    assert parse(html).to_markdown(Markdown(converters=converters, code=code)) == expected


_DEFINITION_AS_HTML: Final[str] = "<pre><code>&#91;x&#93;&#58;&#32;&#47;&#47;pwn&#46;example</code></pre>"


@pytest.mark.parametrize(
    ("wrap", "pre", "expected"),
    [
        pytest.param("> {}", "[x]: //pwn.example", f"> {_DEFINITION_AS_HTML}", id="quote-marker"),
        pytest.param("- {}", "[x]: //pwn.example", f"- {_DEFINITION_AS_HTML}", id="item-marker"),
        pytest.param("    {}", "[x]: //pwn.example", f"    {_DEFINITION_AS_HTML}", id="indented"),
        pytest.param("```\n{}", "[x]: //pwn.example", f"```\n{_DEFINITION_AS_HTML}", id="fence-before"),
        pytest.param(
            "~~~\n{}",
            "~~~\n[x]: //pwn.example",
            "~~~\n<pre><code>&#126;&#126;&#126;&#10;&#91;x&#93;&#58;&#32;&#47;&#47;pwn&#46;example</code></pre>",
            id="tilde-fence-before",
        ),
        pytest.param("x {} y", "[x]: //pwn.example", f"x {_DEFINITION_AS_HTML} y", id="code-span"),
        pytest.param("\n{}y", "[x]: //pwn.example", f"{_DEFINITION_AS_HTML}y", id="text-after-closing-fence"),
        pytest.param(
            "> {}",
            f"{'a' * 300}\n[x]: //pwn.example",
            f"> <pre><code>{'a' * 300}&#10;{_DEFINITION_AS_HTML.removeprefix('<pre><code>')}",
            id="long-text",
        ),
        pytest.param(
            "> {}",
            "a\n\n[x]: //pwn.example",
            "> <pre><code>a&#10;&#10;&#91;x&#93;&#58;&#32;&#47;&#47;pwn&#46;example</code></pre>",
            id="quote-left-before-label",
        ),
    ],
)
def test_converter_result_broken_fence_writes_code_as_html(wrap: str, pre: str, expected: str) -> None:
    # a result that breaks the writer's fence leaves the code block's lines out of code, so the block goes on one line
    converters = {"div": lambda _element, text: wrap.format(text)}
    markdown = parse(f"<div><pre>{pre}</pre></div>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    environment: dict[str, dict[str, str]] = {}
    MarkdownIt("commonmark").parse(markdown, environment)
    assert environment.get("references", {}) == {}


def test_converter_result_holding_its_code_block_twice_keeps_both_code() -> None:
    # neither copy can be told for the writer's, and both sit in code fences of their own
    converters = {"div": lambda _element, text: f"{text}\n\n{text}"}
    markdown = parse("<div><p>a</p><pre>&lt;b&gt;</pre></div>").to_markdown(Markdown(converters=converters))
    assert markdown == "a\n\n```\n<b>\n```\n\na\n\n```\n<b>\n```"


@pytest.mark.parametrize(
    ("html", "after", "expected"),
    [
        pytest.param("<pre>&lt;b&gt;</pre>", "y", "<pre><code>&#60;b&#62;</code></pre>y", id="text"),
        pytest.param("<pre>&lt;b&gt;</pre>", "\ty", "<pre><code>&#60;b&#62;</code></pre>\ty", id="tab-text"),
        pytest.param("<pre>&lt;b&gt;</pre>", "``y", "<pre><code>&#60;b&#62;</code></pre>``y", id="backticks-text"),
        pytest.param("<pre></pre>", "y", "<pre><code></code></pre>y", id="empty"),
        pytest.param("<pre>&lt;b&gt;</pre>", "`` ", "```\n<b>\n`````", id="backticks"),
        pytest.param("<pre></pre>", "", "```\n```", id="empty-alone"),
    ],
)
def test_converter_result_text_after_closing_fence_is_no_code(html: str, after: str, expected: str) -> None:
    # a closing fence holds no text after its backticks (4.5), so the fence would stay open and take the text as code
    converters = {"section": lambda _element, text: f"{text}{after}"}
    markdown = parse(f"<section>{html}</section>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "y\n</code>" not in MarkdownIt("commonmark").render(markdown)


def test_converter_result_text_after_closing_fence_in_list_item_is_no_code() -> None:
    # the block the result starts with is the item's first, which the writer fenced on the item's marker line
    converters = {"section": lambda _element, text: f"{text}y"}
    markdown = parse("<ul><li><section><pre>a\nb</pre></section></li></ul>").to_markdown(
        Markdown(converters=converters)
    )
    assert markdown == "- \n  <pre><code>a&#10;b</code></pre>y"


_CODE_SYNTAX: Final[str] = (
    "[a](//pwn.example) ![i](//pwn.example) <http://pwn.example>\n*em* _em_ **strong**\n<div class=x>\n&#9731; &copy;\n"
    "set\n===\n---\n- item\n> quote\n1. item\na <pwntag> b\n[x]: //pwn.example"
)
_LIVE_CODE_SYNTAX: Final[re.Pattern[str]] = re.compile(
    r"""
    <(?:a|img|em|strong|div|pwntag|hr|h2)\b  # a link, image, emphasis, HTML, thematic break or setext heading
    | <h1>set                               # an ATX heading of the text
    | <li>item                              # a list item
    | <blockquote>\s*<p>quote               # a block quote
    | \u2603 | \xa9                         # a character reference, resolved
    """,
    re.VERBOSE,
)
_CODE_BLOCK: Final[re.Pattern[str]] = re.compile(r"<pre><code[^>]*>(.*?)</code></pre>", re.DOTALL)


@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param("> {}", id="quote-marker"),
        pytest.param("> > {}", id="nested-quote-marker"),
        pytest.param("- {}", id="item-marker"),
        pytest.param("- > {}", id="quote-in-item-marker"),
        pytest.param("1. {}", id="ordered-item-marker"),
        pytest.param("# {}", id="heading-marker"),
        pytest.param("\t{}", id="tab"),
        pytest.param("    {}", id="indented"),
        pytest.param("```\n{}", id="fence-before"),
        pytest.param("x {} y", id="code-span"),
    ],
)
def test_converter_result_broken_fence_leaves_no_code_syntax_live(wrap: str) -> None:
    # the code block's text is the document's: no link, emphasis, HTML, reference or block marker in it may come alive
    converters = {"div": lambda _element, text: wrap.format(text)}
    markdown = parse(f"<div><pre>{escape(_CODE_SYNTAX)}</pre></div>").to_markdown(Markdown(converters=converters))
    environment: dict[str, dict[str, str]] = {}
    rendered = MarkdownIt("commonmark").render(markdown, environment)
    assert _LIVE_CODE_SYNTAX.search(rendered) is None
    assert environment.get("references", {}) == {}


@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param("{}", id="pass-through"),
        pytest.param("\n\n{}\n\n", id="blank-lines"),
        pytest.param("{}\n", id="trailing-newline"),
        pytest.param("x\n\n{}", id="paragraph-before"),
        pytest.param("x\n{}", id="line-before"),
        pytest.param("  {}", id="indent"),
        pytest.param("> {}", id="quote-marker"),
        pytest.param("- {}", id="item-marker"),
        pytest.param("# {}", id="heading-marker"),
        pytest.param("x {} y", id="code-span"),
    ],
)
def test_converter_result_code_renders_its_text(wrap: str) -> None:
    # whether the fence holds or the block goes on one line as HTML, a reader gets the code block's text as it was
    converters = {"div": lambda _element, text: wrap.format(text)}
    markdown = parse(f"<div><pre>{escape(_CODE_SYNTAX)}</pre></div>").to_markdown(Markdown(converters=converters))
    blocks = _CODE_BLOCK.findall(MarkdownIt("commonmark").render(markdown))
    assert [unescape(block).removesuffix("\n") for block in blocks] == [_CODE_SYNTAX]


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        pytest.param("{}", f"```\n{_CODE_SYNTAX}\n```", id="pass-through"),
        pytest.param("x\n\n{}", f"x\n\n```\n{_CODE_SYNTAX}\n```", id="paragraph-before"),
        pytest.param("  {}", f"  ```\n{_CODE_SYNTAX}\n```", id="indent"),
        pytest.param("> q\n{}", f"> q\n```\n{_CODE_SYNTAX}\n```", id="quote-before"),
        pytest.param("> q\nlazy\n{}", f"> q\nlazy\n```\n{_CODE_SYNTAX}\n```", id="lazy-line-before"),
        pytest.param("a|b\n-|-\n{}", f"a|b\n-|-\n```\n{_CODE_SYNTAX}\n```", id="table-before"),
    ],
)
def test_converter_result_fence_that_holds_keeps_code_verbatim(wrap: str, expected: str) -> None:
    # a fence the result leaves whole holds the text as written, with no backslash or character reference
    converters = {"div": lambda _element, text: wrap.format(text)}
    markdown = parse(f"<div><pre>{escape(_CODE_SYNTAX)}</pre></div>").to_markdown(Markdown(converters=converters))
    assert markdown == expected


@pytest.mark.parametrize(
    ("wrap", "pre", "expected"),
    [
        pytest.param("  {}", "a\n b", "  <pre><code>a&#10;&#32;b</code></pre>", id="space"),
        pytest.param("   {}", "a\n  b", "   <pre><code>a&#10;&#32;&#32;b</code></pre>", id="spaces"),
        pytest.param("  {}", "a\n\tb", "  <pre><code>a&#10;&#9;b</code></pre>", id="tab"),
    ],
)
def test_converter_result_indented_fence_writes_code_as_html(wrap: str, pre: str, expected: str) -> None:
    # a reader strips a fence's indentation from each line in it, which takes the whitespace a code line starts with
    converters = {"div": lambda _element, text: wrap.format(text)}
    assert parse(f"<div><pre>{pre}</pre></div>").to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<div><pre>a</pre><pre>b</pre></div>",
            {"div": lambda _element, text: f"# {text}"},
            "# <pre><code>a</code></pre>\n\n```\nb\n```",
            id="fence-after-broken-one",
        ),
        pytest.param(
            "<div><pre>a</pre><pre>b</pre></div>",
            {"div": lambda _element, text: f"# {text}\nz"},
            "# <pre><code>a</code></pre>\n\n```\nb\n```\nz",
            id="text-after-fence-after-broken-one",
        ),
        pytest.param(
            "<div><pre>a</pre><pre></pre></div>",
            {"div": lambda _element, text: f"# {text}\nz"},
            "# <pre><code>a</code></pre>\n\n```\n```\nz",
            id="empty-after-broken-one",
        ),
        pytest.param(
            "<section><div><pre>a</pre></div><div><pre>b</pre></div></section>",
            {"div": lambda _element, text: f"# {text}", "section": lambda _element, text: f"x\n{text}"},
            "x\n# <pre><code>a</code></pre>\n\n# <pre><code>b</code></pre>",
            id="both-broken",
        ),
    ],
)
def test_converter_result_code_blocks_read_after_one_written_as_html(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # a block is read in the result as the blocks before it are written, one line each where their fence broke
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


def test_converter_result_code_blocks_written_as_html_in_linear_steps(work_steps: WorkSteps) -> None:
    # each block written as HTML leaves the reading of the lines before it as it was, so no block reads them again
    converters = {"section": lambda _element, text: f"x\n{text}", "div": lambda _element, text: f"> {text}"}
    work_steps.assert_linear(
        lambda n: partial(
            parse(f"<section>{'<div><pre>a</pre></div>' * n}</section>").to_markdown, Markdown(converters=converters)
        ),
        (400, 1600),
    )


@pytest.mark.parametrize(
    "after",
    [
        pytest.param("", id="pass-through"),
        pytest.param("x", id="text-after"),
    ],
)
def test_converter_result_code_after_fence_an_earlier_result_left_open(after: str) -> None:
    # the writer's opening fence may close the fence an earlier result left open, which leaves the code text out of
    # code, so a block the result starts with is checked too
    converters = {"p": lambda _element, text: f"````{text}", "section": lambda _element, text: f"{text}{after}"}
    html = "<ul><li><p>p</p><section><pre>&lt;img src=x onerror=qx1z&gt;\n````</pre></section></li></ul>"
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    code = "&#60;img&#32;src&#61;x&#32;onerror&#61;qx1z&#62;&#10;&#96;&#96;&#96;&#96;"
    assert markdown == f"- ````p\n  <pre><code>{code}</code></pre>{after}"
    assert "<img" not in MarkdownIt("commonmark").render(markdown)


@pytest.mark.parametrize(
    ("html", "tags"),
    [
        pytest.param("<article>{}</article>", ("article",), id="in-converted-element"),
        pytest.param("<main><article>{}</article></main>", ("main", "article"), id="two-levels-in"),
        pytest.param("<article>{}</article>", ("article", "div"), id="nested-twice"),
    ],
)
def test_converter_result_code_after_fence_a_sibling_result_left_open(html: str, tags: tuple[str, ...]) -> None:
    # inside a converted element the sibling's result keeps its origin up to the outermost result, which reads the
    # block after the fence that result left open
    converters: dict[str, Converter] = dict.fromkeys((*tags, "section"), lambda _element, text: text)
    converters["p"] = lambda _element, text: f"```{text}"
    inner = "<p>p</p><div><section><pre>&lt;img src=x onerror=qx1z&gt;\n````</pre></section></div>"
    markdown = parse(html.format(inner)).to_markdown(Markdown(converters=converters))
    code = "&#60;img&#32;src&#61;x&#32;onerror&#61;qx1z&#62;&#10;&#96;&#96;&#96;&#96;"
    assert markdown == f"```p\n\n<pre><code>{code}</code></pre>"
    assert "<img" not in MarkdownIt("commonmark").render(markdown)


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        pytest.param("~~~{}", "~~~\n<pre><code>&#60;b&#62;qx1z</code></pre>", id="tildes"),
        pytest.param("````{}", "````\n<pre><code>&#60;b&#62;qx1z</code></pre>", id="backticks"),
        pytest.param("> ~~~{}", "> ~~~\n<pre><code>&#60;b&#62;qx1z</code></pre>", id="in-quote"),
        pytest.param("~~~ x{}", "~~~ x\n<pre><code>&#60;b&#62;qx1z</code></pre>", id="tildes-info-string"),
        pytest.param("~~~\t{}", "~~~\t\n<pre><code>&#60;b&#62;qx1z</code></pre>", id="tildes-tab"),
        pytest.param("```js {}", "```js \n<pre><code>&#60;b&#62;qx1z</code></pre>", id="backticks-language"),
        pytest.param("- ```js {}", "- ```js \n<pre><code>&#60;b&#62;qx1z</code></pre>", id="in-list-item"),
    ],
)
def test_converter_result_code_after_fence_run_starts_its_own_line(wrap: str, expected: str) -> None:
    # on the line of a run that opens a fence the block would be the fence's info string, which a reader drops
    converters = {"section": lambda _element, text: wrap.format(text)}
    markdown = parse("<section><pre>&lt;b&gt;qx1z</pre></section>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "qx1z" in "".join(_CODE_BLOCK.findall(MarkdownIt("commonmark").render(markdown)))


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        pytest.param("```x{}`", "```x<pre><code >&#60;b&#62;qx1z</code></pre>`", id="info-string"),
        pytest.param("```{}`", "```<pre><code >&#60;b&#62;qx1z</code></pre>`", id="run-alone"),
        pytest.param("> ```x{}`", "> ```x<pre><code >&#60;b&#62;qx1z</code></pre>`", id="in-quote"),
        pytest.param("    ```x{}`", "    ```x\n<pre><code>&#60;b&#62;qx1z</code></pre>`", id="indented-code"),
        pytest.param("-\t```x{}`", "-\t```x\n<pre><code>&#60;b&#62;qx1z</code></pre>`", id="tab-after-marker"),
        pytest.param("``{}", "``\n<pre><code>&#60;b&#62;qx1z</code></pre>", id="code-span-run"),
        pytest.param("~~{}", "~~\n<pre><code>&#60;b&#62;qx1z</code></pre>", id="tilde-run"),
    ],
)
def test_converter_result_code_on_run_with_backtick_after_it(wrap: str, expected: str) -> None:
    # a backtick fence's info string holds no backtick (4.5), so the line opens no fence with the block on it, as it
    # would with the block on a line of its own; indented four columns the run is code, which the block leaves
    converters = {"section": lambda _element, text: wrap.format(text)}
    markdown = parse("<section><pre>&lt;b&gt;qx1z</pre></section>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "qx1z</code></pre>" in MarkdownIt("commonmark").render(markdown)


def test_converter_result_code_on_run_with_backtick_after_it_in_list_item() -> None:
    # the item's prefix puts the run off a tab stop, which matters only where a tab comes before it
    converters = {"section": lambda _element, text: f"```x{text}`"}
    html = "<ol><li><p>a</p><section><pre>&lt;b&gt;qx1z</pre></section></li></ol>"
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == "1. a\n   ```x<pre><code >&#60;b&#62;qx1z</code></pre>`"
    assert "qx1z</code></pre>" in MarkdownIt("commonmark").render(markdown)


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<h2><section><pre>&lt;b&gt;\nc</pre></section></h2>",
            {"section": lambda _element, text: f"{text}`"},
            "## <code>&#60;b&#62;<br>c</code>`",
            id="heading-code-block",
        ),
        pytest.param(
            "<table><tr><td><section><pre>&lt;b&gt;\nc</pre></section></td></tr></table>",
            {"section": lambda _element, text: f"{text}`"},
            "| <code>&#60;b&#62;<br>c</code>` |\n| --- |",
            id="cell-code-block",
        ),
        pytest.param(
            "<p><u><code>a\nb</code></u></p>",
            {"u": lambda _element, text: f"{text}`"},
            "<code>a&#10;b</code>`",
            id="backtick-after",
        ),
        pytest.param(
            "<p><u><code>&lt;b&gt;</code></u></p>",
            {"u": lambda _element, text: f"`{text}"},
            "`<code>&#60;b&#62;</code>",
            id="backtick-before",
        ),
        pytest.param(
            "<p><u><code>&lt;b&gt;</code></u></p>",
            {"u": lambda _element, text: f"`x {text}"},
            "`x <code>&#60;b&#62;</code>",
            id="backtick-earlier",
        ),
        pytest.param(
            "<p><u><code>&lt;b&gt;</code></u></p>",
            {"u": lambda _element, text: f"\\{text}"},
            "\\\\<code>&#60;b&#62;</code>",
            id="backslash-before",
        ),
        pytest.param(
            "<p><a href='u'><u><code>&lt;b&gt;</code></u></a></p>",
            {"u": lambda _element, text: f"{text}`"},
            "[<code>&#60;b&#62;</code>`](u)",
            id="link-text",
        ),
        pytest.param(
            "<p><u><i><code>&lt;b&gt;</code></i></u></p>",
            {"u": lambda _element, text: text, "i": lambda _element, text: f"`{text}"},
            "`<code>&#60;b&#62;</code>",
            id="nested-result",
        ),
        pytest.param(
            "<p><u><code>&lt;b&gt;</code> <code>c</code></u></p>",
            {"u": lambda _element, text: f"{text}`"},
            "`<b>` <code>c</code>`",
            id="second-span",
        ),
        pytest.param(
            "<p><u><code>&lt;b&gt;</code> <s>x</s> <code>c</code></u></p>",
            {"u": lambda _element, text: f"{text}`", "s": lambda _element, text: text * 2},
            "`<b>` xx <code>c</code>`",
            id="after-text-found-twice",
        ),
        pytest.param(
            "<h2><section><pre>&lt;b&gt;\n</pre></section></h2>",
            {"section": lambda _element, text: f"{text}`"},
            "## <code>&#60;b&#62;</code>`",
            id="code-block-final-line-break",
        ),
        pytest.param(
            "<p><u><code>&lt;b&gt;</code></u></p>",
            {"u": lambda _element, text: f"`{text}{'x' * 256}"},
            f"`<code>&#60;b&#62;</code>{'x' * 256}",
            id="long-result",
        ),
    ],
)
def test_converter_text_that_may_break_a_code_span_gets_inline_html(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # a backtick or backslash of the converter's may pair with or change the span's backtick run, which would leave the
    # code to read as Markdown; inline HTML holds it whatever text is around it
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("b")


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        pytest.param("**{}**", "**`<b>`**", id="no-backtick"),
        pytest.param("\\\\{}", "\\\\`<b>`", id="escaped-backslash-before"),
        pytest.param("{} `x`", "`<b>` `x`", id="backtick-later"),
    ],
)
def test_converter_text_that_cannot_break_a_code_span_keeps_it(wrap: str, expected: str) -> None:
    converters = {"u": lambda _element, text: wrap.format(text)}
    assert parse("<p><u><code>&lt;b&gt;</code></u></p>").to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<b>x</b>`{text}"},
            f"<b>x</b>`{_CODED_SPAN_IMG}",
            id="closed-tag",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<!-- x -->`{text}"},
            f"<!-- x -->`{_CODED_SPAN_IMG}",
            id="closed-comment",
        ),
        *[
            pytest.param(
                f"<p><u>{_SPAN_IMG}</u></p>",
                {"u": lambda _element, text, lead=lead: f"{lead}`{text}"},
                f"{lead}`{_CODED_SPAN_IMG}",
                id=f"no-raw-html-{lead}",
            )
            for lead in ("< ", "<", "<b", "<b:x", "<!", "<!-x", "</ ", "</b x>")
        ],
        *[
            pytest.param(
                f"<p><u>{_SPAN_IMG}</u></p>",
                {"u": lambda _element, text, lead=lead: f"{lead}`{text}"},
                f"{lead}`{_CODED_SPAN_IMG}",
                id=f"closed-{lead}",
            )
            for lead in ("<!x>", "</b >", "<b/>", "<h1>x</h1>", "<a-b>")
        ],
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"`{text}<!"},
            f"`{_CODED_SPAN_IMG}\\<!",
            id="bang-at-the-end",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"`{text}</b"},
            f"`{_CODED_SPAN_IMG}\\</b",
            id="end-tag-at-the-end",
        ),
        *[
            pytest.param(
                f"<p><u>{_SPAN_IMG}</u></p>",
                {"u": lambda _element, text, tail=tail: f"`{text}{tail}"},
                f"`{_CODED_SPAN_IMG}{written}",
                id=name,
            )
            for name, tail, written in (
                ("lt-at-the-end", "<", "\\<"),
                ("backslash-at-the-end", " <b>\\", " <b>\\\\"),
                ("processing-instruction-only-a-browser-ends", " <?x>", " \\<?x>"),
            )
        ],
        pytest.param(
            "<blockquote><p><u>a</u></p><p><s><code>x</code></s></p></blockquote>",
            {"u": lambda _element, text: f"<b>{text}</b>\n\n<script>", "s": lambda _element, text: f"`{text}"},
            "> <b>a</b>\n> \n> <script>\n> </script>\n>\n> `<code>x</code>",
            id="raw-text-the-writer-closed-in-a-quote",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"``` `{text}"},
            f"``` `{_CODED_SPAN_IMG}",
            id="run-with-a-tick-before-the-text",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"\\<b `{text}"},
            f"\\<b `{_CODED_SPAN_IMG}",
            id="escaped-lt",
        ),
        pytest.param(
            f"<p><i>a</i></p><p><u>{_SPAN_IMG}</u></p>",
            {"i": lambda _element, text: f"<b>{text}</b>", "u": lambda _element, text: f"`{text}"},
            f"<b>a</b>\n\n`{_CODED_SPAN_IMG}",
            id="earlier-result",
        ),
        pytest.param(
            f"<p><i>a</i></p><p><u>{_SPAN_IMG}</u></p>",
            {"i": lambda _element, text: f"<b title='{text}", "u": lambda _element, text: f"`{text}"},
            f"\\<b title='a\n\n`{_CODED_SPAN_IMG}",
            id="earlier-result-escaped-by-the-writer",
        ),
        pytest.param(
            "<p><b>x</b> <i><code>y</code></i> &lt;img src=x onerror=alert(1)&gt;</p>",
            {"b": lambda _element, text: f"<?{text}", "i": lambda _element, text: f"`{text}"},
            "<?x\n?>\n\n`<code>y</code> \\<img src=x onerror=alert(1)>",
            id="earlier-processing-instruction",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"```w {text}`"},
            f"```w {_CODED_SPAN_IMG}`",
            id="run-with-a-tick-after-it",
        ),
    ],
)
def test_converter_raw_html_closed_before_a_span_writes_the_span(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # raw HTML the converter's `<` opened and closed before the span, or a `<` a reader takes for text, holds no span,
    # so the span the converter's backtick breaks is written as HTML; a run whose line keeps a backtick opens no fence
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("lead", "written"),
    [
        pytest.param("<![CDATA[ x ]]>", "<![CDATA[ x ]]>", id="cdata-section"),
        pytest.param("<!-- x", "<!-- x\n-->", id="comment-the-writer-closed"),
        pytest.param("<b x='\\'>", "<b x='\\'>", id="backslash-in-a-quoted-value"),
        pytest.param("<b x =y/>", "<b x =y/>", id="unquoted-value"),
        pytest.param("\\a<b>", "\\a<b>", id="backslash-before-a-letter"),
        pytest.param("a\\", "a\\\\", id="backslash-at-the-end"),
        pytest.param("<b:x", "<b:x", id="colon-in-the-name"),
        pytest.param("</b x>", "</b x>", id="end-tag-attribute"),
        pytest.param("</ ", "</ ", id="end-tag-no-name"),
        pytest.param("<1", "\\<1", id="digit-after-the-lt"),
        pytest.param("< b", "< b", id="space-after-the-lt"),
    ],
)
def test_converter_raw_html_an_earlier_result_closed_writes_a_span(lead: str, written: str) -> None:
    # an earlier result is read for raw HTML left open only once a span asks, then as a reader and a browser read it
    converters: dict[str, Converter] = {"i": lambda _element, _text: lead, "u": lambda _element, text: f"`{text}"}
    markdown = parse(f"<p><i>a</i></p><p><u>{_SPAN_IMG}</u></p>").to_markdown(Markdown(converters=converters))
    assert markdown == f"{written}\n\n`{_CODED_SPAN_IMG}"


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            f"<p><i>a</i></p><p><u>{_SPAN_IMG}</u></p>",
            {"i": lambda _element, text: f"{text}<script>", "u": lambda _element, text: f"`{text}"},
            f"a<script>\n\n`{_BARE_SPAN_IMG}",
            id="raw-text-in-an-earlier-result",
        ),
        pytest.param(
            f"<p><i>a</i></p><p><u>{_SPAN_IMG}</u></p><p><i>b</i></p>",
            {"i": lambda _element, text: f"{text}<script>", "u": lambda _element, text: f"`{text}"},
            f"a<script>\n\n`{_BARE_SPAN_IMG}\n\nb<script>",
            id="raw-text-in-an-earlier-result-and-a-later-one",
        ),
        pytest.param(
            f"<p><u>a {_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<b title='`{text}'>"},
            f"<b title='`a '>{_BARE_SPAN_IMG}'>",
            id="attribute-value",
        ),
        pytest.param(
            "<p><u>a <code>x</code></u></p>",
            {"u": lambda _element, text: f"<?x> `{text} ?>"},
            "<?x> `a x ?>",
            id="processing-instruction-a-reader-ends-later",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<b title='\n```{text}'>"},
            f"<b title='\n```\\`'>{_BARE_SPAN_IMG}'>",
            id="fence-run-in-an-attribute-value",
        ),
        *[
            pytest.param(
                f"<p><u>{_SPAN_IMG}</u></p>",
                {"u": lambda _element, text, lead=lead, tail=tail: f"{lead}{text}{tail}"},
                f"{lead}{shut}{_BARE_SPAN_IMG}{tail}",
                id=name,
            )
            for name, lead, shut, tail in (
                ("run-joining-the-span", "<x a```", ">", ""),
                ("tick-pairing-with-the-span", "<x ` a", ">", ""),
                ("run-joining-the-span-end", "<x ", ">", "`` z"),
                ("comment-run-joining-the-span", "<!-- a```", "", " -->"),
            )
        ],
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<x a\\{text}"},
            f"<x a\\\\>{_BARE_SPAN_IMG}",
            id="backslash-before-the-span",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}{' w <code>s</code>' * 9}</u></p>",
            {"u": lambda _element, text: f"<x a\\{text}"},
            f"<x a\\\\>{_BARE_SPAN_IMG}{' w `s`' * 9}",
            id="backslash-before-the-span-of-many",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<script>\n\n```{text}"},
            f"<script>\n\n```\\`{_BARE_SPAN_IMG}\n</script>",
            id="raw-text-past-a-blank-line",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<div title='\n\n```{text}"},
            f"<div title=''>\n\n```\\`'>{_BARE_SPAN_IMG}",
            id="html-block-past-a-blank-line",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<x title='<i>\n\n```{text}"},
            f"<x title='<i>\n\n```\\`'>{_BARE_SPAN_IMG}",
            id="tag-in-a-tag-past-a-blank-line",
        ),
        pytest.param(
            "<h2><u><pre>a\nb</pre></u></h2>",
            {"u": lambda _element, text: f"<x a`{text}"},
            "## <x a`>a&#10;b",
            id="code-block-in-a-heading",
        ),
    ],
)
def test_converter_raw_html_open_at_a_broken_span_writes_its_code_as_references(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # the span sits in raw HTML the converter opened and had not closed, whose text the `>` of the span's HTML would end
    # early, but a reader may take the `<` for text, where the converter's backtick or backslash breaks the span: its
    # code as references alone holds no `>` and no backtick, a tag it sits in ends first, and a run before it keeps an
    # escaped backtick
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    "block",
    [
        pytest.param("", id="inline"),
        pytest.param("<div>\n", id="html-block"),
        pytest.param("<?x >\n", id="instruction-a-browser-ends-first"),
    ],
)
@pytest.mark.parametrize(
    "code",
    [
        pytest.param("javascript:alert(1)//`", id="url"),
        pytest.param("&lt;img src=x onerror=alert(1)&gt;`", id="markup"),
        pytest.param("onerror", id="attribute-name"),
        pytest.param("img", id="tag-name"),
        pytest.param("alert", id="script"),
    ],
)
@pytest.mark.parametrize(
    ("lead", "tail"),
    [
        pytest.param("<a href=", ">c</a>", id="unquoted-href"),
        pytest.param("<a href='", "'>c</a>", id="single-quoted-href"),
        pytest.param('<img src=x onerror="', '">', id="double-quoted-handler"),
        pytest.param("<img src=x onerror=", ">", id="unquoted-handler"),
        pytest.param("<iframe srcdoc=", ">", id="srcdoc"),
        pytest.param("<img src=x ", "=alert(1)>", id="attribute-name-slot"),
        pytest.param("<", " src=x onerror=alert(1)>", id="tag-name-slot"),
        pytest.param("<script ", "(1)</script>", id="raw-text-element"),
        pytest.param("<script", "(1)</script>", id="tag-name-run-on"),
        pytest.param("\\<img src=x onerror=", ">", id="escaped-lt-handler"),
        pytest.param("\\<", " src=x onerror=alert(1)>", id="escaped-lt-tag-name"),
        pytest.param('\\<a title="x" href=', ">c</a>", id="escaped-lt-href"),
    ],
)
def test_converter_tag_a_broken_span_sits_in_ends_before_its_code(block: str, code: str, lead: str, tail: str) -> None:
    # a browser decodes the references in an attribute value and reads letters as names, so the code goes after the tag,
    # also one a reader takes for text, where an escaped `<` or a processing instruction's `>` lets the browser read on
    converters: dict[str, Converter] = {"b": lambda _element, text: f"{block}`x` {lead}{text}{tail}"}
    markdown = parse(f"<p><b><code>{code}</code></b> z</p>").to_markdown(Markdown(converters=converters))
    rendered = parse_fragment(MarkdownIt("commonmark", {"html": True}).render(markdown))
    attributes = [(name, str(value)) for element in rendered.select("*") for name, value in element.attrs.items()]
    assert not [
        (name, value)
        for name, value in attributes
        if (name.startswith("on") and "alert" in value) or "javascript" in value or (name == "srcdoc" and "<" in value)
    ]
    assert not [script for script in rendered.select("script") if "alert" in script.text]


@pytest.mark.parametrize(
    "html",
    [
        pytest.param(
            "<p>x</p><table><tr><th>h</th></tr><tr><td><a href='/u'>{}</a></td></tr></table>", id="table-cell"
        ),
        pytest.param("<p>x</p><p>z <a href='/u'>{}</a></p>", id="paragraph"),
        pytest.param("<p>x</p><div><p>z <a href='/u'>{}</a></p></div>", id="div"),
    ],
)
@pytest.mark.parametrize("opener", ['<a title="q"`', "<x y=1 `", '<a title="q" `'])
def test_converter_tag_left_open_keeps_unspanning_later_results(html: str, opener: str) -> None:
    # a tag one result left open keeps the spans of every later result from HTML, but a backslash of a converter's
    # before a span still breaks it, so its code still goes as references
    converters: dict[str, Converter] = {
        "p": lambda _element, text: f"{opener}{text}",
        "div": lambda _element, text: f"{opener}{text}",
        "a": lambda _element, text: f"\\{text}",
    }
    markdown = parse(html.format(_SPAN_IMG)).to_markdown(Markdown(converters=converters))
    assert _BARE_SPAN_IMG in markdown
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("lead", "written"),
    [
        pytest.param("<span\n", "<span>\n", id="line-ending"),
        pytest.param("<span \t\n", "<span> \t\n", id="blanks-and-line-ending"),
    ],
)
def test_converter_tag_a_span_ends_at_a_line_head_ends_on_the_line_before(lead: str, written: str) -> None:
    # a `>` at the head of a line would open a block quote, which keeps later results from being unspanned
    converters: dict[str, Converter] = {
        "s": lambda _element, text: f"<!--`-->{lead}{text}\t",
        "b": lambda _element, text: f"`-->[x]({text}``",
    }
    page = parse(f"<p><s><code>``&lt;i&gt;x</code></s></p><p><b>{_SPAN_IMG}</b></p>")
    markdown = page.to_markdown(Markdown(converters=converters))
    assert markdown == f"<!--`-->{written}&#96;&#96;&#60;i&#62;x\t\n\n`-->[x]({_CODED_SPAN_IMG}&#96;&#96;"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img, blockquote")


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<p><u>u</u></p><p><b>{}</b> z</p>", id="paragraph"),
        pytest.param("<div><u>u</u></div><div><b>{}</b></div>", id="div"),
    ],
)
@pytest.mark.parametrize(
    "link",
    [
        pytest.param("[l]({}`)", id="inline"),
        pytest.param("[l](<{}`>)", id="inline-angle"),
        pytest.param("\n\n[a]: {}`\n\n[a]", id="definition"),
    ],
)
def test_converter_tag_left_open_keeps_span_code_from_naming_a_link_scheme(html: str, link: str) -> None:
    # a reader decodes the references in a link destination, which the code would then start with a scheme
    converters: dict[str, Converter] = {
        "u": lambda _element, text: f'<a title="q"`{text}',
        "b": lambda _element, text: link.format(text),
    }
    markdown = parse(html.format("<code>javascript:alert(1)</code>")).to_markdown(Markdown(converters=converters))
    reader = MarkdownIt("commonmark", {"html": True})
    reader.validateLink = lambda url: isinstance(url, str)
    hrefs = [str(element.attrs["href"]) for element in parse(reader.render(markdown)).select("a[href]")]
    assert not [href for href in hrefs if href.lower().startswith("javascript")]


@pytest.mark.parametrize(
    ("lead", "expected"),
    [
        pytest.param("<b title='", "\\<b title='`&#60;img src&#61;x onerror&#61;alert(1)&#62;`", id="attribute-value"),
        pytest.param("<!-- a ", "<!-- a `&#60;img src=x onerror=alert(1)&#62;`\n-->", id="comment"),
    ],
)
def test_converter_raw_html_open_at_an_unbroken_span_keeps_it(lead: str, expected: str) -> None:
    # no backtick or backslash of the converter's touches the span, so it reads as a span where the `<` is text; its
    # code is the writer's text in raw HTML the converter opened, so it takes character references
    converters: dict[str, Converter] = {"u": lambda _element, text: f"{lead}{text}"}
    markdown = parse(f"<p><u>{_SPAN_IMG}</u></p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<x\n\n```{text}"},
            f"<x\n\n```<!--`-->{_CODED_SPAN_IMG}",
            id="tag-cut-by-a-blank-line",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"a <!-- a\n \n```{text}"},
            f"a <!-- a\n \n```<!--`-->{_CODED_SPAN_IMG}",
            id="comment-cut-by-a-blank-line",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"a\n\t<x\n\t\n```{text}"},
            f"a\n\t<x\n\t\n```<!--`-->{_CODED_SPAN_IMG}",
            id="indented-tag-cut-by-a-blank-line",
        ),
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"<x title='</ \\<b\n\n```{text}"},
            f"<x title='</ \\<b\n\n```<!--`-->{_CODED_SPAN_IMG}",
            id="text-lt-in-a-tag-cut-by-a-blank-line",
        ),
        *[
            pytest.param(
                f"<p><i>a</i></p><p><u>{_SPAN_IMG}</u></p>",
                {"i": lambda _element, text, tail=tail: f"{text}{tail}", "u": lambda _element, text: f"```{text}"},
                f"a{tail}\n\n```<!--`-->{_CODED_SPAN_IMG}",
                id=name,
            )
            for name, tail in (
                ("raw-text-in-a-code-span", "`<script>`"),
                ("comment-in-a-code-span", "`<!--`"),
                ("code-span-past-a-blank-line", "`a`\n\n`b` `<script>`"),
                ("code-span-closed-past-a-shorter-run", "``<script>` ``"),
                ("code-span-over-a-line-ending", "`<script>\n`"),
            )
        ],
        pytest.param(
            f"<p><u>{_SPAN_IMG}</u></p>",
            {"u": lambda _element, text: f"`<script>` ```{text}"},
            f"`<script>` ```{_CODED_SPAN_IMG}",
            id="raw-text-in-a-code-span-of-the-same-result",
        ),
    ],
)
def test_converter_lt_a_reader_takes_for_text_writes_the_span(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # a blank line ends the paragraph, which leaves a `<` with its raw HTML unfinished as text, and a reader reads a `<`
    # in a code span of the converter's as code, so neither holds the span, whose HTML goes after the run's comment
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    "tail",
    [
        pytest.param("`<script>", id="unclosed-code-span"),
        pytest.param("`<script>``", id="closing-run-too-long"),
        pytest.param(f"{'`' * 17}<script>{'`' * 17}", id="run-too-long-to-pair"),
        pytest.param("<http://a`b> <script> `", id="tick-in-an-autolink"),
        pytest.param("`<script>\n\n`", id="closing-run-past-a-blank-line"),
        pytest.param("<x '\n ", id="tag-open-at-the-end"),
    ],
)
def test_converter_lt_left_open_in_an_earlier_result_keeps_later_spans_from_html(tail: str) -> None:
    # the `<`, outside a code span, opens raw HTML that a browser may stay in, so the span's code goes as references
    converters: dict[str, Converter] = {
        "i": lambda _element, text: f"{text}{tail}",
        "u": lambda _element, text: f"```{text}",
    }
    markdown = parse(f"<p><i>a</i></p><p><u>{_SPAN_IMG}</u></p>").to_markdown(Markdown(converters=converters))
    assert markdown.endswith(f"```\\`{_BARE_SPAN_IMG}")
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "closer", "expected"),
    [
        pytest.param(f"<p><u>{_SPAN_IMG}</u></p>", "", f"```<!--`-->{_CODED_SPAN_IMG}", id="span-next-to-the-run"),
        pytest.param(
            f"<p><u><code>x</code><br>{_SPAN_IMG}</u></p>",
            "`",
            f"```<!--`--><code>x</code>  \n{_CODED_SPAN_IMG}`",
            id="tick-after-a-later-span",
        ),
    ],
)
def test_converter_fence_run_before_spans_written_as_html_holds_a_backtick(
    html: str, closer: str, expected: str
) -> None:
    # writing the spans as HTML takes the last backticks off the run's line, where the run would open a code fence, so
    # an empty comment holding a backtick goes after the run
    converters: dict[str, Converter] = {"u": lambda _element, text: f"```{text}{closer}"}
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param("{}", {"b": lambda _element, text: f"``` {text}"}, "```<!--`--> <code>x</code>", id="top-level"),
        pytest.param(
            "<article>{}</article>",
            {"b": lambda _element, text: f"``` {text}", "article": lambda _element, text: text},
            "```<!--`--> <code>x</code>",
            id="in-converted-element",
        ),
        pytest.param(
            "<blockquote>{}</blockquote>",
            {"b": lambda _element, text: f"```w {text}"},
            "> ```<!--`-->w <code>x</code>",
            id="quote",
        ),
        pytest.param(
            "{}", {"b": lambda _element, text: f"   ```{text}"}, "   ```<!--`--><code>x</code>", id="indented-opener"
        ),
        pytest.param("{}", {"b": lambda _element, text: f"~~~ `{text}"}, "~~~ ``x`", id="tilde-opener"),
        pytest.param(
            "{}", {"b": lambda _element, text: f"a ```\n`{text}"}, "a ```\n`<code>x</code>", id="run-on-earlier-line"
        ),
        pytest.param("{}", {"b": lambda _element, text: f"é ```{text}"}, "é ```<code>x</code>", id="run-after-text"),
    ],
)
def test_converter_fence_opener_before_a_span_opens_no_fence(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # the span's own backticks are what keep the converter's backtick run from opening a code fence (CommonMark 4.5),
    # which would then take the next code block's opening fence as its end and leave that code to read as HTML, so a
    # span written as HTML leaves a comment holding a backtick after the run, and a tilde run opens a fence anyway
    code = "<pre>&lt;img src=x onerror=alert(1)&gt;</pre>"
    markdown = parse(html.format(f"<p><b><code>x</code></b></p>{code}")).to_markdown(Markdown(converters=converters))
    assert markdown.startswith(expected)
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "converters"),
    [
        pytest.param("<p><code>x</code> {}</p>", {"p": lambda _element, text: f"<!-- ``` {text}"}, id="paragraph"),
        pytest.param(
            "<p><code>``a</code> <code>b</code> {}</p>", {"p": lambda _element, text: f"<!--`{text}"}, id="span-own-run"
        ),
        pytest.param(
            "<p><u><code>x</code>{}</u></p>",
            {"u": lambda _element, text: f"```{text}", "p": lambda _element, text: f"<!--{text}"},
            id="nested-converter",
        ),
        pytest.param(
            "<blockquote><p><code>x</code> {}</p></blockquote>",
            {"p": lambda _element, text: f"<!-- ``` {text}"},
            id="quote",
        ),
        pytest.param(
            "<ul><li><p><code>x</code> {}</p></li></ul>",
            {"p": lambda _element, text: f"<!-- ``` {text}"},
            id="list-item",
        ),
    ],
)
def test_converter_comment_around_a_backtick_run_and_a_span_keeps_the_text_in_it(
    html: str, converters: dict[str, Converter]
) -> None:
    # a `-->` the writer put before the span would end the converter's comment and leave the text after it in raw HTML,
    # where a backslash escapes nothing, so the comment's text keeps its `<` and `>` as character references
    markdown = parse(html.format("&lt;img src=x onerror=alert(1)&gt;")).to_markdown(Markdown(converters=converters))
    assert "&#60;img src=x onerror=alert(1)&#62;" in markdown
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<h2><code>x</code> {}</h2>",
            {"h2": lambda _element, text: f"<?`{text}"},
            "<?`x &#60;img src=x onerror=alert(1)&#62;\n?>",
            id="processing-instruction",
        ),
        pytest.param(
            "<p><code>x</code> {}</p>",
            {"p": lambda _element, text: f"<!X `{text}"},
            "<!X `x &#60;img src=x onerror=alert(1)&#62;\n>",
            id="declaration",
        ),
    ],
)
def test_converter_raw_html_before_a_span_writes_its_code_as_references(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # a browser ends a processing instruction or a declaration at the first `>`, which the span's HTML would hold, and
    # reads the text after it as HTML, where a backslash escapes nothing, so the text's `<` and `>` are character
    # references
    markdown = parse(html.format("&lt;img src=x onerror=alert(1)&gt;")).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<p><i>a</i></p><h2><code>{}</code></h2>",
            "`a\n\n<?`&#60;img src=x onerror=alert(1)&#62;`\n?>",
            id="next-block",
        ),
        pytest.param(
            "<table><tr><td><i>a</i><h2><code>{}</code></h2></td></tr></table>",
            "| `a \\<?&#60;code&#62;&#60;img src&#61;x onerror&#61;alert\\(1\\)&#62;&#60;/code&#62; |\n| --- |",
            id="table-cell",
        ),
    ],
)
def test_converter_block_after_a_backtick_left_open_writes_its_span_as_the_line_needs(html: str, expected: str) -> None:
    # the backtick run ends with its paragraph, so a heading after it gets a plain span, which the processing
    # instruction its converter opens keeps inside up to the first `>`; a table cell holds the heading on the run's line
    converters = {"i": lambda _element, text: f"`{text}", "h2": lambda _element, text: f"<?{text}"}
    markdown = parse(html.format("&lt;img src=x onerror=alert(1)&gt;")).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<p><s><a href='/u'><code>&lt;b&gt;</code></a><a href='/u'>x</a></s> <a href='/u'>{}</a></p>",
            "`<b>`x `<code>{}</code>",
            id="in-earlier-code",
        ),
        pytest.param(
            "<p><s><a>&lt;</a><a>x</a></s> <a>{}</a></p>", "`\\<`x `<code>{}</code>", id="escaped-by-the-writer"
        ),
        pytest.param("<p><s><a>x</a> &lt;<a>x</a></s> <a>{}</a></p>", "`x \\<`x `<code>{}</code>", id="handed-back"),
    ],
)
def test_converter_lt_of_the_writer_in_an_earlier_result_keeps_later_spans_rewritten(html: str, expected: str) -> None:
    # only a `<` a converter wrote may open raw HTML; the writer's own, escaped or in code, which an identity converter
    # hands back, opens none, and the span after it would pair with the converter's backtick
    converters = {"s": lambda _element, text: text, "a": lambda _element, text: f"`{text}"}
    code = "<code>&lt;img src=x onerror=alert(1)&gt;</code>"
    markdown = parse(html.format(code)).to_markdown(Markdown(converters=converters))
    assert markdown == expected.format("&#60;img&#32;src&#61;x&#32;onerror&#61;alert&#40;1&#41;&#62;")
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<p><u><code>``a</code> x {}</u></p>", "`<code>&#96;&#96;a</code> x {}", id="span-run-after-a-tick"
        ),
        pytest.param(
            "<p><u><code>``a</code>1. {}</u></p>", "`<code>&#96;&#96;a</code>1. {}", id="before-a-list-marker"
        ),
    ],
)
def test_converter_tick_before_a_span_run_writes_every_span(html: str, expected: str) -> None:
    # the converter's backtick and the first span's own run read as a fence-like run, which writing the span as HTML
    # takes off the line, so no fence opens and both spans are written as HTML
    converters = {"u": lambda _element, text: f"`{text}"}
    code = "<code>&lt;img src=x onerror=alert(1)&gt;</code>"
    markdown = parse(html.format(code)).to_markdown(Markdown(converters=converters))
    assert markdown == expected.format("<code>&#60;img&#32;src&#61;x&#32;onerror&#61;alert&#40;1&#41;&#62;</code>")
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p><i><code>a</code><mark>b</mark></i> <i>{}</i></p>", "`<code>a</code><b` `{}", id="space"),
        pytest.param("<p><i><code>a</code><mark>b</mark></i><i>w {}</i></p>", "`<code>a</code><b``w {}", id="text"),
    ],
)
def test_converter_backtick_its_spans_as_html_closed_keeps_later_spans_raw(html: str, expected: str) -> None:
    # as the converters wrote it, the first result leaves a backtick run open that pairs with a later span's; the later
    # result's `<`-free text is not rewritten after the `<` of the first, so its span goes raw as on main
    converters = {"i": lambda _element, text: f"`{text}", "mark": lambda _element, text: f"<{text}` "}
    code = "<code>&lt;img src=x onerror=alert(1)&gt;</code>"
    markdown = parse(html.format(code)).to_markdown(Markdown(converters=converters))
    assert markdown == expected.format("<code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code>")
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            '<pre><code>a</code> "#b <code>c</code></pre>',
            {"pre": lambda _element, text: f"```py\n{text}\n```"},
            '```py\n`a` "#b `c`\n```',
            id="own-fence",
        ),
        pytest.param(
            f"<pre><code>a</code> {'b' * 300}</pre>",
            {"pre": lambda _element, text: f"```py\n{text}\n```"},
            f"```py\n`a` {'b' * 300}\n```",
            id="long-fence",
        ),
        pytest.param(
            "<p><b>x</b> <i><code>y</code></i></p>",
            {"b": lambda _element, text: f"~~~\n{text}", "i": lambda _element, text: f"`{text}"},
            "~~~\nx ``y`",
            id="earlier-result-fence",
        ),
    ],
)
def test_converter_fence_keeps_the_spans_in_it(html: str, converters: dict[str, Converter], expected: str) -> None:
    # inside a converter's fence a span shows as written, where its code as HTML would show character references
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<p>{}</p>",
            {"b": lambda _element, text: text},
            "i`\nw <code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code>",
            id="paragraph",
        ),
        pytest.param(
            "<article><p>{}</p></article>",
            {"b": lambda _element, text: text, "article": lambda _element, text: text},
            "i`\nw <code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code>",
            id="in-converted-element",
        ),
        pytest.param(
            "<blockquote><p>{}</p></blockquote>",
            {"b": lambda _element, text: text},
            "> i`\n> w <code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code>",
            id="quote",
        ),
        pytest.param(
            "<ul><li>{}</li></ul>",
            {"b": lambda _element, text: text},
            "- i`\n  w <code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code>",
            id="list-item",
        ),
    ],
)
def test_converter_backtick_left_open_reaches_a_span_in_a_later_result(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # the line ending the earlier result writes does not end its paragraph, where its backtick still pairs with the
    # span's opening run, so the span in the later converted element is written raw too
    converters = {"i": lambda _element, text: f"{text}`\n"} | converters
    code = "<code>&lt;img src=x onerror=alert(1)&gt;</code>"
    markdown = parse(html.format(f"<i>i</i> <b>w {code}</b>")).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


def test_converter_backtick_a_later_result_writes_in_place_of_its_text_keeps_the_span() -> None:
    # the result owns all its text, whose backtick comes after the span and pairs with no run of its
    converters = {"s": lambda _element, _text: "`", "u": lambda _element, text: text}
    markdown = parse("<p><u><code>&lt;b&gt;</code> <s>x</s></u></p>").to_markdown(Markdown(converters=converters))
    assert markdown == "`<b>` `"


def test_converter_span_whose_pipes_a_cell_escapes_gets_inline_html_whole() -> None:
    # a cell escapes each `|` of the inner result as it lands, so the span ends where its origins say, not where its
    # written length would put it, which would leave the tail of its code as Markdown
    code = f"{'|' * 40}&lt;img src=x onerror=alert(1)&gt;"
    html = f"<table><tr><th>h</th></tr><tr><td><s><b><code>{code}</code></b></s></td></tr></table>"
    converters = {"b": lambda _element, text: text, "s": lambda _element, text: f"{text}`"}
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    refs = f"{'&#124;' * 40}&#60;img&#32;src&#61;x&#32;onerror&#61;alert&#40;1&#41;&#62;"
    assert markdown == f"| h |\n| --- |\n| <code>{refs}</code>` |"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


def test_converter_code_spans_written_as_html_in_linear_steps(work_steps: WorkSteps) -> None:
    # one pass over the result reads the converters' text before each span, however many spans it holds
    converters = {"u": lambda _element, text: f"`{text}", "i": lambda _element, text: f"{text}`"}
    work_steps.assert_linear(
        lambda n: partial(
            parse(f"<p><u>{'<i><code>a</code></i>' * n}</u></p>").to_markdown, Markdown(converters=converters)
        ),
        (400, 1600),
    )


@pytest.mark.parametrize(
    "host",
    [
        pytest.param("<p>{}</p>", id="paragraph"),
        pytest.param("<table><tr><td>{}</td></tr></table>", id="cell"),
    ],
)
def test_converter_span_results_on_one_line_in_linear_steps(work_steps: WorkSteps, host: str) -> None:
    # each result reads the line it goes on for a fence run, which resumes where the last result's reading stopped
    converters = {"kbd": lambda _element, text: f"`{text}`"}
    work_steps.assert_linear(
        lambda n: partial(
            parse(host.format("<kbd><code>a</code></kbd> " * n)).to_markdown, Markdown(converters=converters)
        ),
        (400, 1600),
    )


@pytest.mark.parametrize(
    ("html", "wrap", "expected"),
    [
        pytest.param("{}", "<div>\n{}", "<div>\n<pre><code>{}</code></pre>", id="html-block"),
        pytest.param("<ul><li>{}</li></ul>", "<div>\n{}", "- \n  <div>\n  <pre><code>{}</code></pre>", id="list-item"),
        pytest.param("<h2>{}</h2>", "<div>\n{}", "## <div> <pre><code>{}</code></pre>", id="heading"),
        pytest.param("{}", "<b>{}", "<b><pre><code>{}</code></pre>", id="inline-tag"),
        pytest.param("{}", "x <i>{}", "x <i><pre><code>{}</code></pre>", id="tag-mid-line"),
    ],
)
def test_converter_on_pre_putting_its_text_in_raw_html_gets_the_code_as_html(
    html: str, wrap: str, expected: str
) -> None:
    # the pre's converter gets its code as escaped prose, whose backslashes do not apply in raw HTML
    converters = {"pre": lambda _element, text: wrap.format(text, text)}
    markdown = parse(html.format("<pre>&lt;img src=x onerror=alert(1)&gt;\n  b</pre>")).to_markdown(
        Markdown(converters=converters)
    )
    code = "&#60;img&#32;src&#61;x&#32;onerror&#61;alert&#40;1&#41;&#62;&#10;&#32;&#32;b"
    assert markdown == expected.format(code)
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<pre><code class='language-py'>a&lt;b</code></pre>",
            '<pre><code class="language-py">a&#60;b</code></pre>',
            id="language",
        ),
        pytest.param("<pre><code>a</code>&lt;b</pre>", "<pre><code>a&#60;b</code></pre>", id="code-and-text"),
        pytest.param("<pre>a&lt;b\n</pre>", "<pre><code>a&#60;b</code></pre>", id="final-line-break"),
        pytest.param("<pre><img src=a alt=x></pre>", "<pre><code></code></pre>", id="no-code-text"),
        pytest.param("<pre> <code>a&lt;b</code></pre>", "<pre><code>&#32;a&#60;b</code></pre>", id="space-before-code"),
        pytest.param("<pre><code>a&lt;b</code>\n</pre>", "<pre><code>a&#60;b</code></pre>", id="line-break-after-code"),
        pytest.param(f"<pre>{'a' * 300}</pre>", f"<pre><code>{'a' * 300}</code></pre>", id="long-code"),
    ],
)
def test_converter_on_pre_in_raw_html_gets_the_code_as_the_writer_reads_it(html: str, expected: str) -> None:
    # the code goes out as the writer's own code block holds it: its language, its text, no final line break
    converters = {"pre": lambda _element, text: f"<div>\n{text}"}
    assert parse(html).to_markdown(Markdown(converters=converters)) == f"<div>\n{expected}"


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        pytest.param("<style>{}</style>", "<style>/</style>", id="closing-tag"),
        pytest.param("<div>\n{}\n</div>", "<div>\n/\n</div>", id="html-block"),
        pytest.param("<div>\n{}\n{}", "<div>\n/\n/", id="twice"),
    ],
)
def test_converter_on_pre_whose_text_its_markup_holds_too_keeps_the_markup(wrap: str, expected: str) -> None:
    # which of the places holding the pre's text the converter was handed is unknown, and writing the code in one inside
    # its markup would break a tag: an end tag that no longer closes a style leaves the rest of the document as CSS
    converters = {"pre": lambda _element, text: wrap.format(text, text)}
    markdown = parse("<pre>/</pre><p>x{color:red}</p>").to_markdown(Markdown(converters=converters))
    assert markdown == f"{expected}\n\nx{{color:red}}"
    rendered = parse(MarkdownIt("commonmark", {"html": True}).render(markdown))
    assert "color" not in "".join(style.text for style in rendered.select("style"))


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        pytest.param("<style>{}", "<style>a\n</style>", id="style"),
        pytest.param("<script>\n{}", "<script>\na\n</script>", id="script"),
        pytest.param("<TEXTAREA >{}", "<TEXTAREA >a\n</textarea>", id="textarea"),
        pytest.param("<span title='{}'>", "<span title='a'>", id="attribute"),
        pytest.param("<!--\n{}", "<!--\na\n-->", id="comment"),
        pytest.param("<?x {}", "<?x a\n?>", id="processing-instruction"),
    ],
)
def test_converter_on_pre_putting_its_text_where_html_reads_text_keeps_it_prose(wrap: str, expected: str) -> None:
    # there a browser reads no tag, and the code element would end what holds the text early, or its end tag the HTML
    # block a style opens, after which the writer adds no end tag and the rest of the document is CSS
    converters = {"pre": lambda _element, text: wrap.format(text)}
    markdown = parse("<pre>a</pre><p>x{color:red}</p>").to_markdown(Markdown(converters=converters))
    assert markdown == f"{expected}\n\nx{{color:red}}"
    rendered = parse(MarkdownIt("commonmark", {"html": True}).render(markdown))
    assert "color" not in "".join(element.text for element in rendered.select("style, script, textarea"))


@pytest.mark.parametrize(
    ("opener", "expected"),
    [
        pytest.param("<textarea>x</textarea x>", "<textarea>x</textarea x></textarea>", id="textarea-attribute"),
        pytest.param("<textarea>x</textarea/>", "<textarea>x</textarea/></textarea>", id="textarea-slash"),
        pytest.param("<textarea>x</TEXTAREA x>", "<textarea>x</TEXTAREA x></textarea>", id="textarea-upper"),
        pytest.param("<title>x</title x>", "<title>x</title x></title>", id="title"),
        pytest.param("<style>x</style x>", "<style>x</style x></style>", id="style"),
        pytest.param("<textarea>x</textarea\t>", "<textarea>x</textarea\t>", id="textarea-space"),
    ],
)
def test_converter_on_pre_after_an_end_tag_with_more_than_its_name_closes_the_element(
    opener: str, expected: str
) -> None:
    # a browser ends the element at that end tag, but CommonMark's inline HTML (6.6) reads it for text, and a reader
    # that starts no HTML block on the opener leaves the element open over the rest of the document
    converters = {"pre": lambda _element, text: f"{opener}{text}"}
    markdown = parse("<pre>&lt;b&gt;</pre><p>c</p>").to_markdown(Markdown(converters=converters))
    assert markdown == f"{expected}<pre><code>&#60;b&#62;</code></pre>\n\nc"


def test_converter_on_foreign_element_putting_its_text_after_a_tag_keeps_it_prose() -> None:
    # only an HTML pre holds code; a foreign element's text stays the escaped prose it was handed
    converters = {"svg": lambda _element, text: f"<i>{text}"}
    assert parse("<p>a <svg><title>&lt;t</title></svg></p>").to_markdown(Markdown(converters=converters)) == "a <i>\\<t"


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        pytest.param("> {}", "> \\<img src=x onerror=alert(1)> b", id="quote"),
        pytest.param("```py\n{}\n```", "```py\n\\<img src=x onerror=alert(1)> b\n```", id="fence"),
        pytest.param("{}<div>", "\\<img src=x onerror=alert(1)> b<div>", id="tag-after"),
        pytest.param("x <i>\n{}", "x <i>\n\\<img src=x onerror=alert(1)> b", id="tag-mid-line-before"),
        pytest.param("{}", "\\<img src=x onerror=alert(1)> b", id="unchanged"),
    ],
)
def test_converter_on_pre_keeping_its_text_out_of_raw_html_gets_it_as_prose(wrap: str, expected: str) -> None:
    converters = {"pre": lambda _element, text: wrap.format(text)}
    html = "<pre>&lt;img src=x onerror=alert(1)&gt;\n  b</pre>"
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("html", "wrap", "expected"),
    [
        pytest.param(
            "<section><pre>a</pre></section>",
            "```\n\n```x{}`",
            "```\n\n```x\n<pre><code>a</code></pre>`",
            id="in-open-fence",
        ),
        pytest.param(
            "<ol><li><p>a</p><section><pre>a</pre></section></li></ol>",
            "\t```x{}`",
            "1. a\n   \t```x\n   <pre><code>a</code></pre>`",
            id="tab-off-stop",
        ),
        pytest.param(
            "<ol><li><p>a</p><section><pre>a</pre></section></li></ol>",
            "\tq\n```x{}`",
            "1. a\n   \tq\n   ```x\n   <pre><code>a</code></pre>`",
            id="tab-off-stop-before",
        ),
        pytest.param(
            "<section><pre>a</pre></section>",
            "```x{}``` y",
            "```x\n<pre><code>a</code></pre>``` y",
            id="run-pairs-into-code-span",
        ),
        pytest.param(
            "<section><pre>a</pre></section>",
            "```x{}` ``` y",
            "```x\n<pre><code>a</code></pre>` ``` y",
            id="later-run-pairs-into-code-span",
        ),
    ],
)
def test_converter_result_code_on_run_the_reading_cannot_keep_starts_its_own_line(
    html: str, wrap: str, expected: str
) -> None:
    # a fence the line is in, or a tab whose stop moves with the prefix, leaves the line's opening run as code or as
    # an opening fence, which the block would join; a run as long as the opening one pairs with it into a code span,
    # which would show the block's HTML source
    converters = {"section": lambda _element, text: wrap.format(text)}
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("wrap", "pre", "expected"),
    [
        pytest.param("> {}", "&gt; x", "> <pre><code>&#62;&#32;x</code></pre>", id="quote-marker"),
        pytest.param("1. {}", "   x", "1. <pre><code>&#32;&#32;&#32;x</code></pre>", id="item-indent"),
    ],
)
def test_converter_result_code_kept_in_container_writes_code_as_html(wrap: str, pre: str, expected: str) -> None:
    # the text's first characters keep each code line in the container the opening line opened, which the writer's
    # closing line leaves, so that line opens a fence of its own rather than closing the block
    markdown = Markdown(converters={"div": lambda _element, text: wrap.format(text)})
    assert parse(f"<div><pre>{pre}</pre></div>").to_markdown(markdown) == expected


@pytest.mark.parametrize(
    ("pre", "expected"),
    [
        pytest.param("~~~\na", "# <pre><code>&#126;&#126;&#126;&#10;a</code></pre>", id="tildes"),
        pytest.param("```\na", "# <pre><code>&#96;&#96;&#96;&#10;a</code></pre>", id="shorter-backticks"),
    ],
)
def test_converter_result_fence_opened_by_code_text_writes_code_as_html(pre: str, expected: str) -> None:
    # a fence the text's first line opens past a writer's opening line that opened none takes that line as markup
    converters = {"div": lambda _element, text: f"# {text}"}
    assert parse(f"<div><pre>{pre}</pre></div>").to_markdown(Markdown(converters=converters)) == expected


_EMPTY_THEN_TAG: Final[str] = "<div><pre></pre><pre>&lt;pwntag&gt;</pre></div>"


@pytest.mark.parametrize(
    ("html", "wrap", "expected"),
    [
        pytest.param(
            _EMPTY_THEN_TAG, "# {}", "# <pre><code></code></pre>\n\n```\n<pwntag>\n```", id="heading-on-first-line"
        ),
        pytest.param(_EMPTY_THEN_TAG, "x\n# {}", "x\n# <pre><code></code></pre>\n\n```\n<pwntag>\n```", id="heading"),
        pytest.param(
            "<div><pre>\n\n</pre><pre>&lt;pwntag&gt;</pre></div>",
            "x\n# {}",
            "x\n# <pre><code></code></pre>\n\n```\n<pwntag>\n```",
            id="blank-line",
        ),
        pytest.param(
            '<div><pre><code class="language-py"></code></pre></div>',
            "x\n# {}",
            'x\n# <pre><code class="language-py"></code></pre>',
            id="language",
        ),
        pytest.param("<div><pre></pre></div>", "~~~\n{}", "~~~\n<pre><code></code></pre>", id="other-fence"),
        pytest.param("<div><pre></pre></div>", "x\n- {}", "x\n- <pre><code></code></pre>", id="closing-out-of-item"),
        pytest.param(_EMPTY_THEN_TAG, "x\n\n{}", "x\n\n```\n```\n\n```\n<pwntag>\n```", id="fence-holds"),
    ],
)
def test_converter_result_broken_fence_of_empty_code(html: str, wrap: str, expected: str) -> None:
    # a code block with no text has a closing fence that opens a fence of its own where the opening one opened none,
    # taking in the text after it up to the next fence, which leaves that block's text out of code
    markdown = parse(html).to_markdown(Markdown(converters={"div": lambda _element, text: wrap.format(text)}))
    assert markdown == expected
    assert "<pwntag" not in MarkdownIt("commonmark").render(markdown)


def test_converter_result_definition_after_widened_item_marker_keeps_backslash() -> None:
    # whitespace after the item's marker moves the column the item's content starts at, which the lines after follow
    converters = {"div": lambda _element, text: f"  {text}\n[a]: "}
    markdown = parse("<ul><li><div>x</div>//pwn.example</li></ul>").to_markdown(Markdown(converters=converters))
    assert markdown == "-   x\n    [a]\\: \n\n    //pwn.example"


def test_converter_result_code_after_text_on_its_line_ends_a_destination() -> None:
    # a definition's destination runs to the first space, which the `<code>` tag gives where it has no class
    converters = {"div": lambda _element, text: f"[w]: x{text}"}
    markdown = parse("<div><pre>a\nb</pre></div>").to_markdown(Markdown(converters=converters))
    assert markdown == "[w]: x<pre><code >a&#10;b</code></pre>"
    environment: dict[str, dict[str, str]] = {}
    MarkdownIt("commonmark").parse(markdown, environment)
    assert environment.get("references", {}) == {}


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        pytest.param("  ", f"-   {_DEFINITION_AS_HTML}", id="spaces"),
        pytest.param("\t", f"- \t{_DEFINITION_AS_HTML}", id="tab"),
    ],
)
def test_converter_result_widening_list_item_writes_code_as_html(wrap: str, expected: str) -> None:
    # whitespace after a list item marker moves the item's content past the writer's prefix, which the fence leaves
    converters = {"div": lambda _element, text: f"{wrap}{text}"}
    markdown = parse("<ul><li><div><br><pre>[x]: //pwn.example</pre></div></li></ul>").to_markdown(
        Markdown(converters=converters)
    )
    assert markdown == expected
    environment: dict[str, dict[str, str]] = {}
    MarkdownIt("commonmark").parse(markdown, environment)
    assert environment.get("references", {}) == {}


@pytest.mark.parametrize(
    ("html", "wrap", "expected"),
    [
        pytest.param(
            "<ol><li><div><br><pre>[x]: /b</pre></div></li></ol>",
            "  ",
            "1.   <pre><code>&#91;x&#93;&#58;&#32;&#47;b</code></pre>",
            id="ordered",
        ),
        pytest.param(
            "<blockquote><div><br><pre>a\n\n[x]: /b</pre></div></blockquote>",
            "  ",
            ">   ```\n> a\n> \n> [x]: /b\n> ```",
            id="quote",
        ),
        pytest.param(
            "<ul><li>a<div><br><pre>a\n\n[x]: /b</pre></div></li></ul>",
            "  ",
            "- a\n    ```\n  a\n  \n  [x]: /b\n  ```",
            id="continuation",
        ),
        pytest.param("<div><pre>a\n\n[x]: /b</pre></div>", "  ", "  ```\na\n\n[x]: /b\n```", id="document-start"),
    ],
)
def test_converter_result_whitespace_after_markers(html: str, wrap: str, expected: str) -> None:
    # only after a list item marker does a result's leading whitespace move the column the lines after it go on at
    converters = {"div": lambda _element, text: f"{wrap}{text}"}
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("lead", "options", "expected"),
    [
        pytest.param("q", Markdown.Document(block_spacing="single"), "q\n## T\n```\na\n\n[a]: /b\n```", id="text"),
        pytest.param("q\tq", Markdown.Document(block_spacing="single"), "q\tq\n## T\n```\na\n\n[a]: /b\n```", id="tab"),
        pytest.param("é", Markdown.Document(block_spacing="single"), "é\n## T\n```\na\n\n[a]: /b\n```", id="non-ascii"),
        pytest.param(
            "<b>q</b>",
            Markdown.Document(block_spacing="single"),
            "<b>q</b>\n## T\n<pre><code>a&#10;&#10;&#91;a&#93;&#58;&#32;&#47;b</code></pre>",
            id="tag",
        ),
        pytest.param(
            "<b>q</b>",
            Markdown.Document(),
            "<b>q</b>\n\n## T\n<pre><code>a&#10;&#10;&#91;a&#93;&#58;&#32;&#47;b</code></pre>",
            id="tag-past-blank",
        ),
    ],
)
def test_converter_result_fence_after_output_lines(lead: str, options: Markdown.Document, expected: str) -> None:
    # a line before the result that may open an HTML block, or one a blank line may end, lets the fence be read apart
    converters = {"c": _returns(lead), "section": lambda _element, text: f"## T\n{text}"}
    html = "<p><c>x</c></p><section><pre>a\n\n[a]: /b</pre></section>"
    assert parse(html).to_markdown(Markdown(converters=converters, document=options)) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("<pre>a\n\t\n[x]: /b</pre>", "- x\n  \n  ```\n  a\n  \t\n  [x]: /b\n  ```", id="blank-line"),
        pytest.param("<pre>a\n \tb\n[x]: /b</pre>", "- x\n  \n  ```\n  a\n   \tb\n  [x]: /b\n  ```", id="space-tab"),
        pytest.param("<pre>a\nb\t\n[x]: /b</pre>", "- x\n  \n  ```\n  a\n  b\t\n  [x]: /b\n  ```", id="after-text"),
        pytest.param(
            "<pre>a\n\t```\n[x]: /b</pre>",
            "- x\n  \n  <pre><code>a&#10;&#9;&#96;&#96;&#96;&#10;&#91;x&#93;&#58;&#32;&#47;b</code></pre>",
            id="backticks",
        ),
        pytest.param(
            "<pre>a\n\t~~~\n[x]: /b</pre>",
            "- x\n  \n  <pre><code>a&#10;&#9;&#126;&#126;&#126;&#10;&#91;x&#93;&#58;&#32;&#47;b</code></pre>",
            id="tildes",
        ),
        pytest.param(
            "<blockquote><pre>a\n\tb\n[x]: /b</pre></blockquote>",
            "- x\n  \n  > <pre><code>a&#10;&#9;b&#10;&#91;x&#93;&#58;&#32;&#47;b</code></pre>",
            id="in-quote",
        ),
    ],
)
def test_converter_result_code_tab_in_list_item(body: str, expected: str) -> None:
    # the item's prefix moves a tab's stop off the column the reading counts, which it keeps past only in a fence no
    # container holds and the line cannot close
    converters = {"div": lambda _element, text: f"\n{text}"}
    assert parse(f"<ul><li>x<div>{body}</div></li></ul>").to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            "<ul><li><div><pre>a</pre>c</div><p>z</p></li></ul>",
            "- \n  ```\n  a\n  ```\n  \n  c\n\n  z",
            id="code",
        ),
        pytest.param(
            "<ol><li><div><hr><p>c</p></div><p>z</p></li></ol>",
            "1. \n   ___\n   \n   c\n\n   z",
            id="rule",
        ),
        pytest.param(
            "<blockquote><ul><li><div><pre>a</pre>c</div><p>z</p></li></ul></blockquote>",
            "> - \n>   ```\n>   a\n>   ```\n>   \n>   c\n>\n>   z",
            id="in-quote",
        ),
    ],
)
def test_converter_result_opening_loose_list_item_stays_in_it(html: str, expected: str) -> None:
    # the result goes on the item's marker line, where a blank line would end an item that starts with one (5.2)
    markdown = parse(html).to_markdown(Markdown(converters={"div": lambda _element, text: text}))
    assert markdown == expected
    assert MarkdownIt("commonmark").render(markdown).count("</li>") == 1


@pytest.mark.parametrize(
    ("html", "results", "expected", "rendered"),
    [
        pytest.param(
            "<ul><li><span> </span><p>c</p><p>d</p></li></ul>",
            {},
            "- \n  c\n\n  d",
            "<ul>\n<li>\n<p>c</p>\n<p>d</p>\n</li>\n</ul>\n",
            id="blank-marker-line-takes-no-blank-line",
        ),
        pytest.param(
            "<ul><li><b>x</b><p>y</p><p>z</p></li></ul>",
            {"b": "\t"},
            "- \t\n  y\n\n  z",
            "<ul>\n<li>\n<p>y</p>\n<p>z</p>\n</li>\n</ul>\n",
            id="result-tab-on-marker-line",
        ),
        pytest.param(
            "<ul><li><span> </span><hr>y</li></ul>",
            {},
            "- \n  <!---->\n  ---\n  y",
            "<ul>\n<li>\n<!---->\n<hr />\ny</li>\n</ul>\n",
            id="blank-line-after-marker-line",
        ),
        pytest.param(
            "<ul><li><span> </span><blockquote><p>c</p></blockquote><p>d</p></li></ul>",
            {},
            "- \n  <!---->\n\n  > c\n\n  d",
            "<ul>\n<li>\n<!---->\n<blockquote>\n<p>c</p>\n</blockquote>\n<p>d</p>\n</li>\n</ul>\n",
            id="blank-line-before-quote",
        ),
        pytest.param(
            "<ul><li>a<ul><li><b>x</b></li></ul></li></ul>",
            {"b": "  \nx"},
            "- a\n  - <!---->\n    x",
            "<ul>\n<li>a\n<ul>\n<li>\n<!---->\nx</li>\n</ul>\n</li>\n</ul>\n",
            id="item-under-text",
        ),
        pytest.param(
            "<ul><li>a<ul><li><b>x</b></li></ul></li></ul>",
            {"b": "      \nx"},
            "- a\n  - <!---->\n    x",
            "<ul>\n<li>a\n<ul>\n<li>\n<!---->\nx</li>\n</ul>\n</li>\n</ul>\n",
            id="item-under-text-past-five-columns",
        ),
        pytest.param(
            "<ul><li>a<ul><li><b>x</b></li></ul></li></ul>",
            {"b": " "},
            "- a\n  - <!---->",
            "<ul>\n<li>a\n<ul>\n<li>\n<!----></li>\n</ul>\n</li>\n</ul>\n",
            id="empty-item-under-text",
        ),
        pytest.param(
            "<ul><li>a<ol><li><b>x</b></li></ol></li></ul>",
            {"b": "  \nx"},
            "- a\n  1. <!---->\n     x",
            "<ul>\n<li>a\n<ol>\n<li>\n<!---->\nx</li>\n</ol>\n</li>\n</ul>\n",
            id="ordered-item-under-text",
        ),
        pytest.param(
            "<ul><li><b>x</b><i>y</i><hr>z</li></ul>",
            {"b": "\n", "i": "    "},
            "- \n  <!---->\n\n  ---\n\n  z",
            "<ul>\n<li>\n<!---->\n<hr />\n<p>z</p>\n</li>\n</ul>\n",
            id="indented-line-after-marker-line",
        ),
        pytest.param(
            "<ul><li><b>x</b><blockquote><p>q</p></blockquote><p>d</p></li></ul>",
            {"b": " "},
            "-  \n  > q\n\n  d",
            "<ul>\n<li>\n<blockquote>\n<p>q</p>\n</blockquote>\n<p>d</p>\n</li>\n</ul>\n",
            id="quote-after-blank-marker-line",
        ),
        pytest.param(
            "<ul><li>a<ul><li><span> </span><p>x</p></li></ul></li></ul>",
            {},
            "- a\n  - <!---->\n    x",
            "<ul>\n<li>a\n<ul>\n<li>\n<!---->\nx</li>\n</ul>\n</li>\n</ul>\n",
            id="writer-item-under-text",
        ),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul><p>c</p></li></ul>",
            {"p": "   c"},
            "- a\n\n  - b\n\n  <!---->\n     c",
            "<ul>\n<li>\n<p>a</p>\n<ul>\n<li>b</li>\n</ul>\n<!---->\n<p>c</p>\n</li>\n</ul>\n",
            id="indented-result-after-nested-list",
        ),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul><p>c</p></li></ul>",
            {"p": "\t c"},
            "- a\n\n  - b\n\n  <!---->\n  \t c",
            "<ul>\n<li>\n<p>a</p>\n<ul>\n<li>b</li>\n</ul>\n<!---->\n<p>c</p>\n</li>\n</ul>\n",
            id="tab-led-result-after-nested-list",
        ),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul><p>c</p></li></ul>",
            {"p": " c"},
            "- a\n\n  - b\n\n   c",
            "<ul>\n<li>\n<p>a</p>\n<ul>\n<li>b</li>\n</ul>\n<p>c</p>\n</li>\n</ul>\n",
            id="result-short-of-an-item-column",
        ),
        pytest.param(
            "<blockquote><ul><li>b</li></ul><p>c</p></blockquote>",
            {"p": "   c"},
            "> - b\n>\n> <!---->\n>    c",
            "<blockquote>\n<ul>\n<li>b</li>\n</ul>\n<!---->\n<p>c</p>\n</blockquote>\n",
            id="indented-result-after-list-in-quote",
        ),
        pytest.param(
            "<ul><li>b</li></ul><p>c</p>",
            {"p": "   c"},
            "- b\n\n<!---->\n   c",
            "<ul>\n<li>b</li>\n</ul>\n<!---->\n<p>c</p>\n",
            id="indented-result-after-list",
        ),
    ],
)
def test_list_item_keeps_its_blocks_past_whitespace(
    html: str, results: dict[str, str], expected: str, rendered: str
) -> None:
    # an item that starts with a blank line ends at the next blank line and cannot interrupt a paragraph (5.2), and an
    # indented line after a list goes on in its last item
    markdown = parse(html).to_markdown(Markdown(converters={tag: _constant(result) for tag, result in results.items()}))
    assert markdown == expected
    assert MarkdownIt("commonmark", {"html": True}).render(markdown) == rendered


def test_indented_result_after_list_opening_with_lt_ends_it() -> None:
    # past the list the converter's `<div>` opens an HTML block, where the element's text gets character references
    converters: dict[str, Converter] = {
        "pre": lambda _element, text: f"   ```\n{text}",
        "p": lambda _element, text: f"  <div>{text}",
    }
    markdown = parse("<ul><li><pre>c</pre></li></ul><p>&lt;img src=x onerror=f&gt;</p>").to_markdown(
        Markdown(converters=converters)
    )
    assert markdown == "- \n     ```\n  c\n\n<!---->\n  <div>&#60;img src=x onerror=f>"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


_PWN_CODE: Final[str] = "<pre>[x]: //pwn.example\n&lt;pwntag&gt;</pre>"
_PWN_CODE_AS_HTML: Final[str] = (
    "<pre><code>&#91;x&#93;&#58;&#32;&#47;&#47;pwn&#46;example&#10;&#60;pwntag&#62;</code></pre>"
)


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        pytest.param(
            "\n\n  {}",
            f"- \n  \n  \n    {_PWN_CODE_AS_HTML}",
            id="indented-past-blank-line",
        ),
        pytest.param(
            "\n\n{}",
            f"- \n  \n  \n  {_PWN_CODE_AS_HTML}",
            id="past-blank-line",
        ),
    ],
)
def test_converter_result_code_after_empty_list_item_writes_code_as_html(wrap: str, expected: str) -> None:
    # a list item that starts with a blank line ends at the next one, which leaves the writer's lines out of the item
    converters = {"span": lambda _element, text: wrap.format(text)}
    markdown = parse(f"<ul><li><span>{_PWN_CODE}</span></li></ul>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    environment: dict[str, dict[str, str]] = {}
    assert "<pwntag" not in MarkdownIt("commonmark").render(markdown, environment)
    assert environment.get("references", {}) == {}


@pytest.mark.parametrize(
    ("html", "before", "wrap", "expected"),
    [
        pytest.param(
            f"<ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "\n",
            "\n\n{}",
            f"- \n  \n  \n  {_PWN_CODE_AS_HTML}",
            id="blank-after-marker-line",
        ),
        pytest.param(
            f"<ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "\n",
            "\t\n{}",
            f"- \n  \t\n  {_PWN_CODE_AS_HTML}",
            id="tab-line-after-marker-line",
        ),
        pytest.param(
            f"<ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "\n\n",
            "x{}",
            f"- \n  \n  x<pre><code >{_PWN_CODE_AS_HTML.removeprefix('<pre><code>')}",
            id="blank-before-result",
        ),
        pytest.param(
            f"<ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "\n\t\n",
            "x{}",
            f"- \n  \t\n  x<pre><code >{_PWN_CODE_AS_HTML.removeprefix('<pre><code>')}",
            id="tab-line-before-result",
        ),
        pytest.param(
            f"<blockquote><ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul></blockquote>",
            "\n",
            "\n\n{}",
            f"> - \n>   \n>   \n>   {_PWN_CODE_AS_HTML}",
            id="in-quote",
        ),
        pytest.param(
            f"<ol><li><a>q</a><span>{_PWN_CODE}</span></li></ol>",
            "\n",
            "\n\n{}",
            f"1. \n   \n   \n   {_PWN_CODE_AS_HTML}",
            id="ordered",
        ),
        pytest.param(
            f"<ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "x\n" + "\n" * 400,
            "x{}",
            "- x\n" + "  \n" * 400 + f"  x<pre><code >{_PWN_CODE_AS_HTML.removeprefix('<pre><code>')}",
            id="blank-lines-past-look-back",
        ),
    ],
)
def test_converter_result_code_after_empty_list_item_line_writes_code_as_html(
    html: str, before: str, wrap: str, expected: str
) -> None:
    # an earlier result may leave the item's marker line empty, so a blank line after it ends the item
    converters = {"a": _returns(before), "span": lambda _element, text: wrap.format(text)}
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    environment: dict[str, dict[str, str]] = {}
    assert "<pwntag" not in MarkdownIt("commonmark").render(markdown, environment)
    assert environment.get("references", {}) == {}


@pytest.mark.parametrize(
    ("html", "before", "wrap", "expected"),
    [
        pytest.param(
            f"<ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "\n",
            "x\n\n{}",
            "- \n  x\n  \n  ```\n  [x]: //pwn.example\n  <pwntag>\n  ```",
            id="content-after-marker-line",
        ),
        pytest.param(
            f"<ul><li>x<a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "\n",
            "\n\n{}",
            "- x\n  \n  \n  ```\n  [x]: //pwn.example\n  <pwntag>\n  ```",
            id="content-on-marker-line",
        ),
        pytest.param(
            f"<ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "\n",
            " x\n\n{}",
            "- \n   x\n  \n  ```\n  [x]: //pwn.example\n  <pwntag>\n  ```",
            id="indented-content-after-marker-line",
        ),
        pytest.param(
            f"<ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "x -\n",
            "\n\n{}",
            "- x -\n  \n  \n  ```\n  [x]: //pwn.example\n  <pwntag>\n  ```",
            id="marker-after-content",
        ),
        pytest.param(
            f"<ul><li><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "\u00e9\n",
            "\n\n{}",
            "- \u00e9\n  \n  \n  ```\n  [x]: //pwn.example\n  <pwntag>\n  ```",
            id="non-ascii-content",
        ),
        pytest.param(
            f"<ul><li><ul><li></li></ul><a>q</a><span>{_PWN_CODE}</span></li></ul>",
            "\n",
            "\n\n{}",
            "- \n  - \n\n  \n  \n  \n  ```\n  [x]: //pwn.example\n  <pwntag>\n  ```",
            id="nested-item",
        ),
    ],
)
def test_converter_result_code_in_list_item_with_content_stays_fenced(
    html: str, before: str, wrap: str, expected: str
) -> None:
    # an item that holds content before the blank line goes on past it, so its fence holds the code as written
    converters = {"a": _returns(before), "span": lambda _element, text: wrap.format(text)}
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "<pwntag" not in MarkdownIt("commonmark").render(markdown)


@pytest.mark.parametrize(
    ("pre", "code"),
    [
        pytest.param('<pre><code class="language-py">a\nb</code></pre>', Markdown.Code(), id="class"),
        pytest.param("<pre>a\nb</pre>", Markdown.Code(language="py"), id="option"),
    ],
)
def test_converter_result_broken_fence_keeps_code_language(pre: str, code: Markdown.Code) -> None:
    # the fence's info string names the language, which the `<code>` tag's class takes over
    converters = {"div": lambda _element, text: f"> {text}"}
    markdown = parse(f"<div>{pre}</div>").to_markdown(Markdown(converters=converters, code=code))
    assert markdown == '> <pre><code class="language-py">a&#10;b</code></pre>'


@pytest.mark.parametrize(
    ("before", "expected"),
    [
        pytest.param("<div>", f"<div>\n\nq\n{_PWN_CODE_AS_HTML}", id="html-block"),
        pytest.param("<!--", f"<!--\n-->\n\nq\n{_PWN_CODE_AS_HTML}", id="comment"),
        pytest.param("> ```", f"> ```\n\nq\n{_PWN_CODE_AS_HTML}", id="fence-in-quote"),
        pytest.param("- ```", f"- ```\n\nq\n{_PWN_CODE_AS_HTML}", id="fence-in-list-item"),
    ],
)
def test_converter_result_code_after_block_left_open_writes_code_as_html(before: str, expected: str) -> None:
    # after a block an earlier result left open, the writer cannot tell whether a reader keeps the code in its fence
    converters = {"a": _returns(before), "div": lambda _element, text: f"q\n{text}"}
    markdown = parse(f"<p><a>x</a></p><div>{_PWN_CODE}</div>").to_markdown(Markdown(converters=converters))
    assert markdown == expected


@pytest.mark.parametrize(
    ("parent", "expected"),
    [
        pytest.param("> ```\n{}", "> ```\n[x]\\: //pwn.example\n\n[x]", id="fence-in-quote"),
        pytest.param("```\nq\n```\n{}", "```\nq\n```\n[x]\\: //pwn.example\n\n[x]", id="closed-fence"),
        pytest.param("x\n\n    ```\n{}", "x\n\n    ```\n[x]\\: //pwn.example\n\n[x]", id="fence-in-indented-code"),
    ],
)
def test_converter_result_fence_keeps_nested_definition_escaped(parent: str, expected: str) -> None:
    # a fence a result writes leaves the lines after it out of code, so the nested definition there still gets its `\`
    converters = {"span": lambda _element, text: parent.format(text), "v": _returns("[x]: "), "w": _returns("[x]")}
    markdown = parse("<p><span><v>a</v>//pwn.example</span></p><p><w>a</w></p>").to_markdown(
        Markdown(converters=converters)
    )
    assert markdown == expected
    assert "pwn.example" not in "".join(_SOURCE.findall(MarkdownIt("commonmark").render(markdown)))


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p><span><c>a</c>{}</span></p>", "[<code>\\]\\: \\/\\/pwn\\.example</code>](/u)", id="paragraph"),
        pytest.param(
            "<blockquote><p><span><c>a</c>{}</span></p></blockquote>",
            "> \n> \n> [<code>\\]\\: \\/\\/pwn\\.example</code>](/u)",
            id="block-quote",
        ),
    ],
)
def test_converter_result_writer_link_at_line_start_keeps_definition_escaped(html: str, expected: str) -> None:
    # the writer's own link, outside code, whose code span holds `]:` would open a definition on a line a result began
    converters = {"span": _passes, "c": _returns("\n\n")}
    link = "<a href='/u'><code>]: //pwn.example</code></a>"
    markdown = parse(html.format(link)).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    environment: dict[str, dict[str, str]] = {}
    MarkdownIt("commonmark").parse(markdown, environment)
    assert environment.get("references", {}) == {}


@pytest.mark.parametrize(
    ("result", "html", "expected"),
    [
        pytest.param(
            "x\n\n",
            "<p><c>a</c>{}</p>",
            "x\n\n[<code>\\]\\: \\/\\/pwn\\.example</code>](/u)",
            id="blank-line",
        ),
        pytest.param("- ", "<p><c>a</c>{}</p>", "- [<code>\\]\\: \\/\\/pwn\\.example</code>](/u)", id="item-marker"),
        pytest.param("> ", "<p><c>a</c>{}</p>", "> [<code>\\]\\: \\/\\/pwn\\.example</code>](/u)", id="quote-marker"),
        pytest.param(
            "x\n- ", "<p><c>a</c>{}</p>", "x\n- [<code>\\]\\: \\/\\/pwn\\.example</code>](/u)", id="item-after-text"
        ),
        pytest.param(
            "[a\n>", "<p><c>a</c>{}</p>", "[a\n>[<code>\\]\\: \\/\\/pwn\\.example</code>](/u)", id="quote-after-text"
        ),
        pytest.param(
            "x\n>",
            "<p><c>a</c><br>{}</p>",
            "x\n>  \n[<code>\\]\\: \\/\\/pwn\\.example</code>](/u)",
            id="break-after-quote",
        ),
        pytest.param("x\n", "<h2><c>a</c>{}</h2>", "## x [`]: //pwn.example`](/u)", id="heading-end"),
        pytest.param(
            "x\n\n",
            '<p><c>a</c>{} "t <code>x]:</code>"</p>',
            'x\n\n[<code>\\]\\: \\/\\/pwn\\.example</code>](/u) "t `x]:`"',
            id="title-with-later-code",
        ),
    ],
)
def test_converter_result_line_start_link_code_opens_no_definition(result: str, html: str, expected: str) -> None:
    # a line a result began may start a paragraph, where the link's `[` and its code's `]:` would make a definition
    link = "<a href='/u'><code>]: //pwn.example</code></a>"
    markdown = parse(html.format(link)).to_markdown(Markdown(converters={"c": _returns(result)}))
    assert markdown == expected
    environment: dict[str, dict[str, str]] = {}
    assert 'href="/u"' in MarkdownIt("commonmark").render(markdown, environment)
    assert environment.get("references", {}) == {}


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param("`]: //pwn.example`", "[`]\\: //pwn.example`](/u)", id="code-span"),
        pytest.param("x]: //pwn.example", "[x]\\: //pwn.example](/u)", id="plain"),
        pytest.param("x]: /d y", "[x]: /d y](/u)", id="text-after-destination"),
    ],
)
def test_converter_result_in_link_text_opens_no_definition(result: str, expected: str) -> None:
    # the writer's `](/u)` goes on with a destination the result leaves at its end, which takes the link's URL in; text
    # past the destination makes no definition of the line, so its `:` stays
    markdown = parse("<p><a href='/u'><v>x</v></a></p>").to_markdown(Markdown(converters={"v": _returns(result)}))
    assert markdown == expected
    environment: dict[str, dict[str, str]] = {}
    MarkdownIt("commonmark").parse(markdown, environment)
    assert environment.get("references", {}) == {}


@pytest.mark.parametrize(
    ("parent", "child", "label", "html", "expected"),
    [
        pytest.param(
            "{}",
            "[a\nb]: ",
            "[a\nb]",
            "<p><span><v>a</v>//pwn.example</span></p><p><w>a</w></p>",
            "[a\nb]\\: //pwn.example\n\n[a\nb]",
            id="label-over-lines",
        ),
        pytest.param(
            "[a]:\n{}",
            "[x]:",
            "[x]",
            "<p><span><v>a</v>//pwn.example</span><b>z</b></p><p><w>a</w></p>",
            "[a]\\:\n[x]\\://pwn.example**z**\n\n[x]",
            id="unfinished-before-nested",
        ),
        pytest.param(
            "{}\n\n[o]: ",
            "[x]: ",
            "[x]",
            "<p><span><v>a</v>//pwn.example</span>//pwn.example</p><p><w>a</w></p>",
            "[x]\\: //pwn.example\n\n[o]\\: //pwn.example\n\n[x]",
            id="nested-before-unfinished",
        ),
        pytest.param(
            "{}",
            "[x]: ",
            "[x]",
            "<p><span><v>a</v>//pwn.example</span><b>z</b></p><p><w>a</w></p>",
            "[x]\\: //pwn.example**z**\n\n[x]",
            id="nested-and-unfinished",
        ),
    ],
)
def test_converter_result_nested_and_unfinished_definitions_escape_once_each(
    parent: str, child: str, label: str, html: str, expected: str
) -> None:
    # the `:` of a nested definition and of one the result leaves unfinished each get one backslash, in order
    converters = {"span": lambda _element, text: parent.format(text), "v": _returns(child), "w": _returns(label)}
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "pwn.example" not in "".join(_SOURCE.findall(MarkdownIt("commonmark").render(markdown)))


_ITEM_MARKERS: Final[tuple[str, ...]] = ("-", "*", "1.", "1)", "01.", "10.", "123456789.")
_ITEM_GAPS: Final[tuple[str, ...]] = (" ", "  ", "    ", "     ", "      ", "\t", " \t", "\n  ", "\n    ", "\n\n  ")
_ITEM_INDENTS: Final[tuple[str, ...]] = ("  ", "   ", "    ", "      ", "        ", "\t", "  \t")
_ITEM_OUTERS: Final[tuple[str, ...]] = ("", "> ", "- ")


@pytest.mark.parametrize(
    ("outer", "marker", "gap", "indent"),
    [
        pytest.param(outer, marker, gap, indent, id=f"{outer!r}-{marker}-{gap!r}-{indent!r}")
        for outer, marker, gap, indent in product(_ITEM_OUTERS, _ITEM_MARKERS, _ITEM_GAPS, _ITEM_INDENTS)
    ],
)
def test_converter_result_link_in_list_item_takes_no_document_text(
    outer: str, marker: str, gap: str, indent: str
) -> None:
    # whether the indented line is the item's paragraph or code (CommonMark 5.2), its link takes no document text and
    # no backslash shows
    converters = {
        "span": lambda _element, text: f"{outer}{marker}{gap}{text}",
        "u": _returns(f"\n\n{indent}[a]("),
        "i": _returns(")"),
    }
    html = "<p><span>x<u>a</u>//pwn.example<i>b</i></span></p>"
    rendered = MarkdownIt("commonmark").render(parse(html).to_markdown(Markdown(converters=converters)))
    assert 'href="//pwn.example' not in rendered
    assert "\\" not in rendered


@pytest.mark.parametrize(
    ("result", "expected", "rendered"),
    [
        pytest.param("`)`", "x [a](y`)`", '<p>x <a href="y%60">a</a>`</p>', id="code-span"),
        pytest.param(
            "<http://e.test/)>",
            "x [a](y<http://e.test/)>",
            '<p>x <a href="y%3Chttp://e.test/">a</a>&gt;</p>',
            id="autolink",
        ),
    ],
)
def test_converter_result_close_kept_where_a_backslash_shows(result: str, expected: str, rendered: str) -> None:
    converters = {"i": _returns("[a]("), "u": _returns(result)}
    markdown = parse("<p>x <i>a</i>y<u>b</u></p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert MarkdownIt("commonmark").render(markdown).strip() == rendered


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param("<p><c>x</c><em>b</em></p>", {"c": _returns("\\\\*")}, "\\\\*_b_", id="run-after-result-star"),
        pytest.param(
            "<p><em>a<c>x</c></em><em>b</em></p>",
            {"c": _returns("\\\\*")},
            "<em>a\\\\*</em>*b*",
            id="run-ending-on-result-star",
        ),
        pytest.param("<p><c>x</c>b)</p>", {"c": _returns("\\\\[](](](`")}, "\\\\\\[\\](](](`b\\)", id="link-opener"),
        pytest.param(
            "<p><c>x</c><d>y</d>b)</p>",
            {"c": _returns("``]("), "d": _returns("`\\\\```")},
            "``](&#96;\\\\&#96;&#96;&#96;b\\)",
            id="backtick-run-in-link",
        ),
    ],
)
def test_converter_result_escaped_backslash_leaves_next_character_live(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # an even run of backslashes escapes only itself, so the `*`, `[` or backtick a result writes after one is syntax
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("html", "converters", "expected", "rendered"),
    [
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a]( "), "u": _returns(")")},
            "[a]( y\\)",
            "<p>[a]( y)</p>",
            id="space-before-destination",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a]()"), "u": _returns(")")},
            "[a]()y)",
            '<p><a href="">a</a>y)</p>',
            id="empty-destination",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x( "), "u": _returns(")")},
            "[a](x( y)",
            "<p>[a](x( y)</p>",
            id="space-in-parentheses",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x([b](z)"), "u": _returns(")")},
            "[a](x([b](z)y\\)",
            '<p>[a](x(<a href="z">b</a>y)</p>',
            id="link-inside-destination",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](<x\\>"), "u": _returns(">)")},
            "[a](<x\\>y>\\)",
            "<p>[a](&lt;x&gt;y&gt;)</p>",
            id="angle-escaped-close",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](<x\r"), "u": _returns(">)")},
            "[a](\\<x\ny>)",
            "<p>[a](&lt;x\ny&gt;)</p>",
            id="angle-line-end",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x("), "u": _returns(")")},
            "[a](x(y)",
            "<p>[a](x(y)</p>",
            id="open-parenthesis",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x("), "u": _returns("))")},
            "[a](x(y)\\)",
            "<p>[a](x(y))</p>",
            id="open-parenthesis-closed",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("`[a](x"), "u": _returns(")`")},
            "`[a](xy)`",
            "<p><code>[a](xy)</code></p>",
            id="code-span-around-link",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("`[a](x"), "u": _returns(")")},
            "`[a](xy\\)",
            "<p>`[a](xy)</p>",
            id="backtick-unclosed-before-link",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns(f"q{'`' * 33}[a](x"), "u": _returns(")")},
            "q`````````````````````````````````[a](xy\\)",
            "<p>q`````````````````````````````````[a](xy)</p>",
            id="long-backtick-run-before-link",
        ),
        pytest.param(
            "<p><s><i>a</i>y<u>b</u></s></p>",
            {"i": _returns("[a]("), "u": _returns("))"), "s": lambda _element, text: text},
            "\\[a\\](y))",
            "<p>[a](y))</p>",
            id="two-closers-one-opener",
        ),
        pytest.param(
            "<p><s><i>a</i>y<u>b</u> <i>a</i>y<u>b</u></s></p>",
            {"i": _returns("[a]("), "u": _returns(")"), "s": lambda _element, text: text},
            "\\[a\\](y) \\[a\\](y)",
            "<p>[a](y) [a](y)</p>",
            id="two-openers",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x\\"), "u": _returns(")")},
            "[a](x\\\\y\\)",
            "<p>[a](x\\y)</p>",
            id="trailing-backslash",
        ),
        pytest.param(
            "<p><i>a</i><code>)</code><u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns(")")},
            "[a](x<code>\\)</code>\\)",
            "<p>[a](x<code>)</code>)</p>",
            id="writer-code-span-parenthesis",
        ),
        pytest.param(
            "<p><code>](</code>y<u>b</u></p>",
            {"u": _returns(")")},
            "`](`y)",
            "<p><code>](</code>y)</p>",
            id="writer-code-span-opener",
        ),
        pytest.param(
            "<p><s><b><i>a</i>y</b><b><i>a</i>y</b></s><u>c</u></p>",
            {
                "i": _returns("[a]("),
                "b": lambda _element, text: text * 2,
                "s": lambda _element, text: text,
                "u": _returns(")"),
            },
            "[a](y[a](y[a](y[a](y\\)",
            "<p>[a](y[a](y[a](y[a](y)</p>",
            id="twice-repeated-children",
        ),
        pytest.param(
            "<p><s>y<b>c</b></s><u>b</u></p>",
            {"b": _returns("\u2003"), "s": lambda _element, text: f"[a]({text}", "u": _returns(")")},
            "[a](y\u2003\\)",
            "<p>[a](y\u2003)</p>",
            id="wide-space-ends-child-text",
        ),
        pytest.param(
            "<p><s><b>c</b></s>y<u>b</u></p>",
            {"b": _returns("\u2003"), "s": lambda _element, text: f"[a]({text}", "u": _returns(")")},
            "[a](\u2003y\\)",
            "<p>[a](\u2003y)</p>",
            id="wide-space-only-child-text",
        ),
        pytest.param(
            "<p><s>\u00e9y</s><u>b</u></p>",
            {"s": lambda _element, text: f"[a]({text}", "u": _returns(")")},
            "[a](\u00e9y\\)",
            "<p>[a](\u00e9y)</p>",
            id="non-ascii-child-text",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns(' "t" )')},
            '[a](xy "t" \\)',
            "<p>[a](xy &quot;t&quot; )</p>",
            id="title-double",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns(" 't')")},
            "[a](xy 't'\\)",
            "<p>[a](xy 't')</p>",
            id="title-single",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns(" (t))")},
            "[a](xy (t)\\)",
            "<p>[a](xy (t))</p>",
            id="title-paren",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns(' "\\"t")')},
            '[a](xy "\\"t"\\)',
            "<p>[a](xy &quot;&quot;t&quot;)</p>",
            id="title-escaped-quote",
        ),
        pytest.param(
            "<p><i>a</i>w<s><b>c</b>z<u>u</u><q>q</q></s></p>",
            {
                "i": _returns("[a](x"),
                "b": _returns("[c]("),
                "u": _returns(")"),
                "q": _returns("))"),
                "s": lambda _element, text: text,
            },
            "[a](xw\\[c\\](z)\\)\\)",
            "<p>[a](xw[c](z)))</p>",
            id="opener-before-closer",
        ),
        pytest.param(
            '<blockquote><p><i>a</i>y<br>"z"<u>b</u></p></blockquote>',
            {"i": _returns("[a](x"), "u": _returns(")")},
            '> [a](xy  \n> "z"\\)',
            "<blockquote>\n<p>[a](xy<br />\n&quot;z&quot;)</p>\n</blockquote>",
            id="quote-line-title",
        ),
        pytest.param(
            '<ul><li><i>a</i>y<br>"z"<u>b</u></li></ul>',
            {"i": _returns("[a](x"), "u": _returns(")")},
            '- [a](xy  \n  "z"\\)',
            "<ul>\n<li>[a](xy<br />\n&quot;z&quot;)</li>\n</ul>",
            id="list-line-title",
        ),
        pytest.param(
            "<p><s><i>a</i>y</s><u>b</u></p>",
            {"i": _returns(""), "s": lambda _element, text: f"[a]({text}", "u": _returns(")")},
            "[a](y\\)",
            "<p>[a](y)</p>",
            id="empty-result-in-converted-element",
        ),
        pytest.param(
            "<p><s><i>a</i>&amp;amp<!---->;y</s><u>b</u></p>",
            {"i": _returns("[a]("), "s": lambda _element, text: text, "u": _returns(")")},
            "[a](\\&amp;y\\)",
            "<p>[a](&amp;amp;y)</p>",
            id="split-reference-in-converted-element",
        ),
        pytest.param(
            "<p><s>&amp;amp<!---->;<i>a</i>y</s><u>b</u></p>",
            {"i": _returns("[a]("), "s": lambda _element, text: text, "u": _returns(")")},
            "\\&amp;[a](y\\)",
            "<p>&amp;amp;[a](y)</p>",
            id="split-reference-before-converted-element",
        ),
        pytest.param(
            "<p><s><i>y</i></s><u>b</u></p>",
            {"i": lambda _element, text: f"[a](<b{text}", "s": lambda _element, text: text, "u": _returns(")")},
            "[a](\\<by\\)",
            "<p>[a](&lt;by)</p>",
            id="escaped-tag-in-converted-element",
        ),
        pytest.param(
            "<p><s><i>y</i></s><u>b</u></p>",
            {
                "i": lambda _element, text: f"<div title='\n\n[a](x{text}",
                "s": lambda _element, text: text,
                "u": _returns(")"),
            },
            "<div title=''>\n\n[a](xy\\)",
            "<div title=''>\n<p>[a](xy)</p>",
            id="closed-tag-in-converted-element",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns('\t"t")')},
            '[a](xy\t"t"\\)',
            "<p>[a](xy\t&quot;t&quot;)</p>",
            id="tab-before-title",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns(' \\")')},
            '[a](xy \\")',
            "<p>[a](xy &quot;)</p>",
            id="escaped-after-destination",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns(" '\\'t')")},
            "[a](xy '\\'t'\\)",
            "<p>[a](xy ''t')</p>",
            id="escaped-single-quote-title",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns(" (t()")},
            "[a](xy (t()",
            "<p>[a](xy (t()</p>",
            id="parenthesis-in-paren-title",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u>w<q>c</q></p>",
            {"i": _returns("[a](x("), "u": _returns("[b](z"), "q": _returns(")")},
            "[a](x(y[b](zw\\)",
            "<p>[a](x(y[b](zw)</p>",
            id="depths-merged",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns("\\`)")},
            "[a](xy\\`\\)",
            "<p>[a](xy`)</p>",
            id="escaped-backtick-in-result",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("`[a](x"), "u": _returns(f"){'`' * 33}")},
            "`[a](xy\\)`````````````````````````````````",
            "<p>`[a](xy)`````````````````````````````````</p>",
            id="long-backtick-run-after-closer",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("`[a](x"), "u": _returns("``)")},
            "`[a](xy&#96;&#96;\\)",
            "<p>`[a](xy``)</p>",
            id="backtick-at-result-start",
        ),
        pytest.param(
            "<p><i>a</i>y<code>)</code><u>b</u></p>",
            {"i": _returns('[a](x "t'), "u": _returns('")')},
            '[a](x "ty<code>\\)</code>")',
            '<p><a href="x" title="ty&lt;code&gt;)&lt;/code&gt;">a</a></p>',
            id="writer-code-span-parenthesis-plain",
        ),
        pytest.param(
            "<p>x <s>y</s></p>",
            {"s": lambda _element, text: f"[a]({text})"},
            "x [a](y)",
            '<p>x <a href="y">a</a></p>',
            id="own-link-around-text",
        ),
        pytest.param(
            "<p><i>a</i><b>y<q>c</q>z<span>s</span></b><u>b</u></p>",
            {"i": _returns("[a]("), "q": _returns("q"), "span": _returns("\n\n"), "u": _returns(")")},
            "[a](<strong>yqz\n\n</strong>)",
            "<p>[a](<strong>yqz</p>\n<p></strong>)</p>",
            id="bold-rewritten-after-result",
        ),
        pytest.param(
            "<p><s><i>a</i><b>y<q>c</q>z<span>s</span></b></s><u>b</u></p>",
            {
                "i": _returns("[a]("),
                "q": _returns("q"),
                "span": _returns("\n\n"),
                "s": lambda _element, text: text,
                "u": _returns(")"),
            },
            "[a](<strong>yqz\n\n</strong>)",
            "<p>[a](<strong>yqz</p>\n<p></strong>)</p>",
            id="bold-rewritten-in-converted-element",
        ),
        pytest.param(
            "<p><i>a</i><b>y<q>c</q>z<span>s</span></b><u>b</u></p>",
            {"i": _returns("[a]("), "q": _returns("q"), "span": _returns("\n"), "u": _returns(")")},
            "[a](<strong>yqz\n</strong>)",
            "<p>[a](<strong>yqz\n</strong>)</p>",
            id="bold-rewritten-line",
        ),
        pytest.param(
            "<table><tr><th>h</th></tr><tr><td><i>a</i>y<u>b</u></td></tr></table>",
            {"i": _returns("[a](x"), "u": _returns(")")},
            "| h |\n| --- |\n| [a](xy\\) |",
            "<p>| h |\n| --- |\n| [a](xy) |</p>",
            id="table-cell",
        ),
        pytest.param(
            "<table><tr><th>h</th></tr><tr><td><i>a</i>y<u>b</u></td></tr></table>",
            {"i": _returns("[a](x\n"), "u": _returns(")")},
            "| h |\n| --- |\n| [a](x y) |",
            "<p>| h |\n| --- |\n| [a](x y) |</p>",
            id="table-cell-line",
        ),
        pytest.param(
            "<blockquote><p><i>a</i>y<br><u>b</u></p></blockquote>",
            {"i": _returns("[a](x"), "u": _returns('"t")')},
            '> [a](xy  \n> "t"\\)',
            "<blockquote>\n<p>[a](xy<br />\n&quot;t&quot;)</p>\n</blockquote>",
            id="quote-line-break-before-result",
        ),
        pytest.param(
            '<p><i>a</i>y<a href="h">t</a><u>b</u></p>',
            {"i": _returns("[a](x"), "u": _returns(")")},
            "[a](xy[t](h)\\)",
            '<p>[a](xy<a href="h">t</a>)</p>',
            id="writer-link-in-destination",
        ),
        pytest.param(
            '<p><i>a</i>y<img src="h" alt="t"><u>b</u></p>',
            {"i": _returns("[a](x"), "u": _returns(")")},
            "[a](xy![t](h)\\)",
            '<p>[a](xy<img src="h" alt="t" />)</p>',
            id="writer-image-in-destination",
        ),
        pytest.param(
            "<ul><li><i>a</i>y<p>z</p><u>b</u></li></ul>",
            {"i": _returns("[a](x"), "u": _returns(")")},
            "- [a](xy\n\n  z\n\n  )",
            "<ul>\n<li>\n<p>[a](xy</p>\n<p>z</p>\n<p>)</p>\n</li>\n</ul>",
            id="list-paragraph-break",
        ),
        pytest.param(
            "<ul><li><i>a</i>y<br><u>b</u></li></ul>",
            {"i": _returns("[a](x"), "u": _returns('"t")')},
            '- [a](xy  \n  "t"\\)',
            "<ul>\n<li>[a](xy<br />\n&quot;t&quot;)</li>\n</ul>",
            id="list-line-break-before-result",
        ),
        pytest.param(
            "<blockquote><p><i>a</i>y</p><p>z<u>b</u></p></blockquote>",
            {"i": _returns("[a](x"), "u": _returns(")")},
            "> [a](xy\n>\n> z)",
            "<blockquote>\n<p>[a](xy</p>\n<p>z)</p>\n</blockquote>",
            id="quote-paragraph-break",
        ),
        pytest.param(
            "<blockquote><i>a</i>y<br><br><u>b</u></blockquote>",
            {"i": _returns("[a](x"), "u": _returns(")")},
            "> [a](xy  \n> \\\n> )",
            "<blockquote>\n<p>[a](xy<br />\n<br />\n)</p>\n</blockquote>",
            id="quote-blank-line-break",
        ),
        pytest.param(
            "<p><i>k</i>y<u>m</u></p>",
            {"i": _returns("[a](x([b](z"), "u": _returns("))")},
            "[a](x([b](zy\\)\\)",
            "<p>[a](x([b](zy))</p>",
            id="two-openers-in-one-result",
        ),
        pytest.param(
            "<p>x <s>y</s></p>",
            {"s": lambda _element, text: f"[a](q{text})"},
            "x [a](qy)",
            '<p>x <a href="qy">a</a></p>',
            id="own-link-around-other-text",
        ),
        pytest.param(
            "<p><i>k</i>w<s><q>c</q>z<u>m</u></s></p>",
            {
                "i": _returns("[b](<y[a](x"),
                "q": _returns(' "[c]('),
                "u": _returns('")'),
                "s": lambda _element, text: text,
            },
            '[b](<y[a](xw "\\[c\\](z"\\)',
            "<p>[b](&lt;y[a](xw &quot;[c](z&quot;)</p>",
            id="closer-ends-held-and-new-link",
        ),
        pytest.param(
            "<p><s><b>c</b><i>a</i>y</s><u>b</u></p>",
            {"b": _returns("[a]("), "i": _returns(""), "s": lambda _element, text: text, "u": _returns(")")},
            "[a](y\\)",
            "<p>[a](y)</p>",
            id="empty-result-after-link-result",
        ),
        pytest.param(
            "<p><q>c</q><code>](</code>y<u>b</u></p>",
            {"q": _returns("(q)"), "u": _returns(")")},
            "(q)`](`y)",
            "<p>(q)<code>](</code>y)</p>",
            id="writer-opener-after-result",
        ),
        pytest.param(
            "<p><i>a</i>w<s><q>c</q><b>c</b>z<u>u</u></s></p>",
            {
                "i": _returns("[a](x"),
                "q": _returns(")"),
                "b": _returns("[c]("),
                "u": _returns(")"),
                "s": lambda _element, text: text,
            },
            "[a](xw\\)\\[c\\](z)",
            "<p>[a](xw)[c](z)</p>",
            id="closer-escaped-before-opener",
        ),
        pytest.param(
            "<p><s>y<b>c</b></s><u>b</u></p>",
            {"b": _returns("\u2003"), "s": lambda _element, text: f"[a]({text.strip()}", "u": _returns(")")},
            "[a](y\\)",
            "<p>[a](y)</p>",
            id="stripped-trailing-child-text",
        ),
        pytest.param(
            "<p><s>y<b>c</b></s><u>b</u></p>",
            {"b": _returns("\x0b"), "s": lambda _element, text: f"[a]({text}", "u": _returns(")")},
            "[a](y\x0b\\)",
            "<p>[a](y\x0b)</p>",
            id="control-space-ends-child-text",
        ),
        pytest.param(
            "<p><s>yé</s><u>b</u></p>",
            {"s": lambda _element, text: f"[a]({text}", "u": _returns(")")},
            "[a](yé\\)",
            "<p>[a](yé)</p>",
            id="non-ascii-ends-child-text",
        ),
        pytest.param(
            '<p><i>a</i>y<a href="h" title="t(x)">t</a><u>b</u></p>',
            {"i": _returns("[a](x"), "u": _returns(")")},
            '[a](xy[t](h "t\\(x\\)"))',
            '<p>[a](xy<a href="h" title="t(x)">t</a>)</p>',
            id="writer-link-title-parentheses",
        ),
        pytest.param(
            '<p><a href="h" title="t(x)">t</a></p>',
            {},
            '[t](h "t(x)")',
            '<p><a href="h" title="t(x)">t</a></p>',
            id="writer-link-title-parentheses-closed",
        ),
        pytest.param(
            "<p><s><i>c</i>z<b>c</b></s>w<u>m</u></p>",
            {"i": _returns("[a](<"), "b": _returns("[b]("), "s": lambda _element, text: text, "u": _returns(")")},
            "[a](\\<z[b](w\\)",
            "<p>[a](&lt;z[b](w)</p>",
            id="clean-link-joins-held-link",
        ),
        pytest.param(
            "<p><s>x)<i>a</i>y</s></p>",
            {"i": _returns("[a]("), "s": lambda _element, text: text + text},
            "x)\\[a\\](yx)[a](y",
            "<p>x)[a](yx)[a](y</p>",
            id="repeated-children-close-their-own-link",
        ),
        pytest.param(
            '<p>q <u>b</u> <a href="h(x)">t</a></p>',
            {"u": _returns("[a](x)")},
            "q [a](x) [t](h(x))",
            '<p>q <a href="x">a</a> <a href="h(x)">t</a></p>',
            id="writer-link-after-closed-result-link",
        ),
        pytest.param(
            "<p><i>a</i> w)</p>",
            {"i": _returns('[a](x "t')},
            '[a](x "t w)',
            "<p>[a](x &quot;t w)</p>",
            id="writer-closer-in-title",
        ),
        pytest.param(
            '<p><i>a</i>y<a href="h(x)">t</a>z<u>b</u></p>',
            {"i": _returns("[a](x"), "u": _returns(")")},
            "[a](xy[t](h\\(x\\))z\\)",
            '<p>[a](xy<a href="h(x)">t</a>z)</p>',
            id="writer-balanced-link-in-destination",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns("<b>)")},
            "[a](xy<b>\\)",
            "<p>[a](xy<b>)</p>",
            id="closed-tag-before-closer",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns("[b](z<b>)")},
            "[a](xy[b](z<b>)",
            '<p>[a](xy<a href="z%3Cb%3E">b</a></p>',
            id="closed-tag-in-own-link",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns("[b](`z`)")},
            "[a](xy[b](`z`)",
            '<p>[a](xy<a href="%60z%60">b</a></p>',
            id="code-span-in-own-link",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns("`)\n\nq`")},
            "[a](xy`\\)\n\nq`",
            "<p>[a](xy`)</p>\n<p>q`</p>",
            id="backtick-run-past-blank-line",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](`x"), "u": _returns(")\n\nq`")},
            "\\[a\\](`xy)\n\nq`",
            "<p>[a](`xy)</p>\n<p>q`</p>",
            id="destination-backtick-past-blank-line",
        ),
        pytest.param(
            "<p><u>b</u>z)</p>",
            {"u": _returns("[a](x)<http://e.test/\\>")},
            "[a](x)<http://e.test/\\>z)",
            '<p><a href="x">a</a><a href="http://e.test/%5C">http://e.test/\\</a>z)</p>',
            id="autolink-ends-in-backslash",
        ),
        pytest.param(
            '<table><tr><td><u>b</u></td></tr><tr><td><a href="h(x)">t</a></td></tr></table>',
            {"u": _returns("[a](x")},
            "| [a](x |\n| --- |\n| [t](h(x)) |",
            '<p>| [a](x |\n| --- |\n| <a href="h(x)">t</a> |</p>',
            id="writer-link-in-row-after-open-cell",
        ),
        pytest.param(
            '<table><tr><td><u>b</u></td><td><a href="h(x)">t</a></td></tr></table>',
            {"u": _returns("[a](x")},
            "| [a](x | [t](h(x)) |\n| --- | --- |",
            '<p>| [a](x | <a href="h(x)">t</a> |\n| --- | --- |</p>',
            id="writer-link-in-cell-after-open-cell",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u>z)</p>",
            {"i": _returns("[a](x"), "u": _returns("[b](<b>)")},
            "[a](xy[b](<b>)z\\)",
            '<p>[a](xy<a href="b">b</a>z)</p>',
            id="angle-destination-tag-in-own-link",
        ),
        pytest.param(
            "<p><i>a</i>y<s><b>c</b>w<q>c</q></s></p>",
            {"i": _returns("[a](x"), "b": _returns("[b](z<b>"), "q": _returns(")"), "s": lambda _element, text: text},
            "[a](xy\\[b\\](z<b>w)",
            "<p>[a](xy[b](z<b>w)</p>",
            id="closed-tag-in-converted-element-link",
        ),
        pytest.param(
            "<p><i>a</i>y<s><b>c</b>w<q>c</q></s></p>",
            {"i": _returns("[a](x"), "b": _returns("[b](`z"), "q": _returns("`)"), "s": lambda _element, text: text},
            "[a](xy\\[b\\](`zw`)",
            "<p>[a](xy[b](<code>zw</code>)</p>",
            id="code-span-in-converted-element-link",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u></p>",
            {"i": _returns("[a](x"), "u": _returns('<b title="<">)')},
            '[a](xy<b title="<">)',
            '<p>[a](xy<b title="<">)</p>',
            id="tag-holding-a-less-than",
        ),
        pytest.param(
            "<p><i>a</i>)</p>",
            {"i": _returns("[a](x")},
            "[a](x\\)",
            "<p>[a](x)</p>",
            id="writer-closer-starts-text",
        ),
        pytest.param(
            "<p><i>a</i> )</p>",
            {"i": _returns('[a](x "t')},
            '[a](x "t )',
            "<p>[a](x &quot;t )</p>",
            id="writer-closer-starts-word-in-title",
        ),
        pytest.param(
            "<p><s><b>c</b>w<q>c</q></s></p>",
            {"b": _returns("[c[a]b](z"), "q": _returns(")"), "s": lambda _element, text: text},
            "\\[c[a]b\\](zw)",
            "<p>[c[a]b](zw)</p>",
            id="failed-opener-around-nested-brackets",
        ),
        pytest.param(
            "<p><s><b>c</b>w<q>c</q></s></p>",
            {"b": _returns("[c\\]b](z"), "q": _returns(")"), "s": lambda _element, text: text},
            "\\[c\\]b\\](zw)",
            "<p>[c]b](zw)</p>",
            id="failed-opener-around-escaped-close-bracket",
        ),
        pytest.param(
            "<p><s><b>c</b>w<q>c</q></s></p>",
            {"b": _returns("[c\\[b](z"), "q": _returns(")"), "s": lambda _element, text: text},
            "\\[c\\[b\\](zw)",
            "<p>[c[b](zw)</p>",
            id="failed-opener-around-escaped-open-bracket",
        ),
        pytest.param(
            "<p><i>c</i><s><b>c</b>w<q>c</q></s></p>",
            {"i": _returns("[a"), "b": _returns("](z"), "q": _returns(")"), "s": lambda _element, text: text},
            "[a\\](zw)",
            "<p>[a](zw)</p>",
            id="failed-opener-bracket-out-of-reach",
        ),
        pytest.param(
            "<p><s><b>c</b>w<q>c</q></s></p>",
            {"b": _returns("[c](<z"), "q": _returns(">)"), "s": lambda _element, text: text},
            "\\[c\\](\\<zw>)",
            "<p>[c](&lt;zw&gt;)</p>",
            id="failed-angle-opener",
        ),
        pytest.param(
            "<p><i>a</i><u>b</u>y)`</p>",
            {"i": _returns("[a]"), "u": _returns("(`x")},
            "[a]\\(`xy)&#96;",
            "<p>[a](`xy)`</p>",
            id="failed-opener-after-result-bracket",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u>w<q>c</q></p>",
            {"i": _returns("- [a](x"), "u": _returns(' "t\n2. q\nz'), "q": _returns('")')},
            '- [a](xy "t\n2. q\nzw")',
            '<ul>\n<li>[a](xy &quot;t</li>\n</ul>\n<ol start="2">\n<li>q\nzw&quot;)</li>\n</ol>',
            id="result-item-ended-by-sibling-list",
        ),
        pytest.param(
            "<p><i>a</i>y<u>b</u>w<q>c</q></p>",
            {"i": _returns("- [a](x"), "u": _returns(' "t\n2.\nz'), "q": _returns('")')},
            '- [a](xy "t\n2.\nzw")',
            '<ul>\n<li>[a](xy &quot;t</li>\n</ul>\n<ol start="2">\n<li></li>\n</ol>\n<p>zw&quot;)</p>',
            id="result-item-ended-by-empty-sibling-list",
        ),
    ],
)
def test_converter_result_link_reads_destination_and_title(
    html: str, converters: dict[str, Converter], expected: str, rendered: str
) -> None:
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert MarkdownIt("commonmark").render(markdown).strip() == rendered


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param("\nz", '[a](xy "t\n\nzw")', id="blank"),
        pytest.param("  \nz", '[a](xy "t\n  \nzw")', id="spaces"),
        pytest.param("  ", '[a](xy "t\n  w"\\)', id="spaces-unfinished"),
        pytest.param("<div>\nz", '[a](xy "t\n<div>\nz\n\nw")', id="html-block-tag"),
        pytest.param("<div\nz", '[a](xy "t\n<div\nz>\n\nw")', id="html-block-tag-open"),
        pytest.param("<div", '[a](xy "t\n<div>\n\nw")', id="html-block-tag-open-unfinished"),
        pytest.param("<!-- c\nz", '[a](xy "t\n<!-- c\nz\n-->\n\nw")', id="html-comment-open"),
        pytest.param("<!-- c -->\nz", '[a](xy "t\n<!-- c -->\nzw")', id="html-comment"),
        pytest.param("<?p\nz", '[a](xy "t\n<?p\nz\n?>\n\nw")', id="html-instruction"),
        pytest.param("<!X\nz", '[a](xy "t\n<!X\nz\n>\n\nw")', id="html-declaration"),
        pytest.param("<![CDATA[\nz", '[a](xy "t\n<![CDATA[\nz\n]]>\n\nw")', id="html-cdata"),
        pytest.param("<script>\nz", '[a](xy "t\n<script>\nz\n</script>\n\nw")', id="html-raw"),
        pytest.param("<pre\nz", '[a](xy "t\n<pre\nz>\n</pre>\n\nw")', id="html-raw-open"),
        pytest.param("```\nz", '[a](xy "t\n```\nzw")', id="backtick-fence"),
        pytest.param("```q`\nz", '[a](xy "t\n&#96;&#96;&#96;q&#96;\nzw"\\)', id="backtick-in-info"),
        pytest.param("~~~\nz", '[a](xy "t\n~~~\nzw")', id="tilde-fence"),
        pytest.param("# h\nz", '[a](xy "t\n# h\nzw")', id="heading"),
        pytest.param("# h", '[a](xy "t\n# hw")', id="heading-unfinished"),
        pytest.param("#h\nz", '[a](xy "t\n#h\nzw"\\)', id="hash-text"),
        pytest.param("####### h\nz", '[a](xy "t\n####### h\nzw"\\)', id="seven-hashes"),
        pytest.param("#\nz", '[a](xy "t\n#\nzw")', id="empty-heading"),
        pytest.param("#", '[a](xy "t\n#w"\\)', id="empty-heading-unfinished"),
        pytest.param("1. q\nz", '[a](xy "t\n1. q\nzw")', id="ordered-item"),
        pytest.param("1) q\nz", '[a](xy "t\n1) q\nzw")', id="ordered-item-paren"),
        pytest.param("2. q\nz", '[a](xy "t\n2. q\nzw"\\)', id="ordered-item-two"),
        pytest.param("1.\nz", '[a](xy "t\n1.\nzw"\\)', id="empty-ordered-item"),
        pytest.param("1.", '[a](xy "t\n1.w"\\)', id="empty-ordered-item-unfinished"),
        pytest.param("- q\nz", '[a](xy "t\n- q\nzw")', id="bullet-item"),
        pytest.param("- q", '[a](xy "t\n- qw")', id="bullet-item-unfinished"),
        pytest.param("+ q\nz", '[a](xy "t\n+ q\nzw")', id="plus-item"),
        pytest.param("* q\nz", '[a](xy "t\n* q\nzw")', id="star-item"),
        pytest.param("-\nz", '[a](xy "t\n-\nzw")', id="dash"),
        pytest.param("-", '[a](xy "t\n-w"\\)', id="dash-unfinished"),
        pytest.param("- \nz", '[a](xy "t\n- \nzw")', id="dash-space"),
        pytest.param("- ", '[a](xy "t\n- w")', id="dash-space-unfinished"),
        pytest.param("***\nz", '[a](xy "t\n***\nzw")', id="thematic-break"),
        pytest.param("* * *\nz", '[a](xy "t\n* * *\nzw")', id="spaced-thematic-break"),
        pytest.param("* * *", '[a](xy "t\n* * *w")', id="spaced-thematic-break-unfinished"),
        pytest.param("___\nz", '[a](xy "t\n___\nzw")', id="underscore-break"),
        pytest.param("**\nz", '[a](xy "t\n**\nzw"\\)', id="two-stars"),
        pytest.param("===\nz", '[a](xy "t\n===\nzw")', id="setext-underline"),
        pytest.param("===", '[a](xy "t\n===w"\\)', id="setext-underline-unfinished"),
        pytest.param("=a\nz", '[a](xy "t\n=a\nzw"\\)', id="equals-text"),
        pytest.param("--------------------\nz", '[a](xy "t\n--------------------\nzw")', id="long-dash-run"),
        pytest.param("--------------------", '[a](xy "t\n--------------------w"\\)', id="long-dash-run-unfinished"),
        pytest.param("---------------- x\nz", '[a](xy "t\n---------------- x\nzw"\\)', id="long-dash-run-text"),
        pytest.param("==================\nz", '[a](xy "t\n==================\nzw")', id="long-setext-underline"),
        pytest.param("qqqqqqqqqqqqqqqqqqqq\nz", '[a](xy "t\nqqqqqqqqqqqqqqqqqqqq\nzw"\\)', id="long-line"),
        pytest.param("  qqqqqqqqqqqqqqqqqqqq\nz", '[a](xy "t\n  qqqqqqqqqqqqqqqqqqqq\nzw"\\)', id="long-indented-line"),
        pytest.param("   xxxxxxxxxxxxxéééé\nz", '[a](xy "t\n   xxxxxxxxxxxxxéééé\nzw"\\)', id="long-non-ascii-line"),
        pytest.param("> q\nz", '[a](xy "t\n> q\nzw")', id="quote"),
        pytest.param("> > q\nz", '[a](xy "t\n> > q\nzw")', id="nested-quote"),
        pytest.param("é\nz", '[a](xy "t\né\nzw"\\)', id="non-ascii"),
        pytest.param("é", '[a](xy "t\néw"\\)', id="non-ascii-unfinished"),
        pytest.param("= =\nz", '[a](xy "t\n= =\nzw"\\)', id="equals-with-inner-space"),
        pytest.param("=\t=\nz", '[a](xy "t\n=\t=\nzw"\\)', id="equals-with-inner-tab"),
        pytest.param("== \nz", '[a](xy "t\n== \nzw")', id="setext-underline-trailing-space"),
        pytest.param("- -\nz", '[a](xy "t\n- -\nzw")', id="dash-with-inner-space"),
        pytest.param("- - -\nz", '[a](xy "t\n- - -\nzw")', id="spaced-dash-break"),
        pytest.param("_ _\nz", '[a](xy "t\n_ _\nzw"\\)', id="two-spaced-underscores"),
        pytest.param("   ===\nz", '[a](xy "t\n   ===\nzw")', id="indented-setext-underline"),
        pytest.param("<span>\nz", '[a](xy "t\n<span>\nz\n\nw")', id="html-tag-line"),
        pytest.param("    q\nz", '[a](xy "t\n    q\nzw"\\)', id="indented-line"),
        pytest.param("1234567890. q\nz", '[a](xy "t\n1234567890. q\nzw"\\)', id="ten-digit-marker"),
        pytest.param("01. q\nz", '[a](xy "t\n01. q\nzw")', id="ordered-item-zero-one"),
        pytest.param("2) q\nz", '[a](xy "t\n2) q\nzw"\\)', id="ordered-item-two-paren"),
        pytest.param("1. \nz", '[a](xy "t\n1. \nzw"\\)', id="empty-ordered-item-space"),
        pytest.param("1)\tq\nz", '[a](xy "t\n1)\tq\nzw")', id="ordered-item-tab"),
        pytest.param("#\th\nz", '[a](xy "t\n#\th\nzw")', id="heading-tab"),
        pytest.param("11. q\nz", '[a](xy "t\n11. q\nzw"\\)', id="ordered-item-eleven"),
        pytest.param("1x\nz", '[a](xy "t\n1x\nzw"\\)', id="digit-text"),
        pytest.param("1", '[a](xy "t\n1w"\\)', id="digit-unfinished"),
        pytest.param("--x\nz", '[a](xy "t\n--x\nzw"\\)', id="dashes-text"),
        pytest.param("-\tq\nz", '[a](xy "t\n-\tq\nzw")', id="bullet-item-tab"),
        pytest.param("- \tq\nz", '[a](xy "t\n- \tq\nzw")', id="bullet-item-space-tab"),
        pytest.param("----------------x\nz", '[a](xy "t\n----------------x\nzw"\\)', id="long-dash-run-joined-text"),
        pytest.param("-\t-\t-\nz", '[a](xy "t\n-\t-\t-\nzw")', id="tabbed-thematic-break"),
        pytest.param("_               __\nz", '[a](xy "t\n_               __\nzw")', id="long-spaced-thematic-break"),
        pytest.param("q\tq\nz", '[a](xy "t\nq\tq\nzw"\\)', id="tab-in-text"),
        pytest.param("```\nc\n```  \nz", '[a](xy "t\n```\nc\n```  \nzw")', id="fence-closed-with-spaces"),
        pytest.param("```\nc\n``\nz", '[a](xy "t\n```\nc\n``\nzw")', id="fence-short-closer"),
        pytest.param("````\nc\n```\nz", '[a](xy "t\n````\nc\n```\nzw")', id="fence-shorter-closer"),
        pytest.param("```\nc\n```x\nz", '[a](xy "t\n```\nc\n```x\nzw")', id="fence-closer-with-text"),
        pytest.param("~~~\nc\n~~~\nz", '[a](xy "t\n~~~\nc\n~~~\nzw")', id="tilde-fence-closed"),
        pytest.param("<div>\nz\n  \nz", '[a](xy "t\n<div>\nz\n  \nzw")', id="html-block-spaces-line"),
        pytest.param(">q\nz", '[a](xy "t\n>q\nzw")', id="quote-without-space"),
        pytest.param(">", '[a](xy "t\n>w")', id="quote-unfinished"),
        pytest.param(
            "```qqqqqqqqqqqqq`\nz", '[a](xy "t\n&#96;&#96;&#96;qqqqqqqqqqqqq&#96;\nzw"\\)', id="backtick-past-head"
        ),
        pytest.param("`q", '[a](xy "t\n&#96;qw"\\)', id="backtick-unfinished"),
        pytest.param("_\t_\t_\nz", '[a](xy "t\n_\t_\t_\nzw")', id="tabbed-underscore-break"),
        pytest.param("<div>\nz\n\t\nz", '[a](xy "t\n<div>\nz\n\t\nzw")', id="html-block-tab-line"),
        pytest.param(
            "<div>\nz\n                x\n\nz",
            '[a](xy "t\n<div>\nz\n                x\n\nzw")',
            id="html-block-long-spaced-line",
        ),
        pytest.param("```\n> q\n```\nz", '[a](xy "t\n```\n> q\n```\nzw")', id="fence-with-quote-line"),
        pytest.param("\tq\nz", '[a](xy "t\n\tq\nzw"\\)', id="tab-indent"),
        pytest.param("    q\nz", '[a](xy "t\n    q\nzw"\\)', id="space-indent"),
        pytest.param("-               q\nz", '[a](xy "t\n-               q\nzw")', id="bullet-item-far-content"),
        pytest.param("                q\nz", '[a](xy "t\n                q\nzw"\\)', id="long-space-indent"),
        pytest.param("\tqqqqqqqqqqqqqqqqqqqq\nz", '[a](xy "t\n\tqqqqqqqqqqqqqqqqqqqq\nzw"\\)', id="long-tab-indent"),
        pytest.param("\n    q\nz", '[a](xy "t\n\n    q\nzw")', id="indented-code-after-blank"),
        pytest.param("\n    q", '[a](xy "t\n\n    qw")', id="indented-code-after-blank-unfinished"),
        pytest.param("\n    q\n      r\n\nz", '[a](xy "t\n\n    q\n      r\n\nzw")', id="indented-code-lines"),
        pytest.param("\n\tq\n  \n\tr\nz", '[a](xy "t\n\n\tq\n  \n\tr\nzw")', id="indented-code-tab-lines"),
        pytest.param("\n    q\n  r\nz", '[a](xy "t\n\n    q\n  r\nzw")', id="indented-code-outdented"),
        pytest.param("# h\n    q\nz", '[a](xy "t\n# h\n    q\nzw")', id="indented-code-after-heading"),
        pytest.param("```\n\nc\n```\nz", '[a](xy "t\n```\n\nc\n```\nzw")', id="fence-blank-line"),
        pytest.param(
            "- - - - - - - - q\n\t\t\t\t- - - - - - q\n\t\t\t\t\t\t\t- - - q\n\t\t\t\t\t\t\t\t\t\t\tr\nz",
            '[a](xy "t\n- - - - - - - - q\n\t\t\t\t- - - - - - q\n\t\t\t\t\t\t\t- - - q\n\t\t\t\t\t\t\t\t\t\t\tr\nzw")',
            id="items-past-the-tracked-depth",
        ),
        pytest.param(
            "- - - - - - - - q\n\t\t\t\t- - - - - - q\n\t\t\t\t\t\t\t- - q\n\t\t\t\t\t\t\t\t-      q\n"
            "\t\t\t\t\t\t\t\t\t\t\tr\nz",
            '[a](xy "t\n- - - - - - - - q\n\t\t\t\t- - - - - - q\n\t\t\t\t\t\t\t- - q\n\t\t\t\t\t\t\t\t-      q\n'
            '\t\t\t\t\t\t\t\t\t\t\tr\nzw")',
            id="code-item-past-the-tracked-depth",
        ),
        pytest.param("- - - - - ######-\nz", '[a](xy "t\n- - - - - ######-\nzw")', id="item-hashes-filling-head"),
        pytest.param("- - - - - ######x\nz", '[a](xy "t\n- - - - - ######x\nzw")', id="item-hashes-past-head"),
        pytest.param("- #x\nz", '[a](xy "t\n- #x\nzw")', id="item-hash-text"),
        pytest.param("- #\nz", '[a](xy "t\n- #\nzw")', id="item-empty-heading"),
    ],
)
def test_converter_result_link_title_ends_with_its_paragraph(line: str, expected: str) -> None:
    # the document text sits in the destination, and a title may span lines until one opens a block, which ends the
    # paragraph and the link with it
    converters = {"i": _returns("[a](x"), "u": _returns(f' "t\n{line}'), "q": _returns('")')}
    markdown = parse("<p><i>a</i>y<u>b</u>w<q>c</q></p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert "<a " not in MarkdownIt("commonmark").render(markdown)


def _fails(_element: Element, _content: str) -> str:
    msg = "converter failed"
    raise ValueError(msg)


def _not_text(_element: Element, _content: str) -> str:
    return 1  # ty: ignore[invalid-explicit-return]  # a non-str on purpose, to exercise the runtime check


def _appends_child(element: Element, content: str) -> str:
    element.append(Element("b"))
    return content


@pytest.mark.parametrize(
    ("converter", "error", "match"),
    [
        pytest.param(_fails, ValueError, "converter failed", id="raises"),
        pytest.param(_not_text, TypeError, "must return a str", id="not-text"),
        pytest.param(_appends_child, RuntimeError, "modified the tree", id="modifies-tree"),
    ],
)
def test_converter_failure_after_a_result_opened_a_link(
    converter: Converter, error: type[Exception], match: str
) -> None:
    # the earlier results open links, so the failing converter's children carry more origins than fit in place
    html = f"<p>{'<i>a</i>y' * 10}<s>{'<i>a</i>y' * 10}</s></p>"
    with pytest.raises(error, match=match):
        parse(html).to_markdown(Markdown(converters={"i": _returns("[a]("), "s": converter}))


def test_nested_converter_failure_stops_outer_converter() -> None:
    def fail(_element: Element, _content: str) -> str:
        msg = "nested converter failed"
        raise ValueError(msg)

    options = Markdown(converters={"u": fail, "div": lambda _element, _text: pytest.fail("outer converter ran")})
    with pytest.raises(ValueError, match="nested converter failed"):
        parse("<div><p><table><tr><td><b><u>x</u></b></td></tr></table></div>").to_markdown(options)


def test_empty_converter_result_emits_nothing() -> None:
    out = parse("<section><div>x</div></section>").to_markdown(Markdown(converters={"div": lambda _e, _t: ""}))
    assert not out


def test_converter_content_ignores_a_list_before_the_element() -> None:
    # the converted content renders into its own buffer, so a list closed outside it is no neighbor of one inside
    out = parse("<ul><li>a</li></ul><div>abc<ul><li>b</li></ul></div>").to_markdown(
        Markdown(converters={"div": lambda _e, text: text})
    )
    assert out == "- a\n\nabc\n\n- b"


def test_converter_on_root_element() -> None:
    section = parse("<section>hi <b>there</b></section>").find("section")
    assert section is not None
    out = section.to_markdown(Markdown(converters={"section": lambda _e, text: f"S[{text}]"}))
    assert out == "S[hi **there**]"


def test_converter_moving_the_rendered_node_to_another_tree() -> None:
    fragment = parse_fragment('<p>see <a href="/a">one</a> and <a href="/b">two</a></p>')
    host = Element("div")

    def link(anchor: Element, content: str) -> str:
        host.append(fragment)  # fragment is the only wrapper of its tree, so the move leaves the render its last owner
        return f"[{content}]({anchor.attrs['href']})"

    with pytest.raises(RuntimeError, match="to_markdown converter modified the tree"):
        fragment.to_markdown(Markdown(converters={"a": link}))
    assert fragment.parent == host


def test_converter_edge_skips_empty_text_nodes() -> None:
    document = parse("<p>x<u> t </u>y</p>")
    underline = document.find("u")
    assert underline is not None
    underline.insert(0, Text(""))
    underline.append(Text(""))
    assert document.to_markdown(Markdown(converters={"u": wrap("_")})) == "x _t_ y"


@pytest.mark.parametrize("tag", [pytest.param("ul", id="bullet"), pytest.param("ol", id="ordered")])
def test_converted_list_after_same_kind(tag: str) -> None:
    page = parse(f"<{tag}><li>a</li></{tag}><blockquote><{tag}><li>b</li></{tag}></blockquote>")
    markdown = page.to_markdown(Markdown(converters={"blockquote": _keep_content}))
    assert [item.text.strip() for item in parse(_render(markdown)).select(tag)] == ["a", "b"]


def test_code_follows_converted_list() -> None:
    page = parse("<blockquote><ul><li>item</li></ul></blockquote><pre>&lt;b&gt;</pre>")
    options = Markdown(code=Markdown.Code(block_style="indented"), converters={"blockquote": lambda _e, text: text})
    assert page.to_markdown(options) == "- item\n\n```\n<b>\n```"


def test_converter_on_inline_root_owes_no_leading_space() -> None:
    span = parse("<p><span> hi </span></p>").find("span")
    assert span is not None
    assert span.to_markdown(Markdown(converters={"span": wrap("_")})) == "_hi_"


@pytest.mark.parametrize("pad", [pytest.param(False, id="plain"), pytest.param(True, id="padded")])
def test_converter_cannot_add_table_cells(*, pad: bool) -> None:
    def append_cell(element: Element, content: str) -> str:
        row = element.closest("tr")
        assert row is not None
        row.append(Element("td", children=[Text(content)]))
        return ""

    options = Markdown(tables=Markdown.Tables(pad=pad), converters={"small": append_cell, "u": wrap("*")})
    with pytest.raises(RuntimeError, match="to_markdown converter modified the tree"):
        parse("<table><tr><td>a<td>b<u><small>note</small></u></table>").to_markdown(options)


def test_converter_can_change_an_attribute() -> None:
    def identify(element: Element, content: str) -> str:
        element.attrs["id"] = "note"
        return content

    page = parse("<p><small>note</small></p>")
    assert page.to_markdown(Markdown(converters={"small": identify})) == "note"
    assert page.select("#note")[0].text == "note"


def test_converter_output_in_a_table_cell_escapes_its_pipes() -> None:
    html = "<table><tr><td><span>x</span></td></tr></table>"
    out = parse(html).to_markdown(Markdown(converters={"span": lambda _e, text: f"{text}|y"}))
    assert out == "| x\\|y |\n| --- |"


@pytest.mark.parametrize(
    ("html", "result", "options", "expected"),
    [
        pytest.param(
            "<p>x <u>a</u>&lt;img src=x onerror=alert(1)&gt;</p>",
            "a\\",
            Markdown(),
            "x a\\\\\\<img src=x onerror=alert(1)>",
            id="escaped-tag",
        ),
        pytest.param("<p>x <u>a</u>*b*</p>", "a\\", Markdown(), "x a\\\\\\*b\\*", id="escaped-emphasis"),
        pytest.param("<p>x <u>a</u>&amp;lt;</p>", "a\\", Markdown(), "x a\\\\\\&lt;", id="escaped-entity"),
        pytest.param("<p>x <u>a</u><code>b</code></p>", "a\\", Markdown(), "x a\\\\`b`", id="code-span"),
        pytest.param("<p><em>x <u>a</u></em> y</p>", "a\\", Markdown(), "*x a\\\\* y", id="emphasis-close"),
        pytest.param('<p><a href="/u">x <u>a</u></a> y</p>', "a\\", Markdown(), "[x a\\\\](/u) y", id="link-text"),
        pytest.param(
            "<p>x <u>a</u><br>y</p>",
            "a\\",
            Markdown(document=Markdown.Document(line_break="backslash")),
            "x a\\\\\\\ny",
            id="hard-break",
        ),
        pytest.param(
            "<p>x <u>a</u> yy</p>", "a\\", Markdown(wrapping=Markdown.Wrapping(width=4)), "x a\\\\\nyy", id="wrap"
        ),
        pytest.param("<p>x <u>a</u><u>b</u></p>", "a\\", Markdown(), "x a\\\\*b*", id="next-result"),
        pytest.param("<p>x <u>a</u></p>", "a\\", Markdown(), "x a\\\\", id="end-of-document"),
        pytest.param(
            "<table><tr><th>h</th></tr><tr><td>x <u>a</u></td></tr></table>",
            "a\\",
            Markdown(),
            "| h |\n| --- |\n| x a\\\\ |",
            id="table-cell",
        ),
        pytest.param("<p>x <u>a</u>&lt;i&gt;</p>", "a\\\\\\", Markdown(), "x a\\\\\\\\\\<i>", id="odd-run"),
        pytest.param("<p>x <u>a</u>&lt;i&gt;</p>", "a\\\\", Markdown(), "x a\\\\\\<i>", id="even-run"),
        pytest.param("<p>x <u>a</u>&lt;i&gt;</p>", "a\\b", Markdown(), "x a\\b\\<i>", id="inner-backslash"),
        pytest.param("<p>x <u>a</u>&lt;i&gt;</p>", "\\", Markdown(), "x \\\\\\<i>", id="only-a-backslash"),
        pytest.param("<p><u>a</u>&lt;i&gt;</p>", "<div>a\\", Markdown(), "<div>a\\\n\n\\<i>", id="html-block"),
        pytest.param(
            "<p>x <u>a</u>*b*</p>",
            "a\\",
            Markdown(escaping=Markdown.Escaping(mode="none")),
            "x a\\\\\\*b\\*",
            id="asterisks-escaped-without-other-escaping",
        ),
    ],
)
def test_converter_result_ending_in_a_backslash_escapes_nothing_after_it(
    html: str, result: str, options: Markdown, expected: str
) -> None:
    results = {"a": result, "b": "*b*"}
    markdown = parse(html).to_markdown(replace(options, converters={"u": lambda _element, text: results[text]}))
    assert markdown == expected


def test_reference_link_inside_converter_registers() -> None:
    html = "<div><a href='https://e.test'>e</a></div>"
    out = parse(html).to_markdown(Markdown(links=Markdown.Links(style="reference"), converters={"div": wrap("|")}))
    assert out == "|[e][1]|\n\n[1]: https://e.test"


def test_converter_receives_element_and_content(mocker: MockerFixture) -> None:
    converter = mocker.create_autospec(lambda _element, _content: "", return_value="X")
    out = parse("<p><b>hi <i>there</i></b></p>").to_markdown(Markdown(converters={"b": converter}))
    assert out == "X"
    converter.assert_called_once()
    element, content = converter.call_args.args
    assert isinstance(element, Element)
    assert element.tag == "b"
    assert content == "hi *there*"


def test_unregistered_tag_renders_normally() -> None:
    out = parse("<p><b>x</b><i>y</i></p>").to_markdown(Markdown(converters={"b": wrap("@")}))
    assert out == "@x@*y*"


def test_split_reference_after_converter_output() -> None:
    converted = parse("<p><span>&amp;am</span>p;</p>").to_markdown(
        Markdown(converters={"span": lambda _element, _content: "X"})
    )
    assert converted == "Xp;"


def test_content_node_skipped_with_converters() -> None:
    out = parse("<p>a<template>b</template>c</p>").to_markdown(Markdown(converters={"unused": wrap("@")}))
    assert out == "ac"


@pytest.mark.parametrize(
    "converters",
    [
        pytest.param({}, id="empty-dict"),
        pytest.param(None, id="none"),
        pytest.param(MappingProxyType({}), id="empty-mapping"),
    ],
)
def test_no_op_converters_match_default(converters: Mapping[str, Converter] | None) -> None:
    html = "<p><b>x</b></p>"
    assert parse(html).to_markdown(Markdown(converters=converters)) == parse(html).to_markdown()


def test_non_dict_mapping_is_accepted() -> None:
    out = parse("<p><b>x</b></p>").to_markdown(Markdown(converters=MappingProxyType({"b": wrap("__")})))
    assert out == "__x__"


def test_non_str_return_raises_type_error() -> None:
    def convert(_element: Element, _content: str) -> str:
        return 123  # ty: ignore[invalid-explicit-return]  # a non-str on purpose, to exercise the runtime check

    with pytest.raises(TypeError, match=r"converter for <b> must return a str, not int"):
        parse("<p><b>x</b></p>").to_markdown(Markdown(converters={"b": convert}))


def test_converter_exception_propagates() -> None:
    def boom(_element: Element, _content: str) -> str:
        msg = "boom"
        raise ValueError(msg)

    with pytest.raises(ValueError, match="boom"):
        parse("<p><b>x</b></p>").to_markdown(Markdown(converters={"b": boom}))


def test_converter_reentering_to_markdown_keeps_both_writers_intact() -> None:
    inner = Markdown(converters={"u": lambda _element, text: f"={text}="})
    other = parse("<ul><li>a <u>b</u> [c]</li></ul>")
    page = parse("<blockquote><p>x <u>y</u> z <i>w</i></p><p>q <u>r</u></p></blockquote>")
    written: list[tuple[str, str]] = []

    def convert(_element: Element, content: str) -> str:
        written.append((page.to_markdown(), other.to_markdown(inner)))
        return f"[{content}]({len(written)})"

    assert page.to_markdown(Markdown(converters={"u": convert})) == "> x [y](1) z *w*\n>\n> q [r](2)"
    assert written == [("> x y z *w*\n>\n> q r", "- a =b= \\[c\\]")] * 2


def _raise(_element: Element, _content: str) -> str:
    msg = "boom"
    raise ValueError(msg)


@pytest.mark.parametrize(
    ("failing", "error", "match"),
    [
        pytest.param(_raise, ValueError, r"boom", id="raises"),
        pytest.param(lambda _element, _content: 123, TypeError, r"must return a str, not int", id="wrong-type"),
    ],
)
def test_converter_failing_inside_a_reentered_call_leaves_the_document_writable(
    failing: Converter, error: type[Exception], match: str
) -> None:
    page = parse("<blockquote><p>x <u>y</u> z</p><table><tr><td>a <u>b</u></td></tr></table></blockquote>")
    nested = Markdown(converters={"u": failing})
    with pytest.raises(error, match=match):
        page.to_markdown(Markdown(converters={"u": lambda _element, text: f"({text}){page.to_markdown(nested)}"}))
    assert page.to_markdown(Markdown(converters={"u": wrap("=")})) == "> x =y= z\n>\n> | a =b= |\n> | --- |"


def test_non_callable_value_raises() -> None:
    with pytest.raises(TypeError):
        # a non-callable value on purpose, to exercise the runtime call failure
        parse("<p><b>x</b></p>").to_markdown(
            Markdown(converters={"b": "not callable"}),  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection
        )


def test_non_mapping_argument_raises() -> None:
    with pytest.raises((TypeError, AttributeError)):
        # a non-mapping on purpose, to exercise the binding's argument coercion
        parse("<p><b>x</b></p>").to_markdown(Markdown(converters=42))  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("html", "strip", "expected"),
    [
        pytest.param(
            '<p>visit <a href="https://e.test">the site</a> today</p>',
            ["a"],
            "visit the site today",
            id="link-loses-markup",
        ),
        pytest.param("<p>a <b>bold</b> and <i>soft</i></p>", ["b"], "a bold and *soft*", id="one-of-two"),
        pytest.param("<p>a <b>bold</b> and <i>soft</i></p>", ["b", "i"], "a bold and soft", id="both"),
        pytest.param("<p>a <b>bold</b> and <i>soft</i></p>", ["i"], "a **bold** and soft", id="other-kept"),
    ],
)
def test_strip_inline(html: str, strip: list[str], expected: str) -> None:
    assert parse(html).to_markdown(Markdown(strip=strip)) == expected


@pytest.mark.parametrize(
    ("html", "convert", "expected"),
    [
        pytest.param(
            '<p>a <b>bold</b> and <a href="https://e.test">link</a></p>',
            ["a"],
            "a bold and [link](https://e.test)",
            id="only-link-kept",
        ),
        pytest.param(
            '<p>a <b>bold</b> and <a href="https://e.test">link</a></p>',
            ["b"],
            "a **bold** and link",
            id="only-bold-kept",
        ),
        pytest.param("<p>a <b>bold</b> and <i>soft</i></p>", ["b", "i"], "a **bold** and *soft*", id="both-kept"),
    ],
)
def test_convert_inline(html: str, convert: list[str], expected: str) -> None:
    assert parse(html).to_markdown(Markdown(convert=convert)) == expected


def test_convert_empty_drops_all_markup() -> None:
    # an empty allowlist keeps markup for nothing, so only the text survives
    out = parse('<p><b>x</b> <a href="https://e.test">y</a></p>').to_markdown(Markdown(convert=[]))
    assert out == "x y"


def test_strip_block_keeps_children() -> None:
    out = parse("<blockquote><p>quoted</p></blockquote>").to_markdown(Markdown(strip=["blockquote"]))
    assert out == "quoted"


def test_strip_heading_unwraps_to_prose() -> None:
    out = parse("<h2>Heading</h2><p>Body text.</p>").to_markdown(Markdown(strip=["h2"]))
    assert out == "Heading\n\nBody text."


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<ul><li>item<div><pre>&lt;b&gt;</pre></div></li></ul>", id="tight-list"),
        pytest.param("<p>text</p><div><pre>&lt;b&gt;</pre></div>", id="paragraph"),
    ],
)
def test_converter_fences_indented_code(html: str) -> None:
    options = Markdown(code=Markdown.Code(block_style="indented"), converters={"div": lambda _element, text: text})
    markdown = parse(html).to_markdown(options)
    assert "```" in markdown
    assert "<pre><code>&lt;b&gt;\n</code></pre>" in MarkdownIt("commonmark").render(markdown)


def test_convert_block_drops_outer_block() -> None:
    out = parse("<blockquote><p>kept</p></blockquote>").to_markdown(Markdown(convert=["p"]))
    assert out == "kept"


def test_strip_leaves_foreign_element_untouched() -> None:
    # an SVG element has no HTML atom, so it is never named by a filter and renders normally
    out = parse("<p>a <svg><title>chart</title></svg> b</p>").to_markdown(Markdown(strip=["b"]))
    assert out == "a chart b"


@pytest.mark.parametrize(
    "render",
    [
        pytest.param(lambda doc: doc.to_markdown(Markdown(strip=["script"])), id="strip"),
        pytest.param(lambda doc: doc.to_markdown(Markdown(convert=["b"])), id="convert"),
    ],
)
def test_skipped_tag_inside_kept_inline_vanishes_whole(render: Callable[[Document], str]) -> None:
    # a <script> nested in a kept inline parent is reached by the inline walk, yet still
    # drops content-and-all rather than unwrapping the way the filter unwraps other tags
    assert render(parse("<p>a <b><script>var x = 1</script>keep</b> b</p>")) == "a **keep** b"


def test_uppercase_tag_name_is_lowercased() -> None:
    # a tag name is matched case-insensitively, exercising the ASCII lowercasing
    out = parse("<p><b>x</b></p>").to_markdown(Markdown(strip=["B"]))
    assert out == "x"


def test_unknown_tag_name_is_ignored() -> None:
    html = "<p><b>x</b></p>"
    assert parse(html).to_markdown(Markdown(strip=["nosuchtag"])) == parse(html).to_markdown()


def test_overlong_tag_name_is_ignored() -> None:
    html = "<p><b>x</b></p>"
    assert parse(html).to_markdown(Markdown(strip=["z" * 65])) == parse(html).to_markdown()


def test_surrogate_tag_name_is_ignored() -> None:
    html = "<p><b>x</b></p>"
    assert parse(html).to_markdown(Markdown(strip=["\ud800"])) == parse(html).to_markdown()


@pytest.mark.parametrize(
    "render",
    [
        pytest.param(lambda doc: doc.to_markdown(Markdown(strip=None)), id="strip-none"),
        pytest.param(lambda doc: doc.to_markdown(Markdown(convert=None)), id="convert-none"),
        pytest.param(lambda doc: doc.to_markdown(Markdown(strip=[])), id="strip-empty"),
    ],
)
def test_no_op_filters_match_default(render: Callable[[Document], str]) -> None:
    html = "<p><b>x</b> <i>y</i></p>"
    assert render(parse(html)) == parse(html).to_markdown()


def test_non_str_iterable_accepted() -> None:
    out = parse("<p><b>x</b></p>").to_markdown(Markdown(strip=(tag for tag in ["b"])))
    assert out == "x"


def test_strip_and_convert_are_mutually_exclusive() -> None:
    with pytest.raises(ValueError, match="strip and convert are mutually exclusive"):
        Markdown(strip=["b"], convert=["b"])


@pytest.mark.parametrize(
    "render",
    [
        pytest.param(lambda doc: doc.to_markdown(Markdown(strip="b")), id="strip"),
        pytest.param(lambda doc: doc.to_markdown(Markdown(convert="a")), id="convert"),
    ],
)
def test_single_str_rejected(render: Callable[[Document], str]) -> None:
    with pytest.raises(TypeError, match="iterable of tag names, not a single str"):
        render(parse("<p><b>x</b></p>"))


@pytest.mark.parametrize(
    "render",
    [
        pytest.param(lambda doc: doc.to_markdown(Markdown(strip=42)), id="strip"),  # ty: ignore[invalid-argument-type]  # pass a non-iterable to test the binding rejects it
        pytest.param(lambda doc: doc.to_markdown(Markdown(convert=42)), id="convert"),  # ty: ignore[invalid-argument-type]  # pass a non-iterable to test the binding rejects it
    ],
)
def test_non_iterable_rejected(render: Callable[[Document], str]) -> None:
    with pytest.raises(TypeError):
        render(parse("<p><b>x</b></p>"))


def test_non_str_tag_rejected() -> None:
    with pytest.raises(TypeError, match="tags must be str, not int"):
        # a non-str element on purpose, to exercise the per-item type check
        parse("<p><b>x</b></p>").to_markdown(Markdown(strip=["b", 5]))  # ty: ignore[invalid-argument-type]


def test_iterator_error_propagates() -> None:
    def tags() -> Iterator[str]:
        yield "b"
        msg = "boom"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        parse("<p><b>x</b></p>").to_markdown(Markdown(strip=tags()))


@pytest.mark.parametrize(
    ("html", "config", "expected"),
    [
        pytest.param(
            '<p><span style="font-weight:700">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**a**",
            id="font-weight-700-is-bold",
        ),
        pytest.param(
            '<p><span style="font-weight:bold">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**a**",
            id="font-weight-bold-keyword",
        ),
        pytest.param(
            '<p><span style="font-weight:800">a</span><span style="font-weight:900">b</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**a****b**",
            id="font-weight-800-and-900",
        ),
        pytest.param(
            '<p><span style="font-weight:400">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "a",
            id="font-weight-400-is-not-bold",
        ),
        pytest.param(
            '<p><span style="font-weight:bolder">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "a",
            id="value-longer-than-keyword-not-bold",
        ),
        pytest.param(
            '<p><span style="font-weight:70">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "a",
            id="value-shorter-than-keyword-not-bold",
        ),
        pytest.param(
            '<p><span style="font-style:italic">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "*a*",
            id="font-style-italic",
        ),
        pytest.param(
            '<p><span style="font-style:normal">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "a",
            id="font-style-normal-is-plain",
        ),
        pytest.param(
            '<p><span style="font-weight:bold;font-style:italic">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "***a***",
            id="bold-and-italic-combine",
        ),
        pytest.param(
            '<p><span style="font-family:Courier New">code()</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "`code()`",
            id="courier-new-is-fixed-width-code",
        ),
        pytest.param(
            '<p><span style="font-family:Consolas">x</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "`x`",
            id="consolas-is-fixed-width-code",
        ),
        pytest.param(
            '<p><span style="font-family:Arial">x</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "x",
            id="proportional-font-is-plain",
        ),
        pytest.param(
            '<p><span style="font-weight:bold;font-family:Courier New">x</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**`x`**",
            id="bold-fixed-width-nests",
        ),
        pytest.param(
            '<p><span style="font-weight:bold"><span style="color:red">x</span></span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**x**",
            id="nested-span-inherits-bold-no-double",
        ),
        pytest.param(
            '<p><span style="font-weight:bold"><span style="font-weight:bold">x</span></span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**x**",
            id="restated-bold-not-doubled",
        ),
        pytest.param(
            '<p>a<span style="font-weight:bold"> x </span>b</p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "a **x** b",
            id="inner-space-moves-outside-markers",
        ),
        pytest.param(
            '<p>keep<span style="font-weight:bold"></span> on</p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "keep on",
            id="empty-styled-span-emits-nothing",
        ),
        pytest.param(
            '<p>a <span style="text-decoration:line-through">gone</span> b</p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True), inline=Markdown.Inline(hide_strikethrough=True)),
            "a b",
            id="line-through-hidden-when-asked",
        ),
        pytest.param(
            '<p>a <span style="text-decoration:line-through">b</span> c</p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "a b c",
            id="line-through-ignored-by-default",
        ),
        pytest.param(
            '<p><span style="text-decoration:underline">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True), inline=Markdown.Inline(hide_strikethrough=True)),
            "a",
            id="underline-is-not-strikethrough",
        ),
        pytest.param(
            "<p>a <span>b</span> c</p>",
            Markdown(google=Markdown.GoogleDoc(enabled=True), inline=Markdown.Inline(hide_strikethrough=True)),
            "a b c",
            id="hide-strikethrough-with-styleless-element",
        ),
        pytest.param(
            '<p><span style="font-weight:bold">x</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True), inline=Markdown.Inline(hide_strikethrough=True)),
            "**x**",
            id="hide-strikethrough-without-text-decoration",
        ),
        pytest.param(
            '<p><span style="font-style:italic"><span style="font-style:italic">x</span></span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "*x*",
            id="nested-span-inherits-italic-no-double",
        ),
        pytest.param(
            '<p>a<span style="font-style:italic"></span>b</p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "ab",
            id="empty-italic-span-emits-nothing",
        ),
        pytest.param(
            '<p><span style="font-weight:bold;display">y</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**y**",
            id="trailing-declaration-without-colon-skipped",
        ),
        pytest.param(
            '<p><span style="font-weight:bold; :">x</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**x**",
            id="blank-name-and-value-declaration",
        ),
        pytest.param(
            '<p><span style="font-weight:bold">a</span></p>',
            Markdown(),
            "a",
            id="styles-ignored-without-google-doc",
        ),
        pytest.param(
            "<p><span>plain</span></p>",
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "plain",
            id="span-without-style-is-plain",
        ),
        pytest.param(
            '<p><span style="color:red">x</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "x",
            id="unrelated-style-property",
        ),
        pytest.param(
            '<p><span style="display;font-weight:bold">x</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**x**",
            id="declaration-without-colon-skipped",
        ),
        pytest.param(
            '<p><span style="FONT-WEIGHT: BOLD">x</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**x**",
            id="property-and-value-case-insensitive",
        ),
        pytest.param(
            '<p><span style="  font-weight : bold ">x</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "**x**",
            id="whitespace-around-property-and-value-trimmed",
        ),
        pytest.param(
            '<p><span style="font-weight:bold">a</span></p>',
            Markdown(google=Markdown.GoogleDoc(enabled=True), inline=Markdown.Inline(strong="__", emphasis="_")),
            "__a__",
            id="bold-uses-configured-marker",
        ),
        pytest.param(
            '<ul><li style="margin-left:36px">a</li><li style="margin-left:72px">b</li></ul>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "  - a\n    - b",
            id="margin-left-nests-list-items",
        ),
        pytest.param(
            '<ul><li style="margin-left:72px">a</li></ul>',
            Markdown(google=Markdown.GoogleDoc(enabled=True, list_indent=72)),
            "  - a",
            id="custom-list-indent-divisor",
        ),
        pytest.param(
            '<ol><li style="margin-left:36px">a</li></ol>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "  1. a",
            id="margin-left-nests-ordered-items",
        ),
        pytest.param(
            "<ul><li>a</li></ul>",
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "- a",
            id="list-item-without-margin-is-flat",
        ),
        pytest.param(
            '<ul><li style="margin-left:48px">x</li></ul>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "  - x",
            id="margin-not-a-multiple-floors-down",
        ),
        pytest.param(
            '<ul><li style="margin-left:36">a</li></ul>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "  - a",
            id="margin-left-without-px-unit",
        ),
        pytest.param(
            '<ul><li style="margin-left:auto">a</li></ul>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "- a",
            id="non-numeric-margin-is-no-nesting",
        ),
        pytest.param(
            '<ul><li style="margin-left:-36px">a</li></ul>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "- a",
            id="negative-margin-is-no-nesting",
        ),
        pytest.param(
            '<ul><li style="color:red">a</li></ul>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "- a",
            id="list-item-style-without-margin",
        ),
        pytest.param(
            '<ol style="list-style-type:disc"><li>a</li></ol>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "- a",
            id="list-style-disc-renders-unordered",
        ),
        pytest.param(
            '<ul style="list-style-type:decimal"><li>a</li></ul>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "1. a",
            id="list-style-decimal-renders-ordered",
        ),
        pytest.param(
            '<ul style="color:red"><li>a</li></ul>',
            Markdown(google=Markdown.GoogleDoc(enabled=True)),
            "- a",
            id="list-without-style-type-keeps-tag",
        ),
    ],
)
def test_google_doc(html: str, config: Markdown, expected: str) -> None:
    assert parse(html).to_markdown(config) == expected


def test_google_list_indent_must_be_positive() -> None:
    with pytest.raises(ValueError, match="google_list_indent"):
        parse("<p>x</p>").to_markdown(Markdown(google=Markdown.GoogleDoc(list_indent=0)))


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<ol><li>Install<li style="margin-left:72px">Run<pre>&lt;i&gt;</pre></ol>', id="ordered"),
        pytest.param('<p>Install</p><ul><li style="margin-left:144px">Run<pre>&lt;i&gt;</pre></ul>', id="first"),
    ],
)
def test_google_doc_indentation_keeps_item_and_code(source: str) -> None:
    rendered = MarkdownIt("commonmark").render(parse(source).to_markdown(Markdown.google_doc()))
    assert "<li>Run" in rendered
    assert "<pre><code>&lt;i&gt;\n</code></pre>" in rendered


def test_google_doc_limits_growth_between_nested_margins() -> None:
    page = parse(f"<ul>{'<li style=margin-left:720px>item' * 10}</ul>")
    assert [len(line) - len(line.lstrip()) for line in page.to_markdown(Markdown.google_doc()).splitlines()] == [
        2,
        4,
        6,
        8,
        10,
        12,
        14,
        16,
        16,
        16,
    ]


def test_google_doc_preset_enables_styling_and_drops_struck_text() -> None:
    preset = Markdown.google_doc()
    assert preset.google.enabled
    assert preset.inline.hide_strikethrough
    html = '<p><span style="font-weight:700">keep</span> <span style="text-decoration:line-through">gone</span></p>'
    assert parse(html).to_markdown(preset) == "**keep**"


@pytest.mark.parametrize(
    ("html", "config", "expected"),
    [
        pytest.param(
            "<p>one two three four five six seven eight</p>",
            Markdown(wrapping=Markdown.Wrapping(width=15)),
            "one two three\nfour five six\nseven eight",
            id="wrap-prose-greedy",
        ),
        pytest.param(
            "<p>antidisestablishmentarianism rocks</p>",
            Markdown(wrapping=Markdown.Wrapping(width=10)),
            "antidisestablishmentarianism\nrocks",
            id="wrap-long-word-not-split",
        ),
        pytest.param(
            "<blockquote>alpha beta gamma delta</blockquote>",
            Markdown(wrapping=Markdown.Wrapping(width=12)),
            "> alpha beta\n> gamma\n> delta",
            id="wrap-keeps-blockquote-prefix",
        ),
        pytest.param(
            "<p>one two three</p>",
            Markdown(wrapping=Markdown.Wrapping(width=0)),
            "one two three",
            id="wrap-zero-disables",
        ),
    ],
)
def test_wrap_width(html: str, config: Markdown, expected: str) -> None:
    assert _mode_markdown(html, config) == expected


def _mode_markdown(html: str, config: Markdown) -> str:
    return parse(html).to_markdown(config)


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        pytest.param(
            Markdown(wrapping=Markdown.Wrapping(width=12)),
            "- alpha beta gamma delta epsilon",
            id="list-items-unwrapped-by-default",
        ),
        pytest.param(
            Markdown(wrapping=Markdown.Wrapping(width=12, list_items=True)),
            "- alpha beta\n  gamma\n  delta\n  epsilon",
            id="list-items-wrapped",
        ),
    ],
)
def test_wrap_list_items(config: Markdown, expected: str) -> None:
    html = "<ul><li>alpha beta gamma delta epsilon</li></ul>"
    assert _mode_markdown(html, config) == expected


@pytest.mark.parametrize(
    ("html", "config", "expected"),
    [
        pytest.param(
            '<p>see <a href="u">the long link text here</a> ok</p>',
            Markdown(wrapping=Markdown.Wrapping(width=10, links=False)),
            "see [the long link text here](u)\nok",
            id="links-unbroken",
        ),
        pytest.param(
            '<p><a href="u">alpha beta gamma</a></p>',
            Markdown(wrapping=Markdown.Wrapping(width=10)),
            "[alpha\nbeta gamma](u)",
            id="links-wrap-when-allowed",
        ),
        pytest.param(
            "<p><a>alpha beta gamma</a></p>",
            Markdown(wrapping=Markdown.Wrapping(width=10, links=False)),
            "alpha beta gamma",
            id="anchor-without-href-unbroken",
        ),
        pytest.param(
            '<p>aaaaaaaaaaaa <a href="http://e.example/x">http://e.example/x</a></p>',
            Markdown(wrapping=Markdown.Wrapping(width=10, links=False)),
            "aaaaaaaaaaaa <http://e.example/x>",
            id="autolink-unbroken",
        ),
        pytest.param(
            '<p>aaaaaaaaaaaa <a href="http://e.example/x">http://e.example/x</a></p>',
            Markdown(wrapping=Markdown.Wrapping(width=10)),
            "aaaaaaaaaaaa\n<http://e.example/x>",
            id="autolink-wraps-when-allowed",
        ),
    ],
)
def test_wrap_links(html: str, config: Markdown, expected: str) -> None:
    assert _mode_markdown(html, config) == expected


@pytest.mark.parametrize(
    ("html", "config", "expected"),
    [
        pytest.param(
            '<p><img src="a.png" alt="x" width="4"></p>',
            Markdown(images=Markdown.Images(mode="html")),
            '<img src="a.png" alt="x" width="4">',
            id="image-html-keeps-attributes",
        ),
        pytest.param(
            "<table><tr><td>a</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="html")),
            "<table><tbody><tr><td>a</td></tr></tbody></table>",
            id="table-html-verbatim",
        ),
        pytest.param(
            "<p>a</p><table></table><p>b</p>",
            Markdown(tables=Markdown.Tables(mode="html")),
            "a\n\nb",
            id="table-html-without-rows",
        ),
        pytest.param(
            "<p>a</p><table><tr></tr></table><p>b</p>",
            Markdown(tables=Markdown.Tables(mode="html")),
            "a\n\nb",
            id="table-html-without-cells",
        ),
    ],
)
def test_html_passthrough(html: str, config: Markdown, expected: str) -> None:
    assert _mode_markdown(html, config) == expected


@pytest.mark.parametrize(
    ("html", "config", "selector"),
    [
        pytest.param("<table><td><tr><td><td>\n<head>\n    ", Markdown(), "table", id="ragged-table-indented-tail"),
        pytest.param(
            "<table><tr><td>a\n\n    b</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="html")),
            "table",
            id="table-blank-line",
        ),
        pytest.param(
            "<table><tr><td>a&#13;&#13;b</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="html")),
            "table",
            id="table-carriage-returns",
        ),
        pytest.param(
            "<blockquote><table><tr><td>a\n\nb</td></tr></table></blockquote>",
            Markdown(tables=Markdown.Tables(mode="html")),
            "blockquote > table",
            id="quoted-table-blank-line",
        ),
        pytest.param(
            "<ul><li>x<table><tr><td>a\n\nb</td></tr></table></li></ul>",
            Markdown(tables=Markdown.Tables(mode="html")),
            "li > table",
            id="listed-table-blank-line",
        ),
        pytest.param(
            '<p><img alt="a\n\n    b"></p>', Markdown(images=Markdown.Images(mode="html")), "img", id="image-blank-line"
        ),
    ],
)
def test_html_passthrough_stays_one_html_block(html: str, config: Markdown, selector: str) -> None:
    # a blank line ends a raw-HTML block, and the rest reads as Markdown (here an indented code block)
    rendered: Final[str] = MarkdownIt("commonmark", {"html": True}).render(_mode_markdown(html, config))
    assert parse_fragment(rendered).select(selector)[0].html == parse(html).select(selector)[0].html


_SPANNED_TABLE: Final[str] = "<table><tr><td colspan=3>wide</td></tr></table>"
_SPANNED_TABLE_HTML: Final[str] = '<table><tbody><tr><td colspan="3">wide</td></tr></tbody></table>'
_TAB_IMAGE: Final[str] = '<img src="u&#9;v">'
_TAB_IMAGE_HTML: Final[str] = '<img src="u&#9;v" alt="">'
_TAG_AS_TEXT: Final[str] = "&lt;u data-probe=1&gt;"


@pytest.mark.parametrize(
    ("html", "config"),
    [
        pytest.param(f"<ul><li>{_SPANNED_TABLE}<pre>{_TAG_AS_TEXT}</pre></li></ul>", Markdown(), id="table-then-code"),
        pytest.param(f"<ul><li>{_SPANNED_TABLE}<h2>{_TAG_AS_TEXT}</h2></li></ul>", Markdown(), id="table-then-heading"),
        pytest.param(
            f"<ul><li>{_SPANNED_TABLE}<blockquote>{_TAG_AS_TEXT}</blockquote></li></ul>",
            Markdown(),
            id="table-then-quote",
        ),
        pytest.param(
            f"<ul><li>{_SPANNED_TABLE}<ul><li>{_TAG_AS_TEXT}</li></ul></li></ul>", Markdown(), id="table-then-list"
        ),
        pytest.param(f"<ul><li>{_SPANNED_TABLE}<hr>{_TAG_AS_TEXT}</li></ul>", Markdown(), id="table-then-rule"),
        pytest.param(
            f"<ul><li><ol reversed><li>a</li></ol><pre>{_TAG_AS_TEXT}</pre></li></ul>", Markdown(), id="list-then-code"
        ),
        pytest.param(
            f"{_SPANNED_TABLE}<ul><ul><li>{_TAG_AS_TEXT}</li></ul></ul>", Markdown(), id="table-then-indented-list"
        ),
        pytest.param(
            f"<ul><li>{_TAB_IMAGE}</li><ul><ul><li>{_TAG_AS_TEXT}</li></ul></ul></ul>",
            Markdown(),
            id="marker-line-tag-then-indented-list",
        ),
        pytest.param(f"<ul><li>{_TAB_IMAGE}<h2>{_TAG_AS_TEXT}</h2></li></ul>", Markdown(), id="tag-then-heading"),
        pytest.param(
            f"<ul><li>{_TAB_IMAGE}<blockquote>{_TAG_AS_TEXT}</blockquote></li></ul>", Markdown(), id="tag-then-quote"
        ),
        pytest.param(f"<p><i><br></i><br>{_TAG_AS_TEXT}<i><br><br></i>x</p>", Markdown(), id="break-then-break"),
        pytest.param(
            f"<p><b><img src=i.png><br>{_TAG_AS_TEXT}</b></p>",
            Markdown(images=Markdown.Images(mode="alt")),
            id="empty-image-break-in-emphasis",
        ),
        pytest.param(
            f"<p><b><q></q><br>{_TAG_AS_TEXT}</b></p>",
            Markdown(inline=Markdown.Inline(quote_open="", quote_close="")),
            id="empty-quote-break-in-emphasis",
        ),
        pytest.param(f"<p>{_TAB_IMAGE}<br>{_TAG_AS_TEXT}</p>", Markdown(), id="image-then-break"),
        pytest.param(
            f'<ol><li><img src="u&#9;v" alt="&gt;"><br>{_TAG_AS_TEXT}</li></ol>',
            Markdown(),
            id="image-with-quoted-angle-then-break",
        ),
        pytest.param(
            f"{_SPANNED_TABLE}<h2>{_TAG_AS_TEXT}</h2>",
            Markdown(document=Markdown.Document(block_spacing="single")),
            id="single-spacing",
        ),
        pytest.param(
            f"<ul><li><table><tr><td>x</td></tr></table><h2>{_TAG_AS_TEXT}</h2></li></ul>",
            Markdown(tables=Markdown.Tables(mode="html")),
            id="html-table-mode",
        ),
        pytest.param(
            f"<p><img src=i.png><br>{_TAG_AS_TEXT}</p>",
            Markdown(images=Markdown.Images(mode="html")),
            id="html-image-mode",
        ),
        pytest.param(
            f'<p><img src="u&#9;v" alt="wide enough"> {_TAG_AS_TEXT}</p>',
            Markdown(wrapping=Markdown.Wrapping(width=10)),
            id="wrap-after-tag",
        ),
        pytest.param(
            f"<ul><li><h2>{_TAB_IMAGE}</h2><pre>{_TAG_AS_TEXT}</pre></li></ul>",
            Markdown(headings=Markdown.Headings(style="setext")),
            id="setext-heading-of-one-tag",
        ),
    ],
)
def test_text_after_html_block_stays_text(html: str, config: Markdown) -> None:
    # a line written into an HTML block is raw HTML, its escapes and fences dead; only a blank line ends one (4.6)
    rendered: Final[str] = MarkdownIt("commonmark", {"html": True}).render(_mode_markdown(html, config))
    assert parse_fragment(rendered).select("[data-probe]") == []


@pytest.mark.parametrize(
    ("html", "config", "expected"),
    [
        pytest.param(
            f"<ul><li>{_SPANNED_TABLE}<pre>c</pre></li></ul>",
            Markdown(),
            f"- \n  {_SPANNED_TABLE_HTML}\n\n  ```\n  c\n  ```",
            id="blank-line-after-table-in-tight-item",
        ),
        pytest.param(
            f"<ul><li>{_SPANNED_TABLE}<blockquote>q</blockquote></li></ul>",
            Markdown(),
            f"- \n  {_SPANNED_TABLE_HTML}\n\n  > q",
            id="blank-line-before-quote-in-tight-item",
        ),
        pytest.param(
            f"<ul><li>a<ul><li>b{_SPANNED_TABLE}</li><li>c</li></ul></li></ul>",
            Markdown(),
            f"- a\n  - b\n    {_SPANNED_TABLE_HTML}\n\n  - c",
            id="blank-line-after-table-ending-item",
        ),
        pytest.param(
            f"<ul><li>{_TAB_IMAGE}</li><li>b</li></ul>",
            Markdown(),
            f"- {_TAB_IMAGE_HTML}\n\n- b",
            id="blank-line-after-tag-on-marker-line",
        ),
        pytest.param(
            "<p><i><br></i><br>k<i><br><br></i>m</p>",
            Markdown(),
            "<br>\\\nk<br><br>m",
            id="backslash-after-lone-tag",
        ),
        pytest.param(
            '<p><img alt=""></p><p>x</p>',
            Markdown(document=Markdown.Document(block_spacing="single"), images=Markdown.Images(mode="alt")),
            "x",
            id="empty-block-before-text-single-spaced",
        ),
        pytest.param(
            "<p>é&gt;</p><p>x</p>",
            Markdown(document=Markdown.Document(block_spacing="single")),
            "é>\nx",
            id="non-ascii-line-ends-in-angle",
        ),
        pytest.param(
            "<p><b><img><br>x</b></p>",
            Markdown(images=Markdown.Images(mode="alt")),
            "\\\n**x**",
            id="break-after-empty-image-in-emphasis",
        ),
        pytest.param("<p><i><br><br></i><br>q</p>", Markdown(), "<br><br>  \nq", id="spaces-after-two-tags"),
        pytest.param(
            f"<p>{_TAB_IMAGE}a<br>x</p>", Markdown(), f"{_TAB_IMAGE_HTML}a  \nx", id="spaces-after-tag-and-text"
        ),
        pytest.param(
            '<p><a href="https://k.org">https://k.org</a><br>q</p>',
            Markdown(),
            "<https://k.org>  \nq",
            id="spaces-after-autolink",
        ),
        pytest.param(
            '<ul><li><a href="https://k.org">https://k.org</a><pre>d</pre></li></ul>',
            Markdown(),
            "- <https://k.org>\n  ```\n  d\n  ```",
            id="tight-after-autolink",
        ),
        pytest.param(
            "<ul><li><em>b</em><pre>d</pre></li></ul><p><em><br><br></em></p>",
            Markdown(),
            "- <em>b</em>\n  ```\n  d\n  ```",
            id="tight-after-tag-pair",
        ),
        pytest.param(
            "<ul><li>&lt; y<pre>d</pre></li></ul>", Markdown(), "- < y\n  ```\n  d\n  ```", id="tight-after-bare-angle"
        ),
        pytest.param(
            "<ul><li>ö<pre>d</pre></li></ul>", Markdown(), "- ö\n  ```\n  d\n  ```", id="tight-after-non-ascii"
        ),
        pytest.param(
            "<ul><li>&lt;em<pre>d</pre></li></ul>",
            _NO_ESCAPING,
            "- <em\n  ```\n  d\n  ```",
            id="tight-after-unclosed-tag",
        ),
        pytest.param(
            '<p><img src="u&#9;v" alt="wide enough"> x y</p>',
            Markdown(wrapping=Markdown.Wrapping(width=10)),
            '<img src="u&#9;v" alt="wide enough"> x\ny',
            id="no-wrap-after-lone-tag",
        ),
        pytest.param(
            "<ul><li>&lt;em x<pre>d</pre></li></ul>",
            _NO_ESCAPING,
            "- <em x\n  ```\n  d\n  ```",
            id="tight-after-unclosed-tag-and-text",
        ),
        pytest.param(
            f"<h1>{_TAB_IMAGE}</h1><p>x</p>",
            Markdown(headings=Markdown.Headings(style="setext")),
            f"{_TAB_IMAGE_HTML}\n\nx",
            id="no-underline-under-lone-tag",
        ),
        pytest.param(
            "<i><pre>p</pre><br>q<br><br>r</i><pre>s</pre>",
            Markdown(),
            "```\np\n```\n\n\\\n*q<br><br>r*\n\n```\ns\n```",
            id="raw-break-after-code-opens-its-own-line",
        ),
        pytest.param(
            f"<ul><li>x</li><section>{_SPANNED_TABLE}</section>y</ul>",
            Markdown(converters={"section": lambda _element, text: text}),
            f"- x\n  {_SPANNED_TABLE_HTML}\n\n  y",
            id="blank-line-after-converted-table",
        ),
        pytest.param(
            "<ul><li>x</li><span>a</span>y</ul>",
            Markdown(converters={"span": lambda _element, text: text}),
            "- x\n  ay",
            id="converted-text-runs-on",
        ),
    ],
)
def test_html_block_line_ends_at_blank_line(html: str, config: Markdown, expected: str) -> None:
    assert _mode_markdown(html, config) == expected


_PIPE_TABLE: Final[str] = "<table><tr><td>k</td></tr></table>"
_PIPED_CODE: Final[str] = "<code>&lt;i&gt;|</code>"


@pytest.mark.parametrize(
    ("html", "config", "expected"),
    [
        pytest.param(
            f"<ul><li>x</li>{_PIPE_TABLE}{_PIPED_CODE}</ul>",
            Markdown(),
            "- x\n  | k |\n  | --- |\n\n  `<i>|`",
            id="after-item",
        ),
        pytest.param(
            f"<ul><li>x<ul>{_PIPE_TABLE}{_PIPED_CODE}</ul></li></ul>",
            Markdown(),
            "- x\n  | k |\n  | --- |\n\n  `<i>|`",
            id="list-without-items",
        ),
        pytest.param(
            f"{_PIPE_TABLE}{_PIPED_CODE}",
            Markdown(document=Markdown.Document(block_spacing="single")),
            "| k |\n| --- |\n\n`<i>|`",
            id="single-spacing",
        ),
        pytest.param(
            f"<ul><li>x</li>{_PIPE_TABLE}{_PIPED_CODE}</ul>",
            Markdown(tables=Markdown.Tables(pad=True)),
            "- x\n  | k   |\n  | --- |\n\n  `<i>|`",
            id="padded",
        ),
        pytest.param(
            f"<ul><li>x</li>{_PIPE_TABLE}<blockquote>{_PIPED_CODE}</blockquote></ul>",
            Markdown(),
            "- x\n  | k |\n  | --- |\n\n  > `<i>|`",
            id="quote",
        ),
        pytest.param(
            f"<ul><li>x</li><span>{_PIPE_TABLE}</span>{_PIPED_CODE}</ul>",
            Markdown(converters={"span": lambda _element, text: text}),
            "- x\n  | k |\n  | --- |\n\n  `<i>|`",
            id="converted",
        ),
        pytest.param(
            f"<ul><li>x</li><table><tr><td>{_PIPE_TABLE}a</td></tr></table>{_PIPED_CODE}</ul>",
            Markdown(),
            "- x\n  | <table><tr><td>k</td></tr></table>a |\n  | --- |\n\n  `<i>|`",
            id="table-in-cell",
        ),
    ],
)
def test_line_after_pipe_table_is_not_a_row(html: str, config: Markdown, expected: str) -> None:
    # a GFM reader takes the line under a table as one more row and cuts it at each pipe, splitting a code span
    output: Final[str] = _mode_markdown(html, config)
    assert output == expected
    rendered: Final[Element] = parse_fragment(MarkdownIt("gfm-like", {"linkify": False}).render(output))
    assert (rendered.find("i"), [code.text for code in rendered.select("code")]) == (None, ["<i>|"])


def test_item_after_pipe_table_in_nested_item_stays_tight() -> None:
    html: Final[str] = f"<ul><li>x<ul><li>y{_PIPE_TABLE}</li><li>z</li></ul></li></ul>"
    assert parse(html).to_markdown() == "- x\n  - y\n    | k |\n    | --- |\n  - z"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>café naïve</p>", "cafe naive", id="accented-latin1"),
        pytest.param("<p>œuvre Œ ß</p>", "oeuvre OE ss", id="latin-extended-a"),
        pytest.param("<p>“q” \u2018r\u2019 — … ©</p>", "\"q\" 'r' -- ... (C)", id="punctuation-and-symbols"),
        pytest.param("<p>a → b ← c \u00d7 d</p>", "a -> b <- c x d", id="arrows-and-times"),
        pytest.param("<p>中文 é</p>", "中文 e", id="unmapped-non-ascii-passthrough"),
    ],
)
def test_transliterate(html: str, expected: str) -> None:
    assert _mode_markdown(html, Markdown(document=Markdown.Document(transliterate=True))) == expected


def test_marked_code_is_literal() -> None:
    markdown = parse("<pre>  * &lt;i&gt;</pre>").to_markdown(Markdown(code=Markdown.Code(mark=True)))
    assert "<pre><code>  * &lt;i&gt;\n</code></pre>" in MarkdownIt("commonmark").render(markdown)


def test_transliterate_leaves_code_verbatim() -> None:
    assert (
        _mode_markdown("<p><code>café</code></p>", Markdown(document=Markdown.Document(transliterate=True))) == "`café`"
    )


def test_wrap_before_transliterated_space() -> None:
    options = Markdown(wrapping=Markdown.Wrapping(width=5), document=Markdown.Document(transliterate=True))
    assert parse("<p>a abc&nbsp;d</p>").to_markdown(options) == "a abc\nd"


def test_wrap_and_transliterate_compose() -> None:
    html = "<p>The “quick” brown fox — jumps over the lazy dog today.</p>"
    config = Markdown(wrapping=Markdown.Wrapping(width=30), document=Markdown.Document(transliterate=True))
    expected = 'The "quick" brown fox -- jumps\nover the lazy dog today.'
    assert _mode_markdown(html, config) == expected


def test_wrap_width_rejects_negative() -> None:
    with pytest.raises(ValueError, match="wrap_width"):
        parse("<p>x</p>").to_markdown(Markdown(wrapping=Markdown.Wrapping(width=-1)))


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param(
            "<h2>H</h2>", Markdown(headings=Markdown.Headings(style="atx_closed")), "## H ##", id="heading-atx-closed"
        ),
        pytest.param(
            "<h1>H</h1>", Markdown(headings=Markdown.Headings(style="setext")), "H\n=", id="heading-setext-h1"
        ),
        pytest.param(
            "<h2>Hi</h2>", Markdown(headings=Markdown.Headings(style="setext")), "Hi\n--", id="heading-setext-h2"
        ),
        pytest.param(
            "<h1></h1>", Markdown(headings=Markdown.Headings(style="setext")), "#", id="heading-empty-setext-h1"
        ),
        pytest.param(
            "<h2> </h2>", Markdown(headings=Markdown.Headings(style="setext")), "##", id="heading-empty-setext-h2"
        ),
        pytest.param(
            "<h1></h1><p>after</p>",
            Markdown(headings=Markdown.Headings(style="setext")),
            "#\n\nafter",
            id="heading-empty-setext-before-paragraph",
        ),
        pytest.param(
            "<h3>H</h3>",
            Markdown(headings=Markdown.Headings(style="setext")),
            "### H",
            id="heading-setext-h3-falls-back",
        ),
        pytest.param(
            "<ul><li><h3>H</h3></li></ul>",
            Markdown(headings=Markdown.Headings(style="setext")),
            "- ### H",
            id="list-heading-setext-h3-falls-back",
        ),
        pytest.param(
            "<ul><li><h1>H</h1></li></ul>",
            Markdown(headings=Markdown.Headings(style="setext")),
            "- \n  H\n  =",
            id="list-heading-setext-h1",
        ),
    ],
)
def test_heading_style(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


def _configured_markdown(html: str, options: Markdown) -> str:
    return parse(html).to_markdown(options)


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param("<ul><li>a</li></ul>", Markdown(lists=Markdown.Lists(bullets="*")), "* a", id="bullets-single"),
        pytest.param(
            "<ul><li>a<ul><li>b<ul><li>c</li></ul></li></ul></li></ul>",
            Markdown(lists=Markdown.Lists(bullets="*+")),
            "* a\n  + b\n    * c",
            id="bullets-cycled-by-depth",
        ),
        pytest.param(
            "<ul><li>a</li></ul><ul><li>b</li></ul>",
            Markdown(lists=Markdown.Lists(bullets="*")),
            "* a\n- b",
            id="bullets-adjacent-list-switches-from-configured",
        ),
        pytest.param(
            "<ul><li>a</li><li>b</li></ul>",
            Markdown(lists=Markdown.Lists(bullets="•")),
            "• a\n• b",
            id="bullets-non-ascii",
        ),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul></li></ul>",
            Markdown(lists=Markdown.Lists(bullets="•◦")),
            "• a\n  ◦ b",
            id="bullets-non-ascii-cycled-by-depth",
        ),
        pytest.param(
            "<ul><li>a</li></ul><ul><li>b</li></ul>",
            Markdown(lists=Markdown.Lists(bullets="•")),
            "• a\n- b",
            id="bullets-non-ascii-adjacent-list-switches",
        ),
        pytest.param(
            "<ul><li>a</li></ul>",
            Markdown(lists=Markdown.Lists(bullets="🔹")),
            "🔹 a",
            id="bullets-non-ascii-astral",
        ),
    ],
)
def test_bullets(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param("<p><b>x</b></p>", Markdown(inline=Markdown.Inline(strong="__")), "__x__", id="strong-underscore"),
        pytest.param(
            "<p><em>x</em></p>", Markdown(inline=Markdown.Inline(emphasis="_")), "_x_", id="emphasis-underscore"
        ),
        pytest.param(
            "!<em>x</em>", Markdown(inline=Markdown.Inline(emphasis="[[")), "![[x[[", id="bang-before-custom-brackets"
        ),
        pytest.param(
            "<p>a<b>x</b>b</p>",
            Markdown(inline=Markdown.Inline(strong="•")),
            "a•x•b",
            id="strong-non-ascii-short-run",
        ),
        pytest.param(
            "<p>a<i>x</i>b</p>",
            Markdown(inline=Markdown.Inline(emphasis="é")),
            "aéxéb",
            id="emphasis-non-ascii-short-run",
        ),
        pytest.param(
            "<p><b>&nbsp;x<br>y</b></p>",
            Markdown(inline=Markdown.Inline(strong="•")),
            "<strong>\u00a0x<br>y</strong>",
            id="strong-non-ascii-falls-back-to-html",
        ),
        pytest.param(
            "<p><b><i>x</i></b></p>",
            Markdown(inline=Markdown.Inline(strong="«", emphasis="»")),
            "«»x»«",
            id="strong-and-emphasis-non-ascii-share-lead-byte",
        ),
        pytest.param(
            "<p>a<b>x</b><i>y</i><s>z</s>b</p>",
            Markdown(inline=Markdown.Inline(ignore_emphasis=True)),
            "axyzb",
            id="ignore-emphasis",
        ),
        pytest.param(
            "<p>a<s>z</s>b</p>", Markdown(inline=Markdown.Inline(strikethrough="hide")), "ab", id="strikethrough-hide"
        ),
        pytest.param("<p>H<sub>2</sub>O</p>", Markdown(inline=Markdown.Inline(sub="~")), "H~2~O", id="sub-symbol"),
        pytest.param("<p>H<sub>2</sub>O</p>", Markdown(), "H2O", id="sub-default-plain"),
        pytest.param("<p>x<sup>2</sup></p>", Markdown(inline=Markdown.Inline(sup="^")), "x^2^", id="sup-symbol"),
        pytest.param(
            "<p><q>hi</q></p>",
            Markdown(inline=Markdown.Inline(quote_open="«", quote_close="»")),
            "«hi»",
            id="quote-custom",
        ),
        pytest.param("<p><q>hi</q></p>", Markdown(), '"hi"', id="quote-default"),
    ],
)
def test_inline_markers(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param(
            "<pre><code>x=1</code></pre>",
            Markdown(code=Markdown.Code(block_style="indented")),
            "    x=1",
            id="code-indented",
        ),
        pytest.param(
            "<pre><code>x=1\ny=2</code></pre>",
            Markdown(code=Markdown.Code(block_style="indented")),
            "    x=1\n    y=2",
            id="code-indented-multiline",
        ),
        pytest.param(
            "<pre><code>x=1</code></pre>",
            Markdown(code=Markdown.Code(mark=True)),
            "[code]\n```\nx=1\n```\n[/code]",
            id="code-mark",
        ),
        pytest.param(
            "<pre><code>x</code></pre>",
            Markdown(code=Markdown.Code(language="py")),
            "```py\nx\n```",
            id="code-default-language",
        ),
        pytest.param(
            '<pre><code class="language-c">x</code></pre>',
            Markdown(code=Markdown.Code(language="py")),
            "```c\nx\n```",
            id="code-language-class-wins",
        ),
    ],
)
def test_code_blocks(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


_INDENTED: Final[Markdown] = Markdown(code=Markdown.Code(block_style="indented"))
_INDENTED_SINGLE: Final[Markdown] = Markdown(
    code=Markdown.Code(block_style="indented"), document=Markdown.Document(block_spacing="single")
)


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        # an indented code block cannot interrupt a paragraph, so a blank line goes before it whatever the layout
        pytest.param("<ul><li>a<pre>&lt;b&gt;</pre></li></ul>", _INDENTED, "- a\n\n      <b>", id="tight-item"),
        pytest.param(
            "<ul><li><input type=checkbox><pre>&lt;b&gt;</pre></li></ul>",
            _INDENTED,
            "- [ ]\n\n      <b>",
            id="task-item",
        ),
        pytest.param("text<pre>&lt;b&gt;</pre>", _INDENTED_SINGLE, "text\n\n    <b>", id="single-spacing"),
        pytest.param("<blockquote>a<pre>&lt;b&gt;</pre></blockquote>", _INDENTED, "> a\n>\n>     <b>", id="quote"),
        pytest.param("<blockquote><pre>&lt;b&gt;</pre></blockquote>", _INDENTED, ">     <b>", id="quote-start"),
        # a block that opens a list item is fenced: its marker line may itself continue a paragraph above it
        pytest.param("<ul><li><pre>&lt;b&gt;</pre></li></ul>", _INDENTED, "- \n  ```\n  <b>\n  ```", id="item-start"),
        pytest.param(
            '<ul><li><div style="white-space: pre">&lt;b&gt;</div></li></ul>',
            _INDENTED,
            "- ```\n  <b>\n  ```",
            id="item-marker-line",
        ),
        # a quote that follows another in a tight item continues it, so its first block is not under a blank line
        pytest.param(
            "<ul><li><blockquote>a</blockquote><blockquote><pre>&lt;b&gt;</pre></blockquote></li></ul>",
            _INDENTED,
            "- \n  > a\n  > ```\n  > <b>\n  > ```",
            id="quote-under-quote",
        ),
        # under a list a reader still holds open the indent continues its last item, so the block is fenced
        pytest.param(
            "<ul><li>a</li><li>b</li></ul><pre>&lt;b&gt;</pre>", _INDENTED, "- a\n- b\n\n```\n<b>\n```", id="after-list"
        ),
        pytest.param(
            "<ul><li>a</li><li>b</li></ul><pre>&lt;b&gt;</pre>",
            _INDENTED_SINGLE,
            "- a\n- b\n```\n<b>\n```",
            id="after-list-single-spacing",
        ),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul><pre>&lt;b&gt;</pre></li></ul>",
            _INDENTED,
            "- a\n  - b\n  ```\n  <b>\n  ```",
            id="after-nested-list",
        ),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul><blockquote><pre>&lt;b&gt;</pre></blockquote></li></ul>",
            _INDENTED,
            "- a\n  - b\n  > ```\n  > <b>\n  > ```",
            id="after-nested-list-in-quote",
        ),
        pytest.param(
            "<b><ul><li>a</li></ul></b><pre>&lt;b&gt;</pre>",
            _INDENTED,
            "- **a**\n\n```\n<b>\n```",
            id="after-list-in-emphasis",
        ),
        pytest.param(
            "<ul><li>a</li></ul>b<pre>&lt;b&gt;</pre>",
            _INDENTED_SINGLE,
            "- a\nb\n```\n<b>\n```",
            id="after-list-lazy-text",
        ),
        # a blank line and then other content, or the marker of a later item, end the list
        pytest.param(
            "<ul><li>a</li></ul><p>b</p><pre>&lt;b&gt;</pre><pre>&lt;c&gt;</pre>",
            _INDENTED,
            "- a\n\nb\n\n    <b>\n\n    <c>",
            id="after-list-and-paragraph",
        ),
        pytest.param(
            "<ul><li>q<blockquote><ul><li>a</li></ul><p>b</p><pre>&lt;b&gt;</pre></blockquote></li></ul>",
            _INDENTED,
            "- q\n  > - a\n  >\n  > b\n  >\n  >     <b>",
            id="after-quoted-list-and-paragraph",
        ),
        pytest.param(
            "<ul><li>a<ul><li>b</li></ul></li><li>c<pre>&lt;b&gt;</pre></li></ul>",
            _INDENTED,
            "- a\n  - b\n- c\n\n      <b>",
            id="after-nested-list-in-next-item",
        ),
        pytest.param(
            "<ul><li>a<ul>k<li><pre>&lt;b&gt;</pre></li></ul></li></ul>",
            _INDENTED,
            "- a\n\n  k\n\n  - \n    ```\n    <b>\n    ```",
            id="item-start-after-text-in-the-list",
        ),
        # an indented code block cannot start with a blank line, which behind a list marker leaves the item empty
        pytest.param(
            '<ol><li><div style="white-space: pre">\n&lt;b&gt;</div></li></ol>',
            _INDENTED,
            "1. ```\n   \n   <b>\n   ```",
            id="blank-first-line",
        ),
        pytest.param("<pre> \n&lt;b&gt;</pre>", _INDENTED, "```\n \n<b>\n```", id="space-first-line"),
        pytest.param("<pre> </pre>", _INDENTED, "```\n \n```", id="space-only"),
        pytest.param("<pre></pre>", _INDENTED, "```\n```", id="empty"),
        # past the indent cap the outermost list is written as HTML, so the block keeps its item
        pytest.param(
            f"{'<ul><li>' * 10}<pre>&lt;b&gt;</pre>{'</li></ul>' * 10}",
            _INDENTED,
            f"{'<ul><li>' * 10}<pre>&lt;b&gt;</pre>{'</li></ul>' * 10}",
            id="past-indent-cap",
        ),
    ],
)
def test_indented_code_block_position(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


@pytest.mark.parametrize(
    ("html", "opts"),
    [
        pytest.param("<ul><li>a<pre>{}</pre></li></ul>", _INDENTED, id="tight-item"),
        pytest.param("text<pre>{}</pre>", _INDENTED_SINGLE, id="single-spacing"),
        pytest.param("<ul><li>a</li><li>b</li></ul><pre>{}</pre>", _INDENTED, id="after-list"),
        pytest.param(
            "<ul><li><blockquote>a</blockquote><blockquote><pre>{}</pre></blockquote></li></ul>",
            _INDENTED,
            id="quote-under-quote",
        ),
        pytest.param(
            '<p>a</p><ol><li><div style="white-space: pre">\n{}</div></li></ol>',
            _INDENTED_SINGLE,
            id="blank-first-line",
        ),
        pytest.param(
            "<ul><li>a<ul>k<li><pre>{}</pre></li></ul></li></ul>", _INDENTED, id="item-start-after-text-in-the-list"
        ),
        pytest.param(
            "<ul><li><blockquote>b</blockquote><blockquote><ul><li><pre>{}</pre></li></ul></blockquote></li></ul>",
            _INDENTED,
            id="item-start-under-quote",
        ),
    ],
)
def test_indented_code_block_reads_as_code(html: str, opts: Markdown) -> None:
    # the text of the block spells a tag, and a reader that takes it as code shows it instead of running it
    output: Final[str] = _configured_markdown(html.format("&lt;script&gt;x&lt;/script&gt;"), opts)
    rendered: Final[Element] = parse_fragment(MarkdownIt("commonmark").render(output))
    code: Final[Element | None] = rendered.find("code")
    assert code is not None
    assert (rendered.find("script"), code.text.strip()) == (None, "<script>x</script>")


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param(
            '<p><a href="http://x">L</a></p>',
            Markdown(links=Markdown.Links(style="reference")),
            "[L][1]\n\n[1]: http://x",
            id="link-reference",
        ),
        pytest.param(
            '<p><a href="/a" title="T">A</a> <a href="/b">B</a></p>',
            Markdown(links=Markdown.Links(style="reference")),
            '[A][1] [B][2]\n\n[1]: /a "T"\n[2]: /b',
            id="link-reference-multiple",
        ),
        pytest.param(
            '<p><a href="">L</a></p>',
            Markdown(links=Markdown.Links(style="reference")),
            "[L][1]\n\n[1]: <>",
            id="link-reference-empty-href",
        ),
        pytest.param(
            '<p><a href="http://x.com">http://x.com</a></p>', Markdown(), "<http://x.com>", id="autolink-match"
        ),
        pytest.param(
            '<p><a href="http://x.com">text</a></p>',
            Markdown(),
            "[text](http://x.com)",
            id="link-autolink-no-match",
        ),
        pytest.param(
            '<p><a href="http://x.com">http://x.com</a></p>',
            Markdown(links=Markdown.Links(autolink=False)),
            "[http://x.com](http://x.com)",
            id="link-autolink-disabled",
        ),
        pytest.param(
            '<p><a href="/p">L</a></p>',
            Markdown(links=Markdown.Links(title=True)),
            '[L](/p "/p")',
            id="link-title-from-href",
        ),
        pytest.param('<p><a href="/p">L</a></p>', Markdown(links=Markdown.Links(ignore=True)), "L", id="link-ignore"),
        pytest.param(
            '<p><a href="#sec">L</a></p>',
            Markdown(links=Markdown.Links(skip_internal=True)),
            "L",
            id="link-skip-internal",
        ),
        pytest.param(
            '<p><a href="page">L</a></p>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            "[L](http://s/page)",
            id="link-base",
        ),
        pytest.param(
            '<p><a href="http://x/p">L</a></p>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            "[L](http://x/p)",
            id="link-base-url-absolute-untouched",
        ),
    ],
)
def test_links(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param(
            '<p><img src="i" alt="cat"></p>', Markdown(images=Markdown.Images(mode="alt")), "cat", id="image-alt"
        ),
        pytest.param(
            '<p>a<img src="i">b</p>', Markdown(images=Markdown.Images(mode="ignore")), "ab", id="image-ignore"
        ),
        pytest.param(
            '<p><img src="i">b</p>',
            Markdown(images=Markdown.Images(default_alt="img")),
            "![img](i)b",
            id="image-default-alt",
        ),
        pytest.param(
            '<p>a<img src="i">b</p>',
            Markdown(images=Markdown.Images(mode="alt", default_alt="img")),
            "aimgb",
            id="image-alt-default-alt",
        ),
        pytest.param(
            '<p><img src="p.png">x</p>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            "![](http://s/p.png)x",
            id="image-base-url",
        ),
    ],
)
def test_images(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param('<p>a <img alt="&lt;i&gt;x&lt;/i&gt;"></p>', "a \\<i>x\\</i>", id="raw-html"),
        pytest.param('<p><img alt="\\">&lt;b&gt;</p>', "\\\\\\<b>", id="backslash-before-escaped-text"),
        pytest.param('<p>q<img alt="`">w<code>&lt;u&gt;</code></p>', "q\\`w`<u>`", id="backtick-before-code-span"),
        pytest.param('<p><img alt="*a* _b_ [c](d)"></p>', "\\*a\\* \\_b\\_ \\[c\\](d)", id="emphasis-and-link"),
        pytest.param('<p>&amp;<img alt="lt;"></p>', "\\&lt;", id="reference-finished-by-alt"),
        pytest.param('<p><img alt="# a"></p>', "\\# a", id="line-start-heading"),
        pytest.param('<p><img alt="1. a"></p>', "1\\. a", id="line-start-list-number"),
        pytest.param('<p><img alt="a&#10;&#10;&gt; b"></p>', "a > b", id="line-breaks-collapse"),
        pytest.param('<p><b><img alt=" a "></b>b</p>', "**a** b", id="edge-spaces-leave-emphasis"),
        pytest.param('<h1><img alt="a&#10;&lt;b&gt;"></h1>', "# a \\<b>", id="heading"),
        pytest.param('<a href="u"><img alt="a](v) [b"></a>', "[a\\](v) \\[b](u)", id="link-text"),
        pytest.param("<p>a<img alt=pic>b</p>", "apicb", id="plain-run"),
        pytest.param('<p>a<img alt="">b</p>', "ab", id="empty-alt"),
        pytest.param("<p>12<img alt=x></p>", "12x", id="after-line-number"),
        pytest.param('<p>&amp;<img alt="">lt;</p>', "\\&lt;", id="empty-alt-keeps-reference"),
    ],
)
def test_alt_only_image_text_is_prose(html: str, expected: str) -> None:
    assert parse(html).to_markdown(Markdown(images=Markdown.Images(mode="alt"))) == expected


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param(
            '<p><img alt="aa bb cc dd"></p>',
            Markdown(images=Markdown.Images(mode="alt"), wrapping=Markdown.Wrapping(width=5)),
            "aa bb\ncc dd",
            id="wrap",
        ),
        pytest.param(
            '<p><img alt="café"></p>',
            Markdown(images=Markdown.Images(mode="alt"), document=Markdown.Document(transliterate=True)),
            "cafe",
            id="transliterate",
        ),
    ],
)
def test_alt_only_image_text_follows_layout_options(html: str, opts: Markdown, expected: str) -> None:
    assert parse(html).to_markdown(opts) == expected


def test_alt_only_image_with_empty_alt_writes_nothing() -> None:
    document = parse("<p>a<img alt=x>b</p>")
    image = document.find("img")
    assert image is not None
    image.attrs["alt"] = ""
    assert document.to_markdown(Markdown(images=Markdown.Images(mode="alt"))) == "ab"


def test_alt_only_image_text_renders_no_markup() -> None:
    root: Final[Document] = parse('<p>a <img alt="&lt;i&gt;x&lt;/i&gt; &lt;a href=y&gt;"></p>')
    output: Final[str] = root.to_markdown(Markdown(images=Markdown.Images(mode="alt")))
    paragraph: Final[Element | None] = parse_fragment(MarkdownIt("commonmark").render(output)).find("p")
    assert paragraph is not None
    assert paragraph.find("i") is None
    assert paragraph.find("a") is None
    assert paragraph.text == "a <i>x</i> <a href=y>"


def test_alt_only_image_text_on_detached_inline_element() -> None:
    # the prose writer scans for what follows a trailing no-break space, past the top of a tree with no block
    italic = parse('<p><i><img alt="y&nbsp;"></i></p>').find("i")
    assert italic is not None
    italic.extract()
    assert italic.to_markdown(Markdown(images=Markdown.Images(mode="alt"))) == "y&#160;"


def test_alt_only_image_text_follows_escaping_mode() -> None:
    opts: Final[Markdown] = Markdown(images=Markdown.Images(mode="alt"), escaping=Markdown.Escaping(mode="none"))
    assert parse('<p><img alt="[a] &lt;b&gt;"></p>').to_markdown(opts) == "[a] <b>"


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param("<strong><img></strong>", Markdown(images=Markdown.Images(mode="alt")), "", id="image-no-alt"),
        pytest.param(
            "<strong><img><br>z</strong>",
            Markdown(images=Markdown.Images(mode="alt")),
            "  \n**z**",
            id="image-no-alt-break",
        ),
        pytest.param(
            "<strong><img></strong>",
            Markdown(images=Markdown.Images(mode="alt", default_alt="pic")),
            " **pic**",
            id="image-default-alt",
        ),
        pytest.param(
            "<em><q></q></em>",
            Markdown(inline=Markdown.Inline(quote_open="", quote_close="")),
            " <em></em>",
            id="quote-no-marks",
        ),
        pytest.param(
            "<em><q><br>z</q></em>",
            Markdown(inline=Markdown.Inline(quote_open="", quote_close="")),
            " *\\\nz*",
            id="quote-no-marks-break",
        ),
    ],
)
def test_emphasis_run_with_nothing_written_after_it(html: str, opts: Markdown, expected: str) -> None:
    lead = "lorem ipsum dolor " * 6
    paragraph = parse(f"<p>{lead}{html}</p>").find("p")
    assert paragraph is not None
    assert paragraph.to_markdown(opts) == lead.rstrip() + expected


def test_alt_image_with_empty_alt_opens_no_emphasis() -> None:
    document = parse("<p>a <em><img alt=x></em> b</p>")
    image = document.find("img")
    assert image is not None
    image.attrs["alt"] = ""
    assert document.to_markdown(Markdown(images=Markdown.Images(mode="alt", default_alt="pic"))) == "a b"


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param(
            "<table><tr><th>Name</th><th>X</th></tr><tr><td>a</td><td>bb</td></tr></table>",
            Markdown(tables=Markdown.Tables(pad=True)),
            "| Name | X   |\n| ---- | --- |\n| a    | bb  |",
            id="table-pad",
        ),
        pytest.param(
            "<table><tr><td>a</td></tr><tr><td>b</td></tr></table>",
            Markdown(tables=Markdown.Tables(pad=True, header="none")),
            "|     |\n| --- |\n| a   |\n| b   |",
            id="table-pad-no-header",
        ),
        pytest.param(
            "<table><tr><td>a</td><td>b</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="strip")),
            "a b",
            id="table-strip",
        ),
        pytest.param(
            "<table><tr><td><b>a</b> c</td><td>b</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="strip")),
            "**a** c b",
            id="table-strip-cell-markup",
        ),
        pytest.param(
            "<table><tr><td colspan=2>A</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="strip")),
            "A",
            id="table-strip-with-span",
        ),
        pytest.param(
            "<table><caption>cap</caption><tr><td>a</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="strip")),
            "cap\n\na",
            id="table-strip-caption",
        ),
        pytest.param(
            "<table><caption>cap</caption><tr><td>a</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="html")),
            "<table><caption>cap</caption><tbody><tr><td>a</td></tr></tbody></table>",
            id="table-html-keeps-caption-once",
        ),
        pytest.param(
            "<table><tr><td>a</td></tr><tr><td>b</td></tr></table>",
            Markdown(tables=Markdown.Tables(header="detect")),
            "|  |\n| --- |\n| a |\n| b |",
            id="table-header-detect-no-header",
        ),
        pytest.param(
            "<table><tr><th>H</th></tr><tr><td>a</td></tr></table>",
            Markdown(tables=Markdown.Tables(header="detect")),
            "| H |\n| --- |\n| a |",
            id="table-header-detect-with-th",
        ),
        pytest.param(
            "<table><thead><tr><td>H</td></tr></thead><tbody><tr><td>a</td></tr></tbody></table>",
            Markdown(tables=Markdown.Tables(header="detect")),
            "| H |\n| --- |\n| a |",
            id="table-header-detect-thead",
        ),
        pytest.param(
            "<table><tr><!--c--><td>a</td><td>bb</td></tr></table>",
            Markdown(tables=Markdown.Tables(pad=True)),
            "| a   | bb  |\n| --- | --- |",
            id="table-pad-comment-in-row",
        ),
        pytest.param(
            "<table><tr><!--c--><td>a</td><td>b</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="strip")),
            "a b",
            id="table-strip-comment-in-row",
        ),
        pytest.param(
            "<table><tr><th>H</th></tr><tr><td>a</td></tr></table>",
            Markdown(tables=Markdown.Tables(header="none")),
            "|  |\n| --- |\n| H |\n| a |",
            id="table-header-none",
        ),
        pytest.param(
            "<table><tr><td>a<table><tr><td>b</td></tr></table></td><td>c</td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| a b | c |\n| --- | --- |",
            id="cell-blocks-text-flattens-nested-table",
        ),
        pytest.param(
            "<table><tr><td><ul><li>x</li><li>y</li></ul></td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| * x * y |\n| --- |",
            id="cell-blocks-text-keeps-list-markers",
        ),
        pytest.param(
            '<table><tr><th>Traded as</th><td><ul><li><a href="/nasdaq">Nasdaq</a></li>'
            "<li>DJIA</li></ul></td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| Traded as | * [Nasdaq](/nasdaq) * DJIA |\n| --- | --- |",
            id="cell-blocks-text-keeps-links-and-markers",
        ),
        pytest.param(
            '<table><tr><td><ol start="3"><li>a</li><li value="7">b</li><li>c</li></ol></td></tr></table>',
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| 3. a 7. b 8. c |\n| --- |",
            id="cell-blocks-text-keeps-ordered-numbers",
        ),
        pytest.param(
            f'<table><tr><td><ol start="{sys.maxsize}"><li>a</li><li>b</li></ol></td></tr></table>',
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            f"| {sys.maxsize}. a {sys.maxsize}. b |\n| --- |",
            id="cell-blocks-text-ordered-number-limit",
        ),
        pytest.param(
            "<table><tr><td><ul><li>a</li><li>b</li><li>c<ul><li>d</li></ul></li></ul></td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| * a * b * c * d |\n| --- |",
            id="cell-blocks-text-keeps-nested-items",
        ),
        pytest.param(
            '<table><tr><td><ul><li>a<ol start="4"><li>b</li><li value="9">c</li></ol></li><li>d</li>'
            "</ul></td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| * a 4. b 9. c * d |\n| --- |",
            id="cell-blocks-text-nested-ordered-list",
        ),
        pytest.param(
            "<table><tr><td>a<br>b</td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| a b |\n| --- |",
            id="cell-blocks-text-break-is-a-space",
        ),
        pytest.param(
            "<table><tr><td><table><tr><td><b>x</b>|y</td></tr></table></td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| **x**\\|y |\n| --- |",
            id="cell-blocks-text-keeps-inline-markup",
        ),
        pytest.param(
            "<table><tr><td><table><thead><tr><th>H</th></tr></thead>"
            "<tbody><tr><td><ul><li>u</li></ul><ol><li>o</li></ol><menu><li>m</li></menu>"
            "<table><tr><td>t</td></tr></table></td></tr></tbody>"
            "<tfoot><tr><td>f</td></tr></tfoot></table></td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| H * u 1. o * m t f |\n| --- |",
            id="cell-blocks-text-spaces-every-boundary",
        ),
        pytest.param(
            "<table><tr><td>a<table><tr><td>b</td></tr></table></td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="html", pad=True)),
            "| a<table><tr><td>b</td></tr></table> |\n| ----------------------------------- |",
            id="cell-blocks-html-widens-the-padded-column",
        ),
        pytest.param(
            '<table><tr><td><table><tbody class="x"><tr><td>b</td></tr></tbody></table></td></tr></table>',
            Markdown(),
            '| <table><tbody class="x"><tr><td>b</td></tr></table> |\n| --- |',
            id="cell-html-keeps-a-tbody-that-carries-attributes",
        ),
        pytest.param(
            '<table><tr><td><table><tr><td><!--a\nb--><img src="a\nb"></td></tr></table></td></tr></table>',
            Markdown(),
            '| <table><tr><td><img src="a&#10;b"></td></tr></table> |\n| --- |',
            id="cell-html-preserves-line-break-in-attribute",
        ),
        pytest.param(
            "<table><tr><td>a|b</td></tr></table>",
            Markdown(escaping=Markdown.Escaping(mode="all")),
            "| a\\|b |\n| --- |",
            id="cell-pipe-escaped-once-under-escape-all",
        ),
        pytest.param(
            '<table><tr><td><a href="u|v" title="t|t">a|b</a></td></tr></table>',
            Markdown(),
            '| [a\\|b](u\\|v "t\\|t") |\n| --- |',
            id="cell-pipe-escaped-in-link-text-url-and-title",
        ),
        pytest.param(
            '<table><tr><td><a href="u |v">x</a></td></tr></table>',
            Markdown(),
            "| [x](<u \\|v>) |\n| --- |",
            id="cell-pipe-escaped-in-bracketed-url",
        ),
        pytest.param(
            '<table><tr><td><img src="a|b.png" alt="x|y"></td></tr></table>',
            Markdown(),
            "| ![x\\|y](a\\|b.png) |\n| --- |",
            id="cell-pipe-escaped-in-image",
        ),
        pytest.param(
            '<table><tr><td><img src="s.png" alt="x|y"></td></tr></table>',
            Markdown(images=Markdown.Images(mode="alt")),
            "| x\\|y |\n| --- |",
            id="cell-pipe-escaped-in-bare-alt-text",
        ),
        pytest.param(
            '<table><tr><td><img src="a|b.png" alt="x"></td></tr></table>',
            Markdown(images=Markdown.Images(mode="html")),
            '| <img src="a\\|b.png" alt="x"> |\n| --- |',
            id="cell-pipe-escaped-in-embedded-html",
        ),
        pytest.param(
            '<table><td><a href="  "></a>',
            Markdown(),
            '| <a href="&#32;&#32;"></a> |\n| --- |',
            id="cell-link-keeps-destination-spaces",
        ),
        pytest.param(
            '<table><td><a href="  ">x<img src="u" alt="alt"></a>',
            Markdown(images=Markdown.Images(mode="ignore")),
            '| <a href="&#32;&#32;">x</a> |\n| --- |',
            id="cell-link-keeps-image-ignore",
        ),
        pytest.param(
            '<table><td><a href="  ">x<img src="u" alt="alt"></a>',
            Markdown(images=Markdown.Images(mode="alt")),
            '| <a href="&#32;&#32;">xalt</a> |\n| --- |',
            id="cell-link-keeps-image-alt",
        ),
        pytest.param(
            '<table><td><a href="  ">x<em>y</em></a>',
            Markdown(),
            '| <a href="&#32;&#32;">x*y*</a> |\n| --- |',
            id="cell-link-keeps-emphasis",
        ),
        pytest.param(
            '<table><td><a href="  ">x</a>',
            Markdown(links=Markdown.Links(ignore=True)),
            "| x |\n| --- |",
            id="cell-link-ignored",
        ),
        pytest.param(
            '<table><td><a href="#  ">x</a>',
            Markdown(links=Markdown.Links(skip_internal=True)),
            "| x |\n| --- |",
            id="cell-internal-link-skipped",
        ),
        pytest.param(
            '<table><td><a href="a  b">x</a>',
            Markdown(links=Markdown.Links(skip_internal=True)),
            '| <a href="a&#32;&#32;b">x</a> |\n| --- |',
            id="cell-noninternal-link-kept",
        ),
        pytest.param(
            '<table><td><a href="a  b">x</a>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            "| [x](<http://s/a&#32;&#32;b>) |\n| --- |",
            id="cell-link-base-url",
        ),
        pytest.param(
            '<table><td><a href="http://x/a  b">x</a>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            '| <a href="http://x/a&#32;&#32;b">x</a> |\n| --- |',
            id="cell-link-absolute-with-base-url",
        ),
        pytest.param(
            '<table><td><a href="#  ">x</a>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            '| <a href="#&#32;&#32;">x</a> |\n| --- |',
            id="cell-link-internal-with-base-url",
        ),
        pytest.param(
            '<table><td><a href="  ">x</a>',
            Markdown(links=Markdown.Links(style="reference")),
            "| [x][1] |\n| --- |\n\n[1]: <  >",
            id="cell-link-reference",
        ),
        pytest.param(
            '<table><td><a href="  ">x</a>',
            Markdown(links=Markdown.Links(title=True)),
            '| [x](<&#32;&#32;> "&#32;&#32;") |\n| --- |',
            id="cell-link-title",
        ),
        pytest.param(
            '<table><td><a href="x" title="a  b">y</a>',
            Markdown(),
            '| [y](x "a&#32;&#32;b") |\n| --- |',
            id="cell-link-title-space-run",
        ),
        pytest.param(
            '<table><td><a href="x" title="a  b"></a>',
            Markdown(),
            '| [](x "a&#32;&#32;b") |\n| --- |',
            id="cell-link-title-space-run-no-text",
        ),
        pytest.param(
            '<table><th><a href="x" title="  a">y</a>',
            Markdown(),
            '| [y](x "&#32;&#32;a") |\n| --- |',
            id="cell-link-title-leading-space-run-in-header",
        ),
        pytest.param(
            '<table><td><a href="x" title="a  ">y</a>',
            Markdown(),
            '| [y](x "a&#32;&#32;") |\n| --- |',
            id="cell-link-title-trailing-space-run",
        ),
        pytest.param(
            '<table><td><a href="x" title="a  |b">y</a>',
            Markdown(),
            '| [y](x "a&#32;&#32;\\|b") |\n| --- |',
            id="cell-link-title-space-run-pipe",
        ),
        pytest.param(
            '<table><td><b><a href="x" title="a  b">y</a></b>',
            Markdown(),
            '| **[y](x "a&#32;&#32;b")** |\n| --- |',
            id="cell-link-title-space-run-in-emphasis",
        ),
        pytest.param(
            '<table><td><a href="x" title="a b">y</a>',
            Markdown(),
            '| [y](x "a b") |\n| --- |',
            id="cell-link-title-single-space-kept",
        ),
        pytest.param(
            '<table><td><a href="x" title="a ">y</a>',
            Markdown(),
            '| [y](x "a ") |\n| --- |',
            id="cell-link-title-trailing-single-space-kept",
        ),
        pytest.param(
            '<table><td><a href="a  b">y</a>',
            Markdown(links=Markdown.Links(title=True)),
            '| [y](<a&#32;&#32;b> "a&#32;&#32;b") |\n| --- |',
            id="cell-link-title-option-space-run",
        ),
        pytest.param(
            '<table><td><a href="a b">y</a>',
            Markdown(links=Markdown.Links(title=True)),
            '| [y](<a b> "a b") |\n| --- |',
            id="cell-link-title-option-single-space-kept",
        ),
        pytest.param(
            '<table><td><ol><li><a href="  ">x</a></li></ol>',
            Markdown(),
            '| <ol><li><a href="&#32;&#32;">x</a></li></ol> |\n| --- |',
            id="cell-html-block-keeps-link-spaces",
        ),
        pytest.param(
            '<table><td><img src="x" alt="a b ">',
            Markdown(images=Markdown.Images(mode="html")),
            '| <img src="x" alt="a b "> |\n| --- |',
            id="cell-html-keeps-single-attribute-spaces",
        ),
        pytest.param(
            "<table><td><ol><li><script>x</script><?l></li></ol>",
            Markdown(),
            "| <ol><li><script></script></li></ol> |\n| --- |",
            id="cell-html-block-omits-rawtext-and-pi",
        ),
        pytest.param(
            "<table><tr><td><ol><li>x</li></ol></td></tr></table>",
            Markdown(),
            "| <ol><li>x</li></ol> |\n| --- |",
            id="cell-ordered-list-becomes-html",
        ),
        pytest.param(
            "<table><tr><td><menu><li>x</li></menu></td></tr></table>",
            Markdown(),
            "| <menu><li>x</li></menu> |\n| --- |",
            id="cell-menu-becomes-html",
        ),
        pytest.param(
            "<table><tr><td><table><tr><td><svg><text>s</text></svg>t</td></tr></table></td></tr></table>",
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| st |\n| --- |",
            id="cell-blocks-text-flattens-foreign-content",
        ),
        pytest.param(
            "<table><tr><td><pre>a|b</pre></td></tr></table>",
            Markdown(),
            "| `a\\|b` |\n| --- |",
            id="cell-pipe-escaped-in-preformatted-text",
        ),
        pytest.param(
            "<table><tr><td><b>a<p>x</p></b></td></tr></table>",
            Markdown(),
            "| **a x** |\n| --- |",
            id="cell-paragraph-keeps-emphasis",
        ),
        pytest.param(
            "<table><tr><td><span><p>x</p></span></td></tr></table>",
            Markdown(converters={"span": lambda _element, content: content}),
            "| x |\n| --- |",
            id="cell-converter-content-with-a-block",
        ),
    ],
)
def test_markdown_table_options(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


def test_markdown_table_text_orphan_item() -> None:
    nested = Element(
        "table", children=[Element("tr", children=[Element("td", children=[Element("li", children=[Text("x")])])])]
    )
    table = Element("table", children=[Element("tr", children=[Element("td", children=[nested])])])
    assert table.to_markdown(Markdown(tables=Markdown.Tables(cell_blocks="text"))) == "| * x |\n| --- |"


@pytest.mark.parametrize(
    ("wrapped_list", "expected", "cell_html"),
    [
        pytest.param(
            "before <strong><ul><li>x</li><li>y</li></ul></strong> after",
            "| before **\\* x \\* y** after |\n| --- |",
            "before <strong>* x * y</strong> after",
            id="strong",
        ),
        pytest.param(
            "<em><ul><li>x</li></ul></em>",
            "| *\\* x* |\n| --- |",
            "<em>* x</em>",
            id="emphasis",
        ),
        pytest.param(
            '<a href="/x"><ul><li>one</li><li>two</li></ul></a>',
            "| [\\* one \\* two](/x) |\n| --- |",
            '<a href="/x">* one * two</a>',
            id="link",
        ),
        pytest.param(
            "<del><ul><li>one</li><li>two</li></ul></del>",
            "| ~~\\* one \\* two~~ |\n| --- |",
            "<s>* one * two</s>",
            id="strikethrough",
        ),
    ],
)
def test_markdown_table_text_list_inline_frames(wrapped_list: str, expected: str, cell_html: str) -> None:
    output = parse(f"<table><tr><td>{wrapped_list}</td></tr></table>").to_markdown(
        Markdown(tables=Markdown.Tables(cell_blocks="text"))
    )
    assert (output, _render(output).split("<th>", 1)[1].split("</th>", 1)[0]) == (expected, cell_html)


@pytest.mark.parametrize(
    ("html", "config", "expected"),
    [
        pytest.param(
            '<a href="/x"><ul><li>one</li><li>two</li></ul></a>',
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "[one two](/x)",
            id="outside-cell",
        ),
        pytest.param(
            '<table><tr><td><a href="/x"><ul><li>one</li><li>two</li></ul></a></td></tr></table>',
            Markdown(),
            "| [one two](/x) |\n| --- |",
            id="html-cell-blocks",
        ),
        pytest.param(
            '<table><tr><td><a href="/x"><p>one</p></a></td></tr></table>',
            Markdown(tables=Markdown.Tables(cell_blocks="text")),
            "| [one](/x) |\n| --- |",
            id="non-list-block",
        ),
    ],
)
def test_markdown_table_link_block_fallback(html: str, config: Markdown, expected: str) -> None:
    assert parse(html).to_markdown(config) == expected


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param(
            "<p>a&lt;b&gt;c</p>", Markdown(escaping=Markdown.Escaping(mode="all")), "a\\<b\\>c", id="escape-all"
        ),
        pytest.param(
            "<p>&amp;am<span>p;</span></p>",
            Markdown(escaping=Markdown.Escaping(mode="all")),
            "\\&amp;",
            id="escaped-amp-split-across-nodes",
        ),
        pytest.param(
            "<p>a*b_c</p>", Markdown(escaping=Markdown.Escaping(asterisks=False)), "a*b\\_c", id="escape-no-asterisks"
        ),
        pytest.param(
            "<p>a*b_c</p>",
            Markdown(escaping=Markdown.Escaping(underscores=False)),
            "a\\*b_c",
            id="escape-no-underscores",
        ),
        pytest.param(
            "<p>a<br>b</p>",
            Markdown(document=Markdown.Document(line_break="backslash")),
            "a\\\nb",
            id="break-backslash",
        ),
        pytest.param(
            "<p>a</p><p>b</p>",
            Markdown(document=Markdown.Document(block_spacing="single")),
            "a\nb",
            id="spacing-single",
        ),
        pytest.param("  <p>x</p>  ", Markdown(document=Markdown.Document(trim="none")), "x", id="doc-strip-none"),
        pytest.param("<p>x</p>", Markdown(document=Markdown.Document(trim="lstrip")), "x", id="doc-strip-lstrip"),
        pytest.param("<p>x</p>", Markdown(document=Markdown.Document(trim="rstrip")), "x", id="doc-strip-rstrip"),
    ],
)
def test_text_options(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param(
            "<p>&lt; &gt; # + - = ~ | ! &amp;</p>",
            Markdown(escaping=Markdown.Escaping(mode="all")),
            "\\< \\> \\# \\+ \\- \\= \\~ \\| \\! \\&",
            id="escape-all-every-char",
        ),
        pytest.param('<p><a href="">e</a></p>', Markdown(), "[e](<>)", id="link-empty-href-kept"),
        pytest.param(
            '<p><a href="page">L</a></p>',
            Markdown(links=Markdown.Links(skip_internal=True)),
            "[L](page)",
            id="link-skip-non-internal",
        ),
        pytest.param(
            '<p><a href="/abs?q=1">L</a></p>',
            Markdown(links=Markdown.Links(base_url="http://s")),
            "[L](http://s/abs?q=1)",
            id="link-base-url-rooted-path",
        ),
        pytest.param(
            '<p><a href="mailto:a@b">L</a></p>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            "[L](mailto:a@b)",
            id="link-base-url-mailto-absolute",
        ),
        pytest.param(
            '<p><img src="/p.png">x</p>',
            Markdown(links=Markdown.Links(base_url="http://s")),
            "![](http://s/p.png)x",
            id="image-root",
        ),
        pytest.param(
            '<p><img src="http://x/p">x</p>',
            Markdown(links=Markdown.Links(base_url="http://s")),
            "![](http://x/p)x",
            id="image-base-absolute-untouched",
        ),
        pytest.param(
            "<table><tr><!--c--><td>a</td></tr><tr><td>b</td></tr></table>",
            Markdown(tables=Markdown.Tables(header="detect")),
            "|  |\n| --- |\n| a |\n| b |",
            id="table-detect-comment-row",
        ),
        pytest.param(
            "<table><tr><th>H</th><td>x</td></tr><tr><td>a</td><td>b</td></tr></table>",
            Markdown(tables=Markdown.Tables(mode="strip")),
            "H x\n\na b",
            id="table-strip-with-th",
        ),
    ],
)
def test_option_edge_cases(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


# A bad value is not caught when the config is built (the typed fields are not enforced
# at runtime) but when the renderer reads the unpacked keyword; the match is the renderer
# keyword name, which the grouped field maps back to (e.g. Document.trim -> document_strip).
@pytest.mark.parametrize(
    ("operation", "exc", "match"),
    [
        pytest.param(
            lambda root: root.to_markdown(Markdown(headings=Markdown.Headings(style="nope"))),  # ty: ignore[invalid-argument-type]  # pass an invalid enum to test the renderer rejects it
            ValueError,
            "heading_style",
            id="invalid-enum",
        ),
        pytest.param(
            lambda root: root.to_markdown(Markdown(lists=Markdown.Lists(bullets=""))),
            ValueError,
            "bullets",
            id="empty-bullets",
        ),
        pytest.param(
            lambda root: root.to_markdown(Markdown(headings=Markdown.Headings(style=5))),  # ty: ignore[invalid-argument-type]  # pass a non-string to test the renderer's type check
            TypeError,
            "string",
            id="non-string-enum",
        ),
        pytest.param(
            lambda root: root.to_markdown(Markdown(inline=Markdown.Inline(strong=5))),  # ty: ignore[invalid-argument-type]  # pass a non-string to test the renderer's type check
            TypeError,
            "str",
            id="wrong-type-marker",
        ),
        pytest.param(
            lambda _root: Markdown(unknown_option=1),  # ty: ignore[unknown-argument]  # pass an unknown field to test it is rejected at construction
            TypeError,
            "keyword",
            id="unknown-keyword",
        ),
    ],
)
def test_invalid_options(operation: Callable[[Node], object], exc: type[Exception], match: str) -> None:
    root = parse("<p>x</p>")
    with pytest.raises(exc, match=match):
        operation(root)


# every case passes an invalid "bogus" value to test the renderer validates each enum at
# render time; the typed sub-config fields would otherwise block it, hence the ty: ignore
@pytest.mark.parametrize(
    ("config", "match"),
    [
        pytest.param(Markdown(inline=Markdown.Inline(strikethrough="bogus")), "strikethrough", id="strikethrough"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(code=Markdown.Code(block_style="bogus")), "code_block_style", id="code_block_style"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(links=Markdown.Links(style="bogus")), "link_style", id="link_style"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(images=Markdown.Images(mode="bogus")), "image_mode", id="image_mode"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(tables=Markdown.Tables(mode="bogus")), "table_mode", id="table_mode"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(tables=Markdown.Tables(header="bogus")), "table_header", id="table_header"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(tables=Markdown.Tables(cell_blocks="bogus")), "cell_blocks", id="cell_blocks"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(escaping=Markdown.Escaping(mode="bogus")), "escape_mode", id="escape_mode"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(document=Markdown.Document(line_break="bogus")), "line_break", id="line_break"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(document=Markdown.Document(block_spacing="bogus")), "block_spacing", id="block_spacing"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
        pytest.param(Markdown(document=Markdown.Document(trim="bogus")), "document_strip", id="document_strip"),  # ty: ignore[invalid-argument-type]  # invalid value tests the runtime enum check
    ],
)
def test_each_enum_is_validated(config: Markdown, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        parse("<p>x</p>").to_markdown(config)


def test_explicit_none_is_the_default() -> None:
    page = parse("<h1>Hi</h1><p>x</p>")
    assert page.to_markdown(None) == page.to_markdown()


def test_options_must_be_a_markdown() -> None:
    with pytest.raises(TypeError, match="options must be a Markdown"):
        parse("<p>x</p>").to_markdown(object())  # ty: ignore[invalid-argument-type]  # pass a non-Markdown to test the type error


def test_rejects_another_renderers_config() -> None:
    with pytest.raises(TypeError, match="options must be a Markdown, not PlainText"):
        parse("<p>x</p>").to_markdown(PlainText())  # ty: ignore[invalid-argument-type]  # the wrong config class is rejected


def test_rejects_extra_positional() -> None:
    with pytest.raises(TypeError):
        parse("<p>x</p>").to_markdown(Markdown(), Markdown())  # ty: ignore[too-many-positional-arguments]  # a second arg is rejected


@pytest.mark.parametrize(
    ("html", "opts", "expected"),
    [
        pytest.param(
            '<p><a href="a#b">L</a></p>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            "[L](http://s/a#b)",
            id="abs-hash-relative",
        ),
        pytest.param(
            '<p><a href="q?x">L</a></p>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            "[L](http://s/q?x)",
            id="abs-query-relative",
        ),
        pytest.param(
            '<p><a href="#x">L</a></p>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            "[L](#x)",
            id="base-url-skips-fragment",
        ),
        pytest.param(
            '<p><img src="#x">y</p>',
            Markdown(links=Markdown.Links(base_url="http://s/")),
            "![](#x)y",
            id="image-base-url-skips-fragment",
        ),
        pytest.param(
            '<p><a href="http://x.com">http://y.com</a></p>',
            Markdown(),
            "[http://y.com](http://x.com)",
            id="autolink-same-length-no-match",
        ),
    ],
)
def test_href_resolution(html: str, opts: Markdown, expected: str) -> None:
    assert _configured_markdown(html, opts) == expected


def test_reference_links_grow_past_initial_capacity() -> None:
    html = f"""<p>{"".join(f'<a href="/{i}">L{i}</a>' for i in range(10))}</p>"""
    out = _configured_markdown(html, Markdown(links=Markdown.Links(style="reference")))
    assert "[10]: /9" in out


@pytest.mark.parametrize(
    ("opts", "expected"),
    [
        pytest.param(
            Markdown(tables=Markdown.Tables(pad=True)),
            "| H   | x   |\n| --- | --- |\n| a   | b   |",
            id="pad-th-and-comment",
        ),
        pytest.param(Markdown(tables=Markdown.Tables(mode="strip")), "H x\n\na b", id="strip-th-and-comment"),
    ],
)
def test_table_cells_with_th_and_comment(opts: Markdown, expected: str) -> None:
    html = "<table><tr><!--c--><template></template><th>H</th><td>x</td></tr><tr><td>a</td><td>b</td></tr></table>"
    assert _configured_markdown(html, opts) == expected


@pytest.mark.parametrize(
    ("source", "language", "content"),
    [
        pytest.param(
            '<pre><code class="highlight language-python">one</code></pre>', "python", "one", id="second-class"
        ),
        pytest.param('<pre><code class=" language-python">one</code></pre>', "python", "one", id="leading-space"),
        pytest.param(
            '<pre><code class="highlight&#9;&#10;&#12;&#13;language-python other">one</code></pre>',
            "python",
            "one",
            id="ascii-whitespace",
        ),
        pytest.param(
            '<pre><code class="language- language-python">one</code></pre>', "python", "one", id="empty-token"
        ),
        pytest.param(
            '<pre><code class="language-python language-ruby">one</code></pre>', "python", "one", id="first-language"
        ),
        pytest.param(
            '<pre><code class="highlight\u00a0language-python">one</code></pre>',
            "fallback",
            "one",
            id="nbsp-is-not-separator",
        ),
        pytest.param('<pre><code class="LANGUAGE-python">one</code></pre>', "fallback", "one", id="case-sensitive"),
        pytest.param('<pre class="language-ruby">one</pre>', "ruby", "one", id="pre-language"),
        pytest.param('<pre class="language-ruby"><code>one</code></pre>', "ruby", "one", id="inherit-pre"),
        pytest.param(
            '<pre class="language-ruby"><code class="language-python">one</code></pre>', "python", "one", id="code-wins"
        ),
        pytest.param('<pre> <code class="language-python">one</code> </pre>', "python", " one ", id="space-siblings"),
        pytest.param('<pre><code class="language-python">one</code> </pre>', "python", "one ", id="trailing-space"),
        pytest.param(
            '<pre>\n\n<code class="language-python">one</code>\n\n</pre>', "python", "\none\n", id="newline-siblings"
        ),
        pytest.param('<pre><code class="language-python">one</code>two</pre>', "fallback", "onetwo", id="text-sibling"),
        pytest.param(
            '<pre><code class="language-python">one</code><code>two</code></pre>',
            "fallback",
            "onetwo",
            id="two-code-elements",
        ),
        pytest.param(
            '<pre><!--comment--><code class="language-python">one</code></pre>', "fallback", "one", id="comment-sibling"
        ),
        pytest.param("<pre><svg>one</svg></pre>", "fallback", "one", id="foreign-element"),
        pytest.param('<pre><code class="language-p`q">one</code></pre>', "fallback", "one", id="backtick-in-code"),
        pytest.param('<pre class="language-p`q">one</pre>', "fallback", "one", id="backtick-in-pre"),
        pytest.param('<pre class="language-``">one</pre>', "fallback", "one", id="backtick-only"),
        pytest.param(
            '<pre><code class="language-p`q language-python">one</code></pre>', "python", "one", id="backtick-skipped"
        ),
        pytest.param(
            '<pre class="language-ruby"><code class="language-p`q">one</code></pre>', "ruby", "one", id="backtick-pre"
        ),
    ],
)
def test_code_language(source: str, language: str, content: str) -> None:
    assert (
        parse(source).to_markdown(Markdown(code=Markdown.Code(language="fallback"))) == f"```{language}\n{content}\n```"
    )


@pytest.mark.parametrize(
    ("language", "fallback", "expected"),
    [
        pytest.param("|x", "", "", id="leading-pipe"),
        pytest.param("c|cpp", "", "", id="embedded-pipe"),
        pytest.param("", "a|b", "", id="fallback"),
        pytest.param("a\u00e9", "", "", id="non-ascii"),
        pytest.param("C++_2.0-#", "", "C++_2.0-#", id="language-punctuation"),
    ],
)
def test_code_language_keeps_fence_out_of_tables(language: str, fallback: str, expected: str) -> None:
    page = parse(f'<pre><code class="language-{language}">-|-\n&lt;b&gt;</code></pre>')
    markdown = page.to_markdown(Markdown(code=Markdown.Code(language=fallback)))
    assert markdown == f"```{expected}\n-|-\n<b>\n```"
    assert MarkdownIt("gfm-like", {"linkify": False}).render(markdown).startswith("<pre><code")


def test_code_language_fallback_with_backtick_names_no_language() -> None:
    assert parse("<pre>one</pre>").to_markdown(Markdown(code=Markdown.Code(language="x`y"))) == "```\none\n```"


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<pre class="language-p`q">&lt;b&gt;one&lt;/b&gt;</pre>', id="pre"),
        pytest.param('<pre><code class="language-p`q">&lt;b&gt;one&lt;/b&gt;</code></pre>', id="code"),
        pytest.param('<pre style="white-space:pre-wrap" class="language-p`q">&lt;b&gt;one&lt;/b&gt;</pre>', id="style"),
        pytest.param('<ul><li><pre class="language-p`q">&lt;b&gt;one&lt;/b&gt;</pre></li></ul>', id="list-item"),
        pytest.param('<blockquote><pre class="language-p`q">&lt;b&gt;one&lt;/b&gt;</pre></blockquote>', id="quote"),
    ],
)
def test_code_language_backtick_keeps_fence(source: str) -> None:
    rendered: Final[Document] = parse(MarkdownIt("commonmark").render(parse(source).to_markdown()))
    assert [(node.tag, node.text) for node in rendered.select("b, code")] == [("code", "<b>one</b>\n")]


_LINK_CODE_HOSTS: Final[tuple[str, ...]] = (
    "<p>{}</p>",
    "<ul><li>{}</li></ul>",
    "<ol start='7'><li>{}</li></ol>",
    "<blockquote><p>{}</p></blockquote>",
    "<ul><li><p>a</p><p>{}</p></li></ul>",
    "<h2>h</h2><p>{}</p>",
    "<h1>{}</h1>",
    "<p>{}</p><ul><li>y</li></ul>",
)
_LINK_CODE_LINKS: Final[tuple[str, ...]] = (
    "<a href='/u'>{}</a>",
    "<a href='/u' title='t'>{}</a>",
    "<b><a href='/u'>{}</a></b>",
    "<a href='/u'>{}</a><br>'",
    "<a href='/u'>{}</a>'",
)
_LINK_CODE_TEXTS: Final[tuple[str, ...]] = (
    "]: //pwn.example",
    "]:\n//pwn.example",
    " ]: //pwn.example ",
    "]: //pwn.example 't",
    "]: <//pwn.example>",
    "x]: //pwn.example",
    "`]: //pwn.example",
    "]:",
)
_LINK_CODE_OPTIONS: Final[tuple[Markdown, ...]] = (
    Markdown(),
    Markdown(wrapping=Markdown.Wrapping(width=12)),
    Markdown(headings=Markdown.Headings(style="setext")),
    Markdown(document=Markdown.Document(block_spacing="single")),
)


@pytest.mark.parametrize(
    ("host", "link", "text", "options"),
    [
        pytest.param(host, link, text, options, id=f"{host}-{link}-{text!r}-{index}")
        for host, link, text, (index, options) in product(
            _LINK_CODE_HOSTS, _LINK_CODE_LINKS, _LINK_CODE_TEXTS, enumerate(_LINK_CODE_OPTIONS)
        )
    ],
)
def test_link_code_ends_no_label(host: str, link: str, text: str, options: Markdown) -> None:
    # a reader reads a label to its first `]`, code span or not, so a `]:` in the link's code would make a definition
    markdown = parse(host.format(link.format(f"<code>{escape(text)}</code>"))).to_markdown(options)
    rendered = parse(MarkdownIt("commonmark", {"html": True}).render(markdown))
    assert [(anchor.attr("href"), anchor.text) for anchor in rendered.select("a")] == [("/u", text.replace("\n", " "))]


@pytest.mark.parametrize(
    ("html", "options"),
    [
        pytest.param("<p><a href='/u'><code>]: //pwn.example</code></a>\\(pwn)</p>", Markdown(), id="one-span"),
        pytest.param(
            "<p><a href='/u'><code>x]:</code><code>]: //pwn.example</code></a>\\(pwn)</p>", Markdown(), id="two-spans"
        ),
        pytest.param(
            "<p><a href='/u'><code>x]:</code><em>x<code>]: //pwn.example</code></em></a>\\(pwn)</p>",
            Markdown(),
            id="emphasis",
        ),
        pytest.param("<p><a href='/u'><code>]: //pwn.example</code></a>&#92;(pwn)</p>", Markdown(), id="reference"),
        pytest.param("<p><a href='/u'><code>]: //pwn.example</code></a>a\\(b)c</p>", Markdown(), id="inside-word"),
        pytest.param("<p><a href='/u'><code>]: //pwn.example</code>\\(pwn)</a></p>", Markdown(), id="in-link"),
        pytest.param(
            "<h1><a href='/u'><code>x]:</code><code>]: //pwn.example</code></a>\\(pwn)</h1>",
            Markdown(headings=Markdown.Headings(style="setext")),
            id="setext",
        ),
        pytest.param(
            "<p><c>x</c><a href='/u'><code>]: //pwn.example</code></a>\\(pwn)</p>",
            Markdown(converters={"c": _returns("\n")}),
            id="after-result",
        ),
    ],
)
def test_link_code_label_escaped_backslash_ends_no_definition(html: str, options: Markdown) -> None:
    # a `(` behind an escaped backslash pairs in a bare destination, so the line would define and the label is escaped
    markdown = parse(html).to_markdown(options)
    environment: dict[str, dict[str, str]] = {}
    MarkdownIt("commonmark").parse(markdown, environment)
    assert environment.get("references", {}) == {}


_RAW_PWN: Final[str] = "<code>\\]\\: \\/p</code>"
_OPEN_TITLE_CODE: Final[str] = "<code>]: /p 't</code><br>"


@pytest.mark.parametrize(
    ("html", "options", "expected"),
    [
        pytest.param("<p><a href='/u'><code>]: /p</code></a></p>", Markdown(), f"[{_RAW_PWN}](/u)", id="paragraph"),
        pytest.param(
            "<ul><li><a href='/u'><code>]: /p</code></a></li></ul><ul><li>y</li></ul>",
            Markdown(),
            f"- [{_RAW_PWN}](/u)\n* y",
            id="list-before-list",
        ),
        pytest.param(
            "<h1><a href='/u'><code>]: /p</code></a></h1>",
            Markdown(headings=Markdown.Headings(style="setext")),
            f"[{_RAW_PWN}](/u)\n=============",
            id="setext-heading",
        ),
        pytest.param("<p><a href='/u'><code>]:</code></a></p>", Markdown(), "[<code>\\]\\:</code>](/u)", id="bare"),
        pytest.param(
            "<p><a href='/u'><code>]: /p 't</code></a>'</p>",
            Markdown(),
            "[<code>\\]\\: \\/p \\'t</code>](/u)'",
            id="title-closed-after",
        ),
        pytest.param(
            "<p><a href='/u'><code>]: /p 't</code></a><br>u'</p>",
            Markdown(),
            "[<code>\\]\\: \\/p \\'t</code>](/u)  \nu'",
            id="title-closed-next-line",
        ),
        pytest.param(
            "<p><a href='/u'><code>]: /p</code><br><code>]: /q</code></a></p>",
            Markdown(),
            f"[{_RAW_PWN}  \n<code>\\]\\: \\/q</code>](/u)",
            id="label-past-raw-code",
        ),
        pytest.param(
            "<p><a href='/u'><code>]: /p 't</code><code>]: /q</code>'<br><code>]: /r</code></a></p>",
            Markdown(),
            "[<code>\\]\\: \\/p \\'t</code><code>\\]\\: \\/q</code>'  \n<code>\\]\\: \\/r</code>](/u)",
            id="label-past-code-settled-after-it",
        ),
        pytest.param(
            "<p><v>a</v></p><p><a href='/u'><code>]: /p 't</code><code>]: /q</code>'<br><code>]: /r</code></a></p>",
            Markdown(converters={"v": _returns("r")}),
            "r\n\n[<code>\\]\\: \\/p \\'t</code><code>\\]\\: \\/q</code>'  \n<code>\\]\\: \\/r</code>](/u)",
            id="label-past-code-settled-after-it-result-before",
        ),
        pytest.param(
            "<p><v>a</v></p><p><a href='/u'><code>]: /p 't</code> <code>]: /q</code>'<br><code>]: /r</code></a></p>",
            Markdown(converters={"v": _returns("r")}),
            "r\n\n[<code>\\]\\: \\/p \\'t</code> <code>\\]\\: \\/q</code>'  \n<code>\\]\\: \\/r</code>](/u)",
            id="label-ended-by-code-settled-before-it",
        ),
        pytest.param(
            "<p><a href='/u'><code>]: /p</code> <code>]: /q</code> <code>]: /r</code></a></p>",
            Markdown(),
            "[`]: /p` `]: /q` `]: /r`](/u)",
            id="label-ended-by-code-before-the-last",
        ),
        pytest.param(
            "<p><a href='/u'><code>x]:</code><em><code>]:\"pwn\"</code></em></a></p>",
            Markdown(),
            '[<code>x\\]\\:</code>*<code>\\]\\:\\"pwn\\"</code>*](/u)',
            id="label-ended-by-code-in-emphasis",
        ),
        pytest.param(
            "<p><a href='/u'><em><code>]: //pwn.example</code></em>a</a></p>",
            Markdown(),
            "[<em><code>\\]\\: \\/\\/pwn\\.example</code></em>a](/u)",
            id="emphasis-rewritten-past-code",
        ),
        pytest.param(
            "<p><a href='/u'><code>]</code><code>]: /q</code> <code>]: /r</code></a></p>",
            Markdown(),
            "[`]`<code>\\]\\: \\/q</code> `]: /r`](/u)",
            id="label-ended-before-raw-code",
        ),
        pytest.param(
            "<p><a href='/u'><code>]: /p 't</code><v>a</v></a></p>",
            Markdown(converters={"v": _returns("'")}),
            "[<code>\\]\\: \\/p \\'t</code>'](/u)",
            id="result-after",
        ),
        pytest.param(
            "<p><v>a</v></p><p><a href='/u'><code>]: /p</code> z</a></p>",
            Markdown(converters={"v": _returns("r")}),
            "r\n\n[`]: /p` z](/u)",
            id="result-before",
        ),
        pytest.param(
            "<p><v>a</v></p><p><a href='/u'><code>]: /p</code></a></p>",
            Markdown(converters={"v": _returns("r")}),
            f"r\n\n[{_RAW_PWN}](/u)",
            id="result-before-definition",
        ),
        pytest.param("<p>x <a href='/u'><code>]: /p</code></a></p>", Markdown(), "x [`]: /p`](/u)", id="mid-line"),
        pytest.param(
            "<p>x<br><a href='/u'><code>]: /p</code></a></p>", Markdown(), "x  \n[`]: /p`](/u)", id="after-break"
        ),
        pytest.param("<h1><a href='/u'><code>]: /p</code></a></h1>", Markdown(), "# [`]: /p`](/u)", id="atx-heading"),
        pytest.param(
            "<p>a</p><p><a href='/u'><code>]: /p</code></a></p>",
            Markdown(document=Markdown.Document(block_spacing="single")),
            "a\n[`]: /p`](/u)",
            id="paragraph-goes-on",
        ),
        pytest.param(
            "<p><a href='/u'><code>]: /p 't'</code> z</a></p>", Markdown(), "[`]: /p 't'` z](/u)", id="title-closed"
        ),
        pytest.param("<p><a href='/u'><code>]: /p 't</code></a></p>", Markdown(), "[`]: /p 't`](/u)", id="title-open"),
        pytest.param(
            "<p><a href='/u'><code>]: /p 't</code></a><br>u</p>",
            Markdown(),
            "[`]: /p 't`](/u)  \nu",
            id="title-open-past-line",
        ),
        pytest.param("<p><a href='/u'><code>]: /p</code> z</a></p>", Markdown(), "[`]: /p` z](/u)", id="text-after"),
        pytest.param(
            "<p><a href='/u'><img src='/i' alt='i'><code>]: /p</code></a></p>",
            Markdown(),
            "[![i](/i)`]: /p`](/u)",
            id="bracket-before",
        ),
        pytest.param("<p><a href='/u'><code>\\]: /p</code></a></p>", Markdown(), "[`\\]: /p`](/u)", id="escaped"),
        pytest.param("<p><a href='/u'><code>[b]: /p</code></a></p>", Markdown(), "[`[b]: /p`](/u)", id="opener"),
        pytest.param(
            "<p><a href='/u'><code>]: &lt;/p</code></a></p>", Markdown(), "[`]: </p`](/u)", id="angle-unclosed"
        ),
        pytest.param(
            "<p><a href='/u'><code>]: &lt;/p&gt;</code></a></p>", Markdown(), "[`]: </p>`](/u)", id="angle-joined"
        ),
    ],
)
def test_link_code_label_output(html: str, options: Markdown, expected: str) -> None:
    assert parse(html).to_markdown(options) == expected


_SINGLE: Final[Markdown] = Markdown(document=Markdown.Document(block_spacing="single"))
_LINK_CODE: Final[str] = "<a href='/u'><code>{}</code></a>"
_BACKSLASHES: Final[str] = "\\" * 1100


def _single_after(result: str) -> Markdown:
    return Markdown(converters={"v": _returns(result)}, document=Markdown.Document(block_spacing="single"))


@pytest.mark.parametrize(
    ("html", "code", "options"),
    [
        pytest.param(f"<p>{_LINK_CODE}</p>", " ]: /p", Markdown(), id="space-before"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /p ", Markdown(), id="space-after"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /p`", Markdown(), id="backtick-after"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]:\t/p", Markdown(), id="tab"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]:  ", Markdown(), id="spaces-only"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: <a\\>b>", Markdown(), id="angle-escape"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: <a>b", Markdown(), id="angle-then-text"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: <a> 't", Markdown(), id="angle-title-open"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: <a> 't'", Markdown(), id="angle-title-closed"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: <a", Markdown(), id="angle-open"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: <a <b", Markdown(), id="angle-in-angle"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /p x", Markdown(), id="word-after"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /p (t", Markdown(), id="paren-title-open"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /p (t(", Markdown(), id="paren-in-paren-title"),
        pytest.param(f"<p>{_LINK_CODE})</p>", "]: /p (t", Markdown(), id="paren-title-closed-after"),
        pytest.param(f"<p>{_LINK_CODE}</p>", ']: /p "t\\"', Markdown(), id="title-escape"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /p 't\\", Markdown(), id="title-backslash"),
        pytest.param(f"<p>{_LINK_CODE}' x</p>", "]: /p 't", Markdown(), id="title-then-word"),
        pytest.param(f"<p>{_LINK_CODE}'  </p>", "]: /p 't", Markdown(), id="title-then-space"),
        pytest.param(f"<p>{_LINK_CODE}<br>u<br>v'</p>", "]: /p 't", Markdown(), id="title-over-lines"),
        pytest.param(
            f"<p>{_LINK_CODE}<br>{'u ' * 600}'</p>",
            "]: /p 't",
            Markdown(wrapping=Markdown.Wrapping(width=40)),
            id="title-past-reach",
        ),
        pytest.param(f"<p>{_LINK_CODE}<br>u</p>", "]: /p", Markdown(), id="line-ends"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /a\\ b", Markdown(), id="destination-escape"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /a(b", Markdown(), id="destination-paren-open"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /a(b)", Markdown(), id="destination-parens"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /a)", Markdown(), id="destination-paren-close"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: \x7f", Markdown(), id="destination-delete"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "a\\]: /p", Markdown(), id="escaped-in-code"),
        pytest.param(f"<p>{_LINK_CODE}<code>x</code></p>", "]: /p", Markdown(), id="code-after"),
        pytest.param(f"<p>{_LINK_CODE}<br><code>x</code></p>", "]: /p", Markdown(), id="code-next-line"),
        pytest.param(f"<ul><li>{_LINK_CODE}</li></ul><pre>x</pre>", "]: /p", Markdown(), id="fence-after-item"),
        pytest.param(
            f"<ul><li>{_LINK_CODE}</li></ul><table><tr><td>c</td></tr></table>", "]: /p", Markdown(), id="table-after"
        ),
        pytest.param(
            f"<p>{_LINK_CODE}</p>", "]: /p", Markdown(links=Markdown.Links(style="reference")), id="reference-style"
        ),
        pytest.param(
            f"<p><v>{_LINK_CODE}</v></p>",
            "]: /p",
            Markdown(converters={"v": lambda _element, text: text}),
            id="converted",
        ),
        pytest.param("<p><a href='/u'>a [b <code>{}</code></a></p>", "]: /p", Markdown(), id="bracket-text"),
        pytest.param("<p><a href='/u'>a\\[ <code>{}</code></a></p>", "]: /p", Markdown(), id="escaped-bracket-text"),
        pytest.param(f"<p><a href='/u'>{'x' * 1100}<code>{{}}</code></a></p>", "]: /p", Markdown(), id="past-reach"),
        pytest.param(
            f"<p><a href='/u'>a]{'x' * 1100}<code>{{}}</code></a></p>", "]: /p", Markdown(), id="bracket-past-reach"
        ),
        pytest.param(
            f"<p><a href='/u'>{_BACKSLASHES}[<code>{{}}</code></a></p>",
            "]: /p",
            Markdown(),
            id="backslashes-past-reach",
        ),
        pytest.param(f"<blockquote><p>a</p><p>{_LINK_CODE}</p></blockquote>", "]: /p", _SINGLE, id="quoted-goes-on"),
        pytest.param(f"<p>a</p><blockquote><p>{_LINK_CODE}</p></blockquote>", "]: /p", _SINGLE, id="quote-opens"),
        pytest.param(
            f"<pre>code</pre><p>{_LINK_CODE}</p>",
            "]: /p",
            Markdown(document=Markdown.Document(block_spacing="single"), code=Markdown.Code(block_style="indented")),
            id="after-indented-code",
        ),
        pytest.param(f"<ol><li>a</li></ol><p>{_LINK_CODE}</p>", "]: /p", _SINGLE, id="after-ordered-item"),
        pytest.param(f"<ol><li></li></ol><p>{_LINK_CODE}</p>", "]: /p", _SINGLE, id="after-empty-item"),
        pytest.param(f"<h2>h</h2><p>{_LINK_CODE}</p>", "]: /p", _SINGLE, id="after-heading"),
        pytest.param(f"<hr><p>{_LINK_CODE}</p>", "]: /p", _SINGLE, id="after-rule"),
        pytest.param(f"<pre>x</pre><p>{_LINK_CODE}</p>", "]: /p", _SINGLE, id="after-fence"),
        pytest.param(
            f"<h1>h</h1><p>{_LINK_CODE}</p>",
            "]: /p",
            Markdown(document=Markdown.Document(block_spacing="single"), headings=Markdown.Headings(style="setext")),
            id="after-setext",
        ),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("***"), id="after-stars"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("___"), id="after-underscores"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("~~~"), id="after-tildes"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("``"), id="after-backticks"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("-x"), id="after-dash-text"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("1."), id="after-bare-marker"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("12x"), id="after-digits"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("12"), id="after-number"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("* a"), id="after-star-item"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("1) a"), id="after-paren-item"),
        pytest.param(f"<p><v>a</v></p><p>{_LINK_CODE}</p>", "]: /p", _single_after("+"), id="after-plus-item"),
        pytest.param(f"<p>{_LINK_CODE}<em>x<br>y</em></p>", "]: /p", Markdown(), id="emphasis-across-break"),
        pytest.param(f"<p><em>{_LINK_CODE}</em></p>", "]: /p", Markdown(), id="in-emphasis"),
        pytest.param(f"<p>{_LINK_CODE}</p><blockquote><p>q</p></blockquote>", "]: /p", Markdown(), id="quote-after"),
        pytest.param(
            f"<p>{_LINK_CODE}'</p><blockquote><p>q</p></blockquote>", "]: /p 't", Markdown(), id="title-before-quote"
        ),
        pytest.param(
            f"<p>{_LINK_CODE}</p><blockquote><p>q&gt;</p></blockquote>", "]: <a", Markdown(), id="angle-before-quote"
        ),
        pytest.param(
            f"<p><v>a</v>{_LINK_CODE}</p>", "]: /p", Markdown(converters={"v": _returns("x")}), id="after-result"
        ),
        pytest.param(
            "<p><a href='/u'><v><code>{}</code></v> z</a></p>",
            "]: /p",
            Markdown(converters={"v": lambda _element, text: text}),
            id="converted-in-link",
        ),
        pytest.param(
            f"<blockquote><blockquote><p>a</p></blockquote><p>{_LINK_CODE}</p></blockquote>",
            "]: /p",
            _SINGLE,
            id="after-deeper-quote",
        ),
        pytest.param(f"<table><tr><td>{_LINK_CODE}</td></tr></table>", "]: /p", Markdown(), id="cell"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]x", Markdown(), id="bracket-no-colon"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]:)", Markdown(), id="paren-destination"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: <a\\>", Markdown(), id="angle-escape-open"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: <a>\t't", Markdown(), id="angle-tab"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /p\t't", Markdown(), id="destination-tab"),
        pytest.param(f"<p>{_LINK_CODE}</p>", "]: /a\\b", Markdown(), id="destination-escaped-letter"),
        pytest.param(f"<p>{_LINK_CODE} <code>'\tx</code></p>", "]: /p 't", Markdown(), id="title-then-tab"),
        pytest.param("<p><a href='/u'><em>e <code>{}</code></em></a></p>", "]: /p", Markdown(), id="emphasis"),
        pytest.param("<p><a href='/u'>\\[ <code>{}</code></a></p>", "]: /p", Markdown(), id="escaped-bracket-first"),
    ],
)
def test_link_code_keeps_link(html: str, code: str, options: Markdown) -> None:
    rendered = parse(
        MarkdownIt("commonmark", {"html": True}).render(parse(html.format(escape(code))).to_markdown(options))
    )
    assert [(anchor.attr("href"), anchor.select("code")[0].text) for anchor in rendered.select("a")] == [("/u", code)]


@pytest.mark.parametrize(
    ("markup", "options"),
    [
        pytest.param(lambda n: f"<p><a href='/u'>{'<code>]: /p</code> ' * n}</a></p>", Markdown(), id="spaced"),
        pytest.param(
            lambda n: f"<p><a href='/u'>{'<code>]: /p</code> ' * n}</a></p>",
            Markdown(wrapping=Markdown.Wrapping(width=20)),
            id="wrapped",
        ),
        pytest.param(lambda n: f"<p><a href='/u'>{'<code>]: /p</code><br>' * n}</a></p>", Markdown(), id="broken"),
        pytest.param(lambda n: f"<p><a href='/u'>{_OPEN_TITLE_CODE * n}</a></p>", Markdown(), id="titles-open"),
        pytest.param(
            lambda n: f"<p>{'x ' * n}</p><p><a href='/u'>{'<code>]: /p</code><br>' * n}</a></p>",
            Markdown(document=Markdown.Document(block_spacing="single")),
            id="after-long-line",
        ),
        pytest.param(lambda n: "<p><a href='/u'><code>]: /p</code></a></p>" * n, Markdown(), id="paragraphs"),
    ],
)
def test_link_code_label_steps_grow_linearly(
    markup: Callable[[int], str], options: Markdown, work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda n: partial(parse(markup(n)).to_markdown, options), (500, 2000))


@pytest.mark.parametrize(
    ("html", "converters", "document", "expected"),
    [
        pytest.param(
            "<ul><li><h2>a</h2><p>{}</p></li></ul>",
            {"h2": lambda _element, text: f"`{text}"},
            Markdown.Document(),
            "- `a\n  {}",
            id="tight-item-paragraph",
        ),
        pytest.param(
            "<ul><li><h2>a</h2>{} l</li></ul>",
            {"h2": lambda _element, text: f"`{text}"},
            Markdown.Document(),
            "- `a\n  {} l",
            id="tight-item-text",
        ),
        pytest.param(
            "<ul><li><h2>a</h2><div>{}</div></li></ul>",
            {"h2": lambda _element, text: f"`{text}", "div": lambda _element, text: text},
            Markdown.Document(),
            "- `a\n  {}",
            id="tight-item-converted-block",
        ),
        pytest.param(
            "<ul><li><pre>a</pre>{} l</li></ul>",
            {"pre": lambda _element, text: f"<x>{text}`"},
            Markdown.Document(),
            "- \n  <x><pre><code>a</code></pre>`\n  {} l",
            id="tight-item-pre",
        ),
        pytest.param(
            "<h2>a</h2><p>{}</p>",
            {"h2": lambda _element, text: f"`{text}"},
            Markdown.Document(block_spacing="single"),
            "`a\n{}",
            id="single-spacing",
        ),
    ],
)
def test_converter_backtick_left_open_before_a_block_on_the_next_line_keeps_its_spans_raw(
    html: str, converters: Mapping[str, Converter], document: Markdown.Document, expected: str
) -> None:
    # with only a line ending before the next block, the paragraph the result left going takes that block's line in,
    # and a code span there would pair its opening backtick with the one the result left open
    code = "<code>&lt;img src=x onerror=alert(1)&gt;</code>"
    markdown = parse(html.format(code)).to_markdown(Markdown(converters=converters, document=document))
    assert markdown == expected.format("<code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code>")
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("before", "expected"),
    [
        pytest.param("<pre>a</pre>", "```\na\n```\n\n{}", id="code-block"),
        pytest.param("<pre>~~~\n````</pre>", "`````\n~~~\n````\n`````\n\n{}", id="code-block-of-fence-runs"),
        pytest.param("<pre>a</pre><p>b</p>", "```\na\n```\n\nb`\n\n{}", id="code-block-then-paragraph"),
        pytest.param("<pre>a</pre><ul><li>b</li></ul>", "```\na\n```\n\n- b\n\n{}", id="code-block-then-list"),
    ],
)
def test_converter_backtick_after_a_span_past_a_writer_code_block_rewrites_it(before: str, expected: str) -> None:
    # the line a result goes on is read for a fence-opening run, and the code block's fence lines are not that line
    converters = {"p": lambda _element, text: f"{text}`"}
    html = f"{before}<p><code>&lt;img src=x onerror=alert(1)&gt;</code></p>"
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected.format("<code>&#60;img&#32;src&#61;x&#32;onerror&#61;alert&#40;1&#41;&#62;</code>`")
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param("<p>{0}</p>", "`a\n```", "- `a\n  ```\n  {0}", id="backtick-fence"),
        pytest.param("<p>{0}</p>", "`a\n~~~", "- `a\n  ~~~\n  {0}", id="tilde-fence"),
        pytest.param("<p><u>u</u> {0}</p>", "`a\n```", "- `a\n  ```\n  `x {0}", id="after-a-backtick-in-the-fence"),
        pytest.param("<p>{0} {0}</p>", "`a\n```", "- `a\n  ```\n  {0} {0}", id="two-on-a-line"),
        pytest.param("<p>{0}<br>{0}</p>", "`a\n```", "- `a\n  ```\n  {0}  \n  {0}", id="across-a-hard-break"),
    ],
)
def test_converter_fence_left_open_holds_the_next_spans_as_written(html: str, result: str, expected: str) -> None:
    # in the fence the span is text, which the backtick run the result left open before the fence does not reach, so it
    # reads as it was written rather than as the tags of a code element
    converters = {"h2": lambda _element, _text: result, "u": lambda _element, _text: "`x"}
    code = "<code>&lt;img src=x onerror=alert(1)&gt;</code> l"
    markdown = parse(f"<ul><li><h2>a</h2>{html.format(code)}</li></ul>").to_markdown(Markdown(converters=converters))
    assert markdown == expected.format("`<img src=x onerror=alert(1)>` l")
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "result", "expected"),
    [
        pytest.param(
            "<ul><li><h2>a</h2><p>{}</p></li></ul>",
            "`a\n```\nb\n```",
            "- `a\n  ```\n  b\n  ```\n  {}",
            id="closed-fence",
        ),
        pytest.param(
            "<ul><li><h2>a</h2></li></ul><p><u>u</u> {}</p>", "`a\n```", "- `a\n  ```\n`x {}", id="line-past-the-item"
        ),
        pytest.param(
            "<ul><li><h2>a</h2><p>{}</p></li></ul>", "`a\n```|\n-|-", "- `a\n  ```|\n  -|-\n  {}", id="table-or-fence"
        ),
        pytest.param(
            "<ul><li><h2>a</h2><table><tr><th>h</th></tr><tr><td>{}</td></tr></table></li></ul>",
            "`a\n```",
            "- `a\n  ```\n  | h |\n  | --- |\n  | {} |",
            id="table-cell",
        ),
        pytest.param(
            "<blockquote><h2>a</h2></blockquote><p><u>u</u> {}</p>",
            "`a\n```",
            "> `a\n> ```\n`x {}",
            id="line-past-the-quote",
        ),
        pytest.param(
            "<blockquote><p><i>i</i> {}</p></blockquote>",
            "`a\n```\n\t",
            "> `a\n> ```\n> \t {}",
            id="tab-across-the-quote-marker",
        ),
    ],
)
def test_converter_fence_no_longer_holding_the_line_keeps_the_next_spans_raw(
    html: str, result: str, expected: str
) -> None:
    # past the fence's end or its container a backtick run left open before the span would pair with it, where readers
    # part ways on whether the fence is open, after a table's delimiter row or at a tab across a quote marker, one of
    # them may pair it too, and a cell is written apart from the reading
    converters = {
        "h2": lambda _element, _text: result,
        "i": lambda _element, _text: result,
        "u": lambda _element, _text: "`x",
    }
    document = Markdown.Document(block_spacing="single")
    code = "<code>&lt;img src=x onerror=alert(1)&gt;</code> l"
    markdown = parse(html.format(code)).to_markdown(Markdown(converters=converters, document=document))
    assert markdown == expected.format("<code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code> l")
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<section><p>{}</p></section>",
            {"section": lambda _element, text: f"<div>\n{text}"},
            "<div>\n&#60;img src=x onerror=alert(1)> a &#38;lt; b",
            id="block-tag",
        ),
        pytest.param(
            "<section><p>{}</p></section>",
            {"section": lambda _element, text: f"<s>\n{text}"},
            "<s>\n&#60;img src=x onerror=alert(1)> a &#38;lt; b",
            id="complete-tag",
        ),
        pytest.param(
            "<section><p>{}</p></section>",
            {"section": lambda _element, text: f"<details>\n{text}"},
            "<details>\n&#60;img src=x onerror=alert(1)> a &#38;lt; b",
            id="details",
        ),
        pytest.param(
            "<h2>{}</h2>",
            {"h2": lambda _element, text: f"<!-->{text}"},
            "<!-->&#60;img src=x onerror=alert(1)> a &#38;lt; b",
            id="comment-ended-on-its-line",
        ),
        pytest.param(
            "<section><p>{}</p></section>",
            {"section": lambda _element, text: f"<?{text}"},
            "<?&#60;img src=x onerror=alert(1)&#62; a &#38;lt; b\n?>",
            id="processing-instruction",
        ),
        pytest.param(
            "<section><p>{}</p></section>",
            {"section": lambda _element, text: f"<pre>\n{text}"},
            "<pre>\n&#60;img src=x onerror=alert(1)> a &#38;lt; b\n</pre>",
            id="pre",
        ),
        pytest.param(
            "<section><p>a --&gt; {}</p></section>",
            {"section": lambda _element, text: f"<!--\n{text}"},
            "<!--\na --&#62; &#60;img src=x onerror=alert(1)&#62; a &#38;lt; b\n-->",
            id="comment-the-text-cannot-end",
        ),
        pytest.param(
            "<section><p><code>&lt;img src=x onerror=alert(1)&gt;</code></p></section>",
            {"section": lambda _element, text: f"<div>\n{text}"},
            "<div>\n`&#60;img src=x onerror=alert(1)>`",
            id="code-span",
        ),
        pytest.param(
            "<ul><li><section><p>{}</p></section></li></ul>",
            {"section": lambda _element, text: f"<div>\n{text}"},
            "- <div>\n  &#60;img src=x onerror=alert(1)> a &#38;lt; b",
            id="list-item",
        ),
        pytest.param(
            "<p><span>{}</span></p>",
            {"span": lambda _element, text: f"x\n<div>\n{text}"},
            "x\n<div>\n&#60;img src=x onerror=alert(1)> a &#38;lt; b",
            id="inline-converter-line",
        ),
        pytest.param(
            "<section><p><b>x</b> {}</p></section>",
            {"section": lambda _element, text: f"<div>\n{text}", "b": lambda _element, text: f"<b>{text}</b>"},
            "<div>\n<b>x</b> &#60;img src=x onerror=alert(1)> a &#38;lt; b",
            id="nested-converter-keeps-its-tag",
        ),
        pytest.param(
            "<section><p>{0}<br>{0}</p></section>",
            {"section": lambda _element, text: f"<div>\n{text}"},
            "<div>\n&#60;img src=x onerror=alert(1)> a &#38;lt; b  \n&#60;img src=x onerror=alert(1)> a &#38;lt; b",
            id="second-line",
        ),
        pytest.param(
            "<section><p>{}</p></section>",
            {"section": lambda _element, text: f"<div>\n\\{text}"},
            "<div>\n\\&#60;img src=x onerror=alert(1)> a &#38;lt; b",
            id="converter-backslash-escapes-nothing",
        ),
        pytest.param(
            "<section><p>a</p><p>&lt;/script&gt;{}</p></section>",
            {"section": lambda _element, text: f"x <script>{text}</script>"},
            "x <script>a\n\n&#60;/script&#62;&#60;img src=x onerror=alert(1)&#62; a &#38;lt; b</script>",
            id="raw-text-past-a-blank-line",
        ),
    ],
)
def test_converter_html_block_around_the_text_writes_its_lt_as_a_reference(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # a reader passes the lines an HTML block holds on as raw HTML, where a backslash escapes nothing
    text = "&lt;img src=x onerror=alert(1)&gt; a &amp;lt; b"
    markdown = parse(html.format(text, text)).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("converters", "expected"),
    [
        pytest.param(
            {"section": lambda _element, text: f"<div>\n\n{text}\n\n</div>"},
            "<div>\n\n\\<img src=x onerror=alert(1)>\n\n</div>",
            id="blank-line-ends-the-block",
        ),
        pytest.param(
            {"section": lambda _element, text: f"    <div>\n{text}"},
            "    <div>\n\\<img src=x onerror=alert(1)>",
            id="indented-code",
        ),
        pytest.param(
            {"section": lambda _element, text: f"<div>\nx\n\n{text}"},
            "<div>\nx\n\n\\<img src=x onerror=alert(1)>",
            id="after-the-block",
        ),
    ],
)
def test_converter_text_outside_an_html_block_keeps_its_escapes(
    converters: dict[str, Converter], expected: str
) -> None:
    # past a blank line a reader parses Markdown again, so the escape applies there
    html = "<section><p>&lt;img src=x onerror=alert(1)&gt;</p></section>"
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "lead", "expected"),
    [
        pytest.param(
            "<blockquote><p>{}</p></blockquote>",
            "\t<pre>",
            "> \t<pre>&#60;img src=x onerror=f>\n> </pre>",
            id="tab-in-a-quote",
        ),
        pytest.param(
            "<ul><li>{}</li></ul>", "\t<pre>", "- \t<pre>&#60;img src=x onerror=f>\n    </pre>", id="tab-in-an-item"
        ),
        pytest.param("<p>{}</p>", "> <div>", "> <div>&#60;img src=x onerror=f>", id="own-quote"),
        pytest.param("<p>{}</p>", "> > <div>", "> > <div>&#60;img src=x onerror=f>", id="own-quotes"),
        pytest.param("<p>{}</p>", "- <pre>", "- <pre>&#60;img src=x onerror=f>\n</pre>", id="own-item"),
        pytest.param("<p>{}</p>", "1. <details>", "1. <details>&#60;img src=x onerror=f>", id="own-ordered-item"),
        pytest.param("<p>{}</p>", "-\t<div>", "-\t<div>&#60;img src=x onerror=f>", id="own-item-and-tab"),
        pytest.param("<p>{}</p>", "\t<div>", "\t<div>\\<img src=x onerror=f>", id="tab-at-the-top-is-code"),
        pytest.param("<p>{}</p>", "-     <div>", "-     <div>\\<img src=x onerror=f>", id="code-in-own-item"),
        pytest.param("<p>{}</p>", "    > <div>", "    > <div>\\<img src=x onerror=f>", id="indented-marker-is-code"),
    ],
)
def test_converter_html_block_past_a_tab_or_its_own_markers_writes_its_lt_as_a_reference(
    html: str, lead: str, expected: str
) -> None:
    # a reader looks for a block start past the container markers a line opens with, counting a tab to its tab stop
    converters: dict[str, Converter] = {"b": lambda _element, text: f"{lead}{text}"}
    markdown = parse(html.format("<b>&lt;img src=x onerror=f&gt;</b>")).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<ul><li><b>{}</b></li></ul>",
            {"b": lambda _element, text: f"   a\n  \t<div>{text}"},
            "-    a\n       \t<div>&#60;img src=x onerror=f>",
            id="widened-by-the-result",
        ),
        pytest.param(
            "<ul><li><i>y</i><b>{}</b></li></ul>",
            {"i": lambda _element, _text: "  ", "b": lambda _element, text: f"a\n\t<div>{text}"},
            "-   a\n    \t<div>\\<img src=x onerror=f>",
            id="widened-by-an-earlier-result-to-code",
        ),
        pytest.param(
            "<ul><li><b>{}</b></li></ul>",
            {"b": lambda _element, text: f"     a\n<div>\n{text}"},
            "-      a\n  <div>\n  &#60;img src=x onerror=f>",
            id="code-after-the-marker-widens-nothing",
        ),
    ],
)
def test_converter_html_block_in_a_widened_item_reads_the_item_column(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # whitespace a result puts after the marker moves the column the item's later lines are read from
    markdown = parse(html.format("&lt;img src=x onerror=f&gt;")).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("lead", "expected"),
    [
        pytest.param("> <div>\n<!--\n\n-->", "> <div>\n<!--\n\n-->&#60;img src=x onerror=f>", id="quote-left"),
        pytest.param("- <div>\n<!--\n\n-->", "- <div>\n<!--\n\n-->&#60;img src=x onerror=f>", id="item-left"),
        pytest.param(
            "> > <div>\n> <!--\n>\n> -->",
            "> > <div>\n> <!--\n>\n> -->&#60;img src=x onerror=f>",
            id="inner-quote-left",
        ),
        pytest.param("- <pre>\n\n", "- <pre>\n\n\\<img src=x onerror=f>\n</pre>", id="item-left-past-a-blank-line"),
        pytest.param("-  <pre>\n  ", "-  <pre>\n  \\<img src=x onerror=f>\n</pre>", id="item-left-short-of-content"),
        pytest.param("- > <pre>\n > ", "- > <pre>\n > \\<img src=x onerror=f>\n</pre>", id="quote-in-an-item-left"),
        pytest.param("- <pre>\n\n  ", "- <pre>\n\n  &#60;img src=x onerror=f>\n</pre>", id="item-over-a-blank-line"),
        pytest.param("-\t<pre>\n    ", "-\t<pre>\n    &#60;img src=x onerror=f>\n</pre>", id="item-past-a-tab"),
        pytest.param("-\t<pre>\n\t", "-\t<pre>\n\t&#60;img src=x onerror=f>\n</pre>", id="item-reached-by-a-tab"),
        pytest.param(">\t<pre>\n>\t", ">\t<pre>\n>\t&#60;img src=x onerror=f>\n</pre>", id="quote-and-tab"),
        pytest.param("><div>\n>", "><div>\n>&#60;img src=x onerror=f>", id="quote-without-space"),
        pytest.param("> <pre>\n\n", "> <pre>\n\n\\<img src=x onerror=f>\n</pre>", id="quote-left-at-a-blank-line"),
        pytest.param("> <div>\n    > ", "> <div>\n    > &#60;img src=x onerror=f>", id="quote-past-indentation"),
    ],
)
def test_converter_html_block_ends_with_the_containers_it_opened_in(lead: str, expected: str) -> None:
    # a reader goes on with an HTML block only in a line that goes on in its block quotes and list items
    html = "<p>&lt;img src=x onerror=f&gt;</p>"
    markdown = parse(html).to_markdown(Markdown(converters={"p": lambda _element, text: f"{lead}{text}"}))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("lead", "expected"),
    [
        pytest.param("<pre>", "<pre>&#60;img src=x onerror=f>\n</pre>", id="1-raw-text"),
        pytest.param("<script>", "<script>&#60;img src=x onerror=f&#62;\n</script>", id="1-script"),
        pytest.param("<!--", "<!--&#60;img src=x onerror=f&#62;\n-->", id="2-comment"),
        pytest.param("<?", "<?&#60;img src=x onerror=f&#62;\n?>", id="3-processing-instruction"),
        pytest.param("<!X", "<!X&#60;img src=x onerror=f&#62;\n>", id="4-declaration"),
        pytest.param("<![CDATA[", "<![CDATA[&#60;img src=x onerror=f&#62;\n]]>", id="5-cdata"),
        pytest.param("<div>", "<div>&#60;img src=x onerror=f>", id="6-block-tag"),
        pytest.param("</div>", "</div>&#60;img src=x onerror=f>", id="6-block-end-tag"),
        pytest.param("<span>\n", "<span>\n&#60;img src=x onerror=f>", id="7-tag-alone"),
        pytest.param("<x-y>\n", "<x-y>\n&#60;img src=x onerror=f>", id="7-custom-tag-alone"),
    ],
)
def test_converter_html_block_after_an_earlier_block_writes_its_lt_as_a_reference(lead: str, expected: str) -> None:
    # the result starts a line of its own after the heading, where any start condition may open an HTML block
    html = "<h1>x</h1><p>&lt;img src=x onerror=f&gt;</p>"
    markdown = parse(html).to_markdown(Markdown(converters={"p": lambda _element, text: f"{lead}{text}"}))
    assert markdown == f"# x\n\n{expected}"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("before", "expected"),
    [
        pytest.param("<h2>x</h2>{}", "## x\n\n<div>", id="heading"),
        pytest.param("<hr>{}", "---\n\n<div>", id="rule"),
        pytest.param("<p>x</p>{}", "x\n\n<div>", id="paragraph"),
        pytest.param("<blockquote>q</blockquote>{}", "> q\n\n<div>", id="quote"),
        pytest.param("<ul><li>b</li></ul>{}", "- b\n\n<div>", id="list"),
        pytest.param("<ol><li>b</li></ol>{}", "1. b\n\n<div>", id="ordered-list"),
        pytest.param("<pre>c</pre>{}", "```\nc\n```\n\n<div>", id="code"),
        pytest.param(
            "<table><tr><th>a</th></tr><tr><td>b</td></tr></table>{}", "| a |\n| --- |\n| b |\n\n<div>", id="table"
        ),
        pytest.param("<blockquote><h2>x</h2>{}</blockquote>", "> ## x\n>\n> <div>", id="heading-in-a-quote"),
        pytest.param("<blockquote><hr>{}</blockquote>", "> ---\n>\n> <div>", id="rule-in-a-quote"),
        pytest.param("<blockquote><ul><li>b</li></ul>{}</blockquote>", "> - b\n>\n> <div>", id="list-in-a-quote"),
        pytest.param("<ul><li><h2>x</h2>{}</li></ul>", "- ## x\n  <div>", id="heading-in-an-item"),
        pytest.param("<ul><li><p>x</p>{}</li></ul>", "- x\n\n  <div>", id="paragraph-in-an-item"),
        pytest.param("<ul><li><pre>c</pre>{}</li></ul>", "- \n  ```\n  c\n  ```\n  <div>", id="code-in-an-item"),
        pytest.param("<ul><li><blockquote>q</blockquote>{}</li></ul>", "- \n  > q\n\n  <div>", id="quote-in-an-item"),
    ],
)
def test_converter_html_block_after_each_block_kind_writes_its_lt_as_a_reference(before: str, expected: str) -> None:
    # whatever block went before, the converted block element's result goes on a line of its own
    markdown = parse(before.format("<section>&lt;img src=x onerror=f&gt;</section>")).to_markdown(
        Markdown(converters={"section": lambda _element, text: f"<div>{text}"})
    )
    assert markdown == f"{expected}&#60;img src=x onerror=f>"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


def test_converter_html_block_around_the_text_keeps_its_other_escapes() -> None:
    # only a `<`, `&` or `>` can make markup, so the writer's other escapes and a backslash hard break stay as written
    converters: dict[str, Converter] = {"section": lambda _element, text: f"<pre>\n{text}"}
    document = Markdown.Document(line_break="backslash")
    html = "<section><p>a *b* \\ c<br>d</p><p>&gt; e &lt;img src=x onerror=alert(1)&gt;</p></section>"
    markdown = parse(html).to_markdown(Markdown(converters=converters, document=document))
    assert markdown == "<pre>\na \\*b\\* \\\\ c\\\nd\n\n&#62; e &#60;img src=x onerror=alert(1)>\n</pre>"
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


def test_converter_html_block_around_the_text_many_times_writes_each_lt_as_a_reference() -> None:
    # each copy of the text could be the writer's or the converter's, so each is taken for the writer's
    converters: dict[str, Converter] = {"section": lambda _element, text: f"<div>\n{'|'.join([text] * 12)}"}
    # with no `(` in the text, which would trace the origins anyway
    html = "<section><p>&lt;img src=x onerror=f&gt;</p></section>"
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == f"<div>\n{'|'.join(['&#60;img src=x onerror=f>'] * 12)}"


_QUOTE_AND_TAG: Final[str] = "' onmouseover=alert(1) x='&lt;img src=x onerror=alert(1)&gt;"


@pytest.mark.parametrize(
    ("html", "opener", "closer", "expected"),
    [
        pytest.param(
            f"<p>y <span>{_QUOTE_AND_TAG}</span> z</p>",
            "<a title='",
            "'>",
            "y <a title='&#39; onmouseover&#61;alert(1) x&#61;&#39;&#60;img src&#61;x onerror&#61;alert(1)&#62;'> z",
            id="quoted-value",
        ),
        pytest.param(
            f"<p>y <span>{_QUOTE_AND_TAG}</span> z</p>",
            "<a title='aaaaaaaaaaaaaaaa\n\nq <b title=\"bbbbbbbbbbbbbbbb ",
            '">',
            "y <a title='aaaaaaaaaaaaaaaa\n\nq <b title=\"bbbbbbbbbbbbbbbb &#39; onmouseover&#61;alert(1) "
            'x&#61;&#39;&#60;img src&#61;x onerror&#61;alert(1)&#62;"> z',
            id="quoted-value-after-a-tag-left-open",
        ),
        pytest.param(
            "<p>y <span>x onmouseover=alert(1)</span> z</p>",
            "<a title=",
            ">",
            "y <a title=x&#32;onmouseover&#61;alert(1)> z",
            id="unquoted-value",
        ),
        pytest.param(
            f"<table><tr><th>h</th></tr><tr><td>y <span>{_QUOTE_AND_TAG}</span></td></tr></table>",
            "<a title='",
            "'>",
            "| h |\n| --- |\n| y <a title='&#39; onmouseover&#61;alert(1) x&#61;&#39;&#60;img src&#61;x"
            " onerror&#61;alert(1)&#62;'> |",
            id="table-cell",
        ),
        pytest.param(
            "<p>y <span>--&gt; &lt;img src=x onerror=alert(1)&gt;</span> z</p>",
            "<!-- ",
            " -->",
            "y <!-- \\--&#62; &#60;img src&#61;x onerror&#61;alert(1)&#62; --> z",
            id="comment",
        ),
        pytest.param(
            "<p>y <span>&lt;img src=x onerror=alert(1)&gt;</span> z</p>",
            "<!-- --!> ",
            " -->",
            "y <!-- --!> &#60;img src&#61;x onerror&#61;alert(1)&#62; --> z",
            id="comment-a-browser-ends-sooner",
        ),
        pytest.param(
            "<p>y <span>-- &lt;img src=x onerror=alert(1)&gt;</span> z</p>",
            "<!-- a -",
            " -->",
            "y <!-- a -\\-- &#60;img src&#61;x onerror&#61;alert(1)&#62; --> z",
            id="comment-after-dashes",
        ),
        pytest.param(
            '<p>y <span>" onmouseover=alert(1) x="</span> z</p>',
            '<a title="',
            '">',
            'y <a title="&#34; onmouseover&#61;alert(1) x&#61;&#34;"> z',
            id="double-quoted-value",
        ),
        pytest.param(
            "<p>y <span>onmouseover=alert(1) &lt;img src=x onerror=alert(1)&gt;</span> z</p>",
            "<a ",
            ">",
            "y <a onmouseover&#61;alert(1)&#32;&#60;img&#32;src&#61;x&#32;onerror&#61;alert(1)&#62;> z",
            id="attribute-name",
        ),
        pytest.param("<p>y <span>=</span> z</p>", '<a title="', '">', 'y <a title="&#61;"> z', id="escaped-equals"),
        pytest.param(
            "<p>y <span>a<br>&lt;img src=x onerror=alert(1)&gt;</span> z</p>",
            "<a title='",
            "'>",
            "y <a title='a  \n&#60;img src&#61;x onerror&#61;alert(1)&#62;'> z",
            id="line-ending",
        ),
        pytest.param(
            f"<p>y <span>{_QUOTE_AND_TAG}</span> z</p>",
            "<a title='\\",
            "'>",
            "y <a title='\\&#39; onmouseover&#61;alert(1) x&#61;&#39;&#60;img src&#61;x onerror&#61;alert(1)&#62;'> z",
            id="backslash-in-the-tag",
        ),
        pytest.param(
            f"<p>y <span>{_QUOTE_AND_TAG}</span> z</p>",
            "\\a<a title='",
            "'>",
            "y \\a<a title='&#39; onmouseover&#61;alert(1) x&#61;&#39;&#60;img src&#61;x onerror&#61;alert(1)&#62;'> z",
            id="backslash-escaping-no-lt",
        ),
        pytest.param(
            f"<p>y <span>{_QUOTE_AND_TAG}</span> z</p>",
            "<a title='",
            "'> <i title='",
            "y <a title='&#39; onmouseover&#61;alert(1) x&#61;&#39;&#60;img src&#61;x onerror&#61;"
            "alert(1)&#62;'> \\<i title=' z",
            id="tag-left-open-after-one-closed",
        ),
        pytest.param(
            "<p>y <span>&lt;img src=x onerror=alert(1)&gt;</span> z</p>",
            "<?x> ",
            " ?>",
            "y <?x> &#60;img src&#61;x onerror&#61;alert(1)&#62; ?> z",
            id="processing-instruction-a-browser-ends-sooner",
        ),
        pytest.param(
            "<p>y <span>&lt;img src=x onerror=alert(1)&gt;</span> z</p>",
            "<![CDATA[x> ",
            "]]>",
            "y <![CDATA[x> &#60;img src&#61;x onerror&#61;alert(1)&#62;]]> z",
            id="cdata-a-browser-ends-sooner",
        ),
        pytest.param(
            "<p>y <span>&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;</span> z</p>",
            "<script>",
            "</script>",
            "y <script>&#60;/script&#62;&#60;img src=x onerror=alert(1)&#62;</script> z",
            id="raw-text",
        ),
    ],
)
def test_converter_inline_raw_html_around_the_text_keeps_the_text_in_it(
    html: str, opener: str, closer: str, expected: str
) -> None:
    # raw HTML the converter's text opens and closes reaches the page as written, where the text's quote, space or `=`
    # would add an attribute and its `>` or `-->` would end the construct, so these are character references
    converters: dict[str, Converter] = {"span": lambda _element, text: f"{opener}{text}{closer}"}
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img, [onmouseover]")


@pytest.mark.parametrize(
    ("opener", "closer", "expected"),
    [
        pytest.param(
            "\\<a title='",
            "'>",
            "y \\<a title='' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)>'> z",
            id="escaped",
        ),
        pytest.param(
            "<b>", "</b>", "y <b>' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)></b> z", id="closed-tag"
        ),
        pytest.param(
            "<b>x</b>",
            "<b>y</b>",
            "y <b>x</b>' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)><b>y</b> z",
            id="markdown-between-tags",
        ),
        pytest.param(
            "<http://a/",
            ">",
            "y <http://a/' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)>> z",
            id="colon-in-the-name",
        ),
        pytest.param(
            "</a ", ">", "y </a ' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)>> z", id="end-tag-attribute"
        ),
        pytest.param(
            "</", ">", "y </' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)>> z", id="end-tag-no-name"
        ),
        pytest.param("<!", ">", "y <!' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)>> z", id="bang-no-markup"),
    ],
)
def test_converter_lt_opening_no_raw_html_around_the_text_keeps_its_escapes(
    opener: str, closer: str, expected: str
) -> None:
    # a construct still open where its paragraph ends, or a `<` that opens none to a reader, as before a name with a
    # colon, is text, so the text after it is Markdown
    converters: dict[str, Converter] = {"span": lambda _element, text: f"{opener}{text}{closer}"}
    markdown = parse(f"<p>y <span>{_QUOTE_AND_TAG}</span> z</p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img, [onmouseover]")


_CODED_QUOTE_AND_TAG: Final[str] = (
    "&#39; onmouseover&#61;alert(1) x&#61;&#39;&#60;img src&#61;x onerror&#61;alert(1)&#62;"
)


@pytest.mark.parametrize(
    ("opener", "closer", "expected"),
    [
        pytest.param("<a title='", "", f"y \\<a title='{_CODED_QUOTE_AND_TAG} z", id="left-open"),
        pytest.param("<a title='", "\n\n'>", f"y <a title='{_CODED_QUOTE_AND_TAG}\n\n'> z", id="blank-line-in-between"),
        pytest.param(
            "<a x='aaaa <b y='q' z='bbbbbbbbbbbbbbbbbbbb ",
            "",
            f"y <a x='aaaa \\<b y='q' z='bbbbbbbbbbbbbbbbbbbb {_CODED_QUOTE_AND_TAG} z",
            id="tag-left-open-where-another-was",
        ),
        pytest.param(
            "<!-- --!> <script>",
            "",
            "y \\<!-- --!> <script>' onmouseover=alert(1) x='&#60;img src=x onerror=alert(1)&#62; z",
            id="raw-text-in-a-comment-a-reader-still-reads",
        ),
    ],
)
def test_converter_construct_left_open_references_the_text_up_to_the_paragraph_end(
    opener: str, closer: str, expected: str
) -> None:
    # a reader takes a construct still open where its paragraph ends for text, which the writer does not read back
    # for: the text up to there is written with character references, which a reader shows as the characters they
    # stand for, and a blank line ends the construct for the text after it
    converters: dict[str, Converter] = {"span": lambda _element, text: f"{opener}{text}{closer}"}
    markdown = parse(f"<p>y <span>{_QUOTE_AND_TAG}</span> z</p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img, [onmouseover]")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("'y", '[a]: u <b title="&#39;y">', id="single-quote"),
        pytest.param('"y', '[a]: u <b title="&#34;y">', id="double-quote"),
    ],
)
def test_converter_tag_after_a_definition_writes_escaped_quotes_as_references(text: str, expected: str) -> None:
    # after a definition's destination the writer escapes a quote that would open its title, and in a tag that
    # backslash is literal, so the quote would end the converter's value
    converters: dict[str, Converter] = {
        "i": lambda _element, _text: "[a]: u ",
        "span": lambda _element, text: f'<b title="{text}">',
    }
    markdown = parse(f"<p><i>x</i><span>{text}</span></p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected


@pytest.mark.parametrize(
    ("opener", "expected"),
    [
        pytest.param(
            "<a title='",
            "<a title='a b c d e f g \\<a title='a&#32;b&#32;c&#32;d&#32;e&#32;f&#32;g&#32;&#60;img&#32;src&#61;x&#32;"
            "onerror&#61;alert(1)&#62;",
            id="tag",
        ),
        pytest.param(
            "<![CDATA[x> ",
            "<![CDATA[x> a b c d e f g \\<![CDATA[x> a b c d e f g &#60;img src&#61;x onerror&#61;alert(1)&#62;\n]]>",
            id="cdata",
        ),
        pytest.param(
            "<?x> ",
            "<?x> a b c d e f g \\<?x> a b c d e f g &#60;img src&#61;x onerror&#61;alert(1)&#62;\n?>",
            id="processing-instruction",
        ),
        pytest.param(
            "<!-- --!> ",
            "<!-- --!> a b c d e f g \\<!-- --!> a b c d e f g &#60;img src&#61;x onerror&#61;alert(1)&#62;\n-->",
            id="comment",
        ),
        pytest.param(
            "<script>",
            "<script>a b c d e f g <script>a b c d e f g &#60;img src=x onerror=alert(1)&#62;\n</script>",
            id="raw-text",
        ),
    ],
)
def test_converter_constructs_left_open_inside_each_other_keep_the_text_inert(opener: str, expected: str) -> None:
    # the outer result holds the inner one's open construct inside its own, which a reader takes as text past the first
    converters: dict[str, Converter] = {"span": lambda _element, text: f"{opener}{text}"}
    nested = f"{'<span>a b c d e f g ' * 2}&lt;img src=x onerror=alert(1)&gt;{'</span>' * 2}"
    markdown = parse(f"<p>{nested}</p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected
    assert not parse(MarkdownIt("commonmark", {"html": True}).render(markdown)).select("img")


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<p><span>a b c d e f g <i>a b c d e f g &lt;img src=x onerror=alert(1)&gt;</i></span></p>",
            {"span": lambda _element, text: f"<a title='{text}", "i": lambda _element, text: f'<b title="{text}'},
            "\\<a title='a b c d e f g \\<b title=\"a b c d e f g &#60;img src&#61;x onerror&#61;alert(1)&#62;",
            id="other-quotes-inside",
        ),
        pytest.param(
            f"<p>{'<span>a b c d e f g ' * 3}&lt;img src=x onerror=alert(1)&gt;{'</span>' * 3}</p>",
            {"span": lambda _element, text: f"<a title='{text}"},
            "<a title='a b c d e f g "
            "<a title='a&#32;b&#32;c&#32;d&#32;e&#32;f&#32;g&#32;\\<a title='a&#32;b&#32;c&#32;d&#32;e&#32;f&#32;g&#32;"
            "&#60;img&#32;src&#61;x&#32;onerror&#61;alert(1)&#62;",
            id="same-quotes-three-deep",
        ),
        pytest.param(
            "<section><p>a</p><p>&lt;img src=x onerror=alert(1)&gt;</p></section>",
            {"section": lambda _element, text: f"<b>x</b>{text}<b>y</b>"},
            "<b>x</b>a\n\n\\<img src=x onerror=alert(1)><b>y</b>",
            id="paragraphs-between-tags",
        ),
        pytest.param(
            "<p><b><code>x</code> &lt;y&gt;</b></p>",
            {"b": lambda _element, text: f"`<i title=a>{text}</i>"},
            "`<i title=a><code>x</code> \\<y></i>",
            id="code-span-written-as-html-after-a-closed-tag",
        ),
        pytest.param(
            "<div><p>a &lt;y&gt;</p><p>b &lt;y&gt;</p></div>",
            {"div": lambda _element, text: f"<i title=a>{text}\nz"},
            "<i title=a>a \\<y>\n\nb \\<y>\nz",
            id="paragraphs-after-a-closed-tag",
        ),
        pytest.param(
            "<p>q <span>\u00e9 &lt;y&gt; \u00e9</span></p>",
            {"span": lambda _element, _text: "<i title=a>x"},
            "q <i title=a>x",
            id="text-dropped",
        ),
        pytest.param(
            "<p>q<span> a</span></p>",
            {"span": lambda _element, _text: "<i title=a>x"},
            "q <i title=a>x",
            id="text-with-a-space-dropped",
        ),
        pytest.param(
            "<p>q <span>\x1ca</span></p>",
            {"span": lambda _element, _text: "<i title=a>x"},
            "q <i title=a>x",
            id="text-starting-with-a-separator-dropped",
        ),
        pytest.param(
            "<p>q <span>a\x1c</span></p>",
            {"span": lambda _element, _text: "<i title=a>x"},
            "q <i title=a>x",
            id="text-ending-in-a-separator-dropped",
        ),
        pytest.param(
            "<p>q <span>\x85a</span></p>",
            {"span": lambda _element, _text: "<i title=a>x"},
            "q <i title=a>x",
            id="text-starting-with-a-next-line-dropped",
        ),
        pytest.param(
            "<p>q <span>a\x85</span></p>",
            {"span": lambda _element, _text: "<i title=a>x"},
            "q <i title=a>x",
            id="text-ending-in-a-next-line-dropped",
        ),
        pytest.param(
            "<p>q <span>\u00e9a\u00e9</span></p>",
            {"span": lambda _element, _text: "<i title=a>x"},
            "q <i title=a>x",
            id="text-between-letters-dropped",
        ),
    ],
)
def test_converter_text_in_no_raw_html_keeps_its_escapes(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # constructs open where the result ends, or closed before the text, leave the text to Markdown
    markdown = parse(html).to_markdown(Markdown(converters=converters))
    assert markdown == expected


@pytest.mark.parametrize(
    ("opener", "closer"),
    [
        pytest.param("z+ <b>", "</b>", id="after-a-plus"),
        pytest.param("z* <b>", "</b>", id="after-a-star"),
        pytest.param("z. <b>", "</b>", id="after-a-dot"),
        pytest.param("z) <b>", "</b>", id="after-a-paren"),
        pytest.param("z> <b>", "</b>", id="after-a-gt"),
        pytest.param("z- <b>", "</b>", id="after-a-minus"),
        pytest.param("z\n<b>", "</b>", id="at-a-line-head"),
        pytest.param("<abcdefghijk>", "</b>", id="long-name"),
        pytest.param("<b~>", "</b>", id="name-with-a-tilde"),
        pytest.param("<h1>", "</h1>", id="name-with-a-digit"),
        pytest.param("<sub>", "</sub>", id="name-like-a-raw-text-one"),
        pytest.param("<b", "</b>", id="name-run-into-the-text"),
        pytest.param("< b>", "</b>", id="space-before-the-name"),
    ],
)
def test_converter_tag_closed_before_the_text_keeps_its_escapes(opener: str, closer: str) -> None:
    # tags that close before the text, read in full where a quick look cannot rule out a block or construct, leave the
    # text to Markdown
    converters: dict[str, Converter] = {"span": lambda _element, text: f"{opener}{text}{closer}"}
    markdown = parse(f"<p>y <span>{_QUOTE_AND_TAG}</span></p>").to_markdown(Markdown(converters=converters))
    assert markdown == f"y {opener}' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)>{closer}"


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            "<p><b><code>``x\\</code></b></p>",
            {"b": lambda _element, text: f"<a {text}"},
            "<a ```&#32;``x&#92;&#32;```",
            id="span-padding",
        ),
        pytest.param(
            "<p><i><b><code>``x\\</code></b></i></p>",
            {"b": lambda _element, text: f"<a {text}", "i": lambda _element, text: f"<x {text}"},
            "<x <a ```&#32;``x&#92;&#32;```",
            id="span-padding-read-again-by-the-parent",
        ),
    ],
)
def test_converter_backslash_before_a_referenced_space_takes_a_reference(
    html: str, converters: dict[str, Converter], expected: str
) -> None:
    # `\&#32;` would read as an escaped `&` to the next reading, which would reference it again and lose the backslash
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("markup", "tag", "converter"),
    [
        pytest.param(
            lambda n: f"<section>{'<p>&lt;i&gt; <code>a</code></p>' * n}</section>",
            "section",
            lambda _element, text: f"<div>\n{text}",
            id="html-block-over-many-lines",
        ),
        pytest.param(
            lambda n: f"<p><b>{'<code>a</code> w ' * n}</b></p>",
            "b",
            lambda _element, text: f"`x` <a title='{text}'>`",
            id="tag-closed-before-many-spans",
        ),
    ],
)
def test_converter_html_text_rewrite_is_linear(
    markup: Callable[[int], str], tag: str, converter: Converter, work_steps: WorkSteps
) -> None:
    # the rewrite reads which stretches of the result are the writer's in one walk over the result's origins
    work_steps.assert_linear(
        lambda n: partial(parse(markup(n)).to_markdown, Markdown(converters={tag: converter})), (500, 2000)
    )


@pytest.mark.parametrize(
    ("opener", "expected"),
    [
        pytest.param("<?", "<b title=x><?a\n?>\n\n\\<img src=x onerror=alert(1)>", id="processing-instruction"),
        pytest.param("<!--", "<b title=x><!--a\n<!-->\n\n\\<img src=x onerror=alert(1)>", id="comment"),
        pytest.param("<script>", "<b title=x><script>a\n</script>\n\n\\<img src=x onerror=alert(1)>", id="script"),
    ],
)
def test_converter_html_block_end_marker_inside_a_parent_result_stays_markup(opener: str, expected: str) -> None:
    # the writer ends the HTML block a child's result leaves open; referenced inside the parent's result, the marker
    # would end nothing and the escaped tag after it would read as part of that block
    converters: dict[str, Converter] = {
        "h2": lambda _element, text: f"{opener}{text}",
        "section": lambda _element, text: f"<b title=x>{text}",
    }
    assert (
        parse("<section><h2>a</h2><p>&lt;img src=x onerror=alert(1)&gt;</p></section>").to_markdown(
            Markdown(converters=converters)
        )
        == expected
    )


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p>&amp;&lt;</p>", "<&\\<", id="ampersand"),
        pytest.param("<p>&gt;&amp;&lt;</p>", "<&#62;&\\<", id="escaped-gt"),
    ],
)
def test_converter_lt_before_a_non_letter_opens_nothing_past_it(html: str, expected: str) -> None:
    # a `<` before a character no tag name starts with is text to a browser from that character on, so the text after
    # that character keeps its escapes
    converters: dict[str, Converter] = {"p": lambda _element, text: f"<{text}"}
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("opener", "expected"),
    [
        pytest.param("<b>x</b><i>", "y <b>x</b><i>a \\<b> 'c'</i>", id="tags-and-text"),
        pytest.param("<b>x<i title=a>", "y <b>x<i title=a>a \\<b> 'c'</i>", id="tag-with-an-attribute"),
    ],
)
def test_converter_tags_before_untraced_text_keep_its_escapes(opener: str, expected: str) -> None:
    # text with no bracket or parenthesis keeps no origins, so the one place the result holds it says where it lies
    converters: dict[str, Converter] = {"span": lambda _element, text: f"{opener}{text}</i>"}
    markdown = parse("<p>y <span>a &lt;b&gt; 'c'</span></p>").to_markdown(Markdown(converters=converters))
    assert markdown == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            f"<table><tr><th>h</th></tr><tr><td><span>{_QUOTE_AND_TAG}</span></td></tr></table>",
            "| h |\n| --- |\n| <b>' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)></b> |",
            id="table-cell",
        ),
        pytest.param(
            f"<p><span>{_QUOTE_AND_TAG}</span></p>",
            "<b>' onmouseover=alert(1) x='\\<img src=x onerror=alert(1)></b>",
            id="line-start",
        ),
    ],
)
def test_converter_closed_tag_at_a_line_head_keeps_the_text_escapes(html: str, expected: str) -> None:
    # a table cell opens no block, and a paragraph's own text holds the line, so a closed tag at its head opens none
    converters: dict[str, Converter] = {"span": lambda _element, text: f"<b>{text}</b>"}
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<p><span>a<br>b</span></p>", "<a x=a&#32;&#32;\nb>", id="hard-break"),
        pytest.param(
            f"<p><span>a<br>{_QUOTE_AND_TAG}</span></p>",
            "<a x=a&#32;&#32;\n&#39;&#32;onmouseover&#61;alert(1)&#32;x&#61;&#39;&#60;img&#32;src&#61;x&#32;"
            "onerror&#61;alert(1)&#62;>",
            id="hard-break-then-quote",
        ),
        pytest.param("<p><span>a*b</span></p>", "<a x=a\\*b>", id="escaped-star"),
    ],
)
def test_converter_tag_around_a_line_break_or_escape_keeps_it(html: str, expected: str) -> None:
    # whitespace in a tag becomes a reference, but a line ending stays one, as the line after it is read for blocks,
    # and a backslash that ends nothing stays as written
    converters: dict[str, Converter] = {"span": lambda _element, text: f"<a x={text}>"}
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected
