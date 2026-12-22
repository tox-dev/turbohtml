from __future__ import annotations

import json
import re
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Node executes the fixed benchmark corpus
import sys
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypeAlias, cast

import pytest
from bench.operations import INPUTS

import turbohtml
from turbohtml import Html, Minify, clean
from turbohtml._html import (  # simplint: ignore[private-import-path]  # AST oracle # ruff:ignore[import-private-name]
    _minify_js_parse,
)
from turbohtml.clean import JSMinify, minify_js

if TYPE_CHECKING:
    from collections.abc import Callable

    from work_steps import WorkSteps

_NODE: Final[str | None] = shutil.which("node")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("var  x  =  1 ;", "var x=1", id="whitespace"),
        pytest.param("a = 1 ; b = 2 ;", "a=1;b=2", id="statement-semicolons"),
        pytest.param("// line\nx = 1", "x=1", id="line-comment"),
        pytest.param("/* block */ x = 1", "x=1", id="block-comment"),
        # a `//!` line comment is not a banner: only block bang comments are kept (see test_bang_comments_kept)
        pytest.param("//! not a banner\nx = 1", "x=1", id="bang-line-comment-stripped"),
        pytest.param("function f ( a , b ) { return a + b }", "function f(a,b){return a+b}", id="function"),
        pytest.param("x = 1 + 2 * 3", "x=1+2*3", id="precedence-no-parens"),
        pytest.param("x = ( 1 + 2 ) * 3", "x=(1+2)*3", id="precedence-needs-parens"),
        pytest.param("x = a ** b ** c", "x=a**b**c", id="pow-right-assoc"),
        pytest.param("x = ( a ** b ) ** c", "x=(a**b)**c", id="pow-left-needs-parens"),
        # ECMA-262 §13.6: the left of ** must be an UpdateExpression, so an unparenthesised
        # UnaryExpression there (`-2**2`) is a SyntaxError; the parens are load-bearing and kept.
        # A UnaryExpression is allowed on the right, so those parens are dropped.
        pytest.param("x = ( - 2 ) ** 2", "x=(-2)**2", id="pow-left-unary-keeps-parens"),
        pytest.param("x = ( typeof a ) ** 2", "x=(typeof a)**2", id="pow-left-typeof-keeps-parens"),
        pytest.param("x = ( ! a ) ** 2", "x=(!a)**2", id="pow-left-not-keeps-parens"),
        pytest.param("x = 2 ** - 3", "x=2**-3", id="pow-right-unary-drops-parens"),
        pytest.param("x = ( a ++ ) ** 2", "x=a++**2", id="pow-left-postfix-update-no-parens"),
        # ECMA-262 §13.13: ?? may not sit next to an unparenthesised || or &&, so the parens that
        # separate the two families are load-bearing and must survive on either side.
        pytest.param("x = ( a || b ) ?? c", "x=(a||b)??c", id="nullish-left-or-keeps-parens"),
        pytest.param("x = ( a && b ) ?? c", "x=(a&&b)??c", id="nullish-left-and-keeps-parens"),
        pytest.param("x = a ?? ( b || c )", "x=a??(b||c)", id="nullish-right-or-keeps-parens"),
        pytest.param("x = a ?? ( b && c )", "x=a??(b&&c)", id="nullish-right-and-keeps-parens"),
        pytest.param("x = ( a ?? b ) || c", "x=(a??b)||c", id="or-left-nullish-keeps-parens"),
        pytest.param("x = ( a ?? b ) && c", "x=(a??b)&&c", id="and-left-nullish-keeps-parens"),
        pytest.param("x = a ?? b ?? c", "x=a??b??c", id="nullish-chain-no-parens"),
        pytest.param("x = a && b && c", "x=a&&b&&c", id="and-chain-no-parens"),
        pytest.param("x = a && b || c", "x=a&&b||c", id="and-or-no-parens"),
        # a logical operand of an arithmetic operator keeps only the precedence paren (no mix)
        pytest.param("x = ( a || b ) + c", "x=(a||b)+c", id="logical-in-arithmetic"),
        # §13.3.1 / §13.3.5: an optional chain may not be a template tag or `new` callee, so the
        # parens that terminate the chain are load-bearing.
        pytest.param("( a ?. b ) `t`", "(a?.b)`t`", id="optional-chain-tag-keeps-parens"),
        pytest.param("new ( a ?. b ) ( )", "new (a?.b)", id="optional-chain-new-callee-keeps-parens"),
        pytest.param("y = ( 1 )", "y=1", id="redundant-parens"),
    ],
)
def test_whitespace_and_precedence(source: str, expected: str) -> None:
    assert minify(source) == expected


def minify(source: str) -> str:
    # the structural tests pin un-mangled output, so names stay stable
    return minify_js(source, JSMinify(mangle=False, fold=False))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("return - 1", "return-1", id="return-minus"),
        pytest.param("return  .5", "return.5", id="return-dot-number"),
        pytest.param("a + + b", "a+ +b", id="plus-plus-not-increment"),
        pytest.param("a - - b", "a- -b", id="minus-minus-not-decrement"),
        pytest.param("a < ! -- b", "a<! --b", id="html-comment-open"),
        pytest.param("a -- > b", "a-- >b", id="html-comment-close"),
        pytest.param("x = /re/g . test ( s )", "x=/re/g.test(s)", id="regex-method"),
        pytest.param("/a/ instanceof b", "/a/ instanceof b", id="regex-then-keyword"),
        pytest.param("1 . toString ( )", "(1).toString()", id="number-member"),
        pytest.param("a instanceof B", "a instanceof B", id="instanceof-spacing"),
    ],
)
def test_adjacency_guard(source: str, expected: str) -> None:
    assert minify(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # a computed member with an identifier-name key lowers to dot access, but the object must be
        # parenthesized when it is a numeric literal so `25.toString` does not re-lex `25.` as a float
        # (#419): an integer object would otherwise produce the invalid `25.toString`
        pytest.param('25["toString"]()', "(25).toString()", id="int-computed-to-dot-parenthesizes"),
        pytest.param('0["x"]', "(0).x", id="zero-computed-to-dot-parenthesizes"),
        pytest.param('(3)["valueOf"]()', "(3).valueOf()", id="paren-int-computed-to-dot"),
        # a non-integer numeric object takes dot access unambiguously; the parens are the printer's
        # existing conservative choice, matching a plain `.` after a number
        pytest.param('3.5["x"]', "(3.5).x", id="float-computed-to-dot"),
        pytest.param('0x25["x"]', "(37).x", id="hex-computed-to-dot"),
        # a non-numeric object keeps lowering to bare dot access
        pytest.param('a["b"]', "a.b", id="ident-computed-to-dot"),
        # a non-identifier key keeps the brackets
        pytest.param('a["b c"]', 'a["b c"]', id="non-ident-key-keeps-brackets"),
    ],
)
def test_computed_member_to_dot(source: str, expected: str) -> None:
    assert minify(source) == expected


def test_minify_keeps_trailing_dot_after_numeric_member() -> None:
    assert minify_js("t,(0).") == "t,(0)."
    assert clean.minify("<script>t,(0).</script>", Minify(minify_js=JSMinify())) == "<script>t,(0).</script>"


@pytest.mark.parametrize(
    "options",
    [pytest.param(JSMinify(fold=False), id="mangle-only"), pytest.param(JSMinify(), id="mangle-and-fold")],
)
def test_dropped_function_leaves_no_binding_behind(options: JSMinify) -> None:
    source: Final[str] = "function f(){const x=073\nfunction f(g){x}[x,x]}"
    assert minify_js(source, options) == "function f(){[073,073]}"


def test_dropped_function_in_inline_script_leaves_no_binding_behind() -> None:
    markup: Final[str] = "<script>function f(){const x=073\nfunction f(g){x}[x,x]}</script>"
    assert clean.minify(markup, Minify(minify_js=JSMinify(fold=False))) == "<script>function f(){[073,073]}</script>"


@pytest.mark.parametrize(
    ("body", "value"),
    [
        # ECMA-262 §12.3 LineContinuation: a backslash then a LineTerminatorSequence (LF, CR, or the CR-LF
        # pair) is consumed as one unit and drops from the value, so a CRLF-authored source lexes instead
        # of the lexer rejecting the trailing LF as an unterminated string (#407)
        pytest.param(f"a{chr(0x5C)}{chr(0x0A)}b", "ab", id="lf"),
        pytest.param(f"a{chr(0x5C)}{chr(0x0D)}b", "ab", id="cr"),
        pytest.param(f"a{chr(0x5C)}{chr(0x0D)}{chr(0x0A)}b", "ab", id="crlf"),
        pytest.param(
            f"a{chr(0x5C)}{chr(0x0D)}{chr(0x0A)}b{chr(0x5C)}{chr(0x0D)}{chr(0x0A)}c",
            "abc",
            id="multi-segment-crlf",
        ),
    ],
)
def test_string_line_continuation_lexes(body: str, value: str) -> None:
    # without folding the literal keeps its lexeme, so lexing it proves the fix; folding re-encodes it by value
    assert minify_js(f'x="{body}"', JSMinify(fold=False)) == f'x="{body}"'
    assert minify_js(f'x="{body}"') == f'x="{value}"'
    assert minify_js(f'x="{body}"+""') == f'x="{value}"'


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("if ( x ) { a ( ) } else { b ( ) }", "if(x)a();else b()", id="if-else"),
        pytest.param("for ( let i = 0 ; i < n ; i ++ ) { f ( i ) }", "for(let i=0;i<n;i++)f(i)", id="for"),
        pytest.param("for ( const k in o ) { }", "for(const k in o);", id="for-in"),
        pytest.param("for ( const v of a ) { }", "for(const v of a);", id="for-of"),
        pytest.param("do { f ( ) } while ( c )", "do f();while(c)", id="do-while"),
        pytest.param(
            "switch ( x ) { case 1 : a ( ) ; break ; default : b ( ) }",
            "switch(x){case 1:a();break;default:b()}",
            id="switch",
        ),
        pytest.param(
            "try { a ( ) } catch ( e ) { b ( ) } finally { c ( ) }", "try{a()}catch(e){b()}finally{c()}", id="try"
        ),
        pytest.param("label : for ( ; ; ) { break label }", "label:for(;;)break label", id="labeled"),
        # a single scope-free statement drops the loop-body braces; a lexical declaration, an empty
        # body, or an already-braceless body keeps its form
        pytest.param("for ( ; ; ) g ( )", "for(;;)g()", id="loop-body-braceless-kept"),
        pytest.param("for ( ; ; ) { class C { } }", "for(;;){class C{}}", id="loop-body-class-kept"),
        pytest.param("for ( ; ; ) { function h ( ) { } }", "for(;;){function h(){}}", id="loop-body-function-kept"),
        pytest.param("do { } while ( c )", "do;while(c)", id="do-while-empty-body"),
        # an empty body block prints as the empty statement
        pytest.param("for ( ; ; ) { }", "for(;;);", id="loop-body-empty-block"),
        pytest.param("for ( ; ; ) { ; ; }", "for(;;);", id="loop-body-empty-statements"),
        pytest.param("for ( ; ; ) { { } }", "for(;;);", id="loop-body-nested-empty-block"),
        pytest.param("while ( x ) { }", "while(x);", id="while-body-empty-block"),
        pytest.param("with ( o ) { }", "with(o);", id="with-body-empty-block"),
        pytest.param("l : { }", "l:;", id="label-body-empty-block"),
        pytest.param("if ( a ) { } else { b ( ) }", "if(a);else b()", id="if-consequent-empty-block"),
        pytest.param("if ( a ) b ( ) ; else { }", "if(a)b();else;", id="if-alternate-empty-block"),
        pytest.param("do a ( ) ; while ( b )", "do a();while(b)", id="do-while-braceless-kept"),
        pytest.param("for ( ; ; ) { ; g ( ) }", "for(;;)g()", id="loop-body-empty-then-stmt"),
        pytest.param("for ( var a = ( b in c ) ; ; ) ;", "for(var a=(b in c);;);", id="for-init-in-parenthesised"),
        # an if branch, label body or with body flattens like a loop body; a consequent that would
        # end in an open `if` keeps (or gains) braces so the `else` stays attached to the outer if
        pytest.param("while ( x ) { if ( a ) { break } }", "while(x)if(a)break", id="if-branch-braces-drop"),
        pytest.param("l : { g ( ) }", "l:g()", id="label-body-braces-drop"),
        pytest.param("with ( o ) { g ( ) }", "with(o)g()", id="with-body-braces-drop"),
        pytest.param(
            "while ( x ) { if ( a ) { if ( b ) break } else d ( ) }",
            "while(x)if(a){if(b)break}else d()",
            id="dangling-else-braces-kept",
        ),
        pytest.param(
            "while ( x ) { if ( a ) { while ( y ) if ( b ) break } else d ( ) }",
            "while(x)if(a){while(y)if(b)break}else d()",
            id="dangling-else-loop-chain-kept",
        ),
        pytest.param(
            "while ( x ) { if ( a ) { if ( b ) break ; else e ( ) } else d ( ) }",
            "while(x)if(a)if(b)break;else e();else d()",
            id="closed-inner-else-flattens",
        ),
        pytest.param(
            "if ( a ) b : { if ( c ) break b } else d ( )",
            "if(a){b:if(c)break b}else d()",
            id="dangling-else-label-braced",
        ),
    ],
)
def test_statements(source: str, expected: str) -> None:
    assert minify(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("x = { a : 1 , b ( ) { } , get c ( ) { } }", "x={a:1,b(){},get c(){}}", id="object"),
        pytest.param("x = [ 1 , , 3 , , ]", "x=[1,,3,,]", id="array-holes"),
        pytest.param("x = a => a + 1", "x=a=>a+1", id="arrow-single-param"),
        pytest.param("x = ( a , b ) => a", "x=(a,b)=>a", id="arrow-multi-param"),
        pytest.param("f = ( ) => ( { a : 1 } )", "f=()=>({a:1})", id="arrow-object-body"),
        pytest.param("class C extends B { #p = 1 ; m ( ) { } }", "class C extends B{#p=1;m(){}}", id="class"),
        pytest.param("s = `a ${ x + 1 } b`", "s=`a ${x+1} b`", id="template"),
        pytest.param("new Foo ( 1 )", "new Foo(1)", id="new-with-args"),
        pytest.param("new a . b . C ( )", "new a.b.C", id="new-member-callee"),
        pytest.param("x = new X ( ) . y", "x=new X().y", id="new-before-member"),
        pytest.param("x = new X ( ) [ k ]", "x=new X()[k]", id="new-before-computed-member"),
        pytest.param("x = new X ( ) ?. y", "x=new X()?.y", id="new-before-optional-chain"),
        pytest.param("x = new X ( ) ( )", "x=new X()()", id="new-before-call"),
        pytest.param("x = new X ( ) `t`", "x=new X()`t`", id="new-before-template"),
        pytest.param("x = new X ( ) ** 2", "x=new X**2", id="new-before-operator"),
        pytest.param("class A extends new X ( ) { }", "class A extends new X{}", id="new-heritage"),
        pytest.param("x = async ( ) => 1", "x=async()=>1", id="async-arrow-parens"),
        pytest.param("x = async ( a , b ) => a", "x=async(a,b)=>a", id="async-arrow-params"),
        pytest.param("x = async a => a", "x=async a=>a", id="async-arrow-bare-param"),
        pytest.param("x = a ??= b", "x=a??=b", id="nullish-assign"),
    ],
)
def test_expressions(source: str, expected: str) -> None:
    assert minify(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # a regex with a `\` escape inside a parenthesised function/arrow expression:
        # the arrow-lookahead used to lex the `/` as division, hit the `\`, and leak the
        # speculative lexical error into the real parse (the jQuery/lodash desync). The
        # expected output pins that the regex survives intact rather than raising.
        pytest.param(r"(function(){var a = /\d/})", r"(function(){var a=/\d/})", id="func-expr"),
        pytest.param(r"(()=>{var a = /\d/})", r"()=>{var a=/\d/}", id="arrow-expr"),
        pytest.param(
            r"(function(){var a = /[\d]/, b = /\w+/g})",
            r"(function(){var a=/[\d]/,b=/\w+/g})",
            id="two-escaped-regexes",
        ),
    ],
)
def test_speculative_backtrack_does_not_leak_error(source: str, expected: str) -> None:
    assert minify(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("x = 1.0", "x=1", id="trailing-zero"),
        pytest.param("x = 0.5", "x=.5", id="leading-zero"),
        pytest.param("x = 1.50", "x=1.5", id="trailing-fraction-zero"),
        pytest.param("x = 5.", "x=5", id="trailing-dot"),
        pytest.param("x = 1_000_000", "x=1e6", id="separators-and-exponent"),
        pytest.param("x = 1000", "x=1e3", id="round-integer-exponent"),
        pytest.param("x = 100", "x=100", id="exponent-not-shorter"),
        pytest.param("x = 0", "x=0", id="zero-integer"),
        pytest.param(f"x = 1{'0' * 63}", "x=1e63", id="long-integer-exponent"),
        # a radix literal turns decimal when that is shorter and exact, up to 2^53
        pytest.param("x = 0xFF", "x=255", id="hex-to-decimal"),
        pytest.param("x = 0x3E8", "x=1e3", id="hex-to-exponent"),
        pytest.param("x = 0x1_0000", "x=65536", id="hex-separators-to-decimal"),
        pytest.param("x = 0x1fffffffffffff", "x=0x1fffffffffffff", id="hex-kept-when-decimal-not-shorter"),
        pytest.param("x = 0xFFFFFFFFFFFFFFFF", "x=0xFFFFFFFFFFFFFFFF", id="hex-kept-past-exact-range"),
        pytest.param("x = 007", "x=007", id="legacy-octal-kept"),
        pytest.param("x = 0.0", "x=0", id="zero-point-zero"),
        # a literal too long for the stack buffer takes the heap path; separators still go
        pytest.param(f"x = 1{'_000' * 23}", f"x=1{'000' * 23}", id="overflow-strips-separators"),
        # BigInt has no dot or exponent, so separator removal is its only safe shortening
        pytest.param("x = 1_000n", "x=1000n", id="bigint-strips-separators"),
        pytest.param("x = 0x1_0n", "x=0x10n", id="bigint-hex-strips-separators"),
        pytest.param("x = 123n", "x=123n", id="bigint-no-separators-verbatim"),
    ],
)
def test_number_canonicalization(source: str, expected: str) -> None:
    assert minify(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a^b", "a^b", id="bit-xor"),
        pytest.param("a&b", "a&b", id="bit-and"),
        pytest.param("a|b", "a|b", id="bit-or"),
        pytest.param("a<<b", "a<<b", id="shl"),
        pytest.param("a>>b", "a>>b", id="shr"),
        pytest.param("a>>>b", "a>>>b", id="ushr"),
        pytest.param("a%b", "a%b", id="mod"),
        pytest.param("a-=b", "a-=b", id="sub-assign"),
        pytest.param("a*=b", "a*=b", id="mul-assign"),
        pytest.param("a/=b", "a/=b", id="div-assign"),
        pytest.param("a%=b", "a%=b", id="mod-assign"),
        pytest.param("a**=b", "a**=b", id="pow-assign"),
        pytest.param("a<<=b", "a<<=b", id="shl-assign"),
        pytest.param("a>>=b", "a>>=b", id="shr-assign"),
        pytest.param("a>>>=b", "a>>>=b", id="ushr-assign"),
        pytest.param("a&=b", "a&=b", id="and-assign"),
        pytest.param("a|=b", "a|=b", id="or-assign"),
        pytest.param("a^=b", "a^=b", id="xor-assign"),
        pytest.param(
            "x={async f(){},*g(){},async*h(){}}", "x={async f(){},*g(){},async *h(){}}", id="async-gen-methods"
        ),
        pytest.param("(a?.b)()", "(a?.b)()", id="parenthesised-optional-callee"),
        pytest.param("for(var x=(a in b);;)c()", "for(var x=(a in b);;)c()", id="in-operator-in-for-init"),
        pytest.param("for(a instanceof b;;)c()", "for(a instanceof b;;)c()", id="instanceof-in-for-init"),
        pytest.param(";", "", id="empty-statement"),
        pytest.param(";;", "", id="empty-statements"),
        pytest.param("a>b", "a>b", id="greater-than"),
        pytest.param("o={x}", "o={x}", id="unmangled-shorthand-kept"),
        pytest.param("x=0o17", "x=15", id="octal-radix"),
        pytest.param("x=0O17", "x=15", id="octal-radix-upper"),
        pytest.param("x=0b101", "x=5", id="binary-radix"),
        pytest.param("x=0B101", "x=5", id="binary-radix-upper"),
        pytest.param("x=0XFF", "x=255", id="hex-radix-upper"),
        pytest.param("foo[0]", "foo[0]", id="three-char-computed-member"),
        pytest.param("leg[0]", "leg[0]", id="three-char-member-not-let"),
        pytest.param("lot[0]", "lot[0]", id="three-char-member-l-not-le"),
        pytest.param("x=0", "x=0", id="single-zero-not-octal"),
        pytest.param("function*g(){yield;yield x}", "function*g(){yield;yield x}", id="yield-with-and-without-arg"),
    ],
)
def test_operators_and_structural(source: str, expected: str) -> None:
    assert minify(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # the leading `(` must survive: it keeps a statement-position function/object from
        # being read as a declaration / block instead of an expression
        pytest.param("( function ( ) { } ) ( )", "(function(){}())", id="iife-statement-start"),
        pytest.param("( { a : 1 } )", "({a:1})", id="object-in-statement-position"),
    ],
)
def test_statement_position_parens_preserved(source: str, expected: str) -> None:
    assert minify(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("f({a:0},({}=0))", "f({a:0},({}=0))", id="object-pattern"),
        pytest.param("f([1],([a]=[]))", "f([1],([a]=[]))", id="array-pattern"),
        pytest.param("new f({a:0},({}=0))", "new f({a:0},({}=0))", id="new"),
        pytest.param("f({a:0},...({}=0))", "f({a:0},...({}=0))", id="spread"),
        pytest.param("f(g({a:0}),({}=0))", "f(g({a:0}),({}=0))", id="after-nested-call"),
        pytest.param("f(({}=0),{a:0})", "f({}=0,{a:0})", id="first-argument"),
        pytest.param("f(...({}=0))", "f(...{}=0)", id="first-spread"),
        pytest.param("f({a:0},(b=0))", "f({a:0},b=0)", id="identifier-target"),
        pytest.param("f({a:0},b=({}=0))", "f({a:0},b={}=0)", id="nested-in-value"),
        pytest.param("x=[{a:0},({}=0)]", "x=[{a:0},{}=0]", id="array-element"),
        pytest.param("f({a:0},([b])=>b)", "f({a:0},([b])=>b)", id="arrow-pattern-parameter"),
    ],
)
def test_destructuring_assignment_argument_parens(source: str, expected: str) -> None:
    assert minify(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # a bang block comment is a license/banner header kept byte-exact, the way the CSS minifier keeps
        # `/*! ... */`; every other comment is still stripped
        pytest.param("/*! (c) 2026 Me */\nvar x = 1", "/*! (c) 2026 Me */var x=1", id="bang-kept"),
        pytest.param("/* @license MIT */\na = 1", "/* @license MIT */a=1", id="license-kept"),
        pytest.param("/* @preserve keep */ a = 1", "/* @preserve keep */a=1", id="preserve-kept"),
        # the body survives verbatim: internal stars, newlines and alignment are not touched
        pytest.param("/*!\n * line\n */\na = 1", "/*!\n * line\n */a=1", id="bang-body-verbatim"),
        pytest.param("/* plain */ a = 1", "a=1", id="plain-block-stripped"),
        # a bang comment anywhere is hoisted into a leading banner, in source order
        pytest.param("a = 1;/*! trailing */", "/*! trailing */a=1", id="trailing-bang-hoisted"),
        pytest.param("/*! one */b = 1;/*! two */", "/*! one */ /*! two */b=1", id="two-bangs-source-order"),
        # a program that is nothing but a banner still emits it
        pytest.param("/*! banner only */", "/*! banner only */", id="banner-only"),
        # more banners than the initial capacity, to exercise the growth of the kept-comment list
        pytest.param(
            "/*!1*//*!2*//*!3*//*!4*//*!5*/x = 1",
            "/*!1*/ /*!2*/ /*!3*/ /*!4*/ /*!5*/x=1",
            id="many-bangs-grow",
        ),
    ],
)
def test_bang_comments_kept(source: str, expected: str) -> None:
    assert minify(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("/*! keep */\nfunction f(longName){return longName*2}", id="mangle-fold"),
        pytest.param("/* @license MIT */ const value = 1 + 2; use(value)", id="license-through-compress"),
    ],
)
def test_bang_comment_survives_full_minify_and_is_idempotent(source: str) -> None:
    once = minify_js(source)
    assert once.startswith("/*")  # the banner leads the output even with mangle and fold on
    assert minify_js(once) == once


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("var a=1,b=2;f(a <!--b\n)", "var a=1,b=2;f(a)", id="open-comment-mid-line"),
        pytest.param("<!--\nf(1)\n-->", "f(1)", id="wrapped-script"),
        pytest.param("f(1)\n  /* c */ --> x\nf(2)", "f(1),f(2)", id="close-after-block-comment"),
        pytest.param("x-->0", "x-- >0", id="close-mid-line-is-operators"),
        pytest.param("a< !--b", "a<! --b", id="spaced-open-is-operators"),
    ],
)
def test_html_like_comments(source: str, expected: str) -> None:
    assert minify_js(source) == expected


def test_less_than_stays_apart_from_regex() -> None:
    # `a</script>/i` would close an enclosing <script>
    assert minify_js("x=a < /script>/i") == "x=a< /script>/i"


def test_unparseable_input_raises() -> None:
    # module syntax is not handled; minify_js fails loudly rather than silently
    # echoing the source back, so an unminifiable script never passes unnoticed
    with pytest.raises(ValueError, match="module syntax"):
        minify("import x from 'y'; x()")


def test_non_string_argument_rejected() -> None:
    with pytest.raises(TypeError, match="source must be a str"):
        minify(123)  # ty: ignore[invalid-argument-type]  # wrong type on purpose, to test the guard


def test_minify_js_long_statement_list_keeps_arena_valid() -> None:
    # Each `a();b();var v=0;` run folds to one comma sequence, so the output stays flat while the
    # fold pass appends enough sequence nodes to reallocate (move) the node arena mid-list. The list
    # head has to be read back after that call, so a build that addressed the slot first would write
    # through the freed arena: run out of process so that crash is a non-zero exit, not a dead suite.
    # The counts straddle the 65,536-node arena growth where the reallocation lands (verified gcc).
    program = (
        "import sys\n"
        "from turbohtml.clean import minify_js\n"
        "for count in (6000, 6250, 6500):\n"
        "    body = ''.join(f'a{i}();b{i}();var v{i}=0;' for i in range(count))\n"
        "    out = minify_js(f'function f(){{{body}}}')\n"
        "    expected = 'function f(){' + ','.join(f'a{i}(),b{i}()' for i in range(count)) + '}'\n"
        "    assert out == expected, count\n"
        "sys.stdout.write('ok')\n"
    )
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true] - fixed argv, generated script
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=300, check=False
    )
    assert (result.returncode, result.stdout) == (0, "ok"), result.stderr


_SOURCE: Final[str] = "function f(){var longName=true;return longName}"


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param(None, "function f(){return!0}", id="default-is-full"),
        pytest.param(JSMinify(), "function f(){return!0}", id="explicit-full"),
        pytest.param(JSMinify(mangle=False), "function f(){var longName=!0;return longName}", id="fold-keep-names"),
        pytest.param(JSMinify(fold=False), "function f(){return true}", id="mangle-no-fold"),
        pytest.param(
            JSMinify(mangle=False, fold=False),
            "function f(){var longName=true;return longName}",
            id="whitespace-only",
        ),
    ],
)
def test_minify_js_options(options: JSMinify | None, expected: str) -> None:
    assert minify_js(_SOURCE, options) == expected


def test_minify_js_raises_on_unhandled_syntax() -> None:
    with pytest.raises(ValueError, match="at offset"):
        minify_js("function (")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # the never-fail contract: an unparsable script comes back byte-exact instead of raising
        pytest.param("function (", "function (", id="unparsable-verbatim"),
        # leniency only changes the failure path; a parsable script still minifies
        pytest.param(_SOURCE, "function f(){return!0}", id="valid-still-minifies"),
    ],
)
def test_minify_js_passthrough(source: str, expected: str) -> None:
    assert minify_js(source, on_error="passthrough") == expected


@pytest.mark.parametrize(
    "source", ["let n=1__0", "let n=1_", "let n=0x_1", "let n=0x1_g", "let n=1_a", "let n=0_1", "let n=08_1"]
)
def test_minify_js_rejects_invalid_numeric_separators(source: str) -> None:
    with pytest.raises(ValueError, match="at offset"):
        minify_js(source)
    assert minify_js(source, on_error="passthrough") == source


def test_minify_js_keeps_a_separated_literal_when_copies_would_grow_it() -> None:
    source = "function f(x){let n=1_0;return n-x+n-x+n-x}"
    assert minify_js(source, JSMinify(fold=False)) == "function f(a){let b=10;return b-a+b-a+b-a}"


def test_minify_js_legal_numeric_separators_keep_copy_cost_bounded(work_steps: WorkSteps) -> None:
    body = f"function f(x){{let n=NUMBER;return[{'n-x,' * 2_000}n-x]}}"
    separated = body.replace("NUMBER", f"1{'_0' * 150}")
    control = body.replace("NUMBER", f"1{'0' * 150}/*{'_' * 146}*/")
    assert len(separated) == len(control)
    assert minify_js(separated) == minify_js(control)
    work_steps.assert_within(partial(minify_js, separated), partial(minify_js, control), factor=2)


def test_minify_js_deep_rewrites_survive_small_thread_stack() -> None:
    code = """
import threading
from concurrent.futures import ThreadPoolExecutor
from turbohtml.clean import minify_js

threading.stack_size(512 * 1024)
source = "x=" + "new `${" * 280 + "1" + "}`(1)++?1:y=>{}=3,1" * 280
with ThreadPoolExecutor(max_workers=1) as pool:
    try:
        print(len(pool.submit(minify_js, source).result()) < len(source))
    except ValueError as error:
        print(str(error).startswith("nested too deeply"))
"""
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed interpreter and code
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stdout.strip()) == (0, "True"), result.stderr


def test_minify_js_nested_conditional_rewrites_raise_value_error() -> None:
    code = """
from turbohtml.clean import minify_js

count = 360
assignments = 156
source = "new function(){" * count + "f()"
source += ("}?" + "t=" * assignments + "1:" + "t=" * assignments + "2") * count
source += ";function z(){function a0(){}"
source += "".join(f"function a{i}(){{a{i - 1}()}}" for i in range(1, 12)) + "}"
try:
    print(len(minify_js(source)) < len(source))
except ValueError as error:
    print(str(error).startswith("nested too deeply"))
"""
    result = subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]  # fixed interpreter and code
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stdout.strip()) == (0, "True"), result.stderr


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(f"a{'.b' * 998}=1", id="assignment"),
        pytest.param(f"a{'.b' * 998},1", id="sequence"),
        pytest.param(f"new a{'.b' * 998}()", id="constructor"),
        pytest.param(f"a{'.b' * 998}++", id="update"),
    ],
)
def test_minify_js_counts_wrappers_after_deep_operands(source: str) -> None:
    with pytest.raises(ValueError, match="nested too deeply"):
        minify_js(source)


def test_minify_js_rejects_unclosed_constructor_arguments() -> None:
    with pytest.raises(ValueError, match=r"expected \) at offset 6"):
        minify_js("new a(")


def test_minify_js_rejects_unknown_on_error() -> None:
    with pytest.raises(ValueError, match="on_error must be 'raise' or 'passthrough', not 'skip'"):
        minify_js(_SOURCE, on_error="skip")  # ty: ignore[invalid-argument-type]  # bad mode on purpose


def test_minify_js_rejects_non_string() -> None:
    with pytest.raises(TypeError, match="source must be a str"):
        minify_js(123)  # ty: ignore[invalid-argument-type]  # wrong type on purpose, to test the guard


def test_inline_script_keeps_bang_comment() -> None:
    # the license header survives minification of an inline <script>, as it does for the standalone call
    out = _serialize_script("<script>/*! lib v1 */\nfunction plus(a,b){return a+b}</script>")
    assert out == "<script>/*! lib v1 */function plus(a,b){return a+b}</script>"


def _serialize_script(html: str) -> str:
    return turbohtml.parse(html).serialize(Html(layout=Minify(minify_js=JSMinify())))


def test_inline_script_unparsable_falls_back_verbatim() -> None:
    # a script the parser cannot handle is emitted unchanged (the errlen==0 opt-out), so one bad
    # <script> never breaks document serialization the way the standalone call's ValueError would
    assert _serialize_script("<script>function (</script>") == "<script>function (</script>"


@pytest.mark.parametrize(
    ("options", "text"),
    [
        pytest.param(JSMinify(), "JSMinify(mangle=True, fold=True)", id="defaults"),
        pytest.param(JSMinify(mangle=False), "JSMinify(mangle=False, fold=True)", id="no-mangle"),
    ],
)
def test_jsminify_repr(options: JSMinify, text: str) -> None:
    assert repr(options) == text


def test_jsminify_is_frozen_and_comparable() -> None:
    assert JSMinify() == JSMinify(mangle=True, fold=True)
    assert JSMinify(fold=False) != JSMinify()
    with pytest.raises(AttributeError):
        JSMinify().mangle = False  # ty: ignore[invalid-assignment]  # frozen on purpose


_CALLBACK_ORDER_ROWS: Final[tuple[tuple[str, int, tuple[int, int], str], ...]] = (
    ("minify-js-propagation", 0, (256, 2), "propagation-interleaved"),
    ("minify-js-propagation", 1, (96, 2), "propagation-interleaved-96"),
    ("minify-js-propagation", 2, (256, 2), "propagation-grouped"),
    ("minify-js-var-initialization", 0, (256, 2), "var-many"),
    ("minify-js-var-initialization", 1, (80, 2), "var-80"),
    ("minify-js-var-initialization", 2, (256, 1), "var-early"),
    ("minify-js-unlink", 0, (256, 3), "unlink-grouped"),
    ("minify-js-unlink", 1, (256, 3), "unlink-separated"),
    ("minify-js-unlink", 2, (64, 3), "unlink-one-declaration-64"),
    ("minify-js-unused-declarations", 0, (256, 0), "unused-many"),
    ("minify-js-unused-declarations", 1, (96, 0), "unused-96"),
    ("minify-js-single-use", 0, (256, 1), "single-use-grouped"),
    ("minify-js-single-use", 1, (256, 1), "single-use-separated"),
    ("minify-js-single-use", 2, (128, 1), "single-use-one-declaration-128"),
)
_CALLBACK_ORDER_MINIFIERS: Final[tuple[tuple[str, str | None, str], ...]] = (
    ("bench.core", None, "turbohtml"),
    ("bench.competitors.calmjs_parse", None, "calmjs"),
    ("bench.competitors.rjsmin", None, "rjsmin"),
    ("bench.competitors.jsmin", None, "jsmin"),
    ("bench.competitors.css_html_js_minify", None, "css-html-js-minify"),
    ("bench.competitors.terser", "terser", "terser"),
    ("bench.competitors.esbuild", "esbuild", "esbuild"),
    ("bench.competitors.tdewolff", "minify", "tdewolff"),
)


def _callback_order_expected(operation: str, case: int, shape: tuple[int, int]) -> dict[str, list[int] | list[None]]:
    count, repeat = shape
    values: Final[list[int]] = [index % 10 if operation == "minify-js-propagation" else index for index in range(count)]
    if operation == "minify-js-var-initialization":
        if case == 2:
            return {"calls": [None] * count, "result": [None] * count}
        return {"calls": values, "result": [value for index in values for value in (index, index % 10)]}
    if operation == "minify-js-unlink":
        return {"calls": values, "result": [value for index in values for value in (index, index % 10, index % 10)]}
    return {"calls": values, "result": [value for value in values for _ in range(repeat)]}


_CALLBACK_ORDER_CASES: Final[list[pytest.ParameterSet]] = [
    pytest.param(
        operation,
        case,
        module,
        _callback_order_expected(operation, case, shape),
        id=f"{row_id}-{minifier_id}",
        marks=[
            pytest.mark.skipif(
                module == "bench.competitors.calmjs_parse" and operation != "minify-js-var-initialization",
                reason="ES5 parser rejects const; covered by the rejection test",
            ),
            pytest.mark.skipif(
                executable is not None and shutil.which(executable) is None, reason=f"{executable} not available"
            ),
        ],
    )
    for operation, case, shape, row_id in _CALLBACK_ORDER_ROWS
    for module, executable, minifier_id in _CALLBACK_ORDER_MINIFIERS
]


@pytest.mark.oracle
@pytest.mark.skipif(_NODE is None, reason="node not available")
@pytest.mark.parametrize(("operation", "case", "module", "expected"), _CALLBACK_ORDER_CASES)
def test_minifiers_preserve_callback_order(
    operation: str, case: int, module: str, expected: dict[str, list[int] | list[None]]
) -> None:
    minify: Final[Callable[[str], str]] = cast("Callable[[str], str]", pytest.importorskip(module).minify_js)
    source: Final[str] = cast("str", INPUTS[operation]()[case][1])
    assert (
        json.loads(
            subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed corpus and CLI arguments
                [
                    cast("str", _NODE),
                    "-e",
                    (
                        f"{minify(source)};const calls=[];const "
                        "result=f(value=>(calls.push(value),value));console.log(JSON.stringify({calls,result}))"
                    ),
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            ).stdout
        )
        == expected
    )


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("operation", "case"),
    [
        pytest.param(operation, case, id=f"{operation}-{case}")
        for operation, count in (
            ("minify-js-propagation", 3),
            ("minify-js-single-use", 3),
            ("minify-js-unlink", 3),
            ("minify-js-unused-declarations", 2),
        )
        for case in range(count)
    ],
)
def test_minifiers_calmjs_rejects_const(operation: str, case: int) -> None:
    minify: Final[Callable[[str], str]] = cast(
        "Callable[[str], str]", pytest.importorskip("bench.competitors.calmjs_parse").minify_js
    )
    with pytest.raises(SyntaxError, match="Unexpected 'const'"):
        minify(cast("str", INPUTS[operation]()[case][1]))


@pytest.mark.parametrize(
    ("case", "count", "scale", "offset"),
    [
        pytest.param(0, 4096, 10, 1, id="plain"),
        pytest.param(1, 4096, 1000, 0, id="trailing-zeros"),
        pytest.param(2, 1_024, 10, 1, id="no-trailing-zeros-1024"),
    ],
)
def test_integer_benchmark_preserves_values(case: int, count: int, scale: int, offset: int) -> None:
    source: Final[str] = cast("str", INPUTS["minify-js-integers"]()[case][1])
    minified: Final[str] = minify_js(source)
    assert [int(float(value)) for value in minified.removeprefix("x=[").removesuffix("]").split(",")] == [
        (index + 1) * scale + offset for index in range(count)
    ]


_SExpr: TypeAlias = "list[_SExpr] | str"  # an AST-dump node: a `(head child...)` list, or an atom


_CORPUS: Final[list[dict[str, str | int]]] = json.loads(
    (Path(__file__).parent / "_corpus" / "tdewolff_js.json").read_text()
)

_CASES: Final[list[pytest.ParameterSet]] = [pytest.param(row["input"], id=f"L{row['line']}") for row in _CORPUS]


_SEXPR_TOKEN: Final[re.Pattern[str]] = re.compile(
    r"(?#opening or closing parenthesis)[()]|(?#quoted atom)'[^']*'|(?#unquoted atom)[^\s()']+"
)


_DUMP_PATTERN: Final[re.Pattern[str]] = re.compile(r"\(empty\)")

_NORM_PATTERN: Final[re.Pattern[str]] = re.compile(r"\(block\s*\(body\s*\)\)")

_NORM_PATTERN_2: Final[re.Pattern[str]] = re.compile(r"\(num '([^']*)'\)")

_NORM_PATTERN_3: Final[re.Pattern[str]] = re.compile(r"\(bigint '([^']*)'\)")

_NORM_PATTERN_4: Final[re.Pattern[str]] = re.compile(r"\s+")


@pytest.mark.parametrize("source", _CASES)
def test_semantic_equivalence(source: str) -> None:
    try:
        out = minify_js(source)
    except ValueError:
        # Parser rejection produces no minified output to compare.
        return
    # the structural transforms (whitespace, semicolons, parens) preserve the AST, so the
    # un-mangled output -- where identifier names are unchanged -- parses to the same tree;
    # a re-parse failure raises ValueError and fails the test. Rename correctness is gated by
    # execution differentials in test_mangle_differential.py.
    structural = nomangle(source)
    assert _norm(_minify_js_parse(source)) == _norm(_minify_js_parse(structural)), "minification changed the AST"
    # idempotence; minify_js re-parses out internally, so this also proves the mangled output parses
    assert minify_js(out) == out, "minification is not idempotent"


def nomangle(source: str) -> str:
    # the structural AST check compares un-mangled output, so names stay stable
    return minify_js(source, JSMinify(mangle=False, fold=False))


def _norm(dump: str) -> str:
    # Normalize an AST dump: drop empty statements and empty blocks (minified out, or printed as
    # `;`) and canonicalize numeric and BigInt literals (value-preserving number minification, BigInt
    # separator stripping) so equivalent ASTs match.
    dump = _DUMP_PATTERN.sub("", dump)
    while (stripped := _NORM_PATTERN.sub("", dump)) != dump:
        dump = stripped
    dump = _NORM_PATTERN_2.sub(lambda mt: f"(num '{_canon_num(mt.group(1))}')", dump)
    dump = _NORM_PATTERN_3.sub(lambda mt: f"(bigint '{mt.group(1).replace('_', '')}')", dump)
    # a["x"] == a.x and {"x":1} == {x:1} when the key is a bare identifier name; a quoted __proto__
    # data key keeps its quotes (its meaning differs from the bare form), so it is left alone
    name = r"""['"]([A-Za-z_$][A-Za-z0-9_$]*)['"]"""
    dump = re.sub(rf"\(prop \(str '{name}'\)\)", r"(prop (id '\1'))", dump)
    dump = re.sub(
        rf"\(key \(str '{name}'\)\)",
        lambda mt: mt.group(0) if mt.group(1) == "__proto__" else f"(key (id '{mt.group(1)}'))",
        dump,
    )
    tree, _ = _parse_sexpr(_SEXPR_TOKEN.findall(dump), 0)
    dump = _dump_sexpr(_unwrap_single_blocks(tree))
    dump = _NORM_PATTERN_4.sub(" ", dump)
    return dump.replace("( ", "(").replace(" )", ")").strip()


def _canon_num(lexeme: str) -> str:
    # Canonicalise a numeric lexeme exactly as the printer does, so the value-preserving
    # number minification (1.0 -> 1, 1000 -> 1e3) does not read as an AST difference.
    digits = _radix_to_decimal(lexeme.replace("_", ""))
    if digits[:2].lower() in {"0x", "0o", "0b"}:
        return digits
    has_e = "e" in digits or "E" in digits
    dot = digits.find(".")
    legacy = dot < 0 and not has_e and len(digits) > 1 and digits[0] == "0" and digits[1].isdigit()
    if has_e or legacy:
        return digits
    if dot < 0:
        zeros = len(digits) - len(digits.rstrip("0"))
        head = len(digits) - zeros
        if head == 0:
            return digits
        if zeros >= 1 and head + 1 + len(str(zeros)) < len(digits):
            return f"{digits[:head]}e{zeros}"
        return digits
    istart = 0
    while istart < dot and digits[istart] == "0":
        istart += 1
    fend = len(digits)
    while fend > dot + 1 and digits[fend - 1] == "0":
        fend -= 1
    out = digits[istart:dot]
    if fend > dot + 1:
        out += f".{digits[dot + 1 : fend]}"
    return out or "0"


def _radix_to_decimal(digits: str) -> str:
    # a radix literal up to 2^53 prints as its decimal digits when they are shorter
    if digits[:2].lower() not in {"0x", "0o", "0b"}:
        return digits
    value = int(digits, 0)
    return digits if value > 2**53 or len(str(value)) >= len(digits) else str(value)


def _parse_sexpr(tokens: list[str], pos: int) -> tuple[_SExpr, int]:
    # Parse one node of the AST dump (a `(head child...)` s-expression) into a nested list.
    if tokens[pos] != "(":
        return tokens[pos], pos + 1
    node: list[_SExpr] = []
    pos += 1
    while tokens[pos] != ")":
        child, pos = _parse_sexpr(tokens, pos)
        node.append(child)
    return node, pos + 1


def _dump_sexpr(node: _SExpr) -> str:
    if isinstance(node, list):
        return f"({' '.join(_dump_sexpr(child) for child in node)})"
    return node


def _unwrap_single_blocks(node: _SExpr) -> _SExpr:
    # Canonicalize a block that holds a single statement to that statement, so the minifier dropping a
    # loop body's braces (`for(;;){g()}` -> `for(;;)g()`) does not read as a difference. Applied uniformly
    # to both sides of the comparison; the minifier only ever drops braces around a scope-free statement,
    # and that it keeps a let/const/class/function block is pinned in test_minify.
    if not isinstance(node, list):
        return node
    node = [_unwrap_single_blocks(child) for child in node]
    if len(node) == 2 and node[0] == "block" and isinstance(node[1], list) and node[1] and node[1][0] == "body":
        statements = [child for child in node[1][1:] if isinstance(child, list)]
        if len(statements) == 1:
            return statements[0]
    return node


def test_corpus_is_substantial() -> None:
    # guard against an empty/short corpus silently passing the gate
    assert len(_CORPUS) > 700
