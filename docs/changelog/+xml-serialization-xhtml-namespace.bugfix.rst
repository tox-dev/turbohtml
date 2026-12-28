XML serialization (``Html(xml=True)``, ``inner_xml``, ``Policy(xml=True)``) and ``canonicalize()`` of HTML-parsed trees
now declare ``xmlns="http://www.w3.org/1999/xhtml"`` on the first HTML elements written and on those below SVG or
MathML, which had ``xmlns=""``. ``etree.tostring`` is unchanged.
