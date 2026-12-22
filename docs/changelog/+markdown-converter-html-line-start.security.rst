:meth:`~turbohtml.Node.to_markdown` now ends an HTML block that a converter's result opens with a tag named like a
custom element, such as ``<x-card>``, or that the results of neighboring elements open together on one line, such as
``<`` and ``div x>``, so the escaped text after them no longer renders as raw HTML.
