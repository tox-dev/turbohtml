from __future__ import annotations

import gc
import struct
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # runs a fixed argv in a child interpreter
import sys
import sysconfig
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, TypeVar

import pytest
from traced_bytes import PeakBytes, RetainedBytes
from work_steps import WorkSteps
from wpt_tree_corpus import WptHtmlTreeCorpus, load_wpt_html_tree

import turbohtml
from turbohtml import Element, Node, _html, parse  # ruff:ignore[import-private-name]  # work-step build hook

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_N = TypeVar("_N", bound=Node)

_FREE_THREADED: Final[bool] = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
_GIL_ENABLED_AT_START: Final[bool] = (
    sys._is_gil_enabled() if _FREE_THREADED else True  # ruff:ignore[private-member-access]  # CPython GIL API
)


@pytest.fixture(scope="session")
def wpt_html_tree_corpus() -> WptHtmlTreeCorpus:
    # Return the pinned WPT tree-construction corpus.
    return load_wpt_html_tree()


@pytest.fixture
def schema_stack_guard() -> Iterator[Callable[[int | str], None]]:  # pragma: no cover  # C coverage builds only
    setter = getattr(_html, "_coverage_schema_stack_guard", None)
    if setter is None:
        pytest.skip("requires C coverage instrumentation")
    try:
        yield setter
    finally:
        setter(0)


@pytest.fixture
def xslt_result_tree_bytes() -> Iterator[Callable[[int], None]]:  # pragma: no cover  # C coverage builds only
    setter = getattr(_html, "_coverage_xslt_result_tree_bytes", None)
    if setter is None:
        pytest.skip("requires C coverage instrumentation")
    try:
        yield setter
    finally:
        setter(0)


@pytest.fixture
def query_memo_limit() -> Iterator[int]:
    # The selector query memo limit for the test: a C coverage build lowers it so a test fills 2**15 entries rather than
    # 2**21, while other builds keep the default through a stand-in that converts the size as the hook does.
    setter: Callable[[int], object] = getattr(_html, "_coverage_query_memo_limit", lambda limit: limit.to_bytes(8))
    limit = _QUERY_MEMO_LIMITS[hasattr(_html, "_coverage_query_memo_limit")]
    with pytest.raises(OverflowError):
        setter(-1)
    setter(limit)
    try:
        yield limit
    finally:
        setter(0)


_QUERY_MEMO_LIMITS: Final[MappingProxyType[bool, int]] = MappingProxyType({False: 1 << 21, True: 1 << 15})


@pytest.fixture(scope="session")
def pointer_scale() -> int:
    # Limits charged in bytes hold entries of pointers and sizes, so a 32-bit build fits twice the entries of a 64-bit
    # one: multiplying an input's entries by this crosses such a limit on both
    return 8 // struct.calcsize("P")


def pytest_collection_finish() -> None:
    _freeze_survivors()


def _freeze_survivors() -> None:
    # The collected tests and the terminal reporter's per-test reports stay alive to the end of the run, millions of
    # tracked objects a full collection (each work_steps call starts with one) walked every time. Freezing what survives
    # a collection after collection and after each module leaves a collection only what the current module allocates;
    # the collection first gives every object one traversal before the collector stops looking at it.
    if sys.implementation.name == "cpython":  # pragma: cpython cover  # PyPy has no gc.freeze
        gc.collect()
        gc.freeze()


@pytest.hookimpl(trylast=True)  # after the runner tore down the fixtures scoped to the finished module
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> None:
    if nextitem is None or nextitem.path != item.path:
        _freeze_survivors()


@pytest.hookimpl(trylast=True)  # after the session-scoped fixtures tear down, still before xdist's workerfinished
def pytest_sessionfinish(session: pytest.Session) -> None:
    # Fail the run if a C extension silently re-enabled the GIL on a free-threaded build.
    #
    # ``_html`` declares ``Py_MOD_GIL_NOT_USED``; importing any extension that forgets that slot
    # flips the GIL back on and quietly masks every free-threaded race we test for (issue #84).
    # untestable without building a deliberately GIL-re-enabling extension to import mid-run
    if not _GIL_ENABLED_AT_START and (  # pragma: no cover
        sys._is_gil_enabled()  # ruff:ignore[private-member-access]  # CPython GIL API
    ):
        session.exitstatus = 1
    # Write the C coverage counters before xdist reports this worker finished: the controller SIGKILLs a worker
    # still exiting 10 s after teardown, and gcov otherwise writes only at exit.
    if (flush := getattr(_html, "_coverage_flush", None)) is not None:  # pragma: no cover  # -Db_coverage=true only
        flush()


@pytest.fixture(params=[1, 2, 4], ids=["ucs1", "ucs2", "ucs4"])
def storage_kind(request: pytest.FixtureRequest) -> int:
    # Forced input-buffer width for the private _tokenize_states hook.
    return request.param


@pytest.fixture(params=["", "ő", "🎉"], ids=["ucs1", "ucs2", "ucs4"])
def width_prefix(request: pytest.FixtureRequest) -> str:
    # Leading text that forces public-API input into each storage width.
    return request.param


@pytest.fixture
def with_hrefs() -> Callable[[str, list[tuple[int, int, int]]], list[tuple[int, int, int, str, None, bool]]]:
    # Widen (start, end, kind) rows to the scanner's span shape: its href per kind, no phone, its address answer.
    def widen(text: str, spans: list[tuple[int, int, int]]) -> list[tuple[int, int, int, str, None, bool]]:
        prefixes = {0: "http://", 1: "mailto:"}
        emails = {1, 5}
        return [
            (start, end, kind, prefixes.get(kind, "") + text[start:end], None, kind in emails)
            for start, end, kind in spans
        ]

    return widen


@pytest.fixture
def find() -> Callable[[str, str], Element]:
    # Parse html and return the first element matching selector (never None).
    def _find(html: str, selector: str) -> Element:
        element = parse(html).find(selector)
        assert element is not None, f"no <{selector}> in {html!r}"
        return element

    return _find


@pytest.fixture
def first_of_type() -> Callable[[str, type[_N]], _N]:
    # Parse html and return its first descendant of the given node type.
    def _first(html: str, node_type: type[_N]) -> _N:
        return next(node for node in parse(html).descendants if isinstance(node, node_type))

    return _first


@pytest.fixture
def work_steps() -> WorkSteps:
    # Count C loop steps through the work-step build's private counter.
    read = getattr(_html, "_work_steps", None)
    if read is None:  # pragma: no cover  # only release-build legs (scalar) lack it, and they run without coverage
        pytest.skip("needs the work-step build: meson setup -Dwork_steps=true")
    return WorkSteps(read=read)


@pytest.fixture
def retained_bytes() -> Iterator[RetainedBytes]:
    # tracemalloc is absent on PyPy, whose collector also reclaims objects on a different schedule
    tracing = pytest.importorskip("tracemalloc")
    tracing.start()
    try:
        yield RetainedBytes(tracing=tracing, package=f"{Path(turbohtml.__file__).parent}/*")
    finally:
        tracing.stop()


@pytest.fixture
def peak_bytes() -> PeakBytes:
    # tracemalloc totals every thread of a process, so the peak is read in a fresh interpreter with no other threads
    def measure(script: str, args: tuple[str, ...] = ()) -> int:
        pytest.importorskip("tracemalloc")
        run = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed argv, no shell
            [sys.executable, "-c", script, *args], capture_output=True, text=True, check=False
        )
        assert run.returncode == 0, run.stderr
        return int(run.stdout)

    return measure
