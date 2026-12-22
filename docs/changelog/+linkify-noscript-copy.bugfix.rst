``copy.copy`` and ``copy.deepcopy`` keep a node's tree scripting flag, so ``linkify()`` on a copy from a
``scripting=True`` parse leaves ``noscript`` text unlinked.
