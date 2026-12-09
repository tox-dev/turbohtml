``Html(xml=True)`` output and ``canonicalize()`` now declare the ``xlink`` prefix on an element whose own tag uses it,
such as ``<xlink:m>`` inside ``<svg>`` or ``<math>``, so ``parse_xml`` reads the output back. Exclusive
``canonicalize()`` with ``xlink`` in ``inclusive_ns_prefixes`` no longer declares the prefix again below an apex that
already renders it.
