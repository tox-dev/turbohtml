XSLT raises ``ValueError`` once the result tree outgrows 256 MiB plus four times the source, and building it counts
toward ``operation_limit``, so a small document can no longer exhaust memory.
