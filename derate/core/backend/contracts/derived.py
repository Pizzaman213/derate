"""Facts that are not shapes, and the one place each of them lives.

``contracts/`` holds the shapes: a dataclass says what a node is, an enum says
what states a deployment can be in. This module holds the other half -- facts
*derived* from those shapes that several components need and that therefore
got written down more than once.

The classic is the terminal-state set. ``DeploymentState`` is frozen and
correct, but "which of those states mean it is over" is a judgement about the
enum rather than part of it, so four modules each formed their own answer.
``gateway/internal_api.py`` was honest about it -- its ``_TERMINAL_STATES``
carries a comment explaining the copy and ``test_modelcache.py`` asserts the
two stay equal. That assertion is the pattern this module generalises: name the
canonical home once, list every site that restates it, and let a test do the
comparing.

Two lists per fact, because they fail differently:

``copies``
    Resolvable ``module:attr`` names. ``tests/unit/test_single_source.py`` imports
    each and asserts it equals the canonical value. These cannot drift silently.

``restated_at``
    Sites that inline the fact as an expression -- ``if dep.state not in
    (STOPPED, FAILED)`` -- so there is no attribute to compare. A test cannot
    hold these; listing them means a person changing the canonical value can
    grep for what else has to move. Prefer converting one of these into an
    import over leaving it here.

Adding a row is cheap and is the point. If you find yourself re-deriving a fact
that already has a home, add the site rather than the derivation.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DerivedFact:
    """One fact, its home, and everywhere else it currently appears."""

    name: str
    #: ``module:attr`` -- the definition every other site must agree with.
    canonical: str
    #: Why this lives outside ``contracts/``. A fact with no answer here
    #: probably belongs in ``contracts/`` instead.
    why: str
    #: ``module:attr`` sites a test can compare against the canonical value.
    copies: tuple[str, ...] = ()
    #: ``path:line`` sites that inline the fact and cannot be compared.
    restated_at: tuple[str, ...] = ()
    #: How a copy has to match. ``"value"`` is equality. ``"members"`` compares
    #: them as sets, for the case where the canonical form is a tuple of names
    #: and the copy is a table keyed by them -- the fact they share is which
    #: names exist, and requiring the same container would be requiring the
    #: copy to stop being a table.
    compare: str = "value"


FACTS: tuple[DerivedFact, ...] = (
    DerivedFact(
        name="deployment_terminal_states",
        canonical="backend.models.deploy.fsm:TERMINAL",
        why=(
            "a judgement about DeploymentState rather than part of it, and it "
            "belongs beside the transition table that enforces it. The gateway "
            "cannot import it -- the deploy package __init__ pulls the manager, "
            "the launcher and the event bus into a request module -- so "
            "gateway/states.py holds the gateway's one spelling and this holds "
            "the two together"
        ),
        copies=("backend.serving.gateway.states:TERMINAL",),
        restated_at=(),
    ),
    DerivedFact(
        name="deployment_serving_states",
        canonical="backend.models.deploy.fsm:SERVING",
        why="same as the terminal set: derived from the enum, enforced by the fsm",
        copies=("backend.serving.gateway.states:SERVING",),
        compare="members",
    ),
    DerivedFact(
        name="runtime_names",
        canonical="backend.models.Drate_infrince.engines:SUPPORTED",
        why=(
            "the engine table owns which runtimes exist, because a runtime "
            "without an EngineSpec cannot be launched whatever else claims to "
            "know it"
        ),
        copies=("backend.models.resolver.support:RUNTIMES",),
        compare="members",
    ),
    DerivedFact(
        name="searchable_engines",
        canonical="backend.models.Drate_infrince.upstream:UPSTREAM",
        why=(
            "Find versions offers the engines that have a published upstream; "
            "engines.check.mjs compares the two"
        ),
        copies=(),
        restated_at=("derate/core/frontend/src/tabs/settings/engines.ts",),
    ),
    DerivedFact(
        name="kind_of_hub_tag",
        canonical="backend.models.resolver.kind:KIND_OF_TAG",
        why=(
            "the resolver decides what a model is for, and the page asks "
            "Hugging Face for each kind by one of its tags; query.check.mjs "
            "compares the two"
        ),
        copies=(),
        restated_at=("derate/core/frontend/src/tabs/models/kinds.ts",),
    ),
    DerivedFact(
        name="slow_decode_line",
        canonical="backend.contracts.constants:DEGRADED_TPS_THRESHOLD",
        why=(
            "the fit gate calls a fit degraded below it, and the models list "
            "puts its \"Slow\" heading on the same line; sorts.check.mjs "
            "compares the two"
        ),
        copies=(),
        restated_at=("derate/core/frontend/src/tabs/models/sorts.ts",),
    ),
    DerivedFact(
        name="binary_byte_formatter",
        canonical="backend.core.humanize:binary_bytes",
        why=(
            "a rendering concern, not a contract, and the fit calculator that "
            "wrote it needs it in the same sentence as a refusal"
        ),
        copies=("backend.models.fit.calculator:_gib",),
    ),
    DerivedFact(
        name="redacted_placeholder",
        canonical="backend.core.redaction:REDACTED",
        why=(
            "it belongs with the scrubber that writes it, and that scrubber is "
            "no longer inside the provider package -- logfiles.py redacts on "
            "every node, and the worker path may not import providers"
        ),
        copies=(
            "backend.serving.providers.config:REDACTED",
            "backend.serving.gateway.serialize:REDACTED",
        ),
    ),
    DerivedFact(
        name="default_agent_port",
        canonical="backend.cluster.registry.config:DEFAULT_AGENT_PORT",
        why="the node agent's own default, read by everything that dials one",
        copies=(),
        restated_at=(
            "derate/core/backend/serving/gateway/settings.py",
            "derate/core/backend/serving/gateway/enroll_api.py",
            "derate/core/backend/cluster/registry/agent.py",
            "install.sh",
            "compose.yaml",
        ),
    ),
    DerivedFact(
        name="default_coordinator_port",
        canonical="backend.cluster.registry.config:DEFAULT_COORDINATOR_PORT",
        why="the coordinator's own default, same reason",
        copies=(),
        restated_at=(
            "derate/core/backend/serving/gateway/main.py",
            "install.sh",
            "compose.yaml",
        ),
    ),
    DerivedFact(
        name="node_roles",
        canonical="backend.cluster.registry.config:ROLE_COORDINATOR",
        why="the role a node takes is the registry's question to answer",
        copies=(),
    ),
    DerivedFact(
        name="request_record_fields",
        canonical="backend.contracts.telemetry:REQUEST_RECORD_FIELDS",
        why=(
            "the record is a dataclass in telemetry/, the column list is a "
            "contract the archive schema, the usage API and the UI read"
        ),
        copies=("backend.cluster.telemetry.records:REQUEST_RECORD_FIELDS",),
        compare="members",
    ),
    DerivedFact(
        name="derate_key_pattern",
        canonical="backend.access.keys.format:KEY_PATTERN",
        why=(
            "the key format belongs to the keys package; redaction.py may "
            "import nothing from it (every node, including the worker path, "
            "imports the scrubber), so it holds a copy of the pattern it "
            "scrubs by. derate/core/frontend/src/api/redact.ts KEY_PATTERN is a third, TypeScript, "
            "copy"
        ),
        copies=("backend.core.redaction:KEY_PATTERN",),
        restated_at=("derate/core/frontend/src/api/redact.ts", "derate/core/frontend/src/shell/screens.check.mjs"),
    ),
    DerivedFact(
        name="login_lock_username_cap",
        canonical="backend.contracts.auth:LOGIN_LOCK_USERNAME_MAX_S",
        why=(
            "a policy about the lockout rather than a shape: anyone can type a "
            "username, so the bare-username lock is a denial of service on the "
            "real admin and is capped short. auth/service.py enforces it; the "
            "auth README and the forensics runbook state the number"
        ),
        copies=(),
        restated_at=("derate/core/backend/access/auth/README.md", "docs/FORENSICS.md"),
    ),
)


def by_name(name: str) -> DerivedFact:
    for fact in FACTS:
        if fact.name == name:
            return fact
    raise KeyError(f"no derived fact named {name!r}; known: {[f.name for f in FACTS]}")
