The XSLT ``html`` output method now declares ``xmlns:xlink`` for XLink on an element whose ``xlink:href`` it writes
while ``xlink`` is bound to another namespace, so XML readers no longer see a duplicate or misplaced attribute.
