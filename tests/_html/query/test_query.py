from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, cast

import pytest

import turbohtml
from turbohtml import Element
from turbohtml._html import (
    matches_many,
    query_add_class,
    query_attr,
    query_children,
    query_closest,
    query_has_class,
    query_parents,
    query_remove_class,
    query_siblings,
    query_text,
    query_toggle_class,
    query_unique,
    select_limited,
    select_many,
)
from turbohtml.build import E

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from turbohtml import Document, Node


def test_unique_keeps_the_first_of_each_node() -> None:
    first, second = turbohtml.parse("<p>a</p><p>b</p>").find_all("p")
    assert query_unique([first, second, first]) == [first, second]


def test_unique_reads_any_iterable() -> None:
    document = turbohtml.parse("<p>a</p><p>b</p>")
    assert len(query_unique(iter(document.find_all("p")))) == 2


@pytest.mark.parametrize(
    "source",
    [pytest.param(5, id="not-iterable"), pytest.param(["text"], id="not-an-element")],
)
def test_unique_rejects_what_is_not_a_set_of_elements(source: int | list[str]) -> None:
    with pytest.raises(TypeError):
        query_unique(source)  # ty: ignore[invalid-argument-type]  # the argument check is the point


def test_unique_propagates_what_the_iterable_raises() -> None:
    def refusing() -> Iterator[Element]:
        yield from ()
        msg = "no more elements"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="no more elements"):
        query_unique(refusing())


def test_siblings_skips_the_element_itself() -> None:
    first = turbohtml.parse("<ul><li id=a>a</li><li id=b>b</li>text<li id=c>c</li></ul>").select_one("#a")
    assert first is not None
    assert [node.attrs["id"] for node in query_siblings([first])] == ["b", "c"]


def test_siblings_of_a_detached_element_is_empty() -> None:
    assert query_siblings([E.div()]) == []


def test_siblings_of_the_root_is_empty() -> None:
    root = turbohtml.parse("<p>a</p>").root
    assert root is not None
    assert query_siblings([root]) == []


def test_siblings_deduplicates_across_the_set() -> None:
    both = turbohtml.parse("<ul><li id=a>a</li><li id=b>b</li></ul>").find_all("li")
    assert [node.attrs["id"] for node in query_siblings(both)] == ["b", "a"]


@pytest.mark.parametrize(
    ("call", "args"),
    [
        pytest.param(partial(query_siblings), ("notalist",), id="siblings"),
        pytest.param(partial(query_text), ("notalist",), id="text"),
        pytest.param(partial(query_attr), ("notalist", "id"), id="attr"),
        pytest.param(partial(query_has_class), ("notalist", "x"), id="has_class"),
        pytest.param(partial(query_add_class), ("notalist", "x"), id="add_class"),
        pytest.param(partial(query_remove_class), ("notalist", "x"), id="remove_class"),
        pytest.param(partial(query_toggle_class), ("notalist", "x"), id="toggle_class"),
    ],
)
def test_a_binding_rejects_a_non_list(call: partial[list[Element] | None], args: tuple[str] | tuple[str, str]) -> None:
    with pytest.raises(TypeError):
        call(*args)  # the argument check is the point


def test_siblings_rejects_a_non_element() -> None:
    with pytest.raises(TypeError):
        query_siblings(["text"])  # ty: ignore[invalid-argument-type]  # the element check is the point


def test_text_joins_the_set_with_a_space() -> None:
    document = turbohtml.parse("<p>one</p><p>two</p>")
    assert query_text(document.find_all("p")) == "one two"


def test_text_of_an_empty_set_is_empty() -> None:
    assert not query_text([])


def test_attr_of_an_empty_set_is_none() -> None:
    assert query_attr([], "id") is None


def test_attr_reads_a_plain_value() -> None:
    document = turbohtml.parse("<p id=first>a</p>")
    assert query_attr(document.find_all("p"), "id") == "first"


def test_attr_joins_a_tokenized_value() -> None:
    document = turbohtml.parse("<p class='a b'>x</p>")
    assert query_attr(document.find_all("p"), "class") == "a b"


def test_attr_of_an_absent_name_is_none() -> None:
    document = turbohtml.parse("<p>x</p>")
    assert query_attr(document.find_all("p"), "title") is None


def test_has_class_finds_it_on_any_element() -> None:
    document = turbohtml.parse("<p>a</p><p class='x'>b</p>")
    assert query_has_class(document.find_all("p"), "x") is True


def test_has_class_answers_false_when_absent() -> None:
    document = turbohtml.parse("<p>a</p><p class='y'>b</p>")
    assert query_has_class(document.find_all("p"), "x") is False


@pytest.mark.parametrize(
    ("markup", "edit", "expected"),
    [
        pytest.param("<p>x</p>", query_add_class, ["new"], id="add-to-an-element-with-no-class"),
        pytest.param("<p class='a'>x</p>", query_add_class, ["a", "new"], id="add-beside-an-existing-class"),
        pytest.param("<p class='new'>x</p>", query_add_class, ["new"], id="add-what-is-already-there"),
        pytest.param("<p class='a new b'>x</p>", query_remove_class, ["a", "b"], id="remove-keeps-the-others"),
        pytest.param("<p class='a'>x</p>", query_remove_class, ["a"], id="remove-what-is-absent"),
        pytest.param("<p class='a'>x</p>", query_toggle_class, ["a", "new"], id="toggle-on"),
        pytest.param("<p class='a new'>x</p>", query_toggle_class, ["a"], id="toggle-off"),
    ],
)
def test_a_class_edit(markup: str, edit: Callable[[list[Element], str], None], expected: list[str]) -> None:
    document = turbohtml.parse(markup)
    edit(document.find_all("p"), "new")
    kept = document.select_one("p")
    assert kept is not None
    assert kept.attrs.get("class", []) == expected


def test_parents_deduplicates_a_shared_parent_and_skips_the_root() -> None:
    document = turbohtml.parse("<div><p>a</p><p>b</p></div>")
    first, second = document.find_all("p")
    html = document.find("html")
    assert html is not None
    assert query_parents([first, second, html]) == [first.parent]


def test_the_document_has_no_parent() -> None:
    assert query_parents([turbohtml.parse("<p>a</p>")]) == []


def test_children_keeps_only_element_children_in_order() -> None:
    document = turbohtml.parse("<div>x<p>a</p>y<span>b</span></div><section><i>c</i></section>")
    div, section = document.find("div"), document.find("section")
    assert div is not None
    assert section is not None
    assert [child.tag for child in query_children([div, section])] == ["p", "span", "i"]


def test_children_of_a_document_is_its_root() -> None:
    document = turbohtml.parse("<p>a</p>")
    assert [child.tag for child in query_children([document])] == ["html"]


def test_closest_deduplicates_a_shared_ancestor_and_drops_a_miss() -> None:
    paragraphs = turbohtml.parse("<div class=box><p>a</p><p>b</p></div><p>c</p>").find_all("p")
    assert query_closest(paragraphs, ".box") == [paragraphs[0].parent]


def test_closest_rejects_a_bad_selector() -> None:
    with pytest.raises(Exception, match="selector"):
        query_closest(turbohtml.parse("<p>a</p>").find_all("p"), "p[")


@pytest.mark.parametrize(
    ("limit", "expected"),
    [
        pytest.param(0, ["a", "b", "c"], id="zero-is-all"),
        pytest.param(-1, ["a", "b", "c"], id="negative-is-all"),
        pytest.param(2, ["a", "b"], id="two"),
        pytest.param(5, ["a", "b", "c"], id="more-than-there-are"),
    ],
)
def test_select_limited_stops_after_the_limit(limit: int, expected: list[str]) -> None:
    document = turbohtml.parse("<p>a</p><div><p>b</p></div><p>c</p>")
    assert [node.text for node in select_limited(document, "p", limit)] == expected


def test_select_limited_stops_early_on_an_indexed_tree() -> None:
    document = turbohtml.parse("".join(f"<p>{index}</p>" for index in range(2000)))
    assert [node.text for node in select_limited(document, "p", 1)] == ["0"]


@pytest.mark.parametrize(
    ("entry", "args"),
    [
        pytest.param(partial(query_parents), (["p"],), id="parents-of-a-non-node"),
        pytest.param(partial(query_children), (["p"],), id="children-of-a-non-node"),
        pytest.param(partial(query_closest), (["p"], "p"), id="closest-of-a-non-node"),
        pytest.param(partial(select_limited), ("p", "p", 0), id="select-from-a-non-node"),
        pytest.param(partial(query_parents), ("p",), id="parents-of-a-non-list"),
        pytest.param(partial(query_children), ("p",), id="children-of-a-non-list"),
        pytest.param(partial(query_closest), ("p", "p"), id="closest-of-a-non-list"),
        pytest.param(partial(select_limited), (turbohtml.parse(""), 5, 0), id="select-with-a-non-str-selector"),
    ],
)
def test_the_entries_reject_a_non_node(
    entry: partial[list[Element]], args: tuple[list[str] | str | Document | int, ...]
) -> None:
    with pytest.raises(TypeError):
        entry(*args)


def _paragraph() -> Element:
    paragraph = turbohtml.parse("<p>a</p>").find("p")
    assert paragraph is not None
    return paragraph


@pytest.mark.parametrize(
    "roots",
    [
        pytest.param([5], id="int"),
        pytest.param(["p"], id="str"),
        pytest.param([turbohtml.parse("<p>a</p>"), None], id="later-none"),
    ],
)
def test_select_many_rejects_a_root_that_is_not_a_node(roots: list[Document | int | str | None]) -> None:
    with pytest.raises(TypeError, match=r"select_many\(\) roots must be nodes, not (int|str|NoneType)"):
        select_many(cast("list[Element]", roots), "p")


def test_select_many_searches_any_node_root() -> None:
    document = turbohtml.parse("<p>a</p><b>b</b>")
    bold = document.find("b")
    assert bold is not None
    text = bold.children[0]
    assert [node.tag for node in select_many(cast("list[Element]", [document, text]), "p, b")] == ["p", "b"]


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(select_many, id="select_many"),
        pytest.param(matches_many, id="matches_many"),
        pytest.param(query_closest, id="closest"),
    ],
)
def test_a_selector_of_another_type_is_named(call: Callable[[list[Element], str], list[Element]]) -> None:
    with pytest.raises(TypeError, match=r"^selector must be a str$"):
        call([_paragraph()], cast("str", 5))


@pytest.mark.parametrize(
    ("call", "name"),
    [
        pytest.param(select_many, "_select_many", id="select_many"),
        pytest.param(matches_many, "_matches_many", id="matches_many"),
    ],
)
def test_nodes_not_in_a_list_are_rejected(call: Callable[[list[Element], str], list[Element]], name: str) -> None:
    with pytest.raises(TypeError, match=rf"^{name}\(\) argument 1 must be list, not tuple$"):
        call(cast("list[Element]", (_paragraph(),)), "p")


@pytest.mark.parametrize(
    ("call", "message"),
    [
        pytest.param(query_attr, "attribute name", id="attr"),
        pytest.param(query_has_class, "class name", id="has_class"),
        pytest.param(query_add_class, "class name", id="add_class"),
        pytest.param(query_remove_class, "class name", id="remove_class"),
        pytest.param(query_toggle_class, "class name", id="toggle_class"),
    ],
)
def test_a_name_of_another_type_is_named(call: Callable[[list[Element], str], object], message: str) -> None:
    with pytest.raises(TypeError, match=f"^{message} must be a str$"):
        call([_paragraph()], cast("str", b"x"))


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(query_attr, id="attr"),
        pytest.param(query_has_class, id="has_class"),
        pytest.param(query_add_class, id="add_class"),
        pytest.param(query_remove_class, id="remove_class"),
        pytest.param(query_toggle_class, id="toggle_class"),
    ],
)
@pytest.mark.parametrize(
    ("member", "type_name"),
    [
        pytest.param(lambda: 5, "int", id="int"),
        pytest.param(lambda: turbohtml.parse("<p>a</p>"), "Document", id="document"),
        pytest.param(lambda: _paragraph().children[0], "Text", id="text"),
    ],
)
def test_attribute_entries_reject_a_member_that_is_not_an_element(
    call: Callable[[list[Element], str], object], member: Callable[[], Node | int], type_name: str
) -> None:
    with pytest.raises(TypeError, match=f"^Query members must be Element instances, not {type_name}$"):
        call(cast("list[Element]", [member()]), "x")


def test_class_entries_check_each_member() -> None:
    paragraph = _paragraph()
    with pytest.raises(TypeError, match="not int"):
        query_add_class(cast("list[Element]", [paragraph, 5]), "x")
    assert paragraph.attrs["class"] == ["x"]


@pytest.mark.parametrize(
    "nodes",
    [
        pytest.param([5], id="int"),
        pytest.param(["p"], id="str"),
    ],
)
def test_text_rejects_a_member_that_is_not_a_node(nodes: list[int | str]) -> None:
    paragraph = _paragraph()
    with pytest.raises(TypeError, match=r"^Query members must be nodes, not (int|str)$"):
        query_text(cast("list[Element]", [paragraph, *nodes]))
