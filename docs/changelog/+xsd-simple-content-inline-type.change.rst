``XMLSchema`` now refuses an inline ``xs:simpleType`` in an ``xs:simpleContent`` restriction that does not derive from
the base's content type, such as ``xs:string`` under ``xs:int`` content.
