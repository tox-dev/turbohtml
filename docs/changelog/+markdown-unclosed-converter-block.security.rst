:meth:`~turbohtml.Node.to_markdown` now closes an HTML block that a converter's result leaves open, such as ``<!--``
without ``-->`` or ``<script>`` without ``</script>``, by writing the missing end on its own line, so the escaped text
after the element no longer renders as raw HTML.
