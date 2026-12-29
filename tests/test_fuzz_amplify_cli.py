from __future__ import annotations

import gc
import json
import os
import time
from contextlib import nullcontext
from functools import partial
from multiprocessing.process import BaseProcess
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Final

import pytest
from amplify_seam import SeamProcess, build_probe, charging, linear_cost, quadratic_cost
from fuzz import amplify
from fuzz.amplify import TARGETS, Bound, Shape, Target, alphabet, load_regressions, main, score

from turbohtml import HTMLParseError

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture

_SHAPE: Final[Shape] = Shape(kind="repeat", left="ab")

pytestmark: Final[pytest.MarkDecorator] = pytest.mark.skipif(
    not hasattr(time, "thread_time"), reason="the amplifier times calls on the per-thread CPU clock, which NetBSD lacks"
)


@pytest.fixture
def clock(mocker: MockerFixture) -> list[float]:
    now = [0.0]
    mocker.patch("time.thread_time", autospec=True, side_effect=lambda: now[0])
    mocker.patch("fuzz.amplify._watchdog", autospec=True, return_value=nullcontext())
    return now


@pytest.fixture
def controls(mocker: MockerFixture, clock: list[float]) -> None:
    # main's blind-scorer gate times these two before every run; a clock they do not advance would never end a sample,
    # so each still runs its own loop and then charges the fake clock
    for name, cost in (("_quadratic_control", quadratic_cost), ("_linear_control", linear_cost)):
        mocker.patch(f"fuzz.amplify.{name}", autospec=True, side_effect=_charged(getattr(amplify, name), clock, cost))


def _charged(control: Callable[[str], None], clock: list[float], cost: Callable[[int], float]) -> Callable[[str], None]:
    def run(text: str) -> None:
        control(text)
        clock[0] += cost(len(text))

    return run


@pytest.fixture
def install_probe(mocker: MockerFixture, clock: list[float]) -> Callable[[Callable[[list[float]], Target]], None]:
    return lambda build: mocker.patch.dict(TARGETS, {"probe": build(clock)})


def _tenfold(clock: list[float]) -> Callable[[str], str]:
    def run(text: str) -> str:
        clock[0] += linear_cost(len(text))
        return text * 10

    return run


def test_score_flags_a_quadratic_run(clock: list[float]) -> None:
    assert score(charging(clock, quadratic_cost), _SHAPE).super_linear is True


@pytest.mark.usefixtures("controls")
def test_regressions_pass_a_linear_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], install_probe: Callable[[Callable[[list[float]], Target]], None]
) -> None:
    install_probe(lambda clock: Target(run=charging(clock, linear_cost), sources=()))
    code = main(["regressions", "--file", str(_rows(tmp_path, "probe", {"kind": "repeat", "left": "a<?"}))])
    assert (code, capsys.readouterr().out.splitlines()[-1]) == (0, "1 regression rows scored, 0 failed")


def _rows(tmp_path: Path, target: str, shape: dict[str, str]) -> Path:
    row = {"name": "row", "source": "s", "targets": [target], "shape": shape}
    (path := tmp_path / "rows.json").write_text(json.dumps([row]), encoding="utf-8")
    return path


@pytest.mark.usefixtures("controls")
@pytest.mark.parametrize(
    ("target", "verdict"),
    [
        pytest.param(
            lambda clock: Target(run=charging(clock, quadratic_cost), sources=()),
            ": super-linear",
            id="slope",
        ),
        pytest.param(
            lambda clock: Target(run=_tenfold(clock), sources=(), bound=Bound(slope=2.0, offset=0)),
            ": linear, output over bound",
            id="output",
        ),
    ],
)
def test_regressions_fail_a_row(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    install_probe: Callable[[Callable[[list[float]], Target]], None],
    target: Callable[[list[float]], Target],
    verdict: str,
) -> None:
    install_probe(target)
    code = main(["regressions", "--file", str(_rows(tmp_path, "probe", {"kind": "repeat", "left": "ab"}))])
    first = capsys.readouterr().out.splitlines()[0]
    assert (code, first.startswith("row [probe] growth "), first.endswith(verdict)) == (1, True, True)


@pytest.mark.usefixtures("controls")
def test_search_keeps_the_seed_and_inputs_out_of_the_log(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], install_probe: Callable[[Callable[[list[float]], Target]], None]
) -> None:
    marker = tmp_path / "marker"
    install_probe(partial(build_probe, "quadratic", marker=marker))
    code = main(
        ["search", "--shapes", "2", "--target", "probe", "--rng-seed", "918273645", "--crash-dir", str(tmp_path)],
        process=partial(SeamProcess, kind="quadratic", marker=marker),
    )
    out, err = capfd.readouterr()
    summary = [line.split(",")[0] for line in out.splitlines() if line.startswith("search: ")]
    findings = [line for line in out.splitlines() if line.startswith("FINDING ")]
    crashes = list(tmp_path.glob("crash-*.json"))
    assert (code, summary, len(findings), len(crashes), "918273645" in out + err) == (
        1,
        ["search: 2 shapes over 1 targets"],
        2,
        2,
        False,
    )


@pytest.mark.usefixtures("controls")
def test_search_restarts_a_dead_worker_and_stops_at_the_cap(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], install_probe: Callable[[Callable[[list[float]], Target]], None]
) -> None:
    marker = tmp_path / "marker"
    install_probe(partial(build_probe, "crash-once", marker=marker))
    code = main(
        ["search", "--shapes", "2", "--target", "probe", "--rng-seed", "918273645", "--crash-dir", str(tmp_path)],
        process=partial(SeamProcess, kind="crash-once", marker=marker),
    )
    summary = [line.split(",")[0] for line in capfd.readouterr().out.splitlines() if line.startswith("search: ")]
    records = [json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.glob("crash-*.json")]
    aborts = [(record["finding"], record["exitcode"], record["log"]) for record in records]
    assert (code, summary, aborts) == (
        1,
        ["search: 1 shapes over 1 targets"],
        [("abort", 1, "crash-worker-0.log")],
    )


@pytest.mark.usefixtures("controls")
def test_search_stops_when_its_budget_is_spent(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    code = main(["search", "--minutes", "0", "--target", "url", "--crash-dir", str(tmp_path)])
    summary = [line for line in capfd.readouterr().out.splitlines() if line.startswith("search: ")]
    assert (code, summary) == (0, ["search: 0 shapes over 0 targets, 0 capped slope(s), 0 finding(s)"])


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        pytest.param("0", "must be at least 1", id="zero"),
        pytest.param("-3", "must be at least 1", id="negative"),
        pytest.param("x", "invalid _shape_count value", id="text"),
    ],
)
def test_search_rejects_a_bad_shape_count(value: str, reason: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        main(["search", "--shapes", value])
    assert (error.value.code, reason in capsys.readouterr().err) == (2, True)


def test_seam_process_installs_the_probe_and_clock_in_the_worker(tmp_path: Path) -> None:
    observed: list[float] = []

    def observe(*_: object) -> None:
        TARGETS["probe"].run("a" * 1024)
        observed.append(time.thread_time())

    SeamProcess(kind="quadratic", marker=tmp_path / "marker", target=observe, args=()).run()
    assert observed == [pytest.approx(quadratic_cost(1024))]


@pytest.mark.parametrize(
    ("costs", "blind"),
    [
        pytest.param((linear_cost, linear_cost), "a quadratic control scored growth", id="quadratic-hidden"),
        pytest.param((quadratic_cost, quadratic_cost), "a linear control scored growth", id="linear-inflated"),
    ],
)
def test_main_refuses_a_blind_scorer(
    mocker: MockerFixture,
    clock: list[float],
    capsys: pytest.CaptureFixture[str],
    costs: tuple[Callable[[int], float], Callable[[int], float]],
    blind: str,
) -> None:
    mocker.patch("fuzz.amplify._quadratic_control", autospec=True, side_effect=charging(clock, costs[0]))
    mocker.patch("fuzz.amplify._linear_control", autospec=True, side_effect=charging(clock, costs[1]))
    code = main(["search", "--shapes", "1"])
    assert (code, capsys.readouterr().err.startswith(f"BLIND SCORER: {blind} ")) == (2, True)


@pytest.mark.usefixtures("controls")
def test_regressions_note_a_call_cut_short(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], install_probe: Callable[[Callable[[list[float]], Target]], None]
) -> None:
    install_probe(lambda clock: Target(run=charging(clock, _constant_cost), sources=()))
    code = main(["regressions", "--file", str(_rows(tmp_path, "probe", {"kind": "repeat", "left": "ab"}))])
    first = capsys.readouterr().out.splitlines()[0]
    # a call past the limit at the first size leaves no doubling to grow over, which counts as super-linear
    assert (code, first.endswith(": super-linear, cut short by a call over 0.5 s")) == (1, True)


def _constant_cost(_size: int) -> float:
    return 1.0


def test_score_keeps_a_paused_collector_paused(clock: list[float]) -> None:
    gc.disable()
    try:
        score(charging(clock, linear_cost), _SHAPE)
        paused = not gc.isenabled()
    finally:
        gc.enable()
    assert paused is True


_COMMITTED: Final[Path] = Path(__file__).parents[1] / "tools" / "fuzz" / "amplify_regressions.json"


@pytest.mark.parametrize("name", sorted(TARGETS))
def test_every_target_scores_a_shape_of_its_own_literals(clock: list[float], name: str) -> None:
    run = TARGETS[name].run

    def charged(text: str) -> str | None:
        clock[0] += 0.001
        return run(text)

    def direct(text: str) -> int | None:
        try:
            output = run(text)
        except (ValueError, HTMLParseError, RecursionError):
            return None
        return None if output is None else len(output)

    shape, base = _sample(name)
    result = score(charged, shape, base)
    assert (result.too_long, result.outputs) == (False, tuple(direct(shape.render(base << step)) for step in range(4)))


def _sample(name: str) -> tuple[Shape, int]:
    # The committed regression row for the target, or a shape of its first literals when it has none.
    row = next((row for row in load_regressions(_COMMITTED) if row.target == name), None)
    if row is None:
        return Shape(kind="repeat", left="".join(alphabet(TARGETS[name].sources)[:4])), 256
    return row.shape, row.base


@pytest.mark.usefixtures("controls")
@pytest.mark.parametrize(
    ("target", "records"),
    [
        pytest.param(
            lambda clock: Target(run=charging(clock, quadratic_cost), sources=("url/*.c",)),
            {"super-linear"},
            id="super-linear",
        ),
        pytest.param(
            lambda clock: Target(run=_tenfold(clock), sources=("url/*.c",), bound=Bound(slope=2.0, offset=0)),
            {"output"},
            id="output",
        ),
        pytest.param(
            lambda clock: Target(run=charging(clock, linear_cost), sources=("url/*.c",)), set[str](), id="linear"
        ),
    ],
)
def test_search_worker_records_each_finding(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    install_probe: Callable[[Callable[[list[float]], Target]], None],
    target: Callable[[list[float]], Target],
    records: set[str],
) -> None:
    install_probe(target)
    code = main(["search", "--shapes", "40", "--target", "probe", "--crash-dir", str(tmp_path)], process=_InlineProcess)
    found = {json.loads(path.read_text(encoding="utf-8"))["finding"] for path in tmp_path.glob("crash-*.json")}
    summary = [line.split(",")[0] for line in capfd.readouterr().out.splitlines() if line.startswith("search: ")]
    assert (code, found, summary) == (len(records), records, ["search: 40 shapes over 1 targets"])


class _InlineProcess(BaseProcess):
    # Run the search worker in this process instead of a spawned one, keeping its exit code
    _code: int | None = None

    @property
    def exitcode(self) -> int | None:
        return self._code

    def start(self) -> None:
        # the search worker always leaves through sys.exit, as a spawned process does; it points stderr at its log,
        # which a spawned process gives back on exit, so stderr returns here or Windows keeps the log open and locked
        stderr = os.dup(2)
        try:
            self.run()
        except SystemExit as exit_:
            self._code = exit_.code if isinstance(exit_.code, int) else 1
        finally:
            os.dup2(stderr, 2)
            os.close(stderr)

    def join(self, timeout: float | None = None) -> None:  # ruff:ignore[unused-self, unused-method-parameter]  # BaseProcess.join; the worker already ran
        return


@pytest.mark.usefixtures("controls")
def test_search_trims_each_drawn_piece_to_the_limit(
    mocker: MockerFixture,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    install_probe: Callable[[Callable[[list[float]], Target]], None],
) -> None:
    mocker.patch("fuzz.amplify.alphabet", autospec=True, return_value=("x" * 32,))
    install_probe(lambda clock: Target(run=charging(clock, quadratic_cost), sources=()))
    main(["search", "--shapes", "20", "--target", "probe", "--crash-dir", str(tmp_path)], process=_InlineProcess)
    shapes = [json.loads(path.read_text(encoding="utf-8"))["shape"] for path in tmp_path.glob("crash-*.json")]
    pieces = {len(shape[field].encode()) for shape in shapes for field in ("left", "middle", "right", "head", "tail")}
    capfd.readouterr()
    # identical draws share one record, so only the longest piece is pinned
    assert max(pieces) == 128


@pytest.mark.usefixtures("controls")
def test_search_stops_after_an_abort_that_spent_the_budget(
    mocker: MockerFixture,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    install_probe: Callable[[Callable[[list[float]], Target]], None],
) -> None:
    now = [0.0]
    # only the search's own clock moves, so the thread_time clock and other threads keep theirs
    mocker.patch("fuzz.amplify.time", SimpleNamespace(monotonic=lambda: now[0], thread_time=time.thread_time))

    def hang(_text: str) -> None:
        now[0] += 3600
        raise SystemExit(1)

    install_probe(lambda _clock: Target(run=hang, sources=("url/*.c",)))
    code = main(["search", "--minutes", "1", "--target", "probe", "--crash-dir", str(tmp_path)], process=_InlineProcess)
    records = [json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.glob("crash-*.json")]
    assert (code, [(record["finding"], record["exitcode"]) for record in records], capfd.readouterr().err) == (
        1,
        [("abort", 1)],
        "",
    )


def test_crash_once_probe_exits_on_its_first_call_only(tmp_path: Path) -> None:
    clock = [0.0]
    probe = build_probe("crash-once", clock, tmp_path / "marker")
    with pytest.raises(SystemExit):
        probe.run("a")
    probe.run("a" * 1024)
    assert clock[0] == pytest.approx(linear_cost(1024))
