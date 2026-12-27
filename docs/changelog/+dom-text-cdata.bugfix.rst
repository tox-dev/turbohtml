``text``, ``strings``, ``stripped_strings``, ``find_all(text=...)`` and the ElementTree ``text``, ``tail``,
``itertext()`` and ``text_content()`` include CDATA sections, which the DOM reads as text, instead of dropping them.
