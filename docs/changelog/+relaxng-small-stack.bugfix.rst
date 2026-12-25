``RelaxNG`` and ``XMLSchema`` validation raises ``RecursionError`` instead of crashing when called with little C stack
left, such as deep inside a C recursion on a small thread stack under Python 3.13 and older.
