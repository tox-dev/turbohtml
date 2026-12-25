XPath expressions that call an extension function, such as ``//li[f()]/following-sibling::li[1]``, no longer raise the
10,000,000-node ``ValueError`` on later positional steps from many context nodes.
