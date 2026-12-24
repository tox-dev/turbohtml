:meth:`~turbohtml.Node.to_markdown` escapes the ``:`` of a link reference definition a converter result leaves open, as
``\:``, and writes ``\)`` only where it would close a link a result opened, so fewer backslashes show.
