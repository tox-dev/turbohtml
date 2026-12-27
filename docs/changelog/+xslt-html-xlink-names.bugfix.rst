The XSLT ``html`` output method now writes an attribute in XLink as ``xlink:href``, not ``ns_1:href``, whatever prefix
the result binds; copied ``xlink:href`` text gives way, and an ``xlink:href`` in another namespace moves to ``ns_N``.
