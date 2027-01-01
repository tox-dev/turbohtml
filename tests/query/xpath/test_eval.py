from __future__ import annotations

import gc
import random
import re
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # the test runs a fixed command in a subprocess
import sys
import threading
from collections import Counter
from contextlib import suppress
from functools import partial, reduce
from operator import ge, gt, itemgetter, le, lt
from time import process_time
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Protocol, TypeAlias, cast
from weakref import finalize, ref

import pytest

import turbohtml
from turbohtml import Doctype, Document, Element, Text, XPath, XPathString, parse, parse_fragment, parse_xml
from turbohtml.clean import sanitize
from turbohtml.convert import css_to_xpath
from turbohtml.etree import fragment_fromstring
from turbohtml.query import XPathDepthError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from types import ModuleType, SimpleNamespace

    from traced_bytes import PeakBytes
    from work_steps import WorkSteps

    # how user code annotates what it binds: each member must pass where the stubs take extensions or variables
    NodeExtensions: TypeAlias = (
        dict[tuple[str | None, str], Callable[[SimpleNamespace], Element]]
        | dict[tuple[str | None, str], Callable[[SimpleNamespace], list[Element]]]
        | dict[tuple[str | None, str], Callable[[SimpleNamespace], turbohtml.Node]]
        | dict[tuple[str | None, str], Callable[[SimpleNamespace], Iterable[turbohtml.Node]]]
    )
    NodeVariable: TypeAlias = Element | list[Element] | turbohtml.Node | Iterable[turbohtml.Node]


XPathResult: TypeAlias = "Sequence[turbohtml.Node | str | float] | float | bool | str"
XPathValue: TypeAlias = "str | float | bool | turbohtml.Node | Iterable[turbohtml.Node]"
XPathExtensions: TypeAlias = "dict[tuple[str | None, str], Callable[[SimpleNamespace], XPathValue]]"


def node_list(result: XPathResult) -> Sequence[turbohtml.Node | str | float]:
    # The node-set list an expression is expected to return.
    assert isinstance(result, list)
    return result


@pytest.fixture
def doc() -> turbohtml.Node:
    html: Final[str] = (
        "<!doctype html><html><head><title>T</title></head><body>"
        '<div id="d1" class="box"><p>a</p><p class="hi">b</p></div>'
        '<div id="d2"><span>s1</span><span>s2</span></div>'
        "<ul><li>1</li><li>2</li></ul>"
        '<a href="/x">L1</a><a href="/y" rel="next">L2</a>'
        "<input disabled>"
        '<my-widget data-k="v">w</my-widget>'
        "<!-- cmt --></body></html>"
    )
    return turbohtml.parse(html)


_SVG: Final[str] = "http://www.w3.org/2000/svg"
_MATHML: Final[str] = "http://www.w3.org/1998/Math/MathML"
_XHTML: Final[str] = "http://www.w3.org/1999/xhtml"
_XLINK: Final[str] = "http://www.w3.org/1999/xlink"


@pytest.fixture
def ns_doc() -> turbohtml.Node:
    ns_html: str = (
        "<html><body><p id='para'>html</p><svg width='10'><circle r='5'/><rect/></svg>"
        "<math><mi>x</mi></math></body></html>"
    )
    return turbohtml.parse(ns_html)


def test_descendant_name(doc: turbohtml.Node) -> None:
    assert tags(doc.xpath("//p")) == ["p", "p"]


def tags(result: XPathResult) -> list[str]:
    return [node.tag for node in node_list(result) if isinstance(node, Element)]


def test_descendant_wildcard_is_elements_only(doc: turbohtml.Node) -> None:
    assert tags(doc.xpath("//div/*")) == ["p", "p", "span", "span"]


@pytest.mark.parametrize(
    "expr",
    [
        pytest.param("//* or 1", id="descendant-star-or"),
        pytest.param("(* or 1)", id="grouped-star-or"),
    ],
)
def test_operator_after_star_name_test_evaluates(doc: turbohtml.Node, expr: str) -> None:
    # a '*' name test followed by or/and/div/mod is a boolean/arithmetic operator, not a syntax error
    assert doc.xpath(expr) is True


def test_css_has_translation_evaluates(doc: turbohtml.Node) -> None:
    # css_to_xpath emits "descendant::* or descendant::p", which xpath must accept
    assert tags(doc.xpath(css_to_xpath(":has(*, p)"))) == tags(doc.select(":has(*, p)"))


def test_absolute_path(doc: turbohtml.Node) -> None:
    assert tags(doc.xpath("/html/body/div")) == ["div", "div"]


def test_root_node(doc: turbohtml.Node) -> None:
    assert doc.xpath("/") == [doc]


@pytest.mark.parametrize("holder", [pytest.param("fragment", id="fragment"), pytest.param("element", id="element")])
@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("//p", id="descendants"),
        pytest.param("id('x')", id="id"),
    ],
)
def test_absolute_path_outside_a_document_starts_at_its_root(holder: str, expression: str) -> None:
    _, paragraph = _detached_tree(holder)
    assert paragraph.xpath(expression) == [paragraph]


def _detached_tree(holder: str) -> tuple[turbohtml.Node, Element]:
    top: turbohtml.Node = turbohtml.DocumentFragment() if holder == "fragment" else Element("div")
    top.append(Element("div") if holder == "fragment" else Element("span"))
    parent = top.children[0]
    assert isinstance(parent, Element)
    parent.append(Element("p", {"id": "x"}))
    paragraph = parent.children[0]
    assert isinstance(paragraph, Element)
    return top, paragraph


@pytest.mark.parametrize("holder", [pytest.param("fragment", id="fragment"), pytest.param("element", id="element")])
def test_root_outside_a_document_is_the_top_of_the_tree(holder: str) -> None:
    top, paragraph = _detached_tree(holder)
    assert paragraph.xpath("/") == [top]


def test_absolute_path_in_a_parsed_fragment_starts_at_the_fragment() -> None:
    bold = turbohtml.parse_fragment("<p><b>x</b></p>").select_one("b")
    assert bold is not None
    assert tags(bold.xpath("/p")) == ["p"]


def test_node_set_equality_does_not_retain_nested_text_copies() -> None:
    tracing = pytest.importorskip("tracemalloc")
    # Each level adds a character, so no two string-values match, and one character outside the BMP stores every
    # copy of the text at four bytes a character.
    text = f"\N{GRINNING FACE}{'Y' * 100_000}"
    document = parse_xml(f"<root>{'<keyword>X</keyword>' * 16}{'<body>1' * 300}{text}{'</body>' * 300}</root>")
    tracing.start()
    try:
        found = document.xpath("//keyword = //body//*")
        peak = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert found is False
    assert peak < 50 << 20


def test_node_set_equality_compares_deeply_nested_text() -> None:
    opening = "".join(f"<d{level}>" for level in range(30))
    closing = "".join(f"</d{level}>" for level in reversed(range(30)))
    paragraphs = "".join(
        f"{opening}paragraph {index} {'lorem ipsum dolor sit amet ' * 4}{closing}" for index in range(1_000)
    )
    document = parse_xml(f"<root>{'<keyword>absent</keyword>' * 16}{paragraphs}</root>")
    assert document.xpath("//keyword = //*[not(self::keyword)]") is False


def test_node_set_equality_streams_left_values() -> None:
    document = parse_xml(f"<root>{'<keyword>X</keyword>' * 16}{'<body>' * 300}{'Y' * 100000}{'</body>' * 300}</root>")
    assert document.xpath("//body//* = //keyword") is False


def test_node_set_equality_accepts_flat_text_and_early_match() -> None:
    sections = "".join(
        f"<sec><div><p>paragraph {index} {'lorem ipsum dolor ' * 3}</p></div></sec>" for index in range(20_000)
    )
    keyword = f"<keyword>paragraph 1 {'lorem ipsum dolor ' * 3}</keyword>"
    document = parse_xml(f"<root>{keyword * 16}{sections}</root>")
    assert document.xpath("//keyword = //*") is True
    assert document.xpath("//keyword = //sec//p") is True
    document = parse_xml(f"<root>{'<keyword>absent</keyword>' * 16}{sections}</root>")
    assert document.xpath("//keyword = //sec//*") is False
    assert document.xpath("//sec//* = //keyword") is False


def test_large_disjoint_node_sets_compare_unequal() -> None:
    left = "".join(f"<left>l{index}</left>" for index in range(256))
    right = "".join(f"<right>r{index}</right>" for index in range(256))
    document = parse_xml(f"<r>{left}{right}</r>")
    assert document.xpath("//left = //right") is False


def test_node_set_equality_finds_shared_value_after_first_member() -> None:
    left = f"{''.join(f'<left>l{index}</left>' for index in range(15))}<left>shared</left>"
    right = f"<right>shared</right>{''.join(f'<right>r{index}</right>' for index in range(15))}"
    assert parse_xml(f"<r>{left}{right}</r>").xpath("//left = //right") is True


def test_absolute_path_above_a_parsed_fragment_starts_at_the_document_over_it() -> None:
    fragment: Final[Element] = turbohtml.parse_fragment("<p><b>x</b></p>")
    assert fragment.xpath("count(//b/ancestor::node())") == 3  # the p, the fragment, the document it hangs under
    assert fragment.xpath("count(//b/ancestor::node()[/p])") == 2  # from that document /p finds nothing
    document: Final[turbohtml.Node | str | float | None] = fragment.xpath_one("..")
    assert isinstance(document, Document)
    assert tags(document.xpath("//b[/p]")) == ["b"]


def test_regex_predicate_keeps_xpath_walk_memo(work_steps: WorkSteps) -> None:
    expression = "//li[re:test(., '\\d')][preceding-sibling::li[@class='sold']]"

    def build(count: int) -> Callable[[], XPathResult]:
        return partial(parse(f'<li class="sold">0</li>{"<li>1</li>" * count}').xpath, expression)

    work_steps.assert_linear(build, (500, 2000))
    result = build(20)()
    assert isinstance(result, list)
    assert len(result) == 20


@pytest.mark.parametrize(
    ("axis", "expected"),
    [
        pytest.param("ancestor::a", True, id="ancestor"),
        pytest.param("ancestor-or-self::node()", True, id="ancestor-or-self"),
        pytest.param("ancestor-or-self::*", True, id="ancestor-or-self-owner"),
        pytest.param("descendant-or-self::node()", True, id="descendant-or-self"),
        pytest.param("descendant-or-self::*", False, id="descendant-or-self-empty"),
        pytest.param("following::c", True, id="following"),
        pytest.param("preceding::b", True, id="preceding"),
        pytest.param("preceding::missing", False, id="preceding-empty"),
        pytest.param("child::node()", False, id="child"),
        pytest.param("following-sibling::node()", False, id="following-sibling"),
    ],
)
def test_regex_predicate_preserves_attribute_axes(axis: str, *, expected: bool) -> None:
    document = parse_xml('<r><b/><a x="x"><c/></a><b/></r>')
    assert document.xpath(f"boolean(/r/a[re:test(@x, 'x')]/@x/{axis})") is expected


@pytest.mark.parametrize(
    ("axis", "expected"),
    [
        pytest.param("descendant::c", True, id="descendant"),
        pytest.param("descendant-or-self::*", True, id="descendant-or-self"),
        pytest.param("preceding-sibling::b", True, id="preceding-sibling"),
        pytest.param("preceding-sibling::missing", False, id="preceding-sibling-empty"),
        pytest.param("preceding::b", True, id="preceding"),
        pytest.param("preceding::missing", False, id="preceding-empty"),
    ],
)
def test_regex_predicate_preserves_element_axes(axis: str, *, expected: bool) -> None:
    document = parse_xml('<r><b/><b/><a x="x"><c/></a><b/></r>')
    assert document.xpath(f"boolean(/r/a[re:test(@x, 'x')]/{axis})") is expected


def test_regex_predicate_releases_nested_callback_frames() -> None:
    calls: list[int] = []

    def callback(_context: SimpleNamespace) -> bool:
        calls.append(1)
        return True

    expression = f"{'self::node()[' * 12}concat(//li, ext()) != '' and matches('x', 'x') and ext(){']' * 12}"
    document = parse_xml("<r><li>a</li></r>")
    assert document.xpath(f"boolean(/r[{expression}])", extensions={(None, "ext"): callback}) is True
    assert len(calls) == 2


def test_repeated_union_ranks_detached_roots() -> None:
    document = parse_xml("<r><g><a/><b/></g><g><a/><b/></g></r>")
    groups = document.select("g")
    first = groups[0].select("a, b")
    second = groups[1].select("a, b")
    groups[0].extract()
    groups[1].extract()
    assert (
        document.xpath("count($first | $first) + count($second | $second)", first=first[::-1], second=second[::-1]) == 4
    )


def test_union_condition_stops_after_first_matching_operand(work_steps: WorkSteps) -> None:
    document = parse("<p>" * 2000)
    union = "//p[preceding-sibling::p | following-sibling::p]"
    control = "//p[preceding-sibling::p or following-sibling::p]"
    work_steps.assert_within(partial(document.xpath, union), partial(document.xpath, control), factor=3)
    assert len(node_list(document.xpath(union))) == 2000
    middle = parse("<p/><p/><p/>").select("p")[1]
    assert middle.xpath("count(preceding-sibling::p | following-sibling::p)") == 2


def test_union_predicate_rejects_non_node_set_left_operand() -> None:
    with pytest.raises(TypeError, match="a union of non-node-sets"):
        parse("<p>x").xpath("//p[1 | //p]")


@pytest.mark.parametrize("repetitions", [1000, 2000])
def test_xpath_index_memory_reuses_identical_steps(repetitions: int) -> None:
    document = parse("<p>" * 5000)
    expression = f"//p[{' or '.join(['preceding::q'] * repetitions)}]"
    assert document.xpath(expression) == []


def test_xpath_index_memory_keeps_distinct_steps_separate() -> None:
    document = parse_xml("<r><q/><p/><q/></r>")
    assert tags(document.xpath("//p[preceding::r or preceding::q]")) == ["p"]
    assert tags(document.xpath("//p[preceding::r or following::q]")) == ["p"]
    assert tags(document.xpath("//p[preceding::longer or preceding::q]")) == ["p"]
    assert tags(document.xpath("//p[preceding::* or preceding::q]")) == ["p"]
    assert tags(document.xpath("//p[ancestor::r or preceding::q]")) == ["p"]
    assert tags(document.xpath("//p[preceding::q and /]")) == ["p"]
    assert tags(document.xpath("//p[preceding::* and following::* and preceding::*]")) == ["p"]


def test_xpath_index_memory_distinct_names_do_not_share_results() -> None:
    document = parse_xml("<r><q/><p/></r>")
    names = [f"{'n' * (1 + index % 5)}{index}" for index in range(1000)]
    steps = [
        step
        for name in names
        for step in (f"preceding::{name}", f"following::{name}", f"preceding::processing-instruction('{name}')")
    ]
    assert tags(document.xpath(f"//p[{' or '.join(steps)} or preceding::q]")) == ["p"]


@pytest.mark.parametrize(
    "step",
    [
        pytest.param("preceding::q{}", id="preceding"),
        pytest.param("following::q{}", id="following"),
        pytest.param("preceding::*[@q{}]", id="predicated"),
    ],
)
def test_xpath_index_memory_limit_from_distinct_steps(step: str) -> None:
    document = parse("<p>" * 5000)
    expression = f"//p[{' or '.join(step.format(index) for index in range(1000))}]"
    with pytest.raises(ValueError, match="index memory limit"):
        document.xpath(expression)


def test_xpath_index_memory_limit_from_positional_steps(pointer_scale: int) -> None:
    document = parse("<p>" * 5000)
    expression = f"//p[{' or '.join(f'ancestor::q[@id={index}][2]' for index in range(1000 * pointer_scale))}]"
    with pytest.raises(ValueError, match="index memory limit"):
        document.xpath(expression)


def test_xpath_index_memory_allows_large_simple_query() -> None:
    document = parse("<p><a></a></p>" * 1050000)
    assert len(node_list(document.xpath("//p[preceding::a or following::b]"))) == 1049999
    assert len(node_list(document.xpath("//p[preceding::a][following::a]"))) == 1049998


def test_xpath_index_memory_scales_with_distinct_steps() -> None:
    document = parse("<p><a></a></p>" * 60000)
    expression = "count(//p[following::n0 or preceding::n1 or following::n2 or preceding::n3 or preceding::a])"
    assert document.xpath(expression) == 59999


@pytest.mark.parametrize("count", [100, 150, 200, 300, 400])
def test_fragment_predicates_index_each_tree(count: int) -> None:
    fragment = fragment_fromstring("<b></b>" * count, create_parent=True)
    assert fragment.xpath("concat(count(//b[//b]), ' ', count(//b))") == f"{count} {count}"


def test_indexed_predicate_spans_detached_trees() -> None:
    document = parse_xml("<r><d/><d/><d/><x><d/><d/><d/></x></r>")
    detached = document.select("x")[0]
    detached.extract()
    roots = [document.select("r")[0], detached]
    assert document.xpath("$roots[boolean(descendant::d)]", roots=roots) == roots


def test_positional_lookup_in_each_detached_tree() -> None:
    document = parse_xml("<r><x><d/><d/></x><x><d/></x><x><d/><d/></x></r>")
    roots = document.select("x")
    for root in roots:
        root.extract()
    assert document.xpath("count($roots[descendant::d[2]])", roots=roots) == 2


def test_positional_index_of_document_then_detached_tree() -> None:
    # the document's walks outgrow it, so its later tests read an index, and the detached tree then needs one of its own
    document = parse_xml(f"<r>{'<d><e/>' * 64}{'</d>' * 64}<o>{'<d><e/>' * 4}{'</d>' * 4}</o></r>")
    other = document.select("o")[0]
    other.extract()
    assert document.xpath("count(//d[descendant::e[2]]) + count($other//d[descendant::e[2]])", other=other) == 66


def test_positional_index_lookup_across_many_detached_trees(work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], object]:
        document: Final[Document] = parse_xml(f"<r>{'<x><d/><d/></x>' * size}</r>")
        roots = document.select("x")
        for root in roots:
            root.extract()
        return partial(document.xpath, "count($roots[descendant::d[2]])", roots=roots)

    assert build(64)() == 64
    work_steps.assert_linear(build, (4000, 16000))


def test_deep_predicate_index_lookup_stays_bounded(work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], object]:
        return partial(parse_xml(f"<r>{'<d><e/>' * size}{'</d>' * size}</r>").xpath, "count(//d[descendant::e[2]])")

    assert build(64)() == 63
    work_steps.assert_linear(build, (16000, 64000))


def test_many_indexed_xpath_steps_do_not_scan_prior_steps(work_steps: WorkSteps) -> None:
    document = parse("<p>" * 1500)
    split = f"//p[{' or '.join(['descendant::q'] * 100)}]"
    joined = f"//p[{' or '.join(['descendant::q'] * 4000)}]"
    assert document.xpath(split) == []
    assert document.xpath(joined) == []
    work_steps.assert_within(
        partial(document.xpath, joined), lambda: [document.xpath(split) for _ in range(40)], factor=5
    )


def test_nested_positional_overlap_shares_evaluation_limit() -> None:
    document = parse("<p>" * 1000)
    with pytest.raises(ValueError, match="10,000,000 nodes"):
        document.xpath("//p[count(following::p/following::p[position() = @k]) > 0]")


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("//a[@id = /r/@main]/@id", ["2"], id="document"),
        pytest.param("descendant::a[/r][@id = /r/@main]/@id", ["2"], id="relative-outer-path"),
        pytest.param("(//a)[/r/@main = @id]/@id", ["2"], id="filter"),
        pytest.param("//a[/r/@main = @id][not(/k)][/r or other()]/@id", ["2"], id="extension-not-called"),
        pytest.param("$other/a[@id = /@main][/k]/@id", ["1"], id="variable"),
        pytest.param("(//a | $other)[/k]/@main", ["1"], id="union-with-variable"),
        pytest.param("//a[/r][$other/a[/k][not(/r)]][/r][not(/k)]/@id", ["1", "2"], id="variable-between"),
        pytest.param("//a[/r][other()/a[/k][not(/r)]][/r][not(/k)]/@id", ["1", "2"], id="extension-between"),
        pytest.param("//a[id('2')][other()/a[id('1')]]/@id", ["1", "2"], id="id"),
    ],
)
def test_absolute_path_in_a_predicate_starts_at_its_context_root(expression: str, expected: list[str]) -> None:
    document, detached = _two_roots()

    def other(_context: SimpleNamespace) -> list[Element]:
        return [detached]

    result = document.xpath(expression, other=[detached], extensions={(None, "other"): other})
    assert result == expected


def _two_roots() -> tuple[Document, Element]:
    document: Final[Document] = parse_xml(
        "<r main='2'><a id='1'><a id='2'/></a><top main='1'><a id='1'/><k/></top></r>"
    )
    detached: Final[Element] = one(document, "//top")
    detached.extract()
    return document, detached


def one(node: turbohtml.Node, expr: str) -> Element:
    # The single Element an expression is expected to select.
    result = node.xpath_one(expr)
    assert isinstance(result, Element)
    return result


def test_absolute_path_follows_a_context_node_moved_mid_evaluation() -> None:
    document, detached = _two_roots()

    def adopt(context: SimpleNamespace) -> bool:
        if context.context_node.attrs["id"] == "2":
            detached.append(context.context_node)
        return True

    assert document.xpath("//a[/r][adopt()][/r]/@id", extensions={(None, "adopt"): adopt}) == ["1"]


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("count(//e[/e/@main = @id])", id="comparison"),
        pytest.param("count(//e[/x = @id and unused()])", id="extension-not-called"),
    ],
)
def test_absolute_path_in_a_predicate_over_a_deep_tree_stays_linear(expression: str, work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], XPathResult]:
        document: Final[Document] = parse_xml("<e>" * size + "</e>" * size)
        return lambda: document.xpath(expression, extensions={(None, "unused"): lambda _context: True})

    work_steps.assert_linear(build, (1000, 4000))


@pytest.mark.parametrize(
    ("expression", "extensions"),
    [
        pytest.param("count(//e[$other and /e/@main = @id])", None, id="variable-first"),
        pytest.param(
            "count(//e[$other and /e/@main = @id])",
            {(None, "unused"): lambda _context: True},
            id="variable-first-with-extensions",
        ),
        pytest.param(
            "count(//e[unused() and /e/@main = @id])", {(None, "unused"): lambda _context: True}, id="extension-first"
        ),
    ],
)
def test_absolute_path_after_a_variable_or_extension_over_a_deep_tree_stays_linear(
    expression: str, extensions: XPathExtensions | None, work_steps: WorkSteps
) -> None:
    def build(size: int) -> Callable[[], object]:
        document: Final[Document] = parse_xml("<e>" * size + "</e>" * size)
        root: Final[Element] = one(document, "/e")
        return lambda: document.xpath(expression, other=[root], extensions=extensions)

    work_steps.assert_linear(build, (1000, 4000))


def test_absolute_path_from_a_deep_context_node_reaches_the_root() -> None:
    document: Final[Document] = parse_xml(f"<r>{_deep_chain(40)}</r>")
    assert one(document, "//e[@id='40']").xpath("name(/*)") == "r"


def _deep_chain(depth: int) -> str:
    return "".join(f"<e id='{number}'>" for number in range(1, depth + 1)) + "</e>" * depth


def test_absolute_path_on_deep_nodes_from_two_roots_keeps_each_root() -> None:
    document: Final[Document] = parse_xml(f"<r>{_deep_chain(40)}<t>{_deep_chain(40)}</t></r>")
    detached: Final[Element] = one(document, "//t")
    detached.extract()
    assert document.xpath("count((//e | $other//e)[/r])", other=[detached]) == 40


def test_absolute_path_after_a_callback_detaches_a_deep_ancestor_follows_the_new_root() -> None:
    document: Final[Document] = parse_xml(f"<r>{_deep_chain(80)}</r>")
    ancestor: Final[Element] = one(document, "//e[@id='2']")

    def detach(context: SimpleNamespace) -> bool:
        if context.context_node.attrs["id"] == "70":
            ancestor.extract()
        return True

    result = document.xpath("//e[detach() and /r]/@id", extensions={(None, "detach"): detach})
    assert result == [str(number) for number in range(1, 70)]


def test_absolute_path_after_a_callback_attaches_a_deep_root_follows_the_new_root() -> None:
    document: Final[Document] = parse_xml(f"<r><t>{_deep_chain(40)}</t></r>")
    detached: Final[Element] = one(document, "//t")
    detached.extract()
    parent: Final[Element] = one(document, "/r")

    def attach(context: SimpleNamespace) -> bool:
        if context.context_node.attrs["id"] == "36":
            parent.append(detached)
        return True

    result = document.xpath("$other//e[attach() and /r]/@id", other=[detached], extensions={(None, "attach"): attach})
    assert result == [str(number) for number in range(36, 41)]


@pytest.mark.parametrize(
    "order",
    [
        pytest.param((0, 1, 2), id="in-order"),
        pytest.param((2, 0, 1), id="last-first"),
        pytest.param((1, 2, 0), id="middle-first"),
        pytest.param((2, 1, 0), id="reversed"),
    ],
)
def test_nodes_of_separate_trees_follow_the_order_their_trees_first_appear_in(order: tuple[int, ...]) -> None:
    document, trees = _detached_trees()
    ids: Final[tuple[tuple[str, str], tuple[str, str], tuple[str, str]]] = (("a1", "a2"), ("b1", "b2"), ("c1", "c2"))
    result = document.xpath("$other//e/@id", other=[trees[index] for index in order])
    assert result == [node_id for index in order for node_id in ids[index]]


def _detached_trees() -> tuple[Document, list[Element]]:
    document: Final[Document] = parse_xml(
        "<r><t><e id='a1'/><e id='a2'/></t><t><e id='b1'/><e id='b2'/></t><t><e id='c1'/><e id='c2'/></t></r>"
    )
    trees: Final[list[Element]] = [one(document, f"/r/t[{position}]") for position in (1, 2, 3)]
    for tree in trees:
        tree.extract()
    return document, trees


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("($left//e | $right//e)/@id", ["b1", "b2", "a1", "a2"], id="descendants"),
        pytest.param("($left | $right)/e/@id", ["b1", "b2", "a1", "a2"], id="roots"),
    ],
)
def test_union_of_separate_trees_follows_the_order_of_its_left_operand(expression: str, expected: list[str]) -> None:
    document, (first, second, _third) = _detached_trees()
    assert document.xpath(expression, left=[second], right=[first]) == expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("/descendant::a", ["1", "2", "3", "4"], id="single-root-descendants"),
        pytest.param("//div[@id='o']/descendant::a", ["1", "2"], id="single-element-descendants"),
        pytest.param("//div//a", ["1", "2", "4"], id="descendant-from-nested-contexts"),
        pytest.param(
            "//div/descendant-or-self::*", ["o", "i", "1", "p", "2", "s", "4"], id="descendant-or-self-nested"
        ),
        pytest.param("//div/descendant::a[1]", ["1", "4"], id="predicate-per-nested-context"),
        pytest.param("//div/descendant::a[last()]", ["1", "2", "4"], id="predicate-last-per-context"),
        pytest.param("//div/@id/descendant-or-self::node()", ["o", "i", "s"], id="attribute-contexts"),
        pytest.param(
            "(//div | //div/@id)/descendant-or-self::node()",
            ["o", "o", "i", "i", "1", "p", "2", "s", "s", "4"],
            id="mixed-node-and-attribute-contexts",
        ),
        pytest.param("(//div | //div/@id)/descendant::a", ["1", "2", "4"], id="attributes-between-contexts"),
        pytest.param("//a/descendant::*", [], id="leaf-contexts"),
    ],
)
def test_descendant_step_from_nested_contexts(expression: str, expected: list[str]) -> None:
    nested: str = (
        '<div id="o"><div id="i"><a id="1"></a><p id="p"></p></div><a id="2"></a></div><a id="3"></a>'
        '<div id="s"><a id="4"></a></div>'
    )
    found = turbohtml.parse(nested).xpath(expression)
    assert isinstance(found, list)
    assert [node if isinstance(node, str) else _id_of(node) for node in found] == expected


def _id_of(node: turbohtml.Node) -> str | None:
    assert isinstance(node, Element)
    return node.attr("id")


def test_attribute_values(doc: turbohtml.Node) -> None:
    assert doc.xpath("//a/@href") == ["/x", "/y"]
    assert doc.xpath("//a/@rel") == ["next"]
    assert doc.xpath("//p/@class") == ["hi"]


def test_attribute_wildcard(doc: turbohtml.Node) -> None:
    assert one(doc, "//div").xpath("@*") == ["d1", "box"]


def test_attribute_node_test_matches_all(doc: turbohtml.Node) -> None:
    assert one(doc, "//div").xpath("attribute::node()") == ["d1", "box"]
    assert one(doc, "//div").xpath("attribute::text()") == []


def test_valueless_attribute(doc: turbohtml.Node) -> None:
    assert doc.xpath("//input/@disabled") == [""]


def test_unicode_and_overlong_attribute_names_match_nothing(doc: turbohtml.Node) -> None:
    assert doc.xpath("//a/@café") == []
    assert doc.xpath(f"//a/@{'z' * 200}") == []


def test_step_after_attribute_yields_nothing(doc: turbohtml.Node) -> None:
    assert doc.xpath("//a/@href/x") == []


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param("//@n[. > 5]", ["10"], id="dot-is-the-attribute-value"),
        pytest.param("//@n[.='x']", [], id="dot-is-not-the-owner-text"),
        pytest.param("//@n[string-length()=1]", ["3"], id="string-length-of-the-attribute"),
        pytest.param("//@n[number()=3]", ["3"], id="number-of-the-attribute"),
        pytest.param("//@n[name()='n']", ["10", "3"], id="name-of-the-attribute"),
        pytest.param("//@n[name()='p']", [], id="name-is-not-the-owner"),
        pytest.param("//@n[namespace-uri()='']", ["10", "3"], id="namespace-uri-of-the-attribute"),
        pytest.param("//@n/..", ["p", "p"], id="parent-abbreviation"),
        pytest.param("//@n/parent::b", [], id="parent-name-test"),
        pytest.param("//@n/ancestor::*", ["div", "p", "p"], id="ancestor"),
        pytest.param("//@n/ancestor-or-self::*", ["div", "p", "p"], id="ancestor-or-self-element"),
        pytest.param("//@n/ancestor-or-self::node()[1]", ["10", "3"], id="ancestor-or-self-starts-at-self"),
        pytest.param("//@n/self::node()", ["10", "3"], id="self-node"),
        pytest.param("//@n/self::n", [], id="self-name-test-wants-an-element"),
        pytest.param("//@n/descendant-or-self::node()", ["10", "3"], id="descendant-or-self-node"),
        pytest.param("//@n/descendant-or-self::*", [], id="descendant-or-self-element"),
        pytest.param("//@n[.=10]/following::*", ["b", "p"], id="following-includes-owner-descendants"),
        pytest.param("//@n[.=3]/preceding::*", ["p", "b"], id="preceding-skips-the-owner"),
        pytest.param("//@n/child::node()", [], id="child-is-empty"),
        pytest.param("//@n/following-sibling::node()", [], id="following-sibling-is-empty"),
        pytest.param("//@n/@*", [], id="attribute-of-attribute-is-empty"),
        pytest.param("//p/namespace::*/..", ["p", "p"], id="namespace-node-parent"),
    ],
)
def test_attribute_node_as_context(expr: str, expected: list[str]) -> None:
    attr_context_xml: str = '<div><p n="10">x<b>i</b></p><p n="3">y</p></div>'
    result = parse_xml(attr_context_xml).xpath(expr)
    assert isinstance(result, list)
    assert [node.tag if isinstance(node, Element) else node for node in result] == expected


def test_text_nodes(doc: turbohtml.Node) -> None:
    assert doc.xpath("//title/text()") == ["T"]
    assert one(doc, "//title").xpath("node()") == ["T"]


def test_comment(doc: turbohtml.Node) -> None:
    assert len(node_list(doc.xpath("//comment()"))) == 1


def test_processing_instruction_absent(doc: turbohtml.Node) -> None:
    assert doc.xpath("//processing-instruction()") == []


def test_unknown_element_matches_by_name(doc: turbohtml.Node) -> None:
    assert tags(doc.xpath("//my-widget")) == ["my-widget"]
    assert doc.xpath("//my-widget/@data-k") == ["v"]


def test_unknown_element_name_mismatch(doc: turbohtml.Node) -> None:
    assert doc.xpath("//my-gadget") == []


def test_unicode_and_overlong_names_match_nothing(doc: turbohtml.Node) -> None:
    assert doc.xpath("//café") == []
    assert doc.xpath(f"//{'a' * 80}") == []


def test_self_axis(doc: turbohtml.Node) -> None:
    paragraph = one(doc, "//p")
    assert tags(paragraph.xpath("self::p")) == ["p"]
    assert paragraph.xpath("self::div") == []


def test_parent_axis(doc: turbohtml.Node) -> None:
    assert tags(one(doc, "//p").xpath("..")) == ["div"]
    assert one(doc, "//html").xpath("..") == [doc]
    assert doc.xpath("..") == []  # the document node has no parent
    assert doc.xpath("//p/parent::span") == []  # parent exists but fails the name test


def test_ancestor_axes_are_document_ordered(doc: turbohtml.Node) -> None:
    li = one(doc, "//li")
    assert tags(li.xpath("ancestor::*")) == ["html", "body", "ul"]
    assert tags(li.xpath("ancestor-or-self::*")) == ["html", "body", "ul", "li"]


def test_descendant_axis(doc: turbohtml.Node) -> None:
    assert tags(doc.xpath("//body/descendant::span")) == ["span", "span"]


def test_following_and_preceding_sibling(doc: turbohtml.Node) -> None:
    assert tags(one(doc, "//div").xpath("following-sibling::div")) == ["div"]
    assert tags(one(doc, "//ul").xpath("preceding-sibling::div")) == ["div", "div"]


def test_following_axis(doc: turbohtml.Node) -> None:
    # everything after the first span's subtree, in document order
    span = one(doc, "//span")
    assert tags(span.xpath("following::a")) == ["a", "a"]
    assert tags(span.xpath("following::*")) == ["span", "ul", "li", "li", "a", "a", "input", "my-widget"]


def test_preceding_axis_excludes_ancestors(doc: turbohtml.Node) -> None:
    # elements before <ul>, minus its ancestors (html/body), in document order
    assert tags(one(doc, "//ul").xpath("preceding::div")) == ["div", "div"]
    assert tags(one(doc, "//ul").xpath("preceding::p")) == ["p", "p"]


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda document: document.select("li")[-1].extract(), id="remove-later-context"),
        pytest.param(lambda document: document.select("aside")[0].append(Element("b")), id="append-elsewhere"),
    ],
)
def test_preceding_predicate_edits_tree(edit: Callable[[Document], turbohtml.Node | None]) -> None:
    document = parse("<ul><li>a<li>b<li>c</ul><aside></aside>")

    def change(_context: SimpleNamespace) -> bool:
        edit(document)
        return True

    with pytest.raises(RuntimeError, match="tree changed during XPath preceding walk"):
        document.xpath("//li/preceding::li[1][change()]", extensions={(None, "change"): change})


def test_preceding_axis_proximity_order_in_predicate(doc: turbohtml.Node) -> None:
    # preceding is a reverse axis: [1] is the nearest preceding element
    assert tags(one(doc, "//ul").xpath("preceding::span[1]")) == ["span"]


def test_results_are_deduplicated(doc: turbohtml.Node) -> None:
    # both spans share the same ancestor div, which must appear once
    assert tags(doc.xpath("//span/ancestor::div")) == ["div"]


_SHARED_HTML: Final[str] = (
    '<div id="a" n="1"><p id="b" n="2" m="3">t<b id="c">u</b><!--c--><b id="d" n="4"><i id="e"></i></b></p>'
    '<p id="f"><b id="g"></b></p></div><div id="h"><b id="i" n="5"></b><b id="j"></b></div>'
)


@pytest.mark.parametrize("predicate", ["", "[1 = 1]", "[1]", "[last()]", "[@n]", "[not(@m)]"])
@pytest.mark.parametrize(
    "axis",
    [
        "ancestor",
        "ancestor-or-self",
        "following",
        "preceding",
        "following-sibling",
        "preceding-sibling",
        "descendant",
        "descendant-or-self",
    ],
)
@pytest.mark.parametrize("contexts", ["//b", "//*", "(//p | //i)", "unordered(//*)", "unordered(//b)"])
def test_step_from_several_contexts_is_the_union_of_each(contexts: str, axis: str, predicate: str) -> None:
    # several contexts reach the same nodes along these axes; each is kept once, whatever order the contexts come in
    document: Final[Document] = parse(_SHARED_HTML)
    step: Final[str] = f"{axis}::*{predicate}"
    order: Final[dict[turbohtml.Node | str | float, int]] = {
        node: position for position, node in enumerate(node_list(document.xpath("//*")))
    }
    each: Final[set[turbohtml.Node | str | float]] = {
        node
        for context in node_list(document.xpath(contexts, extensions={(None, "unordered"): _unordered}))
        if isinstance(context, Element)
        for node in node_list(context.xpath(step))
    }
    found: Final[list[turbohtml.Node | str] | float | str] = document.xpath(
        f"{contexts}/{step}", extensions={(None, "unordered"): _unordered}
    )
    assert found == sorted(each, key=order.__getitem__)


def _unordered(_context: SimpleNamespace, nodes: list[Element]) -> list[Element]:
    return [*reversed(nodes), nodes[0]]


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param("//@n/ancestor::*", ["html", "body", "a", "b", "d", "h", "i"], id="ancestor"),
        pytest.param("//@*/ancestor::*[1 = 1]", ["html", "body", *"abcdefghij"], id="ancestor-predicate"),
        pytest.param(
            "//p/@*/ancestor-or-self::node()",
            ["#document", "html", "body", "a", "b", "b", "2", "3", "f", "f"],
            id="ancestor-or-self-keeps-each-attribute",
        ),
        pytest.param(
            "//p/@*/ancestor-or-self::node()[position() < 3]",
            ["b", "b", "2", "3", "f", "f"],
            id="ancestor-or-self-predicate",
        ),
        pytest.param("//@m/following::* | //@n/following::*", [*"bcdefghij"], id="following"),
        pytest.param("//p/@*/following::b", [*"cdgij"], id="following-of-one-owner"),
        pytest.param("//@n/following::*[1 = 1]", [*"bcdefghij"], id="following-predicate"),
        pytest.param("//@*/preceding::*", ["head", *"abcdefgi"], id="preceding"),
        pytest.param("//@n/preceding::*[1]", ["head", "c", "g"], id="preceding-predicate"),
        pytest.param("//@*/following-sibling::node()", [], id="following-sibling-is-empty"),
        pytest.param("//@*/preceding-sibling::node()", [], id="preceding-sibling-is-empty"),
        pytest.param(
            "//p/@*/ancestor-or-self::node()[position() mod 2 = 1]",
            ["html", "a", "b", "2", "3", "f"],
            id="ancestor-or-self-per-context",
        ),
        pytest.param(
            "//p/@*/ancestor-or-self::node()[position() > 1][position() < 3]",
            ["a", "b", "f"],
            id="ancestor-or-self-past-the-attribute",
        ),
        pytest.param("//p/@*/descendant-or-self::node()[1]", ["b", "2", "3", "f"], id="descendant-or-self"),
        pytest.param(
            "//p/@*/descendant-or-self::node()[position() mod 2 = 1]",
            ["b", "2", "3", "f"],
            id="descendant-or-self-per-context",
        ),
        pytest.param(
            "//p/@*/descendant-or-self::node()[. != '2'][1]", ["b", "3", "f"], id="descendant-or-self-filtered"
        ),
    ],
)
def test_step_from_several_attribute_contexts(expr: str, expected: list[str]) -> None:
    result: Final[list[turbohtml.Node | str] | float | str] = parse(_SHARED_HTML).xpath(expr)
    assert [_label(node) for node in node_list(result)] == expected


def _label(node: turbohtml.Node | str | float) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, Element):
        return str(node.attrs.get("id") or node.tag)
    return "#document"


@pytest.mark.parametrize(
    ("depth", "expression", "count"),
    [
        pytest.param(1, "//b/following::b", 999, id="following"),
        pytest.param(1, "//b/preceding::b", 999, id="preceding"),
        pytest.param(1, "//b/following-sibling::b", 999, id="following-sibling"),
        pytest.param(1, "//b/preceding-sibling::b", 999, id="preceding-sibling"),
        pytest.param(1, "//@x/following::b", 999, id="following-of-attributes"),
        pytest.param(200, "//b/ancestor::div", 200, id="ancestor"),
        pytest.param(200, "//b/ancestor-or-self::*", 1202, id="ancestor-or-self"),
        pytest.param(200, "//@x/ancestor::div", 200, id="ancestor-of-attributes"),
        pytest.param(1, "//b/following-sibling::b[@x]", 999, id="following-sibling-predicate"),
        pytest.param(1, "//b/preceding::b[@x]", 999, id="preceding-predicate"),
        pytest.param(200, "//div//b[@x]", 1000, id="descendant-predicate"),
    ],
)
def test_step_from_many_contexts_holds_each_node_once(depth: int, expression: str, count: int) -> None:
    # each context appended its whole axis and the sort dropped the repeats afterwards: 1000 siblings held 8 MB of
    # (node, attribute) pairs for following::b, and 200 levels 4 MB for ancestor::div; PyPy ships no tracemalloc
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")
    document: Final[Document] = parse("<div>" * depth + '<b x="1"></b>' * 1000 + "</div>" * depth)
    tracing.start()
    try:
        found: Final[Sequence[turbohtml.Node | str | float]] = node_list(document.xpath(expression))
        peak: Final[int] = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert len(found) == count
    assert peak < 1_000_000, f"{expression} peaked at {peak} bytes"


@pytest.mark.parametrize("axis", ["following", "preceding"])
def test_step_from_unordered_contexts_holds_each_node_once(axis: str) -> None:
    # Keeping each reversed context's overlapping axis until the final sort would take 8 MB here.
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")
    document: Final[Document] = parse(f"<div>{'<b></b>' * 1000}</div>")
    tracing.start()
    try:
        found: Final[Sequence[turbohtml.Node | str | float]] = node_list(
            document.xpath(f"unordered(//b)/{axis}::b", extensions={(None, "unordered"): _unordered})
        )
        peak: Final[int] = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert len(found) == 999
    assert peak < 1_000_000, f"{axis} peaked at {peak} bytes"


def test_repeated_extension_parents_share_one_child_walk() -> None:
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")
    document = parse(f"<ul>{'<li>x' * 500}</ul>")
    parent = one(document, "//ul")
    tracing.start()
    try:
        found = document.xpath("lists()/li", extensions={(None, "lists"): lambda _: [parent] * 500})
        peak = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert found == document.select("li")
    assert peak < 1_000_000


def test_path_deduplicates_extension_results_before_running_predicates() -> None:
    document = parse("<ul><li>a<li>b</ul>")
    parent = document.select_one("ul")
    assert parent is not None
    visits: list[Element] = []

    def visit(context: SimpleNamespace) -> bool:
        visits.append(context.context_node)
        return True

    extensions: XPathExtensions = {(None, "lists"): lambda _: [parent, parent], (None, "visit"): visit}
    assert document.xpath("lists()/li[visit()]", extensions=extensions) == visits == document.select("li")


@pytest.mark.parametrize(("axis", "tag"), [("preceding", "a"), ("following", "c")])
def test_axis_on_contexts_in_separate_trees(axis: str, tag: str) -> None:
    document = parse_xml("<r><a/><b/><c/><top><a/><b/><c/></top></r>")
    detached = one(document, "//top")
    detached.extract()
    result = document.xpath(f"(//b | $other/b)/{axis}::*", other=detached)
    assert set(node_list(result)) == {one(document, f"//{tag}"), one(detached, tag)}


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("$v | $w", ["2", "3", "1", "4"], id="union"),
        pytest.param("$w | $v", ["1", "4", "2", "3"], id="union-swapped"),
        pytest.param("f() | g()", ["2", "3", "1", "4"], id="extension-lists"),
        pytest.param("$s/descendant-or-self::* | $w", ["1", "4", "s", "2", "3"], id="detached-subtree"),
        pytest.param("set:distinct($v | $w)", ["2", "3", "4"], id="set-distinct"),
        pytest.param("id('x1 x2 x4') | $v", ["2", "1", "4"], id="id"),
        pytest.param("($v | $w)[last()]", ["4"], id="last"),
        pytest.param("($v | $w)[position() = 2]", ["3"], id="position"),
    ],
)
def test_union_across_a_detached_subtree_holds_each_node_once(expression: str, expected: list[str]) -> None:
    result = node_list(across_a_detached_subtree(expression))
    assert [cast("Element", node).attrs["i"] for node in result] == expected


def across_a_detached_subtree(expression: str) -> XPathResult:
    # each operand sorts the two trees in the order it meets them, and a merge must see both in one order
    document = parse_xml(
        "<r><a i='1' id='x1'>p</a><s i='s'><a i='2' id='x2'>q</a><a i='3'>p</a></s><a i='4' id='x4'>r</a></r>"
    )
    first, second, third, fourth = document.select("a")
    detached = one(document, "/r/s")
    detached.extract()
    left, right = [second, first], [first, fourth, third, second]
    extensions: Final[XPathExtensions] = {(None, "f"): lambda _context: left, (None, "g"): lambda _context: right}
    namespaces: Final[dict[str, str]] = {"set": "http://exslt.org/sets"}
    return document.xpath(expression, v=left, w=right, s=detached, extensions=extensions, namespaces=namespaces)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("count($v | $w)", 4, id="union"),
        pytest.param("count(set:distinct($w) | set:distinct($v))", 3, id="set-distinct"),
    ],
)
def test_count_of_a_union_across_a_detached_subtree(expression: str, expected: float) -> None:
    assert across_a_detached_subtree(expression) == expected


def test_union_with_a_subtree_detached_mid_evaluation_holds_each_node_once() -> None:
    document = parse_xml("<r><a i='1'/><s><a i='2'/><a i='3'/></s><a i='4'/></r>")
    second, third, fourth = document.select("a")[1:]
    detaching = iter([one(document, "/r/s")])
    extensions: Final[XPathExtensions] = {(None, "t"): lambda _context: all(node.extract() for node in detaching)}
    result = document.xpath("//a[t()] | $v", v=[third, second, fourth], extensions=extensions)
    assert [cast("Element", node).attrs["i"] for node in node_list(result)] == ["1", "4", "2", "3"]


def test_union_after_a_ranked_subtree_is_put_back_holds_each_node_once() -> None:
    # appending a parentless subtree unlinks nothing, so the ranks numbered while it stood apart still stand
    document = parse_xml(f"<r>{'<x/>' * 40}<d>{'<x/>' * 40}</d></r>")
    detached = one(document, "/r/d")
    detached.extract()
    root = one(document, "/r")
    putting_back = iter([detached])
    extensions: Final[XPathExtensions] = {
        (None, "t"): lambda _context: all(root.append(node) is None for node in putting_back)
    }
    result = document.xpath("($d//x | //x)[t()] | (//x | $d//x)", d=detached, extensions=extensions)
    assert node_list(result) == document.xpath("//x")


def test_xpath_attribute_snapshots_survive_further_steps() -> None:
    # a Python call snapshots the attributes it could see change, and the snapshots ride along to the later steps
    document = parse_xml("<r id='x'><child/></r>")
    extensions: XPathExtensions = {(None, "f"): lambda _context: True}
    assert document.xpath("//@id[f()]/../child", extensions=extensions) == [one(document, "//child")]


def test_error_in_a_predicate_of_a_shared_document_step_propagates() -> None:
    document: Final[Document] = parse("<div><b></b><b></b><b></b></div>")
    with pytest.raises(ValueError, match="unbound variable"):
        document.xpath("//b/following::b[@x = $missing]")


@pytest.mark.parametrize(
    ("number", "expected"),
    [pytest.param(1, [1, 2], id="first"), pytest.param(2, [2], id="second")],
)
def test_variable_predicate_selects_by_position_for_each_context(number: int, expected: list[int]) -> None:
    document: Final[Document] = parse("<ul><li></li><li></li><li></li></ul>")
    items: Final[Sequence[turbohtml.Node | str | float]] = node_list(document.xpath("//li"))
    assert document.xpath("//li/following-sibling::li[$n]", n=number) == [items[index] for index in expected]


@pytest.mark.parametrize("predicate", ["$n", "two()", "number($n)"])
def test_number_predicate_selects_by_position_within_each_parent(predicate: str) -> None:
    document: Final[Document] = parse("<ul><li></li><li></li></ul><ul><li></li><li></li></ul>")
    items: Final[Sequence[turbohtml.Node | str | float]] = node_list(document.xpath("//li"))
    found: Final[list[turbohtml.Node | str] | float | str] = document.xpath(
        f"//li[{predicate}]", n=2, extensions={(None, "two"): lambda _context: 2}
    )
    assert found == [items[1], items[3]]


_NESTED_HTML: Final[str] = (
    '<div k="1"><b k="0">t<b k="2"><i></i>u<b></b></b><i k="1"></i></b><i k="2"><b k="1"></b></i></div>'
    '<div><b><i k="0"><b k="2"></b></i></b>v<b k="1"></b><i></i></div>'
)


@pytest.mark.parametrize(
    "predicates",
    [
        "[2]",
        "[last()]",
        "[last() - 1]",
        "[$n]",
        "[$half]",
        "[position() > 1]",
        "[position() <= last() - 1]",
        "[2 < position()]",
        "[last() - position() < 2]",
        "[-position() > -3]",
        "[position() * 2 > last()]",
        "[position() div 2 <= 1.5]",
        "[position() + 1 = last()]",
        "[position() != 2]",
        "[position() = 2 or position() = last()]",
        "[not(position() = 1)]",
        "[boolean(position() > 2) and position() < 5]",
        "[position() = '2']",
        "[position() > true()]",
        "[position() * 0 = 0]",
        "[position() = $n]",
        "[position() < $none]",
        "[position() < count(//b)]",
        "[position() mod 2 = 0]",
        "[position() < @k + 2]",
        "[@k and position() = 1]",
        "[@k][position() > 1]",
        "[@k = '1'][2]",
        "[position() > 1][@k]",
        "[1][position() = 1][not(@k)]",
        "[position() < 3][last()]",
        "[@k][last()][@k != '0']",
        "[position() = 1 or position() = 3 or position() = 5 or position() = 7 or position() = 9]",
        "[(position() < 3 or position() > 5) and position() < 7]",
        "[position() < 2 or position() > 3 and position() < 5]",
        "[position() = 1 or position() > 3][position() > 1]",
        "[5 - position() > 2]",
        "[position() < number('x')]",
        "[position() != number('x')]",
        "[position() > 'x']",
        "[position() >= 2]",
        "[-position() >= -2]",
        "[-position() <= -2]",
        "[-position() < -2]",
        "[-position() = -2]",
        "[-position() != -2]",
        "[3 > position()]",
        "[3 >= position()]",
        "[3 <= position()]",
        "[position() + $none > 1]",
        "[position() div 0 > 1]",
        "[position() > $none]",
        "[position() = true()]",
        "[boolean(position() = 2)]",
        "[1.5]",
        "[0]",
        "[$n + 1]",
        "[$s]",
        "[$flag]",
        "[position() > lang('en')]",
        "[position() + 1 + 1 + 1 + 1 + 1 + 1 + 1 + 1 + 1 > 11]",
        "[position() > 1 + 1 + 1 + 1 + 1 + 1 + 1 + 1 + 1 + 1 - 9]",
        "[not(not(not(not(not(not(not(not(not(position() = 1)))))))))]",
        "[position() > 3 or position() = 1]",
        "[position() < 2 and position() < 5]",
        "[position() - 1 > 1]",
        "[position() > 1 and 2]",
        "[position() > 1 and 0]",
        "[position() > $none or position() = 1]",
        "[not(position() > $none)]",
        "[position() != true()]",
        "[2 = position()]",
        "[2 != position()]",
        "[position() > 50][2]",
        "[position() > string-length()]",
        "[(position() > 1) = true()]",
        "[position() + count(.) > 2]",
        "[2 div position() > 1]",
        "[1 + string-length() > position()]",
        "[position() > 1 and string-length()]",
        "[1][@k][last()]",
        "[position() > position()]",
        "[position() > 1 and position()]",
        "[1 > position() + count(.)]",
    ],
)
@pytest.mark.parametrize(
    "axis",
    [
        "ancestor",
        "ancestor-or-self",
        "following",
        "preceding",
        "following-sibling",
        "preceding-sibling",
        "descendant",
        "descendant-or-self",
    ],
)
@pytest.mark.parametrize("test", ["*", "b"])
@pytest.mark.parametrize(
    "contexts",
    ["//b", "//*", "(//i | //b)", "//@k", "(//i/@k | //b)", "//text()", "//b/ancestor-or-self::node()", "$v", "$v/@k"],
)
def test_positional_step_from_several_contexts_is_the_union_of_each(
    contexts: str, test: str, axis: str, predicates: str
) -> None:
    # contexts sharing a stretch of the axis count positions along their own view of it, as each would alone
    document: Final[Document] = parse(_NESTED_HTML)
    order: Final[dict[turbohtml.Node | str | float, int]] = {
        node: position for position, node in enumerate(node_list(document.xpath("//node()")))
    }
    picked: Final[list[Element]] = [*element_list(document.xpath("//b"))[1:4], *element_list(document.xpath("//i"))[:2]]

    def run(expression: str) -> XPathResult:
        return document.xpath(expression, n=2, half=1.5, s="x", flag=True, none=[], v=picked)

    step: Final[str] = f"{axis}::{test}{predicates}"
    count: Final[Sequence[turbohtml.Node | str | float] | float] = run(f"count({contexts})")
    assert isinstance(count, float)
    each: Final[set[turbohtml.Node | str | float]] = {
        node for index in range(1, int(count) + 1) for node in node_list(run(f"({contexts})[{index}]/{step}"))
    }
    assert run(f"{contexts}/{step}") == sorted(each, key=order.__getitem__)


def element_list(result: XPathResult) -> list[Element]:
    # The element node-set an expression is expected to return.
    return [element for element in node_list(result) if isinstance(element, Element)]


@pytest.mark.parametrize(
    "step", ["following::*[1]", "preceding-sibling::*[last()]", "ancestor::*[position() mod 2 = 1]", "descendant::i[1]"]
)
def test_positional_step_from_unordered_contexts(step: str) -> None:
    # an extension function hands the contexts over in reverse with a repeat; the step sorts them before it walks
    document: Final[Document] = parse(_NESTED_HTML)
    result: Final[list[turbohtml.Node | str] | float | str] = document.xpath(
        f"unordered(//b)/{step}", extensions={(None, "unordered"): _unordered}
    )
    assert result == document.xpath(f"//b/{step}")


@pytest.mark.parametrize(
    "step",
    [
        "ancestor::d[1]",
        "ancestor::*[2]",
        "following::*[1]",
        "preceding::*[1]",
        "preceding::d[last()]",
        "descendant::e[1]",
    ],
)
def test_positional_step_from_a_detached_subtree_and_its_document(step: str) -> None:
    # the contexts span two trees, which share no walk; the order between the trees is unspecified
    document: Final[Document] = parse_xml("<r><d><d><e/></d></d><d><e/></d><x><d><d><e/></d></d><d><e/></d></x></r>")
    detached: Final[turbohtml.Node | str | float] = node_list(document.xpath("//x"))[0]
    assert isinstance(detached, Element)
    detached.extract()
    inside: Final[list[Element]] = element_list(detached.xpath(".//e | .//d"))
    outside: Final[list[Element]] = element_list(document.xpath("//e | //d"))
    mixed: Final[list[Element]] = [node for pair in zip(outside, inside, strict=True) for node in pair]
    each: Final[set[turbohtml.Node | str | float]] = {
        node for context in mixed for node in node_list(context.xpath(step))
    }
    assert set(node_list(document.xpath(f"$v/{step}", v=mixed))) == each


@pytest.mark.parametrize(
    "predicates",
    [
        "[position() > $missing]",
        "[position() > 1 or $missing]",
        "[position() + $missing > 1]",
        "[$missing]",
        "[position() mod 2 = $missing]",
        "[@k = $missing][position() > 1]",
        "[1][@k = $missing]",
    ],
)
@pytest.mark.parametrize(
    "step",
    [
        "following::*",
        "preceding::*",
        "following-sibling::*",
        "preceding-sibling::*",
        "ancestor::*",
        "ancestor-or-self::node()",
        "descendant::*",
        "descendant-or-self::node()",
    ],
)
@pytest.mark.parametrize("contexts", ["//b", "(//i/@k | //b)"])
def test_positional_step_with_an_unbound_variable_raises(contexts: str, step: str, predicates: str) -> None:
    with pytest.raises(ValueError, match="unbound variable"):
        parse(_NESTED_HTML).xpath(f"{contexts}/{step}{predicates}")


@pytest.mark.parametrize(
    ("predicate", "message"),
    [
        pytest.param("position() > 1 and not()", r"not\(\) takes 1 argument, got 0", id="not-without-argument"),
        pytest.param("position() > 1 and not(1, 2)", r"not\(\) takes 1 argument, got 2", id="not-with-two"),
        pytest.param("position() > concat(1)", r"concat\(\) takes at least 2 arguments", id="concat-with-one"),
    ],
)
def test_positional_step_with_a_wrong_argument_count_raises(predicate: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse(_NESTED_HTML).xpath(f"//b/following::*[{predicate}]")


@pytest.mark.parametrize("predicates", ["[. = $missing][1]", "[position() mod 2 = $missing]"])
@pytest.mark.parametrize("step", ["descendant-or-self::node()", "ancestor-or-self::node()"])
def test_positional_self_step_from_attributes_with_an_unbound_variable_raises(step: str, predicates: str) -> None:
    with pytest.raises(ValueError, match="unbound variable"):
        parse(_NESTED_HTML).xpath(f"//@k/{step}{predicates}")


def test_ancestor_or_self_attribute_predicate_error_raises() -> None:
    # the attribute item is judged after the element path, so a predicate that fails only there must still raise
    document = parse('<p a="1" b="200000">1</p>')
    with pytest.raises(ValueError, match="str:padding length 200000 exceeds"):
        document.xpath("//p/@*/ancestor-or-self::node()[boolean(str:padding(number(.)))][position() < 2]")


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("//c/following-sibling::c[position() mod 2 = 0]", id="following-sibling"),
        pytest.param("//c/preceding::c[position() mod 2 = 0]", id="preceding"),
        pytest.param("//c/following::c[position() < last() and position() mod 2 = 0]", id="following"),
    ],
)
def test_position_test_from_many_contexts_stops_at_the_node_limit(expression: str) -> None:
    # a position test with no closed form for the shared stretch reads each context's axis on its own, up to a limit
    with pytest.raises(ValueError, match="reached more than 10,000,000 nodes"):
        _siblings(5000).xpath(expression)


def test_position_test_from_many_contexts_below_the_node_limit() -> None:
    assert len(node_list(_siblings(2000).xpath("//c/following-sibling::c[position() mod 2 = 0]"))) == 1998


@pytest.mark.parametrize("predicate", ["1", "last()", "position() < 3", "-position() > -round(2.5)"])
def test_position_step_after_an_extension_call_shares_the_walk(predicate: str) -> None:
    # the extension runs in an earlier step, so this step reads offsets into one sibling walk as without extensions
    document: Final[Document] = _siblings(5000)
    extensions: Final[XPathExtensions] = {(None, "t"): lambda _context: True}
    assert document.xpath(f"//c[t()]/following-sibling::c[{predicate}]/@k", extensions=extensions) == document.xpath(
        f"//c/following-sibling::c[{predicate}]/@k"
    )


def test_position_step_calling_an_extension_reads_each_context_on_its_own() -> None:
    # Python code the step's own predicate calls could move the nodes a shared walk holds
    document: Final[Document] = _siblings(6)
    extensions: Final[XPathExtensions] = {(None, "t"): lambda _context: True}
    expression: Final[str] = "//c[t()]/following-sibling::c[boolean(t())][2]/@k"
    assert document.xpath(expression, extensions=extensions) == ["2", "3", "4", "5"]


_SIBLING_COUNT: Final[int] = 12


def test_five_disjoint_runs_from_many_contexts_keep_the_odd_offsets() -> None:
    # five ordering runs in one predicate fill the run list past its first capacity; each context keeps the siblings
    # at the odd offsets 1 to 9 from it, and the walks share those members
    count: Final[int] = 12
    runs: Final[str] = " or ".join(f"(position() > {low} and position() < {low + 2})" for low in (0, 2, 4, 6, 8))
    kept: Final[list[int]] = sorted({
        context + offset for context in range(count) for offset in (1, 3, 5, 7, 9) if context + offset < count
    })
    result = node_list(_siblings(count).xpath(f"//c/following-sibling::c[{runs}]"))
    assert sorted(_k_attributes(result)) == sorted(str(index) for index in kept)


def _k_attributes(result: XPathResult) -> list[str]:
    # the k attribute of each element in a node-set, in the order the expression returned them
    return [str(node.attrs["k"]) for node in node_list(result) if isinstance(node, Element)]


@pytest.mark.parametrize(
    ("predicate", "value_predicate"),
    [
        pytest.param("position() > 1 and position() < $v", "position() > 1 and position() < 4", id="second-operand"),
        pytest.param("position() < $v and position() > 1", "position() < 4 and position() > 1", id="first-operand"),
        pytest.param("not(position() < $v)", "not(position() < 4)", id="negated"),
    ],
)
def test_node_set_operand_in_a_positional_test_matches_its_value(predicate: str, value_predicate: str) -> None:
    # a node-set compares by the string values of its members, which the per-context evaluation reads as the number 4
    children: Final[str] = "".join(f'<c k="{index}"/>' for index in range(_SIBLING_COUNT))
    doc: Final[Document] = parse_xml(f"<r><v>4</v>{children}</r>")
    bound: Final[Element] = one(doc, "//v")
    result = doc.xpath(f"//c/following-sibling::c[{predicate}]", v=bound)
    expected = doc.xpath(f"//c/following-sibling::c[{value_predicate}]")
    assert _k_attributes(result) == _k_attributes(expected)


@pytest.mark.parametrize(
    ("predicate", "keep"),
    [
        pytest.param("position() < 3 or (position() > 2 and position() < 4)", lambda k: k < 4, id="adjacent-runs"),
        pytest.param("position() < 6 or (position() > 1 and position() < 4)", lambda k: k < 6, id="contained-run"),
        pytest.param("position() < 4 or (position() > 1 and position() < 7)", lambda k: k < 7, id="overlapping-runs"),
        pytest.param("position() < 2 or position() > 3", lambda k: k < 2 or k > 3, id="gap-between-runs"),
        pytest.param("position() > 9 or position() < 2", lambda k: k < 2 or k > 9, id="late-run-first"),
        pytest.param(
            "position() < 3 or (position() > 4 and position() < 6) or position() > 8",
            lambda k: k < 3 or 4 < k < 6 or k > 8,
            id="three-runs",
        ),
        pytest.param("(position() + 1) < 4", lambda k: k + 1 < 4, id="add-left"),
        pytest.param("2 < (position() + 1)", lambda k: k + 1 > 2, id="add-right"),
        pytest.param("(position() - 1) < 3", lambda k: k - 1 < 3, id="subtract-left"),
        pytest.param("(2 * position()) < 8", lambda k: 2 * k < 8, id="multiply-left"),
        pytest.param("position() div 2 < 2", lambda k: k / 2 < 2, id="divide-left"),
        pytest.param("10 - position() < 7", lambda k: 10 - k < 7, id="subtract-from-constant"),
        pytest.param("-position() < -2", lambda k: -k < -2, id="negate-left"),
        pytest.param("3 >= position()", lambda k: k <= 3, id="flipped-ge"),
        pytest.param("2 <= position()", lambda k: k >= 2, id="flipped-le"),
        pytest.param("4 > position()", lambda k: k < 4, id="flipped-gt"),
        pytest.param("2 < position()", lambda k: k > 2, id="flipped-lt"),
        pytest.param("position() <= 1", lambda k: k <= 1, id="le-first"),
        pytest.param("position() >= 5", lambda k: k >= 5, id="ge-tail"),
    ],
)
def test_ordering_predicate_over_overlapping_siblings_keeps_its_offsets(
    predicate: str, keep: Callable[[int], bool]
) -> None:
    # a predicate of ordering comparisons and arithmetic, with unions of runs, from every context of a shared walk
    kept: Final[set[int]] = {
        index + offset for index in range(_SIBLING_COUNT) for offset in range(1, _SIBLING_COUNT - index) if keep(offset)
    }
    result = _siblings(_SIBLING_COUNT).xpath(f"//c/following-sibling::c[{predicate}]")
    assert sorted(_k_attributes(result)) == sorted(str(index) for index in kept)


def test_chained_predicates_over_overlapping_siblings_keep_their_offsets() -> None:
    # the second predicate counts the positions the first one kept, in each context's stretch: all but the first
    expected: Final[list[int]] = sorted({
        index + offset
        for index in range(_SIBLING_COUNT)
        for offset in sorted(k for k in range(1, _SIBLING_COUNT - index) if k < 2 or k > 4)[1:]
    })
    result = _siblings(_SIBLING_COUNT).xpath(
        "//c/following-sibling::c[position() < 2 or position() > 4][position() > 1]"
    )
    assert sorted(_k_attributes(result)) == sorted(str(index) for index in expected)


@pytest.mark.parametrize(
    "axis",
    [
        "following::c",
        "following-sibling::c",
        "preceding::c",
        "preceding-sibling::c",
        "ancestor::*",
        "ancestor-or-self::*",
        "descendant::*",
        "descendant-or-self::*",
    ],
)
@pytest.mark.parametrize(
    "predicates",
    [
        "[re:test(., '[')][position() < 5]",
        "[position() < 5][re:test(., '[')]",
        "[position() < 5 and re:test(., '[')]",
    ],
)
def test_failing_predicate_in_a_shared_walk_raises(axis: str, predicates: str) -> None:
    # the regular expression fails to compile on each node, which the walk reports from the predicate it is in
    with pytest.raises(re.error):
        _siblings(12).xpath(f"//*/{axis}{predicates}")


@pytest.mark.parametrize(
    "axis",
    [
        "following::*",
        "following-sibling::*",
        "preceding::*",
        "preceding-sibling::*",
        "ancestor::*",
        "ancestor-or-self::*",
        "descendant::*",
        "descendant-or-self::*",
        "descendant-or-self::node()",
        "ancestor-or-self::node()",
    ],
)
def test_unbound_variable_in_a_predicate_ahead_of_a_position_test_raises(axis: str) -> None:
    # the predicate ahead of the position test runs on each node without a Python call, so the walk reports the unbound
    # variable from the predicate it is in, rather than a per-context evaluation
    with pytest.raises(ValueError, match="unbound variable"):
        _siblings(12).xpath(f"//*/{axis}[true() and $missing][position() < 5]")


@pytest.mark.parametrize("step", ["descendant-or-self::node()", "ancestor-or-self::node()"])
def test_unbound_variable_on_an_attribute_stretch_raises(step: str) -> None:
    # an attribute's own stretch holds only the attribute, which the predicate ahead of the position test judges
    with pytest.raises(ValueError, match="unbound variable"):
        _siblings(12).xpath(f"//@k/{step}[true() and $missing][position() < 5]")


def test_context_relative(doc: turbohtml.Node) -> None:
    body = one(doc, "//body")
    assert tags(body.xpath("div")) == ["div", "div"]
    assert tags(body.xpath(".//span")) == ["span", "span"]


def test_xpath_one_returns_first_or_none(doc: turbohtml.Node) -> None:
    assert one(doc, "//a").tag == "a"
    assert doc.xpath_one("//a/@href") == "/x"
    assert doc.xpath_one("//zzz") is None


def test_xpath_iter_yields_results(doc: turbohtml.Node) -> None:
    iterator = doc.xpath_iter("//p")
    assert iter(iterator) is iterator
    assert tags(list(iterator)) == ["p", "p"]


def test_xpath_iter_supports_partial_consumption(doc: turbohtml.Node) -> None:
    first = next(doc.xpath_iter("//*"))
    assert isinstance(first, Element)
    assert first.tag == "html"


def test_xpath_iter_propagates_errors(doc: turbohtml.Node) -> None:
    with pytest.raises(ValueError, match="unknown function 'bogus-fn'"):
        doc.xpath_iter("bogus-fn(1)")
    with pytest.raises(TypeError, match="must be a str"):
        doc.xpath_iter(123)  # ty: ignore[invalid-argument-type]  # non-str exercises the TypeError path


def test_xpath_one_unknown_function_raises(doc: turbohtml.Node) -> None:
    with pytest.raises(ValueError, match="unknown function 'bogus-fn'"):
        doc.xpath_one("bogus-fn(1)")


def test_invalid_expression_raises_value_error(doc: turbohtml.Node) -> None:
    with pytest.raises(ValueError, match="node test"):
        doc.xpath("//")


def test_non_string_argument(doc: turbohtml.Node) -> None:
    with pytest.raises(TypeError, match="must be a str"):
        doc.xpath(123)  # ty: ignore[invalid-argument-type]  # non-str exercises the TypeError path
    with pytest.raises(TypeError, match="must be a str"):
        doc.xpath_one(123)  # ty: ignore[invalid-argument-type]  # non-str exercises the TypeError path


@pytest.fixture
def table_doc() -> turbohtml.Node:
    table_html: str = (
        '<table><tr><td class="num">1</td><td>2</td></tr><tr><td class="num">3</td><td class="num">4</td></tr></table>'
    )
    return turbohtml.parse(table_html)


@pytest.fixture
def links_doc() -> turbohtml.Node:
    links_html: str = "<html><body><a href='/x'>one</a><a href='/y'>two</a></body></html>"
    return turbohtml.parse(links_html)


@pytest.fixture
def paragraph_doc() -> turbohtml.Node:
    return turbohtml.parse("<p id='a'>one</p>")


def test_compiled_evaluate_node_set(table_doc: turbohtml.Node) -> None:
    selector = XPath("//td")
    assert [cell.text for cell in node_list(selector(table_doc)) if isinstance(cell, Element)] == ["1", "2", "3", "4"]


def test_compiled_reuse_across_many_context_nodes(table_doc: turbohtml.Node) -> None:
    selector = XPath(".//td[@class=$cls]")
    rows = [row for row in node_list(table_doc.xpath("//tr")) if isinstance(row, Element)]
    matched = [[cell.text for cell in node_list(selector(row, cls="num")) if isinstance(cell, Element)] for row in rows]
    assert matched == [["1"], ["3", "4"]]


def test_compiled_reuse_across_documents() -> None:
    selector = XPath("//p")
    first = turbohtml.parse("<p>a</p><p>b</p>")
    second = turbohtml.parse("<div><p>c</p></div>")
    assert tags(selector(first)) == ["p", "p"]
    assert tags(selector(second)) == ["p"]


def test_compiled_variable_binding_is_per_call(table_doc: turbohtml.Node) -> None:
    selector = XPath("//td[@class=$cls]")
    assert tags(selector(table_doc, cls="num")) == ["td", "td", "td"]
    assert tags(selector(table_doc, cls="missing")) == []


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param("count(//td)", 4.0, id="number"),
        pytest.param("string(//td)", "1", id="string"),
        pytest.param("count(//td) > 3", True, id="boolean"),
    ],
)
def test_compiled_scalar_result(table_doc: turbohtml.Node, expr: str, *, expected: float | str | bool) -> None:
    result = XPath(expr)(table_doc)
    assert result == expected
    assert type(result) is type(expected)


def test_compiled_context_node_scopes_relative_path(table_doc: turbohtml.Node) -> None:
    selector = XPath("td")
    second_row = [row for row in node_list(table_doc.xpath("//tr")) if isinstance(row, Element)][1]
    assert [cell.text for cell in node_list(selector(second_row)) if isinstance(cell, Element)] == ["3", "4"]


@pytest.mark.parametrize(
    ("introspect", "expected"),
    [
        pytest.param(lambda selector: selector.path, "//td[@class=$cls]", id="path-attribute"),
        pytest.param(repr, "XPath('//td[@class=$cls]')", id="repr"),
    ],
)
def test_compiled_source_introspection(introspect: Callable[[XPath], str], expected: str) -> None:
    assert introspect(XPath("//td[@class=$cls]")) == expected


def test_compiled_variable_named_like_an_option_is_a_variable(table_doc: turbohtml.Node) -> None:
    # smart_strings/extensions are constructor options, never call-time variables,
    # so a $smart_strings variable binds normally rather than being swallowed
    selector = XPath("//td[@class=$smart_strings]")
    assert tags(selector(table_doc, smart_strings="num")) == ["td", "td", "td"]


@pytest.mark.parametrize(
    ("construct", "argument", "exc", "match"),
    [
        pytest.param(XPath, "//[bad", ValueError, "node test", id="syntax-error"),
        pytest.param(XPath, 123, TypeError, "must be str", id="non-str"),
        pytest.param(
            lambda argument: XPath("//a", extensions=argument),
            [1, 2],
            TypeError,
            "extensions",
            id="extensions-not-dict",
        ),
    ],
)
def test_compiled_construction_rejects(
    construct: Callable[[str | int | list[int]], object],
    argument: str | int | list[int],
    exc: type[Exception],
    match: str,
) -> None:
    with pytest.raises(exc, match=match):
        construct(argument)


@pytest.mark.parametrize(
    ("expr", "invoke", "exc", "match"),
    [
        pytest.param("//p", lambda selector, _doc: selector(), TypeError, "exactly one context node", id="no-context"),
        pytest.param(
            "//p",
            lambda selector, doc: selector(doc, doc),
            TypeError,
            "exactly one context node",
            id="extra-positional",
        ),
        pytest.param(
            "//p", lambda selector, _doc: selector("not a node"), TypeError, "must be a turbohtml Node", id="not-a-node"
        ),
        pytest.param("//p[@id=$want]", lambda selector, doc: selector(doc), ValueError, "xpath", id="unbound-variable"),
        pytest.param(
            "//p[@id=$want]",
            lambda selector, doc: selector(doc, want=[1, 2]),
            TypeError,
            "variable",
            id="unsupported-variable-type",
        ),
    ],
)
def test_compiled_call_site_rejects(
    paragraph_doc: turbohtml.Node,
    expr: str,
    invoke: Callable[[XPath, turbohtml.Node], object],
    exc: type[Exception],
    match: str,
) -> None:
    selector = XPath(expr)
    with pytest.raises(exc, match=match):
        invoke(selector, paragraph_doc)


def test_compiled_smart_strings_off_yields_plain_str(links_doc: turbohtml.Node) -> None:
    result = node_list(XPath("//a/@href")(links_doc))
    assert result == ["/x", "/y"]
    assert not any(isinstance(value, XPathString) for value in result)


def test_compiled_smart_strings_on_yields_xpath_string(links_doc: turbohtml.Node) -> None:
    result = node_list(XPath("//a/@href", smart_strings=True)(links_doc))
    assert all(isinstance(value, XPathString) for value in result)
    first = result[0]
    assert isinstance(first, XPathString)
    assert first.getparent().tag == "a"
    assert first.is_attribute is True
    assert first.attrname == "href"


def test_compiled_extensions_bound_at_construction(links_doc: turbohtml.Node) -> None:
    def count_nodes(_context: SimpleNamespace, nodes: list[Element]) -> float:
        return float(len(nodes))

    extensions: dict[tuple[str | None, str], Callable[[SimpleNamespace, list[Element]], str | float | bool]] = {
        (None, "count_nodes"): count_nodes
    }
    selector = XPath("count_nodes(//a)", extensions=extensions)
    assert selector(links_doc) == pytest.approx(2.0)


def test_compiled_extension_receives_context_node(links_doc: turbohtml.Node) -> None:
    def context_tag(context: SimpleNamespace) -> str:
        return context.context_node.tag

    extensions: XPathExtensions = {(None, "tag"): context_tag}
    matched = node_list(XPath("//a[tag()='a']", extensions=extensions)(links_doc))
    assert all(isinstance(node, Element) and node.tag == "a" for node in matched)
    assert len(matched) == 2


@pytest.mark.parametrize(
    "extensions",
    [pytest.param({}, id="empty-dict"), pytest.param(None, id="none")],
)
def test_compiled_falsy_extensions_bind_nothing(
    links_doc: turbohtml.Node,
    extensions: XPathExtensions | None,
) -> None:
    assert XPath("//a/@href", extensions=extensions)(links_doc) == ["/x", "/y"]


# A union of two predicated paths, parsed across an arena growth, must keep both
# predicates. The parser stored a step's predicate list with
# ``nodes[step].first = parse_predicates(ps)``; ``parse_predicates`` calls ``xn_new``,
# which can reallocate the arena, so the left-hand address taken from the pre-call
# ``nodes`` pointer could dangle and the store be lost -- silently dropping the
# predicate of a path parsed across the growth. Whether the growth landed on a given
# predicate depended on the surrounding node count, so wrapping a union in a function
# call (``count(//a[@x] | //b[@y])``) could drop the second path's predicate.
@pytest.fixture
def union_doc() -> turbohtml.Node:
    return turbohtml.parse("<r><a x='1'>A</a><b y='2'>B</b><b>B2</b></r>")


@pytest.mark.parametrize(
    "expr",
    [
        pytest.param("count(//a[@x='1'] | //b[@y='2'])", id="union-in-count"),
        pytest.param("count(//b[@y='2'] | //a[@x='1'])", id="union-in-count-swapped"),
    ],
)
def test_predicate_survives_in_compound_expression(union_doc: turbohtml.Node, expr: str) -> None:
    assert union_doc.xpath(expr) == pytest.approx(2.0)


def test_predicate_survives_union_root(union_doc: turbohtml.Node) -> None:
    assert len(node_list(union_doc.xpath("//a[@x='1'] | //b[@y='2']"))) == 2


# Namespace-prefixed name tests bound through the ``namespaces=`` keyword (issue #263).
# A prefixed test like ``//svg:rect`` resolves its prefix against the supplied mapping, then
# matches an element whose namespace equals the bound URI and whose local name equals the suffix. HTML and DOM put
# HTML elements in the XHTML namespace, and HTML's XPath rules let an unprefixed test match them as well.
# The binding happens at evaluation time, so the cached compiled program runs under any mapping.


@pytest.mark.parametrize(
    ("expr", "mapping", "expected"),
    [
        pytest.param("//svg:circle", {"svg": _SVG}, ["circle"], id="svg-text-matched-local"),
        pytest.param("//svg:rect", {"svg": _SVG}, ["rect"], id="svg-second-child"),
        pytest.param("//s:circle", {"s": _SVG}, ["circle"], id="prefix-name-is-arbitrary"),
        pytest.param("//m:math", {"m": _MATHML}, ["math"], id="mathml-atom-matched-local"),
        pytest.param("//m:mi", {"m": _MATHML}, ["mi"], id="mathml-leaf"),
        pytest.param("//svg:circle | //m:mi", {"svg": _SVG, "m": _MATHML}, ["circle", "mi"], id="two-prefixes"),
        pytest.param("/html/body/svg:svg", {"svg": _SVG}, ["svg"], id="prefixed-step-in-path"),
        # a prefix bound to the empty URI selects the null (HTML) namespace
        pytest.param("//h:p", {"h": ""}, ["p"], id="null-namespace-prefix-matches-html"),
        pytest.param("//h:p", {"h": _XHTML}, ["p"], id="xhtml-prefix-matches-html"),
        pytest.param("//h:*", {"h": _XHTML}, ["html", "head", "body", "p"], id="xhtml-wildcard-skips-foreign"),
        pytest.param("//*[self::h:p]", {"h": _XHTML}, ["p"], id="xhtml-prefix-in-predicate"),
        pytest.param("/h:html/h:body/s:svg", {"h": _XHTML, "s": _SVG}, ["svg"], id="xhtml-steps-to-svg"),
        # a same-length-but-different bound prefix is skipped; a later exact entry still resolves
        pytest.param("//svg:circle", {"abc": _MATHML, "svg": _SVG}, ["circle"], id="same-length-prefix-distinguished"),
    ],
)
def test_prefixed_match(ns_doc: turbohtml.Node, expr: str, mapping: dict[str, str], expected: list[str]) -> None:
    assert tags(ns_doc.xpath(expr, namespaces=mapping)) == expected


@pytest.mark.parametrize(
    ("expr", "mapping"),
    [
        pytest.param("//svg:circle", {"svg": _MATHML}, id="wrong-uri-for-prefix"),
        pytest.param("//svg:p", {"svg": _SVG}, id="html-local-name-not-in-svg-ns"),
        pytest.param("//html:circle", {"html": ""}, id="svg-element-not-in-null-ns"),
        pytest.param("//h:circle", {"h": _XHTML}, id="svg-element-not-in-xhtml"),
        pytest.param("//h:mi", {"h": _XHTML}, id="mathml-element-not-in-xhtml"),
        # a URI the same length as the XHTML one but differing in content is not it
        pytest.param("//h:p", {"h": "http://www.w3.org/1999/XHTML"}, id="same-length-near-miss-xhtml"),
        pytest.param("//svg:nope", {"svg": _SVG}, id="no-such-local-name"),
        pytest.param("//c:circle", {"c": "urn:custom"}, id="custom-uri-matches-no-element"),
        # a URI the same length as the SVG one but differing in content is not the SVG namespace
        pytest.param("//c:circle", {"c": "http://www.w3.org/2000/SVG"}, id="same-length-near-miss-uri"),
        pytest.param("//xml:circle", {}, id="implicit-xml-prefix-matches-no-element"),
    ],
)
def test_prefixed_no_match(ns_doc: turbohtml.Node, expr: str, mapping: dict[str, str]) -> None:
    assert ns_doc.xpath(expr, namespaces=mapping) == []


@pytest.mark.parametrize(
    "mapping",
    [
        pytest.param({}, id="empty-mapping"),
        pytest.param({"other": _SVG}, id="mapping-lacks-prefix"),
        pytest.param({"abc": _SVG}, id="same-length-prefix-only"),
    ],
)
def test_undefined_prefix_raises(ns_doc: turbohtml.Node, mapping: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        ns_doc.xpath("//svg:circle", namespaces=mapping)


def test_undefined_prefix_raises_without_mapping(ns_doc: turbohtml.Node) -> None:
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        ns_doc.xpath("//svg:circle")


@pytest.mark.parametrize(
    ("namespaces", "message"),
    [
        pytest.param([("svg", _SVG)], "namespaces must be a dict", id="not-a-dict"),
        pytest.param({"svg": 1}, "map str prefixes to str URIs", id="non-str-value"),
        pytest.param({1: _SVG}, "map str prefixes to str URIs", id="non-str-key"),
    ],
)
def test_namespaces_type_errors(
    ns_doc: turbohtml.Node, namespaces: list[tuple[str, str]] | dict[str | int, str | int], message: str
) -> None:
    with pytest.raises(TypeError, match=message):
        # a wrong-typed mapping exercises the TypeError path the C binding guards
        ns_doc.xpath("//svg:circle", namespaces=namespaces)  # ty: ignore[invalid-argument-type]


def test_unprefixed_name_test_is_namespace_agnostic(ns_doc: turbohtml.Node) -> None:
    # Without a prefix the test matches by local name in any namespace, as before.
    assert tags(ns_doc.xpath("//circle")) == ["circle"]
    assert tags(ns_doc.xpath("//circle", namespaces={"svg": _SVG})) == ["circle"]


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param("//foreignObject", ["foreignObject"], id="svg-builtin-atom-mixed-case"),
        pytest.param("//foreignobject", [], id="svg-builtin-atom-lowercase"),
        pytest.param("//linearGradient", ["linearGradient"], id="svg-unknown-atom-mixed-case"),
        pytest.param("//lineargradient", [], id="svg-unknown-atom-lowercase"),
        pytest.param("//svg", ["svg"], id="svg-builtin-atom-lowercase-spelling"),
        pytest.param("//SVG", [], id="svg-uppercase"),
        pytest.param("//foreignObject/p", ["p"], id="html-element-below-foreign-object"),
    ],
)
def test_foreign_element_name_test_is_case_sensitive(expr: str, expected: list[str]) -> None:
    document = parse("<svg><foreignObject><p>x</p></foreignObject><linearGradient/></svg>")
    assert tags(document.xpath(expr)) == expected


def test_prefixed_attribute_never_matches(ns_doc: turbohtml.Node) -> None:
    # HTML attributes carry no namespace, so a prefixed attribute test selects nothing,
    # while the unprefixed name still reads the attribute value.
    assert ns_doc.xpath("//svg:svg/@svg:width", namespaces={"svg": _SVG}) == []
    assert ns_doc.xpath("//svg:svg/@width", namespaces={"svg": _SVG}) == ["10"]


_XML_NS: Final[str] = "http://www.w3.org/XML/1998/namespace"


@pytest.mark.parametrize(
    ("markup", "expr", "namespaces", "expected"),
    [
        pytest.param("<r><d xml:lang='en'/></r>", "//@xml:lang", None, ["en"], id="xml-tree-implicit-prefix"),
        pytest.param("<r><d xml:lang='en'/></r>", "//@x:lang", {"x": _XML_NS}, ["en"], id="xml-tree-rebound-prefix"),
        pytest.param("<r><d xml:lang='en'/></r>", "//@xml:space", None, [], id="xml-tree-other-local-name"),
        pytest.param("<r><d xml:lang='en'/></r>", f"//@xml:{'z' * 130}", None, [], id="xml-tree-overlong-local-name"),
        pytest.param("<r><d xml:lang='en'/></r>", "//@x:lang", {"x": "urn:x"}, [], id="xml-tree-other-namespace"),
    ],
)
def test_xml_namespace_attribute_test_on_xml_tree(
    markup: str, expr: str, namespaces: dict[str, str] | None, expected: list[str]
) -> None:
    assert parse_xml(markup).xpath(expr, namespaces=namespaces) == expected


def test_xml_namespace_attribute_test_on_html_tree_matches_foreign_elements_only() -> None:
    # the HTML parser puts xml:lang in the XML namespace only on a foreign element
    document = parse('<p xml:lang="de">x</p><svg xml:lang="it"></svg>')
    assert document.xpath("//@xml:lang") == ["it"]


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param("//@x:href", ["s", "m"], id="xlink-name"),
        pytest.param("//@x:*", ["s", "T", "m"], id="xlink-wildcard"),
        pytest.param("//*[@x:href]/@x:title", ["T"], id="xlink-predicate"),
        pytest.param(f"//@x:{'z' * 130}", [], id="xlink-overlong-local-name"),
        pytest.param("//@xml:foo", [], id="xml-name-the-table-leaves-out"),
        pytest.param("//@xml:*", ["it"], id="xml-wildcard-leaves-out-unlisted-names"),
    ],
)
def test_adjusted_foreign_attribute_name_tests(expr: str, expected: list[str]) -> None:
    # HTML's "adjust foreign attributes" puts the attributes it lists on SVG and MathML elements in XLink or the XML
    # namespace; the same spelling elsewhere, or a name it does not list, stays in no namespace
    document = parse(
        '<p xlink:href="h" xml:lang="de">t</p><svg xml:lang="it" xml:foo="f">'
        '<a xlink:href="s" xlink:title="T" xlink:foo="F" foo:href="B"/></svg><math><mi xlink:href="m"/></math>'
    )
    assert document.xpath(expr, namespaces={"x": _XLINK}) == expected


@pytest.mark.parametrize("expr", [pytest.param("//@x:href", id="name"), pytest.param("//@x:*", id="wildcard")])
def test_xlink_attribute_test_on_xml_tree_without_declarations(expr: str) -> None:
    # only an edit gives an XML tree a prefixed name no declaration binds, and that binds the prefix to nothing
    document = parse_xml("<r/>")
    one(document, "/r").attrs["xlink:href"] = "a"
    assert document.xpath(expr, namespaces={"x": _XLINK}) == []


@pytest.mark.parametrize(
    "root",
    [
        pytest.param("<r/>", id="no-declarations"),
        pytest.param('<r xmlns="urn:d"/>', id="default-namespace"),
        pytest.param('<r xmlns:q="urn:q"/>', id="other-declaration"),
    ],
)
def test_foreign_element_moved_into_xml_tree_keeps_its_namespace(root: str) -> None:
    # the XML serializer declares the namespace an HTML parse gave an SVG or MathML element and its adjusted
    # attributes wherever the element moves, so XPath reads the same one rather than the declarations around it
    document = parse_xml(root)
    page = parse('<svg><a xlink:href="H"/></svg><math><mi/></math>')
    one(document, "/*").append(one(page, "//svg"))
    one(document, "/*").append(one(page, "//math"))
    namespaces = {"s": _SVG, "m": _MATHML, "x": _XLINK}
    found = [
        document.xpath("namespace-uri(/*/*[1])"),
        document.xpath("namespace-uri(/*/*[2])"),
        document.xpath("namespace-uri(//@*)"),
        document.xpath("count(//s:a | //m:mi)", namespaces=namespaces),
        document.xpath("count(//@x:href)", namespaces=namespaces),
        document.xpath("count(//@x:*)", namespaces=namespaces),
    ]
    assert found == [_SVG, _MATHML, _XLINK, 2.0, 1.0, 1.0]


_NS_WILDCARD_MARKUP: Final[str] = (
    '<r xmlns:n="urn:n" xmlns:m="urn:m"><n:a n:x="1" m:y="2" z="3" xml:lang="en"/><m:b/>'
    '<n:c><d xmlns="urn:n"/></n:c><e/></r>'
)


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param("//n:*", ["n:a", "n:c", "d"], id="descendant-with-default-namespace"),
        pytest.param("/r/child::n:*", ["n:a", "n:c"], id="child-axis"),
        pytest.param("//*[self::m:*]", ["m:b"], id="self-axis"),
        pytest.param("(//n:*)[2]", ["n:c"], id="positional"),
        pytest.param("//q:*", [], id="namespace-no-element-is-in"),
        pytest.param("/n:*", [], id="from-the-root"),
    ],
)
def test_xml_namespace_wildcard_selects_elements(expr: str, expected: list[str]) -> None:
    namespaces: Final[dict[str, str]] = {"n": "urn:n", "m": "urn:m", "q": "urn:q"}
    assert tags(parse_xml(_NS_WILDCARD_MARKUP).xpath(expr, namespaces=namespaces)) == expected


@pytest.mark.parametrize(
    ("parser", "markup", "expr", "expected"),
    [
        pytest.param(parse_xml, _NS_WILDCARD_MARKUP, "//@n:*", ["1"], id="bound-namespace"),
        pytest.param(parse_xml, _NS_WILDCARD_MARKUP, "//@m:*", ["2"], id="other-bound-namespace"),
        pytest.param(parse_xml, _NS_WILDCARD_MARKUP, "//@xml:*", ["en"], id="xml-namespace"),
        pytest.param(parse_xml, _NS_WILDCARD_MARKUP, "//*/namespace::n:*", [], id="namespace-nodes-have-no-namespace"),
        pytest.param(parse_xml, "<r xml:lang='en' a='1'/>", "//@xml:*", ["en"], id="xml-tree-without-declarations"),
        pytest.param(parse_xml, "<r width='1' xml:lang='en'/>", "//@xml:*", ["en"], id="xml-tree-longer-other-name"),
        pytest.param(parse_xml, "<r xml:lang='en' a='1'/>", "//@n:*", [], id="no-declarations-other-namespace"),
        pytest.param(
            parse, '<p xml:lang="de" a="1">x</p><svg xml:lang="it" width="2"></svg>', "//@xml:*", ["it"], id="html"
        ),
        pytest.param(parse, "<svg b='2'></svg>", "//@n:*", [], id="html-tree-other-namespace"),
    ],
)
def test_namespace_wildcard_selects_attributes(
    parser: Callable[[str], turbohtml.Node], markup: str, expr: str, expected: list[str]
) -> None:
    assert parser(markup).xpath(expr, namespaces={"n": "urn:n", "m": "urn:m"}) == expected


@pytest.mark.parametrize(
    ("expr", "mapping", "expected"),
    [
        pytest.param("//svg:*", {"svg": _SVG}, ["svg", "circle", "rect"], id="svg"),
        pytest.param("//m:*", {"m": _MATHML}, ["math", "mi"], id="mathml"),
        pytest.param("//h:*[@id]", {"h": ""}, ["p"], id="null-namespace-is-html"),
        pytest.param("//c:*", {"c": "urn:custom"}, [], id="custom-uri"),
    ],
)
def test_namespace_wildcard_on_an_html_tree(
    ns_doc: turbohtml.Node, expr: str, mapping: dict[str, str], expected: list[str]
) -> None:
    assert tags(ns_doc.xpath(expr, namespaces=mapping)) == expected


@pytest.mark.parametrize(("expr", "expected"), [pytest.param("/.", 1, id="self"), pytest.param("/..", 0, id="parent")])
def test_abbreviated_step_after_the_root(expr: str, expected: int) -> None:
    assert len(cast("list[object]", parse_xml("<r/>").xpath(expr))) == expected


@pytest.mark.parametrize(
    ("expr", "message"),
    [
        pytest.param("//p:*", "undefined namespace prefix", id="unbound-prefix"),
        pytest.param("//n :*", "invalid character", id="space-before-colon"),
        pytest.param("//n: *", "invalid character", id="space-after-colon"),
        pytest.param("$n:*", "expected a name after", id="variable"),
        pytest.param("n:*()", "unexpected trailing tokens", id="function-call"),
    ],
)
def test_namespace_wildcard_rejects(expr: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_xml(_NS_WILDCARD_MARKUP).xpath(expr, namespaces={"n": "urn:n"})


@pytest.mark.parametrize("expression", ["boolean(ancestor::article)", "boolean(../nav) and boolean(self::a)"])
def test_xml_name_tests_between_attribute_writes(expression: str, work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], int]:
        links = parse_xml(f'<article xmlns:x="urn:x"><nav/>{"<a/>" * size}</article>').select("a")

        def update() -> int:
            for link in links:
                assert link.xpath(expression) is True
                link.attrs["rel"] = "nofollow"
            return len(links)

        return update

    assert build(2)() == 2
    work_steps.assert_linear(build, (100, 400))


def test_attribute_name_after_namespace_edit() -> None:
    document = parse_xml('<r xmlns:x="urn:x"><a x:href="one"/></r>')
    assert document.xpath("//@x:href", namespaces={"x": "urn:x"}) == ["one"]
    one(document, "/r").attrs["xmlns:x"] = "urn:y"
    assert document.xpath("//@x:href", namespaces={"x": "urn:y"}) == ["one"]


def test_xml_name_after_removing_declaration() -> None:
    document = parse_xml('<r xmlns:x="urn:x"><x:a/></r>')
    assert document.xpath("count(//x:a)", namespaces={"x": "urn:x"}) == 1
    del one(document, "/r").attrs["xmlns:x"]
    assert document.xpath("count(//x:a)", namespaces={"x": "urn:x"}) == 0


def test_xml_attribute_renamed_between_name_tests() -> None:
    document = parse_xml('<r xmlns:x="urn:x"><a x:old="one"/></r>')
    assert document.xpath("//@x:old", namespaces={"x": "urn:x"}) == ["one"]
    element = one(document, "//a")
    del element.attrs["x:old"]
    element.attrs["x:new"] = "two"
    assert document.xpath("//@x:new", namespaces={"x": "urn:x"}) == ["two"]


@pytest.mark.parametrize("edits", [pytest.param({}, id="rename"), pytest.param({"k": "2"}, id="rename-then-write")])
def test_xml_name_after_rename(edits: dict[str, str]) -> None:
    document = parse_xml('<r xmlns:x="urn:x" xmlns:y="urn:y"><x:a k="1"/></r>')
    namespaces = {"x": "urn:x", "y": "urn:y"}
    assert document.xpath("count(//x:a)", namespaces=namespaces) == 1
    element = one(document, "/r/*")
    element.tag = "y:a"
    element.attrs.update(edits)
    assert document.xpath("count(//x:a) + 10 * count(//y:a)", namespaces=namespaces) == 10


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda _link, spare: spare.extract(), id="unlink-in-another-tree"),
        pytest.param(lambda link, _spare: link.extract(), id="unlink-in-the-same-tree"),
        pytest.param(lambda _link, _spare: sanitize("<p><script>x</script>y</p>"), id="sanitize"),
    ],
)
def test_xml_name_tests_between_unlinks(edit: Callable[[Element, Element], object], work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], int]:
        links = parse_xml(f'<r xmlns:x="urn:x">{"<x:a/>" * size}</r>').select("r > *")
        spares = parse_xml(f"<o>{'<i/>' * size}</o>").select("i")

        def update() -> int:
            for link, spare in zip(links, spares, strict=True):
                assert link.xpath("boolean(self::x:a)", namespaces={"x": "urn:x"}) is True
                edit(link, spare)
            return len(links)

        return update

    assert build(2)() == 2
    work_steps.assert_linear(build, (100, 400))


def test_xml_name_tests_on_inserted_elements(work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], int]:
        root = one(parse_xml(f'<r xmlns:x="urn:x">{"<b/>" * size}</r>'), "/r")

        def update() -> int:
            for _ in range(size):
                element = Element("x:a")
                root.append(element)
                assert element.xpath("boolean(self::x:a)", namespaces={"x": "urn:x"}) is True
            return size

        return update

    assert build(2)() == 2
    work_steps.assert_linear(build, (100, 400))


def test_xml_name_tests_on_moved_elements(work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], int]:
        document = parse_xml(f'<r xmlns:x="urn:x"><q xmlns:x="urn:y"/>{"<x:a/>" * size}</r>')
        target = one(document, "/r/q")
        links = document.select("r > *")[1:]

        def update() -> int:
            for link in links:
                target.append(link)
                assert link.xpath("boolean(self::x:a)", namespaces={"x": "urn:y"}) is True
            return len(links)

        return update

    assert build(2)() == 2
    work_steps.assert_linear(build, (100, 400))


@pytest.mark.parametrize("added", [pytest.param({}, id="same-attributes"), pytest.param({"j": "3"}, id="more")])
def test_xml_name_after_moving_under_another_binding(added: dict[str, str]) -> None:
    document = parse_xml('<r><p xmlns:x="urn:x"><x:a><x:b k="1" x:k="2"/></x:a></p><q xmlns:x="urn:y"/></r>')
    namespaces = {"x": "urn:x", "y": "urn:y"}
    elements = "concat(count(//x:a), count(//x:b), count(//y:a), count(//y:b))"
    attributes = "concat(count(//@x:k), count(//@y:k))"
    assert document.xpath(f"concat({elements}, {attributes})", namespaces=namespaces) == "110010"
    one(document, "//*[@k]").attrs.update(added)
    one(document, "/r/q").append(one(document, "/r/p/*"))
    assert document.xpath(elements, namespaces=namespaces) == "0011"
    assert document.xpath(attributes, namespaces=namespaces) == "01"


def test_xml_name_after_inserting_an_element_queried_while_detached() -> None:
    document = parse_xml('<r><p xmlns:x="urn:x"><x:a/></p><q xmlns:x="urn:y"/></r>')
    element = one(document, "/r/p/*").extract()
    namespaces = {"x": "urn:x", "y": "urn:y"}
    assert element.xpath("count(self::x:a) + count(self::y:a)", namespaces=namespaces) == 0
    one(document, "/r/q").append(element)
    assert document.xpath("count(//x:a) + 10 * count(//y:a)", namespaces=namespaces) == 10


def test_xml_name_after_inserting_one_of_many_elements_queried_while_detached() -> None:
    document = parse_xml(f'<r xmlns:x="urn:x"><q xmlns:x="urn:y"/>{"<x:a/>" * 70}</r>')
    detached = [element.extract() for element in document.select("r > *")[1:]]
    assert sum(cast("float", element.xpath("count(self::x:a)", namespaces={"x": "urn:x"})) for element in detached) == 0
    one(document, "/r/q").append(detached[0])
    assert document.xpath("count(//y:a)", namespaces={"y": "urn:y"}) == 1


def test_xml_name_after_unwrapping_the_declaring_element() -> None:
    document = parse_xml('<r xmlns:x="urn:y"><p xmlns:x="urn:x"><x:a/></p></r>')
    namespaces = {"x": "urn:x", "y": "urn:y"}
    assert document.xpath("count(//x:a) + 10 * count(//y:a)", namespaces=namespaces) == 1
    one(document, "/r/p").unwrap()
    assert document.xpath("count(//x:a) + 10 * count(//y:a)", namespaces=namespaces) == 10


def test_xml_name_of_an_element_added_after_a_decompose() -> None:
    document = parse_xml('<r xmlns:x="urn:x"><p xmlns:x="urn:y"><x:a/></p></r>')
    namespaces = {"x": "urn:x", "y": "urn:y"}
    assert document.xpath("count(//x:a) + 10 * count(//y:a)", namespaces=namespaces) == 10
    one(document, "/r/p").decompose()
    one(document, "/r").append(Element("x:a"))
    assert document.xpath("count(//x:a) + 10 * count(//y:a)", namespaces=namespaces) == 1


def test_xml_default_namespace_after_moves() -> None:
    document = parse_xml('<r xmlns="urn:d"><p xmlns="urn:e"><a><b/></a></p><q xmlns=""/></r>')
    namespaces = {"d": "urn:d", "e": "urn:e"}
    expression = "concat(count(//e:a), count(//e:b), count(//d:a), count(//d:b), count(//a), count(//b))"
    assert document.xpath(expression, namespaces=namespaces) == "110000"
    one(document, "/*/*[2]").append(one(document, "/*/*[1]/*"))
    assert document.xpath(expression, namespaces=namespaces) == "000011"
    one(document, "/*").append(one(document, "/*/*[2]/*"))
    assert document.xpath(expression, namespaces=namespaces) == "001100"


def test_xml_attribute_test_after_a_callback_adds_an_attribute() -> None:
    document = parse_xml('<r xmlns:x="urn:x"><a x:k="1"/><a j="0"/></r>')
    later = document.select("a")[1]

    def add(_context: SimpleNamespace) -> bool:
        later.attrs["x:k"] = "2"
        return True

    result = document.xpath("//a/@x:k[add()]", namespaces={"x": "urn:x"}, extensions={(None, "add"): add})
    assert result == ["1", "2"]


def _insert_queried_while_detached(element: Element, target: Element, _spare: Element) -> None:
    element.extract()
    assert not element.xpath("namespace-uri()")
    target.append(element)


@pytest.mark.parametrize(
    ("edit", "uri"),
    [
        pytest.param(lambda element, target, _spare: target.append(element), "urn:y", id="move"),
        pytest.param(_insert_queried_while_detached, "urn:y", id="detached-then-inserted"),
        pytest.param(lambda _element, _target, spare: spare.extract(), "urn:x", id="unlink-in-another-tree"),
    ],
)
def test_xml_namespace_reads_after_structure_edits(
    edit: Callable[[Element, Element, Element], object], uri: str
) -> None:
    document = parse_xml('<r><p xmlns:x="urn:x"><x:a x:k="1"/></p><q xmlns:x="urn:y"/></r>')
    element = one(document, "/r/p/*")
    expression = "concat(namespace-uri(), '|', namespace-uri(@*), '|', local-name(@*), '|', count(self::u:*|@u:*))"
    assert element.xpath(expression, namespaces={"u": "urn:x"}) == "urn:x|urn:x|k|2"
    edit(element, one(document, "/r/q"), one(parse_xml("<o><i/></o>"), "/o/i"))
    assert element.xpath(expression, namespaces={"u": uri}) == f"{uri}|{uri}|k|2"


def test_xml_name_functions_after_an_attribute_write() -> None:
    element = one(parse_xml('<r xmlns:x="urn:x"><x:a/></r>'), "/r/*")
    assert element.xpath("local-name()") == "a"
    element.attrs["x:k"] = "1"
    assert element.xpath("concat(local-name(), '|', namespace-uri(@*), '|', local-name(@*))") == "a|urn:x|k"


_IN_SCOPE_MARKUP: Final[str] = (
    '<r xmlns="urn:d" xmlns:a="urn:a"><p xmlns:b="urn:b" xmlns:a="urn:a2"><q xmlns=""/></p></r>'
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("/*", [("xml", _XML_NS), ("", "urn:d"), ("a", "urn:a")], id="root"),
        pytest.param("/*/*", [("xml", _XML_NS), ("b", "urn:b"), ("a", "urn:a2"), ("", "urn:d")], id="shadowing"),
        pytest.param("/*/*/*", [("xml", _XML_NS), ("b", "urn:b"), ("a", "urn:a2")], id="undeclared-default"),
    ],
)
def test_xml_namespace_axis_lists_in_scope_namespaces(path: str, expected: list[tuple[str, str]]) -> None:
    element = one(parse_xml(_IN_SCOPE_MARKUP), path)
    assert element.xpath("count(namespace::*)") == len(expected)
    names = "concat(name(namespace::*[{at}]), '|', local-name(namespace::*[{at}]), '|', namespace::*[{at}])"
    assert [element.xpath(names.format(at=at)) for at in range(1, len(expected) + 1)] == [
        f"{prefix}|{prefix}|{uri}" for prefix, uri in expected
    ]
    assert element.xpath("namespace::*") == [uri for _, uri in expected]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("string(/*/*/namespace::a)", "urn:a2", id="named-prefix"),
        pytest.param("count(/*/*/namespace::missing)", 0.0, id="unknown-prefix"),
        pytest.param("count(/*/*/namespace::node())", 4.0, id="node-test"),
        pytest.param("count(/*/*/namespace::text())", 0.0, id="text-test"),
        pytest.param("namespace-uri(/*/*/namespace::b)", "", id="no-namespace-uri"),
        pytest.param("name((/*/*/@* | /*/*/namespace::*)[1])", "xml", id="namespace-nodes-before-attributes"),
        pytest.param("count(/*/*/@* | /*/*/namespace::*)", 4.0, id="declarations-only-on-namespace-axis"),
        pytest.param("count(//namespace::*[name() = 'b']/..)", 2.0, id="parent-of-namespace-node"),
        pytest.param("count(//namespace::*)", 10.0, id="every-element"),
    ],
)
def test_xml_namespace_axis_node_tests(expression: str, expected: str | float) -> None:
    assert parse_xml(_IN_SCOPE_MARKUP).xpath(expression) == expected


_DECLARING_MARKUP: Final[str] = (
    '<r xmlns="urn:d" xmlns:p="urn:p" a="1" class="k"><s xmlns="" xmlns:p="urn:q" p:b="2" c="3"/><t xmlns:p="urn:p"/>'
    "</r>"
)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("count(/*/@*)", 2.0, id="wildcard"),
        pytest.param("count(/*/attribute::*)", 2.0, id="axis-name"),
        pytest.param("count(/*/@node())", 2.0, id="node-test"),
        pytest.param("count(//@*)", 4.0, id="descendants"),
        pytest.param("count(//t/@*)", 0.0, id="only-declarations"),
        pytest.param("count(//@xmlns)", 0.0, id="default-declaration-by-name"),
        pytest.param("count(//*[@*])", 2.0, id="predicate"),
        pytest.param("count(//@*[name() = 'xmlns' or starts-with(name(), 'xmlns:')])", 0.0, id="no-declaration-names"),
        pytest.param("name(/*/*[1]/@*[1])", "p:b", id="first-position"),
        pytest.param("name(/*/*[1]/@*[last()])", "c", id="last-position"),
        pytest.param("count(/*/*[1]/@*[position() = 2])", 1.0, id="position"),
        pytest.param("concat(local-name((//@*)[3]), '|', namespace-uri((//@*)[3]))", "b|urn:q", id="name-functions"),
        pytest.param("name((/*/*[1]/@* | /*/*[1]/namespace::*)[2])", "p", id="union-order"),
        pytest.param("count(/*/*[1]/@* | /*/*[1]/namespace::*)", 4.0, id="union-count"),
        pytest.param("count(//namespace::*)", 8.0, id="namespace-axis-unchanged"),
        pytest.param("string(//t/@*)", "", id="string-value"),
        pytest.param("count(/*/@x:*)", 0.0, id="xmlns-namespace-wildcard"),
        pytest.param("count(//@x:p)", 0.0, id="xmlns-namespace-name"),
    ],
)
def test_xml_attribute_axis_leaves_out_declarations(expression: str, expected: str | float) -> None:
    namespaces: Final[dict[str, str]] = {"x": "http://www.w3.org/2000/xmlns/"}
    assert parse_xml(_DECLARING_MARKUP).xpath(expression, namespaces=namespaces) == expected


def test_xml_attribute_axis_of_an_element_with_only_declarations() -> None:
    assert parse_xml('<a><b xmlns="" xmlns:q="urn:C"/></a>').xpath("count(/a/b/@*)") == 0


def test_xml_attribute_axis_keeps_names_that_only_start_like_a_declaration() -> None:
    markup: Final[str] = '<r xmlns:p="urn:p" xmlnsxy="1" xmlnsx="2" xmlnz="3" other="4" xm="5"/>'
    assert parse_xml(markup).xpath("//@*") == ["1", "2", "3", "4", "5"]


def test_xml_attribute_axis_results_keep_their_values() -> None:
    document = parse_xml(_DECLARING_MARKUP)
    assert document.xpath("//@*") == ["1", "k", "2", "3"]
    assert one(document, "/*/*[1]").attrs == {"xmlns": "", "xmlns:p": "urn:q", "p:b": "2", "c": "3"}


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param('<r xmlns:p="urn:p"/>', id="prefixed"),
        pytest.param('<r xmlns="urn:d"/>', id="default"),
        pytest.param('<r xmlns=""/>', id="undeclared-default"),
    ],
)
def test_xml_attribute_axis_after_adding_a_declaration(markup: str) -> None:
    root = one(parse_xml(markup), "/*")
    assert root.xpath("count(@*)") == 0
    root.attrs["xmlns:q"] = "urn:q"
    root.attrs["k"] = "1"
    assert root.xpath("count(@*)") == 1


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param('<html xmlns="http://www.w3.org/1999/xhtml" xmlns:q="urn:q">', 2.0, id="html-element-keeps"),
        pytest.param('<p xmlns:xlink="urn:x" a="1">', 2.0, id="html-element-keeps-xlink"),
        pytest.param(
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" a="1"/>',
            1.0,
            id="svg-leaves-out-adjusted",
        ),
        pytest.param('<svg xmlns:q="urn:q" a="1"/>', 2.0, id="svg-keeps-unadjusted-prefix"),
        pytest.param(
            '<svg xmlns:xlinq="urn:q" xmlnsx="1" xmlnz="2" other="3" xm="4"/>', 5.0, id="svg-keeps-near-miss-names"
        ),
        pytest.param('<svg xmlns="http://www.w3.org/2000/svg"/>', 0.0, id="svg-default-only"),
        pytest.param('<math xmlns:xlink="http://www.w3.org/1999/xlink" a="1"/>', 1.0, id="mathml-leaves-out-xlink"),
        pytest.param('<svg a="1"/>', 1.0, id="no-declaration-interned"),
    ],
)
def test_html_attribute_axis_leaves_out_xmlns_namespace(markup: str, expected: float) -> None:
    assert parse(markup).xpath("count(//body//@* | /html/@*)") == expected


_XML_DECLARING: Final[str] = '<e xmlns:p="urn:p" xmlns="urn:d" p:a="1" b="2"/>'
_SVG_DECLARING: Final[str] = '<svg xmlns:xlink="urn:x" xmlns="urn:s" a="1"/>'


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda size: parse_xml(f"<r>{_XML_DECLARING * size}</r>"), id="xml"),
        pytest.param(lambda size: parse(_SVG_DECLARING * size), id="html"),
    ],
)
def test_attribute_axis_leaving_out_declarations_stays_linear(
    build: Callable[[int], Document], work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda size: partial(build(size).xpath, "count(//*[@*]/@*)"), (500, 2000))


def test_xml_namespace_axis_many_declarations() -> None:
    declarations = " ".join(f'xmlns:p{at}="urn:{at}"' for at in range(12))
    element = one(parse_xml(f'<r xmlns:xml="{_XML_NS}" {declarations}/>'), "/r")
    assert element.xpath("namespace::*") == [_XML_NS, *(f"urn:{at}" for at in range(12))]


def test_xml_namespace_axis_after_edits() -> None:
    document = parse_xml('<r xmlns:a="urn:a"><p xmlns:a="urn:b"><q/></p><s/></r>')
    element = one(document, "//q")
    assert element.xpath("string(namespace::a)") == "urn:b"
    one(document, "/r/s").append(element)
    assert element.xpath("string(namespace::a)") == "urn:a"
    one(document, "/r").attrs["xmlns:a"] = "urn:c"
    assert element.xpath("string(namespace::a)") == "urn:c"
    del one(document, "/r").attrs["xmlns:a"]
    assert element.xpath("count(namespace::*)") == 1


def test_xml_namespace_node_dropped_mid_evaluation() -> None:
    root = one(parse_xml('<r xmlns:a="urn:a"/>'), "/r")

    def drop(_context: SimpleNamespace) -> bool:
        root.attrs.pop("xmlns:a", None)
        return True

    result = root.xpath("namespace::*[drop()]", extensions={(None, "drop"): drop})
    assert result == [_XML_NS, ""]


def test_html_namespace_axis_holds_xml_and_the_element_namespace() -> None:
    assert parse('<p xmlns:a="urn:a">x</p>').xpath("//p/namespace::*") == [_XML_NS, _XHTML]


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param("<p>x</p>", _XHTML, id="html"),
        pytest.param("<svg><g/></svg>", "http://www.w3.org/2000/svg", id="svg"),
        pytest.param("<math><mi/></math>", "http://www.w3.org/1998/Math/MathML", id="mathml"),
    ],
)
def test_html_namespace_axis_default_node_names_the_element_namespace(markup: str, expected: str) -> None:
    body = one(parse(markup), "//body")
    assert body.xpath("string(*/namespace::*[name() = ''])") == expected
    assert body.xpath("count(//namespace::*)") == 2 * body.xpath("count(//*)")


def test_namespace_nodes_a_step_holds_are_bounded() -> None:
    # every child has 201 namespace nodes, 4.2 million in all, past the 64 MiB the step's node-set may hold
    with pytest.raises(ValueError, match="namespace node memory limit"):
        _declaring_root(200, 21_000).xpath("//namespace::* = 'urn:none'")


def _declaring_root(prefixes: int, children: int) -> Document:
    declarations = " ".join(f'xmlns:p{at}="urn:{at}"' for at in range(prefixes))
    return parse_xml(f"<r {declarations}>{'<e/>' * children}</r>")


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("count(//namespace::*)", 21_001 * 201.0, id="count"),
        pytest.param("count(/r/e/namespace::p7)", 21_000.0, id="count-named"),
        pytest.param("boolean(/r/e/namespace::*)", True, id="exists"),
        pytest.param("string(/r/e/namespace::*)", _XML_NS, id="string"),
        pytest.param("string(number(/r/e/namespace::*))", "NaN", id="number"),
        pytest.param("string-length(/r/e/namespace::p199)", 7.0, id="string-length"),
        pytest.param("normalize-space(/r/e/namespace::p3)", "urn:3", id="normalize-space"),
        pytest.param("name(/r/e/namespace::p9)", "p9", id="name"),
        pytest.param("local-name(/r/e/namespace::p12)", "p12", id="local-name"),
        pytest.param("namespace-uri(/r/e/namespace::*)", "", id="namespace-uri"),
    ],
)
def test_namespace_nodes_read_but_not_held(expression: str, expected: float | str) -> None:
    # the 4.2 million namespace nodes are counted, tested or read from the first, not held
    assert _declaring_root(200, 21_000).xpath(expression) == expected


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("count(//e[count(namespace::*) = 0])", id="node-set-per-child"),
        pytest.param("count(//e/namespace::*)", id="counted-unheld"),
    ],
)
def test_namespace_nodes_count_toward_operation_limit(expression: str) -> None:
    # each child has 5,001 namespace nodes, 55 million of them
    with pytest.raises(ValueError, match="evaluation exceeded the operation limit"):
        _declaring_root(5_000, 11_000).xpath(expression)


def test_namespace_scope_climbs_count_toward_operation_limit() -> None:
    # each of the 25,000 nested elements redeclares one prefix, so finding its two namespace nodes climbs and reads a
    # declaration at every level above it: 312 million of each
    depth = 25_000
    opening = '<e xmlns:q="urn:q">'
    document = parse_xml(f"<r>{opening * depth}{'</e>' * depth}</r>")
    with pytest.raises(ValueError, match="evaluation exceeded the operation limit"):
        document.xpath("count(//e[count(namespace::*) = 0])")


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("count(namespace::*)", 3.0, id="context"),
        pytest.param("count(*/namespace::*)", 4.0, id="child"),
        pytest.param("count(//namespace::*)", 10.0, id="every-element"),
        pytest.param("count(.//namespace::b)", 2.0, id="named"),
        pytest.param("count(//@*/namespace::*)", 0.0, id="attribute-has-none"),
        pytest.param("count(//namespace::*/namespace::*)", 0.0, id="namespace-node-has-none"),
        pytest.param("count(//namespace::text())", 0.0, id="text-test"),
        pytest.param("count((//*)[2]/namespace::*)", 4.0, id="filtered-base"),
        pytest.param("count(//namespace::*[1])", 3.0, id="predicate-holds"),
        pytest.param("count(/)", 1.0, id="no-step"),
        pytest.param("string(namespace::*)", _XML_NS, id="first-of-context"),
        pytest.param("string(*/*/namespace::a)", "urn:a2", id="first-nested"),
        pytest.param("name(*/namespace::*[2])", "b", id="first-with-predicate"),
        pytest.param("name(@x)", "", id="first-of-other-axis"),
        pytest.param("boolean(*/*/namespace::b)", True, id="exists"),
        pytest.param("boolean(*/*/namespace::d)", False, id="exists-none"),
        pytest.param("count(*/*[namespace::b])", 1.0, id="exists-predicate"),
    ],
)
def test_xml_namespace_axis_read_from_context(expression: str, expected: str | float) -> None:
    assert one(parse_xml(_IN_SCOPE_MARKUP), "/*").xpath(expression) == expected


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("count(//*[$missing]/namespace::*)", id="count"),
        pytest.param("string(//*[$missing]/namespace::*)", id="first"),
    ],
)
def test_xml_namespace_axis_read_raises_from_earlier_step(expression: str) -> None:
    with pytest.raises(ValueError, match="unbound variable"):
        parse_xml(_IN_SCOPE_MARKUP).xpath(expression)


_ATOM: Final[str] = "http://www.w3.org/2005/Atom"


@pytest.mark.parametrize(
    ("markup", "expr", "namespaces", "expected"),
    [
        pytest.param(f'<feed xmlns="{_ATOM}"><entry/></feed>', "//entry", None, [], id="default-namespace-element"),
        pytest.param(
            f'<feed xmlns="{_ATOM}"><entry/></feed>', "//a:entry", {"a": _ATOM}, ["entry"], id="prefixed-registered"
        ),
        pytest.param(
            f'<feed xmlns="{_ATOM}"><entry/></feed>', "//a:entry", {"a": "urn:other"}, [], id="prefixed-other-uri"
        ),
        pytest.param(f'<feed xmlns="{_ATOM}"><entry/></feed>', "/feed", None, [], id="root-in-default-namespace"),
        pytest.param(
            f'<feed xmlns="{_ATOM}"><entry/></feed>', "//entry", {"a": _ATOM}, [], id="unprefixed-ignores-bindings"
        ),
        pytest.param("<feed><entry/></feed>", "//entry", None, ["entry"], id="no-namespace"),
        pytest.param(
            f'<feed xmlns="{_ATOM}"><x xmlns=""><entry/></x></feed>',
            "//entry",
            None,
            ["entry"],
            id="undeclared-default",
        ),
        pytest.param(
            f'<feed xmlns="{_ATOM}"><x xmlns=""><entry/></x></feed>',
            "//a:entry",
            {"a": _ATOM},
            [],
            id="undeclared-not-atom",
        ),
        pytest.param(
            '<p:feed xmlns:p="urn:a"><p:entry/><entry/></p:feed>',
            "//entry",
            None,
            ["entry"],
            id="prefixed-element-skipped",
        ),
        pytest.param(
            '<p:feed xmlns:p="urn:a"><p:entry/></p:feed>', "//p:entry", {"p": "urn:a"}, ["p:entry"], id="own-prefix"
        ),
        pytest.param(
            '<p:feed xmlns:p="urn:a"><p:entry/></p:feed>', "//p:entry", {"p": "urn:b"}, [], id="own-prefix-other"
        ),
        pytest.param(
            '<r xmlns="urn:a"><e1/><q xmlns="urn:b"><e2/></q></r>',
            "//b:e2",
            {"b": "urn:b"},
            ["e2"],
            id="inner-declaration",
        ),
        pytest.param(
            '<r xmlns="urn:a"><e1/><q xmlns="urn:b"><e2/></q></r>',
            "//a:e2",
            {"a": "urn:a"},
            [],
            id="outer-declaration-hidden",
        ),
        pytest.param(
            "<\U0001d49c:x xmlns:\U0001d49c='urn:z'><\U0001d49c:y/></\U0001d49c:x>",
            "//\U0001d49c:y",
            {"\U0001d49c": "urn:z"},
            ["\U0001d49c:y"],
            id="astral-prefix",
        ),
        pytest.param(
            "<é:x xmlns:é='urn:e'><é:y/></é:x>",
            "//é:y",
            {"é": "urn:e"},
            ["é:y"],
            id="two-byte-prefix",
        ),
        pytest.param(
            "<中:x xmlns:中='urn:c'><中:y/></中:x>",
            "//中:y",
            {"中": "urn:c"},
            ["中:y"],
            id="three-byte-prefix",
        ),
    ],
)
def test_xml_name_test_matches_the_namespace_in_scope(
    markup: str, expr: str, namespaces: dict[str, str] | None, expected: list[str]
) -> None:
    assert tags(parse_xml(markup).xpath(expr, namespaces=namespaces)) == expected


@pytest.mark.parametrize(
    ("expr", "namespaces", "expected"),
    [
        pytest.param("//a/@href", None, ["2"], id="unprefixed-attribute"),
        pytest.param("//a/@x:href", {"x": "urn:x"}, ["1"], id="bound-prefixed-attribute"),
        pytest.param("//a/@x:href", {"x": "urn:y"}, [], id="other-uri-attribute"),
    ],
)
def test_xml_name_test_matches_attributes_by_namespace(
    expr: str, namespaces: dict[str, str] | None, expected: list[str]
) -> None:
    assert parse_xml('<a xmlns:x="urn:x" x:href="1" href="2"/>').xpath(expr, namespaces=namespaces) == expected


def test_xml_undefined_prefix_raises() -> None:
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        parse_xml(f'<feed xmlns="{_ATOM}"><entry/></feed>').xpath("//a:entry")


def test_xml_name_test_climbs_scale_linearly(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_deep_default_namespace, (500, 2000))


def _deep_default_namespace(depth: int) -> Callable[[], object]:
    document = parse_xml(f'<r xmlns="urn:a">{"<x>" * depth}{"</x>" * depth}</r>')
    return partial(document.xpath, "//a:x", namespaces={"a": "urn:a"})


def test_long_xml_name_test_resolves_once(work_steps: WorkSteps) -> None:
    document = parse_xml(f'<r xmlns:z="z">{"<a/>" * 500}</r>')
    long_expression = f"count(//*[../*[{'m' * 8_000}]])"
    short_expression = "count(//*[../*[missing]])"
    assert document.xpath(short_expression) == 0
    assert document.xpath(long_expression) == 0
    work_steps.assert_within(
        partial(document.xpath, long_expression),
        partial(document.xpath, short_expression),
        factor=5,
    )


def test_long_name_test_resolves_again_after_a_callback_detaches_a_node() -> None:
    name = "m" * 70
    document = parse_xml(f"<r><a><{name}/></a><a><{name}/></a><a><{name}/></a><b/><b/><b/></r>")
    spare = element_list(document.xpath("//b"))

    def detach(_context: SimpleNamespace) -> bool:
        spare.pop().extract()
        return True

    assert document.xpath(f"count(//a[detach() and {name}])", extensions={(None, "detach"): detach}) == 3


def test_xml_name_test_resolves_many_prefixes() -> None:
    count = 40
    declarations = " ".join(f'xmlns:p{index}="urn:{index}"' for index in range(count))
    document = parse_xml(f"<r {declarations}>{''.join(f'<p{index}:x/>' for index in range(count))}</r>")
    expr = " | ".join(f"//p{index}:x" for index in range(count))
    namespaces = {f"p{index}": f"urn:{index}" for index in range(count)}
    assert tags(document.xpath(expr, namespaces=namespaces)) == [f"p{index}:x" for index in range(count)]


def test_xml_name_test_matches_a_foreign_element_moved_into_a_namespaced_xml_tree() -> None:
    # a foreign element keeps the namespace the HTML parse gave it, which the XML serializer declares, so only a name
    # test in that namespace matches it (XPath 1.0 section 2.3)
    document = parse_xml('<r xmlns:q="urn:q"/>')
    svg = parse("<svg><rect/></svg>").select_one("svg")
    assert svg is not None
    one(document, "/r").append(svg)
    found = [tags(document.xpath(expr, namespaces={"s": _SVG})) for expr in ("//rect", "//s:rect", "//s:svg")]
    assert found == [[], ["rect"], ["svg"]]


def test_xml_name_test_resolves_a_prefix_declared_after_many_attributes() -> None:
    # the second declaration's atom is interned after hundreds of attribute names, past the table the first one sized
    attributes = " ".join(f'a{index}="1"' for index in range(600))
    document = parse_xml(f'<r xmlns:p0="urn:0" {attributes} xmlns:late="urn:l"><p0:x><late:y/></p0:x></r>')
    result = document.xpath("//p0:x/late:y", namespaces={"p0": "urn:0", "late": "urn:l"})
    assert tags(result) == ["late:y"]


def test_xml_name_test_follows_mutations_between_evaluations() -> None:
    document = parse_xml("<r><s><e1/></s></r>")
    root = one(document, "/r")
    scope = one(document, "/r/s")
    moved = one(document, "//e1")
    assert tags(document.xpath("//e1")) == ["e1"]
    scope.attrs["xmlns"] = "urn:a"
    assert document.xpath("//e1") == []
    assert tags(document.xpath("//a:e1", namespaces={"a": "urn:a"})) == ["e1"]
    root.append(moved)
    assert tags(document.xpath("//e1")) == ["e1"]
    assert document.xpath("//a:e1", namespaces={"a": "urn:a"}) == []


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("<r><p/></r>", id="no-declarations"),
        pytest.param('<r xmlns:q="urn:q"><p/></r>', id="with-declarations"),
    ],
)
def test_xhtml_prefix_matches_no_element_of_an_xml_tree_in_no_namespace(source: str) -> None:
    document = parse_xml(source)
    assert document.xpath("//h:p", namespaces={"h": _XHTML}) == []
    assert document.xpath("concat('[', namespace-uri(//p), ']')") == "[]"


def test_html_element_moved_into_an_xml_tree_reports_no_namespace() -> None:
    document = parse_xml("<r/>")
    root = document.select_one("r")
    assert root is not None
    moved = parse("<p>x</p>").select_one("p")
    assert moved is not None
    root.append(moved)
    assert document.xpath("concat('[', namespace-uri(//p), ']')") == "[]"
    assert document.xpath("//h:p", namespaces={"h": _XHTML}) == []


@pytest.mark.parametrize(
    "holder", [pytest.param("<r/>", id="no-declarations"), pytest.param('<r xmlns:z="urn:z"/>', id="declarations")]
)
def test_xmlns_attribute_of_an_html_element_moved_into_an_xml_tree_declares_nothing(holder: str) -> None:
    # the HTML parser fixed the namespace of each name it made, so an xmlns:h attribute binds nothing (DOM, "create an
    # element"), wherever the element moves
    document = parse_xml(holder)
    moved = parse('<p xmlns:h="http://www.w3.org/1999/xhtml"><h:script>x</h:script></p>').select_one("p")
    assert moved is not None
    one(document, "/r").append(moved)
    assert document.xpath("//h:script", namespaces={"h": _XHTML}) == []
    assert document.xpath("concat('[', namespace-uri(//p/*), ']')") == "[]"
    assert document.xpath("count(//p/namespace::h)") == 0


@pytest.mark.parametrize(
    "holder", [pytest.param("<r/>", id="unbound"), pytest.param('<r xmlns:xlink="urn:o"/>', id="rebound")]
)
def test_adjusted_xlink_attribute_of_a_moved_svg_stays_in_xlink(holder: str) -> None:
    # HTML "adjust foreign attributes" put xlink:href in XLink, which an xmlns:xlink in scope where it moves does not
    # change
    document = parse_xml(holder)
    svg = parse('<svg><a xlink:href="u"/></svg>').select_one("svg")
    assert svg is not None
    one(document, "/r").append(svg)
    assert document.xpath("string(//@x:href)", namespaces={"x": _XLINK}) == "u"
    assert document.xpath("namespace-uri(//@*[local-name() = 'href'])") == _XLINK


def test_prefix_bound_to_an_empty_uri_matches_nothing() -> None:
    assert parse_xml('<r xmlns="urn:a"><e/></r>').xpath("//p:e", namespaces={"p": ""}) == []


def test_xml_name_test_fills_a_node_appended_after_a_query() -> None:
    document = parse_xml('<r xmlns:p="urn:p"><p:x/></r>')
    assert tags(document.xpath("//p:x", namespaces={"p": "urn:p"})) == ["p:x"]
    fresh = parse_xml('<q xmlns:p="urn:p"><p:y/></q>').select_one("q")
    assert fresh is not None
    one(document, "/r").append(fresh)
    assert tags(document.xpath("//p:y", namespaces={"p": "urn:p"})) == ["p:y"]
    assert tags(document.xpath("//p:x", namespaces={"p": "urn:p"})) == ["p:x"]


def test_xml_attribute_name_test_sees_an_attribute_a_callback_adds_mid_step() -> None:
    document = parse_xml('<r xmlns:p="urn:p"><x p:a="1"/><x/></r>')
    second = document.select("x")[1]
    added: list[bool] = []

    def add(_context: SimpleNamespace) -> bool:
        if not added:
            added.append(True)
            second.attrs["p:a"] = "2"
        return True

    result = document.xpath("//x/@p:a[1][add()]", namespaces={"p": "urn:p"}, extensions={(None, "add"): add})
    assert result == ["1", "2"]


def test_xml_name_test_reads_the_tree_after_a_callback_edits_it() -> None:
    document = parse_xml('<r xmlns:p="urn:a"><p:x><p:y/></p:x></r>')
    root = one(document, "/r")

    def drop(_context: SimpleNamespace) -> bool:
        del root.attrs["xmlns:p"]
        return True

    result = document.xpath("//p:x[drop()]/p:y", namespaces={"p": "urn:a"}, extensions={(None, "drop"): drop})
    assert result == []


def test_xml_attribute_name_test_reads_the_tree_after_a_callback_edits_it() -> None:
    document = parse_xml('<r xmlns:p="urn:a"><p:x p:a="1"/></r>')
    root = one(document, "/r")

    def drop(_context: SimpleNamespace) -> bool:
        del root.attrs["xmlns:p"]
        return True

    result = document.xpath("//p:x[drop()]/@p:a", namespaces={"p": "urn:a"}, extensions={(None, "drop"): drop})
    assert result == []


def test_xpath_one_accepts_namespaces(ns_doc: turbohtml.Node) -> None:
    node = ns_doc.xpath_one("//svg:circle", namespaces={"svg": _SVG})
    assert isinstance(node, Element)
    assert node.tag == "circle"


def test_xpath_iter_accepts_namespaces(ns_doc: turbohtml.Node) -> None:
    assert tags(list(ns_doc.xpath_iter("//m:mi", namespaces={"m": _MATHML}))) == ["mi"]


def test_namespaces_none_is_no_mapping(ns_doc: turbohtml.Node) -> None:
    assert tags(ns_doc.xpath("//p", namespaces=None)) == ["p"]


def test_namespaces_combines_with_variables(ns_doc: turbohtml.Node) -> None:
    result = ns_doc.xpath("//svg:circle[@r=$radius]", namespaces={"svg": _SVG}, radius="5")
    assert tags(result) == ["circle"]


def test_same_expression_rebinds_per_call(ns_doc: turbohtml.Node) -> None:
    # The compiled program is cached by string; the prefix resolves per call.
    assert tags(ns_doc.xpath("//p:circle", namespaces={"p": _SVG})) == ["circle"]
    assert ns_doc.xpath("//p:circle", namespaces={"p": _MATHML}) == []


@pytest.mark.parametrize(
    ("html", "selector", "expected"),
    [
        pytest.param("<html><body><p>x</p></body></html>", "html", "/html", id="root-element"),
        pytest.param("<html><body><p>x</p></body></html>", "p", "/html/body/p", id="descends-from-root"),
        pytest.param(
            "<body><div>a</div><div>b</div><div>c</div></body>",
            "div:nth-of-type(2)",
            "/html/body/div[2]",
            id="index-among-same-name-siblings",
        ),
        pytest.param("<body><h1>t</h1><p>x</p></body>", "p", "/html/body/p", id="no-index-for-distinct-names"),
        pytest.param('<body><div id="main"><p>x</p></div></body>', "#main", "/html/body/div", id="ids-do-not-anchor"),
        pytest.param(
            "<body><div><p>a</p></div><div><p>b</p><p>c</p></div></body>",
            "div:nth-of-type(2) p:nth-of-type(2)",
            "/html/body/div[2]/p[2]",
            id="mixed-indices",
        ),
        pytest.param(
            f"<ul>{''.join(f'<li>{number}</li>' for number in range(15))}</ul>",
            "li:nth-of-type(15)",
            "/html/body/ul/li[15]",
            id="multi-digit-index",
        ),
        pytest.param(
            "<body><my-widget>a</my-widget><my-widget>b</my-widget></body>",
            "my-widget:nth-of-type(2)",
            "/html/body/my-widget[2]",
            id="unknown-tag-uses-its-name",
        ),
    ],
)
def test_xpath_path(html: str, selector: str, expected: str) -> None:
    assert _xpath_path(html, selector) == expected


# Element.xpath_path(): the positional XPath locating a node from the root. Unlike
# css_path() it never anchors on an id, indexing only among same-name siblings.
def _xpath_path(html: str, selector: str) -> str:
    element = turbohtml.parse(html).select_one(selector)
    assert isinstance(element, Element)
    return element.xpath_path()


def test_xpath_path_of_detached_element() -> None:
    assert Element("section").xpath_path() == "/section"


# xpath_path() round-trips: re-evaluating the path returns exactly the node it came from.
_PATH_DOC: Final[str] = (
    "<!doctype html><html><head><title>t</title></head><body>"
    "<header><h1>Title</h1></header>"
    '<main id="content">'
    "<article><p>one</p><p>two</p><p>three</p></article>"
    '<article class="aside"><p>alpha</p><ul><li>a</li><li>b</li><li>c</li></ul></article>'
    "</main>"
    '<footer><a href="/x">x</a><a href="/y">y</a></footer>'
    "</body></html>"
)

_PATH_DOCUMENT: Final[Document] = turbohtml.parse(_PATH_DOC)


def _every_element(document: Document) -> list[Element]:
    root = document.root
    assert root is not None
    return [root, *(node for node in root.descendants if isinstance(node, Element))]


@pytest.mark.parametrize("element", _every_element(_PATH_DOCUMENT), ids=lambda element: element.xpath_path())
def test_xpath_path_reselects_only_this_element(element: Element) -> None:
    assert _PATH_DOCUMENT.xpath(element.xpath_path()) == [element]


# The HTML tokenizer ends a tag name only at whitespace, "/" or ">", so a page can put XPath syntax into one, and
# XPath 1.0 has no escape for it: such a step is "*[n]", the position among all element siblings, as in lxml's getpath.
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("k|child::q", id="union-and-axis"),
        pytest.param("m|self::*[preceding::*[5=6]]", id="nested-predicates"),
        pytest.param("x[7=8]", id="predicate"),
        pytest.param("x|id('q')", id="function-call"),
        pytest.param('x"', id="double-quote"),
        pytest.param("x'", id="single-quote"),
        pytest.param("x*", id="wildcard"),
        pytest.param("x@y", id="attribute-axis"),
        pytest.param("x$y", id="variable"),
        pytest.param("x=y", id="comparison"),
        pytest.param("x::y", id="axis-separator"),
        pytest.param("c:d", id="undeclared-prefix"),
        pytest.param("xml:lang", id="xml-prefix"),
        pytest.param("x:", id="trailing-colon"),
    ],
)
def test_xpath_path_does_not_write_xpath_syntax_from_a_tag_name(name: str) -> None:
    document: Final[Document] = parse(f'<p id="a">one</p><{name}>two</{name}>')
    element: Final[Element] = document.select("body > :last-child")[0]
    path: Final[str] = element.xpath_path()
    assert (element.tag, path, document.xpath(path)) == (name, "/html/body/*[2]", [element])


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("x-y", id="dash"),
        pytest.param("x.y", id="dot"),
        pytest.param("x_y", id="underscore"),
        pytest.param("x1", id="digit"),
        pytest.param("x\u00e9", id="non-ascii"),
        pytest.param("text", id="node-type-name"),
        pytest.param("div", id="operator-name"),
    ],
)
def test_xpath_path_keeps_a_tag_name_that_is_a_name_test(name: str) -> None:
    document: Final[Document] = parse(f"<p>one</p><{name}>two</{name}>")
    element: Final[Element] = document.select("body > :last-child")[0]
    path: Final[str] = element.xpath_path()
    assert (path, document.xpath(path)) == (f"/html/body/{name}", [element])


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("1x", id="leading-digit"),
        pytest.param("-x", id="leading-dash"),
        pytest.param(".x", id="leading-dot"),
        pytest.param("m|n", id="union"),
    ],
)
def test_xpath_path_of_constructed_tag_name_outside_xpath_names(name: str) -> None:
    assert Element(name).xpath_path() == "/*[1]"


def test_xpath_path_of_qualified_xml_names_round_trips() -> None:
    document: Final[Document] = parse_xml('<p:r xmlns:p="urn:p"><p:b/>text<b/><p:b><c/><p:c/></p:b></p:r>')
    elements: Final[list[Element]] = cast("list[Element]", document.xpath("//*"))
    paths: Final[list[str]] = [element.xpath_path() for element in elements]
    assert paths == ["/*[1]", "/*[1]/*[1]", "/*[1]/b", "/*[1]/*[3]", "/*[1]/*[3]/c", "/*[1]/*[3]/*[2]"]
    assert [document.xpath(path) for path in paths] == [[element] for element in elements]


def test_xpath_path_positions_count_every_element_sibling_in_any_order() -> None:
    document: Final[Document] = parse("<x|a></x|a>text<b></b><!--c--><x|b></x|b><i></i><x|c></x|c>")
    first, plain, second, _, third = document.select("body > *")
    # the last first, so its count walks to the start; then the others stop at a sibling already placed
    paths: Final[list[str]] = [element.xpath_path() for element in (third, first, second, third, plain)]
    assert paths == ["/html/body/*[5]", "/html/body/*[1]", "/html/body/*[3]", "/html/body/*[5]", "/html/body/b"]


def test_xpath_path_positions_follow_a_mutation() -> None:
    document: Final[Document] = parse("<x|a></x|a><x|b></x|b>")
    first, second = document.select("body > *")
    assert (first.xpath_path(), second.xpath_path()) == ("/html/body/*[1]", "/html/body/*[2]")
    first.decompose()
    assert (second.xpath_path(), document.xpath(second.xpath_path())) == ("/html/body/*[1]", [second])


# //@id expands to descendant-or-self::node()/@id, so the attribute axis visits the text
# nodes in the tree. A text-node span reuses attr_count as a source offset with
# attrs == NULL, so an axis that read attribute storage without an element-type gate
# dereferenced a null pointer (issue #401).
@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param("//@id", ["x"], id="named"),
        pytest.param("//@*", ["x", "en"], id="wildcard"),
        pytest.param("//node()/@id", ["x"], id="via-node-test"),
        pytest.param("string(//@id)", "x", id="string-of-attribute"),
    ],
)
def test_attribute_axis_survives_text_nodes(expr: str, expected: list[str] | str) -> None:
    doc = turbohtml.parse("<a id=x lang=en>hi<b>x</b></a>")
    assert doc.xpath(expr) == expected


def test_attribute_axis_of_a_text_node_is_empty() -> None:
    assert turbohtml.parse("<a>t</a>").xpath("//text()/@id") == []


@pytest.mark.parametrize(
    "expr",
    [
        pytest.param("=".join(["1"] * 5000), id="equality-spine"),
        pytest.param("+".join(["1"] * 5000), id="additive-spine"),
    ],
)
def test_deep_operator_spine_raises_instead_of_overflowing(doc: turbohtml.Node, expr: str) -> None:
    # a long left-associative chain parses iteratively but the evaluator descends its
    # spine; the depth cap raises before the C stack overflows (issue #421)
    with pytest.raises(XPathDepthError, match="nested too deeply"):
        doc.xpath(expr)


def test_nested_xpath_parser_limit_raises_depth_error(doc: turbohtml.Node) -> None:
    with pytest.raises(XPathDepthError, match="nested too deeply"):
        doc.xpath(f"{'(' * 1100}1{')' * 1100}")


def test_compiled_xpath_parser_limit_raises_depth_error() -> None:
    with pytest.raises(XPathDepthError, match="nested too deeply"):
        XPath(f"{'(' * 1100}1{')' * 1100}")


@pytest.mark.parametrize(
    "expr",
    [
        pytest.param(" | ".join(["//p"] * 5000), id="xpath-union"),
        pytest.param(css_to_xpath(",".join(["p"] * 1100)), id="css-selector-list"),
    ],
)
def test_long_union_chain_evaluates(doc: turbohtml.Node, expr: str) -> None:
    # the evaluator walks a union spine instead of recursing per operand, so a long
    # selector list does not hit the depth cap
    assert doc.xpath(expr) == doc.xpath("//p")


def test_union_bounds_overlapping_results() -> None:
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")
    document = parse("<p>x" * 1000)
    tracing.start()
    try:
        found = document.xpath(f"//*{'|//p[position() < 100]' * 1000}")
        peak = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert found == document.xpath("//*")
    assert peak < 1_000_000


def test_union_merges_large_operands_without_sorting(work_steps: WorkSteps) -> None:
    document = parse("<p>x" * 2000)
    expression = f"//p{'|//p' * 8}"
    # Eight two-operand unions evaluate more operands and merge as often, so the longer union must not cost more.
    work_steps.assert_within(
        partial(document.xpath, expression), lambda: [document.xpath("//p|//p") for _ in range(8)], factor=1
    )
    assert document.xpath(expression) == document.select("p")


@pytest.mark.parametrize("operand", [pytest.param("a", id="empty"), pytest.param(".", id="singleton")])
def test_xpath_union_with_many_small_operands(operand: str, work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], XPathResult]:
        # Keep intermediate results ordered and end with an empty operand so ranking costs stay out of the count.
        return partial(parse("<p>x" * size).select("p")[-1].xpath, f"//p{f'|{operand}' * size}|a")

    work_steps.assert_linear(build, (32, 128))
    document = parse("<p>a<p>b<p>c")
    assert document.xpath(f"//p{f'|{operand}' * 3}") == [*node_list(document.xpath(operand)), *document.select("p")]


@pytest.mark.parametrize(
    "expr",
    [
        pytest.param(f"({'+'.join(['1'] * 5000)}) | //p", id="first-operand"),
        pytest.param(f"//p | ({'+'.join(['1'] * 5000)}) | //p", id="middle-operand"),
    ],
)
def test_deep_union_operand_still_raises(doc: turbohtml.Node, expr: str) -> None:
    with pytest.raises(XPathDepthError, match="nested too deeply"):
        doc.xpath(expr)


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param(" or ".join(["1=0"] * 5000), False, id="or-all-false"),
        pytest.param(f"{' or '.join(['1=0'] * 5000)} or 1=1", True, id="or-last-true"),
        pytest.param(" and ".join(["1=1"] * 5000), True, id="and-all-true"),
        pytest.param(f"{' and '.join(['1=1'] * 5000)} and 1=0", False, id="and-last-false"),
        pytest.param(f"1=0 and ({'+'.join(['1'] * 5000)}) and 1=1", False, id="and-stops-before-deep"),
        pytest.param(f"1=1 or ({'+'.join(['1'] * 5000)}) or 1=0", True, id="or-stops-before-deep"),
    ],
)
def test_long_boolean_chain_evaluates(doc: turbohtml.Node, expr: str, *, expected: bool) -> None:
    assert doc.xpath(expr) is expected


def test_long_compound_selector_evaluates() -> None:
    doc = turbohtml.parse('<p class="a">x</p><p>y</p>')
    selector = f"p{'.a' * 1100}"
    assert doc.xpath(css_to_xpath(selector)) == doc.select(selector)


def test_deep_boolean_chain_operand_still_raises(doc: turbohtml.Node) -> None:
    with pytest.raises(XPathDepthError, match="nested too deeply"):
        doc.xpath(f"1=1 and ({'+'.join(['1'] * 5000)}) and 1=1")


# A path tested for emptiness only needs one node of its last step. The walk has to stop at that node, or the work grows
# quadratically with the length of a sibling list.
@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("//p[following-sibling::node()]", id="predicate"),
        pytest.param("//p[not(following-sibling::p)]", id="not"),
        pytest.param("//p[boolean(following-sibling::*)]", id="boolean"),
        pytest.param("//p[@id or following::p]", id="or"),
        pytest.param("//p[following::p and ../p]", id="and"),
        pytest.param("//p[preceding-sibling::p]", id="preceding-sibling"),
        pytest.param("//p[not(preceding::p)]", id="preceding"),
        pytest.param(css_to_xpath("p:last-child", prefix="//"), id="css-last-child"),
    ],
)
def test_a_path_tested_for_emptiness_grows_linearly(expression: str, work_steps: WorkSteps) -> None:
    # Compares the steps for expression with the steps for //p[self::p] on one list of 16,000 p elements. Both visit
    # each p once, so the ratio is near 1 when the walk stops at the first node and grows with the list length
    # otherwise.
    document: Final[Document] = parse(f"<section>{'<p>y' * 16_000}</section>")
    work_steps.assert_within(partial(document.xpath, expression), partial(document.xpath, "//p[self::p]"), factor=20)


def _nested_chain(size: int) -> turbohtml.Node:
    return parse_xml(f"<r>{'<a>' * size}{'</a>' * size}</r>")


def _chain_under_b(size: int) -> turbohtml.Node:
    return parse_xml(f"<r><b>{'<a>' * size}{'</a>' * size}</b></r>")


def _chain_with_b_at_bottom(size: int) -> turbohtml.Node:
    return parse_xml(f"<r>{'<a>' * size}<b><c/></b>{'</a>' * size}</r>")


def _a_siblings(size: int) -> turbohtml.Node:
    return parse_xml(f"<r>{'<a/>' * size}</r>")


def _siblings_then_b(size: int) -> turbohtml.Node:
    return parse_xml(f"<r>{'<a/>' * size}<b/></r>")


def _b_then_siblings(size: int) -> turbohtml.Node:
    return parse_xml(f"<r><b/>{'<a/>' * size}</r>")


def _chain_under_b_with_c(size: int) -> turbohtml.Node:
    return parse_xml(f"<r><b><c/>{'<a>' * size}{'</a>' * size}</b></r>")


def _chain_with_x_before_b(size: int) -> turbohtml.Node:
    return parse_xml(f"<r>{'<a>' * size}<x/>{'</a>' * size}<b/></r>")


# A near b fails among the walk's first candidates, a far one in the walks the memo runs past them
@pytest.mark.parametrize(
    ("axis", "build"),
    [
        pytest.param("ancestor", _chain_under_b, id="ancestor"),
        pytest.param("ancestor-or-self", _chain_under_b, id="ancestor-or-self"),
        pytest.param("preceding", _b_then_siblings, id="preceding"),
        pytest.param("preceding-sibling", _b_then_siblings, id="preceding-sibling"),
        pytest.param("following", _siblings_then_b, id="following"),
        pytest.param("following-sibling", _siblings_then_b, id="following-sibling"),
    ],
)
@pytest.mark.parametrize("size", [3, 40])
@pytest.mark.parametrize("form", ["//a[{axis}::b[boolean($missing)]]", "//a[count({axis}::b[boolean($missing)]) = 0]"])
def test_unbound_variable_in_a_walked_predicate_raises(
    axis: str, build: Callable[[int], turbohtml.Node], size: int, form: str
) -> None:
    with pytest.raises(ValueError, match="unbound variable"):
        build(size).xpath(form.format(axis=axis))


@pytest.mark.parametrize(
    ("expression", "build"),
    [
        pytest.param("//b[count(ancestor-or-self::b[self::b and $missing]) = 0]", _chain_under_b, id="self"),
        pytest.param(
            "//c[count(ancestor-or-self::b[boolean($missing)]) = 0]", _chain_under_b_with_c, id="ancestor-or-self"
        ),
        pytest.param("//x[count(following::b[boolean($missing)]) = 0]", _chain_with_x_before_b, id="following"),
        pytest.param("//a[ancestor::b/c[$missing]]", _chain_under_b_with_c, id="rest-of-path"),
        pytest.param("//a[ancestor::b[boolean($missing)][2]]", _chain_under_b, id="positional"),
    ],
)
@pytest.mark.parametrize("size", [3, 40])
def test_unbound_variable_in_a_counted_or_rest_walk_raises(
    expression: str, build: Callable[[int], turbohtml.Node], size: int
) -> None:
    with pytest.raises(ValueError, match="unbound variable"):
        build(size).xpath(expression)


@pytest.mark.parametrize(
    "expression",
    ["//a[ancestor::zz:b]", "//a[count(ancestor::zz:b) = 0]", "//a[ancestor::zz:b[2]]", "//@x[preceding::zz:b[2]]"],
)
def test_undefined_prefix_in_a_walked_predicate_raises(expression: str) -> None:
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        parse_xml('<r><b x="1"><a><a/></a></b></r>').xpath(expression)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("boolean(.//a)", [False, False, False], id="short-descendant"),
        pytest.param("boolean(descendant::a)", [False, False, False], id="descendant"),
        pytest.param("boolean(descendant::a) or boolean(descendant::b)", [False, False, False], id="two-tests"),
        pytest.param("boolean(preceding-sibling::p[2])", [False, False, True], id="preceding"),
        pytest.param("boolean(following-sibling::p[2])", [True, False, False], id="following"),
        pytest.param("boolean(ancestor::*[2])", [True, True, True], id="ancestor"),
        pytest.param("boolean(descendant::*[last()][self::i])", [True, True, True], id="descendant-last"),
        pytest.param("boolean(descendant::*[2]/self::i)", [True, True, True], id="descendant-rest"),
        pytest.param("boolean(*[descendant::a])", [False, False, False], id="child-contexts"),
        pytest.param("boolean(*[following-sibling::*[last()]])", [True, True, True], id="child-contexts-last"),
    ],
)
def test_element_scoped_axis_tests(expression: str, expected: list[bool], work_steps: WorkSteps) -> None:
    evaluate = XPath(expression)

    def build(size: int) -> Callable[[], list[XPathResult]]:
        paragraphs = parse("<p><span>x</span><i>y</i>" * size).select("p")
        return lambda: [evaluate(paragraph) for paragraph in paragraphs]

    assert build(3)() == expected
    work_steps.assert_linear(build, (100, 400))


@pytest.mark.parametrize(
    ("markup", "expression"),
    [
        pytest.param(lambda size: f"<r>{'<p/>' * size}</r>", "//p[preceding-sibling::x[2]]", id="sibling"),
        pytest.param(lambda size: f"{'<d>' * size}{'</d>' * size}", "//d[descendant-or-self::x]", id="descendant"),
    ],
)
def test_existence_tests_from_many_contexts_switch_to_the_index(
    markup: Callable[[int], str], expression: str, work_steps: WorkSteps
) -> None:
    # every test walks a long way and finds nothing, so only the index keeps the evaluation linear
    work_steps.assert_linear(lambda size: partial(parse_xml(markup(size)).xpath, expression), (500, 2000))


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("count(//*[preceding-sibling::*[2]]) + count(//@id[preceding::b[2]])", 3, id="element-first"),
        pytest.param("count(//@id[preceding::b[2]]) + count(//*[preceding-sibling::*[2]])", 3, id="index-built"),
        pytest.param("count(//*[preceding-sibling::*[0.5]])", 0, id="no-position"),
    ],
)
def test_positional_existence_tests_from_elements_and_attributes(expression: str, expected: float) -> None:
    assert parse('<b></b><b></b><b id="x"></b><b></b>').xpath(expression) == expected


# A Python call anywhere in an expression turns the walks off, so each existence test below takes the plain step route;
# that route has to find what the position-filtered form finds.
@pytest.mark.parametrize(
    "axis",
    [
        "child",
        "descendant",
        "descendant-or-self",
        "ancestor",
        "ancestor-or-self",
        "following",
        "following-sibling",
        "preceding",
        "preceding-sibling",
        "parent",
        "self",
        "attribute",
        "namespace",
    ],
)
@pytest.mark.parametrize("context", ["//p", "//@*", "//text()", "//p/namespace::*", "//*"])
@pytest.mark.parametrize("test", ["node()", "p"])
def test_existence_test_without_walks_matches_the_positional_form(
    doc: turbohtml.Node, context: str, axis: str, test: str
) -> None:
    assert doc.xpath(f"{context}[{axis}::{test} and matches('', '')]") == doc.xpath(
        f"{context}[{axis}::{test}[position() > 0]]"
    )


# A predicate that walks an ancestor, sibling, preceding or following axis from every context node must not repeat that
# walk for each node: the steps grow linearly whether the walk finds its node near or far, or finds none.
@pytest.mark.parametrize(
    ("expression", "build"),
    [
        pytest.param("//a[ancestor::b]", _nested_chain, id="ancestor-none"),
        pytest.param("//a[ancestor::b]", _chain_under_b, id="ancestor-far"),
        pytest.param("//a[ancestor-or-self::b]", _nested_chain, id="ancestor-or-self"),
        pytest.param("//a[ancestor::b/c]", _nested_chain, id="ancestor-then-child"),
        pytest.param("//a[ancestor::b[1]]", _nested_chain, id="ancestor-nearest"),
        pytest.param("//a[ancestor::b[c]]", _nested_chain, id="ancestor-predicate"),
        pytest.param("//a[not(ancestor::b)]", _nested_chain, id="not-ancestor"),
        pytest.param("//a[count(ancestor::b) = 0]", _nested_chain, id="count-ancestor"),
        pytest.param("//a[preceding::b]", _a_siblings, id="preceding-none"),
        pytest.param("//a[preceding::b]", _b_then_siblings, id="preceding-far"),
        pytest.param("//a[count(preceding::b) = 0]", _a_siblings, id="count-preceding"),
        pytest.param("//a[following::b]", _a_siblings, id="following-none"),
        pytest.param("//a[following::b]", _siblings_then_b, id="following-far"),
        pytest.param("//a[preceding-sibling::b]", _b_then_siblings, id="preceding-sibling-far"),
        pytest.param("//a[following-sibling::b]", _siblings_then_b, id="following-sibling-far"),
        pytest.param("//a[ancestor::b[1]/c]", _nested_chain, id="ancestor-nearest-then-child"),
        pytest.param("//a[ancestor::b[1]/c]", _chain_under_b, id="ancestor-nearest-then-child-far"),
        pytest.param("//a[ancestor::b[c][1]]", _nested_chain, id="ancestor-predicate-nearest"),
        pytest.param("//a[ancestor-or-self::b[c][1]]", _nested_chain, id="ancestor-or-self-predicate-nearest"),
        pytest.param("//a[count(ancestor::b[c][1]) = 0]", _nested_chain, id="count-ancestor-predicate-nearest"),
        pytest.param("//a[preceding::b[c][1]]", _a_siblings, id="preceding-predicate-nearest-none"),
        pytest.param("//a[preceding::b[1]/c]", _b_then_siblings, id="preceding-nearest-then-child"),
        pytest.param("//a[following::b[c][1]]", _siblings_then_b, id="following-predicate-nearest-far"),
        pytest.param("//a[preceding-sibling::b[c][1]]", _b_then_siblings, id="preceding-sibling-predicate-nearest"),
        pytest.param("//a[following-sibling::b[c][1]]", _a_siblings, id="following-sibling-predicate-none"),
        pytest.param("//a[following-sibling::b[1]/c]", _siblings_then_b, id="following-sibling-nearest-then-child"),
        pytest.param("//a[ancestor::b[last()]]", _nested_chain, id="ancestor-last"),
        pytest.param("//a[ancestor::b[2]]", _chain_under_b, id="ancestor-second-far"),
        pytest.param("//a[ancestor-or-self::b[last()]/c]", _chain_under_b, id="ancestor-or-self-last-then-child"),
        pytest.param("//a[preceding::b[2]]", _a_siblings, id="preceding-second-none"),
        pytest.param("//a[preceding::b[last()]]", _b_then_siblings, id="preceding-last-far"),
        pytest.param("//a[preceding::b[position() = 2]/c]", _b_then_siblings, id="preceding-position-then-child"),
        pytest.param("//a[following::b[2]]", _siblings_then_b, id="following-second-far"),
        pytest.param("//a[following::b[last()]]", _a_siblings, id="following-last-none"),
        pytest.param("//a[preceding-sibling::b[2]]", _b_then_siblings, id="preceding-sibling-second"),
        pytest.param("//a[following-sibling::b[last()]]", _siblings_then_b, id="following-sibling-last"),
        pytest.param("//a[descendant::b]", _nested_chain, id="descendant-none"),
        pytest.param("//a[descendant::b]", _chain_with_b_at_bottom, id="descendant-far"),
        pytest.param("//a[descendant::b[2]]", _nested_chain, id="descendant-second-none"),
        pytest.param("//a[descendant::b[last()]]", _chain_with_b_at_bottom, id="descendant-last-far"),
        pytest.param("//a[descendant::b[1]/c]", _chain_with_b_at_bottom, id="descendant-nearest-then-child"),
        pytest.param("//a[descendant::b/c]", _chain_with_b_at_bottom, id="descendant-then-child"),
        pytest.param("//a[descendant-or-self::b[2]]", _nested_chain, id="descendant-or-self-second"),
        pytest.param("//a[ancestor::b[1][c]]", _nested_chain, id="ancestor-nearest-then-predicate-none"),
        pytest.param("//a[ancestor::b[1][c]]", _chain_under_b, id="ancestor-nearest-then-predicate-far"),
        pytest.param("//a[ancestor-or-self::b[1][c]]", _nested_chain, id="ancestor-or-self-nearest-then-predicate"),
        pytest.param("//a[ancestor::b[2][c]]", _nested_chain, id="ancestor-second-then-predicate"),
        pytest.param("//a[ancestor::b[1][2]]", _nested_chain, id="ancestor-nearest-then-position"),
        pytest.param("//a[preceding::b[1][c]]", _a_siblings, id="preceding-nearest-then-predicate-none"),
        pytest.param("//a[preceding::b[1][c]]", _b_then_siblings, id="preceding-nearest-then-predicate-far"),
        pytest.param("//a[following::b[1][c]]", _siblings_then_b, id="following-nearest-then-predicate-far"),
        pytest.param(
            "//a[preceding-sibling::b[1][c]]", _b_then_siblings, id="preceding-sibling-nearest-then-predicate"
        ),
        pytest.param(
            "//a[following-sibling::b[1][c]]", _siblings_then_b, id="following-sibling-nearest-then-predicate"
        ),
        pytest.param(
            "//a[ancestor-or-self::b[1][c]]", _chain_under_b, id="ancestor-or-self-nearest-then-predicate-far"
        ),
        pytest.param("//a[following::b[1][c]]", _a_siblings, id="following-nearest-then-predicate-none"),
        pytest.param(
            "//a[following-sibling::b[1][c]]", _a_siblings, id="following-sibling-nearest-then-predicate-none"
        ),
        pytest.param("//a[descendant::b[1][c]]", _chain_with_b_at_bottom, id="descendant-nearest-then-predicate"),
        *(
            pytest.param(f"//a[{axis}::b{sel}]", build, id=f"{axis}{sel}")
            for axis, build in (
                ("ancestor", _nested_chain),
                ("ancestor-or-self", _nested_chain),
                ("preceding", _b_then_siblings),
                ("following", _siblings_then_b),
                ("preceding-sibling", _b_then_siblings),
                ("following-sibling", _siblings_then_b),
                ("descendant", _chain_with_b_at_bottom),
            )
            for sel in ("[2][c]", "[last()][c]")
        ),
    ],
)
def test_walk_predicate_grows_linearly(
    expression: str, build: Callable[[int], turbohtml.Node], work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda size: partial(build(size).xpath, expression), (500, 2000))


@pytest.mark.parametrize(
    ("expression", "build"),
    [
        pytest.param("//a[preceding::b[2][c]]", _b_then_siblings, id="walk-predicate"),
        pytest.param(
            "//p[preceding-sibling::x[2]]", lambda size: parse_xml(f"<r>{'<p/>' * size}</r>"), id="existence-index"
        ),
    ],
)
def test_steps_do_not_depend_on_where_the_tree_sits(
    expression: str, build: Callable[[int], turbohtml.Node], work_steps: WorkSteps
) -> None:
    # equal copies held at once sit at different addresses, which the position tables hash
    documents: Final[list[turbohtml.Node]] = [build(500) for _ in range(4)]
    assert len({work_steps(partial(document.xpath, expression)) for document in documents}) == 1


# Each pair is the same selection written with a positional predicate that is always true, which keeps the plain walk.
# The memo has to return what that walk returns from every context node.
@pytest.mark.parametrize(
    ("expression", "plain"),
    [
        pytest.param("ancestor::b", "ancestor::*[self::b][position() > 0]", id="ancestor"),
        pytest.param("ancestor-or-self::b", "ancestor-or-self::*[self::b][position() > 0]", id="ancestor-or-self"),
        pytest.param("preceding::b", "preceding::*[self::b][position() > 0]", id="preceding"),
        pytest.param("following::b", "following::*[self::b][position() > 0]", id="following"),
        pytest.param("preceding-sibling::b", "preceding-sibling::*[self::b][position() > 0]", id="preceding-sibling"),
        pytest.param("following-sibling::b", "following-sibling::*[self::b][position() > 0]", id="following-sibling"),
        pytest.param("ancestor::b[1]", "ancestor::*[self::b][position() > 0][1]", id="nearest"),
        pytest.param("preceding::b[1]", "preceding::*[self::b][position() > 0][1]", id="preceding-nearest"),
        pytest.param("ancestor::b/c", "ancestor::*[self::b][position() > 0]/c", id="rest"),
        pytest.param("following-sibling::b/c", "following-sibling::*[self::b][position() > 0]/c", id="rest-sibling"),
        pytest.param("preceding::b/c", "preceding::*[self::b][position() > 0]/c", id="rest-preceding"),
        pytest.param("following::b/c[1]", "following::*[self::b][position() > 0]/c[1]", id="rest-following"),
        pytest.param("ancestor::b[c]", "ancestor::*[self::b][c][position() > 0]", id="predicate"),
        pytest.param(
            "preceding::b[c and not(d)]/c",
            "preceding::*[self::b][c and not(d)][position() > 0]/c",
            id="predicate-rest",
        ),
        pytest.param(
            "following-sibling::*[self::b or self::c][ancestor::a]",
            "following-sibling::*[self::b or self::c][ancestor::a][position() > 0]",
            id="predicate-walk",
        ),
        pytest.param("ancestor::b[1]/c", "ancestor::*[self::b][position() > 0][1]/c", id="nearest-rest"),
        pytest.param("ancestor::b[c][1]", "ancestor::*[self::b][c][position() > 0][1]", id="predicate-nearest"),
        pytest.param(
            "preceding::b[c and not(d)][1]/c",
            "preceding::*[self::b][c and not(d)][position() > 0][1]/c",
            id="predicate-nearest-rest-preceding",
        ),
        pytest.param(
            "following-sibling::b[c][1]",
            "following-sibling::*[self::b][c][position() > 0][1]",
            id="sibling-predicate-nearest",
        ),
        pytest.param(
            "ancestor-or-self::b[c][1]/d",
            "ancestor-or-self::*[self::b][c][position() > 0][1]/d",
            id="self-or-ancestor-predicate-nearest-rest",
        ),
        pytest.param("descendant::b", "descendant::*[self::b][position() > 0]", id="descendant"),
        pytest.param("descendant::b[2]", "descendant::*[self::b][position() > 0][2]", id="descendant-second"),
        pytest.param(
            "descendant::b[last()]/c",
            "descendant::*[self::b][position() > 0][last()]/c",
            id="descendant-last-rest",
        ),
        pytest.param(
            "descendant-or-self::b[c][1]",
            "descendant-or-self::*[self::b][c][position() > 0][1]",
            id="descendant-or-self-predicate-nearest",
        ),
        pytest.param(
            "ancestor::b[position() = 2]",
            "ancestor::*[self::b][position() > 0][position() = 2]",
            id="ancestor-position-equals",
        ),
        pytest.param(
            "following-sibling::b[last()]/c",
            "following-sibling::*[self::b][position() > 0][last()]/c",
            id="following-sibling-last-rest",
        ),
        pytest.param(
            "preceding::b[c][2]", "preceding::*[self::b][c][position() > 0][2]", id="preceding-predicate-second"
        ),
        pytest.param(
            "ancestor::b[2 = position()]",
            "ancestor::*[self::b][position() > 0][2 = position()]",
            id="position-on-the-right",
        ),
        pytest.param("ancestor::b[0]", "ancestor::*[self::b][position() > 0][0]", id="position-zero"),
        pytest.param(
            "ancestor::b[position() > 1]",
            "ancestor::*[self::b][position() > 0][position() > 1]",
            id="position-after-one",
        ),
        pytest.param(
            "descendant::b[position() > 1]",
            "descendant::*[self::b][position() > 0][position() > 1]",
            id="descendant-position-after-one",
        ),
        pytest.param("preceding::b[2.5]", "preceding::*[self::b][position() > 0][2.5]", id="position-fraction"),
        pytest.param("preceding::b[-1]", "preceding::*[self::b][position() > 0][-1]", id="position-negative"),
        pytest.param(
            "following::b[100000000000000000000]",
            "following::*[self::b][position() > 0][100000000000000000000]",
            id="position-huge",
        ),
        pytest.param(
            "ancestor::b[count(c) = position()]",
            "ancestor::*[self::b][position() > 0][count(c) = position()]",
            id="count-equals-position",
        ),
        pytest.param(
            "ancestor::b[count(/) = 1 and position() = 2]",
            "ancestor::*[self::b][position() > 0][count(/) = 1 and position() = 2]",
            id="absolute-path-in-predicate",
        ),
        pytest.param("preceding::b[9]", "preceding::*[self::b][position() > 0][9]", id="position-beyond-the-axis"),
        pytest.param(
            "ancestor::b[last() = position()]",
            "ancestor::*[self::b][position() > 0][last() = position()]",
            id="last-equals-position",
        ),
        pytest.param(
            "ancestor::b[count(c) = last()]",
            "ancestor::*[self::b][position() > 0][count(c) = last()]",
            id="last-equals-count",
        ),
        pytest.param(
            "ancestor::b[2 = last()]", "ancestor::*[self::b][position() > 0][2 = last()]", id="number-equals-last"
        ),
        pytest.param("ancestor::b[1][c]", "ancestor::*[self::b][position() = 1 and c]", id="nearest-then-predicate"),
        pytest.param("ancestor::b[1][c][d]", "ancestor::*[self::b][position() = 1 and c and d]", id="nearest-then-two"),
        pytest.param("ancestor::b[1][not(d)]", "ancestor::*[self::b][position() = 1 and not(d)]", id="nearest-not"),
        pytest.param(
            "ancestor::b[1][2]", "ancestor::*[self::b][position() = 1 and position() = 2]", id="nearest-then-position"
        ),
        pytest.param("ancestor::b[2][c]", "ancestor::*[self::b][position() = 2 and c]", id="second-then-predicate"),
        pytest.param(
            "ancestor::b[@i][1][c]", "ancestor::*[self::b][@i][position() = 1 and c]", id="filter-nearest-predicate"
        ),
        pytest.param(
            "ancestor-or-self::b[1][c]",
            "ancestor-or-self::*[self::b][position() = 1 and c]",
            id="self-or-ancestor-nearest-then-predicate",
        ),
        pytest.param(
            "ancestor::b[1][c]/d", "ancestor::*[self::b][position() = 1 and c]/d", id="nearest-then-predicate-rest"
        ),
        pytest.param("preceding::b[1][d]", "preceding::*[self::b][position() = 1 and d]", id="preceding-nearest-then"),
        pytest.param(
            "following::b[1][not(c)]", "following::*[self::b][position() = 1 and not(c)]", id="following-nearest-then"
        ),
        pytest.param(
            "preceding-sibling::b[1][c]",
            "preceding-sibling::*[self::b][position() = 1 and c]",
            id="preceding-sibling-nearest-then",
        ),
        pytest.param(
            "following-sibling::b[1][d]",
            "following-sibling::*[self::b][position() = 1 and d]",
            id="following-sibling-nearest-then",
        ),
        pytest.param(
            "descendant::b[1][c]", "descendant::*[self::b][position() = 1 and c]", id="descendant-nearest-then"
        ),
        *(
            pytest.param(f"{axis}::b{sel}", f"{axis}::*[self::b][position() > 0]{sel}", id=f"{axis}{sel}")
            for axis in (
                "ancestor",
                "ancestor-or-self",
                "preceding",
                "following",
                "preceding-sibling",
                "following-sibling",
                "descendant",
            )
            for sel in (
                "[1][c]",
                "[1][c]/d",
                "[2][c]",
                "[last()][c]",
                "[1][2]",
                "[1][position() = 1]",
                "[1][position() = 2]",
                "[1][last() = 1]",
                "[2][last() = 1]",
                "[2][position() = 2]",
                "[last()][c][d]",
            )
        ),
    ],
)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_walk_predicate_agrees_with_the_plain_walk(expression: str, plain: str, seed: int) -> None:
    document: Final[turbohtml.Node] = _random_document(seed, 400)
    for context in _elements(document.xpath("//*")):
        expected: Final[list[str | None]] = [node.attr("i") for node in _elements(context.xpath(plain))]
        assert [node.attr("i") for node in _elements(context.xpath(expression))] == expected
        assert context.xpath(f"count({expression})") == len(expected)
        assert context.xpath(f"boolean({expression})") is bool(expected)
    outer: Final[list[str | None]] = [node.attr("i") for node in _elements(document.xpath("//*")) if node.xpath(plain)]
    assert [node.attr("i") for node in _elements(document.xpath(f"//*[{expression}]"))] == outer


def _random_document(seed: int, size: int) -> turbohtml.Node:
    # Random well-formed markup; every element carries its document position as i for comparing node-sets.
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a seeded document, not a secret
    stack: list[str] = []
    out: list[str] = []
    for index in range(size):
        tag = rng.choice("abcd")
        if (roll := rng.random()) < 0.45 or not stack:
            out.append(f'<{tag} i="{index}">')
            stack.append(tag)
        elif roll < 0.7:
            out.append(f'<{tag} i="{index}"/>')
        else:
            out.append(f"</{stack.pop()}>")
    out.extend(f"</{tag}>" for tag in reversed(stack))
    return parse_xml(f"<r>{''.join(out)}</r>")


def _elements(result: XPathResult) -> list[Element]:
    assert isinstance(result, list)
    return cast("list[Element]", result)


@pytest.mark.parametrize(
    ("expression", "plain"),
    [
        pytest.param("//*/@i[ancestor::b]", "//*/@i[ancestor::*[self::b][position() > 0]]", id="ancestor"),
        pytest.param(
            "//*/@i[ancestor-or-self::b]",
            "//*/@i[ancestor-or-self::*[self::b][position() > 0]]",
            id="ancestor-or-self",
        ),
        pytest.param("//*/@i[preceding::b]", "//*/@i[preceding::*[self::b][position() > 0]]", id="preceding"),
        pytest.param("//*/@i[following::b]", "//*/@i[following::*[self::b][position() > 0]]", id="following"),
        pytest.param("//*/@i[following::b/c]", "//*/@i[following::*[self::b][position() > 0]/c]", id="following-rest"),
        pytest.param(
            "//*/@i[count(preceding::b) = 0]", "//*/@i[count(preceding::*[self::b][position() > 0]) = 0]", id="count"
        ),
        pytest.param(
            "//*/@i[ancestor-or-self::node()[2]]",
            "//*/@i[ancestor-or-self::node()[position() > 0][2]]",
            id="self-node-second",
        ),
        pytest.param(
            "//*/@i[ancestor-or-self::node()[last()]/c]",
            "//*/@i[ancestor-or-self::node()[position() > 0][last()]/c]",
            id="self-node-last-rest",
        ),
        pytest.param(
            "//*/@i[ancestor-or-self::node()[c][2]]",
            "//*/@i[ancestor-or-self::node()[c][position() > 0][2]]",
            id="self-node-predicate-second",
        ),
        pytest.param(
            "//*/@i[ancestor-or-self::node()[0.5]]",
            "//*/@i[ancestor-or-self::node()[position() > 0][0.5]]",
            id="self-node-fraction",
        ),
        pytest.param(
            "//*/@i[ancestor-or-self::node()[0]]",
            "//*/@i[ancestor-or-self::node()[position() > 0][0]]",
            id="self-node-zero",
        ),
        pytest.param("//*/@i[ancestor::b[2]]", "//*/@i[ancestor::*[self::b][position() > 0][2]]", id="ancestor-second"),
        pytest.param(
            "//*/@i[ancestor-or-self::b[c][2]]",
            "//*/@i[ancestor-or-self::*[self::b][c][position() > 0][2]]",
            id="self-or-ancestor-owner-good",
        ),
        pytest.param("//*/@i[descendant::b[2]]", "//*/@i[descendant::*[self::b][position() > 0][2]]", id="descendant"),
        pytest.param(
            "//*/@i[descendant-or-self::b[2]]",
            "//*/@i[descendant-or-self::*[self::b][position() > 0][2]]",
            id="descendant-or-self-name",
        ),
        pytest.param(
            "//*/@i[descendant-or-self::node()[last()]]",
            "//*/@i[descendant-or-self::node()[position() > 0][last()]]",
            id="descendant-or-self-node-last",
        ),
        pytest.param(
            "//*/@i[descendant-or-self::node()[c][last()]]",
            "//*/@i[descendant-or-self::node()[c][position() > 0][last()]]",
            id="descendant-or-self-node-predicate-last",
        ),
        pytest.param("//*/@i[following::b[2]]", "//*/@i[following::*[self::b][position() > 0][2]]", id="following"),
        pytest.param(
            "//*/@i[preceding-sibling::b[2]]",
            "//*/@i[preceding-sibling::*[self::b][position() > 0][2]]",
            id="sibling-owned-second",
        ),
        pytest.param(
            "//*/@i[descendant-or-self::node()[1]]",
            "//*/@i[descendant-or-self::node()[position() > 0][1]]",
            id="descendant-or-self-node-nearest",
        ),
        pytest.param(
            "//*/@i[descendant-or-self::node()[2]]",
            "//*/@i[descendant-or-self::node()[position() > 0][2]]",
            id="descendant-or-self-node-second",
        ),
        pytest.param(
            "//*/@i[descendant-or-self::node()]",
            "//*/@i[descendant-or-self::node()[position() > 0]]",
            id="descendant-or-self-node-any",
        ),
        pytest.param(
            "//*/@i[ancestor-or-self::node()]",
            "//*/@i[ancestor-or-self::node()[position() > 0]]",
            id="self-node-any",
        ),
        pytest.param(
            "//*/@i[preceding-sibling::b]",
            "//*/@i[preceding-sibling::*[self::b][position() > 0]]",
            id="sibling-owned-any",
        ),
        pytest.param(
            "//*/@i[/ancestor-or-self::node()]",
            "//*/@i[/ancestor-or-self::node()[position() > 0]]",
            id="absolute-self-node",
        ),
        pytest.param(
            "//*/@i[/preceding-sibling::b]",
            "//*/@i[/preceding-sibling::*[self::b][position() > 0]]",
            id="absolute-sibling",
        ),
    ],
)
def test_walk_predicate_on_an_attribute_agrees_with_the_plain_walk(expression: str, plain: str) -> None:
    document: Final[turbohtml.Node] = _random_document(5, 300)
    assert [str(node) for node in _elements(document.xpath(expression))] == [
        str(node) for node in _elements(document.xpath(plain))
    ]


@pytest.mark.parametrize(
    ("expression", "plain"),
    [
        pytest.param("count(//b)", "count(//*[self::b][position() > 0])", id="document"),
        pytest.param("count(descendant::b[c])", "count(descendant::*[self::b][c][position() > 0])", id="descendant"),
        pytest.param(
            "count(descendant-or-self::node())", "count(descendant-or-self::node()[position() > 0])", id="or-self"
        ),
        pytest.param(
            "count(//b) + count(//c)",
            "count(//*[self::b][position() > 0]) + count(//*[self::c][position() > 0])",
            id="second-count",
        ),
        pytest.param(
            "//a[count(.//b) = 2]/@i", "//a[count(.//*[self::b][position() > 0]) = 2]/@i", id="count-per-context"
        ),
        pytest.param(
            "//*/@i[count(descendant-or-self::node()) = 1]",
            "//*/@i[count(descendant-or-self::node()[position() > 0]) = 1]",
            id="attribute-context",
        ),
    ],
)
def test_descendant_count_agrees_with_the_plain_walk(expression: str, plain: str) -> None:
    document: Final[turbohtml.Node] = _random_document(7, 300)
    assert document.xpath(expression) == document.xpath(plain)


@pytest.mark.parametrize(
    ("expression", "error", "message"),
    [
        pytest.param("//a[ancestor::x:b[2]]", ValueError, "undefined namespace prefix", id="unbound-prefix"),
        pytest.param("count(//b[count(1) > 0])", TypeError, "count", id="count-descendant-predicate"),
        pytest.param("count(//x:b)", ValueError, "undefined namespace prefix", id="count-descendant-unbound-prefix"),
        pytest.param("count(//b) + count(//c[count(1) > 0])", TypeError, "count", id="second-count-predicate"),
        pytest.param("//a[ancestor::b[count(1)][2]]", TypeError, "count", id="predicate"),
        pytest.param("//a[descendant::b[count(1)]]", TypeError, "count", id="descendant-predicate"),
        pytest.param("//*/@i[ancestor-or-self::node()[count(1)][2]]", TypeError, "count", id="attribute-predicate"),
        pytest.param(
            "//*/@i[descendant-or-self::node()[count(1)][2]]", TypeError, "count", id="attribute-descendant-predicate"
        ),
        pytest.param("//a[ancestor::b[1][count(1)]]", TypeError, "count", id="nearest-then-predicate"),
        pytest.param("//a[ancestor::b[2][count(1)]]", TypeError, "count", id="second-then-predicate"),
        pytest.param("//a[descendant::b[1][count(1)]]", TypeError, "count", id="descendant-nearest-then-predicate"),
        pytest.param("//a[count(ancestor::b[1][count(1)]) = 0]", TypeError, "count", id="count-nearest-then-predicate"),
        pytest.param("//a[count(ancestor::b[2][count(1)]) = 0]", TypeError, "count", id="count-second-then-predicate"),
        pytest.param(
            "//a[count(descendant::b[1][count(1)]) = 0]", TypeError, "count", id="count-descendant-then-predicate"
        ),
    ],
)
def test_positional_selection_raises_what_the_plain_walk_raises(
    expression: str, error: type[Exception], message: str
) -> None:
    document: Final[turbohtml.Node] = _random_document(6, 60)
    with pytest.raises(error, match=message):
        document.xpath(expression)


@pytest.mark.parametrize(
    ("markup", "expression", "plain"),
    [
        pytest.param(
            '<r><c/><a i="1"><c/></a><a i="2"/></r>',
            "//*/@i[ancestor-or-self::node()[not(node())][last()]]",
            "//*/@i[ancestor-or-self::node()[not(node())][position() > 0][last()]]",
            id="attribute-without-good-ancestor",
        ),
        pytest.param(
            '<r><a i="2"/></r>',
            "//*/@i[ancestor-or-self::node()[c][last()]]",
            "//*/@i[ancestor-or-self::node()[c][position() > 0][last()]]",
            id="attribute-with-nothing-good",
        ),
    ],
)
def test_last_selection_on_an_attribute_agrees_with_the_plain_walk(markup: str, expression: str, plain: str) -> None:
    document: Final[Document] = parse_xml(markup)
    assert [str(node) for node in _elements(document.xpath(expression))] == [
        str(node) for node in _elements(document.xpath(plain))
    ]


@pytest.mark.parametrize(
    ("expression", "plain"),
    [
        pytest.param("//a[ancestor::b or sign()]", "//a[ancestor::*[self::b] or sign()]", id="python-call"),
        pytest.param(
            "//a[ancestor::b[2] or sign()]",
            "//a[ancestor::*[self::b][position() > 0][2] or sign()]",
            id="python-call-positional",
        ),
        pytest.param("//a[/]", "//a[/]", id="absolute-root-predicate"),
        pytest.param(
            "//a[(ancestor::b)[1]/ancestor::b[2]]",
            "//a[(ancestor::b)[1]/ancestor::*[self::b][position() > 0][2]]",
            id="filtered-base-predicate",
        ),
    ],
)
def test_walk_predicate_falls_back_to_the_plain_walk(expression: str, plain: str) -> None:
    document: Final[turbohtml.Node] = _random_document(4, 300)
    extensions: Final[XPathExtensions] = {(None, "sign"): lambda _ctx: False}
    assert [str(node) for node in _elements(document.xpath(expression, extensions=extensions))] == [
        str(node) for node in _elements(document.xpath(plain, extensions=extensions))
    ]


@pytest.mark.parametrize(
    "evaluate",
    [
        pytest.param(lambda doc, query, extensions: doc.xpath(query, extensions=extensions), id="direct"),
        pytest.param(lambda doc, query, extensions: XPath(query, extensions=extensions)(doc), id="compiled"),
    ],
)
def test_unused_extensions_preserve_xpath_walk_memo(
    evaluate: Callable[[Document, str, XPathExtensions], XPathResult], work_steps: WorkSteps
) -> None:
    document = parse("<p>x" * 500)
    extensions: XPathExtensions = {(None, "unused"): lambda _: False}
    query = "//p[not(preceding::h2)]"
    search = partial(evaluate, document, query, extensions)
    assert search() == document.select("p")
    work_steps.assert_within(search, partial(document.xpath, query), factor=2)


def test_positional_selection_with_an_extension_that_no_predicate_calls_agrees_with_the_plain_walk() -> None:
    document: Final[turbohtml.Node] = _random_document(4, 300)
    extensions: Final[XPathExtensions] = {(None, "sign"): lambda _ctx: False}
    assert [str(node) for node in _elements(document.xpath("//a[ancestor::b[2]]", extensions=extensions))] == [
        str(node)
        for node in _elements(document.xpath("//a[ancestor::*[self::b][position() > 0][2]]", extensions=extensions))
    ]


def _siblings(count: int) -> Document:
    children: Final[str] = "".join(f'<c k="{index}"/>' for index in range(count))
    return parse_xml(f"<r>{children}</r>")


def _chain(depth: int) -> Document:
    opened: Final[str] = "".join(f'<d k="{index}"><e/>' for index in range(1, depth + 1))
    return parse_xml(f"<r>{opened}{'</d>' * depth}</r>")


def _groups(count: int) -> Document:
    children: Final[str] = "<c/>" * count
    return parse_xml(f"<r>{f'<g><h>{children}</h>{children}</g>' * count}</r>")


def _clustered(count: int) -> Document:
    # The creation-sequence table places a node at its sequence times 0x61C88647 scaled to the table, so members whose
    # products fall in the lowest eighth of the range crowd one eighth of it and every probe walks that crowd.
    members: Final[set[int]] = {index for index in range(count * 8) if index * 0x61C88647 % 2**32 < 2**29}
    children: Final[str] = "".join("<b/>" if index in members else "<x/>" for index in range(count * 8))
    return parse_xml(f"<r>{children}<c/><c/></r>")


def _element_ancestors(node: Element) -> list[Element]:
    return [ancestor for ancestor in node.ancestors if isinstance(ancestor, Element)]


# The sets below pick nodes whose order the tree links settle only after a walk longer than the steps a sort may spend
# per node (a wide sibling list, a deep chain), next to pairs that adjacent links settle at once. Index 0 is the root
# element; in a chain, d at depth j has index 2j - 1 and its e child 2j; in three groups, 6 and 14 are children of the
# first and second g.
@pytest.mark.parametrize(
    ("build", "picks"),
    [
        pytest.param(partial(_siblings, 2400), [501, 504], id="siblings-near"),
        pytest.param(partial(_siblings, 2400), [504, 501], id="siblings-near-reversed"),
        pytest.param(partial(_siblings, 2400), [4, 1500], id="siblings-from-the-first"),
        pytest.param(partial(_siblings, 2400), [2397, 900], id="siblings-from-the-last"),
        pytest.param(partial(_siblings, 2400), [1001, 1701], id="siblings-far"),
        pytest.param(partial(_siblings, 2400), [1701, 1001], id="siblings-far-reversed"),
        pytest.param(partial(_chain, 600), [19, 20], id="parent-then-child"),
        pytest.param(partial(_chain, 600), [20, 19], id="child-then-parent"),
        pytest.param(partial(_chain, 600), [20, 21], id="adjacent-siblings"),
        pytest.param(partial(_chain, 600), [21, 20], id="adjacent-siblings-reversed"),
        pytest.param(partial(_chain, 600), [19, 99], id="ancestor-then-descendant"),
        pytest.param(partial(_chain, 600), [99, 19], id="descendant-then-ancestor"),
        pytest.param(partial(_chain, 600), [20, 22], id="uncle-then-nephew"),
        pytest.param(partial(_chain, 600), [22, 20], id="nephew-then-uncle"),
        pytest.param(partial(_groups, 3), [6, 14], id="first-cousins"),
        pytest.param(partial(_groups, 3), [14, 6], id="first-cousins-reversed"),
        pytest.param(partial(_chain, 600), [20, 100], id="distant-cousins"),
        pytest.param(partial(_chain, 600), [100, 20], id="distant-cousins-reversed"),
        pytest.param(partial(_chain, 600), [200, 999], id="deep-after-shallow"),
        pytest.param(partial(_chain, 600), [999, 200], id="deep-before-shallow"),
    ],
)
def test_variable_node_set_in_document_order(build: Callable[[], Document], picks: list[int]) -> None:
    document: Final[Document] = build()
    elements: Final[list[Element]] = element_list(document.xpath("//*"))
    nodes: Final[list[Element]] = [elements[index] for index in picks]
    assert XPath("$v")(document, v=nodes) == _in_document_order(document, nodes)


def _in_document_order(document: turbohtml.Node, nodes: Iterable[turbohtml.Node]) -> list[turbohtml.Node]:
    position: Final[dict[turbohtml.Node, int]] = {node: index for index, node in enumerate(document.descendants)}
    return sorted(set(nodes), key=position.__getitem__)


@pytest.mark.parametrize(
    "picks",
    [
        pytest.param([1500, 4, 1500], id="repeated-out-of-order"),
        pytest.param([2397, 900, 2397, 900], id="pairs-repeated"),
        pytest.param([4, 4], id="one-node-twice"),
    ],
)
def test_extension_node_set_in_document_order(picks: list[int]) -> None:
    document: Final[Document] = _siblings(2400)
    elements: Final[list[Element]] = element_list(document.xpath("//*"))
    nodes: Final[list[Element]] = [elements[index] for index in picks]
    extensions: Final[XPathExtensions] = {(None, "picked"): lambda _context: nodes}
    assert XPath("picked()", extensions=extensions)(document) == _in_document_order(document, nodes)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda node: {(None, "f"): lambda _context: node}, id="node"),
        pytest.param(lambda node: {(None, "f"): lambda _context: [node]}, id="node-list"),
    ],
)
def test_extensions_annotated_with_any_node_return(build: Callable[[Element], NodeExtensions]) -> None:
    document: Final[Document] = parse_xml("<r><a/><b/></r>")
    extensions: Final[NodeExtensions] = build(element_list(document.xpath("//a"))[0])
    assert document.xpath("name(f())", extensions=extensions) == "a"
    assert list(document.xpath_iter("name(f())", extensions=extensions)) == ["a"]
    assert document.xpath_one("name(f())", extensions=extensions) == "a"
    assert XPath("name(f())", extensions=extensions)(document) == "a"


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda node: node, id="node"),
        pytest.param(lambda node: [node], id="node-list"),
    ],
)
def test_variables_annotated_with_any_node(build: Callable[[Element], NodeVariable]) -> None:
    document: Final[Document] = parse_xml("<r><a/><b/></r>")
    value: Final[NodeVariable] = build(element_list(document.xpath("//a"))[0])
    assert document.xpath("name($v)", v=value) == "a"
    assert list(document.xpath_iter("name($v)", v=value)) == ["a"]
    assert document.xpath_one("name($v)", v=value) == "a"
    assert XPath("name($v)")(document, v=value) == "a"


@pytest.mark.parametrize(
    ("build", "expression", "selects"),
    [
        pytest.param(partial(_siblings, 2400), "$v | $w", lambda node: [node], id="siblings"),
        pytest.param(partial(_chain, 400), "$v | $w", lambda node: [node], id="chain"),
        pytest.param(partial(_groups, 40), "$v | $w", lambda node: [node], id="branches"),
        pytest.param(partial(_groups, 40), "$v/.. | $w", lambda node: [node.parent], id="branch-parents"),
        pytest.param(
            partial(_groups, 40),
            "$v/ancestor-or-self::* | $w",
            lambda node: [node, *_element_ancestors(node)],
            id="branch-ancestors",
        ),
    ],
)
def test_shuffled_node_sets_union_in_document_order(
    build: Callable[[], Document], expression: str, selects: Callable[[Element], list[Element]]
) -> None:
    document: Final[Document] = build()
    elements: Final[list[Element]] = element_list(document.xpath("//*"))
    first: Final[list[Element]] = _shuffled(elements[1:], 300, 1)
    second: Final[list[Element]] = _shuffled(elements[1:], 200, 2)
    expected: Final[list[turbohtml.Node]] = _in_document_order(
        document, [*(found for node in first for found in selects(node)), *second]
    )
    assert XPath(expression)(document, v=first + first[:20], w=second) == expected


def _shuffled(nodes: Sequence[Element], count: int, offset: int) -> list[Element]:
    picked: Final[list[Element]] = list(nodes[offset :: max(1, len(nodes) // count)])
    return [picked[index * 7919 % len(picked)] for index in range(len(picked))]


@pytest.mark.parametrize(
    ("build", "first", "second", "expected"),
    [
        pytest.param(partial(_siblings, 2400), [1001], [1701], [1001, 1701], id="siblings"),
        pytest.param(partial(_siblings, 2400), [1701], [1001], [1001, 1701], id="siblings-reversed"),
        pytest.param(partial(_chain, 600), [999, 1001], [600, 1001], [600, 999, 1001], id="chain"),
    ],
)
def test_union_merge_past_the_walk_budget(
    build: Callable[[], Document], first: list[int], second: list[int], expected: list[int]
) -> None:
    document: Final[Document] = build()
    elements: Final[list[Element]] = element_list(document.xpath("//*"))
    result: Final[list[turbohtml.Node | str] | float | str] = XPath("$v | $w")(
        document, v=[elements[i] for i in first], w=[elements[i] for i in second]
    )
    assert result == [elements[index] for index in expected]


@pytest.mark.parametrize("expression", ["/ | (//e)[3]", "(//e)[3] | /"])
def test_union_with_the_document_node(expression: str) -> None:
    document: Final[Document] = _chain(5)
    assert document.xpath(expression) == [document, node_list(document.xpath("//e"))[2]]


# Detached subtrees of one tree have no common ancestor, so the order between them is undefined; only membership holds.
def test_node_set_across_detached_subtrees_keeps_every_node() -> None:
    document: Final[Document] = _groups(30)
    groups: Final[list[Element]] = element_list(document.xpath("/r/g"))
    for group in groups[:2]:
        group.extract()
    second_children: Final[list[Element]] = [child for child in groups[1].children if isinstance(child, Element)]
    leaves: Final[list[Element]] = [
        *element_list(document.xpath("//c")),
        *element_list(XPath("//c")(groups[0])),
        *second_children,
    ]
    nodes: Final[list[Element]] = _shuffled(leaves, 400, 3)
    assert Counter(node_list(XPath("$v")(document, v=nodes))) == Counter(nodes)
    expected: Final[set[Element]] = {
        ancestor for node in nodes for ancestor in _element_ancestors(node) if ancestor.tag == "g"
    }
    assert set(node_list(XPath("$v/ancestor::g")(document, v=nodes))) == expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("//e/ancestor::d", "//d", id="ancestor"),
        pytest.param("//e/ancestor-or-self::*", "//*", id="ancestor-or-self"),
        pytest.param("//@k/ancestor::d", "//d", id="attribute-contexts"),
        pytest.param("(//d[@k = 3] | //e)/ancestor::r", "/r", id="one-top"),
        pytest.param("//e/ancestor::d[1]", "//d", id="predicate"),
    ],
)
def test_ancestor_step_from_nested_contexts(expression: str, expected: str) -> None:
    document: Final[Document] = _chain(300)
    assert document.xpath(expression) == document.xpath(expected)


@pytest.mark.parametrize(
    ("build", "expression", "expected"),
    [
        pytest.param(
            partial(_chain, 50),
            "(//e)[last()]/ancestor::*",
            lambda elements: [elements[0], *elements[1:-1:2]],
            id="ancestor",
        ),
        pytest.param(
            partial(_chain, 50),
            "(//e)[last()]/ancestor-or-self::*",
            lambda elements: [elements[0], *elements[1:-1:2], elements[-1]],
            id="ancestor-or-self",
        ),
        pytest.param(partial(_chain, 50), "(//e)[last()]/preceding::*", itemgetter(slice(2, -1, 2)), id="preceding"),
        pytest.param(
            partial(_siblings, 50),
            "/r/c[last()]/preceding-sibling::c",
            itemgetter(slice(1, -1)),
            id="preceding-sibling",
        ),
    ],
)
def test_reverse_axis_from_one_node_in_document_order(
    build: Callable[[], Document], expression: str, expected: Callable[[list[Element]], list[Element]]
) -> None:
    document: Final[Document] = build()
    assert document.xpath(expression) == expected(element_list(document.xpath("//*")))


def test_union_after_a_callback_reorders_the_tree() -> None:
    document: Final[turbohtml.Node] = _siblings(600)
    root: Final[turbohtml.Node | str | float] = node_list(document.xpath("/r"))[0]
    assert isinstance(root, Element)
    children: Final[list[Element]] = element_list(document.xpath("/r/c"))
    first: Final[list[Element]] = _shuffled(children, 300, 0)
    second: Final[list[Element]] = _shuffled(children, 200, 1)
    calls: Final[list[None]] = []

    def reverse(_context: SimpleNamespace) -> bool:
        if not calls:
            for child in reversed(root.children):
                child.extract()
                root.append(child)
        calls.append(None)
        return True

    before: Final[list[turbohtml.Node]] = _in_document_order(document, second)
    result: Final[list[turbohtml.Node | str] | float | str] = document.xpath(
        "$v[reverse() and false()] | $w", extensions={(None, "reverse"): reverse}, v=first, w=second
    )
    assert result == before[::-1]


def test_union_after_a_callback_links_a_node_among_numbered_siblings() -> None:
    document: Final[turbohtml.Node] = _siblings(600)
    children: Final[list[Element]] = element_list(document.xpath("/r/c"))
    added: Final[Element] = Element("n")
    calls: Final[list[None]] = []

    def link(_context: SimpleNamespace) -> bool:
        if calls:
            children[300].insert_after(added)
        calls.append(None)
        return True

    result: Final[list[turbohtml.Node | str] | float | str] = document.xpath(
        "$v[count(. | $v) = 2 and link()] | /r/n", extensions={(None, "link"): link}, v=[children[-1], children[1]]
    )
    assert result == [children[1], added, children[-1]]


def test_union_after_callback_unlinks_another_tree() -> None:
    document = _siblings(100)
    children = element_list(document.xpath("/r/c"))
    other = parse_xml("<r><x/></r>")
    calls: list[None] = []

    def unlink(_context: SimpleNamespace) -> bool:
        if not calls:
            other.select("x")[0].extract()
        calls.append(None)
        return True

    assert document.xpath(
        "$v[count(. | $v) = 2 and unlink()]", extensions={(None, "unlink"): unlink}, v=[children[-1], children[1]]
    ) == [children[1], children[-1]]


@pytest.mark.parametrize(
    ("predicate", "control"),
    [
        pytest.param(
            "allowed() and count(. | $pinned) = count($pinned)", "count(. | $pinned) = count($pinned)", id="call-first"
        ),
        pytest.param(
            "count(. | $pinned) = count($pinned) and allowed()", "count(. | $pinned) = count($pinned)", id="call-last"
        ),
        pytest.param("matches(., '^$') and . = $pinned", ". = $pinned", id="regex-and-comparison"),
    ],
)
def test_document_order_beside_a_python_call_grows_linearly(
    predicate: str, control: str, work_steps: WorkSteps
) -> None:
    # The sibling positions sit in a table keyed on node addresses, so the probes each comparison with a pinned node
    # pays change from run to run, and a growth estimate taken from two documents swings past its limit. The control
    # numbers the same siblings in the same order, so it pays the same probes; renumbering them at every call costs
    # several hundred times the control at this length.
    document: Final[Document] = _siblings(4000)
    children: Final[list[Element]] = element_list(document.xpath("/r/c"))
    pinned: Final[list[Element]] = [children[1], children[-1]]
    extensions: Final[XPathExtensions] = {(None, "allowed"): lambda _context: "yes"}
    work_steps.assert_within(
        partial(document.xpath, f"//c[{predicate}]", extensions=extensions, pinned=pinned),
        partial(document.xpath, f"//c[{control}]", pinned=pinned),
        factor=20,
    )


# A sort or merge walks at most a budget proportional to its set before it ranks the set once, and a step from nested
# contexts climbs each ancestor once, so the counted steps grow linearly with the list length or the depth.
@pytest.mark.parametrize(
    ("build", "expression"),
    [
        pytest.param(_siblings, "//c[last()]/preceding-sibling::c | //c[1]", id="reverse-axis"),
        pytest.param(
            _siblings,
            "//c[last()]/preceding-sibling::c | //c[last() - 1]/preceding-sibling::c",
            id="sibling-merge",
        ),
        pytest.param(_chain, "(//d)[position() mod 2 = 0] | //e", id="deep-merge"),
        pytest.param(_chain, "//d[last()]/ancestor::d", id="deep-ancestors"),
        pytest.param(_clustered, "//c/preceding-sibling::b", id="clustered-members"),
    ],
)
def test_document_order_grows_linearly(
    build: Callable[[int], Document], expression: str, work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda size: partial(build(size).xpath, expression), (1000, 4000))


def test_repeated_node_set_sort_is_independent_of_depth(work_steps: WorkSteps) -> None:
    row = '<tr class="x">'
    tables = f"<table>{row * 10}</table>" * 300
    deep = parse("<div>" * 450 + tables)
    flat = parse("<br/>" * 450 + tables)
    # the union with the context node makes each <tr> sort the 3,000 rows again, where (//tr)[1] alone is computed once
    expression = "//tr[@class = (//tr | .)[1]/@class]"
    assert len(node_list(deep.xpath(expression))) == len(node_list(flat.xpath(expression))) == 3000
    work_steps.assert_within(partial(deep.xpath, expression), partial(flat.xpath, expression), factor=3)


def test_repeated_union_ranks_the_same_nodes_within_one_evaluation() -> None:
    document = parse_xml(f"<r>{'<c/>' * 100}</r>")
    children = document.select("c")
    assert (
        document.xpath("count($odd | $even) + count($odd | $even)", odd=children[::2][::-1], even=children[1::2][::-1])
        == 200
    )


def test_union_orders_ranked_nodes_against_another_tree() -> None:
    document = parse_xml(f"<r>{'<c/>' * 100}<g><d/><e/></g></r>")
    children = document.select("c")
    group = document.select("g")[0]
    group.extract()
    others = group.select("d, e")
    expression = "count($many | $many) + count($others | $many) + count($many | $others)"
    assert document.xpath(expression, many=children[::-1], others=others) == 304


def test_small_scoped_union_does_not_rank_whole_tree(work_steps: WorkSteps) -> None:
    section = node_list(parse_xml(f"<r>{'<section/>' * 10_000}</r>").xpath("//section"))[5000]
    assert isinstance(section, Element)
    before = "preceding-sibling::section[1]"
    after = "following-sibling::section[1]"
    assert len(node_list(section.xpath(f"{before} | {after}"))) == 2
    axes = work_steps(partial(section.xpath, before)) + work_steps(partial(section.xpath, after))
    assert work_steps(partial(section.xpath, f"{before} | {after}")) <= 4 * axes


def test_scoped_union_sort_does_not_rank_whole_tree(work_steps: WorkSteps) -> None:
    def build(groups: int) -> Callable[[], XPathResult]:
        group_xml = f"<g>{'<a/><b/>' * 40}</g>"
        group = node_list(parse_xml(f"<r>{group_xml * groups}</r>").xpath("//g"))[0]
        assert isinstance(group, Element)
        return partial(group.xpath, "$nodes | b", nodes=element_list(group.xpath("*"))[::-1])

    assert len(node_list(build(1)())) == 80
    work_steps.assert_within(build(1000), build(1), factor=2)


@pytest.mark.parametrize(
    ("build", "expression"),
    [
        pytest.param(_siblings, "//c/following-sibling::c[@k]", id="following-sibling"),
        pytest.param(_siblings, "//c/preceding-sibling::c[@k]", id="preceding-sibling"),
        pytest.param(_siblings, "//c/following::c[@k]", id="following"),
        pytest.param(_siblings, "//c/preceding::c[@k]", id="preceding"),
        pytest.param(_chain, "//e/ancestor::d[@k]", id="ancestor"),
        pytest.param(_chain, "//d//d[@k]", id="descendant"),
        pytest.param(_chain, "//e/ancestor::d[not(@z)][@k = '1' or @k]", id="ancestor-boolean-predicates"),
    ],
)
def test_predicate_from_many_contexts_grows_linearly(
    build: Callable[[int], Document], expression: str, work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda size: partial(build(size).xpath, expression), (1000, 4000))


def _comb(depth: int) -> Document:
    # each level opens with a leaf, so every context's preceding axis meets one leaf per level above it
    opened: Final[str] = "".join(f'<d k="{index % 3}"><f/>' for index in range(1, depth + 1))
    return parse_xml(f"<r>{opened}{'</d>' * depth}</r>")


# Each context counts positions along its own stretch of the axis; contexts whose stretches overlap share one walk and
# the predicate's offsets are read off it, so the counted steps grow with the axis length instead of its square.
@pytest.mark.parametrize(
    ("build", "expression"),
    [
        pytest.param(_siblings, "//c/following-sibling::c[position() > 1]", id="following-sibling"),
        pytest.param(_siblings, "//c/following-sibling::c[last()]", id="following-sibling-last"),
        pytest.param(_siblings, "//c/preceding-sibling::c[position() < last()]", id="preceding-sibling"),
        pytest.param(_siblings, "//c/following::c[2]", id="following"),
        pytest.param(_siblings, "//c/preceding::c[position() > 2]", id="preceding"),
        pytest.param(_siblings, "//c/following-sibling::c[@k > 2][position() > 1]", id="filter-then-position"),
        pytest.param(_chain, "//d/ancestor::d[position() > 1]", id="ancestor"),
        pytest.param(_chain, "//e/ancestor-or-self::*[last() - 1]", id="ancestor-or-self"),
        pytest.param(_chain, "//d/descendant::d[position() > 1]", id="descendant"),
        pytest.param(_chain, "//d/descendant-or-self::e[last()]", id="descendant-or-self"),
        pytest.param(_comb, "//d/preceding::f[position() > 1]", id="preceding-leaves"),
        pytest.param(_comb, "//f/preceding::d[1]", id="preceding-levels"),
    ],
)
def test_positional_predicate_from_many_contexts_grows_linearly(
    build: Callable[[int], Document], expression: str, work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(lambda size: partial(build(size).xpath, expression), (1000, 4000))


def test_clustered_members_come_back_in_document_order() -> None:
    document: Final[Document] = _clustered(200)
    assert document.xpath("//c/preceding-sibling::b") == document.xpath("//b")


@pytest.mark.parametrize("context", ["//*", "//@*", "//text()", "//*/namespace::*"])
@pytest.mark.parametrize(
    "path",
    [
        "self::b",
        "child::b",
        "descendant::b",
        "descendant-or-self::b",
        "descendant-or-self::node()",
        "parent::b",
        "ancestor::b",
        "ancestor-or-self::b",
        "ancestor-or-self::node()",
        "following-sibling::b",
        "preceding-sibling::b",
        "following::b",
        "preceding::b",
        "attribute::x",
        "namespace::*",
        "node()",
        "b/i",
        "*//i",
        "*[2]",
        "following-sibling::*[@x][last()]",
        "preceding::*[i][1]/@x",
        "(b | i)/..",
        "$nodes/b",
        "/r/i",
    ],
)
def test_a_path_tested_for_emptiness_agrees_with_its_count(context: str, path: str) -> None:
    document: Final[Document] = parse_xml(
        '<r><b x="1"><i/>t<b><i x="2"/><b/></b></b><i><b/><!--c--></i><a><b x="3"/><i/><b><i/></b></a><i x="4"/></r>'
    )
    nodes: Final[list[Element]] = document.select("i")
    checks: Final[tuple[tuple[str, str], ...]] = (
        (path, f"count({path}) > 0"),
        (f"not({path})", f"count({path}) = 0"),
        (f"boolean({path})", f"count({path}) > 0"),
        (f"{path} and @x", f"count({path}) > 0 and @x"),
        (f"@x or {path}", f"@x or count({path}) > 0"),
    )
    tested: Final[list[list[turbohtml.Node | str] | float | str]] = [
        document.xpath(f"{context}[{test}]", nodes=nodes) for test, _ in checks
    ]
    counted: Final[list[list[turbohtml.Node | str] | float | str]] = [
        document.xpath(f"{context}[{count}]", nodes=nodes) for _, count in checks
    ]
    assert tested == counted
    assert document.xpath(f"boolean({path})", nodes=nodes) is document.xpath(f"count({path}) > 0", nodes=nodes)


def test_long_union_in_predicate_needs_no_c_stack() -> None:
    # the //X collapse scans each predicate for position()/last(); a union spine there is as deep as it is long
    code = (
        "import threading, turbohtml\n"
        "doc = turbohtml.parse('<p><a/></p><p></p>')\n"
        "expr = '//p[' + ' | '.join(['a'] * 10000) + ']'\n"
        "result = []\n"
        "threading.stack_size(128 * 1024)\n"
        "worker = threading.Thread(target=lambda: result.append(len(doc.xpath(expr))))\n"
        "worker.start()\n"
        "worker.join()\n"
        "print(result[0])\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # argv is a fixed list, so no shell is involved
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert (result.returncode, result.stdout) == (0, "1\n"), result.stderr


def test_moderately_nested_expression_still_evaluates(doc: turbohtml.Node) -> None:
    assert doc.xpath(f"{'(' * 50}1 + 1{')' * 50}") == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("opening", "innermost", "closing"),
    [
        pytest.param("descendant-or-self::node()[", "true()", "]", id="step-predicate"),
        pytest.param("(self::node())[", "true()", "]", id="filter-predicate"),
        pytest.param("(", "self::node()", ")/descendant-or-self::node()", id="path-base"),
        pytest.param("count(ancestor-or-self::node()[", "true()", "])", id="function-over-predicate"),
        pytest.param("boolean(", "true()", ")", id="function-argument"),
        pytest.param("(2*", "3", ")", id="operator"),
        pytest.param("-(", "1", ")", id="unary-minus"),
    ],
)
def test_nesting_the_cap_admits_fits_a_small_thread_stack(opening: str, innermost: str, closing: str) -> None:
    # a level of each shape puts different frames on the C stack, a predicate in a step three times what an operator
    # does; whatever depth the cap admits has to fit a thread as small as musl's default, and past it the expression
    # raises. A subprocess turns a regression into a clean failure instead of a killed worker.
    code = (
        "import sys, threading, turbohtml\n"
        "doc = turbohtml.parse('<p>')\n"
        "opening, innermost, closing = sys.argv[1:]\n"
        "evaluated = []\n"
        "def run():\n"
        "    for depth in (*range(1, 64 + 7), *(64 * scale for scale in (4, 9, 15))):\n"
        "        try:\n"
        "            doc.xpath(opening * depth + innermost + closing * depth)\n"
        "        except ValueError as error:\n"
        "            assert 'nested too deeply' in str(error), error\n"
        "        else:\n"
        "            evaluated.append(depth)\n"
        "threading.stack_size(128 * 1024)\n"
        "worker = threading.Thread(target=run)\n"
        "worker.start()\n"
        "worker.join()\n"
        "print(8 <= evaluated[-1] < 64 and evaluated == list(range(1, evaluated[-1] + 1)))\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed argv, no shell
        [sys.executable, "-c", code, opening, innermost, closing],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, "True\n"), result.stderr


def _thread_stack_accepted(kib: int) -> bool:
    previous = threading.stack_size()
    accepted = False
    with suppress(ValueError):  # the platform's minimum thread stack is above this size
        threading.stack_size(kib * 1024)
        accepted = True
    threading.stack_size(previous)
    return accepted


@pytest.mark.parametrize(
    ("opening", "innermost", "closing"),
    [
        pytest.param("(2*", "3", ")", id="operator"),
        pytest.param("boolean(", "true()", ")", id="function-argument"),
        pytest.param("descendant-or-self::node()[", "true()", "]", id="step-predicate"),
    ],
)
@pytest.mark.skipif(not _thread_stack_accepted(52), reason="the platform's minimum thread stack is above 52 KiB")
def test_nesting_on_the_smallest_thread_stack_raises_cleanly(opening: str, innermost: str, closing: str) -> None:
    # 52 KiB is too small for the cap; past what the stack holds the expression raises like one past the cap. Linux on
    # arm64 refuses a thread that small, so there the test is skipped
    code = (
        "import sys, threading, turbohtml\n"
        "doc = turbohtml.parse('<p>')\n"
        "opening, innermost, closing = sys.argv[1:]\n"
        "evaluated = []\n"
        "def run():\n"
        "    for depth in range(1, 64 + 7):\n"
        "        try:\n"
        "            doc.xpath(opening * depth + innermost + closing * depth)\n"
        "        except ValueError as error:\n"
        "            assert 'nested too deeply' in str(error), error\n"
        "        else:\n"
        "            evaluated.append(depth)\n"
        "threading.stack_size(52 * 1024)\n"
        "worker = threading.Thread(target=run)\n"
        "worker.start()\n"
        "worker.join()\n"
        "print(evaluated == list(range(1, evaluated[-1] + 1)))\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed argv, no shell
        [sys.executable, "-c", code, opening, innermost, closing],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, "True\n"), result.stderr


@pytest.mark.parametrize(
    ("left", "right"),
    [
        pytest.param(("2",) * 32, ("1",) * 32, id="descending"),
        pytest.param(("1",) * 32, ("2",) * 32, id="ascending"),
        pytest.param(("2",) * 32, ("2",) * 32, id="equal"),
        pytest.param(("2",) * 31 + ("0",), ("1",) * 32, id="late-left-minimum"),
        pytest.param(("1",) * 31 + ("3",), ("2",) * 32, id="late-left-maximum"),
        pytest.param(("2",) * 32, ("1",) * 31 + ("3",), id="late-right-maximum"),
        pytest.param(("1",) * 32, ("2",) * 31 + ("0",), id="late-right-minimum"),
        pytest.param(("NaN",) * 32, ("1",) * 32, id="left-nan"),
        pytest.param(("1",) * 32, ("NaN",) * 32, id="right-nan"),
        pytest.param(("NaN", "1") * 16, ("NaN", "2") * 16, id="nan-and-numbers"),
        pytest.param(("1", "NaN") * 16, ("2", "NaN") * 16, id="numbers-and-nan"),
        pytest.param(("-0",) * 16, ("0",) * 16, id="signed-zero"),
        pytest.param(("2",) * 15, ("1",) * 16, id="small-left"),
        pytest.param(("2",) * 16, ("1",) * 15, id="small-right"),
    ],
)
@pytest.mark.parametrize(
    ("operation", "compare"),
    [
        pytest.param("<", lt, id="lt"),
        pytest.param("<=", le, id="le"),
        pytest.param(">", gt, id="gt"),
        pytest.param(">=", ge, id="ge"),
    ],
)
def test_numeric_node_set_comparison(
    left: tuple[str, ...], right: tuple[str, ...], operation: str, compare: Callable[[float, float], bool]
) -> None:
    document: Final[Document] = parse_xml(
        f"<root>{''.join(f'<left>{value}</left>' for value in left)}"
        f"{''.join(f'<right>{value}</right>' for value in right)}</root>"
    )
    assert document.xpath(f"//left {operation} //right") is any(
        compare(float(first), float(second)) for first in left for second in right
    )


@pytest.mark.parametrize("size", [pytest.param(size, id=str(size)) for size in (0, 1, 15, 16, 17, 32, 64)])
@pytest.mark.parametrize(
    "operation", [pytest.param("intersection", id="intersection"), pytest.param("difference", id="difference")]
)
def test_set_filter_preserves_nodes(size: int, operation: str) -> None:
    document: Final[Document] = parse_xml(
        f"""<root>{"".join(f'<item id="{index}">same</item>' for index in range(size))}</root>"""
    )
    assert document.xpath(f"set:{operation}(//item, //item[position() mod 2 = 0])/@id") == [
        str(index) for index in range(size) if (index % 2 == 1) == (operation == "intersection")
    ]


@pytest.mark.parametrize(
    "operation", [pytest.param("intersection", id="intersection"), pytest.param("difference", id="difference")]
)
def test_set_filter_distinguishes_attributes(operation: str) -> None:
    document: Final[Document] = parse_xml(f"""<root>{'<item a="same" b="same"/>' * 64}</root>""")
    assert document.xpath(f"set:{operation}(//item/@*, //item/@a)") == ["same"] * 64


@pytest.mark.parametrize("size", [pytest.param(size, id=str(size)) for size in (0, 1, 15, 16, 17, 64)])
@pytest.mark.parametrize(
    ("right", "overlap"),
    [pytest.param("//right/item", False, id="disjoint"), pytest.param("//item", True, id="first-overlap")],
)
def test_sets_share_a_node(size: int, right: str, *, overlap: bool) -> None:
    document: Final[Document] = parse_xml(
        f"<root><left>{'<item/>' * size}</left><right>{'<item/>' * size}</right></root>"
    )
    assert document.xpath(f"set:has-same-node(//left/item, {right})") is (overlap and size > 0)


def test_sets_share_a_later_node() -> None:
    document: Final[Document] = parse_xml(f"<root>{'<item/>' * 64}</root>")
    assert document.xpath("set:has-same-node(//item, //item[position() > 32])") is True


@pytest.mark.parametrize(
    ("expression", "selector"),
    [
        pytest.param("unordered(//li) | //ul", "ul, li", id="left-extension"),
        pytest.param("//ul | unordered(//li)", "ul, li", id="right-extension"),
        pytest.param("unordered(//li) | unordered(//li)", "li", id="both-extensions"),
    ],
)
def test_union_orders_extension_results(expression: str, selector: str) -> None:
    document: Final[Document] = parse(f"<ul>{''.join(f'<li>{index}</li>' for index in range(100))}</ul>")
    assert document.xpath(expression, extensions={(None, "unordered"): _unordered}) == document.select(selector)


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        pytest.param((), (), (False, False), id="empty"),
        pytest.param(("a",) * 16, (), (False, False), id="empty-right"),
        pytest.param((), ("a",) * 16, (False, False), id="empty-left"),
        pytest.param(("a",) * 15, ("b",) * 16, (False, True), id="small-left"),
        pytest.param(("a",) * 16, ("b",) * 15, (False, True), id="small-right"),
        pytest.param(("a",) * 16, ("b",) * 16, (False, True), id="disjoint"),
        pytest.param(("a",) * 32, ("a",) * 32, (True, False), id="equal"),
        pytest.param(("a",) * 31 + ("b",), ("c",) * 31 + ("b",), (True, True), id="late-match"),
        pytest.param(("a",) * 31 + ("b",), ("a",) * 32, (True, True), id="unequal-left"),
        pytest.param(("a",) * 32, ("a",) * 31 + ("b",), (True, True), id="unequal-right"),
        pytest.param(("",) * 16, ("",) * 16, (True, False), id="empty-strings"),
        pytest.param(("é",) * 16, ("e\u0301",) * 16, (False, True), id="no-normalization"),
        pytest.param(("雪𐀀",) * 16, ("雪𐀀",) * 16, (True, False), id="wide-unicode"),
    ],
)
@pytest.mark.parametrize(
    ("operation", "index"), [pytest.param("=", 0, id="equal"), pytest.param("!=", 1, id="unequal")]
)
def test_node_set_value_comparison(
    left: tuple[str, ...], right: tuple[str, ...], expected: tuple[bool, bool], operation: str, index: int
) -> None:
    document: Final[Document] = parse_xml(
        f"<root>{''.join(f'<left>{value}</left>' for value in left)}"
        f"{''.join(f'<right>{value}</right>' for value in right)}</root>"
    )
    assert document.xpath(f"//left {operation} //right") is expected[index]


def test_comparison_uses_attribute_values() -> None:
    document: Final[Document] = parse_xml(f"""<root>{'<item left="same" right="same"/>' * 32}</root>""")
    assert document.xpath("//item/@left = //item/@right") is True


def test_comparison_uses_empty_attribute_values() -> None:
    document = parse_xml('<root><left value=""/><right value=""/></root>')
    assert document.xpath("//left/@value = //right/@value") is True


def test_comparison_uses_valueless_html_attributes() -> None:
    document = parse(f"<div>{'<p disabled></p>' * 16}{'<span disabled></span>' * 16}</div>")
    assert document.xpath("//p/@disabled = //span/@disabled") is True


@pytest.mark.parametrize(
    ("left", "expected"), [pytest.param("2", True, id="number"), pytest.param("", False, id="empty")]
)
def test_ordered_comparison_uses_attribute_numbers(left: str, *, expected: bool) -> None:
    document = parse_xml(f'<root><left value="{left}"/><right value="3"/></root>')
    assert document.xpath("//left/@value < //right/@value") is expected


def test_ordered_comparison_uses_valueless_html_attribute() -> None:
    document = parse('<p disabled></p><p value="3"></p>')
    assert document.xpath("//p[1]/@disabled < //p[2]/@value") is False


@pytest.mark.parametrize(
    ("value", "control", "expression"),
    [
        pytest.param("x" * 16_000, "x", "//div[.//a/@href = '/login']", id="string"),
        pytest.param("1" * 16_000, "1", "//div[.//a/@href = 5]", id="number"),
        pytest.param(" " * 16_000, " ", "//div[.//a/@href > 5]", id="ordered"),
        pytest.param(" " * 16_000, " ", "//div[5 < .//a/@href]", id="ordered-reversed"),
        pytest.param("1" * 16_000, "1", "//div[sum(.//a/@href) = 5]", id="sum"),
    ],
)
def test_reconstructed_link_attribute_comparison_cost(
    value: str, control: str, expression: str, work_steps: WorkSteps
) -> None:
    markup = f"{'<div>' * 120}<p><a href='{{}}'>{'<p>x' * 2000}"
    document = parse(markup.format(value))
    baseline = parse(markup.format(control))
    assert document.xpath(expression) == baseline.xpath(expression) == []
    work_steps.assert_within(partial(document.xpath, expression), partial(baseline.xpath, expression), factor=5)
    started = process_time()
    assert document.xpath(expression) == []
    assert process_time() - started < 1


def test_numeric_attribute_comparison_refreshes_after_edit() -> None:
    document = parse_xml(f"<r><a href='{'1' * 16_000}'/></r>")
    link = document.select_one("a")
    assert link is not None

    def change(_context: SimpleNamespace) -> bool:
        link.attrs["href"] = f"5{' ' * 15_999}"
        return False

    expression = "//a/@href = 5 or change() or //a/@href = 5"
    assert document.xpath(expression, extensions={(None, "change"): change}) is True


def test_attribute_string_inequality_keeps_string_semantics() -> None:
    document = parse_xml("<r><a href='x'/></r>")
    assert document.xpath("//a/@href != 'x'") is False


def test_comparison_uses_descendant_text() -> None:
    document: Final[Document] = parse_xml(f"<root>{'<left>a<b>b</b>c</left><right>abc</right>' * 32}</root>")
    assert document.xpath("//left = //right") is True


@pytest.mark.parametrize(
    "selection", [pytest.param("//item", id="elements"), pytest.param("//item/@value", id="attributes")]
)
def test_comparison_same_nodes(selection: str) -> None:
    document: Final[Document] = parse_xml(f"""<root>{'<item value="same">same</item>' * 32}</root>""")
    assert document.xpath(f"{selection} = {selection}") is True


@pytest.fixture
def variable_doc() -> turbohtml.Node:
    variable_html: str = (
        "<html><body>"
        "<table><tr id='r1'><td>a</td><td>b</td></tr><tr id='r2'><td>c</td></tr></table>"
        "<p id='a'>one</p><p id='b'>two</p><p id='c'>three</p>"
        "</body></html>"
    )
    return turbohtml.parse(variable_html)


@pytest.mark.parametrize(
    ("expr", "kwargs", "expected"),
    [
        pytest.param("//p[@id=$want]", {"want": "b"}, ["p"], id="string-in-predicate"),
        pytest.param("//p[position()=$n]", {"n": 2}, ["p"], id="int-in-predicate"),
        pytest.param("//p[$keep]", {"keep": True}, ["p", "p", "p"], id="bool-true"),
        pytest.param("//p[$keep]", {"keep": False}, [], id="bool-false"),
        pytest.param("//p[@id=$a or @id=$b]", {"a": "a", "b": "c"}, ["p", "p"], id="two-variables"),
    ],
)
def test_variable_node_set(
    variable_doc: turbohtml.Node, expr: str, kwargs: dict[str, str | int | float | bool], expected: list[str]
) -> None:
    assert variable_tags(variable_doc.xpath(expr, **kwargs)) == expected  # ty: ignore[invalid-argument-type]  # variables unpacked as a dict


def variable_tags(result: XPathResult) -> list[str]:
    return [node.tag if isinstance(node, Element) else str(node) for node in node_list(result)]


@pytest.mark.parametrize(
    ("expr", "kwargs", "expected"),
    [
        pytest.param("$s", {"s": "hi"}, "hi", id="string-value"),
        pytest.param("$s", {"s": ""}, "", id="empty-string-value"),
        pytest.param("$n", {"n": 7}, 7.0, id="int-value"),
        pytest.param("$n", {"n": 2.5}, 2.5, id="float-value"),
        pytest.param("$n", {"n": -1}, -1.0, id="minus-one-is-a-value-not-an-error"),
        pytest.param("$b", {"b": True}, True, id="bool-value"),
        pytest.param("$a + $b", {"a": 2, "b": 3}, 5.0, id="arithmetic"),
        pytest.param("count(//p) = $n", {"n": 3}, True, id="compared-to-count"),
    ],
)
def test_variable_scalar(
    variable_doc: turbohtml.Node,
    expr: str,
    kwargs: dict[str, str | int | float | bool],
    *,
    expected: str | float | bool,
) -> None:
    assert variable_doc.xpath(expr, **kwargs) == expected  # ty: ignore[invalid-argument-type]  # variables unpacked as a dict


def test_unbound_variable_without_any_binding(variable_doc: turbohtml.Node) -> None:
    with pytest.raises(ValueError, match="unbound variable"):
        variable_doc.xpath("$missing")


def test_unbound_variable_with_other_bindings_present_length_differs(variable_doc: turbohtml.Node) -> None:
    with pytest.raises(ValueError, match="unbound variable"):
        variable_doc.xpath("$missing", other="x")


def test_unbound_variable_same_length_different_name(variable_doc: turbohtml.Node) -> None:
    with pytest.raises(ValueError, match="unbound variable"):
        variable_doc.xpath("$abc", xyz="v")


def test_unsupported_variable_type(variable_doc: turbohtml.Node) -> None:
    with pytest.raises(TypeError, match="an iterable of nodes"):
        variable_doc.xpath("//p[@id=$x]", x=[1, 2])  # ty: ignore[invalid-argument-type]  # ints are not elements


def test_unsupported_type_after_a_valid_binding_frees_the_partial(variable_doc: turbohtml.Node) -> None:
    with pytest.raises(TypeError, match="an iterable of nodes"):
        variable_doc.xpath("$good", good="x", bad=[1])  # ty: ignore[invalid-argument-type]  # the second binding is unsupported


class _Text(str):  # ruff:ignore[subclass-builtin]  # the entries must accept a str subclass as a str
    __slots__ = ()


_PythonValue: TypeAlias = "float | str | bytes | dict[str, int] | Element | list[Element] | None"


def _bind_variable(document: Document, value: _PythonValue) -> XPathResult:
    return document.xpath("$v", v=cast("str", value))


def _bind_compiled_variable(document: Document, value: _PythonValue) -> XPathResult:
    return XPath("$v")(document, v=cast("str", value))


def _return_from_extension(document: Document, value: _PythonValue) -> XPathResult:
    return document.xpath("g()", extensions={(None, "g"): lambda _context: cast("str", value)})


_XPATH_ENTRIES: Final[tuple[Callable[[Document, _PythonValue], XPathResult], ...]] = (
    _bind_variable,
    _bind_compiled_variable,
    _return_from_extension,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(5, 5.0, id="int"),
        pytest.param(1.5, 1.5, id="float"),
        pytest.param(True, True, id="bool"),
        pytest.param(_Text("1"), "1", id="str-subclass"),
        pytest.param("\ud800", "\ud800", id="lone-surrogate"),
    ],
)
@pytest.mark.parametrize("entry", _XPATH_ENTRIES)
def test_python_scalars_at_each_xpath_entry(
    value: float | str, expected: float | str, entry: Callable[[Document, _PythonValue], XPathResult]
) -> None:
    assert entry(parse_xml("<r/>"), value) == expected


@pytest.mark.parametrize(
    "wrap",
    [pytest.param(lambda root: [root], id="list"), pytest.param(lambda root: root, id="node")],
)
@pytest.mark.parametrize("entry", _XPATH_ENTRIES)
def test_python_elements_at_each_xpath_entry(
    wrap: Callable[[Element], Element | list[Element]], entry: Callable[[Document, _PythonValue], XPathResult]
) -> None:
    document = parse_xml("<r/>")
    root = cast("Element", document.root)
    assert entry(document, wrap(root)) == [root]


@pytest.mark.parametrize(
    "value", [pytest.param(None, id="none"), pytest.param(b"1", id="bytes"), pytest.param({"a": 1}, id="dict")]
)
@pytest.mark.parametrize("entry", _XPATH_ENTRIES)
def test_python_values_of_another_type_at_each_xpath_entry_raise(
    value: bytes | dict[str, int] | None, entry: Callable[[Document, _PythonValue], XPathResult]
) -> None:
    with pytest.raises(TypeError, match="must be str, int, float, bool, a node, or an iterable of nodes"):
        entry(parse_xml("<r/>"), value)


def test_integer_too_large_for_a_double(variable_doc: turbohtml.Node) -> None:
    with pytest.raises(OverflowError):
        variable_doc.xpath("$n", n=10**400)


def test_missing_expression_argument(variable_doc: turbohtml.Node) -> None:
    with pytest.raises(TypeError):
        variable_doc.xpath()  # ty: ignore[missing-argument]  # the no-argument path raises at the C boundary


def test_variable_through_xpath_iter(variable_doc: turbohtml.Node) -> None:
    items = [node for node in variable_doc.xpath_iter("//p[@id=$w]", w="a") if isinstance(node, Element)]
    assert [node.tag for node in items] == ["p"]


def test_variable_through_xpath_one(variable_doc: turbohtml.Node) -> None:
    result = variable_doc.xpath_one("//p[@id=$w]", w="c")
    assert isinstance(result, Element)
    assert result.text == "three"


def query(node: turbohtml.Node, expression: str) -> list[Element]:
    return [item for item in node_list(node.xpath(expression)) if isinstance(item, Element)]


def reversed_with_duplicate(node: turbohtml.Node) -> list[Element]:
    paragraphs = query(node, "//p")
    return [paragraphs[1], paragraphs[0], paragraphs[1]]


@pytest.mark.parametrize(
    ("expr", "make_kwargs", "expected_ids"),
    [
        pytest.param(
            "$start//tr",
            lambda document: {"start": query(document, "//table")[0]},
            ["r1", "r2"],
            id="single-element-feeds-a-descendant-step",
        ),
        pytest.param(
            "$rows",
            lambda document: {"rows": query(document, "//tr")},
            ["r1", "r2"],
            id="node-set-returned-directly-as-a-list",
        ),
        pytest.param(
            "$rows | //p",
            lambda document: {"rows": query(document, "//tr")},
            ["r1", "r2", "a", "b", "c"],
            id="union-with-a-node-set",
        ),
        pytest.param(
            "//tr[. = $first]",
            lambda document: {"first": query(document, "//tr[@id='r1']")},
            ["r1"],
            id="predicate-references-a-node-set",
        ),
        pytest.param(
            "$items",
            lambda document: {"items": reversed_with_duplicate(document)},
            ["a", "b"],
            id="normalized-to-document-order-without-duplicates",
        ),
        pytest.param(
            "$items",
            lambda document: {"items": query(document, "//section")},
            [],
            id="empty-node-set",
        ),
    ],
)
def test_node_set_variable_resolves_to_elements(
    variable_doc: turbohtml.Node,
    expr: str,
    make_kwargs: Callable[[turbohtml.Node], dict[str, Element | list[Element]]],
    expected_ids: list[str],
) -> None:
    assert ids(variable_doc.xpath(expr, **make_kwargs(variable_doc))) == expected_ids  # ty: ignore[invalid-argument-type]  # variables unpacked as a dict


def ids(result: XPathResult) -> list[str | None]:
    return [node.attr("id") for node in node_list(result) if isinstance(node, Element)]


def test_node_set_variable_feeds_a_path_step(variable_doc: turbohtml.Node) -> None:
    assert variable_tags(variable_doc.xpath("$rows/td", rows=query(variable_doc, "//tr"))) == ["td", "td", "td"]


@pytest.mark.parametrize(
    ("query_expr", "expected"),
    [
        pytest.param("//p", 3.0, id="count-over-a-populated-node-set"),
        pytest.param("//section", 0.0, id="count-over-an-empty-node-set"),
    ],
)
def test_count_over_a_node_set_variable(variable_doc: turbohtml.Node, query_expr: str, expected: float) -> None:
    assert variable_doc.xpath("count($items)", items=query(variable_doc, query_expr)) == pytest.approx(expected)


def test_node_set_variable_through_xpath_iter(variable_doc: turbohtml.Node) -> None:
    cells = [
        node
        for node in variable_doc.xpath_iter("$rows/td", rows=query(variable_doc, "//tr"))
        if isinstance(node, Element)
    ]
    assert [node.tag for node in cells] == ["td", "td", "td"]


def test_node_set_variable_through_xpath_one(variable_doc: turbohtml.Node) -> None:
    first = variable_doc.xpath_one("$rows", rows=query(variable_doc, "//tr"))
    assert isinstance(first, Element)
    assert first.attr("id") == "r1"


def foreign_nodes() -> list[Element]:
    return query(turbohtml.parse("<html><body><span id='x'>elsewhere</span></body></html>"), "//span")


def yield_then_raise(node: turbohtml.Node) -> Iterator[Element]:
    yield query(node, "//p")[0]
    msg = "boom"
    raise RuntimeError(msg)


@pytest.mark.parametrize(
    ("make_items", "exc", "match"),
    [
        pytest.param(lambda _document: foreign_nodes(), ValueError, "different tree", id="node-from-a-different-tree"),
        pytest.param(yield_then_raise, RuntimeError, "boom", id="iterable-raises-partway"),
    ],
)
def test_node_set_variable_rejects_bad_node_sets(
    variable_doc: turbohtml.Node,
    make_items: Callable[[turbohtml.Node], Iterable[Element]],
    exc: type[Exception],
    match: str,
) -> None:
    with pytest.raises(exc, match=match):
        variable_doc.xpath("$items", items=make_items(variable_doc))


@pytest.mark.parametrize(
    ("evaluate", "match"),
    [
        pytest.param(lambda document, doctype: document.xpath("$v", v=doctype), "variable", id="variable"),
        pytest.param(
            lambda document, _doctype: document.xpath("$v", v=document.children), "variable", id="variable-set"
        ),
        pytest.param(
            lambda document, doctype: document.xpath("dt()", extensions={(None, "dt"): lambda _context: doctype}),
            "extension",
            id="extension",
        ),
        pytest.param(
            lambda document, _doctype: document.xpath(
                "dt()", extensions={(None, "dt"): lambda _context: document.children}
            ),
            "extension",
            id="extension-set",
        ),
    ],
)
def test_doctype_from_python_is_no_xpath_node(evaluate: Callable[[Document, Doctype], object], match: str) -> None:
    document: Final[Document] = parse("<!DOCTYPE html><p>")
    doctype: Final[turbohtml.Node] = document.children[0]
    assert isinstance(doctype, Doctype)
    with pytest.raises(ValueError, match=rf"^xpath {match} .* a doctype, which is not an XPath node$"):
        evaluate(document, doctype)


@pytest.mark.parametrize(
    "evaluate",
    [
        pytest.param(lambda node, items: node.xpath("$items/text()", items=items), id="node-xpath"),
        pytest.param(lambda node, items: XPath("$items/text()")(node, items=items), id="compiled"),
    ],
)
def test_node_set_variable_iterable_moving_the_context_node_to_another_tree(
    evaluate: Callable[[Element, Iterator[Element]], object],
) -> None:
    fragment: Final[Element] = parse_fragment("<p><a>one</a></p>")
    host: Final[Element] = Element("div")

    def anchors() -> Iterator[Element]:
        yield from fragment.select("a")
        host.append(fragment)  # fragment is the only wrapper of its tree, so the move drops the tree's last owner

    with pytest.raises(ValueError, match="context node moved to a different tree"):
        evaluate(fragment, anchors())
    assert fragment.parent == host


@pytest.mark.parametrize(
    "make_items",
    [
        pytest.param(
            lambda document: [query(document, "//p")[0], "not-an-element"], id="non-element-inside-an-iterable"
        ),
        pytest.param(lambda _document: None, id="non-iterable-non-scalar-value"),
    ],
)
def test_node_set_variable_rejects_unsupported_values(
    variable_doc: turbohtml.Node, make_items: Callable[[turbohtml.Node], object]
) -> None:
    with pytest.raises(TypeError, match="an iterable of nodes"):
        variable_doc.xpath("$items", items=make_items(variable_doc))  # ty: ignore[invalid-argument-type]  # deliberately wrong value type


_LXML_DOCS: Final[MappingProxyType[str, str]] = MappingProxyType({
    "article": (
        "<!doctype html><html><head><title>T</title></head><body>"
        '<main><article id="a1"><h2>One</h2><p>p1</p><p class="lead">p2</p></article>'
        '<article id="a2"><h2>Two</h2><p>p3</p></article></main>'
        '<nav><ul><li><a href="/x">x</a></li><li><a href="/y">y</a></li></ul></nav>'
        "</body></html>"
    ),
    "table": (
        "<!doctype html><html><head></head><body><table><thead>"
        "<tr><th>H1</th><th>H2</th></tr></thead><tbody>"
        "<tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr>"
        "</tbody></table></body></html>"
    ),
})

_LXML_EXPRS: Final[tuple[str, ...]] = (
    "//p",
    "//a",
    "//a/@href",
    "//p/text()",
    "//h2/text()",
    "/html/body//p",
    "//article",
    "//article/p",
    "//article/h2",
    "//main/article",
    "//*",
    "//div//span",
    "//nav//a/@href",
    "//td",
    "//tr/td",
    "//table//th/text()",
    "//thead/tr/th",
    "descendant::li",
    "//ul/li/a",
    "/html/head/title/text()",
    "//body/*",
    "//p[1]",
    "//p[2]",
    "//p[last()]",
    "//article/p[1]",
    "//li[position()=2]",
    "//li[position()<3]",
    "//li[position()>1]",
    "//p[@class]",
    "//p[@class='lead']",
    "//a[@href='/x']",
    "//article[@id='a2']/p",
    "//article[h2]",
    "//*[contains(@class,'lea')]",
    "//th[text()='H1']",
    "(//p)[1]",
    "(//p)[last()]",
    "//tr/td[1]",
    "//tr/td[last()]",
    "//p[position()=last()]",
    "//main/following::nav",
    "//nav/preceding::article",
    "//article[1]/following::h2",
    "//article[2]/preceding::h2",
    "//h2/following::p",
    "//td/following::td",
    "//tbody/preceding::th",
    "//thead/following::td",
    "//p | //h2",
    "//th | //td",
    "count(//p)",
    "count(//li)",
    "count(//article)",
    "/node()",
    "count(/node())",
    "count(../node())",
    "count(//node())",
    "count(preceding-sibling::node())",
    "count(self::*)",
    "count(ancestor-or-self::*)",
    "string(//title)",
    "//p[count(//article)=2]",
    "boolean(//p)",
    "boolean(//zzz)",
    "name(//body/namespace::*)",
    "string(//body/namespace::*)",
    "//article[position()=1]/h2/text()",
)


_LXML_SCALAR_PREFIXES: Final[tuple[str, ...]] = ("boolean(", "count(", "name(", "string(")
_LXML_NODESET_EXPRS: Final[list[str]] = [expr for expr in _LXML_EXPRS if not expr.startswith(_LXML_SCALAR_PREFIXES)]
_LXML_SCALAR_EXPRS: Final[list[str]] = [expr for expr in _LXML_EXPRS if expr.startswith(_LXML_SCALAR_PREFIXES)]


@pytest.mark.parametrize("expr", _LXML_NODESET_EXPRS, ids=lambda expr: expr)
@pytest.mark.parametrize("doc_name", list(_LXML_DOCS), ids=list(_LXML_DOCS))
@pytest.mark.oracle
def test_matches_lxml(doc_name: str, expr: str) -> None:
    lxml_html: Final[ModuleType] = pytest.importorskip("lxml.html")
    html: Final[str] = _LXML_DOCS[doc_name]
    ours: Final[list[turbohtml.Node | str] | float | str] = _root_element(html).xpath(expr)
    assert isinstance(ours, list)
    theirs = lxml_html.document_fromstring(html).xpath(expr)
    assert _normalize_lxml(ours) == _normalize_lxml(theirs)


def _root_element(html: str) -> Element:
    # lxml evaluates XPath from the root element, not the document node, so the turbohtml side does too.
    root: Final[Element | None] = parse(html).root
    assert root is not None
    return root


@pytest.mark.oracle
def _normalize_lxml(result: Iterable[turbohtml.Node | str]) -> list[str]:
    out: Final[list[str]] = []
    for item in result:
        if isinstance(item, str):
            out.append(item)
        else:
            tag = getattr(item, "tag", None)
            out.append(tag if isinstance(tag, str) else f"<{type(item).__name__}>")
    return out


@pytest.mark.parametrize("expr", _LXML_SCALAR_EXPRS, ids=lambda expr: expr)
@pytest.mark.parametrize("doc_name", list(_LXML_DOCS), ids=list(_LXML_DOCS))
@pytest.mark.oracle
def test_matches_lxml_scalar(doc_name: str, expr: str) -> None:
    lxml_html: Final[ModuleType] = pytest.importorskip("lxml.html")
    html: Final[str] = _LXML_DOCS[doc_name]
    assert _root_element(html).xpath(expr) == lxml_html.document_fromstring(html).xpath(expr)


@pytest.mark.parametrize(
    "expr",
    [
        "/node()",
        "/descendant::node()",
        "/descendant-or-self::node()",
        "self::node()",
        "parent::node()",
        "following-sibling::node()",
        "preceding-sibling::node()",
        "following::node()",
        "preceding::node()",
        "ancestor-or-self::node()",
    ],
)
def test_node_test_never_yields_doctype(expr: str) -> None:
    html: Final[str] = "<!doctype html><html><body><p>x</p></body></html>"
    doc: Final[Document] = parse(html)
    doctype: Final[Doctype] = next(child for child in doc.children if isinstance(child, Doctype))
    for context in (doc, _root_element(html), doctype):
        selected: Final[list[turbohtml.Node | str] | float | str] = context.xpath(expr)
        assert isinstance(selected, list)
        assert [node for node in selected if isinstance(node, Doctype)] == []


class _Evaluate(Protocol):
    def __call__(self, source: Element, expression: str, extensions: XPathExtensions, /) -> XPathResult: ...


class _UnionEvaluate(Protocol):
    def __call__(
        self,
        source: Element,
        expression: str,
        extensions: XPathExtensions,
        *,
        smart: bool,
    ) -> XPathResult: ...


def _union_compiled(
    source: Element,
    expression: str,
    extensions: XPathExtensions,
    *,
    smart: bool,
) -> XPathResult:
    return XPath(expression, extensions=extensions, smart_strings=smart)(source)


def _union_method(
    source: Element,
    expression: str,
    extensions: XPathExtensions,
    *,
    smart: bool,
) -> XPathResult:
    return source.xpath(expression, extensions=extensions, smart_strings=smart)


@pytest.mark.parametrize(
    "evaluate",
    [pytest.param(_union_method, id="method"), pytest.param(_union_compiled, id="compiled")],
)
@pytest.mark.parametrize("smart", [pytest.param(False, id="plain"), pytest.param(True, id="smart")])
@pytest.mark.parametrize("change", ["replace", "remove", "readd", "unrelated"])
def test_xpath_callback_attribute_union(*, evaluate: _UnionEvaluate, smart: bool, change: str) -> None:
    source: Final[Element] = Element("section", {"id": "old", "other": "value"})

    def mutate(_context: SimpleNamespace) -> list[Element]:
        if change in {"remove", "readd"}:
            del source.attrs["id"]
        if change in {"replace", "readd"}:
            source.attrs["id"] = "new"
        if change == "unrelated":
            source.attrs["other"] = "changed"
        return []

    extensions: Final[XPathExtensions] = {(None, "mutate"): mutate}
    assert evaluate(source, "@id | mutate() | @id", extensions, smart=smart) == ["old"]


@pytest.mark.parametrize("change", ["replace", "remove", "readd", "unrelated"])
def test_xpath_callback_attribute_union_smart_owner(change: str) -> None:
    source: Final[Element] = Element("section", {"id": "old", "other": "value"})

    def mutate(_context: SimpleNamespace) -> list[Element]:
        if change in {"remove", "readd"}:
            del source.attrs["id"]
        if change in {"replace", "readd"}:
            source.attrs["id"] = "new"
        if change == "unrelated":
            source.attrs["other"] = "changed"
        return []

    result = source.xpath("@id | mutate() | @id", extensions={(None, "mutate"): mutate}, smart_strings=True)
    assert isinstance(result, list)
    assert result == ["old"]
    assert isinstance(result[0], XPathString)
    assert (result[0].getparent(), result[0].attrname) == (source, "id")


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("name((@id | mutate())[1])", "id", id="name-first"),
        pytest.param("str:concat(@id | mutate())", "old", id="concat"),
        pytest.param("set:distinct(@id | mutate())", ["old"], id="distinct"),
        pytest.param("set:intersection(@id | mutate(), @id)", ["old"], id="intersection"),
        pytest.param("set:difference(@id | mutate(), @id)", [], id="difference"),
        pytest.param("@id = string(mutate())", False, id="comparison"),
    ],
)
def test_xpath_callback_attribute_consumers(expression: str, *, expected: str | bool | list[str]) -> None:
    source: Final[Element] = Element("section", {"id": "old"})

    def mutate(_context: SimpleNamespace) -> list[Element]:
        source.attrs["id"] = "new"
        return []

    assert source.xpath(expression, extensions={(None, "mutate"): mutate}) == expected


def test_xpath_callback_translate_uses_prior_attribute_value() -> None:
    source: Final[Element] = Element("section", {"id": "old"})

    def mutate(_context: SimpleNamespace) -> str:
        assert source.xpath("string(@id)") == "old"
        source.attrs["id"] = "new"
        return "o"

    assert source.xpath("translate(@id, mutate(), 'O')", extensions={(None, "mutate"): mutate}) == "Old"


@pytest.mark.parametrize("smart", [pytest.param(False, id="plain"), pytest.param(True, id="smart")])
def test_xpath_callback_adopted_pending_owner(*, smart: bool) -> None:
    source: Final[Element] = Element("section", {"id": "old"}, children=[Element("b")])
    target: Final[Element] = Element("main")

    def adopt(_context: SimpleNamespace) -> list[Element]:
        target.append(source)
        return []

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        ". | @id | adopt()", extensions={(None, "adopt"): adopt}, smart_strings=smart
    )
    assert isinstance(result, list)
    assert result[0] == source
    assert isinstance(result[0], Element)
    result[0].attrs["live"] = "yes"
    assert target.select("section[live=yes]") == [source]
    assert result[1] == "old"


def test_xpath_callback_adopted_pending_owner_smart_string_owner() -> None:
    source: Final[Element] = Element("section", {"id": "old"}, children=[Element("b")])
    target: Final[Element] = Element("main")

    def adopt(_context: SimpleNamespace) -> list[Element]:
        target.append(source)
        return []

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        ". | @id | adopt()", extensions={(None, "adopt"): adopt}, smart_strings=True
    )
    assert isinstance(result, list)
    assert isinstance(result[1], XPathString)
    assert result[1].getparent() == source


@pytest.mark.parametrize("size", [3, 24])
@pytest.mark.parametrize("operation", ["set:intersection", "set:difference"])
def test_xpath_callback_attribute_membership(size: int, operation: str) -> None:
    source: Final[Element] = Element("section", {f"attr{index}": str(index) for index in range(size)})

    def mutate(_context: SimpleNamespace) -> list[Element]:
        for index in range(size):
            source.attrs[f"attr{index}"] = "changed"
        return []

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        f"{operation}(@* | mutate(), @*)", extensions={(None, "mutate"): mutate}
    )
    assert result == [str(index) for index in range(size)] * (operation == "set:intersection")


def test_xpath_callback_preserves_adopted_context() -> None:
    source: Final[Element] = Element("section")
    target: Final[Element] = Element("main")

    def adopt(_context: SimpleNamespace) -> list[Element]:
        target.append(source)
        return []

    def inspect(context: SimpleNamespace) -> bool:
        context.context_node.attrs["live"] = "yes"
        return context.context_node == source and target.select("section[live=yes]") == [source]

    assert (
        source.xpath("count(. | adopt()) + inspect()", extensions={(None, "adopt"): adopt, (None, "inspect"): inspect})
        == 2
    )


def test_xpath_callback_attribute_ordinal_collision() -> None:
    source: Final[Element] = Element("section", {"old": "first"})

    def mutate(_context: SimpleNamespace) -> list[Element]:
        del source.attrs["old"]
        source.attrs["new"] = "second"
        return []

    assert source.xpath("@* | mutate() | @*", extensions={(None, "mutate"): mutate}) == ["first", "second"]


def test_xpath_callback_shrinks_parsed_attributes() -> None:
    source: Final[Element] = parse('<section a="one" b="two" c="three" d="four"></section>').select("section")[0]

    def mutate(_context: SimpleNamespace) -> list[Element]:
        for name in ("a", "b", "c", "d"):
            del source.attrs[name]
        source.attrs["new"] = "changed"
        return []

    assert source.xpath("@* | mutate()", extensions={(None, "mutate"): mutate}) == ["one", "two", "three", "four"]


def test_xpath_callback_result_finalizer_adopts_node() -> None:
    source: Final[Element] = Element("section", children=[Element("b")])
    child: Final[turbohtml.Node] = source.children[0]
    assert isinstance(child, Element)
    target: Final[Element] = Element("main")

    def produce(_context: SimpleNamespace) -> Iterator[Element]:
        result = (node for node in (child,))
        finalize(result, target.append, child)
        return result

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        "produce()", extensions={(None, "produce"): produce}
    )
    assert isinstance(result, list)
    assert result[0] == child
    assert isinstance(result[0], Element)
    result[0].attrs["live"] = "yes"
    assert child.attrs["live"] == "yes"


def test_union_callbacks_keep_earlier_nodes_pinned(work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], XPathResult]:
        extensions: XPathExtensions = {(None, "present"): lambda _context: True}
        return partial(parse("<p>x" * size).xpath, f"//p{'|*[present()]' * size}", extensions=extensions)

    assert tags(build(3)()) == ["html", "p", "p", "p"]
    work_steps.assert_linear(build, (100, 400))


def test_union_callback_merges_small_operands_once_they_outgrow_the_result() -> None:
    # each operand is small next to //p, so it waits for one merge until the waiting nodes outnumber the result
    document = parse("<p>x" * 8)
    extensions: XPathExtensions = {(None, "present"): lambda _context: True}
    assert document.xpath(f"//p{'|//p[1][present()]' * 10}", extensions=extensions) == document.select("p")


def test_union_rejects_scalar_after_callback() -> None:
    with pytest.raises(TypeError, match="a union of non-node-sets"):
        parse("<p>x").xpath("//p | *[present()] | false()", extensions={(None, "present"): lambda _context: True})


def test_callback_union_bounds_overlapping_results() -> None:
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")
    document = parse("<p>x" * 1000)
    tracing.start()
    try:
        found = document.xpath(
            f"//*{'|//p[position() < 100]' * 1000}", extensions={(None, "present"): lambda _context: True}
        )
        peak = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert found == document.xpath("//*")
    assert peak < 2_000_000


def test_callback_union_merges_large_operands_without_sorting(work_steps: WorkSteps) -> None:
    document = parse("<p>x" * 2000)
    extensions: XPathExtensions = {(None, "present"): lambda _context: True}
    expression = f"//p{'|//p' * 8}"
    # Eight two-operand unions evaluate more operands and merge as often, so the longer union must not cost more.
    work_steps.assert_within(
        partial(document.xpath, expression, extensions=extensions),
        lambda: [document.xpath("//p|//p", extensions=extensions) for _ in range(8)],
        factor=1,
    )
    assert document.xpath(expression, extensions=extensions) == document.select("p")
    assert document.xpath("//p | *[present()] | //p | //p", extensions=extensions) == document.xpath("//p | *")


def test_callback_union_keeps_detached_results() -> None:
    document = parse("<p>a<p>b<p>c")

    def detach(_context: SimpleNamespace) -> list[Element]:
        for paragraph in document.select("p"):
            paragraph.extract()
        return []

    result = document.xpath("//p[1] | //p | detach() | //p", extensions={(None, "detach"): detach})
    assert tags(result) == ["p", "p", "p"]


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("text() | adopt() | empty()", id="flat"),
        pytest.param("(text() | adopt())[1] | empty()", id="nested-union"),
        pytest.param(f"text() | empty() | {'self::node()[' * 8}adopt(){']' * 8}", id="nested"),
        pytest.param(f"text() | {'self::node()[' * 8}adopt(){']' * 8} | empty()", id="after-nested"),
    ],
)
def test_xpath_callback_preserves_text_parent(expression: str) -> None:
    source: Final[Element] = Element("section", children=[Text("body")])
    target: Final[Element] = Element("main")

    def adopt(_context: SimpleNamespace) -> list[Element]:
        target.append(source)
        return []

    def empty(_context: SimpleNamespace) -> list[Element]:
        return []

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        expression, extensions={(None, "adopt"): adopt, (None, "empty"): empty}, smart_strings=True
    )
    assert isinstance(result, list)
    assert isinstance(result[0], XPathString)
    result[0].getparent().attrs["live"] = "yes"
    assert (str(result[0]), target.select("section[live=yes]")) == ("body", [source])


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("set:leading(@*, .)", [], id="leading"),
        pytest.param("@*[position() > 1 and keep()]", ["two", "three"], id="predicate-callback"),
        pytest.param("@*/../@*", ["one", "two", "three"], id="parent-round-trip"),
    ],
)
def test_xpath_callback_attribute_paths(expression: str, expected: list[str]) -> None:
    source: Final[Element] = Element("section", {"first": "one", "second": "two", "third": "three"})

    def keep(_context: SimpleNamespace) -> bool:
        return True

    assert source.xpath(expression, extensions={(None, "keep"): keep}) == expected


def test_xpath_callback_adopts_variable_node() -> None:
    source: Final[Element] = Element("section", children=[Element("b")])
    child: Final[turbohtml.Node] = source.children[0]
    assert isinstance(child, Element)
    target: Final[Element] = Element("main")

    def adopt(_context: SimpleNamespace) -> list[Element]:
        target.append(child)
        return []

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        "adopt() | $node", extensions={(None, "adopt"): adopt}, node=child
    )
    assert isinstance(result, list)
    assert isinstance(result[0], Element)
    result[0].attrs["live"] = "yes"
    assert target.select("b[live=yes]") == [child]


def test_xpath_callback_sparse_attribute_union() -> None:
    source: Final[Element] = Element("section", {f"data-item-{index}": str(index) for index in range(48)})
    for index in [*range(1, 16), *range(17, 32), *range(33, 48)]:
        del source.attrs[f"data-item-{index}"]

    def mutate(_context: SimpleNamespace) -> list[Element]:
        for name in source.attrs:
            source.attrs[name] = "changed"
        return []

    assert source.xpath("@* | mutate() | @*", extensions={(None, "mutate"): mutate}) == ["0", "16", "32"]


@pytest.mark.parametrize(
    "expression", ["@second | empty() | @first", "@first | empty() | @second", "empty() | empty() | @*"]
)
def test_xpath_callback_attribute_union_order(expression: str) -> None:
    source: Final[Element] = Element("section", {"first": "one", "second": "two"})

    def empty(_context: SimpleNamespace) -> list[Element]:
        return []

    assert source.xpath(expression, extensions={(None, "empty"): empty}) == ["one", "two"]


def test_xpath_callback_reuses_attribute_name() -> None:
    source: Final[Element] = Element("section", {"new": "placeholder", "old": "first"})
    del source.attrs["new"]

    def mutate(_context: SimpleNamespace) -> list[Element]:
        del source.attrs["old"]
        source.attrs["new"] = "second"
        return []

    assert source.xpath("@* | mutate() | @*", extensions={(None, "mutate"): mutate}) == ["second", "first"]


def test_xpath_callback_mixed_attribute_namespace() -> None:
    source: Final[Element] = Element("section", {"id": "value"})

    def empty(_context: SimpleNamespace) -> list[Element]:
        return []

    assert source.xpath("@id | namespace::* | empty()", extensions={(None, "empty"): empty}) == [
        "http://www.w3.org/XML/1998/namespace",
        _XHTML,
        "value",
    ]


@pytest.mark.parametrize(
    ("expression", "expected", "moved"),
    [
        pytest.param("@id[self::node()[move()]]", ["old"], 1, id="attribute-self"),
        pytest.param("@id[parent::section[move()]]", ["old"], 1, id="attribute-parent"),
        pytest.param("@id[child::node()[move()]]", [], 0, id="empty-first-step"),
    ],
)
def test_xpath_callback_initial_attribute_context(expression: str, expected: list[str], moved: int) -> None:
    source: Final[Element] = Element("section", {"id": "old"})
    target: Final[Element] = Element("main")

    def move(_context: SimpleNamespace) -> bool:
        target.append(source)
        del source.attrs["id"]
        return True

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        expression, extensions={(None, "move"): move}
    )
    assert (result, tuple(target.children)) == (expected, (source,)[:moved])


_XPATH_EVALUATORS: Final[list[pytest.ParameterSet]] = [
    pytest.param(lambda node, expression, extensions: node.xpath(expression, extensions=extensions), id="method"),
    pytest.param(lambda node, expression, extensions: XPath(expression, extensions=extensions)(node), id="compiled"),
]


@pytest.mark.parametrize("evaluate", _XPATH_EVALUATORS)
def test_xpath_extension_keeps_source_arena(evaluate: _Evaluate) -> None:
    source: Final[Element] = Element("section")
    target: Final[Element] = Element("main")

    def adopt(_context: SimpleNamespace) -> float:
        target.append(source)
        return 41.0

    extensions: Final[XPathExtensions] = {(None, "adopt"): adopt}
    result: Final[Sequence[turbohtml.Node | str | float] | float] = evaluate(source, "adopt() + count(.)", extensions)
    assert (result, target.children) == (42.0, (source,))


def test_xpath_extension_keeps_cached_program() -> None:
    source: Final[Element] = Element("section")

    def evict(_context: SimpleNamespace) -> float:
        for index in range(80):
            source.xpath(str(index))
        return 41.0

    assert source.xpath("evict() + 1", extensions={(None, "evict"): evict}) == pytest.approx(42.0)


@pytest.mark.parametrize("evaluate", _XPATH_EVALUATORS)
def test_xpath_extension_keeps_removed_callable(evaluate: _Evaluate) -> None:
    source: Final[Element] = Element("section")
    extensions: Final[XPathExtensions] = {}

    def remove(_context: SimpleNamespace) -> bool:
        extensions.clear()
        return function() is not None

    extensions[None, "remove"] = partial(remove)
    function: Final[ref[Callable[[SimpleNamespace], XPathValue]]] = ref(extensions[None, "remove"])
    result: Final[Sequence[turbohtml.Node | str | float] | float] = evaluate(source, "remove()", extensions)
    gc.collect()
    assert (result, function()) == (True, None)


@pytest.mark.parametrize("evaluate", _XPATH_EVALUATORS)
def test_xpath_extension_validates_yielded_owner(evaluate: _Evaluate) -> None:
    source: Final[Element] = Element("section", children=[Element("b")])
    child: Final[turbohtml.Node] = source.children[0]
    target: Final[Element] = Element("main")

    def move_after_yield(_context: SimpleNamespace) -> Iterator[Element]:
        assert isinstance(child, Element)
        yield child
        target.append(child)

    extensions: Final[XPathExtensions] = {(None, "move"): move_after_yield}
    with pytest.raises(ValueError, match="different document"):
        evaluate(source, "move()", extensions)
    assert target.children == (child,)


@pytest.mark.skipif(sys.implementation.name != "cpython", reason="CPython allocation-triggered collection")
@pytest.mark.parametrize("offset", [0, 1, 2, 4, 32])
def test_xpath_extension_snapshots_arguments(offset: int) -> None:
    thresholds: Final[tuple[int, int, int]] = gc.get_threshold()
    gc.disable()
    gc.collect()
    source: Final[Element] = Element("section", children=[Element("a", {"id": "old"}), Element("b")])
    first, second = source.children
    target: Final[Element] = Element("main")
    changed = False

    def inspect(_context: SimpleNamespace, attrs: list[str], nodes: list[Element]) -> bool:
        return attrs == ["old"] and nodes == [second]

    extensions: Final[dict[tuple[str | None, str], Callable[[SimpleNamespace, list[str], list[Element]], bool]]] = {
        (None, "inspect"): inspect
    }
    selector: Final[XPath] = XPath("inspect(.//a/@id, .//b)", extensions=extensions)
    context: Final[tuple[Element]] = (source,)

    def adopt(phase: str, _info: dict[str, int]) -> None:
        nonlocal changed
        if phase == "start" and not changed:
            changed = True
            target.append(source)
            assert isinstance(first, Element)
            first.attrs["id"] = "changed"

    reserve: Final[list[list[None]]] = [[] for _ in range(512)]
    gc.callbacks.append(adopt)
    try:
        gc.set_threshold(gc.get_count()[0] + offset, thresholds[1], thresholds[2])
        gc.enable()
        result: Final[list[turbohtml.Node | str] | float | str] = selector(*context)
        gc.collect()
    finally:
        gc.disable()
        gc.callbacks.remove(adopt)
        gc.set_threshold(*thresholds)
        gc.enable()
        reserve.clear()
    assert (changed, result, target.children) == (True, True, (source,))


@pytest.mark.parametrize(
    ("kind", "error", "match"),
    [
        pytest.param("type", TypeError, "extension result must be", id="type"),
        pytest.param("owner", ValueError, "different document", id="owner"),
        pytest.param("iterator", LookupError, "iteration resumed", id="iterator"),
    ],
)
def test_xpath_extension_validates_iterator(kind: str, error: type[Exception], match: str) -> None:
    source: Final[Element] = Element("section")

    def invalid(_context: SimpleNamespace) -> Iterator[Element]:
        yield cast("Element", 42) if kind == "type" else Element("other") if kind == "owner" else source
        msg = "iteration resumed"
        raise LookupError(msg)

    with pytest.raises(error, match=match):
        source.xpath("invalid()", extensions={(None, "invalid"): invalid})


def test_xpath_frame_completed_arguments_keep_adopted_node() -> None:
    source: Final[Element] = Element("section", children=[Element("b")])
    child: Final[turbohtml.Node] = source.children[0]
    target: Final[Element] = Element("main")

    def empty(_context: SimpleNamespace) -> list[Element]:
        return []

    def adopt(_context: SimpleNamespace) -> list[Element]:
        target.append(child)
        return []

    def inspect(_context: SimpleNamespace, _first: list[Element], nodes: list[Element], _last: list[Element]) -> bool:
        nodes[0].attrs["live"] = "yes"
        return target.select("b[live=yes]") == [child]

    assert (
        source.xpath(
            "inspect(empty(), .//b, adopt())",
            extensions={(None, "empty"): empty, (None, "adopt"): adopt, (None, "inspect"): inspect},
        )
        is True
    )


@pytest.mark.parametrize(
    ("call", "extensions"),
    [
        pytest.param("matches('a', 'b')", None, id="regex"),
        pytest.param("ext()", {(None, "ext"): lambda _context: False}, id="extension"),
    ],
)
def test_arguments_stored_before_a_python_call_are_pinned_once(
    call: str, extensions: XPathExtensions | None, work_steps: WorkSteps
) -> None:
    def expression(count: int) -> str:
        return f"concat(//li{',1=1' * count},{call})"

    assert parse("<li>" * 3).xpath(expression(3), extensions=extensions) == f"{'true' * 3}false"

    def build(size: int) -> Callable[[], object]:
        document: Final[Document] = parse("<li>" * size)
        return partial(document.xpath, expression(size), extensions=extensions)

    work_steps.assert_linear(build, (250, 1000))


def test_nested_predicates_find_pinned_nodes_in_linear_time(work_steps: WorkSteps) -> None:
    def expression(depth: int) -> str:
        # matches() lets Python run, so each comparison pins its node-sets under the frames nesting it; the `0 = 1`
        # between two `//li` comparisons pins no list item, so the next one looks every item up again
        compared = " or 0 = 1 or ".join(f"//li = '{letter}'" for letter in "abc")
        return f"{'self::node()[' * depth}{compared} or true(){']' * depth} and matches('', '')"

    def build(size: int, depth: int) -> Callable[[], object]:
        return partial(parse("<li>" * size).xpath, expression(depth))

    assert build(8, 10)() is True
    work_steps.assert_linear(lambda size: build(size, 10), (300, 1200))
    work_steps.assert_within(build(1200, 10), build(1200, 0), factor=1.5)


def test_nested_predicates_pair_live_frames_in_linear_time(work_steps: WorkSteps) -> None:
    document: Final[Document] = parse("<li>" * 200)

    def build(depth: int) -> Callable[[], object]:
        # each item's comparison lets Python run under `depth` predicates whose frames are new for every item
        return partial(document.xpath, f"count(//li[{'self::li[' * depth}. != 'z'{']' * depth}]) and matches('', '')")

    assert build(16)() is True
    work_steps.assert_linear(build, (4, 16))


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("div/b[adopt()]", id="contexts"),
        pytest.param("div[seen()]/b[adopt()]", id="steps"),
        pytest.param(f"div/b[{'self::b[' * 8}adopt(){']' * 8}]", id="nested"),
    ],
)
def test_xpath_frame_path_candidates_keep_adopted_nodes(expression: str) -> None:
    source: Final[Element] = Element(
        "section", children=[Element("div", children=[Element("b", {"id": str(index)})]) for index in range(2)]
    )
    target: Final[Element] = Element("main")

    def seen(_context: SimpleNamespace) -> bool:
        return True

    def adopt(context: SimpleNamespace) -> bool:
        target.append(context.context_node)
        return True

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        expression, extensions={(None, "seen"): seen, (None, "adopt"): adopt}
    )
    assert isinstance(result, list)
    for node in result:
        assert isinstance(node, Element)
        node.attrs["live"] = "yes"
    assert [node.attrs["id"] for node in target.select("b[live=yes]")] == ["0", "1"]


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("(.//b)[adopt()]", id="callback-first"),
        pytest.param("(@id | .//b)[self::b and adopt()]", id="element-first"),
    ],
)
def test_xpath_frame_filter_compaction_keeps_adopted_node(expression: str) -> None:
    source: Final[Element] = Element(
        "section", {"id": "root"}, children=[Element("b", {"id": str(index)}) for index in range(3)]
    )
    target: Final[Element] = Element("main")

    def adopt(context: SimpleNamespace) -> bool:
        target.append(context.context_node)
        return context.context_node.attrs["id"] == "2"

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        expression, extensions={(None, "adopt"): adopt}
    )
    assert isinstance(result, list)
    assert len(result) == 1
    assert isinstance(result[0], Element)
    result[0].attrs["live"] = "yes"
    assert [node.attrs["id"] for node in target.select("b[live=yes]")] == ["2"]


def test_xpath_frame_path_retains_accepted_nodes_after_compaction() -> None:
    source: Final[Element] = Element(
        "section",
        children=[
            Element("div", children=[Element("b", {"id": str(index * 3 + child)}) for child in range(3)])
            for index in range(8)
        ],
    )
    target: Final[Element] = Element("main")

    def adopt(context: SimpleNamespace) -> bool:
        target.append(context.context_node)
        return True

    def keep(context: SimpleNamespace) -> bool:
        return int(context.context_node.attrs["id"]) % 2 == 1

    result: Final[list[turbohtml.Node | str] | float | str] = source.xpath(
        "div/b[adopt()][keep()]", extensions={(None, "adopt"): adopt, (None, "keep"): keep}
    )
    assert isinstance(result, list)
    for node in result:
        assert isinstance(node, Element)
        node.attrs["live"] = "yes"
    assert [node.attrs["id"] for node in target.select("b[live=yes]")] == [str(index) for index in range(1, 24, 2)]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("//i[2]/@id", ["b"], id="literal"),
        pytest.param("//i[1.5]/@id", [], id="fraction"),
        pytest.param("//i[0]/@id", [], id="zero"),
        pytest.param("//i[999999999999999999999]/@id", [], id="large"),
        pytest.param("//i[last()]/@id", ["c"], id="last"),
        pytest.param("//i[2][last()]/@id", ["b"], id="literal-last"),
        pytest.param("//i[last()][2]/@id", [], id="last-literal"),
        pytest.param("//i[@id='c']/preceding-sibling::i[1]/@id", ["b"], id="reverse-first"),
        pytest.param("//i[@id='c']/preceding-sibling::i[last()]/@id", ["a"], id="reverse-last"),
        pytest.param("(//i[@id='c']/preceding-sibling::i)[last()]/@id", ["b"], id="sorted-filter"),
        pytest.param("//missing[last()]/@id", [], id="empty-last"),
        pytest.param("//missing[1]/@id", [], id="empty-literal"),
    ],
)
def test_xpath_positional_predicate(expression: str, expected: list[str]) -> None:
    root: Final[Document] = parse('<main><i id="a"></i><i id="b"></i><i id="c"></i></main>')
    assert root.xpath(expression) == expected


@pytest.mark.parametrize("predicate", ["1", "last()", "0", "1.5"])
@pytest.mark.parametrize("smart", [pytest.param(False, id="plain"), pytest.param(True, id="smart")])
def test_xpath_positional_attribute_snapshot(predicate: str, *, smart: bool) -> None:
    root: Final[Element] = Element("main", {"first": "a", "middle": "b", "last": "c"})
    target: Final[Element] = Element("section")

    def move(_context: SimpleNamespace) -> bool:
        target.append(root)
        root.attrs.clear()
        return True

    result: Final[list[turbohtml.Node | str] | float | str] = root.xpath(
        f"@*[{predicate}][move()]", extensions={(None, "move"): move}, smart_strings=smart
    )
    assert result == {"1": ["a"], "last()": ["c"], "0": [], "1.5": []}[predicate]


@pytest.mark.parametrize(
    ("name", "expected"),
    [pytest.param("custom:last", ["a"], id="extension"), pytest.param("last", ["b"], id="builtin")],
)
def test_xpath_positional_extension_resolution(name: str, expected: list[str]) -> None:
    root: Final[Document] = parse('<main><i id="a"></i><i id="b"></i></main>')

    def last(_context: SimpleNamespace) -> int:
        return 1

    assert root.xpath(f"//i[{name}()]/@id", extensions={(None, name): last}) == expected


def test_xpath_positional_last_arity() -> None:
    with pytest.raises(ValueError, match=r"last\(\) takes 0 arguments, got 1"):
        Element("main").xpath("self::*[last(1)]")


@pytest.mark.skipif(sys.implementation.name != "cpython", reason="CPython allocation-triggered collection")
@pytest.mark.parametrize(
    ("expression", "mixed"),
    [pytest.param("//a | //b", False, id="nodes"), pytest.param("//a/@id | //a/text() | //b", True, id="mixed")],
)
@pytest.mark.parametrize("smart_strings", [pytest.param(False, id="plain"), pytest.param(True, id="smart")])
@pytest.mark.parametrize("offset", [0, 1, 2, 4])
def test_xpath_snapshot_during_collection(offset: int, *, expression: str, smart_strings: bool, mixed: bool) -> None:
    thresholds: Final[tuple[int, int, int]] = gc.get_threshold()
    gc.disable()
    gc.collect()
    document: Final[Document] = parse('<section><a id="old">first</a><b>second</b></section>')
    section: Final[Element] = document.select("section")[0]
    first, second = section.select("*")
    target: Final[Element] = Element("main")
    selector: Final[XPath] = XPath(expression, smart_strings=smart_strings)
    context: Final[tuple[Document]] = (document,)
    changed = False

    def adopt(phase: str, _info: dict[str, int]) -> None:
        nonlocal changed
        if phase == "start" and not changed:
            changed = True
            target.append(section)
            first.attrs["id"] = "changed"

    # Empty lists exhaust the freelist before the result allocation.
    reserve: Final[list[list[None]]] = [[] for _ in range(512)]
    gc.callbacks.append(adopt)
    try:
        gc.set_threshold(gc.get_count()[0] + offset, thresholds[1], thresholds[2])
        gc.enable()
        result: Final[list[turbohtml.Node | str] | float | str] = selector(*context)
        gc.collect()
    finally:
        gc.disable()
        gc.callbacks.remove(adopt)
        gc.set_threshold(*thresholds)
        gc.enable()
        reserve.clear()
    assert isinstance(result, list)
    assert (changed, result, target.select("b"), document.select("b")) == (
        True,
        {False: [first, second], True: ["old", "first", second]}[mixed],
        [second],
        [],
    )
    owners: Final[list[tuple[Element, str] | tuple[Element, None]]] = {
        (True, True): [(first, "id"), (first, None)]
    }.get((smart_strings, mixed), [])
    assert [(item.getparent(), item.attrname) for item in result if isinstance(item, XPathString)] == owners


def _empty_snapshot_compiled(document: turbohtml.Node) -> XPathResult:
    return XPath("//a", smart_strings=True)(document)


def _empty_snapshot_method(document: turbohtml.Node) -> XPathResult:
    return document.xpath("//a", smart_strings=True)


@pytest.mark.parametrize(
    "evaluate",
    [pytest.param(_empty_snapshot_method, id="method"), pytest.param(_empty_snapshot_compiled, id="compiled")],
)
def test_xpath_empty_smart_snapshot(evaluate: Callable[[turbohtml.Node], object]) -> None:
    document: Final[Document] = parse("<section></section>")
    assert evaluate(document) == []


def test_positional_value_read_stops_at_nearest_heading(work_steps: WorkSteps) -> None:
    expression = "//p[preceding-sibling::*[self::h2 or self::h3][1] = 'Notes']"
    section = f"<h2>Notes</h2>{'<p>' * 49}"

    def build(size: int) -> Callable[[], object]:
        return partial(parse(section * size).xpath, expression)

    document = parse(section * 20)
    reference = "//p[preceding-sibling::*[self::h2 or self::h3][1][. = 'Notes']]"
    assert document.xpath(expression) == document.xpath(reference)
    work_steps.assert_linear(build, (30, 120))


def test_positional_range_value_read_stops_at_bound(work_steps: WorkSteps) -> None:
    expression = "//p[preceding-sibling::*[self::h2 or self::h3][position() <= 3] = 'Notes']"
    section = f"<h2>Notes</h2>{'<p>' * 49}"

    def build(size: int) -> Callable[[], object]:
        return partial(parse(section * size).xpath, expression)

    document = parse(section * 20)
    reference = "//p[preceding-sibling::*[self::h2 or self::h3][position() <= 3][. = 'Notes']]"
    assert document.xpath(expression) == document.xpath(reference)
    work_steps.assert_linear(build, (30, 120))


@pytest.mark.parametrize(
    ("predicate", "expected"),
    [
        pytest.param("position() <= 3", ["c", "d", "e"], id="inclusive"),
        pytest.param("3 >= position()", ["c", "d", "e"], id="reversed-inclusive"),
        pytest.param("position() < 2.5", ["d", "e"], id="fractional"),
        pytest.param("2.5 > position()", ["d", "e"], id="reversed-fractional"),
        pytest.param("position() <= 0", [], id="empty"),
        pytest.param("position() <= 3][position() = 2", ["d"], id="trailing-predicate"),
    ],
)
def test_positional_prefix_value_read_keeps_axis_order(predicate: str, expected: list[str]) -> None:
    document = parse_xml("<r><a/><b/><c/><d/><e/><f/></r>")
    assert tags(document.xpath(f"//f/preceding-sibling::*[{predicate}]")) == expected


def test_relative_axis_positional_prefix_reports_nested_name_error() -> None:
    context = parse_xml("<r><a/><b/><c/></r>").select("c")[0]
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        context.xpath("preceding-sibling::*[child::x:a][position() <= 3]")


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("preceding-sibling::*[position() <= 0]", [], id="zero-bound"),
        pytest.param("preceding-sibling::*[3 >= position()]", ["a", "b", "c"], id="reversed-bound"),
        pytest.param("preceding-sibling::*[position() >= 3]", ["a"], id="lower-bound"),
        pytest.param("preceding-sibling::*[3 <= position()]", ["a"], id="reversed-lower-bound"),
        pytest.param("preceding-sibling::*[3 > position()]", ["b", "c"], id="reversed-strict-bound"),
        pytest.param("preceding-sibling::*[position() <= last()]", ["a", "b", "c"], id="computed-bound"),
        pytest.param("preceding-sibling::*[position() <= 4503599627370498]", ["a", "b", "c"], id="large-bound"),
        pytest.param(f"preceding-sibling::*[position() < {'9' * 400}]", ["a", "b", "c"], id="infinite-bound"),
        pytest.param("preceding-sibling::*[position() < 3][@k]", ["c"], id="trailing-predicate"),
        pytest.param("ancestor-or-self::*[position() <= 2]", ["r", "d"], id="ancestor-or-self"),
    ],
)
def test_relative_axis_positional_prefix(expression: str, expected: list[str]) -> None:
    context = parse_xml('<r><a k="1"/><b/><c k="1"/><d/></r>').select("d")[0]
    assert tags(context.xpath(expression)) == expected


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        pytest.param("preceding-sibling::x:a[position() <= 3]", "undefined namespace prefix", id="step-name"),
        pytest.param("preceding-sibling::*[$missing][position() <= 3]", "unbound", id="leading-predicate"),
        pytest.param("preceding-sibling::*[position() <= 3][$missing]", "unbound", id="trailing-predicate"),
    ],
)
def test_relative_axis_positional_prefix_reports_errors(expression: str, message: str) -> None:
    context = parse_xml("<r><a/><b/><c/></r>").select("c")[0]
    with pytest.raises(ValueError, match=message):
        context.xpath(expression)


def test_ancestor_positional_prefix_keeps_axis_order() -> None:
    context = parse_xml("<r><a><b><c/></b></a></r>").select("c")[0]
    assert tags(context.xpath("ancestor::*[position() <= 2]")) == ["a", "b"]
    assert tags(context.xpath("ancestor-or-self::*[position() <= 2]")) == ["b", "c"]


def test_following_sibling_positional_prefix_keeps_axis_order() -> None:
    context = parse_xml("<r><a/><b/><c/><d/></r>").select("a")[0]
    assert tags(context.xpath("following-sibling::*[position() <= 2]")) == ["b", "c"]


def test_nested_existence_path_shares_sibling_walks(work_steps: WorkSteps) -> None:
    expression = "//div[.//h2/following-sibling::table]"

    def build(size: int) -> Callable[[], object]:
        return partial(parse(f"{'<div>' * size}{'<h2></h2>' * (size * 10)}").xpath, expression)

    assert build(100)() == []
    work_steps.assert_linear(build, (100, 400))


def test_self_step_from_attribute_keeps_attribute_context() -> None:
    document = parse_xml('<r a="x"><child/></r>')
    assert document.xpath("//@a[.//child]") == []


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("boolean($nodes/ancestor::main)", True, id="ancestor"),
        pytest.param("boolean($nodes/following::i)", True, id="following"),
        pytest.param("boolean($nodes/preceding::i)", True, id="preceding"),
        pytest.param("boolean($nodes/ancestor::missing)", False, id="ancestor-missing"),
        pytest.param("boolean($nodes/following::missing)", False, id="following-missing"),
        pytest.param("boolean($nodes/preceding::missing)", False, id="preceding-missing"),
    ],
)
def test_xpath_multi_context_axis_existence(expression: str, *, expected: bool) -> None:
    root = parse_xml("<main><i/><i/><i/></main>")
    assert root.xpath(expression, nodes=root.select("i")) is expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("boolean(//i[1]/@id/descendant-or-self::node())", True, id="attribute-self"),
        pytest.param("boolean(//i[1]/@id/descendant-or-self::*)", False, id="attribute-no-descendants"),
        pytest.param("boolean(//i[1]/@id/ancestor-or-self::node())", True, id="attribute-self-ancestor"),
        pytest.param("boolean(//i[1]/@id/ancestor-or-self::*)", True, id="attribute-owner-ancestor"),
        pytest.param("boolean(//i[1]/@id/ancestor::*)", True, id="attribute-ancestor"),
        pytest.param("boolean(//i[1]/descendant-or-self::*)", True, id="element-self"),
        pytest.param("boolean(//i[3]/preceding-sibling::i)", True, id="preceding-sibling"),
        pytest.param("boolean(//i[3]/preceding-sibling::missing)", False, id="preceding-sibling-missing"),
    ],
)
def test_xpath_first_step_existence(expression: str, *, expected: bool) -> None:
    root: Final[Document] = parse('<main><i id="a"></i><i id="b"></i><i id="c"></i></main>')
    assert root.xpath(expression) is expected


@pytest.mark.parametrize(
    ("axis", "expected"),
    [
        pytest.param("ancestor::a", True, id="ancestor"),
        pytest.param("ancestor-or-self::node()", True, id="ancestor-or-self"),
        pytest.param("descendant-or-self::node()", True, id="descendant-or-self"),
        pytest.param("following::c", True, id="following-child"),
        pytest.param("preceding::b", True, id="preceding"),
        pytest.param("child::node()", False, id="child"),
        pytest.param("following-sibling::node()", False, id="following-sibling"),
    ],
)
def test_attribute_owned_axis_in_boolean_path(axis: str, *, expected: bool) -> None:
    document = parse_xml('<r><b/><a x="x"><c/></a><b/></r>')
    assert document.xpath(f"boolean(/r/a/@x/{axis})") is expected


@pytest.mark.parametrize(
    ("rest", "expected"),
    [
        pytest.param("following::c", 1, id="following"),
        pytest.param("ancestor::a", 1, id="ancestor"),
        pytest.param("following-sibling::b", 0, id="following-sibling"),
        pytest.param("preceding-sibling::b", 0, id="preceding-sibling"),
    ],
)
def test_attribute_context_path_rest_keeps_attribute_axes(rest: str, expected: int) -> None:
    document = parse_xml('<r><b/><a x="x"><c/></a><b/></r>')
    assert document.xpath(f"count(//@x[descendant-or-self::node()/{rest}])") == expected


@pytest.mark.parametrize("axis", ["following", "preceding", "following-sibling", "preceding-sibling"])
def test_multi_context_existence_shares_unmatched_axes(axis: str, work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], object]:
        document = parse_xml(f"<r>{'<i/>' * size}</r>")
        return partial(document.xpath, f"boolean($nodes/{axis}::table)", nodes=document.select("i"))

    assert build(200)() is False
    work_steps.assert_linear(build, (200, 800))


def test_multi_context_existence_stops_after_first_match(work_steps: WorkSteps) -> None:
    document = parse_xml(f"<r><i/><table/>{'<i/>' * 800}</r>")
    nodes = document.select("i")
    linked = partial(document.xpath, "boolean($nodes/following-sibling::table)", nodes=nodes)
    document_wide = partial(document.xpath, "boolean($nodes/following::table)", nodes=nodes)
    assert linked() is True
    assert document_wide() is True
    work_steps.assert_within(linked, document_wide, factor=1.5)


def test_relative_axis_path_with_multiple_remainder_steps() -> None:
    context = parse_xml("<r><a/><b/><c/></r>").select("c")[0]
    assert context.xpath("boolean(preceding-sibling::a/following-sibling::b/ancestor::r)") is True


@pytest.mark.parametrize("expression", ["boolean(/r/a | /r/b)", "boolean(/r/missing | /r/b)"])
def test_union_boolean_checks_operands(expression: str) -> None:
    assert parse_xml("<r><a/><b/></r>").xpath(expression) is True


def test_relative_axis_remainder_reports_undefined_prefix() -> None:
    context = parse_xml("<r><a/><b/><c/></r>").select("c")[0]
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        context.xpath("boolean(preceding-sibling::a/following-sibling::x:b)")


def test_relative_axis_remainder_propagates_predicate_error() -> None:
    context = parse_xml("<r><a/><b/><c/></r>").select("c")[0]
    with pytest.raises(ValueError, match="unbound"):
        context.xpath("boolean(preceding-sibling::a/following-sibling::b[$missing])")


def test_relative_axis_remainder_has_depth_limit() -> None:
    context = parse_xml("<r><a/><b/></r>").select("b")[0]
    expression = "/".join(["ancestor-or-self::node()"] * 70)
    with pytest.raises(XPathDepthError, match="nested too deeply"):
        context.xpath(f"boolean({expression})")


def test_union_boolean_rejects_scalar_operand() -> None:
    with pytest.raises(TypeError, match="union of non-node-sets"):
        parse_xml("<r><a/></r>").xpath("boolean(1 | /r/a)")


@pytest.mark.parametrize("axis", ["preceding", "following", "preceding-sibling", "following-sibling"])
def test_relative_axis_path_rest_axis(axis: str) -> None:
    context = parse_xml("<r><a/><b/><c/><d/></r>").select("d")[0]
    assert context.xpath(f"boolean(preceding-sibling::c/{axis}::*)") is True


def test_nested_parent_predicates_reuse_verdicts() -> None:
    expression = f"//p{'[../p' * 8}[@x]{']' * 8}"
    assert parse("<p>" * 20).xpath(expression) == []


def test_nested_parent_predicates_keep_verdicts_past_table_growth() -> None:
    expression = f"//p{'[../p' * 4}[@x]{']' * 4}"
    assert parse("<p>" * 200).xpath(expression) == []


def test_nested_parent_predicates_reuse_document_string_verdicts() -> None:
    document = parse("<p>" * 1200 + "x" * 100_000)
    assert document.xpath("//p[../p[../p[string-length(/) = 1]]]") == []


def test_attribute_predicate_verdicts_keep_distinct_ordinals() -> None:
    root = Element("r", {f"p{index}": "target" if index == 1024 else "other" for index in range(1025)})
    assert root.xpath("@*[ancestor-or-self::node()[. = 'target']]") == ["target"]


def test_predicate_verdicts_keep_distinct_expressions() -> None:
    root = parse_xml('<r><a x="yes"/></r>')
    assert root.xpath(f"//r[//a[@x][@z{' or false()' * 510}]]") == []


def test_nested_predicates_under_python_extensions_skip_verdicts() -> None:
    # a registered Python function can run between two tests of one node, so the evaluation keeps no verdicts
    document = parse_xml("<r><a k='1'/><a/></r>")
    extensions: XPathExtensions = {(None, "f"): lambda _context: True}
    assert len(node_list(document.xpath("//a[../a[@k]]", extensions=extensions))) == 2


def test_nested_predicates_beside_a_python_call_skip_verdicts() -> None:
    # a Python call can move nodes mid-evaluation, so a kept verdict could describe a node that has since moved
    document = parse("<p>a</p><p x>b</p>")
    assert [element.text for element in element_list(document.xpath("//p[../p[@x] and re:test(., 'a')]"))] == ["a"]


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("//div[a[@x]]", id="nested-child"),
        pytest.param("//div[@x]", id="top-level"),
    ],
)
def test_predicates_that_meet_each_node_once_keep_no_verdicts(expression: str, peak_bytes: PeakBytes) -> None:
    script: Final[str] = (
        "import sys, tracemalloc\nfrom turbohtml import parse\n"
        "document = parse(('<div>' + '<a></a>' * 10 + '</div>') * 4000)\n"
        "tracemalloc.start()\ndocument.xpath(sys.argv[1])\nprint(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, (expression,)) < 64 * 4000


def test_nested_positional_predicates_answer_in_linear_steps(work_steps: WorkSteps) -> None:
    expression = f"//p{'[../p' * 8}[position()=0]{']' * 8}"
    assert parse("<p>" * 20).xpath(expression) == []
    work_steps.assert_linear(lambda size: partial(parse("<p>" * size).xpath, expression), (500, 2000))


@pytest.mark.parametrize(
    "expression",
    [
        "//p[f()][../p[../p[count(/html/body/text()) = position()]]]",
        "//p[f()][../p[../p[count(../text()) = position()]]]",
    ],
)
def test_nodes_a_step_tests_count_toward_operation_limit(expression: str) -> None:
    # once the extension has run, which could edit the tree, the evaluation keeps no step answers, so each of the
    # million contexts tests the thousand children of <body> and selects none of them
    with pytest.raises(ValueError, match="evaluation exceeded the operation limit"):
        parse("<p>" * 1000).xpath(expression, extensions={(None, "f"): lambda _context: True})


def test_descendant_walks_from_distinct_nodes_count_toward_operation_limit() -> None:
    # every <div> walks the chain below its child, a billion node tests from 45,000 distinct starting nodes
    document = parse_xml(f"<r>{'<div>' * 45_000}{'</div>' * 45_000}</r>")
    with pytest.raises(ValueError, match="evaluation exceeded the operation limit"):
        document.xpath("//div[count(div/descendant::span) = 0]")


def test_sibling_prefix_walks_count_toward_operation_limit() -> None:
    # each of the 45,000 <p> walks every sibling before it, a billion steps where the limit allows 800 million
    document = parse_xml(f"<r>{'<p/>' * 45_000}</r>")
    with pytest.raises(ValueError, match="evaluation exceeded the operation limit"):
        document.xpath("//p[string(preceding-sibling::p[position() <= 100000][last()]) = 'x']")


_NESTED_POSITION_TESTS: Final[tuple[str, ...]] = (
    "//p[../p[../p[count(/html/body/text()) = position()]]]",
    "//p[../p[../p[count(../text()) = position()]]]",
    "//p[../p[count(/html/body/text()) = position()]]",
    "//p[../p[count(../text()) = position()]]",
)


@pytest.mark.parametrize("expression", _NESTED_POSITION_TESTS)
def test_nested_position_tests_answer_on_large_documents(expression: str) -> None:
    assert parse("<p>" * 20_000).xpath(expression) == []


@pytest.mark.parametrize("expression", _NESTED_POSITION_TESTS)
def test_nested_position_tests_take_linear_steps(expression: str, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda size: partial(parse("<p>" * size).xpath, expression), (1000, 4000))


@pytest.mark.parametrize("depth", [2, 3, 4])
@pytest.mark.parametrize(
    ("count", "counted"),
    [
        pytest.param("count(/r/s[2]/text())", lambda groups, _index: groups[1], id="absolute"),
        pytest.param("count(../text())", lambda groups, index: groups[index], id="parent"),
    ],
)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_nested_position_tests_match_brute_force(
    depth: int, count: str, counted: Callable[[Sequence[Element], int], Element], seed: int
) -> None:
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a seeded document, not a secret
    markup = ["".join(rng.choice(["<p/>", "<q/>", "t<q/>"]) for _ in range(rng.randrange(12))) for _ in range(6)]
    document = parse_xml(f"<r>{''.join(f'<s>{group}</s>' for group in markup)}</r>")
    groups = document.select("s")
    # each level asks whether a <p> beside the context passes the level below, and those share the context's parent,
    # so every level holds where the innermost does: where the parent has a <p> at the position the count names
    expected = [
        paragraph
        for index, group in enumerate(groups)
        for paragraph in _paragraphs(group)
        if 1 <= sum(isinstance(child, Text) for child in counted(groups, index).children) <= len(_paragraphs(group))
    ]
    expression = f"//p{'[../p' * (depth - 1)}[{count} = position()]{']' * (depth - 1)}"
    assert element_list(document.xpath(expression)) == expected


def _paragraphs(group: Element) -> list[Element]:
    return [child for child in group.children if isinstance(child, Element) and child.tag == "p"]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("//p[count(//q) = 2]", ["1", "2", "3"], id="true"),
        pytest.param("//p[count(//q) = 3]", [], id="false"),
        pytest.param("//p[//q]", ["1", "2", "3"], id="node-set"),
        pytest.param("//p[//z]", [], id="empty-node-set"),
        pytest.param("//p[count(//q)]", ["2"], id="number"),
        pytest.param("//p[count(//q) = position()]", ["2"], id="position-right"),
        pytest.param("//p[position() = count(//q) + 1]", ["3"], id="position-left"),
        pytest.param("//p[position() = string(//q[1]/@n)]", ["3"], id="string"),
        pytest.param("//p[position() = //q/@n]", ["1", "3"], id="node-set-operand"),
        pytest.param("//p[sum(//q/@n) = 4][2]", ["2"], id="before-position"),
        pytest.param("//p[last() = count(//q) + 1]", ["1", "2", "3"], id="last"),
        pytest.param("//p[../p[count(/r/q) = position()]]", ["1", "2", "3"], id="nested"),
    ],
)
def test_predicate_reading_no_context_runs_once(expression: str, expected: list[str]) -> None:
    document = parse_xml('<r><q n="3"/><p i="1"/><p i="2"/><q n="1"/><p i="3"/></r>')
    assert [element.attrs["i"] for element in element_list(document.xpath(expression))] == expected


def test_hoisted_expression_reads_each_tree_root() -> None:
    # count(//q) reads no context but the root, which differs between the document's <p> and the detached one's
    document = parse_xml("<r><q/><q/><p/><s><q/><p/></s></r>")
    detached = document.select("s")[0]
    detached.extract()
    assert element_list(document.xpath("($v | //p)[count(//q) = 1]", v=detached.select("p"))) == detached.select("p")
    assert element_list(document.xpath("(//p | $v)[count(//q) = 2]", v=detached.select("p"))) == document.select("p")


def test_step_with_an_extension_predicate_runs_from_each_node() -> None:
    document = parse_xml("<r><a/><b/><a/><b/></r>")
    assert len(node_list(document.xpath("//b[../a[f()]]", extensions={(None, "f"): lambda _context: True}))) == 2


def test_kept_step_answers_stay_within_their_allowance(peak_bytes: PeakBytes) -> None:
    # what ..//c selects from each of the 4,000 nested <a> adds up to 8 million nodes, past what the tables may hold
    script: Final[str] = (
        "import tracemalloc\nfrom turbohtml import parse_xml\n"
        "document = parse_xml('<r>' + '<a><c/>' * 4000 + '</a>' * 4000 + '</r>')\n"
        "tracemalloc.start()\nassert document.xpath('count(//c[count(..//c) > 0])') == 4000\n"
        "print(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, ()) < 80 << 20


@pytest.mark.parametrize("copies", [10, 40, 200])
@pytest.mark.parametrize(
    ("markup", "operand", "limit"),
    [
        # each string(/) is 4 million characters, 16 MB, and the string-value the evaluation keeps adds 16 MB more
        pytest.param("'<r><t>' + 'x' * 4_000_000 + '</t><p/><p/><p/></r>'", ". = string(/)", 120 << 20, id="string"),
        pytest.param("'<r>' + \"<q a='1'/>\" * 50_000 + '<p/><p/><p/></r>'", ". = //q/@a", 80 << 20, id="node-set"),
    ],
)
def test_hoisted_values_stay_within_their_allowance(
    markup: str, operand: str, limit: int, copies: int, peak_bytes: PeakBytes
) -> None:
    # every copy of the operand is hoisted and keeps its own value, which the 64 MiB allowance holds until it is full
    script: Final[str] = (
        "import sys, tracemalloc\nfrom turbohtml import parse_xml\n"
        f"document = parse_xml({markup})\n"
        "tracemalloc.start()\nassert document.xpath(sys.argv[1]) == []\n"
        "print(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, (f"//p[{' or '.join([operand] * copies)}]",)) < limit


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("//b[../a[last()]/following-sibling::b[1]]", id="sibling"),
        pytest.param("//b[../@*[. = 'x']]", id="attribute"),
        pytest.param("//b[../a/@k[../@*[3] = 'y']]", id="attribute-origin"),
        pytest.param("//b[../a[count(../b) = position()]]", id="positional"),
        pytest.param("//b[../self::r]", id="self"),
        pytest.param("//b[../namespace::*]", id="namespace"),
        pytest.param("//b[(../@k)[1]/parent::r[1]]", id="attribute-parent"),
        pytest.param("//b[../a[id(position() + 1)/@m = 'y']]", id="kept-per-position"),
        pytest.param("//b[../a[id(last() - 1)/@m = 'y']]", id="kept-per-size"),
    ],
)
def test_kept_step_answers_match_the_plain_walk(expression: str) -> None:
    # an extension that has run keeps the evaluation from keeping step answers or values, which gives the plain walk
    document = parse_xml('<r k="x"><a id="1" k="1"/><b/><a id="2" k="2" m="y"/><b/><a id="3" k="3"/><b/></r>')
    plain = document.xpath(f"//b[f()][{expression[4:-1]}]", extensions={(None, "f"): lambda _context: True})
    assert node_list(document.xpath(expression)) == node_list(plain)


_CONTEXT_VALUE_LEVELS: Final[MappingProxyType[str, str]] = MappingProxyType({
    "position": "count(following-sibling::p[{}]) > position()",
    "last": "last() > count(following-sibling::p[{}])",
    "sum": "sum(following-sibling::p[{}]/@n) > position()",
    "string": "string(count(following-sibling::p[{}])) != string(position())",
})


@pytest.mark.parametrize("depth", [2, 3, 4, 5])
@pytest.mark.parametrize("level", list(_CONTEXT_VALUE_LEVELS))
def test_nested_context_values_take_quadratic_steps(level: str, depth: int, work_steps: WorkSteps) -> None:
    # the outer //p meets each following sibling, so n^2 is the floor; each deeper level keeps its value per sibling,
    # position and size, which keeps the exponent from growing with the depth
    expression: Final[str] = _context_value_family(level, depth)
    work_steps.assert_linear(
        lambda size: partial(parse("<p n='1'>" * size).xpath, expression), (100, 400), exponent=2.25
    )


def _context_value_family(level: str, depth: int) -> str:
    inner = reduce(
        lambda nested, _: _CONTEXT_VALUE_LEVELS[level].format(nested), range(depth - 1), "last() > position()"
    )
    return f"count(//p[{inner}])"


def test_nested_context_values_answer_on_large_documents() -> None:
    # count() counts the siblings after a member of the set last() counts, fewer than last(), so every level holds
    assert parse("<p n='1'>" * 1000).xpath(_context_value_family("last", 5)) == 1000


def test_kept_context_values_stay_within_their_allowance(peak_bytes: PeakBytes) -> None:
    # each of the 4,000 <p> keeps the <p> before it, 8 million nodes in all, past what the tables may hold
    script: Final[str] = (
        "import tracemalloc\nfrom turbohtml import parse_xml\n"
        "document = parse_xml('<r>' + '<p/>' * 4000 + '</r>')\n"
        "tracemalloc.start()\nassert document.xpath('count(//r[//p[preceding-sibling::p = position()]])') == 0\n"
        "print(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, ()) < 80 << 20


@pytest.mark.parametrize(
    ("markup", "path", "limit"),
    [
        # every <b> reads the same 100,000 characters of string(..), which the tables hold once
        pytest.param("'<r>' + 'x' * 100_000 + '<b/>' * 300 + '</r>'", "..", 8 << 20, id="shared"),
        # the 300 <b> hold 120 MB of distinct string(.) text, of which the tables keep what the allowance has room for
        pytest.param(
            "'<r>' + ''.join(f'<b>{n}' + 'x' * 100_000 + '</b>' for n in range(300)) + '</r>'",
            ".",
            200 << 20,
            id="allowance",
        ),
        # past XP_STRING_KEPT_CHARS a string-value is built again rather than kept
        pytest.param("'<r>' + 'x' * 4_200_000 + '<b/>' * 6 + '</r>'", "..", 100 << 20, id="long-string"),
    ],
)
def test_kept_context_strings_stay_within_their_allowance(
    markup: str, path: str, limit: int, peak_bytes: PeakBytes
) -> None:
    script: Final[str] = (
        "import tracemalloc\nfrom turbohtml import parse_xml\n"
        f"document = parse_xml({markup})\n"
        "tracemalloc.start()\n"
        f"assert document.xpath(\"count(//b[../b[substring(string({path}), position()) = 'q']])\") == 0\n"
        "print(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, ()) < limit


def test_kept_empty_context_strings_answer() -> None:
    document = parse_xml("<r><b/><b/></r>")
    assert document.xpath("count(//b[../b[substring(string(..), position()) = '']])") == 2


@pytest.mark.parametrize("seed", range(8))
def test_kept_context_values_match_the_plain_evaluation(seed: int) -> None:
    # an extension that has run keeps the evaluation from keeping any value, which gives the plain evaluation to compare
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a seeded query, not a secret
    document = _random_document(seed, 30)
    for predicate in [_random_predicate(rng, 2) for _ in range(30)]:
        plain = document.xpath(f"//*[f()][{predicate}]", extensions={(None, "f"): lambda _context: True})
        assert node_list(document.xpath(f"//*[{predicate}]")) == node_list(plain), predicate


def _random_predicate(rng: random.Random, depth: int) -> str:
    # paths on axes that meet one node from several contexts, with predicates that read position() and last()
    inner = f"[{_random_predicate(rng, depth - 1)}]" if depth > 0 else ""
    axis = rng.choice([
        "following-sibling",
        "preceding-sibling",
        "parent",
        "ancestor",
        "following",
        "preceding",
        "child",
        "descendant",
    ])
    path = f"{axis}::*{inner}"
    number = rng.choice(["position()", "last()", "last() - position()", "position() + 1", "count(../*)", "2"])
    comparison = rng.choice(["=", "!=", ">", ">="])
    return rng.choice([
        f"count({path}) {comparison} {number}",
        f"sum({path}/@i) {comparison} {number}",
        f"string-length(string({path}/@i)) {comparison} {number}",
        f"{path}/@i {comparison} {number}",
        f"({path})[{number}]",
        path,
    ])


@pytest.mark.parametrize(
    "expression",
    [
        "//p[string(..) = 'x']",
        "//p[normalize-space(..) = 'x']",
        "//p[number(..) = 1]",
        "//p[contains(.., 'x')]",
        "//p[string-length(..) = 1]",
        "//p[sum(..) = 1]",
        "//p[id(..)]",
        "//p[matches(.., 'x')]",
    ],
)
def test_string_value_every_member_reads_is_built_once(expression: str, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda size: partial(parse("<p>" * size).xpath, expression), (500, 2000))


def test_document_string_value_read_per_context_answers() -> None:
    assert parse("<p>" * 800).xpath("//p[../p[string-length(/) = position()]]") == []


def test_reading_every_nested_string_value_twice_stays_within_operation_limit() -> None:
    # the two reads of each <a> walk 122 million nodes, more operations than the limit allows
    level = f"{'<b/>' * 60}<a>"
    document = parse_xml(f"<a>{level * 2000}{'</a>' * 2001}")
    assert document.xpath("count(//a[contains(., 'x') or starts-with(., 'y')])") == 0


def test_string_values_built_after_python_ran_count_toward_operation_limit() -> None:
    expression = "ext() and count(//p[../p[string-length(/html/body) = position()]]) >= 0"
    with pytest.raises(ValueError, match="evaluation exceeded the operation limit"):
        parse("<p>" * 1000).xpath(expression, extensions={(None, "ext"): lambda _context: True})


_NUMBERED_GROUPS: Final[str] = "<a>1<a>2</a><b><a>3</a></b></a>" * 8


@pytest.mark.parametrize(
    ("source", "expression", "expected"),
    [
        pytest.param(
            f"<r>{'<a>1' * 700}{'</a>' * 700}</r>", "count(//*[t()][sum(descendant::a) > 1])", 699, id="descendant"
        ),
        pytest.param(
            f"<r>{f'{_NUMBERED_GROUPS}<p>' * 250}{'</p>' * 250}</r>",
            "count(//*[t()][sum(following::a) > 1])",
            7997,
            id="following",
        ),
    ],
)
def test_string_values_rebuilt_after_python_ran_answer(source: str, expression: str, expected: float) -> None:
    # once t() has run every member's string-value is built again, a walk of a few nanoseconds per node
    document = parse_xml(source)
    assert document.xpath(expression, extensions={(None, "t"): lambda _context: True}) == expected


_FOLLOWING_UNDER_EACH: Final[str] = "count(//*[t()][count(.//following::a) > 1])"


def test_sorts_keep_ranks_across_extension_calls(work_steps: WorkSteps) -> None:
    # every context sorts what follows its subtree, which needs the ranks of a deep tree that t() leaves standing
    document = parse_xml(f"<r>{f'{_NUMBERED_GROUPS}<p>' * 60}{'</p>' * 60}</r>")
    extensions: Final[XPathExtensions] = {(None, "t"): lambda _context: True}
    called = partial(document.xpath, _FOLLOWING_UNDER_EACH, extensions=extensions)
    work_steps.assert_within(called, partial(document.xpath, "count(//*[count(.//following::a) > 1])"), factor=3)
    assert called() == 1977


_FREES_A_TREE: Final[XPathExtensions] = {(None, "t"): lambda _context: parse_xml("<x/>").root is not None}


def test_sorts_after_a_tree_was_freed_rank_again() -> None:
    # parse_xml's tree goes as t() returns, so ranks keyed on node addresses could name its nodes
    document = parse_xml(f"<r>{f'{_NUMBERED_GROUPS}<p>' * 3}{'</p>' * 3}</r>")
    assert document.xpath(_FOLLOWING_UNDER_EACH, extensions=_FREES_A_TREE) == 96


@pytest.mark.skipif(sys.implementation.name != "cpython", reason="CPython frees the tree as t() returns")
def test_sorts_ranking_again_after_every_extension_call_count_toward_operation_limit() -> None:
    document = parse_xml(f"<r>{f'{_NUMBERED_GROUPS}<p>' * 400}{'</p>' * 400}</r>")
    with pytest.raises(ValueError, match="evaluation exceeded the operation limit"):
        document.xpath(_FOLLOWING_UNDER_EACH, extensions=_FREES_A_TREE)


def test_python_extension_calls_count_toward_operation_limit() -> None:
    # each of the 2,000 <p> calls f() once per <p> again, 4 million calls into Python that the walks alone price low
    document = parse_xml(f"<r>{'<p/>' * 2000}</r>")
    extensions: Final[XPathExtensions] = {(None, "f"): lambda _context: True}
    with pytest.raises(ValueError, match="evaluation exceeded the operation limit"):
        document.xpath("count(//p[count(//p[f()]) > 0])", extensions=extensions)
    assert parse_xml(f"<r>{'<p/>' * 200}</r>").xpath("count(//p[count(//p[f()]) > 0])", extensions=extensions) == 200


def test_string_value_follows_an_edit_made_mid_evaluation() -> None:
    document = parse_xml(f"<r><d>{'<i/>' * 70}</d></r>")
    target = document.select_one("d")
    assert target is not None

    def grow(_context: SimpleNamespace) -> bool:
        target.append(Text("x"))
        return True

    expression = "concat(string(/r/d), string(/r/d), grow(), string(/r/d))"
    assert document.xpath(expression, extensions={(None, "grow"): grow}) == "truex"


def test_xpath_regex_on_detached_text_with_nested_predicates() -> None:
    article = parse("<article>Sale<section><table><tr><th>Price</table></section></article>").select_one("article")
    assert article is not None
    text = article.children[0]
    text.extract()
    query = "matches(., '^Sale') and $article//section[.//table[.//tr[th[. = 'Price']]]]"
    assert text.xpath(query, article=article) is True


def test_xpath_extension_on_detached_text_gets_no_parent() -> None:
    # a Python call pins each context node and the parent of a text node, which a detached text does not have
    text = Text("Sale")
    assert text.xpath("f() and . = 'Sale'", extensions={(None, "f"): lambda _context: True}) is True


def test_xpath_ancestor_callbacks_share_pins(work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], XPathResult]:
        document = parse_xml(f'<chapter lang="en">{"<a>x" * size}{"<b/>" * size}{"</a>" * size}</chapter>')
        return partial(document.xpath, "//node()/ancestor::chapter[1][@lang = 'en' or matches(@lang, '^en-')]")

    assert len(node_list(build(2)())) == 1
    work_steps.assert_linear(build, (100, 400))


def test_multistep_existence_path_shares_sibling_walks(work_steps: WorkSteps) -> None:
    expression = css_to_xpath("p:has(~ p ~ h2)")

    def build(size: int) -> Callable[[], object]:
        return partial(parse(f"<section>{'<p>' * size}<h2></h2></section>").xpath, expression)

    assert len(cast("list[Element]", build(100)())) == 99
    work_steps.assert_linear(build, (500, 2000))


def test_relative_axis_path_rest_missing_match() -> None:
    context = parse_xml("<r><a/><b/><c/></r>").select("c")[0]
    assert context.xpath("boolean(preceding-sibling::a/following-sibling::missing)") is False
