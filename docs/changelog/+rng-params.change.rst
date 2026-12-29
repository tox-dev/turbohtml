``RelaxNG`` now raises ``ValueError`` when a ``data`` pattern has a ``param`` its datatype does not take, or a ``param``
value the facet does not allow, such as ``length`` on ``xsd:integer``.
