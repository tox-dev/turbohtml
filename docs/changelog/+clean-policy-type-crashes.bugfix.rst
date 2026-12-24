A ``Policy`` mapping field holding a wrong-typed key, value or ``items()`` pair now raises :exc:`TypeError` when the
sanitizer is built, instead of crashing or writing a bytes value as text.
