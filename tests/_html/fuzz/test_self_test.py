from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from subprocess import CompletedProcess, run  # ruff: ignore[suspicious-subprocess-import] - libFuzzer owns a separate interpreter.
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol, TypeAlias, TypeVar, cast

import pytest
from fuzz.atheris_header import HEADER_SIZE, SEED_HEADER, Header
from fuzz.atheris_runtime import build_runtime

import turbohtml
from turbohtml import (
    Html,
    Indent,
    Markdown,
    Minify,
    NodeIterator,
    _html,  # simplint: ignore[private-import-path]  # optional fuzz hooks
    detect,
    parse,
    parse_xml,
)
from turbohtml._html import _tree_verify
from turbohtml.clean import (
    CSSMinify,
    JSMinify,
    LinkDetector,
    Linker,
    Linkify,
    PhoneFormat,
    PhoneNumber,
    PhoneNumbers,
    Policy,
    Sanitizer,
    collapse_whitespace_node,
    minify,
    minify_css,
    minify_css_inline,
    minify_js,
)
from turbohtml.conformance import check
from turbohtml.cssom import StyleDeclaration, StyleSheet, computed_style
from turbohtml.detect import Detection, EncodingDetector, EncodingMatch, detect_all
from turbohtml.extract import normalize_url
from turbohtml.migration.stdlib import HTMLParser
from turbohtml.mutations import MutationObserver
from turbohtml.rewrite import rewrite
from turbohtml.transform import Transform, strparam
from turbohtml.treebuild import parse_into
from turbohtml.validate import RelaxNG, XMLSchema

pytestmark: Final[pytest.MarkDecorator] = pytest.mark.skipif(
    not hasattr(_html, "_fuzz_inject_failure"),
    reason="needs the fuzz-only build: meson setup -Dfuzzing=true",
)

if TYPE_CHECKING:
    from collections.abc import Callable

_Node: TypeAlias = "list[_Node | str | tuple[tuple[str, str | None], ...] | None]"


_T = TypeVar("_T")
_R = TypeVar("_R")


class _Sweep(Protocol):
    def __call__(
        self, call: Callable[[_T], _R], setup: Callable[[], _T], valid: Callable[[_R], bool] = ...
    ) -> list[str]: ...


# numbers from three regions, an extension, an email and a URL, so a linkify walk splits the run into many nodes
_TEXT: Final[str] = (
    "Call +1 650-253-0000 or (650) 253-0000 ext. 123, London +44 20 7946 0958, Berlin 030 123456, "
    "mail a@example.com or see https://example.com/x"
)
_PHONES: Final[PhoneNumbers] = PhoneNumbers(regions=("US", "GB", "DE"))
_LINKER: Final[Linker] = Linker(Linkify(phones=_PHONES, parse_email=True))
_DETECTOR: Final[LinkDetector] = LinkDetector(phones=_PHONES)
_NUMBER: Final[PhoneNumber] = PhoneNumber.parse("+44 20 7946 0958")


def _fragment() -> turbohtml.Node:
    # a fresh tree per run; serializing copies the parsed text out of the input, so the sweep fails only the walk
    root = turbohtml.parse_fragment(f"<p>{_TEXT}</p>")
    root.serialize()
    return root


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("call", "setup"),
    [
        pytest.param(_LINKER.linkify_node, _fragment, id="linkify-node"),
        pytest.param(lambda _: _DETECTOR.find(_TEXT), lambda: None, id="find"),
        pytest.param(lambda _: PhoneNumber.parse("(650) 253-0000", regions=("US",)), lambda: None, id="parse"),
        pytest.param(lambda _: [_NUMBER.format(style) for style in PhoneFormat], lambda: None, id="format"),
    ],
)
def test_phone_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, call: Callable[[_T], object], setup: Callable[[], _T]
) -> None:
    call(setup())  # fill the lazily built region tables first, so the sweep counts only the call's own allocations
    assert set(alloc_sweep(call, setup)) == {"MemoryError"}


if TYPE_CHECKING:
    from collections.abc import Callable

_SANITIZER: Final[Sanitizer] = Sanitizer(Policy.strict())
# Elements only: a text node would add a lazy text copy, which these tests do not target. The custom attribute names
# make every copy intern them again in its own tree.
_TREE: Final[str] = "<b zq=1><i></i></b><x y=1></x>"
_LONG_TEXT: Final[str] = "a" * 8192
# the input, the radio and the option carry enough attributes that adding value, checked or selected outgrows their
# arena block
_INPUT: Final[str] = "<input a0=1 a1=1 a2=1>"
_RADIO: Final[str] = "<form id=f></form><input type=radio name=r form=f a=1 b=2 c=3 d=4 e=5 f=6 g=7>"
# 8192 attributes fill the option's attribute array, so selected doubles it to 384 KiB, past the arena's 256 KiB cap,
# so the arena asks PyMem for a block of its own whatever slack the tree's blocks have
_SELECT: Final[str] = f"<select><option value=a {''.join(f'a{index}=1 ' for index in range(8191))}></option></select>"


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("markup", "call"),
    [
        pytest.param(_TREE, _SANITIZER.sanitize_node, id="sanitize-node"),
        # enough escaped tags that the sanitizer's text nodes outgrow the copy's first arena blocks
        pytest.param("<x y=1></x>" * 4, _SANITIZER.sanitize_node, id="sanitize-escaped-tags"),
        pytest.param(_TREE, copy.copy, id="copy"),
        pytest.param(_TREE, lambda _: turbohtml.Element("p", {"zq": "1", "yq": ""}), id="element"),
        pytest.param(_TREE, lambda fragment: fragment.children[0].attrs.__setitem__("zr", "1"), id="set-attribute"),
        pytest.param(_INPUT, lambda fragment: setattr(fragment.children[0], "field_value", "v"), id="input-value"),
        pytest.param(_RADIO, lambda fragment: setattr(fragment.children[1], "checked", True), id="radio-checked"),
        pytest.param(_SELECT, lambda fragment: setattr(fragment.children[0], "field_value", "a"), id="select-value"),
        pytest.param(
            "<textarea></textarea>",
            lambda fragment: setattr(fragment.children[0], "field_value", _LONG_TEXT),
            id="textarea-value",
        ),
    ],
)
def test_dom_construction_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, markup: str, call: Callable[[turbohtml.Node], object]
) -> None:
    outcomes = alloc_sweep(call, lambda: turbohtml.parse_fragment(markup))
    assert outcomes, "the call allocated nothing, so the sweep injected no failure"
    assert set(outcomes) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_source_location_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(
        alloc_sweep(
            lambda element: element.source_location,
            lambda: cast("turbohtml.Element", parse("<p a=x b=y>text</p>", source_locations=True).find("p")),
        )
    ) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_treebuild_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(
        alloc_sweep(
            lambda _: parse_into("<!doctype html><?target data><p a=x>text</p>", _AllocationTreeBuilder()), lambda: None
        )
    ) == {"MemoryError"}


class _AllocationTreeBuilder:
    @staticmethod
    def create_document() -> _Node:
        return []

    @staticmethod
    def create_doctype(name: str, public_id: str | None, system_id: str | None) -> _Node:
        return [name, public_id, system_id]

    @staticmethod
    def create_element(name: str, namespace: str, attrs: tuple[tuple[str, str | None], ...]) -> _Node:
        return [name, namespace, attrs]

    @staticmethod
    def create_text(data: str) -> _Node:
        return [data]

    @staticmethod
    def create_comment(data: str) -> _Node:
        return [data]

    @staticmethod
    def create_pi(target: str, data: str) -> _Node:
        return [target, data]

    @staticmethod
    def append(parent: _Node, child: _Node) -> None:
        parent.append(child)


@pytest.mark.fuzz_build
def test_conformance_lazy_text_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(alloc_sweep(check, lambda: parse(f"<title>{'a' * 8192}</title>"))) == {"MemoryError"}


if TYPE_CHECKING:
    from collections.abc import Callable

    from turbohtml import ParseError

# Each seed opens with the error it targets, so recording that error is the error list's first allocation: a control
# and a noncharacter for the preprocessing scan (in a wide and a one-byte str, which it reads on separate paths), a
# duplicate attribute and a NUL reference for the tokenizer, and a second doctype and a self-closed div for the tree
# builder.
_SEEDS: Final[MappingProxyType[str, str]] = MappingProxyType({
    "control-wide": "\x01\ufdd0<!DOCTYPE html>",
    "control-one-byte": "\x01\xa0<!DOCTYPE html>",
    "duplicate-attribute": "<!DOCTYPE html><p a=1 a=2>",
    "nul-reference": "<!DOCTYPE html>&#0;",
    "second-doctype": "<!DOCTYPE html><!DOCTYPE x>",
    "self-closed-div": "<!DOCTYPE html><div/>",
})


def _errors(seed: str) -> list[ParseError]:
    return turbohtml.parse(seed).errors


def _strict(seed: str) -> None:
    with contextlib.suppress(turbohtml.HTMLParseError):
        turbohtml.parse(seed, strict=True)


def _streamed(seed: str) -> list[ParseError]:
    parser = turbohtml.IncrementalParser()
    parser.feed(seed[:4])
    parser.feed(seed[4:])
    return parser.close().errors


@pytest.mark.fuzz_build
@pytest.mark.parametrize("seed", [pytest.param(seed, id=name) for name, seed in _SEEDS.items()])
@pytest.mark.parametrize(
    "call",
    [
        pytest.param(_errors, id="errors"),
        pytest.param(_strict, id="strict"),
        pytest.param(_streamed, id="incremental"),
    ],
)
def test_parse_error_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, call: Callable[[str], object], seed: str
) -> None:
    assert set(alloc_sweep(lambda _: call(seed), lambda: None)) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_xml_parse_error_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep,
) -> None:
    def parse_malformed(_: None) -> None:
        with contextlib.suppress(turbohtml.HTMLParseError):
            turbohtml.parse_xml("<a><b></a>")

    assert set(alloc_sweep(parse_malformed, lambda: None)) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_parse_error_read_retries_after_allocation_failure(alloc_sweep: _Sweep) -> None:
    # the first read of Document.errors merges the preprocessing errors; a read that failed to allocate leaves them
    # unmerged, so the next read returns the complete list
    seed = _SEEDS["control-wide"]
    expected = [(error.code, error.line, error.col) for error in turbohtml.parse(seed).errors]
    documents: list[turbohtml.Document] = []

    def setup() -> turbohtml.Document:
        documents.append(turbohtml.parse(seed))
        return documents[-1]

    alloc_sweep(lambda document: document.errors, setup)
    assert {tuple((error.code, error.line, error.col) for error in document.errors) for document in documents} == {
        tuple(expected)
    }


if TYPE_CHECKING:
    from collections.abc import Callable

# duplicate and dynamic attribute names, a non-ASCII name, leading text and a misnested formatting run reach the
# attribute sink, the dynamic name table, the text copy and the open-element stack
_SEED: Final[str] = "  x<p zq=1 zq=2 \u00e9t\u00e9=3>t</p><b><i>u</b>v<table><td>w"
# a selected option fills the select's selectedcontent cache, which the parse allocates on first use
_ALLOC_TREE_BUILDER_SELECT: Final[str] = (
    "<select><button><selectedcontent></selectedcontent></button><option selected>a</option></select>"
)
# text that opens no element: the implied html, head and body and the text run allocate in one token
_UNCLOSED: Final[str] = "d>\n (min-width: 600px) { .grid {"
# namespaced and plain attribute names the XML parser interns into the tree's dynamic table
_STYLESHEET: Final[str] = (
    '<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
    '<xsl:param name="value"/><xsl:template match="/"><xsl:value-of select="$value"/></xsl:template></xsl:stylesheet>'
)


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda _: turbohtml.parse(_SEED), id="parse"),
        pytest.param(lambda _: turbohtml.parse_fragment(_SEED), id="parse-fragment"),
        pytest.param(lambda _: turbohtml.parse(_ALLOC_TREE_BUILDER_SELECT), id="parse-selectedcontent"),
        pytest.param(lambda _: turbohtml.parse("x").serialize(), id="parse-text"),
        pytest.param(lambda _: turbohtml.parse(_UNCLOSED).serialize(), id="parse-unclosed-text"),
        pytest.param(lambda _: turbohtml.parse("<?p x?>"), id="parse-processing-instruction"),
        pytest.param(lambda _: minify("x"), id="minify"),
        pytest.param(lambda _: turbohtml.parse_xml(_STYLESHEET), id="parse-xml-attributes"),
        pytest.param(lambda _: HTMLParser().feed("<b>x</b>"), id="stdlib-parser"),
        pytest.param(lambda _: turbohtml.Tokenizer(), id="tokenizer"),
        pytest.param(lambda _: rewrite(_SEED), id="rewrite"),
        pytest.param(
            lambda _: rewrite(_SEED, elements=[("[zq]", lambda element: element.set_attribute("yq", "1"))]),
            id="rewrite-custom-attributes",
        ),
        pytest.param(
            lambda _: rewrite(
                "<!doctype html><!--old--><p>old</p>",
                comments=lambda comment: comment.set_text("new"),
                doctype=lambda doctype: doctype.before("<!--before-->"),
            ),
            id="rewrite-handler-after-edit",
        ),
    ],
)
def test_tokenizer_consumer_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, call: Callable[[None], object]
) -> None:
    assert set(alloc_sweep(call, lambda: None)) == {"MemoryError"}


if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        pytest.param("intact", (0, 0, 0, 0), id="intact"),
        pytest.param("sibling-cycle", (1, 0, 0, 0), id="sibling-cycle"),
        pytest.param("parent-mismatch", (1, 0, 0, 0), id="parent-mismatch"),
        pytest.param("foreign-child", (0, 1, 0, 0), id="foreign-child"),
        pytest.param("foreign-start", (0, 1, 0, 0), id="foreign-start"),
    ],
)
def test_tree_verify_reports_a_broken_tree_without_walking_into_it(
    kind: str, expected: tuple[int, int, int, int]
) -> None:
    assert _html._fuzz_verify_broken(kind) == expected


@pytest.mark.fuzz_build
def test_tree_verify_breakage_rejects_an_unknown_kind() -> None:
    with pytest.raises(ValueError, match="unknown breakage"):
        _html._fuzz_verify_broken("bogus")


if TYPE_CHECKING:
    from collections.abc import Callable

# Destructuring targets, arrow and function parameter lists, and a parenthesized optional chain reach the parser's
# early-error walks; unused, single-use, literal and shadowing bindings reach the compress and mangle passes; a string
# concatenation, a separated BigInt and a 70-digit number reach the fold and print buffers, and an escaped name the
# identifier decoder.
_SCRIPT: Final[str] = (
    f"var long_name = 1, s = 'a' + 'b', big = 1_000n, wide = {'1' * 70}, \\u0061bc = 0; console.log(long_name + 2);"
    "function f(alpha, [beta, {gamma = 1, ...rest}], ...more) { const unused = alpha; let x = [1, , 3];"
    " if (alpha) { return !0 } else { return beta ? gamma : rest } } function p() { const c = 5; return c + c }"
    "var g = (p, q) => p + q, h = async function* () { yield* g(1, 2) }, o = (a?.b).c;"
    "class K { static s = 1; get v() { return this.s } m() { return typeof k == 'undefined' } }"
    "for (const [k, v] of Object.entries({a: 1, b: 2})) { label: while (k) { break label } }"
    "try { f(1) } catch ({message}) { x = `t${message}u` } new K().m(), void 0;"
)
_PAGE: Final[str] = f"<p>x</p><script>{_SCRIPT}</script><script type=module>let m = 1; m++</script>"
_MINIFY_JS: Final[Html] = Html(layout=Minify(minify_js=JSMinify()))


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda: minify_js("var a = 1"), id="declaration"),
        pytest.param(lambda: minify_js("function f(long_name) { return long_name + 1 }"), id="mangle"),
        pytest.param(lambda: minify_js("[a, b, c, d] = [1, 2, 3, 4]"), id="assignment-pattern"),
        pytest.param(lambda: minify_js("var [a, b, c, d, e, f, g, h] = i"), id="binding-pattern"),
        pytest.param(lambda: minify_js(_SCRIPT), id="script"),
        pytest.param(lambda: minify_js(_SCRIPT, JSMinify(fold=False, mangle=False)), id="parse-only"),
        # the empty statements fill the fuzz build's node arena to a doubling, so the sequence node the fold pass
        # allocates for the merged calls takes the failed growth
        pytest.param(lambda: minify_js(";;;;;a(); b(); c();"), id="fold-allocation"),
    ],
)
def test_js_minify_allocation_failure_raises_memory_error(alloc_sweep: _Sweep, call: Callable[[], object]) -> None:
    assert set(alloc_sweep(lambda _: call(), lambda: None)) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_html_js_minify_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(alloc_sweep(lambda document: document.serialize(_MINIFY_JS), _page)) == {"MemoryError"}


def _page() -> turbohtml.Document:
    document = turbohtml.parse(_PAGE)
    document.serialize()  # copy the parsed text out of the input now, so the sweep fails only the minifier
    return document


if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("markup", "options"),
    [
        pytest.param("<table><td>x", Markdown(), id="table-cell"),
        pytest.param("<table><td>x", Markdown(tables=Markdown.Tables(pad=True)), id="padded-table-cell"),
        pytest.param("<table><td><blockquote>x<blockquote>y", Markdown(), id="table-cell-quote-prefix"),
        pytest.param("<ul><li>x<ul><li>", Markdown(), id="nested-list-prefix"),
        pytest.param(
            "<span><ul><li>x<ul><li>y</span>",
            Markdown(converters={"span": lambda _element, content: content}),
            id="converter-list-prefix",
        ),
        pytest.param("<ol><li><code>x</code></li></ol>", Markdown(), id="code-span-item-lead"),
        pytest.param(
            "<ul><li><span><code>x</code></span><div>y</div></li></ul>", Markdown(), id="code-span-nested-lead"
        ),
        pytest.param("<p>a<br><code>x</code></p>", Markdown(), id="code-span-after-break"),
    ],
)
def test_markdown_allocation_failure_raises_memory_error(alloc_sweep: _Sweep, markup: str, options: Markdown) -> None:
    assert set(alloc_sweep(lambda document: document.to_markdown(options), lambda: turbohtml.parse(markup))) == {
        "MemoryError"
    }


@pytest.mark.fuzz_build
def test_markdown_marker_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    markup = (
        "<ul>e>sa}ff; b<b>backgr .pic><br><<d</b>.</p>\n.png) }\n co\x00\x00\x00\x00uote><rl( }\n"
        " co\x00\x00\x00\x00uote><><"
    )
    assert set(alloc_sweep(lambda document: document.to_markdown(), lambda: parse(markup))) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_c14n_prefixed_start_tag_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    # the name outgrows the start tag buffer's first allocation, so a failure can leave the tag cut short
    name = f"p:{'n' * 300}"
    markup = f'<r xmlns:p="urn:p"><{name}></{name}></r>'
    assert set(alloc_sweep(lambda document: document.canonicalize(), lambda: _moved_into_xml(markup))) == {
        "MemoryError"
    }


def _moved_into_xml(markup: str) -> turbohtml.Document:
    # an HTML parse's xmlns:P attributes declare nothing, but an XML tree the elements move into reads them as
    # declarations
    document = parse_xml("<w/>")
    body = parse(markup).select_one("body")
    assert document.root is not None
    assert body is not None
    for child in list(body.children):
        document.root.append(child)
    return document


if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.mark.fuzz_build
def test_tree_verify_counts_an_iterator_reference_outside_its_root() -> None:
    document: Final[Document] = parse("<p><b></b></p>")
    iterator: Final[NodeIterator] = NodeIterator(document.select("p")[0])
    assert (_html._fuzz_escape_iterators(document), _tree_verify(document), iterator.reference_node) == (
        1,
        (0, 0, 1, 0),
        document,
    )


if TYPE_CHECKING:
    from collections.abc import Callable

# One stylesheet that walks the engine's buffers: merged box and font shorthands, calc() and color folds, a legacy
# filter, a unicode-range list, adjacent @media blocks that join, a nested rule, and more than 32 rules so the rule
# merge builds its hash table.
_RULES: Final[str] = "".join(f".r{index}{{color:#ffffff;margin:0 0 0 0}}" for index in range(40))
_ALLOC_CSS_MINIFY_STYLESHEET: Final[str] = (
    '@charset "utf-8";'
    ".a{margin-top:1px;margin-right:2px;margin-bottom:1px;margin-left:2px;color:rgb(255,0,0);"
    "width:calc(100% - 2*10px);font-family:'Times New Roman',serif;"
    "filter:progid:DXImageTransform.Microsoft.Alpha(Opacity=80);"
    "background:url('x.png') no-repeat;transform:rotate(calc(0.5turn));color:rgb(calc(255),0,0)}"
    ".b{color:red}.a{padding:0 0 0 0}"
    "@media screen{.c{z-index:calc(1 + 2)}}@media screen{.d{font-weight:bold}}"
    "@font-face{unicode-range:U+0025-00FF,u+4??}"
    ".e{&:hover{color:hsl(120deg 100% 50% / 50%)}--custom: { a } ;flex:1 1 0%}"
    f"{_RULES}"
)
# one selector repeated with a new property each time, so each merge re-renders a longer body into the pool
_MERGES: Final[str] = "".join(f".m{{margin-{side}:{index}px}}" for index, side in enumerate(["top", "left"] * 12))
# enough declarations that the dedup table outgrows its stack slots
_DECLARATIONS: Final[str] = f"{';'.join(f'--p{index}:{index}px' for index in range(300))};color:#ff0000;margin:0 0 0 0"
_ALLOC_CSS_MINIFY_PAGE: Final[str] = (
    f"<style>{_ALLOC_CSS_MINIFY_STYLESHEET}</style><p style='margin:0 0 0 0;color:#ff0000'>x</p>"
)
_MINIFY_CSS: Final[Html] = Html(layout=Minify(minify_css=CSSMinify()))


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda: minify_css(".a{color:red}"), id="one-rule"),
        pytest.param(lambda: minify_css(".a{margin:0 0 0 0}"), id="one-shorthand"),
        pytest.param(lambda: minify_css_inline("color:red;margin:0 0 0 0"), id="short-inline"),
        pytest.param(lambda: minify_css(_ALLOC_CSS_MINIFY_STYLESHEET), id="stylesheet"),
        pytest.param(lambda: minify_css_inline(_DECLARATIONS), id="inline"),
        pytest.param(lambda: minify_css(".\\31 x{color:red}.y{content:'open"), id="spelled"),
        pytest.param(lambda: minify_css(_MERGES), id="merges"),
        # a nested selector whose first token fails to land, then whitespace and a comment ahead of the next token
        pytest.param(lambda: minify_css(".a{b c{color:red}b/**/c{color:red}}"), id="nested-selector"),
        # a spaced math operator that fails to land, so its trailing space would start the argument buffer
        pytest.param(lambda: minify_css(".a{width:max( + )}"), id="math-operator"),
    ],
)
def test_css_minify_allocation_failure_raises_memory_error(alloc_sweep: _Sweep, call: Callable[[], object]) -> None:
    assert set(alloc_sweep(lambda _: call(), lambda: None)) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_html_css_minify_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(alloc_sweep(lambda document: document.serialize(_MINIFY_CSS), _alloc_css_minify_page)) == {"MemoryError"}


def _alloc_css_minify_page() -> turbohtml.Document:
    document = turbohtml.parse(_ALLOC_CSS_MINIFY_PAGE)
    document.serialize()  # copy the parsed text out of the input now, so the sweep fails only the minifier
    return document


if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.fixture
def alloc_sweep() -> _Sweep:
    # Fail each PyMem allocation of a call in turn and name what each failure produced.
    #
    # A count-only run (position 0) measures the call's allocations, then runs 1..N each fail one of them, the failure
    # libxml2's fuzzers inject at one chosen position (``xmlFuzzInjectFailure`` in its ``fuzz/fuzz.c``). Each entry is
    # the escaping exception's name or ``result``, with a suffix when the injected failure never fired. ``setup`` builds
    # a fresh argument for each run outside the injection window. An uncounted warm-up call comes first, so the module
    # caches a first call fills (detect's language table, for one) are already filled when the count run measures.
    if not hasattr(_html, "_fuzz_inject_failure"):
        pytest.fail("fuzz-build tests need the fuzz-only build: meson setup -Dfuzzing=true")
    inject: Final[Callable[[int], tuple[int, bool]]] = _html._fuzz_inject_failure

    def sweep(
        call: Callable[[_T], _R],
        setup: Callable[[], _T],
        valid: Callable[[_R], bool] = lambda _: True,
    ) -> list[str]:
        call(setup())
        argument = setup()
        inject(0)
        call(argument)
        allocations, _ = inject(0)
        outcomes = []
        for position in range(1, allocations + 1):
            argument = setup()
            inject(position)
            try:
                try:
                    result = call(argument)
                finally:
                    _, failed = inject(0)
            except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - the outcome under test is which exception escapes
                outcome = type(exc).__name__
            else:
                outcome = "result" if valid(result) else "wrong result"
            outcomes.append(outcome if failed else f"{outcome} without the injected failure")
        return outcomes

    return sweep


@pytest.mark.fuzz_build
def test_xpath_compilation_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(
        alloc_sweep(lambda document: document.xpath("./r/value"), lambda: parse_xml("<r><value>x</value></r>"))
    ) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_xslt_compilation_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    stylesheet = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="/"><xsl:value-of select="/r/value"/></xsl:template>'
        "</xsl:stylesheet>"
    )
    assert set(alloc_sweep(Transform(stylesheet), lambda: parse_xml("<r><value>x</value></r>"))) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_xslt_parameter_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    stylesheet = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:param name="value"/><xsl:template match="/"><xsl:value-of select="$value"/>'
        "</xsl:template></xsl:stylesheet>"
    )
    transform = Transform(stylesheet)
    assert set(alloc_sweep(lambda document: transform(document, value=strparam("'")), lambda: parse_xml("<r/>"))) == {
        "MemoryError"
    }


@pytest.mark.fuzz_build
def test_xslt_number_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    stylesheet = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="/"><xsl:for-each select="/r/p"><xsl:number count="p"/></xsl:for-each></xsl:template>'
        "</xsl:stylesheet>"
    )
    assert set(alloc_sweep(Transform(stylesheet), lambda: parse_xml("<r><p/><p/></r>"))) == {"MemoryError"}


# lazily built defines and every name class form, so both the compile and the validation derivatives allocate patterns
_RELAXNG: Final[str] = (
    '<grammar xmlns="http://relaxng.org/ns/structure/1.0" '
    'datatypeLibrary="http://www.w3.org/2001/XMLSchema-datatypes"><start><ref name="doc"/></start>'
    '<define name="doc"><element name="doc"><attribute name="id"><data type="int">'
    '<param name="minInclusive">1</param></data></attribute><interleave><zeroOrMore><ref name="item"/></zeroOrMore>'
    '<element name="x"><list><oneOrMore><value>a</value></oneOrMore></list></element></interleave></element></define>'
    '<define name="item"><element><nsName ns=""><except><name>x</name></except></nsName><mixed><optional>'
    '<element><anyName><except><choice><name>c</name><nsName ns="urn:p"/></choice></except></anyName><empty/>'
    "</element></optional></mixed></element></define></grammar>"
)
_RELAXNG_SCHEMA: Final[RelaxNG] = RelaxNG(_RELAXNG)


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("call", "setup"),
    [
        pytest.param(lambda _: RelaxNG(_RELAXNG), lambda: None, id="relaxng-compile"),
        pytest.param(
            _RELAXNG_SCHEMA.validate,
            lambda: parse_xml('<doc id="2"><a>t<b/></a><x>a a</x><z/></doc>'),
            id="relaxng-validate",
        ),
    ],
)
def test_relaxng_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, call: Callable[[_T], object], setup: Callable[[], _T]
) -> None:
    assert set(alloc_sweep(call, setup)) == {"MemoryError"}


# a bound and an instance value too long for the stack buffer of the range comparison
_LONG_NUMBER: Final[str] = f"{'0' * 90}3"
_BOUNDED_XSD: Final[str] = (
    '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element name="v"><xs:simpleType>'
    f'<xs:restriction base="xs:integer"><xs:maxInclusive value="{_LONG_NUMBER}"/></xs:restriction>'
    "</xs:simpleType></xs:element></xs:schema>"
)
_BOUNDED_RELAXNG: Final[str] = (
    '<element xmlns="http://relaxng.org/ns/structure/1.0" '
    'datatypeLibrary="http://www.w3.org/2001/XMLSchema-datatypes" name="v">'
    f'<data type="integer"><param name="maxInclusive">{_LONG_NUMBER}</param></data></element>'
)
_BOUNDED_XSD_SCHEMA: Final[XMLSchema] = XMLSchema(_BOUNDED_XSD)
_BOUNDED_RELAXNG_SCHEMA: Final[RelaxNG] = RelaxNG(_BOUNDED_RELAXNG)


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("call", "setup"),
    [
        pytest.param(lambda _: XMLSchema(_BOUNDED_XSD), lambda: None, id="xsd-compile"),
        pytest.param(_BOUNDED_XSD_SCHEMA.validate, lambda: parse_xml(f"<v>{_LONG_NUMBER}</v>"), id="xsd-validate"),
        pytest.param(lambda _: RelaxNG(_BOUNDED_RELAXNG), lambda: None, id="relaxng-compile"),
        pytest.param(
            _BOUNDED_RELAXNG_SCHEMA.validate, lambda: parse_xml(f"<v>{_LONG_NUMBER}</v>"), id="relaxng-validate"
        ),
    ],
)
def test_schema_long_number_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, call: Callable[[_T], object], setup: Callable[[], _T]
) -> None:
    assert set(alloc_sweep(call, setup)) == {"MemoryError"}


_NAMESPACE_DECLARATIONS: Final[str] = "".join(f' xmlns:p{index}="urn:p{index}"' for index in range(40))
# the ancestors carry more attributes than the attribute scope walks inline, so each prefix lookup takes the arena path
_XSD_PLAIN: Final[str] = '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element name="r"/></xs:schema>'
_XSD_PREFIXED: Final[str] = (
    f'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:p3"{_NAMESPACE_DECLARATIONS}>'
    '<xs:element name="r" type="p3:D"/>'
    '<xs:complexType name="B"><xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence></xs:complexType>'
    '<xs:complexType name="D"><xs:complexContent><xs:extension base="p3:B"><xs:sequence>'
    '<xs:element name="b" type="xs:int" minOccurs="0"/></xs:sequence></xs:extension></xs:complexContent>'
    "</xs:complexType></xs:schema>"
)
_RELAXNG_PREFIXED: Final[str] = (
    f'<grammar xmlns="http://relaxng.org/ns/structure/1.0"{_NAMESPACE_DECLARATIONS}>'
    '<start><element name="p3:r"><element name="p5:a"><empty/></element></element></start></grammar>'
)
# the pattern parser reports a syntax error after the class range whose allocation failed, so the error must not hide it
_BAD_PATTERN: Final[str] = "[a-cz-y][q-]x"
_XSD_BAD_PATTERN: Final[str] = (
    '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:simpleType name="P"><xs:restriction base="xs:string">'
    f'<xs:pattern value="{_BAD_PATTERN}"/></xs:restriction></xs:simpleType><xs:element name="r" type="P"/></xs:schema>'
)
_RELAXNG_BAD_PATTERN: Final[str] = (
    '<grammar xmlns="http://relaxng.org/ns/structure/1.0" '
    'datatypeLibrary="http://www.w3.org/2001/XMLSchema-datatypes"><start><element name="r">'
    f'<data type="string"><param name="pattern">{_BAD_PATTERN}</param></data></element></start></grammar>'
)
# two crossed chains of groups: a validation merges past the choice limit within eight places
_CROSSED_CHAINS: Final[str] = "".join(
    f'<define name="d{index}"><group><ref name="d{index + 1}"/><ref name="e{index + 1}"/></group></define>'
    f'<define name="e{index}"><group><ref name="e{index + 1}"/><ref name="d{index + 1}"/></group></define>'
    for index in range(8)
)
_CHOICE_LIMIT: Final[str] = (
    '<grammar xmlns="http://relaxng.org/ns/structure/1.0"><start><element name="r"><ref name="d0"/></element></start>'
    f"{_CROSSED_CHAINS}"
    '<define name="d8"><optional><element name="v"><empty/></element></optional></define>'
    '<define name="e8"><optional><element name="v"><empty/></element></optional></define></grammar>'
)


def _compile_ignoring_error(schema: Callable[[str], object], source: str) -> None:
    # the malformed pattern raises the same ValueError with or without an injected failure, so the sweep needs a result
    with contextlib.suppress(ValueError):
        schema(source)


def _validate_ignoring_limit(schema: RelaxNG, document: turbohtml.Document) -> None:
    # the choice limit ends the validation with the same ValueError with or without an injected failure
    with contextlib.suppress(ValueError):
        schema.validate(document)


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("call", "setup"),
    [
        pytest.param(lambda _: XMLSchema(_XSD_PLAIN), lambda: None, id="xsd-compile-plain"),
        pytest.param(lambda _: XMLSchema(_XSD_PREFIXED), lambda: None, id="xsd-compile-prefixed"),
        pytest.param(
            lambda _: _compile_ignoring_error(XMLSchema, _XSD_BAD_PATTERN), lambda: None, id="xsd-compile-pattern"
        ),
        pytest.param(lambda _: RelaxNG(_RELAXNG_PREFIXED), lambda: None, id="relaxng-compile-prefixed"),
        pytest.param(
            lambda _: _compile_ignoring_error(RelaxNG, _RELAXNG_BAD_PATTERN),
            lambda: None,
            id="relaxng-compile-pattern",
        ),
        pytest.param(
            lambda pair: pair[0].validate(pair[1]),
            lambda: (
                RelaxNG(
                    '<element xmlns="http://relaxng.org/ns/structure/1.0" name="r">'
                    '<optional><element name="v"><empty/></element></optional>'
                    '<optional><element name="v"><empty/></element></optional></element>'
                ),
                parse_xml("<r><v/></r>"),
            ),
            id="relaxng-validate-optional-group",
        ),
        pytest.param(
            lambda pair: _validate_ignoring_limit(*pair),
            lambda: (RelaxNG(_CHOICE_LIMIT), parse_xml("<r><v/><v/><v/></r>")),
            id="relaxng-validate-choice-limit",
        ),
    ],
)
def test_schema_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, call: Callable[[_T], object], setup: Callable[[], _T]
) -> None:
    assert set(alloc_sweep(call, setup)) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_url_normalization_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    # normalize_url fills a one-time vocabulary cache on its first call; warm it outside the injection window so the
    # counted run and every later run allocate the same number of times
    assert set(alloc_sweep(lambda _: normalize_url("http://example.com/a"), lambda: normalize_url("http://a/"))) == {
        "MemoryError"
    }


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda _: StyleDeclaration.parse("color: red; margin: 0"), id="declarations"),
        pytest.param(lambda _: StyleSheet("p { color: red; margin: 0 }"), id="stylesheet"),
    ],
)
def test_cssom_allocation_failure_raises_memory_error(alloc_sweep: _Sweep, call: Callable[[None], object]) -> None:
    assert set(alloc_sweep(call, lambda: None)) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_detect_rank_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    options: Final[Detection] = Detection()
    expected: Final[list[EncodingMatch]] = detect_all(b"\xef\xbb\xbftext", options)
    outcomes: Final[set[str]] = set(
        alloc_sweep(
            lambda _: detect_all(b"\xef\xbb\xbftext", options),
            lambda: None,
            valid=lambda result: result == expected,
        )
    )
    assert outcomes <= {"MemoryError", "result"}
    assert "MemoryError" in outcomes


@pytest.mark.fuzz_build
def test_detect_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    # a byte order mark settles without ranking and allocates nothing, so the input is one the ranking has to weigh
    assert set(alloc_sweep(lambda _: detect.detect(b"caf\xe9 text"), lambda: None)) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_detect_stream_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    def detect_stream(_: None) -> EncodingMatch:
        detector = EncodingDetector()
        detector.feed(b"\xef\xbb\xbftext")
        return detector.close()

    assert set(alloc_sweep(detect_stream, lambda: None)) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_structured_data_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(
        alloc_sweep(
            lambda document: document.structured_data(),
            lambda: parse('<div itemscope typeof="Thing"><meta property="name" content="x"></div>'),
        )
    ) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_microdata_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(
        alloc_sweep(
            lambda document: document.microdata(),
            lambda: parse('<div itemscope><span itemprop="name">x</span></div>'),
        )
    ) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_feed_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(
        alloc_sweep(
            lambda document: document.feed(),
            lambda: parse_xml(
                '<rss version="2.0"><channel><title>x</title><item><title>y</title></item></channel></rss>'
            ),
        )
    ) == {"MemoryError"}


@pytest.mark.fuzz_build
@pytest.mark.parametrize("annotated", [pytest.param(False, id="plain"), pytest.param(True, id="annotated")])
def test_text_table_allocation_failure_raises_memory_error(alloc_sweep: _Sweep, *, annotated: bool) -> None:
    assert set(
        alloc_sweep(
            lambda document: document.to_annotated_text({"a": ("link",)}) if annotated else document.to_text(),
            lambda: parse(f"<table><tr><td>{'word ' * 100}</td></tr></table>"),
        )
    ) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_text_list_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(
        alloc_sweep(
            lambda document: document.to_text(),
            lambda: parse(
                "<ul><li>one</li><li>two</li></ul><m\x00\x00\x00\x00\x00\x00\x00\x00\x01\x00"
                "</r/\x00\x10\x00\x00>cite</blockquote>\n"
            ),
        )
    ) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_foreign_attributes_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(alloc_sweep(lambda _: parse("<svg viewbox='0 0 1 1' data-custom='x'></svg>"), lambda: None)) == {
        "MemoryError"
    }


@pytest.mark.fuzz_build
def test_computed_style_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    def setup() -> turbohtml.Element:
        return cast(
            "turbohtml.Element", parse("<style>:unknown{color:red}p{color:blue}</style><p>x</p>").select_one("p")
        )

    assert set(alloc_sweep(computed_style, setup)) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_text_access_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    # ``text`` of a lone Text node builds its str in place with no PyMem allocation for the hook to fail
    assert set(
        alloc_sweep(
            lambda node: node.data, lambda: cast("turbohtml.Text", turbohtml.parse_fragment("a" * 8192).children[0])
        )
    ) == {"MemoryError"}


@pytest.mark.fuzz_build
def test_element_text_assignment_allocation_failure_raises_memory_error(alloc_sweep: _Sweep) -> None:
    assert set(
        alloc_sweep(
            lambda node: setattr(node, "text", _LONG_TEXT),
            lambda: cast("turbohtml.Element", turbohtml.parse("<style></style>").select_one("style")),
        )
    ) == {"MemoryError"}


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda node: node.inner_html, id="inner-html"),
        pytest.param(lambda node: node.inner_xml, id="inner-xml"),
        pytest.param(lambda node: node.serialize(), id="serialize"),
        pytest.param(lambda node: node.to_markdown(), id="markdown"),
        pytest.param(lambda node: node.to_text(), id="text"),
    ],
)
def test_lazy_text_serialization_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, call: Callable[[turbohtml.Node], object]
) -> None:
    assert set(alloc_sweep(call, lambda: turbohtml.parse_fragment(f"<p>{'text' * 2048}</p>").children[0])) == {
        "MemoryError"
    }


if TYPE_CHECKING:
    from collections.abc import Callable

# three compounds, two arms, a forgiving :is() list and a relative :has() argument grow every parser buffer; the
# tag-subject selectors build the document's element index
_SELECTOR: Final[str] = "main > p[zq] a, :is(b, i, [zq]) :has(> a)"


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda document: document.select(_SELECTOR), id="select"),
        pytest.param(lambda document: document.select_one(_SELECTOR), id="select-one"),
        pytest.param(lambda document: document.select("b"), id="select-tag-index"),
        pytest.param(lambda document: document.select("p b"), id="select-index"),
        pytest.param(lambda document: document.select_one("p b"), id="select-one-index"),
        pytest.param(lambda document: document.find_all("b"), id="find-all-index"),
    ],
)
def test_selector_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, call: Callable[[turbohtml.Document], object]
) -> None:
    assert set(alloc_sweep(call, _document)) == {"MemoryError"}


def _document() -> turbohtml.Document:
    # a fresh document per run, so the compiled-selector cache of one run cannot skip the parser in the next
    return turbohtml.parse("<!DOCTYPE html><main><p zq=1><a>t</a><b>u</b></p></main>")


_AB: Final[re.Pattern[str]] = re.compile(r"ab")
# more code points than the largest arena block holds, so realizing the span always allocates
_BIG: Final[str] = "a" * 70_000


def _markdown(markup: str, name: str) -> pytest.ParameterSet:
    return pytest.param(lambda node: node.to_markdown(), lambda: parse(markup), id=f"markdown-{name}")


def _big_paragraph() -> turbohtml.Element:
    return cast("turbohtml.Element", parse(f"<p>{_BIG}</p><i>b</i>").select_one("p"))


def _big_text() -> turbohtml.Text:
    return cast("turbohtml.Text", _big_paragraph().children[0])


def _split_paragraph() -> turbohtml.Element:
    paragraph = _big_paragraph()
    paragraph.append(turbohtml.Text("b"))
    return paragraph


def _range(*, across: bool) -> turbohtml.Range:
    paragraph = _big_paragraph()
    text = paragraph.children[0]
    boundary = turbohtml.Range(text, 1)
    if across:
        boundary.set_end(cast("turbohtml.Element", paragraph.next_sibling), 0)
    else:
        boundary.set_end(text, 5)
    return boundary


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("call", "setup"),
    [
        pytest.param(lambda node: node.canonicalize(), lambda: parse(f"<p>{_BIG}</p>"), id="c14n"),
        pytest.param(lambda node: node.canonicalize(), lambda: parse_xml(f"<r>{_BIG}</r>"), id="c14n-xml"),
        pytest.param(
            lambda node: node.serialize(Html(layout=Indent())),
            lambda: parse(f"<div><p>a</p>{_BIG}<p>b</p></div>"),
            id="indent",
        ),
        pytest.param(lambda node: node.serialize(), lambda: parse(f"<pre>{_BIG}</pre>"), id="pre-newline"),
        pytest.param(lambda node: node.to_source(), lambda: parse(f"<pre>{_BIG}</pre>"), id="lossless"),
        pytest.param(
            lambda node: node.serialize(Html(layout=Minify(collapse_whitespace=True))),
            lambda: parse(f"<p>{_BIG}</p>"),
            id="minify",
        ),
        pytest.param(
            lambda node: node.serialize(Html(layout=Minify(omit_optional_tags=True))),
            lambda: parse(f"<body>{_BIG}</body>"),
            id="minify-body",
        ),
        pytest.param(
            lambda node: node.serialize(Html(layout=Minify(minify_js=JSMinify()))),
            lambda: parse(f"<script>{_BIG}</script>"),
            id="minify-js",
        ),
        pytest.param(
            lambda node: node.serialize(Html(layout=Minify(minify_css=CSSMinify()))),
            lambda: parse(f"<style>{_BIG}</style>"),
            id="minify-css",
        ),
        pytest.param(lambda node: node.find("p", text=_AB), lambda: parse(f"<p>a<b>{_BIG}</b></p>"), id="find"),
        _markdown(f"<p><em>{_BIG}.</em>b</p>", "flank"),
        _markdown(f"<p><em>a.</em>{_BIG}</p>", "after"),
        _markdown(f"<ul><li>{_BIG}</li></ul>", "item"),
        _markdown(f"<ul><li> <p>{_BIG}</p></li></ul>", "item-lead"),
        _markdown(f"<pre>{_BIG}</pre>", "pre"),
        _markdown(f"<p>a<br>{_BIG}</p>", "break"),
        _markdown(f"<p><b>{_BIG}</b></p>", "edge"),
        pytest.param(lambda text: setattr(text, "data", "b"), _big_text, id="set-data"),
        pytest.param(
            lambda pair: pair[0].equals(pair[1]),
            lambda: (parse(f"<p>{_BIG}</p>"), parse(f"<p>{_BIG}</p>")),
            id="equals",
        ),
        pytest.param(copy.copy, _big_text, id="copy"),
        pytest.param(lambda paragraph: paragraph.normalize(), _split_paragraph, id="normalize"),
        pytest.param(lambda boundary: boundary.clone_contents(), lambda: _range(across=False), id="range-clone"),
        pytest.param(lambda boundary: boundary.extract_contents(), lambda: _range(across=True), id="range-extract"),
        pytest.param(lambda boundary: boundary.delete_contents(), lambda: _range(across=False), id="range-delete"),
        pytest.param(
            Transform(
                parse_xml(
                    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
                    '<xsl:strip-space elements="*"/>'
                    '<xsl:template match="/"><xsl:value-of select="string-length(/r)"/></xsl:template>'
                    "</xsl:stylesheet>"
                )
            ),
            lambda: parse_xml(f"<r>{_BIG}</r>"),
            id="xslt-strip-space",
        ),
    ],
)
def test_lazy_text_allocation_failure_raises_memory_error(
    alloc_sweep: _Sweep, call: Callable[[turbohtml.Node], object], setup: Callable[[], turbohtml.Node]
) -> None:
    assert set(alloc_sweep(call, setup)) == {"MemoryError"}


_ARTICLE: Final[str] = f"<html><body><article><p>{_BIG},</p></article></body></html>"
_EMPTY_CONTENT: Final[XMLSchema] = XMLSchema(
    '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">'
    '<xs:element name="r"><xs:complexType><xs:sequence/></xs:complexType></xs:element>'
    "</xs:schema>"
)


def _observed_text() -> tuple[turbohtml.Text, MutationObserver]:
    text = _big_text()
    observer = MutationObserver()
    observer.observe(text, character_data=True, character_data_old_value=True)
    return text, observer


def _set_observed_data(pair: tuple[turbohtml.Text, MutationObserver]) -> str:
    pair[0].data = "b"
    return pair[0].data


def _collapse_after_failed_render(document: turbohtml.Document) -> str:
    # a render that fails to realize the text leaves the node without it, and the next walk must not read it
    with contextlib.suppress(MemoryError):
        document.canonicalize()
    return collapse_whitespace_node(document).serialize()


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("call", "setup"),
    [
        pytest.param(lambda document: document.main_text(), lambda: parse(_ARTICLE), id="main-text"),
        pytest.param(lambda document: document.article().text, lambda: parse(_ARTICLE), id="article"),
        pytest.param(_set_observed_data, _observed_text, id="set-data-observed"),
        pytest.param(
            lambda document: _EMPTY_CONTENT.validate(document).valid,
            lambda: parse_xml(f"<r>{_BIG}</r>"),
            id="xsd-element-only",
        ),
        pytest.param(_collapse_after_failed_render, lambda: parse(f"<p>{_BIG}  b</p>"), id="collapse-after-failure"),
    ],
)
def test_lazy_text_allocation_failure_raises_or_keeps_result(
    alloc_sweep: _Sweep, call: Callable[[_T], _R], setup: Callable[[], _T]
) -> None:
    # these walks already shrug off some failures they cannot report (a dropped readability candidate or mutation
    # record), so a run may still succeed; it must then match the unfailed result
    expected: Final[_R] = call(setup())
    outcomes: Final[set[str]] = set(alloc_sweep(call, setup, valid=lambda result: result == expected))
    assert outcomes <= {"MemoryError", "result"}
    assert "MemoryError" in outcomes


_METADATA: Final[str] = (
    '<html lang="en"><head><title>T</title><meta name="keywords" content="a, b">'
    '<meta property="og:url" content="https://example.com/a"></head>'
    f"<body><article><p>{_BIG},</p></article></body></html>"
)


@pytest.mark.fuzz_build
def test_article_metadata_allocation_failure_raises_or_keeps_result(alloc_sweep: _Sweep) -> None:
    expected: Final[_ArticleFields] = _article_fields(parse(_METADATA))
    outcomes: Final[set[str]] = set(
        alloc_sweep(_article_fields, lambda: parse(_METADATA), valid=lambda result: result == expected)
    )
    assert outcomes <= {"MemoryError", "result"}
    assert "MemoryError" in outcomes


def _article_fields(document: turbohtml.Document) -> _ArticleFields:
    article = document.article()
    return _ArticleFields(article.title, article.lang, article.canonical, article.tags)


class _ArticleFields(NamedTuple):
    title: str | None
    lang: str | None
    canonical: str | None
    tags: tuple[str, ...]


if TYPE_CHECKING:
    from collections.abc import Callable

    from turbohtml import Document

_SIBLINGS: Final[Document] = parse_xml(f"<r>{'<a/>' * 100}</r>")
# the inner predicate compares a walk over the preceding siblings with position(), which differs for each outer
# context, so each of the n^2 (sibling, position) pairs is a new context to keep a value for and the work grows as n^3
_NESTED: Final[str] = "count(//a[count(following-sibling::a[preceding-sibling::a = position()]) > 0])"
_DOUBLING: Final[Document] = parse_xml(
    '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    '<xsl:output method="text"/><xsl:param name="depth"/>'
    '<xsl:template match="/"><xsl:call-template name="split">'
    '<xsl:with-param name="level" select="$depth"/></xsl:call-template></xsl:template>'
    '<xsl:template name="split"><xsl:param name="level"/>'
    '<xsl:if test="$level &gt; 0">'
    '<xsl:call-template name="split"><xsl:with-param name="level" select="$level - 1"/></xsl:call-template>'
    '<xsl:call-template name="split"><xsl:with-param name="level" select="$level - 1"/></xsl:call-template>'
    '</xsl:if><xsl:if test="$level = 0">x</xsl:if></xsl:template></xsl:stylesheet>'
)


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("run", "expected"),
    [
        pytest.param(lambda: str(_SIBLINGS.xpath("count(//a[count(//a) > 0])")), "100.0", id="xpath"),
        pytest.param(lambda: Transform(_DOUBLING)(_SIBLINGS, depth="10"), "x" * 1024, id="xslt-apply"),
        pytest.param(lambda: Transform(_literal_sheet(100))(_SIBLINGS), "x" * 100, id="xslt-compile"),
    ],
)
def test_operation_limit_within_budget(run: Callable[[], str], expected: str) -> None:
    assert run() == expected


@pytest.mark.fuzz_build
@pytest.mark.parametrize(
    ("run", "message"),
    [
        pytest.param(
            lambda: str(_SIBLINGS.xpath(_NESTED)), r"^xpath: evaluation exceeded the operation limit$", id="xpath"
        ),
        pytest.param(
            lambda: Transform(_DOUBLING)(_SIBLINGS, depth="17"),
            r"^xslt: [a-z ]+ exceeded the operation limit of \d+$",
            id="xslt-apply",
        ),
        pytest.param(
            lambda: Transform(_value_of_sheet(_NESTED))(_SIBLINGS),
            r"^xslt: expression error \(evaluation exceeded the operation limit\)$",
            id="xslt-select",
        ),
        pytest.param(
            lambda: Transform(_literal_sheet(200_000))(_SIBLINGS),
            r"^xslt: compiling the stylesheet exceeded the operation limit of \d+$",
            id="xslt-compile",
        ),
    ],
)
def test_operation_limit_stops(run: Callable[[], str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        run()


def _literal_sheet(elements: int) -> Document:
    return parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:output method="text"/><xsl:template match="/">{"<e>x</e>" * elements}</xsl:template></xsl:stylesheet>'
    )


def _value_of_sheet(expression: str) -> Document:
    return parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:output method="text"/>'
        f'<xsl:template match="/"><xsl:value-of select="{expression.replace(">", "&gt;")}"/></xsl:template>'
        "</xsl:stylesheet>"
    )


if TYPE_CHECKING:

    class _Runtime(Protocol):
        def path(self) -> str: ...


_CONSUME: Final[str] = """
import sys
from pathlib import Path
from typing import Final
from fuzz.atheris_header import split_header
from fuzz.atheris_targets import public_targets
_TARGET: Final = next(target for target in public_targets() if target.name == sys.argv[1])
header, payload = split_header(Path(sys.argv[2]).read_bytes())
_TARGET.run(payload, header)
"""  # simplint: ignore[single-user-constant]  # moving it into the test trips Ruff PLR0914 (19 locals > 15)

# the window results go to preallocated slots, since an append would allocate inside the window and take the failure
_FAIL: Final[str] = """
import sys
from pathlib import Path
from fuzz.atheris_runtime import failure_hook, rejecting_callback
from fuzz.atheris_targets import public_targets
target = next(target for target in public_targets() if target.name == sys.argv[1])
hook = failure_hook()
windows = [None, None]
def inject(position):
    windows[position == 0] = window = hook(position)
    return window
rejecting_callback(
    target.run,
    target.exceptions,
    lambda: None,
    inject,
    lossy_on_allocation_failure=target.lossy_on_allocation_failure,
)(Path(sys.argv[2]).read_bytes())
assert windows[1][1], windows
"""


_LIST: Final[str] = """
import json
from fuzz.generation_targets import encoding_observation, generation_targets
assert encoding_observation(b"<p>\\xe9</p>", "windows-1252") == "é"
assert [target.name for target in generation_targets("windows-1252")] == [
    "markdown-source", "markdown-html", "encoding-bytes"
]
from fuzz.atheris_targets import owner_inventory, public_targets
print(json.dumps({"owners": len(owner_inventory()), "targets": [target.name for target in public_targets()]}))
"""  # simplint: ignore[single-user-constant]  # moving it into the test trips Ruff PLR0914 (19 locals > 15)


_GENERATION_COUNTS: Final[MappingProxyType[str, tuple[str, ...]]] = MappingProxyType({
    "encoding": ("--count", "0", "--sweep")
})  # simplint: ignore[single-user-constant]  # moving it into the test trips Ruff PLR0914 (19 locals > 15)
_FALLBACK_PAYLOADS: Final[MappingProxyType[str, bytes]] = MappingProxyType({
    "css-translate": b"p.x",
    "javascript": b'consume("kept",external);',
})  # simplint: ignore[single-user-constant]  # moving it into the test trips Ruff PLR0914 (19 locals > 15)


_NATIVE_ATHERIS_SKIP: Final[pytest.MarkDecorator] = pytest.mark.skipif(
    sys.platform != "linux" or importlib.util.find_spec("atheris") is None,
    reason="Atheris's native runtime requires its optional Linux wheel",
)


@pytest.mark.atheris_native
@pytest.mark.oracle
@_NATIVE_ATHERIS_SKIP
def test_atheris_public_consumers_run_with_native_coverage(tmp_path: Path) -> None:
    runtime: Final[_Runtime] = cast("_Runtime", importlib.import_module("atheris"))
    library: Final[Path] = build_runtime(Path(runtime.path()) / "libclang_rt.fuzzer_no_main.a", tmp_path / "runtime")
    environment: Final[dict[str, str]] = {
        **os.environ,
        "LD_PRELOAD": str(library),
        "PYTHONPATH": str(Path(__file__).parents[3] / "tools"),
        "GCOV_PREFIX": str(tmp_path / "inventory-gcda"),
    }
    inventory: Final[CompletedProcess[str]] = run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed interpreter and owned modules.
        [sys.executable, "-c", _LIST],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    targets = json.loads(inventory.stdout)
    assert (targets["owners"], len(targets["targets"])) == (225, 34)
    generated_seeds: Final[dict[str, bytes]] = {}
    for profile in (  # simplint: ignore[loop-in-test]  # one seed map is shared by later per-target runs
        "html",
        "xml",
        "css-stylesheet",
        "markdown-source",
        "markdown-html",
        "encoding",
    ):
        generated: Final[Path] = tmp_path / (f"generated-{profile}")
        run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed interpreter and finite production sweep.
            [
                sys.executable,
                "-m",
                "fuzz.atheris_corpora",
                "--profile",
                profile,
                *_GENERATION_COUNTS.get(profile, ("--count", "1")),
                "--budget",
                "512",
                "--output",
                str(generated),
            ],
            env={**environment, "GCOV_PREFIX": str(tmp_path / (f"{profile}-generation-gcda"))},
            capture_output=True,
            check=True,
        )
        generated_manifest = json.loads((generated / "manifest.json").read_text())
        assert generated_manifest["entries"]
        assert not generated_manifest["rejected"]
        generated_seeds.update({
            entry["target"]: (generated / entry["file"]).read_bytes()
            for entry in generated_manifest["entries"]
            if entry["encoding"] is None or (entry["encoding"] == "UTF-8" and not entry["sniff"])
        })
    assert {
        "html-tokenizer",
        "xml-schema",
        "css-stylesheet",
        "markdown-source",
        "markdown-html",
        "encoding-bytes",
    } <= generated_seeds.keys()
    (tmp_path / "generated-targets.json").write_text(
        json.dumps({name: hashlib.sha256(data).hexdigest() for name, data in generated_seeds.items()}, sort_keys=True)
    )
    outcomes: Final[dict[str, dict[str, int | str]]] = {}
    for target in targets["targets"]:
        corpus: Final[Path] = tmp_path / target
        corpus.mkdir()
        seed: Final[bytes] = generated_seeds.get(target, SEED_HEADER + _FALLBACK_PAYLOADS.get(target, "水😀".encode()))
        (corpus / "utf8").write_bytes(seed)
        counters: Final[Path] = tmp_path / f"{target}-gcda"
        run(  # ruff: ignore[subprocess-without-shell-equals-true] - public callback and private native counters.
            [sys.executable, "-c", _CONSUME, target, str(corpus / "utf8")],
            env={**environment, "GCOV_PREFIX": str(counters)},
            capture_output=True,
            check=True,
        )
        result = run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed interpreter and finite public corpus.
            [
                sys.executable,
                "-m",
                "fuzz.atheris_targets",
                "--target",
                target,
                "--corpus",
                str(corpus),
                "-atheris_runs=8",
                "-seed=1",
                "-max_len=64",
                "-detect_leaks=0",
            ],
            env={**environment, "GCOV_PREFIX": str(tmp_path / f"{target}-gcda")},
            capture_output=True,
            check=False,
        )
        (tmp_path / f"{target}.log").write_bytes(result.stdout + result.stderr)
        assert result.returncode == 0, (target, result.stdout + result.stderr)
        assert b"ATHERIS_REJECTION_BRIDGE=1" in result.stderr
        assert b"Done 8" in result.stderr
        assert b"inline 8-bit counters" in result.stderr
        assert b"PC tables" in result.stderr
        assert b"cov:" in result.stderr
        assert b"ft:" in result.stderr
        assert b"Coverage symbols are being provided by a library other than libFuzzer" not in result.stderr
        manifest = json.loads(corpus.with_suffix(".json").read_text())
        assert (manifest["target"], bool(manifest["exports"])) == (
            target,
            target not in {"markdown-source", "markdown-html", "encoding-bytes"},
        )
        native_counters: Final[tuple[Path, ...]] = tuple(counters.rglob("*.gcda"))
        assert native_counters, target
        outcomes[target] = {
            "exit": result.returncode,
            "corpus": str(corpus),
            "native_counter_files": len(native_counters),
        }
    (tmp_path / "public-targets.json").write_text(f"{json.dumps(outcomes, indent=2)}\n", encoding="utf-8")


@pytest.mark.atheris_native
@pytest.mark.oracle
@_NATIVE_ATHERIS_SKIP
def test_atheris_failure_header_reaches_allocator_hook(tmp_path: Path) -> None:
    runtime: Final[_Runtime] = cast("_Runtime", importlib.import_module("atheris"))
    library: Final[Path] = build_runtime(Path(runtime.path()) / "libclang_rt.fuzzer_no_main.a", tmp_path / "runtime")
    # the header fails the first PyMem allocation, and the callback must answer with MemoryError
    failing: Final[Path] = tmp_path / "failing"
    failing.write_bytes(Header(0, 1, 256).encode() + "水😀".encode())
    run(  # ruff: ignore[subprocess-without-shell-equals-true] - public callback and the real allocator hook.
        [sys.executable, "-c", _FAIL, "html-document", str(failing)],
        env={
            **os.environ,
            "LD_PRELOAD": str(library),
            "PYTHONPATH": str(Path(__file__).parents[3] / "tools"),
            "GCOV_PREFIX": str(tmp_path / "gcda"),
        },
        capture_output=True,
        check=True,
    )


_TARGET: Final[str] = """
from __future__ import annotations

import ctypes
import os
from typing import Final

__all__ = ["consume"]
_MODE: Final = os.environ["ATHERIS_CONTROL_MODE"]
_VISITS: Final = [0]
_DUMP: Final = ctypes.CFUNCTYPE(None)(("turbohtml_fuzz_dump_coverage", ctypes.CDLL(None)))


def consume(data: bytes) -> None:
    _VISITS[0] += 1
    if _VISITS[0] == 63:
        _DUMP()
    if _MODE == "reset" and _VISITS[0] == 1:
        raise UnicodeError("documented initial control")
    if _MODE == "unexpected":
        raise RuntimeError("unexpected control")
    if data == b"BENIGN_A":
        if _MODE in {"reject", "mixed"}:
            raise UnicodeError("documented control")
    elif data == b"BENIGN_B" and _MODE == "reject":
        raise UnicodeError("documented control")
"""


@_NATIVE_ATHERIS_SKIP
@pytest.mark.atheris_native
@pytest.mark.oracle
@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        pytest.param("accept", ["BENIGN_A", "BENIGN_B"], id="accept"),
        pytest.param("reject", [], id="reject"),
        pytest.param("mixed", ["BENIGN_B"], id="mixed"),
        pytest.param("reset", ["BENIGN_B"], id="reset"),
    ],
)
def test_atheris_native_corpus_rejection(tmp_path: Path, mode: str, expected: list[str]) -> None:
    result, corpus = _run_native_child(tmp_path, mode)
    assert result.returncode == 0
    assert b"ATHERIS_REJECTION_BRIDGE=1" in result.stderr
    assert b"Coverage symbols are being provided by a library other than libFuzzer" not in result.stderr
    assert b"Done 64" in result.stderr
    assert b"ATHERIS_CUSTOM_MUTATOR_BRIDGE=1" in result.stderr
    assert sorted({path.read_bytes()[HEADER_SIZE:].decode("ascii") for path in corpus.iterdir()}) == expected


def _run_native_child(tmp_path: Path, mode: str) -> tuple[CompletedProcess[bytes], Path]:
    child_source: str = """
from __future__ import annotations

import sys
from pathlib import Path

from capability_target import consume
from fuzz.atheris_driver import fuzz
from fuzz.atheris_registry import Target


def mutate(data: bytes, max_size: int, seed: int) -> bytes:
    if sys.argv[2] == "reset":
        return b"BENIGN_B"[:max_size]
    return (b"BENIGN_A", b"BENIGN_B")[seed % 2][:max_size]


fuzz(
    [Target(name="benign", callback=consume, exports=("capability_target.consume",), exceptions=(UnicodeError,))],
    ["capability_target"],
    "benign",
    [
        sys.argv[0],
        sys.argv[1],
        sys.argv[3],
        "-atheris_runs=64",
        "-seed=1",
        "-max_len=32",
        "-artifact_prefix=" + sys.argv[1] + "/",
    ],
    custom_mutator=None if sys.argv[2] == "default" else mutate,
)
"""
    archive = Path(cast("_Runtime", importlib.import_module("atheris")).path()) / "libclang_rt.fuzzer_no_main.a"
    library = build_runtime(archive, tmp_path / "build", coverage=True)
    (tmp_path / "capability_target.py").write_text(_TARGET, encoding="utf-8")
    child = tmp_path / "child.py"
    child.write_text(child_source, encoding="utf-8")
    environment = {
        **os.environ,
        "LD_PRELOAD": str(library),
        "PYTHONPATH": os.pathsep.join((str(tmp_path), str(Path(__file__).parents[3] / "tools"))),
    }
    # libFuzzer reads the seed directory but writes only new units, to the first directory
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    (seeds / "seed").write_bytes(SEED_HEADER + b"SEED")
    corpus = tmp_path / f"{mode}-corpus"
    corpus.mkdir()
    result = run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed interpreter and local control.
        [sys.executable, str(child), str(corpus), mode, str(seeds)],
        env={**environment, "ATHERIS_CONTROL_MODE": mode},
        capture_output=True,
        check=False,
    )
    (tmp_path / f"{mode}.log").write_bytes(result.stdout + result.stderr)
    return result, corpus


@_NATIVE_ATHERIS_SKIP
@pytest.mark.atheris_native
@pytest.mark.oracle
def test_atheris_native_default_mutator_runs(tmp_path: Path) -> None:
    result, _corpus = _run_native_child(tmp_path, "default")
    assert result.returncode == 0
    assert b"ATHERIS_REJECTION_BRIDGE=1" in result.stderr
    assert b"Coverage symbols are being provided by a library other than libFuzzer" not in result.stderr
    assert b"Done 64" in result.stderr


@_NATIVE_ATHERIS_SKIP
@pytest.mark.atheris_native
@pytest.mark.oracle
def test_atheris_native_unexpected_control_fails(tmp_path: Path) -> None:
    result, _corpus = _run_native_child(tmp_path, "unexpected")
    assert result.returncode != 0
    assert b"ATHERIS_REJECTION_BRIDGE=1" in result.stderr
    assert b"Coverage symbols are being provided by a library other than libFuzzer" not in result.stderr
    assert b"RuntimeError: unexpected control" in result.stdout + result.stderr
