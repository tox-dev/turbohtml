from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest
from markdown_it import MarkdownIt

from turbohtml import Markdown, parse

if TYPE_CHECKING:
    from collections.abc import Callable

    from turbohtml import Element

_GFM: Final[MarkdownIt] = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
_SPAN_IMG: Final[str] = "<code>&lt;img src=x onerror=alert(1)&gt;</code>"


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
