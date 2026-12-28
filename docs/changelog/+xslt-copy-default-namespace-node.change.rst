On HTML sources, copying ``namespace::*`` onto an element in no namespace now raises :exc:`ValueError`, as it does on
XML sources (XSLT erratum E25); copy ``namespace::*[name()]`` or create the element in the source's namespace.
