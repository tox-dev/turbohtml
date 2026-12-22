An XSLT transform no longer leaks memory each run when an ``xsl:key`` is first built inside an XPath expression and its
``match`` or ``use`` expression allocates evaluation caches, for example by calling ``replace()``. A key built inside a
function argument also no longer resets the argument allowance of the expression that called ``key()``.
