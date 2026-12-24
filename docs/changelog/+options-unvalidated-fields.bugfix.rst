Option fields of the wrong type that skipped validation through pickle or ``object.__setattr__``, ``Linker`` attributes
and ``MicrodataItem`` properties now raise ``TypeError`` instead of crashing, and ``Canonical`` rejects an unknown
``version``.
