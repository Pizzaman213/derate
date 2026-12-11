#!/usr/bin/env bash
# A throwaway derate coordinator ON the RTX 3090 rig, running THIS checkout's
# code, driven from a Spark through an ssh tunnel. See SKILL.md ("The 3090 bed").
#
#   bed3090.sh up      copy derate/ over, start the container, tunnel :18740, make the admin
#   bed3090.sh sync    copy derate/ again and restart the container (after a code change)
#   bed3090.sh down    remove the container and its volume, close the tunnel
#
# Then drive it with testbed.sh as any bed (plan, launch, chat, stop, api):
#   TESTBED_NAME=derate-planner-bed TESTBED_PORT=18740 .omp/skills/derate-testbed/testbed.sh plan '{...}'
# (`launch`'s memory trace reads the Sparks, not the 3090: read the 3090's own
#  memory with `ssh 3090-lan nvidia-smi --query-compute-apps=pid,used_memory --format=csv`.)
#
# The rig's firewall admits the Spark only on known ports, so a 3090 worker
# cannot be probed back by a Spark coordinator: the whole bed runs there.
# It never touches the operator's `derate` node container or `isaac-sim`.
set -euo pipefail

HOST=${BED3090_HOST:-3090-lan}
NAME=${BED3090_NAME:-derate-planner-bed}
PORT=${BED3090_PORT:-18740}
NODE_IMAGE=${BED3090_IMAGE:-derate/node:local}   # the newest derate node image on the rig
REPO=$(cd "$(dirname "$0")/../../.." && pwd)
STATE=${TESTBED_STATE:-$HOME/.cache/derate-testbed/$NAME}
REMOTE_CODE=".cache/$NAME/derate"   # under the rig's $HOME

die() { echo "bed3090: $*" >&2; exit 1; }

copy_code() {
  ssh -o BatchMode=yes "$HOST" "mkdir -p '$REMOTE_CODE'"
  rsync -a --delete --exclude node_modules --exclude __pycache__ "$REPO/derate/" "$HOST:$REMOTE_CODE/"
}

# DERATE_ENTRYPOINT=backend.node: the rig's node image predates derate/core and
# would run its baked code. Auto-adopt off, or the bed adopts the operator's
# containers. No DERATE_VLLM_IMAGE: a launch proves the catalog's default.
start() {
  ssh -o BatchMode=yes "$HOST" "H=\$HOME; docker rm -f $NAME >/dev/null 2>&1 || true
    docker run -d --name $NAME --network host --pid=host --gpus all --label derate.testbed=$NAME \
      -e DERATE_ROLE=coordinator -e DERATE_PORT=$PORT -e DERATE_AGENT_PORT=$((PORT + 1)) \
      -e DERATE_DATA=/data -e DERATE_UI_DIR=/opt/derate/derate/core/frontend/dist \
      -e DERATE_IMAGE=$NODE_IMAGE -e DERATE_AUTO_ADOPT_CONTAINERS=0 -e DERATE_ENTRYPOINT=backend.node \
      -e PYTHONPATH=/opt/derate/derate/core -e HF_HOME=\$H/.cache/huggingface \
      -v $NAME-data:/data -v \$H/$REMOTE_CODE:/opt/derate/derate:ro \
      -v \$H/.cache/huggingface:\$H/.cache/huggingface -v /var/run/docker.sock:/var/run/docker.sock \
      $NODE_IMAGE >/dev/null
    for i in \$(seq 1 60); do curl -sf -m2 http://127.0.0.1:$PORT/healthz >/dev/null && exit 0; sleep 2; done
    docker logs --tail 20 $NAME 2>&1 | cut -c1-220; exit 1"
}

tunnel_pid() { pgrep -f "ssh -f -N -o ExitOnForwardFailure=yes -L $PORT:127.0.0.1:$PORT $HOST" || true; }

tunnel() {
  [ -n "$(tunnel_pid)" ] || ssh -f -N -o ExitOnForwardFailure=yes -L "$PORT:127.0.0.1:$PORT" "$HOST"
}

# The admin's password goes 0600 into $STATE/creds, where testbed.sh reads it,
# and is never printed.
admin() {
  mkdir -p "$STATE" && chmod 700 "$STATE"
  # A password left from an earlier bed is no use to a fresh volume: ask the
  # coordinator whether an admin exists rather than trusting the file.
  curl -s -m5 "http://localhost:$PORT/api/auth/state" | grep -q '"admin_exists":true' && return
  python3 - "$STATE/creds" "http://localhost:$PORT" <<'PY'
import json, os, secrets, sys, urllib.request
path, url = sys.argv[1], sys.argv[2]
pw = secrets.token_urlsafe(18)
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, (pw + "\n").encode()); os.close(fd)
body = json.dumps({"username": "testbed", "email": "testbed@localhost.invalid", "password": pw}).encode()
req = urllib.request.Request(url + "/api/setup/admin", data=body, method="POST",
                             headers={"content-type": "application/json", "origin": url})
urllib.request.urlopen(req, timeout=30)
PY
}

case "${1:-}" in
  up)
    copy_code && start && tunnel && admin
    TESTBED_NAME=$NAME TESTBED_PORT=$PORT "$REPO/.omp/skills/derate-testbed/testbed.sh" login
    # Past the first-run wizard, or every screen opens on it (screenshots too).
    TESTBED_NAME=$NAME TESTBED_PORT=$PORT "$REPO/.omp/skills/derate-testbed/testbed.sh" api POST /api/setup/complete >/dev/null
    echo "3090 bed $NAME on http://localhost:$PORT (state: $STATE)" ;;
  sync)
    copy_code && start && tunnel
    TESTBED_NAME=$NAME TESTBED_PORT=$PORT "$REPO/.omp/skills/derate-testbed/testbed.sh" login ;;
  down)
    # Stop the bed's own deployments through derate first, so its node agent
    # removes their containers; the operator's are never named here.
    if [ -s "$STATE/creds" ] && curl -sf -m2 "http://localhost:$PORT/healthz" >/dev/null; then
      T="$REPO/.omp/skills/derate-testbed/testbed.sh"
      live=$(TESTBED_NAME=$NAME TESTBED_PORT=$PORT "$T" api GET /api/deployments | python3 -c '
import json, sys
rows = json.load(sys.stdin)
rows = rows.get("deployments", rows) if isinstance(rows, dict) else rows
print(" ".join(r["deployment_id"] for r in rows if r.get("state") not in ("stopped", "failed")))')
      for d in $live; do TESTBED_NAME=$NAME TESTBED_PORT=$PORT "$T" stop "$d"; done
      [ -z "$live" ] || sleep 20
    fi
    ssh -o BatchMode=yes "$HOST" "docker rm -f $NAME >/dev/null 2>&1 || true; docker volume rm $NAME-data >/dev/null 2>&1 || true"
    pid=$(tunnel_pid); [ -z "$pid" ] || kill $pid
    rm -rf "$STATE"
    echo down ;;
  *) die "usage: bed3090.sh up|sync|down" ;;
esac
