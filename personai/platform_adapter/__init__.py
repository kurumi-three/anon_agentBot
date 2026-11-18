"""The OS adapter layer (decision 0022).

Tools and plugins reach the operating system only through this package: they
translate the model's arguments into a capability call and the result back
into text. The policy engine decides whether a call may happen; the adapters
here carry it out, each in one place.

- ``files``   read, list, search, write and replace files (step 1).
- processes, network and desktop follow in later steps.

``tools/check.py`` keeps ``personai.tools`` and the official plugins from
importing system modules directly; the frozen list of exceptions shrinks as
each step lands and never grows.
"""
