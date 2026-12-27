A node-set an XPath extension function returns is now in document order and holds each node once, so ``count()`` no
longer counts a repeated node, or two members of one text run, twice.
