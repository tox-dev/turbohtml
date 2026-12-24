``find_all()``, ``to_annotated_text()``, the annotation helpers, ``MicrodataItem.json()``, sanitizer policies and
unpickling no longer crash when a callback edits the container they read; a filter list holding itself raises
:exc:`RecursionError`.
