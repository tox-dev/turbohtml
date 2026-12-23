XPath and XSLT now count every string a function builds, and every regular expression input, against the evaluation's
operation limit, so ``replace()`` or ``concat()`` repeated over large strings raises ``ValueError`` within seconds.
