:meth:`~turbohtml.Node.to_markdown` no longer splits a paragraph, heading or link after a converter result nested in
another converted element, and keeps escaping a link destination left open past such elements.
