The ``parse_xml()`` duplicate namespaced-attribute check and the ``css_path()``, ``xsl:number`` and canonical XML name
tables use a per-process keyed hash, so crafted documents can no longer make them quadratic.
