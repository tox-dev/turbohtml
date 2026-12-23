from __future__ import annotations

import inspect
import json
import random
import re
import shutil
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # the test runs a fixed command in a subprocess
import sys
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

import pytest
import tinycss2
from bench.operations import INPUTS

from turbohtml import clean
from turbohtml.clean import CSSMinify, Minify, minify, minify_css, minify_css_inline

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from traced_bytes import PeakBytes
    from work_steps import WorkSteps

_NEWLY: Final[CSSMinify] = CSSMinify(baseline=2021)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("flex-direction:row", "flex-wrap:wrap", id="flex-flow"),
        pytest.param("align-content:center", "justify-content:end", id="place-content"),
        pytest.param("align-items:center", "justify-items:end", id="place-items"),
        pytest.param("align-self:auto", "justify-self:stretch", id="place-self"),
        pytest.param("overflow-x:hidden", "overflow-y:auto", id="overflow"),
        pytest.param("row-gap:5px", "column-gap:6px", id="gap"),
        pytest.param("margin-inline-start:5px", "margin-inline-end:6px", id="margin-inline"),
        pytest.param("margin-block-start:5px", "margin-block-end:6px", id="margin-block"),
        pytest.param("padding-inline-start:5px", "padding-inline-end:6px", id="padding-inline"),
        pytest.param("padding-block-start:5px", "padding-block-end:6px", id="padding-block"),
        pytest.param("inset-inline-start:5px", "inset-inline-end:6px", id="inset-inline"),
        pytest.param("inset-block-start:5px", "inset-block-end:6px", id="inset-block"),
    ],
)
@pytest.mark.parametrize("invalid_part", [pytest.param(0, id="first"), pytest.param(1, id="second")])
def test_minify_css_invalid_longhand_blocks_pair_shorthand(first: str, second: str, invalid_part: int) -> None:
    declarations = [first, second]
    declarations[invalid_part] = f"{declarations[invalid_part].split(':', 1)[0]}:bad stuff"
    source = f"a{{{';'.join(declarations)}}}"
    assert minify_css(source, _NEWLY) == source


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("a{top:5px;right:bad stuff;bottom:5px;left:5px}", id="inset"),
        pytest.param(
            "a{border-top-left-radius:5px;border-top-right-radius:bad stuff;"
            "border-bottom-right-radius:5px;border-bottom-left-radius:5px}",
            id="border-radius",
        ),
        pytest.param("a{outline-width:2px;outline-style:solid;outline-color:bad stuff}", id="outline"),
        pytest.param("a{outline-width:5%;outline-style:solid;outline-color:red}", id="outline-percentage"),
        pytest.param("a{outline-width:2px;outline-style:hidden;outline-color:red}", id="outline-hidden"),
        pytest.param("a{outline-width:2px;outline-style:solid;outline-color:#ggg}", id="outline-invalid-hex"),
        pytest.param("a{outline-width:garbage;outline-style:solid;outline-color:red}", id="outline-invalid-width"),
        pytest.param("a{outline-width:2px;outline-style:solid;outline-color:#12}", id="outline-short-hex"),
        pytest.param("a{align-content:center;justify-content:baseline}", id="justify-content-baseline"),
        pytest.param("a{align-self:center;justify-self:legacy}", id="justify-self-legacy"),
    ],
)
def test_minify_css_invalid_longhand_blocks_box_or_outline_shorthand(source: str) -> None:
    assert minify_css(source, _NEWLY) == source


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{row-gap:normal;column-gap:normal}", "a{gap:normal}", id="normal-gap"),
        pytest.param("a{row-gap:normal;column-gap:5px}", "a{gap:normal 5px}", id="mixed-gap"),
        pytest.param("a{align-items:center;justify-items:left}", "a{place-items:center left}", id="left-items"),
        pytest.param("a{align-items:center;justify-items:right}", "a{place-items:center right}", id="right-items"),
        pytest.param("a{align-items:center;justify-items:legacy}", "a{place-items:center legacy}", id="legacy-items"),
        pytest.param(
            "a{outline-width:thin;outline-style:solid;outline-color:red}",
            "a{outline:thin solid red}",
            id="thin-outline",
        ),
        pytest.param(
            "a{outline-width:2px;outline-style:solid;outline-color:currentcolor}",
            "a{outline:2px solid currentcolor}",
            id="currentcolor-outline",
        ),
        pytest.param(
            "a{outline-width:2px;outline-style:solid;outline-color:transparent}",
            "a{outline:2px solid #0000}",
            id="transparent-outline",
        ),
        pytest.param(
            "a{outline-width:2px;outline-style:solid;outline-color:#123}", "a{outline:2px solid #123}", id="hex3"
        ),
        pytest.param(
            "a{outline-width:2px;outline-style:solid;outline-color:#1234}", "a{outline:2px solid #1234}", id="hex4"
        ),
        pytest.param(
            "a{outline-width:2px;outline-style:solid;outline-color:#123456}", "a{outline:2px solid #123456}", id="hex6"
        ),
        pytest.param(
            "a{outline-width:2px;outline-style:solid;outline-color:#12345678}",
            "a{outline:2px solid #12345678}",
            id="hex8",
        ),
    ],
)
def test_minify_css_keeps_valid_shorthand_merges(source: str, expected: str) -> None:
    assert minify_css(source, _NEWLY) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "a{outline-width:0;outline-width:2px;outline-color:blue;outline-style:dashed}",
            "a{outline-width:0;outline-width:2px;outline-color:blue;outline-style:dashed}",
            id="outline-width",
        ),
        pytest.param(
            "a{outline-color:transparent;outline-color:blue;outline-style:dashed;outline-width:2px}",
            "a{outline-color:#0000;outline-color:blue;outline-style:dashed;outline-width:2px}",
            id="outline-color",
        ),
        pytest.param(
            "a{margin-top:1px;margin-top:2px;margin-right:3px;margin-bottom:4px;margin-left:5px}",
            "a{margin-top:1px;margin-top:2px;margin-right:3px;margin-bottom:4px;margin-left:5px}",
            id="margin",
        ),
        pytest.param(
            "a{flex-direction:row;flex-direction:column;flex-wrap:wrap}",
            "a{flex-direction:row;flex-direction:column;flex-wrap:wrap}",
            id="flex-flow",
        ),
        pytest.param(
            "a{flex-direction:row;flex-wrap:nowrap;flex-wrap:wrap}",
            "a{flex-direction:row;flex-wrap:nowrap;flex-wrap:wrap}",
            id="flex-wrap",
        ),
        pytest.param(
            "a{outline-width:1px;outline-style:solid;outline-color:red;outline-color:blue}",
            "a{outline-width:1px;outline-style:solid;outline-color:red;outline-color:blue}",
            id="outline-color-last",
        ),
        pytest.param(
            "a{outline-width:1px;outline-style:solid;outline-style:dashed;outline-color:red}",
            "a{outline-width:1px;outline-style:solid;outline-style:dashed;outline-color:red}",
            id="outline-style-middle",
        ),
        pytest.param(
            "a{outline-width:1px;outline-width:2px;outline-width:2px;outline-style:solid;outline-color:red}",
            "a{outline-width:1px;outline-width:2px;outline-style:solid;outline-color:red}",
            id="outline-duplicate-fallback",
        ),
        pytest.param(
            "a{color:red;color:blue;margin-top:1px;margin-right:2px;margin-bottom:3px;margin-left:4px}",
            "a{color:red;color:blue;margin:1px 2px 3px 4px}",
            id="margin-unrelated-fallback",
        ),
        pytest.param(
            "a{color:red;color:blue;flex-direction:row;flex-wrap:wrap}",
            "a{color:red;color:blue;flex-flow:row wrap}",
            id="flex-unrelated-fallback",
        ),
        pytest.param(
            "a{color:red;color:blue;outline-width:1px;outline-style:solid;outline-color:red}",
            "a{color:red;color:blue;outline:1px solid red}",
            id="outline-unrelated-fallback",
        ),
    ],
)
def test_minify_css_repeated_longhand_blocks_shorthand(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.fixture
def large_rule_prefix() -> str:
    return ";".join(f"--x{index}:v" for index in range(33))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "margin-top:1px;margin-right:2px;margin-bottom:3px;margin-left:4px",
            "margin:1px 2px 3px 4px",
            id="margin",
        ),
        pytest.param("flex-direction:row;flex-wrap:wrap", "flex-flow:row wrap", id="flex-flow"),
    ],
)
def test_minify_css_large_rule_merges_unique_longhands(source: str, expected: str, large_rule_prefix: str) -> None:
    assert minify_css(f"a{{{large_rule_prefix};{source}}}") == f"a{{{large_rule_prefix};{expected}}}"


def test_minify_css_large_rules_keep_outline_fallback(large_rule_prefix: str) -> None:
    source: Final[str] = (
        f"a{{{large_rule_prefix};outline-width:1px;outline-style:solid;outline-color:red}}"
        f"b{{{large_rule_prefix};outline-width:0;outline-width:2px;outline-style:dashed;outline-color:blue}}"
    )
    expected: Final[str] = (
        f"a{{{large_rule_prefix};outline:1px solid red}}"
        f"b{{{large_rule_prefix};outline-width:0;outline-width:2px;outline-style:dashed;outline-color:blue}}"
    )
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("shorthand", "longhand", "value"),
    [
        pytest.param("background", "background-color", "red", id="background"),
        pytest.param("font", "font-style", "italic", id="font"),
        pytest.param("border", "border-top-color", "red", id="border"),
        pytest.param("border-width", "border-top-width", "2px", id="border-width"),
        pytest.param("border-style", "border-top-style", "solid", id="border-style"),
        pytest.param("border-color", "border-top-color", "red", id="border-color"),
        pytest.param("border-top", "border-top-color", "red", id="border-top"),
        pytest.param("border-right", "border-right-color", "red", id="border-right"),
        pytest.param("border-bottom", "border-bottom-color", "red", id="border-bottom"),
        pytest.param("border-left", "border-left-color", "red", id="border-left"),
        pytest.param("margin", "margin-left", "5px", id="margin"),
        pytest.param("padding", "padding-left", "5px", id="padding"),
        pytest.param("column-rule", "column-rule-color", "red", id="column-rule"),
        pytest.param("animation", "animation-duration", "1s", id="animation"),
        pytest.param("columns", "column-width", "5px", id="columns"),
        pytest.param("flex", "flex-basis", "5px", id="flex"),
        pytest.param("flex-flow", "flex-direction", "row", id="flex-flow"),
        pytest.param("grid", "grid-template-columns", "1fr", id="grid"),
        pytest.param("grid-area", "grid-row-start", "2", id="grid-area"),
        pytest.param("grid-row", "grid-row-start", "2", id="grid-row"),
        pytest.param("grid-column", "grid-column-start", "2", id="grid-column"),
        pytest.param("grid-template", "grid-template-columns", "1fr", id="grid-template"),
        pytest.param("list-style", "list-style-position", "inside", id="list-style"),
        pytest.param("offset", "offset-distance", "5px", id="offset"),
        pytest.param("outline", "outline-color", "red", id="outline"),
        pytest.param("overflow", "overflow-x", "hidden", id="overflow"),
        pytest.param("place-content", "align-content", "center", id="place-content"),
        pytest.param("place-items", "align-items", "center", id="place-items"),
        pytest.param("place-self", "align-self", "center", id="place-self"),
        pytest.param("text-decoration", "text-decoration-color", "red", id="text-decoration"),
        pytest.param("transition", "transition-duration", "1s", id="transition"),
    ],
)
@pytest.mark.parametrize("prefix_length", [pytest.param(0, id="pairwise"), pytest.param(33, id="hash")])
def test_minify_css_invalid_shorthand_keeps_longhand(
    shorthand: str, longhand: str, value: str, prefix_length: int
) -> None:
    prefix = "".join(f"--x{index}:v;" for index in range(prefix_length))
    source = f"a{{{prefix}{longhand}:{value};{shorthand}:bad stuff}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("a{margin-right:1px;margin:2px;margin-top:3px;margin-bottom:4px;margin-left:5px}", id="box"),
        pytest.param("a{flex-direction:row;flex-flow:column wrap;flex-wrap:nowrap}", id="pair"),
        pytest.param("a{outline-width:1px;outline:2px solid red;outline-style:dashed;outline-color:blue}", id="triple"),
    ],
)
def test_minify_css_interleaved_shorthand_keeps_longhands(source: str) -> None:
    assert minify_css(source) == source


def test_minify_css_wide_keyword_shorthand_among_same_length_names() -> None:
    # Each rule fills its table with custom properties as long as the margin longhands, so under any hash key some
    # longhand lookup walks past a name of its own length.
    prefixes = [
        "".join(f"--{rule:02d}{index:0{width}d}:v;" for width in range(6, 10) for index in range(120))
        for rule in range(20)
    ]
    source = "".join(f"a{rule}{{{prefix}margin-top:1px;margin:inherit}}" for rule, prefix in enumerate(prefixes))
    assert minify_css(source) == "".join(f"a{rule}{{{prefix}margin:inherit}}" for rule, prefix in enumerate(prefixes))


def test_minify_css_interleaved_duplicate_shorthand_keeps_longhands() -> None:
    source = "a{margin-top:1px;margin:0;margin:0;margin-right:2px;margin-bottom:3px;margin-left:4px}"
    expected = "a{margin-top:1px;margin:0;margin-right:2px;margin-bottom:3px;margin-left:4px}"
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{color:#ffffff}", "a{color:#fff}", id="hex-shorten-6-to-3"),
        pytest.param("a{color:#AABBCC}", "a{color:#abc}", id="hex-lowercase-and-shorten"),
        pytest.param("a{color:#ff0000}", "a{color:red}", id="hex-to-shorter-name"),
        pytest.param("a{color:rgb(255,0,0)}", "a{color:red}", id="rgb-to-name"),
        pytest.param("a{color:rgba(0,0,0,0)}", "a{color:#0000}", id="rgba-zero-to-hex"),
        pytest.param("a{color:hsl(0,100%,50%)}", "a{color:red}", id="hsl-to-name"),
        pytest.param("a{color:WHITE}", "a{color:#fff}", id="name-to-shorter-hex"),
        pytest.param("a{color:rebeccapurple}", "a{color:#639}", id="rebeccapurple-to-hex"),
        pytest.param("a{color:lightslategray}", "a{color:#789}", id="lightslategray-to-hex"),
        pytest.param("a{color:lightslateblue}", "a{color:lightslateblue}", id="non-css-color-name-untouched"),
        pytest.param("a{margin:0px}", "a{margin:0}", id="drop-unit-on-zero-length"),
        pytest.param("a{opacity:0px}", "a{opacity:0px}", id="keep-invalid-opacity-length"),
        pytest.param("a{opacity:.7;opacity:0px}", "a{opacity:.7;opacity:0px}", id="keep-opacity-fallback"),
        pytest.param("a{scale:0px}", "a{scale:0px}", id="keep-invalid-scale-length"),
        pytest.param("a{order:0px}", "a{order:0px}", id="keep-invalid-order-length"),
        pytest.param("a{line-height:0px}", "a{line-height:0px}", id="keep-line-height-type"),
        pytest.param("a{border-image-width:0px}", "a{border-image-width:0px}", id="keep-image-width-type"),
        pytest.param("a{unknown:0px}", "a{unknown:0px}", id="keep-unknown-property-unit"),
        pytest.param("a{-webkit-opacity:0px}", "a{-webkit-opacity:0px}", id="keep-vendor-property-unit"),
        pytest.param("a{WIDTH:0px}", "a{width:0}", id="known-property-case-insensitive"),
        pytest.param("a{margin:0.500px}", "a{margin:.5px}", id="trim-number-zeros"),
        pytest.param("a{width:+5px}", "a{width:5px}", id="drop-leading-plus"),
        pytest.param("a{width:5000em}", "a{width:5e3em}", id="scientific-when-shorter"),
        pytest.param("a{z-index:1000}", "a{z-index:1000}", id="no-scientific-on-plain-int"),
        pytest.param("a{margin:1px 2px 1px 2px}", "a{margin:1px 2px}", id="collapse-mirrored-box"),
        pytest.param("a{padding:1% 2% 1%}", "a{padding:1% 2%}", id="collapse-percent-box"),
        pytest.param("a{margin:] [ ]}", "a{margin:][]}", id="box-keeps-closing-bracket"),
        pytest.param(
            "a{margin-top:1px;margin-right:2px;margin-bottom:3px;margin-left:4px}",
            "a{margin:1px 2px 3px 4px}",
            id="merge-longhands-to-shorthand",
        ),
        pytest.param(
            "a{outline-width:1px;outline-style:solid;outline-color:red}",
            "a{outline:1px solid red}",
            id="merge-outline",
        ),
        pytest.param(
            "a{outline-color:red;outline-style:solid;outline-width:1px}",
            "a{outline:1px solid red}",
            id="merge-outline-canonical-order",
        ),
        pytest.param(
            "a{outline-width:inherit;outline-style:inherit;outline-color:inherit}",
            "a{outline:inherit}",
            id="merge-outline-wide-keyword",
        ),
        pytest.param(
            "a{outline-width:inherit;outline-style:solid;outline-color:red}",
            "a{outline-width:inherit;outline-style:solid;outline-color:red}",
            id="no-merge-outline-mixed-wide",
        ),
        pytest.param(
            "a{outline-width:inherit;outline-style:initial;outline-color:unset}",
            "a{outline-width:inherit;outline-style:initial;outline-color:unset}",
            id="no-merge-outline-differing-wide",
        ),
        pytest.param(
            "a{outline-width:1px!important;outline-style:solid;outline-color:red}",
            "a{outline-width:1px!important;outline-style:solid;outline-color:red}",
            id="no-merge-outline-importance-mismatch",
        ),
        pytest.param(
            "a{outline-width:var(--w);outline-style:solid;outline-color:red}",
            "a{outline-width:var(--w);outline-style:solid;outline-color:red}",
            id="no-merge-outline-with-var",
        ),
        pytest.param(
            "a{outline-width:1px;outline-style:solid}",
            "a{outline-width:1px;outline-style:solid}",
            id="no-merge-outline-missing-color",
        ),
        pytest.param(
            "a{outline-style:solid;outline-color:red}",
            "a{outline-style:solid;outline-color:red}",
            id="no-merge-outline-missing-width",
        ),
        pytest.param(
            "a{outline-width:1px;outline-color:red}",
            "a{outline-width:1px;outline-color:red}",
            id="no-merge-outline-missing-style",
        ),
        pytest.param(
            "a{border-top-left-radius:1px;border-top-right-radius:1px;border-bottom-right-radius:1px;"
            "border-bottom-left-radius:1px}",
            "a{border-radius:1px}",
            id="merge-border-radius-collapsed",
        ),
        pytest.param(
            "a{border-top-left-radius:1px;border-top-right-radius:2px;border-bottom-right-radius:3px;"
            "border-bottom-left-radius:4px}",
            "a{border-radius:1px 2px 3px 4px}",
            id="merge-border-radius-four-values",
        ),
        pytest.param(
            "a{border-top-left-radius:calc(100% - 1px);border-top-right-radius:calc(100% - 1px);"
            "border-bottom-right-radius:calc(100% - 1px);border-bottom-left-radius:calc(100% - 1px)}",
            "a{border-top-left-radius:calc(100% - 1px);border-top-right-radius:calc(100% - 1px);"
            "border-bottom-right-radius:calc(100% - 1px);border-bottom-left-radius:calc(100% - 1px)}",
            id="keep-unvalidated-border-radius-calc-corner",
        ),
        pytest.param(
            "a{border-top-left-radius:1px 2px;border-top-right-radius:1px 2px;border-bottom-right-radius:1px 2px;"
            "border-bottom-left-radius:1px 2px}",
            "a{border-top-left-radius:1px 2px;border-top-right-radius:1px 2px;border-bottom-right-radius:1px 2px;"
            "border-bottom-left-radius:1px 2px}",
            id="no-merge-elliptical-border-radius",
        ),
        pytest.param(
            "a{border-top-left-radius:1px;border-top-right-radius:1px;border-bottom-right-radius:1px;"
            "border-bottom-left-radius:1px;border-start-start-radius:9px}",
            "a{border-top-left-radius:1px;border-top-right-radius:1px;border-bottom-right-radius:1px;"
            "border-bottom-left-radius:1px;border-start-start-radius:9px}",
            id="no-merge-border-radius-with-logical-corner",
        ),
        pytest.param("a{color:red;color:red}", "a{color:red}", id="dedup-identical-collapses"),
        pytest.param("a{width:calc(1px + 2px)}", "a{width:3px}", id="calc-add"),
        pytest.param("a{width:calc(10px / 2)}", "a{width:5px}", id="calc-divide"),
        pytest.param("a{width:calc(100% / 3)}", "a{width:calc(100% / 3)}", id="calc-non-terminating-kept"),
        pytest.param("a{width:calc(1px + 1px + 1px)}", "a{width:3px}", id="calc-chain"),
        pytest.param("a{h:calc(1px -/**/ 1px)}", "a{h:calc(0px)}", id="calc-comment-after-operator"),
        pytest.param("a{h:calc(1px/**/ - 1px)}", "a{h:calc(0px)}", id="calc-comment-before-operator"),
        pytest.param("a{transform:translate(1px,0)}", "a{transform:translate(1px)}", id="transform-drop-zero-arg"),
        pytest.param(r"a{transform:translate(\,0)}", r"a{transform:translate(\,0)}", id="escaped-transform-comma"),
        pytest.param("a{transform:scale(2,2)}", "a{transform:scale(2)}", id="transform-collapse-equal-args"),
        pytest.param('a{transform:scale("m,"m)}', 'a{transform:scale("m,"m)}', id="transform-comma-in-string"),
        pytest.param("a{transform:scale(k',k')}", "a{transform:scale(k',k')}", id="transform-comma-in-string-end"),
        pytest.param(
            "a{transform:scale(calc(2+/*),*/3),calc(2+/*),*/3))}",
            "a{transform:scale(calc(2+/*),*/3))}",
            id="transform-comma-in-comment",
        ),
        pytest.param("a{transform:scale([k,[k", "a{transform:scale([k,[k]])}", id="transform-comma-in-block"),
        pytest.param(
            'a{transform:translate(var(--k,"("),0)}',
            'a{transform:translate(var(--k,"("))}',
            id="transform-drop-zero-arg-after-string",
        ),
        pytest.param("a{transform:scale(3,4,5)}", "a{transform:scale(3,4,5)}", id="transform-three-args-kept"),
        pytest.param(
            "a{transform:translate3d(0,0,1px)scale3d(1,1,.5)rotate3d(1,0,0,1deg)rotate3d(0,1,0,2deg)rotate3d(0,0,1,3deg)}",
            "a{transform:translateZ(1px)scaleZ(.5)rotateX(1deg)rotateY(2deg)rotateZ(3deg)}",
            id="transform-3d-single-axis",
        ),
        pytest.param(
            "a{transform:translate3d(1px,0,0)scale3d(2,1,1)rotate3d(1,1,0,1deg)rotate3d(0,0,0,1deg)}",
            "a{transform:translate3d(1px,0,0)scale3d(2,1,1)rotate3d(1,1,0,1deg)rotate3d(0,0,0,1deg)}",
            id="transform-3d-other-axis-kept",
        ),
        pytest.param(
            "a{transform:rotate3d(0,0,2,5deg)rotate3d(1,0,0,1deg,2)translate3d(0,0)scale3d(1,1)rotate3d(1,0,0)}",
            "a{transform:rotate3d(0,0,2,5deg)rotate3d(1,0,0,1deg,2)translate3d(0,0)scale3d(1,1)rotate3d(1,0,0)}",
            id="transform-3d-wrong-shape-kept",
        ),
        pytest.param(
            "a{transform:rotate3d(10,0,0,1deg)rotate3d(1,10,0,1deg)rotate3d(1,0,10,1deg)matrix3d(1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1)}",
            "a{transform:rotate3d(10,0,0,1deg)rotate3d(1,10,0,1deg)rotate3d(1,0,10,1deg)matrix3d(1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1)}",
            id="transform-3d-long-argument-kept",
        ),
        pytest.param(
            "a{transform:translate3d(0,1px,0)scale3d(1,2,1)rotate3d(2,1,1,1deg)rotate3d(1,2,1,1deg)rotate3d(1,1,2,1deg)}",
            "a{transform:translate3d(0,1px,0)scale3d(1,2,1)rotate3d(2,1,1,1deg)rotate3d(1,2,1,1deg)rotate3d(1,1,2,1deg)}",
            id="transform-3d-not-unit-axis-kept",
        ),
        pytest.param("a{transform:f(1,2,3,4)}", "a{transform:f(1,2,3,4)}", id="transform-four-args-other-name"),
        pytest.param(
            "a{transform:abcdefghi3d(0,0,1)abcde3d(1,1,2)abcdefg3d(1,0,0,1deg)abcdefg3d(1,0,0,1deg)}",
            "a{transform:abcdefghi3d(0,0,1)abcde3d(1,1,2)abcdefg3d(1,0,0,1deg)abcdefg3d(1,0,0,1deg)}",
            id="transform-3d-lookalike-name",
        ),
        pytest.param(
            "a{transform:abcdef3d(1,0,0,1deg)}", "a{transform:abcdef3d(1,0,0,1deg)}", id="transform-3d-not-rotate"
        ),
        pytest.param(
            "a{-webkit-transform:translate3d(0,0,f(a,b));TRANSFORM:SCALE3D(1,1,2)}",
            "a{-webkit-transform:translateZ(f(a,b));transform:scaleZ(2)}",
            id="transform-3d-prefixed-and-upper",
        ),
        pytest.param(
            "a{transform-origin:translate3d(0,0,0);--t:translate3d(0,0,0);-x:translate3d(0,0,0)}",
            "a{transform-origin:translate3d(0,0,0);--t:translate3d(0,0,0);-x:translate3d(0,0,0)}",
            id="transform-3d-other-property-kept",
        ),
        pytest.param(
            "a{xtransform:scale3d(1,1,2);-transform:scale3d(1,1,2);-a-btransform:scale3d(1,1,2);-abtransform:scale3d(1,1,2);"
            "-x-transform:scale3d(1,1,2)}",
            "a{xtransform:scale3d(1,1,2);-transform:scale3d(1,1,2);-a-btransform:scale3d(1,1,2);-abtransform:scale3d(1,1,2);"
            "-x-transform:scaleZ(2)}",
            id="transform-3d-prefix-shape",
        ),
        pytest.param("a{transform:translate3d(0,0,0", "a{transform:translateZ(0)}", id="transform-3d-unclosed"),
        pytest.param(
            "a{transition:opacity 150ms,transform 2000ms 1.5ms;animation:x 1e4ms,y 3e5MS}",
            "a{transition:opacity .15s,transform 2s 1.5ms;animation:x 10s,y 300s}",
            id="milliseconds-as-seconds",
        ),
        pytest.param(
            "a{b:0ms;c:-50ms;d:-1000ms;e:1e-5ms;f:.0005ms;g:1e400ms;h:123456789012345ms;i:1234567890123456ms}",
            "a{b:0s;c:-50ms;d:-1s;e:1e-5ms;f:5e-4ms;g:1e400ms;h:123456789012345ms;i:1234567890123456ms}",
            id="milliseconds-kept-when-inexact-or-longer",
        ),
        pytest.param("a{width:f(g(h([x])))}", "a{width:f(g(h([x])))}", id="nested-function-with-block"),
        pytest.param("a{width:f(g(h(x", "a{width:f(g(h(x)))}", id="nested-function-unclosed"),
        pytest.param("a{width:f(g(h(i(j([x])))))}", "a{width:f(g(h(i(j([x])))))}", id="deep-function-with-block"),
        pytest.param("a{width:f(g(h(i(j({x})))))}", "a{width:f(g(h(i(j({x})))))}", id="deep-function-with-brace"),
        pytest.param("a{width:f(g(h(i(j(x", "a{width:f(g(h(i(j(x)))))}", id="deep-function-unclosed"),
        pytest.param("a{b:abcdef3x(1)}", "a{b:abcdef3x(1)}", id="function-name-like-3d"),
        pytest.param("a{width:f(g(x),h(y),[z])}", "a{width:f(g(x),h(y),[z])}", id="nested-functions-then-block"),
        pytest.param("a{transform:scale({k},{k})}", "a{transform:scale({k})}", id="transform-equal-brace-args"),
        pytest.param("a{transform:scale([k])}", "a{transform:scale([k])}", id="transform-block-one-arg"),
        pytest.param("a{transform:scale([k],2,2)}", "a{transform:scale([k],2,2)}", id="transform-block-three-args"),
        pytest.param(
            'a{b:scale("m,"m);c:"}"}d{e:"n"}',
            'a{b:scale("m,"m);c:"}"}d{e:"n"}',
            id="transform-comma-in-string-keeps-later-string",
        ),
        pytest.param(
            "a{background:#ffffff url(x.png) no-repeat}",
            "a{background:#fff url(x.png)no-repeat}",
            id="background-shorthand",
        ),
        pytest.param("a{--custom:  1px  }", "a{--custom:1px}", id="custom-property-trimmed-not-rewritten"),
        pytest.param("a{color:red!important}", "a{color:red!important}", id="important-kept"),
        pytest.param("/* drop me */a{color:red}", "a{color:red}", id="strip-normal-comment"),
        pytest.param("/*! keep me */a{color:red}", "/*! keep me */a{color:red}", id="keep-bang-comment"),
        pytest.param(".x{color:red}.y{color:red}", ".x,.y{color:red}", id="merge-identical-bodies-to-selector-list"),
        pytest.param("a{color:red}a{background:blue}", "a{color:red;background:blue}", id="merge-same-selector-bodies"),
        pytest.param(
            "a{color:red}b{margin:0}a{font-size:2px}",
            "a{color:red;font-size:2px}b{margin:0}",
            id="merge-nonadjacent-same-selector",
        ),
        pytest.param(
            "a{color:red}c{margin:0}b{color:red}",
            "a,b{color:red}c{margin:0}",
            id="merge-nonadjacent-identical-body",
        ),
        pytest.param("a{color:red}a{margin:0}a{padding:0}", "a{color:red;margin:0;padding:0}", id="merge-triple-run"),
        pytest.param(
            "a{color:red}b{background:url(x)}a{font-size:2px}",
            "a{color:red;font-size:2px}b{background:url(x)}",
            id="merge-nonadjacent-past-url-value",
        ),
        pytest.param(
            "a{color:red}b{margin:0;padding:0}a{font-size:2px}",
            "a{color:red;font-size:2px}b{margin:0;padding:0}",
            id="merge-nonadjacent-past-multi-declaration",
        ),
        pytest.param(
            ".a{color:red}.b{color:blue}.a{color:green}",
            ".a{color:red}.b{color:blue}.a{color:green}",
            id="no-merge-conflicting-property",
        ),
        pytest.param(
            ".a{color:red}.b{margin:0}.a{margin-top:1px}",
            ".a{color:red}.b{margin:0}.a{margin-top:1px}",
            id="no-merge-shorthand-blocks-longhand",
        ),
        pytest.param(
            ".a{color:red}.b{margin-top:0}.a{margin:1px}",
            ".a{color:red}.b{margin-top:0}.a{margin:1px}",
            id="no-merge-longhand-blocks-shorthand",
        ),
        pytest.param(
            ".a{margin:0}.b{margin-top:1px}.a{margin:2px}",
            ".a{margin:0}.b{margin-top:1px}.a{margin:2px}",
            id="no-merge-shorthand-vs-longhand-blocks",
        ),
        pytest.param(
            ".a{color:red}.b{all:unset}.a{font-size:2px}",
            ".a{color:red}.b{all:unset}.a{font-size:2px}",
            id="no-merge-across-all",
        ),
        pytest.param(
            '.a{color:red}.x{content:"a;b"}.a{font-size:2px}',
            '.a{color:red}.x{content:"a;b"}.a{font-size:2px}',
            id="no-merge-across-double-quoted-body",
        ),
        pytest.param(
            ".a{color:red}.x{content:'a;b'}.a{font-size:2px}",
            ".a{color:red}.x{content:'a;b'}.a{font-size:2px}",
            id="no-merge-across-single-quoted-body",
        ),
        pytest.param(
            ".a{color:red}.b{c:d;& e{f:g}}.a{margin:0}",
            ".a{color:red}.b{c:d;& e{f:g}}.a{margin:0}",
            id="no-merge-across-nested-rule",
        ),
        pytest.param(
            '.a{color:red}.b{margin:0}.a{content:"x;y"}',
            '.a{color:red}.b{margin:0}.a{content:"x;y"}',
            id="no-merge-when-moved-body-is-opaque",
        ),
        pytest.param("a{color:red}/*!x*/a{margin:0}", "a{color:red;margin:0}/*!x*/", id="merge-across-bang-comment"),
        pytest.param(
            "/*!k*/".join(f".a{index}{{color:red}}" for index in range(3)),
            ".a0,.a1,.a2{color:red}/*!k*//*!k*/",
            id="merge-run-across-bang-comments",
        ),
        pytest.param(
            ".a{color:red}/*!x*/.b{color:blue}/*!y*/.c{color:red}",
            ".a{color:red}/*!x*/.b{color:blue}/*!y*/.c{color:red}",
            id="bang-comment-keeps-cascade-barrier",
        ),
        pytest.param(
            "@media screen and (min-width:100px){a{color:red}}",
            "@media screen and (min-width:100px){a{color:red}}",
            id="at-media-block",
        ),
        pytest.param("@media screen{}", "", id="drop-empty-media"),
        pytest.param("@supports (x:y){}", "", id="drop-empty-supports"),
        pytest.param("@container x{}", "", id="drop-empty-container"),
        pytest.param("a{}@media print{b{}}", "", id="drop-media-emptied-by-nested"),
        pytest.param("@media screen{a{color:red}}", "@media screen{a{color:red}}", id="keep-non-empty-media"),
        pytest.param("@layer x{}", "@layer x{}", id="keep-empty-layer"),
        pytest.param("@keyframes x{}", "@keyframes x{}", id="keep-empty-keyframes"),
        pytest.param('@import "x"', '@import"x";', id="keep-import-statement"),
        pytest.param("{--x:\n}", "", id="selector-less-custom-property"),
        pytest.param("{color:red}", "", id="selector-less-declaration"),
        pytest.param("  \t {color:red}", "", id="whitespace-only-selector"),
        pytest.param("{}", "", id="selector-less-empty-body"),
    ],
)
def test_minify_css(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("p {font-family: #f00}", "p{font-family:#f00}", id="font-family"),
        pytest.param("p {font-family: #ff0000}", "p{font-family:#ff0000}", id="long-font-family-hash"),
        pytest.param("p {opacity: #f00}", "p{opacity:#f00}", id="non-color-property"),
        pytest.param("p {unknown: #F00}", "p{unknown:#F00}", id="unknown-property-case"),
        pytest.param("p {background: #ff0000}", "p{background:red}", id="background-color"),
        pytest.param("p {border: #ff0000}", "p{border:red}", id="border-color"),
    ],
)
def test_minify_css_hash_color_context(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{color:#ff000000}", "a{color:#f000}", id="transparent-red"),
        pytest.param("a{color:#11223300}", "a{color:#1230}", id="four-digit-hex"),
        pytest.param("a{color:#12345600}", "a{color:#12345600}", id="eight-digit-hex"),
        pytest.param("a{color:#AABBCC00}", "a{color:#abc0}", id="uppercase-hex"),
        pytest.param("a{color:#00000000}", "a{color:#0000}", id="transparent-black"),
        pytest.param("a{color:#ff0000ff}", "a{color:red}", id="opaque-alpha"),
        pytest.param("a{color:#ff0000f0}", "a{color:#ff0000f0}", id="nonopaque-alpha"),
        pytest.param("a{background:#ff000000 url(x)}", "a{background:#f000 url(x)}", id="background"),
        pytest.param("a{border-color:#ff000000}", "a{border-color:#f000}", id="border"),
        pytest.param("a{outline-color:#ff000000}", "a{outline-color:#f000}", id="outline"),
        pytest.param("a{box-shadow:0 0 #ff000000}", "a{box-shadow:0 0 #f000}", id="shadow"),
        pytest.param("a{font-family:#ff000000}", "a{font-family:#ff000000}", id="non-color-hash"),
    ],
)
def test_minify_css_transparent_hex_keeps_rgb(source: str, expected: str) -> None:
    result: Final[str] = minify_css(source)
    assert (result, minify_css(result)) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("p{color:#0000\\5c}q{x:y}", "p{color:#0000\\\\}q{x:y}", id="escaped-backslash-keeps-brace"),
        pytest.param("p{color:#FF\\\\DD}", "p{color:#FF\\\\DD}", id="escaped-backslash-pair"),
        pytest.param("p{color:#AABBCC\\5c}q{x:y}", "p{color:#AABBCC\\\\}q{x:y}", id="escaped-six-digit-keeps-case"),
        pytest.param("p{color:#ff00\\5c}q{x:y}", "p{color:#ff00\\\\}q{x:y}", id="escaped-four-digit"),
        pytest.param("p{color:#FF\\41}q{x:y}", "p{color:#ffa}q{x:y}", id="decoded-escape-still-shortens"),
    ],
)
def test_minify_css_hash_with_escape_keeps_spelling(source: str, expected: str) -> None:
    result: Final[str] = minify_css(source)
    assert (result, minify_css(result)) == (expected, expected)


@pytest.mark.parametrize("seed", range(400))
def test_minify_css_hash_with_escape_keeps_value(seed: int) -> None:
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    hash_escapes: Final[tuple[str, ...]] = ("\\5c", "\\\\", "\\41", "\\66 ", "\\}", "\\ ")
    pairs = "".join(rng.choice(["0", "f", "A", *hash_escapes]) * 2 for _ in range(rng.randint(1, 4)))
    source = f"p{{color:#{pairs}{rng.choice(hash_escapes)}}}q{{x:y}}"
    result: Final[str] = minify_css(source)
    assert minify_css(result) == result
    assert result.endswith("q{x:y}")
    ((_, source_value),) = _hash_tokens(source)
    for representation, value in _hash_tokens(result):
        if "\\" in representation:
            assert value.lower() == source_value.lower()


def _hash_tokens(css: str) -> list[tuple[str, str]]:
    parser: Final[ModuleType] = pytest.importorskip("tinycss2")
    rule = next(node for node in parser.parse_stylesheet(css) if node.type == "qualified-rule")
    declaration = next(node for node in parser.parse_declaration_list(rule.content) if node.type == "declaration")
    return [(parser.serialize([token]), token.value) for token in declaration.value if token.type == "hash"]


def test_minify_css_large_dedup_remains_a_fixpoint() -> None:
    source: Final[str] = (
        f"a{{x:0;{''.join(f'p{index}:0;' for index in range(15))}x:1;x:0;"
        f"{''.join(f'p{index}:0;' for index in range(15))}}}"
    )
    result: Final[str] = minify_css(source)
    assert result == minify_css(result)
    assert result.count("x:0") == 1


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("sub{d:.}sub{d:.}sub{{}}", "sub{d:.;{}}", id="nested-after-duplicate"),
        pytest.param(f"{'sub{d:.}' * 257}sub{{{{}}}}", "sub{d:.;{}}", id="nested-after-long-run"),
        pytest.param(f"{'sub{d:.}' * 257}sub{{e:.}}", "sub{d:.;e:.}", id="declaration-after-long-run"),
        pytest.param("r{a:1;b:0}.r{a:1}.r{b:0}", "r,.r{a:1;b:0}", id="merged-body-matches-rule-before"),
        pytest.param("r,.r{a:1}r{a:1;b:0}.r{a:1}.r{b:0}", "r,.r{a:1;b:0}", id="merges-chain-back"),
        pytest.param("c{x:1;y:1}a{x:1}b{z:1}a{y:1}a{w:1}", "c,a{x:1;y:1}b{z:1}a{w:1}", id="skips-rule-merged-away"),
    ],
)
def test_minify_css_merges_after_dedup(source: str, expected: str) -> None:
    result = minify_css(source)
    assert (result, minify_css(result)) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{color:rgb(19.999% 0% 0% / .5)}", "a{color:rgb(19.999% 0% 0%/.5)}", id="fractional"),
        pytest.param("a{color:rgb(20.01% 0% 0% / .5)}", "a{color:rgb(20.01% 0% 0%/.5)}", id="above-step"),
        pytest.param("a{color:rgb(20% 0% 0% / .5)}", "a{color:rgb(51 0 0/.5)}", id="exact-step"),
        pytest.param("a{color:rgb(1e20% 0% 0% / .5)}", "a{color:rgb(255 0 0/.5)}", id="large-channel"),
        pytest.param("a{color:rgb(-1e20% 0% 0% / .5)}", "a{color:rgb(0 0 0/.5)}", id="negative-channel"),
        pytest.param("a{color:rgba(19.999%,0%,0%,.5)}", "a{color:rgb(19.999%,0%,0%,.5)}", id="legacy"),
        pytest.param(
            "a{color:color-mix(in srgb, rgb(19.999% 0% 0% / .5) 99%, white)}",
            "a{color:color-mix(in srgb,rgb(19.999% 0% 0%/.5) 99%,white)}",
            id="nested-color-mix",
        ),
    ],
)
def test_minify_css_translucent_rgb_percentage_preserves_precision(source: str, expected: str) -> None:
    result: Final[str] = minify_css(source)
    assert (result, minify_css(result)) == (expected, expected)


_COLOR_HASH_PROPERTIES: Final[list[str]] = [
    "accent-color",
    "background",
    "background-color",
    "border",
    "border-color",
    "border-top-color",
    "border-right-color",
    "border-bottom-color",
    "border-left-color",
    "border-top",
    "border-right",
    "border-bottom",
    "border-left",
    "border-block",
    "border-inline",
    "border-block-start",
    "border-block-end",
    "border-inline-start",
    "border-inline-end",
    "box-shadow",
    "color",
    "caret-color",
    "column-rule-color",
    "column-rule",
    "fill",
    "flood-color",
    "lighting-color",
    "outline-color",
    "outline",
    "stroke",
    "stop-color",
    "scrollbar-color",
    "text-decoration-color",
    "text-emphasis-color",
    "text-decoration",
    "text-emphasis",
    "text-shadow",
]


@pytest.mark.parametrize("property_name", _COLOR_HASH_PROPERTIES)
def test_minify_css_color_property_hash(property_name: str) -> None:
    assert minify_css(f"p{{{property_name}:#ff0000}}") == f"p{{{property_name}:red}}"


@pytest.mark.parametrize("property_name", _COLOR_HASH_PROPERTIES)
def test_minify_css_same_length_property_keeps_hex(property_name: str) -> None:
    name = f"{property_name[:-1]}x"
    assert minify_css(f"p{{{name}:#ff0000}}") == f"p{{{name}:#ff0000}}"


@pytest.mark.parametrize("count", [pytest.param(40, id="stack"), pytest.param(300, id="heap")])
def test_minify_css_many_unique_rules(count: int) -> None:
    source = "".join(f".c{index}{{--p{index}:{index + 1}px}}" for index in range(count))
    assert minify_css(source) == source


def test_minify_css_many_rules_merge_same_selector() -> None:
    middle = "".join(f"c{index}{{--p{index}:{index + 1}px}}" for index in range(40))
    assert minify_css(f"target{{color:red}}{middle}target{{background:blue}}") == (
        f"target{{color:red;background:blue}}{middle}"
    )


def test_minify_css_many_rules_merge_same_body() -> None:
    middle = "".join(f"c{index}{{--p{index}:{index + 1}px}}" for index in range(40))
    assert minify_css(f"first{{color:red}}{middle}last{{color:red}}") == f"first,last{{color:red}}{middle}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{color:red}a{color:red}", "a{color:red}", id="identical-body"),
        pytest.param("a{b{c:d}}a{b{c:d}}", "a{b{c:d};b{c:d}}", id="nested-block-keeps-both"),
        pytest.param("a{x:1;b{y:2}}a{x:1;b{y:2}}", "a{x:1;b{y:2};x:1;b{y:2}}", id="nested-block-after-declaration"),
        pytest.param("a{@apply b}a{@apply b}", "a{@apply b;@apply b}", id="apply-kept-twice"),
        pytest.param(
            "a{color:red;@apply b}a{color:red;@apply b}",
            "a{color:red;@apply b;color:red;@apply b}",
            id="apply-after-declaration",
        ),
        pytest.param("a{@layer x;}a{@layer x;}", "a{@layer x;@layer x}", id="layer-statement-kept-twice"),
        pytest.param("a{@foo;}a{@foo;}", "a{@foo;@foo}", id="unknown-statement-kept-twice"),
        pytest.param(
            "a{@media print;}a{@media print;}", "a{@media print;@media print}", id="media-statement-kept-twice"
        ),
        pytest.param("a{@include m}a{@include m}", "a{@include m;@include m}", id="include-kept-twice"),
        pytest.param("a{@extend .b}a{@extend .b}", "a{@extend .b;@extend .b}", id="extend-kept-twice"),
        pytest.param(
            "a{@apply b}b{color:red}a{@apply b}", "a{@apply b;@apply b}b{color:red}", id="rule-between-kept-twice"
        ),
    ],
)
def test_minify_css_same_selector_identical_bodies(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "@media print{.a{x:y}}.b{c:d}@media print{.a{x:y}}", ".b{c:d}@media print{.a{x:y}}", id="media-block"
        ),
        pytest.param(
            "@supports (display:grid){.a{x:y}}.b{c:d}@supports (display:grid){.a{x:y}}",
            ".b{c:d}@supports(display:grid){.a{x:y}}",
            id="supports-block",
        ),
        pytest.param(
            "@media a{@media b{.a{x:y}}.b{c:d}@media b{.a{x:y}}}",
            "@media a{.b{c:d}@media b{.a{x:y}}}",
            id="inside-media",
        ),
        pytest.param(
            ".a{x:y}@media print{.c{z:1}}.a{w:v}@media print{.c{z:1}}",
            ".a{x:y;w:v}@media print{.c{z:1}}",
            id="declarations-around-dropped-block-merge",
        ),
        pytest.param(
            ".a{x:y}@media print{.c{z:1}}.b{x:y}.d{x:y}@media print{.c{z:1}}",
            ".a,.b,.d{x:y}@media print{.c{z:1}}",
            id="selectors-around-dropped-block-merge",
        ),
        pytest.param(".a{color:red}.b{color:blue}.a{color:red}", ".a{color:red}.b{color:blue}.a{color:red}", id="rule"),
        pytest.param(
            "@media print{.a{x:y}}.b{c:d}@media print{.a{x:z}}",
            "@media print{.a{x:y}}.b{c:d}@media print{.a{x:z}}",
            id="different-block",
        ),
        pytest.param(
            "@media print{.a{x:y/*!k*/}}.b{c:d}@media print{.a{x:y/*!k*/}}",
            "@media print{.a{x:y}/*!k*/}.b{c:d}@media print{.a{x:y}/*!k*/}",
            id="bang-comment-kept",
        ),
        pytest.param(
            "@media print{@layer l{.a{x:y}}}.b{c:d}@media print{@layer l{.a{x:y}}}",
            "@media print{@layer l{.a{x:y}}}.b{c:d}@media print{@layer l{.a{x:y}}}",
            id="layer-kept",
        ),
        pytest.param(
            "@media print{@font-face{font-family:f}}.b{c:d}@media print{@font-face{font-family:f}}",
            "@media print{@font-face{font-family:f}}.b{c:d}@media print{@font-face{font-family:f}}",
            id="font-face-in-media-kept",
        ),
        pytest.param(
            "@mediafoo x{.a{x:y}}.b{c:d}@mediafoo x{.a{x:y}}",
            "@mediafoo x{.a{x:y}}.b{c:d}@mediafoo x{.a{x:y}}",
            id="unknown-at-rule-kept",
        ),
        pytest.param(
            "@media print;@media a{x{y:z}}b{c:d}@media a{x{y:z}}",
            "@media print;b{c:d}@media a{x{y:z}}",
            id="statement-kept",
        ),
        pytest.param("@page{}a{b:c}@page{}", "@page{}a{b:c}@page{}", id="short-block-kept"),
        pytest.param(
            '@media p{a{b:"/x/*y@layerz@font-facez"}}d{e:f}@media p{a{b:"/x/*y@layerz@font-facez"}}',
            'd{e:f}@media p{a{b:"/x/*y@layerz@font-facez"}}',
            id="lookalike-text-dropped",
        ),
        pytest.param(
            "@keyframes k{0%{a:b}50%{c:d}0%{a:b}}", "@keyframes k{0%{a:b}50%{c:d}0%{a:b}}", id="keyframe-kept"
        ),
        pytest.param(
            "@media p{a{b:c}}x{y:z}@media p{a{b:c}}foo",
            "@media p{a{b:c}}x{y:z}@media p{a{b:c}}foo",
            id="stray-list-kept",
        ),
        pytest.param(
            "@media p{a{b:c}}x{y:z}@media p{a{b:c}};}",
            "x{y:z}@media p{a{b:c}}",
            id="trailing-empty-recovery-delimiters",
        ),
    ],
)
def test_minify_css_drops_block_repeated_later(source: str, expected: str) -> None:
    # the later identical block re-applies every declaration under the same condition after the earlier one, so the
    # earlier copy never wins
    assert minify_css(source) == expected


def test_minify_css_drops_block_repeated_among_many() -> None:
    blocks = "".join(f"@media m{index}{{a{{b:c}}}}d{index}{{e:f}}" for index in range(100))
    assert minify_css(f"@media m7{{a{{b:c}}}}{blocks}") == minify_css(blocks)


def test_minify_css_many_rules_keep_blocked_merge() -> None:
    middle = "".join(f".c{index}{{--p{index}:{index + 1}px}}" for index in range(40))
    source = f".target{{color:red}}{middle}.block{{color:blue}}.target{{color:green}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("outer", "first", "inner", "middle", "last"),
    [
        pytest.param("border", "1px solid red", side, "2px solid blue", "3px dashed green", id=f"border-{side}")
        for side in ("border-top", "border-right", "border-bottom", "border-left")
    ]
    + [
        pytest.param(outer, first, side, "2px solid blue", last, id=f"{outer}-{side}")
        for outer, first, last in (
            ("border-width", "1px", "3px"),
            ("border-style", "solid", "dashed"),
            ("border-color", "red", "green"),
        )
        for side in ("border-top", "border-right", "border-bottom", "border-left")
    ]
    + [
        pytest.param("grid", "auto/auto", "grid-template", "1px/1px", "none", id="grid-template"),
        pytest.param("grid-area", "1/1/2/2", "grid-row", "2/3", "3/3/4/4", id="grid-row"),
        pytest.param("grid-area", "1/1/2/2", "grid-column", "2/3", "3/3/4/4", id="grid-column"),
        pytest.param("background", "red 10px 20px", "background-position-x", "30px", "blue 40px 50px"),
        pytest.param("border", "1px solid red", "border-image-source", "url(a)", "3px solid green"),
        pytest.param("font", "italic 12px Arial", "font-variant-caps", "small-caps", "16px Arial"),
        pytest.param("text-decoration", "underline red", "text-decoration-style", "dotted", "underline blue"),
        pytest.param("animation", "foo 1s", "animation-timeline", "scroll()", "foo 2s"),
        pytest.param("transition", "opacity 1s", "transition-behavior", "allow-discrete", "opacity 2s"),
        pytest.param("border-radius", "1px", "border-top-left-radius", "2px", "3px"),
        pytest.param("background-position", "10px 20px", "background-position-x", "30px", "40px 50px"),
    ],
)
def test_minify_css_keeps_overlapping_shorthands(outer: str, first: str, inner: str, middle: str, last: str) -> None:
    source = f".a{{{outer}:{first}}}.b{{{inner}:{middle}}}.a{{{outer}:{last}}}"
    assert minify_css(source) == source


def test_minify_css_many_rules_keep_overlapping_shorthands() -> None:
    middle = "".join(f".c{index}{{--p{index}:{index}}}" for index in range(32))
    source = f".a{{border-width:1px}}{middle}.b{{border-top:2px solid blue}}.a{{border-width:3px}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("first", "middle", "last", "expected"),
    [
        pytest.param("a", "b", "a", "a{x:1;y:2}b{z:3}", id="distinct-type"),
        pytest.param("a.foo", "b.bar", "a.foo", "a.foo{x:1;y:2}b.bar{z:3}", id="qualified-type"),
        pytest.param("a,b", "c", "a,b", "a,b{x:1;y:2}c{z:3}", id="selector-list"),
        pytest.param("a", "A", "a", "a{x:1}A{z:3}a{y:2}", id="ascii-case"),
        pytest.param("a", ".b", "a", "a{x:1}.b{z:3}a{y:2}", id="untyped-selector"),
        pytest.param("a", "b:hover", "a", "a{x:1}b:hover{z:3}a{y:2}", id="pseudo-selector"),
        pytest.param("a", "b c", "a", "a{x:1}b c{z:3}a{y:2}", id="compound-selector"),
        pytest.param("a", "b[a]", "a", "a{x:1;y:2}b[a]{z:3}", id="attribute-presence"),
        pytest.param("a", "B2", "a", "a{x:1;y:2}B2{z:3}", id="uppercase-and-digit-type"),
        pytest.param("a", "b-x", "a", "a{x:1;y:2}b-x{z:3}", id="hyphenated-type"),
        pytest.param("a", "b_x", "a", "a{x:1;y:2}b_x{z:3}", id="underscored-type"),
        pytest.param("a", "b[a2]", "a", "a{x:1;y:2}b[a2]{z:3}", id="digit-in-attribute"),
        pytest.param("a", "b#x", "a", "a{x:1;y:2}b#x{z:3}", id="id-qualifier"),
        pytest.param("a", "b[a=x]", "a", "a{x:1}b[a=x]{z:3}a{y:2}", id="attribute-value"),
        pytest.param("a", "b,c,a", "a", "a{x:1}b,c,a{z:3}a{y:2}", id="overlapping-list-arm"),
    ],
)
def test_minify_css_type_selector_merge(first: str, middle: str, last: str, expected: str) -> None:
    assert minify_css(f"{first}{{x:1}}{middle}{{z:3}}{last}{{y:2}}") == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "a{:where(&) span{color:red}}span{color:blue}a{:where(&) span{color:green}}",
            id="moved-nested-body",
        ),
        pytest.param(
            "span{color:red}a{:where(&) span{color:blue}}span{color:green}",
            id="crossed-nested-body",
        ),
    ],
)
def test_minify_css_nested_rules_keep_cascade_order(source: str) -> None:
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("middle", "expected"),
    [
        pytest.param("--b:var(--a)", ".a{--a:1;--c:3}.b{--b:var(--a)}", id="distinct-names"),
        pytest.param("--c:2", ".a{--a:1}.b{--c:2}.a{--c:3}", id="same-name"),
        pytest.param("--A:2", ".a{--a:1;--c:3}.b{--A:2}", id="case-sensitive"),
        pytest.param("--b2:2", ".a{--a:1;--c:3}.b{--b2:2}", id="digit-in-name"),
        pytest.param("--b_x:2", ".a{--a:1;--c:3}.b{--b_x:2}", id="underscore-in-name"),
        pytest.param("--b-x:2", ".a{--a:1;--c:3}.b{--b-x:2}", id="hyphen-in-name"),
        pytest.param('--b:"x;y"', '.a{--a:1}.b{--b:"x;y"}.a{--c:3}', id="double-quoted-value"),
        pytest.param("--\\63:2", ".a{--a:1}.b{--c:2}.a{--c:3}", id="escaped-name"),
        pytest.param("color:red", ".a{--a:1}.b{color:red}.a{--c:3}", id="ordinary-property"),
        pytest.param("--b:'x;y'", ".a{--a:1}.b{--b:'x;y'}.a{--c:3}", id="quoted-value"),
        pytest.param("-x:2", ".a{--a:1}.b{-x:2}.a{--c:3}", id="vendor-property"),
    ],
)
def test_minify_css_custom_property_merge(middle: str, expected: str) -> None:
    assert minify_css(f".a{{--a:1}}.b{{{middle}}}.a{{--c:3}}") == expected


@pytest.mark.parametrize(
    ("first", "middle"),
    [
        pytest.param("--sjiq8k", "--fq3dik", id="same-length-hash-collision"),
        pytest.param("--lgyn6x", "--u04moxt3", id="different-length-hash-collision"),
    ],
)
def test_minify_css_custom_property_hash_collision(first: str, middle: str) -> None:
    assert minify_css(f".a{{{first}:1}}.b{{{middle}:2}}.a{{--last:3}}") == (f".a{{{first}:1;--last:3}}.b{{{middle}:2}}")


def test_minify_css_many_custom_properties_merge() -> None:
    first = ";".join(f"--a{index}:f(x)" for index in range(32))
    middle = ";".join(f"--b{index}:f(y)" for index in range(32))
    assert minify_css(f".a{{{first}}}.b{{{middle}}}.a{{--last:1}}") == (f".a{{{first};--last:1}}.b{{{middle}}}")


def test_minify_css_custom_property_scan_is_bounded() -> None:
    source = f".a{{--a:1}}.b{{{';'.join(f'--b{index}:1' for index in range(65))}}}.a{{--c:3}}"
    assert minify_css(source) == source


def test_minify_css_type_selector_scan_is_bounded() -> None:
    source = f"a{{x:1}}{','.join(f'b{index}' for index in range(33))}{{z:3}}a{{y:2}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{\\63 a:red}", "a{ca:red}", id="hex-digit-after"),
        pytest.param("a{\\63 A:red}", "a{ca:red}", id="upper-case-hex-digit-after"),
        pytest.param("a{\\63\ta:red}", "a{ca:red}", id="tab"),
        pytest.param("a{\\63\r\na:red}", "a{ca:red}", id="crlf"),
        pytest.param("a{\\63 z:red}", "a{cz:red}", id="other-letter-after"),
    ],
)
def test_minify_css_property_name_hex_escape_space(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{\\2d-X:1}", "a{--X:1}", id="hex-escape"),
        pytest.param("a{\\2d -X:1}", "a{--X:1}", id="hex-escape-space"),
        pytest.param("a{-\\2d X:1}", "a{--X:1}", id="second-hyphen-escaped"),
        pytest.param("a{\\-\\-X:1}", "a{--X:1}", id="escaped-hyphens"),
        pytest.param("a{\\2d-X: 0px }", "a{--X:0px}", id="value-kept-raw"),
        pytest.param("a{\\2dX:1}", "a{-x:1}", id="one-hyphen"),
        pytest.param("a{-\\X:1}", "a{-x:1}", id="escaped-letter-after-hyphen"),
        pytest.param("a{\\58-Y:1}", "a{x-y:1}", id="escaped-letter-before-hyphen"),
    ],
)
def test_minify_css_escaped_custom_property_name(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{color:rgb(0 0 0 .5)}", "a{color:rgb(0 0 0 .5)}", id="modern-alpha-without-slash"),
        pytest.param("a{color:rgb(0 0 0 0)}", "a{color:rgb(0 0 0 0)}", id="modern-alpha-without-slash-all-zero"),
        pytest.param("a{color:rgb(255,0,0 0)}", "a{color:rgb(255,0,0 0)}", id="comma-then-space"),
        pytest.param("a{color:rgb(0,0 0/.5)}", "a{color:rgb(0,0 0/.5)}", id="comma-and-slash-mixed"),
        pytest.param("a{color:rgb(0 0/0)}", "a{color:rgb(0 0/0)}", id="slash-with-three-values"),
        pytest.param("a{color:rgb(0/0 0 0)}", "a{color:rgb(0/0 0 0)}", id="slash-not-before-alpha"),
        pytest.param("a{color:rgb(0 0 0//.5)}", "a{color:rgb(0 0 0//.5)}", id="two-slashes"),
        pytest.param("a{color:rgb(255,0%,0)}", "a{color:rgb(255,0%,0)}", id="legacy-mixed-second-channel"),
        pytest.param("a{color:rgb(0,255,0%)}", "a{color:rgb(0,255,0%)}", id="legacy-mixed-third-channel"),
        pytest.param("a{color:rgb(100%,0,0)}", "a{color:rgb(100%,0,0)}", id="legacy-mixed-first-channel"),
        pytest.param("a{color:rgb(100% 0 0)}", "a{color:red}", id="modern-mixed-channels"),
        pytest.param("a{color:rgb(0 -1 , 1 ,)}", "a{color:rgb(0 -1,1,)}", id="misplaced-commas"),
        pytest.param("a{color:rgb(0,,0 0)}", "a{color:rgb(0,,0 0)}", id="adjacent-commas"),
        pytest.param("a{color:rgb(0,0,0)}", "a{color:#000}", id="legacy-folds"),
        pytest.param("a{color:rgb(0 0 0)}", "a{color:#000}", id="modern-folds"),
        pytest.param("a{color:rgb(0 0 0/.5)}", "a{color:rgb(0 0 0/.5)}", id="modern-alpha-slash-kept"),
        pytest.param("a{color:rgb(0 0 0/0)}", "a{color:#0000}", id="modern-transparent-folds"),
        pytest.param("a{color:rgba(0,0,0,0)}", "a{color:#0000}", id="legacy-transparent-folds"),
        pytest.param("a{color:hsl(0%,100%,50%)}", "a{color:hsl(0%,100%,50%)}", id="hsl-percent-hue"),
        pytest.param("a{color:hsl(0,100,50%)}", "a{color:hsl(0,100,50%)}", id="hsl-number-saturation"),
    ],
)
def test_minify_css_rgb_argument_shape(source: str, expected: str) -> None:
    # rgb()/hsl() fold only when the arguments match a legal shape (legacy commas or modern spaces with one slash before
    # the alpha); an illegal shape is kept verbatim, never rebuilt into a valid color (#1033)
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


@pytest.mark.parametrize(
    ("hue", "expected"),
    [
        pytest.param("1e20", "1e20", id="large-positive"),
        pytest.param("-1e20", "-1e20", id="large-negative"),
        pytest.param("+1e20", "1e20", id="large-plus-sign"),
        pytest.param("1e309", "1e309", id="overflow-positive"),
        pytest.param("-1e309", "-1e309", id="overflow-negative"),
    ],
)
def test_minify_css_preserves_large_hsl_hue(hue: str, expected: str) -> None:
    assert minify_css(f"a {{ color: hsl({hue} 100% 50%) }}") == f"a{{color:hsl({expected} 100% 50%)}}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("hsl(0 120% 20%)", "hsl(0 120% 20%)", id="opaque-modern"),
        pytest.param("hsl(0,120%,20%)", "hsl(0,120%,20%)", id="opaque-legacy"),
        pytest.param("hsl(0 120% 20%/50%)", "hsl(0 120% 20%/50%)", id="percent-alpha"),
        pytest.param("hsl(0 120% 20%/.5)", "hsl(0 120% 20%/.5)", id="number-alpha"),
        pytest.param("hsl(0 120% 20%/100%)", "hsl(0 120% 20%/100%)", id="opaque-alpha"),
        pytest.param("hsl(1e20 120% 20%/50%)", "hsl(1e20 120% 20%/50%)", id="large-hue"),
        pytest.param("hsla(0 120% 20%/50%)", "hsl(0 120% 20%/50%)", id="hsla-modern"),
        pytest.param("hsla(0,120%,20%,50%)", "hsl(0,120%,20%,50%)", id="hsla-legacy"),
        pytest.param("hsl(0 100% 20%/50%)", "hsl(0 100% 20%/.5)", id="in-range-control"),
        pytest.param("hsl(0 50% 150%)", "#fff", id="lightness-above-range"),
        pytest.param("hsl(0 50% -50%)", "#000", id="lightness-below-range"),
    ],
)
def test_minify_css_oversaturated_hsl(source: str, expected: str) -> None:
    assert minify_css(f"a{{color:{source}}}") == f"a{{color:{expected}}}"
    assert minify_css_inline(f"color:{source}") == f"color:{expected}"


@pytest.mark.parametrize("unit", ["px", "em", "deg"])
def test_minify_css_invalid_rgb_zero_unit_stays_invalid(unit: str) -> None:
    source = f"a{{color:rgb(0,0,0{unit})}}"
    expected = source
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


def test_minify_css_unclosed_invalid_rgb_stays_invalid() -> None:
    source = "a{n:rgb(0,0,0px"
    expected = "a{n:rgb(0,0,0px)}"
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


def test_minify_css_unclosed_function_at_nesting_limit() -> None:
    source = f"a{{n:{'x(' * 101}1px"
    expected = f"{source}{')' * 101}}}"
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


@pytest.mark.parametrize(
    ("zeroes", "expected"),
    [
        pytest.param(62, "a{color:#010000}", id="63-digit-folds"),
        pytest.param(63, "a{color:rgb(1,0,0)}", id="64-digit-kept"),
    ],
)
def test_minify_css_long_rgb_channel_value(zeroes: int, expected: str) -> None:
    assert minify_css(f"a{{color:rgb({'0' * zeroes}1,0,0)}}") == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{col or:red}", "", id="two-idents"),
        pytest.param("a{foo bar:red}", "", id="two-idents-longer"),
        pytest.param("a{x/ *y:1;color:red}b{c:d}", "a{color:red}b{c:d}", id="slash-star-not-joined-to-comment"),
        pytest.param("a{\\63  a:red}", "", id="hex-escape-double-space"),
        pytest.param("a{\\63x z:red}", "", id="hex-escape-not-at-name-end"),
        pytest.param("a{\\z z:red}", "", id="non-hex-escape-then-space"),
        pytest.param("a{ab z:1}", "", id="hex-byte-end-is-not-an-escape"),
        pytest.param("a{\\000063 z:red}", "a{cz:red}", id="six-digit-hex-escape-space"),
        pytest.param("a{\\0000631 z:red}", "", id="hex-escape-past-six-digits-then-space"),
        pytest.param("a{*zoom:1px}", "a{*zoom:1px}", id="star-hack-kept"),
        pytest.param("a{_color:red}", "a{_color:red}", id="underscore-hack-kept"),
    ],
)
def test_minify_css_property_name_whitespace_not_fused(source: str, expected: str) -> None:
    # a declaration name is one ident; whitespace that is not a hex escape's single consumed space joins two tokens,
    # so the invalid declaration is dropped rather than fused into a different valid name (#1052)
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(".a\\ {color:red}", ".a\\ {color:red}", id="selector-escaped-space"),
        pytest.param("\\ {color:red}", "\\ {color:red}", id="selector-only-escaped-space"),
        pytest.param("@x \\ ;", "@x \\ ;", id="at-prelude-escaped-space"),
        pytest.param(".a\\  b{x:1}", ".a\\  b{x:1}", id="escaped-space-then-descendant"),
        pytest.param(".a\\\\ {x:1}", ".a\\\\{x:1}", id="escaped-backslash-trailing-space-trimmed"),
        pytest.param("a b{x:1}", "a b{x:1}", id="descendant-space-kept"),
        pytest.param("a > b{x:1}", "a>b{x:1}", id="combinator-space-trimmed"),
    ],
)
def test_minify_css_escaped_space_kept(source: str, expected: str) -> None:
    # a backslash-space escapes U+0020, a name code point, so it survives minification (#1061)
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{b:url(img\\ )}", "a{b:url(img\\ )}", id="space"),
        pytest.param("a{b:url(img\\\t)}", "a{b:url(img\\\t)}", id="tab"),
        pytest.param("a{b:url(img\\\n)}", "a{b:url(img\\\n)}", id="newline"),
        pytest.param("a{b:url( \\ )}", "a{b:url(\\ )}", id="only-escaped-space"),
        pytest.param("a{b:url(img\\  \t)}", "a{b:url(img\\ )}", id="trailing-whitespace-after-it-trimmed"),
        pytest.param("a{b:url(img\\\\ )}", "a{b:url(img\\\\)}", id="escaped-backslash-trailing-space-trimmed"),
        pytest.param("a{b:url(img\\41 )}", "a{b:url(img\\41)}", id="hex-escape-trailing-space-trimmed"),
        pytest.param("a{b:url('img'\\ )}", "a{b:url('img'\\ )}", id="after-quoted-body"),
        pytest.param("a{b:url(img\\ ", "a{b:url(img\\ )}", id="url-open-at-eof"),
        pytest.param("a{filter:url(img\\ )}", "a{filter:url(img\\ )}", id="filter"),
        pytest.param("@supports (b:url(img\\ )){a{b:c}}", "@supports(b:url(img\\ )){a{b:c}}", id="at-prelude"),
        pytest.param("@import url(img\\ );a{b:c}", "@import url(img\\ );a{b:c}", id="import-keeps-function"),
        pytest.param("@namespace url(img\\ );a{b:c}", "@namespace url(img\\ );a{b:c}", id="namespace-keeps-function"),
        pytest.param(
            "@import url(img\\\\ );a{b:c}", '@import"img\\\\";a{b:c}', id="import-escaped-backslash-unwrapped"
        ),
        pytest.param(
            "a{b:url(img\\ );c:')}p{display:none}d{e:'}",
            "a{b:url(img\\ );c:')}p{display:none}d{e:'}",
            id="string-after-url-stays-a-string",
        ),
        pytest.param(
            "@import url(img\\ );a{b:';}p{display:none}d{e:'}",
            "@import url(img\\ );a{b:';}p{display:none}d{e:'}",
            id="string-after-import-stays-a-string",
        ),
    ],
)
def test_minify_css_url_escaped_whitespace_kept(source: str, expected: str) -> None:
    # a whitespace after an unescaped backslash is not trailing (CSS Syntax 3 §4.3.6): trimming it would leave the
    # backslash to escape the `)`, or the quote of the string an @import url() unwraps to, and the token would run on
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


def test_minify_css_inline_url_escaped_whitespace_kept() -> None:
    source = "cursor:url(img\\ );font-family:');position:fixed;x:'"
    assert minify_css_inline(source) == source


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(r"a{b:f(c\, url(x))}", r"a{b:f(c\, url(x))}", id="function-escaped-comma"),
        pytest.param(r"a{b:f(c\( url(x))}", r"a{b:f(c\( url(x))}", id="function-escaped-paren"),
        pytest.param(r"a{b:f(1c\,/**/d)}", r"a{b:f(1c\, d)}", id="function-escaped-comma-then-comment"),
        pytest.param(r"a{b:f(c\,+0)}", r"a{b:f(c\, 0)}", id="function-escaped-comma-then-short-number"),
        pytest.param(r"a{b:calc(c\  + 1px)}", r"a{b:calc(c\  + 1px)}", id="calc-escaped-space-then-operator"),
        pytest.param(r"a{b:calc(\31  + 1px)}", r"a{b:calc(\31  + 1px)}", id="calc-hex-escape-space-then-operator"),
        pytest.param(
            r"a{b:calc(1em +  + 2px) \31 x}", r"a{b:calc(1em + + 2px)\31x}", id="calc-operator-after-operator"
        ),
        pytest.param(r"a{b:f(c\\, d)}", r"a{b:f(c\\,d)}", id="function-comma-after-escaped-backslash"),
        pytest.param(r"a{b:@c\, url(x)}", r"a{b:@c\, url(x)}", id="value-at-keyword-escaped-comma"),
        pytest.param(r"a{--b:1c\,/**/url(x)}", r"a{--b:1c\,/**/url(x)}", id="custom-property-escaped-comma"),
        pytest.param(r"a{filter:@c\, d}", r"a{filter:@c\, d}", id="filter-at-keyword-escaped-comma"),
        pytest.param(r"a{filter:drop-shadow(1c\, d)}", r"a{filter:drop-shadow(1c\, d)}", id="filter-escaped-comma"),
        pytest.param(r"a\> b{c:d}", r"a\> b{c:d}", id="selector-escaped-combinator"),
        pytest.param(r"a\( url(x){c:d}", r"a\( url(x){c:d}", id="selector-escaped-paren"),
        pytest.param(r"[a\= b]{c:d}", r"[a\= b]{c:d}", id="attribute-selector-escaped-matcher"),
        pytest.param(r"#a\,/**/b{c:d}", r"#a\,/**/b{c:d}", id="selector-escaped-comma-then-comment"),
        pytest.param(r"a\\> b{c:d}", r"a\\>b{c:d}", id="selector-combinator-after-escaped-backslash"),
        pytest.param(r"@media a\, url(x){b{c:d}}", r"@media a\, url(x){b{c:d}}", id="prelude-escaped-comma-then-url"),
        pytest.param(r"@media a\, (b){c{d:e}}", r"@media a\, (b){c{d:e}}", id="prelude-escaped-comma-then-paren"),
        pytest.param(r"@media a\: b{c{d:e}}", r"@media a\: b{c{d:e}}", id="prelude-escaped-colon"),
        pytest.param(r"@media a\,+0{c{d:e}}", r"@media a\, 0{c{d:e}}", id="prelude-escaped-comma-then-short-number"),
        pytest.param(r"@media a\) and (b){c{d:e}}", r"@media a\) and (b){c{d:e}}", id="prelude-escaped-close-paren"),
    ],
)
def test_minify_css_escaped_delimiter_ends_a_name(source: str, expected: str) -> None:
    # an escaped delimiter is a name's last code point, not the delimiter: the space or comment after it still keeps
    # the next token out of the name (`c\, url(x)` glued is the function `c\,url(`)
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


def test_minify_css_inline_escaped_delimiter_keeps_url_token() -> None:
    # glued to `a\,`, `url(` would name a function `a\,url(`, whose `/*` opens a comment that swallows the next string's
    # opening quote and leaves the rest of that string as declarations
    source: Final[str] = r'b:f(a\, url(x/*));c:"*/));d:e;y:"'
    assert minify_css_inline(source) == source


_ESCAPED_NAME: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{e:\\7b x}", "a{e:\\{x}", id="leading-brace"),
    pytest.param("a{e:\\fec0}", "a{e:\ufec0}", id="non-bom-final-byte"),
    pytest.param("a{e:1E3p\\78}", "a{e:1e3px}", id="uppercase-exponent-unit"),
    pytest.param("a{e:x\\\ry}", "", id="escaped-carriage-return"),
    pytest.param("a{e:x\\\fy}", "", id="escaped-form-feed"),
    pytest.param("a{e:\\61\rb}", "a{e:ab}", id="escape-terminated-by-carriage-return"),
    pytest.param("a{e:\\5fx}", "a{e:_x}", id="leading-underscore"),
    pytest.param("a{e:-\\5f}", "a{e:-_}", id="hyphen-underscore"),
    pytest.param("a{e:1\\65-}", "a{e:1e-}", id="unit-e-hyphen"),
    pytest.param("a{e:\\61", "a{e:a}", id="escape-at-eof"),
    pytest.param("a{e:\\61\r", "a{e:a}", id="escape-terminated-at-eof"),
    pytest.param("@\\61 bcdefg;", "@abcdefg;", id="seven-letter-at-keyword"),
    pytest.param("a{colo\\r:red}", "a{color:red}", id="property"),
    pytest.param("a{e:\\72 ed}", "a{e:red}", id="value"),
    pytest.param("a{color:\\72 ed}", "a{color:red}", id="color-keyword"),
    pytest.param("a{color:#\\66 00}", "a{color:red}", id="hash-color"),
    pytest.param(".\\61\\62{x:1}", ".ab{x:1}", id="class"),
    pytest.param("#\\66 00{x:1}", "#f00{x:1}", id="id"),
    pytest.param("D\\49V{x:1}", "DIV{x:1}", id="type-selector"),
    pytest.param("[d\\61ta-x=\\61]{x:1}", "[data-x=a]{x:1}", id="attribute"),
    pytest.param("@m\\65 dia screen{a{x:1}}", "@media screen{a{x:1}}", id="at-keyword"),
    pytest.param("a{e:x !imp\\6frtant}", "a{e:x!important}", id="important"),
    pytest.param("a{e:u\\72l(x)}", "a{e:url(x)}", id="url-function"),
    pytest.param("a{--x:\\72 ed}", "a{--x:red}", id="custom-property-value"),
    pytest.param("a{e:\\E9 t\\E9}", "a{e:\u00e9t\u00e9}", id="non-ascii"),
    pytest.param("a{e:\\1F600}", "a{e:\U0001f600}", id="astral"),
    pytest.param("a{e:\\\u00e9}", "a{e:\u00e9}", id="escaped-non-ascii"),
    pytest.param("a{e:x\\0 y}", "a{e:x\ufffdy}", id="zero"),
    pytest.param("a{e:x\\d800 y}", "a{e:x\ufffdy}", id="surrogate"),
    pytest.param("a{e:x\\110000 y}", "a{e:x\ufffdy}", id="past-unicode"),
    pytest.param("a{e:x\\\x00y}", "a{e:x\ufffdy}", id="escaped-null"),
    pytest.param("a{e:x\\00000a y}", "a{e:x\\ay}", id="six-digit-line-feed"),
    pytest.param("a{e:x\\00000d}", "a{e:x\\d }", id="carriage-return-ends-name"),
    pytest.param("a{e:x\\9 y}", "a{e:x\\9y}", id="tab"),
    pytest.param("a{e:x\\7f y}", "a{e:x\\7fy}", id="delete"),
    pytest.param("a{e:\\61\\62}", "a{e:ab}", id="adjacent"),
    pytest.param("a{e:a\\31 b}", "a{e:a1b}", id="digit-inside"),
    pytest.param("a{e:\\31 a}", "a{e:\\31 a}", id="leading-digit-before-hex-letter"),
    pytest.param("a{e:\\31 x}", "a{e:\\31x}", id="leading-digit-before-other-letter"),
    pytest.param("a{e:\\31\\32}", "a{e:\\31 2}", id="leading-digit-before-digit"),
    pytest.param("a{e:\\31}", "a{e:\\31 }", id="lone-digit"),
    pytest.param(".\\31{x:1}", ".\\31{x:1}", id="lone-digit-class"),
    pytest.param("a{e:-\\31}", "a{e:\\-1}", id="hyphen-digit"),
    pytest.param("a{e:\\2d}", "a{e:\\-}", id="lone-hyphen"),
    pytest.param("a{e:\\2d x}", "a{e:-x}", id="hyphen-letter"),
    pytest.param("a{e:\\-\\-}", "a{e:\\--}", id="two-hyphens"),
    pytest.param("a{e:\\-\\->b}", "a{e:\\-->b}", id="two-hyphens-before-greater-than"),
    pytest.param("a{e:x\\,y}", "a{e:x\\,y}", id="delimiter"),
    pytest.param("a{e:x\\2c y}", "a{e:x\\,y}", id="hex-delimiter"),
    pytest.param("a{e:\\\\}", "a{e:\\\\}", id="backslash"),
    pytest.param("a{e:\\feff}", "a{e:\\feff }", id="byte-order-mark"),
    pytest.param("a{e:\\3c\\2fstyle}", "a{e:\\<\\/style}", id="end-tag"),
    pytest.param("#\\31 23{x:1}", "#\\31 23{x:1}", id="id-hash-leading-digit"),
    pytest.param("a{e:#-\\31}", "a{e:#\\-1}", id="id-hash-hyphen-digit"),
    pytest.param("a{e:#1\\32 3}", "a{e:#123}", id="unrestricted-hash"),
    pytest.param("@\\31 x;", "@\\31x;", id="at-keyword-leading-digit"),
    pytest.param("a{e:1p\\78}", "a{e:1px}", id="unit"),
    pytest.param("a{e:1\\2e 5}", "a{e:1\\.5}", id="unit-dot"),
    pytest.param("a{e:1\\25}", "a{e:1\\%}", id="unit-percent"),
    pytest.param("a{e:1\\31 x}", "a{e:1\\31x}", id="unit-leading-digit"),
    pytest.param("a{e:1\\65}", "a{e:1e}", id="unit-e"),
    pytest.param("a{e:1\\65 2}", "a{e:1\\65 2}", id="unit-e-digit"),
    pytest.param("a{e:1E\\31}", "a{e:1\\45 1}", id="unit-upper-e-digit"),
    pytest.param("a{e:1\\65 -2}", "a{e:1\\65-2}", id="unit-e-hyphen-digit"),
    pytest.param("a{e:1\\65 -x}", "a{e:1e-x}", id="unit-e-hyphen-letter"),
    pytest.param("a{e:1e3\\65 2}", "a{e:1e3e2}", id="unit-e-digit-after-exponent"),
    pytest.param("a{e:\\31  a}", "a{e:\\31  a}", id="whitespace-after-escape-space"),
    pytest.param("a{e:c(\\3  a)}", "a{e:c(\\3  a)}", id="function-hex-escape-before-hex-letter"),
    pytest.param("a{e:c(\\3  x)}", "a{e:c(\\3  x)}", id="function-hex-escape-before-other-letter"),
    pytest.param("a{e:c(\\3/**/x)}", "a{e:c(\\3  x)}", id="function-comment-after-hex-escape"),
    pytest.param("a{e:a\\31  b}", "a{e:a1 b}", id="whitespace-after-inner-escape-space"),
    pytest.param(".\\31  a{x:1}", ".\\31  a{x:1}", id="descendant-after-escape-space"),
    pytest.param("a{e:\\31/**/a}", "a{e:\\31  a}", id="comment-after-escape"),
    pytest.param('@ch\\61rset "x";a{b:c}', '@ch\\61rset"x";a{b:c}', id="charset"),
    pytest.param("@1\\78;a{b:c}", "", id="at-before-dimension"),
    pytest.param("a{e:x\\\ny}", "", id="escaped-newline"),
]


@pytest.mark.parametrize(("source", "expected"), _ESCAPED_NAME)
def test_minify_css_decodes_escaped_name(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _ESCAPED_NAME)
def test_minify_css_decoded_name_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


_HEX_ESCAPE_END: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{b:calc((\\e", "a{b:calc((\\e ))}", "a{b:calc((\\e ))}", id="calc-closed-at-end"),
    pytest.param("5{b:b({\\3", "5{b:b({\\3 })}", "5{b:b({\\3 })}", id="function-block-closed-at-end"),
    pytest.param("@b(@0\\0", "@b(@ 0\ufffd);", "@b(@ 0\ufffd)", id="prelude-closed-at-end"),
    pytest.param("@m (x:\\e)", "@m(x:\\e );", "@m(x:\\e )", id="prelude-paren"),
    pytest.param("@m (\\ )", "@m(\\ );", "@m(\\ )", id="prelude-paren-after-escaped-space"),
    pytest.param("%;@F \\e:", "%@f \\e :", "@f \\e :", id="prelude-colon-after-stray"),
    pytest.param(");@c(\\7", ")@c(\\7 )", "@c(\\7 )", id="prelude-paren-after-stray"),
    pytest.param("t{x:@\\1  x", "t{x:@\\1  x}", "t{x:@\\1  x}", id="at-keyword-value-then-space"),
    pytest.param("1;@\\a:", "1@\\a  :", "@\\a  :", id="at-keyword-colon-after-stray"),
    pytest.param("@charse\\74:", "@charse\\74  :;", "@charse\\74  :", id="escaped-charset-colon"),
    pytest.param("@charse\\74{}", "@charse\\74{}", "@charse\\74{}", id="escaped-charset-block"),
    pytest.param("a{@charse\\74}", "a{@charse\\74}", "a{@charse\\74}", id="escaped-charset-block-end"),
    pytest.param("@charse\\74;", "@charse\\74;", "@charse\\74", id="escaped-charset-semicolon"),
    pytest.param("=@charse\\74;b", "=@charse\\74  b", "", id="escaped-charset-stray-join"),
    pytest.param("@9\\b:", "@9\\b :", "", id="at-before-dimension-colon"),
    pytest.param("@1\\78{}", "", "@1x{}", id="at-before-dimension-block"),
    pytest.param("a{@1\\78}", "", "a{}", id="at-before-dimension-block-end"),
    pytest.param("@3\\1!", "@3\\1 !", "", id="at-before-dimension-bang"),
    pytest.param("@->\\2c  \\31", "@->\\, \\31 ", "", id="escaped-comma-then-space"),
    pytest.param("/{x:b(\\ +1.5", "/{x:b(\\  1.5)}", "/{x:b(\\  1.5)}", id="escaped-space-before-number"),
    pytest.param("3}@\\1;m", "3@\\1  m", "", id="stray-join-after-hex-escape"),
    pytest.param("=@9\\a;^", "=@9\\a ^", "", id="stray-join-after-unclosed-hex-escape"),
    pytest.param("=@9\\a;b", "=@9\\a  b", "", id="stray-join-hex-digit-after-unclosed-hex-escape"),
    pytest.param("0}@d;\\31", "0@d \\31 ", "", id="stray-join-before-escaped-digit"),
    pytest.param("5;@\\2d}x", "5@\\- x", "@\\-", id="stray-join-after-escaped-hyphen"),
    pytest.param("5;@\\2d\\2d}x", "5@\\-- x", "@\\--", id="stray-join-after-escaped-double-hyphen"),
    pytest.param("5;@a-}x", "5@a-x", "@a-", id="stray-join-after-hyphen"),
    pytest.param("5;@--}x", "5@--x", "@--", id="stray-join-after-double-hyphen"),
    pytest.param("~;@-}\\\\", "~@- \\\\", "", id="stray-join-hyphen-before-escape"),
    pytest.param("+;@- u+}0--\\1", "+@- u+ 0--\\1 ", "", id="stray-join-number-before-escaped-unit"),
    pytest.param("+;@x u+}0--\\1", "+@x u+ 0--\\1 ", "@x u+", id="at-rule-join-number-before-escaped-unit"),
    pytest.param("5;@\\2d\\2d}\\", "5@\\-- \ufffd", "@\\--", id="stray-join-after-escaped-hyphens"),
    pytest.param("0}@d );\\31", "0@d )\\31 ", "", id="stray-join-respells-without-merge"),
    pytest.param('""{--:9\\feff/**/r', '""{--:9\\feff /**/r}', '""{--:9\\feff /**/r}', id="comment-after-hex-escape"),
    pytest.param("0\\f/**/\\0{-:u", "0\\f /**/\ufffd{-:u}", "0\\f /**/\ufffd{-:u}", id="selector-comment-after-escape"),
    pytest.param("\\2c \t\\2d{b:1", "\\, \\-{b:1}", "\\, \\-{b:1}", id="selector-space-after-escaped-comma"),
    pytest.param("e{\\1+ 0{", "e{\\1 +0{}}", "e{\\1 +0{}}", id="selector-combinator-after-hex-escape"),
    pytest.param(".\\31 > b{c:d}", ".\\31>b{c:d}", ".\\31>b{c:d}", id="combinator-after-hex-escape-unchanged"),
    pytest.param(".\\31 ,.x{}", "", ".\\31,.x{}", id="comma-after-hex-escape-unchanged"),
    pytest.param("\\1+ a{c:d}", "\\1+a{c:d}", "\\1+a{c:d}", id="plus-before-name-after-hex-escape-unchanged"),
    pytest.param("a\\1 +{b:c}", "a\\1+{b:c}", "a\\1+{b:c}", id="plus-at-end-after-hex-escape"),
    pytest.param("\\1+ .5{c:d}", "\\1 +.5{c:d}", "\\1 +.5{c:d}", id="plus-before-fraction-after-hex-escape"),
    pytest.param("\\1+ -1{c:d}", "\\1+-1{c:d}", "\\1+-1{c:d}", id="plus-before-signed-number-after-hex-escape"),
    pytest.param("+{b:\\1}", "+{b:\\1 }", "+{b:\\1 }", id="leading-combinator-after-escaped-body"),
    pytest.param(",,{b:\\f", ",,{b:\\f }", ",,{b:\\f }", id="leading-comma-after-escaped-body"),
    pytest.param("a{b:@1\\1\r\n\nx}", "a{b:@ 1\\1  x}", "a{b:@ 1\\1  x}", id="crlf-closes-hex-escape"),
    pytest.param("a{b:@charse\\74\r\n\nx}", "a{b:@charse\\74\r\n x}", "a{b:@charse\\74\r\n x}", id="charset-crlf"),
    pytest.param("a{b:@1\\78/**/f}", "a{b:@ 1x f}", "a{b:@ 1x f}", id="comment-after-dimension-hex-escape"),
    pytest.param(".\\31{b:f(a, b)}", ".\\31{b:f(a,b)}", ".\\31{b:f(a,b)}", id="escaped-selector-function-comma"),
    pytest.param("a{b:\\1}/**/+c{d:e}", "a{b:\\1 }+c{d:e}", "a{b:\\1 }", id="comment-before-leading-combinator"),
    pytest.param("{b:c((\\\\00004a", "", "{b:c((\\\\00004a))}", id="escaped-backslash-before-six-hex-digits"),
    pytest.param("{a+ 1{\\}", "", "{a+1{}}", id="nested-plus-before-number"),
]


@pytest.mark.parametrize(("source", "stylesheet", "inline"), _HEX_ESCAPE_END)
def test_minify_css_hex_escape_end_is_a_fixed_point(source: str, stylesheet: str, inline: str) -> None:
    assert (minify_css(source), minify_css_inline(source)) == (stylesheet, inline)
    assert (minify_css(stylesheet), minify_css_inline(inline)) == (stylesheet, inline)


_POSITION_DELIMITERS: Final[list[pytest.ParameterSet]] = [
    pytest.param("left ~ .5px", "left~.5px", id="tilde"),
    pytest.param("left / .5px", "left/.5px", id="slash"),
    pytest.param("left + .5px", "left+ .5px", id="plus"),
    pytest.param("left top,right ~ .5px", "left top,right~.5px", id="whole-value"),
    pytest.param("left 0 top .5px", "0 .5px", id="edge-offsets"),
    pytest.param("left top,right bottom", "0 0,100% 100%", id="layers"),
    pytest.param("calc(10% + 1px) center", "calc(10% + 1px)center", id="function"),
]


@pytest.mark.parametrize(("value", "expected"), _POSITION_DELIMITERS)
def test_minify_css_background_position_delimiters(value: str, expected: str) -> None:
    assert minify_css(f"a{{background-position:{value}}}") == f"a{{background-position:{expected}}}"


@pytest.mark.parametrize("property_name", ["background-position", "background"])
@pytest.mark.parametrize(
    "value",
    [
        pytest.param("bottom 10%", id="vertical-edge-before-offset"),
        pytest.param("10px left", id="offset-before-horizontal-edge"),
        pytest.param("left left", id="same-axis-edges"),
        pytest.param("center 10px top", id="center-before-offset"),
        pytest.param("left center 10px", id="center-before-offset-after-edge"),
    ],
)
def test_minify_css_keeps_invalid_background_position_order(property_name: str, value: str) -> None:
    source: Final[str] = f"a{{{property_name}:{value}}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("red transparent", "red #0000", id="color-before-transparent"),
        pytest.param("transparent red", "#0000 red", id="transparent-before-color"),
        pytest.param("transparent center red", "#0000 center red", id="position-and-other-color"),
        pytest.param("transparent transparent", "#0000 transparent", id="two-transparents"),
        pytest.param("transparent #f00", "#0000 red", id="hash-color"),
        pytest.param("transparent rgb(255,0,0)", "#0000 red", id="function-color"),
        pytest.param("transparent fixed", "fixed", id="attachment"),
        pytest.param("transparent url(x)", "url(x)", id="image"),
        pytest.param("transparent var(--color)", "#0000 var(--color)", id="variable-color"),
        pytest.param("transparent linear-gradient(red,blue)", "linear-gradient(red,blue)", id="gradient-image"),
        pytest.param("transparent 0", "0", id="unitless-position"),
        pytest.param("transparent 1px", "1px", id="length-position"),
        pytest.param("transparent center/cover", "50%/cover", id="size-separator"),
        pytest.param("50% transparent", "50%", id="position-before-transparent"),
    ],
)
def test_minify_css_background_transparent_with_other_component(value: str, expected: str) -> None:
    assert minify_css(f"a{{background:{value}}}") == f"a{{background:{expected}}}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("scroll fixed top", "scroll fixed top", id="default-before-fixed"),
        pytest.param("fixed scroll", "fixed scroll", id="default-after-fixed"),
        pytest.param("scroll scroll", "scroll scroll", id="duplicate-default"),
        pytest.param("scroll local", "scroll local", id="default-before-local"),
        pytest.param("scroll top", "top", id="single-attachment"),
    ],
)
def test_minify_css_background_attachment_cardinality(value: str, expected: str) -> None:
    assert minify_css(f"a{{background:{value}}}") == f"a{{background:{expected}}}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("none url(x)", "none url(x)", id="duplicate-image"),
        pytest.param("none none", "none none", id="duplicate-none"),
        pytest.param("initial scroll", "initial scroll", id="mixed-wide-keyword"),
        pytest.param("inherit scroll", "inherit scroll", id="mixed-inherit"),
        pytest.param("revert repeat", "revert repeat", id="mixed-revert"),
        pytest.param("revert-layer none", "revert-layer none", id="mixed-revert-layer"),
        pytest.param("unset fixed", "unset fixed", id="mixed-unset"),
        pytest.param("repeat scroll repeat", "repeat scroll repeat", id="split-repeat"),
        pytest.param("repeat none repeat", "repeat none repeat", id="triple-repeat"),
        pytest.param("repeat repeat repeat", "repeat repeat repeat", id="three-repeat-keywords"),
        pytest.param("repeat repeat-x", "repeat repeat-x", id="axis-repeat-pair"),
        pytest.param("repeat-x repeat", "repeat-x repeat", id="axis-repeat-plus-repeat"),
        pytest.param("border-box padding-box border-box", "border-box padding-box border-box", id="extra-box"),
        pytest.param("/ auto", "/auto", id="size-without-position"),
        pytest.param("/", "/", id="lone-size-separator"),
        pytest.param("x auto,/", "x auto,/", id="lone-size-separator-after-auto-layer"),
        pytest.param("left transparent top", "left transparent top", id="split-position"),
        pytest.param("url(x) / auto", "url(x)/auto", id="size-after-image"),
        pytest.param("unknown scroll", "unknown", id="unrecognized-keyword"),
        pytest.param("nonsense scroll", "nonsense", id="unrecognized-n-keyword"),
    ],
)
def test_minify_css_background_preserves_invalid_layers(value: str, expected: str) -> None:
    assert minify_css(f"a{{background:{value}}}") == f"a{{background:{expected}}}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("left/0 0", "0/0 0", id="two-zero-size-components"),
        pytest.param("url(x) 0 0/50% 50%", "url(x)0 0/50% 50%", id="equal-size-components"),
    ],
)
def test_minify_css_background_keeps_two_size_components(value: str, expected: str) -> None:
    assert minify_css(f"a{{background:{value}}}") == f"a{{background:{expected}}}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("content-box no-repeat", "content-box no-repeat", id="box-and-repeat"),
        pytest.param("coral scroll", "coral", id="color-c-prefix"),
        pytest.param("ivory scroll", "ivory", id="color-i-prefix"),
        pytest.param("navy scroll", "navy", id="color-n-prefix"),
        pytest.param("left/contain", "0/contain", id="contain-size"),
        pytest.param("left/cover", "0/cover", id="cover-size"),
    ],
)
def test_minify_css_background_valid_role_combinations(value: str, expected: str) -> None:
    assert minify_css(f"a{{background:{value}}}") == f"a{{background:{expected}}}"


@pytest.mark.parametrize("suffix", ["", "}"])
def test_minify_css_background_keeps_invalid_colon_value(suffix: str) -> None:
    source = f"a{{backGROUnd:0px 0:{suffix}"
    expected = "a{background:0 0:}"
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("top/left", "top/left", id="left-is-not-size"),
        pytest.param("center/right", "center/right", id="right-is-not-size"),
        pytest.param("bottom/center", "bottom/center", id="center-is-not-size"),
        pytest.param("top/#f00", "top/red", id="color-is-not-size"),
        pytest.param("top/cover", "top/cover", id="cover-is-size"),
    ],
)
def test_minify_css_background_size_rejects_position_keyword(value: str, expected: str) -> None:
    assert minify_css(f"a{{background:{value}}}") == f"a{{background:{expected}}}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{background-position:left top 0}", "a{background-position:0 0}", id="zero-edge-offset"),
        pytest.param("a{background-position:center top 10px}", "a{background-position:50% 10px}", id="center-top"),
        pytest.param("a{background-position:top 10px center}", "a{background-position:50% 10px}", id="top-center"),
        pytest.param("a{background-position:foo}", "a{background-position:foo}", id="unknown-keyword"),
    ],
)
def test_minify_css_position_order_controls(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        pytest.param("background-position:center bottom", "background-position:bottom", id="center-bottom"),
        pytest.param("background-position:top center", "background-position:top", id="top-center-keyword"),
        pytest.param("background:url(a) center top/cover", "background:url(a)top/cover", id="shorthand"),
        pytest.param("transform-origin:center bottom", "transform-origin:bottom", id="origin-bottom"),
        pytest.param("transform-origin:left bottom", "transform-origin:0 100%", id="origin-offsets"),
        pytest.param("transform-origin:right center", "transform-origin:100%", id="origin-centered-y"),
        pytest.param("transform-origin:center", "transform-origin:50%", id="origin-center"),
        pytest.param("-webkit-transform-origin:top center", "-webkit-transform-origin:top", id="origin-prefixed"),
        pytest.param("transform-origin:center center 0px", "transform-origin:50%", id="origin-zero-z"),
        pytest.param("transform-origin:center center 0", "transform-origin:50%", id="origin-unitless-zero-z"),
        pytest.param("transform-origin:center center 2px", "transform-origin:center center 2px", id="origin-z"),
        pytest.param("transform-origin:center center 0deg", "transform-origin:center center 0deg", id="origin-angle-z"),
        pytest.param("transform-origin:left left 0", "transform-origin:left left", id="origin-invalid-order"),
        pytest.param("transform-origin:left 10px top", "transform-origin:left 10px top", id="origin-edge-offset"),
        pytest.param("transform-origin:var(--x)", "transform-origin:var(--x)", id="origin-substitution"),
        pytest.param("scroll-padding-block-end:0px", "scroll-padding-block-end:0", id="origin-length-other-property"),
        pytest.param("perspective-origin:right top", "perspective-origin:100% 0", id="perspective-origin"),
        pytest.param("-webkit-perspective-origin:center", "-webkit-perspective-origin:50%", id="perspective-prefixed"),
        pytest.param("perspective-origin:center center 0", "perspective-origin:center center 0", id="perspective-no-z"),
        pytest.param("transition:opacity .6s ease", "transition:opacity .6s", id="ease"),
        pytest.param("transition:opacity EASE,top 1s ease", "transition:opacity,top 1s", id="ease-layers"),
        pytest.param("-webkit-transition:opacity ease", "-webkit-transition:opacity", id="ease-prefixed"),
        pytest.param("transition:ease .6s", "transition:ease .6s", id="ease-names-property"),
        pytest.param("transition:.2s ease opacity", "transition:.2s ease opacity", id="ease-before-property"),
        pytest.param("transition:normal ease", "transition:normal ease", id="ease-after-behavior"),
        pytest.param("transition:opacity ease linear", "transition:opacity ease linear", id="ease-competing"),
        pytest.param(
            "transition:opacity ease cubic-bezier(0,0,1,1)",
            "transition:opacity ease cubic-bezier(0,0,1,1)",
            id="ease-competing-function",
        ),
        pytest.param("transition:opacity ease steps(2)", "transition:opacity ease steps(2)", id="ease-steps"),
        pytest.param("transition:opacity ease linear(0,1)", "transition:opacity ease linear(0,1)", id="ease-linear-fn"),
        pytest.param("transition:inherit ease", "transition:inherit ease", id="ease-wide-keyword"),
        pytest.param("transition:opacity ease env(x)", "transition:opacity ease env(x)", id="ease-env"),
        pytest.param("transition:opacity ease var(--t)", "transition:opacity ease var(--t)", id="ease-var"),
        pytest.param("transition:opacity ease attr(t)", "transition:opacity ease attr(t)", id="ease-attr"),
        pytest.param("transition:opacity ease foo(1)", "transition:opacity foo(1)", id="ease-other-function"),
        pytest.param("transition:allow-discrete ease", "transition:allow-discrete ease", id="ease-after-discrete"),
        pytest.param("transition:opacity ease ease-in", "transition:opacity ease ease-in", id="ease-in-competing"),
        pytest.param("transition:opacity ease step-end", "transition:opacity ease step-end", id="step-end-competing"),
        pytest.param("-moz-transition:opacity ease", "-moz-transition:opacity", id="ease-moz"),
        pytest.param("-o-transition:opacity ease", "-o-transition:opacity", id="ease-o"),
        pytest.param("transition:opacity ease calc(1s)", "transition:opacity 1s", id="ease-calc"),
        pytest.param("animation:x 1s ease", "animation:x 1s ease", id="animation-keeps-ease"),
        pytest.param("list-style:disc outside", "list-style:disc", id="list-style-initial"),
        pytest.param("list-style:DISC OUTSIDE", "list-style:DISC", id="list-style-case"),
        pytest.param("list-style:square outside", "list-style:square", id="list-style-outside"),
        pytest.param("list-style:disc inside", "list-style:inside", id="list-style-disc"),
        pytest.param("list-style:url(a) outside disc", "list-style:url(a)", id="list-style-both"),
        pytest.param("list-style:disc outside url(a)", "list-style:url(a)", id="list-style-both-reversed"),
        pytest.param("list-style:none outside", "list-style:none", id="list-style-none-outside"),
        pytest.param("list-style:disc none", "list-style:disc none", id="list-style-disc-before-none"),
        pytest.param("list-style:disc square", "list-style:disc square", id="list-style-competing-type"),
        pytest.param('list-style:disc "-"', 'list-style:disc "-"', id="list-style-string-type"),
        pytest.param("list-style:outside outside", "list-style:outside outside", id="list-style-outside-type"),
        pytest.param("list-style:inside outside", "list-style:inside outside", id="list-style-two-positions"),
        pytest.param("list-style:inherit outside", "list-style:inherit outside", id="list-style-wide-keyword"),
        pytest.param("list-style:var(--x) outside", "list-style:var(--x)outside", id="list-style-substitution"),
        pytest.param("list-style:a,b outside", "list-style:a,b outside", id="list-style-separator"),
        pytest.param("list-style:disc", "list-style:disc", id="list-style-lone-disc"),
        pytest.param("list-style:outside", "list-style:outside", id="list-style-lone-outside"),
    ],
)
def test_minify_css_inline_initial_keywords(declaration: str, expected: str) -> None:
    assert (minify_css_inline(declaration), minify_css_inline(expected)) == (expected, expected)


@pytest.mark.parametrize(
    ("percentage", "expected"),
    [
        pytest.param(f"{'0' * 128}1%", f"right {'0' * 128}1% top 10px", id="nonzero-offset"),
        pytest.param(f"{'0' * 129}%", "100% 10px", id="zero-offset"),
        pytest.param(f"{'0' * 129}e1%", "100% 10px", id="zero-lowercase-exponent"),
        pytest.param(f"{'0' * 129}E1%", "100% 10px", id="zero-uppercase-exponent"),
    ],
)
def test_minify_css_background_position_long_percentage(percentage: str, expected: str) -> None:
    assert minify_css(f"a{{background-position:right {percentage} top 10px}}") == f"a{{background-position:{expected}}}"


@pytest.mark.parametrize(("value", "expected"), _POSITION_DELIMITERS)
def test_minify_css_background_position_delimiters_are_a_fixed_point(value: str, expected: str) -> None:
    assert minify_css(minify_css(f"a{{background-position:{value}}}")) == f"a{{background-position:{expected}}}"


@pytest.mark.parametrize(("value", "expected"), _POSITION_DELIMITERS)
def test_minify_css_background_position_delimiters_preserve_cascade(value: str, expected: str) -> None:
    assert minify_css(f"a{{background-position:10px 20px;background-position:{value}}}") == (
        f"a{{background-position:10px 20px;background-position:{expected}}}"
    )


_NEGATIVE_AFTER_NUMBER: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{e:1e-128 -1e-128}", "a{e:1e-128-1e-128}", id="signed-exponent-boundaries"),
    pytest.param("a{e:1 -.}", "a{e:1 -.}", id="bare-minus-dot"),
    pytest.param("a{e:1 -.x}", "a{e:1 -.x}", id="minus-dot-before-ident"),
    pytest.param("a{background-position:1 -f(x)}", "a{background-position:1 -f(x)}", id="negative-function-name"),
    pytest.param("a{e:1 -1}", "a{e:1-1}", id="number"),
    pytest.param("a{e:1 -.5}", "a{e:1-.5}", id="fraction"),
    pytest.param("a{e:1e3 -1}", "a{e:1000-1}", id="after-exponent"),
    pytest.param("a{margin:0px -1}", "a{margin:0-1}", id="after-dropped-zero-unit"),
    pytest.param("a{margin:0em -.5}", "a{margin:0-.5}", id="fraction-after-dropped-zero-unit"),
    pytest.param("a{margin:0px -1px}", "a{margin:0 -1px}", id="dimension-after-dropped-zero-unit"),
    pytest.param("a{margin:0 -1px}", "a{margin:0 -1px}", id="dimension"),
    pytest.param(
        "a{margin-top:0;margin-right:0;margin-bottom:0;margin-left:-1ex}",
        "a{margin:0 0 0 -1ex}",
        id="negative-dimension-shorthand",
    ),
    pytest.param("a{e:1px -1}", "a{e:1px -1}", id="after-dimension"),
    pytest.param("a{e:1% -1}", "a{e:1% -1}", id="after-percentage"),
    pytest.param("a{e:a -1}", "a{e:a -1}", id="after-ident"),
    pytest.param("a{e:1 -a}", "a{e:1 -a}", id="ident"),
    pytest.param("a{background-position:1px -1px}", "a{background-position:1px -1px}", id="position-length"),
    pytest.param("a{background-position:1 -1}", "a{background-position:1-1}", id="position-number"),
    pytest.param("a{e:f(1-1)}", "a{e:f(1-1)}", id="function"),
    pytest.param("a{e:f(1 -1)}", "a{e:f(1 -1)}", id="function-whitespace"),
    pytest.param("a{e:f(1px -1)}", "a{e:f(1px -1)}", id="function-after-dimension"),
]


@pytest.mark.parametrize(("source", "expected"), _NEGATIVE_AFTER_NUMBER)
def test_minify_css_negative_after_number(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _NEGATIVE_AFTER_NUMBER)
def test_minify_css_negative_after_number_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{{b:c}}", "a{{b:c}}", id="nested-rule-without-selector"),
        pytest.param("a{b:}", "", id="declaration-without-value"),
    ],
)
def test_minify_css_empty_run(source: str, expected: str) -> None:
    assert minify_css(source) == expected


# an empty prelude is not a selector list, so a top-level rule with one is invalid and dropped rather than merged in
_EMPTY_SELECTOR_RULE: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{color:red}{color:red}", "a{color:red}", id="after-rule-same-body"),
    pytest.param("{color:red}", "", id="lone"),
    pytest.param("a{color:red}{margin:0}", "a{color:red}", id="after-rule-other-body"),
    pytest.param(" {color:red}a{margin:0}", "a{margin:0}", id="before-rule"),
    pytest.param("@media all{ {color:red}a{margin:0}}", "@media all{a{margin:0}}", id="nested-in-media"),
]


@pytest.mark.parametrize(("source", "expected"), _EMPTY_SELECTOR_RULE)
def test_minify_css_empty_selector_rule(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _EMPTY_SELECTOR_RULE)
def test_minify_css_empty_selector_rule_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# A leading combinator keeps its rule: the selector's trailing-space trim stops at the selector's own start, so it never
# eats the combinator or merges the rule into the one before it.
_LEADING_COMBINATOR_RULE: Final[list[pytest.ParameterSet]] = [
    pytest.param("~@q{--: ", "~@q{--: }", id="at-keyword-prelude"),
    pytest.param("~d{--: ", "~d{--: }", id="type-prelude"),
    pytest.param("+{--x: }", "+{--x: }", id="empty-compound"),
    pytest.param("a{b:c}~{--x: }", "a{b:c}~{--x: }", id="tilde-after-rule"),
    pytest.param("a{b:c} +{--x: }", "a{b:c}+{--x: }", id="plus-after-space"),
    pytest.param("a{b:c}>{--x: }", "a{b:c}>{--x: }", id="child-after-rule"),
    pytest.param("a{b:c}>a{--x: }", "a{b:c}>a{--x: }", id="child-compound-not-merged"),
    pytest.param("a{--x: }~b{c:d}", "a{--x: }~b{c:d}", id="tilde-after-custom-property"),
    pytest.param("a{b:c}, {--x: }", "a{b:c},{--x: }", id="comma-after-space"),
    pytest.param("@media x{+{--x: }}", "@media x{+{--x: }}", id="nested-in-media"),
    pytest.param("@media x{~@q{--: }}", "@media x{~@q{--: }}", id="nested-in-media-at-keyword"),
    pytest.param("a{b:\\31 ;+ 1{c:d}}", "a{b:\\31 ;+1{c:d}}", id="nested-plus-before-number-after-hex-escape"),
    pytest.param("/*c*/~@q{--: }", "~@q{--: }", id="comment-before-combinator"),
    pytest.param("~/**/@q{--: }", "~@q{--: }", id="comment-after-combinator"),
    pytest.param("~ @q{--: }", "~@q{--: }", id="space-after-combinator"),
    pytest.param("~\n{--x: }", "~{--x: }", id="newline-empty-compound"),
    pytest.param("~ /**/ a{--x: }", "~a{--x: }", id="comment-before-compound"),
    pytest.param("~\\31 {--x: }", "~\\31{--x: }", id="hex-escape-compound"),
    pytest.param("a{b:c}~\\31 {--x: }", "a{b:c}~\\31{--x: }", id="hex-escape-after-rule"),
    pytest.param("+\\31 {--x: }", "+\\31{--x: }", id="plus-hex-escape-compound"),
    pytest.param("||{--x: }", "||{--x: }", id="column-first"),
    pytest.param("a{--x: }||b{c:d}", "a{--x: }||b{c:d}", id="column-after-custom-property"),
    pytest.param("a{--x: }|| {c:d}", "a{--x: }||{c:d}", id="column-trailing-space-after-custom-property"),
]


@pytest.mark.parametrize(("source", "expected"), _LEADING_COMBINATOR_RULE)
def test_minify_css_leading_combinator_rule(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _LEADING_COMBINATOR_RULE)
def test_minify_css_leading_combinator_rule_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


@pytest.mark.parametrize("seed", range(400))
def test_minify_css_leading_combinator_keeps_every_rule(seed: int) -> None:
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    source: list[str] = []
    expected: list[str] = []
    for index in range(rng.randint(1, 6)):
        combinator = rng.choice((">", "+", "~", "||", ",", ""))
        before = rng.choice(("", " ", "\n", "/**/", " /* c */ "))
        after = rng.choice(("", "/**/"))
        source.append(f"{before}{combinator}{after}t{index}{{--v{index}: }}")
        expected.append(f"{combinator}t{index}{{--v{index}: }}")
    canonical = "".join(expected)
    assert minify_css("".join(source)) == canonical
    assert minify_css(canonical) == canonical


def test_minify_css_avoids_reparsing_nested_merge_target() -> None:
    inner = "".join(f"r{index}{{p{index}:v}}" for index in range(50))
    first = f"a{{@media x{{{inner}}}}}"
    later = "a{--long-property:example}"
    assert minify_css(first + later * 100) == first + later


def test_minify_css_search_stops_at_long_selector() -> None:
    selector = "x" * 12000
    source = f"a{{--x:0}}{selector}{{--z:0}}a{{--y:0}}"
    assert minify_css(source) == source


def test_minify_css_same_selector_merge_is_bounded() -> None:
    # folding a whole same-selector run into one rule re-renders a body that grows per rule, O(rules^2) in time and
    # arena memory; the capped merge keeps the largest output rule the same size however many rules come in
    large: Final[int] = _max_decls_per_rule(16 * 256)
    assert _max_decls_per_rule(4 * 256) == large
    assert large < 4 * 256


def _max_decls_per_rule(rule_count: int) -> int:
    out: Final[str] = minify_css("".join(f"a{{--p{index}:{index}}}" for index in range(rule_count)))
    return max(body.count(":") for body in _MAX_DECLS_PER_RULE_PATTERN.findall(out))


_MAX_DECLS_PER_RULE_PATTERN: Final[re.Pattern[str]] = re.compile(r"\{([^}]*)\}")


@pytest.mark.parametrize(
    ("rules", "tail"),
    [
        pytest.param("a{--p0:0}" * 3, "}a{--p0:0}", id="short-rule-stays-apart"),
        pytest.param("a{--q0:0}a{--q1:0}", ";--q0:0;--q1:0}", id="short-rules-add-up"),
    ],
)
def test_minify_css_same_selector_merge_is_bounded_by_target_length(rules: str, tail: str) -> None:
    # a merge re-minifies the whole target, so a rule under 1/64 of its length stays apart however often it repeats
    body: Final[str] = ";".join(f"--p{index}:0" for index in range(64))
    result: Final[str] = minify_css(f"a{{{body}}}{rules}")
    assert (result, minify_css(result)) == (f"a{{{body}{tail}", result)


def test_minify_css_same_selector_merge_below_the_cap_bounds_memory() -> None:
    # a rule repeating a declaration of the body it joins never grows that body toward the cap, so each merge
    # re-minified the whole body and kept one more copy of it in the pool until the call returned
    # PyPy has no tracemalloc.
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")
    body: Final[str] = ";".join(["b:c", *(f"p{index}:v" for index in range(1000))])
    repeated: Final[str] = "a{b:c}" * 3000
    tracing.start()
    try:
        result: Final[str] = minify_css(f"a{{{body}}}{repeated}")
        peak: Final[int] = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert (len(body) < 10 * 1024, result, peak < 16 * 1024 * 1024) == (True, f"a{{{body}}}a{{b:c}}", True), peak


def test_minify_css_same_selector_merge_releases_its_scratch() -> None:
    # a merge parses the whole merged body, and what that parse interned stayed in the pool until the call returned,
    # so a run of merges into a body of nested functions held many times the source at once
    tracing: Final[ModuleType] = pytest.importorskip("tracemalloc")  # PyPy ships none
    value = "1px"
    for _ in range(30):
        value = f"min({value},2px)"
    body: Final[str] = ";".join(f"p{index:02d}:{value}" for index in range(12))
    repeated: Final[str] = f"a{{p00:{value};p01:{value}}}" * 300
    source: Final[str] = f"a{{{body}}}{repeated}"
    tracing.start()
    try:
        result: Final[str] = minify_css(source)
        peak: Final[int] = tracing.get_traced_memory()[1]
    finally:
        tracing.stop()
    assert (result.count("{"), peak < 200 * len(source), minify_css(result)) == (1, True, result), peak


def test_minify_css_same_body_merge_is_bounded_and_stable() -> None:
    result = minify_css("".join(f"a{index}{{x:0}}" for index in range(4096)))
    assert (1 < result.count("{") < 4096, minify_css(result)) == (True, result)


@pytest.mark.parametrize(
    "between",
    [
        pytest.param("", id="adjacent"),
        pytest.param("a{}", id="across-dropped-rule"),
    ],
)
def test_minify_css_nested_media_merge_is_bounded_and_stable(between: str) -> None:
    # joining two same-query blocks minifies their text again, and that pass joins the twins nested in them one level
    # down, so twins at each of 48 levels cost 1128 passes over the innermost rules, and every pass left a copy of them
    # per enclosing list in the arena (68 MiB here); past eight levels the twins stay apart, on the next pass too, and
    # only a copy that a later identical block repeats is dropped
    source: Final[str] = nested_media(between)
    result: Final[str] = minify_css(source)
    blocks: Final[list[int]] = [result.count(f"@media m{level}{{") for level in (7, 8)]
    assert (blocks, minify_css(result)) == ([1, 2], result)


def nested_media(between: str) -> str:
    source = "".join(f"r{index}{{p{index}:0}}" for index in range(256))
    twin = "z{y:x}"
    for level in reversed(range(48)):
        twin = f"@media m{level}{{{twin}}}"
        source = f"@media m{level}{{{source}}}{between}{twin}"
    return source


@pytest.mark.parametrize(
    "between",
    [
        pytest.param("", id="adjacent"),
        pytest.param("a{}", id="across-dropped-rule"),
    ],
)
def test_minify_css_nested_media_merge_peak_is_bounded(between: str, peak_bytes: PeakBytes) -> None:
    script: Final[str] = (
        f"{inspect.getsource(nested_media)}\n"
        "import sys\n"
        "import tracemalloc\n"
        "from turbohtml.clean import minify_css\n"
        "source = nested_media(sys.argv[1])\n"
        "tracemalloc.start()\n"
        "minify_css(source)\n"
        "print(tracemalloc.get_traced_memory()[1])\n"
    )
    assert peak_bytes(script, (between,)) < 512 * len(nested_media(between))


def test_minify_css_cap_stays_a_fixpoint_after_shorthand_fold() -> None:
    result = minify_css(f"a{{--pad:{'x' * 10200}}}a{{margin-top:0;margin-right:0;margin-bottom:0}}a{{margin-left:0}}")
    assert (result.count("a{"), minify_css(result)) == (2, result)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "@media screen{, )}@media screen{b{h:-}}", "@media screen{, )}@media screen{b{h:-}}", id="stray-then-rule"
        ),
        pytest.param("@media screen{x;}@media screen{b{h:-}}", "@media screen{x;b{h:-}}", id="statement-still-joins"),
    ],
)
def test_minify_css_media_keeps_stray_text_apart(source: str, expected: str) -> None:
    assert (minify_css(source), minify_css(expected)) == (expected, expected)


@pytest.mark.parametrize(
    ("count", "first_rule", "last_rule"),
    [
        pytest.param(255, "a{--z:0;--w:0}", "", id="within-reach"),
        pytest.param(256, "a{--z:0}", "a{--w:0}", id="past-reach"),
    ],
)
def test_minify_css_live_rule_search_is_bounded(count: int, first_rule: str, last_rule: str) -> None:
    middle = "".join(f"b{index}{{--p{index}:{index}}}" for index in range(count))
    expected = f"{first_rule}{middle}{last_rule}"
    result = minify_css(f"a{{--z:0}}{middle}a{{--w:0}}")
    assert (result, minify_css(result)) == (expected, expected)


@pytest.mark.parametrize(
    ("group", "expected"),
    [
        # each u{..}w{..} pair joins into u,w{..}, which then merges into the first rule while it is the last live one
        pytest.param("u{k:v}w{k:v}u{m:n}w{m:n}", "u,w{k:v;m:n}", id="last-live-rule-merges-back"),
        # w{m:n} joins u{m:n} across x, and u,w{m:n} merges into the first rule: the dropped rule is the one x links to
        pytest.param(
            "u,w{k:v}u{m:n}x{--s:3}w{m:n}u,w{o:p}u,w{q:r}",
            "u,w{k:v;m:n;o:p;q:r}x{--s:3}",
            id="linked-rule-merges-back",
        ),
    ],
)
def test_minify_css_live_rule_search_unlinks_dropped_rules(group: str, expected: str) -> None:
    assert (minify_css(group), minify_css(expected)) == (expected, expected)


def test_unfoldable_nested_calc_scales_linearly(work_steps: WorkSteps) -> None:
    def build(depth: int) -> Callable[[], str]:
        return partial(minify_css, f"a{{width:{'calc(' * depth}1{'*1' * (depth * 10)}*x{')' * depth}}}")

    work_steps.assert_linear(build, (16, 64))


def test_minify_css_live_rule_search_scales_linearly(work_steps: WorkSteps) -> None:
    group = "u{k:v}w{k:v}u{m:n}w{m:n}"
    work_steps.assert_linear(lambda count: partial(minify_css, group * count), (1000, 4000))
    assert minify_css(group * 4000) == "u,w{k:v;m:n}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{transform:rotate(0deg)}", "a{transform:rotate(0deg)}", id="keep-zero-angle-unit"),
        pytest.param("a{transform:rotate(0grad)}", "a{transform:rotate(0grad)}", id="keep-zero-grad-unit"),
        pytest.param("a{filter:hue-rotate(0rad)}", "a{filter:hue-rotate(0rad)}", id="keep-zero-rad-in-function"),
        pytest.param(
            "a{transform:rotate(calc(45deg - 45deg))}", "a{transform:rotate(0deg)}", id="calc-keeps-angle-unit"
        ),
        pytest.param('[data-x="123"]{x:1}', '[data-x="123"]{x:1}', id="attr-keep-quotes-leading-digit"),
        pytest.param('[a="Foo"]{x:1}', "[a=Foo]{x:1}", id="attr-unquote-uppercase-ident"),
        pytest.param('[a="--x"]{x:1}', "[a=--x]{x:1}", id="attr-unquote-custom-ident"),
        pytest.param("a{background:url('a\x01b')}", "a{background:url('a\x01b')}", id="url-keep-quotes-control-char"),
        pytest.param('a{src:local("123")}', 'a{src:local("123")}', id="local-keep-quotes-non-ident"),
        pytest.param('a{src:local("Arial")}', "a{src:local(Arial)}", id="local-unquote-ident"),
        pytest.param('a{src:local("url"(x))}', 'a{src:local("url"(x))}', id="local-before-paren"),
        pytest.param('[a="url"(x)]{b:c}', '[a="url"(x)]{b:c}', id="attribute-before-paren"),
        pytest.param('[a="x"i]{b:c}', '[a="x"i]{b:c}', id="attribute-before-ident"),
        pytest.param('[a="url"/**/(x)]{b:c}', '[a="url"(x)]{b:c}', id="attribute-comment-before-paren"),
        pytest.param(
            "a{--Foo:1;--foo:2;color:var(--Foo)}",
            "a{--Foo:1;--foo:2;color:var(--Foo)}",
            id="custom-property-name-case-preserved",
        ),
        pytest.param(
            "a{transition:all .5s!important,color 1s}",
            "a{transition:all .5s!important,color 1s}",
            id="important-not-last-keeps-value",
        ),
        pytest.param("a{c:fn(x !important)}", "a{c:fn(x !important)}", id="important-inside-function-kept"),
        pytest.param("a{color:rgb(0 254.5 0)}", "a{color:rgb(0 254.5 0)}", id="no-fold-inexact-modern-channel"),
        pytest.param("a{color:rgba(0,0,0,-1)}", "a{color:#0000}", id="negative-alpha-clamps-to-hex"),
        pytest.param("a{color:rgba(255,0,0,2)}", "a{color:red}", id="alpha-over-one-clamps-opaque"),
        pytest.param("a{color:hsl(120,100%,50%)}", "a{color:#0f0}", id="fold-exact-hsl"),
        pytest.param("a{color:rgb(50%,0,0)}", "a{color:rgb(50%,0,0)}", id="no-fold-inexact-percentage"),
        pytest.param("a{color:rgba(1,2,3,.5)}", "a{color:rgb(1,2,3,.5)}", id="rgba-alias-to-rgb"),
        pytest.param("a{width:calc(1px+ 2px)}", "a{width:calc(1px+ 2px)}", id="calc-one-sided-operator-not-folded"),
        pytest.param(
            "@supports (background:url(x)){a{c:d}}",
            "@supports(background:url(x)){a{c:d}}",
            id="supports-url-not-unwrapped",
        ),
        pytest.param(
            "@keyframes k{from{opacity:0}to{opacity:1}}",
            "@keyframes k{0%{opacity:0}to{opacity:1}}",
            id="keyframes-from-to-percent",
        ),
        pytest.param('a{font-family:"serif"}', 'a{font-family:"serif"}', id="keep-quotes-generic-family"),
        pytest.param(
            "@media (min-width:1px) and (max-width:2px){a{x:1}}",
            "@media(min-width:1px)and (max-width:2px){a{x:1}}",
            id="media-drop-space-before-and",
        ),
        pytest.param(
            "@supports (a:b) or (c:d){a{x:1}}", "@supports(a:b)or (c:d){a{x:1}}", id="supports-drop-space-before-or"
        ),
        pytest.param("@media (a:b) c{x:1}", "@media(a:b) c{x:1}", id="media-keep-space-before-non-combinator"),
        pytest.param("@media (a:b),(c:d){a{x:1}}", "@media(a:b),(c:d){a{x:1}}", id="media-comma-after-paren"),
        pytest.param("@media (a:b)0{x:1}", "@media(a:b)0{x:1}", id="media-non-ident-after-paren"),
        pytest.param(
            "@media (min-width:1px){a{x:1}}@media (min-width:1px){b{y:2}}",
            "@media(min-width:1px){a{x:1}b{y:2}}",
            id="merge-adjacent-identical-media",
        ),
        pytest.param(
            "@media screen{a{x:1}}@media print{b{y:2}}",
            "@media screen{a{x:1}}@media print{b{y:2}}",
            id="no-merge-different-media",
        ),
        pytest.param(
            "@media (a:b){x{y:1}}c{d:e}@media (a:b){z{w:1}}",
            "@media(a:b){x{y:1}}c{d:e}@media(a:b){z{w:1}}",
            id="no-merge-media-across-rule",
        ),
        pytest.param("@media{a{x:1}}@media{b{y:2}}", "@media{a{x:1}b{y:2}}", id="merge-media-empty-prelude"),
        pytest.param(
            "@media (a:b){x{y:1}}@media (c:d){z{w:1}}",
            "@media(a:b){x{y:1}}@media(c:d){z{w:1}}",
            id="no-merge-media-same-length-prelude",
        ),
        pytest.param(
            "@layer a{x{y:1}}@layer a{z{w:1}}", "@layer a{x{y:1}}@layer a{z{w:1}}", id="no-merge-layer-blocks"
        ),
        pytest.param(
            "@media-foo{a{b:c}}@media-foo{d{e:f}}",
            "@media-foo{a{b:c}}@media-foo{d{e:f}}",
            id="no-merge-media-prefixed-keyword",
        ),
        pytest.param('@import "a";@import "b";', '@import"a";@import"b";', id="no-merge-at-statements"),
        pytest.param("@x{}@media (a:b){c{d:e}}", "@x{}@media(a:b){c{d:e}}", id="short-at-block-before-media"),
        pytest.param("a::before{x:1}", "a:before{x:1}", id="legacy-pseudo-before-single-colon"),
        pytest.param("a::after{x:1}", "a:after{x:1}", id="legacy-pseudo-after-single-colon"),
        pytest.param("a::first-line{x:1}", "a:first-line{x:1}", id="legacy-pseudo-first-line"),
        pytest.param("a::first-letter{x:1}", "a:first-letter{x:1}", id="legacy-pseudo-first-letter"),
        pytest.param("a::selection{x:1}", "a::selection{x:1}", id="non-legacy-pseudo-keeps-double-colon"),
        pytest.param("*:hover{x:1}", ":hover{x:1}", id="drop-universal-before-pseudo-class"),
        pytest.param("*.foo{x:1}", ".foo{x:1}", id="drop-universal-before-class"),
        pytest.param("*::before{x:1}", ":before{x:1}", id="drop-universal-before-pseudo-element"),
        pytest.param("*#i{x:1}", "#i{x:1}", id="drop-universal-before-id"),
        pytest.param("*[a]{x:1}", "[a]{x:1}", id="drop-universal-before-attr"),
        pytest.param("*,*::before{x:1}", "*,:before{x:1}", id="keep-standalone-universal"),
        pytest.param("a>*{x:1}", "a>*{x:1}", id="keep-child-universal"),
        pytest.param("a:hover{x:1}", "a:hover{x:1}", id="single-colon-pseudo-class-kept"),
        pytest.param("a:{x:1}", "a:{x:1}", id="trailing-colon-no-pseudo"),
        pytest.param("[href=a:b]{x:1}", "[href=a:b]{x:1}", id="colon-inside-attr-selector"),
        pytest.param("[a*=b]{x:1}", "[a*=b]{x:1}", id="star-inside-attr-selector"),
        pytest.param("a:: c{y:1}", "a:: c{y:1}", id="double-colon-without-pseudo-name"),
        pytest.param("a:[b]{x:1}", "a:[b]{x:1}", id="colon-then-non-colon-delim"),
        pytest.param("*+b{x:1}", "*+b{x:1}", id="star-then-combinator-kept"),
        pytest.param("* p{x:1}", "* p{x:1}", id="descendant-universal-kept"),
        pytest.param(
            "a{flex-direction:var(--d);flex-wrap:wrap}",
            "a{flex-direction:var(--d);flex-wrap:wrap}",
            id="no-merge-pair-first-has-var",
        ),
        pytest.param(
            "a{align-content:center;justify-content:inherit}",
            "a{align-content:center;justify-content:inherit}",
            id="no-merge-pair-second-wide-only",
        ),
        pytest.param(
            "a{align-content:inherit;justify-content:initial}",
            "a{align-content:inherit;justify-content:initial}",
            id="no-merge-pair-different-wide-keywords",
        ),
        pytest.param("a{flex-direction:row}", "a{flex-direction:row}", id="no-merge-pair-single-longhand"),
        pytest.param(
            "a{flex-direction:row!important;flex-wrap:wrap}",
            "a{flex-direction:row!important;flex-wrap:wrap}",
            id="no-merge-pair-importance-mismatch",
        ),
        pytest.param(
            "a{align-content:inherit;justify-content:center}",
            "a{align-content:inherit;justify-content:center}",
            id="no-merge-pair-one-wide-keyword",
        ),
        pytest.param("a{flex-wrap:wrap;flex-direction:row}", "a{flex-flow:row wrap}", id="merge-pair-reversed-order"),
        pytest.param("a{flex-direction:row;flex-wrap:wrap}", "a{flex-flow:row wrap}", id="merge-flex-flow"),
        pytest.param(
            "a{align-content:center;justify-content:center}", "a{place-content:center}", id="merge-place-content-equal"
        ),
        pytest.param(
            "a{align-content:start;justify-content:end}", "a{place-content:start end}", id="merge-place-content-pair"
        ),
        pytest.param(
            "a{align-items:center;justify-items:center}", "a{place-items:center}", id="merge-place-items-equal"
        ),
        pytest.param(
            "a{align-items:start;justify-items:legacy}", "a{place-items:start legacy}", id="merge-place-items-pair"
        ),
        pytest.param("a{align-self:center;justify-self:center}", "a{place-self:center}", id="merge-place-self-equal"),
        pytest.param(
            "a{align-self:auto;justify-self:stretch}", "a{place-self:auto stretch}", id="merge-place-self-pair"
        ),
        pytest.param(
            "a{align-content:inherit;justify-content:inherit}",
            "a{place-content:inherit}",
            id="merge-pair-wide-keyword",
        ),
        pytest.param(
            "a{flex-direction:row;flex-wrap:var(--w)}",
            "a{flex-direction:row;flex-wrap:var(--w)}",
            id="no-merge-pair-with-var",
        ),
        pytest.param("a{color:transparent}", "a{color:#0000}", id="transparent-to-hex"),
        pytest.param("a{color:lightgrey}", "a{color:#d3d3d3}", id="british-grey-to-hex"),
        pytest.param(
            "a{color:hsla(210,var(--s),50%,1)}", "a{color:hsla(210,var(--s),50%,1)}", id="color-func-var-kept"
        ),
        pytest.param(r"@a\,b{c:d}", r"@a\,b{c:d}", id="escaped-at-keyword-kept"),
        pytest.param("/*a*b*/x{y:1}", "x{y:1}", id="comment-with-lone-star"),
        pytest.param("a{x:1}/* unterminated", "a{x:1}", id="unterminated-comment"),
        pytest.param("@a\\", "@a\ufffd;", id="escaped-at-keyword-backslash-at-eof"),
        pytest.param(r"0}@d\b", "0@d\\b ", id="stray-before-escaped-at-keyword"),
        pytest.param("0}@d\0\\b", "0@d\ufffd\\b ", id="stray-escaped-at-prelude"),
        pytest.param("x{}#a\\", "#a\ufffd", id="escaped-hash-backslash-at-eof"),
        pytest.param("a{x:1!important/*c*/}", "a{x:1!important}", id="important-trailing-comment"),
        pytest.param("a{x:1 !/*c*/important}", "a{x:1!important}", id="important-comment-between-bang"),
        pytest.param(r"#a\9 b{x:1}", r"#a\9 b{x:1}", id="escaped-hash-selector-kept"),
        pytest.param("a{background:url('a\x7fb')}", "a{background:url('a\x7fb')}", id="url-keep-quotes-del-char"),
        pytest.param("a{color:rgb(18,52,86)}", "a{color:#123456}", id="fold-to-six-digit-hex"),
        pytest.param("a{color:rgb(17,171,0)}", "a{color:#11ab00}", id="six-digit-hex-first-pair-equal"),
        pytest.param("a{color:rgb(17,17,171)}", "a{color:#1111ab}", id="six-digit-hex-two-pairs-equal"),
        pytest.param("a{x:1 *important}", "a{x:1*important}", id="trailing-important-after-non-bang-delim"),
        pytest.param("a{color:rgba(0,1,0,0)}", "a{color:rgb(0,1,0,0)}", id="non-zero-green-not-transparent"),
        pytest.param("a{color:rgba(0,0,1,0)}", "a{color:rgb(0,0,1,0)}", id="non-zero-blue-not-transparent"),
        pytest.param("a{width:calc(1px +(2px))}", "a{width:calc(1px +(2px))}", id="calc-no-space-after-operator"),
        pytest.param("a{width:calc(1px +)}", "a{width:calc(1px +)}", id="calc-operator-at-end"),
        pytest.param('[a="-9"]{x:1}', '[a="-9"]{x:1}', id="attr-keep-quotes-dash-digit"),
        pytest.param("a{color:red! important}", "a{color:red!important}", id="important-space-after-bang"),
        pytest.param("a{x:1 important}", "a{x:1 important}", id="trailing-important-without-bang"),
        pytest.param(r"@-webkit-keyframes k{from{x:1}}", r"@-webkit-keyframes k{0%{x:1}}", id="webkit-keyframes-from"),
        pytest.param(r"@-moz-keyframes k{0%{x:1}}", r"@-moz-keyframes k{0%{x:1}}", id="moz-keyframes"),
        pytest.param(r"@-o-keyframes k{to{x:1}}", r"@-o-keyframes k{to{x:1}}", id="o-keyframes"),
        pytest.param(
            "a{background:url(a.png);background:url(a.svg)}",
            "a{background:url(a.png);background:url(a.svg)}",
            id="dedup-keeps-different-value-fallback",
        ),
        pytest.param(
            "a{display:-webkit-box;display:flex}",
            "a{display:-webkit-box;display:flex}",
            id="dedup-keeps-prefixed-fallback",
        ),
        pytest.param("a{x:1;x:2;x:3}", "a{x:1;x:2;x:3}", id="dedup-keeps-every-differing-value"),
        pytest.param(
            "a{background:red;background:linear-gradient(red,blue)}",
            "a{background:red;background:linear-gradient(red,blue)}",
            id="dedup-keeps-shorthand-fallback",
        ),
        pytest.param("a{background:red;background:red}", "a{background:red}", id="dedup-drops-identical-shorthand"),
        pytest.param(
            "a{background-color:red;background:url(a.svg)}",
            "a{background-color:red;background:url(a.svg)}",
            id="dedup-keeps-unvalidated-shorthand-longhand",
        ),
        pytest.param(
            "@media screen and/*x*/(min-width:0){a{b:1}}",
            "@media screen and (min-width:0){a{b:1}}",
            id="at-prelude-comment-becomes-space",
        ),
        pytest.param("@media not/*x*/all{a{b:1}}", "@media not all{a{b:1}}", id="at-prelude-comment-keeps-negation"),
        pytest.param(
            "/*! Copyright 2024   Foo    Bar\n * All rights reserved.\n */a{color:red}",
            "/*! Copyright 2024   Foo    Bar\n * All rights reserved.\n */a{color:red}",
            id="bang-comment-body-kept-verbatim",
        ),
        pytest.param(
            "a{width:calc(100% - 30px - 0)}", "a{width:calc(100% - 30px - 0)}", id="calc-keeps-unitless-zero-type-error"
        ),
        pytest.param("a{width:calc(100% - 0px)}", "a{width:calc(100% - 0px)}", id="calc-keeps-mixed-types"),
        pytest.param(
            "a{border-color:currentColor red}",
            "a{border-color:currentcolor red}",
            id="border-color-currentcolor-list-kept",
        ),
        pytest.param(
            "a{border-color:red currentColor}",
            "a{border-color:red currentcolor}",
            id="border-color-currentcolor-list-kept-trailing",
        ),
        pytest.param(
            "a{border-color:currentColor}", "a{border-color:initial}", id="border-color-currentcolor-sole-to-initial"
        ),
        pytest.param(
            "@font-face{unicode-range:U+0-10FFFF}", "@font-face{unicode-range:U+0-10FFFF}", id="unicode-range-full-kept"
        ),
        pytest.param(
            "a{row-gap:20px;grid:auto/auto}", "a{row-gap:20px;grid:auto/auto}", id="grid-does-not-reset-row-gap"
        ),
        pytest.param(
            "a{column-gap:20px;grid:auto/auto}",
            "a{column-gap:20px;grid:auto/auto}",
            id="grid-does-not-reset-column-gap",
        ),
        pytest.param(
            "a{grid-row-gap:20px;grid:auto/auto}",
            "a{grid-row-gap:20px;grid:auto/auto}",
            id="grid-does-not-reset-grid-row-gap",
        ),
        pytest.param(
            "a{grid-template-rows:1px;grid:auto/auto}",
            "a{grid-template-rows:1px;grid:auto/auto}",
            id="grid-keeps-longhand",
        ),
        pytest.param(
            "a{margin-top:1px;margin-top:1px;margin-right:2px;margin-bottom:3px;margin-left:4px}",
            "a{margin:1px 2px 3px 4px}",
            id="identical-longhand-duplicate-dropped-then-box-merges",
        ),
        pytest.param("a{flex:0px}", "a{flex:0px}", id="flex-lone-zero-basis-keeps-unit"),
        pytest.param("a{flex:0px 1}", "a{flex:0px 1}", id="flex-leading-zero-basis-keeps-unit"),
        pytest.param("a{flex:1 0px}", "a{flex:1 0px}", id="flex-trailing-zero-basis-keeps-unit"),
        pytest.param("a{flex:1 1 0px}", "a{flex:1 1 0}", id="flex-zero-basis-after-two-factors-drops-unit"),
        pytest.param("a{flex:0 0 0px}", "a{flex:0 0 0}", id="flex-zero-length-basis-not-omitted"),
        pytest.param("a{flex:1 1 0em}", "a{flex:1 1 0}", id="flex-zero-em-basis-drops-unit"),
        pytest.param("a{flex:1 1 0%}", "a{flex:1}", id="flex-zero-percent-basis-omitted"),
        pytest.param("a{flex:2 2 0s}", "a{flex:2 2 0s}", id="flex-zero-time-basis-kept"),
        pytest.param("a{flex:2 2 5px}", "a{flex:2 2 5px}", id="flex-nonzero-basis-kept"),
        pytest.param("a{flex:0px 1 2}", "a{flex:0px 1 2}", id="flex-basis-before-factors-keeps-unit"),
        pytest.param("a{flex:1 var(--s) 0px}", "a{flex:1 var(--s)0px}", id="flex-var-shrink-keeps-basis-unit"),
        pytest.param("a{flex-basis:0px}", "a{flex-basis:0}", id="flex-basis-zero-length-drops-unit"),
        pytest.param("a{flex-basis:0%}", "a{flex-basis:0%}", id="flex-basis-zero-percent-kept"),
        # a dropped comment or space must not let two tokens re-tokenize as one (CSS Syntax 3 §9.1): a value keeps a
        # space, a selector or custom property keeps an empty comment, since a space there changes the meaning
        pytest.param("a/**/b{c:d}", "a/**/b{c:d}", id="selector-comment-between-names"),
        pytest.param("#a/**/b{c:d}", "#a/**/b{c:d}", id="selector-comment-after-hash"),
        pytest.param("a/**/.b{c:d}", "a.b{c:d}", id="selector-comment-before-class-dropped"),
        pytest.param("a{--x:a/**/b}", "a{--x:a/**/b}", id="custom-property-comment-between-names"),
        pytest.param("a{--x:1/**/px}", "a{--x:1/**/px}", id="custom-property-comment-before-unit"),
        pytest.param("a{--x:-/**/-}", "a{--x:-/**/-}", id="custom-property-comment-between-dashes"),
        pytest.param("a{--x:/**/a}", "a{--x:a}", id="custom-property-leading-comment-dropped"),
        pytest.param("a{--x:1/**/%}", "a{--x:1/**/%}", id="custom-property-comment-before-percent"),
        pytest.param("a{--x:1/**/.5}", "a{--x:1/**/.5}", id="custom-property-comment-before-fraction"),
        pytest.param("a{--x:-/**/.5}", "a{--x:-/**/.5}", id="custom-property-comment-minus-before-fraction"),
        pytest.param("a{--x:+/**/1}", "a{--x:+/**/1}", id="custom-property-comment-plus-before-digit"),
        pytest.param("a{--x:+/**/.5}", "a{--x:+/**/.5}", id="custom-property-comment-plus-before-fraction"),
        pytest.param("a{--x:+/**/x}", "a{--x:+x}", id="custom-property-comment-plus-before-name-dropped"),
        pytest.param('a{--x:a/**/"b"}', 'a{--x:a"b"}', id="custom-property-comment-before-string-dropped"),
        pytest.param("a{b:x/**/(1)}", "a{b:x (1)}", id="value-comment-before-paren"),
        pytest.param("a{b:x (1)}", "a{b:x (1)}", id="value-space-before-paren"),
        pytest.param("a{b:1 (2)}", "a{b:1(2)}", id="value-number-before-paren-glued"),
        pytest.param("a{b:f(x/**/y)}", "a{b:f(x y)}", id="function-comment-between-names"),
        pytest.param("a{b:1 . 5}", "a{b:1. 5}", id="value-dot-before-digit"),
        pytest.param("a{b:a + 1}", "a{b:a+ 1}", id="value-plus-before-digit"),
        pytest.param("a{b:a - .5}", "a{b:a - .5}", id="value-minus-before-fraction"),
        pytest.param("a{b:x - 1}", "a{b:x - 1}", id="value-minus-before-digit"),
        pytest.param("a{b:# a}", "a{b:# a}", id="value-hash-delim-before-name"),
        pytest.param("a{b:@ a}", "a{b:@ a}", id="value-at-delim-before-name"),
        pytest.param("a{width:1 %}", "a{width:1 %}", id="value-number-before-percent"),
        pytest.param("a{b:1 .5}", "a{b:1 .5}", id="value-number-before-fraction"),
        pytest.param("a{b:1 .}", "a{b:1.}", id="value-number-before-lone-dot"),
        pytest.param("a{b:c / *d}", "a{b:c/ *d}", id="value-slash-before-star"),
        # inside an HTML <style>, `</` followed by `style` ends the element, so minifying never joins `<` and `/`
        pytest.param("a{ b : < /style }", "a{b:< /style}", id="less-than-slash-space-kept"),
        pytest.param("a{b:<\n/style}", "a{b:< /style}", id="less-than-slash-newline-becomes-space"),
        pytest.param("a{b:</**//style}", "a{b:< /style}", id="less-than-slash-comment-becomes-space"),
        pytest.param("a{b:</**//**//style}", "a{b:< /style}", id="less-than-slash-comments-become-space"),
        pytest.param("a{--x:</**//style}", "a{--x:< /style}", id="less-than-slash-custom-property"),
        pytest.param("a </**//style{b:c}", "a < /style{b:c}", id="less-than-slash-selector"),
        pytest.param("a{b:c(</**//style)}", "a{b:c(< /style)}", id="less-than-slash-function-argument"),
        pytest.param("a{b:calc(1px </**//style)}", "a{b:calc(1px < /style)}", id="less-than-slash-calc"),
        pytest.param("a{b:</**/x}", "a{b:<x}", id="less-than-comment-before-other-token"),
        pytest.param("a{b:</*x", "a{b:<}", id="less-than-comment-at-end-of-input"),
        # a stylesheet whose minified form would spell a `</style` its source kept apart comes back unchanged
        pytest.param('a{b:"</\\\nstyle"}', 'a{b:"</\\\nstyle"}', id="string-continuation-would-join-end-tag"),
        pytest.param('a{b:"<\\\n/STYLE"}', 'a{b:"<\\\n/STYLE"}', id="string-continuation-would-join-upper-end-tag"),
        pytest.param("a{b:c;</**//style:d}", "a{b:c;</**//style:d}", id="kept-declaration-would-join-end-tag"),
        pytest.param('a{b:"x\\\ny"}', 'a{b:"xy"}', id="string-continuation-dropped"),
        pytest.param('a{b:"</stylo"}', 'a{b:"</stylo"}', id="end-tag-prefix-of-other-name"),
        # an end tag the source spells does not excuse a minified form that spells one
        pytest.param('a { b : "</style" }', 'a { b : "</style" }', id="end-tag-from-source-unchanged"),
        pytest.param(
            'a { c : "</stylex" ; b : "<\\\n/style>" }',
            'a { c : "</stylex" ; b : "<\\\n/style>" }',
            id="end-tag-prefix-in-source-keeps-string-continuation",
        ),
        pytest.param(
            'a{c:"</stylex";</**//style:d}', 'a{c:"</stylex";</**//style:d}', id="end-tag-prefix-in-source-keeps-join"
        ),
        pytest.param(
            'a{b:"<\\\n/style>";c:"</style',
            'a{b:"<\\\n/style>";c:"</style',
            id="end-tag-prefix-in-string-open-at-end-of-input",
        ),
        # a name escape the minifier spells out is checked like a literal end tag
        pytest.param("a{b:c;</\\73tyle:d}", "a{b:c;</\\73tyle:d}", id="kept-declaration-would-unescape-end-tag"),
        pytest.param("a{b:</\\73tyle}", "a{b:< /style}", id="less-than-slash-unescaped-name"),
        pytest.param("\\3c/style>{color:red}", "\\3c/style>{color:red}", id="escaped-less-than-would-spell-end-tag"),
        pytest.param('</\\73tyle>{a:"b', '</\\73tyle>{a:"b', id="unescaped-end-tag-with-string-open-at-end-of-input"),
        # an @import/@namespace url() with a <url-modifier> keeps its function form (CSS Values 4 §4.5.4): moving the
        # modifier outside the url() would make @import read it as a media query and @namespace as the prefix
        pytest.param('@import url("a.css" screen);', '@import url("a.css" screen);', id="import-url-modifier-kept"),
        pytest.param('@namespace url("" e);', '@namespace url("" e);', id="namespace-url-modifier-kept"),
        pytest.param("@import url('a.css' x);", "@import url('a.css' x);", id="import-url-modifier-single-quote-kept"),
        pytest.param("@import url(a b);", "@import url(a b);", id="import-bare-url-modifier-kept"),
        pytest.param("@import url(a\x01b);", "@import url(a\x01b);", id="import-control"),
        pytest.param("@import url(a\x00b);", '@import"a\x00b";', id="import-nul"),
        pytest.param("@import url(a\x7fb);", "@import url(a\x7fb);", id="import-delete"),
        pytest.param('@import url("a.css");', '@import"a.css";', id="import-url-no-modifier-unwrapped"),
        pytest.param("@import url(a.css);", '@import"a.css";', id="import-bare-url-unwrapped"),
        pytest.param("@import url();", '@import"";', id="import-empty-url-unwrapped"),
        # a bare URL holding a quote or `(` is a bad url (CSS Syntax 3 §4.3.6), and no string spells it
        pytest.param('@import url(a"b");', '@import url(a"b");', id="import-bad-url-double-quote-kept"),
        pytest.param("@import url(a'b');", "@import url(a'b');", id="import-bad-url-single-quote-kept"),
        pytest.param("@namespace url(a(b);", "@namespace url(a(b);", id="namespace-bad-url-paren-kept"),
        pytest.param('@import url("c" "d");', '@import url("c""d");', id="import-url-two-strings-kept"),
        # an unquoted url holding a quote is a bad url that ends at its first ')' and opens no string (§4.3.6), so a
        # comment after it is no comment in a browser and the declaration holding it is dropped
        pytest.param('p{b:url(a"b)/*x*/c:d}e{f:g}', "e{f:g}", id="bare-url-quote-then-comment"),
        pytest.param('p{b:url(a "b)/*x*/c:d}e{f:g}', "e{f:g}", id="bare-url-space-quote-then-comment"),
        pytest.param('p{--x:url(a"b)}c{d:e}', "c{d:e}", id="bare-url-quote-custom-property"),
        pytest.param('p{b:u+1 url(a"b)/*x*/c:d}e{f:g}', "e{f:g}", id="unicode-range-bare-url-quote"),
        pytest.param(
            'q{url(b "c")/*"*/{d:e}f:";display:none;g:"}', 'q{f:";display:none;g:"}', id="bare-url-nested-rule"
        ),
        # a quoted url() is a function (CSS Syntax 3 §4.3.4): a comment, string or block after its string may hold a `)`
        pytest.param('q{b:url("c"/*)"*/);d:"e"}', 'q{b:url("c"/*)"*/);d:"e"}', id="quoted-url-comment-holds-paren"),
        pytest.param("q{b:url('c'/*)*'*/);d:f}", "q{b:url('c'/*)*'*/);d:f}", id="quoted-url-comment-holds-star-quote"),
        pytest.param("q{b:url('c' y/*)*/ );d:f}", "q{b:url('c' y/*)*/);d:f}", id="quoted-url-comment-after-modifier"),
        pytest.param('q{b:url("c" g(")"));d:f}', 'q{b:url("c" g(")"));d:f}', id="quoted-url-function-holds-paren"),
        pytest.param('q{b:url("c" [)] );d:f}', 'q{b:url("c" [)]);d:f}', id="quoted-url-block-holds-paren"),
        pytest.param('q{b:url("c" {)} );d:f}', 'q{b:url("c" {)});d:f}', id="quoted-url-brace-holds-paren"),
        pytest.param('q{b:url("c" ")");d:f}', 'q{b:url("c" ")");d:f}', id="quoted-url-second-string-holds-paren"),
        pytest.param("q{b:url('c' ')');d:f}", "q{b:url('c' ')');d:f}", id="quoted-url-second-single-quote-string"),
        pytest.param('q{b:url("c" /);d:f}', 'q{b:url("c" /);d:f}', id="quoted-url-slash-after-string"),
        pytest.param('q{b:url("c" \\) );d:f}', 'q{b:url("c" \\));d:f}', id="quoted-url-escaped-paren"),
        pytest.param('q{b:url("c"/*x*/)}', 'q{b:url("c"/*x*/)}', id="quoted-url-comment-after-string"),
        pytest.param('q{b:url("c\\\r\nd")}', "q{b:url(cd)}", id="quoted-url-crlf-continuation"),
        pytest.param('q{b:url("\\41\ne")}', 'q{b:url("\\41\ne")}', id="quoted-url-hex-escape-newline"),
        pytest.param('q{b:url("c\n);d:f}', "q{d:f}", id="quoted-url-bad-string-drops-declaration"),
        # U+0000 reads as U+FFFD, a name code point (CSS Syntax 3 §3.3), so a `url(` after it is no url token
        pytest.param('q{b:\x00url(c ")";d:"e"}', 'q{b:\x00url(c ")";d:"e"})}', id="null-before-url-is-function"),
        pytest.param('q{b:y\x00url(c");d:");e:f}', 'q{b:y\x00url(c");d:");e:f}', id="null-in-name-before-url"),
        # a `*` universal or a combinator before an attribute selector keeps its descendant-combinator space (#1034): a
        # `[` opens a fresh attribute, so a `*` before it is the universal selector, not the `*=` operator
        pytest.param("* [lang]{c:d}", "* [lang]{c:d}", id="universal-descendant-attribute"),
        pytest.param("* .a{c:d}", "* .a{c:d}", id="universal-descendant-class"),
        pytest.param("a ~ [x]{c:d}", "a~[x]{c:d}", id="sibling-combinator-before-attribute"),
        pytest.param("[ x]{c:d}", "[x]{c:d}", id="attribute-leading-space-dropped"),
        # an ident ending in an escaped delimiter extends over a following name code point (#1034): `\!` then `U` is the
        # single ident `\!U`, so the space before `U+5` is significant
        pytest.param("a{e:\\! U+5}", "a{e:\\! U+5}", id="escaped-delim-ident-before-urange"),
        pytest.param("a{e:\\! x}", "a{e:\\! x}", id="escaped-delim-ident-before-ident"),
        pytest.param("a{e:\\! (x)}", "a{e:\\! (x)}", id="escaped-delim-ident-before-paren"),
        pytest.param("a{b:var(--x) y}", "a{b:var(--x)y}", id="function-before-name-glued"),
        # a `(` or `[` the input leaves open is closed before the `}` that ends the rule (CSS Syntax 3 §5.4.7), so the
        # brace stays outside the block and re-minifying adds nothing
        pytest.param("a{d:(", "a{d:()}", id="close-open-paren-at-eof"),
        pytest.param("a{d:[1", "a{d:[1]}", id="close-open-bracket-at-eof"),
        pytest.param("a{d:(}", "a{d:(})}", id="brace-inside-open-paren-at-eof"),
        pytest.param("a{d:(a[b", "a{d:(a[b])}", id="close-nested-open-blocks-at-eof"),
        pytest.param("a{d:(]", "a{d:(])}", id="close-open-paren-over-stray-bracket"),
        pytest.param("a{d:)}", "a{d:)}", id="keep-stray-close-paren"),
        pytest.param("a{d:())", "a{d:())}", id="keep-stray-close-after-balanced-block"),
        pytest.param("a{d:(1)}", "a{d:(1)}", id="keep-balanced-bare-block"),
        pytest.param("a{d:f(1", "a{d:f(1)}", id="close-open-function-at-eof"),
        pytest.param("a{d:[1 + 2", "a{d:[1+ 2]}", id="close-open-bracket-past-operator"),
        pytest.param("a{d:[x*y", "a{d:[x*y]}", id="close-open-bracket-past-glued-operator"),
        pytest.param("a{d:[x)", "a{d:[x)]}", id="close-open-bracket-over-stray-paren"),
        pytest.param("a{d:(f(x)", "a{d:(f(x))}", id="close-open-paren-around-function"),
        pytest.param("a{--d:(", "a{--d:()}", id="custom-property-close-open-paren"),
        pytest.param("a{--d:[1", "a{--d:[1]}", id="custom-property-close-open-bracket"),
        pytest.param("a{--d:f(1", "a{--d:f(1)}", id="custom-property-close-open-function"),
        pytest.param("a{--d:(a[b", "a{--d:(a[b])}", id="custom-property-close-nested-blocks"),
        pytest.param("a{--d:[1 + 2", "a{--d:[1 + 2]}", id="custom-property-close-bracket-past-operator"),
        pytest.param("a{--d:(x)}", "a{--d:(x)}", id="custom-property-keep-balanced-block"),
        pytest.param("a{--d:(]", "a{--d:(])}", id="custom-property-close-paren-over-stray-bracket"),
        pytest.param("a{--d:([)]", "a{--d:([)])}", id="custom-property-close-paren-after-mismatched-close"),
        pytest.param(
            f"a{{--d:{'(' * 65}", f"a{{--d:{'(' * 65}{')' * 65}}}", id="custom-property-close-past-mask-depth"
        ),
        pytest.param(
            f"a{{--d:{'[' * 65}",
            f"a{{--d:{'[' * 65}{']' * 65}}}",
            id="custom-property-close-brackets-past-mask-depth",
        ),
        pytest.param("a{--d:[)", "a{--d:[)]}", id="custom-property-close-bracket-over-stray-paren"),
        pytest.param("a{--d:)}", "a{--d:)}", id="custom-property-keep-stray-close-paren"),
        pytest.param("a{b:c([x)y])}", "a{b:c([x)y])}", id="paren-inside-bracket-in-function"),
        pytest.param("a{b:[]\x00;c:d}", "a{b:[]\x00;c:d}", id="null-after-closed-bracket"),
        pytest.param(
            r'a{b:<!--u\rl(x/*);c:"*/);d:e;f:"}', 'a{b:<!-- url(x/*);c:"*/);d:e;f:"}', id="cdo-before-escaped-url"
        ),
        pytest.param(
            r'a{b:<!--\75rl(x/*);c:"*/);d:e;f:"}', 'a{b:<!-- url(x/*);c:"*/);d:e;f:"}', id="cdo-before-hex-url"
        ),
        pytest.param("a{b:<!--url(x/*);c:d}", "a{b:<!-- url(x/*);c:d}", id="cdo-before-url"),
        pytest.param("a{b:\x00 url(x)}", "a{b:\x00 url(x)}", id="null-separated-url"),
        pytest.param("@media\x00,all{a{b:c}}", "@media\x00 ,all{a{b:c}}", id="null-in-at-keyword"),
        pytest.param("a{--d:]", "a{--d:]}", id="custom-property-keep-stray-close-bracket"),
        # a "!important" inside a block still open at the end of the input is block content (CSS Syntax 3 §5.4.4 reads
        # the last two component values, and the open block is one), so the closer goes after it
        pytest.param("a{d:(x !important", "a{d:(x!important)}", id="important-inside-open-block-at-eof"),
        pytest.param("a{--d:(x !important", "a{--d:(x !important)}", id="custom-property-important-inside-open-block"),
        pytest.param("a{d:f(x !important", "a{d:f(x !important)}", id="important-inside-open-function-at-eof"),
        pytest.param("a{d:(x) !important", "a{d:(x)!important}", id="important-after-closed-block-at-eof"),
    ],
)
def test_minify_css_spec_fixes(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{h:c((", "a{h:c(())}", id="bare-block-in-function"),
        pytest.param("a{h:c((}", "a{h:c((}))}", id="brace-in-function-block"),
        pytest.param("a{h:c([", "a{h:c([])}", id="bracket-in-function"),
        pytest.param("a{-ms-filter:(", "a{-ms-filter:()}", id="filter-open-block"),
        pytest.param("a{-ms-filter:(}", "a{-ms-filter:(})}", id="filter-brace-in-block"),
        pytest.param("r{r:l(}(}}", "r{r:l(}(}}))}", id="function-args-keep-brace-inside-paren"),
        pytest.param("a{b:c([)", "a{b:c([)])}", id="function-args-keep-paren-inside-bracket"),
        pytest.param("r{r:l([[)}", "r{r:l([[)}]])}", id="function-args-keep-paren-inside-brackets"),
        pytest.param("r{r:l([[}}{", "r{r:l([[}}{}]])}", id="function-args-brace-block-inside-brackets"),
        pytest.param("a{b:c({)}", "a{b:c({)})}", id="function-args-keep-paren-inside-brace"),
        pytest.param("e{unicode-range:[", "e{unicode-range:[]}", id="invalid-unicode-range-open-bracket"),
        pytest.param("a{b:c;l((:}", "a{b:c}", id="drop-declaration-with-colon-in-open-block"),
        pytest.param("@media{(", "@media{()}", id="stray-paren-in-media"),
        pytest.param("@media{{(}}[", "", id="brace-inside-paren-in-media"),
        pytest.param('@media{url(}"\n', '@media{url(}"\n)}', id="bad-url-in-media"),
        pytest.param("@media{url('x\n", "@media{url('x\n)}", id="bad-url-single-quote-in-media"),
        pytest.param('@media{url(}"\n")', '@media{url(}"\n")}', id="bad-url-closed-quote-after-newline"),
        pytest.param('@media{url(}"\n"', '@media{url(}"\n")}', id="bad-url-open-quote-after-newline"),
        pytest.param('@media{url(c"d', '@media{url(c"d)}', id="bad-url-open-quote"),
        pytest.param('a{b:"x\n', "", id="bad-string-at-eof"),
        pytest.param("a{b:'x\n", "", id="bad-single-quote-string-at-eof"),
        pytest.param("@media{a/*x", "@media{a/*x*/}", id="open-comment-in-media"),
        pytest.param("@media{a(/*x", "@media{a(/*x*/)}", id="open-comment-in-block-in-media"),
    ],
)
def test_minify_css_closes_nested_blocks_at_eof(source: str, expected: str) -> None:
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param('["x"] { c : d }', '["x"]{c:d}', id="quoted-name"),
        pytest.param(".a*.b { color : red }", ".a*.b{color:red}", id="universal-after-class"),
        pytest.param("a*:hover { color : red }", "a*:hover{color:red}", id="universal-after-type"),
        pytest.param('["x"="y"] { c : d }', '["x"=y]{c:d}', id="quoted-name-with-value"),
        pytest.param('[x=foo "i"] { c : d }', '[x=foo "i"]{c:d}', id="trailing-string-after-ident"),
        pytest.param('[x="foo" "i"] { c : d }', '[x=foo "i"]{c:d}', id="trailing-string-after-string"),
        pytest.param('[x = /**/ "foo"] { c : d }', "[x=foo]{c:d}", id="value-after-trivia"),
        pytest.param('[svg|x~="foo"] { c : d }', "[svg|x~=foo]{c:d}", id="qualified-attribute-value"),
        pytest.param("[x/ *=a]{color:red}", "[x/ *=a]{color:red}", id="attribute-comment-opener"),
        pytest.param("[x* /a]{color:red}", "[x* /a]{color:red}", id="attribute-comment-closer"),
        pytest.param("[x//**/*=a]{color:red}", "[x/ *=a]{color:red}", id="attribute-comment-gap"),
        pytest.param("*.a[x/ *=a] { color: red }", ".a[x/ *=a]{color:red}", id="dropped-leading-universal"),
        pytest.param("svg|*.a { c : d }", "svg|*.a{c:d}", id="qualified-universal"),
        pytest.param("*|*.a { c : d }", "*|*.a{c:d}", id="any-namespace-universal"),
        pytest.param("|*.a { c : d }", "|*.a{c:d}", id="empty-namespace-universal"),
        pytest.param(".a/**/*.b { c : d }", ".a*.b{c:d}", id="comment-is-not-compound-boundary"),
        pytest.param(".a /**/ *.b { c : d }", ".a .b{c:d}", id="space-is-compound-boundary"),
        pytest.param(".a >*.b { c : d }", ".a>.b{c:d}", id="child-compound-boundary"),
        pytest.param(".a +*.b { c : d }", ".a+.b{c:d}", id="adjacent-compound-boundary"),
        pytest.param(".a ~*.b { c : d }", ".a~.b{c:d}", id="sibling-compound-boundary"),
        pytest.param(".a,*.b { c : d }", ".a,.b{c:d}", id="selector-list-boundary"),
        pytest.param(".a * .b { c : d }", ".a * .b{c:d}", id="standalone-universal"),
        pytest.param(":is(.a*.b,.c) { c : d }", ":is(.a*.b,.c){c:d}", id="invalid-is-arm"),
        pytest.param(":where(a*:hover,.c) { c : d }", ":where(a*:hover,.c){c:d}", id="invalid-where-arm"),
        pytest.param(":is(*.a) { c : d }", ":is(*.a){c:d}", id="is-functional-start"),
        pytest.param(":where(*.a) { c : d }", ":where(*.a){c:d}", id="where-functional-start"),
        pytest.param(":not(*.a) { c : d }", ":not(*.a){c:d}", id="not-functional-start"),
        pytest.param(":has(*.a) { c : d }", ":has(*.a){c:d}", id="has-functional-start"),
        pytest.param(":is( /**/ *.a) { c : d }", ":is(*.a){c:d}", id="is-functional-leading-trivia"),
        pytest.param(":/**/is(*.a) { c : d }", ":is(*.a){c:d}", id="comment-before-function-name"),
        pytest.param(":unknown(*.a) { c : d }", ":unknown(*.a){c:d}", id="unknown-functional-start"),
        pytest.param(":unknown( *.a) { c : d }", ":unknown(*.a){c:d}", id="unknown-functional-leading-space"),
        pytest.param(".is(*.a) { c : d }", ".is(*.a){c:d}", id="function-without-pseudo-colon"),
        pytest.param("(*.a) { c : d }", "(*.a){c:d}", id="non-function-parenthesis"),
        pytest.param(":is/**/(*.a) { c : d }", ":is/**/(*.a){c:d}", id="comment-splits-function-token"),
        pytest.param(":is (*.a) { c : d }", ":is (*.a){c:d}", id="space-splits-function-token"),
        pytest.param("a is(*.a) { c : d }", "a is(*.a){c:d}", id="function-name-after-whitespace"),
        pytest.param("[x]*.b { c : d }", "[x]*.b{c:d}", id="universal-after-attribute"),
        pytest.param(".a:is(*.b) { c : d }", ".a:is(*.b){c:d}", id="function-inside-compound"),
        pytest.param("*.a { c : d }", ".a{c:d}", id="valid-leading-universal"),
    ],
)
def test_minify_css_selector_roles(source: str, expected: str) -> None:
    result: Final[str] = minify_css(source)
    assert (result, minify_css(result)) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("linearGradient{color:red}", "linearGradient{color:red}", id="xml-type"),
        pytest.param(":is(linearGradient){color:red}", ":is(linearGradient){color:red}", id="functional-type"),
        pytest.param(
            '@namespace SVG "http://www.w3.org/2000/svg";SVG|linearGradient{color:red}',
            '@namespace SVG"http://www.w3.org/2000/svg";SVG|linearGradient{color:red}',
            id="namespace-prefix-and-type",
        ),
    ],
)
def test_minify_css_selector_names_keep_case(source: str, expected: str) -> None:
    result: Final[str] = minify_css(source)
    assert (result, minify_css(result)) == (expected, expected)


_BACKSLASH_AT_EOF: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{e:f\\", "a{e:f\ufffd}", id="ident"),
    pytest.param("a{e:\\", "a{e:\ufffd}", id="lone"),
    pytest.param("a{e:#f\\", "a{e:#f\ufffd}", id="hash"),
    pytest.param("a{e:f(\\", "a{e:f(\ufffd)}", id="function-argument"),
    pytest.param("@media x\\", "@media x\ufffd;", id="at-rule-prelude"),
    pytest.param('a{e:"abc\\', 'a{e:"abc"}', id="double-quoted-string"),
    pytest.param("a{e:'abc\\", "a{e:'abc'}", id="single-quoted-string"),
    pytest.param('a{e:"abc\\\\', 'a{e:"abc\\\\"}', id="string-escaped-backslash"),
    pytest.param("a{e:f\\\\", "a{e:f\\\\}", id="escaped-backslash"),
    pytest.param("a{e:url('x\\", "a{e:url(x)}", id="single-quoted-url"),
    pytest.param('a{e:url( "x\\', "a{e:url(x)}", id="quoted-url-after-whitespace"),
    pytest.param('a{e:url("a"b\\', 'a{e:url("a"b\ufffd)}', id="url-string-then-ident"),
    pytest.param("a{e:f}/*! c \\", "a{e:f}/*! c \\*/", id="comment"),
]


@pytest.mark.parametrize(("source", "expected"), _BACKSLASH_AT_EOF)
def test_minify_css_backslash_at_eof(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _BACKSLASH_AT_EOF)
def test_minify_css_backslash_at_eof_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


_OPEN_AT_EOF: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{e:url(x", "a{e:url(x)}", id="url"),
    pytest.param('a{e:url("x', "a{e:url(x)}", id="url-open-string"),
    pytest.param('a{e:url("x"', "a{e:url(x)}", id="url-closed-string"),
    pytest.param("a{e:url(", "a{e:url()}", id="url-empty"),
    pytest.param("a{e:url(x\\)", "a{e:url(x\\))}", id="url-escaped-paren"),
    pytest.param("a{e:url(x\\\\)", "a{e:url(x\\\\)}", id="url-escaped-backslash"),
    pytest.param('a{e:url("x)', 'a{e:url("x)")}', id="url-paren-in-string"),
    pytest.param('a{e:url("x\\")', 'a{e:url("x\\")")}', id="url-escaped-quote"),
    pytest.param("a{e:f(url(x", "a{e:f(url(x))}", id="url-in-function"),
    pytest.param("@import url(x", '@import"x";', id="import-url"),
    pytest.param('a{e:"x\\"', 'a{e:"x\\""}', id="string-escaped-quote"),
    pytest.param('a{e:"x\\\\"', 'a{e:"x\\\\"}', id="string-escaped-backslash"),
    pytest.param('a{e:"', 'a{e:""}', id="lone-quote"),
    pytest.param('@import url(l("[', '@import url(l("[);', id="import-bad-url-quote"),
    pytest.param('a{e:url("c"/*', 'a{e:url("c"/**/)}', id="url-comment-open-after-string"),
    pytest.param('a{e:url("c"/*x*/', 'a{e:url("c"/*x*/)}', id="url-comment-closed-after-string"),
    pytest.param('a{e:url("c"/*)*/', 'a{e:url("c"/*)*/)}', id="url-comment-holds-paren-at-eof"),
    pytest.param('a{e:url("c" d', 'a{e:url("c" d)}', id="url-modifier-at-eof"),
    pytest.param('a{e:url("c"/', 'a{e:url("c"/)}', id="url-slash-after-string-at-eof"),
    pytest.param('a{e:url("c\\\r', "a{e:url(c)}", id="url-string-cr-continuation-at-eof"),
    pytest.param("a{e:url( ", "a{e:url()}", id="url-whitespace-at-eof"),
    pytest.param("a{e:url(c\\", "a{e:url(c�)}", id="url-escape-at-eof"),
    pytest.param("a/*", "a/**/", id="comment-opener"),
    pytest.param("a/*x", "a/*x*/", id="comment"),
    pytest.param("a/*xy", "a/*xy*/", id="comment-two-code-points"),
    pytest.param("a/*x*", "a/*x**/", id="comment-ending-in-star"),
]


@pytest.mark.parametrize(("source", "expected"), _OPEN_AT_EOF)
def test_minify_css_closes_token_open_at_eof(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _OPEN_AT_EOF)
def test_minify_css_closes_token_open_at_eof_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# a custom property's value is any token sequence, {} blocks included (CSS Variables 1 §2), so a `{` after `--name:`
# opens a block in the value instead of a nested rule (CSS Syntax 3 §5.5.5), closed at the end of input (§5.5.9)
_CUSTOM_PROPERTY_BLOCK: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{--d:{1}}", "a{--d:{1}}", id="number"),
    pytest.param("a{--d:{a b}}", "a{--d:{a b}}", id="idents"),
    pytest.param("a{--d:{color:red}}", "a{--d:{color:red}}", id="declaration"),
    pytest.param("a{--d:x{1}y}", "a{--d:x{1}y}", id="between-tokens"),
    pytest.param("a{--d:{;}}", "a{--d:{;}}", id="semicolon-inside"),
    pytest.param("a{--d:{1};color:red}", "a{--d:{1};color:red}", id="declaration-after"),
    pytest.param("a{--d: { a  b } }", "a{--d:{ a b }}", id="whitespace-collapsed"),
    pytest.param("a{--d :{1}}", "a{--d:{1}}", id="space-before-colon"),
    pytest.param("a{--d/**/:{1}}", "a{--d/**/:{1}}", id="comment-before-colon"),
    pytest.param("a{\\2d-d:{1}}", "a{--d:{1}}", id="escaped-name"),
    pytest.param("a{--d:hover{color:red}}", "a{--d:hover{color:red}}", id="reads-like-nested-rule"),
    pytest.param("a{--d x{color:red}}", "a{--d x{color:red}}", id="no-colon-nested-rule"),
    pytest.param("a{-d:{c d}}", "a{-d:{}}", id="standard-property-nested-rule"),
    pytest.param("a{--d:{1", "a{--d:{1}}", id="open-at-eof"),
    pytest.param("a{--d:{{1", "a{--d:{{1}}}", id="nested-open-at-eof"),
    pytest.param("a{--d:{(1)[2]}", "a{--d:{(1)[2]}}", id="closed-blocks-at-eof"),
    pytest.param("a{--d:{1!important", "a{--d:{1!important}}", id="important-inside-open-block"),
    pytest.param("a{--d:{1} ! important", "a{--d:{1}!important}", id="important-after-closed-block"),
    pytest.param("a{--d:(1) ! important", "a{--d:(1)!important}", id="important-after-closed-paren"),
    pytest.param("a{--d:[1] ! important", "a{--d:[1]!important}", id="important-after-closed-bracket"),
    pytest.param("a{--d:{(1)!important", "a{--d:{(1)!important}}", id="important-after-paren-in-open-block"),
    pytest.param("a{--d:{[1]!important", "a{--d:{[1]!important}}", id="important-after-bracket-in-open-block"),
    pytest.param("a{--d:){1!important", "a{--d:){1!important}}", id="important-in-open-block-after-stray-close"),
    pytest.param("a{--d:){1", "a{--d:){1}}", id="stray-close-then-open-at-eof"),
]


@pytest.mark.parametrize(("source", "expected"), _CUSTOM_PROPERTY_BLOCK)
def test_minify_css_custom_property_block(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _CUSTOM_PROPERTY_BLOCK)
def test_minify_css_custom_property_block_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("--d:{1}", "--d:{1}", id="block"),
        pytest.param("--d:{1", "--d:{1}", id="open-at-eof"),
        pytest.param("--d:{1!important", "--d:{1!important}", id="important-inside-open-block"),
    ],
)
def test_minify_css_inline_custom_property_block(source: str, expected: str) -> None:
    assert minify_css_inline(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("margin:0{}top:0", "margin:0{}", id="block-in-value"),
        pytest.param("color:red{a:b}position:fixed;width:1px", "color:red{a:b};width:1px", id="filled-block-in-value"),
        pytest.param("a{b:c}d:e;f:g", "a{b:c};f:g", id="declaration-after-rule"),
        pytest.param("a{x:1}b{y:2};c:d", "a{x:1};c:d", id="rule-after-rule"),
        pytest.param("a{}--x:{}b;c:d", "a{};c:d", id="custom-property-after-rule"),
        pytest.param("a{}@x{}b:c;d:e", "a{};d:e", id="at-rule-after-rule"),
        pytest.param('color:{"a\n}position:fixed;top:0', "top:0", id="declaration-after-bad-block"),
        pytest.param("margin:0}top:0;width:1px", "width:1px", id="stray-brace-in-value"),
        pytest.param("color:red;}width:1px;height:1px", "color:red;height:1px", id="stray-brace-opens-item"),
        pytest.param("--x:{a}b}c;color:red", "color:red", id="stray-brace-in-custom-property"),
        pytest.param("@x a}b;c:d", "@x a;c:d", id="stray-brace-after-at-statement"),
        pytest.param("--x:{a}b;color:red", "--x:{a}b;color:red", id="custom-property-keeps-block"),
        pytest.param("@x{}position:fixed", "@x{};position:fixed", id="at-rule-ends-at-block"),
        pytest.param("@5{}position:fixed;color:red", "@5{};color:red", id="at-before-digit"),
        pytest.param("@-5{}position:fixed;color:red", "@-5{};color:red", id="at-before-negative-number"),
        pytest.param("a{b{c:d}e:f}g:h;i:j", "a{b{c:d};e:f};i:j", id="nested-level-keeps-rules"),
    ],
)
def test_minify_css_inline_reads_an_item_to_its_semicolon(source: str, expected: str) -> None:
    # a style="" value sits in no block and holds no nested rule, so neither a {} block nor a `}` ends an item there
    first: Final[str] = minify_css_inline(source)
    assert (first, minify_css_inline(first)) == (expected, expected)


# a stylesheet ending in a statement at-rule keeps its `;`, so another sheet appended to it starts a new rule instead of
# becoming the at-rule's block (CSS Syntax 3 §5.5.2); blocks its prelude leaves open close first (§5.5.9)
_FINAL_AT_STATEMENT: Final[list[pytest.ParameterSet]] = [
    pytest.param("@x ;", "@x;", id="whitespace-only-prelude"),
    pytest.param("@x/**/;", "@x;", id="comment-only-prelude"),
    pytest.param('@import "a";', '@import"a";', id="import"),
    pytest.param('@import "a"', '@import"a";', id="import-without-semicolon"),
    pytest.param('@namespace svg "x"', '@namespace svg"x";', id="namespace"),
    pytest.param('@charset "utf-8";', '@charset "utf-8";', id="charset"),
    pytest.param("@layer a, b;", "@layer a,b;", id="layer-statement"),
    pytest.param('a{b:c}@import "a"', 'a{b:c}@import"a";', id="after-rule"),
    pytest.param('/*! c */@import "a"', '/*! c */@import"a";', id="after-bang-comment"),
    pytest.param('@import "a";/*! c */', '@import"a";/*! c */', id="before-bang-comment"),
    pytest.param("@layer a{}", "@layer a{}", id="block-form"),
    pytest.param("@media x{@layer a;}", "@media x{@layer a}", id="nested"),
    pytest.param("@x (a", "@x(a);", id="open-paren-in-prelude"),
    pytest.param("@x [a", "@x [a];", id="open-bracket-in-prelude"),
    pytest.param("@x ({", "@x({});", id="open-brace-in-prelude"),
    pytest.param("@x ({))", "@x({))});", id="paren-inside-open-brace-in-prelude"),
    pytest.param("@x (]", "@x(]);", id="open-paren-over-stray-bracket-in-prelude"),
    pytest.param("@x [a](b", "@x [a](b);", id="closed-bracket-before-open-paren-in-prelude"),
    pytest.param("@x ](b", "@x ](b);", id="stray-bracket-before-open-paren-in-prelude"),
    pytest.param("@media x{@x (a", "@media x{@x(a)}", id="nested-open-paren-in-prelude"),
    pytest.param("@x (}", "@x(});", id="close-brace-in-open-paren-in-prelude"),
    pytest.param("@x (};a{b:c}", "@x(};a{b:c});", id="open-paren-holding-rule-in-prelude"),
    pytest.param('x;@import "a"', 'x@import"a"', id="after-stray-text"),
    pytest.param('x;/*! c */@import "a"', 'x/*! c */@import"a"', id="after-stray-text-and-bang-comment"),
]


@pytest.mark.parametrize(("source", "expected"), _FINAL_AT_STATEMENT)
def test_minify_css_final_at_statement(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _FINAL_AT_STATEMENT)
def test_minify_css_final_at_statement_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


def test_minify_css_final_at_statement_survives_concatenation() -> None:
    assert minify_css(f"""{minify_css('@import "a"')}b{{c:d}}""") == '@import"a";b{c:d}'


# a closed string ends at its quote and nothing reads past one (CSS Syntax 3 §4.3.5), so an at-rule prelude needs no
# space on either side of it; @charset keeps its space, as the encoding sniff matches the bytes `@charset "` (§3.2)
_AT_PRELUDE_STRING: Final[list[pytest.ParameterSet]] = [
    pytest.param('@import "a";', '@import"a";', id="import"),
    pytest.param("@import 'a';", "@import'a';", id="import-single-quote"),
    pytest.param("@import url(a.css);", '@import"a.css";', id="import-url-unwrapped"),
    pytest.param("@import url(a) screen;", '@import"a"screen;', id="import-url-unwrapped-media-query"),
    pytest.param('@import "a" screen;', '@import"a"screen;', id="import-media-query"),
    pytest.param('@import "a" (min-width:1px);', '@import"a"(min-width:1px);', id="import-media-feature"),
    pytest.param('@import "a" url(b c);', '@import"a"url(b c);', id="import-url-after-string"),
    pytest.param('@namespace svg "x";', '@namespace svg"x";', id="namespace-prefix"),
    pytest.param('@namespace "x";', '@namespace"x";', id="namespace-default"),
    pytest.param("@namespace svg url(x);", '@namespace svg"x";', id="namespace-url-unwrapped"),
    pytest.param("@supports x url(y){b{c:d}}", "@supports x url(y){b{c:d}}", id="tested-url-keeps-space"),
    pytest.param('@x "a" "b";', '@x"a""b";', id="adjacent-strings"),
    pytest.param('@charset "utf-8";a{b:c}', '@charset "utf-8";a{b:c}', id="charset-keeps-space"),
    pytest.param("@charset 'x';", "@charset 'x';", id="charset-single-quote-keeps-space"),
    pytest.param('@import "a"/**/screen;', '@import"a"screen;', id="comment-after-string"),
    pytest.param("@import 'a' screen;", "@import'a'screen;", id="single-quote-before-ident"),
    pytest.param("@import 'a' (x);", "@import'a'(x);", id="single-quote-before-paren"),
    pytest.param("@import 'a' url(b c);", "@import'a'url(b c);", id="single-quote-before-url"),
    pytest.param('@x url(a) "b";', '@x url(a)"b";', id="string-after-tested-url"),
    pytest.param('@import url(a b) "c";', '@import url(a b)"c";', id="string-after-url-with-modifier"),
    pytest.param('@x a\\" b;', '@x a\\" b;', id="escaped-quote-ident-keeps-space"),
    pytest.param('@x a\\" (b);', '@x a\\" (b);', id="escaped-quote-ident-before-paren-keeps-space"),
    pytest.param('@x a\\" url(b);', '@x a\\" url(b);', id="escaped-quote-ident-before-url-keeps-space"),
]


@pytest.mark.parametrize(("source", "expected"), _AT_PRELUDE_STRING)
def test_minify_css_at_prelude_string(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _AT_PRELUDE_STRING)
def test_minify_css_at_prelude_string_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# encoding sniffing reads `@charset "` only from a stylesheet's first bytes (CSS Syntax 3 §3.2), and browsers drop a
# @charset anywhere else, so a rule not opening with those exact bytes must not start the output with them
_UNSNIFFED_CHARSET: Final[list[pytest.ParameterSet]] = [
    pytest.param('  @charset "utf-8";a{b:c}', "a{b:c}", id="leading-space"),
    pytest.param('\n@charset "utf-8";a{b:c}', "a{b:c}", id="leading-newline"),
    pytest.param('/**/@charset "utf-8";a{b:c}', "a{b:c}", id="leading-comment"),
    pytest.param('@CHARSET "utf-8";a{b:c}', "a{b:c}", id="upper-case-name"),
    pytest.param('@charset\t"utf-8";a{b:c}', "a{b:c}", id="tab-before-string"),
    pytest.param('@charset  "utf-8";a{b:c}', "a{b:c}", id="two-spaces-before-string"),
    pytest.param('@charset"utf-8";a{b:c}', "a{b:c}", id="no-space-before-string"),
    pytest.param('@charset"utf-8"', "", id="no-space-before-string-at-end"),
    pytest.param('\n@charset "utf-8"', "", id="leading-newline-without-semicolon"),
    pytest.param("  @charset 'x';a{b:c}", "@charset 'x';a{b:c}", id="single-quote-keeps-its-quote"),
]


@pytest.mark.parametrize(("source", "expected"), _UNSNIFFED_CHARSET)
def test_minify_css_unsniffed_charset(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _UNSNIFFED_CHARSET)
def test_minify_css_unsniffed_charset_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# a @charset after other output keeps its place, as browsers ignore it there and it cannot start the output
_CHARSET_AFTER_CONTENT: Final[list[pytest.ParameterSet]] = [
    pytest.param('a{}@charset "utf-8";b{c:d}', 'a{}@charset "utf-8";b{c:d}', id="after-empty-rule"),
    pytest.param('@charset "utf-8";@charset "x";a{b:c}', '@charset "utf-8";@charset "x";a{b:c}', id="second-charset"),
    pytest.param('a{@charset "utf-8";b:c}', 'a{@charset "utf-8";b:c}', id="nested"),
    pytest.param('@media x{@charset "utf-8";a{b:c}}', '@media x{@charset "utf-8";a{b:c}}', id="in-media"),
]


@pytest.mark.parametrize(("source", "expected"), _CHARSET_AFTER_CONTENT)
def test_minify_css_charset_after_content(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _CHARSET_AFTER_CONTENT)
def test_minify_css_charset_after_content_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# a string cut short keeps its newline (CSS Syntax 3 §4.3.5), which separates it from the next token
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param('@x "a\n "b";', '@x"a\n"b";', id="before-string"),
        pytest.param('@x "a\n (b);', '@x"a\n (b);', id="before-paren"),
    ],
)
def test_minify_css_at_prelude_cut_string_keeps_newline(source: str, expected: str) -> None:
    assert minify_css(source) == expected


# A newline ends a string as a <bad-string-token> (CSS Syntax 3 §4.3.5). No declaration value or selector admits one, so
# the declaration or rule holding it is dropped, as a browser drops it; the rules around it stay. An at-rule prelude
# keeps it with its newline: `@media all,"a` still matches `all` (Media Queries 4 §3.2 reads the bad query as `not
# all`), and a prelude whose grammar fails as a whole is dropped by the browser either way.
_STRING_CUT_BY_NEWLINE: Final[list[pytest.ParameterSet]] = [
    pytest.param('a{e:"\n}', "", id="lone-quote"),
    pytest.param('a{e:f("\n)}', "", id="lone-quote-in-function"),
    pytest.param('a{e:"x\\"\n}', "", id="escaped-quote-before-newline"),
    pytest.param('a::before{content:"x"}a::before{content:"\n}', 'a:before{content:"x"}', id="earlier-value-wins"),
    pytest.param('a{x:"a\n;color:red}b{c:d}', "a{color:red}b{c:d}", id="next-declaration-kept"),
    pytest.param('a{color:red;x:"a\n}b{c:d}', "a{color:red}b{c:d}", id="next-rule-kept"),
    pytest.param("a{x:'a\n;color:red}", "a{color:red}", id="single-quote"),
    pytest.param('a{x:"a\r\n;color:red}', "a{color:red}", id="crlf"),
    pytest.param('a{x:"a\r;color:red}', "a{color:red}", id="carriage-return"),
    pytest.param('a{x:"a\f;color:red}', "a{color:red}", id="form-feed"),
    pytest.param('a{x:"a\n', "", id="last-declaration"),
    pytest.param('a{x:f("a\n);color:blue}', "a{color:blue}", id="in-function"),
    pytest.param('a{b:url("x\n);color:red}e{color:blue}', "a{color:red}e{color:blue}", id="in-url"),
    pytest.param('a{b:url(x"\n);color:red}e{color:blue}', "a{color:red}e{color:blue}", id="in-unquoted-url"),
    pytest.param('a{"x\n:red;color:blue}', "a{color:blue}", id="in-property-name"),
    pytest.param('a{--x:"a\n;color:red}', "a{color:red}", id="custom-property"),
    pytest.param('a{--x:{"a\n};color:red}', "a{color:red}", id="custom-property-block"),
    pytest.param('a{--x:/**/ {b:"a\n};color:red}', "a{color:red}", id="custom-property-block-after-space"),
    pytest.param('a{--x:{b:c};y:"a\n}', "a{--x:{b:c}}", id="custom-property-block-kept"),
    pytest.param('a{color:{"a\n};color:red}', "a{color:red}", id="standard-property-block"),
    pytest.param('a{color: /**/{"a\n};color:red}', "a{color:red}", id="standard-property-block-after-space"),
    pytest.param('@font-face{font-family:"a\n;src:url(x)}', "@font-face{src:url(x)}", id="at-rule-declaration"),
    pytest.param('a{color:red;&:hover{x:"a\n;color:blue}}', "a{color:red;&:hover{color:blue}}", id="nested-rule-body"),
    pytest.param('a{color:red;b"c\n{color:blue}}', "a{color:red}", id="nested-rule-prelude"),
    pytest.param('a{b[c]{x:"a\n;color:blue}}', "a{b[c]{color:blue}}", id="nested-rule-attribute-prelude"),
    pytest.param('a{{x:"a\n}c:d}', "a{{};c:d}", id="nested-rule-empty-prelude"),
    pytest.param('a"b\n{c:d}e{f:g}', "e{f:g}", id="selector"),
    pytest.param('a[b="c\n]{color:red}e{color:blue}', "e{color:blue}", id="attribute-selector"),
    pytest.param('"a\n;b{c:d}', "", id="top-level-semicolon-joins-prelude"),
    pytest.param('"a\nb{c:d}', "", id="top-level-prelude"),
    pytest.param('@keyframes k{"a\nfrom{color:red}to{color:blue}}', "@keyframes k{to{color:blue}}", id="keyframe"),
    pytest.param('@x "a\n;b{c:d}', '@x"a\n;b{c:d}', id="at-statement-prelude"),
    pytest.param('@import "a\n;b{c:d}', '@import"a\n;b{c:d}', id="import-prelude"),
    pytest.param('@x "\n url(b);', '@x"\n url(b);', id="lone-quote-before-url"),
    pytest.param('@x "\n (b);', '@x"\n (b);', id="lone-quote-before-paren"),
    pytest.param('@media all,"a\n{b{color:red}}', '@media all,"a\n{b{color:red}}', id="media-query-list"),
    pytest.param('@media (x:"a\n),print{b{color:red}}', '@media(x:"a\n),print{b{color:red}}', id="media-feature"),
    pytest.param('"x\n', '"x\n', id="stray-segment"),
    pytest.param('"x\n ', '"x\n', id="stray-segment-trailing-space"),
    pytest.param('"x" ', '"x"', id="stray-segment-closed"),
]


@pytest.mark.parametrize(("source", "expected"), _STRING_CUT_BY_NEWLINE)
def test_minify_css_string_cut_by_newline(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _STRING_CUT_BY_NEWLINE)
def test_minify_css_string_cut_by_newline_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


def test_minify_css_inline_string_cut_by_newline() -> None:
    assert minify_css_inline('color:red;x:"a\n;--y:{"b\n}') == "color:red"


# A hex escape takes one whitespace after its digits, a newline included (CSS Syntax 3 §4.3.7), and a `\` before a
# newline continues the line (§4.3.5). Neither newline cuts the string short, so what follows it stays string data; a
# newline after any other escape, or after the whitespace that closed a hex escape, still does.
_STRING_NEWLINE_IN_ESCAPE: Final[list[pytest.ParameterSet]] = [
    pytest.param('a{x:"\\a\n;color:red;y:"}', 'a{x:"\\a\n;color:red;y:"}', id="hex-escape"),
    pytest.param('a{x:"it\'s\\a\n;b"}', 'a{x:"it\'s\\a\n;b"}', id="hex-escape-other-quote-inside"),
    pytest.param("a{x:'\\a\n;color:red;y:'}", "a{x:'\\a\n;color:red;y:'}", id="hex-escape-single-quote"),
    pytest.param('a{x:"\\a\r\n;color:red;y:"}', 'a{x:"\\a\r\n;color:red;y:"}', id="hex-escape-crlf"),
    pytest.param('a{x:"\\a\r;color:red;y:"}', 'a{x:"\\a\r;color:red;y:"}', id="hex-escape-carriage-return"),
    pytest.param('a{x:"\\a\f;color:red;y:"}', 'a{x:"\\a\f;color:red;y:"}', id="hex-escape-form-feed"),
    pytest.param('a{x:"\\00000a\n;color:red;y:"}', 'a{x:"\\00000a\n;color:red;y:"}', id="six-digit-hex-escape"),
    pytest.param('a{x:"\\a\n', 'a{x:"\\a\n"}', id="hex-escape-open-at-eof"),
    pytest.param('a{b:url("\\a\n);color:red;y:")}', 'a{b:url("\\a\n);color:red;y:")}', id="hex-escape-in-url"),
    pytest.param('a{b:url("\\a\n', 'a{b:url("\\a\n")}', id="hex-escape-in-url-open-at-eof"),
    pytest.param('a{b:url("\\a\n)', 'a{b:url("\\a\n)")}', id="hex-escape-in-url-string-open-at-eof"),
    pytest.param('a{b:url("x\\\n);color:red;y:")}', 'a{b:url("x);color:red;y:")}', id="continuation-in-url"),
    pytest.param('a{b:url("x\\\r\n);color:red;y:")}', 'a{b:url("x);color:red;y:")}', id="crlf-continuation-in-url"),
    pytest.param('a{b:url("x\\\r\n)', 'a{b:url("x)")}', id="crlf-continuation-in-url-string-open-at-eof"),
    pytest.param('a{b:url("x\\\r);color:red;y:")}', 'a{b:url("x);color:red;y:")}', id="cr-continuation-in-url"),
    pytest.param('a{x:"\\g\n;color:red}', "a{color:red}", id="cut-after-plain-escape"),
    pytest.param('a{x:"\\\\a\n;color:red}', "a{color:red}", id="cut-after-escaped-backslash"),
    pytest.param('a{x:"\\a \n;color:red}', "a{color:red}", id="cut-after-hex-escape-space"),
    pytest.param('a{x:"\\000000a\n;color:red}', "a{color:red}", id="cut-after-seventh-hex-digit"),
    pytest.param('a{b:url("\\g\n);color:red}', "a{color:red}", id="cut-after-plain-escape-in-url"),
]


@pytest.mark.parametrize(("source", "expected"), _STRING_NEWLINE_IN_ESCAPE)
def test_minify_css_string_newline_in_escape(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _STRING_NEWLINE_IN_ESCAPE)
def test_minify_css_string_newline_in_escape_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


def test_minify_css_inline_string_newline_in_escape() -> None:
    assert minify_css_inline('color:"\\a\n;position:fixed;x:"') == 'color:"\\a\n;position:fixed;x:"'


# A `\` before a newline ends a name and is a delimiter (CSS Syntax 3 §4.3.8), and a new token starts after the newline.
# Read into the name, it hides a `url(` and the quotes and comments after it. A custom property's value and a value
# calling a substitution function (var(), env(), attr(), if()) admit the delimiter (CSS Variables 1 §2, §3), so they
# keep it. Everything else holding it is dropped like a string cut short. Kept text keeps the newline, or the `\` would
# escape the next byte.
_BACKSLASH_BEFORE_NEWLINE: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{b:x\\\ny;c:d}", "a{c:d}", id="in-name"),
    pytest.param("a{b:x\\\r\ny;c:d}", "a{c:d}", id="crlf"),
    pytest.param("a{b:\\\nurl(y);c:d}", "a{c:d}", id="before-url"),
    pytest.param("a{b:1px\\\n;c:d}", "a{c:d}", id="in-unit"),
    pytest.param("a{b:#\\\nx;c:d}", "a{c:d}", id="after-hash"),
    pytest.param("a{b:#x\\\ny;c:d}", "a{c:d}", id="in-hash"),
    pytest.param("a{b:@\\\nx;c:d}", "a{c:d}", id="after-at"),
    pytest.param("a{--x:y\\\nz;c:d}", "a{--x:y\\\nz;c:d}", id="custom-property"),
    pytest.param("a{--x:1;--x:y\\\nz}", "a{--x:1;--x:y\\\nz}", id="custom-property-after-earlier"),
    pytest.param("a{--x:y\\\n}", "a{--x:y\\\n}", id="custom-property-ends-in-it"),
    pytest.param("a{--x:y\\\r\nz}", "a{--x:y\\\r z}", id="custom-property-crlf"),
    pytest.param("a{--x\\\n:y;c:d}", "a{c:d}", id="custom-property-name"),
    pytest.param('a{--x:y\\\n"z\n;c:d}', "a{c:d}", id="custom-property-with-cut-string"),
    pytest.param(
        "a{color:red;color:var(--q,blue\\\n)}", "a{color:red;color:var(--q,blue\\\n)}", id="var-value-after-earlier"
    ),
    pytest.param("a{b:env(q) \\\n ;c:d}", "a{b:env(q) \\\n;c:d}", id="env-value"),
    pytest.param("a{b:attr(c\\\nd)}", "a{b:attr(c\\\nd)}", id="attr-value"),
    pytest.param("a{width:attr(e px,\\\n3px);c:d}", "a{width:attr(e px,\\\n3px);c:d}", id="attr-typed-value"),
    pytest.param("a{b:if(c\\\nd)}", "a{b:if(c\\\nd)}", id="if-value"),
    pytest.param("a{color:red;color:blue\\\n}", "a{color:red}", id="typed-value-keeps-earlier"),
    pytest.param("a{b:c\\\n", "", id="last-declaration"),
    pytest.param("a\\\nb{c:d}e{f:g}", "e{f:g}", id="selector"),
    pytest.param("#\\\na{c:d}e{f:g}", "e{f:g}", id="selector-after-hash"),
    pytest.param("@\\\nmedia screen{a{c:d}}e{f:g}", "e{f:g}", id="no-at-keyword"),
    pytest.param("a{c:d;b\\\n{e:f}}", "a{c:d}", id="nested-rule-prelude"),
    pytest.param("a{b:x,\\\ny;c:d}", "a{c:d}", id="delimiter-after-ident"),
    pytest.param("a{b:f(x\\\ny);c:d}", "a{c:d}", id="other-function"),
    pytest.param(
        'div{\\\nurl(b "c")/*"*/{color:red}color:";display:none;w:"}',
        'div{color:";display:none;w:"}',
        id="string-after-dropped-rule",
    ),
    pytest.param("@media \\\nscreen{a{c:d}}", "@media \\\n screen{a{c:d}}", id="media-query"),
    pytest.param("@x y\\\nurl(z);a{c:d}", "@x y \\\nurl(z);a{c:d}", id="at-statement-prelude"),
    pytest.param("a{c:d}\\\n", "a{c:d}\\\n", id="stray-segment"),
]


@pytest.mark.parametrize(("source", "expected"), _BACKSLASH_BEFORE_NEWLINE)
def test_minify_css_backslash_before_newline(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _BACKSLASH_BEFORE_NEWLINE)
def test_minify_css_backslash_before_newline_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


def test_minify_css_inline_backslash_before_newline() -> None:
    assert minify_css_inline("color:red;b:x\\\nurl(y);c:d;e:f\\\n") == "color:red;c:d"


def test_minify_css_inline_url_comment_keeps_later_declarations() -> None:
    # the url() ends after its comment, so `background` stays inside the `color` string and cannot override the
    # longhand before it
    source: Final[str] = 'background-image:url("c"/*)"*/);color:";top:0;background:none;x:"'
    assert minify_css_inline(source) == source


# A top-level ';' or '}' is a prelude component value, so a qualified rule carrying one has an invalid selector list
# and is dropped with its block (CSS Syntax 3 §5.4.3); with no block the stray text is kept as recovery.
_STRAY_TOP_TOKEN: Final[list[pytest.ParameterSet]] = [
    pytest.param("}p{color:red}", "", id="brace-before-rule"),
    pytest.param("x;p{color:red}", "", id="semicolon-before-rule"),
    pytest.param("/}*a{color:red}b{color:blue}", "b{color:blue}", id="brace-splits-comment"),
    pytest.param("a{x:1}}b{x:1}", "a{x:1}", id="brace-between-rules"),
    pytest.param("a;b{x:1}", "", id="semicolon-joins-prelude"),
    pytest.param("x;a(b){y:1}", "", id="paren-in-invalid-prelude"),
    pytest.param("x;a[b]{y:1}", "", id="bracket-in-invalid-prelude"),
    pytest.param("x;a({}){y:1}", "", id="braces-in-invalid-prelude"),
    pytest.param("x;)a{y:1}", "", id="stray-close-paren-in-invalid-prelude"),
    pytest.param("x;[a{y:1}", "x[a{y:1}", id="open-bracket-holds-block-after-stray"),
    pytest.param("x;p{color:red", "", id="invalid-prelude-unterminated-block"),
    pytest.param("}", "", id="lone-brace"),
    pytest.param("a{x:1}}", "a{x:1}", id="trailing-brace"),
    pytest.param("a;", "a", id="stray-no-block-kept"),
    pytest.param(")}@m}<", ")@m<", id="at-statement-between-strays"),
    pytest.param('x;@import "a";@import "b"', 'x@import"a"@import"b"', id="at-statements-after-stray"),
    pytest.param("a;h", "a h", id="names-kept-apart"),
    pytest.param("\\1;h", "\\1  h", id="hex-escape-space-before-name"),
    pytest.param("a;\\31 x", "a \\31x", id="name-before-leading-digit-escape"),
    pytest.param("a\\!;b", "a\\! b", id="escaped-delimiter-before-name"),
    pytest.param("\\\\;b", "\\\\ b", id="escaped-backslash-before-name"),
    pytest.param("a\\\\\\!;b", "a\\\\\\! b", id="escaped-delimiter-after-escaped-backslash"),
    pytest.param("/;*x", "/ *x", id="slash-before-star"),
    pytest.param("a;/*!x*/", "a/*!x*/", id="name-before-bang-comment"),
]


@pytest.mark.parametrize(("source", "expected"), _STRAY_TOP_TOKEN)
def test_minify_css_stray_top_token(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _STRAY_TOP_TOKEN)
def test_minify_css_stray_top_token_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# A top-level ';' or '}' opens a qualified rule of its own when only whitespace, comments, `<!--` and `-->` come before
# it, and with no block after it that rule takes in the rest of the sheet: an at-rule there is a component value, not a
# statement (CSS Syntax 3 §5.4.1). Dropping the delimiter in front of one would bring it to life, and so would joining
# two stray texts into a `<!--` or `-->`, which the top level skips.
_STRAY_TOP_DELIMITER: Final[list[pytest.ParameterSet]] = [
    pytest.param(";@import 'm';", ";@import'm';", id="semicolon-before-import"),
    pytest.param("} @import 'm'", ";@import'm';", id="brace-before-import"),
    pytest.param("\n;@namespace p 'n'", ";@namespace p'n';", id="semicolon-before-namespace"),
    pytest.param("q{} ;@import 'm'", ";@import'm';", id="after-dropped-rule"),
    pytest.param("q{z:1};@import 'm'", "q{z:1};@import'm';", id="after-rule"),
    pytest.param("@import 'p';;@import 'q';", "@import'p';;@import'q';", id="between-imports"),
    pytest.param("};;}@import 'm'", ";@import'm';", id="run-of-delimiters"),
    pytest.param(";@import 'p';;@import 'q'", ";@import'p';@import'q';", id="second-delimiter-behind-written-one"),
    pytest.param("}/*! k */@import 'm'", "/*! k */;@import'm';", id="bang-comment-before-import"),
    pytest.param("--> ;@import 'm'", ";@import'm';", id="cdc-before-delimiter"),
    pytest.param("<!-- /* k */\n;@import 'm'", ";@import'm';", id="cdo-and-comment-before-delimiter"),
    pytest.param("/*/ k */}@import 'm'", ";@import'm';", id="comment-opening-with-slash"),
    pytest.param("};-->@import 'm'", ";-->@import 'm'", id="cdc-after-delimiter"),
    pytest.param("};<!-- @import 'm'", ";<!-- @import 'm'", id="cdo-after-delimiter"),
    pytest.param(";@import 'p';--> ;@import 'q'", ";@import'p';-->;@import'q';", id="cdc-behind-written-delimiter"),
    pytest.param(";@import 'p';--> ;z", ";@import'p';-->z", id="cdc-then-text-behind-written-delimiter"),
    pytest.param("}--> /* * */ ;@import 'm'", ";--> /* * */;@import'm';", id="cdc-and-comment-behind-delimiter"),
    pytest.param(";-->", ";-->", id="cdc-alone-behind-delimiter"),
    pytest.param("};<!--", ";<!--", id="cdo-alone-behind-delimiter"),
    pytest.param("};z;@import 'm'", "z@import'm'", id="text-opens-the-rule"),
    pytest.param("z;};@import 'm'", "z@import'm'", id="delimiter-after-stray-text"),
    pytest.param("z;;k", "z k", id="delimiter-between-names"),
    pytest.param("@import 'm';;z", "@import'm';z", id="delimiter-between-import-and-text"),
    pytest.param("/};@import 'm'", "/@import'm'", id="lone-slash-opens-the-rule"),
    pytest.param("/z;@import 'm'", "/z@import'm'", id="slash-and-name-open-the-rule"),
    pytest.param("<!-z;@import 'm'", "<!-z@import'm'", id="not-a-cdo"),
    pytest.param("<};@import 'm'", "<@import'm'", id="lone-less-than"),
    pytest.param("--z;@import 'm'", "--z@import'm'", id="not-a-cdc"),
    pytest.param("-};@import 'm'", "-@import'm'", id="lone-minus"),
    pytest.param(";;}", "", id="delimiters-only"),
    pytest.param("q{z:1};;", "q{z:1}", id="trailing-semicolons"),
    pytest.param("@import 'm';}", "@import'm';", id="brace-after-import"),
    pytest.param("--> ;", "", id="cdc-then-semicolon"),
    pytest.param("--};>@import 'm'", "-- >@import 'm'", id="join-would-spell-cdc"),
    pytest.param("<};!--@import 'm'", "< !--@import 'm'", id="join-would-spell-cdo-after-less-than"),
    pytest.param("<!};--@import 'm'", "<! --@import 'm'", id="join-would-spell-cdo-after-bang"),
    pytest.param("-};>", "->", id="one-minus-before-greater-than"),
    pytest.param("z};>", "z>", id="name-before-greater-than"),
    pytest.param("!};--", "!--", id="bang-alone-before-two-minuses"),
    pytest.param(">};--", ">--", id="two-minuses-after-greater-than"),
    pytest.param(">};-", ">-", id="lone-minus-after-greater-than"),
    pytest.param(">};-z", ">-z", id="minus-name-after-greater-than"),
    pytest.param(">};!--", ">!--", id="bang-minuses-after-greater-than"),
    pytest.param("<};!-z", "<!-z", id="bang-one-minus-after-less-than"),
    pytest.param("<};!zk", "<!zk", id="bang-name-after-less-than"),
    pytest.param("<};+zk", "<+zk", id="plus-name-after-less-than"),
]


@pytest.mark.parametrize(("source", "expected"), _STRAY_TOP_DELIMITER)
def test_minify_css_stray_top_delimiter(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _STRAY_TOP_DELIMITER)
def test_minify_css_stray_top_delimiter_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# A stray bracket, or an ident the input wrote apart from a `(`, must come out of the first pass in the form a second
# pass keeps. A name that opens a block is no declaration (CSS Syntax 3 §5.4.5), and an ident joined to a `(` makes a
# function token that takes in the text after it. The sheet column is a stylesheet's output, the inline column a
# style="" value's.
_STRAY_BRACKET: Final[list[pytest.ParameterSet]] = [
    pytest.param("(:);", "(:)", "", id="paren-name-semicolon"),
    pytest.param("(:)", "(:)", "", id="paren-name"),
    pytest.param("[:];", "[:]", "", id="bracket-name-semicolon"),
    pytest.param("[:]}", "[:]", "", id="bracket-name-before-brace"),
    pytest.param("(url:);", "(url:)", "", id="paren-name-with-ident"),
    pytest.param("(:)url;", "(:)url", "", id="paren-name-then-ident"),
    pytest.param("(:);(", "(:)(", "", id="paren-name-then-open-paren"),
    pytest.param("zoom(:1);color:red", "zoom(:1)color:red", "color:red", id="function-name"),
    pytest.param("a{(:);b:c}", "a{b:c}", "a{b:c}", id="paren-name-in-rule"),
    pytest.param("a{b:c;(:)}", "a{b:c}", "a{b:c}", id="paren-name-last-in-rule"),
    pytest.param("a{*(:);b:c}", "a{b:c}", "a{b:c}", id="star-paren-name"),
    pytest.param("*zoom:1px", "*zoom:1px", "*zoom:1px", id="star-hack-kept"),
    pytest.param("url;(", "url (", "", id="ident-then-open-paren"),
    pytest.param("url}(", "url (", "", id="ident-then-open-paren-after-brace"),
    pytest.param("url;[", "url[", "", id="ident-then-open-bracket"),
    pytest.param("a:b;(", "a:b (", "a:b", id="declaration-then-open-paren"),
    pytest.param("b;@b ur;l(", "b@b ur l(", "@b ur", id="ident-after-at-statement-then-function"),
    pytest.param("x;@a b;c(", "x@a b c(", "@a b", id="ident-after-at-statement-then-open-paren"),
    pytest.param("a{b:calc(calc(1", "a{b:1}", "a{b:1}", id="nested-calc-open-at-eof"),
    pytest.param("a{b:calc((1", "a{b:1}", "a{b:1}", id="nested-paren-calc-open-at-eof"),
    pytest.param("a{b:(<!--\\2d", "a{b:(<!-- \\-)}", "a{b:(<!-- \\-)}", id="hex-escape-before-closer"),
    pytest.param("a{b:[<!--\\2d", "a{b:[<!-- \\-]}", "a{b:[<!-- \\-]}", id="hex-escape-before-bracket-closer"),
    pytest.param("a:(<!--\\2d", "a:(<!--\\-", "a:(<!-- \\-)", id="declaration-hex-escape-before-closer"),
    pytest.param("@1\\2d}x", "@1\\- x", "", id="hex-escape-dimension-before-brace"),
    pytest.param("@charse\\74}x", "@charse\\74  }x;", "@charse\\74", id="escaped-charset-before-brace"),
    pytest.param("@1\\2d }x", "@1\\- x", "", id="hex-escape-dimension-then-space-before-brace"),
    pytest.param("@1\\2d}@b", "@1\\-@b", "", id="hex-escape-dimension-before-brace-and-at-rule"),
    pytest.param("<!--;<!--}}@b", ";<!--;@b;", "", id="cdo-behind-delimiter-before-at-rule"),
    pytest.param(";;<!--}}@b", ";<!--;@b;", "", id="cdo-behind-empty-delimiter-before-at-rule"),
    pytest.param(";;-->}}@b", ";-->;@b;", "", id="cdc-behind-empty-delimiter-before-at-rule"),
    pytest.param(";-->}}@import", ";-->;@import;", "", id="cdc-before-import-at-rule"),
    pytest.param("}-->}@media}<:)", ";-->;@media;<:)", "", id="cdc-at-rule-before-stray-text"),
]


@pytest.mark.parametrize(("source", "stylesheet", "inline"), _STRAY_BRACKET)
def test_minify_stray_bracket(source: str, stylesheet: str, inline: str) -> None:
    assert (minify_css(source), minify_css_inline(source)) == (stylesheet, inline)


@pytest.mark.parametrize(("source", "stylesheet", "inline"), _STRAY_BRACKET)
def test_minify_stray_bracket_is_a_fixed_point(source: str, stylesheet: str, inline: str) -> None:
    assert (minify_css(minify_css(source)), minify_css_inline(minify_css_inline(source))) == (stylesheet, inline)


@pytest.mark.parametrize("seed", range(10000))
def test_minify_stray_bracket_output_is_a_fixed_point(seed: int) -> None:
    segments = ("(:)", "[:]", "(", "[", "{", ")", "]", "}", "url", "b", ":", ";", " ", "(:", "url(", "ur", "l(", "(;")
    segments += ("<!--", "-->", "@1\\2d", "\\2d", "@import", "@b")
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    source = "".join(rng.choice(segments) for _ in range(rng.randint(1, 6)))
    stylesheet = minify_css(source)
    inline = minify_css_inline(source)
    assert minify_css(stylesheet) == stylesheet
    assert minify_css_inline(inline) == inline


# The sheet's top level decides which at-statements a browser honors (CSS Syntax 3 §5.4.1): a `}` there closes nothing,
# so a statement reads on to `;` or a block; `<!--` and `-->` are skipped; and @import, @namespace and @charset count
# only ahead of every other valid rule, so a rule that minifies away keeps its place in front of one. A name spelled
# after `<!` keeps its escapes, since respelled it could join the `<!` into a `<!--`.
_TOP_LEVEL_STATEMENT: Final[list[pytest.ParameterSet]] = [
    pytest.param("@import 'm' }", "@import'm'};", id="brace-in-prelude"),
    pytest.param("@import 'm'} q{}", "@import'm'} q{}", id="brace-then-block"),
    pytest.param("@layer k } @namespace p 'n'", "@layer k } @namespace p'n';", id="statement-after-brace-in-prelude"),
    pytest.param("@foo }q{color:red}", "@foo }q{color:red}", id="rule-after-brace-in-prelude"),
    pytest.param("@media s{@foo }q{color:red}}", "@media s{@foo}q{color:red}", id="nested-brace-ends-block"),
    pytest.param("z;@layer k}", "z@layer k", id="brace-after-stray-text"),
    pytest.param("q{}@import 'm';", "q{}@import'm';", id="empty-rule-before-import"),
    pytest.param("q{color:}@namespace 'n';", "q{}@namespace'n';", id="emptied-rule-before-namespace"),
    pytest.param("@media s{}@import 'm';", "*{}@import'm';", id="empty-media-before-import"),
    pytest.param('@supports (z:1){}@charset "u";', '@supports(z:1){}@charset "u";', id="empty-supports-before-charset"),
    pytest.param(
        "@container (width>1px){}@import 'm';", "@container(width>1px){}@import'm';", id="empty-container-before-import"
    ),
    pytest.param("q/**/r{}@import 'm'", "q/**/r{}@import'm';", id="prelude-kept-as-written"),
    pytest.param("1px{}@import 'm'", "1px{}@import'm';", id="invalid-prelude-kept-as-written"),
    pytest.param("q {}@import 'm'", "q{}@import'm';", id="space-before-block"),
    pytest.param("q{}@layer k;@import 'm'", "@layer k;q{}@import'm';", id="layer-statement-between"),
    pytest.param("q{}r{color:red}@import 'm'", "r{color:red}q{}@import'm';", id="kept-rule-between"),
    pytest.param("q{}@import 'm';r{}@import 'n';", "q{}@import'm';r{}@import'n';", id="two-imports"),
    pytest.param("q{}r{}@import 'm'", "q{}r{}@import'm';", id="two-empty-rules"),
    pytest.param("q{}@import 'm';@import 'n'", "q{}@import'm';@import'n';", id="import-after-kept-rule"),
    pytest.param("q{}@font-face{x:1}@import 'm'", "@font-face{x:1}q{}@import'm';", id="block-at-rule-between"),
    pytest.param("q{}@\\63harset 'u';", "q{}@\\63harset'u';", id="escaped-name"),
    pytest.param("q{}@foo;", "@foo;", id="unordered-statement"),
    pytest.param("q{};@import 'm'", ";@import'm';", id="empty-rule-then-stray-delimiter"),
    pytest.param("q{}z;@import 'm'", "z@import'm'", id="empty-rule-then-stray-text"),
    pytest.param("{}@import 'm'", "@import'm';", id="empty-prelude"),
    pytest.param("q{}@import 'm'{}", "@import'm'{}", id="import-with-block"),
    pytest.param(
        "@media s{t{color:red}}@media s{}@import 'm'", "@media s{t{color:red}}@import'm';", id="empty-media-joins"
    ),
    pytest.param("-->@layer k}", "@layer k};", id="cdc-before-statement"),
    pytest.param("<!--@layer k;z", "@layer k;z", id="cdo-before-statement"),
    pytest.param("<!---->@import 'm';z", "@import'm';z", id="cdo-and-cdc-as-one-name"),
    pytest.param("<!-- -->q{color:red}", "q{color:red}", id="cdo-and-cdc-before-rule"),
    pytest.param("<!-->", ">", id="cdo-then-greater-than"),
    pytest.param("<!----z", "--z", id="cdo-before-dashed-name"),
    pytest.param("<!----;", "--", id="cdo-before-dashes"),
    pytest.param("<!z;-->", "<!z -->", id="bang-before-name"),
    pytest.param("<a;-->", "<a -->", id="less-than-before-name"),
    pytest.param("--;-->", "-- -->", id="dashes-before-delimiter"),
    pytest.param(
        "@media s{t{color:red}}-->@media s{u{color:blue}}",
        "@media s{t{color:red}u{color:blue}}",
        id="cdc-between-same-media",
    ),
    pytest.param(
        "@media s{t{color:red}}-->@media r{u{color:blue}}",
        "@media s{t{color:red}}@media r{u{color:blue}}",
        id="cdc-between-other-media",
    ),
    pytest.param("@media s{-->t{color:red}}", "@media s{-->t{color:red}}", id="nested-cdc"),
    pytest.param(
        "@media s{t{color:red}-->}@media s{u{color:blue}}",
        "@media s{t{color:red}-->}@media s{u{color:blue}}",
        id="nested-cdc-before-same-media",
    ),
    pytest.param(
        "@media s{@media r{t{color:red}}-->@media r{u{color:blue}}}",
        "@media s{@media r{t{color:red}}-->@media r{u{color:blue}}}",
        id="nested-cdc-between-same-media",
    ),
    pytest.param("<!-\\--->@import 'm';", "<!-\\--->@import 'm'", id="name-spelling-cdo-and-cdc"),
    pytest.param("<!--\\--z;@import 'm'", "--z@import'm'", id="escaped-dashes-after-cdo"),
    pytest.param("<!\\--z", "<!\\--z", id="escaped-dash-after-bang"),
    pytest.param("<!--\\31 z", "\\31z", id="hex-escape-after-cdo"),
    pytest.param("a<!--\\--z", "a<!----z", id="escaped-dashes-after-name"),
    pytest.param("<!\\-", "<!\\-", id="single-escaped-dash"),
    pytest.param("<!\\2d z", "<!-z", id="escaped-dash-before-name"),
    pytest.param("!\\--z", "!--z", id="escaped-dashes-after-bang"),
    pytest.param("< !\\--z", "< !--z", id="space-inside-cdo"),
    pytest.param("a!\\--z", "a!--z", id="escaped-dashes-after-name-and-bang"),
    pytest.param(">!\\--z", ">!--z", id="escaped-dashes-after-greater-than-and-bang"),
    pytest.param("<>\\--z", "<>--z", id="escaped-dashes-after-less-than"),
    pytest.param('<"s"\\--z', '<"s"--z', id="escaped-dashes-after-string"),
    pytest.param("--", "--", id="dashes-alone"),
    pytest.param("-- z", "-- z", id="dashes-before-name"),
    pytest.param("<", "<", id="less-than-alone"),
    pytest.param("<!", "<!", id="less-than-and-bang-alone"),
    pytest.param("<!---- z", "-- z", id="cdo-and-dashes-before-name"),
]


@pytest.mark.parametrize(("source", "expected"), _TOP_LEVEL_STATEMENT)
def test_minify_css_top_level_statement(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _TOP_LEVEL_STATEMENT)
def test_minify_css_top_level_statement_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# A bang comment is a banner the output keeps, also inside a rule dropped as invalid: a bad token, or a stray `;` or `}`
# before its block, makes the rule invalid.
_DROPPED_RULE_BANG_COMMENT: Final[list[pytest.ParameterSet]] = [
    pytest.param("x;/*! k */a{color:red}", "/*! k */", id="prelude-after-stray-text"),
    pytest.param("}/*! k */a{color:red}", "/*! k */", id="prelude-after-brace"),
    pytest.param("a{color:red}/*!a*/;/*!c*/b{color:blue}", "a{color:red}/*!a*//*!c*/", id="between-rules"),
    pytest.param("/*!a*//*!b*/x;/*!c*//*!d*/a{}", "/*!a*//*!b*//*!c*//*!d*/", id="run-of-bang-comments"),
    pytest.param("x;/*! k */a{x:1;/*! b */}", "/*! k *//*! b */", id="inside-block"),
    pytest.param("x;/*c*/a{}/*! k */", "/*! k */", id="plain-comment-beside-bang"),
    pytest.param("@import 'x';/*!a*/x;/*!c*/b{color:blue}", "@import'x';/*!a*//*!c*/", id="before-import"),
    pytest.param('x "a\n/*! k */ {color:red}/*! z */', "/*! k *//*! z */", id="bad-string-prelude"),
    pytest.param("x\\\n/*! k */ {color:red}", "/*! k */", id="bad-escape-prelude"),
    pytest.param('@media s{x "a\n/*! k */ {color:red}}', "@media s{/*! k */}", id="bad-string-prelude-in-media"),
    pytest.param("a{color:red}x;/*! c */b{color:blue}a{margin:0}", "a{color:red;margin:0}/*! c */", id="merge"),
]


@pytest.mark.parametrize(("source", "expected"), _DROPPED_RULE_BANG_COMMENT)
def test_minify_css_dropped_rule_keeps_bang_comment(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _DROPPED_RULE_BANG_COMMENT)
def test_minify_css_dropped_rule_keeps_bang_comment_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# Random sheets for the bang-comment oracle. Bang comments go only between words, so every `/*!` in a sheet is a comment
# and the output must hold as many. The words cover rules, at-rules, stray text, bad strings and declaration values.
_BANG_TEXTS: Final[tuple[str, ...]] = ("/*! k */", "/*!a*/", "/*! multi\n * line */")
_SHEET_WORDS: Final[tuple[str, ...]] = (
    "a",
    "b",
    "ul",
    ">",
    "li",
    ",",
    ".x",
    "#y",
    "p:hover",
    "{",
    "}",
    ";",
    ":",
    "color",
    "margin",
    "red",
    "0",
    "1px",
    "x",
    "@media",
    "screen",
    "@import",
    '"a"',
    "@font-face",
    "@foo",
    "<!--",
    "-->",
    '"a\n',
    "@keyframes",
    "from",
    "to",
    "calc(1px + 2px)",
    "!important",
    "(",
    ")",
    "[x]",
    "@supports",
    "@charset",
    "@namespace",
    "p",
    "|",
    "*",
    "+",
    "~",
    "--x:",
    "url(a.css)",
    "var(--x)",
    "url('b')",
    "@page",
    ":first",
    "::before",
    "@layer",
    "@container",
    "x(1)",
)
_INLINE_WORDS: Final[tuple[str, ...]] = (
    "color",
    ":",
    "red",
    ";",
    "}",
    "{",
    "x",
    "margin",
    "0",
    "calc(1px + 2px)",
    "!important",
    '"a"',
    '"a\n',
    "a",
    "b",
    "@media",
    "screen",
    "<!--",
    "-->",
    "@import",
    "@foo",
    "'b'",
    "--x:",
    "url(a.css)",
    "var(--x)",
    "(",
    ")",
    "@page",
)


@pytest.mark.parametrize("seed", range(400))
def test_minify_css_keeps_every_bang_comment(seed: int) -> None:
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    source, count = _words_with_bangs([rng.choice(_SHEET_WORDS) for _ in range(rng.randint(1, 30))], rng)
    assert minify_css(source).count("/*!") == count


def _words_with_bangs(words: list[str], rng: random.Random) -> tuple[str, int]:
    parts = [words[0]]
    count = 0
    for word in words[1:]:
        if rng.random() < 0.5:
            parts.append(f" {rng.choice(_BANG_TEXTS)} ")
            count += 1
        else:
            parts.append(" ")
        parts.append(word)
    return "".join(parts), count


@pytest.mark.parametrize("seed", range(400))
def test_minify_css_inline_keeps_every_bang_comment(seed: int) -> None:
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    source, count = _words_with_bangs([rng.choice(_INLINE_WORDS) for _ in range(rng.randint(1, 30))], rng)
    assert minify_css_inline(source).count("/*!") == count


# A bang comment inside a style rule, a selector, an at-rule prelude or a declaration the minifier rewrites or drops is
# written after the construct it came from, so it survives the rewrite.
_BANG_IN_CONSTRUCT: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{color:red/*! d */;margin:0}", "a{color:red;margin:0}/*! d */", id="declaration-block"),
    pytest.param("a{/*! d */color:red}", "a{color:red}/*! d */", id="declaration-block-first"),
    pytest.param("a /*! s */ b{color:red}", "a b{color:red}/*! s */", id="selector"),
    pytest.param("a/*! s */b{color:red}", "a/**/b{color:red}/*! s */", id="selector-separator"),
    pytest.param("a{/*! e */}", "/*! e */", id="empty-rule"),
    pytest.param("a/*! e */{}", "/*! e */", id="empty-rule-selector"),
    pytest.param("@import 'x' /*! p */ ;", "@import'x';/*! p */", id="at-prelude"),
    pytest.param("@media /*! p */ screen{a{x:1}}", "@media screen{a{x:1}}/*! p */", id="media-prelude"),
    pytest.param("@font-face{/*! f */src:x}", "@font-face{src:x}/*! f */", id="font-face"),
    pytest.param('a{x:"b\n/*! bd */;color:red}', "a{color:red}/*! bd */", id="bad-string-in-declaration"),
    pytest.param("a{color:red/*! dup */;color:blue}", "a{color:red;color:blue}/*! dup */", id="overridden-declaration"),
    pytest.param("a{--x: 1 /*! cp */ 2}", "a{--x:1 2}/*! cp */", id="custom-property"),
    pytest.param("a{width:calc(1px /*! c */ + 2px)}", "a{width:3px}/*! c */", id="calc"),
    pytest.param("a{color:red}/*! z */ b{}", "a{color:red}/*! z */", id="after-kept-rule"),
]


@pytest.mark.parametrize(("source", "expected"), _BANG_IN_CONSTRUCT)
def test_minify_css_keeps_bang_comment_in_construct(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _BANG_IN_CONSTRUCT)
def test_minify_css_keeps_bang_comment_in_construct_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("color:red/*! i */;margin:0", "/*! i */color:red;margin:0", id="declaration-list"),
        pytest.param("x;/*! i */color:red", "/*! i */color:red", id="stray-text-before"),
    ],
)
def test_minify_css_inline_keeps_bang_comment(source: str, expected: str) -> None:
    assert minify_css_inline(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("width:calc(/*!*/-)", "width:calc(/*!*/-)", id="calc-invalid-written-once"),
        pytest.param("7:calc(/*!*/-", "7:calc(/*!*/-)", id="calc-unclosed"),
        pytest.param("~:calc(/*!*/+", "~:calc(/*!*/+)", id="calc-unclosed-after-plus"),
        pytest.param("-:calc(+/*!*/b", "-:calc(+/*!*/b)", id="calc-unclosed-before-name"),
        pytest.param("x:calc(+ /*!k*/ 1)", "x:calc(+ /*!k*/ 1)", id="calc-valid-written-once"),
        pytest.param("x:min(/*!k*/-, 1)", "x:min(/*!k*/-, 1)", id="min-leading-argument"),
        pytest.param("x:max(/*!k*/-, 1", "x:max(/*!k*/-, 1)", id="max-unclosed"),
        pytest.param("x:clamp(1, /*!k*/-, 2", "x:clamp(1, /*!k*/-, 2)", id="clamp-unclosed"),
        pytest.param("x:var(--a,calc(/*!k*/-", "x:var(--a,calc(/*!k*/-))", id="var-unclosed-calc"),
        pytest.param("/*!a*/x:calc(/*!b*/-)", "/*!a*/x:calc(/*!b*/-)", id="leading-bang-and-calc-bang"),
        pytest.param("x:min(1,- /*!k*/)", "/*!k*/x:min(1,- )", id="trailing-argument-bang-leads"),
    ],
)
def test_minify_css_inline_bang_in_function_is_written_once(source: str, expected: str) -> None:
    once = minify_css_inline(source)
    assert once == expected
    assert minify_css_inline(once) == once


@pytest.mark.parametrize("shape", ["calc(", "min(", "max(", "clamp(", "var(--a,"])
@pytest.mark.parametrize("seed", range(2000))
def test_minify_css_inline_bang_in_function_is_a_fixed_point(shape: str, seed: int) -> None:
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    inline_function_words: tuple[str, ...] = (
        "1", "-", "+", "x", ",", "(", "*", "/", "2px", "rgb(1,2,3)", "u+", "?", ";", "b:", "calc(", "min(", "max(",
        "clamp(", "var(--a,",
    )  # fmt: skip
    words = [f"width:{shape}", *(rng.choice(inline_function_words) for _ in range(rng.randint(0, 12)))]
    words.extend(")" for _ in range(rng.randint(0, 3)))
    source, count = _words_with_bangs(words, rng)
    once = minify_css_inline(source)
    assert minify_css_inline(once) == once, source
    assert once.count("/*!") == count, source


def test_minify_css_keeps_bang_comment_past_the_nesting_limit() -> None:
    source = f"{'a{' * 120}/*! deep */{'}' * 120}"
    assert minify_css(source).endswith("/*! deep */")


def test_minify_css_keeps_many_bang_comments() -> None:
    source = "".join(f"/*! {index} */a{{color:red}}" for index in range(40))
    assert minify_css(source).count("/*!") == 40


# A dropped space or comment must not spell a `<!--` or `-->` in a selector: a browser reads either as one token, so the
# selector changes, and at the start of a sheet the top level skips it and the rest matches on its own.
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("-- >q{color:red}", "-- >q{color:red}", id="space-before-greater-than"),
        pytest.param("q -- >r{color:red}", "q -- >r{color:red}", id="descendant-dashes"),
        pytest.param("q--/**/>r{color:red}", "q-- >/**/r{color:red}", id="comment-before-greater-than"),
        pytest.param("q/**/>r{color:red}", "q>/**/r{color:red}", id="comment-after-name"),
        pytest.param("<!/**/--q{color:red}", "<!/**/--q{color:red}", id="comment-before-dashes"),
        pytest.param("</**/!--q{color:red}", "</**/!--q{color:red}", id="comment-before-bang"),
        pytest.param("</**/!-q{color:red}", "<!-q{color:red}", id="comment-before-bang-one-minus"),
        pytest.param("</**/!q{color:red}", "<!q{color:red}", id="comment-before-bang-name"),
        pytest.param("[a=--/**/>]{color:red}", "[a=--/**/>]{color:red}", id="inside-attribute"),
        pytest.param("-/**/>q{color:red}", "->/**/q{color:red}", id="one-minus-first"),
        pytest.param("q-/**/>r{color:red}", "q->/**/r{color:red}", id="name-ending-in-minus"),
        pytest.param(":not(a)/**/--r{color:red}", ":not(a)--r{color:red}", id="dashes-after-paren"),
        pytest.param("a!/**/--r{color:red}", "a!--r{color:red}", id="dashes-after-bang-without-less-than"),
        pytest.param("a/**/!--z{color:red}", "a!--z{color:red}", id="bang-after-name"),
        pytest.param("</**/!{color:red}", "<!{color:red}", id="bang-ends-selector"),
    ],
)
def test_minify_css_selector_keeps_comment_delimiters_apart(source: str, expected: str) -> None:
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


def test_minify_css_raw_copy_ends_at_source_token() -> None:
    source = "a{width:calc(1+a b </*x*//*!y*/)}"
    assert minify_css(source) == "a{width:calc(1+a b <)}/*!y*/"


def test_minify_css_filter_fold_skips_synthetic_comment() -> None:
    result = minify_css("a{filter:blur(calc(1px + 2px/*!x*/")
    assert result.startswith("a{filter:blur(3px)")
    assert result.count("/*!x*/") == 1


@pytest.mark.parametrize(
    "number",
    [
        pytest.param(f"{'1' * 131}e+99", id="plus"),
        pytest.param(f"{'1' * 131}E99", id="uppercase"),
        pytest.param(f"{'1' * 131}e99999999999999999999", id="long-exponent"),
    ],
)
def test_minify_css_millisecond_count_with_unconvertible_exponent(number: str) -> None:
    assert minify_css(f"a{{transition:color {number}ms}}") == f"a{{transition:color {number}ms}}"


def test_minify_css_comment_after_dropped_universal() -> None:
    assert minify_css("article{*/**/.lead{color:red}}") == "article{.lead{color:red}}"


def test_minify_css_escaped_url_names_do_not_recurse() -> None:
    names = r"u\rl(/*)" * 20000
    source = f"a{{b:{names}"
    assert minify_css(source) == f"a{{b:{'url(/*)' * 20000}}}"


@pytest.mark.parametrize(
    "name",
    [
        pytest.param(r"u\rl", id="simple-escape"),
        pytest.param(r"u\72 l", id="hex-escape"),
    ],
)
def test_minify_css_escaped_url_name(name: str) -> None:
    assert minify_css(f"a{{b:{name}(foo)}}") == "a{b:url(foo)}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(r"a{b:u\rl(", "a{b:url()}", id="empty"),
        pytest.param(r"a{b:\75rl(x", "a{b:url(x)}", id="hex-escape"),
        pytest.param(r"a{b:u\rl(x/*", "a{b:url(x/*)}", id="comment-opener"),
        pytest.param(r"p { b : c ; d : u\rl( e.png", "p{b:c;d:url(e.png)}", id="after-declaration"),
    ],
)
def test_minify_css_closes_escaped_url_at_eof(source: str, expected: str) -> None:
    assert minify_css(source) == expected


# A rewrite that a calc() or color fold enables applies in the same call: the color fold reads the folded arguments,
# the shorthand handlers see a folded hex, number or dimension as such, and a comment (no token, CSS Syntax 3 §4.3.2)
# does not hide a legacy pseudo-element.
_ONE_CALL_REWRITE: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{color:rgb(calc(1),0,0)}", "a{color:#010000}", id="calc-in-rgb"),
    pytest.param("a{color:hsl(calc(120),100%,50%)}", "a{color:#0f0}", id="calc-in-hsl"),
    pytest.param("a{color:rgba(calc(255),0,0,calc(1))}", "a{color:red}", id="calc-in-alpha"),
    pytest.param(
        "a{background:linear-gradient(rgb(calc(1),0,0),red)}",
        "a{background:linear-gradient(#010000,red)}",
        id="calc-in-nested-color",
    ),
    pytest.param("a{color:rgb(calc(var(--a)),0,0)}", "a{color:rgb(calc(var(--a)),0,0)}", id="calc-kept-in-color"),
    pytest.param("a{color:rgb(calc(1),0)}", "a{color:rgb(1,0)}", id="calc-in-color-of-no-shape"),
    pytest.param("a{background:rgba(0,0,0,0) url(x)}", "a{background:url(x)}", id="folded-transparent"),
    pytest.param("a{background:calc(2px) 50%/10px}", "a{background:2px/10px}", id="folded-length"),
    pytest.param("a{box-shadow:calc(0px) 0 0 rgba(0,0,0,0)}", "a{box-shadow:calc(0px)0 0 #0000}", id="typed-zero"),
    pytest.param("a{background-position:calc(0%) calc(0%)}", "a{background-position:0 0}", id="folded-percentage"),
    pytest.param("a{font:calc(400) 1em x}", "a{font:1em x}", id="folded-number"),
    pytest.param("a{background:rgb(255,0,0) 0 0}", "a{background:red}", id="folded-keyword"),
    pytest.param("a{x:rgb(1,0,0) (y)}", "a{x:#010000(y)}", id="folded-hex-before-block"),
    pytest.param("a{x:rgb(255,0,0) (y)}", "a{x:red (y)}", id="folded-keyword-before-block"),
    pytest.param("a{background-position:calc(50%) calc(50%)}", "a{background-position:50%}", id="folded-dimension"),
    pytest.param("a::/**/before{color:red}", "a:before{color:red}", id="comment-before-pseudo-element"),
    pytest.param("a:/**/:before{color:red}", "a:before{color:red}", id="comment-between-colons"),
    pytest.param("a:/**/:/**/first-letter{color:red}", "a:first-letter{color:red}", id="comments-around-colon"),
    pytest.param("a::/**/selection{color:red}", "a::selection{color:red}", id="comment-before-modern-pseudo"),
    pytest.param("a:/**/hover{color:red}", "a:hover{color:red}", id="comment-before-pseudo-class"),
    pytest.param("a:/**/.b{color:red}", "a:.b{color:red}", id="comment-before-delimiter"),
    pytest.param("a::{color:red}", "a::{color:red}", id="colons-without-name"),
    pytest.param("a:/**/{color:red}", "a:{color:red}", id="colon-before-comment"),
]


@pytest.mark.parametrize(("source", "expected"), _ONE_CALL_REWRITE)
def test_minify_css_one_call_rewrite(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _ONE_CALL_REWRITE)
def test_minify_css_one_call_rewrite_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# Three or more colons spell no pseudo-element, so the legacy `::name` -> `:name` shortening leaves them as written.
_COLON_RUN: Final[list[pytest.ParameterSet]] = [
    pytest.param(":::before{color:red}", ":::before{color:red}", id="three-colons-before"),
    pytest.param(":::after{color:red}", ":::after{color:red}", id="three-colons-after"),
    pytest.param("a:::before{color:red}", "a:::before{color:red}", id="three-colons-after-compound"),
    pytest.param("::::before{color:red}", "::::before{color:red}", id="four-colons"),
    pytest.param("a:::first-line{color:red}", "a:::first-line{color:red}", id="three-colons-first-line"),
    pytest.param("::/**/:before{color:red}", ":::before{color:red}", id="comment-splits-run"),
    pytest.param(":/**/:/**/:before{color:red}", ":::before{color:red}", id="comments-split-run"),
    pytest.param("a::before:::after{color:red}", "a:before:::after{color:red}", id="run-after-legacy-name"),
    pytest.param("p:is(:::before){color:red}", "p:is(:::before){color:red}", id="three-colons-in-function"),
]


@pytest.mark.parametrize(("source", "expected"), _COLON_RUN)
def test_minify_css_colon_run_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(source) == expected
    assert minify_css(expected) == expected


@pytest.mark.parametrize(("source", "expected"), _COLON_RUN)
def test_minify_css_inline_colon_run_is_a_fixed_point(source: str, expected: str) -> None:
    once = minify_css_inline(source)
    assert once == minify_css_inline(expected)
    assert minify_css_inline(once) == once


@pytest.mark.parametrize("seed", range(400))
def test_minify_css_colon_run_meaning_is_a_fixed_point(seed: int) -> None:
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    selector = _colon_selector(rng)
    once = minify_css(f"{selector}{{x:1}}")
    assert _colon_runs(once.partition("{")[0]) == _expected_colon_runs(selector)
    assert minify_css(once) == once


def _colon_selector(rng: random.Random) -> str:
    text = []
    for _ in range(rng.randint(1, 3)):
        text.append(rng.choice(("a", "b", "")))
        for index in range(rng.randint(1, 4)):
            if index:
                text.append(rng.choice(("", "/**/")))
            text.append(":")
        names = ("before", "after", "first-line", "first-letter", "hover", "")
        text.extend((rng.choice(("", "/**/")), rng.choice(names)))
    return "".join(text)


def _colon_runs(selector: str) -> list[tuple[int, str]]:
    return [(len(colons), name) for colons, name in _COLON_RUN_RE.findall(selector.replace("/**/", ""))]


def _expected_colon_runs(selector: str) -> list[tuple[int, str]]:
    return [
        (1 if count == 2 and name in {"before", "after", "first-line", "first-letter"} else count, name)
        for count, name in _colon_runs(selector)
    ]


_COLON_RUN_RE: Final[re.Pattern[str]] = re.compile(r"(:+)([a-z-]*)")


@pytest.mark.parametrize("seed", range(400))
def test_minify_css_inline_colon_run_meaning_is_a_fixed_point(seed: int) -> None:
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    selector = _colon_selector(rng)
    once = minify_css_inline(f"{selector}{{x:1}}")
    assert _colon_runs(once.partition("{")[0]) == _expected_colon_runs(selector)
    assert minify_css_inline(once) == once


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("abs(0px)", id="abs"),
        pytest.param("acos(0deg)", id="acos"),
        pytest.param("asin(0px)", id="asin"),
        pytest.param("atan(0px)", id="atan"),
        pytest.param("atan2(0px,1px)", id="atan2"),
        pytest.param("clamp(0px,1vw,2px)", id="clamp"),
        pytest.param("cos(0px)", id="cos"),
        pytest.param("exp(0px)", id="exp"),
        pytest.param("hypot(0px,3px)", id="hypot"),
        pytest.param("log(0px)", id="log"),
        pytest.param("max(0px,1vw)", id="max"),
        pytest.param("min(0px,1vw)", id="min"),
        pytest.param("mod(0px,1px)", id="mod"),
        pytest.param("pow(0px,2)", id="pow"),
        pytest.param("rem(0px,1px)", id="rem"),
        pytest.param("round(0px,1px)", id="round"),
        pytest.param("ROUND(up,0px,1px)", id="round-upper-case"),
        pytest.param("sign(0px)", id="sign"),
        pytest.param("sin(0px)", id="sin"),
        pytest.param("sqrt(0px)", id="sqrt"),
        pytest.param("tan(0px)", id="tan"),
    ],
)
def test_minify_css_math_function_keeps_zero_unit(value: str) -> None:
    assert minify_css(f"a{{width:{value}}}") == f"a{{width:{value}}}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "a { width: calc(1px / sign(calc(-5 * 0))) }",
            "a{width:calc(1px / sign(calc(-5 * 0)))}",
            id="negative-zero-product",
        ),
        pytest.param(
            "a { width: calc(1px / sign(calc(0 / -5))) }",
            "a{width:calc(1px / sign(calc(0 / -5)))}",
            id="negative-zero-quotient",
        ),
        pytest.param(
            "a { width: calc(1px / sign(calc((1px - 2em) * 0))) }",
            "a{width:calc(1px / sign(calc((1px - 2em) * 0)))}",
            id="mixed-unit-zero-product",
        ),
        pytest.param(
            "a{width:calc(1px / sign(calc(5 * 0)))}",
            "a{width:calc(1px / sign(0))}",
            id="positive-zero-product",
        ),
        pytest.param(
            "a{width:calc(1px / sign(calc(5px * 0)))}",
            "a{width:calc(1px / sign(calc(0px)))}",
            id="typed-zero-product",
        ),
        pytest.param(
            "a{width:calc(1px / sign(-0.0))}",
            "a{width:calc(1px / sign(-0))}",
            id="browser-signed-zero-literal",
        ),
    ],
)
def test_minify_css_math_preserves_signed_zero(source: str, expected: str) -> None:
    assert minify_css(source) == expected


_HASH_FILLER: Final[str] = "".join(f"--v{index}:{index};" for index in range(40))


@pytest.mark.parametrize(
    ("tail", "kept"),
    [
        pytest.param(
            "background:url(a.png);background:url(a.svg)",
            "background:url(a.png);background:url(a.svg)",
            id="same-name-fallback-kept",
        ),
        pytest.param("color:red;color:red", "color:red", id="same-name-identical-dropped"),
        pytest.param(
            "background:red;background:url(a.svg)", "background:red;background:url(a.svg)", id="shorthand-fallback-kept"
        ),
        pytest.param("background:red;background:red", "background:red", id="shorthand-identical-dropped"),
        pytest.param(
            "background-color:red;background:url(a.svg)",
            "background-color:red;background:url(a.svg)",
            id="covered-longhand-kept",
        ),
        pytest.param("margin-left:5px;margin:initial", "margin:initial", id="wide-shorthand-drops-longhand"),
        pytest.param("margin:1px;margin:initial", "margin:1px;margin:initial", id="wide-shorthand-keeps-fallback"),
        pytest.param("margin:initial;margin:initial", "margin:initial", id="wide-shorthand-drops-identical"),
        pytest.param("color:red;margin:initial", "color:red;margin:initial", id="wide-shorthand-keeps-unrelated"),
        pytest.param(
            "margin-left:5px;margin:initial;margin:initial",
            "margin:initial",
            id="wide-shorthand-skips-dropped-longhand",
        ),
        pytest.param("--0084:1;margin:initial", "--0084:1;margin:initial", id="wide-shorthand-hash-collision"),
        pytest.param(
            "margin:1px!important;margin:initial",
            "margin:1px!important;margin:initial",
            id="wide-shorthand-different-importance",
        ),
        pytest.param(
            "margin-left:5px!important;margin:initial",
            "margin-left:5px!important;margin:initial",
            id="wide-shorthand-keeps-important-longhand",
        ),
        pytest.param(
            "margin-left:5px;margin:initial;margin-left:5px",
            "margin:initial;margin-left:5px",
            id="longhand-after-wide-shorthand",
        ),
    ],
)
def test_minify_css_hash_dedup_is_value_safe(tail: str, kept: str) -> None:
    # more than 32 declarations force the hash-based dedup path, which must apply the same value-safety rule.
    assert minify_css(f"a{{{_HASH_FILLER}{tail}}}") == f"a{{{_HASH_FILLER}{kept}}}"


def test_minify_css_wide_shorthand_keeps_unrelated_declaration() -> None:
    assert minify_css("a{color:red;margin:initial}") == "a{color:red;margin:initial}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("color:#ffffff", "color:#fff", id="hex-shorten"),
        pytest.param("margin:0px", "margin:0", id="drop-unit"),
        pytest.param("opacity:0px", "opacity:0px", id="keep-invalid-opacity-length"),
        pytest.param("color:red ; padding:0.5px", "color:red;padding:.5px", id="strip-spacing"),
        pytest.param("width:calc(2px*3)", "width:6px", id="calc"),
    ],
)
def test_minify_css_inline(source: str, expected: str) -> None:
    assert minify_css_inline(source) == expected


@pytest.mark.parametrize(
    ("source", "widely", "newly"),
    [
        pytest.param(
            "a{top:0;right:0;bottom:0;left:0}", "a{top:0;right:0;bottom:0;left:0}", "a{inset:0}", id="inset-merge"
        ),
        pytest.param(
            "a{overflow-x:hidden;overflow-y:auto}",
            "a{overflow-x:hidden;overflow-y:auto}",
            "a{overflow:hidden auto}",
            id="overflow-merge",
        ),
        pytest.param(
            "a{row-gap:1em;column-gap:2em}",
            "a{row-gap:1em;column-gap:2em}",
            "a{gap:1em 2em}",
            id="gap-merge-row-column",
        ),
        pytest.param(
            "a{margin-inline-start:1px;margin-inline-end:2px}",
            "a{margin-inline-start:1px;margin-inline-end:2px}",
            "a{margin-inline:1px 2px}",
            id="margin-inline-merge",
        ),
        pytest.param(
            "a{padding-block-start:1px;padding-block-end:1px}",
            "a{padding-block-start:1px;padding-block-end:1px}",
            "a{padding-block:1px}",
            id="padding-block-merge-collapsed",
        ),
        pytest.param(
            "a{inset-inline-start:1px;inset-inline-end:2px}",
            "a{inset-inline-start:1px;inset-inline-end:2px}",
            "a{inset-inline:1px 2px}",
            id="inset-inline-merge",
        ),
        pytest.param(
            "a{top:0;right:0;bottom:0}",
            "a{top:0;right:0;bottom:0}",
            "a{top:0;right:0;bottom:0}",
            id="inset-three-not-merged",
        ),
    ],
)
def test_minify_css_baseline(source: str, widely: str, newly: str) -> None:
    assert minify_css(source) == widely
    assert minify_css(source, _NEWLY) == newly


def test_minify_css_baseline_year_is_a_threshold() -> None:
    source = "a{top:0;right:0;bottom:0;left:0}"
    assert minify_css(source, CSSMinify(baseline=2020)) == source
    assert minify_css(source, CSSMinify(baseline=2021)) == "a{inset:0}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "a{margin-top:1px;&{margin-top:2px}margin-right:1px;margin-bottom:1px;margin-left:1px}",
            "a{margin-top:1px;&{margin-top:2px};margin-right:1px;margin-bottom:1px;margin-left:1px}",
            id="nested-selector",
        ),
        pytest.param(
            "a{padding-top:1px;@media (min-width:1px){padding-top:2px}padding-right:1px;"
            "padding-bottom:1px;padding-left:1px}",
            "a{padding-top:1px;@media(min-width:1px){padding-top:2px};padding-right:1px;"
            "padding-bottom:1px;padding-left:1px}",
            id="nested-at-rule",
        ),
        pytest.param(
            "a{margin-top:1px;@apply x;margin-right:1px;margin-bottom:1px;margin-left:1px}",
            "a{margin-top:1px;@apply x;margin-right:1px;margin-bottom:1px;margin-left:1px}",
            id="bodyless-at-rule",
        ),
        pytest.param(
            "a{&{margin-top:2px}margin-top:1px;margin-right:1px;margin-bottom:1px;margin-left:1px}",
            "a{&{margin-top:2px};margin:1px}",
            id="merge-within-run",
        ),
    ],
)
def test_minify_css_nested_rules_bound_shorthand_merges(source: str, expected: str) -> None:
    assert minify_css(source) == expected


def test_logical_shorthand_kept_when_physical_alias_present() -> None:
    # margin-inline-start aliases margin-left by writing mode, so the shorthand could reorder against it: no merge.
    source = "a{margin-left:9px;margin-inline-start:1px;margin-inline-end:2px}"
    assert minify_css(source, CSSMinify(baseline=2021)) == source


def test_minify_css_inline_takes_baseline() -> None:
    assert minify_css_inline("top:0;right:0;bottom:0;left:0", _NEWLY) == "inset:0"


@pytest.mark.parametrize(
    "mode",
    [
        # without the cap the recursive grammar, calc and function parsers overflow the C stack
        pytest.param("past-cap", id="past-cap-on-the-main-thread"),
        # a 128 KiB thread holds the deepest supported nesting only while each level's C frames stay small
        pytest.param("at-cap", id="at-cap-on-a-128-kib-thread"),
    ],
)
def test_minify_css_survives_deep_nesting(mode: str) -> None:
    # Each shape uses the deepest supported nesting for one bracket kind, or for rules and declaration blocks taking
    # turns, the costliest mix. Unterminated shapes reach end-of-input.
    nesting_shapes: str = """
import sys
import threading

from turbohtml.clean import minify_css

SHAPES = {
    "blocks": (lambda n: "@media screen{" * n + "a{color:red}" + "}" * n, 98),
    "declarations": (lambda n: "a{" + "&{" * n + "color:red" + "}" * n + "}", 98),
    "functions": (lambda n: "a{b:" + "f(" * n + "1.0px" + ")" * n + "}", 99),
    "calc": (lambda n: "a{b:calc(" + "(" * n + "1px" + ")" * n + ")}", 98),
    "nested-calc": (lambda n: "a{b:" + "calc(" * n + "1px" + ")" * n + "}", 99),
    "blocks-unterminated": (lambda n: "@media screen{" * n, 98),
    "declarations-unterminated": (lambda n: "a{" + "&{" * n, 98),
    "rules-in-declarations": (lambda n: "a{" + "@media screen{a{" * n + "color:red" + "}}" * n + "}", 49),
}
if sys.argv[1] == "past-cap":
    for name, (build, _) in SHAPES.items():
        out = minify_css(build(50000))
        print(name, minify_css(out) == out)
else:
    threading.stack_size(128 * 1024)
    results = {}
    worker = threading.Thread(
        target=lambda: results.update((name, minify_css(build(deepest))) for name, (build, deepest) in SHAPES.items())
    )
    worker.start()
    worker.join()
    for name, (build, deepest) in SHAPES.items():
        print(name, results[name] == minify_css(build(deepest)))
"""
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # a stack overflow aborts the child
        [sys.executable, "-c", nesting_shapes, mode], capture_output=True, text=True, timeout=120, check=False
    )
    shape_names = (
        "blocks",
        "declarations",
        "functions",
        "calc",
        "nested-calc",
        "blocks-unterminated",
        "declarations-unterminated",
        "rules-in-declarations",
    )
    assert (result.returncode, result.stdout) == (0, "".join(f"{name} True\n" for name in shape_names)), result.stderr


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            f"{'@media screen{' * 98}a{{color:red}}{'}' * 98}",
            f"{'@media screen{' * 98}a{{color:red}}{'}' * 98}",
            id="blocks-at-cap",
        ),
        pytest.param(f"{'@media screen{' * 99}a{{color:red}}{'}' * 99}", "", id="blocks-past-cap"),
        pytest.param(
            f"a{{{'&{' * 98}color:red{'}' * 98}}}",
            f"a{{{'&{' * 98}color:red{'}' * 98}}}",
            id="declarations-at-cap",
        ),
        pytest.param(f"a{{{'&{' * 99}color:red{'}' * 99}}}", f"a{{{'&{' * 99}{'}' * 100}", id="declarations-past-cap"),
        pytest.param(
            f"a{{b:{'f(' * 99}1.0px{')' * 99}}}",
            f"a{{b:{'f(' * 99}1px{')' * 99}}}",
            id="functions-at-cap",
        ),
        pytest.param(
            f"a{{b:{'f(' * 100}1.0px{')' * 100}}}",
            f"a{{b:{'f(' * 100}1.0px{')' * 100}}}",
            id="functions-past-cap",
        ),
        pytest.param(f"a{{b:calc({'(' * 98}1px{')' * 98})}}", "a{b:1px}", id="calc-at-cap"),
        pytest.param(
            f"a{{b:calc({'(' * 99}1px{')' * 99})}}",
            f"a{{b:calc({'(' * 99}1px{')' * 99})}}",
            id="calc-past-cap",
        ),
        pytest.param(f"a{{b:{'calc(' * 99}1px{')' * 99}}}", "a{b:1px}", id="nested-calc-at-cap"),
        pytest.param(
            f"a{{b:{'calc(' * 100}1px{')' * 100}}}",
            f"a{{b:{'calc(' * 100}1px{')' * 100}}}",
            id="nested-calc-past-cap",
        ),
    ],
)
def test_minify_css_nesting_cap_boundary(source: str, expected: str) -> None:
    assert minify_css(source) == expected


def test_empty_input() -> None:
    assert (minify_css(""), minify_css_inline("")) == ("", "")


def test_public_api_is_exported() -> None:
    assert clean.minify_css is minify_css
    assert clean.minify_css_inline is minify_css_inline
    assert clean.CSSMinify is CSSMinify
    assert {"minify_css", "minify_css_inline", "CSSMinify"} <= set(clean.__all__)


def test_non_str_argument_raises_type_error() -> None:
    with pytest.raises(TypeError, match="argument must be str"):
        minify_css(123)  # ty: ignore[invalid-argument-type]  # intentional non-str exercises the C str guard


def test_non_int_baseline_raises_type_error() -> None:
    with pytest.raises(TypeError):
        # a non-int baseline reaches the C argument parser, which rejects it
        minify_css("a{}", CSSMinify(baseline="newest"))  # ty: ignore[invalid-argument-type]


_DIMENSION_UNIT: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{e:1px\u00e9}", "a{e:1px\u00e9}", id="non-ascii"),
    pytest.param("a{e:1\u00e9}", "a{e:1\u00e9}", id="non-ascii-first"),
    pytest.param("a{e:1p\\78}", "a{e:1px}", id="escape"),
    pytest.param("a{e:1x2}", "a{e:1x2}", id="digit"),
    pytest.param("a{e:1_x}", "a{e:1_x}", id="underscore"),
    pytest.param("a{e:1-x}", "a{e:1-x}", id="hyphen"),
    pytest.param("a{e:1--x}", "a{e:1--x}", id="two-hyphens"),
    pytest.param("a{e:1-\\78}", "a{e:1-x}", id="hyphen-escape"),
    pytest.param("a{e:1px-2px}", "a{e:1px-2px}", id="hyphen-dimension"),
    pytest.param("a{e:1px\\", "a{e:1px\ufffd}", id="backslash-at-eof"),
    pytest.param("a{e:1\\", "a{e:1\ufffd}", id="unit-backslash-at-eof"),
    pytest.param("a{e:1-1}", "a{e:1-1}", id="hyphen-digit"),
    pytest.param("a{e:1-}", "a{e:1 -}", id="hyphen-delimiter"),
    pytest.param("a{e:1-", "a{e:1 -}", id="hyphen-at-eof"),
    pytest.param("a{e:1\\\n}", "", id="escaped-line-feed"),
    pytest.param("a{e:1\\\r}", "", id="escaped-carriage-return"),
    pytest.param("a{e:1\\\f}", "", id="escaped-form-feed"),
    pytest.param("a{e:f(1px+1px)}", "a{e:f(1px 1px)}", id="signed-dimension-after-dimension"),
    pytest.param("a{e:f(1+1)}", "a{e:f(1 1)}", id="signed-number-after-number"),
    pytest.param("a{e:f(+1)}", "a{e:f(1)}", id="signed-number-first"),
    pytest.param("a{e:f(1,+1)}", "a{e:f(1,1)}", id="signed-number-after-comma"),
    # a unit that reads as an exponent (e/E then an optional sign and a digit) must not fuse with a shortened number
    pytest.param("a{e:1e1e3px}", "a{e:1e1e3px}", id="exponent-unit"),
    pytest.param("a{e:1e1e3}", "a{e:1e1e3}", id="exponent-unit-bare"),
    pytest.param("a{e:1E1E3px}", "a{e:1E1E3px}", id="exponent-unit-upper"),
    pytest.param("a{e:1e1e-3px}", "a{e:1e1e-3px}", id="exponent-unit-negative"),
    pytest.param("a{e:1e5e3px}", "a{e:1e5e3px}", id="exponent-unit-keeps-scientific"),
    pytest.param("a{e:1ex}", "a{e:1ex}", id="exponent-like-unit-x-height"),
    pytest.param("a{e:1e-}", "a{e:1e-}", id="e-unit-trailing-hyphen"),
    pytest.param("a{e:1e}", "a{e:1e}", id="e-unit-bare"),
]


@pytest.mark.parametrize(("source", "expected"), _DIMENSION_UNIT)
def test_minify_css_dimension_unit(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _DIMENSION_UNIT)
def test_minify_css_dimension_unit_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


# shortening a number (dropping a zero unit or a sign) must keep a separator so it does not read as the neighboring
# token, in an at-rule prelude and inside calc(), as the declaration-value path already does
_NUMBER_BOUNDARY: Final[list[pytest.ParameterSet]] = [
    pytest.param("@x 0px.5;", "@x 0 .5;", id="at-prelude-zero-unit-before-fraction"),
    pytest.param("@x a.-0;", "@x a. 0;", id="at-prelude-dot-before-signed-zero"),
    pytest.param("@x (a)0px.5{b:c}", "@x(a)0 .5{b:c}", id="at-prelude-with-block"),
    pytest.param("a{width:calc(0-0)}", "a{width:calc(0-0)}", id="calc-minus-zero"),
    pytest.param("a{width:calc(0+0)}", "a{width:calc(0 0)}", id="calc-plus-zero"),
    pytest.param("a{width:calc(1px+2px)}", "a{width:calc(1px 2px)}", id="calc-dim-plus-dim"),
    pytest.param("a{width:calc(5-.5)}", "a{width:calc(5-.5)}", id="calc-digit-before-neg-fraction"),
]


@pytest.mark.parametrize(("source", "expected"), _NUMBER_BOUNDARY)
def test_minify_css_number_boundary(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _NUMBER_BOUNDARY)
def test_minify_css_number_boundary_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


def test_lone_surrogate_raises_encode_error() -> None:
    # a lone surrogate has no UTF-8 form, so the engine cannot take its byte view
    with pytest.raises(UnicodeEncodeError):
        minify_css("a{content:'\ud800'}")


_GOLDEN: Final[list[list[str]]] = json.loads(
    (Path(__file__).parent / "css_minify_golden.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize(
    ("source", "stylesheet", "inline"),
    [pytest.param(*row, id=row[0][:40]) for row in _GOLDEN],
)
def test_minify_matches_golden(source: str, stylesheet: str, inline: str) -> None:
    assert (minify_css(source), minify_css_inline(source)) == (stylesheet, inline)


@pytest.mark.parametrize(
    ("stylesheet", "inline"),
    [pytest.param(row[1], row[2], id=row[0][:40]) for row in _GOLDEN if row[0] != "a{color:rgba(10 20 30 .5)}"],
)
def test_minify_output_is_a_fixed_point(stylesheet: str, inline: str) -> None:
    assert (minify_css(stylesheet), minify_css_inline(inline)) == (stylesheet, inline)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "@media screen{a{x:1}}@media screen{b{x:2}}@media screen{c{x:3}}",
            "@media screen{a{x:1}b{x:2}c{x:3}}",
            id="media-run",
        ),
        pytest.param(
            "@media all{a{color:red}}@media all{a{margin:0}}",
            "@media all{a{color:red;margin:0}}",
            id="media-merge-inner-same-selector",
        ),
        pytest.param(
            "@media all{a{x:1}}@media all{b{x:1}}",
            "@media all{a,b{x:1}}",
            id="media-merge-inner-same-body",
        ),
        pytest.param(
            "@media screen{a{x:1}} @media screen{b{x:1}}",
            "@media screen{a,b{x:1}}",
            id="media-merge-across-whitespace",
        ),
        pytest.param(
            "@media screen{a{x:1}}/*x*/@media screen{b{x:1}}",
            "@media screen{a,b{x:1}}",
            id="media-merge-across-plain-comment",
        ),
        pytest.param(
            "@media screen{a{x:1}}@media screen",
            "@media screen{a{x:1}}@media screen;",
            id="media-followed-by-blockless-at-eof",
        ),
        pytest.param(
            "@media screen{a{x:1}}@media screen;",
            "@media screen{a{x:1}}@media screen;",
            id="media-followed-by-at-statement",
        ),
        pytest.param("@media screen{a{x:1}}/*", "@media screen{a{x:1}}", id="media-followed-by-unterminated-comment"),
        pytest.param(
            "@media print{a{x:1}}@media screen{a{x:1}}@media screen{b{x:1}}",
            "@media print{a{x:1}}@media screen{a,b{x:1}}",
            id="media-merge-after-different-query",
        ),
        pytest.param(
            "@media screen{a{x:1}}@supports (x:y){b{x:1}}",
            "@media screen{a{x:1}}@supports(x:y){b{x:1}}",
            id="media-followed-by-other-at-rule",
        ),
        pytest.param(
            "@media screen{a{x:1}}@layer x{a{x:1}}@layer x{b{x:1}}",
            "@media screen{a{x:1}}@layer x{a{x:1}}@layer x{b{x:1}}",
            id="media-followed-by-same-length-at-rule",
        ),
        pytest.param("a{x:1}b{x:1}c{x:1}", "a,b,c{x:1}", id="selector-run"),
        pytest.param("a{x:1}b{x:1}a,b{x:1}", "a,b{x:1}", id="growing-list-equality"),
        pytest.param("a{x:1}b{x:1}a{x:1}", "a,b,a{x:1}", id="repeated-selector"),
        pytest.param("a{x:1}b{y:1}c{x:1}b{x:1}", "a,c{x:1}b{y:1;x:1}", id="earlier-selector-claim"),
        pytest.param("a{x:1}b{x:1}/*!keep*/c{x:1}", "a,b,c{x:1}/*!keep*/", id="selector-across-comment"),
        pytest.param(
            "a{x:1}b{x:1}c{x:1}@media print{d{y:1}}", "a,b,c{x:1}@media print{d{y:1}}", id="run-ends-at-at-rule"
        ),
        pytest.param("a{x:1}b{x:1}c{y:1}", "a,b{x:1}c{y:1}", id="different-declaration-body"),
        pytest.param(
            "@media screen{a{x:1}}q{x:2}@media screen{b{x:3}}",
            "@media screen{a{x:1}}q{x:2}@media screen{b{x:3}}",
            id="media-qualified-rule-barrier",
        ),
        pytest.param(
            "@media screen{a{x:1}}@media speech{b{x:2}}",
            "@media screen{a{x:1}}@media speech{b{x:2}}",
            id="media-equal-length-different-prelude",
        ),
        pytest.param(
            "@media screen{a{x:1}}/*!keep*/@media screen{b{x:2}}",
            "@media screen{a{x:1}}/*!keep*/@media screen{b{x:2}}",
            id="media-comment-barrier",
        ),
        pytest.param("@media a{x{y:z}}.a{}@media a{b{y:z}}", "@media a{x,b{y:z}}", id="media-merge-across-empty-rule"),
        pytest.param(
            "@media a{x{y:z}}{c:d}@media a{b{y:z}}", "@media a{x,b{y:z}}", id="media-merge-across-invalid-rule"
        ),
        pytest.param(
            "@media a{x{y:z}}@media b{}@media a{b{y:z}}", "@media a{x,b{y:z}}", id="media-merge-across-empty-media"
        ),
        pytest.param(
            "@media a{x{y:z}}@media b{.e{}}@media a{b{y:z}}",
            "@media a{x,b{y:z}}",
            id="media-merge-across-emptied-media",
        ),
        pytest.param(
            "@media a{x{y:z}}@supports (q:r){}@media a{b{y:z}}",
            "@media a{x,b{y:z}}",
            id="media-merge-across-empty-supports",
        ),
        pytest.param(
            "@media a{x{y:z}}.a{}@media a{x{q:r}}", "@media a{x{y:z;q:r}}", id="media-merge-across-empty-same-selector"
        ),
        pytest.param(
            "@media a{x{y:z}}.a{}@media a{b{y:z}}.b{}@media a{c{y:z}}",
            "@media a{x,b,c{y:z}}",
            id="media-merge-chain-across-empty-rules",
        ),
        pytest.param(
            "@media a{x{y:z}}.a{}@media a{b{y:z}}@media c{d{y:z}}",
            "@media a{x,b{y:z}}@media c{d{y:z}}",
            id="media-merge-across-empty-rule-then-other-query",
        ),
        pytest.param(
            "@media a{x{y:z}}.a{}@media a{b{y:z}}@font-face{f:g}",
            "@media a{x,b{y:z}}@font-face{f:g}",
            id="media-merge-across-empty-rule-then-other-at-rule",
        ),
        pytest.param(
            "@media a{x{y:z}}.a{}@media a{b{y:z}}@media c{d{y:z}}.a{}@media c{f{y:z}}",
            "@media a{x,b{y:z}}@media c{d,f{y:z}}",
            id="media-merge-two-runs-across-empty-rules",
        ),
        pytest.param(
            "@media a{@import b}.a{}@media a{@import c}",
            "@media a{@import b;@import c}",
            id="media-merge-across-empty-rule-after-at-statement",
        ),
        pytest.param(
            "@supports (q:r){@media a{x{y:z}}.a{}@media a{b{y:z}}}",
            "@supports(q:r){@media a{x,b{y:z}}}",
            id="media-merge-across-empty-rule-nested",
        ),
        pytest.param("@media a{x{y:z}}.a{}@media a{}", "@media a{x{y:z}}", id="media-empty-twin-across-empty-rule"),
        pytest.param(
            "@media a{@media b{x{y:z}}}@media a{@media b{q{y:z}}}",
            "@media a{@media b{x,q{y:z}}}",
            id="media-merge-nested-twins-of-merged-blocks",
        ),
        pytest.param(".a{}@media a{x{y:z}}", "@media a{x{y:z}}", id="media-after-leading-empty-rule"),
        pytest.param(
            '@import "x";.a{}@media screen{a{x:1}}',
            '@import"x";@media screen{a{x:1}}',
            id="media-after-empty-rule-after-short-node",
        ),
        pytest.param(
            "@media a{x{y:z}}.a{}@media bb{y{y:z}}",
            "@media a{x{y:z}}@media bb{y{y:z}}",
            id="media-different-length-prelude-across-empty-rule",
        ),
        pytest.param(
            "@media screen{a{x:1}}.a{}@media speech{b{x:2}}",
            "@media screen{a{x:1}}@media speech{b{x:2}}",
            id="media-equal-length-different-prelude-across-empty-rule",
        ),
        pytest.param(
            "@media a{x{y:z}}.a{}/*!k*/@media a{b{y:z}}",
            "@media a{x{y:z}}/*!k*/@media a{b{y:z}}",
            id="media-comment-barrier-after-empty-rule",
        ),
    ],
)
def test_minify_css_batch_merge_order(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "@media all{a{color:red}}@media all{a{margin:0}}",
            "@media all{a{color:red;margin:0}}",
            id="same-selector",
        ),
        pytest.param("@media all{a{x:1}}@media all{b{x:1}}", "@media all{a,b{x:1}}", id="same-body"),
        pytest.param("@media a{x{y:z}}.a{}@media a{b{y:z}}", "@media a{x,b{y:z}}", id="across-empty-rule"),
        pytest.param(
            f"{'@layer l{' * 7}@media a{{x{{y:z}}}}@media a{{b{{y:z}}}}{'}' * 7}",
            f"{'@layer l{' * 7}@media a{{x,b{{y:z}}}}{'}' * 7}",
            id="at-merge-depth-cap",
        ),
        pytest.param(
            f"{'@layer l{' * 8}@media a{{x{{y:z}}}}@media a{{b{{y:z}}}}{'}' * 8}",
            f"{'@layer l{' * 8}@media a{{x{{y:z}}}}@media a{{b{{y:z}}}}{'}' * 8}",
            id="past-merge-depth-cap",
        ),
        pytest.param(
            f"{'@layer l{' * 8}@media a{{x{{y:z}}}}.a{{}}@media a{{b{{y:z}}}}{'}' * 8}",
            f"{'@layer l{' * 8}@media a{{x{{y:z}}}}@media a{{b{{y:z}}}}{'}' * 8}",
            id="past-merge-depth-cap-across-empty-rule",
        ),
        pytest.param(
            f"{'@layer l{' * 7}@media a{{@media b{{x{{y:z}}}}}}@media a{{@media b{{q{{y:z}}}}}}{'}' * 7}",
            f"{'@layer l{' * 7}@media a{{@media b{{x{{y:z}}}}@media b{{q{{y:z}}}}}}{'}' * 7}",
            id="nested-twins-past-merge-depth-cap",
        ),
    ],
)
def test_minify_css_merged_media_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(source) == expected
    assert minify_css(minify_css(source)) == expected


@pytest.mark.parametrize(
    "case_index",
    [pytest.param(0, id="media256"), pytest.param(1, id="media100"), pytest.param(2, id="media1000")],
)
def test_minify_css_merge_shared_inputs_media(case_index: int) -> None:
    source: Final[str] = cast("str", INPUTS["minify-css-merges"]()[case_index][1])
    count: Final[int] = (256, 100, 1_000)[case_index]
    expected: Final[str] = f"@media screen{{{','.join(f'.a{index}' for index in range(count))}{{color:red}}}}"
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    "case_index",
    [pytest.param(3, id="selectors256"), pytest.param(4, id="selectors100"), pytest.param(5, id="selectors1000")],
)
def test_minify_css_merge_shared_inputs_selectors(case_index: int) -> None:
    source: Final[str] = cast("str", INPUTS["minify-css-merges"]()[case_index][1])
    count: Final[int] = (256, 100, 1_000)[case_index % 3]
    expected: Final[str] = f"{','.join(f'.a{index}' for index in range(count))}{{color:red}}"
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    "case_index",
    [pytest.param(6, id="different-media")],
)
def test_minify_css_merge_shared_inputs_unchanged(case_index: int) -> None:
    source: Final[str] = cast("str", INPUTS["minify-css-merges"]()[case_index][1])
    assert minify_css(source) == source


@pytest.mark.parametrize(
    "case", [pytest.param(0, id="long-values"), pytest.param(1, id="short-values"), pytest.param(2, id="single-pair")]
)
def test_minify_css_overlapping_rule_benchmark(case: int) -> None:
    source: Final[str] = cast("str", INPUTS["minify-css-conflicts"]()[case][1])
    first_pair: Final[str] = source[: source.index("}", source.index("}") + 1) + 1]
    assert minify_css(source) == first_pair


_BENCHMARK_MINIFIERS: Final[list[pytest.ParameterSet]] = [
    pytest.param("bench.core", id="turbohtml"),
    pytest.param("bench.competitors.rcssmin", id="rcssmin"),
    pytest.param("bench.competitors.cssmin", id="cssmin"),
    pytest.param("bench.competitors.csscompressor", id="csscompressor"),
    pytest.param("bench.competitors.css_html_js_minify", id="css-html-js-minify"),
    pytest.param("bench.competitors.lightningcss", id="lightningcss"),
    pytest.param(
        "bench.competitors.esbuild",
        id="esbuild",
        marks=pytest.mark.skipif(shutil.which("esbuild") is None, reason="esbuild not available"),
    ),
    pytest.param(
        "bench.competitors.tdewolff",
        id="tdewolff",
        marks=pytest.mark.skipif(shutil.which("minify") is None, reason="minify not available"),
    ),
]


@pytest.mark.parametrize("module", _BENCHMARK_MINIFIERS)
@pytest.mark.parametrize(
    ("case", "media"),
    [
        pytest.param(0, "screen", id="media256"),
        pytest.param(2, "screen", id="media1000"),
        pytest.param(3, "all", id="selectors256"),
        pytest.param(5, "all", id="selectors1000"),
        pytest.param(7, "all", id="comments"),
    ],
)
def test_merge_benchmark_preserves_fixture_cascade(module: str, case: int, media: str) -> None:
    minimize: Final[Callable[[str], str]] = cast("Callable[[str], str]", pytest.importorskip(module).minify_css)
    source: Final[str] = cast("str", INPUTS["minify-css-merges"]()[case][1])
    count: Final[int] = (256, 100, 1_000, 256, 100, 1_000, 200, 200)[case]
    expected: Final[dict[tuple[str, str], dict[str, str]]] = {
        (media, f".a{index}"): {"color": "red"} for index in range(count)
    }
    assert _merge_fixture_cascade(minimize(source)) == expected


@pytest.mark.oracle
def _merge_fixture_cascade(source: str, media: str = "all") -> dict[tuple[str, str], dict[str, str]]:
    parser: Final[ModuleType] = pytest.importorskip("tinycss2")
    colors: Final[ModuleType] = pytest.importorskip("tinycss2.color3")
    result: Final[dict[tuple[str, str], dict[str, str]]] = {}
    for rule_index, rule in enumerate(parser.parse_stylesheet(source, skip_comments=True, skip_whitespace=True)):
        if rule.type == "at-rule":
            if rule.lower_at_keyword == "charset":
                assert (rule_index, media, rule.content) == (0, "all", None)
                assert parser.serialize(rule.prelude).strip().lower() == '"utf-8"'
                continue
            assert rule.lower_at_keyword == "media"
            assert rule.content is not None
            condition: Final[str] = parser.serialize(rule.prelude).strip()
            assert media == "all"
            assert condition in {"screen", "print"}
            for key, nested_properties in _merge_fixture_cascade(parser.serialize(rule.content), condition).items():
                result.setdefault(key, {}).update(nested_properties)
            continue
        assert rule.type == "qualified-rule"
        declarations: Final[dict[str, str]] = {}
        for declaration in parser.parse_declaration_list(rule.content, skip_comments=True, skip_whitespace=True):
            assert declaration.type == "declaration"
            assert not declaration.important
            value = parser.serialize(declaration.value).strip()
            if declaration.lower_name == "color":
                assert colors.parse_color(value) == (1.0, 0.0, 0.0, 1.0)
                value = "red"
            else:
                assert _MERGE_FIXTURE_CASCADE_PATTERN.fullmatch(declaration.name)
            declarations[declaration.name] = value
        for raw_selector in parser.serialize(rule.prelude).split(","):
            selector: Final[str] = raw_selector.strip()
            assert _MERGE_FIXTURE_CASCADE_PATTERN_2.fullmatch(selector)
            result.setdefault((media, selector), {}).update(declarations)
    return result


@pytest.mark.parametrize("module", _BENCHMARK_MINIFIERS)
def test_merge_benchmark_preserves_alternating_media(module: str) -> None:
    minimize: Final[Callable[[str], str]] = cast("Callable[[str], str]", pytest.importorskip(module).minify_css)
    source: Final[str] = cast("str", INPUTS["minify-css-merges"]()[6][1])
    expected: Final[dict[tuple[str, str], dict[str, str]]] = {
        (("print", "screen")[index % 2], f".a{index}"): {"color": "red"} for index in range(200)
    }
    assert _merge_fixture_cascade(minimize(source)) == expected


@pytest.mark.parametrize("module", _BENCHMARK_MINIFIERS)
@pytest.mark.parametrize(
    ("case", "properties", "value_length"),
    [
        pytest.param(0, 32, 128, id="long-values"),
        pytest.param(1, 32, 1, id="short-values"),
        pytest.param(2, 224, 1, id="single-pair"),
    ],
)
def test_merge_benchmark_preserves_conflicting_declarations(
    module: str, case: int, properties: int, value_length: int
) -> None:
    minimize: Final[Callable[[str], str]] = cast("Callable[[str], str]", pytest.importorskip(module).minify_css)
    source: Final[str] = cast("str", INPUTS["minify-css-conflicts"]()[case][1])
    expected: Final[dict[tuple[str, str], dict[str, str]]] = {
        ("all", f".{name}"): {f"--{name}{index}": f"f({value * value_length})" for index in range(properties)}
        for name, value in (("a", "x"), ("b", "y"))
    }
    assert _merge_fixture_cascade(minimize(source)) == expected


_MERGE_FIXTURE_CASCADE_PATTERN: Final[re.Pattern[str]] = re.compile(r"--[ab][0-9]+")

_MERGE_FIXTURE_CASCADE_PATTERN_2: Final[re.Pattern[str]] = re.compile(r"\.[ab][0-9]*")


@pytest.mark.parametrize("count", [8, 64, 65, 1024])
@pytest.mark.parametrize(
    "order", [pytest.param(slice(None), id="sorted"), pytest.param(slice(None, None, -1), id="reversed")]
)
def test_minify_css_unicode_range_order(count: int, *, order: slice) -> None:
    ranges: Final[list[str]] = [f"U+{index * 2:X}" for index in range(count)]
    source: Final[str] = ",".join(ranges[order])
    assert minify_css(f"@font-face{{unicode-range:{source}}}") == (f"@font-face{{unicode-range:{','.join(ranges)}}}")


@pytest.mark.parametrize(
    ("ranges", "expected"),
    [
        pytest.param(("U+108-11F", "U+100-10F"), "U+100-11F", id="overlapping"),
        pytest.param(("U+110-11F", "U+100-10F"), "U+100-11F", id="adjacent"),
        pytest.param(("U+1??", "U+100-17F", "U+100-1FF"), "U+1??", id="wildcard-and-equal-starts"),
    ],
)
def test_minify_css_unicode_range_union(ranges: tuple[str, ...], expected: str) -> None:
    assert minify_css(f"@font-face{{unicode-range:{','.join(ranges * 40)}}}") == (
        f"@font-face{{unicode-range:{expected}}}"
    )


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("U+/**/a", id="comment-before-hex"),
        pytest.param("U+ a", id="space-before-hex"),
        pytest.param("U+/**/1", id="comment-before-digit"),
    ],
)
def test_minify_css_unicode_range_keeps_split_tokens(value: str) -> None:
    source: Final[str] = f"@font-face{{font-family:x; unicode-range:{value};src: url(a)}}"
    expected: Final[str] = f"@font-face{{font-family:x;unicode-range:{value};src:url(a)}}"
    assert (minify_css(source), minify_css(minify_css(source))) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # CSS Syntax 3 has no unicode-range token, so a name that follows `u+<hex>` stays one ident
        pytest.param("a{b:u+cfoo((c);d:e;f:g)}", "a{b:u+cfoo((c);d:e;f:g)}", id="name"),
        pytest.param("a{b:u+c\\66oo((c);d:e;f:g)}", "a{b:u+cfoo((c);d:e;f:g)}", id="escape"),
        pytest.param("a{b:u+ag}", "a{b:u+ag}", id="name-after-hex"),
        pytest.param("a{b:U+1-2gh}", "a{b:U 1 -2gh}", id="name-after-span"),
        pytest.param("a{b:u+1234567}", "a{b:u 1234567}", id="seventh-digit"),
        pytest.param("a{b:u+36%}", "a{b:u 36%}", id="percentage"),
        pytest.param("a{b:u+1.5}", "a{b:u 1.5}", id="fraction"),
        pytest.param("a{b:u+1-.5}", "a{b:u 1-.5}", id="fraction-after-dash"),
        pytest.param("a{b:u+1.c,u+4??d}", "a{b:u+1.c,u+4??d}", id="range-before-delimiter"),
        pytest.param("a{b:u+b/**/(c)}", "a{b:u+b(c)}", id="range-before-block"),
        pytest.param("a{b:u+c", "a{b:u+c}", id="range-at-end-of-input"),
    ],
)
def test_minify_css_unicode_range_ends_where_its_tokens_end(source: str, expected: str) -> None:
    assert (minify_css(source), minify_css(expected)) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("width:calc(0e10000px + 1px)", "width:1px", id="zero-positive-exponent"),
        pytest.param("width:calc(0e-10000px + 1px)", "width:1px", id="zero-negative-exponent"),
        pytest.param("width:calc(0e999999999999999999999px + 1px)", "width:1px", id="zero-overflowing-exponent"),
        pytest.param("width:-0e999999999999999999999px", "width:0", id="negative-zero-overflowing-exponent"),
        pytest.param("width:calc(1e+2px + 2e+1px)", "width:120px", id="ordinary-arithmetic"),
        pytest.param("width:calc(1e-2px + 2e-2px)", "width:.03px", id="negative-exponent-arithmetic"),
        pytest.param("width:calc(.000000000000000001e18px + 1px)", "width:2px", id="exponent-cancels-fraction"),
        pytest.param("width:calc(1e18px + 1px)", "width:1000000000000000001px", id="maximum-rational-integer-power"),
        pytest.param("width:calc(1e-18px)", "width:1e-18px", id="maximum-rational-fraction-power"),
        pytest.param("z-index:1e4", "z-index:1e4", id="integer-role-exponent"),
        pytest.param("x:1e127", f"x:1{'0' * 127}", id="maximum-integer-expansion"),
        pytest.param("x:1e-127", f"x:.{'0' * 126}1", id="maximum-fraction-expansion"),
        pytest.param(f"x:{'0' * 127}1", "x:1", id="maximum-mantissa"),
    ],
)
def test_number_exponent_bounds(source: str, expected: str) -> None:
    assert minify_css_inline(source) == expected


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("1e10000", id="oversized-unitless-expansion"),
        pytest.param("1e128", id="integer-expansion-boundary"),
        pytest.param("1e-128", id="fraction-expansion-boundary"),
        pytest.param("1e10000px", id="large-dimension"),
        pytest.param("1e9223372036854775808px", id="exponent-add-overflow"),
        pytest.param("1e92233720368547758070px", id="exponent-multiply-overflow"),
        pytest.param("10e9223372036854775807px", id="scale-add-overflow"),
        pytest.param(".01e-9223372036854775807px", id="scale-subtract-overflow"),
        pytest.param("1e2147483648px", id="exponent-int-upper-bound"),
        pytest.param("1e-2147483648px", id="exponent-int-lower-bound"),
        pytest.param("1" * 129, id="long-mantissa"),
        pytest.param(f"{'0' * 128}1", id="nonzero-after-buffer-boundary"),
        pytest.param(f".{'0' * 128}1", id="long-fraction"),
        pytest.param("calc(1e19px + 1px)", id="rational-power-upper-bound"),
        pytest.param("calc(99e17px + 1px)", id="rational-numerator-overflow"),
        pytest.param("calc(1e-19px + 1px)", id="rational-power-lower-bound"),
        pytest.param("calc(.01e-9223372036854775807px + 1px)", id="rational-power-subtract-overflow"),
        pytest.param("calc(1e9223372036854775808px + 1px)", id="rational-exponent-overflow"),
        pytest.param("calc(-9223372036854775807 - 1)", id="rational-sum-most-negative"),
        pytest.param("calc(-4611686018427387904*2)", id="rational-product-most-negative"),
        pytest.param("calc((-9223372036854775807 - 1)/7)", id="rational-most-negative-divided"),
        pytest.param("calc((-9223372036854775807px - 1px)/7)", id="rational-most-negative-dimension-divided"),
        pytest.param("calc(1 - (-9223372036854775807 - 1))", id="rational-most-negative-subtracted"),
        pytest.param("calc(7/(-9223372036854775807 - 1))", id="rational-most-negative-divisor"),
    ],
)
def test_number_outside_formatter_bounds_keeps_whole_token(value: str) -> None:
    assert minify_css_inline(f" x: {value} ; ") == f"x:{value}"


@pytest.mark.parametrize("depth", [pytest.param(4, id="small"), pytest.param(64, id="deep")])
def test_nested_function_spacing(depth: int) -> None:
    argument: Final[str] = f"{'var(--x, ' * depth}1px{')' * depth}"
    expected: Final[str] = f"width:{'var(--x,' * depth}1px{')' * depth}"
    assert (minify_css(f"a {{ width: {argument}; }}"), minify_css_inline(f" width: {argument}; ")) == (
        f"a{{{expected}}}",
        expected,
    )


@pytest.mark.parametrize(
    ("property_name", "value"),
    [
        pytest.param("border", "dashed none", id="border-after"),
        pytest.param("border", "none solid", id="border-before"),
        pytest.param("border", "none none", id="border-two-none"),
        pytest.param("border", "none red solid", id="border-short-color-before-style"),
        pytest.param("border-left", "solid none", id="border-side"),
        pytest.param("outline", "auto none", id="outline-auto"),
        pytest.param("outline", "none solid", id="outline-solid"),
        pytest.param("column-rule", "none dashed", id="column-rule"),
        pytest.param("border", "none var(--style)", id="dynamic-style"),
    ],
)
def test_minify_css_preserves_duplicate_border_styles(property_name: str, value: str) -> None:
    source: Final[str] = f"a{{{property_name}:{value}}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("property_name", "value"),
    [
        pytest.param("border", "medium thick", id="keyword-after"),
        pytest.param("border", "thin medium", id="keyword-before"),
        pytest.param("border", "medium medium", id="two-defaults"),
        pytest.param("border-left", "medium 1px", id="border-side-length"),
        pytest.param("border", "medium 0", id="unitless-zero"),
        pytest.param("outline", "medium thick solid", id="outline"),
        pytest.param("column-rule", "medium 1px solid", id="column-rule"),
        pytest.param("border", "medium var(--width)", id="dynamic-width"),
    ],
)
def test_minify_css_preserves_duplicate_border_widths(property_name: str, value: str) -> None:
    source: Final[str] = f"a{{{property_name}:{value}}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("medium", "none", id="width-only"),
        pytest.param("medium red", "red", id="short-color-name"),
        pytest.param("medium magenta", "#f0f", id="long-color-name"),
        pytest.param("medium rgb(1,2,3)", "#010203", id="color-function"),
        pytest.param("medium color-mix(in srgb,red,blue)", "color-mix(in srgb,red,blue)", id="modern-color"),
        pytest.param("medium #f00", "red", id="hash-color"),
        pytest.param("medium solid red", "solid red", id="style-and-color"),
    ],
)
def test_minify_css_drops_border_default_width_with_color(value: str, expected: str) -> None:
    assert minify_css(f"a{{border:{value}}}") == f"a{{border:{expected}}}"


@pytest.mark.parametrize(
    ("property_name", "value", "expected"),
    [
        pytest.param("border", "currentcolor red", "currentcolor red", id="named-color"),
        pytest.param("border", "currentcolor black", "currentcolor #000", id="five-letter-color"),
        pytest.param("border", "red currentcolor", "red currentcolor", id="reverse-order"),
        pytest.param("border", "currentcolor currentcolor", "currentcolor currentcolor", id="two-defaults"),
        pytest.param("border", "currentcolor solid red", "currentcolor solid red", id="style-and-other-color"),
        pytest.param("border-top", "currentcolor #fff", "currentcolor #fff", id="side-hash"),
        pytest.param("border", "currentcolor rgb(255,0,0)", "currentcolor red", id="color-function"),
        pytest.param("column-rule", "currentcolor red", "currentcolor red", id="column-rule"),
        pytest.param("border", "currentcolor var(--color)", "currentcolor var(--color)", id="substitution"),
    ],
)
def test_minify_css_preserves_duplicate_border_colors(property_name: str, value: str, expected: str) -> None:
    assert minify_css(f"a{{{property_name}:{value}}}") == f"a{{{property_name}:{expected}}}"


@pytest.mark.parametrize(
    ("property_name", "value", "expected"),
    [
        pytest.param("border", "none blurb none none", "none blurb none none", id="style"),
        pytest.param("outline", "none auto none", "none auto none", id="outline-style"),
        pytest.param("border", "medium blurb medium medium", "medium blurb medium medium", id="width"),
        pytest.param("column-rule", "currentcolor solid currentcolor", "currentcolor solid currentcolor", id="color"),
        pytest.param("border", "none medium blurb medium none", "none medium blurb medium none", id="style-and-width"),
        pytest.param("border", "none solid medium red", "none solid red", id="lone-width-after-kept-style"),
    ],
)
def test_minify_css_weighs_repeated_border_defaults_alike(property_name: str, value: str, expected: str) -> None:
    assert minify_css(f"a{{{property_name}:{value}}}") == f"a{{{property_name}:{expected}}}"


@pytest.mark.parametrize(
    ("property_name", "filler", "default"),
    [
        pytest.param("border", "blurb", "none", id="style"),
        pytest.param("outline", "tiny", "medium", id="width"),
        pytest.param("column-rule", "dotted", "currentcolor", id="color"),
    ],
)
def test_minify_css_repeated_border_defaults_scan_in_linear_time(
    property_name: str, filler: str, default: str, work_steps: WorkSteps
) -> None:
    work_steps.assert_linear(
        lambda n: partial(minify_css, f"a{{{property_name}:{' '.join([filler] * n + [default] * n)}}}"), (1000, 4000)
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("currentcolor", "none", id="color-only"),
        pytest.param("currentcolor solid", "solid", id="style"),
        pytest.param("currentcolor 2px", "2px", id="width"),
        pytest.param("currentcolor thin", "thin", id="named-width"),
        pytest.param("currentcolor 2px solid", "2px solid", id="width-and-style"),
        pytest.param("currentcolor 0", "0", id="zero-width"),
        pytest.param("currentcolor calc(1px + 2px)", "3px", id="calculated-width"),
        pytest.param("currentcolor calc(var(--x) + 1px)", "calc(var(--x) + 1px)", id="dynamic-width"),
        pytest.param("currentcolor none", "none", id="default-style"),
    ],
)
def test_minify_css_drops_single_border_color_default(value: str, expected: str) -> None:
    assert minify_css(f"a{{border:{value}}}") == f"a{{border:{expected}}}"


@pytest.mark.parametrize(
    ("property_name", "value", "expected"),
    [
        pytest.param("border", "none red", "red", id="border-color"),
        pytest.param("border", "none red medium", "red", id="border-short-color"),
        pytest.param("border", "none rgb(0 0 0)", "#000", id="border-color-function"),
        pytest.param("border", "none color(display-p3 0 0 0)", "color(display-p3 0 0 0)", id="border-wide-color"),
        pytest.param("border", "none currentcolor", "none", id="border-long-color"),
        pytest.param("border", "medium none currentcolor", "none", id="border-defaults"),
        pytest.param("outline", "none red", "red", id="outline-color"),
        pytest.param("column-rule", "none red", "red", id="column-rule-color"),
    ],
)
def test_minify_css_drops_single_border_style_default(property_name: str, value: str, expected: str) -> None:
    assert minify_css(f"a{{{property_name}:{value}}}") == f"a{{{property_name}:{expected}}}"


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("underline solid line-through", id="style-between-lines"),
        pytest.param("line-through solid underline", id="reversed-lines"),
        pytest.param("underline currentcolor overline", id="color-between-lines"),
        pytest.param("overline solid blink", id="blink-after-style"),
        pytest.param("none underline", id="default-with-line"),
    ],
)
def test_minify_css_preserves_split_decoration_lines(value: str) -> None:
    source: Final[str] = f"a{{text-decoration:{value}}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("solid underline line-through", "underline line-through", id="style-before-lines"),
        pytest.param("underline line-through solid", "underline line-through", id="style-after-lines"),
        pytest.param("underline overline currentcolor", "underline overline", id="color-after-lines"),
    ],
)
def test_minify_css_reduces_adjacent_decoration_lines(value: str, expected: str) -> None:
    assert minify_css(f"a{{text-decoration:{value}}}") == f"a{{text-decoration:{expected}}}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("0 0 red 0", "0 0 red 0", id="color-before-blur"),
        pytest.param("0 0 inset 0", "0 0 inset 0", id="inset-before-blur"),
        pytest.param("0 red 0 0", "0 red 0 0", id="color-between-offsets"),
        pytest.param("0 0 red 0 0", "0 0 red 0 0", id="color-before-blur-and-spread"),
        pytest.param("0 0 0 red 0", "0 0 0 red 0", id="color-before-spread"),
        pytest.param("0 0 inset 0 0", "0 0 inset 0 0", id="inset-before-blur-and-spread"),
        pytest.param("0 inset 0 0 blue 0", "0 inset 0 0 blue 0", id="inset-between-offsets"),
        pytest.param("0 0 0 red", "0 0 red", id="color-after-lengths"),
        pytest.param("red 0 0 0", "red 0 0", id="color-before-lengths"),
        pytest.param("0 0 0 0 red", "0 0 red", id="zero-blur-and-spread"),
        pytest.param("0 0 1px 0", "0 0 1px", id="zero-spread"),
    ],
)
def test_minify_css_box_shadow_length_order(value: str, expected: str) -> None:
    assert minify_css(f"a{{box-shadow:{value}}}") == f"a{{box-shadow:{expected}}}"


@pytest.mark.parametrize("property_name", ["border", "border-top", "outline", "column-rule"])
@pytest.mark.parametrize("value", ["none inherit", "inherit none", "medium initial", "unset none", "none revert-layer"])
def test_minify_css_keeps_mixed_border_wide_keyword(property_name: str, value: str) -> None:
    source: Final[str] = f"a{{{property_name}:{value}}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("property_name", "value", "expected"),
    [
        pytest.param("border", "medium solid currentcolor", "solid", id="border"),
        pytest.param("outline", "medium solid", "solid", id="outline"),
        pytest.param("column-rule", "medium solid currentcolor", "solid", id="column-rule"),
    ],
)
def test_minify_css_reduces_border_without_wide_keyword(property_name: str, value: str, expected: str) -> None:
    assert minify_css(f"a{{{property_name}:{value}}}") == f"a{{{property_name}:{expected}}}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("none sesame", "none sesame", id="none-with-shape"),
        pytest.param("none redish sesame", "none redish sesame", id="unknown-r-name-with-shape"),
        pytest.param("none dot", "none dot", id="none-with-dot"),
        pytest.param("none circle", "none circle", id="none-with-circle"),
        pytest.param("none triangle", "none triangle", id="none-with-triangle"),
        pytest.param("none double-circle", "none double-circle", id="none-with-double-circle"),
        pytest.param("none none", "none none", id="duplicate-none"),
        pytest.param("currentcolor red", "currentcolor red", id="currentcolor-with-color"),
        pytest.param("currentcolor blue", "currentcolor blue", id="currentcolor-with-blue"),
        pytest.param("currentcolor #fff", "currentcolor #fff", id="currentcolor-with-hash"),
        pytest.param("#fff currentcolor", "#fff currentcolor", id="hash-before-currentcolor"),
        pytest.param("currentcolor currentcolor", "currentcolor currentcolor", id="duplicate-currentcolor"),
        pytest.param("open currentcolor dot", "open currentcolor dot", id="split-open-dot"),
        pytest.param("dot currentcolor open", "dot currentcolor open", id="split-dot-open"),
        pytest.param("filled currentcolor sesame", "filled currentcolor sesame", id="split-filled-sesame"),
        pytest.param("none open", "none open", id="none-with-open"),
        pytest.param('none "x"', 'none "x"', id="none-with-string"),
        pytest.param('"x" none', '"x" none', id="string-before-none"),
        pytest.param("none,red", "none,red", id="comma"),
        pytest.param("none/ red", "none/red", id="slash"),
        pytest.param("none var(--em)", "none var(--em)", id="substitution"),
        pytest.param("none inherit", "none inherit", id="wide-keyword"),
        pytest.param("none initial", "none initial", id="initial-with-none"),
        pytest.param("none unset", "none unset", id="unset-with-none"),
        pytest.param("none revert", "none revert", id="revert-with-none"),
        pytest.param("none revert-layer", "none revert-layer", id="revert-layer-with-none"),
        pytest.param("revert-layer none", "revert-layer none", id="revert-layer-before-none"),
        pytest.param("none mystery(1)", "none mystery(1)", id="unknown-function"),
        pytest.param("none 2px", "none 2px", id="unexpected-dimension"),
        pytest.param("currentcolor hsl(47.3 83% 72%)", "currentcolor hsl(47.3 83% 72%)", id="duplicate-color-function"),
        pytest.param("none red", "red", id="valid-color"),
        pytest.param("none orange", "orange", id="valid-six-character-color"),
        pytest.param("none crimson", "crimson", id="valid-seven-character-color"),
        pytest.param("none transparent", "#0000", id="valid-long-color"),
        pytest.param("red none", "red", id="valid-reversed-color"),
        pytest.param("blue none", "blue", id="valid-reversed-blue"),
        pytest.param("none #fff", "#fff", id="valid-hash"),
        pytest.param("#fff none", "#fff", id="valid-reversed-hash"),
        pytest.param("currentcolor sesame", "sesame", id="valid-shape"),
        pytest.param("red currentcolor", "red currentcolor", id="color-before-currentcolor"),
        pytest.param("sesame currentcolor", "sesame", id="valid-reversed-shape"),
        pytest.param("currentcolor open sesame", "open sesame", id="valid-open-shape"),
        pytest.param('currentcolor "x"', '"x"', id="valid-string"),
        pytest.param('"x" currentcolor', '"x"', id="valid-reversed-string"),
        pytest.param("none color(display-p3 1 0 0)", "color(display-p3 1 0 0)", id="valid-color-function"),
        pytest.param("none currentcolor", "none", id="valid-defaults"),
        pytest.param("currentcolor none", "none", id="valid-reversed-defaults"),
    ],
)
def test_text_emphasis_defaults_preserve_validity(value: str, expected: str) -> None:
    source: Final[str] = f"a{{text-emphasis:{value};color:#ff0000}}"
    output: Final[str] = f"a{{text-emphasis:{expected};color:red}}"
    assert minify_css(source) == output


_TYPE_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{width:calc(1 - 1)}", "a{width:calc(0)}", id="number-zero-stays-number"),
    pytest.param("a{opacity:calc(1px - 1px)}", "a{opacity:calc(0px)}", id="length-zero-stays-length"),
    pytest.param("a{border-width:calc(1px + 0%)}", "a{border-width:calc(1px + 0%)}", id="zero-percent-keeps-type"),
    pytest.param("a{width:calc(1px + 0em)}", "a{width:calc(1px + 0em)}", id="mixed-length-zero-kept"),
    pytest.param("a{rotate:calc(0 * 1deg)}", "a{rotate:0deg}", id="zero-times-angle"),
    pytest.param("a{animation-duration:calc(1s * 0)}", "a{animation-duration:0s}", id="time-times-zero"),
    pytest.param("a{font-stretch:calc(0 * 1%)}", "a{font-stretch:0%}", id="zero-times-percent"),
    pytest.param("a{width:calc(0 * 1px)}", "a{width:calc(0px)}", id="zero-times-length"),
    pytest.param("a{width:10px;width:calc(0 * 2)}", "a{width:10px;width:calc(0)}", id="number-zero-fallback"),
    pytest.param("a{width:calc(0 * (1px + 1%))}", "a{width:calc(0 * (1px + 1%))}", id="zero-times-mixed"),
    pytest.param("a{rotate:calc(0 * (1deg + 1s))}", "a{rotate:calc(0 * (1deg + 1s))}", id="zero-times-invalid"),
    pytest.param("a{rotate:10deg;rotate:calc(0 * 1deg)}", "a{rotate:10deg;rotate:0deg}", id="angle-fallback"),
    pytest.param(
        "a{animation-duration:2s;animation-duration:calc(0 * 1s)}",
        "a{animation-duration:2s;animation-duration:0s}",
        id="time-fallback",
    ),
    pytest.param("a{width:calc(2px + 1px)}", "a{width:3px}", id="nonzero-folds"),
]


@pytest.mark.parametrize(("source", "expected"), _TYPE_CASES)
def test_calc_preserves_types(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _TYPE_CASES)
def test_calc_type_output_is_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


_CALC_BOUNDARY: Final[list[pytest.ParameterSet]] = [
    pytest.param("b{a:b(calc(9)var(--a))}", "b{a:b(9 var(--a))}", id="number-before-function"),
    pytest.param("a{b:x(calc(9)-x)}", "a{b:x(9 -x)}", id="number-before-minus-ident"),
    pytest.param("a{b:x(calc(9)%)}", "a{b:x(9 %)}", id="number-before-percent"),
    pytest.param("a{b:x(calc(9)\\30)}", "a{b:x(9 \\30)}", id="number-before-escape"),
    pytest.param("a{b:x(calc(9)u+0)}", "a{b:x(9 u+0)}", id="number-before-unicode-range"),
    pytest.param("a{b:f(x+calc(1))}", "a{b:f(x+ 1)}", id="plus-after-name-before-number"),
    pytest.param("a{b:f(calc(1)y)}", "a{b:f(1 y)}", id="number-before-name"),
    pytest.param("a{b:f(calc(1)-y)}", "a{b:f(1 -y)}", id="number-before-minus-name"),
    pytest.param("a{b:f(calc(1)e3)}", "a{b:f(1 e3)}", id="number-before-exponent-name"),
    pytest.param("a{b:f(+calc(1)y)}", "a{b:f(+ 1 y)}", id="plus-before-number-before-name"),
    pytest.param("a{b:x(calc(1px)calc(2px))}", "a{b:x(1px 2px)}", id="dimension-before-calc"),
    pytest.param("a{b:e(0.calc(7))}", "a{b:e(0. 7)}", id="dot-before-number"),
    pytest.param("a{b:x(1.calc(7))}", "a{b:x(1. 7)}", id="number-dot-before-number"),
    pytest.param("a{b:x(+calc(7))}", "a{b:x(+ 7)}", id="plus-before-number"),
    pytest.param("a{filter:calc(9)url(x)}", "a{filter:9 url(x)}", id="filter-number-before-url"),
    pytest.param("a{b:x(rgb(calc(1),0,0)var(--a))}", "a{b:x(#010000 var(--a))}", id="color-calc-before-function"),
    pytest.param("a{b:x(rgb(1,0,0)var(--a))}", "a{b:x(#010000 var(--a))}", id="color-before-function"),
    pytest.param("a{b:x(calc(9)1)}", "a{b:x(9 1)}", id="number-before-number"),
    pytest.param("a{b:x(calc(9))}", "a{b:x(9)}", id="last-in-function"),
    pytest.param("a{b:x(1,calc(9))}", "a{b:x(1,9)}", id="after-comma"),
    pytest.param("a{b:calc((1+2", "a{b:calc((1 2))}", id="open-group-with-leftover"),
    pytest.param("a{b:calc((1", "a{b:1}", id="open-nested-group"),
    pytest.param("a{b:calc((1px", "a{b:1px}", id="open-nested-group-dimension"),
    pytest.param("a{b:x(calc((1", "a{b:x(1)}", id="open-nested-group-in-function"),
]


@pytest.mark.parametrize(("source", "expected"), _CALC_BOUNDARY)
def test_calc_unwrap_keeps_token_boundary(source: str, expected: str) -> None:
    once: Final[str] = minify_css(source)
    assert once == expected
    assert minify_css(once) == once


@pytest.mark.parametrize("seed", range(400))
def test_calc_unwrap_keeps_token_boundary_over_generated_neighbors(seed: int) -> None:
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    left = rng.choice(("", "0.", "1.", ".", "+", "x+", "%", '"s"', "/", ","))
    right = rng.choice((
        "",
        "var(--a)",
        "-x",
        "x",
        "y",
        "e3",
        "%",
        "1",
        ".5",
        "+1",
        "-1",
        "#fff",
        '"s"',
        "url(x)",
        "(1)",
        "\\e",
        "/",
        ",",
    ))
    number = rng.choice(("9", "1px", ".5em", "-1", "50%", "2.5", "+3"))
    once: Final[str] = minify_css(f"a{{b:x({left}calc({number}){right})}}")
    assert minify_css(once) == once
    assert _value_shape(once) == _value_shape(f"a{{b:x({left} {number} {right})}}")


def _value_shape(source: str) -> list[_Shape]:
    rule = tinycss2.parse_stylesheet(source, skip_comments=True, skip_whitespace=True)[0]
    declaration = tinycss2.parse_declaration_list(rule.content, skip_comments=True, skip_whitespace=True)[0]
    return _token_shape(declaration.value)


def _token_shape(
    tokens: list[Any],  # simplint: ignore[imprecise-annotation]  # tinycss2 nodes share no static type
) -> list[_Shape]:
    shape: list[_Shape] = []
    for token in tokens:
        if token.type in {"whitespace", "comment"}:
            continue
        if token.type == "function":
            shape += [("function", token.lower_name), *_token_shape(token.arguments), ("close",)]
        elif token.type.endswith(" block"):
            shape += [(token.type,), *_token_shape(token.content), ("close",)]
        else:
            shape.append((token.type, getattr(token, "value", None), getattr(token, "unit", None)))
    return shape


_Shape = tuple[str | float | None, ...]


@pytest.mark.parametrize(
    ("property_name", "keyword"),
    [
        pytest.param("margin", "inherit", id="margin-inherit"),
        pytest.param("margin", "initial", id="margin-initial"),
        pytest.param("margin", "unset", id="margin-unset"),
        pytest.param("margin", "revert", id="margin-revert"),
        pytest.param("margin", "revert-layer", id="margin-revert-layer"),
        pytest.param("padding", "inherit", id="padding"),
        pytest.param("border-width", "inherit", id="border-width"),
        pytest.param("border-style", "inherit", id="border-style"),
        pytest.param("inset", "inherit", id="inset"),
        pytest.param("border-radius", "inherit", id="border-radius"),
        pytest.param("scroll-margin", "inherit", id="scroll-margin"),
        pytest.param("scroll-padding", "inherit", id="scroll-padding"),
        pytest.param("gap", "inherit", id="gap"),
        pytest.param("grid-gap", "inherit", id="grid-gap"),
        pytest.param("overflow", "inherit", id="overflow"),
        pytest.param("overscroll-behavior", "inherit", id="overscroll-behavior"),
    ],
)
def test_minify_css_box_preserves_repeated_wide_keyword(property_name: str, keyword: str) -> None:
    source = f"a{{{property_name}:{keyword} {keyword}}}"
    assert minify_css(source) == source


def test_minify_css_box_preserves_valid_fallback() -> None:
    source = "a{margin:1px;margin:inherit inherit}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{margin:1px 1px}", "a{margin:1px}", id="margin"),
        pytest.param("a{overflow:hidden hidden}", "a{overflow:hidden}", id="overflow"),
    ],
)
def test_minify_css_box_still_collapses_equal_values(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("normal normal normal normal normal 16px serif", id="five-defaults"),
        pytest.param("normal normal normal normal normal normal 16px serif", id="six-defaults"),
        pytest.param("italic normal normal normal normal 16px serif", id="style-plus-four-defaults"),
        pytest.param("normal normal normal normal normal 16px/normal serif", id="with-line-height"),
        pytest.param("oblique 20deg normal normal normal normal 16px serif", id="oblique-angle-plus-four-defaults"),
        pytest.param("normal normal normal normal normal 0 serif", id="zero-font-size"),
        pytest.param("normal normal normal normal normal medium serif", id="keyword-font-size"),
        pytest.param("normal normal normal normal normal 400 16px serif", id="numeric-weight"),
        pytest.param("oblique normal normal normal normal 16px serif", id="oblique-without-angle"),
    ],
)
def test_minify_css_keeps_overlong_font_options(value: str) -> None:
    source = f"a{{font:{value}}}"
    assert minify_css(source) == source


def test_minify_css_keeps_overlong_calculated_font_size_invalid() -> None:
    assert minify_css("a{font:normal normal normal normal normal calc(16px) serif}") == (
        "a{font:normal normal normal normal normal 16px serif}"
    )


def test_minify_css_quoted_hyphen_family_settles_in_one_pass() -> None:
    assert minify_css("a{font:x -E}") == "a{font:x '-e'}"


@pytest.mark.parametrize(
    "source",
    [
        'a{font:16px "Times New Roman" oblique}',
        'a{font:16px foo "Times New Roman"}',
        'a{font-family:"Times New Roman" oblique}',
        'a{font-family:foo "Times New Roman"}',
        'a{font-family:"Times New Roman" "Arial"}',
        'a{font-family:foo/"Times New Roman"}',
        'a{font-family:"Times New Roman"/foo}',
        'a{font-family:""}',
    ],
)
def test_minify_css_preserves_adjacent_quoted_font_family(source: str) -> None:
    assert minify_css(source) == source


def test_minify_css_keeps_later_adjacent_quoted_font_family_invalid() -> None:
    assert minify_css('a{font-family:"Arial","Times New Roman" oblique}') == (
        'a{font-family:arial,"Times New Roman" oblique}'
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("1.2 20px / normal 20px normal", "1.2 20px/normal 20px normal", id="spaced-slash"),
        pytest.param("16px/normal 20px serif", "16px/normal 20px serif", id="unspaced-slash"),
    ],
)
def test_minify_css_keeps_misplaced_normal_after_font_slash(value: str, expected: str) -> None:
    assert minify_css(f"a{{font:{value}}}") == f"a{{font:{expected}}}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("normal normal normal normal 16px serif", "16px serif", id="four-defaults"),
        pytest.param("normal normal normal normal 16px/normal serif", "16px serif", id="with-line-height"),
        pytest.param("normal normal 16px Normal", "16px Normal", id="normal-family-name"),
        pytest.param("normal normal normal normal 0 serif", "0 serif", id="valid-zero-font-size"),
        pytest.param("normal normal normal normal 16px Times New Roman", "16px Times New Roman", id="multiword-family"),
        pytest.param("normal normal normal normal calc(16px) serif", "16px serif", id="valid-calculated-size"),
        pytest.param(
            "oblique 20deg normal normal normal 16px serif",
            "oblique 20deg 16px serif",
            id="oblique-angle-with-four-options",
        ),
    ],
)
def test_minify_css_still_shortens_valid_font_options(value: str, expected: str) -> None:
    assert minify_css(f"a{{font:{value}}}") == f"a{{font:{expected}}}"


@pytest.mark.parametrize("keyword", ["inherit", "initial", "unset"])
def test_minify_css_preserves_wide_keyword_after_font_size(keyword: str) -> None:
    source = f"a{{font:16px bold {keyword} x}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("hsl(.5turn 100% 50%)", "hsl(.5turn 100% 50%)", id="turn-hue"),
        pytest.param("hsl(200grad 100% 50%)", "hsl(200grad 100% 50%)", id="grad-hue"),
        pytest.param("hsl(3.14159rad 100% 50%)", "hsl(3.14159rad 100% 50%)", id="radian-hue"),
        pytest.param("rgb(255px 0 0)", "rgb(255px 0 0)", id="invalid-rgb-channel-unit"),
        pytest.param("rgb(255s 0 0)", "rgb(255s 0 0)", id="invalid-one-letter-unit"),
        pytest.param("rgb(255 0 0 / .5px)", "rgb(255 0 0 / .5px)", id="invalid-alpha-unit"),
        pytest.param("hsl(180 100% 50%)", "#0ff", id="unitless-hue-control"),
        pytest.param("rgb(255 0 0)", "red", id="unitless-rgb-control"),
    ],
)
def test_minify_css_preserves_color_number_units(value: str, expected: str) -> None:
    assert minify_css(f"a{{color:{value}}}") == f"a{{color:{expected}}}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("none none", "none none", id="duplicate-none"),
        pytest.param("solid solid", "solid solid", id="duplicate-solid"),
        pytest.param("currentcolor currentcolor", "currentcolor currentcolor", id="duplicate-currentcolor"),
        pytest.param("none underline", "none underline", id="none-with-line"),
        pytest.param("underline none", "underline none", id="line-with-none"),
        pytest.param("none overline", "none overline", id="none-with-overline"),
        pytest.param("none line-through", "none line-through", id="none-with-line-through"),
        pytest.param("none blink", "none blink", id="none-with-blink"),
        pytest.param("none spelling-error", "none spelling-error", id="none-with-spelling-error"),
        pytest.param("none grammar-error", "none grammar-error", id="none-with-grammar-error"),
        pytest.param("solid wavy", "solid wavy", id="solid-with-style"),
        pytest.param("solid double", "solid double", id="solid-with-double"),
        pytest.param("solid dotted", "solid dotted", id="solid-with-dotted"),
        pytest.param("solid dashed", "solid dashed", id="solid-with-dashed"),
        pytest.param("currentcolor red", "currentcolor red", id="currentcolor-with-color"),
        pytest.param("none,solid", "none,solid", id="comma"),
        pytest.param("solid/none", "solid/none", id="slash"),
        pytest.param("none inherit", "none inherit", id="wide-keyword"),
        pytest.param("none initial", "none initial", id="initial-with-none"),
        pytest.param("none unset", "none unset", id="unset-with-none"),
        pytest.param("none revert", "none revert", id="revert-with-none"),
        pytest.param("none revert-layer", "none revert-layer", id="revert-layer-with-none"),
        pytest.param("solid var(--decoration)", "solid var(--decoration)", id="substitution"),
        pytest.param("none color(display-p3 1 0 0)", "color(display-p3 1 0 0)", id="valid-color-function"),
        pytest.param("none hsl(47.3 83% 72%)", "hsl(47.3 83% 72%)", id="valid-unfolded-hsl"),
        pytest.param("currentcolor hsl(47.3 83% 72%)", "currentcolor hsl(47.3 83% 72%)", id="duplicate-color-function"),
        pytest.param("none calc(var(--width))", "calc(var(--width))", id="valid-math-function"),
        pytest.param("none mystery(1px)", "none mystery(1px)", id="unknown-function"),
        pytest.param('none "x"', 'none "x"', id="unexpected-token"),
        pytest.param("none solid", "none", id="valid-defaults"),
        pytest.param("solid none", "none", id="valid-reversed-defaults"),
        pytest.param("currentcolor none solid", "none", id="valid-all-defaults"),
        pytest.param("white none solid", "#fff", id="valid-color"),
        pytest.param("underline overline solid", "underline overline", id="valid-lines"),
        pytest.param("none red", "red", id="valid-named-color"),
        pytest.param("currentcolor 2px", "2px", id="valid-thickness"),
        pytest.param("none auto", "auto", id="valid-auto-thickness"),
        pytest.param("none from-font", "from-font", id="valid-from-font-thickness"),
        pytest.param("none 10%", "10%", id="valid-percent-thickness"),
        pytest.param("none 0", "0", id="valid-zero-thickness"),
        pytest.param("none #fff", "#fff", id="valid-hash-color"),
        pytest.param("#fff none", "#fff", id="valid-hash-first"),
    ],
)
def test_text_decoration_defaults_preserve_validity(value: str, expected: str) -> None:
    source: Final[str] = f"a {{ text-decoration: {value}; color: #ff0000 }}"
    output: Final[str] = f"a{{text-decoration:{expected};color:red}}"
    assert minify_css(source) == output


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("red,blue", id="comma"),
        pytest.param("red/blue", id="slash"),
        pytest.param(",red", id="leading-comma"),
        pytest.param("red,", id="trailing-comma"),
    ],
)
def test_minify_css_border_color_preserves_invalid_separator(value: str) -> None:
    source = f"a{{border-color:{value}}}"
    assert minify_css(source) == source


def test_minify_css_border_color_preserves_valid_fallback() -> None:
    source = "a{border-color:blue;border-color:red,green}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{flex-basis:0foo}", "a{flex-basis:0foo}", id="basis-unknown-unit"),
        pytest.param("a{flex-basis:0deg}", "a{flex-basis:0deg}", id="basis-angle"),
        pytest.param("a{flex-basis:0s}", "a{flex-basis:0s}", id="basis-time"),
        pytest.param("a{flex-basis:0py}", "a{flex-basis:0py}", id="basis-similar-unit"),
        pytest.param("a{flex-basis:0.1}", "a{flex-basis:.1}", id="basis-unitless-fraction"),
        pytest.param("a{flex-basis:1.0}", "a{flex-basis:1}", id="basis-unitless-nonzero"),
        pytest.param(
            "a{background-position:left 0foo top}", "a{background-position:0foo 0}", id="position-unknown-unit"
        ),
        pytest.param("a{background-position:left 0deg top}", "a{background-position:0deg 0}", id="position-angle"),
        pytest.param("a{background:url(x) left 0foo top 0}", "a{background:url(x)0foo 0}", id="background-layer"),
        pytest.param("a{box-shadow:1px 2px 0foo red}", "a{box-shadow:1px 2px 0foo red}", id="shadow-unknown-unit"),
        pytest.param("a{box-shadow:1px 2px 0deg red}", "a{box-shadow:1px 2px 0deg red}", id="shadow-angle"),
        pytest.param("a{box-shadow:1px 2px 0% red}", "a{box-shadow:1px 2px 0% red}", id="shadow-percentage"),
        pytest.param("a{flex-basis:0px}", "a{flex-basis:0}", id="valid-basis-length"),
        pytest.param("a{flex-basis:0em}", "a{flex-basis:0}", id="valid-basis-relative-length"),
        pytest.param("a{flex-basis:0%}", "a{flex-basis:0%}", id="valid-basis-percentage"),
        pytest.param("a{background-position:left 0px top}", "a{background-position:0 0}", id="valid-position-length"),
        pytest.param(
            "a{background-position:left 0% top}", "a{background-position:0 0}", id="valid-position-percentage"
        ),
        pytest.param("a{background-position:left 1 top}", "a{background-position:1 0}", id="position-unitless"),
        pytest.param("a{box-shadow:1px 2px 0px red}", "a{box-shadow:1px 2px red}", id="valid-shadow-length"),
        pytest.param("a{box-shadow:1px 2px 0em red}", "a{box-shadow:1px 2px red}", id="valid-shadow-em"),
        pytest.param("a{box-shadow:1px 2px 0pt red}", "a{box-shadow:1px 2px red}", id="valid-shadow-pt"),
    ],
)
def test_minify_css_zero_dimensions_keep_their_roles(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("U+0042-0041", "U+0042-0041", id="reversed-alone"),
        pytest.param("U+0042-0041,U+0043", "U+0042-0041,U+0043", id="reversed-first"),
        pytest.param("U+0041,U+0042-0041", "U+0041,U+0042-0041", id="reversed-last"),
        pytest.param("U+0042-0042", "U+42", id="equal-boundaries"),
        pytest.param("U+0041-0042", "U+41-42", id="ascending-control"),
    ],
)
def test_minify_css_preserves_reversed_unicode_ranges(value: str, expected: str) -> None:
    assert minify_css(f"@font-face{{font-family:x;src:url(x);unicode-range:{value}}}") == (
        f"@font-face{{font-family:x;src:url(x);unicode-range:{expected}}}"
    )


@pytest.mark.parametrize("count", [65, 1024])
def test_minify_css_unicode_range_nearly_reversed_sorts(count: int) -> None:
    ranges: Final[list[str]] = [f"U+{index * 2:X}" for index in range(count)]
    nearly_reversed: Final[list[str]] = ranges[::-1]
    middle: Final[int] = count // 2
    nearly_reversed[middle], nearly_reversed[middle + 1] = nearly_reversed[middle + 1], nearly_reversed[middle]
    assert minify_css(f"@font-face{{unicode-range:{','.join(nearly_reversed)}}}") == (
        f"@font-face{{unicode-range:{','.join(ranges)}}}"
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("U+0", "U+0", id="zero"),
        pytest.param("U+0-0", "U+0", id="zero-range-collapses"),
        pytest.param("U+0-10", "U+0-10", id="zero-start-range"),
        pytest.param("U+ABCDEF", "U+ABCDEF", id="uppercase-digits"),
        pytest.param("U+10FFFF", "U+10FFFF", id="max-code-point"),
        pytest.param("U+F0000-10FFFF", "U+F0000-10FFFF", id="six-digit-range"),
        pytest.param("U+0??", "U+??", id="zero-prefix-wildcard"),
        pytest.param("U+10F??", "U+10F??", id="prefix-wildcard"),
        pytest.param("U+4??,U+5??", "U+400-5FF", id="adjacent-wildcards-merge"),
        pytest.param("U+0-FFFFFF", "U+??????", id="six-wildcards"),
    ],
)
def test_minify_css_unicode_range_spelling(value: str, expected: str) -> None:
    assert minify_css(f"@font-face{{font-family:x;src:url(x);unicode-range:{value}}}") == (
        f"@font-face{{font-family:x;src:url(x);unicode-range:{expected}}}"
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "a{background-position:right 10.5% bottom 20.5%}",
            "a{background-position:right 10.5% bottom 20.5%}",
            id="fractional-both-axes",
        ),
        pytest.param(
            "a{background-position:right .5% bottom .5%}",
            "a{background-position:right .5% bottom .5%}",
            id="fractional-below-one",
        ),
        pytest.param(
            "a{background-position:left 10% bottom 20.5%}",
            "a{background-position:left 10% bottom 20.5%}",
            id="fractional-vertical-offset",
        ),
        pytest.param(
            "a{background-position:right -10.5% bottom 20%}",
            "a{background-position:right -10.5% top 80%}",
            id="negative-fractional",
        ),
        pytest.param(
            "a{background-position:right 1e2% bottom 20%}",
            "a{background-position:0 80%}",
            id="normalized-integer-exponent",
        ),
        pytest.param(
            "a{background-position:right 1000000000000000000% bottom 20%}",
            "a{background-position:right 1e18% top 80%}",
            id="large-number",
        ),
        pytest.param(
            "a{background-position:right 12345678901234567890% bottom 20%}",
            "a{background-position:right 12345678901234567890% top 80%}",
            id="overlong-integer",
        ),
        pytest.param(
            "a{background:url(x) right 10.5% bottom 20.5%}",
            "a{background:url(x)right 10.5% bottom 20.5%}",
            id="background-shorthand",
        ),
        pytest.param(
            "a{background-position:right -10% bottom 20%}",
            "a{background-position:110% 80%}",
            id="negative-integer-control",
        ),
        pytest.param(
            "a{background-position:right 10% bottom 20%}",
            "a{background-position:90% 80%}",
            id="integer-control",
        ),
    ],
)
def test_minify_css_position_fractional_offsets(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("U+41,,U+42", "U+41,,U+42", id="repeated-comma"),
        pytest.param(",U+41", ",U+41", id="leading-comma"),
        pytest.param("U+41,", "U+41,", id="trailing-comma"),
        pytest.param("U+41 U+42", "U+41 U+42", id="missing-comma"),
        pytest.param("U+41/**/U+42", "U+41/**/U+42", id="comment-without-comma"),
        pytest.param("U+41,U+42", "U+41-42", id="valid-comma"),
    ],
)
def test_minify_css_preserves_invalid_unicode_range_lists(value: str, expected: str) -> None:
    assert minify_css(f"@font-face{{font-family:x;src:url(x);unicode-range:{value}}}") == (
        f"@font-face{{font-family:x;src:url(x);unicode-range:{expected}}}"
    )


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("400 400 16px serif", id="two-default-weights"),
        pytest.param("bold 400 16px serif", id="bold-then-default"),
        pytest.param("400 bold 16px serif", id="default-then-bold"),
        pytest.param("bold bold 16px serif", id="two-bold-weights"),
        pytest.param("bolder 400 16px serif", id="relative-heavier-then-default"),
        pytest.param("lighter 400 16px serif", id="relative-lighter-then-default"),
    ],
)
def test_minify_css_keeps_duplicate_font_weights(value: str) -> None:
    source = f"a{{font:{value}}}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("400 16px serif", "16px serif", id="single-default-weight"),
        pytest.param("bold 16px serif", "700 16px serif", id="single-bold-weight"),
        pytest.param("bold normal 16px serif", "700 16px serif", id="weight-and-other-default"),
        pytest.param("bold 16px/400 serif", "700 16px/400 serif", id="numeric-line-height"),
        pytest.param("bolder 16px serif", "bolder 16px serif", id="single-relative-weight"),
        pytest.param("blur 400 16px serif", "blur 16px serif", id="b-prefix-nonweight"),
        pytest.param("light 400 16px serif", "light 16px serif", id="l-prefix-nonweight"),
    ],
)
def test_minify_css_still_shortens_one_font_weight(value: str, expected: str) -> None:
    assert minify_css(f"a{{font:{value}}}") == f"a{{font:{expected}}}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{gap:1px 2px 1px}", "a{gap:1px 2px 1px}", id="gap-three"),
        pytest.param("a{grid-gap:1px 2px 1px}", "a{grid-gap:1px 2px 1px}", id="grid-gap-three"),
        pytest.param("a{overflow:hidden scroll hidden}", "a{overflow:hidden scroll hidden}", id="overflow-three"),
        pytest.param(
            "a{overscroll-behavior:contain auto contain}",
            "a{overscroll-behavior:contain auto contain}",
            id="overscroll-three",
        ),
        pytest.param("a{gap:1px 2px 1px 2px}", "a{gap:1px 2px 1px 2px}", id="gap-four"),
    ],
)
def test_minify_css_preserves_overlong_two_value_boxes(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{gap:1px 1px}", "a{gap:1px}", id="gap"),
        pytest.param("a{grid-gap:1px 1px}", "a{grid-gap:1px}", id="grid-gap"),
        pytest.param("a{overflow:hidden hidden}", "a{overflow:hidden}", id="overflow"),
        pytest.param("a{overscroll-behavior:contain contain}", "a{overscroll-behavior:contain}", id="overscroll"),
        pytest.param("a{margin:1px 2px 1px}", "a{margin:1px 2px}", id="margin-three"),
    ],
)
def test_minify_css_collapses_valid_box_values(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{outline:invert}", "a{outline:invert}", id="lone"),
        pytest.param("a{outline:medium none invert}", "a{outline:invert}", id="with-defaults"),
        pytest.param("a{outline:invert red}", "a{outline:invert red}", id="with-color"),
        pytest.param("a{outline:invert!important}", "a{outline:invert!important}", id="important"),
    ],
)
def test_minify_css_outline_keeps_retired_invert(source: str, expected: str) -> None:
    assert minify_css(source) == expected


def test_minify_css_outline_still_drops_current_defaults() -> None:
    assert minify_css("a{outline:medium none}") == "a{outline:none}"


@pytest.mark.parametrize(
    "keyword",
    ["inherit", "initial", "unset", "revert", "revert-layer"],
)
def test_minify_css_border_color_preserves_repeated_wide_keyword(keyword: str) -> None:
    source = f"a{{border-color:{keyword} {keyword}}}"
    assert minify_css(source) == source


def test_minify_css_border_color_preserves_wide_keyword_fallback() -> None:
    source = "a{border-color:blue;border-color:inherit inherit}"
    assert minify_css(source) == source


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("red red", "red", id="color"),
        pytest.param("rebeccapurple rebeccapurple", "#639", id="long-color"),
        pytest.param("currentColor currentColor", "initial", id="current-color"),
    ],
)
def test_minify_css_border_color_still_collapses_colors(value: str, expected: str) -> None:
    assert minify_css(f"a{{border-color:{value}}}") == f"a{{border-color:{expected}}}"


def test_minify_css_border_color_still_collapses_non_wide_identifier() -> None:
    assert minify_css("a{border-color:revertish revertish}") == "a{border-color:revertish}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("red red red red", "red", id="four-values"),
        pytest.param("var(--x)", "var(--x)", id="one-variable"),
        pytest.param(
            "color(display-p3 1 0 0) color(display-p3 1 0 0)",
            "color(display-p3 1 0 0)",
            id="single-color-function",
        ),
        pytest.param("red red red red red", "red red red red red", id="five-values"),
        pytest.param(
            "currentColor currentColor currentColor currentColor currentColor",
            "currentcolor currentcolor currentcolor currentcolor currentcolor",
            id="five-currentcolor-values",
        ),
    ],
)
def test_minify_css_border_color_equal_values(value: str, expected: str) -> None:
    assert minify_css(f"a{{border-color:{value}}}") == f"a{{border-color:{expected}}}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("var(--x) var(--x)", "var(--x)var(--x)", id="variable"),
        pytest.param("env(x) env(x) env(x)", "env(x)env(x)env(x)", id="environment"),
        pytest.param(
            "attr(data-x color) attr(data-x color) attr(data-x color) attr(data-x color)",
            "attr(data-x color)attr(data-x color)attr(data-x color)attr(data-x color)",
            id="attribute",
        ),
    ],
)
def test_minify_css_border_color_preserves_repeated_substitutions(value: str, expected: str) -> None:
    source: Final[str] = f"a{{border-color:{value}}}"
    assert minify_css(source) == f"a{{border-color:{expected}}}"


_CALC_RANGE_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{width:calc(0px - 1px)}", "a{width:calc(-1px)}", id="width-clamps-negative"),
    pytest.param("a{padding:calc(1px - 2px)}", "a{padding:calc(-1px)}", id="padding-clamps-negative"),
    pytest.param("a{opacity:calc(0 - 1)}", "a{opacity:calc(-1)}", id="opacity-clamps-negative"),
    pytest.param("a{margin:calc(0px - 1px)}", "a{margin:-1px}", id="margin-allows-negative"),
    pytest.param("a{margin-left:calc(0px - 1px)}", "a{margin-left:-1px}", id="margin-side-allows-negative"),
    pytest.param("a{inset:calc(0px - 1px)}", "a{inset:-1px}", id="inset-allows-negative"),
    pytest.param(
        "a{inset-inline-start:calc(0px - 1px)}", "a{inset-inline-start:-1px}", id="inset-side-allows-negative"
    ),
    pytest.param("a{top:calc(0px - 1px)}", "a{top:-1px}", id="top-allows-negative"),
    pytest.param("a{right:calc(0px - 1px)}", "a{right:-1px}", id="right-allows-negative"),
    pytest.param("a{bottom:calc(0px - 1px)}", "a{bottom:-1px}", id="bottom-allows-negative"),
    pytest.param("a{left:calc(0px - 1px)}", "a{left:-1px}", id="left-allows-negative"),
    pytest.param("a{z-index:calc(0 - 1)}", "a{z-index:-1}", id="z-index-allows-negative"),
    pytest.param("a{order:calc(0 - 1)}", "a{order:-1}", id="order-allows-negative"),
    pytest.param("a{text-indent:calc(0px - 1px)}", "a{text-indent:-1px}", id="text-indent-allows-negative"),
    pytest.param("a{transform:translateX(calc(0px - 1px))}", "a{transform:translateX(-1px)}", id="nested-calc"),
    pytest.param(
        "a{width:var(--x,calc(0px - 1px))}",
        "a{width:var(--x,calc(-1px))}",
        id="var-fallback-keeps-clamp",
    ),
    pytest.param(
        "a{width:env(foo,calc(0px - 1px))}",
        "a{width:env(foo,calc(-1px))}",
        id="env-fallback-keeps-clamp",
    ),
]


@pytest.mark.parametrize(("source", "expected"), _CALC_RANGE_CASES)
def test_minify_css_calc_range(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("p { color: red } ] { color: red }", "p{color:red}]{color:red}", id="unmatched-close-bracket"),
        pytest.param("] { color: red } p { color: red }", "]{color:red}p{color:red}", id="invalid-before-valid"),
        pytest.param("p { color: red } ,q { color: red }", "p{color:red},q{color:red}", id="leading-comma"),
        pytest.param("p { color: red } q, { color: red }", "p{color:red}q,{color:red}", id="trailing-comma"),
        pytest.param("p { color: red } q,,r { color: red }", "p{color:red}q,,r{color:red}", id="empty-arm"),
        pytest.param("p { color: red } q[] { color: red }", "p{color:red}q[]{color:red}", id="empty-attribute"),
        pytest.param("p { color: red } q[a]] { color: red }", "p{color:red}q[a]]{color:red}", id="extra-bracket"),
        pytest.param("p { color: red } q..r { color: red }", "p{color:red}q..r{color:red}", id="empty-class"),
        pytest.param("p { color: red } q > { color: red }", "p{color:red}q>{color:red}", id="trailing-combinator"),
        pytest.param("p { color: red } # { color: red }", "p{color:red}#{color:red}", id="bare-id"),
        pytest.param("p { color: red } : { color: red }", "p{color:red}:{color:red}", id="bare-pseudo"),
        pytest.param("p { color: red } :not() { color: red }", "p{color:red}:not(){color:red}", id="empty-function"),
        pytest.param("p { color: red } [=x] { color: red }", "p{color:red}[=x]{color:red}", id="missing-attr-name"),
        pytest.param('p { color: red } ["x"] { color: red }', 'p{color:red}["x"]{color:red}', id="quoted-attr-name"),
        pytest.param("p { color: red } [a=] { color: red }", "p{color:red}[a=]{color:red}", id="missing-attr-value"),
        pytest.param("p { color: red } [a~] { color: red }", "p{color:red}[a~]{color:red}", id="missing-attr-operator"),
        pytest.param(
            "p { color: red } [a*x] { color: red }", "p{color:red}[a*x]{color:red}", id="invalid-attr-operator"
        ),
        pytest.param(
            "p { color: red } [a!x] { color: red }", "p{color:red}[a!x]{color:red}", id="unknown-attr-operator"
        ),
        pytest.param("p { color: red } [a { color: red }", "p{color:red}[a { color: red }", id="unclosed-attribute"),
        pytest.param(
            "p { color: red } [a=foo { color: red }", "p{color:red}[a=foo { color: red }", id="unclosed-attr-value"
        ),
        pytest.param(
            "p { color: red } [a=foo x] { color: red }", "p{color:red}[a=foo x]{color:red}", id="invalid-attr-flag"
        ),
        pytest.param("p { color: red } [a=foo I] { color: red }", "p,[a=foo I]{color:red}", id="uppercase-attr-flag"),
        pytest.param(
            "p { color: red } [a=foo ii] { color: red }", "p{color:red}[a=foo ii]{color:red}", id="repeated-attr-flag"
        ),
        pytest.param(
            "p { color: red } [a=foo ix] { color: red }",
            "p{color:red}[a=foo ix]{color:red}",
            id="invalid-attr-flag-suffix",
        ),
        pytest.param(
            "p { color: red } [a=foo i x] { color: red }",
            "p{color:red}[a=foo i x]{color:red}",
            id="attr-flag-extra-token",
        ),
        pytest.param("p { color: red } [a|=x] { color: red }", "p,[a|=x]{color:red}", id="attr-prefix-operator"),
        pytest.param("p { color: red } [a~=x] { color: red }", "p,[a~=x]{color:red}", id="attr-word-operator"),
        pytest.param("p { color: red } [a^=x] { color: red }", "p,[a^=x]{color:red}", id="attr-starts-operator"),
        pytest.param("p { color: red } [a$=x] { color: red }", "p,[a$=x]{color:red}", id="attr-ends-operator"),
        pytest.param("p { color: red } [a*=x] { color: red }", "p,[a*=x]{color:red}", id="attr-contains-operator"),
        pytest.param(
            "p { color: red } [a=foo s] { color: red }", "p{color:red}[a=foo s]{color:red}", id="unsupported-attr-flag"
        ),
        pytest.param("p { color: red } [a=foo i] { color: red }", "p,[a=foo i]{color:red}", id="supported-attr-flag"),
        pytest.param("p { color: red } [a=foo i ] { color: red }", "p,[a=foo i ]{color:red}", id="attr-flag-trivia"),
        pytest.param("p { color: red } [a ] { color: red }", "p,[a ]{color:red}", id="attr-presence-trivia"),
        pytest.param('p { color: red } [a="x\\q"] { color: red }', 'p,[a="x\\q"]{color:red}', id="quoted-attr-escape"),
        pytest.param("p { color: red } :active { color: red }", "p,:active{color:red}", id="valid-active"),
        pytest.param("p { color: red } :focus { color: red }", "p,:focus{color:red}", id="valid-focus"),
        pytest.param("p { color: red } :checked { color: red }", "p,:checked{color:red}", id="valid-checked"),
        pytest.param("p { color: red } ::before { color: red }", "p,:before{color:red}", id="valid-pseudo-element"),
        pytest.param("p { color: red } :before { color: red }", "p,:before{color:red}", id="legacy-pseudo-element"),
        pytest.param("p { color: red } ::marker { color: red }", "p,::marker{color:red}", id="modern-pseudo-element"),
        pytest.param("p { color: red } section { color: red }", "p,section{color:red}", id="valid-long-type"),
        pytest.param(
            "p { color: red } section.longclassname:hover { color: red }",
            "p,section.longclassname:hover{color:red}",
            id="long-complex-selector",
        ),
        pytest.param("p { color: red } .1 { color: red }", "p{color:red}.1{color:red}", id="invalid-class-start"),
        pytest.param("p { color: red } q > r { color: red }", "p,q>r{color:red}", id="valid-child-combinator"),
        pytest.param("p { color: red } q[a]r { color: red }", "p{color:red}q[a]r{color:red}", id="adjacent-type"),
        pytest.param("p { color: red } q\\:r { color: red }", "p{color:red}q\\:r{color:red}", id="escaped-type"),
        pytest.param("p { color: red } q r { color: red }", "p,q r{color:red}", id="descendant-combinator"),
        pytest.param("p { color: red } q+u { color: red }", "p,q+u{color:red}", id="next-sibling-combinator"),
        pytest.param("p { color: red } q~u { color: red }", "p,q~u{color:red}", id="later-sibling-combinator"),
        pytest.param("p { color: red } >q { color: red }", "p{color:red}>q{color:red}", id="leading-combinator"),
        pytest.param("p { color: red } q>>r { color: red }", "p{color:red}q>>r{color:red}", id="double-combinator"),
        pytest.param("p { color: red } -- >a { color: red }", "p{color:red}-- >a{color:red}", id="cdc-arm"),
        pytest.param("-- >a { color: red } p { color: red }", "-- >a{color:red}p{color:red}", id="cdc-first"),
        pytest.param("p { color: red } x -- >a { color: red }", "p{color:red}x -- >a{color:red}", id="cdc-after-space"),
        pytest.param("p { color: red } q,-- >a { color: red }", "p{color:red}q,-- >a{color:red}", id="cdc-after-comma"),
        pytest.param("p { color: red } a-->b { color: red }", "p,a-->b{color:red}", id="ident-ending-hyphens"),
        pytest.param("p { color: red } ab>a { color: red }", "p,ab>a{color:red}", id="two-letter-type-combinator"),
        pytest.param("p { color: red } -a>a { color: red }", "p,-a>a{color:red}", id="hyphenated-type-combinator"),
        pytest.param(
            "p { color: red } q>,r { color: red }", "p{color:red}q>,r{color:red}", id="combinator-before-comma"
        ),
        pytest.param(
            "p { color: red } q,>r { color: red }", "p{color:red}q,>r{color:red}", id="combinator-after-comma"
        ),
        pytest.param("p { color: red } q,[a] { color: red }", "p,q,[a]{color:red}", id="valid-selector-list"),
        pytest.param("p { color: red } * { color: red }", "p,*{color:red}", id="valid-universal"),
        pytest.param("p { color: red } q* { color: red }", "p{color:red}q*{color:red}", id="misplaced-universal"),
        pytest.param("p { color: red } .foo { color: red }", "p,.foo{color:red}", id="valid-class"),
        pytest.param("p { color: red } q.\\:foo { color: red }", "p{color:red}q.\\:foo{color:red}", id="escaped-class"),
        pytest.param(
            "p { color: red } ::before p { color: red }",
            "p{color:red}:before p{color:red}",
            id="pseudo-element-not-last",
        ),
        pytest.param(
            "p { color: red } q::before,r { color: red }", "p,q:before,r{color:red}", id="pseudo-element-list"
        ),
        pytest.param(
            "p { color: red } :not(q) { color: red }", "p{color:red}:not(q){color:red}", id="functional-pseudo"
        ),
        pytest.param(
            "p { color: red } section:is(.a,.b,.c,.d) { color: red }",
            "p{color:red}section:is(.a,.b,.c,.d){color:red}",
            id="long-functional-pseudo",
        ),
        pytest.param(
            "p { color: red } q { color: red } ] { color: red }", "p,q{color:red}]{color:red}", id="lookahead"
        ),
        pytest.param(
            "p { color: red } q { color: red } -- >a { color: red }",
            "p,q{color:red}-- >a{color:red}",
            id="cdc-lookahead",
        ),
        pytest.param("p { color: red } -- a { color: red }", "p,-- a{color:red}", id="dashes-before-descendant"),
        pytest.param("p { color: red } --.a { color: red }", "p,--.a{color:red}", id="dashes-before-class"),
        pytest.param("p { color: red } q,-->a { color: red }", "p{color:red}q,-->a{color:red}", id="cdc-in-source"),
        pytest.param(
            "p { color: red } q { margin: 0 } ] { color: red }", "p{color:red}q{margin:0}]{color:red}", id="nonadjacent"
        ),
        pytest.param('p { color: red } [data=","] { color: red }', 'p,[data=","]{color:red}', id="quoted-comma"),
        pytest.param("p { color: red } #q { color: red }", "p,#q{color:red}", id="valid-id"),
        pytest.param("p { color: red } q:hover { color: red }", "p,q:hover{color:red}", id="valid-pseudo"),
        pytest.param(
            "p { color: red } :is(q,r) { color: red }", "p{color:red}:is(q,r){color:red}", id="functional-list"
        ),
        pytest.param("p { color: red } :bogus { color: red }", "p{color:red}:bogus{color:red}", id="unknown-pseudo"),
        pytest.param("p { color: red } ::bogus { color: red }", "p{color:red}::bogus{color:red}", id="unknown-element"),
        pytest.param(
            "p { color: red } :nth-child(foo) { color: red }",
            "p{color:red}:nth-child(foo){color:red}",
            id="invalid-nth",
        ),
    ],
)
def test_identical_body_merge_respects_selector_validity(source: str, expected: str) -> None:
    assert minify_css(source) == expected


def test_identical_body_merge_with_malformed_selector_on_hashed_path() -> None:
    filler: Final[str] = "".join(f".x{index}{{--v{index}:{index}}}" for index in range(40))
    assert minify_css(f"{filler}p {{ color: red }} ] {{ color: red }}") == f"{filler}p{{color:red}}]{{color:red}}"


def test_identical_body_merge_with_malformed_selector_is_fixed_point() -> None:
    first: Final[str] = minify_css("p { color: red } q { color: red } ] { color: red }")
    assert minify_css(first) == first


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "a { --s:bold 16px; font:400 var(--s) serif; }",
            "a{--s:bold 16px;font:400 var(--s)serif}",
            id="known-duplicate-weight",
        ),
        pytest.param(
            "a { font:400 var(--s,bold 16px) serif; }",
            "a{font:400 var(--s,bold 16px)serif}",
            id="fallback-duplicate-weight",
        ),
        pytest.param(
            "a { font:400 var(--s,var(--t,bold 16px)) serif; }",
            "a{font:400 var(--s,var(--t,bold 16px))serif}",
            id="nested-fallback-weight",
        ),
        pytest.param(
            "a { --w:bold; font:400 var(--w) 16px serif; }",
            "a{--w:bold;font:400 var(--w)16px serif}",
            id="variable-weight-placement",
        ),
        pytest.param(
            "a { --s:italic 16px; font:400 var(--s) serif; }",
            "a{--s:italic 16px;font:400 var(--s)serif}",
            id="valid-style-size-control",
        ),
        pytest.param(
            "a { --s:16px; font:400 var(--s) serif; }", "a{--s:16px;font:400 var(--s)serif}", id="valid-size-control"
        ),
        pytest.param(
            "a { font:400 16px var(--family); }", "a{font:400 16px var(--family)}", id="variable-family-control"
        ),
        pytest.param(
            "a { font:400 16px/var(--height) serif; }",
            "a{font:400 16px/var(--height)serif}",
            id="variable-line-height-control",
        ),
        pytest.param(
            "a { font:400 calc(var(--size)) serif; }",
            "a{font:400 calc(var(--size))serif}",
            id="opaque-calculation-control",
        ),
        pytest.param(
            "a { font:400 env(missing-font,bold 16px) serif; }",
            "a{font:400 env(missing-font,bold 16px)serif}",
            id="environment-fallback-control",
        ),
        pytest.param("a { font:var(--font); }", "a{font:var(--font)}", id="one-component-control"),
        pytest.param("a { font:400 16px serif; }", "a{font:16px serif}", id="literal-default-weight-control"),
        pytest.param("a { font:bold 16px serif; }", "a{font:700 16px serif}", id="literal-bold-control"),
        pytest.param("a { font:400 calc(8px + 8px) serif; }", "a{font:16px serif}", id="folded-size-control"),
        pytest.param('a { font:400 16px "Arial"; }', "a{font:16px arial}", id="literal-family-control"),
        pytest.param("a { font:1px -1px; }", "a{font:1px -1px}", id="invalid-dimension-family"),
        pytest.param("a { font:16px -apple-system; }", "a{font:16px '-apple-system'}", id="ident-family-control"),
    ],
)
def test_font_substitutions(source: str, expected: str) -> None:
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (expected,) * 2


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "a { --p:25% 75%; background-position:var(--p) center; }",
            "a{--p:25% 75%;background-position:var(--p)center}",
            id="known-two-percent",
        ),
        pytest.param(
            "a { background-position:var(--missing,25% 75%) center; }",
            "a{background-position:var(--missing,25% 75%)center}",
            id="fallback-two-percent",
        ),
        pytest.param(
            "a { --p:left top; background-position:var(--p) 50%; }",
            "a{--p:left top;background-position:var(--p)50%}",
            id="known-two-keywords",
        ),
        pytest.param(
            "a { background-position:var(--missing,left top) 50%; }",
            "a{background-position:var(--missing,left top)50%}",
            id="fallback-two-keywords",
        ),
        pytest.param(
            "a { --p:left; background-position:center var(--p); }",
            "a{--p:left;background-position:center var(--p)}",
            id="known-horizontal-keyword",
        ),
        pytest.param(
            "a { background-position:center var(--missing,left); }",
            "a{background-position:center var(--missing,left)}",
            id="fallback-horizontal-keyword",
        ),
        pytest.param(
            "a { background-position:10% center,var(--p) center; }",
            "a{background-position:10% center,var(--p)center}",
            id="layered-variable",
        ),
        pytest.param(
            "a { background-position:env(missing-position,25% 75%) center; }",
            "a{background-position:env(missing-position,25% 75%)center}",
            id="environment-fallback-control",
        ),
        pytest.param(
            "a { background-position:calc(var(--p)) center; }",
            "a{background-position:calc(var(--p))center}",
            id="opaque-calculation-control",
        ),
        pytest.param(
            "a { background-position:calc(10% + 20%) center; }",
            "a{background-position:30%}",
            id="folded-scalar-control",
        ),
        pytest.param(
            "a { background-position:10% center; }", "a{background-position:10%}", id="literal-percent-control"
        ),
        pytest.param(
            "a { background-position:left top; }", "a{background-position:0 0}", id="literal-keywords-control"
        ),
        pytest.param(
            "a { background-position:var(--p); }", "a{background-position:var(--p)}", id="one-component-control"
        ),
    ],
)
def test_position_substitutions(source: str, expected: str) -> None:
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (expected,) * 2


@pytest.mark.parametrize(
    ("namespace", "prefix"),
    [
        pytest.param("", "", id="fragment"),
        pytest.param('@namespace url("urn:svg");', '@namespace"urn:svg";', id="default-namespace"),
    ],
)
@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        pytest.param("*|*:is(*.a)", "*|*:is(*.a)", id="is-class"),
        pytest.param("*|*:where(*.a)", "*|*:where(*.a)", id="where-class"),
        pytest.param("*|*:not(*.a)", "*|*:not(*.a)", id="not-class"),
        pytest.param("*|*:is(*[x])", "*|*:is(*[x])", id="attribute"),
        pytest.param("*|*:is(.b, *.a)", "*|*:is(.b,*.a)", id="later-arm"),
        pytest.param("*|*:is(.b > *.a)", "*|*:is(.b>*.a)", id="child-subject"),
        pytest.param("*|*:is(*.b *.a)", "*|*:is(*.b *.a)", id="descendant-subject"),
        pytest.param("*|*:is(:not(*.a))", "*|*:is(:not(*.a))", id="nested"),
        pytest.param("*|*:is(/**/ *.a)", "*|*:is(*.a)", id="leading-trivia"),
        pytest.param("*|*:is(*.a), *.b", "*|*:is(*.a),.b", id="top-level-after-function"),
        pytest.param("*|*:has(> *.a)", "*|*:has(>*.a)", id="relative-control"),
        pytest.param(":future(.b, *.a)", ":future(.b,*.a)", id="opaque-function"),
        pytest.param("[x='('] *.a", "[x='('] .a", id="attribute-string-parenthesis"),
        pytest.param("[x=()] *.a", "[x=()] .a", id="attribute-delimiter-parenthesis"),
        pytest.param("*.a", ".a", id="top-level-shortening"),
        pytest.param(".b > *.a", ".b>.a", id="top-level-child"),
        pytest.param("*|*.a", "*|*.a", id="qualified-star"),
        pytest.param(".a*.b", ".a*.b", id="misplaced-star"),
        pytest.param(") *.a", ") .a", id="unmatched-close"),
    ],
)
def test_functional_universal_roles(namespace: str, prefix: str, selector: str, expected: str) -> None:
    source: Final[str] = f"{namespace} {selector} {{ color : red }}"
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (f"{prefix}{expected}{{color:red}}",) * 2


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(" a { background-size:cover auto; } ", "a{background-size:cover auto}", id="size-cover"),
        pytest.param(" a { background-size:contain auto; } ", "a{background-size:contain auto}", id="size-contain"),
        pytest.param(" a { background-size:inherit auto; } ", "a{background-size:inherit auto}", id="size-inherit"),
        pytest.param(" a { background-size:initial auto; } ", "a{background-size:initial auto}", id="size-initial"),
        pytest.param(" a { background-size:unset auto; } ", "a{background-size:unset auto}", id="size-unset"),
        pytest.param(" a { background-size:revert auto; } ", "a{background-size:revert auto}", id="size-revert"),
        pytest.param(
            " a { background-size:revert-layer auto; } ", "a{background-size:revert-layer auto}", id="size-revert-layer"
        ),
        pytest.param(
            " a { background-size:10px;background-size:cover auto; } ",
            "a{background-size:10px;background-size:cover auto}",
            id="size-fallback",
        ),
        pytest.param(
            " a { background-size:10px!important;background-size:cover auto!important; } ",
            "a{background-size:10px!important;background-size:cover auto!important}",
            id="size-important",
        ),
        pytest.param(" a { background-size:10px auto; } ", "a{background-size:10px}", id="size-length"),
        pytest.param(" a { background-size:10% auto; } ", "a{background-size:10%}", id="size-percent"),
        pytest.param(" a { background-size:auto auto; } ", "a{background-size:auto}", id="size-auto"),
        pytest.param(
            " a { background-size:cover auto,10px auto; } ", "a{background-size:cover auto,10px}", id="size-layers"
        ),
        pytest.param(
            " a { background-repeat:repeat-x repeat-x; } ", "a{background-repeat:repeat-x repeat-x}", id="repeat-x"
        ),
        pytest.param(
            " a { background-repeat:repeat-y repeat-y; } ", "a{background-repeat:repeat-y repeat-y}", id="repeat-y"
        ),
        pytest.param(
            " a { background-repeat:inherit inherit; } ", "a{background-repeat:inherit inherit}", id="repeat-inherit"
        ),
        pytest.param(
            " a { background-repeat:initial initial; } ", "a{background-repeat:initial initial}", id="repeat-initial"
        ),
        pytest.param(" a { background-repeat:unset unset; } ", "a{background-repeat:unset unset}", id="repeat-unset"),
        pytest.param(
            " a { background-repeat:revert revert; } ", "a{background-repeat:revert revert}", id="repeat-revert"
        ),
        pytest.param(
            " a { background-repeat:revert-layer revert-layer; } ",
            "a{background-repeat:revert-layer revert-layer}",
            id="repeat-revert-layer",
        ),
        pytest.param(
            " a { background-repeat:no-repeat;background-repeat:repeat-x repeat-x; } ",
            "a{background-repeat:no-repeat;background-repeat:repeat-x repeat-x}",
            id="repeat-fallback",
        ),
        pytest.param(" a { background-repeat:round round; } ", "a{background-repeat:round}", id="repeat-round"),
        pytest.param(" a { background-repeat:space space; } ", "a{background-repeat:space}", id="repeat-space"),
        pytest.param(" a { background-repeat:repeat repeat; } ", "a{background-repeat:repeat}", id="repeat-repeat"),
        pytest.param(
            " a { background-repeat:no-repeat no-repeat; } ", "a{background-repeat:no-repeat}", id="repeat-no-repeat"
        ),
        pytest.param(
            " a { background-repeat:repeat no-repeat; } ", "a{background-repeat:repeat-x}", id="repeat-horizontal"
        ),
        pytest.param(
            " a { background-repeat:no-repeat repeat; } ", "a{background-repeat:repeat-y}", id="repeat-vertical"
        ),
        pytest.param(
            " a { background-repeat:repeat-x repeat-x,round round; } ",
            "a{background-repeat:repeat-x repeat-x,round}",
            id="repeat-layers",
        ),
    ],
)
def test_background_pairs(source: str, expected: str) -> None:
    assert (minify_css(source), minify_css(minify_css(source))) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "@font-feature-values Foo { @styleset { nice: 12; } @stylistic { fancy: 1; } }",
            "@font-feature-values Foo{@styleset{nice:12}@stylistic{fancy:1}}",
            id="feature-blocks",
        ),
        pytest.param(
            "@font-feature-values Foo { @styleset { Nice: 12; nice: 13; } }",
            "@font-feature-values Foo{@styleset{Nice:12;nice:13}}",
            id="case-sensitive-aliases",
        ),
        pytest.param(
            "@font-feature-values Foo { @historical-forms { Name: 1; } }",
            "@font-feature-values Foo{@historical-forms{Name:1}}",
            id="historical-forms",
        ),
        pytest.param(
            "@font-feature-values Foo { @character-variant { Name: 1 2; } }",
            "@font-feature-values Foo{@character-variant{Name:1 2}}",
            id="character-variant",
        ),
        pytest.param(
            "@font-feature-values Foo { @swash { Name: 1; } }",
            "@font-feature-values Foo{@swash{Name:1}}",
            id="swash",
        ),
        pytest.param(
            "@font-feature-values Foo { @ornaments { Name: 1; } }",
            "@font-feature-values Foo{@ornaments{Name:1}}",
            id="ornaments",
        ),
        pytest.param(
            "@font-feature-values Foo { @annotation { Name: 1; } }",
            "@font-feature-values Foo{@annotation{Name:1}}",
            id="annotation",
        ),
        pytest.param(
            "@font-feature-values Foo { @styleset { flex-direction: 1; flex-wrap: 2; } }",
            "@font-feature-values Foo{@styleset{flex-direction:1;flex-wrap:2}}",
            id="aliases-resembling-longhands",
        ),
        pytest.param(
            "@font-feature-values Foo { font-display: swap; @styleset { nice: 12; } }",
            "@font-feature-values Foo{font-display:swap;@styleset{nice:12}}",
            id="descriptor-and-feature-block",
        ),
        pytest.param(
            "@font-feature-values Foo { @styleset { nice: 12; } font-display: swap; }",
            "@font-feature-values Foo{@styleset{nice:12}font-display:swap}",
            id="feature-block-and-descriptor",
        ),
        pytest.param(
            "@font-feature-values Foo { @unknown x; @styleset { nice: 12; } }",
            "@font-feature-values Foo{@unknown x;@styleset{nice:12}}",
            id="unknown-statement-then-feature-block",
        ),
    ],
)
def test_minify_css_font_feature_values(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "@starting-style { .a { color: red; } .b { color: blue; } }",
            "@starting-style{.a{color:red}.b{color:blue}}",
            id="top-level-rules",
        ),
        pytest.param(
            "@media screen { @starting-style { .a { color: red; } .b { color: blue; } } }",
            "@media screen{@starting-style{.a{color:red}.b{color:blue}}}",
            id="nested-group-rules",
        ),
        pytest.param(
            "a { @starting-style { opacity: 0; color: red; } }",
            "a{@starting-style{opacity:0;color:red}}",
            id="style-declarations",
        ),
        pytest.param(
            "a { @starting-style { opacity: 0; & b { color: blue; } } }",
            "a{@starting-style{opacity:0;& b{color:blue}}}",
            id="style-declarations-and-rule",
        ),
    ],
)
def test_minify_css_starting_style_context(source: str, expected: str) -> None:
    assert minify_css(source) == expected


_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        "@media screen { bad; .a { opacity: 0; } }",
        "@media screen{bad;.a{opacity:0}}",
        id="media-stray",
    ),
    pytest.param(
        "@media screen { color: red; .a { opacity: 0; } }",
        "@media screen{color: red;.a{opacity:0}}",
        id="media-declaration",
    ),
    pytest.param(
        "@supports (display: grid) { bad; .a { opacity: 0; } }",
        "@supports(display:grid){bad;.a{opacity:0}}",
        id="supports",
    ),
    pytest.param(
        "@container x (width > 1px) { bad; .a { opacity: 0; } }",
        "@container x (width > 1px){bad;.a{opacity:0}}",
        id="container",
    ),
    pytest.param("@layer x { bad; .a { opacity: 0; } }", "@layer x{bad;.a{opacity:0}}", id="layer"),
    pytest.param("@keyframes x { bad; from { opacity: 0; } }", "@keyframes x{bad;0%{opacity:0}}", id="keyframes"),
    pytest.param(
        ".p { @media screen { color: red; .a { opacity: 0; } } }",
        ".p{@media screen{color: red;.a{opacity:0}}}",
        id="style-nested-media",
    ),
    pytest.param(
        "@media screen { bad; /*!keep*/ .a { opacity: 0; } }",
        "@media screen{bad;/*!keep*/.a{opacity:0}}",
        id="banner",
    ),
    pytest.param(
        "@media screen { .x { opacity: 1; } bad; .a { opacity: 0; } }",
        "@media screen{.x{opacity:1}bad;.a{opacity:0}}",
        id="after-rule",
    ),
    pytest.param(
        "@media screen { bad; @supports (display: grid) { .a { opacity: 0; } } }",
        "@media screen{bad;@supports(display:grid){.a{opacity:0}}}",
        id="before-at-rule",
    ),
    pytest.param(
        "@media screen { --x: a; .a { opacity: 0; } }",
        "@media screen{--x: a;.a{opacity:0}}",
        id="custom-property",
    ),
    pytest.param("@media screen { bad;; .a { opacity: 0; } }", "@media screen{bad;.a{opacity:0}}", id="empty-segment"),
    pytest.param("@media screen { .a { opacity: 0; } bad; }", "@media screen{.a{opacity:0}bad}", id="last-stray"),
    pytest.param("@media screen { .a { opacity: 0; } }", "@media screen{.a{opacity:0}}", id="valid-rule"),
    pytest.param(
        "@media screen { .a\\;b { opacity: 0; } }", "@media screen{.a\\;b{opacity:0}}", id="escaped-semicolon"
    ),
    pytest.param(
        '@media screen { [title=";"] { opacity: 0; } }',
        '@media screen{[title=";"]{opacity:0}}',
        id="quoted-semicolon",
    ),
    pytest.param("bad; .a { opacity: 0; }", "", id="top-level-invalid"),
    pytest.param("bad; ", "bad", id="top-level-recovery"),
]


@pytest.mark.parametrize(("source", "expected"), _CASES)
def test_group_recovery_first(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _CASES)
def test_group_recovery_repeat(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            " a{--side:1px 2px 3px;margin:9px;margin:var(--side) var(--side)} ",
            "a{--side:1px 2px 3px;margin:9px;margin:var(--side)var(--side)}",
            id="margin-two-multi-value",
        ),
        pytest.param(
            " a{--side:1px 2px;padding:var(--side) var(--side) var(--side) var(--side)} ",
            "a{--side:1px 2px;padding:var(--side)var(--side)var(--side)var(--side)}",
            id="padding-four-multi-value",
        ),
        pytest.param(
            " a{--side:1px 2px 3px;margin:var(--side) 1px var(--side) 1px} ",
            "a{--side:1px 2px 3px;margin:var(--side)1px var(--side)1px}",
            id="mixed-functions",
        ),
        pytest.param(
            " a{--side:1px 2px 3px;margin:var(--side) var(--side) var(--side)} ",
            "a{--side:1px 2px 3px;margin:var(--side)var(--side)var(--side)}",
            id="margin-three-multi-value",
        ),
        pytest.param(" a{margin:var(--side)} ", "a{margin:var(--side)}", id="single-function"),
        pytest.param(" a{margin:1px 2px 1px 2px} ", "a{margin:1px 2px}", id="literal-quad"),
        pytest.param(" a{padding:calc(5px + 5px) calc(5px + 5px)} ", "a{padding:10px}", id="folded-math"),
        pytest.param(
            " a{margin:var(--missing,1px 2px 3px) var(--missing,1px 2px 3px)} ",
            "a{margin:var(--missing,1px 2px 3px)var(--missing,1px 2px 3px)}",
            id="fallback-multi-value",
        ),
        pytest.param(
            " a{padding:env(safe-area-inset-top) env(safe-area-inset-top)} ",
            "a{padding:env(safe-area-inset-top)env(safe-area-inset-top)}",
            id="environment-function",
        ),
        pytest.param(
            " a{margin:var(--side) 1px 1px 1px} ", "a{margin:var(--side)1px 1px 1px}", id="function-position-1"
        ),
        pytest.param(
            " a{margin:1px var(--side) 1px 1px} ", "a{margin:1px var(--side)1px 1px}", id="function-position-2"
        ),
        pytest.param(
            " a{margin:1px 1px var(--side) 1px} ", "a{margin:1px 1px var(--side)1px}", id="function-position-3"
        ),
        pytest.param(
            " a{margin:1px 1px 1px var(--side)} ", "a{margin:1px 1px 1px var(--side)}", id="function-position-4"
        ),
    ],
)
def test_box_substitution(source: str, expected: str) -> None:
    assert (minify_css(source), minify_css(minify_css(source))) == (expected, expected)


_POSITION_STRINGS: Final[list[pytest.ParameterSet]] = [
    pytest.param('left "x" .5px', 'left "x" .5px', id="string-offset"),
    pytest.param('left "0" .5px', 'left "0" .5px', id="numeric-string"),
    pytest.param('"left" top', '"left" top', id="quoted-keyword"),
    pytest.param('left "" .5px', 'left "" .5px', id="empty-string"),
    pytest.param("left 'x' .5px", "left 'x' .5px", id="single-quotes"),
    pytest.param('left /**/"x"/**/ .5px', 'left "x" .5px', id="comments"),
    pytest.param('left "x" .5px!important', 'left "x" .5px!important', id="priority"),
    pytest.param('right bottom,left "x" .5px', 'right bottom,left "x" .5px', id="later-layer"),
    pytest.param('left "x" .5px,right bottom', 'left "x" .5px,right bottom', id="first-layer"),
    pytest.param('left "x" .5px,right "y" top', 'left "x" .5px,right "y" top', id="both-layers"),
    pytest.param("left top", "0 0", id="valid-keywords"),
    pytest.param("left 0 top .5px", "0 .5px", id="valid-offsets"),
    pytest.param("right bottom,left top", "100% 100%,0 0", id="valid-layers"),
    pytest.param("calc(10% + 1px) center", "calc(10% + 1px)center", id="valid-function"),
]


@pytest.mark.parametrize(("value", "expected"), _POSITION_STRINGS)
def test_minify_css_background_position_strings(value: str, expected: str) -> None:
    assert minify_css(f"a{{background-position:{value}}}") == f"a{{background-position:{expected}}}"


@pytest.mark.parametrize(("value", "expected"), _POSITION_STRINGS)
def test_minify_css_background_position_strings_are_a_fixed_point(value: str, expected: str) -> None:
    assert minify_css(minify_css(f"a{{background-position:{value}}}")) == f"a{{background-position:{expected}}}"


@pytest.mark.parametrize(("value", "expected"), _POSITION_STRINGS)
def test_minify_css_background_position_strings_preserve_cascade(value: str, expected: str) -> None:
    assert minify_css(f"a{{background-position:10px 20px;background-position:{value}}}") == (
        f"a{{background-position:10px 20px;background-position:{expected}}}"
    )


_INTEGER_ROLES: Final[list[pytest.ParameterSet]] = [
    pytest.param("a{order:1.0}", "a{order:1.0}", id="order-fraction"),
    pytest.param("a{order:+1.0}", "a{order:+1.0}", id="order-positive-fraction"),
    pytest.param("a{order:1e0}", "a{order:1e0}", id="order-exponent"),
    pytest.param("a{order:0px}", "a{order:0px}", id="order-zero-dimension"),
    pytest.param("a{order:calc(1.0)}", "a{order:1}", id="order-math-integral"),
    pytest.param("a{order:calc(1.5)}", "a{order:calc(1.5)}", id="order-math-fraction"),
    pytest.param("a{order:calc(0px)}", "a{order:calc(0px)}", id="order-math-dimension"),
    pytest.param("a{order:+01}", "a{order:1}", id="order-signed-integer"),
    pytest.param("a{ORDER:1.0!important}", "a{order:1.0!important}", id="order-priority"),
    pytest.param("a{order:2;order:1.0}", "a{order:2;order:1.0}", id="order-cascade"),
    pytest.param("a{z-index:1.0}", "a{z-index:1.0}", id="fraction"),
    pytest.param("a{z-index:+1.0}", "a{z-index:+1.0}", id="positive-fraction"),
    pytest.param("a{z-index:-0.0}", "a{z-index:-0.0}", id="negative-zero"),
    pytest.param("a{z-index:1e0}", "a{z-index:1e0}", id="exponent"),
    pytest.param("a{z-index:1E+1}", "a{z-index:1E+1}", id="positive-exponent"),
    pytest.param("a{z-index:1e-1}", "a{z-index:1e-1}", id="negative-exponent"),
    pytest.param("a{z-index: /**/1.0/**/ }", "a{z-index:1.0}", id="literal-comments"),
    pytest.param("a{Z-INDEX:1.0!important}", "a{z-index:1.0!important}", id="literal-priority"),
    pytest.param("a{z-index:calc(1.0)}", "a{z-index:1}", id="math-integral"),
    pytest.param("a{z-index:calc(1000)}", "a{z-index:1000}", id="math-large-integer"),
    pytest.param("a{z-index:calc(-1.0)}", "a{z-index:-1}", id="math-negative-integer"),
    pytest.param("a{z-index:calc(-0.0)}", "a{z-index:0}", id="math-zero"),
    pytest.param("a{z-index:calc(1 - 1)}", "a{z-index:0}", id="math-zero-cancellation"),
    pytest.param("a{z-index:calc(1 + 1)}", "a{z-index:2}", id="math-resolved-integer"),
    pytest.param("a{z-index:CALC(1.0)!important}", "a{z-index:1!important}", id="math-integer-priority"),
    pytest.param("a{z-index:calc(1.0", "a{z-index:1}", id="math-integer-eof"),
    pytest.param("a{z-index:calc(1px)}", "a{z-index:calc(1px)}", id="math-dimension"),
    pytest.param("a{z-index:calc(+1.0)}", "a{z-index:1}", id="math-positive-integer"),
    pytest.param("a{z-index:3;z-index:calc(0px)}", "a{z-index:3;z-index:calc(0px)}", id="math-zero-dimension-cascade"),
    pytest.param("a{z-index:3;z-index:calc(0%)}", "a{z-index:3;z-index:calc(0%)}", id="math-zero-percentage-cascade"),
    pytest.param("a{z-index:calc(1px - 1px)}", "a{z-index:calc(1px - 1px)}", id="math-typed-cancellation"),
    pytest.param("a{z-index:calc(1.5)}", "a{z-index:calc(1.5)}", id="math-fraction"),
    pytest.param("a{z-index:calc(-1.5)}", "a{z-index:calc(-1.5)}", id="math-negative"),
    pytest.param("a{z-index:calc(1 + .5)}", "a{z-index:calc(1 + .5)}", id="math-arithmetic"),
    pytest.param("a{z-index: calc(1.5) /**/ }", "a{z-index:calc(1.5)}", id="math-comments"),
    pytest.param("a{z-index:CALC(1.5)!important}", "a{z-index:CALC(1.5)!important}", id="math-priority"),
    pytest.param("a{z-index:calc(1.5", "a{z-index:calc(1.5)}", id="math-eof"),
    pytest.param("a{z-index:calc(var(--x) + .5)}", "a{z-index:calc(var(--x) + .5)}", id="math-variable"),
    pytest.param("a{z-index:calc(calc(1.5))}", "a{z-index:calc(calc(1.5))}", id="nested-math"),
    pytest.param("a {Z-INDEX: calc}", "a{z-index:calc}", id="bare-calc"),
    pytest.param("a{z-index:calc /**/ 1.0}", "a{z-index:calc 1}", id="separated-calc-number"),
    pytest.param("a{z-index:calc[1.0]}", "a{z-index:calc[1]}", id="calc-bracket"),
    pytest.param("a{z-index:3;z-index:calc(.5)}", "a{z-index:3;z-index:calc(.5)}", id="math-leading-dot-cascade"),
    pytest.param("a{z-index:calc(1.5) 2}", "a{z-index:1.5 2}", id="math-followed-by-token"),
    pytest.param("a{z-index:}", "", id="empty-ordinary"),
    pytest.param("a{z-index:/**/!important}", "", id="comment-only-ordinary"),
    pytest.param("a{z-index:1}", "a{z-index:1}", id="integer"),
    pytest.param("a{z-index:+01}", "a{z-index:1}", id="signed-integer"),
    pytest.param("a{z-index:-0}", "a{z-index:0}", id="integer-zero"),
    pytest.param("a{z-index:auto}", "a{z-index:auto}", id="auto"),
    pytest.param("a{z-index:inherit}", "a{z-index:inherit}", id="inherit"),
    pytest.param("a{z-index:1.0px}", "a{z-index:1px}", id="dimension"),
    pytest.param("a{z-index:3;z-index:0px}", "a{z-index:3;z-index:0px}", id="zero-length-cascade"),
    pytest.param("a{z-index:3;z-index:-0.0PX}", "a{z-index:3;z-index:0px}", id="signed-zero-length-cascade"),
    pytest.param("a{z-index:3;z-index:0e5rem}", "a{z-index:3;z-index:0rem}", id="exponent-zero-length-cascade"),
    pytest.param("a{z-index:3;z-index:-0.0%}", "a{z-index:3;z-index:0%}", id="zero-percentage"),
    pytest.param("a{z-index:3;z-index:0s}", "a{z-index:3;z-index:0s}", id="zero-time"),
    pytest.param("a{z-index:3;z-index:0fr}", "a{z-index:3;z-index:0fr}", id="zero-flex"),
    pytest.param("a{z-index:3;z-index:0unknown}", "a{z-index:3;z-index:0unknown}", id="zero-unknown-unit"),
    pytest.param("a{z-index:min(1.0,2)}", "a{z-index:min(1,2)}", id="minimum"),
    pytest.param("a{z-index:clamp(0,1.5,2)}", "a{z-index:clamp(0,1.5,2)}", id="clamp"),
    pytest.param("a{z-index:foo(1.0)}", "a{z-index:foo(1)}", id="unknown-function"),
    pytest.param("a{z-index:1.0 2.0}", "a{z-index:1 2}", id="multiple-tokens"),
    pytest.param("a{opacity:1.0}", "a{opacity:1}", id="opacity"),
    pytest.param("a{line-height:calc(1.5)}", "a{line-height:1.5}", id="line-height"),
    pytest.param("a{width:calc(1.5px)}", "a{width:1.5px}", id="width"),
    pytest.param("a{--x:1.0;z-index:var(--x)}", "a{--x:1.0;z-index:var(--x)}", id="custom-property"),
    pytest.param("a{z-index:2;z-index:1.0}", "a{z-index:2;z-index:1.0}", id="literal-cascade"),
    pytest.param(
        "a{z-index:2!important;z-index:1.0!important}",
        "a{z-index:2!important;z-index:1.0!important}",
        id="literal-important-cascade",
    ),
    pytest.param("a{z-index:3;z-index:calc(1.5)}", "a{z-index:3;z-index:calc(1.5)}", id="math-cascade"),
    pytest.param(
        "a{z-index:3!important;z-index:calc(1.5)!important}",
        "a{z-index:3!important;z-index:calc(1.5)!important}",
        id="math-important-cascade",
    ),
]


@pytest.mark.parametrize(("source", "expected"), _INTEGER_ROLES)
def test_minify_css_integer_roles(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _INTEGER_ROLES)
def test_minify_css_integer_roles_are_a_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            " a { --size:cover;background-size:10px;background-size:var(--size) auto; } ",
            "a{--size:cover;background-size:10px;background-size:var(--size)auto}",
            id="cover-computed-invalid",
        ),
        pytest.param(
            " a { --size:contain;background-size:var(--size) auto; } ",
            "a{--size:contain;background-size:var(--size)auto}",
            id="contain",
        ),
        pytest.param(
            " a { background-size:var(--missing,cover) auto; } ",
            "a{background-size:var(--missing,cover)auto}",
            id="cover-fallback",
        ),
        pytest.param(
            " a { background-size:var(--missing,contain) auto; } ",
            "a{background-size:var(--missing,contain)auto}",
            id="contain-fallback",
        ),
        pytest.param(
            " a { --size:10px;background-size:var(--size) auto; } ",
            "a{--size:10px;background-size:var(--size)auto}",
            id="length-variable",
        ),
        pytest.param(
            " a { --size:10px 20px;background-size:var(--size) auto; } ",
            "a{--size:10px 20px;background-size:var(--size)auto}",
            id="two-axis-variable",
        ),
        pytest.param(
            " a { --size:auto;background-size:var(--size) auto; } ",
            "a{--size:auto;background-size:var(--size)auto}",
            id="auto-variable",
        ),
        pytest.param(
            " a { background-size:var(--missing) auto; } ",
            "a{background-size:var(--missing)auto}",
            id="missing-variable",
        ),
        pytest.param(" a { background-size:10px auto; } ", "a{background-size:10px}", id="literal-length"),
        pytest.param(" a { background-size:calc(5px + 5px) auto; } ", "a{background-size:10px}", id="folded-math"),
        pytest.param(
            " a { background-size:var(--size) auto,var(--other,cover) auto; } ",
            "a{background-size:var(--size)auto,var(--other,cover)auto}",
            id="layers",
        ),
    ],
)
def test_background_substitution(source: str, expected: str) -> None:
    assert (minify_css(source), minify_css(minify_css(source))) == (expected, expected)


_NUMERIC_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param("a { z-index:1. }", "a{z-index:1.}", id="trailing-dot"),
    pytest.param("a { width:1.", "a{width:1.}", id="trailing-dot-at-eof"),
    pytest.param(
        "a { margin-top:1.; margin-right:2px; margin-bottom:3px; margin-left:4px }",
        "a{margin-top:1.;margin-right:2px;margin-bottom:3px;margin-left:4px}",
        id="trailing-dot-edge-keeps-longhands",
    ),
    pytest.param("a { z-index:+1. }", "a{z-index:1.}", id="positive-dot"),
    pytest.param("a { z-index:-1. }", "a{z-index:-1.}", id="negative-dot"),
    pytest.param("a { z-index:0. }", "a{z-index:0.}", id="zero-dot"),
    pytest.param("a { z-index:2;z-index:1. }", "a{z-index:2;z-index:1.}", id="integer-fallback"),
    pytest.param("a { z-index:2;z-index:1.!important }", "a{z-index:2;z-index:1.!important}", id="important-fallback"),
    pytest.param("a { width:2px;width:1.px }", "a{width:2px;width:1.px}", id="dimension-fallback"),
    pytest.param("a { width:2%;width:1.% }", "a{width:2%;width:1.%}", id="percentage-fallback"),
    pytest.param(
        "a { margin-top:1.px; margin-right:2px; margin-bottom:3px; margin-left:4px }",
        "a{margin-top:1.px;margin-right:2px;margin-bottom:3px;margin-left:4px}",
        id="invalid-edge-keeps-longhands",
    ),
    pytest.param("a { z-index:1.e0 }", "a{z-index:1.e0}", id="dot-before-exponent"),
    pytest.param("a { width:1.e0px }", "a{width:1.e0px}", id="dot-before-exponent-unit"),
    pytest.param("a { x:1./**/ }", "a{x:1.}", id="comment-after-dot"),
    pytest.param("a { x:1./**/px }", "a{x:1.px}", id="comment-before-unit"),
    pytest.param("a { x:1. 5 }", "a{x:1. 5}", id="dot-before-number"),
    pytest.param("a { x:1/**/.5 }", "a{x:1 .5}", id="comment-before-fraction"),
    pytest.param("a { width:.500px }", "a{width:.5px}", id="leading-fraction"),
    pytest.param("a { width:1.500px }", "a{width:1.5px}", id="digit-leading-fraction"),
    pytest.param("a { width:-1.500px }", "a{width:-1.5px}", id="negative-fraction"),
    pytest.param("a { width:+1.500px }", "a{width:1.5px}", id="positive-fraction"),
    pytest.param("a { width:1e3px }", "a{width:1e3px}", id="exponent"),
    pytest.param("a { width:1e-3px }", "a{width:.001px}", id="negative-exponent"),
    pytest.param("a{width:calc(1E1E3PX + 1px)}", "a{width:calc(1E1E3PX + 1px)}", id="calc-exponent-unit"),
    pytest.param("a{width:calc(1e1e-3px + 1px)}", "a{width:calc(1e1e-3px + 1px)}", id="calc-negative-exponent-unit"),
    pytest.param("a{width:calc(1E1E3PX)}", "a{width:calc(1E1E3PX)}", id="calc-single-exponent-unit"),
    pytest.param(
        "a{width:calc(1E1E3PX - 1E1E3PX)}",
        "a{width:calc(1E1E3PX - 1E1E3PX)}",
        id="calc-canceling-exponent-unit",
    ),
    pytest.param("a{width:calc(1e3px + 1px)}", "a{width:1001px}", id="calc-normal-exponent"),
    pytest.param("a { opacity:1.0 }", "a{opacity:1}", id="valid-whole-number"),
    pytest.param("a { --x:1. }", "a{--x:1.}", id="custom-property"),
]


@pytest.mark.parametrize(("source", "expected"), _NUMERIC_CASES)
def test_minify_css_numeric_token_boundaries(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _NUMERIC_CASES)
def test_minify_css_numeric_token_boundaries_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


_MATH_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param("a { width:calc(1px+ 2em) }", "a{width:calc(1px+ 2em)}", id="missing-left-space"),
    pytest.param(
        "a { width:calc(1px/**/+ 2em + 2em) }", "a{width:calc(1px/**/+ 2em + 2em)}", id="comment-instead-of-left-space"
    ),
    pytest.param("a { width:9px;width:calc(1px+ 2em) }", "a{width:9px;width:calc(1px+ 2em)}", id="earlier-valid-width"),
    pytest.param(
        "a { width:9px;width:calc(1px/**/+ 2em + 2em) }",
        "a{width:9px;width:calc(1px/**/+ 2em + 2em)}",
        id="earlier-valid-width-comment",
    ),
    pytest.param("a { width:calc(1px +(2px)) }", "a{width:calc(1px +(2px))}", id="missing-right-space"),
    pytest.param("a { width:calc(1px +/**/2px) }", "a{width:calc(1px +/**/2px)}", id="comment-instead-of-right-space"),
    pytest.param("a { width:calc(1px/**/- 2em) }", "a{width:calc(1px/**/- 2em)}", id="minus-without-left-space"),
    pytest.param("a { width:calc(+ 1px) }", "a{width:calc(+ 1px)}", id="operator-at-start"),
    pytest.param("a { width:calc( + 1px) }", "a{width:calc(+ 1px)}", id="leading-space-before-operator"),
    pytest.param("a { width:calc(1px -) }", "a{width:calc(1px -)}", id="operator-at-end"),
    pytest.param(
        "a { width:calc(1px+ calc(2px + 3px)) }", "a{width:calc(1px+ calc(2px + 3px))}", id="outer-invalid-nested-valid"
    ),
    pytest.param(
        "a { width:calc(1px + calc(2px+ 3px)) }", "a{width:calc(1px + calc(2px+ 3px))}", id="outer-valid-nested-invalid"
    ),
    pytest.param("a { width:calc(var(--x)+ 2px) }", "a{width:calc(var(--x)+ 2px)}", id="opaque-variable-missing-space"),
    pytest.param("a { width:calc(var(--x) + 2px) }", "a{width:calc(var(--x) + 2px)}", id="opaque-variable-valid-space"),
    pytest.param("a { width:calc(1px /**/+ 2em) }", "a{width:calc(1px + 2em)}", id="real-left-space-before-comment"),
    pytest.param("a { width:calc(1px +/**/ 2em) }", "a{width:calc(1px + 2em)}", id="real-right-space-after-comment"),
    pytest.param("a { width:calc(1px/**/ + 2em) }", "a{width:calc(1px + 2em)}", id="real-left-space-after-comment"),
    pytest.param("a { width:calc(1px + 2px) }", "a{width:3px}", id="valid-sum"),
    pytest.param("a { width:calc(3px - 2px) }", "a{width:1px}", id="valid-difference"),
    pytest.param("a { width:calc(1px*2) }", "a{width:2px}", id="valid-product"),
    pytest.param("a { width:calc(1px/2) }", "a{width:.5px}", id="valid-division"),
    pytest.param("a { width:min(1px+ 2em,3px) }", "a{width:min(1px+ 2em,3px)}", id="other-math-function"),
    pytest.param("a { width:f(1px/**/+ 2em) }", "a{width:f(1px + 2em)}", id="nonmath-body-unchanged"),
    pytest.param(
        "a { width:calc(1px+ </**//style) }", "a{width:calc(1px+ </**//style)}", id="synthetic-space-inside-span"
    ),
    pytest.param("a { width:calc(1px+ 2em", "a{width:calc(1px+ 2em)}", id="eof-numeric-unit"),
    pytest.param('a{width:calc({+""fn([}}', 'a{width:calc({+""fn([}}])})}', id="eof-raw-nested-function"),
    pytest.param("a { width:calc(1px+ 2", "a{width:calc(1px+ 2)}", id="eof-number"),
    pytest.param("a { width:max(1px+ 2em,3px) }", "a{width:max(1px+ 2em,3px)}", id="maximum-missing-space"),
    pytest.param("a { width:clamp(0px,1px+ 2em,3px) }", "a{width:clamp(0px,1px+ 2em,3px)}", id="clamp-missing-space"),
    pytest.param("a { width:calc(1px+ 2em ", "a{width:calc(1px+ 2em )}", id="eof-whitespace"),
    pytest.param("a { width:calc(1px+ 2em/**/", "a{width:calc(1px+ 2em/**/)}", id="eof-comment"),
]


@pytest.mark.parametrize(("source", "expected"), _MATH_CASES)
def test_minify_css_math_operator_whitespace(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(("source", "expected"), _MATH_CASES)
def test_minify_css_math_operator_whitespace_fixed_point(source: str, expected: str) -> None:
    assert minify_css(minify_css(source)) == expected


_OVERFLOW_EXPONENT: Final[str] = "999999999999999999999"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{border:}", "", id="empty-border"),
        pytest.param("a{border-color:,}", "", id="rendered-empty"),
        pytest.param("a{border-color:red;border-color:,}", "a{border-color:red}", id="rendered-empty-fallback"),
        pytest.param("p{background-color:#000;background:}", "p{background-color:#000}", id="empty-background"),
        pytest.param("a{color:red;color: !important}", "a{color:red}", id="empty-important"),
        pytest.param("a{color:red;color: /**/ }", "a{color:red}", id="comment-only"),
        pytest.param("a{border:/**/!/**/important}", "", id="comment-only-important"),
        pytest.param("a{border: ", "", id="empty-at-eof"),
        pytest.param("a{color:red;width:;height:1px}", "a{color:red;height:1px}", id="empty-between-valid"),
        pytest.param("a{--x:}", "a{--x:}", id="empty-custom"),
        pytest.param("a{--x: !important}", "a{--x: !important}", id="empty-custom-important"),
        pytest.param("a{--x: /**/}", "a{--x: }", id="comment-only-custom"),
        pytest.param("a{--x:1;--x:}", "a{--x:1;--x:}", id="custom-empty-fallback"),
        pytest.param("a{border:medium none currentcolor}", "a{border:none}", id="valid-border-defaults"),
        pytest.param("a{filter:blur(1px)/**/}", "a{filter:blur(1px)}", id="nonempty-filter-comment"),
    ],
)
def test_empty_declarations(source: str, expected: str) -> None:
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("border:;color:red", "color:red", id="inline-empty"),
        pytest.param("border:!important", "", id="inline-empty-important"),
        pytest.param("--x:;color:red", "--x:;color:red", id="inline-custom"),
    ],
)
def test_empty_inline_declarations(source: str, expected: str) -> None:
    first: Final[str] = minify_css_inline(source)
    assert (first, minify_css_inline(first)) == (expected, expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "p { background-color: red; background: rg }", "p{background-color:red;background:rg}", id="color"
        ),
        pytest.param(
            "p { background-image: url(a); background: rg }",
            "p{background-image:url(a);background:rg}",
            id="image",
        ),
        pytest.param(
            "p { background-color: red!important; background: rg!important }",
            "p{background-color:red!important;background:rg!important}",
            id="important",
        ),
        pytest.param(
            "p { background-color: red; background: unknown-ident }",
            "p{background-color:red;background:unknown-ident}",
            id="hyphenated-ident",
        ),
        pytest.param(
            "p{background-color:red;background:red}", "p{background-color:red;background:red}", id="named-color"
        ),
        pytest.param(
            "p{background-color:red;background:blue}",
            "p{background-color:red;background:blue}",
            id="equal-length-color",
        ),
        pytest.param(
            "p{background-color:red;background:green}",
            "p{background-color:red;background:green}",
            id="shorter-color-name",
        ),
        pytest.param(
            "p{background-color:red;background:black}", "p{background-color:red;background:#000}", id="shortened-color"
        ),
        pytest.param("p{background-color:red;background:none}", "p{background-color:red;background:0 0}", id="none"),
        pytest.param("p{background-color:red;background:inherit}", "p{background:inherit}", id="css-wide"),
        pytest.param(
            "p{background-color:red;background:url(a)}",
            "p{background-color:red;background:url(a)}",
            id="image-function",
        ),
    ],
)
def test_background_dedup_respects_identifier_validity(source: str, expected: str) -> None:
    assert minify_css(source) == expected


def test_background_invalid_identifier_preserves_inline_longhand() -> None:
    assert minify_css_inline("background-color: red; background: rg") == "background-color:red;background:rg"


@pytest.mark.parametrize(
    ("property_name", "value", "expected_value"),
    [
        pytest.param("background-position", "left", "0", id="position"),
        pytest.param("background-size", "cover", "cover", id="size"),
        pytest.param("background-repeat", "repeat", "repeat", id="repeat"),
        pytest.param("background-origin", "border-box", "border-box", id="origin"),
        pytest.param("background-clip", "padding-box", "padding-box", id="clip"),
        pytest.param("background-attachment", "fixed", "fixed", id="attachment"),
    ],
)
def test_background_invalid_identifier_preserves_other_longhands(
    property_name: str, value: str, expected_value: str
) -> None:
    assert minify_css(f"p {{ {property_name}: {value}; background: rg }}") == (
        f"p{{{property_name}:{expected_value};background:rg}}"
    )


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        pytest.param(
            "background-color: red; background: rg",
            "background-color:red;background:rg",
            id="covered-longhand",
        ),
        pytest.param("background: rg; background: rg", "background:rg", id="identical-shorthand"),
    ],
)
def test_background_invalid_identifier_hashed_dedup(tail: str, expected: str) -> None:
    filler: Final[str] = "".join(f"--v{index}:{index};" for index in range(40))
    assert minify_css(f"p{{ {filler}{tail} }}") == f"p{{{filler}{expected}}}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{filter:drop-shadow(0 0 red)}", "a{filter:drop-shadow(0 0 red)}", id="zero-offsets"),
        pytest.param(
            "a{filter:drop-shadow(1px 2px 3px red)}",
            "a{filter:drop-shadow(1px 2px 3px red)}",
            id="lengths-and-color",
        ),
        pytest.param(
            "a{filter:blur(0) drop-shadow(0 0 red)}",
            "a{filter:blur(0)drop-shadow(0 0 red)}",
            id="after-another-function",
        ),
        pytest.param(
            "a{filter:drop-shadow(var(--x) 0 red)}",
            "a{filter:drop-shadow(var(--x) 0 red)}",
            id="variable-offset",
        ),
        pytest.param(
            "a{filter:drop-shadow(0/**/0 red)}",
            "a{filter:drop-shadow(0 0 red)}",
            id="comment-separated-offsets",
        ),
        pytest.param(
            "a{filter:drop-shadow( 0 0 red )}",
            "a{filter:drop-shadow(0 0 red)}",
            id="trim-outer-space",
        ),
        pytest.param(
            "a{filter:drop-shadow(0 , 0 red)}",
            "a{filter:drop-shadow(0,0 red)}",
            id="trim-comma-space",
        ),
        pytest.param(
            "a{filter:drop-shadow(0 + 0 red)}",
            "a{filter:drop-shadow(0 + 0 red)}",
            id="keep-delimiter-space",
        ),
        pytest.param(
            "a{filter:drop-shadow(var(--x ) 0 red)}",
            "a{filter:drop-shadow(var(--x) 0 red)}",
            id="trim-inner-call-space",
        ),
    ],
)
def test_filter_drop_shadow_preserves_offsets(source: str, expected: str) -> None:
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (expected, expected)


def test_filter_drop_shadow_unclosed_function_keeps_recovery() -> None:
    assert minify_css("a{filter:drop-shadow(0 0 red") == "a{filter:drop-shadow(0 0 red)}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{filter:foobar12345(0 0 red)}", "a{filter:foobar12345(0 0 red)}", id="other-function"),
        pytest.param("a{filter:drop-shadow}", "a{filter:drop-shadow}", id="no-call"),
        pytest.param("a{filter:drop-shadow[0 0 red]}", "a{filter:drop-shadow[0 0 red]}", id="other-delimiter"),
        pytest.param("a{filter:drop-shadow/**/(0 0 red)}", "a{filter:drop-shadow (0 0 red)}", id="comment-before-call"),
    ],
)
def test_filter_drop_shadow_unrecognized_call_keeps_recovery(source: str, expected: str) -> None:
    assert minify_css(source) == expected


def test_legacy_filter_drop_shadow_is_unchanged() -> None:
    assert minify_css("a{-ms-filter:drop-shadow(0 0 red)}") == "a{-ms-filter:drop-shadow(0 0 red)}"


@pytest.mark.parametrize("value", ["none var(--x)", "inherit var(--x)"])
def test_filter_preserves_variable_token_boundary(value: str) -> None:
    assert minify_css(f"a{{filter:{value}}}") == f"a{{filter:{value}}}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{filter:blur(calc(1px + 2px))}", "a{filter:blur(3px)}", id="length-addition"),
        pytest.param("a{filter:brightness(calc(1 + 1))}", "a{filter:brightness(2)}", id="number-addition"),
        pytest.param(
            "a{filter:hue-rotate(calc(30deg + 30deg))}",
            "a{filter:hue-rotate(60deg)}",
            id="angle-addition",
        ),
        pytest.param(
            "a{filter:drop-shadow(calc(1px + 2px) 0 red)}",
            "a{filter:drop-shadow(3px 0 red)}",
            id="shadow-offset",
        ),
        pytest.param(
            "a{filter:blur(min(calc(1px + 2px),4px))}",
            "a{filter:blur(min(3px,4px))}",
            id="nested-calculation",
        ),
    ],
)
def test_filter_math_folds_constant_calc(source: str, expected: str) -> None:
    assert minify_css(source) == expected


def test_filter_math_folds_constant_calc_at_any_depth() -> None:
    nested: Final[str] = minify_css(f"a{{filter:{'blur(' * 150}calc(1px + 2px){')' * 150}}}")
    assert nested == f"a{{filter:{'blur(' * 150}3px{')' * 150}}}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{filter:] min( 1px + 2px )}", "a{filter:]min(1px + 2px)}", id="stray-closer"),
        pytest.param("a{filter:min( 1px + 2px ] + 3px )}", "a{filter:min(1px + 2px ] + 3px)}", id="other-closer"),
        pytest.param("a{filter:min([ 1px + 2px )] )}", "a{filter:min([ 1px + 2px)])}", id="closer-in-bracket"),
        pytest.param(
            "a{filter:min( 1px + { 2px ) } + 3px )}", "a{filter:min(1px + { 2px) } + 3px)}", id="closer-in-brace"
        ),
        pytest.param("a{filter:min( [ 1px + 2px )", "a{filter:min([ 1px + 2px)])}", id="unclosed-bracket"),
        pytest.param(
            "a{filter:drop-shadow( min( 1px + 2px ) 0 red ) blur( 1px + 2px )}",
            "a{filter:drop-shadow(min(1px + 2px) 0 red)blur(1px+ 2px)}",
            id="sibling-functions",
        ),
    ],
)
def test_filter_function_ends_at_its_own_closer(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("nested", "recovery"),
    [
        pytest.param(f"{'min(' * 200}{')' * 200}", "", id="closed"),
        pytest.param(f"{'drop-shadow(' * 200}{')' * 200}", "", id="shadow"),
        # the rule's `}` lands inside the blocks the value leaves open; the recovery closes them and the rule after it
        pytest.param("min(" * 200, f"{')' * 200}}}", id="unclosed"),
        pytest.param("min([)" * 200, f"{'])' * 200}}}", id="closer-in-bracket"),
    ],
)
def test_filter_nested_functions_keep_their_recovery(nested: str, recovery: str) -> None:
    assert minify_css(f"a{{filter:{nested}}}") == f"a{{filter:{nested}}}{recovery}"


@pytest.mark.parametrize("name", ["min", "drop-shadow"])
def test_filter_nested_functions_scale_linearly(name: str, work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda d: partial(minify_css, f"a{{filter:{f'{name}(' * d}{')' * d}}}"), (1000, 4000))
    nested: Final[str] = f"a{{filter:{f'{name}(' * 4_000}{')' * 4_000}}}"
    assert minify_css(nested) == nested


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{filter:blur(calc(1px - 2px))}", "a{filter:blur(calc(-1px))}", id="negative-blur"),
        pytest.param(
            "a{filter:blur(min(1px + 2px, 4px))}",
            "a{filter:blur(min(1px + 2px,4px))}",
            id="nested-math",
        ),
        pytest.param(
            "a{filter:blur(calc(var(--x) + 1px))}",
            "a{filter:blur(calc(var(--x) + 1px))}",
            id="dynamic-value",
        ),
        pytest.param(
            "a{filter:blur(calc(1px + 2em))}",
            "a{filter:blur(calc(1px + 2em))}",
            id="different-units",
        ),
        pytest.param("a{filter:blur(sqrt(4))}", "a{filter:blur(sqrt(4))}", id="other-four-letter-math"),
    ],
)
def test_filter_math_keeps_unresolved_expression(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{filter:calc 2px}", "a{filter:calc 2px}", id="identifier"),
        pytest.param("a{filter:calc}", "a{filter:calc}", id="last-identifier"),
        pytest.param("a{filter:calc)}", "a{filter:calc)}", id="wrong-delimiter"),
        pytest.param("a{filter:foo(1px + 2px)}", "a{filter:foo(1px+ 2px)}", id="unknown-function"),
        pytest.param("a{filter:calc(1px + 2px}", "a{filter:calc(1px + 2px})}", id="unclosed-function"),
    ],
)
def test_filter_math_malformed_source(source: str, expected: str) -> None:
    assert minify_css(source) == expected


def test_filter_math_keeps_ordinary_function() -> None:
    assert minify_css("a{filter:contrast(2)}") == "a{filter:contrast(2)}"


def test_legacy_filter_math_is_unchanged() -> None:
    assert minify_css("a{-ms-filter:blur(calc(1px + 2px))}") == "a{-ms-filter:blur(calc(1px+ 2px))}"


@pytest.mark.parametrize(
    ("property_name", "edge"),
    [
        pytest.param("margin", "x", id="margin-unknown-keyword"),
        pytest.param("margin", ".", id="margin-dot"),
        pytest.param("margin", ".x", id="margin-dot-ident"),
        pytest.param("margin", "+", id="margin-plus-alone"),
        pytest.param("margin", "-", id="margin-minus-alone"),
        pytest.param("margin", "+x", id="margin-plus-ident"),
        pytest.param("margin", "-x", id="margin-minus-ident"),
        pytest.param("margin", "-.", id="margin-minus-dot"),
        pytest.param("margin", "-.x", id="margin-minus-dot-ident"),
        pytest.param("margin", "1e", id="margin-exponent-unit"),
        pytest.param("margin", "1e+", id="margin-incomplete-positive-exponent"),
        pytest.param("margin", "1e-", id="margin-incomplete-negative-exponent"),
        pytest.param("margin", "1e-x", id="margin-malformed-exponent"),
        pytest.param("margin", ".5", id="margin-fraction-unitless"),
        pytest.param("margin", ".51", id="margin-multiple-fraction-digits-unitless"),
        pytest.param("margin", "1.5", id="margin-decimal-unitless"),
        pytest.param("margin", f"1e{_OVERFLOW_EXPONENT}", id="margin-overflow-unitless"),
        pytest.param("margin", "auto auto", id="margin-extra-keyword"),
        pytest.param("margin", "1", id="margin-nonzero-unitless"),
        pytest.param("margin", "12", id="margin-multidigit-unitless"),
        pytest.param("margin", "1s", id="margin-time"),
        pytest.param("margin", "1furlong", id="margin-unknown-unit"),
        pytest.param("margin", "0furlong", id="margin-unknown-zero-unit"),
        pytest.param("margin", "min(1px,2%)", id="margin-function-fallback"),
        pytest.param("margin", "calc(1px + 2%)", id="margin-calc-fallback"),
        pytest.param("margin", "var(--edge)", id="margin-substitution"),
        pytest.param("padding", "auto", id="padding-auto"),
        pytest.param("padding", "-1px", id="padding-negative-length"),
        pytest.param("padding", "-.5%", id="padding-negative-percentage"),
        pytest.param("padding", "1", id="padding-nonzero-unitless"),
        pytest.param("padding", "x", id="padding-unknown-keyword"),
        pytest.param("padding", "1deg", id="padding-angle"),
        pytest.param("padding", "min(1px,2%)", id="padding-function-fallback"),
    ],
)
def test_box_merge_unsupported_edge(property_name: str, edge: str) -> None:
    source: Final[str] = (
        f"a {{ {property_name}-top: 1px; {property_name}-right: 2px; "
        f"{property_name}-bottom: 3px; {property_name}-left: {edge} }}"
    )
    expected: Final[str] = (
        f"a{{{property_name}-top:1px;{property_name}-right:2px;{property_name}-bottom:3px;{property_name}-left:{edge}}}"
    )
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (expected, expected)


@pytest.mark.parametrize("property_name", [pytest.param("margin", id="margin"), pytest.param("padding", id="padding")])
def test_box_merge_empty_edge(property_name: str) -> None:
    source: Final[str] = (
        f"a{{{property_name}-top:1px;{property_name}-right:2px;{property_name}-bottom:3px;{property_name}-left:}}"
    )
    expected: Final[str] = f"a{{{property_name}-top:1px;{property_name}-right:2px;{property_name}-bottom:3px}}"
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (expected, expected)


@pytest.mark.parametrize(
    ("property_name", "edges", "expected"),
    [
        pytest.param("margin", ("1px", "2px", "3px", "4px"), "1px 2px 3px 4px", id="margin-lengths"),
        pytest.param("margin", ("1px", "2px", "3px", ".5px"), "1px 2px 3px .5px", id="margin-leading-fraction"),
        pytest.param("margin", ("1px", "2px", "3px", "-.5px"), "1px 2px 3px -.5px", id="margin-negative-fraction"),
        pytest.param("margin", ("1px", "2px", "3px", "1.5px"), "1px 2px 3px 1.5px", id="margin-decimal"),
        pytest.param(
            "margin", ("1px", "2px", "3px", ".51px"), "1px 2px 3px .51px", id="margin-multiple-fraction-digits"
        ),
        pytest.param(
            "margin",
            ("1px", "2px", "3px", f"+1e{_OVERFLOW_EXPONENT}px"),
            f"1px 2px 3px +1e{_OVERFLOW_EXPONENT}px",
            id="margin-positive-overflow-length",
        ),
        pytest.param(
            "margin",
            ("1px", "2px", "3px", f"-1e-{_OVERFLOW_EXPONENT}px"),
            f"1px 2px 3px -1e-{_OVERFLOW_EXPONENT}px",
            id="margin-negative-underflow-length",
        ),
        pytest.param(
            "margin",
            ("1px", "2px", "3px", f"+.5e{_OVERFLOW_EXPONENT}px"),
            f"1px 2px 3px +.5e{_OVERFLOW_EXPONENT}px",
            id="margin-positive-fraction-overflow",
        ),
        pytest.param(
            "margin",
            ("1px", "2px", "3px", f"-.5e{_OVERFLOW_EXPONENT}px"),
            f"1px 2px 3px -.5e{_OVERFLOW_EXPONENT}px",
            id="margin-negative-fraction-overflow",
        ),
        pytest.param(
            "margin",
            ("1px", "2px", "3px", f"1.5E{_OVERFLOW_EXPONENT}px"),
            f"1px 2px 3px 1.5E{_OVERFLOW_EXPONENT}px",
            id="margin-uppercase-exponent-overflow",
        ),
        pytest.param(
            "margin",
            ("1px", "2px", "3px", f"1e{_OVERFLOW_EXPONENT}px"),
            f"1px 2px 3px 1e{_OVERFLOW_EXPONENT}px",
            id="margin-exponent-overflow",
        ),
        pytest.param(
            "margin",
            ("1px", "2px", "3px", f"1e-{_OVERFLOW_EXPONENT}px"),
            f"1px 2px 3px 1e-{_OVERFLOW_EXPONENT}px",
            id="margin-exponent-underflow",
        ),
        pytest.param(
            "margin",
            ("1px", "2px", "3px", f"1e+{_OVERFLOW_EXPONENT}px"),
            f"1px 2px 3px 1e+{_OVERFLOW_EXPONENT}px",
            id="margin-positive-exponent-overflow",
        ),
        pytest.param("padding", ("1px", "2px", "3px", "4px"), "1px 2px 3px 4px", id="padding-lengths"),
        pytest.param("margin", ("1px", "2px", "3px", "auto"), "1px 2px 3px auto", id="margin-auto"),
        pytest.param("margin", ("-1px", "2px", "3px", "-4%"), "-1px 2px 3px -4%", id="margin-negatives"),
        pytest.param("padding", ("0px", "0em", "-0%", "0"), "0 0 0%", id="padding-negative-zero"),
        pytest.param("margin", ("1%", "2%", "3%", "4%"), "1% 2% 3% 4%", id="margin-percentages"),
        pytest.param("margin", ("1rem", "2em", "3vh", "4vw"), "1rem 2em 3vh 4vw", id="margin-known-units"),
        pytest.param("margin", ("initial", "initial", "initial", "initial"), "initial", id="margin-wide"),
        pytest.param("padding", ("revert-layer",) * 4, "revert-layer", id="padding-wide"),
        pytest.param("padding", ("1px!important",) * 4, "1px!important", id="padding-important"),
    ],
)
def test_box_merge_supported_edges(property_name: str, edges: tuple[str, ...], expected: str) -> None:
    source: Final[str] = f"""a{{{
        ";".join(
            f"{property_name}-{side}:{value}"
            for side, value in zip(("top", "right", "bottom", "left"), edges, strict=True)
        )
    }}}"""
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (f"a{{{property_name}:{expected}}}",) * 2


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "a{border:1px solid red;border:!important}",
            "a{border:1px solid red}",
            id="border-fallback",
        ),
        pytest.param(
            "a{margin-left:4px;margin-top:1px;margin-right:2px;margin-bottom:3px;margin-left:}",
            "a{margin:1px 2px 3px 4px}",
            id="empty-edge-keeps-valid-fallback",
        ),
        pytest.param(
            "a{margin-left:4px;margin-top:1px;margin-right:2px;margin-bottom:3px;margin-left:x}",
            "a{margin-left:4px;margin-top:1px;margin-right:2px;margin-bottom:3px;margin-left:x}",
            id="invalid-edge-keeps-valid-fallback",
        ),
    ],
)
def test_box_and_border_cascade_fallback(source: str, expected: str) -> None:
    first: Final[str] = minify_css(source)
    assert (first, minify_css(first)) == (expected, expected)


_LEADING_BOM: Final[list[pytest.ParameterSet]] = [
    pytest.param("\ufeffa{color:red}b{color:blue}", "a{color:red}b{color:blue}", id="plain-rule"),
    pytest.param('\ufeff@charset "utf-8";a{color:red}', '@charset "utf-8";a{color:red}', id="charset"),
    pytest.param("\ufeff@import url(x.css);a{color:red}", '@import"x.css";a{color:red}', id="import"),
    pytest.param(
        '\ufeff@namespace svg url("http://www.w3.org/2000/svg");a{color:red}',
        '@namespace svg"http://www.w3.org/2000/svg";a{color:red}',
        id="namespace",
    ),
    pytest.param("\ufeff@layer base;a{color:red}", "@layer base;a{color:red}", id="layer"),
    pytest.param("\ufeff@media screen{a{color:red}}", "@media screen{a{color:red}}", id="media"),
    pytest.param("\ufeff", "", id="only-bom"),
    pytest.param("\ufeff\ufeffa{color:red}", "\ufeffa{color:red}", id="second-bom-kept"),
    pytest.param("a{color:red}\ufeffb{color:blue}", "a{color:red}\ufeffb{color:blue}", id="interior-bom-kept"),
    pytest.param("a", "a", id="short-input-without-bom"),
]


@pytest.mark.parametrize(("source", "expected"), _LEADING_BOM)
def test_minify_css_leading_bom_is_consumed(source: str, expected: str) -> None:
    assert minify_css(source) == expected


_BOM_IN_DECODED_TEXT: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        "<style>\ufeff@import url(x.css);a { color: red }</style><p>x</p>",
        "<style></style><p>x",
        id="style-at-rule-dropped",
    ),
    pytest.param(
        "<style>\ufeffa { color: red }</style><p>x</p>",
        "<style>\ufeffa{color:red}</style><p>x",
        id="style-rule-keeps-bom",
    ),
    pytest.param(
        '<p style="\ufeffcolor:red;width:1px">x</p>',
        "<p style=\ufeffcolor:red;width:1px>x",
        id="style-attribute",
    ),
]


@pytest.mark.parametrize(("source", "expected"), _BOM_IN_DECODED_TEXT)
def test_minify_html_leading_bom_in_decoded_text_is_content(source: str, expected: str) -> None:
    assert minify(source, Minify(minify_css=CSSMinify())) == expected


def test_minify_css_inline_leading_bom_is_content() -> None:
    assert minify_css_inline("\ufeffcolor:red;width:1px") == "\ufeffcolor:red;width:1px"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{b:calc(1", "a{b:1}", id="calc-open-at-end"),
        pytest.param("a{b:u+ font}", "a{b:u+ font}", id="range-separator-before-name"),
        pytest.param("a{b:u+/**/font}", "a{b:u+ font}", id="range-comment-before-name"),
        pytest.param("a{b:U+ background}", "a{b:U+ background}", id="range-separator-upper"),
        pytest.param("a{b:u+ a}", "a{b:u+ a}", id="range-separator-before-hex"),
        pytest.param("a{b:u+?/**/0}", "a{b:u+? 0}", id="range-wildcard-then-digit"),
        pytest.param("a{--c:u+/**/font}", "a{--c:u+/**/font}", id="custom-range-comment-before-name"),
        pytest.param("a{--c:u/**/+f}", "a{--c:u/**/+f}", id="custom-range-comment-before-plus"),
        pytest.param("a{--c:u+?/**/0}", "a{--c:u+?/**/0}", id="custom-range-wildcard-then-digit"),
        pytest.param("a{b:f(rgb(1,2,3)x)}", "a{b:f(#010203 x)}", id="folded-color-before-name"),
        pytest.param("a{b:f(rgb(1,2,3)\\31 21)}", "a{b:f(#010203 \\31 21)}", id="folded-color-before-escape"),
        pytest.param("a{b:f(rgb(1,2,3)1)}", "a{b:f(#010203 1)}", id="folded-color-before-number"),
        pytest.param("a{b:f(rgb(1,2,3)+1)}", "a{b:f(#010203 1)}", id="folded-color-before-signed-number"),
        pytest.param('a{b:f(rgb(1,2,3)"s")}', 'a{b:f(#010203"s")}', id="folded-color-before-string"),
        pytest.param("*/**/[x=y]{color:red}", "[x=y]{color:red}", id="universal-comment-before-attribute"),
        pytest.param("*/**/.c{color:red}", ".c{color:red}", id="universal-comment-before-class"),
        pytest.param("*/*a*/#x{color:red}", "#x{color:red}", id="universal-comment-before-hash"),
        pytest.param("a<!/**/--x{color:red}", "a<!/**/--x{color:red}", id="cdo-comment-before-name"),
        pytest.param("a{b:calc(+ /*!", "a{b:calc(+ )}/*!*/", id="calc-bang-open-at-end"),
        pytest.param("a{b:calc(+ /*!x*/ 1)}", "a{b:calc(+ /*!x*/ 1)}", id="bang-in-raw-calc-written-once"),
        pytest.param("a{unicode-range:/*!k*/x}", "a{unicode-range:x}/*!k*/", id="bang-before-raw-range"),
        pytest.param("a{unicode-range:/*!k*//*!j*/}", "/*!k*//*!j*/", id="bang-only-raw-range"),
        pytest.param("a{x:calc(/*!k*/-)}", "a{x:calc(/*!k*/-)}", id="bang-in-calc-kept-as-written"),
        pytest.param("a{x:var(--a,calc(/*!k*/-))}", "a{x:var(--a,calc(/*!k*/-))}", id="bang-in-calc-inside-var"),
        pytest.param("a{x:min(/*!k*/-, 1)}", "a{x:min(/*!k*/-, 1)}", id="bang-leading-min-argument"),
        pytest.param("a{x:min(1,- /*!k*/)}", "a{x:min(1,- )}/*!k*/", id="bang-trailing-min-argument"),
        pytest.param("@media /*!p*/ screen{a{b:c}}", "@media screen{a{b:c}}/*!p*/", id="bang-in-at-rule-prelude"),
        pytest.param("a{b:u+ab11e3%}", "a{b:u+ab11e3%}", id="range-digits-before-percent"),
        pytest.param("a{font:'t' u+ab11e3%}", "a{font:'t' u+ab11e3%}", id="font-family-range-before-percent"),
        pytest.param("a{b:u+ x}", "a{b:u+x}", id="range-separator-before-non-hex"),
        pytest.param("a{b:u+4?/**/0}", "a{b:u+4? 0}", id="range-wildcard-comment-before-digit"),
        pytest.param("a{b:u+4?/**/?}", "a{b:u+4? ?}", id="range-wildcard-comment-before-wildcard"),
        pytest.param("a{b:u+4?/**/x}", "a{b:u+4?x}", id="range-wildcard-comment-before-name"),
        pytest.param("a{b:u+4/**/-5}", "a{b:u+4 -5}", id="range-comment-before-dash"),
        pytest.param("a{b:x+ y}", "a{b:x+y}", id="plus-separator-before-name"),
        pytest.param("a{b:@abc 1}", "a{b:@abc 1}", id="at-keyword-before-number"),
        pytest.param("a{--c:u/**/x}", "a{--c:u/**/x}", id="custom-range-comment-before-name"),
        pytest.param("a{--c:u+4?/**/x}", "a{--c:u+4?x}", id="custom-range-wildcard-comment-before-name"),
        pytest.param("a{--c:u+4/**/-5}", "a{--c:u+4/**/-5}", id="custom-range-comment-before-dash"),
        pytest.param("a{--c:u+4?/**/0}", "a{--c:u+4?/**/0}", id="custom-range-wildcard-comment-before-digit"),
        pytest.param("a{--c:u+4?/**/?}", "a{--c:u+4?/**/?}", id="custom-range-wildcard-comment-before-wildcard"),
        pytest.param("a{--c:u+/**/?0}", "a{--c:u+/**/?0}", id="custom-range-comment-before-wildcard"),
        pytest.param("a{--c:u+/**/x}", "a{--c:u+x}", id="custom-range-plus-comment-before-name"),
        pytest.param("a{b:u+/**/?0}", "a{b:u+ ?0}", id="range-comment-before-wildcard"),
    ],
)
def test_minify_css_is_idempotent_for_range_calc_and_universal(source: str, expected: str) -> None:
    once = minify_css(source)
    assert once == expected
    assert minify_css(once) == once


@pytest.mark.parametrize("seed", range(400))
def test_minify_css_range_value_is_idempotent(seed: int) -> None:
    words: Final[tuple[str, ...]] = (
        "u", "U", "+", "?", "0", "4?", "f", "a", "1-2", "-", ".", "e", "%", "/**/", "/*!b*/", " ", "\\31 ", "x",
        "rgb(1,2,3)", "calc(/*!k*/-)", "min(/*!k*/-,1)", "var(--a,calc(/*!k*/-))",
    )  # fmt: skip
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    prop = rng.choice(["b", "--c"])
    body = "".join(rng.choice(words) for _ in range(rng.randint(1, 12)))
    source = f"a{{{prop}:{body}}}"
    once = minify_css(source)
    assert minify_css(once) == once, source


@pytest.mark.parametrize("seed", range(400))
def test_minify_css_selector_is_idempotent(seed: int) -> None:
    words: Final[tuple[str, ...]] = (
        "*", "[x=y]", ".c", "#x", ":hover", "/**/", " ", ">", "+", "a", "|", "<!", "--x", "/*!b*/", "\\31 ",
    )  # fmt: skip
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    rule = f"{''.join(rng.choice(words) for _ in range(rng.randint(1, 10)))}{{color:red}}"
    source = rng.choice([rule, f"@media /*!p*/ screen{{{rule}}}"])
    once = minify_css(source)
    assert minify_css(once) == once, source


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param('a{b:"\\41\\\n1"}', 'a{b:"\\41 1"}', id="hex-escape-then-digit"),
        pytest.param('a{b:"\\41\\\r\n1"}', 'a{b:"\\41 1"}', id="hex-escape-then-crlf-digit"),
        pytest.param('a{b:"\\41\\\n\\\n1"}', 'a{b:"\\41 1"}', id="hex-escape-then-two-continuations"),
        pytest.param('a{b:"\\4\\\n1"}', 'a{b:"\\4 1"}', id="one-digit-escape-then-digit"),
        pytest.param('a{b:"\\41\\\nb"}', 'a{b:"\\41 b"}', id="hex-escape-then-hex-letter"),
        pytest.param('a{b:"\\41\\\n g"}', 'a{b:"\\41  g"}', id="hex-escape-then-space"),
        pytest.param('a{b:"\\41\\\ng"}', 'a{b:"\\41g"}', id="hex-escape-then-non-hex"),
        pytest.param('a{b:"\\000041\\\n1"}', 'a{b:"\\0000411"}', id="six-digit-escape-then-digit"),
        pytest.param('a{b:"\\\\41\\\n1"}', 'a{b:"\\\\411"}', id="escaped-backslash-then-digit"),
        pytest.param('a{b:"x\\\n1"}', 'a{b:"x1"}', id="no-escape-then-digit"),
        pytest.param('a{b:url("\\\n41")}', "a{b:url(41)}", id="quoted-url-continuation-first"),
        pytest.param('a{b:url("\\41\\\n1")}', 'a{b:url("\\41 1")}', id="quoted-url-body"),
        pytest.param('a{b:local("\\41\\\n1")}', 'a{b:local("\\41 1")}', id="local-name"),
    ],
)
def test_minify_css_string_continuation_after_hex_escape(source: str, expected: str) -> None:
    minified = minify_css(source)
    assert minified == expected
    assert _css_string_values(minified) == _css_string_values(source)


def _css_string_values(css: str) -> list[str]:
    rule = next(node for node in tinycss2.parse_stylesheet(css) if node.type == "qualified-rule")
    declaration = next(node for node in tinycss2.parse_declaration_list(rule.content) if node.type == "declaration")
    return _string_values(declaration.value)


def _string_values(
    nodes: list[Any],  # simplint: ignore[imprecise-annotation]  # tinycss2 nodes share no static type
) -> list[str]:
    return [
        value
        for node in nodes
        for value in (
            [node.value]
            if node.type in {"string", "url"}
            else _string_values(node.arguments)
            if node.type == "function"
            else []
        )
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{filter:drop-shadow(calc(0\\}", "a{filter:drop-shadow(0\\})}", id="unclosed-calc-after-escape"),
        pytest.param("a{filter:blur(calc(1px + 2px", "a{filter:blur(3px)}", id="unclosed-calc-in-function"),
        pytest.param(
            "a{filter:blur(calc(1px + 2px) brightness(calc(1 + 1",
            "a{filter:blur(3px brightness(2))}",
            id="unclosed-calc-after-closed-calc",
        ),
        pytest.param("a{b:calc(1px)2\\}1px}", "a{b:1px 2\\}1px}", id="folded-value-before-number"),
        pytest.param("a{b:calc(2\\31 )a}", "a{b:2\\31  a}", id="hex-escape-folded-before-identifier"),
        pytest.param(
            "a{filter:drop-shadow(calc(2\\31 )a)}",
            "a{filter:drop-shadow(2\\31  a)}",
            id="filter-hex-escape-before-ident",
        ),
        pytest.param(
            "a{filter:drop-shadow(drop-shadow(min(calc(calc(202\\31 )0",
            "a{filter:drop-shadow(drop-shadow(min(calc(202\\31  0))))}",
            id="hex-escape-closes-folded-calc",
        ),
    ],
)
def test_minify_css_unclosed_filter_function_output(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a{filter:blur(calc(1px + 2em", "a{filter:blur(calc(1px + 2em))}", id="calc"),
        pytest.param("a{filter:calc(1px + 1\\}", "a{filter:calc(1px + 1\\})}", id="calc-before-escape"),
        pytest.param("a{filter:blur(calc(1px - 2em", "a{filter:blur(calc(1px - 2em))}", id="minus"),
        pytest.param("a{filter:blur(min(1px + 2em, 3px", "a{filter:blur(min(1px + 2em,3px))}", id="min"),
        pytest.param("a{filter:blur(max(1px, 2em + 1px", "a{filter:blur(max(1px,2em + 1px))}", id="max"),
        pytest.param("a{filter:blur(clamp(1px, 2em + 1px, 3px", "a{filter:blur(clamp(1px,2em + 1px,3px))}", id="clamp"),
        pytest.param("a{filter:calc(1px + calc(1px + 1", "a{filter:calc(1px + calc(1px + 1))}", id="nested-calc"),
        pytest.param(
            "a{filter:drop-shadow(1px 1px calc(1px + 2em",
            "a{filter:drop-shadow(1px 1px calc(1px + 2em))}",
            id="calc-in-drop-shadow",
        ),
        pytest.param("a{filter:drop-shadow(1px + 2px", "a{filter:drop-shadow(1px + 2px)}", id="drop-shadow"),
    ],
)
def test_minify_css_unclosed_filter_math_keeps_operator_spaces(source: str, expected: str) -> None:
    assert minify_css(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("a{filter:drop-shadow(calc(0\\}", id="unclosed-calc-after-escape"),
        pytest.param(
            "a{filter:  2px/**/+1px3transparent  *drop-shadow(  calc(0\\}", id="unclosed-calc-after-operators"
        ),
        pytest.param("a{filter:f( 0px,calc( 0\\}/**/)-\\},\\\\,1\\}}\n", id="escaped-brace-before-dash"),
        pytest.param("a{filter:drop-shadow(calc(1px\\})\\31 \\}\\\\)", id="escaped-brace-before-hex-escape"),
        pytest.param(
            "a{filter:drop-shadow(calc(2\\31 )\\31 drop-shadow(\\31 \\31 /**/\\drop-shadow(",
            id="hex-escape-before-nested-function",
        ),
        pytest.param(
            "a{filter:drop-shadow(drop-shadow(min(calc(calc(202\\31 )0", id="hex-escape-in-nested-unclosed-calc"
        ),
        pytest.param(
            "a{filter:drop-shadow(1px0drop-shadow(min(calc(calc(calc(1px)2\\}1px",
            id="folded-nested-calc-before-number",
        ),
        pytest.param("a{filter:drop-shadow(calc(0\\31 /**/)min(calc(\\}", id="hex-escape-then-min"),
        pytest.param("a{b:calc(1px)2\\}1px}", id="folded-calc-before-number"),
    ],
)
def test_minify_css_second_pass_keeps_unclosed_filter_functions(source: str) -> None:
    once = minify_css(source)
    assert minify_css(once) == once


@pytest.mark.parametrize("seed", range(300))
def test_minify_css_filter_value_with_escapes_is_idempotent(seed: int) -> None:
    words: Final[tuple[str, ...]] = (
        "drop-shadow(", "calc(", "min(", "max(", "clamp(", "blur(", "(", ")", " ", "/**/", "+", "-", "*", "1px", "0",
        "2", "\\}", "\\)", "\\31 ", "\\", "red", "#fff", ",", "var(--c)",
    )  # fmt: skip
    rng = random.Random(seed)  # ruff:ignore[suspicious-non-cryptographic-random-usage]  # a fixed corpus
    body = "".join(rng.choice(words) for _ in range(rng.randint(2, 14)))
    once = minify_css(f"a{{filter:{body}")
    assert minify_css(once) == once, body
