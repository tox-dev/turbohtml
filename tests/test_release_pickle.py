from __future__ import annotations

import pickle  # ruff:ignore[suspicious-pickle-import]  # fixed payloads name released turbohtml objects
from typing import TYPE_CHECKING

import pytest

from turbohtml import Html, SelectorSyntaxError, SourceLocation, SourceSpan, XPathString, parse_xml
from turbohtml.extract import Extraction, Paragraph, boilerplate, feed, microdata, opengraph
from turbohtml.query import Query

if TYPE_CHECKING:
    from types import FunctionType


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param(b"cturbohtml._internal._locations\nSourceLocation\n.", SourceLocation, id="source-location"),
        pytest.param(b"cturbohtml._internal._locations\nSourceSpan\n.", SourceSpan, id="source-span"),
        pytest.param(
            b"cturbohtml._internal._selectors\nSelectorSyntaxError\n.",
            SelectorSyntaxError,
            id="selector-error",
        ),
        pytest.param(b"cturbohtml.query._xpath\nXPathString\n.", XPathString, id="xpath-string"),
        pytest.param(b"cturbohtml.query\nQuery\n.", Query, id="query"),
        pytest.param(b"cturbohtml.extract\nExtraction\n.", Extraction, id="extraction"),
        pytest.param(b"cturbohtml.extract\nParagraph\n.", Paragraph, id="paragraph"),
        pytest.param(b"cturbohtml.extract\nboilerplate\n.", boilerplate, id="boilerplate"),
        pytest.param(b"cturbohtml.extract\nfeed\n.", feed, id="feed"),
        pytest.param(b"cturbohtml.extract\nmicrodata\n.", microdata, id="microdata"),
        pytest.param(b"cturbohtml.extract\nopengraph\n.", opengraph, id="opengraph"),
    ],
)
def test_released_pickle_paths(payload: bytes, expected: type | FunctionType) -> None:
    assert pickle.loads(payload) is expected  # ruff:ignore[suspicious-pickle-usage]  # fixed released-path payloads


def test_released_nested_node_pickle_loads() -> None:
    # 1.16.0 pickled each child as its own nested _reconstruct call
    payload = (
        b"\x80\x04\x95\x81\x00\x00\x00\x00\x00\x00\x00\x8c\x0fturbohtml._html\x94\x8c\x0c_reconstruct\x94\x93\x94(K"
        b"\x01\x8c\x01p\x94}\x94\x8c\x05class\x94]\x94\x8c\x01a\x94as\x86\x94]\x94(h\x02(K\x02\x8c\x01x\x94]\x94K"
        b"\x00t\x94R\x94h\x02(K\x01\x8c\x01b\x94}\x94\x86\x94]\x94h\x02(K\x02\x8c\x01y\x94]\x94K\x00t\x94R\x94aK"
        b"\x00t\x94R\x94eK\x00t\x94R\x94."
    )
    node = pickle.loads(payload)  # ruff:ignore[suspicious-pickle-usage]  # fixed released payload
    assert node.html == '<p class="a">x<b>y</b></p>'


def test_released_flat_node_pickle_without_scripting_flag_loads() -> None:
    # 1.17 pickled a flat record list and the xml flag, without the scripting flag
    payload = (
        b"\x80\x04\x95m\x00\x00\x00\x00\x00\x00\x00\x8c\x0fturbohtml._html\x94\x8c\x11_reconstruct_tree\x94\x93\x94]"
        b"\x94(K\x01\x8c\x03div\x94}\x94\x86\x94K\x01\x87\x94K\x01\x8c\x08noscript\x94}\x94\x86\x94K\x01\x87\x94K\x02"
        b"\x8c\x0chttp://x.com\x94K\x00\x87\x94eK\x00\x86\x94R\x94."
    )
    node = pickle.loads(payload)  # ruff:ignore[suspicious-pickle-usage]  # fixed released payload
    assert node.html == "<div><noscript>http://x.com</noscript></div>"


def test_released_html_tree_pickle_keeps_prefixes_resolving_in_an_xml_tree() -> None:
    # 1.19.0 and 1.20.0 wrote a parsed <p:a q:k="v"> and Element("p:b", {"q:k": "w"}) alike, with no declaration to
    # record an origin for; moved into an XML tree, both resolved their prefixes there, as a built element still does
    payload = (
        b"\x80\x04\x95\xba\x00\x00\x00\x00\x00\x00\x00\x8c\x0fturbohtml._html\x94\x8c\x11_reconstruct_tree\x94\x93"
        b"\x94]\x94(K\x00K\x01K\x01\x87\x94K\x01\x8c\x04html\x94}\x94\x86\x94K\x02\x87\x94K\x01\x8c\x04head\x94}\x94"
        b"\x86\x94K\x00\x87\x94h\x02]\x94(K\x01\x8c\x04body\x94}\x94\x86\x94K\x02\x87\x94K\x01\x8c\x03p:a\x94}\x94"
        b"\x8c\x03q:k\x94\x8c\x01v\x94s\x86\x94K\x01\x87\x94K\x02\x8c\x01t\x94K\x00\x87\x94K\x01\x8c\x03p:b\x94}\x94"
        b"\x8c\x03q:k\x94\x8c\x01w\x94s\x86\x94K\x00\x87\x94eK\x00\x86\x94R\x94eK\x00\x86\x94R\x94."
    )
    page = pickle.loads(payload)  # ruff:ignore[suspicious-pickle-usage]  # fixed released payload
    body = page.select_one("body")
    holder = parse_xml('<r xmlns:p="urn:p" xmlns:q="urn:q"/>').root
    assert body is not None
    assert holder is not None
    for node in list(body.children):
        holder.append(node)
    assert (
        holder.serialize(Html(xml=True)) == '<r xmlns:p="urn:p" xmlns:q="urn:q"><p:a q:k="v">t</p:a><p:b q:k="w"/></r>'
    )
