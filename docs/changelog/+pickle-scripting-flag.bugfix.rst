Pickling a node keeps the scripting flag of its tree, so ``linkify_node()`` on an unpickled node from a
``scripting=True`` parse leaves ``noscript`` text unlinked. Pickles made before still load, and a pickle of a tree
without the flag keeps its old form.
