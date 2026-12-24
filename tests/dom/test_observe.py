from __future__ import annotations

import gc
from functools import partial
from typing import TYPE_CHECKING, Final, NoReturn, cast

import pytest

from turbohtml import Comment, Element, Node, Range, Text, parse
from turbohtml.mutations import MutationObserver, MutationRecord

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from work_steps import WorkSteps


def test_child_list_append_record_shape() -> None:
    div = _div("<div id=a><span></span></div>")
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    added = Element("b")
    div.append(added)
    (record,) = observer.take_records()
    assert isinstance(record, MutationRecord)
    assert (record.type, record.target, record.added_nodes, record.removed_nodes) == ("childList", div, (added,), ())
    assert _element(record.previous_sibling).tag == "span"
    assert record.next_sibling is None
    assert record.attribute_name is None
    assert record.old_value is None


def _div(markup: str = "<div id=a></div>") -> Element:
    return _element(parse(markup).find(id="a"))


def _element(node: Node | None) -> Element:
    assert isinstance(node, Element)
    return node


def test_take_records_drains_the_queue() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    div.append(Element("b"))
    assert len(observer.take_records()) == 1
    assert observer.take_records() == []


def test_insert_before_reports_both_siblings() -> None:
    div = _div("<div id=a><span></span></div>")
    span = _element(div.find("span"))
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    span.insert_before(Element("b"))
    (record,) = observer.take_records()
    assert record.previous_sibling is None
    assert record.next_sibling == span


def test_insert_after_and_index_insert_record() -> None:
    div = _div("<div id=a><span></span></div>")
    span = _element(div.find("span"))
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    span.insert_after(Element("b"))
    div.insert(0, Element("i"))
    assert [_tags(record.added_nodes) for record in observer.take_records()] == [["b"], ["i"]]


def _tags(nodes: Iterable[Node]) -> list[str]:
    return [_element(node).tag for node in nodes]


def test_extend_records_one_per_child() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    div.extend([Element("b"), Element("i")])
    assert len(observer.take_records()) == 2


def test_replace_with_records_insertion_then_removal() -> None:
    div = _div("<div id=a><span></span></div>")
    span = _element(div.find("span"))
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    span.replace_with(Element("b"))
    records = observer.take_records()
    assert [_tags(record.added_nodes) for record in records] == [["b"], []]
    assert records[1].removed_nodes[0] == span


def test_clear_records_each_removal() -> None:
    div = _div("<div id=a><span></span><i></i></div>")
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    div.clear()
    assert [_tags(record.removed_nodes) for record in observer.take_records()] == [["span"], ["i"]]


@pytest.mark.parametrize("method", [pytest.param("extract", id="extract"), pytest.param("decompose", id="decompose")])
def test_removal_methods_record(method: str) -> None:
    div = _div("<div id=a><span></span></div>")
    span = _element(div.find("span"))
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    getattr(span, method)()
    (record,) = observer.take_records()
    assert record.removed_nodes[0] == span
    assert record.added_nodes == ()


def test_set_text_records_removal_and_insertion() -> None:
    div = _div("<div id=a><span></span></div>")
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    div.set_text("hi")
    records = observer.take_records()
    assert _tags(records[0].removed_nodes) == ["span"]
    assert isinstance(records[1].added_nodes[0], Text)


def test_set_inner_html_records() -> None:
    div = _div("<div id=a><span></span></div>")
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    div.set_inner_html("<i></i>")
    records = observer.take_records()
    assert _tags(records[0].removed_nodes) == ["span"]
    assert _tags(records[-1].added_nodes) == ["i"]


def test_wrap_in_records() -> None:
    div = _div("<div id=a><span></span></div>")
    span = _element(div.find("span"))
    observer = MutationObserver()
    observer.observe(div, child_list=True, subtree=True)
    span.wrap(Element("b"))
    assert observer.take_records()  # wrap moves span under a new wrapper


def test_unwrap_records() -> None:
    div = _div("<div id=a><b><span></span></b></div>")
    wrapper = _element(div.find("b"))
    observer = MutationObserver()
    observer.observe(div, child_list=True, subtree=True)
    wrapper.unwrap()
    assert observer.take_records()


def test_move_records_removal_and_insertion() -> None:
    doc = parse("<div id=a><span></span></div><div id=b></div>")
    source = _element(doc.find(id="a"))
    dest = _element(doc.find(id="b"))
    span = _element(source.find("span"))
    removals = MutationObserver()
    removals.observe(source, child_list=True)
    insertions = MutationObserver()
    insertions.observe(dest, child_list=True)
    dest.append(span)
    (removal,) = removals.take_records()
    (insertion,) = insertions.take_records()
    assert removal.removed_nodes[0] == span
    assert insertion.added_nodes[0] == span


def test_attribute_added_reports_no_old_value() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, attributes=True, attribute_old_value=True)
    div.attrs["data-x"] = "1"
    (record,) = observer.take_records()
    assert (record.type, record.attribute_name) == ("attributes", "data-x")
    assert record.old_value is None


def test_attribute_replaced_reports_old_value() -> None:
    div = _div('<div id=a data-x="1"></div>')
    observer = MutationObserver()
    observer.observe(div, attributes=True, attribute_old_value=True)
    div.attrs["data-x"] = "2"
    div.attrs["data-x"] = "3"
    assert [record.old_value for record in observer.take_records()] == ["1", "2"]


def test_attribute_without_old_value_flag_reports_none() -> None:
    div = _div('<div id=a data-x="1"></div>')
    observer = MutationObserver()
    observer.observe(div, attributes=True)
    div.attrs["data-x"] = "2"
    (record,) = observer.take_records()
    assert record.old_value is None


def test_valueless_attribute_old_value_is_empty() -> None:
    field = _element(parse("<input id=a disabled>").find(id="a"))
    observer = MutationObserver()
    observer.observe(field, attributes=True, attribute_old_value=True)
    field.attrs["disabled"] = "off"
    (record,) = observer.take_records()
    assert record.old_value is not None  # an empty string, distinct from None
    assert not record.old_value


def test_attribute_delete_records_old_value() -> None:
    div = _div('<div id=a data-x="gone"></div>')
    observer = MutationObserver()
    observer.observe(div, attributes=True, attribute_old_value=True)
    del div.attrs["data-x"]
    (record,) = observer.take_records()
    assert (record.attribute_name, record.old_value) == ("data-x", "gone")


def test_attribute_filter_limits_names() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, attributes=True, attribute_filter=["data-x", "data-y"])
    div.attrs["data-x"] = "1"
    div.attrs["class"] = "ignored"
    div.attrs["data-y"] = "2"
    assert [record.attribute_name for record in observer.take_records()] == ["data-x", "data-y"]


def test_empty_attribute_filter_matches_nothing() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, attributes=True, attribute_filter=[])
    div.attrs["data-x"] = "1"
    assert observer.take_records() == []


def test_attribute_old_value_implies_attributes() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, attribute_old_value=True)
    div.attrs["data-x"] = "1"
    assert len(observer.take_records()) == 1


def test_attribute_filter_implies_attributes() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, attribute_filter=["data-x"])
    div.attrs["data-x"] = "1"
    assert len(observer.take_records()) == 1


def test_character_data_old_value_implies_character_data() -> None:
    text = _first_child("<div>hello</div>")
    assert isinstance(text, Text)
    observer = MutationObserver()
    observer.observe(text, character_data_old_value=True)
    text.data = "world"
    assert len(observer.take_records()) == 1


def _first_child(markup: str) -> Node:
    return _element(parse(markup).find("div")).children[0]


def test_character_data_records_old_value() -> None:
    text = _first_child("<div>hello</div>")
    assert isinstance(text, Text)
    observer = MutationObserver()
    observer.observe(text, character_data=True, character_data_old_value=True)
    text.data = "world"
    (record,) = observer.take_records()
    assert (record.type, record.old_value) == ("characterData", "hello")


def test_character_data_without_flag_reports_none() -> None:
    text = _first_child("<div>hello</div>")
    assert isinstance(text, Text)
    observer = MutationObserver()
    observer.observe(text, character_data=True)
    text.data = "world"
    (record,) = observer.take_records()
    assert record.old_value is None


def test_character_data_empty_old_value() -> None:
    comment = _first_child("<div><!----></div>")
    assert isinstance(comment, Comment)
    observer = MutationObserver()
    observer.observe(comment, character_data=True, character_data_old_value=True)
    comment.data = "now"
    (record,) = observer.take_records()
    assert record.old_value is not None  # an empty string, distinct from None
    assert not record.old_value


def test_attributes_only_ignores_child_list() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, attributes=True)
    div.append(Element("b"))
    assert observer.take_records() == []


def test_child_list_only_ignores_attributes() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    div.attrs["data-x"] = "1"
    assert observer.take_records() == []


def test_child_list_only_ignores_character_data() -> None:
    text = _first_child("<div>hi</div>")
    assert isinstance(text, Text)
    observer = MutationObserver()
    observer.observe(text, child_list=True)
    text.data = "bye"
    assert observer.take_records() == []


def test_subtree_records_descendant_change() -> None:
    div = _div("<div id=a><span></span></div>")
    span = _element(div.find("span"))
    observer = MutationObserver()
    observer.observe(div, child_list=True, subtree=True)
    span.append(Element("i"))
    (record,) = observer.take_records()
    assert record.target == span


def test_without_subtree_ignores_descendant_change() -> None:
    div = _div("<div id=a><span></span></div>")
    span = _element(div.find("span"))
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    span.append(Element("i"))
    assert observer.take_records() == []


def test_subtree_records_descendant_attribute() -> None:
    div = _div("<div id=a><span></span></div>")
    span = _element(div.find("span"))
    observer = MutationObserver()
    observer.observe(div, attributes=True, subtree=True)
    span.attrs["data-x"] = "1"
    (record,) = observer.take_records()
    assert record.target == span


def test_multiple_observers_each_receive_records() -> None:
    div = _div()
    first = MutationObserver()
    second = MutationObserver()
    first.observe(div, child_list=True)
    second.observe(div, child_list=True)
    div.append(Element("b"))
    assert len(first.take_records()) == 1
    assert len(second.take_records()) == 1


def test_one_observer_two_targets() -> None:
    doc = parse("<div id=a></div><div id=b></div>")
    left = _element(doc.find(id="a"))
    right = _element(doc.find(id="b"))
    observer = MutationObserver()
    observer.observe(left, child_list=True)
    observer.observe(right, child_list=True)
    left.append(Element("b"))
    right.append(Element("i"))
    assert len(observer.take_records()) == 2


def test_reobserving_a_target_replaces_options() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, attributes=True, attribute_filter=["data-x"])
    observer.observe(div, child_list=True)  # replaces: now only childList
    div.attrs["data-x"] = "1"
    div.append(Element("b"))
    assert [record.type for record in observer.take_records()] == ["childList"]


def test_disconnect_clears_queue_and_stops() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    div.append(Element("b"))
    observer.disconnect()
    assert observer.take_records() == []
    div.append(Element("i"))
    assert observer.take_records() == []


def test_disconnect_without_observing_is_a_noop() -> None:
    observer = MutationObserver()
    observer.disconnect()  # never observed: nothing to tear down
    assert observer.take_records() == []


def test_reobserve_after_disconnect() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    observer.disconnect()
    observer.observe(div, child_list=True)
    div.append(Element("b"))
    assert len(observer.take_records()) == 1


def test_disconnect_one_of_several_observers() -> None:
    div = _div()
    first = MutationObserver()
    second = MutationObserver()
    first.observe(div, child_list=True)
    second.observe(div, child_list=True)
    first.disconnect()  # removes a non-last entry, leaving the registry non-empty
    div.append(Element("b"))
    assert first.take_records() == []
    assert len(second.take_records()) == 1
    second.disconnect()  # empties the registry


def test_disconnect_the_later_of_two_observers_on_a_target() -> None:
    div = _div()
    first = MutationObserver()
    second = MutationObserver()
    first.observe(div, child_list=True)
    second.observe(div, child_list=True)
    second.disconnect()
    div.append(Element("b"))
    assert len(first.take_records()) == 1
    assert second.take_records() == []


def test_target_is_watched_again_after_its_only_observer_left() -> None:
    doc = parse("<div id=a></div><div id=b></div>")
    left = _element(doc.find(id="a"))
    right = _element(doc.find(id="b"))
    kept = MutationObserver()
    kept.observe(left, child_list=True)
    gone = MutationObserver()
    gone.observe(right, child_list=True)
    gone.disconnect()  # right keeps its place in the registry, with nobody watching it
    right.append(Element("b"))
    assert kept.take_records() == []
    kept.observe(right, child_list=True)
    right.append(Element("i"))
    assert _tags(kept.take_records()[0].added_nodes) == ["i"]


@pytest.mark.parametrize("targets", [pytest.param(1, id="one-target"), pytest.param(2, id="two-targets")])
def test_reobserving_a_target_a_later_observer_also_watches(targets: int) -> None:
    doc = parse("<div id=a></div><div id=b></div>")
    left = _element(doc.find(id="a"))
    right = _element(doc.find(id="b"))
    first = MutationObserver()
    second = MutationObserver()
    for target in (left, right)[:targets]:
        first.observe(target, attributes=True)
    second.observe(left, attributes=True)
    first.observe(left, child_list=True)  # replaces first's options, which are no longer the newest on left
    left.attrs["data-x"] = "1"
    left.append(Element("b"))
    assert [record.type for record in first.take_records()] == ["childList"]
    assert [record.type for record in second.take_records()] == ["attributes"]


def test_one_observer_per_target_in_a_deep_tree() -> None:
    root = Element("div")
    root.set_inner_html("<div>" * 50 + "<p></p>" * 200)
    paragraphs = root.select("p")
    shared = MutationObserver()
    own = [MutationObserver() for _ in paragraphs]
    for paragraph, observer in zip(paragraphs, own, strict=True):
        shared.observe(paragraph, attributes=True, subtree=True)
        observer.observe(paragraph, attributes=True, attribute_old_value=True, subtree=True)
    for paragraph in paragraphs:
        paragraph.attrs["dir"] = "auto"
    assert [record.target for record in shared.take_records()] == paragraphs
    assert [[record.target for record in observer.take_records()] for observer in own] == [[p] for p in paragraphs]


def test_each_watched_span_gets_its_own_record() -> None:
    spans, observer = _watch_each_span(3)
    assert [record.target for record in _edit_each(spans, observer)] == spans


def _watch_each_span(count: int) -> tuple[list[Element], MutationObserver]:
    spans = parse("<span></span>" * count).find_all("span")
    observer = MutationObserver()
    for span in spans:
        observer.observe(span, attributes=True)
    return spans, observer


def _edit_each(spans: list[Element], observer: MutationObserver) -> list[MutationRecord]:
    for span in spans:
        span.attrs["dir"] = "auto"
    return observer.take_records()


def test_edit_steps_stay_linear_in_the_watched_nodes(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_watched_edits, (1000, 4000))


def _watched_edits(count: int) -> partial[list[MutationRecord]]:
    spans, observer = _watch_each_span(count)
    return partial(_edit_each, spans, observer)


def test_removal_steps_stay_linear_in_the_subtree_observers(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_removal_under_observers, (200, 800))


def _removal_under_observers(count: int) -> partial[None]:
    div = _div("<div id=a><b></b></div>")
    observers = [MutationObserver() for _ in range(count)]
    for observer in observers:
        observer.observe(div, child_list=True, subtree=True)
    return partial(_extract_watched, _element(div.children[0]), observers)


def _extract_watched(node: Element, _observers: list[MutationObserver]) -> None:
    node.extract()


def test_observe_again_skips_the_transients_of_other_targets(work_steps: WorkSteps) -> None:
    work_steps.assert_within(_observe_again_beside(4000), _observe_again_beside(0), factor=1.5)


def _observe_again_beside(foreign: int) -> partial[None]:
    document = parse(f"<div id=a>{'<i></i>' * 8}</div><div id=b>{'<i></i>' * foreign}</div>")
    own, other = _element(document.find(id="a")), _element(document.find(id="b"))
    observer = MutationObserver()
    observer.observe(own, child_list=True, subtree=True)
    observer.observe(other, child_list=True, subtree=True)
    for node in [*own.children, *other.children]:
        node.extract()
    return partial(observer.observe, own, child_list=True, subtree=True)


def test_watch_without_subtree_on_an_ancestor_ignores_a_descendant_edit() -> None:
    doc = parse("<div id=a><p id=b></p></div>")
    outer = _element(doc.find(id="a"))
    inner = _element(doc.find(id="b"))
    shallow = MutationObserver()
    shallow.observe(outer, attributes=True)
    deep = MutationObserver()
    deep.observe(outer, attributes=True, subtree=True)
    inner.attrs["dir"] = "auto"
    assert shallow.take_records() == []
    assert [record.target for record in deep.take_records()] == [inner]


def test_many_observers_of_one_target_each_receive_the_record() -> None:
    div = _div()
    observers = [MutationObserver() for _ in range(50)]
    for observer in observers:
        observer.observe(div, attributes=True)
    for observer in observers[::2]:
        observer.observe(div, attributes=True, attribute_old_value=True)
    for observer in observers[10:20]:
        observer.disconnect()
    div.attrs["data-x"] = "1"
    div.attrs["data-x"] = "2"
    old_values = [[record.old_value for record in observer.take_records()] for observer in observers]
    alternating = [[None, "1"], [None, None]]
    assert old_values == alternating * 5 + [[]] * 10 + alternating * 15


def test_deliver_calls_callback_with_records_and_observer() -> None:
    div = _div()
    seen: list[tuple[int, MutationObserver]] = []
    observer = MutationObserver(lambda records, obs: seen.append((len(records), obs)))
    observer.observe(div, child_list=True)
    div.append(Element("b"))
    delivered = observer.deliver()
    assert len(delivered) == 1
    assert seen == [(1, observer)]
    assert observer.take_records() == []  # deliver drained the queue


def test_deliver_without_callback_returns_records() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    div.append(Element("b"))
    assert len(observer.deliver()) == 1


def test_deliver_with_empty_queue_skips_callback() -> None:
    div = _div()
    calls: list[int] = []
    observer = MutationObserver(lambda _records, _obs: calls.append(1))
    observer.observe(div, child_list=True)
    assert observer.deliver() == []
    assert calls == []


def test_deliver_propagates_callback_error() -> None:
    div = _div()

    def boom(_records: list[MutationRecord], _obs: MutationObserver) -> None:
        message = "callback failed"
        raise RuntimeError(message)

    observer = MutationObserver(boom)
    observer.observe(div, child_list=True)
    div.append(Element("b"))
    with pytest.raises(RuntimeError, match="callback failed"):
        observer.deliver()


def test_take_records_without_observing_is_empty() -> None:
    assert MutationObserver().take_records() == []


def test_deliver_without_observing_is_empty() -> None:
    calls: list[int] = []
    assert MutationObserver(lambda _records, _obs: calls.append(1)).deliver() == []
    assert calls == []


def test_repr() -> None:
    assert repr(MutationObserver()) == "MutationObserver()"


def test_many_records_grow_the_queue() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    for _ in range(20):
        div.append(Element("b"))
    assert len(observer.take_records()) == 20


def test_many_observers_and_targets() -> None:
    body = _element(parse("<body></body>").find("body"))
    targets = [Element(f"e{index}") for index in range(6)]
    for target in targets:
        body.append(target)
    observers = [MutationObserver() for _ in range(6)]
    for observer in observers:
        for target in targets:
            observer.observe(target, child_list=True)
    targets[0].append(Element("x"))
    assert sum(len(observer.take_records()) for observer in observers) == 6


def test_re_extract_detached_node_records_once() -> None:
    div = _div("<div id=a><span></span></div>")
    span = _element(div.find("span"))
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    span.extract()
    span.extract()  # already detached: no second record
    assert len(observer.take_records()) == 1


def test_child_list_recorded_after_a_range_insertion() -> None:
    # the range insertion drops the parsed tree's nest bound, which shares its field with the observer flag
    div = _div()
    observer = MutationObserver()
    observer.observe(div, child_list=True)
    Range(div, 0).insert_node(Element("i"))
    observer.take_records()
    added = Element("b")
    div.append(added)
    (record,) = observer.take_records()
    assert record.added_nodes == (added,)


def test_mutation_without_observers_still_works() -> None:
    div = _div("<div id=a><span>text</span></div>")
    span = _element(div.find("span"))
    text = span.children[0]
    assert isinstance(text, Text)
    div.append(Element("b"))
    div.attrs["data-x"] = "1"
    text.data = "changed"
    span.extract()
    assert div.find("b") is not None


def test_attribute_filter_iteration_that_moves_target_observes_its_new_tree() -> None:
    target: Final[Element] = Element("p")
    host: Final[Element] = Element("div")

    class Names:
        def __iter__(self) -> Iterator[str]:
            host.append(target)
            return iter(["id"])

    observer: Final[MutationObserver] = MutationObserver()
    observer.observe(target, attribute_filter=cast("Sequence[str]", Names()))
    gc.collect()  # frees the tree target left, so an observer still holding it reads freed memory
    target.attrs["id"] = "x"
    assert [(record.type, record.attribute_name) for record in observer.take_records()] == [("attributes", "id")]


def test_attribute_filter_none_is_no_filter() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, attributes=True, attribute_filter=None)
    div.attrs["data-x"] = "1"
    assert len(observer.take_records()) == 1


def test_attribute_filter_accepts_a_tuple() -> None:
    div = _div()
    observer = MutationObserver()
    observer.observe(div, attributes=True, attribute_filter=("data-x",))
    div.attrs["data-x"] = "1"
    div.attrs["data-y"] = "2"
    assert [record.attribute_name for record in observer.take_records()] == ["data-x"]


def test_lone_surrogate_filter_name_is_rejected() -> None:
    div = _div()
    with pytest.raises(UnicodeEncodeError):
        MutationObserver().observe(div, attributes=True, attribute_filter=[chr(0xD800)])


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("\ud800", id="high-surrogate"),
        pytest.param("\udfff", id="low-surrogate"),
        pytest.param("a\ud800b", id="surrogate-inside"),
        pytest.param("é\udc80", id="after-non-ascii"),
    ],
)
def test_take_records_reads_back_a_lone_surrogate_attribute_name(name: str) -> None:
    paragraph = _element(parse(f"<p {name}='1'>x</p>").find("p"))
    observer = MutationObserver()
    observer.observe(paragraph, attributes=True)
    paragraph.attrs.clear()
    assert [record.attribute_name for record in observer.take_records()] == [name]


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("\ud800", id="high-surrogate"),
        pytest.param("a\ud800b", id="surrogate-inside"),
    ],
)
def test_deliver_passes_a_lone_surrogate_attribute_name(name: str) -> None:
    paragraph = _element(parse(f"<p {name}='1'>x</p>").find("p"))
    delivered: list[MutationRecord] = []
    observer = MutationObserver(lambda records, _observer: delivered.extend(records))
    observer.observe(paragraph, attributes=True)
    paragraph.attrs.clear()
    observer.deliver()
    assert [record.attribute_name for record in delivered] == [name]


def test_take_records_and_deliver_after_disconnect_are_empty() -> None:
    observer = MutationObserver(lambda _records, _observer: pytest.fail("no records after disconnect"))
    observer.observe(_div(), child_list=True)
    observer.disconnect()
    assert observer.take_records() == []
    observer.deliver()


def test_observer_is_garbage_collected() -> None:
    div = _div()
    observed = MutationObserver()
    observed.observe(div, child_list=True)
    unobserved = MutationObserver(lambda _records, _obs: None)
    gc.collect()  # traverses both a bound and an unbound observer
    del observed
    del unobserved
    gc.collect()
    div.append(Element("b"))  # the freed observers left no dangling registration
    assert div.find("b") is not None


def test_target_must_be_a_node() -> None:
    with pytest.raises(TypeError):
        MutationObserver().observe("not a node", child_list=True)  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


def test_observe_requires_an_option() -> None:
    with pytest.raises(TypeError):
        MutationObserver().observe(_div())


def test_cross_tree_target_is_rejected() -> None:
    left = _div()
    right = _element(parse("<div id=b></div>").find(id="b"))
    observer = MutationObserver()
    observer.observe(left, child_list=True)
    with pytest.raises(ValueError, match="different tree"):
        observer.observe(right, child_list=True)


def test_non_callable_callback_is_rejected() -> None:
    with pytest.raises(TypeError, match="callable"):
        MutationObserver(42)  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


def test_too_many_constructor_arguments() -> None:
    with pytest.raises(TypeError):
        MutationObserver(None, None)  # ty: ignore[too-many-positional-arguments]  # passes an extra positional argument on purpose to check the rejection


def test_observe_rejects_unknown_keyword() -> None:
    with pytest.raises(TypeError):
        MutationObserver().observe(_div(), child_list=True, bogus=1)  # ty: ignore[unknown-argument]  # passes an unknown keyword on purpose to check the rejection


@pytest.mark.parametrize(
    "attribute_filter",
    [pytest.param([1], id="non-str-entry"), pytest.param(["ok", 1], id="non-str-after-valid")],
)
def test_non_str_attribute_filter_is_rejected(attribute_filter: list[int | str]) -> None:
    with pytest.raises(TypeError):
        MutationObserver().observe(_div(), attributes=True, attribute_filter=attribute_filter)  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


@pytest.mark.parametrize(
    "attribute_filter",
    [
        pytest.param("href", id="str"),
        pytest.param(b"href", id="bytes"),
        pytest.param(bytearray(b"href"), id="bytearray"),
    ],
)
def test_a_str_attribute_filter_is_rejected(attribute_filter: str | bytes | bytearray) -> None:
    # iterated, "href" would watch the attributes h, r, e and f
    name = type(attribute_filter).__name__
    with pytest.raises(TypeError, match=rf"^attribute_filter must be a collection of str, not {name}$"):
        MutationObserver().observe(_div(), attributes=True, attribute_filter=attribute_filter)  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


def test_non_iterable_attribute_filter_is_rejected() -> None:
    with pytest.raises(TypeError):
        MutationObserver().observe(_div(), attributes=True, attribute_filter=5)  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


@pytest.mark.parametrize("attributes", [pytest.param(False, id="wrong-kind"), pytest.param(True, id="unrelated")])
def test_observer_overlap_keeps_old_value(*, attributes: bool) -> None:
    root: Final[Element] = Element("div")
    root.set_inner_html(f'<section><p data-x="before"></p></section>{"<span></span>" * 100}')
    observer: Final[MutationObserver] = MutationObserver()
    for node in root.select("span"):
        observer.observe(node, child_list=not attributes, attributes=attributes, subtree=True)
    observer.observe(root, attributes=True, subtree=True)
    observer.observe(root.select("section")[0], attributes=True, attribute_old_value=True, subtree=True)
    target: Final[Element] = root.select("p")[0]
    target.attrs["data-x"] = "after"
    assert [(record.target, record.attribute_name, record.old_value) for record in observer.take_records()] == [
        (target, "data-x", "before")
    ]


@pytest.mark.parametrize("drain", ["take_records", "deliver"])
def test_failed_drain_drops_the_batch(drain: str, monkeypatch: pytest.MonkeyPatch) -> None:
    paragraph: Final[Element] = _element(parse(f'<p title="{"A" * 200}" lang="{"B" * 200}">x</p>').find("p"))
    observer: Final[MutationObserver] = MutationObserver()
    observer.observe(paragraph, attributes=True, attribute_old_value=True)
    paragraph.attrs.clear()  # removes last to first, so the records hold two old values

    def fail_record(_cls: type, *_args: object, **_kwargs: object) -> NoReturn:
        msg = "record construction failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(MutationRecord, "__new__", fail_record)
    with pytest.raises(RuntimeError, match="record construction failed"):
        getattr(observer, drain)()
    monkeypatch.undo()
    assert observer.take_records() == []  # a queue still holding the batch frees its old values a second time
    paragraph.attrs["id"] = "a"
    assert [record.attribute_name for record in observer.take_records()] == ["id"]
    observer.disconnect()


@pytest.mark.parametrize(
    ("reenter", "result"),
    [
        pytest.param("take_records", [], id="take_records"),
        pytest.param("deliver", [], id="deliver"),
        pytest.param("disconnect", None, id="disconnect"),
    ],
)
def test_drain_survives_reentry_while_building_a_record(
    reenter: str, result: list[MutationRecord] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    div: Final[Element] = _div(f'<div id=a title="{"A" * 200}"></div>')
    observer: Final[MutationObserver] = MutationObserver()
    observer.observe(div, attributes=True, attribute_old_value=True)
    div.attrs["title"] = "after"
    div.attrs["id"] = "b"
    nested: Final[list[list[MutationRecord] | None]] = []

    def reentering(cls: type[MutationRecord], *fields: str | Node | tuple[Node, ...] | None) -> MutationRecord:
        nested.append(getattr(observer, reenter)())  # sees an empty queue, or drops the observer's hold on the tree
        return tuple.__new__(cls, fields)

    monkeypatch.setattr(MutationRecord, "__new__", reentering)
    records: Final[list[MutationRecord]] = observer.take_records()
    assert [(record.attribute_name, record.old_value) for record in records] == [("title", "A" * 200), ("id", "a")]
    assert nested == [result, result]
