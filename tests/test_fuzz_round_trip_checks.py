from __future__ import annotations

import hashlib
import io
import json
import os
import random
import runpy
import shutil
import sys
from collections import Counter
from dataclasses import replace
from functools import partial
from pathlib import Path
from subprocess import CompletedProcess, run  # ruff:ignore[suspicious-subprocess-import]  # fixed test commands
from typing import TYPE_CHECKING, Final, NamedTuple, cast

import html5lib
import pytest
from fuzz.atheris_corpora import CorpusProfile, write_corpora
from fuzz.atheris_corpora import main as corpus_main
from fuzz.atheris_corpora import main as fuzz_atheris_corpora_main
from fuzz.atheris_driver import fuzz
from fuzz.atheris_header import BYTEWISE, HEADER_SIZE, SEED_HEADER, Header, feed_chunks, split_header
from fuzz.atheris_invariants import assert_invariant
from fuzz.atheris_javascript_targets import javascript_observation, javascript_targets
from fuzz.atheris_registry import Target, validate_owners
from fuzz.atheris_runtime import (
    build_runtime,
    failure_hook,
    rejecting_callback,
    rejection_hook,
)
from fuzz.atheris_runtime import (
    main as fuzz_atheris_runtime_main,
)
from fuzz.atheris_targets import MODULES, main, owner_inventory, public_modules, public_targets
from fuzz.content_targets import (
    content_targets,
    detector_check,
    minifier_check,
    minifier_observation,
    sanitizer_check,
    sanitizer_observation,
    stdlib_check,
    stdlib_observation,
    url_check,
)
from fuzz.css_custom_oracles import (
    UnsupportedCssCustomCaseError,
    css_custom_check,
    css_custom_controls,
    css_custom_generate,
    css_custom_seeds,
)
from fuzz.dom_targets import DomObservation, dom_observation, dom_targets
from fuzz.encoding_structure_generators import encoding_grammar
from fuzz.generation_targets import encoding_observation, generation_targets
from fuzz.html5lib_reference import html5lib_parser, parse_reference
from fuzz.html_structure_generators import html_grammar_complete
from fuzz.idna_nfc_oracles import (
    UnsupportedIdnaNfcCaseError,
    idna_nfc_check,
    idna_nfc_controls,
    idna_nfc_generate,
    idna_nfc_seeds,
)
from fuzz.markdown_structure_generators import (
    MarkdownProfileError,
    markdown_grammar,
    markdown_html_check,
    markdown_source_check,
)
from fuzz.parser_byte_oracles import (
    UnsupportedParserCaseError,
    parser_bytes_check,
    parser_bytes_controls,
    parser_bytes_generate,
    parser_bytes_seeds,
)
from fuzz.parser_targets import (
    document_observation,
    fragment_observation,
    incremental_observation,
    parser_targets,
    token_observation,
)
from fuzz.reference_targets import (
    cli_observation,
    computed_observation,
    conformance_observation,
    cssom_observation,
    reference_targets,
    render_observation,
    schema_observation,
    selector_observation,
    transform_observation,
)
from fuzz.round_trip_oracles import (
    ORACLES,
    Floor,
    Oracle,
    OutOfScopeError,
    clean_url_check,
    css_semantics_check,
    encoding_decode_check,
    encoding_stream_check,
    fixpoint_check,
    html_check,
    idna_host_check,
    markdown_check,
    normalize_url_check,
    resolve_links_check,
    selector_entry_check,
    span_check,
    style_check,
    url_reparse_check,
    xml_check,
    xpath_entry_check,
)
from fuzz.round_trip_oracles import main as fuzz_css_custom_invariants_main
from fuzz.round_trip_oracles import (
    main as fuzz_encoding_invariants_main,
)
from fuzz.round_trip_oracles import main as fuzz_idna_invariants_main
from fuzz.round_trip_oracles import main as fuzz_idna_nfc_invariants_main
from fuzz.round_trip_oracles import main as fuzz_parser_byte_invariants_main
from fuzz.round_trip_oracles import (
    main as fuzz_resolve_links_invariants_main,
)
from fuzz.round_trip_oracles import (
    main as fuzz_url_invariants_main,
)
from fuzz.round_trip_oracles import main as fuzz_url_reparse_main
from fuzz.round_trip_oracles import main as fuzz_xml_island_invariants_main
from fuzz.round_trip_oracles import main as fuzz_xml_literal_invariants_main
from fuzz.structure_generators import (
    Generated,
    GenerationBudget,
    Grammar,
    Identifier,
    Production,
    compile_grammar,
    generate,
)
from fuzz.stylesheet_targets import stylesheet_observation, stylesheet_targets
from fuzz.xml_grammar_oracles import (
    UnsupportedXmlLiteralCaseError,
    xml_literal_check,
    xml_literal_controls,
    xml_literal_generate,
    xml_literal_seeds,
)
from fuzz.xml_island_oracles import (
    UnsupportedXmlIslandCaseError,
    xml_island_check,
    xml_island_controls,
    xml_island_generate,
    xml_island_seeds,
)

from turbohtml import (
    CData,
    Comment,
    Document,
    Element,
    Html,
    HTMLParseError,
    IncrementalParser,
    Node,
    SourceLocation,
    SourceSpan,
    Text,
    parse,
    parse_fragment,
    parse_xml,
)
from turbohtml.__main__ import main as fuzz_atheris_registry_main
from turbohtml.clean import Removed, minify_css, minify_css_inline
from turbohtml.convert import ExpressionError, css_to_xpath
from turbohtml.cssom import StyleDeclaration
from turbohtml.detect import EncodingDetector, EncodingMatch, detect
from turbohtml.extract import clean_url, normalize_url
from turbohtml.migration.stdlib import HTMLParser

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import TypedDict
    from xml.etree import ElementTree as ET

    import lxml.etree
    from fuzz.atheris_corpora import CorpusEntry, CorpusManifest
    from fuzz.rng_inline import Case as SchemaCase
    from fuzz.rng_labels import Verdict as RngVerdict
    from fuzz.xpath_anchored import Case as AnchoredCase
    from fuzz.xpath_anchored import Verdict as AnchoredVerdict
    from fuzz.xslt_inline import Case as XsltCase
    from fuzz.xslt_inline import Verdict as XsltVerdict
    from pytest_mock import MockType, SpyType

    class _ManifestEntry(TypedDict):
        target: str
        file: str
        productions: list[list[str]]

    class _Manifest(TypedDict):
        entries: list[_ManifestEntry]
        rejected: list[dict[str, str]]


def _xml(node: Node) -> str:
    return node.serialize(Html(xml=True))


@pytest.mark.parametrize(
    "name",
    [pytest.param(name, id=name) for name in sorted(ORACLES) if name != "js-names"],
)
def test_round_trip_negative_controls_fire(name: str) -> None:
    controls = ORACLES[name].controls()
    assert (len(controls) > 0, all(controls.values())) == (True, True)


@pytest.mark.parametrize(
    ("numeric", "expected"),
    [
        pytest.param(True, None, id="numeric-settles-on-third-pass"),
        pytest.param(False, "not a fixpoint: digit vs end", id="strict"),
    ],
)
def test_fixpoint_numeric_exception(*, numeric: bool, expected: str | None) -> None:
    assert fixpoint_check("w", _settles_on_numbers, numeric=numeric) == expected


def _settles_on_numbers(text: str) -> str:
    # the first pass tags the text, the second shortens its number and changes nothing else
    return text.replace("1.50", "1.5") if text.startswith("#") else f"#{text} 1.50"


def test_fixpoint_holds_for_minify_css() -> None:
    assert fixpoint_check("a{color:#ff0000;margin:0px 0px}", minify_css, numeric=True) is None


def test_fixpoint_skips_an_input_the_printer_rejects() -> None:
    with pytest.raises(OutOfScopeError):
        fixpoint_check("w", _reject, numeric=True)


def _reject(_text: str) -> str:
    msg = "rejected"
    raise ValueError(msg)


def test_fixpoint_flags_a_printer_rejecting_its_own_output() -> None:
    assert fixpoint_check("w", _reject_own_output, numeric=True) == "rejects its own output"


def _reject_own_output(text: str) -> str:
    return _reject(text) if text.startswith("#") else f"#{text}"


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<p>a &amp; b <b title='x\"y'>c</b></p>", id="escapes"),
        pytest.param("<p><table><d><form>", id="quirks-re-nesting-keeps-content"),
    ],
)
def test_html_check_passes_the_serializer(markup: str) -> None:
    assert html_check(markup) is None


def test_html_check_flags_a_serializer_that_drops_content() -> None:
    assert html_check("<p>a<b>c</b></p>", lambda node: node.serialize().replace("<b>", "", 1)) == (
        "document reparse changed content"
    )


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<plaintext>x", id="plaintext"),
        pytest.param("<pre>&#13;x</pre>", id="carriage-return"),
        pytest.param("<a><table><a>x", id="nested-anchor"),
        pytest.param("<script><!--<script></script>x", id="script-double-escape"),
        pytest.param(f"{'<div>' * 510}<table><tr><td>x", id="flattened-at-the-depth-cap"),
    ],
)
def test_html_check_skips_trees_the_standard_does_not_round_trip(markup: str) -> None:
    with pytest.raises(OutOfScopeError):
        html_check(markup)


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<p a=1>x<svg><circle r=1></circle></svg>", id="nested-content"),
        pytest.param("<p><!--end-\x01--></p>", id="comment-trailing-hyphen-after-control"),
        pytest.param("<p><!--a-\x01-b--></p>", id="comment-double-hyphen-across-control"),
        pytest.param("!d[<!--" + "\x06" * 123 + ">-->><!----><!---->\x1c!", id="comment-leading-controls"),
        pytest.param("<svg><template><title><i></template>>", id="svg-template-text"),
        pytest.param("<svg><template><title><i></template><b>", id="svg-template-element"),
    ],
)
def test_xml_check_passes_the_serializer(markup: str) -> None:
    assert xml_check(markup) is None


def test_xml_check_drops_invalid_namespace_declaration() -> None:
    assert xml_check("<p xmlns:foo>") is None


def test_xml_check_normalizes_processing_instruction_space_after_invalid_character() -> None:
    assert xml_check("<p><?foo \x00\tbar?></p>") is None


@pytest.mark.parametrize("markup", ["<!DOCTYPE", "<d<>", "<z:>", "<l :>"])
def test_xml_check_accepts_dropped_invalid_names(markup: str) -> None:
    assert xml_check(markup) is None


@pytest.mark.parametrize("markup", ["<z:b>", "<l a:c>", "<xmlns:m>", "<z:1>", "<p xmlns:z=u><z:b z:c=1>"])
def test_xml_check_passes_prefixed_names(markup: str) -> None:
    assert xml_check(markup) is None


@pytest.mark.parametrize("markup", ["<svg><xlink:1>", "<p xml:-a=1>", "<p xmlns:z=u><z:1>"])
def test_xml_check_skips_bound_prefix_before_no_local_name(markup: str) -> None:
    with pytest.raises(OutOfScopeError):
        xml_check(markup)


@pytest.mark.parametrize("markup", ['<!DOCTYPEL PUBLIC"<', '<!DOCTYPEl PUBLIC"<""'])
def test_xml_check_waives_unrepresentable_doctype_metadata(markup: str) -> None:
    assert xml_check(markup) is None


@pytest.mark.parametrize(
    ("markup", "serialize", "expected"),
    [
        pytest.param(
            "<p>a&amp;b</p>",
            lambda node: _xml(node).replace("&amp;", "&"),
            "parse_xml rejects the XML serialization",
            id="not-well-formed",
        ),
        pytest.param(
            "<p a=1>x</p>",
            lambda node: _xml(node).replace(' a="1"', ""),
            "xml re-read tree differs: < vs <",
            id="dropped-attribute",
        ),
    ],
)
def test_xml_check_flags_a_broken_serializer(markup: str, serialize: Callable[[Node], str], expected: str) -> None:
    assert xml_check(markup, serialize) == expected


def test_xml_check_waives_the_tree_for_content_xml_cannot_hold() -> None:
    assert xml_check("<!--a--b--><p a=1>x", lambda node: _xml(node).replace(' a="1"', "")) is None


def test_style_check_passes_the_declaration_printer() -> None:
    assert style_check("color : RED;; margin:0 auto !important; x: 'a;b'") is None


def test_style_check_flags_a_reader_that_changes_a_value() -> None:
    assert style_check("a:b", lambda text: StyleDeclaration.parse(text.replace(": ", ":x", 1))) == (
        "declarations differ after re-read"
    )


def test_markdown_check_passes_to_markdown() -> None:
    assert markdown_check("<h2>t</h2><p>*a* and <em>b</em></p><ul><li>c</li></ul>") is None


@pytest.mark.parametrize(
    "markup",
    [
        "<ol><li><i> </i></><li>&",
        "<ul><li><d> <i><li>/",
        pytest.param("<strong><b><<b>😀</b></b><b>*", id="strong-bold-emoji-star"),
        pytest.param("<em><code>\\</code></em><b><del>*<br></b>&", id="code-backslash-misnested-del"),
        "<table><td>&nbsp </><br>]",
        "<em><br>[<br>",
        pytest.param("d<b>😀=</b><del>;<strong>&gt", id="del-emoji-unclosed-strong-entity"),
        pytest.param("<b><b>\\ </b><strong>\\<g></b>~", id="escaped-space-tag-in-strong"),
        "><b><br> <br>",
        "<strong><br>x<br></strong>[",
        "><em><br><m><br><i>#<br></i>o",
        pytest.param("<ol><li><i><br></i><br><em><b>😀", id="list-italic-break-emoji"),
        "<br><strong>><br></strong><",
        pytest.param("<ol><li><i><br></i><br>><b>😀", id="list-break-stray-angle-emoji"),
        pytest.param(";<strong><b>d </b><b>\\<t", id="semicolon-strong-escaped-tag"),
        pytest.param("<strong><b></b></strong><p><i><br></i><br>é", id="empty-strong-paragraph-accent"),
        "<br><i>*<br></i> <",
        pytest.param("<del>[</del>\\<em><em>h|</em>>(<br><del><br><el", id="del-bracket-pipe-break-nest"),
        pytest.param('<ul><li><i><br></i><br><a href="k ">><em>ё', id="list-italic-break-link-angle"),
    ],
)
def test_markdown_check_accepts_equivalent_html(markup: str) -> None:
    assert markdown_check(markup) is None


def test_markdown_check_flags_unescaped_text() -> None:
    assert markdown_check("<p>*a*</p>", lambda node: node.text) == "not a fixpoint: '<' vs letter"


def test_markdown_check_keeps_nested_closing_runs_separate() -> None:
    assert markdown_check("<em><b>&</b>'<i>a\\</></em><strong>[") is None


def test_markdown_check_skips_a_block_inside_an_inline() -> None:
    with pytest.raises(OutOfScopeError):
        markdown_check("<del><pre>x</pre></del>")


def test_markdown_check_skips_reader_html_outside_the_meaning_model() -> None:
    with pytest.raises(OutOfScopeError):
        markdown_check("<p>y</p>", lambda node: "<audio>" if node.text else "y")


@pytest.mark.parametrize("markup", ["<em>_<br><br></em>)", "<del>y<br><br></del>>"])
def test_markdown_check_skips_adjacent_breaks_inside_inline(markup: str) -> None:
    with pytest.raises(OutOfScopeError):
        markdown_check(markup)


def test_markdown_check_skips_break_inside_table_cell_formatting() -> None:
    with pytest.raises(OutOfScopeError):
        markdown_check("<table><td><em>\\<i>😀</i><br>")


@pytest.mark.parametrize(
    "source",
    [
        "@media{[",
        pytest.param('@media{["\n', id="media-string-newline"),
        "a{font:x -E",
        pytest.param("\\1;-", id="escaped-digit-dash"),
        "0;@a}t",
        "@supports(){(x+2",
        "a{h:calc(+c(x+2",
        "a{t:''({",
        ":::before{x:1}",
        pytest.param("[/\n**/f\"\"]{x:''}", id="bracket-comment-newline-selector"),
        "@media{a b{{}}a b{f:1}a b{{()}}}",
    ],
)
def test_css_fixpoint_skips_incomplete_stylesheets(source: str) -> None:
    with pytest.raises(OutOfScopeError):
        ORACLES["css-fixpoint"].check(source)


def test_css_fixpoint_checks_balanced_quoted_braces() -> None:
    assert ORACLES["css-fixpoint"].check('a{color:"{"}') is None


def test_css_semantics_check_passes_minify_css() -> None:
    markup = "<style>p{color:#ff0000;margin:0px 1px}p{margin-top:0}div>p{z-index:01}</style><div><p>x</p></div>"
    assert css_semantics_check(markup) is None


def test_css_semantics_check_preserves_interleaved_margin_shorthand() -> None:
    markup = "<style>i{margin-right:0}i{margin:0 10px;margin-top:0;margin-bottom:0}i{margin-left:1.5px}</style><i></i>"
    assert css_semantics_check(markup) is None


@pytest.mark.parametrize(
    ("markup", "minify", "expected"),
    [
        pytest.param(
            "<style>p{color:red}</style><p>x",
            lambda css: css.replace("red", "#00f"),
            "computed color: value changed",
            id="value-changed",
        ),
        pytest.param(
            "<style>p{z-index:1.}</style><p>x",
            lambda css: css.replace("1.", "1"),
            "computed integer: invalid value became valid",
            id="invalid-became-valid",
        ),
        pytest.param(
            "<style>p{margin-top:1px}</style><p>x",
            lambda css: css.replace("1px", "1xx"),
            "computed length: valid value became invalid",
            id="valid-became-invalid",
        ),
        pytest.param(
            "<style>p{x-unknown:1}</style><p>x",
            lambda css: "" if "color:red" in css else css,
            "selector rule dropped",
            id="selector-dropped",
        ),
        pytest.param(
            "<style>p{x-unknown:1}</style><p>x",
            lambda css: css.replace("p{color", "p::{color"),
            "minified selector does not parse",
            id="selector-unparsable",
        ),
        pytest.param(
            "<style>div>b{x-unknown:1}</style><div><p><b>x</b></p></div>",
            lambda css: css.replace(">", " "),
            "selector match set differs",
            id="selector-rewritten",
        ),
    ],
)
def test_css_semantics_check_flags_a_broken_minifier(markup: str, minify: Callable[[str], str], expected: str) -> None:
    assert css_semantics_check(markup, minify) == expected


def test_css_semantics_check_skips_a_document_without_style() -> None:
    with pytest.raises(OutOfScopeError):
        css_semantics_check("<p>x")


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param(
            "<style>i{margin-right:0}i{margin:0 1px 1r;margin-top:0;margin-bottom:0px}</style><i></i>",
            id="invalid-unit",
        ),
        pytest.param("<style>body{padding:0 a, b}</style>", id="unsupported-token"),
        pytest.param("<style>body{padding:0 f}</style>", id="unsupported-padding-keyword"),
        pytest.param("<style>body{margin:0 f}</style>", id="unsupported-margin-keyword"),
        pytest.param("<style>body{border-width:0 f}</style>", id="unsupported-border-keyword"),
    ],
)
def test_css_semantics_check_skips_invalid_distributive_shorthand(markup: str) -> None:
    with pytest.raises(OutOfScopeError):
        css_semantics_check(markup)


def test_css_semantics_check_keeps_supported_shorthand_keywords() -> None:
    markup = "<style>i{margin:0 auto;border-width:thin thick}</style><i></i>"
    assert css_semantics_check(markup) is None


def test_css_semantics_generator_meets_comparison_floor() -> None:
    oracle: Final[Oracle] = ORACLES["css-semantics"]
    rng: Final[random.Random] = random.Random(3456)  # ruff: ignore[suspicious-non-cryptographic-random-usage] - Reproducible samples.
    cases: Final[list[str]] = [oracle.generate(rng) for _ in range(1000)]
    assert sum(oracle.check(case) is None for case in cases) >= 950


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("//p", id="node-set"),
        pytest.param("count(//p) div 0", id="number"),
        pytest.param("0 div 0", id="nan"),
        pytest.param("string(//p)", id="string"),
        pytest.param("//p[", id="error"),
    ],
)
def test_xpath_entry_check_passes_the_entry_points(expression: str) -> None:
    assert xpath_entry_check(json.dumps({"html": "<p>a</p><p>b</p>", "xpath": expression})) is None


@pytest.mark.parametrize(
    ("expression", "check", "expected"),
    [
        pytest.param(
            "//p",
            partial(xpath_entry_check, iterate=lambda node, expression: list(node.xpath_iter(expression))[1:]),
            "list(xpath_iter()) != xpath()",
            id="iterator-drops-an-item",
        ),
        pytest.param(
            "//p",
            partial(xpath_entry_check, first=lambda node, expression: list(node.xpath_iter(expression))[-1]),
            "xpath_one() != first item",
            id="one-returns-the-last",
        ),
        pytest.param(
            "//p[",
            partial(xpath_entry_check, first=lambda _node, _expression: None),
            "entry points disagree on raising",
            id="one-swallows-the-error",
        ),
    ],
)
def test_xpath_entry_check_flags_a_broken_entry_point(
    expression: str, check: Callable[[str], str | None], expected: str
) -> None:
    assert check(json.dumps({"html": "<p>a</p><p>b</p>", "xpath": expression})) == expected


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param("div > .a, p:first-child", id="translatable"),
        pytest.param(":dir(ltr)", id="untranslatable"),
    ],
)
def test_selector_entry_check_passes_the_entry_points(selector: str) -> None:
    case = {"html": "<!DOCTYPE html><div><p class=a dir=ltr>x</p><p>y</p></div>", "css": selector}
    assert selector_entry_check(json.dumps(case)) is None


def test_selector_entry_check_flags_a_broken_translation() -> None:
    case = json.dumps({"html": "<p>x</p>", "css": "p"})
    assert selector_entry_check(case, lambda selector: css_to_xpath(selector, prefix="child::")) == (
        "xpath(css_to_xpath()) != select()"
    )


def test_selector_entry_check_skips_an_invalid_selector() -> None:
    with pytest.raises(OutOfScopeError):
        selector_entry_check(json.dumps({"html": "<p>x</p>", "css": "p["}))


def test_selector_entry_check_skips_a_translation_nested_too_deeply() -> None:
    # the selector parser nests deeper than the XPath parser, which refuses the translation as its evaluator would
    depth = 64 + 26
    selector = f"{':is(' * depth}p{')' * depth}"
    with pytest.raises(OutOfScopeError):
        selector_entry_check(json.dumps({"html": "<p>x</p>", "css": selector}))


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<!DOCTYPE html><div class=a\r\nid=b>x</div>\r\n<p>y<img src=x><b>z</b>", id="ordinary-tags"),
        pytest.param("<Wİt>", id="unicode-tag-name"),
    ],
)
def test_span_check_passes_the_parser(html: str) -> None:
    assert span_check(html) is None


def _late_start(location: SourceLocation) -> SourceLocation:
    start = location.start_tag
    return location._replace(
        start_tag=start._replace(start_offset=start.start_offset + 1, start_col=start.start_col + 1)
    )


def _attribute_outside(location: SourceLocation) -> SourceLocation:
    return location._replace(attrs=dict.fromkeys(location.attrs, location.end_tag or location.start_tag))


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        pytest.param(_late_start, "start tag span does not slice <name ...>", id="start-one-late"),
        pytest.param(
            lambda location: location._replace(end_tag=location.start_tag),
            "end tag span does not slice </name> after the start tag",
            id="end-tag-at-the-start-tag",
        ),
        pytest.param(_attribute_outside, "attribute span outside its start tag or overlapping", id="attribute-outside"),
    ],
)
def test_span_check_flags_broken_spans(edit: Callable[[SourceLocation], SourceLocation], expected: str) -> None:
    def locate(element: Element) -> SourceLocation | None:
        return None if (location := element.source_location) is None else edit(location)

    assert span_check("<p class=a>x</p>", locate) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(Header(7, 5, 3).encode() + b"<p>", (Header(7, 5, 3), b"<p>"), id="fields-then-payload"),
        pytest.param(
            Header(0, 300, 40).encode() + b"<p>", (Header(0, 300 % 115, 40 % 17), b"<p>"), id="modulo-by-size"
        ),
        pytest.param(Header(0, 0, 0).encode(), (Header(0, 0, 1), b""), id="zero-chunk-reads-as-one"),
        pytest.param(b"\x01\x02", (Header(0x0102, 0, 1), b""), id="short-input-reads-fewer-bytes"),
    ],
)
def test_atheris_header_split(data: bytes, expected: tuple[Header, bytes]) -> None:
    assert split_header(data) == expected


def test_atheris_header_seed_layout() -> None:
    assert (12, bytes(8) + (256).to_bytes(4, "big")) == (HEADER_SIZE, SEED_HEADER)


@pytest.mark.parametrize(
    ("data", "max_chunk", "expected"),
    [
        pytest.param(b"", 4, [b"", b"", b""], id="empty"),
        pytest.param(b"abcde", 2, [b"", b"ab", b"", b"cd", b"", b"e", b""], id="pieces"),
        pytest.param(
            b"a" * 150, 1, [b"", *(piece for _ in range(50) for piece in (b"a", b"")), b"a" * 100, b""], id="cap"
        ),
    ],
)
def test_atheris_header_feed_chunks_bytes(data: bytes, max_chunk: int, expected: list[bytes]) -> None:
    fed: list[bytes] = []
    feed_chunks(fed.append, data, max_chunk)
    assert fed == expected


def test_atheris_header_feed_chunks_text() -> None:
    fed: list[str] = []
    feed_chunks(fed.append, "水😀x", 1)
    assert fed == ["", "水", "", "😀", "", "x", ""]


def test_atheris_invariant_raises_oracle_failure() -> None:
    with pytest.raises(AssertionError, match=r"^not a fixpoint$"):
        assert_invariant(lambda _text: "not a fixpoint", "x")


def test_atheris_invariant_skips_out_of_scope_case() -> None:
    def out_of_scope(text: str) -> str | None:
        raise OutOfScopeError(text)

    assert_invariant(out_of_scope, "x")


def test_atheris_invariant_passes_held_oracle() -> None:
    seen: list[str] = []
    assert_invariant(seen.append, "x")
    assert seen == ["x"]


if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("name", "data"),
    [
        pytest.param("markdown-source", b"**kept**\n", id="markdown"),
        pytest.param("markdown-html", b"<p><strong>kept</strong></p>", id="html"),
        pytest.param("encoding-bytes", b"<p>kept</p><!--comment-->tail", id="encoding"),
    ],
)
def test_generation_public_consumers_accept_domain_bytes(name: str, data: bytes) -> None:
    target: Final[Target] = next(target for target in public_targets() if target.name == name)
    target.callback(data)
    assert (target.name, target.exports) == (name, ())


@pytest.mark.parametrize(
    ("check", "source"),
    [
        pytest.param(markdown_source_check, "<img src=x alt='op>A <a href=https://ok.example>safe</a>'>", id="source"),
        pytest.param(markdown_html_check, "<img src=x alt='k</a'>", id="html"),
        pytest.param(markdown_html_check, "<img src=x alt='a*b & c'>", id="punctuation-and-entity"),
        pytest.param(markdown_html_check, '<table><td><img alt="  ">', id="table-alt-spaces"),
        pytest.param(markdown_html_check, '<table><td><img src="a  b" alt="x">', id="table-src-spaces"),
        pytest.param(markdown_html_check, '<table><td><img src="x" title="c  d">', id="table-title-spaces"),
        pytest.param(markdown_source_check, '<table><td><a href="  ">', id="table-link-destination-spaces"),
        pytest.param(markdown_source_check, '<table><td><table><td><a href="  ">', id="nested-table-link-spaces"),
        pytest.param(markdown_html_check, "<table><td>d<br><p></p>", id="cell-break-before-empty-paragraph"),
        pytest.param(markdown_html_check, "<table><td><ul><li><pre>>\n", id="cell-list-pre-newline"),
    ],
)
def test_markdown_oracle_keeps_image_alt_escapes(check: Callable[[str], str | None], source: str) -> None:
    assert check(source) is None


def test_markdown_source_omits_hidden_title_in_pre() -> None:
    assert markdown_source_check("<pre/><title>") is None


@pytest.mark.parametrize("name", ["markdown-source", "markdown-html"])
def test_generation_public_consumers_reject_non_utf8(name: str) -> None:
    target: Final[Target] = next(target for target in public_targets() if target.name == name)
    with pytest.raises(UnicodeDecodeError):
        target.callback(b"\xff")


@pytest.mark.parametrize(
    ("name", "source"),
    [
        pytest.param("markdown-source", b"<video>unsupported</video>\n", id="markdown"),
        pytest.param("markdown-html", b"<video>unsupported</video>", id="html"),
    ],
)
def test_generation_public_consumers_reject_undeclared_profile(name: str, source: bytes) -> None:
    target: Final[Target] = next(target for target in public_targets() if target.name == name)
    with pytest.raises(MarkdownProfileError, match="no declared Markdown meaning"):
        target.callback(source)


def test_markdown_html_grammar_skips_trees_beyond_meaning_depth() -> None:
    with pytest.raises(OutOfScopeError):
        ORACLES["markdown-html-grammar"].check(f"{'<div>' * 130}x{'</div>' * 130}")


def test_markdown_source_grammar_skips_undeclared_html() -> None:
    with pytest.raises(OutOfScopeError):
        ORACLES["markdown-source-grammar"].check("<video>unsupported</video>\n")


def test_markdown_source_keeps_deep_list_paragraph() -> None:
    assert markdown_source_check(f"{'<ul><li>' * 9}s\n\n1") is None


@pytest.mark.parametrize(
    ("source", "markdown", "expected"),
    [
        pytest.param("<a href=x><ul><li><b>y<p>1</p></b></li></ul></a>", "[**y 1**](x)", None, id="one-run-in-link"),
        pytest.param("<h1><blockquote><s>y<p>1</p></s></blockquote></h1>", "# ~~y 1~~", None, id="one-run-in-heading"),
        pytest.param(
            "<a href=x><ul><li><b>y<pre>c</pre>1</b></li></ul></a>", "[**y `c` 1**](x)", None, id="one-run-over-code"
        ),
        pytest.param(
            "<a href=x><ul><li><b>y<p>1</p></b></li></ul></a>",
            "[**y** **1**](x)",
            "Markdown conversion changes meaning",
            id="one-run-split",
        ),
        pytest.param(
            "<a href=x><ul><li><b>y</b></li><li><b>1</b></li></ul></a>",
            "[**y 1**](x)",
            "Markdown conversion changes meaning",
            id="two-runs-joined",
        ),
        pytest.param("<h2><ul><li><em><pre>x</pre></em></li></ul></h2>", "## *`x`*", None, id="run-around-code-alone"),
        pytest.param(
            "<h2><ul><li><em><pre>x</pre></em></li></ul></h2>",
            "## `x`",
            "Markdown conversion changes meaning",
            id="run-around-code-dropped",
        ),
        pytest.param(
            "<h2><blockquote><s><b>a<p>b</p></b></s></blockquote></h2>", "## ~~**a b**~~", None, id="nested-runs-joined"
        ),
        pytest.param(
            "<h2><blockquote><s><b>a<p>b</p></b></s></blockquote></h2>",
            "## ~~**a** **b**~~",
            "Markdown conversion changes meaning",
            id="nested-runs-split",
        ),
    ],
)
def test_markdown_oracle_flattens_spread_emphasis_as_one_run(source: str, markdown: str, expected: str | None) -> None:
    # emphasis split around the blocks of a list item or quote is still one element when a link or heading puts those
    # blocks on one line
    assert markdown_html_check(source, lambda _node: markdown) == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("x <br><a href=~>", id="space-and-break-before-an-empty-link"),
        pytest.param("y <a href=~><br>", id="space-before-a-link-of-a-break"),
        pytest.param("<br><a href=~><a href=~><hr>", id="break-before-spaced-empty-links"),
        pytest.param("<b><p>x <a href=~></a></p></b>", id="space-in-a-spread-run-before-an-empty-link"),
        pytest.param("<h1><a href=~></a><a href=~><br></a></h1>", id="space-written-between-empty-links"),
        pytest.param("<img><a href=~></p><br>", id="space-written-between-an-image-and-an-empty-link"),
        pytest.param("<p>x<br><s><a href=~></a> <a href=~></a></s></p>", id="break-before-a-run-of-spaced-empty-links"),
    ],
)
def test_markdown_oracle_ends_the_line_before_what_draws_nothing(source: str) -> None:
    assert markdown_html_check(source) is None


def test_markdown_oracle_keeps_text_before_what_draws_nothing() -> None:
    assert markdown_html_check("x <br><a href=~>", lambda _node: "[](~)") == "Markdown conversion changes meaning"


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<a href="/t"><p>x<br></p>y</a>', id="paragraph-break-in-link-text"),
        pytest.param("<table><td><p>x<br></p>y</table>", id="paragraph-break-in-a-cell"),
        pytest.param('<a href="/t"><ul><li><br></ul>y</a>', id="break-only-item-in-link-text"),
        pytest.param("<a><p>x<br></p>y</a>", id="paragraph-break-in-an-anchor-without-href"),
        pytest.param("<table><td><h2><ul><li><br><p>y</table>", id="break-in-a-list-a-cell-writes-as-html"),
        pytest.param(
            "<table><td><ul><li><a href=~><p><br></p>y</a></ul></table>", id="link-in-a-list-a-cell-writes-as-html"
        ),
        pytest.param("<table><td><h1><ul><li><br>b</table>", id="break-in-a-heading-list-a-cell-writes-as-html"),
        pytest.param("<table><td><h1><table><td>a<br>b</table></table>", id="break-in-a-heading-table-in-a-cell"),
        pytest.param("<table><td><ul><li><h2>a<br>b</ul></table>", id="heading-break-in-a-list-a-cell-writes-as-html"),
        pytest.param("<a href=~><table><td><ul><li><h2><br>y</table></a>", id="heading-break-in-a-table-in-link-text"),
        pytest.param("<h1><p>z <a href=~><p>x", id="space-before-an-empty-link-in-a-heading-block"),
        pytest.param("<h1><table><td>y<div><a href=~></table>x", id="space-before-an-empty-link-in-a-heading-table"),
    ],
)
def test_markdown_oracle_keeps_a_block_break_on_a_flattened_line(source: str) -> None:
    assert markdown_html_check(source) is None


def test_markdown_oracle_sees_a_block_break_lost_on_a_flattened_line() -> None:
    assert markdown_html_check('<a href="/t"><p>x<br></p>y</a>', lambda _node: "[x y](/t)") == (
        "Markdown conversion changes meaning"
    )


@pytest.mark.parametrize(
    ("source", "kept", "lost"),
    [
        pytest.param('<a href="/t"><h1>a<br>b</h1></a>', "[a  \nb](/t)", "[a b](/t)", id="heading-in-link-text"),
        pytest.param(
            '<a href="/t"><h1><p>a<br>b</p></h1></a>', "[a  \nb](/t)", "[a b](/t)", id="heading-block-in-link-text"
        ),
        pytest.param(
            "<table><td><h1>a<br>b</table>", "| a<br>b |\n| --- |", "| a b |\n| --- |", id="heading-in-a-cell"
        ),
        pytest.param(
            "<table><td><h1><p>a<br>b</table>", "| a<br>b |\n| --- |", "| a b |\n| --- |", id="heading-block-in-a-cell"
        ),
        pytest.param(
            '<table><td><h1><a href="/t"><div>a<br>b</table>',
            "| [a<br>b](/t) |\n| --- |",
            "| [a b](/t) |\n| --- |",
            id="heading-link-block-in-a-cell",
        ),
    ],
)
def test_markdown_oracle_keeps_the_break_of_a_heading_flattened_into_a_line(source: str, kept: str, lost: str) -> None:
    # a heading in link text or a cell is part of that line, which holds a break, so a browser draws its break
    assert (
        markdown_html_check(source, lambda _node: kept),
        markdown_html_check(source, lambda _node: lost),
    ) == (None, "Markdown conversion changes meaning")


def test_markdown_oracle_reads_the_break_of_a_heading_line_as_a_space() -> None:
    # an ATX heading is one line (CommonMark 4.2), so a hard break written in it would end the heading
    assert (
        markdown_html_check("<h1>a<br>b</h1>", lambda _node: "# a b"),
        markdown_html_check("<h1>a<br>b</h1>", lambda _node: "# a  \nb"),
    ) == (None, "Markdown conversion changes meaning")


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        pytest.param("One", "One", None, id="reopened-destination"),
        pytest.param("Three", "Different", "Markdown conversion changes meaning", id="changed-text"),
        pytest.param("[One]({href})", "One", "Markdown conversion changes meaning", id="missing-authored-link"),
    ],
)
def test_markdown_oracle_accounts_for_lost_reopened_links(old: str, new: str, expected: str | None) -> None:
    href = f"/{'a' * 550}"
    source = f'<p><a href="{href}">One</p><p>Two</p><p>Three</p>'

    assert markdown_html_check(source, lambda node: node.to_markdown().replace(old.format(href=href), new)) == expected


_REOPENED_HREF: Final[str] = f"/{'a' * 299}"
# the budget left after the first copy pays falls short for the second and fourth copies alone
_REOPENED_TEXTS: Final[tuple[str, ...]] = ("b" * 10, "c" * 40, "d" * 10, "e" * 300, "f")


def _reopened(before: str = "", inside: str = "", title: str = "") -> str:
    paragraphs = "".join(f"<p>{text}{inside if not index else ''}" for index, text in enumerate(_REOPENED_TEXTS))
    return f'{before}<p><a href="{_REOPENED_HREF}"{title}>a{paragraphs}'


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            f"example>safe<b>p>ple><p>A <a href={'~' * 94}><p>h<p> <p> <p>old</b>.", id="paid-after-an-unpaid-copy"
        ),
        pytest.param(_reopened(), id="two-unpaid-copies-apart"),
        pytest.param(_reopened(title=f' title="{"t" * 50}"'), id="title"),
        pytest.param(_reopened(inside=f"<script>{'x' * 100}</script>"), id="unwritten-text"),
        pytest.param(_reopened(inside=f"<!--{'x' * 100}-->"), id="comment"),
        pytest.param(_reopened(inside=f"<code>{'x' * 100}</code>"), id="code-span-text"),
        pytest.param(_reopened(f'<pre><code class="language-{"p" * 100}">z</code></pre>'), id="fence-language"),
        pytest.param(_reopened(f'<pre><code class="language-{"p" * 100}!">z</code></pre>'), id="invalid-language"),
        pytest.param(_reopened(f'<pre><code class="language-{"p" * 100}">z</code><b>q</b></pre>'), id="two-elements"),
        pytest.param(_reopened(f'<pre>q<code class="language-{"p" * 100}">z</code></pre>'), id="text-beside-code"),
        pytest.param(_reopened(f'<pre><code class="language-{"p" * 100}">z</code> </pre>'), id="space-beside-code"),
    ],
)
def test_markdown_oracle_drops_the_reopened_links_the_budget_leaves_unpaid(source: str) -> None:
    assert markdown_html_check(source) is None


@pytest.mark.parametrize(
    ("linked", "expected"),
    [
        pytest.param((0, 2, 4), None, id="unpaid-copies"),
        pytest.param((0, 1, 4), "Markdown conversion changes meaning", id="paid-copy-dropped-instead"),
    ],
)
def test_markdown_oracle_checks_which_reopened_links_are_dropped(linked: tuple[int, ...], expected: str | None) -> None:
    paragraphs = (
        f"[{text}]({_REOPENED_HREF})" if index in linked else text for index, text in enumerate(_REOPENED_TEXTS)
    )
    markdown = "\n\n".join((f"[a]({_REOPENED_HREF})", *paragraphs))

    assert markdown_html_check(_reopened(), lambda _node: markdown) == expected


@pytest.mark.parametrize(
    ("data", "encoding", "sniff", "expected"),
    [
        pytest.param(b"<p>\xe9</p>", "windows-1252", False, "é", id="fixed"),
        pytest.param(b"\xef\xbb\xbf<p>\xc3\xa9</p>", "windows-1252", False, "é", id="utf8-bom-overrides-fixed"),
        pytest.param(
            b"\xff\xfe" + "<p>é</p>".encode("utf-16-le"), "UTF-16BE", False, "é", id="utf16-bom-overrides-fixed"
        ),
        pytest.param(b"\xff\xfe" + "<p>é</p>".encode("utf-16-le"), "UTF-8", True, "é", id="utf16-bom"),
        pytest.param(b"<meta charset=windows-1252><p>\xe9</p>", "UTF-8", True, "é", id="prescan"),
        pytest.param(b" " * 1025 + b"<meta charset=windows-1251><p>\xc0</p>", "UTF-8", True, "\u0410", id="late-meta"),
        pytest.param(b"<p>a<!--c-->b<strong>c</strong>d</p>", "UTF-8", False, "abcd", id="comment-tails"),
        pytest.param(b"<select><style>\x00", "UTF-8", False, "\ufffd", id="select-style-nul"),
        pytest.param(b"<select><title>\x00", "UTF-8", False, "\ufffd", id="select-title-nul"),
        pytest.param((f"{'<div>' * 1200}x{'</div>' * 1200}").encode(), "UTF-8", False, "x", id="deep-tree"),
        pytest.param(b"</head> <head><title>t", "UTF-8", False, "t ", id="duplicate-head-after-head"),
        pytest.param(b"</head> <html><title>t", "UTF-8", False, "t ", id="redundant-html-after-head"),
    ],
)
def test_encoding_mutation_context(data: bytes, encoding: str, expected: str, *, sniff: bool) -> None:
    assert encoding_observation(data, encoding, sniff=sniff) == expected


def test_generation_unknown_execution_codec() -> None:
    with pytest.raises(LookupError):
        generation_targets("missing")


@pytest.mark.parametrize(
    ("profile", "grammar", "production", "context"),
    [
        pytest.param("markdown-source", markdown_grammar(), "markdown:reference", (None, False), id="markdown"),
        pytest.param("markdown-html", markdown_grammar(html=True), "markdown-html:thematic", (None, False), id="html"),
        pytest.param(
            "encoding", encoding_grammar(), "encoding:codec:windows-1252", ("windows-1252", False), id="fixed"
        ),
        pytest.param("encoding", encoding_grammar(), "encoding:bom:utf-16le", ("UTF-16LE", True), id="bom"),
    ],
)
def test_generation_corpus_preserves_context(
    tmp_path: Path, profile: CorpusProfile, grammar: Grammar, production: str, context: tuple[str | None, bool]
) -> None:
    case: Final[Generated] = generate(
        grammar, random.SystemRandom(), GenerationBudget(nodes=64, steps=256), force=production
    )
    manifest: Final[CorpusManifest] = write_corpora((case, case), grammar, tmp_path, profile)
    entry: Final[CorpusEntry] = manifest.entries[0]
    assert (
        (tmp_path / entry.file).read_bytes(),
        entry.encoding,
        entry.sniff,
        entry.sha256,
        len(tuple(tmp_path.glob(f"**/{entry.sha256}"))),
        manifest.entries[0] == manifest.entries[1],
        manifest.rejected,
    ) == (SEED_HEADER + case.data, *context, hashlib.sha256(SEED_HEADER + case.data).hexdigest(), 1, True, ())


def test_generation_corpus_rejects_changed_encoding_literal(tmp_path: Path) -> None:
    grammar: Final[Grammar] = encoding_grammar()
    case: Final[Generated] = generate(
        grammar, random.SystemRandom(), GenerationBudget(nodes=64, steps=256), force="encoding:codec:utf-8"
    )
    with pytest.raises(AssertionError, match="production literals"):
        write_corpora((replace(case, data=b"<p>wrong</p>"),), grammar, tmp_path, "encoding")


@pytest.mark.parametrize("profile", ["markdown-source", "markdown-html", "encoding"])
def test_generation_cli_sweeps_domain_productions(tmp_path: Path, profile: str) -> None:
    grammars: Final[dict[str, Grammar]] = {
        "encoding": encoding_grammar(),
        "markdown-source": markdown_grammar(html=False),
        "markdown-html": markdown_grammar(html=True),
    }
    assert (
        corpus_main(("--output", str(tmp_path), "--profile", profile, "--count", "0", "--sweep", "--budget", "64")) == 0
    )
    manifest: Final[_Manifest] = json.loads((tmp_path / "manifest.json").read_text())
    assert (len(manifest["entries"]), manifest["rejected"]) == (
        len(grammars[profile].productions),
        [],
    )


def test_generation_cli_execution_context(tmp_path: Path, mocker: MockerFixture) -> None:
    run: Final[MockType] = mocker.patch("fuzz.atheris_targets.fuzz", autospec=True)
    corpus: Final[Path] = tmp_path / "encoding"
    assert (
        main((
            "--target",
            "encoding-bytes",
            "--corpus",
            str(corpus),
            "--encoding",
            "windows-1252",
            "--sniff",
            "-atheris_runs=8",
        ))
        == 0
    )
    assert (json.loads(corpus.with_suffix(".json").read_text()), run.call_args.args[2]) == (
        {"target": "encoding-bytes", "exports": [], "corpus": str(corpus), "encoding": "windows-1252", "sniff": True},
        "encoding-bytes",
    )


def test_generation_preserves_qualified_owners() -> None:
    assert (len(owner_inventory()), len(public_targets())) == (225, 34)


@pytest.mark.parametrize(
    ("name", "data"),
    [
        pytest.param("markdown-source", b"**kept**", id="source"),
        pytest.param("markdown-html", b"<p><strong>kept</strong></p>", id="html"),
    ],
)
def test_generation_first_conversion_loss(name: str, data: bytes) -> None:
    target: Final[Target] = next(
        target
        for target in generation_targets(render=lambda node: node.to_markdown().replace("kept", "changed"))
        if target.name == name
    )
    with pytest.raises(AssertionError, match="changes meaning"):
        target.callback(data)


@pytest.mark.parametrize(
    "data", [pytest.param(b"<p>kept</p>", id="ordinary"), pytest.param(b"<select><style>\x00", id="select-style")]
)
def test_generation_changed_decoder_text(data: bytes) -> None:
    with pytest.raises(AssertionError, match="Encoded parser text differs"):
        encoding_observation(data, decode=lambda _data, _codec: "<p>wrong</p>")


def test_generation_reference_text_mismatch(mocker: MockerFixture) -> None:
    mocker.patch(
        "fuzz.generation_targets.parse_reference",
        autospec=True,
        return_value=html5lib.parse("<p>wrong</p>", namespaceHTMLElements=False),
    )
    with pytest.raises(AssertionError, match="Encoded parser text differs"):
        encoding_observation(b"<p>kept</p>")


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param("<svg></p>\0", "", id="svg-unmatched-p"),
        pytest.param("<math><mrow></p>\0", "", id="math-unmatched-p"),
        pytest.param("<svg>\0", "\ufffd", id="svg-null"),
        pytest.param("<svg></p>\0<svg>\0", "\ufffd", id="following-svg-null"),
    ],
)
def test_generation_foreign_unmatched_p_null(markup: str, expected: str) -> None:
    assert encoding_observation(markup.encode()) == expected


@pytest.mark.parametrize(
    ("nesting", "oracle_calls"),
    [
        pytest.param(500, 1, id="reference-at-limit"),
        pytest.param(501, 1, id="reference-past-limit"),
        pytest.param(2501, 0, id="parser-past-limit"),
    ],
)
def test_encoding_oracle_compares_deep_markup_up_to_the_nesting_limit(
    nesting: int, oracle_calls: int, mocker: MockerFixture
) -> None:
    parse_reference: Final[SpyType] = mocker.spy(html5lib.HTMLParser, "parse")
    assert encoding_observation((f"{'<div>' * nesting}kept").encode()) == "kept"
    assert parse_reference.call_count == oracle_calls


def test_encoding_oracle_matches_the_reference_past_the_tree_depth_cap(mocker: MockerFixture) -> None:
    parse_reference: Final[SpyType] = mocker.spy(html5lib.HTMLParser, "parse")
    data: Final[bytes] = (f">{'<div>' * 509}\x01\x00<table><tr><ud>a<=d>c<td>d").encode()
    assert encoding_observation(data) == ">\x01a<=d>cd"
    assert parse_reference.call_count == 1


def test_reference_clears_table_body_past_foreign_html() -> None:
    mathml: Final[str] = "{http://www.w3.org/1998/Math/MathML}"
    reference: Final[ET.Element | None] = parse_reference("<table><tbody><math><html></table>")
    assert reference is not None
    body: Final[ET.Element | None] = reference.find("body")
    assert body is not None
    assert [(child.tag, [nested.tag for nested in child]) for child in body] == [
        (f"{mathml}math", [f"{mathml}html"]),
        ("table", ["tbody"]),
    ]


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param("<table><a>1<p>2</a>3</table>", "123", id="adoption-foster-parented"),
        pytest.param("<a><b><i><u><s><div>x</a>y", "xy", id="adoption-drops-fourth-formatting"),
        pytest.param("<b><table><td></b><i></table>x", "x", id="adoption-out-of-scope"),
        pytest.param("<a>a<table><a>b</table>c</a>", "abc", id="adoption-nested-anchor"),
        pytest.param("<p><b></p></b>x", "x", id="adoption-closed-formatting"),
        pytest.param("<a><svg><tr><input></a>", "", id="adoption-foreign-block"),
        pytest.param("<div><a><b><div><div><div><div><div><div><div><div></a>", "", id="adoption-many-blocks"),
        pytest.param("<x><y></x>z", "z", id="end-tag-pops-to-match"),
        pytest.param("<head><template><li><p>x</template>", "x", id="head-template-implied-ends"),
        pytest.param("<template><template>x</template></template>", "x", id="nested-template"),
        pytest.param("<template><a>x</template><b>", "x", id="template-clears-formatting"),
        pytest.param("<template><select><option>x", "x", id="template-select-option"),
        pytest.param("<template><col>x", "", id="template-column"),
        pytest.param("<template><tr><table>x", "x", id="template-row-table"),
        pytest.param("<template><tr></tr></table>x", "x", id="template-body-table-end"),
        pytest.param("<template><tr></tr><caption>x", "x", id="template-body-caption"),
        pytest.param("<template><td></td></tr>x", "x", id="template-row-end-without-row"),
        pytest.param("<template><tbody></table>x", "x", id="template-tbody-table-end"),
        pytest.param("<template></table>x", "x", id="template-table-end"),
        pytest.param("<template><body>x</template>", "x", id="template-body"),
        pytest.param("<template><frameset>x</template>", "x", id="template-frameset"),
        pytest.param("<table><colgroup></template></table>", "", id="colgroup-template-end"),
        pytest.param("<table><colgroup> x <col></table>", "x  ", id="colgroup-mixed-text"),
        pytest.param("<select>a<select>b", "ab", id="select-in-select"),
        pytest.param("<select>a</select>b</select>c", "abc", id="select-end-without-select"),
        pytest.param("<option>a<option>b", "ab", id="option-outside-select"),
        pytest.param("<table><tbody><td>x</td><th>y<caption>z</table>", "xyz", id="table-body-cells"),
        pytest.param("<table>a<!DOCTYPE html>b</table>", "ab", id="table-text-doctype"),
        pytest.param("<table> <tr> </table>", "  ", id="table-whitespace"),
        pytest.param("<table><div> </table>", " ", id="table-whitespace-in-fostered"),
        pytest.param("<table><table>", "", id="table-in-table"),
        pytest.param("<table><td><pre>\nx</table>", "x", id="cell-pre-newline"),
        pytest.param("<frameset></frameset> a b", "  ", id="after-frameset-whitespace"),
        pytest.param("<div><frameset>", "", id="frameset-not-ok"),
        pytest.param("<body><body a=1>", "", id="second-body"),
        pytest.param("<p><li>x", "x", id="list-item-closes-p"),
        pytest.param("<li><div><li>x", "x", id="list-item-past-div"),
        pytest.param("<svg></br>x", "x", id="foreign-br-end"),
        pytest.param("<math><mi></p>x", "x", id="foreign-p-end"),
        pytest.param("<math><annotation-xml encoding=text/html></p>x", "x", id="integration-point-p-end"),
    ],
)
def test_encoding_oracle_agrees_with_the_reference_corrections(markup: str, expected: str) -> None:
    assert encoding_observation(markup.encode()) == expected


def test_reference_fragment_keeps_html5lib_reset() -> None:
    fragment: Final[ET.Element] = html5lib_parser(namespaceHTMLElements=False).parseFragment("<td>x", container="tr")
    assert [(child.tag, child.text) for child in fragment] == [("td", "x")]


def test_encoding_oracle_skips_an_html5lib_assert(mocker: MockerFixture) -> None:
    # elementInScope asserts on a target that is neither a name nor a node, inside html5lib's own tree builder
    mocker.patch.object(
        html5lib.HTMLParser, "parse", autospec=True, side_effect=lambda parser, _markup: parser.tree.elementInScope(0)
    )
    assert encoding_observation(b"<p>kept</p>") == "kept"


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(AssertionError("correction"), id="assert-outside-html5lib"),
        pytest.param(IndexError("pop from empty list"), id="other-exception"),
    ],
)
def test_encoding_oracle_raises_other_reference_failures(error: Exception, mocker: MockerFixture) -> None:
    mocker.patch.object(html5lib.HTMLParser, "parse", autospec=True, side_effect=error)
    with pytest.raises(type(error), match=str(error)):
        encoding_observation(b"<p>kept</p>")


@pytest.mark.parametrize(
    ("profile", "target"),
    [pytest.param("xml", "xml-schema", id="xml"), pytest.param("css-stylesheet", "css-stylesheet", id="css")],
)
def test_generation_cli_existing_domain_consumers(tmp_path: Path, profile: str, target: str) -> None:
    assert corpus_main(("--output", str(tmp_path), "--profile", profile, "--count", "1", "--budget", "512")) == 0
    manifest: Final[_Manifest] = json.loads((tmp_path / "manifest.json").read_text())
    assert ({entry["target"] for entry in manifest["entries"]}, manifest["rejected"]) == ({target}, [])


if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from turbohtml.clean import JSMinify

_JS_READER_REQUIRED: Final[pytest.MarkDecorator] = pytest.mark.skipif(
    shutil.which("node") is None
    or not (Path(__file__).parents[1] / "tools/bench/node/node_modules/eslint-scope").is_dir(),
    reason="Node and the pinned JavaScript reader packages are required",
)


@_JS_READER_REQUIRED
@pytest.mark.oracle
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(b"", "", id="empty"),
        pytest.param(b'consume ( "kept" , external );', 'consume("kept",external)', id="free-names"),
        pytest.param('consume("水😀");'.encode(), 'consume("水😀")', id="unicode"),
        pytest.param(b"let value = 1 + 2; consume(value);", "let value=1+2;consume(value)", id="unfolded"),
    ],
)
def test_javascript_exact_source(source: bytes, expected: str) -> None:
    assert javascript_observation(source) == expected


@_JS_READER_REQUIRED
@pytest.mark.oracle
@pytest.mark.parametrize(
    ("source", "error"),
    [
        pytest.param(b"\xff", UnicodeDecodeError, id="invalid-utf8"),
        pytest.param(b"(", OutOfScopeError, id="invalid-javascript"),
    ],
)
def test_javascript_callback_rejects_input(source: bytes, error: type[Exception]) -> None:
    with pytest.raises(error):
        javascript_targets()[0].callback(source)


@_JS_READER_REQUIRED
@pytest.mark.oracle
@pytest.mark.parametrize(
    ("source", "error", "message"),
    [
        pytest.param(b"(", OutOfScopeError, None, id="invalid-input-first"),
        pytest.param(b'consume("kept",external);', AssertionError, "not a fixpoint", id="valid-input-nonfixpoint"),
    ],
)
def test_javascript_rejects_independent_invalid_input_first(
    source: bytes, error: type[Exception], message: str | None
) -> None:
    def unstable(source: str, _options: JSMinify) -> str:
        return f"{source};"

    with pytest.raises(error, match=message):
        javascript_observation(source, unstable)


@_JS_READER_REQUIRED
@pytest.mark.oracle
@pytest.mark.parametrize(
    ("output", "message"),
    [
        pytest.param('consume("lost",external);', "static string", id="wrong-string"),
        pytest.param('invented("kept",external);', "free identifier", id="wrong-name"),
        pytest.param("(", "not JavaScript", id="invalid-output"),
    ],
)
def test_javascript_rejects_wrong_stable_output(output: str, message: str) -> None:
    def wrong(_source: str, _options: JSMinify) -> str:
        return output

    with pytest.raises(AssertionError, match=message):
        javascript_observation(b'consume("kept",external);', wrong)


@pytest.mark.oracle
def test_javascript_owns_public_minifier() -> None:
    assert owner_inventory()["turbohtml.clean.minify_js"] == "javascript"


@_JS_READER_REQUIRED
@pytest.mark.oracle
def test_javascript_cli_initializes_reader_and_routes_corpus(tmp_path: Path, mocker: MockerFixture) -> None:
    run: Final[MockType] = mocker.patch("fuzz.atheris_targets.fuzz", autospec=True)
    corpus: Final[Path] = tmp_path / "javascript"
    assert main(("--target", "javascript", "--corpus", str(corpus), "-atheris_runs=8")) == 0
    assert (json.loads(corpus.with_suffix(".json").read_text()), run.call_args.args[2]) == (
        {"target": "javascript", "exports": ["turbohtml.clean.minify_js"], "corpus": str(corpus)},
        "javascript",
    )


@_JS_READER_REQUIRED
@pytest.mark.oracle
@pytest.mark.parametrize(
    ("source", "error"),
    [
        pytest.param(b"(", "OutOfScopeError", id="syntax"),
        pytest.param(b"\xff", "UnicodeDecodeError", id="utf8"),
    ],
)
def test_javascript_corpus_rejects(tmp_path: Path, source: bytes, error: str) -> None:
    grammar: Final[Grammar] = compile_grammar(
        (Production(name="script", symbol="root", parts=(source,), nodes=1, origin="fixture:1"),), "root"
    )
    manifest: Final[CorpusManifest] = write_corpora(
        (generate(grammar, random.SystemRandom()),), grammar, tmp_path, "javascript"
    )
    assert (manifest.entries, tuple(entry.exception for entry in manifest.rejected)) == ((), (error,))


@_JS_READER_REQUIRED
@pytest.mark.oracle
def test_javascript_corpus_admits_valid_source(tmp_path: Path) -> None:
    source: Final[bytes] = b'consume("kept",external);'
    grammar: Final[Grammar] = compile_grammar(
        (Production(name="script", symbol="root", parts=(source,), nodes=1, origin="fixture:1"),), "root"
    )
    manifest: Final[CorpusManifest] = write_corpora(
        (generate(grammar, random.SystemRandom()),), grammar, tmp_path, "javascript"
    )
    assert (
        tuple(entry.target for entry in manifest.entries),
        tuple((tmp_path / entry.file).read_bytes() for entry in manifest.entries),
        tuple(entry.productions for entry in manifest.entries),
        manifest.rejected,
    ) == (("javascript",), (SEED_HEADER + source,), ((("script", "fixture:1"),),), ())


@_JS_READER_REQUIRED
@pytest.mark.oracle
def test_javascript_cli_dependency_failure_precedes_corpus_creation(tmp_path: Path) -> None:
    corpus: Final[Path] = tmp_path / "javascript"
    result: Final[CompletedProcess[str]] = run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed interpreter and owned CLI.
        [sys.executable, "-m", "fuzz.atheris_targets", "--target", "javascript", "--corpus", str(corpus)],
        env={
            **os.environ,
            "PATH": str(tmp_path),
            "PYTHONPATH": str(Path(__file__).parents[1] / "tools"),
            "GCOV_PREFIX": str(tmp_path / "gcda"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode, "required by the js-names oracle" in result.stderr, corpus.exists()) == (1, True, False)


@pytest.mark.parametrize(
    ("profile", "production", "source", "targets"),
    [
        pytest.param(
            "html",
            "html:document:fixture",
            b"<html><body><p>x</p></body></html>",
            ("html-document", "html-incremental", "html-tokenizer"),
            id="document",
        ),
        pytest.param("html", "html:fragment:fixture", b"<p>x</p>", ("html-fragment", "html-tokenizer"), id="fragment"),
        pytest.param("xml", "xml:fixture", b"<root>text</root>", ("xml-schema",), id="xml"),
        pytest.param("css-stylesheet", "css:sheet", b"p { color: red; }", ("css-stylesheet",), id="stylesheet"),
        pytest.param("css-declaration", "css:declaration", b"color: red;", ("css-object-model",), id="declaration"),
        pytest.param("css-selector", "css:selector", b"p.x", ("css-translate",), id="selector"),
    ],
)
def test_corpus_routes_exact_bytes(
    tmp_path: Path, profile: CorpusProfile, production: str, source: bytes, targets: tuple[str, ...]
) -> None:
    grammar: Final[Grammar] = compile_grammar(
        (Production(name=production, symbol="root", parts=(source,), nodes=1, origin="fixture:1"),), "root"
    )
    case: Final[Generated] = generate(grammar, random.SystemRandom())
    manifest: Final[CorpusManifest] = write_corpora((case,), grammar, tmp_path, profile)
    assert (
        tuple(entry.target for entry in manifest.entries),
        tuple((tmp_path / entry.file).read_bytes() for entry in manifest.entries),
        tuple(entry.productions for entry in manifest.entries),
        manifest.rejected,
    ) == (targets, (SEED_HEADER + source,) * len(targets), (((production, "fixture:1"),),) * len(targets), ())
    assert (
        json.loads((tmp_path / "manifest.json").read_text())["entries"][0]["sha256"]
        == hashlib.sha256(SEED_HEADER + source).hexdigest()
    )


def test_corpus_deduplicates_bytes_preserves_traces(tmp_path: Path) -> None:
    grammar: Final[Grammar] = compile_grammar(
        (
            Production(name="first", symbol="root", parts=(b"<p>x</p>",), nodes=1, origin="fixture:1"),
            Production(name="second", symbol="root", parts=(b"<p>x</p>",), nodes=1, origin="fixture:2"),
        ),
        "root",
    )
    cases: Final[tuple[Generated, ...]] = tuple(
        generate(grammar, random.SystemRandom(), force=name) for name in ("first", "second")
    )
    manifest: Final[CorpusManifest] = write_corpora(cases, grammar, tmp_path, "html")
    assert (
        len(tuple((tmp_path / "html-fragment").iterdir())),
        tuple(entry.productions for entry in manifest.entries if entry.target == "html-fragment"),
    ) == (1, ((("first", "fixture:1"),), (("second", "fixture:2"),)))


def test_corpus_rejects_invalid_input_before_writing(tmp_path: Path) -> None:
    grammar: Final[Grammar] = compile_grammar(
        (Production(name="invalid", symbol="root", parts=(b"\xff",), nodes=1, origin="fixture:1"),), "root"
    )
    manifest: Final[CorpusManifest] = write_corpora(
        (generate(grammar, random.SystemRandom()),), grammar, tmp_path, "css-stylesheet"
    )
    assert (
        manifest.entries,
        tuple(entry.exception for entry in manifest.rejected),
        (tmp_path / "css-stylesheet").exists(),
    ) == ((), ("UnicodeDecodeError",), False)


def test_corpus_cli_creates_target_files(tmp_path: Path) -> None:
    assert fuzz_atheris_corpora_main(("--output", str(tmp_path), "--count", "1", "--seed", "1")) == 0
    manifest: Final[_Manifest] = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["entries"]
    assert all((tmp_path / entry["file"]).is_file() for entry in manifest["entries"])


def test_corpus_cli_empty_count(tmp_path: Path) -> None:
    assert fuzz_atheris_corpora_main(("--output", str(tmp_path), "--count", "0")) == 0
    assert json.loads((tmp_path / "manifest.json").read_text()) == {"entries": [], "rejected": []}


def test_corpus_cli_sweep_preserves_productions(tmp_path: Path) -> None:
    assert fuzz_atheris_corpora_main(("--output", str(tmp_path), "--count", "0", "--sweep")) == 0
    manifest: Final[_Manifest] = json.loads((tmp_path / "manifest.json").read_text())
    assert {production.name for production in html_grammar_complete().productions} <= {
        production[0] for entry in manifest["entries"] for production in entry["productions"]
    }


def test_corpus_preserves_generated_bindings(tmp_path: Path) -> None:
    grammar: Final[Grammar] = compile_grammar(
        (
            Production(
                name="bound",
                symbol="root",
                parts=(b'<p id="', Identifier(name="element", definition=True), b'">text</p>'),
                nodes=1,
                origin="fixture:1",
            ),
        ),
        "root",
    )
    case: Final[Generated] = generate(grammar, random.SystemRandom())
    manifest: Final[CorpusManifest] = write_corpora((case,), grammar, tmp_path, "html")
    assert tuple(entry.bindings for entry in manifest.entries) == (case.bindings, case.bindings)
    assert json.loads((tmp_path / "manifest.json").read_text())["entries"][0]["bindings"] == [["element", "x"]]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(b"", "", id="empty"),
        pytest.param(b"p { color: #ff0000; margin: 0px; }", "p{color:red;margin:0}", id="sheet"),
        pytest.param('p { content: "水😀"; }'.encode(), 'p{content:"水😀"}', id="unicode"),
        pytest.param(
            b'p { content: "</style>"; color: red; }', 'p { content: "</style>"; color: red; }', id="html-boundary"
        ),
        pytest.param(b"p{e:c(\\3  x)}", "p{e:c(\\3  x)}", id="function-hex-escape"),
        pytest.param(b"p{e:c(d\\, url(x))}", "p{e:c(d\\, url(x))}", id="function-escaped-delimiter"),
        pytest.param(b"0}@d\\b", "0@d\\b ", id="stray-escaped-at-keyword"),
        pytest.param(b"0}@d\0\\b", "0@d\ufffd\\b ", id="stray-escaped-at-prelude"),
    ],
)
def test_stylesheet_consumer_exact_source(source: bytes, expected: str) -> None:
    assert stylesheet_observation(source) == expected


@pytest.mark.parametrize("target", stylesheet_targets(), ids=lambda target: target.name)
def test_stylesheet_callback_rejects_invalid_utf8(target: Target) -> None:
    with pytest.raises(UnicodeDecodeError):
        target.callback(b"\xff")


def test_stylesheet_owns_public_minifier() -> None:
    assert owner_inventory()["turbohtml.clean.minify_css"] == "css-stylesheet"


@pytest.mark.parametrize("kind", ["fixpoint", "selector"])
def test_stylesheet_consumer_rejects_wrong_output(kind: str) -> None:
    def wrong(source: str) -> str:
        return f"{source}x" if kind == "fixpoint" else "q{color:red}"

    with pytest.raises(AssertionError):
        stylesheet_observation(b"p { color: red; }", wrong)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(b"y{(:{", id="unclosed-block"),
        pytest.param(b'a{r:(""{', id="unclosed-paren"),
    ],
)
def test_stylesheet_consumer_skips_unclosed_css_blocks(source: bytes) -> None:
    with pytest.raises(OutOfScopeError, match="unclosed block"):
        stylesheet_observation(source)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(b'p{content:"\\{"}', id="escaped-string"),
        pytest.param(b"p{content:'{'}", id="single-quoted-string"),
        pytest.param(b"p{/* { */ color:red}", id="comment"),
    ],
)
def test_stylesheet_consumer_keeps_balanced_css_findings(source: bytes) -> None:
    with pytest.raises(AssertionError):
        stylesheet_observation(source, lambda text: f"{text}x")


if TYPE_CHECKING:
    from types import ModuleType


@pytest.fixture
def engine() -> ModuleType:
    return pytest.importorskip("fuzz.rng_inline", exc_type=ImportError)


@pytest.mark.oracle
@pytest.mark.parametrize("seed", range(8))
def test_rng_inline_generated_labels(engine: ModuleType, seed: int) -> None:
    case: Final[SchemaCase] = engine.generate(seed)
    assert [(row.engine, row.phase, row.expected, row.actual) for row in engine.compare(case)] == [
        ("turbohtml", "compilation", case.compiles, case.compiles),
        ("libxml2", "compilation", case.compiles, case.compiles),
        *[
            (name, "validation", expected, expected)
            for _, expected in case.documents
            for name in ("turbohtml", "libxml2")
        ],
    ]


@pytest.mark.oracle
@pytest.mark.parametrize("schema", ["<", '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'])
def test_rng_inline_compile_verdicts(engine: ModuleType, schema: str) -> None:
    expected: Final[bool] = False
    case: Final[SchemaCase] = engine.Case(seed=0, schema=schema, compiles=expected, documents=())
    assert [(row.engine, row.phase, row.expected, row.actual) for row in engine.compare(case)] == [
        ("turbohtml", "compilation", expected, expected),
        ("libxml2", "compilation", expected, expected),
    ]


@pytest.mark.oracle
def test_rng_inline_unavailable_documents_remain_findings(engine: ModuleType) -> None:
    case: Final[SchemaCase] = engine.Case(seed=0, schema="<", compiles=False, documents=(("<v/>", True),))
    assert [(row.engine, row.phase, row.expected, row.actual) for row in engine.compare(case)] == [
        ("turbohtml", "compilation", False, False),
        ("libxml2", "compilation", False, False),
        ("turbohtml", "validation", True, None),
        ("libxml2", "validation", True, None),
    ]


@pytest.mark.oracle
def test_rng_inline_negative_control_changes_public_verdict(engine: ModuleType) -> None:
    case: Final[SchemaCase] = engine.generate(0)
    assert [
        (row.engine, row.phase, row.expected, row.actual) for row in engine.compare(case, negative_control=True)
    ] == [
        ("turbohtml", "compilation", True, True),
        ("libxml2", "compilation", True, True),
        ("turbohtml", "validation", True, False),
        ("libxml2", "validation", True, True),
        ("turbohtml", "validation", True, False),
        ("libxml2", "validation", True, True),
        ("turbohtml", "validation", False, True),
        ("libxml2", "validation", False, False),
    ]


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("arguments", "exit_status", "findings"),
    [
        pytest.param(["--cases", "8"], 0, 0, id="agreement"),
        pytest.param(["--cases", "8", "--negative-control"], 1, 18, id="wrong-verdict"),
    ],
)
def test_rng_inline_cli(
    engine: ModuleType,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    exit_status: int,
    findings: int,
) -> None:
    assert engine.main(arguments) == exit_status
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1] == {"summary": {"cases": 8, "rows": 52, "findings": findings}}
    assert {(row["engine"], row["phase"]) for row in rows[:-1]} == {
        ("turbohtml", "compilation"),
        ("libxml2", "compilation"),
        ("turbohtml", "validation"),
        ("libxml2", "validation"),
    }


@pytest.mark.oracle
@pytest.mark.parametrize("count", ["0", "257", "-1"])
def test_rng_inline_cli_rejects_unbounded_cases(engine: ModuleType, count: str) -> None:
    with pytest.raises(SystemExit, match="2"):
        engine.main(["--cases", count])


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("pattern", "documents"),
    [
        pytest.param("<empty/>", (("<v/>", True), ("<v>wrong</v>", False)), id="group"),
        pytest.param(
            '<choice><value type="string">ok</value>{annotation}</choice>',
            (("<v>ok</v>", True), ("<v/>", False)),
            id="choice",
        ),
        pytest.param(
            "<interleave><empty/>{annotation}</interleave>",
            (("<v/>", True), ("<v>wrong</v>", False)),
            id="interleave",
        ),
        pytest.param(
            '<attribute name="key">{annotation}</attribute><empty/>',
            (('<v key="anything"/>', True), ("<v/>", False)),
            id="attribute-default-text",
        ),
    ],
)
def test_rng_inline_foreign_annotations_preserve_pattern_verdicts(
    engine: ModuleType,
    pattern: str,
    documents: tuple[tuple[str, bool], ...],
) -> None:
    annotation: Final[str] = '<doc:annotation><ref name="missing"/></doc:annotation>'
    body: Final[str] = pattern.replace("{annotation}", annotation)
    schema: Final[str] = (
        '<grammar xmlns="http://relaxng.org/ns/structure/1.0" xmlns:doc="urn:documentation">'
        f'<start><element name="v">{body}{annotation}</element></start></grammar>'
    )
    case: Final[SchemaCase] = engine.Case(seed=0, schema=schema, compiles=True, documents=documents)
    assert [(row.engine, row.phase, row.expected, row.actual) for row in engine.compare(case)] == [
        ("turbohtml", "compilation", True, True),
        ("libxml2", "compilation", True, True),
        *[(name, "validation", expected, expected) for _, expected in documents for name in ("turbohtml", "libxml2")],
    ]


@pytest.mark.oracle
def test_rng_inline_foreign_annotation_preserves_explicit_name_class(engine: ModuleType) -> None:
    schema: Final[str] = (
        '<element xmlns="http://relaxng.org/ns/structure/1.0" xmlns:doc="urn:documentation">'
        '<doc:annotation><ref name="missing"/></doc:annotation><name>v</name><empty/></element>'
    )
    case: Final[SchemaCase] = engine.Case(
        seed=0, schema=schema, compiles=True, documents=(("<v/>", True), ("<wrong/>", False))
    )
    assert [row.actual == row.expected for row in engine.compare(case)] == [True] * 6


if TYPE_CHECKING:
    from types import ModuleType


@pytest.fixture
def engines() -> _Engines:
    return _Engines(
        pytest.importorskip("fuzz.schema_mutation", exc_type=ImportError),
        pytest.importorskip("fuzz.xslt_inline", exc_type=ImportError),
        pytest.importorskip("fuzz.xsd_inline", exc_type=ImportError),
        pytest.importorskip("fuzz.rng_inline", exc_type=ImportError),
        pytest.importorskip("lxml.etree", exc_type=ImportError),
    )


class _Engines(NamedTuple):
    schema_mutation: ModuleType
    xslt_inline: ModuleType
    xsd_inline: ModuleType
    rng_inline: ModuleType
    etree: ModuleType


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("index", "count"),
    [pytest.param(1, 10, id="xslt"), pytest.param(2, 6, id="xsd"), pytest.param(3, 6, id="rng")],
)
@pytest.mark.parametrize(
    "extra",
    [pytest.param([], id="repaired"), pytest.param(["--broken-references"], id="broken")],
)
def test_schema_mutation_registered_cli(
    engines: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
    capsys: pytest.CaptureFixture[str],
    index: int,
    count: int,
    extra: list[str],
) -> None:
    assert engines[index].main(["--cases", str(count), "--mutate", *extra]) == 0
    assert '"findings": 0' in capsys.readouterr().out


@pytest.mark.oracle
def test_schema_mutation_xpath_literals_and_declarations(
    engines: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
) -> None:
    root: Final[str] = (
        '<x:stylesheet xmlns:x="http://www.w3.org/1999/XSL/Transform" version="1.0">'
        '<x:output method="text"/><x:variable name="recipient" select="&apos;kept&apos;"/>'
        '<x:key name="recipient-key" match="item" use="@id"/>'
        '<x:template name="recipient-template">template</x:template>'
        '<x:template match="/"/></x:stylesheet>'
    )
    donor: Final[str] = root.replace("recipient", "donor").replace(
        '<x:template match="/"/>',
        """<x:template match="/"><x:value-of select="concat('$literal', $donor, key('donor-key', 'one'))"/>
        <x:call-template name="donor-template"/></x:template>""",
    )
    mutated: Final[str] = engines[0].mutate(root, (donor,), 0, broken=False)
    assert str(engines[4].XSLT(engines[4].fromstring(mutated.encode()))(engines[4].fromstring(b"<root/>"))) == (
        "$literalkepttemplate"
    )


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("source", "message"),
    [
        pytest.param("<root/>", "only inline", id="unsupported"),
        pytest.param(
            '<x:stylesheet xmlns:x="http://www.w3.org/1999/XSL/Transform"/>',
            "root template",
            id="missing-template",
        ),
        pytest.param(
            '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>',
            "global element",
            id="missing-element",
        ),
        pytest.param(
            '<rng:grammar xmlns:rng="http://relaxng.org/ns/structure/1.0"/>',
            "start pattern",
            id="missing-start",
        ),
    ],
)
def test_schema_mutation_rejects_missing_seed_contract(
    engines: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
    source: str,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        engines[0].mutate(source, (source,), 0, broken=False)


@pytest.mark.oracle
@pytest.mark.parametrize("index", [pytest.param(2, id="xsd"), pytest.param(3, id="rng")])
def test_schema_mutation_cli_requires_mutation_for_broken_references(
    engines: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
    index: int,
) -> None:
    with pytest.raises(SystemExit, match="2"):
        engines[index].main(["--broken-references"])


@pytest.mark.oracle
def test_schema_mutation_rng_missing_recipient_definition_is_not_invented(
    engines: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
) -> None:
    source: Final[str] = (
        '<rng:grammar xmlns:rng="http://relaxng.org/ns/structure/1.0">'
        '<rng:start><rng:element name="v"><rng:empty/></rng:element></rng:start></rng:grammar>'
    )
    mutated: Final[str] = engines[0].mutate(source, (engines[3].generate(0).schema,), 0, broken=False)
    case: Final[SchemaCase] = engines[3].Case(seed=0, schema=mutated, compiles=False, documents=())
    assert [(row.engine, row.expected, row.actual) for row in engines[3].compare(case)] == [
        ("turbohtml", False, False),
        ("libxml2", False, False),
    ]


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("index", "source"),
    [
        pytest.param(
            1,
            '<x:stylesheet version="1.0"><x:output method="text"/>'
            '<x:template match="/">word</x:template></x:stylesheet>',
            id="x",
        ),
        pytest.param(2, '<xs:schema><xs:element name="v" type="xs:string"/></xs:schema>', id="xs"),
        pytest.param(
            3,
            '<rng:grammar><rng:start><rng:element name="v"><rng:empty/></rng:element></rng:start></rng:grammar>',
            id="rng",
        ),
    ],
)
def test_schema_mutation_binds_dictionary_prefixes(
    engines: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
    index: int,
    source: str,
) -> None:
    mutated: Final[str] = engines[0].mutate(source, (source,), 0, broken=False)
    reference: Final[lxml.etree._Element] = engines[4].fromstring(mutated.encode())
    checks: Final[dict[int, Callable[[], bool]]] = {
        1: lambda: str(engines[4].XSLT(reference)(engines[4].fromstring(b"<root/>"))) == "word",
        2: lambda: engines[4].XMLSchema(reference).validate(engines[4].fromstring(b"<v/>")),
        3: lambda: engines[4].RelaxNG(reference).validate(engines[4].fromstring(b"<v/>")),
    }
    assert checks[index]()


@pytest.mark.oracle
@pytest.mark.parametrize("source", [pytest.param("", id="empty"), pytest.param("<root/><root/>", id="multiple")])
def test_schema_mutation_requires_one_dictionary_root(
    engines: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
    source: str,
) -> None:
    with pytest.raises(ValueError, match="one root element"):
        engines[0].mutate(source, (source,), 0, broken=False)


if TYPE_CHECKING:
    from types import ModuleType


@pytest.fixture
def fuzz_xslt_inline_engines() -> tuple[ModuleType, ModuleType]:
    return (
        pytest.importorskip("fuzz.xslt_inline", exc_type=ImportError),
        pytest.importorskip("fuzz.schema_mutation", exc_type=ImportError),
    )


@pytest.mark.oracle
@pytest.mark.parametrize("seed", range(12))
def test_xslt_inline_generated_phase_labels(fuzz_xslt_inline_engines: tuple[ModuleType, ModuleType], seed: int) -> None:
    engine: Final[ModuleType] = fuzz_xslt_inline_engines[0]
    case: Final[XsltCase] = engine.generate(seed)
    rows: Final[list[XsltVerdict]] = list(engine.compare(case))
    assert [(row.engine, row.phase, row.actual == row.expected) for row in rows] == [
        (name, phase, True)
        for name in ("turbohtml", "libxslt")
        for phase in ("compilation", "application", "result")[: 2 + int(case.applies)]
    ]


@pytest.mark.oracle
@pytest.mark.parametrize("seed", [0, 7])
def test_xslt_inline_wrong_result_is_a_finding(
    fuzz_xslt_inline_engines: tuple[ModuleType, ModuleType], seed: int
) -> None:
    engine: Final[ModuleType] = fuzz_xslt_inline_engines[0]
    assert [
        (row.engine, row.phase)
        for row in engine.compare(engine.generate(seed), negative_control=True)
        if row.actual != row.expected
    ] == [
        ("turbohtml", "result"),
    ]


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("body", "output"),
    [
        pytest.param(
            '<out xmlns:p="urn:example" p:key="one"> alpha <child/> beta </out>',
            '<out xmlns:q="urn:example" q:key="one"> alpha <child/> beta </out>',
            id="expanded-names",
        ),
        pytest.param(
            '<out><x:comment>note</x:comment><x:processing-instruction name="go">now</x:processing-instruction></out>',
            "<out><!--note--><?go now?></out>",
            id="comment-and-instruction",
        ),
    ],
)
def test_xslt_inline_xml_content_is_preserved(
    fuzz_xslt_inline_engines: tuple[ModuleType, ModuleType], body: str, output: str
) -> None:
    engine: Final[ModuleType] = fuzz_xslt_inline_engines[0]
    stylesheet: Final[str] = (
        '<x:stylesheet xmlns:x="http://www.w3.org/1999/XSL/Transform" version="1.0"><x:output '
        f'method="xml"/><x:template match="/">{body}</x:template></x:stylesheet>'
    )
    case: Final[XsltCase] = engine.Case(
        seed=0, stylesheet=stylesheet, document="<root/>", method="xml", compiles=True, applies=True, output=output
    )
    assert [(row.engine, row.phase, row.actual == row.expected) for row in engine.compare(case)] == [
        (name, phase, True) for name in ("turbohtml", "libxslt") for phase in ("compilation", "application", "result")
    ]


@pytest.mark.oracle
def test_xslt_inline_malformed_stylesheet_retains_unavailable_application(
    fuzz_xslt_inline_engines: tuple[ModuleType, ModuleType],
) -> None:
    engine: Final[ModuleType] = fuzz_xslt_inline_engines[0]
    case: Final[XsltCase] = engine.Case(
        seed=0, stylesheet="<", document="<root/>", method="text", compiles=False, applies=False, output=None
    )
    assert [(row.engine, row.phase, row.expected, row.actual) for row in engine.compare(case)] == [
        ("turbohtml", "compilation", False, False),
        ("turbohtml", "application", None, None),
        ("libxslt", "compilation", False, False),
        ("libxslt", "application", None, None),
    ]


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        pytest.param(
            [],
            (0, 0, {"compilation": 24, "application": 24, "result": 20}),
            id="labelled-families",
        ),
        pytest.param(
            ["--negative-control"],
            (1, 10, {"compilation": 24, "application": 24, "result": 20}),
            id="wrong-result",
        ),
        pytest.param(
            ["--mutate"],
            (0, 0, {"compilation": 24, "application": 24, "result": 24}),
            id="repaired-subtrees",
        ),
        pytest.param(
            ["--mutate", "--broken-references"],
            (0, 0, {"compilation": 24, "application": 24}),
            id="broken-references",
        ),
    ],
)
def test_xslt_inline_cli_outcome_counts(
    fuzz_xslt_inline_engines: tuple[ModuleType, ModuleType],
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    expected: tuple[int, int, dict[str, int]],
) -> None:
    exit_status, findings, phases = expected
    assert fuzz_xslt_inline_engines[0].main(arguments) == exit_status
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1] == {
        "summary": {
            "cases": 12,
            "findings": findings,
            "phases": phases,
        },
    }


@pytest.mark.oracle
@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param(["--cases", "0"], id="empty"),
        pytest.param(["--cases", "257"], id="too-many"),
        pytest.param(["--broken-references"], id="missing-mutation"),
    ],
)
def test_xslt_inline_cli_rejects_invalid_domain(
    fuzz_xslt_inline_engines: tuple[ModuleType, ModuleType],
    arguments: list[str],
) -> None:
    with pytest.raises(SystemExit, match="2"):
        fuzz_xslt_inline_engines[0].main(arguments)


if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture

_TARGETS: Final[tuple[Target, ...]] = content_targets()


@pytest.mark.parametrize("target", [pytest.param(target, id=target.name) for target in _TARGETS])
@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"hello", id="ascii"),
        pytest.param(bytes(range(256)), id="byte-range"),
    ],
)
def test_content_target_behaviors(  # simplint: ignore[test-without-assertion]  # callbacks raise on failure
    target: Target, data: bytes
) -> None:
    target.callback(data)


def test_content_targets_have_unique_owners() -> None:
    exports: Final[list[str]] = [export for target in _TARGETS for export in target.exports]
    assert len(exports) == len(set(exports)) == 90


def test_content_sanitizer_removes_attributes_and_comments() -> None:
    assert sanitizer_observation(b"x") == (
        "<b>value78</b><b>value78</b>",
        [Removed("b", "title"), Removed("b", "onclick")],
    )


def test_content_minifiers_transform_source() -> None:
    assert minifier_observation(b"x") == (
        "<html><head></head><body><p>value78</p></body></html>",
        ".value78{color:red}",
        "color:red",
        'const value="value78"',
    )


def test_content_stdlib_decodes_chunked_references() -> None:
    assert stdlib_observation(b"x") == "value78&"


def test_content_sanitizer_rejects_wrong_renderer_result() -> None:
    def render(data: bytes) -> tuple[str, list[Removed]]:
        return data.decode(), []

    with pytest.raises(AssertionError, match="Content API mismatch"):
        sanitizer_check(b"wrong", render)


@pytest.mark.parametrize(
    "wrong",
    [
        pytest.param(lambda _source: "q{color:blue}", id="css-semantics"),
        pytest.param(lambda source: f"{source}x", id="css-fixpoint"),
    ],
)
def test_content_minifier_rejects_wrong_css_output(wrong: Callable[[str], str]) -> None:
    with pytest.raises(AssertionError, match="Content API mismatch"):
        minifier_check(b"x", css=wrong)


def test_content_minifier_rejects_wrong_js_fixpoint() -> None:
    with pytest.raises(AssertionError, match="Content API mismatch"):
        minifier_check(b"x", js=lambda source: f"{source}x")


def test_content_url_rejects_stable_wrong_host() -> None:
    with pytest.raises(AssertionError, match="Content API mismatch"):
        url_check(b"x", lambda _source: "https://wrong.example/")


@pytest.mark.parametrize(
    "max_chunk", [pytest.param(1, id="one"), pytest.param(3, id="three"), pytest.param(64, id="whole")]
)
@pytest.mark.parametrize(
    ("check", "data"),
    [
        pytest.param(detector_check, "\ufeff<p>水😀</p>".encode(), id="encoding-detector"),
        pytest.param(stdlib_check, "<b>水😀&amp;</b>".encode(), id="stdlib-parser"),
    ],
)
def test_content_chunks_match_one_call(check: Callable[[bytes, Header], None], data: bytes, max_chunk: int) -> None:
    check(data, Header(0, 0, max_chunk))


@pytest.mark.parametrize(
    ("check", "consumer", "data"),
    [
        pytest.param(detector_check, EncodingDetector, "\ufeff<p>水😀</p>".encode(), id="encoding-detector"),
        pytest.param(stdlib_check, HTMLParser, "<b>水😀&amp;</b>".encode(), id="stdlib-parser"),
    ],
)
def test_content_chunks_reject_dropped_chunk(
    mocker: MockerFixture,
    check: Callable[[bytes, Header], None],
    consumer: type[EncodingDetector | HTMLParser],
    data: bytes,
) -> None:
    feed: Final[Callable[[EncodingDetector | HTMLParser, bytes | str], None]] = cast(
        "Callable[[EncodingDetector | HTMLParser, bytes | str], None]", consumer.feed
    )

    # a C method under autospec is a plain mock, not a descriptor, so it would never receive the instance
    def drop_single_byte_chunks(stream: EncodingDetector | HTMLParser, chunk: bytes | str) -> None:
        if len(chunk) != 1:
            feed(stream, chunk)

    mocker.patch.object(consumer, "feed", drop_single_byte_chunks)
    with pytest.raises(AssertionError, match="Content API mismatch"):
        check(data, Header(0, 0, 1))


def test_content_url_rejects_unstable_reparse() -> None:
    with pytest.raises(AssertionError, match="reparse changes normalized URL"):
        url_check(b"x", lambda source: f"{source}/")


if TYPE_CHECKING:
    from pytest_mock import MockerFixture

_DOMAINS: Final[tuple[str, ...]] = (
    "dom-construction",
    "dom-elementtree",
    "dom-traversal",
    "dom-query",
    "dom-mutation",
    "dom-range",
    "dom-shadow",
    "dom-locations",
    "dom-rewrite",
    "dom-sax",
    "dom-treebuild",
)


@pytest.mark.parametrize("domain", _DOMAINS)
@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"text", id="plain"),
        pytest.param("é水😀".encode(), id="unicode"),
        pytest.param(b"<&>\r\n\x00", id="escaped"),
    ],
)
def test_dom_independent_contract(domain: str, data: bytes) -> None:
    observation: Final[DomObservation] = dom_observation(data, domain)
    assert observation.actual == observation.expected


@pytest.mark.parametrize("domain", _DOMAINS)
def test_dom_registered_callback(domain: str) -> None:
    target: Final[Target] = next(target for target in dom_targets() if target.name == domain)
    assert target.exceptions == (UnicodeDecodeError,)
    target.callback(b"text")
    with pytest.raises(UnicodeDecodeError):
        target.callback(b"\xff")


def test_dom_ownership() -> None:
    targets: Final[tuple[Target, ...]] = dom_targets()
    exports: Final[list[str]] = [export for target in targets for export in target.exports]
    assert (tuple(target.name for target in targets), len(exports), len(set(exports))) == (_DOMAINS, 80, 80)


def test_dom_verification_rejects_changed_result() -> None:
    with pytest.raises(AssertionError, match=r"actual.*expected"):
        DomObservation("actual", "expected").verify()


def test_dom_verification_accepts_observed_result() -> None:
    assert dom_observation(b"text", "dom-range").verify() is None


def test_dom_range_literal() -> None:
    assert dom_observation(b"<&>", "dom-range").actual == repr(("<p>&lt;&amp;&gt;</p>", 0, 1, 0, 1, False, "<&>"))


def test_dom_range_nbsp() -> None:
    assert dom_observation("\xa0".encode(), "dom-range").verify() is None


def test_dom_input_bound() -> None:
    assert dom_observation(b"x" * 65, "dom-range") == dom_observation(b"x" * 64, "dom-range")


def test_dom_unknown_domain() -> None:
    with pytest.raises(KeyError, match="unknown"):
        dom_observation(b"text", "unknown")


def test_dom_elementtree_without_lxml(mocker: MockerFixture) -> None:
    mocker.patch.dict(sys.modules, {"lxml.etree": None})
    assert dom_observation(b"text", "dom-elementtree").actual == repr((
        True,
        True,
        True,
        "prefixtexttail",
        "prefixtext",
        "prefixtext",
        "trailing",
        None,
        None,
        None,
    ))


_UNPLACED: Final[tuple[tuple[None, None, None], ...]] = ((None, None, None),) * 3


def test_atheris_parser_document_output() -> None:
    assert document_observation("<p>水😀</p>".encode()) == "<html><head></head><body><p>水😀</p></body></html>"


@pytest.mark.parametrize(
    ("header", "positions"),
    [
        pytest.param(BYTEWISE, (*_UNPLACED, (1, 0, None)), id="bytes-one-unit"),
        pytest.param(Header(1, 0, 2), (*_UNPLACED, (1, 0, None)), id="text-two-units"),
        pytest.param(Header(2, 0, 3), (*_UNPLACED, (None, None, None)), id="no-positions"),
        pytest.param(
            Header(4, 0, 5),
            (*_UNPLACED, (1, 0, SourceLocation(SourceSpan(1, 0, 0, 1, 3, 3), SourceSpan(1, 5, 5, 1, 9, 9), {}))),
            id="source-locations",
        ),
    ],
)
def test_atheris_parser_incremental_output(
    header: Header, positions: tuple[tuple[int | None, int | None, SourceLocation | None], ...]
) -> None:
    assert incremental_observation("<p>水😀</p>".encode(), header) == (
        "<html><head></head><body><p>水😀</p></body></html>",
        positions,
    )


@pytest.mark.parametrize(
    ("opts", "serialized"),
    [
        pytest.param(0, "<html><head></head><body></body></html>", id="bytes"),
        pytest.param(1, "<html><head></head><body>\ufeff</body></html>", id="text"),
    ],
)
def test_atheris_parser_incremental_bom_respects_input_type(opts: int, serialized: str) -> None:
    observed, _ = incremental_observation(b"\xef\xbb\xbf", Header(opts, 0, 7))
    assert observed == serialized


@pytest.mark.parametrize(
    ("data", "serialized"),
    [
        pytest.param(b"<\x00?\x00x\x00", "<html><head></head><body>&lt;?x</body></html>", id="utf-16le-declaration"),
        pytest.param(
            '<meta charset="windows-1250"><p>é</p>'.encode(),
            '<html><head><meta charset="windows-1250"></head><body><p>é</p></body></html>',
            id="meta-charset",
        ),
    ],
)
def test_atheris_parser_incremental_bytes_ignore_declared_encoding(data: bytes, serialized: str) -> None:
    observed, _ = incremental_observation(data)
    assert observed == serialized


def test_atheris_parser_fragment_output() -> None:
    assert fragment_observation(b"<p>x&amp;y</p>") == "<div><p>x&amp;y</p></div>"


def test_atheris_parser_token_fields() -> None:
    assert token_observation(b'<p id="a">x</p>') == (
        ("START_TAG", "p", None, (("id", "a"),), False, 1, 0),
        ("TEXT", None, "x", None, False, 1, 10),
        ("END_TAG", "p", None, (), False, 1, 11),
    )


@pytest.mark.parametrize(
    ("data", "opts", "expected"),
    [
        pytest.param(
            b"x&amp;",
            1,
            (
                ("TEXT", None, "x", None, False, 1, 0),
                ("CHARACTER_REFERENCE", None, "&", None, False, 1, 1),
            ),
            id="references-apart",
        ),
        pytest.param(b'<p id="a">', 4, (("START_TAG", "p", None, (), False, 1, 0),), id="no-attributes"),
    ],
)
def test_atheris_parser_token_options(
    data: bytes,
    opts: int,
    expected: tuple[tuple[str, str | None, str | None, tuple[tuple[str, str], ...] | None, bool, int, int], ...],
) -> None:
    assert token_observation(data, Header(opts, 0, 2)) == expected


@pytest.mark.parametrize(
    "oracle",
    [
        pytest.param("html", id="html-fixpoint"),
        pytest.param("spans", id="source-spans"),
        pytest.param("entries", id="xpath-entries"),
    ],
)
def test_atheris_parser_document_reports_oracle_failure(oracle: str) -> None:
    with pytest.raises(AssertionError, match=f"^{oracle} broke$"):
        document_observation(b"<p>x</p>", **{oracle: lambda _text: f"{oracle} broke"})


@pytest.mark.parametrize("target", parser_targets(), ids=lambda target: target.name)
def test_atheris_parser_callback_rejects_invalid_utf8(target: Target) -> None:
    with pytest.raises(UnicodeDecodeError):
        target.callback(b"\xff")


def test_atheris_parser_exports_have_unique_consumers() -> None:
    assert tuple((target.name, target.exports) for target in parser_targets()) == (
        ("html-document", ("turbohtml.parse", "turbohtml.Document", "turbohtml.Node")),
        (
            "html-fragment",
            (
                "turbohtml.parse_fragment",
                "turbohtml.Element",
                "turbohtml.Html",
                "turbohtml.Formatter",
                "turbohtml.Indent",
                "turbohtml.Minify",
            ),
        ),
        ("html-incremental", ("turbohtml.IncrementalParser",)),
        ("html-tokenizer", ("turbohtml.tokenize", "turbohtml.Tokenizer", "turbohtml.Token", "turbohtml.TokenType")),
    )


if TYPE_CHECKING:
    from collections.abc import Callable


def test_atheris_reference_rendered_text() -> None:
    assert render_observation(b"<p>one <b>two</b></p>") == (
        "one **two**",
        "one two",
        "one two",
        b'<html xmlns="http://www.w3.org/1999/xhtml"><head></head><body><p>one <b>two</b></p></body></html>',
    )


def test_atheris_reference_annotation_text() -> None:
    markdown, plain, tagged, canonical = render_observation(b'<p><a href="/x">one</a></p>')
    assert (markdown, plain, tagged, canonical) == (
        "[one](/x)",
        "one",
        "<link>one</link>",
        b'<html xmlns="http://www.w3.org/1999/xhtml"><head></head><body><p><a href="/x">one</a></p></body></html>',
    )


def test_atheris_reference_conformance_records() -> None:
    valid, codes, diagnostic = conformance_observation(
        b'<html lang="en"><head><title>x</title></head><body><img></body></html>'
    )
    assert (valid, "img-missing-alt" in codes, diagnostic) == (False, True, None)


def test_atheris_reference_css_records() -> None:
    assert cssom_observation(b"color:red;color:blue!important;margin:0") == (
        ("color", "blue", True),
        ("margin", "0", False),
    )


def test_atheris_reference_empty_css_records() -> None:
    assert cssom_observation(b"") == ()


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(b"color: (", (("color", "(", False),), id="open-block"),
        pytest.param(b'content: "x', (("content", '"x', False),), id="open-string"),
        pytest.param(b'content: "a\n/* x', (("content", '"a\n/* x', False),), id="open-comment-after-string"),
        pytest.param(
            b'x: "open\n; color: red } }', (("x", '"open\n; color: red } }', False),), id="bad-string-before-braces"
        ),
        pytest.param(b"a: b}", (("a", "b}", False),), id="top-level-closer"),
        pytest.param(b'{{}}"""\n":}5{', (('{{}}"""\n"', "}5{", False),), id="malformed-nested-rule-split"),
        pytest.param(b'a: before"\n{ b: x:} 0', (("a", 'before"\n{ b: x:} 0', False),), id="open-block-in-bad-string"),
    ],
)
def test_atheris_reference_css_records_left_open_at_end(
    data: bytes, expected: tuple[tuple[str, str, bool], ...]
) -> None:
    assert cssom_observation(data) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(b"--x: {a}", (("--x", "{a}", False),), id="custom-property-block"),
        pytest.param(rb"--x: a\}", (("--x", r"a\}", False),), id="escaped-closer"),
    ],
)
def test_atheris_reference_css_block_records(data: bytes, expected: tuple[tuple[str, str, bool], ...]) -> None:
    assert cssom_observation(data) == expected


def test_atheris_reference_selector_specificity() -> None:
    expression, specificity = selector_observation(b"div#a > p.x")
    assert (bool(expression), specificity) == (True, ((1, 1, 2),))


def test_atheris_reference_selector_uses_standards_mode() -> None:
    expression, specificity = selector_observation(b"#A")
    assert (bool(expression), specificity) == (True, ((1, 0, 0),))


def test_atheris_reference_untranslatable_selector() -> None:
    with pytest.raises(ExpressionError):
        selector_observation(b":dir(ltr)")


def test_atheris_reference_rejects_xpath_depth_limit() -> None:
    with pytest.raises(OutOfScopeError):
        selector_observation(f":is({' '.join(['p'] * 1100)})".encode())


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(b"<root>one</root>", (True, True), id="valid"),
        pytest.param(b"<wrong/>", (False, False), id="invalid"),
    ],
)
def test_atheris_reference_schema_verdict(source: bytes, expected: tuple[bool, bool]) -> None:
    assert schema_observation(source) == expected


@pytest.mark.parametrize(
    "source",
    [pytest.param(b"one", id="plain"), pytest.param(b"\x00", id="null"), pytest.param(b"""a'b"c""", id="both-quotes")],
)
def test_atheris_reference_transform_parameter(source: bytes) -> None:
    assert transform_observation(source) == source.decode()


def test_atheris_reference_cli_file_output() -> None:
    assert cli_observation(b"<p>one<br>two</p>") == "one\ntwo"


def test_atheris_reference_cli_preserves_carriage_return() -> None:
    assert cli_observation(b"<pre>a&#13;b</pre>") == "a\rb"


@pytest.mark.parametrize("target", reference_targets(), ids=lambda target: target.name)
def test_atheris_reference_callback_rejects_invalid_utf8(target: Target) -> None:
    with pytest.raises(UnicodeDecodeError):
        target.callback(b"\xff")


def test_atheris_reference_strict_parse_record() -> None:
    assert conformance_observation(b"<div")[2] == ("eof-in-tag", 1, 4)


@pytest.mark.parametrize(
    ("source", "expected"),
    [pytest.param(b"color:blue!important", "blue", id="declared"), pytest.param(b"", "black", id="fallback")],
)
def test_atheris_reference_computed_cascade(source: bytes, expected: str) -> None:
    assert computed_observation(source) == expected


def test_atheris_reference_xml_rejection_is_documented() -> None:
    target: Final[Target] = next(target for target in reference_targets() if target.name == "xml-schema")
    assert target.exceptions == (UnicodeDecodeError, HTMLParseError)
    with pytest.raises(HTMLParseError):
        target.callback(b"<root>")


@pytest.mark.parametrize(
    ("observe", "oracle", "data"),
    [
        pytest.param(partial(schema_observation), "xml", b"<root>text</root>", id="xml-fixpoint"),
        pytest.param(partial(cssom_observation), "style", b"color: red", id="style-fixpoint"),
        pytest.param(partial(selector_observation), "entries", b"p.x", id="selector-entries"),
    ],
)
def test_reference_reports_oracle_failure(
    observe: partial[tuple[bool, bool]]
    | partial[tuple[str, tuple[tuple[int, int, int], ...]]]
    | partial[tuple[tuple[str, str, bool], ...]],
    oracle: str,
    data: bytes,
) -> None:
    with pytest.raises(AssertionError, match=r"^oracle broke$"):
        observe(data, **{oracle: lambda _text: "oracle broke"})


if TYPE_CHECKING:
    from pytest_mock import MockerFixture


def test_atheris_targets_complete_qualified_inventory() -> None:
    owners: Final[dict[str, str]] = owner_inventory()
    assert (
        len(owners),
        len(MODULES),
        {name: owners[name] for name in ("turbohtml.parse", "turbohtml.parse_xml", "turbohtml.__main__.main")},
    ) == (
        225,
        21,
        {
            "turbohtml.parse": "html-document",
            "turbohtml.parse_xml": "xml-schema",
            "turbohtml.__main__.main": "html-cli",
        },
    )


def test_atheris_targets_discover_public_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package: Final[Path] = tmp_path / "discovered"
    (package / "nested").mkdir(parents=True)
    (package / "_private").mkdir()
    for name in ("__init__", "__main__", "public", "nested/__init__", "nested/leaf", "_private/__init__", "_hidden"):
        (package / f"{name}.py").write_text("__all__ = []\n", encoding="utf-8")
    (package / "undeclared.py").write_text("", encoding="utf-8")
    (package / "_private" / "inner.py").write_text("__all__ = []\n", encoding="utf-8")
    monkeypatch.syspath_prepend(tmp_path)
    assert public_modules("discovered") == (
        "discovered",
        "discovered.__main__",
        "discovered.nested",
        "discovered.nested.leaf",
        "discovered.public",
    )


def test_atheris_targets_missing_group_is_rejected() -> None:
    with pytest.raises(ValueError, match="missing="):
        validate_owners(tuple(target for target in public_targets() if target.name != "javascript"), MODULES)


def test_atheris_targets_duplicate_group_is_rejected() -> None:
    targets: Final[tuple[Target, ...]] = public_targets()
    with pytest.raises(ValueError, match="Duplicate export owners"):
        validate_owners((*targets, targets[0]), MODULES)


def test_atheris_targets_cli_manifest_and_flags(tmp_path: Path, mocker: MockerFixture) -> None:
    run: Final[MockType] = mocker.patch("fuzz.atheris_targets.fuzz", autospec=True)
    corpus: Final[Path] = tmp_path / "html-tokenizer"
    assert main(("--target", "html-tokenizer", "--corpus", str(corpus), "-atheris_runs=64", "-max_len=128")) == 0
    assert (json.loads(corpus.with_suffix(".json").read_text()), run.call_args.args[2:]) == (
        {
            "target": "html-tokenizer",
            "exports": ["turbohtml.Token", "turbohtml.TokenType", "turbohtml.Tokenizer", "turbohtml.tokenize"],
            "corpus": str(corpus),
        },
        ("html-tokenizer", (run.call_args.args[3][0], str(corpus), "-atheris_runs=64", "-max_len=128")),
    )


if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture


def test_atheris_driver_connects_exception_boundary(mocker: MockerFixture) -> None:
    accepted: list[bytes] = []
    rejected: list[int] = []

    def consume(data: bytes) -> None:
        if data == b"invalid":
            message = "documented error"
            raise UnicodeError(message)
        accepted.append(data)

    target = Target(name="cli", callback=consume, exports=("turbohtml.__main__.main",), exceptions=(UnicodeError,))
    runtime = mocker.MagicMock(  # simplint: ignore[mock-without-spec]  # optional Atheris has no importable API here
        spec=["Setup", "Fuzz", "instrument_func", "instrument_all"]
    )
    runtime.instrument_func.side_effect = lambda callback: callback
    mocker.patch("fuzz.atheris_driver.import_module", autospec=True, return_value=runtime)
    mocker.patch("fuzz.atheris_driver.rejection_hook", autospec=True, return_value=partial(rejected.append, 1))
    mocker.patch("fuzz.atheris_driver.failure_hook", autospec=True, return_value=lambda _position: (0, False))

    def native_loop() -> None:
        callback: Callable[[bytes], None] = runtime.Setup.call_args.args[1]
        callback(SEED_HEADER + b"invalid")
        callback(SEED_HEADER + b"valid")

    runtime.Fuzz.side_effect = native_loop
    fuzz([target], ["turbohtml.__main__"], "cli", ["driver", "-runs=2"])
    runtime.instrument_all.assert_called_once_with()
    assert (accepted, rejected, runtime.Setup.call_args.args[0], runtime.Setup.call_args.kwargs) == (
        [b"valid"],
        [1],
        ["driver", "-runs=2"],
        {"custom_mutator": None},
    )


@pytest.mark.parametrize(
    ("sanitizer", "instrumented"),
    [
        pytest.param("address", 1, id="address"),
        pytest.param("undefined", 1, id="undefined"),
        pytest.param("coverage", 0, id="coverage"),
    ],
)
def test_atheris_driver_instruments_all_except_in_coverage_runs(
    mocker: MockerFixture, sanitizer: str, instrumented: int
) -> None:
    mocker.patch.dict(os.environ, {"SANITIZER": sanitizer})
    runtime = mocker.MagicMock(  # simplint: ignore[mock-without-spec]  # optional Atheris has no importable API here
        spec=["Setup", "Fuzz", "instrument_func", "instrument_all"]
    )
    runtime.instrument_func.side_effect = lambda callback: callback
    mocker.patch("fuzz.atheris_driver.import_module", autospec=True, return_value=runtime)
    mocker.patch("fuzz.atheris_driver.rejection_hook", autospec=True, return_value=partial(lambda _: None, 1))
    mocker.patch("fuzz.atheris_driver.failure_hook", autospec=True, return_value=lambda _position: (0, False))
    target = Target(name="cli", callback=lambda _data: None, exports=("turbohtml.__main__.main",))
    fuzz([target], ["turbohtml.__main__"], "cli", ["driver"])
    assert (runtime.instrument_all.call_count, runtime.Setup.call_count, runtime.Fuzz.call_count) == (
        instrumented,
        1,
        1,
    )


def test_atheris_driver_rejects_gap_before_runtime(mocker: MockerFixture) -> None:
    load = mocker.patch("fuzz.atheris_driver.import_module", autospec=True)
    with pytest.raises(ValueError, match="Export ownership mismatch"):
        fuzz([], ["turbohtml.__main__"], "cli", ["driver"])
    assert load.call_count == 0


if TYPE_CHECKING:
    from pytest_mock import MockerFixture


def test_atheris_registry_executes_qualified_owner(mocker: MockerFixture, capsys: pytest.CaptureFixture[str]) -> None:
    def minify(data: bytes) -> None:
        mocker.patch.object(sys, "stdin", io.StringIO(data.decode()))
        assert fuzz_atheris_registry_main(["minify-css"]) == 0

    owners = validate_owners(
        [Target(name="cli-css", callback=minify, exports=("turbohtml.__main__.main",))], ["turbohtml.__main__"]
    )
    owners["turbohtml.__main__.main"].callback(b"a { color: red }")
    assert capsys.readouterr().out == "a{color:red}"


@pytest.mark.parametrize(
    ("exports", "expected"),
    [
        pytest.param((), "missing=['turbohtml.__main__.main'], unknown=[]", id="missing"),
        pytest.param(
            ("turbohtml.__main__.extra",),
            "missing=['turbohtml.__main__.main'], unknown=['turbohtml.__main__.extra']",
            id="unknown",
        ),
    ],
)
def test_atheris_registry_rejects_ownership_gap(exports: tuple[str, ...], expected: str) -> None:
    target = Target(name="unassigned", callback=print, exports=exports)
    with pytest.raises(ValueError, match="Export ownership mismatch") as raised:
        validate_owners([target], ["turbohtml.__main__"])
    assert str(raised.value) == f"Export ownership mismatch: {expected}"


def test_atheris_registry_rejects_duplicate_qualified_owner() -> None:
    target = Target(name="duplicate", callback=print, exports=("turbohtml.__main__.main",))
    with pytest.raises(ValueError, match=r"Duplicate export owners: turbohtml\.__main__\.main"):
        validate_owners([target, target], ["turbohtml.__main__"])


def test_atheris_registry_rejects_duplicate_target_name() -> None:
    targets = [
        Target(name="same", callback=print, exports=("first.export",)),
        Target(name="same", callback=print, exports=("second.export",)),
    ]
    with pytest.raises(ValueError, match="Duplicate target names"):
        validate_owners(targets, [])


def test_atheris_registry_runs_whole_payload_without_chunked_consumer() -> None:
    seen: list[bytes] = []
    Target(name="whole", callback=seen.append, exports=()).run(b"payload", Header(1, 2, 3))
    assert seen == [b"payload"]


def test_atheris_registry_runs_chunked_consumer_with_header() -> None:
    seen: list[tuple[bytes, Header]] = []
    Target(
        name="chunked",
        callback=print,
        exports=(),
        exceptions=(),
        chunked=lambda payload, header: seen.append((payload, header)),
    ).run(b"payload", Header(1, 2, 3))
    assert seen == [(b"payload", Header(1, 2, 3))]


if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("coverage", "flags"),
    [pytest.param(False, [], id="release"), pytest.param(True, ["--coverage"], id="coverage")],
)
def test_atheris_runtime_build_keeps_archive(
    mocker: MockerFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str], *, coverage: bool
) -> None:
    archive = tmp_path / "wheel-runtime.a"
    archive.write_bytes(b"original archive")
    for name in ("CC", "CXX", "OBJCOPY"):
        monkeypatch.delenv(name, raising=False)
    output = tmp_path / "built"
    run = mocker.patch("subprocess.run", autospec=True, return_value=None)
    assert build_runtime(archive, output, coverage=coverage) == output / "libatheris_fuzzer.so"
    _assert_runtime_archive_kept(archive, output, [call.args[0] for call in run.call_args_list], flags)


def _assert_runtime_archive_kept(archive: Path, output: Path, commands: list[list[str]], flags: list[str]) -> None:
    assert (archive.read_bytes(), (output / "runtime.a").read_bytes(), len(commands), commands[0], commands[2]) == (
        b"original archive",
        b"original archive",
        3,
        [
            "objcopy",
            "--redefine-sym",
            "LLVMFuzzerRunDriver=turbohtml_real_fuzzer_driver",
            str(output / "runtime.a"),
        ],
        [
            "g++",
            "-shared",
            "-o",
            str(output / "libatheris_fuzzer.so"),
            str(output / "bridge.o"),
            "-Wl,--whole-archive",
            str(output / "runtime.a"),
            "-Wl,--no-whole-archive",
            "-ldl",
            "-pthread",
            *flags,
        ],
    )


@pytest.mark.parametrize("flags", [pytest.param([], id="release"), pytest.param(["--coverage"], id="coverage")])
def test_atheris_runtime_cli_keeps_archive(
    mocker: MockerFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    archive = tmp_path / "wheel-runtime.a"
    archive.write_bytes(b"original archive")
    for name in ("CC", "CXX", "OBJCOPY"):
        monkeypatch.delenv(name, raising=False)
    output = tmp_path / "built"
    run = mocker.patch("subprocess.run", autospec=True, return_value=None)
    assert fuzz_atheris_runtime_main(["--archive", str(archive), "--output", str(output), *flags]) == 0
    _assert_runtime_archive_kept(archive, output, [call.args[0] for call in run.call_args_list], flags)


@pytest.mark.parametrize(
    ("members", "deleted"),
    [
        pytest.param("asan_rtl.cpp.o\nasan_preinit.cpp.o\n", ["asan_preinit.cpp.o"], id="preinit"),
        pytest.param("ubsan_handlers.cpp.o\n", [], id="no-preinit"),
    ],
)
def test_atheris_runtime_merges_sanitizer_without_preinit(
    mocker: MockerFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, members: str, deleted: list[str]
) -> None:
    archive = tmp_path / "wheel-runtime.a"
    archive.write_bytes(b"original archive")
    sanitizer = tmp_path / "libclang_rt.asan.a"
    sanitizer.write_bytes(b"sanitizer archive")
    monkeypatch.delenv("AR", raising=False)
    output = tmp_path / "built"
    run = mocker.patch("subprocess.run", autospec=True, return_value=CompletedProcess([], 0, stdout=members))
    assert (
        fuzz_atheris_runtime_main(["--archive", str(archive), "--output", str(output), "--sanitizer", str(sanitizer)])
        == 0
    )
    commands = [call.args[0] for call in run.call_args_list]
    merged = str(output / "sanitizer.a")
    assert (sanitizer.read_bytes(), (output / "sanitizer.a").read_bytes(), commands[2:-1], commands[-1][6:9]) == (
        b"sanitizer archive",
        b"sanitizer archive",
        [["ar", "t", merged], ["ar", "d", merged, *deleted]][: 1 + bool(deleted)],
        [str(output / "runtime.a"), merged, "-Wl,--no-whole-archive"],
    )


def test_atheris_runtime_build_propagates_compiler_failure(mocker: MockerFixture, tmp_path: Path) -> None:
    archive = tmp_path / "wheel-runtime.a"
    archive.write_bytes(b"original archive")
    failure = OSError("compiler unavailable")
    mocker.patch("subprocess.run", autospec=True, side_effect=failure)
    with pytest.raises(OSError, match="compiler unavailable") as raised:
        build_runtime(archive, tmp_path / "built")
    assert raised.value is failure


def test_atheris_callback_rejects_documented_error() -> None:
    accepted: list[bytes] = []
    rejected: list[int] = []

    def consume(data: bytes, _header: Header) -> None:
        if data == b"invalid":
            message = "documented error"
            raise UnicodeError(message)
        accepted.append(data)

    callback = rejecting_callback(consume, (UnicodeError,), partial(rejected.append, 1), lambda _position: (0, False))
    callback(SEED_HEADER + b"invalid")
    callback(SEED_HEADER + b"valid")
    assert (accepted, rejected) == ([b"valid"], [1])


def test_atheris_callback_preserves_unexpected_error() -> None:
    rejected: list[int] = []

    def consume(data: bytes, _header: Header) -> None:
        raise ValueError(data.decode())

    callback = rejecting_callback(consume, (UnicodeError,), partial(rejected.append, 1), lambda _position: (0, False))
    with pytest.raises(ValueError, match="unexpected"):
        callback(SEED_HEADER + b"unexpected")
    assert rejected == []


def test_atheris_callback_opens_and_closes_failure_window(mocker: MockerFixture) -> None:
    inject = mocker.create_autospec(lambda _position: None, return_value=(3, False))
    target = mocker.create_autospec(lambda _data, _header: None)
    rejecting_callback(target, (), mocker.create_autospec(lambda: None), inject)(Header(2, 7, 1).encode() + b"x")
    assert (inject.call_args_list, target.call_args_list) == (
        [mocker.call(7), mocker.call(0)],
        [mocker.call(b"x", Header(2, 7, 1))],
    )


def test_atheris_callback_keeps_injected_memory_error(mocker: MockerFixture) -> None:
    def consume(_data: bytes, _header: Header) -> None:
        raise MemoryError

    reject = mocker.create_autospec(lambda: None)
    rejecting_callback(consume, (UnicodeError,), reject, lambda _position: (1, True))(SEED_HEADER)
    assert reject.call_count == 0


def test_atheris_callback_handles_injected_assertion_strict() -> None:
    def consume(_data: bytes, _header: Header) -> None:
        msg = "record lost"
        raise AssertionError(msg)

    callback = rejecting_callback(consume, (), lambda: None, lambda _position: (1, True))
    with pytest.raises(AssertionError, match="record lost"):
        callback(SEED_HEADER)


def test_atheris_callback_handles_injected_assertion_lossy() -> None:
    def consume(_data: bytes, _header: Header) -> None:
        msg = "record lost"
        raise AssertionError(msg)

    callback = rejecting_callback(
        consume, (), lambda: None, lambda _position: (1, True), lossy_on_allocation_failure=True
    )
    callback(SEED_HEADER)


@pytest.mark.parametrize(
    ("raised", "failed", "error", "match"),
    [
        pytest.param(MemoryError, False, MemoryError, "^$", id="uninjected-memory-error"),
        pytest.param(UnicodeError, True, AssertionError, "^UnicodeError for an injected", id="injected-documented"),
    ],
)
def test_atheris_callback_reports_failure_mismatch(
    mocker: MockerFixture, raised: type[Exception], error: type[Exception], match: str, *, failed: bool
) -> None:
    calls = 0

    def consume(_data: bytes, _header: Header) -> None:
        nonlocal calls
        calls += 1
        if raised is not None and (not failed or calls == 1):
            raise raised

    reject = mocker.create_autospec(lambda: None)
    callback = rejecting_callback(consume, (UnicodeError,), reject, lambda _position: (1, failed))
    with pytest.raises(error, match=match):
        callback(SEED_HEADER)
    assert reject.call_count == 0


def test_atheris_callback_recovers_from_injected_allocation(mocker: MockerFixture) -> None:
    reject = mocker.create_autospec(lambda: None)
    rejecting_callback(lambda _data, _header: None, (UnicodeError,), reject, lambda _position: (1, True))(SEED_HEADER)
    assert reject.call_count == 0


def test_atheris_callback_rejects_documented_error_after_injection(mocker: MockerFixture) -> None:
    def consume(_data: bytes, _header: Header) -> None:
        msg = "invalid input"
        raise UnicodeError(msg)

    reject = mocker.create_autospec(lambda: None)
    rejecting_callback(consume, (UnicodeError,), reject, lambda _position: (1, True))(SEED_HEADER)
    reject.assert_called_once_with()


def test_atheris_rejection_hook_propagates_loader_error(mocker: MockerFixture) -> None:
    mocker.patch("ctypes.CDLL", autospec=True, side_effect=OSError("loader failed"))
    with pytest.raises(OSError, match="loader failed"):
        rejection_hook()


def test_atheris_failure_hook_requires_fuzzing_build() -> None:
    with pytest.raises(AttributeError, match="_fuzz_inject_failure"):
        failure_hook()


if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("HTTPS://Example.test/a?b=2&a=1#f", "https://example.test/a?a=1&b=2#f", id="canonical-components"),
        pytest.param("https:a", "https://a/", id="special-without-authority"),
        pytest.param("file:///tmp/x", "file:///tmp/x", id="empty-authority"),
        pytest.param("file:/tmp/x", "file:///tmp/x", id="file-without-authority"),
        pytest.param("//host/a?q=1#f", "//host/a?q=1#f", id="scheme-relative"),
        pytest.param("a/b?x=1#f", "a/b?x=1#f", id="relative"),
        pytest.param("mailto:a@b.test", "mailto:a@b.test", id="opaque"),
        pytest.param("http://example.test/?#", "http://example.test/?#", id="empty-delimiters"),
        pytest.param("https://example.test/#?", "https://example.test/#?", id="query-mark-in-fragment"),
    ],
)
def test_url_reparse_public_components(source: str, expected: str) -> None:
    assert (normalize_url(source), url_reparse_check(source)) == (expected, None)


@pytest.mark.parametrize(
    "normalized",
    [
        pytest.param("https://example.test/?", id="bare-query"),
        pytest.param("https://example.test/#", id="bare-fragment"),
        pytest.param("file:///x?#", id="all-delimiters"),
    ],
)
def test_url_reparse_keeps_optional_delimiters(normalized: str) -> None:
    assert url_reparse_check("raw", lambda _text: normalized) is None


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("https://[broken/", id="target-rejection"),
        pytest.param("https://[bad]/", id="reference-bracket-rejection"),
    ],
)
def test_url_reparse_rejects_unsupported_domain(source: str) -> None:
    with pytest.raises(OutOfScopeError):
        url_reparse_check(source)


@pytest.mark.parametrize(
    "output",
    [
        pytest.param("HTTPS://example.test/", id="stable-upper-scheme"),
        pytest.param(" https://example.test/", id="leading-space"),
        pytest.param("https://exam\tple.test/", id="embedded-tab"),
    ],
)
def test_url_reparse_detects_noncanonical_split(output: str) -> None:
    assert (result := url_reparse_check("raw", lambda _text: output)) is not None
    assert result.startswith("split/recompose changes normalized URL")


def test_url_reparse_detects_changed_second_result() -> None:
    assert (
        result := url_reparse_check(
            "raw", lambda text: "https://example.test/" if text == "raw" else "https://changed.test/"
        )
    ) is not None
    assert result.startswith("reparse changes normalized URL")


def test_url_reparse_detects_rejection_of_recomposed_output() -> None:
    def reject(text: str) -> str:
        if text == "raw":
            return "https://example.test/"
        msg = "rejected"
        raise ValueError(msg)

    assert url_reparse_check("raw", reject) == "rejects recomposed output"


def test_url_reparse_controls_discriminate() -> None:
    assert ORACLES["url-split-reparse"].controls() == {
        "stable uppercased scheme": True,
        "changes after recomposition": True,
        "rejects recomposed output": True,
    }


def test_url_reparse_cli_is_registered(
    mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seeds = tmp_path / "tools/fuzz-data/wpt/url/resources/urltestdata.json"
    seeds.parent.mkdir(parents=True)
    seeds.write_text('[{"input": "HTTP://Example.COM:80/"}]', encoding="utf-8")
    corpus = tmp_path / "tools/fuzz/corpus/url"
    corpus.mkdir(parents=True)
    (corpus / "url.txt").write_text("https://seed.example/", encoding="utf-8")
    mocker.patch("fuzz.round_trip_oracles._ROOT", tmp_path)
    assert (
        fuzz_url_reparse_main(["--oracle", "url-split-reparse", "--minutes", "0", "--crash-dir", str(tmp_path)]),
        capsys.readouterr().out.splitlines()[-1],
    ) == (0, f"0 finding(s) written to {tmp_path}")


if TYPE_CHECKING:
    from types import ModuleType


@pytest.fixture
def fuzz_xsd_inline_engine() -> ModuleType:
    return pytest.importorskip("fuzz.xsd_inline", exc_type=ImportError)


@pytest.mark.oracle
@pytest.mark.parametrize("seed", range(9))
def test_xsd_inline_generated_labels(fuzz_xsd_inline_engine: ModuleType, seed: int) -> None:
    case: Final[SchemaCase] = fuzz_xsd_inline_engine.generate(seed)
    assert [(row.engine, row.phase, row.expected, row.actual) for row in fuzz_xsd_inline_engine.compare(case)] == [
        ("turbohtml", "compilation", case.compiles, case.compiles),
        ("libxml2", "compilation", case.compiles, case.compiles),
        *[
            (name, "validation", expected, expected)
            for _, expected in case.documents
            for name in ("turbohtml", "libxml2")
        ],
    ]


@pytest.mark.oracle
@pytest.mark.parametrize("schema", ["<", '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'])
def test_xsd_inline_compile_verdicts(fuzz_xsd_inline_engine: ModuleType, schema: str) -> None:
    expected: Final[bool] = schema != "<"
    case: Final[SchemaCase] = fuzz_xsd_inline_engine.Case(seed=0, schema=schema, compiles=expected, documents=())
    assert [(row.engine, row.phase, row.expected, row.actual) for row in fuzz_xsd_inline_engine.compare(case)] == [
        ("turbohtml", "compilation", expected, expected),
        ("libxml2", "compilation", expected, expected),
    ]


@pytest.mark.oracle
def test_xsd_inline_unavailable_documents_remain_findings(fuzz_xsd_inline_engine: ModuleType) -> None:
    case: Final[SchemaCase] = fuzz_xsd_inline_engine.Case(
        seed=0, schema="<", compiles=False, documents=(("<v/>", True),)
    )
    assert [(row.engine, row.phase, row.expected, row.actual) for row in fuzz_xsd_inline_engine.compare(case)] == [
        ("turbohtml", "compilation", False, False),
        ("libxml2", "compilation", False, False),
        ("turbohtml", "validation", True, None),
        ("libxml2", "validation", True, None),
    ]


@pytest.mark.oracle
def test_xsd_inline_negative_control_changes_public_verdict(fuzz_xsd_inline_engine: ModuleType) -> None:
    case: Final[SchemaCase] = fuzz_xsd_inline_engine.generate(0)
    assert [
        (row.engine, row.phase, row.expected, row.actual)
        for row in fuzz_xsd_inline_engine.compare(case, negative_control=True)
    ] == [
        ("turbohtml", "compilation", True, True),
        ("libxml2", "compilation", True, True),
        ("turbohtml", "validation", True, False),
        ("libxml2", "validation", True, True),
        ("turbohtml", "validation", True, False),
        ("libxml2", "validation", True, True),
        ("turbohtml", "validation", False, True),
        ("libxml2", "validation", False, False),
    ]


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("arguments", "exit_status", "findings"),
    [
        pytest.param(["--cases", "8"], 0, 0, id="agreement"),
        pytest.param(["--cases", "8", "--negative-control"], 1, 18, id="wrong-verdict"),
    ],
)
def test_xsd_inline_cli(
    fuzz_xsd_inline_engine: ModuleType,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    exit_status: int,
    findings: int,
) -> None:
    assert fuzz_xsd_inline_engine.main(arguments) == exit_status
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1] == {"summary": {"cases": 8, "rows": 52, "findings": findings}}
    assert {(row["engine"], row["phase"]) for row in rows[:-1]} == {
        ("turbohtml", "compilation"),
        ("libxml2", "compilation"),
        ("turbohtml", "validation"),
        ("libxml2", "validation"),
    }


@pytest.mark.oracle
@pytest.mark.parametrize("count", ["0", "257", "-1"])
def test_xsd_inline_cli_rejects_unbounded_cases(fuzz_xsd_inline_engine: ModuleType, count: str) -> None:
    with pytest.raises(SystemExit, match="2"):
        fuzz_xsd_inline_engine.main(["--cases", count])


if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.mark.parametrize("declared", ["latin1", "iso-8859-1", "us-ascii"])
def test_encoding_aliases_preserve_public_text(declared: str) -> None:
    text: Final[str] = "café €"
    markup: Final[str] = f"<meta charset={declared}><p>{text}</p>"
    data: Final[bytes] = markup.encode("cp1252")
    case: Final[str] = f"{declared}-meta-alias\n{text}"
    match: Final[EncodingMatch] = detect(data)
    assert match.codec is not None
    assert (
        data,
        match.encoding,
        match.codec,
        data.decode(match.codec),
        parse(data).text,
        encoding_stream_check(case),
        encoding_decode_check(case),
    ) == (
        f"<meta charset={declared}><p>".encode("ascii") + b"caf\xe9 \x80</p>",
        "windows-1252",
        "whatwg-windows-1252",
        markup,
        text,
        None,
        None,
    )


@pytest.mark.parametrize("declared", ["latin1", "iso-8859-1", "us-ascii"])
@pytest.mark.parametrize(
    ("check", "expected"),
    [
        pytest.param(
            lambda case: encoding_stream_check(
                case, one_shot=lambda _data: EncodingMatch(encoding=None, confidence=0.0, language=None)
            ),
            "one-shot detection differs from expected match",
            id="wrong-one-shot",
        ),
        pytest.param(
            lambda case: encoding_stream_check(
                case, stream=lambda _data, _width: EncodingMatch(encoding=None, confidence=0.0, language=None)
            ),
            "chunked detection differs from expected match",
            id="wrong-stream",
        ),
        pytest.param(
            lambda case: encoding_decode_check(
                case, detect_bytes=lambda _data: EncodingMatch(encoding=None, confidence=0.0, language=None)
            ),
            "detection differs from expected match",
            id="wrong-detection",
        ),
        pytest.param(
            lambda case: encoding_decode_check(case, decode=lambda _data, _codec: ""),
            "detected codec differs from expected text",
            id="missing-decoded-text",
        ),
        pytest.param(
            lambda case: encoding_decode_check(case, parse_text=lambda _data: ""),
            "byte parse differs from expected text",
            id="missing-parsed-text",
        ),
    ],
)
def test_encoding_aliases_discriminate_wrong_targets(
    declared: str, check: Callable[[str], str | None], expected: str
) -> None:
    assert check(f"{declared}-meta-alias\ncafé") == expected


@pytest.mark.parametrize("declared", ["latin1", "iso-8859-1", "us-ascii"])
def test_encoding_aliases_reject_cpython_latin1(declared: str) -> None:
    assert (
        encoding_decode_check(f"{declared}-meta-alias\ncafé €", decode=lambda data, _codec: data.decode("latin1"))
        == "detected codec differs from expected text"
    )


if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.mark.parametrize("declared", ["utf-16", "utf-16le", "utf-16be"])
def test_encoding_meta_remap_preserves_public_text(declared: str) -> None:
    text: Final[str] = "café €中文𐐀"
    markup: Final[str] = f"<meta charset={declared}><p>{text}</p>"
    data: Final[bytes] = markup.encode("utf-8")
    case: Final[str] = f"{declared}-meta-remap\n{text}"
    match: Final[EncodingMatch] = detect(data)
    assert match.codec is not None
    assert (
        match.encoding,
        match.codec,
        data.decode(match.codec),
        parse(data).text,
        encoding_stream_check(case),
        encoding_decode_check(case),
    ) == ("UTF-8", "whatwg-utf-8", markup, text, None, None)


@pytest.mark.parametrize("declared", ["utf-16", "utf-16le", "utf-16be"])
@pytest.mark.parametrize(
    ("check", "expected"),
    [
        pytest.param(
            lambda case: encoding_stream_check(
                case, one_shot=lambda _data: EncodingMatch(encoding=None, confidence=0.0, language=None)
            ),
            "one-shot detection differs from expected match",
            id="wrong-one-shot",
        ),
        pytest.param(
            lambda case: encoding_stream_check(
                case, stream=lambda _data, _width: EncodingMatch(encoding=None, confidence=0.0, language=None)
            ),
            "chunked detection differs from expected match",
            id="wrong-stream",
        ),
        pytest.param(
            lambda case: encoding_decode_check(
                case, detect_bytes=lambda _data: EncodingMatch(encoding=None, confidence=0.0, language=None)
            ),
            "detection differs from expected match",
            id="wrong-detection",
        ),
        pytest.param(
            lambda case: encoding_decode_check(case, decode=lambda _data, _codec: ""),
            "detected codec differs from expected text",
            id="missing-decoded-text",
        ),
        pytest.param(
            lambda case: encoding_decode_check(case, parse_text=lambda _data: ""),
            "byte parse differs from expected text",
            id="missing-parsed-text",
        ),
    ],
)
def test_encoding_meta_remap_discriminates_wrong_targets(
    declared: str, check: Callable[[str], str | None], expected: str
) -> None:
    assert check(f"{declared}-meta-remap\ncafé") == expected


if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("case", "source", "expected"),
    [
        pytest.param("reorder:", "q\u0301\u0323", "xn--q-xbb5h", id="reorder"),
        pytest.param("blocked:", "a\u0305\u0301", "xn--a-xbbl", id="blocked"),
        pytest.param("successive-compose:", "a\u030a\u0301", "xn--3ka", id="successive-compose"),
        pytest.param("noncomposing-tail:", "s\u0323\u0301", "xn--lsa331l", id="noncomposing-tail"),
        pytest.param("lower-class-intervening:", "a\u0316\u0301", "xn--1ca44i", id="lower-class-intervening"),
        pytest.param("hangul-lv:", "\u1100\u1161", "xn--o39a", id="hangul-lv"),
        pytest.param("hangul-lvt:", "\u1100\u1161\u11a8", "xn--p39a", id="hangul-lvt"),
        pytest.param("hangul-lv-plus-t:", "\uac00\u11a8", "xn--p39a", id="hangul-lv-plus-t"),
    ],
)
def test_idna_nfc_pins_public_target(case: str, source: str, expected: str) -> None:
    assert (normalize_url(f"https://{source}.example/"), idna_nfc_check(case)) == (
        f"https://{expected}.example/",
        None,
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("", id="empty"),
        pytest.param("reorder", id="missing-separator"),
        pytest.param("unknown:", id="unknown-family"),
        pytest.param("reorder:A", id="uppercase"),
        pytest.param("reorder:abcdefghi", id="overlong"),
        pytest.param("reorder:a:b", id="extra-separator"),
    ],
)
def test_idna_nfc_rejects_unsupported_grammar(case: str) -> None:
    with pytest.raises(UnsupportedIdnaNfcCaseError):
        idna_nfc_check(case)


@pytest.mark.parametrize(
    ("normalize", "expected"),
    [
        pytest.param(lambda text: text, "canonical host differs from independent target", id="unchanged"),
        pytest.param(
            lambda _text: "https://wrong.example/",
            "canonical host differs from independent target",
            id="stable-wrong-target",
        ),
        pytest.param(
            lambda _text: _fuzz_idna_nfc_invariants_reject(), "rejects known-valid canonical host", id="input-rejection"
        ),
        pytest.param(
            lambda text: _fuzz_idna_nfc_invariants_reject() if text.isascii() else normalize_url(text),
            "rejects canonical host output",
            id="output-rejection",
        ),
        pytest.param(
            lambda text: f"{text}x" if text.isascii() else normalize_url(text),
            "canonical host changes on repeat",
            id="changed-repeat",
        ),
    ],
)
def test_idna_nfc_discriminates_failures(normalize: Callable[[str], str], expected: str) -> None:
    assert idna_nfc_check("reorder:", normalize) == expected


def _fuzz_idna_nfc_invariants_reject() -> str:
    msg = "rejected"
    raise ValueError(msg)


def test_idna_nfc_registry_controls_and_seed_floor() -> None:
    seeds: Final[list[str]] = idna_nfc_seeds()
    assert (
        all(idna_nfc_controls().values()),
        len(seeds),
        all(ORACLES["idna-nfc"].check(case) is None for case in seeds),
        ORACLES["idna-nfc"].floor,
    ) == (True, 160, True, Floor(count=100, ratio=1))


def test_idna_nfc_generated_cases_compare() -> None:
    rng: Final[random.Random] = random.Random(1010)  # ruff: ignore[suspicious-non-cryptographic-random-usage]  # reproduce oracle cases
    assert [idna_nfc_check(idna_nfc_generate(rng)) for _ in range(100)] == [None] * 100


def test_idna_nfc_registry_counts_unsupported_case() -> None:
    with pytest.raises(OutOfScopeError):
        ORACLES["idna-nfc"].check("unknown:")


def test_idna_nfc_cli_detects_stable_wrong_mapping(mocker: MockerFixture, tmp_path: Path) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["idna-nfc"],
        check=partial(idna_nfc_check, normalize=lambda _text: "https://wrong.example/"),
        seeds=lambda: ["reorder:"],
        floor=Floor(count=1, ratio=1),
    )
    mocker.patch.dict(ORACLES, {"idna-nfc": oracle}, clear=True)
    assert (
        fuzz_idna_nfc_invariants_main(["--minutes", "0", "--crash-dir", str(tmp_path)]),
        len(list(tmp_path.glob("*.json"))),
    ) == (1, 1)


if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("variant", "raw", "label", "expected", "encoding"),
    [
        pytest.param(
            "utf8",
            b"<p>caf\xc3\xa9 \xe6\x97\xa5\xe6\x9c\xac\xf0\x9f\x98\x80</p>",
            "utf-8",
            "café 日本😀",
            "UTF-8",
            id="utf8",
        ),
        pytest.param("shift-jis", b"<p>\x93\xfa\x96{\x8c\xea</p>", "shift_jis", "日本語", "Shift_JIS", id="shift-jis"),
        pytest.param(
            "iso-2022-jp", b"<p>\x1b$BF|K\\8l\x1b(B</p>", "iso-2022-jp", "日本語", "ISO-2022-JP", id="iso-2022-jp"
        ),
        pytest.param("windows1252", b"<p>caf\xe9 \x80</p>", "windows-1252", "café €", "windows-1252", id="windows1252"),
        pytest.param("utf8-bom", b"\xef\xbb\xbf<p>\xc3\xa9</p>", "windows-1252", "é", "UTF-8", id="utf8-bom"),
        pytest.param(
            "utf16le-bom",
            b"\xff\xfe<\x00p\x00>\x00\xe9\x00<\x00/\x00p\x00>\x00",
            "windows-1252",
            "é",
            "UTF-16LE",
            id="utf16le-bom",
        ),
        pytest.param(
            "utf16be-bom",
            b"\xfe\xff\x00<\x00p\x00>\x00\xe9\x00<\x00/\x00p\x00>",
            "utf-8",
            "é",
            "UTF-16BE",
            id="utf16be-bom",
        ),
    ],
)
def test_parser_byte_oracle_pins_text_and_canonical_label(
    variant: str, raw: bytes, label: str, expected: str, encoding: str
) -> None:
    document: Final[Document] = parse(raw, encoding=label)
    outcomes: Final[list[tuple[str, str | None]]] = [(document.text, document.encoding)]
    for width in (1, 2, 3, 4, 5, len(raw)):
        parser = IncrementalParser(encoding=label)
        parser.feed(b"")
        for start in range(0, len(raw), width):
            parser.feed(raw[start : start + width])
            parser.feed(b"")
        result = parser.close()
        outcomes.append((result.text, result.encoding))
    assert (outcomes, parser_bytes_check(f"{variant}:g")) == ([(expected, encoding)] * 7, None)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("utf8", id="missing-separator"),
        pytest.param("unknown:g", id="unknown-fixture"),
        pytest.param("utf8:", id="empty-prefix"),
        pytest.param("utf8:é", id="non-ascii-prefix"),
        pytest.param("utf8:g<p>", id="markup-prefix"),
        pytest.param(f"utf8:g{'1' * 16}", id="overlong-prefix"),
    ],
)
def test_parser_byte_oracle_rejects_unsupported_grammar(source: str) -> None:
    with pytest.raises(UnsupportedParserCaseError):
        parser_bytes_check(source)
    with pytest.raises(OutOfScopeError):
        ORACLES["parser-bytes"].check(source)


@pytest.mark.parametrize(
    ("one_shot", "stream", "expected"),
    [
        pytest.param(
            lambda _data, _label: ("", "UTF-8"),
            None,
            "one-shot parser differs from fixed text or label",
            id="wrong-first-text",
        ),
        pytest.param(
            lambda _data, _label: ("g:café 日本😀", None),
            None,
            "one-shot parser differs from fixed text or label",
            id="wrong-first-label",
        ),
        pytest.param(
            None,
            lambda _data, _label, _width: ("", "UTF-8"),
            "streaming parser differs from fixed text or label",
            id="wrong-stream-text",
        ),
        pytest.param(
            None,
            lambda _data, _label, _width: ("g:café 日本😀", None),
            "streaming parser differs from fixed text or label",
            id="wrong-stream-label",
        ),
        pytest.param(
            lambda _data, _label: ("", None),
            lambda _data, _label, _width: ("", None),
            "one-shot parser differs from fixed text or label",
            id="shared-wrong-agreement",
        ),
    ],
)
def test_parser_byte_oracle_discriminates_wrong_results(
    one_shot: Callable[[bytes, str], tuple[str, str | None]] | None,
    stream: Callable[[bytes, str, int], tuple[str, str | None]] | None,
    expected: str,
) -> None:
    assert parser_bytes_check("utf8:g", one_shot, stream) == expected


def test_parser_byte_registry_generated_cases_and_controls() -> None:
    rng: Final[random.SystemRandom] = random.SystemRandom()
    generated: Final[list[str]] = [parser_bytes_generate(rng) for _ in range(100)]
    seeds: Final[list[str]] = parser_bytes_seeds()
    assert (
        len(seeds),
        all(parser_bytes_check(case) is None for case in [*seeds, *generated]),
        parser_bytes_controls(),
    ) == (
        210,
        True,
        {
            "wrong one-shot text": True,
            "wrong one-shot label": True,
            "wrong streaming text": True,
            "wrong streaming label": True,
            "shared wrong result": True,
        },
    )


def test_parser_byte_cli_compares_seed_floor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status: Final[int] = fuzz_parser_byte_invariants_main([
        "--oracle",
        "parser-bytes",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    assert (status, list(tmp_path.glob("crash-*")), "210" in capsys.readouterr().out) == (0, [], True)


def test_parser_byte_cli_reports_valid_fixture_rejection(mocker: MockerFixture, tmp_path: Path) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["parser-bytes"],
        check=partial(parser_bytes_check, one_shot=_reject_fixture),
        seeds=lambda: ["utf8:g"],
        floor=Floor(count=1, ratio=1),
    )
    mocker.patch.dict(ORACLES, {"parser-bytes": oracle}, clear=True)
    status: Final[int] = fuzz_parser_byte_invariants_main([
        "--oracle",
        "parser-bytes",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    findings: Final[list[Path]] = list(tmp_path.glob("*.json"))
    payload: Final[dict[str, str | int]] = json.loads(findings[0].read_text(encoding="utf-8"))
    assert (status, len(findings), payload["detail"], payload["hits"]) == (1, 1, "raised ValueError", 1)


def _reject_fixture(_data: bytes, _label: str) -> tuple[str, str | None]:
    message: Final[str] = "rejected valid bytes"
    raise ValueError(message)


def test_parser_byte_cli_rejects_vacuous_run(mocker: MockerFixture, tmp_path: Path) -> None:
    mocker.patch.dict(
        ORACLES,
        {"parser-bytes": replace(ORACLES["parser-bytes"], seeds=lambda: ["unknown:g"], floor=Floor(count=1, ratio=1))},
        clear=True,
    )
    assert (
        fuzz_parser_byte_invariants_main(["--oracle", "parser-bytes", "--minutes", "0", "--crash-dir", str(tmp_path)])
        == 2
    )


if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("case", "source", "expected"),
    [
        pytest.param("umlaut\n", "münchen.example", "xn--mnchen-3ya.example", id="umlaut"),
        pytest.param("sharp-s\n", "faß.example", "xn--fa-hia.example", id="nontransitional"),
        pytest.param("acute-decomposed\n", "a\u0301.example", "xn--1ca.example", id="acute-decomposed"),
        pytest.param("acute-precomposed\n", "á.example", "xn--1ca.example", id="acute-precomposed"),
        pytest.param("umlaut-decomposed\n", "u\u0308.example", "xn--tda.example", id="umlaut-decomposed"),
        pytest.param("japanese\n", "日本語.example", "xn--wgv71a119e.example", id="japanese"),
        pytest.param("greek\n", "δοκιμή.example", "xn--jxalpdlp.example", id="greek"),
        pytest.param("ignored\n", "ex\u00adample.example", "example.example", id="ignored-character"),
        pytest.param("fullwidth\n", "\uff26\uff2f\uff2f.example", "foo.example", id="fullwidth"),
        pytest.param("mapped-dot\n", "日本語。\uff2a\uff30.example", "xn--wgv71a119e.jp.example", id="mapped-dot"),
        pytest.param("umlaut\na", "amünchen.example", "xn--amnchen-o2a.example", id="affix"),
    ],
)
def test_idna_invariant_pins_public_output(case: str, source: str, expected: str) -> None:
    url: Final[str] = f"https://{expected}/"
    assert (normalize_url(f"https://{source}/"), normalize_url(url), idna_host_check(case)) == (url, url, None)


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("", id="empty"),
        pytest.param("umlaut", id="umlaut"),
        pytest.param("unknown\n", id="unknown-newline"),
        pytest.param("umlaut\nA", id="umlaut-newline-a"),
        pytest.param("umlaut\nabcdefghi", id="umlaut-newline-long"),
        pytest.param("umlaut\na\nb", id="umlaut-two-newlines"),
    ],
)
def test_idna_invariant_counts_unsupported_cases(case: str) -> None:
    with pytest.raises(OutOfScopeError):
        idna_host_check(case)


@pytest.mark.parametrize(
    ("normalize", "expected"),
    [
        pytest.param(lambda text: text, "IDNA output is not ASCII", id="unchanged-input"),
        pytest.param(
            lambda _text: "https://wrong.example/", "IDNA host differs from expected mapping", id="wrong-mapping"
        ),
        pytest.param(
            lambda _text: "https://xn--0.example/", "IDNA output has undecodable Punycode", id="invalid-punycode"
        ),
        pytest.param(lambda _text: "https://xn--u-ccb.example/", "IDNA decoded label is not NFC", id="non-nfc"),
        pytest.param(
            lambda _text: "https://xn--mnchen-3yA.example/", "IDNA Punycode is not canonical", id="noncanonical"
        ),
        pytest.param(
            lambda _text: _fuzz_idna_invariants_reject(), "rejects known-valid Unicode host", id="input-rejection"
        ),
        pytest.param(
            lambda text: _fuzz_idna_invariants_reject() if text.isascii() else normalize_url(text),
            "rejects canonical IDNA output",
            id="output-rejection",
        ),
        pytest.param(
            lambda text: f"{text}a" if text.isascii() else normalize_url(text),
            "IDNA output is not a fixpoint",
            id="unstable-output",
        ),
    ],
)
def test_idna_invariant_discriminates_failures(normalize: Callable[[str], str], expected: str) -> None:
    assert idna_host_check("umlaut\n", normalize) == expected


def _fuzz_idna_invariants_reject() -> str:
    msg = "rejected"
    raise ValueError(msg)


def test_idna_registry_has_discriminating_controls_and_seed_floor() -> None:
    oracle: Final[Oracle] = ORACLES["idna-host"]
    seeds: Final[list[str]] = oracle.seeds()
    assert (
        all(oracle.controls().values()),
        len(seeds),
        all(oracle.check(case) is None for case in seeds),
        oracle.floor,
    ) == (
        True,
        160,
        True,
        Floor(count=100, ratio=0.95),
    )


def test_idna_cli_writes_mapping_failure(mocker: MockerFixture, tmp_path: Path) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["idna-host"],
        check=partial(idna_host_check, normalize=lambda text: text),
        seeds=lambda: ["umlaut\n"],
        floor=Floor(count=1, ratio=1),
    )
    mocker.patch.dict(ORACLES, {"idna-host": oracle}, clear=True)
    status: Final[int] = fuzz_idna_invariants_main(["--minutes", "0", "--crash-dir", str(tmp_path)])
    findings: Final[list[Path]] = list(tmp_path.glob("*.json"))
    assert len(findings) == 1
    minimized: Final[str] = findings[0].with_suffix("").read_text(encoding="utf-8")
    assert (
        status,
        json.loads(findings[0].read_text()),
        findings[0].stem,
        idna_host_check(minimized, lambda text: text),
    ) == (
        1,
        {"oracle": "idna-host", "detail": "IDNA output is not ASCII", "hits": 1, "rng_seed": 0},
        f"crash-{hashlib.sha256(minimized.encode()).hexdigest()}",
        "IDNA output is not ASCII",
    )


if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("case", "reference", "expected"),
    [
        pytest.param("child", "g", "http://example.test/b/c/g", id="child"),
        pytest.param("current", "./g", "http://example.test/b/c/g", id="current"),
        pytest.param("parent", "../g", "http://example.test/b/g", id="parent"),
        pytest.param("grandparent", "../../g", "http://example.test/g", id="grandparent"),
        pytest.param("root", "/g", "http://example.test/g", id="root"),
        pytest.param("query", "?g", "http://example.test/b/c/d;p?g", id="query"),
        pytest.param("fragment", "#g", "http://example.test/b/c/d;p?q#g", id="fragment"),
        pytest.param("directory", "g/", "http://example.test/b/c/g/", id="directory"),
    ],
)
def test_resolve_links_oracle_pins_first_and_repeated_targets(case: str, reference: str, expected: str) -> None:
    base: str = "http://example.test/b/c/d;p?q"
    document = parse_fragment('<a href="">link</a>')
    document.select("a")[0].attrs["href"] = reference
    document.resolve_links(base)
    first: Final[str] = document.links()[0].url
    document.resolve_links(base)
    assert (first, document.links()[0].url, resolve_links_check(f"{case}:g")) == (expected, expected, None)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("parent", id="missing-separator"),
        pytest.param("unknown:g", id="unknown-case"),
        pytest.param("parent:", id="empty-leaf"),
        pytest.param("parent:g/path", id="path-in-leaf"),
        pytest.param("parent:é", id="unicode-leaf"),
        pytest.param(f"parent:g{'1' * 16}", id="overlong-leaf"),
    ],
)
def test_resolve_links_oracle_counts_unsupported_grammar(source: str) -> None:
    with pytest.raises(OutOfScopeError):
        resolve_links_check(source)


def _wrong_target(node: Node, _base: str) -> None:
    node.select("a")[0].attrs["href"] = "http://wrong.example/"


def _changed_repeat(node: Node, base: str) -> None:
    if node.links()[0].url.startswith("http:"):
        node.select("a")[0].attrs["href"] = f"{node.links()[0].url}a"
    else:
        node.resolve_links(base)


@pytest.mark.parametrize(
    ("resolve", "expected"),
    [
        pytest.param(lambda _node, _base: None, "resolution differs from RFC target", id="no-op"),
        pytest.param(_wrong_target, "resolution differs from RFC target", id="stable-wrong-target"),
        pytest.param(_changed_repeat, "resolved link changes on repeat", id="changed-repeat"),
    ],
)
def test_resolve_links_oracle_discriminates_failures(resolve: Callable[[Node, str], None], expected: str) -> None:
    assert resolve_links_check("parent:g", resolve) == expected


def test_resolve_links_registry_checks_seed_batch_and_controls() -> None:
    oracle: Final[Oracle] = ORACLES["resolve-links"]
    seeds: Final[list[str]] = oracle.seeds()
    assert (
        len(seeds),
        len(set(seeds)) >= 100,
        all(oracle.check(seed) is None for seed in seeds),
        oracle.controls(),
    ) == (
        500,
        True,
        True,
        {"unchanged relative link": True, "stable wrong target": True, "changed repeat": True},
    )


def test_resolve_links_cli_compares_seeds(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    result: Final[int] = fuzz_resolve_links_invariants_main([
        "--oracle",
        "resolve-links",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    assert (result, list(tmp_path.glob("crash-*")), "resolve-links" in capsys.readouterr().out) == (0, [], True)


def test_resolve_links_cli_writes_wrong_target_finding(mocker: MockerFixture, tmp_path: Path) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["resolve-links"],
        check=partial(resolve_links_check, resolve=_wrong_target),
        seeds=lambda: ["parent:g"],
        floor=Floor(count=1, ratio=1),
    )
    mocker.patch.dict(ORACLES, {"resolve-links": oracle}, clear=True)
    result: Final[int] = fuzz_resolve_links_invariants_main([
        "--oracle",
        "resolve-links",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    findings: Final[list[Path]] = list(tmp_path.glob("*.json"))
    payload: Final[dict[str, str | int]] = json.loads(findings[0].read_text(encoding="utf-8"))
    assert (result, len(findings), payload["oracle"], payload["detail"], payload["hits"]) == (
        1,
        1,
        "resolve-links",
        "resolution differs from RFC target",
        1,
    )


def test_resolve_links_cli_rejects_vacuous_run(mocker: MockerFixture, tmp_path: Path) -> None:
    mocker.patch.dict(
        ORACLES,
        {"resolve-links": replace(ORACLES["resolve-links"], seeds=lambda: ["parent"], floor=Floor(count=1, ratio=1))},
        clear=True,
    )
    assert (
        fuzz_resolve_links_invariants_main([
            "--oracle",
            "resolve-links",
            "--minutes",
            "0",
            "--crash-dir",
            str(tmp_path),
        ])
        == 2
    )


if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("case", "source", "expected"),
    [
        pytest.param(
            "p:Leaf:double:1:plain",
            '<Root xmlns:p="urn:p"><p:Leaf p:Key="Value" Key="Other">MiXeD</p:Leaf></Root>',
            [("Root", {"xmlns:p": "urn:p"}, "MiXeD"), ("p:Leaf", {"p:Key": "Value", "Key": "Other"}, "MiXeD")],
            id="qualified-case",
        ),
        pytest.param(
            "p:Leaf:double:3:plain",
            f"""<Root xmlns:p="urn:p">{'<p:Leaf p:Key="Value" Key="Other">MiXeD</p:Leaf>' * 3}</Root>""",
            [("Root", {"xmlns:p": "urn:p"}, "MiXeDMiXeDMiXeD")]
            + [("p:Leaf", {"p:Key": "Value", "Key": "Other"}, "MiXeD")] * 3,
            id="three-identical-children",
        ),
        pytest.param(
            "P:leaf:single:1:escaped",
            "<Root xmlns:P='urn:P'><P:leaf P:Key='&quot;&apos;&amp;&lt;' Key='Other'>&amp;&lt;&gt;</P:leaf></Root>",
            [("Root", {"xmlns:P": "urn:P"}, "&<>"), ("P:leaf", {"P:Key": "\"'&<", "Key": "Other"}, "&<>")],
            id="escaped-delimiters",
        ),
        pytest.param(
            "p:Leaf:double:1:literal",
            '<Root xmlns:p="urn:p"><p:Leaf p:Key="a\tb\r\nc\rd" Key="Other">a\tb\r\nc\rd</p:Leaf></Root>',
            [
                ("Root", {"xmlns:p": "urn:p"}, "a\tb\nc\nd"),
                ("p:Leaf", {"p:Key": "a b c d", "Key": "Other"}, "a\tb\nc\nd"),
            ],
            id="literal-whitespace",
        ),
        pytest.param(
            "p:Leaf:double:1:numeric",
            '<Root xmlns:p="urn:p"><p:Leaf p:Key="a&#9;b&#10;c&#13;d" Key="Other">a&#9;b&#10;c&#13;d</p:Leaf></Root>',
            [
                ("Root", {"xmlns:p": "urn:p"}, "a\tb\nc\rd"),
                ("p:Leaf", {"p:Key": "a\tb\nc\rd", "Key": "Other"}, "a\tb\nc\rd"),
            ],
            id="referenced-whitespace",
        ),
    ],
)
def test_xml_literal_trees(case: str, source: str, expected: list[tuple[str, dict[str, str], str]]) -> None:
    assert (
        [(node.tag, dict(node.attrs), node.text) for node in parse_xml(source).iter_elements()],
        xml_literal_check(case),
        xml_literal_check(case, lambda _node: source),
        xml_literal_check(case, lambda _node: "<Root/>"),
    ) == (expected, None, None, "serialized XML tree differs from literals")


def test_xml_literal_rejects_nested_second_child() -> None:
    source: Final[str] = (
        '<Root xmlns:p="urn:p"><p:Leaf p:Key="Value" Key="Other">MiXeD'
        '<p:Leaf p:Key="Value" Key="Other">MiXeD</p:Leaf></p:Leaf></Root>'
    )
    assert xml_literal_check("p:Leaf:double:2:plain", lambda _node: source) == (
        "serialized XML tree differs from literals"
    )


def test_xml_literal_checks_first_parse() -> None:
    assert xml_literal_check("p:Leaf:double:1:plain", read=lambda _source: parse_xml("<Root/>")) == (
        "parsed XML tree differs from literals"
    )


def test_xml_literal_rejects_unexpected_comment() -> None:
    assert xml_literal_check("p:Leaf:double:1:plain", lambda _node: "<Root><!--extra--></Root>") == (
        "serialized XML tree differs from literals"
    )


def test_xml_literal_checks_repeat_formatting() -> None:
    outputs: Final[Iterator[str]] = iter([
        '<Root xmlns:p="urn:p"><p:Leaf p:Key="Value" Key="Other">MiXeD</p:Leaf></Root>',
        "<Root xmlns:p='urn:p'><p:Leaf p:Key='Value' Key='Other'>MiXeD</p:Leaf></Root>",
    ])
    assert (
        xml_literal_check("p:Leaf:double:1:plain", lambda _node: next(outputs)) == "XML serialization changes on repeat"
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("", id="missing-program"),
        pytest.param("q:Leaf:double:1:plain", id="prefix-pool"),
        pytest.param("p:Other:double:1:plain", id="name-pool"),
        pytest.param("p:Leaf:bare:1:plain", id="quote-pool"),
        pytest.param("p:Leaf:double:0:plain", id="zero-children"),
        pytest.param("p:Leaf:double:4:plain", id="node-budget"),
        pytest.param("p:Leaf:double:1:raw", id="terminal-pool"),
    ],
)
def test_xml_literal_rejects_unsupported_grammar(case: str) -> None:
    with pytest.raises(UnsupportedXmlLiteralCaseError):
        xml_literal_check(case)
    with pytest.raises(OutOfScopeError):
        ORACLES["xml-literal-grammar"].check(case)


def test_xml_literal_production_sweep_and_bounds() -> None:
    rng: Final[random.Random] = random.Random(1018)  # ruff: ignore[suspicious-non-cryptographic-random-usage] - Reproducible grammar samples.
    cases: Final[list[str]] = [*xml_literal_seeds(), *(xml_literal_generate(rng) for _ in range(100))]
    assert (
        len(xml_literal_seeds()),
        {case.split(":")[index] for case in cases for index in (0, 1, 2, 4)},
        max(int(case.split(":")[3]) for case in cases),
        all(xml_literal_check(case) is None for case in cases),
        xml_literal_controls(),
    ) == (
        96,
        {"p", "P", "Leaf", "leaf", "single", "double", "plain", "escaped", "literal", "numeric"},
        3,
        True,
        {
            "nested second child": True,
            "changed declaration": True,
            "changed qualified name": True,
            "referenced whitespace folded": True,
        },
    )


def test_xml_literal_cli_seed_floor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status: Final[int] = fuzz_xml_literal_invariants_main([
        "--oracle",
        "xml-literal-grammar",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    assert (status, list(tmp_path.glob("crash-*")), "96" in capsys.readouterr().out) == (0, [], True)


def test_xml_literal_cli_emits_changed_declaration(mocker: MockerFixture, tmp_path: Path) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["xml-literal-grammar"],
        check=partial(
            xml_literal_check,
            serialize=lambda _node: '<Root xmlns:p="urn:wrong"><p:Leaf p:Key="Value" Key="Other">MiXeD</p:Leaf></Root>',
        ),
        seeds=lambda: ["p:Leaf:double:1:plain"],
        floor=Floor(count=1, ratio=1),
    )
    mocker.patch.dict(ORACLES, {"xml-literal-grammar": oracle}, clear=True)
    status: Final[int] = fuzz_xml_literal_invariants_main([
        "--oracle",
        "xml-literal-grammar",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    findings: Final[list[Path]] = list(tmp_path.glob("*.json"))
    payload: Final[dict[str, str | int]] = json.loads(findings[0].read_text(encoding="utf-8"))
    assert (status, len(findings), payload["detail"], payload["hits"]) == (
        1,
        1,
        "serialized XML tree differs from literals",
        1,
    )


def test_xml_literal_cli_rejection_is_out_of_scope(
    mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["xml-literal-grammar"], seeds=lambda: ["invalid"], floor=Floor(count=1, ratio=1)
    )
    mocker.patch.dict(ORACLES, {"xml-literal-grammar": oracle}, clear=True)
    status: Final[int] = fuzz_xml_literal_invariants_main([
        "--oracle",
        "xml-literal-grammar",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    assert (status, list(tmp_path.glob("*.json")), "VACUOUS RUN" in capsys.readouterr().err) == (2, [], True)


if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("case", "source", "expected"),
    [
        pytest.param(
            "inside:plain:plain:1",
            "<Root><!--note--><![CDATA[Value]]>&lt;&amp;</Root>",
            [
                ("Element", "Root", "Document"),
                ("Comment", "note", "Root"),
                ("CData", "Value", "Root"),
                ("Text", "<&", "Root"),
            ],
            id="lexical-kinds",
        ),
        pytest.param(
            "outside:plain:plain:2",
            f"<!--lead &amp;--><Root>{'<!--note--><![CDATA[Value]]>&lt;&amp;' * 2}</Root><!--tail-->",
            [("Comment", "lead &amp;", "Document"), ("Element", "Root", "Document")]
            + [("Comment", "note", "Root"), ("CData", "Value", "Root"), ("Text", "<&", "Root")] * 2
            + [("Comment", "tail", "Document")],
            id="outside-root-attachment",
        ),
        pytest.param(
            "inside:markup:markup:1",
            "<Root><!--<x> &amp;--><![CDATA[<x>&amp;]]>&lt;&amp;</Root>",
            [
                ("Element", "Root", "Document"),
                ("Comment", "<x> &amp;", "Root"),
                ("CData", "<x>&amp;", "Root"),
                ("Text", "<&", "Root"),
            ],
            id="opaque-reference-looking-data",
        ),
        pytest.param(
            "inside:lines:lines:1",
            "<Root><!--a\r\nb\rc--><![CDATA[a\r\nb\rc]]>&lt;&amp;</Root>",
            [
                ("Element", "Root", "Document"),
                ("Comment", "a\nb\nc", "Root"),
                ("CData", "a\nb\nc", "Root"),
                ("Text", "<&", "Root"),
            ],
            id="literal-line-endings",
        ),
        pytest.param(
            "inside:plain:markup:3",
            f"<Root>{'<!--note--><![CDATA[<x>&amp;]]>&lt;&amp;' * 3}</Root>",
            [("Element", "Root", "Document")]
            + [("Comment", "note", "Root"), ("CData", "<x>&amp;", "Root"), ("Text", "<&", "Root")] * 3,
            id="three-lexical-groups",
        ),
    ],
)
def test_xml_island_literal_nodes(case: str, source: str, expected: list[tuple[str, str, str]]) -> None:
    assert (
        [
            (type(node).__name__, _island_value(node), _island_parent(node))
            for node in parse_xml(source).descendants
            if isinstance(node, (Element, Comment, CData, Text))
        ],
        xml_island_check(case),
        xml_island_check(case, lambda _node: source.replace("\r\n", "\n").replace("\r", "\n")),
        xml_island_check(case, lambda _node: "<Root/>"),
    ) == (expected, None, None, "serialized XML islands differ from literals")


def _island_value(node: Node) -> str:
    return node.tag if isinstance(node, Element) else cast("Text", node).data


def _island_parent(node: Node) -> str:
    return node.parent.tag if isinstance(node.parent, Element) else "Document"


def test_xml_island_checks_first_parse() -> None:
    assert xml_island_check("inside:plain:plain:1", read=lambda _source: parse_xml("<Root/>")) == (
        "parsed XML islands differ from literals"
    )


def test_xml_island_rejects_unexpected_instruction() -> None:
    assert xml_island_check("inside:plain:plain:1", lambda _node: "<Root><?extra data?></Root>") == (
        "serialized XML islands differ from literals"
    )


def test_xml_island_rejects_changed_attachment() -> None:
    source: Final[str] = "<!--lead &amp;--><Root><!--note--><![CDATA[Value]]>&lt;&amp;<!--tail--></Root>"
    assert xml_island_check("outside:plain:plain:1", lambda _node: source) == (
        "serialized XML islands differ from literals"
    )


def test_xml_island_checks_repeat_formatting() -> None:
    outputs: Final[Iterator[str]] = iter([
        "<Root><!--note--><![CDATA[Value]]>&lt;&amp;</Root>",
        "<Root ><!--note--><![CDATA[Value]]>&lt;&amp;</Root>",
    ])
    assert xml_island_check("inside:plain:plain:1", lambda _node: next(outputs)) == (
        "XML island serialization changes on repeat"
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("", id="missing-program"),
        pytest.param("around:plain:plain:1", id="attachment-pool"),
        pytest.param("inside:hyphens:plain:1", id="comment-pool"),
        pytest.param("inside:plain:delimiter:1", id="cdata-pool"),
        pytest.param("inside:plain:plain:0", id="zero-groups"),
        pytest.param("inside:plain:plain:4", id="node-budget"),
    ],
)
def test_xml_island_rejects_unsupported_grammar(case: str) -> None:
    with pytest.raises(UnsupportedXmlIslandCaseError):
        xml_island_check(case)
    with pytest.raises(OutOfScopeError):
        ORACLES["xml-island-grammar"].check(case)


def test_xml_island_production_sweep_and_bounds() -> None:
    rng: Final[random.Random] = random.Random(1018)  # ruff: ignore[suspicious-non-cryptographic-random-usage] - Reproducible grammar samples.
    cases: Final[list[str]] = [*xml_island_seeds(), *(xml_island_generate(rng) for _ in range(100))]
    assert (
        len(xml_island_seeds()),
        {case.split(":")[index] for case in cases for index in (0, 1, 2)},
        max(int(case.rsplit(":", 1)[1]) for case in cases),
        all(xml_island_check(case) is None for case in cases),
        xml_island_controls(),
    ) == (
        54,
        {"inside", "outside", "plain", "markup", "lines"},
        3,
        True,
        {"CDATA converted to Text": True, "comment moved into Root": True, "CDATA reference decoded": True},
    )


def test_xml_island_cli_seed_floor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status: Final[int] = fuzz_xml_island_invariants_main([
        "--oracle",
        "xml-island-grammar",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    assert (status, list(tmp_path.glob("crash-*")), "54" in capsys.readouterr().out) == (0, [], True)


def test_xml_island_cli_emits_kind_loss(mocker: MockerFixture, tmp_path: Path) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["xml-island-grammar"],
        check=partial(xml_island_check, serialize=lambda _node: "<Root><!--note-->Value&lt;&amp;</Root>"),
        seeds=lambda: ["inside:plain:plain:1"],
        floor=Floor(count=1, ratio=1),
    )
    mocker.patch.dict(ORACLES, {"xml-island-grammar": oracle}, clear=True)
    status: Final[int] = fuzz_xml_island_invariants_main([
        "--oracle",
        "xml-island-grammar",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    findings: Final[list[Path]] = list(tmp_path.glob("*.json"))
    payload: Final[dict[str, str | int]] = json.loads(findings[0].read_text(encoding="utf-8"))
    assert (status, len(findings), payload["detail"], payload["hits"]) == (
        1,
        1,
        "serialized XML islands differ from literals",
        1,
    )


def test_xml_island_cli_rejection_is_out_of_scope(
    mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["xml-island-grammar"], seeds=lambda: ["invalid"], floor=Floor(count=1, ratio=1)
    )
    mocker.patch.dict(ORACLES, {"xml-island-grammar": oracle}, clear=True)
    status: Final[int] = fuzz_xml_island_invariants_main([
        "--oracle",
        "xml-island-grammar",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    assert (status, list(tmp_path.glob("*.json")), "VACUOUS RUN" in capsys.readouterr().err) == (2, [], True)


if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("case", "text", "expected"),
    [
        pytest.param(
            "sheet:ident:2:0", "a { --Foo : MiXeD ; --foo : UPPER ; }", "a{--Foo:MiXeD;--foo:UPPER}", id="name-case"
        ),
        pytest.param("inline:ident:1:0", " --Foo : MiXeD ; ", "--Foo:MiXeD", id="opaque-identifier"),
        pytest.param(
            "sheet:string:2:0",
            "a { --Foo : 'A B' ; --foo : 'x;y' ; }",
            "a{--Foo:'A B';--foo:'x;y'}",
            id="quoted-delimiter",
        ),
        pytest.param("inline:string:1:0", " --Foo : 'A B' ; ", "--Foo:'A B'", id="inline-string"),
    ],
)
def test_css_custom_literals_require_conservation_and_shortening(case: str, text: str, expected: str) -> None:
    printer: Final[Callable[[str], str]] = {"sheet": minify_css, "inline": minify_css_inline}[
        case.split(":", maxsplit=1)[0]
    ]
    assert (
        printer(text),
        printer(expected),
        css_custom_check(case),
        css_custom_check(case, lambda _text: expected),
        css_custom_check(case, lambda text: text),
    ) == (
        expected,
        expected,
        None,
        None,
        "custom-property tokens differ from literals",
    )


@pytest.mark.parametrize("quote", [pytest.param("'", id="single-quote"), pytest.param('"', id="double-quote")])
def test_css_custom_accepts_either_string_quote(quote: str) -> None:
    expected: Final[str] = f"--Foo:{quote}A B{quote}"
    assert css_custom_check("inline:string:1:0", lambda _text: expected) is None


def test_css_custom_repeated_output_is_checked() -> None:
    expected: Final[str] = "--Foo:MiXeD"
    assert css_custom_check("inline:ident:1:0", lambda text: expected if text != expected else f"{expected} ") == (
        "custom-property output changes on repeat"
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("", id="missing-program"),
        pytest.param("sheet:ident:0:0", id="zero-declarations"),
        pytest.param("sheet:ident:5:0", id="node-budget"),
        pytest.param("sheet:string:1:8", id="payload-pool"),
        pytest.param("other:ident:1:0", id="root-production"),
        pytest.param("inline:color:1:0", id="leaf-production"),
    ],
)
def test_css_custom_rejects_unsupported_productions(case: str) -> None:
    with pytest.raises(UnsupportedCssCustomCaseError):
        css_custom_check(case)
    with pytest.raises(OutOfScopeError):
        ORACLES["css-custom-tokens"].check(case)


def test_css_custom_production_sweep_and_bounds() -> None:
    seeds: Final[list[str]] = css_custom_seeds()
    rng: Final[random.Random] = random.Random(1018)  # ruff: ignore[suspicious-non-cryptographic-random-usage] - Reproduce grammar samples; no security tokens.
    generated: Final[list[str]] = [css_custom_generate(rng) for _ in range(100)]
    productions: Final[Counter[tuple[str, ...]]] = Counter(tuple(case.split(":")[:2]) for case in seeds)
    assert (
        len(seeds),
        productions,
        all(css_custom_check(case) is None for case in [*seeds, *generated]),
        max(int(case.split(":")[2]) for case in [*seeds, *generated]),
        css_custom_controls(),
    ) == (
        128,
        {("sheet", "ident"): 32, ("sheet", "string"): 32, ("inline", "ident"): 32, ("inline", "string"): 32},
        True,
        4,
        {"identity minifier": True, "folded name": True, "folded payload": True, "lost string content": True},
    )


def test_css_custom_cli_seed_floor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status: Final[int] = fuzz_css_custom_invariants_main([
        "--oracle",
        "css-custom-tokens",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    assert (status, list(tmp_path.glob("crash-*")), "128" in capsys.readouterr().out) == (0, [], True)


def test_css_custom_cli_emits_token_loss(mocker: MockerFixture, tmp_path: Path) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["css-custom-tokens"],
        check=partial(css_custom_check, minify=lambda _text: ""),
        seeds=lambda: ["inline:ident:1:0"],
        floor=Floor(count=1, ratio=1),
    )
    mocker.patch.dict(ORACLES, {"css-custom-tokens": oracle}, clear=True)
    status: Final[int] = fuzz_css_custom_invariants_main([
        "--oracle",
        "css-custom-tokens",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    findings: Final[list[Path]] = list(tmp_path.glob("*.json"))
    payload: Final[dict[str, str | int]] = json.loads(findings[0].read_text(encoding="utf-8"))
    assert (status, len(findings), payload["detail"], payload["hits"]) == (
        1,
        1,
        "custom-property tokens differ from literals",
        1,
    )


def test_css_custom_cli_rejection_is_out_of_scope(
    mocker: MockerFixture, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["css-custom-tokens"], seeds=lambda: ["invalid"], floor=Floor(count=1, ratio=1)
    )
    mocker.patch.dict(ORACLES, {"css-custom-tokens": oracle}, clear=True)
    status: Final[int] = fuzz_css_custom_invariants_main([
        "--oracle",
        "css-custom-tokens",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    assert (status, list(tmp_path.glob("*.json")), "VACUOUS RUN" in capsys.readouterr().err) == (2, [], True)


if TYPE_CHECKING:
    from types import ModuleType

    from pytest_mock import MockerFixture

_XML: Final[str] = '<root id="n0"><item id="n1" score="2">alpha</item><item id="n2" score="5">beta</item></root>'


@pytest.fixture
def anchored() -> ModuleType:
    return pytest.importorskip("fuzz.xpath_anchored", exc_type=ImportError)


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("predicate", "target", "expected"),
    [
        pytest.param("@score < 3", "n1", ("n1",), id="retained-true"),
        pytest.param("@score < 3", "n2", ("n2",), id="negated-false"),
        pytest.param("position()=1", "n2", ("n2",), id="selection-position-context"),
        pytest.param("count(child::*)", "n1", ("n1", "n2"), id="numeric-boolean-conversion"),
        pytest.param("@missing", "n1", ("n1", "n2"), id="empty-node-set"),
    ],
)
def test_xpath_anchored_retains_target(
    anchored: ModuleType, predicate: str, target: str, expected: tuple[str, ...]
) -> None:
    verdict: Final[AnchoredVerdict] = next(
        anchored.compare(anchored.Case(xml=_XML, target=target, predicate=predicate))
    )
    assert (verdict.ours, verdict.reference) == (("nodes", expected), ("nodes", expected))


@pytest.mark.oracle
def test_xpath_anchored_compares_values_and_types(anchored: ModuleType) -> None:
    rows: Final[list[AnchoredVerdict]] = list(
        anchored.compare(anchored.Case(xml=_XML, target="n1", predicate="@score < 3"))
    )
    assert [(row.ours, row.reference) for row in rows] == [
        (("nodes", ("n1",)), ("nodes", ("n1",))),
        (("nodes", ("n1",)), ("nodes", ("n1",))),
        (("nodes", ("alpha",)), ("nodes", ("alpha",))),
        (("number", 1.0), ("number", 1.0)),
        (("boolean", True), ("boolean", True)),
        (("string", "alpha"), ("string", "alpha")),
    ]


@pytest.mark.oracle
@pytest.mark.parametrize("expression", ["count(self::*)", "count(ancestor-or-self::*)", "count(..)", "name(self::*)"])
def test_xpath_anchored_engines_start_at_the_same_node(anchored: ModuleType, expression: str) -> None:
    ours, reference = anchored.contexts(_XML)
    assert ours.xpath(expression) == reference.xpath(expression)


@pytest.mark.oracle
def test_xpath_anchored_reports_evaluation_rejection(anchored: ModuleType) -> None:
    assert [
        (row.ours, row.reference)
        for row in anchored.compare(anchored.Case(xml=_XML, target="n1", predicate="unknown()"))
    ] == [(("error", "evaluation"), ("error", "evaluation"))] * 6


@pytest.mark.oracle
def test_xpath_anchored_control_changes_actual_boolean_answer(anchored: ModuleType) -> None:
    rows: Final[list[AnchoredVerdict]] = list(
        anchored.compare(anchored.Case(xml=_XML, target="n1", predicate="@score < 3"), negative_control=True)
    )
    assert [(row.ours, row.reference) for row in rows if row.ours != row.reference] == [
        (("boolean", False), ("boolean", True))
    ]


@pytest.mark.oracle
@pytest.mark.parametrize(
    "seed",
    [
        pytest.param(0, id="first"),
        pytest.param(1, id="second"),
        pytest.param(7, id="root-target"),
        pytest.param(42, id="later-seed"),
    ],
)
def test_xpath_anchored_generation_is_deterministic_and_bounded(anchored: ModuleType, seed: int) -> None:
    case: Final[AnchoredCase] = anchored.generate(seed)
    elements: Final[list[lxml.etree._Element]] = list(
        pytest.importorskip("lxml.etree").fromstring(case.xml.encode()).iter()
    )
    identifiers: Final[list[str | None]] = [element.get("id") for element in elements]
    assert (
        case == anchored.generate(seed),
        case != anchored.generate(seed + 1),
        case.seed,
        8 <= len(elements) <= 16,
        len(set(identifiers)),
        case.target in identifiers,
    ) == (
        True,
        True,
        seed,
        True,
        len(elements),
        True,
    )


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("extra", "expected_status", "findings"),
    [
        pytest.param([], 0, 0, id="agreement"),
        pytest.param(["--negative-control"], 1, 2, id="actual-engine-control"),
    ],
)
def test_xpath_anchored_cli_summary(
    anchored: ModuleType, capsys: pytest.CaptureFixture[str], extra: list[str], expected_status: int, findings: int
) -> None:
    status: Final[int] = anchored.main(["--seed", "0", "--cases", "2", *extra])
    assert (status, json.loads(capsys.readouterr().out.splitlines()[-1])) == (
        expected_status,
        {"summary": {"cases": 2, "rows": 12, "findings": findings}},
    )


@pytest.mark.oracle
@pytest.mark.parametrize("count", [pytest.param("0", id="empty"), pytest.param("257", id="over-limit")])
def test_xpath_anchored_cli_rejects_unbounded_batches(anchored: ModuleType, count: str) -> None:
    with pytest.raises(SystemExit) as error:
        anchored.main(["--cases", count])
    assert error.value.code == 2


@pytest.mark.oracle
@pytest.mark.usefixtures("anchored")
def test_xpath_anchored_script_entry(mocker: MockerFixture, capsys: pytest.CaptureFixture[str]) -> None:
    mocker.patch("sys.argv", ["xpath_anchored.py", "--cases", "1"])
    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(Path(__file__).parents[1] / "tools" / "fuzz" / "xpath_anchored.py"), run_name="__main__")
    assert (error.value.code, json.loads(capsys.readouterr().out.splitlines()[-1])) == (
        0,
        {"summary": {"cases": 1, "rows": 6, "findings": 0}},
    )


if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("case", "data", "label", "decoded"),
    [
        pytest.param("utf-8-bom\ncafé", b"\xef\xbb\xbf<p>caf\xc3\xa9</p>", "UTF-8-SIG", "<p>café</p>", id="utf8-bom"),
        pytest.param(
            "utf-16le-bom\ncafé",
            b"\xff\xfe" + "<p>café</p>".encode("utf-16-le"),
            "UTF-16LE",
            "\ufeff<p>café</p>",
            id="utf16le-bom",
        ),
        pytest.param(
            "utf-16be-bom\ncafé",
            b"\xfe\xff" + "<p>café</p>".encode("utf-16-be"),
            "UTF-16BE",
            "\ufeff<p>café</p>",
            id="utf16be-bom",
        ),
        pytest.param(
            "utf-8-bom-conflicting-meta\ncafé",
            b"\xef\xbb\xbf<meta charset=windows-1252><p>caf\xc3\xa9</p>",
            "UTF-8-SIG",
            "<meta charset=windows-1252><p>café</p>",
            id="utf8-bom-conflicting-meta",
        ),
        pytest.param(
            "utf-16le-bom-conflicting-meta\ncafé",
            b"\xff\xfe" + "<meta charset=utf-8><p>café</p>".encode("utf-16-le"),
            "UTF-16LE",
            "\ufeff<meta charset=utf-8><p>café</p>",
            id="utf16le-bom-conflicting-meta",
        ),
        pytest.param(
            "utf-16be-bom-conflicting-meta\ncafé",
            b"\xfe\xff" + "<meta charset=utf-8><p>café</p>".encode("utf-16-be"),
            "UTF-16BE",
            "\ufeff<meta charset=utf-8><p>café</p>",
            id="utf16be-bom-conflicting-meta",
        ),
        pytest.param(
            "utf-8-pragma-first\ncafé",
            b'<meta http-equiv=Content-Type content="text/html; charset=utf-8"><p>caf\xc3\xa9</p>',
            "UTF-8",
            '<meta http-equiv=Content-Type content="text/html; charset=utf-8"><p>café</p>',
            id="utf-8-pragma-first",
        ),
        pytest.param(
            "utf-8-content-first\ncafé",
            b'<meta content="text/html; charset=utf-8" http-equiv=Content-Type><p>caf\xc3\xa9</p>',
            "UTF-8",
            '<meta content="text/html; charset=utf-8" http-equiv=Content-Type><p>café</p>',
            id="utf-8-content-first",
        ),
        pytest.param(
            "windows-1252-pragma-first\ncafé",
            b'<meta http-equiv=Content-Type content="text/html; charset=windows-1252"><p>caf\xe9</p>',
            "windows-1252",
            '<meta http-equiv=Content-Type content="text/html; charset=windows-1252"><p>café</p>',
            id="windows-1252-pragma-first",
        ),
        pytest.param(
            "windows-1252-content-first\ncafé",
            b'<meta content="text/html; charset=windows-1252" http-equiv=Content-Type><p>caf\xe9</p>',
            "windows-1252",
            '<meta content="text/html; charset=windows-1252" http-equiv=Content-Type><p>café</p>',
            id="windows-1252-content-first",
        ),
        pytest.param(
            "utf-8-meta\ncafé",
            b"<meta charset=utf-8><p>caf\xc3\xa9</p>",
            "UTF-8",
            "<meta charset=utf-8><p>café</p>",
            id="utf8-meta",
        ),
        pytest.param(
            "windows-1252-meta\ncafé",
            b"<meta charset=windows-1252><p>caf\xe9</p>",
            "windows-1252",
            "<meta charset=windows-1252><p>café</p>",
            id="windows1252-meta",
        ),
    ],
)
def test_encoding_invariants_pin_public_outputs(case: str, data: bytes, label: str, decoded: str) -> None:
    match: Final[EncodingMatch] = detect(data)
    assert match.codec is not None
    assert (
        match.encoding,
        data.decode(match.codec),
        parse(data).text,
        encoding_stream_check(case),
        encoding_decode_check(case),
    ) == (label, decoded, "café", None, None)


@pytest.mark.parametrize(
    "check",
    [
        pytest.param(encoding_stream_check, id="stream"),
        pytest.param(encoding_decode_check, id="decode"),
    ],
)
@pytest.mark.parametrize(
    "case",
    [
        pytest.param("utf-8-bom", id="missing-separator"),
        pytest.param("unknown\ntext", id="unknown-fixture"),
        pytest.param("empty\ntext", id="nonempty-sentinel"),
        pytest.param(f"utf-8-meta\n{'a' * 257}", id="bounded-size"),
        pytest.param("utf-8-meta\n\x00", id="html-nul-preprocessing"),
        pytest.param("utf-8-meta\n<p>", id="markup"),
        pytest.param("utf-8-meta\n&copy;", id="entity"),
        pytest.param("windows-1252-meta\n𐐀", id="unrepresentable"),
    ],
)
def test_encoding_invariants_reject_unsupported_cases(check: Callable[[str], str | None], case: str) -> None:
    with pytest.raises(OutOfScopeError):
        check(case)


def test_encoding_stream_empty_sentinel() -> None:
    detector: Final[EncodingDetector] = EncodingDetector()
    detector.feed(b"")
    assert (detect(b""), detector.close(), encoding_stream_check("empty\n")) == (
        EncodingMatch(encoding=None, confidence=0.0, language=None),
        EncodingMatch(encoding=None, confidence=0.0, language=None),
        None,
    )


def test_encoding_decode_empty_sentinel_is_out_of_scope() -> None:
    with pytest.raises(OutOfScopeError):
        encoding_decode_check("empty\n")


@pytest.mark.parametrize(
    ("check", "expected"),
    [
        pytest.param(
            lambda case: encoding_stream_check(
                case, one_shot=lambda _data: EncodingMatch(encoding=None, confidence=0.0, language=None)
            ),
            "one-shot detection differs from expected match",
            id="wrong-one-shot",
        ),
        pytest.param(
            lambda case: encoding_stream_check(
                case, stream=lambda _data, _width: EncodingMatch(encoding=None, confidence=0.0, language=None)
            ),
            "chunked detection differs from expected match",
            id="wrong-stream",
        ),
        pytest.param(
            lambda case: encoding_decode_check(
                case, detect_bytes=lambda _data: EncodingMatch(encoding=None, confidence=0.0, language=None)
            ),
            "detection differs from expected match",
            id="wrong-detection",
        ),
        pytest.param(
            lambda case: encoding_decode_check(case, decode=lambda _data, _codec: ""),
            "detected codec differs from expected text",
            id="wrong-codec",
        ),
        pytest.param(
            lambda case: encoding_decode_check(case, parse_text=lambda _data: None),
            "byte parse differs from expected text",
            id="missing-parse-text",
        ),
    ],
)
@pytest.mark.parametrize(
    "case",
    [
        pytest.param("utf-8-bom-conflicting-meta\ncafé", id="utf8-conflict"),
        pytest.param("utf-16le-bom-conflicting-meta\ncafé", id="utf16le-conflict"),
        pytest.param("utf-16be-bom-conflicting-meta\ncafé", id="utf16be-conflict"),
        pytest.param("utf-8-meta\ncafé", id="utf-8-meta"),
        pytest.param("utf-8-pragma-first\ncafé", id="utf-8-pragma-first"),
        pytest.param("utf-8-content-first\ncafé", id="utf-8-content-first"),
        pytest.param("windows-1252-pragma-first\ncafé", id="windows-1252-pragma-first"),
        pytest.param("windows-1252-content-first\ncafé", id="windows-1252-content-first"),
    ],
)
def test_encoding_invariants_discriminate_failures(
    case: str, check: Callable[[str], str | None], expected: str
) -> None:
    assert check(case) == expected


@pytest.mark.parametrize(
    "name", [pytest.param("encoding-stream", id="stream"), pytest.param("encoding-decode", id="decode")]
)
def test_encoding_registry_controls_seeds_and_floor(name: str) -> None:
    oracle: Final[Oracle] = ORACLES[name]
    assert (
        oracle.check("utf-8-meta\ncafé"),
        all(oracle.controls().values()),
        oracle.floor.count,
        len(oracle.seeds()),
    ) == (None, True, 100, 169)


def test_encoding_cli_replays_seed_floor(tmp_path: Path) -> None:
    assert (
        fuzz_encoding_invariants_main([
            "--oracle",
            "encoding-stream",
            "--oracle",
            "encoding-decode",
            "--minutes",
            "0",
            "--crash-dir",
            str(tmp_path),
        ])
        == 0
    )


def test_encoding_cli_emits_wrong_detection(mocker: MockerFixture, tmp_path: Path) -> None:
    oracle: Final[Oracle] = replace(
        ORACLES["encoding-stream"],
        check=partial(
            encoding_stream_check, one_shot=lambda _data: EncodingMatch(encoding=None, confidence=0.0, language=None)
        ),
        seeds=lambda: ["utf-8-meta\ncafé"],
        floor=Floor(count=1, ratio=1),
    )
    mocker.patch.dict(ORACLES, {"encoding-stream": oracle}, clear=True)
    status: Final[int] = fuzz_encoding_invariants_main([
        "--oracle",
        "encoding-stream",
        "--minutes",
        "0",
        "--crash-dir",
        str(tmp_path),
    ])
    assert (status, [json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.glob("crash-*.json")]) == (
        1,
        [
            {
                "oracle": "encoding-stream",
                "detail": "one-shot detection differs from expected match",
                "hits": 1,
                "rng_seed": 0,
            }
        ],
    )


if TYPE_CHECKING:
    from types import ModuleType

_RNG: Final[str] = "http://relaxng.org/ns/structure/1.0"


@pytest.fixture
def fuzz_rng_labels_engines() -> tuple[ModuleType, ModuleType]:
    load = pytest.importorskip
    return load("fuzz.rng_labels", exc_type=ImportError), load("lxml.etree", exc_type=ImportError)


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param(
            f'<correct><element xmlns="{_RNG}" name="root"><text/></element></correct>'
            "<valid><root>yes</root></valid><invalid><other/></invalid>",
            [
                ("turbohtml", "compilation", True, True),
                ("libxml2", "compilation", True, True),
                ("turbohtml", "validation", True, True),
                ("libxml2", "validation", True, True),
                ("turbohtml", "validation", False, False),
                ("libxml2", "validation", False, False),
            ],
            id="both-document-labels",
        ),
        pytest.param(
            f'<incorrect><grammar xmlns="{_RNG}"/></incorrect>',
            [("turbohtml", "compilation", False, False), ("libxml2", "compilation", False, False)],
            id="incorrect-schema",
        ),
        pytest.param(
            f'<incorrect><element xmlns="{_RNG}" name="foo"><externalRef/></element></incorrect>',
            [("turbohtml", "compilation", False, False), ("libxml2", "compilation", False, False)],
            id="missing-external-href",
        ),
        pytest.param(
            f'<incorrect><grammar xmlns="{_RNG}"><include/><start><element name="foo">'
            "<empty/></element></start></grammar></incorrect>",
            [("turbohtml", "compilation", False, False), ("libxml2", "compilation", False, False)],
            id="missing-include-href",
        ),
        pytest.param(
            f'<correct><grammar xmlns="{_RNG}"/></correct><valid><root/></valid>',
            [
                ("turbohtml", "compilation", True, False),
                ("libxml2", "compilation", True, False),
                ("turbohtml", "validation", True, None),
                ("libxml2", "validation", True, None),
            ],
            id="unavailable-document-verdicts",
        ),
    ],
)
def test_rng_labels_verdicts(
    fuzz_rng_labels_engines: tuple[ModuleType, ModuleType],
    case: str,
    expected: list[tuple[str, str, bool, bool | None]],
) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    assert [
        (row.engine, row.phase, row.expected, row.actual)
        for row in rng_labels.compare(etree.fromstring(f"<testSuite><testCase>{case}</testCase></testSuite>"))
    ] == expected


@pytest.mark.oracle
@pytest.mark.parametrize("name", ["dir", "resource", "testCase", "testSuite"])
def test_rng_labels_instance_names_are_not_resource_metadata(
    fuzz_rng_labels_engines: tuple[ModuleType, ModuleType], name: str
) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    suite: Final[lxml.etree._Element] = etree.fromstring(
        f'<testSuite><testCase><correct><element xmlns="{_RNG}" name="{name}"><empty/></element></correct>'
        f"<valid><{name}/></valid></testCase></testSuite>"
    )
    assert [(row.phase, row.actual) for row in rng_labels.compare(suite)] == [
        ("compilation", True),
        ("compilation", True),
        ("validation", True),
        ("validation", True),
    ]


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param(
            f'<dir name="sub"><resource name="x"><element xmlns="{_RNG}" name="foo"><empty/></element></resource>'
            f'</dir><correct><externalRef xmlns="{_RNG}" xml:base="sub/y" href="x"/></correct>'
            "<valid><foo/></valid><invalid><bar/></invalid>",
            [True, True, True, True, False, False],
            id="base-uri-hierarchy",
        ),
        pytest.param(
            f'<resource name="x"><grammar xmlns="{_RNG}"><start><element name="foo"><empty/></element></start>'
            f'</grammar></resource><correct><grammar xmlns="{_RNG}"><include href="x"/></grammar></correct>'
            "<valid><foo/></valid>",
            [True, True, True, True],
            id="include",
        ),
        pytest.param(
            f'<resource name="x">not a schema</resource><incorrect><externalRef xmlns="{_RNG}" href="x"/></incorrect>',
            [False, False],
            id="text-resource",
        ),
        pytest.param(f'<incorrect><externalRef xmlns="{_RNG}" href=""/></incorrect>', [False, False], id="empty-href"),
    ],
)
def test_rng_labels_resource_cases(
    fuzz_rng_labels_engines: tuple[ModuleType, ModuleType], case: str, expected: list[bool]
) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    suite: Final[lxml.etree._Element] = etree.fromstring(f"<testSuite><testCase>{case}</testCase></testSuite>")
    assert [row.actual for row in rng_labels.compare(suite)] == expected


@pytest.mark.oracle
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("", id="empty"),
        pytest.param("..", id="parent"),
        pytest.param("sub/x", id="nested"),
    ],
)
def test_rng_labels_rejects_resource_name_outside_case(
    fuzz_rng_labels_engines: tuple[ModuleType, ModuleType], name: str
) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    suite: Final[lxml.etree._Element] = etree.fromstring(
        f'<testSuite><testCase><resource name="{name}"/><correct><empty xmlns="{_RNG}"/></correct>'
        "</testCase></testSuite>"
    )
    with pytest.raises(ValueError, match="one path component"):
        list(rng_labels.compare(suite))


@pytest.mark.oracle
def test_rng_labels_preserves_inherited_qname_prefix(fuzz_rng_labels_engines: tuple[ModuleType, ModuleType]) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    suite: Final[lxml.etree._Element] = etree.fromstring(
        f'<testSuite xmlns:q="urn:example"><testCase><correct><element xmlns="{_RNG}" name="q:root">'
        "<empty/></element></correct><valid><q:root/></valid><invalid><root/></invalid></testCase></testSuite>"
    )
    assert [row.actual for row in rng_labels.compare(suite)] == [True, True, True, True, False, False]


@pytest.mark.oracle
def test_rng_labels_internal_entities(fuzz_rng_labels_engines: tuple[ModuleType, ModuleType]) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    suite: Final[lxml.etree._Element] = etree.fromstring(
        (
            '<!DOCTYPE testSuite [<!ENTITY word "expected">]><testSuite><testCase><correct>'
            f'<element xmlns="{_RNG}" name="root"><value>&word;</value></element></correct>'
            "<valid><root>&word;</root></valid><invalid><root>different</root></invalid></testCase></testSuite>"
        ).encode(),
        etree.XMLParser(resolve_entities="internal", no_network=True, load_dtd=False),
    )
    assert [row.actual for row in rng_labels.compare(suite)] == [True, True, True, True, False, False]


@pytest.mark.oracle
@pytest.mark.parametrize(
    "case",
    [
        pytest.param("<correct/><incorrect/>", id="two-labels"),
        pytest.param("<valid><root/></valid>", id="no-label"),
        pytest.param("<correct><root/><other/></correct>", id="multiple-roots"),
        pytest.param('<correct dtd="value"><root/></correct>', id="dtd"),
        pytest.param("<correct>outside<root/></correct>", id="leading-text"),
        pytest.param("<correct><root/>outside</correct>", id="trailing-text"),
    ],
)
def test_rng_labels_rejects_unsupported_extraction(
    fuzz_rng_labels_engines: tuple[ModuleType, ModuleType], case: str
) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    with pytest.raises(ValueError, match=r"testCase|single-root|outside"):
        list(rng_labels.compare(etree.fromstring(f"<testSuite><testCase>{case}</testCase></testSuite>")))


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param(
            f'<incorrect><grammar xmlns="{_RNG}"/></incorrect>',
            (0, {"compilation": 2}),
            id="agreement",
        ),
        pytest.param(
            f'<incorrect><element xmlns="{_RNG}" name="root"><empty/></element></incorrect>',
            (1, {"findings": 2}),
            id="both-engines-share-wrong-label",
        ),
        pytest.param(
            f'<correct><grammar xmlns="{_RNG}"/></correct><valid><root/></valid>',
            (1, {"findings": 2, "unavailable": 2}),
            id="compilation-rejection",
        ),
    ],
)
def test_rng_labels_cli(
    fuzz_rng_labels_engines: tuple[ModuleType, ModuleType],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    case: str,
    expected: tuple[int, dict[str, int]],
) -> None:
    corpus: Final[Path] = tmp_path / "suite.xml"
    corpus.write_text(f"<testSuite><testCase>{case}</testCase></testSuite>")
    assert (
        fuzz_rng_labels_engines[0].main(["--corpus", str(corpus)]),
        json.loads(capsys.readouterr().out.splitlines()[-1]),
    ) == (expected[0], {"summary": expected[1]})


@pytest.mark.oracle
def test_rng_labels_cli_empty_corpus(
    fuzz_rng_labels_engines: tuple[ModuleType, ModuleType], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus: Final[Path] = tmp_path / "suite.xml"
    corpus.write_text("<testSuite/>")
    assert (
        fuzz_rng_labels_engines[0].main(["--corpus", str(corpus)]),
        json.loads(capsys.readouterr().out.splitlines()[-1]),
    ) == (2, {"summary": {}})


@pytest.mark.oracle
def test_rng_labels_cli_preparation_error_keeps_source_private(
    fuzz_rng_labels_engines: tuple[ModuleType, ModuleType], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus: Final[Path] = tmp_path / "suite.xml"
    corpus.write_text("<testSuite>private-marker")
    assert (fuzz_rng_labels_engines[0].main(["--corpus", str(corpus)]), capsys.readouterr()) == (
        2,
        ("", "Corpus preparation failed\n"),
    )


@pytest.mark.oracle
def test_rng_labels_preserves_prefix_used_only_in_instance_text(
    fuzz_rng_labels_engines: tuple[ModuleType, ModuleType],
) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    suite: Final[lxml.etree._Element] = etree.fromstring(
        f'<testSuite xmlns:e2="urn:second"><testCase><correct><element xmlns="{_RNG}" name="root">'
        '<value type="QName" datatypeLibrary="http://www.w3.org/2001/XMLSchema-datatypes">'
        "e2:xyzzy</value></element></correct><valid><root>e2:xyzzy</root></valid>"
        "<invalid><root>xyzzy</root></invalid></testCase></testSuite>"
    )
    assert [(row.phase, row.actual) for row in rng_labels.compare(suite) if row.engine == "libxml2"] == [
        ("compilation", True),
        ("validation", True),
        ("validation", False),
    ]


@pytest.mark.oracle
def test_rng_labels_hash_tracks_resources(fuzz_rng_labels_engines: tuple[ModuleType, ModuleType]) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    rows: Final[list[RngVerdict]] = [
        next(
            iter(
                rng_labels.compare(
                    etree.fromstring(
                        f'<testSuite><testCase><resource name="{name}"/><incorrect><grammar xmlns="{_RNG}"/>'
                        "</incorrect></testCase></testSuite>"
                    )
                )
            )
        )
        for name in ("first", "first", "second")
    ]
    assert (rows[0] == rows[1], rows[0].sha256 != rows[2].sha256) == (True, True)


@pytest.mark.oracle
def test_rng_labels_nested_suites(fuzz_rng_labels_engines: tuple[ModuleType, ModuleType]) -> None:
    rng_labels, etree = fuzz_rng_labels_engines
    suite: Final[lxml.etree._Element] = etree.fromstring(
        f"<testSuite><documentation>ignored</documentation><testSuite><testCase><incorrect>"
        f'<grammar xmlns="{_RNG}"/></incorrect></testCase></testSuite></testSuite>'
    )
    assert [(row.case_id, row.phase, row.actual) for row in rng_labels.compare(suite)] == [
        ("001", "compilation", False),
        ("001", "compilation", False),
    ]


if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "HTTP://Example.COM:80/a/../b?utm_source=x&z=2&a=1", "http://example.com/b?a=1&z=2", id="canonical"
        ),
        pytest.param("https://bücher.example/café", "https://xn--bcher-kva.example/caf%C3%A9", id="unicode"),
    ],
)
def test_normalize_url_invariant_pins_output(source: str, expected: str) -> None:
    assert (normalize_url(source), normalize_url(expected), normalize_url_check(source)) == (expected, expected, None)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("HTTP://Example.COM:80/?utm_source=x", "http://example.com/", id="canonical"),
        pytest.param(" http://test.org/?a=1&amp;b=2 ", "http://test.org/?a=1&b=2", id="markup-damage"),
    ],
)
def test_clean_url_invariant_pins_output(source: str, expected: str) -> None:
    assert (clean_url(source), clean_url(expected), clean_url_check(source)) == (expected, expected, None)


@pytest.mark.parametrize(
    ("check", "source"),
    [
        pytest.param(normalize_url_check, "http://[", id="malformed-normalization"),
        pytest.param(clean_url_check, "javascript:alert(1)", id="unsupported-cleaning"),
        pytest.param(clean_url_check, "http://[", id="malformed-cleaning"),
    ],
)
def test_url_invariants_count_initial_rejection_as_out_of_scope(
    check: Callable[[str], str | None], source: str
) -> None:
    with pytest.raises(OutOfScopeError):
        check(source)


@pytest.mark.parametrize(
    ("transform", "expected"),
    [
        pytest.param(lambda text: f"{text}a", "not a fixpoint: end vs letter", id="changed-output"),
        pytest.param(lambda text: "ok" if text == "raw" else None, "rejects its own output", id="none-after-success"),
        pytest.param(
            lambda text: _fuzz_url_invariants_reject() if text == "ok" else "ok",
            "rejects its own output",
            id="error-after-success",
        ),
    ],
)
def test_clean_url_invariant_discriminates_failures(transform: Callable[[str], str | None], expected: str) -> None:
    assert clean_url_check("raw", transform) == expected


def test_clean_url_invariant_rejects_error_on_input() -> None:
    with pytest.raises(OutOfScopeError):
        clean_url_check("raw", lambda _text: _fuzz_url_invariants_reject())


def _fuzz_url_invariants_reject() -> str:
    msg = "rejected"
    raise ValueError(msg)


@pytest.mark.parametrize("name", ["normalize-url-fixpoint", "clean-url-fixpoint"])
def test_url_registry_controls_and_floor(name: str) -> None:
    oracle = ORACLES[name]
    assert (oracle.check("HTTP://Example.COM:80/"), all(oracle.controls().values()), oracle.floor.count) == (
        None,
        True,
        100,
    )


def test_url_registry_seeds_use_wpt_inputs(mocker: MockerFixture, tmp_path: Path) -> None:
    wpt = tmp_path / "tools/fuzz-data/wpt/url/resources/urltestdata.json"
    wpt.parent.mkdir(parents=True)
    wpt.write_text(
        json.dumps(["description", {"input": "HTTP://Example.COM:80/", "href": "ignored"}]), encoding="utf-8"
    )
    corpus = tmp_path / "tools/fuzz/corpus/url"
    corpus.mkdir(parents=True)
    (corpus / "url.txt").write_text("https://seed.example/", encoding="utf-8")
    mocker.patch("fuzz.round_trip_oracles._ROOT", tmp_path)
    seeds = ORACLES["normalize-url-fixpoint"].seeds()
    assert (seeds[:2], len(seeds) > 100, "ignored" in seeds) == (
        ["HTTP://Example.COM:80/", "https://seed.example/"],
        True,
        False,
    )


def test_url_cli_emits_successful_cleaning_rejection(mocker: MockerFixture, tmp_path: Path) -> None:
    source = "HTTP://Example.COM:80/?utm_source=x"
    oracle = replace(
        ORACLES["clean-url-fixpoint"],
        check=partial(clean_url_check, clean=_drop_cleaned_url),
        seeds=lambda: [source],
        floor=Floor(count=1, ratio=1),
    )
    mocker.patch.dict(ORACLES, {"clean-url-fixpoint": oracle}, clear=True)
    status = fuzz_url_invariants_main(["--minutes", "0", "--crash-dir", str(tmp_path)])
    findings = list(tmp_path.glob("*.json"))
    sidecar = json.loads(findings[0].read_text(encoding="utf-8"))
    minimized = findings[0].with_suffix("").read_text(encoding="utf-8")
    assert (
        status,
        len(findings),
        sidecar,
        findings[0].stem,
        clean_url_check(minimized, _drop_cleaned_url),
    ) == (
        1,
        1,
        {"oracle": "clean-url-fixpoint", "detail": "rejects its own output", "hits": 1, "rng_seed": 0},
        f"crash-{hashlib.sha256(minimized.encode()).hexdigest()}",
        "rejects its own output",
    )


def _drop_cleaned_url(text: str) -> str | None:
    return None if text == "http://example.com/" else clean_url(text)
