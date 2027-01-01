In a :func:`~turbohtml.parse_xml` tree, ``xmlns`` attributes of elements an HTML parse made no longer declare
namespaces, so a moved ``<h:script xmlns:h="http://www.w3.org/1999/xhtml">`` no longer reads back as a script. Built
elements still declare.
