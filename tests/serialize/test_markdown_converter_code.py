from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Final

import pytest
from markdown_it import MarkdownIt

from turbohtml import Markdown, parse

if TYPE_CHECKING:
    from collections.abc import Callable

    from work_steps import WorkSteps

    from turbohtml import Element

_GFM: Final[MarkdownIt] = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
_IMG: Final[str] = "<img src=x onerror=alert(1)>"
_SPAN_IMG: Final[str] = "<code>&lt;img src=x onerror=alert(1)&gt;</code>"
_CODED_IMG: Final[str] = "<code>&#60;img&#32;src&#61;x&#32;onerror&#61;alert&#40;1&#41;&#62;</code>"


def _wrap(before: str, after: str = "") -> Callable[[Element, str], str]:
    return lambda _element, text: f"{before}{text}{after}"


@pytest.mark.parametrize(
    ("html", "converters", "selector"),
    [
        pytest.param(
            "<blockquote><div><article><pre>a\n```</pre></article>"
            "<h2><s><code>|&lt;s&gt;x|</code></s></h2></div></blockquote>",
            {"article": _wrap("", "``` "), "s": _wrap("    <details>\n-->", "````x ")},
            "s",
            id="heading-after-quoted-result-ending-in-ticks",
        ),
        pytest.param(
            "<blockquote><div><article><pre>a\n```</pre></article>"
            "<h2><s><code>|&lt;s&gt;x|</code></s></h2></div></blockquote>",
            {"article": _wrap("<script>", "``` "), "s": _wrap("    <details>\n-->", "````x ")},
            "s",
            id="heading-after-quoted-script-ending-in-ticks",
        ),
        pytest.param(
            f"<p><s><code>``&lt;i&gt;x</code></s></p><p><b>{_SPAN_IMG}</b></p>",
            {"s": _wrap("<!--`--><span\n", "\t"), "b": _wrap("`-->[x](", "``")},
            "img",
            id="paragraph-after-open-tag",
        ),
        pytest.param(
            f"<ul><li><p><s><code>``&lt;i&gt;x</code></s></p><p><b>{_SPAN_IMG}</b></p></li></ul>",
            {"s": _wrap("<!--`--><span\n", "\t"), "b": _wrap("`-->[x](", "``")},
            "img",
            id="item-paragraph-after-open-tag",
        ),
        pytest.param(
            f"<ul><li><p><s><code>q</code></s></p><div><p><b>{_SPAN_IMG}</b></p></div></li></ul>",
            {"s": _wrap("<span\n", "\t"), "b": _wrap("`-->[x](", "``")},
            "img",
            id="item-block-after-open-tag",
        ),
        pytest.param(
            f"<blockquote><p><s><code>``&lt;i&gt;x</code></s></p><p><b>{_SPAN_IMG}</b></p></blockquote>",
            {"s": _wrap("<!--`--><span\n", "\t"), "b": _wrap("`-->[x](", "``")},
            "img",
            id="quote-paragraph-after-open-tag",
        ),
        pytest.param(
            "<ul><li><p>x</p></li></ul><p><code>&lt;u&gt;x\\</code>a</p>",
            {"p": _wrap(" | ~~~ a`b ")},
            "u",
            id="span-after-open-tick",
        ),
    ],
)
def test_code_span_in_result_after_fence_scan_stays_text(
    html: str, converters: dict[str, Callable[[Element, str], str]], selector: str
) -> None:
    markdown: Final[str] = parse(html).to_markdown(Markdown(converters=converters))
    assert parse(_GFM.render(markdown)).select(selector) == []


@pytest.mark.parametrize(
    ("html", "converters", "expected", "codes"),
    [
        pytest.param(f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("`", "`")}, f"`{_IMG}`", [_IMG], id="span"),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("```", " ```")}, f"```{_IMG} ```", [f"{_IMG} "], id="fence"
        ),
        pytest.param(
            "<p><kbd><code>a`b</code></kbd></p>", {"kbd": _wrap("```", "```")}, "```a`b```", ["a`b"], id="tick-in-code"
        ),
        pytest.param(
            "<p><kbd><code>a\\</code></kbd></p>", {"kbd": _wrap("`", "`")}, "`a\\`", ["a\\"], id="backslash-in-code"
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>",
            {"kbd": _wrap("`\\", "`")},
            f"`\\{_IMG}`",
            [f"\\{_IMG}"],
            id="backslash-before",
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG} and <code>b</code></kbd></p>",
            {"kbd": _wrap("`", "`")},
            f"`{_IMG} and b`",
            [f"{_IMG} and b"],
            id="two-spans",
        ),
        pytest.param(
            f"<p><kbd><code>a``b</code> x {_SPAN_IMG}</kbd></p>",
            {"kbd": _wrap("`", "`")},
            f"`a``b x {_IMG}`",
            [f"a``b x {_IMG}"],
            id="tick-run-in-code",
        ),
        pytest.param(
            f"<p><kbd><code>`</code> {_SPAN_IMG}</kbd></p>",
            {"kbd": _wrap("`", "`")},
            f"`<code>&#96;</code> {_IMG}`",
            [f"<code>&#96;</code> {_IMG}"],
            id="tick-code-keeps-references",
        ),
        pytest.param(
            f"<p><kbd><code>`</code> <code>a\\</code> {_SPAN_IMG}</kbd></p>",
            {"kbd": _wrap("`", "`")},
            f"`<code>&#96;</code> <code>a&#92;</code> {_IMG}`",
            [f"<code>&#96;</code> <code>a&#92;</code> {_IMG}"],
            id="backslash-code-keeps-references",
        ),
        pytest.param(
            "<p><kbd><code>a\n&lt;b&gt;</code></kbd></p>", {"kbd": _wrap("`", "`")}, "`a <b>`", ["a <b>"], id="newline"
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("`", "`\\")}, f"`{_IMG}`\\\\", [_IMG], id="backslash-ends"
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("\\a `", "`")}, f"\\a `{_IMG}`", [_IMG], id="escaping-none"
        ),
        pytest.param(
            f"<p><kbd><u>{_SPAN_IMG}</u></kbd></p>",
            {"kbd": _wrap("`", "`"), "u": _wrap("")},
            f"`{_IMG}`",
            [_IMG],
            id="nested-result",
        ),
        pytest.param(
            f"<ul><li><kbd>{_SPAN_IMG}</kbd></li></ul>", {"kbd": _wrap("`", "`")}, f"- `{_IMG}`", [_IMG], id="item"
        ),
        pytest.param(
            f"<h2><kbd>{_SPAN_IMG}</kbd></h2>", {"kbd": _wrap("`", "`")}, f"## `{_IMG}`", [_IMG], id="heading"
        ),
        pytest.param(
            f"<p><a href='/u'><kbd>{_SPAN_IMG}</kbd></a></p>",
            {"kbd": _wrap("`", "`")},
            f"[`{_IMG}`](/u)",
            [_IMG],
            id="link-text",
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd><kbd><code>b</code></kbd></p>",
            {"kbd": _wrap("`", "`")},
            f"`{_IMG}`<!---->`b`",
            [_IMG, "b"],
            id="next-result-ticked",
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd><i>b</i></p>",
            {"kbd": _wrap("`", "`"), "i": _wrap("`")},
            f"`{_IMG}`<!---->`b",
            [_IMG],
            id="next-result-opens-run",
        ),
    ],
)
def test_converter_code_span_holds_code_as_written(
    html: str, converters: dict[str, Callable[[Element, str], str]], expected: str, codes: list[str]
) -> None:
    result: Final[str] = parse(html).to_markdown(Markdown(converters=converters))
    shown: Final[list[str]] = [code.text for code in parse(_GFM.render(result)).select("code")]
    assert (result, shown) == (expected, codes)


@pytest.mark.parametrize(
    ("html", "converters", "expected"),
    [
        pytest.param(
            f"<table><tr><th>h</th></tr><tr><td><kbd>{_SPAN_IMG}</kbd></td></tr></table>",
            {"kbd": _wrap("`", "`")},
            f"| h |\n| --- |\n| `{_CODED_IMG}` |",
            id="cell",
        ),
        pytest.param(
            "<p><kbd><code>a|&lt;i&gt;</code></kbd></p>",
            {"kbd": _wrap("`", "`")},
            "`<code>a&#124;&#60;i&#62;</code>`",
            id="pipe-in-code",
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("x\n`", "`")}, f"x\n`{_CODED_IMG}`", id="line-break-before"
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("a]`", "`")}, f"a]`{_CODED_IMG}`", id="bracket-before"
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("a|`", "`")}, f"a|`{_CODED_IMG}`", id="pipe-before"
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("`", "]`")}, f"`{_CODED_IMG}]`", id="bracket-after"
        ),
        pytest.param(f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("``", "`")}, f"``{_CODED_IMG}`", id="unclosed"),
        pytest.param(f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("`", "``")}, f"`{_CODED_IMG}``", id="tick-after"),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("\\``", "`")}, f"\\``{_CODED_IMG}`", id="escaped-tick"
        ),
        pytest.param(
            f"<p><kbd>{_SPAN_IMG}</kbd></p>",
            {"kbd": _wrap("`" * 17, "`" * 17)},
            f"{'`' * 17}{_CODED_IMG}{'`' * 17}",
            id="long-run",
        ),
        pytest.param(
            f"<p><i>q</i><kbd>{_SPAN_IMG}</kbd></p>",
            {"i": _wrap("`", "`"), "kbd": _wrap("x`", "`")},
            f"`q`x`{_CODED_IMG}`",
            id="after-result-tick",
        ),
        pytest.param(
            f"<p><kbd><u>{_SPAN_IMG}</u></kbd></p>",
            {"kbd": _wrap("`", "`"), "u": _wrap("a`", "`")},
            f"`a`{_CODED_IMG}``",
            id="nested-result-ticked",
        ),
        pytest.param(f"<p><kbd>a &lt; {_SPAN_IMG}</kbd></p>", {"kbd": _wrap("`", "`")}, f"`a < {_CODED_IMG}`", id="lt"),
        pytest.param(
            f"<p><kbd>a ] {_SPAN_IMG}</kbd></p>", {"kbd": _wrap("`", "`")}, f"`a \\] {_CODED_IMG}`", id="bracket"
        ),
        pytest.param(f"<p><kbd>a | {_SPAN_IMG}</kbd></p>", {"kbd": _wrap("`", "`")}, f"`a | {_CODED_IMG}`", id="pipe"),
        pytest.param(
            f"<p><kbd>a<br>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("`", "`")}, f"`a  \n{_CODED_IMG}`", id="line-break"
        ),
        pytest.param(f"<p><kbd>{_SPAN_IMG}</kbd></p>", {"kbd": _wrap("`x` ")}, f"`x` {_CODED_IMG}", id="after-span"),
        pytest.param(
            f"<p><kbd><code>a`b`c</code> {_SPAN_IMG}</kbd></p>",
            {"kbd": _wrap("`x` ")},
            f"`x` <code>a&#96;b&#96;c</code> {_CODED_IMG}",
            id="tick-code-after-span",
        ),
        pytest.param(
            f"<p><kbd><code>`</code> {_SPAN_IMG}</kbd></p>",
            {"kbd": _wrap("``", "`")},
            f"``<code>&#96;</code> {_CODED_IMG}`",
            id="tick-code-unclosed",
        ),
        pytest.param(
            f"<p><i>q</i> <kbd>{_SPAN_IMG}</kbd></p>",
            {"i": _wrap("`"), "kbd": _wrap("`", "`")},
            "`q `<code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code>`",
            id="after-open-run",
        ),
        pytest.param(
            f"<div><i>q</i><kbd>{_SPAN_IMG}</kbd></div>",
            {"i": lambda _element, _text: "[r]: /u ", "kbd": _wrap("`", "`")},
            f"[r]: /u `{_CODED_IMG}`",
            id="after-definition",
        ),
        pytest.param(
            f"<p><i>q</i><kbd>{_SPAN_IMG}</kbd></p>",
            {"i": lambda _element, _text: "[a](/u 't", "kbd": _wrap("`", "`")},
            "[a](/u 't`<code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code>`",
            id="after-open-title",
        ),
        pytest.param(
            f"<p><i>q</i><a href='/v'><kbd>{_SPAN_IMG}</kbd></a></p>",
            {"i": lambda _element, _text: "[a](/u ", "kbd": _wrap("`", "`")},
            "[a](/u [`<code>\\<img src\\=x onerror\\=alert\\(1\\)\\></code>`](/v)",
            id="link-in-open-destination",
        ),
    ],
)
def test_converter_code_span_keeps_references(
    html: str, converters: dict[str, Callable[[Element, str], str]], expected: str
) -> None:
    assert parse(html).to_markdown(Markdown(converters=converters)) == expected


def test_converter_code_spans_steps_grow_linearly(work_steps: WorkSteps) -> None:
    markdown: Final[Markdown] = Markdown(converters={"kbd": _wrap("`", "`")})
    work_steps.assert_linear(
        lambda count: partial(parse(f"<p><kbd>{f'{_SPAN_IMG} ' * count}</kbd></p>").to_markdown, markdown), (100, 400)
    )
