from __future__ import annotations

import copy
import pickle  # ruff:ignore[suspicious-pickle-import]  # round trips of our own trees
from functools import partial
from typing import TYPE_CHECKING, Final

import pytest

from turbohtml import Canonical, Document, Element, Html, HTMLParseError, Range, parse, parse_xml
from turbohtml.build import ElementMaker
from turbohtml.transform import Transform

if TYPE_CHECKING:
    from collections.abc import Callable

    from work_steps import WorkSteps

    from turbohtml import Node


def test_xml_element_in_html_tree_folds_its_names() -> None:
    body = _into_html('<root><Item-1 Attr="1" X-1="2" d-9Q="3" low="4"/></root>')
    assert body.html == '<body><item-1 attr="1" x-1="2" d-9q="3" low="4"></item-1></body>'


def _into_html(xml: str) -> Element:
    body = parse("<body></body>").select_one("body")
    assert body is not None
    for child in list(_xml_root(xml).children):
        body.append(child)
    return body


def _xml_root(xml: str) -> Element:
    root = parse_xml(xml).root
    assert root is not None
    return root


def test_xml_subtree_in_html_tree_folds_every_element() -> None:
    body = _into_html("<root><Item><A><B/></A><C/></Item></root>")
    assert body.html == "<body><item><a><b></b></a><c></c></item></body>"


def test_xml_element_into_html_by_range_insert_folds_its_names() -> None:
    body = parse("<body></body>").select_one("body")
    assert body is not None
    Range(body).insert_node(_xml_root("<r><Item Attr='1'/></r>").children[0])
    assert body.html == '<body><item attr="1"></item></body>'


def test_xml_element_in_html_tree_attrs_resolve() -> None:
    item = _into_html('<root><Item Attr="1"/></root>').children[0]
    assert isinstance(item, Element)
    assert dict(item.attrs) == {"attr": "1"}


def test_xml_element_in_html_tree_keeps_the_first_folded_attribute() -> None:
    body = _into_html('<root><i Attr="1" attr="2"/></root>')
    assert body.html == '<body><i attr="1"></i></body>'


@pytest.mark.parametrize(
    "count", [pytest.param(31, id="scanned"), pytest.param(32, id="sorted"), pytest.param(200, id="sorted-long")]
)
def test_xml_element_in_html_tree_keeps_the_first_of_many_folded_attributes(count: int) -> None:
    # of every three names, one arrives in upper case before its lower-case spelling, one after it, and one alone
    spellings = [("N{}", "n{}"), ("n{}", "N{}"), ("n{}",)]
    names = [spelling.format(index) for index in range(count // 2) for spelling in spellings[index % 3]]
    names += [f"pad{index}" for index in range(count - len(names))]
    attributes = " ".join(f'{name}="{name}"' for name in names)
    item = _into_html(f"<root><i {attributes}/></root>").children[0]
    assert isinstance(item, Element)
    expected: dict[str, str] = {}
    for name in names:
        expected.setdefault(name.lower(), name)
    assert list(item.attrs.items()) == list(expected.items())


def test_xml_element_with_many_attributes_moves_into_html_tree_in_linear_steps(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(_append_wide, (2000, 8000))


def _append_wide(count: int) -> Callable[[], object]:
    body = parse("<body></body>").select_one("body")
    assert body is not None
    attributes = " ".join(f'data-{index}="1"' for index in range(count))
    return partial(body.append, _xml_root(f"<root><i {attributes}/></root>").children[0])


def test_xml_element_in_html_tree_takes_the_html_atom() -> None:
    body = _into_html('<root><P Class="a b">t</P></root>')
    assert [paragraph.html for paragraph in body.select("p.a")] == ['<p class="a b">t</p>']


@pytest.mark.parametrize(
    "name",
    [pytest.param("x" * 70, id="long-name"), pytest.param("café", id="non-ascii-name")],
)
def test_xml_element_in_html_tree_with_an_unknown_name(name: str) -> None:
    assert _into_html(f"<root><{name}/></root>").html == f"<body><{name}></{name}></body>"


def test_html_script_in_xml_tree_escapes_its_text() -> None:
    script = parse("<script>a<b</script>").select_one("script")
    assert script is not None
    root = _xml_root("<r/>")
    root.append(script)
    assert root.html == "<r><script>a&lt;b</script></r>"


def _second_tree_by_append(first: Element) -> list[Node]:
    return [first.children[1]]


def _second_tree_by_range_clone(first: Element) -> list[Node]:
    selection = Range(first)
    text = first.children[0].children[0]
    bold = first.children[1].children[0]
    assert isinstance(bold, Element)
    selection.set_start(text, 0)
    selection.set_end(bold.children[0], 1)
    return list(selection.clone_contents().children)


@pytest.mark.parametrize(
    ("transfer", "expected"),
    [
        pytest.param(_second_tree_by_append, '<s xmlns:h="urn:s"><p><b>xy</b></p></s>', id="append"),
        pytest.param(_second_tree_by_range_clone, '<s xmlns:h="urn:s"><t>a</t><p><b>x</b></p></s>', id="range-clone"),
    ],
)
def test_html_element_declares_nothing_in_a_second_xml_tree(
    transfer: Callable[[Element], list[Node]], expected: str
) -> None:
    # an element an HTML parse made keeps its xmlns attributes ones that declare nothing when copied on into another
    # XML tree
    first = _xml_root("<r><t>a</t></r>")
    moved = parse('<p xmlns:h="urn:p"><b>xy</b></p>').select_one("p")
    assert moved is not None
    first.append(moved)
    second = parse_xml('<s xmlns:h="urn:s"/>')
    assert second.root is not None
    for node in transfer(first):
        second.root.append(node)
    assert second.serialize(Html(xml=True)) == expected
    assert second.xpath("count(//p/namespace::*[. = 'urn:p'])") == 0


def test_xml_set_inner_html_parses_as_xml() -> None:
    child = _xml_child()
    child.set_inner_html('<p:x y="1">t &amp; u</p:x><Z/>')
    assert child.html == '<c><p:x y="1">t &amp; u</p:x><Z></Z></c>'


def _xml_child() -> Element:
    child = _xml_root(
        '<r xmlns="urn:a" xmlns:p="urn:&quot;b&lt;" a="0" xmlnsq="1" xmlnsqq="2" attr5="3"><c/></r>'
    ).children[0]
    assert isinstance(child, Element)
    return child


def test_xml_set_inner_html_under_a_redeclared_namespace() -> None:
    child = _xml_root('<r xmlns:p="urn:a"><c xmlns:p="urn:c"/></r>').children[0]
    assert isinstance(child, Element)
    child.set_inner_html("<p:x/>")
    assert child.html == '<c xmlns:p="urn:c"><p:x></p:x></c>'


def test_xml_set_inner_html_on_a_detached_element() -> None:
    child = _xml_child().extract()
    child.set_inner_html("<Mixed/>")
    assert child.html == "<c><Mixed></Mixed></c>"


def test_xml_set_inner_html_undeclared_prefix_is_rejected() -> None:
    with pytest.raises(HTMLParseError):
        _xml_child().extract().set_inner_html("<p:x/>")


def test_xml_set_inner_html_under_an_html_element_takes_none_of_its_xmlns_attributes() -> None:
    # the HTML parser fixed the namespaces of the element it made, so its xmlns:p attribute declares nothing in the XML
    # tree it moved into
    root = _xml_root('<r xmlns:p="urn:r"/>')
    moved = parse('<div xmlns:p="urn:p" xmlns="urn:d"></div>').select_one("div")
    assert moved is not None
    root.append(moved)
    inner = root.children[0]
    assert isinstance(inner, Element)
    inner.set_inner_html("<p:x/><y/>")
    assert root.xpath("namespace-uri(//*[local-name() = 'x'])") == "urn:r"
    assert root.xpath("concat('[', namespace-uri(//*[local-name() = 'y']), ']')") == "[]"


def test_xml_set_inner_html_keeps_case() -> None:
    child = _xml_child()
    child.set_inner_html("<Mixed/>")
    assert child.children[0].html == "<Mixed></Mixed>"


@pytest.mark.parametrize(
    ("markup", "message"),
    [
        pytest.param("<a>&nbsp;</a>", "xml-undefined-entity at line 1, column 3", id="html-entity"),
        pytest.param("<a></b>", "xml-mismatched-tag at line 1, column 5", id="mismatched-tag"),
        pytest.param("x\n<a></b>", "xml-mismatched-tag at line 2, column 5", id="second-line"),
    ],
)
def test_xml_set_inner_html_rejects_ill_formed_markup(markup: str, message: str) -> None:
    with pytest.raises(HTMLParseError, match=message):
        _xml_child().set_inner_html(markup)


def test_xml_set_inner_html_error_leaves_the_children() -> None:
    child = _xml_child()
    child.set_inner_html("<kept/>")
    with pytest.raises(HTMLParseError):
        child.set_inner_html("<a>")
    assert child.html == "<c><kept></kept></c>"


def test_xml_insert_adjacent_html_parses_as_xml() -> None:
    child = _xml_child()
    child.insert_adjacent_html("afterend", "<K/>")
    parent = child.parent
    assert isinstance(parent, Element)
    assert [node.html for node in parent.children] == ["<c></c>", "<K></K>"]


def test_fragment_resolves_prefixes_on_context_and_attributes() -> None:
    child = _xml_root('<r xmlns:p="urn:p" xmlns:é="urn:e"><p:c/></r>').children[0]
    assert isinstance(child, Element)
    child.set_inner_html('<x é:a="v">: 3:4</x>')
    assert child.html == '<p:c><x é:a="v">: 3:4</x></p:c>'


def test_fragment_skips_unused_namespace_declarations(work_steps: WorkSteps) -> None:
    def insert(size: int) -> Callable[[], object]:
        attrs = "".join(f' xmlns:n{i}="u"' for i in range(size))
        links = _xml_root(f"<svg{attrs}>{'<a/>' * size}</svg>").select("a")
        return lambda: [link.insert_adjacent_html("afterbegin", "<title>x</title>") for link in links]

    work_steps.assert_linear(insert, (100, 400))


@pytest.mark.parametrize(
    ("xml", "markup", "expected"),
    [
        pytest.param(
            '<r a="0" attr5="1" xmlnsq="2" xmlnsqq="3" xmlns:p="urn:outer" xmlns:z="urn:z">'
            '<s xmlns:p="urn:inner"><c/></s></r>',
            "<p:x>q: w: v: u: t:</p:x>",
            "<c><p:x>q: w: v: u: t:</p:x></c>",
            id="scanned-ancestor",
        ),
        pytest.param(
            '<r xmlns:q="urn:q" xmlns:p="urn:outer" a="1" b="2" c="3"><s xmlns:p="urn:inner"><c/></s></r>',
            "<p:x/><q:y/>",
            "<c><p:x></p:x><q:y></q:y></c>",
            id="looked-up-ancestor",
        ),
        pytest.param(
            '<r xmlns:q="urn:q"><s xmlns="urn:default" xmlns:p="urn:p"><c/></s></r>',
            "<p:x/><y/>",
            "<c><p:x></p:x><y></y></c>",
            id="resolved-before-root",
        ),
    ],
)
def test_fragment_resolves_prefixes_declared_on_ancestors(xml: str, markup: str, expected: str) -> None:
    context = _xml_root(xml).select_one("c")
    assert context is not None
    context.set_inner_html(markup)
    assert context.html == expected


def test_fragment_prefix_lookup_scales_with_depth_and_markup(work_steps: WorkSteps) -> None:
    def insert(size: int) -> Callable[[], object]:
        leaf = _xml_root(f"<r>{'<e>' * size}<t/>{'</e>' * size}</r>").select_one("t")
        assert leaf is not None
        markup = " ".join(f"w{index}:" for index in range(size))
        return lambda: leaf.set_inner_html(markup)

    work_steps.assert_linear(insert, (100, 400))


def _built_by_element() -> Element:
    return Element("p:a", {"xmlns:p": "urn:p", "p:k": "v"}, children=[Element("p:b")])


def _built_by_maker() -> Element:
    make = ElementMaker()
    return make("p:a", {"xmlns:p": "urn:p", "p:k": "v"}, make("p:b"))


_BUILDS: Final[tuple[pytest.ParameterSet, ...]] = (
    pytest.param(_built_by_element, id="element"),
    pytest.param(_built_by_maker, id="element-maker"),
)
_DECLARED: Final[str] = '<p:a xmlns:p="urn:p" p:k="v"><p:b/></p:a>'


def _html_body_holding(element: Element) -> Element:
    body = parse('<p xmlns:p="urn:h">t</p>').select_one("body")
    assert body is not None
    body.append(element)
    return body


def _xml_tree_holding(nodes: list[Node]) -> Document:
    document = parse_xml("<r/>")
    assert document.root is not None
    for node in nodes:
        document.root.append(node)
    return document


@pytest.mark.parametrize("build", _BUILDS)
def test_built_element_declares_in_an_xml_tree(build: Callable[[], Element]) -> None:
    # unlike an element an HTML parse made, a built one takes its xmlns:p attribute for a declaration in an XML tree
    document = _xml_tree_holding([build()])
    root = document.root
    assert root is not None
    assert root.inner_xml == _DECLARED
    copy_sheet = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="xml" omit-xml-declaration="yes"/>'
        '<xsl:template match="/"><xsl:copy-of select="/"/></xsl:template></xsl:stylesheet>'
    )
    assert document.serialize(Html(xml=True)) == Transform(copy_sheet)(document) == f"<r>{_DECLARED}</r>"
    canonical = b'<r><p:a xmlns:p="urn:p" p:k="v"><p:b></p:b></p:a></r>'
    assert document.canonicalize() == document.canonicalize(Canonical(exclusive=True)) == canonical
    assert parse_xml(f"<r>{root.inner_xml}</r>").xpath("namespace-uri(/r/*)") == "urn:p"
    # XPath reads the declaration as the writers do, though nothing parsed into the tree declared a namespace
    assert root.xpath("concat(name(*/@*), '|', namespace-uri(*/@*), '|', namespace-uri(*))") == "p:k|urn:p|urn:p"
    assert root.xpath("count(p:a/p:b)", namespaces={"p": "urn:p"}) == 1


@pytest.mark.parametrize("build", _BUILDS)
def test_built_element_declares_in_an_xml_tree_after_an_html_document(build: Callable[[], Element]) -> None:
    # the element an HTML parse made beside it still declares nothing
    document = _xml_tree_holding(list(_html_body_holding(build()).children))
    assert document.serialize(Html(xml=True)) == f"<r><p>t</p>{_DECLARED}</r>"
    assert document.canonicalize() == b'<r><p>t</p><p:a xmlns:p="urn:p" p:k="v"><p:b></p:b></p:a></r>'


def _in_xml_tree(element: Element) -> Element:
    _xml_tree_holding([element])
    return element


def _in_html_body(element: Element) -> Element:
    _html_body_holding(element)
    return element


@pytest.mark.parametrize("clone", [pytest.param(copy.copy, id="copy"), pytest.param(copy.deepcopy, id="deepcopy")])
@pytest.mark.parametrize(
    "home",
    [
        pytest.param(lambda element: element, id="detached"),
        pytest.param(_in_xml_tree, id="xml-tree"),
        pytest.param(_in_html_body, id="html-tree"),
    ],
)
@pytest.mark.parametrize("build", _BUILDS)
def test_clone_of_a_built_element_declares_in_an_xml_tree(
    build: Callable[[], Element], home: Callable[[Element], Element], clone: Callable[[Element], Element]
) -> None:
    assert _xml_tree_holding([clone(home(build()))]).serialize(Html(xml=True)) == f"<r>{_DECLARED}</r>"


@pytest.mark.parametrize("build", _BUILDS)
def test_pickled_html_document_keeps_which_elements_were_built(build: Callable[[], Element]) -> None:
    page = parse('<p xmlns:p="urn:h">t</p>')
    held = page.select_one("body")
    assert held is not None
    held.append(build())
    clone = _roundtrip(page)
    assert clone.equals(page)
    body = clone.select_one("body")
    assert body is not None
    assert _xml_tree_holding(list(body.children)).serialize(Html(xml=True)) == f"<r><p>t</p>{_DECLARED}</r>"


def _roundtrip(document: Document) -> Document:
    return pickle.loads(pickle.dumps(document))  # ruff:ignore[suspicious-pickle-usage]  # our own trusted payload


@pytest.mark.parametrize("build", _BUILDS)
def test_pickled_xml_document_keeps_which_elements_an_html_parse_made(build: Callable[[], Element]) -> None:
    made = parse('<p xmlns:p="urn:h"><p:c>t</p:c></p>').select_one("p")
    assert made is not None
    document = _xml_tree_holding([made, build()])
    clone = _roundtrip(document)
    assert clone.equals(document)
    assert clone.serialize(Html(xml=True)) == document.serialize(Html(xml=True)) == f"<r><p>t</p>{_DECLARED}</r>"


@pytest.mark.parametrize(
    "root",
    [
        pytest.param("<r/>", id="no-declaration"),
        pytest.param('<r xmlns:a="urn:a" xmlns:xml="http://www.w3.org/XML/1998/namespace"/>', id="prefix-bound"),
    ],
)
@pytest.mark.parametrize(
    ("markup", "names"),
    [
        pytest.param(
            '<div a:b="1" xml:lang="en" c:d:e="3"></div>',
            ["a:b||a:b", "xml:lang||xml:lang", "c:d:e||c:d:e"],
            id="html-element",
        ),
        pytest.param(
            '<svg a:b="1" xml:lang="en" xlink:href="u"></svg>',
            [
                "a:b||a:b",
                "lang|http://www.w3.org/XML/1998/namespace|xml:lang",
                "href|http://www.w3.org/1999/xlink|xlink:href",
            ],
            id="svg-element",
        ),
    ],
)
def test_attribute_of_an_html_parsed_element_keeps_its_name_in_an_xml_tree(
    root: str, markup: str, names: list[str]
) -> None:
    # HTML gives such an attribute its whole name, colon and all, in no namespace, save the ones adjust foreign
    # attributes puts in the XML namespace or XLink
    document = parse_xml(root)
    assert document.root is not None
    document.root.append(_html_body_holding_markup(markup).children[0])
    parts = "concat(local-name({0}), '|', namespace-uri({0}), '|', name({0}))"
    assert [document.xpath(parts.format(f"/r/*/@*[{index}]")) for index in (1, 2, 3)] == names
    assert document.xpath("count(/r/*/@b)") == 0
    sheet = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:a="urn:a">'
        '<xsl:output method="text"/><xsl:template match="/"><xsl:apply-templates select="//@*"/></xsl:template>'
        '<xsl:template match="@b|@a:b">bound </xsl:template><xsl:template match="@*">'
        '<xsl:value-of select="local-name()"/><xsl:text> </xsl:text></xsl:template></xsl:stylesheet>'
    )
    assert Transform(sheet)(document) == "".join(f"{name.split('|')[0]} " for name in names)


def _html_body_holding_markup(markup: str) -> Element:
    body = parse(markup).select_one("body")
    assert body is not None
    return body


@pytest.mark.parametrize(
    ("markup", "written", "uri", "local_names"),
    [
        pytest.param(
            '<div xlink:foo="v" p:k="w" xml:lang="en"><p:a>t</p:a></div>',
            "<div>t</div>",
            "",
            "r,div,xlink:foo,p:k,xml:lang,p:a,",
            id="html-element",
        ),
        pytest.param(
            '<svg xlink:foo="v" p:k="w" xml:space="preserve"><p:a>t</p:a></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" xml:space="preserve">t</svg>',
            "http://www.w3.org/2000/svg",
            "r,svg,xlink:foo,p:k,space,p:a,",
            id="svg-element",
        ),
    ],
)
def test_prefixed_name_of_an_html_parsed_element_binds_nothing_in_an_xml_tree(
    markup: str, written: str, uri: str, local_names: str
) -> None:
    # HTML binds no prefix: a colon the parser does not adjust is part of the local name, which XML cannot write, so no
    # declaration of the XML tree it moves into gets to bind it
    document = parse_xml('<r xmlns:p="urn:p" xmlns:xlink="urn:o"/>')
    assert document.root is not None
    document.root.append(_html_body_holding_markup(markup).children[0])
    expected = f'<r xmlns:p="urn:p" xmlns:xlink="urn:o">{written}</r>'
    assert document.serialize(Html(xml=True)) == expected
    assert document.canonicalize() == expected.encode()
    assert document.xpath("concat(local-name(/r/*/*), '|', namespace-uri(/r/*/*))") == f"p:a|{uri}"
    namespaces = {"p": "urn:p", "xlink": "urn:o"}
    assert document.xpath("count(//p:a | //@p:k | //@xlink:foo)", namespaces=namespaces) == 0
    head = '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:p="urn:p">'
    copy_of = '<xsl:template match="/"><xsl:copy-of select="/"/></xsl:template>'
    identity = (
        '<xsl:template match="@*|node()"><xsl:copy><xsl:apply-templates select="@*|node()"/></xsl:copy></xsl:template>'
    )
    # the xml method is either settled by the first element written or stated up front
    outputs = ('<xsl:output omit-xml-declaration="yes"/>', '<xsl:output method="xml" omit-xml-declaration="yes"/>')
    copies = [
        Transform(parse_xml(f"{head}{output}{body}</xsl:stylesheet>"))(document)
        for output in outputs
        for body in (copy_of, identity)
    ]
    assert [_reordered(copied) for copied in copies] == [expected] * 4
    held = '<xsl:template match="/"><w><xsl:copy-of select="/r/*/*"/></w></xsl:template>'
    assert Transform(parse_xml(f"{head}{outputs[1]}{held}</xsl:stylesheet>"))(document) == '<w xmlns:p="urn:p">t</w>'
    names = (
        '<xsl:output method="text"/><xsl:template match="/"><xsl:for-each select="//*|//@*">'
        '<xsl:value-of select="local-name()"/>,</xsl:for-each>|<xsl:value-of select="count(//p:a|//@p:k)"/>'
        "</xsl:template>"
    )
    assert Transform(parse_xml(f"{head}{names}</xsl:stylesheet>"))(document) == f"{local_names}|0"


def _reordered(markup: str) -> str:
    return parse_xml(markup).canonicalize().decode()


def test_pickled_html_document_keeps_an_html_parsed_prefix_unbound() -> None:
    page = parse('<p:a q:k="v">t</p:a>')
    body = page.select_one("body")
    assert body is not None
    body.append(Element("p:b", {"q:k": "w"}))
    clone_body = _roundtrip(page).select_one("body")
    assert clone_body is not None
    document = parse_xml('<r xmlns:p="urn:p" xmlns:q="urn:q"/>')
    assert document.root is not None
    for node in list(clone_body.children):
        document.root.append(node)
    assert document.serialize(Html(xml=True)) == '<r xmlns:p="urn:p" xmlns:q="urn:q">t<p:b q:k="w"/></r>'


def test_xml_element_moved_through_an_html_tree_declares_back_in_an_xml_tree() -> None:
    body = _html_body_holding(_xml_root('<p:a xmlns:p="urn:p" p:k="v"><p:b/></p:a>'))
    document = _xml_tree_holding([body.children[-1]])
    expected = '<r><p:a xmlns:p="urn:p" p:k="v"><p:b/></p:a></r>'
    assert document.serialize(Html(xml=True)) == expected
    assert document.xpath("count(/r/p:a/p:b)", namespaces={"p": "urn:p"}) == 1
