:meth:`turbohtml.query.Query.find` over many roots raises the memo allowance error only where a root's own ``select()``
would, and stops at the first such root.
