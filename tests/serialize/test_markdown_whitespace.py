from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Final, Literal

import pytest
from markdown_it import MarkdownIt

from turbohtml import Element, Markdown, Text, parse

if TYPE_CHECKING:
    from work_steps import WorkSteps


@pytest.mark.parametrize(
    "style",
    [
        pytest.param("white-space:pre", id="pre"),
        pytest.param("white-space:pre-wrap", id="pre-wrap"),
        pytest.param("white-space:break-spaces", id="break-spaces"),
        pytest.param("WHITE-SPACE: PRE-WRAP", id="case-insensitive"),
        pytest.param("color:red; white-space:pre-wrap; color:blue", id="other-properties"),
        pytest.param("white-space:normal;white-space:pre-wrap", id="last-declaration"),
        pytest.param("white-space:pre-wrap!important;white-space:normal", id="important-wins"),
        pytest.param("white-space:normal!important;white-space:pre-wrap ! IMPORTANT", id="last-important"),
        pytest.param("white-space:pre-wrap;white-space:unknown", id="ignore-invalid-value"),
        pytest.param("white-space:pre-wrap;white-space:normal!unknown", id="ignore-invalid-priority"),
        pytest.param("white-space:/**/pre-wrap/**/", id="comments"),
        pytest.param("white-space:pre-wrap/*", id="unclosed-comment"),
        pytest.param("broken;white-space:pre-wrap", id="invalid-declaration"),
        pytest.param("content:';white-space:normal;';white-space:pre-wrap", id="quoted-semicolon"),
        pytest.param('content:";white-space:normal;";white-space:pre-wrap', id="double-quoted-semicolon"),
        pytest.param("--custom:(white-space:normal;);white-space:pre-wrap", id="parentheses"),
        pytest.param("--custom:[white-space:normal;];white-space:pre-wrap", id="brackets"),
        pytest.param("--custom:{white-space:normal;};white-space:pre-wrap", id="braces"),
        pytest.param(r"content:'\';white-space:normal';white-space:pre-wrap", id="escaped-quote"),
        pytest.param(f"--long:{'x' * 100};white-space:pre-wrap", id="long-other-property"),
    ],
)
def test_inline_css_preserves_whitespace(style: str) -> None:
    assert parse(f'<p style="{style.replace(chr(34), "&quot;")}">  one\t two\n\nthree  </p>').to_markdown() == (
        "```\n  one\t two\n\nthree  \n```"
    )


@pytest.mark.parametrize(
    "style",
    [
        pytest.param("white-space:normal", id="normal"),
        pytest.param("white-space:nowrap", id="nowrap"),
        pytest.param("white-space:initial", id="initial"),
        pytest.param("white-space:revert", id="revert"),
        pytest.param("white-space:revert-layer", id="revert-layer"),
        pytest.param("white-space:inherit", id="inherit-normal"),
        pytest.param("white-space:unset", id="unset-normal"),
        pytest.param("white-space:invalid", id="invalid"),
        pytest.param("white-space:'pre-wrap'", id="quoted-keyword"),
        pytest.param("white-space:pre-wrap;white-space:normal", id="last-normal"),
        pytest.param("white-space:normal!important;white-space:pre-wrap", id="important-normal"),
        pytest.param("content:';white-space:pre-wrap'", id="ignore-quoted-property"),
        pytest.param("white-space:pre/**/-wrap", id="comment-separates-tokens"),
        pytest.param(f"white-space:pre-wrap {'x' * 100}", id="long-invalid-value"),
        pytest.param("/*white-space:pre-wrap", id="only-comment"),
    ],
)
def test_inline_css_normalizes_whitespace(style: str) -> None:
    assert parse(f'<p style="{style}">  one\t two\n\nthree  </p>').to_markdown() == "one two three"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("one<b>  two\nthree</b>", "one  two\nthree", id="inherit"),
        pytest.param(
            '<span style="white-space:inherit">one  two\nthree</span>', "one  two\nthree", id="explicit-inherit"
        ),
        pytest.param('<span style="white-space:unset">one  two\nthree</span>', "one  two\nthree", id="unset"),
        pytest.param('<span style="white-space:normal">one  two\nthree</span>', "one two three", id="normal-child"),
        pytest.param(
            'one<span style="white-space:normal">  two\nthree </span>four', "one two three four", id="normal-edges"
        ),
        pytest.param("<p>one</p><p>two</p>", "one\ntwo", id="paragraphs"),
        pytest.param("one<br>two", "one\ntwo", id="break"),
        pytest.param("one<!--comment--><script>skip</script>two", "onetwo", id="skip-hidden-text"),
        pytest.param("<span></span>one", "one", id="empty-child"),
        pytest.param(
            '<span style="white-space:normal"><pre>one  two\nthree</pre></span>', "one  two\nthree", id="pre-default"
        ),
    ],
)
def test_preserved_whitespace_inheritance(source: str, expected: str) -> None:
    assert parse(f'<div style="white-space:pre-wrap">{source}</div>').to_markdown() == f"```\n{expected}\n```"


def test_pre_line_collapses_spaces_and_preserves_lines() -> None:
    assert parse('<p style="white-space:pre-line">  one\t two \n  three\n\nfour </p>').to_markdown() == (
        "```\none two\nthree\n\nfour\n```"
    )


def test_css_whitespace_round_trip() -> None:
    markdown: Final[str] = parse('<p style="white-space:pre-wrap">one\ntwo</p>').to_markdown()
    assert MarkdownIt().render(markdown) == "<pre><code>one\ntwo\n</code></pre>\n"


@pytest.mark.parametrize(
    ("source", "options", "expected"),
    [
        pytest.param(
            '<pre style="white-space:pre"><code class="language-python">one\ntwo</code></pre>',
            Markdown(),
            "```python\none\ntwo\n```",
            id="code-class",
        ),
        pytest.param(
            '<pre style="white-space:pre">one\ntwo</pre>',
            Markdown(code=Markdown.Code(language="python")),
            "```python\none\ntwo\n```",
            id="code-fallback",
        ),
        pytest.param(
            '<p style="white-space:pre">one\ntwo</p>',
            Markdown(code=Markdown.Code(language="python")),
            "```\none\ntwo\n```",
            id="prose-has-no-language",
        ),
    ],
)
def test_css_whitespace_keeps_code_language_rules(source: str, options: Markdown, expected: str) -> None:
    assert parse(source).to_markdown(options) == expected


def test_css_whitespace_inline_boundaries() -> None:
    assert parse('<p>before <span style="white-space:pre">one\ntwo</span> after</p>').to_markdown() == (
        "before\n\n```\none\ntwo\n```\n\nafter"
    )


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        pytest.param(
            'style="white-space:pre"',
            "| <pre>one&#32;&#32;two&#10;&#60;&#38;&#62;&#124;</pre> |\n| --- |",
            id="preserved",
        ),
        pytest.param('class="cell"', "| one two \\<&>\\| |\n| --- |", id="unrelated-attribute"),
    ],
)
def test_css_whitespace_table_cell(attributes: str, expected: str) -> None:
    assert parse(f"<table><tr><td {attributes}>one  two\n&lt;&amp;&gt;|</td></tr></table>").to_markdown() == expected


@pytest.mark.parametrize("title", ["a  b", "  a", "a  ", "a  |b", "a   b"])
def test_cell_link_title_space_run_reads_back(title: str) -> None:
    markdown: Final[str] = parse(f'<table><td><a href="x" title="{title}">y</a>').to_markdown()
    assert f'title="{title}"' in MarkdownIt().enable("table").render(markdown)


@pytest.mark.parametrize(
    ("html", "escaping", "expected"),
    [
        pytest.param("<pre> z </pre>", "minimal", "| `  z  ` |\n| --- |", id="edge-spaces"),
        pytest.param("<pre>a  b</pre>", "minimal", "| `a  b` |\n| --- |", id="inner-space-run"),
        pytest.param(
            "<code>a</code><code>b  c</code>", "minimal", "| `a`<code>b  c</code> |\n| --- |", id="adjacent-code"
        ),
        pytest.param("a<pre>   </pre>", "minimal", "| a `   ` |\n| --- |", id="only-spaces"),
        pytest.param("<pre>a `` b  c</pre>", "minimal", "| ```a `` b  c``` |\n| --- |", id="shorter-run-inside"),
        pytest.param("<pre>`  ```</pre>", "minimal", "| ```` `  ``` ```` |\n| --- |", id="runs-of-both-lengths"),
        pytest.param("<pre>x | y  z</pre>", "minimal", "| `x \\| y  z` |\n| --- |", id="escaped-pipe-inside"),
        pytest.param("``<pre>a  b</pre>", "minimal", "| \\`\\` `a  b` |\n| --- |", id="escaped-run-before"),
        pytest.param(
            "<code>p  q</code>x<strong><code>a  b</code></strong>y",
            "minimal",
            "| `p  q`x<strong>`a  b`</strong>y |\n| --- |",
            id="emphasis-rewritten-as-html",
        ),
        pytest.param("``  a<pre>x  y</pre>", "none", "| `` a `x  y` |\n| --- |", id="unmatched-run-before"),
        pytest.param(
            "`<ul>\n<li>a  b</li>\n</ul>`", "none", "| `<ul> <li>a b</li> </ul>` |\n| --- |", id="typed-backticks-fold"
        ),
    ],
)
def test_cell_code_span_keeps_its_spaces(html: str, escaping: Literal["minimal", "none"], expected: str) -> None:
    options: Final[Markdown] = Markdown(escaping=Markdown.Escaping(mode=escaping))
    assert parse(f"<table><td>{html}").to_markdown(options) == expected


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<pre> z </pre>", id="edge-spaces"),
        pytest.param("<pre>a  b</pre>", id="inner-space-run"),
        pytest.param("<pre>   </pre>", id="only-spaces"),
        pytest.param("<pre>a `` b  c</pre>", id="shorter-run-inside"),
        pytest.param("<pre>x | y  z</pre>", id="escaped-pipe-inside"),
        pytest.param('<a href="h" title="`  ">l</a><pre>a  b</pre>', id="backtick-in-link-title"),
        pytest.param('<img src="s" alt="`  "><pre>a  b</pre>', id="backtick-in-html-attribute"),
        pytest.param('<a href="h`">l</a><pre>a  b</pre>', id="backtick-in-link-destination"),
        pytest.param('<a href="http://h`">http://h`</a><pre>a  b</pre>', id="backtick-in-autolink"),
    ],
)
def test_cell_code_span_spaces_read_back(html: str) -> None:
    markdown: Final[str] = parse(f"<table><td>{html}").to_markdown()
    code: Final[str] = html.rpartition("<pre>")[2].removesuffix("</pre>")
    assert f"<code>{code}</code></th>" in MarkdownIt().enable("table").render(markdown)


def test_cell_code_spans_around_a_converter_keep_their_spaces() -> None:
    options: Final[Markdown] = Markdown(converters={"b": lambda _element, content: f"[{content}]"})
    html: Final[str] = "<table><td><code>a  b</code><b>x<code>c  d</code></b><code>e  f</code>"
    assert parse(html).to_markdown(options) == "| `a  b`[x`c d`]`e  f` |\n| --- |"


def test_cell_code_spans_around_rewritten_runs_steps_grow_linearly(work_steps: WorkSteps) -> None:
    run: Final[str] = "<code>p  q</code>x<strong><code>a  b</code></strong>y"
    work_steps.assert_linear(lambda count: partial(parse(f"<table><td>{run * count}").to_markdown), (1000, 4000))


def test_css_whitespace_deep_tree() -> None:
    source: Final[str] = f'<div style="white-space:pre">{"<span>" * 1000}one\ntwo{"</span>" * 1000}</div>'
    assert parse(source).to_markdown() == "```\none\ntwo\n```"


def test_css_whitespace_stripped_table() -> None:
    assert (
        parse('<table><tr><td style="white-space:pre">one  two\nthree</td></tr></table>').to_markdown(
            Markdown(tables=Markdown.Tables(mode="strip"))
        )
        == "```\none  two\nthree\n```"
    )


def test_css_whitespace_empty_text_node() -> None:
    element: Final[Element] = Element("div", {"style": "white-space:pre"})
    element.append(Text(""))
    element.append(Text("one\ntwo"))
    assert element.to_markdown() == "```\none\ntwo\n```"


def test_css_whitespace_does_not_format_selected_script() -> None:
    element: Final[Element | None] = parse('<script style="white-space:pre">hidden</script>').find("script")
    assert element is not None
    assert element.to_markdown() == "hidden"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            '<h1><span style="white-space:pre">one\ntwo</span></h1>', "# <pre>one&#10;two</pre>", id="heading"
        ),
        pytest.param(
            '<a href="https://example.com"><span style="white-space:pre">one\ntwo</span></a>',
            "[<pre>one&#10;two</pre>](https://example.com)",
            id="link",
        ),
    ],
)
def test_css_whitespace_inline_only_context(source: str, expected: str) -> None:
    assert parse(source).to_markdown() == expected


_PRE: Final[str] = '<span style="white-space: pre">b</span>'
_LINE_START_SPAN: Final[str] = '<span style="white-space:pre">b</span>'
_SETEXT: Final[Markdown.Headings] = Markdown.Headings(style="setext")


@pytest.mark.parametrize(
    ("source", "options", "expected"),
    [
        pytest.param(
            f'<a href="/t">a<br>{_PRE}&lt;i&gt;</a>', Markdown(), "[a<br><pre>b</pre>\\<i>](/t)", id="hard-break"
        ),
        pytest.param(
            f'<a href="/t">a<br>{_PRE}&lt;i&gt;</a>',
            Markdown(document=Markdown.Document(line_break="backslash")),
            "[a<br><pre>b</pre>\\<i>](/t)",
            id="backslash-break",
        ),
        pytest.param(
            f'<a href="/t">a<br><br>{_PRE}</a>', Markdown(), "[a  \n<br><pre>b</pre>](/t)", id="repeated-break"
        ),
        pytest.param(
            f'<a href="/t"><b>a<br></b>{_PRE}</a>', Markdown(), "[**a**<br><pre>b</pre>](/t)", id="break-ending-a-run"
        ),
        pytest.param(
            f'<a href="/t">a<br><i>{_PRE}</i></a>', Markdown(), "[a  \n*<pre>b</pre>*](/t)", id="break-before-a-run"
        ),
        pytest.param(
            f'<ul><li><a href="/t">a<br>{_PRE}</a></li></ul>', Markdown(), "- [a<br><pre>b</pre>](/t)", id="list-item"
        ),
        pytest.param(
            f'{"<ul><li>" * 7}<a href="/t">a<br>{_PRE}c{_PRE}</a>',
            Markdown(),
            "- \n  - \n    - \n      - \n        - \n          - \n            - [a<br><pre>b</pre>c<pre>b</pre>](/t)",
            id="break-record-spent",
        ),
        pytest.param(
            f'<a href="/t">a<br><sub>- </sub>{_PRE}&lt;i&gt;</a>',
            Markdown(),
            "[a  \n\\- <pre>b</pre>\\<i>](/t)",
            id="empty-run-dash-before-pre",
        ),
        pytest.param(
            f"<p>a<br>cd</p><table><tr><th>h</th></tr><tr><td>wxyz{_PRE}&lt;i&gt;</td></tr></table>",
            Markdown(),
            "a  \ncd\n\n| h |\n| --- |\n| wxyz<pre>b</pre>\\<i> |",
            id="break-in-another-buffer",
        ),
        pytest.param(
            f'<a href="/t">alpha betagamma {_PRE}&lt;i&gt;</a>',
            Markdown(wrapping=Markdown.Wrapping(width=12)),
            "[alpha\nbetagamma <pre>b</pre>\\<i>](/t)",
            id="wrapped-link",
        ),
        pytest.param(
            f"<h1>one twothreefour {_PRE}&lt;i&gt;</h1>",
            Markdown(headings=_SETEXT, wrapping=Markdown.Wrapping(width=12)),
            f"one\ntwothreefour <pre>b</pre>\\<i>\n{'=' * 33}",
            id="wrapped-heading",
        ),
        pytest.param(f"<h1>{_PRE}x&lt;i&gt;</h1>", Markdown(headings=_SETEXT), "# <pre>b</pre>x\\<i>", id="setext-h1"),
        pytest.param(f"<h2> {_PRE} #</h2>", Markdown(headings=_SETEXT), "## <pre>b</pre> \\#", id="setext-h2"),
        pytest.param(
            f"<h1><span><i>{_PRE}</i></span></h1>",
            Markdown(headings=_SETEXT, inline=Markdown.Inline(ignore_emphasis=True)),
            "# <pre>b</pre>",
            id="setext-nested",
        ),
        pytest.param(
            f"<p>a</p><blockquote><h1>{_PRE}</h1></blockquote>",
            Markdown(headings=_SETEXT),
            "a\n\n> # <pre>b</pre>",
            id="setext-in-block-quote",
        ),
        pytest.param(
            f"<h1>a {_PRE}</h1>", Markdown(headings=_SETEXT), "a <pre>b</pre>\n==============", id="setext-after-text"
        ),
        pytest.param(
            f"<h1><b>{_PRE}</b></h1>",
            Markdown(headings=_SETEXT),
            "**<pre>b</pre>**\n================",
            id="setext-in-a-run",
        ),
        pytest.param(
            f"<h1>a<i>{_PRE}</i></h1>",
            Markdown(headings=_SETEXT, converters={"i": lambda _element, text: text}),
            f"a{_LINE_START_SPAN}\n{'=' * 39}",
            id="setext-around-converter",
        ),
        pytest.param(
            f"<h1>News<div>{_PRE} &lt;i&gt;</div></h1>",
            Markdown(converters={"div": lambda _element, text: text}),
            f"# News {_LINE_START_SPAN} \\<i>",
            id="block-converter",
        ),
        pytest.param(
            f"<h1>News<div>z{_PRE} &lt;i&gt;</div></h1>",
            Markdown(converters={"div": lambda _element, text: text}),
            f"# News z{_LINE_START_SPAN} \\<i>",
            id="block-converter-after-text",
        ),
        pytest.param(
            f"<h1>News<i>{_PRE} &lt;i&gt;</i></h1>",
            Markdown(converters={"i": lambda _element, text: f"\n{text}"}),
            f"# News {_LINE_START_SPAN} \\<i>",
            id="converter-prepends-line-feed",
        ),
        pytest.param(
            f"<h1><i>{_PRE} &lt;i&gt;</i></h1>",
            Markdown(headings=_SETEXT, converters={"i": lambda _element, text: text}),
            f"{_LINE_START_SPAN} \\<i>\n{'=' * 43}",
            id="converter-starts-setext-heading",
        ),
        pytest.param(
            f'<a href="/t">a<br><x-c>b</x-c>{_PRE}&lt;i&gt;</a>',
            Markdown(converters={"x-c": lambda _element, _text: "\n"}),
            f"[a  \n {_LINE_START_SPAN}\\<i>](/t)",
            id="converter-line-feed-after-break",
        ),
        pytest.param(
            f'<a href="/t">a<br><x-c>b</x-c>{_PRE}&lt;i&gt;</a>',
            Markdown(converters={"x-c": lambda _element, _text: "\t"}),
            f"[a  \n\t{_LINE_START_SPAN}\\<i>](/t)",
            id="converter-tab-after-break",
        ),
        pytest.param(
            f'<a href="/t">a<x-c>b</x-c>{_PRE}&lt;i&gt;</a>',
            Markdown(converters={"x-c": lambda _element, _text: "z\n"}),
            "[az <pre>b</pre>\\<i>](/t)",
            id="converter-line-feed-in-link",
        ),
        pytest.param(
            f"<h1>a<x-c>b</x-c>{_PRE}&lt;i&gt;</h1>",
            Markdown(headings=_SETEXT, converters={"x-c": lambda _element, _text: "z\n"}),
            f"az <pre>b</pre>\\<i>\n{'=' * 19}",
            id="converter-line-feed-in-setext-heading",
        ),
    ],
)
def test_css_whitespace_inline_pre_never_opens_a_line(source: str, options: Markdown, expected: str) -> None:
    markdown: Final[str] = parse(source).to_markdown(options)
    assert markdown == expected
    # a line that starts with <pre is an HTML block, whose whole line is raw HTML (CommonMark 4.6)
    assert "<i>" not in MarkdownIt("commonmark").render(markdown)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<div style="white-space:pre-wrap"><span>one\ntwo</span></div>', id="ancestor-style"),
        pytest.param('<div style="white-space:pre-wrap"><p><span>one\ntwo</span></p></div>', id="inherited-style"),
        pytest.param("<pre><span>one\ntwo</span></pre>", id="pre-parent"),
    ],
)
def test_css_whitespace_selected_subtree(source: str) -> None:
    element: Final[Element | None] = parse(source).find("span")
    assert element is not None
    assert element.to_markdown() == "```\none\ntwo\n```"
