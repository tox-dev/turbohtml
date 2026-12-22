Canonicalizing part of a page no longer copies a long inherited ``xml:`` attribute onto every child of an element whose
name XML cannot spell without limit; past the namespace-copy allowance it raises ``ValueError``.
