from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import parse_xml
from turbohtml._html import schema_compile, schema_scope, schema_validate, xslt_compile

if TYPE_CHECKING:
    from collections.abc import Callable

_SHEET: Final[str] = (
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    '<xsl:template match="/">x</xsl:template></xsl:stylesheet>'
)


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(lambda: 5, id="int"),
        pytest.param(lambda: xslt_compile(parse_xml(_SHEET), None, 1000), id="stylesheet"),
    ],
)
def test_validate_rejects_what_is_not_a_compiled_schema(schema: Callable[[], object]) -> None:
    with pytest.raises(TypeError, match="schema must be a compiled schema from _schema_compile"):
        schema_validate(schema(), parse_xml("<r/>"))


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param((5,), "base_url must be a str, an os.PathLike or None, not int", id="base_url"),
        pytest.param((None, b"/x"), "include_root must be a str, an os.PathLike or None, not bytes", id="include_root"),
    ],
)
def test_compile_rejects_resource_options_of_another_type(
    arguments: tuple[int] | tuple[None, bytes], message: str
) -> None:
    with pytest.raises(TypeError, match=message):
        schema_compile(1, '<empty xmlns="http://relaxng.org/ns/structure/1.0"/>', *arguments)  # ty: ignore[invalid-argument-type]  # wrong type on purpose


@pytest.mark.parametrize(
    "node",
    [pytest.param(lambda: 5, id="int"), pytest.param(lambda: parse_xml("<r/>"), id="document")],
)
def test_schema_scope_takes_only_an_element(node: Callable[[], object]) -> None:
    with pytest.raises(TypeError, match=r"^_schema_scope takes an Element$"):
        schema_scope(node())  # ty: ignore[invalid-argument-type]  # wrong type on purpose
