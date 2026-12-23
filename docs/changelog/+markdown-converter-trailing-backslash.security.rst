:meth:`~turbohtml.Node.to_markdown` doubles a lone backslash that ends a converter result, so it can no longer cancel
the escape of the next character and turn escaped document text into live HTML or markup.
