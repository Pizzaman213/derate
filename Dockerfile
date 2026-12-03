# derate/node -- one image, every machine, role resolved at runtime.
#
# There is no separate coordinator image and no separate worker image. The
# first container to come up becomes the coordinator and serves the UI on
# :8080; the rest find it over mDNS and join. Same command everywhere:
#
#     docker run --network host --gpus all --pid=host -v derate:/data ghcr.io/pizzaman213/derate/node
#
# Build both architectures or the heterogeneous case does not work: GB10 is
# arm64, the workstation is usually amd64. See docker/build.sh.

# ---------------------------------------------------------------------------
# Stage 1: the UI bundle. Built here so the API and the UI ship from the same
# origin -- no CORS, no second service. Skipped entirely when derate/core/frontend/ is absent,
# which is how this builds before Agent H lands.
# ---------------------------------------------------------------------------
# --platform=$BUILDPLATFORM: the bundle is static files, identical for every
# target arch, so it is built once natively instead of once per platform --
# and the emulated half of a multi-arch build never runs npm at all.
#
# Bases are pinned by digest (the multi-arch index, so both platforms resolve
# from it), resolved 2026-11-18 with `docker buildx imagetools inspect`. The
# tag stays for the reader; the digest is what is pulled. Bump both together.
FROM --platform=$BUILDPLATFORM node:22-slim@sha256:e9f565d32859f0cbfb52125eafe8be39390f24dac302dc3cdf566e8ba3ab21ee AS ui
# SKIP_UI=1 builds the image without the UI. For iterating on the container
# itself while Agent H's tree is mid-edit; a release build never sets it,
# because a UI that does not compile should fail the image, loudly.
ARG SKIP_UI=0
WORKDIR /src
# Only what the UI build reads: derate/core/frontend/ and the design/chart pack it imports from.
COPY derate/core/frontend/ /src/derate/core/frontend/
COPY .omp/ /src/.omp/
RUN mkdir -p /ui-dist \
 && if [ "$SKIP_UI" = "1" ] || [ ! -f derate/core/frontend/package.json ]; then \
        echo '<!doctype html><meta charset=utf-8><title>derate</title>' > /ui-dist/index.html ; \
        echo '<p>UI not built into this image.' >> /ui-dist/index.html ; \
    else \
        (cd .omp/charts && npm ci --no-audit --no-fund) \
     && cd derate/core/frontend \
     && npm ci --no-audit --no-fund \
     && npm run build \
     && cp -r dist/. /ui-dist/ ; \
    fi

# ---------------------------------------------------------------------------
# Stage 2: python dependencies, into a venv we copy wholesale.
# ---------------------------------------------------------------------------
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS deps

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# requirements.lock, not requirements.txt: every transitive pinned with its
# sha256, so two builds of one commit install the same bytes and a swapped
# wheel on the index fails the install. sparkrun is in the lock like everything
# else (pinned in requirements.txt), so this is the only install: a second,
# unlocked one could upgrade a locked package to satisfy its own ranges.
COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock \
 && python -m pip uninstall -y pip
# pip leaves the venv once it has done its job. Nothing at runtime installs a
# package -- not derate, not sparkrun (its one mention of pip is a help string)
# -- so shipping it is only shipping pip's own CVEs.

# ---------------------------------------------------------------------------
# Stage 3: the runtime image.
# ---------------------------------------------------------------------------
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

# openssh-client: sparkrun drives the cluster over SSH.
# git: sparkrun's recipe registry is a git clone and its RegistryManager shells
#      out to the binary -- ensure_initialized() -> update() -> _clone_or_pull()
#      -> subprocess.run(["git", ...]). Without it every launch from inside this
#      image dies with FileNotFoundError: 'git' before it has read a recipe,
#      which is a traceback about subprocess rather than about a missing
#      package. It is only invisible when derate runs from a checkout, where
#      the developer's machine has git and the registry is already cloned.
# iproute2: interface inspection for the host-networking preflight and for
#           reporting ConnectX-7 topology.
# curl: the container healthcheck, and sparkrun's own model_sync.sh and
#       nv_monitor_wrapper.sh, which it runs locally rather than over SSH when
#       the target host is this one.
# rsync, netcat-openbsd: the same local-instead-of-SSH rule, on a multi-node
#       launch whose head is this machine. sparkrun distributes weights with
#       rsync, and waits for the head's torch-distributed master port with
#       `nc -z localhost 25000` -- run HERE, not on the host, so without `nc`
#       the wait fails for 120 s while vLLM is listening on 25000, and the
#       launch reports "Head node failed to become ready". Found on a
#       containerized coordinator; a coordinator run from a checkout uses the
#       host's own binaries and never sees either gap.
#
# `apt-get upgrade` first: the base image is rebuilt on its own schedule, and
# a Debian security fix published since then (zlib1g, apt) otherwise waits for
# it. This layer already resolves to whatever is current, so the upgrade costs
# no reproducibility it had.
#
# APT_REFRESH busts this layer: CI builds with `cache-from: type=gha`, and a
# cached layer never resolves packages again -- krb5 (pulled in by the
# installs below) sat at deb13u1 after deb13u2 shipped and the scan failed on
# it. The workflows pass the UTC day, so the layer re-resolves at most once a
# day. Unset locally, which caches as before. A fix Debian ships after the
# day's first CI build is picked up the next UTC day; re-running a workflow
# the same day reuses the same layer.
#
# The base image's own pip goes too, for the reason given in the deps stage.
ARG APT_REFRESH=""
RUN : "apt refresh ${APT_REFRESH}" \
 && apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends \
      openssh-client \
      git \
      iproute2 \
      curl \
      rsync \
      netcat-openbsd \
      ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y pip

# The docker CLI -- the client only, never the daemon. sparkrun starts the
# runtime container by running `docker` itself: containers/registry.py asks
# `docker image inspect` whether the image is here before it pulls, and
# orchestration/executor_docker.py builds the `docker run` for the model. A
# node without this binary clears every gate, plans, writes a recipe, and dies
# in subprocess with FileNotFoundError: 'docker' at [3/6] Distributing
# resources -- which is what happened on every launch from a containerized node
# until this layer existed.
#
# The client talks to the HOST's daemon over the socket install.sh mounts, so
# the container it starts is a sibling on the host, not a child here. Nothing
# in this image runs containers itself.
#
# Debian's docker.io is the wrong package for that: 32 MB down, 128 MB
# installed, and most of it is the daemon and containerd, which this image must
# never start. The upstream static bundle is one binary, extracted alone --
# 40 MB on disk, ~18 MB in the layer.
#
# Pinned, and pinned for its Go toolchain rather than to the fleet's daemons.
# The binary statically links Go's stdlib, so its crypto/tls, net/http and
# x509 are whatever Go it was built with: 29.2.1 (go1.25.6) carried 43
# stdlib CVEs, one critical, into this image. 29.10.0 is built with go1.27.4.
# The CLI negotiates the API version down to whatever daemon answers, so the
# fleet's 29.2.1 daemons are unaffected. Re-scan the image when bumping.
#
# Checksummed, because the image runs this binary against the host's docker
# socket. Docker publishes no checksum file for the static bundles; these were
# taken 2026-11-19 from both docker-29.10.0.tgz downloads. Bump all three
# together.
ARG DOCKER_CLI_VERSION=29.10.0
ARG DOCKER_CLI_SHA256_AMD64=7c1ebadc65c716cdc6d35fc78759ed0e4317debf43c21dd12f066f2006999def
ARG DOCKER_CLI_SHA256_ARM64=6e5159e8b5615e0c0c2954a2a1a2a12bc65f5d9b603595dba24a10cb367408cd
ARG TARGETARCH
RUN set -eux; \
    case "$TARGETARCH" in \
      amd64) arch=x86_64;  sum="$DOCKER_CLI_SHA256_AMD64" ;; \
      arm64) arch=aarch64; sum="$DOCKER_CLI_SHA256_ARM64" ;; \
      *) echo "no static docker CLI is published for $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL "https://download.docker.com/linux/static/stable/$arch/docker-${DOCKER_CLI_VERSION}.tgz" \
      -o /tmp/docker-cli.tgz; \
    echo "$sum  /tmp/docker-cli.tgz" | sha256sum -c -; \
    tar -xzf /tmp/docker-cli.tgz -C /usr/local/bin --strip-components=1 docker/docker; \
    rm /tmp/docker-cli.tgz; \
    docker --version

COPY --from=deps /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/root

WORKDIR /opt/derate
# derate/core/ is the source root: the package is `backend`, so PYTHONPATH names it,
# and the tree keeps the repo's depth -- enroll_api finds /opt/derate/install.sh
# and contracts/document.py finds docs/ by counting parents from __file__.
COPY derate/core/backend/ /opt/derate/derate/core/backend/
# The built-in app catalog, data beside core/: serving/apps/spec.py finds it by
# counting parents, so it keeps the repo's depth too.
COPY derate/apps/ /opt/derate/derate/apps/
COPY docker/ /opt/derate/docker/
# The coordinator serves these exact bytes at GET /install.sh, so every node
# after the first installs from the cluster it is joining rather than from the
# internet. Same file the repo's raw URL hands the first node.
COPY install.sh /opt/derate/install.sh
COPY --from=ui /ui-dist /opt/derate/derate/core/frontend/dist
ENV PYTHONPATH=/opt/derate/derate/core \
    DERATE_UI_DIR=/opt/derate/derate/core/frontend/dist
# The UI lived at /opt/derate/ui/dist until 2026-11-30, and every node already
# deployed updates itself with ITS OWN update.py, which forwards the old image's
# baked DERATE_UI_DIR into the new container (core/update.py's _IMAGE_OWNED_ENV
# drops it from here on, but an old updater cannot be patched). Without this
# link that update comes up serving 404 on every screen.
RUN mkdir -p /opt/derate/ui && ln -s /opt/derate/derate/core/frontend/dist /opt/derate/ui/dist

# What the NVIDIA container runtime reads when it is the default runtime, so
# that a host configured that way needs no --gpus on the command line. It is
# inert everywhere else.
#
# `utility` and not `compute`: that capability set is nvidia-smi and NVML and
# nothing more, which is the whole of what this image does with a GPU. It
# probes and it samples; it never runs a model. Asking for the CUDA runtime
# would inject libraries nothing here links against.
ENV NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=utility

# Every one of these has a working default, so first run needs no configuration.
ENV DERATE_ROLE=auto \
    DERATE_PORT=8080 \
    DERATE_AGENT_PORT=8081 \
    DERATE_DATA=/data
# DERATE_TOKEN: unset -> the coordinator generates and persists one.
# DERATE_JOIN:  unset -> discover the coordinator over mDNS.

# Cluster token, node registry, link measurements, deployment records,
# resolved-shape cache, synthesized recipes, sparkrun job metadata.
VOLUME ["/data"]

# Documentation only -- host networking ignores published ports, and this
# container refuses to start on a bridge.
EXPOSE 8080 8081

# /agent/health exists in both roles. Never health check /api/cluster: it is
# coordinator-only and would mark every worker unhealthy.
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${DERATE_AGENT_PORT:-8081}/agent/health" \
   || curl -fsS "http://127.0.0.1:${DERATE_PORT:-8080}/agent/health" \
   || exit 1

# The build this image was made from, and the LAST thing this stage does.
#
# Position is load-bearing rather than tidy. The value changes on every commit,
# and BuildKit chains cache keys through the image config, so an ENV set before
# the apt layer and the docker CLI download would miss both on every build --
# 40 MB re-fetched through QEMU for arm64 to record a twelve-character string.
# At the end it invalidates nothing but itself.
#
# Empty on a plain `docker build`, which is honest: derate/core/backend/core/version.py
# renders that as "an unidentified build" rather than inventing one.
# docker/build.sh passes it, and so does .github/workflows/publish-image.yml --
# .dockerignore drops .git, so an unstamped image has no second source to fall
# back to and every published node reads as unidentified.
ARG DERATE_BUILD=""

LABEL org.opencontainers.image.title="derate/node" \
      org.opencontainers.image.description="Derate node: agent, coordinator, gateway, UI" \
      org.opencontainers.image.source="https://github.com/Pizzaman213/derate" \
      org.opencontainers.image.revision="${DERATE_BUILD}"

# Read by backend.core.version.build_id() and reported on /agent/profile and
# /agent/health, so a node running an old image can be told apart from a node
# whose hardware genuinely cannot be identified. Those two used to render
# identically, which is how a working Raspberry Pi came to read as a fault.
ENV DERATE_BUILD="${DERATE_BUILD}"

ENTRYPOINT ["/opt/derate/docker/entrypoint.sh"]
