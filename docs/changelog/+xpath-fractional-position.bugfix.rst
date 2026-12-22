XPath no longer treats a position no node holds, such as ``[0.5]`` or ``[0]``, as ``[last()]`` on
``ancestor-or-self::node()`` from an attribute, so ``//@*[ancestor-or-self::node()[0.5]]`` selects nothing.
