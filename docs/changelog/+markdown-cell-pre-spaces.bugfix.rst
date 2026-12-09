``to_markdown()`` keeps the spaces of a code span in a table cell, such as a ``<pre>`` written as one. The cell's text
is folded onto one line, which turned each run of spaces inside the span into one space, so ``<pre> z </pre>`` read back
as ``z`` and indentation or aligned columns lost their spacing.
