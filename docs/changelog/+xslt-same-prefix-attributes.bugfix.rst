XSLT copies of namespaced attributes keep their namespace. A prefix declared on an ancestor of the source element is now
declared on the result element, and a prefix the result element already binds to another namespace is renamed instead
of rebinding the attributes placed before it. A generated ``ns_N`` prefix no longer replaces a copied declaration of
the same name.
