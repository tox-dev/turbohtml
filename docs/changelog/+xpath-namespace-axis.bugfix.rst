The XPath namespace axis on ``parse_xml()`` trees returns every namespace in scope, sorted before attributes, not only
``xml``; a step selecting over four million namespace nodes raises ``ValueError``.
