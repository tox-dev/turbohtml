##########################
 Serialization and export
##########################

One parsed tree fans out into several output forms. The same arena tree serializes back to conformant HTML, folds into
minified HTML, or walks into Markdown, plain text, and annotated text. The purple source is the tree; every green node
is one rendering of it.

.. mermaid::

    flowchart LR
        tree([parsed tree])
        tree --> html["html / serialize / encode"]
        tree --> minify["Minify"]
        tree --> md["to_markdown"]
        tree --> text["text"]
        tree --> annotated["to_annotated_text"]

        classDef src fill:#ede7f6,stroke:#4527a0,color:#311b92
        classDef out fill:#e8f5e9,stroke:#2e7d32,color:#1b5e20

        class tree src
        class html,minify,md,text,annotated out

********************************
 Serialization modes and minify
********************************

A :class:`~turbohtml.Minify` is a serialization mode on that same conformant tree, and its design rule is that the
minified bytes must reparse to the same tree: the hard part, a spec-correct parse, is already done, so minifying is only
allowed to drop or fold what the parser reconstructs on the way back in. That gives a single correctness gate:
``minify(parse(minify(parse(src))))`` equals ``minify(parse(src))``, checked across the WPT parsing corpus and real
pages. Whitespace folds to one space rather than disappearing (a single space reparses in place, so the fold is
idempotent); optional tags are omitted only away from open formatting elements, because the adoption agency would
otherwise reconstruct one across the gap and shift the tree; a ``</p>``, ``</li>`` or ``</dd>`` at the end of its parent
is omitted only when the parent's end tag closes it on reparse (``</div>``, ``</li>``, ``</td>`` and the other end tags
that generate implied end tags), since ``</span>`` stops at the open ``<p>`` and is ignored, and an ``</li>`` or
``</dd>`` also stays at the end of an ``<li>``, ``<dd>`` or ``<dt>``, whose own end tag is optional; an ``</rt>``,
``</rp>``, ``</optgroup>`` or ``</option>`` at the end of its parent stays when that parent is an SVG or MathML
integration point, whose end tag is ignored under the open HTML child, or another of those four elements (an
``<option>`` ending its ``<optgroup>`` aside); an ``</rt>``, ``</rp>`` or ``</optgroup>`` before a sibling of its kind
also stays when its ``<ruby>`` or ``<select>`` is more than 512 levels up, deeper than the parser builds; a value is
unquoted only when no character could end or re-open it, and a quoted one takes the quote it holds fewer of; and a ``&``
is escaped only where it would start a reference, a ``<`` in text only where it would open markup. An attribute value
keeps ``&lt;`` and ``&gt;`` all the same: a reparse through foreign content or ``<noscript>`` can read the tag as raw
text, where a bare ``<`` would become markup. The minified doctype keeps its public and system identifiers, since they
choose the document mode, and in quirks mode a ``</p>`` before a ``<table>`` stays, because a quirks parse nests the
table inside the open paragraph. A doctype with an identifier HTML cannot spell (an XML system literal may hold a ``>``,
which ends an HTML doctype) keeps only its name and, on a quirks page, a stray character that keeps the mode. The
transforms that would *not* round-trip (deleting whitespace between block elements, or omitting a tag whose reparse
changes nesting) are exactly the ones turbohtml declines to make.

An unclosed formatting element is reopened in every block after it, and each copy carries the attributes of its one
start tag. The first copy of a value set is written with all its attributes, since the tree holds that value once. Each
later copy of the same value set draws its attributes on a budget that the output written before it funds, so the output
stays linear in the size of the input. A copy the budget does not cover writes none of its attributes. The ``html``,
``serialize()``, ``to_source()``, ``canonicalize()`` and :class:`~turbohtml.Minify` writers share this budget, and
``to_text()`` funds the link targets of its copies with the padding its text provides. The Markdown writer funds its own
copies with rendered text and start tags, and its raw HTML also writes all of a copy's attributes or none.

***************************
 HTML vs XML serialization
***************************

The WHATWG DOM standard defines two ways to turn a node tree into markup: *HTML fragment serialization* and *XML
serialization*. They are different algorithms, not two escaping levels of one, and the same tree lands in both. The
``xml`` field on :class:`~turbohtml.Html` selects the XML one -- lxml's ``method="xml"``, libxml2's serializer, and the
``XMLSerializer`` a browser exposes all target the same form. turbohtml keeps a single tree walk and branches on a flag
at the four points the algorithms diverge, so the HTML fast path is untouched.

The first divergence is empty elements. HTML has a closed list of *void* elements (``br``, ``img``, ``input``, ...) that
take a start tag and never an end tag, and every other empty element still writes ``<div></div>``. XML has no such list:
any element with no children self-closes as ``<div/>`` and a childless ``<br>`` becomes ``<br/>`` for the same reason a
``<div>`` does, not a special case. A ``frame`` the DOM gave children still serializes as void in HTML, so its
``inner_html`` is empty, while XML writes the children. The second is raw text. HTML copies the text of a ``<script>``
or ``<style>`` verbatim, because those elements switch the tokenizer into a raw-text state on the way back in; an
element or comment child added through the DOM still writes as markup, and reparses as part of that text. A carriage
return in raw text is written as a line feed, since no character reference can express it and a parse reads a raw one as
a line feed. A script whose text ends in the double escaped state gets two end tags, since the first ``</script>`` there
only leaves that state and the element would stay open. XML has no raw-text elements, so a ``<`` inside a script escapes
like any other text and reparses to the same character. The third is escaping. XML predefines only ``&amp; &lt; &gt;
&quot; &apos;``, so the HTML no-break-space shortcut ``&nbsp;`` -- undefined without a DTD -- cannot appear; turbohtml
writes a literal U+00A0 (the output is Unicode), while the whitespace characters XML would otherwise normalize away
inside an attribute (tab, newline, carriage return) become numeric references so the value round-trips.

The fourth is namespaces. turbohtml parses HTML, so every HTML element lands in the XHTML namespace and an inline
``<svg>`` or ``<math>`` in the SVG or MathML namespace, with no namespace prefixes -- HTML has none. XML has no such
implicit namespaces, so writing them so an XML reader gets the same names means declaring them, as the DOM Parsing XML
serialization algorithm does: the root of the written subtree gets the default ``xmlns`` for its namespace, and so does
each element whose namespace differs from its parent's, such as the root of a foreign subtree or an HTML element inside
``foreignObject``. ``inner_xml`` writes the children as a fragment that stands alone, so each top-level child element
declares its namespace. An element with an attribute in the XLink namespace gets the ``xlink`` prefix declared on
itself. Declaring the prefix on the element that uses it (rather than tracking which ancestor already declared it) keeps
any subtree well-formed on its own, at the cost of a redundant-but-legal redeclaration on a nested user. The result
parses with any XML reader, which is the whole point: an HTML tree becomes input for an XSLT or XPath 2.0 pipeline that
would reject HTML's unclosed tags. A :class:`~turbohtml.Minify` layout is inherently HTML (its optional-tag and
unquoted-attribute rules are HTML-parser rules), so it stays HTML even under ``xml=True``.

The fifth is content XML cannot represent. The XML 1.0 ``Char`` production excludes the C0 controls other than tab,
newline and carriage return, the surrogate block, and the noncharacters U+FFFE/U+FFFF; a comment cannot contain ``--``
or end on ``-``; and an element or attribute name must be an XML ``Name`` whose prefix, if it has one, is declared. The
HTML parser keeps such content (a stray control in text, a ``--`` in a comment, a tag-soup ``a"b`` attribute name, a
Word ``<o:p>`` with no ``xmlns:o`` around it), so ``xml=True`` drops the forbidden characters and attribute names,
writes the children of an element with such a name in its place, and spaces the comment hyphens. Those children keep
their namespaces: each one gets the declarations the left-out element made, and the serialization raises
:exc:`ValueError` when these copies would outgrow the rest of the output. ``canonicalize()`` leaves the same elements
out. The output of ``serialize(Html(xml=True))`` then re-parses with :func:`~turbohtml.parse_xml`.

An HTML tree has no prefixes. The parser puts only a few attributes of SVG and MathML elements in a namespace:
``xlink:href`` and the other XLink attributes, ``xml:lang`` and ``xml:space``, which the writer spells with the
``xlink`` and ``xml`` prefixes. Any other name with a colon, ``xmlns:h``, ``xml:base`` or ``xlink:href`` on an HTML
element, the element name ``xlink:script`` included, is a local name in no namespace or in the element's own. DOM
Parsing's XML serialization treats only attributes in the XMLNS namespace as declarations, and rejects a local name
holding a colon when the output must be well-formed. ``xml=True`` leaves such an attribute out and writes the children
of such an element in its place, so an HTML parse of ``<h:script
xmlns:h="http://www.w3.org/1999/xhtml">alert(1)</h:script>`` or of ``<xlink:script>alert(1)</xlink:script>`` writes
``alert(1)``, not an element an XML reader would put in a namespace the tree does not. ``canonicalize()`` does the same.
In a :func:`~turbohtml.parse_xml` tree, an ``xmlns:`` attribute with a non-empty value declares its prefix on the
element and its descendants, written or left out, and part of the tree keeps the bindings it has in the document.
``xmlns`` is never an element's prefix.

Elements an HTML parse or :class:`~turbohtml.Element` made keep their names when they move into a
:func:`~turbohtml.parse_xml` tree. Those an HTML parse made also keep the namespaces the parser fixed: their ``xmlns``
and ``xmlns:`` attributes declare nothing there, for them or for the XML elements later put below them, so the writers
leave them out as in an HTML tree, and an SVG or MathML element declares its own namespace. An attribute that "adjust
foreign attributes" put in XLink stays there: its element declares ``xmlns:xlink`` itself, whatever an ancestor binds
the prefix to. An element :class:`~turbohtml.Element` or :class:`~turbohtml.build.ElementMaker` built has no namespaces
fixed, so the writers read its ``xmlns:`` attributes as declarations. The other ``xml:`` and ``xlink:`` names and
element names with a colon are read through the declarations in scope, which XPath reads only when the tree holds a
declaration of its own, so the two can disagree about those.

**********************
 Minifying JavaScript
**********************

Markup minification copies inline ``<script>`` text verbatim, because shrinking JavaScript is a different problem with a
different correctness rule. :func:`~turbohtml.clean.minify_js` is turbohtml's own minifier, a native-C subsystem built
on the same infrastructure as the rest of the library, not a port of any existing tool. It is a real front end: lex,
parse to a flat arena AST, run the size-reducing passes, print back as code. A tokenizer-only minifier of the ``jsmin``
school cannot tell a ``/`` that starts a regular expression from a ``/`` that means division (that needs grammar
position, not just the token stream), so it is *known-incorrect*, and turbohtml's spec-authoritative rule rules it out.
The same lex-parse-optimize-print shape already runs, correctly and fast, in the XPath engine.

The passes split the way ``esbuild`` and ``terser`` split them. Whitespace, comment and number-literal minification is
unconditional; ``mangle`` renames bindings and ``fold`` runs the structural rewrites and dead-code elimination, each
toggled by :class:`~turbohtml.clean.JSMinify`. Renaming is scope-aware: a script's top level is the global scope, whose
names are observable, so only bindings local to a function are renamed, by reference count (the most-used binding in a
scope gets the shortest base-54 name, the frequency model ``esbuild`` uses). The correctness gate is idempotence plus
AST equivalence: the un-mangled output must reparse to the same tree, and ``minify(minify(x))`` must equal
``minify(x)``, checked across the competitors' own conformance corpora rather than a homegrown oracle.

Every transform names the ECMA-262 clause that makes it behavior-preserving; the spec is the authority, not parity with
another tool. ``§`` numbers below link into the `ECMA-262 standard <https://tc39.es/ecma262/>`_.

.. list-table:: JavaScript minification transforms
    :header-rows: 1
    :widths: 30 44 26

    - - transform
      - example
      - spec
    - - whitespace / comment removal, explicit ``;``
      - ``a ;\n b`` to ``a;b``
      - `§12.2 <https://tc39.es/ecma262/#sec-white-space>`_, `§12.10 ASI
        <https://tc39.es/ecma262/#sec-automatic-semicolon-insertion>`_
    - - number canonicalisation
      - ``0x0d`` to ``13``, ``1000`` to ``1e3``, ``0.5`` to ``.5``
      - `§12.9.3 <https://tc39.es/ecma262/#sec-literals-numeric-literals>`_
    - - BigInt separator removal
      - ``1_000n`` to ``1000n``
      - `§12.9.3 <https://tc39.es/ecma262/#sec-literals-numeric-literals>`_
    - - ``true`` / ``false`` to ``!0`` / ``!1``
      - ``x=true`` to ``x=!0``
      - `§13.5.7 <https://tc39.es/ecma262/#sec-logical-not-operator>`_
    - - ``undefined`` to ``void 0`` (unless shadowed)
      - ``x=undefined`` to ``x=void 0``
      - `§13.4.2 <https://tc39.es/ecma262/#sec-void-operator>`_
    - - constant fold / dead-code elimination
      - ``if(0)a;else b`` to ``b``; ``1&&x`` to ``x``
      - `§13.13 <https://tc39.es/ecma262/#sec-binary-logical-operators>`_, `§14.6
        <https://tc39.es/ecma262/#sec-if-statement>`_
    - - member ``a["x"]`` to ``a.x``, key ``{"x":1}`` to ``{x:1}``
      - ``a["x"]`` to ``a.x``
      - `§13.3.2 <https://tc39.es/ecma262/#sec-property-accessors>`_, `§13.2.5
        <https://tc39.es/ecma262/#sec-object-initializer>`_
    - - identifier mangling (locals, nested function/class names, labels)
      - ``function f(){function g(){}}`` to ``function f(){function a(){}}``
      - `§8 <https://tc39.es/ecma262/#sec-syntax-directed-operations-scope-analysis>`_, `§14.13
        <https://tc39.es/ecma262/#sec-labelled-statements>`_
    - - ``if`` to logical / conditional
      - ``if(c)a()`` to ``c&&a()``; ``if(c)a;else b`` to ``c?a:b``
      - `§14.6 <https://tc39.es/ecma262/#sec-if-statement>`_, `§13.14
        <https://tc39.es/ecma262/#sec-conditional-operator>`_
    - - guard clause to conditional return
      - ``if(c)return a;return b`` to ``return c?a:b``
      - `§14.10 <https://tc39.es/ecma262/#sec-return-statement>`_, `§13.14
        <https://tc39.es/ecma262/#sec-conditional-operator>`_
    - - statement to comma sequence
      - ``a();b();return c`` to ``return a(),b(),c``
      - `§13.16 <https://tc39.es/ecma262/#sec-comma-operator>`_
    - - negation flip
      - ``!x?a:b`` to ``x?b:a``; ``!!x?a:b`` to ``x?a:b``
      - `§13.5.7 <https://tc39.es/ecma262/#sec-logical-not-operator>`_, `§13.14
        <https://tc39.es/ecma262/#sec-conditional-operator>`_
    - - declaration merge
      - ``var a=1;var b=2`` to ``var a=1,b=2``
      - `§14.3 <https://tc39.es/ecma262/#sec-let-and-const-declarations>`_

Each transform carries the guard its clause forces: a constant branch drops only when it hoists no ``var`` or function
(`§B.3.3 <https://tc39.es/ecma262/#sec-block-level-function-declarations-web-legacy-compatibility-semantics>`_), a
function declaration renames only in a function scope (a block declaration keeps its Annex-B hoisted twin), ``with`` and
direct ``eval`` (`§19.2.1 <https://tc39.es/ecma262/#sec-eval-x>`_) leave the whole program unrenamed, and a
``__proto__`` data key keeps its quotes. Arithmetic folding (``1+2`` to ``3``) is deliberately omitted: an equivalence
proof across ``-0``, ``NaN``, IEEE-754 rounding and ``valueOf`` coercion is where minifiers ship miscompiles.

Inside HTML the pass is opt-in (:class:`~turbohtml.Minify`'s ``minify_js``) and conservative. A ``<script>`` is
rewritten only when its ``type`` marks it as JavaScript - absent, empty, ``module``, or a WHATWG JavaScript MIME essence
- so a ``type="application/json"`` or ``importmap`` block, which is data that merely resembles code, is never handed to
the JS parser; minifying it as JavaScript could change its quoting or numbers and break it. And a script the parser
cannot handle is emitted byte-for-byte, so a single malformed or not-yet-supported ``<script>`` degrades to verbatim
rather than breaking the surrounding document. The standalone :func:`~turbohtml.clean.minify_js`, by contrast, raises on
such input, because a caller asking to minify one script wants to hear that it could not.

***********************
 Exporting to Markdown
***********************

:meth:`~turbohtml.Node.to_markdown` is a second serializer that walks the same arena tree but emits GitHub-Flavored
Markdown instead of HTML. The survey of the field (the Python ``html2text``, ``markdownify``, and ``inscriptis``, Go's
``html-to-markdown``, and Rust's ``htmd``) converged on one architecture: a recursive visit over a real DOM (not a
streaming parse), with the block context threaded through the recursion rather than re-derived by walking parent
pointers. turbohtml already has the tree, so the exporter is a single pass over it into one growing buffer, classifying
each element as block (its own line, with collapsed blank-line margins) or inline (wrapped in a marker), the CSS
normal-flow distinction.

The exporter keeps that block context on a heap stack of frames rather than the C call stack, so a tree of any depth
renders. The structural HTML serializers and plain :attr:`~turbohtml.Node.text` use parent-linked walks and have no
nesting limit either. Copy, equality, normalization, selector subtree scans, and shadow-slot flattening use the same
approach.

The one subtle part is whitespace, and it is where the reference libraries differ. turbohtml never emits a space from
text eagerly: a run of whitespace sets a pending flag, and the owed space is written only just before the next visible
character, and dropped at a line or block start. Because a closing emphasis marker does not flush that pending space, a
trailing space inside ``<b>bold </b>`` lands *after* the ``**`` rather than producing the invalid ``**bold **``; because
the opening marker is itself deferred until the first visible character, a leading space moves out the same way. The
common case (a run of plain prose with nothing to escape) is bulk-copied in one ``memcpy`` after its first character,
the borrow-or-copy fast path Rust's ``htmd`` uses.

Three places where the field is inconsistent, turbohtml does the correct thing: an inline code span is fenced with one
more backtick than the longest run inside it (so ``` `a``b` ``` never splits), a ``|`` inside a table cell is escaped,
and a nested ordered list keeps its own counter through the recursion stack rather than a single mutable field that a
naive implementation corrupts on nesting. Two lists of the same kind side by side stay two lists: CommonMark joins
consecutive items that share a bullet character or ordered delimiter, blank line or not, so the second list switches its
bullet (``-`` to ``*``) or its delimiter (``.`` to ``)``). The output is opinionated GFM with no options, validated both
by golden cases and by rendering it back to HTML with a reference Markdown engine and checking that no visible text was
lost.

GFM puts that pipe escape on the cell's *content* ("include a pipe in a cell's content by escaping it, including inside
other inline spans"), so turbohtml escapes where it writes the content -- prose, code spans, URLs, alt text, embedded
HTML, a converter's return -- and not over a finished cell. Escaping the rendered cell is the easier implementation, and
the one most of the field picks. It cannot tell a literal pipe from one the writer already escaped, so ``\|`` turns into
``\\|``, which a reader takes as a backslash followed by a live cell break, and each level of table nesting adds another
backslash. The same cell context decides what becomes of a block the cell cannot hold: a nested table or list keeps its
source HTML, legal there because raw HTML is inline content, rather than dropping its grid or its bullets onto the row
as literal text. A pipe table has no caption row either, so a ``<caption>`` renders as a paragraph above the grid, where
a browser draws it by default wherever the source put it.

A list's children are not always ``<li>`` elements: the parser keeps a ``<div>`` or bare text where the source put it,
and page templates often wrap each item in its own element. Such content still renders, since a browser shows it. Text
or a block before the first item becomes a block of its own, and one after an item continues that item, indented under
its marker so the list stays one list rather than restarting. An element that holds ``<li>`` children is looked through,
so ``<ol><div><li>a</li><li>b</li></div><li>c</li></ol>`` numbers ``1.``, ``2.``, ``3.``.

The minimal escaping mode escapes what a CommonMark reader would act on, so the rendered page shows the source text. A
line start counts after a list marker too, so ``<li>1. x</li>`` becomes ``- 1\. x`` and not a nested list. A ``~``
always escapes because GFM strikes text through between tildes. A ``<`` escapes unless whitespace follows it, since it
could open raw HTML or an autolink, and a ``&`` escapes when it starts an ``&name;`` or ``&#65;`` reference. A link
destination keeps balanced parentheses bare, backslash-escapes unbalanced ones, and switches to the ``<...>`` form for a
space or a leading ``<``. A ``<`` in a destination or a title is backslash-escaped as well: a reader that does not take
the link, because the destination nests parentheses past its limit or the link text holds another link, reads both as
running text, where that ``<`` would open raw HTML. The ``none`` mode drops the prose escapes for output that nothing
will parse as Markdown, and keeps only the cell pipe escape, since an unescaped ``|`` would split the row it sits in;
link destinations, titles and image alt text keep their own escapes because their syntax needs them.

The walk holds no state outside its stack frame (no module-level buffers, no per-converter object), so two threads
exporting two trees never interfere, and the binding takes the same per-tree critical section
:attr:`~turbohtml.Node.text` and :attr:`~turbohtml.Node.html` use so a concurrent mutation cannot rewire the tree
mid-walk (a no-op under the GIL build). Where Go's ``html-to-markdown`` reaches for a mutex, the stateless visitor needs
none.

Where ``markdownify`` makes extensibility a subclass with a ``convert_<tag>`` method per tag, turbohtml exposes the same
power as a ``converters`` mapping: tag name to ``callable(element, content) -> str``. The C walk checks it only on an
element and only when the mapping is present (one ``NULL`` test on the no-hook path), so the dispatch is free unless a
tag is actually registered. When one matches, the engine renders that element's children into a sub-buffer (sharing the
document's reference-link accumulator), hands the callable a real :class:`~turbohtml.Element` and that inner Markdown,
and splices the result back into the stream with block or inline framing from the tag. The callable runs inside the
walk's critical section, so reading the element is safe; CPython suspends and resumes the section around any reentrant
tree access the callable makes, so it cannot deadlock.

A lighter knob unwraps whole tags without a callable: ``strip`` (a denylist) and ``convert`` (an allowlist), the same
pair ``markdownify`` carries. Both compile to one 256-bit set indexed by the interned tag atom, so the per-element test
is a constant-time bit lookup with no bound check: a stripped element renders its children in place of its own markup.
The interning is what makes a name the tag table does not know fold to no entry, mirroring how ``markdownify`` ignores a
tag it has no converter for.

******************************
 Annotation output processors
******************************

:meth:`~turbohtml.Node.to_annotated_text` walks the tree once and returns the rendered text together with a list of
``(start, end, label)`` spans over its code points. inscriptis pairs that extraction step with a separate set of *output
processors* that turn the spans into a usable artifact, and turbohtml keeps the same split:
:func:`~turbohtml.annotation_surface` and :func:`~turbohtml.annotation_tags` are pure transforms over the ``(text,
spans)`` pair, never the tree. They take no node, no arena, and no shared handle, so unlike the serializers they need no
critical section at all: the input string is immutable and the spans sequence is only read, which makes them
free-threading safe by construction rather than by locking. Keeping extraction (the tree walk) and rendering (the span
transform) apart means one walk can feed several renderings, and the renderings compose with any spans of that shape,
not only the ones :meth:`~turbohtml.Node.to_annotated_text` happens to emit.

The surface extractor is the easy half: bucket each span's ``text[start:end]`` slice under its label, in document order.
The inline-tagged exporter is where nesting has to be handled, because two spans can share a boundary. It expands each
span into an open and a close event and sorts them so the result is always well-formed: at one position a non-zero-width
span closes before any opens, an outer span opens before an inner one and closes after it (the innermost always closes
first), and a zero-width span emits its own ``<label></label>`` intact rather than splitting it across a neighbor's
boundary. The sort key carries the span's other endpoint and its original index, so the order is total and the output
deterministic even when several spans coincide.

**********************************
 Lossless, byte-preserving output
**********************************

The serializers above all *normalize*: they rebuild each start tag from the parsed attributes, so the author's quoting,
tag-name case, and character-reference spelling are gone by the time bytes come out. That is the right default -- the
output is canonical and diff-stable -- but it is the wrong tool for a surgical edit, where you want every byte you did
not touch left exactly as written. :meth:`~turbohtml.Node.to_source` is that tool. It is the tree-based counterpart to
the streaming :func:`turbohtml.rewrite.rewrite`: where the rewriter never builds a tree, ``to_source`` walks a tree you
have parsed, queried, and mutated, and re-emits the verbatim source of everything the mutation left alone.

The mechanism is the per-element source spans a parse with ``source_locations=True`` records (the same spans
:attr:`~turbohtml.Node.source_location` exposes). The walk emits each node's own bytes and composes them: an element
copies its start-tag span, recurses, and copies its end-tag span; a text run copies its slice of the input while it is
still the zero-copy span the parse left. Because contiguous child spans tile the parent's content, concatenating the
pieces reproduces the original -- no separate whole-subtree copy is needed, and each clean node costs one ``memcpy``.
The walk is iterative, descending through first-child and ascending through parent pointers, so an arbitrarily deep tree
never grows the C stack.

Three edits are reflected without any bookkeeping, because the walk reads the tree's current state: an inserted element
carries no source location, so it reserializes canonically; a removed element is simply absent from the child list; and
an edited text run has been materialized off its span, so it re-escapes. The one edit a span cannot reveal is a changed
attribute *value* -- the start-tag bytes live in the source, independent of the attribute array -- so the mutation API
flags a located element's start tag when it sets or deletes an attribute, and the walk rebuilds that one tag from the
current attributes while leaving its end tag, its children, and its siblings verbatim.

An element the source never closed is the one place the walk writes more than the source held. What closed it is not
always written back in its place: the parser drops the ``<body>`` that breaks out of an ``<svg>`` and a second
``<select>``, foster parenting moves content ahead of its table, and an edit can remove the sibling whose start tag did
the closing. Such an element therefore goes without an end tag only where HTML makes the tag optional for the tree as it
stands -- the rule the minifier applies, so ``<li>one<li>two`` stays as written -- and a foreign element only when its
own ``/>`` closed it. Any other gets the end tag the parse implied, which keeps a reparse on the same tree. The rule
errs toward the end tag as it does for the minifier, with one difference: a formatting element such as ``<a>`` or
``<b>`` blocks leaving out an optional end tag inside it or right after it only when the source did not close it, so
``<li><a href=x>y</a><li>`` stays as written.

What round-trips byte for byte is therefore the tree that faithfully mirrors the source: input that parses without
implied elements or content reordering. A document that spells out its structure (``<html>``, ``<head>``, ``<body>``, an
explicit ``<tbody>``) reproduces exactly; a fragment reproduces through its children. Two normalizations the parser
itself performs are not reversible from the tree and so are not preserved: a lowercase ``<!doctype html>`` re-emits as
``<!DOCTYPE html>`` (keeping its public and system identifiers as the minified form does, since they choose the document
mode the rest of the source re-parses in), and a character reference the tokenizer resolved re-emits in its canonical
spelling (``&amp;``, ``&lt;``, ``&gt;``, ``&nbsp;``, and a carriage return as ``&#13;`` survive, since the escaper
re-encodes them; a legacy or numeric reference becomes its character). A text run whose source bytes hold a literal
``<`` or ``&`` -- a CDATA section in SVG or MathML, a stray ``<`` -- likewise re-emits escaped rather than copied, so
text never comes back as markup whatever an edit leaves around it. Where every byte must survive an error-recovering or
reordering parse, reach for the streaming rewriter, which sees the token stream the tree has already discarded.
