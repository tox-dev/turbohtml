Writing a page as XML or canonicalizing it no longer lets repeated namespace declarations and reopened
formatting-element attributes fund each other, so a small page can no longer produce gigabytes of output; such output
now raises ``ValueError``.
