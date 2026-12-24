Node, annotation and sanitizer policy calls given an iterable or mapping that reports a huge length no longer raise
``MemoryError``, and unpickling rejects unknown node kinds and misplaced children instead of dropping nodes.
