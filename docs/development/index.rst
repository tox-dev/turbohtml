#############
 Development
#############

turbohtml 1.0 was not written by hand. It was built over about a month of continuous background co-work with Anthropic's
Claude Opus 4.8, with some help from Fable, across close to 300 pull requests and commits and many rounds of iteration.
See :doc:`/how-this-was-built` for the full acknowledgment and the libraries and specifications turbohtml stands on.

This page covers how we build, test, and maintain turbohtml; the :doc:`performance` page collects the benchmark tables
the rest of the docs link into, and :doc:`cpyext` covers what running the C core on PyPy costs the codebase.

.. toctree::
    :hidden:

    performance
    cpyext

***************************
 AI-assisted contributions
***************************

AI-assisted contributions are welcome. Much of turbohtml itself was written with AI tools, and you are free to use them.
You are responsible for every line you submit: review it, understand it, and make sure it meets the project's standards
and passes the tests before opening a pull request. The same bar applies whether a human or a model wrote the code.

****************
 Getting set up
****************

turbohtml uses `tox <https://tox.wiki>`_ with `tox-uv <https://github.com/tox-dev/tox-uv>`_; `uv
<https://docs.astral.sh/uv/>`_ manages the interpreters, so you do not need to install Python versions yourself.

.. code-block:: console

    $ git clone https://github.com/tox-dev/turbohtml
    $ cd turbohtml
    $ git submodule update --init tests/html5lib-tests   # tokenizer and encoding conformance data
    $ uvx --with tox-uv tox r -e 3.15   # build, test, and check coverage

The ``tests/html5lib-tests`` submodule holds the tokenizer and encoding conformance data. Do not initialize every
submodule: the ``tools/bench-data`` submodules reference multi-MiB real documents (pinned upstream commits, nothing
copied into this repository) that ``tox r -e bench`` reads and nothing else; fetch them on demand with ``git submodule
update --init --depth 1 tools/bench-data/whatwg-html tools/bench-data/war-and-peace``.

``tox r -e 3.15`` builds the extension, runs the test suite, and **fails unless both Python and C coverage are 100%**
(line and branch). Other environments: ``type`` (`ty <https://github.com/astral-sh/ty>`_), ``docs`` (Sphinx), ``fix``
(`pre-commit <https://pre-commit.com>`_), ``pkg_meta`` (wheel/sdist metadata), ``bench`` (`pyperf
<https://pyperf.readthedocs.io>`_ comparison against each competitor library, each in its own isolated ``uv`` venv; see
the :doc:`performance` page), ``codspeed`` (the pytest-codspeed hot-path benchmarks behind the CI regression gate,
below), and ``regen`` (regenerate the entity, tag and phone-plan tables; ``tools/generate_phone.py`` fetches the
numbering-plan metadata and the Unicode data at their pinned tags and verifies each file's SHA-256).

Every pull request runs the ``codspeed`` benchmarks under `CodSpeed <https://codspeed.io>`_ in the ``👷 benchmark``
workflow. It counts the CPU instructions of one benchmark per operation under Valgrind and comments the per-benchmark
delta against the base branch, so a regression shows up before merge instead of in a later profiling session. The
benchmarks in ``tests/benchmarks/`` are generated from the same ``bench.core.OPERATIONS`` registry the ``pyperf`` suite
times, over the same real corpora (``tools/bench/ci.py`` pairs each operation with a lazy loader for one of them -- the
vendored html5lib-python and War-and-Peace documents, the pinned upstream stylesheet and JS library, or the bench's own
inline case), so every operation the project tracks gets a gate and adding an operation adds a benchmark. The benchmarks
run only under ``--codspeed``: the ``codspeed`` environment passes it, and locally they are opt-in (``tox r -e
codspeed`` or ``pytest tests/benchmarks --codspeed``), so the ordinary test run skips them and stays fast.

*******************************
 Before opening a pull request
*******************************

- Run ``tox r -e fix`` (formatting and linting) and ``tox r -e type``.
- Add tests for the change and keep coverage at 100%. Mark a genuinely unreachable C branch with ``GCOVR_EXCL_BR_LINE``
  and a comment explaining why it cannot run.
- Keep the C output byte for byte identical to the standard library where the two overlap.

.. _news-fragments:

News fragments
==============

Add one ``docs/changelog/+short-name.<category>.rst`` file for each user-facing change. A pull request may have several
fragments, including more than one category. Do not write the pull request number or credits in the fragment: the
release tooling links the squash merge's pull request and credits its commit authors and co-authors, and the prepare
workflow runs ``release-creator contributors`` to list first-time contributors. Numbered fragment names remain
supported.

Use ``feature`` for new behavior and Python support additions or removals, ``change`` for changes to existing behavior,
``bugfix`` for corrections, and ``doc`` for documentation users need to know about. Use ``breaking``, ``security``,
``performance``, ``deprecation``, ``removal``, or ``packaging`` when one describes the user-facing effect more
precisely. Empty categories do not appear in the release notes.

For example, ``docs/changelog/+native-parsing.bugfix.rst`` could contain:

.. code-block:: rst

    Preserve an explicitly empty HTML attribute during native parsing.

Apply ``skip news`` when a pull request changes only maintenance work. The news check runs again when the label changes.
Bot PRs get the label automatically unless they provide a fragment, and bot accounts do not appear as release-note
authors.

********************
 Conformance suites
********************

A conformance suite validates one feature against a competitor's or a standards body's **own** test suite rather than
hand-written cases: libxml2, the Unicode ``unicodetools``, the W3C ``xml-conformance-suite`` and ``qt3tests``,
``parse5``, DOMPurify, and so on. These suites live under ``tests/conformance/`` and vendor each oracle as a pinned git
submodule at ``tests/conformance/<oracle>`` (and/or drive a Node oracle in ``tools/bench/node`` -- jsdom, DOMPurify,
parse5). The convention is deliberate:

- A missing oracle **errors, never skips.** A suite whose submodule (or Node oracle) is absent must fail loudly, so a
  half-checked-out tree can never report a green run that silently validated nothing.
- They run only in the dedicated ``🔬 conformance`` CI job, which checks out every submodule recursively and installs
  the Node oracle deps before running ``tox r -e conformance``. The normal test matrix deselects ``tests/conformance``
  (``--ignore``), so it never tries an oracle suite without its oracle.
- It is a pass/fail correctness gate, **not** a coverage gate. The 100% line/branch coverage gate stays on the matrix;
  the conformance job only asserts the oracle suites pass, so it does not run under coverage.

.. code-block:: console

    $ git submodule update --init tests/conformance/parse5   # fetch one oracle
    $ tox r -e conformance                                    # run the suites against their oracles

The vendored ``html5lib-tests`` tokenizer and encoding data runs in the ordinary matrix, so it is unaffected by the
above.

The committed ``tests/conformance/data/wpt_html_tree.json`` supplies the living WPT tree-construction corpus to the
ordinary parser, serializer, and PGO suites as well as the dedicated conformance job. Refresh it every three months and
before releases or after WHATWG parsing changes. Check out the desired WPT revision before running the command that
updates the pin and prints the tree and parse-error results:

::

    python tools/generate_wpt_tree_corpus.py /path/to/wpt tests/conformance/data/wpt_html_tree.json

The pin at ``4830edb`` contains 1920 cases. Four fixtures require the `script processing model
<https://html.spec.whatwg.org/multipage/scripting.html#script-processing-model>`_ and therefore a JavaScript runtime;
the parser denominator is 1916. TurboHTML matches all 1916 applicable fixture trees. Each JavaScript exclusion and each
error adjustment for a processing instruction carries its specification and fixture links in the committed JSON. The
exact comparison covers the 283 document cases that publish ``#new-errors`` data because the public fragment API does
not expose parse errors.

*********
 Fuzzing
*********

Every untrusted-input entry point has an AddressSanitizer + UndefinedBehaviorSanitizer harness under ``tools/fuzz/``.
Two mechanisms share one driver (``tools/fuzz/fuzz.py``):

- **Standalone C harnesses** for the surfaces whose core decouples from CPython: the IDNA ``ToASCII`` engine
  (``idna_harness.c``, compiled with ``TH_IDNA_STANDALONE``), the phone-number recognizer (``phone_harness.c``, which
  reads text through a callback), the JS minifier (``js_minify_harness.c``, compiled with ``JM_STANDALONE``) and the CSS
  minifier (``css_harness.c``, compiled with ``CSS_MINIFY_STANDALONE``). The four link against the system allocator with
  no interpreter, so a coverage-guided ``libFuzzer`` run (``-fsanitize=fuzzer``) or an ``AFL++`` target drives them
  directly.
- **An in-process driver** (``tools/fuzz/_targets.py``) for the surfaces that reach the live tree -- ``parse``,
  ``serialize`` (and the parse-serialize round trip), ``sanitize``, the URL parser, and the HTML and CSS minifiers. It
  runs against an extension built with the sanitizers and calls the public API, so a C fault aborts the interpreter with
  a stack trace and the harness survives internal C refactors.

The ``fuzz-smoke`` environment replays every past find in ``tests/fuzz_regressions/`` through every harness, then a
benign seed corpus (``tools/fuzz/corpus/``) once per target. No harness drives Markdown, XML or canonical (C14N) output,
so the replay does not reach those writers; the fixed-input allocation-failure tests below are their only fuzz-build
check. The ``🧪 check`` workflow runs it on every pull request and ``main`` push, and a failure blocks the merge. The
separate daily ``🧪 fuzz`` workflow runs it before the ``fuzz`` environment adds a mutation loop and escalating-depth
structural probes for a per-target budget.

.. code-block:: console

    $ tox r -e fuzz-smoke            # past finds and benign corpus, no crash expected
    $ tox r -e fuzz -- --minutes 5   # the deep run: mutation + structural probes per target

Both environments build the fuzz-only mode (``meson setup -Dfuzzing=true``, which defines
``FUZZING_BUILD_MODE_UNSAFE_FOR_PRODUCTION``). It poisons the gaps between arena allocations and the parked node
wrappers, cuts recursion caps to a tenth and starts arrays at one or two slots, so short inputs reach the limit and
realloc paths. Before any target runs, ``fuzz.py`` commits seven memory errors in child processes and stops unless
AddressSanitizer reports each one, then checks that an injected PyMem allocation failure raises ``MemoryError``. Never
ship this build. The ``preprocess-identity`` environment checks that its branches leave the production preprocessing
byte-identical, and the ``scalar`` environment runs the suite with ``-Dforce_scalar=true``, which swaps the SSE2 and
NEON scan loops for the portable SWAR ones.

The fuzz environments compile the extension with ``-DTH_OPERATION_LIMIT=100000``. XPath evaluation, XSLT stylesheet
compilation and XSLT application then count their steps and raise ``ValueError`` past the limit, so a known super-linear
input fails fast instead of timing out and hiding the next find. Release builds omit the XPath counter. They enforce the
XSLT operation limit set by the caller, which defaults to 100 million. ``fuzz-smoke`` runs
``tests/_html/fuzz/test_self_test.py`` with the ``fuzz_build`` marker to check that the limit stops those inputs, and
that a public call raises ``MemoryError`` whichever of its allocations the ``-Dfuzzing=true`` hook fails.

AddressSanitizer misses reads of uninitialized memory, so the ``msan`` environment rebuilds the four standalone
harnesses with ``-fsanitize=memory`` and replays the same seeds on Linux. It skips the in-process driver:
MemorySanitizer needs every byte instrumented, and a stock CPython is not. The ``tsan`` environment runs the
free-threaded tests inside a digest-pinned ThreadSanitizer CPython image, including the ``dom-lifecycle`` seeds run in
parallel threads and compared with their serial run.

.. code-block:: console

    $ tox r -e msan   # Linux: the standalone harnesses under MemorySanitizer

``fuzz-alloc`` (``fuzz.py --mode alloc``) replays the phone, parse, serialize, roundtrip, url, idna and minify_css seeds
once per PyMem allocation. Each input starts with a big-endian 32-bit ``failure_pos`` header, the field libxml2's
fuzzers read with ``xmlFuzzReadInt(4)``, and the hook fails that allocation. Position 0 counts a seed's N allocations,
and positions 1 to N then fail one each. The run requires ``MemoryError`` exactly when the injected failure fires, so a
``SystemError``, a returned result or a sanitizer report counts as a finding. The scheduled ``🧪 fuzz`` workflow runs it
and encrypts what it finds.

.. code-block:: console

    $ tox r -e fuzz-alloc

The in-process driver runs each input under pymalloc and again under ``PYTHONMALLOC=malloc``, because AddressSanitizer
cannot see an over-read that stays inside a pymalloc pool. The deep run splits ``--minutes`` between the two passes.
Both environments pin ``PYTHONHASHSEED=0``. ``--rng-seed`` (default ``$FUZZ_RNG_SEED``, else 0) fixes the mutation
sequence. The scheduled run draws a random seed and keeps it out of the log, since the seed regenerates every crasher.

``fuzz.py`` stores a crashing input as ``.fuzz-crashes/crash-<sha256>``, with its seed and mutation index in
``crash-<sha256>.replay``, and logs only the SHA-256, length and harness, because anyone can read the CI logs of a
public repository. A deep run writes sanitizer reports to ``crash-sanitizer.<pid>`` beside them for the same reason.
Once the fix lands, copy the input into ``tests/fuzz_regressions/`` with the issue number in its name, and every later
run replays it first.

The scheduled run uploads crashers only when the ``FUZZ_AGE_RECIPIENT`` repository variable holds an `age
<https://github.com/FiloSottile/age>`_ public key, and it encrypts each one to that key first. Without the variable it
uploads nothing. A maintainer sets the variable once and keeps the identity file private:

.. code-block:: console

    $ age-keygen -o fuzz-crashes.key   # prints "Public key: age1..."
    $ gh variable set FUZZ_AGE_RECIPIENT --body age1...

To read the crashers of a failed run, download its ``fuzz-crashes`` artifact and decrypt each file:

.. code-block:: console

    $ gh run download <run-id> --name fuzz-crashes
    $ age --decrypt --identity fuzz-crashes.key --output crash-<sha256> crash-<sha256>.age

A sanitizer bug usually returns unsafe or altered markup without crashing, so ``fuzz-oracle`` (``fuzz.py --mode
oracle``) checks ``turbohtml.clean.sanitize`` against code it does not share. The output must re-parse in
html5lib-python into the tree the sanitizer judged, obey the random ``Policy`` it ran under, and keep or drop each URL
the way the WHATWG URL parser reads its scheme. An implied ``tbody``, ``tr`` or ``colgroup`` the policy omits is left
out of the tree comparison, because the output never writes its start tag and a browser re-creates it on re-parse.
``--minutes 0`` replays only the seed corpora. The run writes findings to a JSON report and logs only their hashes.

.. code-block:: console

    $ tox r -e fuzz-oracle -- --minutes 0   # the seed pass
    $ tox r -e fuzz-oracle -- --minutes 10  # adds generated markup and URL obfuscations

Printers and minifiers fail the same way, so ``fuzz-round-trip`` (``tools/fuzz/round_trip_oracles.py``) checks that
printed HTML, XML, CSS, JS, style declarations and Markdown parse back to what they came from and print unchanged. It
also checks that ``minify_js`` keeps every free identifier and static string, as acorn and eslint-scope read them, and
that ``minify_css`` keeps each element's computed style and selector matches. The XPath and CSS entry points must agree,
and source spans must slice their tags. Each oracle has negative controls that must fire and a floor on how much it
compared. The JS oracle needs ``npm ci`` in ``tools/bench/node`` first; the scheduled workflow runs it daily.

.. code-block:: console

    $ npm ci --prefix tools/bench/node
    $ tox r -e fuzz-round-trip -- --minutes 0   # the seed pass
    $ tox r -e fuzz-round-trip -- --minutes 10  # adds generated inputs

The ``dom-lifecycle`` oracle runs byte programs over typed registers of nodes, walkers, parsers and observers. Filters,
observers, rewrite, SAX and tokenizer handlers, and argument conversions run nested programs that edit the tree or
reenter the same parser. After every step the ``_tree_verify`` hook checks links, wrapper slots, NodeIterator pointers
and version stamps in C, and each program must replay identically.

``fuzz-release-diff`` feeds the same generated inputs to HEAD and the latest PyPI wheel, each in its own interpreter,
and stores every operation whose result moved. Every fix since the release shows up too, so it is a triage aid before a
release or after a refactor, not a CI gate. ``--errors`` sets how two failures compare: ``message``, ``type`` (the
default) or ``any``.

.. code-block:: console

    $ tox r -e fuzz-release-diff -- --minutes 5
    $ tox r -e fuzz-release-diff -- --minutes 5 --errors any

A quadratic only shows on long inputs, so ``fuzz-amplify`` (``tools/fuzz/amplify.py``) grows a repeated shape from 1 KiB
through three doublings and fails when thread CPU time grows 2.5 times or more at every doubling, or when the output
passes its per-target ``k * len(input) + c`` bound. The daily fuzz run re-scores
``tools/fuzz/amplify_regressions.json``; add a row there once a super-linear input is fixed. It also searches shapes
built from literals in the C sources.

.. code-block:: console

    $ tox r -e fuzz-amplify                        # re-score the regression list
    $ tox r -e fuzz-amplify -- search --minutes 5  # shapes drawn from the C literals

`ClusterFuzzLite <https://google.github.io/clusterfuzzlite/>`_ keeps a corpus across runs. ``.clusterfuzzlite/`` holds
the ``project.yaml``, ``Dockerfile`` and ``build.sh``. An OSS-Fuzz project reuses ``project.yaml`` and ``build.sh``; its
``Dockerfile`` clones the repository where this one copies the checkout. ``build.sh`` builds the fuzz-only mode and
packages each Atheris target in the registry (``tools/fuzz/atheris_targets.py``) as its own fuzzer, plus the native
IDNA, phone and JS minifier harnesses. The daily ClusterFuzzLite run in this repository fuzzes for 3,600 s per
sanitizer, prunes the corpus and measures coverage, then fails when a target's callback or a Python-implemented export
it owns executes no line (``tox r -e fuzz-reachability``).

``tools/fuzz/cflite.py`` drives the ClusterFuzzLite images and writes their logs, crashes and corpus to files under its
workspace instead of the console. The scheduled workflow commits those files to the private repository named by the
``CFLITE_STORAGE_REPO`` variable, written with the ``CFLITE_STORAGE_TOKEN`` secret, because the branch holds raw crash
inputs and full fuzz logs. The jobs use the ``cflite-storage`` environment, which allows only ``main``. The workflow
uploads SARIF to Code Scanning and reports the address, undefined, prune and coverage jobs on ``main``. The ``🧪 fuzz``
workflow runs separately each day, with a longer run on Mondays. Start ClusterFuzzLite manually from this repository's
``main`` branch.

Add a target by registering a ``bytes``-taking callable in ``_TARGETS`` (in-process) and dropping a representative
benign seed under ``tools/fuzz/corpus/<target>/``; add a standalone harness by mirroring ``idna_harness.c`` for any C
unit that compiles free of the CPython boundary. macOS ships no ``libFuzzer`` runtime with Apple Clang, so the
coverage-guided mode needs an LLVM Clang (``brew install llvm``); the corpus-replay and mutation modes run under Apple
Clang.

****************
 Project layout
****************

.. code-block:: text

    src/turbohtml/
        __init__.py          # public API re-export, typed
        _html.pyi            # type stub for the C extension
        py.typed             # PEP 561 marker
        extract/             # readability, dates, feed, links, structured data, url helpers
        query/               # Query wrapper, selector match, xpath
        clean/               # allowlist sanitizer, URL and email autolinker
        _internal/           # helpers shared by more than one subsystem: render, minify, selectors, locations
        migration/           # drop-in shims: bleach, markupsafe, stdlib
        _c/                  # C sources, compiled into one turbohtml._html module
            core/            # module entry point (module.c), shared headers
            tokenizer/       # WHATWG tokenizer and Token/Tokenizer bindings
            dom/             # tree builder and the node object model
            serialize/       # HTML, minify, markdown, text, escape/unescape
            query/           # xpath/, find/ selection engines
            encoding/        # charset prescan and detection
            clean/           # sanitize, linkify
            extract/         # readability, structured data, dates, tables, links, feed, annotation
            css/             # minify/, select/ (selectors + css_to_xpath), cssom/
            js/              # JS minifier: lexer, parser, fold, mangle, printer
            data/            # generated tables (do not edit)
    tools/generate_*.py      # regenerate the data/ tables
    tests/                   # pytest suite, mirroring src/turbohtml/_c/

The C sources under ``_c/`` compile into one ``turbohtml._html`` extension, split by subsystem; the package root
re-exports the public names and the Python modules add the higher-level APIs. Users never import ``_html`` directly, and
``_html.pyi`` is its type stub.

Each ``_c/`` subdirectory owns one subsystem:

.. list-table::
    :header-rows: 1
    :widths: 18 82

    - - Directory
      - Responsibility
    - - ``core/``
      - Module entry point (``module.c``), shared declarations and SWAR helpers (``common.h``), ``ascii.h``.
    - - ``tokenizer/``
      - The WHATWG tokenizer state machine and its ``Token``/``Tokenizer`` bindings; character references.
    - - ``dom/``
      - The tree builder (``tree.c``) and the node object model split by PyType (``node``, ``element``, ``leaf``,
        ``document``, ``formatters``).
    - - ``serialize/``
      - Output modes over a built tree: html5lib ``#document``, minify, markdown, layout text; plus escape/unescape and
        the markupsafe surface.
    - - ``query/``
      - The selection engines, one per subdirectory: ``xpath/`` (XPath 1.0 + EXSLT), ``find/`` (``find``/``find_all``);
        CSS selectors live in ``css/select/``.
    - - ``encoding/``
      - Charset prescan and content-based encoding detection.
    - - ``clean/``
      - Transforms that rewrite a finished tree in place: ``sanitize``, ``linkify``.
    - - ``extract/``
      - Pull structured content out of a finished tree: ``readability``, ``structured_data``, ``dates``, ``tables``,
        ``links``, ``feed``, ``annotation``.
    - - ``css/``
      - The CSS engines, one per subdirectory: ``minify/`` (the CSS minifier behind ``convert``), ``select/`` (the
        selector matcher and the ``css_to_xpath`` translation), ``cssom/`` (the cascade and ``getComputedStyle``).
    - - ``js/``
      - The JS minifier behind ``convert``/``clean.minify_js``: a standalone lex-parse-transform-print engine
        (``lexer``, ``parser``, ``ast``, ``fold``, ``mangle``, ``printer``) decoupled from CPython via ``jstypes.h``.
    - - ``data/``
      - Generated static tables (tag and attribute atoms, HTML entities, TLDs). Regenerate with ``tools/generate_*.py``.

Input bytes pass through ``encoding/`` (when detection is requested), then ``tokenizer/`` turns them into tokens, and
``dom/tree.c`` builds the node tree with the WHATWG insertion-mode algorithm. From a built tree you query it
(``query/``), serialize it (``serialize/``), clean it (``clean/``), or extract from it (``extract/``). The Python node
types in ``dom/`` wrap the C tree and expose all of this to users.

.. _architecture-decisions:

************************
 Architecture decisions
************************

**A C extension, built with meson-python.** Escaping and unescaping are hot paths, so the core is C. `meson-python
<https://mesonbuild.com/meson-python/>`_ is the build backend because `hatchling <https://hatch.pypa.io>`_ (used by our
pure-Python projects) does not compile C; meson-python builds C extensions and supports coverage instrumentation.

**Profile-guided optimization on the Linux wheels.** ``tools/pgo_build.py`` builds the manylinux and musllinux extension
twice: instrumented, then against a profile that ``tools/pgo_train.py`` collects by driving the hot operations over the
real corpora. It reaches the parser hot path no other build flag speeds up. The ``codspeed`` gate builds the same way,
so it measures the win the wheels ship; the macOS and Windows wheels and the coverage, sanitizer, and dev builds stay
un-profiled, so those gates are untouched.

**No stable ABI (abi3).** The fast paths require buffer macros outside the :ref:`Limited API <python:stable>`:
``PyUnicode_KIND``, ``PyUnicode_DATA``, ``PyUnicode_READ``, ``PyUnicode_WRITE`` and ``PyUnicode_New`` (see the
`PyUnicode C API <https://docs.python.org/3/c-api/unicode.html>`_ and :PEP:`393`). The `Limited API
<https://docs.python.org/3/c-api/stable.html>`_ exposes per-code-point calls (``PyUnicode_ReadChar`` /
``PyUnicode_WriteChar``) and nothing more, with no access to the underlying buffer, which would remove the SWAR scan
that justifies the package. We ship one wheel per interpreter and let `cibuildwheel <https://cibuildwheel.pypa.io>`_
build the matrix.

**No pure-Python fallback.** :PEP:`399` scopes its pure-Python fallback requirement to standard-library modules. As a
third-party package distributing per-interpreter wheels, turbohtml ships the compiled implementation and nothing else.

**SIMD / SWAR for escape.** Most strings need no escaping, so ``escape`` classifies one-byte strings sixteen bytes at a
time: on NEON a single low-nibble table lookup plus one comparison matches all five specials at once (each has a unique
low nibble, the PSHUFB trick used by pulldown-cmark), on x86-64 SSE2 compares per special, and on other targets a SWAR
word applies the `bit-twiddling "has-zero" trick <https://graphics.stanford.edu/~seander/bithacks.html#ZeroInWord>`_.
The sizing pass accumulates the growth of all matches without branches, and the writing pass copies clean stretches in
bulk, limiting rewrites to the positions a match bitmask singles out. One SWAR pass over a 64-bit word probes UCS-2 /
UCS-4 strings (see :PEP:`393` for the representations) for all five special characters.

**Free-threading ready.** The module has no mutable state (immutable ``str`` inputs, read-only tables), so it declares
``Py_MOD_GIL_NOT_USED`` and per-interpreter GIL support on interpreters that support them. See the `free-threading
extension guide <https://docs.python.org/3/howto/free-threading-extensions.html>`_.

**Exact standard-library parity.** turbohtml reproduces :func:`python:html.escape` and :func:`python:html.unescape` byte
for byte, including ``&#x27;`` for the single quote and the full HTML5 character-reference rules. The suite fuzzes the C
output against the standard library.

**Generated entity tables.** ``tools/generate_html_entities.py`` produces ``_c/data/html_entities.h``. The named
references come from :data:`python:html.entities.html5` (which mirrors the `WHATWG named character references
<https://html.spec.whatwg.org/multipage/named-characters.html>`_); the numeric-charref correction tables derive from the
`WHATWG specification <https://html.spec.whatwg.org/multipage/parsing.html#numeric-character-reference-end-state>`_, not
private standard-library internals, so the C tables never drift from the source of truth.

**Includes are subsystem-qualified.** With ``-I src/turbohtml/_c``, a file includes ``"tokenizer/statemachine.h"``, not
a bare basename, so the path names the subsystem that owns the header.

**Hot paths inline across the subsystem split.** Helpers shared by several translation units in one subsystem (the node
traversal helpers in ``dom/nodes.h``, the serialize primitives in ``serialize/internal.h``) are ``static inline`` in a
shared header, so each unit inlines its own copy; the serialize and tree-builder modes share buffer and tree internals
the same way.

**Generated tables have one owner.** The ``data/`` headers come from ``tools/generate_*.py``; edit the generator, not
the output, and they stay out of formatting and clang-tidy. The network-sourced tables carry a pin so a rebuild stays
deterministic and auditable, and each pin has a SHA-256 companion so a poisoned or silently rewritten source cannot slip
a bad table past a ``.c`` review, the class the xz-utils backdoor used. ``generate_psl.py`` fetches the Public Suffix
List at the ``PSL_COMMIT`` it names rather than off ``main`` and checks the file against ``PSL_SHA256``;
``generate_tlds.py`` refuses to regenerate unless IANA still serves the ``IANA_VERSION`` it expects and the download
matches ``IANA_SHA256``; ``generate_idna.py`` pins ``UNICODE_VERSION`` and a SHA-256 for each UTS #46 and Unicode
Character Database file it downloads. Bump the version or commit and its checksum together, review the table diff, and
let the header banner record the exact commit or version. The `security policy
<https://github.com/tox-dev/turbohtml/blob/main/.github/SECURITY.md>`_ places this in the wider threat model.

Run ``tox r -e 3.11,3.15`` before requesting review. Link an upstream issue beside any temporary interpreter override,
and keep the pull request in draft until CI passes.

**Coverage gates on two toolchains.** Both the gcc (Linux) and llvm-cov (macOS, Windows) gates require full line and
branch coverage; an exclusion needs a written reason that testing it is impossible.

**Tree mutations take a per-tree critical section.** A mutation locks the shared handle for the tree it touches; the
lock is a no-op on the GIL build, and the free-threading matrix and ThreadSanitizer guard it.

******************
 Maintainer tasks
******************

Regenerate the entity tables (after a CPython update changes :mod:`python:html.entities`):

.. code-block:: console

    $ tox r -e regen

Run the full check matrix on your machine (per-interpreter, 3.11–3.15 plus free-threading):

.. code-block:: console

    $ tox r            # all environments
    $ tox r -e 3.13    # a single interpreter

Two gates enforce coverage: Python via `covdefaults <https://github.com/asottile/covdefaults>`_ (100%), and C via `gcovr
<https://gcovr.com>`_ with ``--fail-under-line 100 --fail-under-branch 100`` on an instrumented `meson coverage build
<https://mesonbuild.com/Unit-tests.html#coverage>`_ (``-Db_coverage=true -Db_ndebug=true``). The only excluded branches
are allocation-failure guards that a test cannot trigger; each carries a `gcovr exclusion marker
<https://gcovr.com/en/stable/guide/exclusion-markers.html>`_ and a comment explaining why.

Adding a C feature:

1. Add the source under the owning subsystem (``src/turbohtml/_c/<subsystem>/``) and declare it in that subsystem's
   header.
2. List the source in ``meson.build`` and wire the binding in ``_c/core/module.c`` (or the owning PyType).
3. Add tests under the mirroring ``tests/`` path and keep coverage at 100%; mark any unreachable branch with
   ``GCOVR_EXCL_BR_LINE`` plus a reason.

***********
 Releasing
***********

The ``🚀 Release`` GitHub Actions workflow cuts a release: it builds the sdist and the full wheel matrix with
`cibuildwheel <https://cibuildwheel.pypa.io>`_ and publishes to PyPI via `trusted publishing
<https://docs.pypi.org/trusted-publishers/>`_, so it stores no API token. The Linux wheels build profile-guided (see the
architecture decision above), so that job checks out the training submodules the ``before-build`` hook reads.
