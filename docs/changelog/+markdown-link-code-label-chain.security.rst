Markdown output writes a link's later ``]:`` code span as raw HTML when an earlier one on the line went raw, and keeps
track of a waiting span when emphasis before it is rewritten, so neither becomes a link reference definition.
