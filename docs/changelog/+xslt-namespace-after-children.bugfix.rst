An XSLT namespace node copied onto an element after its children now raises ``ValueError``, as libxslt does, instead of
moving those children to another namespace.
