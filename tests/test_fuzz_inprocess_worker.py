from __future__ import annotations

import hashlib
import sys
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol

import pytest
from fuzz._targets import main  # ruff:ignore[import-private-name]  # the in-process worker fuzz.py runs as a script

import turbohtml
from turbohtml import (
    _html,  # ruff:ignore[import-private-name]  # simplint: ignore[private-import-path]  # the fuzz build's allocation hook
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from pytest_mock import MockerFixture

    from turbohtml import Element

_TARGETS: Final[str] = "fuzz._targets._TARGETS"
_SEEDS: Final[MappingProxyType[str, bytes]] = MappingProxyType({
    "phone": b"call +1 650 253 0000 or https://a.example/x",
    "carriage-return": b"<p>a&#13;b</p>",
    "past-depth-cap": b"<div>" * 600 + b"<b>x</b>",
    "script-double-escape": b"<script><!--<script>x</script>-->",
    "latin-1": b"\xff<a href=x>",
    "bad-idna": b"xn--",
})


class _Worker(Protocol):
    def __call__(self, *arguments: str) -> int: ...


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Worker:
    for name, data in _SEEDS.items():
        (regressions := tmp_path / "regressions").mkdir(exist_ok=True)
        (regressions / name).write_bytes(data)
    (corpus := tmp_path / "corpus" / "parse").mkdir(parents=True)
    (corpus / "seed").write_bytes(b"<p>")
    (tmp_path / "repro").mkdir()
    (tmp_path / "crashes").mkdir()
    monkeypatch.delenv("PYTHONMALLOC", raising=False)

    def run(*arguments: str) -> int:
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "_targets.py",
                *arguments,
                "--corpus-dir",
                str(tmp_path / "corpus"),
                "--regression-dir",
                str(regressions),
                "--repro-dir",
                str(tmp_path / "repro"),
                "--crash-dir",
                str(tmp_path / "crashes"),
            ],
        )
        return main()

    return run


def test_smoke_replays_every_seed_through_every_target(
    worker: _Worker, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = worker("--mode", "smoke")
    assert (code, capsys.readouterr().out.splitlines(), sorted(tmp_path.joinpath("repro").iterdir())) == (
        0,
        [
            f"smoke phone: {len(_SEEDS)} seeds clean",
            f"smoke parse: {len(_SEEDS) + 1} seeds clean",
            *(
                f"smoke {name}: {len(_SEEDS)} seeds clean"
                for name in ("serialize", "roundtrip", "sanitize", "url", "idna", "minify_css", "minify_html")
            ),
        ],
        [],
    )


_COUNTER: Final[Iterator[int]] = iter(range(1_000_000))


def _not_idempotent(_markup: str) -> str:
    return f"<p>{next(_COUNTER)}"


class _Document:
    # A parsed document whose serialization changes on every call and that holds no elements.
    def serialize(self) -> str:  # ruff:ignore[unused-self]  # the Document method the round trip calls
        return _not_idempotent("")

    def iter_elements(self, _tag: str | None = None) -> list[Element]:  # ruff:ignore[unused-self]  # see serialize
        return []


def _documents(_markup: str) -> _Document:
    return _Document()


class _Moved(NamedTuple):
    patch: str
    replacement: Callable[[str], object]
    target: str
    kind: str
    flagged: tuple[str, ...]


@pytest.mark.parametrize(
    "moved",
    [
        # the sanitizer's own depth check still exempts the over-deep seed
        pytest.param(
            _Moved(
                "fuzz._targets.sanitize",
                _not_idempotent,
                "sanitize",
                "sanitize",
                ("bad-idna", "carriage-return", "latin-1", "phone", "script-double-escape"),
            ),
            id="sanitize",
        ),
        pytest.param(
            _Moved("turbohtml.parse", _documents, "roundtrip", "serialize", tuple(sorted(_SEEDS))), id="roundtrip"
        ),
    ],
)
def test_smoke_flags_output_that_moves_on_a_second_pass(
    worker: _Worker, mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str], moved: _Moved
) -> None:
    mocker.patch(moved.patch, autospec=True, side_effect=moved.replacement)
    code = worker("--mode", "smoke", "--target", moved.target)
    flagged = [(sorted(_SEEDS).index(name), _SEEDS[name]) for name in moved.flagged]
    replays = {
        (tmp_path / "crashes" / f"crash-{hashlib.sha256(data).hexdigest()}.replay").read_text() for _, data in flagged
    }
    assert (code, replays, capsys.readouterr().err) == (
        1,
        {f"seed {index} PYTHONMALLOC=None\n" for index, _ in flagged},
        "".join(
            f"FINDING [{moved.target}] invariant broken: {moved.kind} not idempotent "
            f"sha256={hashlib.sha256(data).hexdigest()} bytes={len(data)}\n"
            for _, data in flagged
        ),
    )


def _recursion(_data: bytes) -> None:
    raise RecursionError


def _broken(_data: bytes) -> None:
    message = "broken"
    raise AssertionError(message)


@pytest.mark.parametrize(
    "probe",
    [
        pytest.param(("probe", _broken, "invariant broken: broken"), id="assertion"),
        pytest.param(("parse", _recursion, "RecursionError (soft DoS)"), id="markup-structural"),
        pytest.param(("url", _recursion, "RecursionError (soft DoS)"), id="url-structural"),
    ],
)
def test_deep_reports_structural_and_mutation_findings(
    worker: _Worker,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
    probe: tuple[str, Callable[[bytes], None], str],
) -> None:
    target, run, finding = probe
    mocker.patch.dict(_TARGETS, {target: run})
    code = worker("--mode", "deep", "--target", target, "--minutes", "0.0005")
    out, err = capsys.readouterr()
    assert (
        code,
        out.startswith(f"deep {target}: "),
        err.splitlines()[0].startswith(f"FINDING [{target}] {finding} sha256="),
    ) == (1, True, True)


def _rejecting(_data: bytes) -> None:
    raise turbohtml.HTMLParseError


def _accepting(_data: bytes) -> None:
    return


@pytest.mark.parametrize("probe", [pytest.param(_rejecting, id="rejects"), pytest.param(_accepting, id="accepts")])
def test_deep_without_structural_probes_passes_a_clean_target(
    worker: _Worker, mocker: MockerFixture, capsys: pytest.CaptureFixture[str], probe: Callable[[bytes], None]
) -> None:
    mocker.patch.dict(_TARGETS, {"parse": probe})
    code = worker("--mode", "deep", "--target", "parse", "--minutes", "0.0005", "--no-structural")
    out, err = capsys.readouterr()
    assert (code, out.startswith("deep parse: "), out.endswith(" mutations + structural probes done\n"), err) == (
        0,
        True,
        True,
        "",
    )


@pytest.fixture
def hook(monkeypatch: pytest.MonkeyPatch) -> _Hook:
    monkeypatch.setattr(_html, "_fuzz_inject_failure", fake := _Hook(), raising=False)
    return fake


class _Hook:
    # Stands in for the fuzz build's _fuzz_inject_failure: fail the armed allocation and count every one.
    def __init__(self) -> None:
        self.armed = self.count = 0
        self.failed = False

    def __call__(self, position: int) -> tuple[int, bool]:
        window = (self.count, self.failed)
        self.armed, self.count, self.failed = position, 0, False
        return window

    def allocate(self) -> None:
        self.count += 1
        if self.count == self.armed:
            self.failed = True
            raise MemoryError


def test_alloc_sweeps_every_allocation_of_every_seed(
    worker: _Worker, hook: _Hook, capsys: pytest.CaptureFixture[str]
) -> None:
    code = worker("--mode", "alloc", "--target", "all")
    assert (code, capsys.readouterr().out.splitlines()[0], hook.armed) == (
        0,
        f"alloc phone: {len(_SEEDS)} seeds, 0 failure positions swept",
        0,
    )


def _allocate(hook: _Hook) -> bool:
    # Three allocations, as a target makes them; reports whether one of them failed.
    try:
        for _ in range(3):
            hook.allocate()
    except MemoryError:
        return True
    return False


def _reraise(hook: _Hook, _data: bytes) -> None:
    hook.allocate()
    hook.allocate()
    hook.allocate()


def _swallow(hook: _Hook, _data: bytes) -> None:
    _allocate(hook)


def _misreport(hook: _Hook, _data: bytes) -> None:
    if _allocate(hook):
        message = "lost"
        raise ValueError(message)


def _reject(hook: _Hook, _data: bytes) -> None:
    if not _allocate(hook):
        raise turbohtml.HTMLParseError


def _break(hook: _Hook, _data: bytes) -> None:
    if not _allocate(hook):
        message = "broken"
        raise AssertionError(message)


@pytest.mark.parametrize(
    "probe",
    [
        pytest.param((_reraise, []), id="memory-error"),
        pytest.param((_swallow, []), id="lossy-result"),
        # every seed fails at each of its three allocations
        pytest.param((_misreport, ["ValueError: lost for an injected allocation failure"] * 18), id="wrong-error"),
        pytest.param((_reject, []), id="expected-error"),
        pytest.param((_break, ["AssertionError: broken without an injected allocation failure"] * 6), id="unprovoked"),
    ],
)
def test_alloc_judges_each_failure_position(
    worker: _Worker,
    hook: _Hook,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
    probe: tuple[Callable[[_Hook, bytes], None], list[str]],
) -> None:
    target, findings = probe
    mocker.patch.dict(_TARGETS, {"probe": partial(target, hook)})
    code = worker("--mode", "alloc", "--target", "probe")
    out, err = capsys.readouterr()
    assert (code, out, [line.split("] ", 1)[1].split(" sha256=")[0] for line in err.splitlines()]) == (
        int(bool(findings)),
        f"alloc probe: {len(_SEEDS)} seeds, {3 * len(_SEEDS)} failure positions swept\n",
        findings,
    )
