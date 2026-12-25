:meth:`turbohtml.query.Query.find` over many roots of one document shares sibling-combinator walks across roots for
selectors without ``:scope``, instead of repeating them per root.
