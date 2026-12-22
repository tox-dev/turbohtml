Copying a node with ``copy.copy`` or ``copy.deepcopy`` keeps the scripting flag of its tree, so ``linkify()`` on a node
from a ``scripting=True`` parse leaves ``noscript`` text unlinked, as ``linkify_node()`` does.
