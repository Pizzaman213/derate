"""The one sentence derate says about a deployment sparkrun launched.

Deployment records written before the Drate_infrince cutover (store schema 3)
carry ``handle["cluster_id"] = "sparkrun_<hex>"`` and nothing this build can
act on: the containers were started by an external launcher over ssh, derate
never held a label on them, and the node agents' workload table does not list
them. ``manager._evidence`` loads such a record straight into ``FAILED`` with
this sentence, which names the containers sparkrun's own stop enumerated
(``<cluster_id>_solo`` for one host, ``_head`` plus ``_node_0..N-1`` for
several; ``sparkrun/cli/_stop_logs.py`` in 0.2.40) so the operator can remove
them by hand.

Delete this file and the ``"cluster_id" in record.handle`` branch in
``manager._evidence`` once no schema-3 record exists under
``data_dir()/deployments`` on any installation you care about.
"""

from __future__ import annotations

from typing import Any, Mapping


def sparkrun_cutover_error(handle: Mapping[str, Any]) -> str:
    """``last_error`` for a schema-3 record: what it was, and what to run."""
    cluster_id = str(handle.get("cluster_id") or "sparkrun_?")
    hosts = [str(h) for h in (handle.get("hosts") or []) if h]
    if len(hosts) <= 1:
        names = [f"{cluster_id}_solo"]
    else:
        names = [f"{cluster_id}_head"] + [f"{cluster_id}_node_{n}" for n in range(len(hosts))]
    where = ", ".join(hosts) or "its hosts"
    return (
        "launched by sparkrun before derate's own launcher; derate cannot stop it. "
        f"On {where} run: docker rm -f {' '.join(names)}"
    )
