XSLT leaves the doctype out of the root's children when it applies templates to them, so ``position()`` and ``last()``
no longer count it; XPath has no doctype node.
