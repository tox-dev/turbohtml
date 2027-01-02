###########
 Changelog
###########

.. towncrier-draft-entries:: Unreleased

.. towncrier release notes start

.. _release-1-20-0:

**********************
 v1.20.0 (2027-01-01)
**********************

.. _release-1-20-0-changes:

Changes
=======

- Compiling an XSD schema raises :class:`ValueError` for more content models that break Unique Particle Attribution
  through a counted particle, such as a sequence occurring twice around a repeated ``c`` then an optional ``c``
  (:pr:`3332`) by :user:`gaborbernat`.
- ``RelaxNG`` now raises ``ValueError`` when a ``data`` pattern has a ``param`` its datatype does not take, or a
  ``param`` value the facet does not allow, such as ``length`` on ``xsd:integer`` (:pr:`3331`) by :user:`gaborbernat`.
- ``XMLSchema`` now checks the facets of an ``xs:simpleContent`` restriction against the inline ``xs:simpleType`` it
  holds, refusing one that widens or changes a fixed facet of that type (:pr:`3334`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a restriction of ``xs:anySimpleType``, which XSD 1.0 lets no atomic type name as its base,
  including simple content that restricts an extension of it without an inline type (:pr:`3334`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a simple type's ``xs:restriction`` that has both a ``base`` attribute and an inline
  ``xs:simpleType``, where it ignored the inline type (:pr:`3334`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses an ``xs:restriction`` without a ``base`` attribute, unless it is a simple type's restriction
  that holds an inline ``xs:simpleType`` (:pr:`3334`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses an ``xs:simpleContent`` extension that holds a facet or an inline ``xs:simpleType``, where
  it applied the facet; narrow the content in an ``xs:restriction`` instead (:pr:`3334`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses an attribute reference whose declaration fixes a value when the reference states a
  ``default``, or a ``fixed`` value other than the declaration's (:pr:`3334`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses an inline ``xs:simpleType`` in an ``xs:simpleContent`` restriction that does not derive from
  the base's content type, such as ``xs:string`` under ``xs:int`` content (:pr:`3334`) by :user:`gaborbernat`.

.. _release-1-20-0-fixed:

Fixed
=====

- An ``xlink:href`` or other XLink attribute of an SVG element moved from an HTML parse into an XML tree stays in XLink
  under an ancestor's ``xmlns:xlink``, in XPath, XSLT, serialization and canonicalization (:pr:`3341`) by
  :user:`gaborbernat`.
- Markdown output keeps a list item's blocks inside it when the item's first line holds whitespace alone, and keeps a
  converted element's indented text out of the list before it (:pr:`3335`) by :user:`gaborbernat`.
- Markdown output keeps bold, italic and strikethrough around a list or quote nested past the indent limit, or a
  reversed or negatively numbered list, which its raw HTML block dropped (:pr:`3340`) by :user:`gaborbernat`.
- Markdown output writes a ``<code>`` element as plain code when a converter's own backtick span holds it, which showed
  its character references literally, as ``&#60;`` (:pr:`3333`) by :user:`gaborbernat`.
- Sanitizing moves whitespace and comments out of a ``<form>`` kept directly in a table to just after it, where a
  browser re-parsing the output puts them, so the output re-parses to the tree it describes (:pr:`3342`) by
  :user:`gaborbernat`.
- ``XMLSchema`` and ``RelaxNG`` now refuse a date or time whose timezone lies beyond ``+14:00`` or ``-14:00``, such as
  ``2000-01-01T00:00:00+15:00``, as Datatypes 3.2.7.3 requires (:pr:`3330`) by :user:`gaborbernat`.
- ``XMLSchema`` and ``RelaxNG`` now refuse a year of more than four digits that starts with a zero, such as ``02000``
  for ``xs:gYear``, as Datatypes 3.2.7.1 prohibits (:pr:`3330`) by :user:`gaborbernat`.
- ``XMLSchema`` and ``RelaxNG`` now refuse an ``xs:base64Binary`` value whose last character before the padding sets
  bits past the last octet, such as ``QR==``, as the Datatypes 3.2.16 grammar requires (:pr:`3330`) by
  :user:`gaborbernat`.
- ``XMLSchema`` now matches ``xs:QName`` and ``xs:NOTATION`` values against enumerations and fixed values by expanded
  name, so ``q:a`` equals ``p:a`` when both prefixes name one namespace (:pr:`3334`) by :user:`gaborbernat`.
- ``canonicalize()`` of a :func:`~turbohtml.parse_xml` tree keeps an SVG or MathML element moved in from an HTML parse
  in its own namespace, whatever ``xmlns`` declarations surround it (:pr:`3341`) by :user:`gaborbernat`.
- ``length``, ``minLength`` and ``maxLength`` on ``xs:hexBinary`` and ``xs:base64Binary`` now count octets, as Datatypes
  4.3.1 says, not characters, in ``XMLSchema`` and in ``RelaxNG`` data params (:pr:`3330`) by :user:`gaborbernat`.

.. _release-1-20-0-documentation:

Documentation
=============

- :func:`~turbohtml.parse_fragment` documents that a bare ``"svg"`` or ``"math"`` context is the HTML element of that
  name; ``"svg svg"`` and ``"math math"`` give the foreign context (:pr:`3341`) by :user:`gaborbernat`.

.. _release-1-20-0-security:

Security
========

- In a :func:`~turbohtml.parse_xml` tree, ``xmlns`` attributes of elements an HTML parse made no longer declare
  namespaces, so a moved ``<h:script xmlns:h="http://www.w3.org/1999/xhtml">`` no longer reads back as a script. Built
  elements still declare (:pr:`3341`) by :user:`gaborbernat`.
- Markdown output no longer leaves document code live in a converted element after an earlier result opened a code fence
  or raw HTML: its code spans become character references unless that fence still holds them (:pr:`3333`) by
  :user:`gaborbernat`.
- Markdown output writes a converted block element's text with character references in an HTML block its converter opens
  after an earlier block, where an escaped ``<img>`` went live (:pr:`3336`) by :user:`gaborbernat`.
- Markdown output writes a converted element's text with character references in an HTML block its converter opens after
  a tab or its own quote or list markers, where an escaped ``<img>`` went live (:pr:`3335`) by :user:`gaborbernat`.

.. _release-1-19-0:

**********************
 v1.19.0 (2026-12-29)
**********************

.. _release-1-19-0-changes:

Changes
=======

- On HTML sources, copying ``namespace::*`` onto an element in no namespace now raises :exc:`ValueError`, as it does on
  XML sources (XSLT erratum E25); copy ``namespace::*[name()]`` or create the element in the source's namespace
  (:pr:`3306`) by :user:`gaborbernat`.
- On HTML trees, XPath attribute tests in the XML or XLink namespace now match only names HTML puts there, on SVG and
  MathML elements, so ``//@xml:base``, which HTML leaves in no namespace, matches nothing (:pr:`3291`) by
  :user:`gaborbernat`.
- ``namespace-uri()`` of an HTML element in an HTML tree is now the XHTML URI, and an XHTML-bound prefix matches it;
  XPath filters comparing ``namespace-uri()`` with ``''`` no longer select HTML elements (:pr:`3295`) by
  :user:`gaborbernat`.

.. _release-1-19-0-fixed:

Fixed
=====

- Build again on illumos, the BSDs and other platforms whose threads do not report their stack bounds: the JavaScript
  minifier called a helper that exists only on Linux, macOS and Windows (:pr:`3319`) by :user:`gaborbernat`.
  (:issue:`3294`)
- A Markdown ``pre`` converter result that ends a ``textarea`` or another text element with an end tag such as
  ``</textarea x>`` now gets a plain end tag as well, so CommonMark readers show the rest (:pr:`3302`) by
  :user:`gaborbernat`.
- A doctype bound to an XPath variable or returned by an extension function now raises ``ValueError``: the XPath data
  model has no doctype node, and ``count()`` used to count it (:pr:`3288`) by :user:`gaborbernat`.
- A node-set an XPath extension function returns is now in document order and holds each node once, so ``count()`` no
  longer counts a repeated node, or two members of one text run, twice (:pr:`3288`) by :user:`gaborbernat`.
- A restriction of an ``XMLSchema`` simple type that states no ``whiteSpace`` now keeps its base's, as Datatypes 4.1.5
  requires; it fell back to the built-in type's and rejected values the base's collapse rule accepts (:pr:`3308`) by
  :user:`gaborbernat`.
- A schema whose ``targetNamespace`` is the XML Schema namespace can now use its own types by QName; a type there
  sharing a built-in type's name is a compile error (:pr:`3290`) by :user:`gaborbernat`.
- An SVG or MathML element moved from an HTML parse into a :func:`~turbohtml.parse_xml` tree, and its ``xlink:href``,
  now keep their namespace for XPath and XSLT, matching the declaration the XML serializer writes (:pr:`3291`) by
  :user:`gaborbernat`.
- An XSLT result whose root is a copied HTML-parsed ``html`` element now defaults to the ``xml`` output method, as XSLT
  1.0 section 16 asks for a namespaced root; ``<xsl:output method="html"/>`` still writes HTML (:pr:`3306`) by
  :user:`gaborbernat`.
- An ``xsl:attribute`` in XLink now replaces an ``xlink:href`` copied from an HTML parse onto the same element, rather
  than adding a second ``href`` in XLink that left XML output not namespace-well-formed (:pr:`3291`) by
  :user:`gaborbernat`.
- An ``xsl:import`` path swapped for a symbolic link outside ``import_root`` raises :class:`ValueError` on FreeBSD and
  NetBSD, as elsewhere, instead of :class:`OSError` (:pr:`3324`) by :user:`gaborbernat`.
- An abstract element declaration in an ``XMLSchema`` content model now takes no child, as the Unique Particle
  Attribution check already read it, so a child only it names fails the content model (:pr:`3308`) by
  :user:`gaborbernat`.
- Building from source uses a ``ninja`` already on the system and fetches the PyPI one only when there is none, so ``pip
  install turbohtml`` works on illumos and other platforms without a PyPI ``ninja`` wheel (:pr:`3325`) by
  :user:`gaborbernat`.
- Deeply nested input on a thread with a small stack raises :class:`RecursionError` on illumos, FreeBSD, NetBSD and
  OpenBSD, as on Linux, macOS and Windows, instead of crashing the process (:pr:`3324`) by :user:`gaborbernat`.
- Markdown output keeps a code block written as raw HTML on the line of a converter's backtick run when a backtick after
  it means the line opens no fence, not making the run a fence (:pr:`3298`) by :user:`gaborbernat`.
- Markdown output keeps a code span as a backtick span inside a code fence that a converter's result left open, instead
  of showing its raw ``<code>`` tags as text there (:pr:`3303`) by :user:`gaborbernat`.
- Markdown output keeps a converter's block in the list item it opens: in a loose list the writer put a blank line after
  the marker, which ended the item and left the block outside it (:pr:`3298`) by :user:`gaborbernat`.
- Markdown output keeps a converter's multi-line or block-level result inside its heading or link text, writing its line
  endings as spaces the way table cells already do, instead of ending the heading or link there (:pr:`3313`) by
  :user:`gaborbernat`.
- Markdown output keeps a list item's later blocks inside it when a converter's result starts the item with whitespace:
  the writer indents them to the column that whitespace moves the item's content to (:pr:`3312`) by :user:`gaborbernat`.
- Markdown output no longer hides the document after a converter result that leaves an HTML comment open in a quote or
  list item: the writer ends it with an empty comment, ``<!-->`` (:pr:`3298`) by :user:`gaborbernat`.
- Markdown output writes a code block as raw HTML when a converter puts text after its closing fence on the same line,
  which kept the fence open and showed that text as code (:pr:`3298`) by :user:`gaborbernat`.
- On 32-bit builds, an XPath step and an XSLT transform's held node-sets could keep twice the documented 4,194,304
  namespace nodes before raising ``ValueError``; the limit is now that count on every build (:pr:`3279`) by
  :user:`gaborbernat`.
- The XSLT ``html`` output method drops an ``xmlns`` attribute copied from an HTML parse unless it lands on an HTML
  element; on ``svg``, ``math`` or namespaced elements it reads as a declaration (:pr:`3284`) by :user:`gaborbernat`.
- The XSLT ``html`` output method no longer lets attribute text copied from an HTML parse, such as ``xmlns:p``, ``p:x``
  or ``xmlns``, replace a declaration or attribute the result element carries under the same name (:pr:`3284`) by
  :user:`gaborbernat`.
- The XSLT ``html`` output method no longer writes the generated ``xmlns:ns_N`` declaration for XLink once every
  attribute it served is written as ``xlink:local`` and no name uses it (:pr:`3292`) by :user:`gaborbernat`.
- The XSLT ``html`` output method now declares ``xmlns:xlink`` for XLink on an element whose ``xlink:href`` it writes
  while ``xlink`` is bound to another namespace, so XML readers no longer see a duplicate or misplaced attribute
  (:pr:`3297`) by :user:`gaborbernat`.
- The XSLT ``html`` output method now declares the namespace of SVG and MathML elements below an HTML element under a
  default namespace, as the ``xml`` method does (:pr:`3292`) by :user:`gaborbernat`.
- The XSLT ``html`` output method now writes an attribute in XLink as ``xlink:href``, not ``ns_1:href``, whatever prefix
  the result binds; copied ``xlink:href`` text gives way, and an ``xlink:href`` in another namespace moves to ``ns_N``
  (:pr:`3291`) by :user:`gaborbernat`.
- The type stubs for XPath variables and extension results now accept any node, as the runtime does, not only
  ``Element``; an ``extensions`` dict annotated with ``Element`` returns still type-checks (:pr:`3288`) by
  :user:`gaborbernat`.
- XML serialization (``Html(xml=True)``, ``inner_xml``, ``Policy(xml=True)``) and ``canonicalize()`` of HTML-parsed
  trees now declare ``xmlns="http://www.w3.org/1999/xhtml"`` on the first HTML elements written and on those below SVG
  or MathML, which had ``xmlns=""``. ``etree.tostring`` is unchanged (:pr:`3306`) by :user:`gaborbernat`.
- XPath ``namespace-uri()`` and ``local-name()`` follow HTML's adjusted foreign attributes, such as ``xlink:href`` on
  ``svg``, and XSLT copies keep them in XLink instead of a namespace the source or stylesheet binds ``xlink`` to
  (:pr:`3284`) by :user:`gaborbernat`.
- XPath and XSLT read a CDATA section of an XML document as text: ``string()``, ``text()`` and transforms no longer drop
  it, and adjacent text and CDATA form one text node (:pr:`3283`) by :user:`gaborbernat`.
- XPath gives an HTML-parsed element a default namespace node for its namespace, and XSLT copies of HTML elements stay
  in XHTML: the ``xml`` output method now writes ``xmlns="http://www.w3.org/1999/xhtml"`` on them (:pr:`3306`) by
  :user:`gaborbernat`.
- XSLT XML output declares the SVG or MathML namespace of a copied ``svg`` or ``math`` element inside ``template``
  content or a copied document node, instead of writing it in no namespace (:pr:`3284`) by :user:`gaborbernat`.
- XSLT ``html`` output now gives an SVG or MathML element copied from an HTML parse under a default namespace, and HTML
  elements inside it, the declarations ``xml`` output gives; neither repeats the default in scope (:pr:`3291`) by
  :user:`gaborbernat`.
- XSLT ``xsl:strip-space`` and ``xsl:preserve-space`` match element names by expanded name, as patterns do: ``h:div``
  names HTML ``div``, ``b:p`` matches ``<a:p>`` when both prefixes bind one URI, and ``p`` skips default-namespace
  elements (:pr:`3295`) by :user:`gaborbernat`.
- XSLT copies of HTML-parsed elements no longer take namespace declarations from ``xmlns:*`` attributes on the element
  or its ancestors: an HTML parse declares nothing, so copies carry only the attributes copied (:pr:`3284`) by
  :user:`gaborbernat`.
- XSLT copies of HTML-parsed elements no longer treat their ``xmlns`` attribute as a namespace declaration, so XML
  output keeps the copies, and their descendants, in no namespace (:pr:`3284`) by :user:`gaborbernat`.
- XSLT copies of HTML-parsed names with a colon, such as ``foo:x``, ``xmlns:foo`` or ``<p:bar>``, bind no namespace: XML
  output leaves such attributes out and writes such an element's content in its place (:pr:`3284`) by
  :user:`gaborbernat`.
- XSLT leaves the doctype out of the root's children when it applies templates to them, so ``position()`` and ``last()``
  no longer count it; XPath has no doctype node (:pr:`3283`) by :user:`gaborbernat`.
- XSLT match patterns with a prefix the stylesheet declares no longer fail on an HTML source, and prefixed XPath
  attribute tests bound to XLink now match adjusted foreign attributes such as ``xlink:href`` on SVG (:pr:`3291`) by
  :user:`gaborbernat`.
- XSLT writes a stylesheet CDATA section inside ``xsl:text`` instead of dropping it, and strips whitespace in stylesheet
  text only when the adjacent CDATA sections hold whitespace too, as one text node (:pr:`3283`) by :user:`gaborbernat`.
- ``Node.strings`` no longer yields an empty string for an empty CDATA section (:pr:`3288`) by :user:`gaborbernat`.
- ``XMLSchema`` also refuses an ``xs:attributeGroup`` without ``ref`` directly in a complex type or its derivation,
  where XSD 1.0 allows only a reference, instead of skipping it (:pr:`3290`) by :user:`gaborbernat`.
- ``XMLSchema`` and ``RelaxNG`` built from an element embedded in another document, such as a schema inside a WSDL, now
  resolve names against the namespace declarations of its ancestors instead of failing (:pr:`3281`) by
  :user:`gaborbernat`.
- ``XMLSchema`` checks Element Declarations Consistent in time and memory linear in the schema for shared groups, base
  types and substitution groups, keeps no tables after compiling, and raises ``ValueError`` past a documented work limit
  (:pr:`3290`) by :user:`gaborbernat`.
- ``XMLSchema`` collapses whitespace around a QName in ``ref``, ``type``, ``base``, ``substitutionGroup`` and
  ``itemType``, so ``type=" xs:int "`` resolves, and refuses a QName with an empty prefix such as ``":e"`` (:pr:`3281`)
  by :user:`gaborbernat`.
- ``XMLSchema`` collapses whitespace in ``elementFormDefault`` and ``attributeFormDefault`` and refuses a value other
  than ``qualified`` or ``unqualified``, instead of treating anything but an exact ``qualified`` as unqualified
  (:pr:`3290`) by :user:`gaborbernat`.
- ``XMLSchema`` honors ``form`` on a local ``xs:element`` declaration: ``form="qualified"`` puts the element in the
  target namespace and ``form="unqualified"`` in none, whatever ``elementFormDefault`` says (:pr:`3281`) by
  :user:`gaborbernat`.
- ``XMLSchema`` no longer refuses an ``xs:group`` without ``ref`` inside ``xs:appinfo`` or ``xs:documentation``, or as a
  group definition in ``xs:redefine`` (:pr:`3290`) by :user:`gaborbernat`.
- ``XMLSchema`` now accepts hour 24 in ``xs:dateTime`` and ``xs:time`` as ``24:00:00``, the end of the day, as Datatypes
  3.2.7.1 allows (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now gives each content model its own Unique Particle Attribution allowance, so one very large model
  compiles unchecked without switching the check off for the types defined after it (:pr:`3305`) by :user:`gaborbernat`.
- ``XMLSchema`` now holds a value to the ``enumeration`` of every restriction it passes through, not just one of them,
  so a restriction that narrows its base's enumeration takes effect (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now holds mixed content under a ``fixed`` value, ``xs:anyType`` included, to that value: no child
  elements, and text equal to it as written (:pr:`3308`) by :user:`gaborbernat`.
- ``XMLSchema`` now matches an enumeration by value, so ``01`` is one of an ``xs:int`` enumeration of ``1``, and a
  restriction may restate a base enumeration value written another way (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now reads every base of a simple type that derives through more than 40 others, where it read the rest
  of the chain as a string (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses ``default`` or ``fixed`` on an element reference, an attribute with both, and a ``default``
  on an attribute whose ``use`` is not ``optional`` (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a ``default`` or ``fixed`` value its element or attribute type does not allow, such as
  ``default="x"`` on ``xs:int``, with a QName value's prefix bound where it is written (:pr:`3317`) by
  :user:`gaborbernat`.
- ``XMLSchema`` now refuses a ``default`` or ``fixed`` value on an element or attribute of type ``xs:ID`` or one derived
  from it (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a ``fixed`` attribute on ``xs:pattern`` or ``xs:enumeration``, which have no fixed property
  (Datatypes 4.3.4, 4.3.5) (:pr:`3308`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a bound that is no value of the built-in type a restriction derives from, such as
  ``maxInclusive="x"`` on ``xs:int`` (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a content model where two particles could take the same child (Unique Particle Attribution);
  before, validation accepted it and picked one of them (:pr:`3304`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a content model whose elements of one name have different types, through groups, extension
  and substitution groups, as XSD 1.0 Element Declarations Consistent requires (:pr:`3290`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a facet whose ``fixed`` attribute is not an ``xs:boolean``, such as ``fixed="yes"``, as it
  already does for ``abstract``, ``nillable`` and ``mixed`` (:pr:`3304`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a named ``xs:group`` that holds no ``xs:all``, ``xs:choice`` or ``xs:sequence``; it used to
  compile as content that matches nothing (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a particle whose ``minOccurs`` exceeds its ``maxOccurs`` when both lie past 2147483647, and
  names such counts as stated in the error (:pr:`3308`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a particle whose ``minOccurs`` is greater than its ``maxOccurs``, such as ``maxOccurs="0"``
  with the default ``minOccurs`` of 1, as XSD 1.0 requires (p-props-correct); such a particle used to match nothing
  (:pr:`3304`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a restriction that gives a facet its base fixes (``fixed="true"``, or ``fractionDigits`` of
  the integer types) another value, as Datatypes 4.3 requires (:pr:`3308`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a restriction that states a facet its base does not have, such as ``length`` on ``xs:int``,
  a bound on a list, or ``whiteSpace`` on a union (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses a restriction whose ``whiteSpace``, length, bound or digit facets widen its base's value
  space, the integer types' built-in bounds included. Enumeration values are not checked against the base (:pr:`3308`)
  by :user:`gaborbernat`.
- ``XMLSchema`` now refuses an ``enumeration`` value that is no value of the base type, the base's own facets included,
  such as ``x`` on ``xs:int`` or a value outside the base's enumeration (:pr:`3317`) by :user:`gaborbernat`.
- ``XMLSchema`` now refuses an ``xs:whiteSpace`` facet whose value is missing or not ``preserve``, ``replace`` or
  ``collapse``, and reads a value written with surrounding spaces, such as ``" collapse "``, as that rule (:pr:`3304`)
  by :user:`gaborbernat`.
- ``XMLSchema`` now refuses an element declaration with both ``default`` and ``fixed``, or with either on a type whose
  content is neither simple nor mixed content that can be empty (:pr:`3308`) by :user:`gaborbernat`.
- ``XMLSchema`` now validates an element with no content against its declaration's ``default``, as the type it has reads
  it, instead of against the empty string (:pr:`3308`) by :user:`gaborbernat`.
- ``XMLSchema`` reads ``mixed=" 1 "`` and the other ``xs:boolean`` forms on ``mixed``, and refuses ``abstract``,
  ``nillable`` or ``mixed`` values other than ``true``, ``false``, ``1`` or ``0`` (:pr:`3290`) by :user:`gaborbernat`.
- ``XMLSchema`` refuses ``form`` on a global ``xs:element`` or ``xs:attribute`` declaration and on one with ``ref``, as
  XSD 1.0 requires, instead of ignoring it (:pr:`3281`) by :user:`gaborbernat`.
- ``XMLSchema`` refuses an ``xs:attributeGroup`` without ``ref`` nested inside an attribute group or group definition,
  where XSD 1.0 allows only a reference, instead of ignoring it (:pr:`3290`) by :user:`gaborbernat`.
- ``XMLSchema`` resolves ``ref``, ``type``, ``base``, ``itemType`` and ``memberTypes`` as QNames: a name whose prefix is
  undeclared, or that resolves outside the target namespace, is a compile error instead of matching by local name
  (:pr:`3281`) by :user:`gaborbernat`.
- ``XMLSchema`` validates a child that an ``xs:any`` wildcard consumes against the global declaration of its name, not a
  local declaration of the same name in the content model (:pr:`3290`) by :user:`gaborbernat`.
- ``XMLSchema`` validation now assesses a child against the declaration of the particle that takes it, not the first
  declaration of its name, so an abstract or differently nillable global no longer overrides a local one (:pr:`3308`) by
  :user:`gaborbernat`.
- ``XMLSchema`` whitespace-collapses ``form`` on ``xs:element`` and ``xs:attribute``, so ``form=" qualified "``
  qualifies the declaration, and refuses any value other than ``qualified`` or ``unqualified`` instead of reading it as
  unqualified (:pr:`3281`) by :user:`gaborbernat`.
- ``canonicalize()`` of an XML tree holding two empty ``xmlns:p`` declarations of one prefix, such as moved HTML
  elements carry, no longer passes a null pointer to ``memcmp``, which undefined-behaviour sanitizers stop on
  (:pr:`3311`) by :user:`gaborbernat`.
- ``extensions`` now accepts any :class:`~collections.abc.Mapping`, as the type stubs say, not only a ``dict``; another
  mapping is copied once per call, or once per compiled :class:`~turbohtml.XPath` (:pr:`3289`) by :user:`gaborbernat`.
- ``text()`` and ``node()`` now read adjacent text an XPath extension function creates mid-query as one text node, as
  they do for text that was adjacent before the query (:pr:`3288`) by :user:`gaborbernat`.
- ``text``, ``strings``, ``stripped_strings``, ``find_all(text=...)`` and the ElementTree ``text``, ``tail``,
  ``itertext()`` and ``text_content()`` include CDATA sections, which the DOM reads as text, instead of dropping them
  (:pr:`3283`) by :user:`gaborbernat`.
- ``xsl:attribute`` in the XML namespace writes the ``xml`` prefix, instead of binding a generated ``ns_N`` prefix to
  that namespace, which XML output then dropped (:pr:`3284`) by :user:`gaborbernat`.
- ``xsl:attribute`` with a ``namespace`` attribute names the attribute by the local part alone: ``p:xmlns`` in no
  namespace is skipped instead of written as a default namespace declaration, and ``xmlns:p`` writes ``p`` (:pr:`3284`)
  by :user:`gaborbernat`.

.. _release-1-19-0-documentation:

Documentation
=============

- The XPath guide now says that an adjusted attribute such as ``xlink:href``, moved into an XML tree that binds its
  prefix, takes that binding in XPath, XSLT and XML output alike (:pr:`3292`) by :user:`gaborbernat`.
- The XSLT how-to now says what ``xml`` and ``html`` output do with an element or attribute whose prefix no declaration
  binds, which only an edit to a :func:`~turbohtml.parse_xml` document creates (:pr:`3291`) by :user:`gaborbernat`.

.. _release-1-19-0-security:

Security
========

- A Markdown code span in a converted element becomes ``<code>`` HTML when an earlier result in its paragraph ends a
  line on an unpaired backtick, which paired with the span and made its code live (:pr:`3301`) by :user:`gaborbernat`.
- A Markdown code span in the block after a converted block becomes ``<code>`` HTML when the converter left a backtick
  unpaired and only a line ending separates the blocks, as in a tight list item (:pr:`3302`) by :user:`gaborbernat`.
- Markdown output no longer leaves document code live where converter backticks or backslashes break a code span inside
  raw HTML a converter left open; it becomes character references, placed after any enclosing tag (:pr:`3314`) by
  :user:`gaborbernat`.
- Markdown output now writes the code spans a converter's backticks break as HTML after raw HTML that converter closed,
  or next to a code fence run, where an escaped ``<img>`` in them went live (:pr:`3310`) by :user:`gaborbernat`.
- Markdown output writes a code block as raw HTML when a converter's result that holds its input once and unchanged
  breaks the writer's fence around it, which let the block's text render as Markdown (:pr:`3285`) by
  :user:`gaborbernat`.
- Markdown output writes a code block as raw HTML when an earlier result inside the same converted element left a fence
  open, which let the block's text render as Markdown (:pr:`3286`) by :user:`gaborbernat`.
- Markdown output writes a code span as ``<code>`` HTML again when a converter's result ends on a backtick after a code
  block earlier in the document, which had left the span's code live (:pr:`3303`) by :user:`gaborbernat`.
- Markdown output writes a code span inside a converted element as inline ``<code>`` HTML when backticks or a backslash
  in the converter results around it could break it and turn its code into live markup (:pr:`3301`) by
  :user:`gaborbernat`.
- Markdown output writes a converted element's text with character references inside raw HTML its converter opens, an
  HTML block, tag, comment or raw text element, where an escaped ``<img>`` or quote went live (:pr:`3315`) by
  :user:`gaborbernat`.
- The result of a Markdown converter for ``pre`` that puts its text in raw HTML, such as ``"<div>\n" + content``, now
  shows the code as a ``<pre><code>`` element, not as live HTML (:pr:`3301`) by :user:`gaborbernat`.
- XML output of an HTML tree no longer writes its ``xmlns:p`` attributes as namespace declarations, which let
  ``<h:script xmlns:h="http://www.w3.org/1999/xhtml">`` read back as a script element; such prefixed names are now left
  out (:pr:`3309`) by :user:`gaborbernat`.
- XML output of an HTML tree now leaves out ``xml:`` and ``xlink:`` names the parser keeps in no namespace, such as
  ``<xlink:script>`` or ``xml:base`` on ``<p>``, which an XML reader read as namespaced (:pr:`3311`) by
  :user:`gaborbernat`.

.. _release-1-19-0-performance:

Performance
===========

- The XSLT ``html`` output method checks where to keep ``xmlns`` attributes copied from an HTML parse in time linear in
  the result, instead of walking every ancestor per attribute (:pr:`3284`) by :user:`gaborbernat`.
- XSLT literal result elements under a stylesheet element declaring many prefixes now take linear time: each checked
  every inherited namespace against the result, so 16,000 prefixes and elements took five seconds (:pr:`3292`) by
  :user:`gaborbernat`.
- ``XMLSchema`` resolves each ``memberTypes`` and ``itemType`` name once while it reads the schema, so a deeply nested
  schema with many unions or lists no longer compiles in time that grows with depth times count (:pr:`3281`) by
  :user:`gaborbernat`.
- ``XMLSchema`` validation now resolves a substitution group member in steps independent of how many heads its chain
  passes through, in sequences, choices and ``xs:all`` alike (:pr:`3308`) by :user:`gaborbernat`.

.. _release-1-18-2:

**********************
 v1.18.2 (2026-12-27)
**********************

.. _release-1-18-2-fixed:

Fixed
=====

- :class:`~turbohtml.Minify` keeps every tag inside ``textarea``, ``title`` and other elements whose content a reparse
  reads as text, so leaving out an optional ``body`` or ``rp`` tag no longer changes that text (:pr:`3271`) by
  :user:`gaborbernat`.
- HTML output no longer writes a nameless ``</>`` end tag for a template moved into a raw-text element when its content
  ends in a raw-text element holding markup, or in a comment ``Minify`` strips (:pr:`3271`) by :user:`gaborbernat`.
- HTML output writes a ``style`` or other raw-text element's text literally after an end tag inside a ``select``, as the
  parser reads select content by the rules around it, rather than escaping it (:pr:`3271`) by :user:`gaborbernat`.
- XSLT ``cdata-section-elements`` now matches expanded names and joins every ``xsl:output`` list; the ``html`` method
  writes no CDATA section, so a copied one is escaped text (:pr:`3268`) by :user:`gaborbernat`.
- XSLT now raises ``ValueError`` for a namespace node copied after attributes, one rebinding a prefix the element binds,
  and a default namespace node on an element in no namespace, per erratum E25 (:pr:`3268`) by :user:`gaborbernat`.
- ``Minify`` leaves out optional end tags after a ``style`` or other raw-text element whose last child is a formatting
  element such as ``b``: a reparse reads that child as text (:pr:`3271`) by :user:`gaborbernat`.
- ``Minify`` writes the markup a ``textarea``, ``title``, escaped raw-text element, or foreign element read as one holds
  as ``serialize()`` does, with quoted attributes and uncollapsed spaces, since a reparse reads it as text (:pr:`3271`)
  by :user:`gaborbernat`.
- ``XMLSchema`` and ``RelaxNG`` raise :exc:`RecursionError` instead of crashing when compiled from deep C recursion on a
  small thread stack under CPython 3.13 or older (:pr:`3269`) by :user:`gaborbernat`.
- ``XMLSchema`` raises ``ValueError`` for an ``xs:complexContent`` with no ``xs:extension`` or ``xs:restriction`` child,
  which the schema for schemas forbids, instead of compiling it as empty content (:pr:`3269`) by :user:`gaborbernat`.
- ``XMLSchema`` raises ``ValueError`` for an ``xs:simpleContent`` with no ``xs:extension`` or ``xs:restriction`` child,
  which the schema for schemas forbids, instead of compiling it as content of any text (:pr:`3273`) by
  :user:`gaborbernat`.
- ``XMLSchema`` raises ``ValueError`` for simple types whose restrictions lead back to themselves, which XSD 1.0
  forbids, instead of compiling them as restrictions of ``xs:anySimpleType`` (:pr:`3269`) by :user:`gaborbernat`.
- ``XMLSchema`` raises ``ValueError`` when a complex type extends a simple type by ``xs:simpleContent`` and the simple
  type's ``final`` (or the schema's ``finalDefault``) names ``extension`` or ``#all`` (:pr:`3269`) by
  :user:`gaborbernat`.
- ``XMLSchema`` resolves a ``substitutionGroup`` QName by namespace too: a head named through a prefix bound to another
  namespace, or to none, raises ``ValueError`` instead of matching a target-namespace element by local name (:pr:`3269`)
  by :user:`gaborbernat`.
- ``XMLSchema`` validates a child that a strict ``xs:any`` matches against its ``xsi:type`` when no global declaration
  names it, as XSD 1.0 allows, instead of reporting it undeclared (:pr:`3269`) by :user:`gaborbernat`.

.. _release-1-18-2-security:

Security
========

- A converter result that puts whitespace after a list item marker no longer lets a code block's ``[x]:`` line become a
  link reference definition once the item's wider content column leaves the fence outside it (:pr:`3270`) by
  :user:`gaborbernat`.
- A converter that drops or replaces its children no longer lets the document text after it become the title of a link
  reference definition that an earlier converter's result left open (:pr:`3270`) by :user:`gaborbernat`.
- HTML output escapes ``style`` and other raw-text elements' text after a ``table`` nested outside a cell, whose start
  tag closes the outer table on reparse and let an end tag close outer MathML content (:pr:`3271`) by
  :user:`gaborbernat`.
- HTML output escapes ``style`` and other raw-text elements' text where a start tag the parser ignores, such as ``td``
  outside a table, inside SVG or MathML lets an end tag close outer foreign content (:pr:`3271`) by :user:`gaborbernat`.
- HTML output escapes ``style`` and other raw-text elements' text where an ``input`` or nested ``select`` closes an open
  ``select`` on reparse, which let an end tag close outer MathML or SVG content (:pr:`3271`) by :user:`gaborbernat`.
- HTML output escapes a raw-text element's text inside an ``xmp`` or other raw-text element that a reparse may read in
  SVG or as raw text, such as one after a ``colgroup`` that closes a ``caption`` (:pr:`3271`) by :user:`gaborbernat`.
- HTML output escapes comment and processing-instruction data spelling the end tag of a MathML or SVG ``style``,
  ``script`` or similar element a reparse may read as HTML, where it ended the element (:pr:`3271`) by
  :user:`gaborbernat`.
- HTML output escapes raw-text elements' text where a start tag closes the HTML elements on a MathML or SVG integration
  point and a later end tag of its name closes it on reparse (:pr:`3271`) by :user:`gaborbernat`.
- HTML output escapes raw-text elements' text where template content starting with a non-table tag ignores a later
  ``td`` or other table part, which let an end tag close outer SVG or MathML content (:pr:`3271`) by
  :user:`gaborbernat`.
- Markdown output escapes a ``]:`` that a converter's result inside link text writes, which, with the writer's ``](``
  after it, turned the paragraph into a link reference definition (:pr:`3270`) by :user:`gaborbernat`.
- Markdown output escapes a link reference definition in a code block's text when a converter's result breaks the
  block's fence around it, such as with a quote or list marker (:pr:`3270`) by :user:`gaborbernat`.
- Markdown output escapes the quote or parenthesis of document text that follows a converter's result ending a link
  reference definition's destination, which made that text the definition's title (:pr:`3270`) by :user:`gaborbernat`.
- Markdown output no longer lets a link's second ``]:`` code span, or one after emphasis written as raw HTML, end the
  link's label and make the paragraph a link reference definition (:pr:`3270`) by :user:`gaborbernat`.
- Markdown output no longer takes a character after an escaped backslash for escaped, which let a link whose ``]:`` code
  span came before ``\(`` read as a link reference definition (:pr:`3270`) by :user:`gaborbernat`.
- Markdown output writes a link's ``]:`` code span as raw HTML when a converter's result began the link's line, such as
  with a list or quote marker, which made the paragraph a link reference definition (:pr:`3270`) by :user:`gaborbernat`.
- Markdown output writes each ``]:`` code span in text handed to a converter as raw HTML, as the converter may put a
  ``[`` before it and make its text a link reference definition's destination (:pr:`3270`) by :user:`gaborbernat`.
- XSLT checks the result tree memory limit before building a long attribute, comment or processing instruction value or
  copying a large fragment, so a rejected transform no longer peaks near 2 GB (:pr:`3268`) by :user:`gaborbernat`.

.. _release-1-18-2-performance:

Performance
===========

- Markdown output with converters reads a line that starts with a tag, such as a raw ``<code>`` span, for an HTML block
  name in a handful of comparisons instead of one per name (:pr:`3270`) by :user:`gaborbernat`.
- ``XMLSchema`` keeps one bit per substitution group member and head on its chain instead of a copy of the member per
  head: 100,000 members under a 100-head chain now compile in 64 MB instead of 440 MB (:pr:`3269`) by
  :user:`gaborbernat`.
- ``XMLSchema`` looks a child up by name in an ``xs:choice`` of single elements and in a large content model, so 16,000
  children of a 16,000-branch choice validate in 3 ms instead of 3.7 s (:pr:`3269`) by :user:`gaborbernat`.

.. _release-1-18-1:

**********************
 v1.18.1 (2026-12-25)
**********************

.. _release-1-18-1-fixed:

Fixed
=====

- XSLT ``html`` output keeps the namespace declarations of result elements and writes an element in a namespace other
  than XHTML as XML, without the HTML void, raw-text and ``head`` rules (:pr:`3262`) by :user:`gaborbernat`.
- ``RelaxNG`` and ``XMLSchema`` validation raises ``RecursionError`` instead of crashing when called with little C stack
  left, such as deep inside a C recursion on a small thread stack under Python 3.13 and older (:pr:`3263`) by
  :user:`gaborbernat`.

.. _release-1-18-1-security:

Security
========

- HTML output escapes the text of a ``script``, ``style`` or other raw-text element wherever writing it literally would
  reparse as different markup, and drops the end tag of a same-named element nested in raw text (:pr:`3261`) by
  :user:`gaborbernat`.

.. _release-1-18-0:

**********************
 v1.18.0 (2026-12-25)
**********************

.. _release-1-18-0-added:

Added
=====

- Set ``operation_limit`` on ``transform()`` or ``Transform`` to bound the work per call, its XPath evaluation included.
  XSLT raises ``ValueError`` after 100 million operations by default. Zero disables the limit (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2825`)

.. _release-1-18-0-changes:

Changes
=======

- RELAX NG raises :exc:`ValueError` when repeated ambiguous matches exhaust the document’s validation budget
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2645`)
- A shared XPath ``preceding`` walk raises :exc:`RuntimeError` if a predicate edits the tree, even by appending
  elsewhere, instead of crashing the interpreter when a later context is removed (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2672`)
- ``annotation_tags()`` now escapes ``&``, ``<`` and ``>`` in text and rejects labels that are invalid XML names
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2686`)
- ``serialize_iter()`` raises ``RuntimeError`` if character data changes between chunks (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2695`)
- XML Schema now checks ``minOccurs`` and ``maxOccurs`` at compile time and accepts leading plus signs and whitespace
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2712`)
- :meth:`~turbohtml.Node.find` and :meth:`~turbohtml.Node.find_all` raise :exc:`ValueError` when a nonliteral text
  filter reads over 67,108,864 characters of candidates nested inside 512 or more other candidates, which parsed HTML
  never reaches (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2760`)
- XML Schema compilation now rejects a simple content restriction whose inline list or union replaces an atomic type
  other than ``xs:string`` or ``xs:anySimpleType`` (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2769`)
- Overlapping row and column spans now count toward the table expansion limit (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2772`)
- Nested character class subtraction now counts each comparison toward the schema pattern step limit (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2774`)
- The XML Schema expansion limit now counts ``xs:any`` and ``xs:anyAttribute`` in referenced groups (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2779`)
- RELAX NG compiles wide name choices without exhausting the C stack when names share a priority. Compilation raises
  :exc:`ValueError` if the name set grows beyond 256 levels (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2780`)
- RELAX NG raises :exc:`ValueError` during expansion when shared choices exceed the validation work limit (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2789`)
- Repeated pattern checks no longer replenish the step budget of an XML Schema or RELAX NG validation call (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2795`)
- ``Node.encode()`` rejects non-ASCII Basic Multilingual Plane characters that the codec writes as one ASCII byte, such
  as a yen sign in Shift_JIS; the etree serializer writes character references for them (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2797`)
- Count nested lists, single-member unions, patterns and enumerations toward the XSD union limit (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2805`)
- RELAX NG limits repeated normalization of non-ASCII ``xml:base`` URIs in proportion to schema size and raises
  ``ValueError`` past the limit (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2811`)
- JavaScript minification now rejects invalid numeric separators instead of changing the value of the number
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2832`)
- Surface annotation now rejects nested input that would multiply copied text beyond its output allowance (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2839`)
- XPath regular expression replacements now raise ``ValueError`` when repeated capture expansion exceeds the query work
  limit (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2841`)
- :meth:`~turbohtml.query.Query.text` raises :exc:`ValueError` after collecting over 67,108,864 characters from elements
  nested inside 512 or more other elements of the set, which parsed HTML never reaches (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2843`)
- Microdata JSON expansion now rejects repeated output that exceeds its memory allowance (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2845`)
- Parsing no longer exhausts memory copying long attributes onto reopened HTML formatting elements; copies past the
  allowance keep their tags without attributes (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2854`)
- Bound sanitizer work on shared attributes. ``sanitize_node()`` drops them from reopened copies after the allowance is
  spent (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2866`)
- JavaScript minification now raises ``ValueError`` for input that exceeds its recursion budget instead of crashing the
  interpreter (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2868`)
- ``form_data()`` raises ``ValueError`` when option text collected from nested selects exceeds the text the form holds
  by more than 1 MiB characters (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2869`)
- HTML parsing caps ``selectedcontent`` node copies per document; once the allowance is spent, later ``selectedcontent``
  targets, including those in a later select, can be empty (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2875`)
- CSS ``:nth-child(of S)`` matching now limits the memory used by sibling position maps and raises ``ValueError`` past
  it (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2893`)
- XPath expressions with many distinct ``preceding``, ``following`` or sibling steps raise :exc:`ValueError` once their
  walk memory outgrows a limit that scales with document size, instead of allocating gigabytes (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2894`)
- Nested XPath predicates now share one positional node limit across the evaluation (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2907`)
- ``rdfa()`` raises ``MemoryError`` once expanded type records exceed a memory allowance, and reuses expanded attribute
  values for parser copies of an unclosed element (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2911`)
- Bound memory retained by XPath function arguments across an evaluation; arguments past the shared 64 MiB allowance
  raise ``ValueError`` (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2934`)
- XPath regular expression compilation raises ``ValueError`` when a pattern, such as one that repeats empty groups,
  takes far more work than the program it produces (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2945`)
- XPath predicates now limit repeated descendant text walks on nested XML and raise ``ValueError`` past the limit
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2961`)
- Selector queries now limit the memory and work used by ``:has()`` sibling matching and raise ``ValueError`` past the
  memo allowance (:pr:`3260`) by :user:`gaborbernat`. (:issue:`3051`)
- Selector queries now reject ``:has()`` walks that exceed the query work allowance (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`3083`)
- XPath evaluations now reuse position-independent predicate results and limit remaining predicate work in release
  builds, raising ``ValueError`` at the operation limit (:pr:`3260`) by :user:`gaborbernat`. (:issue:`3084`)
- :meth:`turbohtml.query.Query.find` with ``:scope`` over nested roots runs in linear time and memory. Where ``:scope``
  does not sit above the match, the per-root walks raise ``ValueError`` past the query work allowance (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` escapes the ``:`` of a link reference definition a converter result leaves open,
  as ``\:``, and writes ``\)`` only where it would close a link a result opened, so fewer backslashes show (:pr:`3260`)
  by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` turns carriage returns and CRLF pairs in converter results into newlines, since
  Markdown readers end a line at each of the three (:pr:`3260`) by :user:`gaborbernat`.
- A CSS selector query that fills its memo raises ``ValueError`` even when a later ``:lang()`` or ``:empty`` test stores
  an answer, instead of restarting the memo and returning a result (:pr:`3260`) by :user:`gaborbernat`.
- A CSS selector query whose memo fills raises ``ValueError`` also when an ``:empty`` or ``:lang()`` answer is the store
  that crosses the limit, instead of returning a result (:pr:`3260`) by :user:`gaborbernat`.
- A str or bytes passed as ``Linkify`` or ``LinkDetector`` name lists, ``bleach.clean()`` ``tags`` or ``protocols``, or
  ``attribute_filter`` now raises :exc:`TypeError`, as does a bytes ``to_annotated_text()`` label list (:pr:`3260`) by
  :user:`gaborbernat`.
- An XSLT attribute added to a result element that already has children raises ``ValueError``, as libxslt does, instead
  of being set on the element (:pr:`3260`) by :user:`gaborbernat`.
- Canonicalizing part of a page raises ``ValueError`` once copies of a long inherited ``xml:`` attribute onto children
  of elements with names XML cannot spell exceed the namespace-copy allowance (:pr:`3260`) by :user:`gaborbernat`.
- Conformance checks no longer repeat the same findings for every formatting element the parser reopens, which could
  allocate over a gigabyte; duplicate-id messages quote at most 80 characters of the id (:pr:`3260`) by
  :user:`gaborbernat`.
- Node, annotation and sanitizer policy calls given an iterable or mapping that reports a huge length no longer raise
  ``MemoryError``, and unpickling rejects unknown node kinds and misplaced children instead of dropping nodes
  (:pr:`3260`) by :user:`gaborbernat`.
- On ``parse_xml`` trees, XPath ``local-name()`` and ``namespace-uri()`` return the local name and namespace URI of a
  prefixed or default-namespace element or attribute, instead of the qualified name and an empty string (:pr:`3260`) by
  :user:`gaborbernat`.
- Where Markdown readers may disagree on what a converter result left open, :meth:`~turbohtml.Node.to_markdown` writes
  the next code block as one-line ``<pre><code>`` HTML, which renderers that drop raw HTML do not show (:pr:`3260`) by
  :user:`gaborbernat`.
- With ``cdata-section-elements``, the html output method writes CDATA sections only in namespaced elements, as XSLT 1.0
  section 16.2 requires, and the text method no longer drops the listed elements' text (:pr:`3260`) by
  :user:`gaborbernat`.
- Writing a page as XML or canonicalizing it raises ``ValueError`` instead of turning repeated namespace declarations
  and reopened formatting-element attributes on a small page into gigabytes of output (:pr:`3260`) by
  :user:`gaborbernat`.
- XML Schema elements of type ``xs:anyType``, or of a type extending it without particles, accept any content and
  attributes; a ``base`` naming an unknown ``xs:`` type now raises ``ValueError`` when the schema compiles (:pr:`3260`)
  by :user:`gaborbernat`.
- XPath ``@*`` and XSLT ``xsl:copy-of select="@*"`` on ``parse_xml`` trees no longer return ``xmlns`` declarations, as
  XPath 1.0 requires; on HTML trees they skip ``xmlns`` and ``xmlns:xlink`` on SVG and MathML elements (:pr:`3260`) by
  :user:`gaborbernat`.
- XPath and XSLT now count every string a function builds, and every regular expression input, against the evaluation's
  operation limit, so ``replace()`` or ``concat()`` repeated over large strings raises ``ValueError`` within seconds
  (:pr:`3260`) by :user:`gaborbernat`.
- XPath counts the nodes each step's axis walk tests toward the operation limit, not only the nodes it selects, so
  runaway nested predicates raise ``ValueError`` sooner (:pr:`3260`) by :user:`gaborbernat`.
- XPath expressions that repeatedly take the string-value of nested elements, such as ``//b[string(..) = 'x']``, finish
  far faster or raise ``ValueError`` at the operation limit sooner (:pr:`3260`) by :user:`gaborbernat`.
- XSD validation now applies ``xsi:type``, ``xsi:nil``, substitution groups, ``abstract``, ``block`` and ``final``, and
  rejects whitespace in empty content, so documents that passed may fail and some schemas no longer compile (:pr:`3260`)
  by :user:`gaborbernat`.
- XSD validation now assesses ``xs:anyType`` content, untyped elements and ``processContents="lax"`` wildcards laxly: a
  child or attribute with a global declaration must match it, so documents that passed may now fail (:pr:`3260`) by
  :user:`gaborbernat`.
- XSLT ``xml`` output, and default-method output written as XML, now leave out an ``xmlns`` attribute copied from an
  HTML source, so the element it lands on keeps its namespace (:pr:`3260`) by :user:`gaborbernat`.
- XSLT ``xsl:copy`` and ``xsl:copy-of`` raise ``ValueError`` once copied namespace declarations exceed 10 Mi characters
  plus 32 per source character, instead of multiplying without bound (:pr:`3260`) by :user:`gaborbernat`.
- XSLT raises ``ValueError`` when ``xsl:sort`` keys and ``xsl:key`` values together exceed the source document's text by
  about ten million characters, instead of exhausting memory (:pr:`3260`) by :user:`gaborbernat`.
- XSLT raises ``ValueError`` when a namespace node is added to an element after its children, an error under XSLT 1.0
  erratum E25; it used to declare it, which could move those children to another namespace (:pr:`3260`) by
  :user:`gaborbernat`.
- ``serialize_iter()`` raises ``RuntimeError`` if an attribute changes between chunks (:pr:`3260`) by
  :user:`gaborbernat`.
- ``to_markdown`` converters, XPath ``preceding`` predicates and ``serialize_iter`` streams now raise
  :exc:`RuntimeError` when the tree is normalized, loses comments or whitespace to the in-place cleaners, or has its
  text rewritten (:pr:`3260`) by :user:`gaborbernat`.

.. _release-1-18-0-fixed:

Fixed
=====

- A stray ``<html>`` tag inside or after a frameset now adds missing attributes to the root element (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2638`)
- Code after a converted list now stays outside the final list item (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2639`)
- ``minify()`` and ``to_source()`` keep ``</p>`` before a nested form that the parser would ignore (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2641`)
- Element handlers now see HTML elements inside 65,536 or more nested SVG integration points (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2642`)
- With ``strip_template_markers=True``, the sanitizer drops attributes with template markers in their names (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2643`)
- The sanitizer now strips template markers from retained comments when ``strip_template_markers=True`` (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2644`)
- The sanitizer now keeps table rows and sections from attaching to an outer table across a cell or caption (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2647`)
- Calling ``main_content()`` on an element no longer returns content from its siblings (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2648`)
- When sanitizing an HTML fragment with an ``svg`` or ``math`` context, ``sanitize_node()`` escapes nested ``style``
  tags (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2649`)
- The sanitizer now checks every URL in a ``ping`` attribute and drops the attribute if any URL fails the policy
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2650`)
- Check fixed XSD element values, duplicate IDs and unresolved ID references within each document (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2651`)
- ``rewrite()`` now keeps end tags in SVG and MathML that clear active formatting or the current form (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2652`)
- RELAX NG now enforces the ``length``, ``totalDigits`` and ``fractionDigits`` datatype parameters. Both validators
  ignore leading integer zeros and trailing fractional zeros when counting decimal digits (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2653`)
- ``xsl:number level="any"`` no longer crashes after a fragment root is detached; the detached fragment's wrapper now
  appears under ``/``, so an identity transform includes it (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2654`)
- The sanitizer now checks whether renamed tags would change the nesting when parsed again (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2655`)
- ``minify()``, ``parse_into()`` and SAX preserve declarative shadow root templates and their contents (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2656`)
- ``to_source()`` adds end tags for self-closing SVG and MathML children moved into HTML (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2658`)
- CSS minification keeps invalid ``@import`` URLs containing control characters from turning into active imports
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2660`)
- HTML writers escape raw text that would reparse as foreign markup after a misplaced ``mglyph`` or nested form
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2661`)
- ISO-2022-JP output with ``meta_charset=True`` now returns to ASCII at the end of the document (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2662`)
- The sanitizer checks every ``srcset`` URL, even with invalid descriptors. Link extraction now keeps densities that
  round to zero (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2663`)
- The sanitizer removes or escapes tags that would end SVG or MathML after an attribute or tag change, and a MathML
  ``svg`` that a tree edit leaves directly inside ``annotation-xml`` (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2664`)
- XSLT variable references now read the active scope without copying every binding. A local variable also takes
  precedence over a global result tree fragment in ``xsl:copy-of`` (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2665`)
- CSS minification keeps whitespace between ``/`` and ``*`` in selectors so it cannot introduce a comment (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2666`)
- The parser treats ``<![CDATA[`` in SVG or MathML as a comment when preceding text, other than NUL-only text, reopens
  an HTML formatting element (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2669`)
- Move template contents into the parent when stripping or unwrapping the template (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2670`)
- Link extraction and rewriting read an SVG stylesheet as one string even when a comment splits a URL (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2671`)
- Markdown table cells now keep the children of tags whose names CommonMark cannot read (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2673`)
- CSS minification keeps quotes in attribute selectors and ``local()`` when removing them would form another token
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2674`)
- ``linkify_node()`` skips text-only elements and configured exclusions at the root and in XML documents, and
  ``linkify()`` on an element skips a ``textarea``, ``title`` or excluded root (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2675`)
- ``rewrite()`` now keeps ``<math>`` in the SVG namespace under SVG ``<annotation-xml>`` (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2676`)
- The bleach compatibility layer now checks both the original and decoded attribute value when they differ (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2677`)
- ``Indent()`` preserves character data in XML elements whose only children are CDATA sections (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2680`)
- CSS minification treats NUL as part of an identifier, preserving token boundaries around URLs and at-rules
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2681`)
- ``to_source()`` writes end tags after ``<plaintext>`` when the parser moved it ahead of a table (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2683`)
- CSS minification preserves brackets in malformed box shorthands so later declarations stay in their original rule
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2685`)
- ``minify()`` returns the source when a detached ``noscript`` prevents copying the rest of the page (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2688`)
- XPath unions with many small operands run faster when a large result comes first (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2689`)
- HTML output keeps comments and processing instructions from closing text-only elements early, including a
  ``</noscript>`` inside a ``noscript`` comment (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2690`)
- HTML fragments parsed inside a form now ignore nested ``<form>`` start tags, including edits to shadow roots
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2691`)
- Resolving a same-scheme link such as ``https: //host/%2e/path`` keeps the original host and encodes the space
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2692`)
- CSS minification recognizes URLs immediately after ``<!--`` and preserves comment markers inside those URLs
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2693`)
- The XSLT rule dispatch cache now scales with source size across template modes (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2694`)
- ``<hr>``, ``<option>`` and ``<optgroup>`` in SVG integration points no longer close list items in select fragments
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2696`)
- Large Google Docs margins no longer merge ordered items and their code blocks into the preceding paragraph
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2697`)
- Transliterated no-break spaces no longer turn line-leading text into Markdown headings (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2698`)
- XPath unions with callbacks run faster when many small operands follow a large one (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2700`)
- Markdown code fences omit a language holding a character other than an ASCII letter, digit, ``_``, ``+``, ``.``, ``#``
  or ``-``, so a pipe can no longer turn the fence into a GFM table (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2701`)
- Markdown escapes stay active after an HTML tag followed by Unicode whitespace and a line break (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2704`)
- Markdown code markers now surround a fenced block so readers preserve literal code (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2706`)
- When an edit turns text in the head into whitespace, ``rewrite()`` now drops framesets the parser ignored (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2707`)
- ``sanitize_node()`` now returns a tree suitable for HTML serialization even when the policy requests XML (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2708`)
- The sanitizer now catches nested links separated by MathML or SVG elements (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2709`)
- URL normalization discards ignored Unicode characters before checking the IDNA size limit. Hosts still over the limit
  raise :exc:`ValueError` (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2711`)
- Markdown now uses ordinary links for malformed schemes and URLs containing pipes or backticks (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2714`)
- ``process_existing=True`` now visits nested links from the inside out, including links inside table cells (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2715`)
- Markdown blocks now start on a fresh line after stripped wrappers and task checkboxes (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2716`)
- HTML encoding detection now falls back to an XML declaration, recognizes UTF-16 XML prefixes without a byte order
  mark, and ignores truncated ``meta`` tags (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2717`)
- ``minify()`` emits a ``<body>`` when dropping it would let a later frameset replace the page (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2718`)
- Changing ``color``, ``face`` or ``size`` on a self-closing SVG font now keeps following CDATA as text (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2719`)
- Calls to ``article()`` on elements from the same document now share metadata until the page changes (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2720`)
- The ``nofollow`` and ``target_blank`` callbacks now recognize scheme-relative links and whitespace in web URLs
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2721`)
- XSLT wildcard paths such as ``*/*`` now test the candidate and its ancestors without storing a full set per rule
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2724`)
- The HTML parser now recognizes hidden inputs in documents with characters outside Latin-1, so a following
  ``<frameset>`` can still replace the body (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2725`)
- Rewriting a meta refresh URL now percent-encodes its surrounding quote and whitespace, and the leading quote or
  ``url=`` of an unquoted URL, so a browser reads the new URL whole (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2726`)
- XPath callbacks on detached text nodes no longer crash when the evaluation stack is deep (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2728`)
- Reading a few attributes of every element no longer keeps an attribute index on each; elements with many attributes
  build one on the fourth lookup or first write (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2729`)
- A ``<base>`` URL with multiple port separators now falls back to the document URL (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2730`)
- The sanitizer applies the URL scheme policy to image candidates written as strings in ``image-set()`` and
  ``-webkit-image-set()`` (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2731`)
- The sanitizer removes template markers before filtering style sheets so a marker cannot hide an ``@import`` rule
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2734`)
- Link extraction now finds CSS URLs and ``@import`` rules immediately after ``<!--`` (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2735`)
- Markdown wrapping no longer splits ATX headings. The writer also escapes backticks and brackets in link titles and
  destinations (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2736`)
- Stray end tags inside SVG and MathML fragments now close active HTML formatting elements (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2737`)
- Markdown converters can replace themselves while rendering nested tags without crashing (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2738`)
- :func:`turbohtml.clean.minify` no longer turns part of a malformed inline style such as ``@5{}position:fixed`` into an
  active declaration when CSS minification is enabled (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2740`)
- Repeated ``xsl:number`` instructions now share static counts and default document positions (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2741`)
- When removing a link would turn HTML children into MathML, ``linkify()`` now keeps them inside a plain ``span``
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2742`)
- In headings, :meth:`~turbohtml.Node.to_markdown` uses a ``span`` for whitespace preserved inside a converter, so
  escaped text after it stays text when the converter starts a new line (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2744`)
- URL normalization now recognizes network paths that start with extra slashes or a mix of slashes and backslashes
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2745`)
- Indented code inside a Markdown converter now uses fences so a preceding paragraph cannot absorb it (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2746`)
- Trailing whitespace after ``</html>`` in a frameset document now reopens unclosed formatting elements (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2747`)
- Resolve namespace declarations for XML fragment prefixes without copying unused declarations (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2748`)
- Repeated ``xsl:element`` and literal result elements now reuse the default namespace resolved at compile time
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2749`)
- When a policy allows ``<style>``, :func:`turbohtml.clean.sanitize` drops ``@import`` rules with an unclosed bracket
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2750`)
- ``minify()`` keeps options inside ``noscript`` from appearing in ``selectedcontent`` when scripting is on (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2751`)
- ``to_source()`` closes paragraphs before tables when writing a subtree or after the doctype was removed (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2752`)
- The sanitizer now applies ``allow_svg`` and ``allow_mathml`` to documents from ``parse_xml()`` (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2753`)
- Template selection now skips rules from unrelated XSLT modes (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2754`)
- ``Node.strip_tags()`` and ``turbohtml.etree.strip_tags()`` take time linear in the stripped subtree while a
  ``NodeIterator`` is live, however the stripped tags nest (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2755`)
- ``serialize()`` and other HTML writers leave an over-budget ``selectedcontent`` copy empty so scripts keep their type
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2756`)
- The sanitizer checks the URL in a prefixed ``href`` such as ``y:href``, which XML parsers read as an XLink link when
  ``y`` is bound to the XLink namespace (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2757`)
- When sanitizing an element's contents, SVG or MathML children of an omitted ``<svg>`` or ``<math>`` root come back
  escaped as text, since they would parse as HTML (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2758`)
- RELAX NG stops comparing interleaved namespace choices as soon as the grammar work limit is reached (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2759`)
- ``<param>``, ``<source>`` and ``<track>`` no longer reopen formatting elements such as ``<b>`` (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2761`)
- A ``<table>`` inside a ``<select>`` in a table cell no longer closes the select (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2762`)
- Microdata and RDFa extraction now raise :exc:`RecursionError` before exhausting a small thread stack (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2763`)
- ``rewrite()`` no longer closes a template’s ``<textarea>`` early after an edit on pages with an implied body
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2764`)
- Each Python interpreter now owns its encoding tables, preventing a crash when several interpreters use
  ``Html(meta_charset=True)`` (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2766`)
- Main-content extraction counts text in nested preformatted blocks, and in nested ``<article>`` or ``<main>`` fallback
  candidates, once per pass (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2770`)
- End tags can now close an ancestor across ``<isindex>`` and ``<command>`` (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2771`)
- XPath name tests on namespaced XML documents stay fast between attribute edits and node moves or unlinks in any tree,
  and no longer use a stale namespace for an element queried while detached, then inserted (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2776`)
- Matching ``:dir()`` with ``matches()`` or ``closest()`` now releases the direction cache when the call returns
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2777`)
- Canonical XML checks the namespace URI of an omitted element once, even when many children inherit it (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2778`)
- For string input, ``linkify()`` treats ``noscript`` content as raw text, as browsers do with scripting enabled
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2782`)
- Markdown now separates prose from deep lists and quotes even when a converter appends a suffix (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2783`)
- Converting a list item inside an unwrapped template to Markdown no longer crashes (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2785`)
- ``minify()`` preserves whitespace in SVG scripts and styles, including newlines after JavaScript line comments
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2786`)
- Leading pipes and colons in prose no longer turn two lines into a Markdown table (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2788`)
- XPath ancestor predicates that call Python no longer pin the same ancestor chain for every context (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2790`)
- Markdown rules after text now keep a blank line in tight lists and under single spacing (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2791`)
- ``to_source()`` escapes markup in attributes moved under ``noscript`` and other text-only elements (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2793`)
- RELAX NG routing now raises ``RecursionError`` before exhausting a small thread stack (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2794`)
- Markdown code spans and blocks now treat carriage returns and CRLF pairs as single line breaks (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2800`)
- RELAX NG releases temporary sets of matching optional elements after each start tag (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2801`)
- After ``drop_tree()`` removes the root inside ``etree.document_context``, ``getroottree().iter()`` now returns an
  empty iterator instead of reading past the end of ``None`` (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2803`)
- Markdown now escapes link punctuation and preserves destinations with more than 32 nested pairs of parentheses
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2804`)
- XPath steps now visit each node once when an extension returns the same node more than once (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2806`)
- Matching ``:default`` on deeply nested forms imported from XML no longer overflows the C stack (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2807`)
- XML Schema validation handles inherited attribute groups on small thread stacks and keeps declarations after a group
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2809`)
- Markdown converters after a code block now start on a separate line from its closing fence (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2812`)
- Deeply nested ``:has()`` selectors now raise ``RecursionError`` on small thread stacks instead of crashing
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2813`)
- XPath existence tests on a single element no longer index the entire document for descendant or positional searches
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2816`)
- XSLT HTML output now escapes text in SVG and MathML ``style`` and ``script`` elements created by ``xsl:copy``,
  ``xsl:element`` or literal result elements (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2817`)
- Markdown export no longer overflows the C stack on deeply nested XML inside a list or block quote (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2819`)
- Conformance checks now scan nested headings and sections in linear time (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2820`)
- Markdown export now reuses break scans across parser-created link copies (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2821`)
- The HTML parser no longer reopens formatting elements such as ``<b>`` for text made up entirely of NUL characters
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2824`)
- Microdata extraction now reuses resolved item references when the same values recur (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2920`)
- ``minify_css()`` no longer overflows a 128 KiB thread stack at the deepest supported nesting on s390x, whose call
  frames are larger than on x86-64 (:pr:`3260`) by :user:`gaborbernat`. (:issue:`3097`)
- :class:`~turbohtml.MutationObserver` now receives the records of ``normalize()`` in document order: a run of Text
  nodes inside an element is recorded before the runs that follow the element (:pr:`3260`) by :user:`gaborbernat`.
- :class:`~turbohtml.MutationObserver` now records the changes made by ``normalize()``, ``prune()``, ``remove()``,
  ``strip_tags()``, :class:`~turbohtml.Range` edits, ``linkify_node()`` and ``ShadowRoot.set_inner_html()``, and edits
  inside a just-removed subtree (:pr:`3260`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` keeps the spaces around ``+`` in a ``filter`` math function the value ends inside:
  ``a{filter:blur(calc(1px + 2em`` now gives ``a{filter:blur(calc(1px + 2em))}`` (:pr:`3260`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` no longer writes one ``)`` too many when a ``filter`` value ends inside a
  ``calc()`` it folds: ``a{filter:blur(calc(1px + 2px`` now gives ``a{filter:blur(3px)}`` (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`turbohtml.query.Query.find` over many roots raises the memo allowance error only where a root's own
  ``select()`` would, and stops at the first such root (:pr:`3260`) by :user:`gaborbernat`.
- :meth:`turbohtml.query.Query.find` with a ``:scope`` selector also returns the matches of a root nested inside another
  root, as in ``Query([outer, inner]).find(":scope > .x")`` (:pr:`3260`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` again wraps a line that starts with a block tag, in linear time, and without
  converters puts blank lines and backslash breaks after HTML lines only where it did before (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps the space between a converter result that spans lines and the text after it
  (:pr:`3260`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` no longer adds a stray ``-->``, ``?>`` or end tag after a fenced code block in a
  converter's result, whose lines it now reads as code rather than as HTML block openers (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` no longer splits a paragraph, heading or link after a converter result nested in
  another converted element, and keeps escaping a link destination left open past such elements (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` shows fewer stray backslashes in code spans after a converter result leaves a link
  open, writing the backtick runs it escapes there as ``&#96;`` (:pr:`3260`) by :user:`gaborbernat`.
- A ``Policy`` mapping field holding a wrong-typed key, value or ``items()`` pair now raises :exc:`TypeError` when the
  sanitizer is built, instead of crashing or writing a bytes value as text (:pr:`3260`) by :user:`gaborbernat`.
- A bytes ``re.Pattern`` in ``Policy.allowed_styles`` now raises a ``TypeError`` naming ``re.Pattern[bytes]``, the same
  message on CPython and PyPy (:pr:`3260`) by :user:`gaborbernat`.
- An XSLT transform no longer leaks memory on each run when an ``xsl:key`` first built inside an XPath expression
  allocates evaluation caches, for example by calling ``replace()`` (:pr:`3260`) by :user:`gaborbernat`.
- Avoid re-parsing a long shared attribute value for every member in XPath ``sum()`` (:pr:`3260`) by
  :user:`gaborbernat`.
- HTML serialization of a :func:`~turbohtml.parse_xml` tree writes the extra newline a ``pre``, ``textarea`` or
  ``listing`` needs, so reparsing the output keeps a leading newline of its text (:pr:`3260`) by :user:`gaborbernat`.
- Markdown output keeps a link whose text starts with code holding ``]:``, which readers took for a link reference
  definition, dropping the paragraph (:pr:`3260`) by :user:`gaborbernat`.
- Minifying a ``parse_xml`` XHTML tree keeps the whitespace inside ``pre``, ``textarea`` and ``listing`` (:pr:`3260`) by
  :user:`gaborbernat`.
- On PyPy, ``MicrodataItem.json()`` now splits a ``str`` subclass ``type`` with ``str.split`` rather than the subclass
  override, as on CPython (:pr:`3260`) by :user:`gaborbernat`.
- Passing an XSLT parameter that is not a ``str`` to :class:`~turbohtml.transform.Transform` or
  :func:`~turbohtml.transform.transform` now raises :exc:`TypeError` instead of crashing the interpreter, raising
  :exc:`MemoryError` or silently binding an empty value (:pr:`3260`) by :user:`gaborbernat`.
- Pickled nodes keep their tree's scripting flag, so ``linkify_node()`` on an unpickled node from a ``scripting=True``
  parse leaves ``noscript`` text unlinked; older pickles still load (:pr:`3260`) by :user:`gaborbernat`.
- The XPath namespace axis on ``parse_xml()`` trees returns every namespace in scope, sorted before attributes, not only
  ``xml``; a node-set holding over four million namespace nodes raises ``ValueError``, while ``count()`` of one holds
  none (:pr:`3260`) by :user:`gaborbernat`.
- With ``Tables(mode="strip")``, a link reference definition a converter leaves open in a cell no longer takes the next
  cell's text as its title (:pr:`3260`) by :user:`gaborbernat`.
- Wrong-typed arguments to :class:`~turbohtml.query.Query`, the :mod:`turbohtml.query` matchers,
  :class:`~turbohtml.transform.Transform` and the schema classes now raise :exc:`TypeError` naming the argument instead
  of :exc:`AttributeError`, a vague message or a crash (:pr:`3260`) by :user:`gaborbernat`.
- Wrong-typed option fields, even ones set through pickle or ``object.__setattr__``, and a str given for ``Detection``
  or ``UrlCleaning`` name lists now raise ``TypeError`` instead of crashing or filtering by character; ``Canonical``
  rejects an unknown ``version`` (:pr:`3260`) by :user:`gaborbernat`.
- Wrong-typed options for ``extract_links()``, ``rewrite()``, ``Canonical``, ``Policy``, ``JSMinify``, ``UrlCleaning``,
  language detection, ``DocumentFragment`` subclasses and crafted pickles now raise an exception instead of crashing
  (:pr:`3260`) by :user:`gaborbernat`.
- XPath ``name()`` and ``local-name()`` now return a processing instruction's target, ``string()`` returns its data, and
  ``processing-instruction('target')`` matches only that target (:pr:`3260`) by :user:`gaborbernat`.
- XPath expressions and XSLT patterns accept the ``prefix:*`` name test instead of failing to parse it, and an XSLT
  ``child::*`` pattern now takes the default priority -0.5, as ``*`` does (:pr:`3260`) by :user:`gaborbernat`.
- XPath expressions that call an extension function, such as ``//li[f()]/following-sibling::li[1]``, no longer raise the
  10,000,000-node ``ValueError`` on later positional steps from many context nodes (:pr:`3260`) by :user:`gaborbernat`.
- XPath no longer treats a position no node holds, such as ``[0.5]`` or ``[0]``, as ``[last()]`` on
  ``ancestor-or-self::node()`` from an attribute, so ``//@*[ancestor-or-self::node()[0.5]]`` selects nothing
  (:pr:`3260`) by :user:`gaborbernat`.
- XPath unions of node-sets that hold nodes of a detached subtree list each node once and in one order, so ``count()``
  and ``last()`` agree with the returned list (:pr:`3260`) by :user:`gaborbernat`.
- XSLT ``xml`` output keeps the namespace of elements below an SVG or MathML element made by ``xsl:element``,
  ``xsl:copy`` or a copy from an HTML document (:pr:`3260`) by :user:`gaborbernat`.
- XSLT ``xsl:attribute`` now expands a prefixed name with the stylesheet's namespace declarations, or drops the prefix
  under ``namespace=""``, instead of writing a prefix the result leaves unbound or binds elsewhere (:pr:`3260`) by
  :user:`gaborbernat`.
- XSLT ``xsl:attribute`` with a ``namespace`` and copied namespaced attributes no longer generate an ``ns_N`` prefix an
  ancestor binds, which moved the result element, or attributes already on it, into another namespace (:pr:`3260`) by
  :user:`gaborbernat`.
- XSLT copies of a prefixed element under a result default namespace undeclare it with ``xmlns=""``, so unprefixed
  descendants stay in no namespace and the copy gains no default namespace node (:pr:`3260`) by :user:`gaborbernat`.
- XSLT copies of namespace nodes no longer declare ``xml``, a binding already in scope on the result, or a prefix the
  element or its attributes use; a copy-of under a rebound prefix keeps its source binding (:pr:`3260`) by
  :user:`gaborbernat`.
- XSLT copies of namespaced attributes keep their namespace, declaring prefixes inherited from source ancestors and
  renaming a prefix the result element binds to another namespace (:pr:`3260`) by :user:`gaborbernat`.
- XSLT output no longer holds two attributes with the same namespace and local name under different prefixes, which made
  it ill-formed XML: a later copied or ``xsl:attribute`` attribute now replaces the earlier one (:pr:`3260`) by
  :user:`gaborbernat`.
- XSLT stylesheets now keep whitespace-only text where ``xml:space="preserve"`` is in scope, and an ``xml:space`` value
  other than ``preserve`` or ``default`` inherits the enclosing setting in sources too (:pr:`3260`) by
  :user:`gaborbernat`.
- ``Node.iter_elements()`` and the ElementTree ``iter()`` find the SVG ``foreignObject`` element by its tag, and no
  longer match it for ``foreignobject`` (:pr:`3260`) by :user:`gaborbernat`.
- ``Node.links()``, ``Node.resolve_links()`` and ``Node.rewrite_links()`` no longer read a MathML ``<style>`` element as
  a stylesheet (:pr:`3260`) by :user:`gaborbernat`.
- ``computed_style()`` no longer applies a MathML ``<style>`` element as a stylesheet: only HTML and SVG ``<style>``
  elements feed the cascade, matching browsers (:pr:`3260`) by :user:`gaborbernat`.
- ``copy.copy`` and ``copy.deepcopy`` keep a node's tree scripting flag, so ``linkify()`` on a copy from a
  ``scripting=True`` parse leaves ``noscript`` text unlinked (:pr:`3260`) by :user:`gaborbernat`.
- ``find_all()``, ``to_annotated_text()``, the annotation helpers, ``MicrodataItem.json()``, sanitizer policies and
  unpickling no longer crash when a callback edits the container they read; a filter list holding itself raises
  :exc:`RecursionError` (:pr:`3260`) by :user:`gaborbernat`.
- ``to_markdown()`` now takes linear time when many converters on one line return only whitespace (:pr:`3260`) by
  :user:`gaborbernat`.
- ``xsl:namespace-alias`` now aliases literal result elements and attributes by namespace URI, not prefix, and
  ``#default`` with no default namespace in scope means no namespace (:pr:`3260`) by :user:`gaborbernat`.

.. _release-1-18-0-breaking-changes:

Breaking changes
================

- Markdown converters that move, add or remove nodes now raise :exc:`RuntimeError`. Edit the tree before conversion
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2743`)

.. _release-1-18-0-security:

Security
========

- CSS minification no longer crashes on a selector whose first output token follows a discarded universal selector and
  comment (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2829`)
- XPath substring() returns an empty string for a NaN position or length instead of reading outside the input string on
  arm64 (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2830`)
- Translating a long CSS selector to XPath no longer exhausts the C stack (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2834`)
- ``xsl:number`` with a ``from`` pattern that begins after the current node no longer reads outside its name index and
  returns the right count (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2835`)
- Table record extraction no longer repeats work for equal, long headers (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2837`)
- CSS minification no longer crashes when an escaped ``url(`` name repeats many times (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2840`)
- Matching a ``:has()`` selector with nested sibling conditions no longer reads past the sibling array (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2846`)
- XPath positional steps and ``count()`` on document fragments and detached subtrees now read positions from their own
  tree instead of memory outside it (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2849`)
- Microdata extraction now reuses property results when many items share one large item (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2852`)
- CSS minification no longer overwrites the stack when a millisecond duration has a malformed exponent (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2856`)
- Prevent a crash when deeply nested HTML inserts into a declarative shadow root (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2863`)
- Prevent a crash when the HTML rewriter handles deep element stacks (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2865`)
- Bound repeated shadow DOM slot walks on submitted HTML (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2870`)
- Use output offsets when the HTML rewriter removes a replaced body (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2873`)
- XPath queries with many indexed predicate steps no longer rescan earlier steps for every new step (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2877`)
- Prevent chosen formatting attributes from stalling HTML parsing (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2878`)
- Bound adoption-agency work for misnested HTML formatting tags (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2880`)
- JavaScript minification no longer repeats declaration scans when many variables redeclare parameters (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2881`)
- Avoid repeated depth-cap scans while parsing deeply nested HTML (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2883`)
- CSS minification no longer copies memory beyond the stylesheet into its output (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2885`)
- JavaScript minification no longer rescans guard tails when many guards precede a declaration (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2889`)
- JavaScript minification now keeps declarations in unbraced ``if`` bodies intact and checks symbol table bounds
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2896`)
- Link resolution now sizes output for expanded internationalized host names before copying them (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2903`)
- Link resolution no longer rescans a long percent-encoded path for each candidate segment (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2906`)
- Stop XPath union existence checks after their first matching branch to avoid repeated work on submitted documents
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2908`)
- Nested ``:has()`` descendant selectors now reuse subtree results within a query (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2909`)
- Avoid repeated copies of long attribute values in XPath node-set comparisons (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2912`)
- Reuse XPath document-order ranks during an evaluation and across one XSLT run to avoid repeated sorting (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2916`)
- ``Query.closest()`` now shares ``:has()`` match results when climbing from multiple elements (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2918`)
- The XPath regular expression cache now includes large character-class arrays in its memory limit (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2924`)
- CSS style calculation now reuses sibling positions across repeated ``:nth-child(of S)`` rules, also when ``S`` lists
  ``:scope`` as one of its selectors (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2931`)
- XPath and XSLT name tests now reuse namespace resolution within an evaluation (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2948`)
- ``xsl:number`` no longer crashes or reads out of bounds when a ``count`` or ``from`` pattern ending in an attribute
  step has a predicate on an element step (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2958`)
- CSS style calculation now reuses ancestor checks across repeated descendant rules (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2959`)
- Bound memory used by XPath node-set equality comparisons on nested XML (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2964`)
- ``Query.closest()`` now handles state selectors and limits sibling scans for ``:nth-child()`` (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`3026`)
- Long ``:has()`` sibling chains now reuse prefix results within selector queries (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`3064`)
- Scoped sibling selectors now reuse match results across ``Query.filter()`` candidates (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`3075`)
- CSS style calculation now reuses sibling suffix results in nested ``:has()`` rules (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`3081`)
- ``Query.closest()`` and ``Query.filter()`` now share ``:has()`` results across candidate elements (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`3082`)
- XPath regular expression calls now reuse results for shared attribute values and repeated computed strings without
  replenishing the work budget (:pr:`3260`) by :user:`gaborbernat`. (:issue:`3085`)
- XPath queries with regular expression functions now retain walk and position caches for C-only evaluation (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`3086`)
- XPath existence predicates reuse overlapping axis walks and later path answers (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`3091`)
- XPath predicates reuse later path-step answers within an evaluation (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`3092`)
- Cache inherited CSS ``:lang()`` results during a selector call to bound repeated checks on deep trees (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`3093`)
- Cache CSS ``:empty`` results during a style or query call to bound repeated scans of comment runs (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`3094`)
- XPath positional value reads stop after the last position they need (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`3095`)
- :meth:`~turbohtml.Node.to_markdown` closes an HTML block that a converter's result leaves open, such as ``<!--``
  without ``-->``, so the escaped text after it no longer renders as raw HTML (:pr:`3260`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` closes or escapes tags a converter result leaves open, reading its lines,
  container markers, table cells and NUL characters as Markdown readers do, so document text cannot finish them
  (:pr:`3260`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` doubles a lone backslash that ends a converter result, so it can no longer cancel
  the escape of the next character and turn escaped document text into live HTML or markup (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` ends an HTML block that a converter result opens with a custom-element tag such as
  ``<x-card>``, or that two results open together on one line, so later escaped text stays text (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` ends an HTML block that a converter's result opens inside a quote or list item, so
  the document text after it stays escaped, and no longer crashes on some results that leave tags open (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` escapes the ``<`` of a converter result that ends inside an inline tag, comment or
  autolink, so the document text written after it can no longer finish it as live HTML (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` flattens every block inside a converted element in link text, a heading or a table
  cell as it does outside a converter, so a ``<pre>`` there becomes a code span instead of raw HTML (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps its own code spans and raw inline tags out of a backtick run, link
  destination or HTML block that a converter result leaves open, so their content stays text (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps later code blocks inert when a converter result opens a code fence after
  whitespace or markers that an earlier result or a hard break left at the head of its line (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps later code blocks inert when converter results that each hold fewer than
  three backticks or tildes add up to a code fence at the head of a line (:pr:`3260`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps later indented code blocks inert when converter results, or a result and the
  text after it, add up to an ordered list item marker at the head of a line (:pr:`3260`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` no longer lets document text become the destination of a link reference definition
  that a nested converter's result opens inside its parent's result (:pr:`3260`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` no longer lets document text finish a link, image, link reference definition, code
  span or character reference that a converter result leaves open, even when a later result closes it (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` stops a converter result that leaves a code fence, list item, HTML block or table
  row open from turning the code blocks after it into live HTML (:pr:`3260`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` stops a converter result whose HTML block markdown-it reads as a table, a ``|``
  line over a delimiter row, from leaving a later raw HTML block open over the text after it (:pr:`3260`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` writes a blank line after an HTML block that a converter's result opens, so the
  escaped text after it no longer renders as raw HTML (:pr:`3260`) by :user:`gaborbernat`.
- A ``Policy`` name the sanitizer writes, such as a ``set_attributes`` key ``x onclick``, now raises :exc:`ValueError`
  when the sanitizer is built, instead of emitting markup that reparses as other attributes or hanging (:pr:`3260`) by
  :user:`gaborbernat`.
- Applying XSLT templates to ``namespace`` axis nodes no longer takes time exponential in document depth: the built-in
  rule writes nothing for them, and copying one declares the namespace on the output parent (:pr:`3260`) by
  :user:`gaborbernat`.
- Compiling an XSLT stylesheet whose expressions share a long namespace URI no longer copies the URI into every compiled
  expression, which could allocate gigabytes (:pr:`3260`) by :user:`gaborbernat`.
- Content-bound XSLT variables and parameters release their result tree fragments when their scope ends, so a small
  document can no longer make a transform hold gigabytes of memory (:pr:`3260`) by :user:`gaborbernat`.
- Copying XML elements into another tree with ``Range.clone_contents()`` or a deep copy no longer corrupts an attribute
  value that follows an empty attribute (:pr:`3260`) by :user:`gaborbernat`.
- Copying namespaced XML elements into deeply nested XSLT output no longer costs time proportional to the output depth
  for every namespace declaration copied (:pr:`3260`) by :user:`gaborbernat`.
- Markdown converter results that leave a link reference definition open, with a label over several lines, split across
  results, or after block quote or list markers, no longer let document text become its destination (:pr:`3260`) by
  :user:`gaborbernat`.
- Markdown output no longer lets a code span end a link label that a converter result opened, which turned the paragraph
  into a link reference definition with the code's text as its destination (:pr:`3260`) by :user:`gaborbernat`.
- RELAX NG validation no longer crashes when routed validation compares a data pattern that has parameters with a group,
  choice or interleave (:pr:`3260`) by :user:`gaborbernat`.
- Running a compiled XSLT stylesheet a second time no longer reads freed namespace prefix data (:pr:`3260`) by
  :user:`gaborbernat`.
- The ``parse_xml()`` duplicate namespaced-attribute check and the ``css_path()``, ``xsl:number`` and canonical XML name
  tables use a per-process keyed hash, so crafted documents can no longer make them quadratic (:pr:`3260`) by
  :user:`gaborbernat`.
- XSD validation no longer writes past its attribute list when a type refers to an attribute group before its own
  attributes, and attribute wildcards no longer overwrite declared attributes (:pr:`3260`) by :user:`gaborbernat`.
- XSLT ``xsl:number`` no longer re-evaluates a ``count`` or ``from`` pattern that calls ``key()``, ``generate-id()``,
  ``format-number()``, ``system-property()``, ``function-available()`` or ``element-available()`` for every numbered
  node, which let a small document stall a transform (:pr:`3260`) by :user:`gaborbernat`.
- XSLT copies of XML elements below ancestors that redeclare the same namespace prefixes no longer take time quadratic
  in the nesting depth (:pr:`3260`) by :user:`gaborbernat`.
- XSLT keys whose values repeat across many nodes, and nested selections of namespace nodes, no longer use gigabytes;
  past the key allowance or a 64 MiB namespace node cap they raise ``ValueError`` (:pr:`3260`) by :user:`gaborbernat`.
- XSLT memory use on XML sources that declare many namespace prefixes above deeply nested elements no longer grows with
  the prefix count times the depth (:pr:`3260`) by :user:`gaborbernat`.
- XSLT raises ``ValueError`` once the result tree and the fragments and strings its variables hold outgrow 1152 MiB plus
  four times the source, and building them counts toward ``operation_limit`` (:pr:`3260`) by :user:`gaborbernat`.

.. _release-1-18-0-performance:

Performance
===========

- Keep child counts and reuse sibling positions for indexing and reversing nodes (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2640`)
- XML Schema validation now reuses memory across elements with different numbers of children (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2646`)
- Checking a series of radio buttons now indexes their groups once instead of scanning the form on every assignment
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2657`)
- Writing ``Text.data`` keeps computed styles when the edit leaves selector matches and stylesheets unchanged
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2659`)
- Limited tag lookups such as ``select_one("head")`` no longer rebuild the document index after every edit (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2667`)
- Repeated edits to an unshared attribute reuse its value buffer, so removing classes one by one no longer keeps every
  intermediate class list in memory (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2668`)
- ``find()`` and ``iterfind()`` stop after the requested matches for simple child and descendant paths, where
  ``iterfind()`` now yields lazily like ``xml.etree.ElementTree`` and visits elements added during the loop (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2678`)
- Sorting a small group of roots for ``Query.find()`` no longer repeatedly walks long sibling lists (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2679`)
- ``drop_tree()`` and ``drop_tag()`` merge the text around a dropped element, so reading ``text`` or ``tail`` after each
  drop no longer walks every earlier fragment (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2699`)
- Passing unused XPath extensions no longer disables shared axis walks (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2710`)
- Filtering interleaved elements from several documents now reuses sibling positions within each document (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2722`)
- XML Schema and RELAX NG pattern checks now reuse the compiled expression without comparing the pattern text again
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2723`)
- Calling ``Query.parent()`` or ``Query.siblings()`` on nodes from many documents now takes linear time (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2732`)
- Keep CSS path id counts across edits to subtrees without ids and refresh only the affected sibling positions
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2739`)
- Ids and custom tag names in one CSS or XPath path share 1,024 characters; past that, an id no longer anchors the path
  and a custom tag name becomes a positional step (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2765`)
- Bound live Range ancestry checks by the size of the removed subtree (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2767`)
- JavaScript minification checks earlier initializers once per declaration when moving constants into closures
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2768`)
- CSS minification stops a merge search at long selectors and blocks with many nested rules, leaving those rules
  separate (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2773`)
- RELAX NG checks a shared element or attribute name class once per start tag or attribute (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2775`)
- XML Schema validation parses date, time and duration bounds once at compile time and no longer reads past a value's
  fractional-second digits (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2781`)
- A single ``Query.find()`` now reuses sibling positions across roots in the same tree (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2784`)
- Avoid retrying child positions when XSD particles repeat or nest. Validation raises :exc:`ValueError` when nested
  alternatives exhaust the document’s matching budget (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2787`)
- Class selectors now run in linear time after editing classes on copies of an unclosed formatting element (:pr:`3260`)
  by :user:`gaborbernat`. (:issue:`2792`)
- XML Schema validation now resolves group, attribute group and complex type base references once when the schema
  compiles (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2796`)
- ``computed_style()`` ranks repeated declarations once and reuses the cascade when elements match the same rules
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2798`)
- JavaScript minification now inlines adjacent single-use aliases together, avoiding repeated scans of the next
  statement (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2799`)
- JavaScript minification uses less memory for names referenced across deeply nested scopes while preserving short names
  (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2802`)
- Index wildcard namespace lists when compiling an XSD schema (:pr:`3260`) by :user:`gaborbernat`. (:issue:`2808`)
- JavaScript minification joins nested string additions without encoding each intermediate string (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2810`)
- Repeated XML Schema attribute declarations now share an index entry for each qualified name (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2814`)
- CSS minification reuses nested ``calc()`` results when it cannot simplify the outer expression (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2815`)
- Reuse sibling positions when moving live Range boundaries after edits (:pr:`3260`) by :user:`gaborbernat`.
  (:issue:`2818`)
- Compiling a selector with ``:scope`` and a long list inside ``:has()`` now takes linear time (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2822`)
- ``computed_style()`` shares each CSS value string across elements that use the same declaration (:pr:`3260`) by
  :user:`gaborbernat`. (:issue:`2823`)
- :meth:`turbohtml.query.Query.find` over many roots of one document shares sibling-combinator walks across roots for
  selectors without ``:scope``, instead of repeating them per root (:pr:`3260`) by :user:`gaborbernat`.
- CSS queries with many sibling alternatives no longer cost up to twice as much depending on where the allocator placed
  the compiled selector (:pr:`3260`) by :user:`gaborbernat`.
- XML Schema resolves element and attribute ``type`` names, and the base type of an inherited ``xs:all``, once at
  compile time, so validation time no longer grows with name length (:pr:`3260`) by :user:`gaborbernat`.
- XPath evaluates a context-free subexpression such as ``count(/html/body/text())`` once per evaluation and reuses a
  step's result per context node, within a 64 MiB allowance, so nested positional predicates answer in linear time
  (:pr:`3260`) by :user:`gaborbernat`.
- XPath keeps the value of a predicate subexpression per context node, position and size, so predicates that nest
  ``count()``, ``sum()`` or string functions over ``position()`` and ``last()`` no longer grow a power per level
  (:pr:`3260`) by :user:`gaborbernat`.

.. _release-1-17-5:

**********************
 v1.17.5 (2026-12-19)
**********************

.. _release-1-17-5-fixed:

Fixed
=====

- On big-endian systems such as PPC64 and SPARC64, :func:`turbohtml.escape` and
  :func:`turbohtml.migration.markupsafe.escape` now escape characters in input order without adding trailing NUL bytes.

  Compiling a deeply nested RELAX NG schema on a small thread stack no longer crashes on SPARC64 (:pr:`2637`) by
  :user:`gaborbernat`. (:issue:`2635`)

.. _release-1-17-4:

**********************
 v1.17.4 (2026-12-18)
**********************

.. _release-1-17-4-fixed:

Fixed
=====

- On 32-bit Python, XPath regular expressions no longer raise :exc:`ValueError` with a negative step limit after
  searching more than 21,374,836 characters in one evaluation (:pr:`2630`) by :user:`gaborbernat`.

.. _release-1-17-4-performance:

Performance
===========

- Sanitizing nested tags that escape entirely to text now takes linear time (:pr:`2633`) by :user:`gaborbernat`.

.. _release-1-17-3:

**********************
 v1.17.3 (2026-12-15)
**********************

.. _release-1-17-3-packaging:

Packaging
=========

- Editable installs no longer need the software bill of materials (SBOM) generator. For wheel or source builds without
  build isolation, install the ``build`` dependency group to include ``python-sbom>=0.6`` (:pr:`2626`) by
  :user:`gaborbernat`.

.. _release-1-17-2:

**********************
 v1.17.2 (2026-12-13)
**********************

.. _release-1-17-2-fixed:

Fixed
=====

- Keep a single span of emphasis around the outermost block quote in a Markdown table cell (:pr:`2621`) by
  :user:`gaborbernat`.

.. _release-1-17-1:

**********************
 v1.17.1 (2026-12-12)
**********************

.. _release-1-17-0:

**********************
 v1.17.0 (2026-12-11)
**********************

.. _release-1-17-0-added:

Added
=====

- ``Indent`` can treat unrecognized HTML tags as blocks and accept per-tag block and inline overrides (:pr:`2610`) by
  :user:`gaborbernat`. (:issue:`2609`)
- Use :class:`turbohtml.build.ElementMaker` with ``xml=True`` to retain the case of XML tag and attribute names
  (:pr:`2615`) by :user:`gaborbernat`. (:issue:`2613`)

.. _release-1-17-0-fixed:

Fixed
=====

- Report the first missing field on a link callback result. CPython builds with assertions enabled could abort here
  (:pr:`2612`) by :user:`levox00` and :user:`gaborbernat`. (:issue:`2611`)
- Preserve RELAX NG reference errors on debug builds of CPython, where schema compilation could abort the interpreter
  (:pr:`2617`) by :user:`gaborbernat`. (:issue:`2616`)
- Exclusive canonicalization now places the default namespace declaration on the first unprefixed element that needs it.
  For example, in an SVG ``foreignObject`` containing ``<xlink:m><p>``, the ``<p>`` receives ``xmlns=""`` (:pr:`2598`)
  by :user:`gaborbernat`.
- Handle failure to allocate an uninterned HTML tag name by returning the parser’s existing allocation error
  (:pr:`2567`) by :user:`gaborbernat`.
- Keep CSS minification stable when a sheet with repeated conditional rules ends in stray delimiters (:pr:`2567`) by
  :user:`gaborbernat`.
- Keep a Markdown table intact when an image in a cell is written as raw HTML and one of its attributes holds a ``|``
  (:pr:`2583`) by :user:`gaborbernat`.
- Keep repeated spaces inside adjacent code spans when converting a table cell to Markdown (:pr:`2599`) by
  :user:`gaborbernat`.
- XML output from an HTML tree now preserves the element and XLink namespaces when the page supplies its own ``xmlns``
  or ``xmlns:xlink`` attribute. Inclusive ``canonicalize()`` retains unused declarations for other prefixes (:pr:`2598`)
  by :user:`gaborbernat`.
- XML serialization drops attributes such as ``xml:1`` and unwraps elements such as ``<xlink:-tag>``, keeping their
  children. XML requires the name after the colon to start with a letter, underscore, or another XML name-start
  character (:pr:`2598`) by :user:`gaborbernat`.
- ``Html(xml=True)`` output and ``canonicalize()`` now declare the ``xlink`` prefix on an element whose own tag uses it,
  such as ``<xlink:m>`` inside ``<svg>`` or ``<math>``, so ``parse_xml`` reads the output back. Exclusive
  ``canonicalize()`` with ``xlink`` in ``inclusive_ns_prefixes`` no longer declares the prefix again below an apex that
  already renders it (:pr:`2584`) by :user:`gaborbernat`.
- ``Html(xml=True)`` output, ``inner_xml`` and ``canonicalize()`` now leave out an element or attribute whose prefix
  nothing declares, such as a Word ``<o:p>`` or a tag-soup ``foo:bar`` attribute, and write the element's children in
  its place, so ``parse_xml`` reads the output back (:pr:`2598`) by :user:`gaborbernat`.
- ``canonicalize()`` now omits attributes whose names XML cannot represent, such as ``1`` or ``xlink:a:b``. This also
  applies to ``xml:`` attributes inherited when canonicalizing a subtree (:pr:`2598`) by :user:`gaborbernat`.
- ``to_markdown()`` keeps the spaces of a code span in a table cell, such as a ``<pre>`` written as one. The cell's text
  is folded onto one line, which turned each run of spaces inside the span into one space, so ``<pre> z </pre>`` read
  back as ``z`` and indentation or aligned columns lost their spacing (:pr:`2585`) by :user:`gaborbernat`.

.. _release-1-17-0-performance:

Performance
===========

- Publication date extraction scans long text with no digits once per date search (:pr:`2603`) by :user:`gaborbernat`.

.. _release-1-16-5:

**********************
 v1.16.5 (2026-11-23)
**********************

.. _release-1-16-5-fixed:

Fixed
=====

- ``minify_css`` merges two rules with the same selector when an ``@media`` or ``@supports`` block it dropped for a
  later identical copy was the only thing between them. Before, only minifying the output a second time merged them
  (:pr:`2561`) by :user:`gaborbernat`.
- ``minify_js`` with ``mangle`` no longer renames a ``let``, ``const`` or ``class`` onto the name of an unread top-level
  ``var`` declared in the same loop or block, which wrote a redeclaration and so invalid JavaScript, such as ``for(const
  a of x)var a``. A regression in 1.16.0 (:pr:`2562`) by :user:`gaborbernat`.
- Parsing documents with many unclosed elements and stray end tags no longer takes quadratic time (:pr:`2564`) by
  :user:`gaborbernat`.
- Resolve absolute XPath expressions from the root of trees built with ``etree.Element`` or parsed as single-element
  fragments with ``etree.fragment_fromstring`` (:pr:`2560`) by :user:`gaborbernat`.

.. _release-1-16-4:

**********************
 v1.16.4 (2026-11-22)
**********************

.. _release-1-16-4-fixed:

Fixed
=====

- An empty ``lang`` or ``xml:lang`` now marks an element's language as unknown, as HTML specifies, so ``:lang()`` no
  longer inherits an ancestor's language through it: ``<div lang=en><p lang="">`` stopped matching ``:lang(en)``. A
  quoted empty range, ``:lang("")``, matches elements whose language is unknown or never declared, where it matched
  nothing before. ``css_to_xpath`` translates both the same way (:pr:`2556`) by :user:`gaborbernat`.
- ``to_markdown`` with ``converters`` keeps ``*``/``**`` delimiters on emphasis that ends in punctuation unless a
  converted element writes right after it. Before, passing any converters made such runs fall back to raw ``<em>`` and
  ``<strong>`` tags, even when no converted element was near them (:pr:`2557`) by :user:`gaborbernat`.

.. _release-1-16-3:

**********************
 v1.16.3 (2026-11-21)
**********************

.. _release-1-16-3-fixed:

Fixed
=====

- ``turbohtml.etree`` covers three more ``lxml.html`` behaviors: ``ElementTree.iter`` iterates from the root element,
  ``ElementView.nsmap`` returns an empty mapping, and ``to_lxml`` / ``to_lxml_html`` strip characters XML cannot carry
  from text, tails and attribute values instead of raising ``ValueError`` or dropping the attribute (:pr:`2552`) by
  :user:`gaborbernat`.
- XPath on a ``from_lxml()`` copy resolves absolute paths from a document, as lxml does. The copy was a detached tree,
  so ``//h1`` inside a predicate searched only below the predicate's context node and ``/html`` matched nothing
  (:pr:`2553`) by :user:`gaborbernat`.
- ``turbohtml.etree``'s ``document_fromstring``, ``fromstring`` and ``fragment_fromstring`` make a ``<template>``'s
  content its children, as lxml does, and keep a ``<template shadowrootmode>`` as an ordinary template instead of
  attaching a shadow root. Before, ``len()``, iteration and ``itertext()`` on a template saw nothing, and a declarative
  shadow root's content was missing from ``text_content()`` and XPath. ``strip_elements`` now reaches template content
  (:pr:`2554`) by :user:`gaborbernat`.

.. _release-1-16-2:

**********************
 v1.16.2 (2026-11-21)
**********************

.. _release-1-16-2-fixed:

Fixed
=====

- ``to_markdown()`` writes breaks inside emphasis as Markdown hard breaks again when visible text separates them, as in
  ``<em>[Image OCR]<br>text<br>[End OCR]</em>``, instead of raw ``<br>`` tags. Only breaks with nothing visible between
  them, which would end the paragraph, stay tags (:pr:`2551`) by :user:`gaborbernat`.

.. _release-1-16-1:

**********************
 v1.16.1 (2026-11-21)
**********************

.. _release-1-16-1-fixed:

Fixed
=====

- ``rewrite()`` now raises ``MemoryError`` when running out of memory after its first edit, instead of calling the next
  handler with the error pending, which raised ``SystemError`` (:pr:`2540`) by :user:`gaborbernat`.
- ``to_markdown()`` keeps the whitespace of a ``<pre>``, ``<textarea>`` or ``<listing>`` it writes as raw HTML inside a
  table cell. The cell's text is folded onto one line, which turned each run of spaces and each line break in such an
  element into a single space; its line feeds and space runs are now written as character references (:pr:`2541`) by
  :user:`gaborbernat`.
- A streaming ``Tokenizer`` keeps a long named character reference run in one text token, as ``tokenize()`` does,
  instead of splitting its text once it passed 4096 code points (:pr:`2542`) by :user:`gaborbernat`.
- ``minify_css`` no longer reads memory it never wrote when an allocation fails inside a nested rule's selector or
  inside a function folded within another function's arguments; it raises ``MemoryError`` as everywhere else
  (:pr:`2543`) by :user:`gaborbernat`.
- ``minify_js()`` raises ``MemoryError`` again when an allocation for its scope analysis or fold bookkeeping fails,
  instead of returning its output (:pr:`2544`) by :user:`gaborbernat`.
- Text nested past the 512-level depth cap keeps its source order when the adoption agency moves its parent back under
  the cap: ``<a>``, 500 open elements and eight ``<div>``\s followed by ``<p>y<a>x`` used to read ``xy`` (:pr:`2545`) by
  :user:`gaborbernat`.
- A parse that ran out of memory while its open-element stack grew past 64 entries could read past the end of an
  internal array, and link resolution raised ``SystemError`` instead of ``MemoryError`` when percent-encoding a link ran
  out of memory (:pr:`2546`) by :user:`gaborbernat`.
- The parser keeps the DOM within its documented 512-level cap when the adoption agency moves a subtree, when closing a
  form or a misnested ``<a>`` removes an element from the middle of the open-element stack, and when it copies a
  selected option into a deep ``<selectedcontent>``: such markup used to nest elements past 512 levels,
  ``<form><div></form>`` repeated 600 times reaching 1019 (:pr:`2548`) by :user:`gaborbernat`.
- Pickling a node no longer recurses once per tree level. A node pickles as one flat list of its subtree's nodes, so a
  tree at the 512-level depth cap pickles on Python 3.11, where it raised ``RecursionError``, and in a thread with a
  small stack, where a tree a few hundred levels deep crashed the interpreter on Python 3.11 to 3.13. The payload is a
  third smaller and both pickling and unpickling are faster; pickles written by earlier releases still load (:pr:`2549`)
  by :user:`gaborbernat`.
- Parsing markup that leaves formatting elements open far down the stack of open elements, such as
  ``<i><h1><b><a><s><font><div>`` repeated, now takes linear time: each formatting tag used to scan the whole stack, so
  50,000 repeats took 3.1 seconds instead of 0.25 (:pr:`2550`) by :user:`gaborbernat`.

.. _release-1-16-0:

**********************
 v1.16.0 (2026-11-20)
**********************

.. _release-1-16-0-added:

Added
=====

- ``minify_css`` writes whole millisecond counts as seconds (``200ms`` → ``.2s``), 3D transform functions that fix two
  axes as their single-axis form (``translate3d(0,0,z)`` → ``translateZ(z)``), and drops an ``@media`` or ``@supports``
  block that an identical later block repeats (:pr:`2512`) by :user:`gaborbernat`.

.. _release-1-16-0-changes:

Changes
=======

- ``minify()`` writes text and attribute values in the shortest form that reparses to the same tree. ``&`` stays literal
  where it cannot start a reference, ``>`` and U+00A0 stay literal in text, an attribute value takes whichever quote it
  holds fewer of, and a value ending in ``/`` or holding a literal ``&`` drops its quotes. Pages come out 0.3-1.3%
  smaller in 0.6-2.8% fewer instructions (:pr:`2511`) by :user:`gaborbernat`.
- ``minify_css()`` merges rules across a ``/*! ... */`` bang comment between them and writes the comment after the
  merged rule. A comment takes no part in the cascade, so ``a{color:red}/*!k*/b{color:red}`` → ``a,b{color:red}/*!k*/``.
  A stylesheet of 200 identical rules split by bang comments comes out 41% smaller (:pr:`2535`) by :user:`gaborbernat`.
- ``minify_css()`` writes ``transform-origin`` and ``perspective-origin`` keywords as offsets, drops a zero z offset,
  writes a centered position as ``top`` or ``bottom``, drops ``ease`` from a ``transition`` layer that names its
  property first, and drops the initial ``outside`` and ``disc`` from ``list-style``. animate.css comes out 212 bytes
  smaller and foundation.css 121 bytes (:pr:`2537`) by :user:`gaborbernat`.

.. _release-1-16-0-fixed:

Fixed
=====

- RELAX NG validation no longer raises ``ValueError`` as too ambiguous for a valid document with repeated blocks of
  optional elements, and checking a block takes time in proportion to the elements it holds (:pr:`2448`) by
  :user:`gaborbernat`. (:issue:`2382`)
- XPath predicates that select the nearest node with ``[1]`` before another predicate, such as ``ancestor::b[1][@x]``,
  no longer slow down quadratically on long documents; results are unchanged (:pr:`2446`) by :user:`gaborbernat`.
  (:issue:`2444`)
- ``Range`` boundaries now follow the DOM live-range rules through ``normalize()`` and whitespace collapse. A boundary
  on a parent element at a text node that ``normalize()`` merges moves into the merged text, and a boundary past
  whitespace that the collapse drops shifts with the text, so ``compare_point()`` matches the text again (:pr:`2447`) by
  :user:`gaborbernat`. (:issue:`2445`)
- ``Element.after()`` in ``rewrite()`` on an unclosed raw-text element, such as a ``<script>`` or ``<style>`` with no
  end tag, now writes its text unescaped, so it reads back as written and a carriage return is written as a line feed.
  Text that would end the element early raises ``ValueError``, as it does for ``append()``; ``html=True`` content is
  written as given, as it is for ``append()`` (:pr:`2450`) by :user:`gaborbernat`. (:issue:`2449`)
- ``encode()`` now refuses U+000E, U+000F and U+001B under a stateful codec whatever its name, including one that cannot
  encode the sample characters the probe used before. Such a codec wrote the raw byte, which a decoder reads as a shift,
  so the markup could read back with a different meaning. ``tostring()`` writes the character as a reference, as it does
  for the ISO-2022 codecs (:pr:`2454`) by :user:`gaborbernat`. (:issue:`2453`)
- Encoding detection now agrees with chardetng on input that starts with an ASCII run followed by a non-ASCII byte. Such
  input could land on another single-byte encoding: ``b"a1111\xaa "`` detected as ISO-8859-4 where chardetng says
  windows-1252. The confidence reported for some of these inputs changes too, so with a ``threshold`` such input can now
  detect an encoding where it returned ``None`` (:pr:`2473`) by :user:`gaborbernat`.
- Encoding detection keeps GBK in the running when a four-byte GB18030 sequence ends in a 0xFF byte, or in an ASCII byte
  after a 0xA0 or 0xFE byte, as chardetng does. A stream such as ``b"\xe26\x90\xff0\xa3\x89"`` with a ``.cn`` hint now
  detects as GBK instead of IBM866 (:pr:`2487`) by :user:`gaborbernat`.
- Encoding detection no longer scores the ASCII byte that follows an unmapped Big5 character as a letter, as chardetng
  does. Some streams that hold such a pair now detect as Big5 instead of windows-1252 (:pr:`2488`) by
  :user:`gaborbernat`.
- On 32-bit builds, minifying a very large stylesheet or script, or escaping a very long identifier, now raises
  ``MemoryError`` instead of letting a buffer size wrap around and writing past the allocation (:pr:`2493`) by
  :user:`gaborbernat`.
- ``rewrite()`` no longer raises ``ValueError`` when ``Element.after()`` adds text to an unclosed ``<script>`` whose
  input already holds a ``<!--``. Text that would end the element early still raises ``ValueError`` (:pr:`2497`) by
  :user:`gaborbernat`.
- Writing a document with ``meta_charset=True`` no longer refuses text the declared encoding can represent: the bytes
  now come from the WHATWG encoder the ``<meta charset>`` names, and only a character with no byte in that encoding is
  refused (:pr:`2499`) by :user:`gaborbernat`.
- On a free-threaded build, appending an element that holds wrapped descendants into another tree no longer crashes when
  another thread moves one of those descendants at the same time. Releasing the old tree's references during the move
  could let the other thread change the subtree being walked (:pr:`2523`) by :user:`gaborbernat`.
- ``minify_js()`` folds integer arithmetic over literals with ``_`` separators. ``1_0+1`` printed as ``10+1``, which a
  second minification then folded to ``11``, so minifying the output again changed it (:pr:`2529`) by
  :user:`gaborbernat`.
- ``minify_js()`` keeps a read or write of a ``let``, ``const`` or ``class`` binding that can run before the declaration
  initializes it, since that access throws a ``ReferenceError``. It dropped ``x=2`` from ``x=2;let x=1`` and the read of
  ``x`` from ``y=x`` with ``y`` unused, also when the access sat in a hoisted function called early or after a skipped
  ``switch`` case (:pr:`2526`) by :user:`gaborbernat`.
- ``minify_js()`` keeps assignments to top-level bindings. It dropped ``x=2`` from ``var x=1;x=2`` when the script never
  read ``x`` again, but a top-level binding is a global that another script on the page can read (:pr:`2525`) by
  :user:`gaborbernat`.
- ``minify_js()`` keeps the name of an outer binding that a block function inside a same-named ``catch`` clause shadows.
  Annex B hoists such a function to a ``var`` of the enclosing function, but only the ``catch`` parameter kept its name,
  so in ``function g(){try{}catch(g){{function g(){}}}return typeof g}`` the renamed self-name changed ``typeof g`` from
  ``"undefined"`` to ``"function"`` (:pr:`2527`) by :user:`gaborbernat`.
- ``minify_js()`` no longer folds arithmetic over a legacy octal literal as if it were decimal: ``010*2`` became ``20``
  where it evaluates to ``16`` (:pr:`2528`) by :user:`gaborbernat`.
- ``minify_js()`` no longer inlines a function declaration into the body of a ``while`` or ``do``-``while`` loop written
  without braces, where the function was created again on every iteration. A block the output prints without braces also
  resolves its names as the output parses, so minifying the output again changes it in fewer cases (:pr:`2524`) by
  :user:`gaborbernat`.
- ``minify_js()`` weighs a number literal by the spelling it prints, not the one in the source, when deciding whether to
  copy it into every read. ``const h=3600000`` read twice now inlines as ``36e5`` in one pass; before, the second
  minification inlined it, so minifying the output again changed it (:pr:`2531`) by :user:`gaborbernat`.
- ``parse()`` again reports ``unexpected-null-character`` for a NUL inside a long run of plain Latin-1 text on x86-64.
  It dropped that error, while a streamed parse of the same string reported it (:pr:`2467`) by :user:`gaborbernat`.

.. _release-1-16-0-performance:

Performance
===========

- Parsing XML no longer copies plain attribute values twice: a value with no reference and no whitespace to normalize is
  written straight into the tree, cutting the parse of a document with a 100k-character attribute value about fourfold
  (:pr:`2464`) by :user:`gaborbernat`.
- Building elements with ``Element(...)`` and ``E.<tag>(...)`` from plain dicts runs faster: the mapping check skips the
  abstract base class and short attribute names are lowercased without a heap allocation (:pr:`2469`) by
  :user:`gaborbernat`.
- Encoding detection skips over long runs of ASCII in each candidate encoding instead of scoring them byte by byte, so
  detecting a mostly ASCII document with a legacy encoding takes much less time (:pr:`2470`) by :user:`gaborbernat`.
- Encoding detection returns sooner when a byte-order mark or a ``<meta>`` declaration decides the answer, both for a
  one-shot call and for a streamed detector, and reuses the result it builds for the default options (:pr:`2471`) by
  :user:`gaborbernat`.
- Decoding GB18030 text, which includes four-byte characters, runs faster for both two-byte and four-byte characters
  (:pr:`2472`) by :user:`gaborbernat`.
- XSLT transforms with many templates that match few nodes run faster (:pr:`2474`) by :user:`gaborbernat`.
- XSLT transforms that emit many literal or xsl:text nodes run faster (:pr:`2475`) by :user:`gaborbernat`.
- Comparing two elements with many attributes is faster, and so is comparing elements whose attributes come in the same
  order (:pr:`2477`) by :user:`gaborbernat`.
- Extracting links with ``links()`` builds each link record without a Python-level constructor call, so it runs faster
  (:pr:`2478`) by :user:`gaborbernat`.
- Node transform pipelines skip a type check for each stage that returns the node it was given, so they run slightly
  faster (:pr:`2479`) by :user:`gaborbernat`.
- Resolving a URL that needs no percent-encoding checks its characters with a lookup table, so base URL and link
  resolution spend less time on it (:pr:`2480`) by :user:`gaborbernat`.
- ``escape()`` is faster on text that contains characters above U+FFFF, such as emoji (:pr:`2481`) by
  :user:`gaborbernat`.
- ``IncrementalParser`` is faster on mostly ASCII input and on documents that contain a U+0000 character (:pr:`2482`) by
  :user:`gaborbernat`.
- Minifying a ``unicode-range`` descriptor with hundreds of ranges is up to twice as fast, most of all when the ranges
  are listed in descending order (:pr:`2483`) by :user:`gaborbernat`.
- Minifying a stylesheet whose rules repeat a selector with a body that matches an earlier rule no longer re-parses the
  repeated body, so such stylesheets minify about twice as fast (:pr:`2484`) by :user:`gaborbernat`.
- Minifying JavaScript is about ten percent faster on common libraries (:pr:`2485`) by :user:`gaborbernat`.
- ``normalize()`` and ``is_normalized()`` are faster on decomposable and combining text (:pr:`2486`) by
  :user:`gaborbernat`.
- XPath relational comparisons between two node-sets, such as ``//li < //b``, stop at the first matching pair and no
  longer convert every node of both sets (:pr:`2489`) by :user:`gaborbernat`.
- XPath ``set:distinct()`` is faster on large node-sets, since it no longer creates a Python string for each node
  (:pr:`2490`) by :user:`gaborbernat`.
- XPath ``str:concat()`` is faster when the text of each member sits in one text node, possibly under a chain of
  single-child elements, since the text is copied once into a result that is allocated once (:pr:`2491`) by
  :user:`gaborbernat`.
- Extracting publication dates is much faster on text without digits and on pages whose date comes late in the text
  (:pr:`2492`) by :user:`gaborbernat`.
- Building elements with ``Element(...)`` and ``E.<tag>(...)`` from a dict of attributes is faster again: the attribute
  loop no longer goes through helper calls for each attribute (:pr:`2495`) by :user:`gaborbernat`.
- Detecting a single-byte legacy encoding scores each candidate with a loop specialized to its kind, so detecting
  windows-1251 or windows-1252 text takes 13-20% fewer instructions (:pr:`2504`) by :user:`gaborbernat`.
- ``base_url()`` and ``meta_refresh()`` skip the URL parse for an already canonical fallback and resolve a plain
  relative path such as ``/sub/`` or ``next.html`` without it, taking 14-17% fewer instructions (:pr:`2505`) by
  :user:`gaborbernat`.
- :func:`turbohtml.detect.normalize` and :func:`turbohtml.detect.is_normalized` call straight into C, and the quick
  check stops at the first character that needs work, so normalizing is up to about a third faster (:pr:`2507`) by
  :user:`gaborbernat`.
- ``text`` of a subtree with a single Text node builds its ``str`` straight from where the characters sit, copied once
  in their own width instead of widened to UCS-4 and narrowed back, and no longer leaves a UCS-4 copy of the text in the
  tree; one 256 KiB Text node reads about 15x faster (:pr:`2508`) by :user:`gaborbernat`.
- Parsing a document stored with 2-byte characters scans text across line breaks in one vector pass, as 1-byte input
  already did, and checks the input for carriage returns and NUL characters with vector compares (:pr:`2509`) by
  :user:`gaborbernat`.
- Detecting an encoding takes fewer instructions: Windows-1251 text about half as many, a repeated :func:`detect
  <turbohtml.detect.detect>` of a short ASCII or byte-order-marked input about a third, and :class:`EncodingDetector
  <turbohtml.detect.EncodingDetector>` fed 16-byte chunks about a third. The detector now runs construction, ``feed``,
  ``reset``, ``done`` and ``result`` in C; an instance no longer accepts arbitrary attributes or weak references
  (:pr:`2510`) by :user:`gaborbernat`.
- ``minify_css`` no longer rescans the inner calls of a deeply nested value once per enclosing function, cutting the
  minification of nested ``var()`` fallbacks about fivefold (:pr:`2512`) by :user:`gaborbernat`.
- XML Schema validation resolves each element and attribute declaration once at compile time, so validating a document
  runs about 30% faster, and an element with hundreds of declared attributes up to 13 times faster (:pr:`2513`) by
  :user:`gaborbernat`.
- XSLT transforms with ``method="text"`` output build their result string in one pass, and template lookup skips match
  sets and caches it does not need, so text-heavy transforms run about twice as fast (:pr:`2515`) by
  :user:`gaborbernat`.
- :class:`~turbohtml.build.ElementMaker` tag lookups such as ``E.div`` and positional :class:`~turbohtml.Element` calls
  run in C, and building elements is about twice as fast (:pr:`2516`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.linkify` runs the default :func:`~turbohtml.clean.nofollow` and
  :func:`~turbohtml.clean.target_blank` callbacks in C, so linking prose is about a third faster (:pr:`2518`) by
  :user:`gaborbernat`.
- Detecting Shift_JIS text runs about three times faster. ``detect()`` with its default cache and ``parse(...,
  detect_encoding=True)`` also stop scoring single-byte encodings once they can no longer win, which speeds up Cyrillic
  and Latin detection as well (:pr:`2519`) by :user:`gaborbernat`.
- An XPath expression whose result is ``str:concat`` over text, comments, single-text element chains or attribute values
  builds its ``str`` straight from where the characters sit, in their narrowest width, instead of through a UCS-4 buffer
  it then scans and narrows; ten 32,768-character nested nodes concatenate about 25x faster (:pr:`2520`) by
  :user:`gaborbernat`.
- Serializing a whole document reserves room for output that runs past the input, so the common case needs one
  allocation instead of a realloc that copies the buffer, and timings no longer shift with heap layout (:pr:`2534`) by
  :user:`gaborbernat`.
- Comparing elements whose attributes come in a different order is faster (:pr:`2536`) by :user:`gaborbernat`.
- XPath ``count()`` over a descendant step, such as ``count(//a)``, is faster (:pr:`2538`) by :user:`gaborbernat`.
- Detecting the encoding of mostly ASCII bytes is faster (:pr:`2539`) by :user:`gaborbernat`.
- Importing ``turbohtml`` and opening CLI help are faster on Python 3.15 because modules load when their functions are
  used (:pr:`2459`) by :user:`gaborbernat`.
- ``minify_js()`` copies a literal into the closures that read its binding when the declarators before it in the
  function's first statement run no code, not only when it is the first declarator, so a module that opens with a run of
  constants, as lodash does, minifies 0.2% smaller (:pr:`2524`) by :user:`gaborbernat`.
- ``minify_js()`` drops the names of a declaration's trailing declarators that the next statement reads once, in order,
  or that nothing reads, keeping their initializers, so code that declares call results to use them once minifies 29-46%
  smaller. A fold pass also skips the functions the pass before it left unchanged, so jquery, lodash and underscore
  minify with 4-9% fewer instructions (:pr:`2524`) by :user:`gaborbernat`.
- ``minify_js()`` folds a conditional with a ``true`` or ``false`` branch into a short circuit of the same value:
  ``c?x:!0`` becomes ``!c||x``, ``c?!1:x`` becomes ``!c&&x``, and with a comparison ``c``, ``c?x:!1`` becomes ``c&&x``
  (:pr:`2530`) by :user:`gaborbernat`.
- ``minify_js()`` lets a local take the name of a top-level binding that nothing in the script reads or writes, since no
  reference to that binding can be captured, so one more single-letter name is free in such scripts (:pr:`2524`) by
  :user:`gaborbernat`.
- ``minify_js()`` lets a nested function reuse the short name of an outer binding it never reads, and gives the shortest
  names to the most-read bindings first. Output gets smaller, and minifying it a second time now returns it unchanged in
  cases where names used to shift between runs (:pr:`2524`) by :user:`gaborbernat`.
- ``minify_js()`` moves a single-use initializer into the object or computed key of a property access in the next
  statement: ``var b=g();return b.slice(1)`` becomes ``return g().slice(1)`` (:pr:`2530`) by :user:`gaborbernat`.
- ``minify_js()`` re-spells a string literal from its value when that is shorter: an escaped character is written as
  itself, the quote the value holds fewer of delimits it, and a ``+`` chain of strings joins across quote styles, so
  lodash minifies 0.9% smaller (:pr:`2524`) by :user:`gaborbernat`.
- ``minify_js()`` rewrites a conditional whose two arms call the same name with arguments that differ in one place,
  ``c?g(a):g(b)``, as ``g(c?a:b)`` when evaluating the test can neither throw nor run code, so a chain of guard returns
  that each call one function minifies about 20% smaller (:pr:`2524`) by :user:`gaborbernat`.
- ``minify_js()`` turns a guard ``if(c)return;`` at the top of a function body, or ``if(c)continue;`` at the top of a
  loop body, into ``if(!c){...}`` around the statements after it, which drops the jump for a pair of braces. It did this
  only when every following statement was an expression; it now also does it for loops, ``var`` declarations and other
  statements, as long as none declares a ``let``, ``const``, ``class`` or function the block would rescope (:pr:`2530`)
  by :user:`gaborbernat`.
- ``minify_js()`` writes ``===`` and ``!==`` as ``==`` and ``!=`` whenever both operands are certain to share a type,
  not only for ``typeof``, ``!`` and ``void``: ``+a!==+a``, ``1/+a===1/b``, ``""+a===b+""``, ``a>>>0===b>>>0`` and
  ``delete a.b===!c`` all lose a byte (:pr:`2530`) by :user:`gaborbernat`.
- ``minify_js()`` writes ``return void 0`` as a bare ``return``, which lets a guard such as ``if(a)return void 0;g()``
  fold to ``a||g()``. A function that ends in ``return c?x:void 0`` ends in ``if(c)return x`` instead, and
  ``if(c)return;return x`` merges into a conditional return like any other pair of returns (:pr:`2530`) by
  :user:`gaborbernat`.
- ``minify_js()`` writes a hexadecimal, octal or binary literal in decimal when that is shorter and the value is exact:
  ``0x10000`` becomes ``65536`` and ``0x3E8`` becomes ``1e3``. Integer arithmetic over such literals now folds as well,
  so ``4*0x40`` becomes ``256`` in one pass instead of two (:pr:`2530`) by :user:`gaborbernat`.

.. _release-1-15-12:

***********************
 v1.15.12 (2026-11-17)
***********************

.. _release-1-15-12-fixed:

Fixed
=====

- Base URL, meta refresh and link extraction now skip ``<base>`` and refresh ``<meta>`` inside ``<template>``, and SVG
  or MathML ``base`` and ``meta`` elements, as browsers do (:pr:`2231`) by :user:`gaborbernat`. (:issue:`1685`)
- XSD range facets now follow XML Schema for NaN bounds, including list items, and for long decimal and integer values
  that rounding used to misjudge (:pr:`2242`) by :user:`gaborbernat`. (:issue:`1736`)
- ``to_markdown()`` drops comments from tables and lists nested in pipe-table cells, where a comment ending in a dash
  used to show as visible text (:pr:`2226`) by :user:`gaborbernat`. (:issue:`2223`)
- Inserting or replacing HTML inside a MathML annotation-xml with an HTML encoding now creates HTML elements, and
  sanitizing MathML children placed there escapes them (:pr:`2229`) by :user:`gaborbernat`. (:issue:`2228`)
- XSD length, minLength, maxLength, totalDigits and fractionDigits facets now apply their limits exactly, where large
  limits used to be distorted (:pr:`2247`) by :user:`gaborbernat`. (:issue:`2232`)
- Content added with ``prepend()`` or ``append()`` now stays in place when a :func:`~turbohtml.rewrite.rewrite` handler
  unwraps the element with ``remove_and_keep_content()`` (:pr:`2248`) by :user:`gaborbernat`. (:issue:`2233`)
- ``minify_css()`` keeps a string's value when a line continuation follows a hex escape, instead of joining the escape
  to the next character (:pr:`2241`) by :user:`gaborbernat`. (:issue:`2234`)
- Sanitizing a kept ``<style>`` whose last declaration has an unclosed parenthesis no longer appends another ``;}`` on
  each pass, so re-sanitizing the output returns it unchanged (:pr:`2251`) by :user:`gaborbernat`. (:issue:`2235`)
- Refresh ``<meta>`` content on XML input is now scheme-checked whatever the case or order of its ``http-equiv``
  attributes (:pr:`2261`) by :user:`gaborbernat`. (:issue:`2237`)
- Non-ASCII list bullets, emphasis and strong wrappers, and the ``to_text()`` cell separator and default image alt are
  now written as given instead of as mojibake (:pr:`2239`) by :user:`gaborbernat`. (:issue:`2238`)
- ``minify_js()`` accepts ``get``, ``set`` and ``async`` as shorthand names with a default value in destructuring
  patterns instead of raising an error (:pr:`2243`) by :user:`gaborbernat`. (:issue:`2240`)
- The strict language filter now judges a subdomain language on the host a browser opens, so every spelling of one host
  gets the same result (:pr:`2273`) by :user:`gaborbernat`. (:issue:`2244`)
- Escape the text of a raw-text node such as ``style`` or ``xmp`` when :func:`~turbohtml.clean.linkify` returns it as a
  string (:pr:`2249`) by :user:`gaborbernat`. (:issue:`2245`)
- ``Node.resolve_links()`` now resolves a link with a different special scheme and extra slashes before its host, such
  as ``ftp:///example.com/p``, to the host it names (:pr:`2268`) by :user:`gaborbernat`. (:issue:`2250`)
- XSD ``xs:any`` and ``xs:anyAttribute`` wildcards now match the elements and attributes their namespace, occurrence and
  processing settings admit, so validation verdicts follow them (:pr:`2256`) by :user:`gaborbernat`. (:issue:`2252`)
- Compiling an XSD schema now raises ``ValueError`` for a group in a content model that has no ``ref`` attribute,
  instead of accepting it (:pr:`2258`) by :user:`gaborbernat`. (:issue:`2253`)
- XSLT literal result elements now honor their own ``xsl:exclude-result-prefixes`` attribute, so excluded namespace
  declarations are no longer copied to the output (:pr:`2259`) by :user:`gaborbernat`. (:issue:`2254`)
- A carriage return in script, style or other raw-text content is now written as a line feed, and rewritten text writes
  it as ``&#13;`` (:pr:`2284`) by :user:`gaborbernat`. (:issue:`2255`)
- ``minify_js()`` folds long chains of string literals joined with ``+`` in time that grows linearly with the chain's
  length (:pr:`2264`) by :user:`gaborbernat`. (:issue:`2257`)
- ``:has()`` with child or sibling combinators in its argument no longer slows quadratically on deeply nested documents
  (:pr:`2271`) by :user:`gaborbernat`. (:issue:`2262`)
- Attribute names with a lone surrogate are now returned as parsed (:pr:`2265`) by :user:`gaborbernat`. (:issue:`2263`)
- A label passed as encoding= that contains a NUL byte now raises LookupError, and the error shows the whole label
  (:pr:`2274`) by :user:`gaborbernat`. (:issue:`2269`)
- ``minify_js()`` raises an error for a string, template or regex token where a property name must be, such as after
  ``.`` or as a template key (:pr:`2275`) by :user:`gaborbernat`. (:issue:`2270`)
- Node.encode with meta_charset now raises ValueError when the encoded bytes would read back as different text under the
  declared encoding, instead of writing them (:pr:`2282`) by :user:`gaborbernat`. (:issue:`2276`)
- ``Node.resolve_links()`` now resolves a special-scheme link written without slashes before its host, and reads a
  backslash as a path separator, as a browser does (:pr:`2295`) by :user:`gaborbernat`. (:issue:`2277`)
- Range facets on ``xs:gYear``, ``xs:gYearMonth``, ``xs:gMonth``, ``xs:gMonthDay`` and ``xs:gDay`` now reject values
  outside their bounds (:pr:`2279`) by :user:`gaborbernat`. (:issue:`2278`)
- Schemas with a top-level group, complex type, simple type, attribute or attribute group that has no name now fail to
  compile with ``ValueError`` (:pr:`2281`) by :user:`gaborbernat`. (:issue:`2280`)
- Streaming parsers no longer buffer unfinished character references beyond their output: long named runs and numeric
  digits leave the input as they arrive (:pr:`2294`) by :user:`gaborbernat`. (:issue:`2283`)
- ``minify_js()`` keeps input that ends right after a member dot unchanged, as it did before the literal-token check,
  instead of raising an error (:pr:`2287`) by :user:`gaborbernat`. (:issue:`2285`)
- Converting HTML to Markdown no longer takes quadratic time on a run of digits followed by elements that write no
  Markdown (:pr:`2296`) by :user:`gaborbernat`. (:issue:`2286`)
- XPath predicates that look at ancestor, sibling, preceding or following nodes no longer slow down quadratically on
  long documents; results are unchanged (:pr:`2314`) by :user:`gaborbernat`. (:issue:`2288`)
- RELAX NG schemas that nest ``group`` pairs of optional elements now accept valid documents instead of raising
  ``ValueError`` as too ambiguous (:pr:`2326`) by :user:`gaborbernat`. (:issue:`2290`)
- XSD validation now checks prefixed attributes against declarations and wildcards by namespace, so anyAttribute
  namespace and processContents settings apply to them. Undeclared xml: attributes are now reported (:pr:`2330`) by
  :user:`gaborbernat`. (:issue:`2291`)
- A live Range now moves its boundaries when text is replaced, deleted, split or normalized and when nodes are removed
  or inserted, so offsets and comparisons stay correct (:pr:`2323`) by :user:`gaborbernat`. (:issue:`2292`)
- Serializing markup under an ISO-2022 codec registered under another name now refuses U+000E, U+000F and U+001B, as the
  built-in ISO-2022 codecs do (:pr:`2315`) by :user:`gaborbernat`. (:issue:`2305`)
- A carriage return in an attribute value written by ``rewrite()`` is now written as ``&#13;``, and in a comment as a
  line feed, so the output reads back as the same value (:pr:`2313`) by :user:`gaborbernat`. (:issue:`2307`)
- An+B pseudo-classes such as ``:nth-child()`` now clamp each coefficient to the 32-bit ``int`` range, as browsers do,
  including its most negative value (:pr:`2319`) by :user:`gaborbernat`. (:issue:`2311`)
- Converting HTML to Markdown keeps runs of spaces in link titles and destinations inside table cells, so the link reads
  back unchanged (:pr:`2332`) by :user:`gaborbernat`. (:issue:`2317`)
- ``Node.resolve_links()`` now drops a default or empty port, resolves dot segments and lowercases the host of an
  absolute special-scheme link, as a browser does (:pr:`2342`) by :user:`gaborbernat`. (:issue:`2320`)
- ``minify_css()`` gives the same output when run on its own output for filter values with unclosed functions, and for
  values with escapes before a number or identifier (:pr:`2348`) by :user:`gaborbernat`. (:issue:`2324`)
- Converting HTML to Markdown keeps a list or block quote nested past the indentation limit intact, writing the
  outermost one as HTML so its content stays in place (:pr:`2351`) by :user:`gaborbernat`. (:issue:`2333`)
- ``Node.resolve_links()`` now writes a numeric host as a browser reads it, in dotted-decimal form: ``https://123/p``
  becomes ``https://0.0.0.123/p``, and ``http://0x7f.1/`` becomes ``http://127.0.0.1/`` (:pr:`2379`) by
  :user:`gaborbernat`. (:issue:`2344`)
- ``Node.resolve_links()`` now removes dot segments from links under non-special schemes such as ``foo://`` or
  ``sftp://``, as browsers do, and keeps the root of a path such as ``/..//p`` in place (:pr:`2393`) by
  :user:`gaborbernat`. (:issue:`2345`)
- Text past 512 levels of nesting now keeps its source order, so tables and lists deeper than the parser's cap no longer
  reorder (:pr:`2417`) by :user:`gaborbernat`. (:issue:`2352`)
- Every XPath axis now skips the document's doctype, which ``node()`` used to match, so results contain only elements,
  comments and processing instructions (:pr:`2376`) by :user:`gaborbernat`. (:issue:`2375`)
- Minifying a document nested past 512 levels now returns its markup unchanged, so the output reparses to the same tree
  (:pr:`2425`) by :user:`gaborbernat`. (:issue:`2380`)
- XPath predicates that select a node by position, or that look down a subtree, no longer slow down quadratically on
  long documents; results are unchanged (:pr:`2398`) by :user:`gaborbernat`. (:issue:`2381`)
- ``Node.resolve_links()`` now resolves a fragment-only link against a base with an opaque path, such as ``foo:a/b``, by
  keeping the base path and query and taking the link fragment, as browsers do (:pr:`2399`) by :user:`gaborbernat`.
  (:issue:`2394`)
- ``Node.resolve_links()`` now decodes a percent-encoded host name, as browsers do, so ``https://%41.com/p`` resolves to
  ``https://a.com/p`` instead of keeping the escapes (:pr:`2402`) by :user:`gaborbernat`. (:issue:`2395`)
- ``Node.resolve_links()`` now writes an internationalized host name in its ASCII form, as browsers do, so
  ``https://例.jp/p`` becomes ``https://xn--fsq.jp/p`` (:pr:`2405`) by :user:`gaborbernat`. (:issue:`2396`)
- ``Node.resolve_links()`` now writes the root path ``/`` for a special-scheme link with no path, so ``https://h?q``
  becomes ``https://h/?q`` and ``https://h:443`` becomes ``https://h/``, as browsers do (:pr:`2407`) by
  :user:`gaborbernat`. (:issue:`2397`)
- ``Node.resolve_links()`` now reads the host of a special-scheme base written without slashes, so ``http:opaque`` is
  the host ``opaque`` and the link ``x`` becomes ``http://opaque/x``, as browsers do (:pr:`2410`) by
  :user:`gaborbernat`. (:issue:`2400`)
- ``normalize_url()``, ``resolve_links()`` and ``<base href>`` now keep a non-ASCII host that UTS #46 rejects as
  written, such as one with a bidi-rule or joiner violation, a leading combining mark, or an undecodable ``xn--`` label,
  where they punycoded it (:pr:`2418`) by :user:`gaborbernat`. (:issue:`2403`)
- ``Node.resolve_links()`` now resolves links against the base as a browser parses it, so an upper-case host, a default
  port or dot segments in the base no longer carry into the link: ``https://H.Example/a/b`` with ``x`` becomes
  ``https://h.example/a/x`` (:pr:`2413`) by :user:`gaborbernat`. (:issue:`2404`)
- ``Node.resolve_links()`` now reads ``file:`` links as browsers do, so ``file://h`` becomes ``file://h/`` and
  ``file://localhost/a`` becomes ``file:///a``, where the link was kept as written before (:pr:`2415`) by
  :user:`gaborbernat`. (:issue:`2406`)
- Minifying no longer nests an element inside its own kind when the reparse would close the outer one, so the markup
  comes back as written (:pr:`2414`) by :user:`gaborbernat`. (:issue:`2408`)
- Minifying a document whose ``<noscript>`` holds a ``<frameset>`` tag now returns the markup as written, instead of
  dropping its content (:pr:`2421`) by :user:`gaborbernat`. (:issue:`2411`)
- ``Node.resolve_links()`` now leaves a link as written under a base the URL standard rejects, such as ``http:`` or
  ``https://h:99999/a``, where it joined the link to the base or raised ``ValueError`` (:pr:`2416`) by
  :user:`gaborbernat`. (:issue:`2412`)
- ``extract_links()`` now resolves links against a base URL as browsers parse it, so dot segments in the base are
  removed, and a base that does not parse keeps absolute links and drops relative ones instead of raising ``ValueError``
  (:pr:`2420`) by :user:`gaborbernat`. (:issue:`2419`)
- ``clean_url()`` and ``extract_links()`` now percent-encode a space or other Unicode whitespace in a URL's userinfo,
  path, query and fragment, as browsers do, instead of dropping it, and drop a link whose host holds whitespace
  (:pr:`2426`) by :user:`gaborbernat`. (:issue:`2423`)
- ``Node.resolve_links()`` now percent-encodes a space, a line separator or other non-ASCII character in a link,
  relative or absolute, as browsers do. It used to leave such a character as written (:pr:`2429`) by
  :user:`gaborbernat`. (:issue:`2424`)
- The URL language filter now reads a percent-encoded unreserved character in a leading path segment as its decoded
  form, so ``/%64e/`` marks German and is rejected for English. Escapes of other characters, such as ``%2F``, stay
  literal as before (:pr:`2432`) by :user:`gaborbernat`.
- The XSD validator now accepts a value that matches any ``pattern`` facet of one restriction, as XSD Part 2 §4.3.4.3
  requires, instead of requiring all of them to match. Patterns inherited from a base type still all apply by Bernát
  Gábor.
- XPath predicates that compare with ``=`` or ``!=`` no longer slow down quadratically on PyPy and on CPython before
  3.12; results are unchanged (:pr:`2437`) by :user:`gaborbernat`.
- XSD range facets on ``xs:gYear`` no longer read past the end of a year with no timezone, so a negative year such as
  ``-0045`` is rejected by ``minInclusive="-0044"`` every time instead of only sometimes by Bernát Gábor.
- ``base_url()`` now normalizes its ``fallback`` as the URL standard parses it, both when the document has no ``<base
  href>`` and when a ``<base href>`` resolves against it, so ``http:site.example`` reads as ``http://site.example/`` and
  ``HTTP://Site.Example`` as ``http://site.example/``. A fallback that does not parse is still returned as written
  (:pr:`2431`) by :user:`gaborbernat`.

.. _release-1-15-12-security:

Security
========

- A reconstructed formatting element keeps its attributes in serialized output when its original start tag is not in the
  same output (:pr:`2225`) by :user:`gaborbernat`.
- ``computed_style()`` no longer slows down quadratically on ``:has()`` rules that read ``:scope`` across long sibling
  runs; past a work allowance it raises :exc:`ValueError` instead (:pr:`2222`) by :user:`gaborbernat`.

.. _release-1-15-12-performance:

Performance
===========

- XML Schema validation checks content models with fewer name comparisons, so validating against a schema runs faster
  (:pr:`2331`) by :user:`gaborbernat`. (:issue:`2329`)
- Converting HTML with nested lists or block quotes to Markdown runs faster, since nesting is checked once per outermost
  container (:pr:`2372`) by :user:`gaborbernat`. (:issue:`2367`)

.. _release-1-15-11:

***********************
 v1.15.11 (2026-11-16)
***********************

.. _release-1-15-11-fixed:

Fixed
=====

- Prevent phone-number extensions with many separators from writing past the recognizer's chunk buffer. Preserve XML
  comment boundaries after invalid controls are removed and exact carriage returns and line feeds in CLI text files.
  Deeply nested XPath expressions now raise ``XPathDepthError`` during parsing, matching evaluation (:pr:`1675`) by
  :user:`gaborbernat`.
- ``Element.insert()`` and ``ElementView.insert()`` no longer slow down with the number of siblings when inserting near
  either end of a long child list (:pr:`2150`) by :user:`gaborbernat`. (:issue:`1695`)
- After a handler edit, :func:`~turbohtml.rewrite.rewrite` writes the markup that follows, and a ``<`` the edit left
  before it, so a browser reads them as it read the input (:pr:`2146`) by :user:`gaborbernat`. (:issue:`1701`)
- XML Schema validation now rejects child elements in an element declared with an inline ``xs:simpleType``, as it
  already does for a ``type=`` declaration (:pr:`2127`) by :user:`gaborbernat`. (:issue:`1708`)
- Reading or clearing every attribute of an element with many attributes, or removing them by name from either end, now
  takes time linear in the attribute count (:pr:`2174`) by :user:`gaborbernat`. (:issue:`1709`)
- Multi-step XSD extensions now require every base type's content, so complete documents are accepted and incomplete
  ones rejected; invalid xs:all extensions now raise (:pr:`2135`) by :user:`gaborbernat`. (:issue:`1716`)
- Keep :func:`~turbohtml.cssom.computed_style` fast on deeply nested documents in any call order, instead of restyling
  every ancestor on each call (:pr:`2181`) by :user:`gaborbernat`. (:issue:`1718`)
- Sanitizer checks now judge each value as the XML serializer writes it too, so dropped control characters can no longer
  rejoin CSS, URLs, or template markers the checks refused (:pr:`2116`) by :user:`gaborbernat`. (:issue:`1728`)
- Minified CSS keeps the separator after a name ending in an escaped character, so the output parses as the input did
  (:pr:`2161`) by :user:`gaborbernat`. (:issue:`1729`)
- Read ``<meta http-equiv=refresh>`` targets as browsers do, so ``links()``, ``rewrite_links()``, ``resolve_links()``
  and ``meta_refresh()`` agree, and text right after the delay is no redirect (:pr:`2126`) by :user:`gaborbernat`.
  (:issue:`1737`)
- A loop of :class:`~turbohtml.Range` calls over the children of one wide element no longer slows down with the square
  of the child count (:pr:`2144`) by :user:`gaborbernat`. (:issue:`1743`)
- :func:`turbohtml.clean.minify_css` no longer brings to life an ``@import``, ``@namespace``, ``@charset`` or ``@layer``
  statement that browsers ignore, and keeps an empty rule that holds one back (:pr:`2145`) by :user:`gaborbernat`.
  (:issue:`1745`)
- XPath regex searches with back-references now count every capture group against the step limit, so such patterns raise
  ``ValueError`` instead of running past it (:pr:`2131`) by :user:`gaborbernat`. (:issue:`1746`)
- XPath expressions that nest predicates or operators around ``matches()``, ``replace()`` or extension functions no
  longer slow down with each level of nesting (:pr:`2179`) by :user:`gaborbernat`. (:issue:`1748`)
- rewrite() no longer adds a tag where an empty end tag or removed node sat between a ``<`` and text, including raw text
  past the nesting cap (:pr:`2195`) by :user:`gaborbernat`. (:issue:`1752`)
- Keep the doctype's public and system identifiers and forced quirks mode in :meth:`~turbohtml.Node.to_source`, so the
  output reparses in the source's document mode (:pr:`2141`) by :user:`gaborbernat`. (:issue:`1757`)
- ``rewrite()`` no longer lets a removed ``<script>`` through on pages nested past 8,192 open elements; edits it cannot
  apply there raise ``ValueError`` (:pr:`2196`) by :user:`gaborbernat`. (:issue:`1758`)
- Link extraction, rewriting and sanitizing now read ``srcset`` candidates like a browser: commas inside parentheses no
  longer split a candidate, and candidates with invalid descriptors are skipped (:pr:`2148`) by :user:`gaborbernat`.
  (:issue:`1759`)
- Repeatedly assigning ``Text.data``, ``Comment.data`` or the ``etree`` ``text`` and ``tail`` properties now keeps
  memory proportional to the current text instead of every value assigned (:pr:`2133`) by :user:`gaborbernat`.
  (:issue:`1760`)
- Minifying a ``style`` attribute now drops the rest of a declaration broken by a ``{}`` block or a stray ``}``, rather
  than letting it apply (:pr:`2151`) by :user:`gaborbernat`. (:issue:`1763`)
- XML Schema and RELAX NG range facets now judge the whole of a long numeric value instead of a truncated prefix of it
  (:pr:`2164`) by :user:`gaborbernat`. (:issue:`1764`)
- ``xs:list`` and ``xs:union`` values are now checked against their item or member types, including ``xs:NMTOKENS``,
  ``xs:IDREFS`` and ``xs:ENTITIES``, instead of accepting any text (:pr:`2147`) by :user:`gaborbernat`. (:issue:`1765`)
- Style attributes and ``<style>`` bodies no longer keep properties outside ``css_properties`` that browsers apply, and
  drop declarations containing a unicode-range token (:pr:`2137`) by :user:`gaborbernat`. (:issue:`1768`)
- Edits that leave ``<style>`` elements alone no longer make :func:`~turbohtml.cssom.computed_style` recompile every
  sheet, and changes to a style's type or text apply at once (:pr:`2166`) by :user:`gaborbernat`. (:issue:`1770`)
- A code block whose language contains a backtick is now fenced without that language, so its text stays code instead of
  being read as Markdown (:pr:`2153`) by :user:`gaborbernat`. (:issue:`1771`)
- Serialized and minified HTML no longer lets a script run past its end tag and turn later content into live markup
  (:pr:`2173`) by :user:`gaborbernat`. (:issue:`1773`)
- Long ``<meta>`` charset values are read in full, so padded labels resolve, and a ``charset`` that names no encoding no
  longer hides a ``content`` declaration, as in browsers (:pr:`2155`) by :user:`gaborbernat`. (:issue:`1775`)
- ``minify`` output now reads the same in browsers that run scripts: ``<noscript>`` content is copied from the source,
  and a page whose ``<noscript>`` content parses differently there keeps everything after it unminified (:pr:`2154`) by
  :user:`gaborbernat`. (:issue:`1776`)
- XPath function calls with many arguments now run in linear time when the expression uses regex or extension functions
  (:pr:`2156`) by :user:`gaborbernat`. (:issue:`1778`)
- minify_css keeps the separators that a unicode-range start, an unclosed calc() or a universal selector needs, and
  stops crashing on some bang comments (:pr:`2198`) by :user:`gaborbernat`. (:issue:`1835`)
- ``minify_css`` keeps a hash color that contains a CSS escape as written instead of shortening it, so the escape no
  longer swallows the closing brace of its rule (:pr:`2191`) by :user:`gaborbernat`. (:issue:`1849`)
- ``minify_css`` keeps a rule whose selector starts with a combinator, such as ``>`` or ``~``, rather than dropping it
  or merging it into the rule before (:pr:`2192`) by :user:`gaborbernat`. (:issue:`1850`)
- CSS minification now keeps a selector with three or more colons as written, and minifying the output again changes
  nothing (:pr:`2200`) by :user:`gaborbernat`. (:issue:`1851`)
- Minified CSS no longer glues a ``calc()``-unwrapped value to the token after it, and a ``calc()`` group left open at
  end of input folds in one pass (:pr:`2197`) by :user:`gaborbernat`. (:issue:`1852`)
- Minifying CSS with stray brackets, hex escapes or CDO/CDC tokens now gives the same output on a second pass, drops
  declarations whose name holds a bracket, and folds an unclosed nested ``calc()`` (:pr:`2194`) by :user:`gaborbernat`.
  (:issue:`1853`)
- Sanitized markup now re-parses to the same tree when an option or optgroup would otherwise nest inside an option
  (:pr:`1856`) by :user:`gaborbernat`. (:issue:`1854`)
- Reparsing serialized output no longer changes a ``selectedcontent`` placed after its option (:pr:`1861`) by
  :user:`gaborbernat`. (:issue:`1859`)
- Sanitized output no longer writes implied tbody, tr, or colgroup tags a policy omits; REMOVE now keeps cells under
  them (:pr:`1862`) by :user:`gaborbernat`. (:issue:`1860`)
- Content after a table element or template refused at the nesting limit is kept, and a refused template's end tag
  closes only that template (:pr:`1865`) by :user:`gaborbernat`. (:issue:`1863`)
- Serialization writes carriage returns as ``&#13;`` in text and attribute values, so sanitized and minified output
  stays unchanged when parsed and serialized again (:pr:`1866`) by :user:`gaborbernat`. (:issue:`1864`)
- Named groups holding an ``xs:all`` now accept their children in any order, and an ``xs:all`` nested in a sequence or
  choice fails to compile (:pr:`2028`) by :user:`gaborbernat`. (:issue:`2015`)
- XSD validation now accepts valid content for repeated particles with minOccurs of two or more whose repetitions can
  match no children (:pr:`2075`) by :user:`gaborbernat`. (:issue:`2017`)
- Canonical XML and XML serialization now drop characters XML 1.0 forbids from CDATA sections, text and attribute
  values, so the output parses (:pr:`2039`) by :user:`gaborbernat`. (:issue:`2024`)
- :meth:`turbohtml.Node.canonicalize` on HTML-parsed trees now renders the ``xmlns:`` declarations that prefixed names
  use, so the output reparses in the same namespaces; a relative namespace URI raises ``ValueError`` (:pr:`2040`) by
  :user:`gaborbernat`. (:issue:`2025`)
- A schema that repeats an ``xs:all`` group, through a group reference or an ``xs:all`` element with maxOccurs above 1,
  now fails to compile (:pr:`2031`) by :user:`gaborbernat`. (:issue:`2029`)
- A schema that extends an ``xs:all`` content model with particles now fails to compile, and an extension without
  particles validates the base's members in any order (:pr:`2042`) by :user:`gaborbernat`. (:issue:`2032`)
- Schemas that set ``minOccurs`` or ``maxOccurs`` on an ``xs:all``, ``xs:sequence``, or ``xs:choice`` inside an
  ``xs:group`` now fail to compile instead of ignoring the occurrence (:pr:`2071`) by :user:`gaborbernat`.
  (:issue:`2060`)
- XML output and ``canonicalize()`` now keep each element in its namespace when the parent element is left out because
  its name is not a valid XML name (:pr:`2063`) by :user:`gaborbernat`. (:issue:`2062`)
- RELAX NG validation of a repeated ``interleave`` of optional children now takes time linear in the number of children,
  and some such schemas no longer raise as too ambiguous (:pr:`2076`) by :user:`gaborbernat`. (:issue:`2064`)
- Validating with a shared ``RelaxNG`` schema no longer writes into its compiled patterns, which raced with concurrent
  validations on free-threaded builds (:pr:`2118`) by :user:`gaborbernat`. (:issue:`2108`)
- ``xsl:number level="multiple"`` now prints a number for every counted ancestor of a deeply nested element, where it
  used to drop the outermost ones (:pr:`2134`) by :user:`gaborbernat`. (:issue:`2120`)
- XSLT copies and created elements in no namespace now stay in no namespace when the output is parsed again under a
  default namespace, as in libxslt (:pr:`2136`) by :user:`gaborbernat`. (:issue:`2122`)
- :meth:`~turbohtml.Element.css_path` no longer hangs on a detached :func:`turbohtml.parse_fragment` root that has an id
  (:pr:`2140`) by :user:`gaborbernat`. (:issue:`2124`)
- ``XMLSchema`` validation now rejects attributes on elements with a simple type, except namespace declarations and the
  ``xsi:`` attributes the XSD spec allows (:pr:`2138`) by :user:`gaborbernat`. (:issue:`2128`)
- Building an ``Element`` from many attributes, and sanitizing with a policy that forces many attributes on one tag, no
  longer slows down quadratically (:pr:`2143`) by :user:`gaborbernat`. (:issue:`2142`)
- ``minify_css`` no longer starts its output with an ``@charset`` rule unless the input did, so browsers decode the
  output as they decode the input (:pr:`2160`) by :user:`gaborbernat`. (:issue:`2149`)
- XSLT ``xsl:copy`` and ``xsl:copy-of`` now keep the namespace declarations in scope at the copied element, so prefixed
  names stay bound in the output (:pr:`2170`) by :user:`gaborbernat`. (:issue:`2152`)
- ``minify_css()`` and ``minify_css_inline()`` keep every ``/*! ... */`` bang comment, including those inside rules or
  declarations they drop (:pr:`2163`) by :user:`gaborbernat`. (:issue:`2157`)
- Serializing after an allocation failure now raises ``MemoryError`` instead of returning wrong Markdown or corrupting
  memory during canonicalization (:pr:`2168`) by :user:`gaborbernat`. (:issue:`2158`)
- ``XMLSchema`` and ``RelaxNG`` validation now rejects text outside the lexical forms of the ``ID``, ``IDREF``,
  ``ENTITY``, ``NOTATION`` and ``g*`` date built-in types instead of accepting any value (:pr:`2185`) by
  :user:`gaborbernat`. (:issue:`2159`)
- ``minify_css`` treats a leading byte-order mark as the encoding signature, so the first rule after it is no longer
  dropped (:pr:`2172`) by :user:`gaborbernat`. (:issue:`2162`)
- Literal result elements keep the namespace declarations their own names and attributes need, even when
  ``exclude-result-prefixes`` lists those prefixes (:pr:`2188`) by :user:`gaborbernat`. (:issue:`2165`)
- XPath results that combine nodes from detached subtrees and the document now come back in the same order on every
  platform, with each tree's nodes kept together (:pr:`2176`) by :user:`gaborbernat`. (:issue:`2167`)
- ``xsl:element`` now creates its element in the namespace of its ``namespace`` attribute and declares that namespace in
  the output, so the result parses as XML (:pr:`2186`) by :user:`gaborbernat`. (:issue:`2169`)
- Running out of memory while compiling or validating an XML Schema or RELAX NG schema now always raises
  ``MemoryError``, not ``ValueError`` (:pr:`2177`) by :user:`gaborbernat`. (:issue:`2171`)
- Minifying a document again no longer changes the output: end tags and the body start tag stay where the reparse needs
  them (:pr:`2184`) by :user:`gaborbernat`. (:issue:`2182`)
- Schema validation and compilation on a worker thread with a small C stack now raise ``RecursionError`` for deeply
  nested schemas instead of crashing the interpreter (:pr:`2189`) by :user:`gaborbernat`. (:issue:`2187`)
- Selector queries with a long ``:has()`` argument on a very deep tree no longer use memory that grows with selector
  length times depth (:pr:`2203`) by :user:`gaborbernat`. (:issue:`2201`)
- ``minify_css_inline()`` no longer repeats a bang comment that sits inside an unclosed or invalid CSS function on each
  pass (:pr:`2207`) by :user:`gaborbernat`. (:issue:`2204`)
- XPath name tests over XML documents now follow XPath 1.0: an unprefixed name skips default-namespace elements, and a
  prefix bound in ``namespaces=`` matches them (:pr:`2215`) by :user:`gaborbernat`. (:issue:`2211`)
- XSLT ``select``, ``test`` and attribute value template expressions now resolve a prefix declared on the stylesheet
  root or on the instruction itself, instead of raising an undefined prefix error (:pr:`2217`) by :user:`gaborbernat`.
  (:issue:`2213`)
- ``computed_style()`` now returns the right color for an element when several rules in a stylesheet use
  ``:nth-child()`` or ``:nth-last-child()`` with an ``of`` selector list (:pr:`2221`) by :user:`gaborbernat`.
  (:issue:`2220`)
- :class:`~turbohtml.validate.XMLSchema` and :class:`~turbohtml.validate.RelaxNG` now resolve non-ASCII namespace
  prefixes and match non-ASCII attribute names to the declarations they name (:pr:`2088`) by :user:`gaborbernat`.
- :func:`~turbohtml.rewrite.rewrite` and :class:`~turbohtml.Minify` output no longer make a valueless attribute take the
  next attribute's name as its value when that name starts with ``=`` (:pr:`1965`) by :user:`gaborbernat`.
- :func:`~turbohtml.tokenize`, :class:`~turbohtml.Tokenizer` and :class:`~turbohtml.migration.stdlib.HTMLParser` now
  tokenize ``<title>``, ``<style>``, ``<script>`` and CDATA inside ``<svg>`` and ``<math>`` as browsers do (:pr:`1988`)
  by :user:`gaborbernat`.
- :meth:`~turbohtml.Element.form_data` now collects the controls inside SVG and MathML elements named ``datalist``,
  ``template`` or ``fieldset``, and such elements no longer disable them (:pr:`2083`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.find` and :meth:`~turbohtml.Node.find_all` no longer crash when a regex or callable filter
  edits the tree during the search; the search carries on from the element it reached (:pr:`2053`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_source` now escapes ``<`` and ``&`` in text it copies from the source, so that text can no
  longer come back as markup (:pr:`2123`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_source` now writes the end tag of an element the source left open, unless HTML makes that
  tag optional there (:pr:`2115`) by :user:`gaborbernat`.
- A link nested in another link's text is written as its text only, so the outer link keeps its destination and title in
  :meth:`~turbohtml.Node.to_markdown` (:pr:`2072`) by :user:`gaborbernat`.
- A recursive XSLT stylesheet on a small-stack thread now raises ``RecursionError`` instead of crashing, and a very deep
  one may fail where it used to finish (:pr:`1891`) by :user:`gaborbernat`.
- A stylesheet or RELAX NG schema that reads more than 1,024 referenced files or 8 MiB through them now raises
  ``ValueError`` (:pr:`2026`) by :user:`gaborbernat`.
- An XPath predicate that fails while a walk covers several nodes now raises its own error, not a ``SystemError``
  (:pr:`2199`) by :user:`gaborbernat`.
- An element with simple content is now checked against the facets of its base type and of its own restriction
  (:pr:`1996`) by :user:`gaborbernat`.
- Attributes with non-ASCII names are no longer read as ``charset``, ``http-equiv``, ``content`` or ``shadowroot*``, so
  they no longer set the encoding or attach a shadow root (:pr:`2011`) by :user:`gaborbernat`.
- Build XSLT ``generate-id()`` values from node creation order, so transform output no longer contains heap addresses
  (:pr:`1887`) by :user:`gaborbernat`.
- CSS ``url()`` and ``@import`` targets are now read and written back the way browsers read them, so rewritten links no
  longer change where a stylesheet ends (:pr:`1977`) by :user:`gaborbernat`.
- Converting each item of a long list with its own ``to_markdown()`` call now takes linear time instead of quadratic
  time (:pr:`2119`) by :user:`gaborbernat`.
- Deeply nested XPath expressions now raise ``ValueError`` instead of crashing the interpreter when run on a thread with
  a small stack (:pr:`1892`) by :user:`gaborbernat`.
- Edited start tags in :func:`~turbohtml.rewrite.rewrite` keep long attribute names whole, and by-name handler calls on
  tags with many attributes now run in linear time (:pr:`1993`) by :user:`gaborbernat`.
- Editing a deeply nested tree during :meth:`~turbohtml.Node.iter_elements` no longer takes quadratic time, and an
  element moved back under the iterated node is bounded by it again (:pr:`2099`) by :user:`gaborbernat`.
- Editing nodes watched by many separate :class:`~turbohtml.MutationObserver` objects no longer slows down with the
  number of watched nodes (:pr:`1966`) by :user:`gaborbernat`.
- Enforce ``minInclusive``, ``maxInclusive``, ``minExclusive`` and ``maxExclusive`` on ``xs:date``, ``xs:dateTime``,
  ``xs:time`` and ``xs:duration`` in :class:`~turbohtml.validate.XMLSchema` and :class:`~turbohtml.validate.RelaxNG`;
  values outside the bounds were accepted (:pr:`1888`) by :user:`gaborbernat`.
- Feed extraction reports out-of-memory failures while resolving RDF item references instead of continuing past them
  (:pr:`1970`) by :user:`gaborbernat`.
- Fix a crash when a callback moved the walked node into another tree; xpath now raises ValueError if its variables move
  the context node (:pr:`1927`) by :user:`gaborbernat`.
- Fix same-scheme base URLs and meta refresh targets ending in a colon resolving to the page URL instead of the URL they
  name (:pr:`2022`) by :user:`gaborbernat`.
- Hosts ending in a dot now group with their sibling hosts for ``external_only=True`` links, and no longer read past the
  end of such a host (:pr:`1985`) by :user:`gaborbernat`.
- Hosts ending in several dots now group with their sibling hosts for ``external_only=True`` links, and hosts with an
  empty label before their domain stay separate (:pr:`2000`) by :user:`gaborbernat`.
- Indented Markdown code blocks are fenced wherever a reader would read them as paragraph text, and a list's first item
  after text gets a blank line before it (:pr:`2023`) by :user:`gaborbernat`.
- Keep ``scale()`` and ``translate()`` arguments whole during CSS minification when a string, comment or block in them
  holds a comma, so the rest of the stylesheet keeps its meaning (:pr:`1874`) by :user:`gaborbernat`.
- Keep a CSS string whole when a newline follows a hex escape inside it, so :func:`~turbohtml.clean.minify_css` no
  longer drops the declaration (:pr:`1990`) by :user:`gaborbernat`.
- Keep an escaped whitespace that ends a CSS ``url()`` when minifying, so its backslash cannot escape the closing ``)``
  (:pr:`1958`) by :user:`gaborbernat`.
- Keep content after a raw-text element such as textarea or noframes in the right place when it is nested past the depth
  limit (:pr:`1902`) by :user:`gaborbernat`.
- Keep every ``<frame>`` after a ``<frameset>`` refused at the nesting limit, instead of dropping some of them
  (:pr:`1878`) by :user:`gaborbernat`.
- Keep paragraphs inside deeply nested list items when converting HTML to Markdown (:pr:`1677`) by :user:`gaborbernat`.
- Keep the sanitizer from trimming whitespace that ends an unterminated string or follows a backslash, which let
  unlisted CSS properties survive in ``<style>`` bodies (:pr:`1972`) by :user:`gaborbernat`.
- Linking a node that is an anchor, or sits inside one, no longer adds links within that anchor. Text under an anchor is
  left as written (:pr:`1909`) by :user:`gaborbernat`.
- Links with extra slashes before their host now resolve to that host instead of the page's own host, even when tabs or
  newlines hide the slashes (:pr:`1880`) by :user:`gaborbernat`.
- Looping over the children of a long ``turbohtml.etree`` element by position is no longer quadratic in their count
  (:pr:`1959`) by :user:`gaborbernat`.
- Markdown export writes a ``white-space: pre`` element that would start a line as a ``span``, not ``pre``, and escapes
  list and heading markers after ``<sub>`` and ``<sup>`` (:pr:`2121`) by :user:`gaborbernat`.
- Markdown output no longer puts ``<q>`` quote marks on code fence lines. A quote starting with a block now puts its
  marks on their own lines (:pr:`2081`) by :user:`gaborbernat`.
- Minifying CSS ends a `url()` where a browser does, so a comment or quote inside one can no longer keep or drop
  declarations it should not (:pr:`2098`) by :user:`gaborbernat`.
- Minifying CSS keeps a name that follows ``u+`` and hex digits whole, with its arguments in the same value (:pr:`2102`)
  by :user:`gaborbernat`.
- Minifying CSS keeps a sheet's meaning when an unquoted ``url()`` holds a quote, and keeps ``attr()`` and ``if()``
  values with a backslash before a newline (:pr:`1999`) by :user:`gaborbernat`.
- Minifying CSS now reads a backslash before a newline as browsers do, dropping declarations that hold one unless they
  are custom properties or use ``var()`` or ``env()`` (:pr:`1980`) by :user:`gaborbernat`.
- Minifying JavaScript, running an XSLT transform, or evaluating an XPath expression that nests deeper than a small
  thread stack holds now raises an error instead of crashing the process (:pr:`2125`) by :user:`gaborbernat`.
- Minifying keeps the end tags that a reparse needs in ruby, select, list and definition markup, so some output keeps a
  few more tags (:pr:`2030`) by :user:`gaborbernat`.
- Minifying the output of :func:`~turbohtml.clean.minify_css` or :func:`~turbohtml.clean.minify_css_inline` again no
  longer changes stylesheets whose identifiers or at-keywords end in a hex escape (:pr:`1836`) by :user:`gaborbernat`.
- Moving an element from a :func:`~turbohtml.parse_xml` tree into an HTML tree no longer takes time quadratic in the
  number of attributes on that element (:pr:`2112`) by :user:`gaborbernat`.
- Name the referenced path, not the target its symlinks resolve to, when an import or include escapes its root
  (:pr:`1992`) by :user:`gaborbernat`.
- Ordered lists in Markdown output now cap item numbers at 999,999,999, so a ``start`` or ``value`` above that no longer
  turns an item into a paragraph (:pr:`1871`) by :user:`gaborbernat`.
- Preserve CSS escape terminators, head content after repeated HTML tags, and spaces in Markdown table link destinations
  (:pr:`1665`) by :user:`gaborbernat`.
- RELAX NG and XSD validation now takes time linear in the document size, however its elements are arranged (:pr:`2041`)
  by :user:`gaborbernat`.
- Raise :class:`ValueError` from :func:`~turbohtml.rewrite.rewrite` when text written into an unclosed raw-text element
  would end it early, and escape text written past the nesting cap (:pr:`2097`) by :user:`gaborbernat`.
- Range comparison methods raise ValueError instead of crashing or returning a result when an edit leaves the boundaries
  in separate trees (:pr:`1932`) by :user:`gaborbernat`.
- Range edits that wrap, cut or insert inside one long text node no longer keep a copy of the remaining text for each
  edit (:pr:`2105`) by :user:`gaborbernat`.
- Reading tables with rows(), records() or tables() now raises MemoryError when memory runs out, instead of SystemError
  (:pr:`1963`) by :user:`gaborbernat`.
- Reject ``NaN`` in XSD validation when ``minInclusive``, ``maxInclusive``, ``minExclusive`` or ``maxExclusive`` bounds
  an ``xs:double`` or ``xs:float``, as RELAX NG validation already does (:pr:`1968`) by :user:`gaborbernat`.
- Removing nodes while a :class:`~turbohtml.NodeIterator` is live no longer slows with how deeply its root or reference
  sits in the document (:pr:`2100`) by :user:`gaborbernat`.
- Resolve ``itemref`` against the document ``microdata()`` is called on, so a copied document no longer crashes it
  (:pr:`1989`) by :user:`gaborbernat`.
- SVG element names containing non-ASCII characters keep the spelling they were written with, instead of being renamed
  to a standard SVG name (:pr:`1954`) by :user:`gaborbernat`.
- Selector queries with ``:has()`` on trees nested many levels deep no longer slow down depending on where the tree sits
  in memory (:pr:`2014`) by :user:`gaborbernat`.
- Sets and dicts of elements built from freshly created and appended nodes no longer take quadratic time, since their
  hashes no longer collide (:pr:`1956`) by :user:`gaborbernat`.
- Stop ``iter_elements`` from crashing when ``linkify_node`` unwraps or replaces a link the walk is about to visit
  (:pr:`1994`) by :user:`gaborbernat`.
- Stop indenting a list nested directly in a list before its first item, so Markdown code fences stay fences and plain
  text loses the stray indent (:pr:`1991`) by :user:`gaborbernat`.
- Stop the sanitizer keeping a ``<style>`` inside a ``<textarea>``, ``<svg>`` or ``<math>``, and drop comments inside a
  ``<textarea>``, where a reparse turns them into markup (:pr:`1875`) by :user:`gaborbernat`.
- Stylesheets that define one ``xsl:attribute-set`` name many times no longer use memory that grows quadratically; some
  circular-reference errors name another cycle (:pr:`1908`) by :user:`gaborbernat`.
- Taking ``css_path()`` or ``xpath_path()`` of every element now takes time linear in the document, and anchors added by
  ``linkify_node()`` appear in later ``find_all()`` and ``select()`` results (:pr:`2047`) by :user:`gaborbernat`.
- Text after a raw table, list, lone tag or pipe table in ``to_markdown`` output is no longer read as raw HTML or a
  table row (:pr:`2106`) by :user:`gaborbernat`.
- Unwrapping a raw-text element such as ``script``, ``textarea`` or ``noscript`` in a :func:`~turbohtml.rewrite.rewrite`
  handler now keeps its content as escaped text (:pr:`1883`) by :user:`gaborbernat`.
- Validating against a schema pattern no longer slows down with the number of members a character class lists
  (:pr:`2114`) by :user:`gaborbernat`.
- Validation of deeply nested XML documents against XML Schema and RELAX NG no longer crashes worker threads with small
  stacks (:pr:`2061`) by :user:`gaborbernat`.
- With ``Markdown.Images(mode="alt")``, markup in an image's ``alt`` text is now escaped like prose, so it no longer
  reaches a Markdown reader as HTML (:pr:`2103`) by :user:`gaborbernat`.
- XML Schema and RELAX NG validation reject dates whose day does not exist in their month, such as February 29 in common
  years (:pr:`1900`) by :user:`gaborbernat`.
- XSD validation now accepts an empty element where a complex type's optional ``xs:all`` content allows no children
  (:pr:`2056`) by :user:`gaborbernat`.
- XSLT ``generate-id()`` now gives attribute and namespace nodes ids that differ from their element's and from each
  other (:pr:`1904`) by :user:`gaborbernat`.
- XSLT expressions, keys and ``xsl:number`` now take attribute nodes as context, ``generate-id()`` gives each attribute
  its own id, and key patterns with alternatives match all of them (:pr:`2052`) by :user:`gaborbernat`.
- ``ElementView.drop_tree()`` no longer copies the tail onto the dropped element, so repeated drops within one parent
  take linear time (:pr:`1935`) by :user:`gaborbernat`.
- ``Minify`` output of a ``parse_xml`` doctype with ``>`` in its system identifier no longer reparses the rest of the
  identifier as markup, and drops the identifiers instead (:pr:`2096`) by :user:`gaborbernat`.
- ``Node.encode`` with ``Html(meta_charset=True)`` no longer declares a codec that no WHATWG encoding label names, such
  as ``iso2022_jp_2``, ``hz``, or UTF-16, which browsers could not read back; it raises ``ValueError`` instead by Bernát
  Gábor.
- ``Node.encode`` with ``Html(meta_charset=True)`` now declares the WHATWG name of the encoding it writes, so
  ``iso2022_jp`` declares ``ISO-2022-JP`` where it used to declare a codec name browsers ignore. UTF-8 is declared as
  ``utf-8``, the spelling ``serialize()`` uses (:pr:`1838`) by :user:`gaborbernat`.
- ``Node.find()`` and ``Node.find_all()`` with a regex or callable ``text`` no longer write out of bounds when a
  callable filter adds elements mid-search, and skip those elements (:pr:`1995`) by :user:`gaborbernat`.
- ``XMLSchema`` and ``RelaxNG`` validation raises ``TypeError`` for a node that is neither a document nor an element,
  instead of crashing the interpreter (:pr:`1973`) by :user:`gaborbernat`.
- ``clean_url`` and ``extract_links`` no longer cut a URL inside its authority when the cut would change the host, so
  links to other sites stay visible (:pr:`1974`) by :user:`gaborbernat`.
- ``clean_url`` and ``extract_links`` now keep links whose host is a web host only once canonicalized, and return the
  canonical form (:pr:`1982`) by :user:`gaborbernat`.
- ``linkify_node`` no longer crashes when a link callback removes the text or ``<a>`` it is linking; the removed node
  keeps what the callback left (:pr:`1957`) by :user:`gaborbernat`.
- ``minify_css`` keeps time and memory linear when a short rule repeats a much longer rule's selector; the short rule
  now stays separate (:pr:`1915`) by :user:`gaborbernat`.
- ``parse(bytes)`` and ``detect()`` no longer cut a ``<meta>`` name or value at a NUL byte, so a label containing one no
  longer selects an encoding (:pr:`1939`) by :user:`gaborbernat`.
- ``rewrite()`` now reads markup in and around ``<svg>``, ``<math>``, ``<template>`` and ``<frameset>`` as browsers do,
  so handlers see every element a browser builds there (:pr:`2002`) by :user:`gaborbernat`.
- ``xs:duration`` values with a fraction of a second, such as ``PT1.5S``, now validate, and range facets order them by
  their full value (:pr:`1905`) by :user:`gaborbernat`.
- ``xsl:import`` and RELAX NG hrefs that percent-decode to a UNC path are now rejected, as undecoded UNC hrefs already
  were (:pr:`1962`) by :user:`gaborbernat`.
- article() now raises MemoryError when memory runs out while reading page metadata, instead of silently dropping fields
  (:pr:`1978`) by :user:`gaborbernat`.

.. _release-1-15-11-security:

Security
========

- :class:`RELAX NG <turbohtml.validate.RelaxNG>` validation no longer re-derives a shared definition on every path that
  reaches it, removing an exponential slowdown (:pr:`1811`) by :user:`gaborbernat`.
- :class:`RELAX NG <turbohtml.validate.RelaxNG>` validation no longer slows down with the square of the child count when
  many children each match one branch of a wide ``interleave``, ``group`` or ``choice`` (:pr:`2048`) by
  :user:`gaborbernat`.
- :class:`RELAX NG <turbohtml.validate.RelaxNG>` validation now bounds the work each tag, attribute and text run costs
  by the schema's size, raising ``ValueError`` for content models too ambiguous to fit (:pr:`2027`) by
  :user:`gaborbernat`.
- :class:`RELAX NG <turbohtml.validate.RelaxNG>` validation now raises ``ValueError`` when a content model needs more
  alternatives than the schema's size allows, instead of using time and memory that grow exponentially (:pr:`1889`) by
  :user:`gaborbernat`.
- :class:`~turbohtml.validate.RelaxNG` compiles very wide patterns, and raises :class:`RecursionError` when references
  nest 400 levels deep without an ``element`` (:pr:`1901`) by :user:`gaborbernat`.
- :class:`~turbohtml.validate.XMLSchema` now raises :class:`ValueError` for an XSD schema whose ``xs:group`` references
  nest 400 levels or deeper, instead of crashing the interpreter during validation (:pr:`2086`) by :user:`gaborbernat`.
- :class:`~turbohtml.validate.XMLSchema` now raises :class:`ValueError` for an XSD schema whose references expand to
  more than 20,000 particles and attributes, instead of exponential validation time and memory (:pr:`1949`) by
  :user:`gaborbernat`.
- :class:`~turbohtml.validate.XMLSchema` validation and compilation no longer slow down as a schema declaration carries
  more attributes or namespace declarations (:pr:`2109`) by :user:`gaborbernat`.
- :func:`turbohtml.parse_xml` no longer takes time quadratic in the input size when a namespace URI is long (:pr:`1928`)
  by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` no longer slows down with the depth of parentheses or immediately invoked function
  wrappers around a script (:pr:`2005`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` no longer slows with the depth of nested redundant blocks and constant branches,
  and drops statements after a jump only up to the next declaration (:pr:`1952`) by :user:`gaborbernat`.
- :meth:`turbohtml.Node.canonicalize` now raises ``ValueError`` when repeated namespace declarations outgrow the rest of
  the output, so a small document can no longer expand into gigabytes (:pr:`2214`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Element.form_data` and :attr:`~turbohtml.Element.field_value` no longer rescan an ``optgroup``'s or
  ``fieldset``'s attributes for every ``option`` or ``legend``, which made large pages quadratic (:pr:`1924`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.find` and :meth:`~turbohtml.Node.find_all` with a regex, callable or list ``text`` filter now
  use memory linear in the document on deeply nested elements (:pr:`2068`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` no longer crashes the interpreter on an XML document, a fragment, a shadow root or
  a detached inline element whose content ends in a line break, a no-break space or emphasized punctuation with no block
  element around it (:pr:`1784`) by :user:`gaborbernat`.
- A ``select`` mirrors its shown option into at most 16 ``selectedcontent`` elements. The rest keep the content the
  source gave them, so a page with many of them no longer builds a quadratic number of DOM nodes (:pr:`1816`) by
  :user:`gaborbernat`.
- A same-scheme reference with an encoded dot segment now resolves as a path under the base URL when its remainder has a
  colon in the first path segment, as the WHATWG URL standard specifies. Such references no longer use memory that grows
  quadratically with their length in ``Document.base_url()``, ``meta_refresh()`` and link and structured-data extraction
  (:pr:`1826`) by :user:`gaborbernat`.
- A schema with many pattern facets now shares one size limit across all of them, so compiling it can no longer exhaust
  memory (:pr:`2092`) by :user:`gaborbernat`.
- A single ``matches()`` or ``closest()`` call with ``:disabled``, ``:enabled``, ``:read-write`` or ``:read-only`` now
  takes linear time inside disabled ``fieldset`` elements, including deeply nested ones (:pr:`2007`) by
  :user:`gaborbernat`.
- A stylesheet with many statement at-rules, such as ``@import``, no longer takes quadratic time to parse in
  :class:`~turbohtml.cssom.StyleSheet` or :func:`~turbohtml.cssom.computed_style` (:pr:`1819`) by :user:`gaborbernat`.
- Absolute XPath paths in predicates no longer take quadratic time on deeply nested XML when the expression also reads a
  node-set variable or calls an extension function (:pr:`2021`) by :user:`gaborbernat`.
- Absolute XPath paths in predicates, and in XSLT select and test expressions, no longer take quadratic time on deeply
  nested XML (:pr:`1936`) by :user:`gaborbernat`.
- Adding nodes to a document one call at a time no longer stores a separate copy of each attribute value they share,
  keeping memory linear (:pr:`2008`) by :user:`gaborbernat`.
- An XPath expression that names many large regular expressions no longer keeps gigabytes of their compiled patterns
  allocated until it returns (:pr:`2038`) by :user:`gaborbernat`.
- An XPath location path that is only tested for emptiness, as a predicate, an operand of ``and`` or ``or``, an argument
  of ``not()`` or ``boolean()``, or the ``test`` of ``xsl:if`` or ``xsl:when``, now stops at the first node it selects.
  Before, each candidate collected the whole axis, so evaluation time grew quadratically with the length of a sibling
  list (:pr:`1820`) by :user:`gaborbernat`.
- An ``<html>`` start tag in fragment input no longer sets attributes on the element returned as the fragment's context
  (:pr:`1910`) by :user:`gaborbernat`.
- Back-reference matching in XPath regular expressions now counts every compared character against the step budget, so
  patterns with long captured groups raise :class:`ValueError` promptly (:pr:`1981`) by :user:`gaborbernat`.
- Bound the emphasis ``to_markdown`` reopens under deeply nested ``<b>``, ``<i>`` or ``<s>`` elements, dropping inner
  runs of the same kind past the limit, so output stays proportional to the input (:pr:`1975`) by :user:`gaborbernat`.
- Bound the time ``sanitize``, ``sanitize_node`` and ``migration.bleach.clean`` spend on deeply nested disallowed
  elements when the output must also be parse-stable, and escape a link nested in a link that follows an element that
  escapes to nothing. Past 32 levels, the output of ``sanitize_node``, of ``sanitize`` on input that must be
  parse-stable, and of ``migration.bleach.clean`` can differ from before, and ``sanitize_node`` agrees with ``sanitize``
  on such input (:pr:`1830`) by :user:`gaborbernat`.
- Bound the time and memory :func:`~turbohtml.clean.minify_css` spends on nested ``@media`` blocks that repeat a prelude
  at every level. Blocks fuse only when at most seven blocks enclose them, so deeper same-query blocks stay separate
  (:pr:`1798`) by :user:`gaborbernat`.
- Building a tree with parse_into or walking SAX events no longer costs time and memory quadratic in the input when
  attributes are copied many times (:pr:`1885`) by :user:`gaborbernat`.
- CSS minification returns a stylesheet unchanged whenever its minified form would contain ``</style``, so a minified
  ``<style>`` body can no longer end its element early (:pr:`1812`) by :user:`gaborbernat`.
- CSS selector queries, ``computed_style`` and ``rewrite`` no longer slow down quadratically with nesting depth when a
  selector uses a descendant combinator, ``:lang()``, ``:dir()`` or ``:has()`` (:pr:`2193`) by :user:`gaborbernat`.
- Calling :meth:`~turbohtml.Node.canonicalize` on an element below the root no longer takes time quadratic in the number
  of inherited ``xml:`` attributes (:pr:`1976`) by :user:`gaborbernat`.
- Canonicalizing parsed XML with many namespace declarations no longer stalls :meth:`turbohtml.Node.canonicalize`
  (:pr:`1884`) by :user:`gaborbernat`.
- Combining the ``xml:base`` attributes above a subtree in Canonical XML 1.1 took time that grew with the square of
  their nesting depth; it now grows with their total length (:pr:`1844`) by :user:`gaborbernat`.
- Compile a regular expression with many named groups in linear time: ``matches``, ``replace``, ``re:test`` and
  ``re:replace`` no longer compare each ``(?P<name>...)`` with every earlier name, which made a pattern with many named
  groups take quadratic time to compile (:pr:`1839`) by :user:`gaborbernat`.
- Compiling a ``RelaxNG`` or ``XMLSchema`` schema whose elements carry many attributes, and validating documents against
  it, no longer takes time quadratic in its size (:pr:`2130`) by :user:`gaborbernat`.
- Compiling a deeply nested XML Schema or RELAX NG schema no longer crashes worker threads with small stacks, including
  schemas that chain group references (:pr:`2095`) by :user:`gaborbernat`.
- Compiling an XML Schema where many simple types derive from one base with many facets now takes time and memory linear
  in the schema's size (:pr:`2043`) by :user:`gaborbernat`.
- Compiling and applying an XSLT stylesheet now takes time linear in its size instead of quadratic, so a large nested or
  attribute-heavy stylesheet no longer holds the process for seconds (:pr:`2111`) by :user:`gaborbernat`.
- Converting a list item nested inside another list item to Markdown no longer crashes the Python process (:pr:`2066`)
  by :user:`gaborbernat`.
- Converting a long internationalized host to punycode now takes time close to linear in its length, and a host that
  mapping lengthens past 16384 code points stays Unicode (:pr:`2016`) by :user:`gaborbernat`.
- Converting a long run of ``<br>`` elements in :meth:`~turbohtml.Node.to_markdown` now takes linear time; a block
  inside a link dropped by ``strip`` or ``convert`` ends the run (:pr:`2101`) by :user:`gaborbernat`.
- Copying a document or moving nodes between documents no longer uses memory that grows with the square of the input
  size (:pr:`1969`) by :user:`gaborbernat`.
- Copying or sanitizing a ``ShadowRoot`` now returns a ``DocumentFragment`` holding its children, not a shadow root
  (:pr:`1987`) by :user:`gaborbernat`.
- Deeply nested XSLT key lookups now raise ``RecursionError`` instead of crashing the interpreter (:pr:`1964`) by
  :user:`gaborbernat`.
- Deeply nested documents no longer expand into millions of nodes; formatting elements the depth limit cannot reopen are
  now dropped (:pr:`1951`) by :user:`gaborbernat`.
- Descendant ``:has()`` queries no longer take time quadratic in the nesting depth of a document, however it was built
  or edited (:pr:`1821`) by :user:`gaborbernat`.
- Escape the text of a raw-text node such as ``xmp`` or ``style`` when ``sanitize`` returns a parsed node as a string
  (:pr:`1914`) by :user:`gaborbernat`.
- Extract Atom ``type="xhtml"`` text in linear time when one element carries many namespace-prefixed attributes
  (:pr:`1804`) by :user:`gaborbernat`.
- Feeding :class:`turbohtml.IncrementalParser`, :class:`turbohtml.Tokenizer` or
  :class:`turbohtml.migration.stdlib.HTMLParser` a character reference whose digits, or whose name characters past the
  longest entity name, never end no longer takes time quadratic in its length: the suspended reference resumes its scan
  where the last chunk ran out instead of starting over at its ``&`` (:pr:`1828`) by :user:`gaborbernat`.
- Find an attribute's source text in time linear in the attribute count while cleaning with
  :func:`turbohtml.migration.bleach.clean`; a start tag with many attributes no longer stalls it (:pr:`1795`) by
  :user:`gaborbernat`.
- Fix an out-of-bounds read in ``to_markdown`` for an emphasis element wrapping an image without alt text in
  ``Markdown.Images(mode="alt")``; such an image now adds nothing to the output (:pr:`2107`) by :user:`gaborbernat`.
- Fix an out-of-bounds write through ``ElementView.getroottree().getroot()`` for elements in shadow trees and document
  fragments; the root is now the outermost element (:pr:`1912`) by :user:`gaborbernat`.
- Follow only the references the XSD cycle check covers when validating: ``XMLSchema.validate`` also walked a
  ``complexContent`` or ``simpleContent`` nested in an attribute group or a derivation, a type's second content child,
  and a group reference inside an ``xs:annotation``, so a circular schema compiled and then overflowed the C stack. An
  annotation in an ``xs:choice`` no longer counts as an empty branch (:pr:`1786`) by :user:`gaborbernat`.
- Foreign ``<script>`` and ``<style>`` elements inside ``<svg>`` or ``<math>``, and HTML ``<script>`` and ``<style>``
  elements that were given element children through the DOM API, now supply only their own text children to
  :meth:`~turbohtml.Document.json_ld`, :meth:`~turbohtml.Document.structured_data`, :func:`~turbohtml.extract.dates` and
  ``computed_style``. Text inside an element child, or inside a nested one, no longer joins the outer block or sheet
  (:pr:`1832`) by :user:`gaborbernat`.
- HTML, sanitized HTML, minified HTML and canonical XML no longer repeat an unclosed formatting element's attributes
  without limit, so output stays linear in input size (:pr:`2035`) by :user:`gaborbernat`.
- Ignore a ``<base href>`` or feed ``xml:base`` that resolves to more than 2,048 characters, so extractors no longer
  slow down on long bases (:pr:`1933`) by :user:`gaborbernat`.
- Indentation in ``Html(layout=Indent())`` stops at 64 nesting levels, so deeply nested documents no longer serialize to
  output quadratic in their size (:pr:`1919`) by :user:`gaborbernat`.
- Items that share one large ``itemref`` subtree no longer cost time quadratic in its size when ``microdata()`` or
  ``structured_data()`` reads them (:pr:`1989`) by :user:`gaborbernat`.
- Keep :func:`~turbohtml.clean.minify_css` linear in the number of rules when a merged rule merges again into an earlier
  rule (:pr:`1934`) by :user:`gaborbernat`.
- Keep a ``calc()`` whose folded coefficient reaches the most negative 64-bit integer unfolded in ``minify_css`` instead
  of crashing with a division error or writing a wrong value (:pr:`1785`) by :user:`gaborbernat`.
- Keep the text of a RELAX NG ``include`` or ``externalRef`` target alive while its tree is copied into the schema, so
  compiling a multi-file schema no longer reads freed memory (:pr:`1792`) by :user:`gaborbernat`.
- Leave out Microdata and RDFa text properties nested more than 32 deep, instead of repeating their text at every level
  (:pr:`1938`) by :user:`gaborbernat`.
- Limit the bracket nesting :func:`~turbohtml.clean.linkify` and :class:`~turbohtml.clean.LinkDetector` follow in a URL
  to 32 levels so a run of links that each precede an unclosed bracket no longer takes quadratic time to scan
  (:pr:`1805`) by :user:`gaborbernat`.
- Limit the nested ``<time>`` and date-marked elements whose text :func:`~turbohtml.extract.dates` scans to eight
  levels, which keeps the scanning time proportional to the page size on deeply nested markup. Deeper elements are dated
  from their ``datetime`` or ``title`` attribute only; their ``signal`` can change from ``time`` to ``text``, or the
  date can be ``None`` with ``extensive_search=False`` (:pr:`1797`) by :user:`gaborbernat`.
- Linkify reads a written ``tel:`` URI's payload only up to the phone number length limit when phone detection is on
  (:pr:`1833`) by :user:`gaborbernat`.
- Links and rewrites no longer repeat work and memory for each copy of a reopened formatting element; rewrite_links
  calls its function once for those copies (:pr:`2059`) by :user:`gaborbernat`.
- List an ``option`` only for its nearest ``select`` in :meth:`~turbohtml.Element.form_data` and
  :attr:`~turbohtml.Element.field_value`, so nested selects and options cannot multiply the returned values (:pr:`1929`)
  by :user:`gaborbernat`.
- Loading a pickled document with deeply nested elements no longer takes time that grows with its node count times its
  depth (:pr:`1923`) by :user:`gaborbernat`.
- Long link targets, titles, languages and HTML attributes repeated in copies of an unclosed link or code element no
  longer multiply Markdown or text output; copies over the limit drop them (:pr:`1945`) by :user:`gaborbernat`.
- Make :meth:`~turbohtml.query.Query.closest` take linear time on deep XML trees, instead of quadratic time (:pr:`1984`)
  by :user:`gaborbernat`.
- Markdown export of emphasis around many empty quotes or preserved-white-space elements no longer takes quadratic time,
  and emphasis after punctuation followed by a long run of empty elements is written as an HTML tag (:pr:`2079`) by
  :user:`gaborbernat`.
- Markdown output escapes ``<`` in link and image titles and in bare link destinations, so a reader that rejects the
  link shows the text, not raw HTML (:pr:`2065`) by :user:`gaborbernat`.
- Matching CSS selectors or a ``class_`` filter no longer takes quadratic time when a page has one long ``class`` or
  attribute value above, or repeated across, many elements (:pr:`2087`) by :user:`gaborbernat`.
- Matching a CSS selector with a very long chain of combinators raises RecursionError when the thread's stack cannot
  hold it, instead of crashing (:pr:`2205`) by :user:`gaborbernat`.
- Merge the attributes of repeated ``<html>`` and ``<body>`` start tags in time and memory linear in the attribute
  count, so a page with many such tags can no longer make :func:`turbohtml.parse` take quadratic time or allocate
  quadratic memory (:pr:`1808`) by :user:`gaborbernat`.
- Microdata extraction no longer slows down sharply on an ``itemprop`` attribute that lists thousands of names
  (:pr:`2049`) by :user:`gaborbernat`.
- Microdata extraction now raises :exc:`RecursionError` past fixed limits on items and properties shared through
  ``itemref``, instead of spending exponential or quadratic time (:pr:`2020`) by :user:`gaborbernat`.
- Minify JavaScript in linear time when parenthesized groups hold regex or template literals with parentheses, and
  reject await or yield in arrow parameters (:pr:`2085`) by :user:`gaborbernat`.
- Minify serialization of deeply nested XML-derived trees no longer takes quadratic time; ``rt``, ``rp`` and
  ``optgroup`` end tags deeper than the parser's limit are kept (:pr:`2058`) by :user:`gaborbernat`.
- Minifying JavaScript no longer slows down on scripts with many nested unary operators (:pr:`1983`) by
  :user:`gaborbernat`.
- Minifying JavaScript that redeclares a catch parameter with ``var`` or reads ``arguments`` many times now takes time
  linear in the script length (:pr:`2067`) by :user:`gaborbernat`.
- Minifying JavaScript with deeply nested constant-false branches or unreachable statements that keep a declaration no
  longer takes time quadratic in the nesting depth (:pr:`2051`) by :user:`gaborbernat`.
- Minifying deeply stacked JavaScript chains no longer crashes the process; they raise ``nested too deeply``, and some
  long scripts that minified before now fail the same way (:pr:`2069`) by :user:`gaborbernat`.
- Nested ``:nth-child(... of S)`` selectors no longer translate ``S`` once per use, and a selector whose XPath would
  pass 16,777,216 characters raises :class:`~turbohtml.convert.ExpressionError` from
  :func:`~turbohtml.convert.css_to_xpath` instead of building an unbounded expression (:pr:`1817`) by
  :user:`gaborbernat`.
- Parsing a ``select`` whose ``optgroup`` has many attributes and many ``option`` elements no longer takes time
  quadratic in the input size (:pr:`1818`) by :user:`gaborbernat`.
- Parsing a ``select`` with misnested formatting elements and ``option`` elements between them no longer takes time
  quadratic in the number of nodes under that ``select``. When a ``select`` holds more than sixteen enabled
  ``selectedcontent`` elements, the clones go to the first sixteen targets in the order the select lists them, which can
  differ from the order used before (:pr:`1822`) by :user:`gaborbernat`.
- Parsing a formatting element with many attributes that the parser reopens many times now uses memory linear in the
  input; past a bound, reopened copies carry no attributes (:pr:`2070`) by :user:`gaborbernat`.
- Parsing an XPath function call now stops at the first malformed argument, so a rejected expression no longer corrupts
  heap memory before raising :class:`ValueError` (:pr:`1870`) by :user:`gaborbernat`.
- Parsing and sanitizing HTML with many formatting elements now takes time linear in the size of the document
  (:pr:`1886`) by :user:`gaborbernat`.
- Parsing and sanitizing a MathML ``annotation-xml`` element with many attributes and many children no longer takes time
  quadratic in the input size. The parser reads the element's ``encoding`` attribute once, when the start tag is parsed,
  and the sanitizer reads it once per element rather than once per child (:pr:`1807`) by :user:`gaborbernat`.
- Parsing and sanitizing markup with many active formatting elements no longer takes time that grows with the square of
  the input size (:pr:`1941`) by :user:`gaborbernat`.
- Parsing reopens only the 16 innermost unclosed formatting elements per block and drops the outer ones, which bounds
  memory use on hostile markup (:pr:`2057`) by :user:`gaborbernat`.
- Parsing tables with text that alternates between two runs no longer slows down or uses excessive memory (:pr:`2033`)
  by :user:`gaborbernat`.
- Parsing, tokenizing, and xsl:key lookups stay fast when a document uses many attribute or key names that happen to
  collide; output is unchanged (:pr:`1843`) by :user:`gaborbernat`.
- Phone-number linking now runs in linear time on long text; the links found are unchanged (:pr:`2082`) by
  :user:`gaborbernat`.
- Positional selectors such as ``:first-of-type`` and ``:nth-child()`` no longer take time quadratic in the length of a
  long sibling list (:pr:`1947`) by :user:`gaborbernat`.
- Preceding-axis searches from deeply nested elements, including ``find``, ``find_all``, ``preceding`` and XPath
  ``preceding::``, now take linear time instead of quadratic time (:pr:`1943`) by :user:`gaborbernat`.
- Prevent a double free when ``MutationObserver.take_records()`` or ``deliver()`` fails part-way through a batch, as it
  does on an attribute whose name is a lone surrogate. The failed drain now drops its batch, and a drain no longer reads
  observer state that ``take_records()``, ``deliver()`` or ``disconnect()`` changes while a record is being built
  (:pr:`1790`) by :user:`gaborbernat`.
- Prevent an out-of-bounds read in the parser when malformed markup, nesting past the depth cap, or a foreign fragment
  context emptied its open-element stack (:pr:`1840`) by :user:`gaborbernat`.
- Prevent an out-of-bounds write in :class:`~turbohtml.IncrementalParser` when an ISO-2022-JP chunk ends on the escape
  byte that cuts a two-byte character short (:pr:`1791`) by :user:`gaborbernat`.
- Prevent an out-of-bounds write in ``minify_css`` when a ``background`` layer consists of a lone ``/`` (:pr:`1787`) by
  :user:`gaborbernat`.
- Prevent an out-of-bounds write when Markdown export closes emphasis after a stale hard line break, and keep converter
  text that was dropped (:pr:`1911`) by :user:`gaborbernat`.
- Prevent an out-of-bounds write when Markdown export wraps a short bold or italic run in a non-ASCII wrapper
  (:pr:`1788`) by :user:`gaborbernat`.
- RDFa ``vocab`` and ``prefix`` IRIs longer than 256 code points are now ignored, which keeps ``rdfa()`` memory bounded
  on untrusted pages (:pr:`1913`) by :user:`gaborbernat`.
- RELAX NG and XSD validation no longer keep a copy of each whitespace-normalized value until the call returns
  (:pr:`1918`) by :user:`gaborbernat`.
- RELAX NG schemas whose ``interleave`` branches overlap through a wildcard name, a ``<ref>``, a ``mixed`` or a later
  ``combine="interleave"`` part now raise ``ValueError`` at compile time instead of compiling. Interleave checks on very
  large grammars raise ``ValueError`` once they exceed a fixed amount of work (:pr:`1799`) by :user:`gaborbernat`.
- RELAX NG schemas with a long ``xml:base`` over many references compile in linear time; a base URI over 8,192
  characters now raises :class:`ValueError` (:pr:`2054`) by :user:`gaborbernat`.
- RELAX NG schemas with overlapping attribute names in one group or interleave, or an ``anyName`` or ``nsName``
  attribute outside ``oneOrMore`` or ``zeroOrMore``, now raise ``ValueError`` when compiled (:pr:`2037`) by
  :user:`gaborbernat`.
- Raise ``UnicodeEncodeError`` when ``Node.encode`` would write U+000E, U+000F or U+001B under an ISO-2022 codec such as
  ``iso-2022-jp``. Those characters switch the state of a reader's decoder, so markup holding one could be read
  differently from the markup that was serialized; ``etree.tostring`` writes the three as character references
  (:pr:`1813`) by :user:`gaborbernat`.
- Raise ``ValueError`` instead of crashing the interpreter when a stylesheet calls ``system-property()``,
  ``function-available()`` or ``element-available()`` without an argument; a call with more than one is rejected too
  (:pr:`1782`) by :user:`gaborbernat`.
- Read a ``<tr>`` inside a table cell as that cell's content, and limit the cell text ``Node.tables()`` repeats for
  tables nested inside two or more other tables to 16,000,000 characters per call, so a page of deeply nested tables
  cannot expand into gigabytes of text (:pr:`1810`) by :user:`gaborbernat`.
- Read the feed-level Atom ``<author>`` once per feed instead of once per entry that inherits it, so
  :func:`~turbohtml.extract.feed` no longer takes time and memory that grow with the product of the entry count and the
  size of that ``<author>`` (:pr:`1814`) by :user:`gaborbernat`.
- Reading :attr:`~turbohtml.Node.assigned_slot`, ``assigned_nodes()`` or :attr:`~turbohtml.Node.flattened_children` for
  every child or slot of a shadow tree no longer takes time quadratic in the size of the tree (:pr:`2004`) by
  :user:`gaborbernat`.
- Refuse an ``xsl:import`` or RELAX NG ``externalRef``/``include`` path longer than the platform path limit, even when
  it would normalize shorter, so a long ``href`` is rejected quickly (:pr:`1916`) by :user:`gaborbernat`.
- Reject JavaScript whose class ``extends`` clauses nest past the minifier's depth limit with ``ValueError`` instead of
  overflowing the C stack (:pr:`1867`) by :user:`gaborbernat`.
- Reject a script whose identifier holds a malformed ``\u`` escape or one for a code point a name cannot spell, and stop
  joining string literals whose ``\x`` or ``\u`` escape has no value, so ``minify_js`` never returns a ``str`` holding a
  code point past U+10FFFF (:pr:`1783`) by :user:`gaborbernat`.
- Removing elements with ``turbohtml.etree.strip_elements`` now takes time linear in the tree size, even when the tree
  is deeply nested (:pr:`1986`) by :user:`gaborbernat`.
- Resolve RDFa ``prefix`` declarations in time linear in the page: an element that declares a prefix no longer copies
  every mapping in scope, so many declaring elements under an ancestor with a large ``prefix`` no longer stall
  :meth:`~turbohtml.Document.rdfa` and :meth:`~turbohtml.Document.structured_data` (:pr:`1794`) by :user:`gaborbernat`.
- Resolve namespace prefixes and xml:base values in RSS, RDF and Atom feeds in linear time, so
  :func:`turbohtml.extract.feed` no longer slows down on feeds with many declarations (:pr:`2009`) by
  :user:`gaborbernat`.
- Resolve namespace prefixes in Atom XHTML content in one pass, so :func:`turbohtml.extract.feed` no longer slows down
  on large XHTML titles and content (:pr:`1953`) by :user:`gaborbernat`.
- SVG and MathML elements named like form controls or options no longer count as controls, so form submission and field
  values ignore them (:pr:`2077`) by :user:`gaborbernat`.
- Sanitizing a start tag with many attributes no longer takes quadratic time when removals are reported or callbacks are
  set; name checks now run before the attribute filter (:pr:`1930`) by :user:`gaborbernat`.
- Schema pattern checks in one :meth:`~turbohtml.validate.XMLSchema.validate` call now share a step budget, so a pattern
  that runs for minutes raises :class:`ValueError` instead (:pr:`2074`) by :user:`gaborbernat`.
- Schema patterns with nested repeats of an empty group now compile in bounded time, and some patterns the state limit
  refused now compile (:pr:`1944`) by :user:`gaborbernat`.
- Schemas with many ``pattern`` facets no longer take quadratic time to compile or validate, for
  :class:`~turbohtml.validate.XMLSchema` and :class:`~turbohtml.validate.RelaxNG` alike (:pr:`1926`) by
  :user:`gaborbernat`.
- Searching with a ``str`` or literal-regex ``text`` filter in :meth:`~turbohtml.Node.find` and
  :meth:`~turbohtml.Node.find_all` no longer takes quadratic time on deeply nested XML documents (:pr:`1841`) by
  :user:`gaborbernat`.
- Selector lists and stylesheets with many ``:has()`` arguments no longer take quadratic time on deeply nested trees
  (:pr:`1803`) by :user:`gaborbernat`.
- Selectors ``:disabled``, ``:enabled``, ``:read-write`` and ``:read-only`` now take linear time for controls inside a
  disabled ``fieldset``, instead of growing quadratically with its size (:pr:`1917`) by :user:`gaborbernat`.
- Selectors with many ``:*-of-type`` pseudo-classes on a missing or unusual type name no longer rescan the compound for
  each one, and stop at the output limit promptly (:pr:`2117`) by :user:`gaborbernat`.
- Serialize XML trees in linear time when ``xlink:`` attributes inherit their namespace declaration from an ancestor
  (:pr:`1925`) by :user:`gaborbernat`.
- Serializing part of an XML tree no longer takes cubic time in the namespace declarations above it, and skips
  declarations whose prefix holds a colon (:pr:`2110`) by :user:`gaborbernat`.
- Stop ``:nth-child()`` and other ``An+B`` selectors crashing the interpreter near the ``int`` limits, and clamp
  ``An+B`` integers beyond that range instead of wrapping them (:pr:`1876`) by :user:`gaborbernat`.
- Stop ``minify_css`` from taking time quadratic in the length of a ``border``, ``outline`` or ``column-rule`` value
  (:pr:`1921`) by :user:`gaborbernat`.
- Stop ``minify_css`` from taking time quadratic in the nesting depth of a CSS ``filter`` value's ``drop-shadow()`` and
  math functions (:pr:`1806`) by :user:`gaborbernat`.
- Stop ``select()``, ``matches()``, ``closest()`` and ``computed_style()`` crashing on a detached element when a
  selector looks at its parent through ``>``, ``:root``, ``:scope`` or an ``option``'s ``:disabled``/``:enabled``
  (:pr:`1793`) by :user:`gaborbernat`.
- Stop ``structured_data()`` and schema validation from crashing the interpreter on a ``Document`` made by
  ``copy.copy``, ``copy.deepcopy`` or ``sanitize_node`` (:pr:`2046`) by :user:`gaborbernat`.
- Stop chained sibling combinators inside ``:has()``, such as ``:has(~ a ~ b)``, from multiplying query time with each
  link (:pr:`2202`) by :user:`gaborbernat`.
- Stop keeping an allowlisted ``<style>`` inside a kept ``<select>``, which some parsers read as markup; drop comments
  in SVG or MathML ``<textarea>`` elements (:pr:`2036`) by :user:`gaborbernat`.
- Stop nested selector lists, ``:has()`` and ``:nth-child(of S)`` from multiplying match time with each nesting level,
  so matching stays linear in the stylesheet and the document depth (:pr:`2216`) by :user:`gaborbernat`.
- Table extraction now raises ``ValueError`` once spans and row padding add more than 4,000,000 cells to a call's grid,
  instead of allocating gigabytes (:pr:`1948`) by :user:`gaborbernat`.
- The XPath ``lang()`` function, also inside XSLT transforms, now runs in linear time on deeply nested documents and
  below elements with many attributes (:pr:`2094`) by :user:`gaborbernat`.
- The sanitize functions now raise :exc:`RecursionError` for a tree with more than 1,536 disallowed elements nested in
  one another, instead of taking quadratic time (:pr:`1960`) by :user:`gaborbernat`.
- Treat an ``xs:group`` particle that has no ``ref`` as matching no content in :class:`~turbohtml.validate.XMLSchema`,
  instead of crashing the interpreter when a document reaches it (:pr:`1801`) by :user:`gaborbernat`.
- Treat the attribute as absent when ``Node.re()`` or ``Node.re_first()`` is called with ``attr=`` on a text node,
  processing instruction, doctype or other non-element node, instead of reading attribute storage that the node does not
  have, which could crash the interpreter (:pr:`1789`) by :user:`gaborbernat`.
- URL cleaning no longer crashes on a query or fragment key that holds an encoded NUL; such a key is kept unless another
  rule drops it (:pr:`1872`) by :user:`gaborbernat`.
- Validating an ``xs:all`` element that lacks a required member now reports that element's line, instead of a value read
  from unrelated memory (:pr:`2091`) by :user:`gaborbernat`.
- Validating an ``xs:all`` group no longer slows down with the square of its member and child counts. A name declared
  twice in one ``xs:all`` is now reported missing once (:pr:`1920`) by :user:`gaborbernat`.
- Validating an ``xs:all`` group now rejects a child element that appears more often than its declaration allows,
  including inside named groups and complex type extensions (:pr:`2012`) by :user:`gaborbernat`.
- Validating children against an ambiguous repeating XSD particle now takes linear time, and some valid children that
  such a particle rejected are now accepted (:pr:`2013`) by :user:`gaborbernat`.
- Validating many children against a repeating particle of an XSD :class:`~turbohtml.validate.XMLSchema` now takes
  linear time and memory in the child count (:pr:`1979`) by :user:`gaborbernat`.
- Writing many attributes onto one element, through XSLT, ``Element.attrs`` or ``linkify(process_existing=True)``, now
  takes time linear in their number (:pr:`1879`) by :user:`gaborbernat`.
- XML Schema validation no longer allocates memory per element in proportion to its complex type's declarations, so
  large documents need far less memory (:pr:`2089`) by :user:`gaborbernat`.
- XML output keeps a processing instruction from ending early when a character XML cannot hold sits between its ``?``
  and ``>`` (:pr:`2019`) by :user:`gaborbernat`.
- XML serialization now raises ``ValueError`` when inherited namespace declarations would multiply the output, and Atom
  feeds omit them instead (:pr:`1937`) by :user:`gaborbernat`.
- XMLSchema validation no longer takes quadratic time when schema elements hold many children that declare nothing
  (:pr:`2113`) by :user:`gaborbernat`.
- XPath ``matches``, ``replace``, ``re:test`` and ``re:replace`` now count matching work against the evaluation's step
  budget, so expensive patterns raise :class:`ValueError` instead of running for minutes (:pr:`2045`) by
  :user:`gaborbernat`.
- XPath ``string-join``, ``replace``, ``re:replace``, ``str:replace`` and ``str:padding`` now raise :class:`ValueError`
  when one evaluation adds more than 64 MiB to its strings, instead of allocating gigabytes (:pr:`2090`) by
  :user:`gaborbernat`.
- XPath and XSLT ``id()`` called once per node now run in linear time, and select only the first element in document
  order when several share an id (:pr:`2080`) by :user:`gaborbernat`.
- XPath steps from many context nodes along overlapping axes, such as ``following-sibling::p[1]``, now hold each node
  once and take linear time instead of quadratic (:pr:`2183`) by :user:`gaborbernat`.
- XPath string and node-set functions now raise :class:`ValueError` once one call gathers more than 10 MiB of repeated
  element text, instead of running without limit (:pr:`1906`) by :user:`gaborbernat`.
- XPath unions and reverse-axis steps over long sibling lists now sort in linear time, whatever the document's shape
  (:pr:`1922`) by :user:`gaborbernat`.
- XPath unions, bound variables and reverse-axis steps over wide or deeply nested documents now finish in linear time,
  so large queries no longer stall (:pr:`1823`) by :user:`gaborbernat`.
- XSLT ``key()`` with a node-set as its second argument now returns each matching node once, in document order. It
  returned the matches once per argument node, so the result and its memory grew with the square of a document that
  repeated one key value (:pr:`1829`) by :user:`gaborbernat`.
- XSLT patterns that test prefixed attributes by name now take linear time on deeply nested source documents
  (:pr:`2132`) by :user:`gaborbernat`.
- XSLT transforms that put many attributes on one result element and then add literal children or namespaced attributes
  to it now run in linear time instead of quadratic (:pr:`2139`) by :user:`gaborbernat`.
- ``:dir()`` no longer takes quadratic time on pages with many elements under ``dir=auto`` ancestors or with deeply
  nested ``dir=auto`` elements (:pr:`2003`) by :user:`gaborbernat`.
- ``Element.form_data()`` now allocates the field name once per ``<select multiple>`` instead of once per selected
  option. Before, the memory of the result grew with the product of the name length and the number of selected options
  (:pr:`1796`) by :user:`gaborbernat`.
- ``Markdown.Tables(pad=True)`` keeps output proportional to the input, and a table whose cells cannot fund its
  alignment is written as plain pipe rows (:pr:`2084`) by :user:`gaborbernat`.
- ``Node.canonicalize()`` on parsed XML documents with long namespace URIs now takes time linear in the size of the
  document (:pr:`1946`) by :user:`gaborbernat`.
- ``Policy.media_hosts`` checks the host a browser loads from each media ``src``, so a value with a hidden or misplaced
  authority no longer passes the allowlist (:pr:`2018`) by :user:`gaborbernat`.
- ``Query.find`` no longer takes quadratic time when it is called on many elements (:pr:`1882`) by :user:`gaborbernat`.
- ``Range`` content methods and ``common_ancestor_container`` no longer take time quadratic in the document size when
  the boundaries sit deep in the tree (:pr:`2104`) by :user:`gaborbernat`.
- ``XMLSchema`` and ``RelaxNG`` validation lists at most 1,000 errors and cuts element names longer than 64 characters
  in error paths (:pr:`1940`) by :user:`gaborbernat`.
- ``computed_style()`` caps the memory it keeps for ``:has()`` results per document, so large pages with many ``:has()``
  rules no longer retain unbounded memory (:pr:`1950`) by :user:`gaborbernat`.
- ``microdata()``, ``structured_data()`` and XSLT template matching no longer take quadratic time on crafted documents
  (:pr:`1942`) by :user:`gaborbernat`.
- ``minify_js()`` no longer crashes on huge guard lists, long operator groups or nested single-use functions; past a
  depth limit it leaves the remaining code in its original shape (:pr:`1898`) by :user:`gaborbernat`.
- ``minify_js`` no longer returns invalid JavaScript or the wrong value for a variable that a destructuring declaration
  re-binds (:pr:`2010`) by :user:`gaborbernat`.
- ``minify_js`` no longer returns invalid JavaScript, overflows the stack, or grows its output exponentially on some
  scripts that use destructuring patterns (:pr:`1868`) by :user:`gaborbernat`.
- ``minify_js`` no longer searches the statement after a declaration once per regex-initialized binding. Scripts with
  many such bindings in front of one long statement took time quadratic in their length (:pr:`1800`) by
  :user:`gaborbernat`.
- ``minify_js`` no longer slows down quadratically on long ``&&``, ``||`` or ``??`` chains, so large scripts minify
  quickly (:pr:`1890`) by :user:`gaborbernat`.
- ``minify_js`` now keeps peak memory proportional to the script size when minifying long chains of concatenated string
  literals (:pr:`1873`) by :user:`gaborbernat`.
- ``minify_js`` now raises ``ValueError`` for an object shorthand property whose key is not an identifier, which is not
  valid JavaScript (:pr:`1809`) by :user:`gaborbernat`.
- ``minify_js`` now raises ``ValueError`` when a punctuator stands where an object, pattern or class property name, or a
  member name after ``.``, ``?.`` or ``new.``, belongs. A punctuator there used to repeat the text of an earlier token,
  so its output could grow with the square of the input size (:pr:`1815`) by :user:`gaborbernat`.
- ``rewrite()`` no longer scans open elements for end tags that match none of them, so unmatched closing tags cost
  linear time (:pr:`2218`) by :user:`gaborbernat`.
- ``rewrite()`` no longer turns markup the parser ignored or discarded into live elements when an edit changes a
  ``<frameset>``, the markup around it, or an attribute the parser reads (:pr:`2209`) by :user:`gaborbernat`.
- ``xpath_path()`` now returns a path that selects the element it came from, even for tag names with XPath syntax or a
  namespace prefix (:pr:`2073`) by :user:`gaborbernat`.
- ``xsl:number level="any"`` without ``count`` now takes linear time when element names alternate in document order,
  with or without ``from`` (:pr:`1931`) by :user:`gaborbernat`.
- ``xsl:number`` no longer reads out of bounds or prints a wrong number when a stylesheet mixes default and
  pattern-based numbering (:pr:`2050`) by :user:`gaborbernat`.
- ``xsl:number`` now numbers deeply nested documents in linear time, and matches a prefixed ``count`` or ``from``
  pattern once per instruction instead of once per number (:pr:`2178`) by :user:`gaborbernat`.
- ``xsl:number`` now takes linear time when several instructions with different or repeated ``count`` or ``from``
  patterns, or alternating sibling names, number one run (:pr:`2001`) by :user:`gaborbernat`.
- ``xsl:number`` with a ``count`` or ``from`` pattern that reads ``current()`` now tests only the nodes it counts,
  instead of matching the pattern over the whole document for every number (:pr:`2129`) by :user:`gaborbernat`.

.. _release-1-15-11-performance:

Performance
===========

- Tokenizing SVG-heavy pages is faster again (:pr:`2219`) by :user:`gaborbernat`.

.. _release-1-15-11-packaging:

Packaging
=========

- Every wheel now carries a `PEP 770 <https://peps.python.org/pep-0770/>`_ CycloneDX SBOM in its ``.dist-info/sboms``
  directory, written by `python-sbom <https://github.com/tox-dev/python-sbom>`_, which wraps meson-python and describes
  each release wheel again after its repair (:pr:`1667`) by :user:`gaborbernat`.
- The complexity regression tests now count the C loop steps that a ``-Dwork_steps=true`` build records instead of
  timing parses, so they no longer pass or fail with machine load. Release builds leave the option off and compile the
  counter out (:pr:`1845`) by :user:`gaborbernat`.
- The rewrite linear-time test now sweeps every attribute name, so its result no longer depends on the hash seed
  (:pr:`2212`) by :user:`gaborbernat`.

.. _release-1-15-10:

***********************
 v1.15.10 (2026-11-07)
***********************

.. _release-1-15-10-fixed:

Fixed
=====

- Avoid false encoding fuzz failures when html5lib keeps an unmatched paragraph end tag inside foreign content
  (:pr:`1659`) by :user:`gaborbernat`.
- Keep emphasis continuous across paragraphs flattened into a Markdown table cell (:pr:`1663`) by :user:`gaborbernat`.
- Keep emphasis runs separate across blocks flattened into Markdown table cells (:pr:`1658`) by :user:`gaborbernat`.
- Preserve line breaks in HTML attribute values inside Markdown table cells (:pr:`1661`) by :user:`gaborbernat`.
- Preserve nested emphasis across block boundaries in HTML-to-Markdown conversion (:pr:`1660`) by :user:`gaborbernat`.
- Skip unsupported CSS shorthand values in the stylesheet fuzz oracle (:pr:`1657`) by :user:`gaborbernat`.

.. _release-1-15-9:

**********************
 v1.15.9 (2026-11-06)
**********************

.. _release-1-15-9-fixed:

Fixed
=====

- Keep one-shot and streaming encoding detection consistent when an unmapped byte disqualifies the logical Hebrew
  candidate. Both now use the same punctuation tiebreak to select the encoding (:pr:`1637`) by :user:`gaborbernat`.
- Avoid a ``MemoryError`` and emit balanced CSS when an unterminated function reaches the nesting limit (:pr:`1641`) by
  :user:`gaborbernat`.
- Keep XML comments well formed when invalid characters follow or separate hyphens (:pr:`1649`) by :user:`gaborbernat`.
- Keep malformed CSS math functions stable when their raw fallback ends inside a nested function (:pr:`1645`) by
  :user:`gaborbernat`.
- Keep the encoded-text fuzz check aligned with current HTML select parsing when style or title content appears inside
  select (:pr:`1640`) by :user:`gaborbernat`.
- Normalize leading whitespace in XML processing instruction data so the serialized output remains stable when reparsed
  (:pr:`1648`) by :user:`gaborbernat`.
- Omit hidden elements from Markdown code blocks and spans (:pr:`1644`) by :user:`gaborbernat`.
- Omit invalid namespace declarations when serializing HTML as XML, so the output parses as XML (:pr:`1643`) by
  :user:`gaborbernat`.
- Preserve carriage returns in HTML nested inside Markdown table cells (:pr:`1652`) by :user:`gaborbernat`.
- Preserve declaration boundaries when a CSS value ends in an unpaired backslash (:pr:`1647`) by :user:`gaborbernat`.
- Preserve emphasis on the cells of irregular tables exported as raw HTML in Markdown (:pr:`1638`) by
  :user:`gaborbernat`.
- Preserve repeated spaces in image attributes when rendering Markdown tables (:pr:`1646`) by :user:`gaborbernat`.
- Preserve token separators after hex escapes in CSS function arguments (:pr:`1651`) by :user:`gaborbernat`.
- Recognize character references for control whitespace in Markdown fuzz checks (:pr:`1650`) by :user:`gaborbernat`.

.. _release-1-15-8:

**********************
 v1.15.8 (2026-11-05)
**********************

.. _release-1-15-8-fixed:

Fixed
=====

- :meth:`~turbohtml.Node.to_text` and :meth:`~turbohtml.Node.to_annotated_text` keep a list's content that is not an
  ``<li>``: text or a block before the first item renders on its own, and one after an item continues it, indented under
  its marker, so an unclosed list no longer drops the rest of the document (:pr:`1625`) by :user:`gaborbernat`.
  (:issue:`1621`)
- Drop processing instructions and the text of ``<script>``, ``<style>`` and other raw-text elements from a nested table
  or list written as HTML inside a table cell, so a ``<`` or backtick in a script no longer swallows the cell text after
  it and a ``<?...>`` no longer shows as literal text when the Markdown is read back (:pr:`1632`) by
  :user:`gaborbernat`. (:issue:`1630`)
- Keep CSS minification stable across repeated passes when the input ends inside a function whose arguments hold an open
  ``[`` or ``{`` block with a ``)`` inside, or inside an invalid ``unicode-range`` value: a closer now ends only a block
  of its own kind, as CSS Syntax 3 reads it, so the closers written at the end of the input match what the next pass
  reads (:pr:`1634`) by :user:`gaborbernat`. (:issue:`1633`)
- Compound CSS selectors with more than 1,024 simple selectors, and XPath ``and``/``or`` chains with more than 1,024
  operands, no longer fail ``Node.xpath`` with ``an expression nested too deeply`` (:pr:`1631`) by :user:`gaborbernat`.
- Escape Markdown specials in the text of a nested table or list written as HTML inside a table cell, so a backtick or
  asterisk there no longer turns into a code span or emphasis when the Markdown is read back (:pr:`1624`) by
  :user:`gaborbernat`.
- Stop CSS minification joining a same-query ``@media`` block onto one that ends in stray text, which fused the text
  into the next rule's selector and made a second pass change the output (:pr:`1626`) by :user:`gaborbernat`.

.. _release-1-15-7:

**********************
 v1.15.7 (2026-11-04)
**********************

.. _release-1-15-7-fixed:

Fixed
=====

- Avoid an out-of-bounds read in ``minify_css`` when memory allocation fails while minifying a ``+`` operator in a math
  function (:pr:`1613`) by :user:`gaborbernat`.
- Avoid an out-of-bounds read in ``minify_css`` when memory allocation fails while minifying a nested selector
  (:pr:`1598`) by :user:`gaborbernat`.
- CSS selector lists and XPath unions with more than 1,024 alternatives no longer fail ``Node.xpath`` with ``an
  expression nested too deeply`` (:pr:`1608`) by :user:`gaborbernat`.
- Drop attribute names CommonMark cannot read from the raw HTML that Markdown output embeds for nested tables and
  HTML-mode images, so the tag renders as HTML instead of literal text (:pr:`1596`) by :user:`gaborbernat`.
- Keep CSS minification stable across repeated passes when a block, function or bad `url(` is left open at the end of
  the input (:pr:`1602`) by :user:`gaborbernat`.
- Keep CSS minification stable across repeated passes when an at-statement follows stray top-level text (:pr:`1604`) by
  :user:`gaborbernat`.
- Keep CSS minification stable across repeated passes when an unquoted `@import url(` holds a quote, a comment is left
  open at the end of the input, merged rules match the rule before them, or stray top-level text runs into the next
  node; `StyleRule.selector_text` also keeps a trailing escaped space (:pr:`1615`) by :user:`gaborbernat`.
- Keep tables and images that ``to_markdown`` passes through as raw HTML in one HTML block when their content holds a
  blank line, instead of reading the rest as Markdown (:pr:`1606`) by :user:`gaborbernat`.
- Raise ``MemoryError`` instead of crashing or returning a wrong result when ``Text.data`` assignment,
  ``Node.equals()``, ``copy.copy()``/``copy.deepcopy()``, ``Element.normalize()``, ``Range`` content operations,
  ``main_text()``, ``article()``, ``collapse_whitespace_node()``, ``XMLSchema.validate()``, ``RelaxNG`` compilation or
  an XSLT ``xsl:strip-space`` cannot materialize parsed text (:pr:`1617`) by :user:`gaborbernat`.
- Raise ``MemoryError`` instead of crashing when canonicalization, pretty-printing, minification, Markdown rendering,
  ``to_source()`` or a ``find(text=)`` regex scan cannot materialize parsed text (:pr:`1600`) by :user:`gaborbernat`.
- Raise ``MemoryError`` instead of crashing, raising ``SystemError`` or returning a wrong verdict when ``RelaxNG``
  compilation or ``RelaxNG.validate()`` cannot allocate; ``XMLSchema`` compilation and validation raise it too instead
  of keeping a partial schema or a wrong verdict (:pr:`1620`) by :user:`gaborbernat`.

.. _release-1-15-7-security:

Security
========

- Compile XPath expressions whose predicates hold long operator chains without exhausting the C stack (:pr:`1611`) by
  :user:`gaborbernat`.

.. _release-1-15-6:

**********************
 v1.15.6 (2026-11-03)
**********************

.. _release-1-15-6-security:

Security
========

- Limit plain-text list and quote indentation so deep nesting around little text cannot produce disproportionate output
  (:pr:`1585`) by :user:`gaborbernat`.

.. _release-1-15-5:

**********************
 v1.15.5 (2026-11-03)
**********************

.. _release-1-15-5-fixed:

Fixed
=====

- Avoid a crash during list text rendering when memory allocation fails (:pr:`1576`) by :user:`gaborbernat`.
- Keep CSS minification stable across repeated passes when a mergeable rule follows a run of duplicates (:pr:`1579`) by
  :user:`gaborbernat`.
- Keep ISO-2022-JP detection consistent across chunk boundaries when escape sequences occur back to back (:pr:`1575`) by
  :user:`gaborbernat`.
- Raise ``MemoryError`` when Markdown marker output allocation fails (:pr:`1582`) by :user:`gaborbernat`.
- Raise ``MemoryError`` when conformance checking cannot materialize parsed text (:pr:`1581`) by :user:`gaborbernat`.

.. _release-1-15-5-security:

Security
========

- Keep the HTML document root when a table cell reaches the parser's nesting limit (:pr:`1578`) by :user:`gaborbernat`.
- Limit plain-text table padding and omit absent cells to prevent disproportionate output and memory use (:pr:`1580`) by
  :user:`gaborbernat`.
- Prevent an out-of-bounds write while matching phone numbers with strict or exact grouping (:pr:`1571`) by
  :user:`gaborbernat`.

.. _release-1-15-4:

**********************
 v1.15.4 (2026-10-27)
**********************

.. _release-1-15-4-documentation:

Documentation
=============

- Fix the license link in the PyPI project description (:pr:`1544`) by :user:`gaborbernat`.

.. _release-1-15-3:

**********************
 v1.15.3 (2026-10-19)
**********************

.. _release-1-15-3-fixed:

Fixed
=====

- Preserve XML names and visible content, Markdown whitespace, delimiters, and image URLs, and source text across
  chunked input. Keep CSS minification stable across repeated passes, align sanitizer handling of nested options, and
  limit Markdown output growth for deeply nested inline markup. Raise ``MemoryError`` for allocation failures in DOM,
  CSS, XPath, and extraction APIs. (:pr:`1536`) by :user:`gaborbernat`.
- Keep sanitizer string and node outputs aligned for select and nested options. Preserve nested Markdown emphasis,
  punctuation, and breaks across CommonMark reparses. Preserve CSS margin values when a shorthand falls between
  longhands, and keep ragged Markdown tables as HTML. Report allocation failures during text rendering, element text and
  textarea value assignment, microdata and feed extraction, and encoding detection. Preserve escaped commas and spacing
  before negative dimensions in CSS, and fold valid ``calc()`` expressions with comments in one pass. Bound parsing and
  sanitizing time on deeply nested lists, and avoid rescanning stray CSS preludes without a block. (:pr:`1537`) by
  :user:`gaborbernat`.

.. _release-1-15-2:

**********************
 v1.15.2 (2026-10-15)
**********************

.. _release-1-15-2-fixed:

Fixed
=====

- Reject explicit ports in ``file:`` URLs passed to :func:`~turbohtml.extract.normalize_url`. (:pr:`1395`) by
  :user:`gaborbernat`.
- Reject malformed XML qualified names in element, attribute, and namespace declarations. (:pr:`1396`) by
  :user:`gaborbernat`.
- Restore the empty XML namespace for HTML elements nested under SVG or MathML. (:pr:`1397`) by :user:`gaborbernat`.
- Omit invalid public identifiers from XML output while retaining valid system identifiers. (:pr:`1398`) by
  :user:`gaborbernat`.
- Drop XML-forbidden characters from doctype system identifiers during XML serialization. (:pr:`1399`) by
  :user:`gaborbernat`.
- Omit invalid Unicode attribute names from XML serialization. (:pr:`1400`) by :user:`gaborbernat`.
- Require XML whitespace around doctype external identifiers. (:pr:`1401`) by :user:`gaborbernat`.
- Reject relative namespace URIs during XML canonicalization. (:pr:`1402`) by :user:`gaborbernat`.
- Limit inherited XML attributes in Canonical XML 1.1 output. (:pr:`1403`) by :user:`gaborbernat`.
- Omit invalid processing-instruction targets from XML serialization. (:pr:`1404`) by :user:`gaborbernat`.
- Keep CSS backgrounds with two colors invalid during minification. (:pr:`1405`) by :user:`gaborbernat`.
- Resolve backslashes as separators in relative web URLs. (:pr:`1406`) by :user:`gaborbernat`.
- Keep CSS borders with two widths invalid during minification. (:pr:`1407`) by :user:`gaborbernat`.
- Keep required spaces around math operators in CSS filters. (:pr:`1408`) by :user:`gaborbernat`.
- Keep CSS borders with two colors invalid during minification. (:pr:`1409`) by :user:`gaborbernat`.
- Normalize ``file:`` paths and web URLs with omitted authority slashes; reject hosts that map to an empty domain.
  (:pr:`1412`) by :user:`gaborbernat`.
- Shorten constant CSS filter calculations, such as ``blur(calc(1px + 2px))`` to ``blur(3px)``. (:pr:`1414`) by
  :user:`gaborbernat`.
- Resolve links beginning with backslashes against HTTP(S) document URLs the way browsers do. (:pr:`1416`) by
  :user:`gaborbernat`.
- Resolve links with extra leading slashes to their target host, matching browser URL handling. (:pr:`1417`) by
  :user:`gaborbernat`.
- Resolve HTTP(S) links and document base URLs with backslash authority separators without adding a path slash.
  (:pr:`1418`) by :user:`gaborbernat`.
- Remove literal `.` and `..` path segments from absolute document base URLs. (:pr:`1419`) by :user:`gaborbernat`.
- Percent-encode brackets in URL userinfo when resolving document base URLs. (:pr:`1420`) by :user:`gaborbernat`.
- Resolve document base URLs with canonical hosts, file paths, and relative non-special schemes; reject malformed web
  hosts when cleaning URLs. (:pr:`1421`) by :user:`gaborbernat`.
- Raise ``MemoryError`` when XPath or XSLT runs out of memory instead of reporting malformed input or returning a
  result. (:pr:`1426`) by :user:`gaborbernat`.
- Keep CSS shorthand merges on one side of nested rules, and drop fallback fragments when resolving empty HTML base
  URLs. (:pr:`1434`) by :user:`gaborbernat`.
- Preserve invalid background declarations and both background-size components during CSS minification. (:pr:`1435`) by
  :user:`gaborbernat`.
- Preserve token boundaries in CSS filter values, including before variable functions and inside unresolved functions.
  (:pr:`1436`) by :user:`gaborbernat`.
- Reject qualified XML element and attribute names whose local part starts with an invalid character, and namespace
  declarations whose prefix starts with one. (:pr:`1437`) by :user:`gaborbernat`.
- Treat a backslash after a web URL's authority as one path separator and normalize following dot segments when
  resolving document URLs. (:pr:`1438`) by :user:`gaborbernat`.
- Resolve literal and encoded parent segments in special URL references that omit the authority slashes, including
  same-scheme encoded dots and backslash path separators. (:pr:`1439`) by :user:`gaborbernat`.
- Resolve single-slash and single-backslash special URL references before removing path segments. (:pr:`1440`) by
  :user:`gaborbernat`.
- Use the document fallback URL when a base element's href cannot be parsed, including missing or malformed hosts.
  (:pr:`1441`) by :user:`gaborbernat`.
- Resolve or reject special URL hosts before shortening paths after extra authority slashes. (:pr:`1442`) by
  :user:`gaborbernat`.
- Resolve a same-scheme special URL ending in a backslash to the host root instead of adding a second slash.
  (:pr:`1446`) by :user:`gaborbernat`.
- Reject extra host text after a bracketed IPv6 address. (:pr:`1447`) by :user:`gaborbernat`.
- Reject URL ports containing characters outside 0–9 or values above 65535 during normalization and cleaning.
  (:pr:`1448`) by :user:`gaborbernat`.
- Use the document URL when a relative base reference cannot resolve against an opaque-path URL. (:pr:`1449`) by
  :user:`gaborbernat`.
- Preserve a single-dot host when resolving a foreign special URL with one slash after its scheme. (:pr:`1450`) by
  :user:`gaborbernat`.
- Drop the fallback URL's fragment when resolving a reference that contains only the same special scheme. (:pr:`1451`)
  by :user:`gaborbernat`.
- Omit ancestor ``xml:*`` attributes when exclusively canonicalizing XML or HTML subtrees. (:pr:`1452`) by
  :user:`gaborbernat`.
- Resolve ``xml:base`` values across omitted ancestors when Canonical XML 1.1 serializes a subtree. (:pr:`1453`) by
  :user:`gaborbernat`.
- Escape CSS punctuation and leading digits in tag names and ID anchors returned by ``Element.css_path()`` so the path
  selects the element in HTML and XML trees. (:pr:`1454`) by :user:`gaborbernat`.
- Validate XML Schema name datatypes against the XML 1.0 character ranges instead of accepting every non-ASCII
  character. (:pr:`1455`) by :user:`gaborbernat`.
- Match XML Schema regex ``\w`` and ``\W`` using Unicode general categories instead of treating every non-ASCII
  character as a word character. (:pr:`1456`) by :user:`gaborbernat`.
- Match XML Schema regex name escapes ``\i``, ``\I``, ``\c``, and ``\C`` against the XML 1.0 name character ranges.
  (:pr:`1457`) by :user:`gaborbernat`.
- Match XML Schema regex ``\d`` and ``\D`` against Unicode decimal digits rather than ASCII digits alone. (:pr:`1458`)
  by :user:`gaborbernat`.
- Apply XML Schema regex character class subtraction, including nested and negated classes. (:pr:`1459`) by
  :user:`gaborbernat`.
- Match XML Schema regex Unicode general category escapes, including complements and character classes. (:pr:`1460`) by
  :user:`gaborbernat`.
- Match XML Schema regex Unicode block escapes, including complements and character classes. (:pr:`1461`) by
  :user:`gaborbernat`.
- Reject reversed XML Schema regex character ranges and multi-character range endpoints. (:pr:`1462`) by
  :user:`gaborbernat`.
- Reject malformed XML Schema regex character classes instead of compiling them with altered matching behavior.
  (:pr:`1463`) by :user:`gaborbernat`.
- Reject unknown and incomplete XML Schema regex escapes instead of treating them as literals. (:pr:`1464`) by
  :user:`gaborbernat`.
- Reject unmatched XML Schema regex parentheses instead of accepting partial patterns. (:pr:`1465`) by
  :user:`gaborbernat`.
- Reject malformed and misplaced XML Schema regex quantifiers, including unescaped braces. (:pr:`1466`) by
  :user:`gaborbernat`.
- Reject unescaped closing brackets outside XML Schema regex character classes. (:pr:`1467`) by :user:`gaborbernat`.
- Keep repeated CSS longhands when merging a shorthand would change which value wins. (:pr:`1468`) by
  :user:`gaborbernat`.
- Resolve CSS declaration names without ASCII case differences, while preserving custom-property case and ``!important``
  precedence over later normal declarations. (:pr:`1469`) by :user:`gaborbernat`.
- Keep commas inside `srcset` and `imagesrcset` URLs when finding, rewriting, and checking image candidates.
  (:pr:`1470`) by :user:`gaborbernat`.
- Resolve feed links against nested `xml:base` values in XML feeds, including Atom and RSS links. (:pr:`1471`) by
  :user:`gaborbernat`.
- Resolve CSS-wide keywords across every supported longhand of ``border``, ``border-*``, and ``outline``. Apply ``all``
  to supported properties except ``direction``, while preserving cascade order and importance. (:pr:`1472`) by
  :user:`gaborbernat`.
- Recognize CSS-escaped property names in declarations and computed styles while retaining their source spelling.
  (:pr:`1473`) by :user:`gaborbernat`.
- Extract JSON-LD scripts whose media type includes a ``profile`` or other parameter. (:pr:`1474`) by
  :user:`gaborbernat`.
- Honor rowspans above 1000 rows, up to the HTML table model's limit of 65534. (:pr:`1475`) by :user:`gaborbernat`.
- Ignore URL-like text inside CSS comments and strings when extracting or rewriting links. (:pr:`1476`) by
  :user:`gaborbernat`.
- Recognize RSS Content and Dublin Core fields by XML namespace URI when feeds use nonstandard prefixes. (:pr:`1477`) by
  :user:`gaborbernat`.
- Recognize RDF feed roots and item IDs by XML namespace URI when feeds use alternate prefixes. (:pr:`1478`) by
  :user:`gaborbernat`.
- Recognize Dublin Core and RSS content fields declared with a default XML namespace. (:pr:`1480`) by
  :user:`gaborbernat`.
- Read RSS 1.0 channel and item fields when the RSS namespace uses a prefix. (:pr:`1481`) by :user:`gaborbernat`.
- Read Atom feed and entry fields when the Atom namespace uses a prefix. (:pr:`1482`) by :user:`gaborbernat`.
- Preserve markup inside Atom ``type="xhtml"`` text constructs when extracting feeds. (:pr:`1483`) by
  :user:`gaborbernat`.
- Ignore Atom and RDF fields bound to a foreign default namespace when extracting feeds. (:pr:`1485`) by
  :user:`gaborbernat`.
- Preserve child XML markup in Atom content with an XML media type. (:pr:`1486`) by :user:`gaborbernat`.
- Keep inherited namespace bindings when serializing an XML subtree. (:pr:`1487`) by :user:`gaborbernat`.
- Decode base64 Atom content with a binary media type to bytes. (:pr:`1488`) by :user:`gaborbernat`.
- Order RSS 1.0 entries by the channel's RDF sequence when present. (:pr:`1489`) by :user:`gaborbernat`.
- Preserve explicit empty query and fragment markers when normalizing URLs. (:pr:`1490`) by :user:`gaborbernat`.
- Select Atom alternate links case-sensitively for feed and entry permalinks, and resolve empty ``href`` references
  against ``xml:base``. (:pr:`1491`) by :user:`gaborbernat`.
- Resolve relative RDFa vocabularies and empty resource references against the document base with ``base_url``.
  (:pr:`1492`) by :user:`gaborbernat`.
- Keep CSS rules in cascade order when their selectors can match the same element or a nested descendant. (:pr:`1493`)
  by :user:`gaborbernat`.
- Preserve valid CSS longhands when a later shorthand has an invalid value. (:pr:`1495`) by :user:`gaborbernat`.
- Inherit an Atom entry's author from its source or containing feed when the entry has no author. (:pr:`1496`) by
  :user:`gaborbernat`.
- Resolve an RSS 1.0 item's ``rdf:about`` against ``xml:base`` when populating its ID. (:pr:`1497`) by
  :user:`gaborbernat`.
- Preserve valid CSS longhands when another longhand cannot form a valid shorthand. (:pr:`1499`) by :user:`gaborbernat`.
- Expand RDFa CURIE prefixes without regard to case, including prefixes declared with ``@prefix``. (:pr:`1500`) by
  :user:`gaborbernat`.
- Ignore longhand declarations that mix CSS-wide keywords with other value tokens, preserving earlier valid values.
  (:pr:`1501`) by :user:`gaborbernat`.
- Use Dublin Core ``dc:title`` as an RSS or RDF feed or item title when its core ``title`` is absent. (:pr:`1502`) by
  :user:`gaborbernat`.
- Preserve every rule in top-level CSS @starting-style blocks. (:pr:`1503`) by :user:`gaborbernat`.
- Prefer the first repeated Open Graph value, following the Open Graph protocol's array ordering. (:pr:`1504`) by
  :user:`gaborbernat`.
- Preserve case-sensitive aliases and every block in CSS @font-feature-values. (:pr:`1505`) by :user:`gaborbernat`.
- Ignore foreign XML namespaces on RSS 2.0 roots, channels, items, and core fields. (:pr:`1506`) by :user:`gaborbernat`.
- Resolve the full RDFa 1.1 initial-context prefixes and terms in RDFa items. (:pr:`1507`) by :user:`gaborbernat`.
- Decode escaped CSS-wide keywords in computed styles and reject declarations that mix them with other tokens.
  (:pr:`1508`) by :user:`gaborbernat`.
- Preserve case-sensitive CSS selector names in XML and namespace-qualified stylesheets. (:pr:`1509`) by
  :user:`gaborbernat`.
- Respect the feed's default namespace when inheriting an Atom author. (:pr:`1510`) by :user:`gaborbernat`.
- Preserve RGB channels in fully transparent hexadecimal CSS colors. (:pr:`1511`) by :user:`gaborbernat`.
- Ignore non-CSS ``<style>`` blocks when resolving computed styles, with case-sensitive type matching for SVG.
  (:pr:`1512`) by :user:`gaborbernat`.
- Match Atom element names case-sensitively in XML feeds. (:pr:`1513`) by :user:`gaborbernat`.
- Expand RDFa ``:reference`` CURIEs with the fixed default prefix, ignoring attempts to redefine it. (:pr:`1514`) by
  :user:`gaborbernat`.
- Keep fractional RGB percentages precise and handle large channels without invalid output. (:pr:`1515`) by
  :user:`gaborbernat`.
- Keep the streaming tokenizer memory check stable on free-threaded Python. (:pr:`1516`) by :user:`gaborbernat`.
- Expand RDFa CURIE and SafeCURIE values in ``about`` and ``resource`` attributes. (:pr:`1517`) by :user:`gaborbernat`.
- Keep CSS calculation units through multiplication by zero so angle and time declarations remain valid. (:pr:`1518`) by
  :user:`gaborbernat`.
- Require an RSS, Atom, or RDF feed to be the XML document root; keep embedded feed discovery for HTML. (:pr:`1520`) by
  :user:`gaborbernat`.
- Resolve RDFa CURIEs built from relative ``prefix`` IRIs against the document base. (:pr:`1521`) by
  :user:`gaborbernat`.
- Preserve signed zero inside nested CSS math expressions. (:pr:`1522`) by :user:`gaborbernat`.
- Require the Atom namespace on XML ``<feed>`` roots, including when no default namespace is declared. HTML feed
  discovery remains unchanged. (:pr:`1524`) by :user:`gaborbernat`.
- Preserve large HSL hues during CSS minification. (:pr:`1525`) by :user:`gaborbernat`.
- Require ``version="2.0"`` on XML RSS 2.0 roots. HTML feed discovery remains unchanged. Fold unitless zero in nested
  CSS math without dropping units from typed zero. (:pr:`1526`) by :user:`gaborbernat`.
- Preserve HSL colors with saturation above 100% when minifying CSS. (:pr:`1527`) by :user:`gaborbernat`.
- Match RSS 2.0 and RSS 1.0 element names case-sensitively in XML feeds. (:pr:`1528`) by :user:`gaborbernat`.
- Ignore malformed RDFa terms and bracketed SafeCURIEs in ``property`` and ``typeof``. (:pr:`1529`) by
  :user:`gaborbernat`.

.. _release-1-15-2-packaging:

Packaging
=========

- Allow GCC 16 to build CSS path escaping with ``-Werror``. (:pr:`1494`) by :user:`gaborbernat`.
- Allow the dev environment to resolve Sphinx and Docutils together. (:pr:`1519`) by :user:`gaborbernat`.

.. _release-1-15-1:

**********************
 v1.15.1 (2026-10-12)
**********************

.. _release-1-15-1-fixed:

Fixed
=====

- Close unclosed CSS blocks at EOF so repeated minification keeps the same output. (:pr:`1285`) by :user:`gaborbernat`.
- Keep CSS zero-length dimensions followed by negative numbers stable across repeated minification. (:pr:`1286`) by
  :user:`gaborbernat`.
- Preserve invalid CSS Unicode ranges so minification cannot turn them into valid font ranges. (:pr:`1287`) by
  :user:`gaborbernat`.
- Keep empty ``<h1>`` and ``<h2>`` elements when exporting Markdown with setext headings. (:pr:`1288`) by
  :user:`gaborbernat`.
- Escape a literal ``!`` before a Markdown link so CommonMark preserves the link instead of treating it as an image.
  (:pr:`1289`) by :user:`gaborbernat`.
- Preserve zero-length units in CSS declarations when dropping them would change the value type or make an invalid
  declaration valid. (:pr:`1290`) by :user:`gaborbernat`.
- Preserve emphasis around nonbreaking and other Unicode spaces in Markdown output. (:pr:`1291`) by :user:`gaborbernat`.
- Preserve earlier CSS background longhands when a later shorthand has an invalid bare identifier. (:pr:`1292`) by
  :user:`gaborbernat`.
- Keep invalid font shorthand dimensions invalid during CSS minification. (:pr:`1293`) by :user:`gaborbernat`.
- Preserve hash tokens in CSS properties that do not accept colors. (:pr:`1294`) by :user:`gaborbernat`.
- Preserve invalid integer syntax in CSS order declarations during minification. (:pr:`1295`) by :user:`gaborbernat`.
- Preserve nested emphasis when adjacent closing delimiters would change the rendered Markdown. (:pr:`1296`) by
  :user:`gaborbernat`.
- Preserve ordered-list numbering when HTML ``reversed`` or ``value`` attributes cannot be represented in Markdown.
  (:pr:`1297`) by :user:`gaborbernat`.
- Preserve checked task-list items when serializing HTML to Markdown. (:pr:`1298`) by :user:`gaborbernat`.
- Preserve ``colspan`` and ``rowspan`` in Markdown tables by serializing those tables as HTML. (:pr:`1299`) by
  :user:`gaborbernat`.
- Drop element wrappers with invalid XML names while retaining their children during XML serialization. (:pr:`1300`) by
  :user:`gaborbernat`.
- Preserve CSS exponent and unit boundaries during minification. (:pr:`1301`) by :user:`gaborbernat`.
- Preserve numeric types when folding zero-valued CSS calc() expressions. (:pr:`1302`) by :user:`gaborbernat`.
- Keep ``calc()`` when folding a negative value for a CSS property that clamps it at computed-value time. (:pr:`1303`)
  by :user:`gaborbernat`.
- Keep valid CSS rules active when another rule with the same declarations has an invalid selector. (:pr:`1304`) by
  :user:`gaborbernat`.
- Preserve emphasis next to strikethrough when punctuation would change how Markdown delimiters bind. (:pr:`1307`) by
  :user:`gaborbernat`.
- Keep invalid background-position orders invalid during CSS minification. (:pr:`1308`) by :user:`gaborbernat`.
- Preserve paragraphs whose ordered-list markers cross inline element boundaries in Markdown output. (:pr:`1309`) by
  :user:`gaborbernat`.
- Preserve invalid border-color declarations with more than four values. (:pr:`1310`) by :user:`gaborbernat`.
- Percent-encode carets in URL paths. (:pr:`1311`) by :user:`gaborbernat`.
- Add root paths to hosted FTP and WebSocket URLs. (:pr:`1312`) by :user:`gaborbernat`.
- Preserve invalid border-color declarations containing commas or slashes. (:pr:`1313`) by :user:`gaborbernat`.
- Keep repeated CSS-wide keywords invalid in border-color declarations. (:pr:`1314`) by :user:`gaborbernat`.
- Reject a line break after ``throw`` in JavaScript minification. (:pr:`1315`) by :user:`gaborbernat`.
- Keep repeated CSS-wide keywords invalid in box shorthands. (:pr:`1316`) by :user:`gaborbernat`.
- Use the document fallback URL for data: and javascript: base elements. (:pr:`1317`) by :user:`gaborbernat`.
- Percent-encode usernames and passwords when normalizing URLs. (:pr:`1318`) by :user:`gaborbernat`.
- Keep apostrophes in non-special URL queries when normalizing URLs. (:pr:`1319`) by :user:`gaborbernat`.
- Collapse dot segments in hostless hierarchical URL paths. (:pr:`1320`) by :user:`gaborbernat`.
- Preserve hostless non-special URL paths without adding an empty authority. (:pr:`1321`) by :user:`gaborbernat`.
- Preserve invalid CSS ``outline`` declarations that use the retired ``invert`` color. (:pr:`1322`) by
  :user:`gaborbernat`.
- Keep overlong CSS ``gap``, ``overflow``, and ``overscroll-behavior`` values invalid. (:pr:`1323`) by
  :user:`gaborbernat`.
- Trim trailing C0 controls from URLs before normalization. (:pr:`1324`) by :user:`gaborbernat`.
- Keep invalid CSS ``font`` declarations with repeated explicit weights from becoming active after minification.
  (:pr:`1325`) by :user:`gaborbernat`.
- Keep invalid CSS ``font`` values with excess pre-size options invalid during minification. (:pr:`1326`) by
  :user:`gaborbernat`.
- Parse bracketed URL hosts correctly after userinfo. (:pr:`1327`) by :user:`gaborbernat`.
- Resolve percent-encoded dot segments in URL paths. (:pr:`1328`) by :user:`gaborbernat`.
- Preserve printable ASCII in opaque URL paths during normalization. (:pr:`1329`) by :user:`gaborbernat`.
- Preserve invalid zero dimensions in CSS flex bases, background positions, and shadows. (:pr:`1330`) by
  :user:`gaborbernat`.
- Preserve descending CSS Unicode ranges so invalid font descriptors stay ignored. (:pr:`1331`) by :user:`gaborbernat`.
- Canonicalize dotted IPv4 tails inside IPv6 URL hosts. (:pr:`1332`) by :user:`gaborbernat`.
- Preserve fractional and large CSS background-position offsets measured from an edge. (:pr:`1333`) by
  :user:`gaborbernat`.
- Preserve malformed CSS Unicode-range lists instead of activating ignored font descriptors. (:pr:`1334`) by
  :user:`gaborbernat`.
- Normalize ``localhost`` file URL hosts to empty. (:pr:`1335`) by :user:`gaborbernat`.
- Reject malformed IPv6 URL hosts. (:pr:`1336`) by :user:`gaborbernat`.
- Normalize Windows drive separators in file URL paths. (:pr:`1337`) by :user:`gaborbernat`.
- Preserve angle hue units and invalid dimensions in CSS color functions during minification. (:pr:`1338`) by
  :user:`gaborbernat`.
- Preserve invalid CSS text-decoration shorthands when removing initial values would make them valid. (:pr:`1339`) by
  :user:`gaborbernat`.
- Preserve in-scope namespace declarations and namespace URI attribute order when canonicalizing parsed XML.
  (:pr:`1340`) by :user:`gaborbernat`.
- Preserve invalid CSS ``text-emphasis`` shorthands and defaults before ``var()`` substitutions. (:pr:`1341`) by
  :user:`gaborbernat`.
- Honor ``__html__`` on values returned by ``__html__`` in the MarkupSafe migration API. (:pr:`1342`) by
  :user:`gaborbernat`.
- Keep the source tree stable while `sanitize_node` copies a node on free-threaded Python. (:pr:`1343`) by
  :user:`gaborbernat`.
- Preserve invalid border, outline, and column-rule shorthands that mix a CSS-wide keyword with another value.
  (:pr:`1344`) by :user:`gaborbernat`.
- Accept ``suffix=`` in ``Markup.removesuffix`` in the MarkupSafe migration API. (:pr:`1345`) by :user:`gaborbernat`.
- Preserve box shadows whose length values are split by a color or ``inset`` token. (:pr:`1346`) by :user:`gaborbernat`.
- Restore base URL resolution speed after URL normalization changes. (:pr:`1347`) by :user:`gaborbernat`.
- Trim trailing C0 controls and spaces before normalizing URLs. (:pr:`1348`) by :user:`gaborbernat`.
- Normalize backslashes as path separators for special-scheme URLs. (:pr:`1349`) by :user:`gaborbernat`.
- Keep text-decoration line keywords separated by default styles or colors so invalid values stay invalid. (:pr:`1350`)
  by :user:`gaborbernat`.
- Reject invalid XML characters in doctype markup and literals. (:pr:`1351`) by :user:`gaborbernat`.
- Preserve border, outline, and column-rule shorthands with duplicate style values. (:pr:`1352`) by :user:`gaborbernat`.
- Preserve repeated substitution functions in the border-color shorthand. (:pr:`1353`) by :user:`gaborbernat`.
- Remove dangling ampersands when cleaning empty URL queries. (:pr:`1354`) by :user:`gaborbernat`.
- Preserve CSS drop-shadow offsets during minification. (:pr:`1355`) by :user:`gaborbernat`.
- Preserve empty URL authorities during normalization. (:pr:`1356`) by :user:`gaborbernat`.
- Keep Windows drive roots when normalizing file URLs. (:pr:`1357`) by :user:`gaborbernat`.
- Preserve IDNA sigma mapping in URL hosts. (:pr:`1358`) by :user:`gaborbernat`.
- Reject URL credentials when no host is present. (:pr:`1359`) by :user:`gaborbernat`.
- Preserve letter case and percent-encode non-ASCII characters in opaque URL hosts. (:pr:`1360`) by :user:`gaborbernat`.
- Treat Windows drive letters in file URL authorities as paths. (:pr:`1361`) by :user:`gaborbernat`.
- Preserve non-ASCII port text when normalizing URLs. (:pr:`1362`) by :user:`gaborbernat`.
- Keep the root slash when trimming URL paths. (:pr:`1363`) by :user:`gaborbernat`.
- Accept long zero-padded URL ports within the valid numeric range. (:pr:`1364`) by :user:`gaborbernat`.
- Reject userinfo in file URL authorities. (:pr:`1365`) by :user:`gaborbernat`.
- Encode query-shaped URL fragments with the URL Standard fragment percent-encode set. (:pr:`1367`) by
  :user:`gaborbernat`.
- Preserve long CSS percentage offsets during minification. (:pr:`1369`) by :user:`gaborbernat`.
- Preserve long RGB channel values during CSS minification. (:pr:`1370`) by :user:`gaborbernat`.
- Keep malformed RGB comma syntax invalid during CSS minification. (:pr:`1371`) by :user:`gaborbernat`.
- Keep mixed legacy RGB syntax invalid during CSS minification. (:pr:`1372`) by :user:`gaborbernat`.
- Keep font shorthands with misplaced CSS-wide keywords invalid during minification. (:pr:`1374`) by
  :user:`gaborbernat`.
- Keep malformed font line-height values invalid during CSS minification. (:pr:`1375`) by :user:`gaborbernat`.
- Preserve quoted font-family boundaries during CSS minification. (:pr:`1376`) by :user:`gaborbernat`.
- Preserve nonbreaking and other Unicode spaces at Markdown prose edges. (:pr:`1377`) by :user:`gaborbernat`.
- Keep duplicate background attachments invalid during CSS minification. (:pr:`1380`) by :user:`gaborbernat`.
- Preserve leading U+FEFF characters in Markdown exports for CommonMark readers. (:pr:`1382`) by :user:`gaborbernat`.
- Keep invalid background size keywords after a position slash from becoming valid lengths. (:pr:`1383`) by
  :user:`gaborbernat`.
- Keep content inside a heading when a nested MathML or SVG element blocks its end tag. (:pr:`1385`) by
  :user:`gaborbernat`.
- Preserve Unicode whitespace in base URLs. (:pr:`1386`) by :user:`gaborbernat`.
- Keep whitespace in active formatting when table content moves outside the table. (:pr:`1387`) by :user:`gaborbernat`.
- Keep empty nested list items when their only content is a trailing line break. (:pr:`1388`) by :user:`gaborbernat`.
- Preserve spaces in opaque base URL paths. (:pr:`1389`) by :user:`gaborbernat`.
- Keep invalid zero-unit RGB channels invalid when minifying CSS. (:pr:`1392`) by :user:`gaborbernat`.
- Keep malformed background values stable across repeated CSS minification. (:pr:`1393`) by :user:`gaborbernat`.
- Preserve line breaks inside emphasized Markdown that needs HTML tags. (:pr:`1394`) by :user:`gaborbernat`.

.. _release-1-15-1-documentation:

Documentation
=============

- Document the email address for private vulnerability reports. (:pr:`1390`) by :user:`gaborbernat`.

.. _release-1-15-1-packaging:

Packaging
=========

- Ship third-party license notices in the ``licenses/`` directory. (:pr:`1378`) by :user:`gaborbernat`.

.. _release-1-15-0:

**********************
 v1.15.0 (2026-10-10)
**********************

.. _release-1-15-0-added:

Added
=====

- Add ``turbohtml.etree`` views for extraction code that uses ElementTree text, tail, mutation and XPath operations. The
  C adapter shares native DOM nodes and supports copying across lxml API boundaries. (:pr:`1284`) by
  :user:`gaborbernat`.

.. _release-1-15-0-fixed:

Fixed
=====

- Preserve inline CSS ``white-space`` modes in Markdown output, including inherited modes on selected subtrees. Use
  preformatted blocks for preserved spacing and embedded ``<pre>`` HTML inside table cells, headings and links.
  (:pr:`1283`) by :user:`gaborbernat`.

.. _release-1-14-1:

**********************
 v1.14.1 (2026-10-10)
**********************

.. _release-1-14-1-fixed:

Fixed
=====

- Retain Markdown fence languages across class ordering and whitespace around ``<code>``; recognize ``language-*``
  classes on ``<pre>``. (:pr:`1281`) by :user:`gaborbernat`.
- Speed up XPath ``re:test()`` and ``matches()`` filters with many alternatives or repeated patterns. (:pr:`1282`) by
  :user:`gaborbernat`.

.. _release-1-14-0:

**********************
 v1.14.0 (2026-10-09)
**********************

.. _release-1-14-0-added:

Added
=====

- The standalone IDNA fuzz target checks URL and Unicode normalization invariants. (:issue:`1010`) by
  :user:`gaborbernat`.
- Add bounded HTML grammar generation and export materialized production sweeps for corpus seeding. (:issue:`1018`) by
  :user:`gaborbernat`.
- Reduce saved HTML, CSS and JavaScript findings with language-aware deletion. (:issue:`1019`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` shortens empty static blocks, ``new X()``, ``async ()=>`` and nested
  ``if``/``else``. (:issue:`1111`) by :user:`gaborbernat`.
- CSS minification shortens escaped names and preserves their token boundaries. (:issue:`1112`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` drops non-directive constant statements and prints an empty loop body as ``;``.
  (:issue:`1113`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` drops the space next to a string in an at-rule prelude. (:pr:`1134`) by
  :user:`gaborbernat`.
- Detect URL output changes and rejection during invariant fuzzing. (:pr:`1145`) by :user:`gaborbernat`.
- Add encoding stream and decoded-text invariants to the fuzz oracles. (:pr:`1152`) by :user:`gaborbernat`.
- Add a bounded public URL-host oracle for Unicode mappings, NFC and canonical Punycode. (:pr:`1155`) by
  :user:`gaborbernat`.
- Add fixed-target and repeated link-resolution checks to the fuzz oracles. (:pr:`1159`) by :user:`gaborbernat`.
- Add fixed text and encoding checks for streaming byte parsing. (:pr:`1160`) by :user:`gaborbernat`.
- Add bounded DOM sequence and observer callback invariant checks. (:pr:`1162`) by :user:`gaborbernat`.
- Add bounded iterator edit-sequence invariant checks. (:pr:`1164`) by :user:`gaborbernat`.
- Add bounded custom-property grammar generation with independent payload checks. (:pr:`1167`) by :user:`gaborbernat`.
- Add bounded HTML grammar generation with literal sibling-tree checks. (:pr:`1168`) by :user:`gaborbernat`.
- Add bounded XML generation with literal names and decoded whitespace expectations. (:pr:`1170`) by
  :user:`gaborbernat`.
- Add bounded XML generation with literal comment and CDATA expectations. (:pr:`1172`) by :user:`gaborbernat`.
- Fuzz canonical-equivalent IDNA hosts against independent normalized URL targets. (:pr:`1176`) by :user:`gaborbernat`.
- Generate SVG integration trees with independent namespace and parent expectations. (:pr:`1177`) by
  :user:`gaborbernat`.
- Share IDNA conversion between URL normalization and the standalone harness. (:pr:`1179`) by :user:`gaborbernat`.
- Extend encoding fuzz fixtures with BOM and conflicting declarations. (:pr:`1180`) by :user:`gaborbernat`.
- Extend encoding fuzz fixtures with both content-type declaration attribute orders. (:pr:`1181`) by
  :user:`gaborbernat`.
- Add encoding fuzz fixtures for UTF-16 declarations that HTML maps to UTF-8. (:pr:`1183`) by :user:`gaborbernat`.
- Generate finite nested lists with independent expectations for each item's parent. (:pr:`1184`) by
  :user:`gaborbernat`.
- Generate finite tables with independent row group and cell parent expectations. (:pr:`1185`) by :user:`gaborbernat`.
- Add encoding fuzz fixtures for labels that decode as windows-1252. (:pr:`1186`) by :user:`gaborbernat`.
- Expand HTML corpus generation with pinned Domato tag, attribute and value alternatives, document-only tag profiles,
  and formatting and SVG integration shapes. (:pr:`1192`) by :user:`gaborbernat`.
- Check URL split/recomposition and reparse invariants through public normalization. (:pr:`1193`) by
  :user:`gaborbernat`.
- Add bounded XML structure generation with materialized corpus bytes and separate node and expansion budgets.
  (:pr:`1196`) by :user:`gaborbernat`.
- Compare inline XSLT and schema outcomes with libxml2 and libxslt, including repaired seed-tree mutations. (:pr:`1198`)
  by :user:`gaborbernat`.
- Add bounded CSS structure generation from pinned Domato and Blink tables, with distinct variable/keyframe bindings and
  independent AST budget checks. (:pr:`1201`) by :user:`gaborbernat`.
- Add bounded DOM byte programs with independent state and register-order checks. (:pr:`1203`) by :user:`gaborbernat`.
- Add bounded Markdown source and HTML grammars with independent first-conversion checks and materialized corpus bytes.
  (:pr:`1204`) by :user:`gaborbernat`.
- Add bounded encoded corpus generation with explicit codec expectations. (:pr:`1205`) by :user:`gaborbernat`.
- Admit generated XML, CSS, Markdown and encoding bytes through public fuzz consumers, and seed coverage-guided CI from
  their generation contexts. (:pr:`1207`) by :user:`gaborbernat`.
- Add a fuzz-only C build mode that poisons arena gaps and parked wrappers and checks its sanitizer at startup.
  (:pr:`1217`) by :user:`gaborbernat`.
- :class:`~turbohtml.validate.RelaxNG` reads ``include`` and ``externalRef`` files resolved against the new ``base_url``
  argument, confined to ``include_root`` when set. (:pr:`1218`) by :user:`gaborbernat`.
- Fuzz retained wrappers, nested callbacks, parser reentry, hostile argument conversions and garbage collection with
  byte programs that a native tree verifier checks after every step. (:pr:`1223`) by :user:`gaborbernat`.
- Run the IDNA, phone, JavaScript and CSS standalone fuzz harnesses under MemorySanitizer, and the DOM lifecycle
  programs in parallel threads under ThreadSanitizer. (:pr:`1244`) by :user:`gaborbernat`.
- Add an allocation-failure sweep that fails each PyMem allocation of the fuzz seeds in turn and expects MemoryError.
  (:pr:`1277`) by :user:`gaborbernat`.

.. _release-1-14-0-fixed:

Fixed
=====

- The JavaScript minifier no longer reads past the inline-``<script>`` buffer when a member access ends with an empty
  name, such as ``t.0.``. (:pr:`949`) by :user:`gaborbernat`.
- Keep :meth:`~turbohtml.Node.iter_elements` safe when ``set_text``, the ``text`` setter, ``field_value``, or
  :meth:`~turbohtml.ShadowRoot.set_inner_html` replaces the iterated children, instead of crashing. Return ``None`` from
  :meth:`~turbohtml.TreeWalker.first_child` and :meth:`~turbohtml.TreeWalker.last_child` when a ``NodeFilter`` detaches
  the walked node, instead of crashing. (:pr:`950`) by :user:`gaborbernat`.
- Reject a :class:`RELAX NG <turbohtml.validate.RelaxNG>` ``<ref>`` with no name, a reference cycle that never crosses
  an ``element``, and an ``interleave`` whose branches share an element name or both match text when the schema
  compiles, and validate an ambiguous ``choice`` in bounded memory, instead of crashing, hanging, or exhausting memory.
  (:pr:`951`) by :user:`gaborbernat`.
- Minifying CSS that contains a selector-less rule such as ``{--x:}`` no longer crashes the process. Minifying CSS with
  many same-selector rules no longer costs time and memory quadratic in the rule count; a repeat merges only with a rule
  at most 256 back. (:pr:`952`) by :user:`gaborbernat`.
- Count the XSLT built-in template rules against the 400-level nesting limit, raising ``RecursionError`` on a deeper
  source document. (:pr:`953`) by :user:`gaborbernat`.
- Parsing HTML with formatting elements nested past the 512 open-element limit no longer builds a quadratic number of
  DOM nodes. (:pr:`954`) by :user:`gaborbernat`.
- Detect duplicate attributes while parsing XML in time linear in the attribute count; an element with many attributes
  in one namespace, or a repeated attribute name, no longer stalls :func:`turbohtml.parse_xml`. (:pr:`955`) by
  :user:`gaborbernat`.
- Reject an XSD :class:`~turbohtml.validate.XMLSchema` that references an undeclared component, forms a group,
  attribute-group, or type-derivation cycle or a reference chain over 100 hops, or declares an ``xs:unique``,
  ``xs:key``, or ``xs:keyref`` identity constraint, instead of crashing or validating the document against an incomplete
  schema. (:pr:`956`) by :user:`gaborbernat`.
- Raise ``ValueError`` for an EXSLT ``str:padding`` length above 100,000 characters. (:pr:`957`) by :user:`gaborbernat`.
- Drop a disallowed CSS declaration written before ``{`` in a scrubbed ``<style>`` body, such as
  ``color:expression(...)`` or ``-moz-binding:url(...)``. (:pr:`958`) by :user:`gaborbernat`.
- Attribute URL hosts the way a browser resolves them in ``normalize_url``, ``clean_url``, ``extract_links``,
  ``resolve_links``, and the sanitizer's ``media_hosts`` allowlist: a special-scheme authority ends at a backslash, an
  IPv4 address is read in all four notations and emitted dotted-decimal, the host is percent-decoded, and an IPv6
  literal is zero-compressed. (:pr:`960`) by :user:`gaborbernat`.
- Decode byte-order-mark input through :attr:`EncodingMatch.codec <turbohtml.detect.EncodingMatch>` with U+FFFD
  replacement instead of raising :exc:`UnicodeDecodeError` on malformed bytes. (:pr:`961`) by :user:`gaborbernat`.
- Skip a JSON-LD block that nests arrays or objects more than 400 levels deep instead of raising ``RecursionError`` from
  ``Document.json_ld`` and ``Document.structured_data``. (:pr:`962`) by :user:`gaborbernat`.
- Make ``serialize(Html(xml=True))`` emit well-formed XML, dropping the characters, attribute names, and comment
  spellings XML 1.0 forbids. (:pr:`963`) by :user:`gaborbernat`.
- :func:`turbohtml.detect.detect` reports ``UTF-16LE`` for the ``FF FE 00 00`` byte-order mark, matching
  :func:`turbohtml.parse`, instead of the ``UTF-32LE`` label the parser does not produce. (:pr:`964`) by
  :user:`gaborbernat`.
- Reject ``xsl:import`` hrefs that resolve to a UNC path (``\\host\share`` or ``file:////host/share``). (:pr:`965`) by
  :user:`gaborbernat`.
- The URL extraction helpers :func:`~turbohtml.extract.normalize_url`, :func:`~turbohtml.extract.clean_url`, and
  :func:`~turbohtml.extract.extract_links` no longer take time quadratic in the length of a non-ASCII host, leave a host
  longer than 16384 code points unencoded, and keep a host carrying a code point UTS #46 disallows as Unicode rather
  than converting it to punycode. (:pr:`966`) by :user:`gaborbernat`.
- The CSS minifier no longer crashes, or merges a rule past another that sets the same property, on a declaration such
  as ``c:d[;e]`` whose ``;`` does not end it. (:pr:`972`) by :user:`gaborbernat`.
- ``sanitize`` drops a URL such as ``ftp\u00a0://host`` when ``allow_relative_urls`` is off, as the URL is relative.
  (:pr:`974`) by :user:`gaborbernat`.
- Fix undefined behavior that sanitizer builds report on empty attribute values, text nodes, and namespace names.
  (:pr:`977`) by :user:`gaborbernat`.
- An XML document with many namespace prefix declarations in scope no longer stalls :func:`turbohtml.parse_xml`.
  (:pr:`979`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` rejects two statements on one line with no separator. (:issue:`984`) by
  :user:`gaborbernat`.
- The JavaScript minifier no longer crashes on a function declaration that shares a parameter's name. (:pr:`986`) by
  :user:`gaborbernat`.
- Reject a prefixed namespace declaration with an empty value, such as ``xmlns:p=""``, in :func:`turbohtml.parse_xml`.
  (:pr:`989`) by :user:`gaborbernat`.
- The JavaScript minifier now raises ``ValueError`` for a function or class declaration without a name and for a string
  or template that ends in a backslash. (:pr:`990`) by :user:`gaborbernat`.
- The JavaScript minifier no longer revisits code it already removed. (:pr:`992`) by :user:`gaborbernat`.
- Serialize element and comment children of ``<script>``, ``<style>`` and the other raw-text elements as markup.
  (:pr:`994`) by :user:`gaborbernat`.
- ``inner_html`` of a ``frame`` with children added through the DOM now returns an empty string. (:issue:`996`) by
  :user:`gaborbernat`.
- Write the text and CDATA children of ``<script>``, ``<style>`` and the other raw-text elements unescaped in
  ``inner_html`` and ``serialize(inner=True)``. (:pr:`999`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` keeps an async function expression's name and ``*``. (:pr:`1000`) by
  :user:`gaborbernat`.
- The JavaScript minifier no longer folds a variable that a block-level function reassigns. (:pr:`1001`) by
  :user:`gaborbernat`.
- Make :func:`turbohtml.clean.sanitize` HTML output re-parse to the tree the policy judged. (:pr:`1002`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` keeps the parentheses V8 needs around a destructuring argument. (:pr:`1003`) by
  :user:`gaborbernat`.
- Folding in :func:`~turbohtml.clean.minify_js` no longer changes what a script does. (:pr:`1004`) by
  :user:`gaborbernat`.
- The CSS minifier no longer merges rules past an override hidden behind ``\(`` or ``url()``. (:pr:`1006`) by
  :user:`gaborbernat`.
- The JavaScript minifier no longer shadows a used outer binding or drops a ``var`` over a catch parameter. (:pr:`1007`)
  by :user:`gaborbernat`.
- Run independent JavaScript invariants on exact public fuzz inputs. (:issue:`1014`) by :user:`gaborbernat`.
- A trailing backslash no longer escapes the closer the CSS minifier adds at end of input. (:pr:`1022`) by
  :user:`gaborbernat`.
- The CSS minifier no longer merges rules past an override with an escaped property name. (:pr:`1023`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` accepts more valid scripts, such as ``await`` identifiers and class static blocks.
  (:pr:`1029`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` rejects ``let`` as a lexical binding name and duplicate unique parameters.
  (:pr:`1030`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps emphasis, strikethrough and code intact when read back. (:issue:`1032`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` no longer turns an invalid ``rgb()`` shape into a valid color. (:issue:`1033`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` keeps spaces that a selector or value needs. (:issue:`1034`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` no longer drops a declaration whose binding is still read. (:issue:`1035`) by
  :user:`gaborbernat`.
- A ``selectedcontent`` nested in an ``option`` or another ``selectedcontent`` stays empty instead of exhausting memory.
  (:pr:`1044`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` and the other text renderers handle any tree depth without :exc:`RecursionError`.
  (:pr:`1046`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` and the other text renderers keep rows under nested row groups. (:pr:`1047`) by
  :user:`gaborbernat`.
- The CSS minifier no longer closes the input inside an unterminated string or ``url(``. (:pr:`1048`) by
  :user:`gaborbernat`.
- The CSS minifier keeps the space that ends a hex escape in a property name. (:pr:`1049`) by :user:`gaborbernat`.
- The CSS minifier no longer splits a dimension whose unit has digits, escapes or non-ASCII. (:pr:`1050`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` drops a declaration or rule holding a string a newline cuts short. (:issue:`1051`)
  by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` no longer joins two idents in a property name. (:issue:`1052`) by
  :user:`gaborbernat`.
- Parsing many selected ``option`` elements is no longer quadratic, and nested options stay out of ``selectedcontent``.
  (:pr:`1057`) by :user:`gaborbernat`.
- XSLT transform cost no longer depends on where nodes sit in memory. (:issue:`1058`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` drops a rule whose selector holds a stray ``;`` or ``}``. (:issue:`1059`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` closes a ``(`` or ``[`` left open at the end of input. (:issue:`1060`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` no longer trims the space of a backslash-space escape. (:issue:`1061`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` drops a rule with an empty selector. (:issue:`1062`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` no longer merges a number into the next token in at-rules and ``calc()``.
  (:issue:`1063`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` no longer leaves some value and selector rewrites for a second call.
  (:issue:`1064`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` merges rules from combined same-query ``@media`` blocks in one call.
  (:issue:`1065`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` drops a ``<br>`` at the end of a block instead of leaving a blank line.
  (:issue:`1068`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` renders a ``<br>`` inside a heading as a space. (:issue:`1069`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` escapes a backtick in an image's alt text. (:issue:`1072`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps the block after an empty list item or block quote outside the container.
  (:issue:`1073`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps a list nested when a non-``li`` element wraps it inside a list item.
  (:issue:`1074`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` no longer turns a unit starting with ``e`` into an exponent. (:issue:`1077`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` and :meth:`~turbohtml.Node.to_text` cap list and quote indentation at 20 levels.
  (:pr:`1079`) by :user:`gaborbernat`.
- Selectors with ``~``, ``:has(~ ...)``, ``:has(+ ...)`` or chained descendant combinators match in linear time.
  (:pr:`1081`) by :user:`gaborbernat`.
- The CSS minifier keeps ``url()`` with a modifier in ``@import`` and ``@namespace``. (:pr:`1082`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` keeps the case of an escaped custom property name. (:pr:`1083`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` reads a leading ``let`` with no binding after it as an identifier. (:pr:`1084`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.xpath` accepts ``or``, ``and``, ``div`` and ``mod`` after a ``*`` name test. (:pr:`1085`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.convert.css_to_xpath` makes ``[att="" i]`` match only elements carrying the attribute. (:pr:`1086`)
  by :user:`gaborbernat`.
- :func:`~turbohtml.parse_xml` accepts an empty comment before the root element. (:pr:`1087`) by :user:`gaborbernat`.
- XML output from ``serialize(Html(xml=True))`` now reads back unchanged with ``parse_xml``. (:pr:`1088`) by
  :user:`gaborbernat`.
- ``source_locations=True`` no longer reports an end tag the source never wrote. (:pr:`1089`) by :user:`gaborbernat`.
- The parser no longer builds ``head`` and ``body`` inside SVG or MathML content. (:pr:`1090`) by :user:`gaborbernat`.
- A ``pre`` in a template table row no longer gains a line feed per round trip. (:pr:`1091`) by :user:`gaborbernat`.
- The parser ignores ``</body>`` and ``</html>`` when the body element is out of scope. (:pr:`1092`) by
  :user:`gaborbernat`.
- ``<selectedcontent>`` mirrors the option the spec selects. (:pr:`1093`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` flattens all nested blocks in one call. (:pr:`1094`) by :user:`gaborbernat`.
- The sanitizer keeps escaped table sections and rows in source order. (:pr:`1095`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` rejects declarations in single-statement bodies and invalid binding patterns.
  (:issue:`1108`) by :user:`gaborbernat`.
- :func:`~turbohtml.convert.css_to_xpath` makes ``[att|="" i]`` match only elements carrying the attribute.
  (:issue:`1109`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` ends a stylesheet's final statement at-rule with ``;``. (:issue:`1110`) by
  :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` keeps ``{}`` blocks in custom property values. (:issue:`1114`) by
  :user:`gaborbernat`.
- :class:`~turbohtml.Element` rejects children for ``frame``, like the other elements serialized without them.
  (:issue:`1118`) by :user:`gaborbernat`.
- ``<selectedcontent>`` mirrors the selected option when written after it or past a ``<datalist>`` option.
  (:issue:`1119`) by :user:`gaborbernat`.
- Deeply nested :meth:`~turbohtml.Node.to_markdown` output reads back in full with markdown-it's CommonMark preset.
  (:issue:`1121`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` no longer crashes on a long statement list. (:pr:`1126`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_js` rejects more invalid declarations, catch parameters and binding names.
  (:issue:`1127`) by :user:`gaborbernat`.
- :func:`~turbohtml.clean.minify_css` merges same-query ``@media`` blocks separated by a rule it drops. (:issue:`1128`)
  by :user:`gaborbernat`.
- Selectors using ``~`` run faster on long runs of sibling elements. (:pr:`1141`) by :user:`gaborbernat`.
- Preserve valid CSS declarations beside empty values and invalid box edges. (:pr:`1143`) by :user:`gaborbernat`.
- Preserve quoted attribute names and misplaced universal selectors during CSS minification. (:pr:`1144`) by
  :user:`gaborbernat`.
- Preserve invalid top-level delimiters in background-position values during CSS minification. (:pr:`1146`) by
  :user:`gaborbernat`.
- Preserve invalid whitespace around operators in CSS math functions. (:pr:`1147`) by :user:`gaborbernat`.
- Preserve trailing decimal points in CSS numeric declarations. (:pr:`1148`) by :user:`gaborbernat`.
- Reject cleaned URLs whose canonical authority loses its web-host shape. (:pr:`1149`) by :user:`gaborbernat`.
- Preserve numeric token types and fractional math wrappers in z-index values. (:pr:`1151`) by :user:`gaborbernat`.
- Preserve quoted position components in malformed background-position declarations. (:pr:`1154`) by
  :user:`gaborbernat`.
- RELAX NG rejects schemas whose root uses a foreign namespace. (:pr:`1156`) by :user:`gaborbernat`.
- Treat RELAX NG values without an explicit type as tokens. (:pr:`1161`) by :user:`gaborbernat`.
- Preserve separators between stray CSS text and following nested rules. (:pr:`1163`) by :user:`gaborbernat`.
- Enforce RELAX NG data-pattern exclusions. (:pr:`1165`) by :user:`gaborbernat`.
- Keep invalid background size and repeat pairs invalid. (:pr:`1166`) by :user:`gaborbernat`.
- Keep trailing auto after unresolved background size functions. (:pr:`1169`) by :user:`gaborbernat`.
- Accept empty element content for RELAX NG empty string patterns. (:pr:`1171`) by :user:`gaborbernat`.
- Keep repeated box shorthand components when functions remain unresolved. (:pr:`1173`) by :user:`gaborbernat`.
- Enforce numeric range bounds in RELAX NG datatype validation. (:pr:`1174`) by :user:`gaborbernat`.
- Normalize literal file URL path backslashes and empty root paths. (:pr:`1175`) by :user:`gaborbernat`.
- Preserve namespace constraints when minifying universal selectors inside functions. (:pr:`1178`) by
  :user:`gaborbernat`.
- Preserve background-position values that contain unresolved functions. (:pr:`1182`) by :user:`gaborbernat`.
- Preserve font shorthand components around unresolved functions during CSS minification. (:pr:`1187`) by
  :user:`gaborbernat`.
- Reject documented API errors from Atheris-generated corpora. (:pr:`1190`) by :user:`gaborbernat`.
- Reject unresolved XSD built-in type names and global elements without names. (:pr:`1191`) by :user:`gaborbernat`.
- Reject forbidden characters after URL host decoding and IDNA mapping. (:pr:`1193`) by :user:`gaborbernat`.
- Exercise qualified public APIs through checked Atheris consumers. (:pr:`1197`) by :user:`gaborbernat`.
- Reject undefined RELAX NG references and ignore foreign annotation subtrees during compilation. (:pr:`1198`) by
  :user:`gaborbernat`.
- Reject RELAX NG include and externalRef patterns without href attributes, including unused definitions. (:pr:`1199`)
  by :user:`gaborbernat`.
- Keep generated corpus bytes in separate executable target directories with their production metadata. (:pr:`1200`) by
  :user:`gaborbernat`.
- The Markdown conversion check accepts HTML shapes CommonMark cannot write and rejects list and table content outside
  its HTML content model. (:pr:`1208`) by :user:`gaborbernat`.
- ``to_markdown`` writes an empty ``<blockquote>`` as ``>`` and an empty ``<pre>`` as a fence without a blank line.
  (:pr:`1209`) by :user:`gaborbernat`.
- ``to_markdown`` writes a leading ``<br>`` and each ``<br>`` of a consecutive run as a hard line break. (:pr:`1210`) by
  :user:`gaborbernat`.
- The Markdown conversion check treats every HTML block as a paragraph boundary and wraps quote and list item text in
  paragraphs. (:pr:`1211`) by :user:`gaborbernat`.
- ``to_markdown`` keeps a link with an empty ``href`` and writes an empty link or image destination as ``<>``.
  (:pr:`1212`) by :user:`gaborbernat`.
- ``to_markdown`` writes a line break inside inline code as a space so the next line cannot open a block. (:pr:`1213`)
  by :user:`gaborbernat`.
- ``to_markdown`` keeps block content inside a heading on the heading line and reads a block edge in link text or a
  heading as a space. (:pr:`1214`) by :user:`gaborbernat`.
- ``to_markdown`` closes and reopens emphasis around a block inside it and starts a new paragraph for inline content
  after that block. (:pr:`1215`) by :user:`gaborbernat`.
- ``to_markdown`` separates a list item's text from a paragraph or block before it with a blank line. (:pr:`1216`) by
  :user:`gaborbernat`.
- The Markdown conversion check reads the parse tree that ``to_markdown`` converts. (:pr:`1221`) by :user:`gaborbernat`.
- ``Element.css_path`` no longer hangs on a detached element whose id the document lacks, a node filter that steps its
  own traverser raises instead of corrupting the outer step, and ``MutationObserver.observe``, ``TreeWalker``,
  ``NodeIterator``, ``append`` and ``extend`` keep a node and its tree together when a callback or another thread moves
  it. (:pr:`1222`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Element.css_path` no longer anchors a detached element on an attached element's id. (:pr:`1227`) by
  :user:`gaborbernat`.
- A :class:`~turbohtml.NodeIterator` now follows removals made by ``normalize()``, ``Range`` methods and query edits.
  (:pr:`1228`) by :user:`gaborbernat`.
- Inserting or wrapping with nodes from another tree no longer races a concurrent move of the target. (:pr:`1229`) by
  :user:`gaborbernat`.
- :class:`~turbohtml.Range` and :class:`~turbohtml.StaticRange` now read a moving container together with its tree.
  (:pr:`1230`) by :user:`gaborbernat`.
- :class:`~turbohtml.Range` methods now read a moving node argument together with its tree. (:pr:`1231`) by
  :user:`gaborbernat`.
- Raise ``MemoryError`` when a CSS selector query fails to allocate memory. (:pr:`1233`) by :user:`gaborbernat`.
- ``to_markdown`` drops tabs and line breaks from link and image destinations. (:pr:`1237`) by :user:`gaborbernat`.
- ``to_markdown`` keeps the spaces at both ends of inline code. (:pr:`1238`) by :user:`gaborbernat`.
- ``to_markdown`` applies emphasis around a table to every cell. (:pr:`1241`) by :user:`gaborbernat`.
- Raise MemoryError when an allocation fails while minifying CSS or a style attribute, instead of returning truncated
  output or crashing. (:pr:`1242`) by :user:`gaborbernat`.
- ``to_markdown`` keeps a ``<br>`` and a block edge inside ``<pre>`` as line breaks of the code block. (:pr:`1245`) by
  :user:`gaborbernat`.
- :class:`~turbohtml.cssom.StyleSheet` and :class:`~turbohtml.cssom.StyleDeclaration` keep ``{}`` blocks in custom
  property values. (:pr:`1246`) by :user:`gaborbernat`.
- :class:`~turbohtml.cssom.StyleSheet` and :class:`~turbohtml.cssom.StyleDeclaration` read a backslash-escaped delimiter
  as part of a name. (:pr:`1246`) by :user:`gaborbernat`.
- Raise ``MemoryError`` when ``to_markdown`` fails to allocate memory inside a table cell, a nested list or quote, or a
  converter. (:pr:`1247`) by :user:`gaborbernat`.
- Write a link destination that holds an ASCII control character in the ``<...>`` form, the only form CommonMark reads
  it in. (:pr:`1248`) by :user:`gaborbernat`.
- ``to_markdown`` closes emphasis before a block quote inside it and reopens it in the quote. (:pr:`1249`) by
  :user:`gaborbernat`.
- Skip ``<title>``, ``<datalist>``, ``<noembed>``, ``<noframes>`` and ``<rp>`` in ``to_markdown`` and ``to_text``, which
  browsers do not render. (:pr:`1251`) by :user:`gaborbernat`.
- Raise ``MemoryError`` when parsing or rewriting HTML fails to allocate memory. (:pr:`1252`) by :user:`gaborbernat`.
- Raise MemoryError when an allocation fails while minifying JavaScript, instead of crashing or returning unmangled
  output. (:pr:`1253`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Element.extend` no longer links a node twice when another thread links its imported copy first.
  (:pr:`1254`) by :user:`gaborbernat`.
- :class:`~turbohtml.cssom.StyleSheet` and :class:`~turbohtml.cssom.StyleDeclaration` no longer read an escaped slash as
  the start of a comment. (:pr:`1255`) by :user:`gaborbernat`.
- ``to_markdown`` escapes a ``&`` that starts a character reference finished by the next text node. (:pr:`1256`) by
  :user:`gaborbernat`.
- ``to_markdown`` escapes emphasis, tag, reference and line-break characters in image alt text. (:pr:`1258`) by
  :user:`gaborbernat`.
- ``to_markdown`` writes line breaks in link and image titles as character references and escapes a ``&`` that starts
  one. (:pr:`1259`) by :user:`gaborbernat`.
- Skip ``<template>`` content in ``to_markdown`` and ``to_text``, which browsers do not render. (:pr:`1260`) by
  :user:`gaborbernat`.
- ``to_markdown`` leaves out a table row that has no cells. (:pr:`1261`) by :user:`gaborbernat`.
- Raise ``MemoryError`` when building, copying or sanitizing elements fails to allocate memory. (:pr:`1262`) by
  :user:`gaborbernat`.
- ``to_markdown`` keeps a list separate from one before it when only an empty block stands between them. (:pr:`1263`) by
  :user:`gaborbernat`.
- ``to_markdown`` writes emphasis as an HTML tag where its delimiters would merge or could not open or close.
  (:pr:`1264`) by :user:`gaborbernat`.
- ``xsl:number`` now inserts the string value of a ``value`` that is NaN, infinite or below 0.5, and formats a ``value``
  of 2^63 or more as its exact integer. (:pr:`1265`) by :user:`gaborbernat`.
- ``to_markdown`` places a nested list or an item's first block on its own line where CommonMark reads it back.
  (:pr:`1266`) by :user:`gaborbernat`.
- ``to_markdown`` drops a ``<br>`` that nothing visible follows and keeps one after an inner block in the next block.
  (:pr:`1267`) by :user:`gaborbernat`.
- ``to_markdown`` flattens a block inside a table cell and writes a ``<pre>`` on a single line as a code span.
  (:pr:`1268`) by :user:`gaborbernat`.
- ``to_markdown`` makes a list item loose when it holds two paragraphs or text after a nested block. (:pr:`1269`) by
  :user:`gaborbernat`.
- ``Linker.linkify`` and ``Linker.linkify_node`` raise ``MemoryError`` when an allocation fails, instead of
  ``SystemError``. (:pr:`1273`) by :user:`gaborbernat`.

.. _release-1-13-1:

**********************
 v1.13.1 (2026-10-01)
**********************

.. _release-1-13-1-fixed:

Fixed
=====

- Raise ``MemoryError`` for an EXSLT ``str:padding`` length above ``sys.maxsize // 4`` characters instead of writing
  past a small buffer. (:pr:`933`) by :user:`gaborbernat`.
- Split sanitized CSS declarations where a browser does, reading a backslash outside strings as an escape and an
  unquoted ``url(...)`` as one token, and drop a declaration whose string a newline ends (GHSA-9x48-74fj-x342).
  (:pr:`934`) by :user:`gaborbernat`.
- Raise ``ValueError`` on a circular ``xsl:attribute-set`` and ``RecursionError`` past 400 levels of
  ``use-attribute-sets`` and template nesting instead of crashing, and apply a shared attribute set once per element.
  (:pr:`935`) by :user:`gaborbernat`.
- Keep XSLT comment and processing-instruction text inside its node, and raise ``ValueError`` when the html method would
  write ``>`` inside a processing instruction. (:pr:`936`) by :user:`gaborbernat`.
- Leave out an XSLT element, attribute or processing instruction whose computed name is invalid, keeping an element's
  content, instead of writing the name as markup. (:pr:`937`) by :user:`gaborbernat`.
- Raise ``ValueError`` in :func:`~turbohtml.rewrite.rewrite` when ``set_attribute`` gets a name, or a comment's
  ``set_text`` gets text, that would inject markup. (:pr:`938`) by :user:`gaborbernat`.
- Keep ``<`` and ``/`` apart when minifying CSS, and return a stylesheet unchanged when its minified form would spell a
  ``</style`` its source did not (GHSA-wh2c-9vrv-w597). (:pr:`939`) by :user:`gaborbernat`.
- Cap the CSS minifier at 100 nesting levels, dropping a deeper block and copying a deeper function argument through
  unchanged, instead of overflowing the C stack. (:pr:`940`) by :user:`gaborbernat`.
- Escape ``"`` as ``&quot;`` in attribute values under ``Formatter.MINIMAL``. (:pr:`941`) by :user:`gaborbernat`.
- Escape ``<`` and ``>`` in attribute values under every formatter and in the start tags
  :func:`~turbohtml.rewrite.rewrite` writes for edited elements. (:pr:`942`) by :user:`gaborbernat`.
- Stop :func:`~turbohtml.clean.minify_js` from creating a ``</script`` or ``<!--`` the source did not spell, and emit an
  inline script verbatim when its minified form still holds either sequence. (:pr:`943`) by :user:`gaborbernat`.
- Raise :exc:`RuntimeError` from a :meth:`~turbohtml.Node.serialize_iter` stream after a tree edit such as ``extract``
  or ``clear``, instead of crashing or streaming a cut document. (:pr:`944`) by :user:`gaborbernat`.
- Space apart the sequences that close DOM-built leaf data: a leading ``>`` or ``->`` in a comment outside canonical
  XML, ``--`` before ``>`` or ``!>`` in an HTML comment, a ``-`` before another ``-`` or at the end in an XML or
  canonical comment, and ``?>`` in XML instruction data, and split XML CDATA at ``]]>`` (GHSA-7vrw-9mvp-2x7j).
  (:pr:`945`) by :user:`gaborbernat`.
- Match unsafe names and the per-name policy options in any ASCII case when sanitizing :func:`~turbohtml.parse_xml`
  trees, and replace an attribute spelled in another case when writing one (GHSA-pjrh-5m66-3wwf). (:pr:`946`) by
  :user:`gaborbernat`.
- Stop ``re:test``, ``re:replace``, ``matches`` and ``replace`` from hanging on patterns such as ``(a+)+$``; oversized
  patterns and runaway back-references raise ``ValueError``. (:pr:`947`) by :user:`gaborbernat`.
- Raise ``ValueError`` for a schema pattern nested deeper than 250 groups, needing more than 2,000,000 automaton states,
  or holding a ``{n,m}`` quantifier with ``n`` above ``m``, and match long alternations without exhausting the stack.
  (:pr:`948`) by :user:`gaborbernat`.

.. _release-1-13-0:

**********************
 v1.13.0 (2026-09-30)
**********************

.. _release-1-13-0-added:

Added
=====

- Add :func:`turbohtml.transform.strparam` to pass text as an XSLT parameter without hand-quoting it. (:pr:`928`) by
  :user:`gaborbernat`.

.. _release-1-13-0-fixed:

Fixed
=====

- Reject disallowed URL schemes hidden behind character references in the bleach shim. (:pr:`919`) by
  :user:`gaborbernat`.
- Check ``<meta http-equiv="refresh">`` redirect URLs against ``url_schemes``. (:pr:`920`) by :user:`gaborbernat`.
- Serialize a CDATA section or processing instruction holding ``>`` as HTML without turning its text into markup.
  (:pr:`921`) by :user:`gaborbernat`.
- Refuse an ``xsl:import`` of a FIFO, device or directory with ``ValueError`` instead of hanging or exhausting memory.
  (:pr:`922`) by :user:`gaborbernat`.
- Stop the JavaScript minifier from turning a string it folded or moved into a ``"use strict"`` directive. (:pr:`923`)
  by :user:`gaborbernat`.
- Stop the CSS minifier from gluing two tokens into one when it drops a comment or space between them. (:pr:`924`) by
  :user:`gaborbernat`.
- Write text into ``script``, ``style`` and other raw-text elements unescaped in :func:`~turbohtml.rewrite.rewrite`.
  (:pr:`925`) by :user:`gaborbernat`.
- Accept ``>`` and ``]`` inside the quoted parts of an XML ``<!DOCTYPE>`` in :func:`~turbohtml.parse_xml`. (:pr:`926`)
  by :user:`gaborbernat`.
- Keep headings and links in wrapped list items parseable as Markdown. (:pr:`929`) by :user:`gaborbernat`.
- Preserve list markers in Markdown table cells and word boundaries in code with block descendants. (:pr:`930`) by
  :user:`gaborbernat`.

.. _release-1-13-0-documentation:

Documentation
=============

- Warn that builder text inside raw-text elements is written unescaped and that feed fields come back unsanitized.
  (:pr:`927`) by :user:`gaborbernat`.

.. _release-1-12-0:

**********************
 v1.12.0 (2026-09-29)
**********************

.. _release-1-12-0-added:

Added
=====

- Use :meth:`~turbohtml.Node.iter_elements` for lazy, tag-filtered traversal of large trees. The iterator keeps its next
  match across edits and follows the tree that then contains it. (:pr:`915`) by :user:`gaborbernat`.

.. _release-1-11-0:

**********************
 v1.11.0 (2026-09-29)
**********************

.. _release-1-11-0-added:

Added
=====

- Add ``Markdown.Escaping(mode="none")``, which leaves prose as written in :meth:`~turbohtml.Node.to_markdown` apart
  from the ``asterisks`` and ``underscores`` choices and a ``|`` inside a table cell. (:issue:`874`) by
  :user:`gaborbernat`.
- Assigning :attr:`Element.tag <turbohtml.Element.tag>` renames the element in place, keeping its namespace, attributes,
  children and position. (:issue:`883`) by :user:`gaborbernat`.
- Add :func:`turbohtml.migration.bleach.attribute_policy` for retaining bleach attribute rules with native CSS settings.
  Preserve callable precedence, source values before safety checks, and changes to rule mappings. Treat ``*`` as an
  attribute name. (:pr:`895`) by :user:`gaborbernat`.
- Add ``Policy.attribute_predicate`` to inspect attributes before allowlist and safety checks. (:pr:`901`) by
  :user:`gaborbernat`.

.. _release-1-11-0-fixed:

Fixed
=====

- :meth:`~turbohtml.Node.to_markdown` keeps a list's content that is not an ``<li>``: text or a block before the first
  item renders on its own, one after an item continues it, and items wrapped in another element keep their markers.
  (:issue:`864`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps a table's ``<caption>``, rendering it as a paragraph above the pipe table
  and the stripped table text. (:issue:`865`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` ends each pipe-table row at its closing ``|`` with no trailing space, and a cell
  that holds a block no longer starts with two spaces. (:issue:`866`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps two adjacent lists of the same kind apart: the second switches its bullet or
  ordered delimiter, since CommonMark joins items that share one into a single list. (:issue:`867`) by
  :user:`gaborbernat`.
- :meth:`~turbohtml.Node.to_markdown` keeps whitespace at the edges of a link or a converted inline element outside its
  output, so ``x<a href="h"> t </a>y`` renders ``x [t](h) y`` where the leading space used to vanish. (:issue:`868`) by
  :user:`gaborbernat`.
- An absolute XPath or ``id()`` evaluated on a node outside any document, such as an element built with ``Element(...)``
  or held by a ``DocumentFragment``, now starts at the root of that node's tree instead of crashing the interpreter.
  (:issue:`876`) by :user:`gaborbernat`.
- ``hash()`` on a node no longer slows down as its tree takes in nodes from other trees: the hashes those nodes carried
  over now sit in a hash table instead of a list scanned on every call. (:issue:`878`) by :user:`gaborbernat`.
- Negative child indexes on PyPy 8.0 no longer get the sequence length added twice, so ``node[-len(node) - 1]`` raises
  :class:`IndexError` again instead of returning a child. (:pr:`879`) by :user:`gaborbernat`.
- Setting an attribute accepts every name the DOM Standard allows, including a quote, ``<`` or a control character the
  parser keeps from markup; only ASCII whitespace, U+0000, ``/``, ``=`` and ``>`` are rejected. (:issue:`881`) by
  :user:`gaborbernat`.
- An XPath descendant step without a predicate, such as the second step of ``.//div//a``, no longer runs in quadratic
  time when its context nodes nest inside one another. (:issue:`885`) by :user:`gaborbernat`.
- Moving a subtree between trees preserves references to its descendants and their attribute views. Aliases of the moved
  node retain their identity and hashes. (:issue:`887`) by :user:`gaborbernat`.
- Source installs on Windows activate MSVC even when MinGW is on ``PATH``. This prevents ARM64 builds from selecting an
  x64 compiler and failing to link Python. (:issue:`888`) by :user:`gaborbernat`.
- Predicate-free XPath descendant steps skip nested contexts during traversal. Deep trees no longer require a separate
  ancestor walk for each context. (:issue:`890`) by :user:`gaborbernat`.
- Reduce Markdown conversion overhead by inlining child dispatch and skipping converter calls without configured
  converters. (:issue:`893`) by :user:`gaborbernat`.
- Render ``kbd`` and ``samp`` as Markdown code spans with safe backtick fences. Omit empty inline code spans.
  (:pr:`896`) by :user:`gaborbernat`.
- Speed up XPath ``re:test()`` and ``matches()`` predicates by reusing compiled regular expressions. (:pr:`897`) by
  :user:`gaborbernat`.
- Reuse parent styles and CSS sibling positions across computed-style calls and reverse traversal. (:pr:`898`) by
  :user:`gaborbernat`.
- Reject unmatched brackets in URL authorities during sanitization, including rewritten and forced attributes. Preserve
  bracketed hostnames and brackets outside the authority. (:pr:`899`) by :user:`gaborbernat`.
- Keep cloned element attributes independent during DOM edits and sanitization. (:pr:`900`) by :user:`gaborbernat`.
- Fix XSLT transforms of standalone and detached nodes, including document fragments. Keep source trees alive across
  callbacks. (:pr:`902`) by :user:`gaborbernat`.
- Reuse compiled stylesheet text to reduce XSLT allocations. (:pr:`904`) by :user:`gaborbernat`.
- Honor form ownership and tree boundaries when setting a radio input's ``checked`` state. (:pr:`905`) by
  :user:`gaborbernat`.
- Reduce query ordering costs for large sets of sibling roots. (:pr:`906`) by :user:`gaborbernat`.
- Reduce parent query costs for nodes without siblings. (:pr:`907`) by :user:`gaborbernat`.
- Avoid repeated attribute-name length calculations during XSLT execution. (:pr:`908`) by :user:`gaborbernat`.
- Retain attribute predicates when callbacks clear the ``attrs`` mapping during ``find()`` or ``find_all()``.
  (:pr:`910`) by :user:`gaborbernat`.
- Count default XSLT numbers by expanded name and processing-instruction target. (:pr:`911`) by :user:`gaborbernat`.

.. _release-1-10-0:

**********************
 v1.10.0 (2026-09-24)
**********************

.. _release-1-10-0-added:

Added
=====

- Add ``DocumentFragment``: ``Range.extract_contents`` and ``Range.clone_contents`` return one, and every insertion
  method moves a fragment's children into place and leaves it empty, as the DOM insert algorithm does. (:pr:`857`) by
  :user:`gaborbernat`.

.. _release-1-10-0-fixed:

Fixed
=====

- Stop :func:`~turbohtml.clean.sanitize` escape mode from rendering a start tag the source never wrote: the ``tbody`` a
  bare ``<table><tr>`` implies, a formatting element the parser clones, or the skeleton of an empty document.
  (:pr:`807`) by :user:`gaborbernat`.
- Keep the end tag of an element built with :mod:`turbohtml.build` when :func:`~turbohtml.clean.sanitize_node` escapes
  it, so ``<span>x</span>y`` no longer escapes as ``&lt;span&gt;xy``. (:pr:`808`) by :user:`gaborbernat`.
- Match elements named like HTML tags (``title``, ``p``, ``div``) with CSS selectors on a :func:`~turbohtml.parse_xml`
  tree, so ``select("title")`` from the document and combinators such as ``p > x`` find them. (:pr:`809`) by
  :user:`gaborbernat`.
- :class:`turbohtml.IncrementalParser` with ``source_locations=True`` reports the same absolute offsets as
  :func:`turbohtml.parse` when a tag spans two feeds, and ``to_source()`` on its document no longer reads freed memory.
  (:pr:`810`) by :user:`gaborbernat`.
- Stop :func:`~turbohtml.clean.sanitize` from leaving a kept HTML element such as ``<style>`` directly under ``<svg>``
  or ``<math>`` when it escapes the ``desc``, ``title``, ``foreignObject``, or MathML text element that held it.
  (:pr:`811`) by :user:`gaborbernat`.
- :class:`turbohtml.Tokenizer` with ``capture_source=True`` reports the full source of a tag split across two ``feed()``
  calls, where it used to truncate it or raise ``ValueError``. (:pr:`812`) by :user:`gaborbernat`.
- ``minify_css`` keeps the zero units the ``flex`` shorthand needs: ``flex:0px`` and ``flex:1 1 0px`` no longer change
  grow or basis, and ``flex-basis:0%`` no longer becomes ``flex-basis:0``. (:pr:`813`) by :user:`gaborbernat`.
- ``minify_css`` keeps zero units inside ``round()``, ``abs()``, ``hypot()``, ``mod()``, ``rem()`` and the other CSS
  Values 4 math functions, where ``round(0px,1px)`` used to become the invalid ``round(0,1px)``. (:pr:`814`) by
  :user:`gaborbernat`.
- Make :func:`~turbohtml.clean.sanitize` keep HTML content under MathML ``annotation-xml`` only while the output still
  carries an ``encoding`` of ``text/html`` or ``application/xhtml+xml``. (:pr:`815`) by :user:`gaborbernat`.
- :class:`turbohtml.IncrementalParser` honors a byte-order mark at the start of bytes input: the mark picks the encoding
  over the ``encoding`` argument and is stripped, as :func:`turbohtml.parse` does. (:pr:`816`) by :user:`gaborbernat`.
- Stop :func:`~turbohtml.clean.sanitize` from keeping an HTML ``mglyph`` or ``malignmark`` under a MathML ``mi``,
  ``mo``, ``mn``, ``ms``, or ``mtext``, where a reparse turns it and its children into MathML. (:pr:`817`) by
  :user:`gaborbernat`.
- A ``colgroup`` fragment or a template holding a ``<col>`` keeps the whitespace that follows ignored text, so
  ``parse_fragment("a b\nc", "colgroup")`` yields ``" \n"`` instead of an empty fragment. (:pr:`818`) by
  :user:`gaborbernat`.
- ``Range`` operations raise ``IndexError`` or ``ValueError`` when a tree edit left a boundary past the end of its text,
  in another tree, or after the end, instead of reading out of bounds or crashing. (:pr:`819`) by :user:`gaborbernat`.
- ``node.wrap(node)`` raises ``ValueError`` instead of making the node its own parent and looping. (:pr:`820`) by
  :user:`gaborbernat`.
- :func:`turbohtml.parse_fragment` keeps the SVG mixed case on its root, so an ``"svg foreignObject"`` context returns a
  ``foreignObject`` element instead of ``foreignobject``. (:pr:`821`) by :user:`gaborbernat`.
- Make :func:`~turbohtml.clean.sanitize_node` and ``transform_tags`` scrub every text run of a kept ``<style>``, drop
  its element children, and escape a ``</style`` in its body so the stylesheet cannot close the element early.
  (:pr:`822`) by :user:`gaborbernat`.
- Appending a shadow host into its own shadow tree raises ``ValueError`` instead of creating a cycle that made
  ``assigned_nodes(flatten=True)`` loop forever. (:pr:`823`) by :user:`gaborbernat`.
- Make :func:`~turbohtml.clean.sanitize` and the bleach ``clean`` shim drop ``javascript:`` URLs even when
  ``url_schemes`` or ``protocols`` lists ``javascript``, as the safety baseline documents. (:pr:`824`) by
  :user:`gaborbernat`.
- ``minify_js`` keeps ``(0,o.f)()``, ``(1&&o.f)()`` and similar value callees, tags and ``delete``/``typeof`` operands
  as ``(0,o.f)`` instead of unwrapping them to ``o.f``, which changed ``this``, deleted properties and turned indirect
  ``eval`` direct. (:pr:`825`) by :user:`gaborbernat`.
- Make ``strip_template_markers`` in :func:`~turbohtml.clean.sanitize` catch a marker whose halves end up adjacent once
  a comment or disallowed element between them is removed, stripped, or escaped, and markers inside an escaped tag.
  (:pr:`826`) by :user:`gaborbernat`.
- Make :func:`~turbohtml.clean.linkify` leave the text of ``xmp``, ``iframe``, ``noembed``, ``noframes``, ``plaintext``,
  ``textarea``, ``title``, and scripting-parsed ``noscript`` untouched instead of dropping or nesting link text there.
  (:pr:`827`) by :user:`gaborbernat`.
- Stop :func:`~turbohtml.clean.sanitize` from appending another ``;}`` on every pass to a ``<style>`` body that ends
  inside an unterminated string or comment; the trailing declaration is now dropped. (:pr:`828`) by :user:`gaborbernat`.
- ``minify_js`` keeps a function declared in a block, and the binding its name reaches outside the block, when mangling:
  Annex B makes the function visible after the block, so dropping or inlining it broke ``typeof g`` and calls there.
  (:pr:`829`) by :user:`gaborbernat`.
- ``minify_js`` keeps assignments to parameters in functions that read ``arguments``, which mirrors each parameter in
  sloppy code; ``function(a){a=2;return arguments[0]}`` used to lose the ``a=2``. (:pr:`830`) by :user:`gaborbernat`.
- ``minify_js`` accepts a raw U+2028 LINE SEPARATOR or U+2029 PARAGRAPH SEPARATOR inside a string literal, legal since
  ES2019, instead of raising a lexical error. (:pr:`831`) by :user:`gaborbernat`.
- ``wrap``, ``wrap_siblings``, ``insert_before``, ``insert_after``, ``replace_with``, ``unwrap`` and
  ``Range.insert_node`` no longer corrupt the tree or crash on the free-threaded build when another thread edits it
  while a node moves in from another tree. (:pr:`832`) by :user:`gaborbernat`.
- ``minify_js`` and the HTML minifier read ``<!--`` and a line-leading ``-->`` as line comments in classic scripts, as
  Annex B requires; ``<script type=module>`` keeps them as operators. (:pr:`833`) by :user:`gaborbernat`.
- ``Element`` and ``E`` keep the first of several attribute keys that differ only in ASCII case, matching the parser,
  instead of storing the attribute twice. (:pr:`834`) by :user:`gaborbernat`.
- ``Range.surround_contents`` raises ``ValueError`` for a wrapper that is not an element, such as a ``Text`` node,
  instead of silently dropping the range contents. (:pr:`835`) by :user:`gaborbernat`.
- ``minify_js`` output is a fixed point again when a binding named ``undefined`` exists: reads that reach the global
  ``undefined`` fold to ``void 0`` on the first pass instead of the second. (:pr:`836`) by :user:`gaborbernat`.
- ``NodeIterator`` follows the DOM pre-remove steps: removing an ancestor of its current node, even from inside the
  filter, moves the iterator out of the removed subtree so iteration continues with the remaining nodes. (:pr:`837`) by
  :user:`gaborbernat`.
- XPath predicates and steps on an attribute now use the attribute as the context node: ``//@n[. > 5]`` compares the
  attribute value and ``//@n/..`` returns the owner element. (:pr:`838`) by :user:`gaborbernat`.
- Parse well-formed feeds in ``turbohtml.extract.feed()`` as XML, so CDATA summaries and content keep their markup, a
  channel ``<image>`` no longer overrides the feed title and link, and ``parse_xml(...).feed()`` reads RSS ``<link>``
  text. (:pr:`839`) by :user:`gaborbernat`.
- ``Element.attrs`` implements the full ``MutableMapping`` interface: ``update``, ``pop``, ``popitem``, ``setdefault``,
  ``clear``, ``copy``, equality with any mapping, and ``|`` / ``|=``. (:pr:`840`) by :user:`gaborbernat`.
- XPath name tests match SVG and MathML elements by their exact spelling: ``//foreignObject`` finds the SVG element and
  ``//foreignobject`` no longer does. (:pr:`841`) by :user:`gaborbernat`.
- ``to_markdown()`` escapes text a CommonMark reader would parse as markup: list-item line starts such as ``1.``, ``~``,
  ``<`` and ``&`` before markup, a heading's trailing ``#``, and unbalanced parentheses in link destinations.
  (:pr:`842`) by :user:`gaborbernat`.
- Nodes adopted between ``parse_xml`` and HTML trees take the destination tree's naming and raw-text rules, and
  ``set_inner_html`` / ``insert_adjacent_html`` on an XML element use the XML fragment parser. (:pr:`843`) by
  :user:`gaborbernat`.
- Apply each input type's value sanitization in ``Element.form_data()`` (newlines stripped, ``url``/``email`` trimmed,
  invalid ``number`` and date values emptied, ``range`` clamped), normalize textarea line breaks, and skip controls
  inside ``<datalist>``. (:pr:`844`) by :user:`gaborbernat`.
- Stop a ``rowspan`` at the end of its ``<thead>``/``<tbody>``/``<tfoot>`` in ``Element.rows()``, ``records()``, and
  ``Node.tables()``, and return ``<tfoot>`` rows last, as the WHATWG table model does. (:pr:`845`) by
  :user:`gaborbernat`.
- Type ``Node.xpath()``, ``xpath_one()``, ``xpath_iter()``, and ``XPath.__call__`` with the full result union: numbers,
  booleans, and strings from scalar expressions, and any node kind in a node-set. (:pr:`846`) by :user:`gaborbernat`.
- List a microdata value once per property name when an ``itemprop`` attribute repeats a name, as in ``itemprop="a a"``.
  (:pr:`847`) by :user:`gaborbernat`.
- Skip a JSON-LD block that uses the non-JSON ``NaN``, ``Infinity``, or ``-Infinity`` literals in
  ``Document.json_ld()``, as the docs promise for invalid JSON, instead of returning ``nan`` or ``inf``. (:pr:`848`) by
  :user:`gaborbernat`.
- XPath ``round()`` no longer rounds up the largest doubles below a half or integers past 2^52, and returns negative
  zero for arguments in ``[-0.5, 0)``; ``substring()`` positions round the same way. (:pr:`849`) by :user:`gaborbernat`.
- Pickling a ``Document``, fragment, or ``ShadowRoot`` rebuilds its structure instead of reparsing serialized markup:
  doctype identifiers, quirks mode, adjacent text, template contents, and foreign-element case survive, and elements
  holding a ``<template>`` pickle again. (:pr:`850`) by :user:`gaborbernat`.
- Stop ``Html(layout=Indent())`` from adding whitespace inside inline content, which changed the rendered text
  (``<p>a<b>b</b>c</p>`` reparsed as "a b c"); it now breaks lines only between block-level elements. (:pr:`851`) by
  :user:`gaborbernat`.
- XPath ``lang()`` and CSS ``:lang()`` honor ``xml:lang``: an XML tree reads it, and on an HTML tree it overrides
  ``lang`` on SVG and MathML elements. ``//@xml:lang`` now matches those attributes. (:pr:`852`) by :user:`gaborbernat`.
- Node insertion methods and ``Range.insert_node`` raise ``ValueError`` instead of putting a doctype outside a
  ``Document``, or a second doctype, a second root element, or a ``Text`` node directly into a ``Document``. (:pr:`853`)
  by :user:`gaborbernat`.
- Compare attribute values exactly on a :func:`~turbohtml.parse_xml` tree: ``[type=checkbox]`` no longer matches
  ``type="CheckBox"``, since the HTML case-insensitive value list applies to HTML documents only. (:pr:`854`) by
  :user:`gaborbernat`.
- Minify keeps the ``</p>``, ``</li>`` or ``</dd>`` of the last child of a phrasing parent such as ``<span>`` or
  ``<label>``, whose end tag does not close it on reparse. (:pr:`855`) by :user:`gaborbernat`.
- XPath number literals and ``number()`` convert decimals to the nearest double, so ``0.49999999999999994 < 0.5`` holds
  and ``number(string(x))`` round-trips. (:pr:`856`) by :user:`gaborbernat`.
- Inserting a range's contents or a ``ShadowRoot`` no longer links the fragment node itself into the tree; its children
  move into place and a shadow root stays attached to its host. (:pr:`857`) by :user:`gaborbernat`.
- Minify keeps the doctype's public and system identifiers and a ``</p>`` before a ``<table>`` in quirks mode, so the
  output reparses in the same document mode and to the same tree. (:pr:`858`) by :user:`gaborbernat`.
- Minify writes no ``</plaintext>`` and no end tag after a ``<plaintext>`` element, which the parser would read back as
  text, so minifying such a page is idempotent. (:pr:`859`) by :user:`gaborbernat`.
- ``Formatter.NAMED_ENTITIES`` writes ``&lang;`` and ``&rang;`` for U+27E8 and U+27E9, their HTML5 meaning, and keeps
  U+2329 and U+232A literal, so the output reparses to the same text. (:pr:`860`) by :user:`gaborbernat`.

.. _release-1-9-0:

*********************
 v1.9.0 (2026-09-14)
*********************

.. _release-1-9-0-added:

Added
=====

- Add native DOM whitespace collapse, comment removal, and ordered transformation composition. Serialize subtree
  children with ``inner=True`` on ``serialize``, ``encode``, and ``serialize_iter``. (:issue:`791`) by
  :user:`gaborbernat`.
- Speed up :func:`JavaScript minification <turbohtml.clean.minify_js>` of long guard-return sequences. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`JavaScript minification <turbohtml.clean.minify_js>` of declarations with single-use initializers.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up descendant ``:has()`` selectors on nested elements. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :func:`JavaScript minification <turbohtml.clean.minify_js>` of libraries containing boolean literals.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`canonical serialization <turbohtml.Node.serialize>` with explicit options. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up importing turbohtml from an installed wheel. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ``translate()`` with large character maps. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up sanitization of elements with many rejected attributes. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :class:`XSLT <turbohtml.transform.Transform>` numbering with explicit element, wildcard or document-root
  patterns. (:pr:`795`) by :user:`gaborbernat`.
- Speed up XML parsing of long text without character references. (:pr:`795`) by :user:`gaborbernat`.
- Speed up HTML parsing with deeply nested formatting elements. (:pr:`795`) by :user:`gaborbernat`.
- Speed up repeated :func:`computed-style <turbohtml.cssom.computed_style>` lookups on an unchanged tree. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up HTML parsing with repeated scope checks in nested structures. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :class:`XSD <turbohtml.validate.XMLSchema>` validation with inherited simple-type facets. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up repeated named-slot assignment queries on wide shadow roots. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :func:`CSS minification <turbohtml.clean.minify_css>` with long conflicting declaration values. (:pr:`795`)
  by :user:`gaborbernat`.
- Speed up parent queries over selections with shared parents. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`HTML serialization <turbohtml.Node.serialize>` with explicit options. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up XML parsing of attributes with many namespace prefixes. (:pr:`795`) by :user:`gaborbernat`.
- Speed up generation of the :func:`Unicode normalization <turbohtml.detect.normalize>` tables. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`form-data collection <turbohtml.Element.form_data>` from deeply nested disabled fieldsets. (:pr:`795`)
  by :user:`gaborbernat`.
- Speed up :func:`language detection <turbohtml.detect.detect_language>` on text with many distinct trigrams.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up queries combining many roots supplied out of document order. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`article extraction <turbohtml.Node.article>` from deeply nested content. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` equality comparisons between node sets. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up positional CSS queries over wide sibling lists. (:pr:`795`) by :user:`gaborbernat`.
- Speed up repeated default :class:`XSLT <turbohtml.transform.Transform>` ``level="any"`` numbering. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`computed-style <turbohtml.cssom.computed_style>` matching of class-qualified selectors. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` inequality comparisons between node sets. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ``str:replace()`` with sparse matches of long strings. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up HTML parsing of long text with carriage returns. (:pr:`795`) by :user:`gaborbernat`.
- Speed up HTML parsing that merges text around tables. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`Markdown wrapping <turbohtml.Node.to_markdown>` of long lines. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :func:`JavaScript minification <turbohtml.clean.minify_js>` of mixed retained and removable declarations.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up :class:`XSD <turbohtml.validate.XMLSchema>` validation of elements with many instance attributes. (:pr:`795`)
  by :user:`gaborbernat`.
- Speed up :class:`RELAX NG <turbohtml.validate.RelaxNG>` validation of optional groups and interleaves. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`microdata extraction <turbohtml.Document.microdata>` when referenced properties are already ordered.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up closest-ancestor queries over overlapping selections. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ``set:intersection()`` on large node sets. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`JavaScript minification <turbohtml.clean.minify_js>` that removes declarations from long statement
  lists. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ``id()`` when its argument contains many short nodes. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up streaming rewrites that add many attributes to a start tag. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ``str:concat()`` over many short text nodes. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up compilation of schema patterns with large character classes. (:pr:`795`) by :user:`gaborbernat`.
- Speed up external-link extraction from URLs with many subdomains. (:pr:`795`) by :user:`gaborbernat`.
- Speed up flattening nested shadow-slot assignments. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :class:`XSLT <turbohtml.transform.Transform>` applications with many template rules. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`canonical serialization <turbohtml.Node.serialize>` of deeply nested trees with xlink attributes.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up :func:`JavaScript literal propagation <turbohtml.clean.minify_js>` within large multi-binding declarations.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`plain-text serialization <turbohtml.Node.to_text>` with explicit options. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up repeated default :class:`XSLT <turbohtml.transform.Transform>` sibling numbering. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up adding many attributes to an element. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :func:`CSS minification <turbohtml.clean.minify_css>` with many rules sharing declaration bodies. (:pr:`795`)
  by :user:`gaborbernat`.
- Speed up mutations observed only for unrelated event kinds. (:pr:`795`) by :user:`gaborbernat`.
- Speed up repeated element path generation on an unchanged tree. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`table extraction <turbohtml.Node.tables>` with large row and column spans. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`Unicode normalization <turbohtml.detect.normalize>` of long combining-mark sequences. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up cloning partially selected :class:`Range <turbohtml.Range>` ancestors. (:pr:`795`) by :user:`gaborbernat`.
- Speed up serialization of elements with large attribute sets. (:pr:`795`) by :user:`gaborbernat`.
- Speed up publication-date extraction from text containing many distinct dates. (:pr:`795`) by :user:`gaborbernat`.
- Speed up pruning selections that share matching ancestors. (:pr:`795`) by :user:`gaborbernat`.
- Speed up shadow-slot assignment queries on hosts with many children. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`DOM normalization <turbohtml.Element.normalize>` of empty text nodes. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up reading attributes from tokens with many attributes. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :class:`Range <turbohtml.Range>` operations on fully contained sibling intervals. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`JavaScript minification <turbohtml.clean.minify_js>` of long expression sequences. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :class:`XSLT <turbohtml.transform.Transform>` numbering with static predicates and union patterns.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up :class:`XSD <turbohtml.validate.XMLSchema>` validation of values with named-type facets. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :class:`XSLT <turbohtml.transform.Transform>` stylesheets with repeated numbering patterns. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`JavaScript minification <turbohtml.clean.minify_js>` that merges long declaration lists. (:pr:`795`)
  by :user:`gaborbernat`.
- Speed up :func:`computed styles <turbohtml.cssom.computed_style>` for complex selector alternatives. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up repeated validation with schema patterns. (:pr:`795`) by :user:`gaborbernat`.
- Speed up queries combining many detached roots. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`Markdown conversion <turbohtml.Node.to_markdown>` of long runs of punctuation. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`Node.equals() <turbohtml.Node.equals>` for elements with many attributes. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`article extraction <turbohtml.Node.article>` from pages with many content candidates. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up XML parsing of elements with many distinct attributes. (:pr:`795`) by :user:`gaborbernat`.
- Speed up queries spanning many documents. (:pr:`795`) by :user:`gaborbernat`.
- Speed up JavaScript initialization-order checks across many variable pairs. (:pr:`795`) by :user:`gaborbernat`.
- Speed up explicit :class:`XSLT <turbohtml.transform.Transform>` numbering across repeated source-node visits.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ``set:difference()`` on large node sets. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`JavaScript literal propagation <turbohtml.clean.minify_js>` across many interleaved declarations.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ordered numeric comparisons between node sets. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`JavaScript minification <turbohtml.clean.minify_js>` of integer arrays. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :class:`XSD <turbohtml.validate.XMLSchema>` validation of elements with many declared attributes. (:pr:`795`)
  by :user:`gaborbernat`.
- Speed up :class:`Range <turbohtml.Range>` operations whose boundary is near the start of a sibling list. (:pr:`795`)
  by :user:`gaborbernat`.
- Speed up iteration over :func:`SAX element records <turbohtml.saxparse.iter_events>`. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`encoding detection <turbohtml.detect.detect>` of short inputs. (:pr:`795`) by :user:`gaborbernat`.
- Speed up repeated document-wide radio-group updates. (:pr:`795`) by :user:`gaborbernat`.
- Speed up XML parsing of long attribute values without character references. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :class:`XSD <turbohtml.validate.XMLSchema>` validation of decimals without numeric bounds. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ``set:distinct()`` on large node sets. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` equality comparisons of long strings. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`DOM normalization <turbohtml.Element.normalize>` of adjacent text nodes. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ``set:has-same-node()`` on large node sets. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up HTML parsing with many active formatting elements. (:pr:`795`) by :user:`gaborbernat`.
- Speed up sibling queries over selections with shared parents. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :meth:`microdata extraction <turbohtml.Document.microdata>` with repeated item references. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`microdata extraction <turbohtml.Document.microdata>` when properties are local to their item.
  (:pr:`795`) by :user:`gaborbernat`.
- Speed up HTML parsing of long text containing isolated NUL characters. (:pr:`795`) by :user:`gaborbernat`.
- Speed up :func:`feed extraction <turbohtml.extract.feed>` from entries with extension fields. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` unions of results already in document order. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`CSS minification <turbohtml.clean.minify_css>` with many mergeable media blocks. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`JavaScript minification <turbohtml.clean.minify_js>` with interleaved unused bindings. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :func:`DOM linkification <turbohtml.clean.linkify_node>` of long non-ASCII text. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :class:`XSLT <turbohtml.transform.Transform>` applications with many named declarations. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`XPath <turbohtml.Node.xpath>` ``translate()`` on text with repeated characters. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :class:`streaming encoding detection <turbohtml.detect.EncodingDetector>` of short inputs. (:pr:`795`) by
  :user:`gaborbernat`.
- Speed up :meth:`structured-data extraction <turbohtml.Document.structured_data>` from documents without metadata.
  (:pr:`795`) by :user:`gaborbernat`.
- Skip repeated NUL scans in :class:`~turbohtml.IncrementalParser`. (:pr:`799`) by :user:`gaborbernat`.
- Speed up :func:`~turbohtml.treebuild.parse_into` by reusing namespace strings within each parse. (:pr:`799`) by
  :user:`gaborbernat`.
- Avoid repeated duplicate scans when :class:`~turbohtml.transform.Transform` indexes XSLT keys. (:pr:`799`) by
  :user:`gaborbernat`.
- Avoid shifting existing variable bindings when :class:`~turbohtml.transform.Transform` enters and leaves scopes.
  (:pr:`799`) by :user:`gaborbernat`.
- Speed up escaping disallowed tags with many attributes in :class:`~turbohtml.clean.Sanitizer`. (:pr:`799`) by
  :user:`gaborbernat`.
- Skip disqualified encoding candidates in :class:`~turbohtml.detect.EncodingDetector`. (:pr:`799`) by
  :user:`gaborbernat`.
- Speed up :attr:`~turbohtml.Node.text` by determining string width while collecting text. (:pr:`799`) by
  :user:`gaborbernat`.
- Speed up text emission in :class:`~turbohtml.transform.Transform`. (:pr:`799`) by :user:`gaborbernat`.
- Reduce rule matching work in :meth:`~turbohtml.Node.to_annotated_text` with many annotation rules. (:pr:`799`) by
  :user:`gaborbernat`.
- Speed up :func:`~turbohtml.conformance.check` on nested sections without headings. (:pr:`799`) by :user:`gaborbernat`.
- Speed up exact text filters in :meth:`~turbohtml.Node.find` and :meth:`~turbohtml.Node.find_all`. (:pr:`799`) by
  :user:`gaborbernat`.
- Speed up :class:`~turbohtml.Element` construction. (:pr:`799`) by :user:`gaborbernat`.
- Speed up template-safe :func:`~turbohtml.clean.sanitize`. (:pr:`799`) by :user:`gaborbernat`.
- Speed up Unicode range sorting in :func:`~turbohtml.clean.minify_css`. (:pr:`799`) by :user:`gaborbernat`.
- Skip impossible composition lookups in :func:`~turbohtml.detect.normalize`. (:pr:`799`) by :user:`gaborbernat`.
- Avoid redundant string copies and integer conversions in :class:`~turbohtml.transform.Transform` numeric sorting.
  (:pr:`799`) by :user:`gaborbernat`.
- Select only the highest-ranked trigrams when :func:`~turbohtml.detect.detect_language` scores text. (:pr:`799`) by
  :user:`gaborbernat`.
- Avoid temporary text copies when :meth:`~turbohtml.Node.xpath` concatenates node strings. (:pr:`799`) by
  :user:`gaborbernat`.
- Speed up zero terms with large exponents in :func:`~turbohtml.clean.minify_css`. (:pr:`799`) by :user:`gaborbernat`.
- Speed up boolean attribute filters in :meth:`~turbohtml.Node.find` and :meth:`~turbohtml.Node.find_all`. (:pr:`799`)
  by :user:`gaborbernat`.
- Avoid temporary function-rendering buffers in :func:`~turbohtml.clean.minify_css`. (:pr:`799`) by :user:`gaborbernat`.
- Avoid rescanning ASCII hosts in :func:`~turbohtml.extract.normalize_url`. (:pr:`799`) by :user:`gaborbernat`.
- Speed up unescaped query keys in :func:`~turbohtml.extract.normalize_url`. (:pr:`799`) by :user:`gaborbernat`.
- Speed up dot-segment handling in :func:`~turbohtml.extract.normalize_url`. (:pr:`799`) by :user:`gaborbernat`.
- Speed up child and sibling ``:has()`` selectors in :meth:`~turbohtml.Node.select`. (:pr:`799`) by :user:`gaborbernat`.
- Speed up :func:`~turbohtml.clean.sanitize` when checking allowed attribute prefixes. (:pr:`799`) by
  :user:`gaborbernat`.
- Use indexed country-code lookup when formatting and validating :class:`~turbohtml.clean.PhoneNumber`. (:pr:`799`) by
  :user:`gaborbernat`.
- Speed up phone table generation. (:pr:`799`) by :user:`gaborbernat`.
- Speed up Unicode normalization table generation. (:pr:`799`) by :user:`gaborbernat`.
- Skip unused attribute-name conversions in :class:`~turbohtml.clean.Sanitizer` prefix checks. (:pr:`799`) by
  :user:`gaborbernat`.
- Reuse namespace declarations for consecutive copies of a literal element in :class:`~turbohtml.transform.Transform`.
  (:pr:`799`) by :user:`gaborbernat`.
- Speed up literal conversion in :func:`~turbohtml.convert.css_to_xpath`. (:pr:`799`) by :user:`gaborbernat`.
- Skip unchanged prefixes in :func:`~turbohtml.detect.normalize`. (:pr:`799`) by :user:`gaborbernat`.
- Index Unicode digit ranges when parsing :class:`~turbohtml.clean.PhoneNumber`. (:pr:`799`) by :user:`gaborbernat`.
- Reuse each form's first submit control when matching ``:default`` in :meth:`~turbohtml.Node.select`. (:pr:`799`) by
  :user:`gaborbernat`.
- Stop temporal text scanning after the first valid date in :func:`~turbohtml.extract.dates`. (:pr:`799`) by
  :user:`gaborbernat`.
- Reuse adjacent sibling positions in :meth:`~turbohtml.Node.select` nth selectors. (:pr:`799`) by :user:`gaborbernat`.
- Use direct UTF decoders when :func:`~turbohtml.parse` reads UTF-8 or UTF-16 bytes. (:pr:`799`) by :user:`gaborbernat`.
- Speed up single-character renaming in :func:`~turbohtml.clean.minify_js`. (:pr:`799`) by :user:`gaborbernat`.
- Speed up named-entity serialization with :class:`~turbohtml.Html`. (:pr:`799`) by :user:`gaborbernat`.
- Avoid intermediate metadata copies in :meth:`~turbohtml.Document.opengraph`. (:pr:`799`) by :user:`gaborbernat`.
- Speed up :func:`~turbohtml.treebuild.parse_into` by avoiding temporary text copies. (:pr:`799`) by
  :user:`gaborbernat`.
- Speed up attribute sorting with :class:`~turbohtml.Html` for elements with many attributes. (:pr:`799`) by
  :user:`gaborbernat`.
- Speed up :meth:`~turbohtml.validate.RelaxNG.is_valid` and :meth:`~turbohtml.validate.XMLSchema.is_valid` for invalid
  documents. (:pr:`799`) by :user:`gaborbernat`.
- Use direct combining-class lookup for common marks in :func:`~turbohtml.detect.normalize`. (:pr:`799`) by
  :user:`gaborbernat`.

.. _release-1-9-0-fixed:

Fixed
=====

- Avoid crashes when minifying detached subtrees containing adjacent ruby annotations or option groups. (:pr:`795`) by
  :user:`gaborbernat`.
- Avoid crashes and stale results when selector-cache cleanup callbacks move or modify the queried node. (:pr:`795`) by
  :user:`gaborbernat`.
- Preserve JavaScript initialization errors when a closure reads a ``let`` or ``const`` binding before initialization.
  (:pr:`795`) by :user:`gaborbernat`.
- Protect Query parent, child and sibling traversal against concurrent mutation of the same tree on free-threaded
  Python. (:pr:`795`) by :user:`gaborbernat`.
- Separate multi-level :class:`XSLT <turbohtml.transform.Transform>` numbers with periods when the format contains no
  separator token. (:pr:`795`) by :user:`gaborbernat`.
- Avoid invalid integer conversions when formatting large :meth:`XPath <turbohtml.Node.xpath>` numbers. (:pr:`795`) by
  :user:`gaborbernat`.
- Fix memory leaks when schema validation reads text and CDATA nodes. (:pr:`795`) by :user:`gaborbernat`.
- Keep unrelated benchmark inputs out of each timing worker's setup and report invalid inputs as errors. (:pr:`795`) by
  :user:`gaborbernat`.
- Fix crashes when annotation exporters consume generators that yield temporary labels. (:pr:`795`) by
  :user:`gaborbernat`.
- Keep a captured JavaScript ``var`` undefined when an earlier initializer invokes its closure. (:pr:`795`) by
  :user:`gaborbernat`.
- Preserve JavaScript initialization errors when a switch-case jump skips a binding's initializer. (:pr:`795`) by
  :user:`gaborbernat`.
- Release temporary validation buffers after each call when reusing an :class:`XSD <turbohtml.validate.XMLSchema>` or
  RELAX NG schema. (:pr:`795`) by :user:`gaborbernat`.
- Keep :class:`RELAX NG <turbohtml.validate.RelaxNG>` definition state separate between concurrent validations using the
  same schema. (:pr:`795`) by :user:`gaborbernat`.
- Preserve JavaScript initialization errors when a ``let`` or ``const`` binding is read before its initializer.
  (:pr:`795`) by :user:`gaborbernat`.
- Release temporary text buffers after :func:`boilerplate extraction <turbohtml.extract.boilerplate>`. (:pr:`795`) by
  :user:`gaborbernat`.
- Avoid concurrent writes to shared schema text during :class:`RELAX NG <turbohtml.validate.RelaxNG>` validation.
  (:pr:`795`) by :user:`gaborbernat`.
- Prevent repeated descendant ``:has()`` queries from growing retained cache memory without new entries. (:pr:`795`) by
  :user:`gaborbernat`.
- Prevent extra unwritten bytes in escaped output when escapable characters occupy adjacent byte positions. (:pr:`795`)
  by :user:`gaborbernat`.
- Handle empty leading text nodes when serializing ``pre``, ``textarea`` and ``listing`` elements. (:pr:`795`) by
  :user:`gaborbernat`.
- Avoid crashes during :meth:`form-data collection <turbohtml.Element.form_data>` when a garbage-collection callback
  detaches a control's ancestor. (:pr:`795`) by :user:`gaborbernat`.
- Include the ``of`` selector list when calculating ``:nth-child()`` and ``:nth-last-child()`` specificity. (:pr:`795`)
  by :user:`gaborbernat`.
- Propagate exceptions raised while looking up an object's ``__html__`` method during MarkupSafe-compatible escaping.
  (:pr:`795`) by :user:`gaborbernat`.
- Preserve JavaScript variable behavior when duplicate declarations include an uninitialized declaration. (:pr:`795`) by
  :user:`gaborbernat`.
- Prevent buffer overruns when :meth:`XPath <turbohtml.Node.xpath>` regular-expression flags contain repeated letters.
  (:pr:`795`) by :user:`gaborbernat`.
- Avoid concurrent writes while resolving the reserved ``xml`` namespace during schema validation. (:pr:`795`) by
  :user:`gaborbernat`.
- Preserve the receiver type in :meth:`~turbohtml.Node.strip_tags` annotations. (:issue:`796`) by :user:`gaborbernat`.
- Preserve the receiver type in :meth:`~turbohtml.Node.unwrap` annotations. (:issue:`796`) by :user:`gaborbernat`.
- Preserve the receiver type in :meth:`~turbohtml.Node.prune` annotations. (:issue:`796`) by :user:`gaborbernat`.
- Preserve the input node type in :func:`~turbohtml.clean.strip_comments_node` annotations. (:issue:`796`) by
  :user:`gaborbernat`.
- Preserve the receiver type in :meth:`~turbohtml.Node.extract` annotations. (:issue:`796`) by :user:`gaborbernat`.
- Preserve the input node type in :func:`~turbohtml.clean.sanitize_node` annotations. (:issue:`796`) by
  :user:`gaborbernat`.
- Preserve the wrapper type in :meth:`~turbohtml.Range.surround_contents` annotations. (:issue:`796`) by
  :user:`gaborbernat`.
- Preserve the input node type in :func:`~turbohtml.clean.sanitize_report_node` annotations. (:issue:`796`) by
  :user:`gaborbernat`.
- Preserve the input node type in :func:`~turbohtml.clean.linkify_node` annotations. (:issue:`796`) by
  :user:`gaborbernat`.
- Preserve the receiver type in :meth:`~turbohtml.Node.remove` annotations. (:issue:`796`) by :user:`gaborbernat`.
- Infer :func:`~turbohtml.clean.transform_node` results from the input and callback types. (:issue:`796`) by
  :user:`gaborbernat`.
- Preserve the input node type in :func:`~turbohtml.clean.collapse_whitespace_node` annotations. (:issue:`796`) by
  :user:`gaborbernat`.
- Preserve prefix encoding errors when sanitizing attributes without exact-name rules. (:pr:`799`) by
  :user:`gaborbernat`.
- Preserve numeric mantissas longer than 128 digits in :func:`~turbohtml.clean.minify_css`. (:pr:`799`) by
  :user:`gaborbernat`.
- Prevent numeric exponent overflow in :func:`~turbohtml.clean.minify_css`. (:pr:`799`) by :user:`gaborbernat`.
- Preserve benchmark notes for libraries that use different labels across operations in migration tables. (:pr:`799`) by
  :user:`gaborbernat`.
- Bound decimal expansion of exponent notation in :func:`~turbohtml.clean.minify_css`. (:pr:`799`) by
  :user:`gaborbernat`.

.. _release-1-8-0:

*********************
 v1.8.0 (2026-09-08)
*********************

.. _release-1-8-0-added:

Added
=====

- ``PhoneNumbers(collapse_whitespace=True)`` reads a run of HTML whitespace between the parts of a number as the one
  space it renders as, so a number a source formatter or a template broke across a line still links. (:issue:`758`) by
  :user:`gaborbernat`.
- Detect a URL whose authority is a single-label host or an IP literal when its scheme is written, so
  ``http://localhost:8000/path``, ``http://intranet/`` and ``http://[::1]:8080/`` link. A bare domain still needs a dot
  and a known top-level domain to be told apart from an ordinary word. Recognize an internationalized top-level domain
  written as its Unicode label, so ``президент.рф`` links the way ``президент.xn--p1ai`` already did. (:pr:`768`) by
  :user:`gaborbernat`.
- Add ``unique=True`` to :meth:`LinkDetector.find <turbohtml.clean.LinkDetector.find>`, which keeps the first span of
  each distinct URL. (:pr:`770`) by :user:`gaborbernat`.
- Move the work behind the shipped link callbacks :func:`~turbohtml.clean.nofollow` and
  :func:`~turbohtml.clean.target_blank` into the C core. They keep their names, their signatures and their behavior,
  with one correction: the web-scheme test now matches the whole scheme, so ``ht:`` and ``httpx:`` no longer count as
  web links. (:pr:`774`) by :user:`gaborbernat`.
- Move the :class:`~turbohtml.query.Query` facade's set algebra into the C core: deduplicating by node identity,
  collecting siblings, the combined ``text``, the joined attribute read, and the four class operations. Behavior is
  unchanged. (:pr:`775`) by :user:`gaborbernat`.
- Move the encoding detector's candidate ranking into the C core: deduplicating the scored candidates, normalizing each
  score to its share, promoting the detector's own winner, and applying the :class:`~turbohtml.detect.Detection`
  allowlist, exclusions, language preference and confidence floor. Results are unchanged. (:pr:`776`) by
  :user:`gaborbernat`.
- Move the boilerplate classifier into the C core: segmenting a page into paragraph units, collapsing each unit's text,
  and deciding which units are article content against the :class:`~turbohtml.extract.Extraction` thresholds. Results
  are unchanged. (:pr:`777`) by :user:`gaborbernat`.
- Move the structured-data shaping into the C core: which JSON-LD blocks carry data, and rendering a
  :class:`~turbohtml.MicrodataItem` as nested plain dicts. Decoding each block stays with the standard library's JSON
  parser. Results are unchanged. (:pr:`778`) by :user:`gaborbernat`.
- Move the publication-date stages into the C core: the canonical-URL, ``<meta>``, JSON-LD, ``<time>`` and visible-text
  signals :func:`~turbohtml.extract.dates` reads now run in one walk each. Results are unchanged. (:pr:`779`) by
  :user:`gaborbernat`.
- Move the URL cleaning pipeline into the C core: :func:`~turbohtml.extract.normalize_url`,
  :func:`~turbohtml.extract.clean_url` and :func:`~turbohtml.extract.extract_links` now run their normalization, gates
  and anchor walk in one C call each. Results are unchanged. (:pr:`780`) by :user:`gaborbernat`.
- Move the conformance verdict and the severity views into the C core: :func:`~turbohtml.conformance.check` reads
  ``valid`` from the walk, and ``errors``/``warnings``/``infos`` filter there. Results are unchanged. (:pr:`781`) by
  :user:`gaborbernat`.
- Move the query facade's traversal into the C core: :meth:`~turbohtml.query.Query.parent`,
  :meth:`~turbohtml.query.Query.children` and :meth:`~turbohtml.query.Query.closest` walk there, and a
  :class:`~turbohtml.query.Matcher` applies its ``limit`` and filters a node's children inside the walk. Results are
  unchanged. (:pr:`782`) by :user:`gaborbernat`.
- Move :class:`~turbohtml.cssom.StyleDeclaration`'s accessors into the C core: which declaration wins a repeated
  property and the ``text`` serialization are computed there. Results are unchanged. (:pr:`783`) by :user:`gaborbernat`.
- Move the encoding and language detectors' last decisions into the C core: which label a ``whatwg-*`` codec name
  resolves to, when a byte-order mark settles an :class:`~turbohtml.detect.EncodingDetector`, the no-match answer, and
  the language confidence floor. Results are unchanged. (:pr:`784`) by :user:`gaborbernat`.
- Move the sanitizer's policy compilation into the C core: the ``rel`` value, the value allowlists, the style patterns
  and the transform rules a :class:`~turbohtml.clean.Sanitizer` indexes are built there. Results are unchanged.
  (:pr:`785`) by :user:`gaborbernat`.
- Move the bleach shim's ``attributes`` translation into the C core: the flat, per-tag and callable shapes of
  :func:`turbohtml.migration.bleach.clean` compile there, and the per-tag predicates run through a C-bound filter.
  Results are unchanged. (:pr:`786`) by :user:`gaborbernat`.
- Move the link and phone detectors' configuration folding into the C core: tag, top-level-domain, scheme and word
  lists, region codes, the phone type mask and the E.164 check of :class:`~turbohtml.clean.PhoneNumber` are computed
  there. Results are unchanged. (:pr:`787`) by :user:`gaborbernat`.
- Move the whitespace fold of :meth:`turbohtml.migration.markupsafe.Markup.striptags` into the C core. Results are
  unchanged. (:pr:`789`) by :user:`gaborbernat`.
- Move :mod:`turbohtml.build`'s argument sorting into the C core: a leading mapping becomes the attributes and a string
  becomes a text node there, for :data:`~turbohtml.build.E` and :func:`~turbohtml.build.document` alike. Results are
  unchanged. (:pr:`790`) by :user:`gaborbernat`.
- Add :func:`~turbohtml.clean.sanitize_node` and :func:`~turbohtml.clean.sanitize_report_node`, the tree-to-tree
  sanitizer for a pipeline that parses once and serializes once; :func:`~turbohtml.clean.sanitize` and
  :func:`~turbohtml.clean.sanitize_report` also accept a parsed node. (:pr:`793`) by :user:`gaborbernat`.
- Add :func:`~turbohtml.clean.linkify_node`, which links URLs, email addresses and phone numbers in an already parsed
  tree in place; :func:`~turbohtml.clean.linkify` also accepts a parsed node. (:pr:`794`) by :user:`gaborbernat`.

.. _release-1-8-0-fixed:

Fixed
=====

- Escape a ``|`` where turbohtml writes a Markdown table cell's content rather than over the finished cell, so a nested
  table no longer adds a backslash per level; a table, list or ``<br>`` in a cell keeps its HTML unless
  ``Markdown.Tables(cell_blocks="text")``. (:issue:`764`) by :user:`gaborbernat`.
- Leave a URL whose scheme syntax is malformed entirely plain instead of linking its host on its own, so
  ``https:/nonsense.com`` no longer renders as ``https:/<a href="http://nonsense.com">nonsense.com</a>``. Link a written
  ``mailto:`` URI as one anchor covering its own scheme. (:pr:`766`) by :user:`gaborbernat`.
- End a host before a trailing hyphen rather than dropping the whole link, so ``http://example.com-`` links
  ``http://example.com``. Treat a port outside 0-65535 as text, and stop reading an underscore in a host's last two
  labels as a bare domain, so ``_example.com`` stays plain while the ``_dmarc.example.com`` of a DNS record still links.
  (:pr:`767`) by :user:`gaborbernat`.
- A ``<script type="application/ld+json">`` block that the decoder cannot process for a reason other than malformed
  JSON, such as nesting past the interpreter's recursion budget, now raises from :meth:`~turbohtml.Document.json_ld` and
  :func:`~turbohtml.extract.dates` instead of being skipped. (:pr:`788`) by :user:`gaborbernat`.

.. _release-1-8-0-documentation:

Documentation
=============

- Add a :doc:`migration guide from urlextract <migration/urlextract>`, which maps its ``find_urls``/``has_urls`` surface
  onto :class:`~turbohtml.clean.LinkDetector` and states what turbohtml does not do: no DNS check, no bare IP addresses,
  no tunable stop characters, and no runtime download of the top-level-domain list. (:pr:`772`) by :user:`gaborbernat`.

.. _release-1-7-0:

*********************
 v1.7.0 (2026-08-29)
*********************

.. _release-1-7-0-added:

Added
=====

- Link phone numbers as ``tel:`` anchors with a :class:`~turbohtml.clean.PhoneNumbers` setting; each match carries a
  :class:`~turbohtml.clean.PhoneNumber`, the class that parses and formats numbers. (:issue:`758`) by
  :user:`gaborbernat`.

.. _release-1-6-1:

*********************
 v1.6.1 (2026-08-15)
*********************

.. _release-1-6-1-fixed:

Fixed
=====

- Parse a document, or feed a first stream chunk, that opens with a carriage return without touching the not yet
  allocated input buffer; UndefinedBehaviorSanitizer reported the empty append as a zero offset applied to a null
  pointer. (:pr:`752`) by :user:`gaborbernat`.

.. _release-1-6-0:

*********************
 v1.6.0 (2026-08-11)
*********************

.. _release-1-6-0-added:

Added
=====

- Compile reusable XSLT stylesheet state during :class:`~turbohtml.transform.Transform` construction. (:issue:`713`) by
  :user:`gaborbernat`.
- Add ``allow_imports`` and ``import_root`` controls for XSLT import filesystem access. (:issue:`714`) by
  :user:`gaborbernat`.

.. _release-1-6-0-fixed:

Fixed
=====

- Process ``</p>`` and ``</br>`` as foreign-content breakout tokens so the resulting HTML elements follow the foreign
  root, matching the HTML standard and WPT. (:issue:`32`) by :user:`gaborbernat`.
- Recheck sanitizer callback and forced-attribute rewrites against the mandatory baseline safety rules. (:issue:`708`)
  by :user:`gaborbernat`.
- Reject SVG animation elements that can assign event handlers or script URLs at runtime. (:issue:`709`) by
  :user:`gaborbernat`.
- Make XML tag-name queries case-sensitive, including names shared with known HTML tags. (:issue:`710`) by
  :user:`gaborbernat`.
- Stop :meth:`~turbohtml.clean.LinkDetector.has_link` after the first match without allocating a span list.
  (:issue:`711`) by :user:`gaborbernat`.
- Avoid building a whole-tree tag index for first-result and small-limit queries. (:issue:`712`) by :user:`gaborbernat`.
- Move HTML-aware linkifier traversal and mutation into one native operation. (:issue:`715`) by :user:`gaborbernat`.
- Parse living-standard HTML processing instructions as typed nodes and events while keeping reserved XML targets as
  comments. (:issue:`716`) by :user:`gaborbernat`.
- Apply the living-standard ``keygen`` rules inside ``select`` elements. (:issue:`717`) by :user:`gaborbernat`.
- Keep repeated ``nobr`` elements as siblings across table formatting scope. (:issue:`718`) by :user:`gaborbernat`.
- Decode CSS escapes when checking sanitizer function names and URL schemes. (:issue:`721`) by :user:`gaborbernat`.
- Complete deep XML and programmatic-tree operations without silent truncation or C stack exhaustion. Bound recursive
  Microdata and RDFa records at 400 levels, reject cyclic Microdata ``itemref`` graphs, and read combined metadata from
  one tree snapshot. (:issue:`722`) by :user:`gaborbernat`.
- Remove a redundant :class:`list` cast from :meth:`turbohtml.query.Matcher.filter` under current ``ty`` releases.
  (:issue:`738`) by :user:`gaborbernat`.
- Report unacknowledged self-closing start tags as HTML parse errors. (:issue:`743`) by :user:`gaborbernat`.

.. _release-1-5-1:

*********************
 v1.5.1 (2026-07-27)
*********************

.. _release-1-5-1-fixed:

Fixed
=====

- Match tag and attribute names case-sensitively on a :func:`turbohtml.parse_xml` document: an uppercase name like ``Y``
  reads through :attr:`~turbohtml.Element.attrs` instead of raising :exc:`KeyError`, CSS selectors tell ``[Attr]`` from
  ``[attr]`` and ``Child`` from ``child``, and :func:`pickle.loads`/:func:`copy.deepcopy` round-trip the tree without
  folding its names to the HTML parser's lowercase. (:issue:`695`) by :user:`gaborbernat`.
- Normalize line endings in a :func:`turbohtml.parse_xml` document per XML 1.0 §2.11 across attribute values, CDATA
  sections, comments, and processing instructions: a literal ``CRLF`` folds to a single ``LF`` (one space in an
  attribute value) rather than two, matching the text-content path and every other conformant XML parser. (:pr:`696`) by
  :user:`gaborbernat`.

.. _release-1-5-0:

*********************
 v1.5.0 (2026-07-21)
*********************

.. _release-1-5-0-added:

Added
=====

- Speed the C core across the read, query, validation, and extraction paths. Measured against the 1.4.0 release on a
  fixed workload, an id-selective XPath lookup runs about 260x faster, overlapping text search over 100x faster, Unicode
  normalization about 6x, microdata itemref resolution about 5x, Relax NG compilation about 4x, and CSS minification,
  conformance checking, attribute rewriting, date extraction, and computed-style resolution roughly 2x to 3x. Linear
  table scans give way to hashed or indexed lookups for tag atoms, XPath id tokens, microdata itemrefs, the Relax NG and
  XSD global tables, the encoding labels, and the entity names (:pr:`659`, :pr:`672`, :pr:`671`, :pr:`657`, :pr:`656`,
  :pr:`661`, :pr:`660`, :pr:`651`, :pr:`654`). The substring and literal-regex searches, the transform sort, and the CSS
  rule merge now bound their worst case instead of scanning to the end (:pr:`665`, :pr:`664`, :pr:`666`, :pr:`652`,
  :pr:`662`). The tokenizer name buffers, the table grid rows, and the DOM arena grow by doubling so a large document
  amortizes its allocation (:pr:`669`, :pr:`668`, :pr:`667`). The GB18030 decoder, the NFC normalizer, the attribute
  rewriter, and the IDNA mapper drop the branchy table walks that a common input never needed (:pr:`674`, :pr:`673`,
  :pr:`649`, :pr:`670`, :pr:`650`). Stylesheets cache their parse, list filtering batches, the language detector merges
  its trigram profiles, and date extraction trims its scan (:pr:`653`, :pr:`663`, :pr:`648`, :pr:`658`). Serialize
  documents faster. The clean-run scan that hunts the next character needing an escape steps four UCS-4 code points per
  SIMD probe rather than two, and since the tree stores text as UCS-4 this scan runs on every serialization. The
  serialize benchmark improves by about 24%, and the gain carries into the strip and sanitize operations that serialize
  their result (:pr:`676`). IDNA host normalization rejects a non-composing mark pair with one comparison ahead of the
  composition-table search, saving the probes a run of unaccented text would otherwise spend (:pr:`680`, :pr:`679`).
  (:pr:`676`) by :user:`gaborbernat`.
- Number a run of siblings in one pass. ``xsl:number`` computes a level's number as the count of preceding siblings that
  match the count criteria, which rescanned the whole run for each sibling and cost time quadratic in the run length;
  ``number_counts`` was 10.13% of all instructions executed by the instruction-dense transform workload, the largest
  single entry ahead of every CPython symbol. The engine now carries the previous answer forward, since a node's number
  is its previous sibling's number plus whether that sibling counted, and holds the criteria alongside it so a run
  numbered under different criteria does not reuse it. Callgrind measures 5.9% fewer instructions over that workload
  (:issue:`687`). (:issue:`687`) by :user:`gaborbernat`.
- Dispatch the ``html.parser`` adapter's tokens from C. :class:`turbohtml.migration.stdlib.HTMLParser` used to loop in
  Python over the token stream, building a token object and reading six of its fields for every token; the tokenizer now
  calls the ``handle_*`` methods itself, binding them once per feed and passing the strings straight through. Under
  Callgrind that removes 30.8% of the instructions the whole workload executes and 46.7% of its indirect branches, which
  is what the interpreter spends on dispatch. The adapter now leads lxml's native target parser by 1.7 to 2.7 times
  where it previously trailed it, and html.parser by 7.5 to 11.2 times. (:pr:`689`) by :user:`gaborbernat`.
- Move the read path's per-item loops into C. :func:`turbohtml.saxparse.sax_parse` built a tuple, a typed record, and an
  isinstance chain for every event; the tokenizer now binds the six handler methods once and drives them off the tree
  walk, for 43.7% fewer instructions with instruction-cache misses down 71% on the WHATWG specification. URL cleaning
  (:func:`turbohtml.extract.clean_url`, :func:`~turbohtml.extract.normalize_url`,
  :func:`~turbohtml.extract.extract_links`), the :func:`~turbohtml.extract.dates` ``<meta>`` stage,
  :func:`turbohtml.query.escape_identifier`, and :func:`turbohtml.clean.linkify`'s scheme classification each moved
  their loops to C as well, for 3.5% to 56.8% fewer instructions on those operations. Differential runs against the
  retired Python across 1,484,640, 809,481, 360,282, 302,762, 38,590, and 4,828 inputs found one divergence: the URL
  resolver matches ``%2e`` in either case as the `WHATWG URL path state <https://url.spec.whatwg.org/#path-state>`_
  specifies, which no public call reaches because percent-encoding uppercases escape hex first.
  :func:`~turbohtml.saxparse.iter_events` keeps its typed records, since those are its public product. Other hot paths
  keep their Python entry and shed work. XSD validation resolves each schema element's qname once at compile time into a
  binary-searched table for 17.2% fewer instructions, built for XSD only after the eager cache slowed RELAX NG
  compilation by 8.15%. The link walk mints element wrappers on first use (14.8% fewer) and skips the URL join that
  already returns an absolute reference (67.8% fewer); the ``<meta>`` encoding prescan jumps inert bytes with ``memchr``
  (8.67% fewer on ASCII); the gb18030 decoder maps astral pointers by arithmetic (13.4% fewer); and CSS property
  dispatch gates on the first byte (9.3% fewer on ``bootstrap.css``). The migration and benchmark tables also stopped
  over-claiming: a caveat marks only the rows of the operation it describes, a shared measurement shows in both columns,
  XPath labels render as inline code, and the CSS-stripper note gives the measured 1-3% size difference. (:pr:`692`) by
  :user:`gaborbernat`.

.. _release-1-5-0-documentation:

Documentation
=============

- Refresh every benchmark comparison table in the performance and migration guides from a full profile-guided run, widen
  the read-path tables to the competitors the suites gained, and rewrite the surrounding prose to the measured numbers.
  (:pr:`686`) by :user:`gaborbernat`.

.. _release-1-4-0:

*********************
 v1.4.0 (2026-07-11)
*********************

.. _release-1-4-0-added:

Added
=====

- Add ``capture_attributes=False`` for tag-and-text token streams, and reduce DOM allocation for large documents.
  (:pr:`640`) by :user:`gaborbernat`.

.. _release-1-4-0-fixed:

Fixed
=====

- Keep a :class:`turbohtml.Node` hash stable across cross-document adoption so sets and dictionaries can still find it.
  (:pr:`634`) by :user:`gaborbernat`.
- Copy source subtrees from one state during DOM adoption, Range operations, and XSLT under free-threaded Python.
  (:pr:`635`) by :user:`gaborbernat`.
- Recognize XSLT instructions by namespace URI and local name, including stylesheets with a default XSLT namespace or
  rebound prefix. (:pr:`636`) by :user:`gaborbernat`.
- Raise :exc:`ValueError` with the import chain for circular ``xsl:import`` references. (:pr:`637`) by
  :user:`gaborbernat`.
- Return :meth:`turbohtml.query.Query.find` results in document order across connected roots; retain root input order
  across disconnected trees. (:pr:`638`) by :user:`gaborbernat`.

.. _release-1-3-1:

*********************
 v1.3.1 (2026-07-10)
*********************

.. _release-1-3-0:

*********************
 v1.3.0 (2026-07-10)
*********************

.. _release-1-3-0-added:

Added
=====

- Run the C core on PyPy 3.10 and 3.11 through ``cpyext``, with the same conformance and byte-identical output as
  CPython; see :doc:`/explanation/interpreters` for what ``cpyext`` costs and for the three behaviors that do not carry
  over. (:pr:`623`) by :user:`gaborbernat`.
- Decode the legacy encodings 1.2x to 1.5x faster by inlining each WHATWG decoder into its specialized loop, and stop
  reallocating :class:`turbohtml.IncrementalParser`'s decode scratch on every :meth:`~turbohtml.IncrementalParser.feed`.
  (:pr:`624`) by :user:`gaborbernat`.

.. _release-1-3-0-fixed:

Fixed
=====

- Raise :exc:`IndexError` for a negative subscript further back than a node's child count; ``node[-len - 1]`` answered
  the first child, where :class:`list` raises. (:pr:`623`) by :user:`gaborbernat`.
- Resume the ISO-2022-JP escape state across a :class:`turbohtml.IncrementalParser` chunk boundary. A chunk ending on an
  incomplete escape sequence dropped back to the output state, so the next chunk read the escape's first byte as content
  and lost one ``U+FFFD``. (:pr:`624`) by :user:`gaborbernat`.
- :func:`turbohtml.parse` no longer mojibakes two common inputs. Bytes that are valid UTF-8 but declare no encoding now
  decode as UTF-8 rather than reaching the windows-1252 fallback. Validity is a structural proof rather than a frequency
  guess, so it costs none of the candidate scoring ``detect_encoding=True`` adds, and pure ASCII still resolves to
  windows-1252, which decodes it to the same text. A ``<meta>`` charset sitting past the prescan's 1024-byte window now
  redoes the parse against what it declares, following the WHATWG "changing the encoding while parsing" step, so where
  the declaration sits in the document no longer changes the answer. Only a real ``<meta>`` element counts, so a charset
  written inside a ``<script>`` string cannot pose as one, and a byte-order mark or the ``encoding`` argument still
  settles the encoding. :attr:`turbohtml.Document.encoding_confidence` reports which step answered: ``"certain"`` when
  the document named its own encoding through a byte-order mark, the ``encoding`` argument, or a ``<meta>`` charset,
  ``"tentative"`` when the sniff guessed, and ``None`` for ``str`` input. :func:`turbohtml.detect.detect` reads bytes
  and has no tree to consult, so on a document whose only ``<meta>`` sits past the prescan window it stops at the
  prescan and can disagree with :func:`turbohtml.parse`. :attr:`turbohtml.Document.errors` reports every parse error the
  WHATWG tokenizer defines. It carried 8 of the 48 codes the algorithm names, so ``a\x00b`` and a malformed
  ``<!DOCTYPE>`` both parsed without a word. turbohtml now reports the other 45, along with the preprocessing errors a
  control, noncharacter, or surrogate code point raises by being in the input at all, interleaved with the tokenizer's
  in source order. Reading :attr:`~turbohtml.Document.errors` is what finds the preprocessing ones, so a parse that
  never asks for them does not pay to look. ``strict=True`` therefore raises on documents it used to accept, and
  :class:`turbohtml.IncrementalParser` keeps no source to walk, so it reports none of them. Nothing gated the ``errors``
  arrays the vendored ``html5lib-tests`` tokenizer suite carries; they now gate the codes and their order on all 7032
  cases, and the line and column on every BMP-only input. (:issue:`625`) by :user:`gaborbernat`.
- The encoding detector ignored the domain the bytes came from. chardetng, which ``_c/encoding/detect.h`` ports, takes
  the host's rightmost DNS label and reads it three ways: the encoding that label expects gains a point, the encodings
  native to it keep their score, and the rest pay a penalty. The port dropped all three, so turbohtml scored a Czech
  page served from a ``.ru`` domain the same as one served from ``.cz``. :class:`turbohtml.detect.Detection` now carries
  a ``tld`` field that reaches the scoring, and leaving it unset detects as before. A differential test runs both
  implementations over all 133 labels chardetng's classifier carries. :class:`turbohtml.detect.EncodingDetector` no
  longer buffers the stream. It appended every chunk to a ``bytearray`` and detected once over the concatenation at
  :meth:`~turbohtml.detect.EncodingDetector.close`, so a caller streaming a large file paid its length in memory, in a
  class documented as mirroring chardet's ``UniversalDetector``. Each candidate now carries its own state between feeds,
  and the only bytes the detector keeps are the leading 1024 the byte-order-mark check and the ``<meta>`` prescan read,
  which the spec bounds. Where the chunks fall does not change the answer: the stateful detector is the only
  implementation, so :func:`turbohtml.detect.detect` drives it with a single feed and the differential test against
  chardetng covers the scoring both paths share. A four-byte gb18030 sequence that resolved to no code point returned an
  error without naming the byte that caused it, leaving ``error_at`` at whatever the previous error had set. Reading a
  whole buffer at once never noticed, because the value that means "the input ended mid-sequence" is only ever set at
  the end. A resumed decoder did notice, and so would :class:`turbohtml.IncrementalParser`, which tells "wait for more
  input" from "this input is wrong" by that same value. (:issue:`627`) by :user:`gaborbernat`.
- Report parse errors from :class:`turbohtml.IncrementalParser`, which collected none: the streaming tokenizer never
  attached an error sink, and the preprocessing errors were found by a pass over a source no stream keeps. Each chunk is
  now swept as it arrives. (:issue:`629`) by :user:`gaborbernat`.
- Report a control character that follows a tab, form feed, or NUL inside the same eight bytes of input. The
  word-at-a-time skip built its mask from a borrow-based test whose bits are not exact per byte, so an ordinary low byte
  erased its neighbor's error. (:issue:`630`) by :user:`gaborbernat`.

.. _release-1-3-0-documentation:

Documentation
=============

- Explain what running the C core on PyPy costs, in :doc:`/explanation/interpreters`, from a table the benchmark harness
  generates (``tox -e bench -- interpreters``) rather than from figures typed into prose. How the core adapts to
  ``cpyext`` moved to :doc:`/development/cpyext`, alongside the invariant that keeps CPython's machine code unchanged.
  (:pr:`623`) by :user:`gaborbernat`.

.. _release-1-3-0-packaging:

Packaging
=========

- Publish PyPy 3.10 and 3.11 wheels (``pp310``, ``pp311``) for Linux, macOS, and Windows. They carry LTO but skip the
  profile-guided optimization the CPython Linux wheels use, since a profile trained under PyPy measures ``cpyext``
  rather than the C hot paths. (:pr:`623`) by :user:`gaborbernat`.

.. _release-1-2-0:

*********************
 v1.2.0 (2026-07-09)
*********************

.. _release-1-2-0-added:

Added
=====

- Add :attr:`EncodingMatch.codec <turbohtml.detect.EncodingMatch>`; ``data.decode(match.codec)`` reproduces what
  :func:`turbohtml.parse` saw, where ``match.encoding`` corrupted or raised. (:pr:`622`) by :user:`gaborbernat`.

.. _release-1-2-0-fixed:

Fixed
=====

- Lock free-threaded DOM tree reads and attribute views; concurrent mutation no longer crashes those readers.
  (:pr:`617`) by :user:`gaborbernat`.
- Resolve local ``file://`` stylesheet URLs for ``xsl:import``; ``Path.as_uri()`` bases now load sibling imports.
  (:pr:`618`) by :user:`gaborbernat`.
- Normalize configured ``Linkify.skip_tags`` names before matching parsed HTML tags; ``CODE`` now skips ``<code>`` text.
  (:pr:`619`) by :user:`gaborbernat`.
- Keep controls inside the first ``<legend>`` child of a disabled ``<fieldset>`` in ``form_data()`` output. (:pr:`621`)
  by :user:`gaborbernat`.
- Decode legacy bytes with the WHATWG decoders rather than CPython's same-named codecs, whose tables and error handling
  both differ: ``koi8-u`` is KOI8-RU, and GBK ``0x80`` is the euro sign. The ``<meta>`` prescan, the content detector,
  and :class:`~turbohtml.IncrementalParser` now follow the spec too. (:pr:`622`) by :user:`gaborbernat`.

.. _release-1-2-0-breaking-changes:

Breaking changes
================

- :func:`turbohtml.detect.detect` reports ``windows-1252``, not ``ascii``, for pure-ASCII input;
  :class:`~turbohtml.detect.EncodingMatch` gained a trailing ``codec`` field; and :class:`~turbohtml.IncrementalParser`
  takes WHATWG labels, so ``latin-1`` raises where ``iso-8859-1`` works. (:pr:`622`) by :user:`gaborbernat`.

.. _release-1-1-1:

*********************
 v1.1.1 (2026-07-08)
*********************

.. _release-1-1-0:

*********************
 v1.1.0 (2026-07-08)
*********************

.. _release-1-1-0-added:

Added
=====

- :class:`~turbohtml.clean.Policy` gained ``strip_template_markers``: with it on, sanitizing collapses template-engine
  expressions (``{{ }}``, ``${ }``, ``<% %>``) in kept text and attribute values to a single space, so the output cannot
  re-inject when a template engine renders it. This matches DOMPurify's ``SAFE_FOR_TEMPLATES``. (:issue:`527`) by
  :user:`gaborbernat`.
- :func:`turbohtml.clean.sanitize_report` (and :meth:`turbohtml.clean.Sanitizer.sanitize_report`) sanitize a fragment
  and return what the policy dropped alongside the cleaned HTML: one :class:`turbohtml.clean.Removed` record per removed
  element or stripped attribute, in walk order. This matches DOMPurify's ``DOMPurify.removed``. (:issue:`528`) by
  :user:`gaborbernat`.
- :func:`turbohtml.convert.css_specificity` returns the ``(a, b, c)`` specificity of each selector in a comma-separated
  list, per CSS Selectors Level 4 §17, the value ``cssselect`` exposes as ``Selector.specificity()``. It weighs the
  parsed selector in one C pass, with ``:is()``/``:not()``/``:has()`` taking their most specific argument and
  ``:where()`` contributing zero. (:issue:`529`) by :user:`gaborbernat`.
- :func:`turbohtml.extract.feed` normalizes an RSS 2.0, Atom 1.0, or RDF/RSS-1.0 document into one frozen, typed
  :class:`~turbohtml.extract.Feed` of :class:`~turbohtml.extract.Entry` records, the ``feedparser.parse`` entry point
  over :meth:`turbohtml.Document.feed`. It detects the format from the root element and maps each dialect's spelling of
  a field -- the entry ``title``, ``link``, ``id``, ``updated``/``published``, ``summary``/``content``, and ``author``
  -- onto one shape in a single C walk of the parsed tree, over 12x faster than feedparser on a 30-item feed.
  (:issue:`530`) by :user:`gaborbernat`.
- :class:`turbohtml.clean.Policy` gains ``transform_tags``: a map that renames elements while sanitizing,
  sanitize-html's ``transformTags``. Map a source tag to a string to rename it, or to a
  :class:`turbohtml.clean.Transform` to rename it and add attributes (sanitize-html's ``simpleTransform``). The rename
  runs before the allowlist in the same C walk, so the renamed element is re-checked from scratch -- a transform decides
  an element's name but never its safety: mapping a tag to ``script`` still drops it, and an added attribute is scrubbed
  like the element's own. (:issue:`531`) by :user:`gaborbernat`.
- A new :mod:`turbohtml.saxparse` module adds a DOM-less, event-driven parse. :func:`turbohtml.saxparse.sax_parse`
  drives a document through the WHATWG tree builder and fires a callback on a :class:`turbohtml.saxparse.SaxHandler`
  subclass for each construct it builds -- a start tag, an end tag, a run of text, a comment, the doctype, and a
  ``<?...>`` processing instruction -- while :func:`turbohtml.saxparse.iter_events` yields the same stream as typed
  records. The events reflect the fully spec-correct tree (implied ``html``/``head``/``body``, foster parenting, the
  adoption agency), so unlike :class:`html.parser.HTMLParser` you see the tree the parser built; no per-node Python
  object is created and nothing is retained after the parse, so a one-pass extraction never builds a document-sized
  object graph. The tokenization, tree construction, and walk all run in C. (:issue:`532`) by :user:`gaborbernat`.
- ``turbohtml.clean.Policy`` gains ``allowed_styles``, a per-element, per-property value allowlist for the ``style``
  attribute keyed ``{tag: {property: [pattern, ...]}}`` with ``"*"`` matching every tag. A declaration survives only
  when its value matches one of the property's patterns, porting sanitize-html's ``allowedStyles``. It narrows
  ``css_properties`` by value and never weakens the baseline that drops ``expression()`` and disallowed-scheme
  ``url()``. (:issue:`533`) by :user:`gaborbernat`.
- :class:`~turbohtml.clean.Policy` gained ``isolate_named_props``: with it on, sanitizing prefixes every kept ``id`` and
  ``name`` value with ``user-content-``, moving it out of the property namespace so it cannot shadow a built-in
  ``document`` or form property through named access (DOM clobbering, where ``<input name="attributes">`` makes
  ``form.attributes`` resolve to the input and ``<img name="body">`` hides ``document.body``). An already-prefixed value
  is left alone, so re-sanitizing is a fixpoint. This matches DOMPurify's ``SANITIZE_NAMED_PROPS``. (:issue:`534`) by
  :user:`gaborbernat`.
- :class:`~turbohtml.Html` gained ``xml``: with ``xml=True``, :meth:`~turbohtml.Node.serialize`,
  :meth:`~turbohtml.Node.encode`, and :meth:`~turbohtml.Node.serialize_iter` emit XML/XHTML instead of HTML -- the
  equivalent of lxml's ``tostring(method="xml")``. Every empty element self-closes (``<br/>``), foreign SVG and MathML
  subtrees carry their namespace declarations, and text and attribute values follow the XML escaping rules, with no HTML
  void-element or raw-text special casing. It composes with ``sort_attributes`` and an :class:`~turbohtml.Indent`
  layout. (:issue:`535`) by :user:`gaborbernat`.
- :class:`~turbohtml.clean.Policy` gained a predicate-based custom-element allowance and split content profiles, porting
  DOMPurify's ``CUSTOM_ELEMENT_HANDLING`` and ``USE_PROFILES``. ``custom_element_check`` keeps an unlisted hyphenated
  custom element (``my-widget``, ``x-card``) when a caller-supplied matcher admits its name, ``custom_attribute_check``
  extends the same idea to that element's attributes, and ``allow_customized_builtins`` keeps an ``is`` attribute whose
  value names a custom element. ``allow_html``, ``allow_svg``, and ``allow_mathml`` gate each namespace independently,
  so a policy can keep SVG but drop MathML, or the reverse. All of it runs in the one C sanitize walk, and the
  non-configurable safety baseline -- ``on*`` handlers, ``javascript:`` URLs, unsafe tags -- still applies to whatever a
  matcher keeps. (:issue:`536`) by :user:`gaborbernat`.
- :mod:`turbohtml.transform` adds a full XSLT 1.0 processor, the job `lxml <https://lxml.de>`_'s ``etree.XSLT`` does.
  :class:`turbohtml.transform.Transform` compiles a stylesheet (parsed with :func:`turbohtml.parse_xml`) and applies it
  to source documents, and :func:`turbohtml.transform.transform` does both in one call. The whole transform runs in the
  C extension, reusing turbohtml's XPath 1.0 engine for every match pattern and select expression. It covers the entire
  XSLT 1.0 instruction set: templates with ``match``/``name``/``mode``/``priority``, ``apply-templates`` with ``sort``
  and ``with-param``, ``call-template``, ``for-each``, ``if``, ``choose``, ``value-of``, ``copy``/``copy-of``,
  ``element``/ ``attribute``/``text``, ``variable``/``param``, multi-level ``number``, ``key`` with the ``key()``
  function, ``strip-space``/``preserve-space``, ``attribute-set`` with ``use-attribute-sets``, ``namespace-alias``,
  ``fallback``, simplified literal-result-element stylesheets, ``xsl:import`` with import precedence (resolved against a
  ``base_url``), ``cdata-section-elements``, and the ``xml``/``html``/``text`` output methods (html auto-selected for a
  null-namespace ``html`` root, with ``<meta>`` injection). Validated against libxslt's XSLT 1.0 Recommendation corpus
  at 76 of 79 cases byte-for-byte; the three remaining need a locale-collation, DTD, or XPath-namespace-axis layer
  turbohtml does not carry. (:issue:`537`) by :user:`gaborbernat`.
- :meth:`turbohtml.Node.canonicalize` serializes a subtree to Canonical XML (c14n), the byte-exact form an XML signature
  signs. A :class:`turbohtml.Canonical` config selects the algorithm: Canonical XML 1.0 or 1.1, the exclusive variant
  that renders only the namespaces a subtree visibly uses, the with-comments variant, and an ``inclusive_ns_prefixes``
  prefix list for exclusive mode. Attributes are reordered (namespace declarations first, then by namespace URI and
  local name), redundant namespace declarations are dropped, empty elements are written as start-end pairs, and
  character references are normalized, matching ``lxml``'s ``tostring(method="c14n")`` byte-for-byte over the same
  infoset. (:issue:`538`) by :user:`gaborbernat`.
- :class:`turbohtml.validate.XMLSchema` and :class:`turbohtml.validate.RelaxNG` validate a document parsed with
  :func:`turbohtml.parse_xml` against an XSD 1.0 or RELAX NG schema, mirroring lxml's ``etree.XMLSchema`` /
  ``etree.RelaxNG``. A schema compiles once in the C core and each :meth:`~turbohtml.validate.XMLSchema.validate`
  returns a :class:`~turbohtml.validate.ValidationResult` -- a ``valid`` flag plus one
  :class:`~turbohtml.validate.ValidationError` per violation, each with the document-order path that located it. XSD
  covers the element/attribute declarations, the sequence/choice/all content models with ``minOccurs``/``maxOccurs``,
  references, complex/simple types with extension, the built-in datatypes, and the constraining facets; RELAX NG covers
  the full XML-syntax pattern set (including ``interleave``) through the derivative algorithm. (:issue:`539`) by
  :user:`gaborbernat`.
- :func:`turbohtml.parse_xml` parses a document under XML 1.0 well-formedness instead of the WHATWG HTML tree builder,
  returning the same navigable :class:`~turbohtml.Document`. Names stay case-sensitive, ``<x/>`` self-closes any
  element, CDATA sections and processing instructions become :class:`~turbohtml.CData` and
  :class:`~turbohtml.ProcessingInstruction` nodes, only the five predefined entities and numeric references resolve, and
  a namespace prefix must be declared with ``xmlns``. Names follow the exact XML 1.0 ``NameStartChar`` /``NameChar``
  productions, and the Namespaces in XML 1.0 well-formedness constraints hold in full: the reserved ``xml`` and
  ``xmlns`` prefixes and their namespace names cannot be rebound, a prefix declaration cannot be empty, a
  processing-instruction target carries no colon, and no two attributes share an expanded name. There is no HTML
  recovery: the first well-formedness violation -- a mismatched or unclosed tag, an undeclared prefix, an undefined
  entity, a duplicate attribute -- raises :exc:`~turbohtml.HTMLParseError`. This is the equivalent of
  ``lxml.etree.fromstring`` / ``etree.XMLParser`` over turbohtml's dependency-free, fully typed node API. (:issue:`540`)
  by :user:`gaborbernat`.
- Added an HTML5 authoring-conformance checker with a severity model. :func:`turbohtml.conformance.check` walks a parsed
  document and returns a :class:`~turbohtml.conformance.ConformanceReport` -- a ``valid`` verdict plus every
  :class:`~turbohtml.conformance.ConformanceMessage`, each carrying a stable ``code``, a ``severity`` (``"error"``,
  ``"warning"``, or ``"info"``), a human-readable message, and a source line and column. It flags the
  document-conformance requirements the parser does not raise as a :class:`~turbohtml.ParseError`: a missing ``img``
  alt, obsolete presentational elements and attributes, duplicate ids, invalid or redundant ARIA roles, empty headings,
  a ``section`` without a heading, and a document with no title or ``lang``. The document is valid exactly when nothing
  is an error, so warnings and info notes never change the verdict. The whole walk runs in the C core against the WHATWG
  authoring rules and WAI-ARIA 1.2, the model the Nu Html Checker (validator.nu) uses;
  :func:`~turbohtml.conformance.check_html` parses a markup string first. (:issue:`541`) by :user:`gaborbernat`.
- :meth:`~turbohtml.Node.xpath` gained the string subset of XPath 2.0: ``ends-with``, ``string-join(seq, sep)``,
  ``lower-case`` and ``upper-case`` (Unicode case mapping), and the regex ``matches(input, pattern[, flags])`` and
  ``replace(input, pattern, repl[, flags])`` spellings, where ``replace`` reads ``$1``-style group references and
  rewrites every match. They dispatch in the compiled-C engine alongside the XPath 1.0 core and the EXSLT namespaces, so
  an expression ported from ``elementpath``, ``lxml``, or ``htmlquery`` that leans on them runs without registration.
  (:issue:`542`) by :user:`gaborbernat`.
- :func:`turbohtml.detect.normalize` returns text in a Unicode normalization form (UAX #15) -- ``NFC``, ``NFD``,
  ``NFKC``, or ``NFKD`` -- the C successor to :func:`python:unicodedata.normalize`, and
  :func:`turbohtml.detect.is_normalized` tests membership. Both run over tables generated from the interpreter's own
  ``unicodedata``, so they agree with it exactly, and a quick check returns already-normalized text without allocating.
  (:issue:`543`) by :user:`gaborbernat`.
- :func:`turbohtml.rewrite.rewrite` transforms HTML in a single streaming pass without building a tree, the model
  Cloudflare's lol-html popularized. It runs the WHATWG tokenizer over the input while tracking only the open-element
  stack, hands each element a CSS selector matches -- and, on request, each run of text, each comment, and the doctype
  -- to a Python handler that edits it in place (set or remove an attribute, insert markup before, after, or around it,
  replace its inner content, unwrap it, or drop it), and emits the result incrementally. Working memory stays
  proportional to the open-element depth, not the document size, so a multi-megabyte page rewrites in a fixed footprint,
  and an untouched construct is reproduced verbatim. Because the pass never looks ahead, the matchable selector subset
  is the one decidable from an element and its ancestors -- type, universal, id, class, and attribute selectors, the
  descendant and child combinators, ``:root``, and ``:is()``/``:where()``/``:not()`` over that subset; a sibling
  combinator, a positional or structural pseudo-class, or ``:has()`` raises :class:`~turbohtml.SelectorSyntaxError`.
  (:issue:`544`) by :user:`gaborbernat`.
- A new :mod:`turbohtml.treebuild` module retargets the parser at a tree of your own.
  :func:`turbohtml.treebuild.parse_into` runs the WHATWG tree builder and drives a builder object -- a ``create_*``
  method per node kind plus an ``append`` that links a child under its parent -- to construct the tree directly,
  returning whatever the builder made its document root. No navigable :class:`turbohtml.Node` is materialized and the
  tree is walked only once, so an index, a diff tree, or another library's nodes is populated straight from the parse
  rather than by a second descent. Each element carries its namespace URI and its attributes as ``(name, value)`` pairs,
  a ``<template>``'s content is appended under the template handle, and a bogus ``<?...>`` construct reaches a distinct
  ``create_pi``. This is Rust html5ever's ``TreeSink`` and Node parse5's ``TreeAdapter`` in turbohtml shape; the tree
  construction, the walk, and the string extraction all run in C. (:issue:`545`) by :user:`gaborbernat`.
- :mod:`turbohtml.cssom` runs the CSS Object Model cascade: :func:`~turbohtml.cssom.computed_style` resolves the
  ``getComputedStyle`` of an element by collecting every ``<style>`` sheet plus the inline ``style`` along its ancestor
  chain, matching the native selector engine, ordering the declarations by origin importance, the style attribute,
  specificity, and source order, then applying inheritance, shorthand expansion, and each property's initial value --
  all in the C core under the per-tree critical section. Alongside it, :class:`~turbohtml.cssom.StyleSheet`,
  :class:`~turbohtml.cssom.RuleList`, :class:`~turbohtml.cssom.StyleRule`, and
  :class:`~turbohtml.cssom.StyleDeclaration` are the read-only, turbohtml-native spelling of the CSSOM ``CSSStyleSheet``
  / ``CSSRuleList`` / ``CSSStyleRule`` / ``CSSStyleDeclaration`` interfaces. The returned value is the computed value,
  not the used value: turbohtml runs no layout, so lengths and percentages come back as written, the same boundary jsdom
  and cssstyle draw. Shorthand expansion covers the distributive families (``margin``, ``padding``,
  ``border-width``/``style``/``color``, ``overflow``) and the ``<line-width> || <line-style> || <color>`` shorthands
  ``border``, each ``border-<side>``, and ``outline``, whose components resolve in any order and reset every longhand
  they cover. (:issue:`546`) by :user:`gaborbernat`.
- :meth:`turbohtml.Node.to_source` losslessly serializes a tree back to HTML, re-emitting the verbatim source bytes of
  every element and text run a parse left untouched and reserializing only the parts a mutation changed. Parse with
  ``source_locations=True`` and an unedited round trip reproduces the input byte for byte -- author quoting, tag-name
  case, character-reference spelling, and insignificant whitespace intact -- for markup that parsed without implied
  elements or content reordering; after an edit only the changed node's markup is rewritten while every untouched
  sibling and subtree keeps its original span. It is the tree-based counterpart to the streaming
  :func:`turbohtml.rewrite.rewrite`, the model Cloudflare's lol-html popularized. (:issue:`547`) by :user:`gaborbernat`.
- :func:`turbohtml.parse`, :func:`turbohtml.parse_fragment`, and :class:`~turbohtml.IncrementalParser` gained a
  ``source_locations`` flag (default ``False``) that records the granular source spans parse5 exposes as
  ``sourceCodeLocationInfo``. With it on, each element's :attr:`~turbohtml.Node.source_location` returns a
  :class:`~turbohtml.SourceLocation` giving the :class:`~turbohtml.SourceSpan` of its start tag, its end tag (``None``
  when the source never closed it), and each attribute's whole ``name="value"``, every span carrying start/end line,
  column, and code-point offset so ``source[start_offset:end_offset]`` slices the construct out. The tokenizer stamps
  the spans in C as it runs and the tree builder hangs the record off each element, so the feature is zero-overhead when
  off; it implies ``positions`` when on, keeping :attr:`~turbohtml.Node.source_line` and
  :attr:`~turbohtml.Node.position` available beside the spans. (:issue:`548`) by :user:`gaborbernat`.
- Added declarative Shadow DOM to the parser. When the tree builder meets a ``<template>`` carrying a ``shadowrootmode``
  of ``open`` or ``closed`` on a valid shadow host, it attaches a shadow root to the template's parent and parses the
  template's content into it, reusing the Shadow DOM tree model -- the template element never joins the light tree.
  ``shadowrootdelegatesfocus`` and ``shadowrootclonable`` set the matching flags, readable as the new
  :attr:`~turbohtml.ShadowRoot.delegates_focus` and :attr:`~turbohtml.ShadowRoot.clonable` properties. Following the
  WHATWG per-document flag, :func:`turbohtml.parse` honors declarative shadow roots by default (a browser navigation)
  while :func:`turbohtml.parse_fragment` does not (an ``innerHTML`` assignment); the new
  ``allow_declarative_shadow_roots`` argument flips either default, matching ``setHTMLUnsafe`` when turned on for a
  fragment. (:issue:`549`) by :user:`gaborbernat`.
- Added the DOM Living Standard traversal objects :class:`turbohtml.TreeWalker` and :class:`turbohtml.NodeIterator`,
  with the :class:`turbohtml.NodeFilter` constants for the ``what_to_show`` bitmask and the filter verdicts. A
  ``TreeWalker`` is a movable cursor over a subtree -- ``parent_node``, ``first_child``, ``last_child``,
  ``next_sibling``, ``previous_sibling``, ``next_node``, ``previous_node`` -- while a ``NodeIterator`` is the flat,
  filtered forward/backward view and iterates directly in a ``for`` loop. Both take a ``what_to_show`` node-type mask
  and an optional filter callback returning ``FILTER_ACCEPT``, ``FILTER_REJECT``, or ``FILTER_SKIP``; reject drops a
  node and its whole subtree while skip drops only the node, so a ``TreeWalker`` prunes where a ``NodeIterator`` (having
  no subtree) treats the two alike. The state machine and the ``what_to_show`` test run in the C core; the filter is the
  one callback into Python. This ports traversal code written against the browser DOM or jsdom. (:issue:`550`) by
  :user:`gaborbernat`.
- :func:`turbohtml.parse` and :func:`turbohtml.parse_fragment` gained a ``scripting`` flag (default ``False``). With it
  on, turbohtml sets the WHATWG scripting flag: ``<noscript>`` becomes a raw-text element, so its content is one text
  run rather than parsed markup and serializes back unescaped, reproducing the tree a scripting browser builds. The flag
  is a property of the parsed tree, so the serializer and ``inner_html`` stay consistent with how it was parsed. parse5
  and html5ever default this on for browser fidelity; turbohtml keeps it off so ``<noscript>`` fallback content stays
  navigable. (:issue:`551`) by :user:`gaborbernat`.
- Added the DOM Living Standard :class:`~turbohtml.Range` and :class:`~turbohtml.StaticRange` types. A ``Range`` holds
  two boundary points -- each a ``(container, offset)`` pair -- and carries the full boundary API
  (:meth:`~turbohtml.Range.set_start`/:meth:`~turbohtml.Range.set_end` and their ``_before``/``_after`` variants,
  :meth:`~turbohtml.Range.select_node`, :meth:`~turbohtml.Range.select_node_contents`,
  :meth:`~turbohtml.Range.collapse`), the derived :attr:`~turbohtml.Range.collapsed` and
  :attr:`~turbohtml.Range.common_ancestor_container` properties, the comparisons
  (:meth:`~turbohtml.Range.compare_boundary_points`, :meth:`~turbohtml.Range.compare_point`,
  :meth:`~turbohtml.Range.is_point_in_range`, :meth:`~turbohtml.Range.intersects_node`), and the content operations
  (:meth:`~turbohtml.Range.clone_contents`, :meth:`~turbohtml.Range.extract_contents`,
  :meth:`~turbohtml.Range.delete_contents`, :meth:`~turbohtml.Range.insert_node`,
  :meth:`~turbohtml.Range.surround_contents`, :meth:`~turbohtml.Range.clone_range`), each following the WHATWG
  boundary-point ordering and extract/clone/delete algorithms in C under the per-tree critical section. ``StaticRange``
  is the immutable four-value snapshot. Offsets index code points in character data and children elsewhere, so a Python
  string's own indexing lines up with a text-node offset. (:issue:`552`) by :user:`gaborbernat`.
- Added the DOM Living Standard Shadow DOM tree model. :meth:`~turbohtml.Element.attach_shadow` attaches an open or
  closed shadow tree and returns a :class:`~turbohtml.ShadowRoot` -- a document-fragment-like root held off the light
  tree, so it never appears among the host's children or in its serialization -- reachable through
  :attr:`~turbohtml.Element.shadow_root` (``None`` for a closed root) and carrying :attr:`~turbohtml.ShadowRoot.mode`,
  :attr:`~turbohtml.ShadowRoot.host`, :meth:`~turbohtml.ShadowRoot.set_inner_html`, and
  :meth:`~turbohtml.ShadowRoot.append`. ``<slot>`` elements assign the host's children by name (the unnamed default slot
  takes the rest): :meth:`~turbohtml.Element.assigned_nodes` and :meth:`~turbohtml.Element.assigned_elements` read what
  a slot received, with a ``flatten`` option that falls back to a slot's own children and expands nested shadow slots,
  and :attr:`~turbohtml.Node.assigned_slot` gives the slot a child landed in. :attr:`~turbohtml.Node.flattened_children`
  returns the composed tree with every slot replaced by its assigned nodes. The assignment and flattening algorithms run
  in C under the per-tree critical section and are computed on demand, so they always reflect the current tree.
  (:issue:`553`) by :user:`gaborbernat`.
- Added :class:`~turbohtml.MutationObserver`, a synchronous take on the DOM ``MutationObserver`` for recording tree
  edits. Register a node with :meth:`~turbohtml.MutationObserver.observe` and the DOM options (``child_list``,
  ``attributes``, ``character_data``, ``subtree``, ``attribute_old_value``, ``character_data_old_value``,
  ``attribute_filter``); every change made through the mutation API queues a :class:`~turbohtml.MutationRecord` carrying
  the added and removed nodes, the surrounding siblings, and the attribute name and old value when asked, following the
  WHATWG "queue a mutation record" algorithm in C under the per-tree critical section. Because turbohtml has no event
  loop, delivery is synchronous rather than microtask-scheduled: :meth:`~turbohtml.MutationObserver.take_records`
  returns and clears the queued batch, and :meth:`~turbohtml.MutationObserver.deliver` drains it and calls the
  observer's callback. :meth:`~turbohtml.MutationObserver.disconnect` stops observing and discards pending records.
  (:issue:`554`) by :user:`gaborbernat`.
- :class:`~turbohtml.clean.Policy` gained ``xml``: with it on, the sanitizer serializes the cleaned tree as well-formed
  XML/XHTML instead of HTML. Every kept empty element self-closes (``<br/>``), foreign SVG and MathML subtrees declare
  their namespace, text and attribute values follow the XML escaping rules, and a kept comment, a control character
  outside XML's ``Char`` production, or an attribute name XML cannot hold is neutralized, so the output always reparses
  through :func:`turbohtml.parse_xml`. The walk and the safety baseline are unchanged, so an XML-mode policy is exactly
  as safe as its HTML-mode twin. This clones DOMPurify's ``PARSER_MEDIA_TYPE: 'application/xhtml+xml'`` and replaces the
  brittle ``.replace("<br>", "<br/>")`` a bleach-based cleaner needs to feed a strict XHTML consumer such as Reportlab's
  RML. :attr:`turbohtml.Node.inner_xml` exposes the same children-only XML serialization for any node. (:issue:`565`) by
  :user:`gaborbernat`.
- The ``rewrite`` benchmark now runs against a fair in-process peer. lxml and BeautifulSoup do the same edits --
  ``rel=nofollow`` on every link, ``loading=lazy`` on every image, every comment dropped -- through the parse, mutate,
  and serialize round trip that :func:`turbohtml.rewrite.rewrite` skips, and the table reports each party's peak
  resident memory beside throughput, so the tree the streaming rewriter never builds shows up as memory it never holds.
  The :doc:`lol-html migration guide </migration/lol-html>` carries the numbers. (:pr:`612`) by :user:`gaborbernat`.

.. _release-1-0-0:

*********************
 v1.0.0 (2026-07-05)
*********************

.. _release-1-0-0-added:

Added
=====

- Query a tree with the full Selectors Level 4 grammar (``:is()``, ``:where()``, ``:has()``, ``:not()``,
  ``:nth-child(An+B of S)``, the structural, input, ``:lang()``, ``:dir()``, and ``:scope`` pseudo-classes) and an XPath
  1.0 engine: :meth:`~turbohtml.Node.xpath`, a compiled reusable :class:`turbohtml.XPath`, the EXSLT function set, and
  namespace, variable, and extension binding. A pyquery-style :class:`turbohtml.query.Query`, a soupsieve-shaped
  matcher, and :func:`turbohtml.convert.css_to_xpath` cover the BeautifulSoup, cssselect, parsel, and pyquery surfaces.
  (:issue:`179`) by :user:`gaborbernat`.
- Serialize back to HTML with pretty-print, whitespace minification, and lazy streaming
  (:meth:`~turbohtml.Node.serialize_iter`), and minify HTML, CSS, and JavaScript through native engines under
  :mod:`turbohtml.clean`. Every transform is round-trip safe, replacing rcssmin, csscompressor, rjsmin, jsmin,
  minify-html, and htmlmin. (:issue:`343`, :pr:`346`) by :user:`gaborbernat`.
- Convert a tree to GitHub-Flavored Markdown, layout-aware text, or annotated ``(start, end, label)`` spans, and extract
  a page's main article, boilerplate paragraphs, publication date, tables, links, and structured data (JSON-LD,
  Microdata, RDFa, Dublin Core, Open Graph) through :mod:`turbohtml.extract`, replacing markdownify, html2text,
  inscriptis, trafilatura, readability, htmldate, extruct, and microdata. (:issue:`273`, :issue:`276`) by
  :user:`gaborbernat`.
- Detect a byte stream's encoding and a text's natural language from the standalone :mod:`turbohtml.detect` module,
  which reports confidence and a BOM label, covers 69 languages across nine scripts, and replaces chardet,
  charset-normalizer, and cchardet. (:issue:`315`, :pr:`474`) by :user:`gaborbernat`.
- Parse incrementally from a stream with :class:`turbohtml.IncrementalParser`, read the WHATWG parse errors recovery
  swallows through :attr:`~turbohtml.Document.errors`, and locate each element in the source through
  :attr:`~turbohtml.Node.source_line` and :attr:`~turbohtml.Node.source_col`. (:issue:`210`, :issue:`212`) by
  :user:`gaborbernat`.
- Sanitize untrusted HTML against a frozen allowlist :class:`turbohtml.clean.Policy` that is safe with no arguments and
  scrubs inline and embedded CSS, foreign namespaces, and media hosts, and auto-link URLs and email addresses, together
  replacing bleach. (:issue:`8`, :issue:`9`) by :user:`gaborbernat`.
- Build and edit the tree in place: construct nodes and a whole HTML5 page with :data:`turbohtml.build.E` and
  :func:`turbohtml.build.document`, edit the class token set and inner HTML or text, wrap and unwrap subtrees, trim a
  document to a selector with :meth:`~turbohtml.Node.prune`, read and fill form fields, and compare two subtrees with
  :meth:`~turbohtml.Node.equals`. (:issue:`275`, :issue:`225`, :pr:`468`) by :user:`gaborbernat`.
- Clean, canonicalize, and extract page URLs through :mod:`turbohtml.extract`, backed by a native URL pipeline (WHATWG
  splitting, percent-coding, relative-reference joining, UTS #46 IDNA, and Public Suffix List registrable-domain
  filtering), and run the toolkit from a ``turbohtml`` command line covering minify, detect, to-markdown, to-text, and
  sanitize. (:issue:`321`, :pr:`470`) by :user:`gaborbernat`.

.. _release-1-0-0-fixed:

Fixed
=====

- Bring tree construction to WHATWG conformance across foster parenting, foreign content, the select, table, and
  template insertion modes, doctype and quirks detection, duplicate and void-element handling, validated against the
  html5lib-tests corpus. (:issue:`32`) by :user:`gaborbernat`.
- Resolve every label in the WHATWG Encoding Standard, decode the replacement and gb18030 families and the windows-1252
  C1 bytes, and honor the 1024-byte ``<meta>`` prescan. (:issue:`54`, :issue:`423`) by :user:`gaborbernat`.
- Match the Selectors Level 4 corrections: forgiving ``:is()``/``:where()`` lists, quirks-mode case folding, CSS escape
  decoding, namespace prefixes, whitespace-only ``:empty``, and ``:scope`` resolution inside ``:has()``. (:issue:`174`)
  by :user:`gaborbernat`.
- Fix XPath 1.0 semantics: shortest round-tripping number formatting, half-to-positive-infinity rounding, fixed function
  arity, node-set typing, and arena-safe predicate compilation. (:issue:`398`) by :user:`gaborbernat`.
- Correct the Markdown and text exporters on nested and loose lists, link and image escaping, the ``<pre>`` leading
  newline, ordinal ``<li value>``, and raw-text suppression in every namespace. (:issue:`384`) by :user:`gaborbernat`.
- Fix extraction on landmark-wrapped and list-structured articles, Microdata ``itemref`` merging, table ``rowspan``
  bounds, and the WHATWG form ``select``/``optgroup`` submission rules. (:issue:`385`, :issue:`408`) by
  :user:`gaborbernat`.
- Keep the CSS and JavaScript minifiers value-safe: ``calc()`` type mixing, duplicate-declaration fallbacks,
  ``currentcolor``, conditional folding, and adjacent-string-literal concatenation. (:issue:`415`) by
  :user:`gaborbernat`.
- Raise a precise, typed error from every public failure path in place of a silent wrong result or a leaked low-level
  type, and document each callable's exceptions. (:issue:`434`) by :user:`gaborbernat`.

.. _release-1-0-0-documentation:

Documentation
=============

- Ship a migration guide for each library turbohtml replaces, every one carrying a monthly-downloads badge, a measured
  benchmark, and a speed-up multiplier, with the index ordered by adoption. (:issue:`313`) by :user:`gaborbernat`.
- Restructure the reference, how-to, and migration trees around the eight-namespace taxonomy (parse/DOM, detect, query,
  clean, convert, extract, build, serialize), and add ``llms.txt`` maps, a sitemap, and per-page meta descriptions.
  (:issue:`478`) by :user:`gaborbernat`.
- Add a written security policy, a "How turbohtml was built" page, and the seven design principles that shape the
  library. (:pr:`500`) by :user:`gaborbernat`.

.. _release-1-0-0-breaking-changes:

Breaking changes
================

- Give the public surface one name per concept. CSS matching folds from ``turbohtml.match`` into :mod:`turbohtml.query`;
  the sanitizer, linkifier, and every minifier gather under :mod:`turbohtml.clean`; a malformed selector raises one
  :class:`turbohtml.SelectorSyntaxError` from every parse path; the two ``Detector`` classes split into
  :class:`turbohtml.detect.EncodingDetector` and :class:`turbohtml.clean.LinkDetector`; and each surface with more than
  six arguments takes one frozen ``options`` config. (:issue:`478`) by :user:`gaborbernat`.
- Select a serialization mode with a single ``layout`` argument in place of ``indent``, so ``serialize(indent=2)``
  becomes ``serialize(layout=Indent(2))`` and :class:`~turbohtml.Minify` selects minified output. (:issue:`171`) by
  :user:`gaborbernat`.
- Report a valueless attribute (``<x a>``) as the empty string rather than ``None`` in :attr:`turbohtml.Element.attrs`,
  matching the WHATWG tokenizer and the DOM. (:issue:`87`) by :user:`gaborbernat`.

.. _release-1-0-0-security:

Security
========

- Harden against untrusted input: ASan and UBSan fuzz gates on every entry point, a DOMPurify XSS oracle and an
  html5lib-tests tree-equality oracle over the sanitizer, mutation-XSS namespace checks, caps on element nesting and
  duplicate attributes, and one overflow-safe buffer-growth helper across the C core. (:pr:`503`, :pr:`511`) by
  :user:`gaborbernat`.

.. _release-1-0-0-performance:

Performance
===========

- Speed the read path: a per-tree atom index runs a tag-pinned :meth:`~turbohtml.Node.find` several times faster,
  ``:has()`` evaluates in one amortized-linear pass, streaming serialization sizes its buffer up front, and link-time
  optimization re-inlines across a subsystem-first C layout. (:pr:`162`, :pr:`509`) by :user:`gaborbernat`.

.. _release-1-0-0-packaging:

Packaging
=========

- Build the release wheels with profile-guided, link-time optimization trained offline over a real-world corpus of
  clean, malformed, legacy-encoded, and structured-data markup. (:pr:`481`) by :user:`gaborbernat`.
- Pin every network-sourced C data table (IANA TLDs, the Public Suffix List, and the Unicode IDNA and NFC tables) to a
  named source commit and a SHA-256 checksum, so a rebuild is reproducible and aborts on a poisoned upstream.
  (:issue:`478`) by :user:`gaborbernat`.
- Strip the compiled extension's local symbol table from the release wheels at link time, trimming about 65 KB from the
  Linux ``.so`` and 46 KB from the macOS bundle; the source distribution still carries every test, tool, and generated
  table needed to build from source. (:issue:`478`) by :user:`gaborbernat`.

.. _release-0-4-0:

*********************
 v0.4.0 (2026-06-16)
*********************

.. _release-0-4-0-added:

Added
=====

- Build and edit the tree, not just read it: construct :class:`~turbohtml.Element`, :class:`~turbohtml.Text`, and
  :class:`~turbohtml.Comment` nodes and rearrange them with the full set of insert, wrap, extract, and normalize
  methods, with :attr:`~turbohtml.Element.attrs` and ``.text``/``.data`` as live setters. ``copy``, ``deepcopy``, and
  ``pickle`` duplicate a subtree. (:issue:`19`) by :user:`gaborbernat`.
- Round out the node model: :class:`~turbohtml.ProcessingInstruction` and :class:`~turbohtml.CData` join the hierarchy,
  :class:`~turbohtml.Doctype` exposes its :attr:`~turbohtml.Doctype.public_id` and :attr:`~turbohtml.Doctype.system_id`,
  and every node type supports structural pattern matching. (:issue:`22`) by :user:`gaborbernat`.

.. _release-0-4-0-documentation:

Documentation
=============

- Learn the write path through new tutorial, how-to, and explanation docs, backed by benchmarks showing turbohtml builds
  and rewrites trees about twice as fast as `lxml <https://lxml.de/>`__ and an order of magnitude faster than
  `BeautifulSoup <https://www.crummy.com/software/BeautifulSoup/>`__. (:issue:`19`) by :user:`gaborbernat`.
- Port to turbohtml with migration guides from `BeautifulSoup <https://www.crummy.com/software/BeautifulSoup/>`__, `lxml
  <https://lxml.de/>`__, `selectolax <https://github.com/rushter/selectolax>`__, `html5lib
  <https://github.com/html5lib/html5lib-python>`__, and the standard library, each mapping the source library's idioms
  to their turbohtml equivalents and flagging behavior differences. (:issue:`23`) by :user:`gaborbernat`.

.. _release-0-3-0:

*********************
 v0.3.0 (2026-06-16)
*********************

.. _release-0-3-0-added:

Added
=====

- Query any node with CSS through :meth:`~turbohtml.Node.select` and :meth:`~turbohtml.Node.select_one`, a native
  matcher covering type, universal, ``#id``, ``.class``, and attribute selectors (all operators plus the
  case-sensitivity flag) across the descendant, child, adjacent, and sibling combinators, returning comma groups in
  document order. An invalid selector raises ``ValueError``. (:issue:`14`) by :user:`gaborbernat`.
- Search with a richer :meth:`~turbohtml.Node.find` and :meth:`~turbohtml.Node.find_all` filter grammar: match the tag
  and attributes by string, regex, bool, callable, or list (including ``class_`` and the ``attrs`` mapping), and choose
  the search direction with the ``axis`` keyword. ``find_all`` takes a ``limit`` and returns a ``list``. (:issue:`15`)
  by :user:`gaborbernat`.
- Test a node against a selector with :meth:`~turbohtml.Node.matches` and :meth:`~turbohtml.Node.closest`: ``matches()``
  reports whether the node satisfies a CSS selector in context, and ``closest()`` returns the nearest matching ancestor
  (or the node itself), or ``None``. (:issue:`16`) by :user:`gaborbernat`.
- Walk the tree by axis with new iterators: :attr:`~turbohtml.Node.next_siblings`,
  :attr:`~turbohtml.Node.previous_siblings`, document-order :attr:`~turbohtml.Node.following` and
  :attr:`~turbohtml.Node.preceding`, plus the :attr:`~turbohtml.Node.strings` and
  :attr:`~turbohtml.Node.stripped_strings` text iterators. (:issue:`17`) by :user:`gaborbernat`.
- Read HTML token-list attributes (``class``, ``rel``, ``headers``, ``sizes``, ``sandbox``, and the rest) as a
  ``list[str]`` in :attr:`turbohtml.Element.attrs`, split on ASCII whitespace; other attributes stay strings and
  valueless ones stay ``None``. (:issue:`18`) by :user:`gaborbernat`.
- Control serialization on any node: :attr:`~turbohtml.Node.inner_html` returns the children, while
  :meth:`~turbohtml.Node.serialize` and :meth:`~turbohtml.Node.encode` take a ``formatter`` (the
  :class:`~turbohtml.Formatter` enum picks the escape policy) and an ``indent`` for pretty output. The default stays
  WHATWG-conformant HTML. (:issue:`20`) by :user:`gaborbernat`.
- Parse ``bytes`` directly: :func:`turbohtml.parse` sniffs the encoding with the WHATWG algorithm (BOM, ``encoding``
  argument, ``<meta>`` charset, then windows-1252), decodes with U+FFFD replacement, and reports the result in
  :attr:`~turbohtml.Document.encoding`. (:issue:`21`) by :user:`gaborbernat`.

.. _release-0-2-0:

*********************
 v0.2.0 (2026-06-11)
*********************

.. _release-0-2-0-added:

Added
=====

- Tokenize HTML directly with a WHATWG-conformant tokenizer: :func:`turbohtml.tokenize` for whole strings, the streaming
  :class:`turbohtml.Tokenizer`, and the :class:`turbohtml.Token` / :class:`turbohtml.TokenType` types, validated against
  the html5lib-tests tokenizer conformance suite. (:pr:`6`) by :user:`gaborbernat`.
- Run :func:`turbohtml.escape` and :func:`turbohtml.unescape` faster: vectorized scanning and bulk copying speed up both
  calls, with unescaping of real escaped HTML about three times faster than the general lookup path. The benchmark now
  uses `pyperf <https://pyperf.readthedocs.io>`_ over multi-MiB real documents. (:pr:`7`) by :user:`gaborbernat`.

.. _release-0-1-1:

*********************
 v0.1.1 (2026-06-09)
*********************

.. _release-0-1-1-added:

Added
=====

- Speed up entity handling with C-accelerated :func:`turbohtml.escape` and :func:`turbohtml.unescape`, drop-in
  replacements for :func:`python:html.escape` and :func:`python:html.unescape`, shipped as wheels for CPython 3.10
  through 3.15. (:pr:`1`) by :user:`gaborbernat`.
- Escape non-ASCII text that needs no escaping several times faster with a vectorized special-character scan, ahead of
  :func:`python:html.escape`. (:pr:`3`) by :user:`gaborbernat`.

.. _release-0-1-1-documentation:

Documentation
=============

- See the measured :func:`turbohtml.escape`/:func:`turbohtml.unescape` speedups in the README and docs, reproduce them
  with ``tox -e bench``, and browse a typed API reference with intersphinx links. (:pr:`2`) by :user:`gaborbernat`.

.. _release-0-1-1-packaging:

Packaging
=========

- Install reliably from PyPI again: publishing each wheel in its own job keeps PEP 740 attestations within the Sigstore
  identity's lifetime, fixing the ``sigstore.oidc.ExpiredIdentity`` failure that blocked the first upload. (:pr:`4`) by
  :user:`gaborbernat`.
