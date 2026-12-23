from __future__ import annotations

import gc
from itertools import product
from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import Markdown, parse

if TYPE_CHECKING:
    from collections.abc import Iterator

    from work_steps import WorkSteps

    from turbohtml import Document

_CHARACTERS: Final[str] = "`~*_[]()<>!#-+=|\\&:'\" \t\n"
_RESULTS: Final[tuple[str, ...]] = (
    *_CHARACTERS,
    *(first + second for first, second in product(_CHARACTERS, repeat=2)),
    *("``", "~~~", "```", "<a", "<!--", "](", "![a](", "> ", "- ", "1. ", "\n\n", "&amp", "<div>", "</div>", "<pre>"),
    *('[a](b "', "[a](<b", "[a](\n> ", "[a](\n  "),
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
@pytest.mark.parametrize("between", [pytest.param("", id="adjacent"), pytest.param("y", id="text-between")])
@pytest.mark.usefixtures("collector_held")
def test_consecutive_converter_results_steps_grow_linearly(
    work_steps: WorkSteps, host: str, width: int, between: str
) -> None:
    # each result is read on its own, however long the line that the results before it built
    counts = {result: _steps(work_steps, host, f"<u></u>{between}", width, result) for result in _RESULTS}
    assert {result: (small, large) for result, (small, large) in counts.items() if large > 2.3 * small} == {}


def _steps(work_steps: WorkSteps, host: str, unit: str, width: int, result: str) -> tuple[int, int]:
    markdown = Markdown(converters={"u": lambda _element, _text: result}, wrapping=Markdown.Wrapping(width=width))
    small, large = (_count(work_steps, parse(host.format(unit * count)), markdown) for count in (100, 200))
    return small, large


def _count(work_steps: WorkSteps, document: Document, markdown: Markdown) -> int:
    before = work_steps.read()
    document.to_markdown(markdown)
    return work_steps.read() - before
