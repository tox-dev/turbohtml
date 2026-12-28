XML output of an HTML tree no longer writes its ``xmlns:p`` attributes as namespace declarations, which let ``<h:script
xmlns:h="http://www.w3.org/1999/xhtml">`` read back as a script element; such prefixed names are now left out.
