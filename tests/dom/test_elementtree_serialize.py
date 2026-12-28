from __future__ import annotations

import codecs
from typing import TYPE_CHECKING, Final, cast

import pytest

from turbohtml import CData
from turbohtml.etree import Element, ElementView, fragment_fromstring, fromstring, tostring

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.mark.parametrize(
    ("encoding", "with_tail", "expected"),
    [
        pytest.param(None, True, b"<p>caf&#233;</p>tail", id="ascii"),
        pytest.param("utf-8", True, b"<p>caf\xc3\xa9</p>tail", id="utf8"),
        pytest.param("unicode", False, "<p>café</p>", id="without-tail"),
        pytest.param(str, True, "<p>café</p>tail", id="string-type"),
    ],
)
def test_element_tree_serialization_encoding(
    encoding: str | type[str] | None, expected: str | bytes, *, with_tail: bool
) -> None:
    tree: Final[ElementView] = fragment_fromstring("<p>café</p>tail")
    assert tostring(tree, encoding=encoding, with_tail=with_tail) == expected


def test_element_tree_iso_2022_text_writes_shift_codes_as_references() -> None:
    # as bytes they would switch the reader's decoder state; "xmlcharrefreplace" spells what the codec cannot encode
    tree: Final[ElementView] = fragment_fromstring("<p>\x0e\x0f\x1b</p>")
    assert tostring(tree, encoding="iso-2022-jp", method="text") == b"&#14;&#15;&#27;"
    assert tostring(tree, encoding="shift_jis", method="text") == b"\x0e\x0f\x1b"


def test_element_tree_writes_shift_codes_as_references_under_a_renamed_iso_2022_codec() -> None:
    info: Final[codecs.CodecInfo] = codecs.lookup("iso2022_jp")
    search = {"turbohtml_renamed_iso_etree": codecs.CodecInfo(info.encode, info.decode, name="renamed")}.get
    codecs.register(search)
    try:
        tree: Final[ElementView] = fragment_fromstring("<p>\x0e\x0f\x1b</p>")
        assert tostring(tree, encoding="turbohtml_renamed_iso_etree", method="text") == b"&#14;&#15;&#27;"
    finally:
        codecs.unregister(search)


@pytest.mark.parametrize(
    ("tree", "expected"),
    [
        pytest.param(lambda: Element("p"), b"<p/>", id="detached"),
        pytest.param(
            lambda: fromstring("<svg><foreignObject><p>x</p></foreignObject></svg>"),
            b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><p xmlns="">x</p></foreignObject></svg>',
            id="below-foreign",
        ),
    ],
)
def test_element_tree_xml_writes_html_elements_in_no_namespace(
    tree: Callable[[], ElementView], expected: bytes
) -> None:
    # the view's contract is lxml.html's, whose HTML elements have no namespace: its tag is the bare name
    assert tostring(tree()) == expected


def test_element_tree_rejects_non_string_encoding() -> None:
    with pytest.raises(TypeError):
        tostring(Element("p"), encoding=cast("str", 42))


def test_element_tree_own_text_excludes_descendant_text() -> None:
    tree: Final[ElementView] = fromstring("<div><p>child</p></div>")
    assert (tree.text, tree[0].text) == (None, "child")


def test_element_tree_xml_serialization_drops_characters_xml_cannot_hold_in_cdata() -> None:
    tree: Final[ElementView] = fromstring("<p>x</p>")
    tree.node.append(CData("a\x01b\ud800c"))
    assert tostring(tree) == b"<p>x<![CDATA[abc]]></p>"
