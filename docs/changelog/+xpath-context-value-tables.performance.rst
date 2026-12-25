XPath keeps the value of a predicate subexpression per context node, position and size, so predicates that nest
``count()``, ``sum()`` or string functions over ``position()`` and ``last()`` no longer grow a power per level.
