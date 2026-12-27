from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import CData, Element, Html, Text, parse_xml
from turbohtml.etree import ElementView, strip_elements

if TYPE_CHECKING:
    from collections.abc import Callable

    from turbohtml import Document

# the DOM makes a CDATA section a kind of Text, so textContent and every text accessor read its characters
_MIXED: Final[str] = "<r>a<![CDATA[b]]>c<s><![CDATA[ d ]]></s><![CDATA[e]]></r>"
_ACROSS_SECTIONS: Final[re.Pattern[str]] = re.compile(r"c d")
_EITHER_ELEMENT: Final[re.Pattern[str]] = re.compile(r"^(abc d e| d )$")


@pytest.mark.parametrize(
    ("read", "expected"),
    [
        pytest.param(lambda root: root.text, "abc d e", id="text"),
        pytest.param(lambda root: root.children[1].text, "b", id="section-text"),
        pytest.param(lambda root: list(root.strings), ["a", "b", "c", " d ", "e"], id="strings"),
        pytest.param(lambda root: list(root.stripped_strings), ["a", "b", "c", "d", "e"], id="stripped-strings"),
        pytest.param(lambda root: ElementView(root).text, "abc", id="etree-text"),
        pytest.param(lambda root: ElementView(root)[0].tail, "e", id="etree-tail"),
        pytest.param(lambda root: ElementView(root).text_content(), "abc d e", id="etree-text-content"),
        pytest.param(lambda root: list(ElementView(root).itertext()), ["abc", " d ", "e"], id="etree-itertext"),
    ],
)
def test_text_accessors_read_cdata(
    read: Callable[[Element], str | list[str] | None], expected: str | list[str]
) -> None:
    root = parse_xml(_MIXED).root
    assert isinstance(root, Element)
    assert read(root) == expected


@pytest.mark.parametrize(
    ("find", "expected"),
    [
        pytest.param(lambda document: document.find_all(text="abc d e"), ["r"], id="text"),
        pytest.param(lambda document: document.find_all(text=" d "), ["s"], id="nested-text"),
        pytest.param(lambda document: document.find_all(text=_ACROSS_SECTIONS), ["r"], id="regex"),
        pytest.param(lambda document: document.find_all(text=_EITHER_ELEMENT), ["r", "s"], id="spans"),
    ],
)
def test_find_text_reads_cdata(find: Callable[[Document], list[Element]], expected: list[str]) -> None:
    assert [node.tag for node in find(parse_xml(_MIXED))] == expected


def test_etree_text_assignment_replaces_the_sections() -> None:
    root = parse_xml(_MIXED).root
    assert isinstance(root, Element)
    ElementView(root).text = "z"
    assert root.serialize(Html(xml=True)) == "<r>z<s><![CDATA[ d ]]></s><![CDATA[e]]></r>"


def test_etree_strip_elements_takes_a_section_tail() -> None:
    root = parse_xml(_MIXED).root
    assert isinstance(root, Element)
    strip_elements(ElementView(root), "s", with_tail=True)
    assert root.serialize(Html(xml=True)) == "<r>a<![CDATA[b]]>c</r>"


def test_section_built_in_the_dom_reads_as_text() -> None:
    root = parse_xml("<r>a</r>").root
    assert isinstance(root, Element)
    root.append(CData("b"))
    assert (root.text, list(root.strings)) == ("ab", ["a", "b"])


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: parse_xml("<r>a<![CDATA[]]>b<![CDATA[]]></r>").root, id="parsed"),
        pytest.param(lambda: Element("r", children=[Text("a"), CData(""), Text("b"), CData("")]), id="built"),
    ],
)
def test_strings_skip_an_empty_section(build: Callable[[], Element | None]) -> None:
    root = build()
    assert isinstance(root, Element)
    assert list(root.strings) == ["a", "b"]
