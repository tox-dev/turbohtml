from __future__ import annotations

import hashlib
from pathlib import Path
from subprocess import CompletedProcess  # ruff:ignore[suspicious-subprocess-import]  # stands in for every child run
from typing import TYPE_CHECKING, Final

import pytest
from fuzz.fuzz import main

if TYPE_CHECKING:
    from pytest_mock import MockerFixture, MockType

_REPORTS: Final[str] = " ".join(
    f"ERROR: AddressSanitizer: {kind}" for kind in ("heap-buffer-overflow", "heap-use-after-free", "use-after-poison")
)


@pytest.fixture
def children(mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> MockType:
    monkeypatch.delenv("FUZZ_RNG_SEED", raising=False)
    return mocker.patch("fuzz.fuzz.subprocess.run", autospec=True, side_effect=_passing)


def _passing(command: list[str], **_: object) -> CompletedProcess[str]:
    # Each self-test crash child draws every report it looks for; every other child succeeds.
    crashed = "_fuzz_crash" in (command[2] if command[1:2] == ["-c"] else "")
    return CompletedProcess(command, returncode=-6 if crashed else 0, stdout="runtime", stderr=_REPORTS)


def test_build_installs_the_sanitized_fuzz_extension(children: MockType, tmp_path: Path) -> None:
    main(["--build", "--mode", "oracle", "--minutes", "0", "--crash-dir", str(tmp_path)])
    install = children.call_args_list[0]
    assert (install.args[0][:3], "--config-settings=setup-args=-Dfuzzing=true" in install.args[0]) == (
        ["uv", "pip", "install"],
        True,
    )


@pytest.mark.parametrize(
    ("minutes", "outcome"),
    [
        pytest.param("0", (0, False, ""), id="replay-clean"),
        pytest.param("1", (-6, True, "SANITIZER ABORT in the oracle run (exit -6)\n"), id="timed-abort"),
    ],
)
def test_oracle_mode_runs_the_sanitizer_oracles(
    children: MockType, tmp_path: Path, capsys: pytest.CaptureFixture[str], minutes: str, outcome: tuple[int, bool, str]
) -> None:
    _failing(children, "fuzz.sanitize_oracles", outcome[0])
    status = main(["--mode", "oracle", "--minutes", minutes, "--crash-dir", str(tmp_path)])
    oracle = next(call for call in children.call_args_list if "fuzz.sanitize_oracles" in call.args[0])
    private = f"log_path={tmp_path / 'crash-sanitizer'}" in oracle.kwargs["env"]["ASAN_OPTIONS"]
    assert (status, private, capsys.readouterr().err) == outcome


def _failing(children: MockType, marker: str, code: int) -> None:
    passing = children.side_effect

    def run(command: list[str], **kwargs: object) -> CompletedProcess[str]:
        if any(marker in str(part) for part in command):
            return CompletedProcess(command, returncode=code, stdout="", stderr="")
        return passing(command, **kwargs)

    children.side_effect = run


def test_round_trip_reports_an_aborted_child(
    children: MockType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _failing(children, "fuzz.round_trip_oracles", -11)
    status = main(["--mode", "round-trip", "--minutes", "1", "--crash-dir", str(tmp_path)])
    child = next(call for call in children.call_args_list if "fuzz.round_trip_oracles" in call.args[0])
    assert (status, child.kwargs["env"]["ASAN_OPTIONS"].endswith(f"log_path={tmp_path / 'crash-sanitizer'}")) == (
        -11,
        True,
    )
    assert capsys.readouterr().err == "SANITIZER ABORT in the round-trip run (exit -11)\n"


def test_deep_standalone_run_feeds_the_js_corpus_and_keeps_reports_private(children: MockType, tmp_path: Path) -> None:
    status = main(["--mode", "deep", "--skip-inprocess", "--crash-dir", str(tmp_path)])
    harnesses = [call for call in children.call_args_list if call.args[0][0].endswith("_harness")]
    js_inputs = [part for part in harnesses[2].args[0][1:] if Path(part).name.startswith("corpus-")]
    assert (
        status,
        [Path(call.args[0][0]).name for call in harnesses],
        bool(js_inputs),
        all(f"log_path={tmp_path / 'crash-sanitizer'}" in call.kwargs["env"]["ASAN_OPTIONS"] for call in harnesses),
    ) == (0, ["idna_harness", "phone_harness", "js_harness", "css_harness"], True, True)


def test_standalone_abort_stops_the_run(children: MockType, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _failing(children, "phone_harness", 1)
    status = main(["--mode", "smoke", "--skip-inprocess", "--crash-dir", str(tmp_path)])
    assert (status, capsys.readouterr().err) == (1, "SANITIZER ABORT in phone_harness (exit 1)\n")


def test_inprocess_abort_keeps_the_input_it_died_on(
    children: MockType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    passing = children.side_effect

    def run(command: list[str], **kwargs: object) -> CompletedProcess[str]:
        if str(command[1]).endswith("_targets.py"):
            (Path(command[command.index("--repro-dir") + 1]) / "parse").write_bytes(b"<p>")
            return CompletedProcess(command, returncode=-6)
        return passing(command, **kwargs)

    children.side_effect = run
    status = main(["--mode", "smoke", "--crash-dir", str(tmp_path)])
    digest = hashlib.sha256(b"<p>").hexdigest()
    err = capsys.readouterr().err.splitlines()
    assert (
        status,
        (tmp_path / f"crash-{digest}").read_bytes(),
        (tmp_path / f"crash-{digest}.replay").read_text(),
        err[1],
    ) == (
        -6,
        b"<p>",
        "PYTHONMALLOC=pymalloc PYTHONHASHSEED=0 mode=smoke rng-seed=0\n",
        f"crashing input: [parse] sha256={digest} bytes=3",
    )
