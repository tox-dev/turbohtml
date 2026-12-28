#######
 Clean
#######

.. module:: turbohtml.clean

Clean untrusted or raw HTML: sanitize it against an allowlist and rewrite bare URLs into links. Sanitizing is a
successor to ``bleach.clean`` -- build a :class:`Policy` (or take a preset), then sanitize; a non-overridable baseline
removes scripting elements, event-handler attributes, and ``javascript:`` URLs regardless of the policy. Linkifying is a
successor to `bleach.linkify <https://github.com/mozilla/bleach>`_ -- it finds URLs, email addresses and phone numbers
and wraps them in ``<a>`` links, HTML-aware so it does not link inside an existing ``<a>``, a raw-text element, or a
caller's ``skip_tags``.

.. autofunction:: sanitize

:func:`sanitize_report` sanitizes and also returns what the policy dropped, one :class:`Removed` record per removed
element or stripped attribute, the way DOMPurify populates ``DOMPurify.removed``.

.. autofunction:: sanitize_report

:func:`sanitize_node` and :func:`sanitize_report_node` take an already parsed node and hand back the sanitized copy as a
tree, so a pipeline of transforms parses once and serializes once; :func:`sanitize` and :func:`sanitize_report` accept a
node too when a string is wanted at the end.

The sanitizer can escape a chain of nested tags around plain text in linear time. When the policy keeps an element,
unwrapping its ancestors can require a fresh check at each level. A tree with more than 1,536 nested disallowed elements
raises :exc:`RecursionError`. The HTML parser caps its own trees below that limit. Only a :func:`turbohtml.parse_xml` or
hand-built tree can reach it. Elements the policy keeps or removes with their content do not count.

.. autofunction:: sanitize_node

.. autofunction:: sanitize_report_node

.. autoclass:: Removed

.. autoclass:: Sanitizer
    :members: sanitize, sanitize_report, sanitize_node, sanitize_report_node

.. autoclass:: Policy
    :members: strict, basic, relaxed

``Policy.css_properties`` allowlists style property *names*; ``Policy.allowed_styles`` narrows further by *value*, the
way sanitize-html's ``allowedStyles`` does. Key it ``{tag: {property: [pattern, ...]}}`` (``"*"`` matches every tag); a
``style`` declaration survives only when its property is listed for the element's tag or ``"*"`` and its value matches
one of the patterns via an unanchored :func:`re.search`.

``allowed_styles`` runs on top of ``css_properties`` and the dangerous-value baseline, so the property has to be in
``css_properties`` as well. The baseline drops ``expression()`` and disallowed-scheme ``url()`` values even when a
pattern admits them, including function names and URL schemes written with CSS escapes. It also rejects ``behavior`` and
``-moz-binding`` even if ``css_properties`` lists them. Strings and comments are inert content.

The scrubber splits declarations where a browser does. Outside a string a backslash escapes the next character, and an
unquoted ``url(...)`` runs to its first unescaped ``)`` with no comments or strings inside. A newline ends a string and
drops the declaration holding it.

.. testcode::

    from turbohtml.clean import sanitize, Policy

    policy = Policy(
        tags=frozenset({"p"}),
        attributes={"p": frozenset({"style"})},
        css_properties=frozenset({"color"}),
        allowed_styles={"*": {"color": [r"^#[0-9a-f]{3,6}$"]}},
    )
    print(sanitize('<p style="color: #0a0; color: red">ok</p>', policy))

.. testoutput::

    <p style="color: #0a0">ok</p>

``Policy.attribute_filter`` replacements and ``Policy.set_attributes`` additions pass through the mandatory safety
checks before serialization. These checks remove event handlers, disallowed URL, ``srcset`` and meta refresh schemes,
unsafe CSS, media hosts outside ``media_hosts`` (matched against the host a browser resolves, where a backslash ends the
authority of a special scheme), and values outside ``attribute_values``. Template stripping and named-property isolation
run on the final values. The sanitizer ASCII-lowercases HTML names created by these rules before the checks.

``Policy.transform_tags`` renames elements during the same walk, sanitize-html's ``transformTags``. Key it by source
tag: map to a bare string to rename, or to a :class:`Transform` to rename and add attributes. The rename runs *before*
the allowlist, so the renamed element is re-checked from scratch -- a transform decides an element's name but never its
safety. Mapping a tag to ``script`` still drops it. The sanitizer scrubs added attributes like source attributes, so the
policy must allowlist them. Browsers treat HTML transform targets and injected attribute names as ASCII
case-insensitive, and the sanitizer follows that rule.

Every name the sanitizer writes from the policy -- a ``set_attributes`` or :class:`Transform` attribute name and a
``transform_tags`` target tag -- must be one :class:`~turbohtml.Element` accepts, and a target tag must start with an
ASCII letter. Building the :class:`Sanitizer` raises :exc:`ValueError` otherwise, because the output would reparse such
a name as other names (``x onclick`` as an ``onclick`` handler) or as text.

.. testcode::

    from turbohtml.clean import sanitize, Policy, Transform

    policy = Policy(
        tags=frozenset({"strong", "div"}),
        attributes={"div": frozenset({"class"})},
        transform_tags={"b": "strong", "center": Transform("div", {"class": "center"})},
    )
    print(sanitize("<b>bold</b> and <center>middle</center>", policy))

.. testoutput::

    <strong>bold</strong> and <div class="center">middle</div>

``Policy.isolate_named_props`` prefixes every kept ``id`` and ``name`` value with ``user-content-``, DOMPurify's
``SANITIZE_NAMED_PROPS``. It stops DOM clobbering -- an ``id`` or ``name`` whose value matches a built-in ``document``
or form property shadows that property through named access -- by moving the value out of the property namespace. An
already-prefixed value is left alone, so re-sanitizing is a fixpoint. The isolation is applied after
``attribute_filter``, so the value a filter returns is the one that gets namespaced:

.. testcode::

    from turbohtml.clean import sanitize, Policy

    policy = Policy(
        tags=frozenset({"input"}),
        attributes={"input": frozenset({"name"})},
        isolate_named_props=True,
    )
    print(sanitize('<input name="attributes">', policy))

.. testoutput::

    <input name="user-content-attributes">

``Policy.custom_element_check`` keeps an unlisted hyphenated custom element when its matcher admits the tag name,
DOMPurify's ``CUSTOM_ELEMENT_HANDLING.tagNameCheck``; ``custom_attribute_check`` does the same for that element's
attributes (``attributeNameCheck``), and ``allow_customized_builtins`` keeps an ``is`` attribute naming a custom
element. The safety baseline still runs on whatever the matcher keeps, so an ``on*`` handler is dropped even here:

.. testcode::

    from turbohtml.clean import sanitize, Policy

    policy = Policy(
        tags=frozenset({"p"}),
        custom_element_check=lambda tag: tag.startswith("x-"),
        custom_attribute_check=lambda _tag, name: name.startswith("data-"),
    )
    print(sanitize('<p><x-card data-id="7" onclick="x">c</x-card></p>', policy))

.. testoutput::

    <p><x-card data-id="7">c</x-card></p>

``Policy.allow_html``, ``Policy.allow_svg``, and ``Policy.allow_mathml`` gate each namespace independently, DOMPurify's
``USE_PROFILES``. All default on; turning one off drops that whole namespace even when its tags are allowlisted, so a
policy can keep SVG but not MathML. The baseline blocks SVG animation elements under an SVG policy because they can
assign event handlers or script URLs at runtime.

.. testcode::

    policy = Policy(tags=frozenset({"svg", "circle", "math", "mi"}), allow_svg=False)
    print(sanitize("<svg><circle></circle></svg><math><mi>x</mi></math>", policy))

.. testoutput::

    &lt;svg&gt;&lt;circle&gt;&lt;/circle&gt;&lt;/svg&gt;<math><mi>x</mi></math>

``Policy.xml`` serializes the cleaned tree as well-formed XML/XHTML rather than HTML. The walk is unchanged, so the
policy is exactly as safe; the difference is output syntax -- an empty element self-closes, values follow the XML
escaping rules, each root declares its namespace (XHTML for an HTML element), and any comment, control character, or
attribute name XML cannot hold is neutralized -- so the result reparses through :func:`turbohtml.parse_xml`. Use it to
feed an XHTML dialect that rejects HTML's bare ``<br>``:

.. testcode::

    policy = Policy(tags=frozenset({"p", "br"}), xml=True)
    print(sanitize("<p>one<br>two</p>", policy))

.. testoutput::

    <p xmlns="http://www.w3.org/1999/xhtml">one<br/>two</p>

A :func:`turbohtml.parse_xml` tree keeps names in source case, while the HTML parser that reads the output lowercases
them. The safety baseline, ``add_link_rel`` and the per-name policy maps (``set_attributes``, ``attribute_values``,
``allowed_styles``, ``media_hosts``) therefore match names in any ASCII case, and an attribute the sanitizer writes
replaces one spelled in another case.

.. autoclass:: Transform

.. autoclass:: OnDisallowed
    :members:

The sanitizer ships bleach's default allowlists as module constants, so a :class:`Policy` can extend a known baseline
instead of enumerating a safe set from scratch.

.. autodata:: DEFAULT_TAGS
    :no-value:

    The tags the default policy keeps: ``a``, ``abbr``, ``acronym``, ``b``, ``blockquote``, ``code``, ``em``, ``i``,
    ``li``, ``ol``, ``strong``, ``ul``.

.. autodata:: DEFAULT_ATTRIBUTES
    :no-value:

    The attributes the default policy keeps, keyed by tag: ``href`` and ``title`` on ``a``, and ``title`` on ``abbr``
    and ``acronym``.

.. autodata:: DEFAULT_SCHEMES
    :no-value:

    The URL schemes the default policy allows in an ``href`` or ``src``: ``http``, ``https``, ``mailto``.

.. autodata:: DEFAULT_CSS_PROPERTIES
    :no-value:

    The CSS properties the default policy keeps when scrubbing a ``style`` attribute: the CSS 2.1 safe set plus the SVG
    paint properties.

**********************
 Tree transformations
**********************

Use these operations when a later traversal needs to see cleaned text. They mutate the DOM, so callers can read
normalized fragments through ``inner_xml`` without serializing and parsing again.

See :doc:`/tutorials/cleaning` for a worked example, :doc:`/how-to/transforming-trees` for custom steps, and
:doc:`/explanation/tree-transformations` for the ownership model.

.. autofunction:: collapse_whitespace_node

ASCII space, tab, LF, FF, and CR runs become one space. Leading and trailing runs retain one space; NBSP and other
Unicode spaces remain unchanged. Adjacent text nodes share collapse state, while element boundaries and comments reset
it. Empty text nodes remain. Use :meth:`~turbohtml.Element.normalize` to merge adjacent text nodes or remove empty ones.
Unchanged text retains its source representation, so a no-op collapse preserves lossless source spelling and avoids a
text-sized allocation.

The operation preserves ``pre``, ``textarea``, ``listing``, ``title``, and raw-text contexts such as ``script`` and
``style``. It checks ancestor context for subtree calls, skips foreign subtrees, and visits template content. It does
not enter attached shadow trees. XML-mode trees raise ``ValueError``. CSS whitespace rules, including inline styles, are
outside this policy; use a custom transformation when those rules govern the content.

.. autofunction:: strip_comments_node

Remove descendant comments without changing tags, attributes, or text. This works on HTML and XML trees and includes
template content. The context root remains, even when it is a comment. References to removed comments stay valid and
observe detached nodes. Attached shadow trees remain outside the traversal.

.. autofunction:: transform_node

Pass synchronous callables in execution order. Each receives the current root. Returning a ``Node`` selects the root for
the next stage; returning ``None`` keeps it, supporting existing mutators. Other result types raise ``TypeError``. A
call with no stages returns its input. Functions, bound methods, and callable objects need no registration.

.. testcode::

    from typing import Final

    from turbohtml import Element, parse_fragment
    from turbohtml.clean import collapse_whitespace_node, sanitize_node, transform_node

    original: Final[Element] = parse_fragment("<b>  one  </b><!--note-->")
    print(transform_node(original, sanitize_node, collapse_whitespace_node).inner_xml)
    print(original.inner_html)

.. testoutput::

    <b xmlns="http://www.w3.org/1999/xhtml"> one </b>
    <b>  one  </b><!--note-->

``sanitize_node`` returns a copy. ``linkify_node``, ``collapse_whitespace_node``, and ``strip_comments_node`` mutate and
return the same root. Composition does not copy or detach results. Keep the returned root when a stage may replace it.
Custom stages can use existing traversal objects or materialized query results for application-specific edits.

Exceptions stop composition and propagate to the caller; earlier mutations remain. Native operations lock their own
tree. Composition holds no lock across callbacks and provides no transaction across stages. Callers sharing a tree must
coordinate access when a sequence needs isolation. Later stages can change an earlier sanitizer's result.

************
 Linkifying
************

A :class:`Linkify` configuration object carries the knobs: a callback receives each generated :class:`LinkCandidate` and
returns it to keep the link or ``None`` to leave the text bare, ``process_existing`` runs the callbacks over ``<a>``
tags already in the input (a callback reads ``LinkCandidate.existing`` to tell the two apart), ``extra_tlds`` extends
bare-domain detection beyond the built-in IANA table, ``schemes`` sets which explicit-scheme URLs autolink (defaulting
to the built-in ``http``/``https``/``ftp`` set, so a typo scheme or a ``javascript://`` payload stays plain text), and
``phones`` turns on phone-number detection with ``tel:`` hrefs.

A link keeps the parentheses, brackets and braces that balance inside its path, query and fragment, nested at most 32
deep. A link whose brackets nest more than 32 deep ends where an unclosed bracket would end it: at its last balanced
character.

.. autofunction:: linkify

:func:`linkify_node` takes an already parsed node and links its text runs in place, so a pipeline of transforms parses
once and serializes once; :func:`linkify` accepts a node too when a string is wanted at the end.

.. autofunction:: linkify_node

.. autoclass:: Linkify
    :members:

.. autoclass:: Linker
    :members: linkify, linkify_node

.. autoclass:: LinkCandidate

.. autofunction:: nofollow

.. autofunction:: target_blank

.. autodata:: Callback
    :no-value:

    The type of a linkify callback: a callable that takes one :class:`LinkCandidate` and returns it to keep the link or
    ``None`` to leave the text bare. :func:`nofollow` and :func:`target_blank` are built-in examples.

.. autodata:: DEFAULT_CALLBACKS
    :no-value:

    The callbacks :func:`linkify` applies when the caller passes none: ``(nofollow,)``, so bare-URL links get
    ``rel="nofollow"`` unless you opt out.

To only *locate* links in plain text rather than rewrite HTML, use :class:`LinkDetector`. It returns a :class:`LinkSpan`
for each match and accepts custom ``tlds`` and scheme-less ``schemes``.

.. autoclass:: LinkDetector
    :members: find, has_link

.. autoclass:: LinkSpan
    :members:

Phone numbers link when either entry point receives a :class:`PhoneNumbers` setting; each detected number is a
:class:`PhoneNumber` on ``LinkCandidate.phone`` and ``LinkSpan.phone``.

.. autoclass:: PhoneNumbers
    :members:

.. autoclass:: PhoneNumber
    :members:

.. autoclass:: PhoneFormat
    :members:
    :undoc-members:

.. autoclass:: PhoneGrouping
    :members:
    :undoc-members:

.. autoclass:: PhoneType
    :members:
    :undoc-members:

.. autodata:: DEFAULT_PHONE_LABELS
    :no-value:

    The default words of ``PhoneNumbers.ignore_numbers_after``; a digit run right after one of them (``Order 12345``,
    ``ISBN 9780306406157``) is an identifier.

***********
 Minifying
***********

:func:`minify` shrinks an HTML document in one call -- it parses the input and serializes it through the round-trip-safe
:class:`~turbohtml.Minify` layout, so the output reparses to the same tree and minifying is idempotent
(``minify(minify(x)) == minify(x)``). It replaces ``minify-html`` and ``htmlmin``. The four transforms (fold
insignificant whitespace, omit optional tags, unquote attributes, strip comments) default on; pass a
:class:`~turbohtml.Minify` to turn any off.

The output also reparses to the source's tree with scripting on, where a browser reads ``<noscript>`` content as raw
text. :func:`minify` copies that content from the source. From a ``<noscript>`` whose content parses differently with
scripting on, the rest of the source is copied unminified; when the markup before it cannot be minified without changing
how that ``<noscript>`` parses, the whole document comes back unchanged.

.. autofunction:: minify

The HTML minify layout emits ``<style>`` bodies verbatim; to also minify embedded CSS, run :func:`minify_css` (below)
over a ``<style>`` body yourself, which is what ``minify-html``'s ``minify_css`` did inline. Passing a :class:`JSMinify`
as ``Minify(minify_js=...)`` rewrites inline ``<script>`` content, covering ``minify-html``'s ``minify_js``. The doctype
normalizes to ``<!doctype html>`` (``minify-html``'s ``minify_doctype`` is implicit). The minifier preserves HTML
processing instructions; remove :class:`~turbohtml.ProcessingInstruction` nodes before serialization when translating
``remove_processing_instructions``.

*****************
 JS minification
*****************

:func:`minify_js` minifies a JavaScript string on its own. It always folds whitespace, comments, and number literals; a
frozen :class:`JSMinify` toggles the optional ``mangle`` (rename local bindings) and ``fold`` (constant-fold and
eliminate dead code) passes. The same :class:`JSMinify` passed as ``Minify(minify_js=...)`` rewrites inline ``<script>``
content during HTML minification, and emits a script verbatim when its minified text would hold ``</script``,
``</noscript`` or ``<!--`` in any letter case.

:func:`minify_js` writes a ``<`` that folding would join into either sequence as ``\x3c`` and keeps a space between
``<`` and a following ``/``. It passes a ``</script`` or ``<!--`` already in the source through, so its output is not
safe to paste into a ``<script>`` element; minify inline scripts through ``Minify(minify_js=...)`` instead.

A script may nest 1,000 levels deep. On a thread whose C stack holds fewer, such as the 512 KiB secondary threads of
macOS, the limit is what the stack left below the call holds, so a deeper script raises :exc:`ValueError` instead of
overflowing the stack.

.. autofunction:: minify_js

.. autoclass:: JSMinify
    :members:

******************
 CSS minification
******************

Minify CSS the value-safe way: every transform produces output that parses to the same cascade. :func:`minify_css` takes
a whole stylesheet; :func:`minify_css_inline` takes a bare declaration list, the value of an HTML ``style`` attribute.
Both are value-safe at any baseline; the optional :class:`CSSMinify` ``baseline`` year only bounds how new the output
*syntax* may be.

A minified ``<style>`` body ends where its source ended. A ``<`` keeps a space before a following ``/``, and a
stylesheet whose minified form would spell a ``</style`` comes back unchanged, whether or not its source spells one.
``Minify(minify_css=...)`` also writes a ``<style>`` verbatim when its minified text would hold ``</noscript``, which
ends an enclosing ``<noscript>`` in a browser that runs scripts.

The minifier descends at most 100 levels: the style sheet is the first, and each ``{}`` block, function call nested in
another function's arguments, and parenthesis inside ``calc()`` adds one. Past that depth it drops the over-nested block
and copies an over-nested function or ``calc()`` argument through unchanged, so hostile CSS cannot exhaust the C stack.

.. autofunction:: minify_css

.. autofunction:: minify_css_inline

.. autoclass:: CSSMinify

Transformations
===============

Every transformation below preserves the computed value: the output parses to the same cascade as the input on any
conformant browser. Each links to the specification that establishes the equivalence.

Numbers and dimensions
----------------------

- Drop a leading ``+``, redundant leading and trailing zeros, and switch to ``e``-notation when it is shorter (`Syntax 3
  §4.3.3 <https://www.w3.org/TR/css-syntax-3/#consume-a-number>`__, `Values 4 §6.1
  <https://www.w3.org/TR/css-values-4/#numbers>`__). ``a{width:+0.50px}`` → ``a{width:.5px}``, ``a{margin:100000px}`` →
  ``a{margin:1e5px}``.
- Lower-case a known unit and drop the unit on a zero ``<length>`` (``0px`` → ``0``); angle, time, frequency and other
  dimensions keep their unit, since a bare ``0`` is a ``<length>`` only (`Values 4 §5.2
  <https://www.w3.org/TR/css-values-4/#lengths>`__). ``a{margin:0PX}`` → ``a{margin:0}``, while
  ``a{transform:rotate(0deg)}`` is unchanged.
- Fold a ``calc()`` of constant, like-united operands with exact rational arithmetic; a non-combinable or
  non-terminating result is kept verbatim, and ``+``/``-`` without surrounding whitespace is left untouched (`Values 4
  §10 <https://www.w3.org/TR/css-values-4/#calc-func>`__). ``a{width:calc(1px + 2px)}`` → ``a{width:3px}``.
- Write a whole millisecond count as seconds when that is shorter, since ``1s`` is exactly ``1000ms`` (`Values 4 §7.3
  <https://www.w3.org/TR/css-values-4/#time>`__). ``a{transition:all 200ms}`` → ``a{transition:all .2s}``; a fractional
  count such as ``1.5ms`` keeps its unit, as converting it would round twice.
- Write a ``transform`` 3D function that fixes two axes as its single-axis form (`Transforms 2 §13
  <https://www.w3.org/TR/css-transforms-2/#transform-functions>`__): ``translate3d(0,0,z)`` → ``translateZ(z)``,
  ``scale3d(1,1,z)`` → ``scaleZ(z)``, and ``rotate3d(1,0,0,a)`` → ``rotateX(a)`` (likewise ``rotateY``/``rotateZ``). The
  2D forms are left alone, since swapping a 3D function for one changes whether the box gets a 3D transform.

Colors
------

- Swap a named color and its hex for whichever is shorter, and shorten ``#rrggbb`` → ``#rgb`` and ``#rrggbbaa`` →
  ``#rgba`` (`Color 4 §5.2 <https://www.w3.org/TR/css-color-4/#hex-notation>`__, `§6.1
  <https://www.w3.org/TR/css-color-4/#named-colors>`__). ``a{color:#ffffff}`` → ``a{color:#fff}``, ``a{color:#000080}``
  → ``a{color:navy}``.
- Fold an opaque ``rgb()``/``hsl()`` to hex only when every channel lands on an exact 8-bit value; a fractional channel
  is kept functional, since rounding it changes the color (`Color 4 §15
  <https://www.w3.org/TR/css-color-4/#rgb-functions>`__). ``a{color:rgb(255,0,0)}`` → ``a{color:red}``.
- Collapse ``transparent`` and ``rgba(0,0,0,0)`` to ``#0000``, drop an alpha of ``1``, and use the shorter ``rgb()``/
  ``hsl()`` alias of ``rgba()``/``hsla()`` (`Color 4 §4 <https://www.w3.org/TR/css-color-4/#color-syntax>`__).
  ``a{color:transparent}`` → ``a{color:#0000}``, ``a{color:rgba(1,2,3,.5)}`` → ``a{color:rgb(1,2,3,.5)}``.

Shorthands
----------

- Collapse a 1–4 value box shorthand when mirrored edges are equal, and merge the four physical longhands back into the
  shorthand (`Box 3 §6–7 <https://www.w3.org/TR/css-box-3/#margins>`__, `Cascade 5 §2.2
  <https://www.w3.org/TR/css-cascade-5/#shorthand>`__). ``a{margin:1px 1px 1px 1px}`` → ``a{margin:1px}``.
- Collapse the ``background``, ``background-position``, ``background-repeat`` (`Backgrounds 3 §3
  <https://www.w3.org/TR/css-backgrounds-3/#backgrounds>`__), ``flex`` (`Flexbox 1 §7.1.1
  <https://www.w3.org/TR/css-flexbox-1/#flex-property>`__) and ``font`` (`Fonts 4 §2.7
  <https://www.w3.org/TR/css-fonts-4/#font-prop>`__) shorthands to their shortest equivalent form. ``a{font:bold 12px
  x}`` → ``a{font:700 12px x}``. A position offset of ``50%`` with a ``0`` or ``100%`` beside it becomes the ``top`` or
  ``bottom`` keyword that centers the other axis: ``a{background-position:center bottom}`` →
  ``a{background-position:bottom}``.
- Write a one- or two-value ``transform-origin`` or ``perspective-origin`` as ``background-position`` offsets, which its
  keywords compute to, and drop a zero z offset from ``transform-origin`` (`Transforms 2 §6
  <https://www.w3.org/TR/css-transforms-2/#transform-origin-property>`__). ``a{transform-origin:center bottom 0}`` →
  ``a{transform-origin:bottom}``. A three-value form with a nonzero z offset stays as written.
- Drop ``ease``, the initial timing function, from a ``transition`` layer that names its property first (`Transitions 1
  §2.5 <https://www.w3.org/TR/css-transitions-1/#transition-shorthand-property>`__): ``a{transition:opacity .6s ease}``
  → ``a{transition:opacity .6s}``. A layer that leads with ``ease`` keeps it, since a browser reads a leading identifier
  as the transitioned property, and ``animation`` keeps its ``ease``, which could become the animation name.
- Drop the initial ``outside`` and ``disc`` from ``list-style`` (`Lists 3 §3.1
  <https://www.w3.org/TR/css-lists-3/#list-style-property>`__): ``a{list-style:disc outside}`` → ``a{list-style:disc}``,
  ``a{list-style:url(a) outside disc}`` → ``a{list-style:url(a)}``. A list type may be any counter style name, so
  ``outside`` stays beside ``inside`` or another ``outside``, and ``disc`` stays beside any component that could name
  the type in its place, ``none`` included.
- Merge ``flex-direction`` + ``flex-wrap`` into ``flex-flow``, and each Box Alignment axis pair into its ``place-``
  shorthand -- ``align-content`` + ``justify-content`` into ``place-content``, ``align-items`` + ``justify-items`` into
  ``place-items``, and ``align-self`` + ``justify-self`` into ``place-self`` (`Box Alignment 3
  <https://www.w3.org/TR/css-align-3/#place-content>`__). ``a{align-items:center;justify-items:center}`` →
  ``a{place-items:center}``.
- Merge the four ``border-*-radius`` corners into ``border-radius`` (`Backgrounds 3 §6
  <https://www.w3.org/TR/css-backgrounds-3/#border-radius>`__) and ``outline-width`` + ``outline-style`` +
  ``outline-color`` into ``outline`` (`UI 4 §3.1 <https://www.w3.org/TR/css-ui-4/#outline>`__); each resets only its own
  longhands, and the corner merge stands down for an elliptical corner or a logical sibling. ``a{outline-width:1px;
  outline-style:solid;outline-color:red}`` → ``a{outline:1px solid red}``.

Structure and selectors
-----------------------

- Collapse insignificant whitespace and strip comments, keeping every ``/*! … */`` bang comment (`Syntax 3 §3.3
  <https://www.w3.org/TR/css-syntax-3/#input-preprocessing>`__). ``/*c*/a{color:red}`` → ``a{color:red}``, while ``/*!
  keep */a{color:red}`` → ``/*!keep*/a{color:red}``. A bang comment inside a style rule or an at-rule prelude is written
  after that rule, so ``a{color:red/*! k */;margin:0}`` → ``a{color:red;margin:0}/*! k */``. A comment takes no part in
  the cascade, so one between two rules that merge is written after the merged rule: ``a{color:red}/*! k */a{margin:0}``
  → ``a{color:red;margin:0}/*! k */``.
- Drop a declaration an identically-keyed later one overrides, remove an empty rule or an empty ``@media``/
  ``@supports``/``@container`` (an empty ``@layer`` or ``@keyframes`` is kept, since either is observable), merge two
  rules with the same selector or an identical body -- even across intervening rules, as long as each sets none of the
  moved properties so the cascade cannot change -- and fuse consecutive ``@media`` blocks that share a prelude (`Cascade
  5 §6.4.4 <https://www.w3.org/TR/css-cascade-5/#cascade-order>`__). ``a{}b{c:d}`` → ``b{c:d}``, ``@media print{}`` is
  dropped, and ``a{color:red}b{margin:0}a{font-size:2px}`` → ``a{color:red;font-size:2px}b{margin:0}``. A repeat merges
  only with a target at most 256 rules back and at most 64 times its own length, and a selector repeated past that gap
  or after a longer rule stays a separate rule. The bounds keep the pass linear, where folding an unbounded run costs
  O(rules²) time and memory. ``@media`` blocks fuse only when at most seven blocks enclose them; a deeper block stays
  separate from its same-query siblings.
- Drop an ``@media`` or ``@supports`` block that an identical block later in the same list repeats: the later copy
  reapplies every declaration under the same condition after it, so the earlier one never wins (`Cascade 5 §6.4.4
  <https://www.w3.org/TR/css-cascade-5/#cascade-order>`__). ``@media print{a{b:c}}d{e:f}@media print{a{b:c}}`` →
  ``d{e:f}@media print{a{b:c}}``. A copy holding a bang comment, an ``@layer`` or an ``@font-face`` stays.
- Lower-case type selectors, trim combinator whitespace, drop a redundant universal ``*`` before a subclass, write the
  four legacy pseudo-elements with one colon (``::before`` → ``:before``; a run of three or more colons stays as
  written), and unquote an attribute value that is a valid identifier (`Selectors 4 §5–6
  <https://www.w3.org/TR/selectors-4/#attribute-selectors>`__, `Pseudo-Elements 4 §8
  <https://www.w3.org/TR/css-pseudo-4/#css2-compat>`__); a custom-property name keeps its case (`Variables 1 §2
  <https://www.w3.org/TR/css-variables-1/#defining-variables>`__).
- Keep a custom-property value byte-exact past edge trimming: §2 defines the value as the literal token stream,
  ``var()`` splices it verbatim, and ``getComputedStyle().getPropertyValue()`` reads it back as written, so collapsing
  its internal whitespace -- which the other PyPI minifiers do for a few hundred bytes on custom-property-heavy CSS --
  is observable and never applied. ``A{X:1}`` → ``a{x:1}``, ``[a="Foo"]{x:1}`` → ``[a=Foo]{x:1}``.
- Rewrite a ``@keyframes`` ``from`` selector to ``0%`` (`Animations 1
  <https://www.w3.org/TR/css-animations-1/#keyframes>`__), and drop the space before ``and``/``or`` after a ``)`` in a
  media query (`Media Queries 4 <https://www.w3.org/TR/mediaqueries-4/#mq-syntax>`__). ``@keyframes k{from{opacity:0}}``
  → ``@keyframes k{0%{opacity:0}}``.

Baseline
--------

Every transform above is value-safe and, by default, applies to every stylesheet -- its output syntax has been
interoperable for years. A few emit a shorthand whose interop is more recent, so they are gated on the
:class:`CSSMinify` ``baseline`` year and stay off unless you target that year or later. Each row lists the year a
transform's output syntax reached `Baseline <https://web.dev/baseline>`__; a transform tagged year ``Y`` runs when
``baseline >= Y``.

.. list-table::
    :header-rows: 1
    :widths: 18 82

    - - Baseline year
      - Transforms enabled
    - - any (``None``, default)
      - Every transform in the sections above: numbers, colors, box/flex/``place-`` shorthands, structure, selectors.
    - - ``2021``
      - Merge ``top``/``right``/``bottom``/``left`` into ``inset``, merge the two ``overflow`` longhands into
        ``overflow``, merge ``row-gap`` + ``column-gap`` into the flex ``gap``, and merge each logical inline/block pair
        into its shorthand -- ``margin-inline``, ``margin-block``, ``padding-inline``, ``padding-block``,
        ``inset-inline``, ``inset-block`` (`Logical Properties 1 <https://www.w3.org/TR/css-logical-1/>`__); a logical
        merge stands down when the physical longhand it aliases is in the rule. At ``baseline=2021``,
        ``a{top:0;right:0;bottom:0;left:0}`` → ``a{inset:0}`` and ``a{margin-inline-start:1px;margin-inline-end:2px}`` →
        ``a{margin-inline:1px 2px}``.

turbohtml.migration.bleach
==========================

.. module:: turbohtml.migration.bleach

A drop-in for ``bleach.clean`` for projects migrating off bleach. It translates bleach's arguments onto a
:class:`~turbohtml.clean.Policy`; the safety baseline still applies, so an ``attributes`` callable cannot re-admit an
event handler or a ``javascript:`` URL.

.. autofunction:: clean

.. autofunction:: attribute_policy
