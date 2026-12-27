The XSLT ``html`` output method drops an ``xmlns`` attribute copied from an HTML parse unless it lands on an HTML
element, instead of writing it onto ``svg``, ``math`` or namespaced elements, where it reads as a declaration.
