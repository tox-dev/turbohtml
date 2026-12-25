from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import Document, Element, Html, Indent, Minify, Text, parse, parse_fragment

if TYPE_CHECKING:
    from collections.abc import Callable

    from work_steps import WorkSteps

_WRITERS: Final[list[pytest.ParameterSet]] = [
    pytest.param(Document.serialize, id="serialize"),
    pytest.param(lambda document: document.serialize(Html(layout=Indent(2))), id="indent"),
    pytest.param(lambda document: document.serialize(Html(layout=Minify())), id="minify"),
    pytest.param(lambda document: document.serialize(Html(sort_attributes=True)), id="sorted"),
    pytest.param(Document.to_source, id="to_source"),
    pytest.param(lambda document: "".join(document.serialize_iter()), id="serialize_iter"),
]


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("page", "parent"),
    [
        pytest.param("<svg><g></g></svg>", "g", id="svg"),
        pytest.param("<math><mrow></mrow></math>", "mrow", id="math"),
        pytest.param("<math><annotation-xml></annotation-xml></math>", "annotation-xml", id="annotation-xml"),
        pytest.param('<math><annotation-xml encoding="x"></annotation-xml></math>', "annotation-xml", id="encoding"),
        pytest.param("<math><mtext><mglyph></mglyph></mtext></math>", "mglyph", id="mglyph"),
        pytest.param("<math><annotation-xml><svg></svg></annotation-xml></math>", "svg", id="annotation-svg"),
    ],
)
def test_rawtext_moved_into_foreign_content_stays_text(
    write: Callable[[Document], str], page: str, parent: str
) -> None:
    document = parse(page)
    document.select(parent)[-1].append(parse("<style>a<img src=x onerror=1></style>").select("style")[0])
    assert not parse(write(document)).select("img")


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("page", "parent"),
    [
        pytest.param("<svg><foreignObject></foreignObject></svg>", "foreignObject", id="foreignObject"),
        pytest.param("<svg><desc></desc></svg>", "desc", id="desc"),
        pytest.param("<math><mi></mi></math>", "mi", id="mi"),
        pytest.param(
            '<math><annotation-xml encoding="text/html"></annotation-xml></math>', "annotation-xml", id="html-encoding"
        ),
    ],
)
def test_rawtext_below_integration_point_stays_literal(
    write: Callable[[Document], str], page: str, parent: str
) -> None:
    document = parse(page)
    document.select(parent)[-1].append(parse("<style>a<b</style>").select("style")[0])
    assert "<style>a<b</style>" in write(document)


def test_breakout_sibling_reads_as_html() -> None:
    document = parse("<svg><g></g></svg>")
    group = document.select("g")[0]
    group.append(Element("style", children=[Text("a<b")]))
    group.append(Element("p"))
    group.append(Element("style", children=[Text("c<d")]))
    assert "<style>a&lt;b</style><p></p><style>c<d</style>" in document.serialize()


def test_svg_after_breakout_opens_foreign_content_again() -> None:
    document = parse("<svg><g></g></svg>")
    group = document.select("g")[0]
    group.append(Element("p"))
    group.append(parse("<svg><g></g></svg>").select("svg")[0])
    group.select("g")[0].append(Element("style", children=[Text("a<b")]))
    assert "<style>a&lt;b</style>" in document.serialize()


@pytest.mark.parametrize(
    "cell",
    [pytest.param("td", id="td"), pytest.param("tr", id="tr"), pytest.param("table", id="table")],
)
def test_table_tag_in_integration_point_may_pop_foreign_content(cell: str) -> None:
    document = parse("<table><tr><td><svg><foreignObject></foreignObject><title></title></svg></td></tr></table>")
    document.select("foreignObject")[0].append(Element(cell))
    document.select("title")[0].append(Element("style", children=[Text("</title><img src=x onerror=1>")]))
    assert not parse(document.serialize()).select("img")


def test_void_element_left_open_in_foreign_content() -> None:
    document = parse("<math><annotation-xml></annotation-xml></math>")
    annotation = document.select("annotation-xml")[0]
    annotation.append(Element("input"))
    annotation.append(parse("<svg><foreignObject></foreignObject></svg>").select("svg")[0])
    annotation.select("foreignObject")[0].append(Element("style", children=[Text("</svg><img src=x onerror=1>")]))
    assert not parse(document.serialize()).select("img")


def test_paragraph_close_exposes_text_integration_point() -> None:
    document = parse("<math><mtext><p></p></mtext></math>")
    paragraph = document.select("p")[0]
    paragraph.append(Element("div"))
    glyph = parse("<math><mtext><mglyph></mglyph></mtext></math>").select("mglyph")[0]
    glyph.append(Element("style", children=[Text("<img src=x onerror=1>")]))
    paragraph.append(glyph)
    assert not parse(document.serialize()).select("img")


def test_end_tag_matching_integration_point_closes_it() -> None:
    document = parse("<svg><foreignObject><math><foreignobject></foreignobject></math></foreignObject></svg>")
    integration_point, math_element = document.select("foreignObject")
    math_element.append(Element("p"))
    integration_point.append(Element("style", children=[Text("<img src=x onerror=1>")]))
    assert not parse(document.serialize()).select("img")


@pytest.mark.parametrize(
    ("page", "popped", "host"),
    [
        pytest.param(
            "<svg><foreignObject><math></math><g></g></foreignObject></svg>",
            Element("title", children=[Element("xmp", children=[Element("b")])]),
            "g",
            id="integration-point-below",
        ),
        pytest.param(
            "<select><math></math><div></div></select>",
            Element("noembed", children=[Element("i")]),
            "div",
            id="select-below",
        ),
    ],
)
def test_end_tag_of_element_a_breakout_popped_is_ignored(page: str, popped: Element, host: str) -> None:
    document = parse(page)
    document.select("math")[0].append(popped)
    document.select(host)[0].append(Element("p", children=[Element("style", children=[Text("a<b")])]))
    assert "<p><style>a<b</style></p>" in document.serialize()
    assert parse(document.serialize()).select("style")[0].text == "a<b"


def test_end_tag_of_element_a_breakout_popped_closes_its_namesake() -> None:
    document = parse("<svg><title></title></svg>")
    integration_point = document.select("title")[0]
    math = parse("<math><title></title></math>").select("math")[0]
    math.select("title")[0].append(Element("p"))
    integration_point.append(math)
    integration_point.append(Element("style", children=[Text("<img src=x onerror=1>")]))
    assert not parse(document.serialize()).select("img")


def test_raw_text_named_foreign_element_read_as_html_escapes_its_end_tag() -> None:
    document = parse("<math><mi></mi></math>")
    noembed = parse("<svg><noembed></noembed></svg>").select("noembed")[0]
    noembed.append(Element("style", children=[Text("</noembed><img src=x onerror=1>")]))
    document.select("mi")[0].append(noembed)
    assert not parse(document.serialize()).select("img")


def test_nested_rcdata_of_another_name_keeps_raw_text_literal() -> None:
    document = parse("<svg><foreignObject><math><mi></mi></math></foreignObject></svg>")
    noembed = parse("<svg><noembed></noembed></svg>").select("noembed")[0]
    noembed.append(Element("title"))
    document.select("mi")[0].append(noembed)
    document.select("foreignObject")[0].append(Element("style", children=[Text("a<b")]))
    assert "<style>a<b</style>" in document.serialize()


@pytest.mark.parametrize("tag", ["script", "style", "noframes"])
@pytest.mark.parametrize("write", _WRITERS)
def test_same_named_element_inside_raw_text_loses_its_end_tag(tag: str, write: Callable[[Document], str]) -> None:
    document = parse("<div></div>")
    raw = Element(tag, children=[Element(tag, children=[Text("a")]), Text("<img src=x onerror=1>")])
    document.select("div")[0].append(raw)
    output = write(document)
    assert f"<{tag}><{tag}>a<img src=x onerror=1></{tag}>" in output
    assert output.count(f"</{tag}>") == 1
    assert not parse(output).select("img")


@pytest.mark.parametrize("write", _WRITERS)
def test_same_named_element_stays_open_where_earlier_text_ends_early(write: Callable[[Document], str]) -> None:
    document = parse("<div></div>")
    hidden = Element("iframe", children=[Text("<img src=x onerror=1>")])
    left_open = Element("textarea", children=[Element("plaintext")])
    span = Element("span", children=[left_open, Element("iframe", children=[Element("textarea"), hidden])])
    document.select("div")[0].append(span)
    assert not parse(write(document)).select("img")


def _renamed_to_svg() -> Element:
    holder = Element("div")
    holder.tag = "svg"
    return holder


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("make", "tag", "end"),
    [
        pytest.param(lambda: Element("svg"), "style", "svg", id="svg-style"),
        pytest.param(lambda: Element("math"), "script", "math", id="math-script"),
        pytest.param(lambda: Element("svg"), "xmp", "svg", id="svg-xmp"),
        pytest.param(_renamed_to_svg, "style", "svg", id="renamed-svg"),
        pytest.param(lambda: Element("textarea"), "style", "textarea", id="textarea-style"),
        pytest.param(lambda: Element("title"), "script", "title", id="title-script"),
    ],
)
def test_rawtext_below_html_element_named_for_other_content_is_escaped(
    write: Callable[[Document], str], make: Callable[[], Element], tag: str, end: str
) -> None:
    document = parse("<div></div>")
    holder = make()
    holder.append(Element(tag, children=[Text(f"</{end}><img src=x onerror=1>")]))
    document.select("div")[0].append(holder)
    output = write(document)
    assert f"&lt;/{end}" in output
    assert not parse(output).select("img")


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("children", "expected"),
    [
        pytest.param([Text("a < b > c<")], "<style>a < b > c<</style>", id="inert-text"),
        pytest.param([Text("a</ b")], "<style>a&lt;/ b</style>", id="bogus-comment"),
        pytest.param([], "<style></style>", id="empty"),
        pytest.param([Text("a & b&")], "<style>a & b&</style>", id="bare-ampersand"),
        pytest.param([Text("a&b")], "<style>a&amp;b</style>", id="named-reference"),
        pytest.param([Text("a&#1")], "<style>a&amp;#1</style>", id="numeric-reference"),
        pytest.param([Text("a<!b")], "<style>a&lt;!b</style>", id="comment-open"),
        pytest.param([Text("a<"), Text("b")], "<style>a&lt;b</style>", id="split-tag"),
    ],
)
def test_foreign_raw_text_escapes_only_text_that_reads_as_markup(
    write: Callable[[Document], str], children: list[Text], expected: str
) -> None:
    document = parse("<div></div>")
    document.select("div")[0].append(Element("svg", children=[Element("style", children=children)]))
    output = write(document)
    assert expected in output
    assert parse(output).select("style")[0].text == "".join(child.text for child in children)


@pytest.mark.parametrize("write", _WRITERS)
def test_empty_plaintext_in_foreign_content_keeps_later_markup(write: Callable[[Document], str]) -> None:
    document = parse("<div></div>")
    svg = Element("svg", children=[Element("plaintext"), Element("style", children=[Text("<img src=x onerror=1>")])])
    document.select("div")[0].append(svg)
    assert not parse(write(document)).select("img")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("a < b", "<style>a < b</style>", id="inert"),
        pytest.param("a<b", "<style>a&lt;b</style>", id="tag"),
    ],
)
def test_parsed_raw_text_moved_into_foreign_content(text: str, expected: str) -> None:
    document = parse(f"<style>{text}</style><svg></svg>")
    document.select("svg")[0].append(document.select("style")[0])
    assert expected in document.serialize()


def test_title_inside_title_ends_it_early_in_foreign_content() -> None:
    document = parse("<svg><title></title></svg>")
    integration_point = document.select("title")[0]
    integration_point.append(Element("title", children=[Element("title")]))
    integration_point.append(Element("style", children=[Text("</desc><img src=x onerror=1>")]))
    assert not parse(document.serialize()).select("img")


def test_parsed_script_moved_into_rcdata_is_escaped() -> None:
    document = parse("<script></textarea><img src=x onerror=1></script><div></div>")
    script = document.select("script")[0]
    assert "<script></textarea>" in document.serialize()
    textarea = Element("textarea")
    document.select("div")[0].append(textarea)
    textarea.append(script)
    assert not parse(document.serialize()).select("img")


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(Element("style", children=[Text("a</style><img src=x onerror=1>")]), id="style"),
        pytest.param(Element("script", children=[Text("a</SCRIPT ><img src=x onerror=1>")]), id="script"),
        pytest.param(Element("script", children=[Text("<!--</script><img src=x onerror=1>")]), id="script-escaped"),
        pytest.param(Element("xmp", children=[Text("a</xmp/><img src=x onerror=1>")]), id="xmp"),
        pytest.param(
            Element("style", children=[Element("b", {"title": "</style><img src=x onerror=1>"})]), id="attribute"
        ),
    ],
)
def test_raw_text_spelling_its_end_tag_is_escaped(write: Callable[[Document], str], raw: Element) -> None:
    document = parse("<div></div>")
    document.select("div")[0].append(raw)
    output = write(document)
    assert "&lt;/" in output
    assert not parse(output).select("img")


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("a</styles>b", id="longer-name"),
        pytest.param("a</styl", id="cut-name"),
        pytest.param("a</", id="bare"),
    ],
)
def test_raw_text_near_its_end_tag_stays_literal(text: str) -> None:
    document = parse("<div></div>")
    document.select("div")[0].append(Element("style", children=[Text(text)]))
    assert f"<style>{text}</style>" in document.serialize()


def test_script_double_escaped_end_tag_stays_literal() -> None:
    document = parse("<div></div>")
    text = "<!--<script></script>-->"
    document.select("div")[0].append(Element("script", children=[Text(text)]))
    assert f"<script>{text}</script>" in document.serialize()


@pytest.mark.parametrize("context", ["svg", "math"])
def test_fragment_root_named_for_foreign_content(context: str) -> None:
    fragment = parse_fragment(f"<style></{context}><img src=x onerror=1></style>", context)
    escaped = f"<{context}><style>&lt;/{context}&gt;&lt;img src=x onerror=1&gt;</style></{context}>"
    assert (fragment.inner_html, fragment.html) == (f"<style></{context}><img src=x onerror=1></style>", escaped)
    assert not parse(fragment.html).select("img")


@pytest.mark.parametrize("context", ["svg", "math"])
def test_fragment_root_popped_by_breakout_keeps_raw_text_literal(context: str) -> None:
    fragment = parse_fragment("<p></p><table><tr><td><b><table></table></b></td></tr></table>", context)
    fragment.append(Element("style", children=[Text(f"</{context}>a<b")]))
    assert f"<style></{context}>a<b</style>" in fragment.html


def test_inner_html_reads_in_the_context_element() -> None:
    document = parse("<svg><foreignObject><style>a<b</style></foreignObject><g></g></svg>")
    document.select("g")[0].append(Element("style", children=[Text("c<d")]))
    assert document.select("foreignObject")[0].inner_html == "<style>a<b</style>"
    assert document.select("g")[0].inner_html == "<style>c&lt;d</style>"


def test_parsed_foreign_page_keeps_raw_text_literal() -> None:
    page = "<svg><foreignObject><style>a<b</style></foreignObject></svg><math><mi><style>c<d</style></mi></math>"
    assert parse(page).serialize().count("<style>") == 2
    assert "a<b" in parse(page).serialize()
    assert "c<d" in parse(page).serialize()


def test_foreign_content_in_select_keeps_raw_text_literal() -> None:
    assert "<style>a<b</style>" in parse("<select><svg><title><style>a<b</style>").serialize()


def test_input_closing_select_before_foreign_content() -> None:
    document = parse("<svg><foreignObject><select><svg><g></g></svg></select></foreignObject></svg>")
    document.select("g")[0].append(Element("style", children=[Text("</style><img src=x onerror=1>")]))
    document.select("select")[0].insert(0, Element("input"))
    reparsed = parse(document.serialize())
    assert not reparsed.select("img")
    assert reparsed.select("style")[0].text == "</style><img src=x onerror=1>"


@pytest.mark.parametrize(
    "page", [pytest.param("<span>" * 400, id="html"), pytest.param(f"<svg>{'<g>' * 400}", id="svg")]
)
def test_rawtext_deep_below_its_ancestors_written_alone(page: str) -> None:
    document = parse(page)
    style = Element("style", children=[Text("a<b")])
    document.select("span, g")[-1].append(style)
    assert style.html == "<style>a<b</style>"


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda node: node.html, id="html"),
        pytest.param(lambda node: node.serialize(Html(layout=Minify())), id="minify"),
        pytest.param(lambda node: node.to_source(), id="to_source"),
        pytest.param(lambda node: "".join(node.serialize_iter()), id="serialize_iter"),
    ],
)
def test_outer_write_reads_as_it_would_on_its_own(write: Callable[[Element], str]) -> None:
    document = parse("<svg><g><g></g></g></svg>")
    inner = document.select("g")[1]
    inner.append(Element("style", children=[Text("a<b")]))
    assert (write(inner), document.select("g")[0].inner_html) == (
        "<g><style>a<b</style></g>",
        "<g><style>a&lt;b</style></g>",
    )
    assert parse(write(inner)).select("style")[0].text == "a<b"


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda attrs: attrs.__setitem__("encoding", "x"), id="set"),
        pytest.param(lambda attrs: attrs.__delitem__("encoding"), id="del"),
        pytest.param(lambda attrs: attrs.clear(), id="clear"),
        pytest.param(lambda attrs: attrs.update({"encoding": "x"}), id="update"),
    ],
)
def test_attribute_edit_that_moves_raw_text_into_foreign_content(edit: Callable[[dict[str, str]], None]) -> None:
    page = '<math><annotation-xml encoding="text/html"><style><img src=x onerror=1></style></annotation-xml></math>'
    document = parse(page)
    edit(document.select("annotation-xml")[0].attrs)
    reparsed = parse(document.serialize())
    assert not reparsed.select("img")
    assert reparsed.select("style")[0].text == "<img src=x onerror=1>"


@pytest.mark.parametrize("raw", ["noframes", "script"])
@pytest.mark.parametrize("context", ["textarea", "title", "style", "script", "xmp", "iframe", "noembed", "noframes"])
def test_fragment_root_named_for_text_escapes_raw_text(context: str, raw: str) -> None:
    fragment = parse_fragment("x", context)
    fragment.append(Element(raw, children=[Text(f"</{context}><img src=x onerror=1>")]))
    assert not parse(fragment.html).select("img")
    assert not parse(fragment.serialize(Html(layout=Minify()))).select("img")


def test_raw_text_in_cell_below_text_integration_point_stays_literal() -> None:
    document = parse("<math><mtext></mtext></math>")
    style = Element("style", children=[Text("a<b")])
    document.select("mtext")[0].append(
        Element("table", children=[Element("td", children=[Element("malignmark", children=[style])])])
    )
    assert "<style>a<b</style>" in document.serialize()
    assert parse(document.serialize()).select("style")[0].text == "a<b"


def test_deep_foreign_nesting_steps_grow_linearly(work_steps: WorkSteps) -> None:
    def build(depth: int) -> Callable[[], str]:
        document = parse(f"<svg>{'<g>' * depth}<foreignObject><style>a<b</style></foreignObject></svg>")
        document.select("foreignObject")[0].append(Element("b"))
        return document.serialize

    assert "<style>a<b</style>" in build(400)()
    work_steps.assert_linear(build, (100, 400))


def test_many_svg_islands_steps_grow_linearly(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], str]:
        document = parse("<div></div>" * count)
        for div in document.select("div"):
            svg = parse("<svg><g></g></svg>").select("svg")[0]
            svg.select("g")[0].append(Element("style", children=[Text("a<b")]))
            div.append(svg)
        return document.serialize

    assert build(3)().count("<style>a&lt;b</style>") == 3
    work_steps.assert_linear(build, (100, 400))
