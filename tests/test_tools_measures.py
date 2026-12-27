from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from traced_bytes import RetainedBytes
from work_steps import WorkSteps
from wpt_tree_corpus import load_wpt_html_tree

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from types import ModuleType


@pytest.fixture
def counter() -> _Counter:
    return _Counter()


class _Counter:
    # Stands in for the C core's per-thread step counter: each call adds its cost to it.
    def __init__(self) -> None:
        self.steps = 0

    def read(self) -> int:
        return self.steps

    def spend(self, cost: int) -> Callable[[], None]:
        def call() -> None:
            self.steps += cost

        return call


def test_work_steps_count_only_the_call(counter: _Counter) -> None:
    counter.steps = 100
    assert WorkSteps(read=counter.read)(counter.spend(7)) == 7


def test_assert_linear_accepts_linear_growth(counter: _Counter) -> None:
    WorkSteps(read=counter.read).assert_linear(lambda size: counter.spend(3 * size), (32, 64))
    assert counter.steps == 3 * (32 + 64)


@pytest.mark.parametrize(
    ("cost", "error"),
    [
        pytest.param(lambda size: size * size, "steps 1024 -> 4096 grow as n^2.00", id="quadratic"),
        pytest.param(lambda _size: 0, "no counted loop ran: the tick is not on this input's path", id="untouched"),
    ],
)
def test_assert_linear_rejects(counter: _Counter, cost: Callable[[int], int], error: str) -> None:
    with pytest.raises(AssertionError, match=re.escape(error)):
        WorkSteps(read=counter.read).assert_linear(lambda size: counter.spend(cost(size)), (32, 64))


def test_assert_within_accepts_a_call_inside_the_factor(counter: _Counter) -> None:
    WorkSteps(read=counter.read).assert_within(counter.spend(30), counter.spend(10), factor=3.0)
    assert counter.steps == 40


@pytest.mark.parametrize(
    ("spent", "baseline", "error"),
    [
        pytest.param(31, 10, "31 steps against 10 for the linear control", id="over"),
        pytest.param(5, 0, "the control ran no counted loop", id="idle-control"),
    ],
)
def test_assert_within_rejects(counter: _Counter, spent: int, baseline: int, error: str) -> None:
    with pytest.raises(AssertionError, match=re.escape(error)):
        WorkSteps(read=counter.read).assert_within(counter.spend(spent), counter.spend(baseline), factor=3.0)


@pytest.fixture
def tracing() -> Iterator[ModuleType]:
    # tracemalloc is absent on PyPy
    module = pytest.importorskip("tracemalloc")
    module.start()
    yield module
    module.stop()


def test_retained_bytes_counts_live_blocks_of_the_matching_files(tracing: ModuleType) -> None:
    retained = RetainedBytes(tracing=tracing, package="*/no-such-package/*")
    kept = bytearray(1 << 16)
    assert (retained(__file__) >= len(kept), retained()) == (True, 0)


def test_wpt_tree_corpus_reads_the_pinned_cases() -> None:
    corpus = load_wpt_html_tree()
    assert (bool(corpus["cases"]), sorted(corpus["fixture_counts"]) == sorted(corpus["files"])) == (True, True)
