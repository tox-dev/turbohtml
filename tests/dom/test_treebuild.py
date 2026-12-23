from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Protocol

from turbohtml import Comment as DomComment
from turbohtml import Doctype as DomDoctype
from turbohtml import Element, IncrementalParser, Text, parse, parse_fragment

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from types import ModuleType

    from turbohtml import Node

import pytest

from turbohtml.saxparse import (
    Characters,
    Comment,
    Doctype,
    EndElement,
    ProcessingInstruction,
    SaxEvent,
    StartElement,
    iter_events,
)
from turbohtml.treebuild import parse_into

_HTML_NS: Final[str] = "http://www.w3.org/1999/xhtml"
_SVG_NS: Final[str] = "http://www.w3.org/2000/svg"
_MATHML_NS: Final[str] = "http://www.w3.org/1998/Math/MathML"


@dataclass(frozen=True, slots=True, kw_only=True)
class Built:
    # A captured builder node: the method that made it and the payload it carried.
    kind: str
    payload: (
        tuple[()]
        | tuple[str, ...]
        | tuple[str, str | None, str | None]
        | tuple[str, str, tuple[tuple[str, str | None], ...]]
    )
    children: list[Built] = field(default_factory=list)


class Recorder:
    # A :class:`turbohtml.treebuild.TreeBuilder` that records every call into a plain tree.
    #
    # Every method is an instance method because :func:`~turbohtml.treebuild.parse_into` resolves the builder's methods
    # off the instance, so ``self`` is never referenced -- hence the per-method PLR6301 waivers.
    def create_document(self) -> Built:  # ruff:ignore[unused-self]
        return Built(kind="document", payload=())

    def create_doctype(self, name: str, public_id: str | None, system_id: str | None) -> Built:  # ruff:ignore[unused-self]  # the method implements a protocol that takes no instance state
        return Built(kind="doctype", payload=(name, public_id, system_id))

    def create_element(self, name: str, namespace: str, attrs: tuple[tuple[str, str | None], ...]) -> Built:  # ruff:ignore[unused-self]  # the method implements a protocol that takes no instance state
        return Built(kind="element", payload=(name, namespace, attrs))

    def create_text(self, data: str) -> Built:  # ruff:ignore[unused-self]  # the method implements a protocol that takes no instance state
        return Built(kind="text", payload=(data,))

    def create_comment(self, data: str) -> Built:  # ruff:ignore[unused-self]  # the method implements a protocol that takes no instance state
        return Built(kind="comment", payload=(data,))

    def create_pi(self, target: str, data: str) -> Built:  # ruff:ignore[unused-self]  # the method implements a protocol that takes no instance state
        return Built(kind="pi", payload=(target, data))

    def append(self, parent: Built, child: Built) -> None:  # ruff:ignore[unused-self]  # the method implements a protocol that takes no instance state
        parent.children.append(child)


def test_returns_the_document_root_the_builder_made() -> None:
    root = build("<p>hi</p>")
    assert root.kind == "document"


def build(markup: str) -> Built:
    return parse_into(markup, Recorder())


def test_implied_html_head_body_are_emitted() -> None:
    html = build("<p>hi</p>").children[0]
    assert (html.kind, html.payload[0]) == ("element", "html")
    assert [child.payload[0] for child in html.children] == ["head", "body"]


def test_element_carries_html_namespace_and_attribute_pairs() -> None:
    paragraph = build("<p class=x disabled>hi</p>").children[0].children[1].children[0]
    assert (paragraph.kind, paragraph.payload) == ("element", ("p", _HTML_NS, (("class", "x"), ("disabled", None))))


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("\ud800", id="high-surrogate"),
        pytest.param("a\ud800b", id="surrogate-inside"),
    ],
)
def test_builder_receives_a_lone_surrogate_attribute_name(name: str) -> None:
    paragraph = build(f"<p {name}=1>hi</p>").children[0].children[1].children[0]
    assert paragraph.payload == ("p", _HTML_NS, ((name, "1"),))


def test_reconstructed_formatting_clones_share_one_attribute_tuple() -> None:
    # every <li> re-opens the unclosed <i>; a tuple per clone would copy its values once per item
    items = build("<ul><li><i data-k=v>a<li>b<li>c<i data-k=v>d</ul>").children[0].children[1].children[0].children
    tuples = [item.children[0].payload[2] for item in items]
    assert tuples == [(("data-k", "v"),)] * 3
    assert tuples[1] is tuples[2]
    nested = items[2].children[0].children[1]
    assert nested.payload[2] == tuples[0]
    assert nested.payload[2] is not tuples[1]  # its own start tag, so its own values


@pytest.mark.parametrize(
    "data",
    [
        pytest.param("hello", id="ascii"),
        pytest.param("café", id="latin1"),
        pytest.param("水", id="bmp"),
        pytest.param("😀", id="astral"),
        pytest.param("before\nnext", id="newline"),
        pytest.param("a&b", id="entity"),
        pytest.param("\ud800", id="high-surrogate"),
        pytest.param("\udfff", id="low-surrogate"),
        pytest.param("\ud83d\ude00", id="surrogate-pair"),
    ],
)
def test_text_node_payload(data: str) -> None:
    text = build(f"<p>{data.replace('&', '&amp;')}</p>").children[0].children[1].children[0].children[0]
    assert (text.kind, text.payload) == ("text", (data,))


@pytest.mark.parametrize(
    "data",
    [
        pytest.param("note", id="ascii"),
        pytest.param("", id="empty"),
        pytest.param("café", id="latin1"),
        pytest.param("水", id="bmp"),
        pytest.param("😀", id="astral"),
    ],
)
def test_comment_node_payload(data: str) -> None:
    body = build(f"<body><!--{data}--></body>").children[0].children[1]
    assert (body.children[0].kind, body.children[0].payload) == ("comment", (data,))


def test_processing_instruction_is_distinct_from_comment() -> None:
    node = build("<body><?php echo 1?></body>").children[0].children[1].children[0]
    assert (node.kind, node.payload) == ("pi", ("php", "echo 1"))


def test_svg_and_mathml_carry_their_foreign_namespace() -> None:
    body = build("<svg><circle/></svg><math><mi>x</mi></math>").children[0].children[1]
    svg = body.children[0]
    math = body.children[1]
    assert svg.payload[1] == _SVG_NS
    assert svg.children[0].payload[1] == _SVG_NS
    assert math.payload[1] == _MATHML_NS
    assert math.children[0].payload[1] == _MATHML_NS


def test_namespace_values_survive_builder_reentry() -> None:
    recorder: Final[_NamespaceRecorder] = _NamespaceRecorder()
    root: Final[Built] = parse_into("<svg><foreignObject><p>outer</p></foreignObject><circle/></svg>", recorder)
    svg: Final[Built] = root.children[0].children[1].children[0]
    assert recorder.nested is not None
    math: Final[Built] = recorder.nested.children[0].children[1].children[0]
    assert (
        svg.payload[1],
        svg.children[0].payload[1],
        svg.children[0].children[0].payload[1],
        svg.children[1].payload[1],
        math.payload[1],
        math.children[0].payload[1],
    ) == (_SVG_NS, _SVG_NS, _HTML_NS, _SVG_NS, _MATHML_NS, _MATHML_NS)


class _NamespaceRecorder(Recorder):
    def __init__(self) -> None:
        self.nested: Built | None = None

    def create_element(self, name: str, namespace: str, attrs: tuple[tuple[str, str | None], ...]) -> Built:
        if name == "svg":
            self.nested = parse_into("<math><mi>inner</mi></math>", self)
        return super().create_element(name, namespace, attrs)


def test_template_content_is_appended_under_the_template() -> None:
    template = build("<body><template><b>t</b></template></body>").children[0].children[1].children[0]
    assert template.payload[0] == "template"
    assert [(child.kind, child.payload[0]) for child in template.children] == [("element", "b")]


def test_empty_template_has_no_children() -> None:
    body = build("<body><template></template></body>").children[0].children[1]
    assert body.children[0].children == []


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param("<!DOCTYPE html><p>x", ("html", None, None), id="name-only"),
        pytest.param(
            '<!DOCTYPE html PUBLIC "-//W3C//DTD HTML 4.01//EN" "http://x.dtd"><p>x',
            ("html", "-//W3C//DTD HTML 4.01//EN", "http://x.dtd"),
            id="public-and-system",
        ),
        pytest.param('<!DOCTYPE html PUBLIC "-//pub//EN"><p>x', ("html", "-//pub//EN", None), id="public-only"),
        pytest.param('<!DOCTYPE html SYSTEM "sys.dtd"><p>x', ("html", None, "sys.dtd"), id="system-only"),
    ],
)
def test_doctype_identifier_variants(markup: str, expected: tuple[str, str | None, str | None]) -> None:
    doctype = build(markup).children[0]
    assert (doctype.kind, doctype.payload) == ("doctype", expected)


def test_foster_parenting_is_reflected() -> None:
    body = build("<table><b>misnested</b><tr><td>c</td></tr></table>").children[0].children[1]
    kinds = [(child.kind, child.payload[0]) for child in body.children]
    assert ("element", "b") in kinds
    assert ("element", "table") in kinds


def test_deep_nesting_does_not_exhaust_the_stack() -> None:
    root = build("<div>" * 600)  # the parser caps tree depth, but far past any C-stack limit the walk could hit
    node = root
    descended = 0
    while node.children:
        node = node.children[-1]
        descended += 1
    assert descended > 200


def _parse_count(markup: str) -> int:
    return len(parse(markup).select("b"))


def _fragment_count(markup: str) -> int:
    return len(parse_fragment(markup, context="table").select("b"))


def _stream_count(markup: str) -> int:
    parser: Final[IncrementalParser] = IncrementalParser()
    parser.feed(markup)
    return len(parser.close().select("b"))


@pytest.mark.parametrize(
    "count",
    [pytest.param(600, id="just-past-cap"), pytest.param(1200, id="well-past-cap")],
)
@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(_parse_count, id="parse"),
        pytest.param(_fragment_count, id="fragment"),
        pytest.param(_stream_count, id="stream"),
    ],
)
def test_formatting_run_past_depth_cap_does_not_amplify(entry: Callable[[str], int], count: int) -> None:
    # past the 512 open-element cap a refused formatting tag that stayed in the active-formatting list was re-cloned
    # on each later formatting tag, O(n^2) nodes; a distinct attribute per tag defeats the Noah's Ark de-duplication
    assert entry(f"{''.join(f'<b c{index}>' for index in range(count))}x") == count


@pytest.mark.parametrize(
    "blocks",
    [pytest.param(510, id="stack-full"), pytest.param(450, id="stack-fills-midway")],
)
@pytest.mark.parametrize("entry", [pytest.param(_parse_count, id="parse"), pytest.param(_stream_count, id="stream")])
def test_reconstruction_past_depth_cap_does_not_amplify(entry: Callable[[str], int], blocks: int) -> None:
    # the first <br> reopens the innermost 16 entries and the later ones reopen nothing new, however deep the stack is
    formatting = "".join(f"<b c{index}>" for index in range(100))
    assert entry(f"<p>{formatting}</p>{'<div>' * blocks}{'<br>' * 50}") == 116


@pytest.mark.parametrize(
    ("count", "reopened"),
    [
        pytest.param(3, 3, id="under-bound"),
        pytest.param(16, 16, id="at-bound"),
        pytest.param(17, 16, id="just-past-bound"),
        pytest.param(400, 16, id="far-past-bound"),
    ],
)
@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(_parse_count, id="parse"),
        pytest.param(_fragment_count, id="fragment"),
        pytest.param(_stream_count, id="stream"),
    ],
)
def test_reconstruction_reopens_a_bounded_run(entry: Callable[[str], int], count: int, reopened: int) -> None:
    # every <p> closes the distinct <b> run, and the text after it reopened the whole run: formatting tags x paragraphs
    # nodes, where Noah's Ark only drops the repeats
    formatting = "".join(f"<b c{index}>" for index in range(count))
    assert entry(f"<p>{formatting}{'<p>x' * 50}") == count + reopened * 50


def test_reconstruction_past_bound_keeps_the_innermost_run() -> None:
    formatting = "".join(f"<b c{index}>" for index in range(20))
    first, second, third = parse(f"<p><i>{formatting}one<p>two<p>three").select("p")
    assert [next(iter(bold.attrs)) for bold in first.select("b")] == [f"c{index}" for index in range(20)]
    for paragraph in (second, third):
        assert paragraph.select("i") == []
        assert [next(iter(bold.attrs)) for bold in paragraph.select("b")] == [f"c{index}" for index in range(4, 20)]


def test_reconstruction_past_bound_keeps_an_open_element_listed() -> None:
    # only entries that left the stack are forgotten: the open <a> stays listed, so the next <a> still closes it
    formatting = "".join(f"<b c{index}>" for index in range(20))
    document = parse(f"<a href=1><p>{formatting}</p>x<a href=2>y")
    assert [anchor.attrs["href"] for anchor in document.select("a")] == ["1", "2"]
    assert document.select("a a") == []


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<!DOCTYPE html><title>t</title><p id=a>hi<b>x</b></p>", id="basic"),
        pytest.param("<ul><li>a<li>b</ul>", id="implied-li-close"),
        pytest.param("<table><tr><td>c</td></tr></table>", id="table"),
        pytest.param("<p><b><i>abc</p>def", id="adoption-agency"),
        pytest.param("<div><svg><g><rect/></g></svg><math><mi>y</mi></math></div>", id="foreign"),
        pytest.param("<body><!--c--><?pi?>text</body>", id="comment-pi-text"),
        pytest.param("<template><tr><td>x</td></tr></template>", id="template"),
    ],
)
def test_builder_stream_matches_the_sax_walk(markup: str) -> None:
    assert _events(markup) == list(iter_events(markup))


def _events(markup: str) -> list[SaxEvent]:
    out: list[SaxEvent] = []
    _flatten(build(markup), out)
    return out


def _flatten(node: Built, out: list[SaxEvent]) -> None:
    match node.kind, node.payload:
        case "text", (str() as data,):
            out.append(Characters(data))
        case "comment", (str() as data,):
            out.append(Comment(data))
        case "pi", (str() as target, str() as data):
            out.append(ProcessingInstruction(target, data))
        case "doctype", (str() as name, str() | None as public_id, str() | None as system_id):
            out.append(Doctype(name, public_id, system_id))
        case "element", (str() as tag, str(), tuple() as attrs):
            out.append(StartElement(tag, attrs))
            for child in node.children:  # elements are empty for voids, so the walk ends at once
                _flatten(child, out)
            out.append(EndElement(tag))
        case _:  # the document (never empty) walks its children here
            for child in node.children:
                _flatten(child, out)


@pytest.mark.parametrize(
    "method",
    [
        "create_document",
        "create_doctype",
        "create_element",
        "create_text",
        "create_comment",
        "create_pi",
        "append",
    ],
)
@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<!DOCTYPE html><body>text<!--c--><?pi?></body>", id="html"),
        pytest.param("<!DOCTYPE html><svg><circle/></svg><math><mi>x</mi></math><!--c--><?pi?>", id="foreign"),
    ],
)
def test_a_builder_method_that_raises_propagates(method: str, markup: str) -> None:
    with pytest.raises(ValueError, match=f"boom in {method}"):
        parse_into(markup, _RaisingBuilder(method))


class _RaisingBuilder(Recorder):
    def __init__(self, at: str) -> None:
        self._at = at

    def create_document(self) -> Built:
        return self._maybe("create_document", super().create_document())

    def _maybe(self, method: str, value: Built) -> Built:
        if method == self._at:
            message = f"boom in {method}"
            raise ValueError(message)
        return value

    def create_doctype(self, name: str, public_id: str | None, system_id: str | None) -> Built:
        return self._maybe("create_doctype", super().create_doctype(name, public_id, system_id))

    def create_element(self, name: str, namespace: str, attrs: tuple[tuple[str, str | None], ...]) -> Built:
        return self._maybe("create_element", super().create_element(name, namespace, attrs))

    def create_text(self, data: str) -> Built:
        return self._maybe("create_text", super().create_text(data))

    def create_comment(self, data: str) -> Built:
        return self._maybe("create_comment", super().create_comment(data))

    def create_pi(self, target: str, data: str) -> Built:
        return self._maybe("create_pi", super().create_pi(target, data))

    def append(self, parent: Built, child: Built) -> None:
        if self._at == "append":
            message = "boom in append"
            raise ValueError(message)
        super().append(parent, child)


def test_a_builder_missing_a_method_raises_attribute_error() -> None:
    with pytest.raises(AttributeError, match="append"):
        parse_into("<p>x</p>", _NoAppend())  # ty: ignore[invalid-argument-type]  # the missing method is the point


class _NoAppend:
    # Every create_* method, but no ``append``: the bind resolves six methods then fails on the last.
    create_document = Recorder.create_document
    create_doctype = Recorder.create_doctype
    create_element = Recorder.create_element
    create_text = Recorder.create_text
    create_comment = Recorder.create_comment
    create_pi = Recorder.create_pi


def test_non_str_source_raises_type_error() -> None:
    with pytest.raises(TypeError):
        parse_into(b"<p>x</p>", Recorder())  # ty: ignore[invalid-argument-type]  # the rejected bytes is the point


_LXML_CORPUS: Final[list[pytest.ParameterSet]] = [
    pytest.param("<!DOCTYPE html><title>t</title><p id=a class=lead>hi<b>x</b>tail</p>", id="basic"),
    pytest.param("<ul><li>a<li>b</ul><ol><li>c</li></ol>", id="implied-close"),
    pytest.param("<table><tr><td>c</td></tr></table>", id="table"),
    pytest.param("<div><!--note-->text<span>y</span>after</div>", id="comment-and-tail"),
    pytest.param("<p><b><i>abc</p>def", id="adoption-agency"),
    pytest.param("<section><input disabled><img src=x alt=y></section>", id="void-and-valueless"),
]


@pytest.mark.parametrize("markup", _LXML_CORPUS)
@pytest.mark.oracle
def test_parse_into_rebuilds_the_tree_in_lxml(markup: str) -> None:
    lxml_etree: Final[ModuleType] = pytest.importorskip("lxml.etree")
    built = parse_into(markup, _LxmlBuilder(lxml_etree))
    assert not isinstance(built, tuple)
    mine: Final[list[_LxmlEvent]] = []
    _flatten_lxml(built[0], mine, lxml_etree)
    theirs: Final[list[_LxmlEvent]] = []
    _flatten_turbo(parse(markup), theirs)
    assert mine == theirs


@pytest.mark.oracle
class _LxmlBuilder:
    def __init__(self, etree: ModuleType) -> None:
        self.etree = etree

    def create_document(self) -> _LxmlNode | tuple[str, ...]:
        return self.etree.Element("document")

    def create_doctype(self, name: str, public_id: str | None, system_id: str | None) -> _LxmlNode | tuple[str, ...]:  # ruff:ignore[unused-method-parameter, unused-self]  # the callback signature is fixed by the protocol; this argument is unused
        return ("doctype",)

    def create_element(
        self,
        name: str,
        namespace: str,  # ruff:ignore[unused-method-parameter]  # the callback signature is fixed by the protocol; this argument is unused
        attrs: tuple[tuple[str, str | None], ...],
    ) -> _LxmlNode | tuple[str, ...]:
        node = self.etree.Element(name)
        for attr_name, value in attrs:
            node.set(attr_name, value or "")
        return node

    def create_text(self, data: str) -> _LxmlNode | tuple[str, ...]:  # ruff:ignore[unused-self]  # the method implements a protocol that takes no instance state
        return ("text", data)

    def create_comment(self, data: str) -> _LxmlNode | tuple[str, ...]:
        return self.etree.Comment(data)

    def create_pi(self, target: str, data: str) -> _LxmlNode | tuple[str, ...]:
        return self.etree.Comment(f"?{target}{f' {data}' if data else ''}?")

    def append(self, parent: _LxmlNode, child: _LxmlNode | tuple[str, ...]) -> None:  # ruff:ignore[unused-self]  # the method implements a protocol that takes no instance state
        if isinstance(child, tuple):
            if child[0] == "text":
                data: Final[str] = str(child[1])
                if len(parent) == 0:
                    parent.text = (parent.text or "") + data
                else:
                    parent[-1].tail = (parent[-1].tail or "") + data
            return
        parent.append(child)


@pytest.mark.oracle
def _flatten_lxml(node: _LxmlNode, out: list[_LxmlEvent], etree: ModuleType) -> None:
    if node.tag is etree.Comment:
        out.append(("comment", node.text or ""))
        return
    out.append(("element", node.tag, tuple(sorted(node.attrib.items()))))
    if node.text:
        out.append(("text", node.text))
    for child in node:
        _flatten_lxml(child, out, etree)
        if child.tail:
            out.append(("text", child.tail))


@pytest.mark.oracle
def _flatten_turbo(node: Node, out: list[_LxmlEvent]) -> None:
    for child in node.children:
        if isinstance(child, DomDoctype):
            continue
        if isinstance(child, DomComment):
            out.append(("comment", child.data))
        elif isinstance(child, Text):
            out.append(("text", child.data))
        else:
            assert isinstance(child, Element)
            attrs: Final[tuple[tuple[str, str], ...]] = tuple(
                sorted((name, _attr_value(value)) for name, value in child.attrs.items())
            )
            out.append(("element", child.tag, attrs))
            _flatten_turbo(child, out)


@pytest.mark.oracle
def _attr_value(value: str | list[str] | None) -> str:
    if isinstance(value, list):
        return " ".join(value)
    return value or ""


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param("", "<html><head/><body><!--?php?--></body></html>", id="empty"),
        pytest.param("echo 1", "<html><head/><body><!--?php echo 1?--></body></html>", id="body"),
    ],
)
def test_lxml_builder_preserves_processing_instruction(data: str, expected: str) -> None:
    lxml_etree: Final[ModuleType] = pytest.importorskip("lxml.etree")
    built = parse_into(f"<body><?php {data}?></body>", _LxmlBuilder(lxml_etree))
    assert not isinstance(built, tuple)
    assert lxml_etree.tostring(built[0]) == expected.encode()


_LxmlEvent = tuple[object, ...]


@pytest.mark.oracle
class _LxmlNode(Protocol):
    # lxml provides no stubs for the builder protocol.
    text: str | None
    tail: str | None

    def __len__(self) -> int: ...

    def __getitem__(self, index: int) -> _LxmlNode: ...

    def __iter__(self) -> Iterator[_LxmlNode]: ...

    @property
    def tag(self) -> str | Callable[[str | None], object]: ...

    @property
    def attrib(self) -> Mapping[str, str]: ...

    def set(self, key: str, value: str) -> None: ...

    def append(self, child: _LxmlNode) -> None: ...


def test_builder_can_reenter_while_copying_text() -> None:
    root: Final[Built] = parse_into("<p>outer 水 😀</p>", _ReentrantRecorder())
    assert root.children[0].children[1].children[0].children[0].payload == ("outer 水 😀",)


class _ReentrantRecorder(Recorder):
    def create_text(self, data: str) -> Built:
        assert build("<p>inner</p>").children[0].children[1].children[0].children[0].payload == ("inner",)
        return super().create_text(data)


@pytest.mark.parametrize("count", [pytest.param(1, id="single"), pytest.param(2, id="duplicate")])
def test_builder_and_sax_report_shadow_templates(count: int) -> None:
    page = f"<div>{'<template shadowrootmode=open><p>Menu</p></template>' * count}</div>"
    expected = [
        StartElement("template", (("shadowrootmode", "open"),)),
        StartElement("p", ()),
        Characters("Menu"),
        EndElement("p"),
        EndElement("template"),
    ] * count
    assert _events(page)[5:-3] == expected
    assert list(iter_events(page))[5:-3] == expected
