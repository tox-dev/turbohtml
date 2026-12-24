from __future__ import annotations

import gc
import sys
from collections.abc import MutableMapping
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NoReturn, assert_type, cast

import pytest
from bench.ci import benchmarks
from bench.core import OPERATIONS
from bench.operations import INPUTS, Case

from turbohtml import Comment, Document, DocumentFragment, Element, Namespace, Node, ShadowRoot, Text, parse, parse_xml
from turbohtml.mutations import MutationObserver

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from bench.timing import Mutating
    from work_steps import WorkSteps


@pytest.mark.parametrize(
    ("html", "tag", "name", "expected"),
    [
        pytest.param('<a href="/x">', "a", "href", "/x", id="plain-value"),
        pytest.param('<a HREF="/x">', "a", "href", "/x", id="name-lowercased"),
        pytest.param('<div class="a b c">', "div", "class", "a b c", id="class-stays-raw-string"),
        pytest.param('<a rel="next prefetch">', "a", "rel", "next prefetch", id="token-list-stays-raw"),
        pytest.param("<input disabled>", "input", "disabled", "", id="valueless-is-empty-string"),
        pytest.param('<a href="">', "a", "href", "", id="empty-value"),
    ],
)
def test_attr_returns_raw_value(html: str, tag: str, name: str, expected: str) -> None:
    assert first(html, tag).attr(name) == expected


def first(html: str, tag: str) -> Element:
    element = parse(html).select_one(tag)
    assert element is not None
    return element


def test_attr_absent_defaults_to_none() -> None:
    assert first("<a href='/x'>", "a").attr("title") is None


def test_attr_absent_returns_given_default() -> None:
    assert first("<a href='/x'>", "a").attr("title", "fallback") == "fallback"


def test_attr_default_is_keyword() -> None:
    assert first("<a href='/x'>", "a").attr("title", default="kw") == "kw"


def test_attr_present_ignores_default() -> None:
    assert first('<a href="/x">', "a").attr("href", "fallback") == "/x"


def test_attr_name_must_be_str() -> None:
    with pytest.raises(TypeError, match="attribute name must be a str"):
        first('<a href="/x">', "a").attr(123)  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


def test_attr_requires_a_name() -> None:
    with pytest.raises(TypeError):
        first('<a href="/x">', "a").attr()  # ty: ignore[missing-argument]  # omits a required argument on purpose to check the error


def test_attr_getall_over_a_selection_is_a_comprehension() -> None:
    doc = parse('<a href="/x">home</a><a href="/y">about</a>')
    assert [anchor.attr("href") for anchor in doc.select("a")] == ["/x", "/y"]


@pytest.mark.parametrize(
    ("html", "tag", "attr", "expected"),
    [
        pytest.param('<div class="a b">', "div", "class", ["a", "b"], id="class"),
        pytest.param('<link sizes="16x16 32x32">', "link", "sizes", ["16x16", "32x32"], id="sizes"),
        pytest.param('<a rel="next prefetch">', "a", "rel", ["next", "prefetch"], id="rel"),
        pytest.param('<a rev="made up">', "a", "rev", ["made", "up"], id="rev"),
        pytest.param("<table><tr><td headers='h1 h2'>", "td", "headers", ["h1", "h2"], id="headers"),
        pytest.param(
            '<iframe sandbox="allow-forms allow-popups">',
            "iframe",
            "sandbox",
            ["allow-forms", "allow-popups"],
            id="sandbox",
        ),
        pytest.param('<object archive="a.jar b.jar">', "object", "archive", ["a.jar", "b.jar"], id="archive"),
        pytest.param('<div dropzone="copy link">', "div", "dropzone", ["copy", "link"], id="dropzone"),
        pytest.param('<button accesskey="s">', "button", "accesskey", ["s"], id="accesskey"),
        pytest.param(
            '<form accept-charset="utf-8 latin-1">',
            "form",
            "accept-charset",
            ["utf-8", "latin-1"],
            id="accept-charset",
        ),
    ],
)
def test_token_list_attributes_split(
    find: Callable[[str, str], Element], html: str, tag: str, attr: str, expected: list[str]
) -> None:
    assert find(html, tag).attrs[attr] == expected


@pytest.mark.parametrize(
    ("html", "tag", "attr"),
    [
        pytest.param('<div dir="ltr">', "div", "dir", id="len3"),
        pytest.param('<div title="t">', "div", "title", id="len5"),
        pytest.param('<div content="c">', "div", "content", id="len7"),
        pytest.param('<div tabindex="0">', "div", "tabindex", id="len8"),
        pytest.param('<div translate="no">', "div", "translate", id="len9"),
        pytest.param('<div data-foobar123="x">', "div", "data-foobar123", id="len14"),
        pytest.param('<div id="main">', "div", "id", id="default-length"),
    ],
)
def test_non_token_attributes_stay_string(find: Callable[[str, str], Element], html: str, tag: str, attr: str) -> None:
    assert isinstance(find(html, tag).attrs[attr], str)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("  a   b  ", ["a", "b"], id="surrounding-and-internal"),
        pytest.param("solo", ["solo"], id="single-token"),
        pytest.param("   ", [], id="all-whitespace"),
        pytest.param("a\tb\nc\x0cd", ["a", "b", "c", "d"], id="every-ascii-whitespace"),
    ],
)
def test_class_whitespace_splitting(find: Callable[[str, str], Element], value: str, expected: list[str]) -> None:
    assert find(f'<div class="{value}">', "div").attrs["class"] == expected


@pytest.mark.parametrize(
    ("html", "tag", "attr", "expected"),
    [
        pytest.param("<div class>", "div", "class", [], id="valueless-token-list-name"),
        pytest.param('<div class="">', "div", "class", [], id="empty-value-token-list-name"),
        pytest.param("<input checked>", "input", "checked", "", id="valueless-plain-name"),
    ],
)
def test_valueless_attribute_is_empty(
    find: Callable[[str, str], Element], html: str, tag: str, attr: str, expected: str | list[str]
) -> None:
    # a valueless (or empty) attribute reads as the empty string, or the empty list for a token-list attribute
    assert find(html, tag).attrs[attr] == expected


def test_find_matches_token_attribute_by_whole_string() -> None:
    # find() compares the raw attribute value, so a token-list name is matched whole, not split.
    assert parse('<a rel="next">').find("a", rel="next") is not None
    assert parse('<a rel="next">').find("a", rel="nope") is None


def test_attribute_order_is_source_order(find: Callable[[str, str], Element]) -> None:
    assert list(find('<div id="a" class="x" data-z="1">', "div").attrs) == ["id", "class", "data-z"]


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("café", id="latin1-two-byte"),
        pytest.param("x中", id="bmp-three-byte"),
        pytest.param("x😀", id="astral-four-byte"),
    ],
)
def test_non_ascii_attribute_name_round_trips(find: Callable[[str, str], Element], name: str) -> None:
    element = find(f'<div {name}="v">', "div")
    assert element.attrs[name] == "v"
    assert element.html == f'<div {name}="v"></div>'


def test_many_dynamic_attribute_names_grow_the_table(find: Callable[[str, str], Element]) -> None:
    names = [f"data-x{index}" for index in range(20)]
    element = find(f"<div {' '.join(names)}>", "div")
    assert sorted(element.attrs) == sorted(names)
    assert all(element.attrs[name] == "" for name in names)  # ruff:ignore[compare-to-empty-string]  # exactly "", not None


def test_repeated_dynamic_attribute_name_reuses_atom(find: Callable[[str, str], Element]) -> None:
    markup = '<div data-x="1"></div><p data-x="2"></p>'
    assert find(markup, "div").attrs["data-x"] == "1"
    assert find(markup, "p").attrs["data-x"] == "2"


def test_attrs_supports_mapping_protocol(find: Callable[[str, str], Element]) -> None:
    attrs = find('<div class="x y">', "div").attrs
    assert attrs.get("class") == ["x", "y"]
    assert attrs.get("missing") is None
    assert "class" in attrs
    assert "missing" not in attrs


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("\ud800", id="high-surrogate"),
        pytest.param("\udfff", id="low-surrogate"),
        pytest.param("a\ud800b", id="surrogate-inside"),
        pytest.param("é\udc80", id="after-non-ascii"),
    ],
)
def test_attrs_keys_and_items_read_back_a_lone_surrogate_name(name: str) -> None:
    paragraph = parse(f"<p {name}='1' href='/x'>x</p>").find("p")
    assert paragraph is not None
    assert list(paragraph.attrs.keys()) == [name, "href"]
    assert list(paragraph.attrs.items()) == [(name, "1"), ("href", "/x")]


def test_xml_fragment_context_resolves_a_prefix_declared_above() -> None:
    root = parse_xml('<r xmlns:p="urn:p"><c/></r>').root
    assert root is not None
    context = root.find("c")
    assert context is not None
    context.set_inner_html("<p:d/>")
    assert context.serialize() == "<c><p:d></p:d></c>"


@pytest.mark.parametrize(
    ("html", "tag", "attrs", "markup"),
    [
        pytest.param(
            '<a href="1" href="2" href="3">x</a>',
            "a",
            {"href": "1"},
            '<a href="1">x</a>',
            id="repeated-value-first-wins",
        ),
        pytest.param(
            "<p id=first id=second>z</p>", "p", {"id": "first"}, '<p id="first">z</p>', id="unquoted-first-wins"
        ),
        pytest.param(
            "<span data-x data-x>w</span>", "span", {"data-x": ""}, '<span data-x="">w</span>', id="valueless"
        ),
    ],
)
def test_duplicate_attributes_drop_to_first(
    find: Callable[[str, str], Element], html: str, tag: str, attrs: dict[str, str | None], markup: str
) -> None:
    # WHATWG discards a later duplicate attribute name during tokenization, so the tree keeps
    # only the first occurrence (in storage, not just a view) and serializes a single copy.
    element = find(html, tag)
    assert dict(element.attrs) == attrs
    assert element.html == markup


def test_mathml_definitionurl_attribute_name_is_cased(find: Callable[[str, str], Element]) -> None:
    # WHATWG "adjust MathML attributes": definitionurl -> definitionURL, applied at construction
    # so the cased name lands in the tree and serialization, not only the #document debug format
    math = find("<math definitionURL='x'></math>", "math")
    assert dict(math.attrs) == {"definitionURL": "x"}
    assert math.html == '<math definitionURL="x"></math>'
    assert math.attrs["definitionURL"] == "x"
    assert math.attrs.get("definitionurl") == "x"  # foreign lookup stays case-insensitive
    assert "nope" not in math.attrs  # length mismatch in the foreign scan
    assert "abcdefghijklm" not in math.attrs  # same length as definitionURL, different name


def test_mathml_definitionurl_can_be_set_and_deleted_by_either_case(find: Callable[[str, str], Element]) -> None:
    math = find("<math definitionURL='x'></math>", "math")
    math.attrs["definitionURL"] = "y"  # updates the existing slot, no duplicate
    assert math.html == '<math definitionURL="y"></math>'
    del math.attrs["definitionurl"]
    assert math.html == "<math></math>"


def test_svg_definitionurl_attribute_stays_lowercase(find: Callable[[str, str], Element]) -> None:
    # definitionurl is only in the MathML adjust table, so on an SVG element it stays as written
    assert dict(find("<svg definitionURL='x'></svg>", "svg").attrs) == {"definitionurl": "x"}


def test_svg_attributes_are_cased(find: Callable[[str, str], Element]) -> None:
    # WHATWG "adjust SVG attributes": viewbox -> viewBox etc., applied at construction so the
    # cased name lands in the tree and serialization, not only the #document debug format
    svg = find("<svg viewBox='0' attributeName='y'></svg>", "svg")
    assert dict(svg.attrs) == {"viewBox": "0", "attributeName": "y"}
    assert svg.html == '<svg viewBox="0" attributeName="y"></svg>'
    assert svg.attrs["viewBox"] == "0"  # exact match
    assert svg.attrs.get("viewbox") == "0"  # foreign lookup stays case-insensitive
    assert "nope" not in svg.attrs  # length mismatch in the foreign scan
    assert "abcdefg" not in svg.attrs  # same length as viewBox, different name
    assert "class" not in svg.attrs  # interned atom, absent, falls through the foreign scan


def test_svg_attribute_can_be_set_and_deleted_by_either_case(find: Callable[[str, str], Element]) -> None:
    svg = find("<svg viewBox='0'></svg>", "svg")
    svg.attrs["viewbox"] = "9"  # updates the existing cased slot, no duplicate
    assert svg.html == '<svg viewBox="9"></svg>'
    del svg.attrs["viewbox"]
    assert svg.html == "<svg></svg>"


@pytest.mark.parametrize(
    ("html", "name", "expected"),
    [
        pytest.param('<div class="a b c">', "b", True, id="present-middle-token"),
        pytest.param('<div class="a b c">', "a", True, id="present-first-token"),
        pytest.param('<div class="a b c">', "c", True, id="present-last-token"),
        pytest.param('<div class="a b c">', "d", False, id="absent-same-length"),
        pytest.param('<div class="a b c">', "ab", False, id="absent-longer"),
        pytest.param('<div class="abc">', "ab", False, id="absent-shorter"),
        pytest.param("<div>", "a", False, id="no-class-attribute"),
        pytest.param("<div class>", "a", False, id="valueless-class"),
        pytest.param('<div class="">', "a", False, id="empty-class"),
        pytest.param('<div class="  a   b  ">', "a", True, id="ignores-surrounding-whitespace"),
        pytest.param('<div class="a b">', "", False, id="empty-name-never-matches"),
        pytest.param('<div class="a b">', "a b", False, id="whitespace-name-never-matches"),
    ],
)
def test_has_class(find: Callable[[str, str], Element], html: str, name: str, *, expected: bool) -> None:
    assert find(html, "div").has_class(name) is expected


@pytest.mark.parametrize(
    ("html", "ops", "expected"),
    [
        pytest.param("<div>", [("add_class", "active")], ["active"], id="add-to-bare-element"),
        pytest.param("<div class>", [("add_class", "active")], ["active"], id="add-to-valueless-class"),
        pytest.param('<div class="a b">', [("add_class", "c")], ["a", "b", "c"], id="add-appends-keeping-order"),
        pytest.param("<div>", [("add_class", "a"), ("add_class", "b")], ["a", "b"], id="add-chains-returning-self"),
        pytest.param('<div class="a b c">', [("remove_class", "b")], ["a", "c"], id="remove-present-token"),
        pytest.param('<div class="a b a c a">', [("remove_class", "a")], ["b", "c"], id="remove-every-occurrence"),
        pytest.param('<div class="a b">', [("remove_class", "a"), ("remove_class", "b")], [], id="remove-chains-empty"),
        pytest.param('<div class="a">', [("toggle_class", "b")], ["a", "b"], id="toggle-adds-when-absent"),
        pytest.param('<div class="a b">', [("toggle_class", "b")], ["a"], id="toggle-removes-when-present"),
        pytest.param("<div>", [("toggle_class", "open")], ["open"], id="toggle-on-bare-element-adds"),
        pytest.param(
            '<div class="a b">', [("toggle_class", "b"), ("toggle_class", "b")], ["a", "b"], id="toggle-twice-restores"
        ),
    ],
)
def test_class_mutation_result(
    find: Callable[[str, str], Element], html: str, ops: list[tuple[str, str]], expected: list[str]
) -> None:
    element = find(html, "div")
    result = element
    for op, name in ops:
        result = getattr(result, op)(name)  # each mutator returns the element, so the calls chain
    assert result is element
    assert element.attrs["class"] == expected


@pytest.mark.parametrize(
    ("html", "op", "name", "expected"),
    [
        # an existing or absent token is a no-op, so the raw value keeps its original whitespace
        pytest.param('<div class="a  b">', "add_class", "a", "a  b", id="add-existing-keeps-raw-value"),
        pytest.param('<div class="a  b">', "remove_class", "c", "a  b", id="remove-absent-keeps-raw-value"),
        # an actual change rewrites the value with single-space separators, collapsing redundant whitespace
        pytest.param('<div class="  a   b  ">', "add_class", "c", "a b c", id="add-collapses-whitespace-on-write"),
    ],
)
def test_class_mutation_raw_value(
    find: Callable[[str, str], Element], html: str, op: str, name: str, expected: str
) -> None:
    assert getattr(find(html, "div"), op)(name).attr("class") == expected


def test_remove_last_token_leaves_empty_class(find: Callable[[str, str], Element]) -> None:
    element = find('<div class="only">', "div")
    element.remove_class("only")
    assert "class" in element.attrs
    assert element.attrs["class"] == []
    assert element.html == '<div class=""></div>'


def test_remove_on_element_without_class_is_a_noop(find: Callable[[str, str], Element]) -> None:
    element = find("<div>", "div")
    element.remove_class("a")
    assert "class" not in element.attrs


@pytest.mark.parametrize("op", ["add_class", "remove_class", "toggle_class"])
@pytest.mark.parametrize(
    ("name", "match"),
    [
        pytest.param("", "class name must not be empty", id="empty"),
        pytest.param("a b", "class name must not contain whitespace", id="whitespace"),
    ],
)
def test_class_mutation_rejects_invalid_name(
    find: Callable[[str, str], Element], op: str, name: str, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        getattr(find("<div>", "div"), op)(name)


@pytest.mark.parametrize("op", ["has_class", "add_class", "remove_class", "toggle_class"])
def test_class_method_rejects_non_str_name(find: Callable[[str, str], Element], op: str) -> None:
    with pytest.raises(TypeError, match="class name must be a str"):
        getattr(find('<div class="a">', "div"), op)(1)


def test_checked_reads_the_attribute() -> None:
    assert _control("<input type=checkbox checked>", "input").checked is True


def _control(markup: str, selector: str) -> Element:
    element = parse(markup).find(selector)
    assert element is not None
    return element


def test_unchecked_reads_false() -> None:
    assert _control("<input type=checkbox>", "input").checked is False


def test_non_control_reads_false() -> None:
    assert _control("<div></div>", "div").checked is False


def test_set_checked_true_adds_the_attribute() -> None:
    field = _control("<input type=checkbox>", "input")
    field.checked = True
    assert field.checked is True
    assert field.html == '<input type="checkbox" checked="">'


def test_set_checked_false_removes_the_attribute() -> None:
    field = _control("<input type=checkbox checked>", "input")
    field.checked = False
    assert field.checked is False
    assert field.html == '<input type="checkbox">'


def test_set_checked_accepts_truthy_values() -> None:
    field = _control("<input type=radio>", "input")
    setattr(field, "checked", 1)  # ruff:ignore[setattr-with-constant]  # ty rejects the deliberate invalid value; setattr keeps the runtime check under test
    assert field.checked is True


def test_set_checked_propagates_a_failing_bool() -> None:
    class Boom:
        def __bool__(self) -> bool:
            msg = "nope"
            raise ValueError(msg)

    field = _control("<input type=checkbox>", "input")
    with pytest.raises(ValueError, match="nope"):
        setattr(field, "checked", Boom())  # ruff:ignore[setattr-with-constant]  # ty rejects the deliberate invalid value; setattr keeps the runtime check under test


def test_set_checked_on_a_text_input_raises() -> None:
    field = _control("<input type=text>", "input")
    with pytest.raises(TypeError, match="checkbox or radio"):
        field.checked = True


def test_set_checked_on_a_typeless_input_raises() -> None:
    field = _control("<input>", "input")
    with pytest.raises(TypeError, match="checkbox or radio"):
        field.checked = True


def test_set_checked_on_a_valueless_type_input_raises() -> None:
    field = _control("<input type>", "input")
    with pytest.raises(TypeError, match="checkbox or radio"):
        field.checked = True


def test_set_checked_on_a_non_input_raises() -> None:
    element = _control("<div></div>", "div")
    with pytest.raises(TypeError, match="checkbox or radio"):
        element.checked = True


def test_delete_checked_raises() -> None:
    field = _control("<input type=checkbox checked>", "input")
    with pytest.raises(TypeError, match="cannot delete checked"):
        delattr(field, "checked")  # ruff:ignore[delattr-with-constant]  # ty rejects deleting this property; delattr keeps the runtime check under test


def test_checking_a_radio_clears_the_group() -> None:
    form = _control(
        "<form><input type=radio name=size value=s checked>"
        "<input type=radio name=size value=m>"
        "<input type=radio name=size value=l></form>",
        "form",
    )
    radios = form.find_all("input")
    radios[1].checked = True
    assert [radio.checked for radio in radios] == [False, True, False]


def test_checking_a_radio_leaves_other_names_alone() -> None:
    form = _control(
        "<form><input type=radio name=a value=1 checked>"
        "<input type=radio name=b value=2 checked>"
        "<input type=radio name=size value=3 checked></form>",
        "form",
    )
    radios = form.find_all("input")
    radios[0].checked = True  # name "a" matches neither the same-length "b" nor the longer "size"
    assert [radio.checked for radio in radios] == [True, True, True]


def test_checking_a_nameless_radio_clears_nothing() -> None:
    form = _control(
        "<form><input type=radio value=1 checked><input type=radio value=2></form>",
        "form",
    )
    radios = form.find_all("input")
    radios[1].checked = True
    assert [radio.checked for radio in radios] == [True, True]


def test_checking_a_valueless_named_radio_clears_nothing() -> None:
    form = _control(
        "<form><input type=radio name value=1 checked><input type=radio name value=2></form>",
        "form",
    )
    radios = form.find_all("input")
    radios[1].checked = True
    assert [radio.checked for radio in radios] == [True, True]


def test_checking_a_blank_named_radio_clears_nothing() -> None:
    form = parse("<form></form>").find("form")
    assert form is not None
    first = Element("input", {"type": "radio", "name": "", "value": "1", "checked": None})
    second = Element("input", {"type": "radio", "name": "", "value": "2"})
    form.extend([first, second])  # an empty string name is a real but blank name, distinct from a valueless one
    second.checked = True
    assert [first.checked, second.checked] == [True, True]


def test_radio_group_skips_unrelated_controls_in_scope() -> None:
    form = _control(
        "<form>"
        "<input type=radio name=s value=a checked>"  # target
        "<input type=radio name=s value=b checked>"  # same name -> cleared
        "<input type=radio name=x value=c checked>"  # same-length name -> kept
        "<input type=radio name=size value=d checked>"  # different-length name -> kept
        "<input type=radio value=e checked>"  # no name -> kept
        "<input type=radio name value=f checked>"  # valueless name -> kept
        "<input type=checkbox name=s value=g checked>"  # not a radio -> kept
        "<input type=text name=s value=h>"  # not a radio -> untouched
        "<label>pick</label>"  # not an input -> untouched
        "</form>",
        "form",
    )
    radios = form.find_all("input")
    radios[0].checked = True
    assert [field.checked for field in radios] == [True, False, True, True, True, True, True, False]


def test_radio_group_falls_back_to_the_document() -> None:
    radios = parse("<input type=radio name=g value=1 checked><input type=radio name=g value=2>").find_all("input")
    radios[1].checked = True
    assert [radio.checked for radio in radios] == [False, True]


def test_radio_group_is_scoped_to_the_owning_form() -> None:
    document = parse(
        "<input type=radio name=g value=outside checked><form><input type=radio name=g value=inside></form>"
    )
    form = document.find("form")
    assert form is not None
    inside = form.find("input")
    assert inside is not None
    inside.checked = True
    outside = document.find_all("input")[0]
    assert outside.checked is True
    assert inside.checked is True


def test_unchecking_a_radio_leaves_the_group() -> None:
    form = _control(
        "<form><input type=radio name=s value=1 checked><input type=radio name=s value=2 checked></form>",
        "form",
    )
    radios = form.find_all("input")
    radios[0].checked = False
    assert [radio.checked for radio in radios] == [False, True]


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param("<input name=q value=hello>", "hello", id="text-value"),
        pytest.param("<input name=q>", "", id="text-missing-value"),
        pytest.param("<input type=hidden value=tok>", "tok", id="hidden"),
        pytest.param("<input type=checkbox>", "on", id="checkbox-default-on"),
        pytest.param("<input type=checkbox value=yes>", "yes", id="checkbox-explicit"),
        pytest.param("<input type=radio>", "on", id="radio-default-on"),
        pytest.param("<input type=Checkbox value=x>", "x", id="checkbox-case-insensitive"),
        pytest.param("<input type=checkbox value>", "", id="checkbox-empty-valueless"),
        pytest.param("<input type=che value=x>", "x", id="type-shorter-than-keyword"),
        pytest.param("<input type=checkboxx value=x>", "x", id="type-longer-than-keyword"),
        pytest.param("<input type value=x>", "x", id="valueless-type"),
    ],
)
def test_input_field_value(markup: str, expected: str) -> None:
    assert _tree_field_value_control(markup, "input").field_value == expected


def _tree_field_value_control(markup: str, selector: str) -> Element:
    element = parse(markup).find(selector)
    assert element is not None
    return element


def test_textarea_field_value_is_its_text() -> None:
    assert _tree_field_value_control("<textarea> hi there </textarea>", "textarea").field_value == " hi there "


def test_button_field_value() -> None:
    assert _tree_field_value_control("<button value=go>Go</button>", "button").field_value == "go"


def test_button_field_value_defaults_empty() -> None:
    assert _tree_field_value_control("<button>Go</button>", "button").field_value == ""  # ruff:ignore[compare-to-empty-string]  # the field value is a string by contract; the test checks the empty default


@pytest.mark.parametrize("foreign", ["svg", "math"])
@pytest.mark.parametrize("control", ["input", "textarea", "select", "option"])
def test_foreign_element_named_like_a_control_has_no_field_value(foreign: str, control: str) -> None:
    element = _tree_field_value_control(f"<{foreign}><{control} value=a selected>t</{control}></{foreign}>", control)
    assert element.field_value is None
    with pytest.raises(TypeError, match="can only be set on a form control"):
        element.field_value = "b"


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param("<option value=r>Red</option>", "r", id="value-attribute"),
        pytest.param("<option> Red </option>", "Red", id="text-stripped"),
        pytest.param("<option value>Red</option>", "", id="empty-valueless"),
    ],
)
def test_option_field_value(markup: str, expected: str) -> None:
    assert _tree_field_value_control(markup, "option").field_value == expected


def test_single_select_returns_the_selected_option() -> None:
    select = _tree_field_value_control("<select><option value=r>Red<option value=g selected>Green</select>", "select")
    assert select.field_value == "g"


def test_single_select_defaults_to_the_first_option() -> None:
    select = _tree_field_value_control("<select><option value=r>Red<option value=g>Green</select>", "select")
    assert select.field_value == "r"


def test_single_select_last_selected_wins() -> None:
    select = _tree_field_value_control(
        "<select><option value=r selected>Red<option value=g selected>Green</select>", "select"
    )
    assert select.field_value == "g"


def test_empty_single_select_is_none() -> None:
    assert _tree_field_value_control("<select></select>", "select").field_value is None


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        pytest.param("1", "a", id="display-size-1-defaults-to-first"),
        pytest.param("4", None, id="display-size-4-has-no-default"),
    ],
)
def test_single_select_default_only_when_display_size_is_one(size: str, expected: str | None) -> None:
    select = _tree_field_value_control(f"<select size={size}><option value=a><option value=b></select>", "select")
    assert select.field_value == expected


def test_single_select_default_skips_an_optgroup_disabled_option() -> None:
    select = _tree_field_value_control(
        "<select><optgroup disabled><option value=a>A</optgroup><option value=b>B</select>", "select"
    )
    assert select.field_value == "b"


def test_single_select_keeps_a_disabled_selected_option() -> None:
    select = _tree_field_value_control("<select><option value=a disabled selected><option value=b></select>", "select")
    assert select.field_value == "a"


def test_multiple_select_returns_the_selected_list() -> None:
    select = _tree_field_value_control(
        "<select multiple><option value=a selected>A<option value=b><option value=c selected>C</select>", "select"
    )
    assert select.field_value == ["a", "c"]


def test_multiple_select_lists_an_option_nested_in_an_option_once() -> None:
    select = _tree_field_value_control(
        "<select multiple><option selected>a<div><option selected>b</div></option><option selected>c</select>",
        "select",
    )
    assert select.field_value == ["ab", "c"]


def test_multiple_select_with_no_selection_is_empty() -> None:
    select = _tree_field_value_control("<select multiple><option value=a>A<option value=b>B</select>", "select")
    assert select.field_value == []


def test_non_control_field_value_is_none() -> None:
    assert _tree_field_value_control("<div>hi</div>", "div").field_value is None


def test_set_input_value_writes_the_attribute() -> None:
    field = _tree_field_value_control("<input name=q value=old>", "input")
    field.field_value = "new"
    assert (field.field_value, field.html) == ("new", '<input name="q" value="new">')


def test_set_input_value_to_none_removes_the_attribute() -> None:
    field = _tree_field_value_control("<input name=q value=old>", "input")
    field.field_value = None
    assert field.html == '<input name="q">'


def test_delete_input_value_removes_the_attribute() -> None:
    field = _tree_field_value_control("<input name=q value=old>", "input")
    delattr(field, "field_value")  # ruff:ignore[delattr-with-constant]  # ty rejects deleting this property; delattr keeps the runtime check under test
    assert field.html == '<input name="q">'


def test_set_input_value_rejects_non_str() -> None:
    field = _tree_field_value_control("<input name=q>", "input")
    with pytest.raises(TypeError, match="must be a str or None"):
        setattr(field, "field_value", 5)  # ruff:ignore[setattr-with-constant]  # ty rejects the deliberate invalid value; setattr keeps the runtime check under test


def test_set_textarea_value_replaces_text() -> None:
    field = _tree_field_value_control("<textarea>old</textarea>", "textarea")
    field.field_value = "new"
    assert (field.field_value, field.html) == ("new", "<textarea>new</textarea>")


def test_set_textarea_value_to_none_clears_it() -> None:
    field = _tree_field_value_control("<textarea>old</textarea>", "textarea")
    field.field_value = None
    # the field value is a string by contract; the test checks the empty default
    assert (field.field_value, field.html) == ("", "<textarea></textarea>")


def test_set_textarea_value_rejects_a_list() -> None:
    field = _tree_field_value_control("<textarea></textarea>", "textarea")
    with pytest.raises(TypeError, match="must be a str or None"):
        field.field_value = ["x"]


def test_set_single_select_selects_the_match() -> None:
    select = _tree_field_value_control("<select><option value=r selected>Red<option value=g>Green</select>", "select")
    select.field_value = "g"
    assert (select.field_value, select.html) == (
        "g",
        '<select><option value="r">Red</option><option value="g" selected="">Green</option></select>',
    )


def test_set_single_select_only_selects_the_first_match() -> None:
    select = _tree_field_value_control("<select><option value=x>One<option value=x>Two</select>", "select")
    select.field_value = "x"
    options = select.find_all("option")
    assert [option.checked for option in options] == [False, False]
    assert "selected" in options[0].attrs
    assert "selected" not in options[1].attrs


def test_set_single_select_to_none_clears_all() -> None:
    select = _tree_field_value_control("<select><option value=r selected>Red<option value=g>Green</select>", "select")
    select.field_value = None
    assert "selected" not in select.find_all("option")[0].attrs


def test_set_single_select_rejects_a_list() -> None:
    select = _tree_field_value_control("<select><option value=r>Red</select>", "select")
    with pytest.raises(TypeError, match="single select must be a str or None"):
        select.field_value = ["r"]


def test_set_multiple_select_selects_each_match() -> None:
    select = _tree_field_value_control(
        "<select multiple><option value=a>A<option value=b>B<option value=c>C</select>", "select"
    )
    select.field_value = ["a", "c"]
    assert select.field_value == ["a", "c"]


def test_set_multiple_select_deselects_the_rest() -> None:
    select = _tree_field_value_control(
        "<select multiple><option value=a selected>A<option value=b selected>B</select>", "select"
    )
    select.field_value = ["a"]
    assert select.field_value == ["a"]


def test_set_multiple_select_leaves_an_option_nested_in_an_option_alone() -> None:
    select = _tree_field_value_control(
        "<select multiple><option>a<div><option>b</div></option><option>c</select>", "select"
    )
    select.field_value = ["b", "c"]
    assert ["selected" in option.attrs for option in select.find_all("option")] == [False, False, True]


def test_set_multiple_select_stops_at_an_option_detached_during_the_walk() -> None:
    select = _tree_field_value_control("<select multiple><option>a<option>b</select>", "select")
    option = select.find_all("option")[0]

    class Detaching(str):  # ruff:ignore[subclass-builtin]  # the wanted-value set compares real str members
        __slots__ = ()

        def __eq__(self, other: object) -> bool:
            option.extract()
            return str(self) == other

        __hash__ = str.__hash__

    select.field_value = [Detaching("a"), "b"]
    assert (option.parent, option.html, select.html) == (
        None,
        '<option selected="">a</option>',
        '<select multiple=""><option>b</option></select>',
    )


def test_set_multiple_select_rejects_a_bare_str() -> None:
    select = _tree_field_value_control("<select multiple><option value=a>A</select>", "select")
    with pytest.raises(TypeError, match="multiple select must be a list of str or None"):
        select.field_value = "a"


def test_set_multiple_select_rejects_non_str_member() -> None:
    select = _tree_field_value_control("<select multiple><option value=a>A</select>", "select")
    with pytest.raises(TypeError, match="multiple select must be a list of str or None"):
        setattr(select, "field_value", [1])  # ruff:ignore[setattr-with-constant]  # ty rejects the deliberate invalid value; setattr keeps the runtime check under test


def test_set_field_value_on_non_control_raises() -> None:
    element = _tree_field_value_control("<div></div>", "div")
    with pytest.raises(TypeError, match="can only be set on a form control"):
        element.field_value = "x"


def test_option_value_strips_whitespace_only_text() -> None:
    select = _tree_field_value_control("<select><option selected>   </option></select>", "select")
    assert select.field_value == ""  # ruff:ignore[compare-to-empty-string]  # the field value is a string by contract; the test checks the empty default


def test_select_skips_an_optgroup_wrapper() -> None:
    select = _tree_field_value_control(
        "<select><optgroup label=g><option value=a selected>A</optgroup></select>", "select"
    )
    assert select.field_value == "a"


def test_delete_textarea_value_clears_it() -> None:
    field = _tree_field_value_control("<textarea>old</textarea>", "textarea")
    delattr(field, "field_value")  # ruff:ignore[delattr-with-constant]  # ty rejects deleting this property; delattr keeps the runtime check under test
    assert field.html == "<textarea></textarea>"


def test_delete_single_select_value_clears_all() -> None:
    select = _tree_field_value_control("<select><option value=r selected>Red<option value=g>Green</select>", "select")
    delattr(select, "field_value")  # ruff:ignore[delattr-with-constant]  # ty rejects deleting this property; delattr keeps the runtime check under test
    assert "selected" not in select.find_all("option")[0].attrs


def test_a_blank_string_named_control_is_skipped() -> None:
    form = _form("<form></form>")
    form.append(Element("input", {"name": "", "value": "y"}))  # an empty-string name is still no name
    assert form.form_data() == []


def _form(markup: str) -> Element:
    form = parse(markup).find("form")
    assert form is not None
    return form


def test_text_and_hidden_inputs_are_submitted() -> None:
    form = _form("<form><input name=q value=hello><input name=tok type=hidden value=abc></form>")
    assert form.form_data() == [("q", "hello"), ("tok", "abc")]


def test_unnamed_controls_are_skipped() -> None:
    assert _form("<form><input value=x><input name='' value=y><input name value=z></form>").form_data() == []


def test_controls_nested_in_plain_wrappers_are_found() -> None:
    form = _form("<form><div><p><input name=q value=ok></p></div></form>")
    assert form.form_data() == [("q", "ok")]


def test_checkbox_only_submits_when_checked() -> None:
    form = _form("<form><input name=a type=checkbox value=1 checked><input name=b type=checkbox value=2></form>")
    assert form.form_data() == [("a", "1")]


def test_checkbox_without_value_submits_on() -> None:
    assert _form("<form><input name=a type=checkbox checked></form>").form_data() == [("a", "on")]


def test_radio_only_submits_the_checked_one() -> None:
    form = _form(
        "<form><input name=s type=radio value=s><input name=s type=radio value=m checked>"
        "<input name=s type=radio value=l></form>"
    )
    assert form.form_data() == [("s", "m")]


@pytest.mark.parametrize("button_type", ["submit", "reset", "button", "image", "file"])
def test_buttons_and_files_are_skipped(button_type: str) -> None:
    form = _form(f"<form><input name=b type={button_type} value=x><input name=q value=ok></form>")
    assert form.form_data() == [("q", "ok")]


def test_button_element_is_skipped() -> None:
    assert _form("<form><button name=b value=x>Go</button></form>").form_data() == []


def test_textarea_submits_its_text() -> None:
    assert _form("<form><textarea name=bio>hi there</textarea></form>").form_data() == [("bio", "hi there")]


def test_disabled_controls_are_skipped() -> None:
    assert _form("<form><input name=a value=1 disabled><input name=b value=2></form>").form_data() == [("b", "2")]


def test_a_disabled_fieldset_skips_its_controls() -> None:
    form = _form("<form><fieldset disabled><input name=a value=1></fieldset><input name=b value=2></form>")
    assert form.form_data() == [("b", "2")]


def test_a_disabled_fieldset_keeps_controls_inside_its_first_legend() -> None:
    form = _form(
        "<form><fieldset disabled><legend><input name=a value=1></legend><input name=b value=2></fieldset></form>"
    )
    assert form.form_data() == [("a", "1")]


def test_a_disabled_fieldset_skips_controls_inside_later_legends() -> None:
    form = _form(
        "<form><fieldset disabled><legend>x</legend><legend><input name=a value=1></legend>"
        "<input name=b value=2></fieldset></form>"
    )
    assert form.form_data() == []


def test_an_enabled_fieldset_keeps_its_controls() -> None:
    form = _form("<form><fieldset><input name=a value=1></fieldset></form>")
    assert form.form_data() == [("a", "1")]


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param(
            "<svg><fieldset disabled><foreignObject><input name=a value=1></foreignObject></fieldset></svg>",
            id="svg-fieldset",
        ),
        pytest.param("<math><fieldset disabled><mi><input name=a value=1></mi></fieldset></math>", id="math-fieldset"),
    ],
)
def test_a_foreign_fieldset_does_not_disable_its_controls(markup: str) -> None:
    form = _form(f"<form>{markup}<input name=b value=2></form>")
    assert form.form_data() == [("a", "1"), ("b", "2")]


def test_an_html_fieldset_inside_a_foreign_element_still_disables_its_controls() -> None:
    form = _form(
        "<form><svg><foreignObject><fieldset disabled><input name=a value=1></fieldset></foreignObject></svg>"
        "<input name=b value=2></form>"
    )
    assert form.form_data() == [("b", "2")]


def test_single_select_submits_the_selected_option() -> None:
    form = _form("<form><select name=c><option value=r>Red<option value=g selected>Green</select></form>")
    assert form.form_data() == [("c", "g")]


def test_tree_form_data_single_select_defaults_to_the_first_option() -> None:
    form = _form("<form><select name=c><option value=r>Red<option value=g>Green</select></form>")
    assert form.form_data() == [("c", "r")]


def test_single_select_skips_a_disabled_default() -> None:
    form = _form("<form><select name=c><option value=r disabled>Red<option value=g>Green</select></form>")
    assert form.form_data() == [("c", "g")]


def test_an_empty_select_submits_nothing() -> None:
    assert _form("<form><select name=c></select></form>").form_data() == []


def test_multiple_select_submits_each_selected_option() -> None:
    form = _form(
        "<form><select name=t multiple><option value=a selected>A<option value=b>"
        "<option value=c selected>C</select></form>"
    )
    assert form.form_data() == [("t", "a"), ("t", "c")]


def test_multiple_select_skips_disabled_options() -> None:
    form = _form(
        "<form><select name=t multiple><option value=a selected disabled>A<option value=b selected>B</select></form>"
    )
    assert form.form_data() == [("t", "b")]


def test_tree_form_data_single_select_default_skips_an_optgroup_disabled_option() -> None:
    form = _form(
        "<form><select name=s><optgroup disabled><option value=a>A</optgroup><option value=b>B</select></form>"
    )
    assert form.form_data() == [("s", "b")]


def test_multiple_select_skips_optgroup_disabled_options() -> None:
    form = _form(
        "<form><select name=t multiple><optgroup disabled><option value=a selected>A</optgroup>"
        "<option value=b selected>B</select></form>"
    )
    assert form.form_data() == [("t", "b")]


@pytest.mark.parametrize(
    ("outer", "inner", "expected"),
    [
        pytest.param("", "", ["a", "b", "c", "d"], id="neither"),
        pytest.param(" disabled", "", ["b", "d"], id="outer"),
        pytest.param("", " disabled", ["a", "c", "d"], id="inner"),
        pytest.param(" disabled", " disabled", ["d"], id="both"),
    ],
)
def test_select_reads_each_option_against_its_own_optgroup_when_groups_nest(
    outer: str, inner: str, expected: list[str]
) -> None:
    # the second optgroup sits inside the first one through a div, so its option comes between two of the first's
    form: Final[Element] = _form(
        f"<form><select name=t multiple><optgroup{outer}><option value=a selected></option><div><optgroup{inner}>"
        "<option value=b selected></optgroup></div><option value=c selected></optgroup><option value=d selected>"
        "</select></form>"
    )
    select: Final[Element | None] = form.find("select")
    assert select is not None
    options: Final[list[Element]] = form.find_all("option")
    groups: Final[list[Element]] = form.find_all("optgroup")
    assert [option.parent for option in options] == [groups[0], groups[1], groups[0], select]
    assert form.form_data() == [("t", value) for value in expected]
    del select.attrs["multiple"]
    for option in options:
        del option.attrs["selected"]
    assert form.form_data() == [("t", expected[0])]
    assert select.field_value == expected[0]


def test_select_reads_optgroups_nested_deeper_than_the_parser_builds() -> None:
    # each group holds an option, the next group, and another option; every third group is disabled
    depth: Final[int] = 600
    group: Element = Element("optgroup", {}, [])
    for level in reversed(range(depth)):
        children: list[Node] = [
            Element("option", {"value": f"before{level}", "selected": None}),
            group,
            Element("option", {"value": f"after{level}", "selected": None}),
        ]
        group = Element("optgroup", {"disabled": None} if level % 3 == 0 else {}, children)
    form: Final[Element] = Element("form", {}, [Element("select", {"name": "t", "multiple": None}, [group])])
    enabled: Final[list[int]] = [level for level in range(depth) if level % 3]
    assert form.form_data() == [
        *(("t", f"before{level}") for level in enabled),
        *(("t", f"after{level}") for level in reversed(enabled)),
    ]


@pytest.mark.parametrize(
    ("multiple", "expected"),
    [pytest.param(True, [], id="multiple"), pytest.param(False, None, id="single")],
)
@pytest.mark.parametrize(
    "options",
    [
        pytest.param("<option>", id="one-group"),
        pytest.param("<option></option><div><optgroup disabled><option></optgroup></div>", id="nested-groups"),
    ],
)
def test_select_with_many_optgroup_attributes_is_read_in_linear_time(
    work_steps: WorkSteps, options: str, *, multiple: bool, expected: list[str] | None
) -> None:
    assert _disabled_group_select(2, options, multiple=multiple)() == ([], expected)
    work_steps.assert_linear(lambda count: _disabled_group_select(count, options, multiple=multiple), (500, 2000))


def _disabled_group_select(count: int, options: str, *, multiple: bool) -> Callable[[], object]:
    attributes: Final[str] = " ".join(f"a{index}" for index in range(count))
    form: Final[Element] = _form(
        f"<form><select multiple name=s><optgroup {attributes} disabled>{options * count}</select>"
    )
    select: Final[Element | None] = form.find("select")
    assert select is not None
    if not multiple:  # parsed as a multiple select either way, which the tree builder resolves no default option for
        del select.attrs["multiple"]
    return lambda: (form.form_data(), select.field_value)


def test_form_data_with_many_fieldset_attributes_and_legends_is_linear_time(work_steps: WorkSteps) -> None:
    assert _fieldset_with_legends(2)() == [("a", "1")]
    work_steps.assert_linear(_fieldset_with_legends, (500, 2000))


def _fieldset_with_legends(count: int) -> Callable[[], object]:
    attributes: Final[str] = " ".join(f"a{index}" for index in range(count))
    form: Final[Element] = _form(
        f"<form><fieldset {attributes}>{'<legend></legend>' * count}<input name=a value=1></form>"
    )
    return form.form_data


def test_form_data_skips_a_disabled_fieldset_after_its_first_legend_only() -> None:
    form: Final[Element] = _form(
        "<form><fieldset disabled><input name=a><legend><input name=b></legend><input name=c>"
        "<legend><input name=d></legend><input name=e></fieldset>"
        "<fieldset><legend><input name=f></legend><input name=g><legend><input name=h></legend><input name=i>"
        "</fieldset><input name=j></form>"
    )
    assert [name for name, _value in form.form_data()] == ["b", "f", "g", "h", "i", "j"]


@pytest.mark.parametrize(
    ("attr", "expected"),
    [
        pytest.param("size=1", [("s", "a")], id="display-size-1"),
        pytest.param("size=4", [], id="display-size-4"),
        pytest.param('size=" 4"', [], id="leading-whitespace-parsed"),
        pytest.param('size="  "', [("s", "a")], id="all-whitespace-falls-to-default"),
        pytest.param('size="x"', [("s", "a")], id="non-numeric-falls-to-default"),
        pytest.param('size="-1"', [("s", "a")], id="leading-non-digit-falls-to-default"),
        pytest.param('size="99999"', [], id="huge-size-clamped-not-one"),
        pytest.param("size", [("s", "a")], id="valueless-falls-to-default"),
    ],
)
def test_select_default_first_only_when_display_size_is_one(attr: str, expected: list[tuple[str, str]]) -> None:
    form = _form(f"<form><select name=s {attr}><option value=a><option value=b></select></form>")
    assert form.form_data() == expected


def test_select_with_only_a_disabled_selected_option_submits_nothing() -> None:
    form = _form("<form><select name=s><option value=a disabled selected><option value=b></select></form>")
    assert form.form_data() == []


def test_multiple_select_pairs_share_one_name_str() -> None:
    form = _form("<form><select multiple name=color><option selected>a<option disabled selected>b<option selected>c")
    pairs = form.form_data()
    assert pairs == [("color", "a"), ("color", "c")]
    assert pairs[0][0] is pairs[1][0]


def test_form_data_ignores_controls_inside_a_template() -> None:
    form = _form("<form><template><input name=t value=1></template><input name=a value=2></form>")
    assert form.form_data() == [("a", "2")]


def test_form_data_ignores_controls_nested_deep_inside_a_template() -> None:
    form = _form("<form><template><div><input name=t value=1></div></template><input name=a value=2></form>")
    assert form.form_data() == [("a", "2")]


def test_form_data_skips_a_trailing_template() -> None:
    form = _form("<form><input name=a value=2><template><input name=t value=1></template></form>")
    assert form.form_data() == [("a", "2")]


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param(
            "<select multiple name=s><option selected>a<div><option selected>b",
            [("s", "ab")],
            id="option-in-option",
        ),
        pytest.param(
            "<select multiple name=s><optgroup><option selected>a<div><option selected>b</div></option></optgroup>"
            "<option selected>c",
            [("s", "ab"), ("s", "c")],
            id="option-in-grouped-option",
        ),
        pytest.param(
            "<select name=s><option>a<div><option selected>b</div></option><option>c",
            [("s", "ab")],
            id="option-in-option-single",
        ),
        pytest.param(
            "<select multiple name=s><object><select multiple name=t><option selected>a</select></object>"
            "<option selected>b",
            [("s", "b"), ("t", "a")],
            id="select-in-select",
        ),
        pytest.param(
            "<select multiple name=s><datalist><option selected>a</datalist><option selected>b",
            [("s", "b")],
            id="option-in-datalist",
        ),
        pytest.param(
            "<select multiple name=s><template><option selected>a</template><option selected>b",
            [("s", "b")],
            id="option-in-template",
        ),
    ],
)
def test_form_data_submits_an_option_for_its_nearest_select_only(markup: str, expected: list[tuple[str, str]]) -> None:
    assert _form(f"<form>{markup}").form_data() == expected


def test_form_data_skips_an_option_inside_an_hr() -> None:
    form = _form("<form><select multiple name=s><hr><option selected>b</select></form>")
    form.select("hr")[0].append(Element("option", {"selected": "", "value": "a"}))
    assert form.form_data() == [("s", "b")]


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param(
            f"{'<select multiple name=s><object>' * 100}{'<option selected><div>' * 100}x", [("s", "x")], id="html"
        ),
        # in SVG the same names are ordinary elements that nest freely and are no controls at all
        pytest.param(f"<svg>{'<select multiple name=s>' * 200}{'<option selected>' * 200}x", [], id="svg"),
    ],
)
def test_form_data_does_not_multiply_nested_selects_by_nested_options(
    markup: str, expected: list[tuple[str, str]]
) -> None:
    assert _form(f"<form>{markup}").form_data() == expected


@pytest.mark.parametrize("foreign", ["svg", "math"])
def test_form_data_ignores_foreign_elements_named_like_controls(foreign: str) -> None:
    # in foreign content these are ordinary elements that nest, so each once submitted the text of all below it
    form = _form(
        f"<form><{foreign}><input name=i value=1><textarea name=note>one<textarea name=note>two<select name=s><option>o"
        f"</{foreign}><input name=a value=2></form>"
    )
    assert form.form_data() == [("a", "2")]


@pytest.mark.parametrize("foreign", ["svg", "math"])
def test_select_ignores_foreign_elements_named_option(foreign: str) -> None:
    form = _form(
        f"<form><select multiple name=s><option selected>p<{foreign}><option selected>q<option selected>r"
        f"</{foreign}></select></form>"
    )
    assert form.form_data() == [("s", "pqr")]
    select = form.find("select")
    assert select is not None
    assert select.field_value == ["pqr"]


@pytest.mark.parametrize("foreign", ["svg", "math"])
def test_select_skips_a_foreign_option_and_lists_the_html_options(foreign: str) -> None:
    form = _form(f"<form><select multiple name=s><{foreign}><option selected>x</option></{foreign}><option selected>y")
    assert form.form_data() == [("s", "y")]


def test_form_data_keeps_html_controls_inside_foreign_content() -> None:
    form = _form("<form><svg><foreignObject><input name=a value=1></foreignObject></svg></form>")
    assert form.form_data() == [("a", "1")]


def test_option_value_falls_back_to_text() -> None:
    form = _form("<form><select name=c><option selected> Green </select></form>")
    assert form.form_data() == [("c", "Green")]


def test_pairs_keep_document_order() -> None:
    form = _form("<form><input name=z value=1><input name=a value=2></form>")
    assert form.form_data() == [("z", "1"), ("a", "2")]


def test_form_data_on_a_non_form_raises() -> None:
    element = parse("<div></div>").find("div")
    assert element is not None
    with pytest.raises(TypeError, match="can only be called on a form element"):
        element.form_data()


def test_attrs_is_a_live_view() -> None:
    element = _div()
    element.attrs["data-z"] = "1"  # mutating the view rewrites the element
    assert element.html == '<div id="a" class="x y" data-z="1"></div>'


def _div(markup: str = '<div id="a" class="x y">') -> Element:
    element = parse(markup).find("div")
    assert element is not None
    return element


def test_attrs_set_replaces_an_existing_value() -> None:
    element = _div()
    element.attrs["class"] = ["p", "q"]  # a list joins like construction does
    assert element.html == '<div id="a" class="p q"></div>'
    assert element.attrs["class"] == ["p", "q"]


def test_attrs_set_valueless_and_empty() -> None:
    element = parse("<input>").find("input")
    assert element is not None
    element.attrs["disabled"] = None  # None sets an empty (valueless) attribute
    element.attrs["value"] = ""
    assert element.html == '<input disabled="" value="">'
    # a valueless or empty attribute reads back as the empty string, like getAttribute
    assert (element.attrs["disabled"], element.attrs["value"]) == ("", "")


def test_attrs_set_existing_to_empty() -> None:
    element = _div('<div id="a">')
    element.attrs["id"] = None  # None clears an existing value to empty
    assert element.attrs["id"] == ""  # ruff:ignore[compare-to-empty-string]  # exactly "", not None
    assert element.html == '<div id=""></div>'


def test_attrs_set_lowercases_the_name() -> None:
    element = _div("<div>")
    element.attrs["DATA-X"] = "1"
    assert element.attrs["data-x"] == "1"  # stored lowercased, like the parser


_MANY_NAMES: Final[tuple[str, ...]] = tuple(f"data-n{index}" for index in range(70))
_MANY_ATTRS: Final[str] = " ".join(f'{name}="old"' for name in _MANY_NAMES)


def test_attrs_set_many_names_on_one_element() -> None:
    # from 32 attributes on a write finds its name through an index, which has to answer as a scan of the array does
    element = _div("<div>")
    for name in _MANY_NAMES:
        element.attrs[name] = "new"
    for name in _MANY_NAMES[::3]:
        element.attrs[name] = "again"
    assert list(element.attrs) == list(_MANY_NAMES)
    assert [element.attrs[name] for name in _MANY_NAMES[:4]] == ["again", "new", "new", "again"]


def test_attrs_set_on_a_parsed_element_with_many_attributes() -> None:
    element = _div(f"<div {_MANY_ATTRS}>")
    element.attrs[_MANY_NAMES[40]] = "new"  # the first write indexes the parsed array
    element.attrs["data-late"] = "new"
    del element.attrs[_MANY_NAMES[3]]  # every later attribute shifts down, so the index is rebuilt
    element.attrs[_MANY_NAMES[69]] = "moved"
    element.attrs[_MANY_NAMES[3]] = "back"
    assert list(element.attrs) == [*_MANY_NAMES[:3], *_MANY_NAMES[4:], "data-late", _MANY_NAMES[3]]
    assert [element.attrs[name] for name in (_MANY_NAMES[40], _MANY_NAMES[69], _MANY_NAMES[3])] == [
        "new",
        "moved",
        "back",
    ]


def test_attrs_set_names_interned_a_table_apart() -> None:
    # attribute names are numbered as the tree first meets them, and the index buckets them by that number: with 128
    # buckets for the 40 attributes, the first and the 129th name share one
    names: Final[list[str]] = [f"data-n{index}" for index in range(129)]
    element = _div(f"<p {' '.join(names)}></p><div {' '.join(names[:40])}></div>")
    element.attrs[names[128]] = "far"
    element.attrs[names[0]] = "near"
    element.attrs[names[128]] = "far again"
    assert list(element.attrs) == [*names[:40], names[128]]
    assert (element.attrs[names[0]], element.attrs[names[128]]) == ("near", "far again")


def test_attrs_set_on_an_xml_element_with_many_attributes() -> None:
    root = parse_xml(f"<r {_MANY_ATTRS}/>").root
    assert root is not None
    root.attrs["Data-n0"] = "cased"  # XML names are case-sensitive, so this is a new attribute
    root.attrs["data-n0"] = "new"
    assert list(root.attrs) == [*_MANY_NAMES, "Data-n0"]
    assert (root.attrs["data-n0"], root.attrs["Data-n0"]) == ("new", "cased")


def test_attrs_set_on_a_foreign_element_with_many_attributes(find: Callable[[str, str], Element]) -> None:
    cased: Final[list[str]] = [
        "viewBox",
        "attributeName",
        "baseFrequency",
        "clipPathUnits",
        "textLength",
        "tableValues",
    ]
    svg = find(f"<svg {' '.join(f'{name}=old' for name in cased)} {_MANY_ATTRS}></svg>", "svg")
    for name in cased:
        svg.attrs[name.lower()] = "new"  # updates the cased slot, no duplicate
    for name in _MANY_NAMES:
        svg.attrs[f"{name}-more"] = "new"  # no stored name folds to any of these
    assert list(svg.attrs) == [*cased, *_MANY_NAMES, *(f"{name}-more" for name in _MANY_NAMES)]
    assert [svg.attrs[name] for name in cased] == ["new"] * len(cased)


def test_attrs_set_on_a_foreign_element_looks_into_every_bucket(find: Callable[[str, str], Element]) -> None:
    # fresh names are numbered in sequence, so 128 in a row look into each of the 128 buckets the index of a
    # 40-attribute element has, the ones that hold the case-adjusted names among them
    svg = find(f"<svg viewBox=old attributeName=old {' '.join(_MANY_NAMES[:38])}></svg>", "svg")
    before: Final[list[tuple[str, str | list[str] | None]]] = list(svg.attrs.items())
    for index in range(128):
        svg.attrs[f"data-probe{index}"] = "new"
        del svg.attrs[f"data-probe{index}"]
    # the adjusted names are also found by a hash of their lowercase form; FNV-1a of "v222396" and of "viewbox" agree
    # in their low 16 bits, so the two share a bucket there without being the same name
    svg.attrs["v222396"] = "apart"
    svg.attrs["viewbox"] = "new"
    assert list(svg.attrs.items()) == [("viewBox", "new"), *before[1:], ("v222396", "apart")]


def test_attrs_set_one_name_at_a_time_stays_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda count: partial(_set_each, _div(), [f"data-n{index}" for index in range(count)]), (1000, 4000)
    )


def _set_each(element: Element, names: list[str]) -> None:
    for name in names:
        element.attrs[name] = "new"


def test_attrs_delete() -> None:
    element = _div()
    del element.attrs["id"]
    assert element.html == '<div class="x y"></div>'


@pytest.mark.parametrize(
    "name",
    # a dynamic name and a known atom hit different lookup tables, both must miss
    [pytest.param("never-seen-name", id="dynamic"), pytest.param("title", id="known-atom")],
)
def test_attrs_delete_missing_name_raises(name: str) -> None:
    with pytest.raises(KeyError):
        del _div().attrs[name]


def test_attrs_set_rejects_non_str_name() -> None:
    with pytest.raises(TypeError, match="attribute name must be a str"):
        _div().attrs[5] = "x"  # ty: ignore[invalid-assignment]  # names must be str


def test_attrs_delete_rejects_non_str_name() -> None:
    with pytest.raises(TypeError, match="attribute name must be a str"):
        del _div().attrs[5]  # ty: ignore[invalid-argument-type]  # names must be str


@pytest.mark.parametrize(
    "name",
    [pytest.param("", id="empty"), pytest.param("a b", id="space"), pytest.param("a=b", id="eq")],
)
def test_attrs_set_rejects_invalid_name(name: str) -> None:
    with pytest.raises(ValueError, match=r"empty|invalid character"):
        _div().attrs[name] = "x"


def test_attrs_set_rejects_bad_value() -> None:
    with pytest.raises(TypeError, match="attribute value"):
        _div().attrs["x"] = 1  # ty: ignore[invalid-assignment]  # value must be str/list/None


@pytest.mark.parametrize(
    "name",
    # "title" is a known atom that happens to be absent; "" can never be a stored name
    [pytest.param("title", id="known-atom-absent"), pytest.param("", id="empty")],
)
def test_attrs_getitem_missing_raises_keyerror(name: str) -> None:
    with pytest.raises(KeyError):
        _ = _div().attrs[name]


def test_attrs_getitem_rejects_non_str_name() -> None:
    with pytest.raises(TypeError, match="attribute name must be a str"):
        _ = _div().attrs[5]  # ty: ignore[invalid-argument-type]  # names must be str


def test_attrs_len_and_iter_keep_source_order() -> None:
    element = _div('<div id="a" class="x" data-z="1">')
    assert len(element.attrs) == 3
    assert list(element.attrs) == ["id", "class", "data-z"]


def test_attrs_get_returns_value_or_default() -> None:
    attrs = _div().attrs
    assert attrs.get("id") == "a"
    assert attrs.get("missing") is None
    assert attrs.get("missing", "d") == "d"
    assert attrs.get(5, "d") == "d"  # a non-str key falls back to the default


def test_attrs_get_needs_a_key() -> None:
    with pytest.raises(TypeError):
        _div().attrs.get()  # ty: ignore[no-matching-overload]  # get requires a key


def test_attrs_contains() -> None:
    attrs = _div().attrs
    assert "id" in attrs
    assert "missing" not in attrs
    assert 5 not in attrs  # a non-str key is never present


def test_attrs_keys_values_items() -> None:
    attrs = _div().attrs
    assert attrs.keys() == ["id", "class"]
    assert attrs.values() == ["a", ["x", "y"]]
    assert attrs.items() == [("id", "a"), ("class", ["x", "y"])]


def test_attrs_repr_reads_like_a_dict() -> None:
    assert repr(_div('<div id="a">').attrs) == "{'id': 'a'}"


def test_attrs_round_trips_through_dict() -> None:
    assert dict(_div('<div id="a" class="x">').attrs) == {"id": "a", "class": ["x"]}


def test_data_setter_replaces_text() -> None:
    text = Text("old")
    text.data = "new & shiny"
    assert (text.data, text.html) == ("new & shiny", "new &amp; shiny")


def test_data_setter_on_comment() -> None:
    comment = Comment("a")
    comment.data = ""
    assert comment.html == "<!---->"


def test_data_setter_on_a_parsed_text_node() -> None:
    text = next(child for child in _div("<div>hi</div>").children if isinstance(child, Text))
    text.data = "bye"
    assert text.data == "bye"


def test_data_setter_rejects_non_str() -> None:
    with pytest.raises(TypeError, match="data must be a str"):
        Text("x").data = 5  # ty: ignore[invalid-assignment]  # data must be a str


def test_data_cannot_be_deleted() -> None:
    text = Text("x")
    with pytest.raises(TypeError, match="cannot delete data"):
        del text.data  # ty: ignore[invalid-assignment]  # data has no deleter


def test_text_setter_replaces_children() -> None:
    element = parse("<p><b>x</b>y</p>").find("p")
    assert element is not None
    element.text = "Tom & Jerry"
    assert element.html == "<p>Tom &amp; Jerry</p>"
    assert len(element) == 1


def test_text_setter_empty_clears() -> None:
    element = parse("<p><b>x</b>y</p>").find("p")
    assert element is not None
    element.text = ""
    assert element.html == "<p></p>"
    assert len(element) == 0


def test_text_setter_rejects_non_str() -> None:
    element = _div()
    with pytest.raises(TypeError, match="text must be a str"):
        element.text = 5  # ty: ignore[invalid-assignment]  # text must be a str


def test_text_cannot_be_deleted() -> None:
    element = _div()
    with pytest.raises(TypeError, match="cannot delete text"):
        del element.text  # ty: ignore[invalid-assignment]  # text has no deleter


@pytest.mark.parametrize(
    ("source", "selector", "fragment", "expected"),
    [
        pytest.param("<div><b>old</b>text</div>", "div", "<i>new</i>", "<div><i>new</i></div>", id="replaces-children"),
        pytest.param("<div><b>old</b>text</div>", "div", "", "<div></div>", id="empty-clears"),
        pytest.param("<div></div>", "div", "<p>a<p>b", "<div><p>a</p><p>b</p></div>", id="repairs-malformed"),
        pytest.param(
            "<table><tbody></tbody></table>",
            "tbody",
            "<tr><td>cell</td></tr>",
            "<tbody><tr><td>cell</td></tr></tbody>",
            id="table-context",
        ),
    ],
)
def test_set_inner_html_replaces_with_parsed_fragment(source: str, selector: str, fragment: str, expected: str) -> None:
    element = _ctx(source, selector)
    element.set_inner_html(fragment)
    assert element.html == expected


def _ctx(source: str, selector: str) -> Element:
    element = parse(source).find(selector)
    assert element is not None
    return element


@pytest.mark.parametrize(
    ("fragment", "length"),
    [pytest.param("<i>new</i>", 1, id="one-child"), pytest.param("", 0, id="empty")],
)
def test_set_inner_html_sets_the_child_count(fragment: str, length: int) -> None:
    element = _ctx("<div><b>old</b>text</div>", "div")
    element.set_inner_html(fragment)
    assert len(element) == length


def test_set_inner_html_parses_markup_into_a_subtree() -> None:
    element = _ctx("<div></div>", "div")
    element.set_inner_html("<ul><li>a</li><li>b</li></ul>")
    assert [item.text for item in element.find_all("li")] == ["a", "b"]


def test_set_inner_html_round_trips_escaped_text() -> None:
    element = _ctx("<div></div>", "div")
    element.set_inner_html("a &amp; b &lt; c")
    assert element.text == "a & b < c"


@pytest.mark.parametrize(
    ("source", "selector", "fragment", "child", "namespace"),
    [
        pytest.param("<svg></svg>", "svg", "<rect></rect>", "rect", Namespace.SVG, id="svg"),
        pytest.param("<math></math>", "math", "<mi>x</mi>", "mi", Namespace.MATHML, id="math"),
    ],
)
def test_set_inner_html_parses_in_a_foreign_context(
    source: str, selector: str, fragment: str, child: str, namespace: Namespace
) -> None:
    element = _ctx(source, selector)
    element.set_inner_html(fragment)
    found = element.find(child)
    assert found is not None
    assert found.namespace is namespace


@pytest.mark.parametrize(
    ("attribute", "namespace"),
    [
        pytest.param('encoding="text/html"', Namespace.HTML, id="text-html"),
        pytest.param('encoding="TEXT/HTML"', Namespace.HTML, id="text-html-uppercase"),
        pytest.param('encoding="Text/Html"', Namespace.HTML, id="text-html-mixed-case"),
        pytest.param('encoding="application/xhtml+xml"', Namespace.HTML, id="xhtml"),
        pytest.param('encoding="APPLICATION/XHTML+XML"', Namespace.HTML, id="xhtml-uppercase"),
        pytest.param('encoding="application/mathml+xml"', Namespace.MATHML, id="other-encoding-stays-mathml"),
        pytest.param("", Namespace.MATHML, id="no-encoding-stays-mathml"),
    ],
)
@pytest.mark.parametrize(
    ("selector", "splice"),
    [
        pytest.param("annotation-xml", lambda element, html: element.set_inner_html(html), id="set-inner-html"),
        pytest.param(
            "annotation-xml", lambda element, html: element.insert_adjacent_html("afterbegin", html), id="afterbegin"
        ),
        pytest.param(
            "annotation-xml", lambda element, html: element.insert_adjacent_html("beforeend", html), id="beforeend"
        ),
        pytest.param("mi", lambda element, html: element.insert_adjacent_html("beforebegin", html), id="beforebegin"),
        pytest.param("mi", lambda element, html: element.insert_adjacent_html("afterend", html), id="afterend"),
    ],
)
def test_fragment_in_annotation_xml_context_follows_the_encoding(
    attribute: str, namespace: Namespace, selector: str, splice: Callable[[Element, str], None]
) -> None:
    # a <b> child would break out of a MathML annotation-xml, so the child is an <mi>, which stays inside it
    root = parse(f"<math><annotation-xml {attribute}><mi>x</mi></annotation-xml></math>")
    target = root.find(selector)
    assert target is not None
    splice(target, "<textarea>x</textarea>")
    textarea = root.find("textarea")
    assert textarea is not None
    assert textarea.namespace is namespace
    assert parse(root.serialize()).equals(root)


def test_fragment_sees_an_encoding_set_after_parsing() -> None:
    root = parse("<math><annotation-xml></annotation-xml></math>")
    annotation = root.find("annotation-xml")
    assert annotation is not None
    annotation.attrs["encoding"] = "text/html"
    annotation.set_inner_html("<textarea>x</textarea>")
    textarea = root.find("textarea")
    assert textarea is not None
    assert textarea.namespace is Namespace.HTML
    assert parse(root.serialize()).equals(root)


def test_fragment_ignores_an_encoding_removed_after_parsing() -> None:
    root = parse('<math><annotation-xml encoding="text/html"></annotation-xml></math>')
    annotation = root.find("annotation-xml")
    assert annotation is not None
    del annotation.attrs["encoding"]
    annotation.set_inner_html("<textarea>x</textarea>")
    textarea = root.find("textarea")
    assert textarea is not None
    assert textarea.namespace is Namespace.MATHML
    assert parse(root.serialize()).equals(root)


def test_set_inner_html_on_a_constructed_element() -> None:
    element = Element("section")
    element.set_inner_html("<h1>Title</h1>")
    assert element.html == "<section><h1>Title</h1></section>"


@pytest.mark.parametrize(
    ("tag", "fragment", "exception", "match"),
    [
        # the type check rejects a non-str before the parse; an int reaches it via parametrize
        pytest.param("div", 5, TypeError, "html must be a str", id="non-str"),
        # the tag name is the fragment context, which must encode to UTF-8
        pytest.param("\ud800", "<b>x</b>", UnicodeEncodeError, None, id="lone-surrogate-context"),
    ],
)
def test_set_inner_html_rejects(tag: str, fragment: str, exception: type[Exception], match: str | None) -> None:
    with pytest.raises(exception, match=match):
        Element(tag).set_inner_html(fragment)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("Tom & Jerry", "<p>Tom &amp; Jerry</p>", id="escapes-ampersand"),
        pytest.param("", "<p></p>", id="empty-clears"),
    ],
)
def test_set_text_replaces_children(text: str, expected: str) -> None:
    element = _ctx("<p><b>x</b>y</p>", "p")
    element.set_text(text)
    assert element.html == expected


@pytest.mark.parametrize(
    ("text", "length"),
    [pytest.param("Tom & Jerry", 1, id="one-text-node"), pytest.param("", 0, id="empty")],
)
def test_set_text_sets_the_child_count(text: str, length: int) -> None:
    element = _ctx("<p><b>x</b>y</p>", "p")
    element.set_text(text)
    assert len(element) == length


def test_set_text_does_not_parse_markup() -> None:
    element = _ctx("<p></p>", "p")
    element.set_text("<b>not bold</b>")
    assert element.text == "<b>not bold</b>"  # the angle brackets are text, not an element
    assert element.find("b") is None


def test_set_text_matches_the_text_setter() -> None:
    one = _ctx("<p><b>x</b>y</p>", "p")
    other = _ctx("<p><b>x</b>y</p>", "p")
    one.set_text("same")
    other.text = "same"
    assert one.html == other.html


def test_set_text_on_a_constructed_element() -> None:
    element = Element("span")
    element.set_text("hi")
    assert element.html == "<span>hi</span>"


@pytest.mark.parametrize("value", [pytest.param(5, id="int")])
def test_set_text_rejects_non_str(value: str) -> None:
    with pytest.raises(TypeError, match="text must be a str"):
        Element("p").set_text(value)


@pytest.mark.parametrize(
    ("source", "position", "fragment", "expected"),
    [
        pytest.param(
            "<ul><li><span>kept</span></li></ul>",
            "afterbegin",
            "<em>new</em>",
            "<li><em>new</em><span>kept</span></li>",
            id="afterbegin-first",
        ),
        pytest.param(
            "<ul><li></li></ul>", "afterbegin", "<em>new</em>", "<li><em>new</em></li>", id="afterbegin-empty"
        ),
        pytest.param(
            "<ul><li><span>kept</span></li></ul>",
            "beforeend",
            "<em>new</em>",
            "<li><span>kept</span><em>new</em></li>",
            id="beforeend-last",
        ),
        pytest.param(
            "<ul><li>one</li></ul>", "BeforeEnd", "<em>x</em>", "<li>one<em>x</em></li>", id="case-insensitive"
        ),
    ],
)
def test_insert_adjacent_html_on_self(source: str, position: str, fragment: str, expected: str) -> None:
    element = _ctx(source, "li")
    element.insert_adjacent_html(position, fragment)
    assert element.html == expected


@pytest.mark.parametrize(
    ("source", "selector", "position", "fragment", "expected"),
    [
        pytest.param(
            "<ul><li>one</li></ul>",
            "li",
            "beforebegin",
            "<li>zero</li>",
            "<ul><li>zero</li><li>one</li></ul>",
            id="beforebegin",
        ),
        pytest.param(
            "<ul><li>one</li></ul>",
            "li",
            "afterend",
            "<li>two</li>",
            "<ul><li>one</li><li>two</li></ul>",
            id="afterend",
        ),
        pytest.param(
            "<ul><li>one</li></ul>",
            "li",
            "beforebegin",
            "<a></a><b></b>",
            "<ul><a></a><b></b><li>one</li></ul>",
            id="beforebegin-keeps-order",
        ),
        pytest.param(
            "<ul><li>one</li></ul>",
            "li",
            "afterend",
            "<a></a><b></b>",
            "<ul><li>one</li><a></a><b></b></ul>",
            id="afterend-keeps-order",
        ),
        pytest.param(
            "<table><tr><td>a</td></tr></table>",
            "td",
            "afterend",
            "<td>b</td>",
            "<tr><td>a</td><td>b</td></tr>",
            id="parent-context",
        ),
    ],
)
def test_insert_adjacent_html_among_siblings(
    source: str, selector: str, position: str, fragment: str, expected: str
) -> None:
    element = _ctx(source, selector)
    element.insert_adjacent_html(position, fragment)
    parent = element.parent
    assert parent is not None
    assert parent.html == expected


def test_insert_adjacent_html_beforebegin_needs_an_element_parent() -> None:
    with pytest.raises(ValueError, match="need an element parent"):
        Element("div").insert_adjacent_html("beforebegin", "<b>x</b>")


def test_insert_adjacent_html_afterend_on_the_root_needs_an_element_parent() -> None:
    html = parse("<p>x</p>").find("html")
    assert html is not None  # its parent is the document, not an element
    with pytest.raises(ValueError, match="need an element parent"):
        html.insert_adjacent_html("afterend", "<b>x</b>")


@pytest.mark.parametrize(
    ("position", "fragment", "exception", "match"),
    [
        pytest.param("middle", "<b>x</b>", ValueError, "position must be", id="unknown-position"),
        pytest.param(5, "<b>x</b>", TypeError, None, id="non-str-position"),
        pytest.param("beforeend", 5, TypeError, None, id="non-str-html"),
    ],
)
def test_insert_adjacent_html_rejects(
    position: str, fragment: str, exception: type[Exception], match: str | None
) -> None:
    element = _ctx("<ul><li>one</li></ul>", "li")
    with pytest.raises(exception, match=match):
        element.insert_adjacent_html(position, fragment)


def test_insert_adjacent_html_rejects_a_lone_surrogate_context() -> None:
    # 'beforeend' parses in the element's own context, whose tag must encode to UTF-8
    with pytest.raises(UnicodeEncodeError):
        Element("\ud800").insert_adjacent_html("beforeend", "<b>x</b>")


def _found(root: Element | Document, selector: str) -> Element:
    # First match of selector in an already-edited tree, asserted present.
    node = root.find(selector)
    assert node is not None, selector
    return node


def test_append_constructed_child() -> None:
    div = Element("div")
    div.append(Element("span"))
    div.append(Text("hi"))
    assert div.html == "<div><span></span>hi</div>"


def test_append_moves_within_same_tree() -> None:
    doc = parse("<ul><li>a</li><li>b</li></ul>")
    ul = _found(doc, "ul")
    ul.append(_found(doc, "li"))  # a single-parent node relocates rather than duplicating
    assert ul.html == "<ul><li>b</li><li>a</li></ul>"


def test_append_adopts_subtree_from_another_tree() -> None:
    doc = parse('<section id=s class="box wide"><b>x</b><i>y</i></section>')
    box = Element("div")
    box.append(_found(doc, "section"))
    assert box.html == '<div><section id="s" class="box wide"><b>x</b><i>y</i></section></div>'
    assert doc.find("section") is None  # the source tree no longer holds it


def test_append_preserves_node_hash() -> None:
    node = _found(parse("<span>x</span>"), "span")
    held = {node}
    Element("div").append(node)
    second_destination = Element("main")
    second_destination.append(node)
    assert node in held
    assert _found(second_destination, "span") in held


def test_appended_elements_hash_apart() -> None:
    parent = Element("ul")
    for _ in range(48):
        parent.append(Element("li"))
    assert len({hash(child) for child in parent.children}) == 48


def test_append_preserves_descendant_references() -> None:
    source = _found(parse('<section><b data-value="old">text</b><i>end</i></section>'), "section")
    descendant = _found(source, "b")
    alias = _found(source, "b")
    attributes = descendant.attrs
    held = {descendant}
    destination = Element("main")
    destination.append(source)
    attributes["data-value"] = "new"
    alias.tag = "strong"
    assert (_found(destination, "strong") in held, descendant.html) == (
        True,
        '<strong data-value="new">text</strong>',
    )


@pytest.mark.parametrize("count", [pytest.param(32, id="small"), pytest.param(65_570, id="large")])
def test_append_preserves_many_descendant_views(count: int) -> None:
    source: Final[Element] = _found(parse(f"<section>{'<b>x</b>' * count}</section>"), "section")
    held: Final[list[Element]] = source.select("b")
    destination: Final[Element] = Element("main")
    destination.append(source)
    for node in held[::31]:
        node.attrs["held"] = "yes"
    assert destination.select("b[held]") == held[::31]


def test_append_preserves_views_after_partial_release() -> None:
    source: Final[Element] = _found(parse(f"<section>{'<b>x</b>' * 65_570}</section>"), "section")
    held: Final[list[Element]] = source.select("b")
    del held[65_530:]
    held.extend(source.select("b")[65_530:])
    destination: Final[Element] = Element("main")
    destination.append(source)
    held[-1].attrs["held"] = "yes"
    assert destination.select("b[held]") == [held[-1]]


def test_append_preserves_subtree_alias() -> None:
    document = parse("<section><b>text</b></section>")
    source = _found(document, "section")
    alias = _found(document, "section")
    destination = Element("main")
    destination.append(source)
    alias.append(Text("tail"))
    assert destination.html == "<main><section><b>text</b>tail</section></main>"


@pytest.mark.parametrize("node_type", [pytest.param(Text, id="text"), pytest.param(Comment, id="comment")])
def test_append_preserves_leaf_references(node_type: type[Text | Comment]) -> None:
    source = Element("section", children=[node_type("before")])
    leaf = source.children[0]
    assert isinstance(leaf, (Text, Comment))
    held = {leaf}
    Element("main").append(source)
    leaf.data = "after"
    adopted = source.children[0]
    assert isinstance(adopted, (Text, Comment))
    assert (adopted in held, adopted.data) == (True, "after")


def test_append_preserves_hashes_across_table_growth() -> None:
    # enough imports into one tree to grow the hash table several times
    nodes = [Element(f"x-{index}") for index in range(200)]
    hashes = [hash(node) for node in nodes]
    destination = Element("div")
    own_hash = hash(destination)
    for node in nodes:
        destination.append(node)
    assert [hash(child) for child in destination.children] == hashes
    assert hash(destination) == own_hash


def test_append_preserves_hashes_for_multiple_adoptions() -> None:
    nodes = [Element(f"x-{index}") for index in range(9)]
    held = set(nodes)
    destination = Element("div")
    for node in nodes:
        destination.append(node)
    assert all(node in held for node in destination.children)


def test_append_adopts_every_attribute_shape() -> None:
    # data-custom-xyz is no known atom, so adoption must re-intern its name across
    # trees; the valueless and empty values (both "") must survive the copy too
    source = Element("x", {"data-custom-xyz": "1", "disabled": None, "value": ""})
    box = Element("div")
    box.append(source)
    held = _found(box, "x")
    assert (held.attrs["data-custom-xyz"], held.attrs["disabled"], held.attrs["value"]) == ("1", "", "")


def test_append_adopts_an_empty_data_node() -> None:
    box = Element("div")
    box.append(Comment(""))  # an empty-data node copies with no character buffer
    assert box.html == "<div><!----></div>"


def test_append_rejects_non_node() -> None:
    with pytest.raises(TypeError, match="must be a node"):
        Element("p").append("x")  # ty: ignore[invalid-argument-type]  # child must be a node


def test_append_rejects_document() -> None:
    with pytest.raises(TypeError, match="Document cannot be inserted"):
        Element("p").append(parse("<p></p>"))


def test_append_rejects_cycle() -> None:
    parent = Element("p")
    child = Element("q")
    parent.append(child)
    with pytest.raises(ValueError, match="own subtree"):
        child.append(parent)


def test_extend_appends_each_in_order() -> None:
    ul = Element("ul")
    ul.extend([Element("li"), Text("x"), Comment("c")])
    assert ul.html == "<ul><li></li>x<!--c--></ul>"


def test_extend_rejects_non_iterable() -> None:
    with pytest.raises(TypeError):
        Element("ul").extend(5)  # ty: ignore[invalid-argument-type]  # children must be iterable


def test_extend_rejects_non_node_member() -> None:
    with pytest.raises(TypeError, match="must be a node"):
        Element("ul").extend([Element("li"), 1])  # ty: ignore[invalid-argument-type]  # members must be nodes


def test_constructor_rejects_a_non_node_among_several_children() -> None:
    with pytest.raises(TypeError, match="must be a node"):
        Element("p", children=[Text("a"), "x"])  # ty: ignore[invalid-argument-type]  # children must be nodes


def test_extend_propagates_iterator_error() -> None:
    def boom() -> Iterator[Element]:
        yield Element("li")
        msg = "stop"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="stop"):
        Element("ul").extend(boom())


@pytest.mark.parametrize(
    "index",
    # like list.insert, index -1 lands before the last child, not after it
    [pytest.param(1, id="positive"), pytest.param(-1, id="negative-counts-from-end")],
)
def test_insert_places_a_child_between_two_siblings(index: int) -> None:
    paragraph = Element("p")
    paragraph.append(Element("a"))
    paragraph.append(Element("c"))
    paragraph.insert(index, Element("b"))
    assert paragraph.html == "<p><a></a><b></b><c></c></p>"


@pytest.mark.parametrize(
    ("index", "text", "expected"),
    [
        pytest.param(-100, "S", "<p>S<a></a></p>", id="negative-clamps-to-start"),
        pytest.param(100, "E", "<p><a></a>E</p>", id="past-end-appends"),
    ],
)
def test_insert_clamps_out_of_range_index(index: int, text: str, expected: str) -> None:
    paragraph = Element("p")
    paragraph.append(Element("a"))
    paragraph.insert(index, Text(text))
    assert paragraph.html == expected


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        pytest.param(-2, "<p><a></a>N<b></b><c></c></p>", id="second-from-end"),
        pytest.param(-3, "<p>N<a></a><b></b><c></c></p>", id="reaches-first-child"),
        pytest.param(-4, "<p>N<a></a><b></b><c></c></p>", id="one-past-first-child"),
    ],
)
def test_insert_negative_index_counts_back_from_the_last_child(index: int, expected: str) -> None:
    paragraph = _found(parse("<p><a></a><b></b><c></c></p>"), "p")
    paragraph.insert(index, Text("N"))
    assert paragraph.html == expected


@pytest.mark.parametrize(
    "index",
    [
        pytest.param(10, id="last-child-after-a-full-block"),
        pytest.param(11, id="end-after-a-full-block"),
        pytest.param(14, id="past-end-in-the-remainder"),
        pytest.param(20, id="past-end-inside-a-block"),
        pytest.param(-11, id="first-child-after-a-full-block"),
        pytest.param(-12, id="start-after-a-full-block"),
        pytest.param(-15, id="before-start-in-the-remainder"),
        pytest.param(-21, id="before-start-inside-a-block"),
    ],
)
def test_insert_far_index_lands_where_list_insert_puts_it(index: int) -> None:
    names = [f"c{position}" for position in range(11)]
    listing = _found(parse(f"<ol>{''.join(f'<li>{name}</li>' for name in names)}</ol>"), "ol")
    listing.insert(index, Text("N"))
    names.insert(index, "N")
    assert listing.html == f"<ol>{''.join(name if name == 'N' else f'<li>{name}</li>' for name in names)}</ol>"


@pytest.mark.parametrize("index", [pytest.param(0, id="zero"), pytest.param(-1, id="negative")])
def test_insert_into_an_empty_parent_appends(index: int) -> None:
    paragraph = Element("p")
    paragraph.insert(index, Text("only"))
    assert paragraph.html == "<p>only</p>"


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        pytest.param(0, "<ul><li>d</li><li>c</li><li>b</li><li>a</li></ul>", id="front-reverses"),
        pytest.param(-1, "<ul><li>a</li><li>b</li><li>c</li><li>d</li></ul>", id="before-last-restores"),
    ],
)
def test_insert_moving_each_child_near_either_end_orders_them(index: int, expected: str) -> None:
    listing = _found(parse("<ul><li>a<li>b<li>c<li>d</ul>"), "ul")
    for item in listing.children:
        listing.insert(index, item)
    assert listing.html == expected


@pytest.mark.parametrize("index", [pytest.param(1, id="second"), pytest.param(-2, id="second-from-end")])
def test_insert_near_either_end_stays_linear(index: int, work_steps: WorkSteps) -> None:
    def move_each(size: int) -> Callable[[], object]:
        listing = _found(parse(f"<ol>{'<li>i</li>' * size}</ol>"), "ol")
        items = listing.children

        def move_all() -> None:
            for item in items:
                listing.insert(index, item)

        return move_all

    work_steps.assert_linear(move_each, (500, 2000))


def test_insert_moving_a_node_onto_its_own_slot_keeps_it_there() -> None:
    doc = parse("<p><a></a><b></b><c></c></p>")
    paragraph = _found(doc, "p")
    paragraph.insert(1, _found(doc, "b"))  # inserting a node before itself leaves it in place, as in the DOM
    assert paragraph.html == "<p><a></a><b></b><c></c></p>"


def test_insert_rejects_bad_arguments() -> None:
    with pytest.raises(TypeError):
        Element("p").insert("x", Text("y"))  # ty: ignore[invalid-argument-type]  # index must be an int


def test_insert_rejects_non_node_child() -> None:
    with pytest.raises(TypeError, match="must be a node"):
        Element("p").insert(0, "x")  # ty: ignore[invalid-argument-type]  # child must be a node


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        pytest.param(lambda: _found(parse("<ul><li>a</li><li>b</li></ul>"), "ul"), "<ul></ul>", id="with-children"),
        pytest.param(lambda: Element("div"), "<div></div>", id="already-empty"),
    ],
)
def test_clear_detaches_every_child(make: Callable[[], Element], expected: str) -> None:
    element = make()
    element.clear()
    assert element.html == expected


@pytest.mark.parametrize(
    ("html", "method", "nodes", "expected"),
    [
        pytest.param(
            "<ul><li>a</li></ul>",
            "insert_before",
            [Comment("note")],
            "<ul><!--note--><li>a</li></ul>",
            id="before-single",
        ),
        pytest.param(
            "<ul><li>a</li><li>c</li></ul>",
            "insert_after",
            [Element("b")],
            "<ul><li>a</li><b></b><li>c</li></ul>",
            id="after-middle",
        ),
        pytest.param(
            "<ul><li>a</li></ul>",
            "insert_after",
            [Element("b")],
            "<ul><li>a</li><b></b></ul>",
            id="after-last-appends",
        ),
        pytest.param(
            "<ul><li>b</li></ul>",
            "insert_before",
            [Text("A"), Comment("c")],
            "<ul>A<!--c--><li>b</li></ul>",
            id="before-multiple-keeps-order",
        ),
        pytest.param(
            "<ul><li>a</li></ul>",
            "insert_after",
            [Element("x"), Element("y")],
            "<ul><li>a</li><x></x><y></y></ul>",
            id="after-multiple-keeps-order",
        ),
    ],
)
def test_sibling_insertion_relative_to_first_li(html: str, method: str, nodes: list[Node], expected: str) -> None:
    doc = parse(html)
    getattr(_found(doc, "li"), method)(*nodes)
    assert _found(doc, "ul").html == expected


_SIBLING_METHODS: Final[list[pytest.ParameterSet]] = [
    pytest.param("insert_before", id="insert_before"),
    pytest.param("insert_after", id="insert_after"),
    pytest.param("replace_with", id="replace_with"),
]


@pytest.mark.parametrize("method", _SIBLING_METHODS)
def test_sibling_edit_needs_a_parent(method: str) -> None:
    with pytest.raises(ValueError, match="no parent"):
        getattr(Text("x"), method)(Text("y"))


@pytest.mark.parametrize("method", _SIBLING_METHODS)
def test_sibling_edit_with_self_is_a_noop(method: str) -> None:
    doc = parse("<ul><li>a</li><li>b</li></ul>")
    getattr(_found(doc, "li"), method)(_found(doc, "li"))  # editing a node relative to itself changes nothing
    assert _found(doc, "ul").html == "<ul><li>a</li><li>b</li></ul>"


@pytest.mark.parametrize("method", _SIBLING_METHODS)
def test_sibling_edit_rejects_non_node(method: str) -> None:
    li = _found(parse("<ul><li>a</li></ul>"), "li")
    with pytest.raises(TypeError, match="must be a node"):
        getattr(li, method)("x")


@pytest.mark.parametrize(
    ("html", "replacements", "expected"),
    [
        pytest.param("<p><b>x</b></p>", [Text("plain")], "<p>plain</p>", id="single"),
        pytest.param("<p><b>x</b></p>", [Text("1"), Text("2")], "<p>12</p>", id="multiple-in-order"),
        pytest.param("<p><b>x</b>y</p>", [], "<p>y</p>", id="none-just-removes"),
    ],
)
def test_replace_with(html: str, replacements: list[Node], expected: str) -> None:
    doc = parse(html)
    bold = _found(doc, "b")
    bold.replace_with(*replacements)
    assert _found(doc, "p").html == expected
    assert bold.parent is None  # the replaced node is detached, still usable


def test_extract_detaches_and_returns_self() -> None:
    doc = parse("<div><span>s</span></div>")
    span = _found(doc, "span")
    assert assert_type(span.extract(), Element) is span
    assert span.parent is None
    assert _found(doc, "div").html == "<div></div>"


def test_extract_an_extracted_node_reinserts() -> None:
    span = _found(parse("<div><span>s</span></div>"), "span")
    span.extract()
    box = Element("section")
    box.append(span)
    assert box.html == "<section><span>s</span></section>"


def test_extract_a_standalone_node_is_a_noop() -> None:
    node = Element("div")
    assert node.extract() is node  # a node with no parent extracts to itself


def test_wrap_puts_a_node_inside_an_element() -> None:
    doc = parse("<div><span>s</span></div>")
    wrapper = _found(doc, "span").wrap(Element("a"))
    assert wrapper.tag == "a"  # wrap returns the wrapper
    assert _found(doc, "div").html == "<div><a><span>s</span></a></div>"


def test_wrap_a_standalone_node() -> None:
    assert Text("hi").wrap(Element("em")).html == "<em>hi</em>"


@pytest.mark.parametrize(
    "wrapper",
    # a Text cannot hold children, and a bare string is not a node at all
    [pytest.param(Text("y"), id="text"), pytest.param("y", id="non-node")],
)
def test_wrap_rejects_a_non_element_wrapper(wrapper: Text | str) -> None:
    with pytest.raises(TypeError, match="must be an element"):
        Text("x").wrap(wrapper)  # ty: ignore[invalid-argument-type]  # wrapper must be an element node


def test_wrap_in_an_ancestor_is_a_cycle() -> None:
    doc = parse("<div><p><span></span></p></div>")
    with pytest.raises(ValueError, match="own subtree"):
        _found(doc, "span").wrap(_found(doc, "div"))


def test_wrap_in_itself_is_rejected() -> None:
    doc = parse("<p>one<b>two</b></p>")
    with pytest.raises(ValueError, match="wrapper cannot be the wrapped node"):
        _found(doc, "b").wrap(_found(doc, "b"))


def test_wrap_in_itself_leaves_the_tree_unchanged() -> None:
    doc = parse("<p>one<b>two</b></p>")
    with pytest.raises(ValueError, match="wrapper"):
        _found(doc, "b").wrap(_found(doc, "b"))
    assert _found(doc, "p").html == "<p>one<b>two</b></p>"


def test_wrap_a_document_is_rejected() -> None:
    with pytest.raises(TypeError, match="Document cannot be inserted"):
        parse("<p></p>").wrap(Element("div"))


def test_wrap_siblings_groups_a_run_up_to_until() -> None:
    doc = parse("<ul><li>a</li><li>b</li><li>c</li><li>d</li></ul>")
    items = list(_found(doc, "ul").children)
    wrapper = items[1].wrap_siblings(Element("div"), until=items[2])
    assert wrapper.tag == "div"  # wrap_siblings returns the wrapper
    assert _found(doc, "ul").html == "<ul><li>a</li><div><li>b</li><li>c</li></div><li>d</li></ul>"


def test_wrap_siblings_with_no_until_reaches_the_last_sibling() -> None:
    doc = parse("<ul><li>a</li><li>b</li><li>c</li></ul>")
    list(_found(doc, "ul").children)[1].wrap_siblings(Element("div"))
    assert _found(doc, "ul").html == "<ul><li>a</li><div><li>b</li><li>c</li></div></ul>"


def test_wrap_siblings_of_a_single_node_until_self() -> None:
    doc = parse("<ul><li>a</li><li>b</li></ul>")
    first = next(iter(_found(doc, "ul").children))
    first.wrap_siblings(Element("div"), until=first)
    assert _found(doc, "ul").html == "<ul><div><li>a</li></div><li>b</li></ul>"


def test_wrap_siblings_adopts_a_wrapper_from_another_tree() -> None:
    doc = parse("<ul><li>a</li><li>b</li></ul>")
    wrapper = next(iter(_found(doc, "ul").children)).wrap_siblings(_found(parse("<section></section>"), "section"))
    assert _found(doc, "ul").html == "<ul><section><li>a</li><li>b</li></section></ul>"
    assert wrapper.parent == _found(doc, "ul")  # the returned wrapper is the adopted copy in the live tree


@pytest.mark.parametrize(
    "wrapper",
    [pytest.param(Text("y"), id="text"), pytest.param("y", id="non-node")],
)
def test_wrap_siblings_rejects_a_non_element_wrapper(wrapper: Text | str) -> None:
    li = _found(parse("<ul><li>a</li></ul>"), "li")
    with pytest.raises(TypeError, match="must be an element"):
        li.wrap_siblings(wrapper)  # ty: ignore[invalid-argument-type]  # wrapper must be an element node


def test_wrap_siblings_rejects_a_non_node_until() -> None:
    li = _found(parse("<ul><li>a</li></ul>"), "li")
    with pytest.raises(TypeError, match="until must be a node"):
        li.wrap_siblings(Element("div"), until="a")  # ty: ignore[invalid-argument-type]  # until is a node or None


def test_wrap_siblings_needs_a_parent() -> None:
    with pytest.raises(ValueError, match="no parent"):
        Element("div").wrap_siblings(Element("section"))


@pytest.mark.parametrize(
    "outsider",
    [
        pytest.param(lambda doc: next(iter(_found(doc, "ol").children)), id="another-parent"),
        pytest.param(lambda _doc: Element("li"), id="another-tree"),
    ],
)
def test_wrap_siblings_rejects_an_until_outside_the_siblings(outsider: Callable[[Document], Node]) -> None:
    doc = parse("<ul><li>a</li></ul><ol><li>b</li></ol>")
    first = next(iter(_found(doc, "ul").children))
    with pytest.raises(ValueError, match="following siblings"):
        first.wrap_siblings(Element("div"), until=outsider(doc))


def test_wrap_siblings_rejects_an_until_before_the_node() -> None:
    items = list(_found(parse("<ul><li>a</li><li>b</li></ul>"), "ul").children)
    with pytest.raises(ValueError, match="following siblings"):
        items[1].wrap_siblings(Element("div"), until=items[0])


def test_wrap_siblings_rejects_a_wrapper_inside_the_run() -> None:
    items = _found(parse("<ul><li>a</li><li>b</li></ul>"), "ul").find_all("li")
    with pytest.raises(ValueError, match="one of the wrapped nodes"):
        items[0].wrap_siblings(items[1])


def test_wrap_siblings_in_an_ancestor_is_a_cycle() -> None:
    doc = parse("<section><ul><li>a</li></ul></section>")
    first = _found(doc, "li")
    with pytest.raises(ValueError, match="own subtree"):
        first.wrap_siblings(_found(doc, "section"))


def test_wrap_siblings_requires_a_wrapper_argument() -> None:
    li = _found(parse("<ul><li>a</li></ul>"), "li")
    with pytest.raises(TypeError):
        li.wrap_siblings()  # ty: ignore[missing-argument]  # wrapper is required


def test_wrap_children_boxes_every_child() -> None:
    doc = parse("<div>a<b>x</b>c</div>")
    wrapper = _found(doc, "div").wrap_children(Element("section"))
    assert wrapper.tag == "section"  # wrap_children returns the wrapper
    assert _found(doc, "div").html == "<div><section>a<b>x</b>c</section></div>"


def test_wrap_children_of_an_empty_element_nests_an_empty_wrapper() -> None:
    div = Element("div")
    div.wrap_children(Element("section"))
    assert div.html == "<div><section></section></div>"


@pytest.mark.parametrize(
    "wrapper",
    [pytest.param(Text("y"), id="text"), pytest.param("y", id="non-node")],
)
def test_wrap_children_rejects_a_non_element_wrapper(wrapper: Text | str) -> None:
    div = _found(parse("<div>x</div>"), "div")
    with pytest.raises(TypeError, match="must be an element"):
        div.wrap_children(wrapper)  # ty: ignore[invalid-argument-type]  # wrapper must be an element node


def test_wrap_children_into_self_is_a_cycle() -> None:
    div = _found(parse("<div>x</div>"), "div")
    with pytest.raises(ValueError, match="own subtree"):
        div.wrap_children(div)


def test_unwrap_replaces_an_element_with_its_children() -> None:
    doc = parse("<div><b>x<i>y</i></b></div>")
    bold = _found(doc, "b")
    assert assert_type(bold.unwrap(), Element) is bold
    assert _found(doc, "div").html == "<div>x<i>y</i></div>"


def test_unwrap_a_childless_node_just_removes_it() -> None:
    doc = parse("<div><span></span>t</div>")
    _found(doc, "span").unwrap()
    assert _found(doc, "div").html == "<div>t</div>"


def test_unwrap_needs_a_parent() -> None:
    with pytest.raises(ValueError, match="no parent"):
        Element("div").unwrap()


def test_decompose_detaches_and_returns_none() -> None:
    doc = parse("<div><span>s</span>t</div>")
    assert _found(doc, "span").decompose() is None
    assert _found(doc, "div").html == "<div>t</div>"


def test_normalize_merges_adjacent_text_and_drops_empties() -> None:
    paragraph = Element("p")
    # the Comment is neither text nor element, so it breaks a run without merging
    paragraph.extend([Text("a"), Text(""), Text("b"), Comment("c"), Element("br"), Text("d")])
    paragraph.normalize()
    assert paragraph.html == "<p>ab<!--c--><br>d</p>"
    assert len(paragraph) == 4  # the run a/""/b collapsed into one Text node


def test_normalize_drops_a_leading_empty_text_node() -> None:
    paragraph = Element("p")
    paragraph.extend([Text(""), Text("x")])
    paragraph.normalize()
    assert [type(child).__name__ for child in paragraph] == ["Text"]
    assert paragraph.html == "<p>x</p>"


def test_normalize_recurses_into_child_elements() -> None:
    paragraph = Element("p")
    inner = Element("b")
    inner.extend([Text("x"), Text("y")])
    paragraph.append(inner)
    paragraph.normalize()
    bold = _found(paragraph, "b")
    assert len(bold) == 1  # the nested adjacent text merged too
    assert bold.html == "<b>xy</b>"


def test_normalize_leaves_template_content_runs() -> None:
    document = parse("<div><template>a</template><p>b</p></div>")
    content = _found(document, "template").children[0]
    assert isinstance(content, DocumentFragment)
    content.append(Text("c"))
    _found(document, "p").append(Text("d"))
    _found(document, "div").normalize()
    assert [len(content.children), len(_found(document, "p").children)] == [2, 1]


@pytest.mark.parametrize("count", [pytest.param(3, id="small"), pytest.param(100, id="wide")])
def test_attribute_growth_preserves_values_and_order(count: int) -> None:
    root: Final[Element] = Element("p")
    for index in range(count):
        root.attrs[f"data-{index}"] = str(index)
    root.attrs["data-0"] = "changed"
    del root.attrs["data-1"]
    root.attrs["data-last"] = "last"
    assert list(root.attrs.items()) == [
        ("data-0", "changed"),
        *((f"data-{index}", str(index)) for index in range(2, count)),
        ("data-last", "last"),
    ]


def test_attribute_growth_keeps_copies_independent() -> None:
    root: Final[Element] = Element("p")
    for name in ("a", "b", "c"):
        root.attrs[f"data-{name}"] = name
    copied: Final[Element] = deepcopy(root)
    root.attrs["data-d"] = "original"
    copied.attrs["data-d"] = "copy"
    assert (root.attrs["data-d"], copied.attrs["data-d"]) == ("original", "copy")


def test_attribute_growth_preserves_parsed_attributes() -> None:
    root: Final[Element | None] = parse('<p title="original" hidden></p>').find("p")
    assert root is not None
    for index in range(100):
        root.attrs[f"data-{index}"] = str(index)
    assert list(root.attrs.items()) == [
        ("title", "original"),
        ("hidden", ""),
        *((f"data-{index}", str(index)) for index in range(100)),
    ]


def test_attribute_growth_records_changes_across_capacity_boundaries() -> None:
    root: Final[Element] = Element("p")
    observer: Final[MutationObserver] = MutationObserver()
    observer.observe(root, attributes=True, attribute_old_value=True)
    for index in range(17):
        root.attrs[f"data-{index}"] = str(index)
    root.attrs["data-0"] = "changed"
    del root.attrs["data-1"]
    root.attrs["data-1"] = "restored"
    assert [(record.attribute_name, record.old_value) for record in observer.take_records()] == [
        *((f"data-{index}", None) for index in range(17)),
        ("data-0", "0"),
        ("data-1", "1"),
        ("data-1", None),
    ]


@pytest.mark.parametrize("count", [pytest.param(3, id="small"), pytest.param(100, id="wide")])
def test_attribute_growth_preserves_xml_names_and_values(count: int) -> None:
    attributes: Final[str] = " ".join(f'名{index}="é😀{index}"' for index in range(count))
    root: Final[Element | None] = parse_xml(f"<root {attributes}/>").find("root")
    assert root is not None
    root.attrs["追加"] = "追加値"
    assert list(root.attrs.items()) == [
        *((f"名{index}", f"é😀{index}") for index in range(count)),
        ("追加", "追加値"),
    ]


@pytest.mark.parametrize("count", [pytest.param(2, id="pair"), pytest.param(100, id="long-run")])
@pytest.mark.parametrize("text", [pytest.param("word", id="ascii"), pytest.param("é水😀", id="unicode")])
def test_normalize_keeps_first_text_and_detaches_merged_nodes(count: int, text: str) -> None:
    root: Final[Element] = Element("p")
    root.extend(Text(text) for _ in range(count))
    children: Final[tuple[Node, ...]] = tuple(root)
    root.normalize()
    assert (tuple(root), children[0].text, [(child.parent, child.text) for child in children[1:]]) == (
        (children[0],),
        text * count,
        [(None, text)] * (count - 1),
    )


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        pytest.param(("", "", ""), [], id="empty"),
        pytest.param(("a", "", ""), ["a"], id="empty-tail"),
        pytest.param(("a", "", "b"), ["ab"], id="empty-middle"),
        pytest.param(("", "a", "b"), ["ab"], id="empty-prefix"),
    ],
)
def test_normalize_removes_empty_nodes(texts: tuple[str, ...], expected: list[str]) -> None:
    root: Final[Element] = Element("p")
    root.extend(Text(text) for text in texts)
    root.normalize()
    assert [child.text for child in root] == expected


def test_normalize_preserves_separate_runs() -> None:
    root: Final[Element] = Element("p")
    root.extend([Text("a"), Text("b"), Comment("boundary"), Text("c"), Text("d")])
    root.normalize()
    assert [(type(child), child.html) for child in root] == [(Text, "ab"), (Comment, "<!--boundary-->"), (Text, "cd")]


@pytest.mark.parametrize(
    ("existing", "expected_untouched"),
    [
        pytest.param(False, {}, id="new"),
        pytest.param(True, {f"data-{index}": "before" for index in range(3)}, id="replacement"),
    ],
)
def test_attribute_benchmark_rebuilds_input(*, existing: bool, expected_untouched: dict[str, str]) -> None:
    operation = cast("Mutating", OPERATIONS["attribute-grow"][0])
    case: Final[tuple[Element, tuple[str, ...]]] = cast(
        "tuple[Element, tuple[str, ...]]", operation.setup((3, existing))
    )
    untouched: Final[tuple[Element, tuple[str, ...]]] = cast(
        "tuple[Element, tuple[str, ...]]", operation.setup((3, existing))
    )
    operation.run(case)
    assert (dict(case[0].attrs), dict(untouched[0].attrs)) == (
        {f"data-{index}": "after" for index in range(3)},
        expected_untouched,
    )


@pytest.mark.parametrize("count", [pytest.param(2, id="pair"), pytest.param(10, id="run")])
def test_normalize_benchmark_rebuilds_input(count: int) -> None:
    operation = cast("Mutating", OPERATIONS["normalize-dom"][0])
    root: Final[Element] = cast("Element", operation.setup((count, "é😀")))
    untouched: Final[Element] = cast("Element", operation.setup((count, "é😀")))
    operation.run(root)
    assert ([child.text for child in root], [child.text for child in untouched]) == (["é😀" * count], ["é😀"] * count)


def test_empty_tail_benchmark_preserves_first_node() -> None:
    _, run, load = next(benchmark for benchmark in benchmarks() if benchmark[0] == "normalize-dom-empty-tail")
    operation = cast("Mutating", run)
    root: Final[Element] = cast("Element", operation.setup(load()))
    before: Final[tuple[Node, ...]] = tuple(root)
    operation.run(root)
    assert (tuple(root), tuple(node.text for node in before), [node.parent for node in before[1:]]) == (
        (before[0],),
        ("word", *("",) * 50_000),
        [None] * 50_000,
    )


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param(
            '<legend><input name="keep"></legend>',
            [("keep", "")],
            id="legend-outside-fieldset",
        ),
        pytest.param(
            '<fieldset disabled><input name="before"><legend><input name="keep"></legend>'
            '<legend><input name="second"></legend><input name="after"></fieldset>',
            [("keep", "")],
            id="first-legend-after-control",
        ),
        pytest.param(
            '<fieldset disabled><div><legend><input name="nested"></legend></div></fieldset>',
            [],
            id="legend-must-be-direct",
        ),
        pytest.param(
            '<fieldset disabled><legend><fieldset disabled><legend><input name="keep"></legend>'
            '<input name="inner"></fieldset></legend><input name="outer"></fieldset>',
            [("keep", "")],
            id="nested-exemptions",
        ),
        pytest.param(
            '<fieldset disabled><legend><fieldset disabled><input name="inner"></fieldset>'
            '<input name="keep"></legend></fieldset>',
            [("keep", "")],
            id="nested-disabled-without-legend",
        ),
        pytest.param(
            '<fieldset disabled><legend><input name="own" disabled><input name="keep"></legend></fieldset>',
            [("keep", "")],
            id="control-disabled-inside-exemption",
        ),
        pytest.param(
            '<fieldset disabled><legend><template><input name="inert"></template>'
            '<textarea name="keep">text</textarea></legend></fieldset>',
            [("keep", "text")],
            id="template-in-legend",
        ),
        pytest.param(
            "<fieldset disabled><legend></legend></fieldset><fieldset>"
            '<legend><input name="keep"></legend><input name="after"></fieldset>',
            [("keep", ""), ("after", "")],
            id="enabled-following-fieldset",
        ),
    ],
)
def test_form_data_fieldset_boundaries(markup: str, expected: list[tuple[str, str]]) -> None:
    form: Final[Element] = parse(f'<form>{markup}<input name="tail" value="ok"></form>').select("form")[0]
    assert form.form_data() == [*expected, ("tail", "ok")]


@pytest.mark.parametrize(
    ("case_index", "expected"),
    [
        pytest.param(0, [], id="disabled"),
        pytest.param(1, [("allowed", "yes")], id="legend"),
        pytest.param(2, [(f"n{index}", f"v{index}") for index in range(2_048)], id="enabled"),
        pytest.param(3, [(f"n{index}", f"v{index}") for index in range(4)], id="plain"),
    ],
)
def test_form_data_fieldset_shared_inputs(case_index: int, expected: list[tuple[str, str]]) -> None:
    source: Final[str] = cast("str", INPUTS["form-data-fieldsets"]()[case_index][1])
    operation: Final[Callable[[str], list[tuple[str, str]]]] = cast(
        "Callable[[str], list[tuple[str, str]]]", OPERATIONS["form-data-fieldsets"][0]
    )
    assert operation(source) == [*expected, ("tail", "ok")]


@pytest.mark.parametrize("count", [0, 1, 15, 16, 17, 32, 33, 2_049])
def test_form_data_preserves_many_values_after_detaching_inputs(count: int) -> None:
    expected: Final[list[tuple[str, str]]] = [("field", f"é水😀{index}") for index in range(count)]
    markup: Final[str] = "".join(
        f'<input name="field" value="{value}"><input disabled name="skip">' for _, value in expected
    )
    form: Final[Element] = parse(f"<form>{markup}</form>").select("form")[0]
    result: Final[list[tuple[str, str]]] = form.form_data()
    form.clear()
    assert result == expected


@pytest.mark.parametrize("count", [0, 1, 15, 16, 17, 32, 33, 2_049])
def test_form_data_preserves_many_values_after_detaching_options(count: int) -> None:
    expected: Final[list[tuple[str, str]]] = [("field", f"é水😀{index}") for index in range(count)]
    markup: Final[str] = "".join(
        f'<option selected value="{value}"></option><option selected disabled value="skip"></option>'
        for _, value in expected
    )
    form: Final[Element] = parse(f'<form><select multiple name="field">{markup}</select></form>').select("form")[0]
    result: Final[list[tuple[str, str]]] = form.form_data()
    form.clear()
    assert result == expected


def test_form_data_fieldset_refreshes_after_enabling() -> None:
    form: Final[Element] = parse(
        '<form><fieldset disabled><legend><input name="first"></legend><input name="second"></fieldset></form>'
    ).select("form")[0]
    form.form_data()
    del form.select("fieldset")[0].attrs["disabled"]
    assert form.form_data() == [("first", ""), ("second", "")]


@pytest.mark.skipif(sys.implementation.name != "cpython", reason="CPython allocation-triggered collection")
@pytest.mark.parametrize(
    ("mutation", "markup", "suffix", "counts", "replaced"),
    [
        pytest.param(
            "detach",
            '<form><fieldset disabled><legend>{controls}</legend><input name="blocked"></fieldset>'
            '<input name="tail" value="ok"></form>',
            [],
            range(1, 256),
            False,
            id="detach-before-3.12",
            marks=pytest.mark.skipif(sys.version_info >= (3, 12), reason="Python 3.12 collects the full run"),
        ),
        pytest.param(
            "detach",
            '<form><fieldset disabled><legend>{controls}</legend><input name="blocked"></fieldset>'
            '<input name="tail" value="ok"></form>',
            [("tail", "ok")],
            range(256, 257),
            False,
            id="detach-3.12",
            marks=pytest.mark.skipif(sys.version_info < (3, 12), reason="Python 3.12 collects the full run"),
        ),
        pytest.param(
            "remove",
            '<form><fieldset><legend></legend><div>{controls}</div><input name="blocked"></fieldset>'
            '<input name="tail" value="ok"></form>',
            [("tail", "ok")],
            range(1, 256),
            False,
            id="remove-before-3.12",
            marks=pytest.mark.skipif(sys.version_info >= (3, 12), reason="Python 3.12 collects the full run"),
        ),
        pytest.param(
            "remove",
            '<form><fieldset><legend></legend><div>{controls}</div><input name="blocked"></fieldset>'
            '<input name="tail" value="ok"></form>',
            [("blocked", ""), ("tail", "ok")],
            range(256, 257),
            False,
            id="remove-3.12",
            marks=pytest.mark.skipif(sys.version_info < (3, 12), reason="Python 3.12 collects the full run"),
        ),
        pytest.param(
            "replace",
            '<form><fieldset disabled><legend>{controls}</legend><input name="blocked"></fieldset>'
            '<input name="tail" value="ok"></form>',
            [("tail", "ok")],
            range(1, 256),
            True,
            id="replace-before-3.12",
            marks=pytest.mark.skipif(sys.version_info >= (3, 12), reason="Python 3.12 collects the full run"),
        ),
        pytest.param(
            "replace",
            '<form><fieldset disabled><legend>{controls}</legend><input name="blocked"></fieldset>'
            '<input name="tail" value="ok"></form>',
            [("tail", "ok")],
            range(256, 257),
            True,
            id="replace-3.12",
            marks=pytest.mark.skipif(sys.version_info < (3, 12), reason="Python 3.12 collects the full run"),
        ),
    ],
)
def test_form_data_handles_legend_changes_during_collection(
    mutation: str, markup: str, suffix: list[tuple[str, str]], counts: range, *, replaced: bool
) -> None:
    controls: Final[str] = "".join(f'<input name="n{index}" value="v{index}">' for index in range(256))
    form: Final[Element] = parse(markup.format(controls=controls)).select("form")[0]
    fieldset: Final[Element] = form.select("fieldset")[0]
    legend: Final[Element] = form.select("legend")[0]
    collect: Final[Callable[[], list[tuple[str, str]]]] = form.form_data
    thresholds: Final[tuple[int, int, int]] = gc.get_threshold()
    assert gc.isenabled()
    changed = False

    def change_legend(phase: str, _info: dict[str, int]) -> None:
        nonlocal changed
        if phase == "start" and not changed:
            changed = True
            if mutation == "replace":
                legend.insert_before(Element("legend"))
            else:
                legend.extract()
                if mutation == "remove":
                    fieldset.attrs["disabled"] = ""

    gc.disable()
    gc.collect()
    gc.callbacks.append(change_legend)
    try:
        gc.set_threshold(gc.get_count()[0] + 64, thresholds[1], thresholds[2])
        gc.enable()
        pairs: Final[list[tuple[str, str]]] = collect()
        gc.collect()
    finally:
        gc.disable()
        gc.callbacks.remove(change_legend)
        gc.set_threshold(*thresholds)
        gc.enable()
    count: Final[int] = sum(name.startswith("n") for name, _value in pairs)
    expected: Final[list[tuple[str, str]]] = [(f"n{index}", f"v{index}") for index in range(count)]
    assert count in counts
    assert (changed, legend.parent == fieldset, legend.parent is None) == (True, replaced, not replaced)
    assert pairs == [*expected, *suffix]


@pytest.mark.skipif(sys.implementation.name != "cpython", reason="CPython allocation-triggered collection")
def test_form_data_rereads_an_optgroup_disabled_during_collection() -> None:
    options: Final[str] = "".join(f'<option selected value="v{index}">' for index in range(256))
    form: Final[Element] = parse(
        f'<form><select multiple name="s"><optgroup>{options}</optgroup></select><input name="tail" value="ok"></form>'
    ).select("form")[0]
    group: Final[Element] = form.select("optgroup")[0]
    collect: Final[Callable[[], list[tuple[str, str]]]] = form.form_data
    thresholds: Final[tuple[int, int, int]] = gc.get_threshold()
    restore_gc: Final[Callable[[], None]] = {True: gc.enable, False: gc.disable}[gc.isenabled()]
    changed = False

    def disable_group(phase: str, _info: dict[str, int]) -> None:
        nonlocal changed
        if phase == "start" and not changed:
            changed = True
            group.attrs["disabled"] = ""

    gc.disable()
    gc.collect()
    gc.callbacks.append(disable_group)
    try:
        gc.set_threshold(gc.get_count()[0] + 64, thresholds[1], thresholds[2])
        gc.enable()
        pairs: Final[list[tuple[str, str]]] = collect()
        gc.collect()
    finally:
        gc.disable()
        gc.callbacks.remove(disable_group)
        gc.set_threshold(*thresholds)
        restore_gc()
    count: Final[int] = sum(name == "s" for name, _value in pairs)
    assert count == 256 if sys.version_info >= (3, 12) else 0 < count < 256
    assert (changed, pairs) == (True, [*(("s", f"v{index}") for index in range(count)), ("tail", "ok")])


@pytest.fixture
def radio_scope_document() -> Document:
    return parse(
        '<form><input type=radio name="é水😀" checked><input type=radio name="é水😀"></form>'
        '<form><input type=radio name="é水😀" checked></form>'
    )


@pytest.mark.parametrize("group_size", [2, 4000])
def test_radio_group_assignments_stay_linear(group_size: int, work_steps: WorkSteps) -> None:
    def select_all(size: int) -> Callable[[], None]:
        fields = "".join(f"<input type=radio name=q{index // group_size} form=f>" for index in range(size))
        radios = parse(f"<form id=f></form>{fields}").select("input")

        def check() -> None:
            for radio in radios:
                radio.checked = True
            assert [index for index, radio in enumerate(radios) if radio.checked] == list(
                range(min(size, group_size) - 1, size, group_size)
            )

        return check

    work_steps.assert_linear(select_all, (1000, 4000))


def test_radio_group_index_survives_unrelated_attribute_writes(work_steps: WorkSteps) -> None:
    def fill(size: int) -> Callable[[], None]:
        questions = "".join(
            f"<p><input type=radio name=q{i}><input type=radio name=q{i}><input name=t{i}>" for i in range(size)
        )
        inputs = parse(f"<form>{questions}</form>").select("input")

        def answer() -> None:
            for index in range(0, len(inputs), 3):
                inputs[index].checked = True
                inputs[index + 2].attrs["value"] = "answer"

        return answer

    work_steps.assert_linear(fill, (250, 1000))


def test_radio_group_follows_attribute_edits_between_checks() -> None:
    first, second = parse("<form id=f><p><input type=radio name=q></p><p><input type=radio name=q></p></form>").select(
        "input"
    )
    states: list[tuple[bool, bool]] = []
    first.checked = True
    second.attrs["value"] = "v"
    del second.attrs["value"]
    second.attrs["checked"] = ""
    first.checked = True
    states.append((first.checked, second.checked))
    del first.attrs["name"]
    first.attrs["checked"] = ""
    second.checked = True
    states.append((first.checked, second.checked))
    first.attrs["name"] = "q"
    first.checked = True
    states.append((first.checked, second.checked))
    first.attrs["type"] = "checkbox"
    second.checked = True
    states.append((first.checked, second.checked))
    first.attrs["type"] = "radio"
    first.checked = True
    second.attrs["form"] = "g"
    second.checked = True
    states.append((first.checked, second.checked))
    assert states == [(True, False), (True, True), (True, False), (True, True), (True, True)]


def test_radio_group_changes_ignore_unrelated_forms(work_steps: WorkSteps) -> None:
    def select_first(size: int) -> Callable[[], None]:
        forms = "<form><input type=radio name=q><input type=radio name=q></form>" * size
        first, second = parse(forms).select("input")[:2]

        def check() -> None:
            for _ in range(32):
                first.checked = True
                second.checked = True
            assert (first.checked, second.checked) == (False, True)

        return check

    work_steps.assert_within(select_first(256), select_first(1), factor=2)


@pytest.mark.parametrize("padding", [pytest.param("", id="small"), pytest.param("<br>" * 32, id="large")])
def test_radio_group_skips_unnamed_sibling(padding: str) -> None:
    radios = parse(
        f"<form><input type=radio name=q checked> {padding}<input type=radio checked><input type=radio name=q></form>"
    ).select("input")
    radios[-1].checked = True
    assert [radio.checked for radio in radios] == [False, True, True]


def test_radio_group_outside_the_document_index() -> None:
    document = parse("<section><input type=radio name=q checked><input type=radio name=q></section>")
    section = document.select("section")[0]
    first, second = section.select("input")
    section.extract()
    assert document.select("input") == []
    second.checked = True
    assert (first.checked, second.checked) == (False, True)


def test_radio_group_rebuilds_after_edits(radio_scope_document: Document) -> None:
    first, second, outside = radio_scope_document.select("input")
    second.checked = True
    first.attrs["name"] = "other"
    first.checked = True
    assert second.checked is True
    second.attrs["name"] = "other"
    second.checked = True
    assert first.checked is False
    first.attrs["type"] = "checkbox"
    first.checked = True
    second.checked = True
    assert first.checked is True
    form = radio_scope_document.select("form")[0]
    form.attrs["id"] = "f"
    outside.attrs["name"] = "other"
    outside.attrs["form"] = "f"
    outside.checked = True
    assert second.checked is False
    form.attrs["id"] = "renamed"
    second.checked = True
    assert outside.checked is True
    form.append(Element("input", {"type": "radio", "name": "other", "checked": ""}))
    second.checked = True
    assert [node.checked for node in form.select("input")] == [True, True, False]


def test_radio_group_index_keeps_unedited_scope(radio_scope_document: Document) -> None:
    form: Final[Element] = radio_scope_document.select("form")[0]
    _first, selected, outside = radio_scope_document.select("input")
    selected.checked = True
    assert ([node.checked for node in form.children if isinstance(node, Element)], outside.checked) == (
        [False, True],
        True,
    )


def test_radio_group_index_follows_renamed_radio(radio_scope_document: Document) -> None:
    form: Final[Element] = radio_scope_document.select("form")[0]
    first, selected, outside = radio_scope_document.select("input")
    first.attrs["name"] = "other"
    selected.checked = True
    assert ([node.checked for node in form.children if isinstance(node, Element)], outside.checked) == (
        [True, True],
        True,
    )


def test_radio_group_index_follows_retyped_radio(radio_scope_document: Document) -> None:
    form: Final[Element] = radio_scope_document.select("form")[0]
    first, selected, outside = radio_scope_document.select("input")
    first.attrs["type"] = "checkbox"
    selected.checked = True
    assert ([node.checked for node in form.children if isinstance(node, Element)], outside.checked) == (
        [True, True],
        True,
    )


def test_radio_group_index_follows_appended_radio(radio_scope_document: Document) -> None:
    form: Final[Element] = radio_scope_document.select("form")[0]
    _first, selected, outside = radio_scope_document.select("input")
    form.append(Element("input", {"type": "radio", "name": "é水😀", "checked": ""}))
    radio_scope_document.select("input")
    selected.checked = True
    assert ([node.checked for node in form.children if isinstance(node, Element)], outside.checked) == (
        [False, True, False],
        True,
    )


def test_radio_group_index_follows_detached_form(radio_scope_document: Document) -> None:
    form: Final[Element] = radio_scope_document.select("form")[0]
    _first, selected, outside = radio_scope_document.select("input")
    form.extract()
    radio_scope_document.select("input")
    selected.checked = True
    assert ([node.checked for node in form.children if isinstance(node, Element)], outside.checked) == (
        [False, True],
        True,
    )


def test_radio_group_index_preserves_attribute_observer_order() -> None:
    document: Final[Document] = parse("<form><input type=radio name=a checked><input type=radio name=a></form>")
    form: Final[Element] = document.select("form")[0]
    first, selected = document.select("input")
    observer: Final[MutationObserver] = MutationObserver()
    observer.observe(form, attributes=True, subtree=True, attribute_old_value=True)
    selected.checked = True
    assert [(record.target, record.attribute_name, record.old_value) for record in observer.take_records()] == [
        (selected, "checked", None),
        (first, "checked", ""),
    ]


@pytest.mark.parametrize(
    ("case", "selected"),
    [
        pytest.param(0, 15, id="document-radios"),
        pytest.param(1, 9, id="unindexed-change"),
        pytest.param(2, 15, id="many-forms"),
        pytest.param(3, 1, id="invalidation"),
    ],
)
def test_radio_group_benchmark_output(case: int, selected: int) -> None:
    operation = cast("Mutating", OPERATIONS["radio-group"][0])
    data: Final[Case] = INPUTS["radio-group"]()[case][1]
    assert operation.run(operation.setup(data)) == tuple(index == selected for index in range(16))


@pytest.fixture
def document_scope_radios() -> Document:
    return parse(
        '<input type=radio name="é水😀" checked><input type=radio name="é水😀">'
        '<input type=radio name=other checked><input type=checkbox name="é水😀" checked>'
    )


def test_radio_group_document_scope_keeps_other_names_and_types(document_scope_radios: Document) -> None:
    radios: Final[list[Element]] = [
        node for node in document_scope_radios.children[0].children[-1].children if isinstance(node, Element)
    ]
    radios[1].checked = True
    assert [node.checked for node in radios] == [False, True, True, True]


def test_radio_group_document_scope_after_index_keeps_other_names_and_types(document_scope_radios: Document) -> None:
    radios: Final[list[Element]] = [
        node for node in document_scope_radios.children[0].children[-1].children if isinstance(node, Element)
    ]
    document_scope_radios.select("input")
    radios[1].checked = True
    assert [node.checked for node in radios] == [False, True, True, True]


@pytest.mark.skipif(sys.implementation.name != "cpython", reason="CPython allocation-triggered collection")
@pytest.mark.parametrize(
    ("method", "expected"),
    [
        pytest.param("values", ["old", ["before", "value"], "tail"], id="values"),
        pytest.param("items", [("id", "old"), ("class", ["before", "value"]), ("title", "tail")], id="items"),
        pytest.param("copy", {"id": "old", "class": ["before", "value"], "title": "tail"}, id="copy"),
    ],
)
@pytest.mark.parametrize("offset", [0, 1, 2, 3])
def test_attrs_snapshot_during_collection(
    method: str,
    expected: list[str | list[str] | tuple[str, str | list[str]]] | dict[str, str | list[str]],
    offset: int,
) -> None:
    thresholds: Final[tuple[int, int, int]] = gc.get_threshold()
    assert gc.isenabled()
    gc.disable()
    gc.collect()
    attrs = Element("a", {"id": "old", "class": "before value", "title": "tail"}).attrs
    collect = getattr(attrs, method)
    changed = False

    def replace_values(phase: str, _info: dict[str, int]) -> None:
        nonlocal changed
        if phase == "start" and not changed:
            changed = True
            attrs["id"] = "new"
            attrs["class"] = "after value"
            attrs["title"] = "changed"

    # Exhaust freelists so list and tuple allocations can trigger collection.
    lists: Final[list[list[None]]] = [[] for _ in range(512)]
    tuples: Final[list[tuple[int, None]]] = [(index, None) for index in range(4096)]
    gc.callbacks.append(replace_values)
    try:
        gc.set_threshold(gc.get_count()[0] + offset, thresholds[1], thresholds[2])
        gc.enable()
        result = collect()
        gc.collect()
    finally:
        gc.disable()
        gc.callbacks.remove(replace_values)
        gc.set_threshold(*thresholds)
        gc.enable()
        lists.clear()
        tuples.clear()
    assert (changed, result, attrs.copy()) == (
        True,
        expected,
        {"id": "new", "class": ["after", "value"], "title": "changed"},
    )


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        pytest.param("keys", [], id="keys"),
        pytest.param("values", [], id="values"),
        pytest.param("items", [], id="items"),
        pytest.param("copy", {}, id="copy"),
    ],
)
def test_attrs_empty_snapshot(method: str, expected: list[str] | list[tuple[str, str]] | dict[str, str]) -> None:
    attrs = Element("div").attrs
    assert getattr(attrs, method)() == expected


def test_attrs_names_iterator_snapshot() -> None:
    attrs = Element("div", {"id": "first", "data-name": "second"}).attrs
    snapshot: Final[Iterator[str]] = iter(attrs)
    attrs["later"] = "third"
    assert list(snapshot) == ["id", "data-name"]


def test_attrs_names_keys_snapshot() -> None:
    attrs = Element("div", {"id": "first", "data-name": "second"}).attrs
    snapshot = attrs.keys()
    attrs["later"] = "third"
    assert list(snapshot) == ["id", "data-name"]


@pytest.mark.parametrize("threaded", [pytest.param(False, id="same-thread"), pytest.param(True, id="other-thread")])
@pytest.mark.parametrize(
    ("checked", "source_checked"),
    [pytest.param(False, "checked", id="uncheck"), pytest.param(True, "", id="check")],
)
@pytest.mark.parametrize("kind", [pytest.param("radio", id="radio"), pytest.param("checkbox", id="checkbox")])
def test_checked_truth_callback_adopts_input(kind: str, *, checked: bool, source_checked: str, threaded: bool) -> None:
    source = parse(f'<form><input type="{kind}" name="group" {source_checked}></form>')
    destination = parse(f'<form><input type="{kind}" name="group" checked></form>')
    field = source.select("input")[0]
    form = destination.select("form")[0]

    class AdoptingTruth:
        def __bool__(self) -> bool:
            if threaded:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    executor.submit(form.append, field).result(timeout=5)
            else:
                form.append(field)
            return checked

    field.checked = cast("bool", AdoptingTruth())
    assert [item.checked for item in destination.select("input")] == [kind != "radio" or not checked, checked]


@pytest.mark.parametrize("checked", [pytest.param(False, id="uncheck"), pytest.param(True, id="check")])
@pytest.mark.parametrize("mutation", [pytest.param("tag", id="tag"), pytest.param("type", id="type")])
def test_checked_truth_callback_invalidates_input(mutation: str, *, checked: bool) -> None:
    field = parse("<input type=radio>").select("input")[0]

    class MutatingTruth:
        def __bool__(self) -> bool:
            if mutation == "tag":
                field.tag = "div"
            else:
                field.attrs["type"] = "text"
            return checked

    with pytest.raises(TypeError, match="checked can only be set on a checkbox or radio input"):
        field.checked = cast("bool", MutatingTruth())


def _anchor() -> Element:
    return Element("a", {"id": "x", "class": "c1 c2", "href": "h"})


class _BrokenMapping:
    # A mapping-like object whose keys() raises, so copying it into a dict fails.
    @staticmethod
    def keys() -> NoReturn:
        msg = "broken"
        raise RuntimeError(msg)


def test_attrs_is_a_mutable_mapping() -> None:
    assert isinstance(_anchor().attrs, MutableMapping)


def test_attrs_copy_is_a_dict_snapshot() -> None:
    element = _anchor()
    snapshot = element.attrs.copy()
    element.attrs["id"] = "changed"
    assert snapshot == {"id": "x", "class": ["c1", "c2"], "href": "h"}


def test_attrs_pop_returns_the_value() -> None:
    assert _anchor().attrs.pop("href") == "h"


def test_attrs_pop_removes_the_attribute() -> None:
    element = _anchor()
    element.attrs.pop("href")
    assert element.html == '<a id="x" class="c1 c2"></a>'


@pytest.mark.parametrize("key", [pytest.param("missing", id="absent-name"), pytest.param(3, id="non-str")])
def test_attrs_pop_missing_returns_the_default(key: str | int) -> None:
    assert _anchor().attrs.pop(key, "fallback") == "fallback"  # ty: ignore[no-matching-overload]  # passes arguments no overload accepts on purpose to check the error


@pytest.mark.parametrize("key", [pytest.param("missing", id="absent-name"), pytest.param(3, id="non-str")])
def test_attrs_pop_missing_without_default_raises(key: str | int) -> None:
    with pytest.raises(KeyError):
        _anchor().attrs.pop(key)  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda attrs: attrs.pop(), id="pop"),
        pytest.param(lambda attrs: attrs.setdefault(), id="setdefault"),
    ],
)
def test_attrs_methods_require_a_key(call: Callable[[MutableMapping[str, str | list[str] | None]], object]) -> None:
    with pytest.raises(TypeError):
        call(_anchor().attrs)


def test_attrs_popitem_removes_the_last_pair() -> None:
    element = _anchor()
    assert (element.attrs.popitem(), element.html) == (("href", "h"), '<a id="x" class="c1 c2"></a>')


def test_attrs_popitem_on_empty_raises() -> None:
    with pytest.raises(KeyError, match="empty"):
        Element("a").attrs.popitem()


def test_attrs_clear_removes_everything() -> None:
    element = _anchor()
    element.attrs.clear()
    assert element.html == "<a></a>"


def test_attrs_clear_records_each_removal_last_first() -> None:
    element = _anchor()
    observer = MutationObserver()
    observer.observe(element, attribute_old_value=True)
    element.attrs.clear()
    assert [(record.attribute_name, record.old_value) for record in observer.take_records()] == [
        ("href", "h"),
        ("class", "c1 c2"),
        ("id", "x"),
    ]


def _drain_with_popitem(attrs: MutableMapping[str, str | list[str] | None], _names: list[str]) -> None:
    while attrs:
        attrs.popitem()


def _delete_each(attrs: MutableMapping[str, str | list[str] | None], names: list[str]) -> None:
    for name in names:
        del attrs[name]


def _pop_each(attrs: MutableMapping[str, str | list[str] | None], names: list[str]) -> None:
    for name in names:
        attrs.pop(name)


def _read_each(attrs: MutableMapping[str, str | list[str] | None], names: list[str]) -> None:
    for name in names:
        attrs[name]


def _cycle_through_front(attrs: MutableMapping[str, str | list[str] | None], names: list[str]) -> None:
    for name in names * 3:
        del attrs[name]
        attrs[name] = None


@pytest.mark.parametrize(
    ("operation", "reverse"),
    [
        pytest.param(lambda attrs, _names: attrs.clear(), False, id="clear"),
        pytest.param(_drain_with_popitem, False, id="popitem"),
        pytest.param(_delete_each, False, id="del-first-to-last"),
        pytest.param(_delete_each, True, id="del-last-to-first"),
        pytest.param(_pop_each, False, id="pop-first-to-last"),
        pytest.param(_pop_each, True, id="pop-last-to-first"),
        pytest.param(_read_each, False, id="read-each"),
        pytest.param(_cycle_through_front, False, id="del-first-then-append"),
    ],
)
def test_attrs_by_name_and_drain_stay_linear(
    work_steps: WorkSteps,
    operation: Callable[[MutableMapping[str, str | list[str] | None], list[str]], None],
    *,
    reverse: bool,
) -> None:
    def build(count: int) -> Callable[[], None]:
        names = [f"q{index}x" for index in range(count)]
        return partial(operation, first(f"<p {' '.join(names)}>", "p").attrs, names[::-1] if reverse else names)

    work_steps.assert_linear(build, (700, 2_800))


@pytest.mark.parametrize(
    "removed",
    [
        pytest.param([0, 1, 2], id="leading"),
        pytest.param([47, 46, 45], id="trailing"),
        pytest.param([10, 30, 20, 25], id="middle"),
        pytest.param(list(range(48)), id="all-first-to-last"),
    ],
)
def test_attrs_delete_by_name_keeps_the_rest_in_order(removed: list[int]) -> None:
    names = [f"m{index}" for index in range(48)]
    element = first(f"<p {' '.join(f'{name}={index}' for index, name in enumerate(names))}>", "p")
    for index in removed:
        del element.attrs[names[index]]
    kept = [name for index, name in enumerate(names) if index not in removed]
    assert (list(element.attrs), [element.attrs[name] for name in kept], element.attrs.get(names[removed[0]])) == (
        kept,
        [str(names.index(name)) for name in kept],
        None,
    )


def test_attrs_foreign_names_found_after_removals_move_them() -> None:
    names = [f"f{index}" for index in range(40)]
    spelled = [*names[:5], "viewBox", *names[5:35], "preserveAspectRatio", *names[35:]]
    svg = first(f"<svg {' '.join(f'{name}={name}' for name in spelled)}></svg>", "svg")
    # a wide element scans its first three lookups, so these reads make the removals below move indexed entries
    assert [svg.attrs[name] for name in names[:3]] == names[:3]
    del svg.attrs["f8"]
    del svg.attrs["f33"]
    found = (svg.attrs.get("viewbox"), svg.attrs.get("preserveaspectratio"))
    del svg.attrs["viewBox"]
    assert (found, "viewbox" in svg.attrs, list(svg.attrs)) == (
        ("viewBox", "preserveAspectRatio"),
        False,
        [name for name in spelled if name not in {"f8", "f33", "viewBox"}],
    )


def test_attrs_removal_finds_names_deep_in_shared_chains() -> None:
    interned = [f"c{index}" for index in range(700)]
    spaced = interned[::64][:11]
    kept = [*spaced, *interned[1:30]]
    element = parse(f"<i {' '.join(interned)}></i><p {' '.join(f'{name}={name}' for name in kept)}></p>").find("p")
    assert element is not None
    for name in spaced[:3]:
        del element.attrs[name]
    del element.attrs[spaced[-1]]
    remaining = [name for name in kept if name not in {*spaced[:3], spaced[-1]}]
    assert (list(element.attrs), [element.attrs[name] for name in remaining]) == (remaining, remaining)


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<body a><body b>", ["a", "b"], id="grows"),
        pytest.param("<body a><body b><body c><body d>", ["a", "b", "c", "d"], id="fits-after-growth"),
    ],
)
def test_attrs_merged_from_repeated_body_tags(html: str, expected: list[str]) -> None:
    assert list(first(html, "body").attrs) == expected


def test_attrs_removal_by_position_after_growth_keeps_lookups_right() -> None:
    names = [f"g{index}" for index in range(63)]
    element = first(f"<p {' '.join(names)}>", "p")
    assert "g0" in element.attrs
    element.attrs["extra1"] = "1"
    element.attrs["extra2"] = "2"
    for _ in range(34):
        element.attrs.popitem()
    del element.attrs["g0"]
    del element.attrs["g30"]
    element.attrs["tail"] = "t"
    assert (list(element.attrs), "g1" in element.attrs, "g0" in element.attrs) == (
        [*names[1:30], "tail"],
        True,
        False,
    )


def test_attrs_appends_after_leading_removals_keep_order() -> None:
    element = first(f"<p {' '.join(f'h{index}' for index in range(40))}>", "p")
    added = [f"n{index}" for index in range(100)]
    for index, name in enumerate(added):
        del element.attrs[next(iter(element.attrs))]
        element.attrs[name] = str(index)
    assert (list(element.attrs), element.attrs["n99"], element.html.count("=")) == (
        added[60:],
        "99",
        40,
    )


def test_attrs_setdefault_keeps_an_existing_value() -> None:
    element = _anchor()
    assert (element.attrs.setdefault("id", "other"), element.attrs["id"]) == ("x", "x")


def test_attrs_setdefault_stores_a_missing_value() -> None:
    element = _anchor()
    assert (element.attrs.setdefault("title", "t"), element.attrs["title"]) == ("t", "t")


@pytest.mark.parametrize(
    ("key", "value", "error"),
    [
        pytest.param(3, "v", TypeError, id="non-str-name"),
        pytest.param("title", 3, TypeError, id="bad-value"),
    ],
)
def test_attrs_setdefault_rejects_invalid_input(key: int | str, value: int | str, error: type[Exception]) -> None:
    with pytest.raises(error):
        _anchor().attrs.setdefault(key, value)  # ty: ignore[no-matching-overload]  # passes arguments no overload accepts on purpose to check the error


@pytest.mark.parametrize(
    "apply",
    [
        pytest.param(lambda attrs: attrs.update({"title": "t"}), id="mapping"),
        pytest.param(lambda attrs: attrs.update([("title", "t")]), id="pairs"),
        pytest.param(lambda attrs: attrs.update(title="t"), id="keywords"),
        pytest.param(lambda attrs: attrs.update({"title": "x"}, title="t"), id="keywords-win"),
    ],
)
def test_attrs_update_sets_the_pairs(apply: Callable[[MutableMapping[str, str | list[str] | None]], None]) -> None:
    element = Element("a")
    apply(element.attrs)
    assert element.html == '<a title="t"></a>'


def test_attrs_update_without_arguments_changes_nothing() -> None:
    element = _anchor()
    element.attrs.update()
    assert element.html == '<a id="x" class="c1 c2" href="h"></a>'


def test_attrs_update_with_malformed_pairs_changes_nothing() -> None:
    element = _anchor()
    with pytest.raises(ValueError, match=r"length|pairs"):  # CPython and PyPy word the error differently
        element.attrs.update([("title", "t"), ("bad",)])  # ty: ignore[no-matching-overload]  # passes arguments no overload accepts on purpose to check the error
    assert element.html == '<a id="x" class="c1 c2" href="h"></a>'


def test_attrs_update_takes_at_most_one_positional_argument() -> None:
    with pytest.raises(TypeError, match="update"):
        _anchor().attrs.update({}, {})  # ty: ignore[no-matching-overload]  # passes arguments no overload accepts on purpose to check the error


def test_attrs_update_with_a_bad_value_raises() -> None:
    with pytest.raises(TypeError, match="attribute value"):
        _anchor().attrs.update({"title": 3})  # ty: ignore[no-matching-overload]  # passes arguments no overload accepts on purpose to check the error


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        pytest.param({"id": "x", "class": ["c1", "c2"], "href": "h"}, True, id="equal-dict"),
        pytest.param({"id": "x"}, False, id="different-dict"),
        pytest.param(MappingProxyType({"id": "x", "class": ["c1", "c2"], "href": "h"}), True, id="other-mapping"),
        pytest.param(_anchor().attrs, True, id="other-view"),
        pytest.param([("id", "x")], False, id="non-mapping"),
    ],
)
def test_attrs_equality(other: Mapping[str, str | list[str] | None] | list[tuple[str, str]], *, expected: bool) -> None:
    assert (_anchor().attrs == other) is expected


def test_attrs_inequality_with_a_dict() -> None:
    assert _anchor().attrs != {}


def test_attrs_ordering_is_unsupported() -> None:
    with pytest.raises(TypeError):
        _ = _anchor().attrs < {}  # ty: ignore[unsupported-operator]  # applies an operator the mapping rejects on purpose to check the error


def test_attrs_equality_with_a_broken_mapping_raises() -> None:
    with pytest.raises(RuntimeError, match="broken"):
        _ = _anchor().attrs == _BrokenMapping()


def test_attrs_is_unhashable() -> None:
    with pytest.raises(TypeError, match="unhashable"):
        hash(_anchor().attrs)


def test_attrs_or_mapping_returns_a_merged_dict() -> None:
    assert _anchor().attrs | {"href": "new"} == {"id": "x", "class": ["c1", "c2"], "href": "new"}


def test_mapping_or_attrs_returns_a_merged_dict() -> None:
    assert {"href": "old", "rel": "r"} | _anchor().attrs == {"href": "h", "rel": "r", "id": "x", "class": ["c1", "c2"]}


def test_attrs_or_attrs_returns_a_merged_dict() -> None:
    assert _anchor().attrs | Element("b", {"title": "t"}).attrs == {
        "id": "x",
        "class": ["c1", "c2"],
        "href": "h",
        "title": "t",
    }


def test_attrs_or_leaves_the_element_unchanged() -> None:
    element = _anchor()
    _ = element.attrs | {"title": "t"}
    assert element.html == '<a id="x" class="c1 c2" href="h"></a>'


@pytest.mark.parametrize(
    "combine",
    [
        pytest.param(lambda attrs: attrs | 3, id="non-mapping-right"),
        pytest.param(lambda attrs: 3 | attrs, id="non-mapping-left"),
    ],
)
def test_attrs_or_non_mapping_is_unsupported(
    combine: Callable[[MutableMapping[str, str | list[str] | None]], object],
) -> None:
    with pytest.raises(TypeError):
        combine(_anchor().attrs)


@pytest.mark.parametrize(
    "combine",
    [
        pytest.param(lambda attrs: attrs | _BrokenMapping(), id="broken-right"),
        pytest.param(lambda attrs: _BrokenMapping() | attrs, id="broken-left"),
    ],
)
def test_attrs_or_broken_mapping_raises(
    combine: Callable[[MutableMapping[str, str | list[str] | None]], object],
) -> None:
    with pytest.raises(RuntimeError, match="broken"):
        combine(_anchor().attrs)


def test_attrs_inplace_or_updates_the_element() -> None:
    element = _anchor()
    attrs = element.attrs
    attrs |= {"href": "new"}
    assert element.html == '<a id="x" class="c1 c2" href="new"></a>'


def test_attrs_inplace_or_non_mapping_is_unsupported() -> None:
    attrs = _anchor().attrs
    with pytest.raises(TypeError):
        attrs |= 3  # ty: ignore[unsupported-operator]  # applies an operator the mapping rejects on purpose to check the error


def test_attrs_inplace_or_with_a_bad_value_raises() -> None:
    attrs = _anchor().attrs
    with pytest.raises(TypeError, match="attribute value"):
        attrs |= {"title": 3}  # ty: ignore[unsupported-operator]  # applies an operator the mapping rejects on purpose to check the error


def test_rename_keeps_attributes_and_children() -> None:
    document = parse('<div id="a" class="c"><b>x</b></div>')
    _selected_element(document, "div").tag = "section"
    assert _selected_element(document, "body").inner_html == '<section id="a" class="c"><b>x</b></section>'


def _selected_element(root: Document | Element, selector: str) -> Element:
    found = root.select_one(selector)
    assert isinstance(found, Element)
    return found


def test_rename_is_found_under_the_new_name() -> None:
    document = parse("<div><b>x</b></div>")
    assert len(document.find_all("div")) == 1  # builds the whole-tree tag index the rename must drop
    _selected_element(document, "div").tag = "section"
    assert [len(document.find_all("div")), len(document.find_all("section"))] == [0, 1]


@pytest.mark.parametrize(
    ("markup", "selector", "name", "expected"),
    [
        pytest.param("<p>x</p>", "p", "SECTION", "section", id="html-lowercased"),
        pytest.param("<p>x</p>", "p", "My-Widget", "my-widget", id="custom-lowercased"),
        pytest.param("<svg><rect/></svg>", "rect", "foreignObject", "foreignObject", id="svg-keeps-case"),
    ],
)
def test_rename_spelling(markup: str, selector: str, name: str, expected: str) -> None:
    element = _selected_element(parse(markup), selector)
    element.tag = name
    assert element.tag == expected


def test_rename_keeps_the_namespace() -> None:
    element = _selected_element(parse("<svg><rect/></svg>"), "rect")
    element.tag = "circle"
    assert element.namespace == Namespace.SVG


def test_rename_in_xml_keeps_case() -> None:
    element = parse_xml("<a><B/></a>").find("B")
    assert element is not None
    element.tag = "cC"
    assert element.tag == "cC"


def test_rename_to_raw_text_serializes_text_literally() -> None:
    element = _selected_element(parse("<p>a &lt; b</p>"), "p")
    element.tag = "script"
    assert element.html == "<script>a < b</script>"


def test_rename_to_void_drops_the_end_tag() -> None:
    element = _selected_element(parse("<p></p>"), "p")
    element.tag = "br"
    assert element.html == "<br>"


@pytest.mark.parametrize(
    ("markup", "selector", "name"),
    [
        pytest.param("<p></p>", "p", "template", id="to-template"),
        pytest.param("<template><i></i></template>", "template", "div", id="from-template"),
    ],
)
def test_rename_to_or_from_template_is_rejected(markup: str, selector: str, name: str) -> None:
    element = _selected_element(parse(markup), selector)
    with pytest.raises(ValueError, match="to or from template"):
        element.tag = name


@pytest.mark.parametrize(
    ("name", "error", "message"),
    [
        pytest.param("", ValueError, "must not be empty", id="empty"),
        pytest.param("a b", ValueError, "invalid character", id="space"),
        pytest.param(3, TypeError, "tag must be a str, not int", id="not-a-str"),
    ],
)
def test_rename_rejects_a_bad_name(name: str | int, error: type[Exception], message: str) -> None:
    with pytest.raises(error, match=message):
        Element("div").tag = name  # ty: ignore[invalid-assignment]  # the invalid value tests the runtime check


@pytest.mark.parametrize(
    ("markup", "name", "expected"),
    [
        pytest.param(
            "<body><div  id=a>x</div></body>", "section", '<body><section id="a">x</section></body>', id="closed"
        ),
        pytest.param("<body><p  id=a>x</body>", "dd", '<body><dd id="a">x</body>', id="implicitly-closed"),
        pytest.param(
            "<body><p  id=a>x</body>", "section", '<body><section id="a">x</section></body>', id="end-tag-required"
        ),
        pytest.param("<body><br  id=a></body>", "hr", '<body><hr id="a"></body>', id="void"),
    ],
)
def test_rename_rewrites_the_source_tags(markup: str, name: str, expected: str) -> None:
    body = _selected_element(parse(markup, source_locations=True), "body")
    renamed = body.children[0]
    assert isinstance(renamed, Element)
    renamed.tag = name
    assert body.to_source() == expected


def test_tag_cannot_be_deleted() -> None:
    element = Element("div")
    with pytest.raises(TypeError, match="cannot delete the tag"):
        del element.tag  # ty: ignore[invalid-assignment]  # deleting the tag tests the runtime check


_RADIO_FORM_OWNER_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param("<form><input></form><input>", False, id="outside-form"),
    pytest.param(
        "<form><svg><form><foreignObject><input></foreignObject></form></svg><input></form>",
        True,
        id="foreign-form-descendant",
    ),
    pytest.param("<form><input></form><form><input></form>", False, id="separate-forms"),
    pytest.param("<form id=f><input></form><input form=f>", True, id="external-owner"),
    pytest.param("<form id=f><input></form><input form=F>", False, id="case-sensitive-owner"),
    pytest.param("<form id=é水😀><input></form><input form=é水😀>", True, id="unicode-owner"),
    pytest.param("<form id=f></form><input form=f><input form=f>", True, id="external-pair"),
    pytest.param("<form id=f></form><form id=g></form><input form=f><input form=g>", False, id="external-forms"),
    pytest.param("<form id=f></form><input form=f><input form=missing>", False, id="external-missing"),
    pytest.param('<form id=f></form><input form=f><input form="">', False, id="external-empty"),
    pytest.param("<form id=f><input><input form=missing></form>", False, id="missing-owner"),
    pytest.param('<form id=f><input><input form=""></form>', False, id="empty-owner"),
    pytest.param("<form id=f><input><input form></form>", False, id="boolean-owner"),
    pytest.param("<input><form><input form=missing></form>", True, id="both-ownerless"),
    pytest.param("<form id=f><input></form><form><input form=f></form>", True, id="owner-overrides-ancestor"),
    pytest.param("<div id=f></div><form id=f><input></form><input form=f>", False, id="nonform-id-first"),
    pytest.param("<form id=f><input></form><div id=f></div><input form=f>", True, id="form-id-first"),
    pytest.param("<svg><g id=f></g></svg><form id=f><input></form><input form=f>", False, id="foreign-id-first"),
    pytest.param("<div id=a></div><div id=i></div><form id=q><input></form><input form=q>", True, id="id-collision"),
    pytest.param(
        '<b id=""></b><div id=a></div><div id=i></div><form id=q><input form=y></form><input>',
        True,
        id="missing-collision",
    ),
    pytest.param("text<!--c--><i id></i><form id=f><input></form><input form=f>", True, id="id-walk"),
]


@pytest.mark.parametrize(("markup", "same_owner"), _RADIO_FORM_OWNER_CASES)
@pytest.mark.parametrize("selected", [pytest.param(0, id="first"), pytest.param(1, id="second")])
def test_radio_group_form_owner_walks_descendants(markup: str, selected: int, *, same_owner: bool) -> None:
    document: Final[Document] = parse(markup)
    radios: Final[list[Element]] = [
        node for node in document.descendants if isinstance(node, Element) and node.tag == "input"
    ]
    for radio in radios:
        radio.attrs.update(type="radio", name="group", checked="")
    radios[selected].checked = True
    assert [radio.checked for radio in radios] == [index == selected or not same_owner for index in range(2)]


@pytest.mark.parametrize(("markup", "same_owner"), _RADIO_FORM_OWNER_CASES)
@pytest.mark.parametrize("selected", [pytest.param(0, id="first"), pytest.param(1, id="second")])
def test_radio_group_form_owner_uses_index(markup: str, selected: int, *, same_owner: bool) -> None:
    document: Final[Document] = parse(markup)
    radios: Final[list[Element]] = [
        node for node in document.descendants if isinstance(node, Element) and node.tag == "input"
    ]
    for radio in radios:
        radio.attrs.update(type="radio", name="group", checked="")
    document.select("input")
    radios[selected].checked = True
    assert [radio.checked for radio in radios] == [index == selected or not same_owner for index in range(2)]


@pytest.mark.parametrize("selected", [pytest.param(0, id="outer"), pytest.param(1, id="inner")])
def test_radio_group_nested_forms(selected: int) -> None:
    outer: Final[Element] = Element("form")
    inner: Final[Element] = Element("form")
    outer.append(Element("input", {"type": "radio", "name": "x", "checked": ""}))
    inner.append(Element("input", {"type": "radio", "name": "x", "checked": ""}))
    outer.append(Element("div", children=[inner]))
    radios: Final[list[Element]] = list(outer.find_all("input"))
    radios[selected].checked = True
    assert [radio.checked for radio in radios] == [True, True]


@pytest.mark.parametrize("selected", [pytest.param(0, id="outer"), pytest.param(1, id="inner")])
def test_radio_group_nested_forms_followed(selected: int) -> None:
    outer: Final[Element] = Element("form")
    inner: Final[Element] = Element("form")
    outer.append(Element("input", {"type": "radio", "name": "x", "checked": ""}))
    inner.append(Element("input", {"type": "radio", "name": "x", "checked": ""}))
    outer.append(Element("div", children=[inner]))
    outer.append(Element("input", {"type": "radio", "name": "x", "checked": ""}))
    radios: Final[list[Element]] = list(outer.find_all("input"))
    radios[selected].checked = True
    assert [radio.checked for radio in radios] == [True, True, selected == 1]


@pytest.mark.parametrize("selected", [pytest.param(0, id="first"), pytest.param(1, id="second")])
def test_radio_group_explicit_owner_detached(selected: int) -> None:
    document: Final[Document] = parse(
        "<form><input type=radio name=x checked><input type=radio name=x form=missing checked></form>"
    )
    form: Final[Element] = document.select("form")[0]
    radios: Final[list[Element]] = list(form.find_all("input"))
    form.extract()
    radios[selected].checked = True
    assert [radio.checked for radio in radios] == [index == selected for index in range(2)]


@pytest.mark.parametrize("selected", [pytest.param(0, id="first"), pytest.param(1, id="second")])
def test_radio_group_explicit_owner_connected(selected: int) -> None:
    document: Final[Document] = parse(
        "<form><input type=radio name=x checked><input type=radio name=x form=missing checked></form>"
    )
    radios: Final[list[Element]] = list(document.select("form")[0].find_all("input"))
    radios[selected].checked = True
    assert [radio.checked for radio in radios] == [True, True]


def test_radio_group_shadow_form_owner_detached() -> None:
    document: Final[Document] = parse("<form id=f><input type=radio name=x checked></form><div></div>")
    host: Final[Element] = document.select("div")[0]
    host.extract()
    shadow: Final[ShadowRoot] = host.attach_shadow()
    form: Final[Element] = Element("form", {"id": "f"})
    form.append(Element("input", {"type": "radio", "name": "x", "checked": ""}))
    shadow.append(form)
    shadow.append(Element("input", {"type": "radio", "name": "x", "form": "f"}))
    first, selected = shadow.find_all("input")
    selected.checked = True
    assert (document.select("input")[0].checked, first.checked, selected.checked) == (True, True, True)


def test_radio_group_shadow_form_owner_connected() -> None:
    document: Final[Document] = parse("<form id=f><input type=radio name=x checked></form><div></div>")
    host: Final[Element] = document.select("div")[0]
    shadow: Final[ShadowRoot] = host.attach_shadow()
    form: Final[Element] = Element("form", {"id": "f"})
    form.append(Element("input", {"type": "radio", "name": "x", "checked": ""}))
    shadow.append(form)
    shadow.append(Element("input", {"type": "radio", "name": "x", "form": "f"}))
    first, selected = shadow.find_all("input")
    selected.checked = True
    assert (document.select("input")[0].checked, first.checked, selected.checked) == (True, False, True)


@pytest.mark.parametrize("selected", [pytest.param(0, id="inside"), pytest.param(1, id="outside")])
def test_radio_group_ignores_foreign_form_ancestor(selected: int) -> None:
    document: Final[Document] = parse(
        "<svg><form><foreignObject><input type=radio name=x checked></foreignObject></form></svg>"
        "<input type=radio name=x checked>"
    )
    radios: Final[list[Element]] = list(document.find_all("input"))
    radios[selected].checked = True
    assert [radio.checked for radio in radios] == [index == selected for index in range(2)]


@pytest.mark.parametrize("selected", [pytest.param(0, id="root"), pytest.param(1, id="child")])
def test_radio_group_includes_radio_root(selected: int) -> None:
    root: Final[Element] = Element("input", {"type": "radio", "name": "x", "checked": ""})
    root.append(Element("input", {"type": "radio", "name": "x", "checked": ""}))
    child: Final[Node] = root.children[0]
    assert isinstance(child, Element)
    radios = (root, child)
    radios[selected].checked = True
    assert [radio.checked for radio in radios] == [index == selected for index in range(2)]


@pytest.mark.parametrize(
    ("count", "selected_index"),
    [
        pytest.param(1, 0, id="small-inside"),
        pytest.param(1, 2, id="small-outside"),
        pytest.param(64, 0, id="wide-inside"),
        pytest.param(64, 65, id="wide-outside"),
    ],
)
def test_radio_group_many_explicit_owners(count: int, selected_index: int) -> None:
    document: Final[Document] = parse(
        f"""{"<div></div>" * count}<form id="target"><input type=radio name=x checked></form>"""
        f"""{"".join(f'<input type=radio name=x form=target checked id="field{index}">' for index in range(count))}"""
        "<input type=radio name=x form=target>"
    )
    radios: Final[list[Element]] = list(document.find_all("input"))
    radios[selected_index].checked = True
    assert [radio.checked for radio in radios] == [index == selected_index for index in range(len(radios))]


def test_radio_group_index_probes_past_other_names_and_owners() -> None:
    # The index hashes the owner's address, so only this many groups make a probe pass both another name under the
    # same form and the same name under another form on every run.
    count: Final[int] = 256
    named: Final[str] = "".join(
        f"<input type=radio name=n{index} checked><input type=radio name=n{index}>" for index in range(count)
    )
    owned: Final[str] = "<form><input type=radio name=n0 checked></form>" * count
    radios: Final[list[Element]] = list(parse(f"<form>{named}</form>{owned}").find_all("input"))
    radios[1].checked = True
    assert [radio.checked for radio in radios] == [
        False,
        True,
        *[index % 2 == 0 for index in range(2, 2 * count)],
        *[True] * count,
    ]


def test_radio_group_ownerless_radio_among_many_form_ids() -> None:
    # The checked radio has no owner, so every other radio looks its form id up: one owned radio per form and one
    # unowned radio per absent id are enough ids that lookups walk past other ids under any hash key.
    count: Final[int] = 64
    forms: Final[str] = "".join(f"<form id=f{index}></form>" for index in range(count))
    owned: Final[str] = "".join(f"<input type=radio name=x form=f{index} checked>" for index in range(count))
    absent: Final[str] = "".join(f"<input type=radio name=x form=g{index} checked>" for index in range(count))
    radios: Final[list[Element]] = list(parse(forms + owned + absent).find_all("input"))
    radios[-1].checked = True
    assert [radio.checked for radio in radios] == [
        index < count or index == 2 * count - 1 for index in range(2 * count)
    ]


@pytest.mark.parametrize(
    ("container", "inside", "outside", "checked"),
    [
        pytest.param("form", "", "<input type=radio name=x>", True, id="form-outside"),
        pytest.param("form", "<input type=radio name=x>", "", False, id="form-inside"),
        pytest.param("section", "", "<input type=radio name=x>", False, id="ownerless-outside"),
        pytest.param("section", "<input type=radio name=x>", "", False, id="ownerless-inside"),
    ],
)
def test_radio_group_deep_ancestor_ownership(container: str, inside: str, outside: str, *, checked: bool) -> None:
    document: Final[Document] = parse(
        f"<{container}>{'<div>' * 32}"
        f"<input type=radio name=x checked><span><input type=radio name=x checked></span>{'</div>' * 32}{inside}"
        f"</{container}>{outside}"
    )
    first, second, selected = document.find_all("input")
    selected.checked = True
    assert (first.checked, second.checked, selected.checked) == (checked, checked, True)


@pytest.mark.parametrize(
    ("markup", "attr", "value"),
    [
        pytest.param("checked", "checked", "", id="valueless"),
        pytest.param("type=text", "type", "text", id="valued"),
    ],
)
def test_attrs_mapping(find: Callable[[str, str], Element], markup: str, attr: str, value: str) -> None:
    assert find(f"<input {markup}>", "input").attrs[attr] == value


@pytest.mark.parametrize(
    ("context", "selector", "expected"),
    [
        pytest.param("<div>", "div", Namespace.HTML, id="html"),
        pytest.param("<svg><circle></svg>", "circle", Namespace.SVG, id="svg"),
        pytest.param("<math><mi>x</mi></math>", "mi", Namespace.MATHML, id="mathml"),
    ],
)
def test_namespace(find: Callable[[str, str], Element], context: str, selector: str, expected: Namespace) -> None:
    assert find(f"<body>{context}</body>", selector).namespace is expected
