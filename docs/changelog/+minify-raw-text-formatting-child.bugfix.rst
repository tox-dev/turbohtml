``Minify`` leaves out optional end tags after a ``style`` or other raw-text element whose last child is a formatting
element, such as ``b``: a reparse reads that child as text, so no formatting element stays open.
