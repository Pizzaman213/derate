#!/usr/bin/env bash
# A throwaway derate cluster on the real Sparks, running THIS checkout's code,
# isolated from the live :8088 coordinator. See SKILL.md beside it.
#
#   testbed.sh up                 coordinator container on $HEAD (:18690/:18691)
#   testbed.sh sync-code          copy this checkout's derate/ to $WORKER so
#                                 `join` runs the same code there (needed when
#                                 the change adds node-agent verbs)
#   testbed.sh join               worker container on $WORKER, joined to it
#   testbed.sh login              (re)sign in; done by `up` too
#   testbed.sh api METHOD PATH [JSON]
#   testbed.sh plan JSON          POST /api/plan, summarised (live verdict first)
#   testbed.sh launch JSON        POST /api/deployments, watch to ready/failed,
#                                 then compare each node's memory trough to the gate
#   testbed.sh chat MODEL [PROMPT]  one /v1 request with the bed's own key
#   testbed.sh stop DEPLOYMENT_ID
#   testbed.sh status             nodes, deployments, containers
#   testbed.sh restart            reload the checkout's Python (bind-mounted)
#   testbed.sh down               remove both containers and their volumes
#   testbed.sh stub               build the stub engine image here and load it on $WORKER
#
# TESTBED_ENGINE_IMAGE=REF at `up` points every engine (DERATE_<ENGINE>_IMAGE)
# at REF -- the stub engine, derate-local/stub-engine:latest, for a bed that
# launches every model type in seconds and infers nothing.
set -euo pipefail

HEAD=${TESTBED_HEAD:-192.168.0.172}
WORKER=${TESTBED_WORKER:-192.168.0.71}
PORT=${TESTBED_PORT:-18690}
AGENT_PORT=$((PORT + 1))
NAME=${TESTBED_NAME:-derate-testbed}
IMAGE=${TESTBED_IMAGE:-ghcr.io/pizzaman213/derate/node:prodcheck}
WORKER_IMAGE=${TESTBED_WORKER_IMAGE:-}   # default: whatever derate node image the worker already has
REPO=$(cd "$(dirname "$0")/../../.." && pwd)
# Where `sync-code` puts this checkout's `derate/` on the worker, and what
# `join` mounts over the image's own code when it is there -- so the worker
# runs the same Python as the coordinator, which a cutover that adds agent
# verbs needs (an old node image answers 404 and the launch says "update it").
WORKER_CODE=${TESTBED_WORKER_CODE:-$HOME/.cache/derate-testbed/$NAME/derate}
STATE=${TESTBED_STATE:-$HOME/.cache/derate-testbed/$NAME}
URL=http://localhost:$PORT
HF="$HOME/.cache/huggingface"
ENGINE_IMAGE=${TESTBED_ENGINE_IMAGE:-}
STUB_IMAGE=derate-local/stub-engine:latest

mkdir -p "$STATE" && chmod 700 "$STATE"
umask 077

die() { echo "testbed: $*" >&2; exit 1; }
api() {  # METHOD PATH [JSON]
  curl -sS -m "${TESTBED_TIMEOUT:-60}" -b "$STATE/cookies" -c "$STATE/cookies" \
    -X "$1" "$URL$2" -H 'content-type: application/json' -H "origin: $URL" \
    ${3:+--data "$3"}
}
wait_up() { for _ in $(seq 1 60); do curl -s -m2 "$URL/healthz" >/dev/null && return; sleep 2; done; die "no answer on $URL"; }

# The coordinator runs the image's own entrypoint. The worker is reached over
# HTTP by the node agent, so no ssh identity, rsync or nc is mounted or
# installed; what a multi-node launch needs is the docker socket and the HF
# cache at the host's own path (HF_HOME names it, as install.sh does), so the
# path the node agent hands the daemon as the model container's bind mount is
# a path the daemon can see.
#
# DERATE_AUTO_ADOPT_CONTAINERS=0: every node agent on a docker host lists
# every derate-labelled container on it, whoever launched it, so a bed left at
# the default adopted the live coordinator's model within seconds -- and
# `down`, which stops every deployment the bed holds, would then have stopped
# it. The live coordinator adopts the bed's launches the same way unless it
# runs with the same flag (SKILL.md, "Before you start").

cmd_up() {
  docker ps -a --format '{{.Names}}' | grep -qx "$NAME" && die "$NAME exists; 'restart' or 'down' first"
  local engine_env=()
  if [ -n "$ENGINE_IMAGE" ]; then
    for e in VLLM SGLANG LLAMACPP TTS; do engine_env+=(-e "DERATE_${e}_IMAGE=$ENGINE_IMAGE"); done
  fi
  docker run -d --name "$NAME" --network host --gpus all --pid=host "${engine_env[@]}" \
    --label derate.testbed="$NAME" \
    -e DERATE_ROLE=coordinator -e DERATE_PORT="$PORT" -e DERATE_AGENT_PORT="$AGENT_PORT" \
    -e DERATE_AUTO_ADOPT_CONTAINERS=0 \
    -e DERATE_DATA=/data -e DERATE_UI_DIR=/opt/derate/derate/core/frontend/dist \
    -e DERATE_IMAGE="$IMAGE" -e HOME="$HOME" -e HF_HOME="$HF" \
    -v "$NAME-data:/data" \
    -v "$REPO/derate:/opt/derate/derate:ro" \
    -v "$HF:$HF" \
    -v /var/run/docker.sock:/var/run/docker.sock \
    "$IMAGE" >/dev/null
  wait_up
  if [ ! -s "$STATE/creds" ]; then
    pw=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
    printf '%s\n' "$pw" > "$STATE/creds"
    api POST /api/setup/admin "{\"username\":\"testbed\",\"email\":\"testbed@localhost.invalid\",\"password\":\"$pw\"}" >/dev/null
  fi
  cmd_login
  echo "coordinator $NAME on $URL (code: $REPO/derate, data: volume $NAME-data${ENGINE_IMAGE:+, every engine: $ENGINE_IMAGE})"
}

cmd_login() {
  local pw code; pw=$(cat "$STATE/creds")
  code=$(curl -sS -m 20 -c "$STATE/cookies" -o /dev/null -w '%{http_code}' -X POST "$URL/api/auth/login" \
    -H 'content-type: application/json' -H "origin: $URL" \
    --data "{\"username\":\"testbed\",\"password\":\"$pw\"}")
  [ "$code" = 200 ] || die "login answered $code"
}

cmd_sync_code() {
  ssh -o BatchMode=yes "$WORKER" "mkdir -p '$WORKER_CODE' && chmod 700 '$(dirname "$WORKER_CODE")'"
  rsync -a --delete --exclude node_modules --exclude __pycache__ --exclude '*.pyc' \
    "$REPO/derate/" "$WORKER:$WORKER_CODE/"
  echo "worker code: $WORKER:$WORKER_CODE (mounted by join)"
}

cmd_join() {
  local image=$WORKER_IMAGE
  if [ -z "$image" ]; then
    image=$(ssh -o BatchMode=yes "$WORKER" "docker images --format '{{.Repository}}:{{.Tag}}' | grep -E 'derate.*/node:' | head -1")
    [ -n "$image" ] || die "no derate node image on $WORKER; set TESTBED_WORKER_IMAGE"
  fi
  local code_mount=""
  if ssh -o BatchMode=yes "$WORKER" "test -d '$WORKER_CODE/core/backend'"; then
    code_mount="-v $WORKER_CODE:/opt/derate/derate:ro"
    echo "worker runs this checkout's code from $WORKER_CODE (sync-code to refresh)"
  fi
  # A short-lived enrollment token, never the permanent cluster token. The
  # install line it comes in would create a container named `derate` on the
  # worker, which is the production one -- so only the token is used.
  api POST /api/enroll '{"auto_admit": true, "ttl_s": 900}' \
    | python3 -c 'import json,re,sys; print("DERATE_TOKEN=" + re.search(r"--token\s+(\S+)", json.load(sys.stdin)["command"]).group(1).strip("\x27\""))' \
    | ssh -o BatchMode=yes "$WORKER" "umask 077; f=\$(mktemp); cat > \$f; docker rm -f $NAME-node >/dev/null 2>&1 || true
      docker run -d --name $NAME-node --network host --gpus all --pid=host --label derate.testbed=$NAME \
        --env-file \$f -e DERATE_ROLE=worker -e DERATE_JOIN=http://$HEAD:$PORT \
        -e DERATE_PORT=$PORT -e DERATE_AGENT_PORT=$AGENT_PORT -e DERATE_DATA=/data -e DERATE_IMAGE=$image \
        -v $NAME-node:/data -v $HF:$HF -e HOME=$HOME -e HF_HOME=$HF $code_mount \
        -v /var/run/docker.sock:/var/run/docker.sock $image >/dev/null; rm -f \$f"
  for _ in $(seq 1 30); do
    api GET /api/nodes | python3 -c 'import json,sys; d=json.load(sys.stdin); d=d.get("nodes",d) if isinstance(d,dict) else d; sys.exit(0 if sum(bool(x.get("healthy")) for x in d) >= 2 else 1)' && break
    sleep 3
  done
  cmd_status nodes
}

cmd_status() {
  api GET /api/nodes | python3 -c '
import json,sys; d=json.load(sys.stdin); d=d.get("nodes",d) if isinstance(d,dict) else d
ids = [(x.get("node_id") or x["profile"]["node_id"], x.get("healthy")) for x in d]
print("nodes:", ", ".join("%s healthy=%s" % i for i in ids))'
  [ "${1:-}" = nodes ] && return
  api GET /api/deployments | python3 -c '
import json,sys; d=json.load(sys.stdin); d=d.get("deployments",d) if isinstance(d,dict) else d
for x in d: print("  ", x.get("deployment_id"), x.get("state"), x.get("model_id"), "on", x.get("node_ids"), "ctx", x.get("context_length"))'
  docker ps -a --filter label=derate.testbed="$NAME" --format '   {{.Names}} {{.Status}}'
  ssh -o BatchMode=yes "$WORKER" "docker ps -a --filter label=derate.testbed=$NAME --format '   {{.Names}} {{.Status}} (on $WORKER)'"
}

summarise_plan() {
  python3 - "$1" <<'PY'
import json, sys
d = json.load(open(sys.argv[1])); G = 2**30
if "error" in d: print("REFUSED:", d["error"].get("message")); sys.exit(0)
p = d["plan"]; f = d.get("fit_live") or d["fit"]
print(f"plan {p['kind']} tp={p['tensor_parallel']} pp={p['pipeline_parallel']} on {p['node_ids']}")
print(f"{f['verdict']} ({f.get('budget_basis')}): {f['breakdown']['total']/G:.1f} of {f['usable_per_node']/G:.1f} GiB per rank;"
      f" context {d.get('context')} x {d.get('concurrency')} seqs")
print("terms", {k: round(v / G, 2) for k, v in (f.get("terms") or {}).items()})
print("serve:", d["serve"].get("allowed"), "-", d["serve"].get("reason"))
for w in f.get("warnings", []) + d.get("resolver_warnings", []): print(" -", w)
PY
}

cmd_plan() { api POST /api/plan "$1" > "$STATE/plan.json"; summarise_plan "$STATE/plan.json"; }

# 1 Hz MemAvailable on both machines into $STATE/trace.csv: "epoch node kB".
trace() {
  local secs=$1; : > "$STATE/trace.csv"
  ssh -o BatchMode=yes "$WORKER" "n=\$(hostname); end=\$((\$(date +%s)+$secs)); while [ \$(date +%s) -lt \$end ]; do echo \"\$(date +%s) \$n \$(awk '/MemAvailable/{print \$2}' /proc/meminfo)\"; sleep 1; done" >> "$STATE/trace.csv" &
  ( n=$(hostname); end=$(( $(date +%s) + secs )); while [ "$(date +%s)" -lt "$end" ]; do
      echo "$(date +%s) $n $(awk '/MemAvailable/{print $2}' /proc/meminfo)" >> "$STATE/trace.csv"; sleep 1; done ) &
}

cmd_launch() {
  trace "${TESTBED_TRACE_S:-1800}"
  local tpids; tpids=$(jobs -p | tr '\n' ' ')
  TESTBED_TIMEOUT=900 api POST /api/deployments "$1" > "$STATE/launch.json"
  local dep; dep=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("deployment_id",""))' "$STATE/launch.json")
  if [ -z "$dep" ]; then kill $tpids 2>/dev/null || true; summarise_plan "$STATE/launch.json"; return 1; fi
  echo "launched $dep"; local last="" st
  for _ in $(seq 1 "${TESTBED_WATCH_TICKS:-180}"); do
    st=$(api GET "/api/deployments/$dep" | python3 -c 'import json,sys; d=json.load(sys.stdin); d=d.get("deployment",d); print(d.get("state"))')
    [ "$st" != "$last" ] && echo "$(date +%T) $st" && last=$st
    case $st in ready|failed|stopped) break;; esac
    sleep 10
  done
  sleep 20; kill $tpids 2>/dev/null || true
  api GET "/api/deployments/$dep" > "$STATE/deployment.json"
  python3 - "$STATE/deployment.json" "$STATE/trace.csv" <<'PY'
import collections, json, sys
d = json.load(open(sys.argv[1])); d = d.get("deployment", d); G = 2**30
f = d.get("fit") or {}
if d.get("state") != "ready":
    err = d.get("last_error") or ""
    print("last_error (tail):"); print("\n".join(err.strip().splitlines()[-25:]))
rows = collections.defaultdict(list)
for line in open(sys.argv[2]):
    try: t, n, kb = line.split(); rows[n].append((int(t), int(kb) * 1024))
    except ValueError: pass
total = (f.get("breakdown") or {}).get("total")
print(f"gate charged {total/G:.1f} GiB per rank" if total else "no fit on record")
for n, r in sorted(rows.items()):
    if not r: continue
    lo = min(r, key=lambda x: x[1])
    print(f"{n}: start {r[0][1]/G:.1f} GiB available, trough {lo[1]/G:.1f} (+{lo[0]-r[0][0]}s),"
          f" used at trough {(r[0][1]-lo[1])/G:.1f}, at end {(r[0][1]-r[-1][1])/G:.1f}")
PY
}

# A 1-day key, made once and kept 0600 in $STATE. Creating one needs the
# admin's password again (`current_password`) and an `expiry_days`.
cmd_chat() {
  if [ ! -s "$STATE/apikey" ]; then
    api POST /api/keys "{\"name\":\"testbed\",\"expiry_days\":1,\"current_password\":\"$(cat "$STATE/creds")\"}" \
      | python3 -c 'import json,sys; d=json.load(sys.stdin); s=d.get("secret_once"); sys.exit("key not made: %s" % d) if not s else print(s, end="")' \
      > "$STATE/apikey"
  fi
  curl -sS -m 300 "$URL/v1/chat/completions" -H "authorization: Bearer $(cat "$STATE/apikey")" \
    -H 'content-type: application/json' \
    --data "$(python3 -c 'import json,sys; print(json.dumps({"model": sys.argv[1], "max_tokens": 64,
      "messages": [{"role": "user", "content": sys.argv[2]}]}))' "$1" "${2:-Say hello in five words. /no_think}")" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("system_fingerprint"), "|", d["choices"][0]["message"]["content"].strip()) if "choices" in d else print(d)'
}

# The model containers run on each node's own docker, so a two-node launch
# needs the image on the worker as well; it is never pushed anywhere.
cmd_stub() {
  docker build -q -t "$STUB_IMAGE" "$REPO/tests/Drate_infrince_data/stub_engine" >/dev/null
  echo "built $STUB_IMAGE"
  if docker save "$STUB_IMAGE" | ssh -o BatchMode=yes "$WORKER" docker load >/dev/null 2>&1; then
    echo "loaded on $WORKER"
  else
    echo "not loaded on $WORKER (unreachable?): single-node launches only" >&2
  fi
}

case ${1:-} in
  up) cmd_up ;;
  join) cmd_join ;;
  sync-code) cmd_sync_code ;;
  login) cmd_login && echo "signed in" ;;
  api) shift; api "$@"; echo ;;
  plan) cmd_plan "$2" ;;
  launch) cmd_launch "$2" ;;
  chat) cmd_chat "$2" "${3:-}" ;;
  stop) api DELETE "/api/deployments/$2"; echo ;;
  status) cmd_status ;;
  restart) docker restart "$NAME" >/dev/null && wait_up && cmd_login && echo restarted ;;
  stub) cmd_stub ;;
  down)
    # The launched workloads first, through derate, so the node agents remove
    # their containers on both hosts; removing derate's own would orphan them.
    if curl -s -m2 "$URL/healthz" >/dev/null && [ -s "$STATE/creds" ] && cmd_login 2>/dev/null; then
      for d in $(api GET /api/deployments | python3 -c 'import json,sys; d=json.load(sys.stdin); d=d.get("deployments",d) if isinstance(d,dict) else d; print(" ".join(x["deployment_id"] for x in d if x.get("state") not in ("stopped","failed")))'); do
        echo "stopping $d"; TESTBED_TIMEOUT=180 api DELETE "/api/deployments/$d" >/dev/null || true
      done
    fi
    ssh -o BatchMode=yes "$WORKER" "docker rm -f $NAME-node >/dev/null 2>&1; docker volume rm $NAME-node >/dev/null 2>&1" || true
    docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm "$NAME-data" >/dev/null 2>&1 || true
    rm -rf "$STATE"; echo "removed $NAME" ;;
  *) sed -n '2,24p' "$0"; exit 2 ;;
esac
