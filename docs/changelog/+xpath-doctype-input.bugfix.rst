A doctype bound to an XPath variable or returned by an extension function now raises ``ValueError``: the XPath data
model has no doctype node, and ``count()`` used to count it.
