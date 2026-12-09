"""Gateway tunables. Everything here has a defensible default so that
``create_app()`` with no arguments produces a working gateway.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _env_int_or_none(name: str) -> int | None:
    """A TCP port from the environment: ``None`` when unset or empty, else the
    integer. Anything that is not an integer in ``1..65535`` raises, the way
    :func:`trusted_proxies` does -- a mistyped port must stop startup, not
    bind nothing in silence."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        port = int(raw)
    except ValueError:
        raise ValueError(f"{name}: {raw!r} is not a port") from None
    if not 1 <= port <= 65535:
        raise ValueError(f"{name}: {raw!r} is not a port")
    return port


@dataclass
class GatewaySettings:
    # --- server ---
    host: str = "0.0.0.0"
    port: int = 8080
    cluster_id: str = "c-local"
    coordinator_node_id: str | None = None
    # Directory containing the built UI (an index.html plus its assets). When
    # set and the directory exists, create_app() serves it at "/" so the
    # gateway alone is a complete deployable: no separate static host. None
    # (the default) leaves "/" unmounted, which is what every existing test
    # and the day-0 stub gateway expects.
    ui_dir: str | None = field(
        default_factory=lambda: os.environ.get("DERATE_UI_DIR")
    )
    # Origins a browser may call this gateway from, comma separated. Empty (the
    # default) installs no CORS middleware at all, which is the deployed shape:
    # the coordinator serves the UI itself, so the only browser that talks to it
    # is same-origin and needs no permission. It is only when the UI is pointed
    # at a coordinator OTHER than the one that served it -- Settings ->
    # Coordinator, or `npm run dev` against a remote box -- that the browser
    # starts asking, and then the answer has to be given here by name. This is
    # not a formality to wave through with "*": every /api route is unauthenticated
    # cluster control, so an origin listed here can stop deployments and remove
    # nodes from any page a person happens to have open.
    allowed_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            origin.strip()
            for origin in os.environ.get("DERATE_ALLOWED_ORIGINS", "").split(",")
            if origin.strip()
        )
    )
    # DERATE_TRUSTED_PROXIES, validated (see trusted_proxies below). Empty
    # means X-Forwarded-For is ignored, and AuthGuard warns once per peer
    # that sends one. authz.forwarded_client reads it, never uvicorn.
    trusted_proxies: tuple[str, ...] = field(default_factory=lambda: trusted_proxies())

    @property
    def trusted_networks(self) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        """:attr:`trusted_proxies` as networks, parsed once per distinct value."""
        return _networks(self.trusted_proxies)

    # The second socket cloudflared (or any WAN edge) connects to. None (the
    # default) binds nothing. A connection on this port is an EDGE connection:
    # /v1/** only, client address from `edge_client_header`, scheme https.
    # authz.is_edge detects it per connection from scope["server"].
    edge_port: int | None = field(default_factory=lambda: _env_int_or_none("DERATE_EDGE_PORT"))
    edge_host: str = field(
        default_factory=lambda: os.environ.get("DERATE_EDGE_HOST", "127.0.0.1").strip() or "127.0.0.1"
    )
    # Lower-cased header name carrying the real client on an edge connection.
    # Only a header the edge itself sets (Cloudflare overwrites CF-Connecting-IP)
    # may be named here; a client-controlled one would let a caller pick the
    # address every refusal window and audit row records.
    edge_client_header: str = field(
        default_factory=lambda: os.environ.get("DERATE_EDGE_CLIENT_HEADER", "cf-connecting-ip").strip().lower()
        or "cf-connecting-ip"
    )

    # The origin browsers reach this gateway at when a TLS terminator fronts
    # it (``https://derate.example``). The gateway itself then sees plaintext
    # from the proxy, so ``request.url.scheme`` cannot decide the session
    # cookie's ``Secure`` flag or what a same-origin write looks like; this
    # does. Empty: the request's own scheme and host are the truth.
    public_origin: str = field(
        default_factory=lambda: os.environ.get("DERATE_PUBLIC_ORIGIN", "").strip().rstrip("/")
    )

    # Optional bearer token gating every /api request (see auth.py). Empty
    # (the default) installs no check at all -- every workflow that talks to
    # /api without a token today keeps working unchanged.
    api_token: str | None = field(
        default_factory=lambda: os.environ.get("DERATE_API_TOKEN") or None
    )

    # --- auto-adopt ---
    # Both reverse a stance this codebase otherwise holds deliberately --
    # providers/detect.py and deploy/manager.py both document that discovery
    # proposes and a human accepts. Defaulting these on is a considered
    # override of that stance, not an oversight, so both are individually
    # switchable back to the manual-only behavior.
    #
    # Registers a runtime detect_runtime() finds on a roster node (e.g.
    # Ollama) as a provider on a timer, instead of only when a human opens
    # that node's sheet and clicks Adopt (derate/core/backend/serving/providers/local/autoadopt.py).
    auto_adopt_runtimes: bool = field(
        default_factory=lambda: _env_flag("DERATE_AUTO_ADOPT_RUNTIMES", True)
    )
    # Reconstructs a deployment record for a derate-launched container that
    # is running but has no matching entry in the deployment store -- e.g. a
    # lost store file, or a launch that raced a coordinator restart
    # (derate/core/backend/models/deploy/manager.py, DeploymentManager._scan_for_orphans).
    auto_adopt_containers: bool = field(
        default_factory=lambda: _env_flag("DERATE_AUTO_ADOPT_CONTAINERS", True)
    )

    # --- upstream proxying ---
    # Connect fast, read forever. A decode that takes ten minutes is not an
    # error, so there is deliberately no read timeout on the response body.
    upstream_connect_timeout_s: float = 5.0
    upstream_read_timeout_s: float | None = None
    upstream_pool_limit: int = 256
    # Per-origin ceiling. One pool shared by every target means one slow or
    # leaking backend can consume every slot and take the others down with it:
    # on 2026-09-08 a 30B model's abandoned streams filled all 256 and a 0.5B
    # that had leaked nothing stopped answering 65 ms later. A client per origin
    # keeps that blast radius to the backend that earned it.
    upstream_per_origin_limit: int = 64
    # How long an origin's client may go unused before it is closed. Every
    # launch takes a fresh port, so without this the client map grows for the
    # life of the process.
    upstream_client_idle_s: float = 300.0
    # How often the proxy looks for upstream responses nothing will ever close
    # and for idle origin clients. Nothing here is urgent -- the grace period it
    # enforces is measured in tens of seconds -- so this is deliberately slow.
    upstream_janitor_interval_s: float = 5.0

    # --- startup ---
    # Startup must not block on a slow or unreachable node. Every step below
    # is bounded and a failure degrades rather than aborts.
    startup_step_timeout_s: float = 5.0

    # --- routing ---
    weight_refresh_interval_s: float = 60.0
    # How long a built target index is reused. Outstanding counts and the
    # admitting flag are refreshed per request regardless, so a critical
    # memory event takes effect immediately rather than after this window.
    index_ttl_s: float = 1.0
    measured_strength_min_requests: int = 100
    weak_target_floor: float = 0.15
    auto_weighted_spread: float = 0.25
    remote_default_strength: float = 1.0
    sticky_ttl_s: int = 0

    # --- cost ---
    # Local targets price from measured power draw against this rate.
    # Zero by default, which makes local free and therefore always cheapest.
    electricity_rate_usd_per_kwh: float = 0.0
    # Operator-set, persisted to $DERATE_DATA_DIR/settings.json and applied
    # through the existing `admitting` gate rather than a new mechanism.
    # local_only is a HARD block, not a routing preference: policies.eligible()
    # filters on admitting before any of the seven selectors run, so it outranks
    # them all -- whereas local_first is merely a policy.
    local_only: bool = False
    # None means no cap; 0.0 means spend nothing. Two different instructions,
    # and a form whose empty field yields 0.0 would silently swap them.
    # Enforced at routing (Router.rebuild sums providers' spend_today): once
    # reached, every remote stops admitting. Spend is measured per rebuild, so
    # the overshoot is bounded by index_ttl_s / weight_refresh_interval_s.
    daily_spend_cap_usd: float | None = None
    # A deployment that crashes (fatal runtime marker, exited container, a
    # health probe that stops answering) relaunches itself, up to
    # MAX_RESTART_ATTEMPTS with backoff (restart.py). Never fires for an
    # operator-requested stop -- manager.py tags that case with its own
    # "stopped during launch" reason, which the restart coordinator excludes.
    # Defaults on: a crashed model nobody is watching should come back on its
    # own rather than sit FAILED until someone happens to notice.
    auto_restart_crashed_deployments: bool = True

    # --- admission control ---
    admission_reconcile_interval_s: float = 0.5
    critical_memory_pct: float = 0.95
    kv_budget_fraction: float = 1.0
    assumed_max_tokens: int = 512
    chars_per_token: float = 4.0
    tokens_per_message_overhead: int = 4
    retry_after_default_s: int = 2
    # The width admission charges a deployment whose record names none
    # (`Deployment.kv_dtype is None`, "the model's own"). A record that names
    # one is charged at that width: see `AdmissionController.kv_dtype_of`.
    default_kv_dtype: str = "fp16"
    # Narrow a KV cache nobody named to fp8 when the full-width one leaves no
    # context worth serving (`fit.capacity.kv_dtype_for`). Only ever when the
    # request named no width, the engine can be told it, and every node holds
    # fp8 natively; the verdict says so when it happens.
    kv_auto_fp8: bool = True
    # The KV reservation policy for a launch that names none
    # (`Deployment.kv_reserve`): "worst_case" reserves what the gate approved,
    # "measured" this model's measured peak plus headroom. Applied only where
    # the engine is told a KV byte budget (`deploy/kv_reserve.py`).
    kv_reserve_default: str = "worst_case"
    # The headroom over the measured peak a "measured" launch that names none
    # gets; None is `kv_usage.KV_MEASURED_HEADROOM`.
    kv_measured_headroom: float | None = None

    # --- failover ---
    # A node that dies mid-request is resent to another target serving the same
    # model. Two attempts, not more: the second one is the answer to "that node
    # is gone", and a third is only ever the answer to "this request is the
    # problem", which retrying cannot fix.
    failover_max_attempts: int = 2
    # Wall-clock ceiling on the whole chain, so a slow chain of dying nodes
    # cannot outlive a client's own timeout.
    #
    # It bounds the chain only BEFORE a response is committed. Once headers are
    # on the wire the budget is attempts, not seconds, and `_make_reopen` in
    # openai_api.py deliberately does not consult this. The reason is arithmetic:
    # a 30B's prefill is 76-130s, so this deadline expires long before its first
    # byte, and enforcing it there would refuse recovery for exactly the slow
    # requests that recovery is worth most to. A client that has already waited
    # two minutes wants the answer, not a 502 for punctuality.
    failover_deadline_s: float = 30.0
    # Race a second target when the first has produced no byte within this
    # long, and take whichever answers first. None disables it, which is the
    # default and the right one for most clusters: a hedge buys latency with a
    # whole extra inference, so it only pays between targets of comparable
    # strength -- replicas of one model on similar machines. `hedge_candidate`
    # refuses the rest, and refuses outright under LOCAL_FIRST, where sending
    # to the remote is a saturation decision rather than a speed one.
    hedge_after_s: float | None = None
    # Consecutive transport failures before the gateway benches a target on its
    # own account. Three, because the deploy manager needs two health polls
    # (~10s) to reach the same conclusion and one failure is a coincidence.
    breaker_failure_threshold: int = 3
    # How long a benched target stays out. Long enough for a vLLM restart to
    # get past its own startup, short enough that a recovered node is not
    # stranded for a noticeable fraction of a demo.
    breaker_cooldown_s: float = 30.0
    # Retries may not exceed this fraction of real traffic over the window
    # below. A deterministic 500 -- one the backend will give every node,
    # because the request is what it objects to -- would otherwise fan out
    # across the fleet at N times the cost, and does so hardest when the
    # cluster is already unwell.
    retry_budget_ratio: float = 0.1
    retry_budget_window_s: float = 10.0
    # ...but never fewer than this many, or a quiet cluster would get no
    # failover at all, which is when one node dying matters most.
    retry_budget_floor: int = 3
    # How long to hold the response line waiting for the first upstream byte.
    # Past this the status goes out and the attempt stops being retryable: a
    # long prefill is not a failure, and an intermediary in front of us may
    # have its own read timeout on the headers.
    upstream_header_hold_s: float = 10.0

    # --- audio ---
    # A transcription request carries an audio file, and unlike every other
    # body on this path it is read whole before anything is sent: the model
    # name lives in a form field that could be the last part in the stream, and
    # a target that fails still has to be retryable, which means the bytes must
    # still be in hand. So the cap is a real limit rather than a formality.
    # 25 MiB is what OpenAI accepts, which is the number a client will expect.
    max_audio_upload_bytes: int = 25 * 1024 * 1024

    # --- request body ---
    # A multimodal chat body can carry a base64 image or audio clip inline and
    # is not reliably smaller than an audio upload, so it gets the same cap
    # and the same reasoning: 25 MiB is what OpenAI accepts.
    max_json_body_bytes: int = 25 * 1024 * 1024

    # --- parking ---
    # When a model's only nodes have just died, hold the request this long for
    # one to come back rather than refusing it. Zero disables the lot. This is
    # bounded on purpose: the rule is "503 rather than queueing indefinitely",
    # and ten seconds is not indefinitely. A request refused by admission
    # control -- rate limited, draining, memory critical -- is never parked,
    # because that is a decision rather than an outage.
    park_grace_s: float = 10.0
    # Only park a model that was serving within this window. A model that never
    # had a live target is unknown or still launching, and both of those
    # already have an honest answer.
    park_eligible_memory_s: float = 60.0
    park_poll_interval_s: float = 0.25
    park_max_waiters: int = 256
    park_max_per_model: int = 64
    # A held request is held in memory. An enormous prompt is refused rather
    # than parked, because 256 copies of one is a different order of problem.
    park_max_body_bytes: int = 1024 * 1024

    # --- metrics ---
    metrics_interval_s: float = 1.0
    metrics_rate_window_s: float = 10.0
    metrics_queue_depth: int = 8
    # The prefix-cache scrape's own clock, deliberately ten times slower than
    # the frame it feeds. It is a blocking HTTP call per ready vLLM, and the
    # figure it produces is a windowed rate -- a shorter window would be a
    # noisier number about the same fact, bought with more requests.
    prefix_cache_interval_s: float = 10.0




def trusted_proxies(env=None) -> tuple[str, ...]:
    """``DERATE_TRUSTED_PROXIES``, parsed strictly: each entry an IP address
    or CIDR, never a catch-all.

    ``*`` or ``0.0.0.0/0`` would trust every hop and record a client-chosen
    ``X-Forwarded-For`` as the address,
    and a typo would silently match nothing. Either falsifies every ``ip`` in
    the audit, the sessions and ``requests``; both are a startup error here,
    naming the variable.
    """
    env = os.environ if env is None else env
    out: list[str] = []
    for raw in env.get("DERATE_TRUSTED_PROXIES", "").split(","):
        entry = raw.strip()
        if not entry:
            continue
        if entry == "*":
            raise ValueError("DERATE_TRUSTED_PROXIES: a catch-all network is not allowed")
        try:
            network = ipaddress.ip_network(entry, strict=True)
        except ValueError:
            raise ValueError(
                f"DERATE_TRUSTED_PROXIES: {entry!r} is not an IP address or CIDR"
            ) from None
        if network.prefixlen == 0:
            raise ValueError("DERATE_TRUSTED_PROXIES: a catch-all network is not allowed")
        out.append(entry)
    return tuple(out)


def _networks(entries: tuple[str, ...]) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    cached = _NETWORKS.get(entries)
    if cached is None:
        cached = tuple(ipaddress.ip_network(e, strict=False) for e in entries)
        _NETWORKS[entries] = cached
    return cached


_NETWORKS: dict[tuple[str, ...], tuple] = {}


def uvicorn_proxy_kwargs(env=None) -> dict:
    """How uvicorn treats ``X-Forwarded-For``/``-Proto``: never.

    uvicorn's own resolution returns the *leftmost* ``X-Forwarded-For``
    element when every hop is inside the trusted list and overwrites the
    socket's peer with it, so a client inside a trusted CIDR chose its own
    address -- loopback included, which opened first-admin setup to the LAN.
    derate resolves the address itself (``authz.forwarded_client``: right to
    left, the first untrusted hop) and keeps the socket peer beside it.
    Still validates ``DERATE_TRUSTED_PROXIES`` so a bad entry is a startup
    error: raises ``ValueError`` on an entry :func:`trusted_proxies` refuses.
    """
    trusted_proxies(env)
    return {"proxy_headers": False}
