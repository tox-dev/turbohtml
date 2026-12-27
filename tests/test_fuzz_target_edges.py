from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fuzz.atheris_header import BYTEWISE, SEED_HEADER, Header
from fuzz.atheris_runtime import rejecting_callback
from fuzz.content_targets import content_targets
from fuzz.dom_targets import dom_observation
from fuzz.markdown_structure_generators import (
    _Meaning,  # ruff:ignore[import-private-name]  # the record _rejoin reads
    _rejoin,  # ruff:ignore[import-private-name]  # link text never lays two keyed runs across each other on one line
)
from fuzz.oss_fuzz import main as oss_fuzz_main
from fuzz.reference_targets import (
    _rule_close,  # ruff:ignore[import-private-name]  # declaration text never keeps a comment for the public path
    cssom_observation,
)
from fuzz.round_trip_oracles import OutOfScopeError
from fuzz.stylesheet_targets import stylesheet_observation

from turbohtml.etree import Element

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    "chunked",
    [pytest.param(target.chunked, id=target.name) for target in content_targets() if target.chunked is not None],
)
def test_content_chunked_callbacks_agree_with_one_call(  # simplint: ignore[test-without-assertion]  # raises on failure
    chunked: Callable[[bytes, Header], None],
) -> None:
    chunked(b"<b>hello</b> &amp; bye", BYTEWISE)


def test_sax_observation_reports_both_event_streams(mocker: MockerFixture) -> None:
    mocker.patch("fuzz.dom_targets.iter_events", autospec=True, return_value=iter(()))
    observation = dom_observation(b"x", "dom-sax")
    assert (observation.actual == observation.expected, observation.actual.startswith("((), (")) == (False, True)


def test_elementtree_observation_records_the_lxml_round_trip(mocker: MockerFixture) -> None:
    # the free-threaded builds go without lxml, so stand-ins carry the bridge there
    mocker.patch("fuzz.dom_targets.to_lxml", autospec=True)
    mocker.patch("fuzz.dom_targets.from_lxml", autospec=True, return_value=Element("p", {"data": "74657874"}))
    mocker.patch("fuzz.dom_targets.to_lxml_html", autospec=True, return_value={"data": "74657874"})
    assert dom_observation(b"text", "dom-elementtree").actual == repr((
        True,
        True,
        True,
        "prefixtexttail",
        "prefixtext",
        "prefixtext",
        "trailing",
        None,
        '<p data="74657874"/>',
        "74657874",
    ))


def test_rejoin_drops_the_runs_a_joined_run_absorbs() -> None:
    em, strong = (("run", "1"),), (("run", "2"),)

    def text(value: str) -> _Meaning:
        return _Meaning("#text", (("value", value),), ())

    joined = _rejoin([
        _Meaning("em", em, (text("a"),)),
        _Meaning("strong", strong, (text("b"),)),
        _Meaning("em", em, (text("c"),)),
        _Meaning("strong", strong, (text("d"),)),
    ])
    assert [(record[0], record[1]) for record in joined] == [("em", em), ("strong", strong)]


def test_oss_fuzz_seeds_skip_directories(tmp_path: Path, mocker: MockerFixture) -> None:
    corpus = tmp_path / "root" / "tools" / "fuzz" / "corpus" / "parse"
    (corpus / "nested").mkdir(parents=True)
    (corpus / "seed").write_bytes(b"<p>")
    mocker.patch("fuzz.oss_fuzz._ROOT", tmp_path / "root")
    assert oss_fuzz_main(["seeds", "--output", str(tmp_path / "out")]) == 0
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["tools_fuzz_corpus_parse_seed"]


def test_cssom_skips_the_sheet_check_when_the_rule_does_not_read_back(mocker: MockerFixture) -> None:
    mocker.patch("fuzz.reference_targets.StyleSheet", autospec=True, return_value=SimpleNamespace(rules=()))
    assert cssom_observation(b"color:red") == (("color", "red", False),)


def test_rule_close_skips_a_closed_comment() -> None:
    assert _rule_close("a /* } */ b") == " }"


def test_stylesheet_skips_output_left_with_an_unclosed_block() -> None:
    with pytest.raises(OutOfScopeError, match="CSS output has an unclosed block"):
        stylesheet_observation(b"a{}", _unclosing)


def _unclosing(css: str) -> str:
    return f"{css}{{"


def test_atheris_callback_reports_a_replay_that_fails_differently(mocker: MockerFixture) -> None:
    calls = iter(("first", "second"))

    def consume(_data: bytes, _header: Header) -> None:
        raise UnicodeError(next(calls))

    reject = mocker.create_autospec(lambda: None)
    callback = rejecting_callback(consume, (UnicodeError,), reject, lambda _position: (1, True))
    with pytest.raises(AssertionError, match=r"^UnicodeError for an injected allocation failure$"):
        callback(SEED_HEADER)
    assert reject.call_count == 0
