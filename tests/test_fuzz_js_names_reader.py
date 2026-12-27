from __future__ import annotations

import io
import json
import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, Final

import pytest
from fuzz.atheris_javascript_targets import initialize_javascript, javascript_observation, javascript_targets
from fuzz.atheris_targets import main as atheris_main
from fuzz.round_trip_oracles import ORACLES, JsNames, OutOfScopeError

from turbohtml.clean import JSMinify, minify_js

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pytest_mock import MockerFixture

_IDENTIFIER: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_$][\w$]*")
_STRING: Final[re.Pattern[str]] = re.compile(
    r"""
    '(?P<single>[^']*)'    # a single-quoted string
    | "(?P<double>[^"]*)"  # or a double-quoted one
    """,
    re.VERBOSE,
)


@pytest.fixture
def names(mocker: MockerFixture) -> _Names:
    reader = _Names()
    mocker.patch("fuzz.round_trip_oracles._JS_NAMES", reader)
    mocker.patch("fuzz.atheris_javascript_targets._NAMES", reader)
    return reader


class _Names(JsNames):
    # Stands in for the acorn and eslint-scope reader on hosts without node: reads the free identifiers and static
    # strings of the call-only sources these tests use, and rejects an unbalanced parenthesis as acorn does.
    def __init__(self) -> None:
        super().__init__()
        self.reads: list[str] = []

    def read(self, source: str) -> tuple[frozenset[str], frozenset[str]] | None:
        self.reads.append(source)
        if source.count("(") != source.count(")"):
            return None
        strings = frozenset(match["single"] or match["double"] for match in _STRING.finditer(source))
        return frozenset(_IDENTIFIER.findall(_STRING.sub("", source))), strings


def test_js_names_controls_fire_for_every_broken_printer(names: _Names) -> None:
    assert (ORACLES["js-names"].controls(), "f('q')" in names.reads) == (
        {
            "invented free identifier": True,
            "lost string": True,
            "captured free identifier": True,
            "output not JavaScript": True,
        },
        True,
    )


@pytest.mark.usefixtures("names")
@pytest.mark.parametrize("oracle", ["js-fixpoint", "js-names"])
def test_js_oracles_pass_a_call(oracle: str) -> None:
    assert ORACLES[oracle].check("f('q')") is None


@pytest.mark.usefixtures("names")
def test_js_fixpoint_skips_what_the_reader_rejects() -> None:
    with pytest.raises(OutOfScopeError):
        ORACLES["js-fixpoint"].check("f(")


@pytest.mark.usefixtures("names")
def test_javascript_target_returns_the_strict_output() -> None:
    javascript_targets()[0].callback(b"f( 'q' )")
    assert javascript_observation(b"f( 'q' )") == "f('q')"


@pytest.mark.usefixtures("names")
def test_javascript_target_skips_what_the_reader_rejects() -> None:
    with pytest.raises(OutOfScopeError):
        javascript_observation(b"f(")


_STRICT: Final[JSMinify] = JSMinify(mangle=False, fold=False)


def _drifting(source: str, options: JSMinify) -> str:
    # each pass appends a statement, so the strict printer never settles
    return f"{minify_js(source, options)};0"


def _inventing(source: str, options: JSMinify) -> str:
    # the strict printer is exact; every other option set invents a free identifier
    return minify_js(source, options) if options == _STRICT else f"{minify_js(source, options)};zz"


@pytest.mark.usefixtures("names")
@pytest.mark.parametrize(
    ("printer", "finding"),
    [
        pytest.param(_drifting, "^(?!mangle)", id="not-a-fixpoint"),
        pytest.param(_inventing, "^mangle=True fold=False: free identifier invented$", id="invented-name"),
    ],
)
def test_javascript_target_reports_a_broken_printer(printer: Callable[[str, JSMinify], str], finding: str) -> None:
    with pytest.raises(AssertionError, match=finding):
        javascript_observation(b"f('q')", printer)


def test_javascript_initialization_starts_the_reader(names: _Names) -> None:
    initialize_javascript()
    assert names.reads == ["0"]


def test_javascript_cli_starts_the_reader_before_fuzzing(names: _Names, mocker: MockerFixture, tmp_path: Path) -> None:
    run = mocker.patch("fuzz.atheris_targets.fuzz", autospec=True)
    code = atheris_main(("--target", "javascript", "--corpus", str(tmp_path / "javascript")))
    assert (code, names.reads, run.call_args.args[2]) == (0, ["0"], "javascript")


def test_js_names_reader_starts_node_once(mocker: MockerFixture, tmp_path: Path) -> None:
    (tmp_path / "node_modules" / "eslint-scope").mkdir(parents=True)
    process = SimpleNamespace(
        stdin=io.StringIO(), stdout=io.StringIO(f"{json.dumps({'free': ['x'], 'strings': ['q']})}\nnull\n")
    )
    mocker.patch("fuzz.round_trip_oracles.shutil.which", autospec=True, return_value="node")
    popen = mocker.patch("fuzz.round_trip_oracles.subprocess.Popen", autospec=True, return_value=process)
    reader = JsNames(tmp_path)
    assert (reader.read("x"), reader.read("("), popen.call_count, process.stdin.getvalue()) == (
        (frozenset({"x"}), frozenset({"q"})),
        None,
        1,
        '"x"\n"("\n',
    )
