from __future__ import annotations

import copy
import gc
import os
import pickle  # ruff:ignore[suspicious-pickle-import]  # round-tripping our own trusted payloads
import random
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # fixed argv, generated child script
import sys
import sysconfig
import textwrap
import threading
from functools import partial
from typing import TYPE_CHECKING, Final, TypeVar

import pytest

from turbohtml import (
    CData,
    Comment,
    Doctype,
    Document,
    DocumentFragment,
    Element,
    Html,
    HTMLParseError,
    IncrementalParser,
    Node,
    ParseError,
    ProcessingInstruction,
    Range,
    ShadowRoot,
    Text,
    Tokenizer,
    parse,
    parse_xml,
    tokenize,
)
from turbohtml.transform import Transform

if TYPE_CHECKING:
    from collections.abc import Callable

    from traced_bytes import PeakBytes
    from work_steps import WorkSteps

# Each fixture exercises a different resumable corner of the tree builder: text and
# attributes, rawtext (script/style/title/textarea) whose content can split across a
# feed, table foster-parenting, select, template, foreign content, the adoption
# agency, comments, doctype, and CR normalization.
_DOCUMENTS: Final[list[pytest.ParameterSet]] = [
    pytest.param("", id="empty"),
    pytest.param("<!DOCTYPE html><p class=x>Hello <b>wo</b>rld</p>", id="doctype-text-attr"),
    pytest.param("<title>A &amp; B</title><script>var x = 1 < 2;</script>", id="rawtext"),
    pytest.param("<textarea>\nkept</textarea><style>p{color:red}</style>", id="textarea-style"),
    pytest.param("<table><tr><td>cell</td></tr>stray<caption>c</caption></table>", id="table-foster"),
    pytest.param("<select><option>a<option>b</select><p>after", id="select"),
    pytest.param("<template><tr><td>x</td></tr></template>", id="template"),
    pytest.param("<svg><circle/><foreignObject><div>d</div></foreignObject></svg>", id="foreign"),
    pytest.param("<b>1<i>2</b>3</i>4", id="adoption-agency"),
    pytest.param("<!-- a comment --><p>after the comment</p>", id="comment"),
    pytest.param("<div><p>a<p>b<p>c</div>", id="implied-end-tags"),
    pytest.param("line one\r\nline two\rline three", id="cr-normalization"),
    pytest.param("<p>n\x00ul</p>", id="nul"),
    pytest.param("<p>\x00</p><p>名名名\x00名</p>", id="nul-before-two-byte-chunks"),
    pytest.param("<p>\x00</p><p>😀😀😀\x00😀</p>", id="nul-before-four-byte-chunks"),
    pytest.param("plain text with no tags at all", id="plain-text"),
]

_CHUNK_SIZES: Final[list[pytest.ParameterSet]] = [
    pytest.param(size, id=f"chunk-{size}") for size in (1, 2, 3, 5, 8, 13)
]


@pytest.mark.parametrize("document", _DOCUMENTS)
@pytest.mark.parametrize("chunk", _CHUNK_SIZES)
def test_chunked_str_matches_whole(document: str, chunk: int) -> None:
    assert _stream(document, chunk) == parse(document).html


def _stream(document: str, chunk: int) -> str:
    parser = IncrementalParser()
    for start in range(0, len(document), chunk):
        parser.feed(document[start : start + chunk])
    return parser.close().html


@pytest.mark.parametrize("document", _DOCUMENTS)
def test_one_character_at_a_time_matches_whole(document: str) -> None:
    parser = IncrementalParser()
    for character in document:
        parser.feed(character)
    assert parser.close().html == parse(document).html


# A U+0000 makes the text builder filter NUL; the streaming path must flag it from
# whatever storage width the fed chunk happens to use, so feed each width whole.
_WIDE_WIDTHS: Final[list[pytest.ParameterSet]] = [
    pytest.param("<p>café ☃ two-byte plain</p>", id="two-byte"),
    pytest.param("<p>café\x00☃ two-byte nul</p>", id="two-byte-nul"),
    pytest.param("<p>math 🦄 four-byte plain</p>", id="four-byte"),
    pytest.param("<p>🦄\x00 four-byte nul</p>", id="four-byte-nul"),
]


@pytest.mark.parametrize("document", _WIDE_WIDTHS)
def test_wide_storage_widths_single_feed_match_whole(document: str) -> None:
    parser = IncrementalParser()
    parser.feed(document)  # one feed keeps the chunk at the string's natural width
    assert parser.close().html == parse(document).html


def test_close_returns_a_document() -> None:
    parser = IncrementalParser()
    parser.feed("<p>hi</p>")
    document = parser.close()
    assert isinstance(document, Document)
    paragraph = document.find("p")
    assert paragraph is not None
    assert paragraph.text == "hi"


def test_str_parse_has_no_encoding() -> None:
    parser = IncrementalParser()
    parser.feed("<p>x</p>")
    assert parser.close().encoding is None


@pytest.mark.parametrize("chunk", [1, 2, 3, 4, 7])
def test_utf8_chunked_matches_decoded_str(chunk: int) -> None:
    # 2-, 3-, and 4-byte UTF-8 sequences
    multibyte: str = "<p>café — ☃ — 🦄</p>"
    raw = multibyte.encode("utf-8")
    parser = IncrementalParser()
    for start in range(0, len(raw), chunk):
        parser.feed(raw[start : start + chunk])
    assert parser.close().html == parse(multibyte).html


def test_bytes_parse_reports_its_encoding() -> None:
    # an alias resolves to its WHATWG canonical name, the same one parse(bytes) reports
    parser = IncrementalParser(encoding="iso-8859-1")
    parser.feed("héllo".encode("latin-1"))
    document = parser.close()
    assert document.encoding == "windows-1252"
    paragraph = document.find("body")
    assert paragraph is not None
    assert "héllo" in paragraph.text


def test_explicit_encoding_decodes_each_chunk() -> None:
    text = "<p>naïve façade</p>"
    raw = text.encode("latin-1")
    parser = IncrementalParser(encoding="iso-8859-1")
    for byte in raw:
        parser.feed(bytes([byte]))
    assert parser.close().html == parse(text).html


def test_mixed_str_and_bytes_chunks() -> None:
    parser = IncrementalParser()
    parser.feed("<p>")
    parser.feed("café".encode())
    parser.feed("</p>")
    document = parser.close()
    paragraph = document.find("p")
    assert paragraph is not None
    assert paragraph.text == "café"
    assert document.encoding == "UTF-8"  # a bytes chunk resolved the label


def test_bytearray_and_memoryview_are_accepted() -> None:
    parser = IncrementalParser()
    parser.feed(bytearray(b"<p>a"))  # ty: ignore[invalid-argument-type]  # any buffer is accepted at runtime
    parser.feed(memoryview(b"b</p>"))  # ty: ignore[invalid-argument-type]  # any buffer is accepted at runtime
    paragraph = parser.close().find("p")
    assert paragraph is not None
    assert paragraph.text == "ab"


def test_unknown_encoding_raises_on_first_bytes_feed() -> None:
    parser = IncrementalParser(encoding="not-a-real-codec")
    with pytest.raises(LookupError):
        parser.feed(b"<p>x</p>")


def test_surrogate_encoding_name_raises_on_first_bytes_feed() -> None:
    parser = IncrementalParser(encoding="\udc80")  # no UTF-8 form for the codec lookup
    with pytest.raises(UnicodeEncodeError):
        parser.feed(b"<p>x</p>")


@pytest.mark.parametrize(
    ("encoding", "raw"),
    [
        pytest.param("big5", b"<p>\x87\x40\x88\x62\x98\x40", id="big5-combination-and-astral"),
        pytest.param("euc-kr", b"<p>\x81\x41\xb0\xa1", id="euc-kr"),
        pytest.param("shift_jis", b"<p>\x81\x60\x80", id="shift_jis"),
        pytest.param("euc-jp", b"<p>\xa1\xc1\x8f\xa1\xa1", id="euc-jp-jis0212"),
        pytest.param("gb18030", b"<p>\x80\x81\x30\x81\x30\xa3\xa0", id="gb18030-four-byte"),
        pytest.param("iso-2022-jp", b"<p>\x1b(I\x21\x1b(B", id="iso-2022-jp-katakana"),
        pytest.param("x-user-defined", b"<p>\x80\xff", id="x-user-defined"),
        pytest.param("koi8-u", b"<p>\xae\xbe", id="koi8-u"),
        pytest.param("utf-8", "<p>日本語".encode(), id="utf-8"),
        pytest.param("utf-16le", "<p>日本語".encode("utf-16-le"), id="utf-16le"),
        pytest.param("utf-16be", "<p>日本語".encode("utf-16-be"), id="utf-16be"),
    ],
)
@pytest.mark.parametrize("chunk", [pytest.param(1, id="one-byte"), pytest.param(2, id="two-byte")])
def test_a_sequence_split_across_chunks_decodes_as_one_piece(encoding: str, raw: bytes, chunk: int) -> None:
    # the decoder holds back the trailing bytes of a sequence the next chunk may complete, and its ISO-2022-JP mode
    # survives the boundary even though its bytes do not
    assert _streamed(raw, encoding, chunk) == parse(raw, encoding=encoding).text


def _streamed(raw: bytes, encoding: str, chunk: int) -> str:
    parser = IncrementalParser(encoding=encoding)
    for start in range(0, len(raw), chunk):
        parser.feed(raw[start : start + chunk])
    return parser.close().text


@pytest.mark.parametrize(
    ("encoding", "raw"),
    [
        pytest.param("windows-1252", b"\xef\xbb\xbf<p>\xc3\xa9", id="utf-8-mark-outranks-label"),
        pytest.param("utf-8", "\ufeff<p>\xe9".encode("utf-16-le"), id="utf-16le-mark"),
        pytest.param("windows-1252", "\ufeff<p>\xe9".encode("utf-16-be"), id="utf-16be-mark"),
        pytest.param("windows-1252", b"\xef\xbb<p>", id="partial-utf-8-mark"),
        pytest.param("windows-1252", b"\xfe<p>", id="partial-utf-16-mark"),
        pytest.param("windows-1252", b"\xef", id="mark-prefix-at-close"),
        pytest.param("utf-8", b"<p>x", id="no-mark"),
    ],
)
@pytest.mark.parametrize(
    "chunk",
    [pytest.param(1, id="one-byte"), pytest.param(2, id="two-byte"), pytest.param(64, id="whole")],
)
def test_a_byte_order_mark_decides_the_stream_encoding(encoding: str, raw: bytes, chunk: int) -> None:
    parser = IncrementalParser(encoding=encoding)
    for start in range(0, len(raw), chunk):
        parser.feed(raw[start : start + chunk])
    document = parser.close()
    expected = parse(raw, encoding=encoding)
    assert (document.text, document.encoding) == (expected.text, expected.encoding)


def test_a_byte_order_mark_after_an_empty_chunk_is_stripped() -> None:
    parser = IncrementalParser(encoding="windows-1252")
    parser.feed(b"")
    parser.feed(b"\xef\xbb\xbf\xc3\xa9")
    assert parser.close().text == "\xe9"


def test_a_label_alias_reports_its_canonical_name() -> None:
    parser = IncrementalParser(encoding="iso-8859-1")
    parser.feed(b"caf\xe9")
    assert parser.close().encoding == "windows-1252"


def test_an_unsupported_label_raises_on_the_first_bytes_chunk() -> None:
    parser = IncrementalParser(encoding="latin-1")  # a CPython alias the spec does not name
    with pytest.raises(LookupError, match="unknown encoding: latin-1"):
        parser.feed(b"x")


def test_the_replacement_encoding_yields_one_replacement_char_for_the_whole_stream() -> None:
    parser = IncrementalParser(encoding="hz-gb-2312")
    parser.feed(b"<p>abc")
    parser.feed(b"def")
    assert parser.close().text == "�"


def test_an_escape_that_ends_a_chunk_keeps_the_mode_it_interrupted() -> None:
    # 0x1B abandons the pair 0x24 opened, and lands the decoder in the escape state with nothing left in the chunk. The
    # end-of-stream probe that finds the escape incomplete falls back to the output state, so the next chunk has to
    # resume in the escape state rather than read 0x38 as a lead byte.
    parser = IncrementalParser(encoding="iso-2022-jp")
    raw = b"\x1b$B$\x1b8M"
    parser.feed(raw[:5])
    parser.feed(raw[5:])
    assert parser.close().text == "��戸"


def test_an_escape_that_ends_a_chunk_leaves_room_for_the_error_it_owes() -> None:
    # 0x1B is spent with the lead byte it cuts short, so the U+FFFD the failed escape costs goes out before the next
    # chunk spends a byte: a chunk exactly as long as the decode scratch (64 code points at first) then yields one code
    # point more than it has bytes. A regression writes that one past the scratch and still returns the right text, so
    # the chunks run in a child whose allocator checks the bytes behind a block when the parser frees it
    script: Final[str] = textwrap.dedent("""
        from turbohtml import IncrementalParser

        parser = IncrementalParser(encoding="iso-2022-jp")
        parser.feed(b"\\x1b$B!\\x1b")
        parser.feed(bytes(64))
        document = parser.close()
        del parser
        print(document.text == "\\ufffd" * 66)
    """)
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed argv, generated child script
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={**os.environ, "PYTHONMALLOC": "debug"},
    )
    assert (result.returncode, result.stdout) == (0, "True\n"), result.stderr


def test_a_chunk_that_ends_inside_a_second_escape_is_held_back_whole() -> None:
    # an escape that only switches the mode emits nothing, so the decoder is still inside the same step when the chunk
    # runs out two bytes into the next escape, and all five bytes wait for the chunk that completes it. The first chunk
    # of a stream decodes its three leading bytes apart from the rest, hence the chunk ahead of it
    parser = IncrementalParser(encoding="iso-2022-jp")
    parser.feed(b"abc")
    parser.feed(b"\x1b(B\x1b(")
    parser.feed(b"J\\")
    assert parser.close().text == "abc\ufffd\xa5"


def test_a_chunk_past_the_scratch_capacity_grows_it_geometrically() -> None:
    # the held-back tail makes each chunk a byte or two longer than the last, so the decode scratch grows by doubling
    # rather than reallocating on every feed; drive the first growth from nothing and a second from a live buffer
    parser = IncrementalParser(encoding="shift_jis")
    first, second = "あ" * 100, "い" * 500
    parser.feed(first.encode("shift_jis"))
    parser.feed(second.encode("shift_jis"))
    assert parser.close().text == first + second


def test_feed_after_close_raises() -> None:
    parser = IncrementalParser()
    parser.feed("<p>x</p>")
    parser.close()
    with pytest.raises(ValueError, match="closed"):
        parser.feed("<p>more</p>")


def test_double_close_raises() -> None:
    parser = IncrementalParser()
    parser.feed("<p>x</p>")
    parser.close()
    with pytest.raises(ValueError, match="already closed"):
        parser.close()


def test_feed_rejects_other_types() -> None:
    parser = IncrementalParser()
    with pytest.raises(TypeError, match="str or a bytes-like object"):
        parser.feed(123)  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


def test_encoding_must_be_str() -> None:
    with pytest.raises(TypeError):
        IncrementalParser(encoding=b"utf-8")  # ty: ignore[invalid-argument-type]  # passes a wrong type on purpose to check the runtime rejection


def test_context_manager_closes_inside_block() -> None:
    with IncrementalParser() as parser:
        assert isinstance(parser, IncrementalParser)
        parser.feed("<p>hi</p>")
        document = parser.close()  # exit then sees a spent parser and does nothing
    paragraph = document.find("p")
    assert paragraph is not None
    assert paragraph.text == "hi"


def test_context_manager_discards_abandoned_parse() -> None:
    with IncrementalParser() as parser:
        parser.feed("<p>partial")
        # leaving the block without close() releases the in-progress C stream
    with pytest.raises(ValueError, match="closed"):
        parser.feed("<p>x</p>")


def test_parser_discarded_without_close() -> None:  # simplint: ignore[test-without-assertion]  # ASan judges it
    parser = IncrementalParser()
    parser.feed("<div><p>unfinished")
    del parser  # dealloc must free the in-progress stream without a close()


def test_default_encoding_is_utf8() -> None:
    parser = IncrementalParser()
    parser.feed("é".encode())  # decoded via the default utf-8 label
    assert parser.close().encoding == "UTF-8"


_T = TypeVar("_T")


def _roundtrip(value: _T) -> _T:
    return pickle.loads(pickle.dumps(value))  # ruff:ignore[suspicious-pickle-usage]  # our own trusted payload


@pytest.mark.parametrize(
    "node",
    [
        pytest.param(Text("a & b <ok>"), id="text"),
        pytest.param(Comment("a note"), id="comment"),
        pytest.param(CData("x < y & z"), id="cdata"),
        pytest.param(ProcessingInstruction("xml-stylesheet", 'href="a.css"'), id="pi"),
        pytest.param(ProcessingInstruction("php", ""), id="pi-empty"),
    ],
)
def test_leaf_nodes_round_trip(node: Text | Comment | CData | ProcessingInstruction) -> None:
    clone = _roundtrip(node)
    assert clone is not node
    assert type(clone) is type(node)
    assert clone.html == node.html


def test_element_with_attributes_and_children_round_trips() -> None:
    element = Element("div", {"class": ["card", "lg"], "id": "x", "hidden": None})
    heading = Element("h2")
    heading.text = "Title"
    element.append(heading)
    element.append(Text("tail"))
    clone = _roundtrip(element)
    assert clone.html == '<div class="card lg" id="x" hidden=""><h2>Title</h2>tail</div>'


def test_parser_produced_invalid_tag_name_round_trips() -> None:
    # the tokenizer keeps a '<' in a tag name ("a<b" from "<a<b>"), a name Element() rejects; pickle
    # reconstruction must rebuild it through the trusted builder, not the validating constructor (issue #83).
    element = next(node for node in parse("<a<b>x").descendants if isinstance(node, Element) and "<" in node.tag)
    assert element.tag == "a<b"
    clone = _roundtrip(element)
    assert isinstance(clone, Element)
    assert (clone.tag, clone.html) == ("a<b", element.html)


def test_nested_pi_and_cdata_survive_pickling() -> None:
    # serialize-and-reparse would fold these; pickling carries the child list
    host = Element("host")
    host.append(ProcessingInstruction("t", "d"))
    host.append(CData("raw"))
    assert _roundtrip(host).html == "<host><?t d><![CDATA[raw]]></host>"


@pytest.mark.parametrize("tag", ["style", "xmp", "iframe"])
def test_rawtext_element_keeps_literal_text_across_pickle(tag: str) -> None:
    # a raw-text element serializes its text verbatim; the round-trip must not start escaping it (issue #86)
    element = parse(f"<{tag}>x < y</{tag}>").find(tag)
    assert isinstance(element, Element)
    assert element.html == f"<{tag}>x < y</{tag}>"
    assert _roundtrip(element).html == element.html


def test_document_round_trips() -> None:
    doc = parse("<!DOCTYPE html><title>Hi</title><p id=a>x</p><!--c-->")
    clone = _roundtrip(doc)
    assert isinstance(clone, Document)
    assert clone.html == doc.html


def test_xml_document_round_trips_case_sensitively() -> None:
    clone = _roundtrip(parse_xml('<Root Attr="v"><Child X="1"/><![CDATA[r]]><?pi d?></Root>'))
    assert isinstance(clone, Document)
    root = clone.root
    assert isinstance(root, Element)
    assert root.attrs["Attr"] == "v"
    assert "attr" not in root.attrs
    assert root.html == '<Root Attr="v"><Child X="1"></Child><![CDATA[r]]><?pi d></Root>'


def test_xml_element_subtree_round_trips_case_sensitively() -> None:
    root = parse_xml('<Root><Child X="1"><Gc Y="2"/></Child></Root>').root
    assert isinstance(root, Element)
    clone = _roundtrip(root.children[0])
    assert isinstance(clone, Element)
    assert clone.tag == "Child"
    assert clone.attrs["X"] == "1"
    assert "x" not in clone.attrs
    grandchild = clone.children[0]
    assert isinstance(grandchild, Element)
    assert grandchild.tag == "Gc"
    assert grandchild.attrs["Y"] == "2"


@pytest.mark.parametrize(
    ("markup", "public_id", "system_id"),
    [
        pytest.param("<!DOCTYPE html>", None, None, id="name-only"),
        pytest.param(
            '<!DOCTYPE html PUBLIC "-//W3C//DTD HTML 4.01//EN" "http://www.w3.org/TR/html4/strict.dtd">',
            "-//W3C//DTD HTML 4.01//EN",
            "http://www.w3.org/TR/html4/strict.dtd",
            id="public-and-system",
        ),
        # a missing sibling identifier must stay None across the round-trip, not collapse to ""
        pytest.param('<!DOCTYPE html PUBLIC "p">', "p", None, id="public-only-missing-system"),
        pytest.param('<!DOCTYPE html SYSTEM "s">', None, "s", id="system-only-missing-public"),
        pytest.param('<!DOCTYPE html PUBLIC "p" "">', "p", "", id="public-and-empty-system"),
        # an embedded quote in a single-quoted identifier must survive the round-trip (part of #478)
        pytest.param("<!DOCTYPE html PUBLIC 'pub\"lic' 'sys\"tem'>", 'pub"lic', 'sys"tem', id="embedded-quotes"),
    ],
)
def test_doctype_round_trips(markup: str, public_id: str | None, system_id: str | None) -> None:
    doctype = parse(markup).children[0]
    assert isinstance(doctype, Doctype)
    clone = _roundtrip(doctype)
    assert isinstance(clone, Doctype)
    assert (clone.name, clone.public_id, clone.system_id) == ("html", public_id, system_id)


def test_pickled_element_is_independent() -> None:
    element = Element("p")
    element.append(Text("x"))
    clone = _roundtrip(element)
    assert isinstance(clone, Element)
    clone.append(Element("b"))  # editing the clone must not touch the original
    assert element.html == "<p>x</p>"
    assert clone.html == "<p>x<b></b></p>"


@pytest.mark.parametrize(
    ("html", "container"),
    [
        pytest.param("<svg><rect></rect></svg>", "svg", id="svg"),
        pytest.param("<math><mi>x</mi></math>", "math", id="mathml"),
    ],
)
def test_foreign_element_round_trip_keeps_namespace(html: str, container: str) -> None:
    parent = parse(html).find(container)
    assert parent is not None
    child = parent.children[0]
    assert isinstance(child, Element)
    clone = _roundtrip(child)
    assert isinstance(clone, Element)
    assert clone.namespace == child.namespace  # not reset to Namespace.HTML on the round-trip (issue #85)


@pytest.mark.parametrize(
    ("markup", "code", "line", "col"),
    [
        pytest.param("<div", "eof-in-tag", 1, 4, id="eof-in-tag"),
        pytest.param("<div foo", "eof-in-tag", 1, 8, id="eof-in-tag-attr"),
        pytest.param("<!--unclosed", "eof-in-comment", 1, 12, id="eof-in-comment"),
        pytest.param("<!DOCTYPE", "eof-in-doctype", 1, 9, id="eof-in-doctype"),
        pytest.param("<a b b>", "duplicate-attribute", 1, 6, id="duplicate-attribute"),
        pytest.param("<!-->", "abrupt-closing-of-empty-comment", 1, 4, id="abrupt-empty-comment"),
        pytest.param("<!--->", "abrupt-closing-of-empty-comment", 1, 5, id="abrupt-empty-comment-dash"),
        pytest.param("</>", "missing-end-tag-name", 1, 2, id="missing-end-tag-name"),
        pytest.param("<html><!DOCTYPE html>", "unexpected-doctype", 1, 6, id="unexpected-doctype"),
        pytest.param("<!DOCTYPEhtml>", "missing-whitespace-before-doctype-name", 1, 9, id="doctype-no-space"),
        pytest.param("<!DOCTYPE>", "missing-doctype-name", 1, 9, id="doctype-no-name"),
        pytest.param('<!DOCTYPE a PUBLIC"x">', "missing-whitespace-after-doctype-public-keyword", 1, 18, id="public"),
        pytest.param('<!DOCTYPE a SYSTEM"x">', "missing-whitespace-after-doctype-system-keyword", 1, 18, id="system"),
        pytest.param("<!DOCTYPE a x>", "invalid-character-sequence-after-doctype-name", 1, 12, id="doctype-junk"),
        pytest.param("<0>", "invalid-first-character-of-tag-name", 1, 1, id="bad-tag-name"),
        pytest.param("<div/ id=1>", "unexpected-solidus-in-tag", 1, 5, id="stray-solidus"),
        pytest.param('<a b="c"d>', "missing-whitespace-between-attributes", 1, 8, id="no-space-between-attrs"),
        pytest.param("<a =b>", "unexpected-equals-sign-before-attribute-name", 1, 3, id="leading-equals"),
        pytest.param("<a b=>", "missing-attribute-value", 1, 5, id="empty-attribute-value"),
        pytest.param("<a b<c>", "unexpected-character-in-attribute-name", 1, 4, id="lt-in-attr-name"),
        pytest.param("<a b=c`>", "unexpected-character-in-unquoted-attribute-value", 1, 6, id="backtick-in-value"),
        pytest.param("<!x>", "incorrectly-opened-comment", 1, 2, id="bogus-comment"),
        pytest.param("<!--x--!>", "incorrectly-closed-comment", 1, 8, id="bang-before-close"),
        pytest.param("<![CDATA[x]]>", "cdata-in-html-content", 1, 8, id="cdata-outside-foreign"),
        pytest.param("&#;", "absence-of-digits-in-numeric-character-reference", 1, 2, id="no-digits"),
        pytest.param("&#xd800;", "surrogate-character-reference", 1, 8, id="surrogate-reference"),
        pytest.param("&#xfdd0;", "noncharacter-character-reference", 1, 8, id="noncharacter-reference"),
        pytest.param("&#x0000;", "null-character-reference", 1, 8, id="null-reference"),
        pytest.param("&#013;", "control-character-reference", 1, 6, id="control-reference"),
        pytest.param("&NotARealEntity;", "unknown-named-character-reference", 1, 15, id="unknown-entity"),
        pytest.param("a\x0bz", "control-character-in-input-stream", 1, 1, id="control-in-input"),
        pytest.param("a\ufdd0z", "noncharacter-in-input-stream", 1, 1, id="noncharacter-in-input"),
        pytest.param("a\ud800z", "surrogate-in-input-stream", 1, 1, id="surrogate-in-input"),
        pytest.param("a\x00b", "unexpected-null-character", 1, 1, id="null-in-data"),
    ],
)
def test_single_error(markup: str, code: str, line: int, col: int) -> None:
    errors = parse(markup).errors
    assert len(errors) == 1
    assert (errors[0].code, errors[0].line, errors[0].col) == (code, line, col)


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        # the control character precedes the tag error at the same position, as the spec reads
        # the input stream before the tokenizer consumes the character
        pytest.param(
            "<\x01",
            ["control-character-in-input-stream", "invalid-first-character-of-tag-name"],
            id="same-position-preprocessing-first",
        ),
        pytest.param(
            "<0>\x01",
            ["invalid-first-character-of-tag-name", "control-character-in-input-stream"],
            id="tokenizer-error-comes-first",
        ),
        pytest.param(
            "\x01\n<0>",
            ["control-character-in-input-stream", "invalid-first-character-of-tag-name"],
            id="preprocessing-error-on-the-earlier-line",
        ),
        pytest.param(
            "<0>\n\x01",
            ["invalid-first-character-of-tag-name", "control-character-in-input-stream"],
            id="tokenizer-error-on-the-earlier-line",
        ),
    ],
)
def test_preprocessing_errors_interleave_by_position(markup: str, expected: list[str]) -> None:
    # the spec reads the input stream before the tokenizer consumes the character, so a
    # preprocessing error precedes a tokenizer error raised at the same position
    assert [error.code for error in parse(markup).errors] == expected


# the tokenizer core is stamped once per PyUnicode storage width, so each width has to run
_WIDTHS: Final[list[pytest.ParameterSet]] = [
    pytest.param("", id="ucs1"),
    pytest.param("\u20ac", id="ucs2"),
    pytest.param("\U0001f600", id="ucs4"),
]


@pytest.mark.parametrize("prefix", _WIDTHS)
@pytest.mark.parametrize(
    "reference",
    [
        pytest.param("&#9;", id="tab"),
        pytest.param("&#10;", id="line-feed"),
        pytest.param("&#12;", id="form-feed"),
        pytest.param("&#32;", id="space"),
    ],
)
def test_ascii_whitespace_references_are_not_control_references(prefix: str, reference: str) -> None:
    assert parse(prefix + reference).errors == []


@pytest.mark.parametrize("prefix", _WIDTHS)
def test_a_name_longer_than_the_table_still_reports_the_semicolon(prefix: str) -> None:
    errors = parse(f"{prefix}&{'a1' * 40};").errors
    assert [error.code for error in errors] == ["unknown-named-character-reference"]


@pytest.mark.parametrize("prefix", _WIDTHS)
@pytest.mark.parametrize(
    "tail",
    [pytest.param(" ", id="followed-by-text"), pytest.param("", id="ends-the-input")],
)
def test_a_name_longer_than_the_table_without_a_semicolon_is_literal(prefix: str, tail: str) -> None:
    assert parse(f"{prefix}&{'a1' * 40}{tail}").errors == []


@pytest.mark.parametrize("prefix", _WIDTHS[1:])
@pytest.mark.parametrize(
    ("newline", "expected_line"),
    [
        pytest.param("\r\n", 2, id="crlf"),
        pytest.param("\r", 2, id="lone-cr"),
        pytest.param("", 1, id="no-newline"),
    ],
)
def test_wide_input_normalizes_newlines_when_locating_errors(prefix: str, newline: str, expected_line: int) -> None:
    # the preprocessing walk counts lines over the newline-normalized stream the tokenizer reads
    errors = parse(f"{prefix}\x01{newline}\x02").errors
    assert [(error.code, error.line) for error in errors] == [
        ("control-character-in-input-stream", 1),
        ("control-character-in-input-stream", expected_line),
    ]


@pytest.mark.parametrize("prefix", _WIDTHS[1:])
def test_wide_input_ending_in_a_carriage_return(prefix: str) -> None:
    # the CR has no character after it to pair with, so the lookahead must not read past the end
    assert [error.code for error in parse(f"{prefix}\x01\r").errors] == ["control-character-in-input-stream"]


def test_a_long_text_run_still_reports_a_null() -> None:
    # the run scanners are vectorized, so the NUL must stop a block, not only a scalar tail
    assert [error.code for error in parse(f"{'a' * 64}\x00").errors] == ["unexpected-null-character"]


@pytest.mark.parametrize("prefix", _WIDTHS)
def test_an_overlong_reference_suspends_until_the_input_ends(prefix: str) -> None:
    # the reference helper waits for more input rather than deciding on a partial name
    tokenizer = Tokenizer()
    assert list(tokenizer.feed(f"{prefix}&{'a' * 40}")) == []
    assert [token.data for token in tokenizer.close()] == [f"{prefix}&{'a' * 40}"]


def test_reading_errors_twice_reports_the_same_list() -> None:
    # the preprocessing errors are folded in on the first read, and once only
    document = parse("a\x01b")
    first = [error.code for error in document.errors]
    assert first == ["control-character-in-input-stream"]
    assert [error.code for error in document.errors] == first


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<div", id="tokenizer-eof-in-tag"),
        pytest.param("<a b b>", id="tokenizer-duplicate-attribute"),
        pytest.param("a\x01b", id="preprocessing-control"),
        pytest.param("<p>￾</p>", id="preprocessing-noncharacter"),
        pytest.param("<p>\ud800</p>", id="preprocessing-surrogate"),
        pytest.param("<p a=1 a=2>\x02", id="both-kinds-interleaved"),
        pytest.param("a\r\n\x01b", id="control-after-a-crlf"),
        pytest.param("a\r\x01b", id="control-after-a-lone-cr"),
        pytest.param("<p>\x00</p>名\r\n\x01😀\ud800<a b b>", id="errors-after-nul-with-width-changes"),
    ],
)
def test_a_streamed_document_reports_the_errors_parse_reports(markup: str) -> None:
    # the streaming tokenizer collects into the tree's sink, and each chunk is swept for the preprocessing errors the
    # states never see, so one byte at a time yields exactly what the whole buffer does, positions included
    expected = [(error.code, error.line, error.col) for error in parse(markup).errors]
    assert _tree_parse_errors_streamed(markup) == expected
    assert expected != []


def _tree_parse_errors_streamed(markup: str, chunk: int = 1) -> list[tuple[str, int, int]]:
    parser = IncrementalParser()
    for start in range(0, len(markup), chunk):
        parser.feed(markup[start : start + chunk])
    return [(error.code, error.line, error.col) for error in parser.close().errors]


@pytest.mark.parametrize(
    ("offset", "length"),
    [
        pytest.param(16, 48, id="first-32-byte-block"),
        pytest.param(40, 64, id="second-32-byte-block"),
        pytest.param(56, 64, id="trailing-16-byte-block"),
    ],
)
def test_a_nul_in_a_long_text_run_is_reported(offset: int, length: int) -> None:
    # the data state reports a NUL wherever it sits, and the blocks the long text scan skips must stop at it
    markup = f"{'a' * offset}\x00{'b' * (length - offset - 1)}"
    assert _whole_errors(markup) == [("unexpected-null-character", 1, offset)]


def _whole_errors(markup: str) -> list[tuple[str, int, int]]:
    return [(error.code, error.line, error.col) for error in parse(markup).errors]


@pytest.mark.parametrize("chunk", [1, 2, 3, 7, 4096])
def test_a_streamed_nul_after_a_long_run_matches_one_shot(chunk: int) -> None:
    markup = 'ab\x0c>bb>gh">\x0c\r\x01>gg>éé\n"\taf\x01p\x00\n"\tp\t\'\x7f\tgé\n&>\r<\x7f\x85<\x00<'
    expected = _whole_errors(markup)
    assert ("unexpected-null-character", 3, 6) in expected
    assert _tree_parse_errors_streamed(markup, chunk) == expected


@pytest.mark.parametrize("chunk", [1, 2, 3, 7, 4096])
def test_seeded_random_markup_streams_the_errors_parse_reports(chunk: int) -> None:
    # Latin-1 strings stay on the one-byte scan, where the long blocks are skipped; the wide ones cover the other widths
    rng = random.Random(20261118)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed seed reproduces the sample
    latin = {
        "a": 4,
        "b": 4,
        " ": 4,
        "é": 2,
        "\n": 2,
        "\r": 1,
        "\t": 2,
        ">": 1,
        "\x01": 1,
        "\x0c": 1,
        "\x7f": 1,
        "\x00": 3,
        "<": 0.5,
        "&": 0.5,
        "=": 1,
        '"': 1,
        "'": 1,
        "\x85": 1,
    }

    def sample() -> str:
        weights = latin | {"日": 1, "🎉": 1} if rng.random() < 0.5 else latin
        population = list(weights)
        return "".join(rng.choices(population, weights=[weights[char] for char in population], k=rng.randrange(0, 160)))

    markups = [sample() for _ in range(300)]
    assert [markup for markup in markups if _tree_parse_errors_streamed(markup, chunk) != _whole_errors(markup)] == []


def test_a_crlf_split_across_a_feed_counts_one_line_break() -> None:
    # the tokenizer reads a newline-normalized stream: the U+000A that opens the second chunk finishes the break the
    # first chunk's U+000D opened, so the control character that follows is on line 2, not line 3
    parser = IncrementalParser()
    parser.feed("a\r")
    parser.feed("\n\x01b")
    assert [(error.code, error.line, error.col) for error in parser.close().errors] == [
        ("control-character-in-input-stream", 2, 0),
    ]


@pytest.mark.parametrize(
    ("chunks", "line", "col"),
    [
        pytest.param(["a\r", "", "\n\x01b"], 2, 0, id="empty-chunk-between-cr-and-lf"),
        pytest.param(["a\r", "日\x01"], 2, 1, id="wide-chunk-after-a-cr"),
        pytest.param(["a\r", "\x01b"], 2, 0, id="chunk-after-a-lone-cr"),
    ],
)
def test_a_pending_cr_survives_the_chunk_that_follows(chunks: list[str], line: int, col: int) -> None:
    # an empty chunk decides nothing, so the U+000D still awaits a U+000A; a chunk of wider code points resumes the
    # same way the byte-sized one does
    parser = IncrementalParser()
    for chunk in chunks:
        parser.feed(chunk)
    assert [(error.code, error.line, error.col) for error in parser.close().errors] == [
        ("control-character-in-input-stream", line, col),
    ]


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param(f"\t\x08{'A' * 6}", id="tab-then-control"),
        pytest.param(f"\x00\x01{'A' * 6}", id="null-then-control"),
        pytest.param(f"\x0c\x1f{'A' * 6}", id="form-feed-then-control"),
    ],
)
def test_a_control_beside_an_ordinary_low_byte_is_still_reported(markup: str) -> None:
    # the eight-byte skip masks the tab, form feed and NUL out of the "below space" test, and the mask it built from
    # them used to erase the neighboring control character's bit along with them
    codes = [error.code for error in parse(markup).errors]
    assert "control-character-in-input-stream" in codes


def test_a_streamed_preprocessing_error_precedes_a_tokenizer_error_at_one_position() -> None:
    # th_error_sink_merge orders a preprocessing error before a tokenizer error at the same position, because the spec
    # raises it as the character is read rather than as a state consumes it
    assert _tree_parse_errors_streamed("<a\x01") == [("control-character-in-input-stream", 1, 2), ("eof-in-tag", 1, 3)]


def test_a_streamed_byte_document_reports_the_errors_parse_reports() -> None:
    # the chunk the decoder hands the tokenizer is what gets swept, so a sequence split across a feed still lands its
    # error at the position the whole-buffer parse gives it
    raw = "<p>\x01日</p>".encode("cp932")
    parser = IncrementalParser(encoding="shift_jis")
    for start in range(0, len(raw), 2):
        parser.feed(raw[start : start + 2])
    streamed = [(error.code, error.line, error.col) for error in parser.close().errors]
    assert streamed == [(error.code, error.line, error.col) for error in parse(raw, encoding="shift_jis").errors]
    assert streamed == [("control-character-in-input-stream", 1, 3)]


def test_xml_reports_its_own_error_set() -> None:
    # the XML parser names a control character its own way, and never runs the HTML
    # preprocessing step; a well-formed document leaves the list empty
    assert parse_xml("<r>ab</r>").errors == []
    with pytest.raises(HTMLParseError) as raised:
        parse_xml("<r>a\x01b</r>")
    assert raised.value.error.code == "xml-invalid-char"


def test_well_formed_document_has_no_errors() -> None:
    assert parse("<!DOCTYPE html><html><body><p>hi</p></body></html>").errors == []


def test_errors_is_a_fresh_list_each_call() -> None:
    document = parse("<div")
    first = document.errors
    second = document.errors
    assert first == second
    assert first is not second  # a new list is materialized per access


def test_error_position_tracks_newlines() -> None:
    error = parse("\n\n<div").errors[0]  # the open tag starts on the third line
    assert (error.code, error.line) == ("eof-in-tag", 3)


def test_multiple_errors_in_document_order() -> None:
    codes = [error.code for error in parse("<a b b><c d d>").errors]
    assert codes == ["duplicate-attribute", "duplicate-attribute"]


def test_bytes_input_collects_errors() -> None:
    assert parse(b"<div").errors[0].code == "eof-in-tag"


def test_collects_more_errors_than_the_initial_capacity() -> None:
    # one unique attribute then eleven duplicates, growing the sink past its
    # initial capacity so every duplicate is still recorded
    document = parse(f"<a{' b' * 12}>")
    assert len(document.errors) == 11
    assert {error.code for error in document.errors} == {"duplicate-attribute"}


def test_equality_and_hash() -> None:
    one = parse("<div").errors[0]
    same = parse("<div").errors[0]
    other = parse("<!--x").errors[0]
    assert one == same
    assert hash(one) == hash(same)
    assert one != other
    assert one != "not a parse error"  # a foreign type compares unequal, never raising


def test_equality_compares_code_and_position() -> None:
    eof_tag = parse("<div").errors[0]  # eof-in-tag at (1, 4)
    abrupt = parse("<!-->").errors[0]  # abrupt-closing-of-empty-comment, also at (1, 4)
    next_line = parse("\n<div").errors[0]  # eof-in-tag at (2, 4): same code and column, later line
    assert eof_tag != abrupt  # same position, different code
    assert eof_tag != next_line  # same code and column, different line
    assert eof_tag == parse("<div").errors[0]  # every field matches


def test_ordering_is_unsupported() -> None:
    one = parse("<div").errors[0]
    other = parse("<!--x").errors[0]
    with pytest.raises(TypeError):
        _ = one < other  # ty: ignore[unsupported-operator]  # only equality is defined, never an ordering


def test_cannot_instantiate_parse_error() -> None:
    with pytest.raises(TypeError):
        ParseError()  # type: ignore[call-arg]  # instantiates ParseError without its arguments on purpose; the test expects the TypeError


def test_strict_raises_on_first_error() -> None:
    with pytest.raises(HTMLParseError) as raised:
        parse("<div", strict=True)
    error = raised.value.error
    assert isinstance(error, ParseError)
    assert error.code == "eof-in-tag"
    assert str(raised.value) == f"eof-in-tag at line {error.line}, column {error.col}"


def test_strict_reports_only_the_first_error() -> None:
    with pytest.raises(HTMLParseError) as raised:
        parse("<a b b><c d d>", strict=True)
    assert (raised.value.error.code, raised.value.error.col) == (
        "duplicate-attribute",
        6,
    )  # the first duplicate, not the second


def test_strict_on_bytes_input() -> None:
    with pytest.raises(HTMLParseError) as raised:
        parse(b"<!DOCTYPE", strict=True)
    assert raised.value.error.code == "eof-in-doctype"


def test_strict_on_well_formed_input_returns_document() -> None:
    document = parse("<!DOCTYPE html><p>ok</p>", strict=True)
    assert isinstance(document, Document)
    assert document.errors == []


def test_standalone_tokenizer_ignores_errors() -> None:
    # tokenize() runs the state machine with no error sink, so a malformed run
    # still tokenizes (the duplicate attribute is dropped) without collecting.
    tokens = list(tokenize("<a b b>"))
    start = next(token for token in tokens if token.tag == "a")
    assert start.attrs == [("b", "")]  # the second b is dropped, first wins


def test_html_parse_error_is_an_exception() -> None:
    assert issubclass(HTMLParseError, Exception)


def test_parse_error_outlives_its_document() -> None:
    # a ParseError holds no reference into the tree (its code is a static string),
    # so it keeps working after the Document and its arena are collected
    error = parse("<div").errors[0]
    gc.collect()
    assert (error.code, error.line, error.col) == ("eof-in-tag", 1, 4)
    assert repr(error) == "ParseError(code='eof-in-tag', line=1, col=4)"


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("a", id="ascii"),
        pytest.param("é", id="latin1"),
        pytest.param("名", id="ucs2"),
        pytest.param("😀", id="ucs4"),
    ],
)
@pytest.mark.parametrize("locations", [pytest.param(False, id="no-locations"), pytest.param(True, id="locations")])
def test_parser_text_coalescing_keeps_one_node_across_feeds(text: str, *, locations: bool) -> None:
    parser: Final[IncrementalParser] = IncrementalParser(source_locations=locations)
    parser.feed("<p>")
    for _ in range(129):
        parser.feed(text)
    parser.feed("</p>")
    paragraph: Final[Element | None] = parser.close().find("p")
    assert paragraph is not None
    assert [node.text for node in paragraph.children] == [text * 129]


def test_parser_text_coalescing_switches_between_nodes() -> None:
    source: Final[str] = f"<p>{'x</missing>' * 40}<i>{'y</missing>' * 40}</i>{'z</missing>' * 40}</p>"
    paragraph: Final[Element | None] = parse(source).find("p")
    assert paragraph is not None
    assert [node.text for node in paragraph.children] == ["x" * 40, "y" * 40, "z" * 40]


def test_parser_text_coalescing_keeps_fostered_text_before_table() -> None:
    root: Final[Element | None] = parse(f"<div><table>{'x<tr><td>cell</td></tr>' * 40}</table></div>").find("div")
    assert root is not None
    assert [node.text for node in root.children] == ["x" * 40, "cell" * 40]


def test_parser_text_coalescing_alternates_between_two_nodes() -> None:
    # an ignored end tag ends each run: "ok" is foster-parented before the table while the space stays inside it
    root: Final[Element | None] = parse(f"<div><table>{'ok</th> </th>' * 40}</table></div>").find("div")
    assert root is not None
    assert [node.text for node in root.children] == ["ok" * 40, " " * 40]


def test_parser_text_coalescing_between_two_nodes_peak_memory_is_bounded(peak_bytes: PeakBytes) -> None:
    # a text node that loses its spare capacity to the other node copies its whole text on every append
    script: Final[str] = (
        "import sys, tracemalloc\nfrom turbohtml import parse\n"
        "source = '<table>' + sys.argv[1] * int(sys.argv[2])\n"
        "tracemalloc.start()\nparse(source)\nprint(tracemalloc.get_traced_memory()[1])\n"
    )
    shape: Final[str] = "ok</th> </th>"
    count: Final[int] = 4000
    assert peak_bytes(script, (shape, str(count))) < 64 * len(shape) * count


def test_parser_text_coalescing_between_two_nodes_stays_linear(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(parse, f"<table>{'ok</th> </th>' * n}"), (500, 2000))


def test_independent_parsers_in_parallel_each_build_correctly() -> None:
    document: Final[str] = f"<html><body>{''.join(f'<div><p>x{index}</p></div>' for index in range(200))}</body></html>"
    expected: Final[str] = parse(document).html
    results: Final[list[str]] = []
    lock: Final[lock] = threading.Lock()
    start: Final[threading.Barrier] = threading.Barrier(4)

    def worker() -> None:
        start.wait()
        parser: Final[IncrementalParser] = IncrementalParser()
        for position in range(0, len(document), 4):
            parser.feed(document[position : position + 4])
        with lock:
            results.append(parser.close().html)

    threads: Final[list[threading.Thread]] = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [expected, expected, expected, expected]


def test_concurrent_feeds_on_one_parser_are_memory_safe() -> None:
    parser: Final[IncrementalParser] = IncrementalParser()
    start: Final[threading.Barrier] = threading.Barrier(2)

    def feeder(tag: str) -> None:
        start.wait()
        for index in range(200):
            parser.feed(f"<{tag}>{index}</{tag}>")

    threads: Final[list[threading.Thread]] = [threading.Thread(target=feeder, args=(tag,)) for tag in ("p", "span")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert isinstance(parser.close().html, str)  # interleaving is undefined, but never a crash


_QUIRKS: Final[str] = '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN"><p class=Foo>x<table></table></p>'


def test_pickled_document_keeps_the_doctype_identifiers() -> None:
    doctype = _roundtrip(parse(_QUIRKS)).children[0]
    assert isinstance(doctype, Doctype)
    assert (doctype.public_id, doctype.system_id) == ("-//W3C//DTD HTML 4.01 Transitional//EN", None)


def test_pickled_document_keeps_the_quirks_tree_shape() -> None:
    document = parse(_QUIRKS)
    assert _roundtrip(document).equals(document)


@pytest.mark.parametrize(
    "duplicate",
    [
        pytest.param(_roundtrip, id="pickle"),
        pytest.param(copy.copy, id="copy"),
        pytest.param(copy.deepcopy, id="deepcopy"),
    ],
)
def test_duplicated_document_keeps_quirks_mode_selector_matching(duplicate: Callable[[Node], Node]) -> None:
    clone = duplicate(parse(_QUIRKS))
    assert isinstance(clone, Document)
    assert [node.html for node in clone.select(".foo")] == ['<p class="Foo">x<table></table></p>']


@pytest.mark.parametrize(
    "duplicate",
    [
        pytest.param(_roundtrip, id="pickle"),
        pytest.param(copy.copy, id="copy"),
        pytest.param(copy.deepcopy, id="deepcopy"),
    ],
)
def test_duplicated_document_answers_whole_document_readers(duplicate: Callable[[Node], Node]) -> None:
    # structured_data snapshots the document from the node the tree records as its document, which a copy left unset
    document = parse(
        '<p itemscope itemref="cost"><b itemprop="label">Gadget</b></p><i id="cost" itemprop="total">9</i>'
    )
    clone = duplicate(document)
    assert isinstance(clone, Document)
    assert clone.microdata() == document.microdata()
    assert clone.microdata()[0].properties == {"label": ["Gadget"], "total": ["9"]}
    assert clone.structured_data() == document.structured_data()


def test_pickled_document_keeps_adjacent_text_nodes() -> None:
    document = parse("<p>a</p>")
    _element(document.select_one("p")).append(Text("b"))
    clone = _roundtrip(document)
    assert isinstance(clone, Document)
    paragraph = _element(clone.select_one("p"))
    assert [child.html for child in paragraph.children] == ["a", "b"]


def _element(node: Node | None) -> Element:
    assert isinstance(node, Element)
    return node


def test_pickled_document_keeps_a_structure_the_parser_would_repair() -> None:
    document = parse("<p id=a></p>")
    _element(document.select_one("#a")).append(Element("div"))
    assert _roundtrip(document).html == document.html


def test_pickled_document_has_no_source_positions() -> None:
    clone = _roundtrip(parse("<p>x</p>"))
    assert isinstance(clone, Document)
    assert _element(clone.select_one("p")).position is None


def test_element_containing_a_template_pickles() -> None:
    div = _element(parse("<div><template><td>c</td></template></div>").select_one("div"))
    assert _roundtrip(div).html == "<div><template><td>c</td></template></div>"


def test_pickled_foreign_element_keeps_its_case() -> None:
    svg = _element(parse('<svg viewBox="0 0 1 1"><foreignObject><p>x</p></foreignObject></svg>').select_one("svg"))
    assert _roundtrip(svg).equals(svg)


def test_pickled_fragment_round_trips() -> None:
    div = _element(parse("<div><b>1</b>2<i>3</i></div>").select_one("div"))
    boundary = Range(div, 0)
    boundary.set_end(div, 3)
    fragment = boundary.clone_contents()
    assert _roundtrip(fragment).html == fragment.html


@pytest.mark.parametrize("mode", ["open", "closed"])
def test_pickled_shadow_root_is_a_shadow_root(mode: str) -> None:
    root = Element("div", {"id": "h"}, [Text("light")]).attach_shadow(mode)
    root.append(Element("b"))
    clone = _roundtrip(root)
    assert isinstance(clone, ShadowRoot)
    assert (clone.mode, clone.html, clone.host.html) == (mode, "<b></b>", '<div id="h">light</div>')


@pytest.mark.parametrize("duplicate", [pytest.param(copy.copy, id="copy"), pytest.param(copy.deepcopy, id="deepcopy")])
@pytest.mark.parametrize("mode", ["open", "closed"])
def test_copied_shadow_root_is_a_plain_fragment(duplicate: Callable[[Node], Node], mode: str) -> None:
    # the copy lives in a tree of its own where no host links it, so it is a fragment holding the same children
    root = Element("div", {}, [Text("light")]).attach_shadow(mode)
    root.append(Element("slot"))
    root.append(Element("i"))
    clone = duplicate(root)
    assert type(clone) is DocumentFragment
    clone.append(clone.children[0])
    assert (clone.html, _roundtrip(clone).html) == ("<i></i><slot></slot>", "<i></i><slot></slot>")
    assert [child.html for child in clone.flattened_children] == ["<i></i>", "<slot></slot>"]
    assert (type(root), root.html, root.host.html) == (ShadowRoot, "<slot></slot><i></i>", "<div>light</div>")


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<r><a/><b><c/><d/></b><e/></r>", id="largest-in-the-middle"),
        pytest.param("<r><b><c/><d/></b><a/></r>", id="largest-first"),
        pytest.param("<r><a/><b><c/><d/></b></r>", id="largest-last"),
        pytest.param("<r><a><c/></a><b><c/></b></r>", id="equal-sizes"),
        pytest.param('<R K="v">t<A><B/>u</A><?p d?><A><B><C/><![CDATA[w]]></B></A><!--n--></R>', id="mixed-nodes"),
    ],
)
def test_pickled_siblings_keep_their_order_around_the_largest(markup: str) -> None:
    root = _element(parse_xml(markup).root)
    clone = _roundtrip(root)
    assert clone.parent is None
    assert clone.equals(root)
    assert clone.html == root.html


_NESTED_TEMPLATES: Final[str] = '<template><section><p id="a">x</p></section>t<template><b>y</b></template></template>'


def test_pickled_template_keeps_its_contents_off_the_tree_root() -> None:
    template = _element(parse(_NESTED_TEMPLATES).select_one("template"))
    clone = _element(_roundtrip(template))
    contents = clone.children[0]
    assert isinstance(contents, DocumentFragment)
    assert (clone.parent, contents.parent, clone.html) == (None, clone, template.html)
    paragraph = _element(_element(contents.children[0]).children[0])
    assert (paragraph.css_path(), paragraph.xpath("/*")) == ("section > p", [])


def test_pickled_fragment_is_the_root_of_its_tree() -> None:
    contents = _element(parse(_NESTED_TEMPLATES).select_one("template")).children[0]
    clone = _roundtrip(contents)
    assert isinstance(clone, DocumentFragment)
    assert (clone.parent, clone.html) == (None, contents.html)
    section = _element(clone.children[0])
    assert (_element(section.children[0]).css_path(), section.xpath("/*")) == ("#a", [section, clone.children[2]])


def test_pickled_xml_document_round_trips() -> None:
    document = parse_xml('<R a="1"><Q/>t</R>')
    assert _roundtrip(document).equals(document)


def test_pickled_xml_document_keeps_an_html_element_declaring_nothing() -> None:
    # an element an HTML parse made keeps its xmlns:p attribute an attribute that binds nothing across the round trip
    document = parse_xml('<r xmlns:q="urn:q"/>')
    moved = parse('<p xmlns:p="urn:p"><p:x>t</p:x></p>').select_one("p")
    assert document.root is not None
    assert moved is not None
    document.root.append(moved)
    clone = _roundtrip(document)
    assert clone.equals(document)
    assert clone.serialize(Html(xml=True)) == document.serialize(Html(xml=True)) == '<r xmlns:q="urn:q"><p>t</p></r>'


_SHARES_WRAPPERS: Final[bool] = not sysconfig.get_config_var("Py_GIL_DISABLED")


@pytest.mark.parametrize("order", [pytest.param((0, 1), id="document-first"), pytest.param((1, 0), id="node-first")])
def test_pickling_a_document_with_a_node_inside_keeps_the_node_inside(order: tuple[int, int]) -> None:
    document = parse("<p>x</p>")
    pair = (document, _element(document.select_one("p")))
    clone = dict(zip(order, _roundtrip([pair[index] for index in order]), strict=True))
    assert isinstance(clone[0], Document)
    # a free-threaded build gives each lookup its own wrapper, so the pickle has no shared one to link
    assert (clone[1] is clone[0].select_one("p")) is _SHARES_WRAPPERS


def test_pickled_wide_subtree_keeps_its_children_in_order() -> None:
    element = Element("ol", children=[Element("li", children=[Text(str(index))]) for index in range(40)])
    clone = _roundtrip(element)
    assert clone.equals(element)
    assert clone.html == element.html


def test_pickled_tree_at_the_depth_cap_round_trips_on_a_small_thread_stack() -> None:
    document = parse(f"{'<div>' * 510}t")
    clones: list[Node] = []
    # a pickle that nests per tree level overflowed a 512 KiB stack at about 300 levels on Python 3.11 to 3.13
    previous = threading.stack_size(512 * 1024)
    try:
        worker = threading.Thread(target=lambda: clones.append(_roundtrip(document)))
        worker.start()
    finally:
        threading.stack_size(previous)
    worker.join()
    assert len(clones) == 1
    assert clones[0].equals(document)


@pytest.mark.parametrize(
    ("select", "expected"),
    [
        pytest.param("count(/*)", "1", id="element-count"),
        pytest.param("name(/*)", "b", id="element-name"),
        pytest.param("count(/node())", "2", id="child-count"),
        pytest.param("/b", "hello", id="root-path"),
    ],
)
def test_pickled_fragment_transform_document_context(select: str, expected: str) -> None:
    source: Final[DocumentFragment] = DocumentFragment()
    source.append(Element("b", children=[Text("hello")]))
    source.append(Text("world"))
    convert: Final[Transform] = Transform(
        parse_xml(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            '<xsl:output method="text"/>'
            f'<xsl:template match="/"><xsl:value-of select="{select}"/></xsl:template></xsl:stylesheet>'
        )
    )
    assert convert(_roundtrip(source)) == expected


@pytest.mark.parametrize("offset", range(40), ids=lambda value: f"at-{value}")
def test_control_after_a_printable_run_reports_its_column(offset: int) -> None:
    # printable ASCII is skipped sixteen bytes at a time; the control must stop the skip and report its own column
    markup = f"{'a' * offset}\x0b{'b' * 23}"
    assert [(error.code, error.line, error.col) for error in parse(markup).errors] == [
        ("control-character-in-input-stream", 1, offset)
    ]


@pytest.mark.parametrize("chunk", [pytest.param(size, id=f"chunk-{size}") for size in (5, 16, 17)])
@pytest.mark.parametrize("offset", range(0, 40, 3), ids=lambda value: f"at-{value}")
def test_control_in_a_fed_printable_run_reports_the_same_error(offset: int, chunk: int) -> None:
    markup = f"{'a' * offset}\x0b{'b' * 23}"
    with IncrementalParser() as parser:
        for start in range(0, len(markup), chunk):
            parser.feed(markup[start : start + chunk])
        streamed = parser.close()
    assert [(error.code, error.line, error.col) for error in streamed.errors] == [
        (error.code, error.line, error.col) for error in parse(markup).errors
    ]


@pytest.mark.parametrize("filler", [pytest.param("a", id="bmp"), pytest.param("😀", id="astral")])
@pytest.mark.parametrize("position", range(19), ids=lambda value: f"nul-at-{value}")
def test_nul_at_every_position_of_a_later_text_run_is_dropped(filler: str, position: int) -> None:
    # the attribute NUL makes the document flag NULs, so each text run is scanned for them; the run is longer than a
    # vector step and the NUL lands in every lane and in the scalar tail
    run = f"{filler * position}\x00{filler * (18 - position)}"
    paragraph = parse(f"<p data-x='\x00'></p><p>{run}</p>").find_all("p")[1]
    assert paragraph.text == filler * 18
