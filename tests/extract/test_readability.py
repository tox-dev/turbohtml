from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

    from work_steps import WorkSteps

import pytest

from turbohtml import Article, Document, Element, Text, parse, parse_fragment

# A prose paragraph: >100 chars so the length bonus saturates, with commas that
# each add a clause point, the signal that marks it as real content.
_PROSE: Final[str] = (
    "A comet is an icy small body that, when it passes close to the Sun, warms up, "
    "begins to release gases, and forms a glowing coma, a thin atmosphere, around it."
)
# A shorter prose paragraph (>25 chars, <100) so the length bonus stays below the cap.
_SHORT_PROSE: Final[str] = "The tail points away from the Sun."

# A very long paragraph (>300 chars) so the length bonus saturates at the cap.
_LONG_PROSE: Final[str] = f"{_PROSE} {_PROSE} {_PROSE}"

# The minimal content body the article() metadata cases hang their head/body fixtures off.
_BODY: Final[str] = f"<article class=post><p>{_PROSE}</p></article>"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(
            f"<nav><a href='/'>Home</a></nav><article class=post><p>{_PROSE}</p></article>"
            f"<footer><p>Copyright notice, all rights reserved here.</p></footer>",
            "article",
            id="article-beats-nav-and-footer",
        ),
        pytest.param(
            f"<div id=main-content><p>{_PROSE}</p><p>{_PROSE}</p></div><div class=sidebar><p>{_PROSE}</p></div>",
            "div",
            id="content-id-beats-sidebar-class",
        ),
        pytest.param(
            f"<main><div class=entry><p>{_PROSE}</p></div></main>",
            "div",
            id="positive-inner-div-wins",
        ),
    ],
)
def test_main_content_selects_article(html: str, expected: str) -> None:
    assert main_tag(html) == expected


def main_tag(html: str) -> str | None:
    found = parse(html).main_content()
    return None if found is None else found.tag


def test_main_content_returns_element() -> None:
    found = parse(f"<article class=post><p>{_PROSE}</p></article>").main_content()
    assert isinstance(found, Element)
    assert found.attrs["class"] == ["post"]


def test_main_text_renders_the_winner() -> None:
    text = parse(
        f"<nav><a href='/'>Home</a></nav><article class=post><h1>Comets</h1><p>{_PROSE}</p></article>"
    ).main_text()
    assert text.startswith("Comets")
    assert "A comet is an icy" in text
    assert "Home" not in text


def test_main_text_collapses_carriage_return_runs() -> None:
    # &#13; injects a real U+000D past the CR->LF preprocessor fold; CR is HTML
    # whitespace, so read_normalize must fold it into a single space, not keep it.
    text = parse(f"<article class=post><p>{_PROSE}&#13;&#13;tail of the article body here.</p></article>").main_text()
    assert "\r" not in text
    assert "around it. tail of the article body here." in text


@pytest.mark.parametrize(
    "html",
    [
        pytest.param("", id="empty"),
        pytest.param("<nav><a href='/'>Home</a></nav>", id="navigation-only"),
        pytest.param("<p>Too short.</p><p>Also brief.</p>", id="only-short-paragraphs"),
        pytest.param(f"<div class=comment><p>{_PROSE}</p></div>", id="unlikely-subtree-skipped"),
    ],
)
def test_no_main_content(html: str) -> None:
    doc = parse(html)
    assert doc.main_content() is None
    assert not doc.main_text()


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        pytest.param(
            f"<div class='comment main'><p>{_PROSE}</p></div>", "div", id="unlikely-subtree-rescued-by-maybe-hint"
        ),
        pytest.param(f"<div class=ARTICLE><p>{_PROSE}</p></div>", "div", id="uppercase-positive-class-matches"),
        pytest.param(f"<div id=story><p>{_PROSE}</p></div>", "div", id="match-by-id-when-no-class"),
        pytest.param(f"<div class id=post><p>{_PROSE}</p></div>", "div", id="valueless-class-attribute-is-ignored"),
        pytest.param(
            f"<article class=post><p>{_SHORT_PROSE}</p><p>{_SHORT_PROSE}</p></article>",
            "article",
            id="short-prose-scores-without-length-bonus",
        ),
        pytest.param(
            f"<article class=post><p>{_LONG_PROSE}</p></article>",
            "article",
            id="very-long-paragraph-saturates-the-length-bonus",
        ),
    ],
)
def test_main_tag_is_chosen(markup: str, expected: str) -> None:
    assert main_tag(markup) == expected


def test_negative_class_loses_to_neutral_container() -> None:
    html = f"<section><p>{_PROSE}</p><p>{_PROSE}</p></section><div class=widget><p>{_PROSE}</p><p>{_PROSE}</p></div>"
    assert main_tag(html) == "section"


def test_grandparent_is_none_for_direct_paragraph_parent() -> None:
    div = parse(f"<div><p>{_PROSE}</p></div>").find("div")
    assert isinstance(div, Element)
    found = div.main_content()
    assert isinstance(found, Element)
    assert found.tag == "div"


def test_score_propagates_to_grandparent() -> None:
    found = parse(f"<main><article><p>{_PROSE}</p></article></main>").main_content()
    assert isinstance(found, Element)
    assert found.tag == "article"


@pytest.mark.parametrize(
    "wrapper",
    [
        pytest.param("blockquote", id="blockquote-plus-three"),
        pytest.param("li", id="li-minus-three"),
        pytest.param("form", id="form-minus-three"),
    ],
)
def test_tag_weight_containers_still_win_with_strong_prose(wrapper: str) -> None:
    html = f"<{wrapper}><p>{_PROSE}</p><p>{_PROSE}</p></{wrapper}>"
    assert main_tag(html) == wrapper


def test_table_cell_paragraph_scores() -> None:
    # A <td> is itself a paragraph tag, so its combined text rolls up to the <tr>,
    # which outscores the cell; the cell is still seeded as a candidate (tag weight +3).
    html = f"<table><tr><td><p>{_PROSE}</p><p>{_PROSE}</p></td></tr></table>"
    assert main_tag(html) == "tr"


def test_heading_cell_negative_weight_can_still_win() -> None:
    html = f"<table><tr><th><p>{_PROSE}</p><p>{_PROSE}</p></th></tr></table>"
    assert main_tag(html) == "th"


def test_high_link_density_candidate_is_discounted_to_nothing() -> None:
    long_link = "Read the full story, the complete report, and the appendix, all linked over here now"
    assert parse(f"<div><p><a href='/x'>{long_link}</a></p></div>").main_content() is None


def test_link_text_lowers_but_does_not_eliminate_prose() -> None:
    html = f"<article class=post><p>{_PROSE} <a href='/u'>see more</a></p><p>{_PROSE}</p></article>"
    assert main_tag(html) == "article"


def test_foreign_namespace_subtree_is_skipped() -> None:
    html = (
        "<svg><text>vector caption text goes here in the drawing</text></svg>"
        f"<article class=post><p>{_PROSE}</p></article>"
    )
    assert main_tag(html) == "article"


def test_embedded_skip_tags_do_not_count_as_text() -> None:
    html = (
        "<article class=post><p>Real prose, with a clause, sits beside noise here, plenty of words to count."
        "<script>var junk = 1;</script><svg><text>vector</text></svg></p></article>"
    )
    found = parse(html).main_content()
    assert isinstance(found, Element)
    assert "var junk" not in found.main_text()


def test_comment_and_nested_anchor_markup_inside_prose() -> None:
    html = (
        f"<article class=post><p>{_PROSE}<!--editor note--> and a link "
        f"<a href='/u'>to the <b>full</b> report here, with details</a></p><p>{_PROSE}</p></article>"
    )
    found = parse(html).main_content()
    assert isinstance(found, Element)
    assert found.tag == "article"
    assert "editor note" not in found.main_text()


def test_empty_text_node_counts_as_zero_length() -> None:
    article = Element("article", {"class": "post"})
    paragraph = Element("p")
    paragraph.append(Text(_PROSE))
    paragraph.append(Text(""))
    article.append(paragraph)
    found = article.main_content()
    assert isinstance(found, Element)
    assert found.tag == "article"


def test_short_paragraph_below_threshold_is_noise() -> None:
    html = f"<div class=post><p>tiny</p></div><div class=entry><p>{_PROSE}</p><p>{_PROSE}</p></div>"
    found = parse(html).main_content()
    assert isinstance(found, Element)
    assert found.attrs["class"] == ["entry"]


def test_many_candidates_grow_the_array() -> None:
    sections = "".join(f"<section><div class=entry><p>{_PROSE}</p></div></section>" for _ in range(8))
    found = parse(f"<body>{sections}</body>").main_content()
    assert isinstance(found, Element)
    assert found.tag in {"div", "section"}


def test_methods_exist_on_document_and_element() -> None:
    doc = parse(f"<article class=post><p>{_PROSE}</p></article>")
    assert isinstance(doc, Document)
    body = doc.find("body")
    assert isinstance(body, Element)
    assert body.main_content() is not None


def test_shadow_paragraph_scores_its_element_parent() -> None:
    root = Element("div").attach_shadow()
    root.set_inner_html(f"<section><p>{_PROSE}</p></section>")
    found = root.main_content()
    assert isinstance(found, Element)
    assert found.tag == "section"


def test_div_list_body_without_paragraphs_falls_back_to_article() -> None:
    # #385: an <article> whose text lives in div/ul/li with no scoring <p> must not
    # extract to empty; the semantic-container fallback surfaces the <article>.
    html = f"<html lang=de><body><main><article><h1>Test</h1>{list_body(12)}</article></main></body></html>"
    found = parse(html).main_content()
    assert isinstance(found, Element)
    assert found.tag == "article"
    assert "empfehlenswert" in found.text


def list_body(items: int) -> str:
    # A div/list-structured body that holds no <p>/<td>/<pre> to score: the visible text
    # lives in <li>, the shape the semantic-container fallback has to rescue.
    list_item: str = "<li><strong>Elf Modelle sind empfehlenswert in punkto Sicherheit.</strong></li>"
    return f"<div class=text><ul>{list_item * items}</ul></div>"


def test_semantic_fallback_ignores_a_thin_container() -> None:
    # A container below the visible-text floor is not a body; extraction stays empty.
    assert parse("<article><ul><li>tiny</li></ul></article>").main_content() is None


def test_semantic_fallback_uses_main_when_no_article() -> None:
    found = parse(f"<body><main>{list_body(12)}</main></body>").main_content()
    assert isinstance(found, Element)
    assert found.tag == "main"


def test_semantic_fallback_prefers_the_richest_article() -> None:
    # Two paragraph-less articles both clear the floor; the one with more text wins,
    # and <article> is preferred over the enclosing structure.
    found = parse(f"<body><article>{list_body(12)}</article><article>{list_body(5)}</article></body>").main_content()
    assert isinstance(found, Element)
    assert len(found.find_all("li")) == 12


def test_body_class_with_unlikely_substring_is_not_stripped() -> None:
    # #399: a body-level state class carrying an unlikely substring (has-localnav)
    # must not zero the whole page; the multi-paragraph body still extracts.
    body = f'<div class="content__article-body">{f"<p>{_PROSE}</p>" * 4}</div>'
    found = parse(f'<html><body class="has-localnav">{body}</body></html>').main_content()
    assert isinstance(found, Element)
    assert found.tag == "div"
    assert found.attrs["class"] == ["content__article-body"]


def test_landmark_only_body_is_rescued_on_retry() -> None:
    # #411: a body living solely inside a <footer> must not be discarded; the retry
    # keeps landmarks so the footer's paragraphs score.
    found = parse(f"<body><footer class=content>{f'<p>{_PROSE}</p>' * 4}</footer></body>").main_content()
    assert isinstance(found, Element)
    assert found.tag == "footer"
    assert "A comet is an icy" in found.text


#
# article() reuses the content scoring above and adds the page-metadata record.
# The per-field precedence cases below share the BODY content fixture so each one
# isolates exactly the head/body markup that feeds one field.


def test_article_returns_article_record() -> None:
    art = parse(f"<html lang=en><body>{_BODY}</body></html>").article()
    assert isinstance(art, Article)
    assert isinstance(art.element, Element)
    assert art.element.tag == "article"
    assert "A comet is an icy" in art.text
    assert art.lang == "en"


def test_article_no_content_yields_none_element_and_empty_text() -> None:
    art = parse("<title>Just a title</title><p>Too short.</p>").article()
    assert art.element is None
    assert not art.text
    assert art.title == "Just a title"


def test_article_metadata_present_without_content() -> None:
    art = parse("<html lang=fr><head><title>Solo</title></head><body><p>brief</p></body></html>").article()
    assert art.element is None
    assert (art.title, art.lang) == ("Solo", "fr")


def test_article_all_fields_absent_are_none() -> None:
    art = parse(f"<body>{_BODY}</body>").article()
    assert art.title is None
    assert art.byline is None
    assert art.date is None
    assert art.description is None
    assert art.canonical is None
    assert art.site_name is None
    assert art.image is None
    assert art.tags == ()


def test_article_available_on_element() -> None:
    body = parse(f"<html lang=en><body>{_BODY}</body></html>").find("body")
    assert isinstance(body, Element)
    art = body.article()
    assert isinstance(art.element, Element)
    assert art.element.tag == "article"


def test_article_programmatic_element_without_html_has_no_lang() -> None:
    article = Element("article", {"class": "post"})
    paragraph = Element("p")
    paragraph.append(Element("span"))
    article.append(paragraph)
    art = article.article()
    assert art.lang is None
    assert art.title is None


@pytest.mark.parametrize(
    ("head", "body", "expected"),
    [
        pytest.param(
            "<title>Page</title><meta property=og:title content='Social'>",
            "<h1>Heading</h1>",
            "Heading",
            id="h1-wins",
        ),
        pytest.param(
            "<title>Page</title><meta property=og:title content='Social'>",
            "",
            "Social",
            id="og-title-when-no-h1",
        ),
        pytest.param("<title>Page</title>", "", "Page", id="title-element-last"),
        pytest.param(
            "<meta property=og:title content='Social'>",
            "<h1>   </h1>",
            "Social",
            id="blank-h1-falls-through",
        ),
    ],
)
def test_article_title_precedence(head: str, body: str, expected: str) -> None:
    art = parse(f"<html><head>{head}</head><body>{body}{_BODY}</body></html>").article()
    assert art.title == expected


@pytest.mark.parametrize(
    ("head", "body", "expected"),
    [
        pytest.param(
            "<meta name=author content='Meta Author'>",
            "<a rel='nofollow author' href='/u'>Link Author</a>",
            "Link Author",
            id="rel-author-link-wins",
        ),
        pytest.param(
            "<meta name=author content='Meta Author'><meta property=article:author content='Article Author'>",
            "",
            "Meta Author",
            id="meta-author-when-no-link",
        ),
        pytest.param(
            "<meta property=article:author content='Article Author'>",
            "",
            "Article Author",
            id="article-author-last",
        ),
    ],
)
def test_article_byline_precedence(head: str, body: str, expected: str) -> None:
    art = parse(f"<html><head>{head}</head><body>{body}{_BODY}</body></html>").article()
    assert art.byline == expected


def test_article_byline_ignores_non_author_rel() -> None:
    art = parse(f"<body><a rel='nofollow noopener ' href='/x'>Nope</a>{_BODY}</body>").article()
    assert art.byline is None


def test_article_rel_author_with_leading_whitespace_matches() -> None:
    art = parse(f"<body><a rel=' author' href='/u'>Padded</a>{_BODY}</body>").article()
    assert art.byline == "Padded"


def test_article_byline_skips_anchor_without_rel() -> None:
    art = parse(f"<head><meta name=author content='Meta'></head><body><a href='/x'>Plain</a>{_BODY}</body>").article()
    assert art.byline == "Meta"


def test_article_empty_rel_author_link_falls_through_to_meta() -> None:
    art = parse(
        f"<head><meta name=author content='Meta'></head><body><a rel=author href='/u'></a>{_BODY}</body>"
    ).article()
    assert art.byline == "Meta"


@pytest.mark.parametrize(
    ("head", "body", "expected"),
    [
        pytest.param(
            "<meta property=article:published_time content='2020-01-01'>",
            "<time datetime='2024-05-06'>May 6</time>",
            "2024-05-06",
            id="time-datetime-wins",
        ),
        pytest.param("", "<time>March 2024</time>", "March 2024", id="time-text-when-no-datetime"),
        pytest.param(
            "<meta property=article:published_time content='2020-01-01'>",
            "",
            "2020-01-01",
            id="published-time-meta",
        ),
        pytest.param("<meta name=date content='2019-12-31'>", "", "2019-12-31", id="common-date-meta"),
        pytest.param("<meta name=pubdate content='2018-11-30'>", "", "2018-11-30", id="pubdate-meta"),
        pytest.param("<meta name=dc.date content='2017-10-29'>", "", "2017-10-29", id="dc-date-meta"),
    ],
)
def test_article_date_precedence(head: str, body: str, expected: str) -> None:
    art = parse(f"<html><head>{head}</head><body>{body}{_BODY}</body></html>").article()
    assert art.date == expected


def test_article_valueless_datetime_falls_back_to_time_text() -> None:
    art = parse(f"<body><time datetime>April 2024</time>{_BODY}</body>").article()
    assert art.date == "April 2024"


def test_article_date_empty_time_falls_through_to_meta() -> None:
    html = (
        f"<html><head><meta name=date content='2016-01-01'></head><body><time datetime=''> </time>{_BODY}</body></html>"
    )
    assert parse(html).article().date == "2016-01-01"


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        pytest.param(
            "<meta name=description content='Plain desc'><meta property=og:description content='OG desc'>",
            "OG desc",
            id="og-description-wins",
        ),
        pytest.param("<meta name=description content='Plain desc'>", "Plain desc", id="meta-description-fallback"),
    ],
)
def test_article_description_precedence(head: str, expected: str) -> None:
    art = parse(f"<html><head>{head}</head><body>{_BODY}</body></html>").article()
    assert art.description == expected


def test_article_lang_present() -> None:
    assert parse(f"<html lang='en-US'><body>{_BODY}</body></html>").article().lang == "en-US"


@pytest.mark.parametrize(
    "html_tag",
    [
        pytest.param("<html>", id="absent"),
        pytest.param("<html lang>", id="valueless"),
    ],
)
def test_article_without_language(html_tag: str) -> None:
    assert parse(f"{html_tag}<body>{_BODY}</body></html>").article().lang is None


def test_article_fragment_without_html_element_has_no_lang() -> None:
    art = parse_fragment(f"<article class=post><p>{_PROSE}</p></article>", "div").article()
    assert isinstance(art.element, Element)
    assert art.lang is None


def test_article_whitespace_is_collapsed_and_trimmed() -> None:
    art = parse(f"<body><h1>\n  Comets\t and\f  Tails  \n</h1>{_BODY}</body>").article()
    assert art.title == "Comets and Tails"


def test_article_foreign_elements_and_valueless_meta_are_skipped() -> None:
    html = (
        "<html lang=en><head><meta name>"
        "<meta property=og:title content='Real'>"
        "<meta property=og:description content='Desc'></head>"
        f"<body><svg><title>vector</title><a>link</a></svg>{_BODY}</body></html>"
    )
    art = parse(html).article()
    assert (art.title, art.description) == ("Real", "Desc")
    assert art.byline is None


def test_article_metadata_keys_match_case_insensitively() -> None:
    html = (
        "<head><meta property='OG:TITLE' content='Cased'></head>"
        f"<body><a rel='AUTHOR' href='/u'>Cased Author</a>{_BODY}</body>"
    )
    art = parse(html).article()
    assert (art.title, art.byline) == ("Cased", "Cased Author")


def test_article_meta_property_and_name_both_match() -> None:
    by_property = parse(f"<head><meta property=description content='via property'></head><body>{_BODY}</body>")
    by_name = parse(f"<head><meta name=description content='via name'></head><body>{_BODY}</body>")
    assert by_property.article().description == "via property"
    assert by_name.article().description == "via name"


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        pytest.param("<meta property=og:title>", "Real", id="content-absent"),
        pytest.param("<meta property=og:title content>", "Fallback", id="content-valueless"),
    ],
)
def test_article_meta_without_content_is_skipped(meta: str, expected: str) -> None:
    html = f"<html><head>{meta}<title>{expected}</title></head><body>{_BODY}</body></html>"
    assert parse(html).article().title == expected


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        pytest.param(
            "<link rel=canonical href='https://ex.com/a'><meta property=og:url content='https://ex.com/og'>",
            "https://ex.com/a",
            id="canonical-link-wins",
        ),
        pytest.param("<meta property=og:url content='https://ex.com/og'>", "https://ex.com/og", id="og-url-fallback"),
        pytest.param(
            "<link rel=stylesheet href='/s.css'><meta property=og:url content='https://ex.com/og'>",
            "https://ex.com/og",
            id="non-canonical-link-ignored",
        ),
        pytest.param(
            "<link rel=canonical><meta property=og:url content='https://ex.com/og'>",
            "https://ex.com/og",
            id="valueless-canonical-link-falls-through",
        ),
        pytest.param(
            "<link href='/x'><meta property=og:url content='https://ex.com/og'>",
            "https://ex.com/og",
            id="link-without-rel-ignored",
        ),
    ],
)
def test_article_canonical_precedence(head: str, expected: str) -> None:
    art = parse(f"<html><head>{head}</head><body>{_BODY}</body></html>").article()
    assert art.canonical == expected


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        pytest.param(
            "<meta name=application-name content='App'><meta property=og:site_name content='Example News'>",
            "Example News",
            id="og-site-name-wins",
        ),
        pytest.param("<meta name=application-name content='App'>", "App", id="application-name-fallback"),
    ],
)
def test_article_site_name_precedence(head: str, expected: str) -> None:
    art = parse(f"<html><head>{head}</head><body>{_BODY}</body></html>").article()
    assert art.site_name == expected


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        pytest.param(
            "<meta name=twitter:image content='https://ex.com/t.png'>"
            "<meta property=og:image content='https://ex.com/o.png'>",
            "https://ex.com/o.png",
            id="og-image-wins",
        ),
        pytest.param(
            "<meta name=twitter:image content='https://ex.com/t.png'>",
            "https://ex.com/t.png",
            id="twitter-image-fallback",
        ),
    ],
)
def test_article_image_precedence(head: str, expected: str) -> None:
    art = parse(f"<html><head>{head}</head><body>{_BODY}</body></html>").article()
    assert art.image == expected


def test_article_tags_split_keywords_and_collect_article_tags() -> None:
    head = (
        "<meta name=keywords content='space,  comets , tails'>"
        "<meta property=article:tag content='astronomy'>"
        "<meta property=article:tag content='science'>"
    )
    # keywords are comma-split and each article:tag appended, all in document order.
    art = parse(f"<html><head>{head}</head><body>{_BODY}</body></html>").article()
    assert art.tags == ("space", "comets", "tails", "astronomy", "science")


def test_article_tags_skip_blank_keyword_segments() -> None:
    # empty segments (leading/trailing comma, whitespace-only) leave no tag behind.
    art = parse(f"<head><meta name=keywords content=' , solo ,, '></head><body>{_BODY}</body>").article()
    assert art.tags == ("solo",)


def test_article_tags_ignore_valueless_content() -> None:
    head = "<meta name=keywords><meta property=article:tag>"
    assert parse(f"<html><head>{head}</head><body>{_BODY}</body></html>").article().tags == ()


def test_article_tags_grow_past_initial_capacity() -> None:
    keywords = ",".join(f"t{index}" for index in range(9))
    art = parse(f"<head><meta name=keywords content='{keywords}'></head><body>{_BODY}</body>").article()
    assert art.tags == tuple(f"t{index}" for index in range(9))


def test_article_first_of_duplicate_social_meta_wins() -> None:
    # the single head walk keeps the first non-blank source, so a repeated key does not win.
    head = "<meta property=og:site_name content='First'><meta property=og:site_name content='Second'>"
    assert parse(f"<html><head>{head}</head><body>{_BODY}</body></html>").article().site_name == "First"


def test_article_canonical_keeps_first_link_over_later_ones() -> None:
    head = "<link rel=canonical href='https://ex.com/a'><link rel=canonical href='https://ex.com/b'>"
    assert parse(f"<html><head>{head}</head><body>{_BODY}</body></html>").article().canonical == "https://ex.com/a"


def test_article_fields_unpack_in_order() -> None:
    art = parse(f"<html lang=en><body>{_BODY}</body></html>").article()
    element, text, title, byline, date, description, lang, canonical, site_name, tags, image = art
    assert element is art.element
    assert text is art.text
    assert (title, byline, date, description, lang, canonical, site_name, tags, image) == (
        art.title,
        art.byline,
        art.date,
        art.description,
        art.lang,
        art.canonical,
        art.site_name,
        art.tags,
        art.image,
    )


def test_article_document_and_element_agree_on_metadata() -> None:
    doc = parse(f"<html lang=en><head><title>T</title></head><body>{_BODY}</body></html>")
    assert isinstance(doc, Document)
    body = doc.find("body")
    assert isinstance(body, Element)
    assert doc.article().lang == body.article().lang == "en"


@pytest.mark.parametrize(
    "read_root",
    [
        pytest.param(lambda document: document, id="document"),
        pytest.param(lambda document: document.select("#candidate-0")[0], id="element"),
    ],
)
def test_nested_candidates_keep_link_density(read_root: Callable[[Document], Element]) -> None:
    classes: Final[dict[int, str]] = {32: "article"}
    document: Final[Document] = parse(
        "<main>"
        f"""{
            "".join(
                f'<div id="candidate-{index}" class="{classes.get(index, "")}">'
                '<p>A sentence with enough prose, and a clause, to score. <a href="/">linked words</a></p>'
                "<!--gap--><img><script>ignored</script><svg><text>ignored</text></svg>"
                for index in range(64)
            )
        }"""
        f"""{"</div>" * 64}</main>"""
    )
    assert read_root(document).main_content() == document.select("#candidate-32")[0]


def test_many_link_only_candidates_have_no_main_content() -> None:
    document: Final[Document] = parse(
        f"""<main>{'<section><p><a href="/">A linked sentence with enough text to score.</a></p></section>' * 64}"""
        "</main>"
    )
    assert document.main_content() is None


def test_nested_pre_text_counted_once(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: parse(f"{'<pre>' * n}<p><a>{'<p>x' * n}").main_content, (80, 320))


@pytest.mark.parametrize("tag", ["article", "main"])
def test_nested_fallback_containers_measured_once(work_steps: WorkSteps, tag: str) -> None:
    opening = f"<{tag}>"
    work_steps.assert_linear(lambda n: parse(f"{opening * n}{'word ' * 50}").main_content, (80, 320))


def test_nested_pre_scores_include_descendant_commas() -> None:
    page = parse(f"<article><pre><pre>{_PROSE}</pre></pre></article><div><p>{_SHORT_PROSE}</p></div>")
    assert page.main_text() == _PROSE


def test_unlikely_paragraph_does_not_contribute_to_parent() -> None:
    assert parse(f'<div><p class="comment">{_PROSE}</p></div>').main_content() is None


def test_paragraph_with_fragment_parent() -> None:
    fragment = parse(f"<template><p>{_PROSE}</p></template>").select("template")[0].children[0]
    assert fragment.main_content() is None


def test_main_content_stays_inside_the_requested_item() -> None:
    item = parse(f"<li><p>{_PROSE}</p></li>").select("li")[0]
    assert item.main_content() == item
    assert item.main_text() == _PROSE


def test_short_item_does_not_fall_back_to_parent_body() -> None:
    item = parse("<li><p>Twenty-five letters long." * 40).select("li")[0]
    assert (item.main_content(), item.main_text()) == (None, "")


def test_article_metadata_tracks_document_edits() -> None:
    page = parse("<html lang=en><title>Old</title><article>post</article></html>")
    post = page.select("article")[0]
    assert post.article().title == "Old"
    page.select("html")[0].attrs["lang"] = "de"
    assert post.article().lang == "de"
    title = page.select("title")[0].children[0]
    assert isinstance(title, Text)
    title.data = "Draft"
    title.data = "New"
    assert post.article().title == "New"
    post.append(Element("h1", children=[Text("Heading")]))
    assert post.article().title == "Heading"


def test_article_metadata_shared_by_siblings(work_steps: WorkSteps) -> None:
    def articles(count: int) -> Callable[[], list[Article]]:
        posts = parse("<article><p>hi</article>" * count).select("article")
        return lambda: [post.article() for post in posts]

    work_steps.assert_linear(articles, (100, 400))
