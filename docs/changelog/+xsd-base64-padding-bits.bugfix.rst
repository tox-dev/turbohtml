``XMLSchema`` and ``RelaxNG`` now refuse an ``xs:base64Binary`` value whose last character before the padding sets bits
past the last octet, such as ``QR==``, as the Datatypes 3.2.16 grammar requires.
