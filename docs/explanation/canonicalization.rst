######################
 Canonical XML (c14n)
######################

A digital signature signs bytes, but XML is written many ways that mean the same thing: attributes reorder, empty
elements self-close or not, whitespace and namespace declarations move around. `Canonical XML
<https://www.w3.org/TR/xml-c14n>`_ fixes a single byte string for a given document so that a signature computed by one
party verifies for another. :meth:`~turbohtml.Node.canonicalize` produces that byte string from a turbohtml tree.

*****************
 What c14n fixes
*****************

The canonical form pins every degree of freedom the serializer otherwise has:

- **Attribute order.** Namespace declarations come first (the default ``xmlns`` before prefixed ones), then the
  attributes sorted by namespace URI and, within a URI, by local name. A no-namespace attribute sorts before any
  namespaced one.
- **Namespace minimization.** A namespace declaration is emitted only where it enters scope, never redundantly
  redeclared on a descendant that inherits the same binding.
- **Empty elements.** Every element is a start-end pair -- ``<br></br>``, never ``<br/>`` -- so the self-closing choice
  cannot change the bytes.
- **Character references.** In text, only ``&``, ``<``, ``>`` and a carriage return take a reference; in an attribute
  value, ``&``, ``<``, ``"`` and the tab/newline/carriage-return controls do. Everything else, including non-ASCII, is
  emitted as literal UTF-8, so the output is a UTF-8 octet stream ready to hash.
- **Dropped constructs.** The document type declaration is dropped, and comments are dropped unless the with-comments
  variant is chosen. A character XML 1.0 forbids (a C0 control other than tab, newline and carriage return, a surrogate,
  U+FFFE or U+FFFF) is dropped from text, CDATA sections and attribute values.

****************************
 Inclusive versus exclusive
****************************

`Inclusive canonicalization <https://www.w3.org/TR/xml-c14n>`_ carries every in-scope namespace declaration down to a
subtree's apex, so a signed fragment stays verifiable even lifted out of its document. `Exclusive canonicalization
<https://www.w3.org/TR/xml-exc-c14n>`_ instead renders only the namespaces a subtree *visibly uses* -- its element and
attribute names -- so an ancestor declaration the subtree never references is dropped. Exclusive form is what enveloped
signatures use, because it stays stable when the signed element moves between documents that declare unrelated
namespaces around it. ``inclusive_ns_prefixes`` re-admits specific ancestor prefixes to the apex when a subtree needs
them despite not naming them.

Exclusive form declares a namespace again on each element that uses it below an ancestor that does not, so a namespace
URI declared once above many elements is written once per element. In either form, a child written in place of an
element left out for its name also carries that element's declarations. The rest of the output funds these repeated
declarations as it funds the copies in inner XML output: 32 characters of declaration for each character written
otherwise, on top of a 65,536-character base. A declaration written on the element that carries it costs nothing.
:meth:`~turbohtml.Node.canonicalize` raises :class:`ValueError` when a long namespace URI above many short elements
would outgrow that. Ordinary documents stay far inside the ratio: an OOXML relationships declaration repeated on every
``<r:id>`` costs 6 characters for each other character.

**********************************
 Complete subtrees, not node-sets
**********************************

The c14n specifications are written over an arbitrary *node-set* -- a document with some nodes filtered out -- and their
subtlest rules (how an apex inherits ``xml:`` attributes from excluded ancestors) exist to handle that filtering.
turbohtml canonicalizes a **complete subtree**: a node and every descendant, nothing removed. For a complete subtree,
Canonical XML 1.1 inherits ``xml:lang`` and ``xml:space`` from excluded ancestors, but not ``xml:id`` or arbitrary
``xml:`` attributes. It resolves the apex's ``xml:base`` against those of excluded ancestors, preserving relative parent
segments when the result has no absolute base. Both rules can change the apex's output when ``version="1.1"``.

********************************
 An HTML infoset, canonicalized
********************************

turbohtml parses HTML, not arbitrary namespaced XML, so the namespace axis it canonicalizes is the one the WHATWG tree
carries: HTML elements are in no namespace, SVG and MathML carry their default namespace, and an ``xlink:`` tag or
attribute name binds the xlink prefix on the element that uses it. That is exactly the infoset the
:class:`~turbohtml.Html` ``xml=True`` serialization emits, so for a tree without ``xmlns`` or ``xmlns:`` attributes of
its own and whose attribute names XML can spell, canonicalizing it with the default options and canonicalizing a reparse
of its XML serialization agree. An ``xmlns:foo`` binding on an HTML element is rendered where a name in the subtree uses
``foo``, as it is for a parsed XML tree; a binding nothing in the subtree uses is dropped unless
``inclusive_ns_prefixes`` lists its prefix, and a relative namespace URI in a rendered binding raises
:class:`ValueError`. An element or attribute whose prefix nothing declares is left out, as the XML serialization leaves
it out. An ``xmlns`` attribute does not change an HTML element's namespace.

***********************
 Conformance validated
***********************

The output is checked byte-for-byte against `libxml2's own c14n test corpus
<https://github.com/GNOME/libxml2/tree/c8eaf2236ff16667970f96f3f01e119c99d38ab2/test/c14n>`_ -- the W3C c14n/c14n11
example documents and the xmldsig "merlin" interop vectors that libxml2 and lxml gate on -- in
``tests/conformance/test_c14n_conformance.py``. Of the 73 cases, the 9 that live in the HTML infoset (the c14n 1.0,
with-comments and 1.1 example documents free of node-set filtering, DTD typing and arbitrary namespaces) match exactly;
the other 64 exercise the XPath node-set subsetting, arbitrary XML namespaces and DTD attribute typing turbohtml scopes
out, and are recorded as expected mismatches with a per-case reason.
