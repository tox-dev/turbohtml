from __future__ import annotations

import sys
from typing import Final

import pytest

from turbohtml._html import _deep_memo_limit_probe

_FIXED_CAP: Final[int] = 1 << 21
_PAGE_BYTES: Final[int] = 512
_PAGE_NODES: Final[int] = 1 << 11
_MAX_SINGLE_PAGE_RULES: Final[int] = (2 * sys.maxsize + 1) // (4 * _PAGE_BYTES)


@pytest.mark.parametrize(
    ("rules", "nodes", "expected"),
    [
        pytest.param(0, 401, _FIXED_CAP, id="no-rules"),
        pytest.param(1, 1, _FIXED_CAP, id="small-stays-at-the-fixed-cap"),
        pytest.param(3000, 401, 3000 * 4 * _PAGE_BYTES, id="three-thousand-rules-over-a-deep-spine"),
        pytest.param(
            3000,
            _PAGE_NODES * 511,
            3000 * 4 * 512 * _PAGE_BYTES,
            id="pages-grow-with-the-nodes",
        ),
        pytest.param(
            _MAX_SINGLE_PAGE_RULES,
            1,
            _MAX_SINGLE_PAGE_RULES * 4 * _PAGE_BYTES,
            id="largest-cap-that-fits",
        ),
        pytest.param(_MAX_SINGLE_PAGE_RULES, _PAGE_NODES, _FIXED_CAP, id="product-overflows"),
    ],
)
def test_deep_memo_limit_is_the_store_bytes_its_rules_and_nodes_need(rules: int, nodes: int, expected: int) -> None:
    assert _deep_memo_limit_probe(rules, nodes) == expected


def test_deep_memo_limit_rejects_a_non_integer_argument() -> None:
    with pytest.raises(TypeError):
        _deep_memo_limit_probe("not", "an int")  # ty: ignore[invalid-argument-type]  # rejected at runtime
