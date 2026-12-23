:meth:`~turbohtml.Node.to_markdown` keeps a raw inline tag such as ``<strong>`` from opening an HTML block when a
converter result's line ending leaves it alone on its line, so the escaped text after it stays text.
