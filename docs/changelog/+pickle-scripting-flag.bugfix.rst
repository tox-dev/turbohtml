Pickled nodes keep their tree's scripting flag, so ``linkify_node()`` on an unpickled node from a ``scripting=True``
parse leaves ``noscript`` text unlinked; older pickles still load.
