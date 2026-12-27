from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import sys
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired  # ruff:ignore[suspicious-subprocess-import]  # stands in for a run outliving its deadline
from types import FunctionType, MappingProxyType, ModuleType
from typing import TYPE_CHECKING, Final
from zipfile import ZipFile

import pytest
from coverage import CoverageData
from fuzz.atheris_header import SEED_HEADER
from fuzz.atheris_registry import Target
from fuzz.atheris_targets import public_targets
from fuzz.cflite import BUILD_IMAGE, RUN_IMAGE
from fuzz.cflite import main as fuzz_cflite_main
from fuzz.fuzz import main as fuzz_alloc_cli_main
from fuzz.fuzz import main as fuzz_sanitizer_cli_main
from fuzz.fuzz import main as fuzz_smoke_main
from fuzz.fuzz import main as fuzz_url_cli_main
from fuzz.oss_fuzz import atheris_target_names, fuzzer_name, write_harnesses
from fuzz.oss_fuzz import main as fuzz_oss_fuzz_main
from fuzz.reachability import main as fuzz_reachability_main
from fuzz.reachability import target_functions, unreached
from fuzz.round_trip_oracles import ORACLES, Floor, Oracle, OutOfScopeError, main

if TYPE_CHECKING:
    import random
    from collections.abc import Callable
    from typing import Protocol

    from pytest_mock import MockerFixture, MockType

    class _RunCommand(Protocol):
        def __call__(self, command: list[str], **kwargs: object) -> CompletedProcess[str]: ...


def test_inprocess_worker_imports_without_fuzz_hooks() -> None:
    assert importlib.import_module("fuzz._targets").__name__ == "fuzz._targets"


def _out_of_scope(text: str) -> str | None:
    raise OutOfScopeError(text)


def _documented_depth(text: str) -> str | None:
    msg = f"{text} does not support trees nested 1024 levels or deeper"
    raise RecursionError(msg)


def _other_recursion(text: str) -> str | None:
    raise RecursionError(text)


def _key_error(text: str) -> str | None:
    raise KeyError(text)


def _fired() -> dict[str, bool]:
    return {"control": True}


_ONE_CASE: Final[Floor] = Floor(count=1, ratio=0.5)


@pytest.fixture
def crash_dir(tmp_path: Path) -> Path:
    return tmp_path / "crashes"


def test_round_trip_cli_writes_a_minimized_finding(
    mocker: MockerFixture, crash_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch.dict(ORACLES, _probe(_flag_x), clear=True)
    code = main(["--minutes", "0", "--crash-dir", str(crash_dir)])
    digest = hashlib.sha256(b"x").hexdigest()
    sidecar = json.loads((crash_dir / f"crash-{digest}.json").read_text(encoding="utf-8"))
    assert (code, (crash_dir / f"crash-{digest}").read_text(encoding="utf-8"), sidecar, capsys.readouterr().err) == (
        1,
        "x",
        {"oracle": "probe", "detail": "broken", "hits": 1, "rng_seed": 0},
        f"FINDING probe sha256={digest}\n",
    )


def _probe(
    check: Callable[[str], str | None],
    controls: Callable[[], dict[str, bool]] = _fired,
    floor: Floor = _ONE_CASE,
) -> dict[str, Oracle]:
    return {"probe": Oracle(check=check, generate=_generate, seeds=_seeds, controls=controls, floor=floor)}


def _generate(_rng: random.Random) -> str:
    return "zxz"


def _seeds() -> list[str]:
    return ["axb", "a"]


def _flag_x(text: str) -> str | None:
    return "broken" if "x" in text else None


def test_round_trip_cli_keeps_the_input_and_seed_out_of_the_log(
    mocker: MockerFixture, crash_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch.dict(ORACLES, _probe(_flag_x), clear=True)
    main(["--minutes", "0.001", "--rng-seed", "918273645", "--crash-dir", str(crash_dir)])
    out, err = capsys.readouterr()
    log = out + err
    assert (err.count("FINDING probe sha256="), "axb" in log, "zxz" in log, "918273645" in log) == (
        1,
        False,
        False,
        False,
    )


def test_round_trip_cli_runs_generated_cases_after_the_seeds(
    mocker: MockerFixture, crash_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch.dict(ORACLES, _probe(_flag_x), clear=True)
    main(["--minutes", "0.001", "--crash-dir", str(crash_dir)])
    stats = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("probe: "))
    assert int(stats.split("'compared': ")[1].rstrip("}")) > len(_seeds())


def test_round_trip_cli_passes_a_clean_run(
    mocker: MockerFixture, crash_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch.dict(ORACLES, _probe(lambda _text: None), clear=True)
    code = main(["--minutes", "0", "--crash-dir", str(crash_dir)])
    assert (code, capsys.readouterr().out.splitlines()) == (
        0,
        ["probe: {'compared': 2}", f"0 finding(s) written to {crash_dir}"],
    )


def test_round_trip_cli_fails_a_blind_oracle(
    mocker: MockerFixture, crash_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch.dict(ORACLES, _probe(_flag_x, controls=_silent), clear=True)
    code = main(["--minutes", "0", "--crash-dir", str(crash_dir)])
    assert (code, capsys.readouterr().err) == (
        2,
        "BLIND ORACLE: the negative control did not fire for probe/control\n",
    )


def _silent() -> dict[str, bool]:
    return {"control": False}


@pytest.mark.parametrize(
    "check",
    [
        pytest.param(_out_of_scope, id="out-of-scope"),
        pytest.param(_documented_depth, id="documented-depth-error"),
    ],
)
def test_round_trip_cli_fails_a_vacuous_run(
    mocker: MockerFixture, crash_dir: Path, capsys: pytest.CaptureFixture[str], check: Callable[[str], str | None]
) -> None:
    mocker.patch.dict(ORACLES, _probe(check), clear=True)
    code = main(["--minutes", "0", "--crash-dir", str(crash_dir)])
    assert (code, capsys.readouterr().err) == (2, "VACUOUS RUN: probe compared below the floor\n")


def test_round_trip_cli_fails_below_the_ratio_floor(
    mocker: MockerFixture, crash_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch.dict(
        ORACLES,
        _probe(lambda text: None if "x" in text else _out_of_scope(text), floor=Floor(count=1, ratio=0.6)),
        clear=True,
    )
    code = main(["--minutes", "0", "--oracle", "probe", "--crash-dir", str(crash_dir)])
    assert (code, capsys.readouterr().err) == (2, "VACUOUS RUN: probe compared below the floor\n")


@pytest.mark.parametrize(
    ("check", "detail"),
    [
        pytest.param(_other_recursion, "raised RecursionError", id="undocumented-recursion"),
        pytest.param(_key_error, "raised KeyError", id="unexpected-exception"),
    ],
)
def test_round_trip_cli_reports_an_escaping_exception(
    mocker: MockerFixture, crash_dir: Path, check: Callable[[str], str | None], detail: str
) -> None:
    mocker.patch.dict(ORACLES, _probe(check), clear=True)
    code = main(["--minutes", "0", "--crash-dir", str(crash_dir)])
    details = [json.loads(path.read_text(encoding="utf-8"))["detail"] for path in crash_dir.glob("crash-*.json")]
    assert (code, details) == (1, [detail])


if TYPE_CHECKING:
    from pytest_mock import MockerFixture, MockType


def test_fuzz_alloc_sweeps_only_the_inprocess_targets(mocker: MockerFixture, tmp_path: Path) -> None:
    reports = " ".join(
        f"ERROR: AddressSanitizer: {kind}"
        for kind in ("heap-buffer-overflow", "heap-use-after-free", "use-after-poison")
    )

    def run(command: list[str], **_: object) -> CompletedProcess[str]:
        crashed = "_fuzz_crash" in (command[2] if command[1:2] == ["-c"] else "")
        return CompletedProcess([], returncode=-6 if crashed else 0, stdout="runtime", stderr=reports)

    calls = mocker.patch("fuzz.fuzz.subprocess.run", autospec=True, side_effect=run).call_args_list
    assert fuzz_alloc_cli_main(["--mode", "alloc", "--crash-dir", str(tmp_path)]) == 0
    workers = [call.args[0][2:4] for call in calls if str(call.args[0][1]).endswith("_targets.py")]
    compiled = [call.args[0] for call in calls if "-fsanitize=address,undefined" in call.args[0]]
    assert (workers, compiled) == ([["--mode", "alloc"], ["--mode", "alloc"]], [])


if TYPE_CHECKING:
    from pytest_mock import MockerFixture, MockType


@pytest.mark.parametrize(
    ("arguments", "flags"),
    [
        pytest.param(["--sanitizer", "address", "--skip-inprocess"], ["-fsanitize=address,undefined"], id="address"),
        # MemorySanitizer skips the extension without --skip-inprocess
        pytest.param(
            ["--sanitizer", "memory"], ["-fsanitize=memory", "-fsanitize-memory-track-origins=2"], id="memory"
        ),
    ],
)
def test_fuzz_cli_builds_every_standalone_harness_under_the_sanitizer(
    mocker: MockerFixture, tmp_path: Path, arguments: list[str], flags: list[str]
) -> None:
    run: Final[MockType] = mocker.patch(
        "fuzz.fuzz.subprocess.run",
        autospec=True,
        return_value=CompletedProcess([], returncode=0, stdout=str(tmp_path / "runtime")),
    )
    status: Final[int] = fuzz_sanitizer_cli_main([
        "--mode",
        "smoke",
        *arguments,
        "--crash-dir",
        str(tmp_path / "crashes"),
    ])
    commands: Final[list[list[str]]] = [call.args[0] for call in run.call_args_list]
    compiled: Final[list[list[str]]] = [command for command in commands if "-o" in command]
    assert (
        status,
        [command[1] for command in compiled],
        all(command[2 : 2 + len(flags)] == flags for command in compiled),
        sum("_targets.py" in " ".join(command) for command in commands),
    ) == (
        0,
        ["-DTH_IDNA_STANDALONE", "-DTH_PHONE_STANDALONE", "-DJM_STANDALONE", "-DCSS_MINIFY_STANDALONE"],
        True,
        0,
    )


if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import IO

    from pytest_mock import MockerFixture, MockType


@pytest.fixture
def docker(mocker: MockerFixture) -> MockType:
    return mocker.patch("fuzz.cflite.subprocess.run", autospec=True, return_value=CompletedProcess([], returncode=0))


@pytest.fixture
def build_log(docker: MockType) -> Callable[[str, int], None]:
    def write(log: str, returncode: int) -> None:
        def run(*_: object, stdout: IO[bytes], **__: object) -> CompletedProcess[str]:
            stdout.write(log.encode())
            return CompletedProcess([], returncode=returncode)

        docker.side_effect = run

    return write


def test_cflite_runs_build_then_mode_on_standalone_filestore(docker: MockType, tmp_path: Path) -> None:
    assert fuzz_cflite_main(_arguments(tmp_path)) == 0
    workspace: Final[Path] = tmp_path / "workspace"
    commands: Final[list[list[str]]] = [call.args[0] for call in docker.call_args_list]
    assert [(command[-1], _environment(command)) for command in commands] == [
        (BUILD_IMAGE, _expected(tmp_path)),
        (RUN_IMAGE, {**_expected(tmp_path), "MODE": "batch", "FUZZ_SECONDS": "3600", "OUTPUT_SARIF": "True"}),
    ]
    assert commands[0][:11] == [
        "docker",
        "run",
        "--rm",
        "--security-opt",
        "label=disable",
        "-v",
        "/var/run/docker.sock:/var/run/docker.sock",
        "-v",
        f"{workspace}:{workspace}",
        "-v",
        f"{tmp_path / 'turbohtml'}:{tmp_path / 'turbohtml'}",
    ]


def _arguments(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--mode",
        "batch",
        "--sanitizer",
        "address",
        "--seconds",
        "3600",
        "--source",
        str(tmp_path / "turbohtml"),
        "--workspace",
        str(tmp_path / "workspace"),
        *extra,
    ]


def _environment(command: list[str]) -> dict[str, str]:
    return dict(command[index + 1].split("=", 1) for index, argument in enumerate(command) if argument == "-e")


def _expected(tmp_path: Path) -> dict[str, str]:
    return {
        "CFL_PLATFORM": "standalone",
        "WORKSPACE": str(tmp_path / "workspace"),
        "PROJECT_SRC_PATH": str(tmp_path / "turbohtml"),
        "REPOSITORY": "turbohtml",
        "FILESTORE": "filesystem",
        "FILESTORE_ROOT_DIR": str(tmp_path / "workspace" / "storage"),
        "LANGUAGE": "python",
        "SANITIZER": "address",
        "LOW_DISK_SPACE": "True",
    }


def test_cflite_replays_build_seeds_with_stored_corpus(docker: MockType, tmp_path: Path) -> None:
    build: Final[Path] = tmp_path / "workspace" / "build-out"

    def run(*_: object, **__: object) -> CompletedProcess[str]:
        if docker.call_count == 1:
            build.mkdir(parents=True)
            with ZipFile(build / "fuzz_content_detect_seed_corpus.zip", "w") as archive:
                archive.writestr("normal-input", SEED_HEADER + b"abc")
        return CompletedProcess([], returncode=0)

    docker.side_effect = run
    assert fuzz_cflite_main(_arguments(tmp_path)) == 0
    assert (tmp_path / "workspace" / "storage" / "corpus" / "fuzz_content_detect" / "normal-input").read_bytes() == (
        SEED_HEADER + b"abc"
    )


def test_cflite_writes_logs_not_console(docker: MockType, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fuzz_cflite_main(_arguments(tmp_path))
    logs: Final[list[str]] = [call.kwargs["stdout"].name for call in docker.call_args_list]
    assert (logs, json.loads(capsys.readouterr().out)) == (
        [
            str(tmp_path / "workspace" / "logs" / "build-address.log"),
            str(tmp_path / "workspace" / "logs" / "batch-address.log"),
        ],
        {"crashes": [], "status": {"batch": 0, "build": 0}},
    )


@pytest.mark.parametrize(
    ("extra", "variables"),
    [
        pytest.param(("--base-commit", "0123abc"), {"GIT_BASE_COMMIT": "0123abc"}, id="base-commit"),
        pytest.param(("--upload-build",), {"UPLOAD_BUILD": "True"}, id="upload-build"),
    ],
)
def test_cflite_passes_base_build_settings(
    docker: MockType, tmp_path: Path, extra: tuple[str, ...], variables: dict[str, str]
) -> None:
    fuzz_cflite_main(_arguments(tmp_path, *extra))
    assert [_environment(call.args[0]) for call in docker.call_args_list] == [
        {**_expected(tmp_path), **variables},
        {**_expected(tmp_path), **variables, "MODE": "batch", "FUZZ_SECONDS": "3600", "OUTPUT_SARIF": "True"},
    ]


def test_cflite_build_failure_skips_fuzzing(
    docker: MockType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docker.return_value = CompletedProcess([], returncode=2)
    assert (
        fuzz_cflite_main(_arguments(tmp_path)),
        docker.call_count,
        json.loads(capsys.readouterr().out)["status"],
    ) == (
        2,
        1,
        {"build": 2},
    )


@pytest.mark.parametrize(
    ("log", "shown"),
    [
        pytest.param(
            "Step 1/4 : FROM base-builder-python\nERROR: meson setup failed\n",
            "Step 1/4 : FROM base-builder-python\nERROR: meson setup failed\n",
            id="build-step",
        ),
        pytest.param(
            "compile done\nBuild check: stdout: INFO: performing bad build checks for /out/fuzz_html_document\n"
            "BAD BUILD: /out/fuzz_html_document seems to have either startup crash or exit:\n"
            "==12==ERROR: AddressSanitizer: heap-buffer-overflow\nBase64: PHNlY3JldD4=\n"
            "2026-10-08 04:20:29,440 - root - ERROR - Build check failed.\n",
            "compile done\nBAD BUILD: /out/fuzz_html_document seems to have either startup crash or exit:\n"
            "2026-10-08 04:20:29,440 - root - ERROR - Build check failed.\n",
            id="bad-build-check-drops-fuzzer-output",
        ),
        pytest.param(
            "".join(f"line {index}\n" for index in range(250)),
            "".join(f"line {index}\n" for index in range(50, 250)),
            id="tail",
        ),
    ],
)
def test_cflite_build_failure_shows_public_build_log(
    build_log: Callable[[str, int], None], tmp_path: Path, capsys: pytest.CaptureFixture[str], log: str, shown: str
) -> None:
    build_log(log, 1)
    fuzz_cflite_main(_arguments(tmp_path))
    assert capsys.readouterr().err == shown


def test_cflite_build_success_keeps_log_private(
    build_log: Callable[[str, int], None], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build_log("compile done\n", 0)
    fuzz_cflite_main(_arguments(tmp_path))
    assert not capsys.readouterr().err


def test_cflite_reports_crashes_by_hash(docker: MockType, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    artifacts: Final[Path] = tmp_path / "workspace" / "out" / "artifacts"
    for target, name, data in (
        ("fuzz_html_document", "crash-8c1ff5bd5bfa04b3c5dd2b9b5bd52bc1a0ea0d1a", b"<secret>"),
        ("fuzz_xml_transform", "crash-2b0f8d36f2e8f9d2e86c4b8a2e43f4e5c0a1b7d9", b"<x/>"),
    ):
        crash = artifacts / target / "address" / name
        crash.parent.mkdir(parents=True)
        crash.write_bytes(data)
        crash.with_name(f"{crash.name}.summary").write_text("==1==ERROR: AddressSanitizer: heap-buffer-overflow\n")
    docker.side_effect = [CompletedProcess([], returncode=0), CompletedProcess([], returncode=1)]
    status: Final[int] = fuzz_cflite_main(_arguments(tmp_path))
    output: Final[str] = capsys.readouterr().out
    assert (status, json.loads(output)["crashes"], "secret" in output) == (
        1,
        [
            {"bytes": 8, "fuzzer": "fuzz_html_document", "sha256": hashlib.sha256(b"<secret>").hexdigest()},
            {"bytes": 4, "fuzzer": "fuzz_xml_transform", "sha256": hashlib.sha256(b"<x/>").hexdigest()},
        ],
        False,
    )


@pytest.fixture
def per_target(docker: MockType, mocker: MockerFixture, tmp_path: Path) -> MockType:
    # Build two Atheris targets, a shared runtime and a non-target, with a larger stored corpus for the second.
    workspace: Final[Path] = tmp_path / "workspace"
    mocker.patch("fuzz.cflite.monotonic", autospec=True, return_value=0.0)
    for target, inputs in (("fuzz_dom_query", 1), ("fuzz_html_document", 3)):
        for index in range(inputs):
            (workspace / "storage" / "corpus" / target).mkdir(parents=True, exist_ok=True)
            (workspace / "storage" / "corpus" / target / str(index)).write_bytes(b"x")

    def run(command: list[str], **_: object) -> CompletedProcess[str]:
        if command[-1] == BUILD_IMAGE:
            build = workspace / "build-out"
            build.mkdir(parents=True)
            for name, content, mode in (
                ("fuzz_dom_query", b"# LLVMFuzzerTestOneInput", 0o755),
                ("fuzz_dom_query.pkg", b"", 0o644),
                ("fuzz_html_document", b"# LLVMFuzzerTestOneInput", 0o755),
                ("fuzz_html_document.pkg", b"", 0o644),
                ("sanitizer_with_fuzzer.so", b"", 0o644),
                ("llvm-symbolizer", b"ELF", 0o755),
            ):
                (build / name).write_bytes(content)
                (build / name).chmod(mode)
            with ZipFile(build / "fuzz_dom_query_seed_corpus.zip", "w") as archive:
                archive.writestr("tools_fuzz_corpus_css_translate_simple.css", b"x")
        elif _environment(command).get("MODE") == "coverage":
            out = Path(_environment(command)["WORKSPACE"]) / "build-out"
            (out / f"coverage_d_{out.parent.name}").write_bytes(out.parent.name.encode())
        return CompletedProcess([], returncode=0)

    docker.side_effect = run
    return docker


@pytest.mark.parametrize(
    ("mode", "ordered"),
    [
        pytest.param("prune", ("fuzz_html_document", "fuzz_dom_query"), id="stored-corpus"),
        pytest.param("coverage", ("fuzz_dom_query", "fuzz_html_document"), id="build-seeds"),
    ],
)
def test_cflite_runs_each_target_alone_largest_corpus_first(
    per_target: MockType, tmp_path: Path, mode: str, ordered: tuple[str, str]
) -> None:
    workspace: Final[Path] = tmp_path / "workspace"
    assert fuzz_cflite_main(_target_arguments(tmp_path, mode)) == 0
    runs: Final[list[list[str]]] = [call.args[0] for call in per_target.call_args_list[1:]]
    assert [
        (_environment(command), command[-3:-1], call.kwargs["timeout"])
        for command, call in zip(runs, per_target.call_args_list[1:], strict=True)
    ] == [
        (
            {
                **_expected(tmp_path),
                "MODE": mode,
                "OUTPUT_SARIF": "True",
                "WORKSPACE": str(workspace / "targets" / target),
                "FILESTORE_ROOT_DIR": str(workspace / "targets" / target / "storage"),
                "FUZZ_SECONDS": "3480",
            },
            ["--name", runs[index][-2]],
            3600,
        )
        for index, target in enumerate(ordered)
    ]


def _target_arguments(tmp_path: Path, mode: str = "prune") -> list[str]:
    arguments: Final[list[str]] = _arguments(tmp_path, "--jobs", "1")
    arguments[1] = mode
    return arguments


@pytest.mark.usefixtures("per_target")
def test_cflite_per_target_build_holds_only_its_target(tmp_path: Path) -> None:
    fuzz_cflite_main(_target_arguments(tmp_path))
    workspace: Final[Path] = tmp_path / "workspace"
    target: Final[Path] = workspace / "targets" / "fuzz_dom_query"
    links: Final[dict[str, tuple[bool, bool]]] = {
        path.name: (path.is_symlink(), path.resolve() == workspace / "build-out" / path.name)
        for path in (target / "build-out").iterdir()
    }
    storage: Final[dict[str, Path]] = {path.name: path.resolve() for path in (target / "storage").iterdir()}
    assert (links, storage) == (
        {
            "fuzz_dom_query": (False, False),
            "fuzz_dom_query.pkg": (True, True),
            "fuzz_dom_query_seed_corpus.zip": (True, True),
            "sanitizer_with_fuzzer.so": (True, True),
            "llvm-symbolizer": (True, True),
        },
        {"corpus": workspace / "storage" / "corpus", "crashes": workspace / "storage" / "crashes"},
    )


@pytest.mark.usefixtures("per_target")
def test_cflite_per_target_rerun_replaces_links(tmp_path: Path) -> None:
    fuzz_cflite_main(_target_arguments(tmp_path))
    (tmp_path / "workspace" / "build-out").rename(tmp_path / "first-build")
    assert fuzz_cflite_main(_target_arguments(tmp_path)) == 0


@pytest.mark.usefixtures("per_target")
def test_cflite_collects_coverage_data_for_reachability(tmp_path: Path) -> None:
    fuzz_cflite_main(_target_arguments(tmp_path, "coverage"))
    collected: Final[Path] = tmp_path / "workspace" / "coverage-data"
    assert {path.name: path.read_bytes() for path in collected.iterdir()} == {
        "coverage_d_fuzz_dom_query": b"fuzz_dom_query",
        "coverage_d_fuzz_html_document": b"fuzz_html_document",
    }


@pytest.mark.usefixtures("per_target")
def test_cflite_coverage_uses_build_seeds_without_changing_stored_corpus(tmp_path: Path) -> None:
    fuzz_cflite_main(_target_arguments(tmp_path, "coverage"))
    workspace: Final[Path] = tmp_path / "workspace"
    assert (
        (workspace / "targets" / "fuzz_dom_query" / "storage" / "corpus").resolve(),
        (workspace / "coverage-corpus" / "fuzz_dom_query" / "tools_fuzz_corpus_css_translate_simple.css").read_bytes(),
        {path.name for path in (workspace / "storage" / "corpus" / "fuzz_dom_query").iterdir()},
    ) == (workspace / "coverage-corpus", b"x", {"0"})


def test_cflite_coverage_replays_reachability_seeds(per_target: MockType, tmp_path: Path) -> None:
    build: Final[_RunCommand] = per_target.side_effect

    def run(command: list[str], **kwargs: object) -> CompletedProcess[str]:
        result: Final[CompletedProcess[str]] = build(command, **kwargs)
        if command[-1] == BUILD_IMAGE:
            with ZipFile(tmp_path / "workspace" / "build-out" / "fuzz_dom_query_seed_corpus.zip", "a") as archive:
                archive.writestr("tools_fuzz_corpus_xml_schema_mismatch.xml", b"xx")
                archive.writestr("other", b"")
        return result

    per_target.side_effect = run
    assert fuzz_cflite_main(_target_arguments(tmp_path, "coverage")) == 0
    assert {path.name for path in (tmp_path / "workspace" / "coverage-corpus" / "fuzz_dom_query").iterdir()} == {
        "tools_fuzz_corpus_css_translate_simple.css",
        "tools_fuzz_corpus_xml_schema_mismatch.xml",
    }


def test_cflite_stops_target_at_deadline(
    per_target: MockType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build: Final[_RunCommand] = per_target.side_effect

    def run(command: list[str], **kwargs: object) -> CompletedProcess[str]:
        if command[-1] == RUN_IMAGE:
            raise TimeoutExpired(command, 3600)
        return build(command, **kwargs)

    per_target.side_effect = run
    assert fuzz_cflite_main(_target_arguments(tmp_path)) == 124
    kills: Final[list[list[str]]] = [
        call.args[0] for call in per_target.call_args_list if call.args[0][:2] == ["docker", "kill"]
    ]
    names: Final[list[str]] = [call.args[0][-2] for call in per_target.call_args_list if call.args[0][-1] == RUN_IMAGE]
    assert (kills, json.loads(capsys.readouterr().out)["status"]) == (
        [["docker", "kill", name] for name in names],
        {"build": 0, "prune fuzz_dom_query": 124, "prune fuzz_html_document": 124},
    )


def test_cflite_skips_targets_past_deadline(per_target: MockType, tmp_path: Path) -> None:
    arguments: Final[list[str]] = _target_arguments(tmp_path)
    arguments[5] = "120"
    assert (fuzz_cflite_main(arguments), per_target.call_count) == (124, 1)


@pytest.mark.usefixtures("per_target")
def test_cflite_reports_per_target_crashes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    crash: Final[Path] = tmp_path / "workspace" / "targets" / "fuzz_dom_query" / "out" / "artifacts" / "fuzz_dom_query"
    crash.mkdir(parents=True)
    (crash / "crash-1").write_bytes(b"<x>")
    fuzz_cflite_main(_target_arguments(tmp_path))
    assert json.loads(capsys.readouterr().out)["crashes"] == [
        {"bytes": 3, "fuzzer": "fuzz_dom_query", "sha256": hashlib.sha256(b"<x>").hexdigest()}
    ]


if TYPE_CHECKING:
    from pytest_mock import MockType


def test_oss_fuzz_targets_skip_only_node_oracle() -> None:
    assert set(atheris_target_names()) == {target.name for target in public_targets()} - {"javascript"}


@pytest.mark.parametrize(
    ("target", "fuzzer"),
    [
        pytest.param("html-document", "fuzz_html_document", id="dashed"),
        pytest.param("javascript", "fuzz_javascript", id="plain"),
    ],
)
def test_oss_fuzz_fuzzer_name(target: str, fuzzer: str) -> None:
    assert fuzzer_name(target) == fuzzer


def test_oss_fuzz_harness_runs_its_target(tmp_path: Path) -> None:
    script: Final[Path] = next(path for path in write_harnesses(tmp_path) if path.name == "fuzz_xml_transform.py")
    assert script.read_text(encoding="utf-8") == (
        "import sys\n\nfrom fuzz.atheris_driver import fuzz\n"
        "from fuzz.atheris_targets import MODULES, public_targets\n\n"
        "fuzz(public_targets(), MODULES, 'xml-transform', sys.argv)\n"
    )


def test_oss_fuzz_cli_prints_one_script_per_target(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert fuzz_oss_fuzz_main(["harnesses", "--output", str(tmp_path)]) == 0
    assert capsys.readouterr().out.split() == [
        str(tmp_path / f"{fuzzer_name(name)}.py") for name in atheris_target_names()
    ]


def test_oss_fuzz_cli_seeds_have_no_failure_header(tmp_path: Path) -> None:
    assert fuzz_oss_fuzz_main(["seeds", "--output", str(tmp_path)]) == 0
    source: Final[Path] = Path(__file__).resolve().parents[1] / "tools" / "fuzz" / "corpus" / "minify_css" / "basic.css"
    assert (tmp_path / "tools_fuzz_corpus_minify_css_basic.css").read_bytes() == SEED_HEADER + source.read_bytes()


if TYPE_CHECKING:
    from types import CodeType

    from pytest_mock import MockType


_TARGETS: Final[MappingProxyType[str, Target]] = MappingProxyType({target.name: target for target in public_targets()})


@pytest.mark.parametrize(
    ("target", "names"),
    [
        pytest.param("xml-transform", ["_transform", "Transform", "strparam", "transform"], id="functions-and-class"),
        pytest.param("dom-construction", ["_check", "ElementMaker", "document"], id="partial-and-alias"),
        pytest.param("dom-rewrite", ["_check", "rewrite"], id="protocol-stubs"),
        pytest.param("dom-range", ["_check"], id="c-types"),
        pytest.param("html-incremental", ["_incremental_chunks"], id="chunked-incremental"),
        pytest.param("html-tokenizer", ["_token_chunks"], id="chunked-tokenizer"),
    ],
)
def test_reachability_target_functions_follow_registry(target: str, names: list[str]) -> None:
    assert [function.name for function in target_functions(_TARGETS[target])] == names


def test_reachability_skips_def_line() -> None:
    callback = target_functions(_TARGETS["html-document"])[0]
    assert inspect.getsourcelines(_TARGETS["html-document"].callback)[1] not in callback.lines


def test_reachability_uses_public_function_source() -> None:
    paths: Final[dict[str, str]] = {
        function.name: function.path for function in target_functions(_TARGETS["content-extract"])
    }
    assert {name: paths[name] for name in ("boilerplate", "feed", "microdata", "opengraph")} == {
        "boilerplate": "turbohtml/extract/__init__.py",
        "feed": "turbohtml/extract/__init__.py",
        "microdata": "turbohtml/extract/__init__.py",
        "opengraph": "turbohtml/extract/__init__.py",
    }


@pytest.mark.parametrize(
    ("module", "path"),
    [
        pytest.param(("transform.py",), "turbohtml/transform.py", id="module"),
        pytest.param(("extract", "__init__.py"), "turbohtml/extract/__init__.py", id="subpackage"),
    ],
)
def test_reachability_maps_an_installed_package_to_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: tuple[str, ...], path: str
) -> None:
    package: Final[Path] = tmp_path / "site-packages" / "turbohtml"
    installed: Final[ModuleType] = ModuleType("turbohtml")
    installed.__path__ = [str(package)]
    monkeypatch.setitem(sys.modules, "turbohtml", installed)
    assert [function.path for function in target_functions(_callback_in(package.joinpath(*module)))] == [path]


def _callback_in(source: Path) -> Target:
    code: Final[CodeType] = _seeds.__code__.replace(co_filename=str(source))
    return Target(name="probe", callback=FunctionType(code, {}), exports=())


def test_reachability_rejects_a_function_outside_package_and_checkout() -> None:
    with pytest.raises(ValueError, match=r"elsewhere\.py lies neither in the turbohtml package"):
        target_functions(_callback_in(Path(Path.cwd().anchor, "elsewhere.py")))


def test_reachability_ignores_protocol_stubs() -> None:
    assert "SubElementFactory" not in [function.name for function in target_functions(_TARGETS["dom-elementtree"])]


@pytest.mark.parametrize(
    ("missing", "expected"),
    [
        pytest.param(set(), [], id="all-reached"),
        pytest.param({"_transform"}, ["_transform"], id="callback-unreached"),
        pytest.param({"Transform", "strparam"}, ["Transform", "strparam"], id="exports-unreached"),
    ],
)
def test_reachability_unreached_names_zero_coverage(tmp_path: Path, missing: set[str], expected: list[str]) -> None:
    target: Final[Target] = _TARGETS["xml-transform"]
    _record(tmp_path, target, missing)
    assert unreached(target, tmp_path) == expected


def _record(directory: Path, target: Target, missing: set[str]) -> None:
    data: Final[CoverageData] = CoverageData(basename=str(directory / f"coverage_d_{fuzzer_name(target.name)}"))
    executed: dict[str, set[int]] = {}
    for function in target_functions(target):
        if function.name not in missing:
            executed.setdefault(f"/pythoncovmergedfiles/medio/{function.path}", set()).update(function.lines)
    data.add_lines({path: sorted(lines) for path, lines in executed.items()})
    data.write()


def test_reachability_matches_path_suffix_only(tmp_path: Path) -> None:
    target: Final[Target] = _TARGETS["xml-transform"]
    data: Final[CoverageData] = CoverageData(basename=str(tmp_path / f"coverage_d_{fuzzer_name(target.name)}"))
    data.add_lines({f"/medio/other_{function.path}": sorted(function.lines) for function in target_functions(target)})
    data.write()
    assert unreached(target, tmp_path) == ["_transform", "Transform", "strparam", "transform"]


def test_reachability_missing_data_file(tmp_path: Path) -> None:
    assert unreached(_TARGETS["xml-transform"], tmp_path) == ["no coverage data at coverage_d_fuzz_xml_transform"]


@pytest.mark.parametrize(
    ("unrecorded", "status"),
    [
        pytest.param((), 0, id="every-floor-met"),
        pytest.param(("html-document",), 1, id="one-target-without-data"),
    ],
)
def test_reachability_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], unrecorded: tuple[str, ...], status: int
) -> None:
    for name in set(atheris_target_names()) - set(unrecorded):
        _record(tmp_path, _TARGETS[name], set())
    assert (fuzz_reachability_main(["--coverage-dir", str(tmp_path)]), json.loads(capsys.readouterr().out)) == (
        status,
        {name: [] for name in atheris_target_names()}
        | {name: [f"no coverage data at coverage_d_{fuzzer_name(name)}"] for name in unrecorded},
    )


if TYPE_CHECKING:
    from pytest_mock import MockerFixture, MockType


_URL_SPARSE_CHECKOUT: Final[list[list[str]]] = [
    [
        "git",
        "-C",
        "tools/fuzz-data/wpt",
        "sparse-checkout",
        "set",
        "--no-cone",
        "/sanitizer-api/",
        "/url/resources/urltestdata.json",
        "/LICENSE.md",
    ]
]


@pytest.mark.parametrize(
    "scenario",
    [
        pytest.param(
            ("round-trip", (), ["--oracle", "clean-url-fixpoint"], _URL_SPARSE_CHECKOUT, "fuzz.round_trip_oracles"),
            id="first-checkout",
        ),
        pytest.param(
            (
                "round-trip",
                ("sanitizer-api/README.md",),
                ["--oracle", "normalize-url-fixpoint"],
                _URL_SPARSE_CHECKOUT,
                "fuzz.round_trip_oracles",
            ),
            id="extend-old-checkout",
        ),
        pytest.param(
            (
                "round-trip",
                ("sanitizer-api/README.md", "url/resources/urltestdata.json"),
                ["--oracle", "clean-url-fixpoint"],
                [],
                "fuzz.round_trip_oracles",
            ),
            id="reuse-complete-checkout",
        ),
        pytest.param(
            ("release-diff", (), ["--oracle", "html"], [], "fuzz.release_diff"),
            id="release-does-not-fetch",
        ),
        pytest.param(
            ("round-trip", (), ["--oracle", "html-fixpoint"], [], "fuzz.round_trip_oracles"),
            id="unrelated-oracle",
        ),
        pytest.param(("round-trip", (), [], _URL_SPARSE_CHECKOUT, "fuzz.round_trip_oracles"), id="all-oracles"),
        pytest.param(
            ("round-trip", (), ["--oracle=normalize-url-fixpoint"], _URL_SPARSE_CHECKOUT, "fuzz.round_trip_oracles"),
            id="equals-selection",
        ),
    ],
)
def test_fuzz_cli_prepares_url_seeds(
    mocker: MockerFixture, tmp_path: Path, scenario: tuple[str, tuple[str, ...], list[str], list[list[str]], str]
) -> None:
    mode, prepared, selection, sparse, module = scenario
    for relative in prepared:
        seed: Final[Path] = tmp_path / "tools/fuzz-data/wpt" / relative
        seed.parent.mkdir(parents=True, exist_ok=True)
        seed.write_text("[]", encoding="utf-8")
    mocker.patch("fuzz.fuzz._ROOT", tmp_path)
    mocker.patch.object(
        sys,
        "argv",
        [
            "fuzz.py",
            "--mode",
            mode,
            "--minutes",
            "0",
            "--crash-dir",
            str(tmp_path / "crashes"),
            *selection,
        ],
    )
    run = mocker.patch(
        "fuzz.fuzz.subprocess.run",
        autospec=True,
        return_value=CompletedProcess([], returncode=2, stdout=str(tmp_path / "runtime")),
    )
    status = fuzz_url_cli_main()
    commands: Final[list[list[str]]] = [call.args[0] for call in run.call_args_list]
    child = commands[-1]
    assert (status, [command for command in commands if "sparse-checkout" in command], child[1:3], child[7:]) == (
        2,
        sparse,
        ["-m", module],
        selection,
    )


@pytest.mark.parametrize(
    ("crash", "injection", "expected"),
    [
        pytest.param((-6, None), 0, 0, id="every-fault-reported"),
        pytest.param((0, ""), 0, 1, id="sanitizer-silent"),
        pytest.param((-11, "ERROR: AddressSanitizer: SEGV on unknown address"), 0, 1, id="unrelated-crash"),
        pytest.param((-6, None), 3, 3, id="injection-not-raised"),
    ],
)
def test_fuzz_smoke_self_test_gates_the_run(
    mocker: MockerFixture, tmp_path: Path, crash: tuple[int, str | None], injection: int, expected: int
) -> None:
    mocker.patch("fuzz.fuzz.subprocess.run", autospec=True, side_effect=_runner(crash, injection))
    assert fuzz_smoke_main(["--mode", "smoke", "--crash-dir", str(tmp_path)]) == expected


def _runner(crash: tuple[int, str | None], injection: int) -> Callable[[list[str]], CompletedProcess[str]]:
    # Fake the children: a ``None`` crash report gives each kind the ASan report it expects.
    code, stderr = crash

    heap_reports = {"heap-buffer-overflow", "heap-use-after-free"}

    def run(command: list[str], **_: object) -> CompletedProcess[str]:
        script = command[2] if command[1:2] == ["-c"] else ""
        if "_fuzz_crash" in script:
            kind = command[3]
            report = f"ERROR: AddressSanitizer: {kind if kind in heap_reports else 'use-after-poison'} on address"
            return CompletedProcess([], returncode=code, stdout="", stderr=report if stderr is None else stderr)
        if "_fuzz_inject_failure" in script:
            return CompletedProcess([], returncode=injection, stdout="", stderr="")
        return CompletedProcess([], returncode=0, stdout="runtime", stderr="")

    return run


def test_fuzz_smoke_self_test_skipped_without_inprocess(mocker: MockerFixture, tmp_path: Path) -> None:
    mocker.patch("fuzz.fuzz.subprocess.run", autospec=True, side_effect=_runner((0, ""), 1))
    assert fuzz_smoke_main(["--mode", "smoke", "--skip-inprocess", "--crash-dir", str(tmp_path)]) == 0
