XPath keeps an element's string-value once an evaluation builds it twice, and charges further rebuilds to the operation
limit, so ``//p[../p[../p[string-length(/) = position()]]]`` on 1,200 paragraphs stops with ``ValueError`` after about
two seconds instead of thirty, and ``//b[string(..) = 'x']`` over deeply nested elements answers in half a second
instead of half a minute.
