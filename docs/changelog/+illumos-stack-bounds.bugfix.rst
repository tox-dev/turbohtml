Deeply nested input on a thread with a small stack raises :class:`RecursionError` on illumos, as on Linux, macOS and
Windows, instead of crashing the process: the stack guards now read that platform's thread stack bounds.
