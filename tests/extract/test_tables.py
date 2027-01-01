from __future__ import annotations

import io
import time
from typing import TYPE_CHECKING, Final, cast

import pytest
from bench.operations import INPUTS

from turbohtml import Document, Element, Node, parse, parse_fragment

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType


@pytest.fixture
def rows() -> Callable[[str], list[list[str]]]:
    # Parse a fragment, find its first ``<table>``, and read it into a row grid.
    def extract(html: str) -> list[list[str]]:
        table = parse_fragment(html).find("table")
        assert isinstance(table, Element)
        return table.rows()

    return extract


@pytest.fixture
def records() -> Callable[[str], list[dict[str, str]]]:
    # Parse a fragment, find its first ``<table>``, and read it into header-keyed records.
    def extract(html: str) -> list[dict[str, str]]:
        table = parse_fragment(html).find("table")
        assert isinstance(table, Element)
        return table.records()

    return extract


_ROWS_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        "<table><tr><th>H1</th><th>H2</th></tr><tr><td>a</td><td>b</td></tr></table>",
        [["H1", "H2"], ["a", "b"]],
        id="simple-grid",
    ),
    pytest.param("<table><tr><td>  hello  </td></tr></table>", [["hello"]], id="cell-text-stripped"),
    pytest.param("<table><tr><td>a<b>b</b>c</td></tr></table>", [["abc"]], id="nested-markup-flattened"),
    pytest.param("<table><tr><td>a</td><td></td></tr></table>", [["a", ""]], id="empty-cell-is-empty-string"),
    pytest.param("<table><tr><template><td>x</template></table>", [[]], id="cell-under-template-is-no-cell"),
    pytest.param("<table> <tr><td>a</td></tr> </table>", [["a"]], id="text-between-rows-is-no-cell"),
    pytest.param("<table><tr><td>   </td><td>b</td></tr></table>", [["", "b"]], id="whitespace-cell-is-empty-string"),
    pytest.param(
        "<table><tr><td colspan=2>A</td><td>B</td></tr><tr><td>1</td><td>2</td><td>3</td></tr></table>",
        [["A", "A", "B"], ["1", "2", "3"]],
        id="colspan-fills-columns",
    ),
    pytest.param(
        "<table><tr><td rowspan=2>x</td><td>c</td></tr><tr><td>d</td></tr></table>",
        [["x", "c"], ["x", "d"]],
        id="rowspan-fills-rows",
    ),
    pytest.param(
        "<table>"
        "<tr><td>a</td><td>b</td><td>c</td></tr>"
        "<tr><td rowspan=2 colspan=2>m</td><td>d</td></tr>"
        "<tr><td>e</td></tr>"
        "</table>",
        [["a", "b", "c"], ["m", "m", "d"], ["m", "m", "e"]],
        id="rowspan-and-colspan",
    ),
    pytest.param(
        "<table><tr><td>a</td><td>b</td><td>c</td></tr><tr><td>1</td></tr></table>",
        [["a", "b", "c"], ["1", "", ""]],
        id="ragged-rows-padded",
    ),
    pytest.param("<table><tr><td>a</td><td>b</td></tr></table>", [["a", "b"]], id="absent-span-defaults-to-one"),
    pytest.param("<table><tr><td colspan>A</td><td>B</td></tr></table>", [["A", "B"]], id="valueless-colspan-is-one"),
    pytest.param("<table><tr><td colspan=0>A</td><td>B</td></tr></table>", [["A", "B"]], id="zero-colspan-is-one"),
    pytest.param('<table><tr><td colspan="x">A</td><td>B</td></tr></table>', [["A", "B"]], id="non-numeric-colspan"),
    pytest.param(
        '<table><tr><td colspan=" 2">A</td></tr><tr><td>1</td><td>2</td></tr></table>',
        [["A", "A"], ["1", "2"]],
        id="leading-whitespace-span-skipped",
    ),
    pytest.param(
        '<table><tr><td colspan="  ">A</td><td>B</td></tr></table>',
        [["A", "B"]],
        id="all-whitespace-span-is-one",
    ),
    pytest.param(
        '<table><tr><td colspan="-2">A</td><td>B</td></tr></table>',
        [["A", "B"]],
        id="leading-non-digit-span-is-one",
    ),
    pytest.param(
        "<table><tr><td rowspan=0>x</td><td>a</td></tr><tr><td>b</td></tr><tr><td>c</td></tr></table>",
        [["x", "a"], ["x", "b"], ["x", "c"]],
        id="zero-rowspan-spans-to-end",
    ),
    pytest.param(
        "<table><tr><td rowspan=5>x</td><td>a</td></tr><tr><td>b</td></tr></table>",
        [["x", "a"], ["x", "b"]],
        id="rowspan-beyond-last-row-clamped",
    ),
    pytest.param(
        "<table><tbody><tr><td rowspan=0>A</td><td>B</td></tr><tr><td>C</td></tr></tbody>"
        "<tbody><tr><td>D</td><td>E</td></tr></tbody></table>",
        [["A", "B"], ["A", "C"], ["D", "E"]],
        id="zero-rowspan-stops-at-row-group-end",
    ),
    pytest.param(
        "<table><thead><tr><td rowspan=0>A</td><td>B</td></tr></thead>"
        "<tbody><tr><td>C</td><td>D</td></tr></tbody></table>",
        [["A", "B"], ["C", "D"]],
        id="zero-rowspan-from-thead-stops-at-thead-end",
    ),
    pytest.param(
        "<table><tbody><tr><td>C</td><td>D</td></tr></tbody>"
        "<tfoot><tr><td rowspan=0>A</td><td>B</td></tr><tr><td>E</td></tr></tfoot></table>",
        [["C", "D"], ["A", "B"], ["A", "E"]],
        id="zero-rowspan-in-tfoot-stops-at-tfoot-end",
    ),
    pytest.param(
        "<table><tbody><tr><td rowspan=3>A</td><td>B</td></tr><tr><td>C</td></tr></tbody>"
        "<tbody><tr><td>D</td></tr></tbody></table>",
        [["A", "B"], ["A", "C"], ["D", ""]],
        id="fixed-rowspan-stops-at-row-group-end",
    ),
    pytest.param(
        "<table><thead><tr><td rowspan=5>h</td></tr></thead><tbody><tr><td>b</td></tr></tbody></table>",
        [["h"], ["b"]],
        id="fixed-rowspan-from-thead-stops-at-thead-end",
    ),
    pytest.param(
        "<table><tfoot><tr><td>foot</td></tr></tfoot><tbody><tr><td>body</td></tr></tbody></table>",
        [["body"], ["foot"]],
        id="tfoot-rows-come-last",
    ),
    pytest.param(
        "<table><tfoot><tr><td>f1</td></tr></tfoot><thead><tr><td>head</td></tr></thead>"
        "<tfoot><tr><td>f2</td></tr></tfoot><tbody><tr><td>body</td></tr></tbody></table>",
        [["head"], ["body"], ["f1"], ["f2"]],
        id="tfoot-groups-keep-tree-order-at-the-end",
    ),
    pytest.param(
        "<table><tr><td>A</td><td rowspan=2>B</td></tr><tr><td colspan=3>C</td></tr></table>",
        [["A", "B", ""], ["C", "C", "C"]],
        id="overlapping-spans-later-cell-wins",
    ),
    pytest.param(
        "<table><tr><td>A</td><td rowspan=2>B</td></tr><tr></tr></table>",
        [["A", "B"], ["", "B"]],
        id="rowspan-over-empty-row-leaves-hole",
    ),
    pytest.param(
        "<table><tr><td>A</td><td rowspan=2>B</td></tr><tr><td>C</td></tr></table>",
        [["A", "B"], ["C", "B"]],
        id="cell-fills-rowspan-hole",
    ),
    pytest.param(
        "<table><tr><td>a</td><!--note--><style>td{}</style><td>b</td></tr></table>",
        [["a", "b"]],
        id="non-cell-elements-skipped",
    ),
    pytest.param("<table></table>", [], id="empty-table-has-no-rows"),
    pytest.param("<table><tr></tr><tr></tr></table>", [[], []], id="empty-tr-elements-are-empty-lists"),
]


@pytest.mark.parametrize(("html", "expected"), _ROWS_CASES)
def test_rows(rows: Callable[[str], list[list[str]]], html: str, expected: list[list[str]]) -> None:
    assert rows(html) == expected


@pytest.mark.parametrize("tag", [pytest.param("td", id="td"), pytest.param("th", id="th")])
def test_both_cell_tags_are_read(rows: Callable[[str], list[list[str]]], tag: str) -> None:
    assert rows(f"<table><tr><{tag}>v</{tag}></tr></table>") == [["v"]]


def test_many_rows_grow_the_snapshot(rows: Callable[[str], list[list[str]]]) -> None:
    # collect_table_rows starts at 8 row slots; >8 rows exercise its regrow.
    body = "".join(f"<tr><td>{index}</td></tr>" for index in range(12))
    assert rows(f"<table>{body}</table>") == [[str(index)] for index in range(12)]


def test_huge_colspan_is_clamped(rows: Callable[[str], list[list[str]]]) -> None:
    grid = rows('<table><tr><td colspan="5000">A</td></tr></table>')
    assert len(grid) == 1
    assert len(grid[0]) == 1000
    assert (grid[0][0], grid[0][999]) == ("A", "A")


def test_rowspan_beyond_colspan_limit(rows: Callable[[str], list[list[str]]]) -> None:
    body: Final[str] = f"<tr><td rowspan=1002>A</td><td>0</td></tr>{'<tr><td>x</td></tr>' * 1001}"
    grid: Final[list[list[str]]] = rows(f"<table>{body}</table>")
    assert grid == [["A", "0"], *[["A", "x"] for _ in range(1001)]]


def _table_itself(table: Element) -> Element:
    return table


def _div_under(table: Element) -> Element:
    wrapper = parse_fragment("<div></div>").find("div")
    assert isinstance(wrapper, Element)
    wrapper.extract()
    table.append(wrapper)
    return wrapper


@pytest.mark.parametrize(
    "receiver",
    [pytest.param(_table_itself, id="rows-in-table"), pytest.param(_div_under, id="rows-under-a-div")],
)
def test_zero_rowspan_without_a_row_group_spans_to_table_end(receiver: Callable[[Element], Element]) -> None:
    table = parse_fragment("<table></table>").find("table")
    assert isinstance(table, Element)
    _rehome_rows(receiver(table))
    assert table.rows() == [["A", "B"], ["A", "C"]]


def _rehome_rows(destination: Element) -> None:
    # The parser always wraps rows in a tbody, so move real <tr> elements under `destination` to give a table
    # rows with no row-group ancestor: a rowspan=0 cell then has no group to stop at and grows to the last row.
    source = parse_fragment(
        "<table><tbody><tr><td rowspan=0>A</td><td>B</td></tr><tr><td>C</td></tr></tbody></table>",
    ).find("table")
    assert isinstance(source, Element)
    body = source.find("tbody")
    assert isinstance(body, Element)
    for row in list(body.children):
        row.extract()
        destination.append(row)


_RECORDS_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        "<table><tr><th>H1</th><th>H2</th></tr><tr><td>a</td><td>b</td></tr></table>",
        [{"H1": "a", "H2": "b"}],
        id="first-row-is-header",
    ),
    pytest.param(
        "<table>"
        "<thead><tr><th>name</th><th>score</th></tr></thead>"
        "<tbody><tr><td>ann</td><td>9</td></tr><tr><td>bob</td><td>7</td></tr></tbody>"
        "</table>",
        [{"name": "ann", "score": "9"}, {"name": "bob", "score": "7"}],
        id="thead-keys-tbody",
    ),
    pytest.param(
        "<table><tr><th>a</th><th>b</th></tr><tr><td rowspan=2>x</td><td>1</td></tr><tr><td>2</td></tr></table>",
        [{"a": "x", "b": "1"}, {"a": "x", "b": "2"}],
        id="spans-resolved-before-keying",
    ),
    pytest.param(
        "<table><tr><th>k</th><th>k</th></tr><tr><td>1</td><td>2</td></tr></table>",
        [{"k": "2"}],
        id="duplicate-header-keeps-rightmost",
    ),
    pytest.param("<table></table>", [], id="empty-table-yields-no-records"),
    pytest.param("<table><tr><th>H1</th><th>H2</th></tr></table>", [], id="header-only-yields-no-records"),
    pytest.param("<table><tr></tr><tr></tr><tr></tr></table>", [{}, {}], id="rows-without-cells-yield-empty-records"),
]


@pytest.mark.parametrize(("html", "expected"), _RECORDS_CASES)
def test_records(records: Callable[[str], list[dict[str, str]]], html: str, expected: list[dict[str, str]]) -> None:
    assert records(html) == expected


_DOCUMENT_TABLES_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        "<table><tr><td>a</td></tr></table><p>x</p><table><tr><td>b</td><td>c</td></tr></table>",
        [[["a"]], [["b", "c"]]],
        id="every-table-on-the-page",
    ),
    pytest.param("<p>no tables here</p>", [], id="no-tables-yields-empty-list"),
    pytest.param(
        "<table><tr><td>outer<table><tr><td>inner</td></tr></table></td></tr></table>",
        [[["outerinner"]], [["inner"]]],
        id="nested-table-is-its-own-entry",
    ),
]


@pytest.mark.parametrize(("html", "expected"), _DOCUMENT_TABLES_CASES)
def test_document_tables(html: str, expected: list[list[list[str]]]) -> None:
    assert parse(html).tables() == expected


def test_many_tables_grow_the_snapshot() -> None:
    # turbohtml_node_tables starts at 4 grid slots; >4 tables exercise its regrow.
    markup = "".join(f"<table><tr><td>{index}</td></tr></table>" for index in range(7))
    assert parse(markup).tables() == [[[str(index)]] for index in range(7)]


def test_nested_table_rows_belong_to_the_inner_table() -> None:
    outer = parse_fragment(
        "<table><tr><td>outer<table><tr><td>inner</td></tr></table></td></tr></table>",
    ).find("table")
    assert isinstance(outer, Element)
    assert outer.rows() == [["outerinner"]]


def test_rows_of_a_table_in_a_caption_belong_to_that_table(rows: Callable[[str], list[list[str]]]) -> None:
    # a cell hides the tables inside it from the row walk; a caption is the one place a table sits outside every cell
    assert rows("<table><caption><table><tr><td>inner</table></caption><tr><td>outer</table>") == [["outer"]]


def test_tables_called_on_a_table_returns_only_its_nested_tables() -> None:
    outer = parse_fragment("<table><tr><td><table><tr><td>inner</td></tr></table></td></tr></table>").find("table")
    assert isinstance(outer, Element)
    assert outer.tables() == [[["inner"]]]


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        # <tr> and <td> do not break out of SVG or MathML content, so they nest there instead of closing each other
        pytest.param("<table><tr><td>a<svg><tr><td>b<tr><td>c</svg><td>d</table>", [["abc", "d"]], id="svg"),
        pytest.param("<table><tr><th>a<math><tr><th>b<tr><td>c</math><td>d</table>", [["abc", "d"]], id="math"),
        pytest.param("<table><tr><td>a<template><tr><td>b</template><td>c</table>", [["ab", "c"]], id="template"),
        pytest.param("<table><tr><td>a<svg><tr><td>b</svg><tr><td>c</table>", [["ab"], ["c"]], id="later-row"),
    ],
)
def test_rows_inside_a_cell_are_cell_content(
    rows: Callable[[str], list[list[str]]], html: str, expected: list[list[str]]
) -> None:
    assert rows(html) == expected
    assert parse(html).tables() == [expected]


def test_records_inside_a_cell_are_cell_content(records: Callable[[str], list[dict[str, str]]]) -> None:
    assert records("<table><tr><th>h<tr><td>a<svg><tr><td>b<tr><td>c</svg></table>") == [{"h": "abc"}]


def test_nested_tables_up_to_the_text_limit_are_kept() -> None:
    # the two outermost tables are not charged; the 100 inside them repeat exactly the 16,000,000 characters allowed
    text: Final[str] = "x" * 160_000
    assert parse(f"{'<table><tr><td>' * 102}{text}").tables() == [[[text]]] * 102


def test_nested_tables_beyond_the_text_limit_raise(nested_past_text_limit: Node) -> None:
    with pytest.raises(ValueError, match="nested tables repeat more than 16000000 characters of cell text"):
        nested_past_text_limit.tables()


def test_nested_tables_past_the_text_limit_are_read_one_at_a_time(nested_past_text_limit: Node) -> None:
    # one table's cells never overlap, so reading the tables one at a time is not limited
    assert [len(table.rows()) for table in nested_past_text_limit.select("table")] == [1] * 102


def test_tables_that_are_not_nested_are_not_charged_for_text() -> None:
    text: Final[str] = "x" * 8_000_001
    nested: Final[str] = "<table><tr><td><table><tr><td>y</table></table>"
    flat: Final[str] = f"<table><tr><td>{text}</table>"
    assert parse(f"{nested}{flat}{flat}<div>{nested}</div>").tables() == [
        [["y"]],
        [["y"]],
        [[text]],
        [[text]],
        [["y"]],
        [["y"]],
    ]


def test_tables_called_inside_a_table_does_not_count_it_as_enclosing() -> None:
    # the table holding the cell is not an enclosing table of this call, so only 99 tables are charged
    text: Final[str] = "x" * 160_001
    cell: Final[Element] = parse(f"<table><tr><td>{'<table><tr><td>' * 101}{text}").select("td")[0]
    assert cell.tables() == [[[text]]] * 101


def test_tables_nested_inside_one_table_are_not_charged() -> None:
    # tables nested in exactly one other table are disjoint, so their combined text is not limited
    cell: Final[str] = "x" * 100_000
    inner: Final[str] = f"<table><tr><td>{cell}</table>"
    assert parse(f"<table><tr><td>{inner * 170}</table>").tables()[1:] == [[[cell]]] * 170


@pytest.fixture
def non_table_div() -> Element:
    # A ``<div>`` wrapping a table, the wrong receiver for rows()/records().
    div = parse_fragment("<div><table><tr><td>a</td></tr></table></div>", "body").find("div")
    assert isinstance(div, Element)
    return div


@pytest.fixture
def nested_past_text_limit() -> Node:
    return parse(f"{'<table><tr><td>' * 102}{'x' * 160_001}")


def test_rows_on_a_non_table_raises_type_error(non_table_div: Element) -> None:
    with pytest.raises(TypeError, match="rows can only be called on a table element"):
        non_table_div.rows()


def test_records_on_a_non_table_raises_type_error(non_table_div: Element) -> None:
    with pytest.raises(TypeError, match="records can only be called on a table element"):
        non_table_div.records()


def test_padding_up_to_the_spare_slot_limit_is_kept(rows: Callable[[str], list[list[str]]]) -> None:
    # 2,000 cells pay for their own slots; padding 2,000 empty rows to that width adds exactly the 4,000,000 allowed.
    grid: Final[list[list[str]]] = rows(f"<table><tr>{'<td>x' * 2000}{'<tr>' * 2000}</table>")
    assert grid == [["x"] * 2000, *[[""] * 2000] * 2000]


_SPARE_SLOT_LIMIT_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        f"<table>{''.join(f'<tr><td colspan={width}><td colspan=1000 rowspan=0>' for width in range(100, 0, -1))}",
        id="overlap",
    ),
    pytest.param(f"<table><tr>{'<td>x' * 2000}{'<tr>' * 2001}</table>", id="padding"),
    pytest.param(f"<table><tr>{'<td colspan=1000>x' * 5}{'<tr>' * 1000}</table>", id="colspan-padding"),
    pytest.param(f"<table><tr>{'<td colspan=1000 rowspan=0>x' * 5}{'<tr>' * 1000}</table>", id="spans"),
    pytest.param(f"<table><tr>{'<td>x' * 2000}<td rowspan=0>y{'<tr>' * 2000}</table>", id="far-right-rowspan"),
]
_SPARE_SLOT_LIMIT_MESSAGE: Final[str] = "table spans and row padding add more than 4000000 cells to the grid"


@pytest.mark.parametrize("html", _SPARE_SLOT_LIMIT_CASES)
@pytest.mark.parametrize("read", [pytest.param(Element.rows, id="rows"), pytest.param(Element.records, id="records")])
def test_table_beyond_the_spare_slot_limit_raises(html: str, read: Callable[[Element], object]) -> None:
    with pytest.raises(ValueError, match=_SPARE_SLOT_LIMIT_MESSAGE):
        read(parse(html).select("table")[0])


@pytest.mark.parametrize("html", _SPARE_SLOT_LIMIT_CASES)
def test_document_beyond_the_spare_slot_limit_raises(html: str) -> None:
    with pytest.raises(ValueError, match=_SPARE_SLOT_LIMIT_MESSAGE):
        parse(html).tables()


def test_tables_share_one_spare_slot_limit() -> None:
    table: Final[str] = f"<table><tr>{'<td colspan=1000 rowspan=0>x' * 3}{'<tr>' * 999}</table>"
    assert [(len(grid), len(grid[0])) for grid in parse(table).tables()] == [(1000, 3000)]
    with pytest.raises(ValueError, match=_SPARE_SLOT_LIMIT_MESSAGE):
        parse(table * 2).tables()


@pytest.mark.parametrize(
    "text", [pytest.param("x" * 4096, id="long"), pytest.param("é猫😀", id="wide"), pytest.param("", id="empty")]
)
def test_table_span_snapshot_survives_tree_mutation(text: str) -> None:
    document: Final[Document] = parse(f"<table><tr><td rowspan=2 colspan=3> {text} </td></tr><tr></tr></table>")
    table: Final[Element] = document.select("table")[0]
    result: Final[list[list[str]]] = table.rows()
    document.select("td")[0].text = "changed"
    assert result == [[text] * 3, [text] * 3]


def test_table_span_rows_are_independent() -> None:
    result: Final[list[list[str]]] = (
        parse("<table><tr><td rowspan=2 colspan=2>x</td></tr><tr></tr></table>").select("table")[0].rows()
    )
    result[0][0] = "changed"
    assert result == [["changed", "x"], ["x", "x"]]


@pytest.mark.parametrize(
    ("case", "columns", "size", "tables"),
    [pytest.param(0, 128, 69_000, 1, id="large-span"), pytest.param(1, 1, 16, 80, id="ordinary")],
)
def test_table_span_rows_benchmark(case: int, columns: int, size: int, tables: int) -> None:
    source: Final[str] = cast("tuple[str, str]", INPUTS["tables-spans"]()[case][1])[1]
    assert parse(source).tables() == [[["header"] * columns, ["x" * size] * columns]] * tables


def test_table_span_records_benchmark() -> None:
    source: Final[str] = cast("tuple[str, str]", INPUTS["tables-spans"]()[2][1])[1]
    assert parse(source).select("table")[0].records() == [{"header": "x" * 68_500}]


def test_records_with_equal_long_headers() -> None:
    header = "x" * 40_000
    table = parse(f"<table><tr><th>{header}<th>{header}<tr><td>first<td>last</table>").find("table")
    assert table is not None
    assert table.records() == [{header: "last"}]


def test_records_with_equal_long_headers_do_not_rescan_each_row() -> None:
    header = "x" * 100_000
    rows = "<tr><td>first<td>last" * 20_000
    equal = parse(f"<table><tr><th>{header}<th>{header}{rows}</table>").find("table")
    distinct = parse(f"<table><tr><th>{header}<th>{header[:-1]}y{rows}</table>").find("table")
    assert equal is not None
    assert distinct is not None

    # wall time, since Windows counts process time in 15.6 ms ticks and the control finishes inside one
    def elapsed(table: Element) -> int:
        start = time.perf_counter_ns()
        records = table.records()
        duration = time.perf_counter_ns() - start
        assert len(records) == 20_000
        assert records[0][header] == ("last" if table is equal else "first")
        return duration

    # the fastest of several runs: a loaded machine only ever adds time, and a rescan slows every run
    control = min(elapsed(distinct) for _ in range(5))
    repeated = min(elapsed(equal) for _ in range(5))
    assert repeated <= control * 2.5


@pytest.mark.parametrize(
    ("case", "columns", "size", "tables"),
    [pytest.param(0, 128, 69_000, 1, id="large-span"), pytest.param(1, 1, 16, 80, id="ordinary")],
)
@pytest.mark.oracle
def test_table_span_header_rows_differ(case: int, columns: int, size: int, tables: int) -> None:
    pandas: Final[ModuleType] = pytest.importorskip("pandas")
    source: Final[str] = cast("tuple[str, str]", INPUTS["tables-spans"]()[case][1])[1]
    assert (
        parse(source).tables(),
        [frame.to_numpy().tolist() for frame in pandas.read_html(io.StringIO(source))],
    ) == (
        [[["header"] * columns, ["x" * size] * columns]] * tables,
        [[["x" * size] * columns]] * tables,
    )


@pytest.mark.oracle
def test_table_span_duplicate_headers_differ() -> None:
    pandas: Final[ModuleType] = pytest.importorskip("pandas")
    source: Final[str] = cast("tuple[str, str]", INPUTS["tables-spans"]()[2][1])[1]
    assert (
        parse(source).select("table")[0].records(),
        pandas.read_html(io.StringIO(source), header=0)[0].to_dict("records"),
    ) == (
        [{"header": "x" * 68_500}],
        [{"header" if index == 0 else f"header.{index}": "x" * 68_500 for index in range(128)}],
    )
