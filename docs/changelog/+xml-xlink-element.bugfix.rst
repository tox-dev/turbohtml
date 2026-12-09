``Html(xml=True)`` output now declares the ``xlink`` prefix on an element whose own tag uses it, such as ``<xlink:m>``
inside ``<svg>`` or ``<math>``, so ``parse_xml`` reads the output back.
