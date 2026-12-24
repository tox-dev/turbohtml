XSLT raises ``ValueError`` when a namespace node is added to an element after its children, an error under XSLT 1.0
erratum E25; it used to declare it, which could move those children to another namespace.
