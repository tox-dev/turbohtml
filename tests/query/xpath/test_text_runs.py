from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from turbohtml import CData, Element, Text, XPathString, parse_xml

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import SimpleNamespace

    from turbohtml import Node


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("string(/r)", "abcxpqwy", id="element-string-value"),
        pytest.param("string(/)", "abcxpqwy", id="root-string-value"),
        pytest.param("normalize-space(/r)", "abcxpqwy", id="normalize-space"),
        pytest.param("contains(/r, 'abcx')", True, id="contains"),
        pytest.param("count(/r/text())", 1.0, id="one-text-node"),
        pytest.param("/r/text()", ["abc"], id="text-run"),
        pytest.param("/r/text() = 'abc'", True, id="compare-run"),
        pytest.param("count(/r/node())", 7.0, id="node-test"),
        pytest.param("/r/s/text()", ["x"], id="lone-section"),
        pytest.param("string(/r/s)", "x", id="lone-section-string-value"),
        pytest.param("/r/t/text()", ["pq"], id="adjacent-sections"),
        pytest.param("count(/r/u/node())", 0.0, id="empty-section-is-no-node"),
        pytest.param("count(/r/w/node())", 1.0, id="empty-section-before-an-element"),
        pytest.param("/r/v/text()", ["w"], id="run-starting-empty"),
        pytest.param("/r/z/text()", ["y"], id="run-ending-empty"),
        pytest.param("/r/text()[last()]", ["abc"], id="last"),
        pytest.param("count(/r/text()[2])", 0.0, id="no-second-text-node"),
        pytest.param("string(/r/s/preceding-sibling::text()[1])", "abc", id="preceding-sibling"),
        pytest.param("count(/r/s/preceding-sibling::node())", 1.0, id="preceding-sibling-count"),
        pytest.param("count(//text())", 5.0, id="descendant"),
        pytest.param("count(/r/s/preceding::text())", 1.0, id="preceding"),
        pytest.param("count(/r/text()/following::text())", 4.0, id="following"),
        pytest.param("count(/r/text()/following-sibling::node())", 6.0, id="following-sibling"),
        pytest.param("str:concat(/r/text() | /r/s/text())", "abcx", id="str-concat"),
        pytest.param("str:concat(/r/s)", "x", id="str-concat-element"),
    ],
)
def test_cdata_reads_as_text(expression: str, expected: str | float | list[str]) -> None:
    # XPath 1.0 section 5.7: a CDATA section is character data, adjacent text is one text node, and a text node holds a
    # character, so <u> has no text node and <v>'s starts at an empty section
    document = parse_xml(
        "<r>a<![CDATA[b]]>c<s><![CDATA[x]]></s><t><![CDATA[p]]><![CDATA[q]]></t>"
        "<u><![CDATA[]]></u><w><![CDATA[]]><i/></w><v><![CDATA[]]>w</v><z>y<![CDATA[]]></z></r>"
    )
    assert document.xpath(expression, namespaces={"str": "http://exslt.org/strings"}) == expected


def test_text_run_is_one_smart_string() -> None:
    result = parse_xml("<r>a<![CDATA[b]]>c</r>").xpath("/r/text()", smart_strings=True)
    assert isinstance(result, list)
    (text,) = result
    assert isinstance(text, XPathString)
    parent = text.getparent()
    assert isinstance(parent, Element)
    assert (text, parent.tag, text.is_text) == ("abc", "r", True)


def test_text_run_reaches_an_extension_function() -> None:
    seen: list[Node | str] = []

    def record(_context: SimpleNamespace, nodes: list[Node | str]) -> str:
        seen.extend(nodes)
        return "ok"

    document = parse_xml("<r>a<![CDATA[b]]><i/><![CDATA[c]]></r>")
    assert document.xpath("record(/r/node())", extensions={(None, "record"): record}) == "ok"
    assert [node if isinstance(node, str) else type(node).__name__ for node in seen] == ["ab", "Element", "c"]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("string(.)", "abc", id="string-value"),
        pytest.param("count(preceding-sibling::node())", 0.0, id="no-earlier-member"),
        pytest.param("count(self::text())", 1.0, id="self"),
    ],
)
def test_section_inside_a_run_evaluates_as_the_run(expression: str, expected: str | float) -> None:
    root = parse_xml("<r>a<![CDATA[b]]>c</r>").root
    assert root is not None
    section = root.children[1]
    assert isinstance(section, CData)
    assert section.xpath(expression) == expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("$v", ["abcd"], id="variable"),
        pytest.param("count($v | text())", 2.0, id="union"),
        pytest.param("count($v/self::node())", 1.0, id="self"),
        pytest.param("count($both)", 1.0, id="variable-deduplicated"),
        pytest.param("string(member())", "abcd", id="extension-string-value"),
        pytest.param("count(member() | text())", 2.0, id="extension-union"),
        pytest.param("count(members())", 1.0, id="extension-deduplicated"),
        pytest.param("count(twice())", 2.0, id="extension-repeating-a-node"),
        pytest.param("string(twice())", "d", id="extension-in-document-order"),
    ],
)
def test_section_from_python_enters_as_its_run(expression: str, expected: str | float | list[str]) -> None:
    root = parse_xml("<r>a<![CDATA[b]]>c<![CDATA[d]]><e>d</e><e>abc</e>f</r>").root
    assert isinstance(root, Element)
    first, section = root.children[0], root.children[1]
    later, earlier = root.children[5], root.children[4]

    def member(_context: SimpleNamespace) -> list[Node]:
        return [section]

    def members(_context: SimpleNamespace) -> list[Node]:
        return [section, first, section]

    def twice(_context: SimpleNamespace) -> list[Node]:
        return [later, earlier, later]

    found = root.xpath(
        expression,
        v=section,
        both=[section, first],
        extensions={(None, "member"): member, (None, "members"): members, (None, "twice"): twice},
    )
    assert found == expected


def _strip_italics(root: Element) -> None:
    root.strip_tags("i")


def _append_text(root: Element) -> None:
    root.append(Text("d"))


def _empty_first_text(root: Element) -> None:
    first = root.children[0]
    assert isinstance(first, Text)
    first.data = ""


@pytest.mark.parametrize(
    ("markup", "edit", "expected"),
    [
        pytest.param("<r>a<i>b</i>c</r>", _strip_italics, ["abc"], id="unwrapped-element"),
        pytest.param("<r>a<i/>c</r>", _append_text, ["a", "cd"], id="appended-text"),
        pytest.param("<r>a<i/>c</r>", _empty_first_text, ["c"], id="emptied-text"),
    ],
)
def test_text_left_by_an_edit_reads_as_runs(markup: str, edit: Callable[[Element], None], expected: list[str]) -> None:
    # a parse makes no runs, so the evaluator skips the run checks only until the tree is edited
    root = parse_xml(markup).root
    assert isinstance(root, Element)
    assert root.xpath("string(text()[2])") == "c"
    edit(root)
    assert (root.xpath("text()"), root.xpath("count(node()) - count(*)")) == (expected, float(len(expected)))


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("count(/r/p/text()[grow()])", id="child-text"),
        pytest.param("count(//p/text()[grow()])", id="descendant-path"),
        pytest.param("count(//text()[grow()])", id="descendant-text"),
        pytest.param("count(/r/p/node()[grow()])", id="child-node"),
        pytest.param("count(//text()[lower-case(.) and grow()])", id="after-a-python-built-in"),
    ],
)
def test_text_an_extension_adds_mid_query_reads_as_its_run(expression: str) -> None:
    # the second <p> gains a text node beside its own while the predicate tests the first <p>'s text, so the step
    # chose its text test on a tree with no runs, then walks one
    document = parse_xml("<r><p>a</p><p>b</p></r>")
    later = document.xpath_one("/r/p[2]")
    assert isinstance(later, Element)
    pending: list[Text] = [Text("c")]

    def grow(_context: SimpleNamespace) -> bool:
        later.extend(pending)
        pending.clear()
        return True

    assert document.xpath(expression, extensions={(None, "grow"): grow}) == pytest.approx(2.0)
