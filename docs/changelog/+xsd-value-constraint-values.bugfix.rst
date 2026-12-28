``XMLSchema`` now refuses a ``default`` or ``fixed`` value its element or attribute type does not allow, such as
``default="x"`` on ``xs:int``, with a QName value's prefix bound where it is written.
