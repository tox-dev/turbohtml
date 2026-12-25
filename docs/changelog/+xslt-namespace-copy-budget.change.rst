XSLT ``xsl:copy`` and ``xsl:copy-of`` raise ``ValueError`` once copied namespace declarations exceed 10 Mi characters
plus 32 per source character, instead of multiplying without bound.
