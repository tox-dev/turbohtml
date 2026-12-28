``XMLSchema`` now reads every base of a simple type that derives through up to 100 others, where it stopped at 40 and
read the rest as a string, and refuses a longer chain.
