On 32-bit builds, an XPath step and an XSLT transform's held node-sets could keep twice the documented 4,194,304
namespace nodes before raising ``ValueError``; the limit is now that count on every build.
