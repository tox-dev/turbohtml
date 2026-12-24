XSLT now raises ``ValueError``, as libxslt does, when a namespace node would add a declaration to an element that
already has children; it used to declare it, which could move those children to another namespace.
