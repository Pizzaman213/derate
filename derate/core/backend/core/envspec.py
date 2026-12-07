"""Every environment variable derate reads, once, with its default.

Environment variables are the one contract with no type and no import graph.
Nothing fails when a shell script exports one spelling and a Python module
reads another; the variable is simply absent and the default silently wins. They are also read from four languages here -- Python,
the entrypoint shell, the Dockerfile, compose -- so there has never been one
place to look up what exists.

The pair that shows why this file exists: ``docker/entrypoint.sh`` exports
``DERATE_DATA`` and every Python component reads ``DERATE_DATA_DIR``. The two
defaults coincide at ``/data``, so the split is invisible until somebody
overrides one of them and the other keeps pointing at the old estate. The
entrypoint bridges them by hand (``DERATE_DATA_DIR="${DERATE_DATA_DIR:-$DERATE_DATA}"``),
which works and is exactly the kind of bridge nobody remembers on the fifth
variable.

``tests/unit/test_single_source.py`` greps the tree for ``DERATE_*`` and fails on
anything not declared here or matched by a :data:`DYNAMIC` pattern, so a new
variable cannot arrive undocumented.

``default`` is what the reader falls back to spelled as the reader spells it.
``None`` means unset is a real answer -- an absent ``DERATE_TOKEN`` makes the
coordinator generate one, which is not the same as an empty string.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EnvVar:
    name: str
    #: The literal fallback, as written at the reading site. ``None`` when
    #: absence is itself the answer rather than a stand-in for a value.
    default: str | None
    #: The file that owns the read. Where to look when the default is wrong.
    owner: str
    note: str = ""


@dataclass(frozen=True)
class DynamicEnv:
    """A family of variables whose full name is not known until runtime."""

    prefix: str
    suffix: str
    owner: str
    note: str


def _v(name, default, owner, note=""):
    return EnvVar(name=name, default=default, owner=owner, note=note)


_DECLARED = (
    # -- identity, role and the ports ---------------------------------------
    _v("DERATE_ROLE", "auto", "derate/core/backend/cluster/registry/config.py",
       "auto | coordinator | worker; auto becomes coordinator when none is found"),
    _v("DERATE_PORT", "8080", "derate/core/backend/serving/gateway/main.py",
       "the coordinator's HTTP port; DEFAULT_COORDINATOR_PORT is the same number"),
    _v("DERATE_AGENT_PORT", "8081", "derate/core/backend/cluster/registry/agent.py",
       "the node agent's port; docker/placeholder_app.py defaults it to DERATE_PORT "
       "instead, which is a fork only reachable by running that file directly"),
    _v("DERATE_HOST", "0.0.0.0", "derate/core/backend/serving/gateway/main.py", ""),
    _v("DERATE_TOKEN", None, "derate/core/backend/cluster/registry/config.py",
       "unset: the coordinator generates one and persists it"),
    _v("DERATE_JOIN", None, "derate/core/backend/cluster/registry/config.py",
       "unset: find the coordinator over mDNS"),
    _v("DERATE_NODE_ID", None, "derate/core/backend/cluster/registry/config.py",
       "unset: derived from the hostname"),
    _v("DERATE_CLUSTER_ID", None, "derate/core/backend/cluster/registry/config.py", ""),
    _v("DERATE_BUILD", None, "derate/core/backend/core/version.py",
       "stamped into the image; absent means a source checkout"),
    _v("DERATE_IMAGE_DIGEST", None, "derate/core/backend/serving/gateway/enroll_api.py",
       "the sha256 digest this node's image was installed by; install.sh --digest sets it, and the join command then pins it"),
    _v("DERATE_ALLOW_BRIDGE", None, "derate/core/backend/cluster/registry/config.py",
       "the container refuses bridge networking unless this is set"),
    _v("DERATE_HOST_RESERVE_MIB", None, "derate/core/backend/cluster/registry/config.py",
       "absolute override, in MiB, of the unified memory left to the OS on a GB10; unset: DERATE_HOST_RESERVE_PCT of the pool"),
    _v("DERATE_HOST_RESERVE_PCT", None, "derate/core/backend/cluster/registry/config.py",
       "percent of a GB10's pool left to the OS; unset: 1"),
    _v("DERATE_GPU_RESERVE_PCT", None, "derate/core/backend/cluster/registry/config.py",
       "percent of each discrete card kept back from the planner; read by the node agent's probe; unset: 1"),

    # -- where state lives ---------------------------------------------------
    _v("DERATE_DATA_DIR", None, "derate/core/backend/core/paths.py",
       "unset: /data when writable, else the platform application-state dir"),
    _v("DERATE_DATA", "/data", "docker/entrypoint.sh",
       "SHELL ONLY. The entrypoint bridges it onto DERATE_DATA_DIR; no Python "
       "reads it. Overriding this alone moves nothing (audit defect M-17)"),
    _v("DERATE_CACHE_DIR", None, "derate/core/backend/models/resolver/cache.py",
       "also read by registry/storage.py"),
    _v("DERATE_APPS_DIR", None, "derate/core/backend/serving/apps/spec.py",
       "the built-in app catalog; absent means derate/apps beside derate/core"),
    # Literal --env-file settings for standalone_login, not coordinator activation.
    _v("DERATE_LOGIN_ENABLED", "false", "derate/core/backend/serving/apps/standalone_login.py",
       "read only from --env-file; exactly true opts into plaintext LAN app login"),
    _v("DERATE_LOGIN_APP_ID", None, "derate/core/backend/serving/apps/standalone_login.py",
       "required in an enabled wrapper env file; app-scoped session identity"),
    _v("DERATE_LOGIN_TITLE", None, "derate/core/backend/serving/apps/standalone_login.py",
       "required in an enabled wrapper env file; displayed software title"),
    _v("DERATE_LOGIN_HOST", None, "derate/core/backend/serving/apps/standalone_login.py",
       "required DNS hostname, not an IP or URL; wrapper env file only"),
    _v("DERATE_LOGIN_PORT", None, "derate/core/backend/serving/apps/standalone_login.py",
       "required public HTTP port; wrapper env file only"),
    _v("DERATE_LOGIN_UPSTREAM", None, "derate/core/backend/serving/apps/standalone_login.py",
       "required fixed http://127.0.0.1:<port> target; wrapper env file only"),
    _v("DERATE_LOGIN_USERNAME", None, "derate/core/backend/serving/apps/standalone_login.py",
       "required app-only username; wrapper env file only"),
    _v("DERATE_LOGIN_PASSWORD", None, "derate/core/backend/serving/apps/standalone_login.py",
       "required app-only password; wrapper env file only; never logged"),
    _v("DERATE_LOGIN_STATE_DIR", None, "derate/core/backend/serving/apps/standalone_login.py",
       "required absolute owned 0700 state directory; wrapper env file only"),
    _v("DERATE_UI_DIR", None, "derate/core/backend/serving/gateway/settings.py",
       "the built UI to serve; absent means the API answers and no screen does"),
    _v("DERATE_HF_CACHE", None, "derate/core/backend/cluster/registry/modelcache.py", ""),

    # -- the model resolver --------------------------------------------------
    _v("DERATE_HF_TOKEN", None, "derate/core/backend/models/resolver/hf.py", "gated repositories"),
    _v("DERATE_HF_TIMEOUT", "8.0", "derate/core/backend/models/resolver/hf.py", ""),
    _v("DERATE_RESOLVER_TTL", "24 * 3600", "derate/core/backend/models/resolver/cache.py",
       "seconds; a pinned commit sha never expires whatever this says"),
    _v("DERATE_OFFLINE", None, "derate/core/backend/models/resolver/resolver.py",
       "answer from cache and fixtures, never reach the network"),
    _v("DERATE_MODEL_DIRS", None, "derate/core/backend/models/resolver/resolver.py",
       "colon-separated directories a local model path may resolve under, "
       "beside the HF cache and the data dir; anything else is refused"),

    # -- launching -----------------------------------------------------------
    _v("DERATE_VLLM_IMAGE", None, "derate/core/backend/models/Drate_infrince/images.py",
       "a developer's override: bypasses the release catalog "
       "(engines/vllm/releases.json) and the pin (Settings -> Engines)"),
    _v("DERATE_SGLANG_IMAGE", None, "derate/core/backend/models/Drate_infrince/images.py",
       "bypasses the release catalog and the pin"),
    _v("DERATE_TTS_IMAGE", None, "derate/core/backend/models/Drate_infrince/images.py",
       "bypasses the release catalog and the pin"),
    _v("DERATE_LLAMACPP_IMAGE", None, "derate/core/backend/models/Drate_infrince/images.py",
       "bypasses the release catalog and the pin; the catalog's default is a "
       "CPU build, so a CUDA llama.cpp tag has to be named here (or pinned) to be used"),
    _v("DERATE_TTS_VOICE_DIR", None, "derate/core/backend/models/runtimes/tts.py",
       "read inside the model container, not on the node"),
    _v("DERATE_IMAGE", "ghcr.io/pizzaman213/derate/node:latest", "install.sh",
       "the image this node was installed from; install.sh passes it into the container and Settings -> Update (derate/core/backend/core/update.py) derives the main/dev channel from it"),
    _v("DERATE_ENTRYPOINT", None, "docker/entrypoint.sh", ""),

    _v("DERATE_NCCL_ENV", None, "derate/core/backend/models/deploy/manager.py",
       "NAME=VALUE,... rendered into a multi-rank launch's recipe env: block. "
       "Every name is checked against the image's own NCCL_TUNABLES first, "
       "because NCCL ignores an unknown one silently. No default on purpose: "
       "nothing has measured a collective on this fabric, and NCCL already "
       "picks a protocol by message size. See tests/nccl_sweep.py"),

    # -- the interconnect measurement ---------------------------------------
    _v("DERATE_MPIRUN", None, "derate/core/backend/cluster/links/measure.py", ""),
    _v("DERATE_NCCL_AUTOCALIBRATE", "1", "derate/core/backend/cluster/links/service.py",
       "0 stops a link measurement also calibrating a never-calibrated pair. "
       "Calibration costs one two-rank collective per candidate setting and "
       "runs only when nothing is stored for that pair and image, so it is "
       "once per pair per image rather than per measurement"),
    _v("DERATE_NCCL_MASTER", "127.0.0.1", "tests/nccl_sweep.py",
       "rendezvous address for the two-rank collective harness"),
    _v("DERATE_NCCL_PORT", "29555", "tests/nccl_sweep.py",
       "rendezvous port for the same; not a served port"),
    _v("DERATE_MPIRUN_ARGS", "", "derate/core/backend/cluster/links/measure.py", ""),
    _v("DERATE_NCCL_TESTS_DIR", None, "derate/core/backend/cluster/links/measure.py", ""),

    # -- providers -----------------------------------------------------------
    _v("DERATE_PULL_HEADROOM", "0.8", "derate/core/backend/serving/providers/config.py", ""),
    _v("DERATE_AUTO_ADOPT_RUNTIMES", "1", "derate/core/backend/serving/gateway/settings.py",
       "0 disables the background scan that registers a detected external "
       "runtime (e.g. Ollama) as a provider without a human clicking Adopt; "
       "the manual POST /api/nodes/{id}/runtime route is unaffected either way"),
    _v("DERATE_AUTO_ADOPT_CONTAINERS", "1", "derate/core/backend/serving/gateway/settings.py",
       "0 disables the background scan that reconstructs a deployment record "
       "for a derate-launched container running with no matching record in "
       "the deployment store"),

    # -- the shell on a node -------------------------------------------------
    _v("DERATE_SHELL", "0", "derate/core/backend/cluster/registry/shell_config.py",
       "off unless explicitly enabled"),
    _v("DERATE_SHELL_KEY", "", "derate/core/backend/cluster/registry/shell_config.py", ""),
    _v("DERATE_SHELL_ORIGINS", "", "derate/core/backend/cluster/registry/shell_config.py", ""),
    _v("DERATE_SHELL_IDLE_S", "1800", "derate/core/backend/cluster/registry/shell_config.py", ""),
    _v("DERATE_SHELL_BINARY", "DEFAULT_SHELL", "derate/core/backend/cluster/registry/shell_config.py", ""),
    _v("DERATE_SHELL_SESSION", None, "derate/core/backend/cluster/registry/shell.py",
       "set by the server into the session it spawns; not operator-facing"),

    # -- telemetry -----------------------------------------------------------
    _v("DERATE_TELEMETRY", "1", "derate/core/backend/cluster/telemetry/config.py",
       "0 switches metrics, events and log capture off; /v1 request rows and "
       "access rows are evidence and are still recorded"),
    _v("DERATE_TELEMETRY_SHIP_INTERVAL_S", "5", "derate/core/backend/cluster/telemetry/config.py", ""),
    _v("DERATE_TELEMETRY_RETENTION_DAYS", "30", "derate/core/backend/cluster/telemetry/config.py", ""),
    _v("DERATE_REQUESTS_RETENTION_DAYS", "90", "derate/core/backend/cluster/telemetry/config.py",
       "days the archive keeps requests and access rows; not scaled by "
       "DERATE_TELEMETRY_RETENTION_DAYS"),
    _v("DERATE_TELEMETRY_MAX_BYTES", None, "derate/core/backend/cluster/telemetry/config.py", ""),
    _v("DERATE_TELEMETRY_LOG_LEVEL", "LOG_SHIP_LEVEL", "derate/core/backend/cluster/telemetry/config.py", ""),
    _v("DERATE_TELEMETRY_QUIET_LOGGERS", None, "derate/core/backend/cluster/telemetry/config.py", ""),
    _v("DERATE_LOG_LEVEL", "INFO", "derate/core/backend/serving/gateway/main.py", ""),

    # -- the log folder ------------------------------------------------------
    _v("DERATE_LOG_DIR", None, "derate/core/backend/core/paths.py",
       "where node.log, proxy.log and audit/ are written; unset means "
       "<data dir>/logs, which is on the volume and survives docker rm"),
    _v("DERATE_LOG_FILES", "1", "derate/core/backend/core/logfiles.py",
       "0 to write no files at all -- stderr and the telemetry journal are "
       "unaffected either way"),
    _v("DERATE_LOG_MAX_BYTES", "LOG_MAX_BYTES", "derate/core/backend/core/logfiles.py",
       "rotation size, per file"),
    _v("DERATE_LOG_BACKUPS", "LOG_BACKUPS", "derate/core/backend/core/logfiles.py",
       "rotated files kept, per file"),

    # -- the gateway ---------------------------------------------------------
    _v("DERATE_ALLOWED_ORIGINS", "", "derate/core/backend/serving/gateway/settings.py", ""),
    _v("DERATE_API_TOKEN", None, "derate/core/backend/serving/gateway/settings.py",
       "opt-in bearer token gating /api (see gateway/auth.py); unset is a no-op"),
    _v("DERATE_TRUSTED_PROXIES", "", "derate/core/backend/serving/gateway/settings.py",
       "comma-separated IPs/CIDRs allowed to set X-Forwarded-For/-Proto; "
       "empty = proxy headers ignored and the peer address is the client"),
    _v("DERATE_PUBLIC_ORIGIN", "", "derate/core/backend/serving/gateway/settings.py",
       "the origin browsers use when a TLS terminator fronts the gateway, "
       "e.g. https://derate.example; drives the cookie's Secure flag and CSRF"),
    _v("DERATE_EDGE_PORT", "", "derate/core/backend/serving/gateway/settings.py",
       "second listener for a WAN edge (cloudflared): answers /v1/** only, "
       "takes the client address from DERATE_EDGE_CLIENT_HEADER, forces https; "
       "unset = no edge socket"),
    _v("DERATE_EDGE_HOST", "127.0.0.1", "derate/core/backend/serving/gateway/settings.py",
       "address the edge socket binds; loopback when cloudflared runs on this "
       "host, the docker bridge address when it is a container"),
    _v("DERATE_EDGE_CLIENT_HEADER", "cf-connecting-ip", "derate/core/backend/serving/gateway/settings.py",
       "header naming the real client on an edge connection; a request without "
       "a valid IP in it is refused 400"),

    # -- the audit trail -----------------------------------------------------
    _v("DERATE_AUDIT_SINK", "", "derate/core/backend/access/auditlog.py",
       "remote copy of every audit row: udp://host:port or tcp://host:port "
       "(RFC 5424 syslog), http(s)://... (NDJSON POST); empty = no remote copy"),
    _v("DERATE_AUDIT_SINK_TOKEN", "", "derate/core/backend/access/auditlog.py",
       "bearer token sent to an http(s) audit sink; never rendered"),
    _v("DERATE_AUDIT_LOG_DAYS", "400", "derate/core/backend/access/auditlog.py",
       "days of logs/audit/*.jsonl kept on disk"),
    _v("DERATE_TTS_API_KEY", None, "derate/core/backend/models/runtimes/tts.py",
       "set by the recipe: the bearer the tts runtime requires on /v1; "
       "unset means the runtime answers unauthenticated"),
    _v("DERATE_NODE_IFACE", None, "derate/core/backend/models/Drate_infrince/host.py",
       "never set by anyone: `${DERATE_NODE_IFACE}` is the placeholder value a "
       "WorkloadStart's env carries, which the node agent replaces with the name "
       "of the interface carrying its own address before the container starts"),
    _v("DERATE_ELECTRICITY_RATE", "0", "derate/core/backend/serving/gateway/main.py",
       "currency per kWh; 0 means the spend screen shows no power cost"),
    _v("DERATE_INSTALL_SH", None, "derate/core/backend/serving/gateway/enroll_api.py",
       "override the installer script the coordinator serves"),
    _v("DERATE_GATEWAY", None, "derate/core/frontend/vite.config.ts",
       "dev server only: which coordinator `npm run dev` proxies to"),

    # -- tests, harnesses and verifiers -------------------------------------
    _v("DERATE_TEST_NETWORK", None, "tests/unit/test_resolver.py",
       "opt in to tests that reach HuggingFace"),
    _v("DERATE_LOAD_LOGS", None, "tests/load/harness.py", ""),
    _v("DERATE_API_KEY", "", "tests/load/loadtest.py", ""),
    _v("DERATE_BASE_URL", "http://localhost:8088", "tests/load/loadtest.py", ""),
    _v("DERATE_CHECK_ORIGIN", "http://localhost:8088", "derate/core/frontend/src/**/*.check.mjs",
       "which coordinator the live-API verifiers talk to"),
    _v("DERATE_CHECK_STRICT", None, "derate/core/frontend/check.mjs",
       "1 makes an unmet requirement a failure rather than its own column, "
       "which is the mode for a box where the coordinator is actually up"),
    _v("DERATE_CHECK_BROWSER", None, "derate/core/frontend/src/check/browser.mjs",
       "an explicit Chromium path, for a machine whose Playwright cache is "
       "somewhere the finder does not look"),
    _v("DERATE_CHECK_ADMIN_USER", "", "derate/core/frontend/src/check/auth.mjs",
       "the admin the live-API verifiers log in as; the gateway answers /api "
       "only to a session"),
    _v("DERATE_CHECK_ADMIN_PASSWORD", "", "derate/core/frontend/src/check/auth.mjs",
       "that admin's password"),
    _v("DERATE_CHECK_API_KEY", "", "derate/core/frontend/src/check/auth.mjs",
       "a derate- key for verifiers that call /v1 directly"),
    _v("DERATE_GALLERY_ONLY", None, ".omp/tests/ui/layout.check.mjs",
       "comma-separated component names; run.mjs sets it to scope the gallery "
       "layout matrix to the components a ui:check path names"),
    _v("DERATE_TTS_DEFAULT_VOICES", "1", "derate/core/backend/models/runtimes/tts.py",
       "0 leaves an empty voice directory empty instead of fetching a "
       "starter library"),
    _v("DERATE_E2E_ORIGIN", "http://localhost:8088", "tests/unit/test_gateway.py",
       "which coordinator the audio round trip launches real models on"),
    _v("DERATE_TEST_AUDIO", None, "tests/unit/test_gateway.py",
       "cache the tts runtime's reference clip here, so rerunning the "
       "transcription half does not launch the speech model again"),
)

VARIABLES: dict[str, EnvVar] = {v.name: v for v in _DECLARED}

#: Families whose full name is only known at runtime. A grep finds instances of
#: these -- `DERATE_OPENROUTER_API_KEY`, `DERATE_DATAPLANE_SPARK_01` -- which are
#: values somebody configured, not variables this project declares.
DYNAMIC: tuple[DynamicEnv, ...] = (
    DynamicEnv(
        prefix="DERATE_APP_",
        suffix="_IMAGE",
        owner="derate/core/backend/serving/apps/spec.py",
        note=(
            "replaces the image an app's app.yaml names, keyed by the app id upper-cased "
            "with - as _ (DERATE_APP_HERMES_IMAGE)"
        ),
    ),
    DynamicEnv(
        prefix="DERATE_",
        suffix="_API_KEY",
        owner="derate/core/backend/serving/providers/service.py",
        note=(
            "a minted provider key reference: MINTED_REF_SUFFIX. The name is the "
            "provider's, the value is the key, and neither is ever rendered"
        ),
    ),
    DynamicEnv(
        prefix="DERATE_DATAPLANE_",
        suffix="",
        owner="derate/core/backend/cluster/links/service.py",
        note="per-node data-plane address override, keyed by node id",
    ),
    DynamicEnv(
        prefix="DERATE_SECRET_",
        suffix="",
        owner="derate/core/backend/serving/providers/state/secrets.py",
        note=(
            "an operator-provided provider key a provider's api_key_ref may "
            "name; no other environment variable is ever resolved as a key"
        ),
    ),
)


def is_declared(name: str) -> bool:
    """Whether *name* is a variable this project knows about.

    A name that *is* one of the :data:`DYNAMIC` prefixes counts: that is the
    literal a call site builds a real name out of
    (``f"DERATE_DATAPLANE_{key}"``), not a variable anybody sets.
    """
    if name in VARIABLES:
        return True
    for d in DYNAMIC:
        if name == d.prefix or name == d.prefix.rstrip("_"):
            return True
        if (
            name.startswith(d.prefix)
            and name.endswith(d.suffix)
            and len(name) > len(d.prefix) + len(d.suffix)
        ):
            return True
    return False
