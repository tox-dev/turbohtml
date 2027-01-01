from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Final, NoReturn, cast

import pytest

from turbohtml import CData, Comment, Document, DocumentFragment, Element, Html, Text, parse, parse_xml
from turbohtml._html import _reconstruct, _reconstruct_tree

if TYPE_CHECKING:
    from work_steps import WorkSteps

    from turbohtml import Node


@pytest.mark.parametrize("ns", [pytest.param(-1, id="below"), pytest.param(99, id="above")])
def test_reconstruct_rejects_out_of_range_namespace(ns: int) -> None:
    kind = _kind(Element("div"))
    # a crafted payload must not index the namespaces table out of bounds
    with pytest.raises(ValueError, match="namespace out of range"):
        _reconstruct(kind, ("div", {}, ns), [])


def _kind(node: Node) -> int:
    reduced = node.__reduce__()
    assert isinstance(reduced, tuple)
    return reduced[1][0][0][0]  # the kind of the first (kind, data, child count) record


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(("div", {"xmlns:p": "urn:p"}, 0, True), '<r><div xmlns:p="urn:p"/></r>', id="built"),
        pytest.param(("div", {"xmlns:p": "urn:p"}, 0), "<r><div/></r>", id="parsed"),
        pytest.param(("div", {"xmlns:p": "urn:p"}), "<r><div/></r>", id="parsed-without-namespace"),
    ],
)
def test_reconstruct_of_an_html_tree_keeps_which_element_was_built(
    data: tuple[str | dict[str, str] | int | bool, ...], expected: str
) -> None:
    # in an HTML tree the mark names an element built through the API, whose xmlns:p declares once it is in an XML tree;
    # an unmarked record, the only kind 1.19.0 wrote, is an element an HTML parse made, whose xmlns:p declares nothing
    node = _reconstruct(_kind(Element("div")), data, [])
    assert isinstance(node, Element)
    document = parse_xml("<r/>")
    assert document.root is not None
    document.root.append(node)
    assert document.serialize(Html(xml=True)) == expected


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        pytest.param(Element("div", {"xmlns:p": "urn:p"}), ("div", {"xmlns:p": "urn:p"}, 0, 1), id="built-xmlns-p"),
        pytest.param(Element("div", {"xmlns": "urn:d"}), ("div", {"xmlns": "urn:d"}, 0, 1), id="built-xmlns"),
        pytest.param(Element("div", {"xmlnsx": "urn:d"}), ("div", {"xmlnsx": "urn:d"}), id="built-other-attribute"),
        pytest.param(Element("div"), ("div", {}), id="built-without-attributes"),
        pytest.param(
            parse('<div xmlns:p="urn:p"></div>').select_one("div"), ("div", {"xmlns:p": "urn:p"}), id="parsed"
        ),
    ],
)
def test_pickle_of_an_html_tree_marks_only_a_built_element_with_xmlns_attributes(
    node: Node, expected: tuple[str | dict[str, str] | int, ...]
) -> None:
    # every other element of an HTML tree keeps the record older releases load
    reduced = node.__reduce__()
    assert isinstance(reduced, tuple)
    assert reduced[1][0][0][1] == expected


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(("svg", {"xmlns:xlink": "urn:o", "xlink:href": "u"}, 1, True), id="marked"),
        pytest.param(("svg", {"xmlns:xlink": "urn:o", "xlink:href": "u"}, 1), id="foreign-of-an-older-release"),
    ],
)
def test_reconstruct_marks_an_svg_element_of_an_xml_tree(data: tuple[str | dict[str, str] | int | bool, ...]) -> None:
    # in an XML tree only an HTML parse makes an SVG element, whose xmlns:xlink declares nothing and whose xlink:href
    # adjust foreign attributes put in XLink; an older release pickled it without the mark
    node = _reconstruct(_kind(Element("div")), data, [], 1)
    assert isinstance(node, Element)
    assert node.serialize(Html(xml=True)) == (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="u"/>'
    )


def test_reconstruct_rejects_malformed_arguments() -> None:
    with pytest.raises(TypeError):
        _reconstruct("not a triple")  # ty: ignore[missing-argument, invalid-argument-type]  # deliberately malformed


def test_reconstruct_accepts_names_the_constructor_rejects() -> None:
    kind = _kind(Element("div"))
    # _reconstruct is the trusted pickle hook, so it rebuilds whatever the parser stored,
    # including a tag name like "a<b" that the validating public Element() rejects (issue #83)
    node = _reconstruct(kind, ("a<b", {}), [])
    assert isinstance(node, Element)
    assert node.tag == "a<b"


def test_reconstruct_propagates_a_construction_failure() -> None:
    kind = _kind(Element("div"))
    # a genuinely broken payload still fails: a non-mapping attrs value cannot build an element,
    # and reconstruction surfaces that TypeError instead of returning a half-built node
    with pytest.raises(TypeError):
        _reconstruct(kind, ("div", 123), [])


_DOCTYPE: Final[Node] = parse("<!DOCTYPE html>").children[0]


@pytest.mark.parametrize(
    ("node", "data", "message"),
    [
        pytest.param(Text("x"), None, "pickled node data must be a str, not NoneType", id="text-none"),
        pytest.param(Comment("x"), 5, "pickled node data must be a str, not int", id="comment-int"),
        pytest.param(CData("x"), ("x",), "pickled node data must be a str, not tuple", id="cdata-tuple"),
        pytest.param(
            Element("div"),
            None,
            r"a pickled element must be a \(tag, attrs\[, ns\[, html_attrs\]\]\) tuple, not NoneType",
            id="element-none",
        ),
        pytest.param(
            Element("div"),
            ["div", {}],
            r"a pickled element must be a \(tag, attrs\[, ns\[, html_attrs\]\]\) tuple, not list",
            id="element-list",
        ),
        pytest.param(Element("div"), (5, {}), "argument 1 must be str, not int", id="element-int-tag"),
        pytest.param(
            _DOCTYPE, "html", r"a pickled doctype must be a \(name, public_id, system_id\) tuple", id="doctype-str"
        ),
        pytest.param(
            _DOCTYPE,
            (5, None, None),
            r"a pickled doctype must be a \(name, public_id, system_id\) tuple",
            id="doctype-int-name",
        ),
        pytest.param(
            _DOCTYPE, ("html", {}, None), "a pickled doctype identifier must be a str or None", id="doctype-dict-public"
        ),
        pytest.param(
            _DOCTYPE, ("html", None, 99), "a pickled doctype identifier must be a str or None", id="doctype-int-system"
        ),
    ],
)
def test_reconstruct_rejects_node_data_of_another_type(
    node: Node,
    data: str | int | list[str | dict[str, str]] | tuple[str | int | dict[str, str] | None, ...] | None,
    message: str,
) -> None:
    with pytest.raises(TypeError, match=message):
        _reconstruct(_kind(node), data, [])


@pytest.mark.parametrize(
    ("records", "error", "message"),
    [
        pytest.param([], ValueError, "one tree", id="empty"),
        pytest.param([("element", ("div", {}), 1)], ValueError, "one tree", id="truncated"),
        pytest.param(
            [("element", ("div", {}), 0), ("element", ("p", {}), 0)], ValueError, "one tree", id="trailing-record"
        ),
        pytest.param([("element", ("div", {}), -1)], ValueError, "negative child count", id="negative-count"),
        pytest.param(
            [("element", ("div", {}), 1), ("element", ("p", 123), 0)],
            TypeError,
            "attrs must be a mapping",
            id="child-construction-fails",
        ),
        pytest.param(
            [("element", ("div", {}), 1), ("document", 0, 0)],
            TypeError,
            "Document cannot be inserted",
            id="unlinkable-child",
        ),
        pytest.param([("unknown", 0, 0)], ValueError, "unknown pickled node kind 8", id="unknown-root"),
        pytest.param(
            [("element", ("div", {}), 1), ("unknown", 0, 0)],
            ValueError,
            "unknown pickled node kind 8",
            id="unknown-child",
        ),
        pytest.param(
            [("text", "x", 1), ("element", ("b", {}), 0)],
            ValueError,
            "only a pickled element, document or fragment can have children",
            id="text-with-child",
        ),
        pytest.param(
            [("doctype", ("html", None, None), 1), ("text", "x", 0)],
            ValueError,
            "only a pickled element, document or fragment can have children",
            id="doctype-with-child",
        ),
        pytest.param(
            [("element", ("div", {}), 1), ("doctype", ("html", None, None), 0)],
            ValueError,
            "a doctype can only be a child of a Document",
            id="doctype-under-element",
        ),
        pytest.param(
            [("document", 0, 1), ("text", "x", 0)], ValueError, "cannot hold a Text", id="text-under-document"
        ),
        pytest.param(
            [("document", 0, 2), ("element", ("a", {}), 0), ("element", ("b", {}), 0)],
            ValueError,
            "only one element",
            id="two-document-elements",
        ),
        pytest.param(
            [("document", 0, 2), ("element", ("a", {}), 0), ("doctype", ("html", None, None), 0)],
            ValueError,
            "doctype must come before its element",
            id="doctype-after-element",
        ),
        pytest.param([("fragment", 7, 0)], TypeError, "must be None, a str or a tuple, not int", id="fragment-data"),
    ],
)
def test_reconstruct_tree_rejects_malformed_records(
    records: list[tuple[str, tuple[str, dict[str, str] | int | None] | int | str, int]],
    error: type[Exception],
    message: str,
) -> None:
    kinds = {
        "element": _kind(Element("div")),
        "document": _kind(parse("")),
        "text": _kind(Text("x")),
        "doctype": _kind(_DOCTYPE),
        "fragment": _kind(DocumentFragment()),
        "unknown": 8,
    }
    with pytest.raises(error, match=message):
        _reconstruct_tree([(kinds[name], data, count) for name, data, count in records], 0)


def test_reconstruct_tree_reads_records_a_converting_kind_empties() -> None:
    # the stub types record data as object, and a list of a narrower type would not match it
    records: list[tuple[int, object, int]] = [  # simplint: ignore[imprecise-annotation]
        (_kind(Element("div")), ("div", {}), 2)
    ]
    records.extend([(cast("int", _EmptyingKind(records, _kind(Text("x")))), "x", 0), (_kind(Text("y")), "y", 0)])
    rebuilt = _reconstruct_tree(records, 0)
    assert isinstance(rebuilt, Element)
    assert rebuilt.text == "xy"
    assert records == []


class _EmptyingKind:
    def __init__(self, records: list[tuple[int, object, int]], kind: int) -> None:
        self._records = records
        self._kind = kind

    def __index__(self) -> int:
        self._records.clear()
        return self._kind


def test_reconstruct_tree_rejects_a_shared_node_as_the_root() -> None:
    # a pickle always records the pickled node itself, so a live node first would hand back a foreign tree
    with pytest.raises(ValueError, match="one tree"):
        _reconstruct_tree([parse("<p>x</p>")], 0)  # ty: ignore[invalid-argument-type]  # a list


@pytest.mark.parametrize("kind", [pytest.param(-1, id="negative"), pytest.param(8, id="past-the-last")])
def test_reconstruct_rejects_an_unknown_kind(kind: int) -> None:
    with pytest.raises(ValueError, match=f"unknown pickled node kind {kind}"):
        _reconstruct(kind, None, [])


def test_reconstruct_rejects_children_under_a_leaf() -> None:
    with pytest.raises(ValueError, match="only a pickled element, document or fragment can have children"):
        _reconstruct(_kind(Comment("x")), "x", [Element("b")])


@pytest.mark.parametrize(
    ("records", "message"),
    [
        pytest.param("x", "list", id="records-not-a-list"),
        pytest.param(["x"], "a pickled record must be a tuple, not str", id="record-not-a-triple"),
        # a list record could drop the data it lends out while its child count converts
        pytest.param([[0, "x", 0]], "a pickled record must be a tuple, not list", id="record-a-list"),
        pytest.param([(0, "x")], "of length 3, not 2", id="record-a-pair"),
    ],
)
def test_reconstruct_tree_rejects_a_malformed_payload_shape(
    records: str | list[str] | list[list[int | str]] | list[tuple[int, str]], message: str
) -> None:
    with pytest.raises(TypeError, match=message):
        _reconstruct_tree(records, 0)  # ty: ignore[invalid-argument-type]  # crafted payloads on purpose


@pytest.mark.parametrize(
    "pickled", [pytest.param(parse(""), id="document"), pytest.param(DocumentFragment(), id="fragment")]
)
def test_reconstruct_accepts_legacy_markup(pickled: Node) -> None:
    # a pickle made before structural pickling holds markup, which loads as a Document whatever node was pickled
    node = _reconstruct(_kind(pickled), "<p>x</p>", [])
    assert isinstance(node, Document)
    assert node.html == "<html><head></head><body><p>x</p></body></html>"


def test_reconstruct_accepts_a_legacy_markup_xml_document() -> None:
    node = _reconstruct(_kind(parse("")), "<R><Q/></R>", [], 1)
    assert node.html == "<R><Q></Q></R>"


def test_reconstruct_rejects_an_unreadable_quirks_flag() -> None:
    with pytest.raises(RuntimeError, match="no truth value"):
        _reconstruct(_kind(parse("")), _Unbooleanable(), [])


class _Unbooleanable:
    def __bool__(self) -> NoReturn:
        msg = "no truth value"
        raise RuntimeError(msg)


def test_reconstruct_rejects_a_non_node_child() -> None:
    with pytest.raises(TypeError, match="must be a node"):
        _reconstruct(_kind(Element("div")), ("div", {}), ["x"])  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


def test_reconstruct_rejects_a_document_child() -> None:
    with pytest.raises(TypeError, match="Document cannot be inserted"):
        _reconstruct(_kind(Element("div")), ("div", {}), [parse("")])


@pytest.mark.parametrize(
    ("payload", "error", "message"),
    [
        pytest.param(("div", 0), TypeError, "Element", id="host-not-element"),
        pytest.param((Element("div"), 2), ValueError, "mode out of range", id="mode-out-of-range"),
    ],
)
def test_reconstruct_rejects_a_malformed_shadow_payload(
    payload: tuple[str | Element, int], error: type[Exception], message: str
) -> None:
    kind = _kind(Element("div").attach_shadow("open"))
    with pytest.raises(error, match=message):
        _reconstruct(kind, payload, [])


def test_reconstruct_rejects_a_host_that_already_has_a_shadow_root() -> None:
    host = Element("div")
    host.attach_shadow("open")
    with pytest.raises(ValueError, match="already has a shadow root"):
        _reconstruct(_kind(Element("p").attach_shadow("open")), (host, 0), [])


@pytest.mark.parametrize("per_level", [pytest.param(1, id="elements"), pytest.param(2, id="templates")])
def test_rebuilding_a_deep_chain_stays_linear(per_level: int, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda depth: partial(_rebuild_chain, depth, per_level), (500, 2000))


def _rebuild_chain(depth: int, per_level: int) -> None:
    element, fragment = _kind(Element("div")), _kind(DocumentFragment())
    node = _reconstruct(element, ("i", {}), [])
    for _ in range(depth):
        if per_level == 2:
            node = _reconstruct(element, ("template", {}), [_reconstruct(fragment, None, [node])])
        else:
            node = _reconstruct(element, ("d", {}), [node])


def test_reconstruct_copies_a_child_that_cannot_take_a_parent_in_place() -> None:
    element = _kind(Element("div"))
    outer = Element("div", {}, [Element("p", {}, [Text("x")]), Text("y")])
    moved = _reconstruct(element, ("section", {}), [outer.children[0]])
    assert (moved.html, outer.html) == ("<section><p>x</p></section>", "<div>y</div>")
    document = parse("<p><b>x</b></p>")
    paragraph = document.select_one("p")
    assert paragraph is not None
    moved = _reconstruct(element, ("section", {}), [paragraph])
    assert moved.html == "<section><p><b>x</b></p></section>"
    assert document.html == "<html><head></head><body></body></html>"
    moved = _reconstruct(element, ("Section", {}), [Element("p", {}, [Text("x")])], 1)
    assert moved.html == "<Section><p>x</p></Section>"


def test_reconstruct_copies_a_shadow_root_child() -> None:
    host = Element("div", {}, [Element("a")])
    root = host.attach_shadow("open")
    root.append(Element("p", {}, [Text("x")]))
    moved = _reconstruct(_kind(Element("div")), ("section", {}), [root])
    kept = host.shadow_root
    assert kept is not None
    assert (moved.html, host.html) == ("<section><p>x</p></section>", "<div><a></a></div>")
    assert (kept.parent, kept.html) == (None, "<p>x</p>")


def test_reconstruct_copies_a_rooted_fragment_into_a_fragment() -> None:
    fragment = _kind(DocumentFragment())
    outer = _reconstruct(fragment, None, [_reconstruct(fragment, None, [Element("p", {}, [Text("x")])]), Element("b")])
    assert [type(child) for child in outer.children] == [DocumentFragment, Element]
    assert outer.html == "<p>x</p><b></b>"


@pytest.mark.parametrize(
    ("ns", "expected", "urls"),
    [pytest.param(0, (5.0, "x"), ["x"], id="html"), pytest.param(1, None, [], id="svg")],
)
def test_meta_refresh_reads_only_an_html_meta(ns: int, expected: tuple[float, str] | None, urls: list[str]) -> None:
    # the parser never nests a foreign <meta>, so only a rebuilt payload puts one under the document
    meta = _reconstruct(_kind(Element("div")), ("meta", {"http-equiv": "refresh", "content": "5;url=x"}, ns), [])
    head = _reconstruct(_kind(Element("div")), ("head", {}), [meta])
    document = _reconstruct(_kind(parse("")), None, [_reconstruct(_kind(Element("div")), ("html", {}), [head])])
    assert isinstance(document, Document)
    assert document.meta_refresh() == expected
    assert [link.url for link in document.links()] == urls
