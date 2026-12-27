XSLT copies of HTML-parsed elements no longer take namespace declarations from ``xmlns:*`` attributes on the element or
its ancestors: an HTML parse declares nothing, so copies carry only the attributes copied.
