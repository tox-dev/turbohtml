############
 Validation
############

.. currentmodule:: turbohtml.validate

turbohtml validates XML against two schema languages -- XSD 1.0 and RELAX NG -- reusing the tree
:func:`turbohtml.parse_xml` already builds. The whole engine lives in the C core; :class:`XMLSchema` and
:class:`RelaxNG` are thin typed shims that compile a schema into a capsule once and hand each instance document to the
extension. This page explains the two designs and why they differ.

********************************
 Two engines, one instance tree
********************************

Both languages describe the same thing -- which elements, attributes, and text an XML document may contain -- but they
express it differently, so the validator uses the algorithm each language is built for rather than forcing one shape on
both.

**XSD** is a grammar of named declarations: global elements and types, referenced by name, with content models
(``sequence`` / ``choice`` / ``all`` and ``minOccurs`` / ``maxOccurs``) and a rich datatype-and-facet layer on the
leaves. The engine compiles a symbol table of the global declarations and then *interprets the schema tree directly*: it
walks the instance element against its declaration, matching a content model with an NFA-style reachable-position set so
repetition needs no backtracking, and resolving each leaf to a built-in datatype plus the facets gathered up its
restriction chain, or to the item type of an ``xs:list`` or the member types of an ``xs:union``. Namespaces resolve from
the in-scope ``xmlns`` declarations, so ``targetNamespace`` and ``elementFormDefault="qualified"`` validate correctly.
The compiler resolves each reference up front and raises :class:`ValueError` for a ``ref``, ``type``, ``base``,
``itemType``, or ``memberTypes`` that names no component, for a cycle through ``group``, ``attributeGroup``, or
complex-type derivation, for an identity constraint the validator does not enforce, for an ``xs:all`` group outside a
complex type's content model, for an ``xs:all`` that occurs more than once, and for an extension that adds particles to
an ``xs:all`` content model, for an ``xs:group`` whose ``xs:all``, ``xs:sequence``, or ``xs:choice`` declares
``minOccurs`` or ``maxOccurs``, for a named ``xs:group`` that holds none of them, for a particle whose ``minOccurs`` is
greater than its ``maxOccurs``, for a content model that gives elements of one name different types, counting its
groups, its extension base, and substitution group members (Element Declarations Consistent), and for a content model in
which two particles could take the same child (Unique Particle Attribution). A schema with such a gap fails to compile,
so it cannot accept a document it was written to reject. The consistency check shares one table of names per group, type
and substitution group, and compares two tables once however many content models meet both, so its cost grows with the
schema. Content models that each meet many tables in a mix of their own can still multiply that cost, so the check stops
with a :class:`ValueError` once it has spent about 32 steps for each element of the schema, plus a fixed million,
instead of compiling in time that grows with the square of the schema. The attribution check reads a content model as
the Glushkov automaton of XSD 1.0 Appendix H: a state is the set of particles that may take the next child, and no state
may hold two particles that admit one expanded name. It builds the states right to left in one hash table with an undo
log, so a run of optional particles costs a probe per particle rather than one per pair, and it reads a group or an
extended base once, keeping the particles it starts with and those it can end with for every reference. Unlike the
consistency check, it gives up rather than fail, one content model at a time. Each group definition and complex type may
spend 16 steps and 96 bytes of scratch memory for each particle of its own model, plus a fixed 65,536 steps and 1 MiB.
Nesting and wide models use that up fast: 26 nested optional sequences of 20 elements each (about 30 KB of schema)
exhaust it, as do 20 nested ``maxOccurs="2"`` sequences of 20, about 2,500 optional elements in one sequence, a choice
of about 4,000 elements, an ``xs:all`` of about 3,200 members, or about 1,100 optional group references in a row. Such a
model compiles unchecked, and so does every type that uses it as a group or a base, since the check cannot tell what
follows them; the check goes on with the next model, so a clash elsewhere in the schema still fails wherever it is
defined. A model's cost follows its own particles, but not only them: looking a name up past eight group tables walks
every table that lists the name, so it grows with the other groups of the schema, and what an earlier model already
worked out, such as a substitution group's members or whether two references clash, is not paid for again. The whole
check also has a backstop of 32 steps and 96 bytes for each element of the schema and 1 KiB for each model, plus about a
million steps and 4 MiB; past it the check stops for the rest of the schema. Models well inside their own allowance
reach it too: a clash in a type that follows 15 types of 24 nested optional sequences of 20 elements (434 KB of schema),
or 164 types of 8 such levels (1.6 MB), goes unchecked. Validating a document never relies on the check, so an unchecked
model validates as it would without it, but it is no longer refused when two of its particles can take the same child.

**RELAX NG** is a pattern algebra -- ``element``, ``attribute``, ``group``, ``choice``, ``interleave``, ``oneOrMore``,
``text``, ``data``, ``value``, ``list``, and ``ref`` -- and it is validated by James Clark's *derivative* algorithm
(`"An algorithm for RELAX NG validation" <https://www.thaiopensource.com/relaxng/derivative.html>`_). The schema
compiles to that algebra, and validation takes the *derivative* of the pattern with respect to each start tag,
attribute, text run, and end tag: the pattern that remains after consuming one piece of the document. This is what makes
``interleave`` fall out for free -- the derivative of ``interleave(p1, p2)`` over an element is the choice of advancing
either side -- with no backtracking. Smart constructors absorb ``notAllowed`` and ``empty``, each validation hash-conses
the residual patterns, and ``choice`` drops a branch it already holds, so the residual of an ambiguous grammar stays
bounded where it would otherwise double on each child. When a ``oneOrMore`` could either continue its current round or
start a new one, and the rest of the current round matches nothing a new round would not, validation keeps only the new
round, so repeating an ``interleave`` of optional children costs time linear in the number of children. A ``group`` with
a nullable first operand does the same when the branch that starts its second operand matches nothing the other branch
does, so nested ``group`` pairs of optional elements keep one branch per level. A shared ``define`` does not cost time
that doubles with each reference: once an event has used its step allowance, which scales with the schema size, each
shared ``define`` is evaluated at most once per event. The residual still holds one alternative for each place the
document so far can have reached, and a content model that reaches one element through many places, or nested elements
that each do, multiplies those places. Validation therefore caps a residual at a number of alternatives that grows with
the schema: at least 24 for each element of the schema, counting each ``define`` once, and never fewer than 256. A
validation that would pass the cap raises :class:`ValueError` instead of spending time and memory that grow
exponentially with the schema. Places under the cap can still cost more work per event than the schema's size, so each
start tag, attribute, text run, and list token may also spend at most eight work units for each alternative the cap
allows, a unit being one step of merging residual choices or one shared pattern evaluated past the step allowance. An
event that spends more raises the same :class:`ValueError`. The events of one validation also share a total: 2,048 units
for each event, the allowance of the smallest cap, plus twice what one event may spend. A document whose events spend
more in total raises the same :class:`ValueError`, so a content model that keeps every event just under its own limit
cannot make the cost of each element of a long document grow with the schema. The compiler enforces the specification's
schema restrictions: it raises :class:`ValueError` for a ``<ref>`` with no name, for a reference cycle that never
crosses an ``element``, and for an ``interleave`` whose branches compete for an element name or for text. It also raises
for a ``group`` or ``interleave`` whose attributes have overlapping names, and for an ``anyName`` or ``nsName``
attribute outside ``oneOrMore`` or ``zeroOrMore`` within its element.

A RELAX NG schema can span files through ``include`` and ``externalRef``. The compiler resolves both as the
specification's simplification steps describe: each ``href`` resolves against the element's base URI, the referenced
document loses its annotations and resolves its own references, then the compiler grafts its tree in place, an
``externalRef`` as the pattern it names and an ``include`` as a ``div`` holding the included grammar with its overridden
``start`` and ``define`` components removed. The grafted tree keeps its own ``datatypeLibrary`` scope and inherits the
referrer's ``ns``, so one compiled grammar comes out and validation never reads a file. Files load through the same
resolver as ``xsl:import``: ``include_root`` confines each read, symlinks included, and the compiler reports a loop by
its chain of paths.

****************
 Why the C core
****************

The datatype and facet layer is where validation spends its time: every leaf value is checked against a lexical space
(is ``2020-13-40`` a date?) and then against its constraining facets (``minInclusive``, ``pattern``, ``length``, ...).
Doing that in the extension -- over the code-point buffers the parser already produced, with a compact Thompson-NFA
matcher for the ``pattern`` facet -- keeps a schema check close to the cost of the parse it follows, rather than a
second pass in Python. The compiler rejects a RELAX NG schema whose refs recurse without an element in between, so the
derivative does not see such a grammar and cannot overflow the stack on it. Compilation and validation start with an
iterative tree-depth scan. A schema or instance nested 400 levels or deeper raises :class:`RecursionError` before a
recursive grammar walk starts, including on small worker-thread stacks. Both validators then descend the instance
recursively for a fixed number of levels and with an explicit stack of open elements below them, so the C stack a
validation needs does not grow with how deep the document nests. The compiler walks the schema the same way, so neither
how deep a schema nests nor a chain of group, type or ``ref`` references through it grows the C stack it needs. The
recursive content-model matchers, the RELAX NG derivative and the XML Schema particle matcher, still recurse once per
level, so they check the thread's C stack before each level and raise :class:`RecursionError` when it is nearly spent.
On Linux, macOS and Windows a small worker thread thus gets that error for a schema its stack cannot hold, not a crash.

***********************
 What a result carries
***********************

:meth:`~XMLSchema.validate` returns a :class:`ValidationResult`: a ``valid`` flag and a tuple of
:class:`ValidationError` records. Each error carries a ``message``, the document-order ``path`` that locates the node, a
source ``line`` (``0`` when the tree carries no positions), and a coarse ``type`` -- ``"structure"`` for a content-model
or attribute violation, ``"datatype"`` for a value outside its type's lexical space, and ``"facet"`` for a value that
fails a constraining facet. A RELAX NG failure is localized to the single element whose content or name the schema
rejects, so the path points at the offending node rather than the document root.

.. seealso::

    :doc:`/how-to/validating` for the task recipes and :doc:`/reference/validate` for the full API.
