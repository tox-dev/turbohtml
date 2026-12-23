:meth:`turbohtml.query.Query.find` with ``:scope`` over nested roots runs in linear time and memory. Where ``:scope``
does not sit above the match, the per-root walks raise ``ValueError`` past the query work allowance.
