from __future__ import annotations

import gc
from functools import partial
from itertools import product
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import Markdown, parse

if TYPE_CHECKING:
    from collections.abc import Iterator

    from work_steps import WorkSteps

    from turbohtml import Document, Element

_CHARACTERS: Final[str] = "`~*_[]()<>!#-+=|\\&:'\" \t\n"
_RESULTS: Final[tuple[str, ...]] = (
    *_CHARACTERS,
    *(first + second for first, second in product(_CHARACTERS, repeat=2)),
    *("``", "~~~", "```", "<a", "<!--", "](", "![a](", "> ", "- ", "1. ", "\n\n", "&amp", "<div>", "</div>", "<pre>"),
)


@pytest.fixture
def collector_held() -> Iterator[None]:
    # the table takes thousands of counts, which one collection per count (WorkSteps.__call__) would dominate
    gc.collect()
    gc.disable()
    yield
    gc.enable()


@pytest.mark.parametrize(
    "host",
    [
        pytest.param("<p>{}</p>", id="paragraph"),
        pytest.param("<ul><li>{}</li></ul>", id="item"),
        pytest.param("<blockquote><p>{}</p></blockquote>", id="quote"),
        pytest.param("<table><tr><td>{}</td></tr></table>", id="cell"),
        pytest.param("<h2>{}</h2>", id="heading"),
        pytest.param("<p><a href='/x'>{}</a></p>", id="link"),
    ],
)
@pytest.mark.parametrize("width", [pytest.param(0, id="unwrapped"), pytest.param(20, id="wrapped")])
@pytest.mark.usefixtures("collector_held")
def test_consecutive_converter_results_steps_grow_linearly(work_steps: WorkSteps, host: str, width: int) -> None:
    # each result is read on its own, however long the line that the results before it built
    counts = {result: _steps(work_steps, host, width, result) for result in _RESULTS}
    assert {result: (small, large) for result, (small, large) in counts.items() if large > 2.3 * small} == {}


def _steps(work_steps: WorkSteps, host: str, width: int, result: str) -> tuple[int, int]:
    markdown = Markdown(converters={"u": lambda _element, _text: result}, wrapping=Markdown.Wrapping(width=width))
    small, large = (_count(work_steps, parse(host.format("<u></u>" * count)), markdown) for count in (100, 200))
    return small, large


def _count(work_steps: WorkSteps, document: Document, markdown: Markdown) -> int:
    before = work_steps.read()
    document.to_markdown(markdown)
    return work_steps.read() - before


@pytest.mark.parametrize("depth", [1, 2, 4, 8])
@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param("{}", id="pass-through"),
        pytest.param("\n\n{}", id="blank-line"),
        pytest.param("[a]({}", id="opens-link"),
        pytest.param("{})", id="closes-link"),
        pytest.param("```\n{}", id="fence"),
        pytest.param("> {}", id="quote"),
        pytest.param("    {}", id="indent"),
        pytest.param("<div>{}", id="html"),
    ],
)
@pytest.mark.parametrize(
    "host",
    [pytest.param("<p>{}</p>", id="siblings"), pytest.param("<p><s>{}</s></p>", id="one-wrapper")],
)
@pytest.mark.usefixtures("collector_held")
def test_nested_converter_results_steps_grow_linearly(work_steps: WorkSteps, depth: int, wrap: str, host: str) -> None:
    # every level finds its children's text in its result once, so the document text a result holds is traced in steps
    # that grow with the depth, not with the results before it
    unit = f"{'<s>' * depth}<u></u>x){'</s>' * depth}"
    markdown = Markdown(converters={"s": lambda _element, text: wrap.format(text), "u": lambda _element, _text: "[a]("})
    small, large = (_count(work_steps, parse(host.format(unit * count)), markdown) for count in (100, 200))
    assert large <= 2.3 * small


@pytest.mark.parametrize(
    "result",
    [pytest.param(" ", id="space"), pytest.param("\t", id="tab"), pytest.param(" \t ", id="mixed")],
)
@pytest.mark.parametrize(
    "host",
    [
        pytest.param("<p>{}</p>", id="paragraph"),
        pytest.param("<ul><li>{}</li></ul>", id="item"),
        pytest.param("<ol><li>{}</li></ol>", id="ordered-item"),
        pytest.param("<blockquote><p>{}</p></blockquote>", id="quote"),
        pytest.param("<blockquote><ul><li>{}</li></ul></blockquote>", id="nested"),
    ],
)
def test_whitespace_converter_results_steps_grow_linearly(work_steps: WorkSteps, host: str, result: str) -> None:
    # whitespace alone settles no line head, so each result reads the line on from the same head
    markdown = Markdown(converters={"u": lambda _element, _text: result})
    work_steps.assert_linear(
        lambda count: partial(parse(host.format("<u></u>" * count)).to_markdown, markdown), (500, 2000)
    )


_LABEL_RESULTS: Final[MappingProxyType[str, str]] = MappingProxyType({
    "o": "[a\n",
    "c": "]: ",
    "e": "\\",
    "b": "]",
    "s": ": ",
})


@pytest.mark.parametrize(
    ("lead", "unit"),
    [
        pytest.param("", "x<c></c>", id="no-label"),
        pytest.param("<o></o>", "x<c></c>", id="open-label"),
        pytest.param("", "x<e></e><c></c>", id="trailing-backslash"),
        pytest.param("<o></o>", "x<b></b><s></s>", id="bracket-then-colon"),
    ],
)
def test_label_closing_converter_results_steps_grow_linearly(work_steps: WorkSteps, lead: str, unit: str) -> None:
    # a result that closes a label looks back over the paragraph for its `[` only as far as the `]` the one before it
    # put down
    markdown = Markdown(converters={tag: partial(_label_result, text) for tag, text in _LABEL_RESULTS.items()})
    work_steps.assert_linear(
        lambda count: partial(parse(f"<p>{lead}{'y ' * count}{unit * count}</p>").to_markdown, markdown), (500, 2000)
    )


def _label_result(text: str, _element: Element, _content: str) -> str:
    return text


@pytest.mark.parametrize(
    "lead",
    [
        pytest.param("[a", id="label-open"),
        pytest.param("x", id="no-label"),
        pytest.param("-[a", id="label-after-dash"),
    ],
)
@pytest.mark.parametrize(
    "code",
    [pytest.param("]: y", id="closer"), pytest.param("q", id="plain")],
)
def test_code_spans_after_result_label_steps_grow_linearly(work_steps: WorkSteps, lead: str, code: str) -> None:
    # every span that could end the label looks back a bounded stretch for its `[`, however many spans came before
    markdown = Markdown(converters={"v": lambda _element, _text: lead})
    work_steps.assert_linear(
        lambda count: partial(parse(f"<p><v>a</v>{f'<code>{code}</code> ' * count}</p>").to_markdown, markdown),
        (500, 2000),
    )


@pytest.mark.parametrize("wrap", [pytest.param("{}", id="identity"), pytest.param("[b{}", id="label")])
def test_converted_code_spans_after_result_label_steps_grow_linearly(work_steps: WorkSteps, wrap: str) -> None:
    # a span in a converted element looks back only through that element's own text, however deep it sits
    markdown = Markdown(converters={"v": lambda _element, _text: "[a", "w": lambda _element, text: wrap.format(text)})
    work_steps.assert_linear(
        lambda count: partial(
            parse(f"<p><v>a</v>{'<w>' * count}{'<code>]: y</code> ' * count}{'</w>' * count}</p>").to_markdown,
            markdown,
        ),
        (500, 2000),
    )


_WORDS: Final[str] = "<code>]: x</code> wwwwwwwwwwwwwwwwwwww " * 1000
_BREAKS: Final[str] = "<code>]: x</code><br>" * 1000
_RESULT_LABEL: Final[Markdown] = Markdown(converters={"v": lambda _element, _text: "[a"})
_WRAPPED: Final[Markdown] = Markdown(wrapping=Markdown.Wrapping(width=20))


@pytest.mark.parametrize(
    ("html", "markdown"),
    [
        pytest.param(f"<p><v>a</v>{_WORDS}</p>", _RESULT_LABEL, id="result-label"),
        pytest.param(f"<p><v>a</v>{_BREAKS}</p>", _RESULT_LABEL, id="result-label-lines"),
        pytest.param(f"<p><a href='/u'>{_BREAKS}</a></p>", Markdown(), id="link-label-lines"),
        pytest.param(f"<p><a href='/u'>{_WORDS}</a></p>", _WRAPPED, id="link-label-wrapped"),
        pytest.param(f"<p><a href='/u'>{_BREAKS}</a></p>", _WRAPPED, id="link-label-wrapped-lines"),
    ],
)
def test_code_spans_in_an_open_label_steps_stay_per_span(work_steps: WorkSteps, html: str, markdown: Markdown) -> None:
    # a span whose label is still open reads back only to where the span before it read from, so the spans that went
    # raw before it, their `]` escaped, are not read again up to the 1,024-character reach
    assert work_steps(partial(parse(html).to_markdown, markdown)) < 128_000
