:meth:`turbohtml.query.Query.find` with a ``:scope`` selector also returns the matches of a root nested inside another
root, as in ``Query([outer, inner]).find(":scope > .x")``.
