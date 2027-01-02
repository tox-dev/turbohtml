from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

import pytest

from turbohtml import Element, parse, parse_xml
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


def _extracted_child() -> Element:
    taken = parse_xml('<r xmlns:a="urn:a"><s xmlns:b="urn:b"><t/></s></r>').select_one("s")
    assert taken is not None
    taken.extract()
    return cast("Element", taken.children[0])


def _built_in_html_tree() -> Element:
    body = parse("<body></body>").select_one("body")
    assert body is not None
    body.append(Element("x", {"xmlns:c": "urn:c"}, children=[Element("y")]))
    return cast("Element", cast("Element", body.children[0]).children[0])


def _nested(markup: str) -> Callable[[], Element]:
    def build() -> Element:
        element = parse_xml(markup).select_one("t")
        assert element is not None
        return element

    return build


@pytest.mark.parametrize(
    ("element", "expected"),
    [
        pytest.param(
            _nested('<r xmlns:a="urn:r"><s xmlns:a="urn:s"><t/></s></r>'), [("xmlns:a", "urn:s")], id="nearest"
        ),
        pytest.param(_nested('<r xmlns:a="urn:r"><t xmlns:a="urn:t"/></r>'), [], id="own"),
        pytest.param(_extracted_child, [("xmlns:b", "urn:b")], id="extracted"),
        pytest.param(_built_in_html_tree, [("xmlns:c", "urn:c")], id="built-in-html-tree"),
        pytest.param(lambda: cast("Element", parse("<div xmlns:d><p></p></div>").select_one("p")), [], id="valueless"),
    ],
)
def test_schema_scope_lists_the_declarations_the_start_tag_lacks(
    element: Callable[[], Element], expected: list[tuple[str, str]]
) -> None:
    assert schema_scope(element()) == expected
