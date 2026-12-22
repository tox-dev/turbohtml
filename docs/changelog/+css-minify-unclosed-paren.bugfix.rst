:func:`~turbohtml.clean.minify_css` no longer writes one ``)`` too many when a ``filter`` value ends inside a ``calc()``
it folds: ``a{filter:blur(calc(1px + 2px`` now gives ``a{filter:blur(3px)}``.
