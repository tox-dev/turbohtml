``XMLSchema`` now refuses a named ``xs:group`` that holds no ``xs:all``, ``xs:choice`` or ``xs:sequence``; it used to
compile as content that matches nothing.
