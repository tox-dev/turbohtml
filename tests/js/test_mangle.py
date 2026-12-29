from __future__ import annotations

import shutil
import string
import subprocess  # ruff:ignore[suspicious-subprocess-import]  # the test runs a fixed command in a subprocess
import time
from functools import partial
from timeit import timeit
from typing import TYPE_CHECKING, Final

import pytest

from turbohtml.clean import JSMinify, minify_js

if TYPE_CHECKING:
    from collections.abc import Callable

    from traced_bytes import PeakBytes
    from work_steps import WorkSteps

_NODE: Final[str | None] = shutil.which("node")

# NetBSD gives Python no per-thread CPU clock
_THREAD_TIME: Final[Callable[[], float]] = getattr(time, "thread_time", time.process_time)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("function f(longName, other){return longName+other}", "function f(a,b){return a+b}", id="params"),
        pytest.param(
            "function f(){var localVar=g();return localVar*localVar}",
            "function f(){var a=g();return a*a}",
            id="local",
        ),
        pytest.param("var g=(alpha,beta)=>alpha+beta", "var g=(a,b)=>a+b", id="arrow-params"),
        pytest.param(
            "function outer(x){function inner(y){return x+y}return inner}",
            "function outer(a){return function(b){return a+b}}",
            id="closure-capture",
        ),
        pytest.param("function f(p,q){return p+p+q}", "function f(a,b){return a+a+b}", id="frequency-shortest-name"),
        pytest.param("function f(p,q){return q+q+q+p}", "function f(b,a){return a+a+a+b}", id="most-used-first"),
        # a nested function reuses the name of an outer binding it never reads
        pytest.param(
            "function f(longName){return function(inner){return inner}}",
            "function f(a){return function(a){return a}}",
            id="unread-outer-name-reused",
        ),
        pytest.param(
            "function f(x){return function(){return function(){return function(){return x}}}}",
            "function f(a){return function(){return function(){return function(){return a}}}}",
            id="read-through-nested-scopes",
        ),
        pytest.param(
            f"function f({','.join(f'p{index}' for index in range(20))})"
            f"{{return {'+'.join(f'p{index}' for index in range(20))}+p19+p19}}",
            "function f(b,c,d,e,f,g,h,i,j,k,l,m,n,o,p,q,r,s,t,a){return b+c+d+e+f+g+h+i+j+k+l+m+n+o+p+q+r+s+t+a+a+a}",
            id="many-bindings-most-used-first",
        ),
        # a binding read more times than the program has symbols still sorts first
        pytest.param(
            f"function f({','.join(f'p{index}' for index in range(17))})"
            f"{{return {'+'.join(f'p{index}' for index in range(17))}{'+p16' * 30}}}",
            f"function f(b,c,d,e,f,g,h,i,j,k,l,m,n,o,p,q,a){{return b+c+d+e+f+g+h+i+j+k+l+m+n+o+p+q+a{'+a' * 30}}}",
            id="many-bindings-uses-past-symbol-count",
        ),
        pytest.param("function f(a1){var a1=g()}", "function f(a){g()}", id="parameter-redeclared-unread"),
        pytest.param(
            "function transform(value){return value+a+b+c}",
            "function transform(d){return d+a+b+c}",
            id="single-character-free-names",
        ),
        pytest.param("function f(p){return p.toString()}", "function f(a){return a.toString()}", id="property-kept"),
        pytest.param("function f(){}", "function f(){}", id="nothing-renamable"),
        # a renamed shorthand binding must expand to key:value or it reads the wrong property
        pytest.param("function f({x}){return x}", "function f({x:a}){return a}", id="shorthand-pattern-expanded"),
        pytest.param(
            "function f(){var x=g();return{x}}", "function f(){var a=g();return{x:a}}", id="shorthand-literal-expanded"
        ),
        # a global shorthand binding is never renamed, so it stays a shorthand (not expanded)
        pytest.param("let x=1;o={x}", "let x=1;o={x}", id="shorthand-global-kept"),
        pytest.param("function f(){var x=1;with(o){x}}", "function f(){var x=1;with(o)x}", id="with-poisons"),
        pytest.param(
            "function f(){eval('x');var y=1;return y}", "function f(){eval('x');var y=1;return y}", id="eval-poisons"
        ),
        pytest.param("let top=1;function f(){return top}", "let top=1;function f(){return top}", id="global-kept"),
        # a named function/class expression binds its name only inside its own body, so the name
        # is renamed like any local (its references go with it); a declaration name stays kept
        pytest.param("var f=function rec(n){return rec}", "var f=function a(b){return a}", id="nfe-name-renamed"),
        pytest.param(
            "var C=class Self{m(){return Self}}", "var C=class a{m(){return a}}", id="class-expr-name-renamed"
        ),
        pytest.param("function decl(){return decl}", "function decl(){return decl}", id="func-decl-name-kept"),
        # labels are their own namespace: the label renames (with its break/continue) while a
        # same-named variable renames independently, and a global variable still stays put
        pytest.param("outer:for(;;){break outer}", "a:for(;;)break a", id="label-renamed"),
        pytest.param("x:for(var x=0;x<1;x++)break x", "a:for(var x=0;x<1;x++)break a", id="label-and-var-share-name"),
        # four-character callees that differ from `eval` at each position must not poison
        pytest.param("oval(1)", "oval(1)", id="eval-lookalike-char0"),
        pytest.param("exit(1)", "exit(1)", id="eval-lookalike-char1"),
        pytest.param("even(1)", "even(1)", id="eval-lookalike-char2"),
        pytest.param("evan(1)", "evan(1)", id="eval-lookalike-char3"),
    ],
)
def test_renames(source: str, expected: str) -> None:
    assert minify_js(source) == expected


@pytest.mark.parametrize(
    ("source", "options", "expected"),
    [
        pytest.param(
            "!function(){var x=i;const y=5;x,y}",
            JSMinify(mangle=True, fold=False),
            "!function(){i;5}",
            id="sequence-drops-earlier-read",
        ),
        pytest.param(
            "function f(){var x=i;const y=5;return x,y}",
            JSMinify(mangle=True, fold=False),
            "function f(){i;return 5}",
            id="return-sequence",
        ),
        pytest.param(
            "function f(){var p=1;const y=5;p,y}",
            JSMinify(mangle=True, fold=False),
            "function f(){5}",
            id="dropped-local-read",
        ),
        # fold first merges `g();$` into the sequence `g(),$`, which the mangler then collapses
        pytest.param(
            "{let $=1;g();$}", JSMinify(mangle=True, fold=True), "g(),1", id="pure-statement-merged-then-collapsed"
        ),
        pytest.param("{let $=1;/a/;x=$}", JSMinify(mangle=True, fold=True), "x=1", id="regex-statement-dropped"),
        pytest.param(
            "function f(){const y=5;var x;return 0,x=y}",
            JSMinify(mangle=True, fold=False),
            "function f(){return 5}",
            id="dead-store-value",
        ),
        pytest.param(
            "function f(){const y=5;var t;return t=y,t}",
            JSMinify(mangle=True, fold=False),
            "function f(){return 5}",
            id="assign-then-read",
        ),
        pytest.param(
            "function f(){const t=5;var s=t;return s}",
            JSMinify(mangle=True, fold=False),
            "function f(){return 5}",
            id="inlined-initializer",
        ),
        pytest.param(
            "function g(){function f(){return 1}return 0,f}",
            JSMinify(mangle=True, fold=False),
            "function g(){return function(){return 1}}",
            id="function-declaration",
        ),
    ],
)
def test_binding_read_that_moved_survives(source: str, options: JSMinify, expected: str) -> None:
    # a rewrite that moves a read must not leave the mangler inlining a binding at the read's old node (#1035)
    assert minify_js(source, options) == expected


@pytest.mark.skipif(_NODE is None, reason="node not available")
@pytest.mark.parametrize(
    "snippet",
    [
        pytest.param("(function(){var a=1,b=2;function s(x){return x+a+b}console.log(s(10))})()", id="closure"),
        pytest.param(
            "(function(){let r=[];for(let i=0;i<3;i++)r.push(()=>i);console.log(r.map(f=>f()).join(','))})()",
            id="let-per-iteration-closure",
        ),
        pytest.param(
            "(function(){function outer(n){function inner(){return n*2}return inner()}console.log(outer(21))})()",
            id="nested",
        ),
        pytest.param(
            "(function(){var x=1;{let x=2;console.log(x)}console.log(x)})()",
            id="block-shadowing",
        ),
        pytest.param(
            "(function(){var o={get v(){return this._v},set v(n){this._v=n}};o.v=5;console.log(o.v)})()",
            id="accessors",
        ),
        # enough distinct locals to spill the name tables past several resizes, push the
        # base-54 counter into two-character names, and make it skip the reserved word it
        # lands on (`if` is base-54 index 332, so 340 bindings reach and skip it)
        pytest.param(
            f"""(function(){{var {
                ",".join(f'v{index}="literal long enough to stay {index}"' for index in range(340))
            };console.log("""
            # each read twice, of a long literal: a short or single-read one would inline instead
            f"""{"+".join(f"v{index}+v{index}" for index in range(340))})}})()""",
            id="many-locals",
        ),
        pytest.param(
            "(function(){function f([,x]){return x}console.log(f([1,2]))})()",
            id="array-elision-pattern",
        ),
        # more block scopes than the scope array's initial capacity, forcing it to grow
        pytest.param(f"(function(){{{'{let a=1}' * 20}console.log('ok')}})()", id="many-scopes"),
        # a renamed named-function-expression name must keep resolving to itself (recursion)
        pytest.param(
            "(function(){var f=function fact(n){return n<=1?1:n*fact(n-1)};console.log(f(5))})()",
            id="nfe-recursion",
        ),
        # a renamed class-expression name must keep resolving to itself from the body
        pytest.param(
            "(function(){var C=class Self{static make(){return new Self}};console.log(C.make()instanceof C)})()",
            id="class-expr-self-reference",
        ),
        # the expression name and a shadowing parameter of the same source name stay distinct
        pytest.param(
            "(function(){var f=function dup(dup){return dup};console.log(f(7))})()",
            id="nfe-name-shadowed-by-param",
        ),
        # a labeled continue/break must still target its (renamed) label, even when a variable
        # of the same name is renamed independently in the same scope
        pytest.param(
            "(function(){var out=[];loop:for(var i=0;i<3;i++){if(i===1)continue loop;out.push(i)}"
            "console.log(out.join(''))})()",
            id="labeled-continue",
        ),
        pytest.param(
            "(function(){x:for(var x=0;x<2;x++)for(var y=0;y<2;y++){if(y)continue x;console.log(x,y)}})()",
            id="label-and-var-same-name-nested",
        ),
        # past 52 nesting levels the label is kept verbatim rather than risk a multi-character name;
        # break to the outermost (renamed) and innermost (kept) labels both still resolve
        pytest.param(
            f"(function(){{{''.join(f'L{depth}:' for depth in range(53))}for(;;){{break L0}}}})();console.log('ok')",
            id="label-depth-cap",
        ),
        # a binding read after a dropped pure sequence element keeps its value, not an outer name (#1035)
        pytest.param(
            "var i=7;console.log((function(){var x=i;const y=5;return x,y})())",
            id="read-survives-sequence-collapse",
        ),
        pytest.param(
            "var t=7;console.log((function(){const t=5;var s=t;return s})())",
            id="read-survives-inlined-initializer",
        ),
        pytest.param(
            "try{(function(){g();function g(){var y;y=x}let x=1})()}catch(e){console.log(e.constructor.name)}",
            id="read-before-initialization-throws",
        ),
        pytest.param(
            "(function(){var one=g(1),two=g(2);function g(n){return function(m){return n+m+typeof two}}"
            "console.log(one(3),two(4),(function(x){return x*2})(5))})()",
            id="outer-names-reused-unless-read",
        ),
    ],
)
def test_mangling_preserves_behavior(snippet: str) -> None:
    assert _run(snippet) == _run(minify_js(snippet))


def _run(code: str) -> str:
    assert _NODE is not None  # the callers are skipped when node is unavailable
    # the first node start on a cold Windows runner has taken over a minute on its own; the timeout
    # is only here to bound a snippet that never returns, so it sits well clear of a slow launch
    result = subprocess.run([_NODE, "-e", code], capture_output=True, text=True, timeout=300, check=False)  # ruff:ignore[subprocess-without-shell-equals-true]
    return result.stdout + result.stderr


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("function f(a1){var a1=g()}", id="parameter-redeclared-unread"),
        pytest.param(
            "x=(p,q)=>{try{throw 1}catch(e){try{var p=typeof c}catch(E){L(E)}}return 6}",
            id="parameter-redeclared-in-catch",
        ),
        pytest.param(
            "function f(){function h(){return 1}var h=g();return function(){return h}}", id="function-redeclared"
        ),
        # a `{x = 1}` shorthand names x once, as its `{x: y = 1}` output does
        pytest.param(
            "function memo(fn,options={}){const{cache=new Map,key}=options;"
            "return function(arg){const k=key?key(arg):arg;return cache.has(k)?cache.get(k):fn(arg)}}",
            id="shorthand-default",
        ),
        pytest.param("function conv(g,o,{context='v'}={}){h(g,o,{context});return context+o}", id="shorthand-param"),
    ],
)
def test_renaming_is_stable(source: str) -> None:
    once = minify_js(source)
    assert minify_js(once) == once


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("{function g(){return 1}}g()", "{function g(){return 1}}g()", id="top-level-block-kept"),
        pytest.param(
            "function t(){{function g(){return 1}}return typeof g}",
            "function t(){{function g(){return 1}}return typeof g}",
            id="unread-in-block-kept",
        ),
        pytest.param(
            "function t(){{function g(){return 1}g()}return typeof g}",
            "function t(){{function g(){return 1}g()}return typeof g}",
            id="single-use-in-block-not-inlined",
        ),
        pytest.param(
            "function t(){var g=1;{function g(){}}return g}",
            "function t(){var g=1;{function g(){}}return g}",
            id="outer-var-not-propagated",
        ),
        pytest.param(
            "function t(){var g=1,h=g;{function g(){}}return[h,g]}",
            "function t(){var g=1,a=g;{function g(){}}return[a,g]}",
            id="outer-var-keeps-name",
        ),
        pytest.param(
            "function t(){function g(){}return[g,g]}",
            "function t(){function a(){}return[a,a]}",
            id="body-level-renamed",
        ),
        pytest.param(
            "function t(){class C{}return[C,C]}", "function t(){class a{}return[a,a]}", id="body-level-class-renamed"
        ),
        pytest.param(
            "function t(){var g=1;try{throw 0}catch(e){function g(){}}return typeof g}",
            "function t(){var g=1;try{throw 0}catch(a){function g(){}}return typeof g}",
            id="catch-block-outer-var-kept",
        ),
        pytest.param(
            "function t(){var g=1;try{throw 0}catch{function g(){}}return typeof g}",
            "function t(){var g=1;try{throw 0}catch{function g(){}}return typeof g}",
            id="catch-block-without-binding",
        ),
        pytest.param(
            "function t(){var g=1;if(1)function g(){}return typeof g}",
            "function t(){var g=1;if(1)function g(){}return typeof g}",
            id="if-clause-outer-var-kept",
        ),
        pytest.param(
            "function t(){var g=1;if(0);else function g(){}return typeof g}",
            "function t(){var g=1;if(0);else function g(){}return typeof g}",
            id="else-clause-outer-var-kept",
        ),
        # a same-named catch parameter sits between the block and the function's own binding, which the hoisted var
        # still shadows
        pytest.param(
            "function t(){return function g(){try{}catch(g){{function g(){}}}return typeof g}}",
            "function t(){return function g(){try{}catch(g){{function g(){}}}return typeof g}}",
            id="catch-parameter-hides-self-name",
        ),
        # a catch block scopes its own let like any block, so the binding renames instead of resolving outward
        pytest.param(
            "function t(){try{throw 0}catch(e){let q=h();return[q,q]}}",
            "function t(){try{throw 0}catch(b){let a=h();return[a,a]}}",
            id="catch-block-let-renamed",
        ),
    ],
)
def test_annex_b_block_function(source: str, expected: str) -> None:
    assert minify_js(source) == expected


@pytest.mark.skipif(_NODE is None, reason="node not available")
@pytest.mark.parametrize(
    "snippet",
    [
        pytest.param("{function g(){return 1}}console.log(typeof g)", id="top-level"),
        pytest.param("function t(){if(1){function g(){return 2}}return g()}console.log(t())", id="if-block"),
        pytest.param("function t(){{function g(){return 1}g()}return typeof g}console.log(t())", id="used-in-block"),
        pytest.param(
            "function t(){{function g(){return 1}}{function g(){return 2}}return g()}console.log(t())",
            id="later-block-wins",
        ),
        pytest.param("function t(){var g=1;{function g(){}}return typeof g}console.log(t())", id="outer-var"),
        pytest.param(
            "function o(){var g=5;function t(){{function g(){}}return g}return typeof t()}console.log(o())",
            id="outer-function-binding",
        ),
        pytest.param(
            "function f(){var g=1;try{throw 0}catch(e){function g(){}}return typeof g}console.log(f())",
            id="catch-block-outer-var",
        ),
        pytest.param(
            "function f(){var g=1;try{throw 0}catch(e){function g(){return 2}}return g()}console.log(f())",
            id="catch-block-outer-var-called",
        ),
        pytest.param(
            "function o(){var g=5;function t(){try{throw 0}catch(e){function g(){}}return g}return typeof t()}"
            "console.log(o())",
            id="catch-block-outer-function-binding",
        ),
        pytest.param(
            "console.log((function g(){try{}catch(g){{function g(){}}}return typeof g})())",
            id="catch-parameter-hides-self-name",
        ),
        pytest.param("function f(){var g=1;if(1)function g(){}return typeof g}console.log(f())", id="if-clause"),
        pytest.param(
            "function f(){var g=1;if(0);else function g(){}return typeof g}console.log(f())", id="else-clause"
        ),
    ],
)
def test_annex_b_block_function_preserves_behavior(snippet: str) -> None:
    assert _run(snippet) == _run(minify_js(snippet))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("function f(param){function param(){}}", "function f(a){function a(){}}", id="param-unread"),
        pytest.param(
            "function f(param){function param(){}return param}",
            "function f(a){function a(){}return a}",
            id="param-read-once",
        ),
        pytest.param(
            "function f(param){return param;function param(){}}",
            "function f(a){return a;function a(){}}",
            id="param-read-before-declaration",
        ),
        pytest.param("function f(...rest){function rest(){}}", "function f(...a){function a(){}}", id="rest-param"),
        pytest.param(
            "function f({key}){function key(){}}", "function f({key:a}){function a(){}}", id="destructured-param"
        ),
        pytest.param("var g=param=>{function param(){}}", "var g=a=>{function a(){}}", id="arrow-param"),
        pytest.param("class C{m(param){function param(){}}}", "class C{m(a){function a(){}}}", id="method-param"),
        pytest.param(
            "function f(){var [item]=[];function item(){}}",
            "function f(){var [a]=[];function a(){}}",
            id="destructured-var-unread",
        ),
        pytest.param(
            "function f(){var [item]=[];function item(){}return[item,item]}",
            "function f(){var [a]=[];function a(){}return[a,a]}",
            id="destructured-var-read-twice",
        ),
        pytest.param(
            "function f(){for(var [item] of list);function item(){}}",
            "function f(){for(var [a] of list);function a(){}}",
            id="for-of-destructured-var",
        ),
    ],
)
def test_function_declaration_shares_binding(source: str, expected: str) -> None:
    assert minify_js(source) == expected


@pytest.mark.skipif(_NODE is None, reason="node not available")
@pytest.mark.parametrize(
    "snippet",
    [
        pytest.param("function f(a){function a(){}return typeof a}console.log(f(1))", id="param"),
        pytest.param("function f(a){'use strict';function a(){}return typeof a}console.log(f(1))", id="strict"),
        pytest.param(
            "function f(a=1,g=()=>a){function a(){}return[typeof a,g()]}console.log(f())", id="default-param-scope"
        ),
        pytest.param("function f(a){function a(){}return typeof arguments[0]}console.log(f(1))", id="arguments-alias"),
        pytest.param("function f(a){function a(){}a=5;return a}console.log(f(1))", id="reassigned"),
        pytest.param("function f(){var [a]=[2];function a(){}return[a,a]}console.log(f())", id="destructured-var"),
        pytest.param("function f(){var [a]=[];function a(){}return typeof a}console.log(f())", id="var-hole"),
    ],
)
def test_function_declaration_shares_binding_preserves_behavior(snippet: str) -> None:
    assert _run(snippet) == _run(minify_js(snippet))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("var a;function f(x){a++}", "var a;function f(b){a++}", id="top-level-var-written-inside"),
        pytest.param("var a;function f(x){[a]=x}", "var a;function f(b){[a]=b}", id="top-level-var-only-written"),
        # a top-level binding nothing reads or writes has no reference a local of its name could capture
        pytest.param("var a;function f(x){return x}", "var a;function f(a){return a}", id="top-level-var-unreferenced"),
        # an unread var declared in a loop or block hoists out through it, where a lexical binding of its name is a
        # redeclaration
        pytest.param("for(const v of x){var a}", "for(const b of x)var a", id="top-level-var-unreferenced-in-loop"),
        pytest.param("{let v;{var a}v()}", "{let b;var a;b()}", id="top-level-var-unreferenced-in-block"),
        # declared beside the block rather than inside it, the var does not pass through it
        pytest.param("var a;{let v;v()}", "var a;{let a;a()}", id="top-level-var-unreferenced-beside-block"),
        pytest.param(
            "function a(){}function f(x){return x}a()",
            "function a(){}function f(b){return b}a()",
            id="top-level-function-called-outside",
        ),
        pytest.param(
            "var a=1;function f(x,y){return a+x+y}", "var a=1;function f(b,c){return a+b+c}", id="top-level-var-read"
        ),
        pytest.param(
            "var a=1;function f(x){return function(y){return a+x+y}}",
            "var a=1;function f(b){return function(c){return a+b+c}}",
            id="read-two-scopes-down",
        ),
        pytest.param("let a=1;{let x=g();h(a,x,x)}", "let a=1;{let b=g();h(a,b,b)}", id="top-level-block"),
        pytest.param("const a=1;function f(x){return[a,x]}", "const a=1;function f(b){return[a,b]}", id="const"),
        pytest.param("var a=1;var f=x=>a+x", "var a=1,f=b=>a+b", id="arrow-param"),
        # a label is its own namespace, so its name stays free for a binding
        pytest.param(
            "function f(x){a:for(;;)break a;return x}", "function f(a){a:for(;;)break a;return a}", id="label"
        ),
        pytest.param(
            "function f(x){try{throw 1}catch(a){var a=2;return x}}",
            "function f(b){try{throw 1}catch(a){var a=2;return b}}",
            id="pinned-catch-parameter",
        ),
        # the var binds the function's a, past both catch parameters; only the inner one, which it redeclares, is kept
        pytest.param(
            "function f(x){try{throw 1}catch(a){try{throw 2}catch(a){var a=3}}return[a,x]}",
            "function f(b){try{throw 1}catch(b){try{throw 2}catch(a){var a=3}}return[a,b]}",
            id="pinned-inner-catch-parameter",
        ),
        # a var in a catch body that names something else is an ordinary local
        pytest.param(
            "function f(){try{throw 1}catch(e){var longName=g();return[longName,e,longName]}}",
            "function f(){try{throw 1}catch(b){var a=g();return[a,b,a]}}",
            id="catch-body-var-renamed",
        ),
    ],
)
def test_rename_avoids_kept_names(source: str, expected: str) -> None:
    assert minify_js(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("try{}catch(a){var a}console.log(a)", id="top-level"),
        pytest.param("function f(){try{throw 1}catch(a){var a=2}return a}", id="initializer"),
        pytest.param("function f(){try{throw 1}catch(a){var [,a]=[1,2]}return a}", id="array-hole"),
        pytest.param("function f(){try{throw 1}catch(a){var [a=2]=[]}return a}", id="array-default"),
        pytest.param("function f(){try{throw 1}catch(a){var [...a]=[]}return a}", id="array-rest"),
        pytest.param("function f(){try{throw 1}catch(a){var {a}={a:2}}return a}", id="object-shorthand"),
        pytest.param("function f(){try{throw 1}catch(a){var {k:a}={k:2}}return a}", id="object-key"),
        pytest.param("function f(){try{throw 1}catch(a){var {...a}={}}return a}", id="object-rest"),
        pytest.param("function f(){try{throw 1}catch(a){try{throw 2}catch(b){var a=3}}return a}", id="outer-catch"),
    ],
)
def test_catch_parameter_redeclared_by_var_kept(source: str) -> None:
    assert minify_js(source) == source


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("let a=external;throw [a]", "throw[external]", id="global"),
        pytest.param("let a=g(),b=a;throw [b,a]", "let a=g();throw[a,a]", id="two-reads"),
        pytest.param("let a=g(),b=h(),c=a;throw [c]", "let a=g();throw h(),[a]", id="intervening-call"),
        pytest.param("let a=(g(),h()),b=a;throw [b]", "let a=(g(),h());throw[a]", id="sequence"),
    ],
)
def test_inline_alias_stops_at_evaluation_boundary(body: str, expected: str) -> None:
    assert minify_js(f"function f(){{{body}}}") == f"function f(){{{expected}}}"


def test_inline_alias_chain_does_not_rescan_the_next_statement() -> None:
    source = _alias_chain(5000)
    control = source.replace("throw[", "throw[x,")
    assert minify_js(source) == f"function f(a){{throw[a{',x' * 5000}]}}"
    # The old scan counted no work steps. A read before the last alias blocks inlining in the control.
    baseline = timeit(partial(minify_js, control), timer=_THREAD_TIME, number=4)
    assert timeit(partial(minify_js, source), timer=_THREAD_TIME, number=4) < 8 * baseline + 0.1


def _alias_chain(count: int) -> str:
    aliases = ",".join(f"a{index}=a{index - 1}" for index in range(1, count + 1))
    return f"function f(a0){{let {aliases};throw[a{count}{',x' * count}]}}"


def _locals(count: int) -> str:
    return ",".join(f"k{index}=h()" for index in range(count))  # the calls keep the compressor from dropping them


def _catch_var_redeclarations(count: int) -> str:
    return f"function f(){{var {_locals(count)};try{{h()}}catch(c){{var c=1{',c=2' * count}}}}}"


def test_closure_reads_do_not_rescan_large_initializers() -> None:
    source = _closure_reads(4000)
    control = source.replace("a=[", "b=g(),a=[").replace("],b=g(),", "],")
    assert minify_js(source).count("a()") == 1
    # The old scan counted no work steps. Compare CPU time on this thread with the same call moved before the array.
    baseline = timeit(partial(minify_js, control), timer=_THREAD_TIME, number=4)
    assert timeit(partial(minify_js, source), timer=_THREAD_TIME, number=4) < 8 * baseline + 0.1


def _closure_reads(count: int) -> str:
    names = [f"v{index}" for index in range(count)]
    constants = ",".join(f"{name}=1" for name in names)
    return f"function f(g){{let a=[{',' * (count * 8)}],b=g(),{constants};return ()=>[{','.join(names)}]}}"


def _arguments_reads(count: int) -> str:
    return f"function f(){{var {_locals(count)};return[{'arguments,' * count}arguments]}}"


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(_catch_var_redeclarations, id="catch-var-redeclarations"),
        pytest.param(_arguments_reads, id="arguments-reads"),
        pytest.param(_alias_chain, id="alias-chain"),
        pytest.param(_closure_reads, id="closure-reads"),
    ],
)
def test_scope_analysis_of_many_bindings_stays_linear(build: Callable[[int], str], work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(minify_js, build(n)), (1000, 4000))


def test_hoisted_names_do_not_allocate_per_scope(peak_bytes: PeakBytes) -> None:
    script = """
import sys
import tracemalloc
from turbohtml.clean import minify_js

tracemalloc.start()
assert "var [a,b,c," in minify_js(sys.argv[1])
print(tracemalloc.get_traced_memory()[1])
"""
    assert peak_bytes(script, (_nested_hoisted_names(480),)) < peak_bytes(script, (_nested_hoisted_names(120),)) * 6


def _nested_hoisted_names(count: int) -> str:
    names = ",".join(f"n{index}" for index in range(count))
    return f"function f(){{{'for(;;)' * count}var[{names}]=x}}"


def test_nested_bindings_keep_sibling_slots_reusable() -> None:
    sibling = "function g(longName){return longName}"
    assert minify_js(f"{_nested_hoisted_names(120)}{sibling}").endswith("function g(a){return a}")


def test_nested_hoisted_names_use_linear_space(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(lambda n: partial(minify_js, _nested_hoisted_names(n)), (120, 480))


def test_redeclared_parameters_do_not_repeat_declaration_scan(work_steps: WorkSteps) -> None:
    work_steps.assert_linear(
        lambda count: partial(minify_js, _redeclared_parameter_script(count, redeclare_parameters=True)), (100, 400)
    )


def _redeclared_parameter_script(count: int, *, redeclare_parameters: bool) -> str:
    alphabet = string.ascii_letters + string.digits

    def name(letter: str, index: int) -> str:
        return letter + alphabet[index // len(alphabet)] + alphabet[index % len(alphabet)]

    parameters = [name("p" if redeclare_parameters else "q", index) for index in range(count)]
    declarations = [f"{name('z', index)}=_,{name('p', index)}=g({name('z', index)})" for index in range(count)]
    chain = [f"{name('c', index + 1)}={name('c', index)}" for index in range(count * 3 - 1)]
    return (
        f"function f(g,_,{','.join(parameters)}){{var {','.join(['[]=_'] * (count * 3) + declarations)}}}"
        f"function h({name('c', 0)}){{var {','.join(chain)};return {name('c', count * 3 - 1)}}}"
    )


def test_redeclared_parameters_finish_within_cpu_budget() -> None:
    attack = _redeclared_parameter_script(1000, redeclare_parameters=True)
    control = _redeclared_parameter_script(1000, redeclare_parameters=False)
    start = time.process_time()
    actual = minify_js(attack)
    assert time.process_time() - start < 5
    assert len(attack) == len(control) == 60_043
    assert actual == minify_js(control)


@pytest.mark.skipif(_NODE is None, reason="node not available")
@pytest.mark.parametrize(
    "options", [pytest.param(JSMinify(), id="fold"), pytest.param(JSMinify(fold=False), id="no-fold")]
)
@pytest.mark.parametrize(
    "snippet",
    [
        pytest.param("var a;function f(x){a++}f();console.log(a)", id="top-level-var-written-inside"),
        pytest.param("function a(){return 1}function f(x){return x+1}console.log(f(2))", id="top-level-unreferenced"),
        pytest.param("var a=1;function f(x,y){return a+x+y}console.log(f(2,3))", id="top-level-var-read"),
        pytest.param("let a=1;{let x=g();console.log(a,x,x)}function g(){return 2}", id="top-level-block"),
        pytest.param("try{}catch(a){var a}console.log(a)", id="catch-var-top-level"),
        pytest.param(
            "function f(){var r=[];try{throw 1}catch(a){var a=2;r.push(a)}r.push(a);return r.join()}console.log(f())",
            id="catch-var-initializer",
        ),
        pytest.param(
            "function f(p){try{throw 1}catch(a){var a=2}return[a,p].join()}console.log(f(9))", id="catch-var-with-param"
        ),
        pytest.param("function f(){try{throw 1}catch(a){var [a]=[2]}return a}console.log(f())", id="catch-var-pattern"),
        pytest.param("function f(){try{throw 1}catch(e){const q=[e];return q}}console.log(f())", id="catch-const"),
    ],
)
def test_kept_names_preserve_behavior(snippet: str, options: JSMinify) -> None:
    assert _run(snippet) == _run(minify_js(snippet, options))


_BS: Final[str] = chr(0x5C)  # backslash, kept out of the literals so the \u escapes are unambiguous


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # a Unicode-escaped IdentifierName is the same binding as its plain spelling (ECMA-262 §12.7), so
        # the declaration and the use link and rename together instead of the use being dropped as free (#438)
        pytest.param(
            f"function f(){{var {_BS}u0061bc=1;return abc+abc}}",
            "function f(){return 2}",
            id="escaped-declaration-plain-use",
        ),
        pytest.param(
            f"function f(){{var abc=1;return {_BS}u0061bc+abc}}",
            "function f(){return 2}",
            id="plain-declaration-escaped-use",
        ),
        # a braced \u{...} escape in an identifier decodes to the same StringValue
        pytest.param(
            f"function f(){{var {_BS}u{{61}}bc=1;return abc+abc}}",
            "function f(){return 2}",
            id="braced-escape-declaration",
        ),
        # a local shadow of `undefined` spelled with an escape still shadows, so `undefined` is not the
        # global and must not fold to `void 0`
        pytest.param(
            f"function f(){{var {_BS}u0075ndefined=1;return undefined}}",
            "function f(){return 1}",
            id="escaped-undefined-shadow-kept",
        ),
    ],
)
def test_escaped_identifier_binds_as_stringvalue(source: str, expected: str) -> None:
    assert minify_js(source) == expected


@pytest.mark.skipif(_NODE is None, reason="node not available")
@pytest.mark.parametrize(
    "snippet",
    [
        pytest.param(
            f"(function(){{var {_BS}u0061bc=5;return abc}})()",
            id="escaped-declaration",
        ),
        pytest.param(
            f"(function(){{var abc=5;return {_BS}u0061bc}})()",
            id="escaped-use",
        ),
    ],
)
def test_escaped_identifier_preserves_behavior(snippet: str) -> None:
    assert _run(snippet) == _run(minify_js(snippet))


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("if(q)var k=q(),u=q(x)", id="if"),
        pytest.param("if(0);else var k=q(),u=q(x)", id="else"),
        pytest.param("for(var i=0;i<1;i++)var k=q(),u=q(x)", id="for"),
        pytest.param("while(i--)var k=q(),u=q(x)", id="while"),
        pytest.param("do var k=q(),u=q(x);while(i--)", id="do-while"),
        pytest.param("for(var i in {a:1})var k=q(),u=q(x)", id="for-in"),
        pytest.param("for(var i of [1])var k=q(),u=q(x)", id="for-of"),
        pytest.param("label:var k=q(),u=q(x)", id="label"),
    ],
)
@pytest.mark.skipif(_NODE is None, reason="node not available")
def test_unbraced_var_tail_preserves_call(body: str) -> None:
    snippet = (
        "var calls=[];function q(x){calls.push(x);return 2}"
        f"function f(x){{var i=1;{body};return k}}console.log(f(3),calls.length)"
    )
    assert _run(snippet) == _run(minify_js(snippet))


def test_unbraced_var_tail_keeps_split_off_call() -> None:
    assert minify_js("function f(q,x){if(q)var k=q(),u=q(x);return k+k}") == (
        "function f(a,c){if(a)var b=a(),d=a(c);return b+b}"
    )
    assert (
        minify_js(
            "function z(w){function d(){var a,b,c,d,e;n=1}let n=5;w(n,n);"
            "function l(q,h){if(q)var k=q(),u=q(h);return k+k}w(l,l)}"
        )
        == "function z(a){a(5,5);function b(a,c){if(a)var b=a(),d=a(c);return b+b}a(b,b)}"
    )
