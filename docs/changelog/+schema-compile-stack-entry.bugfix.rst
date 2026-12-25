``XMLSchema`` and ``RelaxNG`` raise :exc:`RecursionError` instead of crashing when compiled from deep C recursion on a
small thread stack under CPython 3.13 or older.
