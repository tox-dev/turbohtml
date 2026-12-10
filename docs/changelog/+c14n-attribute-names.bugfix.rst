``canonicalize()`` now omits attributes whose names XML cannot represent, such as ``1`` or ``xlink:a:b``. This also
applies to ``xml:`` attributes inherited when canonicalizing a subtree.
