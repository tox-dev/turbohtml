The type stubs for XPath variables and extension results now accept any node, as the runtime does, not only ``Element``;
an ``extensions`` dict annotated with ``Element`` returns still type-checks.
