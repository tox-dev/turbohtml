from __future__ import annotations

import base64
import json
import random
import re
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # the test runs a fixed command in a subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from timeit import repeat
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, TypeAlias, cast

import pytest
from bench.ci import benchmarks
from bench.core import OPERATIONS
from bench.operations import INPUTS

from turbohtml import Element, Node, Text, parse, parse_xml
from turbohtml.validate import RelaxNG, SchemaValidationError, ValidationResult, XMLSchema

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    import lxml.etree
    from traced_bytes import PeakBytes
    from work_steps import WorkSteps

    from turbohtml import Document


_XS: Final[str] = 'xmlns:xs="http://www.w3.org/2001/XMLSchema"'


@pytest.mark.parametrize(
    ("type_name", "value"),
    [
        pytest.param("xs:string", "anything at all", id="string"),
        pytest.param("xs:normalizedString", "a b", id="normalizedString"),
        pytest.param("xs:token", "  a   b  ", id="token"),
        pytest.param("xs:boolean", "true", id="boolean-true"),
        pytest.param("xs:boolean", "0", id="boolean-0"),
        pytest.param("xs:decimal", "-3.14", id="decimal"),
        pytest.param("xs:integer", "-42", id="integer"),
        pytest.param("xs:int", "2147483647", id="int-max"),
        pytest.param("xs:long", "-9223372036854775808", id="long-min"),
        pytest.param("xs:short", "-32768", id="short"),
        pytest.param("xs:byte", "127", id="byte"),
        pytest.param("xs:nonNegativeInteger", "0", id="nonNegativeInteger"),
        pytest.param("xs:nonNegativeInteger", "-0", id="nonNegativeInteger-minus-zero"),
        pytest.param("xs:nonNegativeInteger", "-000", id="nonNegativeInteger-minus-zeros"),
        pytest.param("xs:positiveInteger", "1", id="positiveInteger"),
        pytest.param("xs:nonPositiveInteger", "0", id="nonPositiveInteger"),
        pytest.param("xs:negativeInteger", "-1", id="negativeInteger"),
        pytest.param("xs:unsignedLong", "18446744073709551615", id="unsignedLong-max"),
        pytest.param("xs:unsignedInt", "4294967295", id="unsignedInt"),
        pytest.param("xs:unsignedShort", "65535", id="unsignedShort"),
        pytest.param("xs:unsignedByte", "255", id="unsignedByte"),
        pytest.param("xs:float", "1.5e10", id="float"),
        pytest.param("xs:double", "INF", id="double-inf"),
        pytest.param("xs:double", "-INF", id="double-neg-inf"),
        pytest.param("xs:double", "NaN", id="double-nan"),
        pytest.param("xs:date", "2020-01-31", id="date"),
        pytest.param("xs:date", "-0044-03-15Z", id="date-bce-tz"),
        pytest.param("xs:dateTime", "2020-01-31T12:00:00.5Z", id="dateTime"),
        pytest.param("xs:time", "23:59:59+01:00", id="time-tz"),
        pytest.param("xs:time", "23:59:59-14:00", id="time-tz-14"),
        pytest.param("xs:dateTime", "2020-01-31T12:00:00+13:59", id="dateTime-tz-13-59"),
        pytest.param("xs:duration", "-P1Y2M3DT4H5M6S", id="duration"),
        pytest.param("xs:anyURI", "http://x/ y", id="anyURI"),
        pytest.param("xs:QName", "xml:foo", id="qname"),
        pytest.param("xs:NCName", "foo_bar", id="ncname"),
        pytest.param("xs:Name", ":foo.bar-1", id="name"),
        pytest.param("xs:NMTOKEN", "123:abc", id="nmtoken"),
        pytest.param("xs:language", "en-US", id="language"),
        pytest.param("xs:hexBinary", "0aFF", id="hexBinary"),
        pytest.param("xs:base64Binary", "aGVsbG8=", id="base64Binary"),
        pytest.param("xs:base64Binary", "QQ ==", id="base64Binary-b04-before-two-pads"),
        pytest.param("xs:base64Binary", "AAE=", id="base64Binary-b16-before-one-pad"),
        pytest.param("xs:base64Binary", "AAAB", id="base64Binary-no-pad"),
        pytest.param("xs:anySimpleType", "éè", id="anySimpleType-unicode"),
        pytest.param("xs:ID", "abc", id="ID"),
        pytest.param("xs:ENTITY", "a.b", id="ENTITY"),
        pytest.param("xs:gYear", "-0044Z", id="gYear-bce-tz"),
        pytest.param("xs:gYear", "2000-01:00", id="gYear-offset"),
        pytest.param("xs:gYear", "12000", id="gYear-five-digits"),
        pytest.param("xs:gYear", "0200", id="gYear-four-digits-leading-zero"),
        pytest.param("xs:date", "-12000-01-01", id="date-bce-five-digits"),
        pytest.param("xs:gYearMonth", "2000-12", id="gYearMonth"),
        pytest.param("xs:gMonth", "--12+01:00", id="gMonth-offset"),
        pytest.param("xs:gMonthDay", "--02-29", id="gMonthDay-leap-day"),
        pytest.param("xs:gDay", "---31Z", id="gDay"),
    ],
)
def test_builtin_datatype_valid(type_name: str, value: str) -> None:
    assert check(typed(type_name), f"<v>{value}</v>").valid


def check(schema: str, xml: str) -> ValidationResult:
    return XMLSchema(schema).validate(parse_xml(xml))


def typed(type_name: str) -> str:
    return f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'


def test_xsd_simple_type_reports_stack_limit(
    schema_stack_guard: Callable[[int | str], None],
) -> None:  # pragma: no cover  # C coverage builds only
    schema_stack_guard(2)
    with pytest.raises(RecursionError, match="schema validation needs more C stack"):
        check(typed("xs:string"), "<v>hello</v>")


@pytest.mark.parametrize(
    ("factory", "source"),
    [
        pytest.param(XMLSchema, typed("xs:string"), id="xsd"),
        pytest.param(
            RelaxNG, '<element xmlns="http://relaxng.org/ns/structure/1.0" name="v"><text/></element>', id="relaxng"
        ),
    ],
)
def test_schema_compile_entry_reports_stack_limit(
    schema_stack_guard: Callable[[int | str], None], factory: Callable[[str], object], source: str
) -> None:  # pragma: no cover  # C coverage builds only
    schema_stack_guard(7)
    with pytest.raises(RecursionError, match="schema compilation needs more C stack"):
        factory(source)


def test_schema_stack_guard_rejects_non_integer(
    schema_stack_guard: Callable[[int | str], None],
) -> None:  # pragma: no cover  # C coverage builds only
    with pytest.raises(TypeError):
        schema_stack_guard("invalid")


@pytest.mark.parametrize(
    ("type_name", "value"),
    [
        pytest.param("xs:boolean", "yes", id="boolean"),
        pytest.param("xs:decimal", "1.2.3", id="decimal"),
        pytest.param("xs:integer", "1.0", id="integer"),
        pytest.param("xs:int", "2147483648", id="int-overflow"),
        pytest.param("xs:short", "40000", id="short-overflow"),
        pytest.param("xs:byte", "-129", id="byte-underflow"),
        pytest.param("xs:positiveInteger", "0", id="positiveInteger"),
        pytest.param("xs:negativeInteger", "0", id="negativeInteger"),
        pytest.param("xs:unsignedByte", "256", id="unsignedByte"),
        pytest.param("xs:nonNegativeInteger", "-1", id="nonNegativeInteger"),
        pytest.param("xs:unsignedInt", "-0", id="unsignedInt-minus-zero"),
        pytest.param("xs:unsignedByte", "-0", id="unsignedByte-minus-zero"),
        pytest.param("xs:double", "1.0e", id="double-bad-exp"),
        pytest.param("xs:float", "abc", id="float"),
        pytest.param("xs:date", "2020-13-01", id="date-bad-month"),
        pytest.param("xs:date", "2020-01-40", id="date-bad-day"),
        pytest.param("xs:dateTime", "2020-01-01 12:00:00", id="dateTime-space"),
        pytest.param("xs:time", "25:00:00", id="time-bad-hour"),
        pytest.param("xs:dateTime", "2000-01-01T00:00:00+15:00", id="dateTime-timezone-past-14"),
        pytest.param("xs:time", "12:00:00-14:01", id="time-timezone-past-14"),
        pytest.param("xs:date", "2000-01-01-23:59", id="date-timezone-past-14"),
        pytest.param("xs:gYear", "2000+14:30", id="gYear-timezone-past-14"),
        pytest.param("xs:duration", "P", id="duration-empty"),
        pytest.param("xs:QName", "a:b:c", id="qname"),
        pytest.param("xs:NCName", "has:colon", id="ncname"),
        pytest.param("xs:NMTOKEN", "has space", id="nmtoken"),
        pytest.param("xs:language", "toolonglang", id="language"),
        pytest.param("xs:hexBinary", "0aF", id="hexBinary-odd"),
        pytest.param("xs:base64Binary", "a===", id="base64-badpad"),
        pytest.param("xs:base64Binary", "QR==", id="base64-bits-past-octet-before-two-pads"),
        pytest.param("xs:base64Binary", "QR ==", id="base64-bits-past-octet-before-spaced-pads"),
        pytest.param("xs:base64Binary", "AAB=", id="base64-bits-past-octet-before-one-pad"),
        pytest.param("xs:base64Binary", "AA B=", id="base64-bits-past-octet-after-space"),
        pytest.param("xs:ID", "1abc", id="ID-digit-start"),
        pytest.param("xs:IDREF", "a:b", id="IDREF-colon"),
        pytest.param("xs:ENTITY", "has space", id="ENTITY-space"),
        pytest.param("xs:ENTITY", "", id="ENTITY-empty"),
        pytest.param("xs:NOTATION", "a:b:c", id="NOTATION-two-colons"),
        pytest.param("xs:NOTATION", "a:", id="NOTATION-empty-local"),
        pytest.param("xs:gYear", "", id="gYear-empty"),
        pytest.param("xs:gYear", "20", id="gYear-short"),
        pytest.param("xs:gYear", "2000-01", id="gYear-month"),
        pytest.param("xs:gYear", "0000", id="gYear-zero"),
        pytest.param("xs:gYear", "-0000Z", id="gYear-negative-zero"),
        pytest.param("xs:gYearMonth", "0000-01", id="gYearMonth-year-zero"),
        pytest.param("xs:dateTime", "0000-01-01T00:00:00", id="dateTime-year-zero"),
        pytest.param("xs:gYear", "02000", id="gYear-five-digits-leading-zero"),
        pytest.param("xs:gYear", "-02000", id="gYear-bce-five-digits-leading-zero"),
        pytest.param("xs:gYearMonth", "02000-01", id="gYearMonth-five-digits-leading-zero"),
        pytest.param("xs:date", "02000-01-01", id="date-five-digits-leading-zero"),
        pytest.param("xs:dateTime", "00001-01-01T00:00:00", id="dateTime-five-digits-leading-zero"),
        pytest.param("xs:gYearMonth", "20-01", id="gYearMonth-short-year"),
        pytest.param("xs:gYearMonth", "2000", id="gYearMonth-no-month"),
        pytest.param("xs:gYearMonth", "2000/12", id="gYearMonth-separator"),
        pytest.param("xs:gYearMonth", "2000-13", id="gYearMonth-month"),
        pytest.param("xs:gYearMonth", "2000-12x", id="gYearMonth-bad-timezone"),
        pytest.param("xs:gMonth", "--1", id="gMonth-short"),
        pytest.param("xs:gMonth", "x-12", id="gMonth-no-dash"),
        pytest.param("xs:gMonth", "-x12", id="gMonth-second-dash"),
        pytest.param("xs:gMonth", "--00", id="gMonth-zero"),
        pytest.param("xs:gMonth", "--12x", id="gMonth-bad-timezone"),
        pytest.param("xs:gMonthDay", "--02", id="gMonthDay-short"),
        pytest.param("xs:gMonthDay", "x-02-29", id="gMonthDay-no-dash"),
        pytest.param("xs:gMonthDay", "-x02-29", id="gMonthDay-second-dash"),
        pytest.param("xs:gMonthDay", "--02x29", id="gMonthDay-separator"),
        pytest.param("xs:gMonthDay", "--13-01", id="gMonthDay-month"),
        pytest.param("xs:gMonthDay", "--02-32", id="gMonthDay-day"),
        pytest.param("xs:gMonthDay", "--02-30", id="gMonthDay-february-30"),
        pytest.param("xs:gMonthDay", "--04-31", id="gMonthDay-april-31"),
        pytest.param("xs:gMonthDay", "--02-29x", id="gMonthDay-bad-timezone"),
        pytest.param("xs:gDay", "--15", id="gDay-short"),
        pytest.param("xs:gDay", "x--15", id="gDay-first-dash"),
        pytest.param("xs:gDay", "-x-15", id="gDay-second-dash"),
        pytest.param("xs:gDay", "--x15", id="gDay-third-dash"),
        pytest.param("xs:gDay", "---32", id="gDay-day"),
        pytest.param("xs:gDay", "---15x", id="gDay-bad-timezone"),
        pytest.param("xs:IDREFS", "1a b", id="IDREFS-invalid-item"),
        pytest.param("xs:ENTITIES", "a 1b", id="ENTITIES-invalid-item"),
    ],
)
def test_builtin_datatype_invalid(type_name: str, value: str) -> None:
    result = check(typed(type_name), f"<v>{value}</v>")
    assert not result.valid
    assert result.errors[0].type == "datatype"


@pytest.mark.parametrize(
    ("type_name", "value", "valid"),
    [
        pytest.param("xs:date", "2023-02-28", True, id="date-february-last-day"),
        pytest.param("xs:date", "2023-02-30", False, id="date-february-30"),
        pytest.param("xs:date", "2023-04-31", False, id="date-april-31"),
        pytest.param("xs:date", "2023-12-31", True, id="date-december-31"),
        pytest.param("xs:date", "2024-02-29", True, id="date-leap-day"),
        pytest.param("xs:date", "2023-02-29", False, id="date-common-year-february-29"),
        pytest.param("xs:date", "1900-02-29", False, id="date-century-not-leap"),
        pytest.param("xs:date", "2000-02-29", True, id="date-400-year-leap"),
        pytest.param("xs:date", "0000-02-29", False, id="date-year-zero"),
        pytest.param("xs:date", "-0004-02-29", True, id="date-bce-leap"),
        pytest.param("xs:date", "-0001-02-29", False, id="date-bce-common"),
        pytest.param("xs:date", f"1{'0' * 66}2024-02-29", True, id="date-long-leap-by-last-digits"),
        pytest.param("xs:date", f"1{'0' * 66}2023-02-29", False, id="date-long-common-by-last-digits"),
        pytest.param("xs:date", f"1{'0' * 400}-02-29", True, id="date-long-leap"),
        pytest.param("xs:date", f"1{'0' * 399}1-02-29", False, id="date-long-common"),
        pytest.param("xs:date", "2023-02-30Z", False, id="date-zoned-february-30"),
        pytest.param("xs:dateTime", "2023-02-30T12:00:00", False, id="dateTime-february-30"),
        pytest.param("xs:dateTime", "2023-09-31T00:00:00+01:00", False, id="dateTime-september-31"),
        pytest.param("xs:dateTime", "2024-02-29T23:59:59Z", True, id="dateTime-leap-day"),
        pytest.param("xs:dateTime", "2023-02-29T00:00:00", False, id="dateTime-common-year-february-29"),
    ],
)
def test_builtin_date_calendar_day(type_name: str, value: str, *, valid: bool) -> None:
    assert check(typed(type_name), f"<v>{value}</v>").valid is valid


@pytest.mark.parametrize(
    ("facets", "base", "value", "ok"),
    [
        pytest.param('<xs:enumeration value="a"/><xs:enumeration value="b"/>', "xs:string", "a", True, id="enum-ok"),
        pytest.param('<xs:enumeration value="a"/>', "xs:string", "c", False, id="enum-bad"),
        pytest.param('<xs:pattern value="[A-Z]{2}\\d+"/>', "xs:string", "AB12", True, id="pattern-ok"),
        pytest.param('<xs:pattern value="[A-Z]{2}\\d+"/>', "xs:string", "A1", False, id="pattern-bad"),
        pytest.param('<xs:length value="3"/>', "xs:string", "abc", True, id="length-ok"),
        pytest.param('<xs:length value="3"/>', "xs:string", "ab", False, id="length-bad"),
        pytest.param('<xs:minLength value="2"/>', "xs:string", "a", False, id="minLength-bad"),
        pytest.param('<xs:maxLength value="2"/>', "xs:string", "abc", False, id="maxLength-bad"),
        pytest.param('<xs:length value="2"/>', "xs:hexBinary", "0A0b", True, id="length-hex-octets"),
        pytest.param('<xs:length value="4"/>', "xs:hexBinary", "0A0b", False, id="length-hex-not-characters"),
        pytest.param('<xs:maxLength value="1"/>', "xs:hexBinary", "0A", True, id="maxLength-hex-octets"),
        pytest.param('<xs:minLength value="2"/>', "xs:hexBinary", "0A", False, id="minLength-hex-octets"),
        pytest.param('<xs:length value="1"/>', "xs:base64Binary", "AQ==", True, id="length-base64-two-pads"),
        pytest.param('<xs:length value="2"/>', "xs:base64Binary", "AQ E=", True, id="length-base64-space-one-pad"),
        pytest.param('<xs:length value="3"/>', "xs:base64Binary", "AQID", True, id="length-base64-no-pad"),
        pytest.param('<xs:maxLength value="2"/>', "xs:base64Binary", "AQID", False, id="maxLength-base64-octets"),
        pytest.param('<xs:minInclusive value="0"/>', "xs:int", "0", True, id="minInclusive-ok"),
        pytest.param('<xs:minInclusive value="1"/>', "xs:int", "0", False, id="minInclusive-bad"),
        pytest.param('<xs:maxInclusive value="10"/>', "xs:int", "11", False, id="maxInclusive-bad"),
        pytest.param('<xs:minExclusive value="0"/>', "xs:int", "0", False, id="minExclusive-bad"),
        pytest.param('<xs:maxExclusive value="10"/>', "xs:int", "10", False, id="maxExclusive-bad"),
        pytest.param('<xs:minInclusive value="-2.5"/>', "xs:double", "NaN", False, id="minInclusive-nan"),
        pytest.param('<xs:maxInclusive value="7.5"/>', "xs:double", "NaN", False, id="maxInclusive-nan"),
        pytest.param('<xs:minExclusive value="3"/>', "xs:float", "NaN", False, id="minExclusive-nan"),
        pytest.param('<xs:maxExclusive value="9"/>', "xs:float", "NaN", False, id="maxExclusive-nan"),
        pytest.param('<xs:minInclusive value="-2.5"/>', "xs:double", "INF", True, id="minInclusive-infinity"),
        pytest.param('<xs:maxInclusive value="7.5"/>', "xs:double", "-INF", True, id="maxInclusive-negative-infinity"),
        pytest.param('<xs:maxInclusive value="7.5"/>', "xs:double", "INF", False, id="maxInclusive-infinity"),
        pytest.param('<xs:minExclusive value="3"/>', "xs:float", "-INF", False, id="minExclusive-negative-infinity"),
        pytest.param('<xs:whiteSpace value="collapse"/>', "xs:double", "NaN", True, id="unbounded-nan"),
        pytest.param('<xs:minInclusive value="NaN"/>', "xs:double", "NaN", True, id="minInclusive-nan-bound-nan"),
        pytest.param('<xs:minInclusive value="NaN"/>', "xs:float", "NaN", True, id="minInclusive-nan-bound-float-nan"),
        pytest.param('<xs:maxInclusive value="NaN"/>', "xs:double", "NaN", True, id="maxInclusive-nan-bound-nan"),
        pytest.param('<xs:minExclusive value="NaN"/>', "xs:double", "NaN", False, id="minExclusive-nan-bound-nan"),
        pytest.param('<xs:maxExclusive value="NaN"/>', "xs:float", "NaN", False, id="maxExclusive-nan-bound-nan"),
        pytest.param('<xs:minExclusive value="3"/>', "xs:double", "5", True, id="minExclusive-double-above"),
        pytest.param('<xs:maxExclusive value="9"/>', "xs:float", "2", True, id="maxExclusive-float-below"),
        pytest.param('<xs:minInclusive value="NaN"/>', "xs:double", "5", False, id="minInclusive-nan-bound-finite"),
        pytest.param('<xs:maxInclusive value="NaN"/>', "xs:double", "INF", False, id="maxInclusive-nan-bound-inf"),
        pytest.param(
            '<xs:minInclusive value="NaN"/><xs:maxInclusive value="5"/>',
            "xs:double",
            "NaN",
            False,
            id="nan-min-inclusive-and-finite-max-inclusive",
        ),
        pytest.param(
            '<xs:minInclusive value="NaN"/><xs:maxInclusive value="NaN"/>',
            "xs:double",
            "NaN",
            True,
            id="nan-min-and-max-inclusive",
        ),
        pytest.param('<xs:totalDigits value="6"/>', "xs:decimal", "123456.0", True, id="totalDigits-zero"),
        pytest.param('<xs:fractionDigits value="2"/>', "xs:decimal", "1.500", True, id="fractionDigits-zero"),
        pytest.param('<xs:totalDigits value="3"/>', "xs:decimal", "1234", False, id="totalDigits-bad"),
        pytest.param('<xs:fractionDigits value="1"/>', "xs:decimal", "1.23", False, id="fractionDigits-bad"),
        pytest.param('<xs:fractionDigits value="2"/>', "xs:decimal", "1.2", True, id="fractionDigits-ok"),
        pytest.param('<xs:whiteSpace value="collapse"/>', "xs:string", "  a  ", True, id="whiteSpace-collapse"),
        pytest.param(
            '<xs:maxLength value="9007199254740993"/>', "xs:string", "abc", True, id="maxLength-beyond-double"
        ),
        pytest.param(
            '<xs:minLength value="9007199254740993"/>', "xs:string", "abc", False, id="minLength-beyond-double"
        ),
        pytest.param('<xs:length value="4294967299"/>', "xs:string", "abc", False, id="length-beyond-int"),
        pytest.param(
            '<xs:maxLength value="99999999999999999999"/>', "xs:string", "abc", True, id="maxLength-beyond-ssize"
        ),
        pytest.param(
            '<xs:minLength value="-99999999999999999999"/>',
            "xs:string",
            "abc",
            True,
            id="minLength-negative-beyond-ssize",
        ),
        pytest.param('<xs:maxLength value=" 3 "/>', "xs:string", "abc", True, id="maxLength-surrounded-by-space"),
        pytest.param('<xs:maxLength value="+3"/>', "xs:string", "abc", True, id="maxLength-plus-sign"),
        pytest.param('<xs:maxLength value="3.7"/>', "xs:string", "abcd", False, id="maxLength-fraction-ignored"),
        pytest.param('<xs:maxLength value="abcd"/>', "xs:string", "ab", False, id="maxLength-not-a-number"),
        pytest.param('<xs:maxLength value="   "/>', "xs:string", "abc", False, id="maxLength-blank-reads-zero"),
        pytest.param('<xs:minLength value="-1"/>', "xs:string", "", True, id="minLength-negative"),
        pytest.param(
            '<xs:totalDigits value="9007199254740993"/>', "xs:decimal", "1" * 20, True, id="totalDigits-beyond-double"
        ),
        pytest.param(
            '<xs:fractionDigits value="9007199254740993"/>',
            "xs:decimal",
            "1.5",
            True,
            id="fractionDigits-beyond-double",
        ),
    ],
)
def test_facets(
    facets: str,
    base: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # a pytest parametrize value, not a boolean-trap call site
    assert check(restricted(facets, base), f"<v>{value}</v>").valid is ok


def restricted(facets: str, base: str = "xs:string") -> str:
    return (
        f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType>'
        f'<xs:restriction base="{base}">{facets}</xs:restriction></xs:simpleType></xs:element></xs:schema>'
    )


@pytest.mark.parametrize(
    ("kind", "bound", "value"),
    [
        pytest.param("duration", "P{}9Y", "P1Y", id="duration"),
        pytest.param("duration", "PT1.1{}1S", "PT1.1S", id="duration-fraction"),
        pytest.param("dateTime", "2026-01-01T00:00:00.1{}", "2026-01-01T00:00:00", id="date-time"),
        pytest.param("dateTime", "2026-01-01T00:00:00.1{}1", "2026-01-01T00:00:00.1", id="date-time-fraction"),
    ],
)
def test_validation_does_not_rescan_padded_bounds(work_steps: WorkSteps, kind: str, bound: str, value: str) -> None:
    document = parse_xml(f"<v>{value}</v>")

    def validate(padding: int) -> Callable[[], bool]:
        minimum = bound.format("0" * padding)
        schema = XMLSchema(restricted(f'<xs:minInclusive value="{minimum}"/>', f"xs:{kind}"))
        assert not schema.is_valid(document)
        return partial(schema.is_valid, document)

    work_steps.assert_within(validate(40_000), validate(0), factor=2)


@pytest.mark.parametrize(
    ("base", "facet", "bound", "value", "ok"),
    [
        pytest.param("xs:date", "minInclusive", "1990-01-01", "1989-12-31", False, id="date-min-inclusive-below"),
        pytest.param("xs:date", "minInclusive", "1990-01-01", "1990-01-01", True, id="date-min-inclusive-equal"),
        pytest.param("xs:date", "minInclusive", "1990-01-01", "2777-07-07", True, id="date-min-inclusive-above"),
        pytest.param("xs:date", "maxInclusive", "2060-12-31", "0950-05-05", True, id="date-max-inclusive-below"),
        pytest.param("xs:date", "maxInclusive", "2060-12-31", "2060-12-31", True, id="date-max-inclusive-equal"),
        pytest.param("xs:date", "maxInclusive", "2060-12-31", "2777-07-07", False, id="date-max-inclusive-above"),
        pytest.param("xs:date", "minExclusive", "1990-01-01", "1989-12-31", False, id="date-min-exclusive-below"),
        pytest.param("xs:date", "minExclusive", "1990-01-01", "1990-01-01", False, id="date-min-exclusive-equal"),
        pytest.param("xs:date", "minExclusive", "1990-01-01", "1990-01-02", True, id="date-min-exclusive-above"),
        pytest.param("xs:date", "maxExclusive", "2060-12-31", "2060-12-30", True, id="date-max-exclusive-below"),
        pytest.param("xs:date", "maxExclusive", "2060-12-31", "2060-12-31", False, id="date-max-exclusive-equal"),
        pytest.param("xs:date", "maxExclusive", "2060-12-31", "2061-01-01", False, id="date-max-exclusive-above"),
        pytest.param("xs:date", "maxInclusive", "2024-02-29", "2024-03-01", False, id="date-leap-day"),
        pytest.param("xs:date", "maxInclusive", "2100-02-28", "2100-03-01", False, id="date-century-not-leap"),
        pytest.param("xs:date", "minInclusive", "-0044-03-15", "-0045-01-01", False, id="date-bce-below"),
        pytest.param("xs:date", "minInclusive", "-0044-03-15", "0001-01-01", True, id="date-bce-above"),
        pytest.param("xs:date", "maxInclusive", "2060-12-31", f"-1{'0' * 70}-01-01", True, id="date-long-bce-below"),
        pytest.param("xs:date", "minInclusive", "-0044-03-15", f"-1{'0' * 70}-01-01", False, id="date-long-bce-under"),
        pytest.param("xs:date", "maxInclusive", "2060-12-31", f"1{'0' * 70}-01-01", False, id="date-long-year"),
        pytest.param("xs:date", "maxInclusive", "2060-12-31", f"1{'0' * 400}-01-01", False, id="date-huge-year"),
        pytest.param("xs:date", "maxInclusive", " 2060-12-31\n", "2060-12-31", True, id="date-bound-space"),
        pytest.param("xs:date", "maxInclusive", " 2060-12-31\n", "2061-01-01", False, id="date-bound-space-above"),
        pytest.param("xs:date", "minInclusive", "1990-01-01Z", "1990-01-01-02:00", True, id="date-zone-west"),
        pytest.param("xs:date", "minInclusive", "1990-01-01Z", "1990-01-01+02:00", False, id="date-zone-east"),
        pytest.param("xs:date", "minInclusive", "1990-01-01", "1990-01-02Z", True, id="date-zoned-above-unzoned"),
        pytest.param("xs:date", "maxInclusive", "1990-01-02Z", "1990-01-01", True, id="date-unzoned-below-zoned"),
        pytest.param("xs:date", "minInclusive", "1990-01-01", "1990-01-01Z", False, id="date-zoned-unordered-min"),
        pytest.param("xs:date", "maxInclusive", "1990-01-01", "1990-01-01Z", False, id="date-zoned-unordered-max"),
        pytest.param(
            "xs:dateTime", "maxInclusive", "2060-12-31T23:59:59", "2777-07-07T00:00:00", False, id="dateTime-above"
        ),
        pytest.param(
            "xs:dateTime", "maxInclusive", "2060-12-31T23:59:59", "2060-12-31T23:59:59", True, id="dateTime-equal"
        ),
        pytest.param(
            "xs:dateTime", "maxInclusive", "2060-12-31T23:59:59", "2060-12-31T23:59:59.000", True, id="dateTime-zeros"
        ),
        pytest.param(
            "xs:dateTime",
            "maxInclusive",
            "2060-12-31T23:59:59",
            "2060-12-31T23:59:59.0000000000000000001",
            False,
            id="dateTime-fraction-above",
        ),
        pytest.param(
            "xs:dateTime",
            "minInclusive",
            "1990-01-01T00:00:00.5",
            "1990-01-01T00:00:00.25",
            False,
            id="dateTime-fraction",
        ),
        pytest.param(
            "xs:dateTime",
            "minInclusive",
            "1990-01-01T00:00:00.5",
            "1990-01-01T00:00:00",
            False,
            id="dateTime-no-fraction",
        ),
        pytest.param(
            "xs:dateTime",
            "maxInclusive",
            "1990-01-01T12:00:00.5Z",
            "1990-01-01T13:00:00.49+01:00",
            True,
            id="dateTime-zone",
        ),
        pytest.param(
            "xs:dateTime",
            "maxExclusive",
            "2000-01-16T12:00:00Z",
            "2000-01-15T12:00:00",
            True,
            id="dateTime-unzoned-below",
        ),
        pytest.param(
            "xs:dateTime", "maxExclusive", "2000-01-01T12:00:00Z", "2000-01-01T12:00:00", False, id="dateTime-unordered"
        ),
        pytest.param("xs:time", "maxInclusive", "17:00:00", "23:59:59", False, id="time-above"),
        pytest.param("xs:time", "minInclusive", "09:00:00", "12:00:00", True, id="time-inside"),
        pytest.param("xs:time", "maxInclusive", "17:00:00", "17:00:00.001", False, id="time-fraction-above"),
        pytest.param("xs:time", "minInclusive", "09:00:00Z", "10:30:00+02:00", False, id="time-zone-below"),
        pytest.param("xs:time", "minInclusive", "09:00:00Z", "08:00:00-02:00", True, id="time-zone-above"),
        pytest.param("xs:duration", "maxInclusive", "P30D", "P77Y", False, id="duration-above"),
        pytest.param("xs:duration", "maxInclusive", "P30D", "P29DT23H59M59S", True, id="duration-below"),
        pytest.param("xs:duration", "maxInclusive", "P1Y", "P12M", True, id="duration-year-is-twelve-months"),
        pytest.param("xs:duration", "maxInclusive", "P1D", "PT24H", True, id="duration-day-is-24-hours"),
        pytest.param("xs:duration", "maxInclusive", "P1D", "PT1441M", False, id="duration-minutes-above"),
        pytest.param("xs:duration", "maxExclusive", "P32D", "P1M", True, id="duration-month-below-32-days"),
        pytest.param("xs:duration", "minExclusive", "P27D", "P1M", True, id="duration-month-above-27-days"),
        pytest.param("xs:duration", "maxInclusive", "P30D", "P1M", False, id="duration-month-unordered-max"),
        pytest.param("xs:duration", "minInclusive", "P30D", "P1M", False, id="duration-month-unordered-min"),
        pytest.param("xs:duration", "minInclusive", "P0D", "-PT1S", False, id="duration-negative"),
        pytest.param("xs:duration", "minInclusive", "-P1M", "-P27D", True, id="duration-negative-month"),
        pytest.param("xs:duration", "maxInclusive", "P30D", f"P{'0' * 70}100Y", False, id="duration-padded-above"),
        pytest.param("xs:duration", "maxInclusive", "P30D", f"P{'0' * 70}29D", True, id="duration-padded-below"),
        pytest.param("xs:duration", "maxInclusive", "P30D", f"P{'9' * 400}Y", False, id="duration-huge-years"),
        pytest.param("xs:duration", "minInclusive", "P30D", f"P{'9' * 400}D", True, id="duration-huge-days"),
        pytest.param("xs:duration", "maxInclusive", f"P{'9' * 400}D", f"P{'9' * 500}D", False, id="duration-both-huge"),
        pytest.param("xs:duration", "maxInclusive", "PT2S", "PT1.5S", True, id="duration-fraction-below"),
        pytest.param("xs:duration", "maxExclusive", "PT1.5S", "PT1.5S", False, id="duration-fraction-equal"),
        pytest.param("xs:duration", "maxInclusive", "PT1.5S", "PT1.50S", True, id="duration-fraction-trailing-zero"),
        pytest.param("xs:duration", "minExclusive", "PT1.5S", "PT1.25S", False, id="duration-fraction-under-bound"),
        pytest.param("xs:duration", "minExclusive", "PT1.25S", "PT1.5S", True, id="duration-fraction-over-bound"),
        pytest.param(
            "xs:duration",
            "maxInclusive",
            "PT0.1S",
            "PT0.10000000000000001S",
            False,
            id="duration-fraction-beyond-double",
        ),
        pytest.param("xs:duration", "minInclusive", "-PT1S", "-PT1.5S", False, id="duration-negative-fraction-below"),
        pytest.param("xs:duration", "maxInclusive", "-PT1S", "-PT1.5S", True, id="duration-negative-fraction-above"),
        pytest.param("xs:duration", "maxInclusive", "PT0S", "-PT0.5S", True, id="duration-negative-fraction-vs-zero"),
        pytest.param("xs:duration", "minInclusive", "PT0S", "-PT0.0S", True, id="duration-negative-zero-fraction"),
        pytest.param("xs:duration", "maxInclusive", "PT0.5S", "-PT0.0S", True, id="duration-negative-zero-below"),
        pytest.param("xs:duration", "maxExclusive", "PT0S", "-PT0.0S", False, id="duration-negative-zero-equal"),
        pytest.param(
            "xs:duration", "minInclusive", "-PT0.0S", "PT0.5S", True, id="duration-positive-above-negative-zero"
        ),
        pytest.param("xs:duration", "minExclusive", "PT1.50S", "PT1.5S", False, id="duration-fraction-equal-padded"),
        pytest.param(
            "xs:date", "maxInclusive", f"{2**30}-01-01", f"{2**30}-01-02", False, id="date-beyond-double-above"
        ),
        pytest.param(
            "xs:date", "maxInclusive", f"{2**30}-01-01", f"{2**30 - 1}-12-31", True, id="date-beyond-double-below"
        ),
        pytest.param(
            "xs:date", "maxInclusive", f"{2**30}-01-01", f"{2**30}-01-01", False, id="date-beyond-double-equal"
        ),
        pytest.param(
            "xs:dateTime",
            "maxInclusive",
            f"{2**30}-01-01T00:00:00Z",
            f"{2**30}-01-01T00:00:01Z",
            False,
            id="dateTime-beyond-double-above",
        ),
        pytest.param(
            "xs:duration", "maxInclusive", f"PT{2**54}S", f"PT{2**53}S", True, id="duration-beyond-double-below"
        ),
        pytest.param(
            "xs:duration", "maxInclusive", f"PT{2**53}S", f"PT{2**53}S", False, id="duration-beyond-double-equal"
        ),
        pytest.param(
            "xs:duration", "maxInclusive", f"PT{2**53}S", f"PT{2**53 + 1}S", False, id="duration-beyond-double-above"
        ),
        pytest.param("xs:gYear", "minInclusive", "1990", "1989", False, id="gYear-below"),
        pytest.param("xs:gYear", "minInclusive", "1990", "1990", True, id="gYear-equal"),
        pytest.param("xs:gYear", "maxExclusive", "2000", "2000", False, id="gYear-equal-exclusive"),
        pytest.param("xs:gYear", "minInclusive", "-0044", "-0045", False, id="gYear-bce-below"),
        pytest.param("xs:gYear", "minInclusive", "-0044", "0001", True, id="gYear-ce-above-bce"),
        pytest.param("xs:gYear", "maxInclusive", "-0044", "0001", False, id="gYear-ce-above-bce-bound"),
        # Datatypes 3.2.7: "There is no year 0", so 1 BCE, written -0001, ends where 0001 begins
        pytest.param(
            "xs:dateTime",
            "minInclusive",
            "0001-01-01T00:00:00Z",
            "-0001-12-31T20:00:00-05:00",
            True,
            id="dateTime-bce-zoned-into-ce",
        ),
        pytest.param(
            "xs:dateTime",
            "maxExclusive",
            "0001-01-01T00:00:00Z",
            "-0001-12-31T19:00:00-05:00",
            False,
            id="dateTime-bce-zoned-onto-ce",
        ),
        pytest.param(
            "xs:date", "minInclusive", "0001-01-01+10:00", "-0001-12-31-14:00", True, id="date-bce-zoned-onto-ce"
        ),
        pytest.param("xs:gYearMonth", "maxInclusive", "-0001-12", "0001-01", False, id="gYearMonth-ce-after-bce"),
        pytest.param("xs:gYear", "minInclusive", "0001Z", "-0001-14:00", False, id="gYear-bce-a-year-before"),
        pytest.param("xs:gYear", "maxInclusive", "2000-05:00", "2000-14:00", False, id="gYear-zoned-above-utc"),
        pytest.param("xs:gYear", "minInclusive", "2000-05:00", "2000-14:00", True, id="gYear-zoned-later-utc"),
        pytest.param("xs:gYear", "minInclusive", "1990", "1990+14:00", False, id="gYear-unzoned-indeterminate"),
        pytest.param("xs:gYearMonth", "maxInclusive", "2000-02", "2000-02", True, id="gYearMonth-equal"),
        pytest.param("xs:gYearMonth", "minExclusive", "1999-12", "2000-01", True, id="gYearMonth-next-month"),
        pytest.param("xs:gYearMonth", "maxInclusive", "2000-02", "2000-03", False, id="gYearMonth-after"),
        pytest.param("xs:gMonth", "minInclusive", "--12", "--01", False, id="gMonth-below"),
        pytest.param("xs:gMonth", "maxInclusive", "--01", "--12", False, id="gMonth-above"),
        pytest.param("xs:gMonth", "maxInclusive", "--06", "--01Z", True, id="gMonth-zoned-far-below"),
        pytest.param("xs:gMonth", "maxInclusive", "--02", "--02", True, id="gMonth-leap-february"),
        pytest.param("xs:gMonthDay", "minInclusive", "--02-28", "--02-29", True, id="gMonthDay-leap-day-above"),
        pytest.param("xs:gMonthDay", "maxInclusive", "--02-28", "--02-29", False, id="gMonthDay-leap-day-above-bound"),
        pytest.param("xs:gMonthDay", "maxExclusive", "--12-31", "--12-31", False, id="gMonthDay-equal-exclusive"),
        pytest.param("xs:gDay", "maxInclusive", "---31", "---30", True, id="gDay-below"),
        pytest.param("xs:gDay", "minExclusive", "---31", "---01", False, id="gDay-below-exclusive"),
        pytest.param("xs:gDay", "minInclusive", "---15", "---16+14:00", False, id="gDay-indeterminate-offset"),
        pytest.param("xs:gDay", "maxInclusive", "---15", "---15-13:00", False, id="gDay-indeterminate-same-day"),
        pytest.param("xs:gDay", "maxInclusive", "---01", "---01", True, id="gDay-equal"),
    ],
)
def test_ordered_range_facets(
    base: str,
    facet: str,
    bound: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # a pytest parametrize value, not a boolean-trap call site
    assert check(restricted(f'<xs:{facet} value="{bound}"/>', base), f"<v>{value}</v>").valid is ok


@pytest.mark.parametrize(
    ("value", "messages"),
    [
        pytest.param("2035-03-20", [], id="inside"),
        pytest.param("1950-01-01", ["value is below minInclusive", "value is not above minExclusive"], id="below"),
        pytest.param("2070-01-01", ["value is above maxInclusive", "value is not below maxExclusive"], id="above"),
    ],
)
def test_ordered_range_facets_inherited(value: str, messages: list[str]) -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:simpleType name="window"><xs:restriction base="xs:date">'
        '<xs:minInclusive value="1990-01-01"/><xs:maxInclusive value="2060-12-31"/>'
        '<xs:minExclusive value="1989-12-31"/><xs:maxExclusive value="2061-01-01"/>'
        "</xs:restriction></xs:simpleType>"
        '<xs:element name="v"><xs:simpleType><xs:restriction base="window"><xs:pattern value=".*"/></xs:restriction>'
        "</xs:simpleType></xs:element></xs:schema>"
    )
    result = check(schema, f"<v>{value}</v>")
    assert [(error.type, error.message) for error in result.errors] == [("facet", message) for message in messages]


@pytest.mark.parametrize(
    ("pattern", "value", "ok"),
    [
        pytest.param(".", "x", True, id="dot"),
        pytest.param(".", "\n", False, id="dot-no-newline"),
        pytest.param("a|b|c", "b", True, id="alternation"),
        pytest.param("(ab)+", "abab", True, id="group-plus"),
        pytest.param("ab?c", "ac", True, id="optional"),
        pytest.param("a{2,4}", "aaa", True, id="bounded"),
        pytest.param("a{2,4}", "a", False, id="bounded-too-few"),
        pytest.param("a{2,}", "aaaaa", True, id="unbounded-lower"),
        pytest.param("a{3}", "aaa", True, id="exact"),
        pytest.param("[a-c]+", "abc", True, id="class-range"),
        pytest.param(r"a\{2\}", "a{2}", True, id="escaped-braces"),
        pytest.param("[{}]", "{", True, id="braces-in-class"),
        pytest.param(r"a\]", "a]", True, id="escaped-closing-bracket"),
        pytest.param("[a-a]", "a", True, id="class-range-equal-endpoints"),
        pytest.param(r"[\t-\n]", "\t", True, id="class-range-escaped-endpoints"),
        pytest.param("[-a]", "-", True, id="class-leading-hyphen"),
        pytest.param(r"[\^a]", "^", True, id="class-escaped-caret"),
        pytest.param(r"[\[a]", "[", True, id="class-escaped-opening-bracket"),
        pytest.param("[^0-9]+", "abc", True, id="class-negate"),
        pytest.param("[a-z-[aeiou]]", "b", True, id="class-subtract-consonant"),
        pytest.param("[a-z-[aeiou]]", "a", False, id="class-subtract-vowel"),
        pytest.param("[a-z-[aeiou]]", "1", False, id="class-subtract-outside-base"),
        pytest.param("a[b-c-[c]]", "ab", True, id="class-subtract-with-literal-prefix"),
        pytest.param("a[b-c-[c]]", "ac", False, id="class-subtract-with-excluded-suffix"),
        pytest.param("a[b-c-[c]]", "xb", False, id="class-subtract-with-mismatched-prefix"),
        pytest.param("[^a-z-[0-9]]", "!", True, id="negated-class-subtract-punctuation"),
        pytest.param("[^a-z-[0-9]]", "1", False, id="negated-class-subtract-digit"),
        pytest.param("[a-z-[aeiou-[e]]]", "e", True, id="nested-class-subtract-restores-letter"),
        pytest.param("[a-z-[aeiou-[e]]]", "a", False, id="nested-class-subtract-vowel"),
        pytest.param(r"[\w-[\d]]", "a", True, id="builtin-class-subtract-letter"),
        pytest.param(r"[\w-[\d]]", "1", False, id="builtin-class-subtract-digit"),
        pytest.param(r"[\d-[0-9]]", "\u0660", True, id="unicode-digit-subtract-ascii"),
        pytest.param(r"[\d-[0-9]]", "1", False, id="ascii-digit-subtracted"),
        pytest.param("[a-cb-d]", "d", True, id="class-overlapping-ranges-match-their-union"),
        pytest.param("[a-cb-d]", "e", False, id="class-overlapping-ranges-reject-past-their-union"),
        pytest.param("[a-bc-d]", "c", True, id="class-adjacent-ranges-join"),
        pytest.param("[a-bd-e]", "c", False, id="class-ranges-with-a-gap-keep-the-gap"),
        pytest.param("[a-zc-d]", "q", True, id="class-range-inside-a-wider-range"),
        pytest.param("[za-c]", "b", True, id="class-members-out-of-order"),
        pytest.param("[^a-cb-d]", "c", False, id="negated-class-overlapping-ranges-reject-the-union"),
        pytest.param("[^a-cb-d]", "e", True, id="negated-class-overlapping-ranges-accept-past-the-union"),
        pytest.param("[a-z-[b-dc-e]]", "a", True, id="class-subtract-overlapping-ranges-keeps-outside"),
        pytest.param("[a-z-[b-dc-e]]", "c", False, id="class-subtract-overlapping-ranges-drops-inside"),
        pytest.param(
            r"[\p{IsBasicLatin}\P{IsBasicLatin}]", "中", True, id="complementary-blocks-cover-every-character"
        ),
        pytest.param(r"\p{Lu}", "A", True, id="category-uppercase"),
        pytest.param(r"\p{Lu}", "a", False, id="category-uppercase-rejects-lowercase"),
        pytest.param(r"a\p{Lu}", "bA", False, id="category-with-mismatched-prefix"),
        pytest.param(r"\p{Lu}|a", "A", True, id="category-alternative"),
        pytest.param(r"\p{Lu}|a", "a", True, id="category-literal-alternative"),
        pytest.param(r"\p{Lu}|a", "b", False, id="category-alternatives-reject"),
        pytest.param(r"\p{Lu}?", "a", False, id="optional-category-reject"),
        pytest.param(r"\P{Lu}", "a", True, id="complement-category-lowercase"),
        pytest.param(r"\P{Lu}", "A", False, id="complement-category-uppercase"),
        pytest.param(r"\p{L}", "中", True, id="category-all-letters"),
        pytest.param(r"\p{M}", "\u0300", True, id="category-all-marks"),
        pytest.param(r"\p{N}", "²", True, id="category-all-numbers"),
        pytest.param(r"\p{P}", "_", True, id="category-all-punctuation"),
        pytest.param(r"\p{Z}", " ", True, id="category-all-separators"),
        pytest.param(r"\p{S}", "😀", True, id="category-all-symbols"),
        pytest.param(r"\p{C}", "\ue000", True, id="category-all-other"),
        pytest.param(r"\p{Cn}", "\u0378", True, id="category-unassigned"),
        pytest.param(r"\p{Lu}", "\U0001d400", True, id="category-supplementary-uppercase"),
        pytest.param(r"[\p{Lu}a]", "a", True, id="category-class-union-literal"),
        pytest.param(r"[\p{Lu}a]", "A", True, id="category-class-union-property"),
        pytest.param(r"[\p{Lu}a]", "b", False, id="category-class-union-outside"),
        pytest.param(r"[\p{Lu}\d]", "1", True, id="category-class-union-builtin"),
        pytest.param(r"[^\p{Lu}]", "A", False, id="category-negated-class"),
        pytest.param(r"[^a\p{Lu}]", "b", True, id="category-negated-class-with-range"),
        pytest.param(r"[^a\p{Lu}]", "a", False, id="category-negated-class-range-rejects"),
        pytest.param(r"[^a\p{Lu}]", "A", False, id="category-negated-class-property-rejects"),
        pytest.param(r"[\p{L}-[\p{Lu}]]", "a", True, id="category-subtract-uppercase"),
        pytest.param(r"[\p{L}-[\p{Lu}]]", "A", False, id="category-subtract-uppercase-rejects"),
        pytest.param(r"[\p{L}-[\p{Lu}]]", "1", False, id="category-subtract-outside-base"),
        pytest.param(r"[\P{Lu}]", "a", True, id="complement-category-in-class"),
        pytest.param(r"\p{IsBasicLatin}", "A", True, id="block-basic-latin"),
        pytest.param(r"\p{IsBasicLatin}", "é", False, id="block-basic-latin-outside"),
        pytest.param(r"\P{IsBasicLatin}", "é", True, id="complement-block-outside"),
        pytest.param(r"\P{IsBasicLatin}", "A", False, id="complement-block-inside"),
        pytest.param(r"\p{IsLatin-1Supplement}", "é", True, id="block-latin-1-hyphen"),
        pytest.param(r"\p{IsLatin-1Supplement}", "A", False, id="block-latin-1-before"),
        pytest.param(r"\P{IsLatin-1Supplement}", "A", True, id="complement-block-before"),
        pytest.param(r"\P{IsLatin-1Supplement}", "Ā", True, id="complement-block-after"),
        pytest.param(r"\p{IsCJKUnifiedIdeographsExtensionB}", "\U00020000", True, id="block-supplementary-start"),
        pytest.param(r"\p{IsCJKUnifiedIdeographsExtensionB}", "\U0002a6df", True, id="block-supplementary-end"),
        pytest.param(r"\p{IsCJKUnifiedIdeographsExtensionB}", "\U0002a700", False, id="block-supplementary-next"),
        pytest.param(r"\p{IsSupplementaryPrivateUseArea-B}", "\U00100000", True, id="block-highest-range"),
        pytest.param(r"\P{IsSupplementaryPrivateUseArea-B}", "A", True, id="complement-highest-range"),
        pytest.param(r"[\p{IsBasicLatin}]", "A", True, id="block-in-class"),
        pytest.param(r"[a\p{IsGreekandCoptic}]", "\u03b1", True, id="block-class-union"),
        pytest.param(r"[^\p{IsBasicLatin}]", "é", True, id="block-negated-class"),
        pytest.param(r"[\P{IsBasicLatin}A]", "A", True, id="complement-block-class-union"),
        pytest.param(r"[\P{IsBasicLatin}A]", "B", False, id="complement-block-class-outside"),
        pytest.param(r"[\p{L}-[\p{IsBasicLatin}]]", "é", True, id="category-minus-block"),
        pytest.param(r"[\p{L}-[\p{IsBasicLatin}]]", "A", False, id="category-minus-block-rejects"),
        pytest.param(r"\p{IsGreek}", "\u03b1", True, id="legacy-greek-block"),
        pytest.param(r"\P{IsGreek}", "A", True, id="legacy-greek-complement"),
        pytest.param(r"\p{IsCombiningMarksforSymbols}", "\u20d0", True, id="legacy-combining-block"),
        pytest.param(r"\p{IsPrivateUse}", "\ue000", True, id="legacy-private-use-bmp"),
        pytest.param(r"\p{IsPrivateUse}", "\U000f0000", True, id="legacy-private-use-plane-15"),
        pytest.param(r"\p{IsPrivateUse}", "\U00100000", True, id="legacy-private-use-plane-16"),
        pytest.param(r"\p{IsPrivateUse}", "\uf900", False, id="legacy-private-use-gap"),
        pytest.param(r"\P{IsPrivateUse}", "\uf900", True, id="legacy-private-use-complement-gap"),
        pytest.param(r"\P{IsPrivateUse}", "\ue000", False, id="legacy-private-use-complement-range"),
        pytest.param(r"\d\s\w", "1 a", True, id="builtin-classes"),
        pytest.param(r"\d", "\u0660", True, id="digit-class-arabic-indic"),
        pytest.param(r"\d", "\u0966", True, id="digit-class-devanagari"),
        pytest.param(r"\d", "\U0001d7ce", True, id="digit-class-supplementary"),
        pytest.param(r"\d", "²", False, id="digit-class-other-number"),
        pytest.param(r"\d", "中", False, id="digit-class-empty-page"),
        pytest.param(r"\D", "\u0660", False, id="nondigit-class-arabic-indic"),
        pytest.param(r"\D", "²", True, id="nondigit-class-other-number"),
        pytest.param(r"[\d]", "\u0966", True, id="digit-class-in-brackets"),
        pytest.param(r"[\d]", "²", False, id="digit-class-in-brackets-other-number"),
        pytest.param(r"[\D]", "\u0966", False, id="nondigit-class-in-brackets"),
        pytest.param(r"[\D]", "²", True, id="nondigit-class-in-brackets-other-number"),
        pytest.param(r"\w", "ª", True, id="word-class-non-name-letter"),
        pytest.param(r"\w", "°", True, id="word-class-symbol"),
        pytest.param(r"\w", "$", True, id="word-class-ascii-symbol"),
        pytest.param(r"\w", "_", False, id="word-class-ascii-punctuation"),
        pytest.param(r"\w", "\u0300", True, id="word-class-combining-mark"),
        pytest.param(r"\w", "\u00a0", False, id="word-class-separator"),
        pytest.param(r"\w", "\u037e", False, id="word-class-unicode-punctuation"),
        pytest.param(r"\w", "\ue000", False, id="word-class-private-use"),
        pytest.param(r"\w", "中", True, id="word-class-full-page"),
        pytest.param(r"\w", "😀", True, id="word-class-emoji"),
        pytest.param(r"\W", "_", True, id="nonword-class-punctuation"),
        pytest.param(r"\W", "$", False, id="nonword-class-symbol"),
        pytest.param(r"[\w]", "°", True, id="word-class-in-brackets"),
        pytest.param(r"[\w]", "_", False, id="word-class-in-brackets-punctuation"),
        pytest.param(r"\i", "a", True, id="name-start-letter"),
        pytest.param(r"\i", ":", True, id="name-start-colon"),
        pytest.param(r"\i", "_", True, id="name-start-underscore"),
        pytest.param(r"\i", "1", False, id="name-start-digit"),
        pytest.param(r"\i", "\u0300", False, id="name-start-combining-mark"),
        pytest.param(r"\i", "中", True, id="name-start-cjk"),
        pytest.param(r"\i", "😀", True, id="name-start-supplementary"),
        pytest.param(r"\I", "1", True, id="not-name-start-digit"),
        pytest.param(r"\I", "a", False, id="not-name-start-letter"),
        pytest.param(r"\c", "1", True, id="name-char-digit"),
        pytest.param(r"\c", "-", True, id="name-char-hyphen"),
        pytest.param(r"\c", "\u0300", True, id="name-char-combining-mark"),
        pytest.param(r"\c", "\u037e", False, id="name-char-greek-question-mark"),
        pytest.param(r"\C", "\u037e", True, id="not-name-char-punctuation"),
        pytest.param(r"\C", "a", False, id="not-name-char-letter"),
        pytest.param(r"[\i]", ":", True, id="name-start-in-brackets"),
        pytest.param(r"[\i]", "1", False, id="name-start-in-brackets-digit"),
        pytest.param(r"[\c]", "-", True, id="name-char-in-brackets"),
        pytest.param(r"[\c]", "\u037e", False, id="name-char-in-brackets-punctuation"),
        pytest.param(r"[\I]", "1", True, id="not-name-start-in-brackets"),
        pytest.param(r"[\I]", "a", False, id="not-name-start-in-brackets-letter"),
        pytest.param(r"[\C]", "\u037e", True, id="not-name-char-in-brackets"),
        pytest.param(r"[\C]", "a", False, id="not-name-char-in-brackets-letter"),
        pytest.param(r"[\d.]+", "3.14", True, id="class-with-builtin"),
        pytest.param(r"\D+", "abc", True, id="not-digit"),
        pytest.param("colou?r", "color", True, id="optional-u"),
        pytest.param("a*", "", True, id="star-empty"),
        pytest.param(r"a\.b", "a.b", True, id="escaped-dot"),
        pytest.param("(){999999999999}", "", True, id="huge-count-of-empty-group"),
        pytest.param("((){999999999999}){999999999999}", "", True, id="nested-huge-counts-of-empty-group"),
        pytest.param("((a{0}){999999999999}){999999999999}", "", True, id="nested-huge-counts-of-zero-repeat"),
        pytest.param("(()*){999999999999}b", "b", True, id="huge-count-of-starred-empty-group"),
        pytest.param("a{0}", "", True, id="zero-repeat-empty"),
        pytest.param("a{0,0}b", "ab", False, id="zero-repeat-drops-its-atom"),
        pytest.param("()+a()?", "a", True, id="empty-groups-around-a-character"),
        pytest.param("()|a", "", True, id="empty-group-branch"),
        pytest.param("((a{1}){1}b{1,1}){2}", "abab", True, id="single-repeat-is-its-atom"),
        pytest.param("a{1,}b{1,2}", "aabb", True, id="repeat-from-one"),
    ],
)
def test_regex_pattern(
    pattern: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # a pytest parametrize value, not a boolean-trap call site
    assert check(restricted(f'<xs:pattern value="{pattern}"/>'), f"<v>{value}</v>").valid is ok


@pytest.mark.parametrize(
    ("category", "value"),
    [
        pytest.param("Cc", "\t", id="control"),
        pytest.param("Cf", "\u00ad", id="format"),
        pytest.param("Cn", "\u0378", id="unassigned"),
        pytest.param("Co", "\ue000", id="private-use"),
        pytest.param("Ll", "a", id="lowercase"),
        pytest.param("Lm", "\u02b0", id="modifier-letter"),
        pytest.param("Lo", "\u00aa", id="other-letter"),
        pytest.param("Lt", "\u01c5", id="titlecase"),
        pytest.param("Lu", "A", id="uppercase"),
        pytest.param("Mc", "\u0903", id="spacing-mark"),
        pytest.param("Me", "\u0488", id="enclosing-mark"),
        pytest.param("Mn", "\u0300", id="nonspacing-mark"),
        pytest.param("Nd", "0", id="decimal-digit"),
        pytest.param("Nl", "\u16ee", id="letter-number"),
        pytest.param("No", "²", id="other-number"),
        pytest.param("Pc", "_", id="connector-punctuation"),
        pytest.param("Pd", "-", id="dash-punctuation"),
        pytest.param("Pe", ")", id="close-punctuation"),
        pytest.param("Pf", "»", id="final-punctuation"),
        pytest.param("Pi", "«", id="initial-punctuation"),
        pytest.param("Po", "!", id="other-punctuation"),
        pytest.param("Ps", "(", id="open-punctuation"),
        pytest.param("Sc", "$", id="currency-symbol"),
        pytest.param("Sk", "^", id="modifier-symbol"),
        pytest.param("Sm", "+", id="math-symbol"),
        pytest.param("So", "¦", id="other-symbol"),
        pytest.param("Zl", "\u2028", id="line-separator"),
        pytest.param("Zp", "\u2029", id="paragraph-separator"),
        pytest.param("Zs", " ", id="space-separator"),
    ],
)
def test_regex_category_property(category: str, value: str) -> None:
    assert check(restricted(f'<xs:pattern value="\\p{{{category}}}"/>'), f"<v>{value}</v>").valid


@pytest.mark.parametrize(
    "pattern",
    [
        pytest.param("[z-a]", id="reversed-ascii"),
        pytest.param("[😀-A]", id="reversed-supplementary"),
        pytest.param(r"[a-\n]", id="reversed-escaped-endpoint"),
        pytest.param(r"[a-\d]", id="builtin-endpoint"),
        pytest.param(r"[a-\p{Lu}]", id="category-endpoint"),
        pytest.param(r"[a-\q]", id="unknown-escape-endpoint"),
        pytest.param("[a-\\Ā]", id="nonascii-escape-endpoint"),
        pytest.param(r"[a-\]", id="reversed-closing-bracket-endpoint"),
        pytest.param("[a-\\", id="range-backslash-at-end"),
    ],
)
def test_regex_invalid_range_raises(pattern: str) -> None:
    with pytest.raises(ValueError, match=r"^schema pattern has an invalid character range at offset 1$"):
        XMLSchema(restricted(f'<xs:pattern value="{pattern}"/>'))


@pytest.mark.parametrize(
    "pattern",
    [
        pytest.param("[]", id="empty"),
        pytest.param("[^]", id="negated-empty"),
        pytest.param("[a", id="unclosed"),
        pytest.param("[abc", id="unclosed-multiple-chars"),
        pytest.param("[a\\", id="unclosed-backslash"),
        pytest.param("[a[b]", id="unescaped-opening-bracket"),
        pytest.param("[a^]", id="unescaped-caret"),
        pytest.param("[a-b-c]", id="middle-hyphen"),
        pytest.param(r"[\d-a]", id="middle-hyphen-after-builtin"),
        pytest.param(r"[\p{Lu}-a]", id="middle-hyphen-after-category"),
        pytest.param("[a-[b]c]", id="trailing-subtraction-content"),
        pytest.param("[a-[b]", id="unclosed-subtraction"),
        pytest.param("[-[a]]", id="subtraction-without-base"),
        pytest.param("[a-", id="unclosed-trailing-hyphen"),
        pytest.param("[", id="open-only"),
        pytest.param(r"[a\]", id="escaped-close-without-terminator"),
    ],
)
def test_regex_invalid_class_raises(pattern: str) -> None:
    with pytest.raises(ValueError, match=r"^schema pattern has an invalid character class at offset \d+$"):
        XMLSchema(restricted(f'<xs:pattern value="{pattern}"/>'))


@pytest.mark.parametrize(
    ("pattern", "offset"),
    [
        pytest.param(r"\q", 0, id="unknown-atom-escape"),
        pytest.param(r"a\q", 1, id="unknown-atom-escape-after-literal"),
        pytest.param(r"(a\q)", 2, id="unknown-escape-in-group"),
        pytest.param(r"[a\q]", 2, id="unknown-class-escape"),
        pytest.param(r"\u0041", 0, id="nonstandard-unicode-escape"),
        pytest.param("\\Ā", 0, id="nonascii-escape"),
        pytest.param("a\\", 1, id="trailing-backslash"),
    ],
)
def test_regex_invalid_escape_raises(pattern: str, offset: int) -> None:
    with pytest.raises(ValueError, match=rf"^schema pattern has an invalid escape at offset {offset}$"):
        XMLSchema(restricted(f'<xs:pattern value="{pattern}"/>'))


@pytest.mark.parametrize(
    ("pattern", "offset"),
    [
        pytest.param("(", 0, id="open-only"),
        pytest.param("(ab", 0, id="unclosed"),
        pytest.param("((ab)", 0, id="unclosed-outer"),
        pytest.param(")", 0, id="close-only"),
        pytest.param("a)", 1, id="unmatched-close"),
        pytest.param("a)b", 1, id="discarded-suffix"),
        pytest.param("(a))", 3, id="extra-close"),
    ],
)
def test_regex_unmatched_parenthesis_raises(pattern: str, offset: int) -> None:
    with pytest.raises(ValueError, match=rf"^schema pattern has an unmatched parenthesis at offset {offset}$"):
        XMLSchema(restricted(f'<xs:pattern value="{pattern}"/>'))


@pytest.mark.parametrize(
    ("pattern", "offset"),
    [
        pytest.param("?a", 0, id="leading-question"),
        pytest.param("*a", 0, id="leading-star"),
        pytest.param("+a", 0, id="leading-plus"),
        pytest.param("a?+", 2, id="stacked-question-plus"),
        pytest.param("a**", 2, id="stacked-stars"),
        pytest.param("a++", 2, id="stacked-pluses"),
        pytest.param("a{2", 1, id="unclosed-exact"),
        pytest.param("a{2,3", 1, id="unclosed-range"),
        pytest.param("a{2,", 1, id="unclosed-minimum"),
        pytest.param("a{2,x}", 1, id="nondigit-upper"),
        pytest.param("a{b", 1, id="nondigit-bound"),
        pytest.param("a{2,!}", 1, id="punctuation-upper"),
        pytest.param("a{2x", 1, id="missing-comma"),
        pytest.param("a{,2}", 1, id="missing-lower"),
        pytest.param("a{}", 1, id="empty-bound"),
        pytest.param("{2}", 0, id="bare-bound"),
        pytest.param("{x}", 0, id="bare-nondigit-bound"),
        pytest.param("}", 0, id="bare-close"),
        pytest.param("a}", 1, id="close-after-atom"),
    ],
)
def test_regex_invalid_quantifier_raises(pattern: str, offset: int) -> None:
    with pytest.raises(ValueError, match=rf"^schema pattern has an invalid quantifier at offset {offset}$"):
        XMLSchema(restricted(f'<xs:pattern value="{pattern}"/>'))


@pytest.mark.parametrize(
    ("pattern", "offset"),
    [
        pytest.param("]", 0, id="close-only"),
        pytest.param("a]", 1, id="close-after-literal"),
        pytest.param("a]b", 1, id="discarded-suffix"),
    ],
)
def test_regex_unmatched_bracket_raises(pattern: str, offset: int) -> None:
    with pytest.raises(ValueError, match=rf"^schema pattern has an unmatched closing bracket at offset {offset}$"):
        XMLSchema(restricted(f'<xs:pattern value="{pattern}"/>'))


_NESTING_ERROR: Final[str] = (
    "schema pattern nests groups deeper than 250 levels at offset 250; flatten the nested groups"
)
_STATES_ERROR: Final[str] = "schema pattern needs more than 2000000 NFA states; lower its repeat counts"


@pytest.mark.parametrize(
    ("pattern", "message"),
    [
        pytest.param(f"{'(' * 50000}a{')' * 50000}", _NESTING_ERROR, id="nested-groups"),
        pytest.param(f"{'(' * 251}a{')' * 251}", _NESTING_ERROR, id="nesting-one-past-cap"),
        pytest.param(
            f"[{'a-[' * 251}b{']' * 252}",
            "schema pattern nests character classes deeper than 250 levels at offset 752; flatten the class",
            id="class-subtraction-nesting-one-past-cap",
        ),
        pytest.param(r"\p{Bad}", "schema pattern has an invalid category escape at offset 3", id="invalid-category"),
        pytest.param(r"\p{Cs}", "schema pattern has an invalid category escape at offset 3", id="surrogate-category"),
        pytest.param(
            r"[\p{Bad}]", "schema pattern has an invalid category escape at offset 4", id="invalid-category-in-class"
        ),
        pytest.param(r"\p{Lu", "schema pattern has an invalid category escape at offset 3", id="open-category"),
        pytest.param(r"\p", "schema pattern has an invalid category escape at offset 2", id="bare-category"),
        pytest.param(r"\pa", "schema pattern has an invalid category escape at offset 2", id="category-without-braces"),
        pytest.param(r"\p{IsUnknown}", "schema pattern has an invalid category escape at offset 3", id="invalid-block"),
        pytest.param(
            r"\p{IxBasicLatin}", "schema pattern has an invalid category escape at offset 3", id="invalid-block-prefix"
        ),
        pytest.param(
            r"\p{IsHighSurrogates}",
            "schema pattern has an invalid category escape at offset 3",
            id="high-surrogates-block",
        ),
        pytest.param(
            r"\p{IsLowSurrogates}",
            "schema pattern has an invalid category escape at offset 3",
            id="low-surrogates-block",
        ),
        pytest.param(
            r"\p{IsHighPrivateUseSurrogates}",
            "schema pattern has an invalid category escape at offset 3",
            id="private-use-surrogates-block",
        ),
        pytest.param("(a{5000}){5000}", _STATES_ERROR, id="repeat-product"),
        pytest.param("(a{0,3000}){0,3000}", _STATES_ERROR, id="optional-repeat-product"),
        pytest.param("a{999999999999}", _STATES_ERROR, id="huge-count"),
        pytest.param("((){999999999999}a){999999999999}", _STATES_ERROR, id="huge-count-of-empty-group-per-state"),
        pytest.param(
            "a{5,2}",
            "schema pattern quantifier {5,2} at offset 1 has its minimum above its maximum",
            id="inverted-bound",
        ),
    ],
)
def test_regex_pattern_past_a_limit_raises(pattern: str, message: str) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        XMLSchema(restricted(f'<xs:pattern value="{pattern}"/>'))


@pytest.mark.parametrize(
    "patterns",
    [
        pytest.param(("a{1500000}", "b{600000}"), id="one-past-budget"),
        pytest.param((f"a{{{2_000_000 - 1}}}", "b"), id="nothing-left"),
        pytest.param(("a{1000000}", "a{999999}", "a{999998}"), id="counts-differ"),
    ],
)
def test_regex_patterns_past_the_schema_state_budget_raise(patterns: tuple[str, ...]) -> None:
    # the compiled automata stay in the schema arena, so the budget is shared by all patterns of a schema
    message = "schema patterns need more than 2000000 NFA states between them; lower their repeat counts"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        XMLSchema(restricted("".join(f'<xs:pattern value="{pattern}"/>' for pattern in patterns)))


@pytest.mark.parametrize(
    "patterns",
    [
        pytest.param(("a{999999}", "b{999999}"), id="at-budget"),
        pytest.param(("a{1000000}",) * 3, id="same-text-compiled-once"),
    ],
)
def test_regex_patterns_within_the_schema_state_budget_compile(patterns: tuple[str, ...]) -> None:
    schema = XMLSchema(restricted("".join(f'<xs:pattern value="{pattern}"/>' for pattern in patterns)))
    assert not schema.validate(parse_xml("<v>c</v>")).valid


def test_regex_patterns_of_different_sizes_share_the_match_buffers() -> None:
    # the match buffers are sized once per validate() call by the largest pattern, so a smaller pattern compiled after
    # a larger one must not shrink them
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="big"><xs:simpleType><xs:restriction base="xs:string"><xs:pattern value="a{2000}"/>'
        "</xs:restriction></xs:simpleType></xs:element>"
        '<xs:element name="small"><xs:simpleType><xs:restriction base="xs:string"><xs:pattern value="b"/>'
        "</xs:restriction></xs:simpleType></xs:element>"
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    results = [
        schema.validate(parse_xml(f"<r><big>{big}</big><small>{small}</small></r>")).valid
        for big, small in (("a" * 2000, "b"), ("a" * 1999, "b"), ("a" * 2000, "c"))
    ]
    assert results == [True, False, False]


def test_xsd_child_declares_its_own_namespace() -> None:
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS} targetNamespace="urn:a" xmlns="urn:a" elementFormDefault="qualified">'
        '<xs:element name="root"><xs:complexType><xs:sequence>'
        '<xs:element name="c" type="xs:string"/></xs:sequence></xs:complexType></xs:element></xs:schema>'
    )
    assert schema.validate(parse_xml('<root xmlns="urn:a"><c xmlns="urn:a">x</c></root>')).valid
    assert not schema.validate(parse_xml('<root xmlns="urn:a"><c xmlns="">x</c></root>')).valid


def test_xsd_element_below_the_root_sees_declarations_above_it() -> None:
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS} targetNamespace="urn:x" xmlns="urn:x"><xs:element name="b" type="xs:string"/></xs:schema>'
    )
    element: Final[Node] = parse_xml('<a xmlns="urn:x"><b>v</b></a>').children[0].children[0]
    assert schema.validate(element).valid


def test_xsd_prefix_skips_a_same_length_neighbor() -> None:
    # the type's prefix "tn" must find its own declaration past "ts", which is as long and binds another namespace
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS} xmlns:ts="urn:s" xmlns:tn="urn:t" targetNamespace="urn:t" elementFormDefault="qualified">'
        '<xs:complexType name="T"><xs:sequence><xs:element name="c" type="xs:string"/></xs:sequence></xs:complexType>'
        '<xs:element name="root" type="tn:T"/></xs:schema>'
    )
    assert schema.validate(parse_xml('<tn:root xmlns:tn="urn:t"><tn:c>x</tn:c></tn:root>')).valid
    assert not schema.validate(parse_xml('<tn:root xmlns:tn="urn:t"><c>x</c></tn:root>')).valid


def test_xsd_many_attributes_and_children_scale_linearly(work_steps: WorkSteps) -> None:
    # each child's name resolves against the namespace declarations of the element holding it, which must cost the same
    # whatever that element's attribute count
    def build(count: int) -> Callable[[], ValidationResult]:
        attributes = "".join(f'<xs:attribute name="a{index}" type="xs:string"/>' for index in range(count))
        schema: Final[XMLSchema] = XMLSchema(
            f'<xs:schema {_XS}><xs:element name="root"><xs:complexType><xs:sequence>'
            '<xs:element name="c" type="xs:string" minOccurs="0" maxOccurs="unbounded"/>'
            f"</xs:sequence>{attributes}</xs:complexType></xs:element></xs:schema>"
        )
        attrs = "".join(f' a{index}="x"' for index in range(count))
        return partial(schema.validate, parse_xml(f"<root{attrs}>{'<c>x</c>' * count}</root>"))

    work_steps.assert_linear(build, (250, 1000))


@pytest.mark.parametrize(
    "reference",
    [
        pytest.param('<xs:element ref="t:e"/>', id="element-ref"),
        pytest.param('<xs:group ref="t:g" minOccurs="0"/>', id="group-ref"),
        pytest.param(
            '<xs:element name="u{index}" minOccurs="0"><xs:simpleType><xs:union memberTypes="t:s xs:int"/>'
            "</xs:simpleType></xs:element>",
            id="union-member-types",
        ),
        pytest.param(
            '<xs:element name="l{index}" minOccurs="0"><xs:simpleType><xs:list itemType="t:s"/></xs:simpleType>'
            "</xs:element>",
            id="list-item-type",
        ),
    ],
)
def test_deep_references_compile_linearly(work_steps: WorkSteps, reference: str) -> None:
    # as many references as levels above them: resolving each by reading its ancestors grows as the square of the count
    def build(count: int) -> Callable[[], XMLSchema]:
        opening = "".join(f'<xs:element name="n{index}"><xs:complexType><xs:sequence>' for index in range(count))
        references = "".join(reference.format(index=index) for index in range(count))
        return partial(
            XMLSchema,
            f'<xs:schema {_XS} xmlns:t="urn:t" targetNamespace="urn:t"><xs:element name="e" type="xs:int"/>'
            '<xs:group name="g"><xs:sequence><xs:element name="h" type="xs:int"/></xs:sequence></xs:group>'
            '<xs:simpleType name="s"><xs:restriction base="xs:int"/></xs:simpleType><xs:element name="r">'
            f"<xs:complexType><xs:sequence>{opening}{references}"
            f"{'</xs:sequence></xs:complexType></xs:element>' * count}</xs:sequence></xs:complexType></xs:element>"
            "</xs:schema>",
        )

    work_steps.assert_linear(build, (30, 120))


@pytest.mark.parametrize(
    ("model", "wrap"),
    [
        pytest.param('<xs:sequence><xs:element ref="h0" maxOccurs="unbounded"/></xs:sequence>', "{}", id="sequence"),
        pytest.param(
            '<xs:choice maxOccurs="unbounded"><xs:element ref="h0"/><xs:element name="z"/></xs:choice>',
            "{}",
            id="choice",
        ),
        pytest.param(
            '<xs:sequence><xs:element name="w" maxOccurs="unbounded"><xs:complexType><xs:all><xs:element ref="h0"/>'
            "</xs:all></xs:complexType></xs:element></xs:sequence>",
            "<w>{}</w>",
            id="all",
        ),
    ],
)
def test_substitution_members_validate_in_steps_independent_of_chain_depth(
    work_steps: WorkSteps, model: str, wrap: str
) -> None:
    # as many children as heads in the chain the deepest member stands in through: a lookup per child walking the chain
    # grows as the square of the count
    def build(count: int) -> Callable[[], ValidationResult]:
        members = "".join(
            f'<xs:element name="h{index}" substitutionGroup="h{index - 1}"/>' for index in range(1, count)
        )
        heads = f'<xs:element name="h0"/>{members}'
        schema: Final[XMLSchema] = XMLSchema(
            f'<xs:schema {_XS}>{heads}<xs:element name="r"><xs:complexType>{model}</xs:complexType></xs:element>'
            "</xs:schema>"
        )
        return partial(schema.validate, parse_xml(f"<r>{wrap.format(f'<h{count - 1}/>') * count}</r>"))

    assert build(20)().valid
    work_steps.assert_linear(build, (20, 80))


def test_nested_repeats_of_an_empty_group_scale_linearly(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], XMLSchema]:
        return partial(XMLSchema, restricted(f'<xs:pattern value="((){{{count}}}a){{{count}}}"/>'))

    work_steps.assert_linear(build, (100, 400))


@pytest.mark.parametrize(
    ("declaration", "definitions", "item"),
    [
        pytest.param("<xs:complexType>{children}<xs:sequence/></xs:complexType>", "", "<g/>", id="content-model"),
        pytest.param(
            '<xs:complexType><xs:sequence>{children}<xs:element name="x" minOccurs="0"/></xs:sequence>'
            "</xs:complexType>",
            "",
            "<g/>",
            id="sequence-children",
        ),
        pytest.param(
            '<xs:complexType><xs:choice>{children}<xs:element name="x" minOccurs="0"/></xs:choice></xs:complexType>',
            "",
            "<g/>",
            id="choice-children",
        ),
        pytest.param(
            '<xs:complexType><xs:complexContent>{children}<xs:extension base="base"/></xs:complexContent>'
            "</xs:complexType>",
            '<xs:complexType name="base"/>',
            "<g/>",
            id="complex-content",
        ),
        pytest.param(
            '<xs:complexType><xs:simpleContent>{children}<xs:extension base="xs:string"/></xs:simpleContent>'
            "</xs:complexType>",
            "",
            "<g>text</g>",
            id="simple-content",
        ),
        pytest.param(
            '<xs:complexType><xs:group ref="group"/></xs:complexType>',
            '<xs:group name="group">{children}<xs:sequence/></xs:group>',
            "<g/>",
            id="group-definition",
        ),
        pytest.param(
            '<xs:complexType><xs:attributeGroup ref="group"/></xs:complexType>',
            '<xs:attributeGroup name="group">{children}<xs:attribute name="a"/></xs:attributeGroup>',
            '<g a=""/>',
            id="attribute-group-definition",
        ),
        pytest.param(
            '<xs:complexType><xs:attribute name="a">{children}<xs:simpleType><xs:restriction base="xs:int"/>'
            "</xs:simpleType></xs:attribute></xs:complexType>",
            "",
            '<g a="1"/>',
            id="attribute-declaration",
        ),
        pytest.param("{children}<xs:complexType/>", "", "<g/>", id="element-declaration"),
    ],
)
def test_schema_children_are_not_searched_per_element(
    work_steps: WorkSteps, declaration: str, definitions: str, item: str
) -> None:
    # Each <g> reads the children of its declaration and of the definitions it reaches. With as many unrelated children
    # as there are <g> elements, a scan per <g> grows as the square of the count. The schema is compiled inside the
    # measured call as well, so the count still grows on a path whose validation counts no steps.
    def build(count: int) -> Callable[[], None]:
        children = "<ignored/>" * count
        source: Final[str] = (
            f'<xs:schema {_XS}>{definitions.format(children=children)}<xs:element name="r">'
            "<xs:complexType><xs:sequence>"
            f'<xs:element name="g" maxOccurs="unbounded">{declaration.format(children=children)}</xs:element>'
            "</xs:sequence></xs:complexType></xs:element></xs:schema>"
        )
        document: Final[Document] = parse_xml(f"<r>{item * count}</r>")

        def validate() -> None:
            assert XMLSchema(source).validate(document).valid

        return validate

    work_steps.assert_linear(build, (100, 400))


@pytest.mark.parametrize(
    ("content", "xml", "messages"),
    [
        pytest.param(
            '<xs:choice><xs:element name="b"/></xs:choice><ignored/><xs:sequence><xs:element name="a"/></xs:sequence>'
            '<xs:sequence><xs:element name="c"/></xs:sequence>',
            "<r><a/></r>",
            [],
            id="first-sequence-before-a-choice",
        ),
        pytest.param(
            '<xs:group ref="late"/><xs:all><xs:element name="a"/></xs:all>',
            "<r><b/></r>",
            ["element 'b' is not allowed here", "required element 'a' is missing"],
            id="all-before-a-group",
        ),
        pytest.param(
            '<xs:annotation/><xs:group ref="late"/><!-- the model --><xs:group ref="unused"/>',
            "<r><b/></r>",
            [],
            id="first-group",
        ),
        pytest.param(
            '<xs:attribute name="z" use="required"/><ignored/>text<xs:attributeGroup ref="attrs"/><xs:complexContent>'
            '<xs:restriction base="other"/><xs:extension base="base"/></xs:complexContent>'
            '<xs:attribute name="a" use="required"/>',
            "<r/>",
            [
                "required attribute 'z' is missing",
                "required attribute 'grouped' is missing",
                "required attribute 'inherited' is missing",
                "required attribute 'a' is missing",
            ],
            id="attribute-declarations-in-document-order",
        ),
    ],
)
def test_schema_children_found_as_the_schema_orders_them(content: str, xml: str, messages: list[str]) -> None:
    result: Final[ValidationResult] = check(
        f'<xs:schema {_XS}><xs:group name="late"><ignored/><xs:choice><xs:element name="b"/></xs:choice>'
        '<xs:sequence><xs:element name="c"/></xs:sequence></xs:group>'
        '<xs:group name="unused"><xs:sequence><xs:element name="c"/></xs:sequence></xs:group>'
        '<xs:complexType name="base"><xs:attribute name="inherited" use="required"/></xs:complexType>'
        '<xs:complexType name="other"><xs:attribute name="skipped" use="required"/></xs:complexType>'
        '<xs:attributeGroup name="attrs"><xs:attribute name="grouped" use="required"/></xs:attributeGroup>'
        f'<xs:element name="r"><xs:complexType>{content}</xs:complexType></xs:element></xs:schema>',
        xml,
    )
    assert [error.message for error in result.errors] == messages


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        pytest.param("", True, id="matches-every-pattern"),
        pytest.param("z", True, id="matches-every-pattern-by-its-first-branch"),
        pytest.param("00007", True, id="matches-one-pattern-as-an-alternative"),
        pytest.param("b", False, id="matches-no-pattern"),
    ],
)
def test_regex_many_patterns_on_one_type(value: str, *, valid: bool) -> None:
    assert check(restricted(_many_pattern_facets(240)), f"<v>{value}</v>").valid is valid


def _many_pattern_facets(count: int) -> str:
    return "".join(f'<xs:pattern value="z?|{number:05d}"/>' for number in range(count))


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        pytest.param("abc01", True, id="matches-first-pattern"),
        pytest.param("abc12", True, id="matches-second-pattern"),
        pytest.param("abc", False, id="matches-no-pattern"),
    ],
)
def test_pattern_facets_of_one_step_match_any(value: str, *, valid: bool) -> None:
    assert check(restricted(_pattern_facets(("[a-z]+0[0-9]+", "[a-z]+1[0-9]+"))), f"<v>{value}</v>").valid is valid


def _pattern_facets(patterns: tuple[str, ...]) -> str:
    return "".join(f'<xs:pattern value="{pattern}"/>' for pattern in patterns)


def test_pattern_facets_of_one_step_match_any_in_a_repeated_element() -> None:
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS}><xs:simpleType name="item"><xs:restriction base="xs:string">'
        f"{_pattern_facets(('[a-z]+0[0-9]+', '[a-z]+1[0-9]+'))}</xs:restriction></xs:simpleType>"
        '<xs:element name="root"><xs:complexType><xs:sequence>'
        '<xs:element name="value" type="item" maxOccurs="unbounded"/></xs:sequence></xs:complexType></xs:element>'
        "</xs:schema>"
    )
    assert schema.validate(parse_xml("<root><value>abc123</value></root>")).valid
    assert not schema.validate(parse_xml("<root><value>abc</value></root>")).valid


@pytest.mark.parametrize(
    ("base", "restriction", "value", "valid"),
    [
        pytest.param(("[a-z]{3}",), ("[a-z]{3}", "[0-9]{3}"), "abc", True, id="matches-both-steps"),
        pytest.param(("[a-z]{3}",), ("[a-z]{3}", "[0-9]{3}"), "123", False, id="restriction-alternative-fails-base"),
        pytest.param(("[a-z]{3}", "[0-9]{3}"), ("[a-z]{3}",), "123", False, id="base-alternative-fails-restriction"),
        pytest.param(("[a-z]{3}", "[0-9]{3}"), ("[a-z]{3}",), "abc", True, id="base-alternatives-pass-restriction"),
    ],
)
def test_pattern_facets_of_each_derivation_step_all_apply(
    base: tuple[str, ...], restriction: tuple[str, ...], value: str, *, valid: bool
) -> None:
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS}><xs:simpleType name="base"><xs:restriction base="xs:string">'
        f"{_pattern_facets(base)}</xs:restriction></xs:simpleType>"
        '<xs:element name="v"><xs:simpleType><xs:restriction base="base">'
        f"{_pattern_facets(restriction)}</xs:restriction></xs:simpleType></xs:element></xs:schema>"
    )
    assert schema.validate(parse_xml(f"<v>{value}</v>")).valid is valid


def test_pattern_lookup_does_not_reread_the_facet() -> None:
    document = parse_xml("<v/>")

    def fastest(length: int) -> float:
        schema = XMLSchema(restricted(f'<xs:pattern value="[{"b" * length}]"/>'))
        assert not schema.is_valid(document)
        return min(repeat(partial(schema.is_valid, document), number=500, repeat=3))

    assert fastest(320_000) < 10 * fastest(1)


def test_regex_many_patterns_compile_in_linear_steps(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda count: lambda: XMLSchema(restricted(_many_pattern_facets(count))), (150, 600))


def test_regex_many_patterns_validate_in_linear_steps(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], object]:
        schema: Final[XMLSchema] = XMLSchema(
            f'<xs:schema {_XS}><xs:simpleType name="t"><xs:restriction base="xs:string">'
            f"{_many_pattern_facets(count)}</xs:restriction></xs:simpleType>"
            '<xs:element name="r"><xs:complexType><xs:sequence>'
            '<xs:element name="v" type="t" maxOccurs="unbounded"/></xs:sequence></xs:complexType></xs:element>'
            "</xs:schema>"
        )
        document: Final[Document] = parse_xml(f"<r>{'<v/>' * 20}</r>")

        def validate() -> None:
            assert schema.is_valid(document)

        return validate

    work_steps.assert_linear(build, (150, 600))


@pytest.mark.parametrize(
    ("template", "value"),
    [
        pytest.param("[{}]*", "b", id="class"),
        pytest.param("[^{}]*", "z", id="negated-class"),
        pytest.param(r"[\w-[{}]]*", "z", id="class-subtracting-the-ranges"),
        pytest.param(r"[\p{{Lu}}{}]*", "b", id="class-with-category"),
    ],
)
def test_regex_class_of_many_ranges_matches_in_linear_steps(template: str, value: str, work_steps: WorkSteps) -> None:
    def build(members: int) -> Callable[[], object]:
        pattern: Final[str] = template.format("a-c" * members)
        schema: Final[XMLSchema] = XMLSchema(restricted(f'<xs:pattern value="{pattern}"/>'))
        document: Final[Document] = parse_xml(f"<v>{value * members}</v>")
        return partial(schema.is_valid, document)

    work_steps.assert_linear(build, (500, 2000))


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        pytest.param("abab", True, id="matches-a-repeated-pattern"),
        pytest.param("c", True, id="matches-a-repeated-literal"),
        pytest.param("b", False, id="matches-no-pattern"),
    ],
)
def test_regex_repeated_patterns_on_one_type(value: str, *, valid: bool) -> None:
    # equal texts compile once, and every facet that repeats one finds that compiled form
    patterns: Final[tuple[str, ...]] = ("(ab)+", "c", "(ab)+", "d", "c")
    facets: Final[str] = "".join(f'<xs:pattern value="{pattern}"/>' for pattern in patterns)
    assert check(restricted(facets), f"<v>{value}</v>").valid is valid


def test_regex_empty_pattern_matches_only_the_empty_string() -> None:
    schema: Final[XMLSchema] = XMLSchema(
        restricted('<xs:pattern value=""/><xs:pattern value="b"/><xs:pattern value=""/>')
    )
    assert [schema.is_valid(parse_xml(f"<v>{value}</v>")) for value in ("", "b", "a")] == [True, True, False]


@pytest.mark.parametrize(
    ("patterns", "message"),
    [
        pytest.param(("a", "(", "[z-a]"), "schema pattern has an unmatched parenthesis", id="shorter-first"),
        pytest.param(("[z-a]", "a", "("), "schema pattern has an invalid character range", id="longer-first"),
        pytest.param(("b{2,1}", "a", "a{3,1}"), "schema pattern quantifier {2,1} at offset 1", id="greater-first"),
    ],
)
def test_regex_first_invalid_pattern_in_document_order_is_reported(patterns: tuple[str, ...], message: str) -> None:
    facets: Final[str] = "".join(f'<xs:pattern value="{pattern}"/>' for pattern in patterns)
    with pytest.raises(ValueError, match=f"^{re.escape(message)}"):
        XMLSchema(restricted(facets))


@pytest.mark.parametrize(
    ("pattern", "value", "outcomes"),
    [
        pytest.param("a{150000}", "a" * 150000, ("True\n",), id="large-repeat"),
        pytest.param("a" * 200000, "a" * 200000, ("True\n",), id="long-literal"),
        pytest.param(f"a{'|a' * 100000}", "a", ("True\n",), id="long-alternation"),
        # the one pattern that recurses once per group: a debug build may need more stack than the thread leaves
        pytest.param(f"{'(' * 250}a{')' * 250}", "a", ("True\n", "RecursionError\n"), id="nesting-at-cap"),
    ],
)
def test_regex_large_pattern_compiles_and_matches(pattern: str, value: str, outcomes: tuple[str, ...]) -> None:
    _check_small_stack(restricted(f'<xs:pattern value="{pattern}"/>'), f"<v>{value}</v>", outcomes)


def _check_small_stack(schema: str, xml: str, outcomes: tuple[str, ...]) -> None:
    # A subprocess isolates stack failures. Linux caps a single command-line argument at 128 KiB.
    code = (
        "import json, sys, threading\nfrom turbohtml import parse_xml\nfrom turbohtml.validate import XMLSchema\n"
        "data = json.load(sys.stdin)\nthreading.stack_size(128 * 1024)\n"
        "def run():\n    try:\n        print(XMLSchema(data['schema']).validate(parse_xml(data['xml'])).valid)\n"
        "    except RecursionError:\n        print('RecursionError')\n"
        "worker = threading.Thread(target=run)\n"
        "worker.start()\nworker.join()\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # argv is a fixed list, so no shell is involved
        [sys.executable, "-c", code],
        input=json.dumps({"schema": schema, "xml": xml}),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout in outcomes, result.stderr


def test_inherited_attribute_groups_fit_a_small_stack() -> None:
    groups = "".join(
        f'<xs:attributeGroup name="g{level}"><xs:attributeGroup ref="g{level - 1}"/></xs:attributeGroup>'
        for level in range(1, 100)
    )
    types = "".join(
        f'<xs:complexType name="t{level}"><xs:simpleContent><xs:extension base="t{level - 1}"/>'
        "</xs:simpleContent></xs:complexType>"
        for level in range(1, 100)
    )
    schema = (
        f'<xs:schema {_XS}><xs:attributeGroup name="g0"><xs:attribute name="x" use="required"/></xs:attributeGroup>'
        f'{groups}<xs:complexType name="t0"><xs:simpleContent><xs:extension base="xs:string">'
        '<xs:attributeGroup ref="g99"/></xs:extension></xs:simpleContent></xs:complexType>'
        f'{types}<xs:element name="r" type="t99"/></xs:schema>'
    )
    _check_small_stack(schema, '<r x="yes"/>', ("True\n",))


def test_attributes_after_a_group_are_retained() -> None:
    # the group fills the list the type sized for its own children, so the last of these used to overwrite the wildcard
    group = "".join(f'<xs:attribute name="g{index}"/>' for index in range(3))
    own = "".join(f'<xs:attribute name="a{index}"/>' for index in range(6))
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:attributeGroup name="g">{group}'
        '<xs:anyAttribute namespace="##other" processContents="skip"/></xs:attributeGroup>'
        f'<xs:element name="r"><xs:complexType><xs:attributeGroup ref="g"/>{own}'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert schema.is_valid(parse_xml('<r xmlns:o="urn:o" g2="1" a5="2" o:z="3"/>'))
    assert not schema.is_valid(parse_xml('<r g2="1" a6="2"/>'))


@pytest.mark.parametrize(
    ("declaration", "use", "xml"),
    [
        pytest.param(
            '<xs:group name="{}"><xs:sequence><xs:element name="x"/></xs:sequence></xs:group>',
            '<xs:group ref="{}"/>',
            "<r><x/></r>",
            id="group",
        ),
        pytest.param(
            '<xs:attributeGroup name="{}"><xs:attribute name="x"/></xs:attributeGroup>',
            '<xs:attributeGroup ref="{}"/>',
            '<r x="1"/>',
            id="attributes",
        ),
        pytest.param(
            '<xs:complexType name="{}"><xs:attribute name="x"/></xs:complexType>',
            '<xs:complexContent><xs:extension base="{}"/></xs:complexContent>',
            '<r x="1"/>',
            id="base",
        ),
        pytest.param(
            '<xs:complexType name="{}"><xs:all><xs:element name="x" minOccurs="0"/></xs:all></xs:complexType>',
            '<xs:complexContent><xs:extension base="{}"/></xs:complexContent>',
            "<r><x/></r>",
            id="all-base",
        ),
        pytest.param(
            '<xs:complexType name="{}"/>',
            '<xs:sequence><xs:element name="x" type="{}"/></xs:sequence>',
            "<r><x/></r>",
            id="element-complex-type",
        ),
        pytest.param(
            '<xs:simpleType name="{}"><xs:restriction base="xs:string"/></xs:simpleType>',
            '<xs:sequence><xs:element name="x" type="{}"/></xs:sequence>',
            "<r><x>v</x></r>",
            id="element-simple-type",
        ),
        pytest.param(
            '<xs:simpleType name="{}"><xs:restriction base="xs:string"/></xs:simpleType>',
            '<xs:attribute name="x" type="{}"/>',
            '<r x="1"/>',
            id="attribute-type",
        ),
    ],
)
def test_reference_length_does_not_affect_validation(
    declaration: str, use: str, xml: str, work_steps: WorkSteps
) -> None:
    document = parse_xml(xml)

    def validate(name: str) -> Callable[[], bool]:
        schema = XMLSchema(
            f'<xs:schema {_XS}>{declaration.format(name)}<xs:element name="r"><xs:complexType>'
            f"{use.format(name)}</xs:complexType></xs:element></xs:schema>"
        )
        assert schema.is_valid(document)
        return partial(schema.is_valid, document)

    work_steps.assert_within(validate("g" * 100_000), validate("g"), factor=2)


def test_sequence_and_occurs() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="a" type="xs:string"/>'
        '<xs:element name="b" type="xs:string" minOccurs="0"/>'
        '<xs:element name="c" type="xs:string" maxOccurs="unbounded"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<r><a>1</a><c>2</c></r>").valid
    assert check(schema, "<r><a>1</a><b>2</b><c>3</c><c>4</c></r>").valid
    assert not check(schema, "<r><c>1</c></r>").valid  # missing required a
    assert not check(schema, "<r><a>1</a></r>").valid  # missing required c


def test_choice() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:choice>'
        '<xs:element name="a" type="xs:string"/><xs:element name="b" type="xs:string"/>'
        "</xs:choice></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<r><a>x</a></r>").valid
    assert check(schema, "<r><b>x</b></r>").valid
    assert not check(schema, "<r><a>x</a><b>y</b></r>").valid


_WILD_DECLARATION: Final[str] = '<xs:element name="b" type="xs:int"/>'


@pytest.mark.parametrize(
    ("particle", "children", "valid"),
    [
        pytest.param('<xs:any processContents="skip"/>', "<a/>", False, id="required-needs-an-element"),
        pytest.param('<xs:any processContents="skip"/>', "<a/><c/>", True, id="required-consumes-one"),
        pytest.param('<xs:any processContents="skip"/>', "<a/><c/><d/>", False, id="required-consumes-one-only"),
        pytest.param('<xs:any minOccurs="0" processContents="skip"/>', "<a/>", True, id="optional-may-be-absent"),
        pytest.param('<xs:any maxOccurs="2" processContents="skip"/>', "<a/><c/><d/>", True, id="max-occurs-two"),
        pytest.param(
            '<xs:any maxOccurs="2" processContents="skip"/>', "<a/><c/><d/><e/>", False, id="max-occurs-two-exceeded"
        ),
        pytest.param(
            '<xs:any namespace="##other" processContents="skip"/>',
            "<a/><c/>",
            False,
            id="other-rejects-absent-namespace",
        ),
        pytest.param(
            '<xs:any namespace="##other" processContents="skip"/>',
            "<a/><x:c xmlns:x='urn:x'/>",
            True,
            id="other-admits-other-namespace",
        ),
        pytest.param(
            '<xs:any namespace="##local" processContents="skip"/>',
            "<a/><x:c xmlns:x='urn:x'/>",
            False,
            id="local-rejects-other-namespace",
        ),
        pytest.param(
            '<xs:any namespace="##local" processContents="skip"/>', "<a/><c/>", True, id="local-admits-absent"
        ),
        pytest.param("<xs:any/>", "<a/><b>1</b>", True, id="strict-finds-global-declaration"),
        pytest.param("<xs:any/>", "<a/><b>x</b>", False, id="strict-validates-global-declaration"),
        pytest.param("<xs:any/>", "<a/><c/>", False, id="strict-needs-global-declaration"),
        pytest.param('<xs:any processContents="skip"/>', "<a/><b>x</b>", True, id="skip-validates-nothing"),
        pytest.param('<xs:any processContents="lax"/>', "<a/><b>x</b>", False, id="lax-validates-declaration"),
        pytest.param('<xs:any processContents="lax"/>', "<a/><c/>", True, id="lax-without-declaration"),
    ],
)
def test_wildcard_particle_in_sequence(particle: str, children: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence><xs:element name="a"/>{particle}'
        f"</xs:sequence></xs:complexType></xs:element>{_WILD_DECLARATION}</xs:schema>"
    )
    assert check(schema, f"<r>{children}</r>").valid is valid


@pytest.mark.parametrize(
    ("children", "valid"),
    [
        pytest.param("<a/>", True, id="element-alternative"),
        pytest.param("<x:c xmlns:x='urn:x'/>", True, id="wildcard-alternative"),
        pytest.param("", False, id="no-alternative"),
        pytest.param("<c/>", False, id="absent-namespace-not-admitted"),
    ],
)
def test_wildcard_alternative_in_choice(children: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:choice><xs:element name="a"/>'
        '<xs:any namespace="##other" processContents="skip"/></xs:choice></xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, f"<r>{children}</r>").valid is valid


@pytest.mark.parametrize(
    ("children", "valid"),
    [
        pytest.param("<x:c xmlns:x='urn:x'/><b>1</b>", True, id="second-wildcard-takes-the-declared-child"),
        pytest.param("<x:c xmlns:x='urn:x'/><b>x</b>", False, id="second-wildcard-validates-the-child"),
        pytest.param(
            "<x:c xmlns:x='urn:x'/><x:b xmlns:x='urn:x'>x</x:b>",
            False,
            id="second-wildcard-claims-the-namespaced-child",
        ),
    ],
)
def test_wildcard_pair_claims_each_child_once(children: str, *, valid: bool) -> None:
    # the first wildcard admits the namespaced child, but the second consumes it, so its strict declaration applies
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:any namespace="##other" processContents="skip"/><xs:any processContents="strict"/>'
        f"</xs:sequence></xs:complexType></xs:element>{_WILD_DECLARATION}</xs:schema>"
    )
    assert check(schema, f"<r>{children}</r>").valid is valid


@pytest.mark.parametrize(
    ("wildcard", "globals_", "children", "valid"),
    [
        pytest.param("lax", "", "<c>1</c><c>a</c>", True, id="lax-without-a-global-declaration"),
        pytest.param("lax", '<xs:element name="c" type="xs:boolean"/>', "<c>1</c><c>true</c>", True, id="lax-global"),
        pytest.param("lax", '<xs:element name="c" type="xs:boolean"/>', "<c>1</c><c>2</c>", False, id="lax-global-bad"),
        pytest.param("strict", "", "<c>1</c><c>1</c>", False, id="strict-without-a-global-declaration"),
        pytest.param(
            "strict", '<xs:element name="c" type="xs:boolean"/>', "<c>1</c><c>true</c>", True, id="strict-global"
        ),
        pytest.param("lax", "", "<c>a</c><c>1</c>", False, id="element-particle-keeps-its-declaration"),
    ],
)
def test_wildcard_child_takes_the_global_declaration_not_a_local_one(
    wildcard: str, globals_: str, children: str, *, valid: bool
) -> None:
    # XSD 1.0 3.4.4 / 3.10.1: a child the wildcard consumes is assessed against the global declaration of its name,
    # never against the local declaration of that name the content model holds for its element particle
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence><xs:element name="c" type="xs:int"/>'
        f'<xs:any processContents="{wildcard}"/></xs:sequence></xs:complexType></xs:element>{globals_}</xs:schema>'
    )
    assert check(schema, f"<r>{children}</r>").valid is valid


_SKIP_TWICE: Final[str] = '<xs:any namespace="##targetNamespace" processContents="skip" minOccurs="2" maxOccurs="2"/>'


_NO_MATCH: Final[str] = "content of element does not match its content model"


@pytest.mark.parametrize(
    ("globals_", "model", "children", "messages"),
    [
        pytest.param(
            '<xs:element name="e" abstract="true"/>',
            f'<xs:choice><xs:element ref="t:e"/>{_SKIP_TWICE}</xs:choice>',
            "<t:e/>",
            [_NO_MATCH, "element 'e' is abstract"],
            id="abstract-head-without-members",
        ),
        pytest.param(
            '<xs:element name="e" type="xs:int" abstract="true"/>',
            '<xs:choice><xs:element ref="t:e"/><xs:sequence>'
            '<xs:any namespace="##targetNamespace" processContents="skip"/><xs:element name="z"/></xs:sequence>'
            "</xs:choice>",
            "<t:e>x</t:e>",
            [_NO_MATCH, "element 'e' is abstract"],
            id="abstract-head-beside-a-wildcard-that-needs-more",
        ),
        pytest.param(
            '<xs:element name="h" abstract="true"/><xs:element name="m" substitutionGroup="t:h" abstract="true"/>',
            f'<xs:choice><xs:element ref="t:h"/>{_SKIP_TWICE}</xs:choice>',
            "<t:m/>",
            [_NO_MATCH, "element 'm' is abstract"],
            id="abstract-member",
        ),
    ],
)
def test_wildcard_claim_on_a_path_that_dies_leaves_the_child_to_its_particle(
    globals_: str, model: str, children: str, messages: list[str]
) -> None:
    # a wildcard that could take the child on a path the match abandons does not decide how the child is assessed; an
    # abstract declaration takes no child (Structures 3.3.6), yet the child is assessed against it, not the wildcard
    schema = _xsd(
        f'{globals_}<xs:complexType name="c">{model}</xs:complexType><xs:element name="r" type="t:c"/>',
        ' targetNamespace="urn:t" xmlns:t="urn:t" elementFormDefault="qualified"',
    )
    result = check(schema, f'<t:r xmlns:t="urn:t">{children}</t:r>')
    assert [error.message for error in result.errors] == messages


@pytest.mark.parametrize(
    ("globals_", "model", "children"),
    [
        pytest.param(
            '<xs:element name="a" type="xs:string" abstract="true"/>',
            '<xs:choice><xs:element ref="a"/><xs:element name="a" type="xs:string"/></xs:choice>',
            "<a>x</a>",
            id="indexed-choice-abstract-global-first",
        ),
        pytest.param(
            '<xs:element name="a" type="xs:string" abstract="true"/>',
            '<xs:sequence><xs:element ref="a" minOccurs="0"/><xs:element name="a" type="xs:string"/></xs:sequence>',
            "<a>x</a>",
            id="sequence-abstract-global-first",
        ),
        pytest.param(
            '<xs:element name="a" type="xs:int"/>',
            '<xs:sequence><xs:element ref="a" minOccurs="0"/><xs:element name="b"/>'
            '<xs:element name="a" type="xs:int" nillable="true"/></xs:sequence>',
            '<b/><a xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:nil="true"/>',
            id="later-local-nillable",
        ),
    ],
)
def test_child_takes_the_declaration_of_the_particle_that_takes_it(globals_: str, model: str, children: str) -> None:
    # Structures 3.4.4 (cvc-elt via Element Locally Valid): the particle the content model attributes the child to names
    # its declaration, not the first declaration of its name; an abstract one takes no child (3.3.6)
    schema = f'<xs:schema {_XS}>{globals_}<xs:element name="r"><xs:complexType>{model}</xs:complexType></xs:element>'
    assert check(f"{schema}</xs:schema>", f"<r>{children}</r>").valid


_ABSTRACT_A: Final[str] = '<xs:element name="a" type="xs:string" abstract="true"/>'
_ABSTRACT_MEMBER: Final[str] = (
    '<xs:element name="h" type="xs:string"/>'
    '<xs:element name="a" type="xs:string" substitutionGroup="h" abstract="true"/>'
)


@pytest.mark.parametrize(
    ("globals_", "model", "children"),
    [
        pytest.param(
            _ABSTRACT_A,
            '<xs:choice><xs:sequence><xs:element name="a" type="xs:string"/><xs:element name="b"/></xs:sequence>'
            '<xs:sequence><xs:element ref="a"/><xs:element name="c"/></xs:sequence></xs:choice>',
            "<a>x</a><c/>",
            id="choice-local-on-a-dead-path",
        ),
        pytest.param(
            _ABSTRACT_A,
            '<xs:all><xs:element ref="a"/><xs:element name="c"/></xs:all>',
            "<a>x</a><c/>",
            id="all",
        ),
        pytest.param(
            _ABSTRACT_A, '<xs:choice><xs:element name="A"/><xs:element ref="a"/></xs:choice>', "<a/>", id="choice-last"
        ),
        pytest.param(
            _ABSTRACT_A, '<xs:choice><xs:element ref="a"/><xs:element name="b"/></xs:choice>', "<a/>", id="choice-first"
        ),
        pytest.param(
            _ABSTRACT_MEMBER,
            '<xs:choice><xs:element ref="h"/><xs:element name="b"/></xs:choice>',
            "<a/>",
            id="choice-member",
        ),
        pytest.param(_ABSTRACT_MEMBER, '<xs:all><xs:element ref="h"/></xs:all>', "<a/>", id="all-member"),
        pytest.param(
            _ABSTRACT_MEMBER, '<xs:sequence><xs:element ref="h"/></xs:sequence>', "<a/>", id="sequence-member"
        ),
    ],
)
def test_abstract_declaration_takes_no_child(globals_: str, model: str, children: str) -> None:
    # Structures 3.3.6: an abstract declaration is outside its own substitution group, so its particle takes no child,
    # whatever a declaration of that name elsewhere in the model allows
    schema = f'<xs:schema {_XS}>{globals_}<xs:element name="r"><xs:complexType>{model}</xs:complexType></xs:element>'
    assert not check(f"{schema}</xs:schema>", f"<r>{children}</r>").valid


_ALL_HEADS: Final[str] = "".join(
    f'<xs:element name="h{index}" type="xs:string" block="restriction"/>'
    f'<xs:element name="m{index}" type="xs:string" substitutionGroup="h{index}"/>'
    for index in (0, *range(2, 16))
)


@pytest.mark.parametrize(
    ("child", "valid"),
    [
        pytest.param("<m0>x</m0>", True, id="member"),
        pytest.param("<n0>x</n0>", True, id="member-of-a-member"),
        pytest.param("<n1>x</n1>", True, id="past-a-local-of-the-head-name"),
        pytest.param("<t0>x</t0>", False, id="blocked"),
    ],
)
def test_all_member_through_a_chain_of_many_heads(child: str, *, valid: bool) -> None:
    # sixteen heads cost more to test one by one than a child's chain of two costs to walk, so the walk decides
    members = "".join(f'<xs:element ref="h{index}" minOccurs="0"/>' for index in range(16))
    model = f'<xs:all>{members}<xs:element name="m1" type="xs:string" minOccurs="0"/></xs:all>'
    chains = (
        '<xs:element name="h1" type="xs:string"/>'
        '<xs:element name="m1" type="xs:string" substitutionGroup="h1" abstract="true"/>'
        '<xs:element name="n0" type="xs:string" substitutionGroup="m0"/>'
        '<xs:element name="n1" type="xs:string" substitutionGroup="m1"/>'
        '<xs:simpleType name="tok"><xs:restriction base="xs:string"/></xs:simpleType>'
        '<xs:element name="t0" type="tok" substitutionGroup="m0"/>'
    )
    schema = f'<xs:schema {_XS}>{_ALL_HEADS}{chains}<xs:element name="r"><xs:complexType>{model}</xs:complexType>'
    assert check(f"{schema}</xs:element></xs:schema>", f"<r>{child}</r>").valid is valid


@pytest.mark.parametrize(
    ("child", "valid"),
    [
        pytest.param("<n>x</n>", True, id="member-of-the-later-head"),
        pytest.param("<o>x</o>", False, id="member-of-neither"),
    ],
)
def test_all_member_of_one_of_several_heads(child: str, *, valid: bool) -> None:
    globals_ = (
        '<xs:element name="g" type="xs:string"/><xs:element name="m" type="xs:string" substitutionGroup="g"/>'
        '<xs:element name="h" type="xs:string"/><xs:element name="n" type="xs:string" substitutionGroup="h"/>'
        '<xs:element name="k" type="xs:string"/><xs:element name="o" type="xs:string" substitutionGroup="k"/>'
    )
    model = '<xs:all><xs:element ref="g" minOccurs="0"/><xs:element ref="h" minOccurs="0"/></xs:all>'
    schema = f'<xs:schema {_XS}>{globals_}<xs:element name="r"><xs:complexType>{model}</xs:complexType></xs:element>'
    assert check(f"{schema}</xs:schema>", f"<r>{child}</r>").valid is valid


def test_unmatched_children_of_a_large_model_take_the_declaration_of_their_name() -> None:
    # past sixteen declarations and children the lookup sorts the declarations; a child no particle took, after the
    # content model failed, is still assessed against the first declaration of its name or the head it stands in for
    elements = "".join(f'<xs:element name="e{index}" type="xs:int"/>' for index in range(17))
    inner = f'<xs:sequence><xs:element name="e0" type="xs:int"/>{elements}<xs:element ref="h"/></xs:sequence>'
    model = f'<xs:sequence><xs:element name="w" maxOccurs="2"><xs:complexType>{inner}</xs:complexType></xs:element>'
    globals_ = '<xs:element name="h" type="xs:int"/><xs:element name="m" type="xs:int" substitutionGroup="h"/>'
    schema = f'<xs:schema {_XS}>{globals_}<xs:element name="r"><xs:complexType>{model}</xs:sequence></xs:complexType>'
    descending = "".join(f"<e{index}>x</e{index}>" for index in range(16, -1, -1))
    children = f"<m>x</m><m>x</m><zzzz/><f/>{descending}"
    result = check(f"{schema}</xs:element></xs:schema>", f"<r><w>{children}</w><w>{children}</w></r>")
    messages = [error.message for error in result.errors]
    assert messages.count("value 'x' is not a valid int") == 38
    assert messages.count(_NO_MATCH) == 2


@pytest.mark.parametrize(
    ("value", "valid"), [pytest.param("1", True, id="local-type"), pytest.param("true", False, id="global-type")]
)
def test_all_member_takes_its_local_declaration_beside_a_global_of_its_name(value: str, *, valid: bool) -> None:
    # an xs:all model holds element particles only, so a child takes the local declaration, never the global one a
    # wildcard would
    schema = (
        f'<xs:schema {_XS}><xs:element name="c" type="xs:boolean"/><xs:element name="r"><xs:complexType><xs:all>'
        '<xs:element name="c" type="xs:int"/></xs:all></xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, f"<r><c>{value}</c></r>").valid is valid


@pytest.mark.parametrize(
    ("wildcard", "attributes", "valid"),
    [
        pytest.param('<xs:anyAttribute processContents="skip"/>', 'x="1" y="zz"', True, id="skip-admits-any"),
        pytest.param('<xs:anyAttribute namespace="##other"/>', 'y="1"', False, id="other-rejects-absent-namespace"),
        pytest.param('<xs:anyAttribute namespace="##local" processContents="skip"/>', 'y="1"', True, id="local-admits"),
        pytest.param('<xs:anyAttribute processContents="strict"/>', 'x="12"', True, id="strict-validates-declaration"),
        pytest.param('<xs:anyAttribute processContents="strict"/>', 'x="zz"', False, id="strict-rejects-bad-value"),
        pytest.param('<xs:anyAttribute processContents="strict"/>', 'y="1"', False, id="strict-needs-declaration"),
        pytest.param('<xs:anyAttribute processContents="lax"/>', 'x="zz"', False, id="lax-validates-declaration"),
        pytest.param('<xs:anyAttribute processContents="lax"/>', 'y="zz"', True, id="lax-without-declaration"),
        pytest.param("", 'y="1"', False, id="no-wildcard"),
    ],
)
def test_any_attribute_admits_undeclared_attributes(wildcard: str, attributes: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:attribute name="x" type="xs:int"/><xs:element name="r"><xs:complexType>'
        f"<xs:sequence/>{wildcard}</xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, f"<r {attributes}/>").valid is valid


@pytest.mark.parametrize(
    ("namespace", "child", "valid"),
    [
        pytest.param("##any", "<x:c xmlns:x='urn:x'/>", True, id="any-admits-another-namespace"),
        pytest.param("##targetNamespace", "<t:c xmlns:t='urn:t'/>", True, id="target-admits-target"),
        pytest.param("##targetNamespace", "<c/>", False, id="target-rejects-absent"),
        pytest.param("##other", "<t:c xmlns:t='urn:t'/>", False, id="other-rejects-target"),
        pytest.param("##other", "<x:c xmlns:x='urn:x'/>", True, id="other-admits-third-namespace"),
        pytest.param("urn:x", "<x:c xmlns:x='urn:x'/>", True, id="uri-admits-its-namespace"),
        pytest.param("urn:x", "<t:c xmlns:t='urn:t'/>", False, id="uri-rejects-other-namespace"),
        pytest.param("urn:x ##local", "<c/>", True, id="list-admits-local"),
        pytest.param("  ##local  ", "<c/>", True, id="list-ignores-surrounding-space"),
    ],
)
def test_wildcard_namespace_constraint_in_target_namespace(namespace: str, child: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t"><xs:element name="r"><xs:complexType><xs:sequence>'
        f'<xs:element name="a"/><xs:any namespace="{namespace}" processContents="skip"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, f"<t:r xmlns:t='urn:t'><a/>{child}</t:r>").valid is valid


@pytest.mark.parametrize(("processing", "valid"), [("strict", False), ("lax", True)])
def test_any_attribute_in_target_namespace_finds_no_global_attribute(processing: str, *, valid: bool) -> None:
    # a global attribute is in the target namespace, and an unprefixed attribute is in no namespace
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t"><xs:attribute name="x" type="xs:int"/>'
        '<xs:element name="r"><xs:complexType><xs:sequence/>'
        f'<xs:anyAttribute processContents="{processing}"/></xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, "<t:r xmlns:t='urn:t' x='zz'/>").valid is valid


def test_any_attribute_of_base_and_extension_admits_undeclared_attributes() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="base"><xs:sequence/>'
        '<xs:anyAttribute processContents="skip"/></xs:complexType>'
        '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="base"><xs:sequence/>'
        '<xs:anyAttribute processContents="skip"/></xs:extension></xs:complexContent></xs:complexType></xs:element>'
        "</xs:schema>"
    )
    assert check(schema, '<r y="1" z="2"/>').valid


@pytest.mark.parametrize(
    ("namespace", "attribute", "processing", "valid"),
    [
        pytest.param("##any", "x:a='1'", "strict", False, id="any-strict-needs-declaration"),
        pytest.param("##any", "x:a='1'", "lax", True, id="any-lax-admits-undeclared"),
        pytest.param("##any", "x:a='1'", "skip", True, id="any-skip-admits-undeclared"),
        pytest.param("##any", "t:g='zz'", "skip", True, id="any-skip-ignores-declaration"),
        pytest.param("##any", "t:g='zz'", "lax", False, id="any-lax-validates-declaration"),
        pytest.param("##any", "t:g='12'", "strict", True, id="any-strict-admits-valid-declaration"),
        pytest.param("##any", "xml:lang='en'", "strict", False, id="any-strict-xml-needs-declaration"),
        pytest.param("##any", "xml:lang='en'", "skip", True, id="any-skip-xml-admitted"),
        pytest.param("##other", "x:a='1'", "skip", True, id="other-admits-foreign-namespace"),
        pytest.param("##other", "t:g='zz'", "skip", False, id="other-rejects-target-namespace"),
        pytest.param("##other", "a='1'", "skip", False, id="other-rejects-absent-namespace"),
        pytest.param("##local", "a='1'", "skip", True, id="local-admits-unprefixed"),
        pytest.param("##local", "x:a='1'", "skip", False, id="local-rejects-prefixed"),
        pytest.param("##targetNamespace", "t:g='12'", "strict", True, id="target-strict-admits-declaration"),
        pytest.param("##targetNamespace", "t:g='zz'", "lax", False, id="target-lax-validates-declaration"),
        pytest.param("##targetNamespace", "x:a='1'", "skip", False, id="target-rejects-foreign-namespace"),
        pytest.param("urn:x", "x:a='1'", "skip", True, id="uri-admits-its-namespace"),
        pytest.param("urn:x", "t:g='zz'", "skip", False, id="uri-rejects-other-namespace"),
        pytest.param("urn:y urn:x", "x:a='1'", "strict", False, id="uri-list-admits-listed-namespace-strict"),
        pytest.param("##any", "g='zz'", "lax", True, id="any-lax-unprefixed-ignores-target-declaration"),
    ],
)
def test_prefixed_attribute_follows_any_attribute_namespace_and_processing(
    namespace: str, attribute: str, processing: str, *, valid: bool
) -> None:
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t"><xs:attribute name="g" type="xs:int"/>'
        '<xs:element name="r"><xs:complexType><xs:sequence/>'
        f'<xs:anyAttribute namespace="{namespace}" processContents="{processing}"/></xs:complexType>'
        "</xs:element></xs:schema>"
    )
    assert check(schema, f"<t:r xmlns:t='urn:t' xmlns:x='urn:x' {attribute}/>").valid is valid


@pytest.mark.parametrize(
    ("declaration", "attribute", "valid"),
    [
        pytest.param('<xs:attribute ref="t:g"/>', "t:g='12'", True, id="ref-valid-value"),
        pytest.param('<xs:attribute ref="t:g"/>', "t:g='zz'", False, id="ref-invalid-value"),
        pytest.param('<xs:attribute ref="t:g" use="required"/>', "", False, id="ref-required-missing"),
        pytest.param('<xs:attribute ref="t:g" use="required"/>', "t:g='12'", True, id="ref-required-present"),
        pytest.param('<xs:attribute ref="t:g" use="prohibited"/>', "t:g='12'", False, id="ref-prohibited-present"),
        pytest.param('<xs:attribute name="l" type="xs:int" form="qualified"/>', "t:l='12'", True, id="form-qualified"),
        pytest.param(
            '<xs:attribute name="l" type="xs:int" form="qualified"/>', "t:l='zz'", False, id="form-qualified-value"
        ),
        pytest.param(
            '<xs:attribute name="l" type="xs:int" form="qualified"/>', "l='12'", False, id="form-qualified-rejects-bare"
        ),
        pytest.param('<xs:attribute name="l" type="xs:int"/>', "l='12'", True, id="unqualified-by-default"),
        pytest.param('<xs:attribute name="l" type="xs:int"/>', "t:l='12'", False, id="unqualified-rejects-prefixed"),
        pytest.param(
            '<xs:attribute name="l" type="xs:int" form="unqualified"/>',
            "t:l='12'",
            False,
            id="form-unqualified-rejects-prefixed",
        ),
        pytest.param(
            '<xs:attribute name="l" type="xs:int" form=" qualified&#9;"/>', "t:l='12'", True, id="form-collapsed"
        ),
        pytest.param(
            '<xs:attribute name="l" type="xs:int" form=" qualified&#9;"/>',
            "l='12'",
            False,
            id="form-collapsed-rejects-bare",
        ),
    ],
)
def test_declared_prefixed_attribute_is_validated(declaration: str, attribute: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t"><xs:attribute name="g" type="xs:int"/>'
        f'<xs:element name="r"><xs:complexType><xs:sequence/>{declaration}</xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, f"<t:r xmlns:t='urn:t' {attribute}/>").valid is valid


def test_attribute_form_default_qualifies_local_declarations() -> None:
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t" attributeFormDefault="qualified">'
        '<xs:element name="r"><xs:complexType><xs:sequence/><xs:attribute name="l" type="xs:int"/>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<t:r xmlns:t='urn:t' t:l='12'/>").valid
    assert not check(schema, "<t:r xmlns:t='urn:t' l='12'/>").valid


@pytest.mark.parametrize(
    ("default", "form", "child", "valid"),
    [
        pytest.param("unqualified", "qualified", "<t:c>1</t:c>", True, id="qualified-over-unqualified-default"),
        pytest.param("unqualified", "qualified", "<c>1</c>", False, id="qualified-rejects-unqualified-child"),
        pytest.param("qualified", "unqualified", "<c>1</c>", True, id="unqualified-over-qualified-default"),
        pytest.param("qualified", "unqualified", "<t:c>1</t:c>", False, id="unqualified-rejects-qualified-child"),
        pytest.param("qualified", "qualified", "<t:c>1</t:c>", True, id="qualified-as-the-default"),
        pytest.param("unqualified", "unqualified", "<c>1</c>", True, id="unqualified-as-the-default"),
        pytest.param("unqualified", " qualified&#10;", "<t:c>1</t:c>", True, id="collapsed-qualified"),
        pytest.param("unqualified", " qualified&#10;", "<c>1</c>", False, id="collapsed-qualified-rejects"),
        pytest.param("qualified", "&#9;unqualified ", "<c>1</c>", True, id="collapsed-unqualified"),
        pytest.param("qualified", "&#9;unqualified ", "<t:c>1</t:c>", False, id="collapsed-unqualified-rejects"),
    ],
)
def test_local_element_form_overrides_the_default(default: str, form: str, child: str, *, valid: bool) -> None:
    # XSD 1.0 3.3.2: a local element declaration's form, else elementFormDefault, decides its target namespace
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t" elementFormDefault="{default}">'
        f'<xs:element name="r"><xs:complexType><xs:sequence><xs:element name="c" type="xs:int" form="{form}"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, f"<t:r xmlns:t='urn:t'>{child}</t:r>").valid is valid


@pytest.mark.parametrize(
    "content",
    [
        pytest.param('<xs:sequence><xs:element name="l" type="xs:int" form="{form}"/></xs:sequence>', id="element"),
        pytest.param('<xs:sequence/><xs:attribute name="l" type="xs:int" form="{form}"/>', id="attribute"),
    ],
)
@pytest.mark.parametrize(
    ("form", "shown"),
    [
        pytest.param("QUALIFIED", "QUALIFIED", id="case"),
        pytest.param("", "", id="empty"),
        pytest.param("qualified unqualified", "qualified unqualified", id="two-tokens"),
        pytest.param("qualified&#160;", "qualified\u00a0", id="non-xml-space"),
    ],
)
def test_form_outside_its_values_is_refused(content: str, form: str, shown: str) -> None:
    with pytest.raises(ValueError, match=f"^form must be qualified or unqualified, not '{shown}'$"):
        XMLSchema(
            f'<xs:schema {_XS} targetNamespace="urn:t"><xs:element name="r"><xs:complexType>'
            f"{content.format(form=form)}</xs:complexType></xs:element></xs:schema>"
        )


@pytest.mark.parametrize("default", ["elementFormDefault", "attributeFormDefault"])
@pytest.mark.parametrize(
    ("value", "shown"),
    [
        pytest.param("yes", "yes", id="other-word"),
        pytest.param("", "", id="empty"),
        pytest.param("qualified unqualified", "qualified unqualified", id="two-tokens"),
    ],
)
def test_form_default_outside_its_values_is_refused(default: str, value: str, shown: str) -> None:
    with pytest.raises(ValueError, match=f"^{default} must be qualified or unqualified, not '{shown}'$"):
        XMLSchema(f'<xs:schema {_XS} {default}="{value}"><xs:element name="r"/></xs:schema>')


@pytest.mark.parametrize(
    ("instance", "valid"),
    [
        pytest.param("<t:r xmlns:t='urn:t' t:a='1'><t:c>1</t:c></t:r>", True, id="qualified"),
        pytest.param("<t:r xmlns:t='urn:t' t:a='1'><c>1</c></t:r>", False, id="unqualified-element"),
        pytest.param("<t:r xmlns:t='urn:t' a='1'><t:c>1</t:c></t:r>", False, id="unqualified-attribute"),
    ],
)
def test_form_defaults_are_whitespace_collapsed(instance: str, *, valid: bool) -> None:
    # formChoice derives from NMTOKEN, so the defaults collapse like form does
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t" elementFormDefault=" qualified&#10;"'
        ' attributeFormDefault="&#9;qualified "><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="c" type="xs:int"/></xs:sequence><xs:attribute name="a" type="xs:int"/></xs:complexType>'
        "</xs:element></xs:schema>"
    )
    assert check(schema, instance).valid is valid


@pytest.mark.parametrize(
    ("element", "instance", "valid"),
    [
        pytest.param('<xs:complexType mixed=" 1 "><xs:sequence/></xs:complexType>', "<r>t</r>", True, id="mixed-one"),
        pytest.param('<xs:complexType mixed="0"><xs:sequence/></xs:complexType>', "<r>t</r>", False, id="mixed-zero"),
        pytest.param(
            '<xs:complexType mixed="&#9;true&#10;"><xs:sequence/></xs:complexType>', "<r>t</r>", True, id="mixed-true"
        ),
        pytest.param(
            '<xs:complexType><xs:complexContent mixed="1"><xs:restriction base="xs:anyType"><xs:sequence/>'
            "</xs:restriction></xs:complexContent></xs:complexType>",
            "<r>t</r>",
            True,
            id="complex-content-mixed-one",
        ),
        pytest.param('<xs:complexType abstract=" 0"/>', "<r/>", True, id="abstract-zero"),
    ],
)
def test_boolean_schema_attributes_take_every_lexical_form(element: str, instance: str, *, valid: bool) -> None:
    # abstract, nillable and mixed are xs:boolean: true, false, 1 and 0, whitespace collapsed
    schema = f'<xs:schema {_XS}><xs:element name="r">{element}</xs:element></xs:schema>'
    assert check(schema, instance).valid is valid


@pytest.mark.parametrize(
    ("attribute", "valid"),
    [
        pytest.param('nillable=" 1"', True, id="nillable-one"),
        pytest.param('nillable="0 "', False, id="nillable-zero"),
    ],
)
def test_nillable_one_admits_xsi_nil(attribute: str, *, valid: bool) -> None:
    schema = f'<xs:schema {_XS}><xs:element name="r" type="xs:int" {attribute}/></xs:schema>'
    assert check(schema, f"<r {_XSI} xsi:nil='true'/>").valid is valid


def test_abstract_one_makes_an_element_abstract() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="r" abstract="1"/></xs:schema>'
    assert not check(schema, "<r/>").valid


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        pytest.param(
            '<xs:element name="r" abstract="True"/>',
            "abstract must be true, false, 1 or 0, not 'True'",
            id="element-abstract",
        ),
        pytest.param(
            '<xs:element name="r" nillable=""/>', "nillable must be true, false, 1 or 0, not ''", id="element-nillable"
        ),
        pytest.param(
            '<xs:element name="r"><xs:complexType mixed="yes"/></xs:element>',
            "mixed must be true, false, 1 or 0, not 'yes'",
            id="complex-type-mixed",
        ),
        pytest.param(
            '<xs:complexType name="t" abstract="yes no"/><xs:element name="r"/>',
            "abstract must be true, false, 1 or 0, not 'yes no'",
            id="complex-type-abstract",
        ),
        pytest.param(
            '<xs:element name="r"><xs:complexType><xs:complexContent mixed="on"><xs:extension base="xs:anyType"/>'
            "</xs:complexContent></xs:complexType></xs:element>",
            "mixed must be true, false, 1 or 0, not 'on'",
            id="complex-content-mixed",
        ),
        pytest.param(
            '<xs:simpleType name="s"><xs:restriction base="xs:string"><xs:minLength value="1" fixed="yes"/>'
            "</xs:restriction></xs:simpleType>",
            "fixed must be true, false, 1 or 0, not 'yes'",
            id="facet-fixed",
        ),
    ],
)
def test_boolean_schema_attribute_outside_its_lexical_space_is_refused(declaration: str, message: str) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        XMLSchema(f"<xs:schema {_XS}>{declaration}</xs:schema>")


@pytest.mark.parametrize(
    "facet",
    [
        pytest.param('<xs:minLength value="1" fixed=" true "/>', id="collapsed-true"),
        pytest.param('<xs:maxLength value="3" fixed="0"/>', id="zero"),
        pytest.param('<o:length xmlns:o="urn:o" fixed="yes"/>', id="foreign-element"),
    ],
)
def test_facet_fixed_compiles(facet: str) -> None:
    # xs:boolean collapses whitespace and reads 1 and 0; an element of another namespace is no facet
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:simpleType><xs:restriction base="xs:string">{facet}'
        "</xs:restriction></xs:simpleType></xs:element></xs:schema>"
    )
    assert check(schema, "<r>ab</r>").valid


@pytest.mark.parametrize(
    ("facet", "name"),
    [
        pytest.param('<xs:pattern value="a+" fixed="true"/>', "pattern", id="pattern-true"),
        pytest.param('<xs:enumeration value="ab" fixed="false"/>', "enumeration", id="enumeration-false"),
    ],
)
def test_facet_without_fixed_property_refuses_fixed(facet: str, name: str) -> None:
    # Datatypes 4.3.4 and 4.3.5: neither facet has a {fixed} property, and the schema for schemas prohibits it
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:simpleType><xs:restriction base="xs:string">{facet}'
        "</xs:restriction></xs:simpleType></xs:element></xs:schema>"
    )
    with pytest.raises(ValueError, match=f"^xs:{name} takes no fixed attribute"):
        XMLSchema(schema)


def _restricts(name: str, base: str, facets: str) -> str:
    return f'<xs:simpleType name="{name}"><xs:restriction base="{base}">{facets}</xs:restriction></xs:simpleType>'


@pytest.mark.parametrize(
    ("types", "facet"),
    [
        pytest.param(
            _restricts("b", "xs:string", '<xs:maxLength value="5" fixed="true"/>')
            + _restricts("d", "b", '<xs:maxLength value="3"/>'),
            "maxLength",
            id="max-length",
        ),
        pytest.param(
            _restricts("b", "xs:int", '<xs:minInclusive value="5" fixed="1"/>')
            + _restricts("m", "b", '<xs:maxInclusive value="9"/>')
            + _restricts("d", "m", '<xs:minInclusive value="6"/>'),
            "minInclusive",
            id="min-inclusive-two-levels",
        ),
        pytest.param(
            _restricts("b", "xs:string", '<xs:whiteSpace value="replace" fixed="true"/>')
            + _restricts("d", "b", '<xs:whiteSpace value="collapse"/>'),
            "whiteSpace",
            id="white-space",
        ),
        pytest.param(_restricts("d", "xs:integer", '<xs:fractionDigits value="2"/>'), "fractionDigits", id="integer"),
    ],
)
def test_restriction_changing_a_fixed_facet_is_refused(types: str, facet: str) -> None:
    # Datatypes 4.3.1-4.3.12: a facet whose {fixed} is true keeps its value in every type derived from the one fixing it
    with pytest.raises(ValueError, match=f"^simple type 'd' changes {facet}, which its base type fixes$"):
        XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    ("fixed", "length", "message"),
    [
        pytest.param(' fixed="true"', "3", "changes maxLength, which its base type fixes", id="fixed"),
        pytest.param("", "9", "gives maxLength a value its base type does not allow", id="widened"),
    ],
)
def test_simple_content_facet_beside_an_inline_type_is_checked_against_it(
    fixed: str, length: str, message: str
) -> None:
    # Structures 3.4.2 {content type} clause 1.1: the content restricts the inline type with the facets beside it
    content = (
        '<xs:complexType name="b"><xs:simpleContent><xs:extension base="t"/></xs:simpleContent></xs:complexType>'
        '<xs:complexType name="d"><xs:simpleContent><xs:restriction base="b"><xs:simpleType>'
        f'<xs:restriction base="t"/></xs:simpleType><xs:maxLength value="{length}"/></xs:restriction>'
        "</xs:simpleContent></xs:complexType>"
    )
    types = _restricts("t", "xs:string", f'<xs:maxLength value="5"{fixed}/>') + content
    with pytest.raises(ValueError, match=f"^the simple content of complex type 'd' {message}$"):
        XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


def test_simple_content_facet_narrowing_an_inline_type_compiles() -> None:
    content = (
        '<xs:complexType name="b"><xs:simpleContent><xs:extension base="t"/></xs:simpleContent></xs:complexType>'
        '<xs:complexType name="d"><xs:simpleContent><xs:restriction base="b"><xs:simpleType>'
        '<xs:restriction base="t"/></xs:simpleType><xs:maxLength value="3"/></xs:restriction>'
        "</xs:simpleContent></xs:complexType>"
    )
    types = _restricts("t", "xs:string", '<xs:maxLength value="5"/>') + content
    compiled = XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')
    assert [compiled.is_valid(parse_xml(f"<r>{text}</r>")) for text in ("abc", "abcd")] == [True, False]


@pytest.mark.parametrize(
    ("types", "value"),
    [
        pytest.param(
            _restricts("b", "xs:decimal", '<xs:maxInclusive value="5" fixed="true"/>')
            + _restricts("d", "b", '<xs:maxInclusive value="5.0"/>'),
            "4",
            id="same-value-spelled-otherwise",
        ),
        pytest.param(
            _restricts("b", "xs:string", '<xs:maxLength value="5" fixed="true"/>')
            + _restricts("m", "b", '<xs:maxLength value="5"/>')
            + _restricts("d", "m", '<xs:maxLength value="4"/>'),
            "4",
            id="restated-without-fixed",
        ),
        pytest.param(_restricts("d", "xs:integer", '<xs:fractionDigits value="0"/>'), "4", id="integer-zero"),
        pytest.param(
            _restricts("b", "xs:string", '<xs:length value="2" fixed="true"/>')
            + _restricts("d", "b", '<xs:length value="2"/>'),
            "ab",
            id="length",
        ),
        pytest.param(
            _restricts("b", "xs:string", '<xs:minLength value="1" fixed="true"/>')
            + _restricts("d", "b", '<xs:minLength value="1"/>'),
            "4",
            id="min-length",
        ),
        pytest.param(
            _restricts("b", "xs:decimal", '<xs:totalDigits value="3" fixed="true"/>')
            + _restricts("d", "b", '<xs:totalDigits value="3"/>'),
            "4",
            id="total-digits",
        ),
        pytest.param(
            _restricts("b", "xs:decimal", '<xs:fractionDigits value="1" fixed="true"/>')
            + _restricts("d", "b", '<xs:fractionDigits value="1"/>'),
            "4",
            id="fraction-digits",
        ),
    ],
)
def test_restriction_keeping_a_fixed_facet_compiles(types: str, value: str) -> None:
    # the type that restates a fixed facet without fixed="true" lets the types derived from it change the facet again
    assert check(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>', f"<r>{value}</r>").valid


@pytest.mark.parametrize(
    ("base", "base_facets", "facets", "facet"),
    [
        pytest.param(
            "xs:string",
            '<xs:whiteSpace value="collapse"/>',
            '<xs:whiteSpace value="replace"/>',
            "whiteSpace",
            id="white-space-replace-under-collapse",
        ),
        pytest.param(
            "xs:string",
            '<xs:whiteSpace value="replace"/>',
            '<xs:whiteSpace value="preserve"/>',
            "whiteSpace",
            id="white-space-preserve-under-replace",
        ),
        pytest.param("xs:token", "", '<xs:whiteSpace value="preserve"/>', "whiteSpace", id="white-space-built-in"),
        pytest.param("xs:string", '<xs:length value="5"/>', '<xs:length value="2"/>', "length", id="length"),
        pytest.param(
            "xs:string", '<xs:maxLength value="3"/>', '<xs:length value="4"/>', "length", id="length-past-max-length"
        ),
        pytest.param(
            "xs:string", '<xs:minLength value="5"/>', '<xs:minLength value="2"/>', "minLength", id="min-length-lowered"
        ),
        pytest.param(
            "xs:string",
            '<xs:maxLength value="3"/>',
            '<xs:minLength value="4"/>',
            "minLength",
            id="min-length-past-max-length",
        ),
        pytest.param(
            "xs:string", '<xs:maxLength value="5"/>', '<xs:maxLength value="9"/>', "maxLength", id="max-length-raised"
        ),
        pytest.param(
            "xs:string",
            '<xs:length value="5"/>',
            '<xs:maxLength value="4"/>',
            "maxLength",
            id="max-length-under-length",
        ),
        pytest.param(
            "xs:int",
            '<xs:maxInclusive value="5"/>',
            '<xs:maxInclusive value="9"/>',
            "maxInclusive",
            id="max-inclusive-raised",
        ),
        pytest.param(
            "xs:int",
            '<xs:maxExclusive value="5"/>',
            '<xs:maxInclusive value="5"/>',
            "maxInclusive",
            id="max-inclusive-at-max-exclusive",
        ),
        pytest.param(
            "xs:int",
            '<xs:maxInclusive value="5"/>',
            '<xs:minExclusive value="5"/>',
            "minExclusive",
            id="min-exclusive-at-max-inclusive",
        ),
        pytest.param(
            "xs:double",
            '<xs:maxExclusive value="INF"/>',
            '<xs:maxInclusive value="INF"/>',
            "maxInclusive",
            id="max-inclusive-infinity-at-max-exclusive",
        ),
        pytest.param(
            "xs:float",
            '<xs:maxExclusive value="1e30"/>',
            '<xs:maxInclusive value="1e30"/>',
            "maxInclusive",
            id="large-equal-bounds",
        ),
        pytest.param(
            "xs:double",
            '<xs:maxInclusive value="1.5"/>',
            '<xs:maxInclusive value="1.6"/>',
            "maxInclusive",
            id="double-max-inclusive-raised",
        ),
        pytest.param(
            "xs:decimal",
            '<xs:minInclusive value="5"/>',
            '<xs:minInclusive value="2.5"/>',
            "minInclusive",
            id="min-inclusive-lowered",
        ),
        pytest.param(
            "xs:int",
            '<xs:maxInclusive value="5"/>',
            '<xs:minInclusive value="6"/>',
            "minInclusive",
            id="min-inclusive-past-max-inclusive",
        ),
        pytest.param(
            "xs:double",
            '<xs:minExclusive value="1e3"/>',
            '<xs:minExclusive value="10"/>',
            "minExclusive",
            id="min-exclusive-lowered",
        ),
        pytest.param(
            "xs:date",
            '<xs:maxInclusive value="2000-01-01Z"/>',
            '<xs:maxExclusive value="2001-01-01Z"/>',
            "maxExclusive",
            id="max-exclusive-past-max-inclusive",
        ),
        pytest.param(
            "xs:decimal",
            '<xs:totalDigits value="5"/>',
            '<xs:totalDigits value="9"/>',
            "totalDigits",
            id="total-digits-raised",
        ),
        pytest.param(
            "xs:decimal",
            '<xs:fractionDigits value="2"/>',
            '<xs:fractionDigits value="4"/>',
            "fractionDigits",
            id="fraction-digits-raised",
        ),
        pytest.param(
            "xs:decimal",
            '<xs:totalDigits value="3"/>',
            '<xs:fractionDigits value="4"/>',
            "fractionDigits",
            id="fraction-digits-past-total-digits",
        ),
        pytest.param(
            "xs:string", '<xs:minLength value="5"/>', '<xs:length value="3"/>', "length", id="length-under-min-length"
        ),
        pytest.param(
            "xs:string", '<xs:length value="3"/>', '<xs:minLength value="4"/>', "minLength", id="min-length-past-length"
        ),
        pytest.param(
            "xs:string",
            '<xs:minLength value="5"/>',
            '<xs:maxLength value="3"/>',
            "maxLength",
            id="max-length-under-min-length",
        ),
        pytest.param(
            "xs:decimal",
            '<xs:fractionDigits value="3"/>',
            '<xs:totalDigits value="2"/>',
            "totalDigits",
            id="total-digits-under-fraction-digits",
        ),
    ],
)
def test_restriction_widening_its_base_is_refused(base: str, base_facets: str, facets: str, facet: str) -> None:
    # Datatypes 4.3.1.4-4.3.12.4: each facet of a restriction narrows the value space of its base, never widens it
    types = _restricts("b", base, base_facets) + _restricts("d", "b", facets)
    with pytest.raises(ValueError, match=f"^simple type 'd' gives {facet} a value its base type does not allow$"):
        XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    ("base", "base_facets", "facets", "value"),
    [
        pytest.param(
            "xs:string",
            '<xs:whiteSpace value="replace"/>',
            '<xs:whiteSpace value="collapse"/>',
            "a",
            id="white-space-collapse-under-replace",
        ),
        pytest.param(
            "xs:string",
            '<xs:minLength value="1"/><xs:maxLength value="5"/>',
            '<xs:length value="3"/>',
            "abc",
            id="length-between",
        ),
        pytest.param(
            "xs:int", '<xs:maxExclusive value="9"/>', '<xs:maxExclusive value="9"/>', "8", id="max-exclusive-kept"
        ),
        pytest.param(
            "xs:int",
            '<xs:minInclusive value="1"/>',
            '<xs:minExclusive value="1"/>',
            "2",
            id="min-exclusive-at-min-inclusive",
        ),
        pytest.param(
            "xs:date",
            '<xs:maxInclusive value="2000-01-01Z"/>',
            '<xs:maxInclusive value="2000-01-01"/>',
            "1999-01-01",
            id="unordered-dates",
        ),
        pytest.param(
            "xs:decimal",
            '<xs:totalDigits value="5"/>',
            '<xs:fractionDigits value="2"/>',
            "1.5",
            id="fraction-digits-under-total-digits",
        ),
        pytest.param("xs:string", '<xs:length value="3"/>', '<xs:length value="3"/>', "abc", id="length-kept"),
        pytest.param(
            "xs:string",
            '<xs:length value="3"/>',
            '<xs:minLength value="3"/><xs:maxLength value="3"/>',
            "abc",
            id="lengths-at-length",
        ),
        pytest.param(
            "xs:string",
            '<xs:minLength value="1"/><xs:maxLength value="5"/>',
            '<xs:minLength value="2"/><xs:maxLength value="4"/>',
            "abc",
            id="lengths-inside",
        ),
        pytest.param(
            "xs:decimal",
            '<xs:totalDigits value="5"/><xs:fractionDigits value="3"/>',
            '<xs:totalDigits value="4"/><xs:fractionDigits value="1"/>',
            "1.5",
            id="digits-inside",
        ),
    ],
)
def test_restriction_narrowing_its_base_compiles(base: str, base_facets: str, facets: str, value: str) -> None:
    # a timezone within fourteen hours leaves the two dates unordered (Datatypes 3.2.7.4), so neither bound widens
    types = _restricts("b", base, base_facets) + _restricts("d", "b", facets)
    assert check(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>', f"<r>{value}</r>").valid


def test_restriction_of_a_nan_bound_is_not_refused() -> None:
    # NaN is unordered with every other value, so no valid-restriction rule places 10 against it
    types = _restricts("b", "xs:double", '<xs:maxInclusive value="NaN"/>')
    types += _restricts("d", "b", '<xs:maxInclusive value="10"/>')
    assert XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    ("base", "facet", "name"),
    [
        pytest.param("xs:int", '<xs:maxInclusive value="x"/>', "maxInclusive", id="letters-on-int"),
        pytest.param("xs:int", '<xs:minInclusive value="1.5"/>', "minInclusive", id="fraction-on-int"),
        pytest.param("xs:decimal", '<xs:maxExclusive value="1e3"/>', "maxExclusive", id="exponent-on-decimal"),
        pytest.param("xs:double", '<xs:minExclusive value="ten"/>', "minExclusive", id="word-on-double"),
        pytest.param("xs:date", '<xs:maxInclusive value="2000-13-01"/>', "maxInclusive", id="month-13-on-date"),
        pytest.param("xs:duration", '<xs:minInclusive value="P"/>', "minInclusive", id="empty-duration"),
        pytest.param("xs:duration", '<xs:maxInclusive value="forever"/>', "maxInclusive", id="word-on-duration"),
        pytest.param("xs:date", '<xs:maxInclusive value=""/>', "maxInclusive", id="empty-date"),
        pytest.param("xs:gMonth", '<xs:maxInclusive value="--13"/>', "maxInclusive", id="month-13-on-g-month"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="abc"/>', "maxInclusive", id="letters-on-decimal"),
        pytest.param("b", '<xs:maxInclusive value="x"/>', "maxInclusive", id="through-a-restriction"),
    ],
)
def test_bound_that_is_no_value_of_its_type_is_refused(base: str, facet: str, name: str) -> None:
    # Datatypes 4.3.7.2-4.3.10.2: a bound's {value} is in the value space of the base type
    types = _restricts("b", "xs:int", '<xs:pattern value="[0-9]+"/>') + _restricts("d", base, facet)
    with pytest.raises(ValueError, match=f"^simple type 'd' gives {name} a value its base type does not allow$"):
        XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    ("base", "base_facets", "facets", "value"),
    [
        pytest.param(
            "xs:int", '<xs:maxExclusive value="10"/>', '<xs:maxExclusive value="10"/>', "9", id="restated-exclusive"
        ),
        pytest.param("xs:int", '<xs:pattern value="[0-5]"/>', '<xs:maxInclusive value="9"/>', "5", id="past-a-pattern"),
        pytest.param("xs:decimal", "", '<xs:minInclusive value=" +01.50 "/>', "2", id="spaced-and-signed"),
        pytest.param("xs:double", "", '<xs:maxInclusive value="INF"/>', "1e300", id="infinity"),
    ],
)
def test_bound_judged_by_the_built_in_type(base: str, base_facets: str, facets: str, value: str) -> None:
    # the base's own facets do not bound a bound: 4.3.7.4 lets a restriction restate the base's maxExclusive
    types = _restricts("b", base, base_facets) + _restricts("d", "b", facets)
    assert check(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>', f"<r>{value}</r>").valid


@pytest.mark.parametrize(
    ("declarations", "subject"),
    [
        pytest.param(
            '<xs:element name="r"><xs:simpleType><xs:restriction base="b"><xs:maxLength value="9"/></xs:restriction>'
            "</xs:simpleType></xs:element>",
            "an anonymous simple type",
            id="anonymous",
        ),
        pytest.param(
            '<xs:complexType name="s"><xs:simpleContent><xs:extension base="b"/></xs:simpleContent></xs:complexType>'
            '<xs:complexType name="c"><xs:simpleContent><xs:restriction base="s"><xs:maxLength value="9"/>'
            '</xs:restriction></xs:simpleContent></xs:complexType><xs:element name="r" type="c"/>',
            "the simple content of complex type 'c'",
            id="simple-content",
        ),
        pytest.param(
            '<xs:complexType name="s"><xs:simpleContent><xs:extension base="b"/></xs:simpleContent></xs:complexType>'
            '<xs:element name="r"><xs:complexType><xs:simpleContent><xs:restriction base="s"><xs:maxLength value="9"/>'
            "</xs:restriction></xs:simpleContent></xs:complexType></xs:element>",
            "the simple content of an anonymous complex type",
            id="simple-content-of-an-anonymous-type",
        ),
    ],
)
def test_restriction_widening_names_its_type(declarations: str, subject: str) -> None:
    base = _restricts("b", "xs:string", '<xs:maxLength value="5"/>')
    with pytest.raises(
        ValueError, match=f"^{re.escape(subject)} gives maxLength a value its base type does not allow$"
    ):
        XMLSchema(f"<xs:schema {_XS}>{base}{declarations}</xs:schema>")


_COLLAPSING: Final[str] = (
    '<xs:simpleType name="b"><xs:restriction base="xs:string"><xs:whiteSpace value="collapse"/></xs:restriction>'
    "</xs:simpleType>"
)


@pytest.mark.parametrize(
    ("types", "base"),
    [
        pytest.param(_COLLAPSING, "b", id="one-level"),
        pytest.param(
            f'{_COLLAPSING}<xs:simpleType name="m"><xs:restriction base="b"/></xs:simpleType>', "m", id="two-levels"
        ),
    ],
)
def test_restriction_keeps_white_space_of_its_base(types: str, base: str) -> None:
    # Datatypes 4.1.5: a restriction's {facets} are its base's, so whiteSpace comes from the base it does not restate
    schema = (
        f'<xs:schema {_XS}>{types}<xs:element name="r"><xs:simpleType><xs:restriction base="{base}">'
        '<xs:enumeration value="a b"/></xs:restriction></xs:simpleType></xs:element></xs:schema>'
    )
    assert check(schema, "<r>  a   b </r>").valid


@pytest.mark.parametrize(
    ("facet", "message"),
    [
        pytest.param('<xs:whiteSpace value="bogus"/>', "not 'bogus'", id="unknown"),
        pytest.param('<xs:whiteSpace value="Collapse"/>', "not 'Collapse'", id="case"),
        pytest.param("<xs:whiteSpace/>", "not ''", id="missing"),
    ],
)
def test_white_space_facet_outside_its_values_is_refused(facet: str, message: str) -> None:
    # XSD 1.0 Part 2 section 4.3.6.2: value is required and one of preserve, replace or collapse
    schema = (
        f'<xs:schema {_XS}><xs:simpleType name="s"><xs:restriction base="xs:string">{facet}</xs:restriction>'
        "</xs:simpleType></xs:schema>"
    )
    with pytest.raises(ValueError, match=f"^whiteSpace must be preserve, replace or collapse, {re.escape(message)}$"):
        XMLSchema(schema)


@pytest.mark.parametrize(
    ("facet", "valid"),
    [
        pytest.param('<xs:whiteSpace value=" collapse "/>', True, id="collapse-written-with-spaces"),
        pytest.param('<xs:whiteSpace value="preserve"/>', False, id="preserve"),
        pytest.param(
            '<xs:annotation><xs:appinfo><xs:whiteSpace value="bogus"/></xs:appinfo></xs:annotation>',
            False,
            id="in-annotation-content",
        ),
    ],
)
def test_white_space_facet_value_is_read_as_a_token(facet: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:simpleType><xs:restriction base="xs:string">{facet}'
        '<xs:pattern value="a b"/></xs:restriction></xs:simpleType></xs:element></xs:schema>'
    )
    assert check(schema, "<r>  a   b </r>").valid is valid


def test_boolean_schema_attribute_in_annotation_content_is_ignored() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:annotation><xs:appinfo><xs:complexType mixed="yes"/></xs:appinfo></xs:annotation>'
        '<xs:element name="r"/></xs:schema>'
    )
    assert check(schema, "<r/>").valid


@pytest.mark.parametrize(
    ("declarations", "content", "kind"),
    [
        pytest.param(
            '<xs:element name="g" type="xs:int" form="qualified"/>', "<xs:sequence/>", "element", id="global-element"
        ),
        pytest.param(
            '<xs:attribute name="a" type="xs:int" form="unqualified"/>',
            "<xs:sequence/>",
            "attribute",
            id="global-attribute",
        ),
        pytest.param(
            '<xs:element name="g" type="xs:int"/>',
            '<xs:sequence><xs:element ref="t:g" form="qualified"/></xs:sequence>',
            "element",
            id="element-ref",
        ),
        pytest.param(
            '<xs:attribute name="a" type="xs:int"/>',
            '<xs:sequence/><xs:attribute ref="t:a" form="qualified"/>',
            "attribute",
            id="attribute-ref",
        ),
    ],
)
def test_form_outside_a_local_declaration_is_refused(declarations: str, content: str, kind: str) -> None:
    # the schema for schemas gives a global declaration no form, and src-element.2.2 and src-attribute.3.2 forbid it
    # beside ref
    with pytest.raises(ValueError, match=f"^form is allowed only on a local {kind} declaration$"):
        XMLSchema(
            f'<xs:schema {_XS} xmlns:t="urn:t" targetNamespace="urn:t">{declarations}<xs:element name="r">'
            f"<xs:complexType>{content}</xs:complexType></xs:element></xs:schema>"
        )


def test_form_on_an_attribute_group_member_qualifies_it() -> None:
    schema = (
        f'<xs:schema {_XS} xmlns:t="urn:t" targetNamespace="urn:t"><xs:attributeGroup name="g">'
        '<xs:attribute name="l" type="xs:int" form="qualified"/></xs:attributeGroup><xs:element name="r">'
        '<xs:complexType><xs:sequence/><xs:attributeGroup ref="t:g"/></xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, "<t:r xmlns:t='urn:t' t:l='12'/>").valid
    assert not check(schema, "<t:r xmlns:t='urn:t' l='12'/>").valid


@pytest.mark.parametrize(
    ("attribute", "valid"),
    [
        pytest.param("t:g='12'", True, id="wildcard-declaration-valid"),
        pytest.param("t:g='zz'", False, id="wildcard-declaration-invalid"),
    ],
)
def test_wide_type_validates_wildcard_admitted_global_declaration(attribute: str, *, valid: bool) -> None:
    declarations = "".join(f'<xs:attribute name="item{index}" type="xs:string"/>' for index in range(32))
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t"><xs:attribute name="g" type="xs:int"/>'
        f'<xs:element name="r"><xs:complexType><xs:sequence/>{declarations}'
        '<xs:anyAttribute namespace="urn:t urn:x" processContents="lax"/></xs:complexType></xs:element></xs:schema>'
    )
    items = " ".join(f'item{index}="text"' for index in range(32))
    assert check(schema, f"<t:r xmlns:t='urn:t' xmlns:x='urn:x' {items} x:da='1' {attribute}/>").valid is valid


@pytest.mark.parametrize(
    ("attribute", "valid"),
    [
        pytest.param("t:g='12'", True, id="declared-prefixed-valid"),
        pytest.param("t:g='zz'", False, id="declared-prefixed-invalid"),
        pytest.param("", False, id="declared-prefixed-required-missing"),
        pytest.param("t:g='12' t:item0='text'", False, id="same-local-name-in-another-namespace"),
        pytest.param("x:g='zz' t:g='12'", True, id="same-local-name-in-another-namespace-probed-first"),
        pytest.param("g='zz' t:g='12'", True, id="same-local-name-without-namespace-probed-first"),
    ],
)
def test_wide_type_matches_prefixed_declaration(attribute: str, *, valid: bool) -> None:
    declarations = "".join(f'<xs:attribute name="item{index}" type="xs:string"/>' for index in range(32))
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t"><xs:attribute name="g" type="xs:int"/>'
        f'<xs:element name="r"><xs:complexType><xs:sequence/>{declarations}'
        '<xs:attribute ref="t:g" use="required"/><xs:anyAttribute namespace="urn:x ##local" processContents="skip"/>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    items = " ".join(f'item{index}="text"' for index in range(32))
    assert check(schema, f"<t:r xmlns:t='urn:t' xmlns:x='urn:x' {items} {attribute}/>").valid is valid


@pytest.mark.parametrize(
    ("attribute", "valid"),
    [
        pytest.param("xsi:type='t'", True, id="type"),
        pytest.param("xsi:nil='true'", True, id="nil"),
        pytest.param("xsi:schemaLocation='urn:x a.xsd'", True, id="schema-location"),
        pytest.param("xsi:noNamespaceSchemaLocation='a.xsd'", True, id="no-namespace-schema-location"),
        pytest.param("xsi:other='1'", False, id="other-xsi-attribute-is-checked"),
        pytest.param("xmlns:x='urn:x'", True, id="namespace-declaration-exempt"),
        pytest.param("xsi:kind='1'", False, id="same-length-xsi-attribute-is-checked"),
        pytest.param("xml:lang='en'", False, id="xml-attribute-is-checked"),
    ],
)
def test_exempt_and_checked_namespace_attributes(attribute: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="t"><xs:sequence/></xs:complexType>'
        '<xs:element name="r" type="t" nillable="true"/></xs:schema>'
    )
    assert check(schema, f"<r xmlns:xsi='http://www.w3.org/2001/XMLSchema-instance' {attribute}/>").valid is valid


def test_prefix_bound_only_in_an_earlier_sibling_has_no_namespace() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="html"><xs:complexType><xs:sequence>'
        '<xs:element name="head" minOccurs="0"><xs:complexType/></xs:element>'
        '<xs:element name="body"><xs:complexType><xs:sequence>'
        '<xs:element name="c" minOccurs="0" maxOccurs="unbounded"><xs:complexType>'
        '<xs:anyAttribute namespace="##local" processContents="skip"/></xs:complexType></xs:element>'
        "</xs:sequence></xs:complexType></xs:element>"
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert (
        XMLSchema(schema)
        .validate(parse("<html><head></head><body><c xmlns:p='urn:p'></c><c p:a='1'></c></body></html>"))
        .valid
    )


def test_unbound_prefixed_attribute_does_not_match_a_declaration() -> None:
    declarations = "".join(f'<xs:attribute name="item{index}" type="xs:string"/>' for index in range(32))
    schema = (
        f'<xs:schema {_XS}><xs:attribute name="g" type="xs:int"/>'
        f'<xs:element name="html"><xs:complexType><xs:sequence>'
        '<xs:any minOccurs="0" maxOccurs="unbounded" processContents="skip"/></xs:sequence>'
        f"{declarations}"
        '<xs:attribute ref="g" use="required"/></xs:complexType></xs:element></xs:schema>'
    )
    items = " ".join(f'item{index}="text"' for index in range(32))
    assert not XMLSchema(schema).validate(parse(f"<html {items} p:g='12'></html>")).valid


@pytest.mark.parametrize(
    ("wildcard", "valid"),
    [
        pytest.param('<xs:anyAttribute namespace="##local" processContents="skip"/>', True, id="local-skip-admits"),
        pytest.param('<xs:anyAttribute namespace="##any" processContents="skip"/>', True, id="any-skip-admits"),
        pytest.param('<xs:anyAttribute namespace="##local" processContents="lax"/>', True, id="local-lax-undeclared"),
        pytest.param(
            '<xs:anyAttribute namespace="##local" processContents="strict"/>', False, id="local-strict-undeclared"
        ),
        pytest.param('<xs:anyAttribute namespace="##other" processContents="skip"/>', False, id="other-rejects-absent"),
        pytest.param('<xs:anyAttribute namespace="urn:p" processContents="skip"/>', False, id="uri-rejects-absent"),
        pytest.param("", False, id="no-wildcard-rejects"),
    ],
)
def test_unbound_prefixed_attribute_is_a_no_namespace_attribute(wildcard: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="html"><xs:complexType><xs:sequence>'
        '<xs:any minOccurs="0" maxOccurs="unbounded" processContents="skip"/></xs:sequence>'
        f"{wildcard}</xs:complexType></xs:element></xs:schema>"
    )
    assert XMLSchema(schema).validate(parse("<html p:a='1'></html>")).valid is valid


@pytest.mark.parametrize(
    ("attributes", "valid"),
    [
        pytest.param("a='12'", True, id="unprefixed-declaration"),
        pytest.param("a='12' p:a='zz'", False, id="prefixed-name-is-not-the-declaration"),
    ],
)
def test_unbound_prefixed_attribute_never_takes_a_declaration(attributes: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="html"><xs:complexType><xs:sequence>'
        '<xs:any minOccurs="0" maxOccurs="unbounded" processContents="skip"/></xs:sequence>'
        '<xs:attribute name="a" type="xs:int"/></xs:complexType></xs:element></xs:schema>'
    )
    assert XMLSchema(schema).validate(parse(f"<html {attributes}></html>")).valid is valid


@pytest.mark.parametrize(
    ("schema", "document", "valid"),
    [
        pytest.param(
            f'<xs:schema {_XS} xmlns:o="urn:other"><xs:element name="v"><xs:complexType>'
            '<xs:anyAttribute namespace="urn:ok" processContents="skip"/></xs:complexType></xs:element></xs:schema>',
            '<v xmlns:o="urn:other" o:a="1"/>',
            False,
            id="namespace-outside-the-constraint",
        ),
        pytest.param(
            f'<xs:schema {_XS} xmlns:k="urn:ok"><xs:element name="v"><xs:complexType>'
            '<xs:anyAttribute namespace="urn:ok" processContents="skip"/></xs:complexType></xs:element></xs:schema>',
            '<v xmlns:k="urn:ok" k:a="1"/>',
            True,
            id="namespace-inside-the-constraint",
        ),
        pytest.param(
            f'<xs:schema {_XS} xmlns:o="urn:other"><xs:element name="v"><xs:complexType>'
            '<xs:anyAttribute namespace="##other" processContents="skip"/></xs:complexType></xs:element></xs:schema>',
            '<v xmlns:o="urn:other" o:a="1"/>',
            True,
            id="other-admits-third-namespace",
        ),
        pytest.param(
            f'<xs:schema {_XS} xmlns:o="urn:other"><xs:element name="v"><xs:complexType/></xs:element></xs:schema>',
            '<v xmlns:o="urn:other" o:a="1"/>',
            False,
            id="no-wildcard-rejects-prefixed",
        ),
        pytest.param(
            f'<xs:schema {_XS} xmlns:p="urn:p" targetNamespace="urn:p"><xs:attribute name="n" type="xs:integer"/>'
            '<xs:element name="v"><xs:complexType><xs:attribute ref="p:n"/></xs:complexType></xs:element></xs:schema>',
            '<p:v xmlns:p="urn:p" p:n="bad"/>',
            False,
            id="declared-prefixed-bad-value",
        ),
        pytest.param(
            f'<xs:schema {_XS} xmlns:p="urn:p" targetNamespace="urn:p"><xs:attribute name="n" type="xs:integer"/>'
            '<xs:element name="v"><xs:complexType><xs:attribute ref="p:n"/></xs:complexType></xs:element></xs:schema>',
            '<p:v xmlns:p="urn:p" p:n="12"/>',
            True,
            id="declared-prefixed-valid-value",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="v"><xs:complexType>'
            '<xs:anyAttribute processContents="strict"/></xs:complexType></xs:element></xs:schema>',
            '<v zz="1"/>',
            False,
            id="unprefixed-strict-needs-declaration",
        ),
    ],
)
def test_prefixed_attribute_verdicts_match_xmllint(schema: str, document: str, *, valid: bool) -> None:
    assert check(schema, document).valid is valid


@pytest.mark.parametrize(("attribute", "valid"), [("x:a='zz'", True), ("b='1'", False)])
def test_first_admitting_any_attribute_applies(attribute: str, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="base"><xs:sequence/>'
        '<xs:anyAttribute namespace="##local" processContents="strict"/></xs:complexType>'
        '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="base"><xs:sequence/>'
        '<xs:anyAttribute namespace="urn:x" processContents="skip"/></xs:extension></xs:complexContent>'
        "</xs:complexType>"
        "</xs:element></xs:schema>"
    )
    assert check(schema, f"<r xmlns:x='urn:x' {attribute}/>").valid is valid


_REPEATED_MODELS: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        '<xs:choice minOccurs="0" maxOccurs="unbounded"><xs:element name="a"/><xs:element name="b"/></xs:choice>',
        id="choice",
    ),
    pytest.param('<xs:sequence><xs:element name="a" minOccurs="0" maxOccurs="unbounded"/></xs:sequence>', id="element"),
    pytest.param(
        '<xs:sequence><xs:any minOccurs="0" maxOccurs="unbounded" processContents="skip"/></xs:sequence>',
        id="wildcard",
    ),
]


@pytest.mark.parametrize("model", _REPEATED_MODELS)
def test_repeated_particle_scales_linearly(model: str, work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], ValidationResult]:
        schema: Final[XMLSchema] = XMLSchema(_repeated_schema(model))
        return partial(schema.validate, parse_xml(f"<r>{'<a/>' * count}</r>"))

    work_steps.assert_linear(build, (300, 1200))


def _repeated_schema(model: str) -> str:
    return f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>{model}</xs:complexType></xs:element></xs:schema>'


def test_wildcard_namespace_list_matches_last_uri_and_local_names() -> None:
    names = " ".join(f"urn:{i}" for i in range(1000))
    model = (
        f'<xs:sequence><xs:any namespace="{names} ##targetNamespace" processContents="skip"/></xs:sequence>'
        f'<xs:anyAttribute namespace="{names} ##local" processContents="skip"/>'
    )
    schema = XMLSchema(_repeated_schema(model))
    assert schema.is_valid(parse_xml('<r xmlns:n="urn:999" n:a="1"><n:x/></r>'))
    assert schema.is_valid(parse_xml('<r a="1"><x/></r>'))
    assert not schema.is_valid(parse_xml('<r xmlns:n="urn:1000" n:a="1"><x/></r>'))


def test_repeated_wildcard_namespaces_compile_linearly(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], XMLSchema]:
        model = f'<xs:anyAttribute namespace="{"urn:a " * count}urn:b" processContents="skip"/>'
        return partial(XMLSchema, _repeated_schema(model))

    work_steps.assert_linear(build, (200, 800))
    assert build(800)().is_valid(parse_xml('<r xmlns:n="urn:b" n:a="1"/>'))


def test_wildcard_validation_does_not_rescan_namespaces() -> None:
    document = parse_xml(f"<r>{'<x/>' * 200}</r>")

    def fastest(names: str) -> float:
        model = f'<xs:sequence><xs:any namespace="{names}" processContents="skip" maxOccurs="200"/></xs:sequence>'
        schema = XMLSchema(_repeated_schema(model))
        assert schema.is_valid(document)
        return min(repeat(partial(schema.is_valid, document), number=5, repeat=3))

    uris = " ".join(f"urn:{index}" for index in range(2000))
    assert fastest(f"{uris} ##local") < 20 * fastest(f"##local {uris}")


@pytest.mark.parametrize(
    ("minimum", "document"),
    [pytest.param("0", "<r/>", id="nullable"), pytest.param("1", f"<r>{'<x/>' * 20}</r>", id="required")],
)
def test_nested_repeats_scale_linearly(work_steps: WorkSteps, minimum: str, document: str) -> None:
    def build(depth: int) -> Callable[[], bool]:
        opening = '<xs:sequence maxOccurs="unbounded">'
        model = f'{opening * depth}<xs:element name="x" minOccurs="{minimum}"/>{"</xs:sequence>" * depth}'
        return partial(XMLSchema(_repeated_schema(model)).is_valid, parse_xml(document))

    work_steps.assert_linear(build, (5, 15))
    assert build(20)()


def test_bounded_nullable_repeats_scale_linearly(work_steps: WorkSteps) -> None:
    schema = XMLSchema(
        _repeated_schema(
            '<xs:sequence minOccurs="1000" maxOccurs="1000"><xs:element name="x" minOccurs="0"/></xs:sequence>'
        )
    )

    def build(count: int) -> Callable[[], bool]:
        return partial(schema.is_valid, parse_xml(f"<r>{'<x/>' * count}</r>"))

    work_steps.assert_linear(build, (250, 1000))
    assert build(1000)()
    assert not build(1001)()


_OCCURS_IN_R: Final[str] = "in the complex type of element 'r'"


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        pytest.param(
            _repeated_schema('<xs:sequence minOccurs="2" maxOccurs="1"><xs:element name="x"/></xs:sequence>'),
            f"minOccurs 2 is greater than maxOccurs 1 on sequence {_OCCURS_IN_R}",
            id="sequence",
        ),
        pytest.param(
            _repeated_schema('<xs:choice minOccurs="3" maxOccurs="2"><xs:element name="x"/></xs:choice>'),
            f"minOccurs 3 is greater than maxOccurs 2 on choice {_OCCURS_IN_R}",
            id="choice",
        ),
        pytest.param(
            _repeated_schema('<xs:all minOccurs="2" maxOccurs="1"><xs:element name="x"/></xs:all>'),
            f"minOccurs 2 is greater than maxOccurs 1 on all {_OCCURS_IN_R}",
            id="all",
        ),
        pytest.param(
            _repeated_schema('<xs:sequence><xs:element name="x" minOccurs="2" maxOccurs="1"/></xs:sequence>'),
            f"minOccurs 2 is greater than maxOccurs 1 on element 'x' {_OCCURS_IN_R}",
            id="element",
        ),
        pytest.param(
            _repeated_schema('<xs:sequence><xs:any minOccurs="2" maxOccurs="1"/></xs:sequence>'),
            f"minOccurs 2 is greater than maxOccurs 1 on wildcard {_OCCURS_IN_R}",
            id="wildcard",
        ),
        pytest.param(
            _repeated_schema('<xs:sequence><xs:element name="x" maxOccurs="0"/></xs:sequence>'),
            f"minOccurs 1 is greater than maxOccurs 0 on element 'x' {_OCCURS_IN_R}",
            id="default-minimum-above-zero",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="e"/><xs:complexType name="t"><xs:sequence>'
            '<xs:element ref="e" minOccurs="2" maxOccurs="1"/></xs:sequence></xs:complexType></xs:schema>',
            "minOccurs 2 is greater than maxOccurs 1 on element 'e' in complex type 't'",
            id="element-reference-in-a-named-type",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="g"><xs:sequence><xs:element name="x"/></xs:sequence></xs:group>'
            '<xs:group name="h"><xs:sequence><xs:group ref="g" minOccurs="2" maxOccurs="1"/></xs:sequence>'
            "</xs:group></xs:schema>",
            "minOccurs 2 is greater than maxOccurs 1 on group reference 'g' in group 'h'",
            id="group-reference-in-a-group",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="e" minOccurs="2" maxOccurs="1"/></xs:schema>',
            "minOccurs 2 is greater than maxOccurs 1 on element 'e'",
            id="global-element",
        ),
        pytest.param(
            _repeated_schema(
                '<xs:sequence><xs:element name="x" minOccurs=" +099999999999" maxOccurs="99999999998"/></xs:sequence>'
            ),
            f"minOccurs 99999999999 is greater than maxOccurs 99999999998 on element 'x' {_OCCURS_IN_R}",
            id="both-past-int-max",
        ),
        pytest.param(
            _repeated_schema('<xs:sequence><xs:element name="x" minOccurs="100000000000"/></xs:sequence>'),
            f"minOccurs 100000000000 is greater than maxOccurs 1 on element 'x' {_OCCURS_IN_R}",
            id="minimum-past-int-max",
        ),
        pytest.param(
            _repeated_schema(
                f'<xs:sequence><xs:element name="x" minOccurs="{"9" * 60}" maxOccurs="{"9" * 59}"/></xs:sequence>'
            ),
            f"minOccurs {'9' * 44}... is greater than maxOccurs {'9' * 44}... on element 'x' {_OCCURS_IN_R}",
            id="counts-too-long-to-name-in-full",
        ),
    ],
)
def test_occurrence_minimum_above_maximum_is_refused(schema: str, message: str) -> None:
    # XSD 1.0 section 3.9.6, p-props-correct 2.1; only minOccurs="0" maxOccurs="0" maps to no particle at all
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        XMLSchema(schema)


@pytest.mark.parametrize(
    ("minimum", "maximum"),
    [
        pytest.param("99999999998", "99999999999", id="below"),
        pytest.param("+0099999999999", "99999999999", id="equal-as-stated-otherwise"),
        pytest.param("2147483647", "2147483647", id="int-max"),
    ],
)
def test_occurrence_counts_past_int_max_compare_as_stated(minimum: str, maximum: str) -> None:
    # p-props-correct 2.1 compares the counts themselves, however far past what the matcher counts to
    model = f'<xs:sequence><xs:element name="x" minOccurs="{minimum}" maxOccurs="{maximum}"/></xs:sequence>'
    assert XMLSchema(_repeated_schema(model))


@pytest.mark.parametrize("maximum", [pytest.param("100", id="bounded"), pytest.param("unbounded", id="unbounded")])
def test_nullable_repeat_preserves_strict_wildcard(maximum: str) -> None:
    schema = XMLSchema(
        _repeated_schema(
            f'<xs:choice maxOccurs="{maximum}"><xs:any namespace="##local" minOccurs="0" processContents="skip"/>'
            '<xs:any namespace="##other" processContents="strict"/></xs:choice>'
        )
    )
    assert not schema.is_valid(parse_xml('<r xmlns:o="urn:o"><x/><o:y/></r>'))


def test_nested_ambiguous_repeats_exhaust_document_budget() -> None:
    opening = '<xs:sequence minOccurs="3" maxOccurs="3">'
    schema = XMLSchema(_repeated_schema(f'{opening * 7}<xs:element name="x" maxOccurs="2"/>{"</xs:sequence>" * 7}'))
    with pytest.raises(ValueError, match="XML Schema content model too ambiguous"):
        schema.is_valid(parse_xml(f"<r>{'<x/>' * 3300}</r>"))


def test_large_choice_stays_within_document_budget() -> None:
    alternatives = "".join(f'<xs:element name="e{index}"/>' for index in range(1000))
    schema = XMLSchema(_repeated_schema(f'<xs:choice maxOccurs="unbounded">{alternatives}</xs:choice>'))
    assert schema.is_valid(parse_xml(f"<r>{'<e999/>' * 3000}</r>"))


@pytest.mark.parametrize(
    ("branch", "globals_", "child"),
    [
        pytest.param('<xs:element name="e{}"/>', "", "<e{}/>", id="local-elements"),
        pytest.param('<xs:element name="e{}" minOccurs="0"/>', "", "<e{}/>", id="optional-elements"),
        pytest.param(
            '<xs:element ref="h{}"/>',
            '<xs:element name="h{0}"/><xs:element name="m{0}" substitutionGroup="h{0}"/>',
            "<m{}/>",
            id="substitution-group-members",
        ),
    ],
)
def test_choice_of_elements_scales_linearly(work_steps: WorkSteps, branch: str, globals_: str, child: str) -> None:
    # each child is looked up among the branches by name instead of tried on every branch
    def build(count: int) -> Callable[[], bool]:
        branches = "".join(branch.format(index) for index in range(count))
        definitions = "".join(globals_.format(index) for index in range(count))
        schema: Final[XMLSchema] = XMLSchema(
            _xsd(
                '<xs:element name="r"><xs:complexType><xs:choice minOccurs="0" maxOccurs="unbounded">'
                f"{branches}</xs:choice></xs:complexType></xs:element>{definitions}"
            )
        )
        return partial(schema.is_valid, parse_xml(f"<r>{''.join(child.format(index) for index in range(count))}</r>"))

    work_steps.assert_linear(build, (250, 1000))
    assert build(1000)()


@pytest.mark.parametrize(
    ("document", "valid"),
    [
        pytest.param("<r><a/><b/></r>", True, id="each-branch-once"),
        pytest.param("<r><a/></r>", True, id="optional-branch-left-out"),
        pytest.param("<r><a/><b/><b/></r>", False, id="branch-that-occurs-once-repeated"),
        pytest.param("<r><m/><b/></r>", True, id="member-of-a-head-branch"),
        pytest.param("<r><d/><b/></r>", True, id="member-of-a-member-of-a-head-branch"),
        pytest.param("<r><k/><b/></r>", True, id="member-past-a-head-that-blocks-substitution"),
        pytest.param("<r><n/><b/></r>", False, id="member-of-a-head-no-branch-names"),
        pytest.param("<r><z/><b/></r>", False, id="name-no-branch-takes"),
        pytest.param('<r><a xmlns="urn:o"/><b/></r>', False, id="name-in-another-namespace"),
        pytest.param("<r><a/><b/><c/></r>", False, id="child-past-the-model"),
    ],
)
def test_choice_of_elements_takes_a_child_some_branch_names(document: str, *, valid: bool) -> None:
    schema = _xsd(
        '<xs:element name="r"><xs:complexType><xs:sequence><xs:choice><xs:element name="a"/><xs:element ref="h"/>'
        '</xs:choice><xs:choice><xs:element name="b" minOccurs="0"/><xs:element name="c"/></xs:choice>'
        '</xs:sequence></xs:complexType></xs:element><xs:element name="h"/><xs:element name="m" substitutionGroup="h"/>'
        '<xs:element name="d" substitutionGroup="m"/><xs:element name="g"/><xs:element name="n" substitutionGroup="g"/>'
        '<xs:element name="q" substitutionGroup="h" block="substitution"/><xs:element name="k" substitutionGroup="q"/>'
    )
    assert check(schema, document).valid is valid


@pytest.mark.parametrize(
    ("document", "valid"),
    [
        pytest.param("<r><h2/></r>", True, id="branch-name"),
        pytest.param("<r><m1/></r>", True, id="member-of-a-head-branch"),
        pytest.param("<r><m4/></r>", False, id="member-of-a-head-branch-that-blocks-substitution"),
        pytest.param("<r><n/></r>", False, id="member-of-a-head-no-branch-names"),
    ],
)
def test_choice_of_more_head_branches_than_the_child_has_heads(document: str, *, valid: bool) -> None:
    # four branches name heads with members and each child has one head: searching the branches for it is cheaper
    heads = "".join(
        f'<xs:element name="h{index}"{block}/><xs:element name="m{index}" substitutionGroup="h{index}"/>'
        for index, block in ((1, ""), (2, ""), (3, ""), (4, ' block="substitution"'), (5, ""))
    )
    branches = "".join(f'<xs:element ref="h{index}"/>' for index in range(1, 6))
    schema = _xsd(
        f'<xs:element name="r"><xs:complexType><xs:choice>{branches}</xs:choice></xs:complexType></xs:element>'
        f'{heads}<xs:element name="g"/><xs:element name="n" substitutionGroup="g"/>'
    )
    assert check(schema, document).valid is valid


@pytest.mark.parametrize(
    ("bounds", "outcomes"),
    [
        pytest.param('maxOccurs="2"', [True, True, True], id="repeatable"),
        pytest.param('minOccurs="2" maxOccurs="3"', [False, True, True], id="counted"),
    ],
)
def test_choice_with_a_branch_that_is_not_a_single_element(bounds: str, outcomes: list[bool]) -> None:
    schema = XMLSchema(
        _repeated_schema(f'<xs:choice><xs:element name="a" {bounds}/><xs:element name="b"/></xs:choice>')
    )
    documents = ("<r><a/></r>", "<r><a/><a/></r>", "<r><b/></r>")
    assert [schema.is_valid(parse_xml(document)) for document in documents] == outcomes


@pytest.mark.parametrize(
    ("last", "valid"), [pytest.param("<e0/>", True, id="declared"), pytest.param("<z/>", False, id="undeclared")]
)
def test_sibling_elements_of_a_large_model_find_their_children(last: str, *, valid: bool) -> None:
    # each w has more children than a scan is kept for, so each sorts the model's names into the same buffer
    branches = "".join(f'<xs:element name="e{index}"/>' for index in range(20))
    schema = _xsd(
        '<xs:element name="r"><xs:complexType><xs:sequence><xs:element name="w" maxOccurs="2"><xs:complexType>'
        f'<xs:choice maxOccurs="unbounded">{branches}</xs:choice></xs:complexType></xs:element></xs:sequence>'
        "</xs:complexType></xs:element>"
    )
    children = "".join(f"<e{index}/>" for index in range(20))
    assert check(schema, f"<r><w>{children}</w><w>{children}{last}</w></r>").valid is valid


def test_choice_of_elements_charges_each_branch_against_the_budget() -> None:
    # after each x the leading repeat may end, so each x is tried on the choice and charged its 1000 branches: 1000
    # children stay within the budget of 1,000,000 steps plus 512 a child, 3000 exhaust it
    branches = "".join(f'<xs:element name="e{index}"/>' for index in range(1000))
    schema = XMLSchema(
        _repeated_schema(
            '<xs:sequence><xs:sequence minOccurs="0" maxOccurs="unbounded"><xs:element name="x" maxOccurs="2"/>'
            f'</xs:sequence><xs:choice minOccurs="0" maxOccurs="unbounded">{branches}</xs:choice></xs:sequence>'
        )
    )
    assert schema.is_valid(parse_xml(f"<r>{'<x/>' * 1000}</r>"))
    with pytest.raises(ValueError, match="XML Schema content model too ambiguous"):
        schema.is_valid(parse_xml(f"<r>{'<x/>' * 3000}</r>"))


@pytest.mark.parametrize("one", ["+1", "1 ", "  +001 "])
def test_occurrence_bounds_allow_sign_and_whitespace(one: str) -> None:
    model = f'<xs:sequence><xs:element name="x" minOccurs="{one}" maxOccurs="{one}"/></xs:sequence>'
    schema = XMLSchema(_repeated_schema(model))
    assert [schema.is_valid(parse_xml(f"<r>{'<x/>' * count}</r>")) for count in range(3)] == [False, True, False]


@pytest.mark.parametrize(
    ("name", "value"), [("minOccurs", "unbounded"), ("minOccurs", "-1"), ("maxOccurs", ""), ("maxOccurs", "1x")]
)
def test_invalid_occurrence_bound(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=f"invalid {name} value"):
        XMLSchema(_repeated_schema(f'<xs:sequence {name}="{value}"/>'))


def test_oversized_occurrence_bound_does_not_wrap() -> None:
    schema = XMLSchema(_repeated_schema('<xs:sequence maxOccurs="4294967296"><xs:element name="x"/></xs:sequence>'))
    assert schema.is_valid(parse_xml("<r><x/></r>"))


def test_occurrence_bounds_accept_negative_zero() -> None:
    schema = XMLSchema(
        _repeated_schema('<xs:sequence><xs:element name="x" minOccurs="-0" maxOccurs="-00"/></xs:sequence>')
    )
    assert schema.is_valid(parse_xml("<r/>"))
    assert not schema.is_valid(parse_xml("<r><x/></r>"))


def test_padded_occurrence_bound_is_not_rescanned() -> None:
    document = parse_xml("<r><x/></r>")

    def fastest(count: int) -> float:
        model = f'<xs:sequence><xs:element name="x" minOccurs="{"0" * count}" maxOccurs="unbounded"/></xs:sequence>'
        schema = XMLSchema(_repeated_schema(model))
        assert schema.is_valid(document)
        return min(repeat(partial(schema.is_valid, document), number=100, repeat=3))

    assert fastest(80_000) < 20 * fastest(1)


@pytest.mark.parametrize("model", _REPEATED_MODELS)
def test_repeated_particle_peak_memory_is_linear(model: str, peak_bytes: PeakBytes) -> None:
    # the position sets of every repetition are reused, so the peak must not grow with the number of children
    script: Final[str] = (
        "import sys, tracemalloc\nfrom turbohtml import parse_xml\nfrom turbohtml.validate import XMLSchema\n"
        "schema = XMLSchema(sys.argv[1])\ndocument = parse_xml(sys.argv[2])\n"
        "tracemalloc.start()\nschema.validate(document)\nprint(tracemalloc.get_traced_memory()[1])\n"
    )
    document: Final[str] = f"<r>{'<a/>' * 3000}</r>"
    assert peak_bytes(script, (_repeated_schema(model), document)) < 64 * len(document)


@pytest.mark.parametrize("count", [pytest.param(7, id="full"), pytest.param(8, id="grow"), pytest.param(9, id="spare")])
def test_position_set_keeps_the_final_match(count: int) -> None:
    model = f'<xs:sequence><xs:element name="a" minOccurs="{count}" maxOccurs="{count}"/></xs:sequence>'
    schema = XMLSchema(_repeated_schema(model))
    children = "<a/>" * count
    assert schema.is_valid(parse_xml(f"<r>{children}</r>"))
    assert not schema.is_valid(parse_xml(f"<r>{children}<a/></r>"))


def test_position_sets_reused_across_child_counts(peak_bytes: PeakBytes) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="a" type="t"/><xs:complexType name="t">{"<xs:sequence>" * 30}'
        f'<xs:element ref="a" minOccurs="0" maxOccurs="unbounded"/>{"</xs:sequence>" * 30}</xs:complexType></xs:schema>'
    )
    alternating = "<a><a/>" * 30 + "</a>" * 30
    grouped = "<a>" * 30 + "<a/></a>" * 30
    script = (
        "import sys, tracemalloc\nfrom turbohtml import parse_xml\nfrom turbohtml.validate import XMLSchema\n"
        "schema = XMLSchema(sys.argv[1])\ndocument = parse_xml(sys.argv[2])\n"
        "tracemalloc.start()\nassert schema.is_valid(document)\nprint(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, (schema, f"<a>{alternating * 10}</a>")) < 3 * peak_bytes(
        script, (schema, f"<a>{grouped * 10}</a>")
    )


@pytest.mark.parametrize(
    ("count", "valid"),
    [
        pytest.param(1, False, id="one-is-too-few"),
        pytest.param(2, False, id="two-is-too-few"),
        pytest.param(3, True, id="three-is-enough"),
    ],
)
def test_run_of_at_least_three(count: int, *, valid: bool) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:sequence minOccurs="3" maxOccurs="unbounded"><xs:element name="a"/></xs:sequence>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, f"<r>{'<a/>' * count}</r>").valid is valid


_A_ELEMENT: Final[str] = '<xs:element name="a"/>'


def test_nullable_pair_repeated_three_times_rejects_odd_count() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:sequence minOccurs="3" maxOccurs="unbounded">'
        f'<xs:sequence minOccurs="0">{_A_ELEMENT * 2}</xs:sequence>'
        "</xs:sequence></xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert not check(schema, "<r><a/><a/><a/></r>").valid


_WIDE_CHILDREN: Final[str] = "".join(f'<xs:element name="e{index}"/>' for index in range(200))
_WIDE_ATTRIBUTES: Final[str] = "".join(f'<xs:attribute name="a{index}"/>' for index in range(200))
_EMPTY_ATTRIBUTES: Final[str] = " ".join(f'a{index}=""' for index in range(32))


@pytest.mark.parametrize(
    ("content", "instance"),
    [
        pytest.param(
            f'<xs:choice minOccurs="0" maxOccurs="0">{_WIDE_CHILDREN}</xs:choice>',
            "<v/>",
            id="child-declarations-unused",
        ),
        pytest.param(
            f'<xs:sequence><xs:element name="first"/><xs:choice minOccurs="0" maxOccurs="0">{_WIDE_CHILDREN}'
            "</xs:choice></xs:sequence>",
            "<v><first/></v>",
            id="child-declarations",
        ),
        pytest.param(_WIDE_ATTRIBUTES, "<v/>", id="attribute-declarations"),
        pytest.param(_WIDE_ATTRIBUTES, f"<v {_EMPTY_ATTRIBUTES}/>", id="attribute-name-index"),
    ],
)
def test_wide_type_costs_no_memory_per_instance(content: str, instance: str) -> None:
    # The arena keeps every allocation until validate() returns, so a per-instance copy of the type's declarations
    # grows with the instance count. maxOccurs="0" keeps the content-model matcher, which allocates for itself, out of
    # the wide choice. PyPy has no tracemalloc; the lists are C and the CPython run covers them.
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS}><xs:element name="root"><xs:complexType><xs:sequence>'
        '<xs:element name="section" maxOccurs="unbounded"><xs:complexType><xs:sequence>'
        f'<xs:element name="v" maxOccurs="unbounded"><xs:complexType>{content}</xs:complexType></xs:element>'
        "</xs:sequence></xs:complexType></xs:element>"
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    document: Final[Document] = parse_xml(f"<root>{f'<section>{instance * 50}</section>' * 30}</root>")
    tracing.start()
    try:
        assert schema.validate(document).valid
        peak: Final[int] = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert peak < 4_000_000, f"validating 1500 instances peaked at {peak} bytes"


def test_child_declarations_outlive_a_sibling_subtree() -> None:
    # validating <a> refills the one lookup list with the declarations of its own children before <b> is reached
    schema: Final[str] = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="a"><xs:complexType><xs:sequence><xs:element name="x"/><xs:element name="y"/>'
        '</xs:sequence></xs:complexType></xs:element><xs:element name="b" type="xs:int"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<r><a><x/><y/></a><b>1</b></r>").valid
    assert [error.message for error in check(schema, "<r><a><x/><y/></a><b>x</b></r>").errors] == [
        "value 'x' is not a valid int"
    ]


def test_repeated_attribute_names_scale_linearly(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], bool]:
        schema = XMLSchema(_type_schema(_WIDE_ATTRIBUTES + '<xs:attribute name="x"/>' * count))
        return partial(schema.is_valid, parse_xml(f"<r {_EMPTY_ATTRIBUTES}/>"))

    work_steps.assert_linear(build, (500, 4000))


def test_duplicate_attribute_names_avoid_quadratic_probes() -> None:
    document = parse_xml(f"<r {_EMPTY_ATTRIBUTES}/>")

    def fastest(attributes: str) -> float:
        schema = XMLSchema(_type_schema(_WIDE_ATTRIBUTES + attributes))
        assert schema.is_valid(document)
        return min(repeat(partial(schema.is_valid, document), number=2, repeat=3))

    distinct = "".join(f'<xs:attribute name="x{index}"/>' for index in range(8000))
    assert fastest('<xs:attribute name="x"/>' * 8000) < 10 * fastest(distinct)


def test_attribute_index_keeps_both_namespaces_for_one_name() -> None:
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t"><xs:element name="r"><xs:complexType>{_WIDE_ATTRIBUTES}'
        '<xs:attribute name="x"/><xs:attribute name="x" form="qualified"/>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, f'<t:r xmlns:t="urn:t" {_EMPTY_ATTRIBUTES} x="1" t:x="2"/>').valid


def test_attribute_name_index_is_rebuilt_for_each_element() -> None:
    # <b> reuses the buffers <a> indexed its 200 declarations in, and must not find a0 there
    narrow: Final[str] = "".join(f'<xs:attribute name="b{index}"/>' for index in range(32))
    schema: Final[str] = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        f'<xs:element name="a"><xs:complexType>{_WIDE_ATTRIBUTES}</xs:complexType></xs:element>'
        f'<xs:element name="b"><xs:complexType>{narrow}</xs:complexType></xs:element>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    attributes_a: Final[str] = " ".join(f'a{index}=""' for index in range(64))
    attributes_b: Final[str] = " ".join(f'b{index}=""' for index in range(32))
    assert check(schema, f"<r><a {attributes_a}/><b {attributes_b}/></r>").valid
    undeclared: Final[ValidationResult] = check(schema, f'<r><a {attributes_a}/><b {attributes_b} a0=""/></r>')
    assert [error.message for error in undeclared.errors] == ["attribute 'a0' is not declared"]


@pytest.mark.parametrize(
    ("globals_", "qualified"),
    [
        pytest.param("", '<xs:attribute name="x" form="qualified"/>', id="local-qualified"),
        pytest.param('<xs:attribute name="x"/>', '<xs:attribute ref="t:x"/>', id="global-ref"),
    ],
)
def test_attribute_index_keeps_local_and_qualified_names(globals_: str, qualified: str) -> None:
    schema = (
        f'<xs:schema {_XS} xmlns:t="urn:t" targetNamespace="urn:t">{globals_}<xs:element name="r"><xs:complexType>'
        f'{_WIDE_ATTRIBUTES}<xs:attribute name="x"/>{qualified}</xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, f'<t:r xmlns:t="urn:t" {_EMPTY_ATTRIBUTES} x="1" t:x="2"/>').valid


_OPTIONAL_A: Final[str] = '<xs:element name="a" minOccurs="0"/>'
_OPTIONAL_PAIR: Final[str] = f'<xs:sequence minOccurs="0">{_A_ELEMENT * 2}</xs:sequence>'
_EMPTIABLE_BODIES: Final[list[pytest.ParameterSet]] = [
    pytest.param(_OPTIONAL_A, id="optional-element"),
    pytest.param(f'<xs:sequence minOccurs="0">{_A_ELEMENT}</xs:sequence>', id="optional-sequence"),
    pytest.param(
        '<xs:choice minOccurs="0"><xs:element name="a"/><xs:element name="b"/></xs:choice>', id="optional-choice"
    ),
    pytest.param("<xs:sequence/>", id="empty-sequence"),
]
_REPEAT_OCCURS: Final[list[pytest.ParameterSet]] = [
    pytest.param('minOccurs="2" maxOccurs="unbounded"', id="at-least-two"),
    pytest.param('minOccurs="2" maxOccurs="2"', id="exactly-two"),
    pytest.param('minOccurs="3" maxOccurs="5"', id="three-to-five"),
    pytest.param('minOccurs="1000" maxOccurs="unbounded"', id="a-thousand-or-more"),
]


@pytest.mark.parametrize("occurs", _REPEAT_OCCURS)
@pytest.mark.parametrize("body", _EMPTIABLE_BODIES)
def test_emptiable_repeated_particle_accepts_no_children(occurs: str, body: str) -> None:
    assert check(_repeated_schema(f"<xs:sequence {occurs}>{body}</xs:sequence>"), "<r/>").valid


@pytest.mark.parametrize(
    ("occurs", "count", "valid"),
    [
        pytest.param('minOccurs="2" maxOccurs="2"', 2, True, id="two-of-two"),
        pytest.param('minOccurs="2" maxOccurs="2"', 3, False, id="three-above-two"),
        pytest.param('minOccurs="3" maxOccurs="5"', 5, True, id="five-of-five"),
        pytest.param('minOccurs="3" maxOccurs="5"', 6, False, id="six-above-five"),
        pytest.param('minOccurs="2" maxOccurs="unbounded"', 7, True, id="unbounded-run"),
    ],
)
def test_optional_element_repeated_within_occurs(occurs: str, count: int, *, valid: bool) -> None:
    schema = _repeated_schema(f"<xs:sequence {occurs}>{_OPTIONAL_A}</xs:sequence>")
    assert check(schema, f"<r>{'<a/>' * count}</r>").valid is valid


@pytest.mark.parametrize(
    ("count", "valid"),
    [
        pytest.param(0, True, id="no-pair"),
        pytest.param(1, False, id="one-of-a-pair"),
        pytest.param(2, True, id="one-pair"),
        pytest.param(3, False, id="pair-and-one"),
        pytest.param(4, True, id="two-pairs"),
        pytest.param(5, False, id="two-pairs-and-one"),
    ],
)
def test_optional_pair_repeated_twice(count: int, *, valid: bool) -> None:
    model = f'<xs:sequence minOccurs="2" maxOccurs="2">{_OPTIONAL_PAIR}</xs:sequence>'
    assert check(_repeated_schema(model), f"<r>{'<a/>' * count}</r>").valid is valid


def test_all_any_order_and_missing() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:all>'
        '<xs:element name="x" type="xs:string"/>'
        '<xs:element name="y" type="xs:string" minOccurs="0"/>'
        "</xs:all></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<r><y>1</y><x>2</x></r>").valid
    assert check(schema, "<r><x>2</x></r>").valid
    assert not check(schema, "<r><y>1</y></r>").valid  # missing required x
    assert not check(schema, "<r><x>1</x><z>2</z></r>").valid  # undeclared z


_ALL_MEMBERS: Final[str] = (
    f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t"><xs:element name="r"><xs:complexType><xs:all>'
    '<xs:element name="long" minOccurs="0"/>'
    '<xs:element name="b"/>'
    '<xs:element ref="t:a"/>'
    '<xs:element name="a" minOccurs="0"/>'
    "</xs:all></xs:complexType></xs:element>"
    '<xs:element name="a" type="xs:int"/></xs:schema>'
)


@pytest.mark.parametrize(
    ("children", "messages"),
    [
        pytest.param("<long/><a>x</a><t:a>1</t:a><b>x</b>", [], id="any-order"),
        pytest.param("<t:a>x</t:a><b/><long/>", ["value 'x' is not a valid int"], id="namespace-tells-members-apart"),
        pytest.param(
            "", ["required element 'b' is missing", "required element 'a' is missing"], id="required-members-missing"
        ),
        pytest.param(
            "<b/><zz/><b/>",
            ["element 'zz' is not allowed here", "element 'b' is not allowed here", "required element 'a' is missing"],
            id="repeated-child-is-not-allowed",
        ),
        pytest.param(
            '<t:long/><a xmlns="urn:u"/><a/><long/>',
            [
                "element 't:long' is not allowed here",
                "element 'a' is not allowed here",
                "required element 'b' is missing",
                "required element 'a' is missing",
            ],
            id="same-local-name-other-namespace",
        ),
    ],
)
def test_all_matches_members_by_name(children: str, messages: list[str]) -> None:
    result = check(_ALL_MEMBERS, f'<t:r xmlns:t="urn:t">{children}</t:r>')
    assert [error.message for error in result.errors] == messages


def test_all_without_members_allows_no_child() -> None:
    schema: Final[str] = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:all/></xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, "<r/>").valid
    assert [error.message for error in check(schema, "<r><x/></r>").errors] == ["element 'x' is not allowed here"]


_ALL_CONTENT_MEMBERS: Final[str] = '<xs:element name="a"/><xs:element name="b"/><xs:element name="c" minOccurs="0"/>'
_ALL_CONTENT_SCHEMAS: Final[tuple[tuple[str, str], ...]] = (
    (
        "direct",
        (
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:all>{_ALL_CONTENT_MEMBERS}</xs:all>'
            "</xs:complexType></xs:element></xs:schema>"
        ),
    ),
    (
        "named-group",
        (
            f'<xs:schema {_XS}><xs:group name="g"><xs:all>{_ALL_CONTENT_MEMBERS}</xs:all></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>'
        ),
    ),
    (
        "extension",
        (
            f'<xs:schema {_XS}><xs:complexType name="base"/><xs:element name="r"><xs:complexType>'
            '<xs:complexContent><xs:extension base="base">'
            f"<xs:all>{_ALL_CONTENT_MEMBERS}</xs:all></xs:extension></xs:complexContent>"
            "</xs:complexType></xs:element></xs:schema>"
        ),
    ),
    (
        "restriction",
        (
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:complexContent>'
            f'<xs:restriction base="xs:anyType"><xs:all>{_ALL_CONTENT_MEMBERS}</xs:all></xs:restriction>'
            "</xs:complexContent></xs:complexType></xs:element></xs:schema>"
        ),
    ),
)


@pytest.mark.parametrize("schema", [pytest.param(text, id=form) for form, text in _ALL_CONTENT_SCHEMAS])
@pytest.mark.parametrize(
    ("children", "messages"),
    [
        pytest.param("<a/><b/>", [], id="declaration-order"),
        pytest.param("<b/><a/>", [], id="reverse-order"),
        pytest.param("<c/><b/><a/>", [], id="optional-member-first"),
        pytest.param("<b/>", ["required element 'a' is missing"], id="required-missing"),
        pytest.param("<a/><b/><zz/>", ["element 'zz' is not allowed here"], id="undeclared"),
    ],
)
def test_all_content_matches_members_in_any_order(schema: str, children: str, messages: list[str]) -> None:
    assert [error.message for error in check(schema, f"<r>{children}</r>").errors] == messages


@pytest.mark.parametrize(
    "model",
    [
        pytest.param('<xs:sequence><xs:group ref="g"/></xs:sequence>', id="group-ref-in-sequence"),
        pytest.param('<xs:choice><xs:group ref="g"/></xs:choice>', id="group-ref-in-choice"),
        pytest.param(f"<xs:sequence><xs:all>{_ALL_CONTENT_MEMBERS}</xs:all></xs:sequence>", id="all-in-sequence"),
        pytest.param(
            '<xs:simpleContent><xs:extension base="xs:string"><xs:group ref="g"/></xs:extension></xs:simpleContent>',
            id="group-ref-in-simple-content",
        ),
    ],
)
def test_all_outside_complex_type_content_raises(model: str) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:group name="g"><xs:all>{_ALL_CONTENT_MEMBERS}</xs:all></xs:group>'
        f'<xs:element name="r"><xs:complexType>{model}</xs:complexType></xs:element></xs:schema>'
    )
    with pytest.raises(ValueError, match="an xs:all group may only be the content model of a complex type"):
        XMLSchema(schema)


def test_all_base_empty_extension_counts_each_member_once() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="base"><xs:all>'
        '<xs:element name="a" minOccurs="0" maxOccurs="2"/><xs:element name="b"/></xs:all></xs:complexType>'
        '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="base"/>'
        "</xs:complexContent></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<r><a/><b/></r>").valid
    assert not check(schema, "<r><a/><a/><b/></r>").valid


def test_optional_all_group_reference_when_members_are_present() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:group name="g"><xs:all><xs:element name="a"/><xs:element name="b"/></xs:all></xs:group>'
        '<xs:element name="r"><xs:complexType><xs:group ref="g" minOccurs="0"/></xs:complexType></xs:element>'
        "</xs:schema>"
    )
    assert [error.message for error in check(schema, "<r><b/></r>").errors] == ["required element 'a' is missing"]
    assert check(schema, "<r><b/><a/></r>").valid


def test_all_group_beside_sequence_content() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:group name="g"><xs:all><xs:element name="a"/><xs:element name="b"/></xs:all></xs:group>'
        '<xs:group name="s"><xs:sequence><xs:element name="c"/></xs:sequence></xs:group>'
        '<xs:element name="all"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element>'
        '<xs:element name="seq"><xs:complexType><xs:group ref="s"/></xs:complexType></xs:element>'
        '<xs:element name="direct"><xs:complexType><xs:sequence><xs:element name="d"/></xs:sequence>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<all><b/><a/></all>").valid
    assert check(schema, "<seq><c/></seq>").valid
    assert not check(schema, "<seq><b/></seq>").valid
    assert check(schema, "<direct><d/></direct>").valid


def _type_schema(content: str) -> str:
    return f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>{content}</xs:complexType></xs:element></xs:schema>'


_AB: Final[str] = '<xs:element name="a"/><xs:element name="b"/>'
_A_REPEATED: Final[str] = "element 'a' is not allowed here"
_NAMED_GROUP: Final[str] = (
    f'<xs:schema {_XS}><xs:group name="g"><xs:all>{_AB}</xs:all></xs:group>'
    '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>'
)
_EXTENDED_ALL: Final[str] = (
    f'<xs:schema {_XS}><xs:complexType name="base"><xs:attribute name="x"/></xs:complexType>'
    '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="base">'
    f"<xs:all>{_AB}</xs:all></xs:extension></xs:complexContent></xs:complexType></xs:element></xs:schema>"
)

_REPEATED_CHILD: Final[list[pytest.ParameterSet]] = [
    pytest.param(_type_schema(f"<xs:all>{_AB}</xs:all>"), "<r><a/><a/><b/></r>", [_A_REPEATED], id="repeated-child"),
    pytest.param(
        _type_schema(f"<xs:all>{_AB}</xs:all>"),
        "<r><a/><b/><a/></r>",
        [_A_REPEATED],
        id="repeated-after-other-children",
    ),
    pytest.param(
        _type_schema('<xs:all><xs:element name="a" minOccurs="0"/><xs:element name="b"/></xs:all>'),
        "<r><b/><a/><a/></r>",
        [_A_REPEATED],
        id="optional-child-repeated",
    ),
    pytest.param(
        _type_schema(f"<xs:all>{_AB}</xs:all>"),
        "<r><a/><b/><a/><a/></r>",
        [_A_REPEATED, _A_REPEATED],
        id="every-repeat-reported",
    ),
    pytest.param(
        _type_schema(f"<xs:all>{_AB}</xs:all>"),
        "<r><a/><a/></r>",
        [_A_REPEATED, "required element 'b' is missing"],
        id="repeat-does-not-stand-in-for-missing-member",
    ),
    pytest.param(
        _type_schema('<xs:all><xs:element name="a" minOccurs="0" maxOccurs="0"/><xs:element name="b"/></xs:all>'),
        "<r><a/><b/></r>",
        [_A_REPEATED],
        id="member-with-max-occurs-zero",
    ),
    pytest.param(_NAMED_GROUP, "<r><a/><a/><b/></r>", [_A_REPEATED], id="named-group-repeated-child"),
    pytest.param(
        _NAMED_GROUP.replace('<xs:element name="a"/>', '<xs:element name="a" maxOccurs="2"/>'),
        "<r><a/><a/><b/></r>",
        [_A_REPEATED],
        id="named-group-member-max-occurs",
    ),
    pytest.param(_EXTENDED_ALL, "<r><a/><a/><b/></r>", [_A_REPEATED], id="complex-content-extension"),
]


@pytest.mark.parametrize(("schema", "children", "messages"), _REPEATED_CHILD)
def test_all_repeated_child_is_not_allowed(schema: str, children: str, messages: list[str]) -> None:
    assert [error.message for error in check(schema, children).errors] == messages


def test_all_each_member_once_is_valid() -> None:
    schema = _type_schema('<xs:all><xs:element name="a" minOccurs="0"/><xs:element name="b"/></xs:all>')
    assert check(schema, "<r><b/><a/></r>").valid
    assert check(schema, "<r><b/></r>").valid


_ALL_BASE: Final[str] = f'<xs:complexType name="base"><xs:all>{_AB}</xs:all></xs:complexType>'
_GROUP_ALL_BASE: Final[str] = (
    f'<xs:group name="g"><xs:all>{_AB}</xs:all></xs:group>'
    '<xs:complexType name="base"><xs:group ref="g"/></xs:complexType>'
)


def _extension_schema(base: str, derived: str) -> str:
    return (
        f'<xs:schema {_XS}>{base}<xs:element name="r"><xs:complexType><xs:complexContent>'
        f'<xs:extension base="base">{derived}</xs:extension></xs:complexContent></xs:complexType></xs:element>'
        "</xs:schema>"
    )


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(_extension_schema(_ALL_BASE, ""), id="direct-base"),
        pytest.param(_extension_schema(_GROUP_ALL_BASE, ""), id="group-base"),
        pytest.param(
            f'<xs:schema {_XS}>{_ALL_BASE}<xs:complexType name="middle"><xs:complexContent>'
            '<xs:extension base="base"/></xs:complexContent></xs:complexType>'
            '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="middle"/>'
            "</xs:complexContent></xs:complexType></xs:element></xs:schema>",
            id="empty-middle-type",
        ),
    ],
)
@pytest.mark.parametrize(
    ("children", "messages"),
    [
        pytest.param("<a/><b/>", [], id="declaration-order"),
        pytest.param("<b/><a/>", [], id="reverse-order"),
        pytest.param("<b/>", ["required element 'a' is missing"], id="required-missing"),
        pytest.param("<a/><b/><zz/>", ["element 'zz' is not allowed here"], id="undeclared"),
    ],
)
def test_all_base_extended_without_particles_matches_members(schema: str, children: str, messages: list[str]) -> None:
    assert [error.message for error in check(schema, f"<r>{children}</r>").errors] == messages


@pytest.mark.parametrize(
    ("occurs", "children", "messages"),
    [
        pytest.param(' minOccurs="0"', "", [], id="optional-empty"),
        pytest.param(' minOccurs="0"', "<a/><b/>", [], id="optional-filled"),
        pytest.param(
            "",
            "",
            ["required element 'a' is missing", "required element 'b' is missing"],
            id="required-empty",
        ),
        pytest.param("", "<b/><a/>", [], id="required-filled"),
    ],
)
def test_all_base_group_reference_occurrence_applies(occurs: str, children: str, messages: list[str]) -> None:
    base = (
        f'<xs:group name="g"><xs:all>{_AB}</xs:all></xs:group>'
        f'<xs:complexType name="base"><xs:group ref="g"{occurs}/></xs:complexType>'
    )
    assert [error.message for error in check(_extension_schema(base, ""), f"<r>{children}</r>").errors] == messages


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(_extension_schema(_ALL_BASE, f"<xs:all>{_AB}</xs:all>"), id="all-direct-base"),
        pytest.param(_extension_schema(_GROUP_ALL_BASE, f"<xs:all>{_AB}</xs:all>"), id="all-group-base"),
        pytest.param(
            _extension_schema(_ALL_BASE, '<xs:sequence><xs:element name="c"/></xs:sequence>'),
            id="sequence-direct-base",
        ),
        pytest.param(
            _extension_schema(_GROUP_ALL_BASE, '<xs:choice><xs:element name="c"/></xs:choice>'),
            id="choice-group-base",
        ),
        pytest.param(
            f'<xs:schema {_XS}>{_ALL_BASE}<xs:complexType name="middle"><xs:complexContent>'
            '<xs:extension base="base"/></xs:complexContent></xs:complexType>'
            '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="middle">'
            '<xs:sequence><xs:element name="c"/></xs:sequence></xs:extension></xs:complexContent>'
            "</xs:complexType></xs:element></xs:schema>",
            id="particles-below-empty-middle-type",
        ),
    ],
)
def test_all_base_extended_with_particles_raises(schema: str) -> None:
    with pytest.raises(ValueError, match="an xs:all content model cannot be extended with particles"):
        XMLSchema(schema)


_SEQUENCE_BASE: Final[str] = f'<xs:complexType name="base"><xs:sequence>{_AB}</xs:sequence></xs:complexType>'


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            f'<xs:schema {_XS}>{_SEQUENCE_BASE}<xs:complexType name="middle"><xs:complexContent>'
            f'<xs:extension base="base"><xs:all>{_AB}</xs:all></xs:extension></xs:complexContent></xs:complexType>'
            '<xs:element name="r" type="middle"/></xs:schema>',
            id="direct-all-over-sequence",
        ),
        pytest.param(
            f'<xs:schema {_XS}>{_SEQUENCE_BASE}<xs:group name="g"><xs:all>{_AB}</xs:all></xs:group>'
            '<xs:complexType name="middle"><xs:complexContent><xs:extension base="base"><xs:group ref="g"/>'
            "</xs:extension></xs:complexContent></xs:complexType>"
            '<xs:element name="r" type="middle"/></xs:schema>',
            id="group-all-over-sequence",
        ),
    ],
)
def test_all_extension_of_base_with_content_raises(schema: str) -> None:
    with pytest.raises(ValueError, match="an xs:all content model cannot extend a base type with content"):
        XMLSchema(schema)


def test_extension_of_builtin_base_chain_compiles() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="a"><xs:complexContent><xs:extension base="xs:anyType"/>'
        '</xs:complexContent></xs:complexType><xs:complexType name="b"><xs:complexContent>'
        '<xs:extension base="a"/></xs:complexContent></xs:complexType>'
        '<xs:element name="r" type="b"/></xs:schema>'
    )
    assert check(schema, "<r/>").valid


_EXTEND_ANY_TYPE: Final[str] = '<xs:complexContent><xs:extension base="xs:anyType"/></xs:complexContent>'


@pytest.mark.parametrize(
    "document", ["<r/>", "<r><x/></r>", '<r>text<y a="1"><z/></y></r>', '<r a="1" b="2"/>', "<r><r/></r>"]
)
@pytest.mark.parametrize(
    "declarations",
    [
        pytest.param('<xs:element name="r" type="xs:anyType"/>', id="typed"),
        pytest.param(
            f'<xs:element name="r"><xs:complexType>{_EXTEND_ANY_TYPE}</xs:complexType></xs:element>', id="extension"
        ),
        pytest.param(
            '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="xs:anyType">'
            '<xs:attribute name="b" type="xs:int"/></xs:extension></xs:complexContent></xs:complexType></xs:element>',
            id="extension-with-attribute",
        ),
        pytest.param(
            f'<xs:complexType name="a">{_EXTEND_ANY_TYPE}</xs:complexType><xs:element name="r"><xs:complexType>'
            '<xs:complexContent><xs:extension base="a"/></xs:complexContent></xs:complexType></xs:element>',
            id="extension-chain",
        ),
        pytest.param(
            '<xs:complexType name="anyType"><xs:all><xs:element name="x"/></xs:all></xs:complexType>'
            f'<xs:element name="r"><xs:complexType>{_EXTEND_ANY_TYPE}</xs:complexType></xs:element>',
            id="user-type-of-the-same-name",
        ),
    ],
)
def test_any_type_content_accepts_any_content_and_attributes(declarations: str, document: str) -> None:
    assert check(f"<xs:schema {_XS}>{declarations}</xs:schema>", document).valid


@pytest.mark.parametrize(
    ("derivation", "document"),
    [
        pytest.param(
            '<xs:extension base="xs:anyType"><xs:attribute name="b" type="xs:int"/></xs:extension>',
            '<r b="x"/>',
            id="declared-attribute-still-checked",
        ),
        pytest.param('<xs:restriction base="xs:anyType"/>', "<r><x/></r>", id="restriction-is-empty"),
        pytest.param('<xs:restriction base="xs:anyType"/>', '<r a="1"/>', id="restriction-has-no-wildcard"),
        pytest.param(
            '<xs:extension base="xs:anyType"><xs:sequence><xs:element name="x"/></xs:sequence></xs:extension>',
            "<r><y/></r>",
            id="extension-with-particle",
        ),
        pytest.param('<xs:extension base="xs:string"/>', "<r><x/></r>", id="extension-of-another-builtin"),
    ],
)
def test_any_type_derivation_still_rejects(derivation: str, document: str) -> None:
    schema: Final[str] = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:complexContent>{derivation}'
        "</xs:complexContent></xs:complexType></xs:element></xs:schema>"
    )
    assert not check(schema, document).valid


_LAX_GLOBALS: Final[str] = '<xs:element name="n" type="xs:int"/><xs:attribute name="a" type="xs:int"/>'
_XSI: Final[str] = 'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'


def _wildcard_root(mode: str) -> str:
    return (
        f'<xs:element name="r"><xs:complexType mixed="true"><xs:sequence><xs:any processContents="{mode}"'
        f' minOccurs="0" maxOccurs="unbounded"/></xs:sequence><xs:anyAttribute processContents="{mode}"/>'
        "</xs:complexType></xs:element>"
    )


_LAX_ROOTS: Final[list[pytest.ParameterSet]] = [
    pytest.param('<xs:element name="r" type="xs:anyType"/>', id="typed"),
    pytest.param('<xs:element name="r"/>', id="untyped"),
    pytest.param(
        f'<xs:element name="r"><xs:complexType>{_EXTEND_ANY_TYPE}</xs:complexType></xs:element>', id="extension"
    ),
    pytest.param(_wildcard_root("lax"), id="lax-wildcard"),
]
_LAX_DOCUMENTS: Final[list[pytest.ParameterSet]] = [
    pytest.param("<r><n>5</n></r>", True, id="declared-child-valid"),
    pytest.param("<r><n>x</n></r>", False, id="declared-child-invalid"),
    pytest.param("<r><u>x</u></r>", True, id="undeclared-child"),
    pytest.param("<r><u><v><n>5</n></v></u></r>", True, id="nested-declared-valid"),
    pytest.param("<r><u><v><n>x</n></v></u></r>", False, id="nested-declared-invalid"),
    pytest.param('<r><u a="x"/></r>', False, id="declared-attribute-of-undeclared-child-invalid"),
    pytest.param('<r a="5"/>', True, id="declared-attribute-valid"),
    pytest.param('<r a="x"/>', False, id="declared-attribute-invalid"),
    pytest.param('<r b="x"/>', True, id="undeclared-attribute"),
    pytest.param("<r>t<u/>t<n>5</n></r>", True, id="mixed"),
]


@pytest.mark.parametrize(("document", "valid"), _LAX_DOCUMENTS)
@pytest.mark.parametrize("root", _LAX_ROOTS)
def test_any_type_and_lax_wildcard_assess_children_laxly(root: str, document: str, *, valid: bool) -> None:
    assert check(f"<xs:schema {_XS}>{root}{_LAX_GLOBALS}</xs:schema>", document).valid is valid


@pytest.mark.oracle
@pytest.mark.parametrize(("document", "valid"), _LAX_DOCUMENTS)
@pytest.mark.parametrize("root", _LAX_ROOTS)
def test_lax_assessment_matches_lxml(root: str, document: str, *, valid: bool) -> None:
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree", exc_type=ImportError)
    schema = f"<xs:schema {_XS}>{root}{_LAX_GLOBALS}</xs:schema>"
    validator: Final[lxml.etree.XMLSchema] = etree.XMLSchema(etree.fromstring(schema.encode()))
    assert validator.validate(etree.fromstring(document.encode())) is valid


@pytest.mark.parametrize(
    ("content", "valid"),
    [
        pytest.param("5", True, id="value-of-the-type"),
        pytest.param("x", False, id="value-outside-the-type"),
    ],
)
@pytest.mark.parametrize("root", _LAX_ROOTS)
def test_xsi_type_on_a_laxly_assessed_child_is_applied(root: str, content: str, *, valid: bool) -> None:
    document = f'<r {_XSI}><u xsi:type="xs:int" {_XS}>{content}</u></r>'
    assert check(f"<xs:schema {_XS}>{root}{_LAX_GLOBALS}</xs:schema>", document).valid is valid


@pytest.mark.parametrize(
    ("mode", "document", "valid"),
    [
        pytest.param("skip", "<r><n>x</n></r>", True, id="skip-child"),
        pytest.param("skip", '<r a="x"/>', True, id="skip-attribute"),
        pytest.param("skip", "<r><u><n>x</n></u></r>", True, id="skip-nested"),
        pytest.param("strict", "<r><n>5</n></r>", True, id="strict-declared-child"),
        pytest.param("strict", "<r><u/></r>", False, id="strict-undeclared-child"),
        pytest.param("strict", '<r a="5"/>', True, id="strict-declared-attribute"),
        pytest.param("strict", '<r b="5"/>', False, id="strict-undeclared-attribute"),
    ],
)
def test_skip_and_strict_wildcards_against_global_declarations(mode: str, document: str, *, valid: bool) -> None:
    assert check(f"<xs:schema {_XS}>{_wildcard_root(mode)}{_LAX_GLOBALS}</xs:schema>", document).valid is valid


@pytest.mark.parametrize(
    ("child", "messages"),
    [
        pytest.param(f'<u xsi:type="xs:int" {_XS}>5</u>', [], id="value-of-the-type"),
        pytest.param(f'<u xsi:type="xs:int" {_XS}>x</u>', ["value 'x' is not a valid int"], id="value-outside-it"),
        pytest.param(
            '<u xmlns:i="http://www.w3.org/2001/XMLSchema-instance" i:type="t" k="1"/>', [], id="prefix-bound-on-child"
        ),
        pytest.param('<u xsi:type="t"/>', ["required attribute 'k' is missing"], id="complex-type-checked"),
        pytest.param('<u k="1" xsi:type="t"/>', [], id="unprefixed-attribute-before-xsi-type"),
        pytest.param(
            '<u xsi:type="nope"/>', ["xsi:type 'nope' does not name a type definition"], id="type-that-resolves-to-none"
        ),
        pytest.param("<u/>", ["no global element declaration for 'u'"], id="no-xsi-type"),
    ],
)
def test_strict_wildcard_assesses_an_undeclared_child_by_its_xsi_type(child: str, messages: list[str]) -> None:
    # XSD 1.0 §3.10.1: strict needs a top-level declaration for the item, or an xsi:type
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="t"><xs:attribute name="k" use="required"/></xs:complexType>'
        f"{_wildcard_root('strict')}</xs:schema>"
    )
    assert [error.message for error in check(schema, f"<r {_XSI}>{child}</r>").errors] == messages


def test_any_type_reports_a_declared_descendant_at_its_path() -> None:
    result = check(f'<xs:schema {_XS}><xs:element name="r"/>{_LAX_GLOBALS}</xs:schema>', "<r><u><n>x</n></u></r>")
    assert [(error.path, error.message) for error in result.errors] == [("/r/u/n", "value 'x' is not a valid int")]


def test_untyped_substitution_group_member_is_not_assessed_as_any_type() -> None:
    # the member takes the head's type, under which n is a string, so the global int declaration must not apply
    schema = (
        f'<xs:schema {_XS}><xs:element name="h"><xs:complexType><xs:sequence><xs:element name="n" type="xs:string"/>'
        f'</xs:sequence></xs:complexType></xs:element><xs:element name="r" substitutionGroup="h"/>'
        f"{_LAX_GLOBALS}</xs:schema>"
    )
    assert check(schema, "<r><n>x</n></r>").valid


def _xsd(body: str, attributes: str = "") -> str:
    return f"<xs:schema {_XS}{attributes}>{body}</xs:schema>"


_XSI_XS: Final[str] = f"{_XSI} {_XS}"
_DERIVED_TYPES: Final[str] = (
    '<xs:complexType name="ht"><xs:sequence><xs:element name="a" type="xs:int" minOccurs="0"/></xs:sequence>'
    '</xs:complexType><xs:complexType name="hx"><xs:complexContent><xs:extension base="ht">'
    '<xs:attribute name="e" type="xs:int"/></xs:extension></xs:complexContent></xs:complexType>'
    '<xs:complexType name="hr"><xs:complexContent><xs:restriction base="ht"><xs:sequence/></xs:restriction>'
    "</xs:complexContent></xs:complexType>"
)
_REF_H: Final[str] = (
    '<xs:element name="r"><xs:complexType><xs:sequence><xs:element ref="h" maxOccurs="unbounded"/></xs:sequence>'
    "</xs:complexType></xs:element>"
)
# u blocks extension, so §3.3.6 stops a member typed w from standing in for a head typed t; xsi:type ignores it
_BLOCKING_CHAIN: Final[str] = (
    '<xs:complexType name="t"/><xs:complexType name="u" block="extension"><xs:complexContent><xs:extension base="t"/>'
    '</xs:complexContent></xs:complexType><xs:complexType name="w"><xs:complexContent><xs:extension base="u"/>'
    "</xs:complexContent></xs:complexType>"
)
_UNION: Final[str] = '<xs:simpleType name="u"><xs:union memberTypes="xs:int xs:date"/></xs:simpleType>'
_RESTRICTED_UNION: Final[str] = f'{_UNION}<xs:simpleType name="v"><xs:restriction base="u"/></xs:simpleType>'
_INT_WITH_ATTRIBUTE: Final[str] = (
    '<xs:complexType name="c"><xs:simpleContent><xs:extension base="xs:int"><xs:attribute name="a"/></xs:extension>'
    "</xs:simpleContent></xs:complexType>"
)
_OPTIONAL_HEAD: Final[str] = (
    '<xs:element name="r"><xs:complexType><xs:sequence><xs:element ref="h" minOccurs="0"/><xs:choice>'
    '<xs:element name="a"/><xs:element name="z"/></xs:choice></xs:sequence></xs:complexType></xs:element>'
    '<xs:element name="h"/><xs:element name="m" substitutionGroup="h"/>'
)
_STRING_HEAD: Final[str] = '<xs:element name="h" type="xs:string"/>'
# lxml agrees with every case
_DERIVATION_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(_xsd('<xs:element name="r"/>'), f'<r {_XSI_XS} xsi:type="xs:int">5</r>', True, id="xsi-type-int"),
    pytest.param(_xsd('<xs:element name="r"/>'), f'<r {_XSI_XS} xsi:type="xs:int">x</r>', False, id="xsi-type-applied"),
    pytest.param(_xsd('<xs:element name="r"/>'), f'<r {_XSI} xsi:type="zz">x</r>', False, id="xsi-type-unresolved"),
    pytest.param(_xsd('<xs:element name="r"/>'), f'<r {_XSI} xsi:type="p:t"/>', False, id="xsi-type-unbound-prefix"),
    pytest.param(_xsd('<xs:element name="r"/>'), f'<r {_XSI} xsi:type="1a"/>', False, id="xsi-type-not-a-qname"),
    pytest.param(
        _xsd('<xs:element name="r"/><xs:complexType name="t"/>'),
        f'<r {_XSI} xmlns:o="urn:o" xsi:type="o:t"/>',
        False,
        id="xsi-type-other-namespace",
    ),
    pytest.param(
        _xsd('<xs:element name="r"/><xs:complexType name="t"/>', ' targetNamespace="urn:t"'),
        f'<r xmlns="urn:t" {_XSI} xsi:type="t"/>',
        True,
        id="xsi-type-default-namespace",
    ),
    pytest.param(
        _xsd('<xs:element name="r"/><xs:complexType name="t"/>', ' targetNamespace="urn:t"'),
        f'<p:r xmlns:p="urn:t" {_XSI} xsi:type="t"/>',
        False,
        id="xsi-type-unprefixed-outside-the-target-namespace",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:string"/>'),
        f'<r {_XSI_XS} xsi:type="xs:int">5</r>',
        False,
        id="xsi-type-not-derived",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:decimal"/>'),
        f'<r {_XSI_XS} xsi:type="xs:byte">5</r>',
        True,
        id="xsi-type-builtin-restriction-chain",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:string"/>'),
        f'<r {_XSI_XS} xsi:type="xs:ID">a</r>',
        True,
        id="xsi-type-id-from-string",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:token"/>'),
        f'<r {_XSI_XS} xsi:type="xs:NMTOKENS">a b</r>',
        False,
        id="xsi-type-builtin-list-not-from-token",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:string"/>'),
        f'<r {_XSI_XS} xsi:type="xs:anyType">x</r>',
        False,
        id="xsi-type-any-type-from-string",
    ),
    pytest.param(
        _xsd('<xs:element name="r"/>'),
        f'<r {_XSI_XS} xsi:type="xs:anySimpleType">a</r>',
        True,
        id="xsi-type-any-simple-type-on-any-type",
    ),
    pytest.param(
        _xsd(
            '<xs:simpleType name="u"><xs:union memberTypes="xs:int xs:date"/></xs:simpleType>'
            '<xs:element name="r" type="u"/>'
        ),
        f'<r {_XSI_XS} xsi:type="xs:short">5</r>',
        True,
        id="xsi-type-union-member",
    ),
    pytest.param(
        _xsd('<xs:simpleType name="s"><xs:restriction base="xs:int"/></xs:simpleType><xs:element name="r" type="s"/>'),
        f'<r {_XSI_XS} xsi:type="xs:string">5</r>',
        False,
        id="xsi-type-outside-a-named-atomic-type",
    ),
    pytest.param(
        _xsd('<xs:simpleType name="l"><xs:list itemType="xs:int"/></xs:simpleType><xs:element name="r" type="l"/>'),
        f'<r {_XSI_XS} xsi:type="xs:int">5</r>',
        False,
        id="xsi-type-item-type-of-a-list",
    ),
    pytest.param(
        _xsd(
            '<xs:simpleType name="u"><xs:union memberTypes="xs:int xs:date"/></xs:simpleType>'
            '<xs:element name="r" type="u" block="restriction"/>'
        ),
        f'<r {_XSI_XS} xsi:type="xs:int">5</r>',
        False,
        id="xsi-type-union-member-blocked",
    ),
    pytest.param(
        _xsd(
            '<xs:simpleType name="u"><xs:union memberTypes="xs:int xs:date"/></xs:simpleType>'
            '<xs:element name="r" type="u"/>'
        ),
        f'<r {_XSI_XS} xsi:type="xs:string">5</r>',
        False,
        id="xsi-type-outside-every-union-member",
    ),
    pytest.param(
        _xsd(f'{_UNION}<xs:element name="r" type="u"/>{_INT_WITH_ATTRIBUTE}'),
        f'<r {_XSI} xsi:type="c" a="1">5</r>',
        True,
        id="xsi-type-simple-content-over-a-union-member",
    ),
    pytest.param(
        _xsd(f'{_UNION}<xs:element name="r" type="u" block="extension"/>{_INT_WITH_ATTRIBUTE}'),
        f'<r {_XSI} xsi:type="c">5</r>',
        False,
        id="xsi-type-simple-content-over-a-union-member-blocked",
    ),
    pytest.param(
        _xsd('<xs:complexType name="t"/><xs:element name="r" type="t"/>'),
        f'<r {_XSI_XS} xsi:type="xs:int">5</r>',
        False,
        id="xsi-type-simple-for-a-complex-declared-type",
    ),
    pytest.param(
        _xsd(
            f'{_UNION}{_INT_WITH_ATTRIBUTE}{_REF_H}<xs:element name="h" type="u"/>'
            '<xs:element name="m" substitutionGroup="h" type="c"/>'
        ),
        '<r><m a="1">5</m></r>',
        True,
        id="member-simple-content-over-a-union-head",
    ),
    pytest.param(
        _xsd(
            f'{_UNION}{_INT_WITH_ATTRIBUTE}{_REF_H}<xs:element name="h" type="u" block="extension"/>'
            '<xs:element name="m" substitutionGroup="h" type="c"/>'
        ),
        "<r><m>5</m></r>",
        False,
        id="member-simple-content-over-a-union-head-blocked",
    ),
    pytest.param(
        _xsd(
            '<xs:simpleType name="small"><xs:restriction base="xs:int"/></xs:simpleType><xs:simpleType name="tiny">'
            '<xs:restriction base="small"/></xs:simpleType><xs:simpleType name="u">'
            '<xs:union memberTypes="small xs:date"/></xs:simpleType><xs:element name="r" type="u"/>'
        ),
        f'<r {_XSI} xsi:type="tiny">5</r>',
        True,
        id="xsi-type-below-a-named-union-member",
    ),
    pytest.param(
        _xsd('<xs:element name="r"/>'), f'<r {_XSI_XS} xsi:type="xs:bogus"/>', False, id="xsi-type-unknown-builtin"
    ),
    pytest.param(
        _xsd(f'{_BLOCKING_CHAIN}<xs:element name="r" type="t"/>'),
        f'<r {_XSI} xsi:type="w"/>',
        True,
        id="xsi-type-past-an-intermediate-block",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}{_BLOCKING_CHAIN}<xs:element name="h" type="t"/>'
            '<xs:element name="m" substitutionGroup="h" type="w"/>'
        ),
        "<r><m/></r>",
        False,
        id="member-past-an-intermediate-block",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}{_BLOCKING_CHAIN}<xs:element name="h" type="t"/>'
            '<xs:element name="m" substitutionGroup="h" type="u"/>'
        ),
        "<r><m/></r>",
        True,
        id="member-typed-by-the-blocking-type",
    ),
    pytest.param(
        _xsd(
            '<xs:simpleType name="l"><xs:list itemType="xs:int"/></xs:simpleType>'
            '<xs:element name="r" type="xs:anySimpleType"/>'
        ),
        f'<r {_XSI} xsi:type="l">1 2</r>',
        True,
        id="xsi-type-list",
    ),
    pytest.param(
        _xsd(f'<xs:element name="r" type="ht"/>{_DERIVED_TYPES}'),
        f'<r {_XSI} xsi:type="hx" e="1"><a>1</a></r>',
        True,
        id="xsi-type-extension-attribute",
    ),
    pytest.param(
        _xsd(f'<xs:element name="r" type="ht"/>{_DERIVED_TYPES}'),
        f'<r {_XSI} xsi:type="hx" e="x"/>',
        False,
        id="xsi-type-extension-attribute-invalid",
    ),
    pytest.param(
        _xsd(f'<xs:element name="r" type="ht"/>{_DERIVED_TYPES}'),
        f'<r {_XSI} xsi:type="hr"><a>1</a></r>',
        False,
        id="xsi-type-restriction-content",
    ),
    pytest.param(
        _xsd(f'<xs:element name="r" type="ht" block="extension"/>{_DERIVED_TYPES}'),
        f'<r {_XSI} xsi:type="hx"/>',
        False,
        id="element-block-extension",
    ),
    pytest.param(
        _xsd(f'<xs:element name="r" type="ht" block="extension"/>{_DERIVED_TYPES}'),
        f'<r {_XSI} xsi:type="hr"/>',
        True,
        id="element-block-extension-allows-restriction",
    ),
    pytest.param(
        _xsd(f'<xs:element name="r" type="ht" block=" restriction  extension "/>{_DERIVED_TYPES}'),
        f'<r {_XSI} xsi:type="hx"/>',
        False,
        id="element-block-list",
    ),
    pytest.param(
        _xsd(f'<xs:element name="r" type="ht"/>{_DERIVED_TYPES}', ' blockDefault="extension"'),
        f'<r {_XSI} xsi:type="hx"/>',
        False,
        id="block-default",
    ),
    pytest.param(
        _xsd(
            '<xs:complexType name="t" block="extension"/><xs:complexType name="u"><xs:complexContent>'
            '<xs:extension base="t"/></xs:complexContent></xs:complexType><xs:element name="r" type="t"/>'
        ),
        f'<r {_XSI} xsi:type="u"/>',
        False,
        id="type-block-extension",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:decimal" block="#all"/>'),
        f'<r {_XSI_XS} xsi:type="xs:int">5</r>',
        False,
        id="element-block-all",
    ),
    pytest.param(
        _xsd(
            '<xs:complexType name="u"><xs:complexContent><xs:extension base="xs:anyType"/></xs:complexContent>'
            '</xs:complexType><xs:element name="r" block="restriction"/>'
        ),
        f'<r {_XSI} xsi:type="u"/>',
        True,
        id="any-type-extension-past-a-restriction-block",
    ),
    pytest.param(
        _xsd('<xs:complexType name="u"/><xs:element name="r" block="restriction"/>'),
        f'<r {_XSI} xsi:type="u"/>',
        False,
        id="implicit-any-type-restriction-blocked",
    ),
    pytest.param(
        _xsd(
            '<xs:complexType name="u"><xs:simpleContent><xs:extension base="xs:string">'
            '<xs:attribute name="e"/></xs:extension></xs:simpleContent></xs:complexType>'
            '<xs:element name="r" type="xs:string"/>'
        ),
        f'<r {_XSI} xsi:type="u" e="1">x</r>',
        True,
        id="simple-content-extension-of-the-declared-simple-type",
    ),
    pytest.param(
        _xsd(
            '<xs:simpleType name="b"><xs:restriction base="xs:int"/></xs:simpleType>'
            '<xs:simpleType name="a"><xs:restriction base="b"/></xs:simpleType>'
            '<xs:simpleType name="c"><xs:restriction><xs:simpleType><xs:restriction base="a"/></xs:simpleType>'
            '</xs:restriction></xs:simpleType><xs:element name="r" type="b"/>'
        ),
        f'<r {_XSI} xsi:type="c">1</r>',
        True,
        id="xsi-type-through-an-anonymous-base",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:sequence><xs:any processContents="skip"/>'
            "</xs:sequence></xs:complexType></xs:element>"
        ),
        f'<r {_XSI_XS}><u xsi:type="xs:int">x</u></r>',
        True,
        id="xsi-type-under-a-skip-wildcard",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:sequence><xs:any processContents="lax"/></xs:sequence>'
            "</xs:complexType></xs:element>",
            ' blockDefault="#all"',
        ),
        f'<r {_XSI_XS}><u xsi:type="xs:anyType"/></r>',
        True,
        id="block-default-leaves-a-lax-child-unblocked",
    ),
    pytest.param(
        _xsd('<xs:element name="r"/>'),
        f'<r {_XSI} xsi:schemaLocation="urn:a b.xsd" xsi:noNamespaceSchemaLocation="c.xsd"/>',
        True,
        id="schema-location-hints-ignored",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:string"/>'), f'<r {_XSI} xsi:nil="true"/>', False, id="nil-not-nillable"
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:string"/>'),
        f'<r {_XSI} xsi:nil="false">x</r>',
        False,
        id="nil-false-not-nillable",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:int" nillable="true"/>'), f'<r {_XSI} xsi:nil="true"/>', True, id="nil-true"
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:int" nillable="true"/>'), f'<r {_XSI} xsi:nil=" 1 "/>', True, id="nil-one"
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:int" nillable="true"/>'),
        f'<r {_XSI} xsi:nil="0">5</r>',
        True,
        id="nil-zero",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:int" nillable="true"/>'),
        f'<r {_XSI} xsi:nil="false"/>',
        False,
        id="nil-false-empty-int",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:int" nillable="true"/>'),
        f'<r {_XSI} xsi:nil="yes"/>',
        False,
        id="nil-not-boolean",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:int" nillable="true"/>'),
        f'<r {_XSI} xsi:nil="true">5</r>',
        False,
        id="nil-with-text",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:int" nillable="true"/>'),
        f'<r {_XSI} xsi:nil="true"> </r>',
        False,
        id="nil-with-space",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:int" nillable="true"/>'),
        f'<r {_XSI} xsi:nil="true" b="1"/>',
        False,
        id="nil-simple-type-attribute",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:int" nillable="true" fixed="5"/>'),
        f'<r {_XSI} xsi:nil="true"/>',
        False,
        id="nil-with-fixed-value",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r" nillable="true"><xs:complexType><xs:sequence><xs:element name="a"/>'
            '</xs:sequence><xs:attribute name="b" type="xs:int"/></xs:complexType></xs:element>'
        ),
        f'<r {_XSI} xsi:nil="true"><!--c--></r>',
        True,
        id="nil-skips-the-content-model",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r" nillable="true"><xs:complexType><xs:sequence><xs:element name="a"/>'
            '</xs:sequence><xs:attribute name="b" type="xs:int"/></xs:complexType></xs:element>'
        ),
        f'<r {_XSI} xsi:nil="true" b="x"/>',
        False,
        id="nil-keeps-attributes",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r" nillable="true"><xs:complexType><xs:sequence><xs:element name="a"/>'
            "</xs:sequence></xs:complexType></xs:element>"
        ),
        f'<r {_XSI} xsi:nil="true"><a/></r>',
        False,
        id="nil-with-child",
    ),
    pytest.param(
        _xsd('<xs:element name="r" nillable="true"/><xs:attribute name="b" type="xs:int"/>'),
        f'<r {_XSI} xsi:nil="true" b="x"/>',
        False,
        id="nil-any-type-attribute",
    ),
    pytest.param(
        _xsd('<xs:element name="r" type="xs:decimal" nillable="true"/>'),
        f'<r {_XSI_XS} xsi:nil="true" xsi:type="xs:string"/>',
        False,
        id="nil-with-underived-xsi-type",
    ),
    pytest.param(
        _xsd('<xs:element name="r"/>'), f'<r {_XSI}><u xsi:nil="true">x</u></r>', True, id="nil-on-a-lax-child"
    ),
    pytest.param(
        _xsd('<xs:element name="h" type="xs:string" abstract="true"/>'), "<h>x</h>", False, id="abstract-root"
    ),
    pytest.param(_xsd('<xs:element name="h" type="xs:string" abstract="1"/>'), "<h>x</h>", False, id="abstract-one"),
    pytest.param(
        _xsd('<xs:element name="r"/><xs:element name="h" type="xs:string" abstract="true"/>'),
        "<r><h>x</h></r>",
        False,
        id="abstract-under-lax",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:sequence><xs:any/></xs:sequence></xs:complexType>'
            '</xs:element><xs:element name="h" type="xs:string" abstract="true"/>'
        ),
        "<r><h>x</h></r>",
        False,
        id="abstract-under-strict-wildcard",
    ),
    pytest.param(
        _xsd('<xs:complexType name="t" abstract="true"/><xs:element name="r" type="t"/>'),
        "<r/>",
        False,
        id="abstract-type-without-xsi-type",
    ),
    pytest.param(
        _xsd(
            '<xs:complexType name="t" abstract="true"/><xs:complexType name="u"><xs:complexContent>'
            '<xs:extension base="t"/></xs:complexContent></xs:complexType><xs:element name="r" type="t"/>'
        ),
        f'<r {_XSI} xsi:type="u"/>',
        True,
        id="abstract-type-with-derived-xsi-type",
    ),
    pytest.param(
        _xsd('<xs:element name="r"/><xs:complexType name="t" abstract="true"/>'),
        f'<r {_XSI}><u xsi:type="t"/></r>',
        False,
        id="abstract-xsi-type-on-a-lax-child",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="xs:string" abstract="true"/>'
            '<xs:element name="m" substitutionGroup="h" type="xs:string"/>'
        ),
        "<r><h>x</h></r>",
        False,
        id="abstract-head-in-a-content-model",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="xs:string" abstract="true"/>'
            '<xs:element name="m" substitutionGroup="h" type="xs:string"/>'
        ),
        "<r><m>x</m></r>",
        True,
        id="member-of-an-abstract-head",
    ),
    pytest.param(
        _xsd(f'{_REF_H}{_STRING_HEAD}<xs:element name="m" abstract="true" substitutionGroup="h" type="xs:string"/>'),
        "<r><m>x</m></r>",
        False,
        id="abstract-member",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}{_STRING_HEAD}<xs:element name="m" abstract="true" substitutionGroup="h" type="xs:string"/>'
            '<xs:element name="n" substitutionGroup="m" type="xs:string"/>'
        ),
        "<r><n>x</n></r>",
        True,
        id="member-of-an-abstract-member",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="xs:string" block="substitution"/>'
            '<xs:element name="m" substitutionGroup="h" type="xs:string"/>'
        ),
        "<r><m>x</m></r>",
        False,
        id="head-blocks-substitution",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}{_STRING_HEAD}<xs:element name="m" substitutionGroup="h" type="xs:string"/>',
            ' blockDefault="substitution"',
        ),
        "<r><m>x</m></r>",
        False,
        id="block-default-substitution",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="ht" block="extension"/>'
            f'<xs:element name="m" substitutionGroup="h" type="hx"/>{_DERIVED_TYPES}'
        ),
        "<r><m/></r>",
        False,
        id="head-blocks-an-extended-member",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="ht" block="restriction"/>'
            f'<xs:element name="m" substitutionGroup="h" type="hx"/>{_DERIVED_TYPES}'
        ),
        "<r><m/></r>",
        True,
        id="head-blocks-restriction-only",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="t"/><xs:complexType name="t" block="extension"/>'
            '<xs:complexType name="u"><xs:complexContent><xs:extension base="t"/></xs:complexContent>'
            '</xs:complexType><xs:element name="m" substitutionGroup="h" type="u"/>'
        ),
        "<r><m/></r>",
        False,
        id="head-type-blocks-an-extended-member",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="ht" block="extension"/>'
            f'<xs:element name="m" substitutionGroup="h"/>{_DERIVED_TYPES}'
        ),
        f'<r {_XSI}><m xsi:type="hx" e="1"/></r>',
        True,
        id="head-block-leaves-a-member-xsi-type-alone",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="xs:int" nillable="true"/>'
            '<xs:element name="m" substitutionGroup="h" type="xs:int"/>'
        ),
        f'<r {_XSI}><m xsi:nil="true"/></r>',
        False,
        id="member-does-not-inherit-nillable",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}{_STRING_HEAD}<xs:element name="m" substitutionGroup="h" type="xs:string"/>'
            '<xs:element name="n" substitutionGroup="m" type="xs:string"/>'
        ),
        "<r><n>x</n><h>y</h><m>z</m></r>",
        True,
        id="transitive-member",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="xs:int"/><xs:simpleType name="small"><xs:restriction base="xs:int">'
            '<xs:maxInclusive value="5"/></xs:restriction></xs:simpleType>'
            '<xs:element name="m" substitutionGroup="h" type="small"/>'
        ),
        "<r><m>7</m></r>",
        False,
        id="member-assessed-with-its-own-type",
    ),
    pytest.param(
        _xsd(
            f'{_REF_H}<xs:element name="h" type="xs:int"/><xs:element name="m" substitutionGroup="h"/>'
            '<xs:element name="n" substitutionGroup="m"/>'
        ),
        "<r><n>x</n></r>",
        False,
        id="untyped-member-takes-the-head-type-through-a-chain",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="h" type="xs:anyType"/><xs:element name="m1" substitutionGroup="h"/>'
            '<xs:element name="n" type="xs:int"/>'
        ),
        "<m1><n>a</n></m1>",
        False,
        id="untyped-member-of-an-any-type-head",
    ),
    pytest.param(
        _xsd('<xs:element name="h"/><xs:element name="m" substitutionGroup="h"/>'),
        "<m><z/></m>",
        True,
        id="untyped-member-of-an-untyped-head",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:sequence><xs:element ref="t:h"/>'
            '</xs:sequence></xs:complexType></xs:element><xs:element name="h" type="xs:string"/>'
            '<xs:element name="m" substitutionGroup="t:h" type="xs:string"/>',
            ' targetNamespace="urn:t" xmlns:t="urn:t" elementFormDefault="qualified"',
        ),
        '<r xmlns="urn:t"><m>x</m></r>',
        True,
        id="member-in-a-target-namespace",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:all><xs:element ref="h"/></xs:all></xs:complexType>'
            f'</xs:element>{_STRING_HEAD}<xs:element name="m" substitutionGroup="h" type="xs:string"/>'
        ),
        "<r><h>y</h><m>x</m></r>",
        False,
        id="all-member-and-head-both-present",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:all><xs:element ref="h"/></xs:all></xs:complexType>'
            '</xs:element><xs:element name="h" type="xs:decimal"/><xs:element name="m" substitutionGroup="h"'
            ' type="xs:int"/>'
        ),
        "<r><m>1.5</m></r>",
        False,
        id="all-member-assessed-with-its-own-type",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:all><xs:element ref="h"/><xs:element name="z"/></xs:all>'
            f'</xs:complexType></xs:element>{_STRING_HEAD}<xs:element name="m" substitutionGroup="h" type="xs:string"/>'
            '<xs:element name="o" type="xs:string"/>'
        ),
        "<r><z/><o>x</o></r>",
        False,
        id="all-global-element-outside-the-group",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:all><xs:element name="h"/></xs:all></xs:complexType></xs:element>'
            '<xs:element name="h"/><xs:element name="m" substitutionGroup="h"/>'
        ),
        "<r><m/></r>",
        False,
        id="all-local-element-named-like-a-head",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:all><xs:element ref="h"/></xs:all></xs:complexType></xs:element>'
            '<xs:element name="h" block="substitution"/><xs:element name="m" substitutionGroup="h"/>'
        ),
        "<r><m/></r>",
        False,
        id="all-head-blocks-substitution",
    ),
    pytest.param(_xsd(_OPTIONAL_HEAD), "<r><a/></r>", True, id="non-member-before-the-members"),
    pytest.param(_xsd(_OPTIONAL_HEAD), "<r><z/></r>", True, id="non-member-after-the-members"),
    pytest.param(
        _xsd(
            '<xs:simpleType name="n"><xs:restriction base="xs:int"/></xs:simpleType>'
            '<xs:element name="r" type="n" nillable="true"/>'
        ),
        f'<r {_XSI} xsi:nil="true"/>',
        True,
        id="nil-named-simple-type",
    ),
    pytest.param(
        _xsd(
            '<xs:simpleType name="n"><xs:restriction base="xs:int"/></xs:simpleType>'
            '<xs:element name="r" type="n" nillable="true"/>'
        ),
        f'<r {_XSI} xsi:nil="true" b="1"/>',
        False,
        id="nil-named-simple-type-attribute",
    ),
    pytest.param(_xsd('<xs:element name="r"><xs:complexType/></xs:element>'), "<r> </r>", False, id="empty-space"),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:sequence minOccurs="0" maxOccurs="0"><xs:element name="a"/>'
            "</xs:sequence></xs:complexType></xs:element>"
        ),
        "<r> </r>",
        False,
        id="empty-forbidden-sequence",
    ),
    pytest.param(_xsd('<xs:element name="r"><xs:complexType/></xs:element>'), "<r>\n</r>", False, id="empty-newline"),
    pytest.param(
        _xsd('<xs:element name="r"><xs:complexType/></xs:element>'), "<r><!--c--></r>", True, id="empty-comment"
    ),
    pytest.param(
        _xsd('<xs:element name="r"><xs:complexType/></xs:element>'), "<r><![CDATA[ ]]></r>", False, id="empty-cdata"
    ),
    pytest.param(
        _xsd('<xs:element name="r"><xs:complexType><xs:attribute name="b"/></xs:complexType></xs:element>'),
        "<r> </r>",
        False,
        id="empty-with-attributes",
    ),
    pytest.param(
        _xsd('<xs:element name="r"><xs:complexType><xs:sequence/></xs:complexType></xs:element>'),
        "<r> </r>",
        False,
        id="empty-sequence",
    ),
    pytest.param(
        _xsd('<xs:element name="r"><xs:complexType><xs:all/></xs:complexType></xs:element>'),
        "<r> </r>",
        False,
        id="empty-all",
    ),
    pytest.param(
        _xsd('<xs:element name="r"><xs:complexType><xs:choice minOccurs="0"/></xs:complexType></xs:element>'),
        "<r> </r>",
        False,
        id="empty-optional-choice",
    ),
    pytest.param(
        _xsd('<xs:element name="r"><xs:complexType><xs:choice/></xs:complexType></xs:element>'),
        "<r> </r>",
        False,
        id="required-empty-choice",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:sequence><xs:element name="a" minOccurs="0" maxOccurs="0"/>'
            "</xs:sequence></xs:complexType></xs:element>"
        ),
        "<r> </r>",
        True,
        id="sequence-of-a-forbidden-element-is-element-only",
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:complexContent><xs:restriction base="xs:anyType"/>'
            "</xs:complexContent></xs:complexType></xs:element>"
        ),
        "<r> </r>",
        False,
        id="empty-restriction-of-any-type",
    ),
    pytest.param(
        _xsd(
            '<xs:complexType name="e"/><xs:element name="r"><xs:complexType><xs:complexContent>'
            '<xs:extension base="e"><xs:attribute name="x"/></xs:extension></xs:complexContent></xs:complexType>'
            "</xs:element>"
        ),
        "<r> </r>",
        False,
        id="empty-extension-of-an-empty-type",
    ),
    pytest.param(
        _xsd(
            '<xs:complexType name="e"><xs:sequence/></xs:complexType><xs:element name="r"><xs:complexType>'
            '<xs:complexContent><xs:extension base="e"><xs:sequence><xs:element name="a" minOccurs="0"/>'
            "</xs:sequence></xs:extension></xs:complexContent></xs:complexType></xs:element>"
        ),
        "<r> </r>",
        True,
        id="element-only-extension-of-an-empty-type",
    ),
    pytest.param(
        _xsd(
            '<xs:complexType name="b"><xs:sequence><xs:element name="a" minOccurs="0"/></xs:sequence>'
            '</xs:complexType><xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="b"/>'
            "</xs:complexContent></xs:complexType></xs:element>"
        ),
        "<r> </r>",
        True,
        id="extension-of-an-element-only-type",
    ),
    pytest.param(
        _xsd('<xs:element name="r"><xs:complexType mixed="true"/></xs:element>'), "<r> x </r>", True, id="empty-mixed"
    ),
    pytest.param(
        _xsd(
            '<xs:element name="r"><xs:complexType><xs:sequence><xs:element name="a" minOccurs="0"/>'
            "</xs:sequence></xs:complexType></xs:element>"
        ),
        "<r> </r>",
        True,
        id="element-only-space",
    ),
    pytest.param(
        _xsd('<xs:element name="r" fixed="a"/><xs:attribute name="b" type="xs:int"/>'),
        '<r b="x">a</r>',
        False,
        id="fixed-any-type-attributes-assessed",
    ),
    pytest.param(_xsd('<xs:element name="r" type="xs:anyType" fixed="a"/>'), "<r>b</r>", False, id="fixed-any-type"),
]


@pytest.mark.parametrize(("schema", "document", "valid"), _DERIVATION_CASES)
def test_xsi_type_nil_abstract_substitution_and_empty_content(schema: str, document: str, *, valid: bool) -> None:
    assert check(schema, document).valid is valid


@pytest.mark.oracle
@pytest.mark.parametrize(("schema", "document", "valid"), _DERIVATION_CASES)
def test_xsi_type_nil_abstract_substitution_and_empty_content_match_lxml(
    schema: str, document: str, *, valid: bool
) -> None:
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree", exc_type=ImportError)
    validator: Final[lxml.etree.XMLSchema] = etree.XMLSchema(etree.fromstring(schema.encode()))
    assert validator.validate(etree.fromstring(document.encode())) is valid


@pytest.mark.parametrize(
    ("schema", "document", "valid"),
    [
        # XSD 1.0 §3.3.6 counts the head's block against a member derived from the head's simple type; lxml does not
        pytest.param(
            _xsd(
                f'{_REF_H}<xs:element name="h" type="xs:decimal" block="restriction"/>'
                '<xs:element name="m" substitutionGroup="h" type="xs:int"/>'
            ),
            "<r><m>7</m></r>",
            False,
            id="head-block-on-a-simple-type",
        ),
        # an xsi:type value is an xs:QName, whose whitespace collapses; lxml rejects the padding
        pytest.param(
            _xsd('<xs:element name="r" type="xs:decimal"/>'),
            f'<r {_XSI_XS} xsi:type=" xs:int ">5</r>',
            True,
            id="xsi-type-padded",
        ),
        # §3.4.2 makes content empty only for a sequence, all or choice written in the type, not one a group names;
        # lxml looks through the group
        pytest.param(
            _xsd(
                '<xs:group name="g"><xs:sequence/></xs:group><xs:element name="r"><xs:complexType>'
                '<xs:group ref="g"/></xs:complexType></xs:element>'
            ),
            "<r> </r>",
            True,
            id="group-reference-to-an-empty-sequence",
        ),
        # §3.14.2 gives a restriction of a union the union's variety, so §3.14.6 clause 2.2.4 reaches its member types;
        # lxml looks through a union only where xs:union is written
        pytest.param(
            _xsd(f'{_RESTRICTED_UNION}<xs:element name="r" type="v"/>'),
            f'<r {_XSI_XS} xsi:type="xs:int">5</r>',
            True,
            id="xsi-type-member-of-a-restricted-union",
        ),
        pytest.param(
            _xsd(
                f'{_RESTRICTED_UNION}<xs:simpleType name="w"><xs:restriction base="v"/></xs:simpleType>'
                '<xs:element name="r" type="w"/>'
            ),
            f'<r {_XSI_XS} xsi:type="xs:date">2020-01-01</r>',
            True,
            id="xsi-type-member-of-a-twice-restricted-union",
        ),
        pytest.param(
            _xsd(f'{_RESTRICTED_UNION}{_INT_WITH_ATTRIBUTE}<xs:element name="r" type="v"/>'),
            f'<r {_XSI} xsi:type="c" a="1">5</r>',
            True,
            id="xsi-type-simple-content-over-a-restricted-union-member",
        ),
        pytest.param(
            _xsd(
                f'{_RESTRICTED_UNION}{_REF_H}<xs:element name="h" type="v"/>'
                '<xs:element name="m" substitutionGroup="h" type="xs:int"/>'
            ),
            "<r><m>5</m></r>",
            True,
            id="member-typed-by-a-restricted-union-member",
        ),
        # an empty CDATA section adds no character information item (cvc-complex-type clause 2.1, cvc-elt clause 3.2.1)
        pytest.param(
            _xsd('<xs:element name="r"><xs:complexType/></xs:element>'),
            "<r><![CDATA[]]><!--c--><![CDATA[]]></r>",
            True,
            id="empty-content-with-empty-cdata",
        ),
        pytest.param(
            _xsd('<xs:element name="r" type="xs:int" nillable="true"/>'),
            f'<r {_XSI} xsi:nil="true"><![CDATA[]]></r>',
            True,
            id="nil-with-empty-cdata",
        ),
    ],
)
def test_derivation_cases_where_lxml_departs_from_the_specification(schema: str, document: str, *, valid: bool) -> None:
    assert check(schema, document).valid is valid


@pytest.mark.parametrize(
    "model",
    [
        pytest.param('<xs:sequence><xs:element ref="h"/></xs:sequence>', id="sequence"),
        pytest.param('<xs:sequence><xs:element ref="h" minOccurs="0"/></xs:sequence>', id="optional"),
        pytest.param('<xs:sequence><xs:element ref="h" maxOccurs="unbounded"/></xs:sequence>', id="unbounded"),
        pytest.param('<xs:choice><xs:element name="z"/><xs:element ref="h"/></xs:choice>', id="choice"),
        pytest.param('<xs:all><xs:element name="z" minOccurs="0"/><xs:element ref="h"/></xs:all>', id="all"),
        pytest.param('<xs:group ref="g"/>', id="group"),
    ],
)
@pytest.mark.parametrize(
    "member",
    [
        pytest.param('<xs:element name="m" substitutionGroup="h" type="ht"/>', id="same-type"),
        pytest.param('<xs:element name="m" substitutionGroup="h" type="hx"/>', id="extension"),
        pytest.param('<xs:element name="m" substitutionGroup="h" type="hr"/>', id="restriction"),
        pytest.param('<xs:element name="m" substitutionGroup="h"/>', id="untyped"),
        pytest.param(
            '<xs:element name="k" substitutionGroup="h" type="ht"/><xs:element name="m" substitutionGroup="k"/>',
            id="transitive",
        ),
    ],
)
@pytest.mark.parametrize(
    ("document", "valid"),
    [pytest.param("<r><m/></r>", True, id="member"), pytest.param("<r><m><a>x</a></m></r>", False, id="bad-member")],
)
def test_substitution_group_member_stands_in_for_its_head(
    model: str, member: str, document: str, *, valid: bool
) -> None:
    schema = _xsd(
        f'<xs:element name="r"><xs:complexType>{model}</xs:complexType></xs:element>'
        '<xs:group name="g"><xs:sequence><xs:element ref="h"/></xs:sequence></xs:group>'
        f'<xs:element name="h" type="ht"/>{member}{_DERIVED_TYPES}'
    )
    assert check(schema, document).valid is valid


@pytest.mark.parametrize(
    ("schema", "document", "messages"),
    [
        pytest.param(
            _xsd('<xs:element name="h" type="xs:string" abstract="true"/>'),
            "<h>x</h>",
            ["element 'h' is abstract"],
            id="abstract",
        ),
        pytest.param(
            _xsd('<xs:element name="r" type="xs:string"/>'),
            f'<r {_XSI} xsi:nil="true"/>',
            ["xsi:nil is not allowed on an element that is not nillable"],
            id="not-nillable",
        ),
        pytest.param(
            _xsd('<xs:element name="r" type="xs:int" nillable="true" fixed="1"/>'),
            f'<r {_XSI} xsi:nil="maybe">1</r>',
            ["xsi:nil must be a boolean"],
            id="nil-not-boolean",
        ),
        pytest.param(
            _xsd('<xs:element name="r" type="xs:int" nillable="true" fixed="1"/>'),
            f'<r {_XSI} xsi:nil="true">1</r>',
            ["an element with xsi:nil must be empty", "an element with a fixed value cannot be nil"],
            id="nil-not-empty",
        ),
        pytest.param(
            _xsd('<xs:element name="r"/>'),
            f'<r {_XSI} xsi:type="zz"/>',
            ["xsi:type 'zz' does not name a type definition"],
            id="unresolved",
        ),
        pytest.param(
            _xsd('<xs:element name="r" type="xs:string"/>'),
            f'<r {_XSI_XS} xsi:type="xs:int">1</r>',
            ["xsi:type 'xs:int' does not derive from the declared type"],
            id="not-derived",
        ),
        pytest.param(
            _xsd('<xs:complexType name="t" abstract="true"/><xs:element name="r" type="t"/>'),
            "<r/>",
            ["the type of the element is abstract; name a derived type with xsi:type"],
            id="abstract-type",
        ),
        pytest.param(
            _xsd('<xs:element name="r"><xs:complexType/></xs:element>'),
            "<r> </r>",
            ["element must not contain character data"],
            id="empty-content",
        ),
    ],
)
def test_derivation_errors_are_reported(schema: str, document: str, messages: list[str]) -> None:
    assert [error.message for error in check(schema, document).errors] == messages


def _head_chain(count: int) -> str:
    links = "".join(f'<xs:element name="e{index}" substitutionGroup="e{index - 1}"/>' for index in range(1, count + 1))
    return _xsd(f'<xs:element name="e0" type="xs:string"/>{links}')


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        pytest.param(
            _xsd(
                '<xs:element name="h" type="xs:string" substitutionGroup="m"/>'
                '<xs:element name="m" substitutionGroup="h" type="xs:string"/>'
            ),
            "circular substitution group reference to 'h'",
            id="cycle",
        ),
        pytest.param(
            _xsd('<xs:element name="h" type="xs:string" substitutionGroup="h"/>'),
            "circular substitution group reference to 'h'",
            id="self",
        ),
        pytest.param(_head_chain(101), "substitution group chain exceeds 100 hops", id="chain-past-the-cap"),
        pytest.param(
            _xsd('<xs:element name="m" substitutionGroup="zz" type="xs:string"/>'),
            "substitution group head 'zz' does not resolve to a declared element",
            id="unresolved-head",
        ),
        pytest.param(
            _xsd(
                '<xs:element name="h"/><xs:element name="m" substitutionGroup="q:h" xmlns:q="urn:other"/>',
                ' targetNamespace="urn:t"',
            ),
            "substitution group head 'q:h' does not resolve to a declared element",
            id="head-prefix-bound-to-another-namespace",
        ),
        pytest.param(
            _xsd('<xs:element name="h"/><xs:element name="m" substitutionGroup="h"/>', ' targetNamespace="urn:t"'),
            "substitution group head 'h' does not resolve to a declared element",
            id="unprefixed-head-outside-the-target-namespace",
        ),
        pytest.param(
            _xsd('<xs:element name="h"/><xs:element name="m" substitutionGroup="u:h"/>'),
            "substitution group head 'u:h' does not resolve to a declared element",
            id="head-prefix-bound-to-nothing",
        ),
        pytest.param(
            _xsd(
                '<xs:element name="h" type="xs:string"/><xs:element name="r"><xs:complexType><xs:sequence>'
                '<xs:element name="m" substitutionGroup="h"/></xs:sequence></xs:complexType></xs:element>'
            ),
            "substitutionGroup is allowed only on a global element declaration",
            id="local-member",
        ),
        pytest.param(
            _xsd('<xs:element name="h" type="xs:int"/><xs:element name="m" substitutionGroup="h" type="xs:string"/>'),
            "element 'm' cannot join its substitution group",
            id="member-type-unrelated",
        ),
        pytest.param(
            _xsd(
                f'<xs:element name="h" type="ht" final="extension"/><xs:element name="m" substitutionGroup="h"'
                f' type="hx"/>{_DERIVED_TYPES}'
            ),
            "element 'm' cannot join its substitution group",
            id="head-final",
        ),
        pytest.param(
            _xsd(
                '<xs:element name="h" type="xs:decimal" final="#all"/>'
                '<xs:element name="m" substitutionGroup="h" type="xs:int"/>'
            ),
            "element 'm' cannot join its substitution group",
            id="head-final-all",
        ),
        pytest.param(
            _xsd(
                '<xs:complexType name="t" final="extension"/><xs:complexType name="u"><xs:complexContent>'
                '<xs:extension base="t"/></xs:complexContent></xs:complexType>'
            ),
            "the final attribute of type 't' forbids deriving a type from it by extension",
            id="complex-type-final",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a" final="restriction"><xs:restriction base="xs:int"/></xs:simpleType>'
                '<xs:simpleType name="b"><xs:restriction base="a"/></xs:simpleType>'
            ),
            "the final attribute of type 'a' forbids deriving a type from it by restriction",
            id="simple-type-final",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a"><xs:restriction base="xs:int"/></xs:simpleType>'
                '<xs:simpleType name="b"><xs:restriction base="a"/></xs:simpleType>',
                ' finalDefault="restriction"',
            ),
            "the final attribute of type 'a' forbids deriving a type from it by restriction",
            id="final-default",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a" final="#all"><xs:restriction base="xs:int"/></xs:simpleType>'
                '<xs:complexType name="c"><xs:simpleContent><xs:extension base="a"/></xs:simpleContent>'
                "</xs:complexType>"
            ),
            "the final attribute of type 'a' forbids deriving a type from it by extension",
            id="simple-type-final-all-simple-content-extension",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a"><xs:restriction base="xs:int"/></xs:simpleType>'
                '<xs:complexType name="c"><xs:simpleContent><xs:extension base="a"/></xs:simpleContent>'
                "</xs:complexType>",
                ' finalDefault="extension"',
            ),
            "the final attribute of type 'a' forbids deriving a type from it by extension",
            id="final-default-simple-content-extension",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a" final="list"><xs:restriction base="xs:int"/></xs:simpleType>'
                '<xs:simpleType name="b"><xs:list itemType="a"/></xs:simpleType>'
            ),
            "the final attribute of type 'a' forbids using it in an xs:list",
            id="list-final",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a" final="union"><xs:restriction base="xs:int"/></xs:simpleType>'
                '<xs:simpleType name="b"><xs:union memberTypes="a xs:date"/></xs:simpleType>'
            ),
            "the final attribute of type 'a' forbids using it in an xs:union",
            id="union-final",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="b"><xs:restriction><xs:simpleType final="restriction">'
                '<xs:restriction base="xs:int"/></xs:simpleType></xs:restriction></xs:simpleType>'
            ),
            "the final attribute of type '(anonymous)' forbids deriving a type from it by restriction",
            id="anonymous-type-final",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="loop"><xs:restriction base="loop"/></xs:simpleType>'
                '<xs:simpleType name="l"><xs:list itemType="loop"/></xs:simpleType><xs:element name="r" type="l"/>'
            ),
            "circular simple type derivation through 'loop'",
            id="self-restricting-simple-type",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a"><xs:restriction base="b"/></xs:simpleType>'
                '<xs:simpleType name="b"><xs:restriction base="a"/></xs:simpleType>'
            ),
            "circular simple type derivation through 'a'",
            id="simple-types-restricting-each-other",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a"><xs:restriction><xs:simpleType><xs:restriction base="a"/>'
                "</xs:simpleType></xs:restriction></xs:simpleType>"
            ),
            "circular simple type derivation through",
            id="simple-type-restricting-itself-through-an-inline-base",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a"><xs:restriction base="a"/></xs:simpleType>'
                '<xs:complexType name="c"><xs:simpleContent><xs:extension base="a"/></xs:simpleContent>'
                "</xs:complexType>"
            ),
            "circular simple type derivation through 'a'",
            id="simple-content-over-a-circular-simple-type",
        ),
    ],
)
def test_substitution_and_final_schema_errors(schema: str, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        XMLSchema(schema)


@pytest.mark.parametrize(
    ("schema", "document"),
    [
        pytest.param(_head_chain(100), "<e100>x</e100>", id="chain-at-the-cap"),
        pytest.param(
            _xsd(
                '<xs:element name="h" type="ht" final="#all"/><xs:element name="m" substitutionGroup="h"'
                f' type="ht"/>{_DERIVED_TYPES}'
            ),
            "<m/>",
            id="head-final-with-a-same-typed-member",
        ),
        pytest.param(
            _xsd(
                '<xs:simpleType name="a" final="restriction list union"><xs:restriction base="xs:int"/>'
                '</xs:simpleType><xs:complexType name="c"><xs:simpleContent><xs:extension base="a"/>'
                '</xs:simpleContent></xs:complexType><xs:element name="r" type="c"/>'
            ),
            "<r>5</r>",
            id="simple-type-final-without-extension",
        ),
        pytest.param(
            _xsd(
                '<xs:element name="h"/><xs:element name="m" substitutionGroup="h"/>',
                ' targetNamespace="urn:t" xmlns="urn:t"',
            ),
            '<m xmlns="urn:t"/>',
            id="unprefixed-head-in-the-default-namespace",
        ),
    ],
)
def test_substitution_and_final_schemas_that_compile(schema: str, document: str) -> None:
    assert check(schema, document).valid


@pytest.mark.parametrize(
    ("depth", "outcome"),
    [pytest.param(397, "True\n", id="below-the-depth-limit"), pytest.param(20_000, "RecursionError\n", id="past-it")],
)
def test_nested_substitution_group_members_on_a_small_stack(depth: int, outcome: str) -> None:
    schema = _xsd(
        '<xs:complexType name="t"><xs:sequence><xs:element ref="h" minOccurs="0"/></xs:sequence></xs:complexType>'
        '<xs:element name="h" type="t"/><xs:element name="m" substitutionGroup="h"/>'
    )
    _check_small_stack(schema, f"{'<m>' * depth}{'</m>' * depth}", (outcome,))


def test_substitution_group_members_match_in_linear_steps(work_steps: WorkSteps) -> None:
    # a content model finds a member by one search of its head's table, not by a walk over the group
    def build(count: int) -> Callable[[], ValidationResult]:
        members = "".join(f'<xs:element name="m{index}" substitutionGroup="h"/>' for index in range(count))
        schema: Final[XMLSchema] = XMLSchema(_xsd(f'{_REF_H}<xs:element name="h"/>{members}'))
        return partial(schema.validate, parse_xml(f"<r>{''.join(f'<m{index}/>' for index in range(count))}</r>"))

    work_steps.assert_linear(build, (250, 1000))


def test_children_no_particle_names_cost_linear_steps(work_steps: WorkSteps) -> None:
    # a child in another namespace cannot belong to a substitution group, so it costs no search of the declarations
    def build(count: int) -> Callable[[], ValidationResult]:
        choice = "".join(f'<xs:element name="e{index}"/>' for index in range(count))
        schema: Final[XMLSchema] = XMLSchema(
            _xsd(
                '<xs:element name="r"><xs:complexType><xs:sequence><xs:choice minOccurs="0" maxOccurs="unbounded">'
                f'{choice}</xs:choice><xs:any namespace="##other" processContents="skip" minOccurs="0"'
                ' maxOccurs="unbounded"/></xs:sequence></xs:complexType></xs:element>'
            )
        )
        return partial(schema.validate, parse_xml(f'<r xmlns:o="urn:o">{"<o:x/>" * count}</r>'))

    work_steps.assert_linear(build, (250, 1000))


def test_children_beside_many_heads_cost_linear_steps(work_steps: WorkSteps) -> None:
    # a child no particle names looks up its own declaration, not every head of the content model
    def build(count: int) -> Callable[[], ValidationResult]:
        refs = "".join(f'<xs:element ref="h{index}"/>' for index in range(count))
        heads = "".join(
            f'<xs:element name="h{index}"/><xs:element name="m{index}" substitutionGroup="h{index}"/>'
            for index in range(count)
        )
        schema: Final[XMLSchema] = XMLSchema(
            _xsd(
                '<xs:element name="r"><xs:complexType><xs:sequence><xs:choice minOccurs="0" maxOccurs="unbounded">'
                f'{refs}</xs:choice><xs:any namespace="##other" processContents="skip" minOccurs="0"'
                ' maxOccurs="unbounded"/></xs:sequence></xs:complexType></xs:element>'
                f"{heads}"
            )
        )
        return partial(schema.validate, parse_xml(f'<r xmlns:o="urn:o">{"<o:x/>" * count}<z/><z/></r>'))

    work_steps.assert_linear(build, (250, 1000))


def test_member_lookup_memory_does_not_grow_with_model_and_elements(peak_bytes: PeakBytes) -> None:
    # each element sorts its model's declarations into one buffer of the validate() call, not a copy of its own
    # the schema and document are built in the child: a Windows command line holds about 32,000 characters
    schema: Final[str] = _xsd(
        '<xs:element name="r"><xs:complexType><xs:sequence><xs:element name="w" maxOccurs="unbounded">'
        '<xs:complexType><xs:choice minOccurs="0">@</xs:choice></xs:complexType></xs:element>'
        '</xs:sequence></xs:complexType></xs:element><xs:element name="h"/>'
        '<xs:element name="m" substitutionGroup="h"/>'
    )
    script: Final[str] = (
        "import sys, tracemalloc\nfrom turbohtml import parse_xml\nfrom turbohtml.validate import XMLSchema\n"
        "choice = ''.join(f'<xs:element name=\"e{index}\"/>' for index in range(int(sys.argv[2])))\n"
        "schema = XMLSchema(sys.argv[1].replace('@', choice))\n"
        "document = parse_xml('<r>' + '<w><m/></w>' * 2000 + '</r>')\n"
        "tracemalloc.start()\nschema.validate(document)\nprint(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, (schema, "1000")) < 2 * peak_bytes(script, (schema, "10"))


def test_member_memory_does_not_grow_with_the_head_chain(peak_bytes: PeakBytes) -> None:
    # a member that a chain of heads reaches takes a bit per head, not a copy of its name in a table of each head
    script: Final[str] = (
        "import sys, tracemalloc\nfrom turbohtml.validate import XMLSchema\n"
        "depth = int(sys.argv[1])\n"
        "heads = ''.join(f'<xs:element name=\"h{index}\" substitutionGroup=\"h{index - 1}\"/>'"
        " for index in range(1, depth))\n"
        "members = ''.join(f'<xs:element name=\"m{index}\" substitutionGroup=\"h{depth - 1}\"/>'"
        " for index in range(4000))\n"
        'source = (\'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element name="h0"/>\''
        " + heads + members + '</xs:schema>')\n"
        "tracemalloc.start()\nXMLSchema(source)\nprint(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, ("100",)) < 2 * peak_bytes(script, ("1",))


@pytest.mark.parametrize(
    ("document", "valid"),
    [
        pytest.param("<r><h2/></r>", True, id="direct-member"),
        pytest.param("<r><h3/></r>", True, id="member-past-a-head-that-blocks-substitution"),
        pytest.param("<r><m/></r>", True, id="member-three-heads-down"),
        pytest.param("<s><h3/></s>", False, id="member-of-a-head-that-blocks-substitution"),
        pytest.param("<r><o/></r>", False, id="member-of-another-chain"),
        pytest.param("<r><h0/></r>", False, id="head-above-the-particle"),
        pytest.param("<r><k/></r>", False, id="member-whose-type-derivation-the-head-blocks"),
        pytest.param('<r><h2 xmlns="urn:o"/></r>', False, id="member-name-in-another-namespace"),
    ],
)
def test_member_stands_in_along_its_chain(document: str, *, valid: bool) -> None:
    # h2 blocks substitution for itself only (§3.3.6): its members still stand in for h1
    schema = _xsd(
        '<xs:simpleType name="short"><xs:restriction base="xs:string"/></xs:simpleType>'
        '<xs:element name="h0"/><xs:element name="h1" type="xs:string" block="restriction" substitutionGroup="h0"/>'
        '<xs:element name="k" type="short" substitutionGroup="h1"/>'
        '<xs:element name="h2" substitutionGroup="h1" block="substitution"/>'
        '<xs:element name="h3" substitutionGroup="h2"/><xs:element name="m" substitutionGroup="h3"/>'
        '<xs:element name="g"/><xs:element name="o" substitutionGroup="g"/>'
        '<xs:element name="r"><xs:complexType><xs:sequence><xs:element ref="h1"/></xs:sequence></xs:complexType>'
        '</xs:element><xs:element name="s"><xs:complexType><xs:sequence><xs:element ref="h2"/></xs:sequence>'
        "</xs:complexType></xs:element>"
    )
    assert check(schema, document).valid is valid


def test_xsi_type_down_a_long_simple_type_chain_in_linear_steps(work_steps: WorkSteps) -> None:
    # every element names the deepest type of the chain, which the derivation spans relate to xs:string without a walk
    def build(count: int) -> Callable[[], ValidationResult]:
        chain = "".join(
            f'<xs:simpleType name="s{index}"><xs:restriction base="s{index - 1}"/></xs:simpleType>'
            for index in range(1, count)
        )
        schema: Final[XMLSchema] = XMLSchema(
            _xsd(
                '<xs:element name="r"><xs:complexType><xs:sequence><xs:element name="v" type="xs:string"'
                ' maxOccurs="unbounded"/></xs:sequence></xs:complexType></xs:element>'
                f'<xs:simpleType name="s0"><xs:restriction base="xs:string"/></xs:simpleType>{chain}'
            )
        )
        items = f'<v xsi:type="s{count - 1}">x</v>' * count
        return partial(schema.validate, parse_xml(f"<r {_XSI}>{items}</r>"))

    work_steps.assert_linear(build, (250, 1000))


@pytest.mark.parametrize(
    ("depth", "outcome"),
    [pytest.param(397, "False\n", id="below-the-depth-limit"), pytest.param(20_000, "RecursionError\n", id="past-it")],
)
def test_lax_assessment_of_deep_undeclared_content_on_a_small_stack(depth: int, outcome: str) -> None:
    document = f"<r>{'<u>' * depth}<n>x</n>{'</u>' * depth}</r>"
    _check_small_stack(f'<xs:schema {_XS}><xs:element name="r"/>{_LAX_GLOBALS}</xs:schema>', document, (outcome,))


def test_extension_of_restriction_chain_compiles() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="a"><xs:complexContent><xs:restriction base="xs:anyType"/>'
        '</xs:complexContent></xs:complexType><xs:complexType name="b"><xs:complexContent>'
        '<xs:extension base="a"/></xs:complexContent></xs:complexType>'
        '<xs:element name="r" type="b"/></xs:schema>'
    )
    assert check(schema, "<r/>").valid


def test_empty_extension_of_sequence_beside_all_base() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="base"><xs:all><xs:element name="a"/></xs:all></xs:complexType>'
        '<xs:complexType name="seq"><xs:sequence><xs:element name="x"/></xs:sequence></xs:complexType>'
        '<xs:complexType name="t"><xs:complexContent><xs:extension base="seq"/></xs:complexContent></xs:complexType>'
        '<xs:element name="ext"><xs:complexType><xs:complexContent><xs:extension base="base"/>'
        "</xs:complexContent></xs:complexType></xs:element>"
        '<xs:element name="r" type="t"/></xs:schema>'
    )
    assert check(schema, "<r><x/></r>").valid
    assert not check(schema, "<r/>").valid


def test_empty_complex_content_beside_all_base() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="base"><xs:all><xs:element name="a"/></xs:all></xs:complexType>'
        '<xs:element name="ext"><xs:complexType><xs:complexContent><xs:extension base="base"/>'
        "</xs:complexContent></xs:complexType></xs:element>"
        '<xs:element name="r"><xs:complexType><xs:complexContent><xs:restriction base="xs:anyType"/>'
        "</xs:complexContent></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<r/>").valid


def test_sequence_extension_chain_compiles() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="a"><xs:sequence><xs:element name="x"/></xs:sequence></xs:complexType>'
        '<xs:complexType name="b"><xs:complexContent><xs:extension base="a"><xs:sequence>'
        '<xs:element name="y"/></xs:sequence></xs:extension></xs:complexContent></xs:complexType>'
        '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="b"><xs:sequence>'
        '<xs:element name="z"/></xs:sequence></xs:extension></xs:complexContent></xs:complexType></xs:element>'
        "</xs:schema>"
    )
    assert isinstance(XMLSchema(schema), XMLSchema)


@pytest.mark.parametrize(
    ("positions", "line"),
    [
        pytest.param(True, 4, id="tracked"),
        pytest.param(False, 0, id="untracked"),
    ],
)
def test_all_missing_member_reports_its_element_line(*, positions: bool, line: int) -> None:
    # the schema's xs:all node carries no source position, so the line must come from the element that lacks the member
    schema = (
        f'<xs:schema {_XS}><xs:element name="html"><xs:complexType><xs:all>'
        '<xs:element name="head" minOccurs="0"/><xs:element name="body"><xs:complexType><xs:all>'
        '<xs:element name="section"><xs:complexType><xs:all><xs:element name="h1"/><xs:element name="p"/>'
        "</xs:all></xs:complexType></xs:element>"
        "</xs:all></xs:complexType></xs:element></xs:all></xs:complexType></xs:element></xs:schema>"
    )
    document = parse(
        "<!doctype html>\n<html>\n<body>\n<section><p></p></section>\n</body>\n</html>", positions=positions
    )
    errors = XMLSchema(schema).validate(document).errors
    assert [(error.message, error.path, error.line) for error in errors] == [
        ("required element 'h1' is missing", "/html/body/section", line)
    ]


_OPTIONAL_ALL: Final[str] = f'<xs:all minOccurs="0">{_AB}</xs:all>'
_OPTIONAL_GROUP_REF: Final[str] = (
    f'<xs:schema {_XS}><xs:group name="g"><xs:all>{_AB}</xs:all></xs:group>'
    '<xs:element name="r"><xs:complexType><xs:group ref="g" minOccurs="0"/></xs:complexType></xs:element></xs:schema>'
)
_OPTIONAL_EXTENDED_ALL: Final[str] = (
    f'<xs:schema {_XS}><xs:complexType name="base">{_OPTIONAL_ALL}</xs:complexType>'
    '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="base"/>'
    "</xs:complexContent></xs:complexType></xs:element></xs:schema>"
)


@pytest.mark.parametrize(
    ("schema", "children", "messages"),
    [
        pytest.param(_type_schema(_OPTIONAL_ALL), "<r/>", [], id="direct-empty"),
        pytest.param(_type_schema(_OPTIONAL_ALL), "<r><b/><a/></r>", [], id="direct-all-present"),
        pytest.param(
            _type_schema(_OPTIONAL_ALL),
            "<r><a/></r>",
            ["required element 'b' is missing"],
            id="direct-partial-still-requires-members",
        ),
        pytest.param(_OPTIONAL_GROUP_REF, "<r/>", [], id="group-ref-empty"),
        pytest.param(_OPTIONAL_EXTENDED_ALL, "<r/>", [], id="extension-of-optional-all-empty"),
        pytest.param(
            _type_schema(
                f'<xs:complexContent><xs:restriction base="xs:anyType">{_OPTIONAL_ALL}</xs:restriction>'
                "</xs:complexContent>"
            ),
            "<r/>",
            [],
            id="restriction-empty",
        ),
    ],
)
def test_optional_all_accepts_empty_content(schema: str, children: str, messages: list[str]) -> None:
    assert [error.message for error in check(schema, children).errors] == messages


_ALL_GROUP_MEMBERS: Final[str] = '<xs:element name="a"/><xs:element name="b"/>'
_ALL_GROUP_DEF: Final[str] = f'<xs:group name="g"><xs:all>{_ALL_GROUP_MEMBERS}</xs:all></xs:group>'


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            f'<xs:schema {_XS}>{_ALL_GROUP_DEF}<xs:element name="r"><xs:complexType>'
            '<xs:group ref="g" maxOccurs="2"/></xs:complexType></xs:element></xs:schema>',
            id="group-ref-twice",
        ),
        pytest.param(
            f'<xs:schema {_XS}>{_ALL_GROUP_DEF}<xs:element name="r"><xs:complexType>'
            '<xs:group ref="g" maxOccurs="unbounded"/></xs:complexType></xs:element></xs:schema>',
            id="group-ref-unbounded",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
            f'<xs:all maxOccurs="2">{_ALL_GROUP_MEMBERS}</xs:all></xs:complexType></xs:element></xs:schema>',
            id="direct-all-twice",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="h"><xs:all maxOccurs="2">{_ALL_GROUP_MEMBERS}</xs:all></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="h"/></xs:complexType></xs:element></xs:schema>',
            id="group-definition-all-twice",
        ),
    ],
)
def test_all_group_occurring_more_than_once_raises(schema: str) -> None:
    with pytest.raises(ValueError, match="an xs:all group may occur only once"):
        XMLSchema(schema)


def test_all_group_occurring_once_compiles() -> None:
    schema = (
        f'<xs:schema {_XS}>{_ALL_GROUP_DEF}<xs:element name="r"><xs:complexType>'
        '<xs:group ref="g" minOccurs="0" maxOccurs="1"/></xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, "<r><a/><b/></r>").valid
    assert check(schema, "<r/>").valid


@pytest.mark.parametrize(
    ("model", "compositor"),
    [
        pytest.param(f'<xs:all minOccurs="0">{_AB}</xs:all>', "all", id="all-min-occurs"),
        pytest.param(f'<xs:all maxOccurs="1">{_AB}</xs:all>', "all", id="all-max-occurs"),
        pytest.param('<xs:sequence minOccurs="0"><xs:element name="a"/></xs:sequence>', "sequence", id="sequence-min"),
        pytest.param('<xs:sequence maxOccurs="2"><xs:element name="a"/></xs:sequence>', "sequence", id="sequence-max"),
        pytest.param('<xs:choice minOccurs="0"><xs:element name="a"/></xs:choice>', "choice", id="choice-min-occurs"),
        pytest.param(
            '<xs:choice maxOccurs="unbounded"><xs:element name="a"/></xs:choice>', "choice", id="choice-max-occurs"
        ),
    ],
)
def test_named_group_model_occurs_raises(model: str, compositor: str) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:group name="g">{model}</xs:group>'
        '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>'
    )
    message = f"xs:{compositor} in an xs:group cannot declare minOccurs or maxOccurs"
    with pytest.raises(ValueError, match=f"^{message}; set them on the xs:group reference$"):
        XMLSchema(schema)


def test_named_group_nested_particle_occurs_compiles() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:group name="g"><xs:sequence>'
        '<xs:sequence minOccurs="0"><xs:element name="a"/></xs:sequence></xs:sequence></xs:group>'
        '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, "<r/>").valid
    assert check(schema, "<r><a/></r>").valid


def test_repeated_sequence_group_compiles() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:group name="s"><xs:sequence><xs:element name="c"/></xs:sequence></xs:group>'
        '<xs:element name="r"><xs:complexType><xs:group ref="s" maxOccurs="2"/></xs:complexType></xs:element>'
        "</xs:schema>"
    )
    assert check(schema, "<r><c/><c/></r>").valid


@pytest.mark.parametrize(
    "count", [pytest.param(1, id="one"), pytest.param(2, id="two"), pytest.param(12, id="grown-table")]
)
def test_all_group_of_each_type_keeps_its_members(count: int) -> None:
    types: Final[str] = "".join(
        f'<xs:complexType name="t{index}"><xs:all><xs:element name="m{index}"/></xs:all></xs:complexType>'
        for index in range(count)
    )
    elements: Final[str] = "".join(f'<xs:element name="e{index}" type="t{index}"/>' for index in range(count))
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS}>{types}<xs:element name="r"><xs:complexType><xs:sequence>{elements}</xs:sequence>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    own: Final[str] = "".join(f"<e{index}><m{index}/></e{index}>" for index in range(count))
    other: Final[str] = "".join(f"<e{index}><m{index + 1}/></e{index}>" for index in range(count))
    assert schema.validate(parse_xml(f"<r>{own}</r>")).valid
    assert [error.message for error in schema.validate(parse_xml(f"<r>{other}</r>")).errors] == [
        message
        for index in range(count)
        for message in (f"element 'm{index + 1}' is not allowed here", f"required element 'm{index}' is missing")
    ]


_LINEAR_SIZES: Final[tuple[int, int]] = (320, 1280)


def test_all_children_naming_the_last_member_scale_linearly(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], ValidationResult]:
        last = f"<item{count - 1}/>"
        return partial(_all_schema(_optional_members(count)).validate, parse_xml(f"<r>{last * count}</r>"))

    work_steps.assert_linear(build, _LINEAR_SIZES)
    # every child after the first repeats its member
    assert len(build(_LINEAR_SIZES[1])().errors) == 1_000


def _all_schema(members: str) -> XMLSchema:
    return XMLSchema(
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:all>{members}</xs:all>'
        "</xs:complexType></xs:element></xs:schema>"
    )


def _optional_members(count: int) -> str:
    return "".join(f'<xs:element name="item{index}" minOccurs="0"/>' for index in range(count))


def test_all_children_naming_no_member_scale_linearly(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], ValidationResult]:
        return partial(_all_schema(_optional_members(count)).validate, parse_xml(f"<r>{'<zz/>' * count}</r>"))

    work_steps.assert_linear(build, _LINEAR_SIZES)
    # validate() lists at most 1,000 of the errors
    assert len(build(_LINEAR_SIZES[1])().errors) == 1_000


def test_all_repeated_children_scale_linearly(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], ValidationResult]:
        return partial(_all_schema(_optional_members(count)).validate, parse_xml(f"<r>{'<item0/>' * count}</r>"))

    work_steps.assert_linear(build, _LINEAR_SIZES)
    # validate() lists at most 1,000 of the errors
    assert len(build(_LINEAR_SIZES[1])().errors) == 1_000


def test_all_groups_scale_linearly(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], ValidationResult]:
        schema = XMLSchema(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
            '<xs:element name="b" maxOccurs="unbounded"><xs:complexType><xs:all>'
            f"{_optional_members(count)}</xs:all></xs:complexType></xs:element>"
            "</xs:sequence></xs:complexType></xs:element></xs:schema>"
        )
        return partial(schema.validate, parse_xml(f"<r>{'<b><item0/></b>' * count}</r>"))

    work_steps.assert_linear(build, _LINEAR_SIZES)
    assert build(_LINEAR_SIZES[1])().valid


def test_named_type_and_group_ref() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:group name="g"><xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence></xs:group>'
        '<xs:complexType name="t"><xs:group ref="g"/><xs:attribute name="k" type="xs:string"/></xs:complexType>'
        '<xs:element name="r" type="t"/></xs:schema>'
    )
    assert check(schema, '<r k="v"><a>x</a></r>').valid
    assert not check(schema, "<r><b>x</b></r>").valid


def test_element_ref() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:element name="item" type="xs:string"/>'
        '<xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element ref="item" maxOccurs="unbounded"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<r><item>a</item><item>b</item></r>").valid


def test_attributes_use_fixed_default_prohibited() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
        '<xs:attribute name="req" type="xs:int" use="required"/>'
        '<xs:attribute name="fix" type="xs:string" fixed="Z"/>'
        '<xs:attribute name="no" use="prohibited"/>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, '<r req="1"/>').valid
    assert check(schema, '<r req="1" fix="Z"/>').valid
    assert not check(schema, "<r/>").valid  # missing required
    assert not check(schema, '<r req="1" fix="Q"/>').valid  # wrong fixed
    assert not check(schema, '<r req="1" no="x"/>').valid  # prohibited
    assert not check(schema, '<r req="1" extra="x"/>').valid  # undeclared
    assert not check(schema, '<r req="notint"/>').valid  # bad attr type


def test_attribute_group_and_ref() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:attribute name="gid" type="xs:int"/>'
        '<xs:attributeGroup name="ag"><xs:attribute ref="gid" use="required"/></xs:attributeGroup>'
        '<xs:element name="r"><xs:complexType><xs:attributeGroup ref="ag"/></xs:complexType></xs:element>'
        "</xs:schema>"
    )
    assert check(schema, '<r gid="5"/>').valid
    assert not check(schema, "<r/>").valid


@pytest.mark.parametrize("count", [12, 200])
@pytest.mark.parametrize(
    ("base", "declarations"),
    [
        pytest.param("", "{ref}{own}", id="type"),
        pytest.param(
            '<xs:attributeGroup name="nested">{ref}{own}</xs:attributeGroup>',
            '<xs:attributeGroup ref="nested"/>',
            id="group",
        ),
        pytest.param(
            '<xs:complexType name="base"/>',
            '<xs:complexContent><xs:extension base="base">{ref}{own}</xs:extension></xs:complexContent>',
            id="extension",
        ),
        pytest.param(
            '<xs:complexType name="base">{grouped}</xs:complexType>',
            '<xs:complexContent><xs:extension base="base"/></xs:complexContent>{own}',
            id="complex-content",
        ),
        pytest.param(
            '<xs:simpleType name="base"><xs:restriction base="xs:string"/></xs:simpleType>',
            '<xs:simpleContent><xs:extension base="base">{ref}</xs:extension></xs:simpleContent>{own}',
            id="simple-content",
        ),
    ],
)
def test_attribute_group_before_own_attributes(count: int, base: str, declarations: str) -> None:
    grouped = "".join(f'<xs:attribute name="g{index}"/>' for index in range(count))
    own = "".join(f'<xs:attribute name="a{index}"/>' for index in range(count))
    ref = '<xs:attributeGroup ref="ag"/>'
    schema = (
        f'<xs:schema {_XS}><xs:attributeGroup name="ag">{grouped}</xs:attributeGroup>'
        f"{base.format(grouped=grouped, own=own, ref=ref)}"
        f'<xs:element name="r"><xs:complexType>{declarations.format(grouped=grouped, own=own, ref=ref)}'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, '<r a0="x"/>').valid
    assert [error.message for error in check(schema, '<r extra="x"/>').errors] == ["attribute 'extra' is not declared"]


def test_attribute_group_before_lax_wildcard() -> None:
    grouped = "".join(f'<xs:attribute name="g{index}"/>' for index in range(7))
    schema = (
        f'<xs:schema {_XS}><xs:attributeGroup name="ag">{grouped}'
        '<xs:anyAttribute processContents="lax"/></xs:attributeGroup>'
        '<xs:element name="r"><xs:complexType><xs:attributeGroup ref="ag"/>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, '<r extra="1"/>').valid


def test_many_attribute_group_wildcards() -> None:
    groups = "".join(
        f'<xs:attributeGroup name="g{index}"><xs:anyAttribute processContents="lax"/></xs:attributeGroup>'
        for index in range(9)
    )
    refs = "".join(f'<xs:attributeGroup ref="g{index}"/>' for index in range(9))
    schema = (
        f'<xs:schema {_XS}>{groups}<xs:element name="r"><xs:complexType>{refs}'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, '<r extra="1"/>').valid


def test_recursive_type_keeps_declared_attribute_with_wildcard() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:complexType name="T"><xs:sequence>'
        '<xs:element name="r" type="T" minOccurs="0"/></xs:sequence>'
        '<xs:attribute name="a0"/><xs:anyAttribute namespace="##other"/>'
        '</xs:complexType><xs:element name="r" type="T"/></xs:schema>'
    )
    assert check(schema, '<r><r a0="1"/></r>').valid
    assert check(schema, '<r a0="1"><r a0="1"><r a0="1"/></r></r>').valid


def test_attribute_wildcards_cost_no_memory_per_instance() -> None:
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")
    wildcards = '<xs:anyAttribute processContents="skip"/>' * 30
    group_refs = '<xs:attributeGroup ref="g"/>' * 30
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:attributeGroup name="g">'
        f"{wildcards}"
        '</xs:attributeGroup><xs:complexType name="t">'
        f"{group_refs}"
        '</xs:complexType><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="e" type="t" maxOccurs="unbounded"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    document = parse_xml(f"<r>{'<e/>' * 100}</r>")
    tracing.start()
    try:
        assert schema.validate(document).valid
        peak = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert peak < 1_000_000, f"validating 100 instances peaked at {peak} bytes"


@pytest.mark.parametrize("namespaces", [pytest.param(False, id="attributes"), pytest.param(True, id="namespaces")])
@pytest.mark.parametrize("count", [pytest.param(0, id="none"), pytest.param(3, id="few"), pytest.param(40, id="many")])
def test_declaration_is_read_among_ignored_attributes(count: int, *, namespaces: bool) -> None:
    extra: Final[str] = _ignored_attributes(count, namespaces=namespaces)
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS} xmlns:t="http://www.w3.org/2001/XMLSchema"{extra}>'
        f'<xs:element{extra} name="r"><xs:complexType{extra}><xs:sequence{extra}>'
        f'<xs:element{extra} name="item" type="t:int" minOccurs="0" maxOccurs="unbounded"/>'
        f'</xs:sequence><xs:attribute{extra} name="a" type="t:int" use="required" fixed="7"/>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    documents: Final[list[str]] = [
        '<r a="7"/>',
        '<r a="7"><item>1</item></r>',
        "<r><item>1</item></r>",
        '<r a="8"/>',
        '<r a="7"><item>x</item></r>',
        '<r a="7"><other/></r>',
    ]
    assert [schema.is_valid(parse_xml(document)) for document in documents] == [True, True, False, False, False, False]


def _ignored_attributes(count: int, *, namespaces: bool = False) -> str:
    # names that share a prefix with the properties XSD reads, so a sorted list must order them apart from those
    near_misses: Final[tuple[str, ...]] = (
        "name2",
        "names",
        "ref2",
        "refs",
        "typ",
        "types",
        "use2",
        "uses",
        "fixed2",
        "value",
        "values",
        "a",
    )
    names: Final[list[str]] = [*near_misses, *(f"z{index}" for index in range(count))][:count]
    if namespaces:
        return "".join(f' xmlns:{name}="urn:{name}"' for name in names)
    return "".join(f' {name}="0"' for name in names)


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="a" xmlns:xs="urn:other"/><xs:element name="v" type="xs:int"/>'
            "</xs:schema>",
            id="sibling-after-a-shadowing-element",
        ),
        pytest.param(
            '<schema xmlns="http://www.w3.org/2001/XMLSchema"><element name="v" type="int"/></schema>',
            id="default-namespace",
        ),
    ],
)
def test_qname_prefix_resolves_in_its_scope(schema: str) -> None:
    checked: Final[XMLSchema] = XMLSchema(schema)
    assert checked.is_valid(parse_xml("<v>1</v>"))
    assert not checked.is_valid(parse_xml("<v>x</v>"))


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            f'<xs:schema {_XS} xmlns:t="http://www.w3.org/2001/XMLSchema">'
            '<xs:element name="v" type="t:int" xmlns:t="urn:other"/></xs:schema>',
            id="shadowed-on-the-declaration",
        ),
        pytest.param(f'<xs:schema {_XS}><xs:element name="v" type="q:int"/></xs:schema>', id="unbound-prefix"),
    ],
)
def test_qname_prefix_out_of_scope_does_not_resolve(schema: str) -> None:
    with pytest.raises(ValueError, match="does not resolve"):
        XMLSchema(schema)


def test_declaration_properties_scale_linearly(work_steps: WorkSteps) -> None:
    def validation(count: int) -> Callable[[], object]:
        schema: Final[XMLSchema] = XMLSchema(_declaration_schema(count))
        return partial(schema.is_valid, parse_xml(f"<r>{'<g/>' * count}</r>"))

    work_steps.assert_linear(validation, (250, 1000))


def _declaration_schema(count: int) -> str:
    return (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="g" minOccurs="0" maxOccurs="unbounded"><xs:complexType>'
        f'<xs:attribute{_ignored_attributes(count)} name="x" type="xs:int"/>'
        "</xs:complexType></xs:element></xs:sequence></xs:complexType></xs:element></xs:schema>"
    )


def test_namespace_declarations_scale_linearly(work_steps: WorkSteps) -> None:
    def validation(count: int) -> Callable[[], object]:
        declarations: Final[str] = _ignored_attributes(count, namespaces=True)
        schema: Final[XMLSchema] = XMLSchema(
            f'<xs:schema {_XS} xmlns:t="http://www.w3.org/2001/XMLSchema"><xs:element name="r"><xs:complexType>'
            '<xs:sequence><xs:element name="g" minOccurs="0" maxOccurs="unbounded"><xs:complexType>'
            f'<xs:attribute{declarations} name="x" type="t:int"/>'
            "</xs:complexType></xs:element></xs:sequence></xs:complexType></xs:element></xs:schema>"
        )
        return partial(schema.is_valid, parse_xml(f"<r>{'<g/>' * count}</r>"))

    work_steps.assert_linear(validation, (250, 1000))


def test_facet_names_compile_linearly(work_steps: WorkSteps) -> None:
    def compilation(count: int) -> Callable[[], object]:
        facets: Final[str] = "".join(f'<xs:enumeration value="v{index}"/>' for index in range(count))
        return partial(
            XMLSchema,
            f'<xs:schema {_XS}><xs:simpleType name="t"><xs:restriction{_ignored_attributes(count)} base="xs:string">'
            f"{facets}</xs:restriction></xs:simpleType></xs:schema>",
        )

    work_steps.assert_linear(compilation, (250, 1000))


def test_schema_namespace_scope_compiles_linearly(work_steps: WorkSteps) -> None:
    def compilation(count: int) -> Callable[[], object]:
        declarations: Final[str] = _ignored_attributes(count, namespaces=True)
        elements: Final[str] = "".join(f'<xs:element name="e{index}"/>' for index in range(count))
        return partial(XMLSchema, f"<xs:schema {_XS}{declarations}>{elements}</xs:schema>")

    work_steps.assert_linear(compilation, (250, 1000))


def test_complex_content_extension() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:complexType name="base"><xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence>'
        '<xs:attribute name="ba" type="xs:string"/></xs:complexType>'
        '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="base">'
        '<xs:sequence><xs:element name="b" type="xs:string"/></xs:sequence>'
        "</xs:extension></xs:complexContent></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, '<r ba="k"><a>1</a><b>2</b></r>').valid
    assert not check(schema, "<r><b>2</b></r>").valid  # base element a missing


def test_simple_content_extension_and_mixed() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:simpleContent>'
        '<xs:extension base="xs:int"><xs:attribute name="u" type="xs:string"/></xs:extension>'
        "</xs:simpleContent></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, '<r u="x">42</r>').valid
    assert not check(schema, '<r u="x">notint</r>').valid
    assert not check(schema, '<r u="x"><child/></r>').valid


@pytest.mark.parametrize(
    ("content", "child"),
    [
        pytest.param('<xs:maxInclusive value="5"/>', "maxInclusive", id="bound"),
        pytest.param('<xs:attribute name="u"/><xs:pattern value="1"/>', "pattern", id="pattern-after-an-attribute"),
        pytest.param('<f:enumeration/> <xs:enumeration value="1"/>', "enumeration", id="enumeration-after-another"),
        pytest.param(
            '<xs:simpleType><xs:restriction base="xs:short"/></xs:simpleType>', "simpleType", id="inline-type"
        ),
    ],
)
def test_simple_content_extension_narrowing_its_content_is_refused(content: str, child: str) -> None:
    # Structures 3.4.2 gives a simpleContent extension the content (annotation?, ((attribute | attributeGroup)*,
    # anyAttribute?)): its content type is its base's
    schema = (
        f'<xs:schema {_XS} xmlns:f="urn:f"><xs:element name="r"><xs:complexType><xs:simpleContent>'
        f'<xs:extension base="xs:int">{content}</xs:extension></xs:simpleContent></xs:complexType></xs:element>'
        "</xs:schema>"
    )
    message = f"^an xs:extension of simple content cannot hold xs:{child}; narrow the content in an xs:restriction$"
    with pytest.raises(ValueError, match=message):
        XMLSchema(schema)


@pytest.mark.parametrize(
    ("content", "base", "children", "child"),
    [
        pytest.param(
            "simple", "xs:int", '<xs:sequence><xs:element name="a"/></xs:sequence>', "sequence", id="sequence"
        ),
        pytest.param("simple", "xs:int", '<xs:group ref="g"/>', "group", id="group"),
        pytest.param("simple", "xs:int", '<xs:element name="a"/>', "element", id="element"),
        pytest.param("simple", "xs:int", "<xs:unknown/>", "unknown", id="unknown-name"),
        pytest.param("complex", "xs:anyType", '<xs:maxLength value="1"/>', "maxLength", id="facet"),
        pytest.param("complex", "xs:anyType", '<xs:element name="a"/>', "element", id="complex-element"),
        pytest.param(
            "complex",
            "xs:anyType",
            '<xs:simpleType><xs:restriction base="xs:int"/></xs:simpleType>',
            "simpleType",
            id="inline-type",
        ),
        pytest.param(
            "complex",
            "xs:anyType",
            '<xs:complexContent><xs:extension base="xs:anyType"/></xs:complexContent>',
            "complexContent",
            id="nested-content",
        ),
    ],
)
def test_extension_holding_a_child_its_content_does_not_take_is_refused(
    content: str, base: str, children: str, child: str
) -> None:
    # Structures 3.4.2 gives a simpleContent extension the content (annotation?, ((attribute | attributeGroup)*,
    # anyAttribute?)) and a complexContent extension (annotation?, ((group | all | choice | sequence)?, ((attribute |
    # attributeGroup)*, anyAttribute?)))
    schema = (
        f'<xs:schema {_XS}><xs:group name="g"><xs:sequence/></xs:group><xs:element name="r"><xs:complexType>'
        f'<xs:{content}Content><xs:extension base="{base}">{children}</xs:extension></xs:{content}Content>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    with pytest.raises(ValueError, match=f"^an xs:extension of {content} content cannot hold xs:{child}$"):
        XMLSchema(schema)


@pytest.mark.parametrize(
    "children",
    [
        pytest.param("<xs:annotation/><xs:sequence/>", id="sequence"),
        pytest.param('<xs:choice minOccurs="0"/>', id="choice"),
        pytest.param("<xs:all/>", id="all"),
        pytest.param('<xs:group ref="g"/>', id="group"),
        pytest.param('<xs:attribute name="u"/><xs:attributeGroup ref="a"/><xs:anyAttribute/>', id="attributes"),
    ],
)
def test_complex_content_extension_holding_its_content_compiles(children: str) -> None:
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:group name="g"><xs:sequence/></xs:group><xs:attributeGroup name="a"/>'
        '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="xs:anyType">'
        f"{children}</xs:extension></xs:complexContent></xs:complexType></xs:element></xs:schema>"
    )
    assert schema.is_valid(parse_xml("<r/>"))


def test_simple_content_extension_holding_an_annotation_compiles() -> None:
    extension = (
        '<xs:extension base="xs:int"><xs:annotation><xs:documentation>units</xs:documentation></xs:annotation>'
        '<xs:attribute name="u"/></xs:extension>'
    )
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:simpleContent>{extension}</xs:simpleContent>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert [check(schema, f'<r u="m">{text}</r>').valid for text in ("42", "x")] == [True, False]


@pytest.mark.parametrize(
    "facet",
    [
        pytest.param('<xs:pattern value="1"/>', id="pattern"),
        pytest.param('<xs:enumeration value="x"/>', id="enumeration-its-base-refuses"),
    ],
)
def test_simple_content_extension_in_annotation_content_is_not_checked(facet: str) -> None:
    extension = (
        f'<xs:complexType><xs:simpleContent><xs:extension base="xs:int">{facet}</xs:extension>'
        "</xs:simpleContent></xs:complexType>"
    )
    schema = (
        f"<xs:schema {_XS}><xs:annotation><xs:appinfo>{extension}</xs:appinfo></xs:annotation>"
        '<xs:element name="r" type="xs:int"/></xs:schema>'
    )
    assert check(schema, "<r>42</r>").valid


_PERCENT: Final[str] = (
    '<xs:simpleType name="percent"><xs:restriction base="xs:integer">'
    '<xs:minInclusive value="0"/><xs:maxInclusive value="100"/></xs:restriction></xs:simpleType>'
)
_PERCENT_WITH_UNIT: Final[str] = (
    '<xs:complexType name="measure"><xs:simpleContent>'
    '<xs:extension base="percent"><xs:attribute name="unit" type="xs:string"/></xs:extension>'
    "</xs:simpleContent></xs:complexType>"
)
_SPACED_CODE: Final[str] = (
    '<xs:simpleType name="code"><xs:restriction base="xs:string">'
    '<xs:whiteSpace value="collapse"/><xs:enumeration value="a b"/></xs:restriction></xs:simpleType>'
)
_CURRENCY: Final[str] = (
    '<xs:simpleType name="currency"><xs:restriction base="xs:string">'
    '<xs:enumeration value="EUR"/><xs:enumeration value="USD"/></xs:restriction></xs:simpleType>'
)
_TENTH: Final[str] = '<xs:maxInclusive value="10"/>'
_LOWER: Final[str] = '<xs:pattern value="[a-z]+"/>'
_FROM_FIVE: Final[str] = (
    '<xs:simpleType><xs:restriction base="percent"><xs:minInclusive value="5"/></xs:restriction></xs:simpleType>'
)
_MONEY: Final[str] = (
    '<xs:complexType name="money"><xs:simpleContent><xs:extension base="currency">'
    '<xs:attribute name="cents" type="xs:int"/></xs:extension></xs:simpleContent></xs:complexType>'
)
_FROM_U: Final[str] = (
    '<xs:simpleType><xs:restriction base="currency"><xs:pattern value="U.*"/></xs:restriction></xs:simpleType>'
)
_THREE_LETTERS: Final[str] = '<xs:pattern value="[A-Z]{3}"/>'


def _content_of(name: str, base: str) -> str:
    # a complex type whose simple content is `base`, which a simpleContent restriction then names (src-ct.2.1.1)
    return (
        f'<xs:complexType name="{name}"><xs:simpleContent><xs:extension base="{base}"/></xs:simpleContent>'
        "</xs:complexType>"
    )


@pytest.mark.parametrize(
    ("types", "derivation", "value", "valid"),
    [
        pytest.param(_PERCENT, '<xs:extension base="percent"/>', "50", True, id="extends-simple-type-in-range"),
        pytest.param(_PERCENT, '<xs:extension base="percent"/>', "-5000", False, id="extends-simple-type-below"),
        pytest.param(_PERCENT, '<xs:extension base="percent"/>', "abc", False, id="extends-simple-type-lexical"),
        pytest.param(
            _PERCENT + _PERCENT_WITH_UNIT,
            f'<xs:restriction base="measure">{_TENTH}</xs:restriction>',
            "10",
            True,
            id="own-facet-met",
        ),
        pytest.param(
            _content_of("whole", "xs:int"),
            f'<xs:restriction base="whole">{_TENTH}</xs:restriction>',
            "50",
            False,
            id="builtin-base",
        ),
        pytest.param("", '<xs:extension base="xs:int"/>', " 50 ", True, id="builtin-base-whitespace"),
        pytest.param(
            _content_of("text", "xs:string"),
            f'<xs:restriction base="text">{_LOWER}</xs:restriction>',
            "bob",
            True,
            id="own-pattern-met",
        ),
        pytest.param(
            _content_of("text", "xs:string"),
            f'<xs:restriction base="text">{_LOWER}</xs:restriction>',
            "BOB!",
            False,
            id="own-pattern-broken",
        ),
        pytest.param(_CURRENCY, '<xs:extension base="currency"/>', "USD", True, id="extends-enumeration-member"),
        pytest.param(_CURRENCY, '<xs:extension base="currency"/>', "XXX", False, id="extends-enumeration-other"),
        pytest.param(_SPACED_CODE, '<xs:extension base="code"/>', " a  b ", True, id="base-whitespace-met"),
        pytest.param(_SPACED_CODE, '<xs:extension base="code"/>', "a c", False, id="base-whitespace-broken"),
        pytest.param(
            _PERCENT + _PERCENT_WITH_UNIT,
            '<xs:extension base="measure"/>',
            "100",
            True,
            id="extends-complex-type-in-range",
        ),
        pytest.param(
            _PERCENT + _PERCENT_WITH_UNIT,
            '<xs:extension base="measure"/>',
            "101",
            False,
            id="extends-complex-type-above",
        ),
        pytest.param(
            _PERCENT + _PERCENT_WITH_UNIT,
            f'<xs:restriction base="measure">{_TENTH}</xs:restriction>',
            "50",
            False,
            id="restricts-complex-type-own-facet",
        ),
        pytest.param(
            _PERCENT + _PERCENT_WITH_UNIT,
            f'<xs:restriction base="measure">{_TENTH}</xs:restriction>',
            "-1",
            False,
            id="restricts-complex-type-base-facet",
        ),
        pytest.param(
            _PERCENT + _PERCENT_WITH_UNIT,
            f'<xs:restriction base="measure">{_FROM_FIVE}{_TENTH}</xs:restriction>',
            "7",
            True,
            id="inline-type-beside-base-met",
        ),
        pytest.param(
            _PERCENT + _PERCENT_WITH_UNIT,
            f'<xs:restriction base="measure">{_FROM_FIVE}{_TENTH}</xs:restriction>',
            "4",
            False,
            id="inline-type-beside-base-broken",
        ),
        pytest.param(
            _PERCENT + _PERCENT_WITH_UNIT,
            f'<xs:restriction base="measure">{_FROM_FIVE}{_TENTH}</xs:restriction>',
            "11",
            False,
            id="facet-after-inline-type-broken",
        ),
        pytest.param(
            _CURRENCY + _MONEY,
            f'<xs:restriction base="money">{_FROM_U}{_THREE_LETTERS}</xs:restriction>',
            "USD",
            True,
            id="inline-type-beside-base-lists-met",
        ),
        pytest.param(
            _CURRENCY + _MONEY,
            f'<xs:restriction base="money">{_FROM_U}{_THREE_LETTERS}</xs:restriction>',
            "EUR",
            False,
            id="inline-type-pattern-broken",
        ),
        pytest.param(
            _CURRENCY + _MONEY,
            f'<xs:restriction base="money">{_FROM_U}{_THREE_LETTERS}</xs:restriction>',
            "UAH",
            False,
            id="base-enumeration-beside-inline-type-broken",
        ),
    ],
)
def test_simple_content_keeps_the_facets_of_its_base(types: str, derivation: str, value: str, *, valid: bool) -> None:
    # the text of a simple-content element was checked against the built-in type at the root of its base alone, so
    # giving a restricted value an attribute dropped every facet on it
    schema = (
        f'<xs:schema {_XS}>{types}<xs:element name="r"><xs:complexType>'
        f"<xs:simpleContent>{derivation}</xs:simpleContent></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, f"<r>{value}</r>").valid is valid


def test_simple_content_restriction_takes_the_content_of_its_inline_type() -> None:
    # Structures 3.4.2 {content type} clause 1.1: starting from "the simple type definition corresponding to the
    # <simpleType> among the [children] of <restriction>", "a simple type definition which restricts" it with the
    # restriction's facets; 3.14.6 Type Derivation OK (Simple) 2.2.4 derives the inline type from the union base
    # content through its member xs:int, so the union's enumeration is no facet of it
    union_content = (
        '<xs:simpleType name="u"><xs:union memberTypes="xs:int xs:string"/></xs:simpleType>'
        '<xs:simpleType name="e"><xs:restriction base="u"><xs:enumeration value="1"/><xs:enumeration value="a"/>'
        '</xs:restriction></xs:simpleType><xs:complexType name="b"><xs:simpleContent><xs:extension base="e"/>'
        "</xs:simpleContent></xs:complexType>"
    )
    inline = '<xs:simpleType><xs:restriction base="xs:int"/></xs:simpleType><xs:maxInclusive value="5"/>'
    schema = XMLSchema(
        f'<xs:schema {_XS}>{union_content}<xs:complexType name="d"><xs:simpleContent><xs:restriction base="b">'
        f'{inline}</xs:restriction></xs:simpleContent></xs:complexType><xs:element name="r" type="d"/></xs:schema>'
    )
    assert [schema.is_valid(parse_xml(f"<r>{text}</r>")) for text in ("1", "2", "7", "a")] == [True, True, False, False]


def test_simple_content_base_type_named_by_an_element() -> None:
    schema = f'<xs:schema {_XS}>{_PERCENT}{_PERCENT_WITH_UNIT}<xs:element name="r" type="measure"/></xs:schema>'
    assert check(schema, '<r unit="%">50</r>').valid
    assert not check(schema, '<r unit="%">500</r>').valid


def test_mixed_content() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType mixed="true"><xs:sequence>'
        '<xs:element name="a" type="xs:string" minOccurs="0"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, "<r>text <a>x</a> more</r>").valid
    non_mixed = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="a" type="xs:string" minOccurs="0"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert not check(non_mixed, "<r>text<a>x</a></r>").valid


def test_empty_content_type() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="r"><xs:complexType/></xs:element></xs:schema>'
    assert check(schema, "<r/>").valid
    assert not check(schema, "<r><child/></r>").valid


def test_simple_type_restriction_chain() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:simpleType name="small"><xs:restriction base="xs:int"><xs:maxInclusive value="9"/>'
        "</xs:restriction></xs:simpleType>"
        '<xs:element name="v" type="small"/></xs:schema>'
    )
    assert check(schema, "<v>5</v>").valid
    assert not check(schema, "<v>50</v>").valid


def test_target_namespace_qualified() -> None:
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:x" xmlns="urn:x" elementFormDefault="qualified">'
        '<xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="a" type="xs:string"/></xs:sequence></xs:complexType></xs:element></xs:schema>'
    )
    assert check(schema, '<r xmlns="urn:x"><a>x</a></r>').valid
    assert not check(schema, "<r><a>x</a></r>").valid  # wrong namespace


def test_no_namespace_root_matches_a_no_namespace_declaration() -> None:
    # both sides carry the absent namespace as a NULL, empty URI that memcmp may not receive
    assert check(typed("xs:string"), "<v>x</v>") == ValidationResult(valid=True, errors=())


def test_many_namespace_declarations_keep_the_xs_binding() -> None:
    # Nine xmlns declarations grow the in-scope namespace stack past its initial capacity; xmlns:xs comes first,
    # so a grow that failed to copy the existing bindings would drop the xs binding and stop recognizing xs:element.
    dummies = " ".join(f'xmlns:p{index}="urn:p{index}"' for index in range(8))
    schema = f'<xs:schema {_XS} {dummies}><xs:element name="a" type="xs:string"/></xs:schema>'
    assert check(schema, "<a>x</a>").valid
    assert not check(schema, "<a><child/></a>").valid


def test_root_errors() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="known" type="xs:string"/></xs:schema>'
    assert not check(schema, "<unknown/>").valid


def test_malformed_schema_raises() -> None:
    with pytest.raises(ValueError, match="malformed schema"):
        XMLSchema(f"<xs:schema {_XS}><xs:element name=></xs:schema>")


def test_non_schema_root_raises() -> None:
    with pytest.raises(ValueError, match="not an xs:schema"):
        XMLSchema("<notschema/>")


def test_result_bool_and_assert_valid() -> None:
    schema = typed("xs:int")
    assert XMLSchema(schema).is_valid(parse_xml("<v>1</v>"))
    assert bool(check(schema, "<v>1</v>"))
    XMLSchema(schema).assert_valid(parse_xml("<v>1</v>"))
    with pytest.raises(SchemaValidationError):
        XMLSchema(schema).assert_valid(parse_xml("<v>bad</v>"))


def test_error_location_path() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="n" type="xs:int"/></xs:sequence></xs:complexType></xs:element></xs:schema>'
    )
    result = check(schema, "<r><n>x</n></r>")
    assert not result.valid
    assert result.errors[0].path == "/r/n"


def test_schema_from_parsed_document() -> None:
    validator = XMLSchema(parse_xml(typed("xs:int")))
    assert validator.is_valid(parse_xml("<v>7</v>"))


def test_validate_element_directly() -> None:
    element = parse_xml("<wrap><v>7</v></wrap>").children[0].children[0]
    assert XMLSchema(typed("xs:int")).is_valid(element)


@pytest.mark.parametrize(
    ("type_name", "value", "ok"),
    [
        pytest.param("xs:integer", "007", True, id="leading-zeros"),
        pytest.param("xs:decimal", "12", True, id="decimal-int-part"),
        pytest.param("xs:decimal", "0.5", True, id="decimal-frac"),
        pytest.param("xs:double", "12", True, id="double-plain"),
        pytest.param("xs:double", "1e5", True, id="double-exp-no-frac"),
        pytest.param("xs:double", "1.5", True, id="double-frac"),
        pytest.param("xs:double", "1e", False, id="double-exp-empty"),
        pytest.param("xs:double", ".", False, id="double-just-dot"),
        pytest.param("xs:date", "2020-06-15+05:30", True, id="date-tz-offset"),
        pytest.param("xs:date", "2020-06-15Z", True, id="date-tz-z"),
        pytest.param("xs:date", "2020-1a-15", False, id="date-nondigit"),
        pytest.param("xs:date", "2020-06-15+99:00", False, id="date-bad-tz"),
        pytest.param("xs:date", "2020-06-15+05", False, id="date-short-tz"),
        pytest.param("xs:dateTime", "2020-06-15T00:00:00", True, id="dateTime-no-tz"),
        pytest.param("xs:dateTime", "2020-06-15X00:00:00", False, id="dateTime-no-T"),
        pytest.param("xs:time", "12:00:00.", False, id="time-empty-frac"),
        pytest.param("xs:time", "12:00", False, id="time-short"),
        pytest.param("xs:duration", "P1Y", True, id="duration-year"),
        pytest.param("xs:duration", "PT1H", True, id="duration-time"),
        pytest.param("xs:duration", "P1YT30M", True, id="duration-date-time"),
        pytest.param("xs:duration", "P1X", False, id="duration-bad-unit"),
        pytest.param("xs:duration", "PT1HT2H", False, id="duration-double-t"),
        pytest.param("xs:duration", "P1H", False, id="duration-time-unit-outside-t"),
        pytest.param("xs:duration", "PT1.5S", True, id="duration-fraction-seconds"),
        pytest.param("xs:duration", "P1DT2H3M4.25S", True, id="duration-fraction-after-all-fields"),
        pytest.param("xs:duration", "-PT0.5S", True, id="duration-negative-fraction"),
        pytest.param("xs:duration", "PT0.0S", True, id="duration-zero-fraction"),
        pytest.param("xs:language", "en", True, id="language-single"),
        pytest.param("xs:language", "en-US-variant", True, id="language-multi"),
        pytest.param("xs:language", "en-", False, id="language-trailing-dash"),
        pytest.param("xs:hexBinary", "GG", False, id="hex-bad-char"),
        pytest.param("xs:base64Binary", "aGVs bG8=", True, id="base64-whitespace"),
        pytest.param("xs:base64Binary", "a b", False, id="base64-not-multiple"),
        pytest.param("xs:QName", "just", True, id="qname-ncname-only"),
        pytest.param("xs:Name", "-bad", False, id="name-bad-start"),
        pytest.param("xs:NCName", "a b", False, id="ncname-space"),
    ],
)
def test_datatype_edges(
    type_name: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # a pytest parametrize value, not a boolean-trap call site
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert xsd_ok(schema, f"<v>{value}</v>") is ok


def xsd_ok(schema: str, xml: str) -> bool:
    return XMLSchema(schema).validate(parse_xml(xml)).valid


@pytest.mark.parametrize(
    ("pattern", "value", "ok"),
    [
        pytest.param(r"\W+", "!!!", True, id="not-word"),
        pytest.param(r"\S+", "abc", True, id="not-space"),
        pytest.param(r"[\W]+", "!!", True, id="class-not-word"),
        pytest.param(r"a\nb", "a\nb", True, id="escaped-newline"),
        pytest.param(r"a\tb", "a\tb", True, id="escaped-tab"),
        pytest.param(r"[\.]+", "...", True, id="class-literal-escape"),
        pytest.param("[abc]+", "cba", True, id="class-multichar"),
        pytest.param("a{0}b", "b", True, id="repeat-zero"),
        pytest.param("a{0,2}", "aa", True, id="repeat-zero-two"),
        pytest.param("(a|)b", "b", True, id="empty-alternative"),
    ],
)
def test_regex_edges(
    pattern: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # a pytest parametrize value, not a boolean-trap call site
    assert pattern_ok(pattern, value) is ok


def pattern_ok(pattern: str, value: str) -> bool:
    return xsd_ok(edge_restricted(f'<xs:pattern value="{pattern}"/>'), f"<v>{value}</v>")


def edge_restricted(facets: str, base: str = "xs:string") -> str:
    return (
        f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType>'
        f'<xs:restriction base="{base}">{facets}</xs:restriction></xs:simpleType></xs:element></xs:schema>'
    )


def test_enumeration_numeric_and_growth() -> None:
    facets = "".join(f'<xs:enumeration value="{n}"/>' for n in range(6))
    assert xsd_ok(edge_restricted(facets, "xs:int"), "<v>3</v>")
    assert not xsd_ok(edge_restricted(facets, "xs:int"), "<v>9</v>")


def test_multiple_patterns_growth() -> None:
    facets = "".join(f'<xs:pattern value="[a-z]{{{n}}}"/>' for n in range(1, 6))
    assert xsd_ok(edge_restricted(facets), "<v>abc</v>")
    assert not xsd_ok(edge_restricted(facets), "<v>abcdef</v>")


def test_length_exact_mismatch() -> None:
    assert not xsd_ok(edge_restricted('<xs:length value="2"/>'), "<v>abcd</v>")


def test_many_elements_edecl_growth() -> None:
    parts = "".join(f'<xs:element name="e{n}" type="xs:string"/>' for n in range(12))
    body = "".join(f"<e{n}>x</e{n}>" for n in range(12))
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>{parts}'
        f"</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert xsd_ok(schema, f"<r>{body}</r>")


def test_schema_with_whitespace_and_comment() -> None:
    schema = (
        f"<xs:schema {_XS}>\n  <!-- a comment -->\n"
        '  <xs:element name="r"><xs:complexType><xs:sequence>\n'
        '    <xs:element name="a" type="xs:string"/>\n'
        "  </xs:sequence></xs:complexType></xs:element>\n</xs:schema>"
    )
    assert xsd_ok(schema, "<r><a>x</a></r>")


def test_simple_type_list_no_restriction() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType>'
        '<xs:list itemType="xs:int"/></xs:simpleType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<v>1 2 3</v>")


def test_restriction_nested_simpletype() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType><xs:restriction>'
        '<xs:simpleType><xs:restriction base="xs:int"/></xs:simpleType>'
        '<xs:maxInclusive value="9"/>'
        "</xs:restriction></xs:simpleType></xs:element></xs:schema>"
    )
    assert xsd_ok(schema, "<v>5</v>")
    assert not xsd_ok(schema, "<v>50</v>")


def test_restriction_with_foreign_facet_child() -> None:
    schema = (
        f'<xs:schema {_XS} xmlns:x="urn:x"><xs:element name="v"><xs:simpleType>'
        '<xs:restriction base="xs:string"><x:note>ignored</x:note>'
        '<xs:minLength value="2"/></xs:restriction></xs:simpleType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<v>ab</v>")
    assert not xsd_ok(schema, "<v>a</v>")


def test_named_simpletype_attribute() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:simpleType name="ranged"><xs:restriction base="xs:int"><xs:maxInclusive value="5"/>'
        "</xs:restriction></xs:simpleType>"
        '<xs:element name="r"><xs:complexType>'
        '<xs:attribute name="a" type="ranged"/></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, '<r a="3"/>')
    assert not xsd_ok(schema, '<r a="9"/>')


def test_inline_simpletype_attribute() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
        '<xs:attribute name="a"><xs:simpleType><xs:restriction base="xs:int">'
        '<xs:maxInclusive value="5"/></xs:restriction></xs:simpleType></xs:attribute>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert xsd_ok(schema, '<r a="3"/>')
    assert not xsd_ok(schema, '<r a="9"/>')


def test_simple_content_restriction() -> None:
    schema = (
        f'<xs:schema {_XS}>{_content_of("whole", "xs:int")}<xs:element name="r"><xs:complexType><xs:simpleContent>'
        '<xs:restriction base="whole"/></xs:simpleContent></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<r>42</r>")
    assert not xsd_ok(schema, "<r>x</r>")


def test_instance_with_foreign_prefixed_attribute() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r" nillable="true"><xs:complexType>'
        '<xs:attribute name="a" type="xs:string"/></xs:complexType></xs:element></xs:schema>'
    )
    xml = '<r xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" a="v" xsi:nil="true"/>'
    assert xsd_ok(schema, xml)


_XSI: Final[str] = 'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
_SIMPLE_ROUTES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        f'<xs:schema {_XS}><xs:element name="v" type="xs:int" nillable="true"/></xs:schema>',
        "<v{attrs}>5</v>",
        id="builtin",
    ),
    pytest.param(
        f'<xs:schema {_XS}><xs:simpleType name="n"><xs:restriction base="xs:int"/></xs:simpleType>'
        '<xs:element name="v" type="n" nillable="true"/></xs:schema>',
        "<v{attrs}>5</v>",
        id="named",
    ),
    pytest.param(
        f'<xs:schema {_XS}><xs:element name="v" nillable="true"><xs:simpleType><xs:restriction base="xs:int"/>'
        "</xs:simpleType></xs:element></xs:schema>",
        "<v{attrs}>5</v>",
        id="inline",
    ),
    pytest.param(
        f'<xs:schema {_XS}><xs:element name="w"><xs:complexType><xs:sequence>'
        '<xs:element name="g" type="xs:int" nillable="true"/></xs:sequence></xs:complexType></xs:element></xs:schema>',
        "<w><g{attrs}>5</g></w>",
        id="local",
    ),
    pytest.param(
        f'<xs:schema {_XS}><xs:element name="g" type="xs:int" nillable="true"/><xs:element name="w"><xs:complexType>'
        '<xs:sequence><xs:element ref="g"/></xs:sequence></xs:complexType></xs:element></xs:schema>',
        "<w><g{attrs}>5</g></w>",
        id="ref",
    ),
]
_SIMPLE_REJECTED_ATTRS: Final[list[pytest.ParameterSet]] = [
    pytest.param(' a="1"', id="undeclared"),
    pytest.param(f' {_XSI} xsi:foo="1"', id="xsi-other-local-name"),
    pytest.param(' xmlns:x="urn:x" x:nil="false"', id="other-namespace-nil"),
    pytest.param(' xml:lang="en"', id="xml-namespace"),
]
_SIMPLE_ALLOWED_ATTRS: Final[list[pytest.ParameterSet]] = [
    pytest.param(' xmlns:x="urn:x"', id="namespace-declaration"),
    pytest.param(' xmlns=""', id="default-namespace-declaration"),
    pytest.param(f' {_XSI} xsi:nil="false"', id="xsi-nil"),
    pytest.param(f' {_XSI} xsi:schemaLocation="urn:x a.xsd"', id="xsi-schemaLocation"),
    pytest.param(f' {_XSI} xsi:noNamespaceSchemaLocation="a.xsd"', id="xsi-noNamespaceSchemaLocation"),
    pytest.param(' xmlns:i="http://www.w3.org/2001/XMLSchema-instance" i:nil="false"', id="xsi-under-other-prefix"),
]


@pytest.mark.parametrize(("schema", "template"), _SIMPLE_ROUTES)
@pytest.mark.parametrize("attrs", _SIMPLE_REJECTED_ATTRS)
def test_simple_typed_element_rejects_attribute(schema: str, template: str, attrs: str) -> None:
    errors = XMLSchema(schema).validate(parse_xml(template.format(attrs=attrs))).errors
    assert [error.message for error in errors] == ["simple-typed element must not have attributes"]


@pytest.mark.parametrize(("schema", "template"), _SIMPLE_ROUTES)
@pytest.mark.parametrize("attrs", _SIMPLE_ALLOWED_ATTRS)
def test_simple_typed_element_keeps_allowed_attributes(schema: str, template: str, attrs: str) -> None:
    assert xsd_ok(schema, template.format(attrs=attrs))


def test_extension_without_own_particle() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:complexType name="base"><xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence>'
        "</xs:complexType>"
        '<xs:element name="r"><xs:complexType><xs:complexContent>'
        '<xs:extension base="base"><xs:attribute name="k" type="xs:string"/></xs:extension>'
        "</xs:complexContent></xs:complexType></xs:element></xs:schema>"
    )
    assert xsd_ok(schema, '<r k="v"><a>x</a></r>')


def _extension_chain(middle: str) -> str:
    return (
        f"<xs:schema {_XS}>"
        '<xs:complexType name="base"><xs:sequence><xs:element name="a" type="xs:int"/></xs:sequence></xs:complexType>'
        f'<xs:complexType name="middle"><xs:complexContent>{middle}</xs:complexContent></xs:complexType>'
        '<xs:complexType name="derived"><xs:complexContent><xs:extension base="middle">'
        '<xs:sequence><xs:element name="c" type="xs:int"/></xs:sequence>'
        "</xs:extension></xs:complexContent></xs:complexType>"
        '<xs:element name="r" type="derived"/></xs:schema>'
    )


_EXTENDED_TWICE: Final[str] = _extension_chain(
    '<xs:extension base="base"><xs:sequence><xs:element name="b" type="xs:int"/></xs:sequence></xs:extension>'
)
_EXTENDED_OVER_BARE_STEP: Final[str] = _extension_chain('<xs:extension base="base"/>')
_EXTENDED_OVER_RESTRICTION: Final[str] = _extension_chain(
    '<xs:restriction base="base"><xs:sequence><xs:element name="b" type="xs:int"/></xs:sequence></xs:restriction>'
)


@pytest.mark.parametrize(
    ("schema", "xml", "valid"),
    [
        pytest.param(_EXTENDED_TWICE, "<r><a>1</a><b>2</b><c>3</c></r>", True, id="twice-whole-chain"),
        pytest.param(_EXTENDED_TWICE, "<r><b>2</b><c>3</c></r>", False, id="twice-root-content-missing"),
        pytest.param(_EXTENDED_TWICE, "<r><a>1</a><c>3</c></r>", False, id="twice-middle-content-missing"),
        pytest.param(_EXTENDED_TWICE, "<r><b>2</b><a>1</a><c>3</c></r>", False, id="twice-out-of-order"),
        pytest.param(_EXTENDED_TWICE, "<r><a>x</a><b>2</b><c>3</c></r>", False, id="twice-root-content-typed"),
        pytest.param(_EXTENDED_OVER_BARE_STEP, "<r><a>1</a><c>3</c></r>", True, id="bare-step-whole-chain"),
        pytest.param(_EXTENDED_OVER_BARE_STEP, "<r><c>3</c></r>", False, id="bare-step-root-content-missing"),
        pytest.param(_EXTENDED_OVER_RESTRICTION, "<r><b>2</b><c>3</c></r>", True, id="restriction-replaces-its-base"),
        pytest.param(_EXTENDED_OVER_RESTRICTION, "<r><a>1</a><b>2</b><c>3</c></r>", False, id="restriction-ends-chain"),
    ],
)
def test_extension_chain_keeps_every_base(
    schema: str,
    xml: str,
    valid: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize value
    assert xsd_ok(schema, xml) is valid


@pytest.mark.parametrize(
    ("xml", "valid"),
    [
        pytest.param("<r><a/><b/><c/></r>", True, id="sequence-group-after-base"),
        pytest.param("<r><a/><b/></r>", False, id="sequence-group-missing"),
    ],
)
def test_sequence_group_extends_base_with_content(
    xml: str,
    valid: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize value
    sequence_group: str = '<xs:group name="s"><xs:sequence><xs:element name="c"/></xs:sequence></xs:group>'
    schema = (
        f"<xs:schema {_XS}>{_SEQUENCE_BASE}{sequence_group}"
        '<xs:complexType name="middle"><xs:complexContent><xs:extension base="base"><xs:group ref="s"/>'
        "</xs:extension></xs:complexContent></xs:complexType>"
        '<xs:element name="r" type="middle"/></xs:schema>'
    )
    assert xsd_ok(schema, xml) is valid


def test_simple_typed_element_with_child() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="xs:int"/></xs:schema>'
    assert not xsd_ok(schema, "<v><child/></v>")


_INLINE_STRING: Final[str] = (
    '<xs:simpleType><xs:restriction base="xs:string"><xs:pattern value="[a-z]+"/></xs:restriction></xs:simpleType>'
)


@pytest.mark.parametrize(
    ("schema", "document"),
    [
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="v">{_INLINE_STRING}</xs:element></xs:schema>',
            "<v>bob<child>x</child></v>",
            id="root",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
            f'<xs:element name="v">{_INLINE_STRING}</xs:element>'
            "</xs:sequence></xs:complexType></xs:element></xs:schema>",
            "<r><v>bob<child>x</child></v></r>",
            id="sequence-particle",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="v">{_INLINE_STRING}</xs:element>'
            '<xs:element name="r"><xs:complexType><xs:sequence><xs:element ref="v"/></xs:sequence>'
            "</xs:complexType></xs:element></xs:schema>",
            "<r><v>bob<child>x</child></v></r>",
            id="ref",
        ),
    ],
)
def test_inline_simple_typed_element_with_child(schema: str, document: str) -> None:
    result = check(schema, document)
    assert [(error.type, error.message) for error in result.errors] == [
        ("structure", "simple-typed element must not contain child elements"),
    ]


def test_inline_simple_typed_element_keeps_comment_child() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v">{_INLINE_STRING}</xs:element></xs:schema>'
    assert xsd_ok(schema, "<v>bob<!--note--></v>")


def test_occurs_multi_digit_and_bounds() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="a" type="xs:string" minOccurs="2" maxOccurs="3"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert xsd_ok(schema, "<r><a>1</a><a>2</a></r>")
    assert not xsd_ok(schema, "<r><a>1</a></r>")
    assert not xsd_ok(schema, "<r><a>1</a><a>2</a><a>3</a><a>4</a></r>")


@pytest.mark.parametrize("method", [pytest.param("validate", id="report"), pytest.param("is_valid", id="verdict")])
def test_validate_rejects_non_node(*, method: str) -> None:
    validate = getattr(XMLSchema(f'<xs:schema {_XS}><xs:element name="v" type="xs:int"/></xs:schema>'), method)
    with pytest.raises(TypeError):
        validate("not a node")


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("café", id="two-byte"),
        pytest.param("中文", id="three-byte"),
        pytest.param("𝔸bc", id="four-byte"),  # ruff:ignore[ambiguous-unicode-character-string]  # sample text
    ],
)
def test_error_path_non_ascii_names(name: str) -> None:
    schema = f'<xs:schema {_XS}><xs:element name="{name}" type="xs:int"/></xs:schema>'
    result = XMLSchema(schema).validate(parse_xml(f"<{name}>bad</{name}>"))
    assert not result.valid
    assert result.errors[0].path == f"/{name}"


@pytest.mark.parametrize(
    ("document", "valid"),
    [
        pytest.param("<g31>x</g31>", True, id="found-after-collision"),
        pytest.param("<missing>x</missing>", False, id="absent"),
    ],
)
def test_many_global_elements_growth(document: str, *, valid: bool) -> None:
    globals_ = "".join(f'<xs:element name="g{number}" type="xs:string"/>' for number in (*range(11), 31))
    schema = f"<xs:schema {_XS}>{globals_}</xs:schema>"
    assert xsd_ok(schema, document) is valid


def test_instance_comment_before_root() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="r" type="xs:string"/></xs:schema>'
    assert xsd_ok(schema, "<!-- lead --><r>x</r>")


@pytest.mark.parametrize(
    ("type_name", "value", "ok"),
    [
        pytest.param("xs:NMTOKEN", "", False, id="nmtoken-empty"),
        pytest.param("xs:NCName", "1abc", False, id="ncname-bad-start"),
        pytest.param("xs:NCName", ":root", False, id="ncname-colon-start"),
        pytest.param("xs:Name", "a b", False, id="name-bad-middle"),
        pytest.param("xs:decimal", "12.50", True, id="decimal-both-parts"),
        pytest.param("xs:double", "1.5e3", True, id="double-frac-and-exp"),
        pytest.param("xs:time", "12:60:00", False, id="time-bad-minute"),
        pytest.param("xs:duration", "P", False, id="duration-nothing"),
        pytest.param("xs:language", "1", False, id="language-digit-start"),
        pytest.param("xs:language", "~", False, id="language-punctuation-start"),
        pytest.param("xs:hexBinary", "0", False, id="hex-single"),
        pytest.param("xs:base64Binary", "$$$$", False, id="base64-bad-char"),
    ],
)
def test_datatype_boundary_edges(
    type_name: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # a pytest parametrize value, not a boolean-trap call site
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert xsd_ok(schema, f"<v>{value}</v>") is ok


_ANY_ATTRIBUTES: Final[str] = (
    f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence><xs:element name="v">'
    '<xs:complexType><xs:simpleContent><xs:extension base="xs:string"><xs:anyAttribute processContents="skip"/>'
    "</xs:extension></xs:simpleContent></xs:complexType></xs:element></xs:sequence></xs:complexType></xs:element>"
    "</xs:schema>"
)


def test_xmlns_attribute_of_a_moved_html_element_declares_nothing() -> None:
    # the HTML parser fixed the namespaces of the element it made, so its xmlns attribute binds nothing in the XML tree
    # it moved into, and the element's name stays in no namespace there
    instance = parse_xml("<r/>")
    moved = parse('<v xmlns="urn:v">y</v>').select_one("v")
    assert instance.root is not None
    assert moved is not None
    instance.root.append(moved)
    assert XMLSchema(_ANY_ATTRIBUTES).is_valid(instance)


def test_xmlns_attribute_of_a_built_element_declares_outside_an_xml_tree() -> None:
    # only in an XML tree does the mark on a built element mean anything; here its xmlns binds as it always has
    schema = f'<xs:schema {_XS} targetNamespace="urn:v"><xs:element name="v" type="xs:string"/></xs:schema>'
    assert XMLSchema(schema).is_valid(Element("v", {"xmlns": "urn:v"}, children=[Text("y")]))


@pytest.mark.parametrize("type_name", ["xs:Name", "xs:NCName", "xs:QName"])
@pytest.mark.parametrize(
    ("codepoint", "expected"),
    [
        pytest.param(0x80, False, id="below-first-range"),
        pytest.param(0xC0, True, id="first-range"),
        pytest.param(0x37E, False, id="greek-question-mark"),
        pytest.param(0x37F, True, id="after-greek-gap"),
        pytest.param(0xFDCF, True, id="before-noncharacter-gap"),
        pytest.param(0xFDD0, False, id="noncharacter-gap"),
        pytest.param(0xEFFFF, True, id="last-supplementary-name"),
        pytest.param(0xF0000, False, id="above-last-range"),
    ],
)
def test_datatype_name_start_ranges(*, type_name: str, codepoint: int, expected: bool) -> None:
    assert XMLSchema(typed(type_name)).is_valid(parse_xml(f"<v>{chr(codepoint)}</v>")) is expected


@pytest.mark.parametrize("type_name", ["xs:Name", "xs:NCName", "xs:NMTOKEN", "xs:QName"])
@pytest.mark.parametrize(
    ("codepoint", "expected"),
    [
        pytest.param(0xB7, True, id="middle-dot"),
        pytest.param(0x300, True, id="combining-mark"),
        pytest.param(0x203F, True, id="connector-punctuation"),
        pytest.param(0x37E, False, id="greek-question-mark"),
        pytest.param(0xF0000, False, id="above-last-range"),
    ],
)
def test_datatype_name_char_ranges(*, type_name: str, codepoint: int, expected: bool) -> None:
    assert XMLSchema(typed(type_name)).is_valid(parse_xml(f"<v>a{chr(codepoint)}</v>")) is expected


@pytest.mark.parametrize(
    ("type_name", "value"),
    [
        pytest.param("xs:int", "café", id="int-two-byte-value"),
        pytest.param("xs:int", "中文", id="int-three-byte-value"),
        pytest.param("xs:int", "𝔸", id="int-four-byte-value"),  # ruff:ignore[ambiguous-unicode-character-string]  # non-Latin sample text is the input under test
    ],
)
def test_datatype_error_message_non_ascii_value(type_name: str, value: str) -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    result = XMLSchema(schema).validate(parse_xml(f"<v>{value}</v>"))
    assert not result.valid
    assert value in result.errors[0].message


@pytest.mark.parametrize(
    ("pattern", "value", "ok"),
    [
        pytest.param(r"x\r", "x", False, id="carriage-return-escape-compiled"),
        pytest.param(r"[(-\)]+", "()", True, id="class-range-escaped-hi"),
        pytest.param("(x)?y", "y", True, id="optional-group"),
    ],
)
def test_regex_more(
    pattern: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # a pytest parametrize value, not a boolean-trap call site
    assert pattern_ok(pattern, value) is ok


@pytest.mark.parametrize(
    ("type_name", "value", "ok"),
    [
        pytest.param("xs:double", "-1.5", True, id="double-neg-sign"),
        pytest.param("xs:double", "1.5e-3", True, id="double-signed-exp"),
        pytest.param("xs:date", "2020-06-15-05:00", True, id="date-neg-tz"),
        pytest.param("xs:dateTime", "2020-06-15T12:00:00-05:00", True, id="dateTime-neg-tz"),
        pytest.param("xs:duration", "P1DT2H", True, id="duration-day-and-time"),
    ],
)
def test_datatype_sign_and_tz(
    type_name: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # a pytest parametrize value, not a boolean-trap call site
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert xsd_ok(schema, f"<v>{value}</v>") is ok


@pytest.mark.parametrize(
    ("type_name", "value"),
    [
        pytest.param("xs:date", "2020-06-15Q", id="date-bad-tz-char"),
        pytest.param("xs:date", "202-06-15", id="date-short-year"),
        pytest.param("xs:duration", "1Y", id="duration-no-p"),
        pytest.param("xs:duration", "PT.5S", id="duration-fraction-no-integer-digit"),
        pytest.param("xs:duration", "PT1.S", id="duration-fraction-no-fraction-digit"),
        pytest.param("xs:duration", "PT1.5", id="duration-fraction-no-unit"),
        pytest.param("xs:duration", "PT1,5S", id="duration-fraction-comma"),
        pytest.param("xs:duration", "PT1.5.5S", id="duration-fraction-two-points"),
        pytest.param("xs:duration", "P1.5S", id="duration-fraction-seconds-outside-t"),
        pytest.param("xs:duration", "P1.5Y", id="duration-fraction-on-year"),
        pytest.param("xs:duration", "P1.5D", id="duration-fraction-on-day"),
        pytest.param("xs:duration", "PT1.5M", id="duration-fraction-on-minute"),
        pytest.param("xs:duration", "PT1.5H", id="duration-fraction-on-hour"),
        pytest.param("xs:duration", "P1", id="duration-no-unit"),
        pytest.param("xs:language", "en-verylongsub", id="language-long-subtag"),
    ],
)
def test_datatype_more_invalid(type_name: str, value: str) -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert not xsd_ok(schema, f"<v>{value}</v>")


@pytest.mark.parametrize(
    "definition",
    [
        pytest.param('<xs:group name="g"></xs:group>', id="empty"),
        pytest.param(
            '<xs:group name="g"><xs:annotation><xs:documentation>doc</xs:documentation></xs:annotation></xs:group>',
            id="annotation-only",
        ),
        pytest.param(
            '<xs:redefine schemaLocation="o.xsd"><xs:group name="g"><xs:annotation/></xs:group></xs:redefine>',
            id="redefine",
        ),
    ],
)
def test_xsd_named_group_without_model_group_raises(definition: str) -> None:
    # Structures 3.7.2 and the schema for schemas: a named group holds one xs:all, xs:choice or xs:sequence
    schema = (
        f'<xs:schema {_XS}>{definition}<xs:complexType name="t"><xs:group ref="g"/></xs:complexType>'
        '<xs:element name="r" type="t"/></xs:schema>'
    )
    with pytest.raises(ValueError, match=r"^a named xs:group must hold an xs:all, xs:choice or xs:sequence$"):
        XMLSchema(schema)


@pytest.mark.parametrize("kind", ["complexContent", "simpleContent"])
@pytest.mark.parametrize(
    "content",
    [
        pytest.param("<xs:{kind}/>", id="empty"),
        pytest.param("<xs:{kind}><xs:annotation/></xs:{kind}>", id="annotation-only"),
        pytest.param("<xs:{kind}><xs:sequence/></xs:{kind}>", id="model-group-only"),
    ],
)
def test_xsd_content_requires_a_derivation(kind: str, content: str) -> None:
    # the schema for schemas gives both the content (annotation?, (restriction | extension))
    ctype = f"<xs:complexType>{content.format(kind=kind)}</xs:complexType>"
    with pytest.raises(ValueError, match=f"xs:{kind} requires an xs:extension or xs:restriction child"):
        XMLSchema(f'<xs:schema {_XS}><xs:element name="r">{ctype}</xs:element></xs:schema>')


@pytest.mark.parametrize("kind", ["complexContent", "simpleContent"])
@pytest.mark.parametrize(
    "annotation",
    [
        pytest.param("<xs:documentation>Example: <xs:{kind}/></xs:documentation>", id="documentation-text"),
        pytest.param(
            '<xs:appinfo><xs:complexType name="t"><xs:{kind}/></xs:complexType></xs:appinfo>', id="appinfo-named-type"
        ),
        pytest.param(
            '<xs:appinfo><xs:element name="e"><xs:complexType><xs:{kind}><xs:annotation/>'
            "</xs:{kind}></xs:complexType></xs:element></xs:appinfo>",
            id="appinfo-anonymous-type",
        ),
        pytest.param(
            '<xs:appinfo><xs:complexType name="t"><xs:{kind}><xs:extension/></xs:{kind}></xs:complexType></xs:appinfo>',
            id="appinfo-extension-without-base",
        ),
    ],
)
@pytest.mark.parametrize(
    "definition",
    [
        pytest.param("", id="no-named-definition"),
        pytest.param('<xs:complexType name="named"/>', id="beside-a-named-type"),
    ],
)
def test_xsd_content_in_annotation_content_is_not_checked(kind: str, annotation: str, definition: str) -> None:
    # appinfo and documentation hold any content, so a fragment there is no schema component; a named definition makes
    # the expansion check visit every complex type, those in annotation content too
    schema = (
        f"<xs:schema {_XS}><xs:annotation>{annotation.format(kind=kind)}</xs:annotation>{definition}"
        '<xs:element name="r"/></xs:schema>'
    )
    assert check(schema, "<r/>").valid


def test_xsd_choice_and_all_with_whitespace() -> None:
    choice = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:choice>\n'
        '  <xs:element name="a" type="xs:string"/>\n'
        '  <xs:element name="b" type="xs:string"/>\n'
        "</xs:choice></xs:complexType></xs:element></xs:schema>"
    )
    assert xsd_ok(choice, "<r><a>x</a></r>")
    grouped = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:all>\n'
        '  <xs:element name="x" type="xs:string"/>\n'
        "</xs:all></xs:complexType></xs:element></xs:schema>"
    )
    assert xsd_ok(grouped, "<r><x>1</x></r>")


def test_xsd_restriction_with_whitespace_facets() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType>\n'
        '  <xs:restriction base="xs:string">\n'
        '    <xs:minLength value="2"/>\n'
        "  </xs:restriction>\n"
        "</xs:simpleType></xs:element></xs:schema>"
    )
    assert not xsd_ok(schema, "<v>a</v>")


def test_xsd_nullable_repeated_particle() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
        '<xs:sequence minOccurs="0" maxOccurs="unbounded">'
        '<xs:element name="a" type="xs:string" minOccurs="0"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert xsd_ok(schema, "<r><a>1</a></r>")
    assert xsd_ok(schema, "<r/>")


def test_language_bad_separator() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="xs:language"/></xs:schema>'
    assert not xsd_ok(schema, "<v>en_us</v>")


def test_regex_star_loop_revisit() -> None:
    assert pattern_ok("(ab)*", "ababab")
    assert pattern_ok("(a*)*", "aaaa")  # nested stars converge two epsilon paths onto one state


@pytest.mark.parametrize(
    ("type_name", "value", "ok"),
    [
        pytest.param("xs:integer", "+5", True, id="integer-plus"),
        pytest.param("xs:decimal", "+1.5", True, id="decimal-plus"),
        pytest.param("xs:decimal", "12x", False, id="decimal-trailing"),
        pytest.param("xs:decimal", ".", False, id="decimal-just-dot"),
        pytest.param("xs:double", "+2", True, id="double-plus"),
        pytest.param("xs:double", "1E5", True, id="double-cap-e"),
        pytest.param("xs:double", "1e+5", True, id="double-exp-plus"),
        pytest.param("xs:date", "2020-00-15", False, id="date-month-zero"),
        pytest.param("xs:date", "2020x06-15", False, id="date-year-sep"),
        pytest.param("xs:date", "2020-06x15", False, id="date-day-sep"),
        pytest.param("xs:date", "2020-06", False, id="date-truncated"),
        pytest.param("xs:date", "2020-06-15+05x30", False, id="date-tz-colon"),
        pytest.param("xs:time", "12x00:00", False, id="time-sep1"),
        pytest.param("xs:time", "12:00x00", False, id="time-sep2"),
        pytest.param("xs:dateTime", "2020-06-15", False, id="dateTime-no-time"),
        pytest.param("xs:dateTime", "2020-06-15T99:00:00", False, id="dateTime-bad-time"),
        pytest.param("xs:dateTime", "2020-06-15T12:00:00+9", False, id="dateTime-bad-tz"),
        pytest.param("xs:duration", "-P1Y", True, id="duration-negative"),
        pytest.param("xs:duration", "PY", False, id="duration-no-digits"),
        pytest.param("xs:hexBinary", "0g", False, id="hex-past-f"),
        pytest.param("xs:base64Binary", "ab+/", True, id="base64-plus-slash"),
        pytest.param("xs:base64Binary", "AB=C", False, id="base64-char-after-pad"),
    ],
)
def test_datatype_condition_boundaries(
    type_name: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize value
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert xsd_ok(schema, f"<v>{value}</v>") is ok


def test_ncname_char_past_z() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="xs:NCName"/></xs:schema>'
    assert not xsd_ok(schema, "<v>a{b</v>")


@pytest.mark.parametrize(
    ("facets", "base", "value", "ok"),
    [
        pytest.param('<xs:whiteSpace value="replace"/>', "xs:string", "a\tb", True, id="whitespace-replace"),
        pytest.param('<xs:whiteSpace value="preserve"/>', "xs:string", "a b", True, id="whitespace-preserve"),
        pytest.param('<xs:maxLength value="4"/>', "xs:string", "ab", True, id="maxLength-pass"),
        pytest.param('<xs:minExclusive value="0"/>', "xs:int", "5", True, id="minExclusive-pass"),
        pytest.param('<xs:maxExclusive value="10"/>', "xs:int", "5", True, id="maxExclusive-pass"),
        pytest.param('<xs:totalDigits value="4"/>', "xs:decimal", "-1.2", True, id="totalDigits-signed-pass"),
        pytest.param('<xs:fractionDigits value="2"/>', "xs:decimal", "-1.2", True, id="fractionDigits-signed"),
        pytest.param('<xs:whatever value="x"/>', "xs:string", "anything", True, id="unknown-facet-ignored"),
    ],
)
def test_facet_condition_boundaries(
    facets: str,
    base: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize
    assert xsd_ok(edge_restricted(facets, base), f"<v>{value}</v>") is ok


@pytest.mark.parametrize(
    ("type_name", "value", "ok"),
    [
        pytest.param("xs:boolean", "false", True, id="boolean-false"),
        pytest.param("xs:boolean", "1", True, id="boolean-one"),
        pytest.param("xs:NCName", "", False, id="ncname-empty"),
        pytest.param("xs:Name", "", False, id="name-empty"),
        pytest.param("xs:Name", "a:b", True, id="name-with-colon"),
        pytest.param("xs:QName", "1a:b", False, id="qname-bad-prefix"),
        pytest.param("xs:QName", "a:1b", False, id="qname-bad-local"),
        pytest.param("xs:integer", "-0", True, id="integer-neg-zero"),
    ],
)
def test_datatype_name_boundaries(
    type_name: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize value
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert xsd_ok(schema, f"<v>{value}</v>") is ok


@pytest.mark.parametrize(
    ("pattern", "value", "ok"),
    [
        pytest.param("[a-]", "-", True, id="dash-before-close"),
        pytest.param(r"a\\", "a", False, id="backslash-at-end"),
        pytest.param("a{2}", "aa", True, id="bound-exact-close"),
        pytest.param("a{2,3}", "aaa", True, id="bound-comma-upper"),
        pytest.param("a{2,}", "aaaa", True, id="bound-comma-open"),
        pytest.param(r"[\d]+", "12", True, id="class-digit-builtin"),
        pytest.param(r"[\w]+", "ab$1", True, id="class-word-builtin"),
        pytest.param(r"[\s]+", " \t", True, id="class-space-builtin"),
        pytest.param(r"[\D]+", "abc", True, id="class-not-digit-builtin"),
        pytest.param(r"[\S]+", "abc", True, id="class-not-space-builtin"),
        pytest.param(r"\w+", "a-b", False, id="word-excludes-dash"),
    ],
)
def test_regex_parser_boundaries(
    pattern: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize value
    assert pattern_ok(pattern, value) is ok


@pytest.mark.parametrize(
    ("type_name", "value"),
    [
        pytest.param("xs:decimal", "", id="decimal-empty"),
        pytest.param("xs:double", "", id="double-empty"),
        pytest.param("xs:double", "12x", id="double-trailing"),
        pytest.param("xs:date", "", id="date-empty"),
        pytest.param("xs:date", "abcd-06-15", id="date-nondigit-year"),
        pytest.param("xs:dateTime", "", id="dateTime-empty"),
        pytest.param("xs:time", "12:00:99", id="time-second-high"),
        pytest.param("xs:duration", "", id="duration-empty"),
        pytest.param("xs:duration", "X", id="duration-no-p-char"),
        pytest.param("xs:integer", "", id="integer-empty"),
        pytest.param("xs:hexBinary", "xy", id="hex-nonhex"),
    ],
)
def test_datatype_empty_and_garbage(type_name: str, value: str) -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert not xsd_ok(schema, f"<v>{value}</v>")


@pytest.mark.parametrize(
    ("type_name", "value"),
    [
        pytest.param("xs:unsignedLong", "5", id="unsignedLong-ok"),
        pytest.param("xs:unsignedInt", "5", id="unsignedInt-ok"),
        pytest.param("xs:unsignedShort", "5", id="unsignedShort-ok"),
        pytest.param("xs:unsignedByte", "5", id="unsignedByte-ok"),
        pytest.param("xs:nonPositiveInteger", "-3", id="nonPositive-ok"),
        pytest.param("xs:negativeInteger", "-3", id="negative-ok"),
        pytest.param("xs:hexBinary", "abcdef", id="hex-lower"),
        pytest.param("xs:hexBinary", "ABCDEF", id="hex-upper"),
    ],
)
def test_datatype_all_subtypes_valid(type_name: str, value: str) -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert xsd_ok(schema, f"<v>{value}</v>")


@pytest.mark.parametrize(
    ("pattern", "value", "ok"),
    [
        pytest.param(r"a\d", "a5", True, id="atom-escape-not-end"),
        pytest.param(r"[\s]x", " x", True, id="class-space-then"),
        pytest.param(r"[\D]", "5", False, id="class-not-digit-vs-digit"),
        pytest.param(r"[\W]", "a", False, id="class-not-word-vs-word"),
        pytest.param(r"[\S]", " ", False, id="class-not-space-vs-space"),
    ],
)
def test_regex_more_boundaries(
    pattern: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize value
    assert pattern_ok(pattern, value) is ok


def test_cdata_and_char_ref_whitespace() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="xs:int"/></xs:schema>'
    assert xsd_ok(schema, "<v><![CDATA[42]]></v>")  # CDATA character-data child
    assert xsd_ok(schema, "<v>&#xD;42&#xA;</v>")  # carriage return + newline whitespace around the value


def test_non_xml_three_char_prefix() -> None:
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:y" xmlns="urn:y" elementFormDefault="qualified">'
        '<xs:element name="r" type="xs:string"/></xs:schema>'
    )
    assert xsd_ok(schema, '<abc:r xmlns:abc="urn:y">x</abc:r>')
    assert not xsd_ok(schema, '<abc:r xmlns:abc="urn:other">x</abc:r>')  # prefix bound to the wrong namespace


def test_large_text_value_arena_block() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="xs:string"/></xs:schema>'
    assert xsd_ok(schema, f"<v>{'a' * 5000}</v>")  # forces a single arena allocation past the 4 kB block size


def test_complex_content_restriction() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:complexType name="base"><xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence>'
        "</xs:complexType>"
        '<xs:element name="r"><xs:complexType><xs:complexContent>'
        '<xs:restriction base="base"><xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence>'
        "</xs:restriction></xs:complexContent></xs:complexType></xs:element></xs:schema>"
    )
    assert xsd_ok(schema, "<r><a>x</a></r>")


def test_attribute_form_default_qualified() -> None:
    schema = (
        f'<xs:schema {_XS} attributeFormDefault="qualified"><xs:element name="r"><xs:complexType>'
        '<xs:attribute name="id" type="xs:string"/></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, '<r id="1"/>')


@pytest.mark.parametrize("notation", ['<xs:notation name="jpeg" public="image/jpeg"/>', '<xs:notation public="x"/>'])
def test_global_notation_is_ignored(notation: str) -> None:
    schema = f'<xs:schema {_XS}>{notation}<xs:element name="r" type="xs:string"/></xs:schema>'
    assert xsd_ok(schema, "<r>x</r>")


def _notations(declared: str, enumerated: str, target: str = "") -> str:
    return (
        f"<xs:schema {_XS} {target}>{declared}<xs:simpleType name='d'><xs:restriction base='xs:NOTATION'>"
        f"<xs:enumeration value='{enumerated}'/></xs:restriction></xs:simpleType><xs:element name='r'>"
        "<xs:complexType><xs:attribute name='a' type='xs:NOTATION'/></xs:complexType></xs:element>"
        "<xs:element name='v' type='xs:NOTATION'/></xs:schema>"
    )


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(_notations("", "jpeg"), id="none-declared"),
        pytest.param(_notations("<xs:notation name='png' public='png'/>", "jpeg"), id="another-declared"),
        pytest.param(
            _notations("<xs:notation name='jpeg' public='jpeg'/>", "jpeg", "targetNamespace='urn:t'"),
            id="declared-in-the-target-namespace",
        ),
        pytest.param(
            _notations("<xs:notation name='jpeg' public='jpeg'/>", "q:jpeg", "xmlns:q='urn:q'"), id="other-namespace"
        ),
    ],
)
def test_notation_enumeration_naming_no_declared_notation_is_refused(schema: str) -> None:
    # Datatypes 3.2.19: "The value space of NOTATION is the set of QNames of notations declared in the current schema"
    message = r"^simple type 'd' gives enumeration the value '(q:)?jpeg', which its base type does not allow$"
    with pytest.raises(ValueError, match=message):
        XMLSchema(schema)


def test_fixed_value_naming_no_declared_notation_is_refused() -> None:
    schema = f"<xs:schema {_XS}><xs:element name='v' type='xs:NOTATION' fixed='png'/></xs:schema>"
    with pytest.raises(ValueError, match=r"^element 'v' has a fixed value its type does not allow$"):
        XMLSchema(schema)


@pytest.mark.parametrize(
    ("document", "valid"),
    [
        pytest.param("<r a='jpeg'/>", True, id="attribute-declared"),
        pytest.param("<r a='png'/>", False, id="attribute-undeclared"),
        pytest.param("<r xmlns:t='urn:t' a='t:jpeg'/>", False, id="attribute-other-namespace"),
        pytest.param("<r a='t:jpeg'/>", False, id="attribute-unbound-prefix"),
        pytest.param("<v>jpeg</v>", True, id="element-declared"),
        pytest.param("<v>png</v>", False, id="element-undeclared"),
    ],
)
def test_notation_value_names_a_declared_notation(document: str, *, valid: bool) -> None:
    # Datatypes 3.2.19: "The value space of NOTATION is the set of QNames of notations declared in the current schema"
    schema = XMLSchema(_notations("<xs:notation name='jpeg' public='jpeg'/>", "jpeg"))
    assert schema.is_valid(parse_xml(document)) is valid


def test_notation_value_in_the_target_namespace_names_its_notation() -> None:
    schema = XMLSchema(
        f"<xs:schema {_XS} targetNamespace='urn:t' xmlns:t='urn:t'><xs:notation name='jpeg' public='jpeg'/>"
        "<xs:simpleType name='d'><xs:restriction base='xs:NOTATION'><xs:enumeration value='t:jpeg'/>"
        "</xs:restriction></xs:simpleType><xs:element name='r' type='t:d'/></xs:schema>"
    )
    documents = ("<r xmlns='urn:t' xmlns:p='urn:t'>p:jpeg</r>", "<r xmlns='urn:t'>jpeg</r>")
    assert [schema.is_valid(parse_xml(document)) for document in documents] == [True, True]


def test_empty_attribute_value() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
        '<xs:attribute name="a" type="xs:string"/></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, '<r a=""/>')


def test_self_referential_simple_type_is_refused() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:simpleType name="loop"><xs:restriction base="loop"><xs:minLength value="1"/></xs:restriction>'
        "</xs:simpleType>"
        '<xs:element name="v" type="loop"/></xs:schema>'
    )
    with pytest.raises(ValueError, match="circular simple type derivation through 'loop'"):
        XMLSchema(schema)


def test_no_namespace_facet_child() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType>'
        '<xs:restriction base="xs:string"><note>plain</note>'
        '<xs:minLength value="2"/></xs:restriction></xs:simpleType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<v>ab</v>")
    assert not xsd_ok(schema, "<v>a</v>")


def test_unbound_prefix_is_no_namespace() -> None:
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:y" xmlns="urn:y" elementFormDefault="qualified">'
        '<xs:element name="r" type="xs:string"/></xs:schema>'
    )
    # xyz is checked before abc in resolve_ns, so the prefix compare rejects xyz then matches abc
    assert xsd_ok(schema, '<abc:r xmlns:xyz="urn:z" xmlns:abc="urn:y">x</abc:r>')


def test_schema_with_foreign_no_namespace_child() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><appinfo>note</appinfo>'
        '<xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert xsd_ok(schema, "<r><a>x</a></r>")


def test_schema_with_relaxng_element_in_appinfo() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r" type="xs:string"><xs:annotation><xs:appinfo>'
        '<rng:element xmlns:rng="http://relaxng.org/ns/structure/1.0" name="r"/>'
        "</xs:appinfo></xs:annotation></xs:element></xs:schema>"
    )
    assert xsd_ok(schema, "<r>x</r>")


def test_complex_content_mixed() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:complexType name="base"><xs:sequence><xs:element name="a" type="xs:string" minOccurs="0"/>'
        "</xs:sequence></xs:complexType>"
        '<xs:element name="r"><xs:complexType><xs:complexContent mixed="true">'
        '<xs:extension base="base"/></xs:complexContent></xs:complexType></xs:element></xs:schema>"'.rstrip('"')
    )
    assert xsd_ok(schema, "<r>text <a>x</a> more</r>")


def test_simple_content_restriction_no_base() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:simpleContent>'
        '<xs:extension base="xs:string"/></xs:simpleContent></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<r>anything</r>")


def test_long_numeric_value_for_digit_facet() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType>'
        '<xs:restriction base="xs:decimal"><xs:totalDigits value="5"/></xs:restriction>'
        "</xs:simpleType></xs:element></xs:schema>"
    )
    assert not xsd_ok(schema, f"<v>{'1' * 70}</v>")


@pytest.mark.parametrize(
    ("type_name", "value", "ok"),
    [
        pytest.param("xs:hexBinary", "AF", True, id="hex-upper-af"),
        pytest.param("xs:hexBinary", "FG", False, id="hex-g-past-f"),
        pytest.param("xs:language", "en-a1b2", True, id="language-alnum-subtag"),
    ],
)
def test_more_datatype_ranges(
    type_name: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize value
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert xsd_ok(schema, f"<v>{value}</v>") is ok


def test_regex_dot_excludes_carriage_return() -> None:
    schema = edge_restricted('<xs:pattern value="."/>')
    assert not xsd_ok(schema, "<v>&#xD;</v>")  # . matches any char except newline and carriage return


def test_form_defaults_unqualified_and_mixed_false() -> None:
    schema = (
        f'<xs:schema {_XS} elementFormDefault="unqualified" attributeFormDefault="unqualified">'
        '<xs:element name="r"><xs:complexType mixed="false"><xs:sequence>'
        '<xs:element name="a" type="xs:string"/></xs:sequence>'
        '<xs:attribute name="k" type="xs:string"/></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, '<r k="v"><a>x</a></r>')
    assert not xsd_ok(schema, "<r>text<a>x</a></r>")  # not mixed, so stray text is invalid


def test_base_and_element_type_in_target_namespace_prefix() -> None:
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t" xmlns="urn:t" elementFormDefault="qualified">'
        '<xs:simpleType name="small"><xs:restriction base="xs:int"><xs:maxInclusive value="9"/>'
        "</xs:restriction></xs:simpleType>"
        '<xs:simpleType name="smaller"><xs:restriction base="t:small"><xs:maxInclusive value="5"/>'
        "</xs:restriction></xs:simpleType>"
        '<xs:element name="v" type="t:smaller"/></xs:schema>'
    )
    assert xsd_ok(schema, '<v xmlns="urn:t">3</v>')
    assert not xsd_ok(schema, '<v xmlns="urn:t">7</v>')


def test_instance_attribute_starting_xmlns_but_not_declaration() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
        '<xs:attribute name="xmlnsish" type="xs:string"/></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, '<r xmlnsish="v"/>')


def test_group_with_annotation_before_model() -> None:
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:group name="g"><xs:annotation><xs:documentation>doc</xs:documentation></xs:annotation>'
        '<xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence></xs:group>'
        '<xs:complexType name="t"><xs:group ref="g"/></xs:complexType>'
        '<xs:element name="r" type="t"/></xs:schema>'
    )
    assert xsd_ok(schema, "<r><a>x</a></r>")


@pytest.mark.parametrize(
    ("pattern", "value", "ok"),
    [
        pytest.param("[\\s]", "x", False, id="class-space-vs-nonspace"),
    ],
)
def test_regex_parser_edge_boundaries(
    pattern: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize value
    assert pattern_ok(pattern, value) is ok


def test_schema_with_unnamespaced_sequence_is_not_recognized() -> None:
    # a <sequence> with no namespace is not the XSD content model, so the type has empty content
    schema = (
        f"<xs:schema {_XS}>"
        '<xs:element name="r"><xs:complexType><sequence>'
        '<xs:element name="a" type="xs:string"/></sequence></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<r/>")
    assert not xsd_ok(schema, "<r><a>x</a></r>")


def test_all_with_unnamespaced_element_declares_nothing() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:all>'
        '<element name="a"/></xs:all></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<r/>")
    assert not xsd_ok(schema, "<r><a/></r>")


def test_simple_typed_element_with_text_and_element_child() -> None:
    schema = f'<xs:schema {_XS}><xs:element name="v" type="xs:string"/></xs:schema>'
    assert not xsd_ok(schema, "<v>text<child/>more</v>")


def test_non_mixed_with_whitespace_element_and_comment() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="a" type="xs:string"/></xs:sequence></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<r>\n  <!-- c --><a>x</a>\n</r>")  # whitespace + comment between elements, not mixed


_INLINE_STRING: Final[str] = '<xs:simpleType><xs:restriction base="xs:string"/></xs:simpleType>'


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        pytest.param(
            '<xs:simpleType><xs:restriction><xs:minLength value="2"/></xs:restriction></xs:simpleType>',
            "an xs:restriction of a simple type needs a base attribute or an inline xs:simpleType",
            id="simple-type",
        ),
        pytest.param(
            '<xs:complexType><xs:simpleContent><xs:restriction><xs:minLength value="2"/></xs:restriction>'
            "</xs:simpleContent></xs:complexType>",
            "an xs:restriction of simple or complex content needs a base attribute",
            id="simple-content",
        ),
        pytest.param(
            f"<xs:complexType><xs:simpleContent><xs:restriction>{_INLINE_STRING}</xs:restriction></xs:simpleContent>"
            "</xs:complexType>",
            "an xs:restriction of simple or complex content needs a base attribute",
            id="simple-content-with-an-inline-type",
        ),
        pytest.param(
            '<xs:complexType><xs:complexContent><xs:restriction><xs:sequence><xs:element name="a"/></xs:sequence>'
            "</xs:restriction></xs:complexContent></xs:complexType>",
            "an xs:restriction of simple or complex content needs a base attribute",
            id="complex-content",
        ),
    ],
)
def test_restriction_without_base_is_refused(declaration: str, message: str) -> None:
    # Structures 3.14.6 src-simple-type.2: a simple type's restriction has "either it must have a base [attribute] or
    # a <simpleType> among its [children]"; 3.4.2 gives a simpleContent or complexContent restriction a required base
    with pytest.raises(ValueError, match=f"^{message}$"):
        XMLSchema(f'<xs:schema {_XS}><xs:element name="v">{declaration}</xs:element></xs:schema>')


def test_simple_type_restriction_with_base_and_inline_type_is_refused() -> None:
    # Structures 3.14.6 src-simple-type.2: a base [attribute] or a <simpleType> among its [children], "but not both"
    simple_type = f'<xs:simpleType><xs:restriction base="xs:int">{_INLINE_STRING}</xs:restriction></xs:simpleType>'
    message = r"^an xs:restriction of a simple type takes a base attribute or an inline xs:simpleType, not both$"
    with pytest.raises(ValueError, match=message):
        XMLSchema(f'<xs:schema {_XS}><xs:element name="v">{simple_type}</xs:element></xs:schema>')


@pytest.mark.parametrize(
    "restriction",
    [
        pytest.param('<xs:restriction><xs:minLength value="2"/></xs:restriction>', id="without-base"),
        pytest.param(f'<xs:restriction base="xs:int">{_INLINE_STRING}</xs:restriction>', id="base-and-inline-type"),
    ],
)
def test_restriction_base_in_annotation_content_is_not_checked(restriction: str) -> None:
    schema = (
        f"<xs:schema {_XS}><xs:annotation><xs:appinfo><xs:simpleType>{restriction}</xs:simpleType></xs:appinfo>"
        '</xs:annotation><xs:element name="v" type="xs:string"/></xs:schema>'
    )
    assert xsd_ok(schema, "<v>a</v>")


_COMPLEX_BASE: Final[str] = (
    "an xs:restriction of simple content needs a complex type as its base; only an xs:extension of simple content"
    " takes a simple type"
)


@pytest.mark.parametrize(
    ("base", "inline", "message"),
    [
        pytest.param("xs:int", "", _COMPLEX_BASE, id="built-in"),
        pytest.param("xs:int", _INLINE_STRING, _COMPLEX_BASE, id="built-in-with-an-inline-type"),
        pytest.param("s", "", _COMPLEX_BASE, id="simple-type"),
        pytest.param("xs:anySimpleType", "", _COMPLEX_BASE, id="any-simple-type"),
        pytest.param(
            "xs:anyType",
            "",
            "an xs:restriction of simple content with base xs:anyType needs an inline xs:simpleType",
            id="any-type-without-an-inline-type",
        ),
    ],
)
def test_simple_content_restriction_of_no_complex_type_is_refused(base: str, inline: str, message: str) -> None:
    # Structures 3.4.3 src-ct.2.1: the base is "a complex type definition whose {content type} is a simple type
    # definition", with <restriction> one "whose {content type} is mixed and a particle which is emptiable", and "a
    # simple type definition" "only if the <extension> alternative is also chosen"; 2.2: with a mixed base "there must
    # be a <simpleType> among the [children] of <restriction>"
    content = f'<xs:simpleContent><xs:restriction base="{base}">{inline}</xs:restriction></xs:simpleContent>'
    schema = (
        f'<xs:schema {_XS}>{_restricts("s", "xs:int", "")}<xs:element name="v"><xs:complexType>{content}'
        "</xs:complexType></xs:element></xs:schema>"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        XMLSchema(schema)


@pytest.mark.parametrize(
    "extension",
    [
        pytest.param('<xs:extension base="xs:anyType"/>', id="bare"),
        pytest.param('<xs:extension base="xs:anyType"><xs:attribute name="u"/></xs:extension>', id="with-attribute"),
    ],
)
def test_simple_content_extension_of_any_type_is_refused(extension: str) -> None:
    # Structures 3.4.3 src-ct.2.1: the base is "a complex type definition whose {content type} is a simple type
    # definition" or, "only if the <extension> alternative is also chosen, a simple type definition", and the ur-type
    # has mixed content
    content = f"<xs:simpleContent>{extension}</xs:simpleContent>"
    message = r"^an xs:extension of simple content cannot extend xs:anyType, whose content is not simple$"
    with pytest.raises(ValueError, match=message):
        XMLSchema(
            f'<xs:schema {_XS}><xs:element name="v"><xs:complexType>{content}</xs:complexType></xs:element></xs:schema>'
        )


def test_simple_content_restriction_of_any_type_takes_its_inline_type() -> None:
    inline = '<xs:simpleType><xs:restriction base="xs:int"/></xs:simpleType>'
    content = f'<xs:simpleContent><xs:restriction base="xs:anyType">{inline}</xs:restriction></xs:simpleContent>'
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:element name="v"><xs:complexType>{content}</xs:complexType></xs:element></xs:schema>'
    )
    assert [schema.is_valid(parse_xml(f"<v>{text}</v>")) for text in ("5", "x")] == [True, False]


@pytest.mark.parametrize(
    "definitions",
    [
        pytest.param(
            '<xs:element name="r"><xs:complexType><xs:simpleContent><xs:extension>'
            '<xs:attribute name="u" type="xs:string"/></xs:extension></xs:simpleContent></xs:complexType></xs:element>',
            id="simple-content",
        ),
        pytest.param(
            '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension><xs:sequence>'
            '<xs:element name="a" type="xs:string"/></xs:sequence></xs:extension></xs:complexContent></xs:complexType>'
            "</xs:element>",
            id="complex-content",
        ),
        pytest.param(
            '<xs:complexType name="t"><xs:complexContent><xs:extension/></xs:complexContent></xs:complexType>',
            id="named-type",
        ),
    ],
)
def test_extension_without_base_is_refused(definitions: str) -> None:
    # the schema for schemas gives xs:extensionType <xs:attribute name="base" type="xs:QName" use="required"/>, and
    # Structures 3.4.2 writes <extension base = QName>: an extension names the type it extends
    with pytest.raises(ValueError, match=r"^an xs:extension needs a base attribute naming the type it extends$"):
        XMLSchema(f"<xs:schema {_XS}>{definitions}</xs:schema>")


def test_xsd_attribute_no_type() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
        '<xs:attribute name="a"/></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, '<r a="anything"/>')


@pytest.mark.parametrize(
    "model",
    [
        pytest.param("<xs:sequence><xs:group/></xs:sequence>", id="sequence"),
        pytest.param("<xs:group/>", id="content-model"),
        pytest.param('<xs:group name="g"/>', id="misplaced-definition"),
        pytest.param(
            '<xs:sequence><xs:group minOccurs="0"/><xs:element name="a" type="xs:int"/></xs:sequence>',
            id="optional",
        ),
        pytest.param(
            '<xs:choice><xs:group/><xs:element name="a" type="xs:int"/></xs:choice>',
            id="choice-sibling",
        ),
        pytest.param('<xs:sequence><xs:group name="h"/></xs:sequence>', id="named-reference"),
        pytest.param(
            '<xs:group><xs:sequence minOccurs="0"><xs:element name="a"/></xs:sequence></xs:group>',
            id="unnamed-group-with-occurs",
        ),
    ],
)
def test_xsd_group_reference_without_ref_raises(model: str) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:group name="g"><xs:sequence><xs:element name="a"/></xs:sequence></xs:group>'
        f'<xs:element name="r"><xs:complexType>{model}</xs:complexType></xs:element></xs:schema>'
    )
    with pytest.raises(ValueError, match="a group in a content model must have a ref attribute"):
        XMLSchema(schema)


def test_xsd_group_definition_without_ref_still_compiles() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:group name="g"><xs:sequence><xs:element name="a" type="xs:int"/>'
        "</xs:sequence></xs:group>"
        '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<r><a>1</a></r>")


@pytest.mark.parametrize(
    "definitions",
    [
        pytest.param(
            "<xs:annotation><xs:appinfo><xs:group/></xs:appinfo></xs:annotation>",
            id="appinfo",
        ),
        pytest.param(
            "<xs:annotation><xs:documentation><xs:group><xs:sequence/></xs:group></xs:documentation></xs:annotation>",
            id="documentation",
        ),
        pytest.param(
            '<xs:redefine schemaLocation="o.xsd"><xs:group name="h"><xs:sequence><xs:element name="b"/>'
            "</xs:sequence></xs:group></xs:redefine>",
            id="redefine",
        ),
    ],
)
def test_xsd_group_without_ref_outside_a_content_model_compiles(definitions: str) -> None:
    # annotation content is free, and a group in xs:redefine is a definition, so neither needs a ref
    schema = (
        f'<xs:schema {_XS}>{definitions}<xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="a" type="xs:int"/></xs:sequence></xs:complexType></xs:element></xs:schema>'
    )
    assert xsd_ok(schema, "<r><a>1</a></r>")


def test_xsd_group_without_ref_inside_a_redefined_group_raises() -> None:
    # xs:redefine exempts the group it defines, not a group particle in that group's model
    schema = (
        f'<xs:schema {_XS}><xs:redefine schemaLocation="o.xsd"><xs:group name="h"><xs:sequence><xs:group/>'
        '</xs:sequence></xs:group></xs:redefine><xs:element name="r"/></xs:schema>'
    )
    with pytest.raises(ValueError, match=r"^a group in a content model must have a ref attribute$"):
        XMLSchema(schema)


@pytest.mark.parametrize(
    "definitions",
    [
        pytest.param(
            '<xs:attributeGroup name="g"><xs:attributeGroup name="h"><xs:attribute name="a"/></xs:attributeGroup>'
            "</xs:attributeGroup>",
            id="attribute-group",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="c"/></xs:sequence><xs:attributeGroup name="h"/>'
            "</xs:group>",
            id="group",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="c"/><xs:attributeGroup/></xs:sequence></xs:group>',
            id="group-model",
        ),
        pytest.param(
            '<xs:redefine schemaLocation="o.xsd"><xs:attributeGroup name="g"><xs:attributeGroup name="h"/>'
            "</xs:attributeGroup></xs:redefine>",
            id="redefined-attribute-group",
        ),
        pytest.param(
            '<xs:complexType name="t"><xs:attributeGroup/><xs:attribute name="a"/></xs:complexType>',
            id="complex-type",
        ),
        pytest.param(
            '<xs:complexType name="t"><xs:complexContent><xs:extension base="xs:anyType"><xs:attributeGroup/>'
            "</xs:extension></xs:complexContent></xs:complexType>",
            id="extension",
        ),
        pytest.param(
            '<xs:complexType name="t"><xs:simpleContent><xs:restriction base="xs:anyType">'
            f"{_INLINE_STRING}<xs:attributeGroup/></xs:restriction></xs:simpleContent></xs:complexType>",
            id="simple-content-restriction",
        ),
    ],
)
def test_xsd_nested_attribute_group_without_ref_raises(definitions: str) -> None:
    # off the top level of xs:schema and xs:redefine the schema for schemas has only attributeGroupRef, whose ref is
    # required
    with pytest.raises(
        ValueError, match=r"^an xs:attributeGroup that is not a top-level definition must have a ref attribute$"
    ):
        XMLSchema(f'<xs:schema {_XS}>{definitions}<xs:element name="r"/></xs:schema>')


@pytest.mark.parametrize(
    "definitions",
    [
        pytest.param('<xs:attributeGroup name="g"><xs:attribute name="a"/></xs:attributeGroup>', id="top-level"),
        pytest.param('<xs:redefine schemaLocation="o.xsd"><xs:attributeGroup name="g"/></xs:redefine>', id="redefine"),
        pytest.param(
            '<xs:annotation><xs:appinfo><xs:attributeGroup name="g"/></xs:appinfo></xs:annotation>', id="appinfo"
        ),
        pytest.param(
            '<xs:element name="e"><xs:annotation><xs:documentation><xs:attributeGroup name="g"/></xs:documentation>'
            "</xs:annotation></xs:element>",
            id="documentation",
        ),
    ],
)
def test_xsd_attribute_group_without_ref_compiles_at_top_level_or_in_annotation(definitions: str) -> None:
    assert xsd_ok(f'<xs:schema {_XS}>{definitions}<xs:element name="r"/></xs:schema>', "<r/>")


@pytest.mark.parametrize(
    ("type_name", "value", "ok"),
    [
        pytest.param("xs:double", ".5", True, id="double-leading-dot"),
        pytest.param("xs:hexBinary", "::", False, id="hex-below-A"),
        pytest.param("xs:double", "1e5z", False, id="double-exp-trailing-nondigit"),
    ],
)
def test_datatype_final_boundaries(
    type_name: str,
    value: str,
    ok: bool,  # ruff:ignore[boolean-annotated-positional-parameter]  # pytest parametrizes this value
) -> None:  # parametrize value
    schema = f'<xs:schema {_XS}><xs:element name="v" type="{type_name}"/></xs:schema>'
    assert xsd_ok(schema, f"<v>{value}</v>") is ok


@pytest.fixture
def facet_schema() -> Callable[[str], XMLSchema]:
    def make(declarations: str) -> XMLSchema:
        return XMLSchema(f'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">{declarations}</xs:schema>')

    return make


@pytest.mark.parametrize(
    "count", [pytest.param(1, id="single"), pytest.param(9, id="growth"), pytest.param(32, id="many-types")]
)
def test_compiled_facet_type_lookup(facet_schema: Callable[[str], XMLSchema], count: int) -> None:
    types: Final[str] = "".join(
        f'<xs:simpleType name="type{index}"><xs:restriction base="xs:int">'
        f'<xs:minInclusive value="{index}"/><xs:maxInclusive value="{index}"/>'
        "</xs:restriction></xs:simpleType>"
        for index in range(count)
    )
    elements: Final[str] = "".join(f'<xs:element name="value{index}" type="type{index}"/>' for index in range(count))
    schema: Final[XMLSchema] = facet_schema(
        f'{types}<xs:element name="root"><xs:complexType><xs:sequence>{elements}'
        "</xs:sequence></xs:complexType></xs:element>"
    )
    documents: Final[list[Document]] = [
        parse_xml(f"<root>{''.join(f'<value{index}>{index + offset}</value{index}>' for index in range(count))}</root>")
        for offset in (0, 1, 0)
    ]
    assert [schema.validate(document).valid for document in documents] == [True, False, True]


@pytest.mark.parametrize(
    "count",
    [pytest.param(40, id="forty"), pytest.param(42, id="past-the-old-cutoff"), pytest.param(1000, id="long-chain")],
)
@pytest.mark.parametrize(
    ("declaration", "markup"),
    [
        pytest.param('<xs:element name="value" type="type0"/>', "<value>abc</value>", id="element"),
        pytest.param(
            '<xs:element name="value"><xs:complexType><xs:attribute name="number" type="type0"/>'
            "</xs:complexType></xs:element>",
            '<value number="abc"/>',
            id="attribute",
        ),
    ],
)
def test_compiled_facet_inheritance_reaches_the_built_in(
    facet_schema: Callable[[str], XMLSchema], count: int, declaration: str, markup: str
) -> None:
    bases: Final[list[str]] = [f"type{index + 1}" for index in range(count - 1)] + ["xs:int"]
    types: Final[str] = "".join(
        f'<xs:simpleType name="type{index}"><xs:restriction base="{base}"/></xs:simpleType>'
        for index, base in enumerate(bases)
    )
    schema: Final[XMLSchema] = facet_schema(types + declaration)
    assert not schema.validate(parse_xml(markup)).valid


def _validate_sequentially(
    validate: Callable[[Document], ValidationResult], documents: list[Document]
) -> list[ValidationResult]:
    return [validate(document) for document in documents]


def _validate_concurrently(
    validate: Callable[[Document], ValidationResult], documents: list[Document]
) -> list[ValidationResult]:
    with ThreadPoolExecutor(max_workers=4) as executor:
        return list(executor.map(validate, documents))


@pytest.mark.parametrize(
    "run",
    [pytest.param(_validate_sequentially, id="sequential"), pytest.param(_validate_concurrently, id="concurrent")],
)
def test_compiled_facet_enumeration_reuse(
    facet_schema: Callable[[str], XMLSchema],
    run: Callable[[Callable[[Document], ValidationResult], list[Document]], list[ValidationResult]],
) -> None:
    schema: Final[XMLSchema] = facet_schema(
        '<xs:simpleType name="base"><xs:restriction base="xs:token"><xs:enumeration value="abc"/>'
        '<xs:enumeration value="def"/><xs:enumeration value="ghi"/></xs:restriction></xs:simpleType>'
        '<xs:simpleType name="derived"><xs:restriction base="base"><xs:enumeration value="abc"/>'
        '<xs:enumeration value="def"/><xs:minLength value="3"/></xs:restriction></xs:simpleType>'
        '<xs:element name="value" type="derived"/>'
    )
    documents: Final[list[Document]] = [
        parse_xml(f"<value>{value}</value>") for value in (" abc ", "def", "ghi", "ab") * 8
    ]
    assert [result.valid for result in run(schema.validate, documents)] == [True, True, False, False] * 8


def test_compiled_facet_cyclic_inheritance(facet_schema: Callable[[str], XMLSchema]) -> None:
    # the facet links are made before the derivation check refuses the cycle, so they must settle on a loop
    with pytest.raises(ValueError, match="circular simple type derivation through 'first'"):
        facet_schema(
            '<xs:simpleType name="first"><xs:restriction base="second">'
            '<xs:pattern value="[a-z]+"/></xs:restriction></xs:simpleType>'
            '<xs:simpleType name="second"><xs:restriction base="first">'
            '<xs:pattern value="abc"/></xs:restriction></xs:simpleType>'
            '<xs:element name="value" type="first"/>'
        )


_PCT: Final[str] = (
    '<xs:simpleType name="percent"><xs:restriction base="xs:int">'
    '<xs:minInclusive value="0"/><xs:maxInclusive value="90"/></xs:restriction></xs:simpleType>'
)
_INT_LIST: Final[str] = '<xs:simpleType name="ints"><xs:list itemType="xs:int"/></xs:simpleType>'
_INT_OR_WORD: Final[str] = '<xs:simpleType name="intOrWord"><xs:union memberTypes="xs:int xs:string"/></xs:simpleType>'
_INLINE_PERCENT: Final[str] = (
    '<xs:simpleType><xs:restriction base="xs:int"><xs:maxInclusive value="100"/></xs:restriction></xs:simpleType>'
)
_AUTO: Final[str] = (
    '<xs:simpleType><xs:restriction base="xs:string"><xs:enumeration value="auto"/></xs:restriction></xs:simpleType>'
)
_SIX_MEMBERS: Final[str] = '<xs:union memberTypes="xs:int xs:boolean xs:date xs:time xs:duration xs:hexBinary"/>'


@pytest.mark.parametrize(
    ("derivation", "declarations", "value", "expected"),
    [
        pytest.param("<xs:annotation/>", "", "any text", True, id="no-derivation-stays-a-string"),
        pytest.param('<xs:list itemType="percent"/>', _PCT, "50", True, id="list-item"),
        pytest.param('<xs:list itemType="percent"/>', _PCT, " 1\n2\t3  ", True, id="list-collapses"),
        pytest.param('<xs:list itemType="percent"/>', _PCT, "", True, id="list-empty"),
        pytest.param('<xs:list itemType="percent"/>', _PCT, "95", False, id="list-item-out-of-range"),
        pytest.param('<xs:list itemType="percent"/>', _PCT, "1 x 3", False, id="list-item-not-a-number"),
        pytest.param('<xs:list itemType="percent"/>', _PCT, "1 <b/>", False, id="list-markup"),
        pytest.param(f"<xs:list>{_INLINE_PERCENT}</xs:list>", "", "1 100", True, id="list-inline-item"),
        pytest.param(f"<xs:list>{_INLINE_PERCENT}</xs:list>", "", "1 101", False, id="list-inline-item-rejects"),
        pytest.param('<xs:union memberTypes="percent xs:boolean"/>', _PCT, "50", True, id="union-first"),
        pytest.param('<xs:union memberTypes="percent xs:boolean"/>', _PCT, " true ", True, id="union-second"),
        pytest.param('<xs:union memberTypes="percent xs:boolean"/>', _PCT, "95", False, id="union-no-member"),
        pytest.param('<xs:union memberTypes="percent xs:boolean"/>', _PCT, "<b/>", False, id="union-markup"),
        pytest.param(f'<xs:union memberTypes="xs:int">{_AUTO}</xs:union>', "", "auto", True, id="union-inline"),
        pytest.param(f'<xs:union memberTypes="xs:int">{_AUTO}</xs:union>', "", " auto", False, id="union-inline-ws"),
        pytest.param(f"<xs:union>{_AUTO}{_INLINE_PERCENT}</xs:union>", "", "7", True, id="union-inline-only"),
        pytest.param(f"<xs:union>{_AUTO}{_INLINE_PERCENT}</xs:union>", "", "700", False, id="union-inline-rejects"),
        pytest.param(_SIX_MEMBERS, "", "0aF1", True, id="union-sixth-member"),
        pytest.param(_SIX_MEMBERS, "", "0aF", False, id="union-six-members-reject"),
        pytest.param('<xs:union memberTypes="ints xs:boolean"/>', _INT_LIST, "1 2", True, id="union-of-list"),
        pytest.param('<xs:union memberTypes="ints xs:boolean"/>', _INT_LIST, "1 no", False, id="union-of-list-rejects"),
        pytest.param('<xs:list itemType="intOrBool"/>', "", "1 true 2", True, id="list-of-union"),
        pytest.param('<xs:list itemType="intOrBool"/>', "", "1 maybe", False, id="list-of-union-rejects"),
        pytest.param('<xs:union memberTypes="intOrBool xs:date"/>', "", "2020-01-01", True, id="union-of-union"),
        pytest.param('<xs:union memberTypes="intOrBool xs:date"/>', "", "2020", True, id="union-of-union-inner"),
        pytest.param('<xs:union memberTypes="intOrBool xs:date"/>', "", "2020-13", False, id="union-of-union-rejects"),
        pytest.param(
            '<xs:restriction base="ints"><xs:maxLength value="3"/></xs:restriction>',
            _INT_LIST,
            "3 4 5",
            True,
            id="list-max-length-counts-items",
        ),
        pytest.param(
            '<xs:restriction base="ints"><xs:maxLength value="3"/></xs:restriction>',
            _INT_LIST,
            "1 2 3 4",
            False,
            id="list-over-max-length",
        ),
        pytest.param(
            '<xs:restriction base="ints"><xs:maxLength value="3"/></xs:restriction>',
            _INT_LIST,
            "word",
            False,
            id="restricted-list-item-rejects",
        ),
        pytest.param(
            '<xs:restriction base="ints"><xs:minLength value="1"/></xs:restriction>',
            _INT_LIST,
            " ",
            False,
            id="list-under-min-length",
        ),
        pytest.param(
            '<xs:restriction base="ints"><xs:length value="2"/></xs:restriction>',
            _INT_LIST,
            "10000 20000",
            True,
            id="list-length",
        ),
        pytest.param(
            '<xs:restriction base="ints"><xs:length value="2"/></xs:restriction>',
            _INT_LIST,
            "12",
            False,
            id="list-length-rejects",
        ),
        pytest.param(
            '<xs:restriction><xs:simpleType><xs:list itemType="xs:int"/></xs:simpleType>'
            '<xs:maxLength value="3"/></xs:restriction>',
            "",
            "1000 2000 3000",
            True,
            id="inline-list-max-length-counts-items",
        ),
        pytest.param(
            '<xs:restriction base="ints"><xs:enumeration value="3 4"/><xs:pattern value="[0-9 ]+"/></xs:restriction>',
            _INT_LIST,
            " 3   4 ",
            True,
            id="list-enumeration-on-collapsed-value",
        ),
        pytest.param(
            '<xs:restriction base="ints"><xs:enumeration value="3 4"/></xs:restriction>',
            _INT_LIST,
            "4 3",
            False,
            id="list-enumeration-rejects",
        ),
        pytest.param(
            '<xs:restriction base="intOrWord"><xs:enumeration value="5"/><xs:enumeration value="a"/></xs:restriction>',
            _INT_OR_WORD,
            " 5 ",
            True,
            id="union-enumeration-as-the-accepting-member-normalizes",
        ),
        pytest.param(
            '<xs:restriction base="intOrWord"><xs:enumeration value="5"/><xs:enumeration value="a"/></xs:restriction>',
            _INT_OR_WORD,
            " a",
            False,
            id="union-enumeration-keeps-string-whitespace",
        ),
        pytest.param(
            '<xs:restriction base="intOrWord"><xs:pattern value="[a-z0-9]"/></xs:restriction>',
            _INT_OR_WORD,
            "55",
            False,
            id="union-pattern-rejects",
        ),
    ],
)
def test_list_and_union_types(derivation: str, declarations: str, value: str, *, expected: bool) -> None:
    int_or_bool: Final[str] = (
        '<xs:simpleType name="intOrBool"><xs:union memberTypes="xs:int xs:boolean"/></xs:simpleType>'
    )
    schema: Final[XMLSchema] = _variety(derivation, declarations + int_or_bool)
    body: Final[str] = value.replace("<", "&lt;")
    assert schema.is_valid(parse_xml(f"<v>{body}</v>")) is expected


def _variety(derivation: str, declarations: str = "") -> XMLSchema:
    return XMLSchema(
        f"<xs:schema {_XS}>{declarations}"
        f'<xs:element name="v"><xs:simpleType>{derivation}</xs:simpleType></xs:element></xs:schema>'
    )


@pytest.mark.parametrize(
    ("base", "facet", "restated", "value"),
    [
        pytest.param("xs:string", '<xs:maxLength value="4"/>', '<xs:length value="2"/>', "abc", id="length"),
        pytest.param("xs:string", '<xs:minLength value="1"/>', '<xs:minLength value="3"/>', "ab", id="min-length"),
        pytest.param("xs:string", '<xs:maxLength value="2"/>', '<xs:maxLength value="1"/>', "ab", id="max-length"),
        pytest.param("xs:int", '<xs:minInclusive value="7"/>', '<xs:minInclusive value="8"/>', "7", id="min-inclusive"),
        pytest.param("xs:int", '<xs:maxInclusive value="7"/>', '<xs:maxInclusive value="6"/>', "7", id="max-inclusive"),
        pytest.param("xs:int", '<xs:minExclusive value="6"/>', '<xs:minExclusive value="7"/>', "7", id="min-exclusive"),
        pytest.param("xs:int", '<xs:maxExclusive value="8"/>', '<xs:maxExclusive value="7"/>', "7", id="max-exclusive"),
        pytest.param(
            "xs:date",
            '<xs:minInclusive value="2024-05-01"/>',
            '<xs:minInclusive value="2024-05-02"/>',
            "2024-05-01",
            id="date-bound",
        ),
        pytest.param(
            "xs:decimal", '<xs:totalDigits value="2"/>', '<xs:totalDigits value="1"/>', "3.5", id="total-digits"
        ),
        pytest.param(
            "xs:decimal",
            '<xs:fractionDigits value="1"/>',
            '<xs:fractionDigits value="0"/>',
            "3.5",
            id="fraction-digits",
        ),
    ],
)
def test_compiled_facet_scalar_inheritance(
    facet_schema: Callable[[str], XMLSchema], base: str, facet: str, restated: str, value: str
) -> None:
    # a derived type keeps each facet its base states until it states that facet itself, narrower (Datatypes 4.3.x.4)
    schema: Final[XMLSchema] = facet_schema(
        f'<xs:simpleType name="root"><xs:restriction base="{base}">{facet}</xs:restriction></xs:simpleType>'
        '<xs:simpleType name="middle"><xs:restriction base="root"/></xs:simpleType>'
        '<xs:simpleType name="kept"><xs:restriction base="middle"/></xs:simpleType>'
        f'<xs:simpleType name="restated"><xs:restriction base="middle">{restated}</xs:restriction></xs:simpleType>'
        '<xs:element name="kept" type="kept"/><xs:element name="restated" type="restated"/>'
    )
    assert [schema.validate(parse_xml(f"<{name}>{value}</{name}>")).valid for name in ("kept", "restated")] == [
        True,
        False,
    ]


def test_compiled_facets_of_every_chain_level_apply(facet_schema: Callable[[str], XMLSchema]) -> None:
    schema: Final[XMLSchema] = facet_schema(f'{_enumerated_chain(24)}<xs:element name="value" type="t23"/>')
    assert [
        [error.message for error in schema.validate(parse_xml(f"<value>{value}</value>")).errors]
        for value in ("v0", "v1", "v2", "w0")
    ] == [
        [],
        [],
        ["value is not one of the enumerated values"],
        ["value is not one of the enumerated values"] + ["value does not match the required pattern"] * 24,
    ]


def _enumerated_chain(count: int) -> str:
    # type t{n} restricts t{n - 1}, each restating the enumeration v0, v1 and adding one pattern
    return "".join(
        f'<xs:simpleType name="t{index}"><xs:restriction base="{f"t{index - 1}" if index else "xs:token"}">'
        '<xs:enumeration value="v0"/><xs:enumeration value="v1"/><xs:pattern value="v[0-9]+"/></xs:restriction>'
        "</xs:simpleType>"
        for index in range(count)
    )


@pytest.mark.parametrize(
    "derived",
    [
        pytest.param('<xs:simpleType name="d{index}"><xs:restriction base="base"/></xs:simpleType>', id="restriction"),
        pytest.param(
            '<xs:complexType name="d{index}"><xs:simpleContent><xs:extension base="base"/></xs:simpleContent>'
            "</xs:complexType>",
            id="simple-content-extension",
        ),
        pytest.param(
            '<xs:complexType name="d{index}"><xs:simpleContent><xs:restriction base="content">'
            '<xs:simpleType><xs:restriction base="base"/></xs:simpleType></xs:restriction></xs:simpleContent>'
            "</xs:complexType>",
            id="inline-type-beside-base",
        ),
    ],
)
def test_types_derived_from_one_base_compile_in_linear_steps(work_steps: WorkSteps, derived: str) -> None:
    # every derived type used to hold a copy of the base's facets
    def text(count: int) -> str:
        enumerations = "".join(f'<xs:enumeration value="code{index}"/>' for index in range(count))
        return (
            f'<xs:schema {_XS}><xs:simpleType name="base"><xs:restriction base="xs:token">{enumerations}'
            "</xs:restriction></xs:simpleType>"
            '<xs:complexType name="content"><xs:simpleContent><xs:extension base="base"/></xs:simpleContent>'
            f"</xs:complexType>{''.join(derived.format(index=index) for index in range(count))}"
            f'<xs:element name="last" type="d{count - 1}"/></xs:schema>'
        )

    work_steps.assert_linear(lambda count: partial(XMLSchema, text(count)), (150, 600))
    schema: Final[XMLSchema] = XMLSchema(text(150))
    assert [schema.validate(parse_xml(f"<last>{value}</last>")).valid for value in (" code149 ", "code150")] == [
        True,
        False,
    ]


def test_long_derivation_chain_validates_in_linear_steps(work_steps: WorkSteps) -> None:
    # every level's patterns apply to each value, so the chain stays put while the document grows
    schema = XMLSchema(
        f"<xs:schema {_XS}>{_enumerated_chain(150)}"
        '<xs:element name="r"><xs:complexType><xs:sequence><xs:element name="value" type="t149" '
        'maxOccurs="unbounded"/></xs:sequence></xs:complexType></xs:element></xs:schema>'
    )

    def build(count: int) -> Callable[[], ValidationResult]:
        values = "".join(f"<value>v{index % 2}</value>" for index in range(count))
        return partial(schema.validate, parse_xml(f"<r>{values}</r>"))

    work_steps.assert_linear(build, (150, 600))
    assert build(150)().valid


@pytest.mark.parametrize(
    "derivation",
    [
        pytest.param('<xs:list itemType="xs:int"/>', id="list"),
        pytest.param('<xs:union memberTypes="xs:int xs:double"/>', id="union"),
    ],
)
def test_list_and_union_types_by_name(facet_schema: Callable[[str], XMLSchema], derivation: str) -> None:
    schema: Final[XMLSchema] = facet_schema(
        f'<xs:simpleType name="item">{derivation}</xs:simpleType>'
        '<xs:complexType name="holder"><xs:simpleContent><xs:extension base="item"/></xs:simpleContent>'
        '</xs:complexType><xs:element name="root"><xs:complexType><xs:sequence><xs:element name="value" type="item"/>'
        '<xs:element name="held" type="holder"/></xs:sequence><xs:attribute name="code" type="item"/>'
        "</xs:complexType></xs:element>"
    )
    assert [
        [error.path for error in schema.validate(parse_xml(document)).errors]
        for document in (
            '<root code="1"><value>2</value><held>3</held></root>',
            '<root code="x"><value>2</value><held>3</held></root>',
            '<root code="1"><value>x</value><held>3</held></root>',
            '<root code="1"><value>2</value><held>x</held></root>',
        )
    ] == [[], ["/root"], ["/root/value"], ["/root/held"]]


@pytest.mark.parametrize(
    ("definition", "base", "inline"),
    [
        pytest.param(
            '<xs:simpleType name="Since2000"><xs:restriction base="xs:dateTime">'
            '<xs:minInclusive value="2000-01-01T00:00:00"/></xs:restriction></xs:simpleType>',
            "Since2000",
            '<xs:union memberTypes="xs:string"/>',
            id="date-time",
        ),
        pytest.param(
            '<xs:simpleType name="Amount"><xs:restriction base="xs:decimal">'
            '<xs:maxExclusive value="5"/></xs:restriction></xs:simpleType>',
            "Amount",
            '<xs:union memberTypes="xs:string"/>',
            id="decimal",
        ),
        pytest.param("", "xs:double", '<xs:list itemType="xs:string"/>', id="double"),
    ],
)
def test_inline_variety_cannot_replace_atomic_content(definition: str, base: str, inline: str) -> None:
    with pytest.raises(ValueError, match="inline list or union cannot restrict atomic simple content"):
        XMLSchema(
            f'<xs:schema {_XS}>{definition}{_content_of("held", base)}<xs:element name="t"><xs:complexType>'
            f'<xs:simpleContent><xs:restriction base="held"><xs:simpleType>{inline}</xs:simpleType>'
            "</xs:restriction></xs:simpleContent></xs:complexType></xs:element></xs:schema>"
        )


def test_inline_restriction_of_list_content() -> None:
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:simpleType name="values"><xs:list itemType="xs:int"/></xs:simpleType>'
        f'{_content_of("held", "values")}<xs:element name="t"><xs:complexType><xs:simpleContent>'
        '<xs:restriction base="held">'
        '<xs:simpleType><xs:restriction base="values"><xs:length value="2"/></xs:restriction></xs:simpleType>'
        "</xs:restriction></xs:simpleContent></xs:complexType></xs:element></xs:schema>"
    )
    assert schema.is_valid(parse_xml("<t>1 2</t>"))
    assert not schema.is_valid(parse_xml("<t>1</t>"))


@pytest.mark.parametrize(
    ("definition", "base"),
    [
        pytest.param("", "xs:anyType", id="any-type"),
        pytest.param(
            '<xs:complexType name="Mixed" mixed="true"><xs:sequence>'
            '<xs:element name="e" minOccurs="0"/></xs:sequence></xs:complexType>',
            "Mixed",
            id="mixed",
        ),
        pytest.param(
            '<xs:complexType name="Simple"><xs:simpleContent><xs:extension base="xs:anySimpleType"/>'
            "</xs:simpleContent></xs:complexType>",
            "Simple",
            id="any-simple-type",
        ),
    ],
)
def test_inline_variety_can_restrict_untyped_content(definition: str, base: str) -> None:
    schema = XMLSchema(
        f'<xs:schema {_XS}>{definition}<xs:element name="t"><xs:complexType><xs:simpleContent>'
        f'<xs:restriction base="{base}"><xs:simpleType><xs:list itemType="xs:int"/></xs:simpleType>'
        "</xs:restriction></xs:simpleContent></xs:complexType></xs:element></xs:schema>"
    )
    assert [schema.is_valid(parse_xml(f"<t>{text}</t>")) for text in ("1 2", "x")] == [True, False]


def _extends(name: str, base: str) -> str:
    return (
        f'<xs:complexType name="{name}"><xs:simpleContent><xs:extension base="{base}"/></xs:simpleContent>'
        "</xs:complexType>"
    )


def _narrowed_content(base: str, inline: str) -> str:
    return (
        f'<xs:complexType name="d"><xs:simpleContent><xs:restriction base="{base}"><xs:simpleType>{inline}'
        "</xs:simpleType></xs:restriction></xs:simpleContent></xs:complexType>"
    )


_INLINE_SHORT: Final[str] = '<xs:restriction base="xs:short"/>'


@pytest.mark.parametrize(
    ("types", "content"),
    [
        pytest.param(
            _extends("b", "xs:int") + _narrowed_content("b", '<xs:restriction base="xs:string"/>'),
            "simple",
            id="primitive-of-another-type",
        ),
        pytest.param(
            _restricts("t", "xs:string", '<xs:maxLength value="5" fixed="true"/>')
            + _extends("b", "t")
            + _narrowed_content("b", '<xs:restriction base="xs:string"><xs:maxLength value="9"/></xs:restriction>'),
            "simple",
            id="sibling-of-a-fixed-facet",
        ),
        pytest.param(
            _extends("b", "xs:string") + _narrowed_content("b", '<xs:list itemType="xs:int"/>'),
            "simple",
            id="list-over-a-string",
        ),
        pytest.param(
            f'{_extends("a", "xs:int")}<xs:complexType name="b"><xs:simpleContent><xs:restriction base="a">'
            '<xs:maxInclusive value="9"/></xs:restriction></xs:simpleContent></xs:complexType>'
            f"{_narrowed_content('b', _INLINE_SHORT)}",
            "anonymous",
            id="content-a-restriction-made",
        ),
    ],
)
def test_inline_type_not_derived_from_the_base_content_is_refused(types: str, content: str) -> None:
    # Structures 3.4.6 derivation-ok-restriction.5.2.2.1: "The {content type} of the {base type definition} must be a
    # simple type definition from which the {content type} is validly derived given the empty set"
    message = f"holds an inline type that does not derive from its base's {content} content type$"
    with pytest.raises(ValueError, match=f"^the simple content of complex type 'd' {message}"):
        XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    ("types", "values"),
    [
        pytest.param(
            _extends("b", "xs:int") + _narrowed_content("b", _INLINE_SHORT),
            {"5": True, "99999": False},
            id="restriction-of-the-content-type",
        ),
        pytest.param(
            _restricts("t", "xs:int", "")
            + _extends("b", "t")
            + _extends("c", "b")
            + _narrowed_content("c", '<xs:restriction base="t"><xs:maxInclusive value="9"/></xs:restriction>'),
            {"5": True, "10": False},
            id="through-extensions",
        ),
        pytest.param(
            '<xs:simpleType name="u"><xs:union memberTypes="xs:int xs:date"/></xs:simpleType>'
            f"{_extends('b', 'u')}{_narrowed_content('b', _INLINE_SHORT)}",
            {"5": True, "2000-01-01": False},
            id="member-of-a-union-content-type",
        ),
    ],
)
def test_inline_type_derived_from_the_base_content_compiles(types: str, values: dict[str, bool]) -> None:
    schema = XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')
    assert {text: schema.is_valid(parse_xml(f"<r>{text}</r>")) for text in values} == values


def test_inline_type_in_annotation_content_is_not_checked_against_the_base_content() -> None:
    narrowed = _narrowed_content("b", '<xs:restriction base="xs:string"/>')
    schema = (
        f"<xs:schema {_XS}>{_extends('b', 'xs:int')}<xs:annotation><xs:appinfo>{narrowed}</xs:appinfo>"
        '</xs:annotation><xs:element name="r" type="b"/></xs:schema>'
    )
    assert check(schema, "<r>5</r>").valid


def test_union_reports_one_error_for_a_value_no_member_accepts() -> None:
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS}><xs:simpleType name="u"><xs:union memberTypes="xs:int xs:boolean xs:date"/></xs:simpleType>'
        '<xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="a" type="u"/><xs:element name="b" type="xs:int"/><xs:element name="c" type="u"/>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    rejected: Final[ValidationResult] = schema.validate(parse_xml("<r><a>nope</a><b>x</b><c>true</c></r>"))
    assert [(error.path, error.message) for error in rejected.errors] == [
        ("/r/a", "value 'nope' is not valid for any member type of the union"),
        ("/r/b", "value 'x' is not a valid int"),
    ]
    accepted: Final[ValidationResult] = schema.validate(parse_xml("<r><a>2020-01-01</a><b>1</b><c>true</c></r>"))
    assert (accepted.valid, list(accepted.errors)) == (True, [])


def test_list_reports_each_invalid_item() -> None:
    result: Final[ValidationResult] = _variety('<xs:list itemType="xs:int"/>').validate(parse_xml("<v>1 x 2 y</v>"))
    assert [error.message for error in result.errors] == [f"value '{item}' is not a valid int" for item in "xy"]


def _union_chain(count: int, *, reverse: bool = False) -> str:
    types: Final[list[str]] = [
        f'<xs:simpleType name="u{index}"><xs:union memberTypes="u{index + 1}"/></xs:simpleType>'
        for index in range(count - 1)
    ]
    types.append(f'<xs:simpleType name="u{count - 1}"><xs:union memberTypes="xs:int"/></xs:simpleType>')
    return "".join(reversed(types) if reverse else types)


@pytest.mark.parametrize(
    ("members", "count"),
    [
        pytest.param("base", 501, id="base"),
        pytest.param("derived", 251, id="derived"),
        pytest.param("items", 501, id="items"),
        pytest.param("wrapped", 501, id="wrapped"),
        pytest.param("codes", 501, id="second-batch"),
    ],
)
def test_union_charges_member_checks(facet_schema: Callable[[str], XMLSchema], members: str, count: int) -> None:
    codes = '<xs:enumeration value="x"/>' * 21
    facets = '<xs:enumeration value="a"/><xs:pattern value="a"/>'
    declarations = (
        f'<xs:simpleType name="codes"><xs:restriction base="xs:string">{codes}</xs:restriction></xs:simpleType>'
        f'<xs:simpleType name="base"><xs:restriction base="xs:string">{facets}</xs:restriction></xs:simpleType>'
        f'<xs:simpleType name="derived"><xs:restriction base="base">{facets}</xs:restriction></xs:simpleType>'
        '<xs:simpleType name="items"><xs:list itemType="xs:string"/></xs:simpleType>'
        '<xs:simpleType name="wrapped"><xs:union memberTypes="xs:string"/></xs:simpleType>'
    )
    names = " ".join([members] * count)
    with pytest.raises(ValueError, match="more than 1000 list or union member checks"):
        facet_schema(f'{declarations}<xs:simpleType name="u"><xs:union memberTypes="{names}"/></xs:simpleType>')


@pytest.mark.parametrize(
    ("variety", "count", "value"),
    [
        pytest.param('<xs:list itemType="codes"/>', 1500, "0 1499", id="list"),
        pytest.param('<xs:union memberTypes="codes xs:string"/>', 1500, "free text", id="fallback"),
        pytest.param('<xs:union memberTypes="codes codes"/>', 600, "599", id="two-code-lists"),
        pytest.param(f'<xs:union memberTypes="{"xs:int " * 1000}"/>', 0, "42", id="plain-members"),
    ],
)
def test_large_code_lists(facet_schema: Callable[[str], XMLSchema], variety: str, count: int, value: str) -> None:
    codes = "".join(f'<xs:enumeration value="{index}"/>' for index in range(count))
    schema = facet_schema(
        f'<xs:simpleType name="codes"><xs:restriction base="xs:string">{codes}</xs:restriction></xs:simpleType>'
        f'<xs:element name="v"><xs:simpleType>{variety}</xs:simpleType></xs:element>'
    )
    assert schema.is_valid(parse_xml(f"<v>{value}</v>"))


def _union_ladder(rungs: int) -> str:
    rungs_xml: Final[str] = "".join(
        f'<xs:simpleType name="u{rung}"><xs:union memberTypes="u{rung - 1} u{rung - 1}"/></xs:simpleType>'
        for rung in range(1, rungs + 1)
    )
    return f'<xs:simpleType name="u0"><xs:union memberTypes="xs:int xs:boolean"/></xs:simpleType>{rungs_xml}'


@pytest.mark.parametrize(
    ("declarations", "type_name"),
    [
        pytest.param(_union_chain(100), "u0", id="chain-of-100"),
        pytest.param(_union_chain(100, reverse=True), "u0", id="chain-of-100-measured-from-its-end"),
        pytest.param(_union_ladder(8), "u8", id="ladder-of-512"),
    ],
)
def test_union_within_the_compile_limits(
    facet_schema: Callable[[str], XMLSchema], declarations: str, type_name: str
) -> None:
    schema: Final[XMLSchema] = facet_schema(f'{declarations}<xs:element name="v" type="{type_name}"/>')
    assert [schema.is_valid(parse_xml(f"<v>{value}</v>")) for value in ("7", "x")] == [True, False]


_NESTED_TOO_DEEP: Final[str] = "simple type nests xs:list and xs:union definitions more than 100 deep"


@pytest.mark.parametrize(
    ("declarations", "message"),
    [
        pytest.param(
            '<xs:simpleType name="t"><xs:list itemType="nope"/></xs:simpleType>',
            "type 'nope' does not resolve to a declared type",
            id="unresolved-item-type",
        ),
        pytest.param(
            '<xs:simpleType name="t"><xs:union memberTypes="xs:int no:such"/></xs:simpleType>',
            "type 'no:such' does not resolve to a declared type",
            id="unresolved-member-type",
        ),
        pytest.param(
            '<xs:simpleType name="t"><xs:union memberTypes="xs:int xs:madeUp"/></xs:simpleType>',
            "type 'xs:madeUp' does not resolve to a declared type",
            id="unknown-built-in-member-type",
        ),
        pytest.param(
            '<xs:complexType name="c"/><xs:simpleType name="t"><xs:list itemType="c"/></xs:simpleType>',
            "type 'c' does not resolve to a declared type",
            id="complex-item-type",
        ),
        pytest.param(
            '<xs:simpleType name="t"><xs:list/></xs:simpleType>',
            "xs:list requires one item type: an itemType attribute or a simpleType child",
            id="list-without-item-type",
        ),
        pytest.param(
            '<xs:simpleType name="t"><xs:list itemType="xs:int xs:date"/></xs:simpleType>',
            "xs:list requires one item type",
            id="list-with-two-item-types",
        ),
        pytest.param(
            f'<xs:simpleType name="t"><xs:list itemType="xs:int">{_AUTO}</xs:list></xs:simpleType>',
            "xs:list requires one item type",
            id="list-with-named-and-inline-item-type",
        ),
        # Structures 3.14.6 cos-st-restricts.2.1: "The {item type definition} must have a {variety} of atomic or
        # union", and 3.14.7 gives anySimpleType the {variety} absent
        pytest.param(
            '<xs:simpleType name="t"><xs:list itemType="xs:anySimpleType"/></xs:simpleType>',
            "xs:list cannot take xs:anySimpleType as its item type, which has no variety; name an atomic or union type",
            id="list-of-any-simple-type",
        ),
        pytest.param(
            '<xs:simpleType name="t"><xs:union memberTypes=" "><xs:annotation/></xs:union></xs:simpleType>',
            "xs:union requires a member type: a memberTypes attribute or a simpleType child",
            id="union-without-member-type",
        ),
        pytest.param(
            '<xs:simpleType name="t"><xs:union memberTypes="xs:int t"/></xs:simpleType>',
            "circular simple type definition through xs:list or xs:union",
            id="union-of-itself",
        ),
        pytest.param(
            '<xs:simpleType name="t"><xs:list itemType="r"/></xs:simpleType>'
            '<xs:simpleType name="r"><xs:restriction base="t"/></xs:simpleType>',
            "circular simple type definition through xs:list or xs:union",
            id="list-of-its-own-restriction",
        ),
        pytest.param(_union_chain(101), _NESTED_TOO_DEEP, id="chain-of-101"),
        pytest.param(_union_chain(101, reverse=True), _NESTED_TOO_DEEP, id="chain-of-101-measured-from-its-end"),
        pytest.param(
            _union_ladder(9),
            "simple type tries a value against more than 1000 list or union member checks",
            id="ladder-of-1024",
        ),
    ],
)
def test_list_and_union_rejected_at_compile(
    facet_schema: Callable[[str], XMLSchema], declarations: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        facet_schema(declarations)


_PAIR: Final[str] = (
    '<xs:simpleType name="pair"><xs:restriction base="xs:NMTOKENS"><xs:maxLength value="2"/>'
    "</xs:restriction></xs:simpleType>"
)
_INT_OR_NMTOKENS: Final[str] = (
    '<xs:simpleType name="tokenOrInt"><xs:union memberTypes="xs:int xs:NMTOKENS"/></xs:simpleType>'
)
_PRESERVED_NMTOKENS: Final[str] = (
    '<xs:simpleType name="kept"><xs:restriction base="xs:NMTOKENS"><xs:whiteSpace value="preserve"/>'
    "</xs:restriction></xs:simpleType>"
)


@pytest.mark.parametrize(
    ("declarations", "type_name", "value", "expected"),
    [
        pytest.param("", "xs:NMTOKENS", "x-1 y.2", True, id="nmtokens"),
        pytest.param("", "xs:NMTOKENS", "  x\n 1  ", True, id="nmtokens-collapses"),
        pytest.param("", "xs:NMTOKENS", "", False, id="nmtokens-needs-an-item"),
        pytest.param("", "xs:NMTOKENS", "x 1!", False, id="nmtokens-item-rejects"),
        pytest.param("", "xs:IDREFS", "a b", False, id="idrefs-missing-ids"),
        pytest.param("", "xs:IDREFS", "a 1b", False, id="idrefs-item-is-an-ncname"),
        pytest.param("", "xs:ENTITIES", "a:b", False, id="entities-item-is-an-ncname"),
        pytest.param("", "xs:ENTITIES", " ", False, id="entities-needs-an-item"),
        pytest.param(_PAIR, "pair", "a b", True, id="restricted-counts-items"),
        pytest.param(_PAIR, "pair", "a b c", False, id="restricted-over-max-items"),
        pytest.param(_INT_OR_NMTOKENS, "tokenOrInt", "7", True, id="union-member-int"),
        pytest.param(_INT_OR_NMTOKENS, "tokenOrInt", "a b", True, id="union-member-nmtokens"),
        pytest.param(_INT_OR_NMTOKENS, "tokenOrInt", "", False, id="union-member-nmtokens-needs-an-item"),
        pytest.param(_PRESERVED_NMTOKENS, "kept", " a  b ", True, id="restricted-list-stays-collapsed"),
    ],
)
def test_builtin_list_types(declarations: str, type_name: str, value: str, *, expected: bool) -> None:
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS}>{declarations}<xs:element name="v" type="{type_name}"/></xs:schema>'
    )
    assert schema.is_valid(parse_xml(f"<v>{value}</v>")) is expected


@pytest.mark.parametrize(
    "count",
    [
        pytest.param(60, id="beyond-the-old-depth-cutoff"),
        pytest.param(150, id="long-chain"),
    ],
)
def test_restriction_chain_of_a_list_checks_items(facet_schema: Callable[[str], XMLSchema], count: int) -> None:
    links: Final[str] = "".join(
        f'<xs:simpleType name="r{index}"><xs:restriction base="r{index - 1}"/></xs:simpleType>'
        for index in range(1, count + 1)
    )
    schema: Final[XMLSchema] = facet_schema(
        f'<xs:simpleType name="r0"><xs:list itemType="xs:int"/></xs:simpleType>{links}'
        f'<xs:element name="v" type="r{count}"/>'
    )
    assert [schema.is_valid(parse_xml(f"<v>{value}</v>")) for value in ("1 2", "1 x")] == [True, False]


def test_compiled_facets_with_schema_comments(facet_schema: Callable[[str], XMLSchema]) -> None:
    schema: Final[XMLSchema] = facet_schema(
        '<!--declaration--><xs:element name="value"><xs:simpleType><!--restriction-->'
        '<xs:restriction base="xs:int"><xs:minInclusive value="3"/>'
        "</xs:restriction></xs:simpleType></xs:element>"
    )
    assert [schema.validate(parse_xml(f"<value>{value}</value>")).valid for value in (3, 2)] == [True, False]


@pytest.fixture
def pattern_schema() -> Callable[[str, str], XMLSchema | RelaxNG]:
    def make(kind: str, facets: str) -> XMLSchema | RelaxNG:
        if kind == "rng":
            return RelaxNG(
                '<element xmlns="http://relaxng.org/ns/structure/1.0" name="value" '
                'datatypeLibrary="http://www.w3.org/2001/XMLSchema-datatypes"><data type="token">'
                f"{facets}</data></element>"
            )
        restriction: Final[str] = f'<xs:restriction base="xs:token">{facets}</xs:restriction>'
        if kind == "inherited":
            return XMLSchema(
                '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">'
                f'<xs:simpleType name="base">{restriction}</xs:simpleType>'
                '<xs:element name="value"><xs:simpleType><xs:restriction base="base">'
                '<xs:pattern value="abc[0-9]+"/></xs:restriction></xs:simpleType></xs:element></xs:schema>'
            )
        return XMLSchema(
            '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element name="value">'
            f"<xs:simpleType>{restriction}</xs:simpleType></xs:element></xs:schema>"
        )

    return make


@pytest.mark.parametrize(
    "form",
    [
        pytest.param(
            ("inline", '<xs:pattern value="abc[0-9]+"/><xs:pattern value="abc[0-9]+x"/>'),
            id="inline",
        ),
        pytest.param(
            ("inherited", '<xs:pattern value="[a-z]+[0-9]+"/><xs:pattern value="abc[0-9]+"/>'), id="inherited"
        ),
        pytest.param(
            ("rng", '<param name="pattern">[a-z]+[0-9]+</param><param name="pattern">abc[0-9]+</param>'),
            id="rng",
        ),
    ],
)
@pytest.mark.parametrize(
    "run",
    [pytest.param(_validate_sequentially, id="sequential"), pytest.param(_validate_concurrently, id="concurrent")],
)
def test_compiled_patterns_reuse(
    pattern_schema: Callable[[str, str], XMLSchema | RelaxNG],
    form: tuple[str, str],
    run: Callable[[Callable[[Document], ValidationResult], list[Document]], list[ValidationResult]],
) -> None:
    kind, facets = form
    schema: Final[XMLSchema | RelaxNG] = pattern_schema(kind, facets)
    documents: Final[list[Document]] = [
        parse_xml(f"<value>{value}</value>") for value in (" abc123 ", "abc", "def123", "abc0") * 8
    ]
    assert [result.valid for result in run(schema.validate, documents)] == [True, False, False, True] * 8


@pytest.mark.parametrize(
    ("form", "pattern", "values", "expected"),
    [
        pytest.param(("inline", '<xs:pattern value="{}"/>'), "", ("", "a", ""), [True, False, True], id="xsd-empty"),
        pytest.param(
            ("inline", '<xs:pattern value="{}"/>'),
            "(a?)*b",
            ("aaab", "aaa", "b"),
            [True, False, True],
            id="epsilon-revisit",
        ),
        pytest.param(
            ("rng", '<param name="pattern">{}</param>'), "", ("", "a", ""), [True, False, True], id="rng-empty"
        ),
        pytest.param(
            ("inline", '<xs:pattern value="{}"/>'),
            "(ab|cd)*",
            ("abcd", "abc", ""),
            [True, False, True],
            id="xsd-epsilon-cycle",
        ),
        pytest.param(
            ("rng", '<param name="pattern">{}</param>'),
            "(ab|cd)*",
            ("abcd", "abc", ""),
            [True, False, True],
            id="rng-epsilon-cycle",
        ),
        pytest.param(
            ("inline", '<xs:pattern value="{}"/>'),
            "é+[0-9]?",
            ("éé1", "ee1", "é"),
            [True, False, True],
            id="xsd-unicode",
        ),
        pytest.param(
            ("rng", '<param name="pattern">{}</param>'),
            "é+[0-9]?",
            ("éé1", "ee1", "é"),
            [True, False, True],
            id="rng-unicode",
        ),
    ],
)
def test_compiled_pattern_outputs(
    pattern_schema: Callable[[str, str], XMLSchema | RelaxNG],
    form: tuple[str, str],
    pattern: str,
    values: tuple[str, str, str],
    expected: list[bool],
) -> None:
    kind, template = form
    schema: Final[XMLSchema | RelaxNG] = pattern_schema(kind, template.format(pattern))
    assert [schema.validate(parse_xml(f"<value>{value}</value>")).valid for value in values] == expected


def test_compiled_pattern_diagnostic(pattern_schema: Callable[[str, str], XMLSchema | RelaxNG]) -> None:
    schema: Final[XMLSchema | RelaxNG] = pattern_schema("inline", '<xs:pattern value="[a-z]+"/>')
    assert [
        [(error.type, error.message) for error in schema.validate(parse_xml(f"<value>{value}</value>")).errors]
        for value in ("123", "abc", "123")
    ] == [
        [("facet", "value does not match the required pattern")],
        [],
        [("facet", "value does not match the required pattern")],
    ]


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param("<xs:pattern/>", id="missing-value"),
        pytest.param('<pattern xmlns="urn:foreign" value="[0-9]+"/>', id="foreign-namespace"),
    ],
)
def test_compiled_pattern_ignores_inapplicable_facets(
    pattern_schema: Callable[[str, str], XMLSchema | RelaxNG], extra: str
) -> None:
    schema: Final[XMLSchema | RelaxNG] = pattern_schema("inline", f'{extra}<xs:pattern value="[a-z]+"/>')
    assert [schema.validate(parse_xml(f"<value>{value}</value>")).valid for value in ("abc", "123")] == [True, False]


@pytest.mark.parametrize(
    "make_schema",
    [
        pytest.param(
            lambda pattern: XMLSchema(
                '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element name="value"><xs:simpleType>'
                f'<xs:restriction base="xs:string"><xs:pattern value="{pattern}"/></xs:restriction>'
                "</xs:simpleType></xs:element></xs:schema>"
            ),
            id="xsd",
        ),
        pytest.param(
            lambda pattern: RelaxNG(
                '<element xmlns="http://relaxng.org/ns/structure/1.0" name="value" '
                'datatypeLibrary="http://www.w3.org/2001/XMLSchema-datatypes"><data type="string">'
                f'<param name="pattern">{pattern}</param></data></element>'
            ),
            id="relax-ng",
        ),
    ],
)
@pytest.mark.parametrize(
    ("prefix", "codepoint", "valid"),
    [
        pytest.param("", 0x400, True, id="positive-first"),
        pytest.param("", 0x47F, True, id="positive-last"),
        pytest.param("", 0x480, False, id="positive-outside"),
        pytest.param("^", 0x400, False, id="negated-first"),
        pytest.param("^", 0x47F, False, id="negated-last"),
        pytest.param("^", 0x480, True, id="negated-outside"),
    ],
)
def test_growing_pattern_class(
    make_schema: Callable[[str], XMLSchema | RelaxNG], *, prefix: str, codepoint: int, valid: bool
) -> None:
    pattern: Final[str] = f"[{prefix}{''.join(chr(index) for index in range(0x400, 0x480))}]"
    schema: Final[XMLSchema | RelaxNG] = make_schema(pattern)
    assert schema.validate(parse_xml(f"<value>{chr(codepoint)}</value>")).valid is valid


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        pytest.param(0, [True, False, False], id="derived-type"),
        pytest.param(1, [True, True, False], id="builtin-type"),
    ],
)
def test_facet_benchmark_output(index: int, expected: list[bool]) -> None:
    source, document = cast("tuple[str, str]", INPUTS["validate-facets"]()[index][1])
    schema: Final[XMLSchema] = XMLSchema(source)
    assert [
        schema.validate(parse_xml(text)).valid
        for text in (document, document.replace("abc123", "ab"), "<root><other/></root>")
    ] == expected


def test_facet_compile_benchmark_output() -> None:
    compile_schema: Final[Callable[[str], XMLSchema]] = cast(
        "Callable[[str], XMLSchema]", OPERATIONS["compile-facets"][0]
    )
    schema: Final[XMLSchema] = compile_schema(cast("str", INPUTS["compile-facets"]()[0][1]))
    assert [schema.validate(parse_xml(f"<root><value>{value}</value></root>")).valid for value in ("abc123", "ab")] == [
        True,
        False,
    ]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("validate-pattern-reuse", [True, False], id="two-patterns"),
        pytest.param("validate-pattern-plain", [True, True], id="no-patterns"),
    ],
)
def test_pattern_benchmark_output(name: str, expected: list[bool]) -> None:
    _, _, load = next(benchmark for benchmark in benchmarks() if benchmark[0] == name)
    source, document = cast("tuple[str, str]", load())
    schema: Final[XMLSchema] = XMLSchema(source)
    assert [
        schema.validate(parse_xml(text)).valid for text in (document, document.replace("abc123", "abc"))
    ] == expected


def test_pattern_compile_benchmark_output() -> None:
    _, _, load = next(benchmark for benchmark in benchmarks() if benchmark[0] == "compile-pattern")
    compile_schema: Final[Callable[[str], XMLSchema]] = cast(
        "Callable[[str], XMLSchema]", OPERATIONS["compile-pattern"][0]
    )
    schema: Final[XMLSchema] = compile_schema(cast("str", load()))
    assert [
        schema.validate(parse_xml(f"<root><value>{value}</value></root>")).valid for value in ("abc123", "abc")
    ] == [
        True,
        False,
    ]


@pytest.mark.parametrize("name", ["validate-attributes", "validate-attributes-small"])
def test_declaration_benchmark_output(name: str) -> None:
    _, _, load = next(benchmark for benchmark in benchmarks() if benchmark[0] == name)
    source, document = cast("tuple[str, str]", load())
    assert XMLSchema(source).validate(parse_xml(document)).errors == ()


@pytest.mark.parametrize(
    ("declarations", "attributes", "expected"),
    [
        pytest.param(
            '<xs:attribute name="missing" use="required"/>',
            "",
            ["required attribute 'missing' is missing"],
            id="required",
        ),
        pytest.param(
            '<xs:attribute name="forbidden" use="prohibited"/>',
            'forbidden="x" unknown="x"',
            ["attribute 'forbidden' is prohibited", "attribute 'unknown' is not declared"],
            id="diagnostic-order",
        ),
        pytest.param(
            '<xs:attribute name="fixed" fixed="yes"/>',
            'fixed="no"',
            ["attribute 'fixed' must equal its fixed value"],
            id="fixed",
        ),
        pytest.param(
            "", 'xmlns:f="urn:foreign" f:unknown="x"', ["attribute 'f:unknown' is not declared"], id="foreign-attribute"
        ),
        pytest.param('<xs:attribute name="item0"/>', "", [], id="duplicate-declaration"),
    ],
)
def test_wide_attribute_declaration_order(declarations: str, attributes: str, expected: list[str]) -> None:
    schema: Final[XMLSchema] = XMLSchema(
        f"""<xs:schema {_XS}><xs:element name="root"><xs:complexType>"""
        f"""{"".join(f'<xs:attribute name="item{index}" type="xs:string"/>' for index in range(32))}{declarations}"""
        "</xs:complexType></xs:element></xs:schema>"
    )
    document: Final[Document] = parse_xml(
        f"""<root {" ".join(f'item{index}="text"' for index in reversed(range(32)))} {attributes}/>"""
    )
    assert [error.message for error in schema.validate(document).errors] == expected


def test_wide_attribute_declarations_with_sparse_instance() -> None:
    schema: Final[XMLSchema] = XMLSchema(
        f"""<xs:schema {_XS}><xs:element name="root"><xs:complexType>"""
        f"""{"".join(f'<xs:attribute name="item{index}" type="xs:string"/>' for index in range(32))}"""
        """<xs:attribute name="required" use="required"/></xs:complexType></xs:element></xs:schema>"""
    )
    assert [error.message for error in schema.validate(parse_xml('<root item0="value"/>')).errors] == [
        "required attribute 'required' is missing"
    ]


@pytest.mark.parametrize(
    "index",
    [
        pytest.param(0, id="unbounded"),
        pytest.param(1, id="bounded"),
        pytest.param(2, id="small"),
        pytest.param(3, id="string"),
    ],
)
def test_numeric_facet_benchmark_output(index: int) -> None:
    source, document = cast("tuple[str, str]", INPUTS["validate-numeric-facets"]()[index][1])
    assert XMLSchema(source).validate(parse_xml(document)).errors == ()


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("schema", "doc"),
    [
        pytest.param(f'<xs:schema {_XS}><xs:element name="n" type="xs:int"/></xs:schema>', "<n>42</n>", id="int-valid"),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="n" type="xs:int"/></xs:schema>', "<n>x</n>", id="int-invalid"
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="d" type="xs:date"/></xs:schema>', "<d>2020-06-15</d>", id="date-valid"
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="d" type="xs:date"/></xs:schema>',
            "<d>2020-13-40</d>",
            id="date-invalid",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
            '<xs:element name="a" type="xs:string"/><xs:element name="b" type="xs:int" minOccurs="0"/>'
            "</xs:sequence></xs:complexType></xs:element></xs:schema>",
            "<r><a>x</a><b>3</b></r>",
            id="sequence-valid",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
            '<xs:element name="a" type="xs:string"/></xs:sequence></xs:complexType></xs:element></xs:schema>',
            "<r><a>x</a><extra/></r>",
            id="sequence-extra-invalid",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
            '<xs:attribute name="id" type="xs:int" use="required"/></xs:complexType></xs:element></xs:schema>',
            "<r/>",
            id="missing-attr-invalid",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType>'
            '<xs:restriction base="xs:string"><xs:enumeration value="a"/><xs:enumeration value="b"/>'
            "</xs:restriction></xs:simpleType></xs:element></xs:schema>",
            "<v>c</v>",
            id="enum-invalid",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType>'
            '<xs:restriction base="xs:int"><xs:minInclusive value="0"/><xs:maxInclusive value="10"/>'
            "</xs:restriction></xs:simpleType></xs:element></xs:schema>",
            "<v>11</v>",
            id="range-invalid",
        ),
        pytest.param(
            f'<xs:schema {_XS} targetNamespace="urn:x" xmlns="urn:x" elementFormDefault="qualified">'
            '<xs:element name="r"><xs:complexType><xs:sequence>'
            '<xs:element name="a" type="xs:string"/></xs:sequence></xs:complexType></xs:element></xs:schema>',
            '<r xmlns="urn:x"><a>x</a></r>',
            id="namespace-valid",
        ),
    ],
)
def test_xsd_matches_lxml(schema: str, doc: str) -> None:
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree", exc_type=ImportError)
    validator: Final[lxml.etree.XMLSchema] = etree.XMLSchema(etree.fromstring(schema.encode()))
    assert XMLSchema(schema).validate(parse_xml(doc)).valid == validator.validate(etree.fromstring(doc.encode()))


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("index", "expected"),
    [
        pytest.param(0, [True, False], id="derived-type"),
        pytest.param(1, [True, True], id="builtin-type"),
        pytest.param(2, [True, False], id="named-attributes"),
        pytest.param(3, [True, False], id="small-named-type"),
    ],
)
def test_lxml_facet_validate_benchmark_output(index: int, expected: list[bool]) -> None:
    module: Final[ModuleType] = pytest.importorskip("bench.competitors.lxml", exc_type=ImportError)
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree", exc_type=ImportError)
    source, document = cast("tuple[str, str]", INPUTS["validate-facets"]()[index][1])
    schema: Final[lxml.etree.XMLSchema] = module.OPERATIONS["compile-facets"][0](source)
    assert [
        schema.validate(etree.fromstring(text.encode())) for text in (document, document.replace("abc123", "ab"))
    ] == expected


@pytest.mark.oracle
def test_lxml_facet_compile_benchmark_output() -> None:
    module: Final[ModuleType] = pytest.importorskip("bench.competitors.lxml", exc_type=ImportError)
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree", exc_type=ImportError)
    schema: Final[lxml.etree.XMLSchema] = module.OPERATIONS["compile-facets"][0](
        cast("str", INPUTS["compile-facets"]()[0][1])
    )
    assert [
        schema.validate(etree.fromstring(text.encode()))
        for text in ("<root><value>abc123</value></root>", "<root><value>ab</value></root>")
    ] == [True, False]


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("validate-pattern-reuse", [True, False], id="two-patterns"),
        pytest.param("validate-pattern-plain", [True, True], id="no-patterns"),
    ],
)
def test_lxml_pattern_benchmark_output(name: str, expected: list[bool]) -> None:
    module: Final[ModuleType] = pytest.importorskip("bench.competitors.lxml", exc_type=ImportError)
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree", exc_type=ImportError)
    _, _, load = next(benchmark for benchmark in benchmarks() if benchmark[0] == name)
    source, document = cast("tuple[str, str]", load())
    schema: Final[lxml.etree.XMLSchema] = module.OPERATIONS["compile-pattern"][0](source)
    assert [
        schema.validate(etree.fromstring(text.encode())) for text in (document, document.replace("abc123", "abc"))
    ] == expected


@pytest.mark.oracle
def test_lxml_pattern_compile_benchmark_output() -> None:
    module: Final[ModuleType] = pytest.importorskip("bench.competitors.lxml", exc_type=ImportError)
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree", exc_type=ImportError)
    _, _, load = next(benchmark for benchmark in benchmarks() if benchmark[0] == "compile-pattern")
    schema: Final[lxml.etree.XMLSchema] = module.OPERATIONS["compile-pattern"][0](cast("str", load()))
    assert [
        schema.validate(etree.fromstring(text.encode()))
        for text in ("<root><value>abc123</value></root>", "<root><value>abc</value></root>")
    ] == [True, False]


@pytest.mark.oracle
@pytest.mark.parametrize(
    "index",
    [
        pytest.param(0, id="wide-attributes"),
        pytest.param(1, id="small-attributes"),
        pytest.param(2, id="sparse"),
        pytest.param(3, id="few-declarations"),
    ],
)
def test_lxml_attribute_benchmark_output(index: int) -> None:
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree", exc_type=ImportError)
    source, document = cast("tuple[str, str]", INPUTS["validate-attributes"]()[index][1])
    schema: Final[lxml.etree.XMLSchema] = etree.XMLSchema(etree.fromstring(source.encode()))
    assert [
        schema.validate(etree.fromstring(text.encode()))
        for text in (document, document.replace("<root ", '<root unknown="x" '))
    ] == [index != 3, False]


@pytest.mark.oracle
@pytest.mark.parametrize(
    "index",
    [
        pytest.param(0, id="unbounded"),
        pytest.param(1, id="bounded"),
        pytest.param(2, id="small"),
        pytest.param(3, id="string"),
    ],
)
def test_lxml_numeric_facet_benchmark_output(index: int) -> None:
    etree: Final[ModuleType] = pytest.importorskip("lxml.etree", exc_type=ImportError)
    source, document = cast("tuple[str, str]", INPUTS["validate-numeric-facets"]()[index][1])
    schema: Final[lxml.etree.XMLSchema] = etree.XMLSchema(etree.fromstring(source.encode()))
    assert [
        schema.validate(etree.fromstring(text.encode()))
        for text in (document, document.replace("</root>", "<unexpected/></root>"))
    ] == [index == 3 or etree.LIBXML_VERSION >= (2, 13), False]  # libxml2 2.13 lifted its 24-digit xs:decimal limit


@pytest.mark.parametrize(
    ("index", "errors"),
    [
        pytest.param(0, 0, id="wide"),
        pytest.param(1, 0, id="small"),
        pytest.param(2, 0, id="sparse"),
        pytest.param(3, 511, id="few-declarations"),
    ],
)
def test_instance_attribute_index_benchmark_output(index: int, errors: int) -> None:
    source, document = cast("tuple[str, str]", INPUTS["validate-attributes"]()[index][1])
    assert len(XMLSchema(source).validate(parse_xml(document)).errors) == errors


@pytest.mark.parametrize(
    "index",
    [
        pytest.param(0, id="named-elements"),
        pytest.param(1, id="builtin"),
        pytest.param(2, id="named-attributes"),
        pytest.param(3, id="small"),
    ],
)
def test_named_facet_probe_benchmark_output(index: int) -> None:
    source, document = cast("tuple[str, str]", INPUTS["validate-facets"]()[index][1])
    schema: Final[XMLSchema] = XMLSchema(source)
    assert [schema.validate(parse_xml(value)).valid for value in (document, document.replace("abc123", "ab"))] == [
        True,
        index == 1,
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(f"1.{'0' * 80}", True, id="long-fraction-in-bound"),
        pytest.param("9" * 80, False, id="long-integer-out-of-bound"),
    ],
)
def test_xsd_long_decimal_bound(value: str, *, expected: bool) -> None:
    assert check(restricted('<xs:maxInclusive value="2"/>', "xs:decimal"), f"<v>{value}</v>").valid is expected


@pytest.mark.parametrize(
    ("base", "value", "expected"),
    [
        pytest.param("xs:integer", f"{'0' * 64}250", False, id="zeros-then-digits-out-of-bound"),
        pytest.param("xs:integer", f"{'0' * 90}50", True, id="zeros-then-digits-in-bound"),
        pytest.param("xs:decimal", f"{'0' * 64}250.5", False, id="decimal-zeros-then-digits-out-of-bound"),
        pytest.param("xs:double", f"5.{'0' * 80}e30", False, id="long-fraction-then-exponent-out-of-bound"),
        pytest.param("xs:float", f"5.{'0' * 80}e30", False, id="float-long-fraction-then-exponent-out-of-bound"),
        pytest.param("xs:double", f"1{'0' * 70}e-70", True, id="long-integer-then-exponent-in-bound"),
    ],
)
def test_xsd_long_number_range(base: str, value: str, *, expected: bool) -> None:
    # the digits or exponent that decide the comparison sit past the 63rd character of the value
    assert check(restricted('<xs:maxInclusive value="100"/>', base), f"<v>{value}</v>").valid is expected


_TINY_DECIMAL: Final[str] = f"0.{'0' * 400}1"
_HUGE_INTEGER: Final[str] = f"1{'0' * 400}"


@pytest.mark.parametrize(
    ("base", "facets", "value", "ok"),
    [
        pytest.param(
            "xs:decimal", '<xs:minInclusive value="0"/>', f"-{_TINY_DECIMAL}", False, id="tiny-negative-min-inclusive"
        ),
        pytest.param(
            "xs:decimal", '<xs:maxInclusive value="0"/>', _TINY_DECIMAL, False, id="tiny-positive-max-inclusive"
        ),
        pytest.param(
            "xs:decimal", '<xs:minExclusive value="0"/>', _TINY_DECIMAL, True, id="tiny-positive-min-exclusive"
        ),
        pytest.param(
            "xs:decimal", '<xs:maxExclusive value="0"/>', f"-{_TINY_DECIMAL}", True, id="tiny-negative-max-exclusive"
        ),
        pytest.param(
            "xs:decimal",
            f'<xs:maxInclusive value="{"9" * 400}"/>',
            _HUGE_INTEGER,
            False,
            id="decimal-overflow-max-inclusive",
        ),
        pytest.param(
            "xs:decimal",
            f'<xs:minExclusive value="{"9" * 400}"/>',
            _HUGE_INTEGER,
            True,
            id="decimal-overflow-min-exclusive",
        ),
        pytest.param(
            "xs:integer",
            f'<xs:maxInclusive value="{"9" * 400}"/>',
            _HUGE_INTEGER,
            False,
            id="integer-overflow-max-inclusive",
        ),
        pytest.param(
            "xs:long",
            '<xs:maxInclusive value="9223372036854775806"/>',
            "9223372036854775807",
            False,
            id="long-one-past-max-inclusive",
        ),
        pytest.param(
            "xs:integer",
            '<xs:maxInclusive value="9007199254740992"/>',
            "9007199254740993",
            False,
            id="integer-past-double-max-inclusive",
        ),
        pytest.param(
            "xs:decimal",
            '<xs:maxInclusive value="0.1"/>',
            "0.10000000000000000001",
            False,
            id="decimal-past-double-max-inclusive",
        ),
        pytest.param(
            "xs:decimal",
            '<xs:maxInclusive value="0.1"/>',
            "0.09999999999999999999",
            True,
            id="decimal-below-double-max-inclusive",
        ),
        pytest.param("xs:decimal", '<xs:minInclusive value="0"/>', "-0.0", True, id="negative-zero-is-zero"),
        pytest.param("xs:decimal", '<xs:minInclusive value="0"/>', ".5", True, id="leading-point-above-zero"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="5"/>', "5.", True, id="trailing-point-equal"),
        pytest.param("xs:integer", '<xs:maxInclusive value="9"/>', "10", False, id="integer-more-digits-above"),
        pytest.param("xs:integer", '<xs:minInclusive value="9"/>', "-10", False, id="integer-negative-below"),
        pytest.param("xs:integer", '<xs:minInclusive value="10"/>', "9", False, id="integer-fewer-digits-below"),
        pytest.param("xs:integer", '<xs:maxInclusive value="99"/>', "+5", True, id="integer-plus-sign-below"),
        pytest.param("xs:integer", '<xs:maxInclusive value="7"/>', "007", True, id="integer-leading-zeros-equal"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="2"/>', "3", False, id="decimal-whole-digit-above"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="2"/>', "1", True, id="decimal-whole-digit-below"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="2"/>', "-5.5", True, id="negative-below-positive-bound"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="-2"/>', "1", False, id="positive-above-negative-bound"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="-2"/>', "-1.5", False, id="negative-magnitude-above"),
        pytest.param("xs:decimal", '<xs:minInclusive value="-2"/>', "-1.5", True, id="negative-magnitude-below"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="0.12"/>', "0.13", False, id="fraction-digit-above"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="0.12"/>', "0.11", True, id="fraction-digit-below"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="0.1"/>', "0.12", False, id="fraction-longer-above"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="0.12"/>', "0.1", True, id="fraction-shorter-below"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="1.50"/>', "1.5", True, id="trailing-zeros-equal"),
        pytest.param(
            "xs:decimal",
            '<xs:maxInclusive value="1.5"/>',
            "1.5000000000000000000001",
            False,
            id="long-fraction-above",
        ),
    ],
)
def test_xsd_exact_decimal_range(base: str, facets: str, value: str, *, ok: bool) -> None:
    assert check(restricted(facets, base), f"<v>{value}</v>").valid is ok


@pytest.mark.parametrize(
    ("base", "facets", "value", "ok"),
    [
        pytest.param("xs:double", '<xs:minInclusive value="NaN"/>', "NaN NaN", True, id="nan-items-under-nan-bound"),
        pytest.param("xs:double", '<xs:minInclusive value="NaN"/>', "NaN 5", False, id="finite-item-under-nan-bound"),
        pytest.param("xs:double", '<xs:maxInclusive value="7.5"/>', "1 NaN", False, id="nan-item-under-bound"),
        pytest.param("xs:decimal", '<xs:maxInclusive value="0"/>', f"0 {_TINY_DECIMAL}", False, id="tiny-item-above"),
        pytest.param("xs:decimal", '<xs:minInclusive value="0"/>', f"1 -{_TINY_DECIMAL}", False, id="tiny-item-below"),
    ],
)
def test_xsd_list_item_range(base: str, facets: str, value: str, *, ok: bool) -> None:
    schema: Final[str] = (
        f'<xs:schema {_XS}><xs:simpleType name="item"><xs:restriction base="{base}">{facets}</xs:restriction>'
        '</xs:simpleType><xs:simpleType name="items"><xs:list itemType="item"/></xs:simpleType>'
        '<xs:element name="v" type="items"/></xs:schema>'
    )
    assert check(schema, f"<v>{value}</v>").valid is ok


def test_xsd_long_range_facet_value() -> None:
    schema: Final[str] = restricted(f'<xs:maxInclusive value="{"0" * 80}3"/>', "xs:integer")
    assert [check(schema, f"<v>{value}</v>").valid for value in ("3", "4")] == [True, False]


def test_xsd_long_number_buffer_grows_per_value() -> None:
    # one validate() call grows its buffer for each longer value and reuses it for shorter ones
    schema: Final[str] = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="v" maxOccurs="unbounded"><xs:simpleType><xs:restriction base="xs:integer">'
        '<xs:maxInclusive value="100"/></xs:restriction></xs:simpleType></xs:element>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    in_bound: Final[str] = "".join(f"<v>{'0' * (length - 2)}50</v>" for length in (3, 64, 100, 300, 200))
    out_of_bound: Final[str] = f"{in_bound}<v>{'0' * 199}101</v>"
    assert [check(schema, f"<r>{document}</r>").valid for document in (in_bound, out_of_bound)] == [True, False]


def test_xsd_long_double_buffer_grows_per_value() -> None:
    # a double converts through the buffer one validate() call grows: to just past the value, then to double its
    # capacity once a value outgrows that, and a value that fits the grown buffer keeps it
    schema: Final[str] = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="v" maxOccurs="unbounded"><xs:simpleType><xs:restriction base="xs:double">'
        '<xs:maxInclusive value="100"/></xs:restriction></xs:simpleType></xs:element>'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    in_bound: Final[str] = "".join(f"<v>{'0' * (length - 1)}5</v>" for length in (71, 100, 80))
    out_of_bound: Final[str] = f"{in_bound}<v>{'0' * 149}150</v>"
    assert [check(schema, f"<r>{document}</r>").valid for document in (in_bound, out_of_bound)] == [True, False]


@pytest.mark.parametrize(
    "document",
    [
        pytest.param("<v>bad</v>", id="datatype"),
        pytest.param("<v><unexpected/></v>", id="structure"),
    ],
)
def test_is_valid_reuses_schema_after_failure(document: str) -> None:
    schema = XMLSchema(typed("xs:int"))
    assert [schema.is_valid(parse_xml(xml)) for xml in (document, "<v>7</v>", document)] == [False, True, False]


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        pytest.param(0, False, id="many-errors"),
        pytest.param(1, True, id="valid"),
        pytest.param(2, False, id="one-error"),
    ],
)
def test_validation_verdict_benchmark(index: int, *, expected: bool) -> None:
    source, document = cast("tuple[str, str]", INPUTS["is-valid"]()[index][1])
    assert XMLSchema(source).is_valid(parse_xml(document)) is expected


def _group_chain(count: int, *, reverse: bool, nesting: int = 0, wrapper: str = "xs:sequence") -> str:
    # each group holds its ref to the next one under `nesting` more particles
    opened, closed = f"<{wrapper}>" * nesting, f"</{wrapper}>" * nesting
    defs: Final[list[str]] = [
        f'<xs:group name="g{n}"><xs:sequence>{opened}<xs:group ref="g{n + 1}"/>{closed}</xs:sequence></xs:group>'
        for n in range(count)
    ]
    defs.append(f'<xs:group name="g{count}"><xs:sequence><xs:element name="x"/></xs:sequence></xs:group>')
    if reverse:
        defs.reverse()
    return (
        f"<xs:schema {_XS}>{''.join(defs)}"
        '<xs:element name="r"><xs:complexType><xs:group ref="g0"/></xs:complexType></xs:element></xs:schema>'
    )


def _reference_ladder(kind: str, levels: int, *, refs: int = 1, hidden: bool = False) -> str:
    opening, closing = ("<xs:sequence>", "</xs:sequence>") if kind == "group" else ("", "")
    leaf: Final[str] = '<xs:element name="x" minOccurs="0"/>' if kind == "group" else '<xs:attribute name="x"/>'
    # hidden: the references sit under an annotation, where validation does not follow them
    wrap: Final[tuple[str, str]] = ("<xs:annotation>", "</xs:annotation>") if hidden else ("", "")
    defs: Final[list[str]] = [
        f'<xs:{kind} name="g{n}">{opening}{wrap[0]}<xs:{kind} ref="g{n + 1}"/><xs:{kind} ref="g{n + 1}"/>{wrap[1]}'
        f"{closing}</xs:{kind}>"
        for n in range(levels)
    ]
    defs.append(f'<xs:{kind} name="g{levels}">{opening}{leaf}{closing}</xs:{kind}>')
    uses: Final[str] = f'<xs:{kind} ref="g0"/>' * refs
    return (
        f"<xs:schema {_XS}>{''.join(defs)}"
        f'<xs:element name="r"><xs:complexType>{opening}{uses}{closing}</xs:complexType></xs:element></xs:schema>'
    )


def _measured_hub_chain() -> str:
    # hub is measured first through its longer branch; the t chain then reaches it through that stored length
    def link(name: str, target: str) -> str:
        return f'<xs:group name="{name}"><xs:sequence><xs:group ref="{target}"/></xs:sequence></xs:group>'

    leaf: Final[str] = '<xs:sequence><xs:element name="x" minOccurs="0"/></xs:sequence>'
    return (
        f'<xs:schema {_XS}><xs:group name="hub"><xs:sequence><xs:group ref="l0"/><xs:group ref="short"/>'
        f"</xs:sequence></xs:group>{''.join(link(f'l{n}', f'l{n + 1}') for n in range(70))}"
        f'<xs:group name="l70">{leaf}</xs:group><xs:group name="short">{leaf}</xs:group>'
        f"{''.join(link(f't{n}', f't{n + 1}' if n < 39 else 'hub') for n in range(40))}"
        '<xs:element name="r"><xs:complexType><xs:group ref="t0"/></xs:complexType></xs:element></xs:schema>'
    )


def _hidden_group_chain(count: int, *, cycle: bool) -> str:
    defs: Final[list[str]] = [
        f'<xs:group name="g{n}"><xs:sequence><xs:annotation><xs:group ref="g{(n + 1) % count if cycle else n + 1}"/>'
        "</xs:annotation></xs:sequence></xs:group>"
        for n in range(count)
    ]
    defs.append(f'<xs:group name="g{count}"><xs:sequence><xs:element name="x"/></xs:sequence></xs:group>')
    return (
        f"<xs:schema {_XS}>{''.join(defs)}"
        '<xs:element name="r"><xs:complexType><xs:group ref="g0"/></xs:complexType></xs:element></xs:schema>'
    )


_EXPANSION_LIMIT: Final[int] = 20_000
_EXPANSION: Final[str] = f"complex type references expand to more than {_EXPANSION_LIMIT} particles and attributes"


def _ladder_under_each_base() -> str:
    ladder = _reference_ladder("attributeGroup", 10).partition('<xs:element name="r">')[0]
    bases = "".join(
        f'<xs:complexType name="t{n}"><xs:complexContent><xs:extension base="t{n + 1}">'
        '<xs:attributeGroup ref="g0"/></xs:extension></xs:complexContent></xs:complexType>'
        for n in range(5)
    )
    return (
        f"{ladder}{bases}"
        '<xs:complexType name="t5"><xs:attributeGroup ref="g0"/></xs:complexType>'
        '<xs:element name="r" type="t0"/></xs:schema>'
    )


_SHARED_BASE: Final[str] = (
    f"<xs:schema {_XS}>"
    '<xs:attributeGroup name="ids"><xs:attribute name="id"/><xs:attributeGroup ref="more"/></xs:attributeGroup>'
    '<xs:attributeGroup name="more"><xs:attribute name="lang"/></xs:attributeGroup>'
    '<xs:group name="head"><xs:sequence><!-- first --><xs:element name="title"/></xs:sequence></xs:group>'
    '<xs:complexType name="base"><xs:annotation/><xs:group ref="head"/><xs:attributeGroup ref="ids"/></xs:complexType>'
    '<xs:complexType name="left"><xs:complexContent><xs:extension base="base"><xs:sequence>'
    '<xs:element name="l"/></xs:sequence><xs:attributeGroup ref="more"/></xs:extension></xs:complexContent>'
    "</xs:complexType>"
    '<xs:complexType name="right"><xs:complexContent><xs:extension base="base"><xs:sequence>'
    '<xs:element name="r"/></xs:sequence></xs:extension></xs:complexContent></xs:complexType>'
    '<xs:element name="doc"><xs:complexType><xs:sequence><xs:element name="a" type="left"/>'
    '<xs:element name="b" type="right"/></xs:sequence></xs:complexType></xs:element></xs:schema>'
)


# a content model the schema spells out costs what it says however long it is; only what references add is expansion
def _wide_literal_model() -> str:
    leaves = "".join(f'<xs:element name="x{index}" minOccurs="0"/>' for index in range(_EXPANSION_LIMIT + 1))
    return (
        f'<xs:schema {_XS}><xs:group name="tail"><xs:sequence><xs:element name="y"/></xs:sequence></xs:group>'
        f'<xs:element name="r"><xs:complexType><xs:sequence>{leaves}'
        '<xs:group ref="tail"/></xs:sequence><xs:attribute name="a"/></xs:complexType></xs:element></xs:schema>'
    )


def _identity_constraint(constraint: str) -> str:
    return (
        f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
        '<xs:element name="i" maxOccurs="unbounded"><xs:complexType><xs:attribute name="k" type="xs:string"/>'
        "</xs:complexType></xs:element></xs:sequence></xs:complexType>"
        f'<xs:{constraint} name="c"><xs:selector xpath="i"/><xs:field xpath="@k"/></xs:{constraint}>'
        "</xs:element></xs:schema>"
    )


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        pytest.param(
            f'<xs:schema {_XS}><xs:complexType name="t"><xs:group ref="nope"/></xs:complexType>'
            '<xs:element name="r" type="t"/></xs:schema>',
            "group reference 'nope' does not resolve to a declared group",
            id="unresolved-group-ref",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
            '<xs:attribute ref="nope"/></xs:complexType></xs:element></xs:schema>',
            "attribute reference 'nope' does not resolve to a declared attribute",
            id="unresolved-attribute-ref",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
            '<xs:element ref="missing"/></xs:sequence></xs:complexType></xs:element></xs:schema>',
            "element reference 'missing' does not resolve to a declared element",
            id="unresolved-element-ref",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
            '<xs:attributeGroup ref="missing"/></xs:complexType></xs:element></xs:schema>',
            "attribute group reference 'missing' does not resolve to a declared attribute group",
            id="unresolved-attribute-group-ref",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="qty" type="Digits"/></xs:schema>',
            "type 'Digits' does not resolve to a declared type",
            id="unresolved-element-type",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
            '<xs:attribute name="a" type="Weird"/></xs:complexType></xs:element></xs:schema>',
            "type 'Weird' does not resolve to a declared type",
            id="unresolved-attribute-type",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="v"><xs:simpleType>'
            '<xs:restriction base="madeUpType"><xs:minLength value="2"/></xs:restriction>'
            "</xs:simpleType></xs:element></xs:schema>",
            "base type 'madeUpType' does not resolve to a declared type",
            id="unresolved-restriction-base",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:complexContent>'
            '<xs:extension base="nope"><xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence>'
            "</xs:extension></xs:complexContent></xs:complexType></xs:element></xs:schema>",
            "base type 'nope' does not resolve to a declared type",
            id="unresolved-complex-content-base",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:simpleContent>'
            '<xs:extension base="Nope"><xs:attribute name="a" type="xs:string"/></xs:extension>'
            "</xs:simpleContent></xs:complexType></xs:element></xs:schema>",
            "base type 'Nope' does not resolve to a declared type",
            id="unresolved-simple-content-base",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:complexContent>'
            '<xs:extension base="xs:nope"/></xs:complexContent></xs:complexType></xs:element></xs:schema>',
            "base type 'xs:nope' does not resolve to a declared type",
            id="unknown-builtin-extension-base",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:complexContent>'
            '<xs:restriction base="xs:nope"/></xs:complexContent></xs:complexType></xs:element></xs:schema>',
            "base type 'xs:nope' does not resolve to a declared type",
            id="unknown-builtin-restriction-base",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:simpleContent>'
            '<xs:extension base="xs:nope"/></xs:simpleContent></xs:complexType></xs:element></xs:schema>',
            "base type 'xs:nope' does not resolve to a declared type",
            id="unknown-builtin-simple-content-base",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:simpleType><xs:restriction base="xs:nope"/>'
            "</xs:simpleType></xs:element></xs:schema>",
            "base type 'xs:nope' does not resolve to a declared type",
            id="unknown-builtin-simple-type-base",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="g"><xs:sequence><xs:group ref="g"/></xs:sequence></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>',
            "circular group reference to 'g'",
            id="group-cycle",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:attributeGroup name="a"><xs:attributeGroup ref="a"/></xs:attributeGroup>'
            '<xs:element name="r"><xs:complexType><xs:attributeGroup ref="a"/></xs:complexType></xs:element>'
            "</xs:schema>",
            "circular attribute group reference to 'a'",
            id="attribute-group-cycle",
        ),
        pytest.param(
            f"<xs:schema {_XS}>"
            '<xs:complexType name="A"><xs:complexContent><xs:extension base="B"><xs:sequence/></xs:extension>'
            "</xs:complexContent></xs:complexType>"
            '<xs:complexType name="B"><xs:complexContent><xs:extension base="A"><xs:sequence/></xs:extension>'
            "</xs:complexContent></xs:complexType>"
            '<xs:element name="r" type="A"/></xs:schema>',
            "circular complex type reference to 'A'",
            id="type-derivation-cycle",
        ),
        pytest.param(
            _group_chain(100, reverse=False),
            "group reference chain exceeds 100 hops",
            id="deep-group-chain-in-document-order",
        ),
        pytest.param(
            _group_chain(100, reverse=True),
            "group reference chain exceeds 100 hops",
            id="deep-group-chain-tail-compiled-first",
        ),
        pytest.param(
            _measured_hub_chain(),
            "group reference chain exceeds 100 hops",
            id="deep-group-chain-through-measured-branches",
        ),
        pytest.param(
            _group_chain(7, reverse=False, nesting=60),
            "group reference chain nests 400 levels or deeper",
            id="deeply-nested-group-chain-in-document-order",
        ),
        pytest.param(
            _group_chain(7, reverse=True, nesting=60),
            "group reference chain nests 400 levels or deeper",
            id="deeply-nested-group-chain-tail-compiled-first",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="g">{"<xs:sequence>" * 90}<xs:element name="x"/>'
            f'{"</xs:sequence>" * 90}</xs:group><xs:element name="r"><xs:complexType>'
            f'{"<xs:sequence>" * 330}<xs:group ref="g"/>{"</xs:sequence>" * 330}</xs:complexType></xs:element>'
            "</xs:schema>",
            "group reference chain nests 400 levels or deeper",
            id="group-used-under-deep-nesting",
        ),
        pytest.param(
            f"<xs:schema {_XS}>"
            f"""{
                "".join(
                    f'<xs:complexType name="t{n}"><xs:complexContent><xs:extension base="t{n + 1}"><xs:sequence/>'
                    "</xs:extension></xs:complexContent></xs:complexType>"
                    for n in range(100)
                )
            }"""
            """<xs:complexType name="t100"><xs:sequence/></xs:complexType><xs:element name="r" """
            """type="t0"/></xs:schema>""",
            "complex type reference chain exceeds 100 hops",
            id="deep-type-extension-chain",
        ),
        pytest.param(
            _reference_ladder("group", 10).replace('<xs:element name="x" minOccurs="0"/>', "<xs:any/>" * 20),
            _EXPANSION,
            id="group-wildcard-expansion",
        ),
        pytest.param(
            _reference_ladder("attributeGroup", 10).replace('<xs:attribute name="x"/>', "<xs:anyAttribute/>" * 20),
            _EXPANSION,
            id="attribute-group-wildcard-expansion",
        ),
        pytest.param(_reference_ladder("group", 12), _EXPANSION, id="group-ladder"),
        pytest.param(_reference_ladder("attributeGroup", 12), _EXPANSION, id="attribute-group-ladder"),
        pytest.param(_reference_ladder("group", 8, refs=30), _EXPANSION, id="group-ladder-referred-to-many-times"),
        pytest.param(
            _reference_ladder("attributeGroup", 8, refs=30),
            _EXPANSION,
            id="attribute-group-ladder-referred-to-many-times",
        ),
        pytest.param(_ladder_under_each_base(), _EXPANSION, id="attribute-group-ladder-under-each-base-type"),
        pytest.param(
            _identity_constraint("unique"), "identity constraint xs:unique is not supported", id="identity-unique"
        ),
        pytest.param(_identity_constraint("key"), "identity constraint xs:key is not supported", id="identity-key"),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
            '<xs:element name="ref" maxOccurs="unbounded"><xs:complexType><xs:attribute name="to" type="xs:string"/>'
            "</xs:complexType></xs:element></xs:sequence></xs:complexType>"
            '<xs:keyref name="fk" refer="pk"><xs:selector xpath="ref"/><xs:field xpath="@to"/></xs:keyref>'
            "</xs:element></xs:schema>",
            "identity constraint xs:keyref is not supported",
            id="identity-keyref",
        ),
    ],
)
def test_schema_rejected_at_compile(schema: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        XMLSchema(schema)


def _edc_schema(content: str, definitions: str = "", attributes: str = "") -> str:
    return (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t"{attributes}>{definitions}<xs:element name="r">'
        f"<xs:complexType>{content}</xs:complexType></xs:element></xs:schema>"
    )


@pytest.mark.parametrize(
    ("schema", "name"),
    [
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element name="c" type="xs:string"/><xs:element name="c" type="xs:int"/></xs:sequence>'
            ),
            "c",
            id="two-named-types",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element ref="t:c"/><xs:element name="c" form="qualified" type="xs:int"/>'
                "</xs:sequence>",
                '<xs:element name="c" type="xs:string"/>',
            ),
            "c",
            id="reference-and-qualified-local",
        ),
        pytest.param(
            _edc_schema(
                '<xs:choice><xs:element name="c"><xs:simpleType><xs:restriction base="xs:int"/></xs:simpleType>'
                '</xs:element><xs:element name="c"><xs:simpleType><xs:restriction base="xs:int"/></xs:simpleType>'
                "</xs:element></xs:choice>"
            ),
            "c",
            id="two-anonymous-types",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element name="c" type="xs:int"/><xs:element name="c"><xs:simpleType>'
                '<xs:restriction base="xs:int"/></xs:simpleType></xs:element></xs:sequence>'
            ),
            "c",
            id="named-and-anonymous-type",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element name="c"/><xs:choice><xs:sequence><xs:element name="c" type="xs:int"/>'
                "</xs:sequence></xs:choice></xs:sequence>"
            ),
            "c",
            id="nested-model-group",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element name="c" type="xs:string"/><xs:group ref="t:g"/></xs:sequence>',
                '<xs:group name="g"><xs:sequence><xs:element name="c" type="xs:int"/></xs:sequence></xs:group>',
            ),
            "c",
            id="group-after-element",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:group ref="t:g"/><xs:element name="c" type="xs:string"/></xs:sequence>',
                '<xs:group name="g"><xs:sequence><xs:element name="c" type="xs:int"/></xs:sequence></xs:group>',
            ),
            "c",
            id="element-after-group",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:group ref="t:g"/><xs:group ref="t:h"/></xs:sequence>',
                '<xs:group name="g"><xs:sequence><xs:element name="c" type="xs:int"/></xs:sequence></xs:group>'
                '<xs:group name="h"><xs:choice><xs:element name="c" type="xs:string"/></xs:choice></xs:group>',
            ),
            "c",
            id="two-groups",
        ),
        pytest.param(
            _edc_schema(
                '<xs:complexContent><xs:extension base="t:b"><xs:sequence><xs:element name="c" type="xs:string"/>'
                "</xs:sequence></xs:extension></xs:complexContent>",
                '<xs:complexType name="b"><xs:sequence><xs:element name="c" type="xs:int"/></xs:sequence>'
                "</xs:complexType>",
            ),
            "c",
            id="extension-and-base",
        ),
        pytest.param(
            _edc_schema(
                '<xs:complexContent><xs:extension base="t:b"><xs:group ref="t:h"/></xs:extension></xs:complexContent>',
                '<xs:complexType name="b"><xs:group ref="t:g"/></xs:complexType><xs:group name="g"><xs:sequence>'
                '<xs:element name="c" type="xs:int"/></xs:sequence></xs:group><xs:group name="h"><xs:sequence>'
                '<xs:element name="c" type="xs:string"/></xs:sequence></xs:group>',
            ),
            "c",
            id="base-and-group-merged",
        ),
        pytest.param(
            _edc_schema(
                "<xs:sequence/>",
                '<xs:complexType name="d"><xs:complexContent><xs:extension base="t:b"/></xs:complexContent>'
                '</xs:complexType><xs:complexType name="b"><xs:sequence><xs:element name="c" type="xs:int"/>'
                '<xs:element name="c" type="xs:string"/></xs:sequence></xs:complexType>',
            ),
            "c",
            id="base-defined-after-its-use",
        ),
        pytest.param(
            _edc_schema(
                '<xs:group ref="t:g"/>',
                '<xs:complexType name="u"><xs:group ref="t:g"/></xs:complexType><xs:group name="g"><xs:choice>'
                '<xs:element name="c" type="xs:int"/><xs:element name="c" type="xs:string"/></xs:choice></xs:group>',
            ),
            "c",
            id="group-defined-after-its-use",
        ),
        pytest.param(
            _edc_schema(
                "<xs:sequence/>",
                '<xs:group name="g"><xs:choice><xs:element name="c" type="xs:int"/><xs:element name="c"/>'
                "</xs:choice></xs:group>",
            ),
            "c",
            id="unused-group",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element ref="t:h"/><xs:element name="m" form="qualified" type="xs:string"/>'
                "</xs:sequence>",
                '<xs:element name="h" type="xs:string"/><xs:element name="m" type="xs:token" substitutionGroup="t:h"/>',
            ),
            "m",
            id="local-after-substitution-group",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element name="m" form="qualified" type="xs:string"/><xs:element ref="t:h"/>'
                "</xs:sequence>",
                '<xs:element name="h" type="xs:string"/><xs:element name="i" type="xs:string" abstract="true" '
                'substitutionGroup="t:h"/><xs:element name="m" type="xs:token" substitutionGroup="t:i"/>',
            ),
            "m",
            id="substitution-group-member-after-local",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element name="d"><xs:complexType><xs:sequence><xs:element name="c" type="xs:int"/>'
                '<xs:element name="c" type="xs:string"/></xs:sequence></xs:complexType></xs:element></xs:sequence>'
            ),
            "c",
            id="type-of-a-local-declaration",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element name="c" type="xs:int"/><xs:element name="c" type="xs:int"/>'
                '<xs:element name="c" type="xs:string"/><xs:element name="c" type="xs:token"/></xs:sequence>'
            ),
            "c",
            id="third-type-of-a-name",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element name="c" type="xs:int"/><xs:element name="c"/></xs:sequence>',
                attributes=' elementFormDefault="qualified"',
            ),
            "c",
            id="declared-and-default-type",
        ),
        pytest.param(
            _edc_schema(
                '<xs:sequence><xs:element name="c" type="xs:string"/><xs:group ref="t:a"/><xs:group ref="t:b"/>'
                "</xs:sequence>",
                '<xs:group name="a"><xs:sequence><xs:element name="c" type="xs:int"/></xs:sequence></xs:group>'
                '<xs:group name="b"><xs:sequence><xs:element name="d" type="xs:int"/></xs:sequence></xs:group>'
                '<xs:complexType name="p"><xs:sequence><xs:element name="d" type="xs:string"/></xs:sequence>'
                "</xs:complexType>",
            ),
            "c",
            id="three-tables-of-one-name",
        ),
    ],
)
def test_element_declarations_consistent_refuses_two_types(schema: str, name: str) -> None:
    # XSD 1.0 3.8.6: element declarations of one expanded name in a content model, through its model groups, group
    # references, extension base and substitution groups, must have the same top-level type definition
    with pytest.raises(
        ValueError, match=f"^elements named '{name}' in one content model must have the same named type$"
    ):
        XMLSchema(schema)


@pytest.mark.parametrize(
    ("content", "definitions", "children"),
    [
        pytest.param(
            '<xs:sequence><xs:element name="c" type="xs:int"/><xs:element name="c" type="xs:int"/></xs:sequence>',
            "",
            "<c>1</c><c>2</c>",
            id="same-named-type",
        ),
        pytest.param(
            '<xs:sequence><xs:element name="c"/><xs:element name="c" type="xs:anyType"/></xs:sequence>',
            "",
            "<c>x</c><c/>",
            id="default-type-is-any-type",
        ),
        pytest.param(
            '<xs:sequence><xs:element ref="t:a"/><xs:element ref="t:a"/></xs:sequence>',
            '<xs:element name="a"><xs:simpleType><xs:restriction base="xs:int"/></xs:simpleType></xs:element>'
            '<xs:element name="c" type="xs:int"/>',
            "<t:a>1</t:a><t:a>2</t:a>",
            id="one-declaration-twice",
        ),
        pytest.param(
            '<xs:sequence><xs:group ref="t:g"/><xs:group ref="t:g"/></xs:sequence>',
            '<xs:group name="g"><xs:sequence><xs:element name="c"><xs:simpleType><xs:restriction base="xs:int"/>'
            "</xs:simpleType></xs:element></xs:sequence></xs:group>",
            "<c>1</c><c>2</c>",
            id="one-group-twice",
        ),
        pytest.param(
            '<xs:sequence><xs:group ref="t:g"/><xs:element name="c" type="xs:int"/></xs:sequence>',
            '<xs:group name="g"><xs:sequence><xs:element name="e"/></xs:sequence></xs:group>',
            "<e/><c>1</c>",
            id="group-without-a-shared-name",
        ),
        pytest.param(
            '<xs:sequence><xs:element ref="t:c"/><xs:element name="c" type="xs:int"/></xs:sequence>',
            '<xs:element name="c" type="xs:string"/>',
            "<t:c>x</t:c><c>1</c>",
            id="other-namespace",
        ),
        pytest.param(
            '<xs:sequence><xs:element name="c" type="xs:int"/><xs:element name="d"><xs:complexType><xs:sequence>'
            '<xs:element name="c" type="xs:string"/></xs:sequence></xs:complexType></xs:element></xs:sequence>',
            "",
            "<c>1</c><d><c>x</c></d>",
            id="nested-content-model",
        ),
        pytest.param(
            '<xs:sequence><xs:element name="c" form="qualified" type="xs:int"/><xs:any namespace="##targetNamespace"/>'
            "</xs:sequence>",
            '<xs:element name="c" type="xs:string"/>',
            "<t:c>1</t:c><t:c>2</t:c>",
            id="wildcard",
        ),
        pytest.param(
            '<xs:sequence><xs:element name="c" type="xs:int"/><xs:element name="c" type="xs:string" minOccurs="0"'
            ' maxOccurs="0"/><xs:group ref="t:g" minOccurs="0" maxOccurs="0"/></xs:sequence>',
            '<xs:group name="g"><xs:sequence><xs:element name="c" type="xs:token"/></xs:sequence></xs:group>',
            "<c>1</c>",
            id="particle-that-never-occurs",
        ),
        pytest.param(
            '<xs:complexContent><xs:restriction base="t:b"><xs:sequence><xs:element name="c" type="xs:int"/>'
            "</xs:sequence></xs:restriction></xs:complexContent>",
            '<xs:complexType name="b"><xs:sequence><xs:element name="c" minOccurs="0"/></xs:sequence></xs:complexType>',
            "<c>1</c>",
            id="restriction-leaves-out-the-base",
        ),
        pytest.param(
            '<xs:complexContent><xs:extension base="t:p"><xs:sequence><xs:element name="c" type="xs:int"/>'
            "</xs:sequence></xs:extension></xs:complexContent>",
            "",
            "<c>1</c><c>2</c>",
            id="extension-repeats-a-base-name",
        ),
        pytest.param(
            '<xs:complexContent><xs:extension base="xs:anyType"><xs:sequence><xs:element name="c" type="xs:int"/>'
            "</xs:sequence></xs:extension></xs:complexContent>",
            '<xs:complexType name="b"><xs:complexContent><xs:extension base="t:p"/></xs:complexContent>'
            "</xs:complexType>",
            "<c>1</c>",
            id="extension-of-any-type",
        ),
        pytest.param(
            '<xs:sequence><xs:element ref="t:h"/><xs:element name="m" form="qualified" type="xs:token"/></xs:sequence>',
            '<xs:element name="h" type="xs:string"/><xs:element name="m" type="xs:token" substitutionGroup="t:h"/>'
            '<xs:element name="m0"><xs:complexType><xs:sequence><xs:element name="m" type="xs:int"/></xs:sequence>'
            "</xs:complexType></xs:element>",
            "<t:m>x</t:m><t:m>y</t:m>",
            id="substitution-group-member-same-type",
        ),
        pytest.param(
            '<xs:sequence><xs:element ref="t:h"/><xs:element name="m" form="qualified" type="xs:string"/>'
            "</xs:sequence>",
            '<xs:element name="h" type="xs:string"/><xs:element name="m" type="xs:token" substitutionGroup="t:h"'
            ' abstract="true"/>',
            "<t:h>x</t:h><t:m>y</t:m>",
            id="abstract-member",
        ),
        pytest.param(
            '<xs:sequence><xs:element ref="t:h"/><xs:element name="m" form="qualified" type="xs:string"/>'
            "</xs:sequence>",
            '<xs:element name="h" type="xs:string" block="substitution"/><xs:element name="m" type="xs:token"'
            ' substitutionGroup="t:h"/>',
            "<t:h>x</t:h><t:m>y</t:m>",
            id="blocked-member",
        ),
        pytest.param(
            '<xs:simpleContent><xs:extension base="xs:int"><xs:attribute name="a"/></xs:extension></xs:simpleContent>',
            '<xs:simpleType name="s"><xs:restriction base="xs:int"/></xs:simpleType><xs:attribute name="b"/>',
            "1",
            id="simple-content",
        ),
        pytest.param(
            "\n  <xs:sequence>\n    <!-- c -->\n    <xs:element name='c' type='xs:int'/>\n    <xs:sequence/>\n"
            "  </xs:sequence>\n",
            "\n",
            "<c>1</c>",
            id="text-and-comments",
        ),
        pytest.param(
            '<xs:sequence><xs:element ref="t:h"/><xs:element ref="t:h"/></xs:sequence>',
            '<xs:element name="h"/><xs:element name="c" type="xs:int" substitutionGroup="t:h"/>',
            "<t:c>1</t:c><t:h/>",
            id="one-substitution-group-twice",
        ),
        pytest.param(
            '<xs:sequence><xs:group ref="t:g1"/><xs:group ref="t:g2"/></xs:sequence>',
            '<xs:group name="a"><xs:sequence><xs:element name="c" type="xs:int"/></xs:sequence></xs:group>'
            '<xs:group name="b"><xs:sequence><xs:element name="c" type="xs:int"/></xs:sequence>'
            '</xs:group><xs:group name="g1"><xs:sequence><xs:group ref="t:a"/><xs:group ref="t:b"/></xs:sequence>'
            '</xs:group><xs:group name="g2"><xs:sequence><xs:group ref="t:b"/><xs:group ref="t:a"/></xs:sequence>'
            "</xs:group>",
            "<c>1</c><c>2</c><c>3</c><c>4</c>",
            id="groups-meeting-the-same-groups",
        ),
    ],
)
def test_element_declarations_consistent_accepts(content: str, definitions: str, children: str) -> None:
    # one declaration reached twice keeps its one type; wildcards, particles that never occur, the base a restriction
    # replaces and members a substitution group excludes take no part. Types p and q declare c with two types, which a
    # schema needs before any content model is checked
    split = (
        '<xs:complexType name="p"><xs:sequence><xs:element name="c" type="xs:int"/></xs:sequence></xs:complexType>'
        '<xs:complexType name="q"><xs:sequence><xs:element name="c" type="xs:string"/></xs:sequence>'
        "</xs:complexType>"
    )
    schema = _edc_schema(content, split + definitions)
    assert check(schema, f"<t:r xmlns:t='urn:t'>{children}</t:r>").valid


def test_element_declarations_consistent_tells_many_names_apart() -> None:
    # names enough to share hash slots, each declared with two types in separate content models
    names = [f"n{index}" for index in range(64)]
    first = "".join(f'<xs:element name="{name}" type="xs:int"/>' for name in names)
    second = "".join(f'<xs:element name="{name}" type="xs:string" form="qualified"/>' for name in names)
    third = "".join(f'<xs:element name="{name}" type="xs:token"/>' for name in names)
    schema = _edc_schema(
        f"<xs:sequence>{first}{second}</xs:sequence>",
        f'<xs:complexType name="p"><xs:sequence>{third}</xs:sequence></xs:complexType>',
    )
    children = "".join(f"<{name}>1</{name}>" for name in names) + "".join(f"<t:{name}>x</t:{name}>" for name in names)
    assert check(schema, f"<t:r xmlns:t='urn:t'>{children}</t:r>").valid


def test_element_declarations_consistent_accepts_many_mixes() -> None:
    assert check(_edc_mixes('<xs:group ref="t:g0"/>'), "<t:r xmlns:t='urn:t'/>").valid


def _edc_mixes(last: str) -> str:
    # 600 groups each meet a mix of 9 or 10 of 600 groups: more pairs of groups than the pair memo has room for
    names = [[f'<xs:element name="n{index}_{name}" type="xs:string"/>' for name in range(6)] for index in range(600)]
    groups = "".join(
        f'<xs:group name="g{index}"><xs:sequence>{"".join(names[index])}</xs:sequence></xs:group>'
        for index in range(600)
    )
    refs = [f'<xs:group ref="t:g{index}"/>' for index in range(600)]

    def mix(index: int) -> str:
        # mix m takes every (m % 59 + 1)th group from its own start, so few pairs repeat across mixes
        picked = (refs[(index * 61 + step * (index % 59 + 1)) % 600] for step in range(9 + index % 2))
        return f'<xs:group name="m{index}"><xs:choice>{"".join(picked)}</xs:choice></xs:group>'

    mixes = "".join(mix(index) for index in range(600))
    twins = "".join(f'<xs:element name="n{index}_{name}"/>' for index in range(600) for name in range(6))
    return _edc_schema(
        "",
        f'{groups}{mixes}<xs:group name="w"><xs:choice>{twins}</xs:choice></xs:group><xs:group name="last">'
        f"<xs:choice>{last}</xs:choice></xs:group>",
    )


def test_element_declarations_consistent_refuses_the_mix_that_disagrees() -> None:
    with pytest.raises(ValueError, match=r"^elements named 'n0_0' in one content model must have the same named type$"):
        XMLSchema(_edc_mixes('<xs:group ref="t:g0"/><xs:element name="n0_0" type="xs:int"/>'))


_EDC_TABLE_PATHS: Final[list[pytest.ParameterSet]] = [
    # one pair of tables costs less than placing their entries, so the pair is compared
    pytest.param((3, 3), id="pairwise"),
    # six pairs of four one-entry tables cost more than placing the four entries
    pytest.param((1, 1, 1, 1), id="scan"),
    # three pairs cost fewer than fifteen entries, but comparing each costs five, so the entries are placed
    pytest.param((5, 5, 5), id="scan-past-pair-cost"),
]


@pytest.mark.parametrize("sizes", _EDC_TABLE_PATHS)
def test_element_declarations_consistent_accepts_tables_on_each_path(sizes: tuple[int, ...]) -> None:
    schema = _edc_tables(sizes, '<xs:element name="{}" type="xs:int"/>')
    children = "".join(f"<x{index}>1</x{index}>" for index in range(sum(sizes)))
    assert check(schema, f"<t:r xmlns:t='urn:t'>{children}</t:r>").valid


def _edc_tables(sizes: tuple[int, ...], last: str) -> str:
    # r meets one table per group; every name is declared with another type in d, so each table holds all its names
    names = [[f"x{sum(sizes[:group]) + index}" for index in range(size)] for group, size in enumerate(sizes)]
    ends = [*(_edc_int(members[-1]) for members in names[:-1]), last.format(names[-1][-1])]
    groups = "".join(
        f'<xs:group name="g{group}"><xs:sequence>{"".join(map(_edc_int, members[:-1]))}{ends[group]}'
        "</xs:sequence></xs:group>"
        for group, members in enumerate(names)
    )
    decoys = "".join(f'<xs:element name="{name}" type="xs:string"/>' for members in names for name in members)
    refs = "".join(f'<xs:group ref="t:g{group}"/>' for group in range(len(sizes)))
    return _edc_schema(
        f"<xs:sequence>{refs}</xs:sequence>",
        f'{groups}<xs:complexType name="d"><xs:sequence>{decoys}</xs:sequence></xs:complexType>',
    )


def _edc_int(name: str) -> str:
    return f'<xs:element name="{name}" type="xs:int"/>'


@pytest.mark.parametrize("sizes", _EDC_TABLE_PATHS)
def test_element_declarations_consistent_refuses_tables_on_each_path(sizes: tuple[int, ...]) -> None:
    with pytest.raises(ValueError, match=r"^elements named 'x0' in one content model must have the same named type$"):
        XMLSchema(_edc_tables(sizes, '<xs:element name="x0" type="xs:string"/>'))


def _edc_shared_groups(count: int) -> str:
    # every type references the same groups and adds a name the group declares with another type elsewhere
    types = "".join(
        f'<xs:complexType name="t{index}"><xs:sequence><xs:group ref="t:g"/><xs:element name="d{index % 7}"'
        ' type="xs:int"/></xs:sequence></xs:complexType>'
        for index in range(count)
    )
    group = "".join(f'<xs:element name="c{index}" type="xs:int"/>' for index in range(50))
    return _edc_schema(
        '<xs:sequence><xs:element name="c0" type="xs:string"/><xs:element name="d0" type="xs:string"/></xs:sequence>',
        f'<xs:group name="g"><xs:sequence><xs:group ref="t:h"/></xs:sequence></xs:group><xs:group name="h">'
        f"<xs:sequence>{group}</xs:sequence></xs:group>{types}",
    )


def _edc_members(count: int) -> str:
    # count types each refer to a head whose count members are declared, qualified like them, with another type
    # elsewhere
    members = "".join(f'<xs:element name="m{index}" substitutionGroup="t:h"/>' for index in range(count))
    twins = "".join(f'<xs:element name="m{index}" type="xs:int"/>' for index in range(count))
    types = "".join(
        f'<xs:complexType name="t{index}"><xs:sequence><xs:element ref="t:h"/></xs:sequence></xs:complexType>'
        for index in range(count)
    )
    return _edc_schema(
        "",
        f'<xs:element name="h"/>{members}<xs:complexType name="w"><xs:choice>{twins}</xs:choice></xs:complexType>'
        f"{types}",
        ' elementFormDefault="qualified"',
    )


def _edc_extensions(count: int) -> str:
    # count types each extend one base of count names, which are declared with another type elsewhere; the base ends
    # in a required name, so the e0 an extension adds follows no other e0
    names = "".join(f'<xs:element name="e{index}" type="xs:string" minOccurs="0"/>' for index in range(count - 1))
    names += f'<xs:element name="e{count - 1}" type="xs:string"/>'
    twins = "".join(f'<xs:element name="e{index}" type="xs:int"/>' for index in range(count))
    types = "".join(
        f'<xs:complexType name="t{index}"><xs:complexContent><xs:extension base="t:b"><xs:sequence>'
        '<xs:element name="e0" type="xs:string" minOccurs="0"/></xs:sequence></xs:extension></xs:complexContent>'
        f'</xs:complexType><xs:complexType name="u{index}"><xs:complexContent><xs:extension base="t:t{index}"/>'
        "</xs:complexContent></xs:complexType>"
        for index in range(count)
    )
    return _edc_schema(
        "",
        f'<xs:complexType name="b"><xs:sequence>{names}</xs:sequence></xs:complexType>'
        f'<xs:complexType name="w"><xs:choice>{twins}</xs:choice></xs:complexType>{types}',
    )


@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(_edc_shared_groups, id="shared-groups"),
        pytest.param(_edc_members, id="substitution-group-members"),
        pytest.param(_edc_extensions, id="extensions-of-one-base"),
    ],
)
def test_element_declarations_consistent_compiles_linearly(shape: Callable[[int], str], work_steps: WorkSteps) -> None:
    # definitions share the tables of what they meet, so growing both the tables and the definitions meeting them stays
    # linear
    work_steps.assert_linear(lambda count: partial(XMLSchema, shape(count)), (200, 800))


def test_element_declarations_consistent_keeps_no_copy_per_type(peak_bytes: PeakBytes) -> None:
    # 3000 types meeting a substitution group of 3000 members take no table each: the peak stays near that of the same
    # schema whose names all have one type, where the check has nothing to keep. The schema is built in the child: a
    # Windows command line holds about 32,000 characters
    script: Final[str] = (
        "import sys, tracemalloc\nfrom turbohtml.validate import XMLSchema\n"
        "count = range(3000)\n"
        "members = ''.join(f'<xs:element name=\"m{index}\" substitutionGroup=\"h\"/>' for index in count)\n"
        "twins = ''.join(f'<xs:element name=\"m{index}\" type=\"{sys.argv[1]}\"/>' for index in count)\n"
        "types = ''.join(f'<xs:complexType name=\"t{index}\"><xs:sequence><xs:element ref=\"h\"/>'"
        " '</xs:sequence></xs:complexType>' for index in count)\n"
        'source = (\'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element name="h"/>\''
        " + members + '<xs:complexType name=\"w\"><xs:choice>' + twins + '</xs:choice></xs:complexType>'"
        " + types + '</xs:schema>')\n"
        "tracemalloc.start()\nXMLSchema(source)\nprint(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, ("xs:int",)) < peak_bytes(script, ("xs:anyType",)) * 3 // 2


def test_element_declarations_consistent_limits_its_work() -> None:
    # each of 200 groups meets a different 199 of 200 groups of 100 names: every pair is compared once, yet probing
    # the pairs again costs each group the square of what it references
    names = [[f'<xs:element name="n{index}_{name}" type="xs:string"/>' for name in range(100)] for index in range(200)]
    groups = "".join(
        f'<xs:group name="g{index}"><xs:sequence>{"".join(names[index])}</xs:sequence></xs:group>'
        for index in range(200)
    )
    refs = [f'<xs:group ref="t:g{index}" minOccurs="0"/>' for index in range(200)]
    mixes = "".join(
        f'<xs:group name="m{mix}"><xs:choice>{"".join(refs[:mix] + refs[mix + 1 :])}</xs:choice></xs:group>'
        for mix in range(200)
    )
    twins = "".join(f'<xs:element name="n{index}_{name}"/>' for index in range(200) for name in range(100))
    with pytest.raises(ValueError, match=r"^content models meet element declarations in more than \d+ combinations"):
        XMLSchema(_edc_schema("", f'{groups}{mixes}<xs:group name="w"><xs:choice>{twins}</xs:choice></xs:group>'))


_UPA_HEADS: Final[str] = '<xs:element name="h"/><xs:element name="m" substitutionGroup="h"/>'
_UPA_ELEMENT: Final[str] = "two particles can take element '{}'"
_UPA_WILDCARD: Final[str] = "a wildcard and an element particle can both take element '{}'"
_UPA_WILDCARDS: Final[str] = "wildcards of namespace '{}' and '{}' can both take an element of the same namespace"
_UPA_UNREACHED: Final[str] = '<xs:element name="a" minOccurs="0"/>{}<xs:element name="a"/>'
_UPA_GROUP_A: Final[str] = '<xs:group name="g"><xs:sequence><xs:element name="a"/></xs:sequence></xs:group>'
# after <d/><d/> the rounds may be one or two in, so a c after them may start a round or follow the rounds
_UPA_ROUNDS_THAT_END_APART: Final[str] = (
    '<xs:sequence minOccurs="2" maxOccurs="2"><xs:element name="c" minOccurs="0"/><xs:element name="d" maxOccurs="2"/>'
    "</xs:sequence>"
)


def _upa_doubled_groups(depth: int) -> str:
    # each group holds the one below twice, so the model reaches 2 ** depth copies of its one particle
    return "".join([
        '<xs:group name="g0"><xs:sequence><xs:element name="a"/></xs:sequence></xs:group>',
        *(
            f'<xs:group name="g{level}"><xs:sequence><xs:group ref="g{level - 1}" minOccurs="0"/>'
            f'<xs:group ref="g{level - 1}"/></xs:sequence></xs:group>'
            for level in range(1, depth + 1)
        ),
    ])


_UPA_AMBIGUOUS_GROUP: Final[str] = (
    '<xs:group name="g"><xs:sequence><xs:element name="a" minOccurs="0"/><xs:element name="a"/></xs:sequence>'
    "</xs:group>"
)
_UPA_OPTIONAL_PROPERTIES: Final[str] = "".join(f'<xs:element name="p{index}" minOccurs="0"/>' for index in range(30))
_UPA_TWENTY_NAMES: Final[str] = "".join(f'<xs:element name="e{index}"/>' for index in range(20))
# more members than a content model copies name by name


def _upa_large_head(head: str, member: str) -> str:
    return "".join([
        f'<xs:element name="{head}"/>',
        *(f'<xs:element name="{member}{index}" substitutionGroup="{head}"/>' for index in range(40)),
    ])


_UPA_LARGE_HEAD: Final[str] = _upa_large_head("h", "m")


def _upa_names(prefix: str, count: int) -> str:
    return "".join(f'<xs:element name="{prefix}{index}"/>' for index in range(count))


def _upa_wide(group: str, extra: str = "", size: int = 33) -> str:
    # first particles past the 32 a table copies, so a model takes the group's table whole
    return f'<xs:group name="{group}"><xs:choice>{_upa_names(f"{group}_", size)}{extra}</xs:choice></xs:group>'


_UPA_NINE_WIDE: Final[str] = "".join(_upa_wide(f"g{index}") for index in range(9))
_UPA_NINE_WIDE_REFS: Final[str] = "".join(f'<xs:group ref="g{index}" minOccurs="0"/>' for index in range(9))
_UPA_SHARED_SMALL: Final[str] = f'<xs:group name="s"><xs:choice>{_upa_names("s", 20)}</xs:choice></xs:group>'
_UPA_WIDE_MEMBER: Final[str] = _upa_wide("g", '<xs:element ref="m5"/>')
_UPA_WIDE_SMALL: Final[str] = _upa_wide("g", '<xs:group ref="s"/>')
_UPA_WIDE_LOCAL: Final[str] = _upa_wide("g", '<xs:any namespace="##local"/>')
_UPA_WIDE_A: Final[str] = _upa_wide("g1", _A_ELEMENT)
_UPA_WIDE_ONE_WILDCARD: Final[str] = _upa_wide("g1", '<xs:group ref="w"/>') + _upa_wide("g2", '<xs:group ref="w"/>')
_UPA_TWENTY_OPTIONAL: Final[str] = "".join(f'<xs:element name="z{index}" minOccurs="0"/>' for index in range(20))
# 41 groups larger than the 41 names of a large substitution group: once all are tables, the group joins name by name
_UPA_FORTY_ONE_WIDE: Final[str] = "".join(_upa_wide(f"g{index}", size=42) for index in range(41))
_UPA_FORTY_ONE_WIDE_REFS: Final[str] = "".join(f'<xs:group ref="g{index}" minOccurs="0"/>' for index in range(41))
_UPA_SMALL_HEADS: Final[str] = (
    '<xs:element name="ha"/><xs:element name="ma" substitutionGroup="ha"/>'
    '<xs:element name="hb"/><xs:element name="mb" substitutionGroup="hb"/>'
)


@pytest.mark.parametrize(
    ("definitions", "content", "clash"),
    [
        pytest.param(
            "",
            '<xs:sequence><xs:element name="a" minOccurs="0"/><xs:element name="a"/></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="optional-element-then-same-name",
        ),
        pytest.param(
            "",
            '<xs:choice><xs:element name="a"/><xs:element name="a"/></xs:choice>',
            _UPA_ELEMENT.format("a"),
            id="choice-of-one-name",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:element name="a" minOccurs="2" maxOccurs="3"/><xs:element name="a" minOccurs="0"/>'
            "</xs:sequence>",
            _UPA_ELEMENT.format("a"),
            id="open-count-then-same-name",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:element name="a" maxOccurs="unbounded"/><xs:element name="a"/></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="repeat-then-same-name",
        ),
        pytest.param(
            "",
            f"<xs:sequence><xs:choice><xs:sequence>{_A_ELEMENT * 3}</xs:sequence>{_A_ELEMENT}</xs:choice>"
            '<xs:element name="b"/></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="alternatives-start-alike",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:sequence minOccurs="0"><xs:element name="a" minOccurs="2" maxOccurs="unbounded"/>'
            '</xs:sequence><xs:element name="a" minOccurs="2" maxOccurs="unbounded"/></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="optional-run-before-run",
        ),
        pytest.param(
            "",
            f'<xs:sequence maxOccurs="unbounded">{_A_ELEMENT}<xs:element name="a" minOccurs="0"/></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="round-ends-beside-next-round",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:sequence maxOccurs="2"><xs:element name="a"/><xs:element name="b" minOccurs="0"/>'
            '</xs:sequence><xs:element name="b"/></xs:sequence>',
            _UPA_ELEMENT.format("b"),
            id="counted-rounds-meet-what-follows",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:choice maxOccurs="unbounded"><xs:element name="a"/><xs:element name="b"/></xs:choice>'
            '<xs:element name="b"/></xs:sequence>',
            _UPA_ELEMENT.format("b"),
            id="loop-meets-what-follows",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:any minOccurs="0" processContents="strict"/><xs:element name="b"/></xs:sequence>',
            _UPA_WILDCARD.format("b"),
            id="wildcard-then-element",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:element name="c" minOccurs="0"/><xs:any processContents="lax" minOccurs="0"/>'
            "</xs:sequence>",
            _UPA_WILDCARD.format("c"),
            id="optional-element-then-wildcard",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:element name="a" minOccurs="0"/><xs:any namespace="##local"/></xs:sequence>',
            _UPA_WILDCARD.format("a"),
            id="local-wildcard-takes-unqualified-name",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:any namespace="##other" minOccurs="0"/><xs:any namespace="urn:x"/></xs:sequence>',
            _UPA_WILDCARDS.format("##other", "urn:x"),
            id="other-wildcard-meets-listed-namespace",
        ),
        pytest.param(
            "",
            '<xs:choice><xs:any namespace="##local urn:x"/><xs:any namespace="urn:y urn:x"/></xs:choice>',
            _UPA_WILDCARDS.format("##local urn:x", "urn:y urn:x"),
            id="lists-share-a-namespace",
        ),
        pytest.param(
            _UPA_HEADS,
            '<xs:sequence><xs:element ref="h" minOccurs="0"/><xs:element name="m"/></xs:sequence>',
            _UPA_ELEMENT.format("m"),
            id="substitution-group-member",
        ),
        pytest.param(
            '<xs:element name="h" abstract="true"/><xs:element name="k" substitutionGroup="h" abstract="true"/>'
            '<xs:element name="m" substitutionGroup="k"/>',
            '<xs:sequence><xs:element ref="h" minOccurs="0"/><xs:element name="m"/></xs:sequence>',
            _UPA_ELEMENT.format("m"),
            id="member-past-an-abstract-member",
        ),
        pytest.param(
            '<xs:element name="h" abstract="true"/>',
            _UPA_UNREACHED.format('<xs:element ref="h" minOccurs="0"/>').join(("<xs:sequence>", "</xs:sequence>")),
            _UPA_ELEMENT.format("a"),
            id="optional-abstract-head-without-members",
        ),
        pytest.param(
            '<xs:element name="h"/><xs:element name="k" substitutionGroup="h"/>'
            '<xs:element name="m" substitutionGroup="k"/>',
            '<xs:choice><xs:element ref="h"/><xs:element name="m"/></xs:choice>',
            _UPA_ELEMENT.format("m"),
            id="member-two-heads-down",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="a"/></xs:sequence></xs:group>',
            f'<xs:sequence><xs:group ref="g" minOccurs="0"/>{_A_ELEMENT}</xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="optional-group-then-same-name",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="x"/><xs:element name="a" minOccurs="0"/>'
            "</xs:sequence></xs:group>",
            f'<xs:sequence><xs:group ref="g"/>{_A_ELEMENT}</xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="group-ends-beside-same-name",
        ),
        pytest.param(
            '<xs:complexType name="b"><xs:sequence><xs:element name="a" minOccurs="0"/></xs:sequence></xs:complexType>',
            f'<xs:complexContent><xs:extension base="b"><xs:sequence>{_A_ELEMENT}</xs:sequence></xs:extension>'
            "</xs:complexContent>",
            _UPA_ELEMENT.format("a"),
            id="extension-meets-base-end",
        ),
        pytest.param(
            "",
            '<xs:complexContent><xs:restriction base="xs:anyType"><xs:sequence><xs:element name="a" minOccurs="0"/>'
            f"{_A_ELEMENT}</xs:sequence></xs:restriction></xs:complexContent>",
            _UPA_ELEMENT.format("a"),
            id="restriction",
        ),
        pytest.param(
            "",
            '<xs:all><xs:element name="b"/><xs:element name="b" minOccurs="0"/></xs:all>',
            _UPA_ELEMENT.format("b"),
            id="all-repeats-a-name",
        ),
        pytest.param(
            "",
            _UPA_UNREACHED.format('<xs:any namespace="" minOccurs="0"/>').join(("<xs:sequence>", "</xs:sequence>")),
            _UPA_ELEMENT.format("a"),
            id="optional-wildcard-of-no-namespace",
        ),
        pytest.param(
            '<xs:group name="g"><xs:choice/></xs:group>',
            _UPA_UNREACHED.format('<xs:group ref="g" minOccurs="0"/>').join(("<xs:sequence>", "</xs:sequence>")),
            _UPA_ELEMENT.format("a"),
            id="optional-group-that-takes-nothing",
        ),
        pytest.param(
            "",
            '<xs:choice><xs:any/><xs:any namespace="##other"/></xs:choice>',
            _UPA_WILDCARDS.format("##any", "##other"),
            id="open-wildcards",
        ),
        pytest.param(
            "",
            '<xs:choice><xs:any/><xs:any namespace="urn:x"/></xs:choice>',
            _UPA_WILDCARDS.format("##any", "urn:x"),
            id="any-beside-listed-namespace",
        ),
        pytest.param(
            _UPA_AMBIGUOUS_GROUP,
            '<xs:sequence><xs:group ref="g"/></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="ambiguous-group",
        ),
        pytest.param(
            _UPA_AMBIGUOUS_GROUP,
            '<xs:sequence><xs:group ref="g" maxOccurs="2"/></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="ambiguous-group-repeated",
        ),
        pytest.param(
            _UPA_GROUP_A,
            '<xs:sequence><xs:any namespace="##local" minOccurs="0"/><xs:group ref="g"/></xs:sequence>',
            _UPA_WILDCARD.format("a"),
            id="wildcard-then-group",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="x"/><xs:element name="a" minOccurs="0"/>'
            "</xs:sequence></xs:group>",
            '<xs:sequence><xs:group ref="g"/><xs:any namespace="##local" minOccurs="0"/></xs:sequence>',
            _UPA_WILDCARD.format("a"),
            id="group-then-wildcard",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="##local"/></xs:sequence></xs:group>',
            '<xs:sequence><xs:group ref="g" minOccurs="0"/><xs:element name="a"/></xs:sequence>',
            _UPA_WILDCARD.format("a"),
            id="group-of-wildcard-then-element",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="x"/><xs:any namespace="##local" minOccurs="0"/>'
            "</xs:sequence></xs:group>",
            '<xs:sequence><xs:group ref="g"/><xs:element name="a" minOccurs="0"/></xs:sequence>',
            _UPA_WILDCARD.format("a"),
            id="group-ends-in-wildcard-then-element",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="##other"/></xs:sequence></xs:group>',
            '<xs:sequence><xs:any minOccurs="0"/><xs:group ref="g"/></xs:sequence>',
            _UPA_WILDCARDS.format("##other", "##any"),
            id="wildcard-then-group-of-wildcard",
        ),
        pytest.param(
            '<xs:group name="g1"><xs:sequence><xs:element name="a"/><xs:element name="x"/></xs:sequence></xs:group>'
            '<xs:group name="g2"><xs:sequence><xs:element name="a"/><xs:element name="y"/></xs:sequence></xs:group>',
            '<xs:choice><xs:group ref="g1"/><xs:group ref="g2"/></xs:choice>',
            _UPA_ELEMENT.format("a"),
            id="groups-start-alike",
        ),
        pytest.param(
            '<xs:group name="g1"><xs:sequence><xs:any namespace="##other"/></xs:sequence></xs:group>'
            '<xs:group name="g2"><xs:sequence><xs:any namespace="urn:x"/></xs:sequence></xs:group>',
            '<xs:choice><xs:group ref="g1"/><xs:group ref="g2"/></xs:choice>',
            _UPA_WILDCARDS.format("##other", "urn:x"),
            id="groups-start-with-wildcards-alike",
        ),
        pytest.param(
            '<xs:group name="g1"><xs:sequence><xs:element name="a"/></xs:sequence></xs:group>'
            '<xs:group name="g2"><xs:sequence><xs:any namespace="##local"/></xs:sequence></xs:group>',
            '<xs:choice><xs:group ref="g1"/><xs:group ref="g2"/></xs:choice>',
            _UPA_WILDCARD.format("a"),
            id="group-of-name-beside-group-of-wildcard",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="x"/><xs:element name="a" minOccurs="0"/>'
            "</xs:sequence></xs:group>",
            '<xs:sequence><xs:group ref="g"/><xs:choice><xs:element name="b"/><xs:element name="c"/>'
            '<xs:element name="d"/><xs:element name="a"/></xs:choice></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="group-end-meets-wide-state",
        ),
        pytest.param(
            _UPA_LARGE_HEAD,
            '<xs:choice><xs:element ref="h"/><xs:element ref="h"/></xs:choice>',
            _UPA_ELEMENT.format("h"),
            id="large-substitution-group-twice",
        ),
        pytest.param(
            f'{_UPA_LARGE_HEAD}<xs:group name="g"><xs:sequence><xs:element name="m5"/></xs:sequence></xs:group>',
            '<xs:choice><xs:element ref="h"/><xs:group ref="g"/></xs:choice>',
            _UPA_ELEMENT.format("m5"),
            id="group-starts-with-a-member-of-a-large-substitution-group",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="##other"/></xs:sequence></xs:group>',
            '<xs:sequence><xs:any minOccurs="0" maxOccurs="unbounded"/><xs:group ref="g"/></xs:sequence>',
            _UPA_WILDCARDS.format("##other", "##any"),
            id="open-wildcard-before-a-group-of-another",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="urn:y urn:x urn:x"/></xs:sequence></xs:group>',
            '<xs:sequence><xs:any namespace="urn:x" maxOccurs="unbounded"/><xs:group ref="g"/></xs:sequence>',
            _UPA_WILDCARDS.format("urn:y urn:x urn:x", "urn:x"),
            id="wildcard-before-a-group-of-one-listing-its-namespace",
        ),
        pytest.param(
            _upa_wide("g", _A_ELEMENT),
            '<xs:sequence><xs:element name="a" minOccurs="0"/><xs:group ref="g"/></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="element-before-a-wide-group-of-its-name",
        ),
        pytest.param(
            _UPA_NINE_WIDE,
            f'<xs:choice>{_UPA_NINE_WIDE_REFS}<xs:element name="g8_0"/></xs:choice>',
            _UPA_ELEMENT.format("g8_0"),
            id="element-after-nine-wide-groups-one-of-its-name",
        ),
        pytest.param(
            f"{_UPA_LARGE_HEAD}{_UPA_FORTY_ONE_WIDE}",
            '<xs:sequence><xs:element name="x"/><xs:element ref="h" minOccurs="0"/><xs:element ref="h" minOccurs="0"/>'
            f"{_UPA_FORTY_ONE_WIDE_REFS}</xs:sequence>",
            _UPA_ELEMENT.format("h"),
            id="large-substitution-group-twice-past-many-tables",
        ),
        pytest.param(
            f"{_UPA_LARGE_HEAD}{_UPA_WIDE_MEMBER}",
            '<xs:choice><xs:element ref="h"/><xs:group ref="g"/></xs:choice>',
            _UPA_ELEMENT.format("m5"),
            id="large-substitution-group-then-wide-group-with-a-member",
        ),
        pytest.param(
            f"{_UPA_LARGE_HEAD}{_UPA_WIDE_MEMBER}",
            '<xs:choice><xs:group ref="g"/><xs:element ref="h"/></xs:choice>',
            _UPA_ELEMENT.format("m5"),
            id="wide-group-with-a-member-then-large-substitution-group",
        ),
        pytest.param(
            f"{_UPA_SMALL_HEADS}{_upa_wide('g0')}{_upa_wide('g1')}",
            '<xs:sequence><xs:element ref="ha" minOccurs="0"/><xs:element ref="ha" minOccurs="0"/>'
            '<xs:group ref="g0" minOccurs="0"/><xs:group ref="g1" minOccurs="0"/></xs:sequence>',
            _UPA_ELEMENT.format("ha"),
            id="small-substitution-group-twice-past-wide-groups",
        ),
        pytest.param(
            '<xs:complexType name="b"><xs:sequence><xs:element name="x"/><xs:element name="a" minOccurs="0"/>'
            '</xs:sequence></xs:complexType><xs:complexType name="m"><xs:complexContent><xs:extension base="b">'
            '<xs:sequence><xs:element name="y" minOccurs="0"/></xs:sequence></xs:extension></xs:complexContent>'
            "</xs:complexType>",
            '<xs:complexContent><xs:extension base="m"><xs:sequence><xs:element name="a"/></xs:sequence>'
            "</xs:extension></xs:complexContent>",
            _UPA_ELEMENT.format("a"),
            id="extension-after-an-extension-that-may-add-nothing",
        ),
        pytest.param(
            f"{_UPA_WIDE_A}{_upa_wide('g2', _A_ELEMENT)}",
            '<xs:choice><xs:group ref="g1"/><xs:group ref="g2"/></xs:choice>',
            _UPA_ELEMENT.format("a"),
            id="wide-groups-sharing-a-name",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:sequence minOccurs="2" maxOccurs="2"><xs:element name="c" minOccurs="3"'
            ' maxOccurs="unbounded"/></xs:sequence><xs:element name="a" minOccurs="0"/>'
            '<xs:element name="c" minOccurs="0"/></xs:sequence>',
            _UPA_ELEMENT.format("c"),
            id="repeat-in-counted-rounds-meets-what-follows",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:choice minOccurs="2" maxOccurs="2"><xs:element name="e" minOccurs="2" maxOccurs="3"/>'
            '</xs:choice><xs:element name="e" minOccurs="0"/></xs:sequence>',
            _UPA_ELEMENT.format("e"),
            id="counted-element-in-counted-rounds-meets-what-follows",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="b" maxOccurs="2"/></xs:sequence></xs:group>',
            '<xs:sequence><xs:group ref="g" minOccurs="2" maxOccurs="2"/><xs:element name="b" minOccurs="0"/>'
            "</xs:sequence>",
            _UPA_ELEMENT.format("b"),
            id="group-in-counted-rounds-meets-what-follows",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:sequence minOccurs="2" maxOccurs="2"><xs:element name="b" maxOccurs="2"/>'
            '</xs:sequence><xs:any namespace="##local" processContents="skip" minOccurs="0"/></xs:sequence>',
            _UPA_WILDCARD.format("b"),
            id="wildcard-after-counted-rounds-of-a-repeat",
        ),
        pytest.param(
            '<xs:complexType name="b"><xs:sequence minOccurs="2" maxOccurs="2"><xs:element name="b" minOccurs="3"'
            ' maxOccurs="unbounded"/></xs:sequence></xs:complexType>',
            '<xs:complexContent><xs:extension base="b"><xs:sequence><xs:element name="b"/></xs:sequence>'
            "</xs:extension></xs:complexContent>",
            _UPA_ELEMENT.format("b"),
            id="extension-after-a-repeat-in-counted-rounds",
        ),
        pytest.param(
            '<xs:complexType name="b"><xs:choice minOccurs="2" maxOccurs="2"><xs:any namespace="urn:x"'
            ' processContents="skip" maxOccurs="3"/><xs:element name="b" maxOccurs="3"/></xs:choice></xs:complexType>',
            '<xs:complexContent><xs:extension base="b"><xs:sequence><xs:any namespace="urn:y urn:x"'
            ' processContents="skip"/></xs:sequence></xs:extension></xs:complexContent>',
            _UPA_WILDCARDS.format("urn:x", "urn:y urn:x"),
            id="extension-wildcard-after-a-wildcard-in-counted-rounds",
        ),
        pytest.param(
            "",
            f'<xs:sequence>{_UPA_ROUNDS_THAT_END_APART}<xs:element name="c"/></xs:sequence>',
            _UPA_ELEMENT.format("c"),
            id="counted-rounds-that-end-after-different-children",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:sequence minOccurs="2" maxOccurs="2"><xs:element name="c" minOccurs="0"/>'
            '<xs:element name="x" minOccurs="0" maxOccurs="0"/><xs:element name="d" maxOccurs="2"/></xs:sequence>'
            '<xs:element name="c"/></xs:sequence>',
            _UPA_ELEMENT.format("c"),
            id="counted-rounds-that-end-apart-around-a-particle-that-never-occurs",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="c" minOccurs="0"/><xs:element name="d" maxOccurs="2"/>'
            "</xs:sequence></xs:group>",
            '<xs:sequence><xs:group ref="g" minOccurs="2" maxOccurs="2"/><xs:element name="c"/></xs:sequence>',
            _UPA_ELEMENT.format("c"),
            id="counted-group-whose-rounds-end-after-different-children",
        ),
        pytest.param(
            f'<xs:complexType name="b">{_UPA_ROUNDS_THAT_END_APART}</xs:complexType>',
            '<xs:complexContent><xs:extension base="b"><xs:sequence><xs:element name="c"/></xs:sequence>'
            "</xs:extension></xs:complexContent>",
            _UPA_ELEMENT.format("c"),
            id="extension-after-counted-rounds-that-end-after-different-children",
        ),
        pytest.param(
            "",
            '<xs:sequence><xs:sequence minOccurs="2" maxOccurs="2"><xs:any namespace="urn:x" processContents="skip"'
            ' minOccurs="0"/><xs:element name="d" maxOccurs="2"/></xs:sequence><xs:any namespace="urn:x"'
            ' processContents="skip"/></xs:sequence>',
            _UPA_WILDCARDS.format("urn:x", "urn:x"),
            id="wildcard-after-counted-rounds-that-end-after-different-children",
        ),
        pytest.param(
            _UPA_GROUP_A,
            '<xs:choice><xs:sequence><xs:group ref="g"/><xs:element name="c"/></xs:sequence><xs:sequence>'
            '<xs:group ref="g"/><xs:element name="c"/></xs:sequence></xs:choice>',
            _UPA_ELEMENT.format("c"),
            id="group-twice-after-the-same-children",
        ),
        pytest.param(
            _UPA_GROUP_A,
            '<xs:sequence><xs:group ref="g" minOccurs="0"/><xs:group ref="g"/><xs:element name="a" minOccurs="0"/>'
            "</xs:sequence>",
            _UPA_ELEMENT.format("a"),
            id="optional-group-then-the-same-group",
        ),
        pytest.param(
            f'{_UPA_GROUP_A}<xs:group name="h"><xs:sequence><xs:group ref="g" minOccurs="0"/></xs:sequence></xs:group>',
            '<xs:sequence><xs:group ref="h"/><xs:group ref="g"/><xs:element name="a" minOccurs="0"/></xs:sequence>',
            _UPA_ELEMENT.format("a"),
            id="group-twice-through-another-group",
        ),
        pytest.param(
            f'{_UPA_GROUP_A}<xs:complexType name="b"><xs:sequence><xs:group ref="g" minOccurs="0"/></xs:sequence>'
            "</xs:complexType>",
            '<xs:complexContent><xs:extension base="b"><xs:sequence><xs:group ref="g"/>'
            '<xs:element name="a" minOccurs="0"/></xs:sequence></xs:extension></xs:complexContent>',
            _UPA_ELEMENT.format("a"),
            id="group-twice-through-the-base",
        ),
        pytest.param(
            _upa_doubled_groups(3),
            f'<xs:sequence><xs:group ref="g3"/>{_UPA_ROUNDS_THAT_END_APART}<xs:element name="c"/></xs:sequence>',
            _UPA_ELEMENT.format("c"),
            id="counted-rounds-that-end-after-different-children-after-doubled-groups",
        ),
    ],
)
def test_unique_particle_attribution_refuses(definitions: str, content: str, clash: str) -> None:
    # XSD 1.0 §3.8.6 cos-nonambig: the particle that takes a child follows from the children before it and its name
    message = f"the content model of complex type 'c' is ambiguous: {clash} (Unique Particle Attribution)"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        XMLSchema(_xsd(f'{definitions}<xs:complexType name="c">{content}</xs:complexType>'))


@pytest.mark.parametrize(
    "body",
    [
        pytest.param('<xs:element name="e">{}</xs:element>', id="global-element"),
        pytest.param(
            '<xs:complexType name="t"><xs:sequence><xs:element name="e">{}</xs:element></xs:sequence></xs:complexType>',
            id="local-element",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="e">{}</xs:element></xs:sequence></xs:group>',
            id="local-element-of-unused-group",
        ),
    ],
)
def test_unique_particle_attribution_names_the_element_of_an_anonymous_type(body: str) -> None:
    anonymous = '<xs:complexType><xs:sequence><xs:element name="a" minOccurs="0"/><xs:element name="a"/></xs:sequence>'
    message = "the content model of the complex type of element 'e' is ambiguous: two particles can take element 'a'"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}"):
        XMLSchema(_xsd(body.format(f"{anonymous}</xs:complexType>")))


@pytest.mark.parametrize(
    ("definitions", "children"),
    [
        pytest.param(
            '<xs:element name="h" abstract="true"/><xs:element name="m" substitutionGroup="h"/>'
            '<xs:complexType name="c"><xs:sequence><xs:element ref="h" minOccurs="0"/>'
            '<xs:element name="h" minOccurs="0"/></xs:sequence></xs:complexType>',
            "<m/>",
            id="abstract-head-beside-its-name",
        ),
        pytest.param(
            '<xs:element name="h"/><xs:element name="m" substitutionGroup="h" abstract="true"/>'
            '<xs:complexType name="c"><xs:sequence><xs:element ref="h" minOccurs="0"/><xs:element name="m"/>'
            "</xs:sequence></xs:complexType>",
            "<m/>",
            id="abstract-member-beside-its-name",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence><xs:element name="a" minOccurs="0"/><xs:element name="s"/>'
            f"{_A_ELEMENT}</xs:sequence></xs:complexType>",
            "<a/><s/><a/>",
            id="separator-between-optional-and-same-name",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:choice><xs:sequence><xs:element name="a"/><xs:element name="b"/>'
            '</xs:sequence><xs:sequence><xs:element name="c"/><xs:element name="d"/></xs:sequence></xs:choice>'
            "</xs:complexType>",
            "<c/><d/>",
            id="alternatives-start-apart",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence maxOccurs="unbounded"><xs:element name="a"/>'
            '<xs:element name="b" minOccurs="0"/></xs:sequence></xs:complexType>',
            "<a/><b/><a/><a/>",
            id="repeated-sequence",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence><xs:element name="a" minOccurs="2" maxOccurs="2"/>'
            '<xs:element name="a" minOccurs="0"/></xs:sequence></xs:complexType>',
            "<a/><a/><a/>",
            id="fixed-count-then-same-name",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence maxOccurs="3"><xs:element name="a" maxOccurs="2"/></xs:sequence>'
            "</xs:complexType>",
            "<a/><a/><a/><a/><a/>",
            id="one-particle-counted-twice",
        ),
        pytest.param(
            '<xs:complexType name="c" mixed="true"><xs:choice minOccurs="0" maxOccurs="unbounded">'
            '<xs:element name="b"/><xs:element name="i"/><xs:element name="span"/></xs:choice></xs:complexType>',
            "text<b/>more<i/><b/>",
            id="mixed-content",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence><xs:element name="a"/><xs:element name="b" minOccurs="0"/>'
            '<xs:any namespace="##other" processContents="lax" minOccurs="0" maxOccurs="unbounded"/></xs:sequence>'
            "</xs:complexType>",
            '<a/><o:x xmlns:o="urn:o"/><o:y xmlns:o="urn:o"/>',
            id="extensibility-wildcard-at-the-end",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence><xs:element name="title"/>'
            '<xs:element name="meta" minOccurs="0" maxOccurs="unbounded"/>'
            '<xs:choice minOccurs="0" maxOccurs="unbounded"><xs:element name="p"/><xs:element name="div"/>'
            '<xs:any namespace="##other" processContents="skip"/></xs:choice></xs:sequence></xs:complexType>',
            '<title/><meta/><p/><o:svg xmlns:o="urn:o"/><div/>',
            id="xhtml-like-body",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence><xs:element name="title" minOccurs="0"/>'
            '<xs:choice maxOccurs="unbounded"><xs:element name="para"/><xs:element name="itemizedlist"/></xs:choice>'
            "</xs:sequence></xs:complexType>",
            "<para/><itemizedlist/><para/>",
            id="docbook-like-section",
        ),
        pytest.param(
            f'<xs:complexType name="c"><xs:sequence>{_UPA_OPTIONAL_PROPERTIES}'
            '<xs:element name="extLst" minOccurs="0"/></xs:sequence></xs:complexType>',
            "<p3/><p17/><extLst/>",
            id="ooxml-like-properties",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:choice maxOccurs="unbounded">'
            '<xs:any namespace="##local" processContents="skip"/>'
            '<xs:any namespace="##other" processContents="skip"/></xs:choice></xs:complexType>',
            '<x/><o:y xmlns:o="urn:o"/>',
            id="local-and-other-wildcards",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="x" minOccurs="0"/></xs:sequence></xs:group>'
            '<xs:complexType name="c"><xs:sequence><xs:group ref="g"/><xs:group ref="g"/></xs:sequence>'
            "</xs:complexType>",
            "<x/><x/>",
            id="one-group-twice-is-one-particle",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="##other" processContents="skip" minOccurs="0"/>'
            '</xs:sequence></xs:group><xs:complexType name="c"><xs:sequence><xs:group ref="g"/><xs:group ref="g"/>'
            "</xs:sequence></xs:complexType>",
            '<o:x xmlns:o="urn:o"/><o:y xmlns:o="urn:o"/>',
            id="one-group-twice-is-one-wildcard",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="a" minOccurs="0"/>'
            f'{_A_ELEMENT}</xs:sequence></xs:group><xs:complexType name="c"><xs:sequence><xs:element name="b"/>'
            "</xs:sequence></xs:complexType>",
            "<b/>",
            id="group-no-type-uses",
        ),
        pytest.param(
            '<xs:complexType name="b"><xs:sequence><xs:element name="a"/><xs:element name="b" minOccurs="0"/>'
            '</xs:sequence></xs:complexType><xs:complexType name="c"><xs:complexContent><xs:extension base="b">'
            '<xs:sequence><xs:element name="d" minOccurs="0"/></xs:sequence></xs:extension></xs:complexContent>'
            "</xs:complexType>",
            "<a/><d/>",
            id="extension-adds-new-names",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:all><xs:element name="a" minOccurs="0"/><xs:element name="b"/>'
            '<xs:element name="c" minOccurs="0"/></xs:all></xs:complexType>',
            "<c/><b/>",
            id="all-of-distinct-names",
        ),
        pytest.param(
            f"{_upa_large_head('h1', 'p')}{_upa_large_head('h2', 'q')}"
            '<xs:complexType name="c"><xs:sequence maxOccurs="unbounded"><xs:choice maxOccurs="unbounded">'
            '<xs:element ref="h1"/><xs:element ref="h2"/></xs:choice></xs:sequence></xs:complexType>',
            "<p3/><q7/><h1/>",
            id="nested-loops-of-large-substitution-groups",
        ),
        pytest.param(
            f'{_UPA_LARGE_HEAD}<xs:group name="g"><xs:sequence>'
            '<xs:element ref="h" minOccurs="0" maxOccurs="unbounded"/>'
            '<xs:any namespace="##other" processContents="skip" minOccurs="0" maxOccurs="unbounded"/>'
            '<xs:element name="x" minOccurs="0"/>'
            '</xs:sequence></xs:group><xs:complexType name="c"><xs:sequence><xs:group ref="g"/>'
            '<xs:element name="y"/></xs:sequence></xs:complexType>',
            '<m1/><h/><o:z xmlns:o="urn:o"/><y/>',
            id="group-ends-in-repeats",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="##other" processContents="skip"/></xs:sequence>'
            '</xs:group><xs:complexType name="c"><xs:sequence><xs:group ref="g" minOccurs="0"/>'
            f"{_A_ELEMENT}</xs:sequence></xs:complexType>",
            "<a/>",
            id="group-of-other-wildcard-then-element",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="##other" processContents="skip"/></xs:sequence>'
            '</xs:group><xs:complexType name="c"><xs:choice><xs:group ref="g"/>'
            '<xs:any namespace="##local" processContents="skip"/></xs:choice></xs:complexType>',
            "<x/>",
            id="group-of-other-wildcard-beside-local-wildcard",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence maxOccurs="unbounded"><xs:choice maxOccurs="unbounded">'
            f'<xs:any namespace="##other" processContents="skip"/>{_A_ELEMENT}</xs:choice></xs:sequence>'
            "</xs:complexType>",
            '<a/><o:x xmlns:o="urn:o"/><a/>',
            id="wildcard-in-nested-loops",
        ),
        pytest.param(
            f'{_UPA_LARGE_HEAD}<xs:group name="g"><xs:sequence><xs:element name="x"/></xs:sequence></xs:group>'
            '<xs:complexType name="c"><xs:choice><xs:element ref="h"/><xs:group ref="g"/></xs:choice>'
            "</xs:complexType>",
            "<m5/>",
            id="large-substitution-group-beside-group",
        ),
        pytest.param(
            f'{_UPA_LARGE_HEAD}<xs:group name="g"><xs:sequence><xs:element name="x"/></xs:sequence></xs:group>'
            '<xs:complexType name="c"><xs:choice><xs:group ref="g"/><xs:element ref="h"/></xs:choice>'
            "</xs:complexType>",
            "<x/>",
            id="group-beside-large-substitution-group",
        ),
        pytest.param(
            '<xs:group name="g"><xs:choice><xs:sequence><xs:element name="x"/><xs:element name="a" minOccurs="0"/>'
            '</xs:sequence><xs:sequence><xs:element name="b"/><xs:element name="a" minOccurs="0"/></xs:sequence>'
            '</xs:choice></xs:group><xs:complexType name="c">'
            '<xs:sequence><xs:group ref="g"/><xs:element name="y"/></xs:sequence></xs:complexType>',
            "<b/><a/><y/>",
            id="name-ends-a-group-twice",
        ),
        pytest.param(
            f'<xs:complexType name="c"><xs:sequence><xs:element name="a"/>{_UPA_TWENTY_NAMES}{_A_ELEMENT}'
            "</xs:sequence></xs:complexType>",
            f"<a/>{''.join(f'<e{index}/>' for index in range(20))}<a/>",
            id="wide-model-names-one-name-twice",
        ),
        pytest.param(
            '<xs:group name="g1"><xs:sequence><xs:element name="x" minOccurs="0"/></xs:sequence></xs:group>'
            '<xs:group name="g2"><xs:sequence><xs:group ref="g1"/></xs:sequence></xs:group>'
            '<xs:complexType name="c"><xs:choice><xs:group ref="g1"/><xs:group ref="g2"/></xs:choice>'
            "</xs:complexType>",
            "<x/>",
            id="group-and-group-around-it-start-with-one-particle",
        ),
        pytest.param(
            f'{_UPA_LARGE_HEAD}<xs:group name="g"><xs:choice><xs:sequence><xs:element name="x"/>'
            '<xs:element ref="h" minOccurs="0"/></xs:sequence><xs:sequence><xs:element name="y"/>'
            '<xs:element ref="h" minOccurs="0"/></xs:sequence></xs:choice></xs:group><xs:complexType name="c">'
            '<xs:sequence><xs:group ref="g"/><xs:element name="z"/></xs:sequence></xs:complexType>',
            "<y/><m3/><z/>",
            id="large-substitution-group-ends-a-group-twice",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="urn:x urn:y" processContents="skip"/></xs:sequence>'
            '</xs:group><xs:complexType name="c"><xs:sequence>'
            '<xs:any namespace="urn:a urn:z" processContents="skip" maxOccurs="unbounded"/>'
            '<xs:group ref="g"/></xs:sequence></xs:complexType>',
            '<a:z xmlns:a="urn:a"/><x:z xmlns:x="urn:x"/>',
            id="wildcard-before-a-group-of-one-listing-other-namespaces",
        ),
        pytest.param(
            f'{_UPA_NINE_WIDE}<xs:complexType name="c"><xs:sequence>{_UPA_TWENTY_OPTIONAL}'
            f"{_UPA_NINE_WIDE_REFS}</xs:sequence></xs:complexType>",
            "<z3/><g8_0/>",
            id="element-before-nine-wide-groups",
        ),
        pytest.param(
            f'{_UPA_SHARED_SMALL}<xs:group name="ga"><xs:choice><xs:group ref="s"/>{_upa_names("a", 20)}</xs:choice>'
            f'</xs:group><xs:group name="gb"><xs:choice><xs:group ref="s"/>{_upa_names("b", 20)}</xs:choice>'
            '</xs:group><xs:complexType name="c"><xs:choice><xs:group ref="ga"/><xs:group ref="gb"/></xs:choice>'
            "</xs:complexType>",
            "<s0/>",
            id="wide-groups-sharing-a-group",
        ),
        pytest.param(
            f'{_UPA_SHARED_SMALL}{_UPA_WIDE_SMALL}<xs:complexType name="c"><xs:choice>'
            '<xs:group ref="s"/><xs:group ref="g"/></xs:choice></xs:complexType>',
            "<s3/>",
            id="group-beside-a-wide-group-around-it",
        ),
        pytest.param(
            f'{_UPA_SHARED_SMALL}{_UPA_WIDE_SMALL}<xs:complexType name="c"><xs:choice>'
            '<xs:group ref="g"/><xs:group ref="s"/></xs:choice></xs:complexType>',
            "<s3/>",
            id="wide-group-beside-a-group-it-holds",
        ),
        pytest.param(
            f'{_UPA_SMALL_HEADS}<xs:complexType name="c"><xs:choice><xs:element ref="hb"/><xs:element ref="ha"/>'
            "</xs:choice></xs:complexType>",
            "<ma/>",
            id="substitution-groups-apart-in-either-order",
        ),
        pytest.param(
            '<xs:group name="w"><xs:sequence><xs:any namespace="##other" processContents="skip"/></xs:sequence>'
            f'</xs:group>{_UPA_WIDE_ONE_WILDCARD}<xs:complexType name="c"><xs:choice><xs:group ref="g1"/>'
            '<xs:group ref="g2"/></xs:choice></xs:complexType>',
            '<o:x xmlns:o="urn:o"/>',
            id="wide-groups-sharing-a-wildcard",
        ),
        pytest.param(
            '<xs:element name="e" abstract="true"/><xs:complexType name="c"><xs:sequence>'
            '<xs:element ref="e" minOccurs="0"/><xs:element ref="e" minOccurs="0"/><xs:element name="z"/>'
            "</xs:sequence></xs:complexType>",
            "<z/>",
            id="abstract-head-without-members-twice",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence><xs:sequence minOccurs="2" maxOccurs="2">'
            '<xs:element name="c" minOccurs="0"/><xs:element name="a" minOccurs="2" maxOccurs="3"/></xs:sequence>'
            '<xs:element name="c" minOccurs="0"/></xs:sequence></xs:complexType>',
            "<a/><a/><a/><a/><a/><c/>",
            id="counted-rounds-whose-count-ends-them",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence><xs:sequence minOccurs="2" maxOccurs="2">'
            '<xs:sequence minOccurs="3" maxOccurs="3"><xs:element name="a" maxOccurs="unbounded"/>'
            '<xs:element name="x" minOccurs="0"/></xs:sequence><xs:element name="y" minOccurs="0"/></xs:sequence>'
            '<xs:element name="z" minOccurs="0"/></xs:sequence></xs:complexType>',
            "<a/><a/><a/><a/><a/><a/><y/><z/>",
            id="repeat-in-nested-counted-rounds",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:choice minOccurs="2" maxOccurs="2"><xs:any namespace="##local urn:x"'
            ' processContents="skip" maxOccurs="unbounded"/></xs:choice></xs:complexType>',
            "<a/><b/>",
            id="repeated-wildcard-in-counted-rounds",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:choice minOccurs="2" maxOccurs="5"><xs:sequence minOccurs="3" maxOccurs="3">'
            '<xs:element name="e" maxOccurs="2"/></xs:sequence></xs:choice></xs:complexType>',
            "<e/><e/><e/><e/><e/><e/>",
            id="counted-rounds-in-open-rounds",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence minOccurs="3" maxOccurs="3"><xs:sequence minOccurs="0"'
            ' maxOccurs="2"><xs:element name="c" maxOccurs="2"/></xs:sequence><xs:element name="a"/></xs:sequence>'
            "</xs:complexType>",
            "<c/><a/><a/><c/><c/><a/>",
            id="open-rounds-in-counted-rounds",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="b"/></xs:sequence></xs:group><xs:complexType name="c">'
            '<xs:sequence minOccurs="2" maxOccurs="2"><xs:group ref="g" minOccurs="2" maxOccurs="3"/>'
            '<xs:group ref="g"/></xs:sequence></xs:complexType>',
            "<b/><b/><b/><b/><b/><b/>",
            id="group-twice-in-counted-rounds",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="urn:x" processContents="skip"/></xs:sequence>'
            '</xs:group><xs:complexType name="c"><xs:choice minOccurs="2" maxOccurs="2"><xs:choice'
            ' maxOccurs="unbounded"><xs:group ref="g"/></xs:choice></xs:choice></xs:complexType>',
            '<x:a xmlns:x="urn:x"/><x:b xmlns:x="urn:x"/>',
            id="group-wildcard-repeated-in-counted-rounds",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:choice><xs:sequence><xs:element name="c" minOccurs="2" maxOccurs="2"/>'
            '<xs:any namespace="" processContents="skip"/></xs:sequence><xs:element name="d"/></xs:choice>'
            "</xs:complexType>",
            "<d/>",
            id="counted-element-before-a-wildcard-that-takes-nothing",
        ),
        pytest.param(
            f'<xs:complexType name="c"><xs:sequence>{_UPA_ROUNDS_THAT_END_APART}<xs:element name="e"/></xs:sequence>'
            "</xs:complexType>",
            "<d/><d/><c/><d/><e/>",
            id="counted-rounds-that-end-after-different-children-before-another-name",
        ),
        pytest.param(
            f'<xs:complexType name="c">{_UPA_ROUNDS_THAT_END_APART}</xs:complexType>',
            "<d/><d/><c/><d/>",
            id="counted-rounds-that-end-after-different-children",
        ),
        pytest.param(
            f'<xs:complexType name="c"><xs:sequence>{_UPA_ROUNDS_THAT_END_APART}<xs:any namespace=""'
            ' processContents="skip" minOccurs="0"/><xs:element name="e"/></xs:sequence></xs:complexType>',
            "<d/><d/><c/><d/><e/>",
            id="counted-rounds-that-end-after-different-children-before-a-wildcard-that-takes-nothing",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence minOccurs="2" maxOccurs="2"><xs:sequence>'
            '<xs:element name="c" minOccurs="0"/><xs:element name="d" minOccurs="0"/></xs:sequence></xs:sequence>'
            "</xs:complexType>",
            "<c/><d/><c/>",
            id="counted-rounds-of-a-sequence-that-may-take-nothing",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence><xs:sequence maxOccurs="2"/><xs:element name="a"/></xs:sequence>'
            "</xs:complexType>",
            "<a/>",
            id="counted-rounds-of-an-empty-sequence-before-a-name",
        ),
        pytest.param(
            f'{_UPA_GROUP_A}<xs:complexType name="c"><xs:choice><xs:sequence><xs:group ref="g"/><xs:element name="c"/>'
            '</xs:sequence><xs:sequence><xs:group ref="g"/><xs:element name="e"/></xs:sequence></xs:choice>'
            "</xs:complexType>",
            "<a/><e/>",
            id="group-twice-before-different-names",
        ),
        pytest.param(
            f'{_UPA_GROUP_A}<xs:complexType name="c"><xs:sequence><xs:group ref="g" minOccurs="0"/>'
            '<xs:group ref="g"/></xs:sequence></xs:complexType>',
            "<a/><a/>",
            id="optional-group-then-the-same-group",
        ),
        pytest.param(
            f'{_UPA_GROUP_A}<xs:group name="h"><xs:sequence><xs:element name="c"/></xs:sequence></xs:group>'
            '<xs:complexType name="c"><xs:sequence><xs:group ref="g" minOccurs="0"/><xs:group ref="h"/>'
            '<xs:element name="a" minOccurs="0"/></xs:sequence></xs:complexType>',
            "<a/><c/><a/>",
            id="two-groups-then-a-name-of-the-first",
        ),
    ],
)
def test_unique_particle_attribution_accepts(definitions: str, children: str) -> None:
    assert check(_xsd(f'{definitions}<xs:element name="r" type="c"/>'), f"<r>{children}</r>").valid


@pytest.mark.parametrize(
    ("definitions", "children"),
    [
        pytest.param(
            '<xs:element name="_Feature" abstract="true"/><xs:element name="Road" substitutionGroup="t:_Feature"/>'
            '<xs:element name="River" substitutionGroup="t:_Feature"/><xs:element name="name"/>'
            '<xs:complexType name="c"><xs:sequence><xs:element ref="t:name" minOccurs="0"/>'
            '<xs:element name="featureMember" minOccurs="0" maxOccurs="unbounded"><xs:complexType><xs:sequence>'
            '<xs:element ref="t:_Feature"/></xs:sequence></xs:complexType></xs:element>'
            '<xs:any namespace="##other" processContents="lax" minOccurs="0" maxOccurs="unbounded"/>'
            "</xs:sequence></xs:complexType>",
            "<t:name/><t:featureMember><t:Road/></t:featureMember><t:featureMember><t:River/></t:featureMember>",
            id="gml-like-collection",
        ),
        pytest.param(
            '<xs:element name="h" block="substitution"/><xs:element name="m" substitutionGroup="t:h"/>'
            '<xs:complexType name="c"><xs:sequence><xs:element ref="t:h" minOccurs="0"/><xs:element name="m"/>'
            "</xs:sequence></xs:complexType>",
            "<t:m/>",
            id="blocked-substitution",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:sequence><xs:element name="a" minOccurs="0"/>'
            '<xs:any namespace="##other" processContents="skip"/></xs:sequence></xs:complexType>',
            '<t:a/><o:a xmlns:o="urn:o"/>',
            id="other-wildcard-beside-target-name",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:any namespace="urn:t" processContents="skip" minOccurs="0"/>'
            '</xs:sequence></xs:group><xs:complexType name="c"><xs:sequence>'
            '<xs:any namespace="##local" processContents="skip" minOccurs="0" maxOccurs="unbounded"/>'
            '<xs:group ref="t:g"/></xs:sequence>'
            "</xs:complexType>",
            "<t:q/>",
            id="wildcard-listing-the-target-namespace",
        ),
    ],
)
def test_unique_particle_attribution_accepts_in_a_target_namespace(definitions: str, children: str) -> None:
    schema = _xsd(
        f'{definitions}<xs:element name="r" type="t:c"/>',
        ' targetNamespace="urn:t" xmlns:t="urn:t" elementFormDefault="qualified"',
    )
    assert check(schema, f'<t:r xmlns:t="urn:t">{children}</t:r>').valid


_UPA_TARGET: Final[str] = ' targetNamespace="urn:t" xmlns:t="urn:t" elementFormDefault="qualified"'


@pytest.mark.parametrize(
    ("extra", "wildcard", "clash"),
    [
        pytest.param(
            '<xs:any namespace="##other"/>',
            'namespace="##other"',
            _UPA_WILDCARDS.format("##other", "##other"),
            id="open-beside-open",
        ),
        pytest.param(
            '<xs:any namespace="urn:y urn:x"/>',
            'namespace="urn:x"',
            _UPA_WILDCARDS.format("urn:y urn:x", "urn:x"),
            id="list-beside-list",
        ),
        pytest.param(
            '<xs:any namespace="##local"/>',
            'namespace="##local"',
            _UPA_WILDCARDS.format("##local", "##local"),
            id="local-beside-local",
        ),
        pytest.param(
            '<xs:any namespace="urn:x"/>',
            'namespace="##other"',
            _UPA_WILDCARDS.format("urn:x", "##other"),
            id="open-beside-list",
        ),
        pytest.param(
            '<xs:any namespace="##other"/>',
            'namespace="urn:q"',
            _UPA_WILDCARDS.format("##other", "urn:q"),
            id="list-beside-open",
        ),
        pytest.param("", 'namespace="##targetNamespace"', _UPA_WILDCARD.format("g_32"), id="target-beside-names"),
    ],
)
def test_unique_particle_attribution_refuses_a_wildcard_before_a_wide_group(
    extra: str, wildcard: str, clash: str
) -> None:
    message = f"the content model of complex type 'c' is ambiguous: {clash} (Unique Particle Attribution)"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        XMLSchema(
            _xsd(
                f'{_upa_wide("g", extra)}<xs:complexType name="c"><xs:sequence>'
                f'<xs:any {wildcard} minOccurs="0" maxOccurs="unbounded"/><xs:group ref="t:g"/></xs:sequence>'
                "</xs:complexType>",
                _UPA_TARGET,
            )
        )


@pytest.mark.parametrize(
    "lead", [pytest.param("", id="at-the-start"), pytest.param('<xs:element name="x"/>', id="past-a-required-element")]
)
def test_unique_particle_attribution_refuses_a_name_before_a_wide_group_of_its_namespace(lead: str) -> None:
    schema = _xsd(
        f'{_UPA_WIDE_LOCAL}<xs:complexType name="c"><xs:sequence>{lead}'
        '<xs:element name="q" form="unqualified" minOccurs="0"/><xs:group ref="t:g"/></xs:sequence></xs:complexType>',
        _UPA_TARGET,
    )
    message = (
        f"the content model of complex type 'c' is ambiguous: {_UPA_WILDCARD.format('q')} (Unique Particle Attribution)"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        XMLSchema(schema)


@pytest.mark.parametrize(
    ("extra", "wildcard", "children"),
    [
        pytest.param(
            '<xs:any namespace="urn:x urn:y" processContents="skip"/>',
            'namespace="urn:a urn:z"',
            '<a:z xmlns:a="urn:a"/><x:z xmlns:x="urn:x"/>',
            id="lists-apart",
        ),
        pytest.param(
            '<xs:any namespace="##local" processContents="skip"/>',
            'namespace="##other"',
            '<o:z xmlns:o="urn:o"/><z/>',
            id="other-beside-local",
        ),
    ],
)
def test_unique_particle_attribution_accepts_a_wildcard_before_a_wide_group(
    extra: str, wildcard: str, children: str
) -> None:
    schema = _xsd(
        f'{_upa_wide("g", extra)}<xs:complexType name="c"><xs:sequence>'
        f'<xs:any {wildcard} processContents="skip" minOccurs="0" maxOccurs="unbounded"/><xs:group ref="t:g"/>'
        '</xs:sequence></xs:complexType><xs:element name="r" type="t:c"/>',
        _UPA_TARGET,
    )
    assert check(schema, f'<t:r xmlns:t="urn:t">{children}</t:r>').valid


def test_unique_particle_attribution_tells_apart_names_that_share_a_hash_slot() -> None:
    # urn:v1 and urn:v30, and urn:u0 and the names e63 and e250, share slots of a small schema's 64 slot name table
    wildcards = "".join(
        f'<xs:any namespace="{uri}" processContents="skip" minOccurs="0"/>' for uri in ("urn:u0", "urn:v1", "urn:v30")
    )
    schema = _xsd(
        f'<xs:element name="r"><xs:complexType><xs:sequence><xs:element name="e250" minOccurs="0"/>{wildcards}'
        '<xs:element name="e63" minOccurs="0"/></xs:sequence></xs:complexType></xs:element>'
    )
    assert check(schema, '<r><e250/><v:x xmlns:v="urn:v30"/><e63/></r>').valid


def test_unique_particle_attribution_compares_nested_substitution_groups() -> None:
    # k and its members stand in for h too, and each group is large enough to be compared as a whole
    members = "".join(f'<xs:element name="m{index}" substitutionGroup="h"/>' for index in range(40))
    members += "".join(f'<xs:element name="n{index}" substitutionGroup="k"/>' for index in range(40))
    with pytest.raises(
        ValueError, match=r"^the content model of complex type 'c' is ambiguous: two particles can take "
    ):
        XMLSchema(
            _xsd(
                f'<xs:element name="h"/><xs:element name="k" substitutionGroup="h"/>{members}<xs:complexType name="c">'
                '<xs:choice><xs:element ref="h"/><xs:element ref="k"/></xs:choice></xs:complexType>'
            )
        )


@pytest.mark.parametrize(
    ("children", "valid"),
    [
        pytest.param("<a>1</a><a>x</a>", True, id="second-child-of-the-name-goes-to-the-wildcard"),
        pytest.param("<a>1</a><a>x</a><b/>", False, id="no-match"),
    ],
)
def test_wildcard_after_element_of_its_name(children: str, *, valid: bool) -> None:
    # the element and the wildcard never compete for one child, yet the wildcard takes a child the model names
    schema = _repeated_schema(
        '<xs:sequence><xs:element name="a" type="xs:int"/><xs:any processContents="lax"/></xs:sequence>'
    )
    assert check(schema, f"<r>{children}</r>").valid is valid


def test_unique_particle_attribution_names_the_first_type_to_meet_an_ambiguous_base() -> None:
    # c comes first and checks its base b on the way: the content model of c holds that of b
    message = "the content model of complex type 'c' is ambiguous: two particles can take element 'a'"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}"):
        XMLSchema(
            _xsd(
                '<xs:complexType name="c"><xs:complexContent><xs:extension base="b"><xs:sequence>'
                '<xs:element name="x"/></xs:sequence></xs:extension></xs:complexContent></xs:complexType>'
                '<xs:complexType name="b"><xs:sequence><xs:element name="a" minOccurs="0"/>'
                f"{_A_ELEMENT}</xs:sequence></xs:complexType>"
            )
        )


@pytest.mark.parametrize(
    ("definitions", "content", "children", "valid"),
    [
        pytest.param(
            "",
            '<xs:element name="a" minOccurs="0" maxOccurs="0"/><xs:element name="a"/>',
            "",
            False,
            id="particle-never-occurs",
        ),
        pytest.param(
            "", _UPA_UNREACHED.format('<xs:any namespace=""/>'), "<a/>", False, id="past-a-wildcard-of-no-namespace"
        ),
        pytest.param("", _UPA_UNREACHED.format("<xs:choice/>"), "<a/>", False, id="past-an-empty-choice"),
        pytest.param(
            '<xs:element name="h" abstract="true"/>',
            _UPA_UNREACHED.format('<xs:element ref="h"/>'),
            "<a/>",
            False,
            id="past-an-abstract-head-without-members",
        ),
        pytest.param(
            '<xs:group name="g"><xs:choice/></xs:group>',
            _UPA_UNREACHED.format('<xs:group ref="g"/>'),
            "<a/>",
            False,
            id="past-a-group-that-takes-nothing",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="a" minOccurs="0"/><xs:element name="a"/></xs:sequence>'
            "</xs:group>",
            '<xs:choice/><xs:group ref="g"/>',
            "<a/>",
            False,
            id="ambiguous-group-never-reached",
        ),
        pytest.param(
            '<xs:group name="g"><xs:choice><xs:element name="x"/><xs:sequence maxOccurs="2">'
            '<xs:element name="a" minOccurs="0"/><xs:choice/></xs:sequence></xs:choice></xs:group>',
            '<xs:group ref="g"/><xs:element name="a"/>',
            "<x/><a/>",
            True,
            id="round-that-never-ends",
        ),
    ],
)
def test_unique_particle_attribution_skips_particles_never_reached(
    definitions: str, content: str, children: str, *, valid: bool
) -> None:
    # a particle that takes no child, and one only reached past a particle that takes no sequence, compete with no other
    schema = _xsd(
        f'{definitions}<xs:complexType name="c"><xs:sequence>{content}</xs:sequence></xs:complexType>'
        '<xs:element name="r" type="c"/>'
    )
    assert check(schema, f"<r>{children}</r>").valid is valid


def test_unique_particle_attribution_skips_an_extension_of_a_base_that_takes_nothing() -> None:
    schema = _xsd(
        '<xs:complexType name="b"><xs:choice/></xs:complexType><xs:complexType name="c"><xs:complexContent>'
        '<xs:extension base="b"><xs:sequence><xs:element name="a" minOccurs="0"/><xs:element name="a"/>'
        '</xs:sequence></xs:extension></xs:complexContent></xs:complexType><xs:element name="r" type="c"/>'
    )
    assert not check(schema, "<r><a/></r>").valid


def _upa_optional_names(count: int) -> str:
    return "".join(f'<xs:element name="e{index}" minOccurs="0"/>' for index in range(count))


def _upa_wildcards(count: int, prefix: str) -> str:
    return "".join(f'<xs:any namespace="urn:{prefix}{index}" minOccurs="0"/>' for index in range(count))


def _upa_heads(count: int, members: int) -> str:
    refs = "".join(f'<xs:element ref="h{index}"/>' for index in range(count))
    heads = "".join(
        f'<xs:element name="h{index}"/><xs:element name="m{index}_{member}" substitutionGroup="h{index}"/>'
        if member == 0
        else f'<xs:element name="m{index}_{member}" substitutionGroup="h{index}"/>'
        for index in range(count)
        for member in range(members)
    )
    return _xsd(
        f'<xs:element name="r"><xs:complexType><xs:choice maxOccurs="unbounded">{refs}</xs:choice></xs:complexType>'
        f"</xs:element>{heads}"
    )


@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(
            lambda count: _repeated_schema(
                f"<xs:sequence>{_upa_optional_names(count)}"
                '<xs:any namespace="##other" minOccurs="0" maxOccurs="unbounded"/></xs:sequence>'
            ),
            id="optional-names-then-wildcard",
        ),
        pytest.param(
            lambda count: _repeated_schema(
                "".join([
                    "<xs:sequence>",
                    *(
                        f'<xs:choice minOccurs="0" maxOccurs="unbounded"><xs:element name="a{index}"/>'
                        f'<xs:element name="b{index}"/></xs:choice>'
                        for index in range(count)
                    ),
                    "</xs:sequence>",
                ])
            ),
            id="repeated-choices",
        ),
        pytest.param(lambda count: _upa_heads(count, 2), id="choice-of-small-substitution-groups"),
        pytest.param(lambda count: _upa_heads(count, 40), id="choice-of-large-substitution-groups"),
        pytest.param(
            lambda count: _xsd(
                "".join([
                    f'<xs:group name="g"><xs:sequence>{_upa_optional_names(count)}</xs:sequence></xs:group>',
                    *(
                        f'<xs:complexType name="t{index}"><xs:sequence><xs:element name="s"/><xs:group ref="g"/>'
                        '<xs:element name="z" minOccurs="0"/></xs:sequence></xs:complexType>'
                        for index in range(count)
                    ),
                ])
            ),
            id="group-every-type-uses",
        ),
        pytest.param(
            lambda count: _xsd(
                f'<xs:complexType name="c"><xs:sequence>{_upa_wildcards(count, "n")}</xs:sequence></xs:complexType>'
            ),
            id="wildcards-of-distinct-namespaces",
        ),
        pytest.param(
            lambda count: _xsd(
                f'<xs:group name="g"><xs:sequence>{_upa_wildcards(count, "n")}</xs:sequence></xs:group>'
                f'<xs:complexType name="c"><xs:sequence>{_upa_wildcards(count, "m")}<xs:group ref="g"/></xs:sequence>'
                "</xs:complexType>"
            ),
            id="wildcards-before-a-group-of-wildcards",
        ),
    ],
)
def test_unique_particle_attribution_compiles_linearly(shape: Callable[[int], str], work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda count: partial(XMLSchema, shape(count)), (200, 800))


def test_unique_particle_attribution_keeps_no_copy_per_type(peak_bytes: PeakBytes) -> None:
    # 3000 types reach the end of one group of 300 optional names: each meets the group's one table, not a copy of
    # it, so the peak stays near that of a group of one name
    script: Final[str] = (
        "import sys, tracemalloc\nfrom turbohtml.validate import XMLSchema\n"
        "names = ''.join(f'<xs:element name=\"e{index}\" minOccurs=\"0\"/>' for index in range(int(sys.argv[1])))\n"
        "types = ''.join(f'<xs:complexType name=\"t{index}\"><xs:sequence><xs:element name=\"s\"/>'"
        ' \'<xs:group ref="g"/><xs:element name="z" minOccurs="0"/></xs:sequence></xs:complexType>\''
        " for index in range(3000))\n"
        'source = (\'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:group name="g"><xs:sequence>\''
        " + names + '</xs:sequence></xs:group>' + types + '</xs:schema>')\n"
        "tracemalloc.start()\nXMLSchema(source)\nprint(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, ("300",)) < peak_bytes(script, ("1",)) * 3 // 2


_UPA_TABLE_RUN: Final[str] = "".join([
    *(f'<xs:element name="x{index}" minOccurs="0"/>' for index in range(50)),
    *(f'<xs:group ref="t{group}" minOccurs="0"/>' for group in range(64)),
])
_UPA_CLASH_RUN: Final[str] = '<xs:element name="a" minOccurs="0"/><xs:element name="a"/>'
_UPA_CLASH: Final[str] = (
    f'<xs:complexType name="clash"><xs:sequence>{_UPA_CLASH_RUN}</xs:sequence></xs:complexType>'
    '<xs:element name="r" type="clash"/>'
)


def _upa_big(kind: str, *, large: bool, clash: str = "") -> str:
    # a model within its allowance when small and past it when large, as a type, a group after its type, a base after
    # its type, or a run of wide groups whose tables it compares pair by pair; the walk meets a clash leading it last
    if kind == "pairs":
        return _upa_pairs(64 if large else 16, clash)
    model = f"<xs:sequence>{clash}{_upa_nested(390 if large else 10)}</xs:sequence>"
    return {
        "nested": f'<xs:complexType name="big">{model}</xs:complexType>',
        "group": '<xs:complexType name="big"><xs:group ref="g"/></xs:complexType>'
        f'<xs:group name="g">{model}</xs:group>',
        "base": '<xs:complexType name="big"><xs:complexContent><xs:extension base="b"/></xs:complexContent>'
        f'</xs:complexType><xs:complexType name="b">{model}</xs:complexType>',
    }[kind]


def _upa_pairs(groups: int, clash: str) -> str:
    # each of the optional wide groups meets the tables of those after it, one comparison of 65 names per pair
    wide = "".join(_upa_wide(f"t{group}", size=65) for group in range(groups))
    references = "".join(f'<xs:group ref="t{group}" minOccurs="0"/>' for group in range(groups))
    return f'{wide}<xs:complexType name="big"><xs:sequence>{clash}{references}</xs:sequence></xs:complexType>'


def _upa_nested(depth: int) -> str:
    # each level copies the first particles of the levels inside it, as all of them may come first
    model = '<xs:element name="leaf" minOccurs="0"/>'
    for level in range(depth):
        names = "".join(f'<xs:element name="x{level}_{index}" minOccurs="0"/>' for index in range(20))
        model = f'<xs:sequence minOccurs="0">{names}{model}</xs:sequence>'
    return model


_UPA_BIG_KINDS: Final[tuple[str, ...]] = ("nested", "pairs", "group", "base")


@pytest.mark.parametrize(
    "definitions",
    [pytest.param(_upa_big(kind, large=False, clash=_UPA_CLASH_RUN), id=kind) for kind in _UPA_BIG_KINDS],
)
def test_unique_particle_attribution_checks_a_model_within_its_allowance(definitions: str) -> None:
    with pytest.raises(ValueError, match=r"^the content model of complex type 'big' is ambiguous"):
        XMLSchema(_xsd(definitions))


@pytest.mark.parametrize(
    ("definitions", "children"),
    [
        pytest.param(_upa_big(kind, large=True, clash=_UPA_CLASH_RUN), children, id=kind)
        for kind, children in zip(
            _UPA_BIG_KINDS, ("<a/><leaf/>", "<a/><t0_0/>", "<a/><leaf/>", "<a/><leaf/>"), strict=False
        )
    ],
)
def test_unique_particle_attribution_compiles_a_model_past_its_allowance_unchecked(
    definitions: str, children: str
) -> None:
    # a type over a group or base past its allowance cannot be checked either
    schema = XMLSchema(_xsd(f'{definitions}<xs:element name="r" type="big"/>'))
    assert schema.validate(parse_xml(f"<r>{children}</r>")).valid


@pytest.mark.parametrize(
    "definitions",
    [
        *(
            pytest.param(f"{_UPA_CLASH}{_upa_big(kind, large=True)}", id=f"{kind}-clash-first")
            for kind in _UPA_BIG_KINDS
        ),
        *(
            pytest.param(f"{_upa_big(kind, large=True)}{_UPA_CLASH}", id=f"{kind}-clash-last")
            for kind in _UPA_BIG_KINDS
        ),
    ],
)
def test_unique_particle_attribution_checks_the_models_beside_one_past_its_allowance(definitions: str) -> None:
    with pytest.raises(ValueError, match=r"^the content model of complex type 'clash' is ambiguous"):
        XMLSchema(_xsd(definitions))


_UPA_ABSTRACT_CHAIN: Final[str] = "".join([
    # each head's table reads the substitution group below it, the chain of heads under it included, while its 1,000
    # abstract members each add no entry
    '<xs:element name="h0" abstract="true"/>',
    *(f'<xs:element name="h{level}" abstract="true" substitutionGroup="h{level - 1}"/>' for level in range(1, 99)),
    *(
        f'<xs:element name="m{level}_{index}" abstract="true" substitutionGroup="h{level}"/>'
        for level in range(99)
        for index in range(1000)
    ),
])
# the walk meets the optional particle after the references, so it finds the check already spent
_UPA_HEAD_REFERENCES: Final[str] = (
    '<xs:sequence><xs:element name="z" minOccurs="0"/><xs:choice>'
    f"{''.join(f'<xs:element ref={chr(34)}h{level}{chr(34)}/>' for level in range(99))}</xs:choice></xs:sequence>"
)


@pytest.mark.parametrize(
    "definitions",
    [
        pytest.param(
            f'{_UPA_ABSTRACT_CHAIN}<xs:complexType name="heads">{_UPA_HEAD_REFERENCES}</xs:complexType>',
            id="substitution-group-tables",
        ),
        pytest.param(
            f'{_UPA_ABSTRACT_CHAIN}<xs:complexType name="heads"><xs:group ref="g"/></xs:complexType><xs:group name="g">'
            f"{_UPA_HEAD_REFERENCES}</xs:group>",
            id="substitution-group-tables-in-a-group-after-its-type",
        ),
        pytest.param(
            f'{_UPA_ABSTRACT_CHAIN}<xs:complexType name="heads"><xs:complexContent><xs:extension base="b"/>'
            f'</xs:complexContent></xs:complexType><xs:complexType name="b">{_UPA_HEAD_REFERENCES}'
            "</xs:complexType>",
            id="substitution-group-tables-in-a-base-after-its-type",
        ),
        pytest.param(
            "".join([
                *(_upa_wide(f"t{group}", size=65) for group in range(64)),
                *(
                    f'<xs:group name="h{group}"><xs:choice>{_upa_names("x", 50)}</xs:choice></xs:group>'
                    for group in range(400)
                ),
                *(
                    f'<xs:group name="g{index}"><xs:sequence>{_UPA_TABLE_RUN}</xs:sequence></xs:group>'
                    f'<xs:complexType name="c{index}"><xs:group ref="g{index}"/></xs:complexType>'
                    for index in range(200)
                ),
            ]),
            id="groups-of-tables",
        ),
    ],
)
def test_unique_particle_attribution_stops_past_the_schema_allowance(definitions: str) -> None:
    # models each within their own allowance can still add up past the whole check's, which stops it for the models
    # after: here the tables of substitution groups the models share, or 200 groups that each look 50 names up in the
    # 400 groups that list them
    schema = XMLSchema(_xsd(f"{definitions}{_UPA_CLASH}"))
    assert schema.validate(parse_xml("<r><a/></r>")).valid
    assert schema.validate(parse_xml("<r><a/><a/></r>")).valid
    assert not schema.validate(parse_xml("<r><a/><a/><a/></r>")).valid


_UPA_ROUNDS_CLASH: Final[str] = (
    f'<xs:complexType name="rounds"><xs:sequence>{_UPA_ROUNDS_THAT_END_APART}<xs:element name="c"/></xs:sequence>'
    "</xs:complexType>"
)


def test_unique_particle_attribution_gives_up_the_search_of_a_model_past_its_allowance() -> None:
    # the search for a clash between two places of one particle has an allowance per model: the ambiguous model past
    # it compiles, and the search still refuses the model after it
    message = "the content model of complex type 'rounds' is ambiguous: two particles can take element 'c'"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}"):
        XMLSchema(_xsd(f"{_upa_wide_rounds('wide', 2000, 'c')}{_UPA_ROUNDS_CLASH}"))


def _upa_wide_rounds(name: str, count: int, last: str) -> str:
    # a repeated choice of `count` names gives the search `count` states of `count` names each before the rounds
    names = "".join(f'<xs:element name="e{index}"/>' for index in range(count))
    return (
        f'<xs:complexType name="{name}"><xs:sequence><xs:choice maxOccurs="unbounded">{names}</xs:choice>'
        f'{_UPA_ROUNDS_THAT_END_APART}<xs:element name="{last}"/></xs:sequence></xs:complexType>'
    )


def test_unique_particle_attribution_gives_up_the_search_of_a_model_whose_groups_expand_past_its_allowance() -> None:
    # the search builds the model with its groups in place within the allowance of a model the schema's size: 2,048
    # copies of a group's particle are past it, where three levels of doubled groups are refused
    schema = XMLSchema(
        _xsd(
            f'{_upa_doubled_groups(11)}<xs:complexType name="c"><xs:sequence><xs:group ref="g11"/>'
            f'{_UPA_ROUNDS_THAT_END_APART}<xs:element name="c"/></xs:sequence></xs:complexType>'
            '<xs:element name="r" type="c"/>'
        )
    )
    assert schema.validate(parse_xml("<r><a/><d/><c/><d/><c/></r>")).valid


@pytest.mark.parametrize(
    "spending",
    [
        pytest.param(
            "".join(_upa_wide_rounds(f"wide{index}", 300, "x") for index in range(40)), id="searches-of-wide-models"
        ),
        pytest.param(
            "".join([
                *(
                    f'<xs:group name="g{index}"><xs:sequence><xs:element name="e{index}"/></xs:sequence></xs:group>'
                    for index in range(1000)
                ),
                '<xs:group name="h"><xs:sequence>',
                *(f'<xs:group ref="g{index}"/>' for index in range(1000)),
                "</xs:sequence></xs:group>",
                *(f'<xs:complexType name="t{index}"><xs:group ref="h"/></xs:complexType>' for index in range(1000)),
            ]),
            id="types-that-each-reach-a-thousand-groups",
        ),
    ],
)
def test_unique_particle_attribution_stops_searching_past_the_schema_allowance(spending: str) -> None:
    # the searches, and the checks of which groups a model reaches twice, share one allowance over the schema: past it
    # an ambiguous model that needs two places of one particle compiles, while the check of one place at a time still
    # refuses the model after it
    with pytest.raises(ValueError, match=r"^the content model of complex type 'clash' is ambiguous"):
        XMLSchema(_xsd(f"{spending}{_UPA_ROUNDS_CLASH}{_UPA_CLASH}"))


def test_unique_particle_attribution_gives_up_on_a_model_in_linear_time(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda depth: partial(XMLSchema, _xsd(f'<xs:complexType name="deep">{_upa_nested(depth)}</xs:complexType>')),
        (90, 360),
    )


def test_unique_particle_attribution_gives_up_on_many_models_in_linear_time(work_steps: WorkSteps) -> None:
    def build(count: int) -> Callable[[], XMLSchema]:
        types = "".join(
            f'<xs:complexType name="deep{index}">{_upa_nested(40)}</xs:complexType>' for index in range(count)
        )
        return partial(XMLSchema, _xsd(types))

    work_steps.assert_linear(build, (10, 40))


_QNAME_DEFINITIONS: Final[str] = (
    '<xs:element name="e"/><xs:attribute name="a"/><xs:group name="g"><xs:sequence><xs:element name="x"/>'
    '</xs:sequence></xs:group><xs:attributeGroup name="ag"><xs:attribute name="b"/></xs:attributeGroup>'
    '<xs:simpleType name="S"><xs:restriction base="xs:int"/></xs:simpleType><xs:complexType name="C"/>'
)
_QNAME_USES: Final[MappingProxyType[str, tuple[str, str]]] = MappingProxyType({
    "element-ref": (
        (
            '<xs:element name="r"><xs:complexType><xs:sequence><xs:element ref="{prefix}e{suffix}"/></xs:sequence>'
            "</xs:complexType></xs:element>"
        ),
        "element reference '{prefix}e' does not resolve to a declared element",
    ),
    "attribute-ref": (
        '<xs:element name="r"><xs:complexType><xs:attribute ref="{prefix}a{suffix}"/></xs:complexType></xs:element>',
        "attribute reference '{prefix}a' does not resolve to a declared attribute",
    ),
    "group-ref": (
        '<xs:element name="r"><xs:complexType><xs:group ref="{prefix}g{suffix}"/></xs:complexType></xs:element>',
        "group reference '{prefix}g' does not resolve to a declared group",
    ),
    "attribute-group-ref": (
        (
            '<xs:element name="r"><xs:complexType><xs:attributeGroup ref="{prefix}ag{suffix}"/></xs:complexType>'
            "</xs:element>"
        ),
        "attribute group reference '{prefix}ag' does not resolve to a declared attribute group",
    ),
    "element-simple-type": (
        '<xs:element name="r" type="{prefix}S{suffix}"/>',
        "type '{prefix}S' does not resolve to a declared type",
    ),
    "element-complex-type": (
        '<xs:element name="r" type="{prefix}C{suffix}"/>',
        "type '{prefix}C' does not resolve to a declared type",
    ),
    "attribute-type": (
        (
            '<xs:element name="r"><xs:complexType><xs:attribute name="v" type="{prefix}S{suffix}"/></xs:complexType>'
            "</xs:element>"
        ),
        "type '{prefix}S' does not resolve to a declared type",
    ),
    "simple-type-base": (
        '<xs:element name="r"><xs:simpleType><xs:restriction base="{prefix}S{suffix}"/></xs:simpleType></xs:element>',
        "base type '{prefix}S' does not resolve to a declared type",
    ),
    "complex-content-base": (
        (
            '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="{prefix}C{suffix}"/>'
            "</xs:complexContent></xs:complexType></xs:element>"
        ),
        "base type '{prefix}C' does not resolve to a declared type",
    ),
    "simple-content-base": (
        (
            '<xs:element name="r"><xs:complexType><xs:simpleContent><xs:extension base="{prefix}S{suffix}"/>'
            "</xs:simpleContent></xs:complexType></xs:element>"
        ),
        "base type '{prefix}S' does not resolve to a declared type",
    ),
    "list-item-type": (
        '<xs:element name="r"><xs:simpleType><xs:list itemType="{prefix}S{suffix}"/></xs:simpleType></xs:element>',
        "type '{prefix}S' does not resolve to a declared type",
    ),
    "union-member-type": (
        (
            '<xs:element name="r"><xs:simpleType><xs:union memberTypes="xs:int {prefix}S{suffix}"/></xs:simpleType>'
            "</xs:element>"
        ),
        "type '{prefix}S' does not resolve to a declared type",
    ),
    "substitution-group": (
        '<xs:element name="h" substitutionGroup="{prefix}e{suffix}"/>',
        "substitution group head '{prefix}e' does not resolve to a declared element",
    ),
})


@pytest.mark.parametrize("use", list(_QNAME_USES))
@pytest.mark.parametrize(
    ("bindings", "imports", "prefix"),
    [
        pytest.param('targetNamespace="urn:t" xmlns:o="urn:o"', "", "o:", id="prefix-of-another-namespace"),
        pytest.param(
            'targetNamespace="urn:t" xmlns:o="urn:o"', '<xs:import namespace="urn:o"/>', "o:", id="imported-namespace"
        ),
        pytest.param('targetNamespace="urn:t"', "", "n:", id="undeclared-prefix"),
        pytest.param('targetNamespace="urn:t" xmlns:t="urn:t"', "", "", id="unprefixed-without-default-namespace"),
        pytest.param('xmlns="urn:o"', "", "", id="unprefixed-in-another-default-namespace"),
        pytest.param("", "", "xs:", id="prefix-of-the-schema-namespace"),
        pytest.param('targetNamespace="urn:t" xmlns="urn:t"', "", ":", id="empty-prefix"),
    ],
)
def test_qname_reference_outside_the_target_namespace_is_refused(
    use: str, bindings: str, imports: str, prefix: str
) -> None:
    # XSD 1.0 3.15.3: a QName names a component by namespace and local name, and the schema defines components only
    # in its target namespace; it reads no other document, xs:import included
    body, message = _QNAME_USES[use]
    with pytest.raises(ValueError, match=re.escape(message.format(prefix=prefix))):
        XMLSchema(
            f"<xs:schema {_XS} {bindings}>{imports}{_QNAME_DEFINITIONS}{body.format(prefix=prefix, suffix='')}"
            "</xs:schema>"
        )


@pytest.mark.parametrize("use", list(_QNAME_USES))
@pytest.mark.parametrize(
    ("bindings", "prefix"),
    [
        pytest.param('targetNamespace="urn:t" xmlns:t="urn:t"', "t:", id="prefix-of-the-target-namespace"),
        pytest.param('targetNamespace="urn:t" xmlns="urn:t"', "", id="default-namespace-is-the-target"),
        pytest.param("", "", id="no-target-namespace"),
        pytest.param('targetNamespace="http://www.w3.org/2001/XMLSchema"', "xs:", id="schema-namespace-is-the-target"),
    ],
)
def test_qname_reference_in_the_target_namespace_resolves(use: str, bindings: str, prefix: str) -> None:
    body, _ = _QNAME_USES[use]
    assert XMLSchema(
        f"<xs:schema {_XS} {bindings}>{_QNAME_DEFINITIONS}{body.format(prefix=prefix, suffix='')}</xs:schema>"
    )


@pytest.mark.parametrize("use", list(_QNAME_USES))
def test_qname_reference_collapses_whitespace(use: str) -> None:
    # xs:QName collapses whitespace, so the spaces, tabs and line breaks around a reference are no part of it
    body, _ = _QNAME_USES[use]
    reference = body.format(prefix=" &#9;t:", suffix="&#10;&#13; ")
    assert XMLSchema(
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:t="urn:t">{_QNAME_DEFINITIONS}{reference}</xs:schema>'
    )


_XSD_TARGET: Final[str] = f'<xs:schema {_XS} targetNamespace="http://www.w3.org/2001/XMLSchema">'


@pytest.mark.parametrize(
    ("declarations", "valid", "invalid"),
    [
        pytest.param('<xs:element name="r" type="xs:S"/>', "<xs:r {xs}>2</xs:r>", "<xs:r {xs}>5</xs:r>", id="type"),
        pytest.param(
            '<xs:element name="r" type="xs:int"/>', "<xs:r {xs}>5</xs:r>", "<xs:r {xs}>x</xs:r>", id="built-in"
        ),
        pytest.param(
            '<xs:element name="r"><xs:complexType><xs:attribute name="a" type="xs:S"/></xs:complexType></xs:element>',
            '<xs:r {xs} a="2"/>',
            '<xs:r {xs} a="5"/>',
            id="attribute-type",
        ),
        pytest.param(
            '<xs:element name="r"><xs:simpleType><xs:restriction base="xs:S"><xs:minInclusive value="2"/>'
            "</xs:restriction></xs:simpleType></xs:element>",
            "<xs:r {xs}>2</xs:r>",
            "<xs:r {xs}>5</xs:r>",
            id="simple-base",
        ),
        pytest.param(
            '<xs:element name="r"><xs:simpleType><xs:list itemType="xs:S"/></xs:simpleType></xs:element>',
            "<xs:r {xs}>1 2</xs:r>",
            "<xs:r {xs}>1 5</xs:r>",
            id="list",
        ),
        pytest.param(
            '<xs:element name="r"><xs:simpleType><xs:union memberTypes="xs:S xs:boolean"/></xs:simpleType>'
            "</xs:element>",
            "<xs:r {xs}>true</xs:r>",
            "<xs:r {xs}>5</xs:r>",
            id="union",
        ),
        pytest.param(
            '<xs:complexType name="C"><xs:simpleContent><xs:extension base="xs:S"><xs:attribute name="a"/>'
            '</xs:extension></xs:simpleContent></xs:complexType><xs:element name="r"><xs:complexType>'
            '<xs:simpleContent><xs:restriction base="xs:C"><xs:minInclusive value="2"/></xs:restriction>'
            "</xs:simpleContent></xs:complexType></xs:element>",
            '<xs:r {xs} a="x">2</xs:r>',
            "<xs:r {xs}>1</xs:r>",
            id="simple-content-base",
        ),
        pytest.param(
            '<xs:complexType name="B"><xs:sequence><xs:element name="a" type="xs:S"/></xs:sequence></xs:complexType>'
            '<xs:element name="r"><xs:complexType><xs:complexContent><xs:extension base="xs:B"><xs:sequence>'
            '<xs:element name="b"/></xs:sequence></xs:extension></xs:complexContent></xs:complexType></xs:element>',
            "<xs:r {xs}><a>1</a><b/></xs:r>",
            "<xs:r {xs}><b/></xs:r>",
            id="complex-content-base",
        ),
        pytest.param(
            '<xs:element name="r" type="xs:int"/>',
            '<xs:r {xs} {xsi} xsi:type="xs:S">2</xs:r>',
            '<xs:r {xs} {xsi} xsi:type="xs:S">5</xs:r>',
            id="xsi-type",
        ),
        pytest.param(
            '<xs:element name="h" type="xs:int"/><xs:element name="m" type="xs:S" substitutionGroup="xs:h"/>'
            '<xs:element name="r"><xs:complexType><xs:sequence><xs:element ref="xs:h"/></xs:sequence>'
            "</xs:complexType></xs:element>",
            "<xs:r {xs}><xs:m>2</xs:m></xs:r>",
            "<xs:r {xs}><xs:m>5</xs:m></xs:r>",
            id="substitution-group",
        ),
    ],
)
def test_schema_namespace_as_target_resolves_its_own_types(declarations: str, valid: str, invalid: str) -> None:
    # XSD 1.0 3.15.3: a QName in the XML Schema namespace names a built-in type or, with that namespace as the target,
    # one of the schema's own
    schema = (
        f'{_XSD_TARGET}<xs:simpleType name="S"><xs:restriction base="xs:int"><xs:maxInclusive value="3"/>'
        f"</xs:restriction></xs:simpleType>{declarations}</xs:schema>"
    )
    assert check(schema, valid.format(xs=_XS, xsi=_XSI)).valid
    assert not check(schema, invalid.format(xs=_XS, xsi=_XSI)).valid


@pytest.mark.parametrize(
    ("definition", "message"),
    [
        pytest.param(
            '<xs:simpleType name="int"><xs:restriction base="xs:string"/></xs:simpleType>',
            "simpleType 'int' redefines a built-in type of the XML Schema namespace",
            id="simple-type",
        ),
        pytest.param(
            '<xs:complexType name="anyType"/>',
            "complexType 'anyType' redefines a built-in type of the XML Schema namespace",
            id="complex-type",
        ),
        pytest.param(
            '<xs:element name="r" type="xs:Missing"/>',
            "type 'xs:Missing' does not resolve to a declared type",
            id="undefined-type",
        ),
    ],
)
def test_schema_namespace_as_target_refused_at_compile(definition: str, message: str) -> None:
    # the built-in types are in every schema (3.14.7), so a type of the same name is a second definition
    # (sch-props-correct.2); a name neither the schema nor the built-ins define stays unresolved
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        XMLSchema(f"{_XSD_TARGET}{definition}</xs:schema>")


def test_qname_reference_resolves_in_the_scope_of_its_element() -> None:
    # a prefix declared on the referring element binds there, not on the schema element
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:t" xmlns:p="urn:o"><xs:element name="e" type="xs:int"/>'
        '<xs:element name="r"><xs:complexType><xs:sequence><xs:element xmlns:p="urn:t" ref="p:e"/></xs:sequence>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert check(schema, '<r xmlns="urn:t"><e>1</e></r>').valid
    assert not check(schema, '<r xmlns="urn:t"><e>x</e></r>').valid


@pytest.mark.parametrize(
    ("derivation", "valid", "invalid"),
    [
        pytest.param('<xs:list id="l" itemType="xs:int"/>', "1 2", "1 x", id="list"),
        pytest.param('<xs:union id="u" memberTypes="xs:int xs:boolean"/>', "true", "x", id="union"),
    ],
)
def test_member_types_resolve_beside_other_attributes(derivation: str, valid: str, invalid: str) -> None:
    schema = (
        f'<xs:schema {_XS}><xs:element name="r"><xs:simpleType>{derivation}</xs:simpleType></xs:element></xs:schema>'
    )
    assert check(schema, f"<r>{valid}</r>").valid
    assert not check(schema, f"<r>{invalid}</r>").valid


_ANY_TYPE_EXTENSION: Final[str] = (
    f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:complexContent>'
    '<xs:extension base="xs:anyType"><xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence>'
    "</xs:extension></xs:complexContent></xs:complexType></xs:element></xs:schema>"
)
_SIMPLE_TYPE_BASE: Final[str] = (
    f"<xs:schema {_XS}>"
    '<xs:simpleType name="code"><xs:restriction base="xs:string"><xs:maxLength value="4"/></xs:restriction>'
    "</xs:simpleType>"
    '<xs:complexType name="t"><xs:simpleContent><xs:extension base="code">'
    '<xs:attribute name="a" type="xs:string"/></xs:extension></xs:simpleContent></xs:complexType>'
    '<xs:element name="r" type="t"/></xs:schema>'
)
_EMPTY_COMPLEX_CONTENT: Final[str] = (
    f'<xs:schema {_XS}><xs:complexType name="t"><xs:complexContent><xs:restriction base="xs:anyType"/>'
    '</xs:complexContent></xs:complexType><xs:element name="r" type="t"/></xs:schema>'
)
# the documentation names the group it sits in: not a particle, so neither a branch nor a reference to follow
_ANNOTATED_GROUP: Final[str] = (
    f'<xs:schema {_XS}><xs:group name="g"><xs:{{model}}>'
    '<xs:annotation><xs:documentation><xs:group ref="g"/></xs:documentation></xs:annotation>'
    f'<xs:element name="a" type="xs:string"/></xs:{{model}}></xs:group>'
    '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>'
)


@pytest.mark.parametrize(
    ("schema", "xml", "valid"),
    [
        pytest.param(_group_chain(20, reverse=False), "<r><x/></r>", True, id="group-chain-within-limit"),
        pytest.param(_group_chain(20, reverse=False), "<r><y/></r>", False, id="group-chain-within-limit-wrong-leaf"),
        pytest.param(
            _group_chain(4, reverse=False, nesting=90), "<r><x/></r>", True, id="nested-group-chain-within-limit"
        ),
        pytest.param(
            _group_chain(4, reverse=False, nesting=90),
            "<r><y/></r>",
            False,
            id="nested-group-chain-within-limit-wrong-leaf",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="g"><xs:sequence><xs:element name="x"><xs:complexType><xs:sequence>'
            '<xs:group ref="g" minOccurs="0"/></xs:sequence></xs:complexType></xs:element></xs:sequence></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>',
            "<r><x><x><x/></x></x></r>",
            True,
            id="group-recursing-through-an-element",
        ),
        pytest.param(
            f"<xs:schema {_XS}>"
            '<xs:group name="g0"><xs:sequence><xs:group ref="g1"/><xs:group ref="g1"/></xs:sequence></xs:group>'
            '<xs:group name="g1"><xs:sequence><xs:element name="x" type="xs:string"/></xs:sequence></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="g0"/></xs:complexType></xs:element></xs:schema>',
            "<r><x>a</x><x>b</x></r>",
            True,
            id="shared-group-reference",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType>'
            '<xs:attribute use="optional"/><xs:attribute name="keep" type="xs:string"/>'
            "</xs:complexType></xs:element></xs:schema>",
            '<r keep="x"/>',
            True,
            id="nameless-attribute-declaration-ignored",
        ),
        pytest.param(_ANY_TYPE_EXTENSION, "<r><a>x</a></r>", True, id="any-type-extension"),
        pytest.param(_ANY_TYPE_EXTENSION, "<r><b>x</b></r>", False, id="any-type-extension-wrong-child"),
        pytest.param(
            f"<xs:schema {_XS}>"
            '<xs:complexType name="inner"><xs:simpleContent><xs:extension base="xs:string">'
            '<xs:attribute name="u" type="xs:string"/></xs:extension></xs:simpleContent></xs:complexType>'
            '<xs:complexType name="outer"><xs:simpleContent><xs:extension base="inner">'
            '<xs:attribute name="v" type="xs:string"/></xs:extension></xs:simpleContent></xs:complexType>'
            '<xs:element name="r" type="outer"/></xs:schema>',
            '<r u="a" v="b">text</r>',
            True,
            id="simple-content-base-is-a-complex-type",
        ),
        pytest.param(_SIMPLE_TYPE_BASE, '<r a="x">text</r>', True, id="simple-content-base-is-a-simple-type"),
        pytest.param(_SIMPLE_TYPE_BASE, '<r a="x">toolong</r>', False, id="simple-content-base-keeps-its-facet"),
        pytest.param(_SIMPLE_TYPE_BASE, '<r a="x">longer</r>', False, id="simple-content-base-facet-applies"),
        pytest.param(_SIMPLE_TYPE_BASE, '<r a="x"><child/></r>', False, id="simple-content-rejects-a-child"),
        pytest.param(_EMPTY_COMPLEX_CONTENT, "<r/>", True, id="named-type-empty-complex-content"),
        pytest.param(_EMPTY_COMPLEX_CONTENT, "<r><x/></r>", False, id="named-type-empty-complex-content-child"),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="g"><!-- model --><xs:sequence>'
            '<xs:element name="x" type="xs:string"/></xs:sequence></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>',
            "<r><x>v</x></r>",
            True,
            id="group-definition-with-a-comment-child",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:attributeGroup name="g"><xs:complexContent><xs:extension base="xs:anyType">'
            '<xs:attributeGroup ref="g"/></xs:extension></xs:complexContent></xs:attributeGroup>'
            '<xs:element name="r"><xs:complexType><xs:attributeGroup ref="g"/></xs:complexType></xs:element>'
            "</xs:schema>",
            "<r/>",
            True,
            id="attribute-group-content-child-not-followed",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:attributeGroup name="g"><xs:complexContent><xs:extension base="T"/>'
            "</xs:complexContent></xs:attributeGroup>"
            '<xs:complexType name="T"><xs:attributeGroup ref="g"/></xs:complexType>'
            '<xs:element name="r" type="T"/></xs:schema>',
            "<r/>",
            True,
            id="attribute-group-base-type-not-followed",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:complexType name="T"><xs:complexContent><xs:restriction base="xs:anyType"/>'
            '</xs:complexContent><xs:simpleContent><xs:extension base="T"/></xs:simpleContent></xs:complexType>'
            '<xs:element name="r" type="T"/></xs:schema>',
            "<r/>",
            True,
            id="type-second-content-child-not-followed",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:complexType name="T"><xs:complexContent><xs:restriction base="xs:anyType">'
            '<xs:complexContent><xs:extension base="T"/></xs:complexContent>'
            "</xs:restriction></xs:complexContent></xs:complexType>"
            '<xs:element name="r" type="T"/></xs:schema>',
            "<r/>",
            True,
            id="derivation-content-child-not-followed",
        ),
        pytest.param(_ANNOTATED_GROUP.format(model="sequence"), "<r><a/></r>", True, id="annotated-sequence"),
        pytest.param(_ANNOTATED_GROUP.format(model="sequence"), "<r/>", False, id="annotated-sequence-needs-child"),
        pytest.param(_ANNOTATED_GROUP.format(model="choice"), "<r><a/></r>", True, id="annotated-choice"),
        pytest.param(_ANNOTATED_GROUP.format(model="choice"), "<r/>", False, id="annotated-choice-needs-child"),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="g"><xs:choice><xs:element name="a"/>'
            '<xs:any namespace="##other" minOccurs="0"><xs:group ref="g"/></xs:any></xs:choice></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>',
            "<r/>",
            True,
            id="choice-wildcard-stays-an-empty-branch",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="g"><xs:sequence><xs:element name="a"/>'
            '<xs:any minOccurs="0"><xs:group ref="g"/></xs:any></xs:sequence></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>',
            "<r><a/></r>",
            True,
            id="sequence-wildcard-not-descended",
        ),
        pytest.param(
            _reference_ladder("group", 8).replace(
                '<xs:element name="x" minOccurs="0"/>', '<xs:any processContents="skip"/>'
            ),
            f"<r>{'<x/>' * 256}</r>",
            True,
            id="wildcard-group-within-limit",
        ),
        pytest.param(
            _reference_ladder("attributeGroup", 8).replace(
                '<xs:attribute name="x"/>', '<xs:anyAttribute processContents="skip"/>'
            ),
            '<r y="1"/>',
            True,
            id="wildcard-attribute-group-within-limit",
        ),
        pytest.param(_reference_ladder("group", 8), "<r><x/><x/><x/></r>", True, id="group-ladder-within-limit"),
        pytest.param(_reference_ladder("group", 8), "<r><y/></r>", False, id="group-ladder-within-limit-wrong-leaf"),
        pytest.param(
            _reference_ladder("attributeGroup", 8), '<r x="1"/>', True, id="attribute-group-ladder-within-limit"
        ),
        pytest.param(
            _reference_ladder("attributeGroup", 8),
            '<r y="1"/>',
            False,
            id="attribute-group-ladder-within-limit-undeclared",
        ),
        # validation follows no reference under an annotation, so none of these unfold, loop, or reach the element
        pytest.param(_hidden_group_chain(9, cycle=False), "<r/>", True, id="group-chain-behind-annotation"),
        pytest.param(
            _hidden_group_chain(9, cycle=False), "<r><x/></r>", False, id="group-chain-behind-annotation-no-leaf"
        ),
        pytest.param(_hidden_group_chain(250, cycle=False), "<r/>", True, id="deep-group-chain-behind-annotation"),
        pytest.param(_hidden_group_chain(2, cycle=True), "<r/>", True, id="group-cycle-behind-annotation"),
        pytest.param(_reference_ladder("group", 12, hidden=True), "<r/>", True, id="group-ladder-behind-annotation"),
        pytest.param(
            _SHARED_BASE,
            '<doc><a id="1" lang="en"><title/><l/></a><b id="2"><title/><r/></b></doc>',
            True,
            id="references-shared-through-a-base-type",
        ),
        pytest.param(
            _SHARED_BASE,
            '<doc><a id="1"><title/><l/></a><b nope="2"><title/><r/></b></doc>',
            False,
            id="references-shared-through-a-base-type-undeclared",
        ),
        pytest.param(_wide_literal_model(), '<r a="1"><x0/><y/></r>', True, id="long-literal-model-is-not-expansion"),
        # a reference under a non-particle is not followed, so it neither nests the chain nor closes a cycle
        pytest.param(
            _group_chain(7, reverse=False, nesting=60, wrapper="xs:annotation"),
            "<r/>",
            True,
            id="deeply-nested-group-chain-under-non-particles",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="g"><xs:choice><xs:annotation><xs:appinfo><xs:group ref="g"/>'
            '</xs:appinfo></xs:annotation><xs:element name="x"/></xs:choice></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>',
            "<r><x/></r>",
            True,
            id="group-cycle-under-a-non-particle",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:group name="g"><xs:annotation><xs:documentation>doc</xs:documentation>'
            '</xs:annotation><xs:sequence><xs:element name="x" type="xs:string"/></xs:sequence></xs:group>'
            '<xs:element name="r"><xs:complexType><xs:group ref="g"/></xs:complexType></xs:element></xs:schema>',
            "<r><x>v</x></r>",
            True,
            id="group-definition-with-an-annotation",
        ),
    ],
)
def test_schema_compiles_and_validates(schema: str, xml: str, *, valid: bool) -> None:
    assert xsd_ok(schema, xml) is valid


_XS: Final[str] = 'xmlns:xs="http://www.w3.org/2001/XMLSchema"'
_INVALID: Final[list[pytest.ParameterSet]] = [
    pytest.param('<xs:element name="v" type="xs:notAType"/>', "does not resolve", id="unknown-global-type"),
    pytest.param('<xs:element name="v" type="xs:weirdUnknownType"/>', "does not resolve", id="old-string-fallback"),
    pytest.param(
        '<xs:element name="v"><xs:complexType><xs:sequence><xs:element name="child" type="xs:notAType"/>'
        "</xs:sequence></xs:complexType></xs:element>",
        "does not resolve",
        id="unknown-local-type",
    ),
    pytest.param(
        '<xs:element name="v"><xs:complexType><xs:attribute name="key" type="xs:notAType"/>'
        "</xs:complexType></xs:element>",
        "does not resolve",
        id="unknown-attribute-type",
    ),
    pytest.param('<xs:element name="v" type=""/>', "does not resolve", id="empty-type"),
    pytest.param('<xs:element type="xs:string"/>', "requires a name", id="missing-global-name"),
    pytest.param('<xs:element name="" type="xs:string"/>', "requires a name", id="empty-global-name"),
    pytest.param('<xs:element ref="v"/>', "requires a name", id="global-reference"),
    pytest.param(
        '<xs:group><xs:sequence><xs:element name="a" type="xs:string"/></xs:sequence></xs:group>',
        "global group requires a name",
        id="unnamed-global-group",
    ),
    pytest.param(
        '<xs:group name=""><xs:sequence/></xs:group>', "global group requires a name", id="empty-global-group"
    ),
    pytest.param(
        "<xs:complexType><xs:sequence/></xs:complexType>",
        "global complexType requires a name",
        id="unnamed-complex-type",
    ),
    pytest.param(
        '<xs:simpleType><xs:restriction base="xs:string"/></xs:simpleType>',
        "global simpleType requires a name",
        id="unnamed-simple-type",
    ),
    pytest.param('<xs:attribute type="xs:string"/>', "global attribute requires a name", id="unnamed-attribute"),
    pytest.param(
        '<xs:attributeGroup><xs:attribute name="x" type="xs:string"/></xs:attributeGroup>',
        "global attributeGroup requires a name",
        id="unnamed-attribute-group",
    ),
    pytest.param(
        '<xs:simpleType name="notAType"><xs:restriction base="xs:string"/></xs:simpleType>'
        '<xs:element name="v" type="xs:notAType"/>',
        "does not resolve",
        id="wrong-namespace-collision",
    ),
]


@pytest.mark.parametrize(("declarations", "message"), _INVALID)
def test_xsd_compile_rejects_unresolved_type_and_nameless_global(declarations: str, message: str) -> None:
    for source in (f"<xs:schema {_XS}>{declarations}</xs:schema>",) * 2:
        with pytest.raises(ValueError, match=message):
            XMLSchema(source)


@pytest.mark.parametrize(
    ("type_name", "value"),
    [
        pytest.param("anyType", "plain", id="anyType"),
        pytest.param("ID", "known", id="id"),
        pytest.param("ENTITY", "known", id="entity"),
        pytest.param("ENTITIES", "known other", id="entities"),
        pytest.param("NMTOKENS", "known other", id="nmtokens"),
        pytest.param("gYearMonth", "2026-10", id="year-month"),
        pytest.param("gYear", "2026", id="year"),
        pytest.param("gMonthDay", "--10-06", id="month-day"),
        pytest.param("gDay", "---06", id="day"),
        pytest.param("gMonth", "--10", id="month"),
        pytest.param("string", "plain", id="handled-builtin"),
    ],
)
def test_xsd_compile_preserves_known_builtin_names(type_name: str, value: str) -> None:
    validator: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {_XS}><xs:element name="v" type="xs:{type_name}"/></xs:schema>'
    )
    assert [validator.is_valid(parse_xml(f"<v>{value}</v>")), validator.is_valid(parse_xml("<other/>"))] == [
        True,
        False,
    ]


@pytest.mark.parametrize(
    ("declarations", "document", "expected"),
    [
        pytest.param(
            "<xs:annotation><xs:documentation>schema</xs:documentation></xs:annotation>"
            '<xs:element name="v" type="xs:string"/>',
            "<v>plain</v>",
            True,
            id="nameless-annotation",
        ),
        pytest.param(
            '<foreign xmlns="urn:annotation"/><xs:element name="v" type="xs:string"/>',
            "<v>plain</v>",
            True,
            id="foreign-annotation",
        ),
        pytest.param(
            '<xs:element name="child" type="xs:int"/><xs:element name="v"><xs:complexType>'
            '<xs:sequence><xs:element ref="child"/></xs:sequence></xs:complexType></xs:element>',
            "<v><child>7</child></v>",
            True,
            id="local-reference",
        ),
        pytest.param(
            '<xs:simpleType name="plain"><xs:restriction base="xs:integer"/></xs:simpleType>'
            '<xs:element name="v" type="plain"/>',
            "<v>bad</v>",
            False,
            id="declared-simple-type",
        ),
        pytest.param(
            '<xs:complexType name="plain"><xs:sequence><xs:element name="child" type="xs:int"/>'
            '</xs:sequence></xs:complexType><xs:element name="v" type="plain"/>',
            "<v><child>7</child></v>",
            True,
            id="declared-complex-type",
        ),
    ],
)
def test_xsd_compile_preserves_declarations(declarations: str, document: str, *, expected: bool) -> None:
    validator: Final[XMLSchema] = XMLSchema(f"<xs:schema {_XS}>{declarations}</xs:schema>")
    assert [validator.is_valid(parse_xml(document)) for _ in range(2)] == [expected, expected]


def test_pattern_budget_is_shared_across_repeated_checks() -> None:
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:simpleType name="word"><xs:restriction base="xs:string">'
        '<xs:pattern value="(x?){1000}"/></xs:restriction></xs:simpleType>'
        '<xs:simpleType name="choice"><xs:union memberTypes="word word word"/></xs:simpleType>'
        '<xs:element name="r"><xs:simpleType><xs:list itemType="choice"/></xs:simpleType></xs:element></xs:schema>'
    )
    with pytest.raises(ValueError, match="schema patterns need more than 100000000 NFA steps"):
        schema.is_valid(parse_xml(f"<r>{'y ' * 30_000}</r>"))


def test_subtracted_classes_charge_each_level() -> None:
    nested = f"[a{'-[a' * 16}{']' * 17}"
    schema = XMLSchema(restricted(f'<xs:pattern value="({nested}?){{40000}}"/>'))
    with pytest.raises(ValueError, match="schema patterns need more than 100000000 NFA steps"):
        schema.is_valid(parse_xml(f"<v>{'a' * 200}</v>"))


_COUNTED_REPEAT_SCHEMA: Final[str] = (
    f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
    '<xs:element name="v" maxOccurs="unbounded"><xs:simpleType><xs:restriction base="xs:string">'
    '<xs:pattern value="{pattern}"/></xs:restriction></xs:simpleType></xs:element>'
    "</xs:sequence></xs:complexType></xs:element></xs:schema>"
)


@pytest.mark.parametrize(
    ("declaration", "item"),
    [
        pytest.param('type="word"/>', "<v>{}</v>", id="text"),
        pytest.param(
            '><xs:complexType><xs:attribute name="a" type="word"/></xs:complexType></xs:element>',
            '<v a="{}"/>',
            id="attribute",
        ),
    ],
)
def test_pattern_budget_grows_with_document_text(declaration: str, item: str) -> None:
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:simpleType name="word"><xs:restriction base="xs:string">'
        '<xs:pattern value="(x?){400}"/></xs:restriction></xs:simpleType>'
        '<xs:element name="r"><xs:complexType><xs:sequence>'
        f'<xs:element name="v" maxOccurs="unbounded" {declaration}'
        "</xs:sequence></xs:complexType></xs:element></xs:schema>"
    )
    assert schema.is_valid(parse_xml(f"<r><!-- values -->{item.format('x' * 400) * 800}</r>"))


@pytest.mark.parametrize("method", ["validate", "is_valid"])
@pytest.mark.parametrize(
    ("pattern", "value"),
    [
        pytest.param("(b?){300000}", "b" * 1000, id="nullable-copies"),
        pytest.param("(b{1,300}){1,500}", "b" * 1200, id="nested-counts"),
        pytest.param(r"(\p{L}?){300000}", "b" * 1000, id="extended-copies"),
    ],
)
def test_pattern_matching_past_the_step_budget_raises(pattern: str, value: str, *, method: str) -> None:
    # a counted repeat keeps many automaton states live for every character; the call stops with an error instead of
    # stepping all of them, and a cheap document validates afterwards
    schema: Final[XMLSchema] = XMLSchema(_COUNTED_REPEAT_SCHEMA.replace("{pattern}", pattern))
    check_document = getattr(schema, method)
    element: Final[str] = f"<v>{value}</v>"
    with pytest.raises(ValueError, match="schema patterns need more than 100000000 NFA steps"):
        check_document(parse_xml(f"<r>{element}<v>b</v></r>"))
    assert bool(check_document(parse_xml("<r><v>b</v></r>")))


@pytest.mark.parametrize(
    ("pattern", "value", "valid"),
    [
        pytest.param("[a-z]+", "q" * 300_000, True, id="long-value"),
        pytest.param("[a-z]+", f"{'q' * 300_000}1", False, id="long-value-mismatch"),
        pytest.param(r"(\s*\S+\s*){1,50}", "word " * 49, True, id="counted-words"),
        pytest.param("c{0,99999}", "c" * 4000, True, id="large-count-of-one-character"),
        pytest.param("(ab|cd){1,500}x", f"{'abcd' * 200}x", True, id="counted-alternation"),
    ],
)
def test_ordinary_patterns_fit_the_step_budget(pattern: str, value: str, *, valid: bool) -> None:
    schema: Final[XMLSchema] = XMLSchema(_COUNTED_REPEAT_SCHEMA.replace("{pattern}", pattern))
    element: Final[str] = f"<v>{value}</v>"
    assert schema.is_valid(parse_xml(f"<r>{element}{element}</r>")) is valid


@pytest.mark.parametrize("padding", [pytest.param(0, id="few-attributes"), pytest.param(40, id="many-attributes")])
def test_xsd_type_prefixes_resolve_below_many_attributes(padding: int) -> None:
    # b is the XSD namespace only where an element redeclares it; elsewhere b:int names the string type declared here
    # in the target namespace
    pad: Final[str] = _padding(padding)
    xsd: Final[str] = 'xmlns:b="http://www.w3.org/2001/XMLSchema"'
    schema: Final[XMLSchema] = XMLSchema(
        f'<xs:schema {pad} {_XS} xmlns:b="urn:t" targetNamespace="urn:t">'
        '<xs:simpleType name="int"><xs:restriction base="xs:string"/></xs:simpleType>'
        f'<xs:simpleType name="small"><xs:restriction base="b:int" {pad} {xsd}>'
        '<xs:maxInclusive value="5"/></xs:restriction></xs:simpleType>'
        '<xs:element name="r"><xs:complexType><xs:sequence>'
        f'<xs:element name="c" type="b:int" {pad} {xsd}/><xs:element name="d" type="b:int"/>'
        '<xs:element name="s" type="b:small"/></xs:sequence>'
        f'<xs:attribute name="e" type="b:int" {pad} {xsd}/><xs:attribute name="f" type="b:int"/>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert schema.validate(parse_xml('<t:r xmlns:t="urn:t" e="1" f="x"><c>1</c><d>x</d><s>3</s></t:r>')).valid
    result: Final[ValidationResult] = schema.validate(
        parse_xml('<t:r xmlns:t="urn:t" e="x" f="x"><c>x</c><d>x</d><s>7</s></t:r>')
    )
    assert len(result.errors) == 3


def _padding(count: int) -> str:
    return " ".join(f'pad{index}=""' for index in range(count))


def test_xsd_type_prefixes_below_many_attributes_compile_linearly(work_steps: WorkSteps) -> None:
    # each type reference resolves its prefix through the attributes of xs:schema, which must not cost their count
    def build(count: int) -> Callable[[], XMLSchema]:
        body: Final[str] = "".join(f'<xs:element name="e{index}" type="xs:int"/>' for index in range(count))
        return partial(XMLSchema, f"<xs:schema {_padding(count)} {_XS}>{body}</xs:schema>")

    work_steps.assert_linear(build, (70, 280))


def test_xsd_type_prefixes_below_many_attributes_validate_linearly(work_steps: WorkSteps) -> None:
    # every instance element and attribute looks its declared type up again
    def build(count: int) -> Callable[[], ValidationResult]:
        schema: Final[XMLSchema] = XMLSchema(
            f'<xs:schema {_padding(count)} {_XS}><xs:element name="r"><xs:complexType><xs:sequence>'
            '<xs:element name="v" maxOccurs="unbounded"><xs:complexType><xs:simpleContent>'
            '<xs:extension base="xs:int"><xs:attribute name="a" type="xs:int"/></xs:extension>'
            "</xs:simpleContent></xs:complexType></xs:element>"
            "</xs:sequence></xs:complexType></xs:element></xs:schema>"
        )
        item: Final[str] = '<v a="1">2</v>'
        return partial(schema.validate, parse_xml(f"<r>{item * count}</r>"))

    work_steps.assert_linear(build, (70, 280))


@pytest.mark.parametrize(
    "content",
    ["", '<xs:complexType><xs:simpleContent><xs:extension base="xs:token"/></xs:simpleContent></xs:complexType>'],
)
def test_fixed_element_value(content: str) -> None:
    schema = XMLSchema(f'<xs:schema {_XS}><xs:element name="r" fixed="EUR">{content}</xs:element></xs:schema>')
    assert schema.is_valid(parse_xml("<r/>"))
    assert schema.is_valid(parse_xml("<r>EUR</r>"))
    result = schema.validate(parse_xml("<r>JPY</r>"))
    assert [(error.type, error.message) for error in result.errors] == [
        ("structure", "element must equal its fixed value")
    ]


def test_fixed_element_uses_whitespace_rule() -> None:
    schema = XMLSchema(f'<xs:schema {_XS}><xs:element name="r" type="xs:int" fixed=" 7 "/></xs:schema>')
    assert schema.is_valid(parse_xml("<r> 7</r>"))
    assert not schema.is_valid(parse_xml("<r>8</r>"))
    assert not schema.is_valid(parse_xml("<r>x</r>"))


@pytest.mark.parametrize(
    ("kind", "fixed", "value"),
    [
        pytest.param("int", "7", "+07", id="integer"),
        pytest.param("decimal", "7.0", "7", id="decimal"),
        pytest.param("boolean", "true", "1", id="true"),
        pytest.param("boolean", "0", "false", id="false"),
        pytest.param("boolean", "1", "true", id="one"),
        pytest.param("boolean", "false", "0", id="zero"),
    ],
)
def test_fixed_value_equivalent_spellings(kind: str, fixed: str, value: str) -> None:
    declaration = f'type="xs:{kind}" fixed="{fixed}"'
    schema = XMLSchema(
        _repeated_schema(
            f'<xs:sequence><xs:element name="v" {declaration}/></xs:sequence><xs:attribute name="a" {declaration}/>'
        )
    )
    assert schema.is_valid(parse_xml(f'<r a="{value}"><v>{value}</v></r>'))


@pytest.mark.parametrize(
    ("kind", "fixed", "value"),
    [
        pytest.param("int", "7", "x", id="bad-number"),
        pytest.param("boolean", "1", "false", id="different"),
    ],
)
def test_fixed_attribute_rejects_invalid_or_different_values(kind: str, fixed: str, value: str) -> None:
    schema = XMLSchema(_repeated_schema(f'<xs:attribute name="a" type="xs:{kind}" fixed="{fixed}"/>'))
    assert not schema.is_valid(parse_xml(f'<r a="{value}"/>'))


@pytest.mark.parametrize(
    ("kind", "fixed", "values"),
    [
        pytest.param("ints", "1 2", ("01 +2", " 1  2 ", "1 3", "1"), id="list"),
        pytest.param("short", "1 2", ("+1 02", "1  2", "2 1", "1 2 3"), id="restricted-list"),
        pytest.param("either", "1", ("01", "+1", "2", "2020-01-01"), id="union"),
        pytest.param("either", "2020-01-01Z", ("2020-01-01+00:00", " 2020-01-01Z", "2020-01-01", "1"), id="union-date"),
        pytest.param("names", "p:a b", ("q:a b", "q:a  b", "a b", "q:b"), id="list-of-qnames"),
        pytest.param("ids", "a b", ("a  b", " a b", "b a", "a"), id="list-of-idrefs"),
    ],
)
def test_fixed_list_and_union_compare_values(kind: str, fixed: str, values: tuple[str, ...]) -> None:
    # Structures 3.3.4 clause 5.2.2.2.2: "the actual value of the item must match the canonical lexical representation
    # of the {value constraint} value", and 3.2.4 Attribute Locally Valid clause 4: "The item's actual value must match
    # the value of the {value constraint}"; an actual value is a value of the type's value space (3.1.4)
    declaration = f'type="{kind}" fixed="{fixed}"'
    varieties = (
        '<xs:simpleType name="ints"><xs:list itemType="xs:int"/></xs:simpleType><xs:simpleType name="short">'
        '<xs:restriction base="ints"><xs:maxLength value="3"/></xs:restriction></xs:simpleType>'
        '<xs:simpleType name="either"><xs:union memberTypes="xs:int xs:date"/></xs:simpleType>'
        '<xs:simpleType name="names"><xs:list itemType="xs:QName"/></xs:simpleType>'
        '<xs:simpleType name="ids"><xs:list itemType="xs:IDREF"/></xs:simpleType>'
    )
    schema = XMLSchema(
        f'<xs:schema {_XS} xmlns:p="urn:p">{varieties}<xs:element name="r"><xs:complexType><xs:sequence>'
        f'<xs:element name="v" minOccurs="0" {declaration}/><xs:element name="i" type="xs:ID" minOccurs="0" '
        f'maxOccurs="2"/></xs:sequence><xs:attribute name="a" {declaration}/></xs:complexType></xs:element></xs:schema>'
    )
    # the IDs the list of IDREFs names, which every other type ignores
    ids = "<i>a</i><i>b</i>"
    documents = [
        document
        for value in values
        for document in (f"<r xmlns:q='urn:p' a='{value}'>{ids}</r>", f"<r xmlns:q='urn:p'><v>{value}</v>{ids}</r>")
    ]
    assert [schema.is_valid(parse_xml(document)) for document in documents] == [True] * 4 + [False] * 4


def test_fixed_list_against_an_xsi_type_its_fixed_value_breaks() -> None:
    # the xsi:type takes one item, so the fixed value of two is no value of it and the single item cannot equal it
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:simpleType name="ints"><xs:list itemType="xs:int"/></xs:simpleType>'
        '<xs:simpleType name="one"><xs:restriction base="ints"><xs:length value="1"/></xs:restriction></xs:simpleType>'
        '<xs:element name="r" type="ints" fixed="1 2"/></xs:schema>'
    )
    documents = (f'<r {_XSI} xsi:type="one">1</r>', f'<r {_XSI} xsi:type="one">01 2</r>', "<r>01 2</r>")
    assert [schema.is_valid(parse_xml(document)) for document in documents] == [False, False, True]


def test_duplicate_ids_take_linear_steps(work_steps: WorkSteps) -> None:
    schema = XMLSchema(
        _repeated_schema('<xs:sequence><xs:element name="v" type="xs:ID" maxOccurs="unbounded"/></xs:sequence>')
    )

    def build(count: int) -> Callable[[], ValidationResult]:
        return partial(schema.validate, parse_xml(f"<r>{'<v>same</v>' * count}</r>"))

    work_steps.assert_linear(build, (150, 600))


def test_document_ids_and_forward_references() -> None:
    schema = XMLSchema(
        _repeated_schema(
            '<xs:sequence><xs:element name="item" maxOccurs="unbounded"><xs:complexType>'
            '<xs:attribute name="id" type="xs:ID"/><xs:attribute name="ref" type="xs:IDREF"/>'
            '</xs:complexType></xs:element><xs:element name="refs" type="xs:IDREFS"/></xs:sequence>'
        )
    )
    items = "".join(f'<item id="n{i}"/>' for i in range(12))
    assert schema.is_valid(parse_xml(f'<r><item ref="n11"/>{items}<refs> n1  n2 </refs></r>'))
    bad = parse_xml(f'<r><item ref="missing"/>{items}<item id=" n2 "/><refs>n1 other</refs></r>')
    assert not schema.is_valid(bad)
    assert [(error.path, error.message) for error in schema.validate(bad).errors] == [
        ("/r/item", "IDREF 'missing' names no ID"),
        ("/r/item", "duplicate ID 'n2'"),
        ("/r/refs", "IDREF 'other' names no ID"),
    ]
    assert not schema.is_valid(parse_xml("<r><item/><refs>n2</refs></r>"))


def test_failed_union_member_does_not_record_ids() -> None:
    schema = _variety(
        '<xs:union><xs:simpleType><xs:list itemType="xs:IDREF"/></xs:simpleType>'
        '<xs:simpleType><xs:restriction base="xs:string"/></xs:simpleType></xs:union>'
    )
    assert schema.is_valid(parse_xml("<v>missing 1</v>"))


_SHORT_DEFAULT: Final[str] = '<xs:element name="r" type="xs:short" default="7"/>'
_SHORT_CONTENT: Final[str] = (
    '<xs:complexType><xs:simpleContent><xs:extension base="xs:short"><xs:attribute name="a"/></xs:extension>'
    "</xs:simpleContent></xs:complexType>"
)


@pytest.mark.parametrize(
    ("declarations", "document", "valid"),
    [
        pytest.param(_SHORT_DEFAULT, "<r/>", True, id="empty"),
        pytest.param(_SHORT_DEFAULT, "<r><!--c--></r>", True, id="comment-only"),
        pytest.param(_SHORT_DEFAULT, "<r> </r>", False, id="blank-is-content"),
        pytest.param(_SHORT_DEFAULT, "<r>x</r>", False, id="content-checked"),
        pytest.param(
            _SHORT_DEFAULT,
            f'<r {_XSI} xmlns:xs="http://www.w3.org/2001/XMLSchema" xsi:type="xs:byte"/>',
            True,
            id="xsi-type-takes-it",
        ),
        pytest.param(
            '<xs:element name="r" type="xs:short" default="300"/>',
            f'<r {_XSI} xmlns:xs="http://www.w3.org/2001/XMLSchema" xsi:type="xs:byte"/>',
            False,
            id="xsi-type-refuses-it",
        ),
        pytest.param(
            '<xs:element name="r" type="xs:short" default="7" nillable="true"/>',
            f'<r {_XSI} xsi:nil="true"/>',
            True,
            id="nil-is-not-defaulted",
        ),
        pytest.param(
            f'<xs:element name="r" default="7">{_SHORT_CONTENT}</xs:element>', "<r/>", True, id="simple-content"
        ),
        pytest.param(
            '<xs:element name="h" type="xs:int" abstract="true"/>'
            '<xs:element name="m" type="xs:short" substitutionGroup="h" default="7"/>'
            '<xs:element name="w"><xs:complexType><xs:sequence><xs:element ref="h"/>'
            '<xs:element name="m" type="xs:short" minOccurs="0" fixed="5"/>'
            "</xs:sequence></xs:complexType></xs:element>",
            "<w><m/></w>",
            True,
            id="member-taken-through-its-head",
        ),
    ],
)
def test_empty_element_takes_its_default(declarations: str, document: str, *, valid: bool) -> None:
    # Structures 3.3.4 Element Locally Valid (Element) clause 5.1: an element with no character or element children is
    # validated against its declaration's default, as its type reads it; a nil one is not (clause 3.2)
    assert check(f"<xs:schema {_XS}>{declarations}</xs:schema>", document).valid is valid


_MIXED: Final[str] = '<xs:complexType mixed="true"><xs:sequence><xs:element name="c" minOccurs="0"/></xs:sequence>'


@pytest.mark.parametrize(
    ("declaration", "document", "messages"),
    [
        pytest.param(
            f'<xs:element name="r" fixed="hi">{_MIXED}</xs:complexType></xs:element>', "<r>hi</r>", [], id="equal"
        ),
        pytest.param(f'<xs:element name="r" fixed="hi">{_MIXED}</xs:complexType></xs:element>', "<r/>", [], id="empty"),
        pytest.param(
            f'<xs:element name="r" fixed="hi">{_MIXED}</xs:complexType></xs:element>',
            "<r> hi</r>",
            ["element must equal its fixed value"],
            id="as-written",
        ),
        pytest.param(
            f'<xs:element name="r" fixed="hi">{_MIXED}</xs:complexType></xs:element>',
            "<r>hi<c/></r>",
            ["an element with a fixed value must not contain child elements"],
            id="child-element",
        ),
        pytest.param(
            '<xs:element name="r" fixed="hi"/>',
            "<r>ho</r>",
            ["element must equal its fixed value"],
            id="any-type",
        ),
        pytest.param(
            '<xs:element name="r" fixed="hi"/>',
            "<r><c/></r>",
            ["an element with a fixed value must not contain child elements"],
            id="any-type-child-element",
        ),
        pytest.param(
            '<xs:element name="r" fixed="hi"><xs:complexType><xs:complexContent><xs:extension base="xs:anyType"/>'
            "</xs:complexContent></xs:complexType></xs:element>",
            "<r>ho</r>",
            ["element must equal its fixed value"],
            id="extends-any-type",
        ),
    ],
)
def test_fixed_value_of_mixed_content(declaration: str, document: str, messages: list[str]) -> None:
    # Structures 3.3.4 clause 5.2.2: mixed content under a fixed value holds no element and, unless empty, that value
    result = check(f"<xs:schema {_XS}>{declaration}</xs:schema>", document)
    assert [error.message for error in result.errors] == messages


@pytest.mark.parametrize(
    ("declarations", "message"),
    [
        pytest.param(
            '<xs:element name="r" type="xs:short" default="1" fixed="1"/>',
            "an element declaration cannot have both a default and a fixed value",
            id="default-and-fixed",
        ),
        pytest.param(
            '<xs:element name="r" default="a"><xs:complexType><xs:sequence><xs:element name="c" minOccurs="0"/>'
            "</xs:sequence></xs:complexType></xs:element>",
            "element 'r' has a default or fixed value, but its type's content is neither simple nor mixed",
            id="element-only",
        ),
        pytest.param(
            '<xs:element name="r" fixed="a"><xs:complexType/></xs:element>',
            "element 'r' has a default or fixed value, but its type's content is neither simple nor mixed",
            id="empty",
        ),
        pytest.param(
            '<xs:element name="r" default="a"><xs:complexType mixed="true"><xs:sequence><xs:element name="c"/>'
            "</xs:sequence></xs:complexType></xs:element>",
            "element 'r' has a default or fixed value, but its type's mixed content cannot be empty",
            id="mixed-required-child",
        ),
        pytest.param(
            '<xs:group name="g"><xs:sequence><xs:element name="c"/></xs:sequence></xs:group>'
            '<xs:element name="r" default="a"><xs:complexType mixed="true"><xs:choice><xs:group ref="g"/>'
            '<xs:group ref="g"/></xs:choice></xs:complexType></xs:element>',
            "element 'r' has a default or fixed value, but its type's mixed content cannot be empty",
            id="mixed-group-required-child",
        ),
        pytest.param(
            '<xs:complexType name="b" mixed="true"><xs:all><xs:element name="c"/></xs:all></xs:complexType>'
            '<xs:element name="r" default="a"><xs:complexType mixed="true"><xs:complexContent mixed="true">'
            '<xs:extension base="b"/></xs:complexContent></xs:complexType></xs:element>',
            "element 'r' has a default or fixed value, but its type's mixed content cannot be empty",
            id="mixed-base-required-child",
        ),
        pytest.param(
            '<xs:complexType name="b" mixed="true"/><xs:element name="r" default="a"><xs:complexType mixed="true">'
            '<xs:complexContent mixed="true"><xs:extension base="b"><xs:sequence><xs:element name="c"/></xs:sequence>'
            "</xs:extension></xs:complexContent></xs:complexType></xs:element>",
            "element 'r' has a default or fixed value, but its type's mixed content cannot be empty",
            id="mixed-extension-required-child",
        ),
        pytest.param(
            '<xs:element name="r" default="a"><xs:complexType mixed="true"><xs:sequence><xs:any/></xs:sequence>'
            "</xs:complexType></xs:element>",
            "element 'r' has a default or fixed value, but its type's mixed content cannot be empty",
            id="mixed-required-wildcard",
        ),
    ],
)
def test_value_constraint_needs_content_to_hold_it(declarations: str, message: str) -> None:
    # Structures 3.3.3 src-element.1 and 3.3.6 e-props-correct.2 with cos-valid-default.2
    with pytest.raises(ValueError, match=re.escape(message)):
        XMLSchema(f"<xs:schema {_XS}>{declarations}</xs:schema>")


@pytest.mark.parametrize(
    "content",
    [
        pytest.param('<xs:sequence><xs:element name="c" minOccurs="0"/></xs:sequence>', id="optional-child"),
        pytest.param('<xs:choice><xs:element name="c"/><xs:sequence/></xs:choice>', id="choice-with-empty-branch"),
        pytest.param('<xs:choice><xs:element name="c"/><xs:group ref="g"/></xs:choice>', id="emptiable-group"),
        pytest.param('<xs:sequence minOccurs="0"><xs:element name="c"/></xs:sequence>', id="optional-sequence"),
        pytest.param('<xs:all><xs:element name="c" minOccurs="0"/></xs:all>', id="all"),
        pytest.param("", id="no-particle"),
        pytest.param(
            '<xs:complexContent mixed="true"><xs:restriction base="xs:anyType"><xs:sequence>'
            '<xs:element name="c" minOccurs="0"/></xs:sequence></xs:restriction></xs:complexContent>',
            id="restriction",
        ),
    ],
)
def test_value_constraint_on_emptiable_mixed_content(content: str) -> None:
    # two declarations of one type: the second reads the verdict the first left
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:group name="g"><xs:sequence><xs:element name="d" minOccurs="0"/></xs:sequence>'
        f'</xs:group><xs:complexType name="t" mixed="true">{content}</xs:complexType>'
        '<xs:element name="r" type="t" default="a"/><xs:element name="s" type="t" fixed="a"/></xs:schema>'
    )
    assert schema.validate(parse_xml("<r/>")).valid
    assert schema.validate(parse_xml("<s>a</s>")).valid


@pytest.mark.parametrize(
    ("chain", "facet"),
    [
        pytest.param(_restricts("d", "xs:byte", '<xs:maxInclusive value="1000"/>'), "maxInclusive", id="byte-max"),
        pytest.param(_restricts("d", "xs:byte", '<xs:maxExclusive value="128"/>'), "maxExclusive", id="byte-max-excl"),
        pytest.param(
            _restricts("d", "xs:positiveInteger", '<xs:minInclusive value="0"/>'), "minInclusive", id="positive-min"
        ),
        pytest.param(
            _restricts("d", "xs:negativeInteger", '<xs:maxInclusive value="0"/>'), "maxInclusive", id="negative-max"
        ),
        pytest.param(
            _restricts("d", "xs:unsignedLong", '<xs:maxInclusive value="18446744073709551616"/>'),
            "maxInclusive",
            id="unsigned-long-max",
        ),
        pytest.param(
            _restricts("b", "xs:short", '<xs:pattern value="[0-9]+"/>')
            + _restricts("d", "b", '<xs:minExclusive value="-40000"/>'),
            "minExclusive",
            id="through-a-derivation",
        ),
    ],
)
def test_restriction_past_a_built_in_bound_is_refused(chain: str, facet: str) -> None:
    # Datatypes 3.3.14-3.3.25 give the integer types minInclusive and maxInclusive, which every derivation inherits
    with pytest.raises(ValueError, match=f"^simple type 'd' gives {facet} a value its base type does not allow$"):
        XMLSchema(f'<xs:schema {_XS}>{chain}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    ("base", "facets", "value"),
    [
        pytest.param("xs:byte", '<xs:minInclusive value="-128"/><xs:maxInclusive value="127"/>', "5", id="byte-range"),
        pytest.param("xs:byte", '<xs:maxExclusive value="127"/>', "126", id="byte-max-excl"),
        pytest.param("xs:unsignedLong", '<xs:maxInclusive value="18446744073709551615"/>', "1", id="unsigned-long"),
        pytest.param("xs:integer", '<xs:maxInclusive value="99999999999999999999999"/>', "1", id="integer-unbounded"),
        pytest.param("xs:positiveInteger", '<xs:maxInclusive value="99999999999999999999999"/>', "1", id="positive"),
    ],
)
def test_restriction_within_a_built_in_bound_compiles(base: str, facets: str, value: str) -> None:
    types = _restricts("d", base, facets)
    assert check(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>', f"<r>{value}</r>").valid


_LIST_OF_INT: Final[str] = '<xs:simpleType name="l"><xs:list itemType="xs:int"/></xs:simpleType>'
_INT_OR_DATE: Final[str] = '<xs:simpleType name="u"><xs:union memberTypes="xs:int xs:date"/></xs:simpleType>'


@pytest.mark.parametrize(
    ("base", "facet", "name"),
    [
        pytest.param("xs:int", '<xs:length value="1"/>', "length", id="length-on-int"),
        pytest.param("xs:string", '<xs:totalDigits value="1"/>', "totalDigits", id="digits-on-string"),
        pytest.param("xs:string", '<xs:maxInclusive value="b"/>', "maxInclusive", id="bound-on-string"),
        pytest.param("xs:float", '<xs:fractionDigits value="1"/>', "fractionDigits", id="digits-on-float"),
        pytest.param("xs:date", '<xs:minLength value="1"/>', "minLength", id="length-on-date"),
        pytest.param("xs:boolean", '<xs:enumeration value="true"/>', "enumeration", id="enumeration-on-boolean"),
        pytest.param("xs:NMTOKENS", '<xs:maxInclusive value="1"/>', "maxInclusive", id="bound-on-built-in-list"),
        pytest.param("xs:IDREFS", '<xs:totalDigits value="1"/>', "totalDigits", id="idrefs"),
        pytest.param("xs:ENTITIES", '<xs:minInclusive value="a"/>', "minInclusive", id="entities"),
        pytest.param("l", '<xs:minExclusive value="1"/>', "minExclusive", id="bound-on-list"),
        pytest.param("u", '<xs:length value="1"/>', "length", id="length-on-union"),
        pytest.param("u", '<xs:whiteSpace value="collapse"/>', "whiteSpace", id="whitespace-on-union"),
        pytest.param("m", '<xs:totalDigits value="1"/>', "totalDigits", id="through-a-restriction"),
    ],
)
def test_facet_that_does_not_apply_is_refused(base: str, facet: str, name: str) -> None:
    # Datatypes 4.1.5 cos-applicable-facets: a restriction states only facets its base's primitive, list or union has
    types = _LIST_OF_INT + _INT_OR_DATE + _restricts("m", "xs:string", '<xs:maxLength value="9"/>')
    types += _restricts("d", base, facet)
    with pytest.raises(ValueError, match=f"^simple type 'd' states {name}, which does not apply to its base type$"):
        XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    ("base", "facet", "value"),
    [
        pytest.param("xs:boolean", '<xs:pattern value="true"/>', "true", id="pattern-on-boolean"),
        pytest.param("xs:integer", '<xs:totalDigits value="3"/>', "123", id="digits-on-integer"),
        pytest.param("xs:NMTOKENS", '<xs:minLength value="1"/>', "a b", id="length-on-built-in-list"),
        pytest.param("l", '<xs:length value="2"/>', "1 2", id="length-on-list"),
        pytest.param("l", '<xs:whiteSpace value="collapse"/>', "1", id="whitespace-on-list"),
        pytest.param("u", '<xs:enumeration value="1"/>', "1", id="enumeration-on-union"),
        pytest.param("u", '<xs:pattern value="1"/>', "1", id="pattern-on-union"),
        pytest.param("xs:anyURI", '<xs:maxLength value="9"/>', "a", id="length-on-any-uri"),
    ],
)
def test_facet_that_applies_compiles(base: str, facet: str, value: str) -> None:
    types = _LIST_OF_INT + _INT_OR_DATE + _restricts("d", base, facet)
    assert check(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>', f"<r>{value}</r>").valid


_ANY_SIMPLE_CONTENT: Final[str] = (
    '<xs:complexType name="c"><xs:simpleContent><xs:extension base="xs:anySimpleType"/></xs:simpleContent>'
    "</xs:complexType>"
)


def _restricted_content(name: str, base: str, content: str) -> str:
    return (
        f'<xs:complexType name="{name}"><xs:simpleContent><xs:restriction base="{base}">{content}</xs:restriction>'
        "</xs:simpleContent></xs:complexType>"
    )


@pytest.mark.parametrize(
    ("types", "subject"),
    [
        pytest.param(_restricts("d", "xs:anySimpleType", ""), "simple type 'd'", id="named"),
        pytest.param(_restricts("d", "xs:anySimpleType", '<xs:length value="1"/>'), "simple type 'd'", id="facet"),
        pytest.param(
            _restricts("d", "xs:anySimpleType", '<xs:totalDigits value="2"/><xs:fractionDigits value="1"/>'),
            "simple type 'd'",
            id="digit-facets",
        ),
        # d comes first, so the check meets the type that restricts a before a itself
        pytest.param(
            _restricts("d", "a", "") + _restricts("a", "xs:anySimpleType", ""), "simple type 'a'", id="through-a-type"
        ),
        pytest.param(
            '<xs:simpleType name="d"><xs:restriction><xs:simpleType><xs:restriction base="xs:anySimpleType"/>'
            "</xs:simpleType></xs:restriction></xs:simpleType>",
            "an anonymous simple type",
            id="inline",
        ),
        pytest.param(
            _ANY_SIMPLE_CONTENT + _restricted_content("d", "c", '<xs:maxLength value="1"/>'),
            "the simple content of complex type 'd'",
            id="simple-content-extending-it",
        ),
        # Structures 3.4.2: the content type restricts the base's content, xs:anySimpleType, with no facets, so its
        # {variety} is absent as well (st-props-correct.1)
        pytest.param(
            _ANY_SIMPLE_CONTENT + _restricted_content("d", "c", ""),
            "the simple content of complex type 'd'",
            id="simple-content-extending-it-restated",
        ),
        # the check meets d before a; the type its inline type restricts is refused, not the simple content it gives
        pytest.param(
            _ANY_SIMPLE_CONTENT
            + _restricted_content("d", "c", '<xs:simpleType><xs:restriction base="a"/></xs:simpleType>')
            + _restricts("a", "xs:anySimpleType", ""),
            "simple type 'a'",
            id="simple-content-inline-type",
        ),
    ],
)
def test_restriction_of_any_simple_type_is_refused(types: str, subject: str) -> None:
    # Structures 3.14.1: the simple ur-type definition must not be named as the base type definition of any atomic
    # type; cos-st-restricts.1.1 asks an atomic type's base to be atomic or primitive
    with pytest.raises(ValueError, match=f"^{subject} restricts xs:anySimpleType; restrict a primitive type"):
        XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    "types",
    [
        pytest.param(_restricts("d", "xs:anyType", ""), id="named"),
        pytest.param(_restricts("d", "xs:string", "") + _restricts("e", "xs:anyType", ""), id="after-a-valid-type"),
        pytest.param(
            '<xs:simpleType name="d"><xs:list><xs:simpleType><xs:restriction base="xs:anyType"/></xs:simpleType>'
            "</xs:list></xs:simpleType>",
            id="inline-item-type",
        ),
    ],
)
def test_simple_type_restriction_of_any_type_is_refused(types: str) -> None:
    # Structures 3.14.6 st-props-correct.2: "it must be possible to reach a built-in primitive datatype or the simple
    # ur-type definition by repeatedly following the {base type definition}"; xs:anyType is the complex ur-type
    message = r"^a simple type cannot restrict xs:anyType, which is a complex type; restrict a primitive type such as"
    with pytest.raises(ValueError, match=message):
        XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


def test_simple_content_of_any_simple_type_narrows_to_an_inline_type() -> None:
    inline = '<xs:simpleType><xs:restriction base="xs:int"/></xs:simpleType>'
    types = _ANY_SIMPLE_CONTENT + _restricted_content("d", "c", inline)
    schema = XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')
    assert [schema.is_valid(parse_xml(f"<r>{text}</r>")) for text in ("1", "x")] == [True, False]


@pytest.mark.parametrize(
    ("base", "facets", "value", "valid"),
    [
        pytest.param("xs:dateTime", "", "2000-01-01T24:00:00Z", True, id="date-time-end-of-day"),
        pytest.param("xs:dateTime", "", "2000-01-01T24:00:00.000", True, id="date-time-zero-fraction"),
        pytest.param("xs:dateTime", "", "2000-01-01T24:00:01", False, id="date-time-past-end-of-day"),
        pytest.param("xs:dateTime", "", "2000-01-01T24:00:00.5", False, id="date-time-fraction-past-end"),
        pytest.param("xs:dateTime", "", "2000-01-01T24:01:00", False, id="date-time-minute-past-end"),
        pytest.param("xs:dateTime", "", "2000-01-01T25:00:00", False, id="date-time-hour-25"),
        pytest.param("xs:time", "", "24:00:00", True, id="time-end-of-day"),
        pytest.param(
            "xs:dateTime",
            '<xs:maxExclusive value="2000-01-02T00:00:00Z"/>',
            "2000-01-01T24:00:00Z",
            False,
            id="date-time-is-next-midnight",
        ),
        pytest.param(
            "xs:dateTime",
            '<xs:maxInclusive value="2000-01-01T24:00:00Z"/>',
            "2000-01-01T23:59:59Z",
            True,
            id="date-time-bound",
        ),
        pytest.param("xs:time", '<xs:maxInclusive value="00:00:00"/>', "24:00:00", True, id="time-is-midnight"),
    ],
)
def test_hour_24_ends_the_day(base: str, facets: str, value: str, *, valid: bool) -> None:
    # Datatypes 1.0 3.2.7.1: 24:00:00 is allowed and is 00:00:00 of the next day
    assert check(restricted(facets, base), f"<v>{value}</v>").valid is valid


@pytest.mark.parametrize(("value", "valid"), [("a", True), ("b", False), ("c", False)])
def test_value_is_one_of_every_enumeration_level(value: str, *, valid: bool) -> None:
    # Datatypes 4.3.5: a derivation's enumeration is its value space, so d's {a} leaves out the b its base allows
    types = _restricts("b", "xs:string", '<xs:enumeration value="a"/><xs:enumeration value="b"/>')
    types += _restricts("d", "b", '<xs:enumeration value="a"/>')
    assert (
        check(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>', f"<r>{value}</r>").valid is valid
    )


_ENUM_BASES: Final[str] = (
    _restricts("letters", "xs:string", '<xs:enumeration value="a"/><xs:enumeration value="b"/>')
    + _restricts("short", "xs:string", '<xs:maxLength value="2"/><xs:pattern value="[a-c]+"/>')
    + _restricts("digits", "xs:decimal", '<xs:totalDigits value="2"/>')
    + _restricts("hex-octet", "xs:hexBinary", '<xs:length value="1"/>')
    + _restricts("base64-octet", "xs:base64Binary", '<xs:maxLength value="1"/>')
    + _LIST_OF_INT
    + _INT_OR_DATE
)


@pytest.mark.parametrize(
    ("base", "value"),
    [
        pytest.param("xs:int", "x", id="letters-on-int"),
        pytest.param("letters", "z", id="outside-the-base-enumeration"),
        pytest.param("short", "abc", id="past-the-base-max-length"),
        pytest.param("short", "z", id="past-the-base-pattern"),
        pytest.param("digits", "123", id="past-the-base-total-digits"),
        pytest.param("hex-octet", "0A0B", id="past-the-base-octet-length"),
        pytest.param("xs:QName", "q:a", id="unbound-prefix"),
        pytest.param("l", "1 x", id="list-item"),
        pytest.param("u", "x", id="no-union-member"),
    ],
)
def test_enumeration_value_outside_its_base_is_refused(base: str, value: str) -> None:
    # Datatypes 4.3.5.4 enumeration valid restriction: each value is in the base's value space, its facets included
    types = _ENUM_BASES + _restricts("d", base, f'<xs:enumeration value="{value}"/>')
    message = f"^simple type 'd' gives enumeration the value '{value}', which its base type does not allow$"
    with pytest.raises(ValueError, match=message):
        XMLSchema(f'<xs:schema {_XS} xmlns:p="urn:p">{types}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    "enumeration",
    [
        pytest.param('base="xs:int"><xs:enumeration value=" 1 "/>', id="collapsed"),
        pytest.param('base="letters"><xs:enumeration value="a"/>', id="inside-the-base-enumeration"),
        pytest.param('base="xs:QName"><xs:enumeration value="p:a"/>', id="prefix-bound-on-the-schema"),
        pytest.param('base="xs:QName"><xs:enumeration xmlns:q="urn:q" value="q:a"/>', id="prefix-bound-locally"),
        pytest.param('base="xs:QName"><xs:enumeration value="a"/>', id="no-prefix"),
        pytest.param('base="l"><xs:enumeration value="1 2"/>', id="list"),
        pytest.param('base="u"><xs:enumeration value="2000-01-01"/>', id="union-member"),
        pytest.param('base="xs:token"><xs:enumeration value=" a  b "/>', id="token"),
        pytest.param('base="hex-octet"><xs:enumeration value="0A"/>', id="hex-binary-octet-length"),
        pytest.param('base="base64-octet"><xs:enumeration value="AQ=="/>', id="base64-binary-octet-length"),
    ],
)
def test_enumeration_value_of_its_base_compiles(enumeration: str) -> None:
    types = f'{_ENUM_BASES}<xs:simpleType name="d"><xs:restriction {enumeration}</xs:restriction></xs:simpleType>'
    assert XMLSchema(f'<xs:schema {_XS} xmlns:p="urn:p">{types}<xs:element name="r" type="d"/></xs:schema>')


@pytest.mark.parametrize(
    ("types", "subject"),
    [
        pytest.param(
            '<xs:simpleType name="d"><xs:restriction><xs:simpleType><xs:restriction base="xs:int">'
            '<xs:maxInclusive value="5"/></xs:restriction></xs:simpleType><xs:enumeration value="7"/></xs:restriction>'
            "</xs:simpleType>",
            "simple type 'd'",
            id="inline-base",
        ),
        pytest.param(
            '<xs:complexType name="c"><xs:simpleContent><xs:extension base="xs:int"/></xs:simpleContent>'
            '</xs:complexType><xs:complexType name="d"><xs:simpleContent><xs:restriction base="c">'
            '<xs:enumeration value="7x"/></xs:restriction></xs:simpleContent></xs:complexType>',
            "the simple content of complex type 'd'",
            id="simple-content",
        ),
    ],
)
def test_enumeration_checked_against_every_kind_of_base(types: str, subject: str) -> None:
    with pytest.raises(ValueError, match=f"^{subject} gives enumeration the value '7x?', which its base type"):
        XMLSchema(f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>')


_UP_TO_FIVE: Final[str] = _restricts("upto5", "xs:int", '<xs:maxInclusive value="5"/>')
_VALUE_TYPES: Final[str] = (
    '<xs:complexType name="sc"><xs:simpleContent><xs:extension base="xs:int"/></xs:simpleContent></xs:complexType>'
    '<xs:complexType name="mx" mixed="true"><xs:sequence><xs:element name="c" minOccurs="0"/></xs:sequence>'
    f"</xs:complexType>{_UP_TO_FIVE}"
)


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        pytest.param('<xs:element name="r" type="xs:int" default="x"/>', "element 'r' has a default", id="element"),
        pytest.param('<xs:element name="r" type="upto5" fixed="7"/>', "element 'r' has a fixed", id="element-facet"),
        pytest.param('<xs:element name="r" type="sc" default="x"/>', "element 'r' has a default", id="simple-content"),
        pytest.param(
            '<xs:element name="r" type="xs:QName" default="q:a"/>', "element 'r' has a default", id="unbound-prefix"
        ),
        pytest.param(
            '<xs:element name="w"><xs:complexType><xs:sequence><xs:element name="r" type="xs:date" default="soon"/>'
            "</xs:sequence></xs:complexType></xs:element>",
            "element 'r' has a default",
            id="local-element",
        ),
        pytest.param(
            '<xs:attribute name="a" type="xs:int" default="x"/>', "attribute 'a' has a default", id="attribute"
        ),
        pytest.param(
            '<xs:attribute name="a" fixed="9"><xs:simpleType><xs:restriction base="xs:int">'
            '<xs:maxInclusive value="5"/></xs:restriction></xs:simpleType></xs:attribute>',
            "attribute 'a' has a fixed",
            id="attribute-inline-type",
        ),
        pytest.param(
            '<xs:attribute name="a" type="xs:int"/><xs:element name="r"><xs:complexType>'
            '<xs:attribute ref="a" default="x"/></xs:complexType></xs:element>',
            "attribute 'a' has a default",
            id="attribute-ref",
        ),
        pytest.param(
            '<xs:attributeGroup name="g"><xs:attribute name="a" type="xs:boolean" fixed="yes"/></xs:attributeGroup>',
            "attribute 'a' has a fixed",
            id="attribute-group",
        ),
    ],
)
def test_value_constraint_its_type_refuses_is_refused(declaration: str, message: str) -> None:
    # Structures 3.3.6 e-props-correct.2 and 3.2.6 a-props-correct.2: a default or fixed value is valid for the type
    with pytest.raises(ValueError, match=f"^{message} value its type does not allow$"):
        XMLSchema(f'<xs:schema {_XS} xmlns:p="urn:p">{_VALUE_TYPES}{declaration}</xs:schema>')


@pytest.mark.parametrize(
    ("declaration", "document"),
    [
        pytest.param('<xs:element name="r" type="xs:int" default=" 1 "/>', "<r/>", id="collapsed"),
        pytest.param('<xs:element name="r" type="sc" default="1"/>', "<r/>", id="simple-content"),
        pytest.param('<xs:element name="r" type="mx" default="any text"/>', "<r/>", id="mixed"),
        pytest.param('<xs:element name="r" default="any text"/>', "<r/>", id="any-type"),
        pytest.param('<xs:element name="r" type="xs:QName" default="p:a"/>', "<r/>", id="prefix-bound-on-the-schema"),
        pytest.param(
            '<xs:element xmlns:q="urn:q" name="r" type="xs:QName" default="q:a"/>', "<r/>", id="prefix-bound-locally"
        ),
        pytest.param(
            '<xs:element name="r"><xs:complexType><xs:attribute name="a" default="any text"/></xs:complexType>'
            "</xs:element>",
            "<r/>",
            id="attribute-without-type",
        ),
        pytest.param('<xs:element name="r" type="xs:anySimpleType" default="x"/>', "<r/>", id="any-simple-type"),
        pytest.param(
            '<xs:notation name="n" public="n"/><xs:simpleType name="ns"><xs:restriction base="xs:NOTATION">'
            '<xs:enumeration value="n"/></xs:restriction></xs:simpleType><xs:element name="r"><xs:complexType>'
            '<xs:attribute name="a" type="ns" default="n"/></xs:complexType></xs:element>',
            "<r/>",
            id="notation",
        ),
    ],
)
def test_value_constraint_its_type_allows_compiles(declaration: str, document: str) -> None:
    schema = f'<xs:schema {_XS} xmlns:p="urn:p">{_VALUE_TYPES}{declaration}</xs:schema>'
    assert check(schema, document).valid


@pytest.mark.parametrize(
    ("declaration", "subject"),
    [
        pytest.param('<xs:element name="r" type="xs:ID" default="a"/>', "element 'r'", id="element-default"),
        pytest.param('<xs:element name="r" type="id" fixed="a"/>', "element 'r'", id="element-restricted-id"),
        pytest.param('<xs:element name="r" type="idc" default="a"/>', "element 'r'", id="element-simple-content"),
        pytest.param('<xs:attribute name="a" type="xs:ID" fixed="a"/>', "attribute 'a'", id="attribute-fixed"),
        pytest.param(
            '<xs:attribute name="b" type="id"/><xs:element name="r"><xs:complexType><xs:attribute ref="b" default="a"/>'
            "</xs:complexType></xs:element>",
            "attribute 'b'",
            id="attribute-ref",
        ),
    ],
)
def test_value_constraint_on_an_id_is_refused(declaration: str, subject: str) -> None:
    # Structures 3.3.6 e-props-correct.5 and 3.2.6 a-props-correct.3: an ID takes no value constraint
    types = _restricts("id", "xs:ID", '<xs:maxLength value="9"/>')
    types += '<xs:complexType name="idc"><xs:simpleContent><xs:extension base="xs:ID"/></xs:simpleContent>'
    types += "</xs:complexType>"
    with pytest.raises(ValueError, match=f"^{subject} is an ID, which takes no default or fixed value$"):
        XMLSchema(f"<xs:schema {_XS}>{types}{declaration}</xs:schema>")


@pytest.mark.parametrize(
    "declaration",
    [
        pytest.param('<xs:element name="r" type="xs:IDREF" default="a"/>', id="idref"),
        pytest.param('<xs:element name="r" type="ids" default="a b"/>', id="list-of-ids"),
        pytest.param('<xs:element name="r" type="xs:NCName" default="a"/>', id="base-of-id"),
    ],
)
def test_value_constraint_on_a_type_not_derived_from_id_compiles(declaration: str) -> None:
    types = '<xs:simpleType name="ids"><xs:list itemType="xs:ID"/></xs:simpleType>'
    assert XMLSchema(f"<xs:schema {_XS}>{types}{declaration}</xs:schema>")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        pytest.param(
            '<xs:sequence><xs:element ref="e" default="x"/></xs:sequence>',
            "an element reference cannot have a default or a fixed value",
            id="element-ref-default",
        ),
        pytest.param(
            '<xs:sequence><xs:element ref="e" fixed="x"/></xs:sequence>',
            "an element reference cannot have a default or a fixed value",
            id="element-ref-fixed",
        ),
        pytest.param(
            '<xs:attribute name="b" default="x" fixed="x"/>',
            "an attribute cannot have both a default and a fixed value",
            id="attribute-default-and-fixed",
        ),
        pytest.param(
            '<xs:attribute ref="a" default="x" fixed="x"/>',
            "an attribute cannot have both a default and a fixed value",
            id="attribute-ref-default-and-fixed",
        ),
        pytest.param(
            '<xs:attribute name="b" default="x" use="required"/>',
            "an attribute with a default value must have use optional",
            id="default-required",
        ),
        pytest.param(
            '<xs:attribute ref="a" default="x" use=" prohibited "/>',
            "an attribute with a default value must have use optional",
            id="ref-default-prohibited",
        ),
    ],
)
def test_misplaced_value_constraint_is_refused(content: str, message: str) -> None:
    # Structures 3.3.3 src-element.2.2, 3.2.3 src-attribute.1 and src-attribute.2
    with pytest.raises(ValueError, match=f"^{message}$"):
        XMLSchema(f"<xs:schema {_XS}>{_in_complex_type(content)}</xs:schema>")


def _in_complex_type(content: str) -> str:
    declarations = '<xs:attribute name="a" type="xs:string"/><xs:element name="e" type="xs:string"/>'
    return f'{declarations}<xs:element name="r"><xs:complexType>{content}</xs:complexType></xs:element>'


@pytest.mark.parametrize(
    ("content", "document"),
    [
        pytest.param('<xs:attribute name="b" default="x" use=" optional "/>', "<r/>", id="default-optional"),
        pytest.param('<xs:attribute name="b" fixed="x" use="required"/>', '<r b="x"/>', id="fixed-required"),
        pytest.param('<xs:attribute ref="a" fixed="x"/>', '<r a="x"/>', id="attribute-ref-fixed"),
        pytest.param(
            '<xs:annotation><xs:appinfo><xs:element ref="e" default="x"/><xs:attribute name="b" default="x" fixed="y"'
            ' use="required"/></xs:appinfo></xs:annotation>',
            "<r/>",
            id="annotation-content",
        ),
    ],
)
def test_placed_value_constraint_compiles(content: str, document: str) -> None:
    assert check(f"<xs:schema {_XS}>{_in_complex_type(content)}</xs:schema>", document).valid


_PATTERN_STEPS: Final[str] = _restricts("p", "xs:string", '<xs:pattern value="(b?){300000}"/>')


def _fixed_ref(use: str, *, fixed: str = "1", type_name: str = "xs:int") -> str:
    reference = f'<xs:complexType><xs:attribute ref="a" {use}/></xs:complexType>'
    declaration = f'<xs:attribute name="a" type="{type_name}" fixed="{fixed}"/>'
    return f'<xs:schema {_XS}>{_PATTERN_STEPS}{declaration}<xs:element name="r">{reference}</xs:element></xs:schema>'


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        pytest.param(_fixed_ref('default="1"'), "a default value, but its declaration fixes the value", id="default"),
        pytest.param(_fixed_ref('fixed="2"'), "a fixed value, but its declaration fixes another value", id="fixed"),
        pytest.param(
            _fixed_ref('fixed="b"', fixed="c", type_name="xs:string"),
            "a fixed value, but its declaration fixes another value",
            id="string",
        ),
        pytest.param(
            f'<xs:schema {_XS}><xs:attribute name="a" type="xs:int" fixed="1"/><xs:attributeGroup name="g">'
            '<xs:attribute ref="a" fixed="2"/></xs:attributeGroup></xs:schema>',
            "a fixed value, but its declaration fixes another value",
            id="attribute-group",
        ),
    ],
)
def test_attribute_use_breaking_its_declarations_fixed_value_is_refused(schema: str, message: str) -> None:
    # Structures 3.5.6 au-props-correct.2: "If the {attribute declaration} has a fixed {value constraint}, then if the
    # attribute use itself has a {value constraint}, it must also be fixed and its value must match"
    with pytest.raises(ValueError, match=f"^attribute 'a' has {message}$"):
        XMLSchema(schema)


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(_fixed_ref('fixed="1"'), id="same-value"),
        pytest.param(_fixed_ref('fixed=" +01 "'), id="same-value-written-otherwise"),
        pytest.param(_fixed_ref(""), id="no-value-of-its-own"),
        # neither check can key a value it ran out of pattern steps on, so the values cannot be told apart
        pytest.param(_fixed_ref(f'fixed="{"b" * 1000}"', fixed="b", type_name="p"), id="use-value-out-of-steps"),
        pytest.param(_fixed_ref('fixed="b"', fixed="b" * 1000, type_name="p"), id="declared-value-out-of-steps"),
        pytest.param(
            f'<xs:schema {_XS}><xs:attribute name="a" type="xs:int" fixed="1"/><xs:annotation><xs:appinfo>'
            '<xs:attribute ref="a" default="2"/></xs:appinfo></xs:annotation></xs:schema>',
            id="annotation-content",
        ),
    ],
)
def test_attribute_use_keeping_its_declarations_fixed_value_compiles(schema: str) -> None:
    assert XMLSchema(schema)


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(_fixed_ref('fixed="1"', fixed="x"), id="declaration-first"),
        pytest.param(
            f'<xs:schema {_XS}><xs:element name="r"><xs:complexType><xs:attribute ref="a" fixed="1"/>'
            '</xs:complexType></xs:element><xs:attribute name="a" type="xs:int" fixed="x"/></xs:schema>',
            id="reference-first",
        ),
    ],
)
def test_attribute_use_against_a_fixed_value_its_type_refuses_reports_the_declaration(schema: str) -> None:
    with pytest.raises(ValueError, match=r"^attribute 'a' has a fixed value its type does not allow$"):
        XMLSchema(schema)


def _referenced(use: str, declaration: str = "") -> str:
    return (
        f'<xs:schema {_XS} xmlns:p="urn:p"><xs:attribute name="a" {declaration}/><xs:element name="r">'
        f'<xs:complexType><xs:attribute ref="a" {use}/></xs:complexType></xs:element></xs:schema>'
    )


@pytest.mark.parametrize(
    ("schema", "documents"),
    [
        pytest.param(
            _referenced('fixed="x"'), ('<r a="x"/>', '<r a="y"/>', "<r/>"), id="reference-fixes-a-free-declaration"
        ),
        pytest.param(
            _referenced('fixed="x"', 'fixed="x"'), ('<r a="x"/>', '<r a="y"/>', "<r/>"), id="both-fix-one-value"
        ),
        pytest.param(_referenced("", 'fixed="x"'), ('<r a="x"/>', '<r a="y"/>', "<r/>"), id="declaration-fixes-it"),
        pytest.param(
            _referenced('fixed=" +01 "', 'type="xs:int"'),
            ('<r a="1"/>', '<r a="2"/>', "<r/>"),
            id="reference-fixes-a-value-of-its-type",
        ),
        # the reference's value is a QName of the schema, whose prefix resolves where the reference writes it
        pytest.param(
            _referenced('fixed="p:x"', 'type="xs:QName"'),
            ('<r xmlns:q="urn:p" a="q:x"/>', '<r xmlns:p="urn:q" a="p:x"/>', "<r/>"),
            id="reference-fixes-a-qname",
        ),
    ],
)
def test_attribute_reference_keeps_its_own_fixed_value(schema: str, documents: tuple[str, ...]) -> None:
    # Structures 3.5.4 Attribute Locally Valid (Use): the value "must match the canonical lexical representation of the
    # attribute use's {value constraint} value, if it is present and fixed"; 3.2.2 gives an attribute use made from a
    # reference the {value constraint} its fixed [attribute] states
    compiled = XMLSchema(schema)
    assert [compiled.is_valid(parse_xml(document)) for document in documents] == [True, False, True]


def test_value_constraint_check_out_of_pattern_steps_counts_as_valid() -> None:
    # the check cannot tell, so the value stands, and the next value is still checked
    pattern = _restricts("p", "xs:string", '<xs:pattern value="(b?){300000}"/>')
    declarations = f'{pattern}<xs:element name="r" type="p" default="{"b" * 1000}"/>'
    assert XMLSchema(f"<xs:schema {_XS}>{declarations}</xs:schema>")
    with pytest.raises(ValueError, match=r"^element 's' has a default value its type does not allow$"):
        XMLSchema(f'<xs:schema {_XS}>{declarations}<xs:element name="s" type="xs:int" default="x"/></xs:schema>')


def test_value_constraint_check_out_of_stack_counts_as_valid(
    schema_stack_guard: Callable[[int | str], None],
) -> None:  # pragma: no cover  # C coverage builds only
    schema_stack_guard(2)
    assert XMLSchema(f'<xs:schema {_XS}><xs:element name="r" type="xs:int" default="x"/></xs:schema>')


@pytest.mark.parametrize(
    ("fixed", "type_name", "text", "valid"),
    [
        pytest.param("1.0", "xs:decimal", "1", True, id="decimal-equal"),
        pytest.param("abc", "xs:decimal", "1", False, id="decimal-fixed-no-number"),
        pytest.param("maybe", "xs:boolean", "true", False, id="boolean-fixed-no-boolean"),
    ],
)
def test_fixed_value_of_an_untyped_element_read_by_xsi_type(
    fixed: str, type_name: str, text: str, *, valid: bool
) -> None:
    # the declaration's type is xs:anyType, which takes any fixed value; xsi:type then reads it as its own type
    document = f'<r {_XS} xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="{type_name}">{text}</r>'
    assert check(f'<xs:schema {_XS}><xs:element name="r" fixed="{fixed}"/></xs:schema>', document).valid is valid


@pytest.mark.parametrize("holder", ["appinfo", "documentation"])
@pytest.mark.parametrize(
    "content",
    [
        pytest.param(_restricts("a", "xs:int", '<xs:length value="1"/>'), id="facet-that-does-not-apply"),
        pytest.param(_restricts("a", "xs:int", '<xs:maxInclusive value="x"/>'), id="bound-that-is-no-value"),
        pytest.param(_restricts("a", "upto5", '<xs:maxInclusive value="x"/>'), id="bound-against-the-base-bound"),
        pytest.param(
            '<xs:element name="z"><xs:simpleType><xs:restriction><xs:simpleType><xs:restriction base="xs:int">'
            '<xs:maxInclusive value="x"/></xs:restriction></xs:simpleType><xs:maxInclusive value="5"/>'
            "</xs:restriction></xs:simpleType></xs:element>",
            id="bound-against-an-inline-bound-that-is-no-value",
        ),
        pytest.param(
            '<xs:element name="z"><xs:simpleType><xs:restriction><xs:simpleType><xs:restriction base="xs:string">'
            '<xs:maxInclusive value="5"/></xs:restriction></xs:simpleType><xs:maxInclusive value="4"/>'
            "</xs:restriction></xs:simpleType></xs:element>",
            id="bound-against-an-inline-bound-of-an-unordered-type",
        ),
        pytest.param(_restricts("a", "xs:int", '<xs:enumeration value="x"/>'), id="enumeration-off-the-base"),
        pytest.param('<xs:element name="z" type="xs:int" default="x"/>', id="element-default"),
        pytest.param('<xs:attribute name="z" type="xs:int" fixed="x"/>', id="attribute-fixed"),
        pytest.param('<xs:element name="z" type="xs:ID" default="a"/>', id="id-default"),
        pytest.param('<xs:attribute name="z" default="a" fixed="a"/>', id="attribute-default-and-fixed"),
        pytest.param('<xs:attribute name="z" default="a" use="required"/>', id="attribute-default-required"),
        pytest.param('<xs:element ref="r" default="a"/>', id="element-ref-default"),
        pytest.param('<xs:group name="g"/>', id="group-without-model"),
        pytest.param(_restricts("a", "xs:anySimpleType", ""), id="restriction-of-any-simple-type"),
        pytest.param(
            '<xs:complexType name="z"><xs:simpleContent><xs:restriction base="xs:int"/></xs:simpleContent>'
            "</xs:complexType>",
            id="simple-content-restriction-of-a-simple-type",
        ),
        pytest.param(
            '<xs:simpleType name="z"><xs:list itemType="xs:anySimpleType"/></xs:simpleType>',
            id="list-of-any-simple-type",
        ),
        pytest.param(_restricts("z", "xs:anyType", ""), id="simple-type-restriction-of-any-type"),
        pytest.param(
            '<xs:complexType name="z"><xs:simpleContent><xs:extension base="xs:anyType"/></xs:simpleContent>'
            "</xs:complexType>",
            id="simple-content-extension-of-any-type",
        ),
        pytest.param(
            '<xs:complexType name="z"><xs:complexContent><xs:extension/></xs:complexContent></xs:complexType>',
            id="extension-without-base",
        ),
        pytest.param(
            '<xs:complexType name="z"><xs:complexContent><xs:extension base="xs:anyType"><xs:length value="1"/>'
            "</xs:extension></xs:complexContent></xs:complexType>",
            id="complex-content-extension-holding-a-facet",
        ),
        pytest.param(
            '<xs:element name="z"><xs:simpleType><xs:restriction><xs:simpleType><xs:restriction base="xs:int">'
            '<xs:maxInclusive value="5" fixed="true"/></xs:restriction></xs:simpleType><xs:maxInclusive value="4"/>'
            "</xs:restriction></xs:simpleType></xs:element>",
            id="bound-its-inline-base-fixes",
        ),
    ],
)
def test_schema_checks_skip_annotation_content(content: str, holder: str) -> None:
    # xs:appinfo and xs:documentation content is no schema component, so nothing in it is refused
    annotation = f"<xs:annotation><xs:{holder}>{content}</xs:{holder}></xs:annotation>"
    schema = f'<xs:schema {_XS}>{_UP_TO_FIVE}{annotation}<xs:element name="r" type="upto5"/></xs:schema>'
    assert check(schema, "<r>5</r>").valid


@pytest.mark.parametrize("depth", [41, 1000])
def test_long_simple_type_chain_folds_to_its_built_in(depth: int) -> None:
    schema = XMLSchema(_int_chain(depth, '<xs:maxInclusive value="5"/>'))
    assert [schema.is_valid(parse_xml(f"<r>{value}</r>")) for value in ("5", "6", "abc")] == [True, False, False]
    with pytest.raises(ValueError, match=r"^simple type 'd' states length, which does not apply to its base type$"):
        XMLSchema(_int_chain(depth, '<xs:length value="1"/>'))


def _int_chain(depth: int, facet: str) -> str:
    # t0 restricts xs:int, each t{n} restricts t{n - 1} without facets, and d restricts the last one with `facet`
    links = "".join(_restricts(f"t{index}", f"t{index - 1}" if index else "xs:int", "") for index in range(depth))
    return (
        f'<xs:schema {_XS}>{links}{_restricts("d", f"t{depth - 1}", facet)}<xs:element name="r" type="d"/></xs:schema>'
    )


def test_long_simple_type_chain_compiles_in_linear_steps(work_steps: WorkSteps) -> None:
    # each type takes its base's fold whole, where it used to fold the chain below it again
    def text(count: int) -> str:
        listed = _restricts("t0", "xs:int", '<xs:enumeration value="5"/><xs:enumeration value="7"/>')
        links = "".join(
            _restricts(
                f"t{index}", f"t{index - 1}", f'<xs:maxInclusive value="{10**6 - index}"/><xs:pattern value="[0-9]+"/>'
            )
            for index in range(1, count)
        )
        return f'<xs:schema {_XS}>{listed}{links}<xs:element name="r" type="t{count - 1}"/></xs:schema>'

    work_steps.assert_linear(lambda count: partial(XMLSchema, text(count)), (250, 1000))
    schema = XMLSchema(text(1000))
    assert [schema.is_valid(parse_xml(f"<r>{value}</r>")) for value in ("5", "05", "6", "abc")] == [
        True,
        True,
        False,
        False,
    ]


def test_simple_content_narrowing_an_inline_type_compiles_in_linear_steps(work_steps: WorkSteps) -> None:
    # each complex type lays the inline type's fold over its base's and refers to its patterns, where it walked the
    # inline type's whole chain again
    def text(count: int) -> str:
        pattern = '<xs:pattern value="[0-9]+"/>'
        chain = "".join(
            _restricts(f"s{index}", f"s{index - 1}" if index else "xs:int", pattern) for index in range(count)
        )
        base = _simple_content("c", '<xs:extension base="xs:int"/>')
        inline = f'<xs:simpleType><xs:restriction base="s{count - 1}"/></xs:simpleType>'
        restricted = f'<xs:restriction base="c">{inline}</xs:restriction>'
        narrowing = "".join(_simple_content(f"x{index}", restricted) for index in range(count))
        return f'<xs:schema {_XS}>{chain}{base}{narrowing}<xs:element name="r" type="x{count - 1}"/></xs:schema>'

    work_steps.assert_linear(lambda count: partial(XMLSchema, text(count)), (250, 1000))
    schema = XMLSchema(text(1000))
    assert [schema.is_valid(parse_xml(f"<r>{value}</r>")) for value in ("5", "-5", "abc")] == [True, False, False]


def _simple_content(name: str, derivation: str) -> str:
    return f'<xs:complexType name="{name}"><xs:simpleContent>{derivation}</xs:simpleContent></xs:complexType>'


def test_restating_a_narrowed_simple_content_value_meets_its_inline_type() -> None:
    # x's enumerations go on past its inline type's to c's, so a value restated through x is checked against both
    with pytest.raises(ValueError, match=r"^the simple content of complex type 'e' gives enumeration the value '5'"):
        XMLSchema(_narrowed_restatement("5"))
    assert XMLSchema(_narrowed_restatement("4")).is_valid(parse_xml("<r>4</r>"))


def _narrowed_restatement(value: str) -> str:
    listed = '<xs:enumeration value="4"/><xs:enumeration value="7"/>'
    digit = _restricts("digit", "xs:int", f'<xs:pattern value="[0-9]"/>{listed}')
    inline = _restricts("", "digit", f'<xs:pattern value="[0-9]"/>{listed}').replace(' name=""', "")
    base = _simple_content("c", '<xs:extension base="digit"/>')
    narrowed = _simple_content("x", f'<xs:restriction base="c">{inline}{listed}</xs:restriction>')
    restated = _simple_content("e", f'<xs:restriction base="x"><xs:enumeration value="{value}"/></xs:restriction>')
    return f'<xs:schema {_XS}>{digit}{base}{narrowed}{restated}<xs:element name="r" type="e"/></xs:schema>'


# an inline type over an inline list type: the list's chain is no built-in's, and is folded under it, a step down
_NESTED_INTS: Final[str] = (
    '<xs:simpleType name=""><xs:restriction><xs:simpleType><xs:restriction base="ints"><xs:maxLength value="2"/>'
    "</xs:restriction></xs:simpleType></xs:restriction></xs:simpleType>"
)


@pytest.mark.parametrize(
    ("base", "inner", "own", "value", "valid"),
    [
        pytest.param("by-digit", _restricts("", "digit", ""), "", "5", True, id="both-pass"),
        pytest.param("by-digit", _restricts("", "digit", ""), "", "7", False, id="base-pattern"),
        pytest.param(
            "by-digit", _restricts("", "digit", '<xs:pattern value="[3-9]"/>'), "", "2", False, id="inner-pattern"
        ),
        pytest.param(
            "by-digit",
            _restricts("", "digit", ""),
            '<xs:enumeration value="1"/><xs:enumeration value="4"/>',
            "4",
            True,
            id="own-enumeration-over-both",
        ),
        pytest.param(
            "by-string",
            _restricts("", "words", '<xs:whiteSpace value="collapse"/>'),
            "",
            " ab  c ",
            True,
            id="inner-space",
        ),
        pytest.param("by-ints", _NESTED_INTS, "", "1 2", True, id="inline-list"),
        pytest.param("by-ints", _NESTED_INTS, "", "1 2 3", False, id="inline-list-length"),
    ],
)
def test_simple_content_restriction_applies_its_base_and_inline_type(
    base: str, inner: str, own: str, value: str, *, valid: bool
) -> None:
    # Structures 3.4.2: the content narrows the inline type, and this processor applies the base's facets as well
    types = "".join((
        _restricts("digit", "xs:int", '<xs:pattern value="[0-5]"/>'),
        _restricts("words", "xs:string", '<xs:pattern value="[a-z ]+"/>'),
        _simple_content("by-digit", '<xs:extension base="digit"/>'),
        _simple_content("by-string", '<xs:extension base="xs:string"/>'),
        '<xs:simpleType name="ints"><xs:list itemType="xs:int"/></xs:simpleType>',
        _simple_content("by-ints", '<xs:extension base="ints"/>'),
    ))
    inline = inner.replace(' name=""', "")
    narrowed = _simple_content("x", f'<xs:restriction base="{base}">{inline}{own}</xs:restriction>')
    schema = f'<xs:schema {_XS}>{types}{narrowed}<xs:element name="r" type="x"/></xs:schema>'
    assert check(schema, f"<r>{value}</r>").valid is valid


def test_chain_restating_its_enumeration_compiles_in_linear_steps(work_steps: WorkSteps) -> None:
    # a value its base already lists, written the same, is checked down to that base only
    def text(count: int) -> str:
        facets = '<xs:enumeration value="5"/><xs:enumeration value="7"/><xs:pattern value="[0-9]+"/>'
        links = "".join(
            _restricts(f"t{index}", f"t{index - 1}" if index else "xs:int", facets) for index in range(count)
        )
        return f'<xs:schema {_XS}>{links}<xs:element name="r" type="t{count - 1}"/></xs:schema>'

    work_steps.assert_linear(lambda count: partial(XMLSchema, text(count)), (250, 1000))
    schema = XMLSchema(text(1000))
    assert [schema.is_valid(parse_xml(f"<r>{value}</r>")) for value in ("5", "7", "05", "6")] == [
        True,
        True,
        True,
        False,
    ]


@pytest.mark.parametrize(
    ("level", "pattern", "value"),
    [
        pytest.param(0, "[0-9]", "05", id="written-otherwise-meets-the-pattern-below"),
        pytest.param(1, "[0-6]", "7", id="own-pattern-of-the-listing-base"),
        pytest.param(2, "[0-6]", "7", id="pattern-between"),
    ],
)
def test_restated_enumeration_value_meets_the_patterns_above_its_listing(level: int, pattern: str, value: str) -> None:
    # t1 lists 5 and 7, d restates `value` over t2, and `pattern` sits on t{level}
    facets = ["", '<xs:enumeration value="5"/><xs:enumeration value="7"/>', ""]
    facets[level] += f'<xs:pattern value="{pattern}"/>'
    links = (
        _restricts("t0", "xs:int", facets[0]) + _restricts("t1", "t0", facets[1]) + _restricts("t2", "t1", facets[2])
    )
    listed = _restricts("d", "t2", f'<xs:enumeration value="{value}"/>')
    schema = f'<xs:schema {_XS}>{links}{listed}<xs:element name="r" type="d"/></xs:schema>'
    with pytest.raises(ValueError, match=rf"^simple type 'd' gives enumeration the value '{value}', which its base"):
        XMLSchema(schema)


@pytest.mark.parametrize(
    ("base", "enumeration", "value", "valid"),
    [
        pytest.param("xs:int", "1", "01", True, id="int-leading-zero"),
        pytest.param("xs:int", "-1", "-01", True, id="int-negative"),
        pytest.param("xs:int", "1", "+1", True, id="int-plus-sign"),
        pytest.param("xs:int", "0", "-0", True, id="int-negative-zero"),
        pytest.param("xs:int", "1", "2", False, id="int-other-value"),
        pytest.param("xs:decimal", "1", "1.0", True, id="decimal-trailing-zero"),
        pytest.param("xs:decimal", "1.5", "1.50", True, id="decimal-fraction"),
        pytest.param("xs:float", "1", "1.0E0", True, id="float-exponent"),
        pytest.param("xs:float", "0.1", "0.10000000149011612", True, id="float-rounds-to-float"),
        pytest.param("xs:double", "0.1", "0.10000000149011612", False, id="double-keeps-precision"),
        pytest.param("xs:double", "0", "-0", True, id="double-one-zero"),
        pytest.param("xs:double", "NaN", "NaN", True, id="double-nan-equals-itself"),
        pytest.param("xs:date", "2000-01-01Z", "2000-01-01+00:00", True, id="date-utc-offset"),
        pytest.param("xs:dateTime", "2000-01-01T12:00:00Z", "2000-01-01T13:00:00+01:00", True, id="date-time-zone"),
        pytest.param("xs:dateTime", "2000-01-02T00:00:00", "2000-01-01T24:00:00", True, id="date-time-hour-24"),
        pytest.param("xs:date", "2000-01-01", "2000-01-01Z", False, id="date-with-and-without-zone"),
        pytest.param("xs:time", "12:00:00.5", "12:00:00.50", True, id="time-fraction"),
        pytest.param("xs:gYear", "2000Z", "2000+00:00", True, id="g-year"),
        pytest.param("xs:date", "300000000-01-01", "300000000-01-01", True, id="date-past-exact-seconds"),
        pytest.param("xs:duration", "P300000000000000000Y", "P300000000000000000Y", True, id="duration-past-exact"),
        pytest.param("xs:duration", "PT300000000000000000S", "PT300000000000000000S", True, id="seconds-past-exact"),
        pytest.param("xs:duration", "P1D", "PT24H", True, id="duration-day-in-hours"),
        pytest.param("xs:duration", "P1Y", "P12M", True, id="duration-year-in-months"),
        pytest.param("xs:duration", "P1M", "P30D", False, id="duration-month-not-days"),
        pytest.param("xs:hexBinary", "0A", "0a", True, id="hex-binary-case"),
        pytest.param("xs:base64Binary", "AQ==", "AQ ==", True, id="base64-binary-space"),
        pytest.param("xs:base64Binary", "az+/09AZ", "az+/ 09AZ", True, id="base64-binary-every-character"),
        pytest.param("xs:QName", "a", "a", True, id="qname"),
        pytest.param("xs:NOTATION", "n", "n", True, id="notation"),
        pytest.param("xs:string", "a", "a ", False, id="string-as-written"),
        pytest.param("xs:token", "a b", " a  b ", True, id="token-after-collapse"),
        pytest.param("xs:anyURI", "a", "a", True, id="any-uri"),
        pytest.param("xs:NMTOKENS", "a b", " a  b ", True, id="built-in-list"),
        pytest.param("int-list", "1 2", "01 +2", True, id="list-items"),
        pytest.param("int-list", "1 2", "1", False, id="list-length"),
        pytest.param("int-list", "1 2", "1 x", False, id="list-invalid-item"),
        pytest.param("int-or-string", "1", "01", True, id="union-member-value"),
        pytest.param("int-or-string", "a", "a", True, id="union-string-member"),
        pytest.param("int-or-string", "1", "x", False, id="union-other-member"),
        pytest.param("boolean-or-int", "true", "1", True, id="union-boolean-member"),
        pytest.param("boolean-or-int", "true", "0", False, id="union-boolean-other-value"),
    ],
)
def test_enumeration_matches_in_the_value_space(base: str, enumeration: str, value: str, *, valid: bool) -> None:
    # Datatypes 4.3.5.4: an enumeration value stands for a value, so equal values match however they are written
    facets = f'<xs:enumeration value="{enumeration}"/>'
    types = (
        '<xs:simpleType name="int-list"><xs:list itemType="xs:int"/></xs:simpleType>'
        '<xs:simpleType name="int-or-string"><xs:union memberTypes="xs:int xs:string"/></xs:simpleType>'
        '<xs:simpleType name="boolean-or-int"><xs:union memberTypes="xs:boolean xs:int"/></xs:simpleType>'
        '<xs:notation name="n" public="p"/>'
    )
    schema = f'<xs:schema {_XS}>{types}{_restricts("e", base, facets)}<xs:element name="r" type="e"/></xs:schema>'
    assert check(schema, f"<r>{value}</r>").valid is valid


@pytest.mark.parametrize(
    ("base", "enumeration", "document", "valid"),
    [
        pytest.param("xs:QName", 'value="p:a"', '<r xmlns:q="urn:x">q:a</r>', True, id="other-prefix-one-namespace"),
        pytest.param("xs:QName", 'value="p:a"', '<r xmlns:p="urn:y">p:a</r>', False, id="one-prefix-other-namespace"),
        pytest.param("xs:QName", 'value="p:a"', "<r>p:a</r>", False, id="prefix-bound-nowhere"),
        pytest.param("xs:QName", 'xmlns="urn:x" value="a"', "<r>a</r>", False, id="default-namespace-of-the-schema"),
        pytest.param("xs:QName", 'value="a"', "<r>a</r>", True, id="no-namespace"),
        pytest.param("names", 'value="p:a p:b"', '<r xmlns:q="urn:x">q:a q:b</r>', True, id="list-other-prefix"),
        pytest.param("names", 'value="p:a p:b"', '<r xmlns:p="urn:y">p:a p:b</r>', False, id="list-other-namespace"),
        pytest.param("name-or-int", 'value="p:a"', '<r xmlns:q="urn:x">q:a</r>', True, id="union-other-prefix"),
        pytest.param("name-or-int", 'value="p:a"', '<r xmlns:p="urn:y">p:a</r>', False, id="union-other-namespace"),
    ],
)
def test_qname_enumeration_matches_by_expanded_name(base: str, enumeration: str, document: str, *, valid: bool) -> None:
    # Datatypes 3.2.18: the value space of QName is the set of tuples {namespace name, local part}, so the prefix a
    # value is written with only names its namespace, in the schema and in the instance alike
    types = (
        '<xs:simpleType name="names"><xs:list itemType="xs:QName"/></xs:simpleType>'
        '<xs:simpleType name="name-or-int"><xs:union memberTypes="xs:QName xs:int"/></xs:simpleType>'
        f"{_restricts('e', base, f'<xs:enumeration {enumeration}/>')}"
    )
    schema = f'<xs:schema {_XS} xmlns:p="urn:x">{types}<xs:element name="r" type="e"/></xs:schema>'
    assert check(schema, document).valid is valid


@pytest.mark.parametrize(
    ("document", "valid"),
    [
        pytest.param('<q:r xmlns:q="urn:x">q:n</q:r>', True, id="other-prefix-one-namespace"),
        pytest.param('<q:r xmlns:q="urn:x" xmlns:p="urn:y">p:n</q:r>', False, id="one-prefix-other-namespace"),
    ],
)
def test_notation_enumeration_matches_by_expanded_name(document: str, *, valid: bool) -> None:
    # Datatypes 3.2.19: NOTATION's value space is the QNames of the notations declared in the schema
    notations = _restricts("e", "xs:NOTATION", '<xs:enumeration value="p:n"/>')
    schema = (
        f'<xs:schema {_XS} targetNamespace="urn:x" xmlns:p="urn:x"><xs:notation name="n" public="n"/>{notations}'
        '<xs:element name="r" type="p:e"/></xs:schema>'
    )
    assert check(schema, document).valid is valid


_QNAME_LISTED: Final[str] = _restricts("e", "xs:QName", '<xs:enumeration value="p:a"/>')
_NOTATION_LISTED: Final[str] = _restricts("m", "xs:NOTATION", '<xs:enumeration value="n"/>')


@pytest.mark.parametrize(
    ("declaration", "document", "valid"),
    [
        pytest.param(
            '<xs:element name="r" type="xs:QName" fixed="p:a"/>', '<r xmlns:q="urn:x">q:a</r>', True, id="element"
        ),
        pytest.param(
            '<xs:element name="r" type="xs:QName" fixed="p:a"/>',
            '<r xmlns:p="urn:y">p:a</r>',
            False,
            id="element-other-namespace",
        ),
        pytest.param(
            '<xs:element name="r" type="xs:QName" fixed="p:a"/>', "<r>p:a</r>", False, id="element-prefix-bound-nowhere"
        ),
        pytest.param('<xs:element name="r" type="xs:QName" fixed="p:a"/>', "<r/>", True, id="element-takes-it"),
        pytest.param(
            '<xs:element name="r" type="xs:QName" fixed="p:a"/>',
            '<r xmlns:q="urn:x">q:b</r>',
            False,
            id="element-other-local-name",
        ),
        pytest.param('<xs:element name="r" type="xs:QName" fixed="a"/>', "<r>a</r>", True, id="element-no-namespace"),
        pytest.param(
            f'<xs:notation name="n" public="n"/>{_NOTATION_LISTED}<xs:element name="r" type="m" fixed="n"/>',
            "<r>n</r>",
            True,
            id="notation",
        ),
        pytest.param(
            '<xs:element name="r"><xs:complexType><xs:attribute name="a" type="xs:QName" fixed="p:a"/>'
            "</xs:complexType></xs:element>",
            '<r xmlns:q="urn:x" a="q:a"/>',
            True,
            id="attribute",
        ),
        pytest.param(
            '<xs:element name="r"><xs:complexType><xs:attribute name="a" type="xs:QName" fixed="p:a"/>'
            "</xs:complexType></xs:element>",
            '<r xmlns:p="urn:y" a="p:a"/>',
            False,
            id="attribute-other-namespace",
        ),
        # the value the declaration gives resolves where the schema writes it, whatever the instance binds p to
        pytest.param(
            f'{_QNAME_LISTED}<xs:element name="r" type="e" default="p:a"/>',
            '<r xmlns:p="urn:y"/>',
            True,
            id="default-against-an-enumeration",
        ),
        pytest.param(
            f'{_QNAME_LISTED}<xs:element name="r" type="e" fixed="p:a"/>',
            '<r xmlns:p="urn:y"/>',
            True,
            id="fixed-against-an-enumeration",
        ),
    ],
)
def test_qname_fixed_value_matches_by_expanded_name(declaration: str, document: str, *, valid: bool) -> None:
    # Structures 3.3.4 clause 5.2.2.2.2 and 3.2.4 au-props-correct: a fixed value is matched in the value space
    assert check(f'<xs:schema {_XS} xmlns:p="urn:x">{declaration}</xs:schema>', document).valid is valid


@pytest.mark.parametrize(
    ("document", "valid"),
    [
        pytest.param("<r><v>p:a</v></r>", False, id="element-unbound"),
        pytest.param("<r xmlns:p='urn:p'><v>p:a</v></r>", True, id="element-bound"),
        pytest.param("<r><v>a</v></r>", True, id="element-unprefixed"),
        pytest.param("<r><v>xml:a</v></r>", True, id="element-xml-prefix"),
        pytest.param("<r a='p:a'/>", False, id="attribute-unbound"),
        pytest.param("<r xmlns:p='urn:p' a='p:a'/>", True, id="attribute-bound"),
        pytest.param("<r><l>b p:a</l></r>", False, id="list-item-unbound"),
        pytest.param("<r xmlns:p='urn:p'><l>b p:a</l></r>", True, id="list-item-bound"),
        pytest.param("<r><u>p:a</u></r>", True, id="union-string-member-takes-it"),
        pytest.param("<r><q>p:a</q></r>", False, id="union-of-qnames-only"),
    ],
)
def test_qname_value_needs_its_prefix_bound(document: str, *, valid: bool) -> None:
    # Datatypes 3.2.18: "The value space of QName is the set of tuples {namespace name, local part}", and the mapping to
    # it "requires a namespace declaration to be in scope for the context in which QName is used"
    schema = XMLSchema(
        f'<xs:schema {_XS}><xs:simpleType name="l"><xs:list itemType="xs:QName"/></xs:simpleType>'
        '<xs:simpleType name="u"><xs:union memberTypes="xs:QName xs:string"/></xs:simpleType>'
        '<xs:simpleType name="q"><xs:union memberTypes="xs:QName"/></xs:simpleType><xs:element name="r">'
        '<xs:complexType><xs:sequence><xs:element name="v" type="xs:QName" minOccurs="0"/>'
        '<xs:element name="l" type="l" minOccurs="0"/><xs:element name="u" type="u" minOccurs="0"/>'
        '<xs:element name="q" type="q" minOccurs="0"/></xs:sequence><xs:attribute name="a" type="xs:QName"/>'
        "</xs:complexType></xs:element></xs:schema>"
    )
    assert schema.is_valid(parse_xml(document)) is valid


def test_qname_value_with_an_unbound_prefix_reports_it() -> None:
    schema = XMLSchema(f'<xs:schema {_XS}><xs:element name="r" type="xs:QName"/></xs:schema>')
    assert [error.message for error in schema.validate(parse_xml("<r>p:a</r>")).errors] == [
        "value 'p:a' has a prefix bound to no namespace"
    ]


def test_list_default_with_an_unbound_prefix_is_refused() -> None:
    schema = (
        f'<xs:schema {_XS}><xs:simpleType name="l"><xs:list itemType="xs:QName"/></xs:simpleType>'
        '<xs:element name="r" type="l" default="a p:b"/></xs:schema>'
    )
    with pytest.raises(ValueError, match=r"^element 'r' has a default value its type does not allow$"):
        XMLSchema(schema)


def test_qname_enumeration_restated_under_another_prefix_compiles() -> None:
    # Datatypes 4.3.5.4: a restriction's enumeration values are values of its base, compared in the value space
    assert check(_restated_qname('xmlns:q="urn:x" value="q:a"'), '<r xmlns:q="urn:x">q:a</r>').valid


def _restated_qname(restated: str) -> str:
    types = f"{_QNAME_LISTED}{_restricts('d', 'e', f'<xs:enumeration {restated}/>')}"
    return f'<xs:schema {_XS} xmlns:p="urn:x">{types}<xs:element name="r" type="d"/></xs:schema>'


def test_qname_enumeration_restated_in_another_namespace_is_refused() -> None:
    with pytest.raises(ValueError, match=r"^simple type 'd' gives enumeration the value 'p:a'"):
        XMLSchema(_restated_qname('xmlns:p="urn:y" value="p:a"'))


def test_attribute_use_fixing_a_qname_under_another_prefix_compiles() -> None:
    assert XMLSchema(_fixed_qname_ref('xmlns:q="urn:x" fixed="q:a"'))


def _fixed_qname_ref(use: str) -> str:
    return (
        f'<xs:schema {_XS} xmlns:p="urn:x"><xs:attribute name="a" type="xs:QName" fixed="p:a"/><xs:element name="r">'
        f'<xs:complexType><xs:attribute ref="a" {use}/></xs:complexType></xs:element></xs:schema>'
    )


def test_attribute_use_fixing_a_qname_in_another_namespace_is_refused() -> None:
    with pytest.raises(ValueError, match=r"^attribute 'a' has a fixed value, but its declaration fixes another"):
        XMLSchema(_fixed_qname_ref('xmlns:p="urn:y" fixed="p:a"'))


_ItemValue: TypeAlias = bytes | int | str | tuple[str, int | bytes]
_INTEGER: Final[re.Pattern[str]] = re.compile(r"[+-]?[0-9]+")
_ITEM_TYPES: Final[str] = (
    '<xs:simpleType name="b64-list"><xs:list itemType="xs:base64Binary"/></xs:simpleType>'
    '<xs:simpleType name="int-or-b64"><xs:union memberTypes="xs:int xs:base64Binary"/></xs:simpleType>'
    '<xs:simpleType name="union-list"><xs:list itemType="int-or-b64"/></xs:simpleType>'
)


@pytest.mark.parametrize(
    ("base", "facets", "enumeration", "value"),
    [
        pytest.param("b64-list", "", "QQ== Qg==", "QQBiQg==", id="two-items-against-one"),
        pytest.param("b64-list", "", "QQBiQg==", "QQ== Qg==", id="one-item-against-two"),
        pytest.param("b64-list", "", "AA== AA==", "AABiAA==", id="zero-octets"),
        pytest.param("b64-list", '<xs:maxLength value="1"/>', "QQ== Qg==", "QQBiQg==", id="max-length"),
        pytest.param("union-list", "", "QQ== Qg==", "QQBiQg==", id="union-items"),
    ],
)
def test_list_enumeration_tells_items_apart_by_their_octets(
    base: str, facets: str, enumeration: str, value: str
) -> None:
    # one item holding the octets 41 00 62 42 is no list of the two items 41 and 42 (Datatypes 3.2.1)
    listed = _restricts("e", base, f'<xs:enumeration value="{enumeration}"/>')
    narrowed = _restricts("n", "e", facets)
    schema = f'<xs:schema {_XS}>{_ITEM_TYPES}{listed}{narrowed}<xs:element name="r" type="n"/></xs:schema>'
    assert not check(schema, f"<r>{value}</r>").valid


def test_list_enumeration_restating_merged_octets_is_refused() -> None:
    listed = _restricts("e", "b64-list", '<xs:enumeration value="QQ== Qg=="/>')
    restated = _restricts("d", "e", '<xs:enumeration value="QQBiQg=="/>')
    with pytest.raises(ValueError, match=r"^simple type 'd' gives enumeration the value 'QQBiQg==', which its base"):
        XMLSchema(f'<xs:schema {_XS}>{_ITEM_TYPES}{listed}{restated}<xs:element name="r" type="d"/></xs:schema>')


def _octets(rng: random.Random) -> bytes:
    # the octets the list keys used to close items with, and to tag them, come often
    return bytes(rng.choice((0x00, 0x01, 0x02, 0x41, 0x42, 0x4C, 0x53, 0x62, 0xFF)) for _ in range(rng.randint(1, 4)))


def _base64_item(rng: random.Random) -> tuple[str, _ItemValue]:
    octets = _octets(rng)
    return base64.b64encode(octets).decode(), octets


def _hex_item(rng: random.Random) -> tuple[str, _ItemValue]:
    octets = _octets(rng)
    return "".join(rng.choice((char, char.upper())) for char in octets.hex()), octets


def _int_item(rng: random.Random) -> tuple[str, _ItemValue]:
    number = rng.randint(-3, 3)
    sign = rng.choice(("+", "")) if number >= 0 else "-"
    return f"{sign}{'0' * rng.randint(0, 2)}{abs(number)}", number


def _token_item(rng: random.Random) -> tuple[str, _ItemValue]:
    token = "".join(rng.choice("ab") for _ in range(rng.randint(1, 3)))
    return token, token


def _union_item(rng: random.Random) -> tuple[str, _ItemValue]:
    # the first member that accepts the text gives the value: digits are an int even when they are base64 too
    text, _ = rng.choice((_int_item, _base64_item))(rng)
    return text, ("int", int(text)) if _INTEGER.fullmatch(text) else ("octets", base64.b64decode(text))


@pytest.mark.parametrize(
    ("base", "item"),
    [
        pytest.param("b64-list", _base64_item, id="base64Binary"),
        pytest.param("hex-list", _hex_item, id="hexBinary"),
        pytest.param("int-list", _int_item, id="int"),
        pytest.param("token-list", _token_item, id="token"),
        pytest.param("union-list", _union_item, id="union"),
    ],
)
def test_list_enumeration_matches_exactly_the_equal_lists(
    base: str, item: Callable[[random.Random], tuple[str, _ItemValue]]
) -> None:
    # distinct lists never match, equal ones always do, however their items are written
    rng = random.Random(base)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed seed, not for security
    types = (
        f"{_ITEM_TYPES}"
        '<xs:simpleType name="hex-list"><xs:list itemType="xs:hexBinary"/></xs:simpleType>'
        '<xs:simpleType name="int-list"><xs:list itemType="xs:int"/></xs:simpleType>'
        '<xs:simpleType name="token-list"><xs:list itemType="xs:token"/></xs:simpleType>'
    )
    pairs = [(_item_list(rng, item), _item_list(rng, item)) for _ in range(150)]
    pairs += [(listed, listed) for listed, _ in pairs[:20]]
    for (listed, listed_value), (written, written_value) in pairs:
        facets = f'<xs:enumeration value="{listed}"/>'
        schema = f'<xs:schema {_XS}>{types}{_restricts("e", base, facets)}<xs:element name="r" type="e"/></xs:schema>'
        assert check(schema, f"<r>{written}</r>").valid is (listed_value == written_value), (listed, written)


def _item_list(
    rng: random.Random, item: Callable[[random.Random], tuple[str, _ItemValue]]
) -> tuple[str, tuple[_ItemValue, ...]]:
    items = [item(rng) for _ in range(rng.randint(1, 4))]
    return " ".join(text for text, _ in items), tuple(value for _, value in items)


@pytest.mark.parametrize("base", ["b64-list", "union-list"])
def test_list_enumeration_tells_two_items_from_one_holding_both(base: str) -> None:
    # the items join with what a list key could put between two items: an old terminator and tag, a length and tag
    rng = random.Random(base)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed seed, not for security
    for _ in range(100):
        first, second = _octets(rng), _octets(rng)
        joint = rng.choice((b"\x00b", bytes((0, 1 + len(second), 0x62)), bytes((0, 0, 0, 1 + len(second), 0x62)), b""))
        pair = f"{base64.b64encode(first).decode()} {base64.b64encode(second).decode()}"
        joined = base64.b64encode(first + joint + second).decode()
        facets = f'<xs:enumeration value="{pair}"/>'
        schema = (
            f'<xs:schema {_XS}>{_ITEM_TYPES}{_restricts("e", base, facets)}<xs:element name="r" type="e"/></xs:schema>'
        )
        assert not check(schema, f"<r>{joined}</r>").valid, (pair, joined)


@pytest.mark.parametrize(
    ("base", "stated", "restated"),
    [
        pytest.param("xs:int", "1", "01", id="int"),
        pytest.param("xs:decimal", "1", "1.0", id="decimal"),
        pytest.param("xs:date", "2000-01-01Z", "2000-01-01+00:00", id="date"),
        pytest.param("int-list", "1 2", "01 2", id="list"),
    ],
)
def test_enumeration_restating_a_base_value_compiles(base: str, stated: str, restated: str) -> None:
    types = (
        '<xs:simpleType name="int-list"><xs:list itemType="xs:int"/></xs:simpleType>'
        f"{_restricts('b', base, f'<xs:enumeration value={stated!r}/>')}"
        f"{_restricts('d', 'b', f'<xs:enumeration value={restated!r}/>')}"
    )
    schema = f'<xs:schema {_XS}>{types}<xs:element name="r" type="d"/></xs:schema>'
    assert [check(schema, f"<r>{value}</r>").valid for value in (stated, restated)] == [True, True]


@pytest.mark.parametrize(
    ("base", "spell"),
    [pytest.param("xs:int", "{}", id="int"), pytest.param("xs:token", "v{}", id="token")],
)
def test_restriction_of_a_long_enumeration_compiles_in_linear_steps(
    work_steps: WorkSteps, base: str, spell: str
) -> None:
    # each restated value used to be looked up in the base's enumeration one value at a time
    def text(count: int) -> str:
        values = "".join(f'<xs:enumeration value="{spell.format(index)}"/>' for index in range(count))
        types = f"{_restricts('a', base, values)}{_restricts('b', 'a', values)}"
        return f'<xs:schema {_XS}>{types}<xs:element name="r" type="b"/></xs:schema>'

    work_steps.assert_linear(lambda count: partial(XMLSchema, text(count)), (500, 2000))
    assert [check(text(500), f"<r>{spell.format(value)}</r>").valid for value in (499, 500)] == [True, False]


def test_enumeration_check_out_of_pattern_steps_matches_as_written() -> None:
    # the compile cannot key a value it ran out of pattern steps on, so the derivation compares values as written; the
    # padding buys the document the pattern steps the compile check lacked
    pattern = _restricts("p", "xs:string", '<xs:pattern value="(b?){300000}"/>')
    listed = _restricts("q", "p", f'<xs:enumeration value="{"b" * 1000}"/><xs:enumeration value="b"/>')
    root = (
        '<xs:element name="d"><xs:complexType><xs:sequence><xs:element name="r" type="q" maxOccurs="2"/>'
        '<xs:element name="s" type="xs:string"/></xs:sequence></xs:complexType></xs:element>'
    )
    schema = XMLSchema(f"<xs:schema {_XS}>{pattern}{listed}{root}</xs:schema>")
    result = schema.validate(parse_xml(f"<d><r>{'b' * 1000}</r><r>c</r><s>{'x' * 10**6}</s></d>"))
    assert [error.message for error in result.errors] == [
        "value is not one of the enumerated values",
        "value does not match the required pattern",
    ]


def test_list_enumeration_check_out_of_pattern_steps_matches_as_written() -> None:
    pattern = _restricts("p", "xs:string", '<xs:pattern value="(b?){300000}"/>')
    # the list's enumeration value ran out of steps in its items' pattern, so the list compares values as written
    value = "b" * 1000
    enumeration = _restricts("q", "l", f'<xs:enumeration value="{value}"/>')
    listed = f'<xs:simpleType name="l"><xs:list itemType="p"/></xs:simpleType>{enumeration}'
    root = (
        '<xs:element name="d"><xs:complexType><xs:sequence><xs:element name="r" type="q" maxOccurs="2"/>'
        '<xs:element name="s" type="xs:string"/></xs:sequence></xs:complexType></xs:element>'
    )
    schema = XMLSchema(f"<xs:schema {_XS}>{pattern}{listed}{root}</xs:schema>")
    result = schema.validate(parse_xml(f"<d><r>{value}</r><r>b b</r><s>{'x' * 10**6}</s></d>"))
    assert [error.message for error in result.errors] == ["value is not one of the enumerated values"]
