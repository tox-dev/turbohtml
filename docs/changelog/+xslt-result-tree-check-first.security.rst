XSLT checks the result tree memory limit before building a long attribute, comment or processing instruction value or
copying a large fragment, so a rejected transform no longer peaks near 2 GB.
