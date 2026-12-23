XPath evaluates a context-free subexpression such as ``count(/html/body/text())`` once per evaluation and reuses a
step's result per context node, so nested positional predicates answer in linear time instead of reaching the limit.
