``XMLSchema`` raises ``ValueError`` when a complex type extends a simple type by ``xs:simpleContent`` and the simple
type's ``final`` (or the schema's ``finalDefault``) names ``extension`` or ``#all``.
