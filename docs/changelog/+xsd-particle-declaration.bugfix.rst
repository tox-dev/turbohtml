``XMLSchema`` validation now assesses a child against the declaration of the particle that takes it, not the first
declaration of its name, so an abstract or differently nillable global no longer overrides a local one.
