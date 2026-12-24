Wrong-typed arguments to :class:`~turbohtml.query.Query`, the :mod:`turbohtml.query` matchers,
:class:`~turbohtml.transform.Transform` and the schema classes now raise :exc:`TypeError` naming the argument instead of
:exc:`AttributeError`, a vague message or a crash.
