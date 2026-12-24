``to_markdown`` converters, XPath ``preceding`` predicates and ``serialize_iter`` streams now raise :exc:`RuntimeError`
when the tree is normalized, loses comments or whitespace to the in-place cleaners, or has its text rewritten.
