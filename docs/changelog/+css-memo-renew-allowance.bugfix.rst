A CSS selector query that fills its memo now raises ``ValueError: selector query exceeds memo allowance`` even when a
later ``:lang()`` or ``:empty`` test stores an answer; that store used to start the memo over, so the query returned a
result.
