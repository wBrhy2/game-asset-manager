#!/bin/sh
# Create GAM data directories with the right owner and mode, then repair
# ownership below them. Idempotent. Runs in the one-shot init-permissions
# container as root, before the app starts. The script ships in the app
# image under remote/ (the same folder as the Tailscale payload) so the
# product compose file needs no host folder and no build.
#
# Env:
#   APP_UID, APP_GID       owner for PROJECT_DIRS (default 1000 / 1000)
#   PROJECT_DIRS           space-separated paths (required)
#   PROJECT_MODE           mode for the top dirs (default 2775: group
#                          friendly, setgid so new entries inherit the group)
#   REPAIR_OWNERSHIP       1 (default) walks each dir and chowns entries
#                          that are not APP_UID:APP_GID back to the app user.
#                          Set to 0 to skip the walk on large libraries.
set -eu

APP_UID=${APP_UID:-1000}
APP_GID=${APP_GID:-1000}
PROJECT_MODE=${PROJECT_MODE:-2775}
REPAIR_OWNERSHIP=${REPAIR_OWNERSHIP:-1}

fail() {
    echo "ensure-permissions: $*" >&2
    exit 1
}

check_id() {
    case $2 in
        ''|*[!0-9]*) fail "$1 must be a numeric id, got: $2" ;;
    esac
}

check_mode() {
    case $2 in
        [0-7][0-7][0-7]|[0-7][0-7][0-7][0-7]) ;;
        *) fail "$1 must be a 3 or 4 digit octal mode, got: $2" ;;
    esac
}

check_id APP_UID "$APP_UID"
check_id APP_GID "$APP_GID"
check_mode PROJECT_MODE "$PROJECT_MODE"
case $REPAIR_OWNERSHIP in
    0|1) ;;
    *) fail "REPAIR_OWNERSHIP must be 0 or 1, got: $REPAIR_OWNERSHIP" ;;
esac

if [ -z "${PROJECT_DIRS:-}" ]; then
    fail "PROJECT_DIRS is empty"
fi

ensure_dir() {
    _path=$1
    case $_path in
        ''|/)
            fail "refusing dangerous directory path: '${_path}'"
            ;;
    esac
    mkdir -p "$_path"
    chown "${APP_UID}:${APP_GID}" "$_path"
    chmod "$PROJECT_MODE" "$_path"
    echo "ensured ${_path} (${APP_UID}:${APP_GID}, ${PROJECT_MODE})"
}

repair_dir() {
    _path=$1
    if [ "$REPAIR_OWNERSHIP" != "1" ]; then
        echo "repair scan skipped for ${_path} (REPAIR_OWNERSHIP=0)"
        return
    fi
    # -h changes a symlink itself, never its target.
    find "$_path" \( ! -user "$APP_UID" -o ! -group "$APP_GID" \) \
        -exec chown -h "${APP_UID}:${APP_GID}" {} +
    echo "ownership repair done for ${_path}"
}

# Word splitting of PROJECT_DIRS is deliberate: it is a space-separated list.
# shellcheck disable=SC2086
for _dir in $PROJECT_DIRS; do
    ensure_dir "$_dir"
done

# Repair walks from each top dir only. A nested dir (for example
# /data/runtime/remote under /data/runtime) is already covered by its parent.
_roots=""
# shellcheck disable=SC2086
for _dir in $PROJECT_DIRS; do
    _nested=0
    # shellcheck disable=SC2086
    for _root in $_roots; do
        case $_dir in
            "$_root"/*) _nested=1 ;;
        esac
    done
    if [ "$_nested" = "1" ]; then
        echo "repair covered by parent for ${_dir}"
    else
        repair_dir "$_dir"
        _roots="$_roots $_dir"
    fi
done
