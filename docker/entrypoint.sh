#!/usr/bin/env bash
# derate node entrypoint.
#
# Refuse bridge networking, prepare /data, then hand off to the node app.
# Every environment variable has a working default: first run needs no
# configuration, which is the whole pitch.
set -euo pipefail

export DERATE_ROLE="${DERATE_ROLE:-auto}"
export DERATE_PORT="${DERATE_PORT:-8080}"
export DERATE_AGENT_PORT="${DERATE_AGENT_PORT:-8081}"
export DERATE_DATA="${DERATE_DATA:-/data}"
# Python components read DERATE_DATA_DIR
export DERATE_DATA_DIR="${DERATE_DATA_DIR:-$DERATE_DATA}"
# DERATE_TOKEN unset means the coordinator generates one on first run and
# persists it under /data. DERATE_JOIN unset means discover over mDNS.

python3 /opt/derate/docker/preflight.py || exit 1

# deployments: the manager's records; workloads: the node agent's per-rank
# container logs; telemetry: the journal.
mkdir -p "$DERATE_DATA"/{deployments,workloads,telemetry}
export HOME="${HOME:-/root}"

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

if [ -n "${DERATE_ENTRYPOINT:-}" ]; then
    exec python3 -m "$DERATE_ENTRYPOINT"
fi

# Agents A and G provide backend.node. Until then, the placeholder keeps
# the image a real artifact: it boots, it answers /agent/health, and it says
# what is missing.
if python3 -c "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('backend.node') else 1)" 2>/dev/null; then
    exec python3 -m backend.node
fi

exec python3 /opt/derate/docker/placeholder_app.py
