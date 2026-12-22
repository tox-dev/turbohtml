An XSLT transform no longer leaks memory on each run when an ``xsl:key`` first built inside an XPath expression
allocates evaluation caches, for example by calling ``replace()``.
