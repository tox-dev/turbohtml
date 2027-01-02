############
 Validation
############

.. currentmodule:: turbohtml.validate

:class:`XMLSchema` and :class:`RelaxNG` validate a document parsed with :func:`turbohtml.parse_xml` against an XSD 1.0
or RELAX NG schema. A schema compiles once in the C core; each :meth:`~XMLSchema.validate` call walks the instance tree
there and returns a :class:`ValidationResult` -- a ``valid`` flag plus a tuple of :class:`ValidationError` records, one
per violation, each locating the offending node. The Python layer only shapes the input and wraps the C result.

Passing a node that is neither a document nor an element, such as a text node, raises :class:`TypeError` from
:meth:`~XMLSchema.validate`, :meth:`~XMLSchema.is_valid` and :meth:`~XMLSchema.assert_valid`.

Schema compilation and instance validation raise :class:`RecursionError` before processing a tree nested 400 levels or
deeper. Compilation walks the schema without recursing, except for the groups of one pattern facet, which it parses
recursively. Validation recurses once per level of a content model, so a deep enough model can need more C stack than a
worker thread has. Compilation and validation then raise :class:`RecursionError` instead of crashing, on platforms that
report a thread's stack bounds (Linux, macOS and Windows). The validator does not return partial results. In a RELAX NG
grammar the limit counts the levels of a ``define`` at each ``ref`` to it, up to the next ``element``: compilation
raises :class:`RecursionError` when references nest patterns 400 levels or deeper with no ``element`` in between.

:meth:`~XMLSchema.validate` and :meth:`~XMLSchema.assert_valid` collect the first 1,000 errors of a document; further
violations still make it invalid but are not listed. Each segment of :attr:`ValidationError.path` keeps the first 64
characters of an element name and ends a longer one with a horizontal ellipsis (U+2026).

Schema compilation raises :class:`ValueError` for an ``xs:pattern`` facet or RELAX NG ``pattern`` parameter that nests
groups deeper than 250 levels or has a ``{n,m}`` quantifier with ``n`` above ``m``, and for a schema whose patterns need
more than 2,000,000 automaton states between them. The message names the limit and, for the first two, the offset where
the pattern reaches it; flatten the nested groups or lower the repeat counts to stay within the limits. The state limit
is the schema's, not each pattern's, because a schema keeps every pattern it compiled: splitting a pattern into several
does not get around it, and patterns with the same text count once. Matching a value takes time linear in its length.

Each call to :meth:`~XMLSchema.validate`, ``is_valid`` or ``assert_valid`` shares a budget of 100,000,000 automaton
steps across all XML Schema and RELAX NG pattern checks. Each character in the validated subtree's text and attribute
values adds an allowance once, even if several patterns check it. The schema uses the largest allowance among its
patterns, calculated as 1,000 plus twice the smaller of the pattern length plus one and its compiled state count. If
validation runs out of steps it raises :class:`ValueError`. Lowering counted repeats can reduce how many states each
character visits.

The range facets ``minInclusive``, ``maxInclusive``, ``minExclusive`` and ``maxExclusive`` compare an ``xs:decimal`` or
an integer type exactly, digit by digit, and an ``xs:float`` or ``xs:double`` by value. An ``xs:date``, ``xs:dateTime``,
``xs:time`` or ``xs:duration`` is compared by the order XSD 1.0 part 2 gives the type, and an ``xs:gYear``,
``xs:gYearMonth``, ``xs:gMonth``, ``xs:gMonthDay`` or ``xs:gDay`` by the order XSD 1.1 part 2 gives it: each field it
leaves out takes its value from 1972-12-31, and a missing day takes the last day of its month. Years are numbered as in
XSD 1.1, where 0000 is 1 BCE and -0001 is 2 BCE. That order is partial: a value with a timezone and one without are
ordered only when they lie more than fourteen hours apart, and two durations only when they compare the same way from
each of the specification's four reference dates, so ``P1M`` is neither below nor above ``P30D``. A value the order does
not place against a bound fails the facet. XSD 1.0 part 2 makes ``NaN`` equal to itself and unordered with every other
``xs:float`` or ``xs:double`` value, so an inclusive ``NaN`` bound admits only ``NaN``, and an exclusive ``NaN`` bound
admits no value.

A simple-type restriction may only narrow its base. Compilation raises :class:`ValueError` for a ``whiteSpace``, length,
bound or digit facet that widens what the base allows, including the bounds of the built-in integer types, so
``xs:byte`` with ``maxInclusive="1000"`` fails, and for a facet the base marks ``fixed`` that the restriction changes.
In an ``xs:simpleContent`` restriction that holds an inline ``xs:simpleType``, that inline type is the base of the
facets beside it, and it must derive from the simple type the base's content extends: a base whose content a restriction
made has an anonymous content type, from which no inline type derives. No restriction may name ``xs:anySimpleType`` as
its base, nor restrict simple content that extends it without an inline type, since only a list or union derives from
it. A facet must apply to the base: ``length`` on ``xs:int``, a bound on a list, or ``whiteSpace`` on a union fails. A
bound must be a value of the built-in type the restriction derives from, so ``maxInclusive="x"`` on ``xs:int`` fails;
the base's own facets do not limit it, as a restriction may restate the base's ``maxExclusive``. An ``enumeration``
value must be a value of the base, its facets included, so a value outside the base's own ``enumeration`` fails. Values
match an ``enumeration`` by value, not as written: ``01`` and ``+1`` equal ``1`` for ``xs:int``, ``1.0`` equals ``1``
for ``xs:decimal``, ``2000-01-01+00:00`` equals ``2000-01-01Z``, and ``PT24H`` equals ``P1D``. A string or ``xs:anyURI``
value matches as written after its whitespace rule. An ``xs:QName`` or ``xs:NOTATION`` value matches by its expanded
name, its prefix resolved where it is written, in the schema or in the instance, so ``q:a`` matches ``p:a`` when both
prefixes name one namespace; a ``fixed`` value compares the same way, and an instance prefix bound nowhere matches
nothing. A date or time whose year lies beyond about 285 million either way, and a duration of more than 2^53 seconds or
months, also match only as written. A bound the base's order cannot place against the base's bound, such as ``NaN``, is
not compared.

An ``xs:any`` particle matches one child element for each occurrence its ``minOccurs`` and ``maxOccurs`` allow, when the
``namespace`` attribute admits the element's namespace. ``processContents="strict"``, the default, requires a global
element declaration for the matched element or an ``xsi:type`` to validate it against, ``lax`` validates it only when
one exists, and ``skip`` does not validate it. An ``xs:anyAttribute`` admits an attribute whose namespace its
``namespace`` attribute allows, with the same ``processContents`` rules. Prefixed attributes match a declaration or
wildcard by the namespace their prefix binds. A prefix with no declaration in scope leaves the whole name as an
attribute in no namespace.

``xsi:type`` names the type an element is validated against: a QName resolved in the element's namespace scope that
names a built-in type or a type of the schema's target namespace. On a declared element the named type must derive from
the declared type by methods that neither the declaration's ``block`` (else the schema's ``blockDefault``) nor the
declared type's ``block`` excludes; an element assessed laxly takes the named type as it is. ``xsi:nil`` is allowed only
on a ``nillable`` declaration. A nil element has no element or character children and its declaration no ``fixed``
value; its attributes are still checked, and it takes no ``default``. An element with no character or element children
is validated against its declaration's ``fixed`` or ``default`` value, read by the type it has, ``xsi:type`` included.
Mixed content under a ``fixed`` value holds no child element and, unless empty, exactly that text. A declaration cannot
have both, and with either its type must be simple, have simple content, or have mixed content that can be empty. A
``default`` or ``fixed`` value on an element or attribute must be valid for its type, a QName resolved in the
declaration's namespace scope, and ``xs:ID`` or a type derived from it takes neither. An element reference takes
neither, an attribute cannot have both, and an attribute takes a ``default`` only with ``use="optional"``. An attribute
reference to a declaration with a ``fixed`` value takes no ``default``, and a ``fixed`` value of its own must equal the
declaration's, compared as enumeration values are. ``xsi:schemaLocation`` and ``xsi:noNamespaceSchemaLocation`` are
ignored: the validator never loads another schema. An element declared ``abstract`` is invalid wherever it appears, and
so is an element whose type is an abstract complex type, unless ``xsi:type`` names a concrete type derived from it. A
global element stands in for every head its ``substitutionGroup`` chain reaches, unless the head's ``block`` excludes
substitution or a method its type derives by; a member without a type of its own takes its head's. A complex type whose
content is empty and not mixed accepts no character data, whitespace included.

Compiling a RELAX NG schema raises :class:`ValueError` for a grammar the RELAX NG specification forbids: a ``<ref>``
with no ``name`` attribute (section 4.10), a reference cycle whose expansion never passes through an ``element``
(section 4.19), and an ``interleave`` whose branches can match an element with the same name or can both match text
(section 7.4). The message names the offending ``define`` or construct. The check compares name classes, so an
``anyName`` or ``nsName`` that overlaps the name class of another branch is a conflict. It looks through each ``<ref>``,
counts a ``mixed`` as text, and, when any part of a name says ``combine="interleave"``, checks every part against the
parts before it, as section 4.17 joins them all by ``interleave``. Once the interleave check has done about 33 million
steps of work, compilation raises :class:`ValueError` with ``RELAX NG grammar too large to check interleave branches``.
Validating against a legal but ambiguous ``choice`` or ``interleave`` takes memory bounded by the schema size, not by
the number of child elements.

A RELAX NG ``include`` or ``externalRef`` reads its ``href`` from disk when the schema compiles, resolved against
``base_url`` and any ``xml:base`` (sections 4.5 to 4.7). Compilation raises :class:`ValueError` when the schema
references a file without a ``base_url``, when an ``href`` carries a fragment, names a remote URL or a UNC path, or
resolves outside ``include_root``, when an ``xml:base`` gives a base URI longer than 8,192 characters, when references
form a loop, when one schema follows more than 1,024 references or reads more than 8 MiB through them, when an
``externalRef`` loads something other than a pattern or an ``include`` something other than a ``grammar``, and when an
``include`` overrides a ``start`` or ``define`` the included grammar does not have. A file that cannot be read raises
:class:`OSError`.

Each join onto a non-ASCII base URI counts the length of that URI's authority, the part URL joining normalizes, against
a shared budget. Compilation raises :class:`ValueError` after 262,144 characters plus 32 per character in the schema and
the files read so far.

Compiling an XSD schema raises :class:`ValueError` for a reference that does not resolve -- an ``xs:element``,
``xs:group``, ``xs:attribute``, or ``xs:attributeGroup`` ``ref``, an element or attribute ``type``, an extension or
restriction ``base``, or an ``xs:list`` ``itemType`` or ``xs:union`` ``memberTypes`` name whose QName names no built-in
or declared component -- and the message names the unresolved QName. The QName resolves in its element's namespace
scope, an unprefixed one in the default namespace if one is declared. Built-in types are in the XML Schema namespace and
declared components in the target namespace. The compiler reads no other schema document, ``xs:import`` included, so a
name in any other namespace, or with an undeclared prefix, does not resolve. The same error covers a reference cycle
among ``xs:group`` refs, ``xs:attributeGroup`` refs, complex-type derivations, or simple-type restrictions, and any
chain of the first three longer than 100 hops. It also covers ``xs:group`` refs that, with each referenced group put in
place of its ref, nest the schema 400 levels or deeper, and a complex type whose ``xs:group``, ``xs:attributeGroup``,
and base-type references expand to more than 20,000 particles and attribute declarations. The same error covers a
``substitutionGroup`` whose QName names no global element of the target namespace, sits on a local declaration, closes a
cycle or chains more than 100 heads, a member whose type does not derive from its head's type within the head's
``final``, and a type derived from a base, or used in an ``xs:list`` or ``xs:union``, by a method the base's ``final``
(else the schema's ``finalDefault``) names, a simple type's ``extension`` included. A schema that declares an
``xs:unique``, ``xs:key``, or ``xs:keyref`` identity constraint raises it too, because the validator does not enforce
the constraint and would accept documents that break it. An ``xs:group`` particle without a ``ref`` compiles and matches
no content. A value of an ``xs:list`` type is checked item by item against the item type, and the length facets of a
restricted list count its items. A value of an ``xs:union`` type is checked against each member type until one accepts
it. The compiler also raises :class:`ValueError` for an ``xs:complexContent`` or ``xs:simpleContent`` without an
``xs:extension`` or ``xs:restriction``, an ``xs:restriction`` without a ``base`` attribute, unless a simple type's
restriction holds an inline ``xs:simpleType``, a simple type's restriction with both, an ``xs:simpleContent`` extension
that holds a facet or an inline ``xs:simpleType``, an ``xs:list`` without exactly one item type, an ``xs:union`` without
a member type, a list or union that leads back to itself through its item or member types, one that nests such types
more than 100 deep, and one that lets a value try more than 1,000 member checks. Each atomic member costs at least one
check. Each pattern costs one check. Each restriction costs one check per 20 enumeration values, rounded up. Inherited
restrictions count too. A nested list or single-member union adds one check.

Compiling an XSD schema raises :class:`ValueError` for a content model that breaks Unique Particle Attribution (XSD 1.0
section 3.8.6, cos-nonambig): after any run of children, the particle that takes the next one must follow from its
expanded name alone. Two element particles of one name, an element particle beside a wildcard that admits its namespace,
and two wildcards that admit a namespace in common fail when one run of children can reach both, and the message names
the complex type, or the element whose anonymous type it is, and the element. A particle that refers to a substitution
group head admits the head and every member that may stand in for it, abstract declarations excepted, as XSD 1.0 section
3.3.6 leaves them out of the substitution group. An extension's first particles meet every place its base can end. A
group reference stands for the group's own particles, so a group referenced twice in one model adds no second particle.
A counted particle reads as that many copies of one particle: an ``a`` with ``minOccurs="2" maxOccurs="3"`` followed by
an optional ``a`` breaks the rule after the second ``a``, while with ``maxOccurs="2"`` it does not. A particle that
takes no child -- ``maxOccurs="0"``, an empty ``xs:choice``, an ``xs:any`` with ``namespace=""``, a reference to an
abstract head without members -- competes with nothing, and neither does a particle reached only past one that takes no
complete run. Validation reads the model the same way: a child only an abstract declaration names fails the content
model, and is reported as abstract too. A group definition no content model reaches is not checked, though the anonymous
types of its local elements are. A run of children can leave two places of one particle open, when a counted particle's
rounds can end after different children or two references reach one group. Take a sequence that occurs exactly twice,
holding an optional ``c`` and a ``d`` with ``maxOccurs="2"``, followed by a ``c``: after two ``d`` one round or both may
be done, so the next ``c`` may start a round or follow them. The check misses such a clash through one group that two
references reach after the same children: that model compiles, and validation tries both places. A model with such a
count is also searched over every open place, within 16 steps for each particle, its groups' and base's included, plus
65,536 steps, drawn from a share of 32 steps for each element of the schema plus about a million. Past either, the model
compiles with the check of one place at a time and validation tries both places: such rounds after a repeated choice of
about 1,100 names, or after 20 types that each repeat a choice of 300 names before such rounds. Each group definition
and complex type has an allowance of its own: 16 steps and 96 bytes of scratch memory for each particle of its own
model, plus 65,536 steps and 1 MiB. Nesting and wide models reach it early: 26 nested optional sequences of 20 elements
(about 30 KB), 20 nested ``maxOccurs="2"`` sequences of 20, about 2,500 optional siblings in one sequence, a choice of
about 4,000 elements, an ``xs:all`` of about 3,200 members, or about 1,100 optional group references. A model past it
compiles unchecked, as does every type that uses it as a group or a base, and the check goes on with the other models,
so a clash elsewhere still fails whether it is defined before or after. A backstop for the whole check, 32 steps and 96
bytes for each element of the schema and 1 KiB for each model, plus about a million steps and 4 MiB, stops it for the
rest of the schema. Models that each stay inside their allowance still reach it: a clash in a type that follows 15 types
of 24 nested optional sequences of 20 (434 KB), or 164 types of 8 such levels (1.6 MB), compiles unchecked. Documents
validate as they would after a passing check.

Matching an XSD content model can leave several possible positions for the next child. Checking a particle against such
a set costs one step per position; checking it at a single position is free. One validation call allows 1,000,000 steps,
plus 512 for each child in the models it matches. Exhausting this budget raises :class:`ValueError`. Reduce nested
repeats whose alternatives consume different numbers of children.

.. autoclass:: XMLSchema
    :members:
    :inherited-members:

.. autoclass:: RelaxNG
    :members:
    :inherited-members:

.. autoclass:: ValidationResult
    :members:

.. autoclass:: ValidationError
    :members:

.. autoexception:: SchemaValidationError
    :members:
