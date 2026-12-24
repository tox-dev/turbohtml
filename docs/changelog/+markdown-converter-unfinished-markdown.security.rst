:meth:`~turbohtml.Node.to_markdown` no longer lets document text finish a link, image, link reference definition, code
span or character reference that a converter result leaves open, even when a later result closes it.
