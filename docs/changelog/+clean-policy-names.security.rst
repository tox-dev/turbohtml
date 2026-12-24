A ``Policy`` name the sanitizer writes, such as a ``set_attributes`` key ``x onclick``, now raises :exc:`ValueError`
when the sanitizer is built, instead of emitting markup that reparses as other attributes or hanging.
