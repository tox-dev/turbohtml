:meth:`turbohtml.query.Query.find` with a selector that uses ``:scope`` now reports the matches of a root nested inside
another root: ``Query([outer, inner]).find(":scope > .x")`` used to return only the matches of ``outer``.
