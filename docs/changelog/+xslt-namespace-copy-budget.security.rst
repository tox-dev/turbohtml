XSLT ``xsl:copy`` and ``xsl:copy-of`` no longer multiply the namespace declarations in scope without bound when copying
elements away from their parents; a transform whose copied declarations exceed 10 Mi characters plus 32 per character of
the source raises ``ValueError``.
