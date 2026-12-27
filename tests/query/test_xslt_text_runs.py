from __future__ import annotations

from typing import Final

import pytest

from turbohtml import Html, parse_xml
from turbohtml.transform import Transform

# a text node of three members, one of a lone section and one of two adjacent sections
_MIXED: Final[str] = "<r>a<![CDATA[b]]>c<s><![CDATA[x]]></s><t><![CDATA[p]]><![CDATA[q]]></t></r>"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("", "abcxpq", id="built-in-rules"),
        pytest.param('<xsl:template match="/"><xsl:value-of select="/r"/></xsl:template>', "abcxpq", id="value-of"),
        pytest.param('<xsl:template match="/"><xsl:copy-of select="/r"/></xsl:template>', "abcxpq", id="copy-of"),
        pytest.param(
            '<xsl:template match="text()">[<xsl:value-of select="."/>]</xsl:template>', "[abc][x][pq]", id="text-rule"
        ),
        pytest.param(
            '<xsl:template match="*"><xsl:apply-templates/></xsl:template>'
            '<xsl:template match="text()">[<xsl:value-of select="position()"/><xsl:value-of select="."/>]'
            "</xsl:template>",
            "[1abc][1x][1pq]",
            id="apply-templates-children",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//text()"><xsl:value-of select="position()"/>='
            '<xsl:value-of select="."/>;</xsl:for-each></xsl:template>',
            "1=abc;2=x;3=pq;",
            id="for-each",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="/r/*"><xsl:sort select="."/><xsl:value-of select="."/>'
            "</xsl:for-each></xsl:template>",
            "pqx",
            id="sort",
        ),
        pytest.param(
            '<xsl:key name="k" match="r" use="text()"/><xsl:template match="/">'
            "<xsl:value-of select=\"count(key('k', 'abc'))\"/></xsl:template>",
            "1",
            id="key",
        ),
        pytest.param(
            '<xsl:variable name="v"><xsl:copy-of select="/r/s"/></xsl:variable>'
            '<xsl:template match="/"><xsl:value-of select="$v"/></xsl:template>',
            "x",
            id="fragment-string-value",
        ),
    ],
)
def test_transform_reads_cdata_as_text(body: str, expected: str) -> None:
    assert _transform(_MIXED, body) == expected


def _transform(source: str, body: str, *, method: str = "text") -> str:
    sheet = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:output method="{method}" omit-xml-declaration="yes"/>{body}</xsl:stylesheet>'
    )
    return Transform(sheet)(parse_xml(source))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<xsl:template match="@*|node()"><xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy>'
            "</xsl:template>",
            "<r>abc<s>x</s><t>pq</t></r>",
            id="identity",
        ),
        pytest.param(
            '<xsl:template match="/"><o><xsl:copy-of select="//text()"/></o></xsl:template>',
            "<o>abcxpq</o>",
            id="copy-of",
        ),
        pytest.param(
            '<xsl:template match="/"><o><xsl:for-each select="//text()"><xsl:copy/>|</xsl:for-each></o></xsl:template>',
            "<o>abc|x|pq|</o>",
            id="copy",
        ),
    ],
)
def test_transform_copies_a_text_run_as_one_text_node(body: str, expected: str) -> None:
    assert _transform(_MIXED, body, method="xml") == expected


def test_transform_copies_a_text_run_under_a_default_namespace() -> None:
    body = '<xsl:template match="/"><o xmlns="urn:o"><xsl:copy-of select="/r/node()"/></o></xsl:template>'
    expected = '<o xmlns="urn:o">ab<!--c--></o>'
    assert _transform("<r>a<![CDATA[b]]><!--c--></r>", body, method="xml") == expected


@pytest.mark.parametrize(
    "number",
    [
        pytest.param("<xsl:number/>", id="default-count"),
        pytest.param('<xsl:number count="text()"/>', id="count-pattern"),
        pytest.param('<xsl:number level="any"/>', id="any-level"),
    ],
)
def test_transform_numbers_text_runs_once(number: str) -> None:
    body = f'<xsl:template match="/"><xsl:for-each select="//text()">{number},</xsl:for-each></xsl:template>'
    assert _transform("<r><![CDATA[a]]><i/>b<![CDATA[c]]><i/>d</r>", body) == "1,2,3,"


def test_strip_space_tests_the_whole_run() -> None:
    source = parse_xml("<r><a> <![CDATA[ ]]> </a><b> <![CDATA[x]]> </b></r>")
    sheet = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output omit-xml-declaration="yes"/><xsl:strip-space elements="*"/>'
        '<xsl:template match="/"><xsl:copy-of select="/r"/>|<xsl:value-of select="count(//text())"/></xsl:template>'
        "</xsl:stylesheet>"
    )
    assert Transform(sheet)(source) == "<r><a/><b> <![CDATA[x]]> </b></r>|1"
    assert source.serialize(Html(xml=True)) == "<r><a> <![CDATA[ ]]> </a><b> <![CDATA[x]]> </b></r>"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("<xsl:text><![CDATA[<x>]]></xsl:text>", "<x>", id="text-instruction"),
        pytest.param("<xsl:text>a<![CDATA[b]]>c</xsl:text>", "abc", id="text-instruction-run"),
        pytest.param("<o> <![CDATA[y]]> </o>", " y ", id="spaces-around-a-section"),
        pytest.param("<o><i/> <![CDATA[y]]><i/></o>", " y", id="space-before-a-section"),
        pytest.param("<o> <![CDATA[ ]]> </o>", "", id="blank-run"),
        pytest.param("<o><![CDATA[ ]]></o>", "", id="blank-section"),
        pytest.param("<o><i/> <![CDATA[ ]]><i/></o>", "", id="blank-run-before-an-element"),
        pytest.param('<o xml:space="preserve"> <![CDATA[ ]]> </o>', "   ", id="preserved-blank-run"),
        pytest.param("<xsl:text> <![CDATA[ ]]> </xsl:text>", "   ", id="blank-text-instruction"),
    ],
)
def test_stylesheet_reads_cdata_as_text(content: str, expected: str) -> None:
    assert _transform("<r/>", f'<xsl:template match="/">{content}</xsl:template>') == expected


def test_attribute_value_keeps_a_copied_section() -> None:
    body = (
        '<xsl:template match="/"><o><xsl:attribute name="a"><xsl:copy-of select="/r"/></xsl:attribute></o>'
        "</xsl:template>"
    )
    assert _transform("<r>a<s><![CDATA[b]]></s></r>", body, method="xml") == '<o a="ab"/>'
