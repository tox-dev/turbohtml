"""Reader wrappers must consume budgets even when rendered HTML has fewer nodes."""

from __future__ import annotations

import argparse
import itertools
import random
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal, NamedTuple, TypeAlias

from fuzz.structure_generators import (
    BudgetError,
    Generated,
    GenerationBudget,
    Grammar,
    Identifier,
    Production,
    ProductionFloorError,
    Reference,
    compile_grammar,
    generate,
    generation_sweep,
    write_corpus,
)
from markdown_it import MarkdownIt
from markdown_it.parser_inline import ParserInline
from markdown_it.renderer import RendererHTML
from markdown_it.rules_inline.state_inline import StateInline
from markdown_it.tree import SyntaxTreeNode
from typing_extensions import override

from turbohtml import Element, Namespace, Node, Text, parse_fragment

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

    from markdown_it.rules_inline.state_inline import Scanned
    from markdown_it.token import Token
    from markdown_it.utils import EnvType, OptionsDict

MarkdownRecord = tuple[str, str, str, tuple[tuple[str, str], ...], int]


class _Meaning(NamedTuple):
    tag: str
    attributes: tuple[tuple[str, str], ...]
    children: tuple[_Meaning, ...]


def main(argv: Sequence[str] | None = None) -> int:
    # Write source bytes so corpus consumers need no mode-string interpretation.
    parser: Final[argparse.ArgumentParser] = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--budget", type=int, default=64)
    parser.add_argument("--steps", type=int, default=256)
    parser.add_argument("--count", type=int, default=0)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--html", action="store_true")
    args: Final[argparse.Namespace] = parser.parse_args(argv)
    if args.count < 0:
        parser.error("count must be nonnegative")
    try:
        cases: Final[tuple[Generated, ...]] = (
            tuple(
                markdown_generate(random.Random(args.seed + index), args.budget, steps=args.steps, html=args.html)
                for index in range(args.count)
            )
            if args.count
            else generation_sweep(
                markdown_grammar(html=args.html), budget=GenerationBudget(nodes=args.budget, steps=args.steps)
            )
        )
    except (BudgetError, ProductionFloorError) as error:
        parser.error(str(error))
    write_corpus(cases, args.output)
    return 0


def markdown_generate(rng: random.Random, budget: int = 64, *, steps: int = 256, html: bool = False) -> Generated:
    # Reader wrappers and HTML elements require different node costs.
    return generate(markdown_grammar(html=html), rng, GenerationBudget(nodes=budget, steps=steps))


def markdown_grammar(*, html: bool = False) -> Grammar:
    # Provenance and finite floors let corpus consumers audit coverage.
    return _HTML_GRAMMAR if html else _RAW_GRAMMAR


def markdown_snapshot(source: str) -> tuple[MarkdownRecord, ...]:
    # Inline source spelling duplicates the semantic leaf text.
    nodes: Final[tuple[SyntaxTreeNode, ...]] = tuple(SyntaxTreeNode(_READER.parse(source)).walk())
    return tuple(
        (
            node.type,
            "" if node.is_root else node.tag,
            "" if node.is_root or node.type == "inline" else node.content,
            () if node.is_root else tuple(sorted((name, str(value)) for name, value in node.attrs.items())),
            -1 if node.parent is None else nodes.index(node.parent),
        )
        for node in nodes
    )


def markdown_source_seeds(*, html: bool = False) -> list[str]:
    # Force named productions to make corpus coverage reproducible.
    return [
        case.data.decode("utf-8")
        for case in generation_sweep(markdown_grammar(html=html), budget=GenerationBudget(nodes=64, steps=256))
    ]


def markdown_controls(*, html: bool = False) -> dict[str, bool]:
    # Stable losses distinguish first-conversion and repeated-pass checks.
    check = markdown_html_check if html else markdown_source_check
    sources: Final[tuple[str, ...]] = (
        ("<p><strong>x</strong></p>", '<p><a href="/target">x</a></p>', "<p>x</p>")
        if html
        else ("**x**", "[x](/target)", "x")
    )
    return {
        "lost emphasis": check(sources[0], lambda node: node.text) is not None,
        "changed destination": check(sources[1], lambda node: node.to_markdown().replace("/target", "/changed"))
        is not None,
        "empty conversion": check(sources[2], lambda _node: "") is not None,
    }


def markdown_html_check(markup: str, render: Callable[[Node], str] = Node.to_markdown) -> str | None:
    # Compare source meaning because a stable conversion can lose HTML semantics.
    source = parse_fragment(markup)
    expected = markdown_html_meaning(source)
    converted = parse_fragment(_READER.render(render(source)))
    if (actual := markdown_html_meaning(converted)) == expected or _reopened_link_meaning(markup) == actual:
        return None
    # Count decoded text: an HTML character reference can carry the control the reader drops.
    source_text = source.text
    converted_text = converted.text
    if any(converted_text.count(char) < source_text.count(char) for char in "\x0b\x1c\x1d\x1e\x1f\x85"):
        msg = "Markdown reader discards control whitespace at paragraph edges"
        raise MarkdownProfileError(msg)
    return "Markdown conversion changes meaning"


def markdown_html_meaning(markup: str | Element) -> tuple[_Meaning, ...]:
    # Collapse reader HTML to the structure and text the Markdown oracle compares.
    # read the tree to_markdown converts, so a parser that lags the WHATWG tree builder cannot pose as a lost meaning
    root = parse_fragment(markup) if isinstance(markup, str) else markup
    if any(sum(1 for _ in element.ancestors) > 128 for element in root.iter_elements()):
        msg = "HTML nesting exceeds the meaning model"
        raise MarkdownProfileError(msg)
    return _outermost(_flow(_children(_tree(root), preserve=False, line=""), line=""), frozenset())


def _outermost(records: tuple[_Meaning, ...], inside: frozenset[str]) -> tuple[_Meaning, ...]:
    # a run inside one of its own kind draws nothing more, and to_markdown keeps only the outermost run of a kind in a
    # block once the text no longer funds reopening every nesting level there, so a nested run reads as its content
    output: Final[list[_Meaning]] = []
    for tag, attributes, children in records:
        if tag in inside:
            output.extend(_outermost(children, inside))
        else:
            nested: Final[frozenset[str]] = inside | {tag} if tag in _EMPHASIS else inside
            # a run's key only ties the pieces of one element together, so the run means its tag alone, and a code block
            # keeps the runs around it only for a line that flattens it
            output.append(
                _Meaning(tag, () if tag in _EMPHASIS or tag == "pre" else attributes, _outermost(children, nested))
            )
    return _merge(output)


def _merge(records: Iterable[_Meaning]) -> tuple[_Meaning, ...]:
    merged: Final[list[_Meaning]] = []
    for record in records:
        if record[0] == "#text" and merged and merged[-1][0] == "#text":
            merged[-1] = _Meaning("#text", (("value", merged[-1][1][0][1] + record[1][0][1]),), ())
        else:
            merged.append(record)
    return tuple(merged)


def _flow(records: tuple[_Meaning, ...], *, line: _Line) -> tuple[_Meaning, ...]:
    output: Final[list[_Meaning]] = []
    inline: Final[list[_Meaning]] = []
    for record in (*_spread(records), _BOUNDARY):
        if record[0] in _FLOW_INLINE:
            inline.append(record)
            continue
        # a paragraph needs a non-blank line (CommonMark 4.8), so a run of breaks alone is none, as an empty <p> is
        if content := _paragraph(inline, line=line):
            output.append(_Meaning("p", (), content))
        inline.clear()
        if record != _BOUNDARY:
            output.append(record)
    return tuple(output)


def _spread(records: tuple[_Meaning, ...]) -> tuple[_Meaning, ...]:
    # a delimiter run pairs only within one block's inline content (CommonMark 6.2), so in a flow of blocks emphasis
    # around a block reaches each block's own inline runs
    output: Final[list[_Meaning]] = []
    for record in records:
        if record[0] not in _EMPHASIS or not _holds_block(record):
            output.append(record)
            continue
        # the pieces share a key, so a line that flattens the blocks between them joins them back into one run
        key: tuple[tuple[str, str], ...] = (("run", str(next(_RUNS))),)
        run: list[_Meaning] = []
        for child in _spread(record[2]):
            if child[0] in _FLOW_INLINE:
                run.append(child)
                continue
            output.extend(_emphasis(record[0], tuple(run), key))
            run = []
            output.append(_emphasize_block(record[0], child, key))
        output.extend(_emphasis(record[0], tuple(run), key))
    return tuple(output)


def _holds_block(record: _Meaning) -> bool:
    return any(child[0] not in _FLOW_INLINE or _holds_block(child) for child in record[2])


def _emphasis(tag: str, children: tuple[_Meaning, ...], key: tuple[tuple[str, str], ...] = ()) -> tuple[_Meaning, ...]:
    if all(map(_blank, children)):
        return children  # a delimiter run cannot wrap whitespace alone (CommonMark 6.2)
    before, inner, after = _edges(children)
    return (*before, *((_Meaning(tag, key, inner),) if inner else ()), *after)


def _blank(record: _Meaning) -> bool:
    return record[0] == "#text" and not record[1][0][1].strip(" \t\n\f\r")


def _edges(children: tuple[_Meaning, ...]) -> _Edges:
    # emphasis and link text do not style a hard break, and spaces at their edge collapse with the ones outside (CSS
    # Text 3, 4.1.1), so both render the same outside; a delimiter run touching whitespace cannot open or close
    # (CommonMark 6.2), so they sit outside
    inner: Final[list[_Meaning]] = list(children)
    before: Final[list[_Meaning]] = []
    after: Final[list[_Meaning]] = []
    _peel(inner, before, 0, breaks=True)
    _peel(inner, after, -1, breaks=True)
    return _Edges(before, tuple(inner), after)


def _peel(inner: list[_Meaning], outside: list[_Meaning], edge: int, *, breaks: bool) -> None:
    while inner and _peelable(inner[edge], edge, breaks=breaks):
        text: str = inner[edge][1][0][1] if inner[edge][0] == "#text" else ""
        kept: str = text.lstrip(" \t\n\f\r") if edge == 0 else text.rstrip(" \t\n\f\r")
        if not kept:
            outside.insert(0 if edge else len(outside), inner.pop(edge))
            continue
        space: _Meaning = _Meaning(
            "#text", (("value", text[: len(text) - len(kept)] if edge == 0 else text[len(kept) :]),), ()
        )
        outside.insert(0 if edge else len(outside), space)
        inner[edge] = _Meaning("#text", (("value", kept),), ())


def _peelable(node: _Meaning, edge: int, *, breaks: bool) -> bool:
    if node.tag == "br":
        return breaks
    return node.tag == "#text" and node.attributes[0][1][edge:][:1] in frozenset(" \t\n\f\r")


class _Edges(NamedTuple):
    before: list[_Meaning]
    inner: tuple[_Meaning, ...]
    after: list[_Meaning]


def _emphasize_block(tag: str, record: _Meaning, key: tuple[tuple[str, str], ...]) -> _Meaning:
    if record[0] in {"p", "td", *_HEADINGS}:
        return _Meaning(record[0], record[1], _emphasis(tag, record[2], key))
    if record[0] in {"blockquote", "li", "ul", "ol", "table", "tr"}:
        return _Meaning(record[0], record[1], tuple(_emphasize_block(tag, child, key) for child in record[2]))
    if record[0] == "pre":
        # a code block holds literal text (CommonMark 4.5), but a line that flattens it into a code span can put that
        # span in the run, so the block notes the run for _line
        return _Meaning("pre", (*record[1], (tag, key[0][1])), record[2])
    return record  # a rule or a boundary holds no text


def _paragraph(records: list[_Meaning], *, line: _Line) -> tuple[_Meaning, ...]:
    # spreading emphasis can leave a run that starts or ends at a block, where its edge spaces collapse away
    spaced: Final[tuple[_Meaning, ...]] = _spacing(_merge(records), preserve=False, inline=False)
    return spaced if line in {"link", "cell"} else _block_end(spaced)


def _spacing(records: tuple[_Meaning, ...], *, preserve: bool, inline: bool) -> tuple[_Meaning, ...]:
    output: Final[list[_Meaning]] = []
    for index, record in enumerate(records):
        if record[0] != "#text" or preserve:
            output.append(record)
            continue
        text: str = _TEXT_PATTERN.sub(" ", record[1][0][1])
        previous: Final[str | None] = records[index - 1][0] if index else None
        if _at_block_edge(previous, inline=inline):
            text = text.lstrip(" \t\n\f\r")
        following: Final[str | None] = records[index + 1][0] if index + 1 < len(records) else None
        # a line drops the collapsible spaces at its end (CSS Text 3, 4.1.2), so a space before a break draws nothing
        if _at_block_edge(following, inline=inline):
            text = text.rstrip(" \t\n\f\r")
        if text:
            output.append(_Meaning("#text", (("value", text),), ()))
    return tuple(output)


def _at_block_edge(neighbor: str | None, *, inline: bool) -> bool:
    if neighbor is None:
        return not inline
    return neighbor not in _FLOW_INLINE or neighbor == "br"


def _block_end(records: tuple[_Meaning, ...]) -> tuple[_Meaning, ...]:
    # a hard break that ends a block draws no line in a browser and does nothing in CommonMark (6.7), and a link with
    # no content draws nothing, so a break before one ends the block too; the spaces before what draws nothing end the
    # line, where they collapse away (CSS Text 3, 4.1.2), whatever run or link they sit in, as do the spaces and breaks
    # among what draws nothing there
    tail = len(records)
    while tail and _trails(records[tail - 1]):
        tail -= 1
    kept: Final[tuple[_Meaning, ...]] = tuple(itertools.chain.from_iterable(map(_bare, records[tail:])))
    if not tail:
        return kept
    last: _Meaning = records[tail - 1]
    if last[0] == "#text":
        last = _Meaning("#text", (("value", last[1][0][1].rstrip(" \t\n\f\r")),), ())
    elif last[0] in {"a", *_EMPHASIS}:
        last = _Meaning(last[0], last[1], _block_end(last[2]))
    return (*records[: tail - 1], last, *kept)


def _trails(record: _Meaning) -> bool:
    return record[0] == "br" or _blank(record) or (record[0] in {"a", *_EMPHASIS} and all(map(_trails, record[2])))


def _bare(record: _Meaning) -> tuple[_Meaning, ...]:
    if record[0] == "br" or _blank(record):
        return ()
    return (_Meaning(record[0], record[1], tuple(itertools.chain.from_iterable(map(_bare, record[2])))),)


def _children(element: _TreeNode, *, preserve: bool, line: _Line) -> tuple[_Meaning, ...]:
    records: Final[list[_Meaning]] = list(_text(element.text, preserve=preserve))
    inner: Final[_Line] = _inner_line(element, line)
    for child in element:
        records.extend(_element(child, element.tag, preserve=preserve, line=inner))
        records.extend(_text(child.tail, preserve=preserve))
    spaced: Final[tuple[_Meaning, ...]] = _spacing(
        _merge(records), preserve=preserve, inline=element.tag in _INLINE_TEXT
    )
    return spaced if preserve or line in {"link", "cell"} or element.tag in _INLINE_TEXT else _block_end(spaced)


def _text(text: str, *, preserve: bool) -> tuple[_Meaning, ...]:
    if not text:
        return ()
    if not preserve:
        text = _TEXT_PATTERN_2.sub(" ", text)
    return (_Meaning("#text", (("value", text),), ()),)


def _inner_line(element: _TreeNode, line: _Line) -> _Line:
    # link text, a heading and a table cell put their blocks on one line (CommonMark 6.3, 4.2, GFM 4.10), where a
    # block's last break or space still ends a line that more of the line follows, so a block there leaves its breaks
    # and spaces to the line's end; a cell writes a list or table as HTML, which keeps the blocks in it, cells and
    # links included, as they are; a table in link text flattens into it, cells and all
    if line == "html" or (line == "cell" and element.tag in {"ul", "ol", "table"}):
        return "html"
    if element.tag in {"td", "th"} and line != "link":
        return "cell"
    flat: Final[bool] = (element.tag == "a" and "href" in element.attrib) or (element.tag in _HEADINGS and not line)
    return "link" if flat else line


def _element(element: _TreeNode, parent: str, *, preserve: bool, line: _Line) -> tuple[_Meaning, ...]:
    if element.tag in _HIDDEN or element.tag.endswith(("}script", "}style")):
        return ()
    if element.tag not in _ALLOWED:
        msg = f"HTML element has no declared Markdown meaning: {element.tag}"
        raise MarkdownProfileError(msg)
    if _breaks_content_model(element, parent):
        msg = f"HTML content model violated at {element.tag}"
        raise MarkdownProfileError(msg)
    children: Final[tuple[_Meaning, ...]] = _children(element, preserve=preserve or element.tag == "pre", line=line)
    if element.tag == "div":
        return (_BOUNDARY, *children, _BOUNDARY)  # a block ends the paragraph around it even when it holds no text
    if (
        element.tag in {"span", "thead", "tbody"}
        # an <a> without href is a placeholder (WHATWG 4.5.1) and Markdown has no link without a destination
        or (element.tag == "a" and "href" not in element.attrib)
    ):
        return children
    tag: Final[str] = {"b": "strong", "i": "em", "del": "s", "th": "td"}.get(element.tag, element.tag)
    return _record(tag, element, children, line=line)


def _breaks_content_model(element: _TreeNode, parent: str) -> bool:
    if element.tag == "li":
        return parent not in {"ul", "ol"}
    if element.tag == "a":
        # an a holds no a descendant (WHATWG 4.5.1), and link text holds no link (CommonMark 6.3)
        return any(descendant.tag == "a" for descendant in _descendants(element))
    return (allowed := _CONTENT_MODEL.get(element.tag)) is not None and (
        any(child.tag not in allowed for child in element)
        or any(text.strip(" \t\n\f\r") for text in (element.text, *(child.tail for child in element)))
    )


def _descendants(element: _TreeNode) -> Iterator[_TreeNode]:
    for child in element:
        yield child
        yield from _descendants(child)


def _record(tag: str, element: _TreeNode, children: tuple[_Meaning, ...], *, line: _Line) -> tuple[_Meaning, ...]:
    if tag in {"pre", "code"}:
        # code holds literal text only (CommonMark 4.5, 6.1), so markup inside it means nothing and its text is read
        # off the tree
        return (_Meaning(tag, (), text),) if (text := _code_text(element, block=tag == "pre")) or tag == "pre" else ()
    if tag in _CONTENT_REQUIRED and not children:
        return (_BOUNDARY,) if tag in frozenset({"p", "ul", "ol", "table"}) else ()
    if tag in _EMPHASIS:
        return _emphasis(tag, children)
    if tag in {"blockquote", "li"}:
        # quote and item content is a flow of blocks; a tight item's single paragraph renders bare (CommonMark 5.1-5.3),
        # so items compare with every inline run wrapped
        return (_Meaning(tag, (), _flow(children, line=line)),)
    if tag == "a":
        # link text holds inline content only (CommonMark 6.3), so its blocks flatten onto its line
        return _link(_attributes(tag, element.attrib), _line(children, inline=True, breaks=True, join=True))
    if tag in _HEADINGS or (
        tag == "td" and any(child[0] not in _FLOW_INLINE or _holds_block(child) for child in children)
    ):
        # a heading is one line of inline content (CommonMark 4.2), so its blocks flatten onto it as spaces, as do its
        # breaks on a heading line of its own; in link text or a cell it is part of that line, which holds a break
        # (CommonMark 6.7), so its breaks stay as a browser draws them
        #
        # a table cell holds inline content too (GFM 4.10), but a raw <br> keeps its break there, unless only blocks
        # that draw nothing follow it, which leaves it ending the cell; a cell writes a list or table as HTML, which
        # keeps the breaks no heading inside it holds; one flattened into a line ends no line of its own
        flat: Final[tuple[_Meaning, ...]] = _line(
            children,
            inline=False,
            breaks=tag == "td" or line in {"link", "cell"},
            join=tag != "td",
            html=line == "cell",
        )
        children = flat if line == "link" else _block_end(flat)
    return (_Meaning(tag, _attributes(tag, element.attrib), children),)


def _code_text(element: _TreeNode, *, block: bool) -> tuple[_Meaning, ...]:
    # a block keeps its line breaks and drops the newline fenced content always ends in, which a browser does not
    # draw; a span reads its line breaks as spaces (CommonMark 6.1) and collapses spaces as the normal flow does
    # (CSS Text 3, 4.1.1)
    text: Final[str] = _literal(element).removesuffix("\n") if block else _CODE_TEXT_PATTERN.sub(" ", _literal(element))
    return (_Meaning("#text", (("value", text),), ()),) if text else ()


def _literal(element: _TreeNode) -> str:
    # a block starts and ends a line even when it holds no text, so its edge breaks a line that already holds text
    text = ""
    boundary = False
    for part in _literal_parts(element):
        if part is None:
            boundary = True
        elif part:
            text += "\n" if boundary and text and not text.endswith("\n") else ""
            text += part
            boundary = False
    return text


def _literal_parts(element: _TreeNode) -> Iterator[str | None]:
    yield element.text
    for child in element:
        if child.tag == "br":
            yield "\n"
        elif child.tag not in _HIDDEN:
            edge: tuple[None, ...] = () if child.tag in _LITERAL_INLINE else (None,)
            yield from edge
            yield from _literal_parts(child)
            yield from edge
        yield child.tail


def _link(attributes: tuple[tuple[str, str], ...], children: tuple[_Meaning, ...]) -> tuple[_Meaning, ...]:
    before, inner, after = _edges(children)
    return (*before, _Meaning("a", attributes, inner), *after)


def _attributes(tag: str, attributes: dict[str, str]) -> tuple[tuple[str, str], ...]:
    # an empty title gives no advisory information (WHATWG 3.2.6.1), the same as none
    # URL navigation and Markdown destinations both discard tabs and line breaks.
    semantic_attributes: dict[str, frozenset[str]] = {
        "a": frozenset({"href", "title"}),
        "img": frozenset({"src", "alt", "title"}),
        "ol": frozenset({"start"}),
        "td": frozenset({"align"}),
    }
    semantic: Final[dict[str, str]] = {
        name: _ATTRIBUTES_PATTERN.sub("", value) if name in {"href", "src"} else value
        for name, value in attributes.items()
        if name in semantic_attributes.get(tag, ()) and (value or name != "title")
    }
    # image syntax always writes both attributes (CommonMark 6.4)
    return tuple(sorted((({"src": "", "alt": ""} if tag == "img" else {}) | semantic).items()))


def _line(
    records: tuple[_Meaning, ...], *, inline: bool, breaks: bool, join: bool, html: bool = False
) -> tuple[_Meaning, ...]:
    # blocks flatten onto one line as spaces, and so do hard breaks where the line cannot hold one; emphasis and links
    # keep their place on the line with their own content flattened
    space: Final[_Meaning] = _Meaning("#text", (("value", " "),), ())
    flat: Final[list[_Meaning]] = []
    for record in records:
        if record == _BOUNDARY or (record[0] == "br" and not breaks):
            flat.append(space)
        elif record[0] in _EMPHASIS:
            flat.extend(
                _emphasis(record[0], _line(record[2], inline=True, breaks=breaks, join=join, html=html), record[1])
            )
        elif record[0] == "a":
            flat.extend(_link(record[1], _line(record[2], inline=True, breaks=breaks, join=join, html=html)))
        elif record[0] in _FLOW_INLINE:
            flat.append(record)
        elif record[0] == "pre":
            flat.extend((space, *_code_block_span(record), space))
        else:
            kept = breaks or (html and record[0] in {"ul", "ol", "table"})
            flat.extend((space, *_line(record[2], inline=False, breaks=kept, join=join, html=html), space))
    return _spacing(_merge(_rejoin(flat) if join else flat), preserve=False, inline=inline)


def _code_block_span(record: _Meaning) -> tuple[_Meaning, ...]:
    # the inline form of a code block is a code span (CommonMark 6.1), which reads its line endings as spaces
    text: Final[str] = _LINE_PATTERN.sub(" ", record[2][0][1][0][1]) if record[2] else ""
    code: tuple[_Meaning, ...] = (_Meaning("code", (), (_Meaning("#text", (("value", text),), ()),)),) if text else ()
    for tag, run in record[1]:
        code = _emphasis(tag, code, (("run", run),))
    return code


def _rejoin(flat: list[_Meaning]) -> list[_Meaning]:
    # link text and a heading write one element's emphasis as one run once the blocks it spread over share their line,
    # the same as when they flatten those blocks before any spreading; a table cell writes each block's piece on its
    # own, and both keep the meaning, as only the space standing in for the block break differs. Everything between
    # the pieces came from inside that element.
    output: Final[list[_Meaning]] = []
    last: Final[dict[tuple[str, tuple[tuple[str, str], ...]], int]] = {}
    for record in flat:
        if record[0] not in _EMPHASIS or not record[1]:
            output.append(record)
            continue
        joined: _Meaning = record
        if (start := last.get((record[0], record[1]))) is not None:
            inner: tuple[_Meaning, ...] = (*output[start][2], *output[start + 1 :], *record[2])
            del output[start:]
            for identity in [identity for identity, index in last.items() if index > start]:
                del last[identity]
            # the runs nested in the pieces were spread over the same blocks, so their own pieces join back too
            joined = _Meaning(record[0], record[1], _spacing(_merge(_rejoin(list(inner))), preserve=False, inline=True))
        last[record[0], record[1]] = len(output)
        output.append(joined)
    return output


def _tree(node: Element) -> _TreeNode:
    text: str = ""
    children: list[_TreeNode] = []
    for child in node.children:
        if isinstance(child, Text):
            if children:
                children[-1] = replace(children[-1], tail=children[-1].tail + child.text)
            else:
                text += child.text
        elif isinstance(child, Element):
            children.append(_tree(child))
    return _TreeNode(
        tag=node.tag if node.namespace is Namespace.HTML else f"{{{node.namespace.value}}}{node.tag}",
        attrib={name: node.attr(name) or "" for name in node.attrs},
        text=text,
        children=children,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class _TreeNode:
    # Mirror the element/text/tail shape the meaning walk reads, built from turbohtml's own tree.
    tag: str
    attrib: dict[str, str]
    text: str = ""
    tail: str = ""
    children: list[_TreeNode] = field(default_factory=list)

    def __iter__(self) -> Iterator[_TreeNode]:
        return iter(self.children)


def _reopened_link_meaning(markup: str) -> tuple[_Meaning, ...] | None:
    # the meaning to_markdown keeps once the copies of reopened links its budget leaves unpaid lose their destination
    root = parse_fragment(markup, source_locations=True)
    if not (unpaid := _unpaid_copies(root)):
        return None
    for node in unpaid:
        del node.attrs["href"]
    return markdown_html_meaning(root)


def _unpaid_copies(root: Element) -> list[Element]:
    # docs/how-to/markdown.rst: a copy the parser reopens pays its link target, title or fence language from a budget
    # that authored start tags and the document's text fund, in document order, and one it cannot pay for drops them
    budget = 256  # TH_CLONE_ALLOWANCE in src/turbohtml/_c/dom/tree.h, spent before any text funds more
    unpaid: Final[list[Element]] = []
    pending: Final[list[tuple[Node, bool]]] = [(child, False) for child in reversed(root.children)]
    while pending:
        node, in_link = pending.pop()
        if isinstance(node, Text):
            budget += len(node.text)
        elif isinstance(node, Element) and node.tag not in _UNWRITTEN:
            budget, in_link = _enter(node, budget, unpaid, in_link=in_link)
            # a code span or block takes its subtree as literal text, where neither text nor a link reaches the budget
            if node.tag not in _LITERAL:
                pending.extend((child, in_link) for child in reversed(node.children))
    return unpaid


def _enter(node: Element, budget: int, unpaid: list[Element], *, in_link: bool) -> tuple[int, bool]:
    # an authored start tag funds what its copies spend, and a copy pays only what the budget holds
    payer = (_fenced_code(node) if node.tag == "pre" else None) or node
    if (cost := _clone_cost(payer, in_link=in_link)) is None:
        return budget, in_link
    paid = payer.source_location is not None or cost <= budget
    budget += cost if payer.source_location is not None else -cost if paid else 0
    if payer.tag != "a":
        return budget, in_link
    if not paid:
        unpaid.append(payer)
    return budget, paid


def _fenced_code(pre: Element) -> Element | None:
    # a <pre> whose one element is a <code>, beside whitespace alone, takes that code's language for its fence
    elements: Final[list[Element]] = []
    for child in pre.children:
        if isinstance(child, Element):
            elements.append(child)
        elif isinstance(child, Text) and child.text.strip(" \t\n\f\r"):
            return None
    return elements[0] if len(elements) == 1 and elements[0].tag == "code" else None


def _clone_cost(node: Element, *, in_link: bool) -> int | None:
    # a link inside link text is written as its text alone, and pays nothing
    if node.tag == "a" and not in_link and (href := node.attr("href")) is not None:
        return len(href) + len(node.attr("title") or "")
    if node.tag == "code" and (language := _fence_language(node.attr("class") or "")) is not None:
        return len(language)
    return None


def _fence_language(classes: str) -> str | None:
    for name in _TEXT_PATTERN.split(classes):
        if len(name) > 9 and name.startswith("language-") and _LANGUAGE_PATTERN.fullmatch(name[9:]):
            return name[9:]
    return None


class MarkdownProfileError(ValueError):
    # Keep unsupported HTML semantics outside the Markdown conversion profile.
    ...


def markdown_source_check(source: str, render: Callable[[Node], str] = Node.to_markdown) -> str | None:
    # Check the first conversion because repeated passes can stabilize a loss.
    return markdown_html_check(_READER.render(source), render)


# to_markdown writes nothing of these (is_md_skipped), so their text funds no copy
_UNWRITTEN: Final[frozenset[str]] = frozenset({
    "datalist",
    "head",
    "noembed",
    "noframes",
    "rp",
    "script",
    "style",
    "template",
    "title",
})
_LITERAL: Final[frozenset[str]] = frozenset({"code", "kbd", "pre", "samp"})
_LANGUAGE_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_+.#-]+")


_TEXT_PATTERN: Final[re.Pattern[str]] = re.compile(r"[ \t\n\f\r]+")


_TEXT_PATTERN_2: Final[re.Pattern[str]] = re.compile(r"[ \t\n\f\r]+")


_CODE_TEXT_PATTERN: Final[re.Pattern[str]] = re.compile(r"[ \t\n\f\r]+")


_ATTRIBUTES_PATTERN: Final[re.Pattern[str]] = re.compile(r"[\t\n\r]")


_LINE_PATTERN: Final[re.Pattern[str]] = re.compile(r"[ \t\n\f\r]+")


class _FaithfulMarkdown(MarkdownIt):
    def __init__(self) -> None:
        super().__init__("gfm-like", {"linkify": False}, renderer_cls=_FaithfulAltRenderer)
        self.inline.tokenize = self._tokenize_inline

    def _tokenize_inline(self, state: StateInline) -> None:
        if state.pos == 0 and "\x0b" in state.src:
            state.scanDelims = _DelimiterContext(state).scanDelims
        ParserInline.tokenize(self.inline, state)

    # Keep link spelling and policy independent of the reader's URL normalization.
    @override
    def normalizeLink(self, url: str) -> str:
        return url

    @override
    def validateLink(self, url: str) -> bool:
        return True


class _DelimiterContext(StateInline):
    def __init__(self, state: StateInline) -> None:
        # CommonMark §2.1 treats vertical tab like a letter for delimiter flanking. Keep the original text for tokens.
        super().__init__(state.src.replace("\x0b", "x"), state.md, state.env, [])
        self._state = state

    @override
    def scanDelims(self, start: int, canSplitWord: bool) -> Scanned:
        self.posMax = self._state.posMax  # Markdown links narrow the inline source to their label.
        return super().scanDelims(start, canSplitWord)


class _FaithfulAltRenderer(RendererHTML):
    # markdown-it-py#445 drops escaped punctuation from image alt text.
    @override
    def renderInlineAsText(self, tokens: Sequence[Token] | None, options: OptionsDict, env: EnvType) -> str:
        content: Final[list[str]] = []
        for token in tokens or ():
            content.append(
                token.content if token.type == "text_special" else super().renderInlineAsText((token,), options, env)
            )
        return "".join(content)


def _raw_grammar() -> Grammar:
    productions: Final[list[Production]] = [
        Production(
            name="markdown:root",
            symbol="root",
            parts=(Reference(symbol="definition", depth=0), Reference(symbol="blocks", depth=1)),
            nodes=1,
            origin=_COMMONMARK,
        ),
        Production(
            name="markdown:definition",
            symbol="definition",
            parts=(b"[", Identifier(name="reference", definition=True), b"]: /target\n\n"),
            nodes=0,
            origin=_COMMONMARK,
        ),
        Production(
            name="markdown:single",
            symbol="blocks",
            parts=(Reference(symbol="block", depth=0),),
            nodes=0,
            origin=_COMMONMARK,
        ),
        Production(
            name="markdown:siblings",
            symbol="blocks",
            parts=(Reference(symbol="block", depth=0), b"\n\n---\n\n", Reference(symbol="blocks", depth=0)),
            nodes=1,
            origin=_COMMONMARK,
        ),
        Production(
            name="markdown:reference",
            symbol="block",
            parts=(b"[", Identifier(name="reference", definition=False), b"]\n"),
            nodes=4,
            origin=_COMMONMARK,
            height=3,
        ),
    ]
    raw = (
        ("heading1", "# x\n", 3, 2),
        ("heading2", "## x\n", 3, 2),
        ("heading3", "### x\n", 3, 2),
        ("heading4", "#### x\n", 3, 2),
        ("heading5", "##### x\n", 3, 2),
        ("heading6", "###### x\n", 3, 2),
        ("setext1", "x\n===\n", 3, 2),
        ("setext2", "x\n---\n", 3, 2),
        ("thematic", "---\n", 1, 0),
        ("indented", "    x\n", 1, 0),
        ("fence-backtick", "```\nx\n```\n", 1, 0),
        ("fence-tilde", "~~~\nx\n~~~\n", 1, 0),
        ("html-comment", "<!-- x -->\n", 1, 0),
        ("html-pi", "<?x?>\n", 1, 0),
        ("html-declaration", "<!DOCTYPE html>\n", 1, 0),
        ("html-cdata", "<![CDATA[x]]>\n", 1, 0),
        ("html-script", "<script>x</script>\n", 1, 0),
        ("html-block", "<p>x</p>\n", 1, 0),
        ("html-span", "<span>x</span>\n", 5, 2),
        ("html-tag", '<img src="/image" alt="x">\n', 1, 0),
        ("quote", "> x\n", 4, 3),
        ("bullet", "- x\n", 5, 4),
        ("ordered", "1. x\n", 5, 4),
        ("loose", "- x\n\n- y\n", 9, 4),
        ("nested", "- x\n  - y\n", 10, 6),
        ("table", "| a |\n|---|\n| b |\n", 11, 5),
        ("paragraph", "x\n", 3, 2),
        ("softbreak", "x\ny\n", 5, 2),
        ("hardbreak", "x  \ny\n", 5, 2),
        ("em-star", "*x*\n", 4, 3),
        ("em-underscore", "_x_\n", 4, 3),
        ("strong-star", "**x**\n", 6, 3),
        ("strong-underscore", "__x__\n", 6, 3),
        ("code", "`x`\n", 3, 2),
        ("strike", "~~x~~\n", 4, 3),
        ("link", "[x](/target)\n", 4, 3),
        ("image", "![x](/image)\n", 4, 3),
        ("autolink", "<https://e.test/>\n", 4, 3),
        ("email", "<a@e.test>\n", 4, 3),
        ("escape", "\\*x\\*\n", 3, 2),
        ("entity", "&amp;\n", 3, 2),
        ("html-inline", "a <em>x</em> b\n", 7, 2),
        ("linkify-disabled", "https://e.test/\n", 3, 2),
    )
    productions.extend(
        Production(
            name=f"markdown:{name}",
            symbol="block",
            parts=(source.encode("utf-8"),),
            nodes=nodes,
            origin=_GFM if name in {"table", "strike"} else _COMMONMARK,
            height=height,
        )
        for name, source, nodes, height in raw
    )
    return compile_grammar(productions, "root")


def _html_grammar() -> Grammar:
    html_rows: tuple[tuple[str, str, int, int], ...] = (
        ("paragraph", "<p>x</p>", 2, 1),
        ("heading1", "<h1>x</h1>", 2, 1),
        ("heading2", "<h2>x</h2>", 2, 1),
        ("heading3", "<h3>x</h3>", 2, 1),
        ("heading4", "<h4>x</h4>", 2, 1),
        ("heading5", "<h5>x</h5>", 2, 1),
        ("heading6", "<h6>x</h6>", 2, 1),
        ("thematic", "<hr>", 1, 0),
        ("code-block", "<pre><code>x\n</code></pre>", 3, 2),
        ("quote", "<blockquote><p>x</p></blockquote>", 3, 2),
        ("bullet", "<ul><li>x</li></ul>", 3, 2),
        ("ordered", "<ol><li>x</li></ol>", 3, 2),
        ("loose", "<ul><li><p>x</p></li><li><p>y</p></li></ul>", 7, 3),
        ("nested", "<ul><li>x<ul><li>y</li></ul></li></ul>", 6, 4),
        ("table", "<table><thead><tr><th>a</th></tr></thead><tbody><tr><td>b</td></tr></tbody></table>", 9, 4),
        ("em", "<p><em>x</em></p>", 3, 2),
        ("strong", "<p><strong>x</strong></p>", 3, 2),
        ("b", "<p><b>x</b></p>", 3, 2),
        ("i", "<p><i>x</i></p>", 3, 2),
        ("s", "<p><s>x</s></p>", 3, 2),
        ("del", "<p><del>x</del></p>", 3, 2),
        ("code", "<p><code>x</code></p>", 3, 2),
        ("link", '<p><a href="/target" title="t">x</a></p>', 3, 2),
        ("image", '<p><img src="/image" alt="x" title="t"></p>', 2, 1),
        ("break", "<p>x<br>y</p>", 4, 1),
        ("special", "<p>*x* [y] &amp; é漢</p>", 2, 1),
    )
    productions: Final[list[Production]] = [
        Production(
            name="markdown-html:root",
            symbol="root",
            parts=(
                b'<div id="',
                Identifier(name="target", definition=True),
                b'">',
                Reference(symbol="blocks", depth=2),
                b'<p><a href="#',
                Identifier(name="target", definition=False),
                b'">target</a></p></div>',
            ),
            nodes=5,
            origin=_COMMONMARK,
            height=4,
        ),
        Production(
            name="markdown-html:single",
            symbol="blocks",
            parts=(Reference(symbol="block", depth=0),),
            nodes=0,
            origin=_COMMONMARK,
        ),
        Production(
            name="markdown-html:siblings",
            symbol="blocks",
            parts=(Reference(symbol="block", depth=0), b"<hr>", Reference(symbol="blocks", depth=0)),
            nodes=1,
            origin=_COMMONMARK,
        ),
    ]
    productions.extend(
        Production(
            name=f"markdown-html:{name}",
            symbol="block",
            parts=(source.encode("utf-8"),),
            nodes=nodes,
            origin=_GFM if name in {"table", "s", "del"} else _COMMONMARK,
            height=height,
        )
        for name, source, nodes, height in html_rows
    )
    return compile_grammar(productions, "root")


_COMMONMARK: Final[str] = "https://spec.commonmark.org/0.31.2/"
_GFM: Final[str] = "https://github.github.com/gfm/"
_MARKDOWN_READER_SOURCE: Final[str] = (
    "https://github.com/executablebooks/markdown-it-py/tree/36c5f547144df2d01970a5792d68c71a3380b227"
)
_MARKDOWN_RULES: Final[tuple[str, ...]] = (
    "table",
    "code",
    "fence",
    "blockquote",
    "hr",
    "list",
    "reference",
    "html_block",
    "heading",
    "lheading",
    "paragraph",
    "text",
    "linkify-disabled",
    "newline",
    "escape",
    "backticks",
    "strikethrough",
    "emphasis",
    "link",
    "image",
    "autolink",
    "html_inline",
    "entity",
)
_FLOW_INLINE: Final[frozenset[str]] = frozenset({"#text", "a", "em", "strong", "s", "img", "br", "code"})
_INLINE_HOSTS: Final[frozenset[str]] = frozenset({
    "p",
    "li",
    "td",
    "th",
    "a",
    "em",
    "strong",
    "b",
    "i",
    "s",
    "del",
    "span",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
})
_INLINE_TEXT: Final[frozenset[str]] = frozenset({"a", "em", "strong", "b", "i", "s", "del", "span"})
_LITERAL_INLINE: Final[frozenset[str]] = _INLINE_TEXT | {"code", "img"}
_ALLOWED: Final[frozenset[str]] = _INLINE_HOSTS | {
    "div",
    "hr",
    "pre",
    "code",
    "blockquote",
    "ul",
    "ol",
    "table",
    "thead",
    "tbody",
    "tr",
    "img",
    "br",
}
# CommonMark and GFM write none of these without content: emphasis and code spans need a character (6.1, 6.2), a
# paragraph a non-blank line (4.8), a list an item (5.3) and a table a header cell (GFM 4.10)
_CONTENT_REQUIRED: Final[frozenset[str]] = frozenset({"p", "strong", "em", "s", "code", "ul", "ol", "table", "tr"})
_EMPHASIS: Final[frozenset[str]] = frozenset({"strong", "em", "s"})
# tells the pieces of one split emphasis element from those of another
_RUNS: Final[itertools.count[int]] = itertools.count()
_Line: TypeAlias = Literal["", "link", "cell", "html"]
_BOUNDARY: Final[_Meaning] = _Meaning("#block", (), ())
_HEADINGS: Final[frozenset[str]] = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
# WHATWG Rendering 15.3.1 draws none of these; script and style hold code in every namespace
_HIDDEN: Final[frozenset[str]] = frozenset({
    "area",
    "base",
    "basefont",
    "datalist",
    "head",
    "link",
    "meta",
    "noembed",
    "noframes",
    "param",
    "rp",
    "script",
    "style",
    "template",
    "title",
})
# the WHATWG content models of the containers whose Markdown syntax can hold nothing else (4.4.5-4.4.8, 4.9)
_CONTENT_MODEL: Final[MappingProxyType[str, frozenset[str]]] = MappingProxyType({
    "ul": frozenset({"li", "script"}),
    "ol": frozenset({"li", "script"}),
    "table": frozenset({"thead", "tbody", "tr", "script"}),
    "thead": frozenset({"tr", "script"}),
    "tbody": frozenset({"tr", "script"}),
    "tr": frozenset({"td", "th", "script"}),
})
_READER: Final[_FaithfulMarkdown] = _FaithfulMarkdown()
_RAW_GRAMMAR: Final[Grammar] = _raw_grammar()
_HTML_GRAMMAR: Final[Grammar] = _html_grammar()

__all__ = [
    "MarkdownProfileError",
    "MarkdownRecord",
    "main",
    "markdown_controls",
    "markdown_generate",
    "markdown_grammar",
    "markdown_html_check",
    "markdown_html_meaning",
    "markdown_snapshot",
    "markdown_source_check",
    "markdown_source_seeds",
]

if __name__ == "__main__":
    raise SystemExit(main())
