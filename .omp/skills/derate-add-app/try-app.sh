#!/usr/bin/env bash
# One app, installed for real on a derate-testbed bed. See SKILL.md beside it.
#
#   try-app.sh install ID     install ID, wait for its page; the login is kept 0600
#   try-app.sh fits ID        every served model, and whether it can run ID
#   try-app.sh used ID        requests and tokens the app's OWN key has sent
#   try-app.sh recreate ID    renew its key: new container, same volume; timed
#   try-app.sh reset ID       a new password, kept 0600
#   try-app.sh password ID    print the generated password (for your own shell)
#   try-app.sh logs ID        its last lines, as derate redacts them
#   try-app.sh remove ID      container, key and volume; also after a failed install
#
# TESTBED_NAME and TESTBED_PORT name the bed, exactly as for testbed.sh.
#
# Every derate on a machine shares one docker, so a bed can stop and delete the
# live coordinator's apps. This script changes only what it made: `install`
# refuses an id that already has a container or a volume, then records the
# container's id, and the other commands compare it. testbed.sh `down` refuses
# while such a record exists.
set -euo pipefail
export LC_ALL=C

die() { echo "try-app: $*" >&2; exit 1; }
usage() { sed -n '4,11p' "$0"; exit 2; }

: "${TESTBED_NAME:?name the bed (TESTBED_NAME), as for testbed.sh}"
: "${TESTBED_PORT:?name the port of the bed (TESTBED_PORT), as for testbed.sh}"
[[ $TESTBED_PORT =~ ^18[0-9]{3}$ ]] || die "TESTBED_PORT is $TESTBED_PORT; a bed is on 18000-18999"
CMD=${1:-}; ID=${2:-}
[ -n "$CMD" ] && [ -n "$ID" ] || usage
[[ $ID =~ ^[a-z][a-z0-9-]*$ ]] || die "$ID is not an app id"

BED="$(cd "$(dirname "$0")/../derate-testbed" && pwd)/testbed.sh"
STATE=${TESTBED_STATE:-$HOME/.cache/derate-testbed/$TESTBED_NAME}
NAME=derate-app-$ID
PASSWORD=$STATE/app-$ID.password
RECORD=$STATE/app-$ID.container    # empty while an install has not finished

# One value out of a JSON answer, by dotted path; empty when it is not there.
field() { python3 -c '
import json, sys
d = json.load(sys.stdin)
for k in sys.argv[1].split("."):
    d = d.get(k) if isinstance(d, dict) else None
print("" if d is None else d)' "$1"; }

# METHOD PATH [JSON]: the answer, or a stop that says what the bed said.
ask() {
  local out why
  out=$(bash "$BED" api "$@") || die "the bed on :$TESTBED_PORT did not answer"
  why=$(field error.message <<<"$out" 2>/dev/null) || die "the bed answered something that is not JSON"
  [ -z "$why" ] || die "refused: $why"
  printf '%s' "$out"
}

container_id() { docker container inspect -f '{{.Id}}' "$NAME" 2>/dev/null || true; }
need_docker() { docker info >/dev/null 2>&1 || die "cannot ask docker, so cannot tell whose $NAME is"; }

ours() {
  need_docker
  [ -f "$RECORD" ] || die "this bed did not install $ID, so it is somebody else's; not touching it"
  [ "$(cat "$RECORD")" = "$(container_id)" ] \
    || die "$NAME is not the container this bed installed; somebody else replaced or removed it"
}

wait_job() {
  local seen="" body now
  for _ in $(seq 1 900); do
    body=$(ask GET "/api/apps/$ID"); now=$(field job.message <<<"$body")
    [ "$now" = "$seen" ] || { echo "$(date +%T) $now"; seen=$now; }
    case $(field job.running <<<"$body") in
      False) now=$(field job.error <<<"$body"); [ -z "$now" ] || die "$now"; return 0 ;;
      "") die "the bed has no job for $ID; did it restart?" ;;
    esac
    sleep 2
  done
  die "still running after 30 minutes"
}

# Wait for the change whose answer is $1, then record what it made, failed or
# not: derate leaves a new container in place when its page never answered. A new
# password is the true one exactly when the container was replaced.
settle() {
  local failed=0 now password
  (wait_job) || failed=1
  now=$(container_id); password=$(field login.password_once <<<"$1")
  if [ -n "$password" ] && [ "$now" != "$(cat "$RECORD")" ]; then
    (umask 077; printf '%s' "$password" > "$PASSWORD")
  fi
  printf '%s' "$now" > "$RECORD"
  return "$failed"
}

case $CMD in
  install)
    need_docker
    [ ! -f "$RECORD" ] || die "this bed already installed $ID, or tried to; 'remove' it first"
    [ -z "$(container_id)" ] || die "a container $NAME already exists on this machine; it is not this bed's to replace"
    ! docker volume inspect "$NAME-data" >/dev/null 2>&1 \
      || die "a volume $NAME-data already exists, and may be a real install's data; ask its owner"
    ask POST /api/apps/reload >/dev/null
    out=$(ask POST "/api/apps/$ID/install" '{}'); : > "$RECORD"
    settle "$out"
    out=$(ask GET "/api/apps/$ID"); python3 -c '
import json, sys
d = json.load(sys.stdin); i = d["installed"]
print("%s: %s on %s, http://127.0.0.1:%s%s, login %s" % (
    d["id"], d["state_label"], i["model"], d["ui_port"], d["ui_path"], i["login_user"] or "none"))' <<<"$out" ;;
  fits)
    out=$(ask GET "/api/apps/$ID"); python3 -c '
import json, sys
models = json.load(sys.stdin)["models"]
for m in models:
    print(m["name"], "|", "fits" if m["ok"] else "refused", "|", m["reason"] or m["note"] or "")
if not models:
    sys.exit("the bed serves no model")' <<<"$out" ;;
  used)
    ours; out=$(ask GET "/api/apps/$ID"); key=$(field installed.key_id <<<"$out")
    out=$(ask GET "/api/usage?group_by=key_id&key_id=$key"); python3 -c '
import json, sys
rows = json.load(sys.stdin)["rows"]
total = {k: sum(r.get(k) or 0 for r in rows) for k in ("requests", "tokens_in", "tokens_out")}
print("%(requests)d requests, %(tokens_in)d tokens in, %(tokens_out)d out, with the key of this app" % total)
if not total["tokens_out"]:
    sys.exit("No reply was generated for it. The figures run 2-3 minutes behind; if it stays 0, the app is not using derate.")' <<<"$out" ;;
  recreate)
    ours; before=$(container_id); start=$SECONDS
    out=$(ask POST "/api/apps/$ID/key/rotate" '{}'); settle "$out"
    [ "$before" != "$(container_id)" ] || die "the container was not replaced"
    echo "new container, new key secret, same volume, $((SECONDS - start)) s in all" ;;
  reset) ours; out=$(ask POST "/api/apps/$ID/password" '{}'); settle "$out" ;;
  password) ours; cat "$PASSWORD"; echo ;;
  logs)
    ours; out=$(ask GET "/api/apps/$ID/logs?tail=80")
    python3 -c 'import json, sys; print("\n".join(json.load(sys.stdin)["lines"]))' <<<"$out" ;;
  remove)
    need_docker
    [ -f "$RECORD" ] || die "this bed did not install $ID, so it is somebody else's; not touching it"
    if [ -z "$(container_id)" ]; then
      # An install that failed: derate rolled back everything but the volume,
      # which did not exist before this bed made it.
      ! docker volume inspect "$NAME-data" >/dev/null 2>&1 || docker volume rm "$NAME-data" >/dev/null
    else
      [ ! -s "$RECORD" ] || ours   # empty: an install that was interrupted
      out=$(ask DELETE "/api/apps/$ID?purge=true")
      [ "$(field removed <<<"$out")" = True ] || die "not removed: $out"
    fi
    [ -z "$(container_id)" ] || die "still here: container $NAME"
    ! docker volume inspect "$NAME-data" >/dev/null 2>&1 || die "still here: volume $NAME-data"
    rm -f "$PASSWORD" "$RECORD"; echo "removed $ID, nothing left" ;;
  *) usage ;;
esac
