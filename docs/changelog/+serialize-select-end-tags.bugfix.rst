HTML output writes a ``style`` or other raw-text element's text literally after an end tag inside a ``select``, as the
parser reads select content by the rules around it, rather than escaping it.
