"""Deciding whether a running process belongs to a deployment.

Layer-free on purpose. Two callers need this predicate and they sit on opposite
sides of ``DeploymentPort``: the gateway annotates a node agent's process list
before drawing a Kill button, and the deployment manager picks which PIDs to
signal when the node agents will not confirm a stop. Neither may import the
other, so the rule lives here rather than being written twice and drifting.

The launcher labels every container it starts (``io.derate.workload=<dw-...>``)
and the node agent reads the label back off ``docker ps`` when it reports a
process, so the label is the first and best evidence: it is the identity the
record holds, read from the thing that is running. The command line and the
port stay as the fallback for a process whose container the agent could not
label -- a node whose docker socket did not answer this round, or a process
that is not in a container at all -- because the record never held a PID.
"""

from __future__ import annotations

import re


def port_in(command: str, port: int) -> bool:
    """True when *command* uses *port* as a number rather than a substring.

    ``--port 81000`` is not a match for 8100, and neither is ``810``. Getting
    this wrong in the permissive direction attributes a stray to a deployment
    and hides the Kill button on the thing that is actually holding the pool.
    """
    if not command or not port:
        return False
    return re.search(r"(?<!\d)%d(?!\d)" % int(port), command) is not None


def matches_deployment(
    command: str,
    workload_id: str | None,
    port: int | None,
    *,
    container_workload_id: str | None = None,
) -> bool:
    """Does this process belong to the deployment with this handle?

    The container's own label wins when the agent read one; otherwise the
    workload id on the command line, then the port, the way it always was.
    """
    if workload_id and container_workload_id and container_workload_id == workload_id:
        return True
    if not command:
        return False
    if workload_id and workload_id in command:
        return True
    return bool(port) and port_in(command, int(port))
