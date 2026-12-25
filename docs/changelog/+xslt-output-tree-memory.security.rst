XSLT raises ``ValueError`` once the result tree and the fragments and strings its variables hold outgrow 1152 MiB plus
four times the source, and building them counts toward ``operation_limit``.
