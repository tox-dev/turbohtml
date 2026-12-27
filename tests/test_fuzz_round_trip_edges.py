from __future__ import annotations

import itertools
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fuzz.round_trip_oracles import (
    MAX_INPUT,
    ORACLES,
    Floor,
    Oracle,
    OutOfScopeError,
    _corpus,  # ruff:ignore[import-private-name]  # the cached seed reader, cleared around a run on an empty root
    _xml_dump,  # ruff:ignore[import-private-name]  # xml_check only dumps documents, which hold no text of their own
    _xml_leaf,  # ruff:ignore[import-private-name]  # its fallback names a node type no tree holds as a child
    css_semantics_check,
    html_check,
    main,
    selector_entry_check,
    span_check,
    xml_check,
    xpath_entry_check,
)

from turbohtml import Element, Html, SourceLocation, SourceSpan, parse, parse_fragment
from turbohtml.query import compile as compile_selector

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from pytest_mock import MockerFixture

    from turbohtml import Node


def test_round_trip_cli_skips_an_input_over_the_size_cap(
    mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    oracle = Oracle(
        check=lambda _text: None,
        generate=lambda _rng: "b",
        seeds=_seeds_too_long,
        controls=lambda: {"control": True},
        floor=Floor(count=1, ratio=0.5),
    )
    mocker.patch.dict(ORACLES, {"probe": oracle}, clear=True)
    code = main(["--minutes", "0", "--crash-dir", str(tmp_path)])
    assert (code, capsys.readouterr().out.splitlines()[0]) == (0, "probe: {'skipped': 1, 'compared': 1}")


def _seeds_too_long() -> list[str]:
    return ["a" * (MAX_INPUT + 1), "b"]


def test_html_check_flags_output_that_never_settles() -> None:
    # every other print upper-cases the paragraph tags, which a reparse reads back as the same tree
    flips = itertools.count()
    finding = html_check(
        "<p>x</p>", lambda node: node.serialize().replace("p>", "P>") if next(flips) % 2 else node.serialize()
    )
    assert finding == "document not a fixpoint after 5 reparses"


def test_xml_check_flags_output_that_grows_on_each_pass() -> None:
    comments = itertools.count()
    finding = xml_check("<p>x</p>", lambda node: f"{node.serialize(Html(xml=True))}<!--{next(comments)}-->")
    assert finding is not None
    assert finding.startswith("xml not a fixpoint: ")


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param('<!DOCTYPE html SYSTEM "about:legacy-compat"><p>x</p>', id="doctype-with-system-id"),
        pytest.param("<!--before--><p>x</p>", id="document-comment"),
        pytest.param("<template><b>x</b></template>", id="template-content"),
    ],
)
def test_xml_check_compares_doctypes_comments_and_template_content(markup: str) -> None:
    assert xml_check(markup) is None


def test_xml_check_names_a_processing_instruction_the_serializer_adds() -> None:
    assert xml_check("<p>x</p>", _with_instruction) == 'xml re-read tree differs: " vs ?'


def _with_instruction(node: Node) -> str:
    # adds one processing instruction to the first paragraph, and keeps one already there
    printed = node.serialize(Html(xml=True))
    return printed if "<?pi" in printed else printed.replace("<p>", "<p><?pi data?>", 1)


def test_xml_dump_keeps_text_at_the_end_of_a_fragment() -> None:
    assert _xml_dump(parse_fragment("<b>x</b>y")) == ["<b []", '"x', "</b", '"y']


def test_xml_leaf_names_any_other_node_by_its_type() -> None:
    assert _xml_leaf(parse("")) == "Document"


@pytest.mark.parametrize(
    "color",
    [
        pytest.param("#12", id="hex-of-two-digits"),
        pytest.param("rgb(1 2, 3, 4)", id="space-inside-comma-syntax"),
        pytest.param("rgb(1, 2)", id="two-channels"),
        pytest.param("rgb(1, 2%, 3)", id="numbers-and-percentages-mixed"),
    ],
)
def test_css_semantics_check_flags_an_invalid_color_made_valid(color: str) -> None:
    finding = css_semantics_check(
        "<style></style><p>x</p>", lambda css: css.replace(color, "red"), stylesheet=f"p{{color:{color}}}"
    )
    assert finding == "computed color: invalid value became valid"


def test_css_sheet_grammar_skips_nesting_the_minifier_caps() -> None:
    with pytest.raises(OutOfScopeError):
        ORACLES["css-sheet-grammar"].check(f"{'a{' * 101}{'}' * 101}")


def test_xpath_entry_check_flags_a_compiled_expression_that_disagrees(mocker: MockerFixture) -> None:
    mocker.patch("fuzz.round_trip_oracles.XPath", autospec=True, side_effect=lambda _expression: lambda _node: [])
    assert xpath_entry_check(json.dumps({"html": "<p>x</p>", "xpath": "//p"})) == "XPath()() != xpath()"


def _no_match(selector: str) -> SimpleNamespace:
    real = compile_selector(selector)
    return SimpleNamespace(
        select=lambda _node: [], filter=real.filter, select_one=real.select_one, closest=real.closest
    )


def _no_closest(selector: str) -> SimpleNamespace:
    real = compile_selector(selector)
    return SimpleNamespace(select=real.select, filter=real.filter, select_one=real.select_one, closest=lambda _: None)


@pytest.mark.parametrize(
    ("matcher", "finding"),
    [
        pytest.param(_no_match, "Matcher != select()", id="matcher-selects-nothing"),
        pytest.param(_no_closest, "closest() != nearest matching ancestor", id="closest-finds-nothing"),
    ],
)
def test_selector_entry_check_flags_a_matcher_that_disagrees(
    mocker: MockerFixture, matcher: Callable[[str], SimpleNamespace], finding: str
) -> None:
    mocker.patch("fuzz.round_trip_oracles.compile_selector", autospec=True, side_effect=matcher)
    assert selector_entry_check(json.dumps({"html": "<div><p>x</p></div>", "css": "p"})) == finding


def test_selector_entry_check_compares_scoped_select_with_document_matches() -> None:
    # the generator never draws :scope: from an element it names that element, from the document the root, so a scoped
    # select and the document's match set part ways by definition
    case = json.dumps({"html": "<div><p>a</p></div>", "css": ":scope > p"})
    assert selector_entry_check(case) == "scoped select() != matching descendants"


def _span(start: int, end: int, line: int = 1) -> SourceSpan:
    return SourceSpan(line, start, start, line, end, end)


def _moved(tag: str, edit: Callable[[SourceLocation], SourceLocation]) -> Callable[[Element], SourceLocation | None]:
    # The real source locations, with the first ``tag`` element's location passed through ``edit``.
    moved: list[Element] = []

    def locate(element: Element) -> SourceLocation | None:
        location = element.source_location
        if location is None or element.tag != tag or (moved and moved[0] != element):
            return location
        moved[:1] = [element]
        return edit(location)

    return locate


@pytest.mark.parametrize(
    ("markup", "locate", "finding"),
    [
        pytest.param(
            "<p a=1>x</p>",
            _moved("p", lambda location: location._replace(start_tag=_span(0, 99))),
            "start tag span empty or outside the source",
            id="far",
        ),
        pytest.param(
            "<p a=1>x</p>",
            _moved("p", lambda location: location._replace(start_tag=_span(0, 7, line=2))),
            "start tag line or column disagrees with offset",
            id="wrong-line",
        ),
        pytest.param(
            "<p>a</p>\n<p>b</p>",
            _moved("p", lambda location: location._replace(start_tag=SourceSpan(2, 0, 9, 2, 3, 12))),
            "source_line/source_col != start tag start",
            id="other-start-tag",
        ),
        pytest.param(
            "<p a=1>x</p>",
            _moved("p", lambda location: location._replace(end_tag=_span(8, 99))),
            "end tag span empty or outside the source",
            id="end-far",
        ),
        pytest.param(
            "<p a=1>x</p>",
            _moved("p", lambda location: location._replace(attrs={"a": _span(3, 99)})),
            "attribute span empty or outside the source",
            id="attribute-far",
        ),
        pytest.param(
            "<p a=1>x</p>",
            _moved("p", lambda location: location._replace(attrs={"a": _span(5, 6)})),
            "attribute span does not begin with its name",
            id="attribute-value-only",
        ),
        pytest.param(
            "<p><b>x</b></p>",
            _moved("p", lambda location: location._replace(end_tag=_span(7, 15))),
            "tag spans overlap",
            id="overlap",
        ),
    ],
)
def test_span_check_flags_a_misplaced_span(
    markup: str, locate: Callable[[Element], SourceLocation | None], finding: str
) -> None:
    assert span_check(markup, locate) == finding


def test_span_check_flags_spans_a_comment_prefix_does_not_shift() -> None:
    # "<p>x" takes the 12-character prefix <!--\nxxxx-->, so its shifted span starts past it and reads as missing
    finding = span_check(
        "<p>x",
        lambda element: (
            location
            if (location := element.source_location) is not None and location.start_tag.start_offset < 12
            else None
        ),
    )
    assert finding == "a comment prefix shifted spans inexactly"


def test_span_check_flags_a_comment_prefix_that_changes_the_tree(mocker: MockerFixture) -> None:
    real = parse
    mocker.patch(
        "fuzz.round_trip_oracles.parse",
        autospec=True,
        side_effect=lambda markup, **options: real("<i>x</i>" if markup.startswith("<!--") else markup, **options),
    )
    assert span_check("<p>x</p>") == "a comment prefix changed the tree"


def test_span_check_flags_incremental_spans_that_differ(mocker: MockerFixture) -> None:
    mocker.patch("fuzz.round_trip_oracles.IncrementalParser", _OtherIncremental)
    assert span_check("<p>x</p>") == "IncrementalParser spans != parse() spans"


class _OtherIncremental:
    # An IncrementalParser stand-in whose finished tree is not the one it was fed.
    def __init__(self, **_options: bool) -> None:
        return

    def feed(self, _chunk: str) -> None:  # ruff:ignore[unused-self]  # IncrementalParser.feed
        return

    def close(self) -> Node:  # ruff:ignore[unused-self]  # IncrementalParser.close
        return parse("<em>x</em>", source_locations=True)


@pytest.mark.parametrize("name", ["html-fixpoint", "css-fixpoint", "style-fixpoint", "js-fixpoint"])
def test_corpus_seeds_reach_every_seeded_oracle(name: str) -> None:
    seeds = ORACLES[name].seeds()
    assert (bool(seeds), all(isinstance(seed, str) for seed in seeds)) == (True, True)


@pytest.fixture
def fresh_corpus() -> Iterator[None]:
    _corpus.cache_clear()
    yield
    _corpus.cache_clear()


@pytest.mark.usefixtures("fresh_corpus")
def test_corpus_names_the_tox_env_when_a_seed_source_is_missing(mocker: MockerFixture, tmp_path: Path) -> None:
    mocker.patch("fuzz.round_trip_oracles._ROOT", tmp_path)
    with pytest.raises(FileNotFoundError, match="tox -e fuzz-round-trip checks out the seed submodules"):
        ORACLES["html-fixpoint"].seeds()
