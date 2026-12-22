XSLT ``xsl:number`` no longer re-evaluates a ``count`` or ``from`` pattern that calls ``key()``, ``generate-id()``,
``format-number()``, ``system-property()``, ``function-available()`` or ``element-available()`` for every numbered node,
which let a small document stall a transform.
