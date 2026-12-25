from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import (
    Comment,
    Document,
    DocumentFragment,
    Element,
    Html,
    Indent,
    Minify,
    ProcessingInstruction,
    Text,
    parse,
    parse_fragment,
)

if TYPE_CHECKING:
    from collections.abc import Callable, MutableMapping

    from work_steps import WorkSteps

    from turbohtml import Node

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
        pytest.param(Element("style", children=[Text("a</style ><img src=x onerror=1>")]), id="style-space"),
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
def test_attribute_edit_that_moves_raw_text_into_foreign_content(
    edit: Callable[[MutableMapping[str, str | list[str] | None]], None],
) -> None:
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


_LEAK: Final[str] = "</svg></math></label><img src=x onerror=1>"


def _style(text: str = _LEAK) -> Element:
    return Element("style", children=[Text(text)])


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("shape", "exact"),
    [
        pytest.param(
            (
                "<svg><x-a><x-bb><x-b><foreignObject><svg><x-a></x-a></svg></foreignObject></x-b></x-bb></x-a></svg>",
                "x-a",
                "foreignObject",
                None,
            ),
            True,
            id="unknown-foreign-names",
        ),
        pytest.param(
            (
                "<svg><x-bb><x-b><foreignObject><svg><x-a></x-a></svg></foreignObject></x-b></x-bb></svg>",
                "x-a",
                "foreignObject",
                None,
            ),
            True,
            id="unknown-foreign-name-unmatched",
        ),
        pytest.param(
            ("<math><mi><mglyph><mtext><mglyph></mglyph></mtext></mglyph></mi></math>", "mglyph", "mtext", None),
            True,
            id="mglyph",
        ),
        pytest.param(
            (
                "<math><mi><malignmark><mtext><malignmark></malignmark></mtext></malignmark></mi></math>",
                "malignmark",
                "mtext",
                None,
            ),
            True,
            id="malignmark",
        ),
        pytest.param(
            ("<math><mi><label><svg><label></label></svg></label></mi></math>", "label", "mi", None), True, id="mi"
        ),
        pytest.param(
            (
                "<svg><foreignObject><label><svg><label></label></svg></label></foreignObject></svg>",
                "label",
                "foreignObject",
                None,
            ),
            True,
            id="foreign-object",
        ),
        pytest.param(
            (
                (
                    "<svg><foreignObject><table><tr><td><label><svg><label></label></svg></label></td></tr></table>"
                    "</foreignObject></svg>"
                ),
                "label",
                "td",
                None,
            ),
            False,
            id="cell",
        ),
        pytest.param(
            (
                "<svg><foreignObject><label><div><svg><label></label></svg></div></label></foreignObject></svg>",
                "label",
                "foreignObject",
                None,
            ),
            True,
            id="special-stop",
        ),
        pytest.param(
            (
                (
                    "<label><math><annotation-xml><mrow><label><mi><svg><label></label></svg></mi></label></mrow>"
                    "</annotation-xml></math></label>"
                ),
                "label",
                "mrow",
                None,
            ),
            True,
            id="annotation",
        ),
        pytest.param(
            (
                "<svg><foreignObject><label><svg><label></label></svg></label></foreignObject></svg>",
                "label",
                "foreignObject",
                ("label", "colgroup"),
            ),
            False,
            id="colgroup-top",
        ),
        pytest.param(
            ("<label><span><svg><label></label></svg></span></label>", "label", "body", None), True, id="base-plain"
        ),
        pytest.param(
            ("<label><div><svg><label></label></svg></div></label>", "label", "div", None), True, id="base-special"
        ),
        pytest.param(("<label><svg><label></label></svg></label>", "label", "body", None), True, id="base-same"),
        pytest.param(
            ("<label><svg><label></label></svg></label>", "label", "body", ("body > label", "colgroup")),
            True,
            id="base-colgroup",
        ),
        pytest.param(
            (
                "<label><svg><span><svg><label></label></svg></span></svg></label>",
                "label",
                "body",
                ("body > label", "colgroup"),
            ),
            True,
            id="base-colgroup-deeper",
        ),
        pytest.param(
            ("<label><svg><title><svg><label></label></svg></title></svg></label>", "label", "body", None),
            True,
            id="base-title",
        ),
        pytest.param(
            (
                f"<label><svg>{'<text>' * 34}<foreignObject><svg><label></label></svg></foreignObject></svg></label>",
                "label",
                "foreignObject",
                None,
            ),
            True,
            id="foreign-scan-limit",
        ),
        pytest.param(
            (
                f"<label><svg><foreignObject>{'<span>' * 34}<svg><label></label></svg></foreignObject></svg></label>",
                "label",
                "foreignObject",
                None,
            ),
            False,
            id="html-scan-limit",
        ),
    ],
)
def test_end_tag_of_element_a_breakout_popped(
    write: Callable[[Document], str], shape: tuple[str, str, str, tuple[str, str] | None], *, exact: bool
) -> None:
    _reads_back(write(_popped(*shape)), exact=exact)


def _reads_back(output: str, *, exact: bool, text: str = _LEAK) -> None:
    reparsed = parse(output)
    assert not reparsed.select("img")
    if exact:
        assert text in [style.text for style in reparsed.select("style")]


def _popped(page: str, host: str, where: str, wrap: tuple[str, str] | None) -> Document:
    document = parse(page)
    if wrap is not None:
        _wrap_children(document.select(wrap[0])[0], wrap[1])
    document.select(host)[-1].append(Element("div"))
    document.select(where)[-1].append(_style())
    return document


def _wrap_children(target: Element, tag: str) -> None:
    holder = Element(tag)
    for child in list(target.children):
        holder.append(child)
    target.append(holder)


def _breakout_under_column_group() -> Document:
    document = parse("<svg><foreignObject><label></label></foreignObject></svg>")
    svg = parse("<svg><label></label></svg>").select("svg")[0]
    svg.select("label")[0].append(Element("div"))
    document.select("label")[0].append(Element("table", children=[Element("colgroup", children=[svg])]))
    document.select("foreignObject")[0].append(_style())
    return document


def _rcdata_end_tag_in_cell() -> Document:
    document = parse("<table><tr><td><svg><g></g></svg></td></tr></table>")
    holder = document.select("g")[0]
    holder.tag = "foreignobject"
    holder.append(Element("title", children=[Element("tr", children=[Element("title"), _style()])]))
    return document


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("build", "style"),
    [
        pytest.param(
            _breakout_under_column_group,
            "<style>&lt;/svg&gt;&lt;/math&gt;&lt;/label&gt;&lt;img src=x onerror=1&gt;</style>",
            id="column-group-on-top",
        ),
        pytest.param(_rcdata_end_tag_in_cell, f"<style>{_LEAK}</style>", id="end-tag-with-rules-in-table"),
    ],
)
def test_end_tag_the_walk_cannot_place_keeps_raw_text_inert(
    write: Callable[[Document], str], build: Callable[[], Document], style: str
) -> None:
    output = write(build())
    assert style in output
    _reads_back(output, exact=False)


def _outer_tags_around_popped_svg(*outer: str, deeper: bool = False) -> Document:
    document = parse("<div></div>")
    holder = document.select("div")[0]
    for tag in outer:
        child = Element(tag)
        holder.append(child)
        holder = child
    svg = parse("<svg><label></label></svg>").select("svg")[0]
    holder.append(svg)
    if deeper:
        span = Element("span")
        svg.append(span)
        inner = parse("<svg><label></label></svg>").select("svg")[0]
        span.append(inner)
        inner.select("label")[0].append(Element("div"))
        span.append(_style())
    else:
        svg.select("label")[0].append(Element("div"))
        svg.append(_style())
    return document


def _table_part(parent: str, child: str) -> Document:
    document = parse("<svg><foreignObject></foreignObject><g></g></svg>")
    document.select("foreignObject")[0].append(Element("table", children=[Element(parent, children=[Element(child)])]))
    document.select("g")[0].append(_style())
    return document


def _table_child(child: str) -> Document:
    document = parse("<svg><foreignObject><table></table></foreignObject><g></g></svg>")
    document.select("table")[0].append(Element(child))
    document.select("g")[0].append(_style())
    return document


def _select_in_cell() -> Document:
    document = parse("<svg><foreignObject><table><tr><td></td></tr></table></foreignObject><g></g></svg>")
    document.select("td")[0].append(Element("select", children=[Element("td")]))
    document.select("g")[0].append(_style())
    return document


def _table_part_in_popped_svg() -> Document:
    document = parse("<svg><foreignObject><table></table></foreignObject><g></g></svg>")
    inner = parse("<svg><g></g></svg>").select("svg")[0]
    inner.select("g")[0].append(Element("p"))
    inner.select("g")[0].append(Element("td"))
    document.select("table")[0].append(inner)
    document.select("g")[-1].append(_style())
    return document


def _cell_in_foreign_cell() -> Document:
    document = parse("<svg><foreignObject><table><tr><td></td></tr></table></foreignObject><g></g></svg>")
    cell = document.select("td")[0]
    cell.append(parse("<svg><foreignObject></foreignObject></svg>").select("svg")[0])
    cell.select("foreignObject")[0].append(Element("td"))
    document.select("g")[0].append(_style())
    return document


def _misplaced_table_parts() -> Document:
    document = parse("<svg><foreignObject><table></table></foreignObject><g></g></svg>")
    table = document.select("table")[0]
    for parent, child in (("tr", "col"), ("td", "td"), ("tbody", "caption"), ("tr", "tbody")):
        table.append(Element(parent, children=[Element(child)]))
    for child in ("table", "col", "tr", "td"):
        table.append(Element(child))
    document.select("g")[0].append(_style())
    return document


def _parsed_table_parts(page: str) -> Document:
    document = parse(page)
    document.select("g")[0].append(_style())
    return document


def _void_named_like_its_child() -> Document:
    document = parse("<svg><g></g></svg>")
    group = document.select("g")[0]
    group.tag = "input"
    group.append(Element("input"))
    svg = group.parent
    assert isinstance(svg, Element)
    svg.append(_style())
    return document


def _void_with_children() -> Document:
    document = parse("<svg><foreignObject></foreignObject><g></g></svg>")
    holder = Element("div", children=[_style()])
    document.select("foreignObject")[0].append(holder)
    holder.tag = "br"
    document.select("g")[0].append(_style())
    return document


def _popped_void() -> Document:
    document = parse("<svg><foreignObject></foreignObject><g></g></svg>")
    group = document.select("g")[0]
    group.append(Element("input"))
    group.append(Element("p"))
    group.append(_style())
    return document


def _deep_rcdata(innermost: str, depth: int) -> Document:
    document = parse("<svg><foreignObject><textarea></textarea></foreignObject><g></g></svg>")
    holder = document.select("textarea")[0]
    for _ in range(depth):
        child = Element("b")
        holder.append(child)
        holder = child
    holder.append(Element(innermost))
    document.select("g")[0].append(_style())
    return document


def _rcdata_behind_nested_anchor() -> Document:
    document = parse("<svg><foreignObject></foreignObject></svg>")
    holder = document.select("foreignObject")[0]
    holder.append(Element("a", children=[Element("a")]))
    holder.append(Element("textarea", children=[Element("b", children=[_style()])]))
    return document


def _ignored_start_tags() -> Document:
    document = parse("<svg><foreignObject></foreignObject><g></g></svg>")
    holder = document.select("foreignObject")[0]
    for tag in ("frameset", "frame", "head", "body", "html"):
        holder.append(Element(tag))
    for tag in ("template", "caption", "object", "marquee", "applet", "td", "th"):
        holder.append(Element(tag, children=[Element("a", children=[Element("nobr")])]))
    document.select("g")[0].append(_style())
    return document


def _renamed_head_owner(tag: str) -> Document:
    document = parse("<svg><g></g></svg>")
    group = document.select("g")[0]
    group.tag = "html"
    group.append(Element(tag, children=[_style()]))
    return document


def _in_foreign(*wrappers: str) -> Document:
    document = parse("<svg><g></g></svg>")
    node = _style()
    for tag in reversed(wrappers):
        node = Element(tag, children=[node])
    document.select("g")[0].append(node)
    return document


def _font(attrs: dict[str, str]) -> Document:
    document = parse("<svg><g></g></svg>")
    document.select("g")[0].append(Element("font", attrs, children=[_style()]))
    return document


def _implied(page: str, selector: str) -> Document:
    document = parse(f"<svg><g></g></svg>{page}")
    moved = document.select(selector)[-1]
    moved.append(_style())
    document.select("g")[0].append(moved)
    return document


def _annotation(attrs: str) -> Document:
    document = parse(f"<math><annotation-xml {attrs}></annotation-xml></math>")
    document.select("annotation-xml")[0].append(_style())
    return document


def _mtext_row_around_svg() -> Document:
    document = parse("<label><math><mtext><svg><label></label></svg></mtext></math></label>")
    _wrap_children(document.select("mtext")[0], "tr")
    document.select("svg label")[-1].append(Element("div"))
    document.select("body")[0].append(_style())
    return document


def _mtext_row_around_mglyph() -> Document:
    document = parse("<math><mtext></mtext></math>")
    document.select("mtext")[0].append(Element("tr", children=[Element("mglyph", children=[_style()])]))
    return document


def _template() -> Document:
    document = parse("<template><svg><g></g></svg></template>")
    document.select("g")[0].append(_style())
    return document


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("build", "exact"),
    [
        pytest.param(lambda: _outer_tags_around_popped_svg("label", "div"), True, id="base-special"),
        pytest.param(lambda: _outer_tags_around_popped_svg("label"), False, id="base-same"),
        pytest.param(lambda: _outer_tags_around_popped_svg("label", "span"), False, id="base-plain"),
        pytest.param(lambda: _outer_tags_around_popped_svg("label", "colgroup"), False, id="base-colgroup"),
        pytest.param(
            lambda: _outer_tags_around_popped_svg("label", "colgroup", deeper=True), True, id="base-colgroup-deeper"
        ),
        pytest.param(lambda: _table_part("tbody", "td"), True, id="tbody-td"),
        pytest.param(lambda: _table_part("thead", "tr"), True, id="thead-tr"),
        pytest.param(lambda: _table_part("tfoot", "th"), True, id="tfoot-th"),
        pytest.param(lambda: _table_part("tbody", "tr"), True, id="tbody-tr"),
        pytest.param(lambda: _table_part("tr", "col"), True, id="tr-col"),
        pytest.param(lambda: _table_part("colgroup", "col"), True, id="colgroup-col"),
        pytest.param(lambda: _table_part("tr", "td"), True, id="tr-td"),
        pytest.param(lambda: _table_part("td", "table"), True, id="td-table"),
        pytest.param(lambda: _table_part("th", "table"), True, id="th-table"),
        pytest.param(lambda: _table_part("td", "tr"), True, id="td-tr"),
        pytest.param(lambda: _table_part("caption", "tr"), True, id="caption-tr"),
        pytest.param(lambda: _table_part("tbody", "table"), True, id="tbody-table"),
        pytest.param(lambda: _table_part("tbody", "caption"), True, id="tbody-caption"),
        pytest.param(lambda: _table_part("tr", "tbody"), True, id="tr-tbody"),
        pytest.param(lambda: _table_part("div", "td"), True, id="div-td"),
        pytest.param(lambda: _table_child("col"), True, id="table-col"),
        pytest.param(lambda: _table_child("tr"), True, id="table-tr"),
        pytest.param(lambda: _table_child("td"), True, id="table-td"),
        pytest.param(lambda: _table_child("caption"), True, id="table-caption"),
        pytest.param(_select_in_cell, True, id="select-in-cell"),
        pytest.param(_table_part_in_popped_svg, True, id="table-part-in-popped-svg"),
        pytest.param(_cell_in_foreign_cell, True, id="cell-in-foreign-cell"),
        pytest.param(_misplaced_table_parts, True, id="misplaced-table-parts"),
        pytest.param(
            lambda: _parsed_table_parts(
                "<svg><foreignObject><table><colgroup><col></colgroup><col></table></foreignObject><g></g></svg>"
            ),
            True,
            id="parsed-colgroup",
        ),
        pytest.param(
            lambda: _parsed_table_parts(
                "<svg><foreignObject><table><tbody><tr><td><table></table></td></tr></tbody><thead></thead></table>"
                "</foreignObject><g></g></svg>"
            ),
            True,
            id="parsed-sections",
        ),
        pytest.param(_void_named_like_its_child, True, id="void-named-like-child"),
        pytest.param(_void_with_children, True, id="void-with-children"),
        pytest.param(_popped_void, True, id="popped-void"),
        pytest.param(lambda: _deep_rcdata("b", 34), True, id="deep-rcdata-same"),
        pytest.param(lambda: _deep_rcdata("i", 34), True, id="deep-rcdata-other"),
        pytest.param(lambda: _deep_rcdata("em", 32), True, id="rcdata-scan-edge"),
        pytest.param(_rcdata_behind_nested_anchor, False, id="rcdata-behind-nested-anchor"),
        pytest.param(_ignored_start_tags, False, id="ignored-start-tags"),
        pytest.param(lambda: _renamed_head_owner("head"), True, id="html-head"),
        pytest.param(lambda: _renamed_head_owner("body"), True, id="html-body"),
        pytest.param(lambda: _in_foreign("body"), True, id="body"),
        pytest.param(lambda: _in_foreign("html", "head"), True, id="html-element-head"),
        pytest.param(lambda: _in_foreign("x-very-long-custom-name"), True, id="long-name"),
        pytest.param(lambda: _font({}), True, id="font"),
        pytest.param(lambda: _font({"size": "1"}), True, id="font-size"),
        pytest.param(lambda: _font({"face": "x"}), True, id="font-face"),
        pytest.param(lambda: _font({"color": "red"}), True, id="font-color"),
        pytest.param(lambda: _font({"id": "x"}), True, id="font-id"),
        pytest.param(lambda: _implied("<p><font color=red>x</p>y", "font"), False, id="implied-font"),
        pytest.param(lambda: _implied("<p><b>x</p>y", "b"), False, id="implied-b"),
        pytest.param(lambda: _implied("<table><tr><td>x</td></tr></table>", "tbody"), True, id="implied-tbody"),
        pytest.param(
            lambda: _annotation('definitionURL="u" abcdefgh="v" encoding="text/htmx"'), True, id="annotation-attrs"
        ),
        pytest.param(_mtext_row_around_svg, True, id="mtext-row-around-svg"),
        pytest.param(_mtext_row_around_mglyph, True, id="mtext-row-around-mglyph"),
        pytest.param(_template, True, id="template"),
    ],
)
def test_moved_raw_text_reads_back_without_markup(
    write: Callable[[Document], str], build: Callable[[], Document], *, exact: bool
) -> None:
    _reads_back(write(build()), exact=exact)


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    "build",
    [
        pytest.param(
            lambda: parse("<svg><foreignObject><a><nobr></nobr></a></foreignObject></svg>"), id="nobr-in-anchor"
        ),
        pytest.param(lambda: _annotation('encoding="application/xhtml+xml"'), id="annotation-xhtml"),
        pytest.param(lambda: parse("<math><mo></mo></math>"), id="mo"),
        pytest.param(lambda: parse("<math><mn></mn></math>"), id="mn"),
        pytest.param(lambda: parse("<math><ms></ms></math>"), id="ms"),
    ],
)
def test_raw_text_read_as_html_stays_literal(write: Callable[[Document], str], build: Callable[[], Document]) -> None:
    document = build()
    document.select("nobr, annotation-xml, mo, mn, ms")[0].append(_style("a<b"))
    output = write(document)
    assert "<style>a<b</style>" in output
    _reads_back(output, exact=True, text="a<b")


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize("closable", ["li", "rt"])
def test_closable_element_before_raw_text_below_text_integration_point(
    write: Callable[[Document], str], closable: str
) -> None:
    document = parse("<math><mi><p></p></mi></math>")
    paragraph = document.select("p")[0]
    paragraph.append(Element(closable))
    paragraph.append(Element("span"))
    paragraph.append(_style("a<b"))
    _reads_back(write(document), exact=True, text="a<b")


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("a<?b", "a<?b", id="processing-instruction"),
        pytest.param("a&1", "a&1", id="digit-reference"),
        pytest.param("a&#", "a&#", id="bare-number-sign"),
        pytest.param("a<!", "a<!", id="bare-declaration"),
        pytest.param("a& b", "a& b", id="spaced-ampersand"),
        pytest.param("a\x00b", "a\ufffdb", id="null"),
    ],
)
def test_inert_foreign_raw_text_reads_back(write: Callable[[Document], str], text: str, expected: str) -> None:
    document = parse("<svg><g></g></svg>")
    document.select("g")[0].append(_style(text))
    _reads_back(write(document), exact=True, text=expected)


@pytest.mark.parametrize("write", _WRITERS)
def test_plaintext_markup_child_keeps_its_end_tag(write: Callable[[Document], str]) -> None:
    document = parse("<div></div>")
    document.select("div")[0].append(Element("plaintext", children=[Element("b", children=[Text("x</b>y")])]))
    assert "<plaintext><b>x&lt;/b&gt;y</b>" in write(document)


def test_template_content_inner_html_escapes_raw_text() -> None:
    document = parse("<template><svg><g></g></svg></template>")
    document.select("g")[0].append(_style())
    content = document.select("svg")[0].parent
    assert content is not None
    inner = content.inner_html
    assert "<style>&lt;/svg&gt;&lt;/math&gt;&lt;/label&gt;&lt;img src=x onerror=1&gt;</style>" in inner
    assert not parse_fragment(inner, "template").select("img")


def test_inner_html_below_closed_ancestor_escapes_raw_text() -> None:
    document = parse("<math><mi><label><p></p></label></mi></math>")
    paragraph = document.select("p")[0]
    paragraph.append(Element("div"))
    svg = parse("<svg><label></label></svg>").select("svg")[0]
    svg.select("label")[0].append(Element("span"))
    glyph = parse("<math><mi><mglyph></mglyph></mi></math>").select("mglyph")[0]
    glyph.append(_style("<img src=x onerror=1>"))
    svg.append(glyph)
    paragraph.append(svg)
    inner = document.select("mi")[0].inner_html
    assert "<style>&lt;img src=x onerror=1&gt;</style>" in inner
    assert not parse_fragment(inner, "math mi").select("img")


def _popped_svg_in_row() -> Element:
    svg = parse("<svg><label></label></svg>").select("svg")[0]
    svg.select("label")[0].append(Element("div"))
    svg.append(_style())
    return Element("tr", children=[svg])


@pytest.mark.parametrize(
    ("page", "selector", "where", "content", "context"),
    [
        pytest.param("<div><svg><g></g></svg></div>", "div", "g", _style, "div", id="div"),
        pytest.param("<math><mrow></mrow></math>", "mrow", "mrow", _style, "math mrow", id="mrow"),
        pytest.param("<template><svg><g></g></svg></template>", "template", "g", _style, "template", id="template"),
        pytest.param("<math><mtext></mtext></math>", "mtext", "mtext", _popped_svg_in_row, "math mtext", id="mtext"),
    ],
)
def test_inner_html_reads_back_in_its_context(
    page: str, selector: str, where: str, content: Callable[[], Element], context: str
) -> None:
    document = parse(page)
    document.select(where)[-1].append(content())
    reparsed = parse_fragment(document.select(selector)[0].inner_html, context)
    assert not reparsed.select("img")
    assert _LEAK in [style.text for style in reparsed.select("style")]


@pytest.mark.parametrize(
    ("raw_context", "expected"),
    [
        pytest.param("noframes", "<svg><style></svg></math></label><img src=x onerror=1></style></svg>", id="noframes"),
        pytest.param(
            "textarea",
            "<svg><style>&lt;/svg&gt;&lt;/math&gt;&lt;/label&gt;&lt;img src=x onerror=1&gt;</style></svg>",
            id="textarea",
        ),
    ],
)
def test_inner_html_of_text_element_writes_foreign_raw_text(raw_context: str, expected: str) -> None:
    document = parse("<div></div>")
    holder = Element(raw_context, children=[Element("svg", children=[_style()])])
    document.select("div")[0].append(holder)
    assert holder.inner_html == expected


@pytest.mark.parametrize(
    ("parent", "expected"),
    [
        pytest.param("div", "<div><div><head><meta><body><p></div></div>", id="div"),
        pytest.param("svg", "<div><svg><head><meta><body><p></svg></div>", id="svg"),
    ],
)
def test_minify_keeps_head_and_body_start_tags_outside_html(parent: str, expected: str) -> None:
    holder = Element(
        parent, children=[Element("head", children=[Element("meta")]), Element("body", children=[Element("p")])]
    )
    document = parse("<div></div>")
    document.select("div")[0].append(holder)
    assert document.serialize(Html(layout=Minify())) == expected


def test_minify_keeps_body_start_tag_in_fragment_root() -> None:
    fragment = parse_fragment("", "div")
    fragment.append(Element("body", children=[Element("p")]))
    assert fragment.serialize(Html(layout=Minify())) == "<div><body><p></div>"


def test_minify_keeps_body_start_tag_in_template_content() -> None:
    document = parse("<template><p></p></template>")
    content = document.select("p")[0].parent
    assert isinstance(content, DocumentFragment)
    content.append(Element("body", children=[Element("p")]))
    assert document.serialize(Html(layout=Minify())) == "<template><p></p><body><p></template>"


def test_minify_strips_comment_closing_template_content_in_raw_text() -> None:
    document = parse("<div></div><template><!--c--></template>")
    template = document.select("template")[0]
    document.select("div")[0].append(Element("style", children=[Element("i"), template, Text("y")]))
    reparsed = parse(document.serialize(Html(layout=Minify())))
    (child,) = reparsed.select("div")[0].children
    assert isinstance(child, Element)
    assert child.tag == "style"
    assert reparsed.select("style")[0].text.startswith("<i></i><template>")


def test_minify_closes_plaintext_that_may_stand_in_raw_text() -> None:
    document = parse("<table><caption><svg><desc><div></div></desc></svg></caption></table>")
    document.select("div")[0].append(Element("colgroup"))
    plaintext = Element("plaintext")
    document.select("svg")[0].append(
        Element("xmp", children=[Element("u", children=[Element("div", children=[plaintext])])])
    )
    payload = Element("noframes", children=[Element("xmp"), Text("<img src=x onerror=1>")])
    document.select("body")[0].append(Element("plaintext", children=[payload]))
    output = document.serialize(Html(layout=Minify()))
    assert "<plaintext></plaintext></div></u></xmp>" in output
    assert not parse(output).select("img")


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("ignored", "exact"),
    [
        *(
            pytest.param(tag, True, id=tag)
            for tag in ("td", "th", "tr", "tbody", "thead", "tfoot", "caption", "colgroup", "head", "html", "body")
        ),
        # without the body start tag Minify leaves out, the frameset replaces the body and every later tag is ignored
        pytest.param("frameset", False, id="frameset"),
    ],
)
@pytest.mark.parametrize(
    ("page", "inner"),
    [
        pytest.param("<math><mi></mi></math>", "mi", id="mi"),
        pytest.param(
            '<math><annotation-xml encoding="text/html"><svg><foreignObject></foreignObject></svg></annotation-xml>'
            "</math>",
            "annotation-xml",
            id="annotation-xml",
        ),
        # the math start tag switches the template to "in body", which ignores the table parts as well
        pytest.param("<template><math><mi></mi></math></template>", "mi", id="template-body"),
        pytest.param("<template><!--c--><meta><math><mi></mi></math></template>", "mi", id="template-head-first"),
    ],
)
def test_ignored_start_tag_leaves_outer_foreign_element_to_end_tag(
    write: Callable[[Document], str], ignored: str, page: str, inner: str, *, exact: bool
) -> None:
    document = parse(page)
    holder = Element(ignored)
    document.select("mi, foreignObject")[0].append(holder)
    holder.append(Element("svg", children=[Element(inner, children=[Element("p")])]))
    holder.append(_style())
    _reads_back(write(document), exact=exact)


@pytest.mark.parametrize(
    ("page", "ignored", "write", "expected"),
    [
        pytest.param(
            "<svg><foreignObject><div></div></foreignObject></svg>",
            "body",
            Document.serialize,
            "a<b",
            id="html-parent",
        ),
        pytest.param(
            "<svg><foreignObject></foreignObject></svg>", "body", Document.serialize, "a<b", id="html-below-root"
        ),
        # foreign content rules read the end tag at the foreignObject and close the svg td, so the style reads as svg
        pytest.param(
            "<svg><td><foreignObject></foreignObject></td></svg>",
            "td",
            Document.serialize,
            "a&lt;b",
            id="foreign-namesake",
        ),
        pytest.param(
            "<svg><col><foreignObject></foreignObject></col></svg>", "col", Document.serialize, "a<b", id="void"
        ),
        # an outer write leaves the walk nothing below its root to read the end tag by; abbr shares body's name bucket
        pytest.param(
            "<svg><abbr><foreignObject></foreignObject></abbr></svg>",
            "body",
            lambda document: document.select("svg")[0].html,
            "a&lt;b",
            id="nothing-below-root",
        ),
        # past 32 foreign elements the walk stops looking for one of the end tag's name
        pytest.param(
            f"<svg>{'<g>' * 33}<foreignObject></foreignObject>{'</g>' * 33}</svg>",
            "body",
            Document.serialize,
            "a&lt;b",
            id="deep-foreign-chain",
        ),
    ],
)
def test_end_tag_of_ignored_start_tag(page: str, ignored: str, write: Callable[[Document], str], expected: str) -> None:
    document = parse(page)
    parent = document.select("div, foreignObject")[-1]
    parent.append(Element(ignored))
    parent.append(_style("a<b"))
    assert f"<style>{expected}</style>" in write(document)


def _template_with_cell(
    page: str = "<template><math><mi></mi></math></template>", first: Element | None = None
) -> Document:
    document = parse(page)
    if first is not None:
        document.select("math")[0].insert_before(first)
    return _with_cell(document)


def _with_cell(document: Document) -> Document:
    cell = Element("td")
    document.select("mi")[0].append(cell)
    cell.append(Element("svg", children=[Element("mi", children=[Element("p")])]))
    cell.append(_style())
    return document


def _math_appended_to_template() -> Document:
    # the parsed template's content stays empty, and the math goes in after it
    document = parse("<template></template>")
    document.select("template")[0].append(parse("<math><mi></mi></math>").select("math")[0])
    return _with_cell(document)


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("build", "exact"),
    [
        pytest.param(_template_with_cell, True, id="body"),
        # the outer template holds only a template, which leaves its mode be
        pytest.param(
            lambda: _template_with_cell("<template><template><math><mi></mi></math></template></template>"),
            True,
            id="nested",
        ),
        pytest.param(_math_appended_to_template, True, id="after-content"),
        # a table part first keeps the template in a table mode, where the td closes the elements up to the template
        pytest.param(lambda: _template_with_cell(first=Element("tr")), False, id="table"),
        # the lossless writer may leave out the start tag of the b the parser implied in the second p
        pytest.param(lambda: _template_with_cell(first=parse("<p><b>x<p>y").select("b")[1]), False, id="implied-first"),
    ],
)
def test_cell_in_template_content_reads_by_its_insertion_mode(
    write: Callable[[Document], str], build: Callable[[], Document], *, exact: bool
) -> None:
    _reads_back(write(build()), exact=exact)


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize("raw", ["style", "plaintext"])
@pytest.mark.parametrize("wrapper", ["b", "div"])
def test_raw_text_under_raw_text_that_may_read_as_svg(write: Callable[[Document], str], raw: str, wrapper: str) -> None:
    # the colgroup closes the caption on reparse, so the xmp after it reads as HTML raw text rather than in svg
    document = parse("<table><caption><svg><desc><div></div></desc></svg></caption></table>")
    document.select("div")[0].append(Element("colgroup"))
    inner = Element(raw, children=[Text("</xmp><img src=x onerror=1>")])
    document.select("svg")[0].append(Element("xmp", children=[Element(wrapper, children=[inner])]))
    assert not parse(write(document)).select("img")


@pytest.mark.parametrize("name", ["g", "option", "optgroup"])
def test_end_tag_inside_select_closes_html_namesake(name: str) -> None:
    # the p breaks out to the HTML element, whose namesake's end tag then closes it: an open select reads end tags
    # by the rules around it, so the style stays HTML raw text
    document = parse("<svg><foreignObject><select></select></foreignObject></svg>")
    outer = Element(name)
    document.select("select")[0].append(outer)
    outer.append(Element("svg", children=[Element(name, children=[Element("p")])]))
    outer.append(_style("a<b"))
    output = document.serialize()
    assert "<style>a<b</style>" in output
    assert [style.text for style in parse(output).select("style")] == ["a<b"]


def _under_select(page: str, *chain: str) -> Document:
    document = parse(page)
    holder = document.select("select")[0]
    for name in chain:
        child = Element(name)
        holder.append(child)
        if name != "input":
            holder = child
    holder.append(Element("svg", children=[Element("mi", children=[Element("p")])]))
    holder.append(_style())
    return document


_SELECT_IN_MI: Final[str] = "<math><mi><select></select></mi></math>"


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("build", "exact"),
    [
        # an input or a nested select pops the select, so the end tag of the svg mi then closes the MathML mi
        pytest.param(lambda: _under_select(_SELECT_IN_MI, "input"), True, id="input"),
        pytest.param(lambda: _under_select(_SELECT_IN_MI, "select"), True, id="nested-select"),
        # a scoping element or an integration point keeps the select out of scope
        pytest.param(lambda: _under_select(_SELECT_IN_MI, "object", "input"), True, id="object"),
        pytest.param(lambda: _under_select(_SELECT_IN_MI, "svg", "foreignObject", "input"), True, id="foreignObject"),
        # the select lies below the svg the walk starts at, or past the frames it looks through
        pytest.param(lambda: _under_select("<select></select>", "svg", "g", "p", "input"), False, id="below-walk"),
        pytest.param(lambda: _under_select(_SELECT_IN_MI, *["div"] * 33, "input"), False, id="past-scan"),
    ],
)
def test_select_or_input_closes_select_in_scope(
    write: Callable[[Document], str], build: Callable[[], Document], *, exact: bool
) -> None:
    _reads_back(write(build()), exact=exact)


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("path", "exact"),
    [
        # the inner table start tag closes the outer table, so the end tag of the HTML annotation-xml closes the
        # MathML one, and the mglyph after it reads as MathML
        pytest.param(("div", "b"), True, id="foster-parented"),
        pytest.param(("tbody", "tr", "div", "b"), True, id="row"),
        # a cell or caption reads the start tag by the "in body" rules, which nest the table
        pytest.param(("tr", "td", "div", "b"), True, id="cell"),
        pytest.param(("caption", "div", "b"), True, id="caption"),
        pytest.param(("div",) * 33, False, id="past-scan"),
    ],
)
def test_table_start_tag_closes_open_table(
    write: Callable[[Document], str], path: tuple[str, ...], *, exact: bool
) -> None:
    _reads_back(write(_table_in_table(*path)), exact=exact)


def _table_in_table(*path: str) -> Document:
    document = parse('<math><annotation-xml encoding="text/html"></annotation-xml></math>')
    table = Element("table")
    document.select("annotation-xml")[0].append(table)
    holder = table
    for name in path:
        child = Element(name)
        holder.append(child)
        holder = child
    holder.append(Element("annotation-xml", children=[Element("table")]))
    table.append(Element("mglyph", children=[_style()]))
    return document


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize(
    ("holder", "make"),
    [
        pytest.param("style", lambda: Comment(_LEAK.replace("svg", "style")), id="style-comment"),
        pytest.param("textarea", lambda: Comment(_LEAK.replace("svg", "textarea")), id="textarea-comment"),
        pytest.param("script", lambda: ProcessingInstruction("x", _LEAK.replace("svg", "script")), id="script-pi"),
        pytest.param("xmp", lambda: Element("mi", children=[Comment(_LEAK.replace("svg", "xmp"))]), id="nested"),
    ],
)
def test_comment_in_foreign_element_read_as_text_cannot_end_it(
    write: Callable[[Document], str], holder: str, make: Callable[[], Node]
) -> None:
    document = _foreign_holder(holder, make(), breakout=True)
    assert not parse(write(document)).select("img")


def _foreign_holder(holder: str, child: Node, *, breakout: bool) -> Document:
    document = parse(f"<math><{holder}></{holder}></math>")
    math = document.select("math")[0]
    if breakout:
        math.children[0].insert_before(Element("ul"))
    math.select(holder)[0].append(child)
    return document


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda math: math.inner_html, id="inner"),
        pytest.param(lambda math: math.children[1].serialize(), id="outer"),
    ],
)
@pytest.mark.parametrize(
    "insert",
    [
        pytest.param(Element.set_inner_html, id="set_inner_html"),
        pytest.param(lambda div, markup: div.insert_adjacent_html("beforeend", markup), id="insert_adjacent_html"),
    ],
)
def test_comment_in_foreign_element_read_as_text_inserted_elsewhere(
    write: Callable[[Element], str], insert: Callable[[Element, str], None]
) -> None:
    math = _foreign_holder("style", Comment(_LEAK.replace("svg", "style")), breakout=True).select("math")[0]
    div = parse("<div></div>").select("div")[0]
    insert(div, write(math))
    assert not div.select("img")


def test_comment_in_foreign_element_read_as_foreign_stays_literal() -> None:
    data = _LEAK.replace("svg", "style")
    reparsed = parse(_foreign_holder("style", Comment(data), breakout=False).serialize())
    assert [node.data for node in reparsed.select("style")[0].children if isinstance(node, Comment)] == [data]


@pytest.mark.parametrize("holder", ["textarea", "noembed"])
@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda: [Element("i", {"title": "a"}, [Text("x > y")])], id="markup"),
        pytest.param(lambda: [Text("x > y"), Element("i")], id="text-beside-markup"),
    ],
)
def test_content_of_foreign_element_read_as_text_minifies_to_the_same_text(
    holder: str, make: Callable[[], list[Node]]
) -> None:
    first, *rest = make()
    document = _foreign_holder(holder, first, breakout=True)
    document.select(holder)[0].extend(rest)
    expected = [element.text for element in parse(document.serialize()).select(holder)]
    minified = document.serialize(Html(layout=Minify()))
    assert [element.text for element in parse(minified).select(holder)] == expected


def test_own_text_of_foreign_element_read_as_rcdata_minifies_like_html_namesake() -> None:
    foreign = _foreign_holder("title", Text("\tx  y"), breakout=True)
    foreign.select("title")[0].append(Element("i"))
    html = parse("<div></div>")
    html.select("div")[0].append(Element("title", children=[Text("\tx  y"), Element("i")]))
    texts = [
        [element.text for element in parse(document.serialize(Html(layout=Minify()))).select("title")]
        for document in (foreign, html)
    ]
    assert texts[0] == texts[1] == [" x y<i></i>"]


@pytest.mark.parametrize("write", _WRITERS)
@pytest.mark.parametrize("closer", ["p", "li", "nobr"])
@pytest.mark.parametrize(
    ("page", "point", "inner"),
    [
        pytest.param("<math><mi></mi></math>", "mi", "svg", id="mi"),
        pytest.param(
            '<math><annotation-xml encoding="text/html"></annotation-xml></math>',
            "annotation-xml",
            "svg",
            id="annotation-xml",
        ),
        pytest.param("<svg><desc></desc></svg>", "desc", "math", id="desc"),
        pytest.param("<svg><foreignObject></foreignObject></svg>", "foreignObject", "math", id="foreignObject"),
    ],
)
def test_end_tag_closes_integration_point_a_start_tag_exposed(
    write: Callable[[Document], str], page: str, point: str, inner: str, closer: str
) -> None:
    # the inner closer closes the outer one, so the end tag of the foreign element the breakout popped closes the
    # integration point of its name, and the style after it reads as foreign content
    document = parse(page)
    namesake = parse(f"<{inner}><{point}></{point}></{inner}>").select(inner)[0]
    namesake.select(point)[0].append(Element(closer))
    document.select(point)[0].append(Element(closer, children=[namesake, _style()]))
    _reads_back(write(document), exact=False)


@pytest.mark.parametrize("write", _WRITERS)
def test_formatting_tag_breaking_out_to_html_parent_keeps_raw_text_literal(write: Callable[[Document], str]) -> None:
    # the inner nobr breaks out of the svg to the outer one, below which no integration point lies for an end tag to
    # close, so the style after it reads as HTML raw text
    document = parse("<nobr></nobr>")
    svg = parse("<svg></svg>").select("svg")[0]
    svg.append(Element("nobr"))
    svg.append(_style())
    document.select("nobr")[0].append(svg)
    _reads_back(write(document), exact=True)
