:meth:`~turbohtml.Node.to_markdown` escapes the ``<`` of a converter result that ends inside an inline tag, comment or
autolink, so the document text written after it can no longer finish it as live HTML.
