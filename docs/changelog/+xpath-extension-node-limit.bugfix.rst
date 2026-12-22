An XPath expression that calls an extension function no longer raises the 10,000,000-node ``ValueError`` on later
positional steps from many context nodes, such as ``//li[f()]/following-sibling::li[1]`` over a long list. Steps whose
predicates compute only with numbers, strings and booleans share one walk again; a step whose own predicates may call
Python still reads each context node's axis on its own.
