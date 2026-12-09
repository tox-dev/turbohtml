Exclusive canonicalization now places the default namespace declaration on the first unprefixed element that needs it.
For example, in an SVG ``foreignObject`` containing ``<xlink:m><p>``, the ``<p>`` receives ``xmlns=""``.
