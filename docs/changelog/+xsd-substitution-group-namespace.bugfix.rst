``XMLSchema`` resolves a ``substitutionGroup`` QName by namespace too: a head named through a prefix bound to another
namespace, or to none, raises ``ValueError`` instead of matching a target-namespace element by local name.
