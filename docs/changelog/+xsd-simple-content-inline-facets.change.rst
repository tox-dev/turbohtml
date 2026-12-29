``XMLSchema`` now checks the facets of an ``xs:simpleContent`` restriction against the inline ``xs:simpleType`` it
holds, refusing one that widens or changes a fixed facet of that type.
