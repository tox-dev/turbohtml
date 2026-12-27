``XMLSchema`` resolves ``ref``, ``type``, ``base``, ``itemType`` and ``memberTypes`` as QNames: a name whose prefix is
undeclared, or that resolves outside the target namespace, is a compile error instead of matching by local name.
