``XMLSchema`` now refuses a facet whose ``fixed`` attribute is not an ``xs:boolean``, such as ``fixed="yes"``, as it
already does for ``abstract``, ``nillable`` and ``mixed``.
