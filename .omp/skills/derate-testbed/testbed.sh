#!/usr/bin/env bash
# A throwaway derate cluster on the real Sparks, running THIS checkout's code,
# isolated from the live :8088 coordinator. See SKILL.md beside it.
#
#   testbed.sh up                 coordinator container on $HEAD (:18690/:18691)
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
set -euo pipefail

HEAD=${TESTBED_HEAD:-192.168.0.172}
WORKER=${TESTBED_WORKER:-192.168.0.71}
SSH_USER=${TESTBED_SSH_USER:-$(id -un)}
PORT=${TESTBED_PORT:-18690}
AGENT_PORT=$((PORT + 1))
NAME=${TESTBED_NAME:-derate-testbed}
IMAGE=${TESTBED_IMAGE:-ghcr.io/pizzaman213/derate/node:prodcheck}
WORKER_IMAGE=${TESTBED_WORKER_IMAGE:-}   # default: whatever derate node image the worker already has
REPO=$(cd "$(dirname "$0")/../../.." && pwd)
STATE=${TESTBED_STATE:-$HOME/.cache/derate-testbed/$NAME}
URL=http://localhost:$PORT
HF="$HOME/.cache/huggingface"

mkdir -p "$STATE" && chmod 700 "$STATE"
umask 077

die() { echo "testbed: $*" >&2; exit 1; }
api() {  # METHOD PATH [JSON]
  curl -sS -m "${TESTBED_TIMEOUT:-60}" -b "$STATE/cookies" -c "$STATE/cookies" \
    -X "$1" "$URL$2" -H 'content-type: application/json' -H "origin: $URL" \
    ${3:+--data "$3"}
}
wait_up() { for _ in $(seq 1 60); do curl -s -m2 "$URL/healthz" >/dev/null && return; sleep 2; done; die "no answer on $URL"; }

# The coordinator's wrapper fixes the three things the documented container
# cannot do for a multi-node launch (docker/README.md's run line):
#  - ssh refuses a ~/.ssh owned by uid 1000 when run as root, and would log in
#    as root: copy it in root-owned, with `User $SSH_USER` for every host
#    (sparkrun also dials the hosts' IB addresses, so `Host *`).
#  - images built before the Dockerfile added them have no rsync (sparkrun
#    distributes weights with it) and no nc (it waits for the head's master
#    port with `nc -z localhost 25000`, run locally when the head is here).
#  - sparkrun derives every cache path from $HOME, locally AND on the hosts it
#    rsyncs to: as /root it downloads into the container's writable layer and
#    asks the hosts' user to write under /root. So HOME is the host user's
#    (ssh still reads /root/.ssh: it uses the passwd entry, not $HOME).
WRAPPER='set -e
rm -rf /root/.ssh && cp -a /host-ssh /root/.ssh && chown -R root:root /root/.ssh && chmod 700 /root/.ssh
{ printf "Host *\n  User %s\n\n" "$TESTBED_SSH_USER"; cat /host-ssh/config 2>/dev/null || true; } > /root/.ssh/config
chmod 600 /root/.ssh/* 2>/dev/null || true
{ command -v rsync && command -v nc; } >/dev/null || { apt-get update -qq >/dev/null && apt-get install -y -qq rsync netcat-openbsd >/dev/null; }
exec /opt/derate/docker/entrypoint.sh'

cmd_up() {
  docker ps -a --format '{{.Names}}' | grep -qx "$NAME" && die "$NAME exists; 'restart' or 'down' first"
  docker run -d --name "$NAME" --network host --gpus all --pid=host \
    --label derate.testbed="$NAME" \
    -e DERATE_ROLE=coordinator -e DERATE_PORT="$PORT" -e DERATE_AGENT_PORT="$AGENT_PORT" \
    -e DERATE_DATA=/data -e DERATE_UI_DIR=/opt/derate/derate/core/frontend/dist \
    -e DERATE_IMAGE="$IMAGE" -e USER="$SSH_USER" -e HOME="$HOME" -e TESTBED_SSH_USER="$SSH_USER" \
    -v "$NAME-data:/data" \
    -v "$REPO/derate:/opt/derate/derate:ro" \
    -v "$HF:$HF" \
    -v "$HOME/.config/sparkrun:$HOME/.config/sparkrun:ro" \
    -v "$HOME/.ssh:/host-ssh:ro" \
    -v /var/run/docker.sock:/var/run/docker.sock \
    --entrypoint sh "$IMAGE" -c "$WRAPPER" >/dev/null
  wait_up
  if [ ! -s "$STATE/creds" ]; then
    pw=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
    printf '%s\n' "$pw" > "$STATE/creds"
    api POST /api/setup/admin "{\"username\":\"testbed\",\"email\":\"testbed@localhost.invalid\",\"password\":\"$pw\"}" >/dev/null
  fi
  cmd_login
  echo "coordinator $NAME on $URL (code: $REPO/derate, data: volume $NAME-data)"
}

cmd_login() {
  local pw code; pw=$(cat "$STATE/creds")
  code=$(curl -sS -m 20 -c "$STATE/cookies" -o /dev/null -w '%{http_code}' -X POST "$URL/api/auth/login" \
    -H 'content-type: application/json' -H "origin: $URL" \
    --data "{\"username\":\"testbed\",\"password\":\"$pw\"}")
  [ "$code" = 200 ] || die "login answered $code"
}

cmd_join() {
  local image=$WORKER_IMAGE
  if [ -z "$image" ]; then
    image=$(ssh -o BatchMode=yes "$WORKER" "docker images --format '{{.Repository}}:{{.Tag}}' | grep -E 'derate.*/node:' | head -1")
    [ -n "$image" ] || die "no derate node image on $WORKER; set TESTBED_WORKER_IMAGE"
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
        -v $NAME-node:/data -v $HF:$HF -e HOME=$HOME \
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

case ${1:-} in
  up) cmd_up ;;
  join) cmd_join ;;
  login) cmd_login && echo "signed in" ;;
  api) shift; api "$@"; echo ;;
  plan) cmd_plan "$2" ;;
  launch) cmd_launch "$2" ;;
  chat) cmd_chat "$2" "${3:-}" ;;
  stop) api DELETE "/api/deployments/$2"; echo ;;
  status) cmd_status ;;
  restart) docker restart "$NAME" >/dev/null && wait_up && cmd_login && echo restarted ;;
  down)
    # The launched workloads first, through derate, so sparkrun removes its
    # containers on both hosts; removing derate's own would orphan them.
    if curl -s -m2 "$URL/healthz" >/dev/null && [ -s "$STATE/creds" ] && cmd_login 2>/dev/null; then
      for d in $(api GET /api/deployments | python3 -c 'import json,sys; d=json.load(sys.stdin); d=d.get("deployments",d) if isinstance(d,dict) else d; print(" ".join(x["deployment_id"] for x in d if x.get("state") not in ("stopped","failed")))'); do
        echo "stopping $d"; TESTBED_TIMEOUT=180 api DELETE "/api/deployments/$d" >/dev/null || true
      done
    fi
    ssh -o BatchMode=yes "$WORKER" "docker rm -f $NAME-node >/dev/null 2>&1; docker volume rm $NAME-node >/dev/null 2>&1" || true
    docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm "$NAME-data" >/dev/null 2>&1 || true
    rm -rf "$STATE"; echo "removed $NAME" ;;
  *) sed -n '2,17p' "$0"; exit 2 ;;
esac
