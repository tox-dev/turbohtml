Link extraction no longer reads a MathML ``<style>`` element as a stylesheet: ``Node.links()`` no longer reports
``url()`` targets in its text, and ``Node.resolve_links()`` and ``Node.rewrite_links()`` leave that text unchanged.
