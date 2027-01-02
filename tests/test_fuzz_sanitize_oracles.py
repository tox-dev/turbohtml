from __future__ import annotations

import random
from typing import TYPE_CHECKING, Final

import pytest
from fuzz.sanitize_oracles import (
    _apply,  # ruff:ignore[import-private-name]  # one mutagen action, which the timed run draws only now and then
    _css_danger,  # ruff:ignore[import-private-name]  # the CSS reading the css policy oracle runs
    _dump_turbohtml,  # ruff:ignore[import-private-name]  # the tree dump the clone budget check leaves attributes out of
    _DumpLayout,  # ruff:ignore[import-private-name]  # which elements that dump writes bare
    _mutation_detail,  # ruff:ignore[import-private-name]  # the html5lib comparison the mutation oracle runs
    _parse5_requests,  # ruff:ignore[import-private-name]  # the parse5 request each output is sent as
    _parse5_verdict,  # ruff:ignore[import-private-name]  # the confirmed or html5lib-only decision
    _value_repr,  # ruff:ignore[import-private-name]  # how a finding writes its policy
    _violations,  # ruff:ignore[import-private-name]  # the policy check the policy oracle runs
    _whatwg_allows,  # ruff:ignore[import-private-name]  # no generated URL is sure to be one the URL parser rejects
)

from turbohtml import ProcessingInstruction, parse_fragment
from turbohtml.clean import OnDisallowed, Policy, sanitize_node

if TYPE_CHECKING:
    from collections.abc import Callable

_TABLE_ROWS: Final[Policy] = Policy(tags=frozenset({"table", "tr", "td"}))
_TABLE_CELLS: Final[Policy] = Policy(tags=frozenset({"table", "td"}))
_SELECT_ROW: Final[Policy] = Policy(tags=frozenset({"table", "tr", "select", "option"}))
# the scheduled run's seed 204 finding: the fourth copy of the reopened <a> is past the serializer's clone budget
_SEED_204: Final[str] = (
    "<a title=\"ignobject/><var><tr><dfn foo=abc foo='bar><path name='abc'><textarea data-foo= <;><mi>"
    '<annotation-xml encoding="><form><header><p >  </a>'
)
_SEED_204_POLICY: Final[Policy] = Policy(
    tags=frozenset({
        "a",
        "blockquote",
        "h5",
        "h6",
        "img",
        "li",
        "math",
        "ol",
        "plaintext",
        "s",
        "select",
        "small",
        "td",
        "th",
        "tr",
    }),
    attributes={"*": frozenset({"name", "ping", "title", "to"})},
    on_disallowed_tag=OnDisallowed.STRIP,
)
_TITLED: Final[Policy] = Policy(
    tags=frozenset({"a", "p", "div"}),
    attributes={"*": frozenset({"id", "title"})},
    on_disallowed_tag=OnDisallowed.STRIP,
)
_LONG_TITLE: Final[str] = "t" * 142


@pytest.mark.parametrize(
    ("markup", "policy"),
    [
        pytest.param("&#13", Policy(), id="carriage-return-reference"),
        pytest.param("a&#13;b", Policy(), id="carriage-return-in-text"),
        pytest.param("<table><tr>", Policy(tags=frozenset({"table", "tr"})), id="omitted-tbody"),
        pytest.param("<table><td>", _TABLE_CELLS, id="omitted-tbody-and-tr"),
        pytest.param("<table><tr><td>a</td></tr><tr><td>b</td></tr></table>", _TABLE_ROWS, id="adjacent-rows-merge"),
        pytest.param("<table><td>a</td> <td>b</td></table>", _TABLE_ROWS, id="text-after-omitted-cell"),
        pytest.param("<table><tr><select><option>x</option></select></tr></table>", _SELECT_ROW, id="select-branch"),
        pytest.param("<template><p>x</p></template>", Policy(tags=frozenset({"template", "p"})), id="template"),
        pytest.param('<b>a\n|    "b</b>', Policy(tags=frozenset({"b"})), id="text-line-starting-with-a-bar"),
        pytest.param("<b>a\n| <i>x</b>", Policy(tags=frozenset({"b"})), id="text-line-like-a-start-tag"),
        pytest.param(
            '<b title="a\n|  z">c</b>',
            Policy(tags=frozenset({"b"}), attributes={"b": frozenset({"title"})}),
            id="attribute-line-starting-with-a-bar",
        ),
        pytest.param(_SEED_204, _SEED_204_POLICY, id="clone-past-the-budget"),
        pytest.param(f'<a id=i title="{_LONG_TITLE}"><form><header><p>  </a>', _TITLED, id="clone-with-two-attributes"),
    ],
)
def test_reparse_matches_the_sanitized_tree(markup: str, policy: Policy) -> None:
    tree = sanitize_node(parse_fragment(markup, "div", positions=False), policy)
    assert _mutation_detail(tree, tree.inner_html, policy) is None


@pytest.mark.parametrize(
    ("markup", "policy", "alter"),
    [
        pytest.param(
            _SEED_204, _SEED_204_POLICY, lambda out: out.replace("<a>  </a>", "<a> x</a>"), id="text-after-the-clone"
        ),
        pytest.param(
            f'<a id=i title="{_LONG_TITLE}"><form><header><p>  </a>',
            _TITLED,
            lambda out: out.replace("<a>  </a>", '<a id="i">  </a>'),
            id="clone-keeping-some-attributes",
        ),
        pytest.param(
            "<p><a title=t>1<p>2", _TITLED, lambda out: out.replace('<a title="t">2', "<a>2"), id="budget-unspent"
        ),
        pytest.param("<a title=t>1</a>", _TITLED, lambda out: out.replace(' title="t"', ""), id="no-earlier-copy"),
        pytest.param(
            f"<div title={_LONG_TITLE}>1</div><div title={_LONG_TITLE}>2</div>" * 3,
            _TITLED,
            lambda out: out.replace(f'<div title="{_LONG_TITLE}">2', "<div>2"),
            id="not-a-formatting-element",
        ),
    ],
)
def test_attributes_the_clone_budget_cannot_explain_are_reported(
    markup: str, policy: Policy, alter: Callable[[str], str]
) -> None:
    tree = sanitize_node(parse_fragment(markup, "div", positions=False), policy)
    serialized = tree.inner_html
    assert alter(serialized) != serialized
    assert _mutation_detail(tree, alter(serialized), policy) is not None


@pytest.mark.parametrize(
    ("markup", "serialized", "policy"),
    [
        pytest.param("<table><td>a</td></table>", "<table><td>b</td></table>", _TABLE_CELLS, id="altered-text"),
        pytest.param(
            "<table><tr><td>a</td></tr></table>",
            '<table><tbody id="x"><tr><td>a</td></tr></tbody></table>',
            _TABLE_ROWS,
            id="attributed-wrapper",
        ),
        pytest.param("&#13;", "\r", Policy(), id="raw-carriage-return"),
        pytest.param("<b>a</b>", "<b>a</b><!--c-->", Policy(), id="extra-comment"),
        pytest.param("<b>a\n|x</b>", "<b>a\n|y</b>", Policy(tags=frozenset({"b"})), id="altered-line-after-a-bar"),
    ],
)
def test_divergence_from_the_sanitized_tree_is_reported(markup: str, serialized: str, policy: Policy) -> None:
    tree = sanitize_node(parse_fragment(markup, "div", positions=False), policy)
    assert _mutation_detail(tree, serialized, policy) is not None


@pytest.mark.parametrize(
    ("css", "danger"),
    [
        pytest.param("a{b:image-set(url('javascript:x'))}", True, id="nested-function-url"),
        pytest.param("@media screen{a{b:url(javascript:x)}}", True, id="rule-inside-at-rule"),
        pytest.param("@media screen{}a{b:c}", False, id="inert-at-rule-then-rule"),
        pytest.param("@font-face{src:url(javascript:x)}", True, id="declaration-inside-at-rule"),
    ],
)
def test_css_danger_reads_nested_values_and_at_rules(
    css: str,
    danger: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # a pytest parametrize value, not a call site
) -> None:
    assert _css_danger(css) is danger


def test_template_content_dumps_under_its_template() -> None:
    # the safety baseline escapes every template, so only an unsanitized tree or a mutated re-parse dumps one here;
    # html5lib's minidom builder keeps a template's children in place, with no content fragment line
    tree = parse_fragment("<template><p>x</p></template>", "div", positions=False)
    assert _mutation_detail(tree, tree.inner_html, Policy()) == "turbohtml @content != html5lib <p>"


def test_clone_past_the_budget_after_every_kind_of_node_is_accepted() -> None:
    # the select sends the comparison to the turbohtml re-parse, the only one that dumps template content alike, and
    # the output before the copies funds them, so the title is longer to leave the fourth one past the budget
    markup = f"<select></select><template>x</template><!--c--><a title={'t' * 200}><form><header><p>  </a>"
    tree = parse_fragment(markup, "div", positions=False)
    serialized = tree.inner_html
    tree.append(ProcessingInstruction("target", "data"))
    assert _mutation_detail(tree, serialized, Policy()) is None


def test_dump_leaves_out_the_attributes_of_the_element_a_fresh_wrapper_names() -> None:
    # a free-threaded build gives each visit of a node its own wrapper and id, so the dump matches by node equality
    tree = parse_fragment("<a title=x></a><a title=y></a>", "div", positions=False)
    layout = _DumpLayout(bare=frozenset(tree.select("a:first-child")))
    assert _dump_turbohtml(tree.children, Policy(), layout=layout) == ["| <a>", "| <a>", '|   title="y"']


@pytest.mark.parametrize(
    "leaf",
    [
        pytest.param("x", id="text"),
        # the 500 start tags fund the copies, so the title outgrows them to leave the fourth one past the budget
        pytest.param(f'<a title="{"t" * 1500}"><form><header><p>  </a>', id="clone-past-the-budget"),
    ],
)
def test_tree_just_under_the_depth_cap_is_compared(leaf: str) -> None:
    # the oracle compares trees up to 511 levels deep, so each level may take only one frame of Python's recursion
    tree = sanitize_node(parse_fragment(f"{'<div>' * 500}{leaf}", "div", positions=False), _TITLED)
    assert _mutation_detail(tree, tree.inner_html, _TITLED) is None


def test_node_without_a_dump_line_stays_out_of_the_comparison() -> None:
    tree = parse_fragment("<b>x</b>", "div", positions=False)
    tree.append(ProcessingInstruction("target", "data"))
    assert _mutation_detail(tree, "<b>x</b>", Policy()) is None


def test_policy_repr_names_the_disallowed_mode() -> None:
    assert [_value_repr(mode) for mode in OnDisallowed] == [f"OnDisallowed.{mode.name}" for mode in OnDisallowed]


def test_url_the_whatwg_parser_rejects_is_safe_either_way() -> None:
    assert _whatwg_allows("http://[::1", Policy()) is None


def test_uri_encode_percent_encodes_the_wrapped_text() -> None:
    # encodeURIComponent escapes the slash and encodeURI keeps it; either way the space is escaped
    rng = random.Random(0)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed draw, not a secret
    assert _apply(rng, "uri_encode", "a b/") in {"a%20b%2F", "a%20b/"}


def test_style_element_with_dangerous_css_is_a_violation() -> None:
    policy = Policy(tags=frozenset({"style"}))
    assert "dangerous css in html:style" in _violations("<style>a{b:url(javascript:x)}</style>", policy)


@pytest.mark.parametrize(
    ("policy", "omit"),
    [
        pytest.param(_TABLE_CELLS, ["colgroup", "tbody", "tr"], id="every-wrapper-omitted"),
        pytest.param(Policy(tags=frozenset({"table", "tbody", "tr", "td"})), ["colgroup"], id="allowed-wrappers-kept"),
        pytest.param(
            Policy(tags=frozenset({"table", "tbody", "tr", "td", "colgroup"}), allow_html=False),
            ["colgroup", "tbody", "tr"],
            id="html-disallowed",
        ),
    ],
)
def test_parse5_request_names_the_omitted_wrappers(policy: Policy, omit: list[str]) -> None:
    assert _parse5_requests([("<table></table>", policy)]) == [{"markup": "<table></table>", "omit": omit}]


@pytest.mark.parametrize(
    ("dump", "verdict"),
    [
        # the runner's dump of the output with its omitted wrapper removed, as the mutation comparison reads it
        pytest.param('| <table>\n|   <td>\n|     "a"', "html5lib-only", id="omitted-wrapper-only"),
        # the same shape with the cell text changed: a divergence beside the omitted wrapper
        pytest.param('| <table>\n|   <td>\n|     "b"', "confirmed", id="divergence-beside-omitted-wrapper"),
        pytest.param("| <table>\n|   <td>", "confirmed", id="dropped-text"),
    ],
)
def test_parse5_verdict_compares_the_unwrapped_dump(dump: str, verdict: str) -> None:
    tree = sanitize_node(parse_fragment("<table><td>a</td></table>", "div", positions=False), _TABLE_CELLS)
    assert _parse5_verdict(tree, _TABLE_CELLS, dump) == verdict
