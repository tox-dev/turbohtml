:meth:`~turbohtml.Node.to_markdown` reads a NUL character in a converter result as U+FFFD, the way Markdown readers do,
so a tag left open behind one is escaped and the document text cannot finish it.
