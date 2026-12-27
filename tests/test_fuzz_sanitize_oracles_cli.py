from __future__ import annotations

import itertools
import json
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # the dharma child keeps running for real
import sys
from subprocess import CompletedProcess  # ruff:ignore[suspicious-subprocess-import]  # stands in for the parse5 runner
from types import SimpleNamespace
from typing import TYPE_CHECKING, Protocol

import pytest
from fuzz import sanitize_oracles
from fuzz.sanitize_oracles import main

from turbohtml.clean import Policy, sanitize

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

    from turbohtml import Node


class _Oracle(Protocol):
    def __call__(self, *arguments: str) -> int: ...


@pytest.fixture
def oracle(tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> _Oracle:
    # The seed corpora the fuzz-oracle env checks out, cut down to a few payloads in a temporary tree.
    root, data = tmp_path / "root", tmp_path / "data"
    dharma = """\
print("<img src=x onerror=alert(1)>")
print("")
print("<svg><a xlink:href='javascript:alert(1)'>x</a></svg>")
"""
    wpt = """\
#data
<p onclick=x title=t>a<b id=i>b</b></p>
#config
{"elements": ["p", {"name": "b"}], "attributes": ["title", {"name": "id"}]}
#result
<p title="t">a<b id="i">b</b></p>
#data
<table><tbody id=x><tr><td>c</td></tr></tbody></table>
#result
<table><tbody><tr><td>c</td></tr></tbody></table>
"""
    files = {
        root / "tools/fuzz/corpus/sanitize/seed": '<a href="java&#x09;script:alert(1)">x</a><style>a{}</style>',
        root / "tests/conformance/DOMPurify/test/fixtures/expect.mjs": (
            'export default [\n  {"payload": "<img src=x onerror=alert(1)>", "expected": ""},\n'
            '  {"payload": "<math><mi><mglyph><svg><mtext><textarea><path id=x>", "expected": ""}\n];\n'
        ),
        data / "h5sc/vectors.txt": '<div id="1"><form><button formaction=javascript:alert(1)>x//["\'`-->]]>]</div>',
        data / "wpt/sanitizer-api/a.sub.dat": wpt,
        tmp_path / "packages/dharma/__init__.py": "",
        tmp_path / "packages/dharma/__main__.py": dharma,
    }
    for name in ("html", "svg", "mathml", "css"):
        files[data / f"google-fuzzing/dictionaries/{name}.dict"] = f'# {name}\nquoted="<{name}\\x3e\\"q"\nbare=x\n'
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    mocker.patch("fuzz.sanitize_oracles._ROOT", root)
    mocker.patch("fuzz.sanitize_oracles._DATA", data)
    # each clock read advances one second, so --minutes sets an iteration count rather than a machine-speed budget
    mocker.patch("fuzz.sanitize_oracles.time", SimpleNamespace(monotonic=itertools.count().__next__))
    monkeypatch.syspath_prepend(str(tmp_path / "packages"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "packages"))

    def run(*arguments: str) -> int:
        report = tmp_path / "report.json"
        monkeypatch.setattr(
            sys,
            "argv",
            ["sanitize_oracles.py", *arguments, "--repro", str(tmp_path / "repro"), "--report", str(report)],
        )
        return main()

    return run


def test_oracle_run_over_the_seed_corpora_passes(
    oracle: _Oracle, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = oracle("--minutes", "1", "--rng-seed", "7")
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    out = capsys.readouterr().out
    failing = {"mutation", "string-path", "policy", "url-unsafe", "decode"}
    assert (code, [entry["oracle"] for entry in report if entry["oracle"] in failing], "oracle: {" in out) == (
        0,
        [],
        True,
    )


def test_oracle_run_reports_a_minimized_finding_by_hash(
    oracle: _Oracle, mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch("fuzz.sanitize_oracles.sanitize", autospec=True, side_effect=_wrong_string_path)
    code = oracle("--minutes", "0")
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    string_path = next(entry for entry in report if entry["oracle"] == "string-path")
    err = capsys.readouterr().err
    # every input differs, so delta debugging shrinks the kept input to one character
    assert (code, len(string_path["markup"]), string_path["parse5"], "FINDING string-path " in err, "<" in err) == (
        1,
        1,
        "n/a",
        True,
        False,
    )


def _wrong_string_path(markup: str, policy: Policy) -> str:
    return f"{sanitize(markup, policy)}<!--x-->"


def test_oracle_run_asks_parse5_about_a_planted_mutation(
    oracle: _Oracle, mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # a seed the html5lib comparison and the policy check both flag, while every negative control still reads true
    (tmp_path / "root/tools/fuzz/corpus/sanitize/planted").write_text("<b>planted</b><i>x</i>", encoding="utf-8")
    mutation = sanitize_oracles._mutation_detail  # ruff:ignore[private-member-access]  # the real check the plant wraps
    violations = sanitize_oracles._violations  # ruff:ignore[private-member-access]  # the real check the plant wraps

    def planted_mutation(tree: Node, serialized: str, policy: Policy) -> str | None:
        return "<b> != html5lib <i>" if "planted" in serialized else mutation(tree, serialized, policy)

    def planted_violation(serialized: str, policy: Policy) -> list[str]:
        return [*violations(serialized, policy), *(["planted"] if "planted" in serialized else [])]

    real_run = subprocess.run

    def parse5(command: list[str], **kwargs: object) -> CompletedProcess[str]:
        if command[1].endswith("parse5_tree_runner.js"):
            return CompletedProcess(command, 0, stdout=json.dumps(["| <b>"] * len(json.loads(str(kwargs["input"])))))
        return real_run(command, **kwargs)  # ty: ignore[no-matching-overload]  # the dharma call's own keywords

    (tmp_path / "node/node_modules/parse5").mkdir(parents=True)
    mocker.patch("fuzz.sanitize_oracles._NODE_DIR", tmp_path / "node")
    mocker.patch("fuzz.sanitize_oracles.shutil.which", autospec=True, return_value="node")
    mocker.patch("fuzz.sanitize_oracles.subprocess.run", autospec=True, side_effect=parse5)
    mocker.patch("fuzz.sanitize_oracles._mutation_detail", autospec=True, side_effect=planted_mutation)
    mocker.patch("fuzz.sanitize_oracles._violations", autospec=True, side_effect=planted_violation)
    code = oracle("--minutes", "0")
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    found = {(entry["oracle"], entry["markup"], entry["parse5"]) for entry in report}
    capsys.readouterr()
    assert (code, {("mutation", "planted", "confirmed"), ("policy", "planted", "n/a")} <= found) == (1, True)


def test_oracle_run_records_url_findings(
    oracle: _Oracle, mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch("fuzz.sanitize_oracles._dom_target", autospec=True, return_value=_Decoded())
    verdict = sanitize_oracles._url_verdict  # ruff:ignore[private-member-access]  # the real verdict the controls read
    calls = itertools.count()

    def strict_after_the_controls(decoded: str, *, kept: bool, policy: Policy) -> str | None:
        # the four url negative controls run first and must still read the real verdicts
        return verdict(decoded, kept=kept, policy=policy) if next(calls) < 4 else "url-strict"

    mocker.patch("fuzz.sanitize_oracles._url_verdict", autospec=True, side_effect=strict_after_the_controls)
    code = oracle("--minutes", "1", "--rng-seed", "3")
    oracles = {entry["oracle"] for entry in json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))}
    capsys.readouterr()
    assert (code, {"decode", "url-strict"} <= oracles) == (1, True)


class _Decoded:
    # The html5lib side of the url oracle, reading every attribute differently from turbohtml.
    def getAttribute(self, _name: str) -> str:  # ruff: ignore[non-lowercase-function-name, unused-self]  # minidom's accessor
        return "\0decoded differently"


def test_oracle_run_refuses_a_blind_oracle(
    oracle: _Oracle, mocker: MockerFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch("fuzz.sanitize_oracles._css_danger", autospec=True, return_value=False)
    code = oracle("--minutes", "0")
    assert (code, capsys.readouterr().err) == (
        2,
        (
            "BLIND ORACLE: the negative control did not fire for policy css, css import prelude is live, "
            "css import string is live, "
            "css declaration is live, css quoted URL is live\n"
        ),
    )


def test_oracle_run_refuses_a_vacuous_run(
    oracle: _Oracle, mocker: MockerFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch("fuzz.sanitize_oracles._DEPTH_CAP", 0)
    code = oracle("--minutes", "0")
    assert (code, capsys.readouterr().err) == (2, "VACUOUS RUN: compared below 90% of attempted cases\n")


@pytest.mark.parametrize(
    ("missing", "error"),
    [
        pytest.param("data/h5sc/vectors.txt", FileNotFoundError, id="seed-file"),
        pytest.param("packages/dharma/__init__.py", ModuleNotFoundError, id="dharma"),
    ],
)
def test_oracle_run_fails_without_a_seed_source(
    oracle: _Oracle, tmp_path: Path, missing: str, error: type[Exception]
) -> None:
    (tmp_path / missing).unlink()
    with pytest.raises(error, match="tox -e fuzz-oracle"):
        oracle("--minutes", "0")
