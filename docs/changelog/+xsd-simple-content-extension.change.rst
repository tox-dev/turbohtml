``XMLSchema`` now refuses an ``xs:simpleContent`` extension that holds a facet or an inline ``xs:simpleType``, where it
applied the facet; narrow the content in an ``xs:restriction`` instead.
