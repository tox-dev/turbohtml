Applying XSLT templates to ``namespace`` axis nodes no longer takes time exponential in document depth: the built-in
rule writes nothing for them, and copying one declares the namespace on the output parent.
