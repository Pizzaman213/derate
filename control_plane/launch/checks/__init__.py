"""Launch-time checks: did the thing we started actually come up, and healthy?

Standard library only, and no import of ``deploy`` (see ``launch/README.md``).
Each check is a small function over what it is handed -- a log, a clock, a
``post`` callable -- so ``deploy/manager.py`` passes in what it already holds and
a test passes in a fake. None of them raises for a problem with the *check*:
a check that cannot decide returns ``inconclusive``, which the manager treats
as "no evidence", never as a failure.
"""
