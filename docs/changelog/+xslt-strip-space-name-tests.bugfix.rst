XSLT ``xsl:strip-space`` and ``xsl:preserve-space`` match element names by expanded name, as patterns do: ``h:div``
names HTML ``div``, ``b:p`` matches ``<a:p>`` when both prefixes bind one URI, and ``p`` skips default-namespace
elements.
