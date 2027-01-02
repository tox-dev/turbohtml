``RelaxNG`` now refuses a ``<data>`` or ``<value>`` whose ``type`` is not a datatype of the built-in or the XML Schema
datatype library, as section 4.16 requires, instead of reading it as a string.
