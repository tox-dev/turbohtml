from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

import pytest

from turbohtml import parse, parse_xml
from turbohtml._html import schema_compile, xslt_compile, xslt_resolve_imports, xslt_transform

if TYPE_CHECKING:
    from collections.abc import Callable

    from turbohtml import Node

_SHEET: Final[str] = (
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    '<xsl:template match="/">x</xsl:template></xsl:stylesheet>'
)


def test_transform_params_must_be_a_dict() -> None:
    sheet = parse_xml(_SHEET)
    with pytest.raises(TypeError, match="dict or None"):
        xslt_transform(sheet, parse_xml("<r/>"), ["not", "a", "dict"])  # ty: ignore[invalid-argument-type]  # wrong type on purpose


def test_transform_missing_arguments_raise() -> None:
    with pytest.raises(TypeError):
        xslt_transform()  # ty: ignore[missing-argument]  # too few args on purpose


@pytest.mark.parametrize(
    ("imports", "message"),
    [
        pytest.param(5, "imports must be a list of parsed stylesheets or None, not int", id="int"),
        pytest.param((), "imports must be a list of parsed stylesheets or None, not tuple", id="tuple"),
        pytest.param("x", "imports must be a list of parsed stylesheets or None, not str", id="str"),
        pytest.param([5], "imports must hold parsed Nodes, not int", id="int-member"),
        pytest.param([parse_xml(_SHEET), "x"], "imports must hold parsed Nodes, not str", id="later-str-member"),
    ],
)
def test_compile_rejects_imports_of_another_type(
    imports: int | tuple[()] | str | list[int | str | Node], message: str
) -> None:
    with pytest.raises(TypeError, match=message):
        xslt_compile(parse_xml(_SHEET), cast("list[Node]", imports), 1000)


def test_compile_reads_a_list_of_imports() -> None:
    compiled = xslt_compile(parse_xml(_SHEET), [parse_xml(_SHEET)], 1000)
    assert xslt_transform(compiled, parse_xml("<r/>")) == '<?xml version="1.0"?>\nx'


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda: xslt_compile(cast("Node", 5), None, 1000), id="compile"),
        pytest.param(lambda: xslt_resolve_imports(cast("Node", 5)), id="resolve-imports"),
    ],
)
def test_stylesheet_of_another_type_names_the_argument(call: Callable[[], object]) -> None:
    with pytest.raises(TypeError, match="stylesheet must be a parsed Node, not int"):
        call()


@pytest.mark.parametrize(
    "compiled",
    [
        pytest.param(lambda: 5, id="int"),
        pytest.param(
            lambda: schema_compile(0, '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'), id="schema"
        ),
    ],
)
def test_transform_rejects_what_is_not_a_compiled_stylesheet(compiled: Callable[[], object]) -> None:
    with pytest.raises(TypeError, match="expected a compiled Transform"):
        xslt_transform(compiled(), parse("<p>x</p>"))


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param((5,), "base_url must be a str, an os.PathLike or None, not int", id="base_url"),
        pytest.param((None, True, 5), "import_root must be a str, an os.PathLike or None, not int", id="import_root"),
    ],
)
def test_resolve_imports_rejects_resource_options_of_another_type(
    arguments: tuple[int] | tuple[None, bool, int], message: str
) -> None:
    with pytest.raises(TypeError, match=message):
        xslt_resolve_imports(parse_xml(_SHEET), *arguments)  # ty: ignore[invalid-argument-type]  # wrong type on purpose
