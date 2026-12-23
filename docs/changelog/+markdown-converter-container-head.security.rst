:meth:`~turbohtml.Node.to_markdown` reads container markers before an HTML block in a converter result as readers do, so
a tab after ``>`` or ``-`` no longer hides the block from the blank line that ends it.
