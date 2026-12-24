:class:`~turbohtml.MutationObserver` now records the changes made by ``normalize()``, ``prune()``, ``remove()``,
``strip_tags()``, :class:`~turbohtml.Range` edits, ``linkify_node()`` and ``ShadowRoot.set_inner_html()``, and edits
inside a just-removed subtree.
