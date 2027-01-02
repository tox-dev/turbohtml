XPath over a :func:`~turbohtml.parse_xml` tree now reads the ``xmlns`` attributes of an element built with ``Element()``
or ``ElementMaker`` as declarations, as serialization does, even when no parsed element declared a namespace.
