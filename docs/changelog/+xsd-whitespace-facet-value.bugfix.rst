``XMLSchema`` now refuses an ``xs:whiteSpace`` facet whose value is missing or not ``preserve``, ``replace`` or
``collapse``, and reads a value written with surrounding spaces, such as ``" collapse "``, as that rule.
