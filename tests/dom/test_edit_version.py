from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import Comment, Document, Element, Markdown, Range, Text, parse, parse_xml
from turbohtml.clean import collapse_whitespace_node, linkify_node, strip_comments_node
from turbohtml.etree import ElementView
from turbohtml.transform import Transform

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import SimpleNamespace

    _Edit = Callable[[Document], object]
    _Walk = Callable[[Document, _Edit], str]

# the padding makes serialize_iter stream more than one chunk, so the edit lands between two of them
_SOURCE: Final[str] = (
    "<div><p>a<b>z</b>t</p><section> lead   spaced <!--c--></section><ul><li>x</li><li>y</li></ul><em>w</em>"
    f" see http://a.test/x <span></span></div>{''.join(f'<p>pad{index:04d}</p>' for index in range(1500))}"
)
_STRIP_SPACE: Final[str] = (
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:strip-space elements="*"/>'
    '<xsl:template match="/"><xsl:value-of select="count(//text())"/></xsl:template></xsl:stylesheet>'
)


def _one(document: Document, selector: str) -> Element:
    element = document.select_one(selector)
    assert element is not None
    return element


def _first_text(document: Document, selector: str) -> Text:
    text = _one(document, selector).children[0]
    assert isinstance(text, Text)
    return text


def _set_text_data(document: Document) -> None:
    _first_text(document, "li").data = "changed"


def _set_comment_data(document: Document) -> None:
    comment = _one(document, "section").children[1]
    assert isinstance(comment, Comment)
    comment.data = "changed"


def _delete_text(document: Document) -> None:
    text = _first_text(document, "li")
    selection = Range(text)
    selection.set_end(text, 1)
    selection.delete_contents()


def _split_text(document: Document) -> None:
    Range(_first_text(document, "p"), 1).insert_node(Element("q"))


def _rename(document: Document) -> None:
    _one(document, "em").tag = "strong"


def _set_tail(document: Document) -> None:
    ElementView(_one(document, "em")).tail = "changed"


_EDITS: Final[list[pytest.ParameterSet]] = [
    pytest.param(lambda document: _one(document, "ul").append(Element("li")), id="insert"),
    pytest.param(lambda document: _one(document, "ul").extract(), id="remove"),
    pytest.param(lambda document: _one(document, "span").append(_one(document, "em")), id="move"),
    pytest.param(lambda document: _one(document, "ul").replace_with(Text("x")), id="replace"),
    pytest.param(lambda document: _one(document, "ul").set_inner_html("<li>q</li>"), id="set-inner-html"),
    pytest.param(lambda document: _one(document, "ul").insert_adjacent_html("afterend", "<i>q</i>"), id="adjacent"),
    pytest.param(lambda document: _one(document, "section").normalize(), id="normalize"),
    pytest.param(_set_text_data, id="text-data"),
    pytest.param(_set_comment_data, id="comment-data"),
    pytest.param(_delete_text, id="range-delete-text"),
    pytest.param(_split_text, id="range-split-text"),
    pytest.param(_rename, id="rename"),
    pytest.param(lambda document: _one(document, "span").attach_shadow(), id="attach-shadow"),
    pytest.param(linkify_node, id="linkify-node"),
    pytest.param(strip_comments_node, id="strip-comments-node"),
    pytest.param(collapse_whitespace_node, id="collapse-whitespace-node"),
    pytest.param(_set_tail, id="etree-tail"),
    pytest.param(lambda document: ElementView(_one(document, "em")).drop_tag(), id="etree-drop-tag"),
]


def _to_markdown(document: Document, edit: _Edit) -> str:
    def convert(_element: Element, content: str) -> str:
        edit(document)
        return content

    return document.to_markdown(Markdown(converters={"b": convert}))


def _serialize_iter(document: Document, edit: _Edit) -> str:
    walk = document.serialize_iter()
    first = next(walk)
    edit(document)
    return first + "".join(walk)


def _xpath_preceding(document: Document, edit: _Edit) -> str:
    def change(_context: SimpleNamespace) -> bool:
        edit(document)
        return True

    return repr(document.xpath("//li/preceding::li[1][change()]", extensions={(None, "change"): change}))


@pytest.mark.parametrize(
    ("walk", "message"),
    [
        pytest.param(_to_markdown, "to_markdown converter modified the tree", id="to-markdown"),
        pytest.param(_serialize_iter, "the tree changed while serialize_iter was streaming it", id="serialize-iter"),
        pytest.param(_xpath_preceding, "tree changed during XPath preceding walk", id="xpath-preceding"),
    ],
)
@pytest.mark.parametrize("edit", _EDITS)
def test_edit_during_walk_raises(walk: _Walk, message: str, edit: _Edit) -> None:
    with pytest.raises(RuntimeError, match=message):
        walk(_document(), edit)


def _document() -> Document:
    document = parse(_SOURCE)
    _one(document, "section").extend([Text("e1"), Text("e2")])
    return document


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda _document: Element("p", children=[Text("a"), Text("b")]).normalize(), id="other-tree"),
        pytest.param(Transform(parse_xml(_STRIP_SPACE)), id="xslt-strip-space"),
        pytest.param(lambda document: _one(document, "ul").normalize(), id="normalize-nothing"),
    ],
)
@pytest.mark.parametrize(
    "walk",
    [
        pytest.param(_to_markdown, id="to-markdown"),
        pytest.param(_serialize_iter, id="serialize-iter"),
        pytest.param(_xpath_preceding, id="xpath-preceding"),
    ],
)
def test_walk_survives_an_edit_that_leaves_its_tree_as_it_was(walk: _Walk, edit: _Edit) -> None:
    assert walk(_document(), edit) == walk(_document(), lambda _document: None)


def test_xpath_preceding_predicate_may_write_attributes() -> None:
    document = _document()

    def mark(_context: SimpleNamespace) -> bool:
        _one(document, "ul").attrs["id"] = "list"
        return True

    found = document.xpath("//li/preceding::li[1][mark()]", extensions={(None, "mark"): mark})
    assert (found, _one(document, "#list").tag) == ([_one(document, "li")], "ul")
