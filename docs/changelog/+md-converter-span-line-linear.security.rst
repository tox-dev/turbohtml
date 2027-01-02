Markdown output no longer takes quadratic time on a line that holds many converter results with code spans, which let a
crafted document stall ``to_markdown()``.
