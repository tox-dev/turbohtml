A CSS selector query that fills its memo raises ``ValueError`` even when a later ``:lang()`` or ``:empty`` test stores
an answer, instead of restarting the memo and returning a result.
