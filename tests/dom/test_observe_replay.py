from __future__ import annotations

import random
from contextlib import suppress
from typing import TYPE_CHECKING, Final, NamedTuple

import pytest

from turbohtml import Comment, Element, Range, Text, parse
from turbohtml.clean import LinkCandidate, Linkify, collapse_whitespace_node, linkify_node, strip_comments_node
from turbohtml.etree import ElementView
from turbohtml.mutations import MutationObserver

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from turbohtml import Document, Node
    from turbohtml.mutations import MutationRecord

_TAGS: Final[tuple[str, ...]] = ("b", "i", "p", "span", "em")


def _one(document: Document, selector: str) -> Element:
    element = document.select_one(selector)
    assert element is not None
    return element


def _normalize_runs(document: Document) -> None:
    _one(document, "p").extend([Text("a"), Text(""), Text("b")])
    _one(document, "section").insert(0, Text(""))
    _one(document, "body").normalize()


def _text_range(document: Document, selector: str, start: tuple[int, int], end: tuple[int, int]) -> Range:
    children = _one(document, selector).children
    selection = Range(children[start[0]], start[1])
    selection.set_end(children[end[0]], end[1])
    return selection


def _linkify_new(document: Document) -> None:
    _one(document, "i").append(Text(" a.dev and b.dev "))
    linkify_node(_one(document, "div"))


def _relink(link: LinkCandidate) -> LinkCandidate:
    link.text = "renamed"
    link.attrs["rel"] = "x"
    return link


def _veto(_link: LinkCandidate) -> None:
    return None


_EDITS: Final[list[pytest.ParameterSet]] = [
    pytest.param(_normalize_runs, id="normalize"),
    pytest.param(lambda document: _one(document, "div").prune("b"), id="prune"),
    pytest.param(lambda document: _one(document, "div").remove("b, i"), id="remove-selector"),
    pytest.param(lambda document: _one(document, "div").strip_tags("p, b"), id="strip-tags"),
    pytest.param(lambda document: _text_range(document, "p", (0, 1), (2, 2)).extract_contents(), id="range-extract"),
    pytest.param(lambda document: _text_range(document, "p", (0, 1), (2, 2)).delete_contents(), id="range-delete"),
    pytest.param(
        lambda document: Range(_one(document, "p").children[0], 1).insert_node(Element("u")), id="range-split"
    ),
    pytest.param(
        lambda document: _text_range(document, "p", (0, 1), (0, 2)).surround_contents(Element("u")),
        id="range-surround",
    ),
    pytest.param(_linkify_new, id="linkify"),
    pytest.param(
        lambda document: linkify_node(document, Linkify(callbacks=[_relink], process_existing=True)),
        id="linkify-existing",
    ),
    pytest.param(
        lambda document: linkify_node(document, Linkify(callbacks=[_veto], process_existing=True)),
        id="linkify-veto",
    ),
    pytest.param(lambda document: ElementView(_one(document, "em")).drop_tag(), id="etree-drop-tag-merge"),
    pytest.param(lambda document: ElementView(_one(document, "em")).drop_tree(), id="etree-drop-tree-merge"),
]


@pytest.mark.parametrize("edit", _EDITS)
def test_records_undo_the_edit(edit: Callable[[Document], object]) -> None:
    document = parse(
        "<body><div>x<p class='c d' title=t>one<b>bold</b>two</p><!--cm--><i>it</i> tail <a href='http://e.test'>e</a>"
        "<section>ab<em>c</em>d<b>q<b>r</b></b></section></div></body>"
    )
    body = _one(document, "body")
    before = _snapshot(body)
    observer = _watch(body)
    edit(document)
    assert _snapshot(body) != before
    _undo(observer)
    assert _snapshot(body) == before


def _snapshot(node: Node) -> str:
    if isinstance(node, Element):
        attrs = sorted((name, value or "") for name, value in node.attrs.items())
        return f"<{node.tag} {attrs}>{''.join(_snapshot(child) for child in node.children)}</>"
    assert isinstance(node, Text | Comment)
    return f"{type(node).__name__}({node.data!r})"


def _watch(root: Node) -> MutationObserver:
    observer = MutationObserver()
    observer.observe(
        root,
        child_list=True,
        attributes=True,
        character_data=True,
        subtree=True,
        attribute_old_value=True,
        character_data_old_value=True,
    )
    return observer


# The oracle undoes the records, newest first, on the edited tree: the stream is complete and correct exactly when that
# brings the tree back to its snapshot from before the edits. A record carries the old value but not the new one, and a
# node can be filled while detached, so undoing is the direction the records alone determine.
def _undo(observer: MutationObserver, earlier: Sequence[MutationRecord] = ()) -> None:
    records = [*earlier, *observer.take_records()]
    observer.disconnect()
    for record in reversed(records):
        _undo_one(record)


def _undo_one(record: MutationRecord) -> None:
    target = record.target
    match record.type:
        case "childList":
            for added in record.added_nodes:
                assert added.parent == target
                added.extract()
            for removed in record.removed_nodes:
                _relink_removed(record, removed)
        case "attributes":
            assert isinstance(target, Element)
            assert record.attribute_name is not None
            if record.old_value is None:
                del target.attrs[record.attribute_name]
            else:
                target.attrs[record.attribute_name] = record.old_value
        case _:
            assert isinstance(target, Text | Comment)
            assert record.old_value is not None
            target.data = record.old_value


def _relink_removed(record: MutationRecord, removed: Node) -> None:
    if record.next_sibling is not None:
        assert record.next_sibling.parent == record.target
        record.next_sibling.insert_before(removed)
    elif record.previous_sibling is not None:
        assert record.previous_sibling.parent == record.target
        record.previous_sibling.insert_after(removed)
    else:
        assert isinstance(record.target, Element)
        record.target.append(removed)


def test_normalize_records_the_dom_edits() -> None:
    paragraph = Element("p")
    first, second, empty = Text("a"), Text("b"), Text("")
    paragraph.extend([first, second, empty])
    observer = _watch(paragraph)
    paragraph.normalize()
    assert [_shape(record) for record in observer.take_records()] == [
        ("characterData", paragraph.children[0], (), (), None, None, "a"),
        ("childList", paragraph, (), (second,), first, empty, None),
        ("childList", paragraph, (), (empty,), first, None, None),
    ]
    assert first.data == "ab"


def _shape(record: MutationRecord) -> _Shape:
    return _Shape(
        record.type,
        record.target,
        record.added_nodes,
        record.removed_nodes,
        record.previous_sibling,
        record.next_sibling,
        record.old_value,
    )


class _Shape(NamedTuple):
    type: str
    target: Node
    added: tuple[Node, ...]
    removed: tuple[Node, ...]
    previous: Node | None
    next: Node | None
    old_value: str | None


def test_normalize_of_empty_followers_records_only_removals() -> None:
    paragraph = Element("p")
    first, empty = Text("a"), Text("")
    paragraph.extend([first, empty])
    observer = _watch(paragraph)
    paragraph.normalize()
    assert [_shape(record) for record in observer.take_records()] == [
        ("childList", paragraph, (), (empty,), first, None, None),
    ]


def test_shadow_root_set_inner_html_records() -> None:
    shadow = Element("p").attach_shadow()
    old = Element("u")
    shadow.append(old)
    observer = _watch(shadow)
    shadow.set_inner_html("<s>1</s>")
    records = observer.take_records()
    assert [(record.removed_nodes, len(record.added_nodes)) for record in records] == [((old,), 0), ((), 1)]
    assert records[1].added_nodes == tuple(shadow.children)


def test_linkify_existing_records_cleared_attributes() -> None:
    document = parse("<p><a href='http://a.test' title=t>x</a></p>")
    anchor = _one(document, "a")
    observer = MutationObserver()
    observer.observe(anchor, attributes=True, attribute_old_value=True)
    linkify_node(document, Linkify(callbacks=[_relink], process_existing=True))
    assert [(record.attribute_name, record.old_value) for record in observer.take_records()] == [
        ("href", "http://a.test"),
        ("title", "t"),
        ("href", None),
        ("title", None),
        ("rel", None),
    ]


def test_edit_inside_removed_subtree_records_until_the_next_drain() -> None:
    document = parse("<div><b>q<i>r</i></b></div>")
    outer, inner = _one(document, "b"), _one(document, "i")
    observer = _watch(_one(document, "div"))
    outer.extract()
    inner.extract()
    assert [(record.target, record.removed_nodes) for record in observer.take_records()] == [
        (_one(document, "div"), (outer,)),
        (outer, (inner,)),
    ]
    outer.append(inner)
    assert observer.take_records() == []


def test_observe_again_ends_the_transient_watch() -> None:
    document = parse("<div><b>q</b></div>")
    div, outer = _one(document, "div"), _one(document, "b")
    observer = _watch(div)
    outer.extract()
    observer.observe(div, child_list=True, subtree=True)
    outer.append(Element("u"))
    assert [record.target for record in observer.take_records()] == [div]


def test_observe_again_keeps_the_transient_watch_of_another_target() -> None:
    document = parse("<div><b>q</b></div><section><i>r</i></section>")
    div, section, bold, italic = (_one(document, selector) for selector in ("div", "section", "b", "i"))
    observer = MutationObserver()
    observer.observe(div, child_list=True, subtree=True)
    observer.observe(section, child_list=True, subtree=True)
    bold.extract()
    italic.extract()
    observer.observe(div, child_list=True, subtree=True)
    bold.append(Element("u"))
    italic.append(Element("u"))
    assert [record.target for record in observer.take_records()] == [div, section, italic]


def test_observing_a_removed_node_keeps_its_transient_watch() -> None:
    document = parse("<div><b>q</b></div>")
    div, bold = _one(document, "div"), _one(document, "b")
    observer = _watch(div)
    bold.extract()
    observer.observe(bold, attributes=True)
    bold.attrs["lang"] = "x"
    bold.append(Element("u"))
    assert [(record.type, record.target) for record in observer.take_records()] == [
        ("childList", div),
        ("attributes", bold),
        ("childList", bold),
    ]


def test_removal_adds_one_transient_watch_per_source() -> None:
    document = parse("<div><p><b>x</b></p></div>")
    div, paragraph, bold = (_one(document, selector) for selector in ("div", "p", "b"))
    observer = MutationObserver()
    observer.observe(div, child_list=True, subtree=True)
    observer.observe(paragraph, attributes=True)
    observer.observe(bold, attributes=True)
    bold.extract()
    paragraph.append(bold)
    bold.extract()
    bold.append(Text("y"))
    assert [(record.target, record.added_nodes) for record in observer.take_records()] == [
        (paragraph, ()),
        (paragraph, (bold,)),
        (paragraph, ()),
        (bold, (bold.children[-1],)),
    ]


def test_selector_remove_records_a_match_inside_an_earlier_one() -> None:
    document = parse("<div><b>q<b>r</b></b></div>")
    outer, inner = document.select("b")
    observer = _watch(_one(document, "div"))
    _one(document, "div").remove("b")
    assert [(record.target, record.removed_nodes) for record in observer.take_records()] == [
        (_one(document, "div"), (outer,)),
        (outer, (inner,)),
    ]


def test_normalize_records_nested_runs_in_tree_order() -> None:
    paragraph, outer, inner = Element("p"), Element("e"), Element("f")
    one, two, three, four, five, six, seven, eight = (Text(f"{digit}") for digit in range(1, 9))
    paragraph.extend([one, two, outer, five, six])
    outer.extend([three, four, inner])
    inner.extend([seven, eight])
    observer = _watch(paragraph)
    paragraph.normalize()
    assert [_change(record) for record in observer.take_records()] == [
        ("characterData", one, (), (), "1"),
        ("childList", paragraph, (), (two,), None),
        ("characterData", three, (), (), "3"),
        ("childList", outer, (), (four,), None),
        ("characterData", seven, (), (), "7"),
        ("childList", inner, (), (eight,), None),
        ("characterData", five, (), (), "5"),
        ("childList", paragraph, (), (six,), None),
    ]


def _change(record: MutationRecord) -> _Change:
    return _Change(record.type, record.target, record.added_nodes, record.removed_nodes, record.old_value)


class _Change(NamedTuple):
    type: str
    target: Node
    added: tuple[Node, ...]
    removed: tuple[Node, ...]
    old_value: str | None


def test_strip_tags_records_each_unwrap_in_document_order() -> None:
    root, nodes = _nested()
    observer = _watch(root)
    root.strip_tags("b")
    assert [_change(record) for record in observer.take_records()] == [
        ("childList", nodes["b1"], (), (nodes["x"],), None),
        ("childList", root, (nodes["x"],), (), None),
        ("childList", nodes["b1"], (), (nodes["i1"],), None),
        ("childList", root, (nodes["i1"],), (), None),
        ("childList", root, (), (nodes["b1"],), None),
        ("childList", nodes["b2"], (), (nodes["b3"],), None),
        ("childList", root, (nodes["b3"],), (), None),
        ("childList", root, (), (nodes["b2"],), None),
        ("childList", nodes["b3"], (), (nodes["q"],), None),
        ("childList", root, (nodes["q"],), (), None),
        ("childList", root, (), (nodes["b3"],), None),
    ]


def _nested() -> tuple[Element, dict[str, Node]]:
    document = parse(
        "<div id=r><b id=b1>x<i id=i1>y</i></b><s id=s1>z</s><b id=b2><b id=b3>q</b></b><u id=u1>w</u></div>"
    )
    nodes: dict[str, Node] = {
        node_id: _one(document, f"#{node_id}") for node_id in ("r", "b1", "i1", "s1", "b2", "b3", "u1")
    }
    nodes |= {"x": nodes["b1"].children[0], "z": nodes["s1"].children[0], "q": nodes["b3"].children[0]}
    return _one(document, "#r"), nodes


def test_selector_remove_records_matches_in_document_order() -> None:
    root, nodes = _nested()
    observer = _watch(root)
    root.remove("b, i")
    assert [_change(record) for record in observer.take_records()] == [
        ("childList", root, (), (nodes["b1"],), None),
        ("childList", nodes["b1"], (), (nodes["i1"],), None),
        ("childList", root, (), (nodes["b2"],), None),
        ("childList", nodes["b2"], (), (nodes["b3"],), None),
    ]


def test_prune_records_removals_in_document_order() -> None:
    root, nodes = _nested()
    observer = _watch(root)
    root.prune("i, u")
    assert [_change(record) for record in observer.take_records()] == [
        ("childList", nodes["b1"], (), (nodes["x"],), None),
        ("childList", root, (), (nodes["s1"],), None),
        ("childList", root, (), (nodes["b2"],), None),
    ]


def test_range_extract_records_in_dom_order() -> None:
    document = parse("<p id=p>ab<b id=b>cd<i id=i>gh</i>kl</b>ef<s id=s>mn</s>ij</p>")
    paragraph, bold, italic, strike = (_one(document, f"#{node_id}") for node_id in ("p", "b", "i", "s"))
    start, tail, middle, end = bold.children[0], bold.children[2], paragraph.children[2], paragraph.children[-1]
    selection = Range(start, 1)
    selection.set_end(end, 1)
    observer = _watch(paragraph)
    selection.extract_contents()
    assert [_change(record) for record in observer.take_records()] == [
        ("characterData", start, (), (), "cd"),
        ("childList", bold, (), (italic,), None),
        ("childList", bold, (), (tail,), None),
        ("childList", paragraph, (), (middle,), None),
        ("childList", paragraph, (), (strike,), None),
        ("characterData", end, (), (), "ij"),
    ]


@pytest.mark.parametrize("seed", range(500))
def test_random_edits_replay(seed: int) -> None:
    rng = random.Random(seed)  # ruff: ignore[suspicious-non-cryptographic-random-usage] - a seed per case
    body = _one(parse(f"<body>{_random_markup(rng, 0)}</body>"), "body")
    before = _snapshot(body)
    observer = _watch(body)
    drained: list[MutationRecord] = []
    for _ in range(rng.randint(1, 16)):
        _random_edit(rng, body)
        drained.extend(_drain_sometimes(rng, observer))
    _undo(observer, drained)
    assert _snapshot(body) == before


def _random_markup(rng: random.Random, depth: int) -> str:
    parts = []
    for _ in range(rng.randint(0, 4 if depth < 4 else 0)):
        if (kind := rng.random()) < 0.3:
            parts.append(rng.choice(("t", "  t  u ", "see a.dev", "x")))
        elif kind < 0.4:
            parts.append("<!--c-->")
        else:
            tag = rng.choice(_TAGS)
            parts.append(f"<{tag} class='k' data-n={depth}>{_random_markup(rng, depth + 1)}</{tag}>")
    return "".join(parts)


def _random_edit(rng: random.Random, body: Element) -> None:
    # the edits pick their nodes under body, which stays in place, and an edit that moves or drops a picked element
    # needs one, so body always holds an element
    if body.select_one("*") is None:
        body.append(Element("p"))
    nodes = list(body.descendants)
    elements = [node for node in nodes if isinstance(node, Element)]
    # a rejected edit (a node into its own subtree, a range across a partial element) changes nothing
    with suppress(ValueError):
        rng.choice(_RANDOM_EDITS)(rng, _Targets(nodes, [body, *elements], elements))


class _Targets(NamedTuple):
    nodes: list[Node]
    inside: list[Element]
    elements: list[Element]


def _drain_sometimes(rng: random.Random, observer: MutationObserver) -> list[MutationRecord]:
    return observer.take_records() if rng.random() < 0.2 else []


def _fresh(rng: random.Random, nodes: Sequence[Node]) -> Node:
    pick = rng.random()
    if pick < 0.3:
        return Text(rng.choice(("n", "", " m  ")))
    if pick < 0.6:
        return Element(rng.choice(_TAGS), {"class": "f"})
    return rng.choice(nodes)


def _range_in(rng: random.Random, nodes: Sequence[Node]) -> Range:
    start = rng.choice(nodes)
    selection = Range(start, rng.randint(0, _length(start)))
    end = rng.choice([start, *start.next_siblings]) if rng.random() < 0.7 else rng.choice(nodes)
    selection.set_end(end, rng.randint(0, _length(end)))
    return selection


def _length(node: Node) -> int:
    return len(node.data) if isinstance(node, Text | Comment) else len(node.children)


def _set_data(rng: random.Random, nodes: Sequence[Node]) -> None:
    if data := [node for node in nodes if isinstance(node, Text | Comment)]:
        rng.choice(data).data = rng.choice(("z", "", "w  w"))


_RANDOM_EDITS: Final[tuple[Callable[[random.Random, _Targets], object], ...]] = (
    lambda rng, at: rng.choice(at.inside).append(_fresh(rng, at.nodes)),
    lambda rng, at: rng.choice(at.inside).insert(rng.randint(0, 2), _fresh(rng, at.nodes)),
    lambda rng, at: rng.choice(at.nodes).insert_before(_fresh(rng, at.nodes), Text("v")),
    lambda rng, at: rng.choice(at.nodes).insert_after(_fresh(rng, at.nodes)),
    lambda rng, at: rng.choice(at.nodes).replace_with(_fresh(rng, at.nodes)),
    lambda rng, at: rng.choice(at.nodes).extract(),
    lambda rng, at: rng.choice(at.nodes).wrap(Element("w")),
    lambda rng, at: rng.choice(at.nodes).wrap_siblings(Element("w")),
    lambda rng, at: rng.choice(at.inside).wrap_children(Element("w")),
    lambda rng, at: rng.choice(at.elements).unwrap(),
    lambda rng, at: rng.choice(at.inside).clear(),
    lambda rng, at: rng.choice(at.inside).normalize(),
    lambda rng, at: _set_data(rng, at.nodes),
    lambda rng, at: rng.choice(at.inside).attrs.update({"data-n": "u", "lang": "l"}),
    lambda rng, at: rng.choice(at.inside).attrs.clear(),
    lambda rng, at: rng.choice(at.inside).toggle_class("k"),
    lambda rng, at: rng.choice(at.inside).set_inner_html("<b>h</b>i<!--j-->"),
    lambda rng, at: rng.choice(at.inside).set_text("s"),
    lambda rng, at: rng.choice(at.inside).insert_adjacent_html(rng.choice(("afterbegin", "beforeend")), "<i>a</i>b"),
    lambda rng, at: rng.choice(at.elements).insert_adjacent_html(rng.choice(("beforebegin", "afterend")), "<i>a</i>"),
    lambda rng, at: rng.choice(at.inside).prune(rng.choice(_TAGS)),
    lambda rng, at: rng.choice(at.inside).remove(rng.choice(_TAGS)),
    lambda rng, at: rng.choice(at.inside).strip_tags(f"{rng.choice(_TAGS)}, {rng.choice(_TAGS)}"),
    lambda rng, at: _range_in(rng, at.nodes).extract_contents(),
    lambda rng, at: _range_in(rng, at.nodes).delete_contents(),
    lambda rng, at: _range_in(rng, at.nodes).insert_node(Element("r")),
    lambda rng, at: _range_in(rng, at.nodes).surround_contents(Element("r")),
    lambda rng, at: setattr(ElementView(rng.choice(at.elements)), "text", rng.choice(("vt", None))),
    lambda rng, at: setattr(ElementView(rng.choice(at.elements)), "tail", rng.choice(("vt", None))),
    lambda rng, at: ElementView(rng.choice(at.elements)).drop_tag(),
    lambda rng, at: ElementView(rng.choice(at.elements)).drop_tree(),
    lambda rng, at: strip_comments_node(rng.choice(at.inside)),
    lambda rng, at: collapse_whitespace_node(rng.choice(at.inside)),
    lambda rng, at: linkify_node(rng.choice(at.inside)),
    lambda rng, at: linkify_node(
        rng.choice(at.inside), Linkify(callbacks=[rng.choice((_relink, _veto))], process_existing=True)
    ),
)
