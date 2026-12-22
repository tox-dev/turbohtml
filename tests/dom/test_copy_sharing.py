from __future__ import annotations

import copy
from functools import partial
from time import process_time
from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import Document, Element, Range, parse, parse_xml
from turbohtml.clean import Policy, sanitize, sanitize_node, sanitize_report
from turbohtml.migration.bleach import clean as bleach_clean
from turbohtml.transform import Transform

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from work_steps import WorkSteps

    from turbohtml import DocumentFragment, Node

# every <p> reconstructs the unclosed <a>, so each reconstruction shares the one long value of its start tag
_MARKUP: Final[str] = f'<p><a data-x="{"A" * 10_000}" title="t">{"<p>x" * 1000}'
_BOUND: Final[int] = 4_000_000
_SHEET: Final[str] = (
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    '<xsl:template match="/"><xsl:value-of select="count(//a)"/></xsl:template></xsl:stylesheet>'
)


def test_sanitize_report_bounds_reopened_attribute_records() -> None:
    attributes = " ".join(f'data-{index}="x"' for index in range(18))
    output, removed = sanitize_report(f"<p>{f'<b {attributes}>' * 16}{'<p>1' * 2_000}")
    closed = sanitize_report(f"<p>{f'<b {attributes}></b>' * 16}{'<p>1' * 2_000}")[1]
    assert output.count("1") == 2_000
    assert len(removed) == len(closed)


def test_sanitize_report_records_shared_removal_once_and_edited_copy() -> None:
    document = parse(f'<p><b data-x="x">{"<p>x" * 10}')
    removed = sanitize_report(document, Policy.relaxed())[1]
    assert [(record.tag, record.attribute) for record in removed if record.attribute] == [("b", "data-x")]
    document.find_all("b")[5].attrs["data-x"] = "edited"
    removed = sanitize_report(document, Policy.relaxed())[1]
    assert [(record.tag, record.attribute) for record in removed if record.attribute] == [
        ("b", "data-x"),
        ("b", "data-x"),
    ]


def test_sanitizing_reopened_attributes_stays_linear(work_steps: WorkSteps) -> None:
    attributes = " ".join(f'data-{index}="x"' for index in range(18))
    work_steps.assert_linear(
        lambda count: partial(sanitize_report, f"<p>{f'<b {attributes}>' * 16}{'<p>1' * count}"), (500, 2_000)
    )


@pytest.mark.parametrize("cleaner", [sanitize, bleach_clean])
def test_sanitizing_long_shared_href_bounds_cpu(cleaner: Callable[[str], str]) -> None:
    prefix = (
        f"<select>{'<selectedcontent></selectedcontent>' * 16}<option><p>"
        f'<a href="http://example.com/?q={"A" * 48_000}&page=2">'
    )
    started = process_time()
    control = cleaner(f'{prefix}</a><a href="/">{"<p>x" * 1_000}')
    control_cpu = process_time() - started
    started = process_time()
    attack = cleaner(f"{prefix}{'<p>x' * 1_000}")
    attack_cpu = process_time() - started
    assert attack.count(">x<") == control.count(">x<") == 4_000
    assert "http://example.com" in attack
    assert attack_cpu <= control_cpu * 10 + 0.2


def test_sanitize_node_drops_over_budget_reopened_attributes() -> None:
    page = parse(f'<p><a href="https://example.org/{"A" * 48_000}">{"<p>x" * 100}')
    assert len(page.find_all("a")) == 101
    sanitized = sanitize_node(page)
    assert 0 < sum("href" in anchor.attrs for anchor in sanitized.find_all("a")) < 101
    assert sum("href" in anchor.attrs for anchor in page.find_all("a")) == 22


@pytest.mark.parametrize(
    "policy",
    [
        pytest.param(Policy(), id="default"),
        pytest.param(Policy.relaxed(), id="relaxed"),
        pytest.param(Policy(add_link_rel=frozenset({"noopener"})), id="link-rel"),
    ],
)
def test_sanitizer_keeps_long_reopened_links_over_text(policy: Policy) -> None:
    text = "Lorem ipsum dolor sit amet, consectetur adipiscing elit. " * 5
    source = f'<p><a href="https://example.com/{"a" * 240}">{f"<p>{text}" * 20}'
    assert sanitize(source, policy).count("href=") == 21
    assert len(sanitize_node(parse(source), policy).select("a[href]")) == 21


def test_sanitizer_keeps_attributes_the_serializer_can_write() -> None:
    source = f'<p><b class="c" title="hello">{"<p>x" * 3_000}'
    policy = Policy(attributes={"b": frozenset({"class", "title"})})
    assert sanitize(source, policy).count('title="hello"') == 2_138


def test_sanitizer_callback_keeps_short_reopened_attributes() -> None:
    source = f'<p><b class="c" title="hello">{"<p>x" * 3_000}'
    policy = Policy(
        tags=frozenset({"b"}),
        attributes={"b": frozenset({"class", "title"})},
        attribute_filter=lambda _tag, _name, value: value,
    )
    assert sanitize(source, policy).count('title="hello"') == 2_138


def test_sanitizer_bounds_callbacks_on_long_reopened_attributes() -> None:
    seen: list[str] = []

    def check(_tag: str, _name: str, value: str) -> str:
        seen.append(value)
        return value

    source = f'<p><a href="https://example.org/{"A" * 48_000}">{"<p>x" * 1_000}'
    sanitize(source, Policy(tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, attribute_filter=check))
    assert 0 < len(seen) < 32


@pytest.mark.parametrize(("length", "count"), [(16_000, 1_000), (48_000, 3_000)])
def test_sanitizer_callback_keeps_serializer_admitted_long_values(length: int, count: int) -> None:
    source = f'<p><a href="https://example.org/{"A" * length}">{"<p>x" * count}'
    policy = Policy(
        tags=frozenset({"a"}),
        attributes={"a": frozenset({"href"})},
        attribute_filter=lambda _tag, _name, value: value,
    )
    assert sanitize(source, policy).count("href=") == 2


def test_sanitizer_rechecks_long_values_rewritten_by_callback() -> None:
    seen: list[str] = []

    def rewrite(_tag: str, _name: str, value: str) -> str:
        seen.append(value)
        return f"{value}#safe"

    source = f'<p><a href="https://example.org/{"A" * 48_000}">{"<p>x" * 1_000}'
    policy = Policy(tags=frozenset({"a"}), attributes={"a": frozenset({"href"})}, attribute_filter=rewrite)
    output = sanitize(source, policy)
    assert '#safe"' in output
    assert 0 < len(seen) < 32


def test_sanitizer_checks_edited_shared_attribute_values() -> None:
    document = parse(f'<p><a href="https://example.org">{"<p>x" * 30}')
    document.find_all("a")[5].attrs["href"] = "javascript:alert(1)"
    output = sanitize(document, Policy(attributes={"a": frozenset({"href"})}))
    assert output.count('href="https://example.org"') == 30
    assert "javascript:" not in output


def test_sanitizer_rechecks_reopened_removed_attributes() -> None:
    source = '<p><a href="https://example.org"><p>x<p><a href="javascript:alert(1)"><p>x'
    output = sanitize(source, Policy(attributes={"a": frozenset({"href"})}))
    assert output.count('href="https://example.org"') == 2
    assert "javascript:" not in output


def test_sanitizer_checks_edited_shared_attribute_sets() -> None:
    document = parse(f'<p><a href="https://example.org">{"<p>x" * 30}')
    anchors = document.find_all("a")
    anchors[5].attrs["onclick"] = "bad"
    del anchors[6].attrs["href"]
    anchors[6].attrs["onclick"] = "bad"
    anchors[7].tag = "b"
    output = sanitize(document, Policy(attributes={"a": frozenset({"href"})}))
    assert output.count('href="https://example.org"') == 29
    assert "onclick" not in output
    assert "<b href" not in output


def test_sanitizer_keeps_many_reopened_attribute_groups() -> None:
    document = parse("".join(f'<p><a href="https://example.org/{index}"><p>x' for index in range(100)))
    output = sanitize(document, Policy(attributes={"a": frozenset({"href"})}))
    for index in range(100):
        assert output.count(f'href="https://example.org/{index}"') == 2


def test_sanitizer_keeps_nested_reopened_attribute_groups() -> None:
    prefix = "".join(f'<p><a href="/{index}"><p>x' for index in range(128))
    document = parse(f"{prefix}<p>{''.join(f'<b data-x={index}>' for index in range(16))}<p>x")
    output = sanitize(document, Policy(attributes={"a": frozenset({"href"}), "b": frozenset({"data-x"})}))
    for index in range(16):
        assert output.count(f'data-x="{index}"') == 2


def test_reopened_links_bound_attribute_copies() -> None:
    page: Final[Document] = parse(f'<p><a href="x" title="{"x" * 60_000}">{"<p>x" * 3_000}')
    links: Final[list[Element]] = page.find_all("a")
    assert len(links) == 3_001
    assert links[0].attrs["href"] == "x"
    assert sum("href" in link.attrs for link in links) < 100


def _found(root: Node, tag: str) -> Element:
    node = root.find(tag)
    assert node is not None, tag
    return node


def _clone_contents(page: Document) -> DocumentFragment:
    body: Final[Element] = _found(page, "body")
    boundary: Final[Range] = Range(body, 0)
    boundary.select_node_contents(body)
    return boundary.clone_contents()


@pytest.mark.parametrize(
    "duplicate",
    [
        pytest.param(copy.deepcopy, id="deepcopy"),
        pytest.param(lambda page: copy.deepcopy(copy.deepcopy(page)), id="deepcopy-of-a-copy"),
        pytest.param(sanitize_node, id="sanitize-node"),
        pytest.param(Document.structured_data, id="structured-data"),
        pytest.param(lambda page: Element("div").append(_found(page, "body")), id="adopt"),
        pytest.param(lambda page: Element("div").extend(_found(page, "body").children), id="adopt-siblings"),
        pytest.param(_clone_contents, id="range-clone-contents"),
    ],
)
def test_copied_document_keeps_reconstructed_values_shared(duplicate: Callable[[Document], object]) -> None:
    page: Final[Document] = parse(_MARKUP)
    assert _peak(lambda: duplicate(page)) < _BOUND


def _peak(action: Callable[[], object]) -> int:
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")  # PyPy has none
    tracing.start()
    try:
        before: Final[int] = tracing.get_traced_memory()[0]
        action()
        return tracing.get_traced_memory()[1] - before
    finally:
        tracing.stop()


def test_removing_classes_releases_previous_values() -> None:
    names = [f"item-{index}" for index in range(1000)]
    element = _found(parse(f'<p class="{" ".join(names)}">'), "p")

    def remove_classes() -> None:
        for name in names[1:]:
            element.remove_class(name)

    assert _peak(remove_classes) < 1_000_000
    assert element.attrs["class"] == [names[0]]


def test_growing_attribute_bounds_peak_memory() -> None:
    element = Element("p")

    def grow() -> None:
        for length in range(1, 2001):
            element.attrs["title"] = "x" * length

    assert _peak(grow) < 1_000_000
    assert element.attrs["title"] == "x" * 2000


@pytest.mark.parametrize(
    "insert",
    [
        pytest.param(lambda: Element("div").set_inner_html(_MARKUP), id="set-inner-html"),
        pytest.param(lambda: Element("div").insert_adjacent_html("beforeend", _MARKUP), id="insert-adjacent-html"),
        pytest.param(lambda: Element("div").attach_shadow().set_inner_html(_MARKUP), id="shadow-set-inner-html"),
    ],
)
def test_inserted_markup_keeps_reconstructed_values_shared(insert: Callable[[], object]) -> None:
    # the top-level nodes of the parsed fragment are copied one by one: they still share
    parse(_MARKUP)  # warm the parser's own tables, which are not the copy's
    assert _peak(insert) < _BOUND


@pytest.mark.parametrize(
    "consume",
    [
        pytest.param(lambda fragment: Element("div").append(fragment), id="adopt-children"),
        pytest.param(Transform(parse_xml(_SHEET)), id="xslt-snapshot"),
    ],
)
def test_fragment_children_keep_reconstructed_values_shared(consume: Callable[[DocumentFragment], object]) -> None:
    # the children of a fragment are copied one by one as well
    fragment: Final[DocumentFragment] = _clone_contents(parse(_MARKUP))
    assert _peak(lambda: consume(fragment)) < _BOUND


def test_copy_shares_many_distinct_reconstructed_elements() -> None:
    # more shared values than the memo starts with room for; each block reconstructs at most 16 of the 40 elements
    tags: Final[list[str]] = [f'<b class="{index:02d}-{"c" * 40}" data-i="{index}">' for index in range(40)]
    page: Final[Document] = parse(f"<p>{''.join(tags[:16])}<p>x{''.join(tags[16:32])}<p>x{''.join(tags[32:])}<p>y")
    clone: Final[Document] = copy.deepcopy(page)
    assert clone.serialize() == page.serialize()
    assert {bold.attrs["data-i"] for bold in clone.select("b")} == {str(index) for index in range(40)}


@pytest.mark.parametrize(
    ("duplicate", "pick"),
    [
        pytest.param(copy.deepcopy, lambda clone, page: (clone, page), id="deepcopy"),
        pytest.param(copy.deepcopy, lambda clone, page: (page, clone), id="deepcopy-source"),
        pytest.param(_clone_contents, lambda clone, page: (clone, page), id="range-clone"),
        pytest.param(_clone_contents, lambda clone, page: (page, clone), id="range-source"),
    ],
)
def test_copy_with_shared_values_stays_independent(
    duplicate: Callable[[Document], Node], pick: Callable[[Node, Document], tuple[Node, Node]]
) -> None:
    value: Final[str] = "A" * 40
    page: Final[Document] = parse(f'<p><a data-x="{value}" title="t"><p>x<p>y')
    written, kept = pick(duplicate(page), page)
    first, second, third = written.select("a")
    second.attrs["data-x"] = "changed"
    del third.attrs["data-x"]
    first.attrs["lang"] = "en"
    assert [dict(anchor.attrs) for anchor in written.select("a")] == [
        {"data-x": value, "title": "t", "lang": "en"},
        {"data-x": "changed", "title": "t"},
        {"title": "t"},
    ]
    assert [dict(anchor.attrs) for anchor in kept.select("a")] == [{"data-x": value, "title": "t"}] * 3


def test_range_clone_of_an_ordinary_element_does_not_follow_later_writes() -> None:
    page: Final[Document] = parse('<div><b title="one" id="x">bold</b></div>')
    bold: Final[Element] = _found(page, "b")
    boundary: Final[Range] = Range(bold, 0)
    boundary.select_node(bold)
    copied: Final[Element] = _found(boundary.clone_contents(), "b")
    bold.attrs["title"] = "two"
    copied.attrs["lang"] = "en"
    del bold.attrs["id"]
    assert dict(bold.attrs) == {"title": "two"}
    assert dict(copied.attrs) == {"title": "one", "id": "x", "lang": "en"}
    assert [dict(again.attrs) for again in copy.deepcopy(page).select("b")] == [{"title": "two"}]


def test_shared_values_survive_adoption_across_tree_kinds() -> None:
    value: Final[str] = "A" * 40
    holder: Final[Element] = _found(parse_xml("<root/>"), "root")
    holder.append(_found(parse(f'<p><a data-x="{value}" title="t"><p>x<p>y'), "body"))
    target: Final[Element] = Element("div")
    target.append(_found(holder, "body"))
    assert [dict(anchor.attrs) for anchor in target.select("a")] == [{"data-x": value, "title": "t"}] * 3


def test_copy_shares_short_values_of_reconstructed_elements() -> None:
    # many short values on many reconstructions: a copy keeps the attribute slots of each element but no value buffer
    attrs: Final[str] = "".join(f' a{index}="{"x" * 15}"' for index in range(600))
    page: Final[Document] = parse(f"<p><a{attrs}>{'<p>x' * 1000}")
    slots: Final[int] = 600 * 1000 * 24  # each copied element still owns its attribute slots, as each parsed one does
    assert _peak(lambda: copy.deepcopy(page)) < slots + _BOUND


def test_copy_keeps_an_empty_value_apart_from_the_value_stored_after_it() -> None:
    # an empty value takes no room, so it has the address of the value that follows it in the start tag
    page: Final[Document] = parse(f'<p><a first="" href="/a-long-enough-value" last="">{"<p>x" * 3}')
    clone: Final[Document] = copy.deepcopy(page)
    assert [dict(anchor.attrs) for anchor in clone.find_all("a")] == [
        {"first": "", "href": "/a-long-enough-value", "last": ""}
    ] * 4


def test_repeated_moves_keep_reconstructed_values_shared() -> None:
    # each move is its own call, so the destination must keep the value the earlier moves copied from the same source
    page: Final[Document] = parse(_MARKUP)
    children: Final[list[Node]] = list(_found(page, "body").children)
    target: Final[Element] = Element("div")
    assert _peak(lambda: _append_each(target, children)) < _BOUND


def _append_each(target: Element, nodes: list[Node]) -> None:
    for node in nodes:
        target.append(node)


def test_repeated_moves_from_freed_sources_keep_each_value() -> None:
    # a freed source's addresses can be reused by the next source, so an address alone cannot identify a value
    letters: Final[str] = "ABCDEFGHIJKLMNOPQRST"
    target: Final[Element] = Element("div")
    for letter in letters:
        target.append(_found(parse(f'<p><a data-x="{letter * 40}"><p>x<p>y'), "body"))
    assert [anchor.attrs["data-x"] for anchor in target.select("a")] == [
        letter * 40 for letter in letters for _ in range(3)
    ]


def test_values_moved_one_call_at_a_time_stay_independent() -> None:
    value: Final[str] = "A" * 40
    page: Final[Document] = parse(f'<p><a data-x="{value}" title="t"><p>x<p>y')
    target: Final[Element] = Element("div")
    _append_each(target, list(_found(page, "body").children))
    written: Final[list[Element]] = target.select("a")
    written[1].attrs["data-x"] = "changed"
    del written[2].attrs["data-x"]
    assert [dict(anchor.attrs) for anchor in target.select("a")] == [
        {"data-x": value, "title": "t"},
        {"data-x": "changed", "title": "t"},
        {"title": "t"},
    ]


def test_a_source_value_changed_between_imports_is_copied_as_changed() -> None:
    # a source keeps each value until it is freed and its values never share an address, so a later import reads the
    # value the source holds now, not the one an earlier import copied from the same address
    value: Final[str] = "A" * 40
    page: Final[Document] = parse(f'<p><a data-x="{value}" title="t"><p>x<p>y')
    children: Final[list[Node]] = list(_found(page, "body").children)
    target: Final[Element] = Element("div")
    target.append(children[0])
    _found(children[1], "a").attrs["data-x"] = "short"
    del _found(children[2], "a").attrs["data-x"]
    target.append(children[1])
    target.append(children[2])
    assert [dict(anchor.attrs) for anchor in target.select("a")] == [
        {"data-x": value, "title": "t"},
        {"data-x": "short", "title": "t"},
        {"title": "t"},
    ]
