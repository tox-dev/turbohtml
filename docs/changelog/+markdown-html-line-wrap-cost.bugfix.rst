:meth:`~turbohtml.Node.to_markdown` again wraps a line that starts with a block tag, in linear time, and without
converters puts blank lines and backslash breaks after HTML lines only where it did before.
