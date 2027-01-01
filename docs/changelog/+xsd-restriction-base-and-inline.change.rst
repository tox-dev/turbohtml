``XMLSchema`` now refuses a simple type's ``xs:restriction`` that has both a ``base`` attribute and an inline
``xs:simpleType``, where it ignored the inline type.
