``XMLSchema`` looks a child up by name in an ``xs:choice`` of single elements and in a large content model, so 16,000
children of a 16,000-branch choice validate in 3 ms instead of 3.7 s.
