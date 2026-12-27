``XMLSchema`` now refuses a particle whose ``minOccurs`` is greater than its ``maxOccurs``, such as ``maxOccurs="0"``
with the default ``minOccurs`` of 1, as XSD 1.0 requires (p-props-correct); such a particle used to match nothing.
