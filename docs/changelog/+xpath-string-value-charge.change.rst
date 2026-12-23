XPath expressions that repeatedly take the string-value of nested elements, such as ``//b[string(..) = 'x']``, finish
far faster or raise ``ValueError`` at the operation limit sooner.
