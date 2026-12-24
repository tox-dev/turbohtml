The XPath namespace axis on ``parse_xml()`` trees returns every namespace in scope, sorted before attributes, not only
``xml``; a node-set holding over four million namespace nodes raises ``ValueError``, while ``count()`` of one holds
none.
