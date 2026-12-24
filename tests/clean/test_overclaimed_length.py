from __future__ import annotations

import sys
from collections.abc import Iterator, Mapping
from operator import length_hint
from typing import Generic, TypeVar, cast

import pytest

from turbohtml.clean import Policy, Transform, sanitize

_T = TypeVar("_T")
_K = TypeVar("_K")
_V = TypeVar("_V")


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


class _OverclaimingMapping(Mapping[_K, _V]):
    def __init__(self, items: dict[_K, _V]) -> None:
        self._items = items

    def __getitem__(self, key: _K) -> _V:
        return self._items[key]

    def __len__(self) -> int:
        return sys.maxsize

    def __iter__(self) -> Iterator[_K]:
        return iter(self._items)

    def items(self) -> _Overclaiming[tuple[_K, _V]]:  # ty: ignore[incompatible-method-override]  # a lying items() on purpose
        return _Overclaiming(*self._items.items())


class _OverclaimingFrozenset(frozenset[str]):
    def __len__(self) -> int:
        return sys.maxsize


@pytest.mark.parametrize(
    ("policy", "html", "expected"),
    [
        pytest.param(
            Policy(add_link_rel=_OverclaimingFrozenset({"noopener", "nofollow"})),
            '<a href="http://x">t</a>',
            '<a href="http://x" rel="nofollow noopener">t</a>',
            id="add-link-rel",
        ),
        pytest.param(
            Policy(set_attributes=_OverclaimingMapping({"b": {"title": "v"}})),
            "<b>t</b>",
            '<b title="v">t</b>',
            id="set-attributes",
        ),
        pytest.param(
            Policy(set_attributes={"b": _OverclaimingMapping({"title": "v"})}),
            "<b>t</b>",
            '<b title="v">t</b>',
            id="set-attributes-names",
        ),
        pytest.param(
            Policy(
                attributes={"b": frozenset({"id"})},
                attribute_values=_OverclaimingMapping({"b": {"id": frozenset({"q"})}}),
            ),
            '<b id="q">t</b><b id="r">u</b>',
            '<b id="q">t</b><b>u</b>',
            id="attribute-values",
        ),
        pytest.param(
            Policy(
                attributes={"b": frozenset({"style"})},
                allowed_styles=_OverclaimingMapping({"b": {"color": ["red"]}}),
            ),
            '<b style="color:red">t</b><b style="color:blue">u</b>',
            '<b style="color:red">t</b><b>u</b>',
            id="allowed-styles",
        ),
        pytest.param(
            Policy(
                attributes={"b": frozenset({"style"})},
                allowed_styles={"b": {"color": cast("list[str]", _Overclaiming("red"))}},
            ),
            '<b style="color:red">t</b><b style="color:blue">u</b>',
            '<b style="color:red">t</b><b>u</b>',
            id="allowed-styles-patterns",
        ),
        pytest.param(
            Policy(transform_tags=_OverclaimingMapping({"b": "i"})),
            "<b>t</b>",
            "<i>t</i>",
            id="transform-tags",
        ),
        pytest.param(
            Policy(
                attributes={"i": frozenset({"title"})},
                transform_tags={"b": Transform("i", _OverclaimingMapping({"title": "v"}))},
            ),
            "<b>t</b>",
            '<i title="v">t</i>',
            id="transform-attributes",
        ),
    ],
)
def test_policy_collections_claiming_a_huge_length_are_read_item_by_item(
    policy: Policy, html: str, expected: str
) -> None:
    assert sanitize(html, policy) == expected


def test_overclaiming_helpers_hold_few_items_yet_report_a_huge_length() -> None:
    assert (len(_Overclaiming("a")), next(iter(iter(_Overclaiming("a"))))) == (sys.maxsize, "a")
    assert (length_hint(iter(_Overclaiming("a"))), len(_OverclaimingFrozenset({"a"}))) == (sys.maxsize, sys.maxsize)
    mapping = _OverclaimingMapping({"b": "i"})
    assert (len(mapping), next(iter(mapping)), mapping["b"]) == (sys.maxsize, "b", "i")
