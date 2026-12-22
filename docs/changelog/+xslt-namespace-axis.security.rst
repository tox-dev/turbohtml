XSLT no longer treats nodes selected on the ``namespace`` axis as their owner element, which made applying templates to
them take time exponential in the document depth. The built-in template rule now writes nothing for a namespace node,
and copying one declares the namespace on the output parent.
