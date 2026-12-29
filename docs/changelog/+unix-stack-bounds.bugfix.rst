Deeply nested input on a thread with a small stack raises :class:`RecursionError` on illumos, FreeBSD, NetBSD and
OpenBSD, as on Linux, macOS and Windows, instead of crashing the process.
