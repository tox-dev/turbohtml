XML Schema elements of type ``xs:anyType``, or of a type extending it without particles, accept any content and
attributes; a ``base`` naming an unknown ``xs:`` type now raises ``ValueError`` when the schema compiles.
