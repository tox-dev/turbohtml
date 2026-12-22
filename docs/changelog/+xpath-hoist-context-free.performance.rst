XPath computes a subexpression that reads no context, such as ``count(/html/body/text())`` inside a predicate, once per
evaluation, and keeps what a location step selects from each node it can start from again. A ``position()`` or
``last()`` inside a nested predicate no longer stops the enclosing predicate from reusing its answers.
``//p[../p[../p[count(../text()) = position()]]]`` on 20,000 paragraphs now answers in a few milliseconds, where on
1,000 it stopped with ``ValueError`` after 0.6 seconds.
