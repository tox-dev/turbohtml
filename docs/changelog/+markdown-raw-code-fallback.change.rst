Where Markdown readers may disagree on what a converter result left open, :meth:`~turbohtml.Node.to_markdown` writes the
next code block as one-line ``<pre><code>`` HTML, which renderers that drop raw HTML do not show.
