"""
XSD (XML Schema) and RELAX NG schema validation for parsed XML documents.

:class:`XMLSchema` and :class:`RelaxNG` mirror lxml's ``etree.XMLSchema`` and
``etree.RelaxNG``: construct one from schema text (or a parsed schema document), then
call :meth:`~XMLSchema.validate` on a document parsed with :func:`turbohtml.parse_xml`.
The schema compiles once in the C core; each validation walks the instance tree there
and returns a :class:`ValidationResult` -- a ``valid`` flag plus a tuple of
:class:`ValidationError` records locating every violation. The Python layer only shapes
the input and wraps the C result; every datatype, facet, content-model, and RELAX NG
derivative check runs in the extension.
"""

from __future__ import annotations

__lazy_modules__ = [
    "itertools",
    f"{__spec__.parent}._html",  # ty: ignore[missing-union-attribute]  # imported modules have a spec
]

from itertools import starmap
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple

from ._html import Element, Node, schema_compile, schema_validate

if TYPE_CHECKING:
    from pathlib import Path

    from ._html import Document


class _Schema:
    # Shared machinery for the two schema languages; not instantiated directly.
    def __init__(self, compiled: object) -> None:
        self._compiled: Final = compiled

    def is_valid(self, document: Document | Node) -> bool:
        """
        Whether the document satisfies the schema.

        :param document: the parsed document or element to check.
        :returns: whether the document satisfies the schema.
        :raises TypeError: if the document is neither a document nor an element, such as a ``Text`` child.
        :raises ValueError: if a RELAX NG content model is too ambiguous to validate.
        """
        return schema_validate(self._compiled, document, collect_errors=False)[0]

    def assert_valid(self, document: Document | Node) -> None:
        """
        Validate the document, raising :class:`SchemaValidationError` with the errors when it is invalid.

        :param document: the parsed document or element to check.
        :raises SchemaValidationError: if the document is invalid.
        :raises TypeError: if the document is neither a document nor an element, such as a ``Text`` child.
        :raises ValueError: if a RELAX NG content model is too ambiguous to validate.
        """
        result = self.validate(document)
        if not result.valid:
            raise SchemaValidationError(result.errors)

    def validate(self, document: Document | Node) -> ValidationResult:
        """
        Validate a parsed document (or element), returning the full :class:`ValidationResult`.

        :param document: the parsed document or element to check.
        :returns: the validation outcome, its verdict and the errors found.
        :raises TypeError: if the document is neither a document nor an element, such as a ``Text`` child.
        :raises ValueError: if a RELAX NG content model is too ambiguous to validate.
        """
        valid, errors = schema_validate(self._compiled, document)
        return ValidationResult(valid, tuple(starmap(ValidationError, errors)))


class SchemaValidationError(Exception):
    """Raised by :meth:`XMLSchema.assert_valid` / :meth:`RelaxNG.assert_valid` when a document is invalid."""

    def __init__(self, errors: tuple[ValidationError, ...]) -> None:
        """
        Carry the ``errors`` the failed validation produced, the first of which becomes the message.

        :param errors: the errors the failed validation produced.
        :raises TypeError: if ``errors`` is not a tuple of :class:`ValidationError`.
        """
        if not isinstance(errors, tuple):
            msg = f"errors must be a tuple of ValidationError, not {type(errors).__name__}"
            raise TypeError(msg)
        if strays := [type(error).__name__ for error in errors if not isinstance(error, ValidationError)]:
            msg = f"errors must hold only ValidationError, not {strays[0]}"
            raise TypeError(msg)
        self.errors = errors
        super().__init__(errors[0].message if errors else "document is invalid")


class ValidationResult(NamedTuple):
    """
    The outcome of validating a document: a ``valid`` flag and the errors found, the first 1,000 at most.

    The result is truthy exactly when the document is valid, so ``if schema.validate(doc):``
    reads naturally.

    :param valid: whether the document is valid.
    :param errors: the errors found, empty when the document is valid.
    """

    valid: bool
    errors: tuple[ValidationError, ...]

    def __bool__(self) -> bool:
        """
        Whether the document is valid, so the result reads as a truth value.

        :returns: whether the document is valid.
        """
        return self.valid


class ValidationError(NamedTuple):
    """
    One schema violation.

    :param message: a human-readable description of what failed.
    :param path: the ``/root/child`` document-order path of the offending node; a name longer than 64 characters is
        cut there and ends in a horizontal ellipsis (U+2026).
    :param line: the 1-based source line of the node, or ``0`` when unknown.
    :param type: the violation category -- ``"structure"``, ``"datatype"``, or ``"facet"``.
    """

    message: str
    path: str
    line: int
    type: str


class XMLSchema(_Schema):
    """
    A compiled XSD 1.0 schema.

    :raises ValueError: when the schema is malformed, its root is not ``xs:schema``, a ``ref``/``type``/``base``
        does not resolve, a group, attribute-group, or type-derivation reference forms a cycle or a chain over 100
        hops, group references nest the schema 400 levels or deeper once each group stands in place of its ``ref``,
        the references of one complex type expand to more than 20,000 particles and attribute declarations, or an
        ``xs:unique``/``xs:key``/``xs:keyref`` identity constraint is declared.
    :raises TypeError: when the source is neither a str nor a parsed node.
    """

    def __init__(self, source: str | Node) -> None:
        """
        Compile the schema once; every validation reuses the result.

        :param source: the schema as XSD text, or a schema document or element parsed with :func:`turbohtml.parse_xml`;
            an element embedded in another document, such as a WSDL, keeps the namespace declarations of its ancestors.
        """
        super().__init__(schema_compile(0, _text(source)))


def _text(source: str | Node) -> str:
    if isinstance(source, str):
        return source
    if isinstance(source, Element):
        return _with_ancestor_namespaces(source)
    if isinstance(source, Node):
        return source.serialize()
    msg = f"source must be a str or a parsed Node, not {type(source).__name__}"
    raise TypeError(msg)


def _with_ancestor_namespaces(element: Element) -> str:
    # The schema's QNames, its element names included, resolve against every namespace declaration in scope, the
    # ancestors' as well. Serialized alone the element drops those, so its start tag gains each one it lacks.
    declared = {name for name in element.attrs if _declares_namespace(name)}
    inherited: list[str] = []
    ancestor = element.parent
    while isinstance(ancestor, Element):
        for name, value in ancestor.attrs.items():
            if _declares_namespace(name) and name not in declared and isinstance(value, str):
                declared.add(name)
                inherited.append(f' {name}="{value.translate(_ATTRIBUTE_ESCAPES)}"')
        ancestor = ancestor.parent
    text = element.serialize()
    cut = len(element.tag) + 1
    return f"{text[:cut]}{''.join(inherited)}{text[cut:]}"


def _declares_namespace(name: str) -> bool:
    return name == "xmlns" or name.startswith("xmlns:")


# a parser normalizes a literal tab, line feed or carriage return in an attribute value to a space
_ATTRIBUTE_ESCAPES: Final[MappingProxyType[int, str]] = MappingProxyType(
    str.maketrans({"&": "&amp;", "<": "&lt;", '"': "&quot;", "\t": "&#9;", "\n": "&#10;", "\r": "&#13;"})
)


class RelaxNG(_Schema):
    """
    A compiled RELAX NG schema (XML syntax).

    :raises ValueError: when the schema is malformed or breaks a RELAX NG restriction (a nameless ``<ref>``, a cycle
        that never crosses an ``element``, overlapping ``interleave`` branches), the interleave check exceeds its work
        limit, the schema references a file without a ``base_url``, follows more than 1,024 references or reads more
        than 8 MiB through them, or a reference escapes ``include_root``, carries a fragment, loops, loads the wrong
        kind of pattern, or overrides a component the included grammar lacks.
    :raises OSError: when a referenced file cannot be read.
    :raises TypeError: when the source is neither a str nor a parsed node, or ``base_url`` or ``include_root`` is not a
        str, an os.PathLike or None.
    """

    def __init__(
        self, source: str | Node, *, base_url: str | None = None, include_root: str | Path | None = None
    ) -> None:
        """
        Compile the schema, reading the files it references, once; every validation reuses the result.

        :param source: the schema as RELAX NG text, or a schema document or element parsed with
            :func:`turbohtml.parse_xml`; an embedded element keeps the namespace declarations of its ancestors.
        :param base_url: the schema's path or file URL, against which each ``include`` and ``externalRef`` href resolves
            (after any ``xml:base``); required only when the schema references other files.
        :param include_root: when set, referenced files must resolve inside this directory, including through nested
            references.
        """
        super().__init__(schema_compile(1, _text(source), base_url, include_root))


__all__ = [
    "RelaxNG",
    "SchemaValidationError",
    "ValidationError",
    "ValidationResult",
    "XMLSchema",
]
