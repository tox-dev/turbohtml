In a :func:`~turbohtml.parse_xml` tree, ``xmlns`` attributes of elements an HTML parse or :class:`~turbohtml.Element`
made no longer declare namespaces, so a moved ``<h:script xmlns:h="http://www.w3.org/1999/xhtml">`` no longer reads back
as a script.
