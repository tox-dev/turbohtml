from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import (
    CData,
    Comment,
    Document,
    DocumentFragment,
    Element,
    Html,
    Indent,
    Minify,
    Node,
    ShadowRoot,
    Text,
    parse,
    parse_fragment,
    parse_xml,
)
from turbohtml.clean import CSSMinify, JSMinify, linkify, minify

if TYPE_CHECKING:
    from collections.abc import Callable

    from work_steps import WorkSteps

_RAW_TEXT_TAGS: Final[tuple[str, ...]] = ("script", "style", "xmp", "iframe", "noembed", "noframes", "plaintext")


@pytest.mark.parametrize("tag", _RAW_TEXT_TAGS)
@pytest.mark.parametrize("layout", [pytest.param(None, id="compact"), pytest.param(Indent(2), id="indent")])
def test_rawtext_children_serialize_as_markup(tag: str, layout: Indent | None) -> None:
    assert _mixed(tag).serialize(Html(layout=layout)) == f"<{tag}>a<<b>i&lt;</b><!--c--></{tag}>"


def _mixed(tag: str) -> Element:
    return Element(tag, children=[Text("a<"), Element("b", children=[Text("i<")]), Comment("c")])


@pytest.mark.parametrize(
    ("tag", "end_tag"),
    [pytest.param(tag, "" if tag == "plaintext" else f"</{tag}>", id=tag) for tag in _RAW_TEXT_TAGS],
)
def test_rawtext_children_minify_markup(tag: str, end_tag: str) -> None:
    assert _mixed(tag).serialize(Html(layout=Minify())) == f"<{tag}>a<<b>i&lt;</b>{end_tag}"


@pytest.mark.parametrize("tag", _RAW_TEXT_TAGS)
def test_rawtext_children_inner_minify(tag: str) -> None:
    assert _mixed(tag).serialize(Html(layout=Minify()), inner=True) == "a<<b>i&lt;</b>"


@pytest.mark.parametrize(
    ("layout", "expected"),
    [
        pytest.param(Minify(), "<script>a<<b>i&lt;</b></script>", id="strip"),
        pytest.param(Minify(strip_comments=False), "<script>a<<b>i&lt;<!--n--></b><!--c--></script>", id="keep"),
    ],
)
def test_rawtext_children_minify_comments(layout: Minify, expected: str) -> None:
    script: Final[Element] = Element(
        "script", children=[Text("a<"), Element("b", children=[Text("i<"), Comment("n")]), Comment("c")]
    )
    assert script.serialize(Html(layout=layout)) == expected


@pytest.mark.parametrize(
    ("last", "layout", "expected"),
    [
        pytest.param(Comment("c"), Minify(), "", id="stripped-comment"),
        pytest.param(
            Element("xmp", children=[Element("b"), Text("a")]),
            Minify(),
            "<xmp><b></b>a</xmp>",
            id="minify-raw-text-markup",
        ),
        pytest.param(
            Element("xmp", children=[Element("b"), Text("a")]),
            None,
            "<xmp><b></b>a</xmp>",
            id="compact-raw-text-markup",
        ),
    ],
)
def test_rawtext_children_template_content_has_no_end_tag(last: Node, layout: Minify | None, expected: str) -> None:
    document = parse("<div></div><template></template>")
    template = document.select("template")[0]
    content = template.children[0]
    assert isinstance(content, DocumentFragment)
    content.append(last)
    division = document.select("div")[0]
    division.append(Element("style", children=[Element("i"), template, Text("y")]))
    written = division.serialize(Html(layout=layout))
    assert written == f"<div><style><i></i><template>{expected}</template>y</style></div>"


@pytest.mark.parametrize(
    ("children", "expected"),
    [
        pytest.param([Element("b")], "<b></b>", id="formatting-last"),
        pytest.param(
            [Element("b"), Element("xmp", children=[Element("i")])], "<b></b><xmp><i></i></xmp>", id="formatting-nested"
        ),
    ],
)
def test_rawtext_children_minify_formatting_child_keeps_body_end_omitted(
    children: list[Element], expected: str
) -> None:
    document = parse("<div></div>")
    document.select("div")[0].append(Element("style", children=children))
    assert document.serialize(Html(layout=Minify())) == f"<div><style>{expected}</style></div>"


@pytest.mark.parametrize(
    ("page", "holder"),
    [
        pytest.param("<div></div>", "textarea", id="textarea"),
        pytest.param("<div></div>", "title", id="title"),
        pytest.param("<svg><g></g></svg>", "plaintext", id="escaped-plaintext"),
    ],
)
def test_rawtext_children_minify_writes_every_tag_read_as_text(page: str, holder: str) -> None:
    document = parse(page)
    element = Element(holder, children=[Element("html", children=[Element("body", children=[Element("rp")])])])
    document.select("div, g")[0].append(element)
    assert element.serialize() in document.serialize(Html(layout=Minify()))


def test_rawtext_children_minify_writes_escaped_raw_text_verbatim() -> None:
    document = parse("<svg><g></g></svg>")
    document.select("g")[0].append(Element("plaintext", children=[Text("<i>x</i>"), Element("b")]))
    written = document.serialize(Html(layout=Minify())).partition("<plaintext>")[2]
    assert written == document.serialize().partition("<plaintext>")[2]


@pytest.mark.parametrize("holder", ["textarea", "title"])
@pytest.mark.parametrize(
    "content",
    [
        pytest.param(
            lambda: Element("b", {"href": "text/html", "style": "color : red", "hidden": ""}, [Text(" a  <  b ")]),
            id="attributes-and-spaces",
        ),
        pytest.param(lambda: Element("b", children=[Element("title", children=[Text(" a  b ")])]), id="nested-holder"),
        pytest.param(lambda: Element("script", children=[Text("var  a = 1;")]), id="script"),
        pytest.param(lambda: Element("style", children=[Text("a { color: red }")]), id="style"),
    ],
)
def test_rawtext_children_minify_writes_markup_read_as_text_verbatim(
    holder: str, content: Callable[[], Element]
) -> None:
    document = parse("<div></div>")
    element = Element(holder, children=[content()])
    document.select("div")[0].append(element)
    layout = Minify(minify_js=JSMinify(), minify_css=CSSMinify())
    assert element.serialize() in document.serialize(Html(layout=layout))


@pytest.mark.parametrize("layout", [pytest.param(None, id="compact"), pytest.param(Indent(2), id="indent")])
def test_rawtext_children_serialize_iter(layout: Indent | None) -> None:
    assert "".join(_mixed("script").serialize_iter(Html(layout=layout))) == "<script>a<<b>i&lt;</b><!--c--></script>"


def test_rawtext_children_indent_inside_head() -> None:
    head: Final[Element] = Element("head", children=[_mixed("style")])
    assert head.serialize(Html(layout=Indent(2))) == "<head>\n  <style>a<<b>i&lt;</b><!--c--></style>\n</head>"


def test_rawtext_children_noscript_with_scripting() -> None:
    noscript: Final[Element | None] = parse("<body><noscript>a<</noscript>", scripting=True).find("noscript")
    assert noscript is not None
    noscript.append(Element("b", children=[Element("noscript", children=[Element("i"), Text("t<")])]))
    assert noscript.html == "<noscript>a<<b><noscript><i></i>t<</b></noscript>"


def test_rawtext_children_nested_rawtext() -> None:
    style: Final[Element] = Element("style", children=[Text("x<"), Comment("d")])
    assert Element("script", children=[Element("b", children=[style])]).html == (
        "<script><b><style>x<<!--d--></style></b></script>"
    )


def test_rawtext_children_deep_nesting_stays_iterative() -> None:
    # under a 256 KiB stack a walk that recursed once per nested raw-text element would overflow at this depth
    depth: Final[int] = 2_000
    script: Final[Element] = Element("script")
    current = script
    for _ in range(depth):
        inner = Element("script")
        current.append(Element("b", children=[inner]))
        current = inner
    current.append(Text("x<"))
    captured: Final[dict[str, str]] = {}

    def run() -> None:
        captured["compact"] = script.html
        captured["minify"] = script.serialize(Html(layout=Minify()))
        captured["lossless"] = script.to_source()

    previous: Final[int] = threading.stack_size(256 * 1024)
    try:
        worker: Final[threading.Thread] = threading.Thread(target=run)
        worker.start()
        worker.join()
    finally:
        threading.stack_size(previous)
    expected: Final[str] = f"{'<script><b>' * depth}<script>x<{'</b>' * depth}</script>"
    assert captured == {"compact": expected, "minify": expected, "lossless": expected}


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        pytest.param(Element("script", children=[CData("q<"), Element("i")]), "<script>q<<i></i></script>", id="child"),
        pytest.param(
            Element("script", children=[Element("i"), CData("q<")]), "<script><i></i>q<</script>", id="after-markup"
        ),
        pytest.param(
            Element("script", children=[Element("b", children=[Element("style", children=[CData("q<")])])]),
            "<script><b><style>q<</style></b></script>",
            id="nested",
        ),
        pytest.param(
            Element("script", children=[Element("b", children=[CData("q<")])]),
            "<script><b><![CDATA[q<]]></b></script>",
            id="inside-markup",
        ),
    ],
)
def test_rawtext_children_cdata(node: Element, expected: str) -> None:
    assert node.html == expected


def test_rawtext_children_cdata_feeds_minifier() -> None:
    script: Final[Element] = Element("script", children=[Text("var a = 1;"), CData("var b = 2;")])
    assert script.serialize(Html(layout=Minify(minify_js=JSMinify()))) == "<script>var a=1,b=2</script>"


@pytest.mark.parametrize(
    ("node", "layout", "expected"),
    [
        pytest.param(
            Element("script", children=[Text("var a = 1;"), Element("b", children=[Text("inner")])]),
            Minify(minify_js=JSMinify()),
            "<script>var a = 1;<b>inner</b></script>",
            id="js",
        ),
        pytest.param(
            Element("style", children=[Text("a{color:red}"), Element("p"), Text("{color:blue}")]),
            Minify(minify_css=CSSMinify()),
            "<style>a{color:red}<p></p>{color:blue}</style>",
            id="css",
        ),
    ],
)
def test_rawtext_children_skip_embedded_minifier(node: Element, layout: Minify, expected: str) -> None:
    assert node.serialize(Html(layout=layout)) == expected


def test_rawtext_children_lossless() -> None:
    script: Final[Element | None] = parse("<script>a&amp;<</script>", source_locations=True).find("script")
    assert script is not None
    script.append(CData("d<"))
    script.append(Element("b", children=[Text("i<")]))
    script.append(CData("e<"))
    script.append(Text("t<"))
    script.append(Comment("c"))
    assert script.to_source() == "<script>a&amp;<d<<b>i&lt;</b>e<t<<!--c--></script>"


def test_rawtext_children_lossless_keeps_moved_source() -> None:
    # to_source copies the span of every subtree a mutation left untouched, a moved one inside a raw-text element too
    doc: Final[Document] = parse("<script>s&amp;<</script><P CLASS='x'>a&amp;b<I>i</I></P>", source_locations=True)
    script: Final[Element | None] = doc.find("script")
    paragraph: Final[Element | None] = doc.find("p")
    assert script is not None
    assert paragraph is not None
    script.append(paragraph)
    assert script.to_source() == "<script>s&amp;<<P CLASS='x'>a&amp;b<I>i</I></P></script>"


def test_rawtext_children_lossless_shadow_root_text_escaped() -> None:
    # a clonable shadow root carries a flag bit that a raw-text check on a non-element would misread
    doc: Final[Document] = parse(
        '<div><template shadowrootmode="open" shadowrootclonable>x</template></div>', source_locations=True
    )
    host = doc.find("div")
    assert host is not None
    shadow: Final[ShadowRoot | None] = host.shadow_root
    assert shadow is not None
    text = shadow.children[0]
    assert isinstance(text, Text)
    text.data = "y<"
    assert shadow.to_source() == "y&lt;"


def test_rawtext_children_reparse_as_text() -> None:
    # the spec lists this as output that does not round-trip: raw-text content reparses as one text node
    script: Final[Element | None] = parse_fragment(_mixed("script").html).find("script")
    assert script is not None
    assert [(type(child), child.text) for child in script.children] == [(Text, "a<<b>i&lt;</b><!--c-->")]


@pytest.mark.parametrize(
    "page",
    [
        pytest.param("<!DOCTYPE html><math><mtext><table><mglyph><style><p><img src=x></style>", id="mglyph"),
        pytest.param("<!DOCTYPE html><math><mi><table><malignmark><style><img src=x></style>", id="malignmark"),
        pytest.param(
            "<!DOCTYPE html><form><div></form><svg><form><foreignObject><form></form><style><img src=x></style>",
            id="nested-form",
        ),
    ],
)
def test_rawtext_reparsed_in_foreign_content_stays_text(page: str) -> None:
    document = parse(page, source_locations=True)
    assert "&lt;img" in document.serialize()
    assert not parse(document.serialize(Html(layout=Minify()))).select("img")
    assert not parse(document.to_source()).select("img")
    assert not parse(linkify(page)).select("img")
    assert minify(page) == page


@pytest.mark.parametrize(
    "page",
    [
        pytest.param("<mglyph><style>a<b</style></mglyph>", id="html"),
        pytest.param(
            '<math><annotation-xml encoding="text/html"><mglyph><style>a<b</style></mglyph></annotation-xml></math>',
            id="annotation",
        ),
        pytest.param("<math><mglyph><mtext><style>a<b</style></mtext></mglyph></math>", id="math"),
        pytest.param(
            "<svg><form><form><foreignObject><style>a<b</style></foreignObject></form></form></svg>", id="svg"
        ),
    ],
)
def test_unrelated_plaintext_keeps_raw_text_literal(page: str) -> None:
    assert "<style>a<b</style>" in parse(f"{page}<plaintext>x").serialize()


def test_detached_mglyph_keeps_raw_text_literal() -> None:
    glyph = parse("<math><mtext><table><mglyph><style>a<b</style>").select("mglyph")[0]
    glyph.extract()
    assert glyph.serialize() == "<mglyph><style>a<b</style></mglyph>"


def test_deeply_moved_style_keeps_raw_text_literal() -> None:
    document = parse(f"<math><mtext><table><mglyph><style>a<b</style></table></mtext></math>{'<div>' * 512}")
    document.select("div")[-1].append(document.select("style")[0])
    assert "<style>a<b</style>" in document.serialize()


def test_sibling_styles_share_the_ancestor_walk(work_steps: WorkSteps) -> None:
    def build(size: int) -> Callable[[], str]:
        return parse(f"{'<div>' * size}{'<style>a<b</style>' * size}<plaintext>text").serialize

    assert build(3)().count("<style>a<b</style>") == 3
    work_steps.assert_linear(build, (60, 240))


@pytest.mark.parametrize(
    "tag", ["title", "style", "textarea", "script", "noscript", "noembed", "iframe", "xmp", "noframes"]
)
@pytest.mark.parametrize("child", [pytest.param("<!--{}-->", id="comment"), pytest.param("<?pi {}?>", id="pi")])
@pytest.mark.parametrize("wrapper", [pytest.param("{}", id="direct"), pytest.param("<span>{}</span>", id="nested")])
def test_xml_comment_cannot_close_html_text_parent(tag: str, child: str, wrapper: str) -> None:
    content = child.format(f"</{tag}><b>comment</b>")
    document = parse_xml(f"<html><head><{tag}>Chapter{wrapper.format(content)}</{tag}></head><body/></html>")
    assert not parse(document.serialize(), scripting=True).select("b")
    assert not parse(document.to_source(), scripting=True).select("b")
    assert not parse(document.serialize(Html(layout=Minify(strip_comments=False))), scripting=True).select("b")


@pytest.mark.parametrize("tag", [pytest.param("custom-tag", id="long"), pytest.param("Ŵitle", id="non-ascii")])
def test_xml_comment_in_ordinary_element_keeps_end_tag_text(tag: str) -> None:
    page = f"<{tag}><!--</{tag}>--></{tag}>"
    assert parse_xml(page).serialize() == page


def test_standalone_comment_serializes_without_a_text_parent() -> None:
    assert Comment("</title>").serialize() == "<!--</title>-->"


def test_svg_title_preserves_comments() -> None:
    page = "<svg><title><!--</title>--></title></svg>"
    assert parse_fragment(page).inner_html == page


def test_xml_comments_escape_only_inside_text_parent() -> None:
    inner = "<!--</title><b>in</b>-->"
    page = f"<r><a><!--</title>--><title>C<span>{inner}{inner}</span></title><!--</title>--></a></r>"
    output = parse_xml(page).serialize()
    assert output.count("<!--</title>-->") == 2
    assert not parse(output).select("b")


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(Document.serialize, id="serialize"),
        pytest.param(Document.to_source, id="to_source"),
        pytest.param(lambda document: document.serialize(Html(layout=Minify(strip_comments=False))), id="minify"),
        pytest.param(lambda document: "".join(document.serialize_iter()), id="serialize_iter"),
    ],
)
def test_xml_comments_in_deep_tree_steps_grow_linearly(write: Callable[[Document], str], work_steps: WorkSteps) -> None:
    def build(depth: int) -> Callable[[], str]:
        document = parse_xml(f"{'<a><!--</x-->' * depth}{'</a>' * depth}")
        return lambda: write(document)

    work_steps.assert_linear(build, (1000, 4000))
