``XMLSchema`` raises ``ValueError`` for an ``xs:complexContent`` with no ``xs:extension`` or ``xs:restriction`` child,
which the schema for schemas forbids, instead of compiling it as empty content.
