:meth:`~turbohtml.Node.to_markdown` flattens every block inside a converted element in link text, a heading or a table
cell as it does outside a converter, so a ``<pre>`` there becomes a code span instead of raw HTML.
