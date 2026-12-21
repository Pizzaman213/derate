#!/bin/sh
# Manage local-build derate node containers, one at a time.
#
#   ./install-local-build.sh                      # picker: choose a RUNNING container,
#                                                 #   then update / kill / stop / logs / remove
#   ./install-local-build.sh --list               # just print the running table and exit
#   ./install-local-build.sh --pattern derate-tb  # narrow the table (implies --list)
#   ./install-local-build.sh --update derate      # scriptable: rebuild + recreate one
#   ./install-local-build.sh --kill derate-tb-base
#
# What "update" means here, and why the build comes first: derate/node:local is
# rebuilt from THIS checkout (docker/build.sh --load), and only after the new
# image exists is the chosen container killed and recreated with the same
# config. A failed build touches nothing -- same order as install.sh's
# "pull first, destroy second".
#
# Why not install.sh for a per-container update: its upgrade sweep finds every
# container by label io.derate.node, name ^derate$, or ancestor image under
# IMAGE_REPOS, and kills ALL of them before starting one. This box runs the
# live coordinator plus testbed siblings from the same image family, so one
# install.sh run would nuke all of them. This script recreates exactly the
# container you chose, with docker run, keeping its data volume.
#
# The legacy argument path still exists for scripting: any argument this
# script does not recognize goes to build-then-install.sh verbatim (after
# building derate/node:local). That path replaces EVERY node container on the
# machine (install.sh sweep) -- use --update NAME when you mean one container.
#
# Recreation is faithful to what docker inspect reports: network, restart
# policy, GPUs, pid mode, every bind and volume, and the installer-set env
# keys (DERATE_PORT, DERATE_AGENT_PORT, DERATE_JOIN, DERATE_TOKEN,
# DERATE_NODE_ID, DERATE_IMAGE_DIGEST, HF_HOME). Everything else the image
# bakes (DERATE_ROLE, DERATE_UI_DIR, PYTHONPATH, NVIDIA_*, DERATE_DATA, PATH)
# comes from the image itself; DERATE_IMAGE is always set to derate/node:local.
#
# Builds via docker/build.sh --load, which builds for this machine's
# architecture only (buildx cannot load a multi-arch manifest into the local
# daemon) and loads the result into the local docker daemon as
# derate/node:local.
#
# Unlike install.sh and install-dev.sh, this only makes sense from a
# checkout -- building needs the source tree, not just installer text -- so
# there is no curl-fetch fallback here.

set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
TAG=local
IMAGE="derate/node:${TAG}"
# Defaults for the legacy build-then-install path only. The picker reads each
# container's own ports from its captured env.
PORT=18080
AGENT_PORT=18081
PATTERN=derate

info() { printf '[derate] %s\n' "$*" >&2; }
die()  { printf '[derate] %s\n' "$*" >&2; exit 1; }

[ -f "$DIR/docker/build.sh" ] || die "docker/build.sh not found -- run this from a derate checkout."
[ -f "$DIR/install.sh" ] || die "install.sh not found next to this script."
command -v docker >/dev/null 2>&1 || die "docker not found."

build_and_install() {
    info "building ${IMAGE} from ${DIR}"
    IMAGE=derate/node TAG="$TAG" "$DIR/docker/build.sh" --load
    info "installing ${IMAGE}"
    DERATE_IMAGE="$IMAGE" sh "$DIR/install.sh" \
        --port "$PORT" --agent-port "$AGENT_PORT" "$@"
}

# One env value of a container, empty if the key is unset. The value is
# everything after the first '=', so values containing '=' survive.
container_env() {
    docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" \
        | sed -n "s/^$2=//p" | head -n 1
}

# What a running container listens on. Published ports are docker's own
# answer; host networking publishes nothing, so the answer comes from the
# listening sockets themselves: docker top gives the container's pids and ss
# attributes each socket to one. Node containers also state their ports in
# DERATE_PORT/DERATE_AGENT_PORT, which is used when set. Observed, never
# guessed: "-" when nothing is observed.
container_ports() {
    _name="$1"
    # Bridge networking: what docker published.
    _binds=$(docker inspect -f '{{range $p, $conf := .HostConfig.PortBindings}}{{range $conf}}{{.HostPort}} {{end}}{{end}}' "$_name" 2>/dev/null |
        tr ' ' '\n' | grep -v '^$' | sort -un | tr '\n' ' ' | sed 's/ $//')
    if [ -n "$_binds" ]; then
        printf '%s' "$_binds"
        return 0
    fi
    # Host networking: the node's own env states its ports.
    _env=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$_name" 2>/dev/null)
    _p=$(printf '%s\n' "$_env" | sed -n 's/^DERATE_PORT=//p' | head -n 1)
    _a=$(printf '%s\n' "$_env" | sed -n 's/^DERATE_AGENT_PORT=//p' | head -n 1)
    if [ -n "$_p" ] || [ -n "$_a" ]; then
        _ports=""
        [ -n "$_p" ] && _ports="$_ports$_p "
        [ -n "$_a" ] && _ports="$_ports$_a "
        printf '%s' "${_ports% }"
        return 0
    fi
    # Anything else: the listening sockets owned by the container's processes.
    # Sockets for other users' processes are invisible to an unprivileged ss
    # (their users: field stays empty), so "-" means "not observable", not
    # "not listening". Loopback-only sockets (vLLM's EngineCore channels) are
    # internal; a non-loopback listener is the port the container serves on,
    # and a loopback-only container reports its loopback ports rather than "-".
    command -v ss >/dev/null 2>&1 || { printf -- '-'; return 0; }
    _pids=$(docker top "$_name" -o pid 2>/dev/null | tail -n +2 | tr '\n' ' ')
    case "$(printf '%s' "$_pids" | tr -d ' ')" in
        "") printf -- '-'; return 0 ;;
    esac
    _all=$(ss -tlnp 2>/dev/null) || _all=""
    _svc=""
    _loop=""
    for _p in $_pids; do
        # The trailing comma keeps pid=4842 from matching pid=48424.
        _lp=$(printf '%s\n' "$_all" | awk -v pat="pid=${_p}," 'index($0, pat) {print $4}')
        [ -n "$_lp" ] || continue
        # One pattern per predicate: mawk 1.32 misreads a group followed by a
        # literal (the alternation never matches).
        _nonloop=$(printf '%s\n' "$_lp" |
            awk '$1 !~ /^127\./ && $1 !~ /^::1:/ && $1 !~ /^\[::1\]/ &&
                 $1 !~ /^0:0:0:0:0:0:0:1:/')
        if [ -n "$_nonloop" ]; then
            _svc="$_svc $(printf '%s\n' "$_nonloop" | sed 's/.*://')"
        else
            _loop="$_loop $(printf '%s\n' "$_lp" | sed 's/.*://')"
        fi
    done
    _ports=$(printf '%s' "${_svc:-$_loop}" | tr ' ' '\n' | grep -v '^$' |
        sort -un | tr '\n' ' ' | sed 's/ $//')
    if [ -n "$_ports" ]; then
        printf '%s' "$_ports"
    else
        printf -- '-'
    fi
}

# Running containers matching $PATTERN, each as "<n>) name image status [ports]".
# Sets CONTAINER_LIST: the names in the same order, newline-separated, so the
# menu can turn a number back into a name. Stopped containers are not shown:
# the picker exists to act on live containers.
CONTAINER_LIST=""
list_containers() {
    _out=$(docker ps --filter "name=$PATTERN" --format '{{.Names}}\t{{.Image}}\t{{.Status}}')
    CONTAINER_LIST=""
    if [ -z "$_out" ]; then
        info "no running containers match '$PATTERN'"
        return 0
    fi
    CONTAINER_LIST=$(printf '%s\n' "$_out" | sed 's/\t.*//')
    i=0
    while IFS= read -r _line; do
        i=$((i + 1))
        _name=$(printf '%s' "$_line" | cut -f1)
        printf '%d) %s  [%s]\n' "$i" \
            "$(printf '%s' "$_line" | sed 's/\t/    /g')" \
            "$(container_ports "$_name")"
    done <<EOF
$_out
EOF
}

# The core, in the one order that cannot lose data: build first, destroy
# second. Refuses anything whose image is not derate/node* (engine and app
# containers are the coordinator's to manage).
update_container() {
    name="$1"
    state=$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null) \
        || die "no container named '$name'."
    image=$(docker inspect -f '{{.Config.Image}}' "$name")
    case "$image" in
        derate/node*|ghcr.io/pizzaman213/derate/node*) ;;
        *) die "container '$name' runs image '$image', which is not a derate/node image.
Engine and app containers are started by the coordinator; stop or restart them
from the Models page (or use kill/remove here)." ;;
    esac

    # Capture the config BEFORE anything is destroyed. All via docker inspect
    # -f: no JSON parsing, no jq on this box.
    _envdump=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$name")
    _netmode=$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$name")
    _restart=$(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$name")
    _ndev=$(docker inspect -f '{{len .HostConfig.DeviceRequests}}' "$name")
    _pidmode=$(docker inspect -f '{{.HostConfig.PidMode}}' "$name")
    _mounts=$(docker inspect -f '{{range .Mounts}}{{.Type}}|{{.Name}}|{{.Source}}|{{.Destination}}|{{.Mode}}{{println}}{{end}}' "$name")

    # Build first: if this fails, nothing has been touched.
    info "building ${IMAGE} from ${DIR} (nothing has been touched yet)"
    IMAGE=derate/node TAG="$TAG" "$DIR/docker/build.sh" --load

    info "recreating $name (was: $image, $state)"
    [ "$state" = running ] && docker kill "$name" || true
    docker rm -f "$name" >/dev/null 2>&1 || true

    # Accumulate the docker run arguments.
    set -- run -d --name "$name"
    [ -n "$_netmode" ] && set -- "$@" --network "$_netmode"
    [ -n "$_restart" ] && set -- "$@" --restart "$_restart"
    [ "$_ndev" != "0" ] && [ -n "$_ndev" ] && set -- "$@" --gpus all
    [ "$_pidmode" = "host" ] && set -- "$@" --pid=host

    while IFS='|' read -r _mtype _mname _msrc _mdest _mmode; do
        [ -n "$_mtype" ] || continue
        case "$_mtype" in
            volume) set -- "$@" -v "${_mname}:${_mdest}" ;;
            bind)
                if [ "$_mmode" = "ro" ]; then
                    set -- "$@" -v "${_msrc}:${_mdest}:ro"
                else
                    set -- "$@" -v "${_msrc}:${_mdest}"
                fi
                ;;
            *) info "skipping unsupported mount type '$_mtype' -> $_mdest" ;;
        esac
    done <<EOF
$_mounts
EOF

    # Only the installer-set env keys. Everything else the image bakes
    # (DERATE_ROLE, DERATE_UI_DIR, PYTHONPATH, NVIDIA_*, DERATE_DATA, PATH)
    # comes from the image itself.
    for _k in DERATE_PORT DERATE_AGENT_PORT DERATE_JOIN DERATE_TOKEN \
              DERATE_NODE_ID DERATE_IMAGE_DIGEST HF_HOME; do
        if printf '%s\n' "$_envdump" | grep -q "^$_k="; then
            _v=$(printf '%s\n' "$_envdump" | sed -n "s/^$_k=//p" | head -n 1)
            set -- "$@" -e "$_k=$_v"
        fi
    done
    set -- "$@" -e "DERATE_IMAGE=$IMAGE" "$IMAGE"

    docker "$@"

    # Health wait, same shape as install.sh's: /agent/health is the one
    # endpoint that exists in BOTH roles.
    _ap=$(printf '%s\n' "$_envdump" | sed -n 's/^DERATE_AGENT_PORT=//p' | head -n 1)
    [ -n "$_ap" ] || _ap=$(printf '%s\n' "$_envdump" | sed -n 's/^DERATE_PORT=//p' | head -n 1)
    [ -n "$_ap" ] || _ap=8081
    info "waiting for $name to come up (port $_ap)"
    waited=0
    until probe "http://127.0.0.1:${_ap}/agent/health"; do
        # A crash loop reads as a running container: the restart counter is
        # the thing that tells them apart, and one restart is already an answer.
        restarted=$(docker inspect -f '{{.RestartCount}}' "$name" 2>/dev/null || true)
        case "$restarted" in ''|*[!0-9]*) restarted=0 ;; esac
        if [ "$restarted" -gt 0 ]; then
            info "$name is restarting in a loop, so it is not going to come up."
            docker logs --tail 30 "$name" >&2 || true
            exit 1
        fi
        if [ "$waited" -ge 90 ]; then
            info "$name did not answer /agent/health within 90s. It may still be starting."
            docker logs --tail 30 "$name" >&2 || true
            exit 1
        fi
        if ! docker ps --format '{{.Names}}' | grep -qx "$name"; then
            info "$name exited."
            docker logs --tail 30 "$name" >&2 || true
            exit 1
        fi
        sleep 2
        waited=$((waited + 2))
    done
    docker ps --filter "name=^${name}\$" --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}'
    _stamp=$(docker exec "$name" printenv DERATE_BUILD 2>/dev/null || true)
    info "$name is up (build ${_stamp:-unknown})."
}

probe() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsS "$1" >/dev/null 2>&1
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O /dev/null "$1" 2>/dev/null
    else
        # Nothing to probe with. Not a failure: the container is running and
        # will come up on its own.
        return 0
    fi
}

# docker stop sends SIGTERM, and the node does not exit on SIGTERM (see
# CLAUDE.md, "Coordinator restart") -- it always rides out the full grace
# period before docker falls back to SIGKILL. docker kill sends SIGKILL
# straight away, which is the fast path.
container_actions() {
    name="$1"
    while true; do
        if ! docker inspect -f '{{.State.Status}}' "$name" >/dev/null 2>&1; then
            info "container '$name' does not exist."
            return 0
        fi
        _status=$(docker inspect -f '{{.State.Status}}' "$name")
        _image=$(docker inspect -f '{{.Config.Image}}' "$name")
        clear 2>/dev/null || true
        printf 'Selected: %s  (%s, image %s)\n\n' "$name" "$_status" "$_image"
        cat <<MENU
  1) update  -- rebuild derate/node:local from this checkout, then kill + recreate
                this container with the same config (data volumes kept)
  2) kill    -- SIGKILL now (docker kill; the node never exits on SIGTERM)
  3) stop    -- SIGTERM (docker stop; slow -- rides out the grace period)
  4) logs    -- follow; ctrl-c returns here
  5) remove  -- docker rm -f, keeps its data volume
  6) remove + delete its data volume
  7) free the ports this container was given (kill whatever listens; asks first)
  0) back / quit
MENU
        printf '\n> '
        read -r choice || return 0
        case "$choice" in
            1) update_container "$name"; return 0 ;;
            2) docker kill "$name" || info "not running" ;;
            3) docker stop "$name" || info "not running" ;;
            4) docker logs -f "$name" || info "cannot read logs" ;;
            5)
                docker rm -f "$name" >/dev/null || info "removal failed"
                info "removed $name (data volume kept)"
                ;;
            6)
                docker rm -f "$name" >/dev/null 2>&1 || true
                if docker volume rm "$name" >/dev/null 2>&1; then
                    info "deleted the $name volume (cluster token, roster, telemetry)"
                else
                    info "no volume named $name to delete"
                fi
                ;;
            7) free_container_ports "$name" ;;
            0) return 0 ;;
            *) info "not a choice: $choice" ;;
        esac
        [ "$choice" = "4" ] || { printf '\n[enter to continue] '; read -r _ || true; }
    done
}

# What's actually bound to a port, host-networking style: not a docker
# concern at all, since the ports land directly on the host. Named and
# confirmed separately from the container "kill" because what is there is not
# necessarily this script's own leftover -- it can be anything on the machine.
# Ports come from the selected container's own env, not the script defaults.
free_container_ports() {
    name="$1"
    _p=$(container_env "$name" DERATE_PORT)
    _a=$(container_env "$name" DERATE_AGENT_PORT)
    [ -n "$_p" ] || { info "no DERATE_PORT in its env; checking 8080 (image default)"; _p=8080; }
    [ -n "$_a" ] || { info "no DERATE_AGENT_PORT in its env; checking 8081 (image default)"; _a=8081; }
    command -v fuser >/dev/null 2>&1 || { info "fuser not found -- can't inspect ports"; return 0; }
    found=0
    for p in "$_p" "$_a"; do
        pids=$(fuser "$p/tcp" 2>/dev/null) || continue
        for pid in $pids; do
            found=1
            printf '  port %s: pid %s -- %s\n' "$p" "$pid" \
                "$(ps -o user=,cmd= -p "$pid" 2>/dev/null)"
        done
    done
    [ "$found" -eq 1 ] || { info "nothing listening on $_p or $_a"; return 0; }
    printf '\nkill everything listed above? [y/N] '
    read -r confirm || return 0
    case "$confirm" in
        y|Y|yes|YES) ;;
        *) info "left alone"; return 0 ;;
    esac
    for p in "$_p" "$_a"; do
        pids=$(fuser "$p/tcp" 2>/dev/null) || continue
        for pid in $pids; do
            kill -9 "$pid" 2>/dev/null && info "killed pid $pid ($p)" \
                || info "could not kill pid $pid ($p) -- gone already, or not yours"
        done
    done
}

menu() {
    while true; do
        clear 2>/dev/null || true
        printf 'derate -- local build manager (pattern: %s)\n\n' "$PATTERN"
        list_containers
        printf '\nselect a container (0 to quit): '
        read -r choice || exit 0
        case "$choice" in
            0) exit 0 ;;
            ""|*[!0-9]*) info "not a number: $choice"; continue ;;
        esac
        _name=$(printf '%s\n' "$CONTAINER_LIST" | sed -n "${choice}p")
        [ -n "$_name" ] || { info "no container #$choice"; continue; }
        container_actions "$_name"
    done
}

# --- argument parsing ------------------------------------------------------
# --update NAME / --kill NAME / --list / --pattern P are handled here, and the
# menu and the flag path share the same functions, so they cannot drift. Any
# other argument is the legacy build-then-install path, forwarded verbatim.
MODE=""
UPDATE_NAME=""
KILL_NAME=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --update)
            [ -z "$MODE" ] || die "--update cannot combine with another action."
            MODE=update
            shift
            [ "$#" -ge 1 ] || die "--update needs a container name."
            UPDATE_NAME="$1"; shift
            [ "$#" -eq 0 ] || die "--update takes exactly one container name."
            ;;
        --kill)
            [ -z "$MODE" ] || die "--kill cannot combine with another action."
            MODE=kill
            shift
            [ "$#" -ge 1 ] || die "--kill needs a container name."
            KILL_NAME="$1"; shift
            [ "$#" -eq 0 ] || die "--kill takes exactly one container name."
            ;;
        --list)
            [ -z "$MODE" ] || die "--list cannot combine with another action."
            MODE=list
            shift
            ;;
        --pattern)
            shift
            [ "$#" -ge 1 ] || die "--pattern needs a value."
            PATTERN="$1"; shift
            [ -z "$MODE" ] && MODE=list
            ;;
        *)
            [ -z "$MODE" ] || die "unexpected argument: $1"
            MODE=legacy
            break
            ;;
    esac
done

case "$MODE" in
    "")      menu ;;
    list)    list_containers ;;
    update)  update_container "$UPDATE_NAME" ;;
    kill)    docker kill "$KILL_NAME" ;;
    legacy)  build_and_install "$@" ;;
esac
