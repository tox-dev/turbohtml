XSLT output no longer holds two attributes with the same namespace and local name under different prefixes, which made
it ill-formed XML: a later copied or ``xsl:attribute`` attribute now replaces the earlier one.
