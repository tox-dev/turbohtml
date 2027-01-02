from __future__ import annotations

import gc
import os
import re
import string
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # runs the fixed interpreter on in-repository stylesheets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
from pathlib import Path
from threading import Barrier
from typing import TYPE_CHECKING, Final, NamedTuple, cast

import html5lib
import pytest
from bench import core
from bench.ci import benchmarks
from bench.operations import INPUTS

import turbohtml
from turbohtml import Comment, DocumentFragment, Element, Text, parse_fragment, parse_xml
from turbohtml.transform import Transform, strparam, transform

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from types import ModuleType

    from traced_bytes import PeakBytes, RetainedBytes
    from typing_extensions import TypedDict
    from work_steps import WorkSteps

    from turbohtml import Node


_COLLAPSE_PATTERN: Final[re.Pattern[str]] = re.compile(r">\s+<")


_CANON_PATTERN: Final[re.Pattern[str]] = re.compile(r"^<\?xml\s[^>]*\?>\s*")


def test_transform_value_of_reads_string_value() -> None:
    result = _run(
        "<r><name>World</name></r>", '<xsl:template match="/">Hi <xsl:value-of select="//name"/></xsl:template>'
    )
    assert result == "Hi World"


def _run(source: str, body: str, *, method: str = "text", prefix: str = "xsl", **params: str) -> str:
    # Parse a source document and body stylesheet and return the transform result.
    return Transform(_sheet(body, method=method, prefix=prefix))(turbohtml.parse_xml(source), **params)


def _sheet(body: str, *, method: str = "text", declare: str = "", prefix: str = "xsl") -> turbohtml.Document:
    # Wrap a template body in a stylesheet parsed as XML, with the given output method.
    #
    # The ``xml`` method suppresses the XML declaration so content comparisons stay clean; one test builds its own sheet
    # to check the declaration is emitted by default.
    if method == "xml":
        output = f'<{prefix}:output method="xml" omit-xml-declaration="yes"/>'
    elif method:
        output = f'<{prefix}:output method="{method}"/>'
    else:
        output = ""
    text = (
        f'<{prefix}:stylesheet version="1.0" xmlns:{prefix}="http://www.w3.org/1999/XSL/Transform" {declare}>'
        f"{output}{body}</{prefix}:stylesheet>"
    )
    return turbohtml.parse_xml(text)


def test_transform_value_of_text_nodes_reads_the_first() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="//text()"/></xsl:template>'
    assert _run("<r>a<i>b</i></r>", body) == "a"


def test_transform_long_name_test_resolves_once(work_steps: WorkSteps) -> None:
    source = parse_xml(f'<r xmlns:z="z">{"<a/>" * 2_000}</r>')

    def stylesheet(uri: str) -> Transform:
        return Transform(
            parse_xml(
                f'<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" '
                f'xmlns:p="{uri}"><xsl:template match="/"><xsl:value-of select="count(//*[p:x])"/>'
                "</xsl:template></xsl:stylesheet>"
            )
        )

    short = stylesheet("u")
    long = stylesheet("u" * 8_000)
    assert short(source).strip().endswith("0")
    assert long(source).strip().endswith("0")
    work_steps.assert_within(partial(long, source), partial(short, source), factor=5)


def test_transform_reuses_name_test_across_contexts() -> None:
    source = parse_xml(f'<r xmlns:z="z">{"<a/>" * 1_000}</r>')
    expression = "|".join(["self::p:x"] * 100)
    stylesheet = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:for-each select="//a">'
            f'<xsl:value-of select="count({expression})"/>'
            "</xsl:for-each></xsl:template>",
            declare=f'xmlns:p="{"u" * 16_000}"',
        )
    )
    started = time.process_time()
    assert stylesheet(source) == "0" * 1_000
    assert time.process_time() - started < 1


def test_transform_keeps_name_tests_of_alternating_expressions(work_steps: WorkSteps) -> None:
    source = parse_xml(f'<r xmlns:z="z">{"<a/>" * 2_000}</r>')

    def stylesheet(uri: str) -> Transform:
        first = "|".join(["self::p:x"] * 10)
        second = "|".join(["self::p:y"] * 10)
        return Transform(
            _sheet(
                '<xsl:template match="/"><xsl:for-each select="//a">'
                f'<xsl:value-of select="count({first})"/><xsl:value-of select="count({second})"/>'
                "</xsl:for-each></xsl:template>",
                declare=f'xmlns:p="{uri}"',
            )
        )

    short = stylesheet("u")
    long = stylesheet("u" * 2_000)
    assert long(source) == short(source) == "00" * 2_000
    work_steps.assert_within(partial(long, source), partial(short, source), factor=5)


def test_transform_keeps_name_tests_of_many_expressions() -> None:
    names = [f"{'n' * 64}{index}" for index in range(100)]
    body = "".join(f'<xsl:value-of select="count({name})"/>' for name in names)
    children = "".join(f"<{name}/>" for name in names[::2])
    source = parse_xml(f"<r>{children}</r>")
    assert Transform(_sheet(f'<xsl:template match="/r">{body}</xsl:template>'))(source) == "10" * 50


def test_transform_parameter_expressions_resolve_their_own_names() -> None:
    names = [letter * (70 + 9 * index) for index, letter in enumerate("abcdef")]
    params = "".join(f'<xsl:param name="p{index}"/>' for index in range(len(names)))
    joined = ", ',', ".join(f"$p{index}" for index in range(len(names)))
    body = f'{params}<xsl:template match="/"><xsl:value-of select="concat({joined})"/></xsl:template>'
    stylesheet = Transform(_sheet(body))
    children = "".join(f"<{name}/>" * (index + 1) for index, name in enumerate(names))
    source = parse_xml(f"<r>{children}</r>")
    supplied = {f"p{index}": f"count(/descendant::{name})" for index, name in enumerate(names)}
    assert stylesheet(source, **supplied) == "1,2,3,4,5,6"


def test_stylesheet_expressions_share_namespace_uri() -> None:
    tracing = pytest.importorskip("tracemalloc")
    uri = f"urn:{'n' * 6000}"

    def measure(prefix: str, declaration: str, source: str) -> tuple[int, str]:
        selects = "".join(f'<xsl:value-of select="//{prefix}item[position() = {index}]"/>' for index in range(1, 401))
        body = f'<xsl:template match="/">{selects}</xsl:template>'
        gc.collect()
        tracing.start()
        try:
            compiled = Transform(_sheet(body, declare=declaration))
            gc.collect()
            result = compiled(parse_xml(source))
            peak = tracing.get_traced_memory()[1]
        finally:
            tracing.stop()
        return peak, result

    plain_peak, plain = measure("", "", "<r><item>x</item></r>")
    prefixed_peak, prefixed = measure("p:", f'xmlns:p="{uri}"', f'<r xmlns:p="{uri}"><p:item>x</p:item></r>')
    assert plain == prefixed == "x"
    assert prefixed_peak < plain_peak * 2


def test_transform_pattern_with_a_prefixed_positional_predicate_agrees_with_the_plain_walk() -> None:
    source = '<r xmlns:q="urn:q"><q:b><a><q:b><a/></q:b></a></q:b><a/></r>'
    declare = 'xmlns:q="urn:q"'
    apply = '<xsl:template match="/"><xsl:apply-templates select="//a"/></xsl:template>'
    prefixed = f'{apply}<xsl:template match="a[ancestor::q:b[2]]">hit </xsl:template>'
    plain = f'{apply}<xsl:template match="a[ancestor::*[self::q:b][position() &gt; 0][2]]">hit </xsl:template>'
    assert Transform(_sheet(prefixed, declare=declare))(turbohtml.parse_xml(source)) == "hit hit "
    assert Transform(_sheet(plain, declare=declare))(turbohtml.parse_xml(source)) == "hit hit "


def test_transform_key_with_a_prefixed_predicate_indexes_the_nodes_it_matches() -> None:
    source = '<r xmlns:q="urn:q"><q:b><a i="1"><q:b><a i="2"/></q:b></a></q:b><a i="3"/></r>'
    body = (
        '<xsl:key name="k" match="a[ancestor::q:b]" use="@i"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', '1'))\"/>"
        "<xsl:value-of select=\"count(key('k', '3'))\"/></xsl:template>"
    )
    assert Transform(_sheet(body, declare='xmlns:q="urn:q"'))(turbohtml.parse_xml(source)) == "10"


def test_transform_apply_templates_default_children() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates/></xsl:template>'
        '<xsl:template match="item">[<xsl:value-of select="."/>]</xsl:template>'
    )
    assert _run("<list><item>a</item><item>b</item></list>", body) == "[a][b]"


def test_transform_apply_templates_select_expression() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//item"/></xsl:template>'
        '<xsl:template match="item"><xsl:value-of select="."/>|</xsl:template>'
    )
    assert _run("<list><g><item>a</item></g><item>b</item></list>", body) == "a|b|"


def test_transform_for_each_iterates_in_document_order() -> None:
    body = '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:value-of select="."/></xsl:for-each></xsl:template>'
    assert _run("<r><n>1</n><n>2</n><n>3</n></r>", body) == "123"


def test_transform_position_and_last_track_the_context_list() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        '<xsl:value-of select="position()"/>/<xsl:value-of select="last()"/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><n/><n/></r>", body) == "1/2,2/2,"


def test_transform_if_true_and_false() -> None:
    body = (
        '<xsl:template match="/"><xsl:if test="r/n &gt; 3">big</xsl:if>'
        '<xsl:if test="r/n &lt; 3">small</xsl:if></xsl:template>'
    )
    assert _run("<r><n>5</n></r>", body) == "big"


@pytest.mark.parametrize(
    ("value", "expected"),
    [pytest.param("5", "big", id="when"), pytest.param("1", "small", id="otherwise")],
)
def test_transform_choose_when_otherwise(value: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:choose><xsl:when test="r/n &gt; 3">big</xsl:when>'
        "<xsl:otherwise>small</xsl:otherwise></xsl:choose></xsl:template>"
    )
    assert _run(f"<r><n>{value}</n></r>", body) == expected


def test_transform_choose_without_otherwise_falls_through() -> None:
    body = '<xsl:template match="/">[<xsl:choose><xsl:when test="false()">x</xsl:when></xsl:choose>]</xsl:template>'
    assert _run("<r/>", body) == "[]"


def test_transform_test_of_a_path_grows_linearly(work_steps: WorkSteps) -> None:
    # Compares the steps for a stylesheet whose tests walk the following axes with the steps for the same stylesheet
    # with self:: tests, both run on one source of 16,000 i elements.
    template: Final[str] = (
        '<xsl:template match="/"><xsl:for-each select="r/i"><xsl:choose>'
        '<xsl:when test="{sibling}">.</xsl:when><xsl:otherwise>]</xsl:otherwise></xsl:choose>'
        '<xsl:if test="not({following})">!</xsl:if></xsl:for-each></xsl:template>'
    )
    source: Final[turbohtml.Document] = turbohtml.parse_xml(f"<r>{'<i/>' * 16_000}</r>")
    expensive: Final[Transform] = Transform(
        _sheet(template.format(sibling="following-sibling::i", following="following::i"))
    )
    reference: Final[Transform] = Transform(_sheet(template.format(sibling="self::i", following="self::i")))
    work_steps.assert_within(partial(expensive, source), partial(reference, source), factor=20)


def test_key_match_drops_positional_index_between_evaluations() -> None:
    # an HTML source's key match runs without extensions, so its positional test may read an index, which the source
    # caches shared across evaluations must not keep
    sheet = _sheet(
        """<xsl:key name="k" match="div[descendant::i[2]]" use="'all'"/>"""
        """<xsl:template match="/"><xsl:value-of select="count(key('k', 'all'))"/></xsl:template>"""
    )
    assert transform(sheet, turbohtml.parse("<div><i></i>" * 64)) == "63"


def test_transform_reuses_node_order_across_templates(work_steps: WorkSteps) -> None:
    row = '<tr class="x"/>'
    table = f"<table>{row * 10}</table>"
    deep = parse_xml(f"<r>{('<div>' * 4 + table) * 100}{'</div>' * 400}</r>")
    flat = parse_xml(f"<r>{'<br/>' * 400}{table * 100}</r>")
    stylesheet = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:for-each select="//tr">'
            '<xsl:value-of select="(//tr | //table/tr)[1]/@class"/></xsl:for-each></xsl:template>'
        )
    )
    assert stylesheet(deep) == stylesheet(flat) == "x" * 1000
    work_steps.assert_within(partial(stylesheet, deep), partial(stylesheet, flat), factor=3)


def test_transform_test_and_select_of_one_expression_keep_their_own_results() -> None:
    # both attributes compile to one cached program, and only the test may stop at the first node
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/i">'
        '<xsl:if test="following-sibling::i"><xsl:value-of select="count(following-sibling::i)"/>:'
        '<xsl:for-each select="following-sibling::i"><xsl:value-of select="."/></xsl:for-each>;</xsl:if>'
        "</xsl:for-each></xsl:template>"
    )
    assert _run("<r><i>a</i><i>b</i><i>c</i></r>", body) == "2:bc;1:c;"


def test_transform_test_with_a_regex_releases_its_pattern_cache() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/i">'
        "<xsl:if test=\"matches(., '^a+$')\">y</xsl:if><xsl:if test=\"matches(., '^b')\">n</xsl:if>"
        "</xsl:for-each></xsl:template>"
    )
    assert _run("<r><i>aaa</i><i>b</i></r>", body) == "yn"


def test_transform_call_template_with_params_and_recursion() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="rep">'
        '<xsl:with-param name="s" select="\'ab\'"/>'
        '<xsl:with-param name="c" select="3"/></xsl:call-template></xsl:template>'
        '<xsl:template name="rep"><xsl:param name="s"/><xsl:param name="c"/>'
        '<xsl:if test="$c &gt; 0"><xsl:value-of select="$s"/>'
        '<xsl:call-template name="rep"><xsl:with-param name="s" select="$s"/>'
        '<xsl:with-param name="c" select="$c - 1"/></xsl:call-template></xsl:if></xsl:template>'
    )
    assert _run("<r/>", body) == "ababab"


def test_transform_param_uses_declared_default_when_unpassed() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="t"/></xsl:template>'
        '<xsl:template name="t"><xsl:param name="x" select="\'default\'"/><xsl:value-of select="$x"/></xsl:template>'
    )
    assert _run("<r/>", body) == "default"


def test_transform_variable_select_and_reference() -> None:
    body = '<xsl:template match="/"><xsl:variable name="v" select="2 + 3"/><xsl:value-of select="$v"/></xsl:template>'
    assert _run("<r/>", body) == "5"


@pytest.mark.parametrize(
    "count", [pytest.param(1, id="small"), pytest.param(20, id="heap-view"), pytest.param(256, id="wide")]
)
def test_transform_variable_scope_restores_shadowed_bindings(count: int) -> None:
    declarations: Final[str] = "".join(f'<xsl:variable name="pad{index}" select="{index}"/>' for index in range(count))
    body: Final[str] = (
        '<xsl:variable name="v" select="\'global\'"/><xsl:template match="/">'
        f'{declarations}<xsl:value-of select="$pad0"/><xsl:value-of select="$pad{count - 1}"/>'
        '<xsl:for-each select="r/n"><xsl:variable name="v" select="\'local\'"/>'
        '<xsl:value-of select="$v"/></xsl:for-each><xsl:value-of select="$v"/></xsl:template>'
    )
    assert _run("<r><n/><n/></r>", body) == f"0{count - 1}locallocalglobal"


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        pytest.param("$v + position()", "78", id="variable-and-position"),
        pytest.param("concat($v, @id)", "6a6b", id="variable-in-function"),
        pytest.param("count(../n[@rank = $v])", "11", id="variable-in-predicate"),
        pytest.param("concat(position(), last(), @id)", "12a22b", id="context-only"),
        pytest.param("'$v'", "$v$v", id="literal-dollar"),
    ],
)
def test_transform_variable_scope_expression_context(expression: str, expected: str) -> None:
    body: Final[str] = (
        '<xsl:variable name="v" select="6"/><xsl:template match="/">'
        '<xsl:for-each select="r/n">'
        f'<xsl:value-of select="{expression}"/></xsl:for-each></xsl:template>'
    )
    assert _run('<r><n id="a" rank="6"/><n id="b" rank="7"/></r>', body) == expected


@pytest.mark.parametrize(
    ("argument", "expected"),
    [
        pytest.param("", "default!global", id="default"),
        pytest.param('<xsl:with-param name="a" select="\'passed\'"/>', "passed!global", id="override"),
    ],
)
def test_transform_parameter_scope_default_and_restoration(argument: str, expected: str) -> None:
    body: Final[str] = (
        '<xsl:variable name="a" select="\'global\'"/><xsl:template match="/">'
        f'<xsl:call-template name="t">{argument}</xsl:call-template><xsl:value-of select="$a"/></xsl:template>'
        '<xsl:template name="t"><xsl:param name="a" select="\'default\'"/>'
        '<xsl:param name="b" select="concat($a,\'!\')"/><xsl:value-of select="$b"/></xsl:template>'
    )
    assert _run("<r/>", body) == expected


def test_transform_copy_of_restores_shadowed_fragments() -> None:
    body: Final[str] = (
        '<xsl:variable name="v"><global/></xsl:variable><xsl:template match="/"><out>'
        '<xsl:for-each select="r/n"><xsl:variable name="v"><local/></xsl:variable>'
        '<xsl:variable name="other" select="1"/><xsl:copy-of select="$v"/></xsl:for-each>'
        '<xsl:copy-of select="$v"/></out></xsl:template>'
    )
    assert _collapse(_run("<r><n/><n/></r>", body, method="xml")) == "<out><local/><local/><global/></out>"


def _collapse(text: str) -> str:
    # Drop whitespace between tags so content compares without a serializer's layout.
    return _COLLAPSE_PATTERN.sub("><", text.strip())


def test_content_bound_variable_releases_fragments() -> None:
    tracing = pytest.importorskip("tracemalloc")
    source = parse_xml(f"<doc>{'<s>' * 500}{'x' * 8000}{'</s>' * 500}<p>target</p></doc>")

    def measure(binding: str) -> tuple[int, str]:
        body = (
            f'<xsl:template match="/"><xsl:for-each select="//*">{binding}'
            '<xsl:if test="contains($text, \'target\')"><xsl:value-of select="name()"/>;</xsl:if>'
            "</xsl:for-each></xsl:template>"
        )
        compiled = Transform(_sheet(body))
        gc.collect()
        tracing.start()
        try:
            result = compiled(source)
            peak = tracing.get_traced_memory()[1]
        finally:
            tracing.stop()
        return peak, result

    selected_peak, selected = measure('<xsl:variable name="text" select="normalize-space(.)"/>')
    content_peak, content = measure(
        '<xsl:variable name="text"><xsl:value-of select="normalize-space(.)"/></xsl:variable>'
    )
    assert selected == content == "doc;p;"
    assert content_peak < selected_peak * 3


def test_content_bound_variable_copies_fragment_in_loop() -> None:
    body = (
        '<xsl:template match="/"><out><xsl:for-each select="//i">'
        '<xsl:variable name="piece"><x><xsl:value-of select="."/></x></xsl:variable>'
        '<xsl:copy-of select="$piece"/></xsl:for-each></out></xsl:template>'
    )
    assert _collapse(_run("<r><i>1</i><i>2</i></r>", body, method="xml")) == "<out><x>1</x><x>2</x></out>"


def test_content_bound_variable_keeps_namespace_attributes_after_scope_drop() -> None:
    attributes = " ".join(f'a{index}="v"' for index in range(40))
    body = (
        '<xsl:template match="/"><out><xsl:for-each select="//i">'
        f'<xsl:variable name="v"><e {attributes}>'
        '<xsl:attribute name="p:x" namespace="urn:x">1</xsl:attribute>'
        '<xsl:attribute name="q:y" namespace="urn:x">2</xsl:attribute>'
        '<xsl:attribute name="r:z" namespace="urn:y">3</xsl:attribute>'
        '</e></xsl:variable><xsl:copy-of select="$v"/></xsl:for-each></out></xsl:template>'
    )
    elements = parse_xml(_run(f"<r>{'<i/>' * 50}</r>", body, method="xml")).select("e")
    assert len(elements) == 50
    for element in elements:
        element_attributes = dict(element.attrs.items())
        assert len([name for name in element_attributes if name.startswith("a")]) == 40
        assert any(name.endswith(":x") and value == "1" for name, value in element_attributes.items())
        assert any(name.endswith(":y") and value == "2" for name, value in element_attributes.items())
        assert any(name.endswith(":z") and value == "3" for name, value in element_attributes.items())


@pytest.mark.parametrize(
    ("passed", "expected"),
    [
        pytest.param("", "<out><x>default</x><x>default</x></out>", id="default"),
        pytest.param(
            '<xsl:with-param name="piece"><x><xsl:value-of select="."/></x></xsl:with-param>',
            "<out><x>1</x><x>2</x></out>",
            id="passed",
        ),
    ],
)
def test_content_bound_parameter_copies_fragment_in_loop(passed: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><out><xsl:for-each select="//i">'
        f'<xsl:call-template name="item">{passed}</xsl:call-template>'
        "</xsl:for-each></out></xsl:template>"
        '<xsl:template name="item"><xsl:param name="piece"><x>default</x></xsl:param>'
        '<xsl:copy-of select="$piece"/></xsl:template>'
    )
    assert _collapse(_run("<r><i>1</i><i>2</i></r>", body, method="xml")) == expected


def test_transform_variable_scope_recovers_after_error() -> None:
    declarations: Final[str] = "".join(f'<xsl:variable name="v{index}" select="{index}"/>' for index in range(20))
    transform: Final[Transform] = Transform(
        _sheet(
            '<xsl:param name="fail" select="\'no\'"/><xsl:template match="/">'
            f'{declarations}<xsl:if test="$fail=\'yes\'"><xsl:message terminate="yes">stop</xsl:message></xsl:if>'
            '<xsl:value-of select="$v19"/></xsl:template>'
        )
    )
    document: Final[turbohtml.Document] = turbohtml.parse_xml("<r/>")
    with pytest.raises(RuntimeError, match="stop"):
        transform(document, fail="'yes'")
    assert transform(document) == "19"


def test_transform_variable_result_tree_fragment_string_value() -> None:
    body = (
        '<xsl:template match="/"><xsl:variable name="v"><a>x</a>'
        '</xsl:variable><xsl:value-of select="$v"/></xsl:template>'
    )
    assert _run("<r/>", body) == "x"


def test_transform_empty_variable_is_empty_string() -> None:
    body = '<xsl:template match="/"><xsl:variable name="v"/>[<xsl:value-of select="$v"/>]</xsl:template>'
    assert _run("<r/>", body) == "[]"


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("plain", id="plain"),
        pytest.param("it's", id="apostrophe"),
        pytest.param('say "hi"', id="double-quote"),
        pytest.param("both ' and \"", id="both-quotes"),
        pytest.param("x' or '1'='1", id="query-shaped"),
        pytest.param("", id="empty"),
    ],
)
def test_strparam_passes_text_through_unchanged(value: str) -> None:
    body = '<xsl:param name="p"/><xsl:template match="/"><xsl:value-of select="$p"/></xsl:template>'
    assert _run("<r/>", body, p=strparam(value)) == value


def test_strparam_quotes_both_kinds_with_concat() -> None:
    assert strparam("a'b\"c") == "concat('a',\"'\",'b\"c')"


def test_strparam_rejects_non_str() -> None:
    with pytest.raises(TypeError, match="must be a str"):
        strparam(1)  # ty: ignore[invalid-argument-type]  # the call under test rejects a non-str


_PARAM_SHEET: Final[str] = '<xsl:param name="p"/><xsl:template match="/"><xsl:value-of select="$p"/></xsl:template>'


@pytest.mark.parametrize(
    ("value", "type_name"),
    [
        pytest.param(5, "int", id="int"),
        pytest.param(1.5, "float", id="float"),
        pytest.param(True, "bool", id="bool"),
        pytest.param(None, "NoneType", id="none"),
        pytest.param(b"1", "bytes", id="bytes"),
        pytest.param(["1"], "list", id="list"),
        pytest.param({"a": "1"}, "dict", id="dict"),
        pytest.param(parse_xml("<r/>").root, "Element", id="node"),
    ],
)
@pytest.mark.parametrize(
    ("call", "name"),
    [
        pytest.param(lambda sheet, source, value: Transform(sheet)(source, p=value), "p", id="Transform"),
        pytest.param(lambda sheet, source, value: Transform(sheet)(source, q=value), "q", id="Transform-undeclared"),
        pytest.param(lambda sheet, source, value: transform(sheet, source, p=value), "p", id="transform"),
        pytest.param(lambda sheet, source, value: transform(sheet, source, q=value), "q", id="transform-undeclared"),
    ],
)
def test_transform_parameter_of_another_type_raises(
    value: float | bytes | list[str] | dict[str, str] | Element | None,
    type_name: str,
    call: Callable[[turbohtml.Document, turbohtml.Document, str], str],
    name: str,
) -> None:
    message = rf"parameter '{name}' must be a str holding an XPath expression, not {type_name}"
    with pytest.raises(TypeError, match=message):
        call(_sheet(_PARAM_SHEET), parse_xml("<r/>"), cast("str", value))


class _Expression(str):  # ruff:ignore[subclass-builtin]  # a str subclass must pass as a str
    __slots__ = ()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(_Expression("1 + 1"), "2", id="str-subclass"),
        pytest.param(strparam("\ud800"), "\ud800", id="lone-surrogate-literal"),
        pytest.param("\ud800", "", id="lone-surrogate-name-test"),
    ],
)
def test_transform_parameter_str_forms_evaluate(value: str, expected: str) -> None:
    assert _run("<r/>", _PARAM_SHEET, p=value) == expected


def test_transform_top_level_param_default_and_override() -> None:
    body = (
        '<xsl:param name="who" select="\'anon\'"/><xsl:template match="/"><xsl:value-of select="$who"/></xsl:template>'
    )
    assert _run("<r/>", body) == "anon"
    assert _run("<r/>", body, who="'Alice'") == "Alice"


def test_transform_global_variable_visible_in_templates() -> None:
    body = '<xsl:variable name="g" select="\'G\'"/><xsl:template match="/"><xsl:value-of select="$g"/></xsl:template>'
    assert _run("<r/>", body) == "G"


def test_transform_deep_variable_scope_exceeds_inline_storage() -> None:
    declarations = "".join(f'<xsl:variable name="v{index}" select="{index}"/>' for index in range(20))
    body = f'<xsl:template match="/">{declarations}<xsl:value-of select="$v19 + $v0"/></xsl:template>'
    assert _run("<r/>", body) == "19"


def test_transform_xml_output_declares_by_default() -> None:
    sheet = _sheet(
        '<xsl:output method="xml"/><xsl:template match="/"><out><xsl:value-of select="//v"/></out></xsl:template>',
        method="",
    )
    assert transform(sheet, turbohtml.parse_xml("<r><v>hi</v></r>")) == '<?xml version="1.0"?>\n<out>hi</out>'


def test_transform_xml_output_can_omit_declaration() -> None:
    assert _run("<r/>", '<xsl:template match="/"><out/></xsl:template>', method="xml") == "<out/>"


def test_transform_html_output_leaves_void_elements_open() -> None:
    body = '<xsl:template match="/"><div><br/></div></xsl:template>'
    assert _run("<r/>", body, method="html") == "<div><br></div>"


def test_transform_literal_result_element_attribute_value_template() -> None:
    body = '<xsl:template match="/"><a href="/{//r/@id}">x</a></xsl:template>'
    assert _run('<r id="7"/>', body, method="xml") == '<a href="/7">x</a>'


def test_transform_attribute_value_template_escapes_braces() -> None:
    body = '<xsl:template match="/"><a title="{{literal}}">x</a></xsl:template>'
    assert _run("<r/>", body, method="xml").endswith('<a title="{literal}">x</a>')


def test_transform_xsl_element_and_attribute() -> None:
    body = (
        '<xsl:template match="/"><xsl:element name="wrap"><xsl:attribute name="k">v</xsl:attribute>'
        "body</xsl:element></xsl:template>"
    )
    assert _run("<r/>", body, method="xml").endswith('<wrap k="v">body</wrap>')


def test_transform_xsl_element_name_is_a_value_template() -> None:
    body = '<xsl:template match="/"><xsl:element name="{//tag}">x</xsl:element></xsl:template>'
    assert _run("<r><tag>box</tag></r>", body, method="xml").endswith("<box>x</box>")


def test_transform_xsl_text_emits_verbatim() -> None:
    body = '<xsl:template match="/"><xsl:text>  spaced  </xsl:text></xsl:template>'
    assert _run("<r/>", body) == "  spaced  "


def test_transform_whitespace_only_literal_text_is_stripped() -> None:
    body = '<xsl:template match="/">\n   <xsl:value-of select="//v"/>\n</xsl:template>'
    assert _run("<r><v>x</v></r>", body) == "x"


@pytest.mark.parametrize(
    "select",
    [pytest.param("a/b", id="element"), pytest.param("a/b/text()", id="text")],
)
def test_transform_copy_of_deep_copies(select: str) -> None:
    body = f'<xsl:template match="/"><out><xsl:copy-of select="{select}"/></out></xsl:template>'
    result = _collapse(_run('<a><b id="1">t</b></a>', body, method="xml"))
    assert "t" in result


def test_transform_copy_of_string_value() -> None:
    body = '<xsl:template match="/"><xsl:copy-of select="1 + 2"/></xsl:template>'
    assert _run("<r/>", body) == "3"


def test_transform_copy_of_result_tree_fragment_copies_nodes() -> None:
    body = (
        '<xsl:variable name="frag"><b>bold</b></xsl:variable>'
        '<xsl:template match="/"><out><xsl:copy-of select="$frag"/></out></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == "<out><b>bold</b></out>"


def test_transform_identity_copy() -> None:
    body = (
        '<xsl:template match="@*|node()"><xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy></xsl:template>'
    )
    sheet = _sheet(f'<xsl:output method="xml" omit-xml-declaration="yes"/>{body}', method="")
    source = '<a x="1"><b>t</b><!--c--></a>'
    assert transform(sheet, turbohtml.parse_xml(source)) == source


def test_transform_identity_copy_of_many_attributes() -> None:
    body = (
        '<xsl:template match="@*|node()"><xsl:copy><xsl:apply-templates select="@*"/>'
        '<xsl:if test="self::a"><xsl:attribute name="n7">last</xsl:attribute></xsl:if>'
        '<xsl:apply-templates select="node()"/></xsl:copy></xsl:template>'
    )
    sheet = _sheet(f'<xsl:output method="xml" omit-xml-declaration="yes"/>{body}', method="")
    attrs = [f'n{index}="{index}"' for index in range(70)]
    source = f"<a {' '.join(attrs)}><b {' '.join(attrs[:3])}/></a>"
    attrs[7] = 'n7="last"'  # the later xsl:attribute replaces the copied one where it stands
    assert transform(sheet, turbohtml.parse_xml(source)) == f"<a {' '.join(attrs)}><b {' '.join(attrs[:3])}/></a>"


def test_transform_identity_copy_stays_linear_in_attributes(work_steps: WorkSteps) -> None:
    body = (
        '<xsl:template match="@*|node()"><xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy></xsl:template>'
    )
    sheet = _sheet(f'<xsl:output method="xml" omit-xml-declaration="yes"/>{body}', method="")
    work_steps.assert_linear(
        lambda count: partial(
            transform, sheet, turbohtml.parse_xml("<r {}/>".format(" ".join(f"n{index}=''" for index in range(count))))
        ),
        (1000, 4000),
    )


def test_transform_copy_of_comment_and_pi() -> None:
    body = (
        '<xsl:template match="/"><out>'
        '<xsl:copy-of select="//comment()|//processing-instruction()"/></out></xsl:template>'
    )
    result = _run("<r><!--note--><?pi data?></r>", body, method="xml")
    assert "<!--note-->" in result
    assert "<?pi data?>" in result


def test_transform_xsl_copy_of_root_context() -> None:
    body = (
        '<xsl:template match="/"><xsl:copy><xsl:apply-templates/></xsl:copy>'
        '</xsl:template><xsl:template match="v"><xsl:value-of select="."/></xsl:template>'
    )
    sheet = _sheet(f'<xsl:output method="xml" omit-xml-declaration="yes"/>{body}', method="")
    assert transform(sheet, turbohtml.parse_xml("<r><v>x</v></r>")) == "x"


def test_transform_comment_and_processing_instruction_instructions() -> None:
    body = (
        '<xsl:template match="/"><out><xsl:comment>hi</xsl:comment>'
        '<xsl:processing-instruction name="go">data</xsl:processing-instruction></out></xsl:template>'
    )
    result = _run("<r/>", body, method="xml")
    assert "<!--hi-->" in result
    assert "<?go data?>" in result


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param("a--&gt;b", "<!--a- ->b-->", id="close"),
        pytest.param("a-", "<!--a- -->", id="trailing-dash"),
        pytest.param("a---b", "<!--a- - -b-->", id="dash-run"),
    ],
)
@pytest.mark.parametrize("method", [pytest.param("html", id="html"), pytest.param("xml", id="xml")])
def test_transform_comment_data_cannot_close_the_comment(method: str, data: str, expected: str) -> None:
    # XSLT 1.0 7.4 recovery: a space after every `-` that another `-` follows or that ends the text
    body = '<xsl:template match="/"><r><xsl:comment><xsl:value-of select="/c"/></xsl:comment></r></xsl:template>'
    assert _run(f"<c>{data}</c>", body, method=method) == f"<r>{expected}</r>"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param("a?&gt;b", "<?t a? >b?>", id="close"),
        pytest.param("a?&gt;b?&gt;c", "<?t a? >b? >c?>", id="each-close"),
    ],
)
def test_transform_pi_data_cannot_close_the_instruction(data: str, expected: str) -> None:
    # XSLT 1.0 7.3 recovery: a space after every `?` that `>` follows
    body = (
        '<xsl:template match="/"><r><xsl:processing-instruction name="t"><xsl:value-of select="/c"/>'
        "</xsl:processing-instruction></r></xsl:template>"
    )
    assert _run(f"<c>{data}</c>", body, method="xml") == f"<r>{expected}</r>"


@pytest.mark.parametrize(
    ("instruction", "source"),
    [
        pytest.param(
            '<xsl:processing-instruction name="t"><xsl:value-of select="/c"/></xsl:processing-instruction>',
            "<c>a&gt;b</c>",
            id="created",
        ),
        pytest.param('<xsl:copy-of select="/c/processing-instruction()"/>', "<c><?t a>b?></c>", id="copied"),
    ],
)
def test_transform_html_method_rejects_pi_holding_greater_than(instruction: str, source: str) -> None:
    # the html output method ends a processing instruction at its first `>`, with no escape for one inside
    body = f'<xsl:template match="/"><r>{instruction}</r></xsl:template>'
    message = (
        "xslt: processing instruction 't' holds '>', which ends a processing instruction under the html output method; "
        "remove the '>' or use the xml output method"
    )
    with pytest.raises(ValueError, match=re.escape(message)):
        _run(source, body, method="html")


@pytest.mark.parametrize(
    ("instruction", "source", "expected"),
    [
        pytest.param(
            '<xsl:comment><xsl:value-of select="/c"/></xsl:comment>', "<c>&gt;b</c>", "<!-- >b-->", id="created-gt"
        ),
        pytest.param(
            '<xsl:comment><xsl:value-of select="/c"/></xsl:comment>',
            "<c>-&gt;b</c>",
            "<!-- ->b-->",
            id="created-dash-gt",
        ),
        pytest.param('<xsl:copy-of select="/c/comment()"/>', "<c><!-->b--></c>", "<!-- >b-->", id="copied-gt"),
    ],
)
def test_transform_html_method_keeps_comment_start_inside(instruction: str, source: str, expected: str) -> None:
    # HTML ends a comment whose text starts with `>` or `->` at that `>`, as an empty comment
    body = f'<xsl:template match="/"><r>{instruction}</r></xsl:template>'
    assert _run(source, body, method="html") == f"<r>{expected}</r>"


@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        pytest.param("<xsl:comment/>", "<!---->", id="empty-comment"),
        pytest.param('<xsl:processing-instruction name="t">a?b</xsl:processing-instruction>', "<?t a?b>", id="pi"),
    ],
)
def test_transform_html_method_writes_safe_leaf_data_unchanged(instruction: str, expected: str) -> None:
    body = f'<xsl:template match="/"><r>{instruction}</r></xsl:template>'
    assert _run("<c/>", body, method="html") == f"<r>{expected}</r>"


def test_transform_sort_text_ascending() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort select="." order="ascending"/>'
        '<xsl:value-of select="."/></xsl:for-each></xsl:template>'
    )
    assert _run("<r><n>b</n><n>A</n><n>a</n><n>B</n></r>", body) == "ABab"


def test_transform_sort_number_descending() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        '<xsl:sort select="@age" data-type="number" order="descending"/>'
        '<xsl:value-of select="@age"/></xsl:for-each></xsl:template>'
    )
    assert _run('<r><n age="30"/><n age="25"/><n age="40"/></r>', body) == "403025"


@pytest.mark.parametrize(
    ("select", "keys", "ascending", "descending"),
    [
        pytest.param("number(@key)", ("2", "-1", "0"), "bca", "acb", id="integer"),
        pytest.param("number(@key)", ("2.5", "1.25", "1.5"), "bca", "acb", id="fraction"),
        pytest.param("number(@key)", ("-0", "0", "1"), "abc", "cab", id="signed-zero-ties"),
        pytest.param(
            "number(@key)",
            ("9007199254740992", "9007199254740991", "-9007199254740991"),
            "cba",
            "abc",
            id="integer-boundary",
        ),
        pytest.param("number(@key)", ("1", "bad", "bad"), "bca", "abc", id="nan-stability"),
        pytest.param("number(@key) div 0", ("1", "-1", "0"), "abc", "abc", id="infinity-string-coercion"),
        pytest.param("1 div number(@key)", ("0", "2", "4"), "acb", "bca", id="positive-infinity-reads-as-nan"),
        pytest.param(
            "number(@key) div 3", ("1", "1.0000000000000002", "0.9999999999999999"), "acb", "bac", id="adjacent-doubles"
        ),
        pytest.param("@key = 'true'", ("true", "false", "true"), "abc", "abc", id="boolean-string-coercion"),
        pytest.param("string(@key)", ("2", "-1", "0"), "bca", "acb", id="string-key"),
        pytest.param("string(@key)", ("", "bad", "1"), "abc", "cab", id="string-nan-stability"),
    ],
)
def test_transform_sort_numeric_expression_coercion(
    select: str, keys: tuple[str, str, str], ascending: str, descending: str
) -> None:
    source: Final[str] = (
        f"""<r>{"".join(f'<n id="{name}" key="{key}"/>' for name, key in zip("abc", keys, strict=True))}</r>"""
    )
    template: Final[str] = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        f'<xsl:sort select="{select}" data-type="number" order="{{order}}"/>'
        '<xsl:value-of select="@id"/></xsl:for-each></xsl:template>'
    )
    assert (
        _run(source, template.format(order="ascending")),
        _run(source, template.format(order="descending")),
    ) == (ascending, descending)


@pytest.mark.parametrize(
    "select",
    [
        pytest.param("@key", id="node"),
        pytest.param("number(@key)", id="number"),
        pytest.param("string(@key)", id="string"),
    ],
)
@pytest.mark.parametrize(
    "extra_sort",
    [pytest.param("", id="one-key"), pytest.param('<xsl:sort select="@id"/>', id="two-keys")],
)
@pytest.mark.parametrize(
    ("order", "expected"),
    [pytest.param("ascending", "acdfbe", id="ascending"), pytest.param("descending", "bedfac", id="descending")],
)
def test_transform_sort_numeric_nan_order(select: str, order: str, expected: str, *, extra_sort: str) -> None:
    source: Final[str] = (
        '<r><n id="a" key="bad"/><n id="b" key="2"/><n id="c" key="bad"/>'
        '<n id="d" key="1"/><n id="e" key="2"/><n id="f" key="1"/></r>'
    )
    body: Final[str] = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        f'<xsl:sort select="{select}" data-type="number" order="{order}"/>{extra_sort}'
        '<xsl:value-of select="@id"/></xsl:for-each></xsl:template>'
    )
    assert _run(source, body) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            '<r><n id="a" key="z"/><n id="b"/><n id="c" key="a"/><n id="d" key=""/></r>',
            "bdca",
            id="missing-and-empty",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><n id="a" p:key="z"/><n id="b" key="a"/></r>',
            "ab",
            id="unprefixed-namespace",
        ),
        pytest.param(
            '<r><n id="a" key="z"/><n id="b" key="a"/></r>',
            "ba",
            id="present",
        ),
    ],
)
def test_transform_sort_static_attribute(source: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        '<xsl:sort select="@key"/><xsl:value-of select="@id"/>'
        "</xsl:for-each></xsl:template>"
    )
    assert _run(source, body) == expected


def test_transform_sort_static_attribute_tracks_mutation() -> None:
    document = parse_xml('<r><n id="a" key="b"/><n id="b" key="a"/></r>')
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        '<xsl:sort select="@key"/><xsl:value-of select="@id"/>'
        "</xsl:for-each></xsl:template>"
    )
    convert = Transform(_sheet(body))
    assert convert(document) == "ba"
    document.select("n")[0].attrs["key"] = "0"
    assert convert(document) == "ab"
    document.select("n")[1].attrs["key"] = None
    assert convert(document) == "ba"


def test_transform_keeps_an_inherited_valueless_default_namespace() -> None:
    # the stylesheet's valueless xmlns has a NULL value, which memcmp may not receive even for length 0
    style: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="/"><a><b/></a></xsl:template></xsl:stylesheet>'
    )
    style.select("a")[0].attrs["xmlns"] = None
    assert Transform(style)(parse_xml("<r/>")) == '<?xml version="1.0"?>\n<a xmlns=""><b/></a>'


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<a xmlns:p="urn:one"><b xmlns:p="urn:two"><c/></b><d/></a>',
            '<a xmlns:p="urn:one"><b xmlns:p="urn:two"><c/></b><d/></a>',
            id="redeclared-prefix",
        ),
        pytest.param(
            '<a xmlns="urn:one"><b xmlns=""><c/></b><d/></a>',
            '<a xmlns="urn:one"><b xmlns=""><c/></b><d/></a>',
            id="undeclared-default",
        ),
        pytest.param(
            '<a xmlns="urn:one" xmlns:p="urn:one"><p:b><c xmlns:p="urn:one"/></p:b></a>',
            '<a xmlns="urn:one" xmlns:p="urn:one"><p:b><c/></p:b></a>',
            id="inherited-binding",
        ),
    ],
)
def test_transform_literal_namespace_declarations_follow_output_scope(body: str, expected: str) -> None:
    assert _run("<r/>", f'<xsl:template match="/">{body}</xsl:template>', method="xml") == expected


@pytest.mark.parametrize(
    "fillers", [pytest.param(0, id="few"), pytest.param(31, id="at-index-threshold"), pytest.param(40, id="indexed")]
)
@pytest.mark.parametrize(
    ("declare", "copied", "content", "expected"),
    [
        pytest.param(
            'xmlns:p="urn:mine"',
            'xmlns:p="urn:theirs"',
            "<entry/>",
            '<doc xmlns:p="urn:mine"><set xmlns:p="urn:theirs"{attributes}><entry xmlns:p="urn:mine"/></set></doc>',
            id="prefix-shadowed",
        ),
        pytest.param(
            'xmlns:p="urn:mine"',
            'xmlns:p="urn:mine"',
            "<entry/>",
            '<doc xmlns:p="urn:mine"><set{attributes}><entry/></set></doc>',
            id="prefix-repeated",
        ),
        pytest.param(
            'xmlns:p="urn:mine"',
            'xmlns:p="urn:mine"',
            '<entry xmlns:q="urn:fresh"/>',
            '<doc xmlns:p="urn:mine"><set{attributes}><entry xmlns:q="urn:fresh"/></set></doc>',
            id="prefix-never-declared",
        ),
    ],
)
def test_transform_literal_child_redeclares_namespace_shadowed_by_copied_namespace(
    declare: str, copied: str, content: str, expected: str, fillers: int
) -> None:
    attributes: Final[str] = "".join(f' f{index}="{index}"' for index in range(fillers))
    body: Final[str] = (
        '<xsl:template match="/"><doc><xsl:for-each select="*"><set><xsl:copy-of select="@*|namespace::*"/>'
        f"{content}</set></xsl:for-each></doc></xsl:template>"
    )
    source: Final[turbohtml.Document] = parse_xml(f"<bag{attributes} {copied}/>")
    result: Final[str] = Transform(_sheet(body, method="xml", declare=declare))(source)
    assert result == expected.format(attributes=attributes)


@pytest.mark.parametrize(
    ("attribute", "parser"),
    [
        pytest.param('k{index}="{index}"', parse_xml, id="copied-attributes"),
        # an HTML element keeps xmlns:n as an ordinary attribute, which the copy carries over as a declaration
        pytest.param('xmlns:n{index}="urn:n{index}"', turbohtml.parse, id="copied-declarations"),
    ],
)
def test_transform_literal_children_under_many_copied_attributes_scale_linearly(
    attribute: str, parser: Callable[[str], turbohtml.Document], work_steps: WorkSteps
) -> None:
    body: Final[str] = (
        '<xsl:template match="/"><doc><xsl:apply-templates/></doc></xsl:template>'
        '<xsl:template match="bag"><set><xsl:copy-of select="@*"/><xsl:apply-templates/></set></xsl:template>'
        '<xsl:template match="leaf"><entry/></xsl:template>'
    )
    stylesheet: Final[Transform] = Transform(_sheet(body, method="xml", declare='xmlns="urn:out" xmlns:o="urn:other"'))

    def build(size: int) -> Callable[[], object]:
        attributes = " ".join(attribute.format(index=index) for index in range(size))
        return partial(stylesheet, parser(f"<bag {attributes}>{'<leaf></leaf>' * size}</bag>"))

    work_steps.assert_linear(build, (150, 600))


@pytest.mark.parametrize(
    "fillers", [pytest.param(0, id="few"), pytest.param(31, id="at-index-threshold"), pytest.param(40, id="indexed")]
)
@pytest.mark.parametrize(
    ("copied", "content", "expected"),
    [
        pytest.param(
            'xmlns:a="urn:x"',
            '<xsl:attribute name="k" namespace="urn:x">1</xsl:attribute>',
            '<set {copied}{padding} a:k="1"/>',
            id="reuses-copied-prefix",
        ),
        pytest.param(
            'xmlns:a="urn:x" xmlns:b="urn:x"',
            '<xsl:attribute name="k" namespace="urn:x">1</xsl:attribute>',
            '<set {copied}{padding} a:k="1"/>',
            id="first-of-two-prefixes",
        ),
        pytest.param(
            'xmlns:a="urn:y"',
            '<xsl:attribute name="k" namespace="urn:x">1</xsl:attribute>'
            '<xsl:attribute name="m" namespace="urn:x">2</xsl:attribute>',
            '<set {copied}{padding} xmlns:ns_1="urn:x" ns_1:k="1" ns_1:m="2"/>',
            id="mints-prefix-once",
        ),
    ],
)
def test_transform_namespaced_attribute_reuses_prefix_bound_on_parent(
    copied: str, content: str, expected: str, fillers: int
) -> None:
    padding: Final[str] = "".join(f' f{index}="{index}"' for index in range(fillers))
    body: Final[str] = (
        '<xsl:template match="/"><xsl:for-each select="r/bag">'
        f'<set><xsl:copy-of select="@*|namespace::*"/>{content}</set></xsl:for-each></xsl:template>'
    )
    source: Final[turbohtml.Document] = parse_xml(f'<r><bag{padding} {copied}/><over xmlns:a="urn:y"/></r>')
    result: Final[str] = Transform(_sheet(body, method="xml"))(source)
    assert result == expected.format(copied=copied, padding=padding)


@pytest.mark.parametrize(
    "fillers", [pytest.param(0, id="few"), pytest.param(31, id="at-index-threshold"), pytest.param(40, id="indexed")]
)
@pytest.mark.parametrize(
    "declared",
    [
        pytest.param("urn:x", id="same-uri"),
        pytest.param("urn:z", id="other-uri"),
    ],
)
def test_transform_namespace_node_after_attributes_raises(fillers: int, declared: str) -> None:
    # XSLT 1.0 erratum E25: a namespace node added after attributes is an error, signaled as a late attribute is
    padding: Final[str] = "".join(f' f{index}="{index}"' for index in range(fillers))
    body: Final[str] = (
        '<xsl:template match="/"><xsl:for-each select="r/bag"><set><xsl:copy-of select="@*|namespace::*"/>'
        '<xsl:attribute name="k" namespace="urn:x">1</xsl:attribute><xsl:copy-of select="../one/namespace::a"/>'
        "</set></xsl:for-each></xsl:template>"
    )
    source: Final[turbohtml.Document] = parse_xml(f'<r><bag{padding} xmlns:a="urn:x"/><one xmlns:a="{declared}"/></r>')
    with pytest.raises(ValueError, match="'a' must be added before any attribute nodes are added to an element"):
        Transform(_sheet(body, method="xml"))(source)


@pytest.mark.parametrize(
    "fillers", [pytest.param(0, id="few"), pytest.param(31, id="at-index-threshold"), pytest.param(40, id="indexed")]
)
@pytest.mark.parametrize(
    ("declare", "source", "content", "expected"),
    [
        pytest.param(
            'xmlns="urn:mine"',
            '<bag{padding} xmlns="urn:theirs">',
            '<doc><xsl:for-each select="//bag"><set><xsl:copy-of select="@*"/><entry/></set></xsl:for-each></doc>',
            '<doc xmlns="urn:mine"><set{padding}><entry/></set></doc>',
            id="copied-default-leaves-literal-namespace",
        ),
        pytest.param(
            "",
            '<bag{padding} xmlns:a="urn:x"></bag><one xmlns:a="urn:z"></one>',
            '<xsl:for-each select="//bag"><set><xsl:copy-of select="@*"/>'
            '<xsl:attribute name="k" namespace="urn:x">1</xsl:attribute><xsl:copy-of select="../one/@*"/>'
            '<xsl:attribute name="m" namespace="urn:x">2</xsl:attribute></set></xsl:for-each>',
            '<set{padding} xmlns:ns_1="urn:x" ns_1:k="1" ns_1:m="2"/>',
            id="copied-prefixed-declaration-binds-nothing",
        ),
    ],
)
def test_transform_copies_declaring_attributes_of_an_html_element(
    declare: str, source: str, content: str, expected: str, fillers: int
) -> None:
    # an HTML element keeps xmlns and xmlns:a as ordinary attributes: copied, neither declares anything, and XML
    # output, which could write them only as declarations, leaves them out
    padding: Final[str] = "".join(f' f{index}="{index}"' for index in range(fillers))
    stylesheet: Final[Transform] = Transform(
        _sheet(f'<xsl:template match="/">{content}</xsl:template>', method="xml", declare=declare)
    )
    assert stylesheet(turbohtml.parse(source.format(padding=padding))) == expected.format(padding=padding)


@pytest.mark.parametrize("fillers", [pytest.param(0, id="few"), pytest.param(40, id="indexed")])
def test_transform_element_in_default_namespace_of_parent_adds_no_declaration(fillers: int) -> None:
    padding: Final[str] = "".join(f' f{index}="{index}"' for index in range(fillers))
    body: Final[str] = (
        f'<xsl:template match="/"><f{padding}><xsl:element name="g" namespace="urn:q"/></f></xsl:template>'
    )
    result: Final[str] = Transform(_sheet(body, method="xml", declare='xmlns="urn:q"'))(turbohtml.parse_xml("<r/>"))
    assert result == f'<f xmlns="urn:q"{padding}><g/></f>'


def test_transform_copied_attribute_namespaces_under_a_large_parent_scale_linearly(work_steps: WorkSteps) -> None:
    sheet: Final[Transform] = Transform(
        _sheet(
            '<xsl:template match="/"><x><xsl:copy-of select="//a/@*"/><e><xsl:copy-of select="//a/@*"/></e></x>'
            "</xsl:template>",
            method="xml",
        )
    )

    def build(size: int) -> Callable[[], object]:
        declarations = "".join(f' xmlns:p{index}="urn:{index}"' for index in range(size))
        attributes = "".join(f' p{index}:a="1"' for index in range(size))
        return partial(sheet, parse_xml(f"<r{declarations}><a{attributes}/></r>"))

    work_steps.assert_linear(build, (400, 1600))


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        pytest.param("xml", '<e k="1"/>', id="xml"),
        pytest.param("html", '<e xlink:href="x" xyz:b="2" k="1"></e>', id="html"),
    ],
)
def test_transform_copies_prefixed_html_attribute_as_parsed(method: str, expected: str) -> None:
    # on an HTML element, adjust foreign attributes leaves xlink:href in no namespace, as xyz:b: XML output has no
    # spelling for a name in no namespace that holds a colon, and the html method writes it as it was
    body: Final[str] = '<xsl:template match="/"><e><xsl:copy-of select="//a/@*"/></e></xsl:template>'
    page: Final[turbohtml.Document] = turbohtml.parse('<a xlink:href="x" xyz:b="2" k="1">')
    assert Transform(_sheet(body, method=method))(page) == expected


@pytest.mark.parametrize("fillers", [pytest.param(0, id="few"), pytest.param(40, id="indexed")])
def test_transform_generated_prefix_skips_copied_declaration_of_that_name(fillers: int) -> None:
    padding: Final[str] = "".join(f' f{index}="{index}"' for index in range(fillers))
    body: Final[str] = (
        f'<xsl:template match="/"><e{padding}><xsl:copy-of select="//a/@*"/>'
        '<xsl:attribute name="k" namespace="urn:x">1</xsl:attribute>'
        '<xsl:attribute name="m" namespace="urn:y">2</xsl:attribute></e></xsl:template>'
    )
    result: Final[str] = _run('<r><a xmlns:ns_1="urn:y" ns_1:z="1"/></r>', body, method="xml")
    assert result == f'<e{padding} xmlns:ns_1="urn:y" ns_1:z="1" xmlns:ns_2="urn:x" ns_2:k="1" ns_1:m="2"/>'


@pytest.mark.parametrize(
    "fillers", [pytest.param(0, id="few"), pytest.param(31, id="at-index-threshold"), pytest.param(40, id="indexed")]
)
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            "<xsl:copy-of select=\"//a/@*[name() = 'p:x']\"/><xsl:copy-of select=\"//b/@*[name() = 'q:x']\"/>",
            '<e{padding} xmlns:p="urn:1" p:x="2"/>',
            id="copy-of-under-another-prefix",
        ),
        pytest.param(
            "<xsl:for-each select=\"//a/@*[name() = 'p:x'] | //b/@*[name() = 'q:x']\"><xsl:copy/></xsl:for-each>",
            '<e{padding} xmlns:p="urn:1" p:x="2"/>',
            id="copy-under-another-prefix",
        ),
        pytest.param(
            '<xsl:attribute name="x" namespace="urn:1">3</xsl:attribute>'
            "<xsl:copy-of select=\"//b/@*[name() = 'q:x']\"/>",
            '<e{padding} xmlns:ns_1="urn:1" ns_1:x="2"/>',
            id="copy-of-after-attribute",
        ),
        pytest.param(
            "<xsl:copy-of select=\"//a/@*[name() = 'p:x']\"/>"
            '<xsl:attribute name="x" namespace="urn:1">3</xsl:attribute>',
            '<e{padding} xmlns:p="urn:1" p:x="3"/>',
            id="attribute-after-copy-of",
        ),
        pytest.param(
            "<xsl:copy-of select=\"//a/@*[name() = 'p:x']\"/><xsl:copy-of select=\"//c/@*[name() = 'q:x']\"/>",
            '<e{padding} xmlns:p="urn:1" p:x="1" xmlns:q="urn:2" q:x="3"/>',
            id="same-local-name-other-namespace",
        ),
        pytest.param(
            '<xsl:copy-of select="//c/@xml:lang"/><xsl:attribute name="lang" namespace="urn:1">4</xsl:attribute>',
            '<e{padding} xml:lang="en" xmlns:ns_1="urn:1" ns_1:lang="4"/>',
            id="same-local-name-as-xml-attribute",
        ),
    ],
)
def test_transform_attribute_replaces_one_of_the_same_expanded_name(body: str, expected: str, fillers: int) -> None:
    padding: Final[str] = "".join(f' f{index}="{index}"' for index in range(fillers))
    source: Final[str] = (
        '<r><a xmlns:p="urn:1" p:x="1"/><b xmlns:q="urn:1" q:x="2"/><c xmlns:q="urn:2" q:x="3" xml:lang="en"/></r>'
    )
    result: Final[str] = _run(source, f'<xsl:template match="/"><e{padding}>{body}</e></xsl:template>', method="xml")
    assert result == expected.format(padding=padding)


def test_transform_replacing_attributes_of_a_large_element_stays_linear(work_steps: WorkSteps) -> None:
    sheet: Final[Transform] = Transform(
        _sheet(
            '<xsl:template match="/"><e><xsl:copy-of select="//a/@*"/><xsl:copy-of select="//b/@*"/></e>'
            "</xsl:template>",
            method="xml",
        )
    )

    def build(size: int) -> Callable[[], object]:
        first = "".join(f' p:x{index}="1"' for index in range(size))
        second = "".join(f' q:x{index}="2"' for index in range(size))
        return partial(sheet, parse_xml(f'<r xmlns:p="urn:1" xmlns:q="urn:1"><a{first}/><b{second}/></r>'))

    work_steps.assert_linear(build, (400, 1600))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<e xmlns:s="urn:1" s:x="0"><xsl:copy-of select="//b/@*[name() = \'q:x\']"/></e>',
            '<e xmlns:s="urn:1" s:x="2"/>',
            id="literal-attribute",
        ),
        pytest.param(
            '<o xmlns:s="urn:1"><e s:x="0"><xsl:copy-of select="//b/@*[name() = \'q:x\']"/></e></o>',
            '<o xmlns:s="urn:1"><e s:x="2"/></o>',
            id="literal-attribute-bound-on-ancestor",
        ),
        pytest.param(
            '<o xmlns:p="urn:1"><e><xsl:copy-of select="//a/@*[name() = \'p:x\']"/>'
            '<xsl:attribute name="x" namespace="urn:1">3</xsl:attribute></e></o>',
            '<o xmlns:p="urn:1"><e p:x="3"/></o>',
            id="attribute-bound-on-ancestor",
        ),
        pytest.param(
            '<xsl:for-each select="//a"><xsl:copy><xsl:copy-of select="@*"/>'
            "<xsl:copy-of select=\"//b/@*[name() = 'q:x']\"/></xsl:copy></xsl:for-each>",
            '<a xmlns:p="urn:1" p:x="2"/>',
            id="copied-element",
        ),
    ],
)
def test_transform_attribute_replaces_one_of_the_same_expanded_name_in_scope(body: str, expected: str) -> None:
    source: Final[str] = '<r><a xmlns:p="urn:1" p:x="1"/><b xmlns:q="urn:1" q:x="2"/></r>'
    assert _run(source, f'<xsl:template match="/">{body}</xsl:template>', method="xml") == expected


@pytest.mark.parametrize(
    ("source", "body", "expected"),
    [
        pytest.param(
            '<r><a xmlns:q="urn:b" q:s="1"/></r>',
            '<ns_1:o xmlns:ns_1="urn:c"><ns_1:e xmlns:q="urn:x">'
            "<xsl:copy-of select=\"//a/@*[name() = 'q:s']\"/></ns_1:e></ns_1:o>",
            '<ns_1:o xmlns:ns_1="urn:c"><ns_1:e xmlns:q="urn:x" xmlns:ns_2="urn:b" ns_2:s="1"/></ns_1:o>',
            id="copied-attribute-keeps-element-name",
        ),
        pytest.param(
            "<r/>",
            '<ns_1:o xmlns:ns_1="urn:c"><ns_1:e><xsl:attribute name="s" namespace="urn:b">1</xsl:attribute>'
            "</ns_1:e></ns_1:o>",
            '<ns_1:o xmlns:ns_1="urn:c"><ns_1:e xmlns:ns_2="urn:b" ns_2:s="1"/></ns_1:o>',
            id="namespaced-attribute-keeps-element-name",
        ),
        pytest.param(
            '<r><a xmlns:ns_1="urn:a" ns_1:x="1"/><b xmlns:q="urn:b" q:y="2"/></r>',
            '<o><xsl:copy-of select="//a/@*[name() = \'ns_1:x\']"/><q:e xmlns:q="urn:c">'
            "<xsl:copy-of select=\"//a/@*[name() = 'ns_1:x']\"/><xsl:copy-of select=\"//b/@*[name() = 'q:y']\"/>"
            "</q:e></o>",
            '<o xmlns:ns_1="urn:a" ns_1:x="1"><q:e xmlns:q="urn:c" ns_1:x="1" xmlns:ns_2="urn:b" ns_2:y="2"/></o>',
            id="earlier-attribute-keeps-inherited-prefix",
        ),
    ],
)
def test_transform_generated_prefix_skips_a_name_the_element_inherits(source: str, body: str, expected: str) -> None:
    assert _run(source, f'<xsl:template match="/">{body}</xsl:template>', method="xml") == expected


def test_transform_generated_prefix_below_many_inherited_names_stays_linear(work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], object]:
        declarations = "".join(f' xmlns:ns_{index}="urn:{index}"' for index in range(1, size + 1))
        body = (
            '<xsl:template match="/"><o><xsl:apply-templates/></o></xsl:template>'
            '<xsl:template match="*"><xsl:element name="x"><xsl:apply-templates/></xsl:element></xsl:template>'
            '<xsl:template match="*[not(*)]"><xsl:element name="x">'
            '<xsl:attribute name="a" namespace="urn:new">1</xsl:attribute></xsl:element></xsl:template>'
        )
        return partial(
            Transform(_sheet(body, method="xml", declare=declarations)), parse_xml("<a>" * size + "</a>" * size)
        )

    work_steps.assert_linear(build, (50, 190))


@pytest.mark.parametrize(
    ("source", "body", "expected"),
    [
        pytest.param(
            '<r><a xmlns:q="urn:1" q:a="1"/><b xmlns:q="urn:2" q:b="2"/></r>',
            '<xsl:copy-of select="//a/@*"/><xsl:copy-of select="//b/@*"/>',
            '<e xmlns:q="urn:1" q:a="1" xmlns:ns_1="urn:2" ns_1:b="2"/>',
            id="same-prefix-other-uri",
        ),
        pytest.param(
            '<r><a xmlns:q="urn:1" q:a="1"/><b xmlns:q="urn:2" q:b="2"/></r>',
            '<xsl:for-each select="//a/@*|//b/@*"><xsl:copy/></xsl:for-each>',
            '<e xmlns:q="urn:1" q:a="1" xmlns:ns_1="urn:2" ns_1:b="2"/>',
            id="same-prefix-other-uri-by-copy",
        ),
        pytest.param(
            '<r xmlns:q="urn:1"><a q:a="1"/></r>',
            '<xsl:copy-of select="//a/@*"/>',
            '<e xmlns:q="urn:1" q:a="1"/>',
            id="inherited-declaration",
        ),
        pytest.param(
            '<r xmlns:q="urn:1"><a q:a="1"/><b xmlns:q="urn:2" q:b="2"/></r>',
            '<xsl:copy-of select="//a/@*"/><xsl:copy-of select="//b/@*[name() = \'q:b\']"/>',
            '<e xmlns:q="urn:1" q:a="1" xmlns:ns_1="urn:2" ns_1:b="2"/>',
            id="attribute-before-its-declaration",
        ),
        pytest.param(
            '<r xmlns:q="urn:1"><a q:a="1"/><b xmlns:p="urn:2" xmlns:q="urn:2" q:b="2"/></r>',
            '<xsl:copy-of select="//b/namespace::p"/><xsl:copy-of select="//a/@*"/>'
            "<xsl:copy-of select=\"//b/@*[name() = 'q:b']\"/>",
            '<e xmlns:p="urn:2" xmlns:q="urn:1" q:a="1" p:b="2"/>',
            id="reuses-prefix-bound-to-the-uri",
        ),
        pytest.param(
            '<r xml:lang="en"><a xml:lang="de" plain="1"/></r>',
            '<xsl:copy-of select="//a/@*"/>',
            '<e xml:lang="de" plain="1"/>',
            id="unprefixed-and-xml",
        ),
    ],
)
def test_transform_copied_attribute_keeps_its_namespace(source: str, body: str, expected: str) -> None:
    template: Final[str] = f'<xsl:template match="/"><e>{body}</e></xsl:template>'
    assert _run(source, template, method="xml") == expected


@pytest.mark.parametrize(
    ("body", "method", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><o><xsl:copy-of select="//@*"/></o></xsl:template>',
            "xml",
            '<o z="1"/>',
            id="copy-of",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//@*"><xsl:value-of select="name()"/>,</xsl:for-each>'
            "</xsl:template>",
            "text",
            "z,",
            id="for-each",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="//@*"/></xsl:template>'
            '<xsl:template match="@*">[<xsl:value-of select="name()"/>]</xsl:template>',
            "text",
            "[z]",
            id="apply-templates",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="//b/@*|//b/namespace::*"/></xsl:template>'
            '<xsl:template match="@*">a</xsl:template><xsl:template match="node()">n</xsl:template>',
            "text",
            "a",
            id="namespace-nodes-match-no-attribute-pattern",
        ),
        pytest.param(
            '<xsl:key name="k" match="*" use="@xmlns"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', ''))\"/></xsl:template>",
            "text",
            "0",
            id="key-use",
        ),
        pytest.param(
            '<xsl:key name="k" match="@*" use="."/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'urn:C') | key('k', '1'))\"/>"
            "</xsl:template>",
            "text",
            "1",
            id="key-match",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//b"><xsl:copy><xsl:copy-of select="@*"/></xsl:copy>'
            "</xsl:for-each></xsl:template>",
            "xml",
            '<b xmlns:q="urn:C" xmlns:p="urn:p" z="1"/>',
            id="copy-keeps-namespace-nodes",
        ),
    ],
)
def test_transform_attribute_axis_leaves_out_declarations(body: str, method: str, expected: str) -> None:
    source: Final[str] = '<a xmlns:p="urn:p"><b xmlns="" xmlns:q="urn:C" z="1"/></a>'
    assert _run(source, body, method=method) == expected


def test_transform_copies_no_declaration_after_a_child() -> None:
    body: Final[str] = '<xsl:template match="/"><o><y/><xsl:copy-of select="/a/b/@*"/></o></xsl:template>'
    assert _run('<a><b xmlns="" xmlns:q="urn:C"/></a>', body, method="xml") == "<o><y/></o>"


@pytest.mark.parametrize("fillers", [pytest.param(0, id="few"), pytest.param(40, id="indexed")])
@pytest.mark.parametrize("empty", [pytest.param("", id="empty"), pytest.param(None, id="valueless")])
def test_transform_namespaced_attribute_ignores_copied_html_declarations(fillers: int, empty: str | None) -> None:
    # an HTML element keeps xmlns:e and xmlns:a as ordinary attributes: copied, they bind nothing a later attribute
    # could take a prefix from
    padding: Final[str] = "".join(f' f{index}="{index}"' for index in range(fillers))
    source: Final[turbohtml.Document] = turbohtml.parse(f"<bag{padding}>")
    bag: Final[Element] = source.select("bag")[0]
    bag.attrs["xmlns:e"] = empty
    bag.attrs["xmlns:a"] = "urn:x"
    body: Final[str] = (
        '<xsl:template match="/"><set><xsl:copy-of select="//bag/@*"/>'
        '<xsl:attribute name="k" namespace="urn:x">1</xsl:attribute></set></xsl:template>'
    )
    result: Final[str] = Transform(_sheet(body, method="xml"))(source)
    assert result == f'<set{padding} xmlns:ns_1="urn:x" ns_1:k="1"/>'


@pytest.mark.parametrize("fillers", [pytest.param(0, id="few"), pytest.param(40, id="indexed")])
@pytest.mark.parametrize("empty", [pytest.param("", id="empty"), pytest.param(None, id="valueless")])
def test_transform_namespaced_attribute_skips_empty_declaration_on_parent(fillers: int, empty: str | None) -> None:
    # XML cannot spell the empty xmlns:e, so only an edit of the stylesheet's tree puts it on the literal
    padding: Final[str] = "".join(f' f{index}="{index}"' for index in range(fillers))
    sheet: Final[turbohtml.Document] = _sheet(
        f'<xsl:template match="/"><set{padding}><xsl:attribute name="k" namespace="urn:x">1</xsl:attribute></set>'
        "</xsl:template>",
        method="xml",
    )
    literal: Final[Element] = sheet.select("set")[0]
    literal.attrs["xmlns:e"] = empty
    literal.attrs["xmlns:a"] = "urn:x"
    assert Transform(sheet)(turbohtml.parse_xml("<r/>")) == f'<set xmlns:a="urn:x"{padding} a:k="1"/>'


@pytest.mark.parametrize(
    ("copied", "namespace"),
    [
        pytest.param("", "urn:t{position()}", id="distinct-namespaces"),
        pytest.param('<xsl:copy-of select="@*"/>', "urn:shared", id="shared-namespace-after-copied-attributes"),
    ],
)
def test_transform_namespaced_attributes_on_one_element_scale_linearly(
    copied: str, namespace: str, work_steps: WorkSteps
) -> None:
    body: Final[str] = (
        f'<xsl:template match="/"><xsl:for-each select="r"><doc>{copied}<xsl:for-each select="i">'
        f'<xsl:attribute name="q{{position()}}" namespace="{namespace}">v</xsl:attribute>'
        "</xsl:for-each></doc></xsl:for-each></xsl:template>"
    )
    stylesheet: Final[Transform] = Transform(_sheet(body, method="xml"))

    def build(size: int) -> Callable[[], object]:
        attributes = "".join(f' c{index}="{index}"' for index in range(size))
        return partial(stylesheet, parse_xml(f"<r{attributes}>{'<i/>' * size}</r>"))

    work_steps.assert_linear(build, (150, 600))


def test_transform_sort_static_attribute_on_attribute_context() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n/@id">'
        '<xsl:sort select="@key"/><xsl:value-of select="."/>'
        "</xsl:for-each></xsl:template>"
    )
    assert _run('<r><n id="b" key="a"/><n id="a" key="b"/></r>', body) == "ba"


def test_transform_sort_multiple_keys() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        '<xsl:sort select="@g"/><xsl:sort select="." data-type="number"/>'
        '<xsl:value-of select="@g"/><xsl:value-of select="."/>,</xsl:for-each></xsl:template>'
    )
    source = '<r><n g="b">2</n><n g="a">2</n><n g="a">1</n></r>'
    assert _run(source, body) == "a1,a2,b2,"


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        pytest.param("1", "1,2,3,", id="decimal"),
        pytest.param("01", "01,02,03,", id="padded"),
        pytest.param("a", "a,b,c,", id="alpha-lower"),
        pytest.param("A", "A,B,C,", id="alpha-upper"),
        pytest.param("i", "i,ii,iii,", id="roman-lower"),
        pytest.param("I", "I,II,III,", id="roman-upper"),
    ],
)
def test_transform_number_formats(fmt: str, expected: str) -> None:
    body = (
        f'<xsl:template match="/"><xsl:for-each select="r/n">'
        f'<xsl:number format="{fmt}"/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><n/><n/><n/></r>", body) == expected


def test_transform_number_value_expression() -> None:
    body = '<xsl:template match="/"><xsl:number value="21 + 21" format="1"/></xsl:template>'
    assert _run("<r/>", body) == "42"


def test_transform_number_alpha_wraps_past_z() -> None:
    body = '<xsl:template match="/"><xsl:number value="28" format="a"/></xsl:template>'
    assert _run("<r/>", body) == "ab"


def test_transform_key_lookup_string_and_count() -> None:
    body = (
        '<xsl:key name="k" match="item" use="@cat"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k','x'))\"/></xsl:template>"
    )
    assert _run('<r><item cat="x"/><item cat="y"/><item cat="x"/></r>', body) == "2"


def test_transform_key_use_over_node_set_argument() -> None:
    body = (
        '<xsl:key name="k" match="item" use="@cat"/>'
        '<xsl:template match="/"><xsl:value-of select="count(key(\'k\', r/want/@cat))"/></xsl:template>'
    )
    assert _run('<r><want cat="x"/><item cat="x"/><item cat="x"/><item cat="y"/></r>', body) == "2"


def test_transform_key_over_node_set_takes_each_of_many_nodes_once() -> None:
    body = (
        '<xsl:key name="k" match="item" use="@cat"/>'
        '<xsl:template match="/"><xsl:value-of select="count(key(\'k\', r/want/@cat))"/></xsl:template>'
    )
    # every fifth item matches, a stride whose hash slots collide as the set of taken nodes grows
    items = "".join(f'<item cat="{index % 5}"/>' for index in range(1500))
    assert _run(f'<r><want cat="0"/><want cat="0"/>{items}</r>', body) == "300"


def test_transform_key_over_node_set_is_a_union() -> None:
    body = (
        '<xsl:key name="k" match="item" use="@cat|@tag"/>'
        '<xsl:template match="/"><xsl:value-of select="count(key(\'k\', r/want))"/>:'
        "<xsl:value-of select=\"count(key('k', r/none))\"/>:"
        '<xsl:for-each select="key(\'k\', r/want)"><xsl:value-of select="@id"/></xsl:for-each></xsl:template>'
    )
    source = (
        '<r><item id="a" cat="x" tag="y"/><item id="b" cat="x"/><item id="c" cat="y"/><item id="d" cat="z"/>'
        "<want>x</want><want>x</want><want>y</want><want>missing</want></r>"
    )
    assert _run(source, body) == "3:0:abc"


@pytest.mark.parametrize(
    ("selects", "expected"),
    [
        pytest.param("<xsl:value-of select=\"count(key('k', 'b'))\"/>", "2", id="first-evaluation"),
        pytest.param(
            "<xsl:value-of select=\"replace('a', 'a', 'b')\"/><xsl:value-of select=\"count(key('k', 'b'))\"/>",
            "b2",
            id="after-an-evaluation-with-caches",
        ),
    ],
)
def test_transform_key_built_inside_a_select_releases_its_caches(
    selects: str, expected: str, retained_bytes: RetainedBytes
) -> None:
    # the key's use expression runs a regex, so its build allocates caches while the select is still evaluating
    body = (
        '<xsl:key name="k" match="item" use="replace(@cat, \'a\', \'b\')"/>'
        f'<xsl:template match="/">{selects}</xsl:template>'
    )
    stylesheet = Transform(_sheet(body))
    source = parse_xml('<r><item cat="a"/><item cat="a"/></r>')
    assert stylesheet(source) == expected
    # counted by allocating frame: the xdist worker's receiver thread queues incoming test ids while this runs
    before: Final[int] = retained_bytes()
    for _ in range(200):
        stylesheet(source)
    assert retained_bytes() - before < 100_000


def test_transform_key_built_inside_a_select_keeps_its_regex_allowance() -> None:
    # the first value-of leaves caches for the next select; building the key in its middle must not reset the
    # characters the regex calls before it gathered, or the calls after it get a fresh allowance and stay under the
    # operation limit
    gathered = "count((//a)[position() {} 14][replace(., 'x', 'y') != ''])"
    body = (
        '<xsl:key name="k" match="b" use="\'v\'"/><xsl:template match="/">'
        "<xsl:value-of select=\"replace('a', 'a', 'b')\"/>"
        f"<xsl:value-of select=\"{gathered.format('&lt;=')} + count(key('k', 'v')) + {gathered.format('&gt;')}\"/>"
        "</xsl:template>"
    )
    source = parse_xml(f"<r>{'<a>' * 28}{'x' * 1_000_000}{'</a>' * 28}<b/></r>")
    with pytest.raises(ValueError, match=r"evaluation exceeded the operation limit"):
        Transform(_sheet(body))(source)


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="key(\'k\', r/want)"><xsl:value-of select="@id"/>'
            "</xsl:for-each></xsl:template>",
            "abc",
            id="for-each",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="key(\'k\', r/want)"><xsl:value-of select="position()"/>'
            '<xsl:value-of select="@id"/></xsl:for-each></xsl:template>',
            "1a2b3c",
            id="for-each-position",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="key(\'k\', r/want)"/></xsl:template>'
            '<xsl:template match="item"><xsl:value-of select="@id"/></xsl:template>',
            "abc",
            id="apply-templates",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="key(\'k\', r/want)"/></xsl:template>'
            '<xsl:template match="item"><xsl:value-of select="position()"/><xsl:value-of select="@id"/></xsl:template>',
            "1a2b3c",
            id="apply-templates-position",
        ),
    ],
)
def test_transform_key_over_node_set_is_in_document_order(template: str, expected: str) -> None:
    source = (
        '<r><item id="a" cat="x" tag="y"/><item id="b" cat="x"/><item id="c" cat="y"/>'
        "<want>y</want><want>x</want><want>y</want><want>missing</want></r>"
    )
    assert _run(source, f'<xsl:key name="k" match="item" use="@cat|@tag"/>{template}') == expected


@pytest.mark.parametrize(
    ("picture", "value", "expected"),
    [
        pytest.param("#,##0.00", "1234.5", "1,234.50", id="grouped-decimal"),
        pytest.param("000", "-42", "-042", id="zero-padded-negative"),
        pytest.param("0%", "0.5", "50%", id="percent"),
        pytest.param("#.##", "3.14159", "3.14", id="rounded"),
        pytest.param("0.0;(0.0)", "-7", "(7.0)", id="negative-subpicture"),
    ],
)
def test_transform_format_number(picture: str, value: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:value-of select="format-number({value}, \'{picture}\')"/></xsl:template>'
    assert _run("<r/>", body) == expected


def test_transform_current_function() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        '<xsl:value-of select="current()/@id"/></xsl:for-each></xsl:template>'
    )
    assert _run('<r><n id="1"/><n id="2"/></r>', body) == "12"


@pytest.mark.parametrize(
    ("select", "expected"),
    [
        pytest.param("count(../n[count(//n) = position()])", "111", id="kept"),
        pytest.param("count(../n[current()/@id = @id][count(//n) = 3])", "111", id="after-current"),
        pytest.param("count(../n[../n[count(//n) = position()]])", "333", id="nested"),
    ],
)
def test_transform_reads_no_context_value_once(select: str, expected: str) -> None:
    # current() runs through the extension hook, after which the evaluation keeps no value and computes the count again
    body = (
        f'<xsl:template match="/"><xsl:for-each select="r/n"><xsl:value-of select="{select}"/></xsl:for-each>'
        "</xsl:template>"
    )
    assert _run('<r><n id="1"/><n id="2"/><n id="3"/></r>', body) == expected


def test_transform_current_attribute() -> None:
    assert (
        _run(
            '<r id="one" title="two"/>',
            '<xsl:template match="/"><xsl:for-each select="r/@*">'
            '<xsl:value-of select="current()"/></xsl:for-each></xsl:template>',
        )
        == "onetwo"
    )


def test_transform_generate_id_is_stable_per_node() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="generate-id(//n) = generate-id(//n)"/></xsl:template>'
    assert _run("<r><n/></r>", body) == "true"


def test_transform_generate_id_does_not_depend_on_node_address() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//*"><xsl:value-of select="generate-id()"/>'
        "<xsl:text> </xsl:text></xsl:for-each></xsl:template>"
    )
    convert = Transform(_sheet(body))
    first, second = parse_xml("<r><n/><n/></r>"), parse_xml("<r><n/><n/></r>")  # both alive, so no shared address
    ids = convert(first).split()
    assert len(set(ids)) == 3
    assert convert(second).split() == ids


def test_transform_generate_id_distinguishes_attributes() -> None:
    body = "".join(
        f'<xsl:value-of select="generate-id({select})"/><xsl:text> </xsl:text>'
        for select in ("doc", "doc/@lang", "doc/@dir", "doc/namespace::*")
    )
    ids = _run('<doc lang="en" dir="ltr"/>', f'<xsl:template match="/">{body}</xsl:template>').split()
    assert len(set(ids)) == len(ids) == 4


@pytest.mark.parametrize("select", ["generate-id()", "generate-id(.)", "generate-id(current())"])
def test_transform_generate_id_distinguishes_attributes_in_for_each(select: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:value-of select="generate-id(doc)"/><xsl:text> </xsl:text>'
        f'<xsl:for-each select="doc/@*"><xsl:value-of select="{select}"/><xsl:text> </xsl:text></xsl:for-each>'
        "</xsl:template>"
    )
    ids = _run('<doc lang="en" dir="ltr"/>', body).split()
    assert len(set(ids)) == len(ids) == 3


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param("name()", "lang,dir,", id="name"),
        pytest.param("local-name(.)", "lang,dir,", id="local-name"),
        pytest.param("string()", "en,ltr,", id="string"),
        pytest.param("string-length()", "2,3,", id="string-length"),
        pytest.param("name(..)", "doc,doc,", id="parent"),
        pytest.param("count(ancestor::*)", "1,1,", id="ancestor"),
        pytest.param("count(child::node())", "0,0,", id="child-axis-empty"),
        pytest.param("count(following-sibling::node())", "0,0,", id="following-sibling-empty"),
        pytest.param("count(../@*)", "2,2,", id="owner-attributes"),
        pytest.param("name(self::node())", "lang,dir,", id="self-node"),
        pytest.param("name(current())", "lang,dir,", id="current"),
        pytest.param("concat(name(), '=', .)", "lang=en,dir=ltr,", id="concat"),
    ],
)
def test_transform_attribute_context_expression(expr: str, expected: str) -> None:
    body = (
        f'<xsl:template match="/"><xsl:for-each select="doc/@*"><xsl:value-of select="{expr}"/>,</xsl:for-each>'
        "</xsl:template>"
    )
    assert _run('<doc lang="en" dir="ltr"/>', body) == expected


def test_transform_attribute_context_reaches_sort_variables_and_tests() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="doc/@*"><xsl:sort select="name()"/>'
        '<xsl:variable name="v" select="name()"/>'
        "<xsl:if test=\"$v = 'dir'\">D</xsl:if>"
        "<xsl:choose><xsl:when test=\"string() = 'en'\">E</xsl:when><xsl:otherwise>O</xsl:otherwise></xsl:choose>"
        '<xsl:value-of select="$v"/>,</xsl:for-each></xsl:template>'
    )
    assert _run('<doc lang="en" dir="ltr"/>', body) == "DOdir,Elang,"


def test_transform_apply_templates_attribute_context() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="doc/@*"/></xsl:template>'
        '<xsl:template match="@*"><xsl:value-of select="name()"/>'
        '<xsl:value-of select="generate-id(.) != generate-id(..)"/>,</xsl:template>'
    )
    assert _run('<doc lang="en" dir="ltr"/>', body) == "langtrue,dirtrue,"


def test_transform_copy_in_attribute_context_copies_attributes() -> None:
    body = '<xsl:template match="/"><e><xsl:for-each select="doc/@*"><xsl:copy/></xsl:for-each></e></xsl:template>'
    assert _run('<doc lang="en" dir="ltr"/>', body, method="xml") == '<e lang="en" dir="ltr"/>'


@pytest.mark.parametrize(
    "result",
    [
        pytest.param('<e>t<xsl:attribute name="n">v</xsl:attribute></e>', id="attribute-after-text"),
        pytest.param('<e><c/><xsl:attribute name="n">v</xsl:attribute></e>', id="attribute-after-element"),
        pytest.param(
            '<e><xsl:comment>c</xsl:comment><xsl:attribute name="n">v</xsl:attribute></e>', id="attribute-after-comment"
        ),
        pytest.param(
            '<e><xsl:processing-instruction name="p">d</xsl:processing-instruction><xsl:attribute name="n">v'
            "</xsl:attribute></e>",
            id="attribute-after-processing-instruction",
        ),
        pytest.param(
            '<e><xsl:text> </xsl:text><xsl:attribute name="n">v</xsl:attribute></e>', id="attribute-after-space"
        ),
        pytest.param(
            '<e n="1">t<xsl:attribute name="n">v</xsl:attribute></e>', id="attribute-replacing-one-after-text"
        ),
        pytest.param('<e>t<xsl:attribute name="n" namespace="urn:n">v</xsl:attribute></e>', id="namespaced-attribute"),
        pytest.param(
            '<xsl:element name="e"><xsl:number value="3"/><xsl:attribute name="n">v</xsl:attribute></xsl:element>',
            id="xsl-element",
        ),
        pytest.param('<e><xsl:copy-of select="doc/i"/><xsl:copy-of select="doc/@a"/></e>', id="copy-of"),
        pytest.param('<e>t<xsl:for-each select="doc/@*"><xsl:copy/></xsl:for-each></e>', id="copy-in-for-each"),
        pytest.param(
            '<xsl:for-each select="doc/i"><xsl:copy><xsl:copy-of select="node()"/><xsl:copy-of select="@*"/></xsl:copy>'
            "</xsl:for-each>",
            id="copy-of-after-copied-children",
        ),
        pytest.param('<e>t<xsl:apply-templates select="doc/@a" mode="copy"/></e>', id="copying-template"),
        pytest.param('<e><xsl:copy-of select="$fragment"/><xsl:copy-of select="doc/@a"/></e>', id="after-fragment"),
    ],
)
def test_transform_attribute_after_children_raises(result: str) -> None:
    body = (
        '<xsl:variable name="fragment"><f/></xsl:variable>'
        '<xsl:template match="@*" mode="copy"><xsl:copy/></xsl:template>'
        f'<xsl:template match="/">{result}</xsl:template>'
    )
    with pytest.raises(ValueError, match="attribute nodes must be added before any child nodes"):
        _run('<doc a="1"><i x="7">t</i></doc>', body, method="xml")


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param(
            "<e><xsl:value-of select=\"''\"/><xsl:copy-of select=\"''\"/><xsl:text/>"
            '<xsl:value-of select="doc/i[2]"/><xsl:attribute name="n">v</xsl:attribute></e>',
            '<e n="v"/>',
            id="after-empty-text",
        ),
        pytest.param(
            '<e><xsl:copy-of select="doc/i[2]/node()"/><xsl:copy-of select="doc/@a"/></e>',
            '<e a="1"/>',
            id="after-empty-copy",
        ),
        pytest.param('<e> \n <xsl:attribute name="n">v</xsl:attribute></e>', '<e n="v"/>', id="after-stripped-space"),
        pytest.param(
            '<e><xsl:attribute name="n">1</xsl:attribute><xsl:copy-of select="doc/@a"/>t</e>',
            '<e n="1" a="1">t</e>',
            id="before-text",
        ),
        pytest.param('<e>t<xsl:apply-templates select="doc/@a"/></e>', "<e>t1</e>", id="built-in-template-text"),
        pytest.param(
            '<e><xsl:comment>c<xsl:attribute name="n">v</xsl:attribute></xsl:comment>'
            '<xsl:processing-instruction name="p">d<xsl:copy-of select="doc/@a"/></xsl:processing-instruction></e>',
            "<e><!--c--><?p d?></e>",
            id="inside-comment-and-processing-instruction",
        ),
        pytest.param(
            '<e><xsl:attribute name="n">v<xsl:attribute name="m">w</xsl:attribute></xsl:attribute></e>',
            '<e n="v"/>',
            id="inside-attribute",
        ),
        pytest.param('<xsl:copy-of select="doc/@a"/><e/>', "<e/>", id="at-result-root"),
    ],
)
def test_transform_attribute_without_element_children_is_kept_or_ignored(result: str, expected: str) -> None:
    body = f'<xsl:template match="/">{result}</xsl:template>'
    assert _run('<doc xmlns:q="urn:q" a="1"><i x="7">t</i><i/></doc>', body, method="xml") == expected


def test_transform_generate_id_predicate_uses_context_node() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="doc/q">'
        '<xsl:value-of select="count(r[generate-id() = generate-id(current()/r)])"/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<doc><q><r/></q></doc>", body) == "1,"


def test_transform_generate_id_predicate_on_attributes() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="doc/@*">'
        '<xsl:value-of select="count(../@*[generate-id() = generate-id(current())])"/>,</xsl:for-each></xsl:template>'
    )
    assert _run('<doc lang="en" dir="ltr"/>', body) == "1,1,"


def test_transform_current_in_namespace_context() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="doc/namespace::xml">'
        '<xsl:value-of select="name(current())"/></xsl:for-each></xsl:template>'
    )
    assert _run('<doc lang="en"/>', body) == "xml"


def test_transform_key_matches_attribute_nodes() -> None:
    body = (
        '<xsl:key name="k" match="@*" use="."/>'
        '<xsl:template match="/"><xsl:for-each select="key(\'k\', \'ltr\')"><xsl:value-of select="name()"/>'
        "</xsl:for-each></xsl:template>"
    )
    assert _run('<doc lang="en" dir="ltr"/>', body) == "dir"


@pytest.mark.parametrize(
    ("match", "expected"),
    [
        pytest.param("@*", "[0]", id="attributes"),
        pytest.param("doc | @*", "[1]", id="element-and-attributes"),
    ],
)
def test_transform_key_use_of_attribute_node_is_empty(match: str, expected: str) -> None:
    body = (
        f'<xsl:key name="k" match="{match}" use="@lang"/>'
        "<xsl:template match=\"/\">[<xsl:value-of select=\"count(key('k', 'en'))\"/>]</xsl:template>"
    )
    assert _run('<doc lang="en" dir="ltr"/>', body) == expected


@pytest.mark.parametrize(
    ("match", "source", "expected"),
    [
        pytest.param("doc | @*", '<doc lang="en" dir="ltr"/>', "doc,lang,dir,", id="element-and-attributes"),
        pytest.param("@* | doc", '<doc lang="en" dir="ltr"/>', "doc,lang,dir,", id="attributes-first"),
        pytest.param("doc | @lang", '<doc lang="en" dir="ltr"/>', "doc,lang,", id="named-attribute"),
        pytest.param("doc | p", "<doc><p/></doc>", "doc,p,", id="elements"),
        pytest.param("@*/self::node() | p", '<doc dir="ltr"><p/></doc>', "dir,p,", id="attribute-self-step"),
        pytest.param("id('a') | id('a')/q", '<doc><p id="a"><q/></p></doc>', "p,q,", id="id-calls"),
    ],
)
def test_transform_key_union_pattern_matches_every_alternative(match: str, source: str, expected: str) -> None:
    body = (
        f'<xsl:key name="k" match="{match}" use="\'x\'"/>'
        '<xsl:template match="/"><xsl:for-each select="key(\'k\', \'x\')"><xsl:value-of select="name()"/>,'
        "</xsl:for-each></xsl:template>"
    )
    assert _run(source, body) == expected


def test_transform_key_union_keeps_attribute_items_in_document_order() -> None:
    body = (
        '<xsl:key name="k" match="@*" use="."/>'
        '<xsl:template match="/"><xsl:for-each select="key(\'k\', doc/@*)"><xsl:value-of select="name()"/>,'
        "</xsl:for-each></xsl:template>"
    )
    assert _run('<doc lang="en" dir="ltr"/>', body) == "lang,dir,"


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        pytest.param("<xsl:number/>", "1,1,", id="single-default"),
        pytest.param('<xsl:number level="any"/>', "1,1,", id="any-default"),
        pytest.param('<xsl:number level="single" count="doc"/>', "1,1,", id="single-counts-owner"),
        pytest.param('<xsl:number level="any" count="doc | @*"/>', "2,2,", id="any-counts-owner-and-self"),
        pytest.param('<xsl:number level="any" count="@*" from="doc"/>', "1,1,", id="any-from-owner"),
        pytest.param('<xsl:number level="any" count="@*" from="@lang"/>', "1,1,", id="any-from-self"),
        pytest.param(
            '<xsl:number level="multiple" count="doc | @*"/>', "1.1,1.1,", id="multiple-counts-owner-and-self"
        ),
        pytest.param('<xsl:number level="multiple"/>', "1,1,", id="multiple-default"),
        pytest.param('<xsl:number level="multiple" count="doc"/>', "1,1,", id="multiple-counts-owner"),
        pytest.param('<xsl:number level="multiple" count="doc | @*" from="@lang"/>', ",1.1,", id="multiple-from-self"),
        pytest.param('<xsl:number level="single" count="@*" from="@lang"/>', ",1,", id="single-from-self"),
        pytest.param('<xsl:number level="single" count="p"/>', ",,", id="single-no-match"),
        pytest.param('<xsl:number value="3"/>', "3,3,", id="value"),
    ],
)
def test_transform_number_attribute_context(number: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:for-each select="doc/@*">{number},</xsl:for-each></xsl:template>'
    assert _run('<doc lang="en" dir="ltr"/>', body) == expected


def test_transform_namespace_axis_builtin_rule_outputs_nothing() -> None:
    body = '<xsl:template match="/"><xsl:apply-templates select="//a/namespace::*"/>done</xsl:template>'
    assert _run("<a>t<a>u</a></a>", body) == "done"


@pytest.mark.parametrize(
    "copy",
    [
        '<xsl:copy-of select="//a/namespace::*"/>',
        '<xsl:for-each select="//a/namespace::*"><xsl:copy/></xsl:for-each>',
    ],
)
def test_transform_namespace_axis_copy_never_declares_xml(copy: str) -> None:
    body = f'<xsl:template match="/"><out>{copy}</out></xsl:template>'
    assert _run("<a/>", body, method="xml") == "<out/>"


_PREFIXED_SOURCE: Final[str] = '<a xmlns:p="urn:p"><b xmlns:p="urn:q"/></a>'
_DEFAULT_SOURCE: Final[str] = '<a xmlns="urn:d"><b/></a>'


@pytest.mark.parametrize(
    ("source", "result", "expected"),
    [
        pytest.param(_PREFIXED_SOURCE, "<out>{copy}</out>", '<out xmlns:p="urn:q"/>', id="unprefixed"),
        pytest.param(
            _PREFIXED_SOURCE,
            '<q:out xmlns:q="urn:z">{copy}</q:out>',
            '<q:out xmlns:q="urn:z" xmlns:p="urn:q"/>',
            id="other-prefix-of-same-length",
        ),
        pytest.param(
            _PREFIXED_SOURCE,
            '<p:out xmlns:p="urn:q">{copy}</p:out>',
            '<p:out xmlns:p="urn:q"/>',
            id="same-binding-on-the-element",
        ),
        pytest.param(
            _PREFIXED_SOURCE,
            '<o xmlns:p="urn:q"><n>{copy}</n></o>',
            '<o xmlns:p="urn:q"><n/></o>',
            id="parent-binds-same-uri",
        ),
        pytest.param(
            _PREFIXED_SOURCE,
            "<o><n>{copy}<m>{copy}</m></n></o>",
            '<o><n xmlns:p="urn:q"><m/></n></o>',
            id="nested-copy",
        ),
        pytest.param(
            _DEFAULT_SOURCE,
            '<q:out xmlns:q="urn:z">{copy}</q:out>',
            '<q:out xmlns:q="urn:z" xmlns="urn:d"/>',
            id="default-on-prefixed-element",
        ),
        pytest.param(
            _DEFAULT_SOURCE, '<out xmlns="urn:d">{copy}</out>', '<out xmlns="urn:d"/>', id="default-the-element-has"
        ),
        pytest.param(
            '<r><s xmlns="http://www.w3.org/2000/svg"><g/></s></r>',
            '<svg xmlns="http://www.w3.org/2000/svg"><xsl:for-each select="/*/*/*"><xsl:copy>{copy}</xsl:copy>'
            "</xsl:for-each></svg>",
            '<svg xmlns="http://www.w3.org/2000/svg"><g/></svg>',
            id="default-a-copied-foreign-element-has",
        ),
        pytest.param(
            _DEFAULT_SOURCE,
            '<o xmlns="urn:d"><n>{copy}</n></o>',
            '<o xmlns="urn:d"><n/></o>',
            id="default-the-element-inherits",
        ),
    ],
)
@pytest.mark.parametrize(
    "copy",
    [
        '<xsl:copy-of select="/*/*/namespace::*"/>',
        '<xsl:for-each select="/*/*/namespace::*"><xsl:copy/></xsl:for-each>',
    ],
)
def test_transform_namespace_axis_copies_in_scope_namespaces(
    source: str, result: str, expected: str, copy: str
) -> None:
    body = f'<xsl:template match="/">{result.format(copy=copy)}</xsl:template>'
    assert _run(source, body, method="xml") == expected


@pytest.mark.parametrize(
    ("source", "result", "message"),
    [
        pytest.param(
            _PREFIXED_SOURCE,
            '<p:out xmlns:p="urn:z"><xsl:copy-of select="/*/*/namespace::p"/></p:out>',
            "namespace node for prefix 'p' binds another namespace than the element has under that name",
            id="prefix-the-element-declares",
        ),
        pytest.param(
            _PREFIXED_SOURCE,
            '<o xmlns:p="urn:z"><p:n><xsl:copy-of select="/*/*/namespace::p"/></p:n></o>',
            "namespace node for prefix 'p' binds another namespace than the element has under that name",
            id="prefix-the-element-name-inherits",
        ),
        pytest.param(
            _PREFIXED_SOURCE,
            '<n xmlns:p="urn:z"><xsl:copy-of select="/*/*/namespace::p"/></n>',
            "namespace node for prefix 'p' binds another namespace than the element has under that name",
            id="declared-by-result",
        ),
        pytest.param(
            _PREFIXED_SOURCE,
            '<n><xsl:copy-of select="/*/*/namespace::p"/><xsl:copy-of select="/*/namespace::p"/></n>',
            "namespace node for prefix 'p' binds another namespace than the element has under that name",
            id="copied-twice",
        ),
        pytest.param(
            _DEFAULT_SOURCE,
            '<out xmlns="urn:e"><xsl:copy-of select="/*/*/namespace::*"/></out>',
            "the default namespace node binds another namespace than the element has under that name",
            id="default-the-element-declares",
        ),
        pytest.param(
            _DEFAULT_SOURCE,
            '<p:out xmlns:p="urn:z" xmlns="urn:e"><xsl:copy-of select="/*/*/namespace::*"/></p:out>',
            "the default namespace node binds another namespace than the element has under that name",
            id="default-a-prefixed-element-declares",
        ),
        pytest.param(
            _DEFAULT_SOURCE,
            '<xsl:element name="g" namespace="http://www.w3.org/2000/svg">'
            '<xsl:copy-of select="/*/*/namespace::*"/></xsl:element>',
            "the default namespace node binds another namespace than the element has under that name",
            id="default-of-a-foreign-element",
        ),
        pytest.param(
            '<r><s xmlns="http://www.w3.org/2000/svg"><g/></s><d xmlns="urn:d"/></r>',
            '<svg xmlns="http://www.w3.org/2000/svg"><xsl:for-each select="/*/*/*"><xsl:copy>'
            '<xsl:copy-of select="/*/*[2]/namespace::*"/></xsl:copy></xsl:for-each></svg>',
            "the default namespace node binds another namespace than the element has under that name",
            id="default-of-a-copied-foreign-element",
        ),
        pytest.param(
            _DEFAULT_SOURCE,
            '<out><xsl:copy-of select="/*/*/namespace::*"/></out>',
            "the default namespace node cannot be added to an element in no namespace",
            id="default-on-element-in-no-namespace",
        ),
        pytest.param(
            _DEFAULT_SOURCE,
            '<out xmlns=""><xsl:copy-of select="/*/*/namespace::*"/></out>',
            "the default namespace node cannot be added to an element in no namespace",
            id="default-on-element-undeclaring-it",
        ),
        pytest.param(
            _PREFIXED_SOURCE,
            '<n a="v"><xsl:copy-of select="/*/*/namespace::p"/></n>',
            "namespace node for prefix 'p' must be added before any attribute nodes are added to an element",
            id="after-literal-attribute",
        ),
        pytest.param(
            _DEFAULT_SOURCE,
            '<q:n xmlns:q="urn:z"><xsl:attribute name="a">v</xsl:attribute><xsl:copy-of select="/*/*/namespace::*"/>'
            "</q:n>",
            "the default namespace node must be added before any attribute nodes are added to an element",
            id="after-created-attribute",
        ),
    ],
)
def test_transform_namespace_node_conflict_raises(source: str, result: str, message: str) -> None:
    # XSLT 1.0 erratum E25 offers no recovery for a second binding of a name, nor for a default namespace node on an
    # element in no namespace, and section 17 has a processor signal every error it is not allowed to skip
    body = f'<xsl:template match="/">{result}</xsl:template>'
    with pytest.raises(ValueError, match=re.escape(message)):
        _run(source, body, method="xml")


def test_transform_xml_namespace_node_after_attributes_is_ignored() -> None:
    # every element has the xml namespace node, which declares nothing, so copying it after attributes is no error
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/e"><xsl:copy><xsl:copy-of select="@*"/>'
        '<xsl:copy-of select="namespace::*"/></xsl:copy></xsl:for-each></xsl:template>'
    )
    assert _run('<r><e a="1"/></r>', body, method="xml") == '<e a="1"/>'


@pytest.mark.parametrize(
    ("source", "result", "expected"),
    [
        pytest.param(
            '<a xmlns:p="urn:p"><b xmlns:p="urn:p"><c/></b></a>',
            '<o xmlns:p="urn:p"><xsl:copy-of select="/*"/></o>',
            '<o xmlns:p="urn:p"><a><b><c/></b></a></o>',
            id="declared-on-parent",
        ),
        pytest.param(
            '<r xmlns="urn:1"><e xmlns=""><f/></e></r>',
            "<o><xsl:copy-of select=\"//*[local-name() = 'e']\"/></o>",
            "<o><e><f/></e></o>",
            id="unbound-default-undeclared",
        ),
        pytest.param(
            '<r xmlns="urn:1"><e xmlns=""><f/></e></r>',
            '<xsl:variable name="v"><xsl:copy-of select="//*[local-name() = \'e\']"/></xsl:variable>'
            '<o xmlns="urn:2"><xsl:copy-of select="$v"/></o>',
            '<o xmlns="urn:2"><e xmlns=""><f/></e></o>',
            id="fragment-into-default",
        ),
        pytest.param(
            '<r xmlns:c="urn:1"><x><y/></x><g xmlns:c="urn:3"/></r>',
            '<o xmlns:c="urn:1"><xsl:for-each select="r/x"><xsl:copy>'
            '<xsl:copy-of select="/r/g/namespace::c"/><xsl:copy-of select="y"/></xsl:copy></xsl:for-each></o>',
            '<o xmlns:c="urn:1"><x xmlns:c="urn:3"><y xmlns:c="urn:1"/></x></o>',
            id="child-under-rebound-prefix",
        ),
        pytest.param(
            '<r><s><a xmlns:p="urn:2" section="1"><x xmlns:p="urn:2"><y xmlns:p="urn:1"/></x></a><d xmlns:p="urn:1"/>'
            "</s></r>",
            '<o xmlns:p="urn:1"><xsl:copy-of select="/r/s"/></o>',
            '<o xmlns:p="urn:1"><s><a xmlns:p="urn:2" section="1"><x><y xmlns:p="urn:1"/></x></a><d/></s></o>',
            id="sibling-after-rebound-subtree",
        ),
        pytest.param(
            '<r><a xmlns:p="urn:1"/><b xmlns:p="urn:1"/></r>',
            '<o xmlns:p="urn:1"><w><xsl:copy-of select="/r/*"/></w></o>',
            '<o xmlns:p="urn:1"><w><a/><b/></w></o>',
            id="declared-above-parent",
        ),
        pytest.param(
            '<r><a xmlns:p="urn:1"/><b xmlns:p="urn:1"/></r>',
            '<xsl:element name="p:o" namespace="urn:1"><w><v><u><xsl:copy-of select="/r/*"/></u></v></w></xsl:element>',
            '<p:o xmlns:p="urn:1"><w><v><u><a/><b/></u></v></w></p:o>',
            id="declared-above-parent-unasked",
        ),
        pytest.param(
            '<a xmlns="urn:1"><b xmlns="urn:1"><c/></b></a>',
            '<o><xsl:copy-of select="/*"/></o>',
            '<o><a xmlns="urn:1"><b><c/></b></a></o>',
            id="default-redeclared-below",
        ),
        pytest.param(
            '<a xmlns="urn:1"><b xmlns="urn:2"><c/></b></a>',
            '<o><xsl:copy-of select="/*"/></o>',
            '<o><a xmlns="urn:1"><b xmlns="urn:2"><c/></b></a></o>',
            id="default-rebound-below",
        ),
    ],
)
def test_transform_copy_of_drops_declarations_in_scope(source: str, result: str, expected: str) -> None:
    body = f'<xsl:template match="/">{result}</xsl:template>'
    assert _run(source, body, method="xml") == expected


_PREFIXED_IN_NO_DEFAULT: Final[str] = '<r xmlns:p="urn:p"><p:e><f/><p:g/></p:e></r>'


@pytest.mark.parametrize(
    ("source", "result", "expected"),
    [
        pytest.param(
            _PREFIXED_IN_NO_DEFAULT,
            '<o xmlns="urn:d"><xsl:copy-of select="/r/*"/></o>',
            '<o xmlns="urn:d"><p:e xmlns:p="urn:p" xmlns=""><f/><p:g/></p:e></o>',
            id="copy-of",
        ),
        pytest.param(
            _PREFIXED_IN_NO_DEFAULT,
            '<xsl:variable name="v"><xsl:copy-of select="/r/*"/></xsl:variable>'
            '<o xmlns="urn:d"><xsl:copy-of select="$v"/></o>',
            '<o xmlns="urn:d"><p:e xmlns:p="urn:p" xmlns=""><f/><p:g/></p:e></o>',
            id="fragment",
        ),
        pytest.param(
            _PREFIXED_IN_NO_DEFAULT,
            '<o xmlns="urn:d"><xsl:for-each select="/r/*"><xsl:copy><n/></xsl:copy></xsl:for-each></o>',
            '<o xmlns="urn:d"><p:e xmlns:p="urn:p" xmlns=""><n xmlns="urn:d"/></p:e></o>',
            id="copy",
        ),
        pytest.param(
            _PREFIXED_IN_NO_DEFAULT,
            '<o><xsl:copy-of select="/r/*"/></o>',
            '<o><p:e xmlns:p="urn:p"><f/><p:g/></p:e></o>',
            id="no-default-on-parent",
        ),
        pytest.param(
            '<r xmlns="urn:s" xmlns:p="urn:p"><p:e><f/></p:e></r>',
            '<o xmlns="urn:d"><xsl:copy-of select="/*/*"/></o>',
            '<o xmlns="urn:d"><p:e xmlns="urn:s" xmlns:p="urn:p"><f/></p:e></o>',
            id="source-default",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><p:e/><g xmlns="urn:g"/></r>',
            '<o><xsl:for-each select="/r/*[1]"><xsl:copy><xsl:copy-of select="/r/*[2]/namespace::*[name() = \'\']"/>'
            '<xsl:for-each select="/r"><xsl:copy/></xsl:for-each></xsl:copy></xsl:for-each></o>',
            '<o><p:e xmlns:p="urn:p" xmlns="urn:g"><r xmlns=""/></p:e></o>',
            id="default-copied-before-child",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><p:e><f/></p:e><g xmlns="urn:g"/></r>',
            '<o xmlns="urn:d"><xsl:for-each select="/r/*[1]"><xsl:copy>'
            '<xsl:copy-of select="/r/*[2]/namespace::*[name() = \'\']"/><xsl:copy-of select="*"/><n/>'
            "</xsl:copy></xsl:for-each></o>",
            '<o xmlns="urn:d"><p:e xmlns:p="urn:p" xmlns="urn:g"><f xmlns=""/><n xmlns="urn:d"/></p:e></o>',
            id="default-copied-over-undeclaration",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><p:e><f/></p:e><g xmlns="urn:d"/></r>',
            '<o xmlns="urn:d"><xsl:for-each select="/r/*[1]"><xsl:copy>'
            '<xsl:copy-of select="/r/*[2]/namespace::*[name() = \'\']"/><xsl:copy-of select="*"/><n/>'
            "</xsl:copy></xsl:for-each></o>",
            '<o xmlns="urn:d"><p:e xmlns:p="urn:p"><f xmlns=""/><n/></p:e></o>',
            id="inherited-default-copied-over-undeclaration",
        ),
    ],
)
def test_transform_prefixed_copy_keeps_source_default_namespace(source: str, result: str, expected: str) -> None:
    body = f'<xsl:template match="/">{result}</xsl:template>'
    assert _run(source, body, method="xml") == expected


def test_transform_prefixed_copy_keeps_expanded_names() -> None:
    body = '<xsl:template match="/"><o xmlns="urn:d"><xsl:copy-of select="/r/*"/></o></xsl:template>'
    output = turbohtml.parse_xml(_run(_PREFIXED_IN_NO_DEFAULT, body, method="xml"))
    names = [
        output.xpath(f"concat('{{', namespace-uri((//*)[{index}]), '}}', local-name((//*)[{index}]))")
        for index in (2, 3, 4)
    ]
    assert names == ["{urn:p}e", "{}f", "{urn:p}g"]
    assert output.xpath("count(/*/*/namespace::*)") == 2


def test_transform_copy_of_dropping_declarations_stays_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_redundant_declarations_copy, (500, 2000))


def _redundant_declarations_copy(depth: int) -> Callable[[], object]:
    declarations = 'xmlns="urn:s" xmlns:p="urn:p"'
    chain = f"<e {declarations}>" * depth
    leaves = f"<f {declarations}/>" * depth
    source = turbohtml.parse_xml(f"<r {declarations}>{chain}{leaves}{'</e>' * depth}</r>")
    body = f'<xsl:template match="/"><o {declarations}><xsl:copy-of select="/*"/></o></xsl:template>'
    return partial(Transform(_sheet(body, method="xml")), source)


@pytest.mark.parametrize("prefixes", [1, 10])
def test_transform_copy_of_fresh_prefix_per_level_stays_linear(prefixes: int, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(partial(_fresh_prefixes_copy, prefixes), (250, 1000))


def _fresh_prefixes_copy(prefixes: int, depth: int) -> Callable[[], object]:
    def declarations(level: int) -> str:
        return " ".join(f'xmlns:p{level}_{index}="urn:{level}"' for index in range(prefixes))

    chain = "".join(f"<e {declarations(level)}>" for level in range(depth))
    source = turbohtml.parse_xml(f"<r>{chain}{'</e>' * depth}</r>")
    body = '<xsl:template match="/"><o><xsl:copy-of select="/r/*"/></o></xsl:template>'
    return partial(Transform(_sheet(body, method="xml")), source)


def test_transform_copies_under_deep_wrappers_share_scope_answers(work_steps: WorkSteps) -> None:
    declarations = " ".join(f'xmlns:p{index}="urn:{index}"' for index in range(20))
    source = turbohtml.parse_xml(f"<r>{f'<e {declarations}/>' * 2000}</r>")
    work_steps.assert_within(partial(_wrapped_copies(300), source), partial(_wrapped_copies(1), source), factor=1.5)


def _wrapped_copies(depth: int) -> Transform:
    copies = '<xsl:for-each select="/r/e"><w><xsl:copy-of select="."/></w></xsl:for-each>'
    return Transform(
        _sheet(f'<xsl:template match="/">{"<d>" * depth}{copies}{"</d>" * depth}</xsl:template>', method="xml")
    )


_COPY_NAMESPACES_IDENTITY: Final[str] = (
    '<xsl:template match="*"><xsl:copy><xsl:copy-of select="namespace::*"/><xsl:copy-of select="@*"/>'
    "<xsl:apply-templates/></xsl:copy></xsl:template>"
)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            '<a:d xmlns:a="urn:a" xmlns:b="urn:b"><a:p a:x="1"><a:t>t</a:t></a:p><a:p/></a:d>',
            '<a:d xmlns:a="urn:a" xmlns:b="urn:b"><a:p a:x="1"><a:t>t</a:t></a:p><a:p/></a:d>',
            id="root-declarations-once",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><p:e xmlns:p="urn:q"><p:f/></p:e><p:e/></r>',
            '<r xmlns:p="urn:p"><p:e xmlns:p="urn:q"><p:f/></p:e><p:e/></r>',
            id="rebound-prefix",
        ),
        pytest.param(
            '<r xmlns="urn:d"><e><f xmlns="urn:e"><g/></f></e></r>',
            '<r xmlns="urn:d"><e><f xmlns="urn:e"><g/></f></e></r>',
            id="rebound-default",
        ),
        pytest.param(
            '<r xmlns="urn:d"><e xmlns=""><f/></e><e/></r>',
            '<r xmlns="urn:d"><e xmlns=""><f/></e><e/></r>',
            id="undeclared-default",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><e p:x="1" xmlns:p="urn:q"><p:f/></e></r>',
            '<r xmlns:p="urn:p"><e xmlns:p="urn:q" p:x="1"><p:f/></e></r>',
            id="rebound-attribute-prefix",
        ),
    ],
)
def test_transform_identity_copying_namespace_nodes_keeps_declarations(source: str, expected: str) -> None:
    assert _run(source, _COPY_NAMESPACES_IDENTITY, method="xml") == expected


def test_transform_identity_copying_namespace_nodes_stays_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_namespace_copying_identity, (100, 400))


def _namespace_copying_identity(paragraphs: int) -> Callable[[], object]:
    declarations = " ".join(f'xmlns:p{index}="urn:p{index}"' for index in range(30))
    body = '<p0:p p0:id="1"><p0:r><p0:t>text</p0:t></p0:r></p0:p>' * paragraphs
    source = turbohtml.parse_xml(f"<p0:d {declarations}><p0:b>{body}</p0:b></p0:d>")
    return partial(Transform(_sheet(_COPY_NAMESPACES_IDENTITY, method="xml")), source)


_LATE_NAMESPACE_SOURCE: Final[str] = (
    '<r xmlns:p="urn:A"><p:x p:a="1"/><g xmlns:p="urn:B" xmlns="urn:B"/><p:z xmlns:p="urn:A"/></r>'
)


@pytest.mark.parametrize(
    ("source", "result", "message"),
    [
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            '<o xmlns:p="urn:A"><xsl:element name="n"><xsl:copy-of select="/r/*[1]"/>'
            '<xsl:copy-of select="/r/*[2]/namespace::p"/></xsl:element></o>',
            "namespace node for prefix 'p'",
            id="after-copied-child-inheriting-binding",
        ),
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            '<o xmlns:p="urn:A"><xsl:element name="n"><xsl:copy-of select="/r/*[3]"/>'
            '<xsl:copy-of select="/r/*[2]/namespace::p"/></xsl:element></o>',
            "namespace node for prefix 'p'",
            id="after-copied-child-declaring-binding",
        ),
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            '<o xmlns:p="urn:A"><xsl:for-each select="r"><xsl:copy><xsl:copy-of select="*[1]"/>'
            '<xsl:for-each select="*[2]/namespace::p"><xsl:copy/></xsl:for-each></xsl:copy></xsl:for-each></o>',
            "namespace node for prefix 'p'",
            id="copied-by-xsl-copy",
        ),
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            '<o xmlns:p="urn:A"><xsl:element name="n"><p:y/><xsl:copy-of select="/r/*[2]/namespace::p"/>'
            "</xsl:element></o>",
            "namespace node for prefix 'p'",
            id="after-literal-child",
        ),
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            '<o xmlns:p="urn:A"><xsl:element name="n">t<xsl:copy-of select="/r/*[2]/namespace::p"/></xsl:element></o>',
            "namespace node for prefix 'p'",
            id="after-text",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"/>',
            '<o><x/><xsl:copy-of select="/*/namespace::*"/></o>',
            "namespace node for prefix 'xml'",
            id="unbound-prefix",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"/>',
            '<o>t<xsl:copy-of select="/*/namespace::p"/></o>',
            "namespace node for prefix 'p'",
            id="unbound-prefix-after-text",
        ),
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            '<o xmlns="urn:A"><xsl:element name="c:n" namespace="urn:C"><x/>'
            "<xsl:copy-of select=\"/r/*[2]/namespace::*[name() = '']\"/></xsl:element></o>",
            "the default namespace node",
            id="default-after-child",
        ),
        pytest.param(
            '<r xmlns="urn:d"/>',
            '<q:o xmlns:q="urn:q"><x/><xsl:copy-of select="/*/namespace::*"/></q:o>',
            "namespace node for prefix 'xml'",
            id="default-after-unbound-child",
        ),
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            '<o xmlns:p="urn:B"><xsl:element name="n"><p:y/><xsl:copy-of select="/r/*[2]/namespace::p"/>'
            "</xsl:element></o>",
            "namespace node for prefix 'p'",
            id="same-binding-in-scope",
        ),
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            "<n><y/><xsl:copy-of select=\"/r/namespace::*[name() = 'xml']\"/></n>",
            "namespace node for prefix 'xml'",
            id="xml-namespace",
        ),
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            '<p:n xmlns:p="urn:X"><y/><xsl:copy-of select="/r/namespace::p"/></p:n>',
            "namespace node for prefix 'p'",
            id="prefix-the-element-uses",
        ),
        pytest.param(
            _LATE_NAMESPACE_SOURCE,
            "<n><y/><xsl:copy-of select=\"/r/*[2]/namespace::*[name() = '']\"/></n>",
            "the default namespace node",
            id="default-on-element-in-no-namespace",
        ),
        pytest.param(
            '<s><c0 xmlns:p="urn:A" p:b="2"/><c3><k xmlns:p="urn:C"/></c3></s>',
            '<m><xsl:copy-of select="/s/c3/k/namespace::p | /s/c0"/></m>',
            "namespace node for prefix 'p'",
            id="after-earlier-element-of-the-same-set",
        ),
    ],
)
def test_transform_namespace_node_after_children_raises(source: str, result: str, message: str) -> None:
    body = f'<xsl:template match="/">{result}</xsl:template>'
    with pytest.raises(ValueError, match=f"{message} must be added before any child nodes"):
        _run(source, body, method="xml")


def test_transform_namespace_nodes_have_distinct_ids() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="/*/*/namespace::*">'
        "<xsl:value-of select=\"concat(name(), '=', ., ' ', generate-id() = generate-id(..), ';')\"/>"
        "</xsl:for-each>"
        '<xsl:value-of select="count(/*/*/namespace::*[generate-id() = generate-id(/*/*/namespace::p)])"/>'
        "</xsl:template>"
    )
    source = '<a xmlns="urn:d" xmlns:p="urn:p"><b xmlns:p="urn:q"/></a>'
    assert _run(source, body) == "xml=http://www.w3.org/XML/1998/namespace false;p=urn:q false;=urn:d false;1"


def test_transform_namespace_axis_copy_at_root_is_dropped() -> None:
    body = '<xsl:template match="/"><xsl:copy-of select="//a/namespace::*"/>done</xsl:template>'
    assert _run("<a/>", body) == "done"


def test_transform_namespace_axis_default_children_are_empty() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//a/namespace::*">'
        "<xsl:apply-templates/></xsl:for-each>done</xsl:template>"
    )
    assert _run("<a/>", body) == "done"


def test_transform_namespace_axis_number_counts_namespace() -> None:
    body = '<xsl:template match="/"><xsl:for-each select="//a/namespace::*"><xsl:number/></xsl:for-each></xsl:template>'
    assert _run("<a/>", body) == "1"


def test_transform_namespace_axis_walks_deep_tree_linearly(work_steps: WorkSteps) -> None:
    stylesheet = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/>'
        '<xsl:template match="*"><xsl:apply-templates select="namespace::*|@*|*"/></xsl:template>'
        '<xsl:template match="@*|text()"/>'
        "</xsl:stylesheet>"
    )

    def build(depth: int) -> Callable[[], str]:
        return partial(transform, stylesheet, parse_xml(f"{'<a>' * depth}{'</a>' * depth}"))

    work_steps.assert_linear(build, (10, 40))


@pytest.mark.parametrize("root", ["volume", "xml:volume"])
def test_transform_number_from_starts_index_before_current_node(root: str) -> None:
    source = f"<{root}><chapter><figure/><figure/></chapter><appendix><figure/></appendix></{root}>"
    body = (
        '<xsl:template match="/"><xsl:for-each select="//appendix/figure">'
        '<xsl:number level="any" from="book/appendix"/>'
        "</xsl:for-each></xsl:template>"
    )
    assert _run(source, body) == "3"


@pytest.mark.parametrize("root", ["r", "xml:r"])
@pytest.mark.parametrize(
    ("level", "from_pattern"),
    [
        pytest.param("any", "q/b", id="parent-step"),
        pytest.param("single", "q/b[current()]", id="current-single"),
        pytest.param("any", "q/b[current()]", id="current-any"),
        pytest.param("multiple", "q/b[current()]", id="current-multiple"),
    ],
)
def test_transform_number_from_keeps_default_name_index_complete(root: str, level: str, from_pattern: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="/*/b[3]">'
        f'<xsl:number level="{level}" from="{from_pattern}"/>'
        "</xsl:for-each></xsl:template>"
    )
    assert _run(f"<{root}><b/><b/><b/></{root}>", body) == "3"


@pytest.mark.parametrize("root", ["r", "xml:r"])
@pytest.mark.parametrize("level", ["single", "any", "multiple"])
def test_transform_number_from_key_keeps_default_name_index_complete(root: str, level: str) -> None:
    body = (
        '<xsl:key name="k" match="/xml:r[self::node()]" use="\'x\'"/>'
        '<xsl:template match="/"><xsl:for-each select="/*/b[3]">'
        f"<xsl:number level=\"{level}\" from=\"*[key('k', 'no')]\"/>"
        "</xsl:for-each></xsl:template>"
    )
    assert _run(f"<{root}><b/><b/><b/></{root}>", body) == "3"


@pytest.mark.parametrize(
    ("match", "use", "wanted", "source", "expected"),
    [
        pytest.param(
            "p | q | @*", "@lang", "'en'", '<doc><p dir="ltr" lang="en"/><q/></doc>', "p,", id="direct-attribute"
        ),
        pytest.param("p | @*", "text()", "'v'", "<doc><p>v</p></doc>", "p,", id="text-nodes"),
        pytest.param("doc/namespace::* | doc", "'x'", "'x'", "<doc/>", "doc,xml,", id="namespace-nodes"),
    ],
)
def test_transform_key_over_elements_and_attributes(
    match: str, use: str, wanted: str, source: str, expected: str
) -> None:
    body = (
        f'<xsl:key name="k" match="{match}" use="{use}"/>'
        f'<xsl:template match="/"><xsl:for-each select="key(\'k\', {wanted})"><xsl:value-of select="name()"/>,'
        "</xsl:for-each></xsl:template>"
    )
    assert _run(source, body) == expected


@pytest.mark.parametrize(
    ("use", "expected"),
    [
        pytest.param("@lang", "p,", id="direct-attribute"),
        pytest.param(".", "hidden,lang,", id="attribute-nodes"),
    ],
)
def test_transform_key_over_attributes_without_value(use: str, expected: str) -> None:
    body = (
        f'<xsl:key name="k" match="p | @*" use="{use}"/>'
        '<xsl:template match="/"><xsl:for-each select="key(\'k\', \'\')"><xsl:value-of select="name()"/>,'
        "</xsl:for-each></xsl:template>"
    )
    assert str(Transform(_sheet(body))(turbohtml.parse("<p hidden lang>x</p>"))) == expected


def test_transform_key_over_attributes_use_error() -> None:
    body = (
        '<xsl:key name="k" match="@*" use="nope()"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'x'))\"/></xsl:template>"
    )
    with pytest.raises(ValueError, match="unknown function"):
        _run('<doc a="1"/>', body)


def test_transform_generate_id_empty_for_empty_node_set() -> None:
    body = '<xsl:template match="/">[<xsl:value-of select="generate-id(//missing)"/>]</xsl:template>'
    assert _run("<r/>", body) == "[]"


@pytest.mark.parametrize(
    ("prop", "expected"),
    [
        pytest.param("xsl:version", "1", id="version"),
        pytest.param("xsl:vendor", "turbohtml", id="vendor"),
        pytest.param("xsl:vendor-url", "https://github.com/tox-dev/turbohtml", id="vendor-url"),
        pytest.param("other", "", id="unknown"),
    ],
)
def test_transform_system_property(prop: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:value-of select="system-property(\'{prop}\')"/></xsl:template>'
    assert _run("<r/>", body) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [pytest.param("key", "true", id="known"), pytest.param("nope", "false", id="unknown")],
)
def test_transform_function_available(name: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:value-of select="function-available(\'{name}\')"/></xsl:template>'
    assert _run("<r/>", body) == expected


def test_transform_document_and_unparsed_entity_uri_are_empty() -> None:
    body = (
        '<xsl:template match="/">[<xsl:value-of select="count(document(\'x\'))"/>'
        "<xsl:value-of select=\"unparsed-entity-uri('e')\"/>]</xsl:template>"
    )
    assert _run("<r/>", body) == "[0]"


def test_transform_custom_xslt_prefix() -> None:
    body = '<t:template match="/">ok</t:template>'
    assert _run("<r/>", body, prefix="t") == "ok"


def test_transform_default_xslt_namespace() -> None:
    sheet = turbohtml.parse_xml(
        '<stylesheet version="1.0" xmlns="http://www.w3.org/1999/XSL/Transform">'
        '<output method="text"/><template match="/"><value-of select="\'ok\'"/></template></stylesheet>'
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == "ok"


def test_transform_default_namespace_template_param() -> None:
    sheet = turbohtml.parse_xml(
        '<stylesheet version="1.0" xmlns="http://www.w3.org/1999/XSL/Transform">'
        '<output method="text"/><template match="/"><param name="value" select="\'ok\'"/>'
        '<value-of select="$value"/></template></stylesheet>'
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == "ok"


def test_transform_default_namespace_sort() -> None:
    sheet = turbohtml.parse_xml(
        '<stylesheet version="1.0" xmlns="http://www.w3.org/1999/XSL/Transform"><output method="text"/>'
        '<template match="/"><for-each select="r/n"><sort select="." data-type="number" order="descending"/>'
        '<value-of select="."/></for-each></template></stylesheet>'
    )
    assert transform(sheet, turbohtml.parse_xml("<r><n>1</n><n>2</n></r>")) == "21"


def test_transform_descendant_xslt_prefix_binding() -> None:
    body = (
        '<xsl:template match="/"><t:value-of xmlns:t="http://www.w3.org/1999/XSL/Transform" '
        "select=\"'ok'\"/></xsl:template>"
    )
    assert _run("<r/>", body) == "ok"


def test_transform_rebound_xslt_prefix_is_literal() -> None:
    body = (
        '<xsl:template match="/"><out xmlns:xsl="urn:literal"><xsl:value-of select="\'wrong\'"/></out></xsl:template>'
    )
    assert "<xsl:value-of" in _run("<r/>", body, method="xml")


def test_transform_compile_restores_xslt_prefix_after_rebinding_element() -> None:
    literal = '<out xmlns:xsl="urn:literal"><xsl:value-of select="1 +"/></out>'
    assert "<xsl:value-of" in _run("<r/>", _match_root(literal), method="xml")
    with pytest.raises(ValueError, match="bad value-of select"):
        Transform(_sheet(_match_root(f'{literal}<xsl:value-of select="1 +"/>')))


def _match_root(body: str) -> str:
    return f'<xsl:template match="/">{body}</xsl:template>'


def test_transform_choose_with_text_children_under_rebound_xsl_prefix() -> None:
    body = (
        '<xsl:template match="/"><xsl:choose>\n<xsl:when test="false()">no</xsl:when>\n'
        '<xsl:otherwise>yes</xsl:otherwise>\n</xsl:choose><out xmlns:xsl="urn:literal"/></xsl:template>'
    )
    assert _run("<r/>", body) == "yes"


def test_transform_compile_resolves_attribute_prefix_per_element() -> None:
    directive = '<out xmlns:t="http://www.w3.org/1999/XSL/Transform" t:note="{1 +}"/>'
    assert _collapse(_run("<r/>", _match_root(directive), method="xml")) == "<out/>"
    literal = '<out xmlns:t="urn:literal" t:note="{1 +}"/>'
    with pytest.raises(ValueError, match="bad expression in attribute value template"):
        Transform(_sheet(_match_root(f"{directive}{literal}")))


_REBOUND_XSLT_PREFIX: Final[str] = '<z xmlns:xsl="urn:other"/>'


def test_transform_compile_sibling_default_namespace_does_not_reach_later_elements() -> None:
    body = _REBOUND_XSLT_PREFIX + _match_root('<p xmlns="urn:x"/><a>x</a>')
    assert _collapse(_run("<r/>", body, method="xml")) == '<p xmlns="urn:x"/><a>x</a>'


def test_transform_compile_keeps_wide_prefix_literal() -> None:
    literal = '<Ā:out xmlns:Ā="urn:literal" note="{1 +}"/>'
    with pytest.raises(ValueError, match="bad expression in attribute value template"):
        Transform(_sheet(_REBOUND_XSLT_PREFIX + _match_root(literal)))


@pytest.mark.parametrize(
    "declare",
    [
        pytest.param("", id="root-prefix"),
        pytest.param(' xmlns:t="http://www.w3.org/1999/XSL/Transform"', id="descendant-prefix"),
    ],
)
def test_transform_compile_resolves_deeply_nested_elements(declare: str) -> None:
    depth = 20_000
    opened, closed = f"<a{declare}>{'<a>' * depth}", f"{'</a>' * depth}</a>"
    Transform(_sheet(_match_root(opened + closed)))
    broken = '<xsl:value-of select="1 +"/>'
    with pytest.raises(ValueError, match="bad value-of select"):
        Transform(_sheet(_match_root(opened + broken + closed)))


def test_transform_compile_nested_elements_stays_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda depth: partial(Transform, _sheet(_match_root("<a>" * depth + "</a>" * depth)), allow_imports=False),
        (500, 2_000),
    )


def test_transform_compile_below_many_attributes_stays_linear(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], object]:
        attributes = "".join(f' a{index}=""' for index in range(count))
        body = _match_root(f"<a{attributes}>{'<b/>' * (5 * count)}</a>")
        return partial(Transform, _sheet(body), allow_imports=False)

    work_steps.assert_linear(build, (400, 1_600))


def test_transform_compile_top_level_children_stays_linear_under_rebinding(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], object]:
        attributes = "".join(f' a{index}=""' for index in range(count))
        templates = "".join(f'<xsl:template name="t{index}"/>' for index in range(count))
        sheet = parse_xml(
            f'<xsl:stylesheet version="1.0"{attributes} xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            f'{templates}<z xmlns:xsl="urn:other"/></xsl:stylesheet>'
        )
        return partial(Transform, sheet, allow_imports=False)

    work_steps.assert_linear(build, (500, 2_000))


def test_transform_import_classification_stays_linear(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], object]:
        attributes = "".join(f' a{index}=""' for index in range(count))
        imports = '<q:import href="x.xsl"/>' * count
        sheet = parse_xml(
            f'<xsl:stylesheet version="1.0"{attributes} xmlns:xsl="http://www.w3.org/1999/XSL/Transform"'
            f' xmlns:q="urn:q">{imports}</xsl:stylesheet>'
        )
        return partial(Transform, sheet, allow_imports=False)

    work_steps.assert_linear(build, (500, 2_000))


def test_transform_import_inside_a_wrapper_uses_the_declared_prefix() -> None:
    wrapper = parse_xml(
        '<w xmlns:x="http://www.w3.org/1999/XSL/Transform">'
        '<x:stylesheet version="1.0"><x:import href="a.xsl"/></x:stylesheet></w>'
    ).root
    assert isinstance(wrapper, Element)
    with pytest.raises(ValueError, match="xsl:import is disabled"):
        Transform(wrapper.children[0], allow_imports=False)


def test_transform_instantiation_under_rebinding_stays_linear(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], object]:
        attributes = "".join(f' a{index}=""' for index in range(count))
        children = '<xsl:value-of select="1"/>' * count
        stylesheet = Transform(_sheet(_match_root(f'<out{attributes}><z xmlns:xsl="urn:other"/>{children}</out>')))
        return partial(stylesheet, parse_xml("<r/>"))

    work_steps.assert_linear(build, (500, 2_000))


def test_transform_literal_attributes_under_rebinding_stays_linear(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], object]:
        attributes = "".join(f' q:a{index}=""' for index in range(count))
        body = _match_root(f'<out{attributes} xmlns:q="urn:q"><z xmlns:xsl="urn:other"/></out>')
        return partial(Transform(_sheet(body)), parse_xml("<r/>"))

    work_steps.assert_linear(build, (500, 2_000))


def test_transform_unqualified_import_is_literal() -> None:
    body = '<import/><xsl:template match="/">ok</xsl:template>'
    assert _run("<r/>", body) == "ok"


def test_transform_conflict_resolution_prefers_specific_pattern() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="*">generic</xsl:template>'
        '<xsl:template match="special">specific</xsl:template>'
    )
    assert _run("<r><special/></r>", body) == "specific"


def test_transform_conflict_resolution_explicit_priority_wins() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/x"/></xsl:template>'
        '<xsl:template match="x" priority="2">high</xsl:template>'
        '<xsl:template match="x" priority="1">low</xsl:template>'
    )
    assert _run("<r><x/></r>", body) == "high"


def test_transform_conflict_resolution_document_order_breaks_ties() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/x"/></xsl:template>'
        '<xsl:template match="x">first</xsl:template>'
        '<xsl:template match="x">second</xsl:template>'
    )
    assert _run("<r><x/></r>", body) == "second"


def test_transform_union_pattern_matches_each_alternative() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="a|b">hit</xsl:template>'
    )
    assert _run("<r><a/><b/><c/></r>", body) == "hithit"


@pytest.mark.parametrize(
    ("templates", "expected"),
    [
        pytest.param((("*", ' priority="0"', "wild"), ("x", "", "named")), "named", id="name-later-same-priority"),
        pytest.param((("x", "", "named"), ("*", ' priority="0"', "wild")), "wild", id="wildcard-later-same-priority"),
        pytest.param((("x", ' priority="1"', "named"), ("*", "", "wild")), "named", id="name-higher-priority"),
        pytest.param((("x", "", "named"), ("*", ' priority="1"', "wild")), "wild", id="wildcard-higher-priority"),
        pytest.param((("node()", "", "any"), ("x", "", "named")), "named", id="node-test-under-name"),
        pytest.param((("x", "", "named"), ("node()", "", "any")), "named", id="node-test-after-name"),
        pytest.param(
            (("x", "", "named"), ("x[last()]", ' priority="1"', "last")), "last", id="function-predicate-wins"
        ),
        pytest.param(
            (("x", "", "named"), ("x[position() = 2]", ' priority="1"', "second")),
            "named",
            id="function-predicate-misses",
        ),
    ],
)
def test_transform_conflict_resolution_across_name_and_wildcard_rules(
    templates: tuple[tuple[str, str, str], ...], expected: str
) -> None:
    rules = "".join(
        f'<xsl:template match="{pattern}"{priority}>{text}</xsl:template>' for pattern, priority, text in templates
    )
    body = f'<xsl:template match="/"><xsl:apply-templates select="r/x"/></xsl:template>{rules}'
    assert _run("<r><x/></r>", body) == expected


def test_transform_union_alternative_competes_with_wildcard_by_position() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="*">generic</xsl:template>'
        '<xsl:template match="a|b">hit</xsl:template>'
    )
    assert _run("<r><a/><b/><c/></r>", body) == "hithitgeneric"


def test_transform_prefixed_name_rules_match_only_their_namespace() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="p:x">P</xsl:template>'
        '<xsl:template match="q:x">Q</xsl:template>'
        '<xsl:template match="x">N</xsl:template>'
    )
    sheet = _sheet(body, declare='xmlns:p="urn:p" xmlns:q="urn:q"')
    source = turbohtml.parse_xml('<r xmlns:p="urn:p" xmlns:q="urn:q"><q:x/><p:x/><x/></r>')
    assert Transform(sheet)(source) == "QPN"


_NS_WILDCARD_SOURCE: Final[str] = '<r xmlns:n="urn:n" xmlns:m="urn:m"><n:a n:x="1" m:y="2"/><m:b/><n:c/></r>'


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:value-of select="count(//n:*)"/>,'
            '<xsl:value-of select="count(//@n:*)"/></xsl:template>',
            "2,1",
            id="select",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
            '<xsl:template match="*">*</xsl:template><xsl:template match="n:*">n</xsl:template>',
            "n*n",
            id="beats-the-wildcard",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
            '<xsl:template match="n:a">a</xsl:template><xsl:template match="n:*">n</xsl:template>',
            "an",
            id="loses-to-a-name",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
            '<xsl:template match="child::n:*">n</xsl:template><xsl:template match="child::*">*</xsl:template>',
            "n*n",
            id="axis-forms",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="r/n:a/@*"/></xsl:template>'
            '<xsl:template match="@*">*</xsl:template><xsl:template match="@n:*">n</xsl:template>',
            "n*",
            id="attribute-pattern",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
            '<xsl:template match="*">*</xsl:template><xsl:template match="r/n:*">n</xsl:template>',
            "n*n",
            id="path-pattern",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="r/*"><xsl:number count="n:*"/>;</xsl:for-each>'
            "</xsl:template>",
            "1;;2;",
            id="number-count",
        ),
        pytest.param(
            '<xsl:key name="k" match="n:*" use="1"/>'
            '<xsl:template match="/"><xsl:value-of select="count(key(\'k\', 1))"/></xsl:template>',
            "2",
            id="key",
        ),
    ],
)
def test_transform_namespace_wildcard(body: str, expected: str) -> None:
    sheet: Final[turbohtml.Document] = _sheet(body, declare='xmlns:n="urn:n"')
    assert Transform(sheet)(turbohtml.parse_xml(_NS_WILDCARD_SOURCE)) == expected


def test_transform_namespace_wildcard_with_an_unbound_prefix_raises() -> None:
    sheet: Final[turbohtml.Document] = _sheet('<xsl:template match="p:*">x</xsl:template>')
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        Transform(sheet)(turbohtml.parse_xml(_NS_WILDCARD_SOURCE))


@pytest.mark.parametrize(
    ("moded", "expected"),
    [
        pytest.param(
            '<xsl:template match="*" mode="m" priority="0">S</xsl:template>'
            '<xsl:template match="x" mode="m">M</xsl:template>',
            "M",
            id="name-after-wildcard",
        ),
        pytest.param(
            '<xsl:template match="x" mode="m">M</xsl:template>'
            '<xsl:template match="*" mode="m" priority="0">S</xsl:template>',
            "S",
            id="wildcard-after-name",
        ),
    ],
)
def test_transform_mode_keeps_its_own_winner_beside_the_default_mode(moded: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/x"/>|'
        '<xsl:apply-templates select="r/x" mode="m"/>|<xsl:apply-templates select="r/x" mode="n"/></xsl:template>'
        '<xsl:template match="x">D</xsl:template>'
        f"{moded}"
        '<xsl:template match="*" mode="n">N</xsl:template>'
    )
    assert _run("<r><x/></r>", body) == f"D|{expected}|N"


def test_transform_attribute_and_text_rules_beside_name_rules() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//x|//text()|//@id"/></xsl:template>'
        '<xsl:template match="x">E</xsl:template>'
        '<xsl:template match="@id">A</xsl:template>'
        '<xsl:template match="text()">T</xsl:template>'
    )
    assert _run('<r><x id="1">t</x></r>', body) == "EAT"


def test_transform_key_pattern_rule_beside_name_rule() -> None:
    body = (
        '<xsl:key name="k" match="x" use="@id"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="x">N</xsl:template>'
        "<xsl:template match=\"key('k', '1')\" priority=\"1\">K</xsl:template>"
    )
    assert _run('<r><x id="1"/><x id="2"/></r>', body) == "KN"


@pytest.mark.parametrize("count", [pytest.param(3, id="wildcard-chain"), pytest.param(40, id="name-chains")])
def test_transform_element_rules_pick_the_rule_of_their_name(count: int) -> None:
    named = "".join(f'<xsl:template match="n{index}">{index},</xsl:template>' for index in range(count))
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        f'{named}<xsl:template match="*" priority="-1">?</xsl:template>'
    )
    elements = "".join(f"<n{index}/>" for index in range(count))
    expected = "".join(f"{index}," for index in range(count))
    assert _run(f"<r>{elements}<z/></r>", body) == f"{expected}?"


def test_transform_element_rules_sharing_a_name_home_still_match_by_name() -> None:
    # These names share one str_hash home, so forty rules spend the first fill's walk budget and the index rehashes.
    shared_home_names: tuple[str, ...] = (
        "w40",
        "w233",
        "w242",
        "w439",
        "w523",
        "w552",
        "w721",
        "w790",
        "w822",
        "w853",
        "w884",
        "w1014",
        "w1199",
        "w1205",
        "w1256",
        "w1524",
        "w1582",
        "w1689",
        "w1825",
        "w1876",
        "w1887",
        "w2002",
        "w2073",
        "w2118",
        "w2309",
        "w2419",
        "w2532",
        "w2543",
        "w2594",
        "w2671",
        "w2851",
        "w3027",
        "w3085",
        "w3250",
        "w3526",
        "w3575",
        "w3760",
        "w3870",
        "w4215",
        "w4246",
    )
    named = "".join(
        f'<xsl:template match="{name}">{index},</xsl:template>' for index, name in enumerate(shared_home_names)
    )
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        f'{named}<xsl:template match="*" priority="-1">?</xsl:template>'
    )
    elements = "".join(f"<{name}/>" for name in reversed(shared_home_names))
    expected = "".join(f"{index}," for index in reversed(range(len(shared_home_names))))
    assert _run(f"<r>{elements}<z/></r>", body) == f"{expected}?"


@pytest.mark.parametrize(
    "source", [pytest.param("<r><x/></r>", id="name-matches"), pytest.param("<r><b/></r>", id="name-misses")]
)
def test_transform_unused_undeclared_prefix_rule_still_raises(source: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="x">x</xsl:template>'
        '<xsl:template match="zz:x">z</xsl:template>'
    )
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        _run(source, body)


@pytest.mark.parametrize("count", [pytest.param(15, id="fifteen-rules"), pytest.param(16, id="sixteen-rules")])
def test_transform_undeclared_prefix_rule_raises_on_html_source_beside_named_rules(count: int) -> None:
    padding = "".join(f'<xsl:template match="zz{index}"/>' for index in range(count - 1))
    sheet = _sheet(f'{padding}<xsl:template match="p:a">A</xsl:template>')
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        Transform(sheet)(turbohtml.parse("<p>x</p>"))


@pytest.mark.parametrize("pattern", [pytest.param("zzz[p:b]", id="predicate"), pytest.param("zzz/p:b", id="path")])
def test_transform_undeclared_prefix_step_under_a_name_raises_on_html_source(pattern: str) -> None:
    padding = "".join(f'<xsl:template match="zz{index}"/>' for index in range(20))
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/x"/></xsl:template>'
        f'{padding}<xsl:template match="{pattern}">Z</xsl:template><xsl:template match="x">X</xsl:template>'
    )
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        Transform(_sheet(body))(turbohtml.parse("<r><x/><zzz/></r>"))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
            '<xsl:template match="s:circle">C</xsl:template><xsl:template match="m:mi">M</xsl:template>'
            '<xsl:template match="*"/>',
            "CM",
            id="match-svg-and-mathml",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="//@*"/></xsl:template>'
            '<xsl:template match="@x:href">[<xsl:value-of select="."/>]</xsl:template><xsl:template match="@*"/>',
            "[#t]",
            id="match-adjusted-xlink-attribute",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:value-of select="//@x:href"/></xsl:template>',
            "#t",
            id="select-adjusted-xlink-attribute",
        ),
        pytest.param(
            '<xsl:key name="k" match="s:circle" use="@r"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', '1'))\"/></xsl:template>",
            "1",
            id="key",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//*[local-name() = \'circle\']">'
            '<xsl:number level="any" count="s:circle" from="s:svg"/></xsl:for-each></xsl:template>',
            "1",
            id="number-walking-back",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
            '<xsl:template match="h:p">P</xsl:template><xsl:template match="*"/>',
            "P",
            id="xhtml-matches-html-element",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:value-of select="count(//h:p)"/></xsl:template>',
            "1",
            id="xhtml-selects-html-element",
        ),
    ],
)
def test_transform_stylesheet_prefixes_resolve_on_html_source(body: str, expected: str) -> None:
    # XSLT 1.0 section 5.2: a pattern's prefixes take the namespaces in scope on the instruction, whatever the source
    declare = f'xmlns:s="{_SVG_URI}" xmlns:m="{_MATHML_URI}" xmlns:x="{_XLINK_URI}" xmlns:h="{_XHTML}"'
    page = turbohtml.parse(
        '<div><svg><circle r="1"/><a xlink:href="#t"/></svg><math><mi>x</mi></math><p xlink:href="h">t</p></div>'
    )
    assert Transform(_sheet(body, declare=declare))(page) == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('<div id="d"><a>a</a><svg><a>s</a></svg><a>b</a></div>', id="plain"),
        # an HTML parse keeps xmlns attributes as ordinary ones, which declare nothing
        pytest.param('<div id="d" xmlns:q="urn:q"><a>a</a><svg><a>s</a></svg><a>b</a></div>', id="xmlns-attribute"),
    ],
)
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
            '<xsl:template match="h:a">[<xsl:value-of select="."/>]</xsl:template><xsl:template match="*"/>',
            "[a][b]",
            id="match",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
            '<xsl:template match="a">[<xsl:value-of select="."/>]</xsl:template><xsl:template match="*"/>',
            "[a][s][b]",
            id="unprefixed-match-unchanged",
        ),
        pytest.param(
            '<xsl:key name="k" match="h:a" use="."/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'b'))\"/></xsl:template>",
            "1",
            id="key",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//h:a">'
            '<xsl:number level="any" count="h:a" from="h:div"/>,</xsl:for-each></xsl:template>',
            "1,2,",
            id="number-count-from",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:value-of select="count(//h:*[namespace-uri() = $x])"/></xsl:template>'
            '<xsl:variable name="x" select="\'http://www.w3.org/1999/xhtml\'"/>',
            "6",
            id="namespace-uri",
        ),
    ],
)
def test_transform_xhtml_prefix_selects_html_elements(source: str, body: str, expected: str) -> None:
    # HTML and DOM put an HTML document's HTML elements in the XHTML namespace; the svg's a is SVG
    sheet = _sheet(body, declare=f'xmlns:h="{_XHTML}"')
    assert Transform(sheet)(turbohtml.parse(source)) == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("<r><p/></r>", id="no-declarations"),
        pytest.param('<r xmlns:q="urn:q"><p/></r>', id="with-declarations"),
    ],
)
def test_transform_xhtml_prefix_matches_no_element_of_an_xml_source(source: str) -> None:
    body = (
        '<xsl:key name="k" match="h:p" use="1"/><xsl:template match="/"><xsl:apply-templates select="//*"/>'
        '<xsl:value-of select="count(//h:p)"/><xsl:value-of select="count(key(\'k\', 1))"/></xsl:template>'
        '<xsl:template match="h:p">P</xsl:template><xsl:template match="*"/>'
    )
    assert Transform(_sheet(body, declare=f'xmlns:h="{_XHTML}"'))(turbohtml.parse_xml(source)) == "00"


_SPACE_DECLARE: Final[str] = (
    'xmlns:h="http://www.w3.org/1999/xhtml" xmlns:s="http://www.w3.org/2000/svg" '
    'xmlns:m="http://www.w3.org/1998/Math/MathML" xmlns:b="urn:a" xmlns:x="urn:x" xmlns:o="urn:other"'
)


@pytest.mark.parametrize(
    ("spaces", "expected"),
    [
        pytest.param('<xsl:strip-space elements="div"/>', "0|2|2", id="unprefixed-html"),
        pytest.param('<xsl:strip-space elements="DIV"/>', "2|2|2", id="unprefixed-keeps-case"),
        pytest.param('<xsl:strip-space elements="h:div"/>', "0|2|2", id="xhtml-html"),
        pytest.param('<xsl:strip-space elements="h:*"/>', "0|2|2", id="xhtml-wildcard-skips-foreign"),
        pytest.param('<xsl:strip-space elements="s:div"/>', "2|2|2", id="svg-prefix-skips-html"),
        pytest.param('<xsl:strip-space elements="o:div"/>', "2|2|2", id="other-uri-skips-html"),
        pytest.param('<xsl:strip-space elements="xml:div"/>', "2|2|2", id="xml-prefix-skips-html"),
        pytest.param('<xsl:strip-space elements="g"/>', "2|0|2", id="unprefixed-svg"),
        pytest.param('<xsl:strip-space elements="s:g"/>', "2|0|2", id="svg-prefix-svg"),
        pytest.param('<xsl:strip-space elements="h:g"/>', "2|2|2", id="xhtml-skips-svg"),
        pytest.param('<xsl:strip-space elements="m:*"/>', "2|2|0", id="mathml-wildcard"),
        pytest.param('<xsl:strip-space elements="*"/><xsl:preserve-space elements="h:div"/>', "2|0|0", id="preserve"),
    ],
)
def test_transform_strip_space_name_tests_on_html_source(spaces: str, expected: str) -> None:
    # XSLT 1.0 3.4 lists NameTests, matched as a template's; HTML elements are in the XHTML namespace
    body = (
        f'{spaces}<xsl:template match="/"><xsl:value-of select="count(//div/text())"/>|'
        '<xsl:value-of select="count(//s:g/text())"/>|<xsl:value-of select="count(//m:mi/text())"/></xsl:template>'
    )
    source = turbohtml.parse("<div> <b>x</b> <svg><g> <a/> </g></svg><math><mi> <b></b> </mi></math></div>")
    assert Transform(_sheet(body, declare=_SPACE_DECLARE))(source) == expected


@pytest.mark.parametrize(
    ("elements", "expected"),
    [
        pytest.param("h:*", "0|0", id="xhtml-wildcard"),
        pytest.param("x:*", "2|2", id="xml-prefix-of-moved-element"),
    ],
)
def test_transform_strip_space_on_html_source_holding_xml_declarations(elements: str, expected: str) -> None:
    # an element moved from an XML parse is an HTML element of the HTML tree, as XPath reports it
    source = turbohtml.parse("<div> <b>x</b> </div>")
    div = source.select_one("div")
    moved = turbohtml.parse_xml('<x:e xmlns:x="urn:x" k="1"> <i/> </x:e>').root
    assert div is not None
    assert moved is not None
    div.append(moved)
    body = (
        f'<xsl:strip-space elements="{elements}"/><xsl:template match="/">'
        '<xsl:value-of select="count(//div/text())"/>|<xsl:value-of select="count(//*[@k]/text())"/></xsl:template>'
    )
    assert Transform(_sheet(body, declare=_SPACE_DECLARE))(source) == expected


@pytest.mark.parametrize(
    ("source", "elements", "expected"),
    [
        pytest.param('<r xmlns="urn:x"><p> <i/> </p></r>', "p", "2", id="unprefixed-skips-default-namespace"),
        pytest.param('<r xmlns="urn:x"><p> <i/> </p></r>', "x:p", "0", id="prefix-matches-default-namespace"),
        pytest.param('<r xmlns:a="urn:a"><a:p> <i/> </a:p></r>', "b:p", "0", id="other-prefix-same-uri"),
        pytest.param('<r xmlns:a="urn:a"><a:p> <i/> </a:p></r>', "b:*", "0", id="other-prefix-wildcard"),
        pytest.param('<r xmlns:o="urn:a"><o:p> <i/> </o:p></r>', "o:p", "2", id="same-prefix-other-uri"),
        pytest.param('<r xmlns:o="urn:a"><o:p> <i/> </o:p></r>', "o:*", "2", id="same-prefix-other-uri-wildcard"),
        pytest.param("<r><p> <i/> </p></r>", "p", "0", id="no-namespace"),
        pytest.param("<r><p> <i/> </p></r>", "h:p", "2", id="xhtml-skips-no-namespace"),
        pytest.param('<r xmlns:a="urn:a"><a:p> <i/> </a:p></r>', "*", "0", id="wildcard-with-declarations"),
    ],
)
def test_transform_strip_space_name_tests_on_xml_source(source: str, elements: str, expected: str) -> None:
    body = (
        f'<xsl:strip-space elements="{elements}"/>'
        '<xsl:template match="/"><xsl:value-of select="count(/*/*/text())"/></xsl:template>'
    )
    assert Transform(_sheet(body, declare=_SPACE_DECLARE))(turbohtml.parse_xml(source)) == expected


@pytest.mark.parametrize(
    ("elements", "expected"),
    [
        pytest.param("g", "2", id="unprefixed-skips-svg"),
        pytest.param("s:*", "0", id="svg-wildcard"),
    ],
)
def test_transform_strip_space_svg_element_moved_into_xml_source(elements: str, expected: str) -> None:
    # an XML pattern's unprefixed name test matches only elements in no namespace
    source = turbohtml.parse_xml("<r/>")
    svg_g = turbohtml.parse("<svg><g> <a></a> </g></svg>").select_one("g")
    assert source.root is not None
    assert svg_g is not None
    source.root.append(svg_g)
    body = (
        f'<xsl:strip-space elements="{elements}"/>'
        '<xsl:template match="/"><xsl:value-of select="count(/r/*/text())"/></xsl:template>'
    )
    assert Transform(_sheet(body, declare=_SPACE_DECLARE))(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(turbohtml.parse_xml("<r><p> <i/> </p></r>"), id="xml"),
        pytest.param(turbohtml.parse("<p> <i></i> </p>"), id="html"),
    ],
)
def test_transform_strip_space_undeclared_prefix_raises(source: turbohtml.Node) -> None:
    body = '<xsl:strip-space elements="n:*"/><xsl:template match="/">x</xsl:template>'
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        Transform(_sheet(body))(source)


def test_transform_copies_html_element_unchanged_beside_xhtml_queries() -> None:
    body = '<xsl:template match="/"><xsl:copy-of select="//h:p"/></xsl:template>'
    sheet = _sheet(body, method="xml", declare=f'xmlns:h="{_XHTML}"')
    assert Transform(sheet)(turbohtml.parse('<p class="c">a</p>')) == (
        '<p class="c" xmlns="http://www.w3.org/1999/xhtml">a</p>'
    )


def test_transform_mode_isolates_templates() -> None:
    body = (
        '<xsl:template match="/">'
        '<xsl:apply-templates select="//n"/>|<xsl:apply-templates select="//n" mode="m"/></xsl:template>'
        '<xsl:template match="n">plain</xsl:template>'
        '<xsl:template match="n" mode="m">moded</xsl:template>'
    )
    assert _run("<r><n/></r>", body) == "plain|moded"


def test_transform_builtin_rule_copies_text_and_recurses() -> None:
    assert (
        _run("<r>hello <b>bold</b></r>", '<xsl:template match="/"><xsl:apply-templates/></xsl:template>')
        == "hello bold"
    )


def test_transform_builtin_rule_copies_attribute_value() -> None:
    body = '<xsl:template match="/"><xsl:apply-templates select="//n/@id"/></xsl:template>'
    assert _run('<r><n id="A"/></r>', body) == "A"


def test_transform_builtin_rule_ignores_comment() -> None:
    body = '<xsl:template match="/"><xsl:apply-templates select="//comment()"/></xsl:template>'
    assert not _run("<r><!--x--></r>", body)


def test_transform_attribute_matching_template() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n/@id"/></xsl:template>'
        '<xsl:template match="@id">[<xsl:value-of select="."/>]</xsl:template>'
    )
    assert _run('<r><n id="A"/></r>', body) == "[A]"


def test_transform_message_non_terminating_is_discarded() -> None:
    body = '<xsl:template match="/"><xsl:message>note</xsl:message>done</xsl:template>'
    assert _run("<r/>", body) == "done"


def test_transform_apply_templates_with_param() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n">'
        '<xsl:with-param name="p" select="\'X\'"/></xsl:apply-templates></xsl:template>'
        '<xsl:template match="n"><xsl:param name="p" select="\'-\'"/><xsl:value-of select="$p"/></xsl:template>'
    )
    assert _run("<r><n/></r>", body) == "X"


def test_transform_reusable_compiled_stylesheet() -> None:
    convert = Transform(_sheet('<xsl:template match="/"><xsl:value-of select="//v"/></xsl:template>'))
    assert convert(turbohtml.parse_xml("<r><v>1</v></r>")) == "1"
    assert convert(turbohtml.parse_xml("<r><v>2</v></r>")) == "2"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param('<xsl:template match="/"><xsl:value-of/></xsl:template>', "value-of requires", id="value-of"),
        pytest.param('<xsl:template match="/"><xsl:for-each/></xsl:template>', "for-each requires", id="for-each"),
        pytest.param('<xsl:template match="/"><xsl:copy-of/></xsl:template>', "copy-of requires", id="copy-of"),
        pytest.param('<xsl:template match="/"><xsl:if/></xsl:template>', "requires a test", id="if"),
        pytest.param('<xsl:template match="/"><xsl:element/></xsl:template>', "element requires", id="element"),
        pytest.param(
            '<xsl:template match="/"><xsl:call-template name="missing"/></xsl:template>',
            "undeclared template",
            id="call-missing",
        ),
        pytest.param(
            "<xsl:template match=\"/\"><xsl:value-of select=\"key('k','x')\"/></xsl:template>",
            "undeclared key",
            id="key-missing",
        ),
    ],
)
def test_transform_reports_stylesheet_errors(body: str, message: str) -> None:
    with pytest.raises((ValueError, RuntimeError), match=message):
        _run("<r/>", body)


def test_transform_message_terminate_raises() -> None:
    body = '<xsl:template match="/"><xsl:message terminate="yes">stop</xsl:message></xsl:template>'
    with pytest.raises(RuntimeError, match="stop"):
        _run("<r/>", body)


def test_transform_bad_select_expression_raises() -> None:
    with pytest.raises(ValueError, match="value-of select"):
        _run("<r/>", '<xsl:template match="/"><xsl:value-of select="@("/></xsl:template>')


@pytest.mark.parametrize(
    "test",
    [
        pytest.param("/r/@main = @id", id="absolute"),
        pytest.param("$main = @id and /r", id="variable-first"),
        pytest.param("current()/@id = /r/@main", id="current-first"),
        pytest.param("key('by-id', @id)[/r/@main = @id]", id="key-first"),
    ],
)
def test_transform_absolute_path_inside_for_each_starts_at_the_source_root(test: str) -> None:
    body: Final[str] = (
        '<xsl:key name="by-id" match="a" use="@id"/><xsl:variable name="main" select="/r/@main"/>'
        '<xsl:template match="/"><xsl:for-each select="//a">'
        f'<xsl:if test="{test}"><xsl:value-of select="count(/r//a[/r])"/></xsl:if>'
        "</xsl:for-each></xsl:template>"
    )
    source: Final[turbohtml.Document] = turbohtml.parse_xml("<r main='2'><a id='1'><a id='2'/></a></r>")
    assert Transform(_sheet(body))(source) == "2"
    inner: Final[Node | str | float | None] = source.xpath_one("//a/a")
    assert isinstance(inner, Element)
    assert Transform(_sheet(body))(inner) == "2"


def test_transform_absolute_path_on_deep_current_nodes_stays_linear(work_steps: WorkSteps) -> None:
    body: Final[str] = (
        '<xsl:template match="/"><xsl:for-each select="//e">'
        '<xsl:if test="current()/@id = /e/@main">x</xsl:if>'
        "</xsl:for-each></xsl:template>"
    )
    stylesheet: Final[Transform] = Transform(_sheet(body))

    def build(size: int) -> Callable[[], object]:
        return partial(stylesheet, turbohtml.parse_xml("<e>" * size + "</e>" * size))

    work_steps.assert_linear(build, (1000, 4000))


def test_transform_for_each_on_non_node_set_raises() -> None:
    with pytest.raises(ValueError, match="not a node-set"):
        _run("<r/>", '<xsl:template match="/"><xsl:for-each select="1 + 1">x</xsl:for-each></xsl:template>')


def test_transform_stylesheet_without_root_element_raises() -> None:
    root = turbohtml.parse_xml("<r><!--c--></r>").root
    assert root is not None
    comment = root.children[0]
    with pytest.raises(ValueError, match="no root element"):
        transform(comment, turbohtml.parse_xml("<r/>"))


def test_transform_too_many_union_alternatives_raises() -> None:
    body = f'<xsl:template match="{"|".join(f"e{index}" for index in range(70))}">x</xsl:template>'
    with pytest.raises(ValueError, match="too many alternatives"):
        _run("<r/>", body)


@pytest.mark.parametrize("instruction", ["for-each", "apply-templates"])
def test_transform_too_many_sort_keys_raises(instruction: str) -> None:
    sorts = "".join('<xsl:sort select="."/>' for _ in range(9))
    body = f'<xsl:template match="/"><xsl:{instruction} select="r/n">{sorts}</xsl:{instruction}></xsl:template>'
    with pytest.raises(ValueError, match="too many sort keys"):
        _run("<r><n/></r>", body)


def test_transform_too_many_parameters_raises() -> None:
    params = "".join(f'<xsl:with-param name="p{index}" select="{index}"/>' for index in range(17))
    body = (
        f'<xsl:template match="/"><xsl:call-template name="t">{params}</xsl:call-template></xsl:template>'
        '<xsl:template name="t">x</xsl:template>'
    )
    with pytest.raises(ValueError, match="too many parameters"):
        _run("<r/>", body)


def test_transform_recursion_depth_is_bounded() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="loop"/></xsl:template>'
        '<xsl:template name="loop"><xsl:call-template name="loop"/></xsl:template>'
    )
    with pytest.raises(RecursionError, match="template nesting exceeds 400 levels"):
        _run("<r/>", body)


def test_transform_deep_recursive_named_template_raises_cleanly() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="rec"><xsl:with-param name="c" select="100000"/>'
        "</xsl:call-template></xsl:template>"
        '<xsl:template name="rec"><xsl:param name="c"/><xsl:if test="$c &gt; 0">.'
        '<xsl:call-template name="rec"><xsl:with-param name="c" select="$c - 1"/>'
        "</xsl:call-template></xsl:if></xsl:template>"
    )
    with pytest.raises(RecursionError, match="template nesting exceeds 400 levels"):
        _run("<r/>", body)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates/></xsl:template>'
            '<xsl:template match="n">[<xsl:apply-templates/>]</xsl:template>',
            "template nesting exceeds 400 levels",
            id="matching-template",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates/></xsl:template>',
            "source nesting exceeds 400 levels for the built-in template rules",
            id="built-in-rule",
        ),
    ],
)
def test_transform_deep_apply_templates_recursion_raises_cleanly(body: str, message: str) -> None:
    with pytest.raises(RecursionError, match=message):
        _run(f"<r>{'<n>' * 600}x{'</n>' * 600}</r>", body)


_KEY_LOOKUP: Final[str] = """<xsl:template match="/"><xsl:value-of select="count(key('k0', 'x'))"/></xsl:template>"""


def _key_chain(links: int, *, match: str = "a") -> str:
    chain = "".join(
        f"""<xsl:key name="k{index}" match="{match}" use="key('k{index + 1}', .)"/>""" for index in range(links)
    )
    return f'{chain}<xsl:key name="k{links}" match="{match}" use="."/>'


def _thread_stack_accepted(kib: int) -> bool:
    previous = threading.stack_size()
    accepted = False
    with suppress(ValueError):  # the platform's minimum thread stack is above this size
        threading.stack_size(kib * 1024)
        accepted = True
    threading.stack_size(previous)
    return accepted


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            '<xsl:template match="/"><xsl:call-template name="loop"/></xsl:template>'
            '<xsl:template name="loop"><xsl:call-template name="loop"/></xsl:template>',
            id="named-template",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v"><xsl:apply-templates select="."/></xsl:variable>'
            '<xsl:value-of select="$v"/></xsl:template>',
            id="variable-body",
        ),
        # past the 400-level cap, which raises where the C stack check in enter_deep_level has not
        pytest.param(f"{_key_chain(400 + 2, match='r')}{_KEY_LOOKUP}", id="key-chain"),
    ],
)
@pytest.mark.skipif(not _thread_stack_accepted(112), reason="the platform's minimum thread stack is above 112 KiB")
def test_transform_recursion_on_a_small_thread_stack_raises_cleanly(body: str) -> None:
    # a stack overflow kills the interpreter, so the transform runs in a subprocess and the crash becomes a failure
    code = (
        "import sys, threading\nfrom turbohtml import parse_xml\nfrom turbohtml.transform import transform\n"
        "stylesheet = sys.stdin.read()\n"
        "def run():\n"
        "    try:\n        transform(parse_xml(stylesheet), parse_xml('<r/>'))\n"
        "    except RecursionError as exc:\n        print(type(exc).__name__)\n"
        "threading.stack_size(112 * 1024)\n"
        "worker = threading.Thread(target=run)\nworker.start()\nworker.join()\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed interpreter and script
        [sys.executable, "-c", code],
        input=_oracle_sheet(body),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, "RecursionError\n"), result.stderr


def test_transform_anchored_patterns() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n"/></xsl:template>'
        '<xsl:template match="/r/n">rooted</xsl:template>'
    )
    assert _run("<r><n/></r>", body) == "rooted"


def test_transform_default_priority_wildcard_versus_node_test() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/node()"/></xsl:template>'
        '<xsl:template match="node()">N</xsl:template>'
        '<xsl:template match="*">S</xsl:template>'
    )
    assert _run("<r><a/>t</r>", body) == "SN"


def test_transform_attribute_with_non_ascii_names() -> None:
    body = (
        '<xsl:template match="/"><x>'
        '<xsl:attribute name="café">2</xsl:attribute>'
        '<xsl:attribute name="中">3</xsl:attribute>'
        '<xsl:attribute name="a\U0001f600b">4</xsl:attribute></x></xsl:template>'
    )
    result = _run("<r/>", body, method="xml")
    assert 'café="2"' in result
    assert '中="3"' in result
    assert 'a\U0001f600b="4"' in result


def test_transform_element_name_uppercase_and_non_ascii() -> None:
    body = (
        '<xsl:template match="/"><out><xsl:element name="DIV">a</xsl:element>'
        '<xsl:element name="café">b</xsl:element></out></xsl:template>'
    )
    result = _run("<r/>", body, method="html")
    assert "<DIV>a</DIV>" in result
    assert "<café>b</café>" in result


def test_transform_element_name_over_length_cap() -> None:
    name = "e" * 70
    body = f'<xsl:template match="/"><xsl:element name="{name}">x</xsl:element></xsl:template>'
    assert _run("<r/>", body, method="xml") == f"<{name}>x</{name}>"


def test_transform_template_matching_many_nodes_grows_match_set() -> None:
    items = "".join(f"<i>{index}</i>" for index in range(30))
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/i"/></xsl:template>'
        '<xsl:template match="i"><xsl:value-of select="."/>,</xsl:template>'
    )
    assert _run(f"<r>{items}</r>", body) == "".join(f"{index}," for index in range(30))


@pytest.mark.parametrize("rules", [pytest.param(1, id="match-set"), pytest.param(16, id="dispatch-cache")])
def test_transform_matches_crowded_source_nodes_stays_linear(rules: int, work_steps: WorkSteps) -> None:
    unused: Final[str] = "".join(f'<xsl:template match="unused{index}"/>' for index in range(rules - 1))
    convert: Final[Transform] = Transform(_sheet(f'{unused}<xsl:template match="a">.</xsl:template>'))
    assert convert(parse_xml(_crowded_source_markup(40))) == "." * 40
    work_steps.assert_linear(lambda n: partial(convert, parse_xml(_crowded_source_markup(n))), (1000, 4000))


def _crowded_source_markup(elements: int) -> str:
    # Comments take a creation order number without entering a match set or the dispatch cache, so the markup picks
    # which numbers become keys and places them in the lowest eighth of the table.
    nodes: list[str] = []
    placed = 0
    while placed < elements:
        crowded = len(nodes) * 0x61C88647 % 2**32 < 2**29
        nodes.append("<a/>" if crowded else "<!---->")
        placed += crowded
    return f"<r>{''.join(nodes)}</r>"


def test_transform_key_with_many_distinct_values_grows_table() -> None:
    items = "".join(f'<i k="v{index}">{index}</i>' for index in range(30))
    body = (
        '<xsl:key name="k" match="i" use="@k"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"key('k','v17')\"/></xsl:template>"
    )
    assert _run(f"<r>{items}</r>", body) == "17"


def test_transform_key_deduplicates_a_node_under_one_value() -> None:
    body = (
        '<xsl:key name="k" match="i" use="t"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k','same'))\"/></xsl:template>"
    )
    assert _run("<r><i><t>same</t><t>same</t></i></r>", body) == "1"


@pytest.mark.parametrize(
    ("match", "use", "source", "wanted", "expected"),
    [
        pytest.param("i", "'same'", '<r><i id="a"/><i id="b"/><i id="c"/></r>', "same", "abc", id="scalar-key"),
        pytest.param(
            "i",
            "t",
            '<r><i id="a"><t>x</t><t>y</t><t>x</t></i><i id="b"><t>x</t><t>x</t></i></r>',
            "x",
            "ab",
            id="interleaved-use-values",
        ),
        pytest.param(
            "i",
            "@a | @b",
            '<r><i id="a" a="x" b="x"/><i id="b" a="x" b="y"/></r>',
            "x",
            "ab",
            id="duplicate-attribute-values",
        ),
        pytest.param(
            "/r/i | /r/i/@a | /r/i/@b",
            "'same'",
            '<r><i id="a" a="x" b="y"/><i id="b" a="x" b="y"/></r>',
            "same",
            "ab",
            id="element-and-attribute-match-owners",
        ),
        pytest.param(
            "id('c a b a')",
            "'same'",
            '<r><i id="a"/><i id="b"/><i id="c"/></r>',
            "same",
            "abc",
            id="id-pattern-order-and-duplicates",
        ),
        pytest.param("i", "t", '<r><i id="a"/><i id="b"><t>x</t></i></r>', "x", "b", id="empty-use-node-set"),
        pytest.param(
            "i",
            "t",
            '<r><i id="a"><t/></i><i id="b"><t/><t/></i></r>',
            "",
            "ab",
            id="empty-key-string",
        ),
        pytest.param(
            "i",
            "@k",
            '<r><i id="a" k=""/><i id="b"/></r>',
            "",
            "a",
            id="empty-attribute-excludes-missing",
        ),
        pytest.param("i", "@*", '<r><i id="a" k=""/></r>', "", "a", id="wildcard-empty-attribute"),
        pytest.param("i", "@k[1]", '<r><i id="a" k=""/></r>', "", "a", id="filtered-empty-attribute"),
        pytest.param("i", "@k/..", '<r><i id="a" k="">x</i></r>', "x", "a", id="attribute-parent"),
        pytest.param("i", "(@k)/..", '<r><i id="a" k="">x</i></r>', "x", "a", id="filtered-path-base"),
        pytest.param("i", "/r/i/@k", '<r><i id="a" k="x"/></r>', "x", "a", id="absolute-attribute"),
        pytest.param("i", "@xml:lang", '<r><i id="a" xml:lang="en"/></r>', "en", "a", id="prefixed-attribute"),
    ],
)
def test_transform_key_bucket_duplicate_order(match: str, use: str, source: str, wanted: str, expected: str) -> None:
    body: Final[str] = (
        f'<xsl:key name="k" match="{match}" use="{use}"/>'
        f'<xsl:template match="/"><xsl:for-each select="key(&quot;k&quot;,&quot;{wanted}&quot;)">'
        '<xsl:value-of select="@id"/></xsl:for-each></xsl:template>'
    )
    assert _run(source, body) == expected


@pytest.mark.parametrize("use", [pytest.param("@k", id="named"), pytest.param("@*", id="wildcard")])
def test_transform_key_valueless_html_attribute(use: str) -> None:
    body = (
        f'<xsl:key name="k" match="i" use="{use}"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k',''))\"/></xsl:template>"
    )
    assert Transform(_sheet(body))(turbohtml.parse("<r><i k></i><i></i></r>")) == "1"


def test_transform_key_string_use_expression() -> None:
    body = (
        '<xsl:key name="k" match="i" use="string(@n)"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"key('k','2')/@id\"/></xsl:template>"
    )
    assert _run('<r><i n="1" id="a"/><i n="2" id="b"/></r>', body) == "b"


def test_transform_union_pattern_predicate_with_pipe_literal() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        "<xsl:template match=\"a[@x='|'] | b\">hit </xsl:template>"
    )
    assert _run('<r><a x="|"/><a x="o"/><b/></r>', body) == "hit hit "


@pytest.mark.parametrize(
    ("match", "expected"),
    [
        pytest.param("text()", "T", id="text-node-test"),
        pytest.param("comment()", "C", id="comment-node-test"),
    ],
)
def test_transform_node_test_default_priority(match: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/node()"/></xsl:template>'
        '<xsl:template match="node()"/>'
        f'<xsl:template match="{match}">{expected}</xsl:template>'
    )
    assert _run("<r>x<!--c--></r>", body) == expected


@pytest.mark.parametrize(
    ("picture", "value", "expected"),
    [
        pytest.param("0", "-5", "-5", id="negative-default-minus"),
        pytest.param("0‰", "0.5", "500‰", id="per-mille"),
        pytest.param("0.##", "1.5", "1.5", id="trailing-fraction-trimmed"),
        pytest.param("#", "0", "0", id="hash-zero"),
        pytest.param("$#,##0.00", "1000", "$1,000.00", id="currency-prefix"),
        pytest.param("0.00", "0", "0.00", id="required-fraction"),
    ],
)
def test_transform_format_number_pictures(picture: str, value: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:value-of select="format-number({value}, \'{picture}\')"/></xsl:template>'
    assert _run("<r/>", body) == expected


def test_transform_element_available() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="element-available(\'x\')"/></xsl:template>'
    assert _run("<r/>", body) == "false"


def test_transform_mode_mismatch_falls_to_builtin() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n" mode="a"/></xsl:template>'
        '<xsl:template match="n" mode="b">B</xsl:template>'
    )
    assert _run("<r><n>text</n></r>", body) == "text"


def test_transform_root_rules_pick_by_mode() -> None:
    body = (
        '<xsl:template match="/">D<xsl:apply-templates select="/" mode="m"/></xsl:template>'
        '<xsl:template match="/" mode="m">M</xsl:template>'
        '<xsl:template match="/" mode="n">N</xsl:template>'
    )
    assert _run("<r/>", body) == "DM"


def test_transform_many_wildcard_rules_cache_their_dispatch() -> None:
    rules = "".join(f'<xsl:template match="*[@k={index}]">{index}</xsl:template>' for index in range(16))
    body = f'<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>{rules}'
    assert _run('<r><a k="3"/><b k="15"/><c k="99">x</c><a k="3"/></r>', body) == "315x3"


def test_transform_cached_dispatch_keeps_each_mode_apart() -> None:
    # the mode name hashes with its top 22 bits clear, so its lookup starts at the slot of the default-mode entry
    rules = "".join(f'<xsl:template match="*[@k={index}]">{index}</xsl:template>' for index in range(16))
    named: Final[str] = '<xsl:template match="missing" mode="ewca"/>' * 16
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/>|'
        '<xsl:apply-templates select="r/*" mode="ewca"/>|'
        '<xsl:apply-templates select="r/*" mode="ewca"/></xsl:template>'
        f'<xsl:template match="*" mode="ewca">M</xsl:template>{rules}{named}'
    )
    assert _run('<r><a k="3"/><b k="7"/></r>', body) == "37|MM|MM"


def test_transform_cached_dispatch_keeps_each_attribute_of_an_element_apart() -> None:
    rules = "".join(f'<xsl:template match="*[@k={index}]">{index}</xsl:template>' for index in range(16))
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/x/@*"/></xsl:template>'
        f'<xsl:template match="@*"><xsl:value-of select="."/></xsl:template>{rules}'
    )
    attributes = " ".join(f'a{index}="{index % 10}"' for index in range(40))
    assert _run(f"<r><x {attributes}/></r>", body) == string.digits * 4


def test_transform_named_rule_after_a_higher_priority_wildcard() -> None:
    unused = "".join(f'<xsl:template match="unused{index}"/>' for index in range(16))
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/x"/></xsl:template>'
        f'<xsl:template match="*[@skip]" priority="2">W</xsl:template><xsl:template match="x">X</xsl:template>{unused}'
    )
    assert _run('<r><x/><x skip="1"/></r>', body) == "XW"


def test_transform_avt_expression_with_quoted_brace() -> None:
    body = "<xsl:template match=\"/\"><a v=\"{concat('x','}')}\">t</a></xsl:template>"
    assert _run("<r/>", body, method="xml") == '<a v="x}">t</a>'


def test_transform_copy_attribute_at_root_is_dropped() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n/@id"/></xsl:template>'
        '<xsl:template match="@id"><xsl:copy/>done</xsl:template>'
    )
    assert _run('<r><n id="A"/></r>', body) == "done"


def test_transform_sort_string_prefix_tiebreak() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort select="."/>'
        '<xsl:value-of select="."/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><n>ba</n><n>b</n><n>ab</n></r>", body) == "ab,b,ba,"


def test_transform_number_over_mixed_siblings_counts_same_name() -> None:
    body = '<xsl:template match="/"><xsl:for-each select="r/b"><xsl:number/>,</xsl:for-each></xsl:template>'
    assert _run("<r><a/><b/><a/><b/></r>", body) == "1,2,"


def test_transform_number_alternating_names_numbers_each_name_separately() -> None:
    # numbering walks the run carrying the previous answer forward, so alternating names must not let a <b>'s number
    # continue from the <a> before it
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/*"><xsl:value-of select="name()"/>'
        "<xsl:number/>,</xsl:for-each></xsl:template>"
    )
    assert _run("<r><a/><bb/><a/><bb/><a/></r>", body) == "a1,bb1,a2,bb2,a3,"


def test_transform_number_with_count_pattern_over_a_run() -> None:
    # an explicit count set fixes the criteria for the whole run, the other way the carried-forward answer is reused
    body = '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:number count="n"/>,</xsl:for-each></xsl:template>'
    assert _run("<r><n/><n/><n/></r>", body) == "1,2,3,"


def test_transform_number_mixing_counted_and_default_over_one_run() -> None:
    # the same run numbered with and without a count pattern: the answer carried forward under one criterion must
    # not answer for the other
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        '<xsl:number/>-<xsl:number count="n"/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><n/><n/><n/></r>", body) == "1-1,2-2,3-3,"


def test_transform_number_two_count_patterns_over_one_run() -> None:
    # count="r" resolves to the ancestor <r>, which has no preceding <r> siblings, so it stays 1 while count="n"
    # advances; a memo held for one pattern must not answer for the other
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        '<xsl:number count="n"/>-<xsl:number count="r"/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><n/><n/><n/></r>", body) == "1-1,2-1,3-1,"


def test_transform_number_interleaved_count_patterns_stay_separate() -> None:
    # two xsl:number instructions alternating over one run: each must count under its own pattern, so a number
    # carried forward for one cannot answer for the other
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/*">'
        '<xsl:number count="a"/>-<xsl:number count="b"/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><a/><b/><a/><b/></r>", body) == "1-,-1,2-,-2,"


def test_transform_number_alternating_from_patterns_count_under_own_pattern() -> None:
    # each instruction restarts its count at its own from match, and the other instruction's match does not reset it
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/x">'
        '<xsl:number level="any" from="g"/>.<xsl:number level="any" from="h"/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><x/><g/><x/><h/><x/><g/><x/></r>", body) == "1.1,1.2,2.1,1.2,"


def test_transform_number_alternating_count_patterns_count_under_own_pattern() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/*">'
        '<xsl:number level="any" count="x"/>.<xsl:number level="any" count="g"/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><x/><g/><x/><h/><x/><g/><x/></r>", body) == "1.0,1.1,2.1,2.1,3.1,3.2,4.2,"


def test_transform_number_alternating_same_length_names() -> None:
    # the names are the same length, so telling them apart is the name comparison itself rather than the length
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/*"><xsl:value-of select="name()"/>'
        "<xsl:number/>,</xsl:for-each></xsl:template>"
    )
    assert _run("<r><a/><b/><a/><b/><a/></r>", body) == "a1,b1,a2,b2,a3,"


def test_transform_number_multiple_levels_numbers_each_depth() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//c">'
        '<xsl:number level="multiple" count="a|b|c"/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><a><b><c/><c/></b><b><c/></b></a><a><b><c/></b></a></r>", body) == "1.1.1,1.1.2,1.2.1,2.1.1,"


def test_transform_number_count_pattern_over_mixed_siblings() -> None:
    # one instruction walking a mixed run: each node carries the previous answer forward, and a sibling the count
    # pattern does not match must add nothing to it
    body = '<xsl:template match="/"><xsl:for-each select="r/*"><xsl:number count="b"/>,</xsl:for-each></xsl:template>'
    assert _run("<r><a/><b/><a/><b/></r>", body) == ",1,,2,"


def test_transform_number_on_attribute_is_one() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n/@id"/></xsl:template>'
        '<xsl:template match="@id"><xsl:number/></xsl:template>'
    )
    assert _run('<r><n id="x"/></r>', body) == "1"


def test_transform_number_without_format_attribute() -> None:
    body = '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:number/></xsl:for-each></xsl:template>'
    assert _run("<r><n/><n/></r>", body) == "12"


def test_transform_many_templates_grow_rule_array() -> None:
    templates = "".join(f'<xsl:template match="e{index}">{index},</xsl:template>' for index in range(20))
    elements = "".join(f"<e{index}/>" for index in range(20))
    apply = '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
    assert _run(f"<r>{elements}</r>", apply + templates) == "".join(f"{index}," for index in range(20))


def test_transform_many_global_variables() -> None:
    declarations = "".join(f'<xsl:variable name="g{index}" select="{index}"/>' for index in range(12))
    body = f'{declarations}<xsl:template match="/"><xsl:value-of select="$g11"/></xsl:template>'
    assert _run("<r/>", body) == "11"


def test_transform_param_declaration_after_leading_whitespace() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="t"/></xsl:template>'
        '<xsl:template name="t">\n  <xsl:param name="p" select="\'d\'"/><xsl:value-of select="$p"/></xsl:template>'
    )
    assert _run("<r/>", body) == "d"


def test_transform_message_terminate_no_is_discarded() -> None:
    body = '<xsl:template match="/"><xsl:message terminate="no">note</xsl:message>ok</xsl:template>'
    assert _run("<r/>", body) == "ok"


def test_transform_local_variable_shadows_global() -> None:
    body = (
        '<xsl:variable name="v" select="\'global\'"/>'
        '<xsl:template match="/"><xsl:variable name="v" select="\'local\'"/><xsl:value-of select="$v"/></xsl:template>'
    )
    assert _run("<r/>", body) == "local"


def test_transform_foreign_prefixed_literal_element() -> None:
    body = '<xsl:template match="/"><out xmlns:svg="http://www.w3.org/2000/svg"><svg:rect/></out></xsl:template>'
    result = _run("<r/>", body, method="xml")
    assert "<svg:rect" in result


def test_transform_document_returns_empty_node_set() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="count(document(\'a.xml\'))"/></xsl:template>'
    assert _run("<r/>", body) == "0"


@pytest.mark.parametrize(
    ("expr", "message"),
    [
        pytest.param("key('k')", "two arguments", id="key-arity"),
        pytest.param("generate-id(1)", "wants a node-set", id="generate-id-type"),
        pytest.param("format-number(1)", "at least two", id="format-number-arity"),
        pytest.param("system-property()", r"system-property\(\) takes one", id="system-property-none"),
        pytest.param("system-property('a', 'b')", r"system-property\(\) takes one", id="system-property-two"),
        pytest.param("function-available()", r"function-available\(\) takes one", id="function-available-none"),
        pytest.param("element-available()", r"element-available\(\) takes one", id="element-available-none"),
        pytest.param("element-available('a', 'b')", r"element-available\(\) takes one", id="element-available-two"),
    ],
)
def test_transform_extension_function_errors(expr: str, message: str) -> None:
    body = (
        f'<xsl:key name="k" match="n" use="."/><xsl:template match="/"><xsl:value-of select="{expr}"/></xsl:template>'
    )
    with pytest.raises((ValueError, TypeError), match=message):
        _run("<r><n>a</n></r>", body)


def test_transform_avt_with_bad_expression_raises() -> None:
    with pytest.raises(ValueError, match="attribute value template"):
        _run("<r/>", '<xsl:template match="/"><a href="{@(}">x</a></xsl:template>', method="xml")


def test_transform_avt_expression_evaluation_error_raises() -> None:
    with pytest.raises(ValueError, match="unbound"):
        _run("<r/>", '<xsl:template match="/"><a href="{$undefined}">x</a></xsl:template>', method="xml")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param('<xsl:template match="/"><xsl:apply-templates select="@("/></xsl:template>', id="apply-select"),
        pytest.param('<xsl:template match="/"><xsl:copy-of select="@("/></xsl:template>', id="copy-of-select"),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="@(">x</xsl:for-each></xsl:template>', id="for-each-select"
        ),
        pytest.param('<xsl:template match="/"><xsl:if test="@(">x</xsl:if></xsl:template>', id="if-test"),
        pytest.param('<xsl:template match="/"><xsl:number value="@("/></xsl:template>', id="number-value"),
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v" select="@("/><xsl:value-of select="$v"/></xsl:template>',
            id="variable-select",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//n"><xsl:sort select="@("/></xsl:for-each></xsl:template>',
            id="sort-select",
        ),
    ],
)
def test_transform_malformed_expressions_raise(body: str) -> None:
    with pytest.raises(ValueError, match="xslt"):
        _run("<r><n/></r>", body)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:call-template name="t"/>'
            '</xsl:template><xsl:template name="t"><xsl:param/></xsl:template>',
            "param requires",
            id="param-name",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates>'
            '<xsl:with-param select="1"/></xsl:apply-templates></xsl:template>',
            "with-param requires",
            id="with-param-name",
        ),
        pytest.param(
            '<xsl:template match="/"><out><xsl:attribute>x</xsl:attribute></out></xsl:template>',
            "attribute requires",
            id="attr-name",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:processing-instruction>x</xsl:processing-instruction></xsl:template>',
            "processing-instruction requires",
            id="pi-name",
        ),
        pytest.param("<xsl:variable/>", "requires a name", id="global-variable-name"),
        pytest.param('<xsl:key match="n" use="."/>', "requires name", id="key-name"),
    ],
)
def test_transform_missing_required_attributes(body: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _run("<r><n/></r>", body)


def test_transform_bad_match_pattern_raises() -> None:
    with pytest.raises(ValueError, match="match pattern"):
        _run("<r/>", '<xsl:template match="n[">x</xsl:template>')


def test_transform_bad_key_use_raises() -> None:
    with pytest.raises(ValueError, match="key use"):
        _run("<r/>", '<xsl:key name="k" match="n" use="@("/><xsl:template match="/">x</xsl:template>')


def test_transform_copy_of_bad_select_raises() -> None:
    with pytest.raises(ValueError, match="copy-of select"):
        _run("<r/>", '<xsl:template match="/"><xsl:copy-of select="@("/></xsl:template>')


def test_transform_call_template_with_param_default_and_recursion_deep() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="c">'
        '<xsl:with-param name="n" select="20"/></xsl:call-template></xsl:template>'
        '<xsl:template name="c"><xsl:param name="n"/>'
        '<xsl:if test="$n &gt; 0"><xsl:value-of select="$n"/>,<xsl:call-template name="c">'
        '<xsl:with-param name="n" select="$n - 1"/></xsl:call-template></xsl:if></xsl:template>'
    )
    assert _run("<r/>", body).startswith("20,19,")


def test_transform_id_pattern_and_slashes() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n"/></xsl:template>'
        '<xsl:template match="//n">deep</xsl:template>'
    )
    assert _run("<r><g><n/></g></r>", body) == "deep"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param('<xsl:template match="/"><xsl:value-of select="$undef"/></xsl:template>', id="value-of"),
        pytest.param('<xsl:template match="/"><xsl:apply-templates select="$undef"/></xsl:template>', id="apply"),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="$undef">x</xsl:for-each></xsl:template>', id="for-each"
        ),
        pytest.param('<xsl:template match="/"><xsl:if test="$undef">x</xsl:if></xsl:template>', id="if"),
        pytest.param('<xsl:template match="/"><xsl:copy-of select="$undef"/></xsl:template>', id="copy-of"),
        pytest.param('<xsl:template match="/"><xsl:number value="$undef"/></xsl:template>', id="number-value"),
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v" select="$undef"/>'
            '<xsl:value-of select="$v"/></xsl:template>',
            id="variable",
        ),
        pytest.param('<xsl:template match="/"><a href="{$undef}"/></xsl:template>', id="avt"),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//n">'
            '<xsl:sort select="$undef"/></xsl:for-each></xsl:template>',
            id="sort",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:call-template name="t"><xsl:with-param name="p" select="$undef"/>'
            '</xsl:call-template></xsl:template><xsl:template name="t"/>',
            id="with-param",
        ),
    ],
)
def test_transform_evaluation_errors_propagate(body: str) -> None:
    with pytest.raises(ValueError, match=r"unbound|expression"):
        _run("<r><n/><n/></r>", body, method="xml")


def test_transform_key_use_evaluation_error() -> None:
    body = (
        '<xsl:key name="k" match="n" use="$undef"/><xsl:template match="/">'
        "<xsl:value-of select=\"key('k','x')\"/></xsl:template>"
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r><n/></r>", body)


def test_transform_key_use_builds_the_key_it_calls() -> None:
    assert _run("<r><a>x</a><a>y</a></r>", _key_chain(3) + _KEY_LOOKUP) == "1"


def test_transform_key_use_chain_is_depth_limited() -> None:
    # PyPy's recursion limit answers the key chain before the 400-level cap does. CPython on musl ignores the thread's
    # real stack and budgets a fixed one, 1 MB in the python:alpine images, which the chain's ~3 kB per level fills
    # before the cap, whatever stack the test gives the thread
    message: Final[str] = (
        "maximum recursion depth exceeded while applying an XSLT stylesheet"
        if sys.implementation.name == "pypy"
        else r"building an xsl:key exceeds the nesting limit of 400 levels"
        r"|Stack overflow \(used \d+ kB\) while applying an XSLT stylesheet"
    )
    with pytest.raises(RecursionError, match=message):
        _run("<r><a>x</a></r>", _key_chain(400 + 2) + _KEY_LOOKUP)


def test_transform_key_build_counts_toward_template_nesting() -> None:
    # each recursion level counts twice toward the cap, which leaves the key builds below no room
    recursion = (
        f'<xsl:template match="/"><xsl:call-template name="rec"><xsl:with-param name="c" select="{400 // 2 - 2}"/>'
        '</xsl:call-template></xsl:template><xsl:template name="rec"><xsl:param name="c"/><xsl:choose>'
        '<xsl:when test="$c &gt; 0"><xsl:call-template name="rec"><xsl:with-param name="c" select="$c - 1"/>'
        "</xsl:call-template></xsl:when>"
        "<xsl:otherwise><xsl:value-of select=\"count(key('k0', 'x'))\"/></xsl:otherwise></xsl:choose></xsl:template>"
    )
    with pytest.raises(RecursionError, match="building an xsl:key exceeds the nesting limit of 400 levels"):
        _run("<r><a>x</a></r>", _key_chain(2) + recursion)


def test_transform_global_variable_evaluation_error() -> None:
    body = (
        '<xsl:variable name="g" select="$missing"/><xsl:template match="/"><xsl:value-of select="$g"/></xsl:template>'
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r/>", body)


def test_transform_pattern_with_surrounding_whitespace() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n"/></xsl:template>'
        '<xsl:template match=" n "> hit </xsl:template>'
    )
    assert _run("<r><n/></r>", body) == " hit "


def test_transform_processing_instruction_node_test_priority() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/node()"/></xsl:template>'
        '<xsl:template match="node()"/>'
        '<xsl:template match="processing-instruction()">P</xsl:template>'
    )
    assert _run("<r><?go x?></r>", body) == "P"


def test_transform_key_lookup_miss_and_name_mismatch() -> None:
    body = (
        '<xsl:key name="k1" match="i" use="@a"/><xsl:key name="k2" match="i" use="@b"/>'
        "<xsl:template match=\"/\">[<xsl:value-of select=\"count(key('k2','no'))\"/>]"
        "[<xsl:value-of select=\"key('k2','yes')/@id\"/>]</xsl:template>"
    )
    assert _run('<r><i a="x" b="yes" id="Z"/></r>', body) == "[0][Z]"


def test_transform_generate_id_no_argument_and_node_set() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="generate-id() = generate-id(//n)"/></xsl:template>'
    assert _run("<r><n/></r>", body) == "false"


def test_transform_format_number_without_trailing_zero_to_trim() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="format-number(1.25, \'0.##\')"/></xsl:template>'
    assert _run("<r/>", body) == "1.25"


def test_transform_key_use_over_many_nodes_grows_bucket() -> None:
    items = "".join('<i k="same"/>' for _ in range(8))
    body = (
        '<xsl:key name="k" match="i" use="@k"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k','same'))\"/></xsl:template>"
    )
    assert _run(f"<r>{items}</r>", body) == "8"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param('<out><xsl:comment><xsl:value-of select="$u"/></xsl:comment></out>', id="comment-body"),
        pytest.param(
            '<out><xsl:processing-instruction name="p"><xsl:value-of select="$u"/></xsl:processing-instruction></out>',
            id="pi-body",
        ),
        pytest.param(
            '<out><xsl:attribute name="a"><xsl:value-of select="$u"/></xsl:attribute></out>', id="attribute-body"
        ),
        pytest.param('<xsl:element name="{$u}"/>', id="element-name"),
        pytest.param(
            '<xsl:element name="e"><xsl:attribute name="{$u}">v</xsl:attribute></xsl:element>', id="attribute-name"
        ),
        pytest.param('<xsl:processing-instruction name="{$u}"/>', id="pi-name"),
        pytest.param('<xsl:copy-of select="$u"/>', id="copy-of"),
        pytest.param('<out><xsl:copy><xsl:value-of select="$u"/></xsl:copy></out>', id="copy-body"),
        pytest.param('<xsl:choose><xsl:when test="$u">x</xsl:when></xsl:choose>', id="when-test"),
        pytest.param('<xsl:message terminate="yes"><xsl:value-of select="$u"/></xsl:message>', id="message-body"),
        pytest.param(
            '<xsl:variable name="v"><xsl:value-of select="$u"/></xsl:variable><xsl:value-of select="$v"/>',
            id="rtf-body",
        ),
        pytest.param(
            '<xsl:apply-templates select="//n"><xsl:sort select="$u"/></xsl:apply-templates>', id="apply-sort"
        ),
    ],
)
def test_transform_nested_evaluation_errors_propagate(body: str) -> None:
    with pytest.raises((ValueError, RuntimeError)):
        _run("<r><n/><n/></r>", f'<xsl:template match="/">{body}</xsl:template>', method="xml")


def test_transform_avt_escaped_close_brace() -> None:
    body = '<xsl:template match="/"><a v="a}}b">x</a></xsl:template>'
    assert _run("<r/>", body, method="xml") == '<a v="a}b">x</a>'


def test_transform_copy_of_attributes() -> None:
    body = '<xsl:template match="/"><out><xsl:copy-of select="//n/@*"/></out></xsl:template>'
    result = _run('<r><n a="1" b="2"/></r>', body, method="xml")
    assert 'a="1"' in result
    assert 'b="2"' in result


def test_transform_attribute_instruction_at_root_is_ignored() -> None:
    body = '<xsl:template match="/">[<xsl:attribute name="a">v</xsl:attribute>]</xsl:template>'
    assert _run("<r/>", body) == "[]"


def test_transform_copy_of_processing_instruction() -> None:
    body = '<xsl:template match="/"><out><xsl:copy-of select="//processing-instruction()"/></out></xsl:template>'
    assert "<?pi x?>" in _run("<r><?pi x?></r>", body, method="xml")


def test_transform_sort_without_select_uses_context() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort/>'
        '<xsl:value-of select="."/></xsl:for-each></xsl:template>'
    )
    assert _run("<r><n>b</n><n>a</n></r>", body) == "ab"


def test_transform_sort_single_node_is_noop() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort select="."/>'
        '<xsl:value-of select="."/></xsl:for-each></xsl:template>'
    )
    assert _run("<r><n>only</n></r>", body) == "only"


def test_transform_sort_numeric_with_non_numeric_values() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort select="." data-type="number"/>'
        '<xsl:value-of select="."/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><n>3</n><n>x</n><n>1</n></r>", body) == "x,1,3,"


def test_transform_default_priority_function_pattern() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="id(\'never\')" priority="0.5">ID</xsl:template>'
        '<xsl:template match="*">S</xsl:template>'
    )
    assert _run("<r><a/></r>", body) == "S"


def test_transform_key_pattern_anchored() -> None:
    body = (
        '<xsl:key name="k" match="n" use="@id"/>'
        "<xsl:template match=\"/\"><xsl:apply-templates select=\"key('k','a')\"/></xsl:template>"
        '<xsl:template match="n">hit </xsl:template>'
    )
    assert _run('<r><n id="a"/><n id="b"/><n id="a"/></r>', body) == "hit hit "


def test_transform_match_pattern_uses_undeclared_key_raises() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/n"/></xsl:template>'
        "<xsl:template match=\"key('none','x')\">x</xsl:template>"
        '<xsl:template match="n">n</xsl:template>'
    )
    with pytest.raises(ValueError, match="undeclared key"):
        _run("<r><n/></r>", body)


def test_transform_apply_templates_to_attribute_children_are_empty() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n/@id"/></xsl:template>'
        '<xsl:template match="@id">[<xsl:apply-templates/>]</xsl:template>'
    )
    assert _run('<r><n id="A"/></r>', body) == "[]"


def test_transform_literal_element_default_namespace_declaration() -> None:
    result = _run("<r/>", '<xsl:template match="/"><out xmlns="urn:x"><in/></out></xsl:template>', method="xml")
    # XSLT 1.0 section 7.1.1: the default-namespace node is copied to the output element and the
    # child inherits it (declared once), as libxslt/lxml emit it.
    assert '<out xmlns="urn:x"><in/></out>' in result


def test_transform_stylesheet_with_top_level_comment() -> None:
    text = (
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<!--a comment--><xsl:output method="text"/>'
        '<xsl:template match="/">ok</xsl:template></xsl:stylesheet>'
    )
    assert transform(turbohtml.parse_xml(text), turbohtml.parse_xml("<r/>")) == "ok"


def test_transform_stylesheet_body_comment_is_ignored() -> None:
    body = '<xsl:template match="/"><!--skip me-->kept</xsl:template>'
    assert _run("<r/>", body) == "kept"


def test_transform_many_named_templates() -> None:
    named = "".join(f'<xsl:template name="t{index}">{index},</xsl:template>' for index in range(12))
    calls = "".join(f'<xsl:call-template name="t{index}"/>' for index in range(12))
    body = f'<xsl:template match="/">{calls}</xsl:template>{named}'
    assert _run("<r/>", body) == "".join(f"{index}," for index in range(12))


def test_transform_many_keys() -> None:
    keys = "".join(f'<xsl:key name="k{index}" match="i" use="@a{index}"/>' for index in range(8))
    body = f"{keys}<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k5','v'))\"/></xsl:template>"
    assert _run('<r><i a5="v"/></r>', body) == "1"


def test_transform_top_level_param_bad_expression_raises() -> None:
    body = '<xsl:param name="p" select="\'d\'"/><xsl:template match="/"><xsl:value-of select="$p"/></xsl:template>'
    with pytest.raises(ValueError, match="parameter expression"):
        _run("<r/>", body, p="@(")


def test_transform_large_match_and_key_sets_force_hash_collisions() -> None:
    items = "".join(f'<i k="v{index}">{index}</i>' for index in range(100))
    body = (
        '<xsl:key name="k" match="i" use="@k"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/i"/></xsl:template>'
        '<xsl:template match="i"><xsl:value-of select="count(key(\'k\', @k))"/></xsl:template>'
    )
    assert _run(f"<r>{items}</r>", body) == "1" * 100


def test_transform_union_with_double_quote_literal() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="a[@x=&quot;|&quot;] | b">hit </xsl:template>'
    )
    assert _run('<r><a x="|"/><b/></r>', body) == "hit hit "


def test_transform_predicate_with_union_inside() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="a[b|c]">hit </xsl:template>'
    )
    assert _run("<r><a><b/></a><a><c/></a><a/></r>", body) == "hit hit "


def test_transform_processing_instruction_literal_pattern_priority() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/node()"/></xsl:template>'
        '<xsl:template match="node()"/>'
        "<xsl:template match=\"processing-instruction('go')\">P</xsl:template>"
    )
    assert _run("<r><?go x?><?stop y?></r>", body) == "P"


def test_transform_processing_instruction_string_value() -> None:
    body = (
        '<xsl:key name="k" match="i" use="processing-instruction()"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'b'))\"/>,"
        "<xsl:value-of select=\"count(key('k', //processing-instruction()))\"/>,"
        '<xsl:value-of select="//processing-instruction()"/></xsl:template>'
    )
    assert _run("<r><i><?t a?></i><i><?t b?></i><i/></r>", body) == "1,2,a"


def test_transform_unknown_function_raises() -> None:
    with pytest.raises(ValueError, match="function"):
        _run("<r/>", '<xsl:template match="/"><xsl:value-of select="nosuchfunc()"/></xsl:template>')


def test_transform_key_with_empty_table_lookup_misses() -> None:
    body = (
        '<xsl:key name="k" match="absent" use="@x"/>'
        "<xsl:template match=\"/\">[<xsl:value-of select=\"count(key('k','v'))\"/>]</xsl:template>"
    )
    assert _run("<r><n/></r>", body) == "[0]"


def test_transform_id_pattern_with_space_before_paren() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="id (\'never\')" priority="0.5">ID</xsl:template>'
        '<xsl:template match="*">S</xsl:template>'
    )
    assert _run("<r><a/></r>", body) == "S"


def test_transform_pattern_with_variable_reference_errors() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/n"/></xsl:template>'
        '<xsl:template match="n[$undef]">x</xsl:template>'
        '<xsl:template match="n">n</xsl:template>'
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r><n/></r>", body)


def test_transform_second_sort_key_bad_select_raises() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//n">'
        '<xsl:sort select="."/><xsl:sort select="@("/></xsl:for-each></xsl:template>'
    )
    with pytest.raises(ValueError, match="sort"):
        _run("<r><n/><n/></r>", body)


def test_transform_sort_numeric_two_non_numeric_values() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort select="." data-type="number"/>'
        '<xsl:value-of select="."/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><n>x</n><n>y</n></r>", body) == "x,y,"


def test_transform_second_with_param_bad_select_raises() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="t">'
        '<xsl:with-param name="a" select="1"/><xsl:with-param name="b" select="$undef"/>'
        "</xsl:call-template></xsl:template>"
        '<xsl:template name="t"/>'
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r/>", body)


def test_transform_param_default_bad_expression_raises() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="t"/></xsl:template>'
        '<xsl:template name="t"><xsl:param name="p" select="$undef"/><xsl:value-of select="$p"/></xsl:template>'
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r/>", body)


def test_transform_with_param_node_set_value() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="t">'
        '<xsl:with-param name="p" select="//n"/></xsl:call-template></xsl:template>'
        '<xsl:template name="t"><xsl:param name="p"/><xsl:value-of select="count($p)"/></xsl:template>'
    )
    assert _run("<r><n/><n/></r>", body) == "2"


def test_transform_apply_templates_node_set_param() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n">'
        '<xsl:with-param name="p" select="//n"/></xsl:apply-templates></xsl:template>'
        '<xsl:template match="n"><xsl:param name="p"/><xsl:value-of select="count($p)"/></xsl:template>'
    )
    assert _run("<r><n/><n/></r>", body) == "22"


def test_transform_call_template_without_name_raises() -> None:
    with pytest.raises(ValueError, match="call-template requires"):
        _run("<r/>", '<xsl:template match="/"><xsl:call-template/></xsl:template>')


def test_transform_apply_templates_non_node_set_select_raises() -> None:
    with pytest.raises(ValueError, match="not a node-set"):
        _run("<r/>", '<xsl:template match="/"><xsl:apply-templates select="1 + 1"/></xsl:template>')


def test_transform_apply_templates_bad_sort_select_raises() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n">'
        '<xsl:sort select="@("/></xsl:apply-templates></xsl:template>'
    )
    with pytest.raises(ValueError, match="sort"):
        _run("<r><n/></r>", body)


def test_transform_variable_without_name_raises() -> None:
    with pytest.raises(ValueError, match="variable requires"):
        _run("<r/>", '<xsl:template match="/"><xsl:variable select="1"/></xsl:template>')


def test_transform_key_with_bad_match_pattern_raises() -> None:
    body = '<xsl:key name="k" match="n[" use="@x"/><xsl:template match="/">x</xsl:template>'
    with pytest.raises(ValueError, match="match pattern"):
        _run("<r/>", body)


def test_transform_top_level_param_evaluation_error_raises() -> None:
    body = '<xsl:param name="p" select="\'d\'"/><xsl:template match="/"><xsl:value-of select="$p"/></xsl:template>'
    with pytest.raises(ValueError, match="unbound"):
        _run("<r/>", body, p="$undef")


def test_transform_non_node_source_raises() -> None:
    convert = Transform(_sheet('<xsl:template match="/">x</xsl:template>'))
    with pytest.raises(TypeError, match="source must be a parsed Node, not str"):
        convert("not a node")  # ty: ignore[invalid-argument-type]  # wrong type on purpose


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda: Transform(cast("Node", 5)), id="Transform"),
        pytest.param(lambda: transform(cast("Node", 5), turbohtml.parse_xml("<r/>")), id="transform"),
    ],
)
def test_transform_non_node_stylesheet_names_the_argument(call: Callable[[], object]) -> None:
    with pytest.raises(TypeError, match="stylesheet must be a parsed Node, not int"):
        call()


def test_transform_unknown_xsl_element_instantiates_nothing() -> None:
    body = '<xsl:template match="/">a<xsl:fallback/>b</xsl:template>'
    assert _run("<r/>", body) == "ab"


def test_transform_second_with_param_missing_name_raises() -> None:
    body = (
        '<xsl:template match="/"><xsl:call-template name="t">'
        '<xsl:with-param name="a" select="1"/><xsl:with-param select="2"/></xsl:call-template></xsl:template>'
        '<xsl:template name="t"/>'
    )
    with pytest.raises(ValueError, match="with-param requires"):
        _run("<r/>", body)


def test_transform_element_with_empty_name() -> None:
    body = '<xsl:template match="/"><out><xsl:element name="{//none}">x</xsl:element></out></xsl:template>'
    assert "x" in _run("<r/>", body, method="xml")


_COMPUTED_ELEMENT: Final[str] = '<xsl:element name="{/n}"><xsl:attribute name="a">1</xsl:attribute>e</xsl:element>'
_COMPUTED_ATTRIBUTE: Final[str] = '<xsl:attribute name="{/n}">v</xsl:attribute>'
_COMPUTED_NAMESPACED_ATTRIBUTE: Final[str] = '<xsl:attribute name="{/n}" namespace="urn:x">v</xsl:attribute>'


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("b onclick", id="space"),
        pytest.param("a&gt;b", id="greater-than"),
        pytest.param("", id="empty"),
        pytest.param("p:q:r", id="two-colons"),
        pytest.param(":a", id="leading-colon"),
        pytest.param("a:", id="trailing-colon"),
        pytest.param("xmlns:a", id="xmlns-prefix"),
        pytest.param("1a", id="digit-start"),
    ],
)
def test_transform_invalid_element_name_keeps_content_only(name: str) -> None:
    # XSLT 1.0 7.1.2 recovery: the content without the element or the attributes it would carry
    assert _run_computed_name(_COMPUTED_ELEMENT, name) == "<r>e</r>"


def _run_computed_name(instruction: str, name: str) -> str:
    return _run(f"<n>{name}</n>", f'<xsl:template match="/"><r>{instruction}</r></xsl:template>', method="xml")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("é", '<r><é a="1">e</é></r>', id="non-ascii"),
    ],
)
def test_transform_valid_element_name_is_kept(name: str, expected: str) -> None:
    assert _run_computed_name(_COMPUTED_ELEMENT, name) == expected


@pytest.mark.parametrize(
    ("instruction", "name", "expected"),
    [
        pytest.param(_COMPUTED_ATTRIBUTE, "b onclick", "<r/>", id="space-dropped"),
        pytest.param(_COMPUTED_ATTRIBUTE, "xmlns", "<r/>", id="xmlns-dropped"),
        pytest.param(_COMPUTED_ATTRIBUTE, "xmlns:foo", "<r/>", id="xmlns-prefix-dropped"),
        pytest.param(_COMPUTED_ATTRIBUTE, "p:q", "<r/>", id="unbound-prefix-dropped"),
        pytest.param(_COMPUTED_NAMESPACED_ATTRIBUTE, "xmlns", "<r/>", id="namespaced-xmlns-dropped"),
        pytest.param(
            _COMPUTED_NAMESPACED_ATTRIBUTE,
            "xmlns:foo",
            '<r xmlns:ns_1="urn:x" ns_1:foo="v"/>',
            id="namespaced-xmlns-prefix-replaced",
        ),
    ],
)
def test_transform_computed_attribute_name(instruction: str, name: str, expected: str) -> None:
    # XSLT 1.0 7.1.3 recovery: skip an attribute with an invalid name
    assert _run_computed_name(instruction, name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("b onclick", "<r/>", id="space-dropped"),
        pytest.param("p:q", "<r/>", id="colon-dropped"),
        pytest.param("XmL", "<r/>", id="xml-any-case-dropped"),
        pytest.param(":a", "<r/>", id="leading-colon-dropped"),
        pytest.param("xmlfoo", "<r><?xmlfoo d?></r>", id="xml-prefix-kept"),
        pytest.param("abc", "<r><?abc d?></r>", id="three-letters-kept"),
        pytest.param("xab", "<r><?xab d?></r>", id="x-then-other-kept"),
        pytest.param("xmz", "<r><?xmz d?></r>", id="xm-then-other-kept"),
    ],
)
def test_transform_computed_pi_target(name: str, expected: str) -> None:
    # XSLT 1.0 7.3 recovery: ignore an instruction whose name is not a PITarget
    assert (
        _run_computed_name('<xsl:processing-instruction name="{/n}">d</xsl:processing-instruction>', name) == expected
    )


def test_transform_invalid_element_name_still_runs_its_content() -> None:
    body = '<xsl:element name="{/n}"><xsl:message terminate="yes">stop</xsl:message></xsl:element>'
    with pytest.raises(RuntimeError, match="stop"):
        _run_computed_name(body, "b onclick")


def test_transform_html_source_with_template_content() -> None:
    source = turbohtml.parse("<html><body><template><p>hi</p></template></body></html>")
    sheet = _sheet('<xsl:template match="/"><xsl:apply-templates/></xsl:template>')
    assert transform(sheet, source) == "hi"


def test_transform_whitespace_only_match_pattern_raises() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/n"/></xsl:template>'
        '<xsl:template match="  ">ws</xsl:template><xsl:template match="n">n</xsl:template>'
    )
    with pytest.raises(ValueError, match="match pattern"):
        _run("<r><n/></r>", body)


def test_transform_three_char_relative_pattern() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//abc"/></xsl:template>'
        '<xsl:template match="abc">hit</xsl:template>'
    )
    assert _run("<r><abc/></r>", body) == "hit"


def test_transform_number_on_text_nodes() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/text()"/></xsl:template>'
        '<xsl:template match="text()"><xsl:number/>-</xsl:template>'
    )
    assert _run("<r>a<!--c-->b</r>", body) == "1-2-"


def test_transform_key_node_set_argument_miss() -> None:
    body = (
        '<xsl:key name="k" match="i" use="@c"/>'
        '<xsl:template match="/"><xsl:value-of select="count(key(\'k\', r/want/@c))"/></xsl:template>'
    )
    assert _run('<r><want c="none"/><i c="x"/></r>', body) == "0"


def test_transform_avt_with_double_quote_expression() -> None:
    body = '<xsl:template match="/"><a v="{concat(&quot;p&quot;, &quot;q&quot;)}">t</a></xsl:template>'
    assert _run("<r/>", body, method="xml") == '<a v="pq">t</a>'


def test_transform_avt_lone_close_brace_literal() -> None:
    body = '<xsl:template match="/"><a v="x}">t</a></xsl:template>'
    assert _run("<r/>", body, method="xml") == '<a v="x}">t</a>'


def test_transform_attribute_template_with_non_dot_select() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n/@id"/></xsl:template>'
        '<xsl:template match="@id"><xsl:value-of select="\'lit\'"/></xsl:template>'
    )
    assert _run('<r><n id="A"/></r>', body) == "lit"


def test_transform_copy_of_attributes_at_root_are_dropped() -> None:
    body = '<xsl:template match="/"><xsl:copy-of select="//n/@*"/>done</xsl:template>'
    assert _run('<r><n a="1"/></r>', body) == "done"


def test_transform_copy_of_rtf_variable_with_others_in_scope() -> None:
    body = (
        '<xsl:template match="/"><xsl:variable name="a" select="1"/>'
        '<xsl:variable name="frag"><b>x</b></xsl:variable>'
        '<out><xsl:copy-of select="$frag"/></out></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == "<out><b>x</b></out>"


def test_transform_copy_of_processing_instruction_identity() -> None:
    body = '<xsl:template match="/"><out><xsl:copy-of select="//processing-instruction()"/></out></xsl:template>'
    assert "<?go x?>" in _run("<r><?go x?></r>", body, method="xml")


def test_transform_sort_equal_length_equal_keys() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort select="."/>'
        '<xsl:value-of select="@id"/></xsl:for-each></xsl:template>'
    )
    assert _run('<r><n id="1">aa</n><n id="2">aa</n></r>', body) == "12"


def test_transform_number_empty_format_attribute() -> None:
    body = '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:number format=""/></xsl:for-each></xsl:template>'
    assert _run("<r><n/><n/></r>", body) == "12"


def test_transform_xsl_text_with_comment_child() -> None:
    body = '<xsl:template match="/"><xsl:text>hi<!--c--></xsl:text></xsl:template>'
    assert _run("<r/>", body) == "hi"


def test_transform_stylesheet_without_output_declaration_defaults_to_xml() -> None:
    sheet = turbohtml.parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="/"><out/></xsl:template></xsl:stylesheet>'
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == '<?xml version="1.0"?>\n<out/>'


def test_transform_omit_xml_declaration_no_keeps_declaration() -> None:
    sheet = _sheet(
        '<xsl:output method="xml" omit-xml-declaration="no"/><xsl:template match="/"><out/></xsl:template>',
        method="",
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == '<?xml version="1.0"?>\n<out/>'


def test_transform_stylesheet_with_leading_comment_before_root() -> None:
    sheet = turbohtml.parse_xml(
        '<!--lead--><xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">ok</xsl:template></xsl:stylesheet>'
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == "ok"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("1.0", "1", id="trailing-zero"),
        pytest.param("1.50", "1.5", id="trailing-zero-after-digit"),
        pytest.param("1.234", "1.23", id="rounded-to-pattern"),
        pytest.param("10", "10", id="integer"),
    ],
)
def test_transform_more_format_number_fraction_cases(value: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:value-of select="format-number({value}, \'#.##\')"/></xsl:template>'
    assert _run("<r/>", body) == expected


def test_transform_attribute_template_single_char_select() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n/@id"/></xsl:template>'
        '<xsl:template match="@id">[<xsl:value-of select="p"/>]</xsl:template>'
    )
    assert _run('<r><n id="A"/></r>', body) == "[]"


def test_transform_copy_of_non_rtf_variable() -> None:
    body = (
        '<xsl:template match="/"><xsl:variable name="v" select="//n"/>'
        '<out><xsl:copy-of select="$v"/></out></xsl:template>'
    )
    assert _collapse(_run("<r><n>x</n></r>", body, method="xml")) == "<out><n>x</n></out>"


def test_transform_sort_explicit_text_data_type() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort select="." data-type="text"/>'
        '<xsl:value-of select="."/></xsl:for-each></xsl:template>'
    )
    assert _run("<r><n>b</n><n>a</n></r>", body) == "ab"


def test_transform_text_output_of_nested_elements() -> None:
    body = '<xsl:template match="/"><wrap><inner>hi</inner> there</wrap></xsl:template>'
    assert _run("<r/>", body) == "hi there"


def test_transform_error_during_multi_node_apply_templates() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n"/></xsl:template>'
        '<xsl:template match="n"><xsl:value-of select="$undef"/></xsl:template>'
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r><n/><n/></r>", body)


def test_transform_error_during_builtin_recursion() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates/></xsl:template>'
        '<xsl:template match="n"><xsl:value-of select="$undef"/></xsl:template>'
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r><n/><n/></r>", body)


def test_transform_error_during_multi_node_for_each() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n">'
        '<xsl:value-of select="$undef"/></xsl:for-each></xsl:template>'
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r><n/><n/></r>", body)


def test_transform_avt_lone_open_brace_raises() -> None:
    with pytest.raises(ValueError, match="attribute value template"):
        _run("<r/>", '<xsl:template match="/"><a v="x{"/></xsl:template>', method="xml")


def test_transform_avt_unclosed_expression() -> None:
    body = '<xsl:template match="/"><a v="{//n"/></xsl:template>'
    assert _run("<r><n>y</n></r>", body, method="xml") == '<a v="y"/>'


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        pytest.param("key", "hit", id="key-name"),
        pytest.param("idx", "hit", id="id-prefix-name"),
    ],
)
def test_transform_element_named_like_a_function(tag: str, expected: str) -> None:
    body = (
        f'<xsl:template match="/"><xsl:apply-templates select="//{tag}"/></xsl:template>'
        f'<xsl:template match="{tag}">{expected}</xsl:template>'
    )
    assert _run(f"<r><{tag}/></r>", body) == expected


def test_transform_matched_template_bad_param_default_raises() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n"/></xsl:template>'
        '<xsl:template match="n"><xsl:param name="p" select="$undef"/><xsl:value-of select="$p"/></xsl:template>'
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r><n/></r>", body)


def test_transform_choose_with_comment_between_branches() -> None:
    body = (
        '<xsl:template match="/"><xsl:choose><xsl:when test="false()">w</xsl:when>'
        "<!--gap--><xsl:otherwise>o</xsl:otherwise></xsl:choose></xsl:template>"
    )
    assert _run("<r/>", body) == "o"


@pytest.mark.parametrize(
    "attrs",
    [
        pytest.param('name="k" use="."', id="missing-match"),
        pytest.param('name="k" match="n"', id="missing-use"),
    ],
)
def test_transform_key_missing_required_attribute(attrs: str) -> None:
    body = f'<xsl:key {attrs}/><xsl:template match="/">x</xsl:template>'
    with pytest.raises(ValueError, match="key requires"):
        _run("<r><n/></r>", body)


def test_transform_avt_literal_close_brace_mid_string() -> None:
    body = '<xsl:template match="/"><a v="a}b"/></xsl:template>'
    assert _run("<r/>", body, method="xml") == '<a v="a}b"/>'


def test_transform_copy_of_rtf_variable_not_first_in_scope() -> None:
    body = (
        '<xsl:template match="/"><xsl:variable name="a"><x>A</x></xsl:variable>'
        '<xsl:variable name="b"><y>B</y></xsl:variable>'
        '<out><xsl:copy-of select="$a"/></out></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == "<out><x>A</x></out>"


def test_transform_xsl_copy_of_processing_instruction() -> None:
    body = (
        '<xsl:template match="/"><out><xsl:apply-templates select="//processing-instruction()"/></out></xsl:template>'
        '<xsl:template match="processing-instruction()"><xsl:copy/></xsl:template>'
    )
    assert "<?go x?>" in _run("<r><?go x?></r>", body, method="xml")


def test_transform_sort_mixed_length_keys() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort select="."/>'
        '<xsl:value-of select="."/>,</xsl:for-each></xsl:template>'
    )
    assert _run("<r><n>b</n><n>aa</n><n>a</n><n>ab</n></r>", body) == "a,aa,ab,b,"


def test_transform_number_over_different_length_name_siblings() -> None:
    body = '<xsl:template match="/"><xsl:for-each select="r/ab"><xsl:number/>,</xsl:for-each></xsl:template>'
    assert _run("<r><a/><ab/><a/><ab/></r>", body) == "1,2,"


def test_transform_number_format_digits_then_letter() -> None:
    body = '<xsl:template match="/"><xsl:number value="5" format="0a"/></xsl:template>'
    assert _run("<r/>", body) == "5"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("<r><n>a</n><n>aa</n></r>", "a,aa,", id="short-first"),
        pytest.param("<r><n>aa</n><n>a</n></r>", "a,aa,", id="long-first"),
    ],
)
def test_transform_sort_prefix_length_ordering(source: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:sort select="."/>'
        '<xsl:value-of select="."/>,</xsl:for-each></xsl:template>'
    )
    assert _run(source, body) == expected


def test_transform_number_format_starting_with_symbol() -> None:
    body = '<xsl:template match="/"><xsl:number value="7" format="#"/></xsl:template>'
    # "#" is a leading separator (a prefix) with no format token, so the number follows it.
    assert _run("<r/>", body) == "#7"


def test_transform_number_format_digit_then_symbol() -> None:
    body = '<xsl:template match="/"><xsl:number value="7" format="0#"/></xsl:template>'
    # The "0" is the format token and the trailing "#" is a suffix.
    assert _run("<r/>", body) == "7#"


def test_transform_output_without_method_attribute() -> None:
    sheet = _sheet('<xsl:output indent="yes"/><xsl:template match="/"><out/></xsl:template>', method="")
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == '<?xml version="1.0"?>\n<out/>'


def test_transform_root_with_extra_namespace_and_short_attribute() -> None:
    sheet = turbohtml.parse_xml(
        '<xsl:stylesheet version="1.0" id="s" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"'
        ' xmlns:ex="urn:example"><xsl:output method="text"/><xsl:template match="/">ok</xsl:template></xsl:stylesheet>'
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == "ok"


def test_transform_partial_parameter_override() -> None:
    body = (
        '<xsl:param name="a" select="\'da\'"/><xsl:param name="b" select="\'db\'"/>'
        '<xsl:template match="/"><xsl:value-of select="$a"/>,<xsl:value-of select="$b"/></xsl:template>'
    )
    assert _run("<r/>", body, a="'A'") == "A,db"


def test_transform_top_level_strip_space_is_ignored() -> None:
    body = '<xsl:strip-space elements="*"/><xsl:template match="/">ok</xsl:template>'
    assert _run("<r/>", body) == "ok"


def test_transform_large_template_match_set() -> None:
    elements = "".join(f"<e>{index}</e>" for index in range(400))
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/e"/></xsl:template>'
        '<xsl:template match="e"><xsl:value-of select="."/>,</xsl:template>'
    )
    assert _run(f"<r>{elements}</r>", body) == "".join(f"{index}," for index in range(400))


def test_transform_stylesheet_passed_as_root_element() -> None:
    root = _sheet('<xsl:template match="/">ok</xsl:template>').root
    assert root is not None
    assert transform(root, turbohtml.parse_xml("<r/>")) == "ok"


def test_transform_apply_templates_with_sort_and_param() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/n">'
        '<xsl:sort select="."/><xsl:with-param name="p" select="\'P\'"/></xsl:apply-templates></xsl:template>'
        '<xsl:template match="n"><xsl:param name="p"/>'
        '<xsl:value-of select="$p"/><xsl:value-of select="."/>,</xsl:template>'
    )
    assert _run("<r><n>b</n><n>a</n></r>", body) == "Pa,Pb,"


def test_transform_apply_templates_failing_sort_raises() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//n">'
        '<xsl:sort select="$undef"/></xsl:apply-templates></xsl:template>'
        '<xsl:template match="n"><xsl:value-of select="."/></xsl:template>'
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r><n/><n/></r>", body)


def test_transform_literal_element_with_namespace_declaration() -> None:
    body = '<xsl:template match="/"><out xmlns:ex="urn:example"><inner>x</inner></out></xsl:template>'
    result = _run("<r/>", body, method="xml")
    # XSLT 1.0 section 7.1.1 copies every in-scope namespace node to the literal result element,
    # even an unreferenced prefix, matching libxslt/lxml.
    assert '<out xmlns:ex="urn:example"><inner>x</inner></out>' in result


@pytest.mark.parametrize(
    ("declarations", "leaf", "expected"),
    [
        pytest.param("", "<leaf/>", "<leaf/>", id="empty"),
        pytest.param('xmlns:p="urn:p"', "<p:leaf/>", '<p:leaf xmlns:p="urn:p"/>', id="prefixed"),
        pytest.param('xmlns="urn:default"', "<leaf/>", '<leaf xmlns="urn:default"/>', id="default"),
        pytest.param(
            'xmlns:p="urn:outer"',
            '<p:leaf xmlns:p="urn:inner"/>',
            '<p:leaf xmlns:p="urn:inner"/>',
            id="nearest-binding",
        ),
        pytest.param(
            'xmlns:a="urn:a" xmlns:b="urn:b" xmlns:c="urn:c" xmlns:d="urn:d" xmlns:e="urn:e"',
            "<e:leaf/>",
            '<e:leaf xmlns:e="urn:e" xmlns:a="urn:a" xmlns:b="urn:b" xmlns:c="urn:c" xmlns:d="urn:d"/>',
            id="growth-and-self-prefix-first",
        ),
    ],
)
def test_transform_namespace_repeated_leaf(declarations: str, leaf: str, expected: str) -> None:
    body: Final[str] = (
        f'<xsl:template match="/"><xsl:for-each select="r/n"><xsl:if test="1" {declarations}>'
        f"{leaf}</xsl:if></xsl:for-each></xsl:template>"
    )
    assert _run("<r><n/><n/></r>", body, method="xml") == expected * 2


def test_transform_namespace_alternating_literals() -> None:
    body: Final[str] = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:if test="1" xmlns:p="urn:outer">'
        '<p:first/><p:second xmlns:p="urn:inner"/></xsl:if></xsl:for-each></xsl:template>'
    )
    assert _run("<r><n/><n/></r>", body, method="xml") == (
        '<p:first xmlns:p="urn:outer"/><p:second xmlns:p="urn:inner"/>' * 2
    )


def test_transform_namespace_repeated_leaf_checks_each_output_parent() -> None:
    body: Final[str] = (
        '<xsl:template match="/"><xsl:for-each select="r/n"><xsl:element name="parent">'
        '<xsl:attribute name="thing" namespace="urn:target">v</xsl:attribute><ns_1:leaf/>'
        "</xsl:element></xsl:for-each></xsl:template>"
    )
    convert: Final[Transform] = Transform(_sheet(body, method="xml", declare='xmlns:ns_1="urn:target"'))
    assert convert(turbohtml.parse_xml("<r><n/><n/></r>")) == (
        '<parent xmlns:ns_1="urn:target" ns_1:thing="v"><ns_1:leaf/></parent>'
        '<parent xmlns:ns_2="urn:target" ns_2:thing="v"><ns_1:leaf xmlns:ns_1="urn:target"/></parent>'
    )


def test_transform_namespace_reuse_after_error() -> None:
    body: Final[str] = (
        '<xsl:param name="fail" select="\'no\'"/><xsl:template match="/">'
        '<xsl:for-each select="r/n"><p:leaf/><xsl:if test="$fail=\'yes\'">'
        '<xsl:message terminate="yes">stop</xsl:message></xsl:if></xsl:for-each></xsl:template>'
    )
    convert: Final[Transform] = Transform(_sheet(body, method="xml", declare='xmlns:p="urn:p"'))
    with pytest.raises(RuntimeError, match="stop"):
        convert(turbohtml.parse_xml("<r><n/></r>"), fail="'yes'")
    assert convert(turbohtml.parse_xml("<r><n/><n/></r>")) == '<p:leaf xmlns:p="urn:p"/>' * 2


def test_transform_literal_element_namespace_child_inherits_parent() -> None:
    body = '<xsl:template match="/"><a xmlns:p="urn:1"><p:b/></a></xsl:template>'
    assert _collapse(_run("<r/>", body, method="xml")) == '<a xmlns:p="urn:1"><p:b/></a>'


def test_transform_literal_element_namespace_rebinding_redeclares() -> None:
    body = '<xsl:template match="/"><a xmlns:p="urn:1"><p:b xmlns:p="urn:2"/></a></xsl:template>'
    assert _collapse(_run("<r/>", body, method="xml")) == '<a xmlns:p="urn:1"><p:b xmlns:p="urn:2"/></a>'


def test_transform_exclude_result_prefixes_drops_only_listed() -> None:
    body = '<xsl:template match="/"><out/></xsl:template>'
    declare = 'xmlns:keep="urn:k" xmlns:drop="urn:d" exclude-result-prefixes="drop"'
    result = transform(_sheet(body, method="xml", declare=declare), turbohtml.parse_xml("<r/>"))
    assert _collapse(result) == '<out xmlns:keep="urn:k"/>'


@pytest.mark.parametrize(
    ("declare", "body", "expected"),
    [
        pytest.param(
            'xmlns="urn:def" exclude-result-prefixes="#default"',
            "<out/>",
            '<out xmlns="urn:def"/>',
            id="default-element",
        ),
        pytest.param(
            'xmlns="urn:def" exclude-result-prefixes="#default"',
            "<a><b/></a>",
            '<a xmlns="urn:def"><b/></a>',
            id="default-nested",
        ),
        pytest.param(
            'xmlns="urn:def" exclude-result-prefixes="#default"',
            '<a><b xmlns=""/></a>',
            '<a xmlns="urn:def"><b xmlns=""/></a>',
            id="default-undeclared-child",
        ),
        pytest.param(
            'xmlns="urn:def" exclude-result-prefixes="#default"',
            '<out xmlns="urn:other"/>',
            '<out xmlns="urn:other"/>',
            id="default-redeclared-element",
        ),
        pytest.param(
            'xmlns:p="urn:p" exclude-result-prefixes="p"',
            "<p:out/>",
            '<p:out xmlns:p="urn:p"/>',
            id="prefixed-element",
        ),
        pytest.param(
            'xmlns:p="urn:p" exclude-result-prefixes="p"',
            "<out><p:x/></out>",
            '<out><p:x xmlns:p="urn:p"/></out>',
            id="prefixed-child",
        ),
        pytest.param(
            'xmlns:p="urn:p" exclude-result-prefixes="p"',
            '<out xmlns:p="urn:p"><p:c/></out>',
            '<out><p:c xmlns:p="urn:p"/></out>',
            id="prefixed-child-of-redeclared-parent",
        ),
        pytest.param(
            'xmlns:p="urn:p" exclude-result-prefixes="p"',
            '<out><p:c xsl:exclude-result-prefixes="p"/></out>',
            '<out><p:c xmlns:p="urn:p"/></out>',
            id="prefixed-child-with-literal-exclusion",
        ),
        pytest.param(
            'xmlns:p="urn:p" exclude-result-prefixes="p"',
            '<p:out xmlns:p="urn:p" xsl:exclude-result-prefixes="p"/>',
            '<p:out xmlns:p="urn:p"/>',
            id="literal-exclusion-own-prefix",
        ),
        pytest.param(
            'xmlns:p="urn:p" exclude-result-prefixes="p"',
            '<out p:a="1"/>',
            '<out xmlns:p="urn:p" p:a="1"/>',
            id="prefixed-attribute",
        ),
        pytest.param(
            'xmlns:p="urn:p" exclude-result-prefixes="p"',
            '<p:out p:a="1"/>',
            '<p:out xmlns:p="urn:p" p:a="1"/>',
            id="prefixed-element-and-attribute",
        ),
        pytest.param(
            'xmlns:p="urn:p" xmlns:pq="urn:pq" exclude-result-prefixes="p"',
            '<out pq:a="1"/>',
            '<out xmlns:pq="urn:pq" pq:a="1"/>',
            id="unused-prefix-with-longer-attribute-prefix",
        ),
        pytest.param(
            'xmlns:p="urn:p" xmlns:q="urn:q" exclude-result-prefixes="p"',
            '<out q:a="1"/>',
            '<out xmlns:q="urn:q" q:a="1"/>',
            id="unused-prefix-with-same-length-attribute-prefix",
        ),
        pytest.param(
            'xmlns:p="urn:p" exclude-result-prefixes="p"',
            '<out a="1"/>',
            '<out a="1"/>',
            id="unprefixed-attribute",
        ),
        pytest.param(
            'exclude-result-prefixes="xsl"',
            '<out xsl:exclude-result-prefixes="p"/>',
            "<out/>",
            id="xslt-directive-does-not-keep-xslt-namespace",
        ),
        pytest.param(
            'xmlns:p="urn:p"',
            '<out xmlns:p="urn:p" xsl:exclude-result-prefixes="p"/>',
            "<out/>",
            id="literal-exclusion-unused-prefix",
        ),
        pytest.param(
            'xmlns:p="urn:p"',
            '<out xsl:exclude-result-prefixes="p"><c/></out>',
            "<out><c/></out>",
            id="literal-exclusion-inherited",
        ),
        pytest.param(
            'xmlns:p="urn:p"',
            '<out xsl:exclude-result-prefixes="p"><p:c/></out>',
            '<out><p:c xmlns:p="urn:p"/></out>',
            id="literal-exclusion-used-by-child",
        ),
        pytest.param(
            'xmlns:p="urn:p" xmlns:q="urn:q"',
            '<out xsl:exclude-result-prefixes="p"><q:c/></out>',
            '<out xmlns:q="urn:q"><q:c/></out>',
            id="literal-exclusion-lists-other-prefix",
        ),
        pytest.param(
            'xmlns:q="urn:q" exclude-result-prefixes="#default q"',
            "<out/>",
            "<out/>",
            id="unused-excluded-prefixes-dropped",
        ),
    ],
)
def test_transform_exclude_result_prefixes_keeps_used_declarations(declare: str, body: str, expected: str) -> None:
    template = f'<xsl:template match="/">{body}</xsl:template>'
    result = transform(_sheet(template, method="xml", declare=declare), turbohtml.parse_xml("<r/>"))
    assert _collapse(result) == expected


_XHTML_ROOT: Final[str] = (
    '<xsl:template match="/"><html xmlns="http://www.w3.org/1999/xhtml"><xsl:apply-templates select="r/*"/></html>'
    "</xsl:template>"
)


@pytest.mark.parametrize(
    ("source", "body", "expected"),
    [
        pytest.param("<r><n/></r>", '<xsl:template match="n"><xsl:copy/></xsl:template>', '<n xmlns=""/>', id="copy"),
        pytest.param(
            "<r><n><m/></n></r>",
            '<xsl:template match="n"><xsl:copy-of select="."/></xsl:template>',
            '<n xmlns=""><m/></n>',
            id="copy-of",
        ),
        pytest.param(
            "<r><n/></r>",
            '<xsl:template match="n"><xsl:element name="x"/></xsl:template>',
            '<x xmlns=""/>',
            id="element-without-namespace",
        ),
        pytest.param(
            "<r><n/></r>",
            '<xsl:template match="n"><xsl:element name="x" namespace=""/></xsl:template>',
            '<x xmlns=""/>',
            id="element-empty-namespace",
        ),
        pytest.param(
            "<r><n/></r>",
            '<xsl:template match="n"><p><q/></p></xsl:template>',
            '<p xmlns=""><q/></p>',
            id="literal-result-element",
        ),
    ],
)
def test_transform_no_namespace_element_under_default_namespace_is_undeclared(
    source: str, body: str, expected: str
) -> None:
    assert expected in _run(source, _XHTML_ROOT + body, method="xml")


def test_transform_no_namespace_literal_under_default_namespace_from_another_template_is_undeclared() -> None:
    body = (
        '<xsl:template match="/"><x xmlns="http://www.w3.org/1999/xhtml">'
        '<xsl:apply-templates select="r/*"/></x></xsl:template><xsl:template match="n"><p/></xsl:template>'
    )
    assert '<x xmlns="http://www.w3.org/1999/xhtml"><p xmlns=""/></x>' in _run("<r><n/></r>", body, method="xml")


def test_transform_aliased_default_namespace_literal_is_not_undeclared() -> None:
    body = (
        '<xsl:namespace-alias stylesheet-prefix="#default" result-prefix="h"/>'
        '<xsl:template match="/"><x xmlns="http://www.w3.org/1999/xhtml">'
        '<xsl:apply-templates select="r/*"/></x></xsl:template><xsl:template match="n"><p/></xsl:template>'
    )
    sheet = _sheet(body, method="xml", declare='xmlns:h="http://www.w3.org/1999/xhtml"')
    assert 'xmlns=""' not in transform(sheet, turbohtml.parse_xml("<r><n/></r>"))


def test_transform_copy_of_result_tree_fragment_undeclares_roots_without_default() -> None:
    body = (
        '<xsl:variable name="v">t<n/><p:q xmlns:p="urn:p"/><k xmlns="urn:k"/></xsl:variable>'
        '<xsl:template match="/"><html xmlns="http://www.w3.org/1999/xhtml"><xsl:copy-of select="$v"/></html>'
        "</xsl:template>"
    )
    result = transform(_sheet(body, method="xml"), turbohtml.parse_xml("<r/>"))
    assert result == (
        '<html xmlns="http://www.w3.org/1999/xhtml">t<n xmlns=""/><p:q xmlns:p="urn:p" xmlns=""/>'
        '<k xmlns="urn:k"/></html>'
    )


@pytest.mark.parametrize(
    ("source", "body"),
    [
        pytest.param(
            '<r xmlns="urn:s"><n/></r>',
            '<xsl:template match="*"><xsl:copy/></xsl:template>',
            id="namespaced-copy",
        ),
        pytest.param(
            '<r xmlns="urn:s"><n/></r>',
            '<xsl:template match="*"><xsl:copy-of select="."/></xsl:template>',
            id="namespaced-copy-of",
        ),
        pytest.param(
            "<r><n>t</n></r>",
            '<xsl:template match="n"><xsl:copy-of select="text()"/></xsl:template>',
            id="copy-of-text",
        ),
    ],
)
def test_transform_copy_in_namespace_keeps_the_default_namespace(source: str, body: str) -> None:
    text = _XHTML_ROOT.replace('select="r/*"', 'select="*/*"') + body
    assert 'xmlns=""' not in _run(source, text, method="xml")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            '<xsl:template match="n"><xsl:element name="x" namespace="urn:x"/></xsl:template>',
            id="namespace-set",
        ),
        pytest.param(
            '<xsl:template match="n"><xsl:element name="p:x"/></xsl:template>',
            id="prefixed-name",
        ),
        pytest.param(
            '<xsl:template match="n"><h:p xmlns:h="urn:h"/></xsl:template>',
            id="prefixed-literal",
        ),
    ],
)
def test_transform_named_namespace_element_under_default_namespace_is_not_undeclared(body: str) -> None:
    sheet = _sheet(_XHTML_ROOT + body, method="xml", declare='xmlns:p="urn:p"')
    assert 'xmlns=""' not in transform(sheet, turbohtml.parse_xml("<r><n/></r>"))


def test_transform_element_in_stylesheet_default_namespace_is_not_undeclared() -> None:
    body = f'{_XHTML_ROOT}<xsl:template match="n"><xsl:element name="x"/></xsl:template>'
    sheet = _sheet(body, method="xml", declare='xmlns="urn:d"')
    assert 'xmlns=""' not in transform(sheet, turbohtml.parse_xml("<r><n/></r>"))


def test_transform_element_in_empty_stylesheet_default_namespace_is_undeclared() -> None:
    body = f'{_XHTML_ROOT}<xsl:template match="n"><xsl:element name="x"/></xsl:template>'
    sheet = _sheet(body, method="xml", declare='xmlns=""')
    assert '<x xmlns=""/>' in transform(sheet, turbohtml.parse_xml("<r><n/></r>"))


def test_transform_literal_in_matching_default_namespace_is_not_undeclared() -> None:
    body = (
        '<xsl:template match="/"><html><xsl:apply-templates select="r/*"/></html></xsl:template>'
        '<xsl:template match="n"><p/></xsl:template>'
    )
    sheet = _sheet(body, method="xml", declare='xmlns="http://www.w3.org/1999/xhtml"')
    assert transform(sheet, turbohtml.parse_xml("<r><n/></r>")) == (
        '<html xmlns="http://www.w3.org/1999/xhtml"><p/></html>'
    )


def test_transform_element_namespace_expression_error_under_default_namespace_raises() -> None:
    body = '<xsl:template match="n"><xsl:element name="x" namespace="{key(\'k\', \'v\')}"/></xsl:template>'
    with pytest.raises(ValueError, match="undeclared key"):
        _run("<r><n/></r>", _XHTML_ROOT + body, method="xml")


@pytest.mark.parametrize(
    ("body", "source", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:element name="x" namespace="urn:a"/></xsl:template>',
            "<r/>",
            '<x xmlns="urn:a"/>',
            id="literal-namespace",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:element name="x" namespace="{//ns}"/></xsl:template>',
            "<r><ns>urn:b</ns></r>",
            '<x xmlns="urn:b"/>',
            id="avt-namespace",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:element name="p:x" namespace="urn:c"/></xsl:template>',
            "<r/>",
            '<p:x xmlns:p="urn:c"/>',
            id="prefixed-literal-namespace",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:element name="p:x" namespace="{//ns}"/></xsl:template>',
            "<r><ns>urn:d</ns></r>",
            '<p:x xmlns:p="urn:d"/>',
            id="prefixed-avt-namespace",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:element name="p:x" namespace=""/></xsl:template>',
            "<r/>",
            "<x/>",
            id="prefixed-empty-namespace",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:element name="xml:x" namespace="urn:a"/></xsl:template>',
            "<r/>",
            '<ns_1:x xmlns:ns_1="urn:a"/>',
            id="reserved-prefix",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:element name="xml:x"/></xsl:template>',
            "<r/>",
            "<xml:x/>",
            id="xml-prefix-without-namespace",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:element name="x" namespace="http://www.w3.org/XML/1998/namespace"/>'
            "</xsl:template>",
            "<r/>",
            "<xml:x/>",
            id="xml-namespace",
        ),
        pytest.param(
            '<xsl:template match="/"><out xmlns:p="urn:a"><xsl:element name="p:x" namespace="urn:b"/></out>'
            "</xsl:template>",
            "<r/>",
            '<out xmlns:p="urn:a"><p:x xmlns:p="urn:b"/></out>',
            id="prefix-rebound-under-output-ancestor",
        ),
        pytest.param(
            '<xsl:template match="/"><out xmlns="urn:a"><xsl:element name="x" namespace="urn:a"/></out></xsl:template>',
            "<r/>",
            '<out xmlns="urn:a"><x/></out>',
            id="default-already-bound-by-ancestor",
        ),
        pytest.param(
            '<xsl:template match="/"><out xmlns:p="urn:a"><xsl:element name="p:x" namespace="urn:a"/></out>'
            "</xsl:template>",
            "<r/>",
            '<out xmlns:p="urn:a"><p:x/></out>',
            id="prefix-already-bound-by-ancestor",
        ),
    ],
)
def test_transform_xsl_element_namespace_is_declared(body: str, source: str, expected: str) -> None:
    assert _run(source, body, method="xml") == expected


@pytest.mark.parametrize(
    ("declare", "name", "expected"),
    [
        pytest.param('xmlns="urn:d"', "x", '<x xmlns="urn:d"/>', id="stylesheet-default"),
        pytest.param('xmlns:p="urn:e"', "p:x", '<p:x xmlns:p="urn:e"/>', id="stylesheet-prefix"),
    ],
)
def test_transform_xsl_element_without_namespace_uses_stylesheet_binding(
    declare: str, name: str, expected: str
) -> None:
    body = f'<xsl:template match="/"><xsl:element name="{name}"/></xsl:template>'
    assert transform(_sheet(body, method="xml", declare=declare), turbohtml.parse_xml("<r/>")) == expected


def test_transform_xsl_element_name_with_undeclared_prefix_raises() -> None:
    body = '<xsl:template match="/"><xsl:element name="q:x"/></xsl:template>'
    with pytest.raises(ValueError, match="undeclared prefix"):
        _run("<r/>", body, method="xml")


def test_transform_xsl_element_namespace_child_literal_is_undeclared() -> None:
    body = '<xsl:template match="/"><xsl:element name="x" namespace="urn:a"><y/></xsl:element></xsl:template>'
    assert _run("<r/>", body, method="xml") == '<x xmlns="urn:a"><y xmlns=""/></x>'


def test_transform_xsl_element_namespace_child_literal_redeclares_rebound_prefix() -> None:
    body = '<xsl:template match="/"><xsl:element name="p:x" namespace="urn:b"><p:y/></xsl:element></xsl:template>'
    sheet = _sheet(body, method="xml", declare='xmlns:p="urn:a"')
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == '<p:x xmlns:p="urn:b"><p:y xmlns:p="urn:a"/></p:x>'


def test_transform_xsl_element_namespace_applies_attribute_sets() -> None:
    body = (
        '<xsl:attribute-set name="s"><xsl:attribute name="k">v</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><xsl:element name="x" namespace="urn:a" use-attribute-sets="s"/></xsl:template>'
    )
    assert _run("<r/>", body, method="xml") == '<x xmlns="urn:a" k="v"/>'


def test_transform_xsl_element_namespace_declares_in_html() -> None:
    body = '<xsl:template match="/"><xsl:element name="x" namespace="urn:a"/></xsl:template>'
    assert _run("<r/>", body, method="html") == '<x xmlns="urn:a"></x>'


def test_transform_copy_of_no_namespace_element_declaring_empty_default_declares_once() -> None:
    body = '<xsl:template match="n"><xsl:copy-of select="."/></xsl:template>'
    assert _run('<r><n xmlns=""><m/></n></r>', _XHTML_ROOT + body, method="xml").count('xmlns=""') == 1


def test_transform_copy_siblings_under_default_namespace_reuse_source_answers() -> None:
    body = '<xsl:template match="*"><xsl:copy/></xsl:template>'
    result = _run('<r><x xmlns="urn:s"/><a/><c/></r>', _XHTML_ROOT + body, method="xml")
    assert '<a xmlns=""/><c xmlns=""/>' in result


def test_transform_copy_inside_namespaced_ancestor_reuses_source_answers() -> None:
    body = '<xsl:template match="*"><xsl:copy><xsl:apply-templates/></xsl:copy></xsl:template>'
    text = _XHTML_ROOT.replace('select="r/*"', 'select="*/*"') + body
    assert 'xmlns=""' not in _run('<r xmlns="urn:s"><g><a/><c/></g></r>', text, method="xml")


def test_transform_copy_under_default_namespace_stays_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_deep_flat_copy, (500, 2000))


def _deep_flat_copy(depth: int) -> Callable[[], object]:
    source = turbohtml.parse_xml(f'<r xmlns="urn:s">{"<e>" * depth}{"</e>" * depth}</r>')
    body = (
        '<xsl:template match="/"><html xmlns="http://www.w3.org/1999/xhtml">'
        '<xsl:for-each select="//e"><xsl:copy/></xsl:for-each></html></xsl:template>'
    )
    return partial(Transform(_sheet(body, method="xml")), source)


_COPY_ELEMENT: Final[str] = '<xsl:template match="*"><xsl:copy/></xsl:template>'
_IDENTITY: Final[str] = (
    '<xsl:template match="@*|node()"><xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy></xsl:template>'
)
_COPY_PREFIXED: Final[str] = "<xsl:template match=\"*[name()='p:n']\"><xsl:copy/></xsl:template>"


@pytest.mark.parametrize(
    ("source", "body", "select", "declare", "expected"),
    [
        pytest.param(
            '<r xmlns:p="urn:p"><p:n/></r>', _COPY_PREFIXED, "r/*", "", '<p:n xmlns:p="urn:p"/>', id="prefixed-element"
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><n/></r>', _COPY_ELEMENT, "r/*", "", '<n xmlns:p="urn:p"/>', id="unused-ancestor-prefix"
        ),
        pytest.param('<r><n xmlns:p="urn:p"/></r>', _COPY_ELEMENT, "r/*", "", '<n xmlns:p="urn:p"/>', id="own-prefix"),
        pytest.param(
            '<r xmlns:p="urn:p"><n xmlns:p="urn:q"/></r>',
            _COPY_ELEMENT,
            "r/*",
            "",
            '<n xmlns:p="urn:q"/>',
            id="redeclared-prefix",
        ),
        pytest.param(
            '<r xmlns="urn:s"><n/></r>', _COPY_ELEMENT, "*/*", "", '<n xmlns="urn:s"/>', id="default-from-ancestor"
        ),
        pytest.param(
            '<r xmlns="urn:s"><n xmlns=""/></r>', _COPY_ELEMENT, "*/*", "", "<n/>", id="empty-default-shadows"
        ),
        pytest.param(
            '<r xmlns:xml="http://www.w3.org/XML/1998/namespace"><n/></r>',
            _COPY_ELEMENT,
            "r/*",
            "",
            "<n/>",
            id="xml-prefix-declaration",
        ),
        pytest.param(
            '<r xmlns:abc="urn:x"><n/></r>',
            _COPY_ELEMENT,
            "r/*",
            "",
            '<n xmlns:abc="urn:x"/>',
            id="three-letter-prefix",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><n><p:m/></n></r>',
            _COPY_ELEMENT,
            "r/*",
            "",
            '<n xmlns:p="urn:p"/>',
            id="shallow-copy-leaves-children",
        ),
    ],
)
def test_transform_copy_carries_namespace_nodes(
    source: str, body: str, select: str, declare: str, expected: str
) -> None:
    text = f'<xsl:template match="/"><xsl:apply-templates select="{select}"/></xsl:template>{body}'
    assert transform(_sheet(text, method="xml", declare=declare), turbohtml.parse_xml(source)) == expected


@pytest.mark.parametrize(
    ("source", "select", "expected"),
    [
        pytest.param(
            '<r xmlns:p="urn:p"><n><p:m/></n></r>',
            "r/n",
            '<n xmlns:p="urn:p"><p:m/></n>',
            id="ancestor-prefix",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><n p:a="1"/></r>',
            "r/n",
            '<n p:a="1" xmlns:p="urn:p"/>',
            id="prefixed-attribute",
        ),
        pytest.param(
            '<r><n xmlns:p="urn:p"/></r>',
            "r/n",
            '<n xmlns:p="urn:p"/>',
            id="own-prefix-once",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><n p:attribute="1"/></r>',
            "r/n",
            '<n p:attribute="1" xmlns:p="urn:p"/>',
            id="long-prefixed-attribute",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><n p:abc="1"/></r>',
            "r/n",
            '<n p:abc="1" xmlns:p="urn:p"/>',
            id="five-letter-prefixed-attribute",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><n>t</n></r>',
            "r/n/text()",
            "t",
            id="text-node",
        ),
    ],
)
def test_transform_copy_of_carries_namespace_nodes(source: str, select: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:copy-of select="{select}"/></xsl:template>'
    assert transform(_sheet(body, method="xml"), turbohtml.parse_xml(source)) == expected


def test_transform_identity_keeps_namespace_declarations_once() -> None:
    source = '<r xmlns="urn:s" xmlns:p="urn:p"><p:a><b/><p:c x="1"/></p:a></r>'
    assert _run(source, _IDENTITY, method="xml") == source


def test_transform_copy_under_copied_parent_binding_does_not_repeat_declaration() -> None:
    body = (
        f'<xsl:template match="r"><xsl:copy><xsl:apply-templates select="*"/></xsl:copy></xsl:template>{_COPY_PREFIXED}'
    )
    assert _run('<r xmlns:p="urn:p"><p:n/></r>', body, method="xml") == '<r xmlns:p="urn:p"><p:n/></r>'


def test_transform_copy_under_literal_binding_same_uri_does_not_repeat_declaration() -> None:
    body = (
        '<xsl:template match="/"><x xmlns:p="urn:p"><xsl:apply-templates select="r/*"/></x></xsl:template>'
        f"{_COPY_PREFIXED}"
    )
    assert _run('<r xmlns:p="urn:p"><p:n/></r>', body, method="xml") == '<x xmlns:p="urn:p"><p:n/></x>'


def test_transform_copy_under_literal_binding_other_uri_declares_source_uri() -> None:
    body = (
        '<xsl:template match="/"><x xmlns:p="urn:other"><xsl:apply-templates select="r/*"/></x></xsl:template>'
        f"{_COPY_PREFIXED}"
    )
    assert _run('<r xmlns:p="urn:p"><p:n/></r>', body, method="xml") == (
        '<x xmlns:p="urn:other"><p:n xmlns:p="urn:p"/></x>'
    )


def test_transform_verbatim_copy_of_under_copied_parent_is_not_repeated() -> None:
    body = '<xsl:template match="r"><xsl:copy><xsl:copy-of select="n"/></xsl:copy></xsl:template>'
    assert _run('<r xmlns:p="urn:p"><n p:a="1"/></r>', body, method="xml") == ('<r xmlns:p="urn:p"><n p:a="1"/></r>')


def test_transform_copy_from_outside_the_copied_parent_declares_once() -> None:
    body = (
        '<xsl:template match="r"><xsl:copy>'
        "<xsl:apply-templates select=\"//*[name()='p:c']\"/></xsl:copy></xsl:template>"
        "<xsl:template match=\"*[name()='p:c']\"><xsl:copy/></xsl:template>"
    )
    assert _run('<r xmlns:p="urn:p"><a><p:c/></a></r>', body, method="xml") == '<r xmlns:p="urn:p"><p:c/></r>'


def test_transform_copy_nearest_default_namespace_wins() -> None:
    body = (
        '<xsl:template match="/"><out><xsl:for-each select="//*[local-name()=\'m\']"><xsl:copy/></xsl:for-each></out>'
        "</xsl:template>"
    )
    assert _run('<r xmlns="urn:s"><n xmlns="urn:t"><m/></n></r>', body, method="xml") == (
        '<out><m xmlns="urn:t"/></out>'
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            '<r xmlns="urn:s"><n/></r>',
            '<html xmlns="http://www.w3.org/1999/xhtml"><n xmlns="urn:s"/></html>',
            id="namespaced-under-literal-default",
        ),
        pytest.param(
            '<r xmlns="urn:s"><n xmlns=""/></r>',
            '<html xmlns="http://www.w3.org/1999/xhtml"><n xmlns=""/></html>',
            id="no-namespace-under-literal-default",
        ),
    ],
)
def test_transform_copy_default_namespace_under_literal_default(source: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><html xmlns="http://www.w3.org/1999/xhtml">'
        '<xsl:apply-templates select="*/*"/></html></xsl:template>'
        f"{_COPY_ELEMENT}"
    )
    assert _run(source, body, method="xml") == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            '<r xmlns:p="urn:p"><p:n/></r>',
            '<html xmlns="http://www.w3.org/1999/xhtml"><p:n xmlns:p="urn:p" xmlns=""/></html>',
            id="prefixed-element",
        ),
        pytest.param(
            "<r><n/></r>",
            '<html xmlns="http://www.w3.org/1999/xhtml"><n xmlns=""/></html>',
            id="no-declarations-in-source",
        ),
        pytest.param(
            '<r xmlns:p="urn:p"><n/></r>',
            '<html xmlns="http://www.w3.org/1999/xhtml"><n xmlns:p="urn:p" xmlns=""/></html>',
            id="unprefixed-child-of-namespaced-source",
        ),
    ],
)
def test_transform_copy_of_under_literal_default(source: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><html xmlns="http://www.w3.org/1999/xhtml">'
        '<xsl:copy-of select="r/*"/></html></xsl:template>'
    )
    assert _run(source, body, method="xml") == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v"><xsl:apply-templates select="r/*"/></xsl:variable>'
            '<xsl:copy-of select="$v"/></xsl:template>',
            '<p:n xmlns:p="urn:p"/>',
            id="variable",
        ),
        pytest.param(
            '<xsl:template match="/"><out><xsl:element name="1x"><xsl:apply-templates select="r/*"/>'
            "</xsl:element></out></xsl:template>",
            '<out><p:n xmlns:p="urn:p"/></out>',
            id="invalid-element-name",
        ),
    ],
)
def test_transform_copy_in_detached_content_keeps_declarations(body: str, expected: str) -> None:
    sheet = _sheet(body + _COPY_PREFIXED, method="xml")
    assert transform(sheet, turbohtml.parse_xml('<r xmlns:p="urn:p"><p:n/></r>')) == expected


def test_transform_copy_in_attribute_value_contributes_its_string_value() -> None:
    body = (
        '<xsl:template match="/"><out><xsl:attribute name="a"><xsl:apply-templates select="r/*"/></xsl:attribute>'
        "</out></xsl:template>"
    )
    sheet = _sheet(body + _COPY_PREFIXED, method="xml")
    assert transform(sheet, turbohtml.parse_xml('<r xmlns:p="urn:p"><p:n>t</p:n></r>')) == '<out a=""/>'


def test_transform_copy_under_prefixed_declaration_stays_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_deep_prefixed_copy, (500, 2000))


def _deep_prefixed_copy(depth: int) -> Callable[[], object]:
    source = turbohtml.parse_xml(f'<r xmlns:p="urn:p">{"<e>" * depth}{"</e>" * depth}</r>')
    body = (
        '<xsl:template match="/"><html xmlns="http://www.w3.org/1999/xhtml">'
        '<xsl:for-each select="//e"><xsl:copy/></xsl:for-each></html></xsl:template>'
    )
    return partial(Transform(_sheet(body, method="xml")), source)


def test_transform_identity_under_redeclared_prefix_stays_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_deep_redeclared_identity, (25, 100))


def _deep_redeclared_identity(depth: int) -> Callable[[], object]:
    nested = '<a xmlns:p="urn:p">' * depth + "</a>" * depth
    return partial(transform, _sheet(_IDENTITY, method="xml"), turbohtml.parse_xml(f'<r xmlns:p="urn:p">{nested}</r>'))


def test_transform_namespace_dedup_skips_non_matching_ancestor_attributes() -> None:
    # The output parent carries an unrelated attribute and a same-length but different xmlns, so
    # scope lookup scans past both and the child still declares its own prefix.
    body = '<xsl:template match="/"><a foo="1" xmlns:q="urn:q"><p:b xmlns:p="urn:1"/></a></xsl:template>'
    result = _collapse(_run("<r/>", body, method="xml"))
    assert result == '<a xmlns:q="urn:q" foo="1"><p:b xmlns:p="urn:1"/></a>'


def test_transform_namespace_rebinding_to_shorter_uri_redeclares() -> None:
    body = '<xsl:template match="/"><a xmlns:p="urn:11"><p:b xmlns:p="urn:2"/></a></xsl:template>'
    assert _collapse(_run("<r/>", body, method="xml")) == '<a xmlns:p="urn:11"><p:b xmlns:p="urn:2"/></a>'


def test_transform_exclude_result_prefixes_multiple_whitespace_separated() -> None:
    body = '<xsl:template match="/"><out/></xsl:template>'
    declare = 'xmlns:keep="urn:k" xmlns:drop="urn:d" xmlns:drop2="urn:d2" exclude-result-prefixes=" drop  drop2 "'
    result = transform(_sheet(body, method="xml", declare=declare), turbohtml.parse_xml("<r/>"))
    assert _collapse(result) == '<out xmlns:keep="urn:k"/>'


def test_transform_literal_element_keeps_non_xsl_prefixed_attribute() -> None:
    body = '<xsl:template match="/"><out abc:x="1" xmlns:abc="urn:a"/></xsl:template>'
    assert _collapse(_run("<r/>", body, method="xml")) == '<out xmlns:abc="urn:a" abc:x="1"/>'


def test_transform_html_method_keeps_namespace_nodes() -> None:
    body = '<xsl:template match="/"><out xmlns:x="urn:x"/></xsl:template>'
    assert _run("<r/>", body, method="html") == '<out xmlns:x="urn:x"></out>'


def test_transform_literal_element_strips_xsl_directive_attribute() -> None:
    body = '<xsl:template match="/"><out xsl:exclude-result-prefixes="foo">t</out></xsl:template>'
    assert _collapse(_run("<r/>", body, method="xml")) == "<out>t</out>"


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        pytest.param("1. ", "1. ", id="decimal-suffix"),
        pytest.param("(1)", "(1)", id="prefix-and-suffix"),
        pytest.param("~", "~1", id="above-z-separator-is-prefix"),
        pytest.param("001", "001", id="decimal-min-width"),
        pytest.param("a", "a", id="alpha-lower"),
        pytest.param("i", "i", id="roman-lower"),
    ],
)
def test_transform_number_format_tokens(fmt: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:number value="1" format="{fmt}"/></xsl:template>'
    assert _run("<r/>", body) == expected


def test_transform_number_roman_over_4999_falls_back_to_decimal() -> None:
    body = '<xsl:template match="/"><xsl:number value="5000" format="I"/></xsl:template>'
    assert _run("<r/>", body) == "5000"


@pytest.mark.parametrize("fmt", [pytest.param("a", id="alpha"), pytest.param("i", id="roman")])
def test_transform_number_zero_count_falls_back_to_decimal(fmt: str) -> None:
    body = (
        f'<xsl:template match="/"><xsl:for-each select="r/p">'
        f'<xsl:number level="any" count="q" format="{fmt}"/></xsl:for-each></xsl:template>'
    )
    assert _run("<r><p/></r>", body) == "0"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("1 div 0", "Infinity", id="positive-infinity"),
        pytest.param("-1 div 0", "-Infinity", id="negative-infinity"),
        pytest.param("0 div 0", "NaN", id="nan"),
        pytest.param("-3", "-3", id="negative"),
        pytest.param("0.49999999999999994", "0.49999999999999994", id="just-below-one-half"),
    ],
)
def test_transform_number_value_error_inserts_string_value(value: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:number value="{value}" format="(1)"/></xsl:template>'
    assert _run("<r/>", body) == expected


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        pytest.param('format="(1)"', "(12345678901234567741440)", id="prefix-and-suffix"),
        pytest.param('format="a"', "12345678901234567741440", id="alpha-uses-decimal"),
        pytest.param('format="1.a"', "12345678901234567741440", id="first-token-only"),
        pytest.param('format="0000000000000000000000001"', "0012345678901234567741440", id="min-width"),
        pytest.param('grouping-separator="," grouping-size="3"', "12,345,678,901,234,567,741,440", id="grouping"),
    ],
)
def test_transform_number_value_past_long_formats_exact_integer(attributes: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:number value="12345678901234567890123" {attributes}/></xsl:template>'
    assert _run("<r/>", body) == expected


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("9223372036854774784", id="largest-double-below-2-63"),
        pytest.param("9223372036854775808", id="2-63"),
    ],
)
def test_transform_number_value_at_long_boundary_formats_exactly(value: str) -> None:
    body = f'<xsl:template match="/"><xsl:number value="{value}" format="(1)"/></xsl:template>'
    assert _run("<r/>", body) == f"({value})"


def test_transform_literal_element_with_long_attribute_name() -> None:
    body = '<xsl:template match="/"><td colspan="2">x</td></xsl:template>'
    assert _run("<r/>", body, method="xml") == '<td colspan="2">x</td>'


def test_transform_many_equal_priority_templates_document_order() -> None:
    templates = "".join(f'<xsl:template match="x">{index}</xsl:template>' for index in range(6))
    body = f'<xsl:template match="/"><xsl:apply-templates select="r/x"/></xsl:template>{templates}'
    # All six rules share priority 0, so the qsort tiebreak orders them by document
    # position; the last one declared wins.
    assert _run("<r><x/></r>", body) == "5"


def test_transform_equal_priority_tie_break_across_a_higher_priority_rule() -> None:
    # Two equal-priority rules (a, c) separated by a higher-priority one (b): the sort
    # compares the pair with the later-declared rule as the left operand, exercising the
    # other arm of the document-position tiebreak that a plain reversal never reaches.
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/*"/></xsl:template>'
        '<xsl:template match="a" priority="5">A</xsl:template>'
        '<xsl:template match="b" priority="9">B</xsl:template>'
        '<xsl:template match="c" priority="5">C</xsl:template>'
    )
    assert _run("<r><a/><b/><c/></r>", body) == "ABC"


def test_transform_strip_space_removes_whitespace_only_text() -> None:
    body = '<xsl:strip-space elements="p"/><xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template>'
    assert _run("<r><p>  <b>x</b>  </p></r>", body) == "x"


def test_transform_preserve_space_keeps_whitespace() -> None:
    body = (
        '<xsl:strip-space elements="*"/><xsl:preserve-space elements="p"/>'
        '<xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template>'
    )
    assert _run("<r><p> <b>x</b> </p></r>", body) == " x "


def test_transform_strip_space_honors_xml_space_preserve() -> None:
    body = '<xsl:strip-space elements="p"/><xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template>'
    assert _run('<r><p xml:space="preserve"> <b>x</b> </p></r>', body) == " x "


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param('<r xml:space="preserve"><p xml:space="default"> <b>x</b> </p></r>', "x", id="nearer-default"),
        pytest.param('<r xml:space="preserve"><p xml:space="other"> <b>x</b> </p></r>', " x ", id="other-inherits"),
    ],
)
def test_transform_strip_space_nearest_xml_space_decides(source: str, expected: str) -> None:
    body = '<xsl:strip-space elements="p"/><xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template>'
    assert _run(source, body) == expected


@pytest.mark.parametrize(
    ("declare", "template", "expected"),
    [
        pytest.param("", "<out> <b/> </out>", "<out><b/></out>", id="stripped"),
        pytest.param(
            "", '<out xml:space="preserve"> <b/> </out>', '<out xml:space="preserve"> <b/> </out>', id="literal"
        ),
        pytest.param('xml:space="preserve"', "<out> <b/> </out>", "<out> <b/> </out>", id="stylesheet"),
        pytest.param(
            'xml:space="preserve"',
            '<out> <c xml:space="default"> <b/> </c> <d xml:space="other"> <b/> </d></out>',
            '<out> <c xml:space="default"><b/></c> <d xml:space="other"> <b/> </d></out>',
            id="nearer-default",
        ),
        pytest.param(
            "",
            '<out><xsl:if test="1" xml:space="preserve"> <b/> </xsl:if></out>',
            "<out> <b/> </out>",
            id="instruction",
        ),
        pytest.param('xml:space="preserve"', "<out> <!--c--> <b/></out>", "<out>  <b/></out>", id="around-comment"),
        pytest.param(
            'xml:space="preserve"',
            '\t<xsl:param name="p"/><!--c-->\n<xsl:param name="q"/> <out/>',
            " <out/>",
            id="before-param",
        ),
        pytest.param(
            'xml:space="preserve"',
            '<out><xsl:for-each select="r/i">\t<xsl:sort select="."/>\n<xsl:value-of select="."/></xsl:for-each></out>',
            "<out>\na\nb</out>",
            id="before-sort",
        ),
    ],
)
def test_transform_xml_space_keeps_stylesheet_whitespace(declare: str, template: str, expected: str) -> None:
    sheet = _sheet(f'<xsl:template match="/">{template}</xsl:template>', method="xml", declare=declare)
    assert Transform(sheet)(turbohtml.parse_xml("<r><i>b</i><i>a</i></r>")) == expected


def test_transform_strip_space_prefixed_wildcard() -> None:
    body = '<xsl:strip-space elements="n:*"/><xsl:template match="/"><xsl:apply-templates/></xsl:template>'
    sheet = _sheet(body, declare='xmlns:n="urn:n"')
    assert Transform(sheet)(turbohtml.parse_xml('<doc><n:p xmlns:n="urn:n"> <b>x</b> </n:p></doc>')) == "x"


def test_transform_strip_space_leaves_source_tree_unchanged() -> None:
    source = turbohtml.parse_xml("<r><p>  <b>x</b>  </p></r>")
    root = source.root
    assert root is not None
    before = len(root.children[0].children)
    body = '<xsl:strip-space elements="p"/><xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template>'
    transform(_sheet(body), source)
    assert len(root.children[0].children) == before


def test_transform_strip_space_requires_elements_attribute() -> None:
    with pytest.raises(ValueError, match="requires an elements attribute"):
        _run("<r/>", '<xsl:strip-space/><xsl:template match="/">x</xsl:template>')


def test_transform_attribute_set_applied_to_literal_element() -> None:
    body = (
        '<xsl:attribute-set name="s"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><out xsl:use-attribute-sets="s">x</out></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out a="1">x</out>'


def test_transform_attribute_set_uses_rebound_xslt_prefix() -> None:
    body = (
        '<xsl:attribute-set name="s"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><out xmlns:t="http://www.w3.org/1999/XSL/Transform" '
        't:aaaaaaaaaaaaaaaaaa="ignored" t:use-attribute-sets="s"/></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out a="1"/>'


def test_transform_unbound_attribute_prefix_is_literal() -> None:
    body = (
        '<xsl:template match="/"><out xmlns:t="http://www.w3.org/1999/XSL/Transform" xmlns:u="urn:literal" '
        'u:use-attribute-sets="s"/></xsl:template>'
    )
    sheet = _sheet(body, method="html")
    out = sheet.find("out")
    assert out is not None
    del out.attrs["xmlns:u"]
    assert 'u:use-attribute-sets="s"' in transform(sheet, turbohtml.parse_xml("<r/>"))


def test_transform_attribute_set_own_attribute_overrides_set() -> None:
    body = (
        '<xsl:attribute-set name="s"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><out a="2" xsl:use-attribute-sets="s"/></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out a="2"/>'


def test_transform_attribute_set_chains_via_use_attribute_sets() -> None:
    body = (
        '<xsl:attribute-set name="base"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:attribute-set name="s" use-attribute-sets="base">'
        '<xsl:attribute name="b">2</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><out xsl:use-attribute-sets="s"/></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out a="1" b="2"/>'


def test_transform_attribute_set_on_xsl_element() -> None:
    body = (
        '<xsl:attribute-set name="s"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><xsl:element name="out" use-attribute-sets="s"/></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out a="1"/>'


def test_transform_attribute_set_on_xsl_copy() -> None:
    body = (
        '<xsl:attribute-set name="s"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><xsl:apply-templates select="r"/></xsl:template>'
        '<xsl:template match="r"><xsl:copy use-attribute-sets="s"/></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<r a="1"/>'


def test_transform_attribute_set_requires_name() -> None:
    body = (
        '<xsl:attribute-set><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/">x</xsl:template>'
    )
    with pytest.raises(ValueError, match="attribute-set requires a name"):
        _run("<r/>", body)


def _attribute_set_chain(length: int, *, reverse: bool = False) -> str:
    sets = [f'<xsl:attribute-set name="s{index}" use-attribute-sets="s{index + 1}"/>' for index in range(length - 1)]
    sets.append(
        f'<xsl:attribute-set name="s{length - 1}"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
    )
    return "".join(reversed(sets) if reverse else sets)


_CYCLE_HINT: Final[str] = "; remove one of these use-attribute-sets references"


@pytest.mark.parametrize(
    ("sets", "expected"),
    [
        pytest.param(
            '<xsl:attribute-set name="s" use-attribute-sets="s"/>',
            f"ValueError: circular xsl:attribute-set reference: s -> s{_CYCLE_HINT}",
            id="self",
        ),
        pytest.param(
            '<xsl:attribute-set name="s" use-attribute-sets="t"/><xsl:attribute-set name="t" use-attribute-sets="s"/>',
            f"ValueError: circular xsl:attribute-set reference: s -> t -> s{_CYCLE_HINT}",
            id="mutual",
        ),
        pytest.param(
            '<xsl:attribute-set name="s" use-attribute-sets="t"/><xsl:attribute-set name="t" use-attribute-sets="u"/>'
            '<xsl:attribute-set name="u" use-attribute-sets="t"/>',
            f"ValueError: circular xsl:attribute-set reference: t -> u -> t{_CYCLE_HINT}",
            id="cycle-below-entry",
        ),
        pytest.param(
            '<xsl:attribute-set name="s"/><xsl:attribute-set name="s" use-attribute-sets="t"/>'
            '<xsl:attribute-set name="t" use-attribute-sets="s"/>',
            f"ValueError: circular xsl:attribute-set reference: s -> t -> s{_CYCLE_HINT}",
            id="cycle-through-redefinition",
        ),
        pytest.param(
            '<xsl:attribute-set name="s" use-attribute-sets="t"/><xsl:attribute-set name="s"/>'
            '<xsl:attribute-set name="t" use-attribute-sets="s"/>',
            f"ValueError: circular xsl:attribute-set reference: s -> t -> s{_CYCLE_HINT}",
            id="cycle-through-earlier-definition",
        ),
        pytest.param(
            f"""{
                "".join(
                    f'<xsl:attribute-set name="{name}" use-attribute-sets="s{index} s{index}"/>'
                    for index, name in enumerate(["s", *(f"s{level}" for level in range(60))])
                )
            }"""
            """<xsl:attribute-set name="s60"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>""",
            '<?xml version="1.0"?>\n<out a="1"/>',
            id="shared-sets-apply-once",
        ),
    ],
)
def test_transform_attribute_set_chain_ends_cleanly(sets: str, expected: str) -> None:
    # a regression overflows the C stack or never finishes, so a subprocess turns it into a failed assertion
    stylesheet = _oracle_sheet(f'{sets}<xsl:template match="/"><out xsl:use-attribute-sets="s"/></xsl:template>')
    code = (
        "import sys\nfrom turbohtml import parse_xml\nfrom turbohtml.transform import transform\n"
        "try:\n    print(transform(parse_xml(sys.stdin.read()), parse_xml('<r/>')))\n"
        "except ValueError as exc:\n    print(f'ValueError: {exc}')\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed interpreter and script
        [sys.executable, "-c", code], input=stylesheet, capture_output=True, text=True, timeout=60, check=False
    )
    assert (result.returncode, result.stdout.strip()) == (0, expected)


def test_transform_attribute_set_unused_cycle_raises() -> None:
    body = '<xsl:attribute-set name="a" use-attribute-sets="a"/><xsl:template match="/">x</xsl:template>'
    with pytest.raises(ValueError, match=re.escape(f"circular xsl:attribute-set reference: a -> a{_CYCLE_HINT}")):
        Transform(_sheet(body))


@pytest.mark.parametrize(
    "sets",
    [
        pytest.param(_attribute_set_chain(401), id="declared-in-order"),
        pytest.param(_attribute_set_chain(401, reverse=True), id="declared-reversed"),
    ],
)
def test_transform_attribute_set_chain_past_limit_raises(sets: str) -> None:
    with pytest.raises(RecursionError, match="xsl:attribute-set 's0' exceeds the nesting limit of 400 levels"):
        Transform(_sheet(sets))


def test_transform_attribute_set_chain_counts_toward_template_nesting() -> None:
    body = f'{_attribute_set_chain(400)}<xsl:template match="/"><out xsl:use-attribute-sets="s0"/></xsl:template>'
    with pytest.raises(RecursionError, match="xsl:attribute-set 's399' exceeds the nesting limit of 400 levels"):
        _run("<r/>", body, method="xml")


def test_transform_attribute_set_used_twice_keeps_last_value() -> None:
    # the section 7.1.4 expansion is a, b, a: b's x replaces a's, then the second a's x replaces b's
    body = (
        '<xsl:attribute-set name="s" use-attribute-sets="a b a"/>'
        '<xsl:attribute-set name="a"><xsl:attribute name="x">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:attribute-set name="b"><xsl:attribute name="x">2</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><out xsl:use-attribute-sets="s"/></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out x="1"/>'


def test_transform_attribute_set_shared_by_siblings_is_not_a_cycle() -> None:
    # two parents reach v, which is not a cycle
    body = (
        '<xsl:attribute-set name="s" use-attribute-sets="t u"/>'
        '<xsl:attribute-set name="t" use-attribute-sets="v"/>'
        '<xsl:attribute-set name="u" use-attribute-sets="v"/>'
        '<xsl:attribute-set name="v"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><out xsl:use-attribute-sets="s"/></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out a="1"/>'


_LAST_T_DEFINITION: Final[str] = (
    '<xsl:attribute-set name="t"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
)
_ROOT_TEMPLATE: Final[str] = '<xsl:template match="/"><out xsl:use-attribute-sets="s"/></xsl:template>'


def _repeated_references(count: int) -> str:
    definitions = '<xsl:attribute-set name="t"/>' * count
    uses = "t " * count
    return f'{definitions}{_LAST_T_DEFINITION}<xsl:attribute-set name="s" use-attribute-sets="{uses}"/>{_ROOT_TEMPLATE}'


def _redefined_users(count: int) -> str:
    definitions = '<xsl:attribute-set name="t"/>' * count
    users = '<xsl:attribute-set name="u" use-attribute-sets="t"/>' * count
    return (
        f'{definitions}{_LAST_T_DEFINITION}{users}<xsl:attribute-set name="s" use-attribute-sets="u"/>{_ROOT_TEMPLATE}'
    )


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(_repeated_references, id="name-repeated"),
        pytest.param(_redefined_users, id="users-redefined"),
    ],
)
def test_transform_attribute_set_redefinitions_scale_linearly(
    build: Callable[[int], str], work_steps: WorkSteps
) -> None:
    assert _collapse(_run("<r/>", build(3), method="xml")) == '<out a="1"/>'

    def transform_call(count: int) -> Callable[[], object]:
        return partial(Transform(_sheet(build(count), method="xml")), parse_xml("<r/>"))

    work_steps.assert_linear(transform_call, (300, 1200))


def test_transform_namespace_alias_remaps_result_namespace() -> None:
    body = (
        '<xsl:namespace-alias stylesheet-prefix="a" result-prefix="xsl"/>'
        '<xsl:template match="/"><a:out/></xsl:template>'
    )
    declare = 'xmlns:a="urn:alias"'
    result = _collapse(transform(_sheet(body, method="xml", declare=declare), turbohtml.parse_xml("<r/>")))
    assert result == '<a:out xmlns:a="http://www.w3.org/1999/XSL/Transform"/>'


def test_transform_namespace_alias_requires_both_prefixes() -> None:
    body = '<xsl:namespace-alias stylesheet-prefix="a"/><xsl:template match="/">x</xsl:template>'
    with pytest.raises(ValueError, match="stylesheet-prefix and result-prefix"):
        transform(_sheet(body, declare='xmlns:a="urn:a"'), turbohtml.parse_xml("<r/>"))


def test_transform_namespace_alias_undeclared_result_prefix() -> None:
    body = '<xsl:namespace-alias stylesheet-prefix="a" result-prefix="zz"/><xsl:template match="/">x</xsl:template>'
    with pytest.raises(ValueError, match="result-prefix is not a declared namespace"):
        transform(_sheet(body, declare='xmlns:a="urn:a"'), turbohtml.parse_xml("<r/>"))


def test_transform_attribute_with_namespace_generates_prefix() -> None:
    body = (
        '<xsl:template match="/"><out>'
        '<xsl:attribute name="thing" namespace="urn:z">v</xsl:attribute></out></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out xmlns:ns_1="urn:z" ns_1:thing="v"/>'


def test_transform_attribute_with_namespace_reuses_existing_prefix() -> None:
    body = (
        '<xsl:template match="/"><out xmlns:z="urn:z">'
        '<xsl:attribute name="thing" namespace="urn:z">v</xsl:attribute></out></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out xmlns:z="urn:z" z:thing="v"/>'


@pytest.mark.parametrize("name", ["a", "p:a"])
def test_transform_attribute_empty_namespace_keeps_local_name(name: str) -> None:
    body = (
        f'<xsl:template match="/"><out xmlns:p="urn:p"><xsl:attribute name="{name}" namespace="">v</xsl:attribute>'
        "</out></xsl:template>"
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out xmlns:p="urn:p" a="v"/>'


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        pytest.param(
            '<out><xsl:attribute name="p:j" xmlns:p="urn:a">v</xsl:attribute></out>',
            '<out xmlns:p="urn:a" p:j="v"/>',
            id="declared-on-instruction",
        ),
        pytest.param(
            '<out xmlns:p="urn:a"><xsl:attribute name="p:j">v</xsl:attribute></out>',
            '<out xmlns:p="urn:a" p:j="v"/>',
            id="bound-on-element",
        ),
        pytest.param(
            '<p:out xmlns:p="urn:b"><xsl:attribute name="p:j" xmlns:p="urn:a">v</xsl:attribute></p:out>',
            '<p:out xmlns:p="urn:b" xmlns:ns_1="urn:a" ns_1:j="v"/>',
            id="element-rebinds-prefix",
        ),
        pytest.param(
            "<out xmlns:p=\"urn:a\"><xsl:attribute name=\"{concat('p', ':j')}\">v</xsl:attribute></out>",
            '<out xmlns:p="urn:a" p:j="v"/>',
            id="computed-name",
        ),
        pytest.param(
            '<out xmlns:p="urn:a" xmlns:q="urn:a"><xsl:attribute name="p:j">1</xsl:attribute>'
            '<xsl:attribute name="q:j">2</xsl:attribute></out>',
            '<out xmlns:p="urn:a" xmlns:q="urn:a" p:j="2"/>',
            id="same-expanded-name-replaces",
        ),
        pytest.param(
            '<out xmlns:p="urn:a" xsl:exclude-result-prefixes="p"><xsl:attribute name="p:j">v</xsl:attribute></out>',
            '<out xmlns:p="urn:a" p:j="v"/>',
            id="excluded-prefix",
        ),
        pytest.param(
            '<out><xsl:attribute name="xml:lang">en</xsl:attribute></out>',
            '<out xml:lang="en"/>',
            id="xml-prefix",
        ),
    ],
)
def test_transform_attribute_prefix_uses_stylesheet_binding(template: str, expected: str) -> None:
    body = f'<xsl:template match="/">{template}</xsl:template>'
    assert _collapse(_run("<r/>", body, method="xml")) == expected


@pytest.mark.parametrize("name", ["z:j", "{concat('z', ':j')}"])
def test_transform_attribute_name_with_undeclared_prefix_is_dropped(name: str) -> None:
    body = f'<xsl:template match="/"><out><xsl:attribute name="{name}">v</xsl:attribute></out></xsl:template>'
    assert _collapse(_run("<r/>", body, method="xml")) == "<out/>"


def test_transform_number_multiple_levels() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//sec"/></xsl:template>'
        '<xsl:template match="sec">[<xsl:number level="multiple" count="sec" format="1.1"/>]</xsl:template>'
    )
    result = _run("<doc><sec><sec/><sec/></sec><sec/></doc>", body)
    assert result == "[1][1.1][1.2][2]"


def test_transform_number_multiple_numbers_every_level_past_chain_limit() -> None:
    depth = 135
    source = f"{'<e>' * (depth - 1)}<leaf/>{'</e>' * (depth - 1)}"
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//leaf"/></xsl:template>'
        '<xsl:template match="leaf"><xsl:number level="multiple" count="*" format="1."/></xsl:template>'
    )
    assert _run(source, body) == "1." * depth


def test_transform_number_multiple_attribute_past_chain_limit() -> None:
    depth = 135
    source = f'{"<e>" * (depth - 1)}<leaf a="1"/>{"</e>" * (depth - 1)}'
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//leaf/@a"/></xsl:template>'
        '<xsl:template match="@a"><xsl:number level="multiple" count="*|@*" format="1."/></xsl:template>'
    )
    assert _run(source, body) == "1." * (depth + 1)


def test_transform_number_level_any() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//x"/></xsl:template>'
        '<xsl:template match="x">[<xsl:number level="any" count="x"/>]</xsl:template>'
    )
    assert _run("<doc><g><x/><x/></g><x/></doc>", body) == "[1][2][3]"


def test_transform_number_level_any_from_resets() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//x"/></xsl:template>'
        '<xsl:template match="x">[<xsl:number level="any" from="g" count="x"/>]</xsl:template>'
    )
    assert _run("<doc><x/><g><x/><x/></g></doc>", body) == "[1][1][2]"


def test_transform_number_single_with_count_and_from() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//x"/></xsl:template>'
        '<xsl:template match="x">[<xsl:number level="single" from="g" count="x"/>]</xsl:template>'
    )
    assert _run("<doc><g><x/><x/></g></doc>", body) == "[1][2]"


def test_transform_number_single_from_excludes_when_no_match() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//x"/></xsl:template>'
        '<xsl:template match="x">[<xsl:number level="single" from="none" count="y"/>]</xsl:template>'
    )
    assert _run("<doc><x/></doc>", body) == "[]"


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        pytest.param("3", "1.234.567", id="size-3"),
        pytest.param("1", "1.2.3.4.5.6.7", id="size-1"),
        pytest.param("0", "1234567", id="size-0-disables"),
        pytest.param("-1", "1234567", id="negative-disables"),
        pytest.param("99", "1234567", id="too-large-no-split"),
        pytest.param("bad", "1234567", id="non-numeric-disables"),
    ],
)
def test_transform_number_grouping(size: str, expected: str) -> None:
    body = (
        f'<xsl:template match="/"><xsl:number value="1234567" grouping-separator="." '
        f'grouping-size="{size}"/></xsl:template>'
    )
    assert _run("<r/>", body) == expected


def test_transform_number_grouping_needs_separator() -> None:
    body = '<xsl:template match="/"><xsl:number value="1234" grouping-size="3"/></xsl:template>'
    assert _run("<r/>", body) == "1234"


def test_transform_number_multi_token_format_reuses_last() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//s"/></xsl:template>'
        '<xsl:template match="s">[<xsl:number level="multiple" count="s" format="A-1"/>]</xsl:template>'
    )
    assert _run("<d><s><s><s/></s></s></d>", body) == "[A][A-1][A-1-1]"


@pytest.mark.parametrize(
    "source", [pytest.param("&lt;x>", id="escaped"), pytest.param("<![CDATA[<x>]]>", id="literal-cdata")]
)
def test_transform_cdata_section_elements_wraps_text(source: str) -> None:
    body = f'<xsl:output cdata-section-elements="d"/><xsl:template match="/"><d>{source}</d></xsl:template>'
    assert _canon(transform(_sheet(body, method=""), turbohtml.parse_xml("<r/>"))) == "<d><![CDATA[<x>]]></d>"


def _canon(text: str) -> str:
    # Drop the XML declaration and inter-tag whitespace, as the conformance harness compares.
    return _collapse(_CANON_PATTERN.sub("", text))


_SVG_NS: Final[str] = "http://www.w3.org/2000/svg"


@pytest.mark.parametrize(
    ("output", "body", "expected"),
    [
        pytest.param('method="html" cdata-section-elements="p"', "<p>a&lt;b</p>", "<p>a&lt;b</p>", id="html-p"),
        pytest.param(
            'method="html" cdata-section-elements="o"',
            "<o>a<xsl:text>&gt;</xsl:text></o>",
            "<o>a&gt;</o>",
            id="html-unknown-element",
        ),
        pytest.param(
            'method="html" cdata-section-elements="script style"',
            "<script>if (a &lt; b) x()</script><style>a</style>",
            "<script>if (a < b) x()</script><style>a</style>",
            id="html-raw-text",
        ),
        pytest.param(
            f'method="html" cdata-section-elements="svg:text" xmlns:svg="{_SVG_NS}"',
            f'<svg:svg xmlns:svg="{_SVG_NS}"><svg:text>a&lt;b</svg:text></svg:svg>',
            f'<svg:svg xmlns:svg="{_SVG_NS}"><svg:text>a&lt;b</svg:text></svg:svg>',
            id="html-prefixed-namespace",
        ),
        pytest.param(
            f'method="html" cdata-section-elements="text" xmlns="{_SVG_NS}"',
            f'<svg xmlns="{_SVG_NS}"><text>a&lt;b</text></svg>',
            f'<svg xmlns="{_SVG_NS}"><text>a&lt;b</text></svg>',
            id="html-default-namespace",
        ),
        pytest.param(
            'method="html" cdata-section-elements="h:p" xmlns:h="http://www.w3.org/1999/xhtml"',
            '<h:p xmlns:h="http://www.w3.org/1999/xhtml">a&lt;b</h:p>',
            '<h:p xmlns:h="http://www.w3.org/1999/xhtml">a&lt;b</h:p>',
            id="html-xhtml-namespace",
        ),
        pytest.param(
            'cdata-section-elements="x p" xmlns="urn:q"',
            '<html xmlns=""><x xmlns="urn:q">a&lt;b<p xmlns="">c&lt;d</p></x></html>',
            '<html xmlns=""><x xmlns="urn:q">a&lt;b<p xmlns="">c&lt;d</p></x></html>',
            id="default-html-declared-namespace",
        ),
        pytest.param(
            'cdata-section-elements="p"', "<html><p>a&lt;b</p></html>", "<html><p>a&lt;b</p></html>", id="default-html"
        ),
        pytest.param(
            'cdata-section-elements="p"',
            "<HTML><p>a&lt;b</p></HTML>",
            "<HTML><p>a&lt;b</p></HTML>",
            id="default-html-upper",
        ),
        pytest.param(
            'omit-xml-declaration="yes" cdata-section-elements="p"',
            "<root><p>a&lt;b</p></root>",
            "<root><p><![CDATA[a<b]]></p></root>",
            id="default-xml",
        ),
        pytest.param(
            'method="xml" omit-xml-declaration="yes" cdata-section-elements="o"',
            "<o>a&lt;b</o>",
            "<o><![CDATA[a<b]]></o>",
            id="xml",
        ),
        pytest.param('method="text" cdata-section-elements="o"', "<o>a&lt;b</o>z", "a<bz", id="text"),
        pytest.param(
            f'method="html" cdata-section-elements="svg:text p" xmlns:svg="{_SVG_NS}"',
            f'<p>x]]&gt;y</p><svg:text xmlns:svg="{_SVG_NS}">x]]&gt;y</svg:text>',
            f'<p>x]]&gt;y</p><svg:text xmlns:svg="{_SVG_NS}">x]]&gt;y</svg:text>',
            id="html-section-end",
        ),
        pytest.param(
            f'method="html" cdata-section-elements="svg:text" xmlns:svg="{_SVG_NS}"',
            f'<svg:text xmlns:svg="{_SVG_NS}">a&gt;b</svg:text>',
            f'<svg:text xmlns:svg="{_SVG_NS}">a&gt;b</svg:text>',
            id="html-greater-than",
        ),
        pytest.param(
            'method="xml" omit-xml-declaration="yes" cdata-section-elements="a:c" xmlns:a="urn:x"',
            '<b:c xmlns:b="urn:x">t</b:c><a:c xmlns:a="urn:y">u</a:c>',
            '<b:c xmlns:b="urn:x"><![CDATA[t]]></b:c><a:c xmlns:a="urn:y">u</a:c>',
            id="expanded-name-prefixed",
        ),
        pytest.param(
            'method="xml" omit-xml-declaration="yes" cdata-section-elements="c" xmlns="urn:x"',
            '<r><c xmlns="urn:x">t</c><c>u</c></r>',
            '<r><c xmlns="urn:x"><![CDATA[t]]></c><c>u</c></r>',
            id="expanded-name-default-namespace",
        ),
        pytest.param(
            'method="xml" omit-xml-declaration="yes" cdata-section-elements="c"',
            '<r><c xmlns="urn:x">t</c><c>u</c></r>',
            '<r><c xmlns="urn:x">t</c><c><![CDATA[u]]></c></r>',
            id="expanded-name-no-namespace",
        ),
        pytest.param(
            'method="xml" omit-xml-declaration="yes" cdata-section-elements="xml:c c"',
            '<r><xsl:element name="xml:c">t</xsl:element><xsl:element name="c" namespace="urn:x">u</xsl:element></r>',
            '<r><xml:c><![CDATA[t]]></xml:c><c xmlns="urn:x">u</c></r>',
            id="expanded-name-xml-prefix",
        ),
        pytest.param(
            f'method="xml" omit-xml-declaration="yes" cdata-section-elements="s:text" xmlns:s="{_SVG_NS}"',
            f'<xsl:element name="text" namespace="{_SVG_NS}">t</xsl:element>',
            f'<text xmlns="{_SVG_NS}"><![CDATA[t]]></text>',
            id="expanded-name-foreign",
        ),
        pytest.param(
            'method="xml" omit-xml-declaration="yes" cdata-section-elements="text"',
            f'<xsl:element name="text" namespace="{_SVG_NS}">t</xsl:element>',
            f'<text xmlns="{_SVG_NS}">t</text>',
            id="expanded-name-foreign-other",
        ),
        pytest.param(
            'method="xml" omit-xml-declaration="yes" cdata-section-elements="p"',
            "<p>x]]&gt;y</p>",
            "<p><![CDATA[x]]]]><![CDATA[>y]]></p>",
            id="xml-section-end",
        ),
        pytest.param(
            'method="html" cdata-section-elements="p"',
            '<p><xsl:text disable-output-escaping="yes">&lt;b</xsl:text></p>',
            "<p>&lt;b</p>",
            id="html-disable-output-escaping",
        ),
        pytest.param(
            'method="xml" omit-xml-declaration="yes" cdata-section-elements="p"',
            '<p><xsl:text disable-output-escaping="yes">&lt;b</xsl:text></p>',
            "<p><![CDATA[<b]]></p>",
            id="xml-disable-output-escaping",
        ),
        pytest.param(
            'method="html" cdata-section-elements="p"',
            "<p>a<xsl:value-of select=\"'b'\"/>c</p>",
            "<p>abc</p>",
            id="html-adjacent-text",
        ),
    ],
)
def test_cdata_section_elements_per_output_method(output: str, body: str, expected: str) -> None:
    # XSLT 1.0 section 16 gives cdata-section-elements to the xml method alone; an HTML parser reads `<![CDATA[`
    # outside foreign content as a comment ending at the first `>`, so the html method writes escaped text everywhere
    sheet = _sheet(f'<xsl:output {output}/><xsl:template match="/">{body}</xsl:template>', method="")
    assert transform(sheet, parse_xml("<r/>")) == expected


@pytest.mark.parametrize(
    ("output", "body", "source", "text"),
    [
        pytest.param(
            "",
            '<xsl:copy-of select="."/>',
            '<p xmlns="urn:x"><![CDATA[a><img src=x onerror=alert(1)>]]></p>',
            "a&gt;&lt;img src=x onerror=alert(1)&gt;",
            id="copied-section",
        ),
        pytest.param(
            'cdata-section-elements="x:p" xmlns:x="urn:x"',
            '<x:p xmlns:x="urn:x"><xsl:value-of select="/r"/></x:p>',
            "<r>a&gt;&lt;img src=x onerror=alert(1)&gt;</r>",
            "a&gt;&lt;img src=x onerror=alert(1)&gt;",
            id="listed-element",
        ),
    ],
)
def test_html_output_writes_no_cdata_section(output: str, body: str, source: str, text: str) -> None:
    # outside svg and math an HTML parser ends `<![CDATA[` at the first `>`, so a section would let its text be markup
    sheet = _sheet(f'<xsl:output method="html" {output}/><xsl:template match="/">{body}</xsl:template>', method="")
    result = transform(sheet, parse_xml(source))
    assert "<![CDATA[" not in result
    assert text in result
    assert turbohtml.parse(result).xpath("//*[@onerror]") == []


def test_cdata_section_elements_union_of_outputs() -> None:
    # XSLT 1.0 section 16: the effective cdata-section-elements is the union of every xsl:output's list
    sheet = _sheet(
        '<xsl:output cdata-section-elements="c e f g" xmlns="urn:x"/><xsl:output cdata-section-elements="d"/>'
        '<xsl:template match="/"><r><c xmlns="urn:x">t</c><d>u</d><c>v</c></r></xsl:template>',
        method="xml",
    )
    expected = '<r><c xmlns="urn:x"><![CDATA[t]]></c><d><![CDATA[u]]></d><c>v</c></r>'
    assert transform(sheet, parse_xml("<r/>")) == expected


def test_cdata_section_elements_undeclared_prefix() -> None:
    sheet = _sheet('<xsl:output cdata-section-elements="a:c"/><xsl:template match="/"/>', method="xml")
    with pytest.raises(ValueError, match="cdata-section-elements uses an undeclared namespace prefix"):
        transform(sheet, parse_xml("<r/>"))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param('<p><xsl:copy-of select="r/x/node()"/></p>', "<p>a&lt;b</p>", id="html-element"),
        pytest.param('<xsl:copy-of select="r/x/node()"/>', "a&lt;b", id="top-level"),
        pytest.param(
            f'<svg:text xmlns:svg="{_SVG_NS}"><xsl:copy-of select="r/y/node()"/></svg:text>',
            f'<svg:text xmlns:svg="{_SVG_NS}">c&gt;d</svg:text>',
            id="written-as-xml",
        ),
    ],
)
def test_html_output_copied_cdata_section(body: str, expected: str) -> None:
    # the html method writes a copied CDATA section as text, which reads the same inside and outside foreign content
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="html")
    assert transform(sheet, parse_xml("<r><x><![CDATA[a<b]]></x><y><![CDATA[c>d]]></y></r>")) == expected


@pytest.mark.parametrize(
    ("declare", "body", "expected"),
    [
        pytest.param(
            'xmlns:axsl="urn:X"',
            '<xsl:namespace-alias stylesheet-prefix="axsl" result-prefix="xsl"/>'
            '<xsl:template match="/"><o><axsl:a/><axsl:b xmlns:axsl="urn:Y"/><z:c xmlns:z="urn:X" z:d="1"/></o>'
            "</xsl:template>",
            '<o xmlns:axsl="http://www.w3.org/1999/XSL/Transform"><axsl:a/><axsl:b xmlns:axsl="urn:Y"/>'
            '<z:c xmlns:z="http://www.w3.org/1999/XSL/Transform" z:d="1"/></o>',
            id="namespace-uri-not-prefix",
        ),
        pytest.param(
            'xmlns:b="urn:B"',
            '<xsl:namespace-alias xmlns:a="urn:A" stylesheet-prefix="a" result-prefix="b"/>'
            '<xsl:template match="/"><a:o xmlns:a="urn:A"/></xsl:template>',
            '<a:o xmlns:a="urn:B" xmlns:b="urn:B"/>',
            id="prefix-declared-on-alias",
        ),
        pytest.param(
            'xmlns:b="urn:B"',
            '<xsl:namespace-alias stylesheet-prefix="zz" result-prefix="b"/>'
            '<xsl:template match="/"><o/></xsl:template>',
            '<o xmlns:b="urn:B"/>',
            id="undeclared-stylesheet-prefix",
        ),
        pytest.param(
            'xmlns:a="urn:A" xmlns:b="urn:B" xmlns:c="urn:C"',
            '<xsl:namespace-alias stylesheet-prefix="a" result-prefix="b"/>'
            '<xsl:namespace-alias stylesheet-prefix="a" result-prefix="c"/>'
            '<xsl:template match="/"><a:o/></xsl:template>',
            '<a:o xmlns:a="urn:C" xmlns:b="urn:B" xmlns:c="urn:C"/>',
            id="last-of-same-precedence",
        ),
        pytest.param(
            'xmlns:q="urn:Q" xmlns:p="urn:P" xmlns:r="urn:R" xmlns:s="urn:S"',
            '<xsl:namespace-alias stylesheet-prefix="q" result-prefix="#default"/>'
            '<xsl:namespace-alias stylesheet-prefix="r" result-prefix="s"/><xsl:template match="/">'
            '<q:o q:a="1" p:b="2" r:c="3" xml:lang="en" d="4"><q:i/><p:k/><r:m/></q:o></xsl:template>',
            '<o xmlns:p="urn:P" xmlns:r="urn:S" xmlns:s="urn:S" a="1" p:b="2" r:c="3" xml:lang="en" d="4">'
            "<i/><p:k/><r:m/></o>",
            id="result-default-without-default",
        ),
        pytest.param(
            'xmlns:q="urn:Q"',
            '<xsl:namespace-alias stylesheet-prefix="q" result-prefix="#default"/><xsl:template match="/">'
            '<w xmlns="urn:W"><q:o><q:i/></q:o><i xmlns="urn:Q"/></w></xsl:template>',
            '<w xmlns="urn:W"><o xmlns=""><i/></o><i xmlns=""/></w>',
            id="result-default-without-default-under-default",
        ),
        pytest.param(
            'xmlns:s="urn:S"',
            '<xsl:namespace-alias stylesheet-prefix="#default" result-prefix="s"/>'
            '<xsl:template match="/"><o a="1"><i/><e xmlns="urn:E"/></o></xsl:template>',
            '<o xmlns:s="urn:S" xmlns="urn:S" a="1"><i/><e xmlns="urn:E"/></o>',
            id="stylesheet-default-without-default",
        ),
        pytest.param(
            'xmlns:s="urn:S" xmlns="urn:D"',
            '<xsl:namespace-alias stylesheet-prefix="#default" result-prefix="s"/>'
            '<xsl:template match="/"><o><i xmlns="urn:E"/><j xmlns:p="urn:D"><p:k/></j></o></xsl:template>',
            '<o xmlns:s="urn:S" xmlns="urn:S"><i xmlns="urn:E"/><j xmlns:p="urn:S"><p:k/></j></o>',
            id="stylesheet-default",
        ),
        pytest.param(
            "",
            '<xsl:namespace-alias stylesheet-prefix="#default" result-prefix="#default"/>'
            '<xsl:template match="/"><w xmlns="urn:W"><xsl:apply-templates select="r"/></w></xsl:template>'
            '<xsl:template match="r"><i/></xsl:template>',
            '<w xmlns="urn:W"><i xmlns=""/></w>',
            id="no-namespace-to-no-namespace",
        ),
        pytest.param(
            'xmlns:a="urn:A" xmlns:b="urn:B" exclude-result-prefixes="a b"',
            '<xsl:namespace-alias stylesheet-prefix="a" result-prefix="b"/>'
            '<xsl:template match="/"><o><a:i/></o></xsl:template>',
            '<o><a:i xmlns:a="urn:B"/></o>',
            id="excluded",
        ),
    ],
)
def test_transform_namespace_alias_maps_namespace_uris(declare: str, body: str, expected: str) -> None:
    assert _canon(transform(_sheet(body, method="xml", declare=declare), parse_xml("<r/>"))) == expected


def test_transform_namespace_alias_import_precedence(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:a="urn:A" '
        'xmlns:c="urn:C" xmlns:d="urn:D" xmlns:e="urn:E"><xsl:namespace-alias stylesheet-prefix="a" '
        'result-prefix="c"/><xsl:namespace-alias stylesheet-prefix="d" result-prefix="e"/></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:z="urn:A" '
        'xmlns:b="urn:B" xmlns:d="urn:D"><xsl:import href="base.xsl"/>'
        '<xsl:output method="xml" omit-xml-declaration="yes"/>'
        '<xsl:namespace-alias stylesheet-prefix="z" result-prefix="b"/>'
        '<xsl:template match="/"><z:o><d:i/></z:o></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    result = transform(parse_xml(main.read_text(encoding="utf-8")), parse_xml("<r/>"), base_url=str(main))
    assert _canon(result) == '<z:o xmlns:z="urn:B" xmlns:b="urn:B" xmlns:d="urn:E"><d:i/></z:o>'


def test_transform_html_method_auto_selected_for_html_root() -> None:
    body = '<xsl:template match="/"><html><head><title>t</title></head><body>x</body></html></xsl:template>'
    result = _collapse(transform(_sheet(body, method=""), turbohtml.parse_xml("<r/>")))
    assert not result.startswith("<?xml")
    assert '<meta charset="UTF-8">' in result


@pytest.mark.parametrize(
    ("fragment", "expected_xml"),
    [
        pytest.param("<doc>x</doc>", True, id="non-html-root"),
        pytest.param('<html xmlns="urn:x">x</html>', True, id="namespaced"),
        pytest.param('<html xmlns="http://www.w3.org/1999/xhtml">x</html>', True, id="xhtml-namespaced"),
        pytest.param("lead<html>x</html>", True, id="significant-text"),
        pytest.param(
            "<xsl:text> </xsl:text><html><body>x</body></html>",
            False,
            id="leading-whitespace",
        ),
        pytest.param("<xsl:comment>c</xsl:comment><html><body>x</body></html>", False, id="leading-comment"),
        pytest.param('<html lang="en"><body>x</body></html>', False, id="attributed-html"),
        pytest.param('<html class="x"><body>y</body></html>', False, id="five-char-attribute"),
        pytest.param("<xsl:text>  </xsl:text>", True, id="whitespace-only"),
    ],
)
def test_transform_html_auto_select(fragment: str, *, expected_xml: bool) -> None:
    body = f'<xsl:template match="/">{fragment}</xsl:template>'
    assert transform(_sheet(body, method=""), turbohtml.parse_xml("<r/>")).startswith("<?xml") is expected_xml


def test_transform_fallback_runs_for_extension_element() -> None:
    body = '<xsl:template match="/"><e:go><xsl:fallback>done</xsl:fallback></e:go></xsl:template>'
    declare = 'xmlns:e="urn:ext" extension-element-prefixes="e"'
    assert transform(_sheet(body, declare=declare), turbohtml.parse_xml("<r/>")) == "done"


def test_transform_default_namespace_fallback_runs_for_extension_element() -> None:
    sheet = turbohtml.parse_xml(
        '<stylesheet version="1.0" xmlns="http://www.w3.org/1999/XSL/Transform" xmlns:e="urn:ext" '
        'extension-element-prefixes="e"><output method="text"/><template match="/">'
        "<e:go><fallback>done</fallback></e:go></template></stylesheet>"
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == "done"


def test_transform_default_namespace_does_not_skip_literal_param() -> None:
    sheet = turbohtml.parse_xml(
        '<stylesheet version="1.0" xmlns="http://www.w3.org/1999/XSL/Transform"><output method="text"/>'
        '<template match="/"><param xmlns="urn:literal">kept</param></template></stylesheet>'
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == "kept"


def test_transform_default_namespace_stops_after_error() -> None:
    sheet = turbohtml.parse_xml(
        '<stylesheet version="1.0" xmlns="http://www.w3.org/1999/XSL/Transform"><output method="text"/>'
        '<template match="/"><value-of select="$missing"/><text>unreachable</text></template></stylesheet>'
    )
    with pytest.raises(ValueError, match="unbound"):
        transform(sheet, turbohtml.parse_xml("<r/>"))


def test_transform_extension_element_prefixes_list() -> None:
    # only a listed prefix makes an extension element: cd is as long as the listed ab but stays a literal result element
    body = (
        '<xsl:template match="/"><cd:o xmlns:cd="urn:c">x</cd:o>'
        "<e:go><xsl:fallback>done</xsl:fallback></e:go></xsl:template>"
    )
    declare = 'xmlns:ab="urn:ab" xmlns:e="urn:ext" extension-element-prefixes=" ab  e "'
    assert transform(_sheet(body, declare=declare), turbohtml.parse_xml("<r/>")) == "xdone"


def test_transform_extension_element_without_fallback_yields_nothing() -> None:
    body = '<xsl:template match="/">[<e:go/>]</xsl:template>'
    declare = 'xmlns:e="urn:ext" extension-element-prefixes="e"'
    assert transform(_sheet(body, declare=declare), turbohtml.parse_xml("<r/>")) == "[]"


def test_transform_simplified_stylesheet() -> None:
    sheet = turbohtml.parse_xml(
        '<out xsl:version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<v><xsl:value-of select="r/n"/></v></out>'
    )
    assert _canon(transform(sheet, turbohtml.parse_xml("<r><n>7</n></r>"))) == "<out><v>7</v></out>"


def test_transform_simplified_stylesheet_resolves_root_namespace() -> None:
    sheet = turbohtml.parse_xml(
        '<l:out a="1" xmlns:l="urn:literal" xmlns:t="http://www.w3.org/1999/XSL/Transform" '
        'xmlns:u="http://www.w3.org/1999/XSL/Transform" t:version="1.0">'
        "<t:value-of select=\"'ok'\"/></l:out>"
    )
    assert ">ok</l:out>" in transform(sheet, turbohtml.parse_xml("<r/>"))


def test_transform_default_namespace_ignores_similar_root_attribute() -> None:
    sheet = turbohtml.parse_xml(
        '<stylesheet aaaaa="x" version="1.0" xmlns="http://www.w3.org/1999/XSL/Transform">'
        '<output method="text"/><template match="/">ok</template></stylesheet>'
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == "ok"


def test_transform_import_loads_external_templates(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="a">[<xsl:value-of select="."/>]</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    result = transform(sheet, turbohtml.parse_xml("<r><a>x</a></r>"), base_url=str(main), import_root=tmp_path)
    assert _canon(result) == "[x]"


def test_transform_import_literal_exclusion_applies_to_imported_template(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:p="urn:p">'
        '<xsl:template match="a"><out xsl:exclude-result-prefixes="p"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    result = transform(sheet, turbohtml.parse_xml("<r><a/></r>"), base_url=str(main), import_root=tmp_path)
    assert _canon(result) == "<out/>"


def test_transform_import_can_be_disabled(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="xsl:import is disabled"):
        Transform(_import_sheet(), base_url=str(tmp_path / "main.xsl"), allow_imports=False)


def _import_sheet(href: str = "base.xsl") -> turbohtml.Document:
    return turbohtml.parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:import href="{href}"/></xsl:stylesheet>'
    )


@pytest.mark.parametrize(
    ("options", "message"),
    [
        pytest.param({"base_url": 5}, "base_url must be a str, an os.PathLike or None, not int", id="base_url-int"),
        pytest.param(
            {"base_url": b"/x"}, "base_url must be a str, an os.PathLike or None, not bytes", id="base_url-bytes"
        ),
        pytest.param(
            {"import_root": 5}, "import_root must be a str, an os.PathLike or None, not int", id="import_root"
        ),
    ],
)
@pytest.mark.parametrize(
    "sheet",
    [
        pytest.param(lambda: _sheet('<xsl:template match="/">x</xsl:template>'), id="self-contained"),
        pytest.param(_import_sheet, id="importing"),
    ],
)
def test_transform_resource_option_of_another_type_raises(
    options: dict[str, int | bytes], message: str, sheet: Callable[[], turbohtml.Document]
) -> None:
    with pytest.raises(TypeError, match=message):
        Transform(sheet(), **options)  # ty: ignore[invalid-argument-type]  # wrong type on purpose


def test_transform_accepts_a_path_base_url(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">based</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    convert = Transform(_import_sheet(), base_url=tmp_path / "main.xsl")  # ty: ignore[invalid-argument-type]  # os.PathLike works too
    assert convert(turbohtml.parse_xml("<r/>")) == "based"


def test_transform_import_disabled_allows_self_contained_stylesheet() -> None:
    result = Transform(_sheet('<xsl:template match="/">ok</xsl:template>'), allow_imports=False)(
        turbohtml.parse_xml("<r/>")
    )
    assert result == "ok"


@pytest.mark.parametrize(
    "href_kind",
    [
        pytest.param("parent", id="parent traversal"),
        pytest.param("absolute", id="absolute path"),
        pytest.param("file_url", id="file URL"),
    ],
)
def test_transform_import_root_rejects_path_escape(tmp_path: Path, href_kind: str) -> None:
    root = tmp_path / "styles"
    root.mkdir()
    outside = tmp_path / "outside.xsl"
    outside.write_text('<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform"/>', encoding="utf-8")
    href = {"parent": "../outside.xsl", "absolute": str(outside), "file_url": outside.as_uri()}[href_kind]
    with pytest.raises(ValueError, match="path escapes import_root"):
        transform(
            _import_sheet(href),
            turbohtml.parse_xml("<r/>"),
            base_url=str(root / "main.xsl"),
            import_root=root,
        )


def test_transform_import_root_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "styles"
    root.mkdir()
    outside = tmp_path / "outside.xsl"
    outside.write_text('<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform"/>', encoding="utf-8")
    link = root / "linked.xsl"
    try:
        link.symlink_to(outside)
    except OSError as error:  # pragma: no cover - Windows may deny symlink creation
        pytest.skip(f"symlinks unavailable: {error}")
    with pytest.raises(ValueError, match="path escapes import_root"):
        transform(
            _import_sheet("linked.xsl"), turbohtml.parse_xml("<r/>"), base_url=str(root / "main.xsl"), import_root=root
        )


@pytest.mark.parametrize(
    "link_parent",
    [
        pytest.param("styles", id="link inside root"),
        pytest.param("elsewhere", id="link outside root"),
    ],
)
def test_transform_import_root_escape_names_href_not_symlink_target(tmp_path: Path, link_parent: str) -> None:
    root = tmp_path / "styles"
    root.mkdir()
    (tmp_path / "elsewhere").mkdir()
    target = tmp_path / "target.xsl"
    target.write_text('<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform"/>', encoding="utf-8")
    link = tmp_path / link_parent / "linked.xsl"
    try:
        link.symlink_to(target)
    except OSError as error:  # pragma: no cover - Windows may deny symlink creation
        pytest.skip(f"symlinks unavailable: {error}")
    with pytest.raises(ValueError, match="path escapes import_root") as rejection:
        Transform(_import_sheet(str(link)), base_url=str(root / "main.xsl"), import_root=root)
    assert str(rejection.value).endswith("linked.xsl")
    assert "target.xsl" not in str(rejection.value)


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(
            "file", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX parent component errors"), id="regular file"
        ),
        pytest.param("symlink", id="directory symlink"),
    ],
)
def test_transform_import_root_blocks_parent_swap(
    import_swap_paths: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, replacement: str
) -> None:
    root, inside, outside = import_swap_paths
    path_type = type(root)
    is_relative_to = path_type.is_relative_to

    def check_root(path: Path, other: Path) -> bool:
        monkeypatch.undo()
        allowed = is_relative_to(path, other)
        inside.rename(root / "saved")
        if replacement == "file":  # pragma: no cover - Windows skips parent-file swaps
            inside.write_text("outside", encoding="utf-8")
        else:
            try:
                inside.symlink_to(outside, target_is_directory=True)
            except OSError as error:  # pragma: no cover - Windows may deny symlink creation
                pytest.skip(f"symlinks unavailable: {error}")
        return allowed

    monkeypatch.setattr(path_type, "is_relative_to", check_root)
    with pytest.raises(ValueError, match="xsl:import path escapes import_root"):
        Transform(_import_sheet("inside/base.xsl"), base_url=str(root / "main.xsl"), import_root=root)


def test_transform_import_root_blocks_file_swap(
    import_swap_paths: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, inside, outside = import_swap_paths
    path_type = type(root)
    is_relative_to = path_type.is_relative_to

    def check_root(path: Path, other: Path) -> bool:
        monkeypatch.undo()
        allowed = is_relative_to(path, other)
        (inside / "base.xsl").rename(inside / "saved.xsl")
        try:
            (inside / "base.xsl").symlink_to(outside / "base.xsl")
        except OSError as error:  # pragma: no cover - Windows may deny symlink creation
            pytest.skip(f"symlinks unavailable: {error}")
        return allowed

    monkeypatch.setattr(path_type, "is_relative_to", check_root)
    with pytest.raises(ValueError, match="xsl:import path escapes import_root"):
        Transform(_import_sheet("inside/base.xsl"), base_url=str(root / "main.xsl"), import_root=root)


@pytest.fixture
def import_swap_paths(tmp_path: Path) -> _SwapPaths:
    root = tmp_path / "styles"
    inside = root / "inside"
    outside = tmp_path / "outside"
    inside.mkdir(parents=True)
    outside.mkdir()
    for folder, value in ((inside, "inside"), (outside, "outside")):
        (folder / "base.xsl").write_text(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            f'<xsl:template match="/">{value}</xsl:template></xsl:stylesheet>',
            encoding="utf-8",
        )
    return _SwapPaths(root, inside, outside)


class _SwapPaths(NamedTuple):
    root: Path
    inside: Path
    outside: Path


def test_transform_import_root_reads_large_file(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        (
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:template '
            f'match="/">ok</xsl:template></xsl:stylesheet>{" " * 65536}'
        ),
        encoding="utf-8",
    )
    result = Transform(_import_sheet(), base_url=str(tmp_path / "main.xsl"), import_root=tmp_path)(
        turbohtml.parse_xml("<r/>")
    )
    assert _canon(result) == "ok"


@pytest.mark.parametrize(
    ("padding", "count", "match"),
    [
        pytest.param(0, 1025, "xsl:import references exceed the limit of 1024 files", id="files"),
        pytest.param(1 << 20, 8, "xsl:import references exceed the limit of 8 MiB", id="bytes"),
    ],
)
def test_transform_import_root_caps_repeated_imports(tmp_path: Path, padding: int, count: int, match: str) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:template match="/">ok</xsl:template></xsl:stylesheet>{" " * padding}',
        encoding="utf-8",
    )

    def compile_imports(times: int) -> Transform:
        imports: Final[str] = '<xsl:import href="base.xsl"/>' * times
        sheet = turbohtml.parse_xml(
            f'<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">{imports}</xsl:stylesheet>'
        )
        return Transform(sheet, base_url=str(tmp_path / "main.xsl"), import_root=tmp_path)

    assert _canon(compile_imports(count - 1)(turbohtml.parse_xml("<r/>"))) == "ok"
    with pytest.raises(ValueError, match=match):
        compile_imports(count)


_IMPORT_CONFINEMENT: Final[list[pytest.ParameterSet]] = [
    pytest.param(lambda path: path, id="import-root"),
    pytest.param(lambda _: None, id="unconfined"),
]


@pytest.mark.skipif(os.name == "nt", reason="FIFOs are POSIX")
@pytest.mark.parametrize("confinement", _IMPORT_CONFINEMENT)
def test_transform_import_rejects_fifo(
    tmp_path: Path, confinement: Callable[[Path], Path | None]
) -> None:  # pragma: no cover - POSIX FIFO
    os.mkfifo(tmp_path / "base.xsl")
    with pytest.raises(ValueError, match="not a regular file"):
        Transform(_import_sheet(), base_url=str(tmp_path / "main.xsl"), import_root=confinement(tmp_path))


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses to open a directory for reading")
@pytest.mark.parametrize("confinement", _IMPORT_CONFINEMENT)
def test_transform_import_rejects_directory(  # pragma: no cover - POSIX opens a directory
    tmp_path: Path, confinement: Callable[[Path], Path | None]
) -> None:
    (tmp_path / "base.xsl").mkdir()
    with pytest.raises(ValueError, match="not a regular file"):
        Transform(_import_sheet(), base_url=str(tmp_path / "main.xsl"), import_root=confinement(tmp_path))


@pytest.mark.skipif(os.name == "nt", reason="POSIX device path")
def test_transform_import_rejects_device_file(tmp_path: Path) -> None:  # pragma: no cover - POSIX device path
    with pytest.raises(ValueError, match="not a regular file"):
        Transform(_import_sheet(os.devnull), base_url=str(tmp_path / "main.xsl"))


def test_transform_import_root_rejects_invalid_utf8(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_bytes(b"\xff")
    with pytest.raises(UnicodeDecodeError):
        Transform(_import_sheet(), base_url=str(tmp_path / "main.xsl"), import_root=tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX filesystem root")
def test_transform_import_accepts_filesystem_root(tmp_path: Path) -> None:  # pragma: no cover - Windows path semantics
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="/">ok</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    result = Transform(_import_sheet(), base_url=str(tmp_path / "main.xsl"), import_root=Path("/"))(
        turbohtml.parse_xml("<r/>")
    )
    assert _canon(result) == "ok"


@pytest.mark.parametrize("confinement", _IMPORT_CONFINEMENT)
def test_transform_import_reports_missing_file(tmp_path: Path, confinement: Callable[[Path], Path | None]) -> None:
    with pytest.RaisesExc(FileNotFoundError, match=r"[/\\]x"):
        Transform(_import_sheet("x"), base_url=str(tmp_path / "main.xsl"), import_root=confinement(tmp_path))


@pytest.mark.parametrize("confinement", _IMPORT_CONFINEMENT)
def test_transform_import_reports_malformed_file(tmp_path: Path, confinement: Callable[[Path], Path | None]) -> None:
    (tmp_path / "imported.xsl").write_text("<broken>", encoding="utf-8")
    with pytest.RaisesExc(turbohtml.HTMLParseError, match="xml-premature-eof"):
        Transform(_import_sheet("imported.xsl"), base_url=str(tmp_path / "main.xsl"), import_root=confinement(tmp_path))


_OVERLONG: Final[str] = "dir/" * (32_767 // 4 + 1)


@pytest.mark.parametrize(
    ("href", "base_url"),
    [
        pytest.param(f"{_OVERLONG}base.xsl", "main.xsl", id="href"),
        pytest.param("base.xsl", f"{_OVERLONG}main.xsl", id="base_url"),
    ],
)
@pytest.mark.parametrize("confinement", _IMPORT_CONFINEMENT)
def test_transform_import_rejects_overlong_path(
    tmp_path: Path, href: str, base_url: str, confinement: Callable[[Path], Path | None]
) -> None:
    with pytest.raises(OSError, match="too long"):
        Transform(_import_sheet(href), base_url=str(tmp_path / base_url), import_root=confinement(tmp_path))


def test_transform_import_rejects_overlong_root(tmp_path: Path) -> None:
    with pytest.raises(OSError, match="too long"):
        Transform(_import_sheet(), base_url=str(tmp_path / "main.xsl"), import_root=tmp_path / _OVERLONG)


def test_transform_import_rejects_malformed_url() -> None:
    with pytest.raises(ValueError, match="Invalid IPv6 URL"):
        Transform(_import_sheet(), base_url="http://[")


def test_transform_import_rejects_invalid_root(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match=r"os\.PathLike"):
        Transform(_import_sheet(), base_url=str(tmp_path / "main.xsl"), import_root=cast("str | Path", object()))


def test_transform_import_rejects_missing_root(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="missing"):
        Transform(_import_sheet(), base_url=str(tmp_path / "main.xsl"), import_root=tmp_path / "missing")


@pytest.mark.parametrize(
    ("href", "relative"),
    [
        pytest.param("C:/base.xsl", ("C:", "base.xsl"), id="slash"),
        pytest.param(r"C:\base.xsl", (r"C:\base.xsl",), id="backslash"),
    ],
)
@pytest.mark.skipif(os.name == "nt", reason="Windows drive paths are native on Windows")
def test_transform_import_accepts_windows_drive_path_on_posix(
    tmp_path: Path, href: str, relative: tuple[str, ...]
) -> None:  # pragma: no cover - Windows treats drive paths as native
    imported = tmp_path.joinpath(*relative)
    imported.parent.mkdir(exist_ok=True)
    imported.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="/">ok</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    result = Transform(_import_sheet(href), base_url=str(tmp_path / "main.xsl"), import_root=tmp_path)(
        turbohtml.parse_xml("<r/>")
    )
    assert _canon(result) == "ok"


def test_transform_import_rejects_windows_drive_relative_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="href must be a local path or file URL"):
        Transform(_import_sheet("C:base.xsl"), base_url=str(tmp_path / "main.xsl"))


def test_transform_import_ignores_foreign_same_length_prefix() -> None:
    sheet = turbohtml.parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:bad="urn:bad" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl-import href="missing.xsl"/><bad:import href="missing.xsl"/>'
        '<xsl:template match="/">ok</xsl:template></xsl:stylesheet>'
    )
    assert _canon(transform(sheet, turbohtml.parse_xml("<r/>"))) == "ok"


def test_transform_import_detects_default_prefix_without_root_attributes() -> None:
    sheet = turbohtml.parse_xml(
        '<root><xsl:import xmlns:xsl="http://www.w3.org/1999/XSL/Transform" href="missing.xsl"/></root>'
    )
    with pytest.raises(ValueError, match="needs a base_url"):
        Transform(sheet)


def test_transform_rejects_non_node_stylesheet() -> None:
    with pytest.raises(TypeError):
        Transform(cast("turbohtml.Node", "not a node"))


def test_transform_import_rejects_self_cycle(tmp_path: Path) -> None:
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="main.xsl"/></xsl:stylesheet>',
        encoding="utf-8",
    )
    path = main.resolve()
    with pytest.raises(ValueError, match=rf"^{re.escape(f'circular xsl:import: {path} -> {path}')}$"):
        transform(
            turbohtml.parse_xml(main.read_text(encoding="utf-8")), turbohtml.parse_xml("<r/>"), base_url=str(main)
        )


def test_transform_import_rejects_indirect_cycle(tmp_path: Path) -> None:
    main = tmp_path / "main.xsl"
    imported = tmp_path / "imported.xsl"
    namespace = 'version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"'
    main.write_text(f'<xsl:stylesheet {namespace}><xsl:import href="imported.xsl"/></xsl:stylesheet>', encoding="utf-8")
    imported.write_text(f'<xsl:stylesheet {namespace}><xsl:import href="main.xsl"/></xsl:stylesheet>', encoding="utf-8")
    chain = " -> ".join(str(path.resolve()) for path in (main, imported, main))
    with pytest.raises(ValueError, match=rf"^{re.escape(f'circular xsl:import: {chain}')}$"):
        transform(
            turbohtml.parse_xml(main.read_text(encoding="utf-8")), turbohtml.parse_xml("<r/>"), base_url=str(main)
        )


def test_transform_import_allows_repeated_completed_path(tmp_path: Path) -> None:
    imported = tmp_path / "imported.xsl"
    imported.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="a">ok</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="imported.xsl"/><xsl:import href="imported.xsl"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    result = transform(
        turbohtml.parse_xml(main.read_text(encoding="utf-8")), turbohtml.parse_xml("<r><a/></r>"), base_url=str(main)
    )
    assert _canon(result) == "ok"


def test_transform_default_namespace_import(tmp_path: Path) -> None:
    namespace = 'xmlns="http://www.w3.org/1999/XSL/Transform"'
    (tmp_path / "base.xsl").write_text(
        f'<stylesheet version="1.0" {namespace}><template match="a">[<value-of select="."/>]</template></stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        f'<stylesheet version="1.0" {namespace}><import href="base.xsl"/>'
        '<template match="/"><apply-templates select="r/a"/></template></stylesheet>',
        encoding="utf-8",
    )
    result = transform(
        turbohtml.parse_xml(main.read_text(encoding="utf-8")),
        turbohtml.parse_xml("<r><a>x</a></r>"),
        base_url=str(main),
    )
    assert _canon(result) == "[x]"


def test_transform_import_resolves_its_own_xslt_prefix(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<t:stylesheet version="1.0" xmlns:t="http://www.w3.org/1999/XSL/Transform">'
        '<t:template match="a">[<t:value-of select="."/>]</t:template></t:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/><xsl:template match="/">'
        '<xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    assert _canon(transform(sheet, turbohtml.parse_xml("<r><a>x</a></r>"), base_url=str(main))) == "[x]"


def test_transform_import_resolves_file_url_base(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="a">[<xsl:value-of select="."/>]</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    result = transform(sheet, turbohtml.parse_xml("<r><a>x</a></r>"), base_url=main.as_uri())
    assert _canon(result) == "[x]"


@pytest.mark.parametrize("authority", [pytest.param("", id="empty host"), pytest.param("localhost", id="localhost")])
def test_transform_import_resolves_file_url_href(tmp_path: Path, authority: str) -> None:
    base = tmp_path / "base.xsl"
    base.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="a">[<xsl:value-of select="."/>]</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:import href="{base.as_uri().replace("file://", f"file://{authority}")}"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    result = transform(sheet, turbohtml.parse_xml("<r><a>x</a></r>"), base_url=str(main))
    assert _canon(result) == "[x]"


def test_transform_import_rejects_remote_base_url() -> None:
    sheet = turbohtml.parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/></xsl:stylesheet>'
    )
    with pytest.raises(ValueError, match="base_url must be a local path or file URL"):
        transform(sheet, turbohtml.parse_xml("<r/>"), base_url="https://example.com/main.xsl")


@pytest.mark.parametrize(
    "href",
    [pytest.param("https://example.com/base.xsl", id="URL"), pytest.param("//example.com/base.xsl", id="authority")],
)
def test_transform_import_rejects_remote_href(tmp_path: Path, href: str) -> None:
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:import href="{href}"/></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="href must be a local path or file URL"):
        transform(sheet, turbohtml.parse_xml("<r/>"), base_url=str(main))


def test_transform_import_rejects_remote_file_url() -> None:
    sheet = turbohtml.parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/></xsl:stylesheet>'
    )
    with pytest.raises(ValueError, match="base_url file URL must point to a local path"):
        transform(sheet, turbohtml.parse_xml("<r/>"), base_url="file://example.com/main.xsl")


@pytest.mark.parametrize(
    "href",
    [
        pytest.param(r"\\attacker\share\base.xsl", id="bare-unc-backslash"),
        pytest.param("////attacker/share/base.xsl", id="bare-unc-forward-slash"),
        pytest.param("file:////attacker/share/base.xsl", id="file-unc"),
        pytest.param("%5C%5Crelay%5Cexport%5Clib.xsl", id="encoded-unc-backslash"),
        pytest.param("/%5Crelay/export/lib.xsl", id="encoded-unc-second-backslash"),
        pytest.param("/%2Frelay/export/lib.xsl", id="encoded-unc-second-slash"),
        pytest.param("file:///%5Crelay/export/lib.xsl", id="file-encoded-unc"),
    ],
)
def test_transform_import_rejects_unc_href(tmp_path: Path, href: str) -> None:
    with pytest.raises(ValueError, match=rf"href must not resolve to a UNC path: {re.escape(href)}$"):
        transform(_import_sheet(href), turbohtml.parse_xml("<r/>"), base_url=str(tmp_path / "main.xsl"))


def test_transform_import_rejects_unc_base_url() -> None:
    with pytest.raises(ValueError, match=r"base_url must not resolve to a UNC path: \\\\attacker\\share\\main.xsl$"):
        transform(_import_sheet(), turbohtml.parse_xml("<r/>"), base_url=r"\\attacker\share\main.xsl")


@pytest.mark.parametrize(
    ("name", "href_of"),
    [
        pytest.param("base.xsl", str, id="absolute-path"),
        pytest.param("a", lambda path: path.name, id="single-char-relative"),
    ],
)
def test_transform_import_accepts_local_href(tmp_path: Path, name: str, href_of: Callable[[Path], str]) -> None:
    (base := tmp_path / name).write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="a">[<xsl:value-of select="."/>]</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    main: Final[turbohtml.Document] = turbohtml.parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:import href="{href_of(base)}"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>'
    )
    assert _canon(transform(main, turbohtml.parse_xml("<r><a>x</a></r>"), base_url=str(tmp_path / "main.xsl"))) == "[x]"


def test_transform_import_precedence_importer_wins(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="a">base</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template>'
        '<xsl:template match="a">main</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    assert _canon(transform(sheet, turbohtml.parse_xml("<r><a/></r>"), base_url=str(main))) == "main"


def test_transform_import_nested(tmp_path: Path) -> None:
    (tmp_path / "leaf.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="a">leaf</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    (tmp_path / "mid.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="leaf.xsl"/></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="mid.xsl"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    result = transform(sheet, turbohtml.parse_xml("<r><a/></r>"), base_url=str(main), import_root=tmp_path)
    assert _canon(result) == "leaf"


def test_transform_import_without_base_url_errors() -> None:
    sheet = turbohtml.parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/></xsl:stylesheet>'
    )
    with pytest.raises(ValueError, match="needs a base_url"):
        transform(sheet, turbohtml.parse_xml("<r/>"))


def test_transform_import_missing_href_errors(tmp_path: Path) -> None:
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:import/></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="href attribute"):
        transform(sheet, turbohtml.parse_xml("<r/>"), base_url=str(main))


def test_transform_nested_import_missing_href_errors(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:import/></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="requires an href"):
        transform(sheet, turbohtml.parse_xml("<r/>"), base_url=str(main))


def test_transform_prebuilt_with_imports_reused(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="a">[<xsl:value-of select="."/>]</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/>'
        '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    convert = Transform(turbohtml.parse_xml(main.read_text(encoding="utf-8")), base_url=str(main))
    assert _canon(convert(turbohtml.parse_xml("<r><a>1</a></r>"))) == "[1]"
    assert _canon(convert(turbohtml.parse_xml("<r><a>2</a></r>"))) == "[2]"


def test_transform_cdata_multiple_named_elements_and_non_match() -> None:
    body = (
        '<xsl:output cdata-section-elements="a b"/><xsl:template match="/"><r><a>&lt;x></a><c>y</c></r></xsl:template>'
    )
    result = _canon(transform(_sheet(body, method=""), turbohtml.parse_xml("<r/>")))
    assert result == "<r><a><![CDATA[<x>]]></a><c>y</c></r>"


def test_transform_attribute_set_two_names_with_trailing_space() -> None:
    body = (
        '<xsl:attribute-set name="s"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:attribute-set name="t"><xsl:attribute name="b">2</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><out xsl:use-attribute-sets="s t "/></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out a="1" b="2"/>'


@pytest.mark.parametrize(
    "body",
    [
        pytest.param('<xsl:template match="/"><out xsl:use-attribute-sets="bad"/></xsl:template>', id="literal"),
        pytest.param(
            '<xsl:template match="/"><xsl:element name="out" use-attribute-sets="bad"/></xsl:template>',
            id="element",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="r"/></xsl:template>'
            '<xsl:template match="r"><xsl:copy use-attribute-sets="bad"/></xsl:template>',
            id="copy",
        ),
        pytest.param(
            '<xsl:attribute-set name="s" use-attribute-sets="bad"/>'
            '<xsl:template match="/"><out xsl:use-attribute-sets="s"/></xsl:template>',
            id="chain",
        ),
    ],
)
def test_transform_attribute_set_error_propagates(body: str) -> None:
    poison = '<xsl:attribute-set name="bad"><xsl:attribute name="{$undef}">v</xsl:attribute></xsl:attribute-set>'
    with pytest.raises(ValueError, match="unbound"):
        _run("<r/>", f"{poison}{body}", method="xml")


def test_transform_attribute_with_prefixed_name_and_namespace() -> None:
    body = (
        '<xsl:template match="/"><out>'
        '<xsl:attribute name="p:thing" namespace="urn:z">v</xsl:attribute></out></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out xmlns:ns_1="urn:z" ns_1:thing="v"/>'


def test_transform_attribute_namespace_bad_avt_errors() -> None:
    body = (
        '<xsl:template match="/"><out><xsl:attribute name="a" namespace="{$undef}">v</xsl:attribute>'
        "</out></xsl:template>"
    )
    with pytest.raises(ValueError, match="unbound"):
        _run("<r/>", body, method="xml")


def test_transform_number_grouping_size_sign_only() -> None:
    body = '<xsl:template match="/"><xsl:number value="1234" grouping-separator="." grouping-size="+"/></xsl:template>'
    assert _run("<r/>", body) == "1234"


def test_transform_number_count_too_many_alternatives() -> None:
    pattern = "|".join(f"n{index}" for index in range(80))
    body = f'<xsl:template match="/"><xsl:number level="any" count="{pattern}"/></xsl:template>'
    with pytest.raises(ValueError, match="too many alternatives"):
        _run("<r/>", body)


def test_transform_number_bad_count_pattern_errors() -> None:
    body = '<xsl:template match="/"><xsl:number level="any" count="[[["/></xsl:template>'
    with pytest.raises(ValueError, match="pattern"):
        _run("<r/>", body)


def test_transform_number_bad_from_pattern_errors() -> None:
    body = '<xsl:template match="/"><xsl:number level="any" count="x" from="[[["/></xsl:template>'
    with pytest.raises(ValueError, match="pattern"):
        _run("<r/>", body)


def test_transform_number_multiple_from_bounds_the_ancestor_walk() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//x"/></xsl:template>'
        '<xsl:template match="x">[<xsl:number level="multiple" from="g" count="x"/>]</xsl:template>'
    )
    assert _run("<doc><g><x/><x/></g></doc>", body) == "[1][2]"


def test_transform_number_single_from_before_count_yields_empty() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//x"/></xsl:template>'
        '<xsl:template match="x">[<xsl:number level="single" from="doc" count="zzz"/>]</xsl:template>'
    )
    assert _run("<doc><x/></doc>", body) == "[]"


def test_transform_namespace_alias_default_result_prefix() -> None:
    body = (
        '<xsl:namespace-alias stylesheet-prefix="a" result-prefix="#default"/>'
        '<xsl:template match="/"><a:out/></xsl:template>'
    )
    declare = 'xmlns:a="urn:alias" xmlns="urn:default"'
    result = _canon(transform(_sheet(body, method="xml", declare=declare), turbohtml.parse_xml("<r/>")))
    assert 'xmlns:a="urn:default"' in result


def test_transform_strip_space_multi_name_list_with_trailing_space() -> None:
    body = (
        '<xsl:strip-space elements="p q "/><xsl:template match="/"><xsl:apply-templates select="//q"/></xsl:template>'
    )
    assert _run("<r><q> <b>x</b> </q></r>", body) == "x"


def test_transform_preserve_space_requires_elements_attribute() -> None:
    with pytest.raises(ValueError, match="requires an elements attribute"):
        _run("<r/>", '<xsl:preserve-space/><xsl:template match="/">x</xsl:template>')


def test_transform_fallback_body_with_literal_element() -> None:
    body = '<xsl:template match="/"><e:go><xsl:fallback><doc>ok</doc></xsl:fallback></e:go></xsl:template>'
    declare = 'xmlns:e="urn:ext" extension-element-prefixes="e" exclude-result-prefixes="e"'
    result = _canon(transform(_sheet(body, method="xml", declare=declare), turbohtml.parse_xml("<r/>")))
    assert result == "<doc>ok</doc>"


def test_transform_import_with_malformed_declaration_errors(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        "<xsl:strip-space/></xsl:stylesheet>",
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:import href="base.xsl"/>'
        '<xsl:template match="/">x</xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="requires an elements attribute"):
        transform(sheet, turbohtml.parse_xml("<r/>"), base_url=str(main))


def test_transform_attribute_namespace_generates_when_element_has_other_attrs() -> None:
    body = (
        '<xsl:template match="/"><out other="1">'
        '<xsl:attribute name="thing" namespace="urn:z">v</xsl:attribute></out></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out other="1" xmlns:ns_1="urn:z" ns_1:thing="v"/>'


def test_transform_fallback_body_error_propagates() -> None:
    body = (
        '<xsl:template match="/"><e:go><xsl:fallback><xsl:value-of select="$undef"/></xsl:fallback></e:go>'
        "</xsl:template>"
    )
    declare = 'xmlns:e="urn:ext" extension-element-prefixes="e"'
    with pytest.raises(ValueError, match="unbound"):
        transform(_sheet(body, declare=declare), turbohtml.parse_xml("<r/>"))


def test_transform_namespace_alias_scans_past_same_length_prefixes() -> None:
    body = (
        '<xsl:namespace-alias stylesheet-prefix="a" result-prefix="q"/>'
        '<xsl:template match="/"><a:out xmlns:p="urn:p"/></xsl:template>'
    )
    declare = 'xmlns:a="urn:a" xmlns:p="urn:p2" xmlns:q="urn:q"'
    result = _canon(transform(_sheet(body, method="xml", declare=declare), turbohtml.parse_xml("<r/>")))
    assert 'xmlns:a="urn:q"' in result


def test_transform_cdata_token_list_with_surrounding_whitespace() -> None:
    body = '<xsl:output cdata-section-elements="  a   b  "/><xsl:template match="/"><b>&lt;y></b></xsl:template>'
    assert _canon(transform(_sheet(body, method=""), turbohtml.parse_xml("<r/>"))) == "<b><![CDATA[<y>]]></b>"


def test_transform_many_attribute_sets_grow_the_table() -> None:
    sets = "".join(
        f'<xsl:attribute-set name="s{index}"><xsl:attribute name="a{index}">{index}</xsl:attribute></xsl:attribute-set>'
        for index in range(12)
    )
    body = f'{sets}<xsl:template match="/"><out xsl:use-attribute-sets="s11"/></xsl:template>'
    assert _collapse(_run("<r/>", body, method="xml")) == '<out a11="11"/>'


def test_transform_many_namespace_aliases_grow_the_table() -> None:
    aliases = "".join(f'<xsl:namespace-alias stylesheet-prefix="p{index}" result-prefix="xsl"/>' for index in range(6))
    decls = " ".join(f'xmlns:p{index}="urn:{index}"' for index in range(6))
    body = f'{aliases}<xsl:template match="/"><p5:out/></xsl:template>'
    result = _canon(transform(_sheet(body, method="xml", declare=decls), turbohtml.parse_xml("<r/>")))
    assert 'xmlns:p5="http://www.w3.org/1999/XSL/Transform"' in result


def test_transform_strip_space_many_tokens_grow_the_table() -> None:
    tokens = " ".join(f"e{index}" for index in range(12))
    body = (
        f'<xsl:strip-space elements="{tokens}"/>'
        '<xsl:template match="/"><xsl:apply-templates select="//e11"/></xsl:template>'
    )
    assert _run("<r><e11> <b>x</b> </e11></r>", body) == "x"


def test_transform_strip_space_many_stripped_nodes_grow_the_list() -> None:
    kids = "".join(f"\n  <k>{index}</k>" for index in range(20))
    body = '<xsl:strip-space elements="r"/><xsl:template match="/"><xsl:apply-templates select="r"/></xsl:template>'
    assert _run(f"<r>{kids}\n</r>", body) == "".join(str(index) for index in range(20))


def test_transform_number_grouping_size_with_leading_digits_token() -> None:
    body = (
        '<xsl:template match="/"><xsl:number value="42" format="001" '
        'grouping-separator="," grouping-size="2"/></xsl:template>'
    )
    assert _run("<r/>", body) == "0,42"


def test_transform_number_alpha_token_uses_trailing_style() -> None:
    body = '<xsl:template match="/"><xsl:number value="3" format="xa"/></xsl:template>'
    assert _run("<r/>", body) == "c"


def test_transform_number_decimal_token_then_nondigit() -> None:
    body = '<xsl:template match="/"><xsl:number value="7" format="1x"/></xsl:template>'
    assert _run("<r/>", body) == "7"


def test_transform_number_grouping_size_negative_digit() -> None:
    body = '<xsl:template match="/"><xsl:number value="12" grouping-separator="." grouping-size="1x"/></xsl:template>'
    assert _run("<r/>", body) == "12"


def test_transform_fallback_ignores_non_fallback_children() -> None:
    body = '<xsl:template match="/"><e:go>text<xsl:fallback>ok</xsl:fallback><other/></e:go></xsl:template>'
    declare = 'xmlns:e="urn:ext" xmlns:other="urn:o" extension-element-prefixes="e"'
    assert transform(_sheet(body, declare=declare), turbohtml.parse_xml("<r/>")) == "ok"


def test_transform_cdata_mixed_length_tokens() -> None:
    body = '<xsl:output cdata-section-elements="xx y"/><xsl:template match="/"><y>&lt;z></y></xsl:template>'
    assert _canon(transform(_sheet(body, method=""), turbohtml.parse_xml("<r/>"))) == "<y><![CDATA[<z>]]></y>"


def test_transform_number_grouping_size_empty() -> None:
    body = '<xsl:template match="/"><xsl:number value="12" grouping-separator="." grouping-size=""/></xsl:template>'
    assert _run("<r/>", body) == "12"


def test_transform_number_grouping_size_below_zero_char() -> None:
    body = '<xsl:template match="/"><xsl:number value="12" grouping-separator="." grouping-size="1/2"/></xsl:template>'
    assert _run("<r/>", body) == "12"


def test_transform_attribute_namespace_reuse_skips_mismatched_declarations() -> None:
    body = (
        '<xsl:template match="/"><out foo="1" xmlns:w="urn:other" xmlns:z="urn:z">'
        '<xsl:attribute name="thing" namespace="urn:z">v</xsl:attribute></out></xsl:template>'
    )
    result = _collapse(_run("<r/>", body, method="xml"))
    assert 'z:thing="v"' in result
    assert 'xmlns:z="urn:z"' in result


def test_transform_namespace_alias_root_with_five_char_attribute() -> None:
    body = (
        '<xsl:namespace-alias stylesheet-prefix="a" result-prefix="#default"/>'
        '<xsl:template match="/"><a:out/></xsl:template>'
    )
    declare = 'width="5" xmlns:a="urn:a" xmlns="urn:default"'
    result = _canon(transform(_sheet(body, method="xml", declare=declare), turbohtml.parse_xml("<r/>")))
    assert 'xmlns:a="urn:default"' in result


def test_transform_number_single_default_element() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//x"/></xsl:template>'
        '<xsl:template match="x">[<xsl:number/>]</xsl:template>'
    )
    assert _run("<d><x/><x/></d>", body) == "[1][2]"


def test_transform_attribute_namespace_reuse_past_long_and_samelen_decls() -> None:
    body = (
        '<xsl:template match="/"><out colspan="1" xmlns:q="xxxxx" xmlns:z="urn:z">'
        '<xsl:attribute name="thing" namespace="urn:z">v</xsl:attribute></out></xsl:template>'
    )
    assert 'z:thing="v"' in _collapse(_run("<r/>", body, method="xml"))


def test_transform_number_multiple_with_empty_format() -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//s"/></xsl:template>'
        '<xsl:template match="s">[<xsl:number level="multiple" count="s" format=""/>]</xsl:template>'
    )
    assert _run("<d><s><s/></s></d>", body) == "[1][1.1]"


def test_transform_cdata_element_with_non_text_child() -> None:
    body = '<xsl:output cdata-section-elements="d"/><xsl:template match="/"><d><e/>t</d></xsl:template>'
    result = _canon(transform(_sheet(body, method=""), turbohtml.parse_xml("<r/>")))
    assert result == "<d><e/><![CDATA[t]]></d>"


def test_transform_namespace_alias_requires_stylesheet_prefix() -> None:
    body = '<xsl:namespace-alias result-prefix="xsl"/><xsl:template match="/">x</xsl:template>'
    with pytest.raises(ValueError, match="stylesheet-prefix and result-prefix"):
        transform(_sheet(body), turbohtml.parse_xml("<r/>"))


@pytest.mark.parametrize(
    "elements",
    [
        pytest.param("x* p", id="star-suffixed-non-prefix"),
        pytest.param("1:* p", id="non-ncname-prefix-wildcard"),
        pytest.param("x:b p", id="prefixed-name"),
        pytest.param("\u00e9 p", id="non-ascii-name"),
        pytest.param(f"{'l' * 70} p", id="long-name"),
    ],
)
def test_transform_strip_space_other_tokens_leave_p_matching(elements: str) -> None:
    body = (
        f'<xsl:strip-space elements="{elements}"/>'
        '<xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template>'
    )
    assert Transform(_sheet(body, declare='xmlns:x="urn:x"'))(turbohtml.parse_xml("<r><p> <b>z</b> </p></r>")) == "z"


def test_transform_transform_element_root() -> None:
    sheet = turbohtml.parse_xml(
        '<xsl:transform version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">ok</xsl:template></xsl:transform>'
    )
    assert transform(sheet, turbohtml.parse_xml("<r/>")) == "ok"


def test_transform_strip_preserve_specificity_conflict() -> None:
    body = (
        '<xsl:strip-space elements="*"/><xsl:preserve-space elements="p"/>'
        '<xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template>'
    )
    assert _run("<r><p> <b>z</b> </p></r>", body) == " z "


def test_transform_strip_less_specific_entry_after_more_specific() -> None:
    body = (
        '<xsl:strip-space elements="p"/><xsl:strip-space elements="*"/>'
        '<xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template>'
    )
    assert _run("<r><p> <b>z</b> </p></r>", body) == "z"


def test_transform_import_strip_space_precedence(tmp_path: Path) -> None:
    (tmp_path / "base.xsl").write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:preserve-space elements="p"/></xsl:stylesheet>',
        encoding="utf-8",
    )
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:import href="base.xsl"/><xsl:strip-space elements="p"/>'
        '<xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    sheet = turbohtml.parse_xml(main.read_text(encoding="utf-8"))
    assert transform(sheet, turbohtml.parse_xml("<r><p> <b>z</b> </p></r>"), base_url=str(main)) == "z"


def test_transform_literal_element_other_xsl_attr_same_length_as_use_attribute_sets() -> None:
    # xsl:aaaaaaaaaaaaaaaaaa shares the length of "use-attribute-sets", so the lookup skips it by content
    body = (
        '<xsl:attribute-set name="s"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
        '<xsl:template match="/"><out xsl:aaaaaaaaaaaaaaaaaa="x" xsl:use-attribute-sets="s"/></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out a="1"/>'


def test_transform_stylesheet_without_xsl_prefix_binding_defaults_to_xsl() -> None:
    # the document element declares no xmlns:<prefix>=XSLT-namespace, so the shim falls back to "xsl"
    # and, finding no xsl:import, treats the whole document as a simplified literal-result stylesheet
    result = transform(turbohtml.parse_xml("<greeting>hi</greeting>"), turbohtml.parse_xml("<r/>"))
    assert _canon(result) == "<greeting>hi</greeting>"


def test_transform_attribute_namespace_generates_past_long_non_xmlns_attr() -> None:
    # the element's only attribute is a >6-char non-xmlns name, so the reuse scan rejects it and mints a prefix
    body = (
        '<xsl:template match="/"><out longattr="1">'
        '<xsl:attribute name="thing" namespace="urn:z">v</xsl:attribute></out></xsl:template>'
    )
    assert _collapse(_run("<r/>", body, method="xml")) == '<out longattr="1" xmlns:ns_1="urn:z" ns_1:thing="v"/>'


@pytest.mark.parametrize(
    ("source", "patterns", "visits", "expected"),
    [
        pytest.param(
            "<root><p/><q/><p/></root>",
            'count="p"',
            (0, 3, 0, 1, 2, 0, 3),
            "0|2|0|1|1|0|2|",
            id="cached-document-root-zero",
        ),
        pytest.param(
            "<root><q/><p/><q/><section/><p/><q/><section/><q/></root>",
            'count="p" from="section"',
            (8, 1, 5, 4, 2, 7, 3, 6, 8),
            "0|0|1|0|1|0|1|1|0|",
            id="reverse-zero-reset-then-forward",
        ),
        pytest.param(
            "<root><q/><p/><q/><section/><p/><q/><section/><q/></root>",
            'count="p" from="section"',
            (1, 1, 2, 3, 4, 5, 6, 7, 8),
            "0|0|1|1|0|1|1|0|0|",
            id="repeated-zero-before-index",
        ),
        pytest.param(
            "<root><p/><q/><p/></root>",
            'count="absent"',
            (3, 1, 2, 3),
            "0|0|0|0|",
            id="empty-count-set",
        ),
        pytest.param(
            "<root><p/><q/><p/></root>",
            'count="p" from="absent"',
            (3, 1, 2, 3),
            "2|1|1|2|",
            id="empty-from-set",
        ),
        pytest.param(
            "<root><p/><p/><q/><p/></root>",
            'count="p" from="p"',
            (4, 1, 3, 2, 4),
            "1|1|1|1|1|",
            id="count-from-overlap",
        ),
        pytest.param(
            "<root><p/><q/><p/></root>",
            'count="*"',
            (1, 3, 2, 3),
            "2|4|3|4|",
            id="wildcard-includes-root",
        ),
        pytest.param(
            "<root><p/><q/><p/><section/><p/><q/></root>",
            'from="section"',
            (1, 3, 5, 2, 6, 4, 5),
            "1|2|1|1|1|1|1|",
            id="default-count-name-changes",
        ),
        pytest.param(
            "<root><p/><long/><p/><section/><long/></root>",
            'from="section"',
            (1, 3, 2, 5, 1),
            "1|2|1|1|1|",
            id="default-count-name-length-changes",
        ),
        pytest.param(
            "<root>a<!--a-->b<!--b--><section/>c<!--c--></root>",
            'from="section"',
            (1, 3, 2, 4, 6, 7, 1),
            "1|2|1|2|1|1|1|",
            id="default-count-node-kind-changes",
        ),
        pytest.param(
            '<root><p category="a"/><p category="b"/><p category="a"/></root>',
            'count="p[@category=current()/@category]"',
            (3, 1, 2, 3),
            "2|1|1|2|",
            id="dynamic-count-fallback",
        ),
        pytest.param(
            "<root><p/><q/><p/></root>",
            'count="p" from="q[true()]"',
            (1, 3, 2, 3),
            "1|1|0|1|",
            id="predicate-from-fallback",
        ),
    ],
)
def test_number_explicit_prefix_visits(
    source: str,
    patterns: str,
    visits: tuple[int, ...],
    expected: str,
    explicit_prefix_transform: Callable[[str, tuple[int, ...]], Transform],
) -> None:
    transform: Final[Transform] = explicit_prefix_transform(patterns, visits)
    assert [transform(parse_xml(source)) for _ in range(2)] == [expected, expected]


def test_number_explicit_prefix_document_reuse(
    explicit_prefix_transform: Callable[[str, tuple[int, ...]], Transform],
) -> None:
    transform: Final[Transform] = explicit_prefix_transform('count="p" from="section"', (1, 3, 2, 3))
    assert [
        transform(parse_xml(source))
        for source in (
            "<root><p/><p/><p/></root>",
            "<root><q/><section/><p/></root>",
            "<root><p/><section/><q/></root>",
        )
    ] == ["1|3|2|3|", "0|1|0|1|", "1|0|0|0|"]


@pytest.fixture
def explicit_prefix_transform() -> Callable[[str, tuple[int, ...]], Transform]:
    def compile_number(patterns: str, visits: tuple[int, ...]) -> Transform:
        return Transform(
            parse_xml(
                '<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
                '<xsl:output method="text"/><xsl:template match="/">'
                f"""{
                    "".join(
                        f'<xsl:for-each select="{"/" if index == 0 else f"root/node()[{index}]"}">'
                        '<xsl:call-template name="number"/></xsl:for-each>'
                        for index in visits
                    )
                }"""
                '</xsl:template><xsl:template name="number">'
                f'<xsl:number level="any" {patterns}/><xsl:text>|</xsl:text>'
                "</xsl:template></xsl:stylesheet>"
            )
        )

    return compile_number


@pytest.mark.parametrize(
    ("source", "select", "instructions", "expected"),
    [
        pytest.param(
            "<root/>",
            "/|root",
            '<xsl:number count="root" from="/"/>' * 24,
            f"|{'1' * 24}|",
            id="single-document-boundary-separate-instructions",
        ),
        pytest.param(
            "<root><p/><q/><p/></root>",
            "root/*",
            '<xsl:number count="p"/>' * 8,
            "11111111||22222222|",
            id="single-eight-instructions",
        ),
        pytest.param(
            "<root><p/><q/><p/></root>",
            "root/*",
            '<xsl:number count="p"/><xsl:text>/</xsl:text>'
            '<xsl:number count="q"/><xsl:text>/</xsl:text><xsl:number count="p"/>',
            "1//1|/1/|2//2|",
            id="single-count-slot-replacement",
        ),
        pytest.param(
            "<root><p/><p/></root>",
            "root/p",
            '<xsl:number count="p" from="p"/><xsl:text>/</xsl:text>'
            '<xsl:number count="p" from="root"/><xsl:text>/</xsl:text>'
            '<xsl:number count="p" from="p"/>',
            "/1/|/2/|",
            id="single-from-slot-replacement",
        ),
        pytest.param("<root><p/><q/><p/></root>", "root/*", '<xsl:number level="any" count="p"/>', "1|1|2|", id="name"),
        pytest.param(
            "<root><p/><q/><p/></root>", "root/*", '<xsl:number level="any" count="*"/>', "2|3|4|", id="wildcard"
        ),
        pytest.param(
            "<root><p/><p/></root>", "root/p", '<xsl:number level="any" count="missing"/>', "0|0|", id="empty-count"
        ),
        pytest.param(
            "<root><p/><p/></root>",
            "root/p",
            '<xsl:number level="any" count="p" from="missing"/>',
            "1|2|",
            id="empty-from",
        ),
        pytest.param(
            "<root><p/><p/></root>",
            "root/p",
            '<xsl:number level="any" count="p" from="p"/>',
            "1|1|",
            id="count-from-overlap",
        ),
        pytest.param(
            "<root><section><p/><p/></section><section><p/></section></root>",
            "//p",
            '<xsl:number level="any" count="p" from="section"/>',
            "1|2|1|",
            id="section-reset",
        ),
        pytest.param(
            "<root><section><p/><p/></section><section><p/></section></root>",
            "//p",
            '<xsl:number count="p" from="section"/>',
            "1|2|1|",
            id="single",
        ),
        pytest.param(
            "<root><p><p/><p/></p></root>",
            "//p",
            '<xsl:number level="multiple" count="p" format="1.1"/>',
            "1|1.1|1.2|",
            id="multiple",
        ),
        pytest.param(
            '<root><p id="1"/><p id="2"/><p id="3"/></root>',
            "root/p",
            '<xsl:sort select="@id" data-type="number" order="descending"/><xsl:number level="any" count="p"/>',
            "3|2|1|",
            id="reverse",
        ),
        pytest.param(
            "<root><p/><p/></root>",
            "root/p",
            '<xsl:number level="any" count="p"/>' * 8,
            "11111111|22222222|",
            id="same-node-eight-instructions",
        ),
        pytest.param(
            "<root><p/><q/><p/></root>",
            "root/*",
            '<xsl:number level="any" count="p"/><xsl:text>/</xsl:text>'
            '<xsl:number level="any" count="q"/><xsl:text>/</xsl:text><xsl:number level="any" count="p"/>',
            "1/0/1|1/1/1|2/1/2|",
            id="count-slot-replacement",
        ),
        pytest.param(
            "<root><section><p/><p/></section><section><p/></section></root>",
            "//p",
            '<xsl:number level="any" count="p" from="section"/><xsl:text>/</xsl:text>'
            '<xsl:number level="any" count="p" from="root"/>',
            "1/1|2/2|1/3|",
            id="from-slot-replacement",
        ),
        pytest.param(
            '<root><p cat="a"/><p cat="b"/><p cat="a"/></root>',
            "root/p",
            '<xsl:number level="any" count="p[@cat=current()/@cat]"/>',
            "1|1|2|",
            id="dynamic-count",
        ),
        pytest.param(
            '<root><section key="a"><p cat="a"/></section><section key="b"><p cat="b"/></section>'
            '<section key="a"><p cat="a"/></section></root>',
            "//p",
            '<xsl:number level="any" count="p" from="section[@key=current()/@cat]"/>',
            "1|1|1|",
            id="dynamic-from",
        ),
        pytest.param(
            '<root><p cat="a"/><p cat="b"/><p cat="a"/></root>',
            "root/p",
            '<xsl:number level="any" count="p"/><xsl:text>/</xsl:text>'
            '<xsl:number level="any" count="p[@cat=current()/@cat]"/><xsl:text>/</xsl:text>'
            '<xsl:number level="any"/>',
            "1/1/1|2/1/2|3/2/3|",
            id="static-dynamic-default-interleaving",
        ),
        pytest.param(
            "<root><p/><q/><p/></root>", "root/*", '<xsl:number level="any" count="p|q"/>', "1|2|3|", id="union"
        ),
        pytest.param("<root><p/><p/></root>", "root/p", '<xsl:number level="any" count="root/p"/>', "1|2|", id="path"),
        pytest.param("<root><p/><p/></root>", "root/p", '<xsl:number level="any" count=" / "/>', "1|1|", id="document"),
        pytest.param(
            "<root><p/><p/></root>", "root/p", '<xsl:number level="any" count="/root/p"/>', "1|2|", id="absolute-child"
        ),
        pytest.param(
            "<root><p/><p/></root>",
            "root/p",
            """<xsl:number level="any" count="id('missing')"/>""",
            "0|0|",
            id="function-root",
        ),
        pytest.param(
            "<root><p/><p/></root>",
            "root/p",
            """<xsl:number level="any" count="id('missing')/p"/>""",
            "0|0|",
            id="expression-root",
        ),
        pytest.param(
            "<root><p/><p/></root>", "root/p", '<xsl:number level="any" count=" //p "/>', "1|2|", id="absolute-trimmed"
        ),
        pytest.param(
            "<root><p/>text<p/></root>",
            "root/p",
            '<xsl:number level="any" count="text()"/>',
            "0|1|",
            id="text-test",
        ),
        pytest.param(
            '<root><p id="a"/><p id="b"/></root>',
            "root/p/@id",
            '<xsl:number level="any" count="p"/>',
            "1|2|",
            id="attribute-context",
        ),
        pytest.param(
            "<root><p/><p/></root>",
            "root/p",
            '<xsl:number level="any" count="p" value="7"/>',
            "7|7|",
            id="value-bypass",
        ),
    ],
)
def test_number_matcher_contexts(
    source: str, select: str, instructions: str, expected: str, matcher_transform: Callable[[str, str, str], Transform]
) -> None:
    transform: Final[Transform] = matcher_transform(select, instructions, "")
    assert [transform(parse_xml(source)) for _ in range(2)] == [expected, expected]


@pytest.mark.parametrize(
    ("level", "missed"),
    [pytest.param("single", "|", id="single"), pytest.param("any", "00|", id="any")],
)
def test_number_matcher_reused_documents(
    level: str, missed: str, matcher_transform: Callable[[str, str, str], Transform]
) -> None:
    transform: Final[Transform] = matcher_transform("root/*", f'<xsl:number level="{level}" count="p"/>' * 2, "")
    documents: Final[list[turbohtml.Document]] = [
        parse_xml(source) for source in ("<root><p/><p/></root>", "<root><q/></root>", "<root><p/></root>")
    ]
    assert [transform(document) for document in (*documents, documents[0])] == [
        "11|22|",
        missed,
        "11|",
        "11|22|",
    ]


@pytest.mark.parametrize(
    ("instructions", "expected"),
    [
        pytest.param(
            '<xsl:number level="any" count="/"/><xsl:number level="any" count="/"/>',
            ["11|11|", "11|", "11|11|11|", "11|11|"],
            id="count-document",
        ),
        pytest.param(
            '<xsl:number count="/" from="/"/><xsl:text>:</xsl:text><xsl:number count="p" from="/"/>',
            [":1|:2|", ":1|", ":1|:2|:3|", ":1|:2|"],
            id="from-document",
        ),
    ],
)
def test_number_matcher_document_pattern_reuse(
    instructions: str, expected: list[str], matcher_transform: Callable[[str, str, str], Transform]
) -> None:
    transform: Final[Transform] = matcher_transform("root/p", instructions, "")
    documents: Final[list[turbohtml.Document]] = [parse_xml(f"<root>{'<p/>' * count}</root>") for count in (2, 1, 3)]
    assert [transform(document) for document in (*documents, documents[0])] == expected


def test_number_matcher_whitespace_restore(matcher_transform: Callable[[str, str, str], Transform]) -> None:
    transform: Final[Transform] = matcher_transform(
        "root/node()", '<xsl:number level="any" count="p"/>', '<xsl:strip-space elements="*"/>'
    )
    document: Final[turbohtml.Document] = parse_xml("<root> <p/> <p/> </root>")
    assert (
        [transform(document) for _ in range(2)],
        matcher_transform("root/node()", '<xsl:number level="any" count="p"/>', "")(document),
    ) == (["1|2|", "1|2|"], "0|1|1|2|2|")


@pytest.mark.parametrize("attribute", ["count", "from"])
@pytest.mark.parametrize(
    ("pattern", "message"),
    [
        pytest.param("p[unknown()]", r"^xslt: xsl:number pattern error$", id="function"),
        pytest.param(
            "p[$missing]",
            r"^xslt: xsl:number pattern error \(a reference to an unbound variable\)$",
            id="variable",
        ),
        pytest.param("q:p", r"^xslt: xsl:number pattern error$", id="prefix"),
    ],
)
def test_number_matcher_errors(
    attribute: str, pattern: str, message: str, matcher_transform: Callable[[str, str, str], Transform]
) -> None:
    transform: Final[Transform] = matcher_transform(
        "root/p", f'<xsl:number count="p"/><xsl:number level="any" {attribute}="{pattern}"/>', ""
    )
    for source in ("<root><p/></root>", "<root><p/><p/></root>"):
        with pytest.raises(ValueError, match=message):
            transform(parse_xml(source))
    assert not transform(parse_xml("<root><q/></root>"))


def test_number_pattern_error_names_the_operation_limit() -> None:
    # each of the 45,000 <p> walks every sibling before it, a billion steps, past the operation limit
    pattern = "p[string(preceding-sibling::p[position() &lt;= 100000][last()]) = 'x']"
    body = f'<xsl:template match="/"><xsl:for-each select="r/p[1]"><xsl:number count="{pattern}"/></xsl:for-each>'
    message = r"^xslt: xsl:number pattern error \(evaluation exceeded the operation limit\)$"
    with pytest.raises(ValueError, match=message):
        Transform(_sheet(f"{body}</xsl:template>"))(parse_xml(f"<r>{'<p/>' * 45_000}</r>"))


@pytest.fixture
def matcher_transform() -> Callable[[str, str, str], Transform]:
    def compile_matcher(select: str, instructions: str, declarations: str) -> Transform:
        return Transform(
            parse_xml(f"""<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">
                <xsl:output method="text"/>{declarations}<xsl:template match="/">
                <xsl:for-each select="{select}">{instructions}<xsl:text>|</xsl:text></xsl:for-each>
                </xsl:template></xsl:stylesheet>""")
        )

    return compile_matcher


@pytest.mark.parametrize(
    ("patterns", "expected"),
    [
        pytest.param(
            ('count="p"',) * 8,
            f"{'1,' * 8}|{'2,' * 8}|{'3,' * 8}|",
            id="eight-equal-counts",
        ),
        pytest.param(
            ('count="p" from="section"',) * 8,
            f"{'1,' * 8}|{'2,' * 8}|{'1,' * 8}|",
            id="eight-equal-counts-and-froms",
        ),
        pytest.param(
            ('from="section"',) * 8,
            f"{'1,' * 8}|{'2,' * 8}|{'1,' * 8}|",
            id="eight-equal-froms",
        ),
        pytest.param(
            ('count="p"', 'count="q"', 'count="p"'),
            "1,0,1,|2,1,2,|3,1,3,|",
            id="different-count-content-same-length",
        ),
        pytest.param(
            ('count="p"', 'count="long"', 'count="p"'),
            "1,0,1,|2,0,2,|3,1,3,|",
            id="different-count-lengths",
        ),
        pytest.param(
            ('count="p" from="section"', 'count="p" from="missing"', 'count="p" from="section"'),
            "1,1,1,|2,2,2,|1,3,1,|",
            id="different-from-content-same-length",
        ),
        pytest.param(
            ('count="p" from="section"', 'count="p" from="root"', 'count="p" from="section"'),
            "1,1,1,|2,2,2,|1,3,1,|",
            id="different-from-lengths",
        ),
        pytest.param(
            ('count="p"', 'count="p[@cat=current()/@cat]"', 'count="p"'),
            "1,1,1,|2,2,2,|3,1,3,|",
            id="dynamic-count-between-static-counts",
        ),
        pytest.param(
            (
                'count="p" from="section"',
                'count="p" from="section[@cat != current()/@cat]"',
                'count="p" from="section"',
            ),
            "1,1,1,|2,2,2,|1,3,1,|",
            id="dynamic-from-between-static-froms",
        ),
        pytest.param(
            ('count="absent"', 'count="absent"', 'count="p"', 'count="absent"', 'count="absent"'),
            "0,0,1,0,0,|0,0,2,0,0,|0,0,3,0,0,|",
            id="equal-empty-sets-after-replacement",
        ),
        pytest.param(
            ('count=" p "', 'count=" p "', 'count="p"', 'count=" p "'),
            "1,1,1,1,|2,2,2,2,|3,3,3,3,|",
            id="equal-whitespace-and-distinct-slices",
        ),
        pytest.param(
            ('count="p"', 'count="p|q"', 'count="p"'),
            "1,1,1,|2,3,2,|3,4,3,|",
            id="union-between-static-counts",
        ),
    ],
)
def test_number_matcher_content(
    patterns: tuple[str, ...], expected: str, content_transform: Callable[[tuple[str, ...]], Transform]
) -> None:
    transform: Final[Transform] = content_transform(patterns)
    source: Final[str] = (
        '<root><section cat="a"/><p cat="a"/><q cat="b"/><p cat="a"/><long/><section cat="b"/><p cat="b"/></root>'
    )
    assert [transform(parse_xml(source)) for _ in range(2)] == [expected, expected]


@pytest.fixture
def content_transform() -> Callable[[tuple[str, ...]], Transform]:
    def compile_patterns(patterns: tuple[str, ...]) -> Transform:
        return Transform(
            parse_xml(
                """<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" """
                """version="1.0"><xsl:output method="text"/><xsl:template match="/"><xsl:for-each select="root/p">"""
                f"""{"".join(f'<xsl:number level="any" {pattern}/><xsl:text>,</xsl:text>' for pattern in patterns)}"""
                "<xsl:text>|</xsl:text></xsl:for-each></xsl:template></xsl:stylesheet>"
            )
        )

    return compile_patterns


_PAIR: Final[str] = "<xsl:number/><xsl:text>:</xsl:text><xsl:number/>"


@pytest.mark.parametrize(
    ("source", "selection", "numbers", "expected"),
    [
        pytest.param("<r><n/><n/><n/></r>", "r/n", _PAIR, "1:1|2:2|3:3|", id="adjacent-siblings"),
        pytest.param("<r><a/><b/><a/><b/></r>", "r/*", _PAIR, "1:1|1:1|2:2|2:2|", id="same-length-names"),
        pytest.param("<r><a/><bb/><a/></r>", "r/*", _PAIR, "1:1|1:1|2:2|", id="different-length-names"),
        pytest.param(
            "<r><a/>x<!--first-->longer<a/><!--second--></r>",
            "r/node()",
            _PAIR,
            "1:1|1:1|1:1|2:2|2:2|2:2|",
            id="mixed-node-types",
        ),
        pytest.param("<r><n/><n/><n/><n/></r>", "r/n[position() mod 2 = 0]", _PAIR, "2:2|4:4|", id="skipped-siblings"),
        pytest.param(
            '<r><n id="1"/><n id="2"/><n id="3"/></r>',
            "r/n",
            f'<xsl:sort select="@id" data-type="number" order="descending"/>{_PAIR}',
            "3:3|2:2|1:1|",
            id="reverse-siblings",
        ),
        pytest.param(
            "<r><g><n/><n/></g><g><n/><n/></g></r>",
            "r/g/n",
            _PAIR,
            "1:1|2:2|1:1|2:2|",
            id="different-parents",
        ),
        pytest.param(
            "<r><n><n/><n/></n><n><n/></n></r>",
            "r/n/n",
            '<xsl:number level="multiple" format="1.1"/><xsl:text>:</xsl:text>'
            '<xsl:number level="multiple" from="n[parent::r]" format="1.1"/>',
            "1.1:1|1.2:2|2.1:1|",
            id="multiple-levels-from-boundary",
        ),
        pytest.param(
            "<r><n/><n/></r>",
            "r/n",
            '<xsl:number from="n"/><xsl:text>:</xsl:text><xsl:number/>',
            ":1|:2|",
            id="from-excludes-current-node",
        ),
        pytest.param(
            "<r><a/><b/><a/><b/></r>",
            "r/*",
            '<xsl:number/><xsl:text>:</xsl:text><xsl:number count="a"/><xsl:text>:</xsl:text><xsl:number/>',
            "1:1:1|1::1|2:2:2|2::2|",
            id="explicit-default-interleaving",
        ),
        pytest.param(
            '<r><book cat="A"/><book cat="B"/><book cat="A"/></r>',
            "r/book",
            '<xsl:number count="book[@cat=current()/@cat]"/><xsl:text>:</xsl:text>'
            '<xsl:number count="book[@cat=current()/@cat]"/>',
            "1:1|1:1|2:2|",
            id="explicit-current-dependent-patterns",
        ),
        pytest.param(
            "<r><n/><n/></r>",
            "r/n",
            '<xsl:number/><xsl:text>:</xsl:text><xsl:number value="7"/><xsl:text>:</xsl:text><xsl:number/>',
            "1:7:1|2:7:2|",
            id="explicit-value-interleaving",
        ),
        pytest.param('<r><n id="a"/><n id="b"/></r>', "r/n/@id", _PAIR, "1:1|1:1|", id="attributes"),
        pytest.param("<r><n/><!--c--><n/></r>", "r/node()", "<xsl:number/>", "1|1|2|", id="comment-after-element"),
    ],
)
def test_number_memo_criteria(
    source: str, selection: str, numbers: str, expected: str, compile_numbers: Callable[[str], Transform]
) -> None:
    compiled: Final[Transform] = compile_numbers(
        f'<xsl:template match="/"><xsl:for-each select="{selection}">{numbers}'
        "<xsl:text>|</xsl:text></xsl:for-each></xsl:template>"
    )
    assert compiled(parse_xml(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("<r><n/><n/><n/></r>", "1:1|2:2|3:3|", id="same-name"),
        pytest.param("<r><a/><b/><a/></r>", "1:1|1:1|2:2|", id="changing-name"),
    ],
)
def test_number_memo_same_instruction_target(
    source: str, expected: str, compile_numbers: Callable[[str], Transform]
) -> None:
    compiled: Final[Transform] = compile_numbers(
        '<xsl:template name="number"><xsl:number/></xsl:template>'
        '<xsl:template match="/"><xsl:for-each select="r/*">'
        '<xsl:call-template name="number"/><xsl:text>:</xsl:text><xsl:call-template name="number"/>'
        "<xsl:text>|</xsl:text></xsl:for-each></xsl:template>"
    )
    assert compiled(parse_xml(source)) == expected


def test_number_single_counts_past_element_of_another_namespace(compile_numbers: Callable[[str], Transform]) -> None:
    compiled: Final[Transform] = compile_numbers(
        '<xsl:template match="/"><xsl:for-each select="//div"><xsl:number/><xsl:text>|</xsl:text></xsl:for-each>'
        "</xsl:template>"
    )
    assert compiled(turbohtml.parse("<body><svg></svg><div></div><div></div></body>")) == "1|2|"


def test_number_memo_compiled_transform_reuse(compile_numbers: Callable[[str], Transform]) -> None:
    compiled: Final[Transform] = compile_numbers(
        f'<xsl:template match="/"><xsl:for-each select="r/*">{_PAIR}'
        "<xsl:text>|</xsl:text></xsl:for-each></xsl:template>"
    )
    documents: Final[list[turbohtml.Document]] = [
        parse_xml(source) for source in ("<r><n/><n/><n/></r>", "<r><n/></r>", "<r><a/><b/><a/></r>")
    ]
    assert [compiled(document) for document in [*documents, documents[0]]] == [
        "1:1|2:2|3:3|",
        "1:1|",
        "1:1|1:1|2:2|",
        "1:1|2:2|3:3|",
    ]


@pytest.fixture
def compile_numbers() -> Callable[[str], Transform]:
    def compile_body(body: str) -> Transform:
        return Transform(
            parse_xml(
                '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
                f'<xsl:output method="text"/>{body}</xsl:stylesheet>'
            )
        )

    return compile_body


@pytest.mark.parametrize(
    ("context", "declarations", "instructions", "expected"),
    [
        pytest.param(
            ('<root><p id="1"/><p id="2"/><p id="3"/></root>', "root/*"),
            "",
            '<xsl:sort select="@id" data-type="number" order="descending"/><xsl:number level="any"/>',
            "3|2|1|",
            id="reverse-order",
        ),
        pytest.param(
            ("<root><p/><q/><p/></root>", "root/*"), "", '<xsl:number level="any"/>', "1|1|2|", id="mixed-default-names"
        ),
        pytest.param(
            ("<root><p/><long/><p/></root>", "root/*"),
            "",
            '<xsl:number level="any"/>',
            "1|1|2|",
            id="different-name-lengths",
        ),
        pytest.param(
            ("<root><p/><p/><p/></root>", "root/*"),
            "",
            '<xsl:number level="any" value="7"/>',
            "7|7|7|",
            id="explicit-value",
        ),
        pytest.param(
            ("<root><section><p/><p/></section><section><p/></section></root>", "//p"),
            "",
            '<xsl:number level="any" count="p" from="section"/>',
            "1|2|1|",
            id="pattern-resets",
        ),
        pytest.param(
            ("<root><p/><p/></root>", "root/p"),
            "",
            '<xsl:number level="any"/>' * 8,
            "11111111|22222222|",
            id="eight-instructions-same-node",
        ),
        pytest.param(
            ("<root><section><p/><p/></section><section><p/><p/></section></root>", "root/section/p"),
            "",
            '<xsl:number level="any"/>',
            "1|2|3|4|",
            id="different-parents",
        ),
        pytest.param(
            ("<root><section><p/><p/></section><section><p/><p/></section></root>", "root/section/p"),
            "",
            '<xsl:number level="any"/><xsl:text>/</xsl:text><xsl:number/>'
            '<xsl:text>/</xsl:text><xsl:number level="any"/>',
            "1/1/1|2/2/2|3/1/3|4/2/4|",
            id="sibling-interleaving",
        ),
        pytest.param(
            ("<root><section><p/><p/></section><section><p/><p/></section></root>", "root/section/p"),
            "",
            '<xsl:number level="any"/><xsl:text>/</xsl:text>'
            '<xsl:number level="any" count="p" from="section"/><xsl:text>/</xsl:text>'
            '<xsl:number level="any" value="7"/><xsl:text>/</xsl:text><xsl:number level="any"/>',
            "1/1/7/1|2/2/7/2|3/1/7/3|4/2/7/4|",
            id="explicit-options-interleaving",
        ),
        pytest.param(
            ("<root><section><p/><p/></section><section><p/><p/></section></root>", "root/section/p"),
            "",
            '<xsl:number level="any" count="section"/>',
            "1|1|2|2|",
            id="explicit-count-only",
        ),
        pytest.param(
            ("<root><section><p/><p/></section><section><p/><p/></section></root>", "root/section/p"),
            "",
            '<xsl:number level="any" from="section"/>',
            "1|2|1|2|",
            id="explicit-from-only",
        ),
        pytest.param(
            ("<root>one<!--a--><?go a?><p/>two<!--b--><?go b?><q/><p/></root>", "root/node()"),
            "",
            '<xsl:number level="any"/>',
            "1|1|1|1|2|2|2|1|2|",
            id="changing-node-types-and-names",
        ),
        *(
            pytest.param(
                ("<root>one<!--a--><?go a?><p/>two<!--b--><?go b?></root>", f"root/{kind}()"),
                "",
                '<xsl:number level="any"/>',
                "1|2|",
                id=f"repeated-{kind}",
            )
            for kind in ("text", "comment", "processing-instruction")
        ),
        pytest.param(
            ("<root>  <p>A</p> \n <p>B</p> </root>", "root/p/text()"),
            '<xsl:strip-space elements="*"/>',
            '<xsl:number level="any"/>',
            "1|2|",
            id="stripped-whitespace",
        ),
        pytest.param(
            ("<root>  <p>A</p> \n <p>B</p> </root>", "root/p/text()"),
            "",
            '<xsl:number level="any"/>',
            "2|4|",
            id="preserved-whitespace",
        ),
        pytest.param(
            ('<root><p name="a"/><p name="b"/></root>', "root/p/@name"),
            "",
            '<xsl:number level="any"/>',
            "1|1|",
            id="attribute-context",
        ),
    ],
)
def test_number_any_criteria(
    context: tuple[str, str],
    declarations: str,
    instructions: str,
    expected: str,
    prefix_transform: Callable[[str, str], Transform],
) -> None:
    transform: Final[Transform] = prefix_transform(
        f'<xsl:for-each select="{context[1]}">{instructions}<xsl:text>|</xsl:text></xsl:for-each>', declarations
    )
    document: Final[turbohtml.Document] = parse_xml(context[0])
    assert [transform(document) for _ in range(2)] == [expected, expected]


@pytest.mark.parametrize(
    ("visits", "expected"),
    [
        pytest.param((1, 3, 2, 4, 1), "1|3|2|4|1|", id="cached-reverse-then-forward"),
        pytest.param((4, 2, 3, 1, 4), "4|2|3|1|4|", id="first-reverse-then-forward"),
        pytest.param((1, 1, 1, 3, 2, 4), "1|1|1|3|2|4|", id="same-node-before-index"),
    ],
)
def test_number_any_visit_order(
    visits: tuple[int, ...], expected: str, prefix_transform: Callable[[str, str], Transform]
) -> None:
    transform: Final[Transform] = prefix_transform(
        "".join(
            f'<xsl:for-each select="root/p[{index}]"><xsl:number level="any"/><xsl:text>|</xsl:text></xsl:for-each>'
            for index in visits
        ),
        "",
    )
    assert transform(parse_xml("<root><p/><p/><p/><p/></root>")) == expected


@pytest.mark.parametrize(
    ("source", "instructions", "expected"),
    [
        pytest.param(
            f"<root>{'<item/><note/>' * 40}</root>",
            '<xsl:number level="any"/>',
            "".join(f"{index}|{index}|" for index in range(1, 41)),
            id="alternating-names",
        ),
        pytest.param(
            f"<root>{''.join(f'<n{index}/>' for index in range(100)) * 2}</root>",
            '<xsl:number level="any"/>',
            "1|" * 100 + "2|" * 100,
            id="many-names",
        ),
        pytest.param(
            "<root><section><p/><q/><p/></section><section><q/><p/><q/></section></root>",
            '<xsl:number level="any" from="section"/>',
            "1|1|1|2|1|1|1|2|",
            id="from-resets-every-name",
        ),
        pytest.param(
            "<root><section><p/><q/><p/></section><section><q/><p/><q/></section></root>",
            '<xsl:number level="any"/>/<xsl:number level="any" from="section"/>',
            "1/1|1/1|1/1|2/2|2/1|2/1|3/1|3/2|",
            id="default-beside-from",
        ),
        pytest.param(
            "<root><section><p/><q/><p/></section><section><q/><p/><q/></section></root>",
            '<xsl:number level="any" from="section"/>/<xsl:number level="any" from="root"/>',
            "1/1|1/1|1/1|2/2|1/2|1/2|1/3|2/3|",
            id="two-from-patterns",
        ),
    ],
)
def test_number_any_default_count_over_interleaved_names(
    source: str, instructions: str, expected: str, prefix_transform: Callable[[str, str], Transform]
) -> None:
    transform: Final[Transform] = prefix_transform(
        f'<xsl:for-each select="root//*">{instructions}<xsl:text>|</xsl:text></xsl:for-each>', ""
    )
    assert transform(parse_xml(source)) == expected


def test_number_any_default_count_renumbers_once_names_carry_namespaces(
    prefix_transform: Callable[[str, str], Transform],
) -> None:
    # the comments are numbered before any element name has been resolved against the namespace declarations
    transform: Final[Transform] = prefix_transform(
        "".join(
            f'<xsl:for-each select="{select}"><xsl:number level="any"/><xsl:text>|</xsl:text></xsl:for-each>'
            for select in ("//comment()", "//*[not(*)]")
        ),
        "",
    )
    assert transform(parse_xml('<root xmlns="urn:x"><!--a--><p/><!--b--><p/><!--c--><p/></root>')) == "1|2|3|1|2|3|"


def test_number_any_default_count_walks_past_elements_not_yet_named(
    prefix_transform: Callable[[str, str], Transform],
) -> None:
    # numbering the first p resolves the element names up to it only; the comments lie beyond the q elements after it
    transform: Final[Transform] = prefix_transform(
        "".join(
            f'<xsl:for-each select="{select}"><xsl:number level="any"/><xsl:text>|</xsl:text></xsl:for-each>'
            for select in ("//*[local-name() = 'p']", "//comment()", "//*[local-name() = 'q']")
        ),
        "",
    )
    source: Final[str] = '<root xmlns="urn:x"><p/><!--a--><q/><q/><!--b--><q/><!--c--></root>'
    assert transform(parse_xml(source)) == "1|1|2|3|1|2|3|"


@pytest.mark.parametrize(
    ("declarations", "pair"),
    [
        pytest.param("", "<item/><note/>", id="names"),
        pytest.param(' xmlns:p="urn:p" xmlns:q="urn:q"', "<p:item/><q:note/>", id="prefixes"),
    ],
)
@pytest.mark.parametrize(
    "instruction",
    [
        pytest.param('<xsl:number level="any"/>', id="default"),
        pytest.param('<xsl:number level="any" from="list"/>', id="from"),
    ],
)
def test_number_any_default_count_over_interleaved_names_scales_linearly(
    declarations: str,
    pair: str,
    instruction: str,
    prefix_transform: Callable[[str, str], Transform],
    work_steps: WorkSteps,
) -> None:
    transform: Final[Transform] = prefix_transform(
        f'<xsl:for-each select="list/*">{instruction}<xsl:text>|</xsl:text></xsl:for-each>', ""
    )
    work_steps.assert_linear(
        lambda pairs: partial(transform, parse_xml(f"<list{declarations}>{pair * pairs}</list>")), (300, 1200)
    )


@pytest.mark.parametrize(
    "instructions",
    [
        pytest.param(
            ('<xsl:number level="any" from="g"/>', '<xsl:number level="any" from="h"/>'), id="any-from-patterns"
        ),
        pytest.param(
            ('<xsl:number level="any" count="p"/>', '<xsl:number level="any" count="q"/>'), id="any-count-patterns"
        ),
        pytest.param(
            ('<xsl:number level="any" count="p" from="g"/>', '<xsl:number level="any" count="q" from="h"/>'),
            id="any-count-and-from-patterns",
        ),
        pytest.param(('<xsl:number count="p"/>', '<xsl:number count="q"/>'), id="single-count-patterns"),
        pytest.param(('<xsl:number from="g"/>', '<xsl:number from="h"/>'), id="single-from-patterns"),
        pytest.param(('<xsl:number count="p"/>', '<xsl:number count="p"/>'), id="single-same-count-patterns"),
        pytest.param(("<xsl:number/>", "<xsl:number/>"), id="single-default-names"),
        pytest.param(
            ('<xsl:number level="multiple" count="p"/>', '<xsl:number level="multiple" count="q"/>'),
            id="multiple-count-patterns",
        ),
        pytest.param(
            ('<xsl:number level="multiple" count="p" from="g"/>', '<xsl:number level="multiple" count="q" from="h"/>'),
            id="multiple-count-and-from-patterns",
        ),
    ],
)
def test_number_alternating_instructions_scale_linearly(
    instructions: tuple[str, str], prefix_transform: Callable[[str, str], Transform], work_steps: WorkSteps
) -> None:
    first, second = instructions
    transform: Final[Transform] = prefix_transform(
        f'<xsl:for-each select="list/*">{first}.{second}|</xsl:for-each>', ""
    )
    work_steps.assert_linear(
        lambda pairs: partial(transform, parse_xml(f"<list>{'<p/><q/>' * pairs}</list>")), (300, 1200)
    )


@pytest.mark.parametrize(
    ("source", "selection", "numbers", "expected"),
    [
        pytest.param(
            "<r><x/><g/><x/><h/><x/><g/><x/></r>",
            "r/*",
            '<xsl:number count="x"/>.<xsl:number count="g"/>,',
            "1.,.1,2.,.,3.,.2,4.,",
            id="single-count-patterns",
        ),
        pytest.param(
            "<r><s><x/><x/></s><s><x/></s></r>",
            "r//x",
            '<xsl:number level="multiple" count="s"/>.<xsl:number level="multiple" count="x" from="s"/>,',
            "1.1,1.2,2.1,",
            id="multiple-count-and-from-patterns",
        ),
        pytest.param(
            "<r><p/><q/><p/><q/><p/></r>",
            "r/*",
            '<xsl:number/>.<xsl:number from="q"/>,',
            "1.1,1.,2.2,2.,3.3,",
            id="single-default-names",
        ),
    ],
)
def test_number_alternating_instructions_count_under_own_pattern(
    source: str, selection: str, numbers: str, expected: str
) -> None:
    body = f'<xsl:template match="/"><xsl:for-each select="{selection}">{numbers}</xsl:for-each></xsl:template>'
    assert _run(source, body) == expected


@pytest.mark.parametrize(
    "number",
    [
        pytest.param('<xsl:number count="para[@lang=current()/@lang]"/>', id="single-count"),
        pytest.param('<xsl:number count="book//para[@lang=current()/@lang]"/>', id="single-count-descendant"),
        pytest.param('<xsl:number count="para[position()=current()/@at]"/>', id="single-count-position"),
        pytest.param('<xsl:number level="multiple" count="para[@lang=current()/@lang]"/>', id="multiple-count"),
        pytest.param('<xsl:number from="ch[@lang=current()/@lang]"/>', id="single-from"),
        pytest.param(
            '<xsl:number level="multiple" count="para" from="ch[@lang=current()/@lang]"/>', id="multiple-from"
        ),
    ],
)
def test_number_pattern_reading_current_node_scales_linearly(
    number: str, prefix_transform: Callable[[str, str], Transform], work_steps: WorkSteps
) -> None:
    transform: Final[Transform] = prefix_transform(f'<xsl:for-each select="book/ch/para">{number}|</xsl:for-each>', "")

    def build(chapters: int) -> Callable[[], object]:
        markup = "".join(f'<ch lang="{index % 3}"><para lang="{index % 3}" at="1"/></ch>' for index in range(chapters))
        return partial(transform, parse_xml(f"<book>{markup}</book>"))

    work_steps.assert_linear(build, (300, 1200))


@pytest.mark.parametrize(
    ("select", "number", "declarations"),
    [
        pytest.param("//*[not(*)]", '<xsl:number count="part"/>', "", id="single"),
        pytest.param("//*[not(*)]", '<xsl:number count="part" from="doc"/>', "", id="single-from"),
        pytest.param(
            "//*[not(*)]", '<xsl:number count="q:part" xmlns:q="urn:q"/>', ' xmlns="urn:q"', id="single-prefixed"
        ),
        pytest.param("//*[not(*)]", '<xsl:number level="multiple" count="part|mark"/>', "", id="multiple"),
        pytest.param(
            "//*[not(*)]", '<xsl:number level="multiple" count="part|mark" from="doc"/>', "", id="multiple-from"
        ),
        pytest.param(
            "//*[not(*)]",
            '<xsl:number level="multiple" count="q:part|q:mark" xmlns:q="urn:q"/>',
            ' xmlns="urn:q"',
            id="multiple-prefixed",
        ),
        pytest.param("//*[not(*)]", '<xsl:number level="multiple"/>', "", id="multiple-default"),
        pytest.param("//*[not(*)]", '<xsl:number level="multiple" from="doc"/>', "", id="multiple-default-from"),
        pytest.param(
            "//*[not(*)]", '<xsl:number level="multiple"/>', ' xmlns:q="urn:q"', id="multiple-default-namespaced"
        ),
        pytest.param("//text()", '<xsl:number level="multiple"/>', "", id="multiple-default-text"),
        pytest.param(
            "//*[not(*)]",
            '<xsl:number level="any" count="q:mark" xmlns:q="urn:q"/>',
            ' xmlns="urn:q"',
            id="any-prefixed",
        ),
    ],
)
def test_number_deep_chain_scales_linearly(
    select: str,
    number: str,
    declarations: str,
    prefix_transform: Callable[[str, str], Transform],
    work_steps: WorkSteps,
) -> None:
    transform: Final[Transform] = prefix_transform(f'<xsl:for-each select="{select}">{number}|</xsl:for-each>', "")

    def build(depth: int) -> Callable[[], object]:
        return partial(transform, parse_xml(_number_chain(("item",) * depth, text="t", declarations=declarations)))

    work_steps.assert_linear(build, (150, 600))


def _number_chain(names: tuple[str, ...], *, text: str = "", declarations: str = "") -> str:
    # One element per name, each nested in the one before it and holding a <mark/> after its nested element.
    opened = "".join(f"<{name}>{text}" for name in names)
    closed = "".join(f"<mark/></{name.split()[0]}>" for name in reversed(names))
    return f"<doc{declarations}><part>{opened}{closed}</part></doc>"


_CHAIN_DEPTH: Final[int] = 80
_CHAIN_BOX: Final[int] = 40
_CHAIN: Final[tuple[str, ...]] = ("item",) * _CHAIN_BOX + ('box f="1"',) + ("item",) * (_CHAIN_DEPTH - _CHAIN_BOX - 1)


def _numbers(counts: Iterable[int]) -> str:
    # One number per count, each that many levels of 1 joined by periods and closed by a bar.
    return "".join(f"{'.'.join('1' * count)}|" for count in counts)


@pytest.mark.parametrize(
    ("select", "number", "expected"),
    [
        pytest.param("//mark", '<xsl:number count="part"/>', "1|" * _CHAIN_DEPTH, id="single"),
        pytest.param(
            "//mark",
            '<xsl:number count="part" from="box"/>',
            "|" * (_CHAIN_DEPTH - _CHAIN_BOX) + "1|" * _CHAIN_BOX,
            id="single-from",
        ),
        pytest.param("//mark", '<xsl:number count="none"/>', "|" * _CHAIN_DEPTH, id="single-unmatched"),
        pytest.param(
            "//mark", '<xsl:number level="multiple" count="part|mark"/>', "1.1|" * _CHAIN_DEPTH, id="multiple"
        ),
        pytest.param(
            "//mark",
            '<xsl:number level="multiple" count="part|mark" from="box"/>',
            "1|" * (_CHAIN_DEPTH - _CHAIN_BOX) + "1.1|" * _CHAIN_BOX,
            id="multiple-from",
        ),
        pytest.param(
            "//mark",
            '<xsl:number level="multiple" count="item|box"/>',
            _numbers(range(_CHAIN_DEPTH, 0, -1)),
            id="multiple-every-level",
        ),
        pytest.param(
            "//item",
            '<xsl:number level="multiple"/>',
            _numbers((*range(1, _CHAIN_BOX + 1), *range(_CHAIN_BOX + 1, _CHAIN_DEPTH))),
            id="multiple-default",
        ),
        pytest.param(
            "//item",
            '<xsl:number level="multiple" from="box"/>',
            _numbers((*range(1, _CHAIN_BOX + 1), *range(1, _CHAIN_DEPTH - _CHAIN_BOX))),
            id="multiple-default-from",
        ),
        pytest.param(
            "//item",
            '<xsl:number level="multiple" from="part/item"/>',
            _numbers((0, *range(1, _CHAIN_BOX), *range(_CHAIN_BOX, _CHAIN_DEPTH - 1))),
            id="multiple-default-from-same-name",
        ),
        pytest.param(
            "//mark",
            '<xsl:number level="multiple" count="*[name()=name(current())]"/>',
            "1|" * _CHAIN_DEPTH,
            id="multiple-count-reads-current",
        ),
        pytest.param(
            "//mark",
            '<xsl:number count="part" from="box[name()=name(current())]"/>',
            "1|" * _CHAIN_DEPTH,
            id="single-from-reads-current",
        ),
    ],
)
def test_number_deep_chain(
    select: str, number: str, expected: str, prefix_transform: Callable[[str, str], Transform]
) -> None:
    transform: Final[Transform] = prefix_transform(f'<xsl:for-each select="{select}">{number}|</xsl:for-each>', "")
    assert transform(parse_xml(_number_chain(_CHAIN))) == expected


@pytest.mark.parametrize(
    ("text", "declarations"),
    [
        pytest.param("", "", id="plain"),
        pytest.param("t", "", id="text"),
        pytest.param("", ' xmlns:q="urn:q"', id="namespaced"),
    ],
)
def test_number_deep_chain_default_count_then_prefixed_name(
    text: str, declarations: str, prefix_transform: Callable[[str, str], Transform]
) -> None:
    # The xml:note numbered last is the first prefixed name, so the names resolved before it change representation.
    transform: Final[Transform] = prefix_transform(
        '<xsl:for-each select="//item | /doc/*[last()]"><xsl:number level="multiple"/>|</xsl:for-each>', ""
    )
    source: Final[str] = _number_chain(_CHAIN, text=text, declarations=declarations).replace(
        "</doc>", "<xml:note/></doc>"
    )
    items: Final[str] = _numbers((*range(1, _CHAIN_BOX + 1), *range(_CHAIN_BOX + 1, _CHAIN_DEPTH)))
    assert transform(parse_xml(source)) == f"{items}1|"


def test_number_deep_chain_answers_each_source() -> None:
    transform: Final[Transform] = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:for-each select="//mark">'
            '<xsl:number level="multiple" count="item|box" from="box"/>|</xsl:for-each></xsl:template>'
        )
    )
    source: Final[turbohtml.Document] = parse_xml(_number_chain(("item",) * _CHAIN_DEPTH))
    first: Final[str] = transform(source)
    root: Final[Element | None] = source.root
    added: Final[Element | None] = parse_xml(_number_chain(("box", *("item",) * _CHAIN_DEPTH))).root
    assert isinstance(root, Element)
    assert isinstance(added, Element)
    root.append(added)
    assert first == _numbers(range(_CHAIN_DEPTH, 0, -1))
    assert transform(source) == f"{first}{_numbers(range(_CHAIN_DEPTH, -1, -1))}"


@pytest.mark.parametrize(
    ("select", "attributes", "single", "multiple", "any_level"),
    [
        pytest.param(
            "//para",
            'count="para[@lang=current()/@lang]"',
            "1,1,1,1,1,1,",
            "1,1,1,1,1,1,",
            "1,1,2,3,2,3,",
            id="count-child",
        ),
        pytest.param(
            "//para",
            'count="ch/para[@lang=current()/@lang]"',
            "1,1,,1,1,,",
            "1,1,,1,1,,",
            "1,1,1,2,2,2,",
            id="count-parent-step",
        ),
        pytest.param(
            "//para",
            'count="book//para[@lang=current()/@lang]"',
            "1,1,1,1,1,1,",
            "1,1,1,1,1,1,",
            "1,1,2,3,2,3,",
            id="count-descendant",
        ),
        pytest.param(
            "//para",
            'count="ch//para[@lang=current()/@lang]"',
            "1,1,1,1,1,,",
            "1,1,1,1,1,,",
            "1,1,2,3,2,2,",
            id="count-descendant-of-step",
        ),
        pytest.param(
            "//para",
            'count="para[matches(@lang, current()/@lang)]"',
            "1,1,1,1,1,1,",
            "1,1,1,1,1,1,",
            "1,1,2,3,2,3,",
            id="count-regular-expression",
        ),
        pytest.param(
            "//para",
            f'count="{"/".join(["*"] * 40)}[@lang=current()/@lang]"',
            ",,,,,,",
            ",,,,,,",
            "0,0,0,0,0,0,",
            id="count-long-path",
        ),
        pytest.param(
            "//text()",
            "count=\"key('by-lang', current()/../@lang)/text()\"",
            "1,1,,",
            "1,1,,",
            "1,1,1,",
            id="count-below-key",
        ),
        pytest.param(
            "//para",
            'count="/book/ch/para[@lang=current()/@lang]"',
            "1,1,,1,1,,",
            "1,1,,1,1,,",
            "1,1,1,2,2,2,",
            id="count-absolute",
        ),
        pytest.param(
            "//para",
            'count="para[position()=current()/@at]"',
            ",,,1,,1,",
            ",,,1,,1,",
            "0,1,0,3,0,4,",
            id="count-position",
        ),
        pytest.param(
            "//para",
            'count="para[@lang=current()/@lang][2]"',
            ",,,,,,",
            ",,,,,,",
            "0,0,0,0,0,0,",
            id="count-position-after-filter",
        ),
        pytest.param(
            "//para",
            'count="para[not(@lang=current()/@lang)]"',
            ",,1,,,,",
            ",,1,,,,",
            "0,1,1,1,3,3,",
            id="count-function",
        ),
        pytest.param(
            "//para",
            'count="para[math:max(current()/@at)]"',
            ",,,1,,1,",
            ",,,1,,1,",
            "0,1,0,3,0,4,",
            id="count-extension-function",
        ),
        pytest.param(
            "//para",
            'count="/descendant::para[math:max(current()/@at)]"',
            ",,,,,,",
            ",,,,,,",
            "0,1,0,1,1,1,",
            id="count-extension-function-among-descendants",
        ),
        pytest.param(
            "//para",
            'count="b:para[@lang=current()/@lang] | para[@lang=current()/@lang]"',
            "1,1,1,1,1,1,",
            "1,1,1,1,1,1,",
            "1,1,2,4,2,3,",
            id="count-prefixed",
        ),
        pytest.param(
            "//para",
            'count="ancestor::ch[@lang=current()/@lang]"',
            "1,,1,,1,,",
            "1,,1,,1,,",
            "1,0,1,1,1,1,",
            id="count-ancestor-axis",
        ),
        pytest.param(
            "//para",
            "count=\"key('by-lang', current()/@lang)\"",
            "1,1,1,1,1,1,",
            "1,1,1,1,1,1,",
            "1,1,2,3,2,3,",
            id="count-key",
        ),
        pytest.param(
            "//para",
            'count="descendant-or-self::para[@lang=current()/@lang]"',
            "1,1,1,1,1,1,",
            "1,1,1,1,1,1,",
            "1,1,2,3,2,3,",
            id="count-descendant-or-self",
        ),
        pytest.param(
            "//para",
            'count="*[@lang=current()/@lang] | ch"',
            "1,1,1,1,1,3,",
            "1.1,1.1,1.1,2.1,2.1,3,",
            "2,2,3,6,4,5,",
            id="count-with-static-alternative",
        ),
        pytest.param(
            "//para",
            'count="/ | para[@lang=current()/@lang]"',
            "1,1,1,1,1,1,",
            "1.1,1.1,1.1,1.1,1.1,1.1,",
            "2,2,3,4,3,4,",
            id="count-root",
        ),
        pytest.param(
            "//text()", 'count="text()[. = current()] | ch"', "1,1,1,", "1.1,1.1,2.1,", "2,2,3,", id="count-text"
        ),
        pytest.param(
            "//@at",
            'count="@at[. = current()]"',
            "1,1,1,1,1,1,1,",
            "1,1,1,1,1,1,1,",
            "1,1,1,1,1,1,1,",
            id="count-attribute",
        ),
        pytest.param(
            "//@at",
            'count="@*[. = current()] | para"',
            "1,1,1,1,1,1,1,",
            "1,1.1,2.1,1,1.1,2.1,1.1,",
            "1,2,3,4,5,6,7,",
            id="count-attribute-or-element",
        ),
        pytest.param(
            "//@at",
            'count="@at | para[@lang=current()/../@lang]"',
            "1,1,1,1,1,1,1,",
            "1,1.1,1.1,1,1.1,1.1,1.1,",
            "1,2,2,2,4,3,4,",
            id="count-attribute-without-predicate",
        ),
        pytest.param(
            "//@at",
            'count="@*[. = current()/../@lang]"',
            "1,,,1,1,,,",
            "1,,,1,1,,,",
            "1,0,0,1,1,0,0,",
            id="count-other-attribute",
        ),
        pytest.param(
            "//@at",
            'count="ch/@at[. = current()]"',
            "1,,,1,,,,",
            "1,,,1,,,,",
            "1,0,0,1,0,0,0,",
            id="count-attribute-of-step",
        ),
        pytest.param(
            "//@at",
            'count="@at/node()[current()]"',
            ",,,,,,,",
            ",,,,,,,",
            "0,0,0,0,0,0,0,",
            id="count-below-attribute",
        ),
        pytest.param(
            "//para",
            'from="ch[@lang=current()/@lang]"',
            "1,2,1,1,2,1,",
            "1,2,2.1,1,2,1,",
            "1,2,3,4,2,3,",
            id="from-child",
        ),
        pytest.param(
            "//para",
            'from="ch[position()=current()/@at]"',
            "1,2,1,1,2,1,",
            "1,2,2.1,1,2,1,",
            "1,2,3,4,5,6,",
            id="from-position",
        ),
        pytest.param(
            "//para",
            'count="para" from="//ch[@lang=current()/@lang]"',
            "1,2,1,1,2,1,",
            "1,2,2.1,1,2,1,",
            "1,2,3,4,2,3,",
            id="from-absolute",
        ),
        pytest.param(
            "//para",
            'count="para[@lang=current()/@lang]" from="ch[@lang=current()/@lang]"',
            "1,1,1,1,1,1,",
            "1,1,1,1,1,1,",
            "1,1,2,3,1,2,",
            id="count-and-from",
        ),
        pytest.param(
            "//@at",
            'count="para" from="@at[. = current()]"',
            ",,,,,,,",
            ",,,,,,,",
            "0,0,0,0,0,0,0,",
            id="from-attribute",
        ),
        pytest.param("//comment()", 'count="comment()[. = current()]"', "1,", "1,", "1,", id="count-comment"),
        pytest.param(
            "//para",
            'count="processing-instruction()[current()] | para[@lang=current()/@lang]"',
            "1,1,1,1,1,1,",
            "1,1,1,1,1,1,",
            "1,1,2,3,2,3,",
            id="count-processing-instruction",
        ),
    ],
)
def test_number_pattern_reading_current_node(
    select: str, attributes: str, single: str, multiple: str, any_level: str
) -> None:
    source = (
        '<book lang="0" xmlns:b="urn:b"><ch lang="1" at="1"><para lang="1" at="2">x</para>'
        '<para lang="2" at="1">y<para lang="1"/></para><!--n--><b:para lang="1"/></ch>'
        '<ch lang="2" at="2"><para lang="1" at="1"/>z<para lang="2" at="3"/></ch><para lang="2" at="1"/></book>'
    )

    def numbers(level: str) -> str:
        body = (
            '<xsl:key name="by-lang" match="para" use="@lang"/><xsl:template match="/">'
            f'<xsl:for-each select="{select}"><xsl:number level="{level}" {attributes}/>,</xsl:for-each>'
            "</xsl:template>"
        )
        return Transform(_sheet(body, declare='xmlns:b="urn:b" xmlns:math="http://exslt.org/math"'))(parse_xml(source))

    assert (numbers("single"), numbers("multiple"), numbers("any")) == (single, multiple, any_level)


def test_number_pattern_reading_current_node_through_id() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//p">'
        '<xsl:number level="any" count="p[@ref = id(current()/@ref)/@ref]"/>,</xsl:for-each></xsl:template>'
    )
    filler = "<x/>" * 300  # past the size at which id() indexes the document rather than walk it
    source = f'<r><p id="a" ref="a"/><p id="b" ref="a"/><p id="c" ref="b"/><p ref="c"/>{filler}</r>'
    assert Transform(_sheet(body))(parse_xml(source)) == "1,2,2,1,"


def test_number_pattern_with_key_keeps_match_set(work_steps: WorkSteps) -> None:
    group = "item[generate-id() = generate-id(key('by-category', @category)[1])]"

    def stylesheet(number: str) -> Transform:
        body = (
            '<xsl:key name="by-category" match="item" use="@category"/>'
            f'<xsl:template match="/"><xsl:for-each select="//{group}">{number},</xsl:for-each></xsl:template>'
        )
        return Transform(_sheet(body))

    numbered = stylesheet(f'<xsl:number level="any" count="{group}"/>')
    control = stylesheet('<xsl:value-of select="position()"/>')
    shared_items = '<item category="x"/>' * 200
    other_items = "".join(f'<item category="{i}"/>' for i in range(100))
    source = parse_xml(f"<r>{shared_items}{other_items}</r>")
    work_steps.assert_within(partial(numbered, source), partial(control, source), factor=20)
    assert numbered(source) == control(source) == f"{','.join(str(i) for i in range(1, 102))},"


@pytest.mark.parametrize(
    "predicate",
    [
        pytest.param("format-number(1, '0') = '1'", id="format-number"),
        pytest.param("string-length(system-property('xsl:version')) > 0", id="system-property"),
        pytest.param("not(function-available('missing'))", id="function-available"),
        pytest.param("not(element-available('missing'))", id="element-available"),
    ],
)
def test_number_pattern_run_fixed_functions_keep_match_set(predicate: str, work_steps: WorkSteps) -> None:
    numbered = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:for-each select="//item">'
            f'<xsl:number level="any" count="item[{predicate}]"/>,</xsl:for-each></xsl:template>'
        )
    )
    control = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:for-each select="//item">'
            '<xsl:value-of select="position()"/>,</xsl:for-each></xsl:template>'
        )
    )
    source = parse_xml(f"<r>{'<item/>' * 200}</r>")
    work_steps.assert_within(partial(numbered, source), partial(control, source), factor=20)
    assert numbered(source) == control(source) == f"{','.join(str(index) for index in range(1, 201))},"


@pytest.mark.parametrize(
    ("attributes", "level", "expected"),
    [
        pytest.param('count="i[@k=current()/@k]"', "any", "1,1,2,2,", id="count"),
        pytest.param('count="i" from="u[@k=current()/@k]"', "multiple", "1,2,1,2,", id="from"),
    ],
)
def test_number_pattern_reading_current_node_in_html(attributes: str, level: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//i">'
        f'<xsl:number level="{level}" {attributes}/>,</xsl:for-each></xsl:template>'
    )
    document = turbohtml.parse('<u k="1"><i k="1"></i><i k="2"></i></u><u k="2"><i k="1"></i><i k="2"></i></u>')
    assert Transform(_sheet(body))(document) == expected


@pytest.mark.parametrize(
    ("attributes", "level", "parse"),
    [
        pytest.param('count="u:para[@lang=current()/@lang]"', "single", parse_xml, id="count-unbound-prefix"),
        pytest.param('count="u:para[@lang=current()/@lang]"', "single", turbohtml.parse, id="html-prefix"),
        pytest.param('from="u:ch[@lang=current()/@lang]"', "single", parse_xml, id="from-unbound-prefix"),
        pytest.param('count="para[@lang=$missing]"', "any", parse_xml, id="count-predicate"),
        pytest.param(
            'count="para[@lang=current()/@lang][$missing]"', "single", parse_xml, id="count-position-predicate"
        ),
        pytest.param('count="para[position() = $missing]"', "single", parse_xml, id="count-position-run"),
        pytest.param('count="ch[@lang=$missing]//para"', "single", parse_xml, id="count-ancestor-predicate"),
        pytest.param('count="ch/@lang[. = $missing]"', "single", parse_xml, id="count-attribute-predicate"),
        pytest.param('count="ancestor::ch[@lang=$missing]"', "single", parse_xml, id="count-evaluated-whole"),
        pytest.param(
            'count="para[@lang=current()/@lang]" from="ch[@lang=$missing]"', "multiple", parse_xml, id="from-predicate"
        ),
        pytest.param(
            'count="para[@lang=$missing]" from="ch[@lang=current()/@lang]"',
            "multiple",
            parse_xml,
            id="count-before-from",
        ),
    ],
)
def test_number_pattern_reading_current_node_error(
    attributes: str, level: str, parse: Callable[[str], turbohtml.Document]
) -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//para | //@lang">'
        f'<xsl:number level="{level}" {attributes}/>,</xsl:for-each></xsl:template>'
    )
    transform = Transform(_sheet(body))
    with pytest.raises(ValueError, match="xsl:number pattern error"):
        transform(parse('<book><ch lang="1"><para lang="1"/><para lang="2"/></ch></book>'))


@pytest.mark.parametrize(
    ("markup", "selection", "parse"),
    [
        pytest.param(f"<r>{'<p/><q/>' * 100}</r>", "r/*", parse_xml, id="xml-names"),
        pytest.param(f'<r xmlns:a="urn:a">{"<a:p/><p/>" * 100}</r>', "r/*", parse_xml, id="xml-expanded-names"),
        pytest.param(f'<r xmlns:a="urn:a">{"x<a:p/>y<p/>" * 100}</r>', "r/*", parse_xml, id="xml-text-siblings"),
        pytest.param(f"<body>{'<p></p><q></q>' * 100}</body>", "//body/*", turbohtml.parse, id="html-names"),
    ],
)
def test_number_alternating_siblings_beyond_a_short_scan(
    markup: str, selection: str, parse: Callable[[str], Node], compile_numbers: Callable[[str], Transform]
) -> None:
    compiled: Final[Transform] = compile_numbers(
        f'<xsl:template match="/"><xsl:for-each select="{selection}"><xsl:number/><xsl:text>|</xsl:text>'
        "</xsl:for-each></xsl:template>"
    )
    assert compiled(parse(markup)) == "".join(f"{index // 2 + 1}|" for index in range(200))


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        pytest.param("", ["1|2|3|", "1|", "1|2|"], id="forward"),
        pytest.param(
            '<xsl:sort select="@id" data-type="number" order="descending"/>',
            ["3|2|1|", "1|", "2|1|"],
            id="reverse",
        ),
    ],
)
def test_number_any_compiled_reuse_across_documents(
    prefix_transform: Callable[[str, str], Transform], sort: str, expected: list[str]
) -> None:
    transform: Final[Transform] = prefix_transform(
        f'<xsl:for-each select="root/p">{sort}<xsl:number level="any"/><xsl:text>|</xsl:text></xsl:for-each>',
        "",
    )
    assert [
        transform(parse_xml(source))
        for source in (
            '<root><p id="1"/><p id="2"/><p id="3"/></root>',
            '<root><p id="1"/></root>',
            '<root><p id="1"/><p id="2"/></root>',
        )
    ] == expected


@pytest.fixture
def prefix_transform() -> Callable[[str, str], Transform]:
    def compile_prefix(body: str, declarations: str) -> Transform:
        return Transform(
            parse_xml(
                '<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
                f'<xsl:output method="text"/>{declarations}<xsl:template match="/">{body}</xsl:template>'
                "</xsl:stylesheet>"
            )
        )

    return compile_prefix


@pytest.mark.parametrize(
    ("picture", "single", "multiple"),
    [
        pytest.param(None, "1", "1.2.3", id="default"),
        pytest.param("1", "1", "1.2.3", id="one-token"),
        pytest.param("", "1", "1.2.3", id="empty"),
        pytest.param("()", "()1", "()1.2.3", id="no-token"),
        pytest.param("(1)", "(1)", "(1.2.3)", id="prefix-suffix"),
        pytest.param("(1", "(1", "(1.2.3", id="prefix"),
        pytest.param("1)", "1)", "1.2.3)", id="suffix"),
        pytest.param("(01)", "(01)", "(01.02.03)", id="padded"),
        pytest.param("A", "A", "A.B.C", id="alphabetic"),
        pytest.param("1.1", "1", "1.2.3", id="explicit-period"),
        pytest.param("(A-1)", "(A)", "(A-2-3)", id="explicit-hyphen"),
        pytest.param("1:1/1", "1", "1:2/3", id="two-separators"),
    ],
)
def test_number_separator(
    picture: str | None,
    single: str,
    multiple: str,
    number_transform: Callable[[str | None], Transform],
) -> None:
    transform: Final[Transform] = number_transform(picture)
    assert [
        transform(parse_xml(source))
        for source in (
            "<root><p><target/></p></root>",
            "<root><p><p/><p><p/><p/><p><target/></p></p></p></root>",
        )
    ] == [single, multiple]


@pytest.fixture
def number_transform() -> Callable[[str | None], Transform]:
    def compile_number(picture: str | None) -> Transform:
        formatting: Final[str] = "" if picture is None else f' format="{picture}"'
        return Transform(
            parse_xml(
                '<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
                '<xsl:output method="text"/><xsl:template match="/">'
                '<xsl:for-each select="//target">'
                f'<xsl:number level="multiple" count="p"{formatting}/>'
                "</xsl:for-each></xsl:template></xsl:stylesheet>"
            )
        )

    return compile_number


@pytest.mark.parametrize(
    ("context", "patterns", "expected"),
    [
        pytest.param(
            ('<root><p cat="a"/><p cat="b"/><p cat="a"/></root>', "root/p"),
            "count=\"p[@cat='a']\"",
            "1|1|2|",
            id="static-attribute",
        ),
        pytest.param(
            ("<root><section><p/><p/></section><section><p/><p/></section></root>", "//p"),
            'count="p[1]"',
            "1|1|2|2|",
            id="first-child-per-parent",
        ),
        pytest.param(
            ("<root><section><p/><p/></section><section><p/><p/></section></root>", "//p"),
            'count="p[position()=last()]"',
            "0|1|1|2|",
            id="last-child-per-parent",
        ),
        pytest.param(
            ("<root><p/><p/><p/></root>", "root/p"),
            'count="p[position() mod 2 = 1]"',
            "1|1|2|",
            id="positional-arithmetic",
        ),
        pytest.param(
            ("<root><p/><p/><p/></root>", "root/p"),
            'count="p[true()]"',
            "1|2|3|",
            id="builtin-true",
        ),
        pytest.param(
            ('<root><p cat="a"/><p cat="b"/><p cat="a"/></root>', "root/p"),
            "count=\"p[not(@cat='b')]\"",
            "1|1|2|",
            id="builtin-not",
        ),
        pytest.param(
            ("<root><p>A</p><p> bb </p><p/></root>", "root/p"),
            'count="p[string-length(normalize-space(.)) &gt; 1]"',
            "0|1|1|",
            id="nested-builtins",
        ),
        pytest.param(
            ('<root><p cat="a"/><p cat="b"/><p cat="a"/></root>', "root/p"),
            "count=\"p|p[@cat='a']\"",
            "1|2|3|",
            id="overlapping-union",
        ),
        pytest.param(
            ('<root><p cat="a"/><p id="b"/><p/></root>', "root/p"),
            'count="p[count(@cat|@id) &gt; 0]"',
            "1|2|2|",
            id="union-inside-predicate",
        ),
        *(
            pytest.param(
                ('<root><p cat="a"/><p cat="b"/><p cat="a"/></root>', "root/p"),
                f'count="{pattern}"',
                "1|2|2|",
                id=f"dynamic-union-{index}",
            )
            for index, pattern in enumerate((
                "p[@cat='a']|p[@cat=current()/@cat]",
                "p[@cat=current()/@cat]|p[@cat='a']",
            ))
        ),
        pytest.param(
            ("<root><p/><p/></root>", "root/p"),
            'count="q|p[false()]"',
            "0|0|",
            id="empty-static-union",
        ),
        pytest.param(
            (
                (
                    '<root><section cut="yes"><p/><p/></section><section><p/></section>'
                    '<section cut="yes"><p/></section></root>'
                ),
                "//p",
            ),
            'count="p" from="section[@cut=\'yes\']"',
            "1|2|3|1|",
            id="static-from-predicate",
        ),
        pytest.param(
            ("<root>a<p>b</p>c<p>d</p></root>", "//text()"),
            'count="text()"',
            "1|2|3|4|",
            id="text-node-test",
        ),
        pytest.param(
            ('<root><p cat="a"/><p cat="b"/><p cat="a"/></root>', "root/p"),
            "count=\"p[matches(@cat, '^a$')]\"",
            "1|1|2|",
            id="regex-builtin",
        ),
    ],
)
def test_number_static_patterns(
    context: tuple[str, str],
    patterns: str,
    expected: str,
    static_pattern_transform: Callable[[str, str, str], Transform],
) -> None:
    transform: Final[Transform] = static_pattern_transform(context[1], patterns, "")
    assert [transform(parse_xml(context[0])) for _ in range(2)] == [expected, expected]


@pytest.mark.parametrize(
    ("patterns", "declarations", "cause"),
    [
        pytest.param('count="p[true(1)]"', "", "", id="builtin-arity"),
        pytest.param('count="p[count(1)]"', "", r" \(count\(\) of a non-node-set\)", id="builtin-argument-type"),
        pytest.param('count="p[unknown()]"', "", "", id="unknown-function"),
        pytest.param('count="p|unknown:p"', "", "", id="unknown-namespace-union"),
        pytest.param('count="p[unknown:value]"', "", "", id="unknown-namespace-predicate"),
        pytest.param(
            'count="p[$flag]"',
            '<xsl:variable name="flag" select="true()"/>',
            r" \(a reference to an unbound variable\)",
            id="local-variable",
        ),
        pytest.param('count="p" from="section[true(1)]"', "", "", id="from-builtin-error"),
    ],
)
def test_number_pattern_failure_reuse(
    patterns: str, declarations: str, cause: str, static_pattern_transform: Callable[[str, str, str], Transform]
) -> None:
    transform: Final[Transform] = static_pattern_transform("//p", patterns, declarations)
    for source in ("<root><section><p/></section></root>", "<root><section><p/><p/></section></root>"):
        with pytest.raises(ValueError, match=f"^xslt: xsl:number pattern error{cause}$"):
            transform(parse_xml(source))
    assert not transform(parse_xml("<root><q/></root>"))


@pytest.fixture
def static_pattern_transform() -> Callable[[str, str, str], Transform]:
    def compile_patterns(select: str, patterns: str, declarations: str) -> Transform:
        return Transform(
            parse_xml(
                '<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
                '<xsl:output method="text"/><xsl:template match="/">'
                f'<xsl:for-each select="{select}">{declarations}'
                f'<xsl:number level="any" {patterns}/><xsl:text>|</xsl:text>'
                "</xsl:for-each></xsl:template></xsl:stylesheet>"
            )
        )

    return compile_patterns


_XSLT_NS: Final[str] = "http://www.w3.org/1999/XSL/Transform"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:value-of select="@("/></xsl:template>', "value-of select", id="select"
        ),
        pytest.param('<xsl:template match="@("/>', "pattern", id="match"),
        pytest.param('<xsl:template match="/"><xsl:number count="@("/></xsl:template>', "pattern", id="number-count"),
        pytest.param(
            '<xsl:template match="/"><out value="{@(}"/></xsl:template>', "attribute value template", id="literal-avt"
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:element name="{@("/></xsl:template>',
            "attribute value template",
            id="element-name-avt",
        ),
        pytest.param(
            '<xsl:template match="/"><out><xsl:attribute name="a" namespace="{@("/></out></xsl:template>',
            "attribute value template",
            id="attribute-namespace-avt",
        ),
    ],
)
def test_transform_compile_rejects_invalid_stylesheet(body: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Transform(_stylesheet(body))


def _stylesheet(body: str) -> turbohtml.Document:
    return turbohtml.parse_xml(
        f'<xsl:stylesheet version="1.0" xmlns:xsl="{_XSLT_NS}"><xsl:output method="text"/>{body}</xsl:stylesheet>'
    )


def test_transform_compile_rejects_non_node_stylesheet() -> None:
    with pytest.raises(TypeError):
        Transform("not a node")  # ty: ignore[invalid-argument-type]  # wrong type on purpose


def test_transform_compile_reuses_documents_and_parameters() -> None:
    convert = Transform(
        _stylesheet(
            '<xsl:param name="suffix"/><xsl:template match="/">'
            '<xsl:value-of select="concat(r/value, $suffix)"/></xsl:template>'
        )
    )

    assert [
        convert(turbohtml.parse_xml("<r><value>one</value></r>"), suffix="'-1'"),
        convert(turbohtml.parse_xml("<r><value>two</value></r>"), suffix="'-2'"),
    ] == ["one-1", "two-2"]


@pytest.mark.parametrize(
    ("body", "selector", "attribute", "replacement", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:value-of select="\'before\'"/></xsl:template>',
            "xsl:value-of",
            "select",
            "'after'",
            "before",
            id="expression",
        ),
        pytest.param(
            '<xsl:template match="/"><p:leaf xmlns:p="urn:before"/></xsl:template>',
            "p:leaf",
            "xmlns:p",
            "urn:after",
            '<p:leaf xmlns:p="urn:before"/>',
            id="namespace",
        ),
    ],
)
def test_transform_compile_snapshots_stylesheet(
    body: str,
    selector: str,
    attribute: str,
    replacement: str,
    expected: str,
) -> None:
    stylesheet: Final[turbohtml.Document] = _sheet(body, method="xml")
    convert: Final[Transform] = Transform(stylesheet)
    value: Final[Element | None] = stylesheet.find(selector)
    assert value is not None
    value.attrs[attribute] = replacement
    assert convert(turbohtml.parse_xml("<r/>")) == expected


def test_transform_compile_rejects_invalid_import(tmp_path: Path) -> None:
    (tmp_path / "imported.xsl").write_text(
        f'<xsl:stylesheet version="1.0" xmlns:xsl="{_XSLT_NS}">'
        '<xsl:template match="/"><xsl:value-of select="@("/></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    stylesheet = _stylesheet('<xsl:import href="imported.xsl"/>')

    with pytest.raises(ValueError, match="value-of select"):
        Transform(stylesheet, base_url=str(tmp_path / "main.xsl"), import_root=tmp_path)


def test_transform_compile_is_thread_safe() -> None:
    convert = Transform(
        _stylesheet(
            '<xsl:param name="suffix"/><xsl:template match="/">'
            '<xsl:value-of select="concat(r/value, $suffix)"/></xsl:template>'
        )
    )
    barrier = threading.Barrier(4)

    def run(index: int) -> str:
        barrier.wait()
        return convert(turbohtml.parse_xml(f"<r><value>{index}</value></r>"), suffix=f"'-{index}'")

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(run, range(4)))

    assert results == ["0-0", "1-1", "2-2", "3-3"]


_XSLT: Final[str] = "http://www.w3.org/1999/XSL/Transform"


def test_transform_text_output_collects_deep_descendants() -> None:
    source = parse_xml(_nested_xml("bottom"))
    stylesheet = parse_xml(
        f'<xsl:stylesheet version="1.0" xmlns:xsl="{_XSLT}"><xsl:output method="text"/>'
        '<xsl:template match="/"><xsl:copy-of select="."/></xsl:template></xsl:stylesheet>'
    )

    assert Transform(stylesheet)(source) == "bottom"


def _nested_xml(inner: str) -> str:
    levels = 1_200
    return "<x>" * levels + inner + "</x>" * levels


def test_copy_of_shadowed_prefixes_scales_linearly(work_steps: WorkSteps) -> None:
    sheet = Transform(
        parse_xml(
            f'<xsl:stylesheet version="1.0" xmlns:xsl="{_XSLT}">'
            '<xsl:template match="/"><xsl:for-each select="//item"><xsl:copy-of select="."/>'
            "</xsl:for-each></xsl:template></xsl:stylesheet>"
        )
    )

    def build(depth: int) -> Callable[[], object]:
        opening = "".join(
            f'<a xmlns:p0="urn:{index}" xmlns:p1="urn:{index}" xmlns:p2="urn:{index}">' for index in range(depth)
        )
        return partial(sheet, parse_xml(f"{opening}<item/>{'</a>' * depth}"))

    work_steps.assert_linear(build, (100, 400))


@pytest.mark.parametrize(
    "instruction",
    [
        pytest.param('<xsl:copy-of select="."/>', id="copy-of"),
        pytest.param("<xsl:copy/>", id="copy"),
    ],
)
@pytest.mark.parametrize(
    "item",
    [
        pytest.param("<item/>", id="siblings"),
        # each item has a parent of its own, so none reuses the declarations the previous copy collected
        pytest.param("<s><item/></s>", id="separate-parents"),
    ],
)
def test_copy_of_repeated_namespaces_has_allowance(instruction: str, item: str) -> None:
    body = (
        f'<xsl:template match="/"><out><xsl:for-each select="//item">{instruction}</xsl:for-each></out></xsl:template>'
    )
    with pytest.raises(ValueError, match="copied namespace declarations exceed the allowance"):
        _run(f'<r xmlns:p="urn:{"p" * 12000}">{item * 1000}</r>', body, method="xml")


def test_copied_attribute_namespaces_have_allowance() -> None:
    items = '<item p:a="1"/>' * 1000
    body = (
        '<xsl:template match="/"><out><xsl:for-each select="//item"><e><xsl:copy-of select="@*"/></e>'
        "</xsl:for-each></out></xsl:template>"
    )
    with pytest.raises(ValueError, match="copied namespace declarations exceed the allowance"):
        _run(f'<r xmlns:p="urn:{"p" * 12000}">{items}</r>', body, method="xml")


def test_copy_of_namespace_allowance_grows_with_source() -> None:
    uri = f"urn:{'p' * 12000}"
    text = "x" * 300
    source_item = f"<item>{text}</item>"
    copied_item = f'<item xmlns:p="{uri}">{text}</item>'
    body = '<xsl:template match="/"><out><xsl:copy-of select="/r/item"/></out></xsl:template>'
    assert (
        _run(f'<r xmlns:p="{uri}">{source_item * 1000}</r>', body, method="xml") == f"<out>{copied_item * 1000}</out>"
    )


def test_copy_of_few_namespaces_preserves_declarations() -> None:
    body = '<xsl:template match="/"><out><xsl:copy-of select="/r/item"/></out></xsl:template>'
    assert _run('<r xmlns:p="urn:p"><item/><item/></r>', body, method="xml") == (
        '<out><item xmlns:p="urn:p"/><item xmlns:p="urn:p"/></out>'
    )


def test_transform_cdata_conversion_reaches_deep_descendants() -> None:
    source = parse_xml(_nested_xml("<leaf>bottom</leaf>"))
    stylesheet = parse_xml(
        f'<xsl:stylesheet version="1.0" xmlns:xsl="{_XSLT}">'
        '<xsl:output method="xml" omit-xml-declaration="yes" cdata-section-elements="leaf"/>'
        '<xsl:template match="/"><xsl:copy-of select="."/></xsl:template></xsl:stylesheet>'
    )

    assert "<leaf><![CDATA[bottom]]></leaf>" in Transform(stylesheet)(source)


def test_transform_strip_space_reaches_deep_descendants_and_restores_source() -> None:
    source = parse_xml(_nested_xml("  <leaf>bottom</leaf>  "))
    before = source.html
    stylesheet = parse_xml(
        f'<xsl:stylesheet version="1.0" xmlns:xsl="{_XSLT}"><xsl:output method="text"/>'
        '<xsl:strip-space elements="*"/><xsl:template match="/">'
        '<xsl:value-of select="."/></xsl:template></xsl:stylesheet>'
    )

    assert Transform(stylesheet)(source) == "bottom"
    assert source.html == before


@pytest.mark.parametrize("padding", [pytest.param(1, id="small"), pytest.param(16, id="indexed")])
@pytest.mark.parametrize(
    ("declarations", "body", "expected"),
    [
        pytest.param(
            '<xsl:template name="target">first</xsl:template><xsl:template name="target">second</xsl:template>',
            '<xsl:call-template name="target"/>' * 2,
            "<out>firstfirst</out>",
            id="first-named-template",
        ),
        pytest.param(
            '<xsl:key name="target" match="p" use="@value"/><xsl:key name="target" match="q" use="@value"/>',
            "<xsl:value-of select=\"count(key('target','v'))\"/>:<xsl:value-of select=\"key('target','v')/@kind\"/>",
            "<out>1:P</out>",
            id="first-key-declaration",
        ),
        pytest.param(
            '<xsl:attribute-set name="base"><xsl:attribute name="c">3</xsl:attribute></xsl:attribute-set>'
            '<xsl:attribute-set name="target" use-attribute-sets="base">'
            '<xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
            '<xsl:attribute-set name="target"><xsl:attribute name="b">2</xsl:attribute></xsl:attribute-set>',
            '<item xsl:use-attribute-sets="target"/>',
            '<out><item c="3" a="1" b="2"/></out>',
            id="attribute-set-duplicates-and-chain",
        ),
        pytest.param(
            '<xsl:attribute-set name="target"><xsl:attribute name="a">1</xsl:attribute>'
            '<xsl:attribute name="b">1</xsl:attribute></xsl:attribute-set>'
            '<xsl:attribute-set name="other"><xsl:attribute name="a">2</xsl:attribute>'
            '<xsl:attribute name="b">2</xsl:attribute></xsl:attribute-set>'
            '<xsl:attribute-set name="target"><xsl:attribute name="b">3</xsl:attribute></xsl:attribute-set>',
            '<item xsl:use-attribute-sets="target other target"/>',
            '<out><item a="1" b="3"/></out>',
            id="attribute-set-duplicates-named-twice",
        ),
        pytest.param(
            '<xsl:attribute-set name="outer" use-attribute-sets="target"/>'
            '<xsl:attribute-set name="target"><xsl:attribute name="a">1</xsl:attribute></xsl:attribute-set>'
            '<xsl:attribute-set name="target"><xsl:attribute name="b">2</xsl:attribute></xsl:attribute-set>',
            '<item xsl:use-attribute-sets="outer"/>',
            '<out><item a="1" b="2"/></out>',
            id="attribute-set-duplicates-used-before-definition",
        ),
        pytest.param("", '<item xsl:use-attribute-sets="missing"/>', "<out><item/></out>", id="missing-attribute-set"),
        pytest.param(
            '<xsl:key name="target" match="p" use="@value"/>',
            "<xsl:value-of select=\"count(key('target','absent'))\"/>",
            "<out>0</out>",
            id="missing-key-value",
        ),
    ],
)
def test_transform_name_indexes(
    padding: int,
    declarations: str,
    body: str,
    expected: str,
    indexed_transform: Callable[[int, str, str], Transform],
) -> None:
    transform: Final[Transform] = indexed_transform(padding, declarations, body)
    assert [
        transform(parse_xml('<root><p value="v" kind="P"/><q value="v" kind="Q"/></root>')).strip() for _ in range(2)
    ] == [expected, expected]


@pytest.mark.parametrize("padding", [pytest.param(1, id="small"), pytest.param(16, id="indexed")])
@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param('<xsl:call-template name="missing"/>', "undeclared template", id="template"),
        pytest.param("<xsl:value-of select=\"key('missing','v')\"/>", "undeclared key", id="key"),
    ],
)
def test_transform_name_index_missing(
    padding: int, body: str, message: str, indexed_transform: Callable[[int, str, str], Transform]
) -> None:
    transform: Final[Transform] = indexed_transform(padding, "", body)
    with pytest.raises(ValueError, match=message):
        transform(parse_xml("<root/>"))


def test_transform_name_index_reuse(indexed_transform: Callable[[int, str, str], Transform]) -> None:
    transform: Final[Transform] = indexed_transform(
        16,
        '<xsl:key name="target" match="p" use="@value"/>'
        "<xsl:template name=\"target\"><xsl:value-of select=\"key('target','v')/@kind\"/></xsl:template>",
        '<xsl:call-template name="target"/>',
    )
    assert [transform(parse_xml(f'<root><p value="v" kind="{kind}"/></root>')).strip() for kind in ("A", "B", "A")] == [
        "<out>A</out>",
        "<out>B</out>",
        "<out>A</out>",
    ]


@pytest.fixture
def indexed_transform() -> Callable[[int, str, str], Transform]:
    def compile_transform(padding: int, declarations: str, body: str) -> Transform:
        return Transform(
            parse_xml(
                """<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" """
                """version="1.0"><xsl:output method="xml" omit-xml-declaration="yes"/>"""
                f"""{
                    "".join(
                        f'<xsl:template name="unused{index}"/>'
                        f'<xsl:key name="unused{index}" match="unused" use="@value"/>'
                        f'<xsl:attribute-set name="unused{index}"/>'
                        for index in range(padding)
                    )
                }"""
                f"""{declarations}<xsl:template match="/"><out>{body}</out></xsl:template></xsl:stylesheet>"""
            )
        )

    return compile_transform


@pytest.mark.parametrize(
    ("source", "instructions", "rules", "expected"),
    [
        pytest.param(
            f"""<root><p {" ".join(f'a{index}="{index}"' for index in range(96))}/></root>""",
            '<xsl:apply-templates select="root/p/@*"/>' * 2,
            "".join(f'<xsl:template match="@a{index}">{index}|</xsl:template>' for index in range(96)),
            "".join(f"{index}|" for index in range(96)) * 2,
            id="many-attribute-rules",
        ),
        pytest.param(
            "<root><p/></root>",
            (
                """<xsl:apply-templates select="root/p"/>"""
                f"""{"".join(f'<xsl:apply-templates select="root/p" mode="view{index}"/>' for index in range(64))}"""
                """<xsl:apply-templates select="root/p"/>"""
            )
            * 2,
            """<xsl:template match="p">default|</xsl:template>"""
            f"""{
                "".join(f'<xsl:template match="p" mode="view{index}">{index}|</xsl:template>' for index in range(64))
            }""",
            (f"default|{''.join(f'{index}|' for index in range(64))}default|") * 2,
            id="many-named-and-default-modes",
        ),
        pytest.param(
            f"<root>{'<p/>' * 40}</root>",
            '<xsl:apply-templates select="root/p"/>' * 2,
            '<xsl:template match="p">X</xsl:template>',
            "X" * 80,
            id="growing-cache",
        ),
        pytest.param(
            "<root><p/></root>",
            '<xsl:apply-templates select="root/p"/>'
            '<xsl:apply-templates select="root/p" mode="m"/>'
            '<xsl:apply-templates select="root/p" mode="n"/>'
            '<xsl:apply-templates select="root/p" mode="m"/>'
            '<xsl:apply-templates select="root/p"/>',
            '<xsl:template match="p">D</xsl:template>'
            '<xsl:template match="p" mode="m">M</xsl:template>'
            '<xsl:template match="p" mode="n">N</xsl:template>',
            "DMNMD",
            id="mode-content-and-default",
        ),
        pytest.param(
            "<root><p/></root>",
            '<xsl:apply-templates select="root/p" mode="caa"/><xsl:apply-templates select="root/p"/>',
            '<xsl:template match="p">D</xsl:template><xsl:template match="p" mode="caa">M</xsl:template>',
            "MD",
            id="named-mode-hashes-to-default-slot",
        ),
        pytest.param(
            '<root><p a="1" b="2"/></root>',
            '<xsl:apply-templates select="root/p/@*"/>' * 2,
            '<xsl:template match="@a">A<xsl:value-of select="."/></xsl:template>'
            '<xsl:template match="@b">B<xsl:value-of select="."/></xsl:template>',
            "A1B2A1B2",
            id="attribute-indices",
        ),
        pytest.param(
            "<root><p>A<b>B</b><!--ignored--></p></root>",
            '<xsl:apply-templates select="root/p"/>' * 2,
            "",
            "ABAB",
            id="cached-builtin-misses",
        ),
        pytest.param(
            '<root><p a="A" b="B"/></root>',
            '<xsl:apply-templates select="root/p/@*"/>' * 2,
            "",
            "ABAB",
            id="cached-attribute-misses",
        ),
        pytest.param(
            "<root><p/><p/></root>",
            '<xsl:apply-templates select="root/p"/>' * 2,
            '<xsl:template match="p" priority="1">L</xsl:template>'
            '<xsl:template match="p" priority="2">H</xsl:template>',
            "HHHH",
            id="priority",
        ),
        pytest.param(
            "<root><p/><q/></root>",
            '<xsl:apply-templates select="root/*"/>' * 2,
            '<xsl:template match="p|q">A</xsl:template><xsl:template match="p|q">B</xsl:template>',
            "BBBB",
            id="union-and-position-tie",
        ),
    ],
)
def test_transform_rule_cache(
    source: str,
    instructions: str,
    rules: str,
    expected: str,
    cached_transform: Callable[[str, str], Transform],
) -> None:
    transform: Final[Transform] = cached_transform(instructions, rules)
    assert [transform(parse_xml(source)) for _ in range(2)] == [expected, expected]


def test_transform_rule_cache_reuse(cached_transform: Callable[[str, str], Transform]) -> None:
    transform: Final[Transform] = cached_transform(
        '<xsl:apply-templates select="root/p"/>' * 2,
        '<xsl:template match="p"><xsl:value-of select="."/></xsl:template>',
    )
    assert [transform(parse_xml(f"<root><p>{value}</p></root>")) for value in ("first", "second", "first")] == [
        "firstfirst",
        "secondsecond",
        "firstfirst",
    ]


@pytest.fixture
def cached_transform() -> Callable[[str, str], Transform]:
    def compile_transform(instructions: str, rules: str) -> Transform:
        return Transform(
            parse_xml(
                """<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" """
                """version="1.0"><xsl:output method="text"/>"""
                f"""{"".join(f'<xsl:template match="unused{index}"/>' for index in range(16))}"""
                f"""<xsl:template match="/">{instructions}</xsl:template>{rules}</xsl:stylesheet>"""
            )
        )

    return compile_transform


@pytest.mark.parametrize("library", [pytest.param("core", id="turbohtml"), pytest.param("competitors.lxml", id="lxml")])
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("transform-names", id="many-declarations"),
        pytest.param("transform-names-small", id="small"),
        pytest.param("transform-names-compile", id="compile-source"),
    ],
)
def test_name_benchmark_output(library: str, name: str) -> None:
    operation: Final[Callable[[tuple[str, str]], str]] = pytest.importorskip(
        f"bench.{library}", exc_type=ImportError
    ).OPERATIONS["transform-names"][0]
    _, _, load = next(benchmark for benchmark in benchmarks() if benchmark[0] == name)
    expected: Final[str] = f"""<out>{'<item marker="hit">1</item>' * 256}</out>"""
    assert str(operation(cast("tuple[str, str]", load()))).strip() == expected


@pytest.mark.parametrize("library", [pytest.param("core", id="turbohtml"), pytest.param("competitors.lxml", id="lxml")])
@pytest.mark.parametrize(
    ("case", "positions", "instructions"),
    [
        pytest.param(0, range(1, 201), 1, id="single-200"),
        pytest.param(1, range(1, 201), 8, id="repeated-200"),
        pytest.param(2, range(1, 2_001), 1, id="single-2000"),
        pytest.param(3, range(1, 2_001), 8, id="repeated-2000"),
        pytest.param(4, range(1, 2), 8, id="one-node"),
        pytest.param(5, range(200, 0, -1), 8, id="reverse"),
        pytest.param(6, range(1, 201), 0, id="no-number"),
    ],
)
def test_number_benchmark_output(library: str, case: int, positions: range, instructions: int) -> None:
    operation: Final[Callable[[tuple[str, str]], str]] = pytest.importorskip(
        f"bench.{library}", exc_type=ImportError
    ).OPERATIONS["transform-number"][0]
    expected: Final[str] = "".join(f"{f'{position}:' * instructions}|" for position in positions)
    assert str(operation(cast("tuple[str, str]", INPUTS["transform-number"]()[case][1]))) == expected


@pytest.mark.parametrize(
    ("name", "instructions", "positions"),
    [
        pytest.param("transform-number", 8, range(1, 2_001), id="repeated"),
        pytest.param("transform-number-single", 1, range(1, 2_001), id="single"),
        pytest.param("transform-number-any", 1, range(1, 1_025), id="any-forward"),
        pytest.param("transform-number-any-reversed", 1, range(1_024, 0, -1), id="any-reverse"),
        pytest.param("transform-number-count", 1, range(1, 1_025), id="any-count"),
        pytest.param("transform-number-predicate", 1, range(1, 1_025), id="any-predicate"),
    ],
)
def test_codspeed_number_benchmark_output(name: str, instructions: int, positions: range) -> None:
    _, operation, load = next(case for case in benchmarks() if case[0] == name)
    expected: Final[str] = "".join(f"{f'{position}:' * instructions}|" for position in positions)
    assert cast("Callable[[tuple[str, str]], str]", operation)(cast("tuple[str, str]", load())) == expected


@pytest.mark.parametrize("library", [pytest.param("core", id="turbohtml"), pytest.param("competitors.lxml", id="lxml")])
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param(7, "".join(f"{ordinal}:|" for ordinal in range(1, 33)), id="any-small"),
        pytest.param(8, "".join(f"{ordinal}:|" for ordinal in range(1, 1_025)), id="any-forward"),
        pytest.param(9, "".join(f"{ordinal}:|" for ordinal in range(1_024, 0, -1)), id="any-reverse"),
        pytest.param(10, "1024:|", id="any-last-only"),
        pytest.param(11, "".join(f"{ordinal}:|" * 2 for ordinal in range(1, 513)), id="any-alternating"),
        pytest.param(12, "".join(f"{ordinal}:|" for ordinal in range(1, 1_025)), id="any-mixed-nodes"),
        pytest.param(13, f"{'1:' * 8}|", id="any-repeated"),
        pytest.param(14, "".join(f"{ordinal}:|" for ordinal in range(1, 1_025)), id="any-explicit-count"),
        pytest.param(15, "1:|2:|", id="any-two-nodes"),
        pytest.param(16, "".join(f"{ordinal}:|" for ordinal in range(1, 9)), id="any-eight-nodes"),
        pytest.param(17, "1:|", id="count-single-call"),
        pytest.param(18, "1:|", id="predicate-single-call"),
        pytest.param(19, "1:|", id="union-single-call"),
        pytest.param(20, "".join(f"{ordinal}:|" for ordinal in range(1, 1_025)), id="count-predicate"),
        pytest.param(22, "".join(f"{ordinal}:|" for ordinal in range(1, 65)) * 16, id="count-from-sections"),
        pytest.param(23, "".join(f"{ordinal}:|" for ordinal in range(1_024, 0, -1)), id="count-reverse"),
        pytest.param(24, "".join(f"{f'{ordinal}:' * 8}|" for ordinal in range(1, 1_025)), id="count-repeated"),
        pytest.param(25, "".join(f"{ordinal}:|" for ordinal in range(2, 1_026)), id="count-wildcard"),
        pytest.param(26, "0:|" * 1_024, id="count-empty"),
        pytest.param(27, "1024:|", id="count-last-only"),
        pytest.param(28, "64:|", id="count-from-last-only"),
        pytest.param(29, "".join(f"{ordinal}:|" * 2 for ordinal in range(1, 33)) * 16, id="from-sections-alternating"),
    ],
)
def test_any_number_benchmark_output(library: str, case: int, expected: str) -> None:
    operation: Final[Callable[[tuple[str, str]], str]] = pytest.importorskip(
        f"bench.{library}", exc_type=ImportError
    ).OPERATIONS["transform-number"][0]
    assert str(operation(cast("tuple[str, str]", INPUTS["transform-number"]()[case][1]))) == expected


def test_number_benchmark_current_pattern() -> None:
    expected: Final[str] = "".join(f"{ordinal}:|" * 2 for ordinal in range(1, 513))
    assert core.transform(cast("tuple[str, str]", INPUTS["transform-number"]()[21][1])) == expected


def test_codspeed_number_from_benchmark_output() -> None:
    _, operation, load = next(case for case in benchmarks() if case[0] == "transform-number-count-from")
    expected: Final[str] = "".join(f"{ordinal}:|" for ordinal in range(1, 65)) * 16
    assert cast("Callable[[tuple[str, str]], str]", operation)(cast("tuple[str, str]", load())) == expected


@pytest.mark.parametrize("library", [pytest.param("core", id="turbohtml"), pytest.param("competitors.lxml", id="lxml")])
def test_dense_number_benchmark_output(library: str) -> None:
    operation: Final[Callable[[tuple[str, str]], str]] = pytest.importorskip(
        f"bench.{library}", exc_type=ImportError
    ).OPERATIONS["transform-dense"][0]
    expected: Final[str] = (
        """<?xml version="1.0"?>\n<out>"""
        f"""{
            "".join(
                (
                    f"<row>Book number {index}"
                    f'''{
                        ''.join(f'{index + 1}<!--c{unit}--><title>Book number {index}</title>' for unit in range(8))
                    }</row>'''
                )
                for index in range(200)
            )
        }"""
        "</out>"
    )
    case: Final[tuple[str, str]] = cast("tuple[str, str]", INPUTS["transform-dense"]()[0][1])
    assert str(operation(case)).strip() == expected


@pytest.mark.parametrize("library", [pytest.param("core", id="turbohtml"), pytest.param("competitors.lxml", id="lxml")])
@pytest.mark.parametrize(
    ("name", "passes"),
    [pytest.param("transform-rules", 8, id="repeated"), pytest.param("transform-rules-single", 1, id="single")],
)
def test_rule_benchmark_output(library: str, name: str, passes: int) -> None:
    operation: Final[Callable[[tuple[str, str]], str]] = pytest.importorskip(
        f"bench.{library}", exc_type=ImportError
    ).OPERATIONS["transform-rules"][0]
    _, _, load = next(benchmark for benchmark in benchmarks() if benchmark[0] == name)
    expected: Final[str] = "".join(f"{ordinal}|" for ordinal in range(1, 1_025)) * passes
    assert str(operation(cast("tuple[str, str]", load()))) == expected


def _oracle_sheet(body: str, *, method: str = "xml") -> str:
    ns = 'xmlns:xsl="http://www.w3.org/1999/XSL/Transform"'
    return f'<xsl:stylesheet version="1.0" {ns}><xsl:output method="{method}"/>{body}</xsl:stylesheet>'


_ORACLE_CATALOG: Final[str] = (
    '<catalog><book id="b1" cat="fiction"><title>Dune</title><price>9.99</price></book>'
    '<book id="b2" cat="science"><title>Cosmos</title><price>12.50</price></book>'
    '<book id="b3" cat="fiction"><title>1984</title><price>8.00</price></book></catalog>'
)

_ORACLE_CASES: Final[tuple[pytest.ParameterSet, ...]] = (
    pytest.param(
        "<r><name>World</name></r>",
        _oracle_sheet('<xsl:template match="/">Hi <xsl:value-of select="//name"/></xsl:template>', method="text"),
        {},
        "text",
        id="value-of-text",
    ),
    pytest.param(
        _ORACLE_CATALOG,
        _oracle_sheet(
            '<xsl:template match="/"><ul>'
            '<xsl:apply-templates select="catalog/book">'
            '<xsl:sort select="title"/></xsl:apply-templates></ul></xsl:template>'
            '<xsl:template match="book"><li class="{@cat}"><xsl:value-of select="title"/></li></xsl:template>',
            method="html",
        ),
        {},
        "html",
        id="apply-templates-sort-html",
    ),
    pytest.param(
        _ORACLE_CATALOG,
        _oracle_sheet(
            '<xsl:template match="/"><out>'
            '<xsl:for-each select="catalog/book">'
            '<item n="{position()}" id="{@id}"/></xsl:for-each></out></xsl:template>'
        ),
        {},
        "xml",
        id="for-each-position",
    ),
    pytest.param(
        _ORACLE_CATALOG,
        _oracle_sheet(
            '<xsl:template match="/"><report>'
            '<xsl:for-each select="catalog/book">'
            '<xsl:sort select="price" data-type="number" order="descending"/>'
            '<row><xsl:value-of select="position()"/>:<xsl:value-of select="title"/></row>'
            "</xsl:for-each></report></xsl:template>"
        ),
        {},
        "xml",
        id="sort-number-descending",
    ),
    pytest.param(
        _ORACLE_CATALOG,
        _oracle_sheet(
            '<xsl:key name="bycat" match="book" use="@cat"/>'
            '<xsl:template match="/">'
            "<counts fiction=\"{count(key('bycat','fiction'))}\" science=\"{count(key('bycat','science'))}\"/>"
            "</xsl:template>"
        ),
        {},
        "xml",
        id="key",
    ),
    pytest.param(
        "<doc><n>5</n></doc>",
        _oracle_sheet(
            '<xsl:template match="/"><xsl:choose>'
            '<xsl:when test="doc/n &gt; 3">big</xsl:when><xsl:otherwise>small</xsl:otherwise>'
            "</xsl:choose></xsl:template>",
            method="text",
        ),
        {},
        "text",
        id="choose",
    ),
    pytest.param(
        "<r/>",
        _oracle_sheet(
            '<xsl:template match="/"><xsl:call-template name="stars">'
            '<xsl:with-param name="c" select="4"/></xsl:call-template></xsl:template>'
            '<xsl:template name="stars"><xsl:param name="c"/>'
            '<xsl:if test="$c &gt; 0">*<xsl:call-template name="stars">'
            '<xsl:with-param name="c" select="$c - 1"/></xsl:call-template></xsl:if></xsl:template>',
            method="text",
        ),
        {},
        "text",
        id="call-template-recursion",
    ),
    pytest.param(
        '<a x="1"><b>t</b><c/></a>',
        _oracle_sheet(
            '<xsl:template match="@*|node()"><xsl:copy>'
            '<xsl:apply-templates select="@*|node()"/></xsl:copy></xsl:template>'
        ),
        {},
        "xml",
        id="identity",
    ),
    pytest.param(
        "<doc><s/><s/><s/></doc>",
        _oracle_sheet(
            '<xsl:template match="/"><list>'
            '<xsl:for-each select="doc/s"><n><xsl:number format="i"/></n></xsl:for-each></list></xsl:template>'
        ),
        {},
        "xml",
        id="number-roman",
    ),
    pytest.param(
        "<doc><v>1234.5</v></doc>",
        _oracle_sheet(
            '<xsl:template match="/"><out>'
            "<xsl:value-of select=\"format-number(doc/v, '#,##0.00')\"/></out></xsl:template>"
        ),
        {},
        "xml",
        id="format-number",
    ),
    pytest.param(
        "<doc/>",
        _oracle_sheet(
            '<xsl:param name="who" select="\'anon\'"/>'
            '<xsl:template match="/"><greeting><xsl:value-of select="$who"/></greeting></xsl:template>'
        ),
        {"who": "'Alice'"},
        "xml",
        id="top-level-param",
    ),
    pytest.param(
        _ORACLE_CATALOG,
        _oracle_sheet(
            '<xsl:template match="/"><xsl:apply-templates select="catalog/book"/></xsl:template>'
            '<xsl:template match="book[@cat=\'fiction\']">F:<xsl:value-of select="title"/> </xsl:template>'
            '<xsl:template match="book">O:<xsl:value-of select="title"/> </xsl:template>',
            method="text",
        ),
        {},
        "text",
        id="conflict-resolution-predicate-priority",
    ),
)


_TEXT_ORACLE_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(*case.values[:3], id=case.id) for case in _ORACLE_CASES if case.values[3] == "text"
]
_MARKUP_ORACLE_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(*case.values[:3], id=case.id) for case in _ORACLE_CASES if case.values[3] != "text"
]


if TYPE_CHECKING:

    class _OracleParams(TypedDict, total=False, closed=True):
        who: str


@pytest.mark.parametrize(("source", "sheet", "params"), _TEXT_ORACLE_CASES)
@pytest.mark.oracle
def test_transform_text_matches_lxml(source: str, sheet: str, params: _OracleParams) -> None:
    mine = Transform(turbohtml.parse_xml(sheet))(turbohtml.parse_xml(source), **params)
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree")
    theirs = str(etree.XSLT(etree.fromstring(sheet.encode()))(etree.fromstring(source.encode()), **params))
    assert mine == theirs


@pytest.mark.parametrize(("source", "sheet", "params"), _MARKUP_ORACLE_CASES)
@pytest.mark.oracle
def test_transform_markup_matches_lxml(source: str, sheet: str, params: _OracleParams) -> None:
    mine = Transform(turbohtml.parse_xml(sheet))(turbohtml.parse_xml(source), **params)
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree")
    theirs = str(etree.XSLT(etree.fromstring(sheet.encode()))(etree.fromstring(source.encode()), **params))
    assert _canon(mine) == _canon(theirs)


@pytest.mark.parametrize("attribute", ["count", "from"])
@pytest.mark.oracle
def test_number_benchmark_lxml_current_pattern_unsupported(attribute: str) -> None:
    lxml: Final[ModuleType] = pytest.importorskip("bench.competitors.lxml", exc_type=ImportError)
    sheet, source = cast("tuple[str, str]", INPUTS["transform-number"]()[21][1])
    with pytest.raises(NotImplementedError, match=r"XSLT 1\.0 forbids current\(\) in patterns"):
        lxml.transform((sheet.replace('count="', f'{attribute}="'), source))


@pytest.mark.oracle
def test_number_benchmark_lxml_current_expression() -> None:
    lxml: Final[ModuleType] = pytest.importorskip("bench.competitors.lxml", exc_type=ImportError)
    sheet: Final[str] = (
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/"><xsl:for-each select="root/p">'
        '<xsl:number count="p"/><xsl:text>:</xsl:text><xsl:value-of select="current()/@id"/>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    assert str(lxml.transform((sheet, '<root><p id="7"/></root>'))) == "1:7"


@pytest.mark.parametrize(
    ("index", "count"),
    [
        pytest.param(0, 4096, id="builtin-many"),
        pytest.param(1, 1_400, id="builtin-small"),
        pytest.param(2, 4096, id="literal-many"),
        pytest.param(3, 1_400, id="literal-small"),
        pytest.param(4, 4096, id="explicit-many"),
        pytest.param(5, 1_400, id="explicit-small"),
    ],
)
def test_transform_text_benchmark(index: int, count: int) -> None:
    case: Final[tuple[str, str]] = cast("tuple[str, str]", INPUTS["transform-text"]()[index][1])
    assert Transform(parse_xml(case[0]))(parse_xml(case[1])) == "payload " * (8 * count)


def test_transform_empty_character_data_builtin() -> None:
    stylesheet: Final[turbohtml.Document] = _sheet(
        '<xsl:template match="/"><xsl:text>kept</xsl:text><xsl:apply-templates/></xsl:template>'
    )
    source: Final[turbohtml.Document] = parse_xml("<r/>")
    parent: Final[Element | None] = source.find("r")
    assert parent is not None
    parent.append(turbohtml.Text(""))
    assert Transform(stylesheet)(source) == "kept"


@pytest.mark.parametrize(
    ("location", "node"),
    [
        pytest.param("xsl:template", turbohtml.Text(""), id="literal"),
        pytest.param("xsl:template", turbohtml.CData(""), id="cdata"),
        pytest.param("xsl:text", turbohtml.Text(""), id="explicit"),
    ],
)
def test_transform_empty_character_data(location: str, node: turbohtml.Node) -> None:
    stylesheet: Final[turbohtml.Document] = _sheet(
        '<xsl:template match="/"><xsl:text>kept</xsl:text><xsl:apply-templates/></xsl:template>'
    )
    source: Final[turbohtml.Document] = parse_xml("<r/>")
    parent: Final[Element | None] = stylesheet.find(location)
    assert parent is not None
    parent.append(node)
    assert Transform(stylesheet)(source) == "kept"


def test_transform_builtin_text_tracks_source_mutation() -> None:
    convert: Final[Transform] = Transform(_sheet('<xsl:template match="/"><xsl:apply-templates/></xsl:template>'))
    source: Final[turbohtml.Document] = parse_xml("<r>before</r>")
    root: Final[Element | None] = source.find("r")
    assert root is not None
    before: Final[str] = convert(source)
    root.text = "after é😀"
    assert (before, convert(source)) == ("before", "after é😀")


def test_transform_result_fragment_text_survives_output_growth() -> None:
    body: Final[str] = (
        '<xsl:template match="/"><xsl:variable name="fragment"><xsl:apply-templates/></xsl:variable>'
        '<xsl:copy-of select="$fragment"/><xsl:copy-of select="$fragment"/></xsl:template>'
    )
    payload: Final[str] = "é😀payload " * 64
    source: Final[str] = f"<r>{(f'<p>{payload}</p>') * 128}</r>"
    assert _run(source, body) == payload * 256


@pytest.mark.parametrize(
    ("children", "expected"),
    [
        pytest.param('<a:n xmlns:a="urn:x"/><b:n xmlns:b="urn:x"/>', "1,2,", id="alias"),
        pytest.param('<a:n xmlns:a="urn:x"/><a:n xmlns:a="urn:y"/>', "1,1,", id="rebound"),
        pytest.param('<n xmlns="urn:x"/><a:n xmlns:a="urn:x"/>', "1,2,", id="default-alias"),
        pytest.param('<n xmlns="urn:x"/><n/>', "1,1,", id="default-distinct"),
        pytest.param('<n/><n xmlns=""/>', "1,2,", id="empty-default"),
        pytest.param(
            '<n title="urn:y" xmlnswrong="urn:z" xmlns="urn:x"/><a:n xmlns:a="urn:x"/>',
            "1,2,",
            id="ordinary-attributes",
        ),
        pytest.param('<a:n xmlns:a="urn:x"/><a:m xmlns:a="urn:x"/>', "1,1,", id="local-name"),
        pytest.param('<a:n xmlns:a="urn:x"/><a:nn xmlns:a="urn:x"/>', "1,1,", id="local-length"),
        pytest.param("<xml:n/><n/>", "1,1,", id="reserved-distinct"),
        pytest.param('<abc:n xmlns:abc="urn:x"/><def:n xmlns:def="urn:x"/>', "1,2,", id="three-char-prefix"),
        pytest.param('<a:n xmlns:a="urn:x"/><b:n xmlns:b="urn:xx"/>', "1,1,", id="uri-length"),
        pytest.param("<?a first?><?b second?><?a third?>", "1,1,2,", id="pi-target"),
        pytest.param("<?a first?><?a second?><?a?>", "1,2,3,", id="pi-data"),
        pytest.param("<xml:n/><xml:n/>", "1,2,", id="reserved-prefix"),
        pytest.param('<a:日 xmlns:a="urn:日"/><b:日 xmlns:b="urn:日"/>', "1,2,", id="unicode-name-uri"),
        pytest.param('<a:𐀀 xmlns:a="urn:甲"/><b:𐀀 xmlns:b="urn:乙"/>', "1,1,", id="unicode-uri-distinct"),
        pytest.param('<é:n xmlns:é="urn:x"/><β:n xmlns:β="urn:x"/>', "1,2,", id="latin-prefix"),
        pytest.param('<日:n xmlns:日="urn:x"/><𐀀:n xmlns:𐀀="urn:x"/>', "1,2,", id="wide-prefix"),
        pytest.param('<a:n xmlns:ab="urn:y" xmlns:a="urn:x"/><b:n xmlns:b="urn:x"/>', "1,2,", id="prefix-length"),
        pytest.param('<aa:n xmlns:a="urn:y" xmlns:aa="urn:x"/><b:n xmlns:b="urn:x"/>', "1,2,", id="long-prefix"),
    ],
)
@pytest.mark.parametrize("level", ["single", "multiple", "any"])
@pytest.mark.parametrize("boundary", [pytest.param("", id="no-from"), pytest.param(' from="root"', id="from")])
def test_transform_number_expanded_names(children: str, expected: str, level: str, boundary: str) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="root/node()">'
        f'<xsl:number level="{level}"{boundary}/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(parse_xml(f"<root>{children}</root>")) == expected


@pytest.mark.parametrize("level", ["single", "any"])
@pytest.mark.parametrize("boundary", [pytest.param("", id="no-from"), pytest.param(' from="root"', id="from")])
def test_transform_number_namespace_cache_revisits(level: str, boundary: str) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="root/*"><xsl:sort select="@rank" data-type="number"/>'
        f'<xsl:number level="{level}"{boundary}/><xsl:text>:</xsl:text>'
        f'<xsl:number level="{level}"{boundary}/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    source: Final[turbohtml.Document] = parse_xml(
        '<root xmlns:a="urn:x" xmlns:b="urn:x" xmlns:c="urn:y">'
        '<a:n rank="5"/><b:n rank="2"/><c:n rank="3"/><b:n rank="1"/><a:n rank="4"/></root>'
    )
    assert Transform(sheet)(source) == "3:3,2:2,1:1,4:4,1:1,"


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        pytest.param("single", "2,", id="single"),
        pytest.param("multiple", "1.2,", id="multiple"),
        pytest.param("any", "3,", id="any"),
    ],
)
def test_transform_number_inherited_namespace(level: str, expected: str) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="root/*/*[2]">'
        f'<xsl:number level="{level}"/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    source: Final[turbohtml.Document] = parse_xml(
        '<root xmlns:a="urn:x"><a:n xmlns:b="urn:x"><a:n/><b:n/></a:n></root>'
    )
    assert Transform(sheet)(source) == expected


@pytest.mark.parametrize(
    ("declaration", "element"),
    [pytest.param("xmlns:b", "b:n", id="prefix"), pytest.param("xmlns", "n", id="default")],
)
def test_transform_number_mutated_xml_namespace(declaration: str, element: str) -> None:
    source: Final[turbohtml.Document] = parse_xml(f'<root {declaration}="urn:x"><xml:n/><{element}/></root>')
    assert source.root is not None
    source.root.attrs[declaration] = "http://www.w3.org/XML/1998/namespace"
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="/*/*"><xsl:number/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(source) == "1,2,"


def test_transform_number_html_foreign_namespace() -> None:
    source: Final[Element] = parse_fragment("<title>html</title><svg><title>svg</title><title>svg</title></svg>")
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="//title"><xsl:number level="any"/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(source) == "1,1,2,"


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        pytest.param("single", "1," * 128, id="single"),
        pytest.param("any", "".join(f"{index}," for index in range(1, 129)), id="any"),
    ],
)
@pytest.mark.parametrize(
    ("prefix", "declaration"),
    [pytest.param("", "xmlns", id="default"), pytest.param("alias:", "xmlns:alias", id="prefixed")],
)
def test_transform_number_deep_namespace_scopes(level: str, prefix: str, declaration: str, expected: str) -> None:
    source: Final[turbohtml.Document] = parse_xml(
        f"""<{prefix}n {declaration}="urn:x">{
            "".join(f'<{prefix}n xmlns:other{index}="urn:{index}">' for index in range(127))
        }{f"</{prefix}n>" * 128}"""
    )
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        f'<xsl:for-each select="//*"><xsl:number level="{level}"/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(source) == expected


@pytest.mark.parametrize(
    ("order", "expected"),
    [pytest.param("ascending", "1,1,1,2,1,3,", id="forward"), pytest.param("descending", "3,1,2,1,1,1,", id="reverse")],
)
def test_transform_number_namespace_scope_restoration(order: str, expected: str) -> None:
    source: Final[turbohtml.Document] = parse_xml(
        '<root xmlns:a="urn:x"><a:n rank="1"/>'
        '<section xmlns:a="urn:y"><a:n rank="2"/><section xmlns:a="urn:w"><n rank="3"/></section></section>'
        '<a:n rank="4"/><section xmlns:a="urn:z"><a:n rank="5"/></section><a:n rank="6"/></root>'
    )
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="//*[@rank]">'
        f'<xsl:sort select="@rank" data-type="number" order="{order}"/>'
        '<xsl:number level="any"/><xsl:text>,</xsl:text></xsl:for-each></xsl:template></xsl:stylesheet>'
    )
    assert Transform(sheet)(source) == expected


def test_transform_number_growing_unicode_prefixes() -> None:
    source: Final[turbohtml.Document] = parse_xml(
        f"""<root>{
            "".join(f'<{prefix}:n xmlns:{prefix}="urn:x"/>' for prefix in ("日", "日" * 32, "日" * 64))
        }</root>"""
    )
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="root/*"><xsl:number/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(source) == "1,2,3,"


def test_transform_number_namespace_changes_between_calls() -> None:
    source: Final[turbohtml.Document] = parse_xml('<root xmlns:a="urn:x" xmlns:b="urn:y"><a:n/><b:n/></root>')
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="root/*"><xsl:number level="any"/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    transform: Final[Transform] = Transform(sheet)
    before: Final[str] = transform(source)
    assert source.root is not None
    source.root.attrs["xmlns:b"] = "urn:x"
    assert (before, transform(source)) == ("1,1,", "1,2,")


@pytest.mark.parametrize(
    ("container", "tag"),
    [pytest.param("svg", "title", id="svg"), pytest.param("math", "mi", id="mathml")],
)
@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param({}, id="absent"),
        pytest.param({"xmlns": ""}, id="empty"),
        pytest.param({"xmlns": "urn:other"}, id="conflicting"),
    ],
)
def test_transform_number_adopted_foreign_namespaces(container: str, tag: str, attributes: dict[str, str]) -> None:
    source: Final[turbohtml.Document] = parse_xml(f"<root><{tag}/></root>")
    root: Final[Element | None] = source.root
    assert root is not None
    foreign: Final[Element | None] = parse_fragment(f"<{container}><{tag}>value</{tag}></{container}>").select_one(tag)
    assert foreign is not None
    foreign.attrs.update(attributes)
    root.append(foreign)
    assert Transform(_number_any_sheet())(source) == "1,1,"


def _number_any_sheet() -> turbohtml.Document:
    return parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="root/*"><xsl:number level="any"/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )


@pytest.mark.parametrize(
    ("container", "tag", "uri"),
    [
        pytest.param("svg", "title", "http://www.w3.org/2000/svg", id="svg"),
        pytest.param("math", "mi", "http://www.w3.org/1998/Math/MathML", id="mathml"),
    ],
)
@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param({}, id="absent"),
        pytest.param({"xmlns": ""}, id="empty"),
        pytest.param({"xmlns": "urn:other"}, id="conflicting"),
    ],
)
def test_transform_number_adopted_foreign_namespaces_with_parsed_equivalent(
    container: str, tag: str, uri: str, attributes: dict[str, str]
) -> None:
    source: Final[turbohtml.Document] = parse_xml(f"<root><{tag}/></root>")
    root: Final[Element | None] = source.root
    assert root is not None
    foreign: Final[Element | None] = parse_fragment(f"<{container}><{tag}>value</{tag}></{container}>").select_one(tag)
    assert foreign is not None
    foreign.attrs.update(attributes)
    root.append(foreign)
    parsed: Final[Element | None] = parse_xml(f'<{tag} xmlns="{uri}"/>').root
    assert parsed is not None
    root.append(parsed)
    assert Transform(_number_any_sheet())(source) == "1,1,2,"


def test_transform_number_shared_namespace_index() -> None:
    transform: Final[Transform] = Transform(
        parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            '<xsl:output method="text"/><xsl:template match="/">'
            '<xsl:for-each select="root/*"><xsl:number level="any"/><xsl:text>,</xsl:text>'
            "</xsl:for-each></xsl:template></xsl:stylesheet>"
        )
    )
    barrier: Final[Barrier] = Barrier(4)

    def run(uri: str) -> str:
        source: Final[turbohtml.Document] = parse_xml(f'<root xmlns:a="urn:x" xmlns:b="{uri}"><a:n/><b:n/></root>')
        barrier.wait()
        return transform(source)

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert list(executor.map(run, ["urn:x", "urn:y", "urn:x", "urn:y"])) == ["1,2,", "1,1,", "1,2,", "1,1,"]


@pytest.mark.parametrize("level", ["single", "multiple", "any"])
@pytest.mark.parametrize(
    ("children", "expected"),
    [
        pytest.param('<a:n xmlns:a="urn:x"/><n/>', "1", id="prefixed"),
        pytest.param("<xml:n/><n/>", "1", id="reserved"),
        pytest.param("<long/><n/>", "1", id="different-length"),
        pytest.param('<n title="x" longattribute="y"/><n/>', "2", id="ordinary-attributes"),
    ],
)
def test_transform_number_unprefixed_selection(level: str, children: str, expected: str) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="root/n[last()]">'
        f'<xsl:number level="{level}" from="root"/>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(parse_xml(f"<root>{children}</root>")) == expected


_RENAMED_PREFIX_SHEET: Final[str] = (
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    '<xsl:output method="text"/><xsl:template match="/">'
    '<xsl:for-each select="root/*[last()]"><xsl:number from="root"/>'
    "</xsl:for-each></xsl:template></xsl:stylesheet>"
)


@pytest.mark.parametrize(
    ("source", "body", "expected"),
    [
        pytest.param(
            "<doc><xml:note/><sec><para/></sec></doc>",
            '<xsl:template match="/"><xsl:for-each select="//para">'
            '<xsl:number/>,<xsl:number count="/doc/xml:note"/>,<xsl:number/>'
            "</xsl:for-each></xsl:template>",
            "1,,1",
            id="count",
        ),
        pytest.param(
            "<doc><xml:note/><sec><para/><para/></sec></doc>",
            '<xsl:template match="/"><xsl:for-each select="//para[2]">'
            '<xsl:number level="multiple"/>,<xsl:number count="/doc/xml:note"/>,<xsl:number level="multiple"/>'
            "</xsl:for-each></xsl:template>",
            "2,,2",
            id="multiple",
        ),
        pytest.param(
            "<doc><p/><xml:note/><sec><p/><p/><p/></sec></doc>",
            '<xsl:template match="/">'
            '<xsl:for-each select="/doc/p"><xsl:number level="any"/></xsl:for-each>'
            '<xsl:for-each select="/doc/sec/p[3]">'
            '<xsl:number/><xsl:number level="any" count="/doc/xml:note"/><xsl:number level="any"/>'
            "</xsl:for-each>"
            '<xsl:for-each select="/doc/sec/p[1]"><xsl:number level="any"/></xsl:for-each>'
            "</xsl:template>",
            "13142",
            id="any",
        ),
        pytest.param(
            "<doc><xml:note/><sec><para/></sec></doc>",
            '<xsl:template match="/"><xsl:for-each select="//para">'
            '<xsl:number/>,<xsl:number from="/doc/xml:note"/>'
            "</xsl:for-each></xsl:template>",
            "1,1",
            id="from",
        ),
        pytest.param(
            "<doc><xml:note/><sec><para/></sec></doc>",
            '<xsl:key name="k" match="/doc/xml:note" use="string(.)"/>'
            '<xsl:template match="/"><xsl:for-each select="//para">'
            "<xsl:number/>,<xsl:value-of select=\"count(key('k', ''))\"/>,<xsl:number/>"
            "</xsl:for-each></xsl:template>",
            "1,1,1",
            id="key",
        ),
        pytest.param(
            "<doc><xml:note/><sec><para/><para/></sec></doc>",
            '<xsl:template match="/"><xsl:for-each select="//para[2]">'
            '<xsl:number/>,<xsl:for-each select="../para[1]"><xsl:number count="/doc/xml:note"/></xsl:for-each>,'
            "<xsl:number/></xsl:for-each></xsl:template>",
            "2,,2",
            id="other-node",
        ),
    ],
)
def test_transform_number_after_pattern_starts_name_index(source: str, body: str, expected: str) -> None:
    assert _run(source, body) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("a:title", "2", id="unbound"),
        pytest.param("abc:title", "2", id="three-char-prefix"),
        pytest.param("a:other", "1", id="distinct-local"),
        pytest.param("xml:title", "1", id="reserved"),
    ],
)
def test_transform_number_renamed_prefix(name: str, expected: str) -> None:
    source: Final[turbohtml.Document] = parse_xml("<root/>")
    root: Final[Element | None] = source.root
    assert root is not None
    renamed: Final[Element | None] = parse_xml("<title/>").root
    assert renamed is not None
    renamed.tag = name
    root.append(renamed)
    unchanged: Final[Element | None] = parse_xml("<title/>").root
    assert unchanged is not None
    root.append(unchanged)
    assert Transform(parse_xml(_RENAMED_PREFIX_SHEET))(source) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [pytest.param("a:title", "1", id="foreign-unbound"), pytest.param("xml:title", "1", id="foreign-reserved")],
)
def test_transform_number_renamed_prefix_foreign(name: str, expected: str) -> None:
    # an element an HTML parse made binds no prefix: the renamed one's local name keeps the colon, so it is no title
    source: Final[turbohtml.Document] = parse_xml("<root/>")
    root: Final[Element | None] = source.root
    assert root is not None
    renamed: Final[Element | None] = parse_fragment("<svg><title/></svg>").select_one("title")
    assert renamed is not None
    renamed.tag = name
    root.append(renamed)
    unchanged: Final[Element | None] = parse_fragment("<svg><title/></svg>").select_one("title")
    assert unchanged is not None
    root.append(unchanged)
    assert Transform(parse_xml(_RENAMED_PREFIX_SHEET))(source) == expected


@pytest.mark.parametrize(
    ("attributes", "source", "expected"),
    [
        pytest.param(
            'count="n" from="root" level="any" format="01"',
            "<root><n/><n/></root>",
            "00,01,02,",
            id="patterns",
        ),
        pytest.param('value="1234" grouping-separator="-" grouping-size="3"', "<root/>", "1-234,", id="grouping"),
    ],
)
def test_transform_number_keeps_stylesheet_attributes(attributes: str, source: str, expected: str) -> None:
    stylesheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        f'<xsl:for-each select="//*"><xsl:number {attributes}/>,</xsl:for-each>'
        "</xsl:template></xsl:stylesheet>"
    )
    transform: Final[Transform] = Transform(stylesheet)
    instruction: Final[Element | None] = stylesheet.find("xsl:number")
    assert instruction is not None
    instruction.attrs.clear()
    assert transform(parse_xml(source)) == expected


@pytest.mark.parametrize("container", ["svg", "math"])
@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        pytest.param({"COUNT": "n", "FROM": "root", "LEVEL": "any", "FORMAT": "01"}, "0102", id="patterns"),
        pytest.param({"VALUE": "1234", "GROUPING-SEPARATOR": "-", "GROUPING-SIZE": "3"}, "1-2341-234", id="value"),
    ],
)
def test_transform_number_adopted_instruction(container: str, attributes: dict[str, str], expected: str) -> None:
    stylesheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="root/n"/></xsl:template></xsl:stylesheet>'
    )
    target: Final[Element | None] = stylesheet.find("xsl:for-each")
    instruction: Final[Element | None] = parse_fragment(f"<{container}><title/></{container}>").select_one("title")
    assert target is not None
    assert instruction is not None
    target.append(instruction)
    instruction.tag = "xsl:number"
    instruction.attrs.update(attributes)
    assert Transform(stylesheet)(parse_xml("<root><n/><n/></root>")) == expected


@pytest.mark.parametrize(
    ("declarations", "body", "expected"),
    [
        pytest.param(
            "",
            '<xsl:template match="/"><xsl:for-each select="//*">'
            '<xsl:number level="any" count="n"/><xsl:text>|</xsl:text></xsl:for-each></xsl:template>',
            "0|1|1|2|",
            id="number-unprefixed",
        ),
        pytest.param(
            'xmlns:a="urn:x"',
            '<xsl:template match="/"><xsl:for-each select="//*">'
            '<xsl:number level="any" count="a:n"/><xsl:text>|</xsl:text></xsl:for-each></xsl:template>',
            "0|0|1|1|",
            id="number-prefixed",
        ),
        pytest.param(
            "",
            '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
            '<xsl:template match="n">n</xsl:template><xsl:template match="*">x</xsl:template>',
            "xnxn",
            id="template-unprefixed",
        ),
        pytest.param(
            'xmlns:a="urn:x"',
            '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
            '<xsl:template match="a:n">a</xsl:template><xsl:template match="*">x</xsl:template>',
            "xxax",
            id="template-prefixed",
        ),
        pytest.param(
            "",
            '<xsl:key name="k" match="n" use="@id"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', '2'))\"/></xsl:template>",
            "0",
            id="key-unprefixed",
        ),
        pytest.param(
            'xmlns:a="urn:x"',
            '<xsl:key name="k" match="a:n" use="@id"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', '2'))\"/></xsl:template>",
            "1",
            id="key-prefixed",
        ),
        pytest.param(
            'xmlns:a="urn:x"',
            '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
            '<xsl:template match="n[@a:id]">a</xsl:template><xsl:template match="*">x</xsl:template>',
            "xaxx",
            id="attribute-prefixed",
        ),
    ],
)
def test_transform_pattern_expanded_names(declarations: str, body: str, expected: str) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" '
        f'{declarations}><xsl:output method="text"/>{body}</xsl:stylesheet>'
    )
    source: Final[turbohtml.Document] = parse_xml(
        '<root><n id="1" xmlns:a="urn:x" a:id="x"/><n id="2" xmlns="urn:x"/><n id="3"/></root>'
    )
    assert Transform(sheet)(source) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
            '<xsl:template xmlns:p="urn:y" match="p:n">Y</xsl:template>'
            '<xsl:template match="p:n">X</xsl:template><xsl:template match="*">.</xsl:template>',
            ".XYXY",
            id="template",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//*">'
            '<xsl:number count="p:n" level="any" xmlns:p="urn:y"/>|'
            "</xsl:for-each></xsl:template>",
            "0|0|1|1|2|",
            id="number",
        ),
        pytest.param(
            '<xsl:key xmlns:p="urn:y" name="k" match="p:n" use="name()"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'b:n'))\"/></xsl:template>",
            "1",
            id="key",
        ),
    ],
)
def test_transform_pattern_namespace_rebinding(body: str, expected: str) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" '
        f'xmlns:p="urn:x"><xsl:output method="text"/>{body}</xsl:stylesheet>'
    )
    source: Final[turbohtml.Document] = parse_xml(
        '<root xmlns:a="urn:x" xmlns:b="urn:y"><a:n/><b:n/><c:n xmlns:c="urn:x"/><n xmlns="urn:y"/></root>'
    )
    assert Transform(sheet)(source) == expected


def test_transform_number_pattern_namespace_scopes() -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="root/*">'
        '<xsl:number level="any" count="p:n" xmlns:p="urn:x"/>:'
        '<xsl:number level="any" count="p:n" xmlns:p="urn:y"/>, '
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    source: Final[turbohtml.Document] = parse_xml('<root xmlns:a="urn:x" xmlns:b="urn:y"><a:n/><b:n/></root>')
    assert Transform(sheet)(source) == "1:0, 1:1, "


def test_transform_pattern_attribute_namespaces() -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:p="urn:x">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:apply-templates select="root/n/@*"/></xsl:template>'
        '<xsl:template match="@id">I</xsl:template>'
        '<xsl:template match="@p:id">P</xsl:template>'
        '<xsl:template match="@xml:lang">L</xsl:template>'
        '<xsl:template match="@*">.</xsl:template></xsl:stylesheet>'
    )
    source: Final[turbohtml.Document] = parse_xml(
        '<root xmlns:p="urn:x" xmlns:q="urn:y"><n id="0" p:id="1" q:id="2" xml:lang="en"/></root>'
    )
    assert Transform(sheet)(source) == "IP.L"


@pytest.mark.parametrize(
    ("container", "tag", "uri"),
    [
        pytest.param("svg", "title", "http://www.w3.org/2000/svg", id="svg"),
        pytest.param("math", "mi", "http://www.w3.org/1998/Math/MathML", id="mathml"),
    ],
)
def test_transform_pattern_adopted_foreign_namespace(container: str, tag: str, uri: str) -> None:
    source: Final[turbohtml.Document] = parse_xml("<root/>")
    root: Final[Element | None] = source.root
    foreign: Final[Element | None] = parse_fragment(f"<{container}><{tag}/></{container}>").select_one(tag)
    assert root is not None
    assert foreign is not None
    root.append(foreign)
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" '
        f'xmlns:p="{uri}"><xsl:output method="text"/>'
        '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
        f'<xsl:template match="p:{tag}">match</xsl:template>'
        '<xsl:template match="*">other</xsl:template></xsl:stylesheet>'
    )
    assert Transform(sheet)(source) == "othermatch"


@pytest.mark.parametrize(
    ("source_text", "pattern", "child_attrs", "root_attrs", "expected"),
    [
        pytest.param(
            '<root xmlns:abc="urn:x"><n abc:id="1"/></root>', "n[@p:id]", {}, {}, "othermatch", id="three-letter"
        ),
        pytest.param("<root><xml:n/><n/></root>", "xml:n", {}, {}, "othermatchother", id="implicit-xml"),
        pytest.param("<root><n/></root>", "n[@p:id]", {"abc:id": "1"}, {}, "otherother", id="unbound-source"),
        pytest.param(
            '<root xmlns:abc="urn:x"><n abc:é="1"/></root>', "n[@p:é]", {}, {}, "othermatch", id="unicode-attribute"
        ),
        pytest.param(
            '<root xmlns:abc="urn:x"><n abc:é="1"/></root>', "n[@p:ê]", {}, {}, "otherother", id="unicode-mismatch"
        ),
        pytest.param(
            '<root xmlns:abc="urn:x"><n abc:a="1"/></root>', "n[@p:ab]", {}, {}, "otherother", id="short-attribute"
        ),
        pytest.param('<root xmlns:abc="urn:x"><n abc:a="1"/></root>', "n[@p:é]", {}, {}, "otherother", id="short-utf8"),
        pytest.param(
            '<root xmlns:abc="urn:x"><n abc:id="1"/></root>',
            "n[@id]",
            {},
            {"xmlns:abc": ""},
            "othermatch",
            id="empty-uri",
        ),
    ],
)
def test_transform_pattern_source_prefix_cases(
    source_text: str,
    pattern: str,
    child_attrs: dict[str, str],
    root_attrs: dict[str, str],
    expected: str,
) -> None:
    source: Final[turbohtml.Document] = parse_xml(source_text)
    root: Final[Element | None] = source.root
    assert root is not None
    child: Final[Node] = root.children[0]
    assert isinstance(child, Element)
    child.attrs.update(child_attrs)
    root.attrs.update(root_attrs)
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:p="urn:x">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:apply-templates select="//*"/></xsl:template>'
        f'<xsl:template match="{pattern}">match</xsl:template>'
        '<xsl:template match="*">other</xsl:template></xsl:stylesheet>'
    )
    assert Transform(sheet)(source) == expected


@pytest.mark.parametrize("parser", [pytest.param(parse_xml, id="xml"), pytest.param(parse_fragment, id="html")])
def test_transform_id_resolves_a_reference_per_node(parser: Callable[[str], turbohtml.Node]) -> None:
    body: Final[str] = (
        '<xsl:template match="xref">[<xsl:value-of select="id(@to)"/>:<xsl:value-of select="count(id(@to))"/>]'
        '</xsl:template><xsl:template match="sec"/>'
    )
    run: Final[Transform] = Transform(_sheet(body))
    # past the 256 nodes up to which every id() walks the tree, so the second id() of the run reads an index
    rows: Final[str] = (
        f'<xref to="b"></xref><xref to="a"></xref><xref to="c"></xref><xref to="b a"></xref>{"<pad></pad>" * 256}'
    )
    assert run(parser(f'<book><sec id="a">A</sec><sec id="b">B</sec>{rows}</book>')) == "[B:1][A:1][:0][A:2]"
    assert run(parser(f'<book><sec id="c">C</sec><sec id="b">D</sec><sec id="c">E</sec>{rows}</book>')) == (
        "[D:1][:0][C:1][D:1]"
    )


def test_transform_id_per_node_grows_linearly(work_steps: WorkSteps) -> None:
    run: Final[Transform] = Transform(
        _sheet('<xsl:template match="xref"><xsl:value-of select="id(@to)"/></xsl:template>')
    )

    def book(size: int) -> str:
        rows = "".join(f'<sec id="s{index}">x</sec><p><xref to="s{index}"/></p>' for index in range(size))
        return f"<book>{rows}</book>"

    work_steps.assert_linear(lambda size: partial(run, parse_xml(book(size))), (500, 2000))


def test_transform_id_pattern_reads_an_index() -> None:
    body: Final[str] = (
        '<xsl:template match="/"><xsl:apply-templates select="r/s"/></xsl:template>'
        "<xsl:template match=\"id('c b')[id('a')]\">[<xsl:value-of select=\"@n\"/>]</xsl:template>"
        '<xsl:template match="s">-</xsl:template>'
    )
    # past the 256 nodes up to which every id() walks the tree, so the pattern's second id() reads an index
    padding: Final[str] = "<pad/>" * 256
    source: Final[str] = (
        f'<r><s id="a" n="1"/><s id="b" n="2"/><s id="d" n="3"/><s id="c" n="4"/><s id="b" n="5"/>{padding}</r>'
    )
    assert _run(source, body) == "-[2]-[4]-"


@pytest.mark.parametrize("prefix", [pytest.param("abc", id="short"), pytest.param("p" * 70, id="long")])
def test_transform_pattern_attribute_prefix_rebound_beyond_climb_limit(prefix: str) -> None:
    above: Final[str] = f'<n {prefix}:id="1">' * 150
    below: Final[str] = f'<n {prefix}:id="1">' * 150
    source: Final[turbohtml.Document] = parse_xml(
        f'<root xmlns:{prefix}="urn:x">{above}<w xmlns:{prefix}="urn:y">{below}{"</n>" * 150}</w>{"</n>" * 150}</root>'
    )
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:p="urn:x">'
        '<xsl:output method="text"/><xsl:template match="/"><xsl:apply-templates select="//n/@*"/></xsl:template>'
        '<xsl:template match="@p:id">m</xsl:template><xsl:template match="@*">.</xsl:template></xsl:stylesheet>'
    )
    assert Transform(sheet)(source) == "m" * 150 + "." * 150


def test_transform_pattern_attribute_prefix_undeclared_beyond_climb_limit() -> None:
    source: Final[turbohtml.Document] = parse_xml(f"<root>{'<n>' * 300}{'</n>' * 300}</root>")
    element = source.root
    for _ in range(300):
        assert isinstance(element, Element)
        element = element.children[0]
        assert isinstance(element, Element)
        element.attrs["abc:id"] = "1"
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:p="urn:x">'
        '<xsl:output method="text"/><xsl:template match="/"><xsl:apply-templates select="//n/@*"/></xsl:template>'
        '<xsl:template match="@p:id">m</xsl:template><xsl:template match="@*">.</xsl:template></xsl:stylesheet>'
    )
    assert Transform(sheet)(source) == "." * 300


def test_transform_pattern_valueless_source_declaration_matches_nothing() -> None:
    source: Final[turbohtml.Document] = parse_xml('<root xmlns:abc="urn:x"><n abc:id="1"/></root>')
    root: Final[Element | None] = source.root
    assert root is not None
    root.attrs["xmlns:abc"] = None
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:p="urn:x">'
        '<xsl:output method="text"/><xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
        '<xsl:template match="n[@p:id]">match</xsl:template>'
        '<xsl:template match="*">other</xsl:template></xsl:stylesheet>'
    )
    assert Transform(sheet)(source) == "otherother"


@pytest.mark.parametrize("depth", [pytest.param(1, id="shallow"), pytest.param(200, id="deep")])
def test_transform_pattern_stylesheet_prefix_undefined(depth: int) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="x" xmlns:q="urn:x"/>'
        f'<xsl:template match="/">{"<s>" * depth}<xsl:number count="q:n"/>{"</s>" * depth}</xsl:template>'
        "</xsl:stylesheet>"
    )
    with pytest.raises(ValueError, match="xsl:number pattern error"):
        Transform(sheet)(parse_xml("<n/>"))


def test_transform_pattern_stylesheet_prefix_valueless() -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:q="urn:x">'
        '<xsl:output method="text"/><xsl:template match="/"><xsl:number count="q:n"/></xsl:template>'
        "</xsl:stylesheet>"
    )
    root: Final[Element | None] = sheet.root
    assert root is not None
    root.attrs["xmlns:q"] = None
    with pytest.raises(ValueError, match="xsl:number pattern error"):
        Transform(sheet)(parse_xml("<n/>"))


def test_transform_pattern_attribute_prefix_stays_linear(work_steps: WorkSteps) -> None:
    def build(depth: int) -> Callable[[], object]:
        opened: Final[str] = '<n abc:id="1">' * depth
        source: Final[turbohtml.Document] = parse_xml(f'<root xmlns:abc="urn:x">{opened}{"</n>" * depth}</root>')
        sheet: Final[turbohtml.Document] = parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:p="urn:x">'
            '<xsl:output method="text"/><xsl:template match="/"><xsl:apply-templates select="//@*"/></xsl:template>'
            '<xsl:template match="@p:id">m</xsl:template><xsl:template match="@*">.</xsl:template></xsl:stylesheet>'
        )
        return partial(Transform(sheet), source)

    work_steps.assert_linear(build, (500, 2_000))


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        pytest.param("", "1", id="declared-above"),
        pytest.param(' xmlns:q="urn:y"', "0", id="rebound-above"),
    ],
)
def test_transform_pattern_stylesheet_prefix_beyond_climb_limit(declaration: str, expected: str) -> None:
    source: Final[turbohtml.Document] = parse_xml('<a:n xmlns:a="urn:x"/>')
    body: Final[str] = (
        f'<xsl:for-each select="//*">{"<s>" * 100}<t{declaration}>{"<s>" * 100}'
        '<xsl:number level="any" count="q:n"/>'
        f"{'</s>' * 100}</t>{'</s>' * 100}</xsl:for-each>"
    )
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:q="urn:x">'
        f'<xsl:output method="text"/><xsl:template match="/">{body}</xsl:template></xsl:stylesheet>'
    )
    assert Transform(sheet)(source) == expected


def test_transform_pattern_stylesheet_prefix_stays_linear(work_steps: WorkSteps) -> None:
    def build(depth: int) -> Callable[[], object]:
        source: Final[turbohtml.Document] = parse_xml('<a:n xmlns:a="urn:x"/>')
        numbers: Final[str] = '<s><xsl:number level="any" count="q:n"/>' * depth
        sheet: Final[turbohtml.Document] = parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:q="urn:x">'
            '<xsl:output method="text"/><xsl:template match="/"><xsl:for-each select="//*">'
            f"{numbers}{'</s>' * depth}</xsl:for-each></xsl:template></xsl:stylesheet>"
        )
        return partial(Transform(sheet), source)

    work_steps.assert_linear(build, (200, 380), exponent=1.5)


def test_transform_pattern_html_key() -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:key name="k" match="n" use="@id"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', '2'))\"/>"
        "</xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(parse_fragment('<n id="1"/><n id="2"/>')) == "1"


def test_transform_pattern_html_number() -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:for-each select="//n"><xsl:number level="any" count="n"/><xsl:text>,</xsl:text>'
        "</xsl:for-each></xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(parse_fragment("<div><n/><n/></div>")) == "1,2,"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:apply-templates select="//*"/></xsl:template>'
            '<xsl:template match="title">match</xsl:template>'
            '<xsl:template match="*">other</xsl:template>',
            "othermatchother",
            id="template",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//*">'
            '<xsl:number level="any" count="title"/>|</xsl:for-each></xsl:template>',
            "0|1|1|",
            id="number",
        ),
        pytest.param(
            '<xsl:key name="k" match="title" use="@id"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', '2'))\"/></xsl:template>",
            "0",
            id="key",
        ),
        pytest.param(
            '<xsl:key name="k" match="title" use="@id"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', '1'))\"/></xsl:template>",
            "1",
            id="key-native",
        ),
    ],
)
def test_transform_pattern_adopted_foreign_unprefixed(body: str, expected: str) -> None:
    source: Final[turbohtml.Document] = parse_xml('<root><title id="1"/></root>')
    root: Final[Element | None] = source.root
    foreign: Final[Element | None] = parse_fragment('<svg><title id="2"/></svg>').select_one("title")
    assert root is not None
    assert foreign is not None
    root.append(foreign)
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:output method="text"/>{body}</xsl:stylesheet>'
    )
    assert Transform(sheet)(source) == expected


@pytest.mark.parametrize(
    ("name", "adopted_tag", "expected"),
    [
        pytest.param("p", "p", "2", id="same-name"),
        pytest.param("p", "div", "1", id="other-name"),
        pytest.param("P", "p", "0", id="case-sensitive"),
    ],
)
def test_transform_pattern_key_adopted_html_name(name: str, adopted_tag: str, expected: str) -> None:
    source: Final[turbohtml.Document] = parse_xml('<root><p key="same"/></root>')
    root: Final[Element | None] = source.root
    adopted: Final[Element | None] = parse_fragment(f'<{adopted_tag} key="same"/>').select_one(adopted_tag)
    assert root is not None
    assert adopted is not None
    root.append(adopted)
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:output method="text"/><xsl:key name="k" match="{name}" use="@key"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'same'))\"/></xsl:template>"
        "</xsl:stylesheet>"
    )
    assert Transform(sheet)(source) == expected


@pytest.mark.parametrize(
    ("match", "source", "expected"),
    [
        pytest.param("p/q", "<root><p><q/></p></root>", "1", id="path"),
        pytest.param("x" * 64, f"<root><{'x' * 64}/></root>", "1", id="long-name"),
        pytest.param("é", "<root><é/></root>", "1", id="unicode-name"),
        pytest.param("/", "<root/>", "1", id="document"),
        pytest.param("/root/p", "<root><p/></root>", "1", id="absolute-child"),
        pytest.param("*", "<root><p/></root>", "2", id="wildcard"),
        pytest.param("p[@key]", '<root><p key="x"/></root>', "1", id="predicate"),
        pytest.param("id('a')/q", '<root><p id="a"><q/></p></root>', "1", id="id-path"),
    ],
)
def test_transform_pattern_key_static_name_boundaries(match: str, source: str, expected: str) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:output method="text"/><xsl:key name="k" match="{match}" use="&apos;same&apos;"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'same'))\"/></xsl:template>"
        "</xsl:stylesheet>"
    )
    assert Transform(sheet)(parse_xml(source)) == expected


def _constructed_child() -> Node:
    root: Final[Element] = Element("root", children=[Element("child", children=[Text("hello")])])
    return root.children[0]


def _detached_element() -> Node:
    document: Final[turbohtml.Document] = parse_xml("<root><child>hello</child></root>")
    child: Final[Node] = document.children[0].children[0]
    document.remove("child")
    return child


def _fragment() -> Node:
    fragment: Final[DocumentFragment] = DocumentFragment()
    fragment.append(Element("b", children=[Text("hello")]))
    fragment.append(Text("world"))
    return fragment


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            lambda: Element("root", children=[Text("hello")]),
            '<root xmlns="http://www.w3.org/1999/xhtml">hello</root>',
            id="element",
        ),
        pytest.param(lambda: Text("hello"), "hello", id="text"),
        pytest.param(lambda: Comment("hello"), "<!--hello-->", id="comment"),
        pytest.param(
            lambda: parse_fragment("<b>hello</b><i>world</i>"),
            '<div xmlns="http://www.w3.org/1999/xhtml"><b>hello</b><i>world</i></div>',
            id="fragment",
        ),
        pytest.param(lambda: parse_xml("<root>hello</root>"), "<root>hello</root>", id="document"),
        pytest.param(
            lambda: parse_xml("<root><child/></root>").children[0].children[0],
            "<root><child/></root>",
            id="attached-child",
        ),
        pytest.param(DocumentFragment, "", id="empty-fragment"),
        pytest.param(_fragment, '<b xmlns="http://www.w3.org/1999/xhtml">hello</b>world', id="document-fragment"),
        pytest.param(
            _constructed_child,
            '<root xmlns="http://www.w3.org/1999/xhtml"><child>hello</child></root>',
            id="constructed-child",
        ),
        pytest.param(_detached_element, "<child>hello</child>", id="detached-element"),
    ],
)
@pytest.mark.parametrize("select", [pytest.param(".", id="self"), pytest.param("/node()", id="root-children")])
def test_transform_source_root(source: Callable[[], Node], expected: str, select: str) -> None:
    node: Final[Node] = source()
    original: Final[str] = str(node)
    convert: Final[Transform] = Transform(
        parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            '<xsl:output method="xml" omit-xml-declaration="yes"/>'
            f'<xsl:template match="/"><xsl:copy-of select="{select}"/></xsl:template></xsl:stylesheet>'
        )
    )
    assert (convert(node), str(node), convert(node)) == (expected, original, expected)


def test_transform_html_nonroot_pattern() -> None:
    convert: Final[Transform] = Transform(
        parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            '<xsl:output method="text"/><xsl:template match="p"><xsl:text>hit</xsl:text></xsl:template>'
            "</xsl:stylesheet>"
        )
    )
    assert convert(parse_fragment("<p>x</p>")) == "hit"


def test_transform_standalone_text_preserves_source() -> None:
    source: Final[Element] = _standalone_text_source()
    original: Final[str] = str(source)
    assert _standalone_text_convert("")(source) == "hello world"
    assert str(source) == original


def _standalone_text_source() -> Element:
    return Element("root", children=[Text("  "), Element("b", children=[Text("hello")]), Text(" world")])


def _standalone_text_convert(terminate: str) -> Transform:
    return Transform(
        parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            '<xsl:output method="text"/><xsl:strip-space elements="*"/>'
            f'<xsl:template match="/"><xsl:copy-of select="."/>{terminate}</xsl:template></xsl:stylesheet>'
        )
    )


def test_transform_standalone_text_preserves_source_on_termination() -> None:
    source: Final[Element] = _standalone_text_source()
    original: Final[str] = str(source)
    with pytest.raises(RuntimeError, match="stop"):
        _standalone_text_convert('<xsl:message terminate="yes">stop</xsl:message>')(source)
    assert str(source) == original


@pytest.mark.parametrize(
    ("select", "expected"),
    [
        pytest.param("count(/*)", "1", id="element-count"),
        pytest.param("name(/*)", "b", id="element-name"),
        pytest.param("count(/node())", "2", id="child-count"),
        pytest.param("/b", "hello", id="root-path"),
    ],
)
def test_transform_fragment_document_context(select: str, expected: str) -> None:
    convert: Final[Transform] = Transform(
        parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            '<xsl:output method="text"/>'
            f'<xsl:template match="/"><xsl:value-of select="{select}"/></xsl:template></xsl:stylesheet>'
        )
    )
    assert convert(_fragment()) == expected


@pytest.mark.parametrize("level", ["single", "multiple", "any"])
@pytest.mark.parametrize(
    "select",
    [pytest.param(lambda root: root, id="root"), pytest.param(lambda root: root.children[0], id="child")],
)
def test_transform_detached_namespace_numbering(level: str, select: Callable[[Element], turbohtml.Node]) -> None:
    document: Final[turbohtml.Document] = parse_xml(
        '<outer><root xmlns:a="urn:same" xmlns:b="urn:same"><a:n/><b:n/><a:n xmlns:a="urn:other"/></root></outer>'
    )
    root: Final[Element | None] = document.find("root")
    assert root is not None
    document.remove("root")
    source: Final[Node] = select(root)
    convert: Final[Transform] = Transform(
        parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            '<xsl:output method="text"/><xsl:template match="/">'
            f'<xsl:for-each select="root/*"><xsl:number level="{level}"/>'
            "<xsl:text>,</xsl:text></xsl:for-each></xsl:template></xsl:stylesheet>"
        )
    )
    assert (convert(source), convert(source)) == ("1,2,1,", "1,2,1,")


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("", id="empty"),
        pytest.param("plain & < >", id="ascii"),
        pytest.param("café", id="latin1"),
        pytest.param("\u0100\ufffe\ufeff", id="bmp"),
        pytest.param("\U00010000\U0010ffff\uffff", id="astral"),
        pytest.param("\ud800\udfff", id="surrogates"),
        pytest.param("\x00", id="null"),
    ],
)
@pytest.mark.parametrize("depth", [pytest.param(0, id="flat"), pytest.param(64, id="nested")])
def test_transform_text_preserves_characters(value: str, depth: int) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:output '
        'method="text"/><xsl:param name="value"/><xsl:template '
        'match="/"><xsl:text>before</xsl:text><xsl:comment>excluded</xsl:comment><xsl:processing-instruction '
        f'name="excluded">data</xsl:processing-instruction>{"<part>" * depth}<xsl:value-of select="$value"/>'
        f"{'</part>' * depth}<xsl:text>after</xsl:text></xsl:template></xsl:stylesheet>"
    )
    assert Transform(sheet)(parse_xml("<root/>"), value=f"'{value}'") == f"before{value}after"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("", id="empty"),
        pytest.param("<part/>", id="element"),
        pytest.param("<xsl:comment>ignored</xsl:comment>", id="comment"),
    ],
)
def test_transform_text_empty_output(body: str) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:output '
        f'method="text"/><xsl:template match="/">{body}</xsl:template></xsl:stylesheet>'
    )
    assert not Transform(sheet)(parse_xml("<root/>"))


@pytest.mark.parametrize(
    "value",
    [pytest.param("ascii", id="ascii"), pytest.param("\u0100", id="bmp"), pytest.param("\U00010000", id="astral")],
)
def test_transform_text_copies_empty_nodes(value: str) -> None:
    source: Final[turbohtml.Document] = parse_xml("<root/>")
    assert source.root is not None
    source.root.extend([Text(""), Text(value), Text("")])
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/">'
        '<xsl:copy-of select="."/></xsl:template></xsl:stylesheet>'
    )
    assert Transform(sheet)(source) == value


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("{value}", id="literal"),
        pytest.param("<![CDATA[{value}]]>", id="cdata"),
        pytest.param("<xsl:text>{value}</xsl:text>", id="explicit"),
    ],
)
@pytest.mark.parametrize(
    "value",
    [
        pytest.param("plain", id="ascii"),
        pytest.param("café", id="latin1"),
        pytest.param("日本語", id="bmp"),
        pytest.param("\U00010000\U0010fffd", id="astral"),
    ],
)
def test_transform_literal_text_keeps_compiled_snapshot(body: str, value: str) -> None:
    sheet: Final[turbohtml.Document] = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:output '
        f'method="text"/><xsl:template match="/">{body.format(value=value)}</xsl:template></xsl:stylesheet>'
    )
    convert: Final[Transform] = Transform(sheet)
    template: Final[Element | None] = sheet.find("xsl:template")
    assert template is not None
    template.text = "changed"
    source: Final[turbohtml.Document] = parse_xml("<root/>")
    assert [convert(source), convert(source)] == [value, value]


def test_transform_literal_text_shared_compiled_snapshot() -> None:
    convert: Final[Transform] = Transform(
        parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:output '
            'method="text"/><xsl:param name="suffix"/><xsl:template match="/">'
            f"{'<xsl:text>literal 日本語</xsl:text>' * 512}"
            '<xsl:value-of select="$suffix"/></xsl:template></xsl:stylesheet>'
        )
    )
    barrier: Final[Barrier] = Barrier(4)

    def run(index: int) -> str:
        source: Final[turbohtml.Document] = parse_xml("<root/>")
        barrier.wait()
        return convert(source, suffix=f"'{index}'")

    with ThreadPoolExecutor(max_workers=4) as executor:
        results: Final[list[str]] = list(executor.map(run, range(4)))

    assert results == [f"{'literal 日本語' * 512}{index}" for index in range(4)]


@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        pytest.param("""<xsl:if test="lang('de')">d</xsl:if>""", "d" * 100, id="test"),
        pytest.param("""<xsl:if test="lang('nl')">n</xsl:if>""", "n" * 80, id="test-redeclared"),
        pytest.param(
            """<xsl:value-of select="count(ancestor-or-self::*[lang('nl')])"/>,""",
            "".join(f"{max(level - 99, 0)}," for level in range(180)),
            id="select",
        ),
        pytest.param("""<xsl:if test="text()[lang('nl')]">t</xsl:if>""", "t", id="text-kept-by-the-strip"),
    ],
)
def test_transform_lang_per_node_of_a_deep_source(instruction: str, expected: str) -> None:
    # each instruction is its own evaluation, and lang() answers past the first ancestors from what the run resolved
    opened: Final[str] = f"{'<e>' * 100}<e xml:lang='nl'>{'<e>' * 79}"
    source: Final[str] = f'<r xml:lang="de">{opened}y{"</e>" * 180} <g/> </r>'
    body: Final[str] = (
        '<xsl:strip-space elements="r"/>'
        f'<xsl:template match="/"><xsl:for-each select="//e">{instruction}</xsl:for-each></xsl:template>'
    )
    assert _run(source, body) == expected


def test_transform_lang_per_node_grows_linearly(work_steps: WorkSteps) -> None:
    sheet: Final[Transform] = Transform(
        _sheet(
            """<xsl:template match="/"><xsl:for-each select="//s"><xsl:if test="lang('de')">.</xsl:if>"""
            "</xsl:for-each></xsl:template>"
        )
    )
    work_steps.assert_linear(
        lambda size: partial(sheet, parse_xml(f"<doc xml:lang='de'>{'<s>' * size}{'</s>' * size}</doc>")), (500, 2000)
    )


_PREFIX_URI: Final[str] = "urn:rows"

_PREFIX_SOURCE: Final[str] = '<x:list xmlns:x="urn:rows"><x:row v="1">a</x:row><x:row v="2">b</x:row></x:list>'

_PREFIX_SITES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        '<xsl:template match="/"><xsl:value-of@NS@ select="count(p:list/p:row)"/></xsl:template>',
        "text",
        "2",
        id="value-of",
    ),
    pytest.param(
        '<xsl:template match="/"><xsl:for-each@NS@ select="p:list/p:row"><xsl:value-of select="."/>;</xsl:for-each>'
        "</xsl:template>",
        "text",
        "a;b;",
        id="for-each",
    ),
    pytest.param(
        '<xsl:template match="/"><xsl:apply-templates@NS@ select="p:list/p:row"/></xsl:template>',
        "text",
        "ab",
        id="apply-templates",
    ),
    pytest.param(
        '<xsl:template match="/"><xsl:if@NS@ test="p:list/p:row">yes</xsl:if></xsl:template>',
        "text",
        "yes",
        id="if-test",
    ),
    pytest.param(
        '<xsl:template match="/"><xsl:choose><xsl:when@NS@ test="p:list/p:row">yes</xsl:when>'
        "<xsl:otherwise>no</xsl:otherwise></xsl:choose></xsl:template>",
        "text",
        "yes",
        id="choose-when",
    ),
    pytest.param(
        '<xsl:template match="/"><xsl:for-each select="*/*"><xsl:sort@NS@ select="self::p:row/@v" order="descending"/>'
        '<xsl:value-of select="."/></xsl:for-each></xsl:template>',
        "text",
        "ba",
        id="sort",
    ),
    pytest.param(
        '<xsl:template match="/"><xsl:variable@NS@ name="v" select="count(p:list/p:row)"/>'
        '<xsl:value-of select="$v"/></xsl:template>',
        "text",
        "2",
        id="variable",
    ),
    pytest.param(
        '<xsl:param@NS@ name="v" select="count(p:list/p:row)"/>'
        '<xsl:template match="/"><xsl:value-of select="$v"/></xsl:template>',
        "text",
        "2",
        id="param",
    ),
    pytest.param(
        '<xsl:template match="/"><xsl:copy-of@NS@ select="p:list/p:row[2]"/></xsl:template>',
        "text",
        "b",
        id="copy-of",
    ),
    pytest.param(
        '<xsl:template match="/"><xsl:number@NS@ value="count(p:list/p:row)"/></xsl:template>',
        "text",
        "2",
        id="number-value",
    ),
    pytest.param(
        '<xsl:key@NS@ name="k" match="*" use="self::p:row/@v"/>'
        "<xsl:template match=\"/\"><xsl:value-of select=\"key('k', '2')\"/></xsl:template>",
        "text",
        "b",
        id="key-use",
    ),
    pytest.param(
        '<xsl:template match="/"><out@NS@ a="{count(p:list/p:row)}"/></xsl:template>',
        "xml",
        '<out xmlns:p="urn:rows" a="2"/>',
        id="attribute-value-template",
    ),
]


@pytest.mark.parametrize("placement", ["root", "element"])
@pytest.mark.parametrize(("body", "method", "expected"), _PREFIX_SITES)
def test_transform_prefixed_name_test_resolves_in_expression(
    body: str, method: str, expected: str, placement: str
) -> None:
    sheet = _placed_sheet(body, method=method, placement=placement)
    assert Transform(sheet)(turbohtml.parse_xml(_PREFIX_SOURCE)) == expected


def _placed_sheet(body: str, *, method: str, placement: str) -> turbohtml.Document:
    # Declare the prefix on the stylesheet root, or on the instruction marked @NS@ in body.
    declaration = f'xmlns:p="{_PREFIX_URI}"'
    if placement == "root":
        return _sheet(body.replace("@NS@", ""), method=method, declare=declaration)
    return _sheet(body.replace("@NS@", f" {declaration}"), method=method)


def test_transform_nearer_prefix_declaration_shadows_farther() -> None:
    source = '<r xmlns:o="urn:outer" xmlns:i="urn:inner"><i:row/><o:row/><o:row/></r>'
    body = (
        '<xsl:template match="/"><xsl:value-of select="count(*/p:row)"/>'
        '<xsl:value-of xmlns:p="urn:inner" select="count(*/p:row)"/></xsl:template>'
    )
    sheet = _sheet(body, declare='xmlns:p="urn:outer"')
    assert Transform(sheet)(turbohtml.parse_xml(source)) == "21"


def test_transform_prefixed_name_test_matches_default_namespace_elements() -> None:
    source = '<list xmlns="urn:rows"><row v="1">a</row><row v="2">b</row></list>'
    body = '<xsl:template match="/"><xsl:value-of select="count(p:list/p:row)"/></xsl:template>'
    sheet = _sheet(body, declare=f'xmlns:p="{_PREFIX_URI}"')
    assert Transform(sheet)(turbohtml.parse_xml(source)) == "2"


def test_transform_undeclared_prefix_in_expression_raises() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="count(p:list/p:row)"/></xsl:template>'
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        Transform(_sheet(body))(turbohtml.parse_xml(_PREFIX_SOURCE))


def test_transform_prefix_declared_on_sibling_does_not_leak() -> None:
    body = (
        '<xsl:template match="/"><xsl:value-of xmlns:p="urn:rows" select="count(p:list/p:row)"/>'
        '<xsl:value-of select="count(p:list/p:row)"/></xsl:template>'
    )
    with pytest.raises(ValueError, match="undefined namespace prefix"):
        Transform(_sheet(body))(turbohtml.parse_xml(_PREFIX_SOURCE))


@pytest.mark.parametrize("placement", ["root", "element"])
def test_transform_prefixed_attribute_test_resolves_in_expression(placement: str) -> None:
    body = '<xsl:template match="/"><xsl:value-of@NS@ select="string(p:list/p:row[2]/@p:v)"/></xsl:template>'
    sheet = _placed_sheet(body, method="text", placement=placement)
    source = '<x:list xmlns:x="urn:rows"><x:row x:v="1"/><x:row x:v="2"/></x:list>'
    assert Transform(sheet)(turbohtml.parse_xml(source)) == "2"


def test_transform_xml_prefix_in_expression_needs_no_declaration() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="count(*/@xml:lang)"/></xsl:template>'
    assert Transform(_sheet(body))(turbohtml.parse_xml('<r xml:lang="en"/>')) == "1"


def test_transform_xml_prefix_beside_declared_prefix_in_expression() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="count(p:list[@xml:lang])"/></xsl:template>'
    sheet = _sheet(body, declare=f'xmlns:p="{_PREFIX_URI}"')
    source = '<x:list xmlns:x="urn:rows" xml:lang="en"><x:row/></x:list>'
    assert Transform(sheet)(turbohtml.parse_xml(source)) == "1"


def test_transform_prefixed_name_test_on_html_source_binds_svg() -> None:
    body = '<xsl:template match="/"><xsl:value-of select="count(//s:circle)"/></xsl:template>'
    sheet = _sheet(body, declare='xmlns:s="http://www.w3.org/2000/svg"')
    assert Transform(sheet)(turbohtml.parse("<svg><circle/></svg>")) == "1"


def test_transform_distinct_prefixes_of_one_length_resolve_apart() -> None:
    source = '<r xmlns:o="urn:one" xmlns:t="urn:two"><o:row/><t:row/><t:row/></r>'
    body = (
        '<xsl:template match="/"><xsl:value-of select="concat(count(*/p:row), \'-\', count(*/q:row))"/></xsl:template>'
    )
    sheet = _sheet(body, declare='xmlns:p="urn:one" xmlns:q="urn:two"')
    assert Transform(sheet)(turbohtml.parse_xml(source)) == "1-2"


_ATOM_FEED: Final[str] = '<feed xmlns="http://www.w3.org/2005/Atom"><entry/><x xmlns=""><entry/></x></feed>'


@pytest.mark.parametrize(
    ("source", "select", "expected"),
    [
        pytest.param(_ATOM_FEED, "//entry", "entry;", id="only-the-no-namespace-entry"),
        pytest.param(_ATOM_FEED, "/feed", "", id="root-in-default-namespace"),
        pytest.param(_ATOM_FEED, "//*", "feed;entry;x;entry;", id="wildcard-selects-every-element"),
        pytest.param("<feed><entry/></feed>", "//entry", "entry;", id="no-default-namespace"),
    ],
)
def test_for_each_unprefixed_name_test_follows_xpath_namespaces(source: str, select: str, expected: str) -> None:
    body = f'<xsl:template match="/"><xsl:for-each select="{select}"><xsl:value-of select="name()"/>;</xsl:for-each>'
    assert transform(_sheet(f"{body}</xsl:template>"), parse_xml(source)) == expected


def test_transform_pattern_matches_an_html_source() -> None:
    sheet = _sheet(
        '<xsl:template match="p">[<xsl:value-of select="."/>]</xsl:template>'
        '<xsl:template match="/"><xsl:apply-templates select="//p"/></xsl:template>'
    )
    assert transform(sheet, turbohtml.parse("<p>a</p><p>b</p>")) == "[a][b]"


def test_transform_pattern_skips_a_foreign_element_moved_into_an_xml_tree() -> None:
    document = parse_xml("<r/>")
    svg = turbohtml.parse("<svg><rect/></svg>").select_one("svg")
    root = document.select_one("r")
    assert svg is not None
    assert root is not None
    root.append(svg)
    sheet = _sheet(
        '<xsl:template match="rect">[x]</xsl:template>'
        '<xsl:template match="/"><xsl:apply-templates select="//rect"/></xsl:template>'
    )
    assert not transform(sheet, document)


def test_copy_output_namespace_lookup_scales_with_depth(work_steps: WorkSteps) -> None:
    sheet = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:call-template name="nest">'
            '<xsl:with-param name="n" select="80"/></xsl:call-template></xsl:template>'
            '<xsl:template name="nest"><xsl:param name="n"/><div><xsl:attribute name="a">v</xsl:attribute>'
            '<xsl:choose><xsl:when test="$n &gt; 0"><xsl:call-template name="nest">'
            '<xsl:with-param name="n" select="$n - 1"/></xsl:call-template></xsl:when>'
            '<xsl:otherwise><xsl:copy-of select="/r/item"/></xsl:otherwise></xsl:choose>'
            "</div></xsl:template>",
            method="xml",
        )
    )
    flat = Transform(
        _sheet('<xsl:template match="/"><div><xsl:copy-of select="/r/item"/></div></xsl:template>', method="xml")
    )
    declarations = " ".join(f'xmlns:p{index}="urn:x"' for index in range(40))
    attributes = " ".join(f'p{index}:x{index}="y"' for index in range(40))
    source = parse_xml(f"<r {declarations}>{f'<item {attributes}/>' * 100}</r>")
    work_steps.assert_within(partial(sheet, source), partial(flat, source), factor=2)


def test_copy_output_namespace_lookup_after_attributes_stays_linear(work_steps: WorkSteps) -> None:
    sheet = Transform(
        _sheet(
            '<xsl:template match="/"><out><xsl:for-each select="//item">'
            '<xsl:attribute name="a{position()}">v</xsl:attribute></xsl:for-each><first/><xsl:copy-of select="//item"/>'
            "</out></xsl:template>",
            method="xml",
        )
    )

    def build(size: int) -> Callable[[], str]:
        return partial(sheet, parse_xml(f"""<r xmlns:p="urn:x">{'<item p:x="1"/>' * size}</r>"""))

    assert build(100)().count("<item") == 100
    work_steps.assert_linear(build, (100, 400))


def test_transform_new_default_namespace_ignores_other_attributes() -> None:
    body = (
        '<xsl:template match="/"><out a="x" style="x">'
        '<xsl:element name="child" namespace="urn:child"/></out></xsl:template>'
    )
    assert '<child xmlns="urn:child"/>' in _run("<r/>", body, method="xml")


def test_transform_copy_default_namespace_after_many_attributes() -> None:
    attributes = " ".join(f'a{index}="{index}"' for index in range(12))
    body = f'<xsl:template match="/"><out {attributes}><xsl:copy-of select="/*"/></out></xsl:template>'
    assert '<r xmlns="urn:source"/>' in _run('<r xmlns="urn:source"/>', body, method="xml")


def test_copied_default_namespace_below_many_output_attributes() -> None:
    attrs = " ".join(f'a{index}="v"' for index in range(32))
    body = f'<xsl:template match="/"><out {attrs}><xsl:copy-of select="/*"/></out></xsl:template>'
    result = _run('<r xmlns="urn:a"/>', body, method="xml")
    assert result.endswith('<r xmlns="urn:a"/></out>')


def test_template_dispatch_skips_unrelated_modes(work_steps: WorkSteps) -> None:
    unused = "".join(f'<xsl:template match="a" mode="m{index}">bad</xsl:template>' for index in range(600))
    source = parse_xml(f"<r>{'<a/>' * 500}</r>")
    body = '<xsl:template match="a">ok</xsl:template>'
    convert = Transform(_sheet(f"{body}{unused}"))
    assert convert(source) == "ok" * 500
    work_steps.assert_within(partial(convert, source), partial(Transform(_sheet(body)), source), factor=2)


def test_unused_modes_do_not_enable_a_per_node_dispatch_cache(peak_bytes: PeakBytes) -> None:
    script = """
import sys
import tracemalloc
from turbohtml import parse_xml
from turbohtml.transform import Transform

unused = "".join(f'<xsl:template match="a" mode="m{index}">bad</xsl:template>' for index in range(int(sys.argv[1])))
source = parse_xml("<r>" + "<a/>" * 5000 + "</r>")
convert = Transform(parse_xml(
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    '<xsl:output method="text"/><xsl:template match="a">ok</xsl:template>'
    f'{unused}</xsl:stylesheet>'
))
tracemalloc.start()
assert convert(source) == "ok" * 5000
print(tracemalloc.get_traced_memory()[1])
"""
    assert peak_bytes(script, ("32",)) < peak_bytes(script, ("0",)) * 1.25


@pytest.mark.parametrize("pattern", ["*/*", "*[true()]/*"])
def test_wildcard_path_matches_below_detached_fragment_wrapper(pattern: str) -> None:
    fragment = parse_fragment("<ul><li>a</li></ul>")
    fragment.extract()
    rule = f'<xsl:template match="{pattern}">[<xsl:value-of select="name()"/>]<xsl:apply-templates/></xsl:template>'
    assert transform(_sheet(rule), fragment) == "[ul][li]a"


def test_wildcard_node_path_does_not_match_the_document_node() -> None:
    # the root node has no parent at all, so the path's ancestor step runs out before reaching an element
    sheet = _sheet('<xsl:template match="*/node()">[<xsl:value-of select="name()"/>]</xsl:template>')
    assert transform(sheet, parse_xml("<r><a/>t</r>")) == "[a][]"


def test_wildcard_path_does_not_treat_the_fragment_document_as_an_element() -> None:
    sheet = _sheet('<xsl:template match="*/*">[<xsl:value-of select="name()"/>]<xsl:apply-templates/></xsl:template>')
    assert transform(sheet, parse_fragment("<ul><li>a</li></ul>")) == "[ul][li]a"


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("*/*", "[head][body][svg][g]s[template][i]t"),
        ("*/*/*", "[svg][g]s[template]t"),
        ("svg/*", "[g]st"),
    ],
)
def test_wildcard_path_on_html_source_keeps_full_pattern_semantics(pattern: str, expected: str) -> None:
    source = turbohtml.parse("<svg><g>s</g></svg><template><b><i>t</i></b></template>")
    rule = f'<xsl:template match="{pattern}">[<xsl:value-of select="name()"/>]<xsl:apply-templates/></xsl:template>'
    assert transform(_sheet(rule), source) == expected


@pytest.mark.parametrize("pattern", ["*/*", "r/*", "node()", "text()", "@*"])
def test_wildcard_rules_do_not_store_a_match_set_per_rule(peak_bytes: PeakBytes, pattern: str) -> None:
    script = """
import sys
import tracemalloc
from turbohtml import parse_xml
from turbohtml.transform import Transform

rules = f'<xsl:template match="{sys.argv[1]}">x</xsl:template>' * 100
convert = Transform(parse_xml(
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    '<xsl:template match="r" priority="2"><xsl:apply-templates select="b"/></xsl:template>'
    f'<xsl:output method="text"/>{rules}</xsl:stylesheet>'
))
source = parse_xml("<r>" + '<b id="1">t</b>' * 1000 + "</r>")
tracemalloc.start()
assert convert(source) == ("t" if sys.argv[1] == "@*" else "x") * 1000
print(tracemalloc.get_traced_memory()[1])
"""
    assert peak_bytes(script, (pattern,)) < 1_500_000


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("*/b", "idBX"),
        ("*/@id", "XBA"),
        ("*/*[1]", "idXA"),
        ("other/*", "idBA"),
        ("*[@id]/*", "idXX"),
        ("node()/*", "idXX"),
        ("*//node()", "idXX"),
        ("*/r/*", "idBA"),
        ("*/@*", "XBA"),
        ("@*[1]", "XBA"),
        ("/descendant-or-self::r/@*", "XBA"),
        ("/descendant-or-self::node()/self::a", "idXA"),
        ("/descendant-or-self::node()[@id]/@*", "XBA"),
        ("/descendant-or-self::node()/self::a/@*", "idBA"),
    ],
)
def test_wildcard_paths_keep_attribute_name_and_position_tests(pattern: str, expected: str) -> None:
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="r/@id | r/*"/></xsl:template>'
        '<xsl:template match="*"><xsl:value-of select="@name"/></xsl:template>'
        f'<xsl:template match="{pattern}">X</xsl:template>'
    )
    assert _run('<r id="id"><a name="B"/><b name="A"/></r>', body) == expected


def test_node_pattern_skips_doctype() -> None:
    assert _run("<!DOCTYPE r><r/>", '<xsl:template match="node()">X</xsl:template>') == "X"


def test_sort_shared_long_key_has_allowance() -> None:
    sheet = Transform(
        parse_xml(
            f'<xsl:stylesheet version="1.0" xmlns:xsl="{_XSLT}">'
            '<xsl:template match="/"><xsl:for-each select="//item">'
            '<xsl:sort select="../@key"/><xsl:value-of select="position()"/>'
            "</xsl:for-each></xsl:template></xsl:stylesheet>"
        )
    )
    source = parse_xml(f'<r key="{"k" * 12000}">{"<item/>" * 1000}</r>')
    with pytest.raises(ValueError, match="sort keys exceed the allowance"):
        sheet(source)


def test_sort_flat_keys_of_comparable_size_succeed() -> None:
    sheet = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:for-each select="r/item">'
            '<xsl:sort select="@key"/><xsl:value-of select="position()"/>'
            "</xsl:for-each></xsl:template>"
        )
    )
    item = '<item key="kkkkkkkkkkkk"/>'
    source = parse_xml(f"<r>{item * 1000}</r>")
    assert sheet(source) == "".join(str(position) for position in range(1, 1001))


def test_sort_mutated_attribute_keys_have_allowance() -> None:
    sheet = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:for-each select="r/item">'
            '<xsl:sort select="@key"/><xsl:value-of select="position()"/>'
            "</xsl:for-each></xsl:template>"
        )
    )
    source = parse_xml(f"<r>{'<item/>' * 900}</r>")
    key = "k" * 12000
    for item in source.select("item"):
        item.attrs["key"] = key
    with pytest.raises(ValueError, match="sort keys exceed the allowance"):
        sheet(source)


def test_key_table_long_derived_values_have_allowance() -> None:
    sheet = Transform(
        parse_xml(
            f'<xsl:stylesheet version="1.0" xmlns:xsl="{_XSLT}">'
            '<xsl:key name="k" match="item" use="concat(../@shared,@n)"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k','none'))\"/>"
            "</xsl:template></xsl:stylesheet>"
        )
    )
    items = "".join(f'<item n="{index}"/>' for index in range(1000))
    source = parse_xml(f'<r shared="{"v" * 12000}">{items}</r>')
    with pytest.raises(ValueError, match="key values exceed the allowance"):
        sheet(source)


def test_key_value_every_match_gives_is_held_once() -> None:
    # each of the 2,000 items is filed under all 2,000 values, four million entries that one run per value holds
    tracing = pytest.importorskip("tracemalloc")
    sheet = Transform(
        _sheet(
            '<xsl:key name="k" match="i" use="/r/i/@a"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'v7'))\"/></xsl:template>"
        )
    )
    source = parse_xml(_valued_items(2000))
    tracing.start()
    try:
        result = sheet(source)
        peak = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert (result, peak < 8_000_000) == ("2000", True)


def _valued_items(count: int) -> str:
    items = "".join(f'<i a="v{index}"/>' for index in range(count))
    return f"<r>{items}</r>"


def test_key_build_is_charged_per_match() -> None:
    # each of the 1,000 matches costs an operation, past a limit the template alone stays under
    sheet = Transform(
        _sheet(
            '<xsl:key name="k" match="e" use="name()"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'e'))\"/></xsl:template>"
        ),
        operation_limit=500,
    )
    with pytest.raises(ValueError, match=r"^xslt: building a key exceeded the operation limit of 500$"):
        sheet(parse_xml(f"<r>{'<e/>' * 1000}</r>"))


def test_key_build_charges_namespace_values_above_attribute_values() -> None:
    # 100 elements file 100 values each: as attributes they stay under the limit, as namespace nodes, each two
    # operations dearer, they pass it
    template = "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'u:7'))\"/></xsl:template>"
    by_attribute = Transform(_sheet(f'<xsl:key name="k" match="e" use="@*"/>{template}'), operation_limit=30_000)
    by_namespace = Transform(
        _sheet(f'<xsl:key name="k" match="e" use="namespace::*"/>{template}'), operation_limit=30_000
    )
    attributes = " ".join(f'a{index}="u:{index}"' for index in range(100))
    assert by_attribute(parse_xml(f"<r>{f'<e {attributes}/>' * 100}</r>")) == "100"
    declarations = " ".join(f'xmlns:p{index}="u:{index}"' for index in range(99))
    with pytest.raises(ValueError, match=r"^xslt: [a-z ]+ exceeded the operation limit of 30000$"):
        by_namespace(parse_xml(f"<r {declarations}>{'<e/>' * 100}</r>"))


def test_key_attribute_values_set_after_parsing_have_allowance() -> None:
    # a use naming one attribute reads it straight off each match; 900 values of 12,000 characters pass the allowance
    sheet = Transform(
        _sheet(
            '<xsl:key name="k" match="i" use="@a"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'v'))\"/></xsl:template>"
        )
    )
    source = parse_xml(f"<r>{'<i/>' * 900}</r>")
    for index, item in enumerate(source.select("i")):
        item.attrs["a"] = f"{index}{'v' * 12000}"
    with pytest.raises(ValueError, match="key values exceed the allowance"):
        sheet(source)


def test_key_entries_that_form_no_runs_have_allowance(pointer_scale: int) -> None:
    # every other following sibling files each item under a value apart from its neighbours', 2.9 million runs on a
    # 64-bit build, where a run costs the bytes of four characters, and two on a 32-bit build
    sheet = Transform(
        _sheet(
            '<xsl:key name="k" match="i" use="following-sibling::i[position() mod 2 = 1]/@a"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'v7'))\"/></xsl:template>"
        )
    )
    source = parse_xml(_valued_items(3400 * pointer_scale))
    with pytest.raises(ValueError, match="key values exceed the allowance"):
        sheet(source)


def test_key_build_is_charged_per_value() -> None:
    # 300 items under 300 values each cost 90,000 operations, past a limit the 300 matches alone stay under
    sheet = Transform(
        _sheet(
            '<xsl:key name="k" match="i" use="/r/i/@a"/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'v7'))\"/></xsl:template>"
        ),
        operation_limit=20_000,
    )
    source = parse_xml(_valued_items(300))
    with pytest.raises(ValueError, match=r"^xslt: [a-z ]+ exceeded the operation limit of 20000$"):
        sheet(source)


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        pytest.param("//x/@v | //x/@w", "abcdefgh", id="overlapping-runs"),
        pytest.param("//x/@w | //x/@u", "cdefgh", id="contained-run"),
        pytest.param("//x/@u | //x/@v", "abcdeg", id="disjoint-runs"),
    ],
)
def test_key_over_node_set_merges_runs(wanted: str, expected: str) -> None:
    body = (
        '<xsl:key name="k" match="x" use="@v | @w | @u"/>'
        f'<xsl:template match="/"><xsl:for-each select="key(\'k\', {wanted})">'
        '<xsl:value-of select="@id"/></xsl:for-each></xsl:template>'
    )
    source = (
        '<r><x id="a" v="p"/><x id="b" v="p"/><x id="c" v="p" w="q"/><x id="d" v="p" w="q"/><x id="e" v="p" w="q"/>'
        '<x id="f" w="q"/><x id="g" w="q" u="s"/><x id="h" w="q"/></r>'
    )
    assert _run(source, body) == expected


@pytest.mark.parametrize(
    ("body", "params"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="//e/namespace::*">'
            '<xsl:for-each select="//e/namespace::*">x</xsl:for-each></xsl:for-each></xsl:template>',
            {},
            id="nested-for-each",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v" select="//e/namespace::*"/>'
            '<xsl:apply-templates select="//e/namespace::*"/></xsl:template>',
            {},
            id="apply-templates",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v" select="//e/namespace::*"/>'
            '<xsl:variable name="w" select="//e/namespace::*"/></xsl:template>',
            {},
            id="variables",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v" select="//e/namespace::*"/>'
            '<xsl:call-template name="t"/></xsl:template>'
            '<xsl:template name="t"><xsl:param name="p" select="//e/namespace::*"/></xsl:template>',
            {},
            id="default-param",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v" select="//e/namespace::*"/>'
            '<xsl:call-template name="t"><xsl:with-param name="p" select="$v"/></xsl:call-template></xsl:template>'
            '<xsl:template name="t"><xsl:param name="p"/></xsl:template>',
            {},
            id="passed-param",
        ),
        pytest.param(
            '<xsl:variable name="v" select="//e/namespace::*"/><xsl:variable name="w" select="//e/namespace::*"/>'
            '<xsl:template match="/"/>',
            {},
            id="global-variables",
        ),
        pytest.param(
            '<xsl:variable name="v" select="//e/namespace::*"/><xsl:param name="p"/><xsl:template match="/"/>',
            {"p": "//e/namespace::*"},
            id="supplied-param",
        ),
    ],
)
def test_held_namespace_nodes_have_allowance(body: str, params: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=r"^xslt: held node-sets exceed the namespace node memory limit$"):
        Transform(_sheet(body))(_namespace_spread(), **params)


def _namespace_spread() -> turbohtml.Document:
    # each //e/namespace::* selection holds 1,100 x 2,001 namespace nodes, past half the run's allowance
    declarations = " ".join(f'xmlns:p{index}="u:{index}"' for index in range(2000))
    return parse_xml(f"<r {declarations}>{'<e/>' * 1100}</r>")


@pytest.mark.parametrize(
    ("children", "match", "message"),
    [
        pytest.param(2100, "namespace::*", r"^XPath evaluation exceeds the namespace node memory limit$", id="memory"),
        pytest.param(
            25000,
            "e[count(namespace::*) &gt; 0]",
            r"^xslt: key match pattern error \(evaluation exceeded the operation limit\)$",
            id="operations",
        ),
    ],
)
def test_key_match_keeps_its_limit_error(children: int, match: str, message: str) -> None:
    declarations = " ".join(f'xmlns:p{index}="u:{index}"' for index in range(2000))
    sheet = Transform(
        _sheet(
            f'<xsl:key name="k" match="{match}" use="."/>'
            "<xsl:template match=\"/\"><xsl:value-of select=\"count(key('k', 'u:7'))\"/></xsl:template>"
        )
    )
    with pytest.raises(ValueError, match=message):
        sheet(parse_xml(f"<r {declarations}>{'<e/>' * children}</r>"))


def test_global_variables_are_charged_as_each_is_bound() -> None:
    # each variable walks 20,000 elements, under the limit alone, and together past it before any template runs
    variables = "".join(f'<xsl:variable name="v{index}" select="count(//e)"/>' for index in range(40))
    sheet = Transform(_sheet(f'{variables}<xsl:template match="/">x</xsl:template>'), operation_limit=20_000)
    with pytest.raises(ValueError, match=r"^xslt: evaluating an expression exceeded the operation limit of 20000$"):
        sheet(parse_xml(f"<r>{'<e/>' * 20000}</r>"))


def test_sort_keys_are_charged_as_each_is_evaluated() -> None:
    sheet = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:for-each select="//e"><xsl:sort select="count(../e)"/>'
            "</xsl:for-each></xsl:template>"
        ),
        operation_limit=20_000,
    )
    with pytest.raises(ValueError, match=r"^xslt: evaluating an expression exceeded the operation limit of 20000$"):
        sheet(parse_xml(f"<r>{'<e/>' * 2000}</r>"))


def test_namespace_nodes_held_by_an_iteration_are_released() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//e[position() &lt;= 3]">'
        '<xsl:variable name="v" select="//e/namespace::*"/><xsl:value-of select="count($v)"/>,'
        "</xsl:for-each></xsl:template>"
    )
    assert Transform(_sheet(body))(_namespace_spread()) == "2201100,2201100,2201100,"


def test_transform_number_pattern_predicate_uses_element_context() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//item/@*">'
        '<xsl:number level="any" count="group[name() != name(current())]/item/@*"/>, '
        "</xsl:for-each></xsl:template>"
    )
    assert _run('<group><item a="1" b="2" c="3" d="4" e="5"/></group>', body) == "1, 1, 1, 1, 1, "


def test_transform_number_pattern_ignores_numbered_attribute_index() -> None:
    body = (
        '<xsl:template match="/"><xsl:for-each select="//item/@id">'
        '<xsl:number count="group[name() != name(current())]/item/@id"/>'
        "</xsl:for-each></xsl:template>"
    )
    assert _run('<list><group><item id="i1"/></group></list>', body) == "1"


def test_transform_repeated_runs_keep_namespace_memos_separate() -> None:
    attributes = " ".join(f'a{index}=""' for index in range(120))
    stylesheet = _sheet(
        f'<xsl:template match="/"><r {attributes}><xsl:value-of select="//p:t"/></r></xsl:template>',
        method="xml",
        declare='xmlns:p="u"',
    )
    convert = Transform(stylesheet)
    source = parse_xml('<item xmlns:p="u"><p:t>v</p:t></item>')
    results = [convert(source) for _ in range(3)]
    assert len(set(results)) == 1
    assert results[0].endswith(">v</r>")
    del convert


def test_dispatch_cache_peak_across_modes(peak_bytes: PeakBytes) -> None:
    script = """
import tracemalloc
from turbohtml import parse_xml
from turbohtml.transform import Transform

calls = ''.join(f'<xsl:apply-templates select="//a" mode="m{i}"/>' for i in range(32))
rules = ''.join(f'<xsl:template match="b" mode="m{i}"/>' * 16 for i in range(32))
convert = Transform(parse_xml(
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    f'<xsl:template match="/">{calls}</xsl:template>{rules}</xsl:stylesheet>'
))
source = parse_xml("<r>" + "<a/>" * 1000 + "</r>")
tracemalloc.start()
convert(source)
print(tracemalloc.get_traced_memory()[1])
"""
    assert peak_bytes(script, ()) < 1_500_000


def test_number_any_on_detached_fragment_root() -> None:
    fragment = parse_fragment("<ul><li>a<li>b</ul>")
    fragment.extract()
    body = '<xsl:template match="/"><xsl:for-each select="//li"><xsl:number level="any"/></xsl:for-each></xsl:template>'
    assert Transform(_sheet(body))(fragment) == "12"


def test_detached_fragment_keeps_wrapper_in_identity_transform() -> None:
    fragment = parse_fragment("<ul><li>a</li></ul>")
    fragment.extract()
    sheet = _sheet(
        '<xsl:template match="@*|node()"><xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy></xsl:template>',
        method="xml",
    )
    assert transform(sheet, fragment) == '<div xmlns="http://www.w3.org/1999/xhtml"><ul><li>a</li></ul></div>'


def test_default_namespace_lookup_does_not_rescan_sheet(work_steps: WorkSteps) -> None:
    declarations = " ".join(f'xmlns:n{index}="urn:x"' for index in range(500))
    body = '<xsl:template match="/"><xsl:for-each select="//a"><xsl:element name="b"/></xsl:for-each></xsl:template>'
    convert = Transform(_sheet(body, method="xml", declare=declarations))
    source = parse_xml(f"<r>{'<a/>' * 100}</r>")
    assert convert(source) == "<b/>" * 100
    work_steps.assert_within(partial(convert, source), partial(Transform(_sheet(body, method="xml")), source), factor=2)


def test_variable_read_cost_is_independent_of_unused_globals(work_steps: WorkSteps) -> None:
    unused = "".join(f'<xsl:variable name="v{index}"/>' for index in range(500))
    binding: Final[str] = '<xsl:variable name="u" select="1"/>'
    body = (
        '<xsl:template match="/"><xsl:for-each select="//b"><xsl:value-of select="$u"/></xsl:for-each></xsl:template>'
    )
    convert = Transform(_sheet(f"{binding}{unused}{body}"))
    source = parse_xml(f"<r>{'<b/>' * 1000}</r>")
    assert convert(source) == "1" * 1000
    work_steps.assert_within(
        partial(convert, source),
        partial(Transform(_sheet(f"{binding}{body}")), source),
        factor=16,
    )


def test_variable_read_does_not_copy_the_scope(peak_bytes: PeakBytes) -> None:
    script = """
import sys
import tracemalloc
from turbohtml import parse_xml
from turbohtml.transform import Transform

unused = "".join(f'<xsl:variable name="v{index}" select="1"/>' for index in range(2000))
convert = Transform(parse_xml(
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    f'<xsl:output method="text"/><xsl:variable name="u" select="1"/>{unused}'
    f'<xsl:template match="/"><xsl:value-of select="{sys.argv[1]}"/></xsl:template></xsl:stylesheet>'
))
source = parse_xml("<r/>")
tracemalloc.start()
assert convert(source) == "1"
print(tracemalloc.get_traced_memory()[1])
"""
    assert peak_bytes(script, ("$u",)) < peak_bytes(script, ("1",)) * 1.2


def test_copy_of_local_value_shadows_global_fragment() -> None:
    body = (
        '<xsl:variable name="v"><b>global</b></xsl:variable>'
        '<xsl:template match="/"><xsl:variable name="v" select="1"/><xsl:copy-of select="$v"/></xsl:template>'
    )
    assert _run("<r/>", body) == "1"


@pytest.mark.parametrize(
    ("attributes", "tag"),
    [('count="b"', "b"), ('count="b" from="r"', "b"), ('count="p:b"', "p:b"), ('level="any"', "b")],
)
def test_repeated_number_instructions_share_tables(peak_bytes: PeakBytes, attributes: str, tag: str) -> None:
    script = """
import sys
import tracemalloc
from turbohtml import parse_xml
from turbohtml.transform import Transform

numbers = f'<xsl:number {sys.argv[1]}/>' * 100
convert = Transform(parse_xml(
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:p="urn:p">'
    '<xsl:output method="text"/><xsl:template match="/">'
    f'<xsl:for-each select="r/*[position() &gt; 998]">{numbers}</xsl:for-each></xsl:template></xsl:stylesheet>'
))
source = parse_xml('<r xmlns:p="urn:p">' + f"<{sys.argv[2]}/>" * 1000 + "</r>")
tracemalloc.start()
assert convert(source) == "999" * 100 + "1000" * 100
print(tracemalloc.get_traced_memory()[1])
"""
    assert peak_bytes(script, (attributes, tag)) < 1_500_000


@pytest.mark.parametrize(
    "numbers",
    [
        '<xsl:number count="p:b"/><xsl:number xmlns:p="urn:q" count="p:b"/>',
        '<xsl:number xmlns:p="urn:q" count="p:b"/><xsl:number count="p:b"/>',
        '<xsl:number count="p:b" from="r"/><xsl:number count="p:b" from="p:b"/>',
        '<xsl:number count="p:b" from="p:b"/><xsl:number count="p:b"/>',
        '<xsl:number count="p:b"/><xsl:if test="true()" xmlns:p="urn:q"><xsl:number count="p:b"/></xsl:if>',
    ],
)
def test_repeated_counts_respect_namespace_and_from(numbers: str) -> None:
    sheet = _sheet(
        f'<xsl:template match="/"><xsl:for-each select="r/*">{numbers}</xsl:for-each></xsl:template>',
        declare='xmlns:p="urn:p"',
    )
    assert transform(sheet, parse_xml('<r xmlns:p="urn:p"><p:b/></r>')) == "1"


@pytest.mark.parametrize("tag", ["svg", "math"])
def test_copy_foreign_style(tag: str) -> None:
    page = turbohtml.parse(f"<{tag}><style>a &lt; b &lt;/style&gt;</style></{tag}>")
    body = '<xsl:template match="*"><xsl:copy><xsl:apply-templates/></xsl:copy></xsl:template>'
    assert "<style>a &lt; b &lt;/style&gt;</style>" in Transform(_sheet(body, method="html"))(page)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<svg xmlns="http://www.w3.org/2000/svg"><style>a &lt; b</style></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><style>a &lt; b</style></svg>',
            id="literal",
        ),
        pytest.param(
            '<xsl:element name="script" namespace="http://www.w3.org/1998/Math/MathML">a &lt; b</xsl:element>',
            '<script xmlns="http://www.w3.org/1998/Math/MathML">a &lt; b</script>',
            id="computed",
        ),
        pytest.param(
            '<svg:style xmlns:svg="http://www.w3.org/2000/svg">a &lt; b</svg:style>',
            '<svg:style xmlns:svg="http://www.w3.org/2000/svg">a &lt; b</svg:style>',
            id="prefixed",
        ),
        pytest.param("<style>a &lt; b</style>", "<style>a < b</style>", id="html"),
    ],
)
def test_html_output_respects_result_namespace(body: str, expected: str) -> None:
    assert _run("<r/>", f'<xsl:template match="/">{body}</xsl:template>', method="html") == expected


def test_html_output_respects_default_namespace_alias() -> None:
    body = (
        '<xsl:namespace-alias stylesheet-prefix="#default" result-prefix="s"/>'
        '<xsl:template match="/"><style>a &lt; b</style></xsl:template>'
    )
    sheet = _sheet(body, method="html", declare='xmlns:s="http://www.w3.org/2000/svg"')
    svg = "http://www.w3.org/2000/svg"
    assert transform(sheet, parse_xml("<r/>")) == f'<style xmlns:s="{svg}" xmlns="{svg}">a &lt; b</style>'


def test_html_output_without_output_method_respects_result_namespace() -> None:
    page = '<html><svg xmlns="http://www.w3.org/2000/svg"><style>a &lt; b</style></svg></html>'
    assert _run("<r/>", f'<xsl:template match="/">{page}</xsl:template>', method="") == page


@pytest.mark.parametrize(
    ("source", "body", "method", "expected"),
    [
        pytest.param(
            "<r/>",
            '<r:L xmlns:r="urn:a"><i/></r:L>',
            "html",
            '<r:L xmlns:r="urn:a"><i></i></r:L>',
            id="literal-prefixed",
        ),
        pytest.param(
            "<r/>",
            '<L xmlns="urn:a"><br xmlns=""/></L>',
            "html",
            '<L xmlns="urn:a"><br xmlns=""></L>',
            id="literal-default",
        ),
        pytest.param(
            "<r/>",
            '<xsl:element name="p:e" namespace="urn:a"/>',
            "html",
            '<p:e xmlns:p="urn:a"></p:e>',
            id="computed-prefixed",
        ),
        pytest.param(
            "<r/>",
            '<xsl:element name="br" namespace="urn:a"/>',
            "html",
            '<br xmlns="urn:a"/>',
            id="computed-void",
        ),
        pytest.param(
            "<r/>",
            '<p:br xmlns:p="urn:a"/><br xmlns="urn:a">x</br>',
            "html",
            '<p:br xmlns:p="urn:a"></p:br><br xmlns="urn:a">x</br>',
            id="literal-void",
        ),
        pytest.param("<r/>", '<p:br xmlns:p="urn:a">t</p:br>', "text", "t", id="literal-void-text-method"),
        pytest.param(
            "<r/>",
            '<xsl:element name="br" namespace="urn:a">t</xsl:element>',
            "text",
            "t",
            id="computed-text-method",
        ),
        pytest.param("<r/>", '<L xmlns="urn:a">t</L>', "text", "t", id="literal-text-method"),
        pytest.param(
            "<r/>",
            '<script xmlns="urn:a">a &lt; b</script>',
            "html",
            '<script xmlns="urn:a">a &lt; b</script>',
            id="raw-text",
        ),
        pytest.param(
            "<r/>",
            '<pre xmlns="urn:a"><xsl:text>&#10;x</xsl:text></pre>',
            "html",
            '<pre xmlns="urn:a">\nx</pre>',
            id="leading-newline",
        ),
        pytest.param(
            "<r/>",
            '<html><head xmlns="urn:a"><title>t</title></head></html>',
            "html",
            '<html><head xmlns="urn:a"><title>t</title></head></html>',
            id="head",
        ),
        pytest.param(
            "<r/>",
            '<html><br xmlns="urn:a"/></html>',
            "",
            '<html><br xmlns="urn:a"/></html>',
            id="auto-selected",
        ),
        pytest.param(
            '<r xmlns="urn:a"><br/></r>',
            '<xsl:for-each select="//*"><xsl:copy/></xsl:for-each>',
            "html",
            '<r xmlns="urn:a"></r><br xmlns="urn:a"/>',
            id="copied",
        ),
        pytest.param(
            '<r xmlns="urn:b" xmlns:p="urn:a"><p:br/><br/></r>',
            '<xsl:for-each select="/*/*"><xsl:copy/></xsl:for-each>',
            "html",
            '<p:br xmlns="urn:b" xmlns:p="urn:a"></p:br><br xmlns="urn:b" xmlns:p="urn:a"/>',
            id="copied-prefixed",
        ),
        pytest.param(
            '<r xmlns:p="urn:a"><br/></r>',
            '<xsl:for-each select="r/*"><xsl:copy/></xsl:for-each>',
            "html",
            '<br xmlns:p="urn:a">',
            id="copied-no-namespace",
        ),
        pytest.param(
            '<r xmlns="urn:a"><BR/><s><wbr/></s><br>t</br><p:br xmlns:p="urn:b"/><s xmlns=""><wbr/></s></r>',
            '<xsl:copy-of select="/"/>',
            "html",
            '<r xmlns="urn:a"><BR/><s><wbr/></s><br>t</br><p:br xmlns:p="urn:b"></p:br><s xmlns=""><wbr></wbr></s></r>',
            id="copy-of-document",
        ),
        pytest.param(
            '<r xmlns="urn:a"><br/></r>',
            '<x><xsl:copy-of select="/*/*"/></x>',
            "html",
            '<x><br xmlns="urn:a"/></x>',
            id="copy-of-element",
        ),
        pytest.param(
            "<r/>",
            '<xsl:variable name="v"><br xmlns="urn:a"/></xsl:variable><xsl:copy-of select="$v"/>',
            "html",
            '<br xmlns="urn:a"/>',
            id="copy-of-fragment",
        ),
    ],
)
def test_html_output_writes_namespaced_element_as_xml(source: str, body: str, method: str, expected: str) -> None:
    assert _run(source, f'<xsl:template match="/">{body}</xsl:template>', method=method) == expected


_XHTML: Final[str] = "http://www.w3.org/1999/xhtml"


@pytest.mark.parametrize(
    ("source", "body", "expected"),
    [
        pytest.param(
            "<r/>",
            f'<html xmlns="{_XHTML}"><head><title>t</title></head><body><br/><script>a &lt; b</script>'
            '<input checked="checked"/><pre><xsl:text>&#10;x</xsl:text></pre></body></html>',
            f'<html xmlns="{_XHTML}"><head><meta charset="UTF-8"><title>t</title></head><body><br>'
            '<script>a < b</script><input checked="checked"><pre>\n\nx</pre></body></html>',
            id="literal",
        ),
        pytest.param(
            "<r/>",
            f'<xsl:element name="br" namespace="{_XHTML}"/>',
            f'<br xmlns="{_XHTML}">',
            id="computed",
        ),
        pytest.param(
            f'<r xmlns="{_XHTML}"><br/></r>',
            '<xsl:for-each select="//*"><xsl:copy/></xsl:for-each>',
            f'<r xmlns="{_XHTML}"></r><br xmlns="{_XHTML}">',
            id="copied",
        ),
        pytest.param(
            "<r/>",
            f'<h:br xmlns:h="{_XHTML}"/>',
            f'<h:br xmlns:h="{_XHTML}"></h:br>',
            id="prefixed",
        ),
    ],
)
def test_html_output_keeps_html_rules_for_xhtml(source: str, body: str, expected: str) -> None:
    assert _run(source, f'<xsl:template match="/">{body}</xsl:template>', method="html") == expected


_INJECTED_SCRIPT: Final[str] = "<script>&lt;img src=x onerror=alert(1)&gt;</script>"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param('<div><p:br xmlns:p="urn:a"/></div>', '<div><p:br xmlns:p="urn:a"></p:br></div>', id="html"),
        pytest.param('<svg><p:br xmlns:p="urn:a"/></svg>', '<svg><p:br xmlns:p="urn:a"></p:br></svg>', id="svg"),
        pytest.param('<math><p:br xmlns:p="urn:a"/></math>', '<math><p:br xmlns:p="urn:a"></p:br></math>', id="math"),
        pytest.param(
            '<math><mi><p:br xmlns:p="urn:a"/></mi></math>',
            '<math><mi><p:br xmlns:p="urn:a"></p:br></mi></math>',
            id="mi",
        ),
        pytest.param(
            '<svg><foreignObject><p:br xmlns:p="urn:a"/></foreignObject>'
            f"<math><desc>{_INJECTED_SCRIPT}</desc></math></svg>",
            '<svg><foreignObject><p:br xmlns:p="urn:a"></p:br></foreignObject>'
            "<math><desc><script><img src=x onerror=alert(1)></script></desc></math></svg>",
            id="foreign-object",
        ),
        pytest.param(
            '<svg><br xmlns="urn:a"/><wbr xmlns="urn:a"/></svg><wbr xmlns="urn:a"/>',
            '<svg><br xmlns="urn:a"/><wbr xmlns="urn:a"/></svg><wbr xmlns="urn:a"/>',
            id="unprefixed",
        ),
    ],
)
def test_html_output_writes_empty_prefixed_void_name_with_end_tag(body: str, expected: str) -> None:
    out = _run("<r/>", f'<xsl:template match="/">{body}</xsl:template>', method="html")
    assert out == expected
    assert not turbohtml.parse(out).select("[onerror]")
    assert not [node for node in html5lib.parse(out, namespaceHTMLElements=False).iter() if "onerror" in node.attrib]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            '<svg xmlns="http://www.w3.org/2000/svg"><style>a &lt; b</style></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><style>a &lt; b</style></svg>',
            id="svg",
        ),
        pytest.param(
            '<math xmlns="http://www.w3.org/1998/Math/MathML"><script>a &lt; b</script></math>',
            '<math xmlns="http://www.w3.org/1998/Math/MathML"><script>a &lt; b</script></math>',
            id="math",
        ),
        pytest.param(
            '<svg xmlns="http://www.w3.org/2000/svg"><g xmlns=""><style>a &lt; b</style></g></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><g xmlns=""><style>a < b</style></g></svg>',
            id="undeclared",
        ),
        pytest.param(
            '<s:svg xmlns:s="http://www.w3.org/2000/svg" xmlns="urn:x"><s:style>a &lt; b</s:style></s:svg>',
            '<s:svg xmlns:s="http://www.w3.org/2000/svg" xmlns="urn:x"><s:style>a &lt; b</s:style></s:svg>',
            id="prefixed",
        ),
    ],
)
def test_copy_keeps_foreign_namespace_of_an_xml_source(source: str, expected: str) -> None:
    copy = '<xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy>'
    assert _run(source, f'<xsl:template match="@*|node()">{copy}</xsl:template>', method="html") == expected


def test_copy_of_an_html_source_ignores_a_declared_foreign_namespace() -> None:
    page = turbohtml.parse('<div xmlns="http://www.w3.org/2000/svg"><style>a < b</style></div>')
    body = '<xsl:template match="*"><xsl:copy><xsl:apply-templates/></xsl:copy></xsl:template>'
    assert "<style>a < b</style>" in Transform(_sheet(body, method="html"))(page)


@pytest.mark.parametrize(
    ("instruction", "phase"),
    [
        pytest.param("<xsl:text>x</xsl:text><xsl:text>y</xsl:text>", "applying the stylesheet", id="body"),
        pytest.param('<xsl:call-template name="repeat"/>', "calling a template", id="call"),
        pytest.param('<xsl:for-each select="*"/>', "iterating selected nodes", id="for-each"),
        pytest.param("<xsl:apply-templates/>", "applying templates", id="apply"),
    ],
)
def test_xslt_operation_limit(instruction: str, phase: str) -> None:
    sheet = _sheet(f'<xsl:template match="/" name="repeat">{instruction}</xsl:template>')
    with pytest.raises(ValueError, match=f"{phase} exceeded the operation limit of 2"):
        Transform(sheet, operation_limit=2)(parse_xml("<r/>"))


def test_transform_forwards_operation_limit() -> None:
    sheet = _sheet('<xsl:template match="/">ok</xsl:template>')
    source = parse_xml("<r/>")
    with pytest.raises(ValueError, match="operation limit of 1"):
        transform(sheet, source, operation_limit=1)
    assert transform(sheet, source, operation_limit=0) == "ok"


def test_default_operation_limit_allows_large_transforms() -> None:
    sheet = _sheet(
        '<xsl:template match="/"><xsl:for-each select="r/i">'
        '<xsl:for-each select="/r/i"/>x</xsl:for-each></xsl:template>'
    )
    assert transform(sheet, parse_xml(f"<r>{'<i/>' * 3200}</r>")) == "x" * 3200


def test_xpath_work_counts_toward_transform_operation_limit() -> None:
    # 2,000 iterations of a few instructions each, whose counts walk 2 million preceding nodes between them
    body = '<xsl:template match="/"><xsl:for-each select="//a"><xsl:value-of select="count(preceding::a)"/>'
    sheet = _sheet(f"{body}</xsl:for-each></xsl:template>")
    source = parse_xml(f"<r>{'<a/>' * 2000}</r>")
    with pytest.raises(ValueError, match="evaluating an expression exceeded the operation limit of 50000"):
        Transform(sheet, operation_limit=50_000)(source)
    assert Transform(sheet, operation_limit=0)(source).endswith("19981999")


def test_xslt_operation_limit_resets_between_runs() -> None:
    sheet = _sheet('<xsl:template match="/"><xsl:for-each select="//a"/>ok</xsl:template>')
    convert = Transform(sheet, operation_limit=3)
    with pytest.raises(ValueError, match="operation limit"):
        convert(parse_xml("<r><a/><a/></r>"))
    assert convert(parse_xml("<r/>")) == "ok"
    assert Transform(sheet, operation_limit=0)(parse_xml("<r><a/><a/></r>")) == "ok"
    with pytest.raises(ValueError, match="operation_limit must be non-negative"):
        Transform(sheet, operation_limit=-1)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param(
            'a<xsl:value-of select="r/t"/>b<xsl:text>c</xsl:text>',
            "<d><![CDATA[aTbc]]></d>",
            id="value-of-and-literals",
        ),
        pytest.param(
            '<xsl:value-of select="r/t"/><xsl:copy-of select="r/text()"/>', "<d><![CDATA[Txy]]></d>", id="copy-of"
        ),
        pytest.param('a<xsl:copy-of select="$v"/>', "<d><![CDATA[apq]]><e/><![CDATA[s]]></d>", id="fragment"),
        pytest.param(
            'z<xsl:for-each select="r/node()"><xsl:copy/></xsl:for-each>',
            "<d><![CDATA[zx]]><i/><![CDATA[y]]><t/><g/><u/></d>",
            id="copy",
        ),
        pytest.param(
            '<xsl:value-of select="r/g"/><xsl:text>&gt;</xsl:text>]',
            "<d><![CDATA[]]]]><![CDATA[>]]]></d>",
            id="split-section-end",
        ),
        pytest.param(
            'a<xsl:element name="1bad">b<e/>c</xsl:element>',
            "<d><![CDATA[ab]]><e/><![CDATA[c]]></d>",
            id="invalid-name",
        ),
        pytest.param('<xsl:apply-templates select="r/u/node()"/>', "<d><![CDATA[xy]]></d>", id="removed-comment"),
        pytest.param(
            '<xsl:text disable-output-escaping="yes">&lt;</xsl:text><xsl:text>&lt;</xsl:text>',
            "<d><![CDATA[<<]]></d>",
            id="disable-output-escaping",
        ),
    ],
)
def test_adjacent_result_text_is_one_node(content: str, expected: str) -> None:
    # XPath 1.0 section 5.7: a text node never has a text sibling, so a CDATA section wraps the whole run
    body = (
        '<xsl:output cdata-section-elements="d"/><xsl:variable name="v">p<xsl:value-of select="\'q\'"/><e/>s'
        f'</xsl:variable><xsl:template match="comment()"/><xsl:template match="/"><d>{content}</d></xsl:template>'
    )
    source = parse_xml("<r>x<i/>y<t>T</t><g>]]</g><u>x<!--c-->y</u></r>")
    assert _canon(transform(_sheet(body, method=""), source)) == expected


@pytest.mark.parametrize(
    "select",
    [
        pytest.param("count($v/text())", id="child-text"),
        pytest.param("$v/text()[2]", id="second-text"),
        pytest.param("count($v/node()[1]/following-sibling::text())", id="following-sibling"),
    ],
)
def test_fragment_text_nodes_are_out_of_xpath_reach(select: str) -> None:
    # a result tree fragment is a string to XPath (XSLT 1.0 section 11.1), so no expression can count its text pieces
    body = (
        '<xsl:variable name="v"><xsl:value-of select="\'a\'"/><xsl:text>b</xsl:text></xsl:variable>'
        f'<xsl:template match="/"><xsl:value-of select="{select}"/></xsl:template>'
    )
    with pytest.raises(ValueError, match="a path step on a non-node-set"):
        transform(_sheet(body), parse_xml("<r/>"))


def test_cdata_section_spans_a_run_of_many_pieces() -> None:
    source = parse_xml(f"<r><s>{'a' * 1000}</s>{'<i/>' * 200}</r>")
    body = (
        '<xsl:output cdata-section-elements="d"/><xsl:template match="/"><d><xsl:for-each select="r/i">'
        '<xsl:value-of select="/r/s"/></xsl:for-each></d></xsl:template>'
    )
    assert transform(_sheet(body, method="xml"), source) == f"<d><![CDATA[{'a' * 200_000}]]></d>"


@pytest.mark.parametrize(
    ("body", "source", "allowance"),
    [
        pytest.param(
            '<xsl:template match="/"><xsl:for-each select="r/i"><x><xsl:value-of select="/r/s"/></x></xsl:for-each>'
            "</xsl:template>",
            f"<r><s>{'a' * 10_000}</s>{'<i/>' * 300}</r>",
            1 << 20,
            id="text",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:copy-of select="//e"/></xsl:template>',
            f"<r>{'<e>' * 300}{'</e>' * 300}</r>",
            1 << 20,
            id="copies",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v"><xsl:for-each select="r/i"><xsl:for-each select="/r/i">'
            '<x/></xsl:for-each></xsl:for-each></xsl:variable><xsl:copy-of select="$v"/></xsl:template>',
            f"<r>{'<i/>' * 45}</r>",
            300_000,
            id="fragment-copy",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:variable name="v"><xsl:for-each select="r/i"><xsl:for-each select="/r/i">'
            f'<n:{"a" * 1000} xmlns:n="urn:n"/></xsl:for-each></xsl:for-each></xsl:variable>'
            '<xsl:copy-of select="$v"/></xsl:template>',
            f"<r>{'<i/>' * 10}</r>",
            200_000,
            id="small-fragment-long-names",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:call-template name="t"><xsl:with-param name="n" select="100"/>'
            '</xsl:call-template></xsl:template><xsl:template name="t"><xsl:param name="n"/>'
            f'<xsl:variable name="v"><xsl:text>{"a" * 10_000}</xsl:text></xsl:variable><xsl:value-of select="$n"/>'
            '<xsl:if test="$n &gt; 0"><xsl:call-template name="t"><xsl:with-param name="n" select="$n - 1"/>'
            "</xsl:call-template></xsl:if></xsl:template>",
            "<r/>",
            1 << 20,
            id="held-fragment-strings",
        ),
        pytest.param(
            '<xsl:template match="/"><xsl:call-template name="t"><xsl:with-param name="p">'
            f"<xsl:text>{'a' * 100_000}</xsl:text></xsl:with-param></xsl:call-template></xsl:template>"
            '<xsl:template name="t"><xsl:param name="p"/><xsl:value-of select="string-length($p)"/></xsl:template>',
            "<r/>",
            600_000,
            id="passed-fragment-string",
        ),
    ],
)
def test_result_tree_memory_limit(
    xslt_result_tree_bytes: Callable[[int], None], body: str, source: str, allowance: int
) -> None:  # pragma: no cover  # C coverage builds only
    sheet = Transform(_sheet(body, method="xml"))
    document = parse_xml(source)
    assert sheet(document)
    xslt_result_tree_bytes(allowance)
    with pytest.raises(ValueError, match=r"^xslt: result tree exceeds the memory limit$"):
        sheet(document)


def test_result_tree_allowance_rejects_a_negative_size(
    xslt_result_tree_bytes: Callable[[int], None],
) -> None:  # pragma: no cover  # C coverage builds only
    with pytest.raises(OverflowError):
        xslt_result_tree_bytes(-1)


@pytest.mark.xdist_group("result-tree-memory")
@pytest.mark.skipif(sys.maxsize < 1 << 32, reason="a 32-bit process cannot address the full allowance")
def test_result_tree_memory_limit_at_full_size() -> None:
    # a 5,000-deep chain whose every element copy-of copies again: 12.5 million elements, 1.4 GB with their names
    source = parse_xml(f"<r>{'<e>' * 5000}{'</e>' * 5000}</r>")
    with pytest.raises(ValueError, match=r"^xslt: result tree exceeds the memory limit$"):
        Transform(_sheet('<xsl:template match="/"><xsl:copy-of select="//e"/></xsl:template>'))(source)


def test_result_tree_memory_limit_releases_fragments() -> None:
    # a hundred 4 MB fragments, each freed before the next is built
    source = parse_xml(f"<r><s>{'a' * 1_000_000}</s>{'<i/>' * 100}</r>")
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/i"><xsl:variable name="v"><xsl:value-of select="/r/s"/>'
        '</xsl:variable><xsl:value-of select="string-length($v)"/>,</xsl:for-each></xsl:template>'
    )
    assert Transform(_sheet(body))(source) == "1000000," * 100


_PIECES: Final[str] = '<xsl:for-each select="r/i"><xsl:value-of select="/r/s"/></xsl:for-each>'


@pytest.mark.usefixtures("xslt_result_tree_bytes")
@pytest.mark.parametrize(
    ("body", "items", "allowance", "share"),
    [
        pytest.param(f'<o><xsl:attribute name="a">{_PIECES}</xsl:attribute></o>', 6, 1, 0.5, id="attribute"),
        pytest.param(f"<xsl:comment>{_PIECES}</xsl:comment>", 6, 1, 0.5, id="comment"),
        pytest.param(
            f'<xsl:processing-instruction name="p">{_PIECES}</xsl:processing-instruction>', 6, 1, 0.5, id="pi"
        ),
        pytest.param(f'<o a="{"{/r/s}" * 10}"/>', 1, 1, 0.5, id="literal-attribute"),
        pytest.param(
            '<xsl:variable name="v"><w><xsl:for-each select="r/i"><xsl:for-each select="/r/i">'
            f'<n:{"a" * 1000} xmlns:n="urn:n"/></xsl:for-each></xsl:for-each></w></xsl:variable>'
            '<xsl:copy-of select="$v"/>',
            30,
            1 << 20,
            0.1,
            id="fragment-copy",
        ),
    ],
)
def test_result_tree_memory_limit_checks_before_building(
    peak_bytes: PeakBytes, body: str, items: int, allowance: int, share: float
) -> None:  # pragma: no cover  # C coverage builds only
    # the value, or the copy of a fragment whose names borrow the stylesheet's, would take the tree past its limit
    script = """
import sys
import tracemalloc
from turbohtml import _html, parse_xml
from turbohtml.transform import Transform

template, items, allowance = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
sheet = Transform(parse_xml(
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:output method="xml"/>'
    f'<xsl:template match="/">{template}</xsl:template></xsl:stylesheet>'
))
source = parse_xml("<r><s>" + "a" * 30_000 + "</s>" + "<i/>" * items + "</r>")
_html._coverage_xslt_result_tree_bytes(allowance)
tracemalloc.start()
try:
    sheet(source)
except ValueError as exc:
    assert str(exc) == "xslt: result tree exceeds the memory limit", exc
else:
    assert not allowance
print(tracemalloc.get_traced_memory()[1])
"""
    built = peak_bytes(script, (body, str(items), "0"))
    assert peak_bytes(script, (body, str(items), str(allowance))) < built * share


def test_result_tree_growth_counts_toward_operation_limit() -> None:
    # a few hundred instructions build 10 million characters, 40 MB that cost more than a million operations
    source = parse_xml(f"<r><s>{'a' * 100_000}</s>{'<i/>' * 100}</r>")
    body = (
        '<xsl:template match="/"><xsl:for-each select="r/i"><xsl:value-of select="/r/s"/></xsl:for-each></xsl:template>'
    )
    with pytest.raises(ValueError, match="exceeded the operation limit of 1000000"):
        Transform(_sheet(body), operation_limit=1_000_000)(source)
    assert len(Transform(_sheet(body))(source)) == 10_000_000


def test_value_of_run_appends_in_linear_time(work_steps: WorkSteps) -> None:
    sheet = Transform(
        _sheet(
            '<xsl:template match="/"><o><xsl:for-each select="r/i"><xsl:value-of select="."/></xsl:for-each></o>'
            "</xsl:template>",
            method="xml",
        )
    )

    def build(size: int) -> Callable[[], object]:
        return partial(sheet, parse_xml(f"<r>{'<i>ab</i>' * size}</r>"))

    assert build(3)() == "<o>ababab</o>"
    work_steps.assert_linear(build, (2000, 8000))


def test_transform_source_prefix_lookup_scales_with_prefixes_and_depth(work_steps: WorkSteps) -> None:
    sheet = Transform(
        _sheet(
            '<xsl:template match="/"><xsl:apply-templates select="//@*"/></xsl:template>'
            '<xsl:template match="@p:id">x</xsl:template><xsl:template match="@*"/>',
            declare='xmlns:p="urn:x"',
        )
    )

    def build(size: int) -> Callable[[], object]:
        declarations = " ".join(f'xmlns:q{index}="urn:x"' for index in range(size))
        leaves = "".join(f'<leaf q{index}:id="1"/>' for index in range(size))
        return partial(sheet, parse_xml(f"<root {declarations}>{'<n>' * size}{leaves}{'</n>' * size}</root>"))

    assert build(100)() == "x" * 100
    work_steps.assert_linear(build, (100, 400))


def test_deep_prefixed_attribute_pattern_reads_redeclared_namespace() -> None:
    source = (
        f'<r xmlns:p="urn:a" p:name="outer"><n xmlns:p="urn:b">{"<n>" * 200}<i p:name="inner"/>{"</n>" * 200}'
        '</n><i p:name="outer"/></r>'
    )
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//@*"/></xsl:template>'
        '<xsl:template match="@q:name">matched</xsl:template><xsl:template match="@*"/>'
    )
    assert Transform(_sheet(body, declare='xmlns:q="urn:b"'))(parse_xml(source)) == "matched"


def test_nested_prefix_restoration_keeps_inner_and_outer_attribute_patterns() -> None:
    nested = "".join(f'<n xmlns:p="urn:{index}">' for index in range(20))
    source = (
        f'<r xmlns:p="urn:a">{nested}{"<m>" * 200}<i p:name="inner"/>{"</m>" * 200}{"</n>" * 20}<i p:name="outer"/></r>'
    )
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//@*"/></xsl:template>'
        '<xsl:template match="@q:name">inner</xsl:template>'
        '<xsl:template match="@s:name">outer</xsl:template><xsl:template match="@*"/>'
    )
    sheet = _sheet(body, declare='xmlns:q="urn:19" xmlns:s="urn:a"')
    assert Transform(sheet)(parse_xml(source)) == "innerouter"


def test_copy_shadowed_namespace_prefixes_stays_linear(work_steps: WorkSteps) -> None:
    sheet = Transform(
        _sheet('<xsl:template match="/"><items><xsl:copy-of select="//i"/></items></xsl:template>', method="xml")
    )

    def build(size: int) -> Callable[[], str]:
        declarations = " ".join(f'xmlns:{name}="u"' for name in "pqrst")
        return partial(sheet, parse_xml(f"{f'<a {declarations}>' * size}<x>{'<i/>' * (size * 16)}</x>{'</a>' * size}"))

    assert build(40)().count("<i ") == 640
    work_steps.assert_linear(build, (372, 744))


def test_copy_namespace_scope_cache_changes_with_source_parent() -> None:
    body = '<xsl:template match="/"><out><xsl:copy-of select="//item"/></out></xsl:template>'
    source = '<r><a xmlns:p="urn:one"><item/></a><b xmlns:p="urn:two"><item/></b></r>'
    assert _run(source, body, method="xml") == ('<out><item xmlns:p="urn:one"/><item xmlns:p="urn:two"/></out>')


_SVG_URI: Final[str] = "http://www.w3.org/2000/svg"
_MATHML_URI: Final[str] = "http://www.w3.org/1998/Math/MathML"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            f'<xsl:element name="x" namespace="{_MATHML_URI}"><xsl:copy-of select="/*"/></xsl:element>',
            f'<x xmlns="{_MATHML_URI}"><span xmlns="{_SVG_URI}"/></x>',
            id="copy-of-svg-below-mathml-element",
        ),
        pytest.param(
            f'<e xmlns="urn:a"><xsl:element name="x" namespace="{_SVG_URI}"><f xmlns="{_SVG_URI}"/></xsl:element></e>',
            f'<e xmlns="urn:a"><x xmlns="{_SVG_URI}"><f/></x></e>',
            id="literal-redeclares-element-namespace",
        ),
        pytest.param(
            f'<math xmlns="{_MATHML_URI}"><xsl:element name="svg" namespace="{_SVG_URI}"><g/></xsl:element></math>',
            f'<math xmlns="{_MATHML_URI}"><svg xmlns="{_SVG_URI}"><g xmlns="{_MATHML_URI}"/></svg></math>',
            id="literal-keeps-stylesheet-default",
        ),
        pytest.param(
            f'<xsl:element name="s:x" namespace="{_SVG_URI}"><y/></xsl:element>',
            f'<s:x xmlns:s="{_SVG_URI}"><y/></s:x>',
            id="prefixed-element-binds-no-default",
        ),
    ],
)
def test_transform_xml_keeps_namespace_below_foreign_element(body: str, expected: str) -> None:
    result = _run(f'<span xmlns="{_SVG_URI}"/>', f'<xsl:template match="/">{body}</xsl:template>', method="xml")
    assert result == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            """<out xmlns="urn:o"><xsl:copy-of select="//*[local-name()='svg']"/>t</out>""",
            f'<out xmlns="urn:o"><svg xmlns="{_SVG_URI}">{"<g>" * 19}<g/>{"</g>" * 19}<foreignObject>'
            f'<p xmlns="{_XHTML}"/><math xmlns="{_MATHML_URI}"><mi/></math></foreignObject></svg>t</out>',
            id="copy-of",
        ),
        pytest.param(
            """<xsl:for-each select="//*[local-name()='svg']"><xsl:copy><k xmlns="urn:o"/></xsl:copy></xsl:for-each>""",
            f'<svg xmlns="{_SVG_URI}"><k xmlns="urn:o"/></svg>',
            id="copy-with-literal",
        ),
    ],
)
def test_transform_xml_declares_namespaces_of_html_parsed_copy(body: str, expected: str) -> None:
    page = turbohtml.parse(
        f"<svg>{'<g>' * 20}{'</g>' * 20}<foreignObject><p></p><math><mi></mi></math></foreignObject></svg>"
    )
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="xml")
    assert Transform(sheet)(page) == expected


_COPY_XMLNS: Final[str] = '<xsl:copy-of select="//x/@*"/>'


@pytest.mark.parametrize("method", ["xml", ""])
@pytest.mark.parametrize(
    ("declare", "body", "expected"),
    [
        pytest.param(
            f'xmlns="{_SVG_URI}"',
            f'<xsl:template match="/"><e><svg>{_COPY_XMLNS}t</svg></e></xsl:template>',
            f'<e xmlns="{_SVG_URI}"><svg k="1">t</svg></e>',
            id="svg-literal",
        ),
        pytest.param(
            f'xmlns="{_SVG_URI}"',
            f'<xsl:template match="/"><e><svg>{_COPY_XMLNS}<g/></svg></e></xsl:template>',
            f'<e xmlns="{_SVG_URI}"><svg k="1"><g/></svg></e>',
            id="svg-literal-child",
        ),
        pytest.param(
            f'xmlns="{_MATHML_URI}"',
            f'<xsl:template match="/"><e><math>{_COPY_XMLNS}<mi/></math></e></xsl:template>',
            f'<e xmlns="{_MATHML_URI}"><math k="1"><mi/></math></e>',
            id="mathml-literal-child",
        ),
        pytest.param(
            f'xmlns="{_SVG_URI}"',
            f'<xsl:template match="/"><svg>{_COPY_XMLNS}<g/></svg></xsl:template>',
            f'<svg xmlns="{_SVG_URI}" k="1"><g/></svg>',
            id="svg-document-element",
        ),
        pytest.param(
            "",
            f'<xsl:template match="/"><e><f>{_COPY_XMLNS}<g/></f></e></xsl:template>',
            '<e><f k="1"><g/></f></e>',
            id="no-namespace-literal",
        ),
        pytest.param(
            "",
            f'<xsl:template match="/"><e><f>{_COPY_XMLNS}<h xmlns="urn:p"/></f></e></xsl:template>',
            '<e><f k="1"><h xmlns="urn:p"/></f></e>',
            id="child-declares-copied-uri",
        ),
        pytest.param(
            "",
            f'<xsl:template match="/"><e><xsl:element name="svg" namespace="{_SVG_URI}">{_COPY_XMLNS}<g/>'
            "</xsl:element></e></xsl:template>",
            f'<e><svg xmlns="{_SVG_URI}" k="1"><g xmlns=""/></svg></e>',
            id="svg-element-instruction",
        ),
        pytest.param(
            "",
            f'<xsl:template match="/"><e><xsl:element name="f">{_COPY_XMLNS}<g/></xsl:element></e></xsl:template>',
            '<e><f k="1"><g/></f></e>',
            id="no-namespace-element-instruction",
        ),
        pytest.param(
            "",
            '<xsl:template match="/"><e><xsl:for-each select="//*[local-name()=\'circle\']"><xsl:copy>'
            f"{_COPY_XMLNS}<g/></xsl:copy></xsl:for-each></e></xsl:template>",
            f'<e><circle k="1" xmlns="{_SVG_URI}"><g xmlns=""/></circle></e>',
            id="svg-copy",
        ),
        pytest.param(
            f'xmlns="{_SVG_URI}"',
            f'<xsl:template match="/"><e><xsl:variable name="v"><svg>{_COPY_XMLNS}<g/></svg></xsl:variable>'
            '<xsl:copy-of select="$v"/></e></xsl:template>',
            f'<e xmlns="{_SVG_URI}"><svg xmlns="{_SVG_URI}" k="1"><g/></svg></e>',
            id="svg-variable-in-result",
        ),
        pytest.param(
            f'xmlns="{_SVG_URI}"',
            f'<xsl:variable name="v"><svg>{_COPY_XMLNS}t</svg></xsl:variable>'
            '<xsl:template match="/"><e><xsl:copy-of select="$v"/></e></xsl:template>',
            f'<e xmlns="{_SVG_URI}"><svg xmlns="{_SVG_URI}" k="1">t</svg></e>',
            id="svg-variable-before-result",
        ),
        pytest.param(
            "",
            f'<xsl:variable name="v"><g><f>{_COPY_XMLNS}<c/></f></g></xsl:variable>'
            '<xsl:template match="/"><e><xsl:copy-of select="$v"/></e></xsl:template>',
            '<e><g><f k="1"><c/></f></g></e>',
            id="no-namespace-variable-before-result",
        ),
    ],
)
def test_transform_copied_xmlns_keeps_element_namespace(declare: str, body: str, expected: str, method: str) -> None:
    # an HTML parse keeps xmlns as an ordinary attribute: copied, it declares nothing, and XML output cannot write it
    page = turbohtml.parse('<x xmlns="urn:p" k="1"></x><svg><circle r="1"></circle></svg>')
    assert _CANON_PATTERN.sub("", Transform(_sheet(body, method=method, declare=declare))(page)) == expected


@pytest.mark.parametrize(
    ("method", "body", "expected"),
    [
        pytest.param(
            "",
            f'<xsl:template match="/"><html>{_COPY_XMLNS}<body/></html></xsl:template>',
            '<html xmlns="urn:p" k="1"><body></body></html>',
            id="document-element-keeps-html-method",
        ),
        pytest.param(
            "",
            f'<xsl:variable name="v"><f>{_COPY_XMLNS}<g/></f></xsl:variable>'
            '<xsl:template match="/"><html><xsl:copy-of select="$v"/></html></xsl:template>',
            '<html><f xmlns="urn:p" k="1"><g></g></f></html>',
            id="variable-before-html-result",
        ),
        pytest.param(
            "html",
            f'<xsl:template match="/"><html><f>{_COPY_XMLNS}</f></html></xsl:template>',
            '<html><f xmlns="urn:p" k="1"></f></html>',
            id="html-method",
        ),
        pytest.param(
            "html",
            '<xsl:template match="/"><html><xsl:copy-of select="//x"/></html></xsl:template>',
            '<html><x xmlns="urn:p" k="1"></x></html>',
            id="html-method-deep-copy",
        ),
        pytest.param(
            "",
            '<xsl:template match="/"><html><xsl:copy-of select="//x"/></html></xsl:template>',
            '<html><x xmlns="urn:p" k="1"></x></html>',
            id="deep-copy-before-html-method",
        ),
    ],
)
def test_transform_copied_xmlns_stays_an_html_attribute(method: str, body: str, expected: str) -> None:
    page = turbohtml.parse('<x xmlns="urn:p" k="1"></x>')
    assert Transform(_sheet(body, method=method))(page) == expected


@pytest.mark.parametrize("method", ["xml", ""])
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<e><xsl:copy-of select="//x"/></e>',
            '<e><x k="1" xmlns="http://www.w3.org/1999/xhtml"><y>t</y></x></e>',
            id="deep-copy",
        ),
        pytest.param(
            '<e><xsl:for-each select="//x"><xsl:copy><xsl:copy-of select="@*|node()"/></xsl:copy></xsl:for-each></e>',
            '<e><x k="1" xmlns="http://www.w3.org/1999/xhtml"><y>t</y></x></e>',
            id="shallow-copy",
        ),
        pytest.param(
            '<e><xsl:copy-of select="//y"/></e>',
            '<e><y xmlns="http://www.w3.org/1999/xhtml">t</y></e>',
            id="ancestor-attribute",
        ),
        pytest.param(
            '<e xmlns="urn:d"><xsl:copy-of select="//y"/></e>',
            '<e xmlns="urn:d"><y xmlns="http://www.w3.org/1999/xhtml">t</y></e>',
            id="deep-copy-under-default",
        ),
        pytest.param(
            '<e xmlns="urn:d"><xsl:for-each select="//y"><xsl:copy/></xsl:for-each></e>',
            '<e xmlns="urn:d"><y xmlns="http://www.w3.org/1999/xhtml"/></e>',
            id="shallow-copy-under-default",
        ),
        pytest.param(
            '<xsl:copy-of select="/"/>',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head/><body><x k="1"><y>t</y></x></body></html>',
            id="document",
        ),
    ],
)
def test_transform_copied_html_element_keeps_no_namespace(body: str, expected: str, method: str) -> None:
    # the HTML parse leaves x and y in no namespace: its xmlns attribute declares nothing for their copies either
    page = turbohtml.parse('<x xmlns="urn:p" k="1"><y>t</y></x>')
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method=method)
    assert _CANON_PATTERN.sub("", Transform(sheet)(page)) == expected


@pytest.mark.parametrize("method", ["html", ""])
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(f"<svg>{_COPY_XMLNS}t</svg>", '<svg k="1">t</svg>', id="svg-literal"),
        pytest.param(f"<math>{_COPY_XMLNS}t</math>", '<math k="1">t</math>', id="mathml-literal"),
        pytest.param(
            f'<s:svg xmlns:s="{_SVG_URI}">{_COPY_XMLNS}t</s:svg>',
            f'<s:svg xmlns:s="{_SVG_URI}" k="1">t</s:svg>',
            id="prefixed-svg-literal",
        ),
        pytest.param(f"<svg><g>{_COPY_XMLNS}</g></svg>", '<svg><g k="1"></g></svg>', id="in-svg-literal"),
        pytest.param(
            f'<f xmlns="urn:o"><g>{_COPY_XMLNS}</g></f>',
            '<f xmlns="urn:o"><g k="1"></g></f>',
            id="in-namespaced-literal",
        ),
        pytest.param(
            '<f xmlns="urn:o"><xsl:copy-of select="//x"/></f>',
            '<f xmlns="urn:o"><x k="1" xmlns=""></x></f>',
            id="deep-copy-in-namespaced-literal",
        ),
        pytest.param('<xsl:copy-of select="//svg"/>', "<svg></svg>", id="deep-copy-of-svg"),
    ],
)
def test_transform_html_method_drops_copied_xmlns_off_html_elements(body: str, expected: str, method: str) -> None:
    # an HTML parser puts svg and math in their own namespaces, and an XML reader takes xmlns as a declaration
    page = turbohtml.parse('<x xmlns="urn:p" k="1"></x><svg xmlns="urn:e"></svg>')
    sheet = _sheet(f'<xsl:template match="/"><html>{body}</html></xsl:template>', method=method)
    assert Transform(sheet)(page) == f"<html>{expected}</html>"


@pytest.mark.parametrize(
    ("page", "body", "expected"),
    [
        pytest.param(
            f'<div xmlns="{_XHTML}"><p xmlns="urn:p">t</p></div>',
            '<xsl:copy-of select="//body/*"/>',
            f'<div xmlns="{_XHTML}"><p xmlns="urn:p">t</p></div>',
            id="xmlns-under-xhtml-xmlns",
        ),
        pytest.param(
            '<div xmlns:foo="urn:f" k="1"><svg xmlns:bar="urn:b" j="2"></svg></div>',
            '<xsl:copy-of select="//body/*"/>',
            '<div xmlns:foo="urn:f" k="1"><svg j="2"></svg></div>',
            id="prefixed-xmlns-on-html-element-only",
        ),
        pytest.param(
            '<svg foo:x="1" k="2"></svg>',
            '<svg><xsl:copy-of select="//svg/@*"/></svg>',
            '<svg foo:x="1" k="2"></svg>',
            id="unbound-prefix-on-svg",
        ),
    ],
)
def test_transform_html_method_copies_html_attributes_as_parsed(page: str, body: str, expected: str) -> None:
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="html")
    assert Transform(sheet)(turbohtml.parse(page)) == expected


@pytest.mark.parametrize(
    "copy",
    [
        pytest.param('<xsl:copy-of select="//p | //g"/>', id="deep"),
        pytest.param('<xsl:for-each select="//p | //g"><xsl:copy/></xsl:for-each>', id="shallow"),
    ],
)
@pytest.mark.parametrize(
    ("method", "expected"),
    [
        pytest.param("xml", f'<o><p xmlns="{_XHTML}"/><g xmlns="{_SVG_URI}"/></o>', id="xml"),
        pytest.param("html", "<o><p></p><g></g></o>", id="html"),
    ],
)
def test_transform_copy_takes_no_namespace_from_html_ancestors(copy: str, method: str, expected: str) -> None:
    # an HTML parse gives its elements the xml namespace node and the default one of their own namespace: an
    # ancestor's xmlns:* attribute declares nothing
    page = turbohtml.parse('<div xmlns:foo="urn:f"><p></p></div><svg xmlns:bar="urn:b" xmlns:xlink="urn:o"><g/></svg>')
    sheet = _sheet(f'<xsl:template match="/"><o>{copy}</o></xsl:template>', method=method)
    assert Transform(sheet)(page) == expected


@pytest.mark.parametrize(
    ("method", "expected"),
    [pytest.param("xml", f'<p xmlns="{_XHTML}"/>', id="xml"), pytest.param("html", "<p></p>", id="html")],
)
def test_transform_copy_of_html_element_takes_its_default_namespace_node_once(method: str, expected: str) -> None:
    # the copy already has the XHTML default namespace node the source element holds, so copying it changes nothing
    body = '<xsl:for-each select="//p"><xsl:copy><xsl:copy-of select="namespace::*"/></xsl:copy></xsl:for-each>'
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method=method)
    assert Transform(sheet)(turbohtml.parse("<p></p>")) == expected


def test_transform_copy_of_html_element_refuses_a_foreign_default_namespace_node() -> None:
    body = (
        '<xsl:for-each select="//p"><xsl:copy><xsl:copy-of select="//*[local-name() = \'svg\']/namespace::*"/>'
        "</xsl:copy></xsl:for-each>"
    )
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="xml")
    with pytest.raises(ValueError, match="default namespace node binds another namespace than the element has"):
        Transform(sheet)(turbohtml.parse("<p></p><svg></svg>"))


def test_transform_literal_inside_copy_of_html_element_keeps_only_a_default_it_changes() -> None:
    # the copy declares XHTML only once the output method is known, so a literal declaring it again drops the repeat
    body = (
        f'<xsl:for-each select="//div"><xsl:copy><p xmlns="{_XHTML}">x</p><q xmlns="urn:q"/></xsl:copy></xsl:for-each>'
    )
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="xml")
    assert Transform(sheet)(turbohtml.parse("<div></div>")) == f'<div xmlns="{_XHTML}"><p>x</p><q xmlns="urn:q"/></div>'


_XLINK_URI: Final[str] = "http://www.w3.org/1999/xlink"
_PLAIN_XLINK: Final[str] = '<svg><g xlink:href="#a" k="1">t</g></svg><p>q</p>'
_OTHER_XLINK: Final[str] = '<svg xmlns:xlink="urn:o"><g xlink:href="#a" k="1">t</g></svg>'
_XLINK_DECLARED: Final[str] = f'<svg xmlns:xlink="{_XLINK_URI}"><g xlink:href="#a" k="1">t</g></svg>'
_COPY_K: Final[str] = '<xsl:for-each select="//*[@k]"><xsl:copy><xsl:copy-of select="@*"/></xsl:copy></xsl:for-each>'


@pytest.mark.parametrize(
    ("source", "body", "expected"),
    [
        pytest.param(
            _PLAIN_XLINK,
            '<xlink:out xmlns:xlink="urn:2"><xsl:copy-of select="//*[@k]/@*"/></xlink:out>',
            f'<xlink:out xmlns:xlink="urn:2" xmlns:ns_1="{_XLINK_URI}" ns_1:href="#a" k="1"/>',
            id="attribute-under-other-binding",
        ),
        pytest.param(
            _OTHER_XLINK,
            '<xlink:out xmlns:xlink="urn:2"><xsl:copy-of select="//*[@k]/@*"/></xlink:out>',
            f'<xlink:out xmlns:xlink="urn:2" xmlns:ns_1="{_XLINK_URI}" ns_1:href="#a" k="1"/>',
            id="source-binds-other-uri",
        ),
        pytest.param(
            _OTHER_XLINK,
            '<e><xsl:copy-of select="//*[@k]/@*"/></e>',
            f'<e xmlns:xlink="{_XLINK_URI}" xlink:href="#a" k="1"/>',
            id="attribute-unbound",
        ),
        pytest.param(
            _XLINK_DECLARED,
            '<e><xsl:copy-of select="//*[@k]/@*"/></e>',
            f'<e xmlns:xlink="{_XLINK_URI}" xlink:href="#a" k="1"/>',
            id="source-declares-xlink",
        ),
        pytest.param(
            _OTHER_XLINK,
            f"<e>{_COPY_K}</e>",
            f'<e><g xmlns:xlink="{_XLINK_URI}" xlink:href="#a" k="1" xmlns="{_SVG_URI}"/></e>',
            id="shallow-copy",
        ),
        pytest.param(
            _XLINK_DECLARED,
            f"<e>{_COPY_K}</e>",
            f'<e><g xmlns:xlink="{_XLINK_URI}" xlink:href="#a" k="1" xmlns="{_SVG_URI}"/></e>',
            id="shallow-copy-declared",
        ),
        pytest.param(
            _OTHER_XLINK,
            '<xsl:copy-of select="//svg"/>',
            f'<svg xmlns="{_SVG_URI}"><g xmlns:xlink="{_XLINK_URI}" xlink:href="#a" k="1">t</g></svg>',
            id="deep-copy",
        ),
        pytest.param(
            _XLINK_DECLARED,
            '<xsl:copy-of select="//svg"/>',
            f'<svg xmlns="{_SVG_URI}"><g xmlns:xlink="{_XLINK_URI}" xlink:href="#a" k="1">t</g></svg>',
            id="deep-copy-declared",
        ),
        pytest.param(
            _PLAIN_XLINK,
            '<xlink:out xmlns:xlink="urn:2"><xsl:copy-of select="//body"/></xlink:out>',
            f'<xlink:out xmlns:xlink="urn:2"><body xmlns="{_XHTML}"><svg xmlns="{_SVG_URI}"><g xlink:href="#a" k="1"'
            f' xmlns:xlink="{_XLINK_URI}">t</g></svg><p>q</p></body></xlink:out>',
            id="deep-copy-under-other-binding",
        ),
        pytest.param(
            _PLAIN_XLINK,
            f'<e xmlns:xlink="{_XLINK_URI}"><xsl:copy-of select="//svg"/></e>',
            f'<e xmlns:xlink="{_XLINK_URI}"><svg xmlns="{_SVG_URI}"><g xlink:href="#a" k="1">t</g></svg></e>',
            id="deep-copy-under-xlink",
        ),
        pytest.param(
            '<svg xml:lang="en"><g xlink:href="#a" k="1">t</g></svg>',
            '<xlink:out xmlns:xlink="urn:2"><xsl:copy-of select="//svg"/></xlink:out>',
            f'<xlink:out xmlns:xlink="urn:2"><svg xml:lang="en" xmlns="{_SVG_URI}"><g xlink:href="#a" k="1"'
            f' xmlns:xlink="{_XLINK_URI}">t</g></svg></xlink:out>',
            id="deep-copy-beside-xml-lang",
        ),
        pytest.param(
            '<svg viewBox="0 0 1 1"><g xlink:href="#a" k="1">t</g></svg>',
            '<xlink:out xmlns:xlink="urn:2"><xsl:copy-of select="//svg"/></xlink:out>',
            f'<xlink:out xmlns:xlink="urn:2"><svg viewBox="0 0 1 1" xmlns="{_SVG_URI}"><g xlink:href="#a" k="1"'
            f' xmlns:xlink="{_XLINK_URI}">t</g></svg></xlink:out>',
            id="deep-copy-beside-plain-attribute",
        ),
    ],
)
def test_transform_copied_foreign_xlink_attribute_stays_in_xlink(source: str, body: str, expected: str) -> None:
    # HTML "adjust foreign attributes" puts xlink:href on an SVG element in XLink, whatever xmlns:xlink says
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="xml")
    assert Transform(sheet)(turbohtml.parse(source)) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            '<xsl:for-each select="//p"><xsl:copy/></xsl:for-each>', '<p xmlns:h="urn:r"/>', id="namespace-nodes"
        ),
        pytest.param(
            '<xsl:for-each select="//p"><o><xsl:copy-of select="@*"/></o></xsl:for-each>',
            '<o xmlns:u="urn:r"{attributes}/>',
            id="attributes",
        ),
        pytest.param(
            '<xsl:apply-templates select="//p/*/@*"/></xsl:template><xsl:template match="@u:a"><hit/>',
            '<hit xmlns:u="urn:r"/>',
            id="pattern-under-the-element",
        ),
    ],
)
@pytest.mark.parametrize("width", [pytest.param(0, id="climbed"), pytest.param(200, id="indexed")])
def test_transform_xmlns_attribute_of_a_moved_html_element_declares_nothing(
    body: str, expected: str, width: int
) -> None:
    # the HTML parser fixed the namespaces of the element it made, so in the XML document it moves into its xmlns:h
    # attribute is an attribute in no namespace, which binds no prefix for itself or for an XML element below it
    page = turbohtml.parse_xml('<r xmlns:h="urn:r"><h:x h:a="1"/></r>')
    root = page.find("r")
    attributes = "".join(f' a{index}="1"' for index in range(width))
    moved = turbohtml.parse(f'<p xmlns:h="urn:p"{attributes}></p>').find("p")
    assert root is not None
    assert moved is not None
    root.append(moved)
    moved.append(root.children[0])
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="xml", declare='xmlns:u="urn:r"')
    assert Transform(sheet)(page) == expected.format(attributes=attributes)


def test_transform_html_output_keeps_the_xmlns_attribute_of_a_moved_html_element() -> None:
    # the HTML output method writes an attribute in no namespace by its name, as from an HTML parse
    page = turbohtml.parse_xml("<r/>")
    moved = turbohtml.parse('<p xmlns:h="urn:p"></p>').find("p")
    assert page.root is not None
    assert moved is not None
    page.root.append(moved)
    sheet = _sheet('<xsl:template match="/"><o><xsl:copy-of select="//p/@*"/></o></xsl:template>', method="html")
    assert Transform(sheet)(page) == '<o xmlns:h="urn:p"></o>'


@pytest.mark.parametrize(
    ("holder", "body", "expected"),
    [
        pytest.param(
            "<r/>",
            '<o><xsl:copy-of select="//svg/@*"/></o>',
            f'<o xmlns:xlink="{_XLINK_URI}" xlink:href="#a"/>',
            id="attribute",
        ),
        pytest.param(
            "<r/>",
            '<o><xsl:copy-of select="//svg/@*"/><xsl:copy-of select="//svg/@*"/></o>',
            f'<o xmlns:xlink="{_XLINK_URI}" xlink:href="#a"/>',
            id="attribute-twice",
        ),
        pytest.param(
            "<r/>",
            '<o xmlns:xlink="urn:other"><xsl:copy-of select="//svg/@*"/></o>',
            f'<o xmlns:xlink="urn:other" xmlns:ns_1="{_XLINK_URI}" ns_1:href="#a"/>',
            id="attribute-under-other-binding",
        ),
        pytest.param(
            '<r xmlns:xlink="urn:o"/>',
            '<xsl:copy-of select="/"/>',
            f'<r xmlns:xlink="urn:o"><svg xlink:href="#a" xmlns:xlink="{_XLINK_URI}" xmlns="{_SVG_URI}"/></r>',
            id="deep-copy-under-holder-binding",
        ),
        pytest.param(
            '<r xmlns:xlink="urn:o"/>',
            '<xsl:apply-templates/></xsl:template><xsl:template match="@*|node()">'
            '<xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy>',
            f'<r xmlns:xlink="urn:o"><svg xmlns:ns_1="{_XLINK_URI}" ns_1:href="#a" xmlns="{_SVG_URI}"/></r>',
            id="identity-under-holder-binding",
        ),
    ],
)
def test_transform_copied_xlink_attribute_of_a_moved_svg_stays_in_xlink(holder: str, body: str, expected: str) -> None:
    # HTML "adjust foreign attributes" put xlink:href in XLink, which the attribute keeps in the XML document the SVG
    # element moves into, whatever binds xlink there; the element's own xmlns:xlink declares nothing
    page = turbohtml.parse_xml(holder)
    root = page.find("r")
    svg = turbohtml.parse('<svg xmlns:xlink="urn:o" xlink:href="#a"></svg>').find("svg")
    assert root is not None
    assert svg is not None
    root.append(svg)
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="xml")
    assert Transform(sheet)(page) == expected


def test_transform_copied_xml_attribute_with_undeclared_prefix_is_left_out() -> None:
    # only an edit puts a prefix no declaration binds on an XML document's attribute: XML output has no spelling for it
    page = turbohtml.parse_xml("<bag/>")
    bag = page.find("bag")
    assert bag is not None
    bag.attrs["q:x"] = "1"
    sheet = _sheet('<xsl:template match="/"><o><xsl:copy-of select="//bag/@*"/></o></xsl:template>', method="xml")
    assert Transform(sheet)(page) == "<o/>"


@pytest.mark.parametrize(
    ("method", "expected"),
    [pytest.param("xml", "<o><z/></o>", id="xml"), pytest.param("html", "<o><q:y><z></z></q:y></o>", id="html")],
)
def test_transform_copied_xml_element_with_undeclared_prefix(method: str, expected: str) -> None:
    # XML output leaves the element out and keeps its content, as it does for an element name that is not a QName
    page = turbohtml.parse_xml("<bag/>")
    child = turbohtml.Element("q:y")
    child.append(turbohtml.Element("z"))
    bag = page.find("bag")
    assert bag is not None
    bag.append(child)
    sheet = _sheet('<xsl:template match="/"><o><xsl:copy-of select="//bag/*"/></o></xsl:template>', method=method)
    assert Transform(sheet)(page) == expected


@pytest.mark.parametrize(
    "body",
    [
        pytest.param('<xsl:template match="/"><xsl:copy-of select="/html"/></xsl:template>', id="copy-of"),
        pytest.param(
            '<xsl:template match="@*|node()"><xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy>'
            "</xsl:template>",
            id="identity",
        ),
    ],
)
def test_transform_copied_html_document_element_defaults_to_xml_method(body: str) -> None:
    # XSLT 1.0 section 16 picks html only for an html document element in no namespace; the parser puts this one in
    # XHTML, and the xmlns attribute it holds names no namespace an XML reader could keep
    page = turbohtml.parse('<html xmlns="urn:p"><body><p>t</p></body></html>')
    expected = f'<?xml version="1.0"?>\n<html xmlns="{_XHTML}"><head/><body><p>t</p></body></html>'
    assert Transform(_sheet(body, method=""))(page) == expected


@pytest.mark.parametrize(
    ("method", "body", "expected"),
    [
        pytest.param(
            "html",
            '<xsl:template match="/"><xsl:copy-of select="/html"/></xsl:template>',
            '<html><head><meta charset="UTF-8"></head><body><p>t</p></body></html>',
            id="named",
        ),
        pytest.param(
            "",
            '<xsl:template match="/"><html><xsl:copy-of select="//p"/></html></xsl:template>',
            "<html><p>t</p></html>",
            id="literal-in-no-namespace",
        ),
    ],
)
def test_transform_html_document_element_writes_html_when_named_or_in_no_namespace(
    method: str, body: str, expected: str
) -> None:
    assert Transform(_sheet(body, method=method))(turbohtml.parse("<p>t</p>")) == expected


_FOREIGN_PAGE: Final[str] = '<svg><circle r="1"></circle></svg><math><mi>x</mi></math>'
_FOREIGN_XML: Final[str] = f'<svg xmlns="{_SVG_URI}"><circle r="1"/></svg><math xmlns="{_MATHML_URI}"><mi>x</mi></math>'


@pytest.mark.parametrize(
    ("page", "select", "expected"),
    [
        pytest.param(
            f"<template>{_FOREIGN_PAGE}</template>",
            "//template",
            f'<r><template xmlns="{_XHTML}">{_FOREIGN_XML}</template></r>',
            id="template-content",
        ),
        pytest.param(
            _FOREIGN_PAGE,
            "/",
            f'<r><html xmlns="{_XHTML}"><head/><body>{_FOREIGN_XML}</body></html></r>',
            id="document",
        ),
    ],
)
def test_transform_copied_foreign_elements_keep_their_namespace(page: str, select: str, expected: str) -> None:
    # the parser puts svg and math in SVG and MathML wherever they sit, also in a template's content
    sheet = _sheet(f'<xsl:template match="/"><r><xsl:copy-of select="{select}"/></r></xsl:template>', method="xml")
    assert Transform(sheet)(turbohtml.parse(page)) == expected


_COLON_PAGE: Final[str] = '<div xmlns:p="urn:evil" p:x="1" k="2"><p:bar j="3">b</p:bar><e:f></e:f></div>'


@pytest.mark.parametrize(
    ("method", "body", "expected"),
    [
        pytest.param(
            "xml",
            '<r xmlns:p="urn:lit"><xsl:copy-of select="//div"/></r>',
            '<r xmlns:p="urn:lit"><div k="2" xmlns="http://www.w3.org/1999/xhtml">b</div></r>',
            id="xml-deep",
        ),
        pytest.param(
            "xml",
            '<r xmlns:p="urn:lit"><xsl:apply-templates select="//div"/></r>',
            '<r xmlns:p="urn:lit"><div k="2" xmlns="http://www.w3.org/1999/xhtml">b</div></r>',
            id="xml-identity",
        ),
        pytest.param(
            "xml",
            '<r xmlns:p="urn:lit"><xsl:copy-of select="//div/@*"/><xsl:copy-of select="//body/*/*"/></r>',
            '<r xmlns:p="urn:lit" k="2">b</r>',
            id="xml-attributes-and-colon-named-top",
        ),
        pytest.param(
            "",
            '<xsl:copy-of select="//div"/>',
            '<?xml version="1.0"?>\n<div k="2" xmlns="http://www.w3.org/1999/xhtml">b</div>',
            id="default-method-settles-xml",
        ),
        pytest.param(
            "",
            '<xsl:variable name="v"><xsl:copy-of select="//div"/><xsl:apply-templates select="//div"/></xsl:variable>'
            '<html><xsl:copy-of select="$v"/></html>',
            f"<html>{_COLON_PAGE}{_COLON_PAGE}</html>",
            id="default-method-settles-html",
        ),
        pytest.param(
            "html",
            '<r xmlns:p="urn:lit"><xsl:copy-of select="//div"/></r>',
            f'<r xmlns:p="urn:lit">{_COLON_PAGE}</r>',
            id="html-deep",
        ),
        pytest.param(
            "html",
            '<r xmlns:p="urn:lit"><xsl:apply-templates select="//div"/></r>',
            f'<r xmlns:p="urn:lit">{_COLON_PAGE}</r>',
            id="html-identity",
        ),
    ],
)
def test_transform_copied_html_names_with_a_colon_bind_nothing(method: str, body: str, expected: str) -> None:
    # the parser leaves p:bar and p:x in no namespace and declares nothing for xmlns:p: XML output has no spelling for
    # such a name and leaves the attribute out and the element's content in its place, as XSLT 1.0 sections 7.1.2 and
    # 7.1.3 recover from a name that is no QName, and the html method writes each as it was
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>{_IDENTITY}', method=method)
    assert Transform(sheet)(turbohtml.parse(_COLON_PAGE)) == expected


def test_transform_copied_html_names_with_a_colon_nest() -> None:
    sheet = _sheet('<xsl:template match="/"><r><xsl:copy-of select="//body/*"/></r></xsl:template>', method="xml")
    page = turbohtml.parse("<a:b><c:d><i>t</i></c:d>u<e:f></e:f></a:b>")
    assert Transform(sheet)(page) == '<r><i xmlns="http://www.w3.org/1999/xhtml">t</i>u</r>'


def test_transform_copied_html_name_with_a_colon_keeps_its_text_run_once() -> None:
    # adjacent text nodes, which only an edit leaves in an HTML parse, are one XPath text node, copied whole once
    sheet = _sheet('<xsl:template match="/"><r><xsl:copy-of select="//body/*"/></r></xsl:template>', method="xml")
    page = turbohtml.parse("<foo:bar>a<i>c</i></foo:bar>")
    page.select("body > *")[0].insert(1, Text("b"))
    assert Transform(sheet)(page) == '<r>ab<i xmlns="http://www.w3.org/1999/xhtml">c</i></r>'


_NAMES_PAGE: Final[str] = '<div class="c" ab="1" xmlnsq="2" xmlns="u" xmlns:p="v" p:x="3">t</div>'


@pytest.mark.parametrize(
    ("method", "select", "page", "expected"),
    [
        pytest.param(
            "xml",
            "//body/*",
            _NAMES_PAGE,
            '<r><div class="c" ab="1" xmlnsq="2" xmlns="http://www.w3.org/1999/xhtml">t</div></r>',
            id="xml-element",
        ),
        pytest.param("xml", "//div/@*", _NAMES_PAGE, '<r class="c" ab="1" xmlnsq="2"/>', id="xml-attributes"),
        pytest.param("html", "//body/*", _NAMES_PAGE, f"<r>{_NAMES_PAGE}</r>", id="html-element"),
        pytest.param(
            "html",
            "//div/@*",
            _NAMES_PAGE,
            '<r class="c" ab="1" xmlnsq="2" xmlns="u" xmlns:p="v" p:x="3"></r>',
            id="html-attributes",
        ),
        pytest.param("html", "//body/*", '<div class="c">t</div>', '<r><div class="c">t</div></r>', id="html-plain"),
        pytest.param(
            "xml",
            "//svg/@*",
            '<svg xml:lang="en" xml:space="preserve" xlink:href="#s"></svg>',
            '<r xmlns:xlink="http://www.w3.org/1999/xlink" xml:lang="en" xml:space="preserve" xlink:href="#s"/>',
            id="xml-adjusted",
        ),
        pytest.param(
            "html",
            "//svg/@*",
            '<svg xml:lang="en" xml:space="preserve" xlink:href="#s"></svg>',
            '<r xml:lang="en" xml:space="preserve" xlink:href="#s"></r>',
            id="html-adjusted",
        ),
    ],
)
def test_transform_copied_html_attribute_names(method: str, select: str, page: str, expected: str) -> None:
    # only a name the parser adjusts on a foreign element is in a namespace; xmlns and any other name with a colon
    # declare and bind nothing, so XML output leaves them out and the html method writes them on an HTML element
    sheet = _sheet(f'<xsl:template match="/"><r><xsl:copy-of select="{select}"/></r></xsl:template>', method=method)
    assert Transform(sheet)(turbohtml.parse(page)) == expected


@pytest.mark.parametrize(
    ("parent", "page", "expected"),
    [
        pytest.param("svg", '<div xmlns="urn:p" k="1"></div>', '<svg><div k="1"></div></svg>', id="under-svg"),
        pytest.param("math", '<div xmlns="urn:p" k="1"></div>', '<math><div k="1"></div></math>', id="under-math"),
        pytest.param(
            "r",
            '<svg><foreignObject><div xmlns="urn:p" k="1"></div></foreignObject></svg>',
            '<r><svg><foreignObject><div k="1"></div></foreignObject></svg></r>',
            id="under-copied-svg",
        ),
        pytest.param(
            "r",
            '<div xmlns="urn:a"><p xmlns="urn:b" k="1"></p></div>',
            '<r><div xmlns="urn:a"><p k="1"></p></div></r>',
            id="under-declaring-ancestor",
        ),
        pytest.param(
            "r",
            '<div xmlns="http://www.w3.org/1999/xhtml"><p xmlns="urn:b" k="1"></p></div>',
            '<r><div xmlns="http://www.w3.org/1999/xhtml"><p xmlns="urn:b" k="1"></p></div></r>',
            id="under-xhtml-ancestor",
        ),
        pytest.param(
            "r",
            '<div xmlns=""><p xmlns="urn:b" k="1"></p></div>',
            '<r><div xmlns=""><p xmlns="urn:b" k="1"></p></div></r>',
            id="under-empty-ancestor",
        ),
    ],
)
def test_transform_html_method_writes_copied_xmlns_where_it_declares_nothing(
    parent: str, page: str, expected: str
) -> None:
    # under an element an HTML parser of the output puts in SVG or MathML, or one whose xmlns an XML reader takes as a
    # declaration, a copied xmlns would read as one too, so it is left out
    sheet = _sheet(
        f'<xsl:template match="/"><{parent}><xsl:copy-of select="//body/*"/></{parent}></xsl:template>', method="html"
    )
    assert Transform(sheet)(turbohtml.parse(page)) == expected


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        pytest.param(
            '<p xmlns:foo="urn:lit" foo:z="LIT"><xsl:copy-of select="//div/@*"/><foo:c/></p>',
            '<p xmlns:foo="urn:lit" foo:z="LIT" xmlns="urn:evilX" xlink:href="SRC" k="1"><foo:c></foo:c></p>',
            id="prefix-declaration-and-attribute",
        ),
        pytest.param(
            f'<w xmlns="{_XHTML}"><xsl:copy-of select="//div/@*"/><c/></w>',
            f'<w xmlns="{_XHTML}" foo:z="SRC" xmlns:foo="urn:evilF" xlink:href="SRC" k="1"><c></c></w>',
            id="default-declaration",
        ),
        pytest.param(
            f'<p xmlns:xlink="{_XLINK_URI}" xlink:href="LIT"><xsl:copy-of select="//div/@*"/></p>',
            f'<p xmlns:xlink="{_XLINK_URI}" xlink:href="LIT" foo:z="SRC" xmlns:foo="urn:evilF"'
            ' xmlns="urn:evilX" k="1"></p>',
            id="xlink-attribute",
        ),
    ],
)
@pytest.mark.parametrize(
    ("method", "frame"),
    [pytest.param("html", "{}", id="html"), pytest.param("", "<html><body>{}</body></html>", id="default-method")],
)
def test_transform_html_method_copied_text_leaves_result_names_alone(
    literal: str, expected: str, method: str, frame: str
) -> None:
    # attribute text copied from an HTML parse declares nothing, so it never replaces a declaration or an attribute the
    # result element carries under the same printed name
    sheet = _sheet(f'<xsl:template match="/">{frame.format(literal)}</xsl:template>', method=method)
    page = turbohtml.parse('<div foo:z="SRC" xmlns:foo="urn:evilF" xmlns="urn:evilX" xlink:href="SRC" k="1"></div>')
    assert Transform(sheet)(page) == frame.format(expected)


@pytest.mark.parametrize("method", ["html", "xml"])
@pytest.mark.parametrize(
    ("parent", "declared"),
    [
        pytest.param(f'svg xmlns="{_SVG_URI}"', "", id="under-svg-default"),
        pytest.param('r xmlns="urn:lit"', f' xmlns="{_SVG_URI}"', id="under-other-default"),
    ],
)
@pytest.mark.parametrize(
    ("copy", "copied"),
    [
        pytest.param(
            '<xsl:for-each select="//*[local-name() = \'g\']"><xsl:copy><xsl:copy-of select="@*"/>x</xsl:copy>'
            "</xsl:for-each>",
            '<g{declared} k="1">x</g>',
            id="shallow",
        ),
        pytest.param(
            "<xsl:copy-of select=\"//*[local-name() = 'g']\"/>",
            '<g k="1"{declared}>{circle}<foreignObject><p xmlns="{html}">x</p></foreignObject></g>',
            id="deep",
        ),
        pytest.param(
            '<xsl:copy-of select="$held"/>',
            '<g k="1"{declared}>{circle}<foreignObject><p xmlns="{html}">x</p></foreignObject></g>',
            id="fragment",
        ),
    ],
)
def test_transform_copied_foreign_element_keeps_its_namespace(
    method: str, parent: str, declared: str, copy: str, copied: str
) -> None:
    # an SVG element copied from an HTML parse under a default namespace: both methods declare SVG on it where the
    # default in scope is another namespace, and on the HTML elements below it the namespace each method writes them in,
    # XHTML for xml output and none for html output, so an XML reader places each where its method put it
    page = turbohtml.parse('<svg><g k="1"><circle/><foreignObject><p>x</p></foreignObject></g></svg>')
    tag = parent.split(maxsplit=1)[0]
    held = '<xsl:variable name="held"><xsl:copy-of select="//*[local-name() = \'g\']"/></xsl:variable>'
    sheet = _sheet(f'{held}<xsl:template match="/"><{parent}>{copy}</{tag}></xsl:template>', method=method)
    circle = {"html": "<circle></circle>", "xml": "<circle/>"}[method]
    html = {"html": "", "xml": _XHTML}[method]
    assert Transform(sheet)(page) == f"<{parent}>{copied.format(declared=declared, circle=circle, html=html)}</{tag}>"


@pytest.mark.parametrize(
    "root", [pytest.param("<r/>", id="no-declarations"), pytest.param('<r xmlns="urn:d"/>', id="default")]
)
def test_transform_matches_foreign_element_moved_into_xml_source_by_its_namespace(root: str) -> None:
    source = turbohtml.parse_xml(root)
    holder = source.find("r")
    svg = turbohtml.parse('<svg><a xlink:href="H"/></svg>').find("svg")
    assert holder is not None
    assert svg is not None
    holder.append(svg)
    body = (
        '<xsl:template match="/"><xsl:apply-templates select="//* | //@*"/></xsl:template>'
        '<xsl:template match="s:*">[<xsl:value-of select="namespace-uri()"/>]</xsl:template>'
        '<xsl:template match="@x:href">(<xsl:value-of select="namespace-uri()"/>)</xsl:template>'
        '<xsl:template match="*|@*">?</xsl:template>'
    )
    sheet = _sheet(body, declare=f'xmlns:s="{_SVG_URI}" xmlns:x="{_XLINK_URI}"')
    assert Transform(sheet)(source) == f"?[{_SVG_URI}][{_SVG_URI}]({_XLINK_URI})"


def test_transform_html_method_declares_no_namespace_on_copied_foreign_element_outside_defaults() -> None:
    page = turbohtml.parse('<svg><g k="1"><foreignObject><p>x</p></foreignObject></g></svg>')
    body = "<r><xsl:copy-of select=\"//*[local-name() = 'g']\"/></r>"
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="html")
    assert Transform(sheet)(page) == '<r><g k="1"><foreignObject><p>x</p></foreignObject></g></r>'


@pytest.mark.parametrize(
    ("method", "html", "ends"),
    [
        pytest.param("xml", _XHTML, ("/>", "/>"), id="xml"),
        pytest.param("html", "", ("></g>", "></mo>"), id="html"),
    ],
)
def test_transform_declares_foreign_elements_nested_below_html_ones_under_a_default(
    method: str, html: str, ends: tuple[str, str]
) -> None:
    # below the default the first HTML element declares, an XML reader of either output reads the SVG and MathML
    # elements of a deeper level in their namespaces only if each declares its own
    page = turbohtml.parse("<svg><foreignObject><div><svg><g/></svg><math><mo/></math></div></foreignObject></svg>")
    body = '<r xmlns="urn:lit"><xsl:copy-of select="(//*[local-name() = \'svg\'])[1]"/></r>'
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method=method)
    assert Transform(sheet)(page) == (
        f'<r xmlns="urn:lit"><svg xmlns="{_SVG_URI}"><foreignObject><div xmlns="{html}"><svg xmlns="{_SVG_URI}">'
        f"<g{ends[0]}"
        f'</svg><math xmlns="{_MATHML_URI}"><mo{ends[1]}</math></div></foreignObject></svg></r>'
    )


@pytest.mark.parametrize(
    ("body", "html", "xml"),
    [
        pytest.param(
            f'<p><xsl:copy-of select="//div/@*"/><xsl:attribute name="xlink:href" namespace="{_XLINK_URI}">LIT'
            "</xsl:attribute></p>",
            '<p zz="2" foo:z="F" k="1" xlink:href="LIT"></p>',
            f'<p zz="2" k="1" xmlns:ns_1="{_XLINK_URI}" ns_1:href="LIT"/>',
            id="xlink-attribute-after-copied-text",
        ),
        pytest.param(
            f'<p><xsl:attribute name="xlink:href" namespace="{_XLINK_URI}">LIT</xsl:attribute>'
            '<xsl:copy-of select="//div/@*"/></p>',
            '<p xlink:href="LIT" zz="2" foo:z="F" k="1"></p>',
            f'<p xmlns:ns_1="{_XLINK_URI}" ns_1:href="LIT" zz="2" k="1"/>',
            id="xlink-attribute-before-copied-text",
        ),
        pytest.param(
            '<p xmlns:xlink="urn:other" xmlns:q="urn:q" xlink:t="o" q:a="1"><xsl:copy-of select="//svg/*/@*"/></p>',
            f'<p xmlns:xlink="{_XLINK_URI}" xmlns:q="urn:q" xmlns:ns_2="urn:other" ns_2:t="o" q:a="1"'
            ' xlink:href="S"></p>',
            f'<p xmlns:xlink="urn:other" xmlns:q="urn:q" xlink:t="o" q:a="1" xmlns:ns_1="{_XLINK_URI}" ns_1:href="S"/>',
            id="copied-xlink-attribute-where-xlink-binds-another-namespace",
        ),
        pytest.param(
            f'<p xmlns:q="{_XLINK_URI}" q:href="L" q:title="T"><i q:role="R"/></p>',
            f'<p xmlns:q="{_XLINK_URI}" xlink:href="L" xlink:title="T"><i xlink:role="R"></i></p>',
            f'<p xmlns:q="{_XLINK_URI}" q:href="L" q:title="T"><i q:role="R"/></p>',
            id="literal-attributes-in-xlink",
        ),
        pytest.param(
            f'<p xmlns:xlink="urn:o" xlink:href="O" xlink:role="R" k="1"><xsl:attribute name="q:href"'
            f' namespace="{_XLINK_URI}">L</xsl:attribute><xsl:attribute name="q:role" namespace="{_XLINK_URI}">G'
            "</xsl:attribute></p>",
            f'<p xmlns:xlink="{_XLINK_URI}" xmlns:ns_2="urn:o" ns_2:href="O" ns_2:role="R" k="1" xlink:href="L"'
            ' xlink:role="G"></p>',
            f'<p xmlns:xlink="urn:o" xlink:href="O" xlink:role="R" k="1" xmlns:ns_1="{_XLINK_URI}" ns_1:href="L"'
            ' ns_1:role="G"/>',
            id="attributes-xlink-binds-another-namespace-move-to-a-generated-prefix",
        ),
        pytest.param(
            f'<o xmlns:ns_2="urn:z"><p xmlns:xlink="urn:o" xlink:href="O"><xsl:attribute name="q:href"'
            f' namespace="{_XLINK_URI}">L</xsl:attribute></p></o>',
            f'<o xmlns:ns_2="urn:z"><p xmlns:xlink="{_XLINK_URI}" xmlns:ns_3="urn:o" ns_3:href="O" xlink:href="L"></p>'
            "</o>",
            f'<o xmlns:ns_2="urn:z"><p xmlns:xlink="urn:o" xlink:href="O" xmlns:ns_1="{_XLINK_URI}" ns_1:href="L"/>'
            "</o>",
            id="generated-prefix-skips-one-the-result-declares",
        ),
        pytest.param(
            f'<p><xsl:attribute name="q:href" namespace="{_XLINK_URI}">L</xsl:attribute>'
            f'<xsl:element name="ns_1:x" namespace="{_XLINK_URI}"/>'
            '<prefix_beyond_ns:y xmlns:prefix_beyond_ns="urn:l" prefix_beyond_ns:a="1"/><é:z xmlns:é="urn:e"/></p>',
            f'<p xmlns:ns_1="{_XLINK_URI}" xlink:href="L"><ns_1:x></ns_1:x><prefix_beyond_ns:y'
            ' xmlns:prefix_beyond_ns="urn:l" prefix_beyond_ns:a="1"></prefix_beyond_ns:y>'
            '<é:z xmlns:é="urn:e"></é:z></p>',
            f'<p xmlns:ns_1="{_XLINK_URI}" ns_1:href="L"><ns_1:x/><prefix_beyond_ns:y xmlns:prefix_beyond_ns="urn:l"'
            ' prefix_beyond_ns:a="1"/><é:z xmlns:é="urn:e"/></p>',
            id="generated-prefix-an-element-name-uses",
        ),
    ],
)
def test_transform_html_method_writes_xlink_attributes_as_xlink(body: str, html: str, xml: str) -> None:
    # HTML's serialization algorithm names an attribute in XLink xlink:local whatever prefix binds it, and the result's
    # own attribute outranks attribute text copied from an HTML parse under that name; XML output keeps the binding
    page = turbohtml.parse('<div xlink:href="SRC" zz="2" foo:z="F" k="1"></div><svg><a xlink:href="S"/></svg>')
    outputs = [
        Transform(_sheet(f'<xsl:template match="/">{body}</xsl:template>', method=method))(page)
        for method in ("html", "xml")
    ]
    assert outputs == [html, xml]


def test_transform_html_method_xlink_names_rebind_xlink_where_another_binding_is_in_scope() -> None:
    # an XML reader of html output reads xlink:href in the namespace the nearest xmlns:xlink gives, so an element whose
    # XLink attribute is written xlink:href declares xlink for XLink, and a literal below it that names its attribute
    # under the outer binding gets that binding back
    xlink = f'<xsl:attribute name="q:href" namespace="{_XLINK_URI}">GEN</xsl:attribute>'
    body = (
        f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o"><g xlink:href="A">{xlink}<g xlink:href="B">{xlink}</g>'
        '<h xlink:title="T"/>x<k a="1" long-name="2"><m/></k><xlink:e/><n xmlns:xlink="urn:p" xlink:k="N"/></g></svg>'
    )
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="html")
    output = Transform(sheet)(turbohtml.parse("<p></p>"))
    assert output == (
        f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o"><g xmlns:ns_3="urn:o" ns_3:href="A" xlink:href="GEN"'
        f' xmlns:xlink="{_XLINK_URI}"><g xmlns:ns_4="urn:o" ns_4:href="B" xlink:href="GEN" xmlns:xlink="{_XLINK_URI}">'
        '</g><h xlink:title="T" xmlns:xlink="urn:o"></h>x<k a="1" long-name="2"><m></m></k>'
        '<xlink:e xmlns:xlink="urn:o"></xlink:e><n xmlns:xlink="urn:p" xlink:k="N"></n></g></svg>'
    )
    read = parse_xml(output)
    names = {value: read.xpath(f"namespace-uri(//@*[. = '{value}'])") for value in ("A", "B", "GEN", "T", "N")}
    assert names == {"A": "urn:o", "B": "urn:o", "GEN": _XLINK_URI, "T": "urn:o", "N": "urn:p"}
    assert read.xpath("namespace-uri(//*[local-name() = 'e'])") == "urn:o"


_XLINK_GEN: Final[str] = f'<xsl:attribute name="q:href" namespace="{_XLINK_URI}">G</xsl:attribute>'
_XLINK_TEXT_COPY: Final[str] = f"<g><xsl:copy-of select=\"//p/@*[starts-with(name(), 'xlink:')]\"/>{_XLINK_GEN}</g>"
_XLINK_TEXT_KEPT: Final[str] = '<g xlink:foo="F" xlink:a="A" xlink:href="G"></g>'
_XLINK_FOO: Final[str] = "<xsl:copy-of select=\"//p/@*[name() = 'xlink:foo']\"/>"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            f'<xsl:for-each select="//p"><xsl:copy><xsl:copy-of select="@*[name() != \'xlink:a\']"/>{_XLINK_GEN}'
            "</xsl:copy></xsl:for-each>",
            '<p xmlns:xlink="urn:o" xlink:foo="F" k="1" xlink:href="G"></p>',
            id="xmlns-xlink-text-on-the-element-is-kept",
        ),
        pytest.param(
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o"><g>{_XLINK_FOO}{_XLINK_GEN}<h>{_XLINK_FOO}</h></g></svg>',
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o"><g xlink:foo="F" xlink:href="G"><h xlink:foo="F"></h></g>'
            "</svg>",
            id="xlink-text-keeps-the-binding",
        ),
        pytest.param(
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o"><g>{_XLINK_GEN}<h>{_XLINK_FOO}</h></g></svg>',
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o"><g xlink:href="G" xmlns:xlink="{_XLINK_URI}">'
            '<h xlink:foo="F" xmlns:xlink="urn:o"></h></g></svg>',
            id="xlink-text-below-gets-the-binding-back",
        ),
        pytest.param(
            f'<xsl:for-each select="//p"><xsl:copy><xsl:copy-of select="@*[name() = \'xmlns:xlink\'] | @k"/>'
            f"<b>{_XLINK_GEN}</b></xsl:copy></xsl:for-each>",
            f'<p xmlns:xlink="urn:o" k="1"><b xlink:href="G" xmlns:xlink="{_XLINK_URI}"></b></p>',
            id="xmlns-xlink-text-on-an-ancestor",
        ),
        pytest.param(
            f'<xsl:for-each select="//i"><xsl:copy><xsl:copy-of select="@*"/><b>{_XLINK_GEN}</b></xsl:copy>'
            "</xsl:for-each>",
            '<i xmlns:xlink=""><b xlink:href="G"></b></i>',
            id="empty-xmlns-xlink-text-binds-nothing",
        ),
        pytest.param(
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o">{_XLINK_TEXT_COPY * 5}</svg>',
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o">{_XLINK_TEXT_KEPT * 5}</svg>',
            id="xlink-texts-of-several-elements",
        ),
        pytest.param(
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o"><xlink:e xlink:href="O">{_XLINK_GEN}</xlink:e></svg>',
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o"><xlink:e xmlns:ns_2="urn:o" ns_2:href="O" xlink:href="G">'
            "</xlink:e></svg>",
            id="element-named-with-xlink-keeps-the-binding",
        ),
        pytest.param(
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="{_XLINK_URI}"><g>{_XLINK_GEN}</g></svg>',
            f'<svg xmlns="{_SVG_URI}" xmlns:xlink="{_XLINK_URI}"><g xlink:href="G"></g></svg>',
            id="xlink-bound-to-xlink-needs-nothing",
        ),
    ],
)
def test_transform_html_method_xlink_binding_beside_html_attribute_text(body: str, expected: str) -> None:
    # attribute text copied from an HTML parse is in no namespace, which declaring xlink for XLink would put it out of
    # for an XML reader, so an element carrying such text keeps the binding, and one below gets it back
    page = turbohtml.parse('<p xmlns:xlink="urn:o" xlink:foo="F" k="1" xlink:a="A"></p><i xmlns:xlink=""></i>')
    sheet = _sheet(f'<xsl:template match="/">{body}</xsl:template>', method="html")
    assert Transform(sheet)(page) == expected


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(f'<g><xsl:copy-of select="//p/@*"/>{_XLINK_GEN}</g>', id="on-the-element"),
        pytest.param(f'<g>{_XLINK_GEN}<h><xsl:copy-of select="//p/@*"/></h></g>', id="below-the-element"),
    ],
)
def test_transform_html_method_xlink_text_scales_linearly(work_steps: WorkSteps, body: str) -> None:
    sheet = Transform(
        _sheet(
            f'<xsl:template match="/"><svg xmlns="{_SVG_URI}" xmlns:xlink="urn:o">{body}</svg></xsl:template>',
            method="html",
        )
    )

    def build(size: int) -> Callable[[], object]:
        names = " ".join(f'xlink:a{index}="{index}"' for index in range(size))
        return partial(sheet, turbohtml.parse(f"<p {names}></p>"))

    work_steps.assert_linear(build, (100, 400))


def test_transform_html_method_xlink_names_scale_linearly(work_steps: WorkSteps) -> None:
    sheet = Transform(
        _sheet(
            '<xsl:template match="@*|node()"><xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy>'
            "</xsl:template>",
            method="html",
        )
    )

    def build(size: int) -> Callable[[], object]:
        names = " ".join(f'a:h{index}="1" xlink:h{index}="2"' for index in range(size))
        return partial(sheet, turbohtml.parse_xml(f'<r xmlns:a="{_XLINK_URI}" xmlns:xlink="urn:o" {names}/>'))

    work_steps.assert_linear(build, (100, 400))


def test_transform_literal_namespace_nodes_scale_linearly(work_steps: WorkSteps) -> None:
    # every literal result element carries the namespace nodes of the prefixes its stylesheet ancestors declare; the
    # result element a generated prefix lands on must not make its literal child check them all again
    def build(size: int) -> Callable[[], object]:
        decls = " ".join(f'xmlns:ns_{index}="urn:{index}"' for index in range(1, size + 1))
        body = (
            f'<xsl:template match="/"><r {decls}><xsl:for-each select="//p"><g>'
            '<xsl:attribute name="k" namespace="urn:fresh">1</xsl:attribute><h/></g></xsl:for-each></r></xsl:template>'
        )
        return partial(Transform(_sheet(body, method="xml")), turbohtml.parse("<p></p>" * size))

    work_steps.assert_linear(build, (100, 400))


_MANY_DECLS: Final[str] = " ".join(f'xmlns:p{index}="urn:{index}"' for index in range(20))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            f'<xsl:template match="/"><r {_MANY_DECLS}><xsl:for-each select="//p">'
            '<xsl:element name="p3:x" namespace="urn:z"><b/></xsl:element>'
            '<g><xsl:attribute name="k" namespace="urn:fresh">1</xsl:attribute><h/></g>'
            "</xsl:for-each></r></xsl:template>",
            f'<r {_MANY_DECLS}><p3:x xmlns:p3="urn:z"><b xmlns:p3="urn:3"/></p3:x>'
            '<g xmlns:ns_1="urn:fresh" ns_1:k="1"><h/></g><p3:x xmlns:p3="urn:z"><b xmlns:p3="urn:3"/></p3:x>'
            '<g xmlns:ns_2="urn:fresh" ns_2:k="1"><h/></g></r>',
            id="rebound-prefix-redeclared",
        ),
        pytest.param(
            f'<xsl:template match="/"><r {_MANY_DECLS} xmlns="urn:d"><xsl:for-each select="//p">'
            '<xsl:element name="x" namespace="urn:e"><b/></xsl:element></xsl:for-each></r></xsl:template>',
            f'<r {_MANY_DECLS} xmlns="urn:d"><x xmlns="urn:e"><b xmlns="urn:d"/></x>'
            '<x xmlns="urn:e"><b xmlns="urn:d"/></x></r>',
            id="rebound-default-redeclared",
        ),
        pytest.param(
            f'<xsl:template match="/"><r {_MANY_DECLS}><xsl:apply-templates select="//p"/></r></xsl:template>'
            '<xsl:template match="p"><q/></xsl:template>',
            f"<r {_MANY_DECLS}><q/><q/></r>",
            id="literal-with-few-beside-one-with-many",
        ),
        pytest.param(
            f'<xsl:template match="/"><r {_MANY_DECLS}><xsl:for-each select="//p"><w a="1" xmlnsx="1"><b/></w>'
            "</xsl:for-each></r></xsl:template>",
            f'<r {_MANY_DECLS}><w a="1" xmlnsx="1"><b/></w><w a="1" xmlnsx="1"><b/></w></r>',
            id="parent-declaring-nothing",
        ),
        pytest.param(
            f'<xsl:template match="/"><xsl:variable name="v"><r {_MANY_DECLS}><s/></r></xsl:variable>'
            '<o><xsl:copy-of select="$v"/><xsl:copy-of select="$v"/></o></xsl:template>',
            f"<o><r {_MANY_DECLS}><s/></r><r {_MANY_DECLS}><s/></r></o>",
            id="result-tree-fragment",
        ),
    ],
)
def test_transform_literal_under_many_declarations(body: str, expected: str) -> None:
    assert _run("<d><p/><p/></d>", body, method="xml") == expected


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        pytest.param("xml", f'<g xmlns:xlink="{_XLINK_URI}" xlink:href="GEN"{{rest}}/>', id="xml"),
        pytest.param("html", '<g xlink:href="GEN"{rest}></g>', id="html"),
    ],
)
@pytest.mark.parametrize("count", [pytest.param(0, id="few-attributes"), pytest.param(40, id="many-attributes")])
def test_transform_attribute_replaces_copied_xlink_attribute_of_the_same_name(
    method: str, expected: str, count: int
) -> None:
    # XSLT 1.0 7.1.3: an attribute added with the expanded-name of one the element has replaces it, and xlink:href
    # copied from an HTML parse is in XLink even where no declaration binds xlink
    rest = "".join(f' a{index}="{index}"' for index in range(count))
    page = turbohtml.parse(f'<svg><a xlink:href="SRC"{rest}/></svg>')
    body = (
        f'<svg xmlns="{_SVG_URI}"><g><xsl:copy-of select="//*[local-name() = \'a\']/@*"/>'
        f'<xsl:attribute name="q:href" namespace="{_XLINK_URI}">GEN</xsl:attribute></g></svg>'
    )
    result = Transform(_sheet(f'<xsl:template match="/">{body}</xsl:template>', method=method))(page)
    assert result == f'<svg xmlns="{_SVG_URI}">{expected.format(rest=rest)}</svg>'


@pytest.mark.parametrize(("method", "child"), [("xml", "<c/>"), ("html", "<c></c>")])
@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        pytest.param('<xsl:attribute name="q:xmlns" namespace="">v</xsl:attribute>', "<r>", id="local-xmlns"),
        pytest.param(
            '<xsl:for-each select="//div/@*"><xsl:attribute name="{name()}" namespace="{namespace-uri()}">'
            '<xsl:value-of select="."/></xsl:attribute></xsl:for-each>',
            '<r k="2">',
            id="rebuilt-html-attribute",
        ),
        pytest.param('<xsl:attribute name="xmlns:q" namespace="">v</xsl:attribute>', '<r q="v">', id="xmlns-prefix"),
        pytest.param(
            '<xsl:attribute name="q:lang" namespace="http://www.w3.org/XML/1998/namespace">v</xsl:attribute>',
            '<r xml:lang="v">',
            id="xml-namespace",
        ),
        pytest.param(
            '<xsl:for-each select="//svg/@*"><xsl:attribute name="{local-name()}" namespace="{namespace-uri()}">'
            '<xsl:value-of select="."/></xsl:attribute></xsl:for-each>',
            '<r xml:lang="en">',
            id="rebuilt-xml-lang",
        ),
    ],
)
def test_transform_attribute_named_with_namespace_declares_nothing(
    instruction: str, expected: str, method: str, child: str
) -> None:
    # XSLT 1.0 7.1.3: with a namespace attribute only the local part names the attribute, so q:xmlns in no namespace
    # is the name xmlns, which is skipped, and xmlns:q is no error; xml is the one prefix of the XML namespace
    page = turbohtml.parse('<div foo:xmlns="urn:evil" k="2"></div><svg xml:lang="en"></svg>')
    sheet = _sheet(f'<xsl:template match="/"><r>{instruction}<c/></r></xsl:template>', method=method)
    assert Transform(sheet)(page) == f"{expected}{child}</r>"


def test_transform_html_method_copied_xmlns_scales_linearly(work_steps: WorkSteps) -> None:
    sheet = Transform(
        _sheet('<xsl:template match="/"><html><xsl:copy-of select="//body/*"/></html></xsl:template>', method="html")
    )

    def build(size: int) -> Callable[[], object]:
        return partial(sheet, turbohtml.parse('<div xmlns="">' * size))

    work_steps.assert_linear(build, (100, 400))
