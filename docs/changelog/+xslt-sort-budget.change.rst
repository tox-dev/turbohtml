XSLT raises ``ValueError`` when ``xsl:sort`` keys and ``xsl:key`` values together exceed the source document's text by
about ten million characters, instead of exhausting memory.
