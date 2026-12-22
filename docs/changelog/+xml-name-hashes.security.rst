``parse_xml()`` keys its duplicate namespaced-attribute check, and the ``css_path()``, ``xsl:number`` and canonical XML
name tables, with the per-process keyed hash, so a document built for one of 128 salt guesses can no longer make the
check take quadratic time.
