:meth:`~turbohtml.Node.to_markdown` now ends an HTML block that a converter's result opens, such as ``<div>``, ``<p>``,
``<pre>`` or a comment, with a blank line, so the escaped text after the element no longer renders as raw HTML.
