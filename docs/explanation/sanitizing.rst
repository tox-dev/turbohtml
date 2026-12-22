####################
 Layered sanitizing
####################

Sanitizing is subtractive and layered: each configurable allowlist can only *remove* more than the layer below it, and
under all of them sits a baseline no policy can reach. The order matters, so read a kept ``style`` attribute as the
worked example.

A style declaration passes through three gates in turn. The non-configurable safety baseline drops ``expression()``,
``url(javascript:...)``, ``behavior``, and ``-moz-binding``. It decodes CSS escapes before matching tokens, while text
inside strings and comments stays inert. It also drops a declaration or rule holding a legacy unicode-range token such
as ``U+26``, since browsers disagree on where that token ends. Then ``css_properties`` drops names outside the property
allowlist. A declaration that clears both reaches ``allowed_styles``, which checks its value against the patterns for
the element's tag or ``"*"``. The sanitizer scrubs a kept ``<style>`` body rule by rule with the same gates. It reads a
declaration written before a nested-rule ``{``, such as ``color:expression(...){}``, as a declaration: the baseline
checks its value and drops the whole rule when it carries ``expression()`` or ``url()``.

The layering is deliberately one-directional. ``allowed_styles`` *narrows* -- it can reject a value the earlier layers
would have kept, but it can never re-admit one they dropped. A caller who writes ``{"color": [r".*"]}`` has not opened a
hole: ``.*`` matches ``expression(alert(1))`` as a string, but the baseline already discarded that declaration two gates
earlier, so the pattern never sees it. This is why the value patterns are a *validation* step, not an *authorization*
one: they answer "is this known-good?", and the answer only ever shrinks what survives.

Keeping the dangerous-value baseline unconditional -- rather than folding it into ``css_properties`` or
``allowed_styles`` -- is what makes a permissive policy safe by construction. A caller tuning an allowlist is reasoning
about which benign values to accept; they are never one regex away from re-enabling script execution, because that
decision was taken out of the policy's hands entirely. The same shape governs the rest of the sanitizer: ``on*`` event
handlers, ``<script>``, and ``javascript:`` URLs are dropped below the allowlists, so no combination of ``tags``,
``attributes``, or ``attribute_filter`` settings can bring them back.

``attribute_filter`` and ``set_attributes`` write after the first checks over parsed attributes. The sanitizer therefore
checks each rewritten value again. This pass covers handlers, URL, ``srcset`` and meta refresh schemes, CSS, template
markers, configured value sets, media hosts, and named-property isolation. The serializer receives the checked result.
Callbacks can narrow or rewrite policy output without gaining a route around the baseline. The extra scan runs only when
a callback or matching ``set_attributes`` rule wrote a value, or a ``<meta>`` lost an attribute during the walk, because
its refresh decision reads its first ``http-equiv``. Configuring one tag does not rescan unrelated elements.

``transform_tags`` is the one step that *adds* rather than removes -- it renames an element and can inject attributes --
so its placement is what keeps the model intact. The rename runs at the very top, before the allowlist reads the tag,
and then the walk continues on the renamed element as if the author had written the target: the allowlist decides its
disposition, the unsafe-tag baseline still escapes a ``script`` or ``iframe`` target, and every injected attribute joins
the element's own to be scrubbed by the same gates below. A transform therefore chooses an element's *name* while every
gate underneath still governs its *safety*. Putting the additive step above the subtractive stack, instead of letting it
write past the allowlist, is why ``{"b": "script"}`` cannot smuggle a live ``<script>`` and an injected ``href`` cannot
carry a ``javascript:`` URL -- the transform hands its output back to the pipeline rather than around it. HTML target
and injected attribute names are ASCII-lowercased before those checks, matching browser name handling and preventing a
mixed-case policy value from bypassing a lowercase safety rule.

``isolate_named_props`` is the other rewriting step, and its design turns on a constraint the layered model does not:
turbohtml has no live DOM. DOM clobbering exploits *named access* -- an ``id`` or ``name`` whose value matches a
built-in property makes that property resolve to the attacker's element (``<input name="attributes">`` shadows
``form.attributes``, ``<img name="body">`` shadows ``document.body``). Nothing about such an attribute is malformed, so
the allowlist keeps it; only a defense aimed at the collision itself removes it. DOMPurify offers two: ``SANITIZE_DOM``
tests ``value in document`` and drops a real collision, and ``SANITIZE_NAMED_PROPS`` prefixes every ``id``/``name``
value with ``user-content-``. The first needs the running engine's property set, which only a live DOM can enumerate;
the second is a pure string transform. turbohtml sanitizes a parsed tree with no DOM to probe, so it takes the second
design: prefixing is unconditional and complete, where a static reimplementation of the ``in document`` check would be a
hand-maintained name list that silently misses whatever property a future engine adds. Applying the prefix *after*
``attribute_filter`` -- the last configurable gate -- rather than before, means no filter can hand back a clobbering
value the isolation then fails to namespace; like the dangerous-value baseline, the guarantee sits below the caller's
reach. Idempotence closes the loop: a value already carrying the prefix is left untouched, so sanitizing sanitized
output is a fixpoint rather than a growing stack of ``user-content-user-content-`` markers.

``custom_element_check`` extends the allowlist without weakening the model. An allowlist answers "is this name known
good?"; a matcher answers the same question for a family of names the caller cannot enumerate ahead of time -- their own
``x-*`` or ``my-*`` elements. It is still a membership test, only computed rather than looked up, so it can only *admit*
names, never bypass what sits below: the unsafe-tag baseline escapes a scriptable target before the matcher is ever
consulted, and ``custom_attribute_check`` widens which attribute *names* survive on a kept custom element while the
``on*``, URL-scheme, and ``style`` gates still scrub their *values*. This is a deliberate divergence from DOMPurify,
whose ``attributeNameCheck`` can readmit an ``on*`` handler if the caller's pattern matches it: turbohtml keeps the
event-handler and URL baseline unconditional, so a custom-element policy is safe by construction the same way a
``style`` policy is. Only basic custom-element names reach the matcher -- a hyphenated name clear of the reserved
``annotation-xml``/``font-face`` set -- so a matcher cannot be tricked into keeping a real foreign element by its name.

The URL gates read a value's scheme with the same WHATWG scheme reader the URL helpers use. A scheme is an ASCII letter
followed by scheme characters up to ``:``. Any other code point before the colon makes the value relative, so
``allow_relative_urls`` decides it. A relative value that spells a refused scheme once its control and non-ASCII code
points are dropped, such as ``java&#8203;script:``, is still refused.

SVG animation needs an element rule in addition to direct attribute checks. ``animate``, ``set``, ``animateMotion``,
``animateTransform``, and ``animateColor`` can assign the attribute named by ``attributeName`` at runtime. A value in
``from``, ``to``, or ``values`` can write a script URL or event handler without placing that value in a direct URL or
``on*`` attribute. The baseline blocks these animation elements under custom SVG allowlists.

The string API parses into the private tree that the native walk mutates. The internal Element entrypoint snapshots its
input under the tree's critical section, then releases the shared tree before invoking a policy callback. Callback code
may retain or mutate the original tree without racing the sanitizer's private copy.

The ``allow_html``/``allow_svg``/``allow_mathml`` profiles are the coarsest subtractive layer of all: each drops a whole
content language above the allowlist, so a namespace a policy disables is gone no matter which of its tags appear in
``tags``. They compose with the per-node namespace-reachability check rather than replacing it -- the reachability check
is a structural defense against a namespace-*confused* node the parser never produced, while the profiles are a policy
choice about which content languages an application accepts at all. Keeping the two separate means enabling MathML is a
statement about intent, not a relaxation of the mutation-XSS defense that still governs how a MathML node may be
reached.

The policy walk uses an explicit checked stack rather than C recursion. It reaches the final safety pass at all depths
that fits in memory; nesting cannot truncate the sanitized result or skip a descendant's checks. The one bound is on
disallowed elements nested in one another, each of which lifts its content a level when it is escaped or stripped: past
1,536 of them, deeper than any tree the HTML parser builds, the walk raises :exc:`RecursionError` instead of spending
time quadratic in the nesting.

The HTML output carries a guarantee beyond keeping every node safe: parsed again as the content of a ``div``, it
rebuilds the tree the policy judged, except that a browser re-creates the implied ``tbody``, ``tr``, and ``colgroup``
wrappers the policy omits (see the balancer below). HTML has no close tags in its abstract syntax, so a browser
re-running the tree-construction rules on the string can nest, drop, or move an element the walk left in place, and the
tree it then builds, not the one the walk judged, is what runs. That gap is a mutation-XSS surface: two forms the
form-element pointer collapses, a cell foster-parented out of a table, a list item a sibling auto-closes, an HTML
element re-read as MathML.

A balancer closes it. It escapes to inert text any kept element the output would not re-parse to its place, and moves
non-whitespace table text out of the table, where a browser puts it. The rules are a browser's own: implied end tags and
the list-item, option and optgroup, select, button, heading, ruby, and block auto-close; the form-element pointer; ``a``
and ``nobr`` re-entry; foster parenting, the implied ``tbody``/``tr``/``colgroup`` wrappers, and what a table or
``colgroup`` keeps, a hidden ``input`` included; the foreign-content integration points. An implied ``tbody``, ``tr``,
or ``colgroup`` the policy omits is never written, and no ``on_disallowed_tag`` mode removes content with it. A browser
re-creates that wrapper on re-parse, which can merge adjacent unwrapped row groups and move whitespace or a comment
after a cell run into the re-created row. The output stays inert and, without ``transform_tags``, idempotent, but it is
not a re-parse fixpoint.

One difference remains: whitespace-only text inside a ``form`` that sits directly in a table can re-parse one position
over, as the form's sibling. The string entry points skip the balancer for XML output, which round-trips through
:func:`turbohtml.parse_xml`. The tree entry points always balance the result because callers can serialize a returned
node as HTML regardless of the policy.

The ``xml`` flag sits outside the subtractive stack entirely: it changes how the surviving tree is *serialized*, not
what survives. The walk is identical, and the safety baseline is unchanged, so an XML-mode policy is exactly as safe as
its HTML-mode twin -- serializing more strictly cannot make a safe tree unsafe. What the XML serializer adds is
well-formedness, which HTML does not require and XML does: an empty element self-closes, text and attribute values
follow the XML escaping rules, a foreign root declares its namespace, and the two constructs HTML tolerates but XML
forbids are neutralized in the serializer, not the walk -- a comment's ``--`` and trailing ``-`` gain a space, and a
character outside XML's ``Char`` production (a C0 control, a lone surrogate) is dropped, along with an attribute whose
name is not a valid XML name. Dropping a character joins the two around it, so every check that reads a value, in either
mode, judges it both as written and without those characters and keeps it only when both forms pass: a tree sanitized
under one mode stays safe when written in the other. Because this is a property of the one serialization pass rather
than a second reparse, the sanitizer keeps its parse-once-serialize-once shape: the tree the walk cleared is emitted
directly as XML, with no round trip for a mutation-XSS vector to re-enter through. Every DOMPurify corpus vector,
serialized this way, reparses through :func:`turbohtml.parse_xml` without error.

**A tree in, a tree out.** The walk never needed a string: :func:`~turbohtml.clean.sanitize` parses one, and
:func:`~turbohtml.clean.sanitize_node` takes a parsed node instead and returns the sanitized copy as a tree, in its own
tree and with the source untouched. That is what lets sanitizing sit in a pipeline with linkifying and a minifying
serialization without a parse and a serialization between each step.

**Validated against DOMPurify.** ``tests/conformance/test_sanitizer_dompurify_conformance.py`` runs DOMPurify's own
corpus (its ``test/fixtures/expect.mjs``, ~219 XSS vectors, vendored as a pinned submodule) through the sanitizer under
every config, and diffs against a live DOMPurify Node build. The absolute result holds across the whole corpus and every
config: turbohtml's output is inert, and never keeps an executable construct DOMPurify strips. On curated inputs the two
allowlists share, ``strip_template_markers``, ``isolate_named_props``, ``custom_element_check``, and the namespace
profiles match DOMPurify's output exactly. Two divergences are on record, both cases where turbohtml is *stricter*: its
template stripper collapses only marker runs that can *open* a template evaluation, leaving a bare unmatched close
delimiter as inert text; and stripping a disallowed HTML wrapper drops a nested foreign (SVG/MathML) subtree rather than
hoisting it.
