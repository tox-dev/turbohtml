An XSLT result whose root is a copied HTML-parsed ``html`` element now defaults to the ``xml`` output method, as XSLT
1.0 section 16 asks for a namespaced root; ``<xsl:output method="html"/>`` still writes HTML.
