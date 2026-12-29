``XMLSchema`` now refuses a restriction of ``xs:anySimpleType``, which XSD 1.0 lets no atomic type name as its base,
including simple content that restricts an extension of it without an inline type.
