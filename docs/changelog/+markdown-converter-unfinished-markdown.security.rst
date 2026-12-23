:meth:`~turbohtml.Node.to_markdown` no longer lets document text finish a link, image, code span or character
reference that a converter result leaves open, so the text can no longer supply a live link target.
