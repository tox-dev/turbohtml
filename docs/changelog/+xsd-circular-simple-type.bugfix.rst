``XMLSchema`` raises ``ValueError`` for simple types whose restrictions lead back to themselves, which XSD 1.0 forbids,
instead of compiling them as restrictions of ``xs:anySimpleType``.
