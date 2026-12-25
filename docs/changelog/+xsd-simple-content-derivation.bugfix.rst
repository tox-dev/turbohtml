``XMLSchema`` raises ``ValueError`` for an ``xs:simpleContent`` with no ``xs:extension`` or ``xs:restriction`` child,
which the schema for schemas forbids, instead of compiling it as content of any text.
