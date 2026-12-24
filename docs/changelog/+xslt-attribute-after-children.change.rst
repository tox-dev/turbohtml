An XSLT attribute added to a result element that already has children raises ``ValueError``, as libxslt does, instead of
being set on the element.
