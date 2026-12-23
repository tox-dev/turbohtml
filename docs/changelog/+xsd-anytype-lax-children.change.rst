XSD validation now assesses ``xs:anyType`` content, untyped elements and ``processContents="lax"`` wildcards laxly: a
child or attribute with a global declaration must match it, so documents that passed may now fail.
