"""How a failed launch's `last_error` is bounded for the deployments list.

`_post_mortem` appends the container's 200-line log tail under derate's own
sentence. Cut from the front as one string, the list kept the last frames of a
traceback ("See root cause above") and lost the sentence -- which is the only
part the node panel shows. `frontend/src/state/launchFailure.ts` splits on the
same markers; `launchFailure.check.mjs` pins them to these.
"""

from __future__ import annotations

from backend.models.deploy.progress import (
    BACKEND_LOG_MARK,
    LAUNCHER_OUTPUT_MARK,
    bound_failure,
    failure_dump_at,
)

WHY = "backend did not answer within 1800s: EngineCore failed to start."
LAST = "RuntimeError: Engine core initialization failed."
LIMIT = 1500


def test_the_sentence_and_marker_survive_and_the_log_is_cut_from_the_front():
    error = WHY + BACKEND_LOG_MARK + ("frame\n" * 6000) + LAST
    out = bound_failure(error, LIMIT)
    assert out.startswith(WHY + BACKEND_LOG_MARK + "... (")
    assert "characters cut -- the whole of it is in the log below" in out
    assert out.endswith(LAST)
    assert len(out) < LIMIT + 200


def test_the_first_marker_is_the_split_whichever_it_is():
    error = WHY + LAUNCHER_OUTPUT_MARK + "the agent said\n" + BACKEND_LOG_MARK + ("x\n" * 3000)
    assert failure_dump_at(error) == (len(WHY), LAUNCHER_OUTPUT_MARK)
    assert bound_failure(error, LIMIT).startswith(WHY + LAUNCHER_OUTPUT_MARK + "... (")


def test_no_marker_is_cut_from_the_front_as_before():
    error = ("import frame\n" * 900) + LAST
    out = bound_failure(error, LIMIT)
    assert out.startswith("... (") and out.endswith(LAST)
    assert failure_dump_at(error) is None


def test_a_sentence_longer_than_the_limit_falls_back_to_the_tail():
    error = ("w" * (LIMIT + 10)) + BACKEND_LOG_MARK + LAST
    out = bound_failure(error, LIMIT)
    assert out.startswith("... (") and out.endswith(LAST)
