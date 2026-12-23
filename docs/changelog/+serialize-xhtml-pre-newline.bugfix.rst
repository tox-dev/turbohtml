HTML serialization of a :func:`~turbohtml.parse_xml` tree writes the extra newline a ``pre``, ``textarea`` or
``listing`` needs, so reparsing the output keeps a leading newline of its text.
