#!/bin/sh
# GAM tailscale sidecar entrypoint (docs/PLAN.md §34/§35/§39).
#
# Two consents before any tunnel exists, both enforced by the app and
# mirrored into $REPORT/allow-enroll:
#   1. every account password is real - no users row carries must_change,
#   2. an admin turned on Settings -> Remote access.
# This wrapper is a resident supervisor. It never exits because a consent
# is missing: it writes gate.txt naming the missing tier, sleeps, and
# checks again. The tunnel starts within ~5 s of the consent landing and
# stops (`tailscale logout`) within ~5 s of either consent being withdrawn.
# There is no restart step and no host file to create.
#
# The boundaries that still hold are mounts and networks, not a marker: the
# app container mounts neither this state bind nor the sidecar payload
# volume, and the sidecar shares no Docker network with app or db.
#
# Report files (the only thing the app reads):
#   status.json       output of `tailscale status --json`, refreshed 5 s
#   needs-login.txt   the one-time device login URL, mode 600, while the
#                     node waits for approval (also scrubbed from up.log,
#                     so the link lives in exactly one file). Ownership
#                     goes to APP_UID:APP_GID when those are set, because
#                     the app runs as that user and must be able to read
#                     it. Mode stays 600 either way.
#   error.txt         a short message when the tunnel cannot start
#   gate.txt          the consent tier is missing (enroll-flag)
#
# TS_AUTHKEY is read once from the environment, never written to a report
# file and never echoed to the log.

SOCK="${GAM_TS_SOCK:-/tmp/tailscale/tailscaled.sock}"
STATE="${TS_STATE_DIR:-/var/lib/tailscale}"
SERVE_PORT="${GAM_SERVE_PORT:-8420}"
REPORT="${GAM_REMOTE_REPORT:-/gam-remote}"
NODE="${TS_HOSTNAME:-gam}"

mkdir -p "$STATE" "$REPORT" "$(dirname "$SOCK")"

DPID=
cleanup() {
  if [ -n "$DPID" ]; then
    kill "$DPID" 2>/dev/null
    wait "$DPID" 2>/dev/null
  fi
}
trap 'cleanup; exit 0' TERM INT

ts() { tailscale --socket="$SOCK" "$@"; }

gate() {
  # Consent is gone: surface the reason, drop every stale report. The
  # sidecar stays alive, so this is a wait state, never an exit.
  rm -f "$REPORT/status.json" "$REPORT/status.json.tmp" \
        "$REPORT/needs-login.txt" "$REPORT/up.log"
  printf 'enroll-flag\n' > "$REPORT/gate.txt"
}

wait_for_socket() {
  i=0
  while [ ! -S "$SOCK" ] && kill -0 "$DPID" 2>/dev/null && [ "$i" -lt 60 ]; do
    sleep 1
    i=$((i + 1))
  done
  [ -S "$SOCK" ]
}

start_daemon() {
  rm -f "$REPORT/gate.txt"
  : > "$REPORT/up.log"
  tailscaled --statedir="$STATE" --socket="$SOCK" \
    --tun=userspace-networking >/dev/null 2>&1 &
  DPID=$!
  wait_for_socket
}

enroll() {
  # The serve config is persistent; applying it before enrollment is fine
  # and it activates when the node gets its certificate. Funnel (public
  # internet) must stay off: serve and funnel share one config and the last
  # command wins, so clear any persisted funnel first, then set the
  # tailnet-only proxy. The port is the compose anchor's host port.
  ts funnel --yes --https=443 off >>"$REPORT/up.log" 2>&1 || true
  ts serve --bg --https=443 "http://host.docker.internal:${SERVE_PORT}" \
    >>"$REPORT/up.log" 2>&1 || true
  if [ -n "$TS_AUTHKEY" ]; then
    # headless path: presents the key once (a re-login with an already
    # valid enrollment is a no-op reuse of the same node).
    ts up --authkey="$TS_AUTHKEY" --hostname="$NODE" >>"$REPORT/up.log" 2>&1 \
      || echo "tailscale up failed with the provided TS_AUTHKEY (check the key, then switch remote access off and on again)" > "$REPORT/error.txt"
  else
    # wizard path: `up` prints the device login URL and blocks until you
    # approve it in the browser; the poll loop below surfaces the URL.
    ts up --hostname="$NODE" >>"$REPORT/up.log" 2>&1 &
  fi
}

refresh_status() {
  if ts status --json > "$REPORT/status.json.tmp" 2>/dev/null; then
    mv "$REPORT/status.json.tmp" "$REPORT/status.json"
  else
    rm -f "$REPORT/status.json.tmp"
  fi
  if grep -q '"BackendState": *"NeedsLogin"' "$REPORT/status.json" 2>/dev/null; then
    url=$(grep -Eo 'https://login\.tailscale\.com/a/[A-Za-z0-9]+' \
      "$REPORT/up.log" 2>/dev/null | head -n 1)
    if [ -n "$url" ]; then
      printf '%s\n' "$url" > "$REPORT/needs-login.txt"
      chmod 600 "$REPORT/needs-login.txt"
      if [ -n "${APP_UID:-}" ] && [ -n "${APP_GID:-}" ]; then
        chown "$APP_UID:$APP_GID" "$REPORT/needs-login.txt" 2>/dev/null || true
      fi
      sed -i '/login\.tailscale\.com/d' "$REPORT/up.log" 2>/dev/null || true
    fi
  else
    rm -f "$REPORT/needs-login.txt"
  fi
}

while :; do
  if [ ! -f "$REPORT/allow-enroll" ]; then
    gate
    sleep 5
    continue
  fi
  if ! start_daemon; then
    echo "tailscaled did not start - check the container logs" \
      > "$REPORT/error.txt"
    cleanup
    DPID=
    sleep 5
    continue
  fi
  rm -f "$REPORT/error.txt"
  enroll
  while :; do
    if [ ! -f "$REPORT/allow-enroll" ]; then
      # consent revoked while running: leave the tailnet and stop the
      # daemon, then fall back to the wait state.
      ts logout >>"$REPORT/up.log" 2>&1 || true
      break
    fi
    if ! kill -0 "$DPID" 2>/dev/null; then
      # the daemon died; the outer loop restarts it as long as consent
      # still holds. Nothing exits, so no restart policy is involved.
      break
    fi
    refresh_status
    sleep 5
  done
  cleanup
  DPID=
done
