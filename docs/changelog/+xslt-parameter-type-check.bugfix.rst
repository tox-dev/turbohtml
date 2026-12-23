Passing an XSLT parameter that is not a ``str`` to :class:`~turbohtml.transform.Transform` or
:func:`~turbohtml.transform.transform` now raises :exc:`TypeError` instead of crashing the interpreter, raising
:exc:`MemoryError` or silently binding an empty value.
