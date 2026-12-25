from __future__ import annotations

import copy
import random
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # runs a fixed argv in a child interpreter
import sys
from functools import partial
from typing import TYPE_CHECKING, Final, Protocol

import pytest

from turbohtml import Document, Element, Node, Range, SelectorSyntaxError, Text, parse, parse_xml
from turbohtml.clean import linkify_node
from turbohtml.convert import css_to_xpath
from turbohtml.query import Query

if TYPE_CHECKING:
    from collections.abc import Callable

    from traced_bytes import RetainedBytes
    from work_steps import WorkSteps

# a <b> holding four nested ones: their walks take over the records each sibling key keeps per parent, so the walks of
# the outer run store a sibling answer for every key
_NESTED_B: Final[str] = f"{'<b>' * 5}{'</b>' * 5}"

_DOC: Final[str] = (
    '<section id="s" class="box wide">'
    '<h2 class="title">T</h2>'
    '<p class="lead first">one <a href="/x" rel="next">link</a></p>'
    "<p>two</p>"
    '<ul><li class="item">a</li><li class="item sel">b</li></ul>'
    '<my-widget data-k="v" lang="en-US">w</my-widget>'
    "</section>"
)
_NON_OVERLAPPING_NEEDLE: Final[str] = "".join(chr(0x100 + index) for index in range(70))


@pytest.mark.parametrize(
    ("selector", "tags"),
    [
        # simple selectors
        pytest.param("li", ["li", "li"], id="type"),
        pytest.param(".item", ["li", "li"], id="class"),
        pytest.param("#s", ["section"], id="id"),
        pytest.param("my-widget", ["my-widget"], id="unknown-tag-by-name"),
        # a type selector is ASCII case-insensitive even for a custom/unknown tag (issue #62)
        pytest.param("MY-WIDGET", ["my-widget"], id="unknown-tag-folds-case"),
        pytest.param("li.sel", ["li"], id="compound-type-class"),
        pytest.param("p.lead.first", ["p"], id="compound-two-classes"),
        # attribute operators
        pytest.param("[rel]", ["a"], id="exists"),
        pytest.param('[href="/x"]', ["a"], id="equals"),
        pytest.param('[class~="wide"]', ["section"], id="includes"),
        pytest.param('[lang|="en"]', ["my-widget"], id="dash"),
        pytest.param('[href^="/"]', ["a"], id="prefix"),
        pytest.param('[href$="x"]', ["a"], id="suffix"),
        pytest.param('[href*="/x"]', ["a"], id="substring"),
        pytest.param('[lang="EN-us" i]', ["my-widget"], id="case-insensitive"),
        pytest.param('[lang="EN-us" s]', [], id="case-sensitive"),
        pytest.param("[data-missing]", [], id="name-absent-in-tree"),
        pytest.param("[rel=nope]", [], id="value-mismatch"),
        pytest.param("[rel='next']", ["a"], id="single-quoted"),
        pytest.param("[CLASS]", ["section", "h2", "p", "li", "li"], id="uppercase-name"),
        # attribute operator near misses
        pytest.param('[href^="z"]', [], id="prefix-miss"),
        pytest.param('[href^="/xyz"]', [], id="prefix-too-long"),
        pytest.param('[href$="z"]', [], id="suffix-miss"),
        pytest.param('[href$="//xx"]', [], id="suffix-too-long"),
        pytest.param('[href*="zz"]', [], id="substring-miss"),
        pytest.param('[lang|="en-US"]', ["my-widget"], id="dash-exact"),
        pytest.param('[lang|="en-U"]', [], id="dash-no-boundary"),
        pytest.param('[lang|="en-US-x"]', [], id="dash-prefix-too-long"),
        pytest.param('[lang|="xx"]', [], id="dash-prefix-mismatch-at-boundary"),
        pytest.param('[class~="zzz"]', [], id="includes-miss"),
        # empty operand never matches the prefix/suffix/substring/includes ops
        pytest.param('[href^=""]', [], id="prefix-empty"),
        pytest.param('[href$=""]', [], id="suffix-empty"),
        pytest.param('[href*=""]', [], id="substring-empty"),
        pytest.param('[class~=""]', [], id="includes-empty"),
        # non-ASCII attribute names are not present, so they match nothing
        pytest.param("[café]", [], id="latin1-name"),
        pytest.param("[中]", [], id="bmp-name"),
        pytest.param("[😀]", [], id="astral-name"),
        # combinators
        pytest.param("section a", ["a"], id="descendant"),
        pytest.param("ul > li", ["li", "li"], id="child"),
        pytest.param("section > a", [], id="child-not-direct"),
        pytest.param("h2 + p", ["p"], id="adjacent-sibling"),
        pytest.param("p + h2", [], id="adjacent-no-preceding-element"),
        pytest.param("h2 ~ p", ["p", "p"], id="general-sibling"),
        pytest.param("table ~ p", [], id="general-sibling-no-preceding"),
        pytest.param("h2 ~ ul", ["ul"], id="general-sibling-scans-past-non-matches"),
        pytest.param("div > ul > li", [], id="child-chain-breaks-above-match"),
        pytest.param("h2 + ul", [], id="adjacent-compound-miss"),
        # :link/:any-link reduce to :is(a, area)[href] on a parsed tree (issue #349)
        pytest.param(":any-link", ["a"], id="any-link"),
        pytest.param(":link", ["a"], id="link"),
        pytest.param("a:any-link", ["a"], id="any-link-compound"),
        pytest.param(
            ":not(a:any-link)",
            ["html", "head", "body", "section", "h2", "p", "p", "ul", "li", "li", "my-widget"],
            id="not-any-link",
        ),
        # grouping
        pytest.param("h2, a", ["h2", "a"], id="comma-group-in-document-order"),
        pytest.param("#nope", [], id="id-present-but-mismatched"),
        # the encode buffers cap tag names at 60 bytes and attribute names at 124;
        # a longer name overruns the cap and cannot match any real element
        pytest.param("z" * 130, [], id="overlong-tag-name"),
        pytest.param(f"[{'z' * 130}]", [], id="overlong-attr-name"),
    ],
)
def test_select_over_doc(selector: str, tags: list[str]) -> None:
    assert _sel(_DOC, selector) == tags


def _sel(html: str, selector: str) -> list[str]:
    return [element.tag for element in parse(html).select(selector)]


@pytest.mark.parametrize(
    ("value", "needle", "flag", "tags"),
    [
        pytest.param("a" * 400, f"{'a' * 65}b", "", [], id="prefilter-miss"),
        pytest.param(f"{'a' * 200}{'a' * 65}ba", f"{'a' * 65}ba", "", ["div"], id="kmp-late-match"),
        pytest.param(f"{'a' * 200}c{'a' * 199}", f"{'a' * 65}ba", "", [], id="kmp-miss"),
        pytest.param(f"{'a' * 200}{'a' * 65}ba", f"{'A' * 65}BA", " i", ["div"], id="kmp-folded-match"),
        pytest.param(f"{'a' * 65}ba", f"{'a' * 65}ba", "", ["div"], id="short-value-match"),
        pytest.param(f"{'a' * 66}c", f"{'a' * 65}ba", "", [], id="short-value-miss"),
        pytest.param("a" * 65, f"{'a' * 65}ba", "", [], id="needle-longer-than-value"),
        pytest.param(f"{'a' * 65}ba{'z' * 300}", f"{'a' * 65}ba", "", ["div"], id="large-exact-match"),
        pytest.param(
            "x" * 100 + _NON_OVERLAPPING_NEEDLE,
            _NON_OVERLAPPING_NEEDLE,
            "",
            ["div"],
            id="no-overlap",
        ),
    ],
)
def test_long_substring(value: str, needle: str, flag: str, tags: list[str]) -> None:
    assert _sel(f'<div data-value="{value}"></div>', f'[data-value*="{needle}"{flag}]') == tags


def test_long_substring_missing_attribute() -> None:
    needle: Final[str] = f"{'a' * 65}ba"
    assert _sel(f'<div data-value="{needle}"></div><p></p>', f'[data-value*="{needle}"]') == ["div"]
    assert _sel("<div data-value></div>", f'[data-value*="{needle}"]') == []
    assert _sel("<div></div>", f'[missing*="{needle}"]') == []


def test_long_substring_default_case_folding() -> None:
    value: Final[str] = f"{'a' * 65}ba"
    needle: Final[str] = f"{'A' * 65}BA"
    assert _sel(f'<input type="{value}">', f'[type*="{needle}"]') == ["input"]
    assert _sel(f'<svg><g type="{value}"></g></svg>', f'[type*="{needle}"]') == []


@pytest.mark.parametrize(
    ("selector", "tags"),
    [
        # CSS Syntax §4.3.2: a comment is valid anywhere whitespace is (issue #352)
        pytest.param("section /* the link */ a", ["a"], id="comment-as-descendant-ws"),
        pytest.param("p.lead /* c */ a", ["a"], id="comment-around-child-context"),
        pytest.param("section /* a*b keeps scanning */ a", ["a"], id="comment-with-inner-asterisk"),
        pytest.param("section a /* trailing", ["a"], id="unterminated-comment-runs-to-end"),
        pytest.param('[href /* c */ = "/x"]', ["a"], id="comment-inside-attribute"),
        # CSS Syntax §4.3.5 string escapes in an attribute value (issue #352)
        pytest.param('[href="/\\\nx"]', ["a"], id="attr-value-line-continuation"),
        pytest.param(r'[href="\2f x"]', ["a"], id="attr-value-hex-escape"),
    ],
)
def test_comments_and_string_escapes(selector: str, tags: list[str]) -> None:
    assert _sel(_DOC, selector) == tags


@pytest.mark.parametrize(
    ("html", "selector", "tags"),
    [
        pytest.param("<div></div>text<p>x</p>", "div + p", ["p"], id="adjacent-skips-text-node"),
        # the nearest <div> ancestor has no matching <i>, but a higher one does
        pytest.param(
            "<div class=x><i><div class=y><b>hit</b></div></i></div>", ".x i b", ["b"], id="descendant-backtracks-hit"
        ),
        pytest.param(
            "<div class=x><i><div class=y><b>hit</b></div></i></div>", ".y i b", [], id="descendant-backtracks-miss"
        ),
        # span's preceding p siblings: pick one whose own preceding sibling is an h1
        pytest.param(
            "<h1>a</h1><p class=x>b</p><h1>c</h1><p>d</p><span>e</span>",
            "p ~ span",
            ["span"],
            id="general-sibling-backtracks",
        ),
        # the near <p> fails its left context (an <a> sits before it); the scan
        # continues to the far <p>, whose preceding element is the <i>
        pytest.param(
            "<i></i><p>1</p><a></a><p>2</p><span>x</span>",
            "i + p ~ span",
            ["span"],
            id="general-sibling-backtracks-left-context",
        ),
        # span's previous element p matches, but p's previous element is x, not i
        pytest.param("<x></x><p>p</p><span>s</span>", "i + p + span", [], id="adjacent-chain-misses"),
        pytest.param("<p class=x>p</p><a>a</a>", ".x + a", ["a"], id="adjacent-non-type-target"),
        pytest.param("<a>a</a>", ".x + a", [], id="adjacent-non-type-target-no-prev"),
        pytest.param("<p class=y>p</p><a>a</a>", ".x + a", [], id="adjacent-non-type-target-miss"),
        pytest.param(
            "<b>b</b><p class=x>p</p><a>a</a>",
            "i + p.x + a",
            [],
            id="adjacent-non-type-target-recursive-miss",
        ),
        pytest.param("<p class=x>p</p><i>i</i><a>a</a>", ".x ~ a", ["a"], id="general-sibling-non-type-target"),
        pytest.param("<p class=y>p</p><i>i</i><a>a</a>", ".x ~ a", [], id="general-sibling-non-type-target-miss"),
        pytest.param("<b>b</b><p class=x>p</p><a>a</a>", "i + .x ~ a", [], id="general-sibling-recursive-miss"),
        pytest.param(
            "<section><p class=x><a>a</a></p></section>",
            "div > p.x > a",
            [],
            id="child-non-type-target-recursive-miss",
        ),
        pytest.param("<section><div class=x><b>b</b></div></section>", "i .x b", [], id="descendant-recursive-miss"),
        pytest.param("<input disabled>", "[disabled]", ["input"], id="valueless-exists"),
        pytest.param("<input disabled>", '[disabled=""]', ["input"], id="valueless-empty-equals"),
        pytest.param("<input disabled>", "[disabled=x]", [], id="valueless-value-mismatch"),
        pytest.param("<div id>", "#x", [], id="valueless-id-matches-nothing"),
        pytest.param("<div class>", ".x", [], id="valueless-class-matches-nothing"),
        pytest.param("<DIV></DIV>", "DIV", ["div"], id="type-folds-case"),
        pytest.param('<div class="a_b">', ".a_b", ["div"], id="class-underscore"),
        pytest.param('<div class="café">', ".café", ["div"], id="class-non-ascii"),
        pytest.param("<café>x", "café", ["café"], id="type-non-ascii"),
        # a token followed by whitespace running to the end of the value still matches
        pytest.param('<div class="a ">', ".a", ["div"], id="trailing-whitespace-class-hit"),
        pytest.param('<div data-x="a ">', '[data-x~="a"]', ["div"], id="trailing-whitespace-attr-hit"),
        # a trailing whitespace run is consumed without yielding an empty token, so
        # the scan reaches the end with no match, exercising the loop-exit branches
        pytest.param('<div class="a ">', ".zzz", [], id="trailing-whitespace-class-miss"),
        pytest.param('<div data-x="a ">', '[data-x~="zzz"]', [], id="trailing-whitespace-attr-miss"),
        # CSS identifier escapes (Syntax 4.3.7): a backslash escapes the literal
        # next character, and \HHHHHH (with one optional trailing space) a code point
        pytest.param('<div class="foo:bar">', r".foo\:bar", ["div"], id="class-escaped-colon"),
        pytest.param('<div class="foo.bar">', r".foo\.bar", ["div"], id="class-escaped-dot"),
        pytest.param('<div id="a:b">', r"#a\:b", ["div"], id="id-escaped-colon"),
        pytest.param('<div id="a b">', r"#a\ b", ["div"], id="id-escaped-space"),
        pytest.param('<div class="©">', r".\A9 ", ["div"], id="class-hex-escape-trailing-space"),
        pytest.param('<div class="©">', r".\0000A9", ["div"], id="class-hex-escape-six-digits"),
        pytest.param("<div></div>", r"\64 iv", ["div"], id="type-hex-escape"),
        pytest.param('<div data-x="a:b">', r"[data\-x=a\:b]", ["div"], id="attr-name-and-value-escapes"),
        # a null, surrogate, or out-of-range hex escape folds to U+FFFD
        pytest.param('<div class="�">', r".\0", ["div"], id="class-null-hex-escape-is-replacement"),
        pytest.param('<div class="�">', r".\D800", ["div"], id="class-surrogate-hex-is-replacement"),
        pytest.param("<div class='\ue000'>", r".\E000", ["div"], id="class-just-above-surrogate-is-kept"),
        pytest.param('<div class="\U0010ffff">', r".\10FFFF", ["div"], id="class-max-code-point-hex-escape"),
        pytest.param('<div class="�">', r".\110000", ["div"], id="class-out-of-range-hex-is-replacement"),
        # a hex escape ends at end of input, at a non-hex char, or at one trailing space
        pytest.param('<div class="©">', r".\A9", ["div"], id="class-hex-escape-at-eof"),
        pytest.param('<div class="Az">', r".\41z", ["div"], id="class-hex-escape-stops-at-non-hex"),
        # a trailing backslash escapes U+FFFD
        pytest.param('<div class="x�">', ".x\\", ["div"], id="class-trailing-backslash-is-replacement"),
        # a quoted attribute-value string decodes the same escapes as an identifier
        # (Syntax 4.3.5): \HH hex escapes, a null/out-of-range escape folding to U+FFFD,
        # and a backslash escaping a literal (here the closing quote, which does not end it)
        pytest.param('<a id="a:b"></a>', r'[id="a\:b"]', ["a"], id="string-escaped-literal"),
        pytest.param('<a id="©"></a>', r'[id="\A9 "]', ["a"], id="string-hex-escape"),
        pytest.param('<a id="�pre"></a>', r'[id="\0 pre"]', ["a"], id="string-null-hex-is-replacement"),
        pytest.param('<a id="�pre"></a>', '[id="\x00pre"]', ["a"], id="string-raw-null-is-replacement"),
        pytest.param("""<a id='say "hi"'></a>""", r'[id="say \"hi\""]', ["a"], id="string-escaped-quote-kept"),
        # a backslash before a newline is a string line continuation and is dropped
        # (a newline is LF, CR, FF, or a CR LF pair; each collapses to nothing here)
        pytest.param('<a id="pre"></a>', '[id="pr\\\ne"]', ["a"], id="string-line-continuation-lf"),
        pytest.param('<a id="pre"></a>', "[id='pr\\\re']", ["a"], id="string-line-continuation-cr"),
        pytest.param('<a id="pre"></a>', "[id='pr\\\r\ne']", ["a"], id="string-line-continuation-crlf"),
        pytest.param('<a id="pre"></a>', "[id='pr\\\x0ce']", ["a"], id="string-line-continuation-ff"),
        # the WHATWG "case-sensitivity of selectors" set: type/rel/... compare their
        # value ASCII case-insensitively by default on HTML elements (no flag needed)
        pytest.param('<input type="TEXT">', "input[type=text]", ["input"], id="ci-attr-set-default"),
        # an uppercase attribute name in the selector still resolves to the set
        pytest.param('<input type="x">', "[TYPE=X]", ["input"], id="ci-attr-set-uppercase-name"),
        pytest.param('<input type="TEXT">', "[type~=text]", ["input"], id="ci-attr-set-include-op"),
        pytest.param('<input type="TEXT">', "input[type=text s]", [], id="ci-attr-set-s-flag-forces-cs"),
        # the default applies only to HTML-namespace elements, not foreign ones
        pytest.param('<svg><rect type="FOO"></rect></svg>', "[type=foo]", [], id="ci-attr-set-not-foreign"),
        # an attribute outside the set keeps the default case-sensitive comparison
        pytest.param('<div data-x="ABC"></div>', "[data-x=abc]", [], id="non-ci-attr-stays-cs"),
        # sel_attr_default_ci rejects a non-ASCII name, an over-long name, and names
        # that fall before/after the set without matching it
        pytest.param("<div></div>", "[café=x]", [], id="ci-attr-set-non-ascii-name"),
        pytest.param("<div></div>", "[abcdefghijklmnopq=x]", [], id="ci-attr-set-overlong-name"),
        pytest.param("<div></div>", "[aaa=x]", [], id="ci-attr-set-before-set"),
        pytest.param("<div></div>", "[zzz=x]", [], id="ci-attr-set-after-set"),
    ],
)
def test_select_over_custom_html(html: str, selector: str, tags: list[str]) -> None:
    assert _sel(html, selector) == tags


# Selectors-4 §6.1/§6.2: class and ID selectors match ASCII case-insensitively in a
# quirks-mode document (no doctype) and case-sensitively otherwise. The body is the
# same markup under both modes; only the leading doctype flips the document mode.
@pytest.mark.parametrize(
    ("selector", "quirks_tags", "standards_tags"),
    [
        pytest.param(".foo", ["div"], [], id="class-lowercase-selector"),
        pytest.param(".FOO", ["div"], ["div"], id="class-exact-case-selector"),
        pytest.param(".FoO", ["div"], [], id="class-mixed-case-selector"),
        pytest.param("#bar", ["div"], [], id="id-lowercase-selector"),
        pytest.param("#BAR", ["div"], ["div"], id="id-exact-case-selector"),
        pytest.param("#BaR", ["div"], [], id="id-mixed-case-selector"),
        # the quirks fold reaches selectors nested in :is()/:where()/:has()
        pytest.param(":is(.foo)", ["div"], [], id="class-in-is"),
        pytest.param("div:has(> .qux)", ["div"], [], id="class-in-has"),
    ],
)
def test_class_id_case_folds_only_in_quirks(selector: str, quirks_tags: list[str], standards_tags: list[str]) -> None:
    body = '<div class="FOO BAZ" id="BAR"><span class="QUX">x</span></div>'
    assert _sel(body, selector) == quirks_tags
    assert _sel(f"<!doctype html>{body}", selector) == standards_tags


# a five-item list, a mixed-type container, and custom-element siblings so the
# of-type pseudo-classes exercise both the builtin-atom and custom-name paths
_PSEUDO: Final[str] = (
    "<main>"
    "<ul><li>1</li><li>2</li><li>3</li><li>4</li><li>5</li></ul>"
    "<section><h2>t</h2><p>a</p><span>b</span><p></p><!--c--></section>"
    "<nav><x-a>1</x-a><x-b>2</x-b><x-a>3</x-a></nav>"
    "<header><b>x</b><svg></svg></header>"
    "<aside><!--z--></aside>"  # only a comment, so still :empty
    "</main>"
)


# cases whose subjects share a tag are keyed on text, which encodes the position;
# cases that identify elements by kind are keyed on tag in the by-tag test below
@pytest.mark.parametrize(
    ("selector", "texts"),
    [
        pytest.param("li:first-child", ["1"], id="first-child"),
        pytest.param("li:last-child", ["5"], id="last-child"),
        pytest.param("li:nth-child(1)", ["1"], id="nth-child-literal"),
        pytest.param("li:nth-child(2n)", ["2", "4"], id="nth-child-even-coeff"),
        pytest.param("li:nth-child(2n+1)", ["1", "3", "5"], id="nth-child-odd-coeff"),
        pytest.param("li:nth-child(even)", ["2", "4"], id="nth-child-even-keyword"),
        # pseudo-class names and An+B keywords are ASCII case-insensitive
        pytest.param("li:NTH-CHILD(EVEN)", ["2", "4"], id="nth-child-uppercase"),
        pytest.param("li:nth-child(odd)", ["1", "3", "5"], id="nth-child-odd-keyword"),
        pytest.param("li:nth-child(-n+2)", ["1", "2"], id="nth-child-negative-a"),
        pytest.param("li:nth-child(n)", ["1", "2", "3", "4", "5"], id="nth-child-bare-n"),
        pytest.param("li:nth-child( 2n + 1 )", ["1", "3", "5"], id="nth-child-whitespace"),
        pytest.param("li:nth-child(0)", [], id="nth-child-zero-matches-none"),
        pytest.param("li:nth-child(0n-1)", [], id="nth-child-zero-step-negative-offset"),
        pytest.param("li:nth-child(2n-1)", ["1", "3", "5"], id="nth-child-minus-b"),
        pytest.param("li:nth-last-child(1)", ["5"], id="nth-last-child"),
        pytest.param("li:nth-last-child(2)", ["4"], id="nth-last-child-second-from-end"),
        pytest.param("li:nth-of-type(odd)", ["1", "3", "5"], id="adjacent-nth-of-type"),
        pytest.param("li:nth-last-of-type(2)", ["4"], id="adjacent-nth-last-of-type"),
        pytest.param("li:nth-last-child(2 of li)", ["4"], id="adjacent-nth-last-filtered"),
        # of-type with a builtin atom: two <p> siblings around a <span>
        pytest.param("p:first-of-type", ["a"], id="first-of-type"),
        pytest.param("p:last-of-type", [""], id="last-of-type"),
        pytest.param("p:nth-of-type(2)", [""], id="nth-of-type"),
        pytest.param("p:nth-last-of-type(1)", [""], id="nth-last-of-type"),
        # of-type with custom elements: distinct names must not be conflated
        pytest.param("x-a:first-of-type", ["1"], id="custom-first-of-type"),
        pytest.param("x-a:nth-of-type(2)", ["3"], id="custom-nth-of-type"),
        pytest.param("x-b:only-of-type", ["2"], id="custom-only-of-type"),
    ],
)
def test_structural_pseudo_by_text(selector: str, texts: list[str]) -> None:
    assert [element.text for element in parse(_PSEUDO).select(selector)] == texts


@pytest.mark.parametrize(
    ("selector", "texts"),
    [
        # An+B counts only the inclusive siblings matching S (here .x items 1, 3, 5)
        pytest.param("li:nth-child(1 of .x)", ["1"], id="nth-of-first"),
        pytest.param("li:nth-child(2n of .x)", ["3"], id="nth-of-even"),
        pytest.param("li:nth-child(odd of .x)", ["1", "5"], id="nth-of-odd"),
        pytest.param("li:nth-child(2 of .x)", ["3"], id="nth-of-second"),
        pytest.param("li:nth-child(-n+2 of .x)", ["1", "3"], id="nth-of-negative-a"),
        # the of-list filters from the end for :nth-last-child()
        pytest.param("li:nth-last-child(1 of .x)", ["5"], id="nth-last-of-first"),
        pytest.param("li:nth-last-child(2 of .x)", ["3"], id="nth-last-of-second"),
        # S may be a type selector or a compound, and folds 'of' case
        pytest.param("li:nth-child(2 of li)", ["2"], id="nth-of-type-selector"),
        pytest.param("li:nth-child(1 of li.x)", ["1"], id="nth-of-compound"),
        pytest.param("li:NTH-CHILD(1 OF .x)", ["1"], id="nth-of-uppercase"),
        # an element that does not match S is never selected
        pytest.param("li:nth-child(1 of .missing)", [], id="nth-of-no-match"),
    ],
)
def test_nth_child_of_selector(selector: str, texts: list[str]) -> None:
    # a list whose items alternate a class, so An+B applies to the .x-matching subset
    nth_of: str = "<ul><li class=x>1</li><li>2</li><li class=x>3</li><li>4</li><li class=x>5</li></ul>"
    assert [element.text for element in parse(nth_of).select(selector)] == texts


def test_nth_child_of_skips_non_element_siblings() -> None:
    # a comment between two .x items must not count toward the of-list index
    doc = "<ul><li class=x>1</li><!--c--><li class=x>2</li></ul>"
    assert [element.text for element in parse(doc).select("li:nth-child(2 of .x)")] == ["2"]


@pytest.mark.parametrize(
    ("selector", "tags"),
    [
        pytest.param(":root", ["html"], id="root-is-html"),
        # a non-functional pseudo-class followed by a combinator (not '(')
        pytest.param(":root > head", ["head"], id="root-then-combinator"),
        pytest.param(":empty", ["head", "p", "svg", "aside"], id="empty-element-or-comment-only"),
        pytest.param("span:only-of-type", ["span"], id="only-of-type-hit"),
        pytest.param("p:only-of-type", [], id="only-of-type-miss"),
        pytest.param("x-a:only-of-type", [], id="custom-only-of-type-miss"),
        # an html <b> beside an <svg> sibling stays distinct by namespace, so the
        # <b> is still its parent's only element of that type
        pytest.param("b:only-of-type", ["b"], id="only-of-type-distinct-namespace"),
        pytest.param("main:only-child", ["main"], id="only-child-hit"),
        pytest.param("h2:only-child", [], id="only-child-miss"),
        pytest.param("aside:only-child", [], id="only-child-multiple-siblings"),
    ],
)
def test_structural_pseudo_by_tag(selector: str, tags: list[str]) -> None:
    assert [element.tag for element in parse(_PSEUDO).select(selector)] == tags


# Selectors-4 §13.2 changed :empty from Level 3: an element holding only document
# white space still matches, while any non-whitespace text or element child does not.
@pytest.mark.parametrize(
    ("html", "tags"),
    [
        pytest.param("<p></p>", ["p"], id="no-children"),
        pytest.param("<p> </p>", ["p"], id="single-space"),
        pytest.param("<p>\t\n\f </p>", ["p"], id="mixed-ascii-whitespace"),
        pytest.param("<p><!--c--></p>", ["p"], id="comment-only"),
        pytest.param("<p> <!--c--> </p>", ["p"], id="whitespace-around-comment"),
        pytest.param("<p>x</p>", [], id="text"),
        pytest.param("<p> x </p>", [], id="whitespace-around-text"),
        pytest.param("<p>\xa0</p>", [], id="non-breaking-space-is-not-whitespace"),
        pytest.param("<p><span></span></p>", [], id="element-child"),
        pytest.param("<p> <span></span> </p>", [], id="element-child-among-whitespace"),
    ],
)
def test_empty_ignores_document_whitespace(html: str, tags: list[str]) -> None:
    assert _sel(html, "p:empty") == tags


def test_universal_under_a_root() -> None:
    assert (section := parse(_DOC).select_one("section")) is not None
    assert len(section.select("*")) == 8  # h2, p, a, p, ul, li, li, my-widget


def test_select_is_scoped_to_descendants() -> None:
    assert (section := parse(_DOC).select_one("section")) is not None
    assert section.select("section") == []  # the receiver itself is not a descendant


def test_select_one() -> None:
    assert (match := parse(_DOC).select_one("p.lead")) is not None
    assert match.text.startswith("one")
    assert parse(_DOC).select_one("table") is None


@pytest.mark.parametrize(
    ("selector", "tags"),
    [
        # a namespace prefix is ignored in a namespaceless HTML document
        pytest.param("*|a", ["a"], id="any-ns-type"),
        pytest.param("|a", ["a"], id="no-ns-type"),
        pytest.param("ns|a", ["a"], id="named-ns-type"),
        pytest.param("*|*", ["html", "head", "body", "root", "a", "b"], id="any-ns-universal"),
        pytest.param("|*", ["html", "head", "body", "root", "a", "b"], id="no-ns-universal"),
        pytest.param("ns|*", ["html", "head", "body", "root", "a", "b"], id="named-ns-universal"),
    ],
)
def test_namespace_prefixed_type_selectors(selector: str, tags: list[str]) -> None:
    assert _sel("<root><a>1</a><b>2</b></root>", selector) == tags


def test_universal_followed_by_simple_is_not_a_namespace_prefix() -> None:
    # a '*' not followed by '|' is the plain universal selector, then the next simple
    assert _sel("<root><a class=x>1</a><b>2</b></root>", "*.x") == ["a"]


def test_namespace_prefixed_local_part_decodes_escapes() -> None:
    # the local part after a namespace prefix is a full identifier, so it decodes escapes
    assert _sel("<root><a>1</a></root>", "*|\\61") == ["a"]


@pytest.mark.parametrize(
    ("selector", "tags"),
    [
        # a namespace prefix on an attribute selector is accepted and matches on the
        # local attribute name, like a prefixed type selector (issue #378)
        pytest.param("[ns|k]", ["a"], id="named-ns-attr"),
        pytest.param("[*|k]", ["a"], id="any-ns-attr"),
        pytest.param("[|k]", ["a"], id="no-ns-attr"),
        pytest.param('[ns|k="v"]', ["a"], id="named-ns-attr-equals"),
        pytest.param("[ns|missing]", [], id="named-ns-attr-absent"),
        # a bare '|' before an operator is still the dash-match, not a namespace prefix
        pytest.param('[k|="v"]', ["a"], id="dash-match-not-namespace"),
    ],
)
def test_namespace_prefixed_attribute_selectors(selector: str, tags: list[str]) -> None:
    assert _sel('<root><a k="v">1</a></root>', selector) == tags


@pytest.mark.parametrize(
    "selector",
    [
        # Selectors-4 §4.1: the type/universal selector must be first in a compound
        pytest.param("[href]p", id="type-after-attribute"),
        pytest.param("p.x*", id="universal-after-subclass"),
        pytest.param("*div", id="type-after-universal"),
        # a lone '-' is not an <ident-token>, so not a valid type selector (issue #375)
        pytest.param("-", id="bare-hyphen"),
        pytest.param("-1", id="hyphen-then-digit"),
    ],
)
def test_malformed_compound_is_rejected(selector: str) -> None:
    with pytest.raises(ValueError, match="selector"):
        parse("<p href=x>hi</p>").select(selector)


def test_type_first_in_compound_still_parses() -> None:
    # the type selector leading its compound is the valid form
    assert _sel("<p href=x>hi</p>", "p[href]") == ["p"]
    # a leading '--custom' type selector is a valid identifier
    assert _sel("<p>x</p>", "--custom, p") == ["p"]


@pytest.mark.parametrize(
    "selector",
    [
        # a '-' begins an identifier when a name-start code point, another '-', or an
        # escape follows it, so these are valid type selectors (that match nothing) (#375)
        pytest.param("-x", id="hyphen-letter"),
        pytest.param("--x", id="double-hyphen"),
        pytest.param(r"-\41", id="hyphen-escape"),
        pytest.param("-_x", id="hyphen-underscore"),
        pytest.param("-Àx", id="hyphen-non-ascii"),
    ],
)
def test_leading_hyphen_identifier_is_valid(selector: str) -> None:
    assert parse("<p>x</p>").select(selector) == []


@pytest.mark.parametrize(
    "selector",
    [
        # the compound/complex/list buffers grow, so a selector is bounded only by its
        # own length, not a fixed cap at the 33rd simple/compound or 65th arm (issue #432)
        pytest.param(f"p{'.x' * 40}", id="forty-simples-in-a-compound"),
        pytest.param(" > ".join(["div"] * 39 + ["p"]), id="forty-child-compounds"),
        pytest.param(",".join(["p"] * 70), id="seventy-list-arms"),
    ],
)
def test_large_selectors_grow_past_the_old_caps(selector: str) -> None:
    html = f"{'<div class=x>' * 39}<p class=x>hi</p>{'</div>' * 39}"
    assert len(parse(html).select(selector)) == 1


@pytest.mark.parametrize(
    ("prefix", "suffix"),
    [
        # both nesting recursions -- the functional-pseudo list and the nth-child 'of S'
        # clause -- must raise past the depth cap, not overflow the C stack (issue #421)
        pytest.param(":not(", ")", id="functional-list"),
        pytest.param(":nth-child(1 of ", ")", id="nth-child-of-clause"),
    ],
)
def test_deeply_nested_functional_pseudo_raises_instead_of_crashing(prefix: str, suffix: str) -> None:
    depth = 20000
    with pytest.raises(ValueError, match="nested too deeply"):
        parse("<a></a>").select(f"{prefix * depth}a{suffix * depth}")


def test_invalid_selector_error_names_the_position_and_reason() -> None:
    # the message carries the offending selector, the reason, and the position (issue #434)
    with pytest.raises(ValueError, match=r'invalid CSS selector ":nth-child\(foo\)": expected An\+B at position 11'):
        parse("<p>x</p>").select(":nth-child(foo)")


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda node: node.select("a["), id="select"),
        pytest.param(lambda node: node.select_one("a["), id="select_one"),
        pytest.param(lambda node: node.matches("a["), id="matches"),
        pytest.param(lambda node: node.closest("a["), id="closest"),
    ],
)
def test_native_selector_parse_raises_the_unified_error(call: Callable[[Element], object]) -> None:
    node = parse("<div><p>x</p></div>").select_one("p")
    assert node is not None
    with pytest.raises(SelectorSyntaxError):
        call(node)


@pytest.mark.parametrize(
    ("selector", "tags"),
    [
        # :is() and :where() match any nested alternative; :where() differs only in specificity
        pytest.param(":is(h2, ul)", ["h2", "ul"], id="is-list"),
        pytest.param(":IS(h2, ul)", ["h2", "ul"], id="is-uppercase-name"),  # pseudo-class names fold case
        pytest.param(":where(li)", ["li", "li"], id="where"),
        pytest.param("section :is(p, a)", ["p", "a", "p"], id="is-after-descendant"),
        pytest.param(":is(.lead) a", ["a"], id="is-class-then-descendant"),
        pytest.param("section:is(#s, .none)", ["section"], id="is-compound-subject"),
        pytest.param(":is(:where(li.sel))", ["li"], id="nested-is-where"),
        pytest.param(":is(em, strong)", [], id="is-no-match"),
        # :has() leading combinators: descendant, child, next-sibling, subsequent-sibling
        pytest.param("section:has(a)", ["section"], id="has-descendant"),
        pytest.param("section:has(> h2)", ["section"], id="has-child"),
        pytest.param("section:has(> a)", [], id="has-child-no-match"),
        pytest.param("h2:has(+ p)", ["h2"], id="has-next-sibling"),
        pytest.param("h2:has(~ ul)", ["h2"], id="has-subsequent-sibling"),
        pytest.param("li:has(~ li)", ["li"], id="has-subsequent-sibling-li"),
        # :has() multi-compound relative selectors exercise the interior combinators
        pytest.param("section:has(p a)", ["section"], id="has-descendant-chain"),
        # a leftmost compound that is a non-:scope pseudo-class (not the anchor itself)
        pytest.param("section:has(:is(p) a)", ["section"], id="has-pseudo-interior-compound"),
        pytest.param("section:has(p > a)", ["section"], id="has-child-chain"),
        pytest.param("section:has(h2 + p)", ["section"], id="has-next-sibling-chain"),
        pytest.param("section:has(h2 ~ ul)", ["section"], id="has-subsequent-chain"),
        # a leading sibling combinator reaches the anchor's following siblings and subtrees
        pytest.param("section:has(+ aside)", ["section"], id="has-next-sibling-element"),
        pytest.param("section:has(~ aside span)", ["section"], id="has-sibling-subtree"),
        # a following sibling matches the subject tag but is not adjacent, so the '+'
        # chain back to the anchor fails while the sibling walk keeps scanning
        pytest.param("h2:has(+ ul)", [], id="has-next-sibling-not-adjacent"),
        pytest.param("aside:has(p)", [], id="has-no-match"),
        pytest.param("aside:has(+ x)", [], id="has-no-following-sibling"),
        # no-match cases where the subject is found but its combinator chain does not
        # reach the anchor, exercising every relative-combinator dead end
        pytest.param("section:has(~ li)", [], id="has-tilde-subject-is-descendant"),
        pytest.param("section:has(span)", [], id="has-descendant-in-sibling-subtree"),
        pytest.param("section:has(li ~ h2)", [], id="has-tilde-chain-no-match"),
        pytest.param("section:has(ul a)", [], id="has-descendant-chain-no-match"),
        # an interior compound that matches only an ancestor of the anchor (main is
        # above section) is not within the anchor's subtree, so :has() does not match
        pytest.param("section:has(main p)", [], id="has-interior-compound-above-anchor"),
        # :not() keeps an element when it matches none of its (non-forgiving) arms
        pytest.param("p:not(.lead)", ["p"], id="not-simple"),
        pytest.param("li:not(.sel)", ["li"], id="not-class-miss"),
        pytest.param("p:not(.lead, .none)", ["p"], id="not-list"),
        pytest.param("p:not(.missing)", ["p", "p"], id="not-no-arm-matches"),
        pytest.param("p:not(:has(a))", ["p"], id="not-with-has"),
        pytest.param("section > :not(h2)", ["p", "p", "ul"], id="not-child-subject"),
        pytest.param(":not(html, head, body, section, ul, aside, main *)", ["main"], id="not-complex-arm"),
        pytest.param("li:not(.sel):not(.none)", ["li"], id="not-chained"),
        pytest.param(":is(li):not(.sel)", ["li"], id="not-after-is"),
        pytest.param("section:not(*)", [], id="not-universal-excludes-all"),
        # :is()/:where() are forgiving: an arm that fails to parse is dropped and the
        # rest stay usable, so a bad arm never invalidates the whole selector
        pytest.param(":is(:bogus, h2)", ["h2"], id="is-drops-bad-arm"),
        pytest.param(":where(::bogus, li)", ["li", "li"], id="where-drops-pseudo-element-arm"),
        pytest.param(":is(:bogus)", [], id="is-all-arms-bad-matches-nothing"),
        pytest.param(":where(:bogus)", [], id="where-bad-matches-nothing"),
        pytest.param(":is()", [], id="is-empty-matches-nothing"),
        pytest.param(":is(h2, )", ["h2"], id="is-trailing-comma-drops-empty-arm"),
        pytest.param(":is(.)", [], id="is-invalid-inner-dropped"),
        pytest.param(":is(:bogus, ul) li", ["li", "li"], id="is-forgiving-then-descendant"),
        # a bad arm carrying a string or balanced brackets recovers to the real comma
        pytest.param(':is([x="a, b"]:bogus, h2)', ["h2"], id="is-recover-past-string"),
        pytest.param(":is(:x(a, b), h2)", ["h2"], id="is-recover-past-parens"),
        # recovery skips delimiters inside strings and balanced brackets/parens
        pytest.param(':is(@"a, b", h2)', ["h2"], id="is-recover-comma-in-string"),
        pytest.param(":is(@'a, b', h2)", ["h2"], id="is-recover-comma-in-single-quoted"),
        pytest.param(":is(@[a, b], h2)", ["h2"], id="is-recover-comma-in-brackets"),
        pytest.param(":is(@(a, b), h2)", ["h2"], id="is-recover-comma-in-parens"),
        pytest.param(":is(@], h2)", ["h2"], id="is-recover-unbalanced-bracket"),
        pytest.param(r':is(@"a\"b", h2)', ["h2"], id="is-recover-escaped-quote"),
    ],
)
def test_functional_pseudo_classes(selector: str, tags: list[str]) -> None:
    assert (
        _sel(
            "<main>"
            '<section id="s">'
            "<h2>T</h2>"
            '<p class="lead">one <a href="/x">link</a></p>'
            "<p>two</p>"
            '<ul><li>a</li><li class="sel">b</li></ul>'
            "</section>"
            '<aside id="a"><span>side</span></aside>'
            "</main>",
            selector,
        )
        == tags
    )


def test_has_skips_non_element_following_sibling() -> None:
    # a comment between the anchor and a following sibling must not break :has()
    doc = parse("<main><section></section><!--c--><aside><b>x</b></aside></main>")
    assert [element.tag for element in doc.select("section:has(~ aside b)")] == ["section"]


# depth 30 crosses the engage threshold; depth 200 fills enough deep slots to grow and
# rehash the memo hash twice and to make node-pointer hash collisions statistically
# certain, so the linear-probe branch is exercised regardless of allocation layout. Both
# depths must return exactly what the direct walk would.
@pytest.mark.parametrize(
    "depth", [pytest.param(30, id="depth-30-engages-memo"), pytest.param(200, id="depth-200-regrows")]
)
@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        # every div's subtree holds the leaf <a>: a match at each of the `depth` anchors,
        # nested anchors reusing the memoized deeper results
        pytest.param("div:has(a)", "all", id="descendant-all-match"),
        # a functional-pseudo argument with no :scope stays on the memo path
        pytest.param("div:has(:is(a))", "all", id="is-argument-uses-memo"),
        # a subject the tree never holds: every anchor's subtree walk memoizes a miss
        pytest.param("div:has(b)", "none", id="descendant-no-match"),
        # a child-combinator argument keeps the direct walk (count stays linear already);
        # every div but the innermost has a child div
        pytest.param("div:has(> div)", "all-but-last", id="child-keeps-direct-walk"),
        # a :scope in the argument binds to the anchor, so the memo (anchor-independent)
        # is skipped and the direct walk runs even on a deep tree
        pytest.param("div:has(:scope)", "none", id="scope-argument-skips-memo"),
        pytest.param("div:has(:is(:scope))", "none", id="nested-scope-skips-memo"),
        pytest.param("div:has(> :is(:scope ~ a))", "none", id="nested-sibling-scope"),
        pytest.param("div:has(> :is(:is(:scope > div)))", "all-but-last", id="nested-child-scope"),
        pytest.param("div:has(a:scope)", "none", id="typed-scope-skips-memo"),
    ],
)
def test_has_memo_deep_chain(depth: int, selector: str, expected: str) -> None:
    counts = {"all": depth, "none": 0, "all-but-last": depth - 1}
    assert len(parse(_nested_divs(depth)).select(selector)) == counts[expected]


def _nested_divs(depth: int, leaf: str = "<a>x</a>") -> str:
    # a straight chain of `depth` <div>s wrapping leaf: the shape whose per-anchor :has()
    # subtree re-walk is O(depth^2) without the memo. At depth >= 24 (the memo's engage
    # threshold) select() builds the subtree memo, so this drives every memo branch.
    return f"<body>{'<div>' * depth}{leaf}{'</div>' * depth}</body>"


def test_has_memo_walks_next_sibling_after_leaf() -> None:
    assert len(parse(_nested_divs(30, "<i></i><!-- gap --><a>x</a>")).select("div:has(a)")) == 30


def test_has_memo_deep_sibling_chains() -> None:
    # two sibling deep chains: the first populates the memo, so the second's anchors
    # probe a non-empty table for keys it does not hold (the get-miss + linear-probe
    # path) before filling in their own subtree results. Every div still matches.
    chain = f"{'<div>' * 40}<a>x</a>{'</div>' * 40}"
    doc = parse(f"<body>{chain}{chain}</body>")
    assert len(doc.select("div:has(a)")) == 80


def test_has_nested_scope_analysis_scales_linearly(work_steps: WorkSteps) -> None:
    document = parse("<p><a></a></p>")
    work_steps.assert_linear(lambda size: partial(document.select, f":scope :has(> :is({'a ' * size}))"), (20, 80))


# a hash that ignores the key chains one node's memo entries into a single probe run, so a selector list with many
# :has() arguments grows quadratically; one argument per select() keeps each memo at one key and the walk linear
def test_has_memo_many_arguments_scale_linearly(work_steps: WorkSteps) -> None:
    selectors = [*(f"div:has(x{index})" for index in range(500)), "div:has(a)"]
    combined = ",".join(selectors)
    depth = 36
    doc = parse(_nested_divs(depth))
    work_steps.assert_within(
        lambda: doc.select(combined), lambda: [doc.select(selector) for selector in selectors], factor=30
    )
    assert len(doc.select(combined)) == depth


# a deep tree so the memo is live, carrying elements every relative-selector shape needs:
# a <p><a> at the chain's foot and a <p> sibling of the outermost div. On this tree the
# memo-path gate still routes each :has() form to the right evaluator.
_DEEP_RICH: Final[str] = f"<body>{'<div>' * 40}<p><a>x</a></p>{'</div>' * 40}<p>s</p></body>"


@pytest.mark.parametrize(
    ("selector", "count"),
    [
        # a multi-compound argument is not the single-compound memo shape, so the direct
        # walk runs even on a deep tree
        pytest.param("div:has(p a)", 40, id="multi-compound-argument"),
        # leading sibling combinators reach the outermost div's following <p> sibling only
        pytest.param("div:has(+ p)", 1, id="next-sibling-lead"),
        pytest.param("div:has(~ p)", 1, id="subsequent-sibling-lead"),
        # a structural pseudo argument (no nested list) still takes the memo path
        pytest.param("div:has(:first-child)", 40, id="structural-pseudo-argument"),
        # two :has() arguments share one memo keyed by the relative selector, so their
        # entries coexist and cross-key probes resolve to the right result
        pytest.param("div:has(a):has(:is(a))", 40, id="two-arguments-share-memo"),
    ],
)
def test_has_memo_deep_relative_shapes(selector: str, count: int) -> None:
    assert len(parse(_DEEP_RICH).select(selector)) == count


def test_has_memo_deep_select_one_returns_outermost() -> None:
    # select_one walks in document order, so the outermost div (the first anchor) wins
    found = parse(_nested_divs(40)).select_one("div:has(a)")
    assert found is not None
    parent = found.parent
    assert isinstance(parent, Element)
    assert parent.tag == "body"


def test_has_memo_deep_remove_and_prune() -> None:
    # remove() and prune() drive the memo through their own snapshot walks
    removed = parse(_nested_divs(40))
    removed.remove("div:has(a)")
    assert removed.select("div") == []
    kept = parse(_nested_divs(40))
    kept.prune("div:has(a)")
    assert len(kept.select("div")) == 40


def _deep_xml(depth: int) -> Document:
    return parse_xml(f"{'<group>' * depth}<item/>{'</group>' * depth}")


# each element's attribute value sits next to it in the tree's arena, so the value's length sets how far apart the
# elements lie in memory; a memo hashed by address put every element of a chain this far apart in one probe run
def _deep_xml_spaced(depth: int) -> Document:
    start: Final[str] = f'<group pad="{"x" * 262}">'
    return parse_xml(f"{start * depth}<item/>{'</group>' * depth}")


# every node takes the next creation sequence, so comments steer which sequences the nested elements get; these are
# the ones whose product with the node maps' Fibonacci multiplier lands in its lowest eighth, which gives the
# elements' memo entries home slots in one run of the table at every size
def _deep_xml_sequence_clustered(depth: int) -> Document:
    parts: Final[list[str]] = []
    sequence = 0
    while len(parts) - parts.count("<!---->") < depth:
        sequence += 1
        parts.append("<group>" if sequence * 0x61C88647 % 2**32 < 2**29 else "<!---->")
    return parse_xml(f"{''.join(parts)}<item/>{'</group>' * depth}")


def _deep_appended(depth: int) -> Element:
    root: Final[Element] = Element("root")
    innermost = root
    for _ in range(depth):
        child = Element("group")
        innermost.append(child)
        innermost = child
    innermost.append(Element("item"))
    return root


def _deep_xml_in_parsed_html(depth: int) -> Document:
    document: Final[Document] = parse("<p>shallow</p>")
    body: Final[Element | None] = document.find("body")
    root: Final[Element | None] = _deep_xml(depth).root
    assert body is not None
    assert root is not None
    body.append(root)
    return document


def _deep_xml_imported_into_parsed_html(depth: int) -> Element:
    body: Final[Element | None] = parse("<p>shallow</p>").find("body")
    root: Final[Element | None] = parse_xml(f"<root>{'<group>' * depth}<item/>{'</group>' * depth}</root>").root
    assert body is not None
    assert root is not None
    with pytest.raises(TypeError):
        body.extend([root, 0])  # ty: ignore[invalid-argument-type]  # the bad item fails the call after the import
    assert root.parent is None
    return root


# A descendant :has() miss visits each anchor's subtree, which without the memo sums to quadratic steps on a
# chain. The memo answers every element in amortized constant time, so the counted steps grow linearly with depth.
_NESTED_DEPTH: Final[int] = 4_000


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(_deep_xml, id="parse-xml"),
        pytest.param(_deep_xml_spaced, id="parse-xml-spaced-in-memory"),
        pytest.param(_deep_xml_sequence_clustered, id="parse-xml-clustered-in-sequence"),
        pytest.param(_deep_appended, id="mutation-api"),
        pytest.param(_deep_xml_in_parsed_html, id="appended-to-parsed-html"),
        pytest.param(_deep_xml_imported_into_parsed_html, id="imported-into-parsed-html"),
    ],
)
def test_has_memo_deep_tree_not_from_html_parser(
    build: Callable[[int], Document | Element], work_steps: WorkSteps
) -> None:
    tree: Final[Document | Element] = build(_NESTED_DEPTH)
    assert len(tree.select("group:has(item)")) == _NESTED_DEPTH
    assert len(tree.select("group:has(> item)")) == 1
    assert tree.select("group:has(entry)") == []
    work_steps.assert_linear(lambda size: partial(build(size).select, "group:has(entry)"), (1000, _NESTED_DEPTH))


def test_has_memo_deepening_mutation_after_query(work_steps: WorkSteps) -> None:
    assert len(_chain_grown_after_query(_NESTED_DEPTH).select("group:has(item)")) == _NESTED_DEPTH
    work_steps.assert_linear(
        lambda size: partial(_chain_grown_after_query(size).select, "group:has(entry)"), (1000, _NESTED_DEPTH)
    )


def _chain_grown_after_query(depth: int) -> Element:
    root: Final[Element] = Element("root")
    assert root.select("group:has(item)") == []
    innermost = root
    for _ in range(depth):
        child: Final[Element] = Element("group")
        innermost.append(child)
        innermost = child
    innermost.append(Element("item"))
    return root


def test_has_memo_deep_chain_linkified(work_steps: WorkSteps) -> None:
    document: Final[Document] = _deep_chain_linkified(_NESTED_DEPTH)
    assert len(document.select("span:has(a)")) == _NESTED_DEPTH
    assert document.select("span:has(entry)") == []
    work_steps.assert_linear(
        lambda size: partial(_deep_chain_linkified(size).select, "span:has(entry)"), (1000, _NESTED_DEPTH)
    )


def _deep_chain_linkified(depth: int) -> Document:
    document: Final[Document] = parse("<p>shallow</p>")
    innermost = document.find("body")
    assert innermost is not None
    for _ in range(depth):
        child = Element("span")
        innermost.append(child)
        innermost = child
    innermost.append(Text("see https://example.com"))
    linkify_node(innermost)
    return document


@pytest.mark.parametrize(
    "query",
    [
        pytest.param(lambda card: card.select("section:has(img)"), id="select"),
        pytest.param(lambda card: card.select_one("section:has(img)"), id="select-one"),
        pytest.param(lambda card: card.remove("section:has(img)"), id="remove"),
    ],
)
def test_scoped_has_after_each_mutation_scales_linearly(
    query: Callable[[Element], object], work_steps: WorkSteps
) -> None:
    def loop(size: int) -> Callable[[], None]:
        markup: Final[str] = "<div class=card><section><p>x</p><img></section></div>" * size
        cards: Final[list[Element]] = parse(f"<body>{markup}</body>").select(".card")

        def run() -> None:
            for card in cards:
                card.append(Element("span"))
                query(card)

        return run

    work_steps.assert_linear(loop, (1000, 4000))


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param("", id="empty"),
        pytest.param("  ", id="whitespace"),
        # functional pseudo-classes (the structural pseudo cases are grouped below)
        pytest.param(":unknown(p)", id="unsupported-pseudo"),
        pytest.param(":is", id="is-without-args"),
        pytest.param(":is(", id="is-unterminated"),
        pytest.param(":is(p", id="is-unterminated-after-arg"),
        # a forgiving list still needs its ')': an arm that runs to the end (here with
        # an unterminated string, or a trailing backslash) leaves the '(' unclosed
        pytest.param(':is(@"x', id="is-forgiving-unterminated-string"),
        pytest.param(':is(@"x\\', id="is-forgiving-trailing-backslash"),
        pytest.param(":is.x", id="pseudo-name-then-non-paren"),
        pytest.param(":ix(p)", id="pseudo-name-char-mismatch"),
        pytest.param(":1s(p)", id="pseudo-name-with-digit"),  # a below-'A' byte in the case fold
        pytest.param(":is(p):has(", id="pseudo-then-failing-pseudo"),
        pytest.param(":has(>)", id="has-dangling-combinator"),
        # :not() takes a non-forgiving selector list, so any bad arm invalidates it
        pytest.param(":not", id="not-without-args"),
        pytest.param(":not(", id="not-unterminated"),
        pytest.param(":not()", id="not-empty-args"),
        pytest.param(":not(.)", id="not-invalid-inner"),
        pytest.param(":not(:bogus)", id="not-unknown-nested-pseudo"),
        pytest.param(":not(p,)", id="not-trailing-comma"),
        # a namespace prefix must be followed by a type or the universal selector
        pytest.param("*|", id="star-prefix-at-eof"),
        pytest.param("|", id="bare-pipe"),
        pytest.param("*|[a]", id="prefix-then-attribute"),
        pytest.param(".", id="bare-dot"),
        pytest.param("#", id="bare-hash"),
        pytest.param("p..", id="double-dot"),
        pytest.param("p >", id="dangling-combinator"),
        pytest.param("p,", id="trailing-comma"),
        pytest.param("[", id="open-bracket"),
        pytest.param("[a", id="unterminated-attr"),
        # a namespace prefix on an attribute must still be followed by a local name
        pytest.param("[*x]", id="attr-star-not-pipe"),
        pytest.param("[*", id="attr-star-at-eof"),
        pytest.param("[ns|", id="attr-namespace-pipe-at-eof"),
        pytest.param("[|", id="attr-bare-pipe-at-eof"),
        pytest.param("[*|", id="attr-star-pipe-at-eof"),
        pytest.param("[a=]", id="missing-value"),
        pytest.param('[a="x]', id="unterminated-string"),
        pytest.param("[a!=b]", id="bad-operator"),
        pytest.param("[a~b]", id="tilde-without-equals"),
        pytest.param("[a~", id="operator-at-eof"),
        pytest.param("[a=", id="value-then-eof"),
        pytest.param("[a=b", id="value-at-eof"),
        pytest.param("[a=b c]", id="junk-after-value"),
        pytest.param("p!", id="trailing-junk"),
        pytest.param("p !", id="whitespace-then-junk"),
        # a backslash before any CSS newline (LF, CR, FF) does not start an escape,
        # so the dangling backslash leaves an empty identifier
        pytest.param(".a\\\nb", id="escape-before-lf"),
        pytest.param(".a\\\rb", id="escape-before-cr"),
        pytest.param(".a\\\x0cb", id="escape-before-ff"),
        # pseudo-classes: a bare or unknown one, a pseudo-element, a functional
        # pseudo missing its argument list, and malformed An+B
        pytest.param(":", id="bare-colon"),
        pytest.param("::before", id="pseudo-element"),
        pytest.param(":unknown", id="unknown-pseudo"),
        pytest.param(":root(x)", id="non-functional-with-args"),
        pytest.param(":nth-child", id="functional-without-args"),
        pytest.param(":nth-child()", id="empty-anb"),
        pytest.param(":nth-child(2n+)", id="anb-sign-without-digits"),
        pytest.param(":nth-child(+)", id="anb-bare-sign"),
        pytest.param(":nth-child(2n+1", id="anb-unclosed"),
        pytest.param(":nth-child(", id="anb-eof-after-paren"),
        pytest.param(":nth-child(2n", id="anb-eof-after-n"),
        pytest.param(":nth-child.x", id="functional-without-paren"),
        pytest.param(":nth-child(2n x)", id="anb-trailing-junk"),
        pytest.param(":nth-child(2n*)", id="anb-non-ident-junk"),
        # the Level-4 'of S' clause: a non-'of' keyword, an empty or unterminated S,
        # a missing An+B, or 'of' on a pseudo-class that does not take it
        pytest.param(":nth-child(2n ofx)", id="nth-of-not-of-keyword"),
        pytest.param(":nth-child(2n of )", id="nth-of-empty-selector"),
        pytest.param(":nth-child(2n of .x", id="nth-of-unterminated"),
        pytest.param(":nth-child(of .x)", id="nth-of-without-anb"),
        pytest.param(":nth-of-type(2n of .x)", id="nth-of-type-rejects-of"),
        pytest.param(":nth-last-of-type(1 of p)", id="nth-last-of-type-rejects-of"),
        # a comment separates tokens but is not itself a combinator, so an adjacent
        # comment with no surrounding whitespace leaves the compounds unjoined (#352)
        pytest.param("h2/* c */p", id="comment-without-combinator-whitespace"),
        # a lone '/' is not a comment: at end of input, or before a non-'*' character
        pytest.param("h2 /", id="slash-at-end-of-input"),
        pytest.param("h2 /x", id="slash-not-opening-a-comment"),
    ],
)
def test_invalid_selectors_raise(selector: str) -> None:
    with pytest.raises(ValueError, match="selector"):
        parse(_DOC).select(selector)


def test_select_one_rejects_invalid_selector() -> None:
    with pytest.raises(ValueError, match="selector"):
        parse(_DOC).select_one("[")


@pytest.mark.parametrize("method", [pytest.param("select", id="select"), pytest.param("select_one", id="select_one")])
def test_rejects_non_str(method: str) -> None:
    with pytest.raises(TypeError):
        getattr(parse(_DOC), method)(123)


# Element.css_path(): the unique CSS selector locating a node from the root. It
# anchors at the nearest document-unique, safely serializable id and otherwise
# descends with child combinators, adding :nth-of-type() only among same-type siblings.
@pytest.mark.parametrize(
    ("html", "selector", "index", "expected"),
    [
        pytest.param("<html><body><p>x</p></body></html>", "html", 0, "html", id="root-is-its-tag"),
        pytest.param("<html><body><p>x</p></body></html>", "p", 0, "html > body > p", id="child-combinators"),
        pytest.param(
            "<body><div>a</div><div>b</div><div>c</div></body>",
            "div",
            2,
            "html > body > div:nth-of-type(3)",
            id="nth-of-type-among-same-type",
        ),
        # distinct-type siblings need no index on either one
        pytest.param("<body><h1>t</h1><p>x</p></body>", "h1", 0, "html > body > h1", id="distinct-type-heading"),
        pytest.param("<body><h1>t</h1><p>x</p></body>", "p", 0, "html > body > p", id="distinct-type-paragraph"),
        pytest.param('<body><div id="main"><p>x</p></div></body>', "#main", 0, "#main", id="unique-id-anchors"),
        pytest.param(
            '<body><section id="main"><div><p>x</p></div></section></body>',
            "p",
            0,
            "#main > div > p",
            id="ancestor-id-shortens",
        ),
        pytest.param(
            '<body><div id="outer"><span id="inner"><b>x</b></span></div></body>',
            "b",
            0,
            "#inner > b",
            id="nearest-unique-id-wins",
        ),
        pytest.param(
            '<body><div id="dup">a</div><div id="dup"><p>x</p></div></body>',
            "p",
            0,
            "html > body > div:nth-of-type(2) > p",
            id="duplicate-id-is-not-an-anchor",
        ),
        pytest.param('<body><div id="a b"><p>x</p></div></body>', "p", 0, "#a\\ b > p", id="escaped-id-space"),
        pytest.param('<body><div id="a.b"><p>x</p></div></body>', "p", 0, r"#a\.b > p", id="escaped-id-dot"),
        pytest.param('<body><div id="a:b"><p>x</p></div></body>', "p", 0, r"#a\:b > p", id="escaped-id-colon"),
        pytest.param('<body><div id="1"><p>x</p></div></body>', "p", 0, r"#\31  > p", id="escaped-id-digit"),
        pytest.param('<body><div id="-1"><p>x</p></div></body>', "p", 0, r"#-\31  > p", id="escaped-id-dash-digit"),
        pytest.param('<body><div id="-."><p>x</p></div></body>', "p", 0, r"#-\. > p", id="escaped-id-dash-dot"),
        pytest.param('<body><div id="-"><p>x</p></div></body>', "p", 0, r"#\- > p", id="escaped-id-lone-dash"),
        pytest.param('<body><div id="-x"><p>x</p></div></body>', "p", 0, "#-x > p", id="id-dash-letter"),
        pytest.param('<body><div id="😀"><p>x</p></div></body>', "p", 0, "#😀 > p", id="id-astral"),
        pytest.param('<body><div id="a\x01b"><p>x</p></div></body>', "p", 0, r"#a\1 b > p", id="escaped-id-control"),
        pytest.param('<body><div id=""><p>x</p></div></body>', "p", 0, "html > body > div > p", id="unsafe-id-empty"),
        pytest.param("<body><div id><p>x</p></div></body>", "p", 0, "html > body > div > p", id="valueless-id"),
        pytest.param(
            '<body><span id></span><div id="main"><p>x</p></div></body>',
            "p",
            0,
            "#main > p",
            id="valueless-id-on-other-element-is-skipped",
        ),
        pytest.param(
            '<!doctype html><body><div id="main"><p>x</p></div></body>',
            "p",
            0,
            "#main > p",
            id="anchor-id-under-no-quirks-doctype",
        ),
        pytest.param(
            '<body><div id="Main">a</div><div id="main"><p>x</p></div></body>',
            "p",
            0,
            "html > body > div:nth-of-type(2) > p",
            id="quirks-mode-case-insensitive-id-collision",
        ),
        # "a0" and "a8" hash to the same id-map bucket, so anchoring on the inner
        # one probes past the outer's slot before matching its own
        pytest.param(
            '<!doctype html><div id="a0"><div id="a8"><p>x</p></div></div>',
            "p",
            0,
            "#a8 > p",
            id="hash-colliding-ids-probe-past-collision",
        ),
        # more ids than the id map's initial capacity, so it grows before anchoring
        pytest.param(
            f"""<body>{
                "".join(f'<div id="d{number}"></div>' for number in range(6))
            }<section id="t"><p>x</p></section></body>""",
            "p",
            0,
            "#t > p",
            id="many-ids-grow-map",
        ),
        pytest.param(
            "<body><my-widget>a</my-widget><my-widget>b</my-widget></body>",
            "my-widget",
            1,
            "html > body > my-widget:nth-of-type(2)",
            id="unknown-tag-uses-its-name",
        ),
        pytest.param(
            f"<ul>{''.join(f'<li>{number}</li>' for number in range(12))}</ul>",
            "li",
            11,
            "html > body > ul > li:nth-of-type(12)",
            id="multi-digit-index",
        ),
        pytest.param(
            f"<body>{'<div>' * 40}x{'</div>' * 40}</body>",
            "div",
            39,
            f"html > body > {' > '.join(['div'] * 40)}",
            id="deeply-nested-path-grows-buffer",
        ),
    ],
)
def test_css_path(html: str, selector: str, index: int, expected: str) -> None:
    assert parse(html).select(selector)[index].css_path() == expected


@pytest.mark.parametrize(
    ("name", "escaped"),
    [
        pytest.param("a.b", r"a\.b", id="class-delimiter"),
        pytest.param("a#b", r"a\#b", id="id-delimiter"),
        pytest.param("a:b", r"a\:b", id="pseudo-delimiter"),
        pytest.param("a[b]", r"a\[b\]", id="attribute-delimiters"),
        pytest.param("a+b", r"a\+b", id="sibling-combinator"),
        pytest.param("a,b", r"a\,b", id="selector-separator"),
        pytest.param("a\\b", r"a\\b", id="backslash"),
        pytest.param("a\x01b", r"a\1 b", id="control-character"),
        pytest.param("a\x7fb", r"a\7f b", id="delete-character"),
    ],
)
def test_css_path_escapes_html_tag_name(name: str, escaped: str) -> None:
    document = parse(f"<!doctype html><{name}>x</{name}>")
    element = document.select("body > *")[0]
    path = element.css_path()
    assert (path, document.select(path)) == (f"html > body > {escaped}", [element])


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param('<r xmlns:p="urn:p"><p:b/></r>', r"r > p\:b", id="qualified-name"),
        pytest.param("<r><a.b/></r>", r"r > a\.b", id="dotted-name"),
        pytest.param('<r xmlns:p="urn:p"><p:b/><p:b/></r>', r"r > p\:b:nth-of-type(2)", id="qualified-siblings"),
    ],
)
def test_css_path_escapes_xml_tag_name(source: str, expected: str) -> None:
    document = parse_xml(source)
    element = document.select("*")[-1]
    path = element.css_path()
    assert (path, document.select(path)) == (expected, [element])


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("1x", r"\31 x", id="leading-digit"),
        pytest.param("-1x", r"-\31 x", id="digit-after-dash"),
        pytest.param("-", r"\-", id="lone-dash"),
        pytest.param("a1.b", r"a1\.b", id="digit-after-letter-in-escaped-tag"),
        pytest.param("a.b1", r"a\.b1", id="digit-after-escape"),
        pytest.param("-.", r"-\.", id="dash-punctuation"),
        pytest.param("-x", "-x", id="dash-letter"),
        pytest.param("a1", "a1", id="digit-after-letter"),
        pytest.param("ab1", "ab1", id="digit-after-two-letters"),
    ],
)
def test_css_path_escapes_constructed_tag_name(name: str, expected: str) -> None:
    assert Element(name).css_path() == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("plain-tag", "plain-tag", id="plain"),
        pytest.param("a.b", r"a\.b", id="escaped"),
    ],
)
def test_css_path_reuses_tag_name_safety(name: str, expected: str) -> None:
    element = Element(name)
    assert (element.css_path(), element.css_path()) == (expected, expected)


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        pytest.param("a.b", "plain-tag", "plain-tag", id="escaped-to-plain"),
        pytest.param("plain-tag", "a.b", r"a\.b", id="plain-to-escaped"),
    ],
)
def test_css_path_reflects_renamed_tag(before: str, after: str, expected: str) -> None:
    element = Element(before)
    element.css_path()
    element.tag = after
    assert element.css_path() == expected


@pytest.mark.parametrize(
    "value",
    [pytest.param("a\x00b", id="null"), pytest.param("a\ud800b", id="surrogate")],
)
def test_css_path_does_not_anchor_unrepresentable_id(value: str) -> None:
    element = parse("<p>x</p>").select("p")[0]
    element.attrs["id"] = value
    assert element.css_path() == "html > body > p"


def test_css_path_of_detached_element_is_its_tag() -> None:
    assert Element("div").css_path() == "div"


def test_css_path_constructed_empty_string_id_is_not_an_anchor() -> None:
    container = Element("div", {"id": ""})
    paragraph = Element("p")
    container.append(paragraph)
    assert paragraph.css_path() == "div > p"


def test_css_path_detached_subtree_id_is_not_an_anchor() -> None:
    container = Element("div", {"id": "main"})
    paragraph = Element("p")
    container.append(paragraph)
    assert paragraph.css_path() == "div > p"


# css_path() round-trips: re-selecting the path returns exactly the node it came from.
_CSS_PATH_DOC: Final[str] = (
    "<!doctype html><html><head><title>t</title></head><body>"
    "<header><h1>Title</h1></header>"
    '<main id="content">'
    "<article><p>one</p><p>two</p><p>three</p></article>"
    '<article class="aside"><p>alpha</p><ul><li>a</li><li>b</li><li>c</li></ul></article>'
    "</main>"
    '<footer><a href="/x">x</a><a href="/y">y</a></footer>'
    "</body></html>"
)


_CSS_PATH_DOCUMENT: Final[Document] = parse(_CSS_PATH_DOC)


def _every_element(document: Document) -> list[Element]:
    root = document.root
    assert root is not None
    return [root, *(node for node in root.descendants if isinstance(node, Element))]


@pytest.mark.parametrize("element", _every_element(_CSS_PATH_DOCUMENT), ids=lambda element: element.css_path())
def test_css_path_reselects_only_this_element(element: Element) -> None:
    assert _CSS_PATH_DOCUMENT.select(element.css_path()) == [element]


_MATCHES_DOC: Final[str] = (
    '<section id="s" class="box">'
    '<article class="post"><h2>T</h2><p class="lead">one <a href="/x">link</a></p></article>'
    "</section>"
)


@pytest.fixture
def link() -> Element:
    element = parse(_MATCHES_DOC).select_one("a")
    assert element is not None
    return element


def test_matches_self(link: Element) -> None:
    assert link.matches("a")
    assert link.matches('[href="/x"]')
    assert not link.matches("p")


def test_matches_considers_ancestors_and_siblings(link: Element) -> None:
    assert link.matches("section a")  # a section ancestor exists
    assert link.matches("article p > a")  # the full chain holds
    assert not link.matches("h2 a")  # no h2 ancestor


def test_matches_non_element_is_false() -> None:
    document = parse(_MATCHES_DOC)
    assert not document.matches("section")  # the Document node is not an element
    heading = document.select_one("h2")
    assert heading is not None
    assert not heading.children[0].matches("h2")  # a Text node never matches


def test_matches_child_combinator_on_standalone_element() -> None:
    assert not Element("a").matches("div > a")


def test_closest_returns_self_when_it_matches() -> None:
    article = parse(_MATCHES_DOC).select_one("article")
    assert article is not None
    closest = article.closest(".post")
    assert closest is not None
    assert closest.tag == "article"


def test_closest_walks_up_to_an_ancestor(link: Element) -> None:
    section = link.closest("section")
    assert section is not None
    assert section.tag == "section"
    article = link.closest(".post")
    assert article is not None
    assert article.tag == "article"


def test_closest_returns_none_when_nothing_matches(link: Element) -> None:
    assert link.closest("table") is None


def test_closest_from_a_text_node() -> None:
    paragraph = parse(_MATCHES_DOC).select_one("p.lead")
    assert paragraph is not None
    nearest = paragraph.children[0].closest("p")  # a Text node's nearest matching ancestor
    assert nearest is not None
    assert nearest.tag == "p"


@pytest.mark.parametrize("method", [pytest.param("matches", id="matches"), pytest.param("closest", id="closest")])
def test_matches_rejects_non_str(link: Element, method: str) -> None:
    with pytest.raises(TypeError):
        getattr(link, method)(123)


@pytest.mark.parametrize("method", [pytest.param("matches", id="matches"), pytest.param("closest", id="closest")])
def test_rejects_invalid_selector(link: Element, method: str) -> None:
    with pytest.raises(ValueError, match="selector"):
        getattr(link, method)("[")


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param('[id="unterminated]', id="plain"),
        # a string ending in a lone backslash (the escape yields U+FFFD) is still unterminated
        pytest.param('[id="x\\', id="trailing-backslash"),
        # a backslash before a bare CR at end of input is a line continuation with nothing after it
        pytest.param('[id="x\\\r', id="trailing-cr-continuation"),
    ],
)
def test_rejects_unterminated_attribute_string(link: Element, selector: str) -> None:
    with pytest.raises(ValueError, match="selector"):
        link.matches(selector)


@pytest.fixture
def doc() -> Document:
    return parse(
        "<body>"
        "<p class=lead id=1>first</p>"
        "<div><p class=lead id=2>nested</p><span data-x=y>s</span></div>"
        "<p id=3>third</p>"
        "</body>"
    )


@pytest.mark.parametrize(
    ("tag", "attrs", "first_id"),
    [
        pytest.param("p", {}, "1", id="first-in-document-order"),
        pytest.param("span", {}, None, id="descends-into-subtrees"),
        pytest.param("p", {"id": "3"}, "3", id="by-attribute"),
    ],
)
def test_find(doc: Document, tag: str, attrs: dict[str, str], first_id: str | None) -> None:
    match = doc.find(tag, attrs=attrs)
    assert match is not None
    assert match.attrs.get("id") == first_id


def test_find_no_match_is_none(doc: Document) -> None:
    assert doc.find("table", attrs={}) is None


@pytest.mark.parametrize(
    ("tag", "attrs", "ids"),
    [
        pytest.param("p", {}, ["1", "2", "3"], id="tag-only"),
        pytest.param(None, {"class": "lead"}, ["1", "2"], id="attr-only"),
        pytest.param("p", {"class": "lead"}, ["1", "2"], id="tag-and-attr"),
        pytest.param("p", {"id": "2", "class": "lead"}, ["2"], id="two-attrs"),
        pytest.param("p", {"class": "missing"}, [], id="attr-value-mismatch"),
        pytest.param("p", {"role": "x"}, [], id="attr-name-absent"),
    ],
)
def test_find_all(doc: Document, tag: str | None, attrs: dict[str, str], ids: list[str]) -> None:
    assert [match.attrs.get("id") for match in doc.find_all(tag, attrs=attrs)] == ids


def test_find_all_returns_a_list(doc: Document) -> None:
    matches = doc.find_all("p")
    assert isinstance(matches, list)
    assert matches[0].attrs["id"] == "1"


def test_none_tag_matches_any_element() -> None:
    everything = parse("<a><b><c>").find_all(None)
    assert [element.tag for element in everything] == ["html", "head", "body", "a", "b", "c"]


def test_no_argument_matches_the_first_element(doc: Document) -> None:
    match = doc.find()
    assert match is not None
    assert match.tag == "html"


class _Finder(Protocol):
    def __call__(self, *args: int | str) -> Element | list[Element] | None: ...


@pytest.mark.parametrize("query", ["find", "find_all"])
@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda fn: fn(5), id="non-str-tag"),
        pytest.param(lambda fn: fn("a", "b"), id="extra-positional"),
    ],
)
def test_query_argument_errors(
    doc: Document, query: str, call: Callable[[_Finder], Element | list[Element] | None]
) -> None:
    with pytest.raises(TypeError):
        call(getattr(doc, query))


# every element carries an id so a match set is unambiguous regardless of the
# html/head/body wrappers the parser inserts
_FORM: Final[str] = (
    "<form>"
    "<input id=i-checkbox type=checkbox checked>"
    "<input id=i-radio type=radio checked>"
    "<input id=i-text-checked checked>"  # checked attr but text type: not :checked
    "<input id=i-plain>"
    "<input id=i-disabled disabled>"
    "<input id=i-required required>"
    "<input id=i-readonly readonly>"
    "<input id=i-submit type=submit>"
    "<input id=i-tel type=tel>"
    "<input id=i-color type=color>"
    "<button id=b-plain>x</button>"
    "<button id=b-disabled disabled>y</button>"
    "<button id=b-submit type=submit>s</button>"
    "<select id=sel><option id=o-sel selected>a</option><option id=o-dis disabled>b</option></select>"
    "<textarea id=ta></textarea>"
    "<textarea id=ta-ro readonly></textarea>"
    "<fieldset id=fs disabled><legend><input id=i-legend></legend><input id=i-in-fs></fieldset>"
    "<optgroup id=og disabled><option id=o-in-og>c</option></optgroup>"
    "</form>"
    "<p id=p-edit contenteditable>e</p>"
    "<p id=p-plain>p</p>"
    "<div id=d-noedit contenteditable=false>x</div>"
)


@pytest.mark.parametrize(
    ("selector", "ids"),
    [
        pytest.param(":checked", ["i-checkbox", "i-radio", "o-sel"], id="checked"),
        pytest.param(
            ":disabled",
            ["b-disabled", "fs", "i-disabled", "i-in-fs", "o-dis", "o-in-og", "og"],
            id="disabled",
        ),
        pytest.param(
            ":enabled",
            [
                "b-plain",
                "b-submit",
                "i-checkbox",
                "i-color",
                "i-legend",
                "i-plain",
                "i-radio",
                "i-readonly",
                "i-required",
                "i-submit",
                "i-tel",
                "i-text-checked",
                "o-sel",
                "sel",
                "ta",
                "ta-ro",
            ],
            id="enabled",
        ),
        pytest.param(":required", ["i-required"], id="required"),
        pytest.param(
            ":optional",
            [
                "i-checkbox",
                "i-color",
                "i-disabled",
                "i-in-fs",
                "i-legend",
                "i-plain",
                "i-radio",
                "i-readonly",
                "i-submit",
                "i-tel",
                "i-text-checked",
                "sel",
                "ta",
                "ta-ro",
            ],
            id="optional",
        ),
        pytest.param(
            ":read-write",
            ["i-legend", "i-plain", "i-required", "i-tel", "i-text-checked", "p-edit", "ta"],
            id="read-write",
        ),
        pytest.param(":default", ["i-checkbox", "i-radio", "i-submit", "o-sel"], id="default"),
    ],
)
def test_form_pseudo_ids(selector: str, ids: list[str]) -> None:
    assert _ids(_FORM, selector) == ids


def _ids(html: str, selector: str) -> list[str]:
    matched = [e.attrs.get("id") for e in parse(html).select(selector)]
    return sorted(value for value in matched if isinstance(value, str))


def test_read_only_is_the_complement_of_read_write() -> None:
    read_write = set(_ids(_FORM, ":read-write"))
    every = set(_ids(_FORM, "*"))
    assert set(_ids(_FORM, ":read-only")) == every - read_write


@pytest.mark.parametrize(
    "input_type",
    [
        pytest.param(t, id=t)
        for t in ("text", "search", "url", "tel", "email", "password", "number", "date", "month", "week", "time")
    ],
)
def test_mutable_input_types_are_read_write(input_type: str) -> None:
    assert _ids(f"<input id=x type={input_type}>", ":read-write") == ["x"]


@pytest.mark.parametrize(
    "input_type",
    [pytest.param(t, id=t) for t in ("checkbox", "radio", "submit", "button", "range", "color", "file", "hidden")],
)
def test_non_mutable_input_types_are_read_only(input_type: str) -> None:
    assert _ids(f"<input id=x type={input_type}>", ":read-write") == []
    assert _ids(f"<input id=x type={input_type}>", ":read-only") == ["x"]


@pytest.mark.parametrize(
    ("html", "selector", "ids"),
    [
        # :default submit button picks the first submit control of the form
        pytest.param(
            "<form><input id=a><input id=b type=submit><button id=c>x</button></form>",
            ":default",
            ["b"],
            id="default-first-submit-input",
        ),
        pytest.param(
            "<form><button id=a>x</button><input id=b type=submit></form>",
            ":default",
            ["a"],
            id="default-first-submit-is-typeless-button",
        ),
        pytest.param("<input id=a type=submit>", ":default", [], id="default-submit-without-form"),
        # contenteditable is editable only with no/empty/true value, and is not inherited
        pytest.param("<div id=a contenteditable=true><span id=b>x</span></div>", ":read-write", ["a"], id="ce-true"),
        pytest.param("<div id=a contenteditable=false>x</div>", ":read-write", [], id="ce-false"),
        # an option inside a non-disabled optgroup stays enabled
        pytest.param("<optgroup><option id=a>x</option></optgroup>", ":enabled", ["a"], id="option-enabled"),
    ],
)
def test_ui_pseudo_cases(html: str, selector: str, ids: list[str]) -> None:
    assert _ids(html, selector) == ids


@pytest.mark.parametrize(
    ("html", "selector", "ids"),
    [
        pytest.param('<span id=a lang="en">x</span>', ":lang(en)", ["a"], id="exact"),
        pytest.param('<span id=a lang="en-US">x</span>', ":lang(en)", ["a"], id="prefix-on-hyphen"),
        pytest.param('<span id=a lang="EN-GB">x</span>', ":lang(en)", ["a"], id="case-insensitive"),
        pytest.param('<div lang="fr"><span id=a>x</span></div>', ":lang(fr)", ["a"], id="inherited"),
        pytest.param('<span id=a lang="de">x</span>', ":lang(en, de)", ["a"], id="comma-list"),
        pytest.param("<span id=a lang='en'>x</span>", ":lang('en')", ["a"], id="quoted-range"),
        pytest.param('<span id=a lang="en">x</span>', ":lang(en-US)", [], id="range-more-specific-than-tag"),
        pytest.param('<span id=a lang="english">x</span>', ":lang(en)", [], id="no-hyphen-boundary"),
        pytest.param("<span id=a>x</span>", ":lang(en)", [], id="no-lang-attribute"),
        pytest.param('<span id=a lang="">x</span>', ":lang(en)", [], id="empty-lang-attribute"),
        pytest.param('<div lang="en"><span id=a lang="">x</span></div>', ":lang(en)", [], id="empty-lang-is-unknown"),
        pytest.param('<div lang="en"><span id=a lang>x</span></div>', ":lang(en)", [], id="valueless-lang-is-unknown"),
        # Selectors 4 §11.1: a quoted empty range matches only an element whose language is not tagged
        pytest.param('<span id=a>x</span><p id=b lang="en">y</p>', ":lang('')", ["a"], id="empty-range-untagged"),
        pytest.param(
            '<div lang="en"><span id=a lang="">x</span></div>', ':lang("")', ["a"], id="empty-range-empty-lang"
        ),
        pytest.param(
            '<span id=a>x</span><p id=b lang="en">y</p>', ":lang(en, '')", ["a", "b"], id="empty-range-in-list"
        ),
        pytest.param('<span id=a lang="">x</span>', ":lang('*')", [], id="wildcard-needs-a-tagged-language"),
        pytest.param("<span id=a>x</span>", ":lang(ab, '\")", [], id="mismatched-quotes-are-no-empty-range"),
        pytest.param("<span id=a>x</span>", ":lang(,)", [], id="unquoted-empty-ranges-match-nothing"),
        # RFC 4647 §3.3.2 extended filtering: a non-matching, non-singleton subtag is
        # skipped, so a range's subtags need only appear in the tag in order
        pytest.param('<span id=a lang="en-Latn-GB">x</span>', ":lang(en-GB)", ["a"], id="extended-skip-script"),
        pytest.param('<span id=a lang="en-a-bbb">x</span>', ":lang(en-bbb)", [], id="extended-singleton-blocks"),
        # a '*' wildcard subtag: leading '*' matches any determined language, and an
        # interior/quoted or escaped '*' passes through per Selectors-4 §14
        pytest.param('<span id=a lang="de-DE">x</span>', ":lang('*')", ["a"], id="wildcard-any-language"),
        pytest.param("<span id=a>x</span>", ":lang('*')", [], id="wildcard-needs-a-language"),
        pytest.param('<span id=a lang="en-US">x</span>', ":lang('*-US')", ["a"], id="wildcard-primary-region"),
        pytest.param('<span id=a lang="en-GB">x</span>', ":lang('*-US')", [], id="wildcard-primary-region-miss"),
        pytest.param('<span id=a lang="de-DE">x</span>', r":lang(\*-DE)", ["a"], id="wildcard-escaped-asterisk"),
        pytest.param('<span id=a lang="en-Latn-US">x</span>', ":lang('*-US')", ["a"], id="wildcard-skips-script"),
        # an interior '*' subtag passes through; a non-wildcard single-char subtag matches literally
        pytest.param('<span id=a lang="de-Latn-DE">x</span>', ":lang('de-*-DE')", ["a"], id="wildcard-interior"),
        pytest.param('<span id=a lang="en-a-bbb">x</span>', ":lang('en-a')", ["a"], id="single-char-subtag"),
    ],
)
def test_lang_pseudo(html: str, selector: str, ids: list[str]) -> None:
    assert _ids(html, selector) == ids


# HTML "the lang and xml:lang attributes": xml:lang in the XML namespace wins, and the
# HTML parser puts it there only on foreign elements; lang counts on HTML and SVG elements
@pytest.mark.parametrize(
    ("html", "selector", "ids"),
    [
        pytest.param('<svg xml:lang="it"><g id=a /></svg>', ":lang(it)", ["a"], id="foreign-xml-lang-inherited"),
        pytest.param('<svg xml:lang="it" lang="fr" id=a></svg>', ":lang(fr)", [], id="foreign-xml-lang-wins-over-lang"),
        pytest.param('<svg xml:lang="" lang="fr" id=a></svg>', ":lang(fr)", [], id="foreign-empty-xml-lang-is-unknown"),
        pytest.param(
            '<svg xml:lang="" lang="fr" id=a></svg>', ":lang('')", ["a"], id="foreign-empty-xml-lang-untagged"
        ),
        pytest.param('<p xml:lang="de"><b id=a>x</b></p>', ":lang(de)", [], id="html-xml-lang-in-no-namespace"),
        pytest.param('<svg lang="es"><g id=a /></svg>', ":lang(es)", ["a"], id="svg-lang"),
        pytest.param('<math lang="fr"><mi id=a>x</mi></math>', ":lang(fr)", [], id="mathml-lang-ignored"),
    ],
)
def test_lang_pseudo_xml_lang(html: str, selector: str, ids: list[str]) -> None:
    assert _ids(html, selector) == ids


@pytest.mark.parametrize(
    ("html", "selector", "ids"),
    [
        pytest.param("<p id=a dir=rtl>x</p>", ":dir(rtl)", ["a"], id="explicit-rtl"),
        pytest.param("<p id=a dir=ltr>x</p>", ":dir(ltr)", ["a"], id="explicit-ltr"),
        pytest.param("<div dir=rtl><span id=a>x</span></div>", ":dir(rtl)", ["a"], id="inherited-rtl"),
        pytest.param("<p id=a dir=auto>אב</p>", ":dir(rtl)", ["a"], id="auto-resolves-rtl"),
        pytest.param("<p id=a dir=auto>abc</p>", ":dir(ltr)", ["a"], id="auto-resolves-ltr"),
        pytest.param("<p id=a dir=auto>123</p>", ":dir(ltr)", ["a"], id="auto-neutral-defaults-ltr"),
        pytest.param("<bdi id=a>اب</bdi>", ":dir(rtl)", ["a"], id="bdi-defaults-auto-rtl"),
        pytest.param("<bdi id=a>x</bdi>", ":dir(ltr)", ["a"], id="bdi-defaults-auto-ltr"),
        pytest.param("<div dir=rtl><p id=a dir=bogus>x</p></div>", ":dir(rtl)", ["a"], id="invalid-dir-inherits"),
        pytest.param("<p id=a>x</p>", ":dir(ltr)", ["a"], id="default-ltr"),
        pytest.param("<p id=a dir=ltr>x</p>", ":dir(rtl)", [], id="ltr-not-rtl"),
        pytest.param("<p id=a dir=ltr>x</p>", ":dir(sideways)", [], id="unknown-direction-matches-nothing"),
    ],
)
def test_dir_pseudo(html: str, selector: str, ids: list[str]) -> None:
    assert _ids(html, selector) == ids


def test_dir_auto_descends_for_strong_character() -> None:
    # the first strong character sits inside a nested element's text
    assert _ids("<p id=a dir=auto><span>123 <b>א</b></span></p>", ":dir(rtl)") == ["a"]


@pytest.mark.parametrize(
    ("first_char", "direction"),
    [
        pytest.param("א", "rtl", id="hebrew"),  # main RTL block
        pytest.param("ا", "rtl", id="arabic"),  # ruff:ignore[ambiguous-unicode-character-string]  # main RTL block
        pytest.param("יִ", "rtl", id="hebrew-presentation-form"),  # presentation-form range
        pytest.param("a", "ltr", id="ascii-letter"),
        pytest.param("À", "ltr", id="latin1-letter"),  # strong L above U+00C0
        pytest.param("中", "ltr", id="cjk"),  # >U+08FF, not an RTL range
        pytest.param("Ａ", "ltr", id="fullwidth-latin"),  # ruff:ignore[ambiguous-unicode-character-string]  # >U+FEFF, not an RTL range
        pytest.param("5", "ltr", id="digit-is-neutral-defaults-ltr"),
    ],
)
def test_dir_auto_first_strong_character(first_char: str, direction: str) -> None:
    assert _ids(f"<p id=a dir=auto>{first_char}</p>", f":dir({direction})") == ["a"]


def test_dir_auto_skips_neutral_then_resolves() -> None:
    # leading neutral characters are skipped until the first strong one decides
    assert _ids("<p id=a dir=auto>12 34 א</p>", ":dir(rtl)") == ["a"]


@pytest.mark.parametrize(
    ("selector", "ids"),
    [
        pytest.param(":dir(rtl)", ["a", "c", "d", "e", "outer"], id="rtl"),
        pytest.param("[id]:dir(ltr)", ["b"], id="ltr"),
        pytest.param("[id]:has(> :dir(ltr))", ["outer"], id="inside-has"),
        pytest.param(":dir(rtl) > :dir(ltr)", ["b"], id="across-a-combinator"),
    ],
)
def test_dir_auto_answers_once_per_element(selector: str, ids: list[str]) -> None:
    # every candidate below a dir=auto element resolves through it, and a query reads that element's text once;
    # the bdi elements between them keep their own answers
    html = "<div id=outer dir=auto>א<p id=a></p><bdi id=b>x</bdi><p id=c></p><bdi id=d>א</bdi><p id=e></p></div>"
    assert _ids(html, selector) == ids


def test_dir_auto_is_read_again_by_the_next_query() -> None:
    document = parse("<div dir=auto><i>א</i><p id=a></p></div>")
    before = [element.attrs.get("id") for element in document.select("p:dir(rtl)")]
    document.remove("i")
    assert (before, document.select("p:dir(rtl)")) == (["a"], [])


def test_matches_dir_auto_answers_once_per_element() -> None:
    # one matches() call tests every child inside :has(): the paragraphs share the div's answer, the bdi keeps its
    # own, and the next call reads the text again
    outer = parse("<div dir=auto>א<p></p><bdi>x</bdi><p></p></div>").select("div")[0]
    before = (outer.matches(":has(> p:dir(rtl) + bdi:dir(ltr) + p:dir(rtl))"), outer.matches(":has(> bdi:dir(rtl))"))
    text = outer.children[0]
    assert isinstance(text, Text)
    text.data = "x"
    assert (before, outer.matches(":has(> p:dir(ltr) ~ p:dir(ltr))")) == ((True, False), True)


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("<div id=o dir=auto>א<bdi>x<p><span></span></p></bdi></div>", id="through-bdi"),
        # the span resolves through the inner element first, so the outer walk meets its answer already known
        pytest.param("<div id=o dir=auto>1<p dir=auto>2<span></span></p>א</div>", id="known-without-strong"),
    ],
)
def test_closest_dir_resolves_each_auto_ancestor(html: str) -> None:
    closest = parse(html).select("span")[0].closest(":dir(rtl)")
    assert closest is not None
    assert closest.attrs.get("id") == "o"


def test_closest_dir_reads_disabled_in_the_same_walk() -> None:
    span = parse("<fieldset disabled><div id=o dir=auto>א<input><span></span></div></fieldset>").select("span")[0]
    closest = span.closest(":dir(rtl):has(> input:disabled)")
    assert closest is not None
    assert closest.attrs.get("id") == "o"


def test_closest_dir_takes_a_known_strong_answer_for_the_outer_element() -> None:
    span = parse("<div dir=auto>1<p dir=auto>א<span></span></p>x</div>").select("span")[0]
    assert span.closest("div:dir(ltr)") is None


def test_dir_auto_reads_past_empty_nodes() -> None:
    document = parse("<div id=o dir=auto>x<p>א</p></div><p id=e dir=auto></p>")
    text = document.select("div")[0].children[0]
    assert isinstance(text, Text)
    text.data = ""
    assert [element.attrs.get("id") for element in document.select("[id]:dir(rtl)")] == ["o"]


def test_dir_auto_releases_single_match_table(retained_bytes: RetainedBytes) -> None:
    before = retained_bytes(__file__)
    assert parse(f"<body dir=auto>{'<p>1' * 6000}").select("body")[0].matches(":dir(ltr)")
    assert retained_bytes(__file__) - before < 32_768


def test_dir_auto_text_is_scanned_once_per_query(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda n: partial(parse(f"<section dir=auto>{'<i>1</i>' * n}").select, ":dir(rtl)"), (500, 2000)
    )


@pytest.mark.parametrize("innermost", [pytest.param("", id="no-strong"), pytest.param("ש", id="strong-innermost")])
def test_nested_dir_auto_text_is_scanned_once_per_query(work_steps: WorkSteps, innermost: str) -> None:
    opening: Final[str] = '<b dir="auto">2'
    work_steps.assert_linear(
        lambda n: partial(parse_xml(f"<r>{opening * n}{innermost}{'</b>' * n}</r>").select, ":dir(ltr)"), (500, 2000)
    )


@pytest.mark.parametrize(
    ("html", "direction"),
    [
        # the input-value special case is HTML-only, so a foreign (non-HTML) element with
        # dir=auto resolves from its text content like any non-input element (issue #374)
        pytest.param("<svg id=a dir=auto><text>עב</text></svg>", "rtl", id="foreign-auto-rtl-text"),
        pytest.param("<svg id=a dir=auto>abc</svg>", "ltr", id="foreign-auto-ltr-text"),
    ],
)
def test_dir_auto_on_foreign_element_reads_text(html: str, direction: str) -> None:
    assert _ids(html, f":dir({direction})") == ["a"]


@pytest.mark.parametrize(
    ("html", "selector", "ids"),
    [
        # a telephone input is always ltr and never inherits the ancestor dir (issue #374)
        pytest.param('<div dir=rtl><input id=a type=tel value="1-2-3"></div>', ":dir(ltr)", ["a"], id="tel-is-ltr"),
        pytest.param('<div dir=rtl><input id=a type=tel value="1-2-3"></div>', ":dir(rtl)", [], id="tel-not-rtl"),
        pytest.param('<input id=a type=tel dir=ltr value="עב">', ":dir(ltr)", ["a"], id="tel-explicit-ltr-wins"),
        pytest.param('<input id=a type=tel dir=rtl value="1">', ":dir(rtl)", ["a"], id="tel-explicit-rtl-wins"),
        pytest.param('<input id=a type=tel dir=auto value="עב">', ":dir(rtl)", ["a"], id="tel-auto-reads-value"),
        pytest.param('<input id=a type=tel dir=bogus value="1">', ":dir(ltr)", ["a"], id="tel-invalid-dir-is-ltr"),
        pytest.param("<input id=a type=tel dir>", ":dir(ltr)", ["a"], id="tel-valueless-dir-is-ltr"),
        # dir=auto on an input resolves from the value attribute, not child text
        pytest.param('<input id=a type=search dir=auto value="עִבְרִית">', ":dir(rtl)", ["a"], id="input-auto-rtl-value"),
        pytest.param('<input id=a dir=auto value="abc">', ":dir(ltr)", ["a"], id="input-auto-ltr-value"),
        pytest.param('<input id=a dir=auto value="">', ":dir(ltr)", ["a"], id="input-auto-blank-value-ltr"),
        pytest.param("<input id=a dir=auto>", ":dir(ltr)", ["a"], id="input-auto-no-value-ltr"),
    ],
)
def test_dir_on_form_controls(html: str, selector: str, ids: list[str]) -> None:
    assert _ids(html, selector) == ids


@pytest.mark.parametrize(
    ("html", "selector", "ids"),
    [
        # a foreign-namespace element is never an HTML form control or link
        pytest.param("<svg></svg>", ":disabled", [], id="svg-not-disabled"),
        pytest.param("<svg></svg>", ":checked", [], id="svg-not-checked"),
        pytest.param("<svg></svg>", ":default", [], id="svg-not-default"),
        # a disabled fieldset with no legend disables its controls directly
        pytest.param("<fieldset disabled><input id=x></fieldset>", ":disabled", ["x"], id="fieldset-no-legend"),
        # the first submit control may be reached past a non-element node or nested
        pytest.param("<form><!--c--><input id=x type=submit></form>", ":default", ["x"], id="default-past-comment"),
        pytest.param(
            "<form><div><button id=x type=submit>g</button></div></form>", ":default", ["x"], id="default-nested"
        ),
        # a non-HTML element inside a form is skipped while scanning for the submit
        pytest.param(
            "<form><svg></svg><button id=x type=submit>g</button></form>", ":default", ["x"], id="default-skips-foreign"
        ),
        # :lang() tolerates whitespace around the list and each range
        pytest.param('<span id=a lang="en">x</span>', ":lang(en )", ["a"], id="lang-trailing-space"),
        pytest.param('<span id=a lang="de">x</span>', ":lang(en , de)", ["a"], id="lang-range-trailing-space"),
    ],
)
def test_ui_pseudo_coverage_cases(html: str, selector: str, ids: list[str]) -> None:
    assert _ids(html, selector) == ids


@pytest.mark.parametrize(
    ("html", "selector", "ids"),
    [
        # a foreign-namespace control carries the same tag atom but is never an HTML
        # form control, so every UI pseudo-class rejects it
        pytest.param("<svg><input type=checkbox checked id=x></svg>", ":checked", [], id="foreign-checked"),
        pytest.param("<svg><input id=x></svg>", ":enabled", [], id="foreign-enabled"),
        pytest.param("<svg><input disabled id=x></svg>", ":disabled", [], id="foreign-disabled"),
        pytest.param("<svg><input required id=x></svg>", ":required", [], id="foreign-required"),
        pytest.param("<svg><input id=x></svg>", ":optional", [], id="foreign-optional"),
        pytest.param("<svg><input id=x></svg>", ":read-write", [], id="foreign-read-write-input"),
        pytest.param("<svg><textarea id=x></textarea></svg>", ":read-write", [], id="foreign-read-write-textarea"),
        pytest.param("<svg><input type=submit id=x></svg>", ":default", [], id="foreign-default"),
        # a valueless type attribute behaves like a missing one
        pytest.param("<input type checked id=x>", ":checked", [], id="valueless-type-not-checked"),
        # a checkbox/radio without the checked attribute is not :checked
        pytest.param("<input type=checkbox id=x>", ":checked", [], id="unchecked-checkbox"),
        pytest.param("<input type=radio id=x>", ":checked", [], id="unchecked-radio"),
        pytest.param("<input type id=x>", ":read-write", ["x"], id="valueless-type-is-mutable"),
        # submit-control variants: image input, valueless button type, non-submit button
        pytest.param("<form><input type=image id=x></form>", ":default", ["x"], id="default-image-input"),
        pytest.param(
            "<form><button type id=x>g</button></form>", ":default", ["x"], id="default-button-valueless-type"
        ),
        pytest.param(
            "<form><button type=button id=a>n</button><button type=submit id=x>s</button></form>",
            ":default",
            ["x"],
            id="default-skips-non-submit-button",
        ),
        # a disabled textarea is read-only
        pytest.param("<textarea disabled id=x></textarea>", ":read-write", [], id="textarea-disabled-read-only"),
        # an optgroup/fieldset is disabled only by its own attribute
        pytest.param(
            "<optgroup id=a></optgroup><fieldset id=b></fieldset>", ":disabled", [], id="optgroup-fieldset-enabled"
        ),
        # contenteditable with an explicit empty-string value is editable
        pytest.param('<div contenteditable="" id=x>e</div>', ":read-write", ["x"], id="contenteditable-empty-string"),
        # a disabled fieldset with text, foreign and non-legend children before the legend
        pytest.param(
            "<fieldset disabled>t<svg></svg><div></div><legend><input id=a></legend><input id=b></fieldset>",
            ":disabled",
            ["b"],
            id="fieldset-messy-children-legend-exempt",
        ),
        # only the first legend is exempt, and every control below a legend shares its answer
        pytest.param(
            "<fieldset disabled><legend><input id=a><input id=b></legend>t<legend><input id=c><input id=d></legend>"
            "</fieldset>",
            "input:disabled",
            ["c", "d"],
            id="fieldset-later-legend-not-exempt",
        ),
        # each disabled fieldset up the chain is asked about the child the control sits under
        pytest.param(
            "<fieldset disabled><legend><fieldset disabled><legend><input id=a></legend><input id=b></fieldset>"
            "</legend><div><legend><input id=c></legend></div></fieldset>",
            "input:disabled",
            ["b", "c"],
            id="fieldset-nested-legend-chain",
        ),
        # :lang() argument quoting and edge ranges
        pytest.param("<span lang id=x>v</span>", ":lang(en)", [], id="lang-valueless-attr"),
        pytest.param('<span lang="en" id=x>v</span>', ':lang("en")', ["x"], id="lang-double-quoted"),
        pytest.param('<span lang="en" id=x>v</span>', ":lang('en\")", [], id="lang-mismatched-quotes"),
        pytest.param('<span lang="x" id=a>v</span>', ":lang(x)", ["a"], id="lang-single-char-range"),
        pytest.param('<span lang="de" id=a>v</span>', ":lang(en, , de)", ["a"], id="lang-empty-range-in-list"),
        # a valueless or foreign dir resolves to the default ltr
        pytest.param("<p dir id=x>v</p>", ":dir(ltr)", ["x"], id="dir-valueless-attr"),
        pytest.param("<svg><text id=x>v</text></svg>", ":dir(ltr)", ["x"], id="dir-foreign-default-ltr"),
        # a control inside a fieldset without the disabled attribute stays enabled
        pytest.param("<fieldset><input id=x></fieldset>", ":disabled", [], id="enabled-fieldset-control"),
        # an unchecked checkbox is not the default checked control
        pytest.param("<form><input type=checkbox id=x></form>", ":default", [], id="default-unchecked-checkbox"),
    ],
)
def test_pseudo_branch_coverage(html: str, selector: str, ids: list[str]) -> None:
    assert _ids(html, selector) == ids


def test_disabled_fieldset_legend_single_match() -> None:
    document = parse("<fieldset disabled><legend><input id=a></legend><legend><input id=b></legend></fieldset>")
    first, later = document.select("input")
    assert (first.matches(":enabled"), later.matches(":enabled")) == (True, False)


# Controls beside a late legend are disabled and controls inside it are not. Finding the legend among the fieldset's
# children once per control is quadratic in the fieldset's width; one memoized pass per legend is linear.
def test_disabled_fieldset_late_legend_scales_linearly(work_steps: WorkSteps) -> None:
    def build(width: int) -> Callable[[], list[Element]]:
        document = parse(f"<fieldset disabled>{'<input>' * width}<legend>{'<input>' * width}</legend></fieldset>")
        return lambda: document.select("input:enabled")

    assert len(build(3)()) == 3
    work_steps.assert_linear(build, (500, 2000))


# A single matches() or closest() call has no query memo, so the first-legend answers must last for that one call:
# every test of a late legend's controls would otherwise walk the fieldset's children again.
@pytest.mark.parametrize(
    "query",
    [
        pytest.param(
            lambda page: partial(page.select("#o")[0].matches, ":has(input:disabled)"),
            id="matches-has",
        ),
        pytest.param(
            lambda page: partial(page.select("#o input")[-1].matches, ":disabled ~ input"),
            id="matches-sibling",
        ),
        pytest.param(
            lambda page: partial(page.select("#o input")[0].closest, ":has(input:disabled)"),
            id="closest-has",
        ),
    ],
)
def test_disabled_fieldset_late_legend_single_call_scales_linearly(
    query: Callable[[Document], Callable[[], object]], work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda width: query(_late_legend(width)), (500, 2000))


def _late_legend(width: int) -> Document:
    markup = f"{'<div></div>' * width}<legend>{'<input>' * width}</legend>"
    return parse(f"<div id=o><fieldset disabled>{markup}</fieldset></div>")


def test_disabled_fieldset_single_call_answers_match_the_legend_rule() -> None:
    page = parse("<fieldset disabled><input id=c><legend><input disabled id=a><input id=b></legend></fieldset>")
    before_legend, disabled_in_legend, exempt_in_legend = page.select("input")
    assert (
        before_legend.matches(":disabled"),
        disabled_in_legend.matches(":disabled"),
        exempt_in_legend.matches(":enabled"),
    ) == (True, True, True)
    assert exempt_in_legend.matches(":disabled ~ input")
    legend = exempt_in_legend.closest(":has(input:disabled)")
    assert legend is not None
    assert legend.tag == "legend"


# Level i is a legend (L) or a div (D) that holds input in{i} and the next level. A control is enabled only when every
# level above it is a legend, since the first legend is the one exempt child of its fieldset.
@pytest.mark.parametrize(
    ("kinds", "enabled"),
    [
        pytest.param("L" * 40, list(range(40)), id="legends-only"),
        pytest.param(f"{'L' * 35}D{'L' * 4}", list(range(35)), id="div-below-memo-climb"),
        pytest.param(f"D{'L' * 39}", [], id="div-outermost"),
    ],
)
def test_disabled_fieldset_levels_enable_only_below_legends(kinds: str, enabled: list[int]) -> None:
    document = parse(_fieldset_levels(kinds))
    expected = [f"in{index}" for index in enabled]
    assert [e.attrs.get("id") for e in document.select("input:enabled")] == expected
    assert [e.attrs.get("id") for e in document.select("input") if e.matches(":enabled")] == expected


def _fieldset_levels(kinds: str) -> str:
    markup = ""
    for index in reversed(range(len(kinds))):
        wrap = "legend" if kinds[index] == "L" else "div"
        markup = f"<fieldset disabled><{wrap}><input id=in{index}>{markup}</{wrap}></fieldset>"
    return markup


# Every control at the bottom of a chain of legend-held fieldsets climbs past all of them. Without a memo of the climb
# each control costs the chain's depth, so depth times controls is quadratic in the nesting.
@pytest.mark.parametrize(
    "query",
    [
        pytest.param(lambda page: page.select("input:enabled"), id="select"),
        pytest.param(lambda page: page.select("fieldset")[0].matches(":has(input:disabled)"), id="matches-has"),
    ],
)
def test_disabled_fieldset_legend_chain_scales_linearly(
    query: Callable[[Document], object], work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda depth: partial(query, _legend_chain(depth)), (50, 150))


def _legend_chain(depth: int) -> Document:
    return parse("<fieldset disabled><legend>" * depth + "<input>" * depth + "</legend></fieldset>" * depth)


def test_detached_element_resolves_lang_and_dir_to_no_ancestor() -> None:
    # an element with no parent walks to NULL: :lang() finds no language, :dir()
    # falls back to the document default
    bare = Element("span")
    assert bare.matches(":lang(en)") is False
    assert bare.matches(":dir(ltr)") is True
    assert bare.matches(":dir(rtl)") is False


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param(s, id=s.lstrip(":"))
        for s in (
            ":hover",
            ":focus",
            ":focus-within",
            ":focus-visible",
            ":active",
            ":target",
            ":target-within",
            ":visited",
            # newer live media/modal/validity state a static tree cannot express (issue #432)
            ":modal",
            ":fullscreen",
            ":picture-in-picture",
            ":playing",
            ":paused",
            ":muted",
            ":current",
            ":past",
            ":future",
            ":user-valid",
            ":user-invalid",
            ":autofill",
            ":defined",
        )
    ],
)
def test_live_state_pseudo_matches_nothing(selector: str) -> None:
    # a static tree has no interaction or navigation state, so these never match
    assert parse("<dialog>x</dialog><video></video><a href='/x'>link</a><input>").select(selector) == []


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param("dialog:not(:modal)", id="modal"),
        pytest.param("video:not(:paused)", id="paused"),
        pytest.param("input:not(:autofill)", id="autofill"),
        pytest.param("p:not(:defined)", id="defined"),
    ],
)
def test_never_match_pseudo_composes_under_not(selector: str) -> None:
    # a never-matching pseudo under :not() keeps every element it applies to, so the
    # selector parses and matches rather than being rejected (issue #432)
    html = "<dialog>d</dialog><video></video><input><p>x</p>"
    assert parse(html).select(selector) != []


def test_live_state_pseudo_composes_with_not() -> None:
    # :not() of an always-empty pseudo keeps every element, so the bad arm does not
    # turn the whole selector into an error
    assert [e.tag for e in parse("<a href='/x'>l</a>").select("a:not(:hover)")] == ["a"]


def test_scope_is_the_query_root() -> None:
    doc = parse("<section id=s><p id=p1>a<a id=link>x</a></p><p id=p2>b</p></section>")
    section = doc.select_one("section")
    p1 = doc.select_one("#p1")
    link = doc.select_one("#link")
    assert section is not None
    assert p1 is not None
    assert link is not None
    # select returns descendants, so :scope (the root itself) is never in the result,
    # but it anchors a relative selector
    assert section.select(":scope") == []
    assert _scope_ids(section.select(":scope > p")) == ["p1", "p2"]
    assert _scope_ids(section.select(":scope a")) == ["link"]
    # matches()/closest() scope :scope to the node they are called on, so every
    # element matches :scope on itself and closest(:scope) returns that element
    assert section.matches(":scope") is True
    assert p1.matches(":scope") is True
    closest = link.closest(":scope")
    assert closest is not None
    assert closest.attrs.get("id") == "link"
    # a descendant query rooted at p1 scopes :scope to p1, so it is not in the result
    assert p1.select(":scope") == []
    assert _scope_ids(p1.select(":scope > a")) == ["link"]


def _scope_ids(elements: list[Element]) -> list[str]:
    # The id of each element in document order (the values are always present strings here).
    return [value for e in elements if isinstance(value := e.attrs.get("id"), str)]


@pytest.mark.parametrize(
    ("has_selector", "leading_combinator_form"),
    [
        pytest.param(":scope > p", "> p", id="child"),
        pytest.param(":scope p", "p", id="descendant"),
        pytest.param(":scope > .lead", "> .lead", id="child-class"),
        pytest.param(":scope + aside", "+ aside", id="next-sibling"),
        pytest.param(":scope ~ aside", "~ aside", id="subsequent-sibling"),
    ],
)
def test_scope_inside_has_binds_to_the_anchor(has_selector: str, leading_combinator_form: str) -> None:
    # inside :has() an explicit :scope resolves to the anchor, so :has(:scope > p) is
    # equivalent to the leading-combinator form :has(> p) (issue #431)
    doc = "<main><section id=s><p class=lead>a</p></section><aside id=a>b</aside></main>"
    explicit = [e.attrs.get("id") for e in parse(doc).select(f"section:has({has_selector})")]
    implicit = [e.attrs.get("id") for e in parse(doc).select(f"section:has({leading_combinator_form})")]
    assert explicit == implicit


def test_scope_inside_has_returns_the_expected_element() -> None:
    doc = parse("<div id=d1><p>a</p></div><div id=d2><span>b</span></div>")
    assert [e.attrs.get("id") for e in doc.select("div:has(:scope > p)")] == ["d1"]


def test_document_scope_falls_back_to_the_document_element() -> None:
    # rooted at the document, :scope resolves to the document element like :root does
    # (issue #351): the html element and every compound built on it now match
    doc = parse("<!doctype html><html><body><div id=d><p id=p>x</p></div></body></html>")
    assert [e.tag for e in doc.select(":scope")] == ["html"]
    assert [e.tag for e in doc.select(":scope > body > div")] == ["div"]
    assert [e.attrs.get("id") for e in doc.select(":scope div > p")] == ["p"]


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param(":checked(x)", id="checked-takes-no-args"),
        pytest.param(":disabled()", id="disabled-takes-no-args"),
        pytest.param(":lang", id="lang-without-args"),
        pytest.param(":lang.x", id="lang-name-then-non-paren"),
        pytest.param(":lang()", id="lang-empty"),
        pytest.param(":lang(  )", id="lang-whitespace-only"),
        pytest.param(":lang(en", id="lang-unterminated"),
        pytest.param(":dir", id="dir-without-args"),
        pytest.param(":dir()", id="dir-empty"),
        pytest.param(":dir(rtl", id="dir-unterminated"),
        pytest.param(":dir(ltr x)", id="dir-junk-after-arg"),
        pytest.param(":hover(x)", id="live-state-takes-no-args"),
    ],
)
def test_invalid_ui_selectors_raise(selector: str) -> None:
    with pytest.raises(ValueError, match="selector"):
        parse("<p>").select(selector)


@pytest.mark.parametrize(
    ("selector", "tags"),
    [
        pytest.param("Child", ["Child"], id="type-exact"),
        pytest.param("child", ["child"], id="type-lower"),
        pytest.param("div", ["div"], id="builtin-name-exact"),
        pytest.param("DIV", ["DIV"], id="builtin-name-upper"),
        pytest.param("Foo", [], id="type-absent"),
        pytest.param("[Attr]", ["Child"], id="attr-exact"),
        pytest.param("[attr]", [], id="attr-wrong-case"),
        pytest.param("[Attr=v]", ["Child"], id="attr-value-exact"),
        pytest.param("[attr=v]", [], id="attr-value-wrong-case"),
        pytest.param("[data-K]", ["Wide"], id="attr-mixed-case"),
        pytest.param("[data-k]", [], id="attr-mixed-case-wrong"),
    ],
)
def test_xml_selectors_are_case_sensitive(selector: str, tags: list[str]) -> None:
    xml_doc = '<Root><Child Attr="v" class="c"/><child/><div/><DIV/><Wide data-K="1"/></Root>'
    assert [element.tag for element in _root(xml_doc).select(selector)] == tags


def _root(markup: str) -> Element:
    root = parse_xml(markup).root
    assert isinstance(root, Element)
    return root


# the HTML case-insensitive attribute-value set (type, lang, rel, ...) is an HTML-document
# rule; an XML tree compares every attribute value exactly unless the selector says i
@pytest.mark.parametrize(
    ("selector", "tags"),
    [
        pytest.param("[type=checkbox]", [], id="ci-set-name-exact"),
        pytest.param("[type=CheckBox]", ["input"], id="ci-set-name-same-case"),
        pytest.param("[type=checkbox i]", ["input"], id="explicit-i-flag"),
        pytest.param("[type*=checkbox]", [], id="substring-operator"),
        pytest.param(f"[rel*={'a' * 70}]", [], id="long-overlapping-substring"),
    ],
)
def test_xml_attribute_values_ignore_the_html_case_insensitive_set(selector: str, tags: list[str]) -> None:
    root = _root(f'<r><input type="CheckBox" rel="{"A" * 80}"/></r>')
    assert [element.tag for element in root.select(selector)] == tags


@pytest.mark.parametrize(
    ("selector", "tags"),
    [
        pytest.param("e:lang(en)", ["e"], id="xml-lang-inherited"),
        pytest.param("f:lang(fr)", [], id="lang-without-namespace-ignored"),
    ],
)
def test_xml_lang_pseudo_reads_xml_lang(selector: str, tags: list[str]) -> None:
    root = _root('<r><d xml:lang="en-US"><e/></d><f lang="fr"/></r>')
    assert [element.tag for element in root.select(selector)] == tags


def test_xml_matches_is_case_sensitive() -> None:
    child = _root("<Root><child/></Root>").select_one("child")
    assert child is not None
    assert child.matches("child")
    assert not child.matches("Child")


@pytest.mark.parametrize(
    ("selector", "texts"),
    [
        pytest.param("title", ["one", "two"], id="type"),
        pytest.param("Title", ["three"], id="type-case-exact"),
        pytest.param("book title", ["one"], id="descendant"),
        pytest.param("p > title", ["two"], id="child"),
        pytest.param("p + Title", ["three"], id="adjacent-sibling"),
        pytest.param("book ~ title", [], id="general-sibling-absent"),
        pytest.param("p ~ Title", ["three"], id="general-sibling"),
    ],
)
def test_xml_document_select_finds_builtin_named_elements(selector: str, texts: list[str]) -> None:
    # every XML element carries the unknown tag atom, so a builtin-named selector must not take the atom fast paths
    document = parse_xml(
        "<catalog><book><title>one</title></book><p><title>two</title></p><Title>three</Title></catalog>"
    )
    assert [element.text for element in document.select(selector)] == texts


def test_xml_matches_builtin_named_parent() -> None:
    child = parse_xml("<r><p><x/></p></r>").xpath_one("//x")
    assert isinstance(child, Element)
    assert child.matches("p > x")


def test_xml_builtin_named_element_matches_only_its_spelling() -> None:
    root = _root("<Root><Table/></Root>")
    assert [element.tag for element in root.select("Table")] == ["Table"]
    assert root.select("table") == []


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        pytest.param("ul > :nth-of-type(odd)", ["a", "b", "e"], id="mixed-types"),
        pytest.param("li:nth-of-type(odd)", ["a", "e"], id="interleaved-types"),
        pytest.param("li:nth-last-of-type(odd)", ["a", "e"], id="reverse-types"),
        pytest.param("li.hit:nth-of-type(odd)", ["a", "e"], id="filtered-types"),
        pytest.param("li.hit:nth-last-of-type(odd)", ["a", "e"], id="filtered-reverse-types"),
        pytest.param("li:nth-child(odd) ~ li", ["c", "e"], id="preceding-backtrack"),
        pytest.param("li:nth-child(4n+1) ~ li", ["c", "e"], id="preceding-recount"),
        pytest.param("li:nth-child(4n+1) ~ :is(li, span)", ["b", "c", "d", "e"], id="preceding-repeat"),
        pytest.param("li:has(~ li:nth-child(odd of :scope ~ li))", ["a", "c"], id="changing-scope"),
        pytest.param("li:nth-last-child(odd of li)", ["a", "e"], id="reverse-filter"),
    ],
)
def test_nth_positions_across_query_orders(selector: str, expected: list[str]) -> None:
    document: Final[Document] = parse(
        '<ul><li class="hit">a</li><!--gap--><span>b</span><li>c</li>text<span>d</span><li class="hit">e</li></ul>'
    )
    assert [element.text for element in document.select(selector)] == expected


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        pytest.param("li:nth-child(odd)", ["a", "c"], id="odd"),
        pytest.param("li:nth-child(even)", ["b", "d"], id="even"),
    ],
)
def test_nth_positions_restart_for_each_parent(selector: str, expected: list[str]) -> None:
    document: Final[Document] = parse("<ul><li>a</li><li>b</li></ul><ul><li>c</li><li>d</li></ul>")
    assert [element.text for element in document.select(selector)] == expected


def test_nth_of_scope_reuses_positions_within_one_query() -> None:
    document = parse("<ul><li>a</li><li>b</li><li>c</li><li>d</li><li>e</li></ul>")
    assert [element.text for element in document.select("li:nth-child(2n of :is(li,:scope))")] == ["b", "d"]


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        pytest.param(":nth-child(odd)", [True, False, True], id="children"),
        pytest.param(":nth-child(odd of li)", [True, False, True], id="filtered"),
    ],
)
def test_nth_positions_in_individual_matches(selector: str, expected: list[bool]) -> None:
    document: Final[Document] = parse("<ul><li>a</li><li>b</li><li>c</li></ul>")
    assert [element.matches(selector) for element in document.select("li")] == expected


@pytest.mark.parametrize(
    ("relative", "expected"),
    [
        pytest.param("> .hit", ["later"], id="direct-child"),
        pytest.param("+ .hit", ["middle"], id="adjacent-sibling"),
        pytest.param("~ .hit", ["anchor", "middle"], id="following-siblings"),
        pytest.param("> .missing, + .hit", ["middle"], id="alternative-after-miss"),
        pytest.param("+ .missing, ~ .hit", ["anchor", "middle"], id="later-sibling-alternative"),
        pytest.param("> :is(.hit, .absent)", ["later"], id="nested-predicate"),
        pytest.param("> :scope", [], id="scope-is-anchor"),
        pytest.param("+ section .hit", ["middle"], id="complex-sibling-descendant"),
        pytest.param("~ section .hit", ["anchor", "middle"], id="complex-following-sibling-descendant"),
        pytest.param(".hit", ["anchor", "later"], id="descendant-control"),
    ],
)
def test_has_relative_axis_ignores_text_and_deeper_matches(relative: str, expected: list[str]) -> None:
    document: Final[Document] = parse(
        '<main><section id="anchor"><div><b class="hit"></b></div></section>'
        'text<!-- gap --><section id="middle"></section>more<!-- gap -->'
        '<section id="later" class="hit"><b class="hit"></b></section></main>'
    )
    assert [node.attrs["id"] for node in document.select(f"section:has({relative})")] == expected


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        pytest.param(":default", ["a", "c"], id="separate-forms"),
        pytest.param("button:default", ["a", "c"], id="tag-index"),
        pytest.param("form:has(:default)", ["first", "second"], id="scoped-has"),
        pytest.param(":is(:default, button:default)", ["a", "c"], id="alternatives"),
    ],
)
def test_default_query_matches_each_form(selector: str, expected: list[str]) -> None:
    document: Final[Document] = parse(
        '<form id="first"><span>x</span><button id="a">a</button><button id="b">b</button></form>'
        '<form id="second"><button id="c">c</button><button id="d">d</button></form>'
    )
    assert [node.attrs["id"] for node in document.select(selector)] == expected


@pytest.mark.parametrize(
    ("operation", "expected"),
    [pytest.param("remove", ["b", "d"], id="remove"), pytest.param("prune", ["a", "c"], id="prune")],
)
def test_default_query_mutation_uses_original_matches(operation: str, expected: list[str]) -> None:
    document: Final[Document] = parse(
        '<form><button id="a">a</button><button id="b">b</button></form>'
        '<form><button id="c">c</button><button id="d">d</button></form>'
    )
    getattr(document, operation)(":default")
    assert [node.attrs["id"] for node in document.select(":default")] == expected


def test_default_query_on_deep_imported_form() -> None:
    document = parse("<main></main>")
    depth = 300_000
    document.select("main")[0].append(_root(f"<form>{'<i>' * depth}{'</i>' * depth}<button/></form>"))
    assert [node.tag for node in document.select(":default")] == ["button"]


def test_default_query_rechecks_changed_type() -> None:
    document: Final[Document] = parse('<form><button id="a">a</button><button id="b">b</button></form>')
    first: Final[Element] = document.select(":default")[0]
    first.attrs["type"] = "button"
    assert [node.attrs["id"] for node in document.select(":default")] == ["b"]


def test_default_query_rechecks_nested_form_ownership() -> None:
    document: Final[Document] = parse(
        '<form id="outer"><button id="a">a</button><button id="b">b</button></form>'
        '<form id="inner"><button id="c">c</button><button id="d">d</button></form>'
    )
    forms: Final[list[Element]] = document.select("form")
    assert [node.attrs["id"] for node in document.select(":default")] == ["a", "c"]
    forms[1].append(document.select("button")[0])
    forms[0].append(forms[1])
    assert [node.attrs["id"] for node in document.select(":default")] == ["b", "c"]


def test_default_individual_matches_submit_controls() -> None:
    document: Final[Document] = parse("<form><button>a</button><button>b</button></form>")
    assert [node.matches(":default") for node in document.select("button")] == [True, False]


@pytest.mark.parametrize(
    "make_document",
    [pytest.param(parse, id="html"), pytest.param(parse_xml, id="xml")],
)
@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        pytest.param("section:has(> a)", ["parent"], id="child"),
        pytest.param("section:has(> b)", [], id="child-absent"),
        pytest.param("section:has(+ p)", ["parent"], id="adjacent"),
        pytest.param("section:has(+ a)", [], id="adjacent-mismatch"),
        pytest.param("section:has(~ a)", ["parent"], id="following"),
        pytest.param("section:has(~ b)", [], id="following-absent"),
        pytest.param("section:has(> a.hit)", ["parent"], id="compound"),
        pytest.param("section:has(> a.miss)", [], id="compound-mismatch"),
        pytest.param("section:has(> x-widget)", ["parent"], id="custom"),
        pytest.param("section:has(+ x-widget)", [], id="custom-mismatch"),
        pytest.param("p:has(+ a)", ["next"], id="skip-comment"),
        pytest.param("section:has(> svg)", ["parent"], id="foreign"),
    ],
)
def test_relative_type_selectors(
    selector: str, expected: list[str], *, make_document: Callable[[str], Document]
) -> None:
    markup: Final[str] = (
        '<main><section id="parent"><a class="hit"></a><x-widget></x-widget><svg></svg></section>'
        'text<p id="next"></p><!--gap--><a></a></main>'
    )
    document: Final[Document] = make_document(markup)
    assert [element.attrs["id"] for element in document.select(selector)] == expected


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        pytest.param("section:has(> A)", ["upper"], id="upper"),
        pytest.param("section:has(> a)", ["lower"], id="lower"),
        pytest.param("section:has(+ A)", ["lower"], id="adjacent"),
        pytest.param("section:has(~ a)", [], id="following-case-mismatch"),
    ],
)
def test_relative_xml_type_case(selector: str, expected: list[str]) -> None:
    document: Final[Document] = parse_xml(
        '<main><section id="upper"><A/></section><section id="lower"><a/></section><A/></main>'
    )
    assert [element.attrs["id"] for element in document.select(selector)] == expected


@pytest.mark.parametrize("tag", [pytest.param("a", id="lower"), pytest.param("A", id="upper")])
def test_relative_type_after_xml_adoption(tag: str) -> None:
    parent: Final[Element] = Element("section")
    parent.append(parse_xml(f"<{tag}/>").select("*")[0])
    assert parent.matches("section:has(> a)")


def test_relative_type_after_rename() -> None:
    parent: Final[Element] = Element("section")
    child: Final[Element] = Element("x-widget")
    parent.append(child)
    child.tag = "A"
    assert parent.matches("section:has(> a)")


@pytest.mark.parametrize(
    ("selector", "matched"),
    [
        pytest.param(".c > div", False, id="class-parent"),
        pytest.param("* > div", False, id="universal-parent"),
        pytest.param("x-y > div", False, id="custom-element-parent"),
        pytest.param(":not(a) > div", False, id="pseudo-parent"),
        pytest.param(":is(.c > div)", False, id="nested"),
        pytest.param(":root", False, id="root"),
        pytest.param(":not(:root)", True, id="not-root"),
    ],
)
def test_detached_element_has_no_parent_to_match(selector: str, *, matched: bool) -> None:
    # the top of a detached subtree has no parent at all, not even a document
    detached: Final[Element] = Element("div")
    assert detached.matches(selector) is matched
    assert (detached.closest(selector) == detached) is matched


@pytest.mark.parametrize(
    ("selector", "matched"),
    [pytest.param(":disabled", False, id="disabled"), pytest.param(":enabled", True, id="enabled")],
)
def test_detached_option_has_no_optgroup(selector: str, *, matched: bool) -> None:
    assert Element("option").matches(selector) is matched


def test_child_combinator_stops_at_top_of_extracted_subtree() -> None:
    article: Final[Element] = parse("<article class=body><p>x</p></article>").select("article")[0].extract()
    assert article.select(".post > .body > p") == []
    assert [element.tag for element in article.select(".body > p")] == ["p"]


def test_child_combinator_stops_at_top_of_extracted_xml_subtree() -> None:
    # an XML element carries no tag atom, so a bare type selector to the left of > also takes the general path
    entry: Final[Element] = parse_xml("<feed><entry><title/></entry></feed>").select("entry")[0].extract()
    assert entry.matches("feed > entry") is False
    assert entry.select("feed > entry > title") == []
    assert [element.tag for element in entry.select("entry > title")] == ["title"]


def test_closest_scope_from_text_of_detached_element() -> None:
    # a Text node is no scope element, so :scope falls back to the document element, which a detached subtree lacks
    detached: Final[Element] = parse("<div>text</div>").select("div")[0].extract()
    assert detached.children[0].closest(":scope") is None
    assert detached.children[0].closest(":not(:scope)") == detached


@pytest.mark.parametrize("pseudo", ["nth-child", "nth-last-child", "nth-of-type", "nth-last-of-type"])
@pytest.mark.parametrize(
    "offset", [pytest.param(2**31 - 4, id="fourth-child"), pytest.param(2**31 - 3, id="third-child")]
)
def test_nth_with_an_offset_near_int_min_matches_nothing(pseudo: str, offset: int) -> None:
    document: Final[Document] = parse("<ul><li>1<li>2<li>3<li>4</ul>")
    assert document.select(f"li:{pseudo}(-n-{offset})") == []


@pytest.mark.parametrize(
    ("selector", "texts"),
    [
        pytest.param("li:nth-child(4294967299)", [], id="fixed-index"),
        pytest.param("li:nth-child(4294967298n+1)", ["1"], id="step"),
        pytest.param("li:nth-child(-n+4294967299)", ["1", "2", "3"], id="positive-offset"),
        pytest.param("li:nth-child(n-4294967299)", ["1", "2", "3"], id="negative-offset"),
    ],
)
def test_nth_integer_beyond_int_range_matches_formula(selector: str, texts: list[str]) -> None:
    document: Final[Document] = parse("<ul><li>1<li>2<li>3</ul>")
    assert [element.text for element in document.select(selector)] == texts


@pytest.mark.parametrize(
    ("selector", "texts"),
    [
        pytest.param("li:nth-child(99999999999999999999)", [], id="fixed-index"),
        pytest.param("li:nth-child(-n+99999999999999999999)", ["1", "2", "3"], id="positive-offset"),
    ],
)
def test_nth_integer_beyond_int64_range_saturates(selector: str, texts: list[str]) -> None:
    document: Final[Document] = parse("<ul><li>1<li>2<li>3</ul>")
    assert [element.text for element in document.select(selector)] == texts


_INT_MAX: Final[int] = 2**31 - 1
_INT64_MAX: Final[int] = 2**63 - 1
# step and offset on either side of the int and int64 limits, with each sign mix the An+B parser reads
_WIDE_STEP_OFFSET: Final[list[pytest.ParameterSet]] = [
    pytest.param(_INT_MAX, -(_INT_MAX - 1), id="int-max-step"),
    pytest.param(1, -(2**31), id="unit-step-int-min-offset"),
    pytest.param(-1, _INT_MAX, id="negative-unit-step-int-max-offset"),
    pytest.param(3, -(2**31), id="int-min-offset"),
    pytest.param(3, -_INT_MAX, id="int-max-offset"),
    pytest.param(-(2**31), 3, id="int-min-step"),
    pytest.param(2**32 + 2, -(2**32 - 1), id="step-and-offset-past-int-range"),
    pytest.param(2**32 + 2, 2**31 + 5, id="offset-past-int-max"),
    pytest.param(3, 2**31 + 5, id="small-step-offset-past-int-max"),
    pytest.param(0, -(2**31), id="zero-step-int-min-offset"),
    pytest.param(-(2**32 + 2), 5, id="negative-step-past-int-range"),
    pytest.param(2, -(_INT_MAX // 2), id="offset-near-half-int-max"),
    pytest.param(-2, _INT_MAX // 2, id="negative-step-offset-near-half-int-max"),
    pytest.param(2**62 + 1, -(2**62), id="int64-range-offset"),
    pytest.param(_INT64_MAX, -(_INT64_MAX - 2), id="int64-max-step"),
    pytest.param(-_INT64_MAX, _INT64_MAX - 2, id="int64-max-negative-step"),
    pytest.param(2**70, 1, id="beyond-int64-step"),
    pytest.param(-(2**70), 2**70, id="beyond-int64-negative-step-offset"),
    pytest.param(2**62 + 1, 2**62 + 1, id="positive-wide-step-residue-zero"),
    pytest.param(2**62 + 1, 2**40, id="positive-wide-step-residue-past-int-max"),
    pytest.param(2**40 + 7, 2**40 + 10, id="positive-wide-step-residue-below-offset"),
    pytest.param(-(2**62 + 1), 2**62, id="negative-wide-step-residue-past-int-max"),
    pytest.param(-(2**62 + 1), 2**62 + 1, id="negative-wide-step-residue-zero"),
    pytest.param(-(2**62 + 1), 2**62 + 6, id="negative-wide-step-residue-in-range"),
]
_TWELVE: Final[list[int]] = list(range(1, 13))
_MARKED: Final[list[int]] = [index for index in _TWELVE if index % 3]
_MIXED: Final[str] = f"<ul>{''.join(f'<li class=x>{index}' if index % 3 else f'<li>{index}' for index in _TWELVE)}</ul>"
_CLAUSES: Final[list[pytest.ParameterSet]] = [
    pytest.param("", _TWELVE, id="all"),
    pytest.param(" of .x", _MARKED, id="of-class"),
]


@pytest.mark.parametrize("pseudo", ["nth-child", "nth-last-child", "nth-of-type", "nth-last-of-type"])
@pytest.mark.parametrize(("step", "offset"), _WIDE_STEP_OFFSET)
def test_an_plus_b_matches_the_formula_for_wide_coefficients(pseudo: str, step: int, offset: int) -> None:
    expected: Final[list[int]] = _an_plus_b_selected(pseudo, step, offset, _TWELVE)
    document: Final[Document] = parse(_MIXED)
    assert [int(element.text) for element in document.select(f"li:{pseudo}({step}n{offset:+d})")] == expected


def _an_plus_b_selected(pseudo: str, step: int, offset: int, members: list[int]) -> list[int]:
    last = pseudo.startswith("nth-last")
    count = len(members)
    return [
        member for rank, member in enumerate(members, 1) if _an_plus_b(step, offset, count + 1 - rank if last else rank)
    ]


def _an_plus_b(step: int, offset: int, index: int) -> bool:
    step, offset = _clamp_int32(step), _clamp_int32(offset)
    if step == 0:
        return index == offset
    difference = index - offset
    return difference % step == 0 and difference // step >= 0


def _clamp_int32(value: int) -> int:
    # browsers saturate every An+B coefficient to the 32-bit int range before matching
    return max(-(2**31), min(2**31 - 1, value))


@pytest.mark.parametrize(
    ("step", "offset"),
    [
        pytest.param(2**70, 1, id="positive-step-past-int64"),
        pytest.param(-(2**70), 2**70, id="negative-step-offset-past-int64"),
    ],
)
def test_nth_beyond_int64_range_matches_the_clamped_positions(step: int, offset: int) -> None:
    document: Final[Document] = parse(f"<ul>{''.join(f'<li>{index}' for index in _TWELVE)}</ul>")
    expected: Final[list[str]] = [str(index) for index in _an_plus_b_selected("nth-child", step, offset, _TWELVE)]
    assert [element.text for element in document.select(f"li:nth-child({step}n{offset:+d})")] == expected


def _huge_pairs() -> list[pytest.ParameterSet]:
    generator = random.Random(2311)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # seeded test data, not a secret
    pairs: list[tuple[int, int]] = []
    for _ in range(120):
        step = generator.randrange(10 ** generator.randint(19, 60)) * generator.choice((1, -1))
        pairs.extend((
            (step, generator.randrange(-(10**60), 10**60)),
            (step, generator.randrange(-40, 45) + generator.randint(-3, 3) * step),
        ))
    for _ in range(60):
        step = generator.randint(1, _INT_MAX + 3) * generator.choice((1, -1))
        pairs.append((step, generator.randrange(-(10**40), 10**40)))
    return [pytest.param(step, offset, id=f"pair-{index}") for index, (step, offset) in enumerate(pairs)]


_FORTY: Final[str] = f"<ul>{''.join(f'<li>{index}' for index in range(1, 41))}</ul>"


_RESIDUE_EDGES: Final[list[pytest.ParameterSet]] = [
    pytest.param(-(2**31), 3, id="int-min-step"),
    pytest.param(3, -(2**31), id="int-min-offset"),
    pytest.param(-(2**31), -(2**31), id="int-min-step-and-offset"),
    pytest.param(-(2**31), 2**31 + 9, id="int-min-step-offset-past-int-max"),
    pytest.param(10**20 + 7, -(10**20 + 7) + 5, id="wide-step-residue-inside"),
    pytest.param(10**20 + 7, -(10**20 + 7), id="wide-step-residue-zero"),
    pytest.param(10**20 + 7, -(10**20 + 7) - 3_000_000_000, id="wide-step-residue-past-int-max"),
    pytest.param(10**20 + 7, 3_000_000_000, id="wide-step-offset-past-int-max"),
    pytest.param(-(10**20 + 7), 5, id="negative-wide-step-inside"),
    pytest.param(2**40, 10**30, id="int64-step-wide-offset"),
    pytest.param(2**40, -(10**30), id="int64-step-negative-wide-offset"),
]


@pytest.mark.parametrize("pseudo", ["nth-child", "nth-last-child"])
@pytest.mark.parametrize(("step", "offset"), _RESIDUE_EDGES)
def test_an_plus_b_residue_edges_match_the_exact_integers(pseudo: str, step: int, offset: int) -> None:
    members: Final[list[int]] = list(range(1, 41))
    expected: Final[list[str]] = [str(index) for index in _an_plus_b_selected(pseudo, step, offset, members)]
    document: Final[Document] = parse(_FORTY)
    assert [element.text for element in document.select(f"li:{pseudo}({step}n{offset:+d})")] == expected


@pytest.mark.parametrize("pseudo", ["nth-child", "nth-last-child"])
@pytest.mark.parametrize(("step", "offset"), _huge_pairs())
def test_an_plus_b_with_huge_coefficients_matches_the_exact_integers(pseudo: str, step: int, offset: int) -> None:
    members: Final[list[int]] = list(range(1, 41))
    expected: Final[list[str]] = [str(index) for index in _an_plus_b_selected(pseudo, step, offset, members)]
    document: Final[Document] = parse(_FORTY)
    assert [element.text for element in document.select(f"li:{pseudo}({step}n{offset:+d})")] == expected


@pytest.mark.parametrize("pseudo", ["nth-child", "nth-last-child"])
@pytest.mark.parametrize(("clause", "members"), _CLAUSES)
@pytest.mark.parametrize(("step", "offset"), _WIDE_STEP_OFFSET)
def test_an_plus_b_of_clause_for_wide_coefficients(
    pseudo: str, clause: str, members: list[int], step: int, offset: int
) -> None:
    expected: Final[list[int]] = _an_plus_b_selected(pseudo, step, offset, members)
    document: Final[Document] = parse(_MIXED)
    assert [int(element.text) for element in document.select(f"li:{pseudo}({step}n{offset:+d}{clause})")] == expected


@pytest.mark.parametrize("pseudo", ["nth-child", "nth-last-child"])
@pytest.mark.parametrize(("clause", "members"), _CLAUSES)
@pytest.mark.parametrize(("step", "offset"), _WIDE_STEP_OFFSET)
def test_css_to_xpath_an_plus_b_for_wide_coefficients(
    pseudo: str, clause: str, members: list[int], step: int, offset: int
) -> None:
    expected: Final[list[int]] = _an_plus_b_selected(pseudo, step, offset, members)
    nodes: Final[list[Node | str] | float | str] = parse(_MIXED).xpath(
        css_to_xpath(f"li:{pseudo}({step}n{offset:+d}{clause})")
    )
    assert isinstance(nodes, list)
    assert [node.text for node in nodes if isinstance(node, Element)] == [str(index) for index in expected]


@pytest.mark.parametrize("pseudo", ["nth-child", "nth-last-child"])
@pytest.mark.parametrize(("step", "offset"), _WIDE_STEP_OFFSET)
def test_an_plus_b_matches_and_closest_for_wide_coefficients(pseudo: str, step: int, offset: int) -> None:
    selector: Final[str] = f"li:{pseudo}({step}n{offset:+d})"
    expected: Final[list[str]] = [str(index) for index in _an_plus_b_selected(pseudo, step, offset, _TWELVE)]
    elements: Final[list[Element]] = parse(_MIXED).select("li")
    assert [element.text for element in elements if element.matches(selector)] == expected
    assert [element.text for element in elements if element.closest(selector) is not None] == expected


@pytest.mark.parametrize(("step", "offset"), _WIDE_STEP_OFFSET)
def test_an_plus_b_of_scope_under_has_for_wide_coefficients(step: int, offset: int) -> None:
    # 48 siblings give the :has() anchors a run long enough for the sibling sweep to read the :scope clause
    count: Final[int] = 48
    document: Final[Document] = parse(f"<ul>{''.join(f'<li>{index}' for index in range(1, count + 1))}</ul>")
    expected: Final[list[str]] = [
        str(index)
        for index in range(1, count + 1)
        if any(_an_plus_b(step, offset, later - index) for later in range(index + 1, count + 1))
    ]
    selector: Final[str] = f"li:has(~ li:nth-child({step}n{offset:+d} of :scope ~ *))"
    assert [element.text for element in document.select(selector)] == expected


# 320 characters: past the length from which a class, ~= or *= answer is kept per value for the rest of the query
_PAD: Final[str] = "w " * 160
_LONG_VALUES: Final[str] = (
    "<!doctype html>"
    f'<ul id=u1 class="{_PAD}hit" data-v="{_PAD}needle"><li id=i1></li><li id=i2></li></ul>'
    f'<ul id=u2 class="{_PAD}"><li id=i3></li><svg id=s class="{_PAD}Hit"><path id=g></path></svg></ul>'
)


@pytest.mark.parametrize(
    ("selector", "ids"),
    [
        pytest.param(".hit li", ["i1", "i2"], id="class"),
        pytest.param(".w > li", ["i1", "i2", "i3"], id="class-first-token"),
        pytest.param(".Hit *", ["g"], id="class-case-sensitive"),
        pytest.param("ul.nope li", [], id="class-absent"),
        pytest.param("[class~=hit] li", ["i1", "i2"], id="include"),
        pytest.param("[class~=HIT i] *", ["i1", "i2", "g"], id="include-case-insensitive"),
        pytest.param("[class*='w hit'] li", ["i1", "i2"], id="substring"),
        pytest.param("[class*='W HIT' i] *", ["i1", "i2", "g"], id="substring-case-insensitive"),
        pytest.param(f"[data-v*='{'w ' * 30}needle'] li", ["i1", "i2"], id="self-overlapping-substring"),
        pytest.param(f"[data-v*='{'w ' * 30}nope'] li", [], id="self-overlapping-substring-absent"),
        pytest.param("[class^='w w'] > li", ["i1", "i2", "i3"], id="prefix-read-directly"),
        pytest.param(".hit, [class~=hit]", ["u1"], id="subject"),
        pytest.param(":has(> .Hit)", ["u2"], id="inside-has"),
    ],
)
def test_long_attribute_value_answers(selector: str, ids: list[str]) -> None:
    document: Final[Document] = parse(_LONG_VALUES)
    assert [element.attrs.get("id") for element in document.select(selector)] == ids
    assert [element.attrs.get("id") for element in document.select("[id]") if element.matches(selector)] == ids


def test_long_class_value_folds_case_in_quirks_mode() -> None:
    quirks: Final[Document] = parse(f'<ol class="{_PAD}hit"><li><li></ol>')
    standard: Final[Document] = parse(f'<!doctype html><ol class="{_PAD}hit"><li><li></ol>')
    counts: Final[list[int]] = [len(document.select(".HIT li")) for document in (quirks, standard)]
    assert (*counts, len(standard.select(".hit li"))) == (2, 0, 2)


def test_long_class_value_shared_by_recreated_formatting_elements() -> None:
    # every <li> re-creates the open <u>, and each copy points at the class value of the original
    document: Final[Document] = parse(f'<ul><li><u class="{_PAD}hit">{"<li>v" * 4}')
    counts: Final[list[int]] = [
        len(document.select(selector)) for selector in ("u", ".hit", ".nope", "li > .hit", "[class~=hit]")
    ]
    assert counts == [5, 5, 0, 5, 5]
    assert len(copy.deepcopy(document).select(".hit")) == 5


def test_long_class_value_shared_by_copies_in_the_same_tree() -> None:
    document: Final[Document] = parse(f'<ul><li><u class="{_PAD}hit">{"<li>v" * 4}')
    items: Final[Element] = document.select("ul")[0]
    boundary: Final[Range] = Range(items, 0)
    boundary.set_end(items, 5)
    document.select("body")[0].append(boundary.clone_contents())
    assert [len(document.select(selector)) for selector in (".hit", "li > .hit", ".nope")] == [10, 10, 0]


def test_long_class_value_is_read_again_after_a_change() -> None:
    document: Final[Document] = parse(f'<ol class="{_PAD}hit"><li></ol>')
    before: Final[int] = len(document.select(".hit li"))
    document.select("ol")[0].attrs["class"] = _PAD
    assert (before, len(document.select(".hit li"))) == (1, 0)


def test_selector_after_editing_recreated_classes_scales_linearly(work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], list[Element]]:
        document = parse(f'<p><b class="{_PAD}">x{"<p>x" * size}')
        Query(document)("b").add_class("user")
        return partial(document.select, ".ad, .ads, .banner, .promo, .user")

    work_steps.assert_linear(build, (500, 4000))


def _long_class_recreated(size: int) -> Document:
    return parse(f'<ul><li><u class="{"w " * size}">{"<li>v" * size}')


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param(".hit li", id="descendant"),
        pytest.param(".hit > li", id="child"),
        pytest.param("ol.hit li", id="compound"),
        pytest.param("[class~=hit] li", id="include"),
        pytest.param("[class*=hitx] li", id="substring"),
        pytest.param("[class*='w w x'] li", id="self-overlapping-substring"),
    ],
)
def test_long_value_above_many_candidates_matches_in_linear_time(selector: str, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda size: partial(_long_class_above(size).select, selector), (250, 1000))


def _long_class_above(size: int) -> Document:
    return parse(f'<ol class="{"w " * size}">{"<li>" * size}')


@pytest.mark.parametrize("operation", ["select_one", "remove", "prune", "strip_tags"])
def test_long_value_above_many_candidates_edits_in_linear_time(operation: str, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda size: partial(getattr(_long_class_above(size), operation), ".hit li:not(.hit)"), (250, 1000)
    )


def test_long_value_filter_over_many_candidates_in_linear_time(work_steps: WorkSteps) -> None:
    def filtered(size: int) -> Callable[[], object]:
        return partial(Query(_long_class_above(size))("li").filter, ".hit li")

    work_steps.assert_linear(filtered, (250, 1000))


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(_long_class_recreated, id="parsed"),
        pytest.param(lambda size: copy.deepcopy(_long_class_recreated(size)), id="copied"),
    ],
)
def test_long_value_shared_by_recreated_elements_matches_in_linear_time(
    build: Callable[[int], Document], work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda size: partial(build(size).select, ".hit"), (250, 1000))


def test_long_value_shared_by_recreated_elements_in_one_test_in_linear_time(work_steps: WorkSteps) -> None:
    def has_hit(size: int) -> Callable[[], object]:
        return partial(_long_class_recreated(size).select("ul")[0].matches, ":has(.hit)")

    work_steps.assert_linear(has_hit, (250, 1000))


def test_closest_under_long_value_in_linear_time(work_steps: WorkSteps) -> None:
    def deepest(size: int) -> Callable[[], object]:
        return partial(parse(f'<section class="{"w " * size}">{"<div>" * size}').select("div")[-1].closest, ".hit *")

    work_steps.assert_linear(deepest, (250, 1000))


# threading.stack_size cannot go below the 2 MiB python.exe reserves on Windows, so there the thread
# reserves its size with CreateThread, as tests/js/test_parser.py does
_SMALL_STACK_THREAD: Final[str] = """\
import sys
import threading


def start(target, size):
    if sys.platform != "win32":
        threading.stack_size(size)
        worker = threading.Thread(target=target)
        worker.start()
        worker.join()
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    thread_main = ctypes.WINFUNCTYPE(wintypes.DWORD, wintypes.LPVOID)
    kernel32.CreateThread.restype = wintypes.HANDLE
    kernel32.CreateThread.argtypes = [
        wintypes.LPVOID, ctypes.c_size_t, thread_main, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID
    ]

    def entry(_):
        target()
        return 0

    stack_size_param_is_a_reservation = 0x10000
    callback = thread_main(entry)
    handle = kernel32.CreateThread(None, size, callback, None, stack_size_param_is_a_reservation, None)
    kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)


"""


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param(
            "n = 6_144\n"
            'document = parse_xml("<s>" * n + "<t/>" + "</s>" * n)\n'
            'call = lambda: document.select(" > ".join(["s"] * n + ["t"]))\n',
            id="child",
        ),
        pytest.param(
            "n = 6_144\n"
            'document = parse_xml("<r>" + "<s/>" * n + "<t/></r>")\n'
            'call = lambda: document.select(" ~ ".join(["s"] * n + ["t"]))\n',
            id="general-sibling",
        ),
        pytest.param(
            "n = 6_144\n"
            'document = parse_xml("<s>" * n + "<t/>" + "</s>" * n)\n'
            'call = lambda: document.select(" ".join(["s"] * n + ["t"]))\n',
            id="descendant-deep-tree",
        ),
        pytest.param(
            "n = 6_144\n"
            'document = parse_xml("<r>" + "<u>" * 600 + "</u>" * 600 + "<s/>" * n + "<t/></r>")\n'
            'call = lambda: document.select("r " + " ~ ".join(["s"] * n + ["t"]))\n',
            id="general-sibling-deep-tree",
        ),
        pytest.param(
            "n = 6_144\n"
            'document = parse_xml("<r><u/>" + "<s/>" * n + "<t/></r>")\n'
            'call = lambda: document.select("u:has(~ " + " ~ ".join(["s"] * n + ["t"]) + ")")\n',
            id="has-general-sibling",
        ),
        pytest.param(
            "n = 6_144\n"
            'document = parse_xml("<s>" * n + "<t/>" + "</s>" * n)\n'
            'call = lambda: [document.select_one("s:has(" + " ".join(["s"] * (n - 1) + ["t"]) + ")")]\n',
            id="has-descendant-deep-tree",
        ),
        pytest.param(
            'selector = "t"\n'
            "for _ in range(30):\n"
            "    selector = ':is(' + selector + ') > ' + ' > '.join(['s'] * 29)\n"
            'document = parse_xml("<r><s/></r>")\n'
            "call = lambda: document.select(selector)\n",
            id="summed-over-nesting",
        ),
        pytest.param(
            'selector = "p:not(:scope+p~b):has(~" * 68 + "p:has(~p:has(~b" + ")" * 70\n'
            'document = parse("<p>" * 200)\n'
            "call = lambda: document.select(selector)\n",
            id="nested-has-sibling-sweep",
        ),
    ],
)
def test_long_selector_chain_raises_recursion_error_on_a_small_stack(setup: str) -> None:
    code = (
        f"{_SMALL_STACK_THREAD}"
        "from turbohtml import parse, parse_xml\n"
        f"{setup}"
        "outcome = []\n"
        "def run():\n"
        "    try:\n"
        "        outcome.append(len(call()))\n"
        "    except RecursionError as error:\n"
        "        outcome.append(str(error))\n"
        "start(run, 256 * 1024)\n"
        "print(outcome[0])\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # argv is a fixed list, so no shell is involved
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert (result.returncode, "C stack" in result.stdout) == (0, True), result.stderr


def test_lang_inherited_result_is_reused_across_descendants(work_steps: WorkSteps) -> None:
    def query(depth: int) -> Callable[[], object]:
        return partial(parse(f"<div lang=en>{'<div>' * depth}<p>").select, ":lang(*-z)")

    work_steps.assert_linear(query, (50, 150))


@pytest.mark.parametrize(
    "children",
    [pytest.param("<p>" * 400, id="flat"), pytest.param("<section><p></p></section>" * 200, id="nested")],
)
def test_lang_long_ranges_filter_once_per_declaration(children: str, work_steps: WorkSteps) -> None:
    selector = f":lang({','.join(['*-z'] * 200)})"
    tag = f"en{'-b1' * 200}"

    def query(html: str) -> Callable[[], object]:
        return partial(parse(html).select, selector)

    work_steps.assert_within(
        query(f"<div lang={tag}>{children}</div>"), query(f"<div lang={tag}></div>{children}"), factor=2
    )


def test_lang_inherited_mismatch_past_memo_threshold() -> None:
    document = parse(f"<div lang=fr>{'<div>' * 50}<p>")
    assert len(document.select("p:lang(fr)")) == 1
    assert document.select("p:lang(en)") == []


@pytest.mark.parametrize("renewing", [":lang(en)", ":empty"])
def test_select_memo_allowance_survives_a_later_renewing_store(renewing: str) -> None:
    # 2,000 class tests on 1,000 long class values fill the query memo before the deep element or the comment run
    # stores its :lang() or :empty answer
    classes = "".join(f'<i class="{"z" * 300}{index}"></i>' for index in range(1000))
    document = parse(f"{'<div>' * 40}{classes}<b>{'<!---->' * 40}</b>")
    selector = ",".join([*(f".a{index}" for index in range(2000)), renewing])
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        document.select(selector)


def test_select_lang_past_the_query_memo_limit() -> None:
    # 42 :lang() alternatives keep an answer for each of 40,000 elements nested past the walk threshold: more answers
    # than the query memo holds
    document = parse(f"{'<div>' * 40}{'<p></p>' * 40_000}")
    assert document.select(",".join(f":lang(l{index})" for index in range(42))) == []


def test_select_memo_allowance_holds_when_an_empty_store_crosses_the_limit() -> None:
    # 63 class tests on 25,063 long class values overflow the query memo; with 63 values before the first :empty
    # answer, that answer is the store that crosses the limit, and the class answers it drops still count
    classes = "".join(f'<i class="{"z" * 300}p{index}"></i>' for index in range(63))
    elements = "".join(f'<i class="{"z" * 300}{index}">{"<!---->" * 33}</i>' for index in range(25_000))
    document = parse(f"{classes}{elements}")
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        document.select(",".join([*(f".a{index}" for index in range(63)), ":empty"]))


def test_select_lang_past_the_query_memo_limit_keeps_a_few_class_answers() -> None:
    # the :lang() answers fill the query memo, and the few long class values before and after them fit it by themselves
    classes = "".join(f'<i class="{"z" * 300}{index}"></i>' for index in range(20))
    document = parse(f"{classes}{'<div>' * 40}{'<p></p>' * 40_000}{classes}")
    assert document.select(",".join([*(f":lang(l{index})" for index in range(42)), ".a0"])) == []


def test_short_nested_sibling_selector_fits_on_a_small_stack() -> None:
    code = (
        f"{_SMALL_STACK_THREAD}"
        "from turbohtml import parse\n"
        'selector = "p:has(+" * 20 + "b" + ")" * 20\n'
        'document = parse("<p></p>" * 20 + "<b></b>")\n'
        "start(lambda: print(len(document.select(selector))), 128 * 1024)\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed interpreter and input
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert (result.returncode, result.stdout.strip()) == (0, "1"), result.stderr


def test_long_selector_chain_cached_on_a_large_stack_raises_on_a_small_one() -> None:
    code = (
        f"{_SMALL_STACK_THREAD}"
        "from turbohtml import parse_xml\n"
        "document = parse_xml('<s>' * 1000 + '<t/>' + '</s>' * 1000)\n"
        "selector = ' > '.join(['s'] * 1000 + ['t'])\n"
        "print(len(document.select(selector)))\n"
        "outcome = []\n"
        "def run():\n"
        "    try:\n"
        "        outcome.append(len(document.select(selector)))\n"
        "    except RecursionError as error:\n"
        "        outcome.append(str(error))\n"
        "start(run, 256 * 1024)\n"
        "print(outcome[0])\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # argv is a fixed list, so no shell is involved
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert (result.returncode, result.stdout.startswith("1\n"), "C stack" in result.stdout) == (0, True, True), (
        result.stderr
    )


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        pytest.param(" > ".join(["s"] * 199 + ["t"]), ["t"], id="chain"),
        pytest.param(f"{' > '.join(['s'] * 199 + ['t'])}, t:first-child", ["t"], id="shorter-alternative-after"),
        pytest.param(f":is({' > '.join(['s'] * 199)}) > t:is(t)", ["t"], id="shorter-nested-list-after"),
    ],
)
def test_long_selector_chain_matches_when_the_stack_holds_it(selector: str, expected: list[str]) -> None:
    document = parse_xml(f"{'<s>' * 199}<t/>{'</s>' * 199}")
    assert [element.tag for element in document.select(selector)] == expected


def test_select_long_values_nested() -> None:
    document: Final[Document] = _long_values_nested(300)
    assert len(document.select(f'group[pad~="{"x" * 262}"] group')) == 299
    assert document.select('group[pad~="zz"] group') == []


def _long_values_nested(groups: int) -> Document:
    # nested groups with long attribute values, each memoized under its buffer; a group's ancestors are tested again
    # under each descendant, so later lookups hit the memoized values
    pad: Final[str] = "x" * 262
    parts: list[str] = []
    sequence = 1
    while sum(part.startswith("<group") for part in parts) < groups:
        sequence += 1
        parts.append(f'<group pad="{pad}">' if sequence * 0x61C88647 % 2**32 < 2**29 else "<!---->")
    return parse_xml(f"<r>{''.join(parts)}{'</group>' * groups}</r>")


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        pytest.param("", ["d"], id="comments-only"),
        pytest.param(" \n", ["d"], id="blank-text"),
        pytest.param("x", [], id="text"),
        pytest.param("<b></b>", [], id="element"),
    ],
)
def test_empty_after_a_long_comment_run(tail: str, expected: list[str]) -> None:
    document = parse(f"<div id=d>{'<!---->' * 40}{tail}</div>")
    assert [node.attrs["id"] for node in document.select("div:empty")] == expected


def test_matches_bounds_repeated_scoped_sibling_walks() -> None:
    node = parse_xml(f"<r>{'<li/>' * 50000}</r>").select("li")[0]
    with pytest.raises(ValueError, match=r"selector query exceeds (memo|walk) allowance"):
        node.matches(f"li{':has(~ li:nth-child(49999 of :scope ~ li))' * 1200}")


def test_select_scoped_sibling_predicate_keeps_valid_results() -> None:
    document = parse("<p>" * 32000)
    assert len(document.select(":has(~ p:not(:scope ~ p ~ p ~ .y))")) == 31999


def test_query_closest_has_reuses_descendant_results(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda size: partial(
            Query(parse(f"{'<div>' * size}<span class=title></span>{'</div>' * size}").select("div")).closest,
            "div:has(.title)",
        ),
        (100, 400),
    )


def test_query_filter_has_reuses_descendant_results(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda size: partial(
            Query(parse(f"{'<div>' * size}<span class=title></span>{'</div>' * size}").select("div")).filter,
            "div:has(.title)",
        ),
        (100, 400),
    )


def test_element_closest_has_reuses_descendant_results(work_steps: WorkSteps) -> None:
    def lookup(size: int) -> Callable[[], None]:
        span = parse(f"{'<div>' * size}<span></span>{'</div>' * size}").select_one("span")
        assert span is not None

        def call() -> None:
            assert span.closest("div:has(.title)") is None

        return call

    work_steps.assert_linear(lookup, (100, 400))


def test_query_has_returns_matching_ancestors() -> None:
    document = parse("<div id=outer><div id=inner><span class=title></span></div></div>")
    assert [node.attrs["id"] for node in Query(document.select("div")).filter("div:has(.title)")] == ["outer", "inner"]
    assert [node.attrs["id"] for node in Query(document.select("div")).closest("div:has(.title)")] == ["outer", "inner"]


def test_matches_bounds_repeated_sibling_checks() -> None:
    count = 3000
    document = parse_xml(f"<r><div/>{'<span/>' * count}</r>")
    selector = f"div{':has(~ span:last-child)' * count}:has(~ absent)"
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        document.select("div")[0].matches(selector)


def test_select_bounds_repeated_sibling_checks() -> None:
    count = 3000
    document = parse_xml(f"<r><div/>{'<span/>' * count}</r>")
    selector = f"div{':has(~ span:last-child)' * count}:has(~ absent)"
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        document.select(selector)


@pytest.mark.parametrize(
    "query", [pytest.param(Document.select, id="select"), pytest.param(Document.select_one, id="select_one")]
)
@pytest.mark.parametrize("subject", ["b", "*"])  # the element index serves b; * walks the tree
def test_select_stops_once_the_sibling_memo_fills(
    work_steps: WorkSteps,
    query_memo_limit: Callable[[int], None],
    query: Callable[[Document, str], object],
    subject: str,
) -> None:  # pragma: no cover  # C coverage builds only
    # the four nested <b> take over the records of each alternative, so each outer <b> past the first 32 stores one
    # sibling answer per alternative and the 2**15 memo fills near the 400th; past it every remaining <b> would walk
    # all its siblings once per alternative
    query_memo_limit(1 << 15)
    selector = ",".join(f"a{index} ~ {subject}" for index in range(64))
    work_steps.assert_within(
        partial(_query_over_memo, query, _indexed_run(1200), selector),
        partial(_query_over_memo, query, _indexed_run(600), selector),
        factor=1.5,
    )


def _query_over_memo(query: Callable[[Document, str], object], document: Document, selector: str) -> None:
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        query(document, selector)


def _indexed_run(count: int) -> Document:
    document = parse(f"<main>{_NESTED_B * count}</main>")
    document.select("p")  # builds the element index, which select_one() reads only once built
    return document


def test_query_memo_limit_rejects_a_negative_size(
    query_memo_limit: Callable[[int], None],
) -> None:  # pragma: no cover  # C coverage builds only
    with pytest.raises(OverflowError):
        query_memo_limit(-1)


@pytest.mark.parametrize(
    ("selector", "item"),
    [
        pytest.param("a{index} ~ b", "<b></b>", id="general-sibling"),
        pytest.param(":is(a{index} ~ b)", "<b></b>", id="is"),
        pytest.param("b:has(~ a{index})", "<b></b>", id="has"),
        pytest.param("a{index} ~ b", f"<b></b>{'<c></c>' * 32}", id="general-sibling-gaps"),
        pytest.param("a{index} ~ b", "<b><b></b></b>", id="general-sibling-nested"),
    ],
)
def test_select_answers_many_sibling_alternatives(work_steps: WorkSteps, selector: str, item: str) -> None:
    # the records of each alternative serve the walks in document order, where an answer per sibling and alternative
    # would fill the memo near the 3,200th <b>
    alternatives = ",".join(selector.format(index=index) for index in range(500))

    def build(count: int) -> Callable[[], list[Element]]:
        return partial(parse(f"<main><a499></a499>{item * count}<a499></a499></main>").select, alternatives)

    assert len(build(1000)()) == 1000
    work_steps.assert_linear(build, (1000, 4000))


def test_select_has_later_sibling_walks_past_a_matching_anchor() -> None:
    # each walk starts where the last one matched, so the record of that walk cannot answer
    main = parse(f"<main>{'<b></b>' * 40}<i></i></main>").select_one("main")
    assert isinstance(main, Element)
    assert main.select("b:has(~ b)") == main.find_all("b")[:-1]


def test_matches_bounds_repeated_has_subtree_walks() -> None:
    node = parse(f"<div>{'<span></span>' * 10000}</div>").select_one("div")
    assert isinstance(node, Element)
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        node.matches(f"div{':has(span:last-child)' * 1000}")


def test_matches_bounds_repeated_has_sibling_fallback_walks() -> None:
    node = parse_xml(f'<r><div/>gap{"<span/>" * 9998}<span class="x"/><span class="y"/></r>').select("div")[0]
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        node.matches(f"div{':has(~ span.x + span.y)' * 1000}")


def test_select_bounds_repeated_has_descendant_walks() -> None:
    document = parse(f"{'<section>' * 40}<div>{'<span></span>' * 9999}<span class=x></span></div>")
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        document.select(f"div{':has(span.x)' * 1000}")


def test_select_bounds_repeated_has_sibling_levels() -> None:
    document = parse(f"<main>{'<div></div><span></span>' * 4999}<div></div><span class=x></span></main>")
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        document.select(f"main{':has(> div + span.x)' * 1000}")


@pytest.mark.parametrize("suffix", ["", ", body"])
def test_element_closest_bounds_repeated_has_walks(suffix: str) -> None:
    document = parse(f"<div>{'<span></span>' * 10000}</div>")
    selector = f"div{':has(span:last-child)' * 1000}{suffix}"
    with pytest.raises(ValueError, match="selector query exceeds memo allowance"):
        document.select("span")[5].closest(selector)


def test_select_one_reports_invalid_selector_after_long_walk() -> None:
    document = parse("<p>" * 100)
    assert document.select_one("aside") is None
    with pytest.raises(SelectorSyntaxError):
        document.select_one("[")


def test_select_one_class_after_indexed_search() -> None:
    document = parse(f"{'<p></p>' * 100}<b class=target>first</b><b class=target>last</b>")
    assert len(document.select("b")) == 2
    match = document.select_one(".target")
    assert match is not None
    assert match.text == "first"


def test_query_closest_has_memoizes_short_climbs(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda size: partial(Query(parse(f"{'<div>' * 28}{'<p></p>' * size}").select("p")).closest, "div:has(img)"),
        (500, 2000),
    )


def test_query_closest_has_returns_shared_ancestor() -> None:
    document = parse("<div id=outer><p></p><p></p></div>")
    assert [node.attrs["id"] for node in Query(document.select("p")).closest("div:has(p)")] == ["outer"]


def test_query_closest_flat_xml_tags_avoid_memo_allocation() -> None:
    tracemalloc = pytest.importorskip("tracemalloc")
    query = Query(parse_xml(f"<r>{'<d/>' * 50000}</r>").select("d"))
    tracemalloc.start()
    try:
        assert list(query.closest("x")) == []
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1024 * 1024


def test_select_bounds_nth_count_maps_before_direct_fallback() -> None:
    code = (
        "from turbohtml import parse\n"
        "from turbohtml.query import Query\n"
        "document = parse('<p>' * 7999 + '<p>x')\n"
        "selector = ':nth-child(1 of :has(a))' + ',:nth-child(2 of *)' * 1200\n"
        "missing = ':nth-child(1 of :has(a))' + ',:nth-child(999999 of *)' * 1200\n"
        "nodes = document.select('p')\n"
        "calls = (lambda: document.select(selector), lambda: document.select_one(missing),\n"
        "         lambda: nodes[-1].matches(missing), lambda: nodes[-1].closest(missing),\n"
        "         lambda: Query(nodes).filter(missing),\n"
        "         lambda: Query([document, parse('<p>')]).find(missing),\n"
        "         lambda: Query(nodes[-2:]).closest(missing),\n"
        "         lambda: Query(nodes[-2:]).closest(':scope' + missing),\n"
        "         lambda: Query([nodes[-1].children[0]]).closest(':scope' + missing),\n"
        "         lambda: document.prune(missing), lambda: document.remove(missing))\n"
        "for call in calls:\n"
        "    try:\n"
        "        call()\n"
        "    except ValueError as error:\n"
        "        print(error)\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # argv is a fixed list, so no shell is involved
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert (result.returncode, result.stdout.splitlines()) == (
        0,
        ["selector query exceeds memo allowance"] * 11,
    ), result.stderr


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        pytest.param(":disabled", "input", id="disabled"),
        pytest.param(":enabled", "missing", id="enabled"),
        pytest.param(":read-only", "input", id="read-only"),
        pytest.param(":read-write", "missing", id="read-write"),
    ],
)
def test_query_closest_state_pseudo_has_legend_memo(selector: str, expected: str) -> None:
    document = parse("<fieldset disabled><div><input></div></fieldset>")
    assert list(Query(document.select("input")).closest(selector)) == document.select(expected)


def test_query_closest_disabled_legend() -> None:
    code = (
        "from turbohtml import parse\n"
        "from turbohtml.query import Query\n"
        "document = parse('<fieldset disabled><legend><input></legend></fieldset>')\n"
        "print([element.tag for element in Query(document.select('*')).closest(':disabled')])\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed argv
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=10, check=False
    )
    assert (result.returncode, result.stdout.strip()) == (0, "['fieldset']"), result.stderr


def test_query_closest_nth_child_reuses_positions(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda size: partial(
            Query(parse(f"<div>{'<p><b></b></p>' * size}</div>").select("b")).closest, "p:nth-child(-n+3)"
        ),
        (250, 1000),
    )


def test_has_sibling_sweep_bounds_nested_negation() -> None:
    document = parse(f"<div>{'<p></p>' * 100}</div>")
    assert document.select(":has(~ p:not(:scope + p + p ~ p):not(p:scope ~ p))") == []


def test_css_path_skips_long_id_and_limits_names_after_anchor() -> None:
    name = "a" * 1024
    document = parse(f'<div id="{name}"><x-p id="{name}x"><p></p></x-p></div>')
    custom = document.select("x-p")[0]
    assert custom.css_path() == f"#{name} > *:nth-child(1)"
    assert document.select(custom.css_path()) == [custom]
    paragraph = document.select("p")[0]
    assert paragraph.css_path() == f"#{name} > *:nth-child(1) > p"
    assert document.select(paragraph.css_path()) == [paragraph]


def test_long_xml_names_use_positional_steps() -> None:
    name = "a" * 1025
    document = parse_xml(f"<{name}><b/>x<{name}/></{name}>")
    element = document.select("*")[-1]
    assert element.css_path() == ":root:nth-child(1) > *:nth-child(2)"
    assert element.xpath_path() == "/*[1]/*[2]"
    assert document.select(element.css_path()) == [element]
    assert document.xpath(element.xpath_path()) == [element]


def test_paths_name_deeply_nested_standard_tags() -> None:
    paragraph = parse(f"{'<section>' * 200}<p></p>").select("p")[0]
    assert paragraph.css_path() == f"html > body > {'section > ' * 200}p"
    assert paragraph.xpath_path() == f"/html/body/{'section/' * 200}p"


@pytest.mark.parametrize(
    ("kinds", "matching", "missing", "count"),
    [
        pytest.param(("<g/>",), "g:has(~ h)", "g:has(~ x)", 300, id="every-sibling-an-anchor"),
        # a nested argument memoizes every sibling; with every other sibling an anchor, each later anchor starts by
        # looking up its next sibling, whose answer the stride past the run placed
        pytest.param(("<k/>", "<g/>"), "g:has(~ :is(h))", "g:has(~ :is(x))", 150, id="lookups-past-the-run"),
    ],
)
def test_select_sibling_has_past_probe_run_limit(
    kinds: tuple[str, ...], matching: str, missing: str, count: int
) -> None:
    document: Final[Document] = _siblings_sequence_clustered(300, kinds)
    assert len(document.select(matching)) == count
    assert document.select(missing) == []


def _siblings_sequence_clustered(siblings: int, kinds: tuple[str, ...]) -> Document:
    # each sibling's :has() answer is memoized under its sequence, and these sequences hash into the lowest eighth of
    # the memo's home slots, so the entries form one probe run past the fast run limit
    parts: list[str] = []
    placed = 0
    sequence = 1
    while placed < siblings:
        sequence += 1
        clustered = sequence * 0x61C88647 % 2**32 < 2**29
        parts.append(kinds[placed % len(kinds)] if clustered else "<!---->")
        placed += clustered
    return parse_xml(f"<r>{''.join(parts)}<h/></r>")


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param("div:has(figure p)", id="descendant"),
        pytest.param("div:has(:is(figure p))", id="nested-is"),
        pytest.param("div:has(figure > p)", id="child"),
    ],
)
def test_has_descendant_chain_reuses_subtree_results(selector: str, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda size: partial(parse(f"{'<div>' * size}<figure><p></p></figure>{'</div>' * size}").select, selector),
        (100, 400),
    )


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param("div:has(figure p)", id="descendant"),
        pytest.param("div:has(:is(figure p))", id="nested-is"),
        pytest.param("div:has(figure > p)", id="child"),
    ],
)
def test_has_descendant_chain_matches_ancestors(selector: str) -> None:
    document = parse("<div id=outer><div id=inner><figure><p></p></figure></div></div>")
    assert [node.attrs["id"] for node in document.select(selector)] == ["outer", "inner"]


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<b></b><c><div id=x><d></d></div></c>", [], id="chain-outside"),
        pytest.param("<div id=x><b></b><c><d></d></c></div>", ["x"], id="chain-inside"),
    ],
)
def test_has_sibling_chain_with_descendant_tail_stays_inside_anchor(html: str, expected: list[str]) -> None:
    assert [node.attrs["id"] for node in parse(html).select("div:has(b ~ c d)")] == expected
