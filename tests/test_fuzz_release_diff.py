from __future__ import annotations

import dataclasses
import io
import json
import sys
import tempfile
import time
import venv
from pathlib import Path
from subprocess import CompletedProcess  # ruff:ignore[suspicious-subprocess-import]  # stands in for the uv installs
from typing import TYPE_CHECKING, Final, NamedTuple

import pytest
from fuzz.release_diff import Worker, compare, main
from fuzz.release_worker import main as worker_main
from fuzz.round_trip_oracles import MAX_INPUT, ORACLES

from turbohtml import Html, clean, parse, parse_fragment
from turbohtml.clean import JSMinify, minify_js
from turbohtml.convert import css_to_xpath
from turbohtml.cssom import StyleDeclaration

if TYPE_CHECKING:
    import random
    from collections.abc import Iterator

    from fuzz.release_worker import JSON
    from pytest_mock import MockerFixture

_TYPE_ERROR: Final[dict[str, JSON]] = {"error": ["ValueError", "a"]}


@pytest.mark.parametrize(
    ("head", "release", "errors", "expected"),
    [
        pytest.param({"ok": "x"}, {"ok": "x"}, "message", None, id="same-output"),
        pytest.param({"ok": "x"}, {"ok": "y"}, "any", "output differs", id="output-differs"),
        pytest.param(_TYPE_ERROR, {"error": ["ValueError", "b"]}, "message", "error differs", id="message-strict"),
        pytest.param(_TYPE_ERROR, {"error": ["ValueError", "b"]}, "type", None, id="message-ignored"),
        pytest.param(_TYPE_ERROR, {"error": ["TypeError", "a"]}, "type", "error differs", id="type-strict"),
        pytest.param(_TYPE_ERROR, {"error": ["TypeError", "a"]}, "any", None, id="any-error"),
        pytest.param(_TYPE_ERROR, {"ok": "x"}, "any", "HEAD raises", id="head-raises"),
        pytest.param({"ok": "x"}, _TYPE_ERROR, "any", "release raises", id="release-raises"),
        pytest.param({"crashed": 1}, {"ok": "x"}, "any", "HEAD crashed", id="head-crashed"),
        pytest.param({"ok": "x"}, {"crashed": -11}, "any", "release crashed", id="release-crashed"),
    ],
)
def test_release_diff_compare(
    head: dict[str, JSON], release: dict[str, JSON], errors: str, expected: str | None
) -> None:
    assert compare(head, release, errors) == expected


@pytest.fixture(scope="module")
def head() -> Iterator[Worker]:
    with Worker(Path(sys.executable)) as worker:
        yield worker


def test_release_worker_answers_an_operation(head: Worker) -> None:
    assert head.answer("minify_css", "a{color:#ff0000}") == {"ok": "a{color:red}"}


def test_release_worker_reports_an_error(head: Worker) -> None:
    with pytest.raises(ValueError, match="unexpected token") as caught:
        minify_js("(")
    assert head.answer("minify_js", "(") == {"error": ["ValueError", str(caught.value)]}


def test_release_worker_perturbs_one_operation() -> None:
    with Worker(Path(sys.executable), perturb="minify_css") as worker:
        assert worker.answer("minify_css", "a{}") == {"ok": "\0perturbed"}


def test_release_worker_restarts_after_dying() -> None:
    with Worker(Path(sys.executable)) as worker:
        assert (worker.answer("no-such-operation", ""), worker.answer("minify_css", "a{}")) == (
            {"crashed": 1},
            {"ok": ""},
        )


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in interpreter is a POSIX shell script")
def test_release_worker_reports_a_worker_that_exited_before_reading(
    tmp_path: Path,
) -> None:  # pragma: win32 no cover
    (python := tmp_path / "python").write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    python.chmod(0o755)
    with Worker(python) as worker:
        time.sleep(1)  # simplint: ignore[sleep-in-test]  # Worker exposes no wait; the stand-in must exit first
        assert worker.answer("minify_css", "a{}") == {"crashed": 3}


def test_release_diff_cli_agrees_with_itself(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--minutes", "0", "--release-python", sys.executable, "--crash-dir", str(tmp_path)])
    assert (code, capsys.readouterr().out.splitlines()[-1], sorted(tmp_path.iterdir())) == (
        0,
        f"0 difference(s) written to {tmp_path}",
        [],
    )


def test_release_diff_cli_fails_without_a_release(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    if sys.platform == "win32":  # pragma: win32 cover
        venv.create(tmp_path / "empty", with_pip=False)
        python = tmp_path / "empty" / "Scripts" / "python"
    else:  # pragma: win32 no cover
        # on 3.10 a venv made from inside the tox venv cannot find its standard library, so its worker dies at startup;
        # -S keeps the stdlib and drops site-packages, which is where turbohtml lives
        (python := tmp_path / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "$@"\n', encoding="utf-8")
        python.chmod(0o755)
    code = main([
        "--minutes",
        "0",
        "--release-python",
        str(python),
        "--crash-dir",
        str(tmp_path / "crashes"),
    ])
    assert (code, capsys.readouterr().err) == (2, "VACUOUS RUN: the release answered too few cases\n")


def test_release_diff_cli_fails_a_blind_control(
    mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch("fuzz.release_diff.compare", autospec=True, return_value=None)
    code = main(["--minutes", "0", "--release-python", sys.executable, "--crash-dir", str(tmp_path)])
    assert (code, capsys.readouterr().err) == (2, "BLIND ORACLE: the perturbed worker went unreported\n")


def test_release_diff_cli_records_each_moved_operation(
    mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch("fuzz.release_diff.compare", autospec=True, return_value="output differs")
    mocker.patch.dict(ORACLES, {"css-fixpoint": dataclasses.replace(ORACLES["css-fixpoint"], generate=_too_long)})
    code = main(["--minutes", "0.001", "--release-python", sys.executable, "--crash-dir", str(tmp_path)])
    sidecars = sorted(json.loads(path.read_text(encoding="utf-8"))["detail"] for path in tmp_path.glob("crash-*.json"))
    out, err = capsys.readouterr()
    assert (code, sidecars, err.count("FINDING release-diff sha256="), "'skipped-input': " in out) == (
        1,
        sorted(
            f"{operation}: output differs"
            for operation in (
                "serialize",
                "fragment",
                "xml",
                "text",
                "markdown",
                "minify_html",
                "sanitize",
                "minify_js",
                "minify_js_plain",
                "style",
                "select",
                "css_to_xpath",
                "xpath",
            )
        ),
        13,
        True,
    )


def _too_long(_rng: random.Random) -> str:
    return "a" * (MAX_INPUT + 1)


class _Release(NamedTuple):
    arguments: list[str]
    cached: list[str]
    commands: list[list[str]]
    requirement: str


@pytest.mark.parametrize(
    "release",
    [
        pytest.param(_Release([], [], [["uv", "venv"], ["uv", "pip"]], "turbohtml"), id="latest-fresh-venv"),
        pytest.param(
            _Release(["--release", "1.0"], ["turbohtml-release-1.0"], [["uv", "pip"]], "turbohtml==1.0"),
            id="pinned-cached-venv",
        ),
    ],
)
def test_release_diff_installs_the_release_wheel(
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    release: _Release,
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    for cached in release.cached:
        venv.create(tmp_path / f"{cached}-{sys.version_info[0]}.{sys.version_info[1]}", with_pip=False)
    run = mocker.patch("fuzz.release_diff.subprocess.run", autospec=True, side_effect=_install)
    code = main(["--minutes", "0", *release.arguments, "--crash-dir", str(tmp_path / "crashes")])
    assert (code, [call.args[0][:2] for call in run.call_args_list], run.call_args_list[-1].args[0][-1]) == (
        2,
        release.commands,
        release.requirement,
    )
    assert capsys.readouterr().err == "VACUOUS RUN: the release answered too few cases\n"


def _install(command: list[str], **_: object) -> CompletedProcess[str]:
    if command[:2] == ["uv", "venv"]:
        venv.create(command[-1], with_pip=False)
    return CompletedProcess(command, returncode=0)


def test_release_worker_answers_every_operation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cases = [
        ("serialize", "<p>a"),
        ("fragment", "<p>a"),
        ("xml", "<p>a"),
        ("text", "<p>a<br>b"),
        ("markdown", "<b>a</b>"),
        ("minify_html", "<p> a </p>"),
        ("sanitize", "<script>x</script><b>a"),
        ("minify_css", "a{color:#ff0000}"),
        ("minify_js", "let value = 1; consume(value);"),
        ("minify_js_plain", "let value = 1; consume(value);"),
        ("style", "color: red"),
        ("select", json.dumps({"html": "<p>a</p><p>b</p>", "css": "p"})),
        ("css_to_xpath", json.dumps({"css": "p > a"})),
        ("xpath", json.dumps({"html": "<p>a</p>", "xpath": "//p"})),
        ("xpath", json.dumps({"html": "<p>a</p>", "xpath": "count(//p)"})),
        ("minify_js", "("),
    ]
    monkeypatch.setattr(sys, "argv", ["release_worker.py", "--perturb", "text"])
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{json.dumps(case)}\n" for case in cases)))
    monkeypatch.delattr(clean, "minify_css")
    with pytest.raises(ValueError, match="unexpected token") as caught:
        minify_js("(")
    code = worker_main()
    document = parse("<p>a")
    assert (code, [json.loads(line) for line in capsys.readouterr().out.splitlines()]) == (
        0,
        [
            {"ok": document.serialize()},
            {"ok": parse_fragment("<p>a").inner_html},
            {"ok": document.serialize(Html(xml=True))},
            {"ok": f"{parse('<p>a<br>b').to_text()}\0perturbed"},
            {"ok": parse("<b>a</b>").to_markdown()},
            {"ok": clean.minify("<p> a </p>")},
            {"ok": clean.sanitize("<script>x</script><b>a")},
            {"missing": "AttributeError: module 'turbohtml.clean' has no attribute 'minify_css'"},
            {"ok": minify_js("let value = 1; consume(value);")},
            {"ok": minify_js("let value = 1; consume(value);", JSMinify(mangle=False, fold=False))},
            {"ok": StyleDeclaration.parse("color: red").text},
            {"ok": ["<p>a</p>", "<p>b</p>"]},
            {"ok": css_to_xpath("p > a")},
            {"ok": ["<p>a</p>"]},
            {"ok": ["1.0"]},
            {"error": ["ValueError", str(caught.value)]},
        ],
    )
