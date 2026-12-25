:meth:`~turbohtml.Node.to_markdown` stops a converter result whose HTML block markdown-it reads as a table, a ``|`` line
over a delimiter row, from leaving a later raw HTML block open over the text after it.
