:meth:`~turbohtml.Node.to_markdown` no longer writes a code block's text as raw HTML when a converter wraps the
``<pre>`` inside link text, a heading or a table cell; the code now becomes a code span there, as it does without a
converter.
