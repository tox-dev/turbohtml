"""
turbohtml.transform: XSLT 1.0 transformation, the job ``lxml.etree.XSLT`` does.

Parse an XSLT stylesheet as XML with :func:`turbohtml.parse_xml`; use any parsed tree as the source document.
:class:`Transform` compiles the stylesheet and applies it to a source, mirroring lxml's compile-once, apply-many shape::

    from turbohtml import parse_xml
    from turbohtml.transform import Transform

    style = parse_xml(stylesheet_source)
    convert = Transform(style)
    result = convert(parse_xml(document_source))

The whole transform runs in the C extension, reusing turbohtml's XPath 1.0 engine for every match pattern and select
expression. It covers XSLT 1.0: ``xsl:template`` (match, name, mode, priority), ``xsl:apply-templates``,
``xsl:call-template``, ``xsl:for-each``, ``xsl:if``, ``xsl:choose``, ``xsl:value-of``, ``xsl:copy``/``xsl:copy-of``,
``xsl:element``/``xsl:attribute``/``xsl:text``, ``xsl:variable``/``xsl:param``, ``xsl:sort``, multi-level
``xsl:number``, ``xsl:key`` and the ``key()`` function, ``xsl:strip-space``/``xsl:preserve-space``,
``xsl:attribute-set``, ``xsl:namespace-alias``, ``xsl:import`` with import precedence, ``xsl:fallback``, simplified
stylesheets, ``cdata-section-elements`` and the ``xml``/``html``/``text`` output methods (html is auto-selected for a
null-namespace ``html`` document element). The documented boundaries are locale-aware ``xsl:sort`` collation (a locale
layer turbohtml does not carry) and ``id()`` over DTD-declared IDs (no DTD layer).

``base_url`` supplies the stylesheet path or file URL used to resolve each ``xsl:import``. Disable imports for an
untrusted stylesheet, or constrain them to ``import_root``. The libxslt XSLT 1.0 Recommendation test corpus covers the
processor (see ``tests/conformance/test_xslt_conformance.py``).
"""

from __future__ import annotations

__lazy_modules__ = [f"{__spec__.parent}._html"]  # ty: ignore[missing-union-attribute]  # imported modules have a spec

from typing import TYPE_CHECKING, Final

from ._html import (
    xpath_literal,
    xslt_compile,
    xslt_resolve_imports,
    xslt_transform,
)

if TYPE_CHECKING:
    from pathlib import Path

    from ._html import Node


_DEFAULT_OPERATION_LIMIT: Final[int] = 100_000_000


def transform(  # ruff:ignore[too-many-parameters]  # keep the public import options and mirror Transform
    stylesheet: Node,
    source: Node,
    /,
    *,
    base_url: str | None = None,
    allow_imports: bool = True,
    import_root: str | Path | None = None,
    operation_limit: int = _DEFAULT_OPERATION_LIMIT,
    **params: str,
) -> str:
    """
    Apply an XSLT 1.0 stylesheet to a source document in one call.

    Equivalent to constructing and calling :class:`Transform`; retain a :class:`Transform` when one stylesheet applies
    to many documents so it is compiled once.

    :param stylesheet: the stylesheet, a tree parsed with :func:`turbohtml.parse_xml`.
    :param source: the document to transform, a parsed tree.
    :param base_url: the stylesheet's path or file URL, against which ``xsl:import`` hrefs resolve; required only when
        the stylesheet imports.
    :param allow_imports: set to :data:`False` when a stylesheet must not read other files.
    :param import_root: when set, imported files must resolve inside this directory, including through nested imports.
    :param operation_limit: maximum operations per call. Set to zero to disable the limit for trusted stylesheets.
    :param params: top-level ``xsl:param`` values, each an XPath expression string; pass text through
        :func:`strparam`.
    :raises TypeError: if ``stylesheet`` or ``source`` is not a parsed node, ``base_url`` or ``import_root`` is not a
        str, an os.PathLike or None, or a parameter value is not a str.
    :raises ValueError: if the operation limit is negative or the transform exceeds it.
    :returns: the transformed document serialized under the stylesheet's ``xsl:output`` method.
    """
    return Transform(
        stylesheet,
        base_url=base_url,
        allow_imports=allow_imports,
        import_root=import_root,
        operation_limit=operation_limit,
    )(source, **params)


class Transform:
    """
    A compiled XSLT 1.0 stylesheet, callable over source documents (lxml's ``etree.XSLT``).

    :param stylesheet: the stylesheet, a tree parsed with :func:`turbohtml.parse_xml`.
    :param base_url: the stylesheet's path or file URL, against which ``xsl:import`` hrefs resolve; required only when
        the stylesheet imports.
    :param allow_imports: set to :data:`False` when a stylesheet must not read other files.
    :param import_root: when set, imported files must resolve inside this directory, including through nested imports.
    :param operation_limit: maximum operations per call, counting instructions, template calls, selected nodes, the
        work of the stylesheet's XPath expressions and the result tree they build. Set to zero to disable the limit for
        trusted stylesheets.
    :raises TypeError: if ``stylesheet`` is not a parsed node, or ``base_url`` or ``import_root`` is not a str, an
        os.PathLike or None.
    """

    __slots__ = ("_compiled",)

    def __init__(
        self,
        stylesheet: Node,
        *,
        base_url: str | None = None,
        allow_imports: bool = True,
        import_root: str | Path | None = None,
        operation_limit: int = _DEFAULT_OPERATION_LIMIT,
    ) -> None:
        """Compile an immutable stylesheet snapshot."""
        self._compiled = xslt_compile(
            stylesheet,
            xslt_resolve_imports(stylesheet, base_url, allow_imports, import_root),
            operation_limit,
        )

    def __call__(self, source: Node, /, **params: str) -> str:
        """
        Transform a source document and return the serialized result.

        :param source: the document to transform, a parsed tree.
        :param params: top-level ``xsl:param`` values, each an XPath expression string; wrap a plain string in
            :func:`strparam` (``convert(doc, title=strparam(title))``) so its quotes cannot end the literal.
        :raises TypeError: if ``source`` is not a parsed node or a parameter value is not a str.
        :raises ValueError: if the transform exceeds the operation limit or the result tree memory limit, the stylesheet
            or an expression is malformed, a referenced key or named template is undeclared, or the html output method
            would write a processing instruction that holds ``>``.
        :raises RuntimeError: on an ``xsl:message`` with ``terminate="yes"``.
        :returns: the transformed document serialized under the stylesheet's ``xsl:output`` method.
        """
        return xslt_transform(self._compiled, source, params or None)


def strparam(value: str, /) -> str:
    """
    Quote a string as an XPath string literal, for passing text as an ``xsl:param`` value.

    A parameter value is an XPath expression, so an unquoted or hand-quoted string that holds a quote runs as a query
    over the source document. The literal this returns reads back as ``value`` whatever quotes it holds.

    :param value: the text the stylesheet should receive.
    :raises TypeError: if ``value`` is not a str.
    :returns: an XPath expression that evaluates to ``value``.
    """
    return xpath_literal(value)


__all__ = [
    "Transform",
    "strparam",
    "transform",
]
