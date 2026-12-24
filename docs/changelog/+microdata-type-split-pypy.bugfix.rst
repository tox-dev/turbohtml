On PyPy, ``MicrodataItem.json()`` now splits a ``str`` subclass ``type`` with ``str.split`` rather than the subclass override, as on CPython.
