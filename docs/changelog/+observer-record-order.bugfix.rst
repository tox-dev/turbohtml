:class:`~turbohtml.MutationObserver` now receives the records of ``normalize()`` in document order: a run of Text nodes
inside an element is recorded before the runs that follow the element.
