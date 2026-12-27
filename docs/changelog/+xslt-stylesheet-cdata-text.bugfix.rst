XSLT writes a stylesheet CDATA section inside ``xsl:text`` instead of dropping it, and strips whitespace in stylesheet
text only when the adjacent CDATA sections hold whitespace too, as one text node.
