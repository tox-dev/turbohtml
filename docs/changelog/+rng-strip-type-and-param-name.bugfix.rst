``RelaxNG`` now strips the whitespace around a ``type`` attribute and a ``<param>`` name, as section 4.2 requires,
instead of reading ``type=" integer "`` as a string and ignoring ``name=" length "``.
