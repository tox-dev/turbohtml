from __future__ import annotations

import sys
from collections.abc import Iterator, Mapping
from operator import length_hint
from typing import TYPE_CHECKING, Generic, NoReturn, TypeVar

import pytest

from turbohtml import Element, Text, etree, parse
from turbohtml.build import document
from turbohtml.etree import fromstring, tostring
from turbohtml.mutations import MutationObserver

if TYPE_CHECKING:
    from collections.abc import Callable

_T = TypeVar("_T")


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        pytest.param(lambda items: Element("div", None, items).html, "<div>x<b></b></div>", id="element-children"),
        pytest.param(lambda items: _extended(Element("div"), items).html, "<div>x<b></b></div>", id="element-extend"),
        pytest.param(
            lambda items: document(body=items, charset=None).html,
            "<!DOCTYPE html><html><head></head><body>x<b></b></body></html>",
            id="document-body",
        ),
    ],
)
def test_children_claiming_a_huge_length_are_read_item_by_item(
    build: Callable[[_Overclaiming[Text | Element]], str], expected: str
) -> None:
    assert build(_Overclaiming(Text("x"), Element("b"))) == expected


# holds a few items yet reports sys.maxsize of them through __len__ and its iterator's length hint
class _Overclaiming(Generic[_T]):
    def __init__(self, *items: _T) -> None:
        self._items = items

    def __len__(self) -> int:
        return sys.maxsize

    def __iter__(self) -> _OverclaimingIterator[_T]:
        return _OverclaimingIterator(iter(self._items))


class _OverclaimingIterator(Generic[_T]):
    def __init__(self, items: Iterator[_T]) -> None:
        self._items = items

    def __iter__(self) -> _OverclaimingIterator[_T]:
        return self

    def __next__(self) -> _T:
        return next(self._items)

    def __length_hint__(self) -> int:
        return sys.maxsize


def _extended(element: Element, items: _Overclaiming[Text | Element]) -> Element:
    element.extend(items)
    return element


def test_element_attrs_whose_keys_claim_a_huge_length_are_read() -> None:
    assert len(_OverclaimingMapping({"id": "a"})) == sys.maxsize
    assert next(iter(_OverclaimingMapping({"id": "a"}))) == "id"
    assert Element("div", _OverclaimingMapping({"id": "a"})).html == '<div id="a"></div>'


class _OverclaimingMapping(Mapping[str, str]):
    def __init__(self, items: dict[str, str]) -> None:
        self._items = items

    def __getitem__(self, key: str) -> str:
        return self._items[key]

    def __len__(self) -> int:
        return sys.maxsize

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def keys(self) -> _Overclaiming[str]:  # ty: ignore[incompatible-method-override]  # a lying keys() on purpose
        return _Overclaiming(*self._items)


def test_iter_elements_reads_tags_claiming_a_huge_length() -> None:
    assert (len(_Overclaiming("p")), length_hint(iter(_Overclaiming("p")))) == (sys.maxsize, sys.maxsize)
    assert next(iter(iter(_Overclaiming("p")))) == "p"
    assert [element.tag for element in parse("<p>a</p><i>b</i>").iter_elements(_Overclaiming("p", "i"))] == ["p", "i"]


def test_iter_elements_rejects_tags_that_are_not_iterable() -> None:
    with pytest.raises(TypeError, match="not iterable"):
        parse("<p>a</p>").iter_elements(5)  # ty: ignore[invalid-argument-type]  # a wrong type on purpose


def test_annotation_labels_claiming_a_huge_length_are_read() -> None:
    rules = {"p": _Overclaiming("para")}
    assert parse("<p>a</p>").to_annotated_text(rules) == ("a", [(0, 1, "para")])  # ty: ignore[invalid-argument-type]  # not a Sequence on purpose


def test_attribute_filter_claiming_a_huge_length_is_read() -> None:
    observer = MutationObserver()
    target = Element("div")
    observer.observe(target, attributes=True, attribute_filter=_Overclaiming("id"))  # ty: ignore[invalid-argument-type]  # not a Sequence on purpose
    target.attrs["class"] = "skipped"
    target.attrs["id"] = "kept"
    assert [record.attribute_name for record in observer.take_records()] == ["id"]


def test_attribute_filter_keeps_the_error_its_iter_raises() -> None:
    with pytest.raises(LookupError, match="no items"):
        MutationObserver().observe(
            Element("div"),
            attributes=True,
            attribute_filter=_Unreadable(),  # ty: ignore[invalid-argument-type]  # an unreadable filter on purpose
        )


class _Unreadable:
    def __iter__(self) -> NoReturn:
        msg = "no items"
        raise LookupError(msg)


def test_extend_keeps_the_error_iteration_raises_and_appends_nothing() -> None:
    element = Element("div")
    with pytest.raises(LookupError, match="second item"):
        element.extend(_failing_after_one())
    assert element.html == "<div></div>"


def _failing_after_one() -> Iterator[Text]:
    yield Text("x")
    msg = "second item"
    raise LookupError(msg)


def test_elementtree_extend_reads_children_claiming_a_huge_length() -> None:
    parent = etree.Element("div")
    parent.extend(_Overclaiming(etree.Element("p"), etree.Element("b")))
    assert tostring(parent) == b"<div><p/><b/></div>"


def test_elementtree_iter_reads_tags_claiming_a_huge_length() -> None:
    root = fromstring("<div><p/><b/><i/></div>")
    assert [element.tag for element in root.iter(_Overclaiming("p", "i"))] == ["p", "i"]
