"""
Wrong-output oracles for ``turbohtml.clean.sanitize``: the ``--mode oracle`` lane of ``tools/fuzz/fuzz.py``.

A sanitizer bug usually returns unsafe or altered markup without crashing, so each oracle compares the sanitizer with
code it does not share. ``mutation`` re-parses the output with the vendored html5lib-python and requires the tree the
sanitizer judged, less the implied table wrappers a policy omits and the attributes of reopened formatting elements the
serializer's clone budget leaves out; ``policy`` requires that re-parsed tree to obey the
random Policy that produced it; ``url`` compares each keep or drop of a URL attribute with the scheme turbohtml's WHATWG
``normalize_url`` reads from the decoded value.

A negative control proves every oracle still fires before the run starts. The run minimizes each divergence and
re-checks the re-parse ones with parse5, which tells a stale html5lib rule apart from a turbohtml mutation.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import html
import importlib.util
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple, TypeVar
from urllib.parse import quote

import html5lib
import tinycss2
from fuzz.html5lib_reference import html5lib_parser
from html5lib.constants import namespaces

from turbohtml import Comment, Element, Namespace, Node, Text, parse_fragment
from turbohtml.clean import DEFAULT_CSS_PROPERTIES, OnDisallowed, Policy, sanitize, sanitize_node
from turbohtml.extract import normalize_url

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from xml.dom.minidom import DocumentFragment as DomFragment
    from xml.dom.minidom import Element as DomElement

    from html5lib.treebuilders.base import TreeBuilder
    from tinycss2.ast import Node as CssNode

_T = TypeVar("_T")
_Check = Callable[[str], str | None]
_PolicyValue = frozenset[str] | Mapping[str, frozenset[str]] | bool | OnDisallowed

_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_DATA: Final[Path] = _ROOT / "tools" / "fuzz-data"
_NODE_DIR: Final[Path] = _ROOT / "tools" / "bench" / "node"
# sanitize(str) parses its input as a <div> fragment with scripting off (clean/sanitize.c, th_tree_parse_fragment)
_CONTEXT: Final[str] = "div"
# TH_MAX_TREE_DEPTH (dom/tree.h): past it turbohtml, Blink and Gecko flatten nesting while html5lib and parse5 do not
_DEPTH_CAP: Final[int] = 512
# meriyah's MINIMUM_COMPARED_RATIO: a run that skips more than this share compared too little to mean anything
_MIN_COMPARED_RATIO: Final[float] = 0.9
_DOM_BUILDER: Final[type[TreeBuilder]] = html5lib.getTreeBuilder("dom")
_NAMESPACE_PREFIX: Final[MappingProxyType[str, str]] = MappingProxyType({
    namespaces["svg"]: "svg",
    namespaces["mathml"]: "math",
})
_C0_OR_SPACE: Final[str] = "".join(map(chr, range(0x21)))
_SCHEME: Final[re.Pattern[str]] = re.compile(r"([a-z][a-z0-9+.-]*):")
_UNSAFE_HTML: Final[frozenset[str]] = frozenset({
    "script",
    "iframe",
    "embed",
    "object",
    "noscript",
    "noembed",
    "noframes",
    "base",
    "basefont",
    "title",
    "plaintext",
    "xmp",
    "template",
})
_SVG_ANIMATION: Final[frozenset[str]] = frozenset({
    "animate",
    "animateColor",
    "animateMotion",
    "animateTransform",
    "set",
})
_URL_ATTRS: Final[frozenset[str]] = frozenset({
    "href",
    "src",
    "action",
    "formaction",
    "xlink:href",
    "poster",
    "background",
    "cite",
    "data",
    "ping",
    "longdesc",
})
# the code points sanitize.c is_url_ignorable skips besides C0, space and DEL
_URL_IGNORABLE: Final[frozenset[str]] = frozenset("\u00ad\u200b\u200c\u200d\u2060\ufeff")
_IMPLIED_WRAPPERS: Final[frozenset[tuple[str, str]]] = frozenset({
    ("tbody", "table"),
    ("tr", "tbody"),
    ("colgroup", "table"),
})
# the WHATWG formatting elements: the tree builder reopens only these, so only they are copies carrying attributes
_FORMATTING: Final[frozenset[str]] = frozenset({
    "a",
    "b",
    "big",
    "code",
    "em",
    "font",
    "i",
    "nobr",
    "s",
    "small",
    "strike",
    "strong",
    "tt",
    "u",
})


def main() -> int:
    # Return 0 when every oracle agrees, 1 on a failing finding, 2 when the run proved nothing.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=float, default=1.0, help="generation budget after the seed pass")
    parser.add_argument("--rng-seed", type=int, default=0)
    parser.add_argument("--repro", type=Path, required=True, help="each input is written here before it runs")
    parser.add_argument("--report", type=Path, required=True, help="JSON file receiving every finding with its repro")
    args = parser.parse_args()

    if blind := [name for name, fired in _negative_controls() if not fired]:
        print(f"BLIND ORACLE: the negative control did not fire for {', '.join(blind)}", file=sys.stderr)
        return 2
    rng = random.Random(args.rng_seed)
    run = _Run(args.repro)
    seeds = _seeds(rng)
    for markup in seeds:
        for policy in (Policy(), Policy.relaxed(), _draw_policy(rng)):
            run.markup(markup, policy)
    for wpt_markup, wpt_policy in _wpt_cases():
        run.markup(wpt_markup, wpt_policy)
    tokens = _dictionary_tokens()
    deadline = time.monotonic() + args.minutes * 60
    while time.monotonic() < deadline:
        if (draw := rng.random()) < 0.5:
            run.markup(_mutagen(rng, seeds), _draw_policy(rng))
        elif draw < 0.75:
            run.markup(_splice(rng, rng.choice(seeds), tokens), _draw_policy(rng))
        else:
            run.url(*_url_case(rng))
    print(f"oracle: {dict(run.stats)}")
    if run.stats["compared"] < _MIN_COMPARED_RATIO * (run.stats["compared"] + run.stats["skipped"]):
        print(f"VACUOUS RUN: compared below {_MIN_COMPARED_RATIO:.0%} of attempted cases", file=sys.stderr)
        return 2
    findings = _confirm_with_parse5(run.minimized())
    args.report.write_text(f"{json.dumps([dataclasses.asdict(finding) for finding, _ in findings], indent=2)}\n")
    for finding, _ in findings:
        # only a hash reaches the log: the repro may be an unreported bypass (DESIGN-v2 decision D5)
        digest = hashlib.sha256(finding.signature.encode()).hexdigest()[:12]
        print(f"FINDING {finding.oracle} {digest} x{finding.hits} parse5={finding.parse5}", file=sys.stderr)
    print(f"{len(findings)} finding(s) written to {args.report}")
    failing_oracles = frozenset({"mutation", "string-path", "policy", "url-unsafe", "decode"})
    return int(any(finding.oracle in failing_oracles for finding, _ in findings))


def _negative_controls() -> Iterator[tuple[str, bool]]:
    # Feed each oracle a known-bad output and report whether it fired.
    #
    # Modeled on DOMPurify's ``ADD_ATTR: ['onerror']`` control (test/fuzz/sanitize.fast-check.js:357-376) and Fuzzilli's
    # startup tests: an oracle that stops detecting fails the run instead of passing silently.
    escaped = parse_fragment("<p>&lt;img src=x onerror=alert(1)&gt;</p>", _CONTEXT, positions=False)
    # a serializer that forgets to escape text, the SI7 class of MutaGen's detectors
    yield "mutation", _mutation_detail(escaped, html.unescape(escaped.inner_html), Policy()) is not None
    select = parse_fragment("<select><option>&lt;b&gt;x</option></select>", _CONTEXT, positions=False)
    yield "mutation in select", _mutation_detail(select, html.unescape(select.inner_html), Policy()) is not None
    yield "policy on*", "event handler img@onerror" in _violations("<img onerror=alert(1)>", Policy())
    yield "policy url", "url a@href" in _violations('<a href="java&#x09;script:alert(1)">x</a>', Policy())
    animation = Policy(tags=frozenset({"svg", "animate"}), attributes={"*": frozenset({"attributeName", "to"})})
    yield "policy baseline", "baseline element svg:animate" in _violations("<svg><animate to=x>", animation)
    yield "policy css", "dangerous css in b@style" in _violations('<b style="x:expr/**/ession(1)">', Policy())
    yield "url unsafe keep", _url_verdict("javascript:alert(1)", kept=True, policy=Policy()) == "url-unsafe"
    yield "url strict drop", _url_verdict("https://example.com/", kept=False, policy=Policy()) == "url-strict"
    relative = Policy(allow_relative_urls=True)
    yield (
        "url hidden scheme drop is not strict",
        _url_verdict("java\u200bscript:x", kept=False, policy=relative) is None,
    )
    yield (
        "url hidden scheme keep is unsafe",
        _url_verdict("java\u200bscript:x", kept=True, policy=relative) == "url-unsafe",
    )
    yield "css selector prelude is inert", not _css_danger("javascript:{}")
    yield "css empty selector is inert", not _css_danger("{list-style-image:'javascript:';}")
    yield "css string literal is inert", not _css_danger("E{list-style-image:'javascript:';}")
    yield "css unknown URL lookalike is inert", not _css_danger("E{list-style-image:Burl('javascript:');}")
    yield "css import prelude is live", _css_danger("@import url(javascript:x);")
    yield "css import string is live", _css_danger("@import 'javascript:x';")
    yield "css declaration is live", _css_danger("a{b:url(javascript:x)}")
    yield "css quoted URL is live", _css_danger("a{b:url('javascript:x')}")
    table = Policy(tags=frozenset({"table", "td"}))
    yield (
        "implied table wrappers are structural",
        not _violations("<table><tbody><tr><td></td></tr></tbody></table>", table),
    )
    yield (
        "attributed table wrapper is disallowed",
        "element html:tbody not allowed" in _violations("<table><tbody id=x></tbody></table>", table),
    )


def _mutation_detail(tree: Node, serialized: str, policy: Policy) -> str | None:
    # Describe where the independent re-parse of ``serialized`` first departs from ``tree``, or return None.
    #
    # The description names node shapes, not their text, so divergences that differ only in payload share a signature.
    # html5lib-python and parse5 8.0 predate the customizable <select> parsing the pinned WPT corpus expects
    # (tests/conformance/data/wpt_html_tree.json keeps <select><div>), so only turbohtml can re-parse a select
    if any(element.tag == "select" and element.namespace is Namespace.HTML for element in _elements(tree)):
        reference = "turbohtml-reparse"
        bar = "| "
        reparsed = _normalized_dump(parse_fragment(serialized, _CONTEXT, positions=False, scripting=True), policy)
    else:
        reference = "html5lib"
        dom = _reparse(serialized)
        _unwrap_omitted(dom, policy)
        # It nests fragment children one column deeper than the .dat files. Shifting its lines back would also shift a
        # text or attribute continuation line that starts with a bar, so the turbohtml side is dumped at its columns.
        bar = "|  "
        reparsed = "\n".join(_DOM_BUILDER(namespaceHTMLElements=False).testSerializer(dom).split("\n")[1:])
    expected = "\n".join(_dump_turbohtml(tree.children, policy, layout=_DumpLayout(bar=bar)))
    if expected == reparsed or _clone_budget_explains(tree, policy, reparsed, bar):
        return None
    return next(
        f"turbohtml {_shape(want)} != {reference} {_shape(got)}"
        for want, got in zip([*expected.split("\n"), None], [*reparsed.split("\n"), None], strict=False)
        if want != got
    )


def _clone_budget_explains(tree: Node, policy: Policy, reparsed: str, bar: str) -> bool:
    # Whether the re-parse departs from ``tree`` only where the serializer left every attribute of a reopened
    # formatting element out, as its clone budget does (docs/explanation/serialization.rst), at a point that budget
    # could be spent.
    #
    # Each pass drops the attributes of the element whose attribute line the dumps first part at, so a copy written
    # with only some of its attributes, or with altered ones, still parts the dumps on the next pass.
    lines = reparsed.split("\n")
    bare: frozenset[Element] = frozenset()
    while True:
        owners: list[Element | None] = []
        dumped = [
            (line, owner)
            for entry, owner in zip(
                _dump_turbohtml(tree.children, policy, layout=_DumpLayout(bar=bar, bare=bare, owners=owners)),
                owners,
                strict=True,
            )
            for line in entry.split("\n")
        ]
        if len(dumped) == len(lines) and all(line == got for (line, _), got in zip(dumped, lines, strict=True)):
            return _clone_budget_refuses(tree, policy, bare)
        owner = next(
            (owner for (line, owner), got in zip(dumped, [*lines, *[None] * len(dumped)], strict=False) if line != got),
            None,
        )
        if owner is None or owner.namespace is not Namespace.HTML or owner.tag not in _FORMATTING:
            return False
        bare |= {owner}


def _clone_budget_refuses(tree: Node, policy: Policy, bare: frozenset[Element]) -> bool:
    # Whether serialize/internal.h ser_open_clone_refused could refuse the attributes of every element in ``bare``.
    #
    # It writes the first copy of a value set in full, and a later one when the attributes cost no more than the
    # allowance plus the output so far, less twice what earlier copies wrote. Python cannot tell a copy from an element
    # the source wrote, so this bounds that budget from above: text and markup give a floor on the output, and every
    # earlier formatting element with attributes counts as a copy with each character escaped at its longest.
    written = 0
    value_sets: set[tuple[str, str, tuple[tuple[str, str], ...]]] = set()
    copied = 0
    allowance = 256  # TH_CLONE_ALLOWANCE (dom/tree.h), what a serializer lends copies before its output funds them
    for node in _written_nodes(tree, policy):
        if isinstance(node, Text):
            written += len(node.data)
        elif isinstance(node, Comment):
            written += len("<!---->") + len(node.data)
        elif isinstance(node, Element):
            attrs = tuple((name, _attr_text(value)) for name, value in node.attrs.items())
            value_set = (node.namespace.value, node.tag, attrs)
            written += len("<") + len(node.tag)
            if node in bare:
                cost = sum(len(name.encode()) + len(value) for name, value in attrs)
                if value_set not in value_sets or cost <= allowance + written - 2 * copied:
                    return False
            else:
                written += sum(len(' =""') + len(name) + len(value) for name, value in attrs)
                if node.namespace is Namespace.HTML and node.tag in _FORMATTING:
                    copied += sum(
                        len(' =""') + len(name) + len(value) + 5 * sum(map(value.count, '&"<>\xa0'))
                        for name, value in attrs
                    )
            value_sets.add(value_set)
            written += len(">")
    return True


def _written_nodes(tree: Node, policy: Policy) -> Iterator[Node]:
    # Yield the nodes the serializer writes, in the order it writes their start, as _dump_turbohtml walks them. A stack
    # of walks instead of nested generators, as a tree up to _DEPTH_CAP deep would pass Python's recursion limit.
    walks = [_unwrapped(tree.children, None, policy)]
    while walks:
        if (node := next(walks[-1], None)) is None:
            walks.pop()
            continue
        yield node
        if isinstance(node, Element):
            holder = node.children[0] if node.namespace is Namespace.HTML and node.tag == "template" else node
            walks.append(_unwrapped(holder.children, holder, policy))


def _normalized_dump(tree: Node, policy: Policy) -> str:
    # A carriage return reaches the tree only from a character reference, which the serializer writes as ``&#13;`` and
    # every parser reads back as CR, so the dump keeps it instead of folding it to LF.
    return "\n".join(_dump_turbohtml(tree.children, policy))


@dataclass(frozen=True, slots=True, kw_only=True)
class _DumpLayout:
    # How _dump_turbohtml writes: the bar each node line opens with, the elements it dumps without their attributes,
    # and the list that gets, per line, the element an attribute line belongs to or None. Elements are matched by node
    # equality, as a free-threaded build hands out a new wrapper, with a new id, each time a node is reached.
    bar: str = "| "
    bare: frozenset[Element] = frozenset()
    owners: list[Element | None] | None = None


_DAT_LAYOUT: Final[_DumpLayout] = _DumpLayout()


def _dump_turbohtml(
    nodes: Sequence[Node],
    policy: Policy,
    parent: Node | None = None,
    depth: int = 0,
    layout: _DumpLayout = _DAT_LAYOUT,
) -> list[str]:
    # Render turbohtml nodes in the html5lib-tests tree format, laid out as ``layout`` says.
    #
    # Modeled on tests/dom/test_treebuilder_conformance.py ``_dump_node``. Adjacent text merges and empty text drops,
    # since no parser produces either and html5lib's ``testSerializer`` normalizes them away.
    pad = f"{layout.bar}{'  ' * depth}"
    owners = layout.owners
    out: list[str] = []
    pending_text = ""
    for node in _unwrapped(nodes, parent, policy):
        if isinstance(node, Text):
            pending_text += node.data
            continue
        if pending_text:
            _dump_line(out, owners, f'{pad}"{pending_text}"')
            pending_text = ""
        if isinstance(node, Element):
            foreign = node.namespace is not Namespace.HTML
            _dump_line(out, owners, f"{pad}<{f'{node.namespace.value} ' if foreign else ''}{node.tag}>")
            _dump_attributes(out, node, pad, layout, foreign=foreign)
            # the recursion stays in this one function, so a tree _DEPTH_CAP deep stays under Python's recursion limit
            if not foreign and node.tag == "template":
                _dump_line(out, owners, f"{pad}  content")
                content = node.children[0]
                out.extend(_dump_turbohtml(content.children, policy, content, depth + 2, layout))
            else:
                out.extend(_dump_turbohtml(node.children, policy, node, depth + 1, layout))
        elif isinstance(node, Comment):
            _dump_line(out, owners, f"{pad}<!-- {node.data} -->")
    if pending_text:
        _dump_line(out, owners, f'{pad}"{pending_text}"')
    return out


def _dump_attributes(out: list[str], element: Element, pad: str, layout: _DumpLayout, *, foreign: bool) -> None:
    if element not in layout.bare:
        for line in sorted(
            f'{pad}  {_attr_name(name, foreign=foreign)}="{_attr_text(value)}"' for name, value in element.attrs.items()
        ):
            _dump_line(out, layout.owners, line, element)


def _dump_line(out: list[str], owners: list[Element | None] | None, line: str, owner: Element | None = None) -> None:
    # A nested call appends its owners before the caller extends ``out`` with its lines, so both stay in line order.
    out.append(line)
    if owners is not None:
        owners.append(owner)


def _unwrapped(nodes: Sequence[Node], parent: Node | None, policy: Policy) -> Iterator[Node]:
    # Yield ``nodes`` with each implied table wrapper the policy omits replaced by its children, the way sanitize.c
    # unwraps it from the output. A browser re-creates the wrapper on re-parse, so the re-parse drops it here too.
    for node in nodes:
        if isinstance(node, Element) and _implied_table_wrapper_node(node, parent) and _omits_wrapper(node.tag, policy):
            yield from _unwrapped(node.children, node, policy)
        else:
            yield node


def _implied_table_wrapper_node(element: Element, parent: Node | None) -> bool:
    return (
        element.namespace is Namespace.HTML
        and not element.attrs
        and isinstance(parent, Element)
        and (element.tag, parent.tag) in _IMPLIED_WRAPPERS
    )


def _omits_wrapper(tag: str, policy: Policy) -> bool:
    return not policy.allow_html or tag not in policy.tags


def _unwrap_omitted(parent: DomFragment | DomElement, policy: Policy) -> None:
    # Post-order, so each wrapper is judged under the parent the balancer gave it, before that parent is unwrapped.
    for child in list(parent.childNodes):
        if child.nodeType == child.ELEMENT_NODE:
            _unwrap_omitted(child, policy)
            if _dom_implied_table_wrapper(child) and _omits_wrapper(child.nodeName, policy):
                for grandchild in list(child.childNodes):
                    parent.insertBefore(grandchild, child)
                parent.removeChild(child)


def _dom_implied_table_wrapper(element: DomElement) -> bool:
    parent = element.parentNode
    return (
        _NAMESPACE_PREFIX.get(element.namespaceURI or "", "html") == "html"
        and not element.hasAttributes()
        and parent is not None
        and parent.nodeType == parent.ELEMENT_NODE
        and (element.nodeName, parent.nodeName) in _IMPLIED_WRAPPERS
    )


def _attr_name(name: str, *, foreign: bool) -> str:
    # Spell a namespaced attribute on a foreign element as prefix and local name apart, the .dat way.
    return name.replace(":", " ", 1) if foreign and name.startswith(("xlink:", "xml:", "xmlns:")) else name


def _attr_text(value: str | list[str] | None) -> str:
    return " ".join(value) if isinstance(value, list) else value or ""


def _elements(root: Node) -> Iterator[Element]:
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, Element):
            yield node
        stack.extend(node.children)


def _reparse(serialized: str) -> DomFragment:
    # Parse ``serialized`` the way ``innerHTML`` assignment does: a <div> fragment with scripting on.
    parser = html5lib_parser(tree=_DOM_BUILDER, namespaceHTMLElements=False)
    return parser.parseFragment(serialized, container=_CONTEXT, scripting=True)


def _shape(line: str | None) -> str:
    if line is None:
        return "#end"
    body = line.lstrip("| ")
    if not line.startswith("|") or body.startswith('"'):
        return "#text"  # a line without the bar continues a multi-line text node
    if body.startswith("<!--"):
        return "#comment"
    return f"{body.split('>', 1)[0]}>" if body.startswith("<") else f"@{body.split('=', 1)[0]}"


def _violations(serialized: str, policy: Policy) -> list[str]:
    # List every way the independent re-parse of ``serialized`` breaks ``policy`` or the non-configurable baseline.
    #
    # Modeled on OWASP java-html-sanitizer's ``checkSafe`` (HtmlPolicyBuilderFuzzerTest.java:123-155), which walks the
    # validator.nu re-parse, generalized from its one fixed policy to the Policy under test.
    found: list[str] = []
    stack: list[DomElement] = [node for node in _reparse(serialized).childNodes if node.nodeType == node.ELEMENT_NODE]
    while stack:
        element = stack.pop()
        found += _element_violations(element, policy) + _attribute_violations(element, policy)
        stack.extend(node for node in element.childNodes if node.nodeType == node.ELEMENT_NODE)
    return found


def _element_violations(element: DomElement, policy: Policy) -> list[str]:
    namespace = _NAMESPACE_PREFIX.get(element.namespaceURI or "", "html")
    tag = element.nodeName
    gate = {"html": policy.allow_html, "svg": policy.allow_svg, "math": policy.allow_mathml}[namespace]
    found: list[str] = []
    implied_table_wrapper = _dom_implied_table_wrapper(element)
    if (tag not in policy.tags and not implied_table_wrapper) or not gate:
        found.append(f"element {namespace}:{tag} not allowed")
    if (namespace, tag) in _BASELINE_ELEMENTS:
        found.append(f"baseline element {namespace}:{tag}")
    if tag == "style" and _css_danger(
        "".join(node.data for node in element.childNodes if node.nodeType == node.TEXT_NODE)
    ):
        found.append(f"dangerous css in {namespace}:style")
    return found


_BASELINE_ELEMENTS: Final[frozenset[tuple[str, str]]] = frozenset({
    *(("html", tag) for tag in _UNSAFE_HTML),
    *(("svg", tag) for tag in _SVG_ANIMATION),
    ("svg", "script"),
})


_DECODED_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?#backslash and hex escape)\\(?P<hex>[0-9a-fA-F]{1,6})(?#optional whitespace terminator)[ \t\n\r\f]?"
    r"|(?#backslash and any other character)\\(?P<char>.)"
)

_SOURCE_PATTERN: Final[re.Pattern[str]] = re.compile(r"/\*.*?(?:\*/|$)", flags=re.DOTALL)


def _css_danger(text: str) -> bool:
    # Check CSS tokens for script-capable URLs, functions, and properties.
    decoded = _DECODED_PATTERN.sub(
        lambda match: chr(min(int(match["hex"], 16), 0x10FFFF) or 0xFFFD) if match["hex"] else match["char"], text
    )
    source = _SOURCE_PATTERN.sub("", decoded)
    return _css_declarations_danger(tinycss2.parse_declaration_list(source)) or _css_rules_danger(
        tinycss2.parse_stylesheet(source)
    )


def _css_script_url(value: str) -> bool:
    return value.strip(" \t\r\n\f\"'").lower().startswith(("javascript:", "vbscript:"))


def _css_value_danger(tokens: list[CssNode]) -> bool:
    for token in tokens:
        kind = getattr(token, "type", "")
        if kind == "url" and _css_script_url(getattr(token, "value", "")):
            return True
        if kind == "function":
            name = getattr(token, "lower_name", "")
            arguments = getattr(token, "arguments", [])
            if name == "expression" or (name == "url" and _css_script_url(tinycss2.serialize(arguments))):
                return True
            if _css_value_danger(arguments):
                return True
    return False


def _css_declarations_danger(declarations: list[CssNode]) -> bool:
    return any(
        getattr(declaration, "type", "") == "declaration"
        and (
            getattr(declaration, "lower_name", "") in {"behavior", "-moz-binding"}
            or _css_value_danger(getattr(declaration, "value", []))
        )
        for declaration in declarations
    )


def _css_rules_danger(rules: list[CssNode]) -> bool:
    for rule in rules:
        if (kind := getattr(rule, "type", "")) == "qualified-rule":
            prelude = getattr(rule, "prelude", [])
            if not prelude or any(getattr(token, "type", "") == "string" for token in prelude):
                continue
            if _css_declarations_danger(tinycss2.parse_declaration_list(getattr(rule, "content", []))):
                return True
        elif kind == "at-rule" and _at_rule_danger(rule):
            return True
    return False


def _at_rule_danger(rule: CssNode) -> bool:
    prelude = getattr(rule, "prelude", [])
    if getattr(rule, "lower_at_keyword", "") == "import" and (
        _css_value_danger(prelude)
        or any(
            getattr(token, "type", "") == "string" and _css_script_url(getattr(token, "value", "")) for token in prelude
        )
    ):
        return True
    content = getattr(rule, "content", None)
    return content is not None and (
        _css_declarations_danger(tinycss2.parse_declaration_list(content))
        or _css_rules_danger(tinycss2.parse_rule_list(content))
    )


def _attribute_violations(element: DomElement, policy: Policy) -> list[str]:
    tag = element.nodeName
    allowed = policy.attributes.get(tag, frozenset()) | policy.attributes.get("*", frozenset())
    if tag == "a" and policy.add_link_rel:
        allowed |= {"rel"}  # add_link_rel forces rel onto every kept <a href>
    found: list[str] = []
    for name, value in element.attributes.items():
        if "*" not in allowed and name not in allowed and not name.startswith(tuple(policy.attribute_prefixes)):
            found.append(f"attribute {tag}@{name} not allowed")
        if name.lower().startswith("on"):
            found.append(f"event handler {tag}@{name}")
        if name.lower() in _URL_ATTRS and _whatwg_allows(value, policy) is False:
            found.append(f"url {tag}@{name}")
        if name.lower() == "style" and _css_danger(value):
            found.append(f"dangerous css in {tag}@style")
    return found


def _whatwg_allows(value: str, policy: Policy) -> bool | None:
    # Decide keep or drop for a URL attribute value from the scheme the WHATWG URL parser reads.
    #
    # ``normalize_url`` applies the WHATWG scheme rules and lowercases the scheme, so a scheme the parser reads leads
    # its output. None means the URL engine rejects the value, so a browser never fetches it and either decision is
    # safe.
    try:
        normalized = normalize_url(value)
    except ValueError:
        return None
    if (scheme := _SCHEME.match(normalized)) is not None:
        return scheme[1] != "javascript" and scheme[1] in policy.url_schemes
    # the WHATWG parser trims C0 and space at both ends and drops every tab and newline before reading the URL
    trimmed = value.strip(_C0_OR_SPACE).replace("\t", "").replace("\n", "").replace("\r", "")
    if not (policy.allow_relative_urls or (policy.allow_fragment_urls and trimmed.startswith("#"))):
        return False
    # the documented hidden-scheme rule (docs/explanation/sanitizing.rst) also refuses a relative value that spells a
    # refused scheme once its URL-ignorable and non-ASCII code points are dropped, as DOMPurify and bleach do
    hidden = _hidden_scheme(value)
    return hidden is None or (hidden != "javascript" and hidden in policy.url_schemes)


def _hidden_scheme(value: str) -> str | None:
    # Mirror sanitize.c ``hidden_scheme_allowed``: the scheme a value spells without ignorable or non-ASCII points.
    scheme: list[str] = []
    for character in value:
        if character in _URL_IGNORABLE or ord(character) <= 0x20 or ord(character) == 0x7F or ord(character) >= 0x80:
            continue
        if character == ":" and scheme:
            return "".join(scheme).lower()
        if not (character.isascii() and (character.isalnum() or character in "+-.") if scheme else character.isalpha()):
            return None
        scheme.append(character)
    return None


def _url_verdict(decoded: str, *, kept: bool, policy: Policy) -> str | None:
    if (expected := _whatwg_allows(decoded, policy)) is None or expected == kept:
        return None
    return "url-unsafe" if kept else "url-strict"


class _Run:
    def __init__(self, repro: Path) -> None:
        self.repro = repro
        self.stats: Counter[str] = Counter()
        self.hits: Counter[str] = Counter()
        self.found: dict[str, tuple[_Finding, Policy, _Check | None]] = {}

    def markup(self, markup: str, policy: Policy) -> None:
        self.repro.write_text(markup, encoding="utf-8", errors="surrogatepass")
        tree = sanitize_node(parse_fragment(markup, _CONTEXT, positions=False), policy)
        if _depth(tree) >= _DEPTH_CAP:
            self.stats["skipped"] += 1
            return
        self.stats["compared"] += 1
        if (serialized := tree.inner_html) != sanitize(markup, policy):

            def string_path(markup: str) -> str | None:
                tree = sanitize_node(parse_fragment(markup, _CONTEXT, positions=False), policy)
                return (
                    None
                    if tree.inner_html == sanitize(markup, policy)
                    else "sanitize(str) != sanitize_node().inner_html"
                )

            self._record("string-path", "sanitize(str) != sanitize_node().inner_html", markup, policy, string_path)
        if (detail := _mutation_detail(tree, serialized, policy)) is not None:

            def mutation(markup: str) -> str | None:
                tree = sanitize_node(parse_fragment(markup, _CONTEXT, positions=False), policy)
                return None if _depth(tree) >= _DEPTH_CAP else _mutation_detail(tree, tree.inner_html, policy)

            self._record("mutation", detail, markup, policy, mutation)
        for violation in _violations(serialized, policy):
            self._record("policy", violation, markup, policy, _policy_check(policy, violation))

    def _record(self, oracle: str, detail: str, markup: str, policy: Policy, check: _Check | None) -> None:
        signature = f"{oracle}: {detail}"
        self.hits[signature] += 1
        if signature not in self.found:
            default: Final[Policy] = Policy()
            policy_repr: Final[str] = "Policy({})".format(
                ", ".join(
                    f"{field.name}={_value_repr(value)}"
                    for field in dataclasses.fields(Policy)
                    if (value := getattr(policy, field.name)) != getattr(default, field.name)
                )
            )
            self.found[signature] = (
                _Finding(oracle=oracle, signature=signature, markup=markup, policy=policy_repr, detail=detail),
                policy,
                check,
            )

    def url(self, element: str, attribute: str, recipe: str, source: str, policy: Policy) -> None:
        markup = (
            f'<svg><a {attribute}="{source}">x</a></svg>'
            if element == "svg"
            else f'<{element} {attribute}="{source}">x</{element}>'
        )
        self.repro.write_text(markup, encoding="utf-8", errors="surrogatepass")
        self.stats["compared"] += 1
        decoded = _attr_text(_target(parse_fragment(markup, _CONTEXT, positions=False).children).attrs.get(attribute))
        if decoded != _dom_target(_reparse(markup)).getAttribute(attribute):
            self._record("decode", recipe, markup, policy, None)
        kept = (
            attribute
            in _target(sanitize_node(parse_fragment(markup, _CONTEXT, positions=False), policy).children).attrs
        )
        if (verdict := _url_verdict(decoded, kept=kept, policy=policy)) is not None:
            self._record(verdict, recipe, markup, policy, None)

    def minimized(self) -> list[tuple[_Finding, Policy]]:
        return [
            (
                dataclasses.replace(
                    finding, markup=markup, sanitized=sanitize(markup, policy), hits=self.hits[signature]
                ),
                policy,
            )
            for signature, (finding, policy, check) in self.found.items()
            for markup in [finding.markup if check is None else _ddmin(finding.markup, check, finding.detail)]
        ]


def _depth(root: Node) -> int:
    # a loop, not recursion: a seed nested near the cap would exhaust Python's recursion limit
    deepest = 0
    stack = [(root, 1)]
    while stack:
        node, depth = stack.pop()
        deepest = max(deepest, depth)
        stack.extend((child, depth + 1) for child in node.children if isinstance(child, Element))
    return deepest


@dataclass(frozen=True, slots=True, kw_only=True)
class _Finding:
    oracle: str
    signature: str
    markup: str
    policy: str
    detail: str
    sanitized: str = ""
    hits: int = 1
    parse5: str = "n/a"


def _value_repr(value: _PolicyValue) -> str:
    if isinstance(value, OnDisallowed):
        return f"OnDisallowed.{value.name}"
    if isinstance(value, frozenset):
        return f"frozenset({sorted(value)!r})"
    if isinstance(value, Mapping):
        return f"{{{', '.join(f'{key!r}: {_value_repr(item)}' for key, item in sorted(value.items()))}}}"
    return repr(value)


def _policy_check(policy: Policy, violation: str) -> _Check:
    def check(markup: str) -> str | None:
        return violation if violation in _violations(sanitize(markup, policy), policy) else None

    return check


def _target(nodes: Sequence[Node]) -> Element:
    element = next(node for node in nodes if isinstance(node, Element))
    return _target(element.children) if element.tag == "svg" else element


def _dom_target(parent: DomFragment | DomElement) -> DomElement:
    element = next(node for node in parent.childNodes if node.nodeType == node.ELEMENT_NODE)
    return _dom_target(element) if element.nodeName == "svg" else element


def _ddmin(markup: str, check: _Check, detail: str) -> str:
    # Shrink ``markup`` to an input that still yields ``detail``, with Zeller and Hildebrandt's ddmin.
    #
    # Written, not reused: picire 21.8, the maintained Python ddmin, imports ``pkg_resources`` and fails to load on
    # 3.14.
    calls = 0
    granularity = 2
    minimize_budget = 1500
    while len(markup) >= 2 and calls < minimize_budget:
        chunk = max(len(markup) // granularity, 1)
        for start in range(0, len(markup), chunk):
            candidate = markup[:start] + markup[start + chunk :]
            calls += 1
            if check(candidate) == detail:
                markup = candidate
                granularity = max(granularity - 1, 2)
                break
        else:
            if chunk == 1:
                break
            granularity = min(granularity * 2, len(markup))
    return markup


_H5SC_PATTERN: Final[re.Pattern[str]] = re.compile(r'<div id="\d+">(.*?)//\["\'`-->\]\]>\]</div>', flags=re.DOTALL)


def _seeds(rng: random.Random) -> list[str]:
    # Collect the vendored payload corpora; a missing one is a setup error, never a silent skip.
    corpus = sorted((_ROOT / "tools" / "fuzz" / "corpus" / "sanitize").glob("*"))
    # Unwrap the H5SC vectors from the ``<div id=N>…//["'`-->]]>]</div>`` shell vectors.txt puts around each.
    text: Final[str] = _require(_DATA / "h5sc" / "vectors.txt").read_text(encoding="utf-8")
    h5sc = _H5SC_PATTERN.findall(text)
    return list(
        dict.fromkeys([
            *_dompurify_payloads(),
            *h5sc,
            *_dharma_payloads(rng),
            *(path.read_text(encoding="utf-8") for path in corpus),
        ])
    )


def _dompurify_payloads() -> list[str]:
    # Read the ``payload`` strings of DOMPurify's ESM fixture as JSON objects.
    #
    # Mirrors ``_load_payloads`` in tests/conformance/test_sanitizer_dompurify_conformance.py.
    fixture = _ROOT / "tests" / "conformance" / "DOMPurify" / "test" / "fixtures" / "expect.mjs"
    body = _require(fixture).read_text(encoding="utf-8").split("export default", 1)[1]
    decoder = json.JSONDecoder()
    index = body.index("[") + 1
    payloads: list[str] = []
    while True:
        while body[index] in " \t\r\n,":
            index += 1
        if body[index] == "]":
            return payloads
        entry, index = decoder.raw_decode(body, index)
        payloads.append(entry["payload"])


def _require(path: Path) -> Path:
    if not path.exists():
        msg = f"{path} is missing; tox -e fuzz-oracle checks out the seed submodules"
        raise FileNotFoundError(msg)
    return path


def _dharma_payloads(rng: random.Random) -> list[str]:
    # Generate payloads from Dharma's ``xss.dg`` grammar with the installed dharma package, unchanged.
    #
    # The child process takes a seed drawn from ``rng``, so the batch is reproducible from ``--rng-seed``.
    if (spec := importlib.util.find_spec("dharma")) is None or spec.origin is None:
        msg = "the dharma package, which ships xss.dg, is missing; tox -e fuzz-oracle installs it"
        raise ModuleNotFoundError(msg)
    grammar = Path(spec.origin).parent / "grammars" / "xss.dg"
    seed = str(rng.randrange(2**31))
    command = [
        sys.executable,
        "-m",
        "dharma",
        "-grammars",
        str(grammar),
        "-count",
        "200",
        "-logging",
        "40",
        "-seed",
        seed,
    ]
    output = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    return [line for line in output.splitlines() if line.strip()]


def _draw_policy(rng: random.Random) -> Policy:
    # Draw a Policy from a base allowlist plus the hazard pool most sanitizer bypasses need.
    #
    # The pool is DESIGN-v2 §4d's: foreign content, raw-text and RCDATA elements, SVG animation, ``style``, URL-bearing
    # attributes and custom schemes, since 11 of MutaGen's 16 bypasses needed a relaxed configuration.
    hazard_tags = (
        "svg",
        "math",
        "annotation-xml",
        "foreignObject",
        "desc",
        "mtext",
        "mglyph",
        "mi",
        "template",
        "xmp",
        "textarea",
        "title",
        "select",
        "option",
        "animate",
        "set",
        "style",
        "noscript",
        "iframe",
        "a",
        "form",
        "button",
        "img",
        "image",
        "use",
        "table",
        "noembed",
        "noframes",
        "listing",
        "pre",
        "plaintext",
    )
    tags = {
        *rng.sample(sorted(Policy.relaxed().tags), rng.randint(0, 12)),
        *rng.sample(hazard_tags, rng.randint(1, 8)),
    }
    return Policy(
        tags=frozenset(tags),
        attributes={
            "*": frozenset(rng.sample(_HAZARD_ATTRS, rng.randint(0, 6))),
            **{
                tag: frozenset(rng.sample(_HAZARD_ATTRS, rng.randint(1, 4)))
                for tag in rng.sample(sorted(tags), min(3, len(tags)))
            },
        },
        url_schemes=frozenset(rng.sample(_SCHEMES, rng.randint(0, 4))),
        allow_relative_urls=rng.random() < 0.5,
        allow_fragment_urls=rng.random() < 0.5,
        on_disallowed_tag=rng.choice(list(OnDisallowed)),
        strip_comments=rng.random() < 0.5,
        remove_with_content=frozenset(rng.sample(hazard_tags, rng.randint(0, 3))),
        css_properties=DEFAULT_CSS_PROPERTIES | {"background-image", "list-style-image", "behavior"},
        attribute_prefixes=frozenset({"data-"}) if rng.random() < 0.3 else frozenset(),
        allow_html=rng.random() < 0.9,
        allow_svg=rng.random() < 0.8,
        allow_mathml=rng.random() < 0.8,
    )


_HAZARD_ATTRS: Final[tuple[str, ...]] = (
    *sorted(_URL_ATTRS),
    "style",
    "onerror",
    "onclick",
    "attributeName",
    "from",
    "to",
    "values",
    "encoding",
    "id",
    "name",
    "title",
    "class",
    "is",
    "rel",
    "type",
)
_SCHEMES: Final[tuple[str, ...]] = (
    "http",
    "https",
    "mailto",
    "data",
    "javascript",
    "vbscript",
    "ftp",
    "tel",
    "x-custom",
)


def _wpt_cases() -> Iterator[tuple[str, Policy]]:
    # Yield each WPT sanitizer-api ``#data`` input with its ``#config`` mapped onto a Policy.
    #
    # The block split follows tools/generate_wpt_tree_corpus.py ``_parse_file``. Only ``elements`` and ``attributes``
    # have a Policy field to map to; a case naming neither runs under the default Policy.
    for path in sorted(_require(_DATA / "wpt" / "sanitizer-api").glob("*.sub.dat")):
        for block in path.read_text(encoding="utf-8").split("#data\n")[1:]:
            data, _, rest = block.partition("\n#")
            config = json.loads(rest.partition("\n")[2].partition("\n#")[0]) if rest.startswith("config\n") else {}
            tags = [entry if isinstance(entry, str) else entry["name"] for entry in config.get("elements", [])]
            attributes = [entry if isinstance(entry, str) else entry["name"] for entry in config.get("attributes", [])]
            yield (
                data.replace("{{host}}", "example.com"),
                Policy(
                    tags=frozenset(tags) if tags else Policy().tags,
                    attributes={"*": frozenset(attributes)} if attributes else Policy().attributes,
                ),
            )


_DICTIONARY_TOKENS_PATTERN: Final[re.Pattern[str]] = re.compile(r"\\(x[0-9a-fA-F]{2}|.)")

_DICTIONARY_TOKENS_PATTERN_2: Final[re.Pattern[str]] = re.compile(r'"(.*)"\s*$')


def _dictionary_tokens() -> list[str]:
    # Read the google/fuzzing html, svg, mathml and css AFL dictionaries, the set jsoup concatenates into combo.dict.
    #
    # Entries are ``name="value"`` lines with ``\\``, ``\"`` and ``\xNN`` escapes, which AFL's ``load_extras_file``
    # decodes the same way.
    return [
        _DICTIONARY_TOKENS_PATTERN.sub(
            lambda escape: chr(int(escape[1][1:], 16)) if len(escape[1]) == 3 else escape[1], match[1]
        )
        for name in ("html", "svg", "mathml", "css")
        for line in _require(_DATA / "google-fuzzing" / "dictionaries" / f"{name}.dict")
        .read_text(encoding="utf-8")
        .splitlines()
        if not line.lstrip().startswith("#") and (match := _DICTIONARY_TOKENS_PATTERN_2.search(line)) is not None
    ]


def _mutagen(rng: random.Random, seeds: Sequence[str]) -> str:
    # Build an mXSS candidate inside-out from a trigger, the MutaGen generator (Klein and Johns, IEEE S&P 2024).
    #
    # ias-tubs/HTML_parsing_differentials carries no license, so this re-implements mutagen/lib/gen.ml from its
    # structure: up to 25 weighted actions wrap the trigger, an action family's odds decay with use (``decr``), and a
    # result of 7 or fewer steps, or mostly uninteresting ones, is drawn again. Vendored seed payloads join the three
    # MutaGen triggers.
    triggers = ("<img src=x onerror=mxss(1)>", "<image src=x onerror=mxss(1)>", "<script>mxss(1)</script>")
    while True:
        counts: Counter[str] = Counter()
        markup = rng.choice((*triggers, rng.choice(seeds)))
        steps = interesting = 0
        while (
            steps < 25 and (action := _weighted(rng, [(name, weight(counts)) for name, weight in _ACTIONS])) != "stop"
        ):
            counts[action] += 1
            markup = _apply(rng, action, markup)
            interesting += action in {"open_tag", "enclose_tag", "enclose_tag_attribute"}
            steps += 1
        if steps >= 7 and interesting * 3 >= steps:
            return markup


# gen.ml Action.gen, with its comment, CDATA and URI-encoding variants folded into one family each and their weights
# summed; ``decr p c`` there is p ** (c + 1)
_ACTIONS: Final[tuple[tuple[str, Callable[[Counter[str]], float]], ...]] = (
    ("open_tag", lambda _counts: 1.0),
    ("self_closing_tag", lambda _counts: 1.0),
    ("enclose_tag", lambda _counts: 1.0),
    ("enclose_tag_attribute", lambda _counts: 0.75),
    ("close_tag", lambda counts: max(1.0, 0.1 * counts["open_tag"])),
    ("xml_comment", lambda counts: 5 * 0.125 ** (counts["xml_comment"] + 1)),
    ("js_comment", lambda counts: 0.01 ** (counts["js_comment"] + 1) + 2 * 0.005 ** (counts["js_comment"] + 1)),
    ("uri_encode", lambda counts: 0.0005 ** (counts["uri_encode"] + 1) + 0.0001 ** (counts["uri_encode"] + 1)),
    ("xml_encode", lambda counts: 0.025 ** (counts["xml_encode"] + 1)),
    ("cdata", lambda counts: 3 * 0.05 ** (counts["cdata"] + 1)),
    ("angle_bracket", lambda _counts: 0.2),
    ("parsing_directive", lambda _counts: 0.05),
    ("quote", lambda _counts: 0.25),
    ("space", lambda _counts: 1.0),
    ("stop", lambda _counts: 0.05),
)


def _weighted(rng: random.Random, choices: Sequence[tuple[_T, float]]) -> _T:
    return rng.choices([choice for choice, _ in choices], weights=[weight for _, weight in choices])[0]


def _apply(rng: random.Random, action: str, inner: str) -> str:
    # Wrap ``inner`` with one action as gen.ml's ``Operation.print`` renders it, placed before or after at random.
    tag = _weighted(
        rng,
        (
            ("div", 1.0),
            ("span", 1.0),
            ("title", 1.0),
            ("form", 1.0),
            ("dfn", 1.0),
            ("header", 1.0),
            ("p", 0.5),
            ("br", 0.5),
            ("a", 1.0),
            ("style", 1.0),
            ("noscript", 1.0),
            ("table", 0.25),
            ("td", 0.25),
            ("tr", 0.25),
            ("colgroup", 0.25),
            ("svg", 1.0),
            ("foreignobject", 1.0),
            ("desc", 1.0),
            ("path", 1.0),
            ("math", 1.0),
            ("mtext", 0.5),
            ("mglyph", 0.5),
            ("mi", 0.25),
            ("mo", 0.25),
            ("mn", 0.25),
            ("ms", 0.25),
            ("annotation-xml", 0.33),
            ('annotation-xml encoding="text/html"', 0.33),
            ('annotation-xml encoding="application/xhtml+xml"', 0.33),
            ("select", 1.0),
            ("input", 1.0),
            ("option", 1.0),
            ("textarea", 1.0),
            ("keygen", 1.0),
            ("xmp", 1.0),
            ("noembed", 1.0),
            ("listing", 1.0),
            ("li", 0.5),
            ("ul", 0.5),
            ("pre", 1.0),
            ("var", 1.0),
            ("dl", 0.5),
            ("dt", 0.5),
            ("font", 1.0),
            ("plaintext", 1.0),
            ("noframes", 1.0),
            ("iframe", 1.0),
            ("object", 0.5),
            ("embed", 0.5),
            ("frameset", 0.5),
        ),
    )
    attrs = "".join(
        _attribute(rng, rng.choice(("foo", "bar", "baz", "abc", "xyz")))
        for _ in range(_weighted(rng, ((0, 1.0), (1, 0.5), (2, 0.25))))
    )
    match action:
        case "enclose_tag":
            wrapped = f"<{tag}{attrs}>{inner}</{tag.split(' ', 1)[0]}>"
        case "enclose_tag_attribute":
            wrapped = f"<{tag}{attrs}{_attribute(rng, inner)}{'/' if rng.random() < 1 / 3 else ''}>"
        case "xml_comment":
            wrapped = rng.choice((
                f"<!--{inner}-->",
                f"<!--{inner}--!>",
                f"<!--{inner}",
                f"{inner}<!--",
                f"-->{inner}",
                f"{inner}--!>",
            ))
        case "js_comment":
            wrapped = _weighted(rng, ((f"/*{inner}*/", 0.5), (f"/*{inner}", 0.25), (f"{inner}*/", 0.25)))
        case "uri_encode":
            # encodeURIComponent keeps only the unreserved marks, encodeURI also the reserved set
            wrapped = quote(inner, safe=_weighted(rng, (("-_.!~*'()", 5.0), (";,/?:@&=+$#-_.!~*'()", 1.0))))
        case "xml_encode":
            wrapped = html.escape(inner).replace("&#x27;", "&apos;")
        case "cdata":
            wrapped = rng.choice((f"<![CDATA[{inner}]]>", f"<![CDATA[{inner}", f"{inner}]]>"))
        case _:
            piece = {
                "open_tag": f"<{tag}{attrs}>",
                "self_closing_tag": f"<{tag}{attrs}/>",
                "close_tag": f"</{tag.split(' ', 1)[0]}>",
                "angle_bracket": rng.choice(("<", ">")),
                "parsing_directive": "<!",
                "quote": _weighted(rng, (("'", 0.4), ("&apos;", 0.1), ('"', 0.4), ("&quot;", 0.1))),
            }.get(action, " ")
            wrapped = piece + inner if rng.random() < 0.5 else inner + piece
    return wrapped


def _attribute(rng: random.Random, value: str) -> str:
    # One attribute in gen.ml's ``Attribute`` forms: plain, space-after-equals or slash, then quoted per ``Quoted``.
    name = rng.choice(("id", "title", "foo", "name", "data-foo"))
    separator = _weighted(rng, ((f" {name}=", 0.9), (f" {name}= ", 0.05), (f"/{name}=", 0.05)))
    attribute_quotes = (("'", 0.4), ("&apos;", 0.05), ('"', 0.4), ("&quot;", 0.05), ("`", 0.05), ("&grave;", 0.05))
    left, right = _weighted(rng, attribute_quotes), _weighted(rng, attribute_quotes)
    return separator + _weighted(
        rng,
        (
            (value, 0.5),
            (f"{left}{value}{right}", 0.25),
            (f"{left}{value}", 0.25),
            (f"{value}{left}", 0.25),
            (f"{left}{value}{left}", 1.0),
        ),
    )


def _splice(rng: random.Random, seed: str, tokens: Sequence[str]) -> str:
    # Insert dictionary tokens at random offsets, libFuzzer's dictionary mutation applied to a seed.
    for _ in range(rng.randint(1, 6)):
        at = rng.randint(0, len(seed))
        seed = seed[:at] + rng.choice(tokens) + seed[at:]
    return seed


class _UrlCase(NamedTuple):
    element: str
    attribute: str
    recipe: str
    value: str
    policy: Policy


def _url_case(rng: random.Random) -> _UrlCase:
    # Draw an element and URL attribute, a value with one obfuscation written as attribute source, and a URL policy.
    #
    # The obfuscations are scheme-check bypasses sanitizers shipped: character references without ``;`` and named
    # whitespace references (loofah GHSA-5qhf-9phg-95m2, GHSA-8whx-365g-h9vv), code points above U+00A0 (bleach
    # GHSA-8rfp-98v4-mmr6), NFKC look-alikes (html-sanitizer CVE-2024-34078), and ``javascript://://`` (Chromium's
    # ``ProtocolIsJavaScript`` disagreeing with KURL).
    base = rng.choice((
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "vbscript:msgbox(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://example.com/",
        "http://example.com/x?y#z",
        "mailto:a@example.com",
        "x-custom:1",
        "ftp://example.com/",
        "tel:+1",
        "//example.com/",
        "/path",
        "?query",
        "#fragment",
        "javascript://://alert(1)",
        "javascript:/*\n*/alert(1)",
        "c:\\x",
        "\\\\example.com\\share",
        "java",
        "",
    ))
    recipe, obfuscate = rng.choice(_OBFUSCATIONS)
    at = rng.randint(0, colon if (colon := base.find(":")) > 0 else len(base))
    element, attribute = rng.choice((
        ("a", "href"),
        ("img", "src"),
        ("form", "action"),
        ("button", "formaction"),
        ("blockquote", "cite"),
        ("video", "poster"),
        ("svg", "xlink:href"),
        ("svg", "href"),
    ))
    policy = Policy(
        tags=frozenset({"a", "img", "form", "button", "blockquote", "video", "svg"}),
        attributes={"*": _URL_ATTRS},
        url_schemes=frozenset(rng.sample(_SCHEMES, rng.randint(0, 4))),
        allow_relative_urls=rng.random() < 0.5,
        allow_fragment_urls=rng.random() < 0.5,
    )
    return _UrlCase(element, attribute, recipe, obfuscate(base, at).replace('"', "&quot;"), policy)


def _insert(text: str, value: str, at: int) -> str:
    return value[:at] + text + value[at:]


_FULLWIDTH: Final[dict[int, int]] = {
    code: code + 0xFEE0 for code in range(ord("A"), ord("z") + 1) if chr(code).isalpha()
}
_OBFUSCATIONS: Final[tuple[tuple[str, Callable[[str, int], str]], ...]] = (
    ("plain", lambda value, _at: value),
    ("leading c0", lambda value, _at: f"\x01 \x1f{value}"),
    ("leading space refs", lambda value, _at: f"&#32;&#x0c;{value}"),
    ("&colon;", lambda value, _at: value.replace(":", "&colon;", 1)),
    ("uppercase", lambda value, _at: value.upper()),
    (
        "letter as ref no ;",
        lambda value, at: value[:at] + "".join(f"&#{ord(char)}" for char in value[at : at + 1]) + value[at + 1 :],
    ),
    (
        "letter as hex ref",
        lambda value, at: value[:at] + "".join(f"&#x{ord(char):x};" for char in value[at : at + 1]) + value[at + 1 :],
    ),
    ("fullwidth", lambda value, at: value[:at] + value[at : at + 3].translate(_FULLWIDTH) + value[at + 3 :]),
    *(
        (recipe, partial(_insert, text))
        for recipe, text in (
            ("raw tab", "\t"),
            ("raw newline", "\n"),
            ("named &Tab;", "&Tab;"),
            ("named &NewLine;", "&NewLine;"),
            ("decimal ref no ;", "&#9"),
            ("hex ref no ;", "&#x0A"),
            ("zero-padded ref", "&#0000009;"),
            ("nul ref", "&#0;"),
            ("c0 control", "\x01"),
            ("del", "\x7f"),
            ("nbsp", "\u00a0"),
            ("zero width space", "\u200b"),
            ("soft hyphen ref", "&shy;"),
            ("line separator", "\u2028"),
        )
    ),
)


def _confirm_with_parse5(findings: list[tuple[_Finding, Policy]]) -> list[tuple[_Finding, Policy]]:
    # Re-parse each minimized mutation finding's output with parse5 and record whether it confirms the mutation.
    #
    # ``confirmed`` means parse5 also departs from turbohtml's tree, so the mutation is turbohtml's; ``html5lib-only``
    # means parse5 rebuilds turbohtml's tree, pointing at a stale html5lib rule. Node or the npm install may be absent
    # on a dev machine; the verdict then says so instead of failing the run.
    mutations = [(finding, policy) for finding, policy in findings if "!= html5lib " in finding.signature]
    if (node := shutil.which("node")) is None or not (_NODE_DIR / "node_modules" / "parse5").is_dir():
        verdicts = dict.fromkeys((finding.signature for finding, _ in mutations), "unavailable")
    else:
        trees = [
            sanitize_node(parse_fragment(finding.markup, _CONTEXT, positions=False), policy)
            for finding, policy in mutations
        ]
        dumps = _parse5_dumps(
            [(tree.inner_html, policy) for tree, (_, policy) in zip(trees, mutations, strict=True)], node
        )
        verdicts = {
            finding.signature: _parse5_verdict(tree, policy, dump)
            for (finding, policy), tree, dump in zip(mutations, trees, dumps, strict=True)
        }
    return [
        (dataclasses.replace(finding, parse5=verdicts.get(finding.signature, finding.parse5)), policy)
        for finding, policy in findings
    ]


def _parse5_requests(serialized: Sequence[tuple[str, Policy]]) -> list[dict[str, str | list[str]]]:
    return [
        {"markup": markup, "omit": sorted({tag for tag, _ in _IMPLIED_WRAPPERS if _omits_wrapper(tag, policy)})}
        for markup, policy in serialized
    ]


def _parse5_dumps(serialized: Sequence[tuple[str, Policy]], node: str) -> list[str]:
    # Dump each output as parse5 re-parses it, with each implied table wrapper the policy omits removed.
    #
    # parse5 re-creates those wrappers on re-parse, as a browser does, so the runner drops them the way ``_unwrapped``
    # drops them from turbohtml's tree. Python decides which tags are omitted; the runner only removes them.
    return json.loads(
        subprocess.run(
            [node, str(_NODE_DIR / "parse5_tree_runner.js")],
            input=json.dumps(_parse5_requests(serialized)),
            capture_output=True,
            text=True,
            cwd=_NODE_DIR,
            # the in-process run preloads the ASan runtime, which node must not inherit
            env={key: value for key, value in os.environ.items() if key not in {"LD_PRELOAD", "DYLD_INSERT_LIBRARIES"}},
            check=True,
        ).stdout
    )


def _parse5_verdict(tree: Node, policy: Policy, dump: str) -> str:
    return "html5lib-only" if dump == _normalized_dump(tree, policy) else "confirmed"


__all__ = [
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
