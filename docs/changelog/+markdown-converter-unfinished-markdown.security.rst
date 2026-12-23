:meth:`~turbohtml.Node.to_markdown` no longer lets document text finish a link, image, code span or character reference
that a converter result leaves open, nor a later result close such a link around that text.
