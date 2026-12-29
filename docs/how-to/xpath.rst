#########################
 Query a tree with XPath
#########################

Evaluate XPath 1.0 against a node with :meth:`~turbohtml.Node.xpath`, :meth:`~turbohtml.Node.xpath_one`, and
:meth:`~turbohtml.Node.xpath_iter`: the axes and node tests, ``$name`` variables, namespaces, the EXSLT function sets,
custom extensions, and the compiled :class:`turbohtml.XPath` object.

:meth:`~turbohtml.Node.xpath` evaluates an XPath 1.0 expression relative to a node and returns a list for a node-set
(elements, comments, and the document as nodes, attribute and ``text()`` values as ``str``, in document order), or the
matching ``float`` / ``str`` / ``bool`` for a scalar expression like ``count(...)`` or ``string(...)``. The return type
is that union, so narrow it with ``isinstance`` before iterating when a type checker is watching. Nodes from separate
trees, such as a detached subtree and the document, have no document order between them. They come back grouped by tree,
in the order each tree first occurs while the expression collects its nodes. :meth:`~turbohtml.Node.xpath_one` returns
the first result or ``None``, and :meth:`~turbohtml.Node.xpath_iter` returns an iterator. The engine supports the
structural axes, the ``name`` / ``*`` / ``node()`` / ``text()`` / ``comment()`` / ``processing-instruction()`` node
tests, predicates, the boolean, relational, and arithmetic operators, unions, and the complete XPath 1.0 core function
library:

.. testcode::

    import turbohtml

    doc = turbohtml.parse("<table><tr><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr></table>")
    print([td.text for td in doc.xpath("//td")])
    print(doc.xpath("//tr[2]/td[1]/text()"))
    print(doc.xpath("count(//td)"))
    print(doc.xpath_one("//td[. = '3']").text)

.. testoutput::

    ['1', '2', '3', '4']
    ['3']
    4.0
    3

An absolute path starts at the document root and a leading ``//`` rescans the whole document, so write ``.//`` for
descendants of the context node. For a node outside any document, such as an element built with ``Element(...)`` or one
held by a ``DocumentFragment``, the root is the top of that node's own tree, as DOM's ``getRootNode()`` defines it.
Migrating from ``lxml``, ``parsel``, or ``pyquery`` keeps your existing expressions.

An expression nests at most 64 levels and raises :class:`ValueError` past that, so the C stack it needs fits the default
thread stacks. On a thread sized near the smallest stack Python allows, it raises once the stack runs out instead. Each
parenthesized group, unary minus and operator in an arithmetic or comparison chain counts one level, and a function
call, a location path and a predicate count one more each. Chains of ``and``, ``or`` and ``|`` count once however long
they are.

A step from many context nodes along the ``following``, ``preceding``, ``ancestor``, ``descendant`` or sibling axes
walks the stretch the context nodes share once. A predicate that compares ``position()`` or ``last()`` with a fixed
value, such as ``[1]``, ``[last()]`` or ``[position() > 2 and position() < last()]``, is worked out from that walk. Any
other position test, such as ``[position() mod 2 = 0]`` or ``[position() = @n]``, reads the axis of each context node on
its own and raises :class:`ValueError` once one step has read more than 10,000,000 nodes that way.

Earlier releases had ``namespace-uri()`` return ``''`` for an HTML element. A query that told HTML elements apart from
foreign content by comparing with the empty string selects no HTML element now. Replace ``//*[namespace-uri()='']`` or
``//*[not(namespace-uri())]`` with ``//*[namespace-uri()='http://www.w3.org/1999/xhtml']``, or with ``//h:*`` or
``//*[self::h:*]`` and ``h`` bound to that URI, or name the elements with unprefixed tests such as ``//script``.

Two functions read the HTML document the way HTML means it, where ``lxml``'s legacy HTML parser returns nothing:
``lang()`` honors the HTML ``lang`` attribute (``lxml`` only consults ``xml:lang``), and ``namespace-uri()`` reports the
real namespace of every element of an HTML parse: ``http://www.w3.org/1999/xhtml`` for HTML elements, as the HTML and
DOM standards place them, and the SVG or MathML namespace for foreign content (``lxml.html`` trees report no namespace
for any of them). A prefix bound to the XHTML namespace matches HTML elements but not SVG or MathML ones:
``xpath('//h:div', namespaces={'h': 'http://www.w3.org/1999/xhtml'})``. An unprefixed name test such as ``div`` keeps
matching HTML elements, and also SVG and MathML elements of that local name, and a prefix bound to the empty URI matches
HTML elements too. Attributes of HTML elements stay in no namespace. XML output keeps these names: XSLT ``xml`` output,
``Html(xml=True)`` and ``canonicalize()`` declare the XHTML namespace on the HTML elements they write. ``xml:lang``
still counts where it is in the XML namespace: on an SVG or MathML element it overrides ``lang``, and an XML tree reads
only ``xml:lang``, as XPath 1.0 specifies. On a :func:`~turbohtml.parse_xml` tree, ``local-name()`` drops the prefix and
``namespace-uri()`` returns the URI the declarations in scope bind, so ``//*[local-name() = 'a']`` finds ``<q:a>``. An
SVG or MathML element moved there from an HTML parse keeps the namespace the parser gave it, whatever the declarations
around it bind. An adjusted attribute on it such as ``xlink:href`` keeps its namespace only while no declaration in
scope binds the prefix. Under an ancestor's ``xmlns:xlink="urn:o"``, name tests, ``namespace-uri()``, XSLT patterns and
the XML serializer all put it in ``urn:o``, because the tree records no difference between it and an attribute set under
that binding. The ``xmlns`` and ``xmlns:prefix`` attributes of any element an HTML parse made declare nothing in the XML
tree: they stay on its attribute axis, as in the HTML tree, and stay out of the namespace axis of the element and of the
XML elements below it.

A :func:`~turbohtml.parse_xml` tree keeps each ``xmlns`` and ``xmlns:prefix`` declaration in
:attr:`~turbohtml.Element.attrs` (see :doc:`/explanation/xml`), but the attribute axis leaves them out, as XPath 1.0
section 5.3 requires: ``@*``, ``attribute::*``, ``@xmlns`` and ``count(@*)`` see only the other attributes. An HTML tree
follows DOM Level 3 XPath instead, which leaves out only the attributes in the XMLNS namespace. The HTML parser puts
``xmlns`` and ``xmlns:xlink`` on an SVG or MathML element there, so the axis skips those two. An ``xmlns`` attribute on
an HTML element, or any other ``xmlns:prefix`` spelling, is an ordinary attribute and stays on the axis:

.. testcode::

    from turbohtml import parse_xml

    doc = parse_xml('<r xmlns="urn:d" xmlns:p="urn:p" p:x="1" y="2"/>')
    print(doc.xpath("count(/*/@*)"))
    print(doc.xpath("/*/@*"))
    print(sorted(doc.xpath_one("/*").attrs))

.. testoutput::

    2.0
    ['1', '2']
    ['p:x', 'xmlns', 'xmlns:p', 'y']

The namespace axis holds the namespaces in scope instead, as XPath 1.0 defines them: on a :func:`~turbohtml.parse_xml`
tree, one node per prefix the element and its ancestors declare, the nearest declaration winning and ``xmlns=""``
removing the default, plus the implicit ``xml`` namespace. ``name()`` of a namespace node is its prefix (empty for the
default namespace) and its string value the URI. On an HTML tree each element has two: ``xml``, and a default namespace
node for the namespace the parser put the element in (XHTML, SVG or MathML), since XPath 1.0 section 5.4 gives an
element one for the default namespace in scope. An ``xmlns:prefix`` attribute on an HTML element declares nothing, so it
adds none. ``lxml.html`` lists only ``xml``, so ``count(//namespace::*)`` there is half of what turbohtml counts.

Every element below a root that declares many prefixes has a namespace node per prefix, so ``//*/namespace::*`` can
select far more nodes than the document has. A step holds at most 4,194,304 namespace nodes (64 MiB on a 64-bit build),
and past that the evaluation raises :class:`ValueError`. A path that ends in a ``namespace::`` step without a predicate
holds no more than one element's namespace nodes when ``count()`` counts it, an existence test such as ``boolean()`` or
a predicate checks it, or ``string()``, ``number()``, ``string-length()``, ``normalize-space()``, ``name()``,
``local-name()`` or ``namespace-uri()`` reads its first node, so the cap does not apply there.

To select foreign content by namespace, bind each prefix to a URI through ``namespaces`` (the same argument ``lxml``
takes). A prefixed name test then matches an element whose namespace equals the bound URI and whose local name equals
the suffix, so ``//svg:rect`` finds the SVG rectangle while the unprefixed ``//rect`` keeps matching by name alone:

.. testcode::

    import turbohtml

    doc = turbohtml.parse("<svg><rect/><circle/></svg>")
    rects = doc.xpath("//svg:rect", namespaces={"svg": "http://www.w3.org/2000/svg"})
    print(len(rects))

.. testoutput::

    1

``svg:*`` matches every element, or on the attribute axis every attribute, in the namespace ``svg`` binds.

Pass ``$name`` variables as keyword arguments instead of formatting values into the expression string, so a value with
quotes or special characters cannot break the query:

.. testcode::

    import turbohtml

    doc = turbohtml.parse("<a href='/in'>in</a><a href='/out'>out</a>")
    print([a.text for a in doc.xpath("//a[@href=$href]", href="/out")])

.. testoutput::

    ['out']

A variable can also hold a node-set: bind a :class:`~turbohtml.Node` or any iterable of nodes (a prior
:meth:`~turbohtml.Node.xpath` result) and feed it back into a later expression instead of re-walking the tree. The
node-set joins path steps, ``count()``, unions, and predicates like any other node-set:

.. testcode::

    import turbohtml

    doc = turbohtml.parse("<table><tr><td>a</td><td>b</td></tr><tr><td>c</td></tr></table>")
    rows = doc.xpath("//tr")
    print([td.text for td in doc.xpath("$rows/td", rows=rows)])
    print(doc.xpath("count($rows)", rows=rows))

.. testoutput::

    ['a', 'b', 'c']
    2.0

The EXSLT ``re:test`` and ``re:replace`` functions work without registering a namespace. They take :mod:`re` pattern
syntax and match in time linear in the input, so a pattern such as ``(a+)+$`` cannot hang the process:

.. testcode::

    import turbohtml

    doc = turbohtml.parse("<a href='/p/12'>a</a><a href='/q'>b</a>")
    print([a.attrs["href"] for a in doc.xpath(r"//a[re:test(@href, '\d')]")])

.. testoutput::

    ['/p/12']

A subset of the XPath 2.0 string functions ported ``lxml``, ``elementpath``, and ``htmlquery`` expressions reach for is
built in alongside the 1.0 core: ``ends-with``, ``string-join(seq, sep)``, ``lower-case`` and ``upper-case`` (Unicode
case mapping), and the regex ``matches(input, pattern[, flags])`` and ``replace(input, pattern, repl[, flags])``.
``replace`` uses ``$1``-style group references and rewrites every match:

.. testcode::

    import turbohtml

    doc = turbohtml.parse("<ul><li>One</li><li>Two</li><li>Three</li></ul>")
    print(doc.xpath("string-join(//li, ', ')"))
    print(doc.xpath("upper-case(//li[1])"))
    print(doc.xpath("matches('2024-05-06', '\\d{4}-\\d\\d-\\d\\d')"))
    print(doc.xpath("replace('2024-05-06', '(\\d+)-(\\d+)-(\\d+)', '$3/$2/$1')"))

.. testoutput::

    One, Two, Three
    ONE
    True
    06/05/2024

``re:test``, ``re:replace``, ``matches`` and ``replace`` accept :mod:`re` pattern syntax, with these differences and
limits:

- Look-around, conditional and atomic groups, possessive quantifiers, ``\N{...}`` escapes and the ``(?a)`` flag raise
  :class:`ValueError`. A malformed pattern raises :exc:`re.error <re.PatternError>`.
- A pattern compiles to at most 655,360 instructions (10 MiB). A larger one, such as ``a{1000}{1000}``, raises
  :class:`ValueError`.
- ``replace`` and ``re:replace`` hold at most 10 MiB of capture slots, which grow with the compiled size times the group
  count.
- One XPath evaluation may add 16,777,216 characters (64 MiB) beyond its inputs through ``replace``, ``re:replace``,
  ``str:replace``, ``str:padding`` and ``string-join`` before it raises :class:`ValueError`. A replacement spends the
  characters its result has beyond its input, a ``string-join`` of ``n`` members spends the separator's length ``n - 2``
  times, and ``str:padding`` spends the characters beyond its pattern. Nested calls draw on the same allowance, and a
  predicate gets back what it spent on a node once that node is decided.
- One XPath evaluation may spend 10,000,000 matching steps plus 100 for each character it searches before it raises
  :class:`ValueError`. Matching spends one step at each position of the text it visits, one more for every eight states
  of the pattern alive there and, in a ``replace``, one for every 64 capture slots those states carry. Ordinary patterns
  stay far below 100 steps a character. A pattern with counted repeats nested inside each other, or a ``replace`` that
  scans the remaining text again after every match, can exceed that.
- Back-references such as ``(\w+) \1`` run on a backtracking matcher with 10 MiB for saved positions (655,360 on 64-bit
  builds and 873,813 on 32-bit builds). A back-reference costs a step for each character it compares, and each search
  spends two steps for each group in the pattern before it starts.
- One XPath evaluation keeps up to 64 compiled patterns for reuse, holding at most 220 MiB together besides the one in
  use: room for four patterns at every limit above. A pattern that does not fit is compiled again each time the
  expression returns to it.
- In ``replace``, ``$N`` takes the longest run of its digits that names a group and leaves the remaining digits as text.
  A single digit past the last group stands for nothing. ``re:replace`` reads ``\1`` and ``\g<name>`` instead.
- ``\B`` matches the empty string, and ``\b`` never does.

Register your own functions under ``extensions={(namespace, name): callable}`` (use ``None`` for the namespace to call
the function unprefixed). The callable receives a context whose ``context_node`` is the current node (an attribute's
owner element when the context is an attribute), then the evaluated arguments: a node-set arrives as a ``list`` holding
each node as a :class:`~turbohtml.Node` and each text or attribute node as its ``str`` value, and a string, number, or
boolean as the matching Python scalar. Returning a ``str``, number, or ``bool`` produces a scalar; returning a node or
an iterable of nodes produces a node-set that feeds later path steps and predicates, exactly as in ``lxml``. Like every
XPath node-set, it is in document order and holds each node once, whatever order and repeats the function returned:

.. testcode::

    import turbohtml
    from types import SimpleNamespace
    from turbohtml import Element


    def first_two(context: SimpleNamespace, nodes: list[Element]) -> list[Element]:
        return nodes[:2]


    doc = turbohtml.parse("<ul><li>a</li><li>b</li><li>c</li></ul>")
    result = doc.xpath("first_two(//li)/text()", extensions={(None, "first_two"): first_two})
    print(result)

.. testoutput::

    ['a', 'b']

Every element in a returned node-set must belong to the document being queried; returning one from another parse raises
``ValueError``. So does a node-set variable whose iterable moves the context node into another tree while it is read,
and a :class:`~turbohtml.Doctype` in a variable or a returned node-set, since the XPath data model has no doctype node.
Already-selected attributes retain their names and values across callbacks; later selections see current values, and
unions keep the first selected value for each owner and attribute name. The order in which an extension function is
called across context nodes is unspecified and may change between releases, so do not rely on it.

``extensions`` takes any :class:`~collections.abc.Mapping`. A ``dict`` is read each time a function is called, so a
function removed from it mid-query is no longer found. Any other mapping is copied once, when
:meth:`~turbohtml.Node.xpath` or :class:`~turbohtml.XPath` receives it, and an exception its iteration or lookup raises
propagates from that call.

Extension functions should not edit the tree being queried. An edit is memory-safe, and steps evaluated after it see the
edited tree, but node-sets the expression gathered before it are not refreshed: they keep removed nodes and miss added
ones.

When one expression runs over many nodes or documents -- a scraper looping rows, or one query across a corpus -- compile
it once with :class:`turbohtml.XPath` instead of re-parsing it on every :meth:`~turbohtml.Node.xpath` call. Bind
``smart_strings`` and ``extensions`` at construction, then call the object with a context node and any ``$name``
variables; it returns exactly what the matching :meth:`~turbohtml.Node.xpath` call would. The compiled object is
immutable and re-entrant, so one instance can be shared across threads.

.. testcode::

    import turbohtml

    doc = turbohtml.parse("<table><tr><td class='num'>1</td><td>x</td></tr><tr><td class='num'>2</td></tr></table>")
    cells = turbohtml.XPath(".//td[@class=$cls]")
    for row in doc.xpath("//tr"):
        print([td.text for td in cells(row, cls="num")])

.. testoutput::

    ['1']
    ['2']

The same built-in dispatch covers the EXSLT ``set:``, ``str:``, ``math:``, and ``date:`` namespaces, so the node-set,
string, numeric, and date helpers ``lxml`` gets from ``libexslt`` work without registering anything. ``set:`` operates
on node-sets (``difference``, ``intersection``, ``distinct``, ``has-same-node``, ``leading``, ``trailing``), ``str:``
builds strings (``replace`` literal-not-regex, ``concat``, ``padding``, ``align``), ``math:`` reduces node-sets and
numbers (``min``, ``max``, ``highest``, ``lowest``, ``abs``, ``power``), and ``date:`` reads fields out of an ISO
``YYYY-MM-DD`` string (``year``, ``month-in-year``, ``day-in-month``, ``day-in-week``, ``leap-year``):

.. testcode::

    import turbohtml

    doc = turbohtml.parse("<ul><li>3</li><li>1</li><li>1</li></ul>")
    print([li.text for li in doc.xpath("set:distinct(//li)")])
    print(doc.xpath("math:max(//li)"))
    print(doc.xpath("str:padding(3, '-')"))
    print(doc.xpath("date:year('2024-06-22')"))

.. testoutput::

    ['3', '1']
    3.0
    ---
    2024.0

``str:padding`` raises :exc:`ValueError` for a length above 100,000 characters, which bounds the allocation a length
read from document data can request.

``str:concat``, ``string-join``, ``set:distinct`` and ``id`` read the string-value of every member of a node-set. An
element's string-value is the text of all its descendants, so a member inside another member repeats text, and a set of
nested elements such as ``//div`` holds the innermost text once for each level. One call may gather 2,621,440 characters
(10 MiB) of such repeated text before it raises :exc:`ValueError`. Members that do not contain one another spend none of
it.

``str:tokenize`` and ``str:split`` are not built in: they would have to synthesize token nodes, and the engine's
node-sets only reference nodes that already exist in the tree. Likewise ``date:`` reads an explicit date string rather
than the implicit current date-time, so a query stays deterministic. Register either through ``extensions=`` if you need
it.
