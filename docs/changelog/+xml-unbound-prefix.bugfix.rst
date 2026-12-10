``Html(xml=True)`` output, ``inner_xml`` and ``canonicalize()`` now leave out an element or attribute whose prefix
nothing declares, such as a Word ``<o:p>`` or a tag-soup ``foo:bar`` attribute, and write the element's children in its
place, so ``parse_xml`` reads the output back.
