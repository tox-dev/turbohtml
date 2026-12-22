XSLT now raises ``ValueError`` when ``xsl:sort`` keys and ``xsl:key`` values together hold more text than the source
document plus about ten million characters, instead of exhausting memory when many rows sort or index on the same long
text.
