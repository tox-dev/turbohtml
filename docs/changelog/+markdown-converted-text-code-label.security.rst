Markdown output writes every ``]:`` code span in the text handed to a converter as raw HTML, since the converter may put
a ``[`` anywhere in that text and make the span's text a link reference definition's destination.
