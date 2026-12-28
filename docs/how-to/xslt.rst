#########################
 Transform XML with XSLT
#########################

You have an XML document and an XSLT 1.0 stylesheet, and you want the transformed output. Parse both, then apply the
stylesheet.

********************
 Apply a stylesheet
********************

A stylesheet is itself XML, so read it with :func:`turbohtml.parse_xml`; the source is any parsed tree. Wrap the
stylesheet in :class:`turbohtml.transform.Transform` and call it with the source:

.. testcode::

    from turbohtml import parse_xml
    from turbohtml.transform import Transform

    style = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="html"/>'
        '<xsl:template match="/"><ul>'
        '<xsl:apply-templates select="list/item"><xsl:sort select="."/></xsl:apply-templates>'
        "</ul></xsl:template>"
        '<xsl:template match="item"><li><xsl:value-of select="."/></li></xsl:template>'
        "</xsl:stylesheet>"
    )
    convert = Transform(style)
    print(convert(parse_xml("<list><item>pear</item><item>apple</item></list>")))

.. testoutput::

    <ul><li>apple</li><li>pear</li></ul>

:class:`~turbohtml.transform.Transform` compiles the stylesheet once; call it on as many documents as you like. For a
one-off, :func:`turbohtml.transform.transform` does both steps in a single call.

*****************
 Pass parameters
*****************

A top-level ``xsl:param`` becomes a keyword argument. Each value is an XPath expression, so quote a string literal the
way lxml does:

.. testcode::

    style = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/>'
        '<xsl:param name="greeting" select="\'Hello\'"/>'
        '<xsl:template match="/"><xsl:value-of select="$greeting"/>, <xsl:value-of select="//name"/></xsl:template>'
        "</xsl:stylesheet>"
    )
    doc = parse_xml("<r><name>World</name></r>")
    print(Transform(style)(doc, greeting="'Hi'"))

.. testoutput::

    Hi, World

Text from a user or a file is not an expression. Wrap it in :func:`~turbohtml.transform.strparam`, which returns the
XPath literal for the string whatever quotes it holds; quoting it by hand lets a quote in the text end the literal and
run the rest as a query over the source document:

.. testcode::

    from turbohtml.transform import strparam

    print(Transform(style)(doc, greeting=strparam('It\'s "late"')))

.. testoutput::

    It's "late", World

*****************
 Choose a method
*****************

The stylesheet's ``xsl:output method`` picks the serialization: ``xml`` (the default, with a leading declaration unless
``omit-xml-declaration="yes"``), ``html`` (void elements stay open), or ``text`` (character data only). Without a
``method``, XSLT 1.0 section 16 picks ``html`` only when the document element is ``html`` in no namespace. An ``html``
element copied from an HTML parse is in the XHTML namespace, so that result is written as XML; declare ``<xsl:output
method="html"/>`` to write it as HTML. A malformed stylesheet, a bad expression, or a reference to an undeclared key or
template raises :exc:`ValueError`; an ``xsl:message`` with ``terminate="yes"`` raises :exc:`RuntimeError`.

Template calls, nested instructions, ``use-attribute-sets`` chains, ``xsl:key`` declarations whose ``use`` expressions
call ``key()`` on further keys, and the built-in template rules' descent into a deeply nested source document share a
nesting limit of 400 levels; deeper nesting raises :exc:`RecursionError`. On a thread with a small C stack the error
comes earlier, before the 400th level. Walk long lists with ``xsl:for-each`` instead of recursion.

An ``xsl:attribute-set`` whose ``use-attribute-sets`` chain leads back to itself raises :exc:`ValueError` when
:class:`~turbohtml.transform.Transform` compiles the stylesheet, even if no template applies it.

``xsl:comment`` puts a space after each ``-`` that another ``-`` follows or that ends the text, and
``xsl:processing-instruction`` puts one after each ``?`` that ``>`` follows, so data cannot end the node early. The
``html`` method puts a space before comment text that starts with ``>`` or ``->``.

The ``html`` method ends a processing instruction at its first ``>`` and has no escape for one, so a result holding such
a processing instruction raises :exc:`ValueError`.

The ``html`` method writes no CDATA section: it ignores ``cdata-section-elements`` and writes a CDATA section copied
from the source as escaped text. Outside ``svg`` and ``math`` an HTML parser reads ``<![CDATA[`` as a comment that ends
at the first ``>``, which would turn the rest of the section into markup. The ``xml`` method matches the listed names by
expanded name, using the namespaces in scope on each ``xsl:output``, and takes every ``xsl:output`` element's list.

A name that ``xsl:element``, ``xsl:attribute`` or ``xsl:processing-instruction`` computes at run time must be a QName,
or for a processing instruction a PITarget (not ``xml`` in any case). An attribute name must not be ``xmlns``, and only
an attribute with a ``namespace`` may use the ``xmlns`` prefix. The transform leaves out a node with any other name and
keeps an element's content in its place.

Only an edit gives a :func:`~turbohtml.parse_xml` document an element or attribute whose prefix no declaration binds,
such as ``element.attrs["p:x"] = "1"``. It has no namespace to declare, so ``xml`` output leaves it out the same way,
keeping an element's content in its place; ``html`` output writes the name as it is.

On an HTML source, ``namespace-uri()`` reports ``http://www.w3.org/1999/xhtml`` for an HTML element, and a stylesheet
prefix bound to that URI matches HTML elements in ``match``, ``select``, ``xsl:key`` and ``xsl:number`` patterns.
Unprefixed patterns match them as before. The ``elements`` of ``xsl:strip-space`` and ``xsl:preserve-space`` are
NameTests matched the same way, by expanded name, so ``h:div`` names HTML ``div`` elements and, on a
:func:`~turbohtml.parse_xml` source, ``b:p`` names ``<a:p>`` when both prefixes bind one URI, while an unprefixed ``p``
names no element in a default namespace. A prefix the stylesheet does not declare raises :exc:`ValueError`, as it does
in a pattern. ``xsl:copy`` and ``xsl:copy-of`` keep a copied element's expanded name, as XSLT 1.0 sections 7.5 and 11.3
require, so ``xml`` output declares the XHTML namespace on a copied HTML element, and an XML reader of the output finds
it there. The ``html`` method writes HTML elements in no namespace, as it did before. An ``xsl:element`` given
``namespace="{namespace-uri()}"`` puts the new element in the XHTML namespace and declares it.

An ``xsl:element`` puts the element in the namespace its ``namespace`` attribute gives and declares that namespace in
the output; the prefix of its name is only a hint. Without a ``namespace`` attribute, the element takes the namespace
the stylesheet binds to the name's prefix, or to the default namespace when the name has no prefix, and a prefix the
stylesheet does not declare raises :exc:`ValueError`.

The attribute axis of a :func:`~turbohtml.parse_xml` source leaves out its namespace declarations (see :doc:`xpath`), so
``xsl:copy-of select="@*"`` copies only the attributes. A copied attribute keeps its namespace: the transform declares
its prefix on the result element, or a fresh prefix when the element already binds that one to another URI. To copy the
declarations themselves, select the namespace nodes with ``namespace::*``. ``xsl:copy`` and ``xsl:copy-of`` of an
element copy its namespace nodes along with it:

.. testcode::

    style = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:q="urn:1">'
        '<xsl:output omit-xml-declaration="yes"/>'
        '<xsl:template match="/"><q:out><xsl:apply-templates select="*"/></q:out></xsl:template>'
        '<xsl:template match="e"><q:e><xsl:copy-of select="@*"/></q:e></xsl:template>'
        '<xsl:template match="f"><f><xsl:copy-of select="namespace::*"/></f></xsl:template>'
        "</xsl:stylesheet>"
    )
    print(Transform(style)(parse_xml('<e xmlns:q="urn:2" q:a="1"/>')))
    print(Transform(style)(parse_xml('<f xmlns:p="urn:2"/>')))

.. testoutput::

    <q:out xmlns:q="urn:1"><q:e xmlns:ns_1="urn:2" ns_1:a="1"/></q:out>
    <q:out xmlns:q="urn:1"><f xmlns:p="urn:2"/></q:out>

Copy namespace nodes before any attribute or child of the element. XSLT 1.0 erratum E25 makes these cases errors, and
each raises :exc:`ValueError`: a namespace node added after attributes or children, one whose prefix the element already
binds to another URI, and a default namespace node on an element in no namespace, such as ``f`` above when the source
declares a default namespace. Every element of an HTML source has a default namespace node, so on an HTML source
``<item><xsl:copy-of select="namespace::*"/></item>``, or an ``xsl:element name="{local-name()}"`` holding the same
copy, raises ``the default namespace node cannot be added to an element in no namespace``. Versions before this one
wrote output there. Copy ``namespace::*[name()]`` to leave the default node out, or create the element in the source
element's namespace with ``namespace="{namespace-uri()}"``.

On an HTML source an ``xmlns`` attribute is an ordinary attribute, so ``@*`` selects it. It declares nothing, so the
result element it is copied onto keeps its namespace. XML output cannot hold an attribute by that name without declaring
a namespace, so the ``xml`` method leaves it out, and so does the default method when it writes XML. The ``html`` method
writes it as it is, and it does not stop the default method from choosing ``html`` for an ``html`` document element in
no namespace.

The ``html`` method names an attribute in XLink ``xlink:`` plus its local name, as HTML's serialization algorithm does,
even where the result binds it with another prefix such as a generated ``ns_1``. Attribute text in no namespace copied
from an HTML parse under that name gives way to it. Where the result binds ``xlink`` to another namespace, the element
declares ``xmlns:xlink`` for XLink, so an XML reader of the output agrees. Each attribute that binding puts in its own
namespace moves to a generated prefix declared on the element, and an element below that still names one with ``xlink:``
declares the other binding again. Attribute text copied from an HTML parse under an ``xlink:`` name is in no namespace,
which no XML spelling gives, so an element that carries such text keeps the other binding, as does an element whose own
name uses ``xlink:``. The ``xml`` method keeps the prefix the result binds.

*********************
 Import a stylesheet
*********************

``xsl:import`` composes stylesheets across files. Because a parsed tree carries no location, pass the importing
stylesheet's path as ``base_url`` so each ``href`` resolves against it; the imported templates join at lower import
precedence, so the importer's own rules win a conflict.

.. testcode::

    import tempfile
    from pathlib import Path
    from turbohtml import parse_xml
    from turbohtml.transform import transform

    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder, "base.xsl")
        base.write_text(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            '<xsl:template match="a">[<xsl:value-of select="."/>]</xsl:template></xsl:stylesheet>',
            encoding="utf-8",
        )
        main = Path(folder, "main.xsl")
        main.write_text(
            '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
            '<xsl:output method="text"/><xsl:import href="base.xsl"/>'
            '<xsl:template match="/"><xsl:apply-templates select="r/a"/></xsl:template></xsl:stylesheet>',
            encoding="utf-8",
        )
        source = parse_xml("<r><a>x</a></r>")
        print(
            transform(
                parse_xml(main.read_text(encoding="utf-8")),
                source,
                base_url=str(main),
                import_root=Path(folder),
            )
        )

.. testoutput::

    [x]

Each call to ``transform()`` or a compiled ``Transform`` raises ``ValueError`` if it exceeds 100 million operations. The
count includes instructions, template calls, selected nodes and the work of the XPath expressions the stylesheet
evaluates, where walking about 32 nodes costs one operation. Set ``operation_limit`` on either API to lower the limit
for an untrusted stylesheet or raise it for a large document. Zero disables the limit. If the stylesheet declares a
parameter named ``operation_limit``, pass its value when calling the compiled ``Transform``.

Building the result counts toward the same limit: about eight characters of text cost one operation, and an element or
other node three. The result tree, together with the result tree fragments that variables and parameters hold and their
string values, may also take 1152 MiB of memory plus four times what the source document takes. A call that builds more
raises ``ValueError``, whatever ``operation_limit`` is. Adjacent text in the result is one text node, as in libxslt, so
under the ``xml`` method a ``cdata-section-elements`` element gets one CDATA section for each run of text.

Building an ``xsl:key`` costs an operation per matched node and per value its ``use`` expression gives. The key tables
and ``xsl:sort`` keys of a call share an allowance of 10 Mi characters plus the source document's length, and past it
the call raises ``ValueError``. Every element of a :func:`~turbohtml.parse_xml` tree has a namespace node per prefix in
scope, so a document that declares thousands of prefixes on its root makes ``//*/namespace::*`` far larger than the
document. The node-sets that enclosing ``xsl:for-each`` and ``xsl:apply-templates`` instructions and the variables and
parameters in scope hold may together keep 4,194,304 namespace nodes (64 MiB on a 64-bit build). Past that the call
raises ``ValueError``.

An untrusted stylesheet can name local files. The resolver rejects an ``href`` that maps to a UNC path
(``\\host\share\...`` or ``file:////host/share/...``), which on Windows reaches a remote host over SMB. Local paths
still resolve, so disable imports before accepting a stylesheet from outside the application, even if the caller passes
a ``base_url``:

.. testcode::

    untrusted = parse_xml(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="/">safe</xsl:template></xsl:stylesheet>'
    )
    convert = Transform(untrusted, allow_imports=False)
    print(convert(parse_xml("<r/>")))

.. testoutput::

    <?xml version="1.0"?>
    safe

The only features out of reach are locale-aware ``xsl:sort`` collation, ``id()`` over DTD-declared IDs, ``xsl:include``,
and ``document()``. For the design, see :doc:`/explanation/xslt`; for a port from lxml, see :doc:`/migration/lxml`.
