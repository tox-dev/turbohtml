An ``xsl:import`` path swapped for a symbolic link outside ``import_root`` raises :class:`ValueError` on FreeBSD and
NetBSD, as elsewhere, instead of :class:`OSError`.
