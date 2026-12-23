:meth:`~turbohtml.Node.to_markdown` reads a converter result's lines as Markdown blocks when it looks for tags left
open, so a heading, quote, list item or table cell can no longer hide one from the escape.
