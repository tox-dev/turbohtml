from __future__ import annotations

import pytest

from turbohtml import parse_xml
from turbohtml.transform import Transform


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("count(/node())", 2.0, id="count"),
        pytest.param("count(/child::node())", 2.0, id="child-axis"),
        pytest.param("name(/node()[2])", "r", id="position"),
        pytest.param("name(/node()[last()])", "r", id="last"),
        pytest.param("count(/r/preceding-sibling::node())", 1.0, id="preceding-sibling"),
        pytest.param("count(/comment()/following-sibling::node())", 1.0, id="following-sibling"),
    ],
)
def test_xpath_root_has_no_doctype_node(expression: str, expected: str | float) -> None:
    assert parse_xml("<!DOCTYPE r><!--c--><r/>").xpath(expression) == expected


@pytest.mark.parametrize(
    "root",
    [
        pytest.param("", id="built-in-rule"),
        pytest.param('<xsl:template match="/"><xsl:apply-templates/></xsl:template>', id="apply-templates-children"),
    ],
)
def test_transform_root_positions_skip_the_doctype(root: str) -> None:
    sheet = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:output method="text"/>'
        f'{root}<xsl:template match="*"><xsl:value-of select="position()"/>/<xsl:value-of select="last()"/>'
        "</xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(parse_xml("<!DOCTYPE r><!--c--><r/>")) == "2/2"
