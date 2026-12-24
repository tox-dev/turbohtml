Wrong-typed option fields, even ones set through pickle or ``object.__setattr__``, and a str given for ``Detection`` or
``UrlCleaning`` name lists now raise ``TypeError`` instead of crashing or filtering by character; ``Canonical`` rejects
an unknown ``version``.
