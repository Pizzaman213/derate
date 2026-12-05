"""Clear what derate left running and lost track of. Dry run by default.

The mirror image of :mod:`backend.models.deploy.autoadopt`, and deliberately
built to be its complement rather than its competitor. Adopt and reap are
opposite verdicts on ONE population -- the workloads the node agents' tables
list (``GET /agent/workloads``: every container the launcher started, labelled
``io.derate.workload``) that this coordinator has no live record for -- and
one probe separates them:

    probe() says the backend is ours          -> the adopter takes it
    probe() says a DIFFERENT model is there   -> neither touches it
    probe() says nothing answers              -> a reap candidate

So the sets are disjoint by construction, on the same call, with no shared
state and no lock between the two.

**A live backend is never reaped, and that is what makes peer coordinators a
non-problem.** Measured on the development box while this was being written:
four containers were launched by a coordinator running inside a container and
independently ADOPTED by a second coordinator on the host. A reaper written to
the obvious rule -- "derate's label, and my store has no record" -- run from
either one before it adopted, would have destroyed four of the other's live
models. The identity probe is therefore an independent veto, not one signal
among several, and this module never needs to know that other coordinators
exist.

**Ephemeral workloads are never candidates.** A links calibration and the
conformance harness start containers with ``ephemeral=true``; they are not
deployments, they delete their own, and a verdict on one would be a verdict
on somebody's measurement in flight.

**Nothing here runs on a timer.** ``settings.py`` explains why the auto-adopt
flags are on by default -- a spurious adoption is a record to delete -- and
that argument does not transfer to a destructive verb. This is a command an
operator runs, it surveys unless told otherwise, and it prints the evidence
for every verdict including the refusals.
"""

from __future__ import annotations

import argparse
import json
import logging
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from backend.core.paths import data_dir
from backend.models.Drate_infrince.agentclient import AgentError, fan_out
from backend.serving.gateway import states

from .adopt import parse_serve_command, workload_id_from_container
from .health import probe, wrong_model

logger = logging.getLogger(__name__)

_AGENT_TIMEOUT_S = 10.0


@dataclass(frozen=True)
class ContainerFacts:
    """One workload's head rank, as the node agent's table describes it,
    plus every node that holds a rank of it."""

    name: str
    image: str
    age_s: float
    running: bool
    workload_id: str | None
    node_id: str
    host: str
    ephemeral: bool = False
    command: str | None = None
    hosts: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Verdict:
    """Why one workload may or may not be cleared. `reason` is always set."""

    container_name: str
    workload_id: str | None
    reapable: bool
    reason: str
    model_id: str | None = None
    port: int | None = None
    age_s: float = 0.0
    node_id: str = ""
    hosts: tuple[str, ...] = field(default_factory=tuple)

    def line(self) -> str:
        mark = "REAP" if self.reapable else "keep"
        return "%-4s %-34s %-12s %s" % (mark, self.container_name, self.node_id, self.reason)


# -- the predicate ----------------------------------------------------------


def classify(
    facts: ContainerFacts,
    *,
    workload_ids_live: set[str],
    workload_ids_terminal: set[str],
    min_age_s: float,
    probe_fn=probe,
) -> Verdict:
    """Whether one workload may be cleared, and the sentence saying why.

    Every clause is a veto, and the ORDER is load-bearing. The cheap
    record-and-age vetoes come first so a box full of unrelated containers
    costs no probes at all -- but the identity probe is last precisely so that
    nothing RUNNING can return `reapable` without having asked the backend
    first. A clause that answers above it is a clause that can kill a live
    model. The one `reapable` above the probe is an exited container nobody
    live claims: there is no backend to ask, and nothing left that would ever
    remove it.
    """
    workload_id = facts.workload_id
    where = dict(node_id=facts.node_id, hosts=facts.hosts, age_s=facts.age_s)
    if workload_id is None:
        # The agent's table only lists labelled containers, so this is a
        # label that is not the launcher's shape -- not derate's to judge.
        return Verdict(facts.name, None, False, "not a derate workload label", **where)

    if facts.ephemeral:
        return Verdict(
            facts.name, workload_id, False,
            "ephemeral (a links calibration or the harness); it removes its own",
            **where,
        )

    if not facts.running:
        if workload_id in workload_ids_live:
            # The launcher's post-mortem reads the exit code and the tail off
            # this container and then removes it; a record in a live state
            # says that is about to happen.
            return Verdict(
                facts.name, workload_id, False,
                "already exited; the launcher removes it after its post-mortem",
                **where,
            )
        if facts.age_s < min_age_s:
            # The manager marks a launch FAILED and only then reads the exit
            # code and the tail off this container on a thread; a reaper
            # between those two steps would take the exit code out of the
            # post-mortem's hands. The same window the running clause below
            # waits out covers it.
            return Verdict(
                facts.name, workload_id, False,
                "exited only %.0fs after starting; the launcher's post-mortem may still be reading it (%.0fs)"
                % (facts.age_s, min_age_s),
                **where,
            )
        # Exited and nothing live claims it: no post-mortem is coming, because
        # the record it would run under is finished or gone, so this container
        # stays on the node for ever. Seen on the bed 2026-12-04: an engine
        # killed after its record was deleted was still `Exited (0)` an hour
        # later, and this verdict said the launcher would handle it. Its log
        # is safe to lose -- the agent keeps `workloads/<id>/r0.log` on disk.
        return Verdict(
            facts.name, workload_id, True,
            "exited, and no live deployment record claims it; nothing else removes it",
            **where,
        )

    if workload_id in workload_ids_live:
        # The peer-destruction guard. A record in a live state owns this, and a
        # backend that has stopped answering under a live record is Stop's
        # problem and the health watch's, not a reaper's.
        return Verdict(
            facts.name, workload_id, False, "a live deployment record claims it", **where
        )

    if facts.age_s < min_age_s:
        # A launch is legitimately up with a silent port for the whole
        # readiness window: CUDA graph capture alone is 40s+ and a large model
        # is far longer.
        return Verdict(
            facts.name, workload_id, False,
            "only %.0fs old, inside the readiness window (%.0fs)"
            % (facts.age_s, min_age_s),
            **where,
        )

    spec = parse_serve_command(facts.command)
    if spec is None:
        # An unrecognised serve command is left exactly as found, the same
        # stance autoadopt.py takes. An engine this build cannot parse must
        # not be garbage by default.
        return Verdict(
            facts.name, workload_id, False,
            "no record, and its command is not one this build recognises",
            **where,
        )

    healthy, reason = probe_fn(
        "http://%s:%d/v1" % (facts.host, spec.port),
        expect_model=spec.model_id,
    )
    if healthy:
        # THE veto, and it is unconditional on purpose -- including over a
        # record this coordinator marked finished.
        #
        # A terminal record beside a backend that still answers as itself is
        # not an orphan, it is a coordinator that lost track: exactly what
        # `autoadopt.py` exists to repair, and it repairs it by ADOPTING this
        # container. Reaping instead would kill a model somebody is using, and
        # a restart is the very moment the two verbs are most likely to
        # disagree.
        #
        # Caught on the live box, by this module, in dry run: a peer restarted
        # the coordinator, its old records went STOPPED, and the terminal
        # clause used to sit ABOVE this probe -- so two containers that were
        # serving Qwen2.5-0.5B-Instruct and Qwen3-4B-AWQ came back `REAP`.
        # An order that lets any clause answer before this one is wrong.
        return Verdict(
            facts.name, workload_id, False,
            "serving %s on :%d" % (spec.model_id, spec.port),
            spec.model_id, spec.port, **where,
        )
    if wrong_model(reason):
        # Somebody else's server holds that port. The evidence is then about a
        # different process and justifies nothing about this container.
        return Verdict(
            facts.name, workload_id, False,
            "port :%d answers as something else -- %s" % (spec.port, reason),
            spec.model_id, spec.port, **where,
        )
    # Nothing answers, and nothing live claims it. Which of the two remaining
    # cases it is changes the sentence but not the verdict: derate recorded it
    # as finished and it is still up, or derate has no record of it at all.
    claimed = workload_id in workload_ids_terminal
    why = (
        "a record this coordinator marked finished, and nothing answers on :%d (%s)"
        if claimed
        else "no record, and nothing answers on :%d (%s)"
    )
    return Verdict(
        facts.name, workload_id, True,
        why % (spec.port, reason or "silent"),
        spec.model_id, spec.port, **where,
    )


# -- reading the estate -----------------------------------------------------


def read_containers(client, node_ids, *, now: float | None = None) -> list[ContainerFacts] | None:
    """Every workload the node agents list, one entry per workload keyed on
    its head rank, or None when no node could be asked at all.

    None is "nothing could be asked", which is absence of evidence and must
    never be read as an empty estate -- the same three-valued discipline
    ``Launcher.is_running`` keeps. A node that did not answer this round
    contributes nothing and is logged; a workload whose head rank sits on
    such a node is simply not judged.

    The agent's table, not ``nvidia-smi``: a container whose engine has
    already died holds no CUDA context and is invisible to the process
    readers, and that container is exactly the candidate here.
    """
    now = time.time() if now is None else now
    refs = []
    for node_id in node_ids:
        try:
            refs.extend(client.refs([node_id]))
        except AgentError as exc:
            logger.warning("reap: %s", exc)
    if not refs:
        return None
    answers = fan_out(
        refs,
        lambda ref: client.get(ref, "/agent/workloads", timeout=_AGENT_TIMEOUT_S),
        deadline=time.monotonic() + _AGENT_TIMEOUT_S,
    )
    heads: dict[str, tuple] = {}  # workload_id -> (ref, row)
    hosts: dict[str, list[str]] = {}
    asked = 0
    for ref, answer in zip(refs, answers):
        if isinstance(answer, Exception):
            logger.warning("reap: %s: %s", ref.node_id, answer)
            continue
        status, payload = answer
        if status != 200 or not isinstance(payload, dict):
            logger.warning("reap: %s answered %s on /agent/workloads", ref.node_id, status)
            continue
        asked += 1
        for row in payload.get("workloads") or []:
            workload_id = workload_id_from_container(row)
            if workload_id is None:
                continue
            hosts.setdefault(workload_id, [])
            if ref.host not in hosts[workload_id]:
                hosts[workload_id].append(ref.host)
            if row.get("rank") == 0:
                heads[workload_id] = (ref, row)
    if not asked:
        return None

    out: list[ContainerFacts] = []
    for workload_id, (ref, row) in heads.items():
        running = row.get("state") == "running"
        ephemeral = bool(row.get("ephemeral"))
        started = row.get("started_at")
        out.append(
            ContainerFacts(
                name=row.get("container") or "",
                image=row.get("image_id") or "",
                # No start time reads as brand new, which keeps it: the age
                # clause is a veto and a missing age must fall on the side of
                # not touching anything.
                age_s=max(0.0, now - float(started)) if started else 0.0,
                running=running,
                workload_id=workload_id,
                node_id=ref.node_id,
                host=ref.host,
                ephemeral=ephemeral,
                command=_serve_command(client, ref, workload_id) if running and not ephemeral else None,
                hosts=tuple(hosts.get(workload_id) or [ref.host]),
            )
        )
    return out


def _serve_command(client, ref, workload_id: str) -> str | None:
    """The head rank's command as docker holds it, one string, or None."""
    try:
        status, payload = client.get(
            ref, f"/agent/workloads/{workload_id}/command", params={"rank": 0},
            timeout=_AGENT_TIMEOUT_S,
        )
    except AgentError:
        return None
    argv = payload.get("argv") if status == 200 and isinstance(payload, dict) else None
    if not argv or not all(isinstance(t, str) for t in argv):
        return None
    return shlex.join(argv)


# -- acting -----------------------------------------------------------------


def stop_container(verdict: Verdict, adapter) -> tuple[bool, str]:
    """Tear one reapable workload down through the launcher, never docker.

    ``Launcher.stop`` is this project's teardown verb and the one
    ``manager.stop`` uses: every rank on every node it spans, through the
    node agents, so the agents' tables and the logs under
    ``data_dir()/workloads`` end up the way a Stop leaves them.
    """
    if not verdict.reapable:
        raise ValueError("refusing to stop a container the survey kept")
    return adapter.stop(verdict.workload_id, hosts=list(verdict.hosts))


# -- the survey -------------------------------------------------------------


def _records(state_dir) -> tuple[set[str], set[str]] | None:
    """(live workload ids, terminal workload ids) out of the deployment store,
    or None when the store could not be read. None is not "no records": with
    the exited-and-unclaimed clause in `classify`, an empty live set would
    make every exited container on the estate reapable, so a store this
    process cannot read is a survey it must not make."""
    from .store import DeploymentStore

    live: set[str] = set()
    terminal: set[str] = set()
    try:
        rows = DeploymentStore(state_dir).load_all()
    except Exception:
        logger.warning("could not read the deployment store at %s; nothing judged", state_dir, exc_info=True)
        return None
    for deployment, handle in rows:
        workload_id = (handle or {}).get("workload_id")
        if not workload_id:
            continue
        if deployment.state in states.TERMINAL:
            terminal.add(workload_id)
        else:
            live.add(workload_id)
    return live, terminal


def survey(
    *,
    state_dir,
    client,
    node_ids,
    min_age_s: float = 1800.0,
    now: float | None = None,
    probe_fn=probe,
) -> list[Verdict]:
    """Look at the estate. Changes nothing."""
    facts = read_containers(client, node_ids, now=now)
    if facts is None:
        return []
    records = _records(state_dir)
    if records is None:
        return []
    live, terminal = records
    return [
        classify(
            f,
            workload_ids_live=live,
            workload_ids_terminal=terminal,
            min_age_s=min_age_s,
            probe_fn=probe_fn,
        )
        for f in facts
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.models.deploy.reap",
        description=(
            "Survey the workloads the node agents list that this coordinator "
            "has lost track of. Prints what it would do; --yes is required to do it."
        ),
    )
    parser.add_argument("--data-dir", default=None, help="defaults to paths.data_dir()")
    parser.add_argument("--min-age-s", type=float, default=1800.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--yes", action="store_true", help="actually stop what was found"
    )
    args = parser.parse_args(argv)

    root = Path(args.data_dir or str(data_dir()))
    state_dir = root / "deployments"

    # The coordinator's own roster, read from its data dir: the agent URLs
    # and the per-member tokens the launcher presents.
    from backend.cluster.registry.config import RegistryConfig
    from backend.cluster.registry.registry import Registry
    from backend.models.Drate_infrince.agentclient import AgentClient
    from backend.models.Drate_infrince.launcher import Launcher

    registry = Registry(RegistryConfig(data_dir=root))
    client = AgentClient(registry, timeout_s=_AGENT_TIMEOUT_S)
    node_ids = [n.profile.node_id for n in registry.list_nodes()]

    verdicts = survey(
        state_dir=state_dir, client=client, node_ids=node_ids, min_age_s=args.min_age_s
    )

    if args.json:
        print(json.dumps({"nodes": node_ids, "containers": [v.__dict__ for v in verdicts]}, indent=2))
    else:
        print("asked %d node(s): %s" % (len(node_ids), ", ".join(node_ids) or "none in the roster"))
        if not verdicts:
            print("no derate workloads on them (or no agent could be asked)")
        for verdict in verdicts:
            print(verdict.line())

    reapable = [v for v in verdicts if v.reapable]
    if not args.yes:
        print("\ndry run. %d workload(s) would be stopped; pass --yes to do it." % len(reapable))
        return 0

    if reapable:
        launcher = Launcher(registry, agent=client)
        for verdict in reapable:
            ok, output = stop_container(verdict, launcher)
            print("%s %s: %s" % ("stopped" if ok else "FAILED", verdict.container_name, output.strip()))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
