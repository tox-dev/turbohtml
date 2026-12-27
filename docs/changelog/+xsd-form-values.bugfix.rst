``XMLSchema`` whitespace-collapses ``form`` on ``xs:element`` and ``xs:attribute``, so ``form=" qualified "`` qualifies
the declaration, and refuses any value other than ``qualified`` or ``unqualified`` instead of reading it as unqualified.
