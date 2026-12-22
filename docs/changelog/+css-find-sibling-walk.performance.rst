:meth:`turbohtml.query.Query.find` over many roots no longer repeats a sibling-combinator walk for each root, which made
``find("p:first-of-type ~ p:last-of-type a")`` from 12,000 list items take 0.6 s; a selector without ``:scope`` now
shares those walks across the roots of one document.
