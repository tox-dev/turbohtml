from __future__ import annotations

import json
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - the conformance oracle runs the installed vnu.jar
from enum import Enum, auto
from functools import partial
from importlib.util import find_spec
from pathlib import Path
from timeit import repeat
from typing import TYPE_CHECKING, Final, NamedTuple, cast

import pytest

from turbohtml import Element, parse
from turbohtml.conformance import ConformanceMessage, ConformanceReport, check, check_html

if TYPE_CHECKING:
    from work_steps import WorkSteps

_CLEAN: Final[str] = '<html lang="en"><head><title>Doc</title></head><body><h1>Hi</h1></body></html>'


def test_conformance_clean_document_is_valid() -> None:
    report = check_html(_CLEAN)
    assert report.valid is True
    assert report.messages == ()


def test_conformance_checks_reopened_formatting_once() -> None:
    obsolete = (
        "align bgcolor background bordercolor cellpadding cellspacing valign hspace vspace nowrap clear compact noshade"
    )
    fonts = "".join(f"<font {obsolete} role=x id=a n={index}>" for index in range(16))
    report = check_html(f"<p>{fonts}{'<p>1' * 2_000}")
    assert report.valid is False
    assert sum(message.code == "obsolete-element" for message in report.messages) == 16
    assert len(report.messages) < 400


def test_conformance_checks_attribute_less_reopened_formatting_once() -> None:
    report = check_html(f"<p>{'<big><font><strike><tt>' * 3}{'<p>1' * 500}")
    assert report.valid is False
    assert len(report.messages) < 100


@pytest.mark.parametrize("edited_index", [0, 1])
def test_conformance_checks_attributes_added_to_reopened_formatting(edited_index: int) -> None:
    document = parse("<p><font><p>x")
    fonts = document.find_all("font")
    assert len(fonts) == 2
    fonts[edited_index].attrs["role"] = "bogus"
    report = check(document)
    assert sum(message.code == "obsolete-element" for message in report.messages) == 2
    assert sum(message.code == "aria-invalid-role" for message in report.messages) == 1


@pytest.mark.parametrize(
    "attributes", [pytest.param("", id="attribute-less"), pytest.param(" class=c", id="attributes")]
)
def test_conformance_checks_renamed_reopened_formatting(attributes: str) -> None:
    document = parse(f"<p><b{attributes}><p>x")
    document.find_all("b")[1].tag = "img"
    assert [message.code for message in check(document).messages if message.code == "img-missing-alt"] == [
        "img-missing-alt"
    ]


@pytest.mark.parametrize("renamed_index", [0, 1])
def test_conformance_checks_renamed_selectedcontent_copy(renamed_index: int) -> None:
    document = parse(
        "<select><button><selectedcontent></selectedcontent></button><option><x-a></x-a></option></select>"
    )
    document.find_all("x-a")[renamed_index].tag = "acronym"
    assert [message.code for message in check(document).messages].count("obsolete-element") == 1


def test_conformance_checks_edited_values_of_reopened_formatting() -> None:
    document = parse("<p><font role=button id=a title=t><p>x<b id=z>")
    clone = document.find_all("font")[1]
    clone.attrs["role"] = "bogus"
    clone.attrs["id"] = "z"
    codes = [message.code for message in check(document).messages]
    assert codes.count("aria-invalid-role") == 1
    assert codes.count("duplicate-id") == 1


@pytest.mark.parametrize("kept", [pytest.param({}, id="swapped"), pytest.param({"class": "c"}, id="added")])
def test_conformance_checks_reopened_formatting_with_changed_attributes(kept: dict[str, str]) -> None:
    document = parse("<p><b class=c><p>x")
    clone = document.find_all("b")[1]
    del clone.attrs["class"]
    clone.attrs.update(kept)
    clone.attrs["align"] = "left"
    assert [message.code for message in check(document).messages].count("obsolete-attribute") == 1


def test_duplicate_id_message_quotes_at_most_eighty_characters() -> None:
    report = check_html(f'<p id="{"x" * 1_000}"></p><p id="{"x" * 1_000}"></p>')
    message = next(message for message in report.messages if message.code == "duplicate-id")
    assert "x" * 80 in message.message
    assert "x" * 81 not in message.message


def test_reopened_formatting_and_long_ids_scale_linearly(work_steps: WorkSteps) -> None:
    def markup(count: int) -> str:
        fonts = "".join(f'<font id="{"x" * 1_000}" role=x n={index}>' for index in range(count))
        return f"<p>{fonts}{'<p>text' * count}"

    work_steps.assert_linear(lambda count: partial(check_html, markup(count)), (200, 800))


def test_conformance_report_is_truthy_when_valid() -> None:
    assert bool(check_html(_CLEAN)) is True


def test_conformance_report_is_falsy_with_an_error() -> None:
    assert bool(check_html(body("<img src=x>"))) is False


def body(inner: str) -> str:
    return f'<html lang="en"><head><title>Doc</title></head><body>{inner}</body></html>'


def test_conformance_error_makes_document_invalid() -> None:
    assert check_html(body("<img src=x>")).valid is False


def test_conformance_warning_leaves_document_valid() -> None:
    report = check_html(body("<section><p>text</p></section>"))
    assert report.valid is True
    assert [message.code for message in report.warnings] == ["section-no-heading"]


def test_conformance_info_leaves_document_valid() -> None:
    report = check_html(body('<style type="text/css">a{color:red}</style>'))
    assert report.valid is True
    assert [message.code for message in report.infos] == ["redundant-type-attribute"]


def test_conformance_severity_views_partition_the_messages() -> None:
    report = check_html(
        '<html><body><img src=x><section><p>t</p></section><style type="text/css">a{}</style></body></html>'
    )
    assert {message.code for message in report.errors} == {"img-missing-alt", "missing-title"}
    assert {message.code for message in report.warnings} == {"section-no-heading", "missing-lang"}
    assert {message.code for message in report.infos} == {"redundant-type-attribute"}
    assert set(report.errors + report.warnings + report.infos) == set(report.messages)


def test_conformance_message_carries_code_severity_and_position() -> None:
    (message,) = check_html(body("<img src=x>")).messages
    assert isinstance(message, ConformanceMessage)
    assert (message.code, message.severity, message.message, message.line) == (
        "img-missing-alt",
        "error",
        "img element has no alt attribute",
        1,
    )
    assert message.column > 0


def test_conformance_check_accepts_a_parsed_document() -> None:
    assert check(parse(_CLEAN)).valid is True


def test_conformance_check_on_a_subtree_skips_document_rules() -> None:
    div = parse(body('<div><img src=x><span id="a"></span><span id="a"></span></div>')).find("div")
    assert div is not None
    assert sorted(message.code for message in check(div).messages) == ["duplicate-id", "img-missing-alt"]


@pytest.mark.parametrize(
    ("inner", "expected"),
    [
        pytest.param("<img src=x>", "img-missing-alt", id="img-no-alt"),
        pytest.param('<area href="x">', "area-missing-alt", id="area-href-no-alt"),
        pytest.param('<input type="image">', "input-image-missing-alt", id="input-image-no-alt"),
    ],
)
def test_conformance_alt_text_flags_violation(inner: str, expected: str) -> None:
    found = [message.code for message in check_html(body(inner)).messages]
    assert expected in found


@pytest.mark.parametrize(
    "inner",
    [
        pytest.param('<img src=x alt="a photo">', id="img-with-alt"),
        pytest.param('<area href="x" alt="a">', id="area-href-with-alt"),
        pytest.param("<area>", id="area-without-href"),
        pytest.param('<input type="image" alt="a">', id="input-image-with-alt"),
        pytest.param('<input type="text">', id="input-not-image"),
        pytest.param("<input>", id="input-no-type"),
        pytest.param("<input type>", id="input-type-valueless"),
    ],
)
def test_conformance_alt_text_accepts(inner: str) -> None:
    found = [message.code for message in check_html(body(inner)).messages]
    assert found == []


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("acronym", id="acronym-uninterned"),
        pytest.param("applet", id="applet"),
        pytest.param("basefont", id="basefont"),
        pytest.param("big", id="big"),
        pytest.param("bgsound", id="bgsound"),
        pytest.param("blink", id="blink-uninterned"),
        pytest.param("center", id="center"),
        pytest.param("dir", id="dir"),
        pytest.param("font", id="font"),
        pytest.param("frame", id="frame"),
        pytest.param("frameset", id="frameset"),
        pytest.param("isindex", id="isindex"),
        pytest.param("listing", id="listing"),
        pytest.param("marquee", id="marquee"),
        pytest.param("nobr", id="nobr"),
        pytest.param("noframes", id="noframes"),
        pytest.param("plaintext", id="plaintext"),
        pytest.param("spacer", id="spacer-uninterned"),
        pytest.param("strike", id="strike"),
        pytest.param("tt", id="tt"),
        pytest.param("xmp", id="xmp"),
    ],
)
def test_conformance_obsolete_elements(tag: str) -> None:
    assert "obsolete-element" in [message.code for message in check(Element(tag)).messages]


def test_conformance_custom_element_is_not_obsolete() -> None:
    assert "obsolete-element" not in [message.code for message in check(Element("custom-element")).messages]


@pytest.mark.parametrize(
    ("tag", "attr", "flagged"),
    [
        pytest.param("p", "align", True, id="align-any-element"),
        pytest.param("p", "background", True, id="background-any-element"),
        pytest.param("p", "bgcolor", True, id="bgcolor-any-element"),
        pytest.param("p", "bordercolor", True, id="bordercolor-any-element"),
        pytest.param("p", "cellpadding", True, id="cellpadding-any-element"),
        pytest.param("p", "cellspacing", True, id="cellspacing-any-element"),
        pytest.param("p", "clear", True, id="clear-any-element"),
        pytest.param("p", "compact", True, id="compact-any-element"),
        pytest.param("p", "hspace", True, id="hspace-any-element"),
        pytest.param("p", "noshade", True, id="noshade-any-element"),
        pytest.param("p", "nowrap", True, id="nowrap-any-element"),
        pytest.param("p", "valign", True, id="valign-any-element"),
        pytest.param("p", "vspace", True, id="vspace-any-element"),
        pytest.param("body", "alink", True, id="alink-on-body"),
        pytest.param("body", "link", True, id="link-on-body"),
        pytest.param("body", "text", True, id="text-on-body"),
        pytest.param("body", "vlink", True, id="vlink-on-body"),
        pytest.param("table", "frame", True, id="frame-on-table"),
        pytest.param("table", "rules", True, id="rules-on-table"),
        pytest.param("script", "language", True, id="language-on-script"),
        pytest.param("a", "charset", True, id="charset-on-a"),
        pytest.param("link", "charset", True, id="charset-on-link"),
        pytest.param("a", "rev", True, id="rev-on-a"),
        pytest.param("link", "rev", True, id="rev-on-link"),
        pytest.param("img", "longdesc", True, id="longdesc-on-img"),
        pytest.param("p", "alink", False, id="alink-not-on-p"),
        pytest.param("p", "link", False, id="link-not-on-p"),
        pytest.param("p", "text", False, id="text-not-on-p"),
        pytest.param("p", "vlink", False, id="vlink-not-on-p"),
        pytest.param("p", "frame", False, id="frame-not-on-p"),
        pytest.param("p", "rules", False, id="rules-not-on-p"),
        pytest.param("p", "language", False, id="language-not-on-p"),
        pytest.param("p", "charset", False, id="charset-not-on-p"),
        pytest.param("p", "rev", False, id="rev-not-on-p"),
        pytest.param("p", "longdesc", False, id="longdesc-not-on-p"),
        pytest.param("p", "title", False, id="conforming-attribute"),
    ],
)
def test_conformance_obsolete_attributes(tag: str, attr: str, *, flagged: bool) -> None:
    element = Element(tag, {attr: "x"})
    assert ("obsolete-attribute" in [message.code for message in check(element).messages]) is flagged


@pytest.mark.parametrize(
    ("inner", "expected"),
    [
        pytest.param('<div role="bogus">x</div>', "aria-invalid-role", id="invalid-role"),
        pytest.param('<div role="regionx">x</div>', "aria-invalid-role", id="invalid-role-extends-a-valid-name"),
        pytest.param('<div role="widget">x</div>', "aria-invalid-role", id="abstract-role-invalid"),
        pytest.param("<nav role=navigation>x</nav>", "aria-redundant-role", id="redundant-landmark"),
        pytest.param('<a href="x" role="link">y</a>', "aria-redundant-role", id="redundant-link-on-anchor"),
    ],
)
def test_conformance_aria_role_flags(inner: str, expected: str) -> None:
    found = codes(body(inner))
    assert expected in found


def codes(markup: str) -> list[str]:
    return [message.code for message in check_html(markup).messages]


@pytest.mark.parametrize(
    "inner",
    [
        pytest.param('<div role="note">x</div>', id="valid-role-no-implicit"),
        pytest.param('<a role="link">y</a>', id="anchor-without-href-not-redundant"),
        pytest.param('<div role="button">x</div>', id="role-not-matching-element"),
        pytest.param('<nav role="note">x</nav>', id="valid-role-differs-from-implicit"),
        pytest.param('<div role="note alert">x</div>', id="role-token-list-uses-first"),
        pytest.param('<div role="  ">x</div>', id="whitespace-only-role"),
        pytest.param("<div role>x</div>", id="valueless-role"),
    ],
)
def test_conformance_aria_role_accepts(inner: str) -> None:
    found = codes(body(inner))
    assert "aria-invalid-role" not in found
    assert "aria-redundant-role" not in found


@pytest.mark.parametrize(
    ("inner", "flagged"),
    [
        pytest.param('<script type="text/javascript">x()</script>', True, id="script-js-mime"),
        pytest.param('<script type="module">x()</script>', False, id="script-module-kept"),
        pytest.param('<script type="application/json">{}</script>', False, id="script-data-block-kept"),
        pytest.param('<style type="text/css">a{}</style>', True, id="style-css-mime"),
        pytest.param('<style type="text/plain">a{}</style>', False, id="style-other-mime"),
        pytest.param("<script>x()</script>", False, id="script-no-type"),
    ],
)
def test_conformance_redundant_type(inner: str, *, flagged: bool) -> None:
    assert ("redundant-type-attribute" in codes(body(inner))) is flagged


@pytest.mark.parametrize(
    ("inner", "flagged"),
    [
        pytest.param("<h1></h1>", True, id="empty-heading"),
        pytest.param("<h3>   </h3>", True, id="whitespace-only-heading"),
        pytest.param("<h2>Title</h2>", False, id="heading-with-text"),
        pytest.param("<h2><img src=x alt=a></h2>", False, id="heading-with-image"),
        pytest.param("<h1><svg><circle/></svg></h1>", True, id="heading-with-only-foreign-content"),
    ],
)
def test_conformance_empty_heading(inner: str, *, flagged: bool) -> None:
    assert ("empty-heading" in codes(body(inner))) is flagged


@pytest.mark.parametrize(
    ("inner", "flagged"),
    [
        pytest.param("<section><p>text</p></section>", True, id="section-no-heading"),
        pytest.param("<article><p>text</p></article>", True, id="article-no-heading"),
        pytest.param("<section><h2>t</h2><p>x</p></section>", False, id="section-with-heading"),
        pytest.param('<section aria-label="Intro"><p>x</p></section>', False, id="section-with-aria-label"),
        pytest.param('<section aria-labelledby="h"><p>x</p></section>', False, id="section-with-aria-labelledby"),
        pytest.param('<section title="Intro"><p>x</p></section>', False, id="section-with-title"),
        pytest.param("<nav><a href=x>y</a></nav>", False, id="nav-not-required-to-have-heading"),
    ],
)
def test_conformance_section_heading(inner: str, *, flagged: bool) -> None:
    assert ("section-no-heading" in codes(body(inner))) is flagged


@pytest.mark.parametrize(
    ("inner", "flagged"),
    [
        pytest.param('<span id="a"></span><span id="a"></span>', True, id="duplicate"),
        pytest.param('<span id="a"></span><span id="b"></span>', False, id="distinct"),
        pytest.param("<span id></span><span id></span>", False, id="valueless-id-ignored"),
        pytest.param('<span id=""></span><span id=""></span>', False, id="empty-id-ignored"),
    ],
)
def test_conformance_duplicate_id(inner: str, *, flagged: bool) -> None:
    assert ("duplicate-id" in codes(body(inner))) is flagged


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param('<html lang="en"><body><p>x</p></body></html>', id="absent"),
        pytest.param('<html lang="en"><head><title>   </title></head><body>x</body></html>', id="blank"),
    ],
)
def test_conformance_missing_title(markup: str) -> None:
    assert "missing-title" in codes(markup)


@pytest.mark.parametrize(
    ("markup", "flagged"),
    [
        pytest.param("<html><head><title>t</title></head><body>x</body></html>", True, id="no-lang"),
        pytest.param('<html lang="en"><head><title>t</title></head><body>x</body></html>', False, id="lang"),
        pytest.param('<html xml:lang="en"><head><title>t</title></head><body>x</body></html>', False, id="xml-lang"),
    ],
)
def test_conformance_missing_lang(markup: str, *, flagged: bool) -> None:
    assert ("missing-lang" in codes(markup)) is flagged


def test_conformance_title_with_a_non_text_child_is_empty() -> None:
    document = parse('<html lang="en"><title></title></html>')
    document.select("title")[0].append(Element("span"))
    assert [message.code for message in check(document).messages] == ["missing-title"]


def test_conformance_document_without_html_reports_only_missing_title() -> None:
    document = parse("<title>x</title>")
    html = document.find("html")
    assert html is not None
    html.extract()
    assert sorted(message.code for message in check(document).messages) == ["missing-title"]


def test_conformance_ignores_foreign_namespace_elements() -> None:
    report = check_html(body('<svg><image href="x"/></svg>'))
    assert [message.code for message in report.messages] == []


def test_conformance_rejects_a_non_node() -> None:
    with pytest.raises(TypeError):
        check("<p>not a node</p>")  # ty: ignore[invalid-argument-type]  # exercises the C type guard


def test_conformance_report_type_is_named_tuple() -> None:
    report = check_html(_CLEAN)
    assert isinstance(report, ConformanceReport)
    assert report == (True, ())


def test_check_returns_the_verdict_with_the_findings() -> None:
    report = check(parse("<title>t</title><html lang=en><img>"))
    assert (report.valid, [message.code for message in report.messages]) == (False, ["img-missing-alt"])


def test_check_is_valid_with_only_a_warning() -> None:
    report = check(parse("<title>t</title><html lang=en><section><p>x</p></section>"))
    assert (report.valid, [message.severity for message in report.messages]) == (True, ["warning"])


_ERROR: Final[ConformanceMessage] = ConformanceMessage("img-missing-alt", "error", "m", 1, 0)


_WARNING: Final[ConformanceMessage] = ConformanceMessage("missing-lang", "warning", "m", 1, 0)


def test_the_filter_keeps_only_the_named_severity_in_order() -> None:
    assert ConformanceReport(valid=True, messages=(_WARNING, _ERROR, _WARNING)).warnings == (_WARNING, _WARNING)


def test_the_filter_skips_a_message_whose_severity_is_not_a_str() -> None:
    report = ConformanceReport(valid=True, messages=(_Unlabelled(1), _ERROR))  # ty: ignore[invalid-argument-type]  # malformed message exercises the filter
    assert report.errors == (_ERROR,)


class _Unlabelled(NamedTuple):
    # A record whose severity is not a string, so it can never equal one.
    severity: int


def test_the_filter_needs_a_severity_on_every_message() -> None:
    with pytest.raises(AttributeError):
        _ = ConformanceReport(valid=True, messages=(_NotAMessage.SENTINEL,)).errors  # ty: ignore[invalid-argument-type]  # malformed message exercises the filter


class _NotAMessage(Enum):
    SENTINEL = auto()


def test_the_filter_rejects_a_list_of_messages() -> None:
    with pytest.raises(TypeError):
        _ = ConformanceReport(valid=True, messages=[_ERROR]).errors  # ty: ignore[invalid-argument-type]  # tests the runtime guard


def valid_doc(inner: str) -> str:
    return f"<!DOCTYPE html><html lang=en><head><title>Doc</title></head><body>{inner}</body></html>"


_VNU_JAR: Final[Path | None] = (
    Path(_SPEC.origin).with_name("vnu.jar") if (_SPEC := find_spec("vnujar")) and _SPEC.origin else None
)
_VNU_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(valid_doc("<h1>Heading</h1><p>text</p>"), id="conforming"),
    pytest.param(valid_doc('<img src="x" alt="a cat">'), id="img-with-alt-conforming"),
    pytest.param(valid_doc("<img src=x>"), id="img-missing-alt"),
    pytest.param(valid_doc("<font>x</font>"), id="obsolete-element"),
    pytest.param(valid_doc('<p align="center">x</p>'), id="obsolete-attribute"),
    pytest.param(valid_doc('<span id="a"></span><span id="a"></span>'), id="duplicate-id"),
    pytest.param(valid_doc('<div role="bogus">x</div>'), id="invalid-role"),
    pytest.param("<!DOCTYPE html><html lang=en><head></head><body><p>x</p></body></html>", id="missing-title"),
]


@pytest.mark.parametrize("markup", _VNU_CASES)
@pytest.mark.oracle
@pytest.mark.skipif(
    shutil.which("java") is None or _VNU_JAR is None or not _VNU_JAR.is_file(),
    reason="a JRE and vnu.jar are required",
)
def test_conformance_verdict_matches_vnu(markup: str) -> None:
    java: Final[str] = cast("str", shutil.which("java"))
    completed: Final[subprocess.CompletedProcess[bytes]] = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed Java arguments and in-repository markup
        [java, "-jar", str(_VNU_JAR), "--format", "json", "--stdin", "-"],
        input=markup.encode(),
        capture_output=True,
        check=False,
    )
    assert check_html(markup).valid is not any(
        message["type"] == "error" for message in json.loads(completed.stderr)["messages"]
    )


@pytest.mark.parametrize(
    "depth", [pytest.param(1, id="single"), pytest.param(64, id="nested-64"), pytest.param(256, id="nested-256")]
)
def test_conformance_nested_section_headings_with_heading(depth: int) -> None:
    assert codes(body(f"{'<section>' * depth}<h2>Title</h2>{'</section>' * depth}")) == []


@pytest.mark.parametrize(
    "depth", [pytest.param(1, id="single"), pytest.param(64, id="nested-64"), pytest.param(256, id="nested-256")]
)
def test_conformance_nested_section_headings_without_heading(depth: int) -> None:
    assert codes(body(f"{'<section>' * depth}<p>Text</p>{'</section>' * depth}")) == ["section-no-heading"] * depth


@pytest.mark.parametrize(
    ("inner", "expected"),
    [
        pytest.param(
            "<section><article><!--text--><svg><title>Title</title></svg></article></section>",
            ["section-no-heading", "section-no-heading"],
            id="foreign-title-and-comment",
        ),
        pytest.param(
            '<section id="x"><article id="x"></article></section><section><h2>Title</h2></section>',
            ["section-no-heading", "section-no-heading", "duplicate-id"],
            id="sibling-boundary-and-preorder",
        ),
        pytest.param(
            "<div><section><article></article></section></div><section><h2></h2></section>",
            ["section-no-heading", "section-no-heading", "empty-heading"],
            id="ancestor-sibling-boundary",
        ),
        pytest.param(
            '<section aria-label=""><article title="Title"><section></section></article></section>',
            ["section-no-heading"],
            id="labels-remain-local",
        ),
    ],
)
def test_conformance_section_scan_boundaries(inner: str, expected: list[str]) -> None:
    assert codes(body(inner)) == expected


def test_conformance_section_subtree_excludes_outer_heading() -> None:
    root: Final[Element | None] = parse("<section><article></article></section><h2>Outside</h2>").find("section")
    assert isinstance(root, Element)
    assert [message.code for message in check(root).messages] == ["section-no-heading", "section-no-heading"]


@pytest.mark.parametrize(
    "content", [pytest.param(" ", id="empty"), pytest.param("word", id="text"), pytest.param("<img alt=x>", id="image")]
)
def test_nested_headings_share_content_scan(content: str, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda n: partial(check, parse(f"{'<section><h1><b>' * n}{'<p> ' * n}{content}")), (32, 128)
    )


def test_nested_heading_cost_is_independent_of_text_position() -> None:
    def fastest(text: str) -> float:
        document = parse(body(f"{'<h1><b>' * 240}{text}"))
        assert check(document).messages == ()
        return min(repeat(partial(check, document), repeat=3, number=2))

    paragraphs = "<p> " * 4000
    assert fastest(f"{paragraphs}text") < 10 * fastest(f"text{paragraphs}")


def test_nested_heading_with_content_outside_inner_heading() -> None:
    assert codes(body("<h1>title<b><h2> </h2></b></h1>")) == ["empty-heading"]


def test_heading_scans_stop_before_unrelated_siblings(work_steps: WorkSteps) -> None:
    document = parse(body(f"<section><h2>Title</h2>{'<p>Text</p>' * 1000}</section>"))
    assert check(document).messages == ()
    assert 0 < work_steps(partial(check, document)) < 100
