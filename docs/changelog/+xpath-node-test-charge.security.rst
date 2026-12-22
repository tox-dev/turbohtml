XPath charges a location step one operation per four nodes its axis walk tests, not only per node it selects, so
``//p[../p[../p[count(/html/body/text()) = position()]]]`` on 1,200 paragraphs stops with ``ValueError`` in under a
second instead of 21 seconds.
