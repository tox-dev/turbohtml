In a :func:`~turbohtml.parse_xml` tree, XPath, XSLT and the writers no longer bind the prefix of a name like ``p:a`` or
``xlink:foo`` on an element from an HTML parse: HTML keeps the colon in the local name.
