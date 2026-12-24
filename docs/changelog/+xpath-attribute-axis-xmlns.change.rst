XPath ``@*`` and XSLT ``xsl:copy-of select="@*"`` on ``parse_xml`` trees no longer return ``xmlns`` declarations, as
XPath 1.0 requires; on HTML trees they skip ``xmlns`` and ``xmlns:xlink`` on SVG and MathML elements.
