``RelaxNG`` now refuses ``<data>`` parameters that break XML Schema's constraints on facets: ``minLength`` above
``maxLength``, both ``minInclusive`` and ``minExclusive``, a fixed ``fractionDigits`` changed, or a bound outside the
datatype.
