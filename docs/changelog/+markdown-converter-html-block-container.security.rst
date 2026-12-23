:meth:`~turbohtml.Node.to_markdown` ends an HTML block that a converter's result opens inside a quote or list item, so
the document text after it stays escaped, and no longer crashes on some results that leave tags open.
