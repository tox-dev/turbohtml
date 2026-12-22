XML Schema now resolves the ``type`` of elements and attributes, and the base type an inherited ``xs:all`` comes from,
once when it compiles a schema, so validation time no longer grows with the length of those names.
