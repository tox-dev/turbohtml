``extensions`` now accepts any :class:`~collections.abc.Mapping`, as the type stubs say, not only a ``dict``; another
mapping is copied once per call, or once per compiled :class:`~turbohtml.XPath`.
