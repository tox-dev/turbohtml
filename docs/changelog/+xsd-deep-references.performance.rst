``XMLSchema`` resolves each ``memberTypes`` and ``itemType`` name once while it reads the schema, so a deeply nested
schema with many unions or lists no longer compiles in time that grows with depth times count.
