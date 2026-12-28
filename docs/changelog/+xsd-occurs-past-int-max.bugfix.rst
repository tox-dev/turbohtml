``XMLSchema`` now refuses a particle whose ``minOccurs`` exceeds its ``maxOccurs`` when both lie past 2147483647, and
names such counts as stated in the error.
