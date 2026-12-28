XML output of an HTML tree now leaves out ``xml:`` and ``xlink:`` names the parser keeps in no namespace, such as
``<xlink:script>`` or ``xml:base`` on ``<p>``, which an XML reader read as namespaced.
