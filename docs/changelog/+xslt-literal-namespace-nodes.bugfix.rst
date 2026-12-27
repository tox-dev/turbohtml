XSLT literal result elements under a stylesheet element declaring many prefixes now take linear time: each checked
every inherited namespace against the result, so 16,000 prefixes and elements took five seconds.
