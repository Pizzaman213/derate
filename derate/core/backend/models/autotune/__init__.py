"""What derate chooses on the operator's behalf, and why.

Every function here answers one setting the operator left open with a
:class:`~backend.models.autotune.choice.Choice`: the value, one sentence saying
why, and whether that sentence rests on a measurement taken on this hardware
or on a rule. The plan path (``gateway/internal_api.py::_plan_and_fit``) asks,
so ``/api/plan`` and the launch it precedes take the same decision, and the
Serve pane shows the sentence beside the control it set.

Nothing here overrides a value the request named. Absent is the operator's
way of saying "choose for me", exactly as it already is for context and
concurrency.
"""
