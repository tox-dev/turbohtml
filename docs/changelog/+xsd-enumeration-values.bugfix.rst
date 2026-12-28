``XMLSchema`` now refuses an ``enumeration`` value that is no value of the base type, the base's own facets included,
such as ``x`` on ``xs:int`` or a value outside the base's enumeration.
