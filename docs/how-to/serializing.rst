##########################
 Serialize a tree to HTML
##########################

Render a tree back to conformant HTML and control the result: pick the escape :class:`~turbohtml.Formatter`, choose an
:class:`~turbohtml.Indent` layout, stream the output in bounded chunks, and encode to bytes.

************************
 Serialize with control
************************

:attr:`~turbohtml.Node.html` and :attr:`~turbohtml.Node.inner_html` are the default WHATWG-conformant forms (outer and
children-only). :meth:`~turbohtml.Node.serialize` adds control through a single :class:`~turbohtml.Html` configuration
object: its ``formatter`` field selects the escaping through :class:`~turbohtml.Formatter`, and its ``layout`` field
selects the whitespace. The default ``layout`` of ``None`` gives the compact form; an :class:`~turbohtml.Indent` (an int
for that many spaces, or a string used verbatim) switches to a pretty form. :meth:`~turbohtml.Node.encode` is the same
but returns bytes, with the target encoding as its first argument:

.. testcode::

    import turbohtml
    from turbohtml import Formatter, Html, Indent

    card = turbohtml.parse("<div><p>café &amp; co</p></div>").select_one("div")
    print(card.inner_html)
    print(card.serialize(Html(formatter=Formatter.NAMED_ENTITIES)))
    print(card.serialize(Html(layout=Indent(2))))
    print(card.encode("ascii", Html(formatter=Formatter.NAMED_ENTITIES)))

.. testoutput::

    <p>café &amp; co</p>
    <div><p>caf&eacute; &amp; co</p></div>
    <div>
      <p>café &amp; co</p>
    </div>
    b'<div><p>caf&eacute; &amp; co</p></div>'

The pretty form only adds or drops whitespace where the default CSS renders none: between block-level elements such as
``<div>``, ``<p>``, ``<li>`` or ``<td>``, and at their edges. Inline content -- text, ``<b>``, ``<a>``, ``<span>``, an
inline ``<svg>`` or ``<math>`` -- stays on one line exactly as written, since a line break there would render as a
space. ``<pre>``, ``<textarea>`` and raw-text elements keep their content verbatim. So the rendered text stays the same,
and indenting the output again gives the same output. SVG and MathML children, and every element of an XML tree, get
their own lines only when the parent holds no text; a parent with text stays verbatim. Indentation stops at 64 nesting
levels: deeper lines keep that indentation, so a deeply nested document cannot multiply the output.

.. testcode::

    import turbohtml
    from turbohtml import Html, Indent

    doc = turbohtml.parse("<ul><li>one <b>two</b></li><li>three</li></ul>")
    pretty = doc.select_one("ul").serialize(Html(layout=Indent(2)))
    print(pretty)
    print(turbohtml.parse(pretty).select_one("ul").serialize(Html(layout=Indent(2))) == pretty)

.. testoutput::

    <ul>
      <li>one <b>two</b></li>
      <li>three</li>
    </ul>
    True

By default, custom tags stay inline. Use ``Indent(default_block=True)`` when custom tags usually represent blocks in
your HTML. The built-in HTML tag table still identifies familiar inline tags such as ``<span>`` and ``<em>``. Between
known blocks, an inferred block stays on the same line as neighboring text or inline elements. This keeps a custom
inline element beside text from picking up a space. If you know how a tag is styled, supply its name in ``block_tags``
or ``inline_tags`` to override either mode. The two collections accept HTML tag names in any ASCII case and must be
disjoint. XML and foreign content still follow their own whitespace rules.

.. testcode::

    from turbohtml import Html, Indent, parse_fragment

    root = parse_fragment(
        "<x-card><p>Hello <em>reader</em>.</p></x-card><x-card><x-label>New</x-label> <x-label>Free</x-label></x-card>"
    )
    print(root.serialize(Html(layout=Indent(default_block=True, inline_tags=("x-label",))), inner=True))

.. testoutput::

    <x-card>
      <p>Hello <em>reader</em>.</p>
    </x-card>
    <x-card><x-label>New</x-label> <x-label>Free</x-label></x-card>

***********************************
 Normalize attributes and encoding
***********************************

Two more :class:`~turbohtml.Html` fields normalize the output without touching the tree, and compose with any
``formatter`` or ``layout``. ``sort_attributes`` emits each start tag's attributes in ascending name order, so two
serializations of equal trees diff cleanly:

.. testcode::

    import turbohtml
    from turbohtml import Html

    node = turbohtml.parse("<p id=main class=lead data-x=1>hi</p>").select_one("p")
    print(node.serialize(Html(sort_attributes=True)))

.. testoutput::

    <p class="lead" data-x="1" id="main">hi</p>

``meta_charset`` makes the document ``<head>`` declare the output encoding: an existing ``<meta charset>`` (or ``<meta
http-equiv="content-type">``) is normalized in place, and a head that declares none gets a ``<meta charset>`` injected
as its first child, never a duplicate. ``serialize`` declares ``utf-8`` (the encoding of the returned ``str``), while
``encode`` declares the WHATWG name of the encoding it writes, the name a browser reads the bytes with, so Latin-1 is
declared as ``windows-1252`` and UTF-8 as ``utf-8``, as ``serialize`` does. A codec no WHATWG label names, such as
``iso2022_jp_2`` or ``utf-16``, raises :exc:`ValueError` under ``meta_charset`` when the output would declare it,
because the declaration would be wrong. Under the option ``encode`` writes the bytes the declared label's WHATWG encoder
writes, so they read back as the same text under that label, even where the codec's own bytes would not: the euro sign
in Latin-1 text is written as the ``0x80`` that ``windows-1252`` declares. ``encode`` raises :exc:`ValueError` only for
a character the declared label has no byte for, such as U+0080 in Latin-1 text, and the message names the character and
its position. Encode without the option instead:

.. testcode::

    import turbohtml
    from turbohtml import Html

    doc = turbohtml.parse("<title>Hi</title>")
    print(doc.serialize(Html(meta_charset=True)))
    print(doc.encode("iso-8859-1", Html(meta_charset=True)))

.. testoutput::

    <html><head><meta charset="utf-8"><title>Hi</title></head><body></body></html>
    b'<html><head><meta charset="windows-1252"><title>Hi</title></head><body></body></html>'

******************
 Emit XML / XHTML
******************

Set ``xml=True`` to switch from HTML syntax to XML/XHTML -- the equivalent of lxml's ``tostring(method="xml")``. Every
empty element self-closes (``<br/>``, ``<div/>``), the written root declares the XHTML namespace its HTML elements are
in and a foreign SVG or MathML subtree declares its own, so an XML reader gets the names the parser gave, and text and
attribute values follow the XML escaping rules: ``&``, ``<`` and ``>`` in text, plus ``"`` and the whitespace characters
in attribute values, become references, while a no-break space stays literal (XML predefines no ``&nbsp;``). The HTML
void-element and raw-text special casing does not apply, so a ``<script>`` body is escaped like any other text. ``xml``
composes with ``sort_attributes`` and an :class:`~turbohtml.Indent` layout; it overrides ``formatter`` (the escaping is
fixed by XML), and a :class:`~turbohtml.Minify` layout stays HTML:

.. testcode::

    import turbohtml
    from turbohtml import Html, Indent

    doc = turbohtml.parse("<div><br><p>if a < b</p><svg><rect></rect></svg></div>").select_one("div")
    print(doc.serialize(Html(xml=True)))
    print(doc.serialize(Html(xml=True, layout=Indent(2))))

.. testoutput::

    <div xmlns="http://www.w3.org/1999/xhtml"><br/><p>if a &lt; b</p><svg xmlns="http://www.w3.org/2000/svg"><rect/></svg></div>
    <div xmlns="http://www.w3.org/1999/xhtml">
      <br/>
      <p>if a &lt; b</p>
      <svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>
    </div>

The output parses with any XML reader, so it round-trips through :mod:`xml.etree.ElementTree` and hands cleanly to an
XSLT or XPath 2.0 pipeline that rejects HTML's unclosed tags.

***********************************
 Preserve the source byte for byte
***********************************

:meth:`~turbohtml.Node.serialize` normalizes the whole document: it re-quotes every attribute, lowercases tag names, and
rewrites character references to their canonical form. When you want the opposite -- a surgical edit that leaves every
other byte, including the author's own quoting and formatting, exactly as written -- :meth:`~turbohtml.Node.to_source`
re-emits the verbatim source of every element and text run the parse left untouched and reserializes only the parts you
changed. Parse with ``source_locations=True`` so the tree records the spans it re-emits, and an unedited round trip
reproduces the input:

.. testcode::

    import turbohtml

    source = '<!DOCTYPE html><html><head></head><body><a HREF="/x">go</a></body></html>'
    doc = turbohtml.parse(source, source_locations=True)
    print(doc.to_source() == source)

    link = doc.select_one("a")
    link.attrs["rel"] = "nofollow"
    print(doc.to_source())

.. testoutput::

    True
    <!DOCTYPE html><html><head></head><body><a href="/x" rel="nofollow">go</a></body></html>

Only the edited ``<a>`` start tag rebuilds (its ``HREF`` normalizing to ``href`` as the added ``rel`` joins it); the
doctype, the ``<head>``, and the link text stay the bytes the source held. Removing a node drops its span, and an
inserted node -- which carries no source location -- serializes canonically while its untouched siblings copy theirs.
This is the tree-based counterpart to the streaming :func:`turbohtml.rewrite.rewrite`; see
:doc:`/explanation/serialization` for what round-trips byte for byte and what a spec-mandated normalization changes.

**************************
 Omit a subtree's wrapper
**************************

Pass ``inner=True`` to ``serialize``, ``encode``, or ``serialize_iter`` to emit children with the chosen options. See
:doc:`transforming-trees` for encoding and streaming examples, and for cleanup before XML fragment traversal.
