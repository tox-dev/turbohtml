``canonicalize()`` of an XML tree holding two empty ``xmlns:p`` declarations of one prefix, such as moved HTML elements
carry, no longer passes a null pointer to ``memcmp``, which undefined-behaviour sanitizers stop on.
