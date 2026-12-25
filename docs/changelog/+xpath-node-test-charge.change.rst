XPath counts the nodes each step's axis walk tests toward the operation limit, not only the nodes it selects, so runaway
nested predicates raise ``ValueError`` sooner.
