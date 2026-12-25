HTML output escapes comment and processing-instruction data that spells the end tag of a MathML or SVG ``style``,
``script`` or similar element a reparse may read as HTML text, which let that data end the element.
