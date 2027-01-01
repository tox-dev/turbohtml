###########################
 Export a tree to Markdown
###########################

Turn a node into `GitHub-Flavored Markdown <https://github.github.com/gfm/>`_ with :meth:`~turbohtml.Node.to_markdown`,
so a scraping script ends with Markdown instead of tag soup.

:meth:`~turbohtml.Node.to_markdown` renders a node and its subtree as GitHub-Flavored Markdown (headings, lists, links,
emphasis, code, blockquotes, images, and pipe tables), collapsing runs of whitespace the way normal flow lays them out.
It is a one-call replacement for the ``scrape`` → ``Markdown`` step that html2text or markdownify would do, with no
second dependency and the whole walk in C:

.. testcode::

    import turbohtml

    page = turbohtml.parse(
        "<h1>Recipe</h1><p>A <b>quick</b> loaf.</p>"
        "<ul><li>flour</li><li>water</li></ul>"
        "<blockquote><p>Rest 1 hour.</p></blockquote>"
    )
    print(page.to_markdown())

.. testoutput::

    # Recipe

    A **quick** loaf.

    - flour
    - water

    > Rest 1 hour.

Call it on any node to export just that subtree (``article.to_markdown()``). The output is opinionated GFM: ATX
headings, ``-`` bullets, fenced code blocks, inline links, and ``*``/``**`` emphasis.

A :class:`~turbohtml.Markdown` configuration object covers the markdownify and html2text surface, so a migration
reproduces the old output: setext headings, underscore emphasis, reference links, padded tables, alternate escaping, and
more. Its knobs are grouped into themed sub-configs (``Markdown.Headings``, ``Markdown.Inline``, ``Markdown.Links``,
...) so no single object is a wall of options. The :doc:`/migration/index` guide maps each old option to its turbohtml
field.

Code fences use the first nonempty ``language-*`` class on the sole ``<code>`` child of ``<pre>``, then on ``<pre>``
itself. Class order and ASCII whitespace between classes do not affect recognition. A class whose language holds any
character other than an ASCII letter, digit, ``_``, ``+``, ``.``, ``#`` or ``-`` is skipped: a backtick would end the
fence, and a pipe could make a GFM reader take the fence line for a table header. Whitespace around the ``<code>`` child
remains part of the code content. ``Markdown.Code(language="python")`` supplies a fallback for blocks without a language
class; an element's class takes precedence. A fallback with any other character is not written.

Inline CSS ``white-space: pre``, ``pre-wrap`` and ``break-spaces`` exports the element's text as a preformatted block,
preserving spaces, tabs and line breaks. ``pre-line`` keeps line breaks and collapses spaces and tabs. Descendants
inherit the mode and can override it with their own inline declaration. Styled prose carries no language label; existing
``<pre>`` blocks retain their code-language settings.

.. testcode::

    print(turbohtml.parse('<p style="white-space: pre-wrap">one\ntwo</p>').to_markdown())

.. testoutput::

    ```
    one
    two
    ```

Preformatted output preserves spacing at the cost of inline emphasis and link formatting inside that element. It also
turns a styled inline element into a block. Table cells, headings and link text use embedded ``<pre>`` HTML instead of
fences; character references keep those fragments on one Markdown source line. A fragment never starts a source line,
where a reader would take it for an HTML block: a hard break in front of it is written ``<br>``, and a setext heading
that begins with it is written as an ATX heading. Converter output that ends a line leaves the fragment at a line start,
so it is written as a ``<span style="white-space:pre">`` element instead. Markdown readers must allow embedded HTML to
display these fragments. This conversion considers inline declarations and their inheritance, without loading
stylesheets or reproducing browser line wrapping.

.. testcode::

    from turbohtml import Markdown

    doc = turbohtml.parse('<h2>Tea</h2><p><b>Steep</b> it. <a href="/x">More</a>.</p>')
    print(
        doc.to_markdown(
            Markdown(
                headings=Markdown.Headings(style="setext"),
                inline=Markdown.Inline(strong="__"),
                links=Markdown.Links(style="reference"),
            )
        )
    )

.. testoutput::

    Tea
    ---

    __Steep__ it. [More][1].

    [1]: /x

An ``<a>`` or ``<code>`` left unclosed is reopened by the parser in every block that follows it, and each copy carries
the attributes its one start tag spelled. The link target, title or fence language such a copy writes draws on a budget
that the start tag and the document's text fund, so a copy they cannot pay for keeps its text and drops the link or the
language. Content passed through as HTML draws on the same budget: there a copy keeps its tag and drops the attributes
the budget does not cover.

Emphasis around several blocks closes at the end of each block and reopens in the next, since a delimiter run pairs only
within one block. With more than eight runs open around a block, emphasis is written as HTML tags, and reopening them
draws on a budget that the document's text funds. Where deep nesting holds many blocks or table cells with little text,
each one keeps the outermost ``<strong>``, ``<em>`` or strikethrough run and drops the runs nested inside one of their
own kind, which reads the same.

Markdown indents nested lists and block quotes only so far: past eight levels of lists or seventeen block quotes, the
outermost list or quote that holds the deeper content is written as one raw HTML block, which a reader takes verbatim,
so the nesting survives. Bold, italic or strikethrough open around that block is written as tags inside it, inside each
item of a list. Each list item adds two levels and each block quote one, so mixed nesting reaches the limit sooner.

A pipe table holds one line of inline content per cell, so a table or a list *inside* a cell has no Markdown spelling of
its own; the GFM spec is explicit that "block-level elements cannot be inserted in a table". Both keep their source HTML
without its comments, which is legal in a cell and renders as the real thing wherever a reader takes embedded HTML, and
a ``<br>`` in a cell stays a ``<br>`` for the same reason. Pass ``Markdown.Tables(cell_blocks="text")`` to flatten block
layout while keeping compact list markers:

.. testcode::

    nested = turbohtml.parse(
        "<table><tr><th>Item</th><th>Sizes</th></tr>"
        "<tr><td>Loaf</td><td><ul><li>small</li><li>large</li></ul></td></tr></table>"
    )
    print(nested.to_markdown())
    print(nested.to_markdown(Markdown(tables=Markdown.Tables(cell_blocks="text"))))

.. testoutput::
    :options: +NORMALIZE_WHITESPACE

    | Item | Sizes |
    | --- | --- |
    | Loaf | <ul><li>small</li><li>large</li></ul> |
    | Item | Sizes |
    | --- | --- |
    | Loaf | * small * large |

The ``Markdown.Wrapping`` sub-config shapes the result further. ``width`` word-wraps prose at a column (``0``, the
default, leaves paragraphs unwrapped), honoring list and blockquote indentation; ``list_items`` extends wrapping into
list items and ``links=False`` keeps a ``[text](url)`` construct on one line. ``Markdown.Images(mode="html")`` and
``Markdown.Tables(mode="html")`` pass the original ``<img>`` or ``<table>`` through verbatim, for readers that render
embedded HTML. ``Markdown.Document(transliterate=True)`` folds common non-ASCII typography in prose (smart quotes,
dashes, ellipsis, accented letters) to ASCII:

.. testcode::

    doc = turbohtml.parse("<p>The “quick” brown fox — jumps over the lazy dog today.</p>")
    print(doc.to_markdown(Markdown(wrapping=Markdown.Wrapping(width=30), document=Markdown.Document(transliterate=True))))

.. testoutput::

    The "quick" brown fox -- jumps
    over the lazy dog today.

By default, prose escapes whatever a Markdown reader would act on, so the rendered page shows the source text. When the
output feeds something that reads it as plain text, such as a search index or a model prompt, those backslashes are
noise. ``Markdown.Escaping(mode="none")`` leaves prose as written; ``asterisks`` and ``underscores`` still decide ``*``
and ``_``, and a ``|`` inside a table cell keeps its backslash so the row holds together:

.. testcode::

    doc = turbohtml.parse("<p>See [22] and #3: 1. mix, 2. bake.</p>")
    print(doc.to_markdown())
    print(doc.to_markdown(Markdown(escaping=Markdown.Escaping(mode="none"))))

.. testoutput::

    See \[22\] and #3: 1. mix, 2. bake.
    See [22] and #3: 1. mix, 2. bake.

To convert a Google Docs HTML export, use the ``Markdown.google_doc()`` preset (or set
``Markdown.GoogleDoc(enabled=True)``) so the inline-CSS styling it carries (font weight, font style, fixed-width fonts,
and ``margin-left`` list nesting) turns into Markdown:

.. testcode::

    export = '<p><span style="font-weight:700">Bold</span> and <span style="font-style:italic">soft</span>.</p>'
    print(turbohtml.parse(export).to_markdown(Markdown.google_doc()))

.. testoutput::

    **Bold** and *soft*.

When an option cannot express the rule you need (a custom element, or a tag that should render its own way), set the
``converters`` field: a mapping from a lowercased tag name to a ``callable(element, content) -> str``. The callable
receives the :class:`~turbohtml.Element` and the already-converted Markdown of its children, and returns the Markdown
for that element. A registered tag's built-in rendering is replaced; every other tag is untouched, and the hook costs
nothing when the mapping is omitted.

A ``pre`` converter receives its code laid out as escaped prose, whose backslashes do not apply inside raw HTML. When
the result may put that text in raw HTML, after a ``<`` that heads a line or after one on the line the text starts, the
writer writes the code as a ``<pre><code>`` element with character references instead, so ``"<div>\n" + content`` shows
the code rather than running it. A result that holds the text twice, as ``"<style>" + content + "</style>"`` does for
the text ``/``, is left as written, since the writer cannot tell which place the converter put it in. So is text a
browser reads as no markup, inside a comment, a tag or a ``script``, ``style`` or ``textarea``: there the code element
would end what holds the text early. An end tag with more than the element's name and spaces, such as ``</textarea x>``,
ends the element for a browser but is text to CommonMark's inline HTML, so the writer adds the plain end tag before the
code, and a reader does not leave the element open over the rest of the document.

A converter may change attributes. Adding, removing or moving nodes invalidates the saved positions of nodes and table
cells, so :meth:`~turbohtml.Node.to_markdown` raises :exc:`RuntimeError` if a converter changes the tree structure or
its text, including through :meth:`~turbohtml.Element.normalize` or an in-place cleaner such as
:func:`~turbohtml.clean.strip_comments_node`.

.. testcode::

    html = '<p>Watch <video src="/clip.mp4">a clip</video> and <abbr title="Markdown">MD</abbr>.</p>'
    converters = {
        "video": lambda el, content: f"[{content}]({el.attrs['src']})",
        "abbr": lambda el, content: f"{content} ({el.attrs['title']})",
    }
    print(turbohtml.parse(html).to_markdown(Markdown(converters=converters)))

.. testoutput::

    Watch [a clip](/clip.mp4) and MD (Markdown).

Return ``""`` to drop an element, or return ``content`` unchanged to unwrap it. A registered block-level tag is laid out
on its own line; any other tag flows inline. Link text, a heading and a table cell hold one line, so there a block-level
tag flows inline too, with a space at each edge, as the element does without a converter. ``content`` arrives trimmed,
and whitespace at the element's edges lands outside the returned text, the way it moves outside a ``**`` marker: ``x<u>
t </u>y`` with a converter returning ``f"<u>{content}</u>"`` gives ``x <u>t</u> y``. The callable runs inside the same
per-tree lock the walk holds, so it may read the element's attributes and subtree freely.

A returned line that starts a CommonMark HTML block, such as ``<div>``, ``<pre>``, ``<!--`` or a lone custom element tag
like ``<x-card>``, is followed by a blank line, so the text after the element stays Markdown instead of joining the raw
HTML. The line is judged whole, so an opener that results of neighboring elements build together, ``<`` from one and
``div>`` from the next, counts too. A blank line does not end a raw text element, comment, processing instruction,
declaration or CDATA section, so when the returned text leaves one of those open the writer adds the end it waits for on
a line of its own: ``"<!--"`` comes out as ``<!--`` then ``-->``, and ``"<script>"`` as ``<script>`` then ``</script>``.
Appending keeps a result that closes its own blocks exactly as returned; escaping the opener instead would rewrite the
converter's markup.

The element's own text can land in raw HTML that the converter's text opens, as with ``"<div>\n" + text`` or ``"<a
title='" + text + "'>"``. A reader passes raw HTML on as written, where a backslash escape is literal, so the writer
writes its text there with character references. In an HTML block that the converter's text starts (start conditions 1
to 7, read at a line head past indentation and markers, condition 7 even where it could not interrupt a paragraph), its
``<``, escaped or in code, becomes ``&#60;``, and its escaped ``&`` and ``>`` become ``&#38;`` and ``&#62;``. A block of
conditions 1 to 5 holds the lines up to the one with its end marker, and the others hold the lines up to a blank line,
so text after ``"<div>\n\n"`` keeps its escapes. Inside a tag, comment, processing instruction, declaration, CDATA
section or raw text element that a ``<`` of the converter's opens, up to where both an HTML tokenizer and a reader end
it (a reader waits for ``?>``, ``-->`` or ``]]>`` where a browser stops at a ``>``) or its paragraph ends, its ``>``
becomes ``&#62;`` too, and outside a raw text element so do its quotes and ``=``, so only the converter's text ends a
value or adds an attribute; in a tag, outside a quoted value, its whitespace becomes ``&#32;`` as well. The writer reads
the result once, front to back, so a construct that a reader drops as text where its paragraph ends still has references
in the text before that point, which render as the characters they stand for outside code spans; a table cell holds no
block. Markup the writer put in that text, such as a ``<pre>`` it wrote for a code block, shows as text there. A code
span the writer rewrites once the result is placed, as HTML or as its code's character references alone, stays as
written, and so does the quote, ``>`` or end tag it puts before the references to end a tag. A ``<`` in a code span of
the converter's opens a construct too, so the text after it may show references. A result whose ``<`` all open tags such
as ``<b>`` or ``</b>`` that close before the element's text, away from a line head, is left as the converter returned
it. A block element's result starts a line head of its own, after an earlier block as much as at the top.

To decide whether a returned line starts an HTML block, and so takes a blank line after the result, the writer reads it
past its container markers the way a reader reads them: quote markers, and list markers (``-``, ``+``, ``*``, or one to
nine digits and ``.`` or ``)``) followed by a space or a tab. ``"-\t<div>"`` opens a block inside a list item, while
``"-<pre>"`` is a paragraph that holds an inline tag. The rewrite of the element's text above reads a line the same way,
and counts a tab to its tab stop from the column the line starts at, so the element's text on the lines of a block that
``"> <div>"``, ``"- <pre>"``, ``"1. <details>"`` or ``"\t<pre>"`` in a quote opens gets character references. A line
indented four columns past where its container's content starts, as ``"\t<div>"`` at the top level is, holds indented
code, and the text there keeps its escapes. A block opened inside such markers ends at the first line that does not go
on in its quotes and list items, as in ``"> <div>\n<!--"``, where that line may open a block of its own.

Whitespace that a returned text puts right after a list item's marker moves the column where a reader starts the item's
content. With one to four columns after the marker, the content starts past them, and the writer indents the item's
later lines to that column: a converter returning ``" " + content`` keeps the item's next paragraph inside the item.
Five or more columns start the item with an indented code block, and a first line of whitespace alone starts it with a
blank line. In both cases the content starts one column past the marker, where the writer already indents.

An item that starts with a blank line ends at the next blank line and cannot interrupt a paragraph, so the writer puts
no blank line after such a marker line, and writes an empty comment, ``<!---->``, in its whitespace under text. A
returned line indented to where a list's last item holds content would go on in that item, so an empty comment line ends
the list before it.

The lines of an HTML block reach the page as written, so a tag that a returned block leaves open would take in the text
after it: ``"<div title='"`` followed by the element text ``x' onclick=alert(1) y='`` puts an ``onclick`` attribute on
the ``<div>``. The writer reads the block's lines as an HTML tokenizer does and closes such a tag at the end of the
block's last line, with the quote its value waits for: that result comes out as ``<div title=''>``. A start tag of a raw
text element gets its end tag too, ``<script`` becomes ``<script></script>``, so the text after it stays out of the
script. The contents of a ``<script>``, ``<style>`` or other raw text element that the result opens inside a block such
as ``<div>`` stay the converter's to close: the writer cannot tell where the converter meant them to end, and a
``<plaintext>`` element has no end at all. An HTML block that a result opens inside a list item or quote ends with that
container, at a lazy, blank or outdented line, and a lone tag such as ``<x-card>`` opens no block where it would
interrupt a paragraph. Past such a block the writer cannot tell which block a reader has open, so it reads every later
line as one that may open a block: it ends every block that may still be open, all on one line, so ``"> <!--\n<pre>"``
is followed by ``</pre>-->``, and closes a tag left open at the end of every line such a block may hold.

The writer's own tags count too. Emphasis that delimiter runs cannot express is written as a raw tag such as
``<strong>``, and a result that starts with a line ending, after whitespace at most, leaves that tag alone on its line,
where it would open an HTML block and copy the escaped text after it out raw. The writer puts an empty comment after the
tag, ``<strong><!---->``, which keeps the line from opening a block and renders as nothing. A tag the writer reopens
past a block that an earlier result ended gets no comment: the line is read as the block it opens, and a blank line
follows the result.

Inline markup has no end the writer could add without making it live, so a returned text that ends inside a tag, comment
or autolink, such as ``<img src=x`` or ``<a@``, gets a backslash before that ``<``: ``"<"`` followed by the element text
``img src=x>`` comes out as ``\<img src=x>``. A reader shows an unfinished construct as text anyway, so the backslash
changes nothing on its own, while the text written after the element can no longer finish it. The one exception is a
comment whose end follows another dash, such as ``<!-- a --->``: CommonMark 0.31.2 and markdown-it-py 4.4 end the
comment there, but markdown-it-py 4.3 and older read on to a later ``-->`` in the text that follows, so the writer
escapes it too, and the newer readers show it as text. The result is read line by line, the way a reader splits it into
blocks: a line ending next to a heading, a code fence, a thematic break or a line of an HTML block ends what is open
before it, like a blank line, while one before a quote, list item or table row may not, so a ``<`` open there is
escaped. A code fence or HTML block that opens inside a quote or list item ends with that container, as a reader ends
it, at a lazy, blank or outdented line. Once the result has opened such a container, a line the writer cannot place for
certain is read as text, so a ``<`` there is escaped even where a reader shows it as code. A result in link text, a
heading or a table cell, which hold one line, has its line endings written as spaces, so ``"a\n# b"`` in an ``<h1>``
gives ``# a # b`` rather than two headings. A hard break from a ``<br>`` in link text stays one when the result holds
``content`` unchanged; a converter that changes ``content`` turns that break into spaces too. A code block or an HTML
comment, processing instruction, declaration or CDATA section that a line of the result would open in link text or a
heading shows its text as written or not at all, so from that line on each ASCII punctuation character outside a code
span gets a backslash, and the text stays text. An indented line right after a line of text continues it and opens no
code block. The writer may still take a line for code that a reader continues, and then escapes it, which can turn a
converter's image or link into text. A NUL character in a result is read as the U+FFFD a reader replaces it with, so an
attribute value that holds one still leaves the tag open.

Inline Markdown that a result leaves unfinished cannot take in the text after it in the same paragraph. After a result
that contains ``](``, the writer escapes each ``)`` that would end that link in the rest of the paragraph, so ``"[a]("``
followed by ``b)`` stays text instead of linking to ``b``. That covers the parentheses in the URLs and titles of its own
links, and a link it would write as an autolink holding a ``)`` it writes as ``[url](url)`` instead, since an autolink
shows a backslash. A ``(`` or ``:`` right after a result that ends in ``]`` is escaped too. A result that leaves a link
reference definition open at its end, as ``[r]:`` does, gets the ``:`` of the definition escaped, so the text after it
stays text. So does a definition that a nested converter's result opens inside its parent's result, where the document
text the parent puts after it would be the destination: ``[r]:`` from a ``<v>`` inside a ``<span>`` whose converter
returns its text as is. After a result that contains a backtick, the paragraph's backticks are written as ``&#96;``,
because a backslash is literal inside a code span and would not stop it closing. An ``&`` that ends a result is escaped
when the text after it would complete a character reference. Each replacement renders the same as the plain character.
The writer's own code spans would end such a construct too, with their backtick fence or a ``)`` they hold, so after a
result whose backtick run has no closer, or whose link destination is still open, a code element is written as raw
``<code>`` HTML instead, its backticks as ``&#96;``. That holds past the result's block too, when the next block starts
on the line after it with no blank line between, as in a tight list item or with ``block_spacing="single"``: the
paragraph the result left going takes that line in. A code span on a later line that a code fence from an earlier result
holds stays a span, since the fence shows it as text and the open backtick run does not reach into it; in a converted
element or a table cell, which may land elsewhere, it stays HTML. A result that starts with a backtick right after a
code span the writer fenced gets an empty ``<!---->`` comment before it, which keeps the two runs apart. A code span the
writer put in a converted element becomes ``<code>`` HTML too, its code as character references, when the converters'
text may break it: a backtick of theirs before it or right after it, or an unpaired backslash right before it. Where a
code span of the converters' holds it instead, as ``"`" + text + "`"`` does, on a line with no ``<``, ``]`` or ``|``
outside their spans, its code goes as written, which shows the way the ``<code>`` element does; code holding a ``|``
keeps the references, and a backtick right after the result gets an empty ``<!---->`` comment before it. A code block
written as such a span, in a heading, a table cell or link text, shows its line breaks as ``<br>``. A span after a run
of three tildes, or of three backticks with no backtick after it on its line, stays a span, since the run opens a code
fence, and so do the spans inside such a fence. Where the run would open one only once the spans' backticks leave its
line, as with three backticks right before the text, the spans are written as HTML and an HTML comment holding one
backtick goes right after the run, which keeps the fence shut. A span also stays one inside raw HTML that a converter's
``<`` opened and left open there, a tag, comment, processing instruction, declaration, CDATA section or the text of a
raw text element such as ``<script>``, which the ``>`` of ``<code>`` would end: it is open until both a browser and a
Markdown reader end it, so a comment runs to ``-->`` and a processing instruction to ``?>``. A reader may still take the
``<`` for text, so where a backtick or backslash of the converters' would break such a span, its code goes as character
references alone, without ``<code>``, and a backtick run right before it gets an escaped backtick in place of the
comment. In a tag, where a browser decodes the references in an attribute value and reads letters as a tag or attribute
name, the tag ends first, with the quote of a quoted value and a ``>``, and the end tag of a raw text element after it:
a converter returning ``"<img src=x onerror=" + text + "`>"`` for the code ``alert(1)`` writes ``<img src=x
onerror=>alert&#40;1&#41;`>``. Once a result leaves raw HTML open, the spans of every later result that the converters'
text breaks go as references too, and code holding a colon starts with a ``&#96;``, since a reader decodes references in
a link destination, where the code would otherwise name a scheme such as ``javascript:``. A ``<`` that a reader takes
for text, as a ``<`` before a space, ``<http:``, ``\<`` or one in a code span of the converters', opens nothing. Nor
does one whose tag or comment a blank line cuts short, unless it may start an HTML block, opens the text of a raw text
element such as ``<script>`` or holds another ``<`` that may open raw HTML, since a browser reads on past the blank line
in those. Raw HTML closed before the span, in the same result or an earlier one, holds no span. Only a run on the line
the result ends on keeps a span, so a code block the writer fenced earlier in the document does not.

A ``)`` that a later result returns would end such a destination and take the document text between the two results into
the URL. The writer escapes the ``[`` and ``]`` of the link that opened it when both results end up inside one top-level
converter result, and the ``)`` otherwise: results ``![a](`` and ``)`` around the text ``//pwn.example`` come out as
``![a](//pwn.example\)``. A link that one result returns whole stays a link, even around the text the converter was
handed, and so does one that two results build with no document text between them. Such a link is the converter's own: a
result of ``](//y.example)`` inside an ``<a>`` closes the writer's link text and gives the link that URL. Document text
in a title leaves the URL the converter's own, so ``[a](x "`` and ``")`` around it stay a link. Where a backslash before
the ``)`` would show, because it sits in a code span or an autolink once the link fails, and its opener is in an earlier
top-level result, the writer leaves both alone and the link takes in the text:

.. doctest::

    >>> converters = {"i": lambda element, text: "[a](", "u": lambda element, text: "`)`"}
    >>> print(turbohtml.parse("<p><i>a</i>y<u>b</u></p>").to_markdown(Markdown(converters=converters)))
    [a](y`)`

A result that opens a code span inside its own open link, as ``[a](`` followed by a backtick does, gets its ``[`` and
``]`` escaped right away instead. Return such a link whole from one converter, or keep the code span and its ``)`` out
of results that close a link. A backtick run that a link opened in an earlier top-level result runs past is written as
``&#96;``, so no code span the closing ``)`` sits in opens there: a backslash would be literal inside a code span opened
before the run, and would show and close that span.

The writer reads the output the way CommonMark does, so where markdown-it disagrees, the escape can show there: after a
table row or a link reference definition, markdown-it reads a line indented four columns as code, where commonmark.js
reads it as more of the paragraph, and markdown-it then shows the backslash before a ``)`` on that line.

To tell document text from a converter's own, the writer looks for the text it handed the converter in the result, first
as is, then with the whitespace at its ends stripped. Text found in more than one place counts as document text in every
place. A result that holds the text in neither form rewrote it, for example with ``text.upper()``: the writer treats all
of that result as the converter's own, so a link it leaves open can still take in text, and the converter is responsible
for it. The same holds for text a converter puts inside markup of its own: the writer escapes that text for Markdown,
not for the converter's markup, so with ``lambda element, text: f"<span title='{text}'>"`` a ``'`` in the text ends the
attribute. Escape the text for the place it goes, for example with :func:`html.escape`.

Block syntax that a result starts at the beginning of a line is left to the converter, because only a parse of the whole
line would tell which block it opened. Such a result takes in the text that follows: a code fence opener makes that text
its info string, a list, heading or quote marker makes it the item's content, ``--`` becomes a thematic break with a
following ``-``, and ``[label]:`` turns the following URL into the target of the converter's own ``[label]`` links. End
such a result with a newline, or return the whole construct.

A code fence that a result leaves open would take in the blocks after it, and the next fence the writer writes would
close it and leave the code inside that block as Markdown. From the first result that holds a backtick or tilde, or
under ``Markdown.Code(block_style="indented")`` one that holds a line ending, the writer reads its output line by line
as a reader does, through the quotes and list items the lines open. It closes a fence left open at the top level where
the block holding the result ends, so a result of three backticks in a paragraph comes out as that line with a second
one below it, and closes one left open in a quote or list item right before its own code block in that container. An
indented code block that a quote or list item the result left open would take in is fenced instead.

Where the writer cannot close what a result left open, it writes its code block as raw HTML on one line: ``<pre><code>``
with every space and ASCII punctuation character as a character reference, which no open block or fence can change. That
happens where readers may take the lines apart in different ways (for example after a lazy line, a paragraph that starts
with a link reference definition, a line that opens a fence, heading, quote or list item and holds a ``|`` above a table
delimiter row, which markdown-it reads as a table, or a tab in the indentation of a quote or list item) and a result
could have opened a fence or HTML block there, with an HTML block still open, and in a converted element whose children
hold a result that left a fence open, as the converter may move or repeat that text. The same goes for a code block in a
result that holds the text the converter was handed once and unchanged, where text before the block, the converter's own
or an earlier result's, leaves the block's lines out of the writer's fence, such as a quote, list or heading marker, a
tab, a fence line, or indentation the fence would strip from a code line; each space and ASCII punctuation character of
the code becomes a character reference, so the block takes up to six times as many characters. A fence that holds keeps
the text as written, and a result that rewrites or repeats the text it was handed keeps its blocks as the converter
wrote them. Where the converter's text also puts the line four columns in, as a tab does, a reader takes the line for an
indented code block and shows the markup as code. A renderer that escapes raw HTML shows that block as its markup, and
one that drops it shows nothing; a document without converters, or whose results close the blocks they open, never leads
to it.

To unwrap whole tags without a callable, set the ``strip`` or ``convert`` field, the two mutually exclusive filters
``markdownify`` exposes under the same names (passing both raises ``ValueError`` when the ``Markdown`` is built).
``strip`` names tags whose markup is dropped while their text keeps flowing; ``convert`` names the only tags to keep
markup for, so every other tag is unwrapped. A name the tag table does not know is ignored, and ``<script>``,
``<style>``, and ``<head>`` still vanish whole regardless:

.. testcode::

    doc = turbohtml.parse('<p>see <a href="/x">the docs</a> and <b>note</b> this</p>')
    print(doc.to_markdown(Markdown(strip=["a"])))
    print(doc.to_markdown(Markdown(convert=["b"])))

.. testoutput::

    see the docs and **note** this
    see the docs and **note** this
