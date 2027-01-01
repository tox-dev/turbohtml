``XMLSchema`` and ``RelaxNG`` now refuse a year of more than four digits that starts with a zero, such as ``02000`` for
``xs:gYear``, as Datatypes 3.2.7.1 prohibits.
