:meth:`~turbohtml.Node.to_markdown` closes an HTML block that a converter's result leaves open, such as ``<!--`` without
``-->``, so the escaped text after it no longer renders as raw HTML.
