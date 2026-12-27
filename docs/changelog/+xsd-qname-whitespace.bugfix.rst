``XMLSchema`` collapses whitespace around a QName in ``ref``, ``type``, ``base``, ``substitutionGroup`` and
``itemType``, so ``type=" xs:int "`` resolves, and refuses a QName with an empty prefix such as ``":e"``.
